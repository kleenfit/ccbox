"""Host-only mount policy tests. All paths used as fixtures are private to this run."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "orca/lib")]
from fixture_paths import new_fixture
from maint_paths import host_env, test_token
import maint
from test_cli import docker_argv
import grant_paths as grants
from grant_paths import maintenance_mounts as guard
from worktree_host import Refused


class Scenario:
    """One public project and one separate private case. No real archive is used."""
    def __init__(self):
        self.case = new_fixture("m-")
        self.home = self.case / "home"
        self.project = self.case / "业务 仓库"
        self.assets = self.case / "素材"
        self.other = new_fixture("p-") / "ccbox"
        self.hidden = [self.other / name for name in
                       (".archive", ".testing/other/h", ".worktrees/other")]
        for path in (self.home, self.project, self.assets, *self.hidden):
            path.mkdir(parents=True)
        for index, hidden in enumerate(self.hidden):
            (hidden / "marker").write_text("private")
            (self.project / f"alias{index}").symlink_to(hidden)
        (self.assets / "marker").write_text("read-only")
        self.env = dict(PATH="/usr/bin:/bin", HOME=str(self.home), TMPDIR=str(self.home),
                        CCBOX_DRYRUN="1", LC_ALL="C", GIT_CONFIG_NOSYSTEM="1",
                        GIT_CEILING_DIRECTORIES=str(self.case),
                        GIT_AUTHOR_NAME="QA", GIT_COMMITTER_NAME="QA",
                        GIT_AUTHOR_EMAIL="qa@example.invalid", GIT_COMMITTER_EMAIL="qa@example.invalid")

    def cli(self, *args, cwd=None):
        return subprocess.run([ROOT / "ccbox", *args], env=host_env(self.env), cwd=cwd or self.project,
                              capture_output=True, text=True, timeout=15)

    def mounts(self, *args, cwd=None):
        result = self.cli(*args, cwd=cwd)
        result.check_returncode()
        argv = docker_argv(result.stdout)
        return [a for a in argv if a.startswith("type=bind,")]

    def check_denial(self, *args, cwd=None):
        result = self.cli(*args, cwd=cwd)
        if not result.returncode or "维护目录" not in result.stderr or "docker run" in result.stdout:
            raise AssertionError("expected maintenance mount denial before Docker")

    def git(self, *args):
        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=self.project,
                       env=self.env, check=True, timeout=10)


def bind(path, readonly=False):
    return f"type=bind,source={path},target={path}" + (",readonly" if readonly else "")


class MountPolicy(unittest.TestCase):
    def setUp(self):
        self.s = Scenario()

    def test_active_fixture_requires_caller_and_case(self):
        s = self.s
        proof = host_env(s.env)
        self.assertFalse("CCBOX_TEST_TOKEN" in s.env or "CCBOX_TEST_TOKEN" in os.environ)
        self.assertFalse(guard.allowed(s.project, s.project))
        with patch.dict(os.environ, proof):
            self.assertTrue(guard.allowed(s.project, s.assets))
            self.assertFalse(guard.allowed(s.project, s.other))
            self.assertFalse(guard.allowed(s.other, s.other))
        for label, env in (
                ("missing", s.env),
                ("wrong run", dict(proof, CCBOX_TEST_ROOT=str(s.case))),
                ("wrong token", dict(proof, CCBOX_TEST_TOKEN=secrets.token_hex(32))),
                ("wrong case", dict(proof, CCBOX_TEST_CASE="other"))):
            with self.subTest(label=label):
                r = subprocess.run([ROOT / "ccbox", "-r", s.assets], env=env, cwd=s.project,
                                   capture_output=True, text=True, timeout=15)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("维护目录", r.stderr)
                self.assertNotIn("docker run", r.stdout)
                self.assertFalse(test_token() in r.stdout + r.stderr)
        ok = s.cli("-r", s.assets)
        self.assertEqual(ok.returncode, 0)
        self.assertFalse(test_token() in ok.stdout + ok.stderr)

    def test_closing_expired_and_changed_run_are_rejected(self):
        # Exercise the same live lock throughout without altering our real run.
        base = new_fixture("own-")
        secret = secrets.token_hex(32)
        with patch.object(maint, "MAIN", base), patch.object(maint, "TESTS", base / ".testing"), \
                patch.object(guard, "WORKSPACE", base):
            root, lock = maint.allocate(secret)
            marker = maint.record(root)
            with lock:
                def check():
                    return guard.check_active(root, secret, maint.SOURCE)

                record = check()
                self.assertEqual(record, maint.checked(root, active=True, token=secret))
                with patch.object(os, "kill", side_effect=ProcessLookupError):
                    with self.assertRaises(ProcessLookupError):
                        check()
                for change in (dict(state="closing"), dict(source=str(base)),
                               dict(marker=[0, 0, 0]), dict(dirs={})):
                    marker.write_text(json.dumps({**record, **change}))
                    with self.assertRaises(ValueError):
                        check()
                marker.write_text(json.dumps(record))
                (root / "h").rename(root / "saved")
                (root / "h").mkdir(mode=0o700)
                with self.assertRaises(ValueError):
                    check()
                (root / "h").rmdir()
                (root / "saved").rename(root / "h")
                self.assertEqual(check(), record)
            with self.assertRaises(ValueError):
                check()

    def test_only_maintenance_checkout_and_its_ancestors_are_protected(self):
        s = self.s
        # Model an install outside the workspace. Never remap the actual launcher.
        with patch.object(guard, "WORKSPACE", s.other), patch.object(guard, "PROTECTED", set()):
            for path in (s.other.parent, s.other, s.other / ".git", *s.hidden,
                         s.other / ".ARCHIVE", str(s.other).upper(), guard.RELEASES):
                self.assertTrue(guard.private(path, s.project), path)
                self.assertEqual(grants._kind(str(path), str(s.project)), "private")
            for name in (".archive", ".testing", ".worktrees", "runs"):
                self.assertFalse(guard.private(s.project / name, s.project))

    def test_external_project_physical_aliases(self):
        s = self.s
        # Force physical lookup through an intermediate link even if the
        # launcher has already checked the lexical directory.
        alias = s.project / "pointer"
        alias.symlink_to(s.other)
        with patch.object(guard, "WORKSPACE", s.other), patch.object(guard, "PROTECTED", set()):
            self.assertTrue(guard.allowed(s.project, s.assets))
            self.assertFalse(guard.allowed(s.project, alias / ".archive"))
            self.assertFalse(guard.allowed(s.project, alias / ".worktrees/other"))
            upper = s.other.with_name("CCBOX") / ".ARCHIVE"
            self.assertTrue(guard.private(upper, s.project))
            if upper.exists():  # case-insensitive APFS
                self.assertFalse(guard.allowed(s.project, upper))
                self.assertTrue(guard.physical(upper).samefile(s.hidden[0]))

    def test_fixture_shape_alone_is_not_authority(self):
        s = self.s
        fake = s.other / ".testing/123456/f/case/project"
        fake.mkdir(parents=True, mode=0o700)
        with patch.object(guard, "WORKSPACE", s.other), patch.object(guard, "PROTECTED", set()):
            self.assertFalse(guard.allowed(fake, fake))

    def test_project_and_extras_do_not_cross_cases_or_follow_aliases(self):
        s = self.s
        for path in (s.other, *s.hidden, *(s.project / f"alias{i}" for i in range(3))):
            with self.subTest(path=path):
                s.check_denial("-r", path)
                s.check_denial("serve", "-w", path)
        # A complete run and its individual HOME are also excluded as projects.
        run = s.case.parents[1]
        for path in (run / "h", s.other / ".worktrees", s.other / ".testing"):
            self.assertTrue(guard.private(path, s.project))
        s.check_denial("shell", cwd=run / "h")
        self.assertEqual(s.mounts("-r", s.assets), [bind(s.project), bind(s.assets, True)])

    def test_grant_cannot_reintroduce_a_private_path(self):
        s = self.s
        state = grants.snapshot(str(s.project), [bind(s.project), bind(s.assets),
                                                 *[bind(p) for p in s.hidden]])
        for path in s.hidden:
            self.assertEqual(state["layers"][str(path)]["kind"], "private")
            for mode in ("ro", "rw"):
                with self.assertRaises(Refused):
                    grants.plan(state, [[mode, str(path)]])
        plan = grants.plan(state, [["ro", str(s.assets)]])
        self.assertIn(bind(s.assets, True), grants.merge(plan, str(s.project), [bind(s.project)]))
        with self.assertRaises(Refused):
            grants.merge(plan, str(s.other), [bind(s.other)])

    def test_git_auto_mounts_skip_private_siblings(self):
        s = self.s
        s.git("init", "-qb", "main")
        s.git("commit", "--allow-empty", "-qm", "isolated")
        child, sibling = s.case / "当前", s.case / "同仓"
        hidden = s.other / ".worktrees/旧树"
        for path in (child, sibling, hidden):
            s.git("worktree", "add", "-q", "--detach", path)
        # Real bidirectional Git pointers would normally add all three.
        for cwd in (s.project, child):
            mounts = s.mounts(cwd=cwd)
            self.assertIn(bind(sibling, True), mounts)
            self.assertNotIn(str(s.other), "\n".join(mounts))
            if cwd == child:
                self.assertIn(bind(s.project, True), mounts)
        # Launching from the other case would require the original Git common
        # directory. It must fail closed, including for a valid linked tree.
        s.check_denial(cwd=hidden)


if __name__ == "__main__":
    unittest.main(verbosity=2)
