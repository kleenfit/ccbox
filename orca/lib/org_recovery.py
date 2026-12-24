"""Owner-only recovery. Historical records locate a target; they never grant authority."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid

sys.path.append(str(Path(__file__).resolve().parent))
import org_policy as policy
import model_choices as choices
from org_state import ROOT, Local, commit, locked, marked, read_deadline, read_window, safe_env, verify
from grant_dispatch import cid_for
from worktree_dispatch import INSPECT, LABELS, docker
from worktree_host import Host, Refused, decode, directory, require, selector, token

CLIENT = {"codex": "codex", "claude": "claude", "antigravity": "agy", "cursor": "cursor-agent"}
HOME = {"codex": ".codex", "claude": ".claude", "antigravity": ".gemini", "cursor": ".cursor"}
RESUME = {"codex": "resume", "claude": "--resume", "antigravity": "--conversation", "cursor": "--resume"}
EFFORT = choices.LEVELS["codex"]
# Match the launch gate. Only a host-admitted exact resume may reserve its
# own ID while the client is starting, never a selector or an old session.
RESUME_WINDOW = 30
ERRORS = (OSError, Refused, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError)
VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:[-+][0-9A-Za-z.-]{1,32})?")
IMAGE_HELP = "请核对原镜像和配置卷，确认兼容后仅为本次恢复指定原镜像"


def native_id(value):
    return isinstance(value, str) and bool(re.fullmatch(
        r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}", value))


def valid_version(value):
    return isinstance(value, str) and bool(VERSION.fullmatch(value))


def client_version(agent, line):
    value = line.strip()
    if agent == "codex":
        value = value.removeprefix("codex-cli ")
    elif agent == "claude":
        value = value.removesuffix(" (Claude Code)")
    elif agent == "antigravity":
        value = value.removeprefix("agy ").removeprefix("v")
    elif agent == "cursor":
        value = value.removeprefix("cursor-agent ").removeprefix("v")
    return value if valid_version(value) else None


def image_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"sha256:[0-9a-f]{64}", value))


def recovery_command(row, isolation=None):
    image, sid = row["recovery"].get("image"), row["id"]
    if not image_id(image) or not isinstance(sid, str) or not re.fullmatch("[0-9a-f]{32}", sid):
        return None
    suffix = f" --codex-isolation {isolation}" if isolation in ("on", "off") else ""
    return f"CCBOX_IMAGE={image} ccbox lead recover {sid}{suffix}"


def image_problem(host, required):
    """Read the same reference that the launch ticket inherits. Never retag or pull."""
    try:
        selected = docker(host, "image", "inspect", "-f", "{{.Id}}", "--",
                          os.environ.get("CCBOX_IMAGE") or "ccbox:latest")
    except ERRORS:
        return "镜像未核实"
    if not image_id(required) or not image_id(selected):
        return "镜像未核实"
    return "镜像不符" if selected != required else None


def metadata(agent, volume, separate, isolation, ro, rw, args, *, origin=None):
    """Parse only a few known switches. Discard prompts, arbitrary -c, secrets and raw argv."""
    agent = "antigravity" if agent == "agy" else agent
    rec = dict(source="container", volume=volume, separate=separate, sessionId=None,
               verified=False, version=None, isolated=None, model=None, effort=None,
               daemonPreference=isolation or None, explicitNoDaemon=False,
               mounts=[["ro", p] for p in ro] + [["rw", p] for p in rw], delegated=[])
    keys = {"codex": ("resume",), "claude": ("--session-id","--resume","-r"),
            "antigravity": ("--conversation","--resume","-r"), "cursor": ("--resume",)}
    def remember(field, value):
        if rec[field] is not None:
            rec.update(custom=True, duplicateSelection=True)
        rec[field] = value
    stock = set()
    i, awaiting_id = 0, False
    resume, fork = [], False
    while i < len(args):
        flag, sep, val = args[i].partition("=")
        i += 1
        if flag == "--":
            break
        if agent == "claude":
            if flag == "--permission-mode":
                # Consume just its value. Never record or replay the chosen mode.
                rec["custom"] = True
                if not sep and i < len(args) and not args[i].startswith("-"):
                    i += 1
                continue
            if flag == "--fork-session":
                fork = rec["custom"] = True
                continue
            if flag in ("-c", "--continue", "--resume", "-r", "--session-id"):
                resume.append(flag)
        if flag == "resume" and agent == "codex":
            if sep or awaiting_id or rec["sessionId"]:
                rec["custom"] = True
            awaiting_id = True
            continue
        if not flag.startswith("-"):
            if awaiting_id and native_id(flag) and not sep:
                rec["sessionId"] = flag
                awaiting_id = False
                continue
            break  # positional prompt
        if flag == "--no-daemon" and agent == "codex" and not sep:
            rec["explicitNoDaemon"] = True
            continue
        if not sep and (flag in ("--dangerously-skip-permissions", "--force") or
                        (agent == "codex" and flag in ("--yolo", "--dangerously-bypass-approvals-and-sandbox"))):
            rec["approvalOverride"] = True  # never replay these permissions
            continue
        if flag in ("--no-alt-screen","--disable-auto-update") or (
                agent == "claude" and flag in ("-c","--continue")):
            continue
        if agent == "antigravity" and flag in ("-model", "-effort"):
            flag = "-" + flag
        if flag not in (*keys[agent], "--model","-m","--effort","--config","-c"):
            rec["custom"] = True
            continue
        if not sep:
            if i == len(args):
                break
            if args[i].startswith("-"):
                rec["custom"] = True
                continue
            val = args[i]
            i += 1
        if flag in keys[agent]:
            if native_id(val) and not rec["sessionId"]:
                rec["sessionId"] = val
            else:
                rec["custom"] = True
        elif flag in ("--model","-m") and choices.valid(val):
            remember("model", val)
        elif flag == "--effort" and val in choices.LEVELS[agent]:
            remember("effort", val)
        elif flag in ("-c", "--config") and agent == "codex":
            effort = re.fullmatch(r'''model_reasoning_effort=["']?([a-z]+)["']?''', val)
            model = re.fullmatch(r'''model=["']?([^"']+)["']?''', val)
            if effort and effort[1] in (*EFFORT, "persistent"):
                remember("effort", effort[1])
            elif model and choices.valid(model[1]):
                remember("model", model[1])
            elif re.fullmatch(r'''service_tier=["']?(fast|priority|default|flex)["']?''', val):
                # Preserve the original override on this launch only. No replay on recovery.
                rec["tierOverride"] = True
                rec["fast"] = "fast" in val or "priority" in val
            else:
                from codex_session import stock_option
                if not stock_option(val,stock,origin=origin):
                    rec["custom"] = True
        else:
            rec["custom"] = True
    if fork:
        # A user-requested fork does not own the source ID. Let the normal
        # observer identify its new lease instead of pinning the source.
        rec["sessionId"] = None
    elif any(flag != "--session-id" for flag in resume):
        rec["resumeKind"] = ("exact" if len(resume) == 1 and resume[0] in ("-r", "--resume")
                             and native_id(rec["sessionId"]) else "selector")
    return rec


def volume_id(host, name):
    require(re.fullmatch(r"ccbox-[a-z0-9-]+",name))
    value = docker(host, "volume","inspect","-f","{{.Name}}|{{.Driver}}|{{.CreatedAt}}|{{.Mountpoint}}",name)
    fields = value.split("|")
    require(len(fields)==4 and fields[:2]==[name,"local"] and all(fields))
    return hashlib.sha256(value.encode()).hexdigest()


def mount_identity(mounts):
    ordered = sorted(mounts, key=lambda m: m["Destination"])
    return hashlib.sha256(json.dumps(ordered, sort_keys=True).encode()).hexdigest()


def container(host, row, name):
    fmt = INSPECT + "\n{{.Image}}\n{{.State.StartedAt}}\n{{json .Mounts}}"
    fields, image, started, mounts = docker(host, "container","inspect","-f",fmt,row["cid"]).splitlines()
    require(fields=="|".join([row["cid"],"true","true","true","1",row["term"],"run",
                              row["project"],LABELS[row["agent"]]]), "容器标签或状态不符")
    require(image_id(image) and started)
    mounts = decode(mounts.encode())
    volumes = [(m["Name"],m["Destination"]) for m in mounts if m["Type"]=="volume"]
    require(volumes==[(name, "/home/dev/"+HOME[row["agent"]])], "配置卷不符")
    return dict(image=image, containerStart=started, volumeIdentity=volume_id(host,name),
                mountIdentity=mount_identity(mounts))


def capture(row, host, launch):
    rec = row["recovery"] = launch["recovery"]
    try:
        rec["gitConfigIdentity"] = launch.get("gitConfigIdentity")
        rec.update(container(host,row,rec["volume"]))
        rec["engine"] = docker(host,"info","-f","{{.ID}}")
        require(rec["engine"])
    except ERRORS:
        rec["unconfirmed"] = True


def live_versions(row, result, current):
    # --version comes from the fixed client entry in this container. The
    # transcript proves its own creation version, never the running version.
    rec = row["recovery"]
    created = result.get("version")
    require(valid_version(current) and valid_version(created), "缺少客户端或历史版本")
    if row["agent"] == "claude":
        require(result.get("clientVersion", created) == current, "Claude 租约版本不匹配")
    if (rec.get("selection") or {}).get("control") == "session":
        # Private Codex control is admitted only on a fresh session. Its
        # app-server proof still compares the original thread's cliVersion.
        require(created == current, "专属客户端身份已变")
    if "historyVersion" in rec or rec.get("verified"):
        require(rec.get("historyVersion", rec.get("version")) == created
                and (not rec.get("version") or rec["version"] == current), "历史客户端版本不匹配")
    return dict(result, version=current, historyVersion=created)


def probe(host, row, expected, mode, *, current=None):
    from session_probe import PROBE
    if mode=="live" and row["agent"] in ("codex","claude") and (row.get("native") or row.get("job")
            or ((row.get("recovery") or {}).get("selection") or {}).get("control") == "session"):
        mode="continuation"
    out = docker(host,"exec","-u","dev",row["cid"],"/usr/bin/python3","-ISB","-X","utf8",
                 "-c", PROBE, row["agent"], row["project"], expected or "", mode)
    result = decode(out.encode())
    require(result["verified"] is True and native_id(result["sessionId"])
            and (not expected or result["sessionId"]==expected), "未证实原生会话、目录或写锁")
    if mode in ("live", "continuation"):
        return live_versions(row, result, current if current is not None else row["recovery"].get("version"))
    return result


def observe(row):
    if not row.get("recovery") or row["recovery"].get("unconfirmed"):
        return
    # Detached only to survive loss of the foreground. docker wait observes
    # this one immutable CID, including a normal --rm exit, without polling ps.
    subprocess.Popen([sys.executable,"-ISB","-X","utf8",str(Path(__file__).resolve()),row["id"]],
                     env=safe_env(), cwd=ROOT, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def update(sid, cid, **changes):
    with locked() as s:
        row = s["sessions"][sid]
        require(row["cid"]==cid)
        rec = row["recovery"]
        controlled = (rec.get("selection") or {}).get("control") == "session"
        if "historyVersion" in rec:
            require(changes.get("historyVersion", rec["historyVersion"]) == rec["historyVersion"]
                    and (not rec.get("version") or changes.get("version", rec["version"]) == rec["version"]),
                    "历史客户端版本不匹配")
        if rec.get("resumedFrom") and "version" in changes:
            previous = s["sessions"][rec["resumedFrom"]]["recovery"]
            require(previous.get("resumedBy") == sid and changes["version"] == previous["version"],
                    "恢复客户端版本不匹配")
        if changes.get("verified") and (controlled or row.get("native") or row.get("job")):
            # A second observation must not replace the original process, policy or model.
            for name in ("sessionId","version","process","writer","channel","isolated"):
                require(not rec.get(name) or changes.get(name)==rec[name],"专属客户端身份已变")
            if controlled:
                require(changes.get("channel") and changes.get("initialObserved") and changes.get("isolated"))
            for name in ("initialTurn","initialObserved"):
                if rec.get(name):
                    changes.pop(name,None)
        if all(rec.get(k)==v for k,v in changes.items()):
            return
        rec.update(changes)
        if changes.get("verified") or "exitCode" in changes:
            rec.pop("resumePendingUntil", None)
        if rec.get("resumedFrom") and not rec.get("outcome") and (rec.get("verified") or "exitCode" in rec):
            ok = rec.get("verified") and row["status"]=="active"
            rec["outcome"] = "confirmed" if ok else "failed"
            notify(s,s["sessions"][rec["resumedFrom"]],"原会话续接" if ok else "续接未确认",
                   dict(role=row["role"],manager=row.get("manager"),status=rec["outcome"]),
                   sid, "ok" if ok else "failed")
            return
        s["version"] += 1
        commit(s)


def watch(sid):
    with locked() as s:
        row = s["sessions"][sid]
        require(row["root"]==str(ROOT) and marked(row))
    rec, cid = row["recovery"], row["cid"]
    host = Local(row["runtime"],row["project"])
    exe = os.environ.get("CCBOX_ORCA_DOCKER") or shutil.which("docker")
    wait = subprocess.Popen([exe, "wait", cid],stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, env=host.env)
    try:
        version = None
        try:
            line = docker(host,"exec","-u","dev","-w","/home/dev",cid,
                          "/usr/local/bin/"+CLIENT[row["agent"]],"--version")
            measured = client_version(row["agent"], line)
            if measured:
                update(sid,cid,version=measured)
                version = measured
        except ERRORS:
            pass
        # Even custom launchers and native Dispatches benefit from identification.
        # The eligibility checks below still prohibit replaying their options.
        if version and row["agent"] in ("codex","claude"):
            # Never silently retarget after /new, /resume or /clear. If the
            # proof changes, suspend eligibility until the same writer returns.
            delay = 1
            first_window = time.monotonic()+30
            expected = rec["sessionId"]
            verified = False
            while wait.poll() is None:
                try:
                    host.deadline = time.monotonic()+10
                    proof = probe(host,row,expected,"live",current=version)
                    expected = proof["sessionId"]
                    if not verified or (not rec.get("initialTurn") and proof.get("turn")):
                        update(sid,cid,sessionId=expected,version=version,verified=True,
                               historyVersion=proof["historyVersion"],
                               process=proof.get("process"), writer=proof.get("writer"),
                               initialTurn=proof.get("turn"), initialObserved=proof.get("observed"),
                               channel=proof.get("channel"),
                               isolated=proof.get("isolated") is True if row["agent"]=="codex" else None)
                        rec["historyVersion"] = proof["historyVersion"]
                    if proof.get("turn"):
                        rec.setdefault("initialTurn",proof["turn"])
                    verified = True
                    delay = (3 if proof.get("process") and not rec.get("initialTurn")
                             and time.monotonic()<first_window else 60)
                except ERRORS:
                    if verified and wait.poll() is None:
                        update(sid,cid,verified=False)
                        verified = False
                if (rec.get("selection") or {}).get("control") == "session":
                    # The existing exit observer owns the only background retry
                    # of an unissued request. Its local hint is never authority.
                    end = time.monotonic()+delay
                    while wait.poll() is None and time.monotonic() < end:
                        try:
                            wait.wait(timeout=min(1,max(.05,end-time.monotonic())))
                        except subprocess.TimeoutExpired:
                            if (Path(row["priv"])/"team-model").is_file():
                                try:
                                    from org_models import tick
                                    tick(sid,cid)
                                except ERRORS:
                                    pass
                else:
                    try:
                        wait.wait(timeout=delay)
                    except subprocess.TimeoutExpired:
                        pass
                delay = 60 if verified else min(30,delay*2)
    finally:
        out = wait.communicate()[0].strip()
        if wait.returncode == 0 and out.isdigit():
            update(sid,cid,exitCode=int(out),exitAt=time.time())


def resume_selection(rec):
    basis = rec.get("modelBasis")
    require(not rec.get("modelUncertain"),"模型变更回执未明，请先核实或交接")
    if basis:
        require(basis.get("confirmedTurn") and basis["session"] == rec["sessionId"],
                "变更后没有已核实的回答，请交接，不猜测恢复模型")
        return basis["desired"]
    return {k:rec.get(k) for k in ("model","effort")}


def resume_args(agent, rec):
    rec = dict(rec, **resume_selection(rec))
    sid = rec.get("sessionId")
    require(agent in RESUME and native_id(sid), "缺少精确的原生会话号")
    args = []
    if rec.get("model"):
        require(choices.valid(rec["model"]))
        args.extend(["--model",rec["model"]])
    if rec.get("effort"):
        effort = rec["effort"]
        require(effort in choices.LEVELS[agent] or (agent == "codex" and effort == "persistent"))
        args.extend(["-c",f'model_reasoning_effort="{effort}"'] if agent == "codex"
                    else ["--effort",effort])
    # Explicit flags from a previous launch are historical. A new launch
    # samples the current isolation preference; never copy approvals or -c.
    return [*args,RESUME[agent],sid]


def match_runtime(host, row):
    rec = row["recovery"]
    require(rec.get("engine") and docker(host,"info","-f","{{.ID}}")==rec["engine"],
            "Docker 引擎已变化")
    require(volume_id(host,rec["volume"])==rec["volumeIdentity"], "原配置卷不存在或已更换")


def terminal(host, row):
    t = host.call("terminal","show","--terminal",row["term"])["terminal"]
    require(t["handle"]==row["term"] and t["executionHostId"]=="local"
            and t["worktreeId"]==row["tree"] and t["worktreePath"]==row["project"]
            and t["ptyId"] and t["incarnationId"]
            and t["ptyId"]+":"+t["incarnationId"]==row["instance"], "终端实例不符")
    return t


def evidence(host, row):
    # Never infer death from a failed lookup or a different Docker context.
    rec = row["recovery"]
    match_runtime(host,row)
    found = docker(host,"ps","-aq","--no-trunc","--filter","id="+row["cid"])
    term_cid = cid_for(host,row["term"])
    if found:
        require(found==term_cid==row["cid"], "原容器状态冲突或仍在停止")
        meta = container(host,row,rec["volume"])
        require(all(rec.get(k)==v for k,v in meta.items()) and "exitCode" not in rec,
                "容器实例变化或退出记录冲突")
    else:
        require(not term_cid,"原终端已有其他容器")
    try:
        t = terminal(host,row)
        result = host.call("terminal","read","--terminal",row["term"],"--limit","1")["terminal"]
        require(result["handle"]==row["term"])
    except ERRORS as exc:
        raise Refused(("容器仍在，" if found else "")+"原终端或运行时未核实，禁止重启") from exc
    if result["status"]=="running" and t["connected"] and not t["orphaned"] and found:
        return "active"
    require(result["status"]=="exited" and t["connected"] is False and t["writable"] is False,
            "原终端失联或仍占用，禁止重复启动")
    return "detached" if found else "exited"


class ActiveClaude(Refused):
    def __init__(self, term):
        self.term = term
        super().__init__(f"This Claude session is starting or running in {term}. Check there first.\n"
                         f"此 Claude 会话正在启动或运行，请先核对原终端 {term}。")


def check_claude(s, row):
    """Only a validated pending admission or a fresh lease can block a resume."""
    rec = row["recovery"]
    keys = ("engine", "volume", "volumeIdentity")
    target = rec.get("sessionId")
    if (rec.get("source") != "container" or rec.get("unconfirmed")
            or not native_id(target) or not all(rec.get(k) for k in keys)):
        return
    end = min(read_deadline() or float("inf"), time.monotonic() + 4)
    with read_window(end - time.monotonic()):
        # Prioritize exact matches within the shared deadline. An observer
        # may not yet have recorded a running client's native session ID.
        def priority(item):
            return (item.get("recovery") or {}).get("sessionId") != target
        for other in sorted(s["sessions"].values(), key=priority):
            data = other.get("recovery") or {}
            if (other["id"] == row["id"] or other["status"] != "active"
                    or other["agent"] != "claude" or other.get("mode") != "run"
                    or data.get("source") != "container" or data.get("unconfirmed")
                    or data.get("sessionId") not in (None, "", target)
                    or "exitCode" in data or any(data.get(k) != rec[k] for k in keys)):
                continue
            try:
                term = token(other["term"])
                require(term.startswith("term_") and len(term) > 5)
                host = verify(other)
                require(docker(host, "info", "-f", "{{.ID}}") == rec["engine"])
                current = container(host, other, rec["volume"])
                require(all(data.get(k) == v for k, v in current.items()))
                until = data.get("resumePendingUntil")
                pending = (data.get("sessionId") == target and not data.get("verified")
                           and type(until) in (float, int) and 0 < until - time.time() <= RESUME_WINDOW)
                if not pending:
                    probe(host, other, target, "lease")
                host.guard()
                require(marked(other))
            except ERRORS:
                # Stale or ambiguous evidence must not ban legitimate use.
                continue
            raise ActiveClaude(term)


def conflicts(s, row):
    rec = row["recovery"]
    if row["agent"] == "claude":
        check_claude(s, row)
    for other in s["sessions"].values():
        if other["id"]==row["id"] or other["status"] not in ("active","closing"):
            continue
        data = other.get("recovery",{})
        require(not (row["agent"] != "claude" and rec.get("sessionId") and data.get("sessionId")==rec["sessionId"]
                     and other["agent"]==row["agent"])
                and other["worktree"]!=row["worktree"] and other["project"]!=row["project"],
                "会话或工作树已占用")
    for op in s["starts"].values():
        require(not (op["state"] in ("pending","authorized") and op["tree"]==row["worktree"]),
                "工作树有未决启动，先核实原回执")


def check_resume_profile(row, project):
    from worktree_dispatch import image_preflight
    rec = row["recovery"]
    require(image_preflight(row["agent"], project if rec["separate"] else None,
                            reference=rec["image"]) == rec["image"], "恢复镜像未核实")


def decide(s, row, *, defer_image=False):
    rec = row.get("recovery",{})
    def blocked(status, reason):
        return "blocked",status,reason
    if row["status"]=="closed":
        return blocked("已回收","已主动关闭或已结清")
    if rec.get("handedTo"):
        return blocked("已交接","已由 Owner 确认新会话交接")
    if rec.get("resumedBy"):
        result = s["sessions"].get(rec["resumedBy"],{}).get("recovery",{}).get("outcome")
        if result=="confirmed":
            return blocked("已续接","原会话已按 ID 续接")
        return blocked("续接未确认","请核实新容器、原生会话和放行回执")
    if row["status"]=="closing" or rec.get("claim"):
        return blocked("已处理或冻结","先核实关闭或恢复回执")
    if rec.get("source")!="container" or rec.get("unconfirmed") or row["root"]!=str(ROOT):
        return blocked("身份不明","缺少本版宿主容器记录，宿主会话请在原宿主核验")
    if (row.get("job") or {}).get("state") == "terminated":
        return blocked("任务已终止","保留交付和终止记录")
    if (row.get("job") or {}).get("state") in ("accepted","submitted"):
        return blocked("已交付","不能恢复已提交或已验收的任务")
    if rec.get("exitCode") in (0,130,143):
        return blocked("正常退出" if rec["exitCode"]==0 else "已停止","保留历史，不重新启动")
    host = Local(row["runtime"],row["project"])
    mode = evidence(host,row)
    if mode=="active":
        if row["status"]=="active" and marked(row):
            return blocked("仍在运行","返回原 Orca 标签页，不能重复启动")
        return blocked("容器仍在","原终端仍在线，桥失联，请回原标签页")
    if row.get("native") or row.get("custody") or rec.get("handoff"):
        return blocked("原生待核","派发归属未解除，请原协调者复核任务、停止和回收")
    if row.get("busy") or row.get("pending"):
        return blocked("指令未决","先核实旧操作")
    if row["status"]!="lost" and not (mode=="detached" and detached_worker(row)):
        return blocked("正在结算","等待原桥确认退出后刷新")
    if rec.get("mounts") or rec.get("delegated"):
        scope = rec.get("mounts",[])+rec.get("delegated",[])
        return blocked("需重新授权","额外挂载尚未重新授予 "+", ".join(mode+" "+p for mode,p in scope))
    if mode=="detached":
        if rec.get("attached"):
            return blocked("正在重连","已有重连占用")
        conflicts(s,row)
        return "reconnect","容器仍在","原 PTY 已退出，仅将本终端接回原容器，不重启或重新任命"
    if "exitCode" not in rec:
        return blocked("退出未明","缺少原容器退出回执，请人工核实")
    if row["agent"] not in ("codex","claude"):
        return blocked("仅手工核实","缺少客户端写锁和历史证明，请核实原 ID 和配置卷")
    if rec.get("modelUncertain") or (rec.get("modelBasis") and not rec["modelBasis"].get("confirmedTurn")):
        return blocked("选型未核实","保留原回执。未确认变更后的轮次，请核实或按原树交接")
    if rec.get("custom") or rec.get("tierOverride"):
        return blocked("需人工核实","特殊参数或自定义配置不能自动重建")
    if (rec.get("verified") is not True or not native_id(rec.get("sessionId"))
            or not valid_version(rec.get("version"))
            or not valid_version(rec.get("historyVersion", rec.get("version")))):
        return blocked("缺少证据","未核实原生会话 ID 或版本，不能按目录猜测")
    if not image_id(rec.get("image")):
        return blocked("镜像未核实", IMAGE_HELP)
    conflicts(s,row)
    require(not docker(host,"ps","-q","--filter","label=ccbox.project="+row["project"]),
            "工作树已被其他容器占用")
    if not defer_image:
        problem = image_problem(host, rec["image"])
        if problem:
            return blocked(problem, IMAGE_HELP)
        try:
            check_resume_profile(row, row["project"])
        except Refused as exc:
            return blocked("待核实", str(exc))
    return "resume","异常退出","按原 ID 新开 Worker，重新核实历史和写锁，不继承任命、任务或审批豁免"


def describe(s,row):
    rec = row.get("recovery",{})
    command = None
    try:
        action,status,reason = decide(s,row)
        if action == "resume" or reason == IMAGE_HELP:
            command = recovery_command(row)
    except ERRORS as e:
        action,status = "blocked","待核实"
        reason = str(e) if isinstance(e, Refused) else "无法核实原始实例"
    return dict(id=row["id"], agent=row["agent"], project=row["project"], role=row["role"],
                status=status, reason=reason, action=action, sessionId=rec.get("sessionId"),
                source=rec.get("source"), version=rec.get("version"), volume=rec.get("volume"),
                historyVersion=rec.get("historyVersion"), recoveryCommand=command,
                image=rec.get("image") if image_id(rec.get("image")) else None,
                manager=rec.get("previousManager",row.get("manager")), native=row.get("custody"),
                worktree=row.get("worktree"), branch=row.get("branch"), terminal=row.get("term"),
                exitCode=rec.get("exitCode"), resumedBy=rec.get("resumedBy"), handedTo=rec.get("handedTo"),
                verified=rec.get("verified"), isolated=rec.get("isolated"), model=rec.get("model"),
                effort=rec.get("effort"), job=(row.get("job") or {}).get("id"),
                resumeSelection=resume_selection(rec) if action=="resume" else None,
                runtime=row.get("runtime"), instance=row.get("instance"), cid=row.get("cid"))


def inventory(s, include_all=False):
    items=[]
    for row in reversed(list(s["sessions"].values())):
        if row["status"]=="closed" and not include_all:
            continue
        item = describe(s,row)
        if include_all or item["status"] not in ("仍在运行","正常退出","已交付","已停止","已续接","已交接"):
            items.append(item)
    return dict(version=s["version"],sessions=items)


def notify(s, row, event, after, new_id=None, result="ok"):
    rec = row["recovery"]
    before = dict(role=row["role"],manager=rec.get("previousManager"),status=row["status"])
    policy._record(s,None,event,row["id"],before,after,
                   [new_id,rec.get("previousManager"),row.get("manager"),after.get("manager")],result=result)
    s["version"] += 1
    commit(s)


def handoff(s, previous, target):
    """Owner acknowledges a separate, already-running replacement. No history or rights move."""
    old, new = s["sessions"][previous], s["sessions"][target]
    rec, now = old["recovery"], new["recovery"]
    require(previous!=target and old["status"]=="lost" and old["root"]==str(ROOT)
            and not old.get("native") and not old.get("custody") and not old.get("busy")
            and not old.get("pending") and not rec.get("handoff") and not rec.get("unconfirmed")
            and rec.get("source")=="container" and rec.get("exitCode") not in (None,0,130,143)
            and not any(rec.get(k) for k in ("attached","claim","resumedBy","handedTo"))
            and (old.get("job") or {}).get("state") not in ("accepted","submitted","terminated"),
            "原会话未确认异常退出，或仍有派发及待核事项")
    require(new["role"]=="worker" and not any(new.get(k) for k in ("native","pending","manager","job","busy"))
            and not now.get("handedFrom") and not now.get("resumedFrom") and not now.get("unconfirmed")
            and new["created"]>rec["exitAt"] and now["engine"]==rec["engine"]
            and all(old[k]==new[k] for k in ("runtime","common","project","worktree","tree",
                                              "branch","device","inode"))
            and all(old[k]!=new[k] for k in ("term","cid","instance"))
            and now["verified"] and native_id(now["sessionId"]) and now["sessionId"]!=rec["sessionId"],
            "需要在同一工作树重新启动、已核实且未接任务的独立 Worker")
    conflicts(s,new)
    host = verify(new, True)
    require(evidence(host,old)=="exited" and not host.native(old["term"])
            and evidence(host,new)=="active", "新旧终端或归属未核实")
    probe(host,new,now["sessionId"],"live")
    rec["handedTo"], now["handedFrom"] = target, previous
    notify(s,old,"新会话交接",dict(role="worker",manager=None,status="仅交接文件，不续接历史或授权"),target)
    return dict(state="handoff",previous=previous,session=target)


def authorize_resume(s, place, old, new):
    from org_state import record
    rec, now = old["recovery"], new["recovery"]
    require(old["status"]=="lost" and rec["claim"] and not rec.get("resumedBy")
            and rec.get("verified") is True and native_id(rec.get("sessionId"))
            and image_id(rec.get("image")) and valid_version(rec.get("version")))
    require(not new["native"] and not now.get("unconfirmed") and new["id"]!=old["id"]
            and new["cid"]!=old["cid"] and new["agent"]==old["agent"]
            and new["instance"]!=old["instance"] and new["term"]!=old["term"]
            and not now.get("mounts") and not now.get("delegated") and not now.get("custom")
            and not now.get("approvalOverride") and not new.get("manager") and not new.get("job")
            and all(old[k]==new[k] for k in ("runtime","tree","worktree","branch","common","project",
                                              "device","inode"))
            and rec.get("separate")==now.get("separate")
            and all(now.get(k)==v for k,v in resume_selection(rec).items())
            and all(rec[k]==now[k] for k in ("engine","volume","volumeIdentity","image","sessionId")),
            "恢复目标或原始环境发生变化")
    require(evidence(place,old)=="exited" and not place.native(old["term"]),
            "原会话已恢复或原生归属发生变化")
    proof = probe(place,new,rec["sessionId"],"history")
    # Registrations written before historyVersion compared both versions.
    # Never infer a different creation version for a legacy row on recovery.
    created = rec.get("historyVersion", rec["version"])
    require(valid_version(created) and proof.get("version") == created, "历史客户端版本不匹配")
    now["historyVersion"] = created
    now["resumedFrom"] = old["id"]
    new["role"] = "worker"
    # No transfer of dispatch, manager, messages, capabilities or login choice.
    rec["resumedBy"] = new["id"]
    record(s,new,None)
    notify(s,old,"原会话续接待确认",dict(role="worker",manager=None,status="核对客户端"),
           new["id"],"pending")


class Attach(Exception):
    """Unwind the UI and release its lock before attaching the Owner's TTY."""


def detached_worker(row):
    # Unlike a managed Leader, a Worker bridge may outlive its original PTY.
    return (row["status"]=="active" and row["role"]=="worker" and marked(row)
            and not any(row.get(k) for k in ("manager","job","native","busy","pending")))


def recover(s, sid, isolation=None):
    from org_spawn import Placement, launch
    row = s["sessions"][sid]
    require(row["id"]==sid)
    # Read-only recommendations inspect the reference in decide(). A real
    # launch checks it under the worktree lock immediately before pinning it.
    action, status, reason = decide(s,row,defer_image=True)
    require(action!="blocked",status+"，"+reason)
    rec = row["recovery"]
    require(isolation is None or (row["agent"]=="codex" and isolation in ("on","off")
                                   and action=="resume"),"仅恢复 Codex 时接受单次后台设置")
    if action=="reconnect":
        require(sys.stdin.isatty() and sys.stdout.isatty(),"重连需要交互终端")
        rec["attached"] = os.getpid()
        s["version"] += 1
        commit(s)
        raise Attach(sid)
    value = selector({"instanceId":row["worktree"]})
    place = Placement(row,value,resuming=True)
    try:
        tree = place.target
        require(str(place.common)==row["common"] and tree["path"]==row["project"]
                and tree["branch"]==row["branch"] and tree["instanceId"]==row["worktree"]
                and (tree["dev"],tree["ino"])==(row["device"],row["inode"]),
                "原工作树、分支或目录身份变化")
        require(evidence(place,row)=="exited" and not place.native(row["term"]),
                "原生归属或原终端状态发生变化")
        problem = image_problem(place, rec["image"])
        if problem:
            title = "恢复镜像与原记录不一致" if problem == "镜像不符" else "恢复镜像未核实"
            command = recovery_command(row, isolation)
            raise Refused(f"{title}。{IMAGE_HELP}。" + (command or rec["image"]))
        args = resume_args(row["agent"],rec)
        check_resume_profile(row, tree["path"])
        # The selected reference matched. Freeze only this launch ticket so a
        # concurrent tag move cannot choose a different image before the gate.
        place.env["CCBOX_IMAGE"] = rec["image"]
    except BaseException:
        os.close(place.lock)
        raise
    key=sid+"/resume-"+uuid.uuid4().hex
    rec["claim"]=key
    s["version"] += 1
    new = launch(s,row,key,place,row["agent"],args,"worker",rec["separate"],isolation,[],None,{})
    return dict(state="pending",session=new["id"],sessionId=rec["sessionId"],role="worker",
                detail="已放行原 ID 的续接请求，请用 lead list 核实 verified 与新会话号")


def reconnect_checks(s, host, row):
    from grant_dispatch import PROBE
    conflicts(s,row)
    rec = row["recovery"]
    require(not rec.get("mounts") and not rec.get("delegated") and not row.get("native")
            and not row.get("busy") and evidence(host,row)=="detached" and not host.native(row["term"]))
    host.common = directory(Path(row["common"]))
    host.repo = token(row["tree"].partition("::")[0])
    wt = host.call("worktree","show","--worktree","id:"+row["tree"])["worktree"]
    info = directory(Path(row["project"])).stat()
    require(Host.validate(host,wt)=="manageable" and wt["id"]==row["tree"]
            and wt["path"]==row["project"] and wt["instanceId"]==row["worktree"]
            and wt["branch"]==row["branch"] and (info.st_dev,info.st_ino)==(row["device"],row["inode"]),
            "重连前工作树身份有变")
    cfg = (host.common / "config").lstat()
    require(rec.get("gitConfigIdentity")==[cfg.st_dev,cfg.st_ino],"Git 配置保护已变化")
    mounts = decode(docker(host,"container","inspect","-f","{{json .Mounts}}",row["cid"]).encode())
    require(rec["mountIdentity"]==mount_identity(mounts))
    known = {m["Destination"]: "rw" if m["RW"] else "ro" for m in mounts if m["Type"]=="bind"}
    require(known.get(str(host.common/"config"))=="ro" and known.get(host.project)=="rw"
            and known.get("/usr/local/bin/orca")=="ro","挂载保护不完整")
    require(docker(host,"exec","-u","dev",row["cid"],"/usr/bin/python3","-ISB","-X","utf8",
                   "-c",PROBE,json.dumps([{},known]))=="{}","容器挂载复核失败")
    if rec.get("verified"):
        probe(host,row,rec["sessionId"],"live")


def attach(sid):
    proc = None
    try:
        with locked() as s:
            row = s["sessions"][sid]
            rec = row["recovery"]
            require(rec.get("attached")==os.getpid() and (row["status"]=="lost" or detached_worker(row)))
            host = Local(row["runtime"],row["project"])
            reconnect_checks(s,host,row)
            if row["status"]=="active":
                policy.depart(s,sid,"lost")
                s["version"] += 1
                commit(s)
            print("仅重连原容器。按 Ctrl-] 两次脱离。原桥权限不会恢复。",flush=True)
            proc = subprocess.Popen([shutil.which("docker"),"attach","--sig-proxy=false",
                                     "--detach-keys","ctrl-],ctrl-]",row["cid"]],env=host.env)
        return proc.wait()
    finally:
        with locked() as s:
            row = s["sessions"][sid]
            if row["recovery"].get("attached")==os.getpid():
                row["recovery"].pop("attached")
                ok = proc is not None and proc.returncode==0
                notify(s,row,"重新连接",dict(role=row["role"],manager=None,
                       status="连接已结束" if ok else "连接未确认"),result="ok" if ok else "failed")


if __name__=="__main__":
    watch(sys.argv[1])
