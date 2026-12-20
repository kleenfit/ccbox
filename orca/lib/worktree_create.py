"""Build a checkout privately, publish it once, then use normal Orca plans.

The native create operation may pick a numbered branch and open default tabs.
Git's files backend lets us publish *only* new entries, without running setup,
the source repo's config, filters, templates, or hooks during checkout.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from os.path import lexists
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time

from worktree_host import Refused, clean, decode, directory, git_line, read, require, save, selector

OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def git(host, *args, cwd=None, alternate=None, data=b""):
    # Never inherit GIT_DIR, injected config, askpass, replace refs or remote helpers.
    env = dict(PATH="/usr/bin:/bin", HOME=str(host.store), LC_ALL="en_US.UTF-8",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_ATTR_NOSYSTEM="1",
               GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1",
               GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0", GIT_CEILING_DIRECTORIES=str(host.store.parent),
               GIT_COMMITTER_NAME="ccbox", GIT_COMMITTER_EMAIL="ccbox@localhost")
    if alternate:
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = json.dumps(str(alternate), ensure_ascii=False)
    host.guard()
    left = host.deadline - time.monotonic()
    require(left > 0, "Git 操作超时")
    try:
        p = subprocess.run(["/usr/bin/git", "-c", "core.hooksPath=/dev/null",
                            "-c", "core.fsmonitor=false", "-c", "gc.auto=0", *args],
                           input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           env=env, cwd=cwd or host.store, timeout=left)
    except subprocess.TimeoutExpired as exc:
        raise Refused("Git 操作超时") from exc
    require(p.returncode == 0, "Git 无法核验或准备本地工作树")
    return p.stdout


def control(host, relative):
    """Require physical ancestors even for a path that does not exist yet."""
    path = directory(host.common)
    parts = Path(relative).parts
    for part in parts[:-1]:
        path /= part
        if lexists(path):
            directory(path)
    return path / parts[-1]


def object_format(host, creating=False):
    # The object store is shared and may contain foreign objects. Its format
    # belongs to the host repository, never to a caller-supplied SHA. Do not
    # expand includes even when reading an old checkout for worker dispatch.
    config = git(host, "config", "--file", "-", "--no-includes", "--list", "-z",
                 data=read(host.common / "config"))
    algorithm = None
    for entry in config.split(b"\0"):
        key, _, value = entry.partition(b"\n")
        if key == b"extensions.objectformat":
            require(algorithm is None and value in (b"sha1", b"sha256"), "仓库对象格式异常")
            algorithm = value.decode("ascii")
        elif creating:
            require(not key.startswith((b"include.", b"includeif.", b"extensions.", b"core.worktree")),
                    "不支持该仓库配置或引用存储")
    return algorithm or "sha1"


def private_repo(host, temp, oid, creating=False):
    algorithm = object_format(host, creating)
    require(len(oid) == 2 * hashlib.new(algorithm).digest_size, "提交 ID 长度与仓库对象格式不符")
    objects = directory(host.common / "objects")
    for name in ("info/alternates", "info/http-alternates"):
        require(not lexists(control(host, "objects/" + name)), "不支持外部对象库")
    pack = objects / "pack"
    if lexists(pack):
        require(not any(p.is_symlink() for p in directory(pack).iterdir()), "拒绝对象包链接")
    require(not any(p.is_symlink() for p in objects.iterdir()), "拒绝对象库链接")
    git(host, "init", "-q", "--template=", "--object-format=" + algorithm,
        "-b", "ccbox-stage-" + temp.name, cwd=temp)
    return objects


def commit(host, oid):
    require(OID.fullmatch(oid), "需要完整提交 ID")
    # Even read commands should not follow a source-repo include or invoke a
    # promisor remote. Resolve in the isolated object view used for checkout.
    with tempfile.TemporaryDirectory(dir=host.store) as tmp:
        objects = private_repo(host, Path(tmp), oid)
        require(not (objects / oid[:2] / oid[2:]).is_symlink(), "拒绝提交对象链接")
        info = git(host, "cat-file", "--batch-check=%(objecttype) %(objectsize)",
                   cwd=tmp, alternate=objects, data=oid.encode() + b"\n").split()
        require(len(info) == 2 and info[0] == b"commit" and int(info[1]) <= 16 * 1024 * 1024,
                "需要本仓已核验的完整提交")
        # Merely resolving an ID trusts the filename of a loose object. The
        # shared object store is writable by containers, so verify the bytes.
        body = git(host, "cat-file", "commit", oid, cwd=tmp, alternate=objects)
        digest = hashlib.new("sha1" if len(oid) == 40 else "sha256")
        digest.update(b"commit " + info[1] + b"\0")
        digest.update(body)
        require(len(body) == int(info[1]) and digest.hexdigest() == oid, "提交内容与对象 ID 不符")
    return oid


def packed(host):
    file = host.common / "packed-refs"
    if lexists(file):
        for line in read(file, 16777216).decode().splitlines():
            if line and line[0] not in "#^":
                oid, name = line.split(" ", 1)
                yield name, oid


def head(host, branch):
    """Resolve one exact local branch, never a revspec, remote, tag or symbolic alias."""
    require(not branch.startswith("refs/") or branch.startswith("refs/heads/"), "仅支持本地分支")
    ref = "refs/heads/" + clean(branch).removeprefix("refs/heads/")
    git(host, "check-ref-format", ref)
    path = control(host, ref)
    oid = git_line(path) if lexists(path) else dict(packed(host)).get(ref)
    require(oid, "本地分支不存在")
    return commit(host, oid)


def destination(host, opts):
    cfg = host.store / "roots.json"
    require(lexists(cfg), "请先在宿主为本仓配置 roots.json")
    info = cfg.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600, "roots.json 须为宿主私有 600")
    data = decode(read(cfg, 16384))
    require(set(data) == {"repoId", "default", "roots"} and data["repoId"] == host.repo
            and isinstance(data["roots"], dict) and set(data["roots"]) <= {"orca", "project"}
            and data["default"] in data["roots"], "本仓 roots.json 无效")
    layout = opts.get("--layout", data["default"])
    require(layout in data["roots"], "未配置该布局")
    raw = clean(data["roots"][layout])
    root = directory(Path(raw))
    info = root.stat()
    main = host.common.parent
    require(str(root) == raw and root != main and root not in main.parents and root != Path.home()
            and info.st_uid == os.getuid() and not info.st_mode & 0o022
            and (main in root.parents) == (layout == "project")
            and ".git" not in [p.casefold() for p in root.parts]
            and Path.home() / ".config" not in (root, *root.parents), "布局与受信任根不符")
    for path in (root, *root.parents):
        if path == main:
            break
        require(not lexists(path / ".git"), "受信任根经过其他 Git 工作树")
    name = opts["--name"]
    require(re.fullmatch(r"(?=.{1,64}\Z)\w[\w.-]*(?: [\w.-]+)*", name)
            and ".." not in name and not name.endswith("."), "需要安全的单层工作树名称")
    return root / name


def available(host, path, ref):
    # Also protect packed refs, names whose parent is a branch and prunable Git entries
    # Orca may not list. Never prune a previous registration.
    wanted = ("ref: " + ref).casefold()
    require(git_line(host.common / "HEAD").casefold() != wanted, "主树已登记该分支")
    for prefix in ("", "logs/"):
        target = control(host, prefix + ref)
        require(not lexists(target) and not lexists(str(target) + ".lock"), "分支、日志或锁已存在")
    for other, _ in packed(host):
        a, b = ref.casefold() + "/", other.casefold() + "/"
        require(not a.startswith(b) and not b.startswith(a), "分支与已有引用冲突")
    admins = host.common / "worktrees"
    if lexists(admins):
        for admin in directory(admins).iterdir():
            directory(admin)
            dot = Path(git_line(admin / "gitdir"))
            require((admin / dot).resolve() != path / ".git"
                    and git_line(admin / "HEAD").casefold() != wanted,
                    "Git 已登记该路径或分支")


def placement(host, opts):
    from worktrees import route, summary
    if opts.get("--no-parent"):
        return None, None
    if "--parent-worktree" in opts:
        return summary(host.show(host.resolve(opts["--parent-worktree"]))), None
    if "--group" in opts or lexists(host.store / "groups.json"):
        choice = route(host, opts["--name"], opts.get("--group", ""))
        if choice:
            return choice["parent"], choice["group"]
    return summary(host.show(host.tree)), None


def check_heads(host, parent):
    # Orca may still cache the old HEAD after a branch moves or disappears.
    keys = {host.tree}
    if parent:
        keys.add(parent["id"])
    for key in keys:
        row = host.rows[key]
        require(row.get("head") == head(host, row["branch"]), "Leader 或父树的分支提交与 Git 不符")


def prepare(host, opts):
    from worktrees import metadata
    require({"--name", "--branch", "--base-branch"} <= opts.keys(), "需要 --name、--branch 和 --base-branch")
    path = destination(host, opts)
    require(not lexists(path) and host.repo + "::" + str(path) not in host.all_ids, "目录或工作树已存在")
    branch, base = opts["--branch"], opts["--base-branch"]
    require(not branch.startswith("refs/") and branch != "HEAD" and len(branch.encode()) <= 240
            and re.fullmatch(r"\w[\w.-]*(?:/\w[\w.-]*)*", branch), "分支名称不安全")
    git(host, "check-ref-format", "refs/heads/" + branch)
    object_format(host, creating=True)
    available(host, path, "refs/heads/" + branch)
    oid = commit(host, base) if OID.fullmatch(base) else head(host, base)
    display = metadata(opts.get("--display-name", ""), 512)
    require(not ({display, branch, path.name} - {""}).intersection(host.labels), "工作树显示名已存在")
    parent, group = placement(host, opts)
    check_heads(host, parent)
    return dict(path=str(path), branch="refs/heads/" + branch, head=oid,
                parent=parent, group=group, display=display)


# All writes outside the private staging directory are exclusive and relative to
# pinned, no-follow directory descriptors. Even an empty target belongs to its owner.
@contextmanager
def folder(path, parent=None, create=False):
    fd = os.open("/" if parent is None else ".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=parent)
    try:
        for part in Path(path).parts:
            if part == "/":
                continue
            require(part != "..")
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def copy_new(host, source, parent, name):
    require(time.monotonic() < host.deadline, "发布工作树超时")
    mode = source.lstat().st_mode
    if stat.S_ISDIR(mode):
        os.mkdir(name, 0o700, dir_fd=parent)
        with folder(name, parent) as child:
            for item in source.iterdir():
                copy_new(host, item, child, item.name)
    elif stat.S_ISLNK(mode):
        os.symlink(os.readlink(source), name, dir_fd=parent)
    else:
        require(stat.S_ISREG(mode))
        with source.open("rb") as src:
            fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                         0o700 if mode & 0o100 else 0o600, dir_fd=parent)
            with os.fdopen(fd, "wb") as dest:
                shutil.copyfileobj(src, dest)


def pointer(host, rec):
    return "gitdir: " + str(host.common / "worktrees" / rec["admin"])


def stage(host, temp, rec):
    # Private Git creates the index, refs, logs and checkout. Only the object store
    # is shared, as a read-only alternate. Never use the project's checkout drivers.
    common = temp / ".git"
    tree = temp / "checkout"
    objects = private_repo(host, temp, rec["head"], creating=True)
    for entry in objects.iterdir():
        if re.fullmatch("[a-f0-9]{2}", entry.name):
            with os.scandir(directory(entry)) as loose:
                require(all(obj.is_file(follow_symlinks=False) for obj in loose), "拒绝链接或特殊 Git 对象")
    branch = rec["branch"][11:]
    git(host, "worktree", "add", "-q", "-b", branch, str(tree), rec["head"],
        cwd=temp, alternate=objects)
    admin = common / "worktrees/checkout"
    require(git_line(tree / ".git") == "gitdir: " + str(admin)
            and git_line(common / rec["branch"]) == rec["head"]
            and git_line(admin / "HEAD") == "ref: " + rec["branch"]
            and git_line(admin / "commondir") == "../..")
    # Copy link text, never link targets. Reject upward links too: a link that
    # leaves and re-enters "checkout" is unsafe after changing the basename.
    for item in tree.rglob("*"):
        if item.is_symlink():
            link = Path(os.readlink(item))
            require(not link.is_absolute() and ".." not in link.parts, "拒绝基点中的绝对或上级链接")
    (admin / "gitdir").write_text(rec["path"] + "/.git\n")
    (tree / ".git").write_text(pointer(host, rec) + "\n")


def publish(host, temp, rec):
    path = Path(rec["path"])
    with folder(path.parent) as root, folder(host.common) as common:
        os.mkdir(path.name, 0o700, dir_fd=root)
        with folder(path.name, root) as target:
            info = os.fstat(target)
            rec["directory"] = [info.st_dev, info.st_ino]
            for item in (temp / "checkout").iterdir():
                host.guard()
                copy_new(host, item, target, item.name)
        host.check_terminal()
        require(path == destination(host, rec["opts"]) and os.path.samestat(info, directory(path).stat()) and
                git_line(path / ".git") == pointer(host, rec))
        available(host, path, rec["branch"])
        for ref in (rec["branch"], "logs/" + rec["branch"]):
            with folder(Path(ref).parent, common, create=True) as parent:
                copy_new(host, temp / ".git" / ref, parent, Path(ref).name)
        with folder("worktrees", common, create=True) as admins:
            os.mkdir(rec["admin"], 0o700, dir_fd=admins)
            with folder(rec["admin"], admins) as admin:
                source = temp / ".git/worktrees/checkout"
                for item in source.iterdir():
                    if item.name != "gitdir":
                        copy_new(host, item, admin, item.name)
                host.guard()
                copy_new(host, source / "gitdir", admin, "gitdir")


def quota(host):
    path = host.store / "create-times.json"
    now = time.time()
    times = [t for t in decode(read(path)) if t > now - 600] if lexists(path) else []
    require(len(times) < 6, "本仓独立建树过快，600 秒内最多 6 次")
    save(path, times + [now])


def inspect_tree(host, rec, wait=False):
    from worktrees import summary
    require(rec.get("published"), "Git 发布中断。请宿主核查原目录、分支和工作树记录")
    key = host.repo + "::" + rec["path"]
    # Orca caches external discovery. Poll the inventory only on first
    # publication, never replay a creation or a metadata mutation.
    end = min(time.monotonic() + 35, host.deadline - 25)
    while True:
        host.check_terminal()
        host.refresh()
        if (key in host.all_ids or not wait or time.monotonic() + 3 >= end
                or host.repo_info.get("externalWorktreeVisibility") != "show"):
            break
        time.sleep(3)
    path = destination(host, rec["opts"])
    info = directory(path).stat()
    require(str(path) == rec["path"] and rec["directory"] == [info.st_dev, info.st_ino] and
            git_line(path / ".git") == pointer(host, rec),
            "创建目录或管理记录已变")
    require(key in host.rows, "Git 已建，Orca 尚不可见。请宿主检查外部树及来源可见性")
    row = host.show(key)
    require(row["branch"] == rec["branch"] and rec["head"] == head(host, row["branch"])
            and host.rows[key]["head"] == rec["head"]
            and rec.get("instanceId", row["instanceId"]) == row["instanceId"], "实例、分支或提交已变")
    if rec["parent"]:
        require(summary(host.show(rec["parent"]["id"])) == rec["parent"], "原定父树已变")
    check_heads(host, rec["parent"])
    return row


def pending(rec, exc):
    return dict(verified=False, operation=rec["operation"], plan=rec.get("plan"), path=rec["path"],
                branch=rec["branch"], head=rec["head"],
                reason=str(exc) if isinstance(exc, Refused) else "建树或元数据结果未确认",
                recovery="禁止重新建树。先核对 Git 与 Orca，再用 worktree create-verify --operation 复核。")


def verify(host, operation, wait=False):
    from worktrees import preview, process, summary
    require(re.fullmatch(r"[a-f0-9]{32}", operation), "建树编号错误")
    file = host.store / ("create-" + operation + ".json")
    rec = decode(read(file))
    require(rec["operation"] == operation and rec["repoId"] == host.repo)
    try:
        row = inspect_tree(host, rec, wait)
        parent = rec["parent"]["id"] if rec["parent"] else None
        if "plan" not in rec:
            # A visibility delay may precede the first metadata plan. Record it
            # before apply. No recovery path repeats either Git or a planned set.
            require(row["parentWorktreeId"] is None and row["displayNameMode"] == "automatic",
                    "发现前已有外部改动，停止自动整理")
            if rec["group"]:
                require(placement(host, rec["opts"]) == (rec["parent"], rec["group"]), "分类映射已变")
            plan = preview(host, [dict(key=row["id"], parent=parent, group=rec["group"], display=rec["display"])])
            rec.update(instanceId=row["instanceId"], plan=plan["plan"])
            save(file, rec)
            try:
                process(host, rec["plan"], "apply")
            except Refused:
                pass  # A lost receipt is not proof that the write failed.
            row = inspect_tree(host, rec)
        require(row["parentWorktreeId"] == parent and (not rec["display"] or row["displayName"] == rec["display"]),
                "请复核原计划，必要时单独整理已有树")
        require(host.labels[row["displayName"]] == {row["id"]}, "工作树显示名冲突")
        rec["verified"] = True
        save(file, rec)
        return dict(summary(row), selector=selector(row), head=rec["head"], operation=operation,
                    plan=rec["plan"], verified=True)
    except (Refused, OSError, ValueError, KeyError, TypeError) as exc:
        return pending(rec, exc)


def create(host, opts):
    opts = {k: v for k, v in opts.items() if k != "--json"}
    key = json.dumps([host.repo, host.tree, opts], sort_keys=True).encode()
    operation = hashlib.sha256(key).hexdigest()[:32]
    file = host.store / ("create-" + operation + ".json")
    if lexists(file):
        require(not decode(read(file))["verified"], "本次建树已完成，请使用 create-verify --operation " + operation)
        return verify(host, operation)
    request = prepare(host, opts)
    require(not lexists(host.common / "worktrees" / ("ccbox-" + operation)), "相同操作的 Git 工作树记录已存在")
    quota(host)
    rec = dict(request, repoId=host.repo, opts=opts, operation=operation, leader=host.handle,
               createdAt=time.time(), admin="ccbox-" + operation, verified=False)
    with tempfile.TemporaryDirectory(dir=host.store) as tmp:
        temp = Path(tmp)
        stage(host, temp, rec)
        host.refresh()
        require(prepare(host, opts) == request, "准备期间基点、目录或父树已变")
        host.check_terminal()
        save(file, rec)
        try:
            publish(host, temp, rec)
            rec["published"] = True
            save(file, rec)
        except (Refused, OSError, ValueError) as exc:
            return pending(rec, exc)
    return verify(host, operation, wait=True)
