"""History is an observation. Reproduce the gap between writing a record and switching."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture
import release


class Restoring(unittest.TestCase):
    def setUp(self):
        root = new_fixture("回滚 ")
        self.env = dict(HOME=str(root), PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1",
                        GIT_CEILING_DIRECTORIES=str(root), TMPDIR=str(root))
        self.enterContext(patch.dict(os.environ, self.env))
        self.enterContext(patch.object(release, "verify_sample"))
        release.team.commit(release.team.initial())
        self.link = root / "ccbox"
        self.repo = root / "main"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "orca").mkdir()
        for tool in ("ccbox", "orca/bridge", "orca/shim"):
            file = self.repo / tool
            file.write_text("#!/bin/bash\nexit 0\n")
            file.chmod(0o700)
        self.git("add", "ccbox", "orca")
        self.git("commit", "-qm", "base")
        self.git("tag", "fixture-start")
        self.link.symlink_to(self.repo / "ccbox")

    def git(self, *args):
        subprocess.run(["/usr/bin/git", "-c", "user.email=test@example.invalid",
                        "-c", "user.name=Test", "-c", "core.hooksPath=/dev/null",
                        *args], check=True, cwd=self.repo, env=self.env)

    def stage(self, name):
        tree = self.repo.parent / name
        self.git("worktree", "add", "--detach", "-q", str(tree))
        (tree / "ccbox").write_text(f"#!/bin/bash\n# {name}\nexit 0\n")
        self.git("-C", str(tree), "commit", "-qam", name)
        return tree, release.git(tree, "rev-parse", "HEAD"), tree.with_suffix(".json")

    def test_failed_exchange_and_unstarted_tool(self):
        tree, rev, record = self.stage("release")
        previous = self.repo
        release.deploy(self.link, previous, tree, rev, "run_test", record, False)
        with self.assertRaises(FileNotFoundError):
            subprocess.run([str(tree / "missing-tool")], check=True, env=self.env)
        self.assertFalse(record.exists())
        self.assertEqual(self.link.resolve(), previous / "ccbox")
        with patch.object(release, "replace_link", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                release.deploy(self.link, previous, tree, rev, "run_test", record, True)
        self.assertTrue(record.is_file())
        saved = record.read_bytes()
        with patch.object(release, "replace_link", side_effect=AssertionError):
            self.assertIs(release.rollback(self.link, tree, record, True), False)
        self.assertEqual(record.read_bytes(), saved)
        self.assertEqual(self.link.resolve(), previous / "ccbox")
        # A record alone cannot distinguish a failed exchange from a rollback.
        from maint_history import phase
        self.assertEqual(phase(previous, tree, previous, recorded=False), "已准备")
        self.assertEqual(phase(previous, tree, previous, recorded=True), "未切换或已回退，待核")
        self.assertEqual(phase(tree, tree, previous, recorded=True), "已切换")
        self.assertEqual(phase(tree, tree, previous, recorded=True, accepted=True), "已验收")
        self.assertEqual(phase(previous, tree, previous, recorded=True, switched=True), "已回退")
        self.assertEqual(phase(None, tree, previous, recorded=True), "未知")

    def test_five_hops_restore_previous_checkout_only(self):
        first = release.git(self.repo, "rev-parse", "HEAD")
        versions = []
        current = self.repo
        for label in ("first", "groups", "native", "guide", "fields"):
            candidate, rev, record = self.stage(label)
            release.deploy(self.link, current, candidate, rev, "run_test", record, True)
            self.assertEqual(self.link.resolve(strict=True), candidate / "ccbox")
            versions.append((current, candidate, record))
            current = candidate
        receipts = {record: record.read_bytes() for _, _, record in versions}
        for index, (previous, candidate, record) in enumerate(reversed(versions)):
            self.assertIs(release.rollback(self.link, candidate, record, False), True)
            self.assertEqual(self.link.resolve(), candidate / "ccbox")
            if index == 0:
                with patch.object(release, "replace_link", side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        release.rollback(self.link, candidate, record, True)
                self.assertEqual(self.link.resolve(), candidate / "ccbox")
                self.assertFalse(self.link.with_name(".ccbox-switch.lock").exists())
            if previous == self.repo:
                # The oldest hop needs the old main checkout, not just its tag.
                self.git("commit", "--allow-empty", "-qm", "main moved")
                with self.assertRaises(release.Refused):
                    release.rollback(self.link, candidate, record, True)
                self.git("checkout", "-q", "--detach", "fixture-start")
                self.assertEqual(release.git(self.repo, "rev-parse", "HEAD"), first)
            self.assertIs(release.rollback(self.link, candidate, record, True), True)
            self.assertEqual(self.link.resolve(strict=True), previous / "ccbox")
            restored = self.link.lstat()
            self.assertIs(release.rollback(self.link, candidate, record, True), False)
            self.assertTrue(os.path.samestat(restored, self.link.lstat()))
        self.assertTrue(all(record.exists() for _, _, record in versions))
        self.assertEqual(receipts, {record: record.read_bytes() for _, _, record in versions})


if __name__ == "__main__":
    unittest.main()
