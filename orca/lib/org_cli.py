"""ccbox lead and the host-only handler for orca team. Never accepts a caller ID from the wire."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.append(str(Path(__file__).resolve().parent))
import org_policy as policy
import org_recovery as recovery
from org_state import (ROOT, DEFAULTS, SESSION, Local, badge, change, commit, current, join,
                       leave, locked, public, stale, validate_defaults, verify)
from worktree_dispatch import LABELS, docker, own_run
from worktree_host import Refused, read, require, token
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


def ui():
    import lead_ui
    def access(method, version=None):
        try:
            with locked() as s:
                stale(s)
                require(version is None or version == s["version"], "管理关系已变更，请刷新")
                return method(s)
        except (Refused, OSError, KeyError, subprocess.SubprocessError) as e:
            raise ValueError(str(e) if isinstance(e, Refused) else "核验失败，请刷新") from e

    def appoint(sid, role, version):
        return access(lambda s: change(s, None, sid, role), version)["pending"] or "任命已更新"

    def defaults(data, version):
        access(lambda s: preferences(s, data), version)
        return "已保存。职级仅用于之后的手动启动，Codex 后台设置用于新启动及恢复"

    def recover(sid, version):
        return access(lambda s: recovery.recover(s,sid),version)["detail"]

    return lead_ui.run(lambda: access(view), appoint, defaults,
                       recovery=lambda: access(recovery.inventory), recover=recover)


def close(s, actor, target):
    ids = policy.close_plan(s, actor, target)
    for sid in ids:
        r = s["sessions"][sid]
        require(not r["native"], "仍有原生派发，请原负责人先按派发号验收并释放")
        require(not r.get("busy"), "下属有执行中的指令")
        verify(r, True)
    for sid in ids:
        r = s["sessions"][sid]
        host = verify(r, True)
        require(cid_for(host, r["term"]) == r["cid"])
        # A durable fence precedes every irreversible stop. Even on a lost
        # receipt the old command path stays disabled until Owner resolves it.
        r.update(status="closing", pending="已冻结，等待核实原容器退出")
        badge(r)
        s["version"] += 1
        commit(s)
        docker(host, "stop", "-t", "5", r["cid"])
        require(not cid_for(host, r["term"]), "等待核实容器退出，禁止重复停止")
        policy.depart(s, sid, "closed", actor)
        commit(s)
    return dict(closed=ids)


def resolve(s, key):
    """Retire an uncertain operation only with negative Docker and PTY evidence."""
    r = s["sessions"].get(key)
    op = s["starts"].get(key)
    if r:
        require(r["status"] in ("closing", "lost"))
    else:
        require(op and op["state"] in ("pending", "authorized") and op.get("terminal"),
                "没有可核验的原终端，保留未决记录")
        r = s["sessions"][op["actor"]]
    term = op["terminal"] if op else r["term"]
    instance = op["instance"] if op else r["instance"]
    host = Local(r["runtime"], str(ROOT))
    t = host.call("terminal","show","--terminal",term)["terminal"]
    require(t["handle"] == term and t["ptyId"]+":"+t["incarnationId"] == instance
            and t["executionHostId"] == "local" and not cid_for(host, term))
    result = host.call("terminal","read","--terminal",term,"--limit","1")["terminal"]
    require(result["handle"] == term and result["status"] == "exited", "原终端未确认退出")
    if op:
        rec = r.get("recovery",{})
        if rec.get("claim")==key and not rec.get("resumedBy"):
            require(op["state"]=="pending" and not op.get("session")
                    and t["connected"] is False and t["writable"] is False,
                    "续接已经放行或状态不明，不能重新启动")
            recovery.match_runtime(host,r)
            rec.pop("claim")
        op.update(state="retired", checked=time.time())
    else:
        policy.depart(s, key, "closed")
    s["version"] += 1
    commit(s)
    return dict(retired=key)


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
    if cmd == "appoint" and len(a) in (2,3):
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
        if cmd == "recovery" and a in ([],["--all"]):
            return recovery.inventory(s,bool(a))
        if cmd == "recover" and (len(a)==1 or (len(a)==3 and a[1]=="--codex-isolation")):
            return recovery.recover(s,a[0],a[2] if len(a)==3 else None)
        if cmd == "handoff" and len(a)==2:
            return recovery.handoff(s,a[0],a[1])
        if cmd == "legacy" and len(a) == 2:
            sid = read(Path(a[0]) / SESSION, 64).decode()
            row = s["sessions"][sid]
            require(str(Path(a[0]).resolve()) == row["priv"])
            role = "worker" if a[1] == "off" else "leader"
            if role == "leader" and row["role"] in ("director","od"):
                return public(row)
            return change(s, None, sid, role)
        if cmd == "list" and not a:
            return view(s)
        if cmd == "requests" and not a:
            return s["starts"]
        if cmd == "resolve" and len(a)==1:
            return resolve(s, a[0])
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
        peer(s, a[0])
        result = policy.send(s, actor, a[0], a[1], request=a[2] if len(a)>2 else None)
    elif cmd=="reply" and len(a) in (3,4):
        peer(s, a[0])
        result = policy.send(s, actor, a[0], a[2], reply=a[1], request=a[3] if len(a)>3 else None)
    elif cmd in ("progress","complete") and len(a)==1:
        require("job" in row and row["job"]["state"]=="working", "无进行中的独立任务")
        if row["manager"]:
            peer(s, row["manager"])
            policy.send(s, actor, row["manager"], cmd+" "+row["job"]["id"]+" "+a[0])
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
    require(r["status"]=="active" and not r.get("busy"), "会话已冻结或操作未决")
    host = verify(r, r["role"] != "worker")
    if args[:1]==["orchestration"] and len(args)>1:
        sub = args[1]
        def flag(name):
            require(args.count(name) <= 1, "参数不能重复")
            return args[args.index(name)+1] if name in args else None
        if sub in ("worker-stop", "worker-release"):
            # Native stop can recurse into helpers even after their parent
            # has settled. Never use a stale creator chain as a substitute
            # for current custody during a pending handoff.
            require(not any(t["native"] and t.get("pending") and t["status"]=="active"
                            and t["runtime"]==r["runtime"] and t["manager"]==r["id"]
                            for t in s["sessions"].values()), "有原生下属待交接，请先核实关闭链")
        dispatch = flag("--dispatch") or flag("--retry-of")
        if flag("--to") and flag("--to").startswith("dispatch:"):
            dispatch = flag("--to")[9:]
        if dispatch and sub in ("worker-show","worker-read","worker-stop","worker-release",
                                "worker-keep-open","worker-start","send"):
            info = host.call("orchestration","worker-show","--dispatch",token(dispatch),"--full")
            require(info["dispatch"]["id"]==dispatch)
            own_run(host, info["dispatch"]["runId"])
            resource = info.get("terminalResource") or {}
            term = info["worker"].get("agentTerminalHandle")
            for other in s["sessions"].values():
                if (other["status"]=="active" and other["runtime"]==r["runtime"]
                        and other["term"] in (term, resource.get("terminalHandle"))):
                    require(other["native"] and other["manager"]==r["id"]
                            and (not other.get("pending") or sub in ("worker-show","worker-read")),
                            "原生下属已转出或待交接")
                    # A terminal handle can be reused. A native follow-up must
                    # still own this exact endpoint and name its prior owner.
                    original = other["custody"]["dispatch"]
                    require(term == resource["terminalHandle"] == other["term"]
                            and resource["endpointId"] == other["runtime"]
                            and resource["endpointIncarnation"] == other["instance"]
                            and resource["worktreeId"] == other["tree"]
                            and resource["ownerDispatchId"] == info["worker"]["dispatchId"] == dispatch
                            and (dispatch == original or original in resource["priorOwnerDispatchIds"]),
                            "原生下属终端实例或派发归属已变")
                    verify(other)
        run = flag("--run") or (flag("--id") if sub=="run-show" else None)
        if run and r["role"]!="worker":
            own_run(host, run)
        if sub == "brief" and dispatch:
            require(r.get("custody") and r["custody"]["dispatch"] == dispatch,
                    "只能读取本次派发说明")
        if sub in ("worker-list","task-list","dispatch-show") and not run:
            bound = host.call("orchestration","run-current","--from",r["term"],"--full")["run"]
            require(bound and bound["coordinator_handle"] == r["term"], "请先创建或指定本人的 Run")
            if sub=="dispatch-show":
                tasks=host.call("orchestration","task-list","--run",bound["id"],"--full")
                require(any(t["id"]==flag("--task") and t["run_id"]==bound["id"]
                            for t in tasks["tasks"]), "任务不属于当前 Run")
    require((Path(r["priv"])/"lead").is_file() == (r["role"]!="worker"), "任命与权限标记不一致")
    r["busy"] = True
    commit(s)


def full(priv, args):
    with locked() as s:
        r = current(s, priv)
        require(r["role"]=="od" and args, "只有 Owner 授予的 O_Director 可用完整 Orca")
        host = verify(r, True)
        env = host.env.copy()
        env["ORCA_TERMINAL_HANDLE"]=r["term"]
        s.setdefault("fullCalls",[]).append(dict(actor=r["id"],at=time.time(),
                                                family=args[0][:48],epoch=r["fullEpoch"]))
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
    if mode=="observe":
        from org_recovery import observe
        with locked() as s:
            r = current(s, args[0])
        return observe(r)
    if mode=="isolation":
        from org_state import isolation
        print("on" if isolation() else "off")
        return
    if mode=="join":
        return join(*args)
    if mode=="leave":
        return leave(*args)
    if mode=="full":
        return full(args[0], args[1:])
    if mode=="owner" and args==("ui",):
        return ui()
    with locked() as s:
        if mode=="owner":
            stale(s)
            result = operate(s, None, list(args))
        else:
            priv, *args = args
            r = current(s, priv)
            if mode=="end":
                r.pop("busy",None)
                commit(s)
                return
            if mode=="begin":
                return gate(s, r, args)
            stale(s)
            host = verify(r, True)
            if mode=="runs":
                require(r["role"]!="worker" and r.get("busy"))
                page=host.call("orchestration","run-list","--full",*args)
                runs=[v for v in page["runs"] if v["coordinator_handle"]==r["term"]]
                print(json.dumps(dict(ok=True,result=dict(runs=runs,nextCursor=page.get("nextCursor")))))
                return
            require(mode=="team")
            result = operate(s, r["id"], args)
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
        print("ccbox:",reason, file=sys.stderr)
        if sys.argv[1:2]==["team"] and sys.argv[3:4] in (["start"],["close"]):
            print("先复核 team receipt 或宿主 lead requests 与实际容器，勿盲目重试",file=sys.stderr)
        sys.exit(126)
