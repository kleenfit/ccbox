"""Host-private authority. One registry per macOS user, never mounted into Docker."""
from contextlib import contextmanager
from contextvars import ContextVar
import copy
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time
import uuid

import org_policy as policy
from worktree_host import Host, Refused, decode, directory, require, read, save, token, selector
from worktree_dispatch import INSPECT, LABELS, docker

ROOT = Path(__file__).resolve().parents[2]
LIMIT = 32 * 1024 * 1024
DEFAULTS = dict(unified=True, codexIsolation=True, all="worker", **{k: "worker" for k in LABELS})
SESSION = "team-id"


_deadline = ContextVar("owner_read_deadline", default=None)


@contextmanager
def read_window(seconds=6):
    """Share one wall clock budget between every read in a single Owner view."""
    end = time.monotonic() + seconds
    marker = _deadline.set(end)
    try:
        yield end
    finally:
        _deadline.reset(marker)


def read_deadline():
    return _deadline.get()


def store():
    path = directory(Path.home())
    for part in (".config", "ccbox", "team"):
        path /= part
        if _deadline.get() is None:
            path.mkdir(mode=0o700, exist_ok=True)
        else:
            try:
                path.lstat()
            except FileNotFoundError:
                return None
        info = directory(path).stat()
        require(info.st_uid == os.getuid() and not info.st_mode & (0o077 if part == "team" else 0o022),
                "宿主组织目录权限异常")
    return path


def initial():
    return dict(schema=1, version=0, sessions={}, defaults=DEFAULTS.copy(), starts={}, profiles={})


def commit(s):
    require(_deadline.get() is None, "只读查看禁止写入")
    require(len(json.dumps(s, ensure_ascii=False).encode()) <= LIMIT, "请先在宿主归档组织记录")
    save(store() / "registry.json", s)
    # Hints never grant access or contain a message. They are disposable,
    # unlike the durable per-recipient notices in the registry.
    unread = {m["to"] for m in s.get("mail", []) if m["status"] == "queued"}
    for sid, row in s["sessions"].items():
        if row["status"] != "active" or not marked(row):
            continue
        flag = Path(row["priv"]) / "team-unread"
        try:
            hint = Path(row["priv"]) / "team-model"
            if row.get("modelQueued"):
                if not hint.exists():
                    hint.touch(mode=0o600, exist_ok=False)
            elif hint.exists():
                hint.unlink()
            if sid in unread:
                if not flag.exists():
                    flag.touch(mode=0o600, exist_ok=False)
            else:
                flag.unlink(missing_ok=True)
        except OSError:
            pass


@contextmanager
def locked():
    root = store()
    reading = _deadline.get()
    if reading and root is None:
        yield dict(initial(), _absent=True)
        return
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        end = min(reading, time.monotonic()+.45) if reading else time.monotonic()+35
        while True:
            try:
                fcntl.flock(fd, (fcntl.LOCK_SH if reading else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                require(time.monotonic() < end, "管理变更进行中，请核对原操作")
                time.sleep(.08)
        path = root / "registry.json"
        try:
            path.lstat()
        except FileNotFoundError:
            s = dict(initial(), _absent=True) if reading else initial()
        else:
            s = decode(read(path, LIMIT))
        require(s["schema"] == 1)
        s["defaults"].setdefault("codexIsolation", True)
        yield s
    finally:
        os.close(fd)


def marker(row):
    return Path(row["priv"]) / SESSION


def marked(row):
    try:
        return (read(marker(row), 64).decode() == row["id"]
                and read(Path(row["priv"]) / "cid", 128).decode().strip() == row["cid"]
                and int(read(Path(row["priv"]) / "pid", 32)) == row["pid"])
    except (OSError, ValueError, Refused):
        return False


def lead(row):
    return row["role"] != "worker" and row["status"] == "active"


def badge(row):
    """The legacy bridge marker is an interlock, not the authority."""
    require(marked(row), "原桥记录不一致")
    path = Path(row["priv"]) / "lead"
    if lead(row):
        if not path.exists():
            path.touch(mode=0o600, exist_ok=False)
        require(stat.S_ISREG(path.lstat().st_mode))
    else:
        path.unlink(missing_ok=True)


def validate_defaults(data):
    require(isinstance(data, dict) and data.keys() == DEFAULTS.keys()
            and all(type(data[k]) is bool for k in ("unified", "codexIsolation"))
            and all(data[k] in policy.ROLES for k in (*LABELS, "all")), "默认权限格式错误")


def isolation():
    # A team launcher holds the registry lock while the new PTY starts.
    # Atomic replacement gives readers a complete old or new snapshot.
    path = Path.home() / ".config" / "ccbox" / "team" / "registry.json"
    if not os.path.lexists(path):
        return True
    require(path.parent == store())
    value = decode(read(path, LIMIT))["defaults"].get("codexIsolation", True)
    require(type(value) is bool, "Codex 后台设置无效")
    return value


def startup(defaults, agent, manual, requested, native):
    validate_defaults(defaults)
    if native:
        return "worker"
    if requested:
        return "leader"
    if manual:
        return defaults["all" if defaults["unified"] else agent]
    return "worker"


def safe_env():
    # Deliberately unbound host query. Otherwise worker-list omits other Runs.
    env = {k: v for k, v in os.environ.items() if not k.startswith("ORCA_")
           or k in ("ORCA_USER_DATA_PATH", "ORCA_SERVE_RUNTIME")}
    env["LC_ALL"] = "en_US.UTF-8"
    return env


class Local:
    def __init__(self, runtime, project):
        self.runtime, self.project = runtime, project
        self.env = safe_env()
        self.bin = os.environ.get("CCBOX_ORCA_BIN") or shutil.which("orca")
        require(self.bin and os.path.isabs(self.bin))
        self.deadline = _deadline.get() or time.monotonic() + 90

    def guard(self):
        require(time.monotonic() < self.deadline, "身份复核超时")

    def call(self, *args):
        # Orca infers a bound Run from cwd even without a terminal handle.
        # An authority check must see *all* Runs, including a former owner.
        if args[:2] == ("orchestration", "worker-list") and "--run" not in args:
            unbound = copy.copy(self)
            unbound.project = str(ROOT / "orca/lib")
            # Even outside a checkout the CLI can select the sole live pane.
            # Use its identity-less marker for this read only. Still require
            # scope.source=all and complete pagination on every page.
            unbound.env = dict(self.env, PWD=unbound.project, ORCA_STRUCTURED_SESSION="1")
            unbound.env.pop("ORCA_TERMINAL_HANDLE", None)
            return Host.call(unbound, *args)
        return Host.call(self, *args)

    def native(self, term):
        # A retained PTY can appear on multiple pages. Only its current
        # resource owner is authoritative. Do not rely on creation order.
        args, seen, cursors, matches = [], {}, set(), {}
        total = None
        for _ in range(100):
            items = self.call("orchestration", "worker-list", "--full", "--limit", "100", *args)
            page = items["page"]
            require(items["scope"]["source"] == "all" and not items.get("truncated")
                    and type(page["total"]) is int and total in (None,page["total"]),
                    "原生派发范围不完整")
            total = page["total"]
            for w in items["workers"]:
                did = token(w["dispatchId"])
                require(did not in seen, "派发分页已变化")
                res = w.get("resource") or {}
                seen[did] = (w["runId"],w.get("agentTerminalHandle"),res.get("terminalHandle"))
                if term in (w.get("agentTerminalHandle"), res.get("terminalHandle")):
                    matches[did] = w
            if page["hasMore"] is False:
                require(total==len(seen) and not page.get("nextCursor"), "原生派发分页不完整")
                break
            cursor = page["nextCursor"]
            require(page["hasMore"] is True and items["workers"] and cursor and cursor not in cursors)
            cursors.add(cursor)
            args = ["--cursor", cursor]
        else:
            raise Refused("原生派发清单过长，无法确认身份")
        if not matches:
            return None
        owners = [w for did,w in matches.items() if (w.get("resource") or {}).get("ownerDispatchId")==did]
        require(len(owners)==1, "没有唯一的原生终端所有者")
        w = owners[0]
        res = w["resource"]
        # Some global projections redact an earlier owner's handle. Its
        # dispatch must still be visible in this Run, with no conflicting PTY.
        prior = res["priorOwnerDispatchIds"]
        require(res["terminalHandle"]==term and res["endpointId"]==self.runtime
                and isinstance(prior,list) and w["dispatchId"] not in prior
                and len(prior)==len(set(prior)) and set(matches)-{w["dispatchId"]} <= set(prior)
                and all(did in seen and seen[did][0]==w["runId"] and
                        all(h in (None,term) for h in seen[did][1:]) for did in prior),
                "原生终端与历史派发链不符")
        run = self.call("orchestration", "run-show", "--id", token(w["runId"]), "--full")["run"]
        require(run["id"] == w["runId"])
        return dict(dispatch=w["dispatchId"], task=w["taskId"], run=w["runId"],
                    coordinator=run["coordinator_handle"], owner=res["ownerDispatchId"],
                    endpoint=res["endpointIncarnation"], generation=run["consumer_generation"])


def lookup(row):
    host = Local(row["runtime"], row["project"])
    host.handle, host.instance, host.tree = row["term"], row["instance"], row["tree"]
    Host.check_terminal(host)
    host.repo = token(host.tree.partition("::")[0])
    host.common = directory(Path(row["common"]))
    require(host.common.name == ".git")
    wt = host.call("worktree", "show", "--worktree", "id:" + host.tree)["worktree"]
    require(Host.validate(host, wt) == "manageable" and wt["path"] == host.project
            and wt["id"] == host.tree and wt["address"]["worktree"] == selector(wt))
    details = docker(host, "container", "inspect", "-f", INSPECT, row["cid"])
    require(details == "|".join([row["cid"], "true", "true", "true", "1", host.handle,
                                 row["mode"], host.project, LABELS[row["agent"]]]),
            "容器身份或启动参数已变")
    return host, wt


def identity(priv, runtime, instance, tree):
    priv = Path(priv).resolve(strict=True)
    require(priv.name.startswith("ccbox-orca.") and not priv.stat().st_mode & 0o077
            and priv.stat().st_uid == os.getuid())
    launch = decode(read(priv / "mounts.json"))
    cid = read(priv / "cid", 128).decode().strip()
    agent = {"agy": "antigravity"}.get(launch["agent"], launch["agent"])
    require(re.fullmatch("[a-f0-9]{64}", cid) and agent in LABELS and launch["mode"] in ("run","shell"))
    row = dict(id=uuid.uuid4().hex, priv=str(priv), pid=int(read(priv / "pid", 32)),
               term=token(launch["terminal"]), cid=cid, mode=launch["mode"], agent=agent,
               runtime=runtime, instance=instance, tree=tree, project=launch["project"],
               common=launch["common"], created=time.time(), root=str(ROOT))
    if row["mode"] == "shell":
        engine = docker(Local(runtime, row["project"]), "info", "-f", "{{.ID}}")
    host, wt = lookup(row)
    if row["mode"] == "shell":
        # Shell has no Agent recovery record. Capture the exact running
        # instance between matching engine observations at registration.
        from org_resources import container_identity
        running, shell = container_identity(host, row)
        require(running and engine and len(engine) <= 128
                and docker(host, "info", "-f", "{{.ID}}") == engine,
                "无法确认 shell 原引擎或运行实例")
        row.update(closingEngine=engine, shellIdentity=shell)
    info = Path(row["project"]).stat()
    row.update(worktree=wt["instanceId"], branch=wt["branch"], device=info.st_dev, inode=info.st_ino)
    custody = host.native(row["term"])
    row.update(native=bool(custody), custody=custody)
    if row["mode"] == "run" and "recovery" in launch:
        from org_recovery import capture
        capture(row, host, launch)
    return row


def verify(row, custody=False):
    require(row["status"] == "active" and row["root"] == str(ROOT)
            and marked(row), "会话已结束、版本不同或身份不符")
    os.kill(row["pid"], 0)
    host, wt = lookup(row)
    info = Path(row["project"]).stat()
    require((info.st_dev, info.st_ino, wt["branch"], wt["instanceId"]) ==
            (row["device"], row["inode"], row["branch"], row["worktree"]), "工作树身份已变")
    if custody:
        native = host.native(row["term"])
        require(bool(native) == row["native"] and (not native or native == row["custody"]),
                "原生归属发生变化，待交接")
    return host


def record(s, row, actor):
    require(all(v["status"] != "active" or (row["cid"] != v["cid"]
                and (row["runtime"], row["term"]) != (v["runtime"], v["term"]))
                for v in s["sessions"].values()), "原终端已有会话记录")
    if row.get("agent") == "claude" and row.get("mode") == "run" and row.get("recovery"):
        rec = row["recovery"]
        rec.pop("resumePendingUntil", None)
        if rec.get("resumeKind") == "exact":
            from org_recovery import RESUME_WINDOW, check_claude
            check_claude(s, row)
            # Commit under the same registry lock, before the gate opens.
            if not rec.get("unconfirmed"):
                rec["resumePendingUntil"] = time.time() + RESUME_WINDOW
        rec.pop("resumeKind", None)
    policy.register(s, row, actor)
    with marker(row).open("x") as out:
        out.write(row["id"])
    s["version"] += 1
    commit(s)
    badge(row)
    return row


def join(priv, runtime, instance, tree, manual):
    row = identity(priv, runtime, instance, tree)
    require(row["pid"] == os.getppid() and row["term"] == os.environ["ORCA_TERMINAL_HANDLE"])
    # A dispatch may have bound this terminal since the image check. A manual
    # launch must never turn into a worker before the registration gate opens.
    require(not (row["native"] and os.environ.get("CCBOX_ORCA_FOREGROUND")),
            "手动启动后终端已绑定派发，未放行客户端")
    with locked() as s:
        requested = (Path(priv) / "lead").is_file()
        row["role"] = startup(s["defaults"], row["agent"], manual == "manual", requested, row["native"])
        if row["native"]:
            for r in s["sessions"].values():
                if (r["status"] == "active" and r["runtime"] == runtime and lead(r)
                        and r["term"] == row["custody"]["coordinator"] and marked(r)):
                    require(row["custody"]["endpoint"] == instance
                            and row["custody"]["dispatch"] == row["custody"]["owner"])
                    leader = verify(r, True)
                    require(not r.get("pending") and not r.get("mailPending")
                            and not r.get("inheritedMail") and not r.get("continuing")
                            and not r.get("stopFence") and r["common"] == row["common"])
                    import org_fences
                    org_fences.separate(s,r,row)
                    if r["native"]:
                        import org_mail
                        fixed_chain(s,r,leader)
                        org_mail.authorize(s,r,leader,row["custody"]["run"])
                        info = leader.call("orchestration","worker-show","--dispatch",
                                           token(row["custody"]["dispatch"]),"--full")
                        require(info["dispatch"]["creatorDispatchId"] == r["custody"]["dispatch"],
                                "下级派发未归属当前上行创建链")
                    row["manager"] = row["creator"] = r["id"]
                    row["managerEpoch"] = r["epoch"]
                    break
        record(s, row, None)


def current(s, priv):
    sid = read(Path(priv) / SESSION, 64).decode()
    r = s["sessions"][sid]
    require(r["priv"] == str(Path(priv).resolve()) and r["pid"] == os.getppid()
            and r["term"] == os.environ.get("ORCA_TERMINAL_HANDLE") and marked(r),
            "当前会话身份不符")
    return r


def bridge_gone(row):
    """For explicit loss or release observations. A reused PID is inconclusive."""
    pid = row["pid"]
    require(type(pid) is int and pid > 1)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        try:
            Path(row["priv"]).lstat()
        except FileNotFoundError:
            return True
        return marked(row)
    return False


def stale(s):
    changed = False
    for sid, row in s["sessions"].items():
        if row["status"] != "active":
            continue
        try:
            os.kill(row["pid"], 0)
            if marked(row):
                continue
        except ProcessLookupError:
            pass
        policy.depart(s, sid, "lost")
        changed = True
    if changed:
        s["version"] += 1
        commit(s)


def public(row):
    result = {k: row.get(k) for k in ("id", "agent", "project", "role", "manager", "creator",
                                      "native", "status", "pending", "branch", "worktree", "job")}
    if "recovery" in row:
        result.update({k: row["recovery"].get(k) for k in
                       ("sessionId", "version", "isolated", "verified", "resumedFrom")})
    if row.get("reader"):
        result["reader"] = {k:row["reader"][k] for k in ("id","generation")}
    if row.get("mailPending"):
        result["mailPending"] = row["mailPending"]
    if row.get("inheritedMail"):
        result["inheritedMail"] = row["inheritedMail"]
    if row.get("custody"):
        result["dispatch"] = row["custody"]["dispatch"]
        result["fixedLeader"] = bool(row.get("fixed"))
    rec = row.get("recovery",{})
    extra = rec.get("mounts",[]) + rec.get("delegated",[])
    if extra:
        result.update(extraMounts=extra, mountWarning="职级变化不会卸载现有目录，缩权请交接到新容器")
    if row.get("continuing") or row.get("stopPlan") or row.get("stopFence"):
        result["unresolved"] = "续单或回收结果待核实，禁止重发"
    if row.get("abandonFence"):
        result["unresolved"]="撤派或结果待核，原派发不再授权。保留文件，请原主管 team abandon-check"
    return result


def fixed_chain(s,row,host,appoint=False):
    """The two Runs are distinct. Only the original Director can appoint this employee."""
    import org_mail
    c = row["custody"]
    manager = s["sessions"].get(row.get("manager"))
    require(manager and manager["id"] == row["creator"] and not manager["native"]
            and manager["role"] in ("director","od") and not manager.get("pending")
            and manager["runtime"] == row["runtime"] and manager["common"] == row["common"]
            and not manager.get("inheritedMail") and not manager.get("stopFence") and not manager.get("continuing")
            and row.get("managerEpoch")==manager["epoch"] and not row.get("pending")
            and not row.get("mailPending") and not row.get("continuedFrom")
            and c["coordinator"] == manager["term"] and c["owner"] == c["dispatch"]
            and c["endpoint"] == row["instance"], "固定团队创建链已变，请先核对交接")
    import org_fences
    org_fences.separate(s,manager,row)
    upstream = verify(manager,True)
    run = org_mail.authorize(s, manager, upstream, c["run"])
    info = org_mail.active(host,row)
    res = info["terminalResource"]
    require(run["consumer_generation"] == c["generation"] and info["dispatch"]["creatorDispatchId"] is None
            and not res["priorOwnerDispatchIds"] and res["originDispatchId"] == c["dispatch"]
            and res["worktreeId"] == row["tree"] and res["ownershipState"] == "owned"
            and info["observation"]["status"]=="live" and info["observation"]["exactWorker"] is True
            and info["worker"]["state"] in ("ready","active"), "未确认原生员工身份")
    pin = dict(managerEpoch=manager["epoch"], dispatch=c["dispatch"], resource=res["id"])
    if appoint:
        require(not manager.get("busy") and not row.get("busy") and not row.get("reader")
                and org_mail.current(host,row) is None, "已有在途请求或其他 Run")
    else:
        require(row["role"]=="leader" and row.get("fixed")==pin, "没有固定团队任命")
    return pin


def eligible(s,row):
    require(not row.get("abandonFence"),"撤派或结果待核，原派发不再授权")
    require(not row.get("pending") and not row.get("mailPending")
            and not row.get("inheritedMail"), "待交接或仅限收信，禁止管理")
    if row["native"] and row["role"]!="worker":
        fixed_chain(s,row,verify(row,True))


def change(s, actor, target, role, manager="auto"):
    before = {k: policy._snapshot(r) for k, r in s["sessions"].items()}
    terms = {k: r.get("managerEpoch") for k, r in s["sessions"].items()}
    employee = s["sessions"][target]
    if role!=employee["role"] or manager not in ("auto",employee.get("manager")):
        from org_direct import before_change
        before_change(s,employee,role)
    fixed = None
    if (employee["native"] and employee.get("managerEpoch") and employee["role"]=="worker"
            and role=="leader" and manager in ("auto",employee["manager"])
            and actor in (None,employee["manager"]) and employee.get("manager")
            and s["sessions"][employee["manager"]]["role"] in ("director","od")):
        fixed = fixed_chain(s,employee,verify(employee,True),appoint=True)
        manager = employee["manager"]
    row = policy.change(s, actor, target, role, manager=manager, fixed=fixed)
    changes = [r for k, r in s["sessions"].items()
               if before[k] != policy._snapshot(r) or terms[k] != r.get("managerEpoch")]
    for r in changes:
        require(not r.get("busy") and not r.get("stopPlan") and not r.get("continuing"),
                "此会话有指令在执行，请待原回执确认")
        verify(r, True)
        prior = before[r["id"]]["manager"]
        if prior:
            import org_fences
            org_fences.separate(s,s["sessions"][prior],r)
            require(not any(s["sessions"][prior].get(k) for k in ("busy","continuing")),
                    "原主管指令仍在执行")
            verify(s["sessions"][prior], True)
        if r.get("manager"):
            verify(s["sessions"][r["manager"]], True)
    if changes:
        # Remove revoked badges before committing. A crash can deny a request,
        # never turn an old badge into an appointment.
        for r in changes:
            if not lead(r):
                badge(r)
        s["version"] += 1
        commit(s)
        for r in changes:
            badge(r)
    return public(row)


def leave(priv):
    with locked() as s:
        r = current(s, priv)
        if r["status"] == "active":
            policy.depart(s, r["id"], "lost")
            s["version"] += 1
            commit(s)
