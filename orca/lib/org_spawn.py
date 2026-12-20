"""Create a new local PTY with no native Dispatch. No shell interpolation of jobs or client args."""
import hashlib
import os
from pathlib import Path
import re
import shlex
import sys
import time
import uuid

sys.path.append(str(Path(__file__).resolve().parent))
from grant_dispatch import inspect, cid_for
from grant_paths import plan, merge
import org_policy as policy
from org_state import ROOT, Local, identity, public, record, store, verify, commit
from worktree_host import Host, decode, directory, read, require, save, selector, token
from worktree_dispatch import (LABELS, docker, idle, containers, registry, overlaps,
                               checkout_identity, check_previous)


def parse(args):
    opts, grants = {}, []
    keys = ("--request", "--agent", "--worktree", "--role", "--spec", "--model", "--effort",
            "--codex-isolation")
    access = {"-w": "rw", "--rw": "rw", "-r": "ro", "--ro": "ro"}
    require(len(args) % 2 == 0)
    for key, value in zip(args[::2], args[1::2]):
        if key in access:
            grants.append([access[key], value])
        else:
            require(key in keys and key not in opts and value and not value.startswith("-"),
                    "未知或重复的独立启动参数")
            opts[key] = value
    require(opts.get("--agent") in LABELS and opts.get("--role", "worker") in policy.ROLES[:3],
            "请指定支持的客户端和下级职级")
    allowed = os.environ.get("CCBOX_ORCA_LEAD_AGENTS", ",".join(LABELS))
    require(opts["--agent"] in allowed.split(","), "宿主未开放该客户端的派工")
    if "--codex-isolation" in opts:
        require(opts["--agent"] == "codex" and opts["--codex-isolation"] in ("on", "off"),
                "只有 Codex 接受 --codex-isolation on|off")
    require(0 < len(opts.get("--spec", "").strip().encode()) <= 4096, "需要任务说明，最长 4096 字节")
    require(re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", opts.get("--request", "")), "需要唯一 --request 编号")
    value = opts.get("--worktree", "")
    require(value.startswith("identity:wt2:local:") or re.fullmatch(r"(id:)?[\w-]+::/.+", value),
            "独立启动仅接受已有本地工作树的完整 ID 或 selector")
    if "--model" in opts:
        require(re.fullmatch(r"[A-Za-z0-9_.:/@\[\]-]{1,120}", opts["--model"]), "模型编号无效")
    if "--effort" in opts:
        require("--model" in opts and opts["--effort"] in ("low","medium","high","xhigh","max")
                and opts["--agent"] in ("claude", "codex"), "该客户端或模型未确认支持此 effort")
    return opts, grants


def argv(opts, profile):
    agent = opts["--agent"]
    args = list(profile)
    if "--model" in opts:
        args.extend(["--model", opts["--model"]])
    if "--effort" in opts:
        eff = opts["--effort"]
        args.extend(["-c", f'model_reasoning_effort="{eff}"'] if agent == "codex" else ["--effort", eff])
    args.append("这是独立 ccbox 会话。先执行 orca team me 和 orca team inbox。"
                "用 orca team complete 加交付说明汇报，管理者变动时重新核对。任务如下\n" + opts["--spec"])
    return args


class Placement(Local):
    refresh = Host.refresh
    show = Host.show
    _show = Host._show
    validate = Host.validate
    ancestry = Host.ancestry
    resolve = Host.resolve

    def __init__(self, actor, value, *, resuming=False):
        super().__init__(actor["runtime"], actor["project"])
        v = value if value.startswith(("identity:", "id:")) else "id:" + value
        row = self.call("worktree", "show", "--worktree", v)["worktree"]
        self.tree, self.repo = row["id"], token(row["repoId"])
        repo = self.call("repo", "show", "--repo", "id:" + self.repo)["repo"]
        require((not resuming and actor["role"] == "od")
                or str(Path(repo["path"]) / ".git") == actor["common"],
                "只有 OD 可跨项目启动")
        self.common = directory(Path(repo["path"]) / ".git")
        self.key = hashlib.sha256(str(self.common).encode()).hexdigest()
        self.priv = Path(actor["priv"])
        Host.lock_repo(self)
        self.refresh()
        require(self.resolve(value) == self.tree and (self.tree == actor["tree"] if resuming
                                                     else self.tree != actor["tree"]),
                "请在空闲的另一棵树启动独立会话")
        self.target = checkout_identity(self, self.tree)
        self.original_head = self.rows[self.tree]["head"]
        # Use the same unresolved-dispatch fence as precise worker-start.
        if (self.store / "dispatches.json").exists():
            data = registry(self)
            require(not any(overlaps(r["tree"], self.target) for r in data["pending"].values()),
                    "目标有未决派发")
            check_previous(self, data, self.target, None, {})
        self.prior = idle(self, self.target)


def launch_data(priv):
    launch = decode(read(Path(priv) / "mounts.json"))
    launch["mounts"] = launch["snapshot"]["mounts"]
    return launch


def ticket_mounts(path, launch, mounts, explicit, priv):
    ticket = decode(read(path))
    require(path == store() / (ticket["id"] + ".json") and ticket["expires"] > time.time()
            and ticket["term"] == launch["terminal"] and ticket["tree"]["path"] == launch["project"]
            and ticket["common"] == launch["common"] and launch["mode"] == "run"
            and ticket["agent"] == {"agy":"antigravity"}.get(launch["agent"], launch["agent"]))
    mounts = merge(ticket["plan"], launch["project"], mounts, explicit) if ticket["plan"] else mounts
    # Only one launcher may claim a ticket. The bridge confirms its PTY and CID before opening the gate.
    with path.with_suffix(".claim").open("x") as stream:
        stream.write(str(Path(priv).resolve()))
    return ticket["id"], mounts


def boot(path):
    """Only ever run as a fixed, newly created terminal's foreground process."""
    path = Path(path)
    for _ in range(120):
        if path.exists():
            break
        time.sleep(.05)
    directory(path.parent)
    require(path.parent.stat().st_uid == os.getuid() and path.parent.stat().st_mode & 0o077 == 0)
    ticket = decode(read(path))
    require(ticket["term"] == os.environ["ORCA_TERMINAL_HANDLE"] and ticket["expires"] > time.time()
            and os.getcwd() == ticket["tree"]["path"] and ticket["root"] == str(ROOT))
    env = ticket["env"]
    env.update(ORCA_TERMINAL_HANDLE=ticket["term"], CCBOX_TEAM_BOOT=str(path))
    args = [str(ROOT / "ccbox"), "--agent", ticket["agent"]]
    if ticket.get("codexIsolation"):
        args.extend(["--codex-isolation", ticket["codexIsolation"]])
    if ticket["isolated"]:
        args.append("--isolated")
    os.execve(args[0], [*args, "--", *ticket["args"]], env)


def start(s, actor, args):
    row = s["sessions"][actor]
    opts, requests = parse(args)
    role = opts.get("--role", "worker")
    require(policy.ROLES.index(row["role"]) > policy.ROLES.index(role), "只能创建下级")
    require(not row["native"] and not row.get("pending"), "请先完成交接")
    host = verify(row, True)
    key = actor + "/" + opts["--request"]
    require(key not in s["starts"], "请求号已使用，先用 team receipt 核对，禁止重派")
    require(sum(r["at"] > time.time()-600 and r["actor"] == actor for r in s["starts"].values()) < 6,
            "十分钟内最多独立启动六次")
    agent = opts["--agent"]
    leader = launch_data(row["priv"])
    grant = plan(leader["snapshot"], requests) if requests else None
    checks = {p: "ro" for p in grant["guards"]} if grant else {}
    if grant:
        checks.update(grant["paths"])
    physical = inspect(host, row["cid"], leader, checks, leader_source=True)
    place = Placement(row, opts["--worktree"])
    tree = place.target
    require(not any(t["state"] == "pending" and t["tree"] == tree["instanceId"]
                    for t in s["starts"].values()), "原启动未确认，请先由宿主核验")
    return launch(s, row, key, place, agent, argv(opts, s["profiles"].get(agent, [])),
                  role, bool(os.environ.get("CCBOX_TEAM_ISOLATED")), opts.get("--codex-isolation"),
                  requests, grant, checks, (host, leader, physical))


def launch(s, row, key, place, agent, args, role, separate, isolation, requests, grant, checks,
           delegation=None):
    # Both flows use the same private ticket and actual Docker gate. Only
    # a current verified delegator may confer grants or management rights.
    tree = place.target
    actor = row["id"]
    uid = str(uuid.uuid4())
    path = store() / (uid + ".json")
    claim = path.with_suffix(".claim")
    operation = dict(id=uid, actor=actor, at=time.time(), state="pending", tree=tree["instanceId"],
                     requested=requests, agent=agent, role=role)
    s["starts"][key] = operation
    commit(s)
    # Never put the agent, model, spec, grants or a caller-specified command in the shell.
    command = shlex.join(["exec", "/usr/bin/python3", "-ISB", "-X", "utf8", str(Path(__file__).resolve()), str(path)])
    try:
        term = place.call("terminal","create","--worktree",selector(tree),
                          "--keep-open","--command",command)["terminal"]
        handle = token(term["handle"])
        require(handle not in place.prior and term["worktreeId"] == tree["id"]
                and term["executionHostId"] == "local" and handle != row["term"])
        operation.update(terminal=handle, instance=term["ptyId"] + ":" + term["incarnationId"])
        commit(s)
        names = ("HOME","PATH","TMPDIR","USER","LOGNAME","SHELL","TERM","LANG","DOCKER_HOST",
                 "DOCKER_CONTEXT","DOCKER_CONFIG","ORCA_USER_DATA_PATH","ORCA_SERVE_RUNTIME",
                 "CCBOX_MEMORY","CCBOX_CPUS","CCBOX_PIDS","CCBOX_IMAGE","CCBOX_CLAUDE_TRUST")
        if delegation:
            host, leader, physical = delegation
        else:
            host = place
        env = {k:host.env[k] for k in names if k in host.env}
        save(path, dict(id=uid, agent=agent, args=args, requested=requests,
                        codexIsolation=isolation,
                        term=handle, root=str(ROOT), tree=tree, common=str(place.common),
                        isolated=separate, env=env,
                        plan=grant, expires=time.time()+24))
        for _ in range(180):
            if claim.exists() and claim.stat().st_size:
                priv = Path(read(claim, 4096).decode())
                if (priv / "team-ready").is_file():
                    break
            time.sleep(.1)
        else:
            raise ValueError("启动回执未明，已禁止重复派发")
        new = identity(priv, row["runtime"], operation["instance"], tree["id"])
        require(not new["native"] and new["term"] == handle and new["agent"] == agent
                and new["worktree"] == tree["instanceId"] and new["branch"] == tree["branch"]
                and (new["device"],new["inode"]) == (tree["dev"],tree["ino"])
                and containers(place, tree) == [new["cid"]] and cid_for(place, handle) == new["cid"])
        place.refresh()
        require(place.rows[place.tree]["head"] == place.original_head and
                checkout_identity(place, place.tree) == tree)
        if grant:
            require(plan(leader["snapshot"], requests) == grant)
        actual = inspect(place, new["cid"], launch_data(priv), checks, uid)
        if delegation:
            require(actual == physical == inspect(host, row["cid"], leader, checks, leader_source=True))
            verify(row, True)
            new.update(role=role, job=dict(id=uid, state="working"))
            record(s, new, actor)
        else:
            from org_recovery import authorize_resume
            authorize_resume(s, place, row, new)
        operation.update(session=new["id"], cid=new["cid"], state="authorized")
        commit(s)
        docker(place, "exec","-u","dev",new["cid"],"/usr/bin/python3","-ISB","-c",
               'import sys;open("/tmp/ccbox-grant-"+sys.argv[1],"x").close()',uid)
        operation["state"] = "started"
        commit(s)
        return public(new)
    finally:
        path.unlink(missing_ok=True)
        claim.unlink(missing_ok=True)
        os.close(place.lock)


if __name__ == "__main__":
    boot(sys.argv[1])
