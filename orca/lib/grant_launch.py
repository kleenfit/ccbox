"""Host ccbox launcher. Record actual flags and consult the active local bridge once."""
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import sys
import uuid

sys.path.append(str(Path(__file__).resolve().parent))
from worktree_host import Refused, decode, directory, read, require, save
from grant_paths import merge, snapshot


# This socket lives only while the Leader holds the repository lock. Use a
# relative name inside the private store to fit macOS's sockaddr_un limit.
SOCKET = "worker-mounts.sock"


def send(conn, message):
    conn.sendall(json.dumps(message, ensure_ascii=False).encode() + b"\n")


def receive(conn):
    with conn.makefile("rb") as stream:
        line = stream.readline(1048576)
    require(line.endswith(b"\n"), "宿主委派消息不完整")
    return decode(line)


def offer(common, launch):
    key = hashlib.sha256(common.encode()).hexdigest()
    store = Path.home() / ".config" / "ccbox" / "worktrees" / key
    require(not os.path.lexists(claim_path(store, launch["terminal"])),
            "这个终端已领取过委派，不能在原终端再次启动")
    if not os.path.lexists(store / SOCKET):
        return None
    for parent in (store, *list(store.parents)[:3]):
        info = directory(parent).stat()
        require(info.st_uid == os.getuid() and not info.st_mode & (0o077 if parent == store else 0o022))
    os.chdir(store)
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(18)
        try:
            info = os.lstat(SOCKET)
            require(stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid())
            conn.connect(SOCKET)
        except (FileNotFoundError, ConnectionRefusedError):
            return None  # no live grant, no new permissions
        send(conn, launch)
        return receive(conn)


def claim_path(store, term):
    return store / ("claimed-" + hashlib.sha256(term.encode()).hexdigest() + ".json")


def main(priv, project, common, term, agent, mode, shim, binary, count, *args):
    os.umask(0o077)
    explicit, args = args[:int(count)], args[int(count):]
    require(len(args) % 2 == 0 and all(s == "--mount" for s in args[::2]))
    mounts = args[1::2]
    launch = dict(project=project, terminal=term, agent=agent, mode=mode, common=common,
                  shims={dest: shim for dest in ("/usr/local/bin/orca", binary)})
    if os.environ.get("CCBOX_CAPTURE_LAUNCH") == "1":
        from org_recovery import metadata
        volume, separate, isolation, n, *values = sys.stdin.buffer.read().decode().split("\0")[:-1]
        origin = os.environ if os.environ.get("ORCA_TERMINAL_HANDLE") == term else None
        launch["recovery"] = metadata(agent, volume, bool(separate), isolation, explicit,
                                      values[:int(n)], values[int(n):], origin=origin)
        if mode == "run" and launch["recovery"].get("resumeKind") == "selector":
            print("ccbox: Claude chooses the ID later. Check the original terminal first. "
                  "Two writers can diverge on shared history.\n"
                  "Claude 尚未选定会话 ID，无法提前排重。请先核对原终端，同时写入可能造成历史分歧。",
                  file=sys.stderr)
    ticket = os.environ.get("CCBOX_TEAM_BOOT")
    result = selection = None
    if ticket:
        from org_spawn import ticket_mounts
        key, mounts = ticket_mounts(Path(ticket), launch, mounts, explicit, priv)
        if "recovery" in launch:
            ticket_data = decode(read(Path(ticket)))
            launch["recovery"]["delegated"] = ticket_data.get("requested", [])
            selection = ticket_data.get("selection")
    elif mode == "run":
        result = offer(common, dict(launch, mounts=mounts, readonly=explicit))
    if result is not None:
        require(isinstance(result, dict) and result, "委派回执无效")
        require("error" not in result, "本次派发无法确认目录授权")
        if "recovery" in launch:
            launch["recovery"]["delegated"] = [[m,p] for p,m in result["plan"]["paths"].items()]
        selection = result.get("selection")
        key = result["request"]
        require(str(uuid.UUID(key)) == key)
        mounts = merge(result["plan"], project, mounts, explicit)
        require(mounts == result["mounts"], "启动挂载已变化")
    channel = None
    if selection:
        import model_choices as choices
        channel = selection.get("control")
        require(channel is None or (channel == "session" and agent == "codex"))
        choices.match_launch(launch["recovery"], selection, session=bool(channel))
        launch["recovery"]["selection"] = selection
    try:
        config = Path(common) / "config"
        if config.is_file() and not config.is_symlink():
            info = config.stat()
            launch["gitConfigIdentity"] = [info.st_dev, info.st_ino]
        launch["snapshot"] = snapshot(project, mounts)
        save(Path(priv) / "mounts.json", launch)
    except (OSError, Refused):
        if result or ticket or os.environ.get("CCBOX_REQUIRE_JOIN") == "1":
            raise
        # A non-delegated session remains usable on legacy layouts. Without
        # this host record it can never grant directories, even if appointed.
        print("ccbox: 未记录可核验的启动挂载，本会话禁用目录委派", file=sys.stderr)
    # Ticketed starts already wait for org_spawn to commit the registration.
    # An ordinary native grant alone proves mounts, not team admission.
    if not ticket and os.environ.get("CCBOX_REQUIRE_JOIN") == "1":
        print("join:" + uuid.uuid4().hex)
    if result or ticket:
        print(key + ("/session" if channel else ""), *mounts, sep="\n")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError, KeyError, TypeError, Refused) as exc:
        sys.exit(str(exc) if isinstance(exc, Refused) else "无法核实启动挂载")
