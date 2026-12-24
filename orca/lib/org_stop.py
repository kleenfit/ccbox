"""Leaf-first reclamation. Call under the registry lock, including the pre-send fence.

Orca stops by creatorDispatchId across Runs, including through *settled* nodes.
Release can close bound terminals even for an old number. Neither operation is
a probe. Never send either to discover what it would have done.
"""
from pathlib import Path
import time
import uuid
import subprocess

import org_fences as fences

import org_review
import terminal_scope as scope
from grant_dispatch import cid_for
from org_mail import authorize
from org_policy import can_manage
from org_state import Local, commit, verify
from worktree_dispatch import closed, confirm_exit
from worktree_host import Refused, clean, decode, local_scope, read, require, selector, token

STOP = "worker-stop"
RELEASE = "worker-release"
FINISHED = ("succeeded", "failed", "abandoned", "stopped")
SCOPE = "无法核实完整停止范围，请先由现任主管逐个回收下级"
PENDING = "回收尚未确认，请 Owner 在 Mac 上用 ccbox lead stop-check 复核原主管会话，勿重试"


def require_free(row, *, reviewing=False, scoped=False):
    require(not row.get("stopFence") and (scoped or not fences.plans(row)), PENDING)
    require(reviewing or not row.get("continuing"), "正在续单，原主管请先 team continue-check 复核原请求")


def gate_scope(s,actor,host,args):
    """Extra restriction, never a grant. Every allowed request still goes through the normal policy."""
    from org_mail import option
    from worktree_host import Host
    if (args in (["--help"],["--version"]) or args[:2]==["skills","get"]
            or (len(args)>1 and args[0]=="worktree" and args[1] in ("list","show"))):
        return
    require(len(args)>1 and args[0]=="orchestration",fences.WAIT)
    sub=args[1]
    if sub in ("worker-show","worker-read","worker-list","run-list","run-show","run-current",
               "dispatch-show","task-list","brief","request-show") or args[2:]==["--help"]:
        return
    if sub=="check" and "--peek" in args and not set(args).intersection(("--ack","--retry-request","--all")):
        return
    if sub in (STOP,RELEASE):
        return  # plan and issue re-check the exact employee and graph
    if sub=="worker-keep-open":
        b=_binding(_show(host,token(option(args,"--dispatch"))))
        fences.separate(s,actor,_target(s,actor,b))
        return
    if sub=="reply":
        return  # reply_scope binds and fences the exact original sender
    require(sub in ("worker-start","task-create") and not set(args).intersection(("--for","--retry-request")),
            fences.WAIT)
    refs={token(option(args,k)) for k in ("--task","--parent") if k in args}
    if "--deps" in args:
        refs.update(org_review.deps(option(args,"--deps")))
    if refs:
        rows=org_review.tasks(host,actor,actor["reader"]["id"])
        fences.dependencies(s,actor,rows,refs)
    if sub=="worker-start":
        requested=option(args,"--worktree")
        require(requested or "--retry-of" not in args,fences.WAIT)
        tree=actor["tree"]
        if requested not in (None,"current","new-child"):
            value=requested if requested.startswith(("id:","identity:wt2:local:")) else "id:"+requested
            row=host.call("worktree","show","--worktree",value)["worktree"]
            require(Host.validate(host,row)=="manageable" and value in ("id:"+row["id"],selector(row)),fences.WAIT)
            tree=row["id"]
        fences.tree(s,actor,tree,option(args,"--task"),option(args,"--retry-of"))


def _show(host, dispatch):
    info = host.call("orchestration", "worker-show", "--dispatch", token(dispatch), "--full")
    require(info["dispatch"]["id"] == info["worker"]["dispatchId"] == dispatch)
    return info


def _inventory(host):
    """Unbound, all Runs. The list's parent task is NOT a stop edge."""
    result, cursors, args = {}, set(), []
    total = None
    for _ in range(100):
        data = host.call("orchestration", "worker-list", "--full", "--limit", "100", *args)
        page = data["page"]
        require(data["scope"]["source"] == "all" and not data.get("truncated")
                and type(page["total"]) is int and total in (None, page["total"]), SCOPE)
        total = page["total"]
        for item in data["workers"]:
            did = token(item["dispatchId"])
            require(did not in result and item["projection"]["host"] == {"kind":"local", "id":"local"},
                    SCOPE)
            result[did] = token(item["runId"]), token(item["taskId"])
        if page["hasMore"] is False:
            require(len(result) == total and not page.get("nextCursor"), SCOPE)
            return result
        cursor = clean(page["nextCursor"])
        require(page["hasMore"] is True and cursor not in cursors and data["workers"], SCOPE)
        cursors.add(cursor)
        args = ["--cursor", cursor]
    raise Refused(SCOPE)


def _settled_owner(s, host, shows, parent, child, info, checked):
    """1.4.313 moves the only resource to the last explicit continuation.

    A null resource alone says nothing about exit. The same recorded employee,
    creation edge, native effects, released final resource and exact historical
    ownership list must agree, even if only the *new* child is seen first.
    """
    r = info["terminalResource"]
    if r is not None and not r.get("priorOwnerDispatchIds") and r["ownerDispatchId"] == child:
        return info
    owners = [x for x in shows.values() if x["terminalResource"] and
              x["terminalResource"]["ownerDispatchId"] == x["dispatch"]["id"] and
              child in [x["dispatch"]["id"], *x["terminalResource"]["priorOwnerDispatchIds"]]]
    require(s and len(owners) == 1, SCOPE)
    final = owners[0]
    b = _binding(final)
    require(b["creator"] == parent and b["prior"] and b["runtime"] == host.runtime
            and all(k in shows and shows[k]["dispatch"]["creatorDispatchId"] == parent
                    and shows[k]["dispatch"]["status"] == "completed"
                    and shows[k]["worker"]["state"] == "succeeded" for k in b["prior"]), SCOPE)
    if b["dispatch"] not in checked:
        rows = [v for v in s["sessions"].values() if v["runtime"] == b["runtime"]
                and (v.get("custody") or {}).get("dispatch") == b["dispatch"]]
        require(len(rows) == 1, SCOPE)
        row = rows[0]
        manager = s["sessions"].get(row["creator"])
        c = row["custody"]
        done = row.get("lastCloseout") or {}
        require(manager and (manager.get("custody") or {}).get("dispatch") == parent
                and row.get("continuedFrom") == b["prior"] and row["native"]
                and row["status"] in ("closed","lost") and done.get("dispatch") == b["dispatch"]
                and done.get("release") == final["terminalResource"]["releaseState"] == "released"
                and final["terminalResource"]["ownershipState"] == "released"
                and c["coordinator"] == manager["term"] and c["owner"] == b["dispatch"]
                and c["endpoint"] == row["instance"] and (c["task"],c["run"]) == (b["task"],b["run"])
                and all(row[k] == b[k] for k in ("term","tree","instance")), SCOPE)
        _effects(host, final, b)
        checked.add(b["dispatch"])
    return final


def _descendants(host, dispatch, *, expected=None, s=None):
    workers = _inventory(host)
    require(dispatch in workers and (expected is None or
            workers[dispatch] == (expected["run"], expected["task"])), SCOPE)
    edges, shows = {}, {}
    for did, identity in workers.items():
        info = _show(host, did)
        d = info["dispatch"]
        require((d["runId"], d["taskId"]) == identity, SCOPE)
        if d["creatorDispatchId"] is not None:
            edges.setdefault(token(d["creatorDispatchId"]), []).append(did)
            shows[did] = info
    result, todo, checked = {}, [dispatch], set()
    while todo:
        parent = todo.pop()
        for child in edges.get(parent, ()):
            require(child != dispatch and child not in result, SCOPE)
            todo.append(child)
            info = shows[child]
            # A historical handoff is inert only if the final owner, also a
            # descendant, has exited. Never follow that edge to *stop* it.
            owner = _settled_owner(s, host, shows, parent, child, info, checked)
            w, res = info["worker"], owner["terminalResource"]
            require(w["state"] in FINISHED and res and res["endpointId"] == host.runtime
                    and res["terminalHandle"] == w["agentTerminalHandle"]
                    and res["endpointIncarnation"] == info["dispatch"]["processIncarnation"]
                    and closed(host, owner) and not cid_for(host, token(res["terminalHandle"])), SCOPE)
            result[child] = dict(creatorDispatchId=parent, state=w["state"],
                                 resource=token(res["id"]), owner=token(res["ownerDispatchId"]))
    require(all(v["owner"] in result for v in result.values()) and _inventory(host) == workers, SCOPE)
    return result


def _binding(info):
    d, w, t = info["dispatch"], info["worker"], info["terminalResource"]
    require(t and not info.get("handedOnTo") and not info.get("coordinatedFrom") and not info.get("server")
            and d["id"] == w["dispatchId"] == t["ownerDispatchId"]
            and w["runtimeEpoch"] == t["endpointId"]
            and w["worktreeId"] == t["worktreeId"]
            and d["assigneeHandle"] == w["agentTerminalHandle"] == t["terminalHandle"]
            and d["processIncarnation"] == t["endpointIncarnation"]
            and info["observation"].get("terminalHandle", t["terminalHandle"]) == t["terminalHandle"]
            and t.get("retainedReason") != "user_kept", "旧号、保留终端或派发归属不明")
    if d.get("hostScope") is not None:
        local_scope(d)
    prior = t["priorOwnerDispatchIds"]
    require(isinstance(prior, list) and len(set(prior)) == len(prior) and d["id"] not in prior
            and t["originDispatchId"] == (prior[0] if prior else d["id"])
            and d["followUpOf"] is None, "终端续单链不符")
    return dict(dispatch=token(d["id"]), run=token(d["runId"]), task=token(d["taskId"]),
                creator=d["creatorDispatchId"], resource=token(t["id"]), prior=prior,
                term=token(t["terminalHandle"]), instance=clean(t["endpointIncarnation"]),
                runtime=token(t["endpointId"]), tree=clean(t["worktreeId"]))


def _effects(host, info, b, *, phase="view"):
    """The terminal resource follows the current owner; bindings use the origin."""
    chain = b["prior"] + [b["dispatch"]]
    for i, did in enumerate(chain):
        item = info if did == b["dispatch"] else _show(host, did)
        d, w = item["dispatch"], item["worker"]
        if did != b["dispatch"]:
            require(w["state"] in FINISHED and w["agentTerminalHandle"] == b["term"]
                    and d["processIncarnation"] == b["instance"] and d["runId"] == b["run"]
                    and d["creatorDispatchId"] == b["creator"]
                    and d["followUpOf"] is None
                    and d["assigneeHandle"] == b["term"] and w["runtimeEpoch"] == b["runtime"]
                    and w["worktreeId"] == b["tree"]
                    # 1.4.313 moves the resource entirely to the new owner.
                    # Only the CURRENT resource + the bridge lineage may
                    # account for an absent resource on a settled ancestor.
                    and (item["terminalResource"] is None or
                         item["terminalResource"]["id"] == b["resource"]), SCOPE)
        for items in (w["effects"], w["residualResources"]):
            agents = []
            for e in items:
                if "hostScope" in e:
                    local_scope(e)
                if e["kind"] == "terminal":
                    if e["id"] != b["term"] or e["role"] != "agent":
                        scope.block(phase, "bound", e["id"])
                    agents.append((e["id"], e["role"], e["action"]))
                elif e["kind"] == "setup":
                    require(e["action"] == "not_applicable" or
                            (e["action"] in ("skip","skipped") and e.get("requested") == "skip"
                             and e.get("effective") == "skip" and e.get("source") == "explicit_request"
                             and e.get("state") in ("not_configured","skipped")
                             and w["startOptions"]["setup"] == "skip"), SCOPE)
            require(agents == [(b["term"], "agent", "reused" if i else "created")]
                    or (items is w["residualResources"] and not agents), "存在其他关联终端，拒绝回收")


def _terminals(s, host, target, *, live, settlement=False, phase="view"):
    tree = scope.tree_of(target)
    items = scope.inventory(host, tree, phase)
    scope.compare(s, host, tree, items, phase, target=target, live=live,
                  settlement=settlement, pins=scope.prior(s, target))


def _target(s, actor, b):
    matches = [row for row in s["sessions"].values() if row["status"] == "active"
               and row["runtime"] == b["runtime"] and row["term"] == b["term"]]
    require(len(matches) == 1, "找不到完整的在职员工记录")
    target = matches[0]
    require_free(target)
    c = target["custody"]
    require(not actor.get("continuing") and not target.get("busy")
            and not target.get("pending") and not target.get("mailPending")
            and not target.get("inheritedMail") and not actor.get("pending")
            and not actor.get("mailPending") and not actor.get("inheritedMail")
            and can_manage(s, actor["id"], target["id"])
            and target["manager"] == target["creator"] == actor["id"]
            and target.get("managerEpoch") == actor["epoch"]
            and actor["common"] == target["common"] and actor["runtime"] == b["runtime"]
            and b["creator"] == (actor["custody"]["dispatch"] if actor["native"] else None)
            and target.get("continuedFrom", []) == b["prior"]
            and target["native"] and c["dispatch"] == c["owner"] == b["dispatch"]
            and c["task"] == b["task"] and c["run"] == b["run"] == actor["reader"]["id"]
            and c["coordinator"] == actor["term"] and c["generation"] == actor["reader"]["generation"]
            and c["endpoint"] == target["instance"] == b["instance"] and target["tree"] == b["tree"],
            "员工待交接、忙碌或已不属于当前创建链")
    from org_closeout import unsettled_child
    require(not unsettled_child(s, target), SCOPE)
    require(not any(v["status"] in ("active","closing") and v["native"]
                    and target["id"] in (v.get("creator"), v.get("manager"))
                    for v in s["sessions"].values()), SCOPE)
    require(not any(pin.get("manager") == target["id"] and not pin.get("approved")
                    for pin in s.get("reviews", ())) and not target.get("transfer")
            and not actor.get("transfer") and not any(
                op.get("actor") == target["id"] and op["state"] in ("pending", "authorized")
                for op in s.get("starts", {}).values()), "下级审核或在途请求仍未结")
    return target


def _live(sub, info):
    state, t = info["worker"]["state"], info["terminalResource"]
    require((sub == STOP and state in ("active", "ready"))
            or (sub == RELEASE and state in FINISHED),
            "只停止活动派发，已结算请核实后用 worker-release")
    require(t["ownershipState"] == "owned" and (t["releaseState"] == "not_requested"
            or (t["releaseState"] == "retained" and t["retainedReason"] == "user_requested"))
            and info["observation"]["status"] == "live" and info["observation"]["exactWorker"] is True,
            "终端已释放、正在回收或身份不明")
    return state


def _kept(info):
    return any(record.get(flag) for record in
               (info, info["worker"], info["terminalResource"], info["worker"].get("startOptions") or {})
               for flag in ("keepOpen", "keepOpenByDefault"))


def _unretained(info):
    t = info["terminalResource"]
    return (t["ownershipState"] == "owned" and t["releaseState"] == "not_requested"
            and "retainedReason" in t and t["retainedReason"] is None and not _kept(info))


def begin(s, actor, host, sub, dispatch, info, args):
    proposal = plan(s, actor, host, sub, dispatch, info, args)
    fences.assign(actor,dict(proposal, id=uuid.uuid4().hex, createdAt=time.time()))


def plan(s, actor, host, sub, dispatch, info, args):
    """Read-only preflight shared with the selected SID view."""
    require_free(actor,scoped=True)
    require(sub in (STOP, RELEASE) and "--retry-request" not in args and args.count("--dispatch")==1,
            "禁止重放停止或释放请求")
    b = _binding(info)
    require(b["dispatch"] == dispatch and host.runtime == b["runtime"])
    state = _live(sub, info)
    target = _target(s, actor, b)
    fences.separate(s,actor,target)
    require(all(p["binding"]["resource"]!=b["resource"] for p in fences.plans(actor)),PENDING)
    p = dict(phase="prepared", sub=sub, binding=b, state=state,
             actorEpoch=actor["epoch"], target=target["id"], epoch=target["epoch"],
             cid=target["cid"], unretainedStop=sub == STOP and _unretained(info))
    pin = org_review.closeout_pin(s, b)
    if pin is not None:
        p["reviewDigest"] = org_review._digest(pin)
    require(not target.get("abandonFence") and state!="abandoned",
            "撤派后原生不会释放活终端。保留原进程和挂载，先 team abandon-check 核对原请求")
    if _successful_release(p):
        _check_task(s, actor, host, p, info)
    return p


def latest(host, actor, b):
    dispatch = host.call("orchestration", "dispatch-show", "--task", b["task"], "--full")["dispatch"]
    require(dispatch and dispatch["id"] == b["dispatch"] and dispatch["run_id"] == b["run"]
            and dispatch["task_id"] == b["task"] and dispatch["creator_handle"] == actor["term"]
            and dispatch["assignee_handle"] == b["term"] and dispatch["process_incarnation"] == b["instance"],
            "该任务已换派发或创建人、终端实例变化，取消操作")
    return dispatch


def _successful_release(p):
    return p["sub"] == RELEASE and p["state"] == "succeeded"


def _check_task(s, actor, host, p, info, *, reconcile=False):
    """A successful release and Owner settlement share the same read-only gate."""
    b = p["binding"]
    if not reconcile and not _successful_release(p):
        latest(host, actor, b)
        return
    departed = actor["status"] != "active"
    rows = org_review.tasks(host, None if departed else actor, b["run"])
    current = latest(host, actor, b)
    pin = org_review.closeout_pin(s, b)
    require(p.get("reviewDigest") == (org_review._digest(pin) if pin is not None else None),
            "审核记录发生变化")
    task = rows.get(b["task"])
    require(task and task.get("dispatch_id") in (None, b["dispatch"]), "原任务缺失或已换派发")
    org_review.check_closeout(actor, b, rows, pin, p["actorEpoch"], allow_return=_successful_release(p),
                              unfinished=not _successful_release(p) and not departed)
    if not reconcile and pin is None:
        # No opt-in gate. Still detect a native gate whose local record vanished.
        return
    require(current["status"] == info["dispatch"]["status"], "原任务或派发已变")
    if p["sub"] == STOP or p["state"] == "stopped":
        # Orca 1.4.313 blocks the task when stopping its active dispatch.
        require((task["status"], current["status"]) in
                (("blocked", "failed"), ("failed", "failed"), ("stopped", "stopped")), PENDING)
    elif pin is not None and _successful_release(p):
        # A return resets only the source task. The old dispatch stays completed.
        require(current["status"] == "completed", "未核实最新交付")
        if not reconcile:
            _original_run(s, actor, host, b["run"])
    else:
        require(task["status"] == current["status"] and task["status"] not in
                ("pending", "ready", "dispatched")
                and (p["state"] != "succeeded" or task["status"] == "completed")
                and (pin is None or (not departed and task["status"] in ("failed", "abandoned"))), PENDING)


def _live_container(host,row):
    import org_recovery
    rec=row.get("recovery") or {}
    require(row.get("mode")=="run" and not rec.get("unconfirmed") and rec.get("engine"),
            "缺少原员工的引擎及挂载证据")
    org_recovery.match_runtime(host,row)
    facts=org_recovery.container(host,row,rec["volume"])
    require(facts and all(rec.get(k)==v for k,v in facts.items()), "容器启动时间、镜像或挂载已变")
    return org_review._digest(facts)


def _pins(row):
    rec=row.get("recovery") or {}
    return {k:rec.get(k) for k in ("image","containerStart","volumeIdentity","mountIdentity")}


def issue(s, actor, sub, did, term, resource, instance, cid, auto_release=None, *, wire=False):
    p = actor["stopPlan"]
    b = p["binding"]
    require(actor.get("busy") and p["phase"] == "prepared" and p["actorEpoch"] == actor["epoch"]
            and (sub,did,term,resource,instance,cid) ==
            (p["sub"],b["dispatch"],b["term"],b["resource"],b["instance"],p["cid"]), SCOPE)
    host = verify(actor, True)
    target = _target(s, actor, b)
    require((target["id"],target["epoch"],target["cid"]) == (p["target"],p["epoch"],cid))
    if actor.get("stopBacklog"):
        from copy import copy
        others=copy(actor)
        others["stopBacklog"]=dict(actor["stopBacklog"])
        fences.remove(others,p)
        fences.separate(s,others,target)
    p["descendants"] = _descendants(host, did, s=s)
    require(not set(p["descendants"]).intersection(
        prior["binding"]["dispatch"] for prior in actor.get("stopBacklog",{}).values()),SCOPE)
    verify(target, True)
    info = _show(host, did)
    require(_binding(info) == b and _live(sub, info) == p["state"] and cid_for(host, term) == cid)
    require(not target.get("abandonFence") and p["state"]!="abandoned",PENDING)
    _effects(host, info, b, phase="stop")
    authorize(s, actor, host, b["run"])
    _check_task(s, actor, host, p, info)
    # Bind the two native observations and lifecycle.sh's intervening retention
    # decision. A later not_requested observation alone is not proof of intent.
    p["unretainedStop"] = (p.get("unretainedStop") is True and auto_release == "0"
                           and sub == STOP and not b["prior"] and _unretained(info))
    rec = target.get("recovery", {})
    if rec.get("engine"):
        p["engine"] = rec["engine"]
    from org_policy import _snapshot
    p["appointment"] = dict(actor=actor["id"], instance=actor["instance"], cid=actor["cid"],
                            manager=_snapshot(actor), worker=_snapshot(target), reader=dict(actor["reader"]),
                            offset=len(s.get("events", ())))
    if wire:
        p["containerPin"]=_live_container(host,target)
        require(p["containerPin"]==org_review._digest(_pins(target)),SCOPE)
        p["nativeRequest"]=str(uuid.uuid4())
        p["releaseRequest"]=str(uuid.uuid4())
    p["releaseAuthorized"]=(sub==STOP and auto_release=="1" and
                            info["terminalResource"].get("retainedReason")=="user_requested")
    _terminals(s, host, target, live=True, phase="stop")
    p["phase"] = "issued"
    p["issuedAt"]=time.time()
    target["busy"] = target["stopFence"] = p["id"]
    commit(s)
    if wire:
        return p["nativeRequest"]


def _receipt(actor, p, supplement=False):
    obj = decode(read(Path(actor["priv"]) / ("release.json" if supplement else "main.out")))
    result = obj["result"]
    require(obj["ok"] is True and obj["_meta"]["runtimeId"] == actor["runtime"], PENDING)
    return _validate_receipt(p,result,supplement)


def _validate_receipt(p,result,supplement=False):
    require(result["dispatchId"] == p["binding"]["dispatch"]
            and result["mutation"]["replayed"] is False and token(result["mutation"]["requestId"]),
            "回执运行时、派发或请求身份不符")
    key=p.get("releaseRequest" if supplement else "nativeRequest")
    require(not key or key==result["mutation"]["requestId"], "回执不是本次原请求")
    # A settled parent with processAction=none can still have killed a child.
    stopping = not supplement and p["sub"] == STOP
    expected = p["descendants"] if stopping else {}
    seen = set()
    for h in result.get("helpers", []):
        did = h["dispatchId"]
        require(did in expected and did not in seen and not h.get("lastError")
                and h["outcome"] == "already_finished" and h["state"] == expected[did]["state"]
                and h["creatorDispatchId"] == expected[did]["creatorDispatchId"],
                "原生停止波及意外下级或下级状态不明确")
        seen.add(did)
    require(seen == set(expected) and not result.get("helperStopError")
            and not result.get("lastError") and result["processAction"] in ("none","closed_agent_terminal"),
            "下级回执不完整或终端动作异常")
    if stopping:
        require(result["state"] == "stopped" and result["alreadySettled"] is False, "原派发停止状态不明")
    else:
        require(result["state"] in ("released","already_released"), "原派发未释放")
    return result


def _lost_request(s, actor, target, host, p):
    """Attest one issued request, never grant control across a change of epoch."""
    import org_closeout
    import org_policy
    import org_state
    pin = p.get("appointment") or {}
    ad, td = actor.get("departure") or {}, target.get("departure") or {}
    require(p.get("phase") in ("issued", "unknown") and p.get("engine")
            and p["engine"] == (target.get("recovery") or {}).get("engine")
            and actor["root"] == target["root"] == str(org_state.ROOT)
            and actor["status"] == target["status"] == "lost" and target.get("native")
            and actor.get("manager") is target.get("manager") is None
            and target["id"] == p["target"] and fences.select(actor,p["id"]) is p
            and ad.get("epoch") == p["actorEpoch"] and td.get("epoch")
            and pin.get("actor") == actor["id"] and pin.get("instance") == actor["instance"]
            and pin.get("cid") == actor["cid"] and actor["common"] == target["common"]
            and (not actor.get("busy") or (actor["busy"] is True and p["phase"] == "issued"))
            and not actor.get("stopFence") and not td.get("children")
            and not any((r.get("recovery") or {}).get(k) for r in (actor, target)
                        for k in ("claim", "resumedBy", "handedTo", "attached"))
            and not target.get("lastCloseout") and not target.get("stopPlan")
            and not any(r.get(k) for r in (actor, target) for k in
                        ("pending", "continuing", "transfer", "inheritedMail"))
            and not any(org_closeout.outstanding(s, target)[:2])
            and not any(target["id"] in (v.get("manager"), v.get("creator"))
                        and (v["status"] in ("active", "closing") or
                             (v.get("custody") or {}).get("dispatch") not in p["descendants"])
                        for v in s["sessions"].values()), PENDING)
    # Only these exact role events are possible since the issue fence. No
    # promotion, pending transfer (even if cancelled), or second handover.
    events = [e for e in s["events"][pin["offset"]:] if e.get("target") in (actor["id"], target["id"])
              and isinstance(e.get("after"), dict) and "role" in e["after"]]
    def ended(event, row, before, epoch):
        return (event["event"] == "失联" and event["target"] == row["id"]
                and event["before"] == before and event["after"] == org_policy._snapshot(row)
                and (event.get("stopRequest") == p["id"] or
                     (row is actor and p["id"] in event.get("stopRequests", ())))
                and row["departure"]["epoch"] == epoch
                and event.get("epochs") == [epoch, row["epoch"]])
    if target["id"] in ad["children"]:
        require(len(events) == 3, PENDING)
        move, parent, worker = events
        require(move["event"] == "待交接" and move["target"] == target["id"]
                and move.get("stopRequest") == p["id"] and move["before"] == pin["worker"]
                and move.get("epochs") == [p["epoch"], td["epoch"]] and td["epoch"] != p["epoch"]
                and move["after"] == dict(pin["worker"], manager=None, pending=org_policy.ORPHANED)
                and ended(worker, target, move["after"], td["epoch"]), PENDING)
    else:
        require(len(events) == 2, PENDING)
        worker, parent = events
        require(ended(worker, target, pin["worker"], p["epoch"]), PENDING)
    require(ended(parent, actor, pin["manager"], p["actorEpoch"]), PENDING)
    return _departed_generation(actor, host, p["binding"]["run"], p["actorEpoch"])


def _departed_generation(actor, host, run_id, epoch, *, require_exit=False):
    """Read the original Run by ID. Do not impersonate the departed coordinator."""
    import org_mail
    run = host.call("orchestration", "run-show", "--id", token(run_id), "--full")["run"]
    reader = actor["reader"]
    require(run["id"] == run_id and run["legacy"] == 0
            and type(run["consumer_generation"]) is int and type(reader["generation"]) is int
            and reader == org_mail.proof(dict(actor, epoch=epoch),
                                         dict(run, consumer_generation=reader["generation"])), PENDING)
    detached = run["coordinator_handle"] is None
    if detached:
        require(run["consumer_generation"] == reader["generation"] + 1, PENDING)
    else:
        require(run["coordinator_handle"] == actor["term"]
                and run["consumer_generation"] == reader["generation"], "原 Run 已转交或读者代数已变")
    if detached or require_exit:
        # Same one-step detachment as org_mail.transfer, plus positive proof
        # that the original manager's PTY and container have exited.
        import org_resources
        require(org_resources._terminal(host, actor)["state"] == "exited"
                and not cid_for(host, actor["term"])
                and org_resources._container(host, actor)["state"] == "absent", PENDING)
    return run["consumer_generation"]


def _original_run(s, actor, host, run_id):
    reader = actor["reader"]
    authorize(s, actor, host, run_id)
    run = host.call("orchestration", "run-show", "--id", token(run_id), "--full").get("run")
    require(run and run.get("id") == run_id and run.get("legacy") == 0
            and run.get("coordinator_handle") == actor["term"]
            and type(run.get("consumer_generation")) is int
            and run["consumer_generation"] == reader["generation"], PENDING)


def _active_request(s, actor, p):
    """Bracket settlement with the original live appointment and both Run views."""
    from org_policy import _snapshot
    pin = p.get("appointment") or {}
    reader = actor.get("reader") or {}
    run_id = p["binding"]["run"]
    require(pin.get("actor") == actor["id"] and pin.get("manager") == _snapshot(actor)
            and pin.get("instance") == actor["instance"] and pin.get("cid") == actor["cid"]
            and actor["epoch"] == p["actorEpoch"] and pin.get("reader") == reader
            and type(reader.get("generation")) is int and reader.get("id") == run_id
            and not any(actor.get(k) for k in ("pending", "inheritedMail", "continuing", "transfer")),
            PENDING)
    host = verify(actor, True)
    require(host.runtime == p["binding"]["runtime"], PENDING)
    _original_run(s, actor, host, run_id)
    return host


def _check(s, actor, host, p, phase):
    target, b = s["sessions"][p["target"]], p["binding"]
    require(target.get("stopFence") == target.get("busy") == p["id"] and target["cid"] == p["cid"]
            and target["term"] == b["term"] and target["instance"] == b["instance"], PENDING)
    if p.get("containerPin"):
        require(org_review._digest(_pins(target))==p["containerPin"],"原容器和挂载登记已改变")
    engine = p.get("engine") or (target.get("recovery") or {}).get("engine")
    if phase == "reconcile":
        require(engine and p.get("engine") == (target.get("recovery") or {}).get("engine"), PENDING)
    if engine:
        from worktree_dispatch import docker
        require(docker(host, "info", "-f", "{{.ID}}") == engine, PENDING)
    departed = actor["status"] != "active"
    if departed:
        require(phase == "reconcile", PENDING)
        observed_generation = _lost_request(s, actor, target, host, p)
    elif target["status"] == "active":
        require(target["epoch"] == p["epoch"] and target["manager"] == actor["id"]
                and not target.get("pending"), PENDING)
    elif phase == "reconcile" or target.get("departure"):
        require((target.get("departure") or {}).get("epoch") == p["epoch"], PENDING)
    original = actor["epoch"] if actor["status"] == "active" else (actor.get("departure") or {}).get("epoch")
    c = target["custody"]
    require(original == p["actorEpoch"] == target.get("managerEpoch") and target["creator"] == actor["id"]
            and target["runtime"] == actor["runtime"] == b["runtime"] and target["tree"] == b["tree"]
            and c["generation"] == actor["reader"]["generation"] and c["run"] == actor["reader"]["id"]
            and c["run"] == b["run"] and c["task"] == b["task"] and c["owner"] == c["dispatch"] == b["dispatch"]
            and c["endpoint"] == b["instance"] and c["coordinator"] == actor["term"]
            and target.get("continuedFrom",[]) == b["prior"], PENDING)
    from org_closeout import unsettled_child
    require(not unsettled_child(s, target)
            and _descendants(host, b["dispatch"], expected=b, s=s) == p["descendants"], SCOPE)
    info = _show(host, b["dispatch"])
    require(_binding(info) == b and info["worker"]["state"] ==
            ("stopped" if p["sub"] == STOP else p["state"]), PENDING)
    t, cid = info["terminalResource"], cid_for(host, b["term"])
    stopped_only = (p["sub"] == STOP and p["state"] in ("ready", "active")
                    and p.get("unretainedStop") is True and not p.get("supplement")
                    and _unretained(info))
    _check_task(s, actor, host, p, info, reconcile=phase == "reconcile")
    if phase == "receipt":
        return  # the native receipt may precede PTY and container exit
    if phase == "reconcile" or (phase=="0" and p.get("containerPin")):
        _effects(host, info, b, phase="pending")
        _terminals(s,host,target,live=False,settlement=True,phase="pending")
        _gone(host, target, info, stopped_only=stopped_only)
    if phase in ("supplement","docker") and p.get("containerPin") and cid:
        require(cid==p["cid"] and _live_container(host,target)==p["containerPin"],PENDING)
    if phase == "supplement":
        require(not p.get("nativeRequest") or (p.get("releaseAuthorized") and p.get("originalReceipt")),PENDING)
        require(p["sub"] == STOP and not p.get("supplement") and cid in ("", p["cid"])
                and t["ownershipState"] == "owned" and t["releaseState"] == "retained"
                and t["retainedReason"] == "user_requested", PENDING)
        status = info["observation"]["status"]
        if status == "identity_changed":
            require(not cid)
            confirm_exit(host, t)
        elif status == "live":
            require(cid and info["observation"]["exactWorker"] is True)
        else:
            require(status in ("exited","missing"))
        _effects(host, info, b, phase="supplement")
        _terminals(s, host, target, live=status == "live", phase="supplement")
        if p.get("containerPin") and status!="live":
            import org_resources
            require(org_resources._terminal(host,target)["state"]=="exited","原终端尚未证实退出")
            if not cid:
                require(org_resources._container(host,target)["state"]=="absent","原容器仍在或证据不足")
        p["supplement"] = True
        commit(s)
    else:
        require((t["releaseState"] == "released" or stopped_only)
                and closed(host, info) and cid == (p["cid"] if phase == "docker" else ""), PENDING)
        return (t["releaseState"], observed_generation) if departed else t["releaseState"]


def _clear(s, actor, p, release, confirmed):
    import org_closeout
    target = s["sessions"][p["target"]]
    org_closeout.record(target, p["sub"], confirmed, release=release)
    scope.forget(actor, p["binding"])
    target["lastCloseout"]["request"] = p["id"]
    if p.get("releaseReceipt"):
        target["lastCloseout"]["releaseReceipt"] = p["releaseReceipt"]
        if confirmed and p.get("receiptDigest"):
            target["lastCloseout"]["receiptDigest"] = p["receiptDigest"]
    for key in ("nativeRequest","releaseRequest","originalReceipt","supplementReceipt"):
        if key in p and (key!="releaseRequest" or p.get("supplement")):
            target["lastCloseout"][key]=p[key]
    actor.setdefault("stopHistory",{})[p["id"]]=dict(summary(p),state="settled",exited=True,
            receiptConfirmed=confirmed,releaseState=release,completedAt=time.time(),
            actorEpoch=p["actorEpoch"],next="已核实原实例退出，禁止重复停止或释放")
    del target["busy"], target["stopFence"]
    fences.remove(actor,p)
    s["version"] = s.get("version", 0) + 1
    commit(s)


def finish(s, actor, phase):
    """Validate Orca before any supplemental release or fallback docker stop."""
    p = actor["stopPlan"]
    require(p["phase"] == "issued" and actor.get("busy") and p["actorEpoch"] == actor["epoch"]
            and phase in ("receipt", "supplement", "docker", "0"), PENDING)
    try:
        result = _receipt(actor, p)
    except (Refused,KeyError,ValueError,TypeError,AttributeError):
        if p.get("nativeRequest"):
            p["receiptConflict"]=True
            commit(s)
        raise
    if phase == "receipt":
        stamped=stamp(result)
        require(p.get("originalReceipt",stamped)==stamped,PENDING)
        p["originalReceipt"]=stamped
        commit(s)
    if p.get("originalReceipt"):
        require(p["originalReceipt"]==stamp(result),PENDING)
    if _successful_release(p):
        # Each shell checkpoint reopens the registry. Preserve an authenticated
        # receipt before later reads can fail; it is not approval or exit proof.
        digest = org_review._digest(result)
        if phase == "receipt" and "receiptDigest" not in p and "releaseReceipt" not in p:
            p.update(receiptDigest=digest, releaseReceipt=result["state"])
            commit(s)
        require(p.get("receiptDigest") == digest and p.get("releaseReceipt") == result["state"], PENDING)
    elif phase == "receipt":
        return
    if p.get("supplement"):
        require(phase != "supplement", PENDING)
        extra=stamp(_receipt(actor, p, True))
        require(p.get("supplementReceipt",extra)==extra,PENDING)
        p["supplementReceipt"]=extra
        commit(s)
    host = verify(actor, True)
    authorize(s, actor, host, p["binding"]["run"])
    release = _check(s, actor, host, p, phase)
    if phase == "0":
        _clear(s, actor, p, release, True)


def end(s, actor):
    """An exception after issue leaves a durable fence, not permission to retry."""
    p = actor.get("stopPlan")
    if p and p["phase"] == "prepared":
        fences.remove(actor,p)
    elif p and p["phase"]=="issued":
        p["phase"] = "unknown"
        return p["id"]


def _gone(host, target, info, *, stopped_only=False):
    """A finished dispatch or missing label alone is insufficient for Owner settlement."""
    import org_resources
    resource = info["terminalResource"]
    require((resource["releaseState"] == resource["ownershipState"] == "released" or stopped_only)
            and not resource.get("retainedReason") and closed(host, info),"原生释放或停止及终端关闭尚未核实")
    require(org_resources._terminal(host, target)["state"] == "exited","原终端实例退出仍未核实")
    require(not cid_for(host,target["term"]),"原终端仍有容器或标签被复用")
    require(org_resources._container(host,target)["state"]=="absent","原引擎完整容器仍在或证据不足")


def _observed(s, actor, target, departed_epoch=None):
    """Reconstruct authority from the original appointment, never from the sidebar."""
    c = target["custody"]
    if departed_epoch is None:
        host = verify(actor, True)
        authorize(s, actor, host, c["run"])
        generation = actor["reader"]["generation"]
    else:
        import org_state as db
        require(db.bridge_gone(actor) and db.bridge_gone(target), "原主管或员工的桥仍可能在线")
        host = Local(actor["runtime"], actor["project"])
        generation = _departed_generation(actor, host, c["run"], departed_epoch, require_exit=True)
    info = _show(host, c["dispatch"])
    b = _binding(info)
    require(host.runtime == actor["runtime"] == target["runtime"] == b["runtime"]
            and b["creator"] == (actor.get("custody") or {}).get("dispatch")
            and c["dispatch"] == c["owner"] == b["dispatch"] and c["run"] == b["run"]
            and c["task"] == b["task"] and c["coordinator"] == actor["term"]
            and c["generation"] == actor["reader"]["generation"]
            and c["endpoint"] == target["instance"] == b["instance"]
            and target["term"] == b["term"] and target["tree"] == b["tree"]
            and target["common"] == actor["common"] and not b["prior"]
            and info["worker"]["state"] == "succeeded" and info["dispatch"]["status"] == "completed",
            "未核实本届原生员工、交付或最新归属")
    require(not _kept(info), "保留终端不能按自动释放结清")
    _effects(host, info, b)
    require(not _descendants(host, b["dispatch"], expected=b), SCOPE)
    rows = org_review.tasks(host, actor if departed_epoch is None else None, b["run"])
    task = rows.get(b["task"])
    require(task and task.get("dispatch_id") in (None, b["dispatch"]), "任务已重开或换派发")
    pin = org_review.closeout_pin(s, b)
    epoch = actor["epoch"] if departed_epoch is None else departed_epoch
    org_review.check_closeout(actor, b, rows, pin, epoch)
    if pin is None:
        pin = dict(runId=b["run"], managerEpoch=epoch, generation=c["generation"], returned={})
    if departed_epoch is None:
        message = org_review.delivery(s, actor, host, pin, task, b["dispatch"])
        latest(host, actor, b)
    else:
        # The original appointment is proved by the lost pair's departure records.
        # Do not call the live review path or clear the pending mailbox.
        require(latest(host, actor, b)["status"] == task["status"] == "completed",
                "原任务或派发状态已变化")
        if any(task.get(key) is not None for key in ("created_by_terminal_handle",
                "created_by_process_incarnation", "created_by_run_generation")):
            org_review.owned(task, actor, c["generation"])
        message = org_review._report(pin, task, b["dispatch"], b["term"])
    _gone(host, target, info)
    return b, message, generation, org_review._digest(task["result"])


def settlement(s, sid):
    """Check an observation without writing to the registry or accepting a task."""
    import org_closeout
    import org_state as db
    target = s["sessions"].get(sid)
    if target and target["status"] == "active":
        # The bridge may die before its exit trap. Stage departure privately
        # so that even the role event is discarded if any later check fails.
        from copy import deepcopy
        from org_policy import depart
        require(target.get("native") and target["manager"] == target.get("creator")
                and not org_closeout.outstanding(s, target)[2] and db.bridge_gone(target),
                "桥仍可能在线或有未决操作")
        staged = deepcopy(s)
        depart(staged, sid, "lost")
        result = settlement(staged, sid)
        require(db.bridge_gone(target), "复核期间桥接身份变化")
        return result
    require(target and target["id"] == sid and target["status"] == "lost"
            and target.get("native") and target.get("custody") and target["role"] == "worker"
            and target.get("creator") and not target.get("manager") and not target.get("reader")
            and not target.get("lastCloseout") and not target.get("continuedFrom")
            and not org_closeout.outstanding(s, target)[2], "仅可复核已离线且无未决操作的原生 Worker")
    actor = s["sessions"][target["creator"]]
    dep, rec = target.get("departure") or {}, target.get("recovery") or {}
    require(actor["id"] == target["creator"] and actor["root"] == target["root"] == str(db.ROOT)
            and dep.get("epoch") and dep["epoch"] == rec.get("previousEpoch")
            and dep.get("children") == [] and not any(
                any(p.get("target")==sid for p in fences.plans(r)) or
                sid in (r.get("creator"), r.get("manager")) or
                (r is not target and (r["cid"] == target["cid"] or
                 r["runtime"] == target["runtime"] and (r["term"] == target["term"] or
                 (r.get("custody") or {}).get("dispatch") == target["custody"]["dispatch"])))
                for r in s["sessions"].values()), "原任期、下属、终端或回收请求不明")
    if actor["status"] == "lost":
        import org_orphan
        epoch = org_orphan.appointment(s, actor, target)
    else:
        require(db.lead(actor) and actor["epoch"] == target["managerEpoch"]
                and not any(actor.get(k) for k in org_closeout.FENCES), "原主管任期或冻结状态变化")
        db.eligible(s, actor)
        epoch = None
    proof = _observed(s, actor, target, epoch)
    require(_observed(s, actor, target, epoch) == proof, "复核期间原生身份、读者或交付变化")
    # A separate pre-upgrade confirmation must compare the observed delivery
    # and generation as well as the dispatch. Never persist these private facts.
    binding = dict(proof[0], observed=proof[1:]) if epoch is not None else proof[0]
    return s, target, binding


def settle(s, sid):
    """Owner only, under the registry lock. Never consume a preview."""
    import org_closeout
    checked, target, b = settlement(s, sid)
    org_closeout.record(target, "release-check", False, release="released")
    creator = checked["sessions"][target["creator"]]
    if creator["status"] == "active":
        scope.forget(creator, b)
    target["lastCloseout"].update(resource=b["resource"], terminal="exited", container="absent")
    checked["version"] += 1
    commit(checked)
    if checked is not s:
        s.update(checked)
    return dict(sid=sid, dispatch=b["dispatch"], release="released", receiptConfirmed=False)


def stamp(result):
    """Copy only validated receipt facts before the bridge reuses main.out."""
    return dict(request=result["mutation"]["requestId"],state=result["state"],
                action=result["processAction"],digest=org_review._digest(result))


def summary(p):
    b=p["binding"]
    release=p["sub"]==RELEASE
    received=p.get("originalReceipt")
    issued=p.get("phase")!="prepared"
    return dict(request=p["id"],dispatch=b["dispatch"],sid=p["target"],operation=p["sub"],
                phase=p["phase"],issued=issued,receiptConfirmed=bool(received),
                originalRequest=p.get("nativeRequest"),originalReceipt=received,
                stop="not-requested" if release else "confirmed" if received else "unknown" if issued else "not-sent",
                release=("confirmed" if (release and received) or p.get("supplementReceipt") else
                         "unknown" if (release and issued) or p.get("supplement") else "not-sent"),
                releaseRequest=p.get("releaseRequest") if p.get("supplement") else None,
                authorizedSupplement=p.get("releaseAuthorized") is True)


def attest(s,actor,p):
    require(not p.get("receiptConflict"), "原始回执与身份或结果冲突，请 Owner 保全证据核对。勿重发")
    active=actor["status"]=="active"
    host=_active_request(s,actor,p) if active else Local(actor["runtime"],actor["project"])
    release=_check(s,actor,host,p,"reconcile")
    require(_check(s,actor,host,p,"reconcile")==release,PENDING)
    if active:
        _active_request(s,actor,p)
    else:
        release,_=release
    return release


def reconcile(s, sid, request=None, *, seconds=None):
    """Read the original endpoints; the only writes settle one proven registry fence."""
    actor=s["sessions"][sid]
    p=fences.select(actor,request)
    require(actor["id"]==sid and (not actor.get("busy") or actor["status"]!="active"),"原请求执行中")
    if p["phase"]=="prepared":
        fences.remove(actor,p)
        commit(s)
        return dict(issued=False)
    require(p["phase"] in ("issued","unknown") and p["sub"] in (STOP,RELEASE),PENDING)
    if seconds is not None:
        from org_state import read_window
        with read_window(seconds):
            release=attest(s,actor,p)
    else:
        release=attest(s,actor,p)
    if actor["status"]!="active":
        actor.pop("busy",None)
    confirmed=bool(p.get("originalReceipt") or (_successful_release(p) and p.get("receiptDigest")
                    and p.get("releaseReceipt") in ("released","already_released")))
    _clear(s,actor,p,release,confirmed)
    return dict(dispatch=p["binding"]["dispatch"],exited=True,releaseState=release,receiptConfirmed=confirmed)


def pending_status(s,a,p,reason):
    item=dict(summary(p),state="pending",exited=False,missing=reason,
              next="等原实例退出后 team stop-check "+p["id"]+"。仍不明请 Owner 按主管 SID 和原请求复核。Check the original request only. Do not resend.")
    try:
        from org_state import read_window
        with read_window(3):
            host=verify(a,True)
            b=p["binding"]
            authorize(s,a,host,b["run"])
            info=_show(host,b["dispatch"])
            require(_binding(info)==b,PENDING)
            t=info["terminalResource"]
            item.update(releaseState=t["releaseState"],owner=t["ownershipState"],
                        observedWorker=info["worker"]["state"],terminal=info["observation"]["status"])
            if (p.get("releaseAuthorized") and not p.get("supplement")
                    and t["releaseState"]=="retained" and t.get("retainedReason")=="user_requested"
                    and info["worker"]["state"]=="stopped" and p.get("originalReceipt")):
                # Do not suggest an additional release while its terminal scope is blocked.
                _effects(host, info, b, phase="supplement")
                _terminals(s, host, s["sessions"][p["target"]],
                           live=info["observation"]["status"] == "live", phase="supplement")
                item["next"]="Stop confirmed. Release not sent. 已核实原停止回执，释放未发。确认回收原留任终端可执行 team stop-release "+p["id"]
    except scope.Blocked as exc:
        item["missing"] = str(exc)
    except OBSERVE_ERRORS:
        pass
    return item


OBSERVE_ERRORS=(OSError,KeyError,IndexError,Refused,ValueError,TypeError,AttributeError,RuntimeError,subprocess.SubprocessError)


def status(s,a,args):
    """Original manager. An explicit key can confirm, never issue, an operation."""
    require(a["role"] in ("leader","director","od") and a["status"]=="active"
            and not a.get("pending") and not a.get("inheritedMail") and len(args)<=1,PENDING)
    if not args:
        return dict(pending=[summary(p) for p in fences.plans(a) if p["actorEpoch"]==a["epoch"]],
                    history=[v for v in a.get("stopHistory",{}).values() if v["actorEpoch"]==a["epoch"]][-20:])
    key=token(args[0])
    history=a.get("stopHistory",{}).get(key)
    if not history and not any(key in (p["id"],p["binding"]["dispatch"]) for p in fences.plans(a)):
        matches=[v for v in a.get("stopHistory",{}).values() if v["dispatch"]==key and v["actorEpoch"]==a["epoch"]]
        require(len(matches)==1,"请输入本人本届唯一的原请求号")
        history=matches[0]
    if history:
        require(history["actorEpoch"]==a["epoch"],PENDING)
        return history
    p=fences.select(a,key)
    require(a["epoch"]==p["actorEpoch"] and not a.get("busy"),PENDING)
    try:
        result=reconcile(s,a["id"],p["id"])
    except OBSERVE_ERRORS as exc:
        reason=str(exc) if isinstance(exc,Refused) else "宿主端点、分页、身份或退出证据不完整"
        return pending_status(s,a,p,reason)
    return a.get("stopHistory",{}).get(p["id"],result)


def automatic(s,a,key=None):
    """At most one pending operation per safe boundary; never issue a lifecycle RPC."""
    if a.get("busy") or a["status"]!="active" or not a.get("stopPlan") or a.get("continuing"):
        return None
    try:
        entries=fences.plans(a)
        p=fences.select(a,key) if key else min(entries,key=lambda item:item.get("checkedAt",0))
        if p["phase"]!="unknown" or a["epoch"]!=p["actorEpoch"]:
            return None
        return reconcile(s,a["id"],p["id"],seconds=12)
    except OBSERVE_ERRORS as exc:
        if "p" in locals() and p in fences.plans(a):
            p.update(checkedAt=time.time(), lastCheck="待核实" if not isinstance(exc,Refused) else str(exc)[:240])
            commit(s)
        return None


def supplement(s,a,key):
    """Explicit first release after a retained STOP. Ambiguous attempts can only be queried."""
    from org_mail import bound
    from org_state import eligible
    eligible(s,a)
    p=fences.select(a,token(key))
    require(p["id"]==key and p["phase"]=="unknown" and not a.get("busy") and a["status"]=="active"
            and p["sub"]==STOP and p.get("releaseAuthorized") is True and p.get("originalReceipt")
            and p["originalReceipt"]["state"]=="stopped" and not p.get("supplement") and p.get("releaseRequest"),
            "只允许原主管在原停止已确认、原留任回收已授权且释放从未发出时明确补齐首次释放")
    host=_active_request(s,a,p)
    b=p["binding"]
    require(not p.get("receiptConflict") and p.get("containerPin"),PENDING)
    from worktree_host import Host
    import worktree_dispatch
    scoped=Host(a["priv"],a["project"],a["runtime"],a["instance"],a["tree"],80,lazy=True)
    require(scoped.handle==a["term"] and str(scoped.common)==a["common"],SCOPE)
    # The nonblocking repository lock stays held through the single invocation.
    worktree_dispatch.bound(scoped,"supplement",b["dispatch"],p["cid"])
    _check(s,a,host,p,"supplement")
    # _check fsyncs the supplement barrier before this one and only invocation.
    try:
        res=bound(host,a).call("orchestration","worker-release","--dispatch",b["dispatch"],
                                "--retry-request",p["releaseRequest"],"--full")
        _validate_receipt(p,res,True)
        p["supplementReceipt"]=stamp(res)
        commit(s)
    except OBSERVE_ERRORS:
        pass
    return status(s,a,[key])
