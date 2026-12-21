"""Exercise both registry writers in the same disposable HOME. No live services."""
from contextlib import ExitStack, contextmanager
from copy import deepcopy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture
from test_org_release_check import PendingRequest, db, policy, stop
import test_release
import maint_history_checks as checks

SOURCE = Path(__file__).resolve().parents[1]
release = test_release.release
# An offline, inert source fixture derived from the preceding writer snapshot.
# Shared files must be byte-identical to that snapshot.
PREVIOUS = {
    "lib/maintenance_mounts.py": [
        "lib/maintenance_mounts.py",
        "eabf19da13edc643509f9e8adad839a46a5ae2edbd15489f72005ac23ba809aa"
    ],
    "orca/lib/grant_binding.py": [
        "orca/lib/grant_binding.py",
        "5d6cc762aa6d14cfffbf232e7e3aec23b157378048071e826ebd9e252c37b8f0"
    ],
    "orca/lib/grant_dispatch.py": [
        "tests/fixtures/previous/orca/lib/grant_dispatch.py.fixture",
        "32bed79a70fedfa649db72c48187486baf935b2d63a8c2e2b563a597eae5b8c9"
    ],
    "orca/lib/grant_launch.py": [
        "tests/fixtures/previous/orca/lib/grant_launch.py.fixture",
        "5166d11da75e562600e8ee4cffee2c0fec7705a30787b7e3867561830da091f1"
    ],
    "orca/lib/grant_paths.py": [
        "orca/lib/grant_paths.py",
        "7e7def3550e286c3c8f768241667f3c6ff29ef5cc993fe971730cd1ff3b3d35d"
    ],
    "orca/lib/lead_ui.py": [
        "tests/fixtures/previous/orca/lib/lead_ui.py.fixture",
        "4ed65009a42487c15309b454d6a799eedb339c4f0536e2b7dc80f877528dff5e"
    ],
    "orca/lib/org_cli.py": [
        "tests/fixtures/previous/orca/lib/org_cli.py.fixture",
        "8d252d076a0a8e491a35ec29da0d0a93e3586d663d85f463af3c025825f22602"
    ],
    "orca/lib/org_continue.py": [
        "tests/fixtures/previous/orca/lib/org_continue.py.fixture",
        "b346d32beb9650175d43530d04706a0ecc7ac8e1911c0019c6270c5dd6217c6a"
    ],
    "orca/lib/org_guide.py": [
        "tests/fixtures/previous/orca/lib/org_guide.py.fixture",
        "1cb1f77ebb826e1ead828e7f6dd3b458a21644273b36a7aa2b4444b9496cdbcc"
    ],
    "orca/lib/org_handover.py": [
        "tests/fixtures/previous/orca/lib/org_handover.py.fixture",
        "d70f2913182909bae1eeaba271fb2a6a688decbda3321812b6656fd992be6bf1"
    ],
    "orca/lib/org_mail.py": [
        "tests/fixtures/previous/orca/lib/org_mail.py.fixture",
        "0663ddac0731fd00aa6309b9c1346f6501162fa95dc43ac317713e7b564d7096"
    ],
    "orca/lib/org_policy.py": [
        "tests/fixtures/previous/orca/lib/org_policy.py.fixture",
        "1d7d0ae4a9aa2e11f341bd2200cbfca2ac240b9bedc5d4513d57e699e38c90c0"
    ],
    "orca/lib/org_recovery.py": [
        "tests/fixtures/previous/orca/lib/org_recovery.py.fixture",
        "7010da81f2879ca289899d7f5097a9c078b82730021d61988d095e56e1d57bae"
    ],
    "orca/lib/org_review.py": [
        "tests/fixtures/previous/orca/lib/org_review.py.fixture",
        "b22ddaa99c25b2371b47e666f4eaca28e3c0507612f2e434755fefef8b51330e"
    ],
    "orca/lib/org_spawn.py": [
        "tests/fixtures/previous/orca/lib/org_spawn.py.fixture",
        "51cb767d386295c37f609eb1fa25a23a5ca9fd48c0aba22a6731f4906e79c8e8"
    ],
    "orca/lib/org_state.py": [
        "tests/fixtures/previous/orca/lib/org_state.py.fixture",
        "acb8daa48f763790bf3a227b4d6e70d41f53736c98fa893d5c1fb673d7a10569"
    ],
    "orca/lib/org_stop.py": [
        "tests/fixtures/previous/orca/lib/org_stop.py.fixture",
        "68b970a037c8dfb7c1192507a7c98f5644ae3e2cdcd63d120297aab737b2cbd7"
    ],
    "orca/lib/session_probe.py": [
        "tests/fixtures/previous/orca/lib/session_probe.py.fixture",
        "857a65d2a7bdff493860831fc9544588766147a02dbd26ed6514ff2afdd4ec95"
    ],
    "orca/lib/worktree_create.py": [
        "orca/lib/worktree_create.py",
        "5da51d11c23dcd9e720efdc3f4354248ba363ee4fdc51b9a1c2eaaa1345ec949"
    ],
    "orca/lib/worktree_dispatch.py": [
        "tests/fixtures/previous/orca/lib/worktree_dispatch.py.fixture",
        "307b082ac1ba25c8ec158b4dbbfdeaa83fe600940249b688652b2d5a78bababb"
    ],
    "orca/lib/worktree_host.py": [
        "tests/fixtures/previous/orca/lib/worktree_host.py.fixture",
        "0aa677c56f188f5d71a245a1bc6008bdfde9c7351e9a8b89a5b26afa774c7723"
    ],
    "orca/lib/worktrees.py": [
        "orca/lib/worktrees.py",
        "902b0d17f7d4666995a623d50b6dc5a6ff0221a610a489391b6f2448441b4411"
    ]
}


def export_previous():
    root = new_fixture("previous-")
    for name, (local, expected) in PREVIOUS.items():
        src = SOURCE / local
        data = src.read_bytes()
        if src.resolve() != src or hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("changed previous-writer fixture")
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    return root / "orca/lib"


class Versions(PendingRequest):
    @classmethod
    def setUpClass(cls):
        cls.previous = export_previous()

    def setUp(self):
        # Reuse the release transaction's two real Git checkouts and fake A/B/C.
        self.switch = test_release.Release()
        self.addCleanup(self.switch.doCleanups)
        self.switch.setUp()
        super().setUp()
        self.registry = self.home / ".config/ccbox/team/registry.json"
        self.d["pid"] = 1001
        self.w["pid"] = 1002

    @contextmanager
    def previous_code(self):
        # Both generations use unqualified imports, including inside functions.
        with patch.dict(sys.modules), patch.object(sys, "path", [str(self.previous), *sys.path]):
            for script in self.previous.glob("*.py"):
                sys.modules.pop(script.stem, None)
            sys.modules.pop("maintenance_mounts", None)
            import org_state as old
            import org_stop as legacy
            self.assertEqual(old.ROOT, self.previous.parents[1])
            self.assertEqual(Path(legacy.__file__).parent, self.previous)
            with patch.object(legacy, "Local", return_value=self.host), \
                    patch.object(legacy, "cid_for", self.cid):
                yield old, legacy

    def sweep(self, module, *gone):
        def probe(pid, signal):
            self.assertEqual(signal, 0)
            if pid in gone:
                raise ProcessLookupError
        module.commit(self.s)
        with module.locked() as state, patch.object(os, "kill", probe), \
                patch.object(module, "marked", return_value=True):
            module.stale(state)
        with db.locked() as loaded:
            self.s = self.host.team = loaded
            self.d, self.w = (loaded["sessions"][key] for key in ("D", "W"))

    def test_previous_writer_first_loses_departure(self):
        self.host.exit("dW", state="succeeded")
        other = self.host.add("A", "worker")
        other.update(root=str(self.previous.parents[1]), priv=str(self.home), pid=1003)
        with self.previous_code() as (old, _):
            self.sweep(old, self.w["pid"])
        self.assertEqual(self.s["sessions"]["A"]["status"], "active")
        self.assertEqual(self.w["status"], "lost")
        self.assertNotIn("departure", self.w)
        self.assertIn("previousEpoch", self.w["recovery"])
        self.sweep(db, self.w["pid"])
        self.reject()
        self.assertNotIn("departure", self.w)

    def test_new_writer_first_preserves_departure(self):
        self.host.exit("dW", state="succeeded")
        self.sweep(db, self.w["pid"])
        before = deepcopy(self.w["departure"])
        with self.previous_code() as (old, _):
            self.sweep(old, self.w["pid"])
        self.assertEqual(before, self.w["departure"])
        self.assertFalse(self.observe()["receiptConfirmed"])
        self.no_send()

    def test_previous_writer_first_lost_manager_and_worker(self):
        self.issue()
        self.host.exit("dW", state="succeeded")
        with self.previous_code() as (old, _):
            self.sweep(old, self.d["pid"], self.w["pid"])
        self.assertNotIn("departure", self.d)
        self.assertNotIn("departure", self.w)
        self.blocked()

    def request(self, stage):
        args = ["orchestration", stop.RELEASE, "--dispatch", "dW"]
        stop.begin(self.s, self.d, self.host, stop.RELEASE, "dW", self.info, args)
        self.d["busy"] = True
        if stage == "prepared":
            return
        stop.issue(self.s, self.d, stop.RELEASE, "dW", "term_W", "resourceW",
                   self.w["instance"], self.w["cid"], "0")
        if stage == "receipt":
            result = dict(dispatchId="dW", state="released", processAction="closed_agent_terminal",
                          mutation=dict(requestId="original", replayed=False))
            (self.home / "main.out").write_text(json.dumps(
                dict(ok=True, _meta=dict(runtimeId=self.host.runtime), result=result)))
            stop.finish(self.s, self.d, "receipt")
        if stage != "issued":
            stop.end(self.s, self.d)
            self.d.pop("busy")
        self.exit()
        policy.depart(self.s, "D", "lost")

    def test_unguarded_previous_stop_check_discards_receipt(self):
        self.request("receipt")
        self.assertEqual(self.d["stopPlan"]["releaseReceipt"], "released")
        db.commit(self.s)
        with self.previous_code() as (old, legacy):
            with old.locked() as state:
                self.assertFalse(legacy.reconcile(state, "D")["receiptConfirmed"])
        with db.locked() as state:
            self.assertNotIn("stopPlan", state["sessions"]["D"])
            self.assertNotIn("stopFence", state["sessions"]["W"])
            self.assertNotIn("lastCloseout", state["sessions"]["W"])
        self.no_send()

    def refusal(self, rollback):
        db.commit(self.s)
        before = self.registry.read_bytes()
        tx = self.switch
        for apply in (False, True):
            with self.assertRaises(release.Refused):
                if rollback:
                    release.rollback(tx.link, tx.new, tx.record, apply)
                else:
                    tx.publish(apply)
            self.assertEqual(self.registry.read_bytes(), before)
            self.assertEqual(tx.link.resolve(), (tx.new if rollback else tx.old) / "ccbox")
            self.assertEqual(tx.record.exists(), rollback)
        self.no_send()

    def test_deployment_blocks_live_previous_writer_before_sample(self):
        self.s["sessions"] = {"D": self.d}
        self.d.update(role="worker", root=str(self.switch.old))
        self.refusal(False)
        self.switch.gate.assert_not_called()

    def test_deployment_rechecks_after_sample(self):
        db.commit(db.initial())
        self.switch.gate.side_effect = lambda *args: db.commit(self.s)
        with self.assertRaises(release.Refused):
            self.switch.publish(False)
        self.switch.gate.assert_called_once_with(self.switch.new, "run_test")
        self.assertEqual(self.switch.link.resolve(), self.switch.old / "ccbox")
        self.assertFalse(self.switch.record.exists())

    def test_apply_rechecks_after_sample(self):
        db.commit(db.initial())
        self.switch.gate.side_effect = lambda *args: db.commit(self.s)
        with self.assertRaises(release.Refused):
            self.switch.publish(True)
        self.switch.gate.assert_called_once_with(self.switch.new, "run_test")
        self.assertEqual(self.switch.link.resolve(), self.switch.old / "ccbox")
        self.assertFalse(self.switch.record.exists())

    def test_both_exchanges_exclude_registry_writers(self):
        db.commit(db.initial())
        replace = release.replace_link
        def inspect(*args):
            fd = os.open(self.registry.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
            replace(*args)
        with patch.object(release, "replace_link", side_effect=inspect) as observed:
            self.switch.publish()
            self.switch.restore()
        self.assertEqual(observed.call_count, 2)

    def test_malformed_registry_never_treated_as_absent(self):
        db.commit(self.s)
        self.registry.write_bytes(b"{")
        with self.assertRaises(release.Refused):
            self.switch.publish()
        self.switch.gate.assert_not_called()
        self.assertEqual(self.registry.read_bytes(), b"{")

    def test_registry_disappearing_during_sample_is_not_a_fresh_install(self):
        db.commit(db.initial())
        self.switch.gate.side_effect = lambda *args: self.registry.rename(self.home / "interrupted")
        with self.assertRaises(release.Refused):
            self.switch.publish()
        self.switch.gate.assert_called_once_with(self.switch.new, "run_test")
        self.assertFalse(self.switch.record.exists())
        self.assertFalse(self.registry.exists())

    def test_deployment_blocks_pending_starts_and_fences_without_live_rows(self):
        with self.previous_code() as (old, _):
            self.sweep(old, self.d["pid"], self.w["pid"])
        for key, value in (("stopFence", "request"), ("stopPlan", {"phase": "unknown"})):
            with patch.dict(self.w, {key: value}):
                self.refusal(False)
        for stage in ("pending", "authorized"):
            with patch.dict(self.s["starts"], {"ticket": {"state": stage}}):
                self.refusal(False)
        self.s["reviews"] = [dict(pending=dict(action="approve", request="unknown"))]
        self.refusal(False)

    @contextmanager
    def external_sample(self):
        """A private, pipe-owned live process, without a ccbox registration.

        Only sample acquisition is synthetic. Reuse the existing fingerprint
        checker and the real release transaction on the two temporary checkouts.
        """
        original = dict(runtime="fixture", terminal="term_external", incarnation="pty:1",
                        coordinator="term_admin", coordinatorInstance="pty:2", consumerGeneration=1,
                        run="run_test", task="task_case", dispatch="ctx_a", owner="ctx_a",
                        resource="slot", requestDigest="a" * 64, exactWorker=True, live=True, ready=True)
        observed = dict(original, connection=2)
        with subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              env={"HOME": str(self.home)}, cwd=self.home) as peer:
            def verify(candidate, run):
                self.assertEqual(candidate, self.switch.new)
                self.assertEqual(run, original["run"])
                self.assertNotIn(original["terminal"],
                                 [row["term"] for row in self.s["sessions"].values()])
                now = dict(observed, live=peer.poll() is None)
                release.require(checks.compare_sample(original, now), "external sample lost or changed")

            def rollback_in_window(expected=None):
                verify(self.switch.new, original["run"])
                if expected is not None:
                    with release.transition():
                        release.require(self.registry.read_bytes() == expected, "registry drift")
                self.switch.restore()

            self.switch.gate.side_effect = verify
            yield peer, observed, rollback_in_window

    def drain_previous(self):
        # Exercise a normal previous writer departure, not a forced stale sweep.
        self.s["sessions"] = {"D": self.d}
        self.d.update(root=str(self.previous.parents[1]), role="worker")
        self.d.pop("reader")
        db.commit(self.s)
        self.refusal(False)
        self.switch.gate.assert_not_called()
        with self.previous_code() as (old, _):
            old.policy.depart(self.s, "D", "closed")
            old.commit(self.s)
        self.assertNotIn("departure", self.d)
        return self.registry.read_bytes()

    def test_same_external_sample_across_drain_temporary_exchange_and_return(self):
        tx = self.switch
        with self.external_sample() as (peer, now, restore):
            before = self.drain_previous()
            tx.publish(False)
            now["connection"] += 1
            tx.publish()
            record = tx.record.read_bytes()
            self.assertEqual(json.loads(record)["after"], tx.rev)
            self.assertEqual(tx.link.resolve(), tx.new / "ccbox")
            # Window-level live recheck. The rollback tool itself deliberately
            # requires the original rollback record, not a fresh A/B/C collection.
            with patch.dict(now, requestDigest="b" * 64):
                with self.assertRaisesRegex(release.Refused, "external sample"):
                    restore(before)
                self.assertEqual(tx.link.resolve(), tx.new / "ccbox")
                self.assertEqual(tx.record.read_bytes(), record)
            restore(before)
            self.assertEqual(tx.link.resolve(), tx.old / "ccbox")
            self.assertEqual(tx.record.read_bytes(), record)
            self.assertEqual(self.registry.read_bytes(), before)
            self.assertIsNone(peer.poll())
        self.assertEqual(peer.returncode, 0)

    def test_external_sample_expires_after_preview(self):
        tx = self.switch
        with self.external_sample() as (peer, now, _):
            before = self.drain_previous()
            tx.publish(False)
            with patch.dict(now, consumerGeneration=2):
                with self.assertRaisesRegex(release.Refused, "external sample"):
                    tx.publish()
            peer.stdin.close()
            self.assertEqual(peer.wait(timeout=3), 0)
            with self.assertRaisesRegex(release.Refused, "external sample"):
                tx.publish()
            self.assertEqual(tx.link.resolve(), tx.old / "ccbox")
            self.assertFalse(tx.record.exists())
            self.assertEqual(self.registry.read_bytes(), before)

    def test_still_drained_registry_drift_during_external_check(self):
        tx = self.switch
        with self.external_sample():
            self.drain_previous()
            verify = tx.gate.side_effect

            def drift(*args):
                verify(*args)
                self.s["version"] += 1
                db.commit(self.s)
            tx.gate.side_effect = drift
            with self.assertRaisesRegex(release.Refused, "登记发生变化"):
                tx.publish()
            self.assertFalse(tx.record.exists())
            self.assertEqual(tx.link.resolve(), tx.old / "ccbox")
            self.assertEqual(json.loads(self.registry.read_bytes()), self.s)

    def diagnosis(self, code):
        # Run the actual no-argument reader in a separate process with this
        # fixture's HOME. No credential variables, runtime path or real CLI.
        env = dict(HOME=str(self.home), TMPDIR=str(self.home), PATH="/usr/bin:/bin")
        p = subprocess.run([sys.executable, "-ISB", SOURCE / "tools/release_diagnose.py"],
                           cwd=self.home, capture_output=True, text=True, timeout=5, env=env)
        self.assertEqual((p.returncode, p.stderr), (code, ""))
        for private in ("confidential-job", "sensitive", "secret-message", "term_D", "rD", str(self.home)):
            self.assertNotIn(private, p.stdout)
        answer = json.loads(p.stdout)
        self.assertEqual(answer["live"], "未核验")
        return answer

    def test_diagnosis_absent_bad_busy_and_symlink_are_not_clear(self):
        self.diagnosis(2)
        self.assertFalse((self.home / ".config").exists())
        db.store()
        self.diagnosis(2)
        self.assertFalse(self.registry.exists())
        self.registry.write_bytes(b"{")
        self.diagnosis(2)
        self.assertEqual(self.registry.read_bytes(), b"{")
        self.registry.rename(self.home / "bad")
        self.registry.symlink_to(self.home / "bad")
        self.diagnosis(2)
        self.assertTrue(self.registry.is_symlink())
        self.registry.unlink()
        db.commit(db.initial())
        with db.locked():
            self.diagnosis(2)
        self.assertEqual(self.diagnosis(0)["blockers"], [])

    def test_diagnosis_enumerates_all_subjects_without_sweep_or_write(self):
        import release_diagnose as diag
        self.previous_loss(job="working", review="returned")
        self.s["starts"]["secret-ticket"] = dict(state="pending")
        self.s["sessions"]["D"].update(stopPlan=dict(phase="unknown"))
        db.commit(self.s)
        saved = self.registry.read_bytes()
        snapshot = {p.name: (p.stat().st_ino, p.stat().st_mtime_ns) for p in self.registry.parent.iterdir()}
        with patch.object(diag.release.team, "stale", side_effect=AssertionError), \
                patch.object(diag.release.team, "commit", side_effect=AssertionError), \
                patch.object(diag.release.team, "Local", side_effect=AssertionError), \
                patch.object(diag.release, "drained", wraps=diag.release.drained) as gate, \
                patch.object(diag.release, "dependencies", wraps=diag.release.dependencies) as checks:
            answer = diag.read()
            gate.assert_called_once_with(self.s)
            self.assertEqual(checks.call_count, 6)
        self.assertEqual(answer, self.diagnosis(1))
        self.assertEqual({v["reason"] for v in answer["blockers"]},
                         {"独立任务未结", "退回未结", "启动票据未结", "仍在职、归属或收尾未确认"})
        self.assertEqual(saved, self.registry.read_bytes())
        self.assertEqual(snapshot, {p.name: (p.stat().st_ino, p.stat().st_mtime_ns)
                                    for p in self.registry.parent.iterdir()})
        self.no_send()

    def test_diagnosis_old_writer_and_static_history_are_distinct(self):
        with self.original_sessions(independent=True) as (old, prior):
            saved = self.registry.read_bytes()
            report = self.diagnosis(1)
            self.assertEqual(len(report["blockers"]), 3)
            self.assertEqual(saved, self.registry.read_bytes())
            prior.operate(self.s, "W", ["complete", "sensitive"])
            prior.operate(self.s, "D", ["accept", "W"])
            self.sweep(old, self.w["pid"], self.d["pid"])
            before = self.registry.read_bytes()
            self.assertEqual(self.diagnosis(0)["blockers"], [])
            self.assertEqual(before, self.registry.read_bytes())

    def test_rollback_in_window_rechecks_drift_and_expiry(self):
        tx = self.switch
        with self.external_sample() as (peer, observed, restore):
            self.drain_previous()
            tx.publish()
            before = self.registry.read_bytes()
            record = tx.record.read_bytes()
            with patch.dict(observed, incarnation="other"):
                with self.assertRaisesRegex(release.Refused, "external sample"):
                    restore(before)
            # A new writer fails the actual rollback gate independently.
            with patch.dict(self.d, status="active"):
                db.commit(self.s)
                with self.assertRaisesRegex(release.Refused, "仍有在职"):
                    tx.restore()
            # Even a still-drained but changed snapshot must stop the
            # operator's rehearsal. The rollback tool checks current state.
            self.s["version"] += 1
            db.commit(self.s)
            with self.assertRaisesRegex(release.Refused, "registry drift"):
                restore(before)
            peer.stdin.close()
            self.assertEqual(peer.wait(timeout=3), 0)
            with self.assertRaisesRegex(release.Refused, "external sample"):
                restore(self.registry.read_bytes())
            self.assertEqual(tx.link.resolve(), tx.new / "ccbox")
            self.assertEqual(tx.record.read_bytes(), record)
        self.no_send()

    def rollback_entry(self):
        """Create a separate, real temporary rollback record before introducing legacy dependencies."""
        tx = self.switch
        self.back = self.home / "ccbox"
        self.back.symlink_to(tx.old / "ccbox")
        self.record = self.home / "rollback.json"
        db.commit(db.initial())
        release.deploy(self.back, tx.old, tx.new, tx.rev, "run_test", self.record, True)

    def block_both(self, text):
        tx = self.switch
        saved, record = self.registry.read_bytes(), self.record.read_bytes()
        item, = self.diagnosis(1)["blockers"]
        self.assertEqual(item["actor"], "Owner 单独评审")
        if text == "独立任务":
            self.assertEqual(item["job"], self.w["job"]["state"])
            self.assertEqual(item["status"], self.w["status"])
        else:
            self.assertEqual(item["reason"], "退回未结" if self.s["reviews"][0]["returned"] else "审核未批准")
            self.assertEqual(item["mailTransferred"], "A" in self.s["sessions"])
        gate_calls = tx.gate.call_count
        for apply in (False, True):
            with self.assertRaisesRegex(release.Refused, text):
                tx.publish(apply)
            with self.assertRaisesRegex(release.Refused, text):
                release.rollback(self.back, tx.new, self.record, apply)
        self.assertEqual(self.back.resolve(), tx.new / "ccbox")
        self.assertEqual(tx.link.resolve(), tx.old / "ccbox")
        self.assertEqual(self.registry.read_bytes(), saved)
        self.assertEqual(self.record.read_bytes(), record)
        self.assertFalse(tx.record.exists())
        self.assertEqual(gate_calls, tx.gate.call_count)

    def original_marker(self, old, row):
        priv = self.home / ("ccbox-orca." + row["id"])
        priv.mkdir(mode=0o700)
        row.update(root=str(old.ROOT), project=str(self.home), priv=str(priv), branch="main",
                   device=self.home.stat().st_dev, inode=self.home.stat().st_ino)
        for field, name in (("id", "team-id"), ("pid", "pid"), ("cid", "cid")):
            (priv / name).write_text(str(row[field]))
        old.badge(row)

    @contextmanager
    def original_sessions(self, independent=False, receiver=False):
        """Real old authority, storage, marker, acceptance, review and departure logic.
        Only external processes, Docker, Git identities and native RPC are fixtures.
        """
        with self.previous_code() as (old, _), ExitStack() as stack:
            import org_cli as prior
            self.assertEqual(Path(prior.__file__).parent, self.previous)
            self.s = self.host.team = dict(old.initial(), sessions=self.s["sessions"])
            if independent:
                self.w.update(native=False, custody=None, job=dict(id="confidential-job", state="working"))
                self.d.pop("reader")
            if receiver:
                self.host.add("A", "leader").update(pid=1003, cid="3"*64)
            for row in self.s["sessions"].values():
                self.original_marker(old, row)

            def lookup(row):
                return self.host, dict(instanceId=row["worktree"], branch=row["branch"])
            def native(term):
                return next(v["custody"] for v in self.s["sessions"].values() if v["term"] == term)
            def probe(pid, signal):
                self.assertEqual(signal, 0)
                self.assertIn(pid, (1001, 1002, 1003))
            def stop_container(host, *args):
                self.assertEqual(args, ("stop", "-t", "5", self.w["cid"]))
                self.assertEqual(host.containers.pop(self.w["term"]), self.w["cid"])
            self.host.native = native
            for mod, name, value in ((old, "lookup", lookup), (os, "kill", probe),
                                     (prior, "Local", lambda *_: self.host), (prior, "cid_for", self.cid),
                                     (prior, "docker", stop_container)):
                stack.enter_context(patch.object(mod, name, value))
            old.commit(self.s)
            yield old, prior

    def test_previous_active_job_can_be_submitted_accepted_closed_and_upgraded(self):
        with self.original_sessions(independent=True) as (old, prior):
            with self.assertRaises(old.Refused):
                prior.operate(self.s, "D", ["accept", "W"])
            prior.operate(self.s, "W", ["complete", "sensitive delivery"])
            accepted = prior.operate(self.s, "D", ["accept", "W"])
            self.assertEqual((accepted["state"], accepted["acceptedBy"]), ("accepted", "D"))
            self.assertEqual(prior.operate(self.s, "D", ["close", "W"]), dict(closed=["W"]))
            self.sweep(old, self.d["pid"])
            self.assertNotIn("departure", self.w)
            self.assertEqual(self.w["job"]["report"], "sensitive delivery")
        self.inert_switch()

    def previous_job(self, submitted, direct_close=False):
        from org_cli import resolve
        self.rollback_entry()
        with self.original_sessions(independent=True) as (old, prior):
            if submitted:
                prior.operate(self.s, "W", ["complete", "sensitive delivery"])
            job = deepcopy(self.w["job"])
            self.assertEqual(job["state"], "submitted" if submitted else "working")
            if direct_close:
                prior.operate(self.s, "D", ["close", "W"])
            else:
                self.host.containers.pop("term_W")
                self.sweep(old, self.w["pid"])
                self.assertEqual(self.w["status"], "lost")
                self.assertNotIn("departure", self.w)
                with self.assertRaises(old.Refused):
                    prior.operate(self.s, "D", ["accept", "W"])
                if submitted:
                    self.assertEqual(prior.recovery.decide(self.s, self.w)[:2], ("blocked", "已交付"))
                self.sweep(old, self.d["pid"])
                self.block_both("独立任务")
                with self.assertRaisesRegex(db.Refused, "旧桥"):
                    resolve(self.s, "W", job["id"])
                self.assertEqual(prior.operate(self.s, None, ["resolve", "W"]), dict(retired="W"))
            self.assertEqual(self.w["status"], "closed")
            self.assertNotIn("departure", self.w)
            self.assertEqual(self.w["job"], job)
            self.assertEqual(prior.recovery.decide(self.s, self.w)[:2], ("blocked", "已回收"))
            self.sweep(old, self.d["pid"])
            self.block_both("独立任务")
        with self.assertRaises(db.Refused):
            resolve(self.s, "W", job["id"])
        self.assertEqual(self.w["job"], job)
        self.no_send()

    def test_previous_working_lost_then_resolve_keeps_both_gates_closed(self):
        self.previous_job(False)

    def test_previous_submission_lost_then_resolve_keeps_both_gates_closed(self):
        self.previous_job(True)

    def test_previous_direct_close_keeps_working(self):
        self.previous_job(False, direct_close=True)

    def test_previous_direct_close_keeps_submission(self):
        self.previous_job(True, direct_close=True)

    def test_previous_file_handoff_does_not_transfer_working_job(self):
        self.rollback_entry()
        with self.original_sessions(independent=True, receiver=True) as (old, prior):
            new = self.s["sessions"]["A"]
            new.update(role="worker", agent="codex", created=12, recovery=dict(
                engine="engine", verified=True, sessionId="00000000-0000-7000-8000-000000000002"))
            old.badge(new)
            self.w["recovery"].update(exitCode=7, exitAt=10, sessionId="00000000-0000-7000-8000-000000000001")
            self.sweep(old, self.w["pid"], self.d["pid"])
            with patch.object(prior.recovery, "probe", return_value=dict(verified=True)), \
                    patch.object(prior.recovery, "evidence",
                                 side_effect=lambda _host, row: "exited" if row["id"] == "W" else "active"):
                result = prior.operate(self.s, None, ["handoff", "W", "A"])
            self.assertEqual(result["state"], "handoff")
            self.assertNotIn("job", self.s["sessions"]["A"])
            self.assertEqual(self.w["job"]["state"], "working")
            self.sweep(old, 1003)
            self.block_both("独立任务")

    def legacy_rpc(self):
        """Only synthetic native effects. The old bridge must bind each to a persisted request."""
        self.mutations = []
        self.task.update(spec="sensitive spec", status="ready", result=None,
                         created_by_terminal_handle=self.d["term"],
                         created_by_process_incarnation=self.d["instance"], created_by_run_generation=1)
        original = self.host.call

        def call(family, command, *args):
            def arg(name):
                return args[args.index(name) + 1]
            if command == "run-current" and self.run["coordinator_handle"] != arg("--from"):
                return dict(run=None)
            if command == "dispatch-show":
                dispatch = self.host.workers[self.latest]["dispatch"]
                return dict(dispatch=dict(id=self.latest, run_id=dispatch["runId"], task_id=dispatch["taskId"],
                                          creator_handle=self.d["term"], status=dispatch["status"],
                                          assignee_handle=dispatch["assigneeHandle"],
                                          process_incarnation=dispatch["processIncarnation"]))
            if command not in ("task-create", "task-update", "run-use"):
                return original(family, command, *args)
            self.assertEqual(family, "orchestration")
            logged = json.loads(self.registry.read_bytes())
            request = arg("--retry-request")
            if command == "run-use":
                self.assertEqual(logged["sessions"]["D"]["transfer"]["request"], request)
                self.assertIsNone(self.run["coordinator_handle"])
                self.assertEqual(arg("--from"), "term_A")
                self.run.update(coordinator_handle="term_A", consumer_generation=3)
            else:
                self.assertEqual(logged["reviews"][0]["pending"]["request"], request)
                self.assertEqual(arg("--from"), "term_D")
                if command == "task-create":
                    self.assertEqual(len(self.tasks), 1)
                    self.tasks.append(dict(self.task, id="gate", spec=arg("--spec"), status="pending",
                                           deps=arg("--deps"), dispatch_id=None))
                else:
                    row, = [t for t in self.tasks if t["id"] == arg("--id")]
                    row.update(status=arg("--status"), result=arg("--result"))
            self.mutations.append(command)
            return dict(mutation=dict(requestId=request))

        self.host.call = call

    def submitted_review(self, prior, returned=False):
        self.legacy_rpc()
        opened = prior.operate(self.s, "D", ["review", "open", "tW"])
        self.assertEqual(opened["reviewStatus"], "pending")
        self.tasks[1].update(status="ready")
        self.task.update(status="completed", result=json.dumps(dict(
            messageId="secret-message", reportedBy="term_W", completedBy="term_W",
            outcome="succeeded", provenance="worker_report")))
        if returned:
            prior.operate(self.s, "D", ["review", "return", "gate", "dW", "sensitive reason"])
        pin, = self.s["reviews"]
        self.assertNotIn("pending", pin)
        self.assertNotIn("approved", pin)
        self.assertEqual(pin["returned"], {"dW": "secret-message"} if returned else {})
        return deepcopy(pin)

    def orphaned_review(self, returned, transfer):
        import org_review as candidate
        self.rollback_entry()
        with self.original_sessions(receiver=transfer) as (old, prior):
            pin = self.submitted_review(prior, returned)
            saved = self.registry.read_bytes()
            with self.assertRaisesRegex(db.Refused, "版本不同"):
                candidate.review(self.s, self.d, ["approve", "gate", "dW"])
            self.assertEqual(saved, self.registry.read_bytes())
            self.host.exit("dW", state="succeeded")
            self.sweep(old, self.d["pid"], self.w["pid"])
            self.run.update(coordinator_handle=None, consumer_generation=2)
            self.assertNotIn("departure", self.d)
            self.assertEqual(self.d["status"], "lost")
            approval = ["review", "approve", "gate", "dW"]
            with self.assertRaisesRegex(old.Refused, "会话已结束"):
                prior.operate(self.s, "D", approval)
            if transfer:
                receipt = prior.operate(self.s, None, ["transfer-mail", "D", "A", "rD"])
                self.assertEqual((receipt["reader"], receipt["generation"]), ("A", 3))
                self.assertEqual(self.s["sessions"]["A"]["inheritedMail"], "rD")
                self.assertNotIn("reader", self.d)
                for action in (approval, ["review", "recover", "tW"], ["review", "show", "tW"]):
                    with self.assertRaisesRegex(old.Refused, "仅现任主管"):
                        prior.operate(self.s, "A", action)
                self.sweep(old, 1003)
            self.assertEqual(self.s["reviews"], [pin])
            self.assertEqual(self.mutations, ["task-create"] + ["task-update"]*returned + ["run-use"]*transfer)
            self.block_both("未结审核")
        self.no_send()

    def test_previous_unapproved_manager_lost(self):
        self.orphaned_review(False, False)

    def test_previous_return_manager_lost(self):
        self.orphaned_review(True, False)

    def test_previous_unapproved_mail_transferred(self):
        self.orphaned_review(False, True)

    def test_previous_return_mail_transferred(self):
        self.orphaned_review(True, True)

    def test_previous_return_then_original_manager_accepts_only_redelivery(self):
        with self.original_sessions() as (old, prior):
            self.submitted_review(prior, returned=True)
            self.host.exit("dW", state="succeeded")
            self.sweep(old, self.w["pid"])
            # Check the old policy. The native second dispatch itself is synthetic.
            prior.org_review.guard(self.s, self.d, self.host,
                                   ["orchestration", "worker-start", "--task", "tW", "--keep-open"])
            peer = self.host.add("V", "worker", "D")
            peer.update(pid=1003, cid="3"*64, recovery=dict(source="container", engine="engine"))
            peer["custody"]["task"] = "tW"
            self.original_marker(old, peer)
            self.latest = "dV"
            info = self.host.workers["dV"]
            info["dispatch"].update(taskId="tW", status="completed")
            info["worker"]["state"] = "succeeded"
            self.task.update(status="completed", dispatch_id="dV", result=json.dumps(dict(
                messageId="new-message", reportedBy="term_V", completedBy="term_V",
                outcome="succeeded", provenance="worker_report")))
            with self.assertRaises(old.Refused):
                prior.operate(self.s, "D", ["review", "approve", "gate", "dW"])
            prior.operate(self.s, "D", ["review", "approve", "gate", "dV"])
            pin, = self.s["reviews"]
            self.assertEqual(pin["returned"], {"dW": "secret-message"})
            self.assertTrue(pin["approved"].startswith("ccbox approve dV "))
            self.assertEqual(self.mutations, ["task-create", "task-update", "task-update"])
            self.host.exit("dV", state="succeeded")
            self.sweep(old, self.d["pid"], 1003)
        self.inert_switch()

    def inert_switch(self):
        before = self.registry.read_bytes()
        self.assertEqual(self.diagnosis(0)["blockers"], [])
        self.switch.publish()
        self.switch.restore()
        self.assertEqual(before, self.registry.read_bytes())
        self.no_send()

    def test_previous_original_approval_is_static_after_departure(self):
        with self.original_sessions() as (old, prior):
            self.submitted_review(prior)
            accepted = prior.operate(self.s, "D", ["review", "approve", "gate", "dW"])
            self.assertEqual(accepted["reviewStatus"], "completed")
            self.assertEqual(self.mutations, ["task-create", "task-update"])
            pin, = self.s["reviews"]
            self.assertTrue(pin["approved"].startswith("ccbox approve dW "))
            self.assertNotIn("decision", pin)
            self.host.exit("dW", state="succeeded")
            self.sweep(old, self.w["pid"], self.d["pid"])
        self.inert_switch()

    def previous_loss(self, *, job=None, review=None):
        # Let previous writer create the lost rows. Its records never had departure
        # or a review decision digest. Do not make them look like new rows.
        for row in (self.d, self.w):
            row["root"] = str(self.previous.parents[1])
        if job:
            self.w.update(native=False, custody=None, job=dict(id="standalone", state=job))
            if job != "working":
                self.w["job"]["report"] = "synthetic delivery"
        if review:
            pin = dict(manager="D", runtime=self.d["runtime"], generation=1,
                       runId="rD", taskId="tW", reviewId="gate", returned={})
            if review == "returned":
                pin["returned"]["dW"] = "msg"
            if review == "approved":
                pin["approved"] = "ccbox approve dW 00000000-0000-7000-8000-000000000001"
            self.s["reviews"] = [pin]
        with self.previous_code() as (old, _):
            self.sweep(old, self.d["pid"], self.w["pid"])
        for row in (self.d, self.w):
            self.assertEqual(row["status"], "lost")
            self.assertNotIn("departure", row)

    def test_legacy_working_job_blocks_upgrade(self):
        self.previous_loss(job="working")
        self.refusal(False)
        self.switch.gate.assert_not_called()

    def test_legacy_submitted_delivery_blocks_rollback(self):
        db.commit(db.initial())
        self.switch.publish()
        self.previous_loss(job="submitted")
        self.refusal(True)
        self.assertEqual(self.w["job"]["report"], "synthetic delivery")

    def test_legacy_open_review_blocks_upgrade_without_a_pending_request(self):
        self.previous_loss(review="open")
        self.assertNotIn("pending", self.s["reviews"][0])
        self.refusal(False)
        self.switch.gate.assert_not_called()

    def test_legacy_return_blocks_rollback_without_a_pending_request(self):
        db.commit(db.initial())
        self.switch.publish()
        self.previous_loss(review="returned")
        self.refusal(True)

    def inert_history(self, **fields):
        self.previous_loss(**fields)
        self.inert_switch()

    def test_legacy_approved_history_is_inert(self):
        self.inert_history(review="approved")

    def test_legacy_accepted_history_is_inert(self):
        self.inert_history(job="accepted")

    def test_dormant_legacy_history_survives_both_switches_unmodified(self):
        with self.previous_code() as (old, _):
            self.sweep(old, self.d["pid"], self.w["pid"])
        before = self.registry.read_bytes()
        self.switch.publish()
        self.switch.restore()
        self.assertEqual(self.registry.read_bytes(), before)
        self.assertNotIn("departure", self.w)

    def test_rollback_blocks_new_lost_native_without_settlement(self):
        db.commit(db.initial())
        self.switch.publish()
        self.exit()
        policy.depart(self.s, "D", "lost")
        self.refusal(True)
        self.w["lastCloseout"] = dict(dispatch="other", receiptConfirmed=False)
        self.refusal(True)
        self.w["lastCloseout"].update(dispatch="dW", operation=stop.RELEASE, release="retained")
        self.refusal(True)

    def test_upgrade_cannot_orphan_new_independent_job_on_old_host(self):
        db.commit(db.initial())
        self.switch.publish()
        del self.s["sessions"]["W"]
        self.d.pop("reader")
        policy.depart(self.s, "D", "lost")
        for phase in ("working", "submitted"):
            self.d["job"] = dict(id="job", state=phase)
            self.refusal(True)
        self.d["job"]["state"] = "terminated"
        db.commit(self.s)
        self.switch.restore()

    def test_rollback_blocks_prepared_lost_manager_without_issue(self):
        db.commit(db.initial())
        self.switch.publish()
        self.request("prepared")
        policy.depart(self.s, "D", "lost")
        self.exit()
        self.assertNotIn("stopFence", self.w)
        self.assertNotIn("lastCloseout", self.w)
        self.refusal(True)

    def round_trip(self, phase):
        db.commit(db.initial())
        tx = self.switch
        tx.publish()
        self.request(phase)
        receipt = self.d["stopPlan"].get("receiptDigest")
        self.assertEqual(bool(receipt), phase == "receipt")
        self.refusal(True)
        with db.locked() as state:
            if phase == "prepared":
                # A live bridge's end after a pre-send refusal, no native stop.
                actor = state["sessions"]["D"]
                stop.end(state, actor)
                actor.pop("busy")
                self.assertNotIn("stopPlan", actor)
                self.assertNotIn("stopFence", state["sessions"]["W"])
                self.host.exit("dW", state="succeeded")
                policy.depart(state, "W", "lost")
                self.assertFalse(stop.settle(state, "W")["receiptConfirmed"])
                policy.depart(state, "D", "lost")
                db.commit(state)
            else:
                result = stop.reconcile(state, "D")
                self.assertEqual(result["receiptConfirmed"], phase == "receipt")
            expected = state["sessions"]["W"]["lastCloseout"]
            self.assertEqual(expected.get("receiptDigest"), receipt)
            self.assertEqual(expected.get("releaseReceipt"), "released" if phase == "receipt" else None)
        before = self.registry.read_bytes()
        tx.restore()
        with self.previous_code() as (old, legacy):
            with old.locked() as state:
                old.stale(state)
                with self.assertRaises(legacy.Refused):
                    legacy.reconcile(state, "D")
        tx.record = tx.record.with_name("second.json")
        tx.publish()
        with db.locked() as state:
            self.assertEqual(state["sessions"]["W"]["lastCloseout"], expected)
            with self.assertRaises(stop.Refused):
                stop.reconcile(state, "D")
        self.assertEqual(self.registry.read_bytes(), before)
        self.no_send()

    def test_prepared(self):
        self.round_trip("prepared")

    def test_issued(self):
        self.round_trip("issued")

    def test_missing_receipt(self):
        self.round_trip("missing")

    def test_received_not_closed(self):
        self.round_trip("receipt")


if __name__ == "__main__":
    unittest.main()
