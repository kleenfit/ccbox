"""Owner-only, point-in-time diagnostics. A report is never a stop capability."""
import os
import re
import time

import org_lineage
import org_mail
import org_recovery
import org_resources
import org_state as db
import org_stop as stop
from worktree_host import require

ERRORS = org_recovery.ERRORS + (AttributeError, OverflowError)
FENCES = ("busy", "stopFence", "stopPlan", "transfer", "continuing", "mailPending", "inheritedMail")


def fields(row, *keys):
    return {k: row[k] for k in keys if k in row}


def unsettled_child(s, row):
    return next((r["id"] for r in s["sessions"].values()
                 if r.get("native") and r.get("creator") == row["id"] and
                 (r["status"] not in ("lost", "closed") or not r.get("lastCloseout")
                  or not (r.get("custody") or {}).get("dispatch")
                  or r["lastCloseout"].get("dispatch") != r["custody"]["dispatch"]
                  or r.get("stopFence") or r.get("stopPlan"))), None)


def outstanding(s, row, *, ending=None):
    sid = row["id"]
    starts = [dict(fields(v, "id", "state", "at"), key=k)
              for k, v in s.get("starts", {}).items()
              if v.get("state") in ("pending", "authorized") and
              (v.get("actor") == sid or v.get("session") == sid)]
    c = row.get("custody") or {}
    reviews = [fields(p, "manager", "runId", "taskId", "reviewId")
               for p in s.get("reviews", ()) if not p.get("approved")
               and (p.get("manager") == sid or (c and p.get("runtime") == row.get("runtime")
               and p.get("runId") == c.get("run") and p.get("taskId") == c.get("task")
               and c["dispatch"] not in p.get("returned", {})))]
    blockers = []
    if row.get("abandonFence"):
        op=s.get("abandonRequests",{}).get(row["abandonFence"]) or {}
        blockers.append(("已撤派，原进程和挂载可能仍在" if op.get("state")=="abandoned"
                         else "撤派结果未知，不得再发") + "，原主管 team abandon-check "+op.get("request","?"))
    if row.get("pending") and not (row["status"] == "closing" and
                                   row["pending"] == "已冻结，等待核实原容器退出"):
        blockers.append("待交接，原关系不授予控制权")
    if starts:
        blockers.append("启动请求未结，请核对原请求，不重派")
    if reviews:
        blockers.append("审核未结，交付不等于验收")
    if any(row.get(k) for k in FENCES):
        blockers.append("存在在途、冻结或邮箱交接，禁止重复发起")
    job = row.get("job") or {}
    state = job.get("state")
    if ending is not None:
        require(ending and job.get("id") == ending and state in ("working", "submitted"),
                "独立任务编号或状态变化")
    elif job and state not in ("accepted", "terminated"):
        blockers.append("独立任务进行中" if state == "working" else
                        "已交付，待在职验收或离线后由 Owner 明确终止" if state == "submitted" else "独立任务状态不明")
    if not row.get("native"):
        child = unsettled_child(s, row)
        if child:
            blockers.append("原生创建链尚未核实退出，保留主管，先复核 " + child)
    return starts, reviews, blockers


def before_close(s, row, *, ending=None):
    """Called again on the locked, live registry. Never consume preview output."""
    require(not row.get("native") and not row.get("custody"), "原生派发须先按最新派发号逐级释放")
    blockers = outstanding(s, row, ending=ending)[2]
    require(not blockers, "，".join(blockers))


def check_loss(s, row):
    """A missed leave can revoke one independent appointment, never stop a process."""
    require(row["status"] == "active" and row.get("root") == str(db.ROOT)
            and not row.get("native") and not row.get("custody") and not row.get("lastCloseout")
            and not any(row.get(k) for k in FENCES)
            and not any(r is not row and (r.get("cid") == row["cid"] or
                        (r.get("runtime"), r.get("term")) == (row["runtime"], row["term"]))
                        for r in s["sessions"].values()), "非独立会话、身份重复或操作未决")
    # depart would detach every live direct report. A pending independent
    # job stays on this SID for a separate Owner decision after the loss.
    starts, reviews, _ = outstanding(s, row)
    require(not starts and not reviews and not row.get("pending") and not unsettled_child(s, row)
            and not any(r.get("manager") == row["id"] and r["status"] not in ("lost", "closed")
                        for r in s["sessions"].values()), "启动、审核或下属未结，不能单独确认失联")
    require(db.bridge_gone(row), "原桥仍可能在线")
    host = db.Local(row["runtime"], row["project"])
    original = None
    for _ in range(2):
        org_resources._identity(host, row)
        org_resources._tree(host, row, org_resources.selector(dict(instanceId=row["worktree"])))
        require(not host.native(row["term"]) and org_resources._terminal(host, row)["state"] == "exited",
                "原终端或原生归属已变")
        state = org_resources._container(host, row)["state"]
        require(state in ("absent", "running") and original in (None, state)
                and stop.cid_for(host, row["term"]) == (row["cid"] if state == "running" else ""),
                "原容器身份或状态发生变化")
        original = state
    require(db.bridge_gone(row), "桥接身份已变化")


def check_resolution(s, row, *, ending=None):
    """Negative evidence for one independent SID. Never claim or accept a job."""
    rec = row.get("recovery") or {}
    if rec.get("claim"):
        # A confirmed resume keeps its ticket forever. It moved no job or authority.
        ticket = s["starts"].get(rec["claim"], {})
        new = s["sessions"].get(rec.get("resumedBy"), {})
        proof = new.get("recovery") or {}
        require(new and new is not row and ticket.get("state") == "started"
                and ticket.get("actor") == proof.get("resumedFrom") == row["id"]
                and ticket.get("session") == new["id"] == rec["resumedBy"]
                and ticket.get("cid") == new["cid"] != row["cid"]
                and proof.get("outcome") == "confirmed", "续接未确认，先核实原请求")
    require(row["status"] in ("closing", "lost") and row.get("root") == str(db.ROOT)
            and row["id"] not in s["starts"],
            "旧桥、恢复或操作未结，不可按 SID 注销")
    before_close(s, row, ending=ending)
    host = db.Local(row["runtime"], row["project"])
    for _ in range(2):
        require(org_resources._terminal(host, row)["state"] == "exited"
                and not stop.cid_for(host, row["term"])
                and org_resources._container(host, row)["state"] == "absent",
                "未证实原引擎、完整容器消失和原 PTY 退出")
    t = org_recovery.terminal(host, row)
    require(t["connected"] is False and t["writable"] is False
            and t["ptyId"] + ":" + t["incarnationId"] == row["instance"], "原终端已变化")


def record(row, kind, confirmed, *, release=None):
    # cid_for only excludes a *running* labelled container. Actual absence,
    # PTY exit and workspace activity must each be rechecked separately.
    row["lastCloseout"] = dict(at=time.time(), operation=kind, receiptConfirmed=confirmed,
                               runningBinding=False, release=release,
                               dispatch=(row.get("custody") or {}).get("dispatch"))


def _bridge(row):
    try:
        if db.marked(row) and type(row["pid"]) is int and row["pid"] > 1:
            os.kill(row["pid"], 0)
            return "marker_and_pid"
    except ProcessLookupError:
        return "missing"
    except ERRORS:
        pass
    return "unknown"


def _native(s, row, item, host, inventory, selected):
    """Compare the latest resource owner and Task, including after continuation."""
    c = row["custody"]
    did = c["dispatch"]
    require(inventory[did] == (c["run"], c["task"]))
    info = stop._show(host, did)
    t = info["terminalResource"]
    if t.get("retainedReason") == "user_kept":
        item["blockers"].append("user_kept，用户保留，禁止回收")
        return
    b = stop._binding(info)
    creator = s["sessions"][row["creator"]]
    require((b["run"], b["task"], b["runtime"], b["term"], b["instance"], b["tree"], b["prior"]) ==
            (c["run"], c["task"], row["runtime"], row["term"], row["instance"], row["tree"],
             row.get("continuedFrom", [])) and c["owner"] == did and c["endpoint"] == row["instance"]
            and b["creator"] == (creator.get("custody") or {}).get("dispatch")
            and creator["runtime"] == row["runtime"] and c["coordinator"] == creator["term"])
    stop.latest(host, creator, b)
    state = info["worker"]["state"]
    item["native"] = dict(worker=state, release=t["releaseState"], retained=t.get("retainedReason"),
                          observed=info["observation"]["status"], creatorDispatch=b["creator"])
    if t["releaseState"] == "released":
        require(t["ownershipState"] == "released" and state in stop.FINISHED)
        if not row.get("lastCloseout"):
            item["unknown"].append("原生显示已释放，原回执和实际退出待核实")
            if selected:
                stop.settlement(s, row["id"])
                item["actions"].append(dict(actor="Owner", action="release-check", sid=row["id"],
                        condition="无原请求时仅复核已释放的员工，证据齐全后记账，不发送释放"))
        return
    if state not in stop.FINISHED:
        if info["observation"]["status"] != "live" or not info["observation"].get("exactWorker"):
            item["unknown"].append("派发未结，员工在线身份未知")
        return
    if state=="abandoned":
        if not row.get("abandonFence"):
            item["blockers"].append("撤派记录缺失，请核对原生请求和原终端，禁止推断已释放")
        return
    item["blockers"].append(("已交付" if state == "succeeded" else "派发已结算") +
                            "未释放，保留留任或续单选择，禁止用 worker-stop 探测")
    if not selected or item["unknown"] or item["reviews"] or item["starts"]:
        return
    # Read-only preflight only. A real request must repeat the whole fence.
    stop.require_free(creator,scoped=True)
    stop.fences.separate(s,creator,row)
    require(not creator.get("busy") and stop._target(s, creator, b) is row)
    db.eligible(s, creator)
    leader = db.verify(creator, True)
    db.verify(row, True)
    org_mail.authorize(s, creator, leader, b["run"])
    proposal = stop.plan(s, creator, leader, stop.RELEASE, did, info,
                         ["orchestration", stop.RELEASE, "--dispatch", did])
    stop._descendants(leader, did, s=s)
    stop._terminals(s, leader, row, live=True)
    fresh = stop._show(leader, did)
    require(stop.cid_for(leader, row["term"]) == row["cid"] and stop._binding(fresh) == b
            and stop._live(stop.RELEASE, fresh) == state)
    stop._effects(leader, fresh, b)
    org_mail.authorize(s, creator, leader, b["run"])
    stop._check_task(s, creator, leader, proposal, fresh)
    item["actions"].append(dict(actor=creator["id"], action="worker-release", dispatch=did,
                                condition="确认无需留任或续单后，由本届直属主管重新核验"))


def _normal_exit(s, row, rec):
    """An original container wait is history, never a release or sleep receipt."""
    dep = row.get("departure") or {}
    created, ended, exited = row.get("created"), rec.get("endedAt"), rec.get("exitAt")
    return (row["role"] == "worker" and row["status"] == "lost" and row.get("mode") == "run"
            and row.get("native") is False and row.get("manager") is None
            and not any(row.get(k) for k in ("creator", "job", "custody", "reader", "lastCloseout"))
            and rec.get("source") == "container" and rec.get("engine") and rec.get("containerStart")
            and re.fullmatch("[0-9a-f]{64}", row.get("cid") or "") is not None
            and not any(rec.get(k) for k in ("unconfirmed", "claim", "attached", "handedTo", "resumedBy", "resumedFrom"))
            and rec.get("handoff") is False and "previousManager" in rec and rec["previousManager"] is None
            and rec.get("previousRole") == row["role"] and rec.get("previousEpoch")
            and rec["previousEpoch"] == dep.get("epoch") and dep.get("children") == []
            and type(rec.get("exitCode")) is int and rec["exitCode"] == 0
            and all(type(t) in (int, float) and created <= t <= time.time() for t in (created, ended, exited))
            and not any(any(p.get("target")==row["id"] for p in stop.fences.plans(r)) or
                        r.get("manager") == row["id"] or
                        (r.get("native") and r.get("creator") == row["id"] and not r.get("lastCloseout"))
                        for r in s["sessions"].values()))


def _decision(s, row, task):
    """Historical decision for this dispatch. Never grant a task-wide approval."""
    did = task.get("dispatch")
    if not did:
        return None
    pins = [p for p in s.get("reviews", ()) if p.get("runtime") == row.get("runtime")
            and p.get("runId") == task.get("run") and p.get("taskId") == task.get("task")]
    if not pins:
        return None
    if len(pins) != 1:
        return "unknown"
    pin = pins[0]
    if did in pin.get("returned", {}):
        return "returned"
    if pin.get("pending"):
        return "unknown"
    if pin.get("approved"):
        return "approved" if (pin.get("decision") or {}).get("dispatch") == did else "unknown"
    return "pending"


def _item(s, row, selected, inventories, *, related=False):
    sid, status = row["id"], row["status"]
    rec, plan = row.get("recovery") or {}, row.get("stopPlan") or {}
    starts, reviews, blockers = outstanding(s, row)
    unknown, actions = [], [dict(actor="Owner", action="handover", sid=sid)]
    legacy = row.get("root") != str(db.ROOT)
    task = fields(row.get("custody") or {}, "run", "task", "dispatch", "generation")
    task.update(fields(row.get("job") or {}, "id", "state"))
    decision = _decision(s, row, task)
    bridge = _bridge(row)
    result = dict(id=sid, role=row["role"], status=status, manager=row.get("manager"),
                  creator=row.get("creator"), legacy=legacy, hostRoot=row.get("root"),
                  client=row.get("agent"), clientVersion=rec.get("version"), task=task,
                  registeredAt=row.get("created"), evidenceAt=time.time(), bridge=bridge,
                  run=(row.get("reader") or {}).get("id"), starts=starts, reviews=reviews,
                  previousDispatches=row.get("continuedFrom", []),
                  jobAccepted=(row.get("job") or {}).get("state") == "accepted" if row.get("job") else None,
                  reviewDecision=decision,
                  reviewApproved=(decision == "approved") if task.get("task") else None,
                  stopRequest=fields(plan, "id", "phase", "target", "sub", "releaseReceipt"),
                  stopRequests=[stop.summary(p) for p in stop.fences.plans(row) if p.get("binding") and p.get("sub")],
                  frozen=[k for k in FENCES if row.get(k)], lastCloseout=row.get("lastCloseout"),
                  blockers=blockers, unknown=unknown, actions=actions, native=None)
    if legacy:
        unknown.append("旧桥或旧版本恢复依赖，保留原检出、镜像与卷，不能跨版本接管")
    if status == "active" and bridge != "marker_and_pid":
        unknown.append("在职登记与桥接活性未能同时核实，可能已断链")
    if row.get("manager"):
        manager = s["sessions"].get(row["manager"], {})
        if manager.get("status") != "active" or manager.get("pending") or _bridge(manager) != "marker_and_pid":
            unknown.append("直属主管失联或待交接，请从原主管 SID 核对完整链")
    if (not legacy and not blockers and bridge != "marker_and_pid" and _normal_exit(s, row, rec)):
        result.update(disposition="normal_exit", exitCode=0, exitAt=rec["exitAt"],
                      recovery=dict(mode="blocked", status="正常退出"))
    elif status in ("closing", "lost") and not row.get("lastCloseout"):
        blockers.append("关闭未确认" if status == "closing" else "登记失联，不代表员工或容器退出")
    if plan and (not row.get("busy") or status != "active") and not legacy:
        for entry in stop.fences.plans(row):
            actions.append(dict(actor="Owner", action="stop-check", sid=sid, request=entry.get("id"),
                                condition="仅复核这一笔原请求，可解除对应冻结"))
    if row.get("mailPending"):
        blockers.append("邮箱接任只转收信权，不转员工或停止权")
    if row.get("continuing"):
        blockers.append("续单需由在职原主管按原请求 continue-check，禁止重派")
    if row.get("native") and not row.get("manager") and status == "active":
        unknown.append("当前主管未知，禁止接管")
    if row.get("reader") and row.get("mailPending") and row["mailPending"] != org_mail.REVIEW:
        blockers.append("Owner 可先核实同仓空闲接任者、读者和代数，再评估 transfer-mail")
    if related and row.get("native") and not row.get("lastCloseout"):
        unknown.append("关联派发只列登记，请按此 SID 核验原生状态")
    if row.get("native") and not legacy and not related and (
            selected or status in ("active","closing") or not row.get("lastCloseout")):
        try:
            host = db.Local(row["runtime"], row["project"])
            if host.runtime not in inventories:
                inventories[host.runtime] = None
                inventories[host.runtime] = stop._inventory(host)
            _native(s, row, result, host, inventories[host.runtime], selected)
        except ERRORS:
            if decision == "approved":
                result["reviewApproved"] = None
            unknown.append("最新任务、审核、任期、终端或跨 Run 派发范围未知，禁止停止或释放")
    if selected:
        resources = result["resources"] = org_resources.inspect(row, deadline=db.read_deadline())
        unknown.extend(resources["unknown"])
        if result.get("disposition") == "normal_exit":
            if (resources["container"]["state"] != "absent" or resources["terminal"]["state"] != "exited"
                    or resources["bridge"]["state"] == "observed"):
                result["disposition"] = "unverified"
                unknown.append("有正常退出记录，当前容器、原终端或桥状态仍待核实")
            return result
        if resources["terminal"]["state"] != "exited" or resources["container"]["state"] != "absent":
            actions[:] = [a for a in actions if a["action"] != "release-check"]
        if (unknown or resources["terminal"]["state"] != "live" or
                resources["container"]["state"] != "running" or resources["bridge"]["state"] != "observed"):
            actions[:] = [a for a in actions if a["action"] != "worker-release"]
        if (not legacy and not row.get("native") and not row.get("custody") and not (starts or reviews or plan)
                and not any(row.get(k) for k in FENCES)):
            if status == "active" and bridge != "marker_and_pid" and resources["terminal"]["state"] == "exited":
                try:
                    check_loss(s, row)
                except ERRORS:
                    unknown.append("桥、原终端、容器或工作树未同时核实，保留在职登记")
                else:
                    actions.append(dict(actor="Owner", action="confirm-loss", sid=sid,
                        condition="resolve " + sid + " --confirm-loss，仅登记失联，随后重新核对恢复或结清条件"))
            if (status in ("lost", "closing") and resources["terminal"]["state"] == "exited"
                    and resources["container"]["state"] == "absent"):
                job = row.get("job") or {}
                ending = job.get("id") if job.get("state") in ("working", "submitted") else None
                try:
                    check_resolution(s, row, ending=ending)
                except ERRORS:
                    unknown.append("独立登记或原退出证据未通过复核，保留会话")
                else:
                    actions.append(dict(actor="Owner", action="end-job" if ending else "resolve", sid=sid,
                        condition=("resolve " + sid + " --end-job " + ending + "，保留交付，不验收、不注销")
                        if ending else "确认无需恢复后仅结清旧登记"))
            if status in ("lost","active") and rec:
                try:
                    mode, label, _ = org_recovery.decide(s, row)
                    result["recovery"] = dict(mode=mode, status=label)
                    if (mode in ("resume", "reconnect") and resources["terminal"]["state"] == "exited"
                            and resources["container"]["state"] == ("running" if mode == "reconnect" else "absent")):
                        actions.append(dict(actor="Owner", action="recover", sid=sid, mode=mode,
                                            condition="复核原写入者，实际操作重新检查"))
                    if (status == "lost" and rec.get("exitCode") not in (None,0,130,143)
                            and resources["container"]["state"] == "absent"):
                        blockers.append("只交接文件时由 Owner 核查新独立 Worker 和 handoff 条件")
                except ERRORS:
                    unknown.append("恢复条件未知，请核对 recovery --all")
    return result


def inspect(s, sid=None):
    rows = s["sessions"]
    require(sid is None or sid in rows, "未找到完整会话 SID，范围未知")
    relations, unknown = org_lineage.inspect(s, sid) if sid else ([], [])
    if not rows:
        unknown.append("无宿主登记，现场状态未知")
    if not sid:
        missing = {p.get("manager") for p in s.get("reviews", []) if not p.get("approved")}
        missing.update(p.get("actor") for p in s.get("starts", {}).values()
                       if p.get("state") in ("pending","authorized"))
        if missing - rows.keys():
            unknown.append("有未结审核或启动请求缺少主管登记")
    # Bound external calls and repeated registry scans. A specific SID
    # never waits for the native inventories of its historical subordinates.
    ids = [sid] + [item["id"] for item in relations] if sid else list(rows)
    if len(ids) > 256:
        unknown.append("登记范围过大，仅展开 256 条，其余未知，请用完整 SID 单独复核")
        ids = ids[:256] if sid else ids[-256:]
        relations = relations[:255]
    items, inventories, normal = [], {}, []
    for key in ids:
        if key not in rows:
            continue
        require(key == rows[key]["id"])
        item = _item(s, rows[key], key == sid, inventories, related=bool(sid and key != sid))
        if not sid and item.get("disposition") == "normal_exit":
            normal.append(item)
        elif sid or item["blockers"] or item["unknown"]:
            items.append(item)
        if item["unknown"]:
            unknown.append(key + " 有未知项")
    for runtime, inventory in inventories.items():
        if inventory is None:
            continue
        try:
            # Readers cannot fence external Orca writers. A changed page or
            # later Run invalidates any authority suggestion from this view.
            host = db.Local(runtime, str(db.ROOT))
            require(stop._inventory(host) == inventory)
        except ERRORS:
            unknown.append("派发分页或运行时已变化，原生状态未知")
            for item in items:
                if rows[item["id"]].get("runtime") == runtime and rows[item["id"]].get("native"):
                    item["native"] = None
                    if item["reviewApproved"]:
                        item["reviewApproved"] = None
                    item["unknown"].append("原生清单复核不一致")
                    item["actions"] = [a for a in item["actions"] if a["action"] == "handover"]
    if not sid and not items:
        unknown.append("仅查宿主登记，未登记的资源和工作区活动未知")
    return dict(version=s["version"], evidenceAt=time.time(), sessions=items, normalExits=normal, relations=relations,
                unknown=unknown, scope="仅限宿主登记，按完整 SID 查资源。未知项保留，禁止据此批量清理。",
                risk="Orca 可沿创建链跨 Run 递归停止，须由现任主管先叶子后主管，历史关系不授权")
