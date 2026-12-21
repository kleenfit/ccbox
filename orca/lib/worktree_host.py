"""Local Orca host adapter. Never use request data as a filesystem path or CLI fragment."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
from urllib.parse import quote


class Refused(Exception):
    pass


class NoEffects(Refused):
    """Explicit native assertion tied to this invocation. Never sufficient on its own."""
    def __init__(self, request, rpc, code, data):
        super().__init__("原生请求明确拒绝，须复核原请求及派发")
        self.request, self.rpc, self.code, self.data = request, rpc, code, data


def require(condition, message="身份或元数据不明确"):
    if not condition:
        raise Refused(message)


def unique(pairs):
    result = {}
    for k, v in pairs:
        require(k not in result, "JSON 键重复")
        result[k] = v
    return result


def decode(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique)


def read(path, size=1048576):
    require(stat.S_ISREG(path.lstat().st_mode), "拒绝链接或特殊文件")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        data = stream.read(size + 1)
    require(len(data) <= size, "数据过长")
    return data


def save(path, value):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(json.dumps(value, ensure_ascii=False).encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def token(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}", value))
    return value


def clean(value):
    require(isinstance(value, str) and value.strip() == value and value
            and not re.search(r"[\x00-\x1f\x7f-\x9f]", value))
    return value


def git_line(path):
    return clean(read(path, 8192).decode().removesuffix("\n"))


def directory(path):
    require(path.is_absolute() and path.resolve(strict=True) == path and path.is_dir(),
            "目录不是物理路径")
    return path


def git_member(common, path, branch, head):
    # Only follow a linked checkout's pointer into the already trusted worktrees directory.
    root = directory(Path(clean(path)))
    require(str(root) == path, "工作树路径不规范")
    dot = root / ".git"
    admin = common
    if dot != common:
        pointer = git_line(dot)
        require(pointer.startswith("gitdir: "))
        raw = root / pointer[8:]
        admin = Path(os.path.normpath(raw))
        require(admin.parent == common / "worktrees", "工作树不属于本仓")
        directory(admin)
        require(not os.path.lexists(admin / "locked"), "Git 工作树已锁定")
        require(raw.resolve(strict=True) == admin, "工作树指针包含重定向")
        for name, expected in (("commondir", common), ("gitdir", dot)):
            raw = admin / git_line(admin / name)
            require(os.path.normpath(raw) == str(expected) and raw.resolve(strict=True) == expected,
                    "Git 双向指针不符")
    actual = git_line(admin / "HEAD")
    if not branch:
        require(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", actual) and actual == head,
                "无法核对 detached HEAD")
        return "readOnly"
    require(clean(branch).startswith("refs/heads/") and actual == "ref: " + branch,
            "分支与 Git 工作树不一致")
    return "manageable"


def local_scope(source):
    # Orca 1.4.310 serializes worktree effects as JSON strings, dispatches as objects.
    scope = source["hostScope"]
    if isinstance(scope, str):
        scope = decode(scope.encode())
    require(scope == {"kind": "local", "hostId": "local"}, "派发不属于本地环境")


def snapshot(row):
    return {k: row[k] for k in ("id", "instanceId", "path", "branch", "displayName",
                                "displayNameMode", "comment", "parentWorktreeId")}


def selector(row):
    return "identity:wt2:local:" + quote(clean(row["instanceId"]), safe="")


class Host:
    def __init__(self, priv, project, runtime, instance, tree, timeout, lazy=False):
        self.priv = Path(priv)
        self.project = project
        self.runtime = clean(runtime)
        self.instance = clean(instance)
        self.tree = tree
        self.repo = token(tree.partition("::")[0])
        self.handle = token(os.environ["ORCA_TERMINAL_HANDLE"])
        require(self.handle.startswith("term_"), "只支持本地终端")
        self.bin = os.environ["CCBOX_ORCA_BIN"]
        self.common = directory(Path(os.environ["CCBOX_ORCA_COMMON"]))
        require(self.common.name == ".git" and tree == self.repo + "::" + project)
        self.key = hashlib.sha256(str(self.common).encode()).hexdigest()
        self.env = os.environ.copy()
        for key in ("ORCA_ENVIRONMENT", "ORCA_PAIRING_CODE", "ORCA_REMOTE_PAIRING",
                    "ORCA_CLI_CWD", "ORCA_CLI_COMMAND", "ORCA_CLI_HANDOFF"):
            self.env.pop(key, None)
        self.env.update(LC_ALL="en_US.UTF-8", PWD=project)
        self.deadline = time.monotonic() + timeout
        self.bridge = os.getppid()
        self.check_terminal()
        self.lock_repo()
        self.rows = None
        if not lazy:
            self.refresh()

    def guard(self):
        lead = self.priv / "lead"
        require(os.getppid() == self.bridge and self.bridge > 1 and lead.is_file()
                and not lead.is_symlink(), "桥已退出或领导任命已撤销")

    def call(self, *args):
        self.guard()
        remaining = self.deadline - time.monotonic()
        require(remaining > 0, "操作超时，先复核计划")
        try:
            run = subprocess.run([self.bin, *args, "--environment", "local", "--json"],
                                 cwd=self.project, env=self.env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 timeout=min(12, remaining))
            if (run.returncode == 1 and args[:2] in (("orchestration","worker-start"),
                    ("orchestration","task-create"),("orchestration","send"),
                    ("orchestration","deny"),("orchestration","worker-abandon")) and args.count("--retry-request") == 1):
                reply = decode(run.stdout)
                if reply["ok"] is False and "result" not in reply and reply["_meta"]["runtimeId"] == self.runtime:
                    error = reply["error"]
                    detail = error.get("data") if isinstance(error,dict) else None
                    key = token(args[args.index("--retry-request")+1])
                    if (isinstance(detail,dict) and detail.get("effectsApplied") is False
                            and all(detail.get(k,key)==key for k in ("requestId","orchestrationRequestId"))
                            and not detail.get("effects") and not detail.get("residualResources")):
                        self.guard()
                        raise NoEffects(key, token(reply["id"]), token(error["code"]), detail)
            require(run.returncode == 0, "Orca 未确认 " + " ".join(args[:2]))
            data = decode(run.stdout)
            require(data["ok"] is True and data["_meta"]["runtimeId"] == self.runtime,
                    "Orca 运行时变更")
            self.guard()
            return data["result"]
        except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.TimeoutExpired) as exc:
            raise Refused("Orca 查询或回执异常") from exc

    def check_terminal(self):
        t = self.call("terminal", "show", "--terminal", self.handle)["terminal"]
        require(t["handle"] == self.handle and t["connected"] is True and t["orphaned"] is False
                and t["executionHostId"] == "local" and t["worktreeId"] == self.tree
                and t["worktreePath"] == self.project
                and clean(t["ptyId"]) + ":" + token(t["incarnationId"]) == self.instance,
                "本地终端与启动记录不符")

    def lock_repo(self):
        # .config is outside ccbox's allowed mounts. Never put plans in a writable checkout.
        path = directory(Path.home())
        for part in (".config", "ccbox", "worktrees", self.key):
            path /= part
            path.mkdir(mode=0o700, exist_ok=True)
            directory(path)
            info = path.stat()
            require(info.st_uid == os.getuid() and not info.st_mode & 0o022, "宿主配置权限不安全")
        require(not info.st_mode & 0o077, "仓库计划目录必须为私有")
        self.store = path
        self.lock = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused("本仓正在整理、建树或派发，请先复核") from exc

    def validate(self, row):
        require(row["repoId"] == self.repo and row["hostId"] == "local"
                and row.get("environment", {"id": "local"})["id"] == "local"
                and row["id"] == self.repo + "::" + clean(row["path"])
                and row.get("executionHostId", "local") == "local"
                and all(row.get(k) is None for k in ("crossStoreLineage", "crossStoreParent",
                                                      "connectionId", "wslDistro", "runtimeOwnerEnvironmentId"))
                and not any(row.get(k) for k in ("isBare", "prunable", "removing", "removalRecorded",
                                                  "isArchived", "isRemoving", "locked", "isLocked",
                                                  "taskFolderId", "ephemeralVmCheckoutMode")),
                "拒绝跨仓、跨环境或不可验证的工作树")
        identity = row["identity"]
        require(identity["executionHostId"] == "local" and identity["instanceId"] == row["instanceId"]
                and "identity:" + identity["key"] == selector(row), "工作树实例不明")
        require(row["displayNameMode"] in ("fixed", "automatic")
                and isinstance(row["displayName"], str) and isinstance(row["comment"], str))
        parent = row["parentWorktreeId"]
        if parent is None:
            require(row["lineage"] is None)
        else:
            line = row["lineage"]
            require(line["worktreeId"] == row["id"] and line["worktreeInstanceId"] == row["instanceId"]
                    and line["parentWorktreeId"] == parent and parent.startswith(self.repo + "::/"),
                    "原父树不属于本仓或实例不明")
        # show may carry both the legacy and the generalized form of the SAME edge.
        edge = row.get("workspaceLineage")
        if edge is not None:
            require(parent and edge["childWorkspaceKey"] == "worktree:" + row["id"]
                    and edge["childInstanceId"] == row["instanceId"]
                    and edge["parentWorkspaceKey"] == "worktree:" + parent
                    and edge["parentInstanceId"] == row["lineage"]["parentWorktreeInstanceId"],
                    "拒绝文件夹或不一致的工作树关系")
        require(type(row["isMainWorktree"]) is bool
                and row["isMainWorktree"] == (row["path"] == str(self.common.parent)))
        require(isinstance(row["branch"], str))
        if row.get("git") is not None:
            require(all(row["git"][k] == row[k] for k in ("path", "head", "branch", "isBare", "isMainWorktree")),
                    "Git 记录和工作树信息不一致")
        return git_member(self.common, row["path"], row["branch"], row.get("head"))

    def refresh(self):
        repo = self.call("repo", "show", "--repo", "id:" + self.repo)["repo"]
        require(repo["id"] == self.repo and repo["path"] == str(self.common.parent)
                and repo.get("kind", "git") == "git" and repo.get("connectionId") is None
                and repo.get("executionHostId", "local") == "local" and not repo.get("wslDistro"),
                "宿主仓库与终端不符")
        self.repo_info = repo
        result = self.call("worktree", "list", "--repo", "id:" + self.repo, "--limit", "10000")
        rows = result["worktrees"]
        scope = result["hostScope"]
        require(result["truncated"] is False and len(rows) == result["totalCount"]
                and scope["hostIds"] == ["local"] and not scope["omittedHostIds"], "清单不完整")
        self.rows = {}
        self.selectors = {}
        self.all_ids = set()
        self.labels = {}
        self.unverified = 0
        self.readonly = []
        checkouts, identities = set(), set()
        for row in rows:
            # A mixed or ambiguous result set cannot establish the scope of a query.
            key = clean(row["id"])
            require(row["repoId"] == self.repo and row["hostId"] == "local"
                    and key == self.repo + "::" + clean(row["path"])
                    and key not in self.all_ids, "清单跨仓、跨环境或地址重复")
            self.all_ids.add(key)
            if isinstance(row.get("instanceId"), str) and row["instanceId"]:
                require(row["instanceId"] not in identities, "工作树实例重复")
                identities.add(row["instanceId"])
            if isinstance(row.get("displayName"), str):
                self.labels.setdefault(row["displayName"], set()).add(key)
            try:
                access = self.validate(row)
                info = os.stat(row["path"])
            except (Refused, KeyError, TypeError, AttributeError, OSError, ValueError, RuntimeError):
                # Untrusted rows never yield a selector or filesystem metadata.
                self.unverified += 1
                continue
            checkout = (info.st_dev, info.st_ino)
            require(checkout not in checkouts, "工作树目录歧义")
            checkouts.add(checkout)
            if access == "readOnly":
                self.readonly.append(dict(id=key, path=row["path"], access="readOnly", reason="detached HEAD"))
                continue
            self.rows[key] = row
            self.selectors[selector(row)] = key
        self.shown = set()
        actor = self.show(self.tree)
        if hasattr(self, "actor"):
            require(actor["instanceId"] == self.actor["instanceId"], "操作者的工作树实例已变")
        self.actor = actor

    def ancestry(self, key, updates):
        path = set()
        while key is not None:
            require(key in self.rows, "涉及的树或祖先只读、不可验证或不在本仓")
            require(key not in path, "父子关系会形成循环")
            path.add(key)
            yield key
            row = self.rows[key]
            parent = updates.get(key, row["parentWorktreeId"])
            if parent and parent == row["parentWorktreeId"]:
                require(parent in self.rows and self.rows[parent]["instanceId"] ==
                        row["lineage"]["parentWorktreeInstanceId"], "父树缺失或已替换")
            key = parent

    def acyclic(self, updates):
        for key in updates:
            for ancestor in self.ancestry(key, updates):
                self.show(ancestor)

    def resolve(self, value):
        if self.rows is None:
            self.refresh()
        if value in self.selectors:
            return self.selectors[value]
        key = value.removeprefix("id:")
        require(key in self.rows, "仅接受本仓清单中的完整 ID 或实例选择器")
        return key

    def show(self, key, fresh=False):
        for ancestor in self.ancestry(key, {}):
            if ancestor != key:
                self._show(ancestor)
        return self._show(key, fresh)

    def _show(self, key, fresh=False):
        row = self.rows[key]
        if not fresh and key in self.shown:
            return snapshot(row)
        result = self.call("worktree", "show", "--worktree", selector(row))
        actual = result["worktree"]
        require(self.validate(actual) == "manageable", "只读工作树")
        require(actual["id"] == key and actual["instanceId"] == row["instanceId"]
                and actual["environment"]["id"] == actual["address"]["environment"] == "local"
                and actual["address"]["worktree"] == selector(actual) and not actual.get("addressUnavailable")
                and not result.get("botOwned") and not actual.get("botOwner"),
                "工作树地址、实例或所有者不符")
        parent = actual["parentWorktreeId"]
        source = actual["parent"]
        if parent is None:
            require(source is None)
        else:
            require(source["state"] == "known" and source["environment"]["id"] == "local"
                    and source["selector"] == "id:" + parent and parent in self.rows
                    and self.rows[parent]["instanceId"] == actual["lineage"]["parentWorktreeInstanceId"],
                    "无法验证父树")
        if not fresh:
            require(snapshot(actual) == snapshot(row) and actual.get("head") == row.get("head"),
                    "读取期间工作树已变更")
            self.rows[key] = actual
            self.shown.add(key)
        return snapshot(actual)

    def write(self, before, after):
        args = ["worktree", "set", "--worktree", selector(before)]
        if before["displayName"] != after["displayName"] or before["displayNameMode"] != after["displayNameMode"]:
            args += ["--display-name", after["displayName"] if after["displayNameMode"] == "fixed" else ""]
        if before["comment"] != after["comment"]:
            args += ["--comment", after["comment"]]
        parent = after["parentWorktreeId"]
        if parent != before["parentWorktreeId"]:
            args += ["--parent-worktree", selector(self.rows[parent])] if parent else ["--no-parent"]
        self.check_terminal()
        self.call(*args)

    def started(self, receipt):
        require(receipt["ok"] is True and receipt.get("_meta", {}).get("runtimeId", self.runtime) == self.runtime)
        result = receipt["result"]
        require(result["state"] == "ready", "派发尚未 ready")
        if "effects" in result:
            require(receipt["_meta"]["runtimeId"] == self.runtime)
            effects = [x for x in result["effects"] if x.get("kind") == "worktree"]
            require(len(effects) == 1 and effects[0]["action"] == "created_child")
            local_scope(effects[0])
            key = effects[0]["id"]
        else:
            key = result["workspace"]
        dispatch = token(result["dispatchId"])
        info = self.call("orchestration", "worker-show", "--dispatch", dispatch, "--full")
        run_id = token(info["dispatch"]["runId"])
        effects = [e for e in info["worker"]["effects"] if e.get("kind") == "worktree"]
        require(len(effects) == 1 and effects[0]["id"] == key and effects[0]["action"] == "created_child")
        for source in (info["dispatch"], effects[0]):
            local_scope(source)
        require(info["dispatch"]["id"] == info["worker"]["dispatchId"] == dispatch
                and info["dispatch"]["taskId"] == token(result["taskId"]) and not info.get("coordinatedFrom")
                and info["worker"]["worktreeId"] == key and not info.get("handedOnTo")
                and not info.get("server") and result.get("runId", run_id) == run_id,
                "新树与派发回执不符")
        run = self.call("orchestration", "run-show", "--id", run_id, "--full")["run"]
        require(run["id"] == run_id and run["coordinator_handle"] == self.handle, "不是本终端的派发")
        return key
