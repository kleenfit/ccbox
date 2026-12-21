"""Fixed dev-only prefix for the explicit per-container Codex session. Sent by the host after its gate."""
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time


def stock_option(value, seen, *, origin=None, inside=False):
    """Only literal options supplied by Orca. The host also matches its launch environment."""
    name, sep, literal = value.partition("=")
    if not sep or name in seen:
        return False
    if value not in ("check_for_update_on_startup=false", "disable_paste_burst=true",
                     "shell_environment_policy.set.SSH_CONNECTION=''"):
        key = name.removeprefix("shell_environment_policy.set.")
        if key == name or key not in ("ORCA_USER_DATA_PATH","ORCA_WORKSPACE_ID","ORCA_WORKTREE_ID",
                                      "ORCA_PANE_KEY","ORCA_TERMINAL_HANDLE"):
            return False
        if not re.fullmatch(r"'[^'\x00-\x1f\x7f]{1,4096}'",literal):
            return False
        if not inside and (not origin or origin.get(key) != literal[1:-1]):
            return False
    seen.add(name)
    return True


def launch():
    if (os.getuid() != 1000 or not os.isatty(0) or not os.isatty(1)
            or sys.argv[1] != "codex" or os.environ.get("CCBOX_AGENT") != "codex"):
        raise ValueError()
    exe = "/usr/local/bin/codex"
    args = sys.argv[2:]
    base = Path(exe).resolve(strict=True)
    if not base.is_relative_to("/usr/local") or base.stat().st_uid != 0 or base.stat().st_mode & 0o022:
        raise ValueError()
    # Apply the image's own optional guide supplement even though dev-init saw
    # the wrapper as argv[0]. Config overrides stay local to this TUI/server.
    guide = subprocess.run(["/usr/bin/python3","-IB","/opt/ccbox/guide.py","codex","codex",*args],
                           check=False, timeout=3, stdout=subprocess.PIPE, text=True)
    extra = guide.stdout.strip()
    if not guide.returncode and extra.startswith("developer_instructions="):
        args = ["-c", extra, *args]
    server_args = []
    stock = set()
    it = iter(args)
    for arg in it:
        if not arg.startswith("-") or arg == "--":
            if arg != "--" and next(it, None) is not None:
                raise ValueError()
            break
        flag, sep, value = arg.partition("=")
        if flag in ("-m", "--model", "-c", "--config"):
            if not sep:
                value = next(it)
            if flag in ("-m", "--model"):
                if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:/@+\[\]-]{0,119}", value):
                    raise ValueError()
                value = 'model="' + value + '"'
            elif not (value == extra and value.startswith("developer_instructions=") or
                      stock_option(value,stock,inside=True) or
                      re.fullmatch(r"""(model|model_reasoning_effort|service_tier)=["']?[A-Za-z0-9_.:/@+\[\]-]+["']?""", value)):
                raise ValueError()
            server_args.extend(["-c", value])
        elif arg not in ("--dangerously-bypass-approvals-and-sandbox", "--yolo", "--no-alt-screen"):
            raise ValueError()
    home = Path(tempfile.mkdtemp(prefix="ccbox-codex-", dir="/tmp"))
    address = home / "control.sock"
    url = "unix://" + str(address)
    # No shared daemon, TCP endpoint, tty reader or external lifecycle. Docker
    # --init reaps the server when the original foreground process exits.
    child = subprocess.Popen([exe, "app-server", "--listen", url, *server_args],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    end = time.monotonic() + 6
    while child.poll() is None and time.monotonic() < end:
        if address.exists():
            info = address.stat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError()
            os.execv(exe, [exe, "--remote", url, *args])
        time.sleep(.04)
    raise ValueError()


if __name__ == "__main__":
    try:
        launch()
    except Exception:
        sys.exit("ccbox: 专属 Codex 会话未能启动。请核实客户端版本、原生派发和参数，禁止盲目重试")
