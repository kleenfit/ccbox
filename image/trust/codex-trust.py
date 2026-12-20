#!/usr/bin/env python3
# ccbox：往容器里 Codex 的 config.toml 补上「信任当前项目」的记录。由 dev-init.sh 在启动 Codex 前调用。
#
# 为什么：Codex 的界面每进一个没记录过的仓库，都会先停在「Trust this folder?」上等人按回车，
# 关掉沙箱和审批的参数也跳不过去；Orca 派的活就会卡在那里。它问的是「要不要加载这个项目自带的
# Codex 设置」，在容器里答是或否都不改变它够得着什么，所以替你记成信任。
#
# 记的内容和 Codex 自己按回车之后写的一样（0.177.4 实测）：
#   [projects."<仓库根目录>"]      worktree 记的是主仓库的根，不是 worktree 自己
#   trust_level = "trusted"
# 已经有记录的项目不动，包括你明确记成 untrusted 的。
import fcntl
import json
import os
import subprocess
import sys
import tomllib


def git(*args):
    try:
        r = subprocess.run(["git", *args], capture_output=True, text=True, timeout=10)
    except Exception:
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def wanted_paths():
    paths = []
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir")
    if common and os.path.basename(common) == ".git":
        paths.append(os.path.dirname(common))  # 主仓库的根：Codex 认的是这个
    top = git("rev-parse", "--show-toplevel")
    if top:
        paths.append(top)
    paths.append(os.getcwd())  # 不是 git 仓库时，认的是当前目录
    out = []
    for p in paths:
        if p and os.path.isabs(p) and p not in out:
            out.append(p)
    return out


def main():
    cfg = sys.argv[1]
    # 几个容器可能同时启动（Orca 一次派几个活），共用同一个配置卷：排队写，免得写出两段重复的记录
    with open(os.path.join(os.path.dirname(cfg), ".ccbox-trust.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(cfg, "r", encoding="utf-8") as f:
                text = f.read()
        except FileNotFoundError:
            text = ""
        try:
            data = tomllib.loads(text)
        except Exception as e:
            print(f"ccbox: {cfg} 解析不了（{e}），没有补信任记录", file=sys.stderr)
            return
        projects = data.get("projects", {})
        if not isinstance(projects, dict):
            return
        add = "".join(
            f'\n[projects.{json.dumps(p, ensure_ascii=False)}]\ntrust_level = "trusted"\n'
            for p in wanted_paths()
            if p not in projects
        )
        if not add:
            return
        if text and not text.endswith("\n"):
            add = "\n" + add
        try:
            tomllib.loads(text + add)  # 加上去之后还得是合法的 TOML，否则 Codex 会起不来
        except Exception:
            print(f"ccbox: 没法往 {cfg} 里补信任记录（现有写法不兼容），Codex 可能会问是否信任这个目录", file=sys.stderr)
            return
        with open(cfg, "a", encoding="utf-8") as f:
            f.write(add)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # 这一步出什么问题都不该拦着 Codex 启动
        print(f"ccbox: 补信任记录时出错（{e}）", file=sys.stderr)
