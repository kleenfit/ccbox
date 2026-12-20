"""Host-only path policy for one worker-start.

Only the ccbox launcher supplies bind records. No directory supplied by a
request is opened until a recorded business mount has been found above it.
"""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata

from worktree_host import Refused, require


ROOT = Path(__file__).resolve().parents[2]
# Share the launcher's exclusion list. Never import a module from a project.
_POLICY = ROOT / "lib/maintenance_mounts.py"
if _POLICY.parent.is_symlink() or _POLICY.is_symlink() or not _POLICY.is_file():
    raise ImportError("无法核实挂载检查程序")
sys.path.insert(0, str(_POLICY.parent))
try:
    import maintenance_mounts
finally:
    sys.path.pop(0)

BIND = re.compile(r"type=bind,source=([^,]+),target=([^,]+)(,readonly)?")
SYSTEM = set("system library applications private usr opt etc var tmp bin sbin dev cores "
             "proc sys run root".split())
CREDENTIALS = set("library .ssh .claude .docker .config .kube .gnupg .aws .codex .gemini "
                  ".cursor .local".split())
LIMIT = 200000
INVALID = "委派需要已挂载的业务目录及其真实物理路径"
CHANGED = "委派目录或只读覆盖层已变化"
NARROW = "委派范围无法完整核验，请选择更小的业务子目录"


def _key(path):
    return unicodedata.normalize("NFD", str(path)).casefold()


def _within(path, root):
    return path == root or path.startswith(root + "/")


def _path(value):
    require(isinstance(value, str) and value.startswith("/") and not value.startswith("//")
            and str(Path(value)) == value and ".." not in Path(value).parts
            and not re.search(r'[\x00-\x1f\x7f-\x9f",]', value)
            and not any(unicodedata.category(c) in ("Cf", "Cs") for c in value), INVALID)
    return value


def _requested(value):
    require(isinstance(value, str), INVALID)
    return _path(value.removesuffix("/"))


def _internal(name):
    return (name in ("dockers", ".ccbox", "docker.sock", "orca.sock")
            or name.startswith(("dockers_", "ccbox-orca.")))


def _kind(value, project=None):
    key = _key(value)
    parts = Path(key).parts
    home = _key(Path.home())
    if (len(parts) < 2 or parts[1] in SYSTEM
            or (parts[1] in ("users", "volumes", "home") and len(parts) == 2)
            or (parts[1] == "volumes" and len(parts) == 3)
            or _within(key, "/home/dev") or _within(home, key)
            or (_within(key, home) and key[len(home)+1:].split("/")[0] in CREDENTIALS)
            or maintenance_mounts.private(value, project or value)
            or (ROOT != maintenance_mounts.WORKSPACE and _within(key, _key(ROOT)))
            or _within(_key(ROOT), key)
            or any(_internal(name) for name in parts)):
        return "private"
    return "git" if ".git" in parts else "business"


def _identity(info):
    return [info.st_dev, info.st_ino]


@contextmanager
def _directory(value, device=None):
    """Open one component at a time. In particular, never follow an intermediate link."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    fd = os.open("/", flags)
    try:
        for part in Path(value).parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        if hasattr(fcntl, "F_GETPATH"):
            # APFS can accept several spellings of the same directory. A second
            # spelling in Docker would bypass a nested read-only mount.
            actual = os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0")[0])
            require(actual == value, INVALID)
        info = os.fstat(fd)
        require(device is None or info.st_dev == device, NARROW)
        yield fd, _identity(info)
    finally:
        os.close(fd)


def _binds(mounts, project):
    rows, seen = {}, set()
    for mount in mounts:
        match = BIND.fullmatch(mount)
        require(match, "无法识别宿主挂载")
        source, target, readonly = match.groups()
        _path(source)
        _path(target)
        require(_key(target) not in seen, "挂载目标重复或存在别名")
        seen.add(_key(target))
        kind = _kind(target, project)
        if kind == "business" and source != target:
            kind = "private"
        rows[target] = dict(kind=kind, mode="ro" if readonly else "rw", bind=mount)
    return rows


def snapshot(project, mounts):
    """Capture each actual bind once at launch, without walking its contents."""
    rows = _binds(mounts, project)
    require(project in rows and rows[project]["mode"] == "rw", INVALID)
    try:
        for path, row in rows.items():
            if row["kind"] == "business":
                with _directory(path) as (_, identity):
                    row["identity"] = identity
    except OSError as exc:
        raise Refused(INVALID) from exc
    return dict(project=project, mounts=list(mounts), layers=rows)


def _inspect_tree(paths, identities):
    """Refuse host sockets, private trees and unknown filesystems.

    Walk only explicit grants, once per outermost directory. Symlinks inside
    a bind resolve in the container and are never opened on the host.
    """
    budget = LIMIT
    git = {}

    def visit(fd, parent, device, depth):
        nonlocal budget
        require(depth < 64, NARROW)
        with os.scandir(fd) as entries:
            for entry in entries:
                budget -= 1
                require(budget >= 0, NARROW)
                name = _key(entry.name)
                require(not _internal(name), "委派范围包含内部目录或 socket")
                if name == ".git":
                    child = _path(parent + "/" + entry.name)
                    info = entry.stat(follow_symlinks=False)
                    require(len(git) < 128 and (stat.S_ISDIR(info.st_mode)
                                               or stat.S_ISREG(info.st_mode)), NARROW)
                    git[child] = _identity(info)
                if entry.is_dir(follow_symlinks=False):
                    child = parent + "/" + entry.name
                    sub = os.open(entry.name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY,
                                  dir_fd=fd)
                    try:
                        info = os.fstat(sub)
                        require(info.st_dev == device or identities.get(child) == _identity(info),
                                NARROW)
                        visit(sub, child, info.st_dev, depth + 1)
                    finally:
                        os.close(sub)
                else:
                    require(entry.is_symlink() or entry.is_file(follow_symlinks=False),
                            "委派范围包含 socket 或特殊文件")

    for path in paths:
        if not any(_within(path, p) and p != path for p in paths):
            with _directory(path) as (fd, identity):
                require(identity == identities[path], CHANGED)
                visit(fd, path, identity[0], 0)
    return git


def _parents(paths, git, identities):
    # A writable ancestor of a read-only mount could otherwise be renamed
    # and replaced, leaving a new, unprotected path under the granted root.
    guards = set()
    for path in (*paths, *git):
        parents = []
        for ancestor in Path(path).parents:
            p = str(ancestor)
            if p in paths:
                if paths[p] == "rw":
                    guards.update(parents)
                break
            if p in git:
                break
            parents.append(p)
    require(len(guards) <= 256, NARROW)
    for p in guards:
        require(_kind(_path(p)) == "business", INVALID)
        with _directory(p) as (_, identity):
            require(identities.setdefault(p, identity) == identity, CHANGED)
    return sorted(guards)


def plan(snapshot, requests):
    """Intersect explicit requests with the most specific effective launch bind."""
    layers = snapshot["layers"]
    paths, identities = {}, {}
    require(requests, INVALID)
    try:
        for pair in requests:
            require(isinstance(pair, list) and len(pair) == 2 and pair[0] in ("ro", "rw"),
                    INVALID)
            mode, path = pair[0], _requested(pair[1])
            require(path not in paths and _kind(path, snapshot["project"]) == "business", INVALID)
            covering = [p for p in layers if _within(path, p)]
            require(covering, INVALID)
            owner = layers[max(covering, key=len)]
            require(owner["kind"] == "business", INVALID)
            require(mode == "ro" or owner["mode"] == "rw", "不能将只读目录委派为可写")
            for p, row in layers.items():
                if not (_within(path, p) or _within(p, path)):
                    require(not (_within(_key(path), _key(p)) or _within(_key(p), _key(path))),
                            INVALID)
                    continue
                if row["kind"] == "git" and _within(p, path):
                    continue  # merged below; never delegate Git bind sources
                require(row["kind"] == "business", INVALID)
                with _directory(p) as (_, identity):
                    require(identity == row["identity"], CHANGED)
                identities[p] = identity
            with _directory(path, owner["identity"][0]) as (_, identity):
                identities[path] = identity
            paths[path] = mode
        # A writable parent never erases a read-only child. Conversely, a
        # read-only parent does not implicitly grant writable descendants.
        for p, row in layers.items():
            if (row["kind"] == "business" and row["mode"] == "ro"
                    and any(_within(p, path) for path in paths)):
                paths.setdefault(p, "ro")
        git = _inspect_tree(paths, identities)
        guards = _parents(paths, git, identities)
    except OSError as exc:
        raise Refused(INVALID) from exc
    return dict(requests=[list(pair) for pair in requests], paths=paths,
                identities=identities, git=git, guards=guards)


def _bind(path, mode):
    return f"type=bind,source={path},target={path}" + (",readonly" if mode == "ro" else "")


def check_project(plan, worker_project):
    require(not any(m == "ro" and _requested(p) == worker_project for m, p in plan["requests"]),
            "不能将员工自身工作树改为只读")


def merge(plan, worker_project, mounts, explicit_ro=()):
    """Merge only business paths into the normal Worker launcher's bind list."""
    rows = _binds(mounts, worker_project)
    require(worker_project in rows and rows[worker_project]["mode"] == "rw"
            and rows[worker_project]["kind"] == "business", INVALID)
    paths = plan["paths"]
    check_project(plan, worker_project)
    for path, mode in paths.items():
        require(_kind(_path(path), worker_project) == "business" and mode in ("ro", "rw"), INVALID)
    for p in explicit_ro:
        # Explicit Worker -r is a host constraint, distinct from the default
        # read-only view of the main checkout which admits narrow exceptions.
        require(not any(mode == "rw" and _within(path, p) for path, mode in paths.items()),
                "员工启动时指定了只读目录，不能扩大其权限")
    try:
        for path, expected in plan["identities"].items():
            with _directory(path) as (_, actual):
                require(actual == expected, CHANGED)
        require(_inspect_tree(paths, plan["identities"]) == plan["git"], CHANGED)
    except OSError as exc:
        raise Refused(CHANGED) from exc
    result = {p: row["bind"] for p, row in rows.items()}
    for path, mode in paths.items():
        if path == worker_project:
            continue  # own tree keeps its normal access even below a read-only parent
        for p, row in rows.items():
            if row["kind"] == "private":
                require(not (_within(path, p) or _within(p, path)), INVALID)
            if _within(p, path) and row["kind"] == "business" and p != worker_project:
                if row["mode"] == "rw" and paths.get(p, mode) == "ro":
                    raise Refused("员工已有可写挂载与只读委派冲突")
        result[path] = _bind(path, mode)
    masks = {p: "ro" for p, row in rows.items() if row["mode"] == "ro" and row["kind"] == "business"
             and any(_within(p, parent) for parent in paths)}
    # current already has a writable root even when only a deep -r was
    # requested. Pin the intervening directories there as well.
    scopes = {**masks, **paths, worker_project: "rw"}
    for path in _parents(scopes, plan["git"], dict(plan["identities"])):
        if path not in result:
            parent = max((p for p in result if _within(path, p)), key=len)
            if not result[parent].endswith(",readonly"):
                result[path] = _bind(path, "rw")
    # A whole project may contain other Git repositories or linked checkouts.
    # Never send the Leader's Git mounts. Preserve Worker-specific config pins,
    # hooks, pointers, objects and index; pin any other metadata read-only.
    for path in sorted(plan["git"]):
        if path in rows:
            if rows[path]["mode"] == "rw":
                for leaf in ("hooks", "config"):
                    require(rows.get(path + "/" + leaf, {}).get("mode") == "ro",
                            "员工缺少 Git 只读保护")
        elif any(_within(path, p) and mode == "rw" for p, mode in paths.items()):
            result[path] = _bind(path, "ro")
    return list(result.values())
