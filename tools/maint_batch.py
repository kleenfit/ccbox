"""One offline listener ledger. There is no resource deletion API."""
from contextlib import contextmanager
import fcntl
import json
import os
import re

import maint as m

DONE, UNKNOWN = "done", "unknown"
KEY = re.compile("[0-9a-f]{32}")
SERVICES = ".service-events"


def note_service(root, event):
    from maint_paths import test_token
    token = test_token()
    info = m.checked(root, active=True, token=token)
    _service(event)
    path = root / SERVICES
    flags = os.O_APPEND | os.O_WRONLY | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags, 0o600), "ab") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        m.identity(path, True, True)
        m.require(os.path.samestat(os.fstat(f.fileno()), path.lstat())
                  and m.checked(root, active=True, token=token) == info, "wrong listener owner")
        f.write((json.dumps(event) + "\n").encode())
        f.flush()
        os.fsync(f.fileno())


def _service(row):
    m.require(set(row) == {"id", "state", "pid", "port", "exited"} and KEY.fullmatch(row["id"])
              and row["state"] in ("intent", "listening", "closed", "replaced", "unknown", "failed")
              and (row["pid"] is None or type(row["pid"]) is int and row["pid"] > 1)
              and (row["port"] is None or type(row["port"]) is int and 0 < row["port"] < 65536)
              and (row["exited"] is None or type(row["exited"]) is bool), "invalid listener receipt")


def _service_events(root):
    path = root / SERVICES
    if not os.path.lexists(path):
        return {}
    identity = m.identity(path, True, True)
    last = {}
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        for line in f:
            row = json.loads(line)
            _service(row)
            key = row["id"]
            previous = last.get(key)
            if previous:
                m.require(previous["state"] in ("intent", "listening") and row["state"] != "intent"
                          and (previous["pid"] is None or (previous["pid"], previous["port"])
                               == (row["pid"], row["port"])), "listener instance changed")
            m.require(line.endswith(b"\n") and (previous or row["state"] == "intent"), "listener history")
            last[key] = row
        m.require(m.identity(path, True, True) == identity and os.path.samestat(os.fstat(f.fileno()), path.lstat()),
                  "listener log changed")
    return last


def _waited(event):
    return event["exited"] is True and event["pid"] is not None and event["port"] is not None


def _services(root):
    checks = {}
    events = _service_events(root)
    m.require(checks.keys() <= events.keys(), "listener missing")
    items = []
    for key, event in events.items():
        waited = _waited(event)
        if key in checks:
            m.require(waited and event["state"] == "unknown", "missing original wait")
        proof = checks.get(key, event["state"])
        state = DONE if waited and proof in ("closed", "replaced") else UNKNOWN
        reason = "原进程已退出，待单项复核监听" if waited else "缺少原实例退出回执"
        if state == DONE:
            reason = "原监听已退出，新占用者保留" if proof == "replaced" else "原监听已退出，未见监听"
        items.append(dict(id=key, kind="listener", evidence=proof, state=state, reason=reason))
    return items
