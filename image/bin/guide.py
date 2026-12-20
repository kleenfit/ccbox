"""Install only the container's short rules. No bridge, project writes or client calls."""
import fcntl
import json
import os
from pathlib import Path
import secrets
import stat
import sys
import time
import tomllib


DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
WARNING = "ccbox: 全局说明未确认自动加载，已保留原设置。请在容器内读 /opt/ccbox/guide.md"


def identity(info):
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size


def managed(data):
    return data is not None and b"ccbox-managed" in data.partition(b"\n")[0]


def includes_rule(text, data):
    body = data.partition(b"\n")[2].strip()
    return bool(text and body and body in text)


def read(folder, name, limit=65536):
    """Confine lookups to the opened directory, including on shared volumes."""
    try:
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None, None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("unsafe file")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as src:
        if identity(os.fstat(fd)) != identity(info):
            raise ValueError("file changed")
        return info, src.read(limit)


def install(folder, name, data):
    before, old = read(folder, name)
    if old is not None:
        if old == data and len(old) == before.st_size:
            return True
        if not managed(old):
            return includes_rule(old, data)
    tmp = ".ccbox-" + secrets.token_hex(12)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        if before is None:
            os.link(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
        else:
            after, check = read(folder, name)
            if not after or identity(after) != identity(before) or check != old:
                raise ValueError("rule changed")
            os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
            return True
    finally:
        try:
            os.unlink(tmp, dir_fd=folder)
        except FileNotFoundError:
            pass
    return True


def subdir(folder, name):
    try:
        os.mkdir(name, 0o700, dir_fd=folder)
    except FileExistsError:
        pass
    return os.open(name, DIR, dir_fd=folder)


def codex(folder, data, argv):
    # A non-empty override takes precedence even over our managed AGENTS.md.
    _, override = read(folder, "AGENTS.override.md")
    if (override or b"").strip():
        if includes_rule(override, data):
            return
    elif install(folder, "AGENTS.md", data):
        return
    if not argv or argv[0] != "codex":
        raise ValueError("no client override")
    if any(arg in {"--version", "-V", "--help", "-h"} for arg in argv[1:]) or argv[1:2] in (
            ["login"], ["logout"], ["help"]):
        return
    # Never put a user's developer instructions, profile contents or secrets in argv.
    cfg, text = read(folder, "config.toml")
    settings = tomllib.loads((text or b"").decode())
    if ((cfg and cfg.st_size != len(text)) or
            {"developer_instructions", "profile", "profiles"} & settings.keys() or
            any("developer_instructions" in arg or "profile=" in arg.replace(" ", "") or
                arg.startswith(("-p", "--profile", "--remote", "-C", "--cd"))
                for arg in argv[1:]) or
            any(p != Path.home() and (p / ".codex/config.toml").exists()
                for p in (Path.cwd(), *Path.cwd().parents))):
        raise ValueError("possible instruction conflict")
    print("developer_instructions=" + json.dumps(data.decode(), ensure_ascii=False))


def main(agent, argv):
    home = Path.home()
    directory = home / {"codex": ".codex", "agy": ".gemini"}[agent]
    if agent == "codex" and Path(os.environ.get("CODEX_HOME") or directory) != directory:
        raise ValueError("unexpected Codex home")
    data = (Path(__file__).parent / agent / "AGENTS.md").read_bytes()
    folder = os.open(directory, DIR)
    try:
        # Cap contention between simultaneous launches at 100 ms.
        for attempt in range(6):
            try:
                fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if attempt == 5:
                    raise
                time.sleep(0.02)
        if agent == "codex":
            codex(folder, data, argv)
            return
        # agy reads both locations. Keep using an owned fallback on later
        # launches, even if the user subsequently removes their primary file.
        try:
            config = os.open("config", DIR, dir_fd=folder)
        except FileNotFoundError:
            config = None
        try:
            if config is not None:
                _, old = read(config, "AGENTS.md")
                if managed(old) or includes_rule(old, data):
                    install(config, "AGENTS.md", data)
                    return
            if install(folder, "AGENTS.md", data):
                return
            if config is None:
                config = subdir(folder, "config")
            if not install(config, "AGENTS.md", data):
                raise ValueError("both locations in use")
        finally:
            if config is not None:
                os.close(config)
    finally:
        os.close(folder)


if __name__ == "__main__":
    try:
        main(sys.argv[1], sys.argv[2:])
    except (OSError, ValueError):
        print(WARNING, file=sys.stderr)
