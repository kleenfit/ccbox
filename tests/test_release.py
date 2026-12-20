"""Only disposable repositories, symlinks and records are used in these tests."""
from contextlib import contextmanager, redirect_stdout
import fcntl
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

spec = importlib.util.spec_from_file_location("release", Path(__file__).resolve().parents[1] / "tools/release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class Release(unittest.TestCase):
    def setUp(self):
        root = new_fixture()
        self.enterContext(patch.dict(os.environ, {"HOME": str(root), "TMPDIR": str(root)}))
        self.old = root / "原目录"
        self.new = root / "candidate"
        self.link = root / "ccbox"
        self.record = root / "release.json"
        (self.old / "orca").mkdir(parents=True)
        self.link.symlink_to(self.old / "ccbox")
        for name in ("ccbox", "orca/bridge", "orca/shim"):
            p = self.old / name
            p.write_text("#!/bin/bash\nexit 0\n")
            p.chmod(0o700)
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(root), "TMPDIR": str(root),
                    "GIT_CEILING_DIRECTORIES": str(root), "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "-q")
        self.git("add", "ccbox", "orca")
        self.git("commit", "-qm", "old")
        self.git("worktree", "add", "--detach", "-q", str(self.new))
        (self.new / "ccbox").write_text("#!/bin/bash\nexit 1\n")
        self.git("-C", str(self.new), "commit", "-qam", "candidate")
        self.rev = release.git(self.new, "rev-parse", "HEAD")
        self.gate = self.enterContext(patch.object(release, "verify_sample"))
        release.team.commit(release.team.initial())

    def git(self, *args):
        subprocess.run(["git", "-c", "user.email=test@example.invalid", "-c", "user.name=Sample",
                        *args], cwd=self.old, env=self.env, check=True)

    def publish(self, apply=True):
        release.deploy(self.link, self.old, self.new, self.rev, "run_test", self.record, apply)

    def restore(self):
        release.rollback(self.link, self.new, self.record, True)

    def no_exchange(self):
        record = self.record.read_bytes()
        original = self.link.lstat()
        with patch.object(release, "replace_link", side_effect=AssertionError), \
                patch.object(release, "transition", side_effect=AssertionError), \
                patch.object(release, "ROOT", self.new):
            for apply in (False, True):
                argv = ["release.py", "--link", str(self.link), "--record", str(self.record)]
                if apply:
                    argv.append("--apply")
                with patch.object(sys, "argv", [*argv, "rollback"]), redirect_stdout(io.StringIO()) as out:
                    release.main()
                self.assertIn("无需换链", out.getvalue())
                self.assertIn("未执行组织排空门禁", out.getvalue())
                self.assertNotIn("预检通过", out.getvalue())
                self.assertEqual(self.record.read_bytes(), record)
                self.assertTrue(os.path.samestat(original, self.link.lstat()))
                self.assertFalse(self.link.with_name(".ccbox-switch.lock").exists())

    def test_repeat_restore_without_registry_is_only_a_noop(self):
        self.publish()
        self.restore()
        registry = release.team.store() / "registry.json"
        registry.unlink()
        self.no_exchange()
        self.assertFalse(registry.exists())

    def test_repeat_restore_requires_original_paths_and_commits(self):
        self.publish()
        self.restore()
        original = json.loads(self.record.read_bytes())
        alias = self.old.with_name("alias")
        alias.symlink_to(self.old)
        for field, value in (("previous", str(alias)), ("candidate", str(self.old)),
                             ("before", self.rev), ("after", original["before"]), ("link", "other")):
            with self.subTest(field=field):
                saved = json.dumps(dict(original, **{field: value})).encode()
                self.record.write_bytes(saved)
                with self.assertRaises(release.Refused):
                    self.restore()
                self.assertEqual(self.link.resolve(), self.old / "ccbox")
                self.assertEqual(self.record.read_bytes(), saved)

    def test_preview_publish_and_repeat_restore(self):
        self.publish(False)
        self.assertFalse(self.record.exists())
        self.assertEqual(self.link.resolve(), self.old / "ccbox")
        self.publish()
        self.assertEqual(self.link.resolve(), self.new / "ccbox")
        self.gate.assert_called_with(self.new, "run_test")
        self.restore()
        self.restore()
        self.assertEqual(self.link.resolve(), self.old / "ccbox")
        self.assertRaises(release.Refused, self.publish)

    def test_refuse_bad_sample(self):
        self.gate.side_effect = release.Refused("bad sample")
        self.assertRaises(release.Refused, self.publish)
        self.assertFalse(self.record.exists())
        self.assertEqual(self.link.resolve(), self.old / "ccbox")

    def test_refuse_dirty_or_mismatched_revision(self):
        rev, self.rev = self.rev, "invalid"
        self.assertRaises(release.Refused, self.publish)
        self.rev = rev
        (self.new / "ccbox").write_text("other")
        self.assertRaises(release.Refused, self.publish)
        self.assertFalse(self.record.exists())

    def test_restore_will_not_replace_manual_change(self):
        self.publish()
        self.link.unlink()
        self.link.write_text("user file")
        self.assertRaises(release.Refused, self.restore)
        self.assertEqual(self.link.read_text(), "user file")

    def test_interrupt_before_replace(self):
        with patch.object(os, "replace", side_effect=OSError("fault")):
            self.assertRaises(OSError, self.publish)
        self.assertEqual(self.link.resolve(), self.old / "ccbox")
        self.assertTrue(self.record.exists())
        self.no_exchange()
        self.restore()
        self.assertFalse((self.link.parent / ".ccbox-switch.lock").exists())


class Registry(unittest.TestCase):
    """Exercise both link directions against exactly the same HOME."""

    def setUp(self):
        tx = self.tx = Release()
        self.addCleanup(tx.doCleanups)
        tx.setUp()
        self.root = tx.link.parent
        self.registry = self.root / ".config/ccbox/team/registry.json"
        self.back = self.root / "back/ccbox"
        self.back.parent.mkdir()
        self.back.symlink_to(tx.old / "ccbox")
        self.record = self.back.with_name("rollback.json")
        release.deploy(self.back, tx.old, tx.new, tx.rev, "run_test", self.record, True)
        tx.gate.reset_mock()
        self.addCleanup(self.check_unlocked)

    def check_unlocked(self):
        self.assertIsNone(release.team.read_deadline())
        path = self.registry.parent
        if not path.is_symlink() and path.is_dir():
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)

    def diagnosis(self, code):
        tool = Path(release.__file__).with_name("release_diagnose.py")
        env = dict(HOME=os.environ["HOME"], TMPDIR=str(self.root), PATH="/usr/bin:/bin")
        result = subprocess.run([sys.executable, "-IB", tool], env=env, cwd=self.root,
                                capture_output=True, text=True, timeout=5)
        self.assertEqual((result.returncode, result.stderr), (code, ""))
        answer = json.loads(result.stdout)
        self.assertEqual(answer["registry"], ("未见阻塞", "阻断", "未知，暂停切换")[code])
        self.assertEqual(answer["live"], "未核验")

    def footprint(self):
        def stamp(path):
            if not os.path.lexists(path):
                return None
            st = path.lstat()
            return (st.st_ino, st.st_mtime_ns, os.readlink(path) if path.is_symlink() else path.read_bytes())
        return [stamp(p) for p in (self.record, self.tx.link, self.back, self.registry, self.root / "team-unread")]

    def refused(self, expected=2):
        tx = self.tx
        saved = self.footprint()
        self.diagnosis(expected)
        self.assertEqual(saved, self.footprint())
        for apply in (False, True):
            for action in ("deploy", "rollback"):
                with self.subTest(action=action, apply=apply, diagnosis=expected):
                    with self.assertRaises(release.Refused) as raised:
                        if action == "deploy":
                            tx.publish(apply)
                        else:
                            release.rollback(self.back, tx.new, self.record, apply)
                    self.assertEqual(isinstance(raised.exception, release.Unavailable), expected == 2)
                    self.assertEqual(tx.link.resolve(strict=True), tx.old / "ccbox")
                    self.assertEqual(self.back.resolve(strict=True), tx.new / "ccbox")
                    self.assertEqual(self.footprint(), saved)
                    self.assertFalse(os.path.lexists(tx.record))
                    for link in (tx.link, self.back):
                        self.assertFalse(os.path.lexists(link.with_name(".ccbox-switch.lock")))
                    tx.gate.assert_not_called()

    def test_missing_directory_throughout(self):
        self.registry.parent.rename(self.root / "saved")
        self.refused()
        self.assertFalse(self.registry.parent.exists())

    def test_missing_file_throughout(self):
        self.registry.unlink()
        self.refused()
        self.assertFalse(self.registry.exists())

    def test_boolean_schema_is_not_a_version_number(self):
        self.registry.write_text(json.dumps(dict(release.team.initial(), schema=True)))
        self.refused()

    def test_bad_metadata_and_incomplete_snapshots(self):
        initial = release.team.initial()
        for key in initial:
            with self.subTest(missing=key):
                self.registry.write_text(json.dumps({k: v for k, v in initial.items() if k != key}))
                self.refused()
        for key, values in (("schema", [1.0, "1", 2, None]), ("version", [False, 0.0, "0", -1, None]),
                            ("_absent", [True, False]), ("profiles", [[]]), ("defaults", [{}]),
                            ("sessions", [[]]), ("starts", [[]]), ("reviews", [{}])):
            for value in values:
                with self.subTest(key=key, value=value):
                    self.registry.write_text(json.dumps(dict(initial, **{key: value})))
                    self.refused()

    def test_malformed_and_duplicate_json(self):
        for raw in (b"{", b"[]", b"\xff", b'{"schema":1,' + self.registry.read_bytes()[1:]):
            with self.subTest(raw=raw[:10]):
                self.registry.write_bytes(raw)
                self.refused()

    def test_invalid_session_cannot_pass_only_the_switch_gate(self):
        for sid, fields in (("", {}), ("old", dict(inheritedMail="run"))):
            with self.subTest(sid=sid):
                row = dict(id=sid, status="closed", **fields)
                self.registry.write_text(json.dumps(dict(release.team.initial(), sessions={sid: row})))
                self.refused()

    def test_links_never_authorize_the_exchange(self):
        saved = self.registry.rename(self.root / "saved")
        self.registry.symlink_to(saved)
        self.refused()
        self.registry.unlink()
        os.link(saved, self.registry)
        self.refused()
        saved.unlink()
        directory = self.registry.parent.rename(self.root / "saved-team")
        self.registry.parent.symlink_to(directory)
        self.refused()
        self.assertTrue(self.registry.parent.is_symlink())

    def test_busy_then_valid_empty_after_unlock(self):
        before = self.registry.read_bytes()
        with release.team.locked():
            self.refused()
        self.diagnosis(0)
        self.tx.publish(False)
        self.tx.gate.assert_called_once_with(self.tx.new, "run_test")
        self.assertFalse(self.tx.record.exists())
        self.tx.publish()
        self.tx.restore()
        self.assertEqual(before, self.registry.read_bytes())

    def test_blocked_is_not_unknown_and_no_writes_or_sweep(self):
        hint = self.root / "team-unread"
        hint.write_bytes(b"original")
        row = dict(id="S", status="active", priv=str(self.root), pid=99999999)
        self.registry.write_text(json.dumps(dict(release.team.initial(), sessions={"S": row})))
        with patch.object(release.team, "stale", side_effect=AssertionError), \
                patch.object(release.team, "commit", side_effect=AssertionError), \
                patch.object(release.team, "Local", side_effect=AssertionError):
            self.refused(1)

    def test_projection_and_absent_initial_are_not_full_snapshots(self):
        projection = dict(starts={}, sessions={})
        release.dependencies(projection)
        for state in (projection, dict(release.team.initial(), _absent=True)):
            with self.assertRaises(release.Unavailable):
                release.drained(state)

    def test_home_changes_to_another_valid_store_during_sample(self):
        other = new_fixture("other-")
        with patch.dict(os.environ, HOME=str(other)):
            release.team.commit(release.team.initial())
        self.tx.gate.side_effect = lambda *_: os.environ.update(HOME=str(other))
        for apply in (False, True):
            with patch.dict(os.environ, HOME=str(self.root)):
                with self.assertRaisesRegex(release.Refused, "登记发生变化"):
                    self.tx.publish(apply)
            self.assertFalse(self.tx.record.exists())
            self.assertEqual(self.tx.link.resolve(), self.tx.old / "ccbox")
        self.assertEqual(self.tx.gate.call_count, 2)

    def test_lose_file_or_directory_during_sample(self):
        for path in (self.registry, self.registry.parent):
            for apply in (False, True):
                with self.subTest(path=path.name, apply=apply):
                    saved = self.root / "saved"
                    self.tx.gate.side_effect = lambda *_: path.rename(saved)
                    with self.assertRaises(release.Unavailable):
                        self.tx.publish(apply)
                    self.assertFalse(path.exists())
                    self.assertFalse(self.tx.record.exists())
                    self.assertEqual(self.tx.link.resolve(), self.tx.old / "ccbox")
                    self.assertFalse(self.tx.link.with_name(".ccbox-switch.lock").exists())
                    saved.rename(path)
        self.assertEqual(self.tx.gate.call_count, 4)

    def test_same_content_replaced_during_sample(self):
        tx = self.tx

        def change(*args):
            release.team.commit(release.team.initial())

        tx.gate.side_effect = change
        with self.assertRaises(release.Refused):
            tx.publish()
        tx.gate.assert_called_once()
        self.assertFalse(tx.record.exists())
        self.assertEqual(tx.link.resolve(), tx.old / "ccbox")

    def test_repeated_rollback_checks_candidate_even_after_return(self):
        tx = self.tx
        tx.publish()
        tx.restore()
        before = tx.record.read_bytes()
        tx.git("-C", str(tx.new), "commit", "--allow-empty", "-qm", "candidate drift")
        with self.assertRaises(release.Refused):
            tx.restore()
        self.assertEqual(tx.record.read_bytes(), before)
        self.assertEqual(tx.link.resolve(), tx.old / "ccbox")

    def test_unset_or_relative_home_never_falls_back_to_login_home(self):
        tx = self.tx
        original = self.footprint()
        # Never even resolve the user's default HOME in this test.
        with patch.dict(os.environ), patch.object(Path, "home", side_effect=AssertionError):
            for home in (None, "", "relative"):
                if home is None:
                    os.environ.pop("HOME")
                else:
                    os.environ["HOME"] = home
                with self.subTest(home=home):
                    with self.assertRaises(release.Unavailable), release.registry_snapshot():
                        self.fail("untrusted registry")
                    with self.assertRaises(release.Unavailable):
                        tx.publish()
                    with self.assertRaises(release.Unavailable):
                        release.rollback(self.back, tx.new, self.record, True)
        self.assertEqual(original, self.footprint())
        tx.gate.assert_not_called()
        self.assertFalse(tx.record.exists())

    def test_registry_replaced_during_locked_read(self):
        original = release.team.locked
        saved = self.record.read_bytes()

        @contextmanager
        def replace_after_read():
            with original() as state:
                # Emulate an out-of-band replacement which ignores the shared lock.
                self.registry.rename(self.root / "saved")
                self.registry.write_text(json.dumps(dict(state, version=99)))
                yield state

        with patch.object(release.team, "locked", replace_after_read):
            with self.assertRaises(release.Unavailable):
                release.rollback(self.back, self.tx.new, self.record, True)
        self.assertEqual(self.back.resolve(), self.tx.new / "ccbox")
        self.assertEqual(saved, self.record.read_bytes())
        self.assertEqual(json.loads(self.registry.read_bytes())["version"], 99)

    def test_wrong_empty_home(self):
        other = new_fixture("other-")
        with patch.dict(os.environ, HOME=str(other)):
            self.refused()
        self.assertEqual(list(other.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
