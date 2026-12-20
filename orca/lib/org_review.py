"""Optional approval via an Orca Task. This module never dispatches work.

Called under the team lock. Orca owns the task graph and all deliveries. The
host pins only authority, replay fences and native operation identities.
"""
import json
import uuid

import org_mail
from org_policy import can_manage
from org_state import commit, verify
from worktree_host import Refused, decode, local_scope, require, token


def deps(raw):
    try:
        values = decode(raw.encode())
    except (AttributeError, ValueError) as exc:
        raise Refused("需要 JSON 任务编号数组") from exc
    require(isinstance(values, list))
    return {token(v) for v in values}


def tasks(host, r, run):
    data = host.call("orchestration", "task-list", "--run", run, "--from", r["term"], "--full")
    rows = data["tasks"]
    by_id = {token(t["id"]): t for t in rows}
    require(data["runId"] == run and data["legacyReadOnly"] is False
            and len(by_id) == len(rows) == data["count"] and not data.get("hasMore")
            and all(t["run_id"] == run and deps(t["deps"]) <= by_id.keys() for t in rows),
            "当前 Run 的任务或依赖不完整")
    return by_id


def guard(s, r, host, args):
    """The raw orchestration path must not jump over an opt-in gate."""
    if (not s.get("reviews") or len(args) < 2 or args[0] != "orchestration"
            or args[1] not in ("worker-start", "task-update", "task-create")):
        return
    sub = args[1]
    target = org_mail.option(args, "--id" if sub == "task-update" else "--task")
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
        if not gate:
            require(source not in ancestry and not any(rows[k]["spec"] == pin["spec"] for k in ancestry),
                    "审核任务创建未确认，请 team review show " + source)
            continue
        require(target != gate, "审核任务只允许 team review 验收")
        require(source not in requested, "下游请依赖审核任务 " + gate)
        if target == source:
            require(not pin.get("pending") and not pin.get("approved") and (
                (sub == "worker-start" and rows[source]["status"] in ("ready", "failed"))
                or (sub == "task-update" and rows[source]["status"] == "failed"
                    and org_mail.option(args, "--status") == "ready" and "--result" not in args)),
                "受审任务须由员工交付，补做请使用 team review return")
        if gate in ancestry and sub != "task-create":
            require(pin.get("approved") and rows[gate]["status"] == "completed"
                    and rows[gate]["result"] == pin["approved"], "下游任务仍待主管验收")


def owned(task, r, generation):
    require(task["created_by_terminal_handle"] == r["term"]
            and task["created_by_process_incarnation"] == r["instance"]
            and task["created_by_run_generation"] == generation,
            "任务创建者、终端实例或消费代数已变")


def delivery(s, r, host, pin, source, dispatch):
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
    latest = host.call("orchestration", "dispatch-show", "--task", source["id"], "--full")["dispatch"]
    require(latest and latest["id"] == dispatch and latest["status"] == "completed"
            and latest["run_id"] == pin["runId"] and latest["task_id"] == source["id"]
            and latest["creator_handle"] == r["term"]
            and latest["assignee_handle"] == report["reportedBy"] == report["completedBy"],
            "请指定本主管派出的最新成功派发")
    info = host.call("orchestration", "worker-show", "--dispatch", dispatch, "--full")
    d, w, res = info["dispatch"], info["worker"], info["terminalResource"]
    if d["hostScope"] is not None:
        local_scope(d)
    require(d["status"] == "completed" and w["state"] == "succeeded"
            and d["id"] == w["dispatchId"] == res["ownerDispatchId"] == dispatch
            and d["runId"] == pin["runId"] and d["taskId"] == source["id"]
            and w["runtimeEpoch"] == res["endpointId"] == r["runtime"]
            and d["assigneeHandle"] == w["agentTerminalHandle"] == res["terminalHandle"] == report["reportedBy"]
            and latest["process_incarnation"] == d["processIncarnation"] == res["endpointIncarnation"]
            and res["worktreeId"] == w["worktreeId"] and not info.get("handedOnTo")
            and not info.get("server") and not info.get("coordinatedFrom"), "交付派发或终端归属已变")
    owned_rows = [v for v in s["sessions"].values() if v["runtime"] == r["runtime"]
                  and v["term"] == res["terminalHandle"] and v["instance"] == res["endpointIncarnation"]
                  and v["tree"] == res["worktreeId"] and v.get("native")
                  and (v.get("custody") or {}).get("dispatch") == dispatch]
    require(len(owned_rows) == 1, "未核实受保护的员工记录")
    worker = owned_rows[0]
    c = worker["custody"]
    require(can_manage(s, r["id"], worker["id"]) and worker["creator"] == worker["manager"] == r["id"]
            and not any(worker.get(k) for k in ("pending", "mailPending", "stopFence", "stopPlan", "continuing"))
            and c["run"] == pin["runId"] and c["task"] == source["id"] and c["owner"] == dispatch
            and c["coordinator"] == r["term"] and c["generation"] == pin["generation"]
            and c["endpoint"] == worker["instance"] and worker["common"] == r["common"],
            "员工已释放、转出或待交接，请先审核再释放")
    verify(worker, True)
    return message


def reconcile(s, r, pin, rows):
    """Recover a lost response only from a unique native operation marker."""
    source = rows[pin["taskId"]]
    owned(source, r, pin["generation"])
    matches = [t for t in rows.values() if t["spec"] == pin["spec"]
               and t["id"] == pin.get("reviewId", t["id"])]
    require(len(matches) == 1, "未确认唯一审核任务，请核对原请求 " + pin["request"])
    gate = matches[0]
    owned(gate, r, pin["generation"])
    require(deps(gate["deps"]) == {source["id"]}, "审核任务身份或依赖已变")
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
            require(gate["status"] in ("pending", "ready"), "审核任务状态异常")
        pin["reviewId"] = gate["id"]
        del pin["pending"]
        commit(s)
    require((not pin.get("approved") and gate["status"] in ("pending", "ready"))
            or (pin.get("approved") and gate["status"] == "completed" and gate["result"] == pin["approved"]),
            "原生审核状态与桥记录不符")
    return dict(runId=pin["runId"], taskId=source["id"], reviewId=gate["id"],
                taskStatus=source["status"], reviewStatus=gate["status"], returns=len(pin["returned"]))


def review(s, r, args):
    require(args and len(args) == {"open": 2, "show": 2, "return": 4, "approve": 3}.get(args[0]),
            "review open|show <任务> / return <审核任务> <派发> <理由> / approve <审核任务> <派发>")
    action, key, *extra = args
    token(key)
    run = (r.get("reader") or {}).get("id")
    require(run and run != r.get("inheritedMail")
            and not any(r.get(k) for k in ("busy", "pending", "stopFence", "stopPlan", "continuing"))
            and r["role"] in ("leader", "director", "od"), "仅现任主管可审核本人 Run")
    host = verify(r, True)
    generation = org_mail.authorize(s, r, host, run)["consumer_generation"]
    rows = tasks(host, r, run)
    require(key in rows, "任务不属于当前 Run")
    pins = [p for p in s.get("reviews", []) if p["runtime"] == r["runtime"] and p["runId"] == run]
    pin = next((p for p in pins if key in (p["taskId"], p.get("reviewId"))), None)
    request = str(uuid.uuid4())
    if action == "open" and pin is None:
        owned(rows[key], r, generation)
        require(rows[key]["status"] in ("ready", "dispatched", "pending")
                and not any(key in deps(t["deps"]) for t in rows.values()),
                "请在交付及建立下游依赖之前设置审核")
        spec = "主管验收 " + key + " " + request
        pin = dict(runtime=r["runtime"], runId=run, manager=r["id"], generation=generation,
                   taskId=key, spec=spec, request=request, returned={})
        s.setdefault("reviews", []).append(pin)
        argv = ["task-create", "--spec", spec, "--task-title", "验收 " + key,
                "--deps", json.dumps([key])]
        pin["pending"] = dict(action=action, request=request)
    else:
        require(pin and pin["manager"] == r["id"] and pin["generation"] == generation,
                "审核任务不属于当前主管及任期")
        result = reconcile(s, r, pin, rows)
        if action == "show" or (action == "open" and key == pin["taskId"]):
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
        pin["pending"] = dict(action=action, request=request, marker=marker, dispatch=dispatch, message=message)
    org_mail.authorize(s, r, host, run)
    commit(s)  # durable before the first potentially successful native write
    receipt = host.call("orchestration", *argv, "--run", run, "--from", r["term"],
                        "--retry-request", request, "--full")
    require(receipt["mutation"]["requestId"] == request, "请按源任务使用 team review show 复核")
    org_mail.authorize(s, r, host, run)
    return reconcile(s, r, pin, tasks(host, r, run))
