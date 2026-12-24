"""One host-only, one-use directory delegation during a native Worker start."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import socket
import stat
import subprocess
import sys
import time
import uuid

from grant_binding import bind, pending
from grant_launch import SOCKET, claim_path, receive, send
from grant_paths import BIND, check_project, merge, plan
from worktree_dispatch import INSPECT, check_tasks, docker, image_preflight, options, start
from worktree_host import Refused, decode, read, require, save, token


# The actual dev user, in the original container mount namespace. Never run
# project code, shell fragments, or a command selected by the requester.
PROBE = r"""
import json, os, re, sys
def unescape(s):
    return re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1],8)), s)
def under(p, base):
    return p == base or p.startswith(base + '/')
paths, known = json.loads(sys.argv[1])
table = {}
for line in open('/proc/self/mountinfo', encoding='utf8'):
    cols = line.split()
    path = unescape(cols[4])
    if path in known:
        assert path not in table
        assert known[path] in cols[5].split(',')
        if path.endswith("/.git/config"):
            # A bind can still be listed after replacement. Prove that the
            # file actually reached by dev resolves to this read-only mount.
            assert known[path] == "ro" and os.path.realpath(path) == path
            with open(path, "rb") as cfg:
                fd = cfg.fileno()
                with open("/proc/self/fdinfo/" + str(fd)) as meta:
                    assert [s.split()[1] for s in meta if s.startswith("mnt_id:")] == [cols[0]]
                assert os.fstatvfs(fd).f_flag & os.ST_RDONLY
                assert not os.access(path, os.W_OK)
        table[path] = (cols[2], unescape(cols[3]))
    elif len(sys.argv) == 3 and path == sys.argv[2] + " (deleted)":
        assert "ro" in cols[5].split(',')
    else:
        assert not any(under(path, p) for p in paths)
assert os.getuid() == 1000
missing = set(known) - set(table)
# Native new-child may atomically replace the Leader's .git/config inode.
# It is never an authority. The Worker's own pins must ALL be live.
assert not missing or (len(sys.argv) == 3 and missing == {sys.argv[2]})
actual = {}
for p, mode in paths.items():
    assert os.path.realpath(p) == p and os.path.isdir(p)
    assert os.access(p, os.R_OK | os.X_OK | (os.W_OK if mode == "rw" else 0))
    base = max((k for k in table if under(p, k)), key=len)
    dev, root = table[base]
    actual[p] = [dev, root.rstrip("/") + p[len(base):], os.stat(p).st_ino]
print(json.dumps(actual))
"""


def cid_for(host, term):
    cid = docker(host, "ps", "-q", "--no-trunc", "--filter", "label=ccbox=1",
                 "--filter", "label=ccbox.orca.terminal=" + term)
    require(not cid or re.fullmatch("[a-f0-9]{64}", cid), "终端上的容器不唯一")
    return cid


def inspect(host, cid, launch, paths, request=None, *, leader_source=False):
    name = launch["agent"]
    label = "" if name == "claude" else name
    fields = [cid, "true", "true", "true", "1", launch["terminal"], launch["mode"],
              launch["project"], label]
    fmt = INSPECT + "\n{{json .Mounts}}"
    if request:
        fields.append(request)
        fmt = INSPECT + '|{{index .Config.Labels "ccbox.grant"}}' + "\n{{json .Mounts}}"
    out = docker(host, "container", "inspect", "-f", fmt, cid)
    identity, sep, body = out.partition("\n")
    require(sep and identity == "|".join(fields), "容器、启动标签或终端不符")
    expected = {p: (src, "ro") for p, src in launch["shims"].items()}
    for item in launch["mounts"]:
        source, dest, ro = BIND.fullmatch(item).groups()
        require(dest not in expected, "挂载目标冲突")
        expected[dest] = (source, "ro" if ro else "rw")
    found = {}
    for m in decode(body.encode()):
        dest = m["Destination"]
        if m["Type"] == "volume" and dest in ("/home/dev/.claude", "/home/dev/.codex",
                                               "/home/dev/.gemini", "/home/dev/.cursor"):
            continue
        require(m["Type"] == "bind" and dest not in found and type(m["RW"]) is bool
                and m["Propagation"] == "rprivate", "存在未知或重复挂载")
        found[dest] = (m["Source"], "rw" if m["RW"] else "ro")
    # Docker Desktop may expose the VM's /host_mnt prefix on *all* sources.
    translated = {p: ("/host_mnt" + src, mode) for p, (src, mode) in expected.items()}
    require(found == expected or (sys.platform == "darwin" and found == translated),
            "容器实际挂载与宿主启动记录不符")
    known = {p: row[1] for p, row in expected.items()}
    query = json.dumps([paths, known], ensure_ascii=False)
    # A replaced config pin in an older Leader is not used to source any
    # mount. This exception cannot apply to a Worker or a business layer.
    config = host.common / "config"
    skip = []
    if not leader_source:
        src, mode = expected.get(str(config), (None, None))
        require(src and src != str(config) and mode == "ro"
                and stat.S_ISREG(config.lstat().st_mode), "员工缺少独立的 Git 配置保护")
    if leader_source and launch.get("gitConfigIdentity") and str(config) in expected:
        require(not request and launch["terminal"] == host.handle, "委派来源并非原主管")
        info = config.lstat()
        require(stat.S_ISREG(info.st_mode), "Git 配置文件已变更为链接或特殊文件")
        if [info.st_dev, info.st_ino] != launch["gitConfigIdentity"]:
            src, mode = expected[str(config)]
            require(mode == "ro" and src != str(config), "无法核实原配置保护")
            skip = [str(config)]
            if not getattr(host, "warned_pin", False):
                print("ccbox: 宿主已替换 Git 配置，原 Leader 的配置保护可能失效。"
                      "请在新会话复核，Git 内部目录不参与委派。", file=sys.stderr)
                host.warned_pin = True
    try:
        out = docker(host, "exec", "-u", "dev", cid, "/usr/bin/python3", "-ISB", "-X", "utf8",
                     "-c", PROBE, query, *skip)
    except Refused as exc:
        raise Refused(("Leader" if leader_source else "员工") + " 容器权限或挂载点核验失败") from exc
    actual = decode(out.encode())
    require(actual.keys() == paths.keys(), "无法确认目录的有效权限")
    return actual


def appointment(host):
    host.guard()
    info = (host.priv / "lead").lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid())
    return info.st_dev, info.st_ino, info.st_ctime_ns


def launch_plan(source, requests, selection):
    if requests:
        return plan(source, requests)
    # Selection-only: same protected launcher handshake, no additional paths.
    require(selection and requests == [])
    return dict(requests=[], paths={}, identities={}, git={}, guards=[])


class Grant:
    def __init__(self, host, requests, selection=None):
        self.selection = selection
        self.host = host
        self.appointed = appointment(host)
        self.id = str(uuid.uuid4())
        self.cid = read(host.priv / "cid", 128).decode().strip()
        require(re.fullmatch("[a-f0-9]{64}", self.cid))
        require((host.priv / "mounts.json").is_file(), "缺少宿主启动挂载记录，不能委派")
        self.launch = decode(read(host.priv / "mounts.json"))
        self.source = self.launch.pop("snapshot")
        require(self.source["project"] == self.launch["project"] == host.project
                and self.launch["terminal"] == host.handle and self.launch["mode"] in ("run", "shell")
                and self.launch["common"] == str(host.common), "Leader 挂载来源不符")
        self.launch["mounts"] = self.source["mounts"]
        self.plan = launch_plan(self.source, requests, selection)
        self.checks = {p: "ro" for p in self.plan["guards"]}
        self.checks.update(self.plan["paths"])
        self.physical = self.leader()
        self.approved = None
        self.submitted = False
        self.claimed = False
        self.failure = None

    def guard(self):
        require(appointment(self.host) == self.appointed, "Leader 任命已撤销或已变更")

    def leader(self):
        self.guard()
        host = self.host
        require(read(host.priv / "cid", 128).decode().strip() == self.cid == cid_for(host, host.handle),
                "Leader 启动容器已变更")
        return inspect(host, self.cid, self.launch, self.checks, leader_source=True)

    def serve(self, conn, opts, expected):
        host = self.host
        conn.settimeout(3)
        offer = receive(conn)
        require(offer["common"] == str(host.common) and offer["mode"] == "run")
        term = token(offer["terminal"])
        # Only a positively identified unrelated launch can proceed normally.
        # In particular, falling back on a failed -r would silently give a
        # current Worker writable access to the requested read-only subtree.
        for attempt in range(5):
            self.guard()
            try:
                dispatch, _, info = pending(host, self.id)
                resource = info["terminalResource"]
                owner = token(resource["terminalHandle"])
                require(resource["ownerDispatchId"] == dispatch == info["dispatch"]["id"]
                        and owner == info["worker"]["agentTerminalHandle"])
                break
            except (Refused, KeyError, TypeError):
                if attempt == 4:
                    raise Refused("未能确认领取终端")
                time.sleep(.12)
        if owner != term:
            send(conn, None)
            return
        self.claimed = True
        claimed = claim_path(host.store, term)
        require(not os.path.lexists(claimed), "该终端已领取过委派")
        save(claimed, dict(request=self.id, terminal=term, dispatch=dispatch))
        args = host, self.id, opts, term, offer["project"], offer["agent"], expected
        # The terminal can reach ccbox just before Orca commits its custody record.
        for attempt in range(5):
            self.guard()
            try:
                binding = bind(*args)
                break
            except Refused:
                if attempt == 4:
                    raise
                time.sleep(.12)
        require(not cid_for(host, term), "员工终端已有容器")

        def version():
            row = host.rows[binding["tree"]]
            info = os.stat(offer["project"])
            return row["instanceId"], row["branch"], row["head"], info.st_dev, info.st_ino
        before = version()
        # Orca can restart its launcher automatically on the same terminal.
        # A second invocation must never fall through to an ordinary launch.
        selection = self.selection
        evidence = dict(request=self.id, **binding)
        if selection:
            from worktree_dispatch import checkout_identity
            evidence["checkout"] = checkout_identity(host,binding["tree"])
        save(claimed, evidence)
        if selection:
            import model_choices as choices
            launch = info["worker"]["startOptions"]["launch"]
            require(launch["requested"] == {k:opts.get("--"+k) for k in ("agent","model","effort")}
                    and launch["effective"]["agent"] == opts["--agent"], choices.CONFLICT)
            choices.match_launch(offer["recovery"], selection, launch["effective"],
                                 session=bool(selection["control"]))
        mounts = merge(self.plan, offer["project"], offer["mounts"], offer["readonly"])
        offer["mounts"] = mounts
        self.guard()
        reply = dict(plan=self.plan, request=self.id, mounts=mounts)
        if selection:
            reply["selection"] = selection
        send(conn, reply)
        deadline = min(host.deadline, time.monotonic() + 16)
        while time.monotonic() < deadline:
            self.guard()
            cid = cid_for(host, term)
            if cid:
                break
            time.sleep(.15)
        else:
            raise Refused("未找到待核验的员工容器")
        require(bind(*args) == binding and version() == before, "启动中派发已变化")
        require(launch_plan(self.source, self.plan["requests"], selection) == self.plan, "委派目录发生变化")
        if selection:
            choices.preflight(host, dict(cid=cid), opts["--agent"], offer["recovery"], selection["control"])
            require(bind(*args) == binding and version() == before, "放行前派发已变化")
        actual = inspect(host, cid, offer, self.checks, self.id)
        require(actual == self.physical == self.leader(), "容器实际目录与 Leader 身份不符")
        record = dict(binding, request=self.id, cid=cid, leader=host.handle, runtime=host.runtime,
                      session=host.instance, leaderCid=self.cid, requests=self.plan["requests"],
                      paths=self.plan["paths"], approvedAt=time.time())
        if selection:
            record["selection"] = selection
        # Evidence, never a reusable ticket. Only this live host call opens the gate.
        save(host.store / ("grant-" + self.id + ".json"), record)
        self.guard()
        docker(host, "exec", "-u", "dev", cid, "/usr/bin/python3", "-ISB", "-c",
               'import sys; open("/tmp/ccbox-grant-"+sys.argv[1],"x").close()', self.id)
        self.approved = record

    def run(self, argv, opts, expected, timeout):
        host = self.host
        path = host.store / SOCKET
        if os.path.lexists(path):
            # Only the exclusive repository lock holder may retire a stale endpoint.
            require(stat.S_ISSOCK(path.lstat().st_mode))
            path.unlink()
        os.chdir(host.store)
        with socket.socket(socket.AF_UNIX) as server, ThreadPoolExecutor(1) as executor:
            server.bind(SOCKET)
            try:
                server.settimeout(.15)
                server.listen(4)
                self.guard()
                marker = host.priv / "issued"
                marker.touch()
                if self.selection:
                    import model_start
                    try:
                        model_start.reserve(host,self.id,opts,expected)
                    except Exception:
                        marker.unlink(missing_ok=True)
                        raise
                self.submitted = True
                future = executor.submit(subprocess.run, [*argv, "--retry-request", self.id],
                                         cwd=host.project, env=host.env, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
                while not future.done() and not self.claimed:
                    try:
                        conn, _ = server.accept()
                    except socket.timeout:
                        continue
                    with conn:
                        try:
                            self.serve(conn, opts, expected)
                        except (Refused, OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
                            self.failure = str(exc) if isinstance(exc, Refused) else "未能核实本次委派"
                            if self.claimed:
                                print("ccbox: 委派未放行，" + self.failure, file=sys.stderr, flush=True)
                            try:
                                send(conn, dict(error=True))
                            except OSError:
                                pass
            finally:
                path.unlink(missing_ok=True)
            return future.result()

    def receipt(self, result):
        require(self.approved, self.failure or "未收到本机新版 ccbox 的委派确认")
        for k in ("dispatch", "task", "run"):
            require(result[k + "Id"] == self.approved[k], "委派回执不匹配")
        receipt = result["mutation"]
        require(receipt["requestId"] == self.id and receipt["replayed"] is False,
                "委派请求编号不一致或回执已重放")
        self.guard()
        print("ccbox: 已核验委派、员工容器和只读覆盖层，编号 " + self.id, file=sys.stderr)


def failed_start(host, dispatch, record):
    """Retire a failed *unapproved* launch only after proving its endpoint is dead.

    This does not claim that Orca released the resource or transfer control.
    """
    from worktree_dispatch import confirm_exit, idle, own_run, placement, target
    from worktree_host import selector
    tree = record["tree"]
    require(record["leader"] == host.handle and record["session"] == host.instance
            and record["runtime"] == host.runtime and target(host, tree["id"]) == tree)
    req = host.call("orchestration", "request-show", "--request", record["grant"], "--full")
    require(req["requestId"] == record["grant"] and req["state"] == "completed"
            and req["method"] == "orchestration.workerStart", "委派尚未确认结束")
    receipt = req["receipt"]
    info = host.call("orchestration", "worker-show", "--dispatch", token(dispatch), "--full")
    d, w, r = info["dispatch"], info["worker"], info["terminalResource"]
    term = placement(receipt["effects"], tree)
    opts = w["startOptions"]
    require(receipt["dispatchId"] == d["id"] == w["dispatchId"] ==
            r["originDispatchId"] == r["ownerDispatchId"] == dispatch
            and d["status"] == w["state"] == "failed" and w["stage"] == "agent_readiness"
            and receipt["runId"] == d["runId"] and record["run"] in (None, d["runId"])
            and receipt["taskId"] == d["taskId"] and record["task"] in (None, d["taskId"])
            and d["retryOfDispatchId"] == record["retry"] and not info.get("handedOnTo")
            and opts["agent"] == record["agent"] and opts["worktree"] == selector(tree)
            and opts["terminal"] is None and opts["setup"] == "not_applicable"
            and opts["resolvedWorktreeId"] == w["worktreeId"] == r["worktreeId"] == tree["id"]
            and w["runtimeEpoch"] == r["endpointId"] == host.runtime
            and term == w["agentTerminalHandle"] == r["terminalHandle"] == placement(w["effects"], tree)
            and term not in record["prior"] and term != host.handle, "未证实新员工在启动阶段失败")
    own_run(host, d["runId"])
    confirm_exit(host, r)
    require(not cid_for(host, term) and term not in idle(host, tree), "原员工仍占用目标")
    host.check_terminal()
    return dict(terminal=term, run=d["runId"], task=d["taskId"], checkedAt=time.time())


def delegate(host, value, timeout, count, *args):
    count = int(count)
    require(count > 0 and count % 2 == 0 and count < len(args))
    requests = [list(args[n:n+2]) for n in range(0, count, 2)]
    args = args[count:]
    selection = None
    if requests[-1][0] == "selection":
        import model_choices as choices
        control = requests.pop()[1]
        require(control in ("session", "launch"))
        parsed = options(host, args, native=not value)
        if control == "session":
            parsed["--model-control"] = control
        selection = choices.selected(parsed, native=True)
        selection["control"] = parsed.get("--model-control")
    if value:
        if selection:
            return start(host, value, timeout, *args, grants=requests, selection=selection)
        return start(host, value, timeout, *args, grants=requests)
    opts = options(host, args, native=True)
    mode = opts["--worktree"]
    require(mode in ("current", "new-child") and
            ((mode == "new-child" and opts["--setup"] == "skip") or
             (mode == "current" and "--setup" not in opts and "--name" not in opts)))
    run = check_tasks(host, opts)
    if run:
        opts["--run"] = run
    image_preflight(opts["--agent"], host.project if mode == "current" else None, native=True)
    grant = Grant(host, requests, selection) if selection else Grant(host, requests)
    if mode == "current":
        check_project(grant.plan, host.project)
    argv = [host.bin, "orchestration", "worker-start", "--environment", "local", "--json", "--full"]
    for key, val in opts.items():
        argv.append(key)
        if val is not None:
            argv.append(val)
    host.check_terminal()
    try:
        remaining = min(int(timeout), host.deadline - time.monotonic() - 5)
        require(remaining > 0)
        proc = grant.run(argv, opts, None, remaining)
        sys.stdout.buffer.write(proc.stdout)
        sys.stderr.buffer.write(proc.stderr)
        raw = decode(proc.stdout)
        require(raw["_meta"]["runtimeId"] == host.runtime and raw["ok"] and not proc.returncode)
        grant.receipt(raw["result"])
        require(raw["result"]["state"] == "ready", "员工尚未就绪")
        if mode == "new-child":
            print("ccbox: 请在验收后用 worker-release 释放新子树员工。", file=sys.stderr)
        return 0
    except (Refused, OSError, ValueError, KeyError, TypeError, AttributeError,
            RuntimeError, subprocess.SubprocessError) as exc:
        if selection and getattr(grant,"submitted",None) is False:
            print("ccbox: 派发前核验失败，未调用 Orca", str(exc) if isinstance(exc,Refused) else "",file=sys.stderr)
            return 126
        print("ccbox:", str(exc) if isinstance(exc, Refused) else "未确认委派回执",
              "派发可能已生效，禁止重派。先查 worker-show 和 request-show --request " + grant.id,
              file=sys.stderr)
        return 75
