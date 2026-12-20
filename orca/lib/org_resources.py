"""Bounded Owner diagnostics. None of these observations authorizes a stop."""
import copy
import os
from pathlib import Path
from types import SimpleNamespace
import re
import subprocess
import time

from org_state import ROOT, Local, marked, safe_env
from worktree_dispatch import INSPECT, LABELS, docker
from worktree_host import Host, Refused, directory, require, selector, token


_RELAY_FDS = "7,8"  # orca/bridge opens exactly this pair when attaching.


def _bridge(row, deadline):
    private = directory(Path(row["priv"]))
    st = private.stat()
    require(private.name.startswith("ccbox-orca.") and st.st_uid == os.getuid()
            and not st.st_mode & 0o077 and marked(row))
    # The original bridge holds both private relay FIFOs. A live PID alone
    # might identify an unrelated process after reuse.
    pid = row["pid"]
    require(type(pid) is int and pid > 1)
    paths = [private / name for name in ("to", "from")]
    require(all(not p.is_symlink() and p.is_fifo() for p in paths))
    stamps = [p.lstat() for p in paths]
    result = subprocess.run(["/usr/sbin/lsof", "-nP", "-a", "-p", str(pid), "-Fin", "-d", _RELAY_FDS],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=min(1, deadline-time.monotonic()), check=True)
    names = set(result.stdout.decode().splitlines())
    require(not result.stderr and "p"+str(pid) in names
            and all("n"+str(p) in names and "i"+str(old.st_ino) in names
                    and os.path.samestat(old, p.lstat()) for p, old in zip(paths, stamps)) and marked(row))
    return dict(state="observed", evidence="原登记与桥接双管道句柄相符")


def _terminal(host, row):
    term = token(row["term"])

    t = host.call("terminal", "show", "--terminal", term)["terminal"]
    require(t["handle"] == term and t["executionHostId"] == "local"
            and t["worktreeId"] == row["tree"] and t["worktreePath"] == row["project"])
    require(t["ptyId"] and t["incarnationId"])
    if t["ptyId"] + ":" + t["incarnationId"] != row["instance"]:
        return dict(state="identity_changed", evidence="PTY 实例变化，禁止据此停止")
    if t["connected"] is True and t["writable"] is True and t["orphaned"] is False:
        return dict(state="live", evidence="原 PTY 可写", client=t.get("agentIdentity") == row["agent"])
    if t["connected"] is False and t["writable"] is False:
        # Like org_recovery.evidence, retain only status. No tail, preview or title.
        result = host.call("terminal", "read", "--terminal", term, "--limit", "1")["terminal"]
        require(result["handle"] == term)
        if result["status"] == "exited":
            return dict(state="exited", evidence="原 PTY 不可写且状态为 exited")
    return dict(state="disconnected", evidence="连接异常，未证实退出")


def _engine(host, row):
    rec = row.get("recovery") or {"engine": row.get("closingEngine")}
    require(rec.get("engine") and not rec.get("unconfirmed")
            and docker(host, "info", "-f", "{{.ID}}") == rec["engine"])
    return rec


def container_identity(host, row):
    fmt = INSPECT + "\n{{.Image}}\n{{.State.StartedAt}}"
    lines = docker(host, "container", "inspect", "-f", fmt, row["cid"]).splitlines()
    require(len(lines) == 3, "容器实例证据不完整")
    fields, image, started = lines
    parts = fields.split("|", 2)
    require(len(parts) == 3 and parts[1] in ("true", "false") and fields == "|".join([
        row["cid"], parts[1], "true", "true", "1", token(row["term"]), row["mode"],
        host.project, LABELS[row["agent"]]])
        and re.fullmatch(r"sha256:[a-f0-9]{64}", image) and started and started != "<no value>")
    return parts[1] == "true", dict(image=image, containerStart=started)


def _container(host, row):
    cid = row["cid"]
    require(re.fullmatch("[a-f0-9]{64}", cid))
    rec = _engine(host, row)
    found = docker(host, "ps", "-aq", "--no-trunc", "--filter", "id="+cid)
    if found:
        require(found == cid)
        running, identity = container_identity(host, row)
        expected = row.get("shellIdentity") if row["mode"] == "shell" else rec
        require(expected and all(expected.get(k) == v for k, v in identity.items()),
                "原容器镜像或启动时间缺失或变化")
        return dict(state="running" if running else "stopped",
                    evidence="原引擎、完整容器 ID、标签、镜像与启动时间一致")
    return dict(state="absent", evidence="原引擎含停止容器的清单未见原完整 ID")


def _services(host, row):
    _engine(host, row)
    servers = docker(host, "ps", "-a", "--no-trunc", "--filter", "label=ccbox=1",
                     "--filter", "label=ccbox.mode=serve", "--filter", "label=ccbox.project="+host.project,
                     "--format", "{{.ID}}|{{.State}}").splitlines()
    require(all(re.fullmatch(r"[a-f0-9]{64}\|[a-z]+", line) for line in servers))
    return dict(state="preserved" if servers else "none_seen", count=len(servers),
                running=sum(line.endswith("|running") for line in servers),
                evidence="同路径 ccbox serve 独立保留，不推断其他服务归属")


def _identity(host, row):
    st = directory(Path(host.project)).stat()
    require((st.st_dev, st.st_ino) == (row["device"], row["inode"]))


def _tree(host, row, key):
    host.repo = token(row["tree"].partition("::")[0])
    host.common = directory(Path(row["common"]))
    require(host.common.name == ".git")
    wt = host.call("worktree", "show", "--worktree", key)["worktree"]
    require(wt["id"] == row["tree"] and wt["path"] == host.project
            and wt["instanceId"] == row["worktree"] and wt["branch"] == row["branch"]
            and wt["address"]["worktree"] == key and Host.validate(host, wt) == "manageable")


def _ports(host, row, key):
    scan = host.call("ports", "--worktree", key)
    require(scan["executionHostId"] == "local" and not scan.get("unavailableReason")
            and isinstance(scan["ports"], list))
    seen = []
    for entry in scan["ports"]:
        p, owner = entry["port"], entry["owner"]
        require(type(p) is int and 0 < p < 65536 and entry["kind"] == "workspace"
                and owner["worktreeId"] == row["tree"] and owner["path"] == host.project)
        seen.append(p)
    return dict(state="unattributed" if seen else "none_seen", numbers=sorted(set(seen)),
                evidence="Orca 工作树监听候选，未核实会话归属、转发或共享，禁止触碰")


def _workspace(host, row, key, terminal):
    def scoped(kind, *args):
        result = host.call(kind, "list", "--worktree", key, *args)
        items = result[kind+"s"]
        require(isinstance(items, list) and result.get("truncated", False) is False)
        if kind in ("terminal", "agent"):
            scope = result["hostScope"]
            require(result["truncated"] is False and scope["hostIds"] == ["local"]
                    and scope["omittedHostIds"] == [])
        require(result.get("totalCount", len(items)) == len(items)
                and all(item.get("worktreeId", row["tree"]) == row["tree"] for item in items))
        if kind == "terminal":
            require(result["totalCount"] == len(items))
        return items

    terms = scoped("terminal", "--limit", "10000")
    peers = 0
    handles = {token(t["handle"]) for t in terms}
    require(len(handles) == len(terms))
    for t in terms:
        require(t["executionHostId"] == "local" and t["worktreePath"] == host.project
                and t["worktreeId"] == row["tree"] and t["orphaned"] is False)
        if t["connected"] is True:
            if t["handle"] != row["term"]:
                peers += 1
            else:
                require(terminal != "exited" and t["ptyId"] + ":" + t["incarnationId"] == row["instance"])
        else:
            require(t.get("verdict") == "exited" and t["connected"] is False and t["writable"] is False)
    agents = scoped("agent")
    require(all(a["kind"] in ("terminal","chat") for a in agents))
    tabs = scoped("tab")
    require(all(type(t.get("loaded", True)) is bool for t in tabs))
    loaded = sum(t.get("loaded", True) for t in tabs)
    chats = sum(a["kind"] == "chat" for a in agents)
    # A sleeping terminal Agent may remain in agent list with a final status.
    # A listed chat indicates a workspace item, not a live model turn.
    if any(t["connected"] for t in terms) or chats or loaded:
        state, note = "active", "仍有工作区活动或打开的页面，保留工作区"
    elif agents or terminal != "exited":
        state, note = "unknown", "仅余 Agent 记录或原终端状态未核实"
    else:
        state, note = "ended", "活动已结束，休眠未核实"
    return dict(state=state, otherTerminals=peers, browsers=len(tabs), loaded=loaded, chats=chats,
                agents=len(agents), evidence="本地同实例终端、Agent 与浏览器列表", note=note)


def _local(row, end):
    try:
        return Local(row["runtime"], row["project"])
    except Refused:
        # No installed Orca command. Still inspect the original Docker engine.
        def offline(*_):
            raise Refused("Orca 不可用")
        return SimpleNamespace(runtime=row["runtime"], project=row["project"], env=safe_env(),
                               deadline=end, call=offline, guard=lambda: require(time.monotonic() < end))


def inspect(row, *, host=None, deadline=None):
    """Fail closed per component. Do not hold an organization lock across this call."""
    names = dict(bridge="宿主桥", terminal="终端实例", container="容器", agent="Agent",
                 services="独立服务", ports="监听端口", workspace="工作区")
    result = {k: dict(state="unknown") for k in names}
    problems = []

    def probe(key, read):
        try:
            require(time.monotonic() < end)
            value = read()
            require(time.monotonic() < end)
            result[key].update(value)
        except Exception:
            # Optional CLI responses and historical records may have different
            # shapes. Never expose errors carrying paths, argv or reply text.
            result[key]["state"] = "unknown"
            result[key]["evidence"] = "限时内未核实" if time.monotonic() >= end else "查询失败、权限不足或证据不全"

    try:
        end = min(time.monotonic()+5, deadline if deadline is not None else float("inf"))
        if row.get("root"):
            result["bridge"]["version"] = "current" if row["root"] == str(ROOT) else "previous"
        probe("bridge", lambda: _bridge(row, end))
        host = copy.copy(host) if host is not None else _local(row, end)
        require(host.runtime == row["runtime"] and host.project == row["project"])
        host.deadline = end = min(end, host.deadline)

        def identity():
            _identity(host, row)
            require(time.monotonic() < end)

        identity()
        probe("terminal", lambda: _terminal(host, row))
        probe("container", lambda: _container(host, row))
        probe("services", lambda: _services(host, row))
        try:
            key = selector(dict(instanceId=row["worktree"]))
            _tree(host, row, key)
            probe("workspace", lambda: _workspace(host, row, key, result["terminal"]["state"]))
            probe("ports", lambda: _ports(host, row, key))
            _tree(host, row, key)
        except Exception:
            problems.append("工作树实例、分支或本地运行时未核实")
            for name in ("workspace", "ports"):
                result[name] = dict(state="unknown")
        for key, check in (("terminal", _terminal), ("container", _container)):
            before = result[key].copy()
            if before["state"] != "unknown":
                probe(key, lambda: check(host, row))
                if result[key] != before:
                    result[key] = dict(state="unknown")
                    problems.append(names[key]+"前后不一致")
        identity()
        terminal, container = result["terminal"], result["container"]["state"]
        if row["mode"] == "shell":
            result["agent"] = dict(state="shell", evidence="只登记了 shell")
        elif row["mode"] == "run" and container in ("stopped","absent"):
            result["agent"] = dict(state="exited", evidence="原执行容器已停止或消失，不代表交付或释放")
        elif row["mode"] == "run" and container == "running" and terminal.get("client") and terminal["state"] == "live":
            result["agent"] = dict(state="observed", evidence="原容器及终端类型匹配，不代表模型正在执行任务")
        if terminal["state"] in ("identity_changed", "disconnected"):
            problems.append(terminal["evidence"])
        if result["workspace"]["state"] == "ended" and terminal["state"] != "exited":
            result["workspace"] = dict(state="unknown")
    except Exception:
        problems.append("登记、路径、运行时或查询时限未核实")
        for name in names:
            if name != "bridge":
                result[name] = dict(state="unknown")
    problems.extend(label+"未知" for key, label in names.items() if result[key]["state"] == "unknown")
    result["unknown"] = problems
    return result
