"""Read-only Owner preflight. No messages, task descriptions or launch argv leave this module."""
import grant_paths
import org_mail
import org_lineage
import org_recovery as recovery
import org_review
from org_spawn import launch_data
from org_state import verify
from worktree_dispatch import containers
from worktree_host import local_scope, require, selector, token


def _fields(record, *keys):
    return {k: record[k] for k in keys if k in record}


def _extra(row):
    rec = row.get("recovery", {})
    return [[mode, path] for mode, path in rec.get("mounts", []) + rec.get("delegated", [])
            if mode in ("rw", "ro") and grant_paths._kind(path) == "business"]


def _mounts(host, row):
    """Compare startup bind identities and the running container's mount fingerprint.
    No docker exec. Mount RW does not establish current filesystem access.
    """
    rec = row["recovery"]
    recovery.match_runtime(host, row)
    actual = recovery.container(host, row, rec["volume"])
    require(not rec.get("unconfirmed") and all(rec.get(k) == v for k, v in actual.items()))
    launch = launch_data(row["priv"])
    snap = grant_paths.snapshot(row["project"], launch["mounts"])
    require(snap == launch["snapshot"] and launch["terminal"] == row["term"]
            and launch["project"] == row["project"] and launch["common"] == row["common"])
    business = [[v["mode"], p] for p, v in snap["layers"].items() if v["kind"] == "business"]
    require(["rw", row["project"]] in business)
    return business


def _candidates(s, row):
    """Potential writers, including shared ancestors and delegated subdirectories."""
    def paths_of(v):
        writes = [v["project"]] + [p for m, p in _extra(v) if m == "rw"]
        return [grant_paths._key(p) for p in writes]
    paths = paths_of(row)
    sid = row.get("recovery", {}).get("sessionId")
    results = []
    for v in s["sessions"].values():
        if v["status"] not in ("active", "closing", "lost"):
            continue
        other = paths_of(v)
        reasons = []
        if v["worktree"] == row["worktree"] or (v["common"] == row["common"]
                and v["branch"].casefold() == row["branch"].casefold()):
            reasons.append("同树或同分支")
        if any(grant_paths._within(a, b) or grant_paths._within(b, a) for a in other for b in paths):
            reasons.append("可写路径可能重叠")
        if sid and v["agent"] == row["agent"] and v.get("recovery", {}).get("sessionId") == sid:
            reasons.append("相同对话编号")
        if reasons:
            results.append(dict(id=v["id"], status=v["status"], reasons=reasons))
    return results


def _occupancy(host, row):
    tree = dict(instanceId=row["worktree"], path=row["project"])
    terms = []
    for kind in ("terminal", "agent"):
        opts = ("--limit", "10000") if kind == "terminal" else ()
        data = host.call(kind, "list", "--worktree", selector(tree), *opts)
        scope, items = data["hostScope"], data[kind+"s"]
        require(data["truncated"] is False and scope["hostIds"] == ["local"]
                and scope["omittedHostIds"] == [] and isinstance(items, list))
        if kind == "terminal":
            require(data["totalCount"] == len(items))
            for t in items:
                require(t["worktreeId"] == row["tree"] and t["worktreePath"] == row["project"]
                        and t["executionHostId"] == "local")
                if t.get("verdict") != "exited" or t.get("connected") or t.get("writable"):
                    terms.append(token(t["handle"]))
        else:
            count = len(items)
    cids = containers(host, tree)
    require(row["term"] in terms and row["cid"] in cids)
    return dict(terminals=terms, agentCount=count, containers=cids)


def _upstream(host, row):
    c = row["custody"]
    info = host.call("orchestration", "worker-show", "--dispatch", token(c["dispatch"]), "--full")
    d, w, t = info["dispatch"], info["worker"], info["terminalResource"]
    if d["hostScope"] is not None:
        local_scope(d)
    require(d["runId"] == c["run"] and d["taskId"] == c["task"]
            and d["id"] == w["dispatchId"] == c["dispatch"] == t["ownerDispatchId"]
            and d["assigneeHandle"] == t["terminalHandle"] == row["term"]
            and d["processIncarnation"] == t["endpointIncarnation"] == row["instance"]
            and t["endpointId"] == w["runtimeEpoch"] == row["runtime"] and t["worktreeId"] == row["tree"]
            and not info.get("handedOnTo"))
    return dict(status=d["status"], worker=w["state"], release=t["releaseState"])


def _reader(s, host, row):
    require(not row.get("mailPending") and not row.get("transfer"))
    if row.get("reader"):
        return org_mail.authorize(s, row, host, row["reader"]["id"])["id"]
    require(org_mail.current(host, row) is None)
    return None


def _mail(s, host, row):
    run = _reader(s, host, row)
    c = row.get("custody")
    # A fixed Leader has both an upstream Dispatch inbox and a downstream Run.
    scopes = [run] if run else []
    if c or not run:
        scopes.append(None)
    results = {}
    for scope in scopes:
        page = org_mail.mailbox(host, row, run=scope)
        org_mail._complete(page)
        if not scope and c and run and page.get("runId")==run and not page.get("dispatchId"):
            # Implicit check returned the lower Run twice. Its empty inbox
            # says nothing about pending replies on the upper Dispatch.
            page=dict(messages=org_mail.direct_unread(host,row))
        elif scope:
            require(page["runId"] == scope)
        elif c:
            require(page["runId"] == c["run"] and page["dispatchId"] == c["dispatch"])
        for m in page["messages"]:
            addr = m["to_handle"]
            require((scope and addr == "run:"+scope and m["run_id"] == scope)
                    or (not scope and c and addr == "dispatch:"+c["dispatch"] and m["run_id"] == c["run"])
                    or (not scope and not c and addr == row["term"] and not row.get("pastReader")))
            results[token(m["id"])] = _fields(m, "id", "type", "run_id", "to_handle")
    require(_reader(s, host, row) == run)
    return list(results.values())


def _tasks(s, host, row):
    run = _reader(s, host, row)
    if not run:
        return []
    require(run != row.get("inheritedMail"))
    rows = org_review.tasks(host, row, run)
    require(_reader(s, host, row) == run)
    return [_fields(t, "id", "status", "dispatch_id", "parent_id")
            for t in rows.values() if t["status"] != "completed"]


def inspect(s, sid):
    require(sid in s["sessions"], "请指定宿主记录中的完整会话编号")
    row = s["sessions"][sid]
    rec = row.get("recovery", {})
    c = row.get("custody")
    reader = row.get("reader")
    relations, unknown = org_lineage.inspect(s, sid)
    def observe(label, query):
        try:
            return query()
        except recovery.ERRORS + (AttributeError,):
            unknown.append(label)
            return None

    host = observe("原终端、容器或派发身份", lambda: verify(row, True)) if row["status"] == "active" else None
    operations = [k for k in ("pending", "busy", "mailPending", "transfer", "stopPlan", "stopFence",
                              "continuing") if row.get(k)]
    upstream = None
    if c:
        state = observe("上行派发", lambda: _upstream(host, row)) if host else None
        upstream = dict(recorded=_fields(c, "run", "task", "dispatch", "coordinator", "generation"), current=state)
    team = [_fields(m, "id", "kind", "to", "sender", "status") for m in s.get("mail", [])
            if sid in (m.get("to"), m.get("sender")) and m["status"] == "queued"]
    tasks = native = mounts = occupancy = None
    if host:
        mounts = observe("业务挂载或容器指纹", lambda: _mounts(host, row))
        occupancy = observe("同树容器、终端和 Agent", lambda: _occupancy(host, row))
    if host and set(operations) <= {"pending"} and (not upstream or upstream["current"]):
        tasks = observe("当前 Run 的未结任务", lambda: _tasks(s, host, row))
        native = observe("未读原生邮件", lambda: _mail(s, host, row))
    else:
        unknown.append("原生任务及邮件未查询，先核对在途操作、任命及 Run 读者")
    children = [_fields(v, "id", "status", "role", "native") for v in s["sessions"].values()
                if v.get("manager") == sid and v["status"] in ("active", "closing")]
    reviews = [_fields(p, "runId", "taskId", "reviewId") for p in s.get("reviews", [])
               if p["manager"] == sid and not p.get("approved")]
    starts = [_fields(op, "id", "state", "actor") for op in s.get("starts", {}).values()
              if op["state"] in ("pending", "authorized")
              and (op.get("actor") == sid or op.get("tree") == row["worktree"])]
    job = row.get("job") or {}
    writer = rec.get("writer")
    if not (isinstance(writer, list) and len(writer) == 2 and all(type(i) is int for i in writer)):
        writer = None
    conversation = dict(sessionId=rec.get("sessionId") if recovery.native_id(rec.get("sessionId")) else None,
                        observerVerified=rec.get("verified") is True, version=rec.get("version"),
                        observedWriter=dict(pid=writer[0], start=writer[1]) if writer else None,
                        approvalOverrideRecorded=bool(rec.get("approvalOverride")))
    if not (conversation["sessionId"] and conversation["observerVerified"]):
        unknown.append("客户端原生会话 ID 或观察记录")
    if row["agent"] == "codex" and not writer:
        unknown.append("Codex 对话写入者")
    impact = [
        "中断会丢失未保存的上下文和进行中的命令。先保存交付物、核实写入者并处理未读信和未结任务。",
        "职级变动不会卸载目录。旧容器可能继续写入。缩权须确认退出，按现任授权在新容器重验挂载和只读保护。",
        "新容器不继承任命、派发、目录授权或审批豁免。对话编号来自历史观察，恢复前须复核写锁。"]
    if c or children or relations:
        impact.append("上级原生停止可能跨 Run 波及创建链后代。由现任主管逐级核实、先下后上交付并释放，禁止用改职级替代解绑。")
    extra = {}
    if row.get("continuing"):
        key = row["continuing"]
        op = s.get("continuations", {}).get(key, {})
        manager, _, name = key.partition("/")
        if op and name and sid in (manager, op.get("worker")):
            extra["pendingContinuation"] = dict(
                _fields(op, "request", "state", "phase", "run", "old", "oldTask", "worker", "createdAt"),
                continuing=key, next="请原主管用 orca team continue-check " + name)
        else:
            unknown.append("续单原请求记录不全，请核对原主管、员工及请求号，禁止重发")
    if row.get("mailPending") == org_mail.REVIEW:
        impact.append(org_mail.REVIEW)
    elif row.get("mailPending"):
        impact.append("原生唤醒可能仍在。先由 Owner 核对 transfer-mail，不借用旧读者收信。")
    mode = "manual"
    reason = "先人工核对原生归属、在途动作和写入者。未确认退出不得重复启动。"
    if row["status"] == "lost" and not (
            operations or starts or children or reviews or c or reader or row.get("native")
            or any(v["state"] in ("pending", "current", "unknown") for v in relations)):
        decision = observe("恢复条件", lambda: recovery.decide(s, row))
        if decision:
            action, status, detail = decision
            if action in ("resume", "reconnect"):
                mode, reason = action, detail
            else:
                reason = status + "。请按当前授权人工核对，不自动恢复。"
    elif host and not (operations or starts or unknown):
        mode, reason = "retain", "保留原会话。活动原生员工需换组时先由原主管结清和释放。"
    return dict(**extra, id=sid, identity=_fields(row, "role", "manager", "agent", "status", "project", "worktree",
                                         "branch", "term", "native"), operations=operations, starts=starts,
                upstream=upstream, children=children, relations=relations, reader=_fields(reader or {}, "id", "generation"),
                tasks=tasks, reviews=reviews, job=_fields(job, "id", "state"), mail=dict(team=team, native=native),
                mounts=dict(recordedExtras=_extra(row), currentBusiness=mounts,
                            note="列出业务绑定及只读覆盖。rw 仅表示挂载模式，实际文件权限须另核。"),
                writers=dict(candidates=_candidates(s, row), currentTree=occupancy,
                             note="限宿主登记及同树 ccbox 容器和 Orca 终端，不证明没有其他写入者。"),
                conversation=conversation, impact=impact, unknown=unknown,
                recommendation=dict(mode=mode, reason=reason,
                    files="仅交接文件时先确认原写入者退出，按新权限启动新会话。原生派发不可用 lead handoff 解绑。"))
