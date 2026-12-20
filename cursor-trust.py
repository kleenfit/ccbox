#!/usr/bin/env python3
# ccbox：替容器里的 Cursor CLI（cursor-agent）把当前项目记成「已信任」。由 dev-init.sh 在启动它之前调用。
#
# 为什么：cursor-agent 每进一个没记录过的目录，都会先停下来问要不要信任它，没人回答就卡住；
# Orca 派的活会被这个提示挡在外面。它问的是「要不要加载这个项目自带的设置」，在容器里
# 答是或否都不改变它够得着什么，所以替你记成信任。
#
# 记法和 Orca 自己在 Mac 上替 Cursor 预先记信任的做法一样（Orca 源码 agent-trust-presets.ts）：
#   ~/.cursor/projects/<目录名>/.workspace-trusted
#   内容是 {"trustedAt": "<时间>", "workspacePath": "<路径>"}
# <目录名> 是把路径里每一段不是英文字母和数字的字符换成一个 -，再去掉两头的 -。
# 已经有这个文件就不动。
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile


def git_top():
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10
        )
    except Exception:
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def slug(path):
    return re.sub(r"[^a-zA-Z0-9]+", "-", path).strip("-")


def wanted_paths():
    cwd = os.getcwd()
    out = []
    for p in (os.path.realpath(cwd), cwd, git_top()):
        if p and os.path.isabs(p) and p not in out:
            out.append(p)
    return out


def main():
    home = sys.argv[1]  # ~/.cursor
    for path in wanted_paths():
        name = slug(path)
        if not name:
            continue
        folder = os.path.join(home, "projects", name)
        marker = os.path.join(folder, ".workspace-trusted")
        if os.path.lexists(marker):
            continue
        os.makedirs(folder, exist_ok=True)
        now = datetime.datetime.now(datetime.timezone.utc)
        payload = {
            "trustedAt": now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z",
            "workspacePath": path,
        }
        # 先写临时文件再改名；几个容器同时启动也只会留下一份完整的
        fd, tmp = tempfile.mkstemp(prefix=".workspace-trusted.", suffix=".ccbox-tmp", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp, marker)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # 这一步出什么问题都不该拦着 cursor-agent 启动
        print(f"ccbox: 记信任时出错（{e}），Cursor 可能会问是否信任这个目录", file=sys.stderr)
