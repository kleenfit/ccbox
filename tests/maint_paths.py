"""Require an active maintenance allocation even when this file is run directly."""
import os
from pathlib import Path
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "tools"))
# Keep this proof in the harness. In particular, never put it in the base
# environment used for git, the mock Orca CLI, or the Docker client.
_TOKEN = os.environ.pop("CCBOX_TEST_TOKEN", "")
from maint import checked


def test_token():
    return _TOKEN


def test_root():
    raw = os.environ.get("CCBOX_TEST_ROOT", "")
    path = Path(raw)
    if raw != str(path) or not path.is_absolute():
        raise ValueError("start through python3 -IB tools/maint.py")
    checked(path, active=True, token=test_token())
    return path


def host_env(env):
    """Return a fresh environment only for a fixture's host ccbox launcher."""
    root = test_root()
    case = Path(env["GIT_CEILING_DIRECTORIES"])
    if case.parent != root / "f" or case.resolve(strict=True) != case:
        raise ValueError("not a test case")
    st = case.lstat()
    stamp = ":".join(map(str, (st.st_dev, st.st_ino, st.st_birthtime)))
    return dict(env, CCBOX_TEST_TOKEN=test_token(), CCBOX_TEST_ROOT=str(root),
                CCBOX_TEST_CASE=stamp, CCBOX_TEST_SOURCE=str(SOURCE))
