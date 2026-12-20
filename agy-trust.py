#!/usr/bin/env python3
# ccbox：往容器里 agy（Antigravity CLI）的 settings.json 补上「信任当前项目」的记录。
# 由 dev-init.sh 在启动 agy 前调用。
#
# 为什么：agy 每进一个没记录过的目录，都会先停下来问要不要信任它，没人回答就卡住；
# Orca 派的活会被这个提示挡在外面。它问的是「要不要加载这个项目自带的设置」，在容器里
# 答是或否都不改变它够得着什么，所以替你记成信任。
#
# 记的内容和 agy 自己在提示上选「信任」之后写的一样：
#   ~/.gemini/antigravity-cli/settings.json 里的 "trustedWorkspaces": ["<目录>", ...]
# agy 只认一模一样的路径，父目录记过不算数，所以每个 worktree 都要各记一次。
# （Orca 自己也会在启动 agy 之前这样记，但它记的是 Mac 上的那一份设置，容器里用不上。）
# 这个文件里别的设置原样保留；文件解析不了或者写法不认识时不动它。
import fcntl
import json
import os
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


def wanted_paths():
    cwd = os.getcwd()
    out = []
    for p in (cwd, os.path.realpath(cwd), git_top()):
        if p and os.path.isabs(p) and p not in out:
            out.append(p)
    return out


def main():
    cfg = sys.argv[1]
    folder = os.path.dirname(cfg)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    # 几个容器可能同时启动（Orca 一次派几个活），共用同一个配置卷：排队写，免得互相盖掉
    with open(os.path.join(folder, ".ccbox-trust.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        mode = 0o600
        try:
            with open(cfg, "r", encoding="utf-8-sig") as f:
                text = f.read()
            mode = os.stat(cfg).st_mode & 0o777
        except FileNotFoundError:
            text = ""
        if text.strip():
            try:
                data = json.loads(text)
            except Exception as e:
                print(f"ccbox: {cfg} 解析不了（{e}），没有补信任记录，agy 可能会问是否信任这个目录", file=sys.stderr)
                return
        else:
            data = {}
        if not isinstance(data, dict):
            return
        trusted = data.get("trustedWorkspaces", [])
        if not isinstance(trusted, list):
            return
        add = [p for p in wanted_paths() if p not in trusted]
        if not add:
            return
        data["trustedWorkspaces"] = trusted + add
        # 先写到同一个目录里的临时文件再改名：agy 任何时候读到的都是一份完整的设置
        fd, tmp = tempfile.mkstemp(prefix=".settings.", suffix=".ccbox-tmp", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.chmod(tmp, mode)
            os.replace(tmp, cfg)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # 这一步出什么问题都不该拦着 agy 启动
        print(f"ccbox: 补信任记录时出错（{e}）", file=sys.stderr)
