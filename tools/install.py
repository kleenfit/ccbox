#!/usr/bin/env python3
"""Link one reviewed source directory. The default plan performs no writes."""
import argparse
import os
from pathlib import Path
import pwd
import sys

SOURCE = Path(__file__).absolute().parents[1]
sys.path.insert(0, str(SOURCE / "lib"))
import maintenance_mounts as roots


def check(source, home):
    roots.checkout(source)
    roots._owned(home)
    if home == source or source in home.parents or os.geteuid() == 0:
        raise ValueError("use a normal account and a dedicated source directory")
    for item in ("ccbox", "lib/config.sh", "lib/project.sh", "lib/maintenance_mounts.py",
                 "lib/commands.sh", "lib/git.sh", "lib/docker.sh", "Dockerfile", ".dockerignore"):
        file = source / item
        roots._owned(file, True)
        roots._owned(file.parent)
    if not os.access(source / "ccbox", os.X_OK):
        raise ValueError("launcher is not executable")
    target = home / ".local/bin/ccbox"
    for directory in (target.parent.parent, target.parent):
        if os.path.lexists(directory):
            roots._owned(directory)
    if os.path.lexists(target):
        raise ValueError("existing entry (including a broken link) must be reviewed separately")
    return target


def install(source, home):
    target = check(source, home)
    fd = os.open(home, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        for name in (".local", "bin"):
            try:
                os.mkdir(name, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError("unsafe bin directory")
        if (target != check(source, home)
                or not os.path.samestat(os.fstat(fd), target.parent.lstat())):
            raise ValueError("target changed")
        # symlinkat fails if a file or a dangling link appeared during preflight.
        os.symlink(str(source / "ccbox"), "ccbox", dir_fd=fd)
        if target.resolve(strict=True) != source / "ccbox":
            raise ValueError("entry changed during installation; inspect manually")
    finally:
        os.close(fd)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="validate and print only (default)")
    mode.add_argument("--apply", action="store_true", help="create a new user link, never replace one")
    opts = parser.parse_args()
    if sys.platform != "darwin" or not sys.flags.isolated or not sys.dont_write_bytecode:
        raise ValueError("run on macOS with python3 -IB")
    home = Path(os.environ.get("HOME", ""))
    target = check(SOURCE, home)
    if opts.apply:
        if home != Path(pwd.getpwuid(os.getuid()).pw_dir) or os.getuid() != os.geteuid():
            raise ValueError("HOME must match the account")
        install(SOURCE, home)
    print("Installed" if opts.apply else "Plan only", target, "->", SOURCE / "ccbox")


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError) as exc:
        sys.exit(f"installation stopped: {exc}")
