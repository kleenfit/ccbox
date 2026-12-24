"""Run from stdin inside a disposable, disconnected, read-only ccbox image."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys


def fingerprint(roots):
    """Hash program paths, permissions, links and bytes, without following links."""
    digest = hashlib.sha256()

    def visit(path):
        st = path.lstat()
        link = stat.S_ISLNK(st.st_mode)
        if st.st_uid or (not link and st.st_mode & 0o022):
            raise ValueError("unsafe program owner or permissions")
        digest.update(os.fsencode(path) + b"\0" + str(st.st_mode).encode() + b"\0")
        if link:
            actual = path.resolve(strict=True)
            if actual != roots[-1] and roots[-1] not in actual.parents:
                raise ValueError("link outside client")
            digest.update(os.fsencode(os.readlink(path)) + b"\0")
        elif stat.S_ISDIR(st.st_mode):
            for child in sorted(path.iterdir()):
                visit(child)
        elif stat.S_ISREG(st.st_mode):
            digest.update(str(st.st_size).encode() + b"\0")
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
        else:
            raise ValueError("unexpected file type")

    for root in roots:
        for parent in root.parents:
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o022:
                raise ValueError("unsafe program directory")
        visit(root)
    return digest.hexdigest()


def probe(paths, check_bytes):
    launcher = paths[0]
    if not any(os.path.lexists(path) for path in paths):
        return None
    actual = launcher.resolve(strict=True)
    if not (actual == paths[-1] or paths[-1] in actual.parents):
        raise ValueError("unexpected client location")
    if not actual.is_file() or not os.access(launcher, os.X_OK):
        raise ValueError("not executable")
    stamp = fingerprint(paths) if check_bytes else None
    result = subprocess.run([str(launcher), "--version"], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=30, check=True)
    output = (result.stdout or result.stderr).decode().strip()
    if not output or len(output) > 512:
        raise ValueError("invalid version output")
    return [output, stamp]


if __name__ == "__main__":
    if os.getuid() == 0:
        raise SystemExit("refusing root")
    results = {}
    for agent, names in json.loads(sys.argv[1]).items():
        try:
            results[agent] = probe(list(map(Path, names)), sys.argv[2] == "full")
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
            results[agent] = "error"
    print(json.dumps(results))
