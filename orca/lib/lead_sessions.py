"""Host-only terminal metadata. Observations never enter the authority registry."""
import os
from pathlib import Path
import subprocess
import time

import org_state as db
from worktree_host import Refused, clean, decode, directory, read, require, token

ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, Refused, subprocess.SubprocessError)


def _query(handle=None):
    # This discovery read has no pinned runtime yet. Never use its result in
    # place of Host.check_terminal, native custody checks or Docker evidence.
    host = db.Local(None, str(db.ROOT / "orca/lib"))
    host.env["PWD"] = host.project
    args = ["list", "--limit", "400"] if handle is None else ["show", "--terminal", token(handle)]
    host.guard()
    run = subprocess.run([host.bin, "terminal", *args, "--environment", "local", "--json"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         timeout=min(3, host.deadline - time.monotonic()), cwd=host.project, env=host.env)
    require(run.returncode == 0)
    data = decode(run.stdout)
    require(data["ok"] is True)
    return clean(data["_meta"]["runtimeId"]), data["result"]


def _live(item):
    require(item["executionHostId"] == "local" and item["orphaned"] is False
            and item["connected"] is True and item.get("verdict", "live") == "live")
    project = clean(item["worktreePath"])
    tree = clean(item["worktreeId"])
    require(project.startswith("/"))
    agent = item.get("agentIdentity")
    # Never display a free-form title, process command, preview, prompt or environment.
    if agent not in ("claude", "codex", "cursor", "antigravity", "agy", "cursor-agent"):
        agent = "terminal"
    return dict(term=token(item["handle"]), tree=tree, project=project,
                instance=clean(item["ptyId"]) + ":" + token(item["incarnationId"]),
                agent={"agy": "antigravity", "cursor-agent": "cursor"}.get(agent, agent))


def _in_workspace(root, target):
    """Physical containment stops at the first nested checkout, including a .git file."""
    if root not in (target, *target.parents):
        return False
    while target != root:
        if target.name.casefold() == ".git":
            return False
        try:
            (target / ".git").lstat()  # never follow a repository-controlled pointer
        except FileNotFoundError:
            target = target.parent
        else:
            return False
    return True


def check_workspace(handle, project):
    """Check the actual launch directory before any Git pins, grants or Docker calls."""
    from lead_text import preference
    from lead_ui import clean as display
    import sys
    zh = preference() == "zh-CN"
    try:
        _, reply = _query(handle)
        tab = _live(reply["terminal"])
        require(tab["term"] == handle and handle.startswith("term_")
                and tab["tree"] == token(tab["tree"].partition("::")[0]) + "::" + tab["project"])
        root, target = directory(Path(tab["project"])), directory(Path(project))
        require(Path.cwd() == target and not (root / ".git").is_symlink())
        if _in_workspace(root, target):
            return
    except ERRORS:
        sys.exit("ccbox: " + ("Orca 终端或所属工作树未知，未启动。请用 ccbox lead 核对工作区和原会话 ID。" if zh else
                 "Orca terminal or worktree unknown. Not started. Check the workspace and original session ID with ccbox lead."))
    if zh:
        note = (f"工作树不符，未启动。Orca 终端所属目录为 {display(tab['project'])}\n"
                f"当前目录为 {display(project)}。cd 不会切换 Orca 工作区。\n"
                "请回到原目录，或在目标工作区打开终端。核对原会话 ID 后再用 --resume。")
    else:
        note = (f"Worktree mismatch. Not started. This Orca terminal belongs to {display(tab['project'])}\n"
                f"Current directory {display(project)}. cd does not switch Orca workspaces.\n"
                "Return to the original directory or open a terminal in the target workspace. "
                "Check the original session ID before using --resume.")
    sys.exit("ccbox: " + note)


def _inventory():
    runtime, result = _query()
    scope, items = result["hostScope"], result["terminals"]
    require(isinstance(items, list) and scope["hostIds"] == ["local"] and scope["omittedHostIds"] == [])
    complete = (result.get("truncated") is False and type(result.get("totalCount")) is int
                and result["totalCount"] == len(items))
    active, seen = {}, set()
    for item in items:
        try:
            handle = token(item["handle"])
            require(handle not in seen and item["executionHostId"] == "local")
            seen.add(handle)
            if (item.get("verdict") == "exited" and item["connected"] is False
                    and item.get("writable") is False):
                continue  # display-only tab, never proof of cleanup
            active[handle] = _live(item)
        except ERRORS:
            complete = False
    return runtime, active, complete


def _attempts(runtime, tabs):
    # team-managed was an empty interlock in older launchers. Without an
    # exact negative receipt the same handle is a hint, never an attribution.
    attempts = {}
    if not tabs:
        return attempts
    try:
        temp = Path(os.environ.get("TMPDIR") or "/tmp").resolve(strict=True)
        for path in temp.glob("ccbox-orca.*"):
            if db.read_deadline() and time.monotonic() > db.read_deadline() - .4:
                break
            try:
                st = directory(path).stat()
                require(st.st_uid == os.getuid() and not st.st_mode & 0o077)
                marker = read(path / "team-managed", 16384).decode().splitlines()
                if not marker and os.path.lexists(path / db.SESSION):
                    continue
                _, requested, handle, _ = read(path / "info", 16384).decode().splitlines()
                if handle not in tabs:
                    continue
                pid = int(read(path / "pid", 32))
                require(1 < pid < 2**31)
                os.kill(pid, 0)
                tab = tabs[handle]
                exact = marker == ["failed", runtime, handle, tab["instance"], tab["tree"]]
                attempts[handle] = ("failed" if exact and handle not in attempts else "unverified",
                                    requested != tab["project"])
            except ERRORS:
                continue
    except ERRORS:
        pass
    return attempts


def _lost(record):
    rec = record.get("recovery") or {}
    return (record["status"] == "lost" and not record.get("lastCloseout")
            and not rec.get("handedTo") and not rec.get("resumedBy")
            and rec.get("exitCode") not in (0, 130, 143))


def overview(s, page):
    """Join a copy of the public registry projection to one local list, without a write lock."""
    from org_closeout import _bridge
    try:
        runtime, tabs, complete = _inventory()
    except ERRORS:
        runtime, tabs, complete = None, {}, False
    page["nativeUnknown"] = not complete
    attempts = _attempts(runtime, tabs)
    rows = page["sessions"]
    for record in s["sessions"].values():
        if _lost(record):
            rows.append(db.public(record))
    matched = set()
    for row in rows:
        record = s["sessions"][row["id"]]
        handle = record.get("term")
        tab = tabs.get(handle)
        exact = (tab and record.get("runtime") == runtime and
                 all(record.get(k) == tab[k] for k in ("instance", "project", "tree")))
        if exact:
            matched.add(handle)
        if row["status"] == "lost":
            source = "lost"
        elif exact and handle in attempts:
            source = attempts[handle][0]
        elif not complete or record.get("runtime") != runtime or record.get("root") != str(db.ROOT):
            source = "unknown"
        elif not exact or _bridge(record) != "marker_and_pid":
            source = "disconnected"
        elif row["status"] != "active":
            source = "closing"
        else:
            source = "managed"
        row.update(source=source, readOnly=source != "managed")
    for handle, tab in tabs.items():
        if handle in matched:
            continue
        # Never supply a role, registry SID or callback target for these rows.
        source, mismatch = attempts.get(handle, ("host", False))
        rows.append(dict(id="@orca/" + handle, term=handle, project=tab["project"], agent=tab["agent"],
                         manager=None, role=None, status="live", readOnly=True,
                         source=source, treeHint=mismatch, external=True))
    return page
