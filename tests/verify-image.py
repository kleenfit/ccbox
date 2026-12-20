#!/usr/bin/env python3
"""Build an offline file manifest. Never contacts Docker."""
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def manifest():
    paths = {}
    for line in (ROOT / "Dockerfile").read_text().splitlines():
        if not line.startswith("COPY "):
            continue
        _, chmod, *sources, dest = line.split()
        if chmod not in ("--chmod=0755", "--chmod=0644") or not sources or not dest.startswith("/"):
            raise ValueError("Unsupported COPY instruction")
        for src in sources:
            path = ROOT / src
            if path.is_symlink() or not path.resolve().is_relative_to(ROOT / "image"):
                raise ValueError("Unexpected source outside image/")
            target = dest + path.name if dest.endswith("/") else dest
            if target in paths:
                raise ValueError(f"Duplicate image destination {target}")
            paths[target] = (chmod[-4:], hashlib.sha256(path.read_bytes()).hexdigest())
    if "/opt/ccbox/claude/trust.py" not in paths:
        raise ValueError("Missing Claude trust COPY")
    # Cursor needs a YAML header. Its body must match the common source byte-for-byte.
    rule = b"---\nalwaysApply: true\n---\n" + (ROOT / "image/policy/container-AGENTS.md").read_bytes()
    paths["/.cursor/rules/ccbox.mdc"] = ("0444", hashlib.sha256(rule).hexdigest())
    return paths


# No project or login volume is mounted. Check readability as dev, including parent directories.
CHECK = """
import hashlib, os, stat, sys
from pathlib import Path
if os.getuid() != 1000:
    sys.exit("Unexpected dev uid")
failed = False
for row in sys.argv[1:]:
    expected, mode, path = row.split(" ", 2)
    try:
        entry = Path(path)
        info = entry.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != int(mode, 8):
            raise ValueError("type, owner or permissions differ")
        if hashlib.sha256(entry.read_bytes()).hexdigest() != expected:
            raise ValueError("content differs")
    except (OSError, ValueError) as error:
        print(f"FAIL {path} ({error})", file=sys.stderr)
        failed = True
sys.exit(int(failed))
"""
