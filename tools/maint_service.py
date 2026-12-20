"""Exclusive local fixture listener. No PID, path or port based stop API."""
from contextlib import contextmanager
import os
import secrets
import select
import signal
import socket
import subprocess
import sys


# This child's lifetime belongs to one pipe. Losing the controller also closes
# its write end. Neither a failed receipt nor a reused port can retarget EOF.
_CHILD = """
import os, select, socket, sys
with socket.socket(fileno=int(sys.argv[1])) as server:
    server.listen(4)
    server.setblocking(False)
    os.write(1, b'1')
    while 0 not in select.select([0, server], [], [])[0]:
        try:
            server.accept()[0].close()
        except BlockingIOError:
            pass
"""


def observe(port, pid, *, env=None):
    """Passive LISTEN check after wait(). Never connect, bind or signal."""
    if type(port) is not int or not 0 < port < 65536 or type(pid) is not int or pid <= 1:
        return "unknown"
    try:
        out = subprocess.run(["/usr/sbin/lsof", "-nP", "-a", "-iTCP:" + str(port),
                              "-sTCP:LISTEN", "-Fpn"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1, env=env)
        if out.stderr:
            return "unknown"
        if out.returncode == 1 and not out.stdout:
            return "closed"
        if out.returncode or not out.stdout.endswith(b"\n"):
            return "unknown"
        lines = out.stdout.decode().splitlines()
        # No inference from partial output, a reused PID or multiple owners.
        # macOS lsof also emits the file descriptor with -Fpn.
        if len(lines) == 3 and lines[1].startswith("f") and lines[1][1:].isdecimal():
            del lines[1]
        if (len(lines) == 2 and lines[0].startswith("p") and lines[0][1:].isdecimal()
                and int(lines[0][1:]) not in (0, 1, pid)
                and lines[1] in (f"n127.0.0.1:{port}", f"n*:{port}")):
            return "replaced"
        return "unknown"
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "unknown"


def _after(port, pid):
    """Initial shutdown only, after wait() proves the original instance has exited."""
    state = observe(port, pid)
    if state != "closed":
        return state
    try:
        # No visible LISTEN result. Also check the original loopback endpoint;
        # a conflict with no verified owner remains unresolved.
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", port))
        return "closed"
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "unknown"


@contextmanager
def listener(root, record=None):
    """Only inside a live maintenance test. Register before binding."""
    from maint_paths import test_root
    if root != test_root():
        raise ValueError("wrong listener owner")
    if record is None:
        from maint_batch import note_service
        def record(event):
            note_service(root, event)

    key = secrets.token_hex(16)
    child = port = None
    pending = []
    interruptible = False
    previous = {}

    def stop(signum, _):
        pending.append(signum)
        if interruptible and len(pending) == 1:
            raise SystemExit(128 + signum)

    def event(state, exited=None):
        return dict(id=key, state=state, port=port, pid=child.pid if child else None, exited=exited)

    try:
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            previous[sig] = signal.signal(sig, stop)
        record(event("intent"))
        try:
            with socket.socket() as server:
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                server.bind(("127.0.0.1", 0))
                port = server.getsockname()[1]
                child = subprocess.Popen(
                    [sys.executable, "-IB", "-c", _CHILD, str(server.fileno())],
                    pass_fds=(server.fileno(),), cwd=root, start_new_session=True,
                    env={k: os.environ[k] for k in ("HOME","TMPDIR","PATH")},
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                if not select.select([child.stdout], [], [], 3)[0] or child.stdout.read(1) != b"1":
                    raise RuntimeError("listener startup not confirmed")
            record(event("listening"))
            interruptible = True
            if not pending:
                yield event("listening")
        finally:
            interruptible = False
            if child is None:
                record(event("failed"))
            else:
                child.stdin.close()
                child.stdout.close()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    record(event("unknown", False))
                else:
                    record(event(_after(port, child.pid), True))
    finally:
        for sig, prior in previous.items():
            signal.signal(sig, prior)
        if pending:
            raise SystemExit(128 + pending[0])
