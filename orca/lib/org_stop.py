"""Leaf-first reclamation. Call under the registry lock, including the pre-send fence.

Orca stops by creatorDispatchId across Runs, including through *settled* nodes.
Release can close bound terminals even for an old number. Neither operation is
a probe. Never send either to discover what it would have done.
"""
from pathlib import Path
import uuid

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


def require_free(row, *, reviewing=False):
    require(not row.get("stopFence") and not row.get("stopPlan"), PENDING)
    require(reviewing or not row.get("continuing"), "正在续单，原主管请先 team continue-check 复核原请求")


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


def _descendants(host, dispatch):
    workers = _inventory(host)
    require(dispatch in workers, SCOPE)
    edges, shows = {}, {}
    for did, identity in workers.items():
        info = _show(host, did)
        d = info["dispatch"]
        require((d["runId"], d["taskId"]) == identity, SCOPE)
        if d["creatorDispatchId"] is not None:
            edges.setdefault(token(d["creatorDispatchId"]), []).append(did)
            shows[did] = info
    result, todo = {}, [dispatch]
    while todo:
        parent = todo.pop()
        for child in edges.get(parent, ()):
            require(child != dispatch and child not in result, SCOPE)
            todo.append(child)
            info = shows[child]
            # A historical handoff is inert only if the final owner, also a
            # descendant, has exited. Never follow that edge to *stop* it.
            w, res = info["worker"], info["terminalResource"]
            require(w["state"] in FINISHED and res and res["endpointId"] == host.runtime
                    and res["terminalHandle"] == w["agentTerminalHandle"]
                    and res["endpointIncarnation"] == info["dispatch"]["processIncarnation"]
                    and closed(host, info) and not cid_for(host, token(res["terminalHandle"])), SCOPE)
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


def _effects(host, info, b):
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
                    agents.append((e["id"], e["role"], e["action"]))
                elif e["kind"] == "setup":
                    require(e["action"] == "not_applicable" or
                            (e["action"] in ("skip","skipped") and e.get("requested") == "skip"
                             and e.get("effective") == "skip" and e.get("source") == "explicit_request"
                             and e.get("state") in ("not_configured","skipped")
                             and w["startOptions"]["setup"] == "skip"), SCOPE)
            require(agents == [(b["term"], "agent", "reused" if i else "created")]
                    or (items is w["residualResources"] and not agents), "存在其他关联终端，拒绝回收")


def _terminals(s, host, target, *, live):
    """No binding inventory in Orca. Reject unexplained tabs, even without an agent."""
    data = host.call("terminal", "list", "--worktree", selector({"instanceId":target["worktree"]}),
                     "--limit", "10000")
    items, scope = data["terminals"], data["hostScope"]
    require(data["truncated"] is False and data["totalCount"] == len(items)
            and scope["hostIds"] == ["local"] and scope["omittedHostIds"] == [], SCOPE)
    known = {v["term"]:v for v in s["sessions"].values() if v["runtime"] == host.runtime
             and v["tree"] == target["tree"] and v["status"] == "active"}
    seen = set()
    for item in items:
        term = token(item["handle"])
        require(item["worktreeId"] == target["tree"] and item["worktreePath"] == target["project"]
                and item["executionHostId"] == "local" and item["orphaned"] is False
                and term not in seen, SCOPE)
        if (item.get("verdict") == "exited" and item["connected"] is False
                and item.get("writable") is False):
            continue
        seen.add(term)
        require(term in known and item["connected"] is True
                and clean(item["ptyId"]) + ":" + token(item["incarnationId"]) == known[term]["instance"],
                "同树存在未核实的关联终端，拒绝回收")
    require(not live or target["term"] in seen, SCOPE)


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
            and actor["common"] == target["common"] and actor["runtime"] == b["runtime"]
            and b["creator"] == (actor["custody"]["dispatch"] if actor["native"] else None)
            and target.get("continuedFrom", []) == b["prior"]
            and target["native"] and c["dispatch"] == c["owner"] == b["dispatch"]
            and c["task"] == b["task"] and c["run"] == b["run"] == actor["reader"]["id"]
            and c["coordinator"] == actor["term"] and c["generation"] == actor["reader"]["generation"]
            and c["endpoint"] == target["instance"] == b["instance"] and target["tree"] == b["tree"],
            "员工待交接、忙碌或已不属于当前创建链")
    require(not any(v["status"] in ("active","closing") and v["native"]
                    and target["id"] in (v.get("creator"), v.get("manager"))
                    for v in s["sessions"].values()), SCOPE)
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


def begin(s, actor, host, sub, dispatch, info, args):
    require_free(actor)
    require(sub in (STOP, RELEASE) and "--retry-request" not in args and args.count("--dispatch")==1,
            "禁止重放停止或释放请求")
    b = _binding(info)
    require(b["dispatch"] == dispatch and host.runtime == b["runtime"])
    state = _live(sub, info)
    if sub == RELEASE and state == "succeeded":
        require(not any(pin["runtime"]==b["runtime"] and pin["runId"]==b["run"]
                        and pin["taskId"]==b["task"] and not pin.get("approved")
                        and dispatch not in pin["returned"] for pin in s.get("reviews",[])),
                "请先完成审核或退回补做，再释放这次交付")
    target = _target(s, actor, b)
    actor["stopPlan"] = dict(id=uuid.uuid4().hex, phase="prepared", sub=sub, binding=b, state=state,
                             actorEpoch=actor["epoch"], target=target["id"], epoch=target["epoch"],
                             cid=target["cid"])


def issue(s, actor, sub, did, term, resource, instance, cid):
    p = actor["stopPlan"]
    b = p["binding"]
    require(actor.get("busy") and p["phase"] == "prepared" and p["actorEpoch"] == actor["epoch"]
            and (sub,did,term,resource,instance,cid) ==
            (p["sub"],b["dispatch"],b["term"],b["resource"],b["instance"],p["cid"]), SCOPE)
    host = verify(actor, True)
    target = _target(s, actor, b)
    require((target["id"],target["epoch"],target["cid"]) == (p["target"],p["epoch"],cid))
    p["descendants"] = _descendants(host, did)
    verify(target, True)
    _terminals(s, host, target, live=True)
    info = _show(host, did)
    require(_binding(info) == b and _live(sub, info) == p["state"] and cid_for(host, term) == cid)
    _effects(host, info, b)
    authorize(s, actor, host, b["run"])
    p["phase"] = "issued"
    target["busy"] = target["stopFence"] = p["id"]
    commit(s)


def _receipt(actor, p, supplement=False):
    obj = decode(read(Path(actor["priv"]) / ("release.json" if supplement else "main.out")))
    result = obj["result"]
    require(obj["ok"] is True and obj["_meta"]["runtimeId"] == actor["runtime"]
            and result["dispatchId"] == p["binding"]["dispatch"]
            and result["mutation"]["replayed"] is False and token(result["mutation"]["requestId"]),
            "回执运行时、派发或请求身份不符")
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


def _check(s, actor, host, p, phase):
    target, b = s["sessions"][p["target"]], p["binding"]
    require(target.get("stopFence") == target.get("busy") == p["id"] and target["cid"] == p["cid"]
            and target["term"] == b["term"] and target["instance"] == b["instance"], PENDING)
    if target["status"] == "active":
        require(target["epoch"] == p["epoch"] and target["manager"] == actor["id"]
                and not target.get("pending"), PENDING)
    if phase != "docker":
        require(_descendants(host, b["dispatch"]) == p["descendants"], SCOPE)
    info = _show(host, b["dispatch"])
    require(_binding(info) == b and info["worker"]["state"] ==
            ("stopped" if p["sub"] == STOP else p["state"]), PENDING)
    t, cid = info["terminalResource"], cid_for(host, b["term"])
    if phase == "supplement":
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
        _effects(host, info, b)
        _terminals(s, host, target, live=status == "live")
        p["supplement"] = True
        commit(s)
    else:
        require(closed(host, info) and cid == (p["cid"] if phase == "docker" else ""), PENDING)


def _clear(s, actor, p):
    target = s["sessions"][p["target"]]
    del target["busy"], target["stopFence"], actor["stopPlan"]
    commit(s)


def finish(s, actor, phase):
    """Validate Orca before any supplemental release or fallback docker stop."""
    p = actor["stopPlan"]
    require(p["phase"] == "issued" and actor.get("busy") and p["actorEpoch"] == actor["epoch"]
            and phase in ("receipt", "supplement", "docker", "0"), PENDING)
    _receipt(actor, p)
    if phase == "receipt":
        return
    if p.get("supplement"):
        require(phase != "supplement", PENDING)
        _receipt(actor, p, True)
    host = verify(actor, True)
    authorize(s, actor, host, p["binding"]["run"])
    _check(s, actor, host, p, phase)
    if phase == "0":
        _clear(s, actor, p)


def end(s, actor):
    """An exception after issue leaves a durable fence, not permission to retry."""
    p = actor.get("stopPlan")
    if p and p["phase"] == "prepared":
        del actor["stopPlan"]
    elif p:
        p["phase"] = "unknown"


def reconcile(s, sid):
    """Owner-only. Query original endpoints, never repeat a native mutation."""
    actor = s["sessions"][sid]
    p = actor.get("stopPlan")
    require(p and (not actor.get("busy") or actor["status"] != "active"), "没有已结束的待复核请求")
    if p["phase"] == "prepared":
        del actor["stopPlan"]
        commit(s)
        return dict(issued=False)
    host = Local(actor["runtime"], actor["project"])
    _check(s, actor, host, p, "reconcile")
    _clear(s, actor, p)
    return dict(dispatch=p["binding"]["dispatch"], exited=True, receiptConfirmed=False)
