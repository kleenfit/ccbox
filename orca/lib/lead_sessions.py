"""Read only the requested launch handle or the registered staff on this host."""
from pathlib import Path
import subprocess
import time

import org_state as db
from worktree_host import Refused, clean, decode, directory, read, require, token

ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, Refused, subprocess.SubprocessError)


def _query(handle):
    # No fallback to the current pane or to a global terminal listing.
    require(token(handle).startswith("term_") and len(handle) > 5)
    host = db.Local(None, str(db.ROOT / "orca/lib"))
    host.env["PWD"] = host.project
    host.guard()
    # Leave time for observe() to recheck the snapshot after a slow lookup.
    remaining = host.deadline - time.monotonic() - .5
    require(remaining > 0)
    run = subprocess.run([host.bin, "terminal", "show", "--terminal", handle, "--environment", "local", "--json"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         timeout=min(3, remaining), cwd=host.project, env=host.env)
    require(run.returncode == 0)
    data = decode(run.stdout)
    require(data["ok"] is True and not data.get("error"))
    return clean(data["_meta"]["runtimeId"]), data["result"]


def _live(item):
    require(item["executionHostId"] == "local" and item["orphaned"] is False
            and item["connected"] is True and item.get("verdict", "live") == "live")
    project = clean(item["worktreePath"])
    tree = clean(item["worktreeId"])
    require(project.startswith("/"))
    return dict(term=token(item["handle"]), tree=tree, project=project,
                instance=clean(item["ptyId"]) + ":" + token(item["incarnationId"]))


def is_unassigned_terminal(handle):
    """Only a live local terminal with a complete negative dispatch lookup."""
    try:
        runtime, result = _query(handle)
        tab = _live(result["terminal"])
        require(tab["term"] == handle and handle.startswith("term_"))
        # Same runtime-bound, paginated ownership check as bridge registration.
        return db.Local(runtime, tab["project"]).native(handle) is None
    except ERRORS as exc:
        raise ValueError("无法核实 Orca 终端派发归属，请核对原终端和任务") from exc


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
        sys.exit("ccbox: " + ("Orca 终端或所属工作树未知，未启动。请在 Orca 核对工作区和原会话 ID。" if zh else
                 "Orca terminal or worktree unknown. Not started. Check the workspace and original session ID in Orca."))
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


def staff(s):
    # Shell sessions and historical exits still belong to their own tools.
    return [row for row in s["sessions"].values()
            if row["status"] in ("active", "closing") and row.get("mode") == "run"
            and row.get("agent") in db.LABELS]


def state(record):
    """A display check only. Role changes still require the full locked verification."""
    from org_closeout import _bridge
    if record["status"] == "closing":
        return "closing"
    if record["status"] != "active" or record.get("root") != str(db.ROOT):
        return "unknown"
    if _bridge(record) != "marker_and_pid":
        return "disconnected"
    try:
        # A failed handshake can leave both a SID and a negative interlock.
        # Look only at the registered bridge, never enumerate temp directories.
        try:
            read(Path(record["priv"]) / "team-managed", 0)
        except FileNotFoundError:
            pass  # older registrations may have no interlock
        runtime, reply = _query(record["term"])
        item = reply["terminal"]
        tab = _live(item)
        require(runtime == record["runtime"] and item["writable"] is True
                and all(record[k] == v for k, v in tab.items()))
    except ERRORS:
        return "unknown"
    return "managed"


def require_managed(record):
    require(state(record) == "managed", "员工身份未核实，不能修改职级")


def overview(s):
    rows = []
    for record in staff(s):
        source = state(record)
        rows.append(dict(db.public(record), source=source, readOnly=source != "managed"))
    return dict(version=s["version"], defaults=s["defaults"], sessions=rows,
                nativeUnknown=any(row["source"] == "unknown" for row in rows))
