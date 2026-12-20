#!/usr/bin/env python3
# ccbox：替容器里的 Claude Code 记下「信任当前目录」。由 dev-init.sh 在启动 claude 之前调用。
#
# 为什么：CC 第一次进一个没被信任过的目录，会先停在「Quick safety check: … trust this folder?」上，
# 而且光标默认停在「No, exit」。--dangerously-skip-permissions 只管工具调用的审批，管不了这个提示
# （2.1.347 实测：新建的 git 主仓库、普通文件夹都会问）。Orca 派的活、无人值守的会话就卡在这里，
# Orca 替你按的那下回车还会选中 No 让 CC 退出。
#
# 记什么：$CLAUDE_CONFIG_DIR/.claude.json 里 projects["<当前目录>"].hasTrustDialogAccepted = true，
# 和你在提示上选 Yes 之后 CC 自己写的一模一样（实测）。
#
# 范围只有当前目录：它就是 ccbox 在 Mac 上选定、可写挂进来的项目目录（docker run -w），容器里改不了。
# 不按 git 往上找仓库根、不记父目录：实测 worktree、仓库子目录只要记它自己就不再问；
# 记父目录则会让父目录下所有非 git 文件夹都算信任过。家目录和根目录一律不记。
#
# 不记的情况：
#   CCBOX_NET=strict          strict 模式是给不可信内容用的，信任与否留给你在提示上决定
#   CCBOX_CLAUDE_TRUST=0      你在 Mac 上关掉了这项（ccbox 只在你设了 0 时才把它传进来）
#   .claude.json 还不存在     还没登录过，由 CC 自己建；不替它建
#   .claude.json 解析不了     原样不动，只打一行提示
#
# 已有的 false 会改成 true：CC 选 No 时什么也不记（实测），false 只是「还没信任过」的默认值。
#
# 并发：几个容器共用同一个配置卷，CC 自己写 .claude.json 时先 mkdir 一个 .claude.json.lock 目录当锁，
# 写临时文件再整个换掉（实测）。这里用同一把锁、同样的写法；等不到锁就放弃（顶多这次再问一遍），
# 从不抢别人的锁。
import json
import os
import sys
import tempfile
import time

LOCK_WAIT = 5.0   # 最多等几秒拿锁


def say(msg):
    print(f"ccbox: {msg}", file=sys.stderr)


def main():
    if os.environ.get("CCBOX_NET") == "strict":
        return
    if os.environ.get("CCBOX_CLAUDE_TRUST", "1").strip().lower() in ("0", "off", "no", "false"):
        return
    cfg_dir = sys.argv[1]
    path = os.path.join(cfg_dir, ".claude.json")
    lock = path + ".lock"

    cwd = os.getcwd()
    home = os.path.realpath(os.path.expanduser("~"))
    if not os.path.isabs(cwd) or os.path.realpath(cwd) in ("/", home):
        return
    if not os.path.exists(path):
        return

    deadline = time.monotonic() + LOCK_WAIT
    while True:
        try:
            os.mkdir(lock)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                say("配置文件正被别的会话占用，这次没有预先记下信任；CC 可能会问一次是否信任这个目录")
                return
            time.sleep(0.05)
    try:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except Exception as e:
            say(f"{path} 解析不了（{e}），没有预先记下信任")
            return
        if not isinstance(data, dict):
            return
        projects = data.get("projects")
        if projects is None:
            projects = data["projects"] = {}
        if not isinstance(projects, dict):
            return
        entry = projects.get(cwd)
        if isinstance(entry, dict) and entry.get("hasTrustDialogAccepted") is True:
            return
        if entry is None:
            projects[cwd] = {"hasTrustDialogAccepted": True}
        elif isinstance(entry, dict):
            entry["hasTrustDialogAccepted"] = True
        else:
            return
        st = os.stat(path)
        fd, tmp = tempfile.mkstemp(dir=cfg_dir, prefix=".claude.json.ccbox.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.write("\n")
            os.chmod(tmp, st.st_mode & 0o777)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    finally:
        try:
            os.rmdir(lock)
        except OSError:
            pass


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # 这一步出什么问题都不该拦着 CC 启动
        say(f"预先记下信任时出错（{e}）")
