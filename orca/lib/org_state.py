"""Host-private authority. One registry per macOS user, never mounted into Docker."""
from contextlib import contextmanager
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


def store():
    path = directory(Path.home())
    for part in (".config", "ccbox", "team"):
        path /= part
        path.mkdir(mode=0o700, exist_ok=True)
        info = directory(path).stat()
        require(info.st_uid == os.getuid() and not info.st_mode & (0o077 if part == "team" else 0o022),
                "宿主组织目录权限异常")
    return path


def initial():
    return dict(schema=1, version=0, sessions={}, defaults=DEFAULTS.copy(), starts={}, profiles={})


def commit(s):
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
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        end = time.monotonic() + 35
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                require(time.monotonic() < end, "管理变更进行中，请核对原操作")
                time.sleep(.08)
        path = root / "registry.json"
        s = decode(read(path, LIMIT)) if os.path.lexists(path) else initial()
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
        self.deadline = time.monotonic() + 90

    def guard(self):
        require(time.monotonic() < self.deadline, "身份复核超时")

    call = Host.call

    def native(self, term):
        args = []
        for _ in range(100):
            items = self.call("orchestration", "worker-list", "--full", "--limit", "100", *args)
            require(items["scope"]["source"] == "all", "原生派发范围不完整")
            for w in items["workers"]:
                res = w.get("resource") or {}
                if term in (w.get("agentTerminalHandle"), res.get("terminalHandle")):
                    run = self.call("orchestration", "run-show", "--id", token(w["runId"]), "--full")["run"]
                    require(run["id"] == w["runId"])
                    return dict(dispatch=w["dispatchId"], task=w["taskId"], run=w["runId"],
                                coordinator=run["coordinator_handle"], owner=res.get("ownerDispatchId"),
                                endpoint=res.get("endpointIncarnation"))
            if not items["page"]["hasMore"]:
                return None
            args = ["--cursor", items["page"]["nextCursor"]]
        raise Refused("原生派发清单过长，无法确认身份")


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
    host, wt = lookup(row)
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
    with locked() as s:
        requested = (Path(priv) / "lead").is_file()
        row["role"] = startup(s["defaults"], row["agent"], manual == "manual", requested, row["native"])
        if row["native"]:
            for r in s["sessions"].values():
                if (r["status"] == "active" and r["runtime"] == runtime and lead(r)
                        and r["term"] == row["custody"]["coordinator"] and marked(r)):
                    require(row["custody"]["endpoint"] == instance
                            and row["custody"]["dispatch"] == row["custody"]["owner"])
                    verify(r, True)
                    row["manager"] = row["creator"] = r["id"]
                    break
        record(s, row, None)


def current(s, priv):
    sid = read(Path(priv) / SESSION, 64).decode()
    r = s["sessions"][sid]
    require(r["priv"] == str(Path(priv).resolve()) and r["pid"] == os.getppid()
            and r["term"] == os.environ.get("ORCA_TERMINAL_HANDLE") and marked(r),
            "当前会话身份不符")
    return r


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
    return result


def change(s, actor, target, role, manager="auto"):
    before = {k: policy._snapshot(r) for k, r in s["sessions"].items()}
    row = policy.change(s, actor, target, role, manager=manager)
    changes = [r for k, r in s["sessions"].items()
               if before[k] != policy._snapshot(r)]
    for r in changes:
        require(not r.get("busy"), "此会话有指令在执行，请待原回执确认")
        verify(r, True)
        prior = before[r["id"]]["manager"]
        if prior:
            require(not s["sessions"][prior].get("busy"), "原主管指令仍在执行")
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
