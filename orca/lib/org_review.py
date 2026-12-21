"""Optional approval via an Orca Task. This module never dispatches work.

Called under the team lock. Orca owns the task graph and all deliveries. The
host pins only authority, replay fences and native operation identities.
"""
from copy import copy
import hashlib
import json
import uuid

import org_mail
from grant_dispatch import cid_for
from org_policy import ROLES, can_manage
from org_state import commit, verify
from worktree_dispatch import closed, confirm_exit, docker
from worktree_host import NoEffects, Refused, decode, local_scope, require, token


def deps(raw):
    try:
        values = decode(raw.encode())
    except (AttributeError, ValueError) as exc:
        raise Refused("需要 JSON 任务编号数组") from exc
    require(isinstance(values, list))
    return {token(v) for v in values}


def tasks(host, r, run):
    # An Owner can observe a detached Run by its pinned ID without impersonating
    # the departed terminal. All operational review paths still bind --from.
    source = ("--from", r["term"]) if r is not None else ()
    data = host.call("orchestration", "task-list", "--run", run, *source, "--full")
    rows = data["tasks"]
    by_id = {token(t["id"]): t for t in rows}
    require(data["runId"] == run and data["legacyReadOnly"] is False
            and len(by_id) == len(rows) == data["count"] and not data.get("hasMore")
            and not data.get("truncated") and not data.get("nextCursor")
            and all(t["run_id"] == run and deps(t["deps"]) <= by_id.keys() for t in rows),
            "当前 Run 的任务或依赖不完整")
    return by_id


def _rework(s, r, host, pin, rows):
    """Changing the latest dispatch would strand the original release."""
    decision = pin.get("decision") or {}
    did = token(decision.get("dispatch"))
    require(did in pin["returned"], "缺少上次退回的派发记录")
    matches = [v for v in s["sessions"].values() if v.get("native")
               and v.get("runtime") == r["runtime"] and (v.get("custody") or {}).get("dispatch") == did]
    require(len(matches) == 1, "无法确定退回的原员工")
    worker = matches[0]
    c = worker["custody"]
    require(c["generation"] == pin["generation"] and c["coordinator"] == r["term"]
            and c["endpoint"] == worker["instance"] and worker["common"] == r["common"],
            "原派发登记或消费代数已变")
    info = host.call("orchestration", "worker-show", "--dispatch", did, "--full")
    d, w, res = info["dispatch"], info["worker"], info["terminalResource"]
    require(res and worker["creator"] == r["id"] and worker["managerEpoch"] == decision["epoch"]
            and not any(worker.get(k) for k in ("stopFence", "stopPlan", "continuing", "busy"))
            and d["id"] == w["dispatchId"] == res["ownerDispatchId"] == c["owner"] == did
            and d["runId"] == c["run"] == pin["runId"] and d["taskId"] == c["task"] == pin["taskId"]
            and d["creatorDispatchId"] == (r.get("custody") or {}).get("dispatch")
            and d["status"] == "completed" and w["state"] == "succeeded"
            and res["endpointId"] == w["runtimeEpoch"] == r["runtime"]
            and res["endpointIncarnation"] == d["processIncarnation"] == worker["instance"]
            and res["terminalHandle"] == worker["term"] == w["agentTerminalHandle"] == d["assigneeHandle"]
            and res["worktreeId"] == worker["tree"] == w["worktreeId"]
            and res["releaseState"] == "released" and closed(host, info),
            f"退回派发 {did} 尚未核实释放，请先核对原员工 {worker['id']} 和回收请求")
    receipt = worker.get("lastCloseout")
    if receipt:
        require(receipt.get("dispatch") == did and receipt.get("release") == "released"
                and receipt.get("operation") in ("worker-release", "release-check"), "原派发结清记录不符")
    else:
        # A legacy employee may already have exited before the return.
        # Recheck the old departure without manufacturing a closeout receipt.
        require(worker["status"] == "closed", "请先核实退回员工的退出和回收")
        _departed(host, worker, r, pin, info)
    if rows[pin["taskId"]]["status"] == "ready":
        from org_stop import latest
        binding = dict(run=c["run"], task=c["task"], dispatch=did, term=worker["term"], instance=worker["instance"])
        require(latest(host, r, binding)["status"] == "completed", "原交付状态已变")
        check_closeout(r, binding, rows, pin, decision["epoch"], allow_return=True)


def guard(s, r, host, args):
    """The raw orchestration path must not jump over an opt-in gate."""
    if (not s.get("reviews") or len(args) < 2 or args[0] != "orchestration"
            or args[1] not in ("worker-start", "task-update", "task-create")):
        return
    sub = args[1]
    target = org_mail.option(args, "--id" if sub == "task-update" else "--task")
    retry = org_mail.option(args, "--retry-of") if sub == "worker-start" else None
    require(not retry or target, "--retry-of 需要指定 --task")
    requested = org_mail.option(args, "--deps")
    if target is None and requested is None:
        return  # includes a worker's passive --note and ordinary --spec
    requested = deps(requested) if requested is not None else set()
    refs = requested.copy()
    if target is not None:
        refs.add(token(target))
    if not refs:
        return
    run = (r.get("reader") or {}).get("id")
    require(run and org_mail.option(args, "--run") in (None, run), org_mail.STALE)
    rows = tasks(host, r, run)
    require(refs <= rows.keys(), "只能操作当前 Run 的任务")
    if retry:
        old = host.call("orchestration", "worker-show", "--dispatch", token(retry), "--full")["dispatch"]
        require(old["id"] == retry and old["runId"] == run and old["taskId"] == target,
                "重试派发与任务不一致")
    # Expand dependencies, including indirect ones. A task-create is allowed
    # to *wait* on the gate. Starting or completing it early is forbidden.
    queue = list(refs)
    ancestry = set()
    while queue:
        key = queue.pop()
        if key not in ancestry:
            ancestry.add(key)
            queue.extend(deps(rows[key]["deps"]))
    for pin in s["reviews"]:
        if pin["runtime"] != r["runtime"] or pin["runId"] != run:
            continue
        source, gate = pin["taskId"], pin.get("reviewId")
        if source in ancestry or gate in ancestry:
            require(pin["manager"] == r["id"] and pin["generation"] == r["reader"]["generation"],
                    "受审任务不属于当前主管及任期")
        if not gate:
            require(source not in ancestry and not any(rows[k]["spec"] == pin["spec"] for k in ancestry),
                    "审核任务创建未确认，请 team review show " + source)
            continue
        require(target != gate, "审核任务只允许 team review 验收")
        require(source not in requested, "下游请依赖审核任务 " + gate)
        if target == source:
            if sub == "worker-start":
                require(args.count("--keep-open") == 1, "受审任务首派、补做和重试均须明确加 --keep-open")
            require(not pin.get("pending") and not pin.get("approved") and (
                (sub == "worker-start" and rows[source]["status"] in ("ready", "failed"))
                or (sub == "task-update" and rows[source]["status"] == "failed"
                    and org_mail.option(args, "--status") == "ready" and "--result" not in args)),
                "受审任务须由员工交付，补做请使用 team review return")
            if sub == "worker-start" and pin.get("returned"):
                _rework(s, r, host, pin, rows)
        if gate in ancestry and sub != "task-create":
            require(pin.get("approved") and rows[gate]["status"] == "completed"
                    and rows[gate]["result"] == pin["approved"], "下游任务仍待主管验收")


def owned(task, r, generation):
    require(task.get("created_by_terminal_handle") == r["term"]
            and task.get("created_by_process_incarnation") == r["instance"]
            and type(task.get("created_by_run_generation")) is int
            and task["created_by_run_generation"] == generation,
            "任务创建者、终端实例或消费代数已变")


def _carried_open(manager, pin, dispatch):
    """Only an undecided attempt may use the same reader after promotion."""
    proof = manager.get("reviewPromotion") or {}
    reader = manager.get("reader") or {}
    return (manager["status"] == "active" and manager["role"] in ("director", "od")
            and not manager.get("native") and proof.get("reader") == reader
            and reader.get("epoch") == manager["epoch"] and reader.get("id") == pin.get("runId")
            and reader.get("generation") == pin.get("generation")
            and pin.get("manager") == manager["id"] and pin.get("runtime") == manager["runtime"]
            and pin.get("managerEpoch") and proof.get("previousEpoch") == pin["managerEpoch"]
            and pin.get("request") and not pin.get("pending")
            and proof.get("requests", {}).get(pin.get("taskId")) == pin["request"]
            and not pin.get("approved") and dispatch not in pin.get("returned", {})
            and (pin.get("decision") or {}).get("dispatch") != dispatch)


def _departed(host, worker, manager, pin, info):
    # Departure never grants terminal control. Only a completed, owner-matched
    # report can be reviewed. A missing bridge alone is not evidence of exit.
    old = worker.get("recovery") or {}
    require(worker["status"] in ("lost", "closed") and worker["manager"] is None
            and worker.get("managerEpoch") == manager["epoch"]
            and (pin.get("managerEpoch") == manager["epoch"]
                 or _carried_open(manager, pin, info["dispatch"]["id"]))
            and old.get("source") == "container" and old.get("handoff") is False
            and old.get("previousManager") == manager["id"]
            and old.get("previousRole") == worker["role"] in ("worker", "leader")
            and ROLES.index(worker["role"]) < ROLES.index(manager["role"])
            and old.get("endedAt") and not old.get("unconfirmed")
            and not any(old.get(k) for k in ("resumedBy", "handedTo", "attached", "claim")),
            "原员工的退出记录或直属关系不符，需人工交接")
    res = info["terminalResource"]
    status = info["observation"]["status"]
    if not closed(host, info):
        require(res["ownershipState"] == "owned" and
                (res["releaseState"] == "not_requested" or
                 (res["releaseState"] == "retained" and res["retainedReason"] == "user_requested"))
                and status in ("exited", "missing", "identity_changed"), "未核实原员工退出或释放")
        if status == "identity_changed":
            confirm_exit(host, res)
    require(old.get("engine") and docker(host, "info", "-f", "{{.ID}}") == old["engine"]
            and not docker(host, "ps", "-aq", "--no-trunc", "--filter", "id=" + token(worker["cid"]))
            and not cid_for(host, worker["term"]), "原容器或引擎未核实，请先核对交接清单")


def _attempt(s, r, host, pin, source, dispatch=None):
    """For an in-flight open require retention. For a decision require the latest success."""
    running = dispatch is None
    latest = host.call("orchestration", "dispatch-show", "--task", source["id"], "--full")["dispatch"]
    require(latest and latest["run_id"] == pin["runId"] and latest["task_id"] == source["id"]
            and latest["creator_handle"] == r["term"] and latest["status"] == source["status"],
            "请核对本主管的最新派发")
    if running:
        dispatch = token(latest["id"])
        require(source["status"] == "dispatched" and source.get("dispatch_id") == dispatch
                and source.get("assignee_handle") == latest["assignee_handle"],
                "当前派发已变，请先核对任务")
    require(latest["id"] == dispatch, "仅限最新派发")
    info = host.call("orchestration", "worker-show", "--dispatch", dispatch, "--full")
    d, w, res = info["dispatch"], info["worker"], info["terminalResource"]
    if d["hostScope"] is not None:
        local_scope(d)
    require(res and d["status"] == source["status"]
            and d["creatorDispatchId"] == (r.get("custody") or {}).get("dispatch")
            and d["id"] == w["dispatchId"] == res["ownerDispatchId"] == dispatch
            and d["runId"] == pin["runId"] and d["taskId"] == source["id"]
            and w["runtimeEpoch"] == res["endpointId"] == r["runtime"]
            and d["assigneeHandle"] == w["agentTerminalHandle"] == res["terminalHandle"] == latest["assignee_handle"]
            and latest["process_incarnation"] == d["processIncarnation"] == res["endpointIncarnation"]
            and res["worktreeId"] == w["worktreeId"] and not info.get("handedOnTo")
            and not info.get("server") and not info.get("coordinatedFrom"), "派发或终端归属已变")
    owned_rows = [v for v in s["sessions"].values() if v["runtime"] == r["runtime"]
                  and v["term"] == res["terminalHandle"] and v["instance"] == res["endpointIncarnation"]
                  and v["tree"] == res["worktreeId"] and v.get("native")
                  and (v.get("custody") or {}).get("dispatch") == dispatch]
    require(len(owned_rows) == 1, "未核实受保护的员工记录")
    worker = owned_rows[0]
    c = worker["custody"]
    require(worker["creator"] == r["id"]
            and not any(worker.get(k) for k in ("pending", "mailPending", "stopFence", "stopPlan", "continuing", "abandonFence"))
            and c["run"] == pin["runId"] and c["task"] == source["id"] and c["owner"] == dispatch
            and c["coordinator"] == r["term"] and c["generation"] == pin["generation"]
            and c["endpoint"] == worker["instance"] and worker["common"] == r["common"]
            and worker.get("continuedFrom", []) == res["priorOwnerDispatchIds"],
            "原派发身份、创建者或主管已变，需复核交接")
    if running:
        require(not worker.get("busy") and w["state"] in ("active", "ready") and d["capabilityRevokedAt"] is None
                and res["ownershipState"] == "owned" and res["releaseState"] == "retained"
                and res["retainedReason"] == "user_requested",
                "需先由主管 worker-keep-open --dispatch " + dispatch + " 留任并复核，交付前再开审核")
    else:
        require(w["state"] == "succeeded" and d["status"] == "completed", "尚无成功交付")
    if worker["status"] == "active":
        require(can_manage(s, r["id"], worker["id"]) and worker["manager"] == r["id"]
                and res["ownershipState"] == "owned", "员工已释放或转出，请核对退出记录")
        verify(worker, True)
    else:
        require(not running, "员工已退出，不能事后新增审核")
        _departed(host, worker, r, pin, info)
    return res["terminalHandle"]


def _report(pin, source, dispatch, term):
    """A reopened native task may retain the *old* worker_report."""
    require(source["status"] == "completed" and source.get("result"), "尚无本次成功交付")
    try:
        report = decode(source["result"].encode())
    except (AttributeError, ValueError) as exc:
        raise Refused("缺少原生员工交付记录") from exc
    require(isinstance(report, dict) and report.get("provenance") == "worker_report"
            and report.get("outcome") == "succeeded", "非员工成功交付")
    message = token(report.get("messageId"))
    require(dispatch not in pin["returned"] and message not in pin["returned"].values(),
            "上次交付已退回，请等待补做")
    require(report.get("reportedBy") == report.get("completedBy") == term, "最新派发与交付人不符")
    return message


def delivery(s, r, host, pin, source, dispatch):
    require(source["status"] == "completed" and source.get("result"), "尚无本次成功交付")
    term = _attempt(s, r, host, pin, source, dispatch)
    return _report(pin, source, dispatch, term)


def _gate(r, pin, rows):
    source = rows[pin["taskId"]]
    owned(source, r, pin["generation"])
    matches = [t for t in rows.values() if t.get("spec") == pin["spec"]
               and t["id"] == pin.get("reviewId", t["id"])]
    require(len(matches) == 1, "未确认唯一审核任务，请 team review recover " + source["id"]
            + " 核对原请求 " + pin["request"])
    gate = matches[0]
    owned(gate, r, pin["generation"])
    require(deps(gate["deps"]) == {source["id"]}, "审核任务身份或依赖已变")
    return source, gate


def _consistent(pin, gate):
    require((not pin.get("approved") and gate["status"] in ("pending", "ready"))
            or (pin.get("approved") and gate["status"] == "completed" and gate.get("result") == pin["approved"]),
            "原生审核状态与桥记录不符")


def reconcile(s, r, pin, rows):
    """Recover a lost response only from a unique native operation marker."""
    source, gate = _gate(r, pin, rows)
    pending = pin.get("pending")
    if pending:
        if pending["action"] == "return":
            require(source["status"] == "ready" and source["result"].startswith(pending["marker"])
                    and gate["status"] == "ready", "未证实补做请求 " + pending["request"])
            pin["returned"][pending["dispatch"]] = pending["message"]
        elif pending["action"] == "approve":
            require(gate["status"] == "completed" and gate["result"] == pending["marker"],
                    "未证实验收请求 " + pending["request"])
            pin["approved"] = pending["marker"]
        else:
            require(pending.get("phase") in (None, "issued") and gate["status"] in ("pending", "ready"),
                    "审核任务与原请求状态冲突，需人工核对")
        if pending["action"] in ("approve", "return") and pending.get("decision"):
            pin["decision"] = pending["decision"]
            # The opening epoch remains in the decision. Only an actual supervisor
            # decision pins the appointment used for subsequent delivery checks.
            pin["managerEpoch"] = pending["decision"]["epoch"]
        pin["reviewId"] = gate["id"]
        del pin["pending"]
        commit(s)
    _consistent(pin, gate)
    return dict(runId=pin["runId"], taskId=source["id"], reviewId=gate["id"],
                taskStatus=source["status"], reviewStatus=gate["status"], returns=len(pin["returned"]))


def _digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def closeout_pin(s, b):
    pins = [p for p in s.get("reviews", ()) if p["runtime"] == b["runtime"]
            and p["runId"] == b["run"] and p["taskId"] == b["task"]]
    require(len(pins) <= 1, "审核记录不唯一")
    return pins[0] if pins else None


def check_closeout(r, b, rows, pin, epoch, *, allow_return=False, unfinished=False):
    """Read only. Never recover a pending decision or enter the live management path."""
    prefix = "主管验收 " + b["task"] + " "
    gates = [t["id"] for t in rows.values() if (t.get("spec") or "").startswith(prefix)
             and b["task"] in deps(t["deps"])]
    if pin is None:
        require(not gates, "缺少对应的审核记录")
        return
    decision = pin.get("decision") or {}
    dispatch = b["dispatch"]
    require(not pin.get("pending") and pin.get("manager") == r["id"]
            and epoch and (pin.get("managerEpoch") == epoch
                           or (unfinished and epoch == r["epoch"] and _carried_open(r, pin, dispatch)))
            and type(pin.get("generation")) is int and pin["generation"] == r["reader"]["generation"]
            and pin.get("reviewId") and gates == [pin["reviewId"]]
            and pin.get("request") and pin.get("spec") == prefix + pin["request"],
            "审核未完成、证据不足或归属已变")
    source, gate = _gate(r, pin, rows)
    _consistent(pin, gate)
    require(gate.get("dispatch_id") is None and gate.get("assignee_handle") is None
            and source.get("dispatch_id") in (None, dispatch), "审核任务或源任务派发已变")
    if unfinished:
        # A stopped/failed attempt has no successful delivery to approve. Leave
        # the gate intact and never use this exception after manager departure.
        require(not pin.get("approved") and not gate.get("result")
                and dispatch not in pin["returned"] and decision.get("dispatch") != dispatch
                and (gate["status"] == "pending" or (gate["status"] == "ready" and pin["returned"])),
                "未核实原待审任务")
        return
    # A valid independent promotion can precede approval on the same reader.
    # Both the opening and the decision epochs were pinned before the update.
    require(decision.get("openedEpoch") and decision.get("epoch") == epoch
            and decision.get("dispatch") == dispatch and decision.get("request")
            and decision.get("message") and decision.get("digest") == _digest(source.get("result")),
            "审核后任期、原交付或退回记录变化")
    if pin.get("approved"):
        require(pin["approved"] == "ccbox approve " + dispatch + " " + decision["request"]
                and decision["message"] == _report(pin, source, dispatch, b["term"]),
                "验收标记与该派发交付不符")
    else:
        require(allow_return and gate["status"] == source["status"] == "ready"
                and not gate.get("result") and pin["returned"].get(dispatch) == decision["message"]
                and source["result"].startswith("ccbox return " + dispatch + " " + decision["request"] + " "),
                "未核实本次退回补做")


def _issue_open(s, r, host, pin, rows):
    """Only an explicitly recoverable operation may cross the send boundary."""
    run, key, request = pin["runId"], pin["taskId"], pin["request"]
    op = pin["pending"]
    uncertain = "原请求 " + request + " 可能已生效，请保留现场并由 Owner 核实，禁止重复建审核任务"
    require(pin.get("managerEpoch") == r["epoch"] and op["action"] == "open" and op["request"] == request
            and op.get("phase") in ("prepared", "rejected"), uncertain)
    if op["phase"] == "rejected":
        # A missing receipt is NOT a rejection. Only the original runtime's
        # explicit, request-bound effectsApplied=false can enter this path.
        bound = copy(host)
        bound.env = dict(host.env, ORCA_TERMINAL_HANDLE=r["term"])
        evidence = bound.call("orchestration", "request-show", "--request", request, "--full")
        require(evidence["requestId"] == request and evidence["state"] == "absent"
                and set(evidence) <= {"requestId", "state", "interpretation"}
                and op["before"] == _digest(rows) == _digest(tasks(host, r, run)), uncertain)
    require(not any(key in deps(t["deps"]) for t in rows.values()), "已有下游依赖，不能补建审核")
    owned(rows[key], r, pin["generation"])
    org_mail.authorize(s, r, host, run)
    op.update(phase="issued", before=_digest(rows))
    commit(s)  # a crash after this point is ambiguous even if request-show says absent
    try:
        receipt = host.call("orchestration", "task-create", "--spec", pin["spec"], "--task-title", "验收 "+key,
                            "--deps", json.dumps([key]), "--run", run, "--from", r["term"],
                            "--retry-request", request, "--full")
    except Refused as exc:
        if (isinstance(exc, NoEffects) and exc.request == request
                and exc.data.get("orchestrationRequestId") == request and exc.data.get("effectsApplied") is False):
            op["phase"] = "rejected"
            pin.setdefault("rejected", []).append(dict(request=request, rpc=exc.rpc, code=exc.code))
            commit(s)
        raise Refused("审核创建未确认，请 team review recover " + key + " 复核请求 " + request) from exc
    require(receipt["mutation"]["requestId"] == request, "请按源任务使用 team review show 复核")
    org_mail.authorize(s, r, host, run)
    return reconcile(s, r, pin, tasks(host, r, run))


def review(s, r, args):
    require(args and len(args) == {"open": 2, "show": 2, "recover": 2, "return": 4, "approve": 3}.get(args[0]),
            "review open|show|recover <任务> / return <审核任务> <派发> <理由> / approve <审核任务> <派发>")
    action, key, *extra = args
    token(key)
    run = (r.get("reader") or {}).get("id")
    require(run and run != r.get("inheritedMail")
            and not any(r.get(k) for k in ("busy", "pending", "stopFence", "continuing"))
            and r["role"] in ("leader", "director", "od"), "仅现任主管可审核本人 Run")
    host = verify(r, True)
    generation = org_mail.authorize(s, r, host, run)["consumer_generation"]
    rows = tasks(host, r, run)
    require(key in rows, "任务不属于当前 Run")
    pins = [p for p in s.get("reviews", []) if p["runtime"] == r["runtime"] and p["runId"] == run]
    pin = next((p for p in pins if key in (p["taskId"], p.get("reviewId"))), None)
    import org_fences
    org_fences.review(s,r,rows,pin["taskId"] if pin else key)
    request = str(uuid.uuid4())
    if action == "open" and pin is None:
        require(not any(rows[key]["spec"] == p["spec"] for p in pins),
                "不得对审核任务再建审核，请用原源任务编号复核")
        owned(rows[key], r, generation)
        require(rows[key]["status"] in ("ready", "dispatched", "pending")
                and not any(key in deps(t["deps"]) for t in rows.values()),
                "请在交付及建立下游依赖之前设置审核")
        spec = "主管验收 " + key + " " + request
        pin = dict(runtime=r["runtime"], runId=run, manager=r["id"], generation=generation, managerEpoch=r["epoch"],
                   taskId=key, spec=spec, request=request, returned={})
        if rows[key]["status"] == "dispatched":
            # Do not leave an unresolved pin for a dispatch that lacks retention.
            _attempt(s, r, host, pin, rows[key])
        s.setdefault("reviews", []).append(pin)
        pin["pending"] = dict(action=action, request=request, phase="prepared")
        commit(s)
        return _issue_open(s, r, host, pin, rows)
    else:
        require(pin and pin["manager"] == r["id"] and pin["generation"] == generation,
                "审核任务不属于当前主管及任期")
        if action == "recover":
            require(key == pin["taskId"], "请使用原受审任务编号")
            if not pin.get("reviewId") and not any(t["spec"] == pin["spec"] for t in rows.values()):
                if rows[key]["status"] == "dispatched":
                    _attempt(s, r, host, pin, rows[key])
                elif rows[key]["status"] == "completed":
                    # A retained worker can deliver after the prepared write.
                    # Do not create a gate for an unverifiable report.
                    latest = host.call("orchestration","dispatch-show","--task",key,"--full")["dispatch"]
                    delivery(s, r, host, pin, rows[key], token(latest["id"]))
                else:
                    require(rows[key]["status"] in ("ready","pending"), "原任务状态有变，请先核对交接")
                return _issue_open(s, r, host, pin, rows)
        result = reconcile(s, r, pin, rows)
        if action in ("show", "recover") or (action == "open" and key == pin["taskId"]):
            return result
        require(key == pin["reviewId"] and action in ("approve", "return")
                and result["reviewStatus"] == "ready", "请使用待验收的审核任务编号，不能重复验收")
        dispatch = token(extra[0])
        message = delivery(s, r, host, pin, rows[pin["taskId"]], dispatch)
        marker = "ccbox " + action + " " + dispatch + " " + request
        if action == "return":
            reason = extra[1].strip()
            require(reason and len(reason.encode()) <= 2000 and "\x00" not in reason, "需要补做理由")
            argv = ["task-update", "--id", pin["taskId"], "--status", "ready", "--result", marker+" "+reason]
        else:
            argv = ["task-update", "--id", key, "--status", "completed", "--result", marker]
        # Bind the decision before sending. Keep neither the report body nor the return reason.
        result_value = argv[-1] if action == "return" else rows[pin["taskId"]]["result"]
        decision = dict(request=request, dispatch=dispatch, message=message, epoch=r["epoch"],
                        openedEpoch=(pin.get("decision") or {}).get("openedEpoch", pin["managerEpoch"]),
                        digest=_digest(result_value))
        pin["pending"] = dict(action=action, request=request, marker=marker, dispatch=dispatch,
                              message=message, decision=decision)
    org_mail.authorize(s, r, host, run)
    commit(s)  # durable before the first potentially successful native write
    receipt = host.call("orchestration", *argv, "--run", run, "--from", r["term"],
                        "--retry-request", request, "--full")
    require(receipt["mutation"]["requestId"] == request, "请按源任务使用 team review show 复核")
    org_mail.authorize(s, r, host, run)
    return reconcile(s, r, pin, tasks(host, r, run))
