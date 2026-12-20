"""Per-case directories. The maintenance runner alone reclaims the whole run."""
import os
from pathlib import Path
import re
import secrets
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from maint_paths import test_root


def new_fixture(prefix="x-"):
    # Use a single short component for macOS AF_UNIX and keep sibling repos
    # below a common private directory. Never let tempfile choose a fallback.
    if not re.fullmatch(r"[a-zA-Z0-9_. 一-鿿-]{1,32}", prefix):
        raise ValueError("invalid fixture prefix")
    root = test_root()
    parent = root / "f"
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if (not os.path.samestat(st, parent.lstat()) or parent.resolve(strict=True) != parent
                or st.st_dev != root.stat().st_dev or st.st_uid != os.getuid()
                or stat.S_IMODE(st.st_mode) != 0o700):
            raise ValueError("unsafe fixture parent")
        name = prefix + secrets.token_hex(4)
        os.mkdir(name, 0o700, dir_fd=fd)
        if not os.path.samestat(st, parent.lstat()):
            raise ValueError("fixture parent changed")
        return parent / name
    finally:
        os.close(fd)


def dev_init(path):
    # The image uses a newer Linux Bash. Host Bash 3.2 can put here-strings
    # in /tmp despite TMPDIR. Feed the same bytes over pipes in this copy only.
    source = path.read_text().replace("/opt/ccbox/", '"$LAYER"/')
    if sys.platform == "darwin":
        marker = '<<< "$help"'
        if source.count(marker) != 2:
            raise ValueError("review dev-init help probes before host simulation")
        source = source.replace(marker, r"""< <(printf '%s\n' "$help")""")
    return source


if __name__ == "__main__":
    prefixes = {"bridge": "b-", "deploy": "ccbox-install-test.", "cli": "cli-"}
    if len(sys.argv) != 2 or sys.argv[1] not in prefixes:
        sys.exit("usage: fixture_paths.py bridge|deploy|cli")
    print(new_fixture(prefixes[sys.argv[1]]))
