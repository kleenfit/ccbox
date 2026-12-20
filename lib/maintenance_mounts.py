"""Protect the physical source, associated worktrees and test ownership.

This module is also invoked by the system Python. Discover the installation
from this file only. Neither PWD, HOME nor a caller-selected environment
variable can redefine a protected root.
"""
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata


def _owned(path, regular=False):
    st = path.lstat()
    if (not path.is_absolute() or path.resolve(strict=True) != path
            or st.st_uid != os.getuid() or st.st_mode & 0o022
            or (regular and (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1))
            or (not regular and not stat.S_ISDIR(st.st_mode))):
        raise ValueError("untrusted checkout component")
    return st


def _pointer(name):
    before = _owned(name, True)
    if not 0 < before.st_size <= 8192:
        raise ValueError("invalid checkout pointer")
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        data = f.read(8193)
        after = _owned(name, True)
        if (not os.path.samestat(before, os.fstat(f.fileno())) or not os.path.samestat(before, after)
                or before.st_ctime_ns != after.st_ctime_ns or before.st_mtime_ns != after.st_mtime_ns):
            raise ValueError("checkout pointer replaced")
    text = os.fsdecode(data).removesuffix("\n")
    if not text or any(c in text for c in "\r\n\0"):
        raise ValueError("invalid pointer")
    return text


def checkout(path):
    """A source tarball has no .git. Never fall back from a broken Git link."""
    _owned(path)
    dot = path / ".git"
    if not os.path.lexists(dot):
        return path
    if dot.is_dir():
        _owned(dot)
        return path
    raw = _pointer(dot)
    admin = Path(raw.removeprefix("gitdir: "))
    if (raw != "gitdir: " + str(admin) or not admin.is_absolute()
            or admin.parent.name != "worktrees" or admin.parent.parent.name != ".git"):
        raise ValueError("invalid worktree layout")
    common = admin.parent.parent
    for directory in (admin, admin.parent, common, common.parent):
        _owned(directory)
    if (_pointer(admin / "gitdir") != str(dot)
            or _pointer(admin / "commondir") not in ("../..", str(common))):
        raise ValueError("Git pointers disagree")
    return common.parent


def _family(source):
    common = checkout(source)
    roots = {source, common}
    # Other peer checkouts may live outside the main directory. A stale
    # pointer is never an authorization to expose one.
    peers = common / ".git/worktrees"
    if os.path.lexists(peers):
        _owned(peers)
        for admin in peers.iterdir():
            _owned(admin)
            target = Path(_pointer(admin / "gitdir"))
            if target.name != ".git" or not target.is_absolute() or ".." in target.parts:
                raise ValueError("invalid worktree target")
            peer = target.parent
            if checkout(peer) != common or _pointer(target) != "gitdir: " + str(admin):
                raise ValueError("linked worktree changed")
            roots.add(peer)
    # Nested archive and linked installation layouts can have more than one
    # maintenance root. Additional roots only restrict access.
    for parent in source.parents:
        if ((parent / "lib/maintenance_mounts.py").is_file()
                and (parent / "ccbox").is_file()):
            roots.add(parent)
        if parent.name in (".worktrees", ".archive", "ccbox-releases"):
            roots.add(parent if parent.name == "ccbox-releases" else parent.parent)
    return roots


def _source():
    policy = Path(__file__).absolute()
    _owned(policy, True)
    _owned(policy.parent)
    here = policy.parents[1]
    _owned(here)
    if (here / "tools/maint.py").is_file():
        return here
    # A copied launcher inside an active test may only use its enclosing
    # trusted runner, never a marker from an arbitrary directory.
    for parent in here.parents:
        if (parent.name == ".testing" and
                (parent.parent / "tools/maint.py").is_file() and
                (parent.parent / "lib/maintenance_mounts.py").is_file()):
            rel = here.relative_to(parent).parts
            if len(rel) >= 3 and re.fullmatch("[0-9a-f]{6}", rel[0]) and rel[1] == "f":
                return parent.parent
    return here


WORKSPACE = _source()
PROTECTED = _family(WORKSPACE)
RELEASES = checkout(WORKSPACE).parent / "ccbox-releases"


def _key(value):
    return Path(unicodedata.normalize("NFD", str(value)).casefold())


def _fixture(path):
    # f/<case>/ is a private test harness, only its simulated projects may
    # bind each other. Never bind the case itself, a run's HOME or another
    # case, even when invoking from a test project.
    parts = path.parts[len(WORKSPACE.parts):]
    if (WORKSPACE in path.parents and len(parts) >= 5 and parts[0] == ".testing"
            and re.fullmatch("[0-9a-f]{6}", parts[1]) and parts[2] == "f" and ".." not in parts):
        return WORKSPACE.joinpath(*parts[:4])
    return None


def private(value, project):
    """Paths here are absolute physical spellings, or untrusted grant strings.

    Keep the decision lexical. The grant layer opens components without
    following links only *after* it has established a covering host bind.
    """
    path = Path(value)
    fixture = _fixture(Path(project))
    if fixture:
        return _fixture(path) != fixture
    key = _key(path)
    for root in map(_key, PROTECTED | {WORKSPACE, RELEASES}):
        if key == root or root in key.parents or key in root.parents:
            return True
    return False


def physical(path):
    """Recover the actual spelling of an existing directory, including APFS aliases."""
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if hasattr(fcntl, "F_GETPATH"):
            name = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0")[0]
            actual = Path(os.fsdecode(name))
        else:
            actual = Path(path).resolve(strict=True)
        if not actual.is_absolute() or not os.path.samestat(os.fstat(fd), actual.stat()):
            raise ValueError("目录身份变化")
        return actual
    finally:
        os.close(fd)


def _identity(path, regular=False):
    st = path.lstat()
    if (path.resolve(strict=True) != path or st.st_dev != WORKSPACE.lstat().st_dev
            or st.st_uid != os.getuid() or st.st_mode & 0o077
            or (regular and (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1))
            or (not regular and not stat.S_ISDIR(st.st_mode))):
        raise ValueError("unsafe maintenance path")
    return [st.st_dev, st.st_ino, st.st_birthtime]


def _locked(record):
    try:
        fcntl.flock(record, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    raise ValueError("test owner no longer active")


def check_active(root, token, source):
    """Same check for the maintenance runner and the system Python 3.9 launcher."""
    if (root.parent != WORKSPACE / ".testing" or not re.fullmatch("[0-9a-f]{6}", root.name)
            or not token or not re.fullmatch("[0-9a-f]{64}", token)):
        raise ValueError("invalid test owner")
    marker = root.parent / ("." + root.name + ".json")
    _identity(root.parent)
    saved = _identity(marker, True)
    with os.fdopen(os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as record:
        if not os.path.samestat(os.fstat(record.fileno()), marker.lstat()):
            raise ValueError("test record replaced")
        _locked(record)
        info = json.load(record)
        proof = hashlib.sha256(token.encode("ascii")).hexdigest()
        if (not isinstance(info, dict) or info.get("state") != "active"
                or type(info.get("docker")) is not bool
                or info.get("source") != str(source) or info.get("marker") != saved
                or type(info.get("pid")) is not int or not 1 < info["pid"] < (1 << 31)
                or not isinstance(info.get("token"), str) or not info["token"].isascii()
                or not hmac.compare_digest(proof, info["token"])):
            raise ValueError("wrong or expired test owner")
        os.kill(info["pid"], 0)
        dirs = {str(p): _identity(p) for p in
                (root.parent, root, *(root / name for name in ("f", "h", "t", "c")))}
        # Sealing changes state in place without dropping the lifetime lock.
        record.seek(0)
        if info.get("dirs") != dirs or json.load(record) != info or _identity(marker, True) != saved:
            raise ValueError("test root changed")
        _locked(record)
        return info


def _active(fixture):
    root = fixture.parents[1]
    if os.environ.get("CCBOX_TEST_ROOT") != str(root):
        return False
    # Some launcher tests run a physical copy in the very same fixture.
    source = Path(__file__).resolve(strict=True).parents[1]
    if _fixture(source) == fixture:
        source = Path(os.environ.get("CCBOX_TEST_SOURCE", ""))
    if source != WORKSPACE:
        return False
    check_active(root, os.environ.get("CCBOX_TEST_TOKEN"), source)
    return os.environ.get("CCBOX_TEST_CASE") == ":".join(map(str, _identity(fixture)))


def allowed(project, source):
    if private(project, project) or private(source, project):
        return False
    try:
        actual = physical(project)
        real = physical(source)
        fixture = _fixture(actual)
        if (fixture != _fixture(Path(project)) or private(actual, actual)
                or private(real, actual)):
            return False
        if fixture:
            return (_active(fixture) and real.stat().st_dev == actual.stat().st_dev
                    == WORKSPACE.lstat().st_dev)
        return True
    except (OSError, ValueError, TypeError, RuntimeError):
        return False


if __name__ == "__main__":
    if len(sys.argv) != 3 or not allowed(*sys.argv[1:]):
        sys.exit(1)
