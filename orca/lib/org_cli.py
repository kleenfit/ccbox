"""ccbox lead and the host-only handler for orca team. Never accepts a caller ID from the wire."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.append(str(Path(__file__).resolve().parent))
import org_policy as policy
import org_mail
import org_stop
import terminal_scope
import org_review
import org_recovery as recovery
from org_state import (ROOT, DEFAULTS, Local, badge, change, commit, current, join, eligible,
                       leave, locked, public, read_window, stale, validate_defaults, verify)
from worktree_dispatch import LABELS, docker, own_run
from worktree_host import Refused, require, token
from grant_dispatch import cid_for


def view(s):
    return dict(version=s["version"], defaults=s["defaults"],
                sessions=[public(r) for r in s["sessions"].values()
                          if r["status"] not in ("lost","closed")])


def preferences(s, data):
    validate_defaults(data)
    s["defaults"] = data
    s["version"] += 1
    commit(s)
    return data


def observe(method):
    # Reader callbacks never own the registry lock during a CLI or Docker
    # query. Some fences and operation results change without a version bump.
    with read_window() as deadline:
        with locked() as snapshot:
            version = snapshot.get("version")
        result = method(deepcopy(snapshot))
        with locked() as current_snapshot:
            require(current_snapshot.get("version") == version and current_snapshot == snapshot,
                    "登记已变化，请重新查看")
        require(time.monotonic() < deadline, "查看超时，范围未知，请按单个 SID 复核")
        return result


def reading(args):
    return (args[:1] in (("handover",), ("list",), ("requests",), ("audit",), ("recovery",))
            or args == ("defaults",) or len(args) == 2 and args[0] == "profile")


def closeout(sid=None):
    import org_closeout
    try:
        return observe(lambda s: org_closeout.inspect(s, sid))
    except org_closeout.ERRORS as exc:
        reason = str(exc) if isinstance(exc,Refused) else "登记不可读、权限不足或查询超时"
        return dict(version=None, evidenceAt=time.time(), sessions=[], normalExits=[], relations=[],
                    unknown=[reason + "，范围未知，请保留原对象，使用完整 SID 单独复核"])


def console_view(s):
    import lead_sessions
    return lead_sessions.overview(s)


def numbered(pick, off):
    """Never resolve a legacy number through a directory or a display label."""
    import lead_sessions
    require(off in ("", "1") and (pick or off))

    def order(s):
        if pick:
            rows = lead_sessions.staff(s)
        else:
            # Bulk revocation follows authority, including managed shells.
            # Do not touch ordinary Workers or clear their pending handovers.
            rows = [r for r in s["sessions"].values()
                    if r["status"] not in ("lost", "closed") and r["role"] != "worker"]
        require(all(s["sessions"][r["id"]] is r for r in rows))
        return s["version"], [r["id"] for r in rows]

    snapshot = observe(order)
    ids = snapshot[1]
    if pick:
        require(pick.isascii() and pick.isdigit() and len(pick) <= 4
                and 1 <= int(pick) <= len(ids), "没有这个员工编号，请刷新")
        ids = [ids[int(pick)-1]]
    if not ids:
        return
    with locked() as s:
        require(order(s) == snapshot, "管理关系已变更，请刷新")
        for sid in ids:
            lead_sessions.require_managed(s["sessions"][sid])
        for sid in ids:
            row = s["sessions"][sid]
            if not off and row["role"] in ("director", "od"):
                result = public(row)
            else:
                result = change(s, None, sid, "worker" if off else "leader")
            print(json.dumps(result, ensure_ascii=False))
            if off:
                require(result["role"] == "worker" and not result.get("pending"), "下属尚未交接")


def ui():
    import lead_ui
    def access(method, version=None):
        try:
            if version is None:
                return observe(method)
            with locked() as s:
                stale(s)
                require(version is None or version == s["version"], "管理关系已变更，请刷新")
                return method(s)
        except (Refused, OSError, KeyError, subprocess.SubprocessError) as e:
            raise ValueError(str(e) if isinstance(e, Refused) else "核验失败，请刷新") from e

    def appoint(sid, role, version):
        return access(lambda s: operate(s, None, ["appoint", sid, role]), version)["pending"] or "任命已更新"

    def defaults(data, version):
        access(lambda s: preferences(s, data), version)
        return "已保存。职级仅用于之后的手动启动，Codex 后台设置用于新启动及恢复"

    def recover(sid, version):
        return access(lambda s: recovery.recover(s,sid),version)["detail"]

    return lead_ui.run(lambda: access(console_view), appoint, defaults, closeout,
                       recovery=lambda: access(recovery.inventory), recover=recover)


def close_host(row):
    host = verify(row, True)
    if row.get("mode") == "shell":
        import org_resources
        require(org_resources._container(host, row)["state"] == "running", "未核实原 shell 运行实例")
    return host


def close(s, actor, target):
    import org_closeout
    ids = policy.close_plan(s, actor, target)
    for sid in ids:
        r = s["sessions"][sid]
        org_closeout.before_close(s, r)
        close_host(r)
    for sid in ids:
        r = s["sessions"][sid]
        org_closeout.before_close(s, r)
        host = close_host(r)
        require(cid_for(host, r["term"]) == r["cid"])
        # A durable fence precedes every irreversible stop. Even on a lost
        # receipt the old command path stays disabled until Owner resolves it.
        r.update(status="closing", pending="已冻结，等待核实原容器退出")
        badge(r)
        s["version"] += 1
        commit(s)
        docker(host, "stop", "-t", "5", r["cid"])
        engine = (r.get("recovery") or {}).get("engine") or r.get("closingEngine")
        require((not engine or docker(host, "info", "-f", "{{.ID}}") == engine)
                and not cid_for(host, r["term"]), "等待核实容器退出，禁止重复停止")
        org_closeout.record(r, "close", True)
        policy.depart(s, sid, "closed", actor)
        commit(s)
    return dict(closed=ids)


def resolve(s, key, ending=None):
    """Retire an uncertain operation only with negative Docker and PTY evidence."""
    r = s["sessions"].get(key)
    op = s["starts"].get(key)
    if r:
        import org_closeout
        require(r["id"] == key)
        org_closeout.check_resolution(s, r, ending=ending)
        if ending is not None:
            job = r["job"]
            job.update(previousState=job["state"], state="terminated", endedBy="Owner", endedAt=time.time())
            policy._record_role(s, None, "明确终止独立任务，未验收", r, policy._snapshot(r))
            s["events"][-1].update(job=ending, previousState=job["previousState"])
            s["version"] += 1
            commit(s)
            return dict(terminated=ending, sid=key)
        org_closeout.record(r, "resolve", False)
        policy.depart(s, key, "closed")
    else:
        require(ending is None and op and op["state"] in ("pending", "authorized") and op.get("terminal"),
                "没有可核验的原终端，保留未决记录")
        r = s["sessions"][op["actor"]]
        retire_start(r, op, key)
    s["version"] += 1
    commit(s)
    return dict(retired=key)


def retire_start(r, op, key):
    term, instance = op["terminal"], op["instance"]
    host = Local(r["runtime"], str(ROOT))
    t = host.call("terminal","show","--terminal",term)["terminal"]
    require(t["handle"] == term and t["ptyId"]+":"+t["incarnationId"] == instance
            and t["executionHostId"] == "local" and not cid_for(host, term))
    result = host.call("terminal","read","--terminal",term,"--limit","1")["terminal"]
    require(result["handle"] == term and result["status"] == "exited", "原终端未确认退出")
    rec = r.get("recovery",{})
    if rec.get("claim")==key and not rec.get("resumedBy"):
        require(op["state"]=="pending" and not op.get("session")
                and t["connected"] is False and t["writable"] is False,
                "续接已经放行或状态不明，不能重新启动")
        recovery.match_runtime(host,r)
        rec.pop("claim")
    op.update(state="retired", checked=time.time())


def peer(s, sid):
    r = s["sessions"][sid]
    verify(r, True)
    return r


def visible(s, actor):
    r = s["sessions"][actor]
    result = []
    for row in s["sessions"].values():
        sid = row["id"]
        if row["status"] != "active":
            continue
        if sid == actor or policy.can_manage(s, actor, sid):
            result.append(public(row))
        elif (sid == r["manager"] or (r["role"] in ("director","od")
              and row["role"] in ("director","od","leader"))
              or any(pair["active"] and actor in pair["members"] and sid in pair["members"]
                     for pair in s.get("links",{}).values())):
            result.append(dict(id=sid, role=row["role"]))
    return result


def operate(s, actor, args):
    require(args, "需要 team 子命令")
    cmd, *a = args
    if actor is not None and s["sessions"][actor].get("abandonFence"):
        require(cmd=="me","撤派或结果待核，仅可核对身份和指南，请联系直属主管")
    if cmd == "appoint" and len(a) in (2,3):
        if actor is None:
            import lead_sessions
            lead_sessions.require_managed(s["sessions"][a[0]])
        manager = a[2] if len(a) == 3 else "auto"
        return change(s, actor, a[0], a[1], None if manager == "none" else manager)
    if cmd == "close" and len(a) == 1:
        return close(s, actor, a[0])
    if cmd in ("link","unlink") and len(a) == 2:
        for sid in a:
            peer(s, sid)
        result = policy.link(s, actor, *a, cmd=="link")
        commit(s)
        return result
    if cmd == "audit" and not a:
        return policy.audit(s, actor)[-100:]
    if actor is None:
        if cmd=="handover" and len(a)==1:
            import org_handover
            return org_handover.inspect(s,a[0])
        if cmd=="release-check" and len(a)==1:
            return org_stop.settle(s, a[0])
        if cmd=="stop-check" and len(a) in (1,2):
            return org_stop.reconcile(s,*a)
        if cmd=="transfer-mail" and len(a)==3:
            return org_mail.transfer(s,*a)
        if cmd == "recovery" and a in ([],["--all"]):
            return recovery.inventory(s,bool(a))
        if cmd == "recover" and (len(a)==1 or (len(a)==3 and a[1]=="--codex-isolation")):
            return recovery.recover(s,a[0],a[2] if len(a)==3 else None)
        if cmd == "handoff" and len(a)==2:
            return recovery.handoff(s,a[0],a[1])
        if cmd == "list" and not a:
            return view(s)
        if cmd == "requests" and not a:
            return s["starts"]
        if cmd == "resolve" and len(a)==2 and a[1]=="--confirm-loss":
            import org_closeout
            row = s["sessions"][a[0]]
            require(row["id"] == a[0])
            org_closeout.check_loss(s, row)
            policy.depart(s, a[0], "lost")
            s["version"] += 1
            commit(s)
            return dict(lost=a[0])
        if cmd == "resolve" and (len(a)==1 or len(a)==3 and a[1]=="--end-job"):
            return resolve(s, a[0], a[2] if len(a)==3 else None)
        if cmd == "defaults":
            if not a:
                return s["defaults"]
            require(len(a)==2 and a[0] in (*DEFAULTS,"codex-isolation"))
            data = s["defaults"].copy()
            if a[0] in ("unified","codex-isolation","codexIsolation"):
                require(a[1] in ("on","off"))
                data["unified" if a[0]=="unified" else "codexIsolation"] = a[1]=="on"
            else:
                data[a[0]] = a[1]
            return preferences(s, data)
        if cmd == "profile" and a and a[0] in LABELS:
            if len(a)>1:
                require(a[1]=="--", "profile <客户端> -- <容器内参数>")
                s["profiles"][a[0]]=a[2:]
                commit(s)
            return s["profiles"].get(a[0], [])
        raise ValueError("无法识别的 Owner 请求")
    row = s["sessions"][actor]
    if cmd=="stop-check":
        return org_stop.status(s,row,a)
    if cmd=="stop-release" and len(a)==1:
        return org_stop.supplement(s,row,a[0])
    import org_direct
    if cmd in ("abandon","abandon-check"):
        import org_abandon
        return org_abandon.handle(s,row,cmd,a)
    if cmd in ("deny","deny-check"):
        import org_approval
        return org_approval.handle(s,row,cmd,a)
    if cmd in org_direct.COMMANDS:
        return org_direct.handle(s, row, cmd, a)
    if cmd == "model":
        from org_models import handle
        return handle(s, row, a)
    if cmd in ("continue","continue-check"):
        import org_continue
        return org_continue.handle(s,row,a,check=cmd=="continue-check")
    if cmd == "review":
        return org_review.review(s,row,a)
    if cmd == "me" and not a:
        return public(row)
    if cmd == "list" and not a:
        return visible(s, actor)
    if cmd == "start":
        from org_spawn import start
        return start(s, actor, a)
    if cmd == "receipt" and len(a)==1:
        return s["starts"][actor+"/"+a[0]]
    if cmd == "inbox" and a in ([],["--peek"]):
        for sender in {m["sender"] for m in policy.inbox(s, actor, True) if m["sender"]}:
            peer(s, sender)
        result = policy.inbox(s, actor, peek=bool(a))
        require(len(json.dumps(result,ensure_ascii=False).encode()) < 480000, "信件过多，请宿主归档")
    elif cmd=="send" and len(a) in (2,3):
        result = org_direct.ordinary(s,row,peer(s,a[0]),a[1],request=a[2] if len(a)>2 else None)
    elif cmd=="reply" and len(a) in (3,4):
        result = org_direct.ordinary(s,row,peer(s,a[0]),a[2],reply=token(a[1]),request=a[3] if len(a)>3 else None)
    elif cmd in ("progress","complete") and len(a)==1:
        require("job" in row and row["job"]["state"]=="working", "无进行中的独立任务")
        if row["manager"]:
            peer(s, row["manager"])
            # The independent job already owns its report. The role notice carries only a reference.
            policy._record(s,actor,"独立任务 "+cmd+" "+row["job"]["id"],[actor],None,
                           dict(job=row["job"]["id"]),[row["manager"]])
        require(a[0].strip() and len(a[0].encode())<=3900)
        row["job"].update(report=a[0], at=time.time())
        if cmd=="complete":
            row["job"]["state"]="submitted"
        result = row["job"]
    elif cmd=="accept" and len(a)==1:
        require(policy.can_manage(s,actor,a[0]))
        target = peer(s, a[0])
        require(target["job"]["state"]=="submitted")
        target["job"].update(state="accepted", acceptedBy=actor, acceptedAt=time.time())
        result = target["job"]
    else:
        raise ValueError("无效的 team 请求")
    commit(s)
    return result


def gate(s, r, args):
    """Serialize managed starts, native reads and destructive dispatches against transfers."""
    org_stop.require_free(r,scoped=True)
    require(r["status"]=="active" and not r.get("busy"), "会话已冻结或操作未决")
    host = verify(r, True)
    require(not r.get("abandonFence"),"撤派或结果待核，禁止使用原派发权限")
    held=tuple(org_stop.fences.withdrawn(s,r))
    if r.get("stopPlan") or (held and args[:2] in (["orchestration","worker-start"],
                                                    ["orchestration","task-create"])):
        org_stop.gate_scope(s,r,host,args)
    if r["role"]!="worker" and not (args[:1]==["orchestration"] and len(args)>1
            and args[1] in ("check","reply","run-current","run-list","run-show","brief")):
        eligible(s,r)
    if r.get("fixed") and args[:2] in (["orchestration","worker-start"],["orchestration","task-create"]):
        require(r.get("reader"),"固定团队 Leader 请先 run-create 创建独立的下级 Run")
    if args[:1]==["orchestration"] and len(args)>1:
        sub = args[1]
        if held and sub=="task-update" and "--id" in args:
            rows=org_review.tasks(host,r,r["reader"]["id"])
            org_stop.fences.dependencies(s,r,rows,{token(org_mail.option(args,"--id"))})
        if held and any(org_mail.option(args,"--dispatch")==w["custody"]["dispatch"] for w in held):
            require(sub=="worker-show","撤派后仅核对原派发和占用，原会话退出后用 team abandon-check")
        if sub == "worker-start" and "--help" not in args:
            import model_start
            require(not r.get("modelStarting"),model_start.WAIT)
            retry = org_mail.option(args,"--retry-of")
            require(not retry or retry not in r.get("modelRetries",{}),"已为原派发发起过重试，请核对原请求")
            require(r["role"] != "worker" and not r.get("launchPeers"), "未核实派工权限或原请求")
            from worktree_dispatch import image_preflight
            agent = org_mail.option(args, "--agent")
            target = org_mail.option(args, "--worktree")
            if target == "current" or (target is None and not retry):
                image_preflight(agent, host.project, native=True)
            elif target == "new-child":
                image_preflight(agent, native=True)
            elif not os.environ.get("CCBOX_TEAM_ISOLATED"):
                # A shared target can be checked early. An isolated target
                # needs the resolved path below, never a caller-supplied path.
                image_preflight(agent, native=True, defer_unknown=True)
            # Resolve an implicit retry below and a precise selector under the
            # repository lock in worktree_dispatch. Never trust a supplied path.
        org_mail.begin(s, r, host, args)
        def flag(name):
            require(args.count(name) <= 1, "参数不能重复")
            return args[args.index(name)+1] if name in args else None
        if sub == "worker-start" and "--help" not in args:
            import model_choices as choices
            if any(k in args for k in choices.SELECT):
                pins = {k:flag(k) for k in ("--agent", *choices.SELECT) if k in args}
                wanted = choices.selected(pins, native=True)
                choices.preflight(host, r, pins["--agent"], wanted, pins.get("--model-control"))
        dispatch = flag("--dispatch") or flag("--retry-of")
        if flag("--to") and flag("--to").startswith("dispatch:"):
            dispatch = flag("--to")[9:]
        if dispatch and sub in ("worker-show","worker-read","worker-stop","worker-release",
                                "worker-keep-open","worker-start","send"):
            info = host.call("orchestration","worker-show","--dispatch",token(dispatch),"--full")
            require(info["dispatch"]["id"]==dispatch and r.get("reader")
                    and info["dispatch"]["runId"]==r["reader"]["id"], org_mail.STALE)
            own_run(host, info["dispatch"]["runId"])
            resource = info.get("terminalResource") or {}
            term = info["worker"].get("agentTerminalHandle")
            matched = False
            for other in s["sessions"].values():
                if (other["status"]=="active" and other["runtime"]==r["runtime"]
                        and other["term"] in (term, resource.get("terminalHandle"))):
                    require(other["native"] and other["manager"]==r["id"]
                            and (not other.get("pending") or sub in ("worker-show","worker-read")),
                            "原生下属已转出或待交接")
                    # A retained terminal is not a capability to adopt a
                    # follow-up. Only a confirmed continuation can rotate it.
                    original = other["custody"]["dispatch"]
                    require(resource and term == resource["terminalHandle"] == other["term"]
                            and resource["endpointId"] == other["runtime"]
                            and resource["endpointIncarnation"] == other["instance"]
                            and resource["worktreeId"] == other["tree"]
                            and resource["ownerDispatchId"] == info["worker"]["dispatchId"] == dispatch
                            and dispatch == original
                            and other["custody"].get("generation")==r["reader"]["generation"]
                            and other.get("continuedFrom",[]) == resource["priorOwnerDispatchIds"],
                            "原生下属终端实例或派发归属已变")
                    verify(other,True)
                    matched = True
            require(matched or sub in ("worker-show","worker-start"), "未确认本届任命的在职员工")
            if sub in ("worker-stop","worker-release"):
                org_stop.begin(s,r,host,sub,dispatch,info,args)
        run = flag("--run") or (flag("--id") if sub=="run-show" else None)
        if run and r["role"]!="worker":
            own_run(host, run)
        if sub == "brief" and dispatch:
            require(r.get("custody") and r["custody"]["dispatch"] == dispatch,
                    "只能读取本次派发说明")
        if sub in ("worker-list","task-list","dispatch-show") and not run:
            require(r.get("reader"), "请先创建本人的 Run")
            bound = host.call("orchestration","run-current","--from",r["term"],"--full")["run"]
            require(bound and bound["coordinator_handle"] == r["term"], "请先创建或指定本人的 Run")
        if sub=="dispatch-show" or (sub=="task-update" and flag("--id")):
            require(r.get("reader") and (flag("--id") if sub=="task-update" else flag("--task"))
                    in org_review.tasks(host,r,r["reader"]["id"]), "任务不属于当前 Run")
        org_review.guard(s,r,host,args)
        if sub == "worker-start" and "--help" not in args:
            requested = flag("--worktree")
            if requested in (None, "current"):
                # An implicit retry can target a previous child. Never probe a
                # different tree based on a caller-supplied path or short name.
                tree = terminal_scope.tree_of(r)
                if retry and requested is None and info["worker"]["worktreeId"] != r["tree"]:
                    from worktree_host import Host
                    key = info["worker"]["worktreeId"]
                    require(key.startswith(host.repo + "::"))
                    tree = host.call("worktree", "show", "--worktree", "id:" + key)["worktree"]
                    require(tree["id"] == key and Host.validate(host, tree) == "manageable")
                if retry and requested is None:
                    image_preflight(agent, tree["path"], native=True)
                tabs = terminal_scope.inventory(host, tree, "start")
                terminal_scope.prepare(s, r, host, tree, tabs, current=tree["id"] == r["tree"],
                                       retry=bool(retry))
            # Precise placement holds the repository lock and validates its
            # target in worktree_dispatch.start. A new child has no prior tabs.
    require((Path(r["priv"])/"lead").is_file() == (r["role"]!="worker"), "任命与权限标记不一致")
    r["busy"] = True
    commit(s)
    if r.get("newRun"):
        print("new-run")
    elif r.get("launchPeers"):
        print("pin-start")
    if r.get("replyRecipient"):
        print("pinned-reply")


def od_access(s,r,family):
    require(r["status"]=="active" and r["role"]=="od" and r.get("fullEpoch") and not r.get("native")
            and not any(r.get(k) for k in ("busy","pending","transfer","continuing","abandonFence")),
            "仅 Owner 授权的在职 O_Director 能发起 full")
    eligible(s,r)
    org_stop.require_free(r,scoped=True)
    s.setdefault("fullCalls",[]).append(dict(actor=r["id"],at=time.time(),family=family,epoch=r["fullEpoch"]))


def host_query(args):
    """Only reviewed host metadata. Team, worktree and dispatch aliases use the ordinary bridge."""
    import re
    argv=list(args)
    if argv in (["--version"],["--help"]):
        return argv
    words=argv[:-1] if argv[-1:]==["--json"] else argv
    require(words in (["status"],["repo","list"]) or
            (len(words)==4 and words[:3]==["repo","show","--repo"]
             and re.fullmatch(r"id:[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",words[3])),
            "未审核的宿主权限。请使用受管 team、worktree、orchestration 或由 Owner 在宿主核实")
    return [*argv,"--environment","local"]


def full(priv, args):
    with locked() as s:
        r = current(s, priv)
        args=host_query(args)
        od_access(s,r,args[0])
        host = verify(r, True)
        env = host.env.copy()
        env["ORCA_TERMINAL_HANDLE"]=r["term"]
        commit(s)
        # Launch under the same lock as the switch. A downgrade blocks the
        # next call immediately, without waiting on a prior native side effect.
        proc = subprocess.Popen([host.bin,*args],cwd=host.project,env=env,stdin=subprocess.DEVNULL)
    try:
        return proc.wait(timeout=90)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise


def main(mode, *args):
    if mode == "lead-summary" and not args:
        from lead_ui import Screen
        screen = Screen(lambda: observe(console_view), None, None)
        if not screen.rows:
            print(screen.t("No staff registered", "当前没有员工"), file=sys.stderr)
        for line in screen.summary():
            print(line)
        return
    if mode == "lead-number" and len(args) == 2:
        return numbered(*args)
    if mode == "check-workspace" and len(args) == 2:
        from lead_sessions import check_workspace
        return check_workspace(*args)
    if mode in ("lead-help", "lead-language") and not args:
        import lead_text
        print(lead_text.help_text() if mode == "lead-help" else lead_text.preference())
        return
    if mode=="observe":
        with locked() as s:
            r = current(s, args[0])
        return recovery.observe(r)
    if mode=="isolation":
        from org_state import isolation
        print("on" if isolation() else "off")
        return
    if mode=="join":
        try:
            return join(*args)
        except recovery.ActiveClaude as exc:
            # The bridge passes only this validated handle to the new PTY.
            print(exc.term)
            return 126
    if mode=="leave":
        return leave(*args)
    if mode=="full":
        return full(args[0], args[1:])
    if mode=="owner" and args==("ui",):
        return ui()
    if mode=="owner" and args[:1]==("closeout",):
        operands = args[1:-1] if args[-1]=="--json" else args[1:]
        require(len(operands)<=1 and (not operands or operands[0]), "请指定单个完整会话 SID")
        print(json.dumps(closeout(*operands),ensure_ascii=False))
        return
    if mode=="owner" and reading(args):
        result = observe(lambda s: operate(s,None,list(args)))
        print(json.dumps(result,ensure_ascii=False))
        return
    with locked() as s:
        if mode=="owner":
            # An observation or retirement concerns only the named SID.
            if args[:1] not in (("release-check",), ("resolve",)):
                stale(s)
            result = operate(s, None, list(args))
        else:
            priv, *args = args
            r = current(s, priv)
            if mode in ("od-begin","od-team"):
                # The shell strips only the full prefix, before the same allowlist,
                # per-object gates, quota and original request checks as a normal call.
                if mode=="od-begin":
                    require(args and args[0] in ("orchestration","worktree","skills"))
                    od_access(s,r,args[0])
                    mode="begin"
                else:
                    require(args and args[0] in ("deny","abandon"))
                    od_access(s,r,"orchestration")
                    mode="team"
            if mode=="pinned-reply":
                return org_mail.pinned_reply(s,r,args)
            if mode=="stop-issue":
                print(org_stop.issue(s,r,*args,wire=True))
                return
            if mode=="stop-check":
                org_stop.finish(s,r,args[0])
                if args[0]=="supplement":
                    print(r["stopPlan"]["releaseRequest"])
                return
            if mode=="end":
                try:
                    org_mail.finish(s, r, int(args[0]))
                except (OSError, Refused, TypeError, KeyError, ValueError, AttributeError, subprocess.SubprocessError):
                    r.pop("launchPeers", None)
                    r.setdefault("mailPending", org_mail.PENDING)
                    raise
                else:
                    terminal_scope.finish(r, int(args[0]))
                finally:
                    key=org_stop.end(s,r)
                    r.pop("busy",None)
                    commit(s)
                    if key:
                        observed=org_stop.automatic(s,r,key)
                        print("ccbox: 原请求",key, "已复核退出，原退出码不变" if observed else
                              "仍待核。请 orca team stop-check "+key+"，禁止重发。Original request pending. Do not resend.",file=sys.stderr)
                return
            if mode=="begin":
                if args[:2] in (["orchestration","worker-stop"],["orchestration","worker-release"],
                                 ["orchestration","worker-start"],["orchestration","worker-keep-open"]):
                    org_stop.automatic(s,r)
                return gate(s, r, args)
            if mode=="team" and args[:1]==["guide"]:
                # A help lookup must not reap stale sessions, deliver notices
                # or open a native command transaction. Still verify custody.
                from org_guide import guide
                verify(r, True)
                print(json.dumps(guide(r, args[1:]), ensure_ascii=False))
                return
            if mode!="team" or args[:1] not in (["me"],["list"],["audit"],["receipt"],["model"],
                                                ["direct-check"],["stop-check"],["stop-release"],["deny-check"],["abandon-check"]):
                stale(s)
            host = verify(r, True)
            if mode=="runs":
                require(r["role"]!="worker" and r.get("busy"))
                page=host.call("orchestration","run-list","--full",*args)
                runs=[v for v in page["runs"] if v["coordinator_handle"]==r["term"]
                      and v["id"]==(r.get("reader") or {}).get("id")]
                print(json.dumps(dict(ok=True,result=dict(runs=runs,nextCursor=page.get("nextCursor")))))
                return
            require(mode=="team")
            readonly=args[:1] in (["me"],["list"],["audit"],["receipt"]) or args==["inbox","--peek"]
            if not readonly:
                if args[:1] in (["continue"],["review"],["direct"],["start"]):
                    org_stop.automatic(s,r)
                scoped=args[:1] in (["continue"],["continue-check"],["review"],["direct"],["direct-check"],
                                     ["stop-check"],["stop-release"],["model"],["send"],["reply"],["deny"],["deny-check"],
                                     ["abandon"],["abandon-check"])
                org_stop.require_free(r,scoped=scoped,reviewing=args[:1]==["continue-check"])
            if args[:2]==["model","start-check"]:
                import model_start
                require(len(args) in (2,3),"用法 orca team model start-check [原请求号]")
                print(json.dumps(model_start.review(s,r,host,*args[2:]),ensure_ascii=False))
                return
            if args[:1]==["mail-check"]:
                require(not r.get("abandonFence"),"撤派或结果待核，禁止收发")
                sys.stdout.buffer.write(org_mail.reconcile(s,r,host,*args[1:]))
                return
            if args[:1] not in (["me"],["inbox"],["list"],["audit"],["receipt"],["stop-check"]):
                eligible(s,r)
            result = operate(s, r["id"], args)
            if args[:1]==["inbox"]:
                print("ccbox: 此处仅列职级通知、独立任务和旧信。原生正文请用 orca orchestration check",file=sys.stderr)
        print(json.dumps(result,ensure_ascii=False))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        try:
            sys.exit(main(*sys.argv[1:]))
        except recovery.Attach as exc:
            sys.exit(recovery.attach(exc.args[0]))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError,
            Refused, RuntimeError, subprocess.SubprocessError) as exc:
        reason = str(exc) if isinstance(exc,(Refused,ValueError)) else "无法核实宿主、会话或操作结果"
        if sys.argv[1:2] in (["owner"], ["lead-summary"], ["lead-number"]):
            import lead_text
            from lead_ui import clean
            language = lead_text.preference()
            reason = clean(lead_text.message(reason, language))
            if sys.argv[1:2] == ["lead-number"] and sys.argv[3:] == ["1"]:
                prefix = ("撤权未完成，请用 ccbox lead list 复核" if language == "zh-CN" else
                          "Revocation incomplete. Check ccbox lead list")
                reason = prefix + " · " + reason
        print("ccbox:",reason, file=sys.stderr)
        if sys.argv[1:2]==["team"] and sys.argv[3:4] in (["start"],["close"]):
            print("先复核 team receipt 或宿主 lead requests 与实际容器，勿盲目重试",file=sys.stderr)
        sys.exit(126)
