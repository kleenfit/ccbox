"""Read-only session evidence for an already authenticated ccbox container.

The host invokes PROBE as dev with /usr/bin/python3 -ISB -c. Never import
client modules or run client commands. A transcript cannot grant authority.
"""

EVIDENCE = r"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from contextlib import contextmanager

HOME, PROC, LOCAL = Path("/home/dev"), Path("/proc"), Path("/usr/local")
DEV, ROOT = 1000, 0
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
ROLL = r"rollout-[0-9T:-]+-(" + UUID + r")\.jsonl"
MAX_LINE = 1024 * 1024

def check(ok):
    if not ok:
        raise ValueError()

def unique(pairs):
    data = dict(pairs)
    check(len(data) == len(pairs))
    return data

def version(value):
    return value if isinstance(value, str) and re.fullmatch(
        r"\d{1,6}\.\d{1,6}\.\d{1,6}(?:[-+][0-9A-Za-z.-]{1,32})?", value, re.ASCII) else None

@contextmanager
def directory(path):
    # Only constant roots and exact, validated path components are used below.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)

@contextmanager
def regular(path, history=False, link=None):
    with directory(path.parent) as d:
        before = os.stat(path.name, dir_fd=d, follow_symlinks=False)
        check(stat.S_ISREG(before.st_mode) and before.st_uid == DEV and before.st_nlink == 1)
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=d)
        with os.fdopen(fd, "rb") as stream:
            check(os.path.samestat(before, os.fstat(fd)))
            if history:
                # Detect other writers even in another PID namespace sharing
                # the same configuration volume. Never create or truncate a lock.
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                fcntl.lockf(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            if link:
                check(os.path.samestat(before, link.stat()))
            yield stream
            check(os.path.samestat(before, path.lstat()) and path.resolve(strict=True) == path)
            if link:
                check(os.readlink(link) == str(path) and os.path.samestat(before, link.stat()))

def read_record(stream):
    line = stream.readline(MAX_LINE + 1)
    check(0 < len(line) <= MAX_LINE)
    obj = json.loads(line, object_pairs_hook=unique)
    check(isinstance(obj, dict))
    return obj

def stat_fields(pid):
    # /proc/PID/stat comm may itself contain a space or ')'. Index from state.
    fields = (pid / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    detail = tuple(int(fields[i]) for i in (1, 2, 3, 4, 5, 19))
    # A tool awaiting wait(2) no longer owns a TTY or writer. Treat it
    # like a vanished PID only in enumeration. Required PIDs still fail.
    if fields[0] in (b"Z", b"X"):
        raise ProcessLookupError()
    return detail

def executable(pid):
    exe = Path(os.readlink(pid / "exe"))
    info = exe.stat()
    check(exe.is_relative_to(LOCAL) and exe.resolve(strict=True) == exe
          and info.st_uid == ROOT and not info.st_mode & 0o022 and stat.S_ISREG(info.st_mode)
          and os.path.samestat(info, (pid / "exe").stat()))
    if exe == LOCAL / "lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe":
        return "claude"
    return exe.name

def processes():
    # Docker --init owns the original controlling terminal. docker exec
    # processes have a different session and must never supply a session ID.
    _, _, session, tty, group, _ = stat_fields(PROC / "1")
    check(tty > 0 and group > 0)
    foreground = []
    for pid in PROC.iterdir():
        if not pid.name.isdigit() or pid.name == "1":
            continue
        try:
            fields = stat_fields(pid)
        except (FileNotFoundError, ProcessLookupError):
            continue
        parent, pgid, sid, device, tpgid, _ = fields
        if (pgid, sid, device, tpgid) != (group, session, tty, group):
            continue
        if parent != 1:
            # npm may leave a single trusted Node launcher in front.
            wrapper = PROC / str(parent)
            if stat_fields(wrapper)[:5] != (1, group, session, tty, group):
                continue
            if executable(wrapper) != "node":
                continue
        name = executable(pid)
        if name == agent:
            foreground.append((pid, fields))
    check(len(foreground) == 1)
    return foreground[0]

def history_path(sid):
    # Bound the directory walk. Do not follow links through glob/rglob, and
    # never consult the newest file or fall back to another ID.
    budget = 50000
    found = []
    def visit(path, depth):
        nonlocal budget
        with directory(path) as fd, os.scandir(fd) as entries:
            for entry in entries:
                budget -= 1
                check(budget >= 0)
                if depth < 3:
                    if re.fullmatch(r"[0-9]{4}" if not depth else r"[0-9]{2}", entry.name):
                        visit(path / entry.name, depth + 1)
                elif entry.name.endswith("-" + sid + ".jsonl"):
                    check(re.fullmatch(ROLL, entry.name))
                    found.append(path / entry.name)
    visit(root / "sessions", 0)
    check(len(found) == 1)
    return found[0]

def writer(pid, allow_absent=False):
    locks, logs = [], []
    for fd in (pid / "fd").iterdir():
        try:
            path = Path(os.readlink(fd))
        except FileNotFoundError:
            continue
        if path.parent == root / "thread-writer-locks":
            check(re.fullmatch(UUID + r"\.lock", path.name))
            locks.append((fd, path.stem))
        elif path.is_relative_to(root / "sessions") and path.name.startswith("rollout-"):
            match = re.fullmatch(ROLL, path.name)
            check(match and re.fullmatch(r"[0-9]{4}/[0-9]{2}/[0-9]{2}",
                                         str(path.parent.relative_to(root / "sessions"))))
            logs.append((fd, path, match.group(1)))
    if allow_absent and not locks and not logs:
        return None
    check(len(locks) == len(logs) == 1)
    lock, sid = locks[0]
    log, path, other = logs[0]
    check(sid == other)
    details = (pid / "fdinfo" / lock.name).read_text()
    check(re.search(r"^lock:\s*\d+: FLOCK\s+ADVISORY\s+WRITE\s+" + pid.name + r"\s", details, re.M))
    return sid, path, lock, log

def requested_isolation(pid):
    # Match dev-init.sh: a global option can follow resume/fork and the ID.
    # A separate option value or literal text after -- is never a switch.
    with (pid / "cmdline").open("rb") as stream:
        data = stream.read(MAX_LINE + 1)
    check(len(data) <= MAX_LINE and data.endswith(b"\0"))
    args = iter(data.split(b"\0")[1:-1])
    for arg in args:
        if arg == b"--":
            break
        if arg == b"--no-daemon":
            return True
        if arg in (b"-c", b"--config", b"-m", b"--model", b"-i", b"--image",
                   b"-p", b"--profile", b"-s", b"--sandbox", b"-a", b"--ask-for-approval",
                   b"-C", b"--cd", b"--add-dir", b"--enable", b"--disable",
                   b"--local-provider", b"--env", b"--remote", b"--remote-auth-token-env"):
            next(args)
    return False

def binary_digest(pid):
    # Hash the actual executable behind /proc, never run the cached file.
    digest = hashlib.sha256()
    with (pid / "exe").open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.digest()

def daemon(tui):
    # A shared writer without a direct, provable parent cannot establish
    # which TUI owns a thread. Decline other daemons, even for a known ID.
    candidates = []
    for pid in PROC.iterdir():
        if not pid.name.isdigit():
            continue
        try:
            fields = stat_fields(pid)
        except (FileNotFoundError, ProcessLookupError):
            continue
        n = int(pid.name)
        if fields[:5] != (int(tui.name), n, n, 0, -1):
            continue
        path = Path(os.readlink(pid / "exe"))
        if path.name == "codex":
            check(path.is_relative_to(root / "packages/app-server-daemon/releases")
                  and path.resolve(strict=True) == path)
            with (pid / "cmdline").open("rb") as stream:
                args = stream.read(4096).split(b"\0")[1:]
            if args[:3] == [b"app-server", b"daemon", b"pid-update-loop"]:
                continue  # This companion does not own the writer.
            check(args[:2] == [b"app-server", b"--listen"] and b"--managed-daemon" in args)
            candidates.append((pid, fields))
    check(len(candidates) == 1)
    pid, fields = candidates[0]
    return pid, fields

def owned_server(tui):
    # Only the dedicated child started by the opt-in launcher. No external sockets.
    with (tui / "cmdline").open("rb") as stream:
        argv = stream.read(MAX_LINE + 1).split(b"\0")
    if argv[1:2] != [b"--remote"]:
        return None
    url = argv[2]
    check(re.fullmatch(rb"unix:///tmp/ccbox-codex-[a-z0-9_]{8}/control\.sock", url))
    target = Path(url.decode()[7:])
    folder = target.parent.lstat()
    check(stat.S_ISDIR(folder.st_mode) and folder.st_uid == DEV and not folder.st_mode & 0o077)
    real = target.resolve(strict=True)
    check(re.fullmatch(r"/tmp/codex-daemon-1000/[a-f0-9]{64}", str(real)))
    info = real.lstat()
    check(stat.S_ISSOCK(info.st_mode) and info.st_uid == DEV and not info.st_mode & 0o077)
    peers = []
    for pid in PROC.iterdir():
        if not pid.name.isdigit():
            continue
        try:
            fields = stat_fields(pid)
            n = int(pid.name)
            if fields[:5] != (int(tui.name), n, n, 0, -1):
                continue
            if Path(os.readlink(pid / "exe")).name != "codex":
                continue
            check(executable(pid) == "codex" and os.path.samefile(tui / "exe", pid / "exe"))
            with (pid / "cmdline").open("rb") as stream:
                data = stream.read(MAX_LINE + 1)
            check(len(data) <= MAX_LINE and data.endswith(b"\0"))
            args = data.split(b"\0")[1:-1]
            check(args[:3] == [b"app-server", b"--listen", url] and
                  len(args) % 2 == 1 and all(k == b"-c" for k in args[3::2]))
            peers.append((pid, fields, real, [info.st_dev, info.st_ino, hashlib.sha256(data).hexdigest()]))
        except (FileNotFoundError, ProcessLookupError):
            continue
    check(len(peers) == 1)
    return peers[0]

def scan_turn(stream):
    # Return only a model and digests, never the prompt, response, tool data or account.
    global raw_turn
    raw_turn = None
    result.pop("observed", None)
    result.pop("turn", None)
    old = os.fstat(stream.fileno())
    stream.seek(max(0, old.st_size - 4 * MAX_LINE))
    response = False
    finished = aborted = None
    data = stream.read(4 * MAX_LINE)
    new = os.fstat(stream.fileno())
    if (new.st_size,new.st_mtime_ns) != (old.st_size,old.st_mtime_ns):
        return
    for line in reversed(data.splitlines()):
        if len(line) > MAX_LINE:
            break
        try:
            item = json.loads(line, object_pairs_hook=unique)
            typ, ctx = item["type"], item["payload"]
            if typ == "event_msg" and ctx.get("type") == "task_complete":
                finished = ctx.get("turn_id")
            if typ == "event_msg" and ctx.get("type") == "turn_aborted":
                aborted = ctx.get("turn_id") or "missing"
            if typ == "response_item" and ctx.get("type") == "message" and ctx.get("role") == "assistant":
                response = True
            if typ != "turn_context":
                continue
            pins = [ctx.get(k) for k in ("model","effort","approval_policy","sandbox_policy")]
            if pins[0] and pins[2] and pins[3]:
                result["turn"] = hashlib.sha256(json.dumps(pins,sort_keys=True).encode()).hexdigest()
            if (extended and result.get("turn") and ctx.get("cwd") == project
                    and re.fullmatch(UUID, ctx.get("turn_id") or "")
                    and re.fullmatch(r"[a-zA-Z0-9_][A-Za-z0-9_.:/@+\[\]-]{0,119}", pins[0])
                    and re.fullmatch("[a-z]{1,16}", pins[1] or "")):
                policy = pins[2:] + [ctx.get(k) for k in ("approvals_reviewer","permission_profile",
                                                          "realtime_active","service_tier")]
                raw_turn = ctx["turn_id"]
                result["observed"] = dict(model=pins[0], effort=pins[1],
                    policy=hashlib.sha256(json.dumps(policy,sort_keys=True).encode()).hexdigest(),
                    id=hashlib.sha256(ctx["turn_id"].encode()).hexdigest(),
                    aborted=aborted == raw_turn, answered=bool(response and finished == raw_turn and not aborted))
            break
        except (ValueError,TypeError,KeyError,AttributeError):
            break  # An undecodable tail cannot establish the most recent turn.

def codex(pid):
    isolated = None
    if pid is not None:
        # A native TUI can own the writer even without an explicit flag. Only
        # fall back to a daemon when there is no foreground evidence at all.
        proof = writer(pid, allow_absent=True)
        isolated = proof is not None
        if not isolated:
            check(not requested_isolation(pid))
            tui = pid
            dedicated = owned_server(tui)
            if dedicated:
                pid, daemon_stat, channel, result["channel"] = dedicated
            else:
                pid, daemon_stat = daemon(tui)
            proof = writer(pid)
        sid, path, lock, log = proof
        check(not expected or expected == sid)
    else:
        sid, path, lock, log = expected, history_path(expected), None, None
    with regular(root / "thread-writer-locks" / (sid + ".lock"), pid is None, lock):
        with regular(path, pid is None, log) as stream:
            record = read_record(stream)
            payload = record["payload"]
            check(record["type"] == "session_meta" and payload["id"] == sid and payload["cwd"] == project)
            if pid is not None:
                check(writer(pid) == (sid, path, lock, log))
                result["writer"] = [int(pid.name),stat_fields(pid)[-1]]
                scan_turn(stream)
                if not isolated:
                    check(payload.get("originator") == "codex-tui")
                    if dedicated:
                        check(owned_server(tui) == dedicated)
                        isolated = True
                    else:
                        check(binary_digest(pid) == binary_digest(tui))
                    check(stat_fields(pid) == daemon_stat and writer(tui, allow_absent=True) is None)
            return sid, version(payload.get("cli_version")), isolated

def claude_lease(session, ver):
    check(session.get("kind") == "interactive" and session.get("entrypoint") == "cli"
          and session.get("procStart") == str(before[-1]) and ver and session.get("version") == ver
          and type(session.get("startedAt")) is int)

def confirm_lease(pid, session, ver):
    claude_lease(session, ver)
    with regular(root / "sessions" / (pid.name + ".json")) as stream:
        again = read_record(stream)
    claude_lease(again, ver)
    check(all(again[k] == session[k] for k in ("pid", "startedAt", "sessionId", "cwd")))

def claude_turn(pid, session, stream, ver):
    # The CLI re-writes its per-PID lease. Bind Linux start ticks, launch
    # instant and the transcript inode, not the replaceable lease inode.
    claude_lease(session, ver)
    args = (pid / "cmdline").read_bytes()
    check(0 < len(args) <= MAX_LINE)
    result["process"] = dict(pid=int(pid.name), start=before[-1],
        digest=hashlib.sha256(args).hexdigest(), bypass=b"--dangerously-skip-permissions" in args.split(b"\0"))
    old = os.fstat(stream.fileno())
    result["writer"] = [int(pid.name), before[-1], session["startedAt"], old.st_dev, old.st_ino]
    result["idle"] = False
    # This is evidence for an already authorized actor, never authorization
    # from a writable transcript. Do not copy content or request arguments.
    stream.seek(max(0, old.st_size - 4 * MAX_LINE))
    data = stream.read(4 * MAX_LINE)
    new = os.fstat(stream.fileno())
    check((new.st_size,new.st_mtime_ns) == (old.st_size,old.st_mtime_ns))
    with regular(root / "sessions" / (pid.name + ".json")) as lease:
        check(session == read_record(lease))
    pending = False
    done = False
    last = mode_pin = None
    for line in reversed(data.splitlines()):
        if not line.strip():
            continue
        if len(line) > MAX_LINE:
            return
        item = json.loads(line, object_pairs_hook=unique)
        if item.get("isSidechain"):
            continue
        if "sessionId" in item:
            check(item["sessionId"] == session["sessionId"])
        typ = item.get("type")
        if typ in ("permission-mode","user") and not mode_pin:
            mode_pin = item.get("permissionMode")
        if typ == "user":
            if last:
                break
            pending = True
        if typ == "system" and item.get("subtype") == "turn_duration" and not last:
            done = True
        if typ == "assistant" and not last:
            last = item
    if not last or not mode_pin:
        return
    model, effort = last["message"].get("model"), last.get("effort")
    check(last["cwd"] == project and last["version"] == ver
          and re.fullmatch(UUID, last.get("uuid") or "")
          and model == last.get("requestedModel") and re.fullmatch(r"[a-zA-Z0-9_][A-Za-z0-9_.:/@+\[\]-]{0,119}",model)
          and (effort is None or re.fullmatch("[a-z]{1,16}", effort))
          and last.get("perTurnEffort") in (None,effort))
    result["turn"] = hashlib.sha256(json.dumps([model,effort,mode_pin]).encode()).hexdigest()
    answered = bool(done and not pending and last["message"].get("stop_reason") == "end_turn")
    result["observed"] = dict(model=model, effort=effort, answered=answered,
        policy=hashlib.sha256(str(mode_pin).encode()).hexdigest(),
        id=hashlib.sha256(last["uuid"].encode()).hexdigest())
    result["idle"] = answered and session.get("status") == "idle" and not session.get("waitingFor")

def claude(pid):
    if pid is not None:
        with regular(root / "sessions" / (pid.name + ".json")) as stream:
            session = read_record(stream)
        sid = session["sessionId"]
        check(re.fullmatch(UUID, sid) and session["pid"] == int(pid.name)
              and session["cwd"] == project and (not expected or expected == sid))
        if mode == "lease":
            # Admission needs no prompt, command line, history or RC status.
            ver = version(session.get("version"))
            confirm_lease(pid, session, ver)
            return sid, ver, None
    else:
        sid = expected
        # A possibly active writer in another container is not ours to retire.
        with directory(root / "sessions") as fd, os.scandir(fd) as entries:
            for n, ent in enumerate(entries):
                check(n < 512)
                if re.fullmatch(r"\d+\.json", ent.name):
                    with regular(root / "sessions" / ent.name) as stream:
                        check(read_record(stream)["sessionId"] != sid)
    encoded = re.sub(r"[^A-Za-z0-9]", "-", project)
    with regular(root / "projects" / encoded / (sid + ".jsonl"), pid is None) as stream:
        for _ in range(64):
            check(stream.tell() < 2 * MAX_LINE)
            event = read_record(stream)
            if "sessionId" in event and "cwd" in event:
                check(event["sessionId"] == sid and event["cwd"] == project)
                ver = version(event.get("version"))
                # The first event survives upgrades. Bind the latest answer to
                # the current lease, without attributing an older turn to it.
                if pid is not None and (extended or "version" in session):
                    current = version(session.get("version"))
                    if extended:
                        claude_turn(pid, session, stream, current)
                    elif current != ver:
                        confirm_lease(pid, session, current)
                    if current != ver:
                        result["clientVersion"] = current
                return sid, ver, None
    raise ValueError()

result = dict(sessionId=None, version=None, verified=False, isolated=None)
try:
    agent, project, expected, mode = sys.argv[1:]
    extended = mode=="continuation" and agent in ("codex","claude")
    if extended:
        mode="live"
    check(os.getuid() == DEV and agent in ("claude", "codex")
          and (mode in ("live","history") or (agent == "claude" and mode == "lease")))
    check((mode == "live" and not expected) or re.fullmatch(UUID, expected))
    check(Path(project).is_absolute() and Path(project).is_dir()
          and str(Path(project).resolve(strict=True)) == project)
    root = HOME / ("." + agent)
    pid, before = processes() if mode != "history" else (None, None)
    sid, ver, flag = (claude if agent == "claude" else codex)(pid)
    if pid is not None:
        check(processes() == (pid, before))
        if agent=="codex":
            args=(pid/"cmdline").read_bytes()
            check(0 < len(args) <= MAX_LINE)
            result["process"] = dict(pid=int(pid.name), start=before[-1],
                digest=hashlib.sha256(args).hexdigest(), noDaemon=requested_isolation(pid),
                bypass=any(x in (b"--yolo", b"--dangerously-bypass-approvals-and-sandbox")
                           for x in args.split(b"\0")))
    result.update(sessionId=sid, version=ver, verified=True, isolated=flag)
except Exception:
    result = dict(sessionId=None, version=None, verified=False, isolated=None)
if not result["verified"] or not extended:
    result = {key:result[key] for key in ("sessionId","version","verified","isolated","clientVersion")
              if key in result}
"""

PROBE = EVIDENCE + "\nprint(json.dumps(result))\n"
