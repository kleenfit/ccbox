"""Read the local, reconstructed branch only. Never contact a service."""
import os
import subprocess


def show(source):
    if not os.path.lexists(source / ".git"):
        print("Source archive. No Git history is present. See CHANGELOG.md.")
        return
    env = dict(PATH="/usr/bin:/bin", HOME="/nonexistent",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_OPTIONAL_LOCKS="0")
    args = ["/usr/bin/git", "--no-replace-objects", "-c", "core.fsmonitor=false", "-C", source]
    for cmd in (["rev-parse", "--verify", "HEAD"],
                ["log", "--no-decorate", "--format=%h %s", "--reverse", "HEAD"]):
        subprocess.run([*args, *cmd], env=env, check=True, stdin=subprocess.DEVNULL)


def phase(current, tree, previous, *, recorded, switched=False, accepted=False):
    if not current:
        return "未知"
    if current == tree and recorded:
        return "已验收" if accepted else "已切换"
    if current == previous:
        if not recorded:
            return "已准备"
        return "已回退" if switched else "未切换或已回退，待核"
    return "未知"
