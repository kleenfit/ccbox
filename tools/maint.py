#!/usr/bin/env python3
"""Offline suites. Only the controller can create and retire its own fixture."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys
import time

SOURCE = Path(__file__).absolute().parents[1]
sys.path[:0] = [str(SOURCE / "lib"), str(SOURCE / "tools")]
import maintenance_mounts as guard

MAIN = SOURCE
TESTS = MAIN / ".testing"
DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
PORTABLE = ("test_native_public.py", "test_org_policy.py", "test_org_mail.py",
            "test_org_review.py", "test_org_handover.py", "test_recovery.py",
            "test_image_sources.py", "test_image_probe.py", "test_image_update.py",
            "test_recovery_updates.py", "test_recovery_image_ui.py", "test_image_dispatch.py",
            "test_image_layers.py")


# Keep slow Git and bridge fixtures on separate CI runners. Newly discovered
# suites always run in core unless explicitly placed in another group.
GROUPS = {
    "inventory": {"test_worktrees.py"},
    "dispatch": {"test_reuse.py", "test_target_stop.py"},
    "lifecycle": {"test_release.py", "test_org_versions.py", "run-tests.sh"},
}


def group_for(name):
    return next((group for group, members in GROUPS.items() if name in members), "core")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def identity(path, private=False, regular=False):
    st = guard._owned(path, regular)
    require(st.st_dev == MAIN.stat().st_dev and not (private and st.st_mode & 0o077),
            "unsafe fixture")
    return [st.st_dev, st.st_ino, getattr(st, "st_birthtime", None)]


def record(root):
    return TESTS / ("." + root.name + ".json")


def checked(root, active=False, *, token=None):
    require(active, "a live run is required")
    return guard.check_active(root, token, SOURCE)


def allocate(token):
    TESTS.mkdir(mode=0o700, exist_ok=True)
    identity(TESTS, True)
    root = TESTS / secrets.token_hex(3)
    with os.fdopen(os.open(record(root), os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
                           0o600), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        root.mkdir(mode=0o700)
        dirs = (TESTS, root, *(root / n for n in ("f", "t", "h", "c")))
        for folder in dirs[2:]:
            folder.mkdir(mode=0o700)
        json.dump(dict(state="active", pid=os.getpid(), docker=False, source=str(SOURCE),
                       marker=identity(record(root), True, True),
                       dirs={str(p): identity(p, True) for p in dirs},
                       token=hashlib.sha256(token.encode("ascii")).hexdigest()), f)
        f.flush()
        os.fsync(f.fileno())
        # The duplicate retains the kernel lifetime lock across this return.
        hold = os.fdopen(os.dup(f.fileno()), "w")
    return root, hold


def remove_children(fd, device):
    for name in os.listdir(fd):
        before = os.stat(name, dir_fd=fd, follow_symlinks=False)
        require(before.st_dev == device, "fixture device changed")
        folder = stat.S_ISDIR(before.st_mode)
        if folder:
            child = os.open(name, DIRECTORY, dir_fd=fd)
            try:
                require(os.path.samestat(before, os.fstat(child)), "replaced child")
                remove_children(child, device)
            finally:
                os.close(child)
        require(os.path.samestat(before, os.stat(name, dir_fd=fd, follow_symlinks=False)),
                "fixture replaced")
        (os.rmdir if folder else os.unlink)(name, dir_fd=fd)


def retire(root, lock, token, info):
    require(checked(root, True, token=token) == info and info["pid"] == os.getpid()
            and os.path.samestat(os.fstat(lock.fileno()), record(root).lstat()), "owner changed")
    if (root / ".service-events").exists():
        from maint_batch import _services
        require(all(o["state"] == "done" for o in _services(root)), "unknown listener")
    mounts = subprocess.check_output(["/sbin/mount"], text=True)
    for line in mounts.splitlines():
        path = line.partition(" on ")[2].rpartition(" (")[0]
        require(path and not Path(path).is_relative_to(root), "unknown or nested mount")
    for delay in (0, 0.1, 0.3, 0.6, 1):
        if delay:
            time.sleep(delay)
        probe = subprocess.run(["/usr/sbin/lsof", "-nP", "-t", "+D", root],
                               capture_output=True, timeout=25)
        require(not probe.stderr and probe.returncode in (0, 1), "unknown handle state")
        if probe.returncode == 1 and not probe.stdout:
            break
    else:
        raise ValueError("open or unknown handles")
    parent = os.open(TESTS, DIRECTORY)
    try:
        require(os.path.samestat(os.fstat(parent), TESTS.lstat()) and
                checked(root, True, token=token) == info, "changed before retirement")
        name = ".retired-" + secrets.token_hex(16)
        require(not os.path.lexists(TESTS / name), "retirement collision")
        os.rename(root.name, name, src_dir_fd=parent, dst_dir_fd=parent)
        fd = os.open(name, DIRECTORY, dir_fd=parent)
        try:
            require(identity(TESTS / name, True) == info["dirs"][str(root)] and
                    os.path.samestat(os.fstat(fd), (TESTS / name).lstat()), "changed after claim")
            remove_children(fd, os.fstat(fd).st_dev)
            require(os.path.samestat(os.fstat(fd), (TESTS / name).lstat()), "claimed directory changed")
        finally:
            os.close(fd)
        os.rmdir(name, dir_fd=parent)
        require(identity(record(root), True, True) == info["marker"], "changed record")
        os.unlink(record(root).name, dir_fd=parent)
    finally:
        os.close(parent)


def profile(root, suite):
    def quote(path):
        text = str(path)
        require(not any(ord(c) < 32 for c in text), "control character in path")
        return json.dumps(text, ensure_ascii=False)
    policy = ("(version 1)(allow default)(deny network*)(deny file-write*)"
              '(allow file-write* (subpath "/dev") (subpath ' + quote(root) + "))")
    # Git discovery for synthetic repositories must stop before any outer checkout.
    for directory in (SOURCE, *SOURCE.parents):
        p = directory / ".git"
        policy += "(deny file-read* (with errno 2) (subpath " + quote(p) + "))"
    if suite in {"test_grant_bridge.py", "test_grant_handoff.py", "test_grant_paths.py"}:
        # The handoff uses a private Unix socket relative to its current directory.
        # Deny arbitrary endpoints even on the local machine.
        prefix = re.escape(str(root / "f")).replace(r"\ ", " ")
        require('"' not in prefix, "unsupported sandbox path")
        for suffix in ("worker-mounts.sock", "endpoint"):
            rule = '(path-regex #"^' + prefix + "/.*/" + re.escape(suffix) + '$")'
            policy += "(allow network-bind network-inbound (local unix-socket " + rule + "))"
            policy += "(allow network-outbound (remote unix-socket " + rule + "))"
    if suite == "test_org_resources.py":
        policy += ('(allow network-bind network-inbound (local ip "localhost:*"))'
                   '(allow network-outbound (remote ip "localhost:*"))')
    return policy


def environment(root):
    home, tmp, cache = map(str, (root / "h", root / "t", root / "c"))
    return dict(HOME=home, TMPDIR=tmp, TMP=tmp, TEMP=tmp, TMPPREFIX=tmp + "/z",
                CFFIXED_USER_HOME=home, XDG_CONFIG_HOME=home + "/.config",
                XDG_DATA_HOME=home + "/.local/share", XDG_CACHE_HOME=cache,
                XDG_RUNTIME_DIR=tmp, XDG_STATE_HOME=home + "/.local/state",
                ORCA_USER_DATA_PATH=home + "/orca", DOCKER_CONFIG=home + "/.docker",
                CODEX_HOME=home + "/.codex", DOCKER_HOST="unix://" + tmp + "/disabled.sock",
                GIT_CEILING_DIRECTORIES=str(root), GIT_CONFIG_GLOBAL="/dev/null",
                GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0", GIT_ALLOW_PROTOCOL="",
                GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1",
                CCBOX_TEST_ROOT=str(root), PATH=str(Path(sys.executable).parent) + ":/usr/bin:/bin:/usr/sbin:/sbin",
                LANG="en_US.UTF-8")


def syntax():
    for pat in ("ccbox", "lib/*.sh", "orca/*.sh", "orca/lib/*.sh", "image/bin/*.sh",
                "orca/bridge", "orca/shim", "tests/*.sh", "tests/fake-docker", "tests/fixtures/initial.shell"):
        for p in SOURCE.glob(pat):
            identity(p, regular=True)
            subprocess.run(["/bin/bash", "-n", p], check=True, env={"PATH": "/usr/bin:/bin"})
    for folder in ("lib", "orca/lib", "image", "tools", "tests"):
        for p in (SOURCE / folder).rglob("*.py"):
            identity(p, regular=True)
            compile(p.read_bytes(), str(p), "exec")


def run_one(path, env, sandbox=None):
    identity(path, regular=True)
    cmd = ["/bin/bash"] if path.suffix == ".sh" else [sys.executable, "-IB"]
    if sandbox:
        cmd = ["/usr/bin/sandbox-exec", "-p", sandbox, *cmd]
    print("Running", path.name, flush=True)
    proc = subprocess.Popen([*cmd, str(path)], cwd=SOURCE, env=env,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        # Large Git inventory and reuse cases can take over eight minutes in CI.
        timeout = 840 if path.name in {"test_worktrees.py", "test_reuse.py"} else 420
        code = proc.wait(timeout=timeout)
    except BaseException:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=10)
        raise
    if code:
        raise SystemExit(code if code > 0 else 128 - code)
    print("Passed", path.name, "0", flush=True)


def main():
    os.umask(0o077)
    require(sys.flags.isolated and sys.dont_write_bytecode and sys.version_info >= (3, 11),
            "use Python 3.11+ with -IB")
    guard.checkout(SOURCE)
    identity(SOURCE / "tools/maint.py", regular=True)
    require(guard.WORKSPACE == SOURCE, "unexpected runner")
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("portable", "check", "suite", "history"))
    parser.add_argument("test", nargs="?")
    parser.add_argument("--group", choices=("core", *GROUPS), help="run one macOS check group")
    args = parser.parse_args()
    require(not args.group or args.command == "check", "--group requires check")
    require((args.command == "suite") == bool(args.test), "suite needs one exact test filename")
    if args.command == "history":
        from maint_history import show
        return show(SOURCE)
    syntax()
    scripts = sorted((SOURCE / "tests").glob("test_*.py"))
    scripts.extend(SOURCE / "tests" / name for name in ("test-verify.py", "run-tests.sh"))
    if args.command == "portable":
        # Pure in-memory tests. No shell fixtures, private HOME or daemon.
        env = dict(PATH="/usr/bin:/bin", HOME="/nonexistent", PYTHONDONTWRITEBYTECODE="1")
        for name in PORTABLE:
            run_one(SOURCE / "tests" / name, env)
        print("PASS portable", len(PORTABLE))
        return
    require(sys.platform == "darwin", "check/suite require macOS and sandbox-exec")
    if args.group:
        scripts = [p for p in scripts if group_for(p.name) == args.group]
        require(scripts, "empty check group")
        print("Check group", args.group, flush=True)
    if args.test:
        scripts = [p for p in scripts if p.name == args.test]
        require(len(scripts) == 1, "unknown suite")
    token = secrets.token_hex(32)
    root, lock = allocate(token)
    failures = []
    with lock:
        info = checked(root, True, token=token)
        try:
            for script in scripts:
                env = environment(root)
                if script.name not in PORTABLE:
                    env["CCBOX_TEST_TOKEN"] = token
                try:
                    run_one(script, env, profile(root, script.name))
                except SystemExit as exc:
                    failures.append((script.name, exc.code))
                    print("FAILED suite", script.name, exc.code, flush=True)
        finally:
            retire(root, lock, token, info)
    if failures:
        return failures[0][1]
    print("PASS", args.command, len(scripts), "suites, retired", root.name)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"offline check stopped: {exc}")
