#!/usr/bin/env python3
"""在已有的 macOS Orca 安装中切换整个 ccbox 工作树。默认只检查。"""
import argparse
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orca/lib"))
try:
    import org_state as team
finally:
    sys.path.pop(0)


class Refused(Exception):
    pass


class Unavailable(Refused):
    """No trustworthy full registry. Distinct from an outstanding dependency."""


_REGISTRY_ERRORS = (team.Refused, OSError, KeyError, TypeError, AttributeError, ValueError, RuntimeError)
_UNAVAILABLE = "组织登记缺失或不可核实，请核对宿主用户、HOME 和原登记，禁止切换版本"


def owner_home():
    """Reject ambiguous HOME before Git or the registry can use a login default."""
    try:
        return team.directory(Path(os.environ.get("HOME", "")))
    except _REGISTRY_ERRORS as exc:
        raise Unavailable(_UNAVAILABLE) from exc


def require(ok, why):
    if not ok:
        raise Refused(why)


def git(directory, *args):
    return subprocess.check_output(
        ["/usr/bin/git", "--no-optional-locks", "-C", directory, *args],
        env={"PATH": "/usr/bin:/bin", "HOME": str(owner_home())}, text=True,
    ).strip()


def checkout(directory):
    """Require a complete, clean checkout. Never reset files or move a branch."""
    require(Path(git(directory, "rev-parse", "--show-toplevel")).resolve() == directory,
            "需要独立的 Git 工作树根目录")
    require(not git(directory, "status", "--porcelain", "--untracked-files=normal"),
            f"工作树有改动，保留现场并中止 {directory}")
    for name in ("ccbox", "orca/bridge", "orca/shim"):
        f = directory / name
        require(f.is_file() and not f.is_symlink() and os.access(f, os.X_OK), f"入口不可执行 {f}")
        subprocess.run(["/bin/bash", "-n", f], check=True, env={"PATH": "/usr/bin:/bin"})
    common = (directory / git(directory, "rev-parse", "--git-common-dir")).resolve()
    return common, git(directory, "rev-parse", "HEAD")


def inspect(link, previous, candidate, revision):
    require(link.name == "ccbox" and link.is_symlink(), "只切换名为 ccbox 的已有软链接")
    require(link.resolve(strict=True) == previous / "ccbox", "入口指向已变化")
    require(previous != candidate, "新旧目录必须不同")
    repo, before = checkout(previous)
    other, after = checkout(candidate)
    require(repo == other, "新旧目录必须来自同一仓库")
    require(after == revision, "候选版本不等于验收的完整提交 ID")
    return dict(link=str(link), previous=str(previous), before=before, candidate=str(candidate), after=after)


@contextmanager
def lock(link, apply):
    if not apply:
        yield
        return
    guard = link.with_name(".ccbox-switch.lock")
    guard.mkdir(mode=0o700)
    try:
        yield
    finally:
        guard.rmdir()


def replace_link(link, expected, destination):
    """Use a same-filesystem rename. Never open or change the linked executable."""
    with tempfile.TemporaryDirectory(dir=link.parent, prefix=".ccbox-switch-") as tmp:
        staged = Path(tmp) / "ccbox"
        staged.symlink_to(destination / "ccbox")
        require(staged.resolve(strict=True) == destination / "ccbox", "候选入口核对失败")
        require(link.is_symlink() and link.resolve(strict=True) == expected / "ccbox",
                "入口已有其他修改")
        os.replace(staged, link)


def verify_sample(candidate, run):
    subprocess.run(["/usr/bin/python3", "-I", candidate / "tests/verify-mac.py",
                    candidate / "tests", "--run", run], check=True)


def drained(state):
    """Only a complete persisted snapshot can authorize an exchange."""
    try:
        team.require(isinstance(state, dict) and "_absent" not in state
                     and type(state["schema"]) is int and state["schema"] == 1
                     and type(state["version"]) is int and state["version"] >= 0
                     and isinstance(state["profiles"], dict) and isinstance(state["sessions"], dict)
                     and isinstance(state["starts"], dict) and isinstance(state.get("reviews", []), list))
        team.validate_defaults(state["defaults"])
        for sid, row in state["sessions"].items():
            team.require(sid and row["id"] == sid and row["status"] in ("active", "closing", "lost", "closed"))
            if row.get("inheritedMail"):
                team.require(isinstance(row["inheritedMail"], str) and isinstance(row["runtime"], str))
        dependencies(state)
    except _REGISTRY_ERRORS as exc:
        raise Unavailable(_UNAVAILABLE) from exc


def dependencies(state):
    """Shared outstanding-work rules. A diagnostic projection cannot authorize a switch."""
    sessions, starts = state["sessions"], state["starts"]
    require(isinstance(sessions, dict) and isinstance(starts, dict), "组织登记不完整")
    require(all(op["state"] in ("started", "retired") for op in starts.values()),
            "存在未结启动票据，请从原版本核对 lead requests")
    # A completed request can leave the review open (including a return).
    # Legacy approvals have a marker, but no decision digest or departure.
    reviews = state.get("reviews", [])
    require(isinstance(reviews, list), "审核登记不完整")
    for pin in reviews:
        require(isinstance(pin, dict) and "pending" not in pin
                and isinstance(pin.get("approved"), str) and pin["approved"].strip(),
                "存在未结审核或审核请求，请用原版本复核交付与验收")
    for sid, row in sessions.items():
        require(row["id"] == sid and row["status"] in ("lost", "closed")
                and row.get("manager") is None,
                "仍有在职、关闭中或归属不明的会话，不能混用不同版本的桥")
        recovery = row.get("recovery") or {}
        require("stopPlan" not in row and "stopFence" not in row
                and not any(row.get(k) for k in ("busy", "continuing", "transfer", "pending"))
                and not recovery.get("attached") and not (recovery.get("claim") and not recovery.get("resumedBy")),
                "仍有冻结或在途操作，请用原版本复核原请求，禁止重发")
        # The job itself is evidence even when the legacy bridge wrote lost
        # without a departure snapshot. Never manufacture the missing epoch.
        if "job" in row:
            require(isinstance(row["job"], dict) and row["job"].get("state") in ("accepted", "terminated"),
                    "离线独立任务仍未结，请先在原版本按 SID 核实交付与任务状态")
        # A dormant legacy row without either field is still unknown. Retain
        # it byte-for-byte. Never infer an exit from the absence of a writer.
        if (row.get("native") or row.get("custody")) and ("departure" in row or "lastCloseout" in row):
            dispatch = (row.get("custody") or {}).get("dispatch")
            closed = row.get("lastCloseout") or {}
            operation = closed.get("operation")
            require(dispatch and closed.get("dispatch") == dispatch
                    and operation in ("worker-stop", "worker-release", "release-check")
                    and (closed.get("release") == "released" or
                         (operation == "worker-stop" and closed.get("release") == "not_requested"))
                    and type(closed.get("receiptConfirmed")) is bool,
                    "离线原生派发尚未结清，请用原版本核实收尾记录")


@contextmanager
def registry_snapshot():
    """Pin the original store across lock acquisition, reading and the sample gap."""
    def identity():
        root = team.store()
        team.require(root == home / ".config/ccbox/team")
        directory = root.stat()
        entry = (root / "registry.json").lstat()
        team.require(stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1 and entry.st_uid == os.getuid())
        return (root, directory.st_dev, directory.st_ino, entry.st_dev, entry.st_ino,
                entry.st_ctime_ns, entry.st_mtime_ns)

    home = owner_home()
    with ExitStack() as stack:
        try:
            stack.enter_context(team.read_window())
            before = identity()
            state = stack.enter_context(team.locked())
            team.require(identity() == before)
        except _REGISTRY_ERRORS as exc:
            raise Unavailable(_UNAVAILABLE) from exc
        yield state, before


@contextmanager
def transition():
    # Keep the shared lock through the exchange. Compare physical identity
    # as well as content across the unlocked sample check.
    with registry_snapshot() as (state, identity):
        drained(state)
        yield state, identity


def deploy(link, previous, candidate, revision, run, record, apply):
    with lock(link, apply):
        info = inspect(link, previous, candidate, revision)
        with transition() as before:
            require(not os.path.lexists(record), "回滚记录已存在，拒绝覆盖")
        verify_sample(candidate, run)
        if apply:
            require(inspect(link, previous, candidate, revision) == info, "检查期间版本发生变化")
        with transition() as current:
            require(current == before, "检查期间组织登记发生变化，禁止切换版本")
            if apply:
                with record.open("x", encoding="utf-8") as f:
                    json.dump(info, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                replace_link(link, previous, candidate)


def rollback(link, candidate, record, apply):
    """False means already at the previous checkout, without testing readiness."""
    with lock(link, apply):
        require(record.is_file() and not record.is_symlink(), "需要本次部署的回滚记录")
        info = json.loads(record.read_text(encoding="utf-8"))
        require(isinstance(info, dict) and info.get("link") == str(link)
                and info.get("candidate") == str(candidate), "回滚记录与入口或发布目录不符")
        previous = Path(info["previous"]).resolve(strict=True)
        require(link.is_symlink(), "入口不再是软链接")
        if link.resolve(strict=True) == previous / "ccbox":
            # Also covers an interruption between fsync(record) and replace_link.
            require(inspect(link, previous, candidate, info["after"]) == info, "回滚记录或版本已变化")
            return False
        state = inspect(link, candidate, previous, info["before"])
        require(state["before"] == info["after"], "已发布的版本发生变化")
        with transition():
            if apply:
                replace_link(link, candidate, previous)
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--link", type=Path, required=True)
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--apply", action="store_true", help="执行切换，默认只检查")
    modes = parser.add_subparsers(dest="action", required=True)
    publish = modes.add_parser("deploy")
    publish.add_argument("--previous", type=Path, required=True)
    publish.add_argument("--revision", required=True)
    publish.add_argument("--run", required=True)
    modes.add_parser("rollback")
    args = parser.parse_args()
    link = args.link.parent.resolve(strict=True) / args.link.name
    os.umask(0o077)
    if args.action == "deploy":
        deploy(link, args.previous.resolve(strict=True), ROOT, args.revision,
               args.run, args.record, args.apply)
    elif not rollback(link, ROOT, args.record, args.apply):
        print("入口已指向原版本，无需换链。未执行组织排空门禁，不能据此放行。")
        print(f"当前入口指向 {link.resolve(strict=True)}")
        return
    print("已核对入口。" if args.apply else "预检通过，入口未修改。")
    print(f"当前入口指向 {link.resolve(strict=True)}")


if __name__ == "__main__":
    try:
        main()
    except (Refused, OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"ccbox: 操作中止，请核对入口及回滚记录。{exc}")
