"""Older transcripts, current client proofs and Owner-only image hints."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_recovery as cases
import org_recovery as recovery
from worktree_host import Refused


class RecoveryUpdates(unittest.TestCase):
    def setUp(self):
        self.case = f = cases.TestRecovery()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.old, self.rec, self.state = f.old, f.rec, f.s

    def observe(self, row, version, *proofs):
        # Use the actual watcher and probe decoder. No subprocess, clock
        # delay, registry, CLI, Docker, daemon or user home is needed.
        wait = Mock(returncode=0)
        wait.poll.side_effect = lambda: None if wait.wait.call_count < len(proofs) else 0
        wait.communicate.return_value = (b"137\n", None)
        self.case.docker.side_effect = [version] + [json.dumps(p) for p in proofs]
        with patch.object(recovery.subprocess, "Popen", return_value=wait), \
             patch.object(recovery.shutil, "which", return_value="/fixture/docker"):
            recovery.watch(row["id"])
        self.case.docker.side_effect = None

    def proof(self, **values):
        return dict(dict(sessionId=cases.FIRST, version="1.2.3", verified=True, isolated=True), **values)

    def cross_version(self, agent):
        self.old.update(status="active", agent=agent)
        self.rec.update(verified=False, version=None, volume="ccbox-home" if agent == "claude" else cases.VOLUME)
        del self.rec["exitCode"]
        current = "codex-cli 2.3.4" if agent == "codex" else "2.3.4 (Claude Code)"
        proof = self.proof() if agent == "codex" else self.proof(clientVersion="2.3.4", isolated=None)
        self.observe(self.old, current, proof)
        self.assertTrue(self.rec["verified"])
        self.assertEqual((self.rec["version"], self.rec["historyVersion"]), ("2.3.4", "1.2.3"))
        self.assertEqual(self.rec["exitCode"], 137)
        self.old["status"] = "lost"
        new = self.case.replacement()
        new["agent"] = agent
        new["recovery"]["volume"] = self.rec["volume"]
        self.case.docker.return_value = json.dumps(self.proof())
        recovery.authorize_resume(self.state, self.case.place, self.old, new)
        self.assertEqual(new["recovery"]["historyVersion"], "1.2.3")
        self.assertFalse(new["recovery"]["verified"])
        self.assertEqual(new["role"], "worker")
        self.assertIsNone(new["manager"])
        self.observe(new, current, proof)
        self.assertEqual(new["recovery"]["outcome"], "confirmed")
        self.assertEqual(new["recovery"]["version"], "2.3.4")
        self.assertEqual(new["recovery"]["historyVersion"], "1.2.3")

    def test_codex_creation_version_survives_observation_and_recovery(self):
        self.cross_version("codex")

    def test_claude_creation_version_survives_observation_and_recovery(self):
        self.cross_version("claude")

    def test_version_only_clients_do_not_acquire_recovery_rights(self):
        for agent, text, expected in (("antigravity", "agy v1.1.0", "1.1.0"),
                                      ("cursor", "v2026.12.20-abc1234", "2026.12.20-abc1234")):
            self.old["agent"] = agent
            self.rec.update(version=None, verified=False)
            self.observe(self.old, text)
            self.assertEqual(self.rec["version"], expected)
            self.assertFalse(self.rec["verified"])
            item = recovery.describe(self.state, self.old)
            self.assertEqual(item["action"], "blocked")
            self.assertIsNone(item["recoveryCommand"])

    def test_current_version_missing_is_never_inferred_from_history(self):
        self.rec.update(verified=False, version=None)
        self.observe(self.old, "unknown", self.proof())
        self.assertFalse(self.rec["verified"])
        self.assertNotIn("historyVersion", self.rec)
        self.assertEqual(self.rec["exitCode"], 137)

    def test_foreign_banner_and_version_replacement_are_rejected(self):
        self.assertIsNone(recovery.client_version("codex", "2.2.0 (Claude Code)"))
        self.assertIsNone(recovery.client_version("claude", "codex-cli 2.2.0"))
        self.rec.update(historyVersion="1.0.0")
        for changes in (dict(version="2.0.0"), dict(historyVersion="2.0.0")):
            with self.assertRaises(Refused):
                recovery.update(self.old["id"], self.old["cid"], **changes)
        self.case.commit.assert_not_called()

    def test_history_drift_revokes_verification_and_does_not_repin(self):
        self.rec.update(verified=False, version=None)
        self.observe(self.old, "codex-cli 2.3.4", self.proof(), self.proof(version="2.3.4"))
        self.assertFalse(self.rec["verified"])
        self.assertEqual(self.rec["historyVersion"], "1.2.3")

    def test_live_lease_and_dedicated_control_remain_pinned(self):
        self.rec.update(version="2.3.4", historyVersion="1.2.3")
        for agent, extra, raw in (
                ("claude", {}, self.proof()),
                ("claude", {}, self.proof(clientVersion="3.4.5")),
                ("codex", {"selection": {"control": "session"}}, self.proof()),
                ("codex", {}, self.proof(version=None)),
                ("codex", {}, self.proof(version="2.3.4")),
                ("codex", {}, self.proof(sessionId=cases.SECOND))):
            row = dict(self.old, agent=agent, recovery=dict(self.rec, **extra))
            self.case.docker.return_value = json.dumps(raw)
            with self.subTest(agent=agent, raw=raw), self.assertRaises(Refused):
                recovery.probe(self.case.place, row, cases.FIRST, "continuation")
        self.case.docker.return_value = json.dumps(self.proof())
        live = recovery.probe(self.case.place, self.old, cases.FIRST, "continuation")
        self.assertEqual((live["version"], live["historyVersion"]), ("2.3.4", "1.2.3"))

    def test_recovery_gate_requires_the_recorded_creation_version(self):
        self.rec.update(version="2.3.4", historyVersion="1.2.3")
        new = self.case.replacement()
        for version in ("2.3.4", "9.8.7", None, "", "1.2.3\n"):
            self.case.docker.return_value = json.dumps(self.proof(version=version))
            with self.subTest(version=version), self.assertRaises(Refused):
                recovery.authorize_resume(self.state, self.case.place, self.old, new)
            self.assertNotIn("resumedBy", self.rec)
        self.case.docker.return_value = json.dumps(self.proof())
        recovery.authorize_resume(self.state, self.case.place, self.old, new)
        self.observe(new, "codex-cli 3.4.5", self.proof())
        self.assertEqual(new["recovery"]["outcome"], "failed")
        self.assertFalse(new["recovery"]["verified"])

    def test_legacy_history_still_requires_original_version(self):
        new = self.case.replacement()
        for version in (None, "2.3.4"):
            self.case.docker.return_value = json.dumps(self.proof(version=version))
            with self.assertRaises(Refused):
                recovery.authorize_resume(self.state, self.case.place, self.old, new)
        self.case.docker.return_value = json.dumps(self.proof())
        recovery.authorize_resume(self.state, self.case.place, self.old, new)
        self.assertEqual(new["recovery"]["historyVersion"], self.rec["version"])

    def image_fixture(self):
        sid = self.old["id"] = "b" * 32
        self.state["sessions"] = {sid: self.old}
        self.rec.update(historyVersion="1.0.0")
        return sid, f"CCBOX_IMAGE={cases.IMAGE} ccbox lead recover {sid}"

    def test_inventory_and_actual_rejection_identify_image_without_launch(self):
        sid, command = self.image_fixture()
        self.case.place.env = {}
        for actual, status in (("sha256:" + "c" * 64, "镜像不符"), ("", "镜像未核实"),
                               ("short", "镜像未核实"), (Refused("unknown"), "镜像未核实")):
            self.case.docker.side_effect = ["", actual, "", actual]
            row, = recovery.inventory(self.state)["sessions"]
            self.assertEqual((row["action"], row["status"]), ("blocked", status))
            self.assertEqual((row["image"], row["historyVersion"]), (cases.IMAGE, "1.0.0"))
            self.assertEqual(row["recoveryCommand"], command)
            with patch.object(recovery.os, "close") as close, self.assertRaises(Refused) as error:
                recovery.recover(self.state, sid, "off")
            close.assert_called_once_with(self.case.place.lock)
            self.assertIn(command + " --codex-isolation off", str(error.exception))
            self.assertNotIn("claim", self.rec)
            self.assertNotIn("CCBOX_IMAGE", self.case.place.env)
        self.case.launch.assert_not_called()
        self.case.commit.assert_not_called()

    def test_listing_checks_the_original_profile_and_launch_checks_again(self):
        sid, command = self.image_fixture()
        with patch("worktree_dispatch.image_preflight") as guard, \
             patch.dict(recovery.os.environ, CCBOX_IMAGE=cases.IMAGE):
            for separate, project in ((False, None), (True, cases.PROJECT)):
                self.rec["separate"] = separate
                self.case.docker.side_effect = ["", cases.IMAGE] * 3
                guard.side_effect = [Refused("confirm profile"), cases.IMAGE, Refused("profile changed")]
                row, = recovery.inventory(self.state)["sessions"]
                self.assertEqual((row["action"], row["reason"]), ("blocked", "confirm profile"))
                self.assertIsNone(row["recoveryCommand"])
                self.assertIsNone(row["resumeSelection"])
                guard.assert_called_once_with("codex", project, reference=cases.IMAGE)
                row = recovery.describe(self.state, self.old)
                self.assertEqual((row["action"], row["recoveryCommand"]), ("resume", command))
                with patch.object(recovery.os, "close"), self.assertRaisesRegex(Refused, "profile changed"):
                    recovery.recover(self.state, sid)
                guard.assert_called_with("codex", project, reference=cases.IMAGE)
                self.assertEqual(guard.call_count, 3)
                self.assertNotIn("claim", self.rec)
                guard.reset_mock()
        self.case.launch.assert_not_called()
        self.case.commit.assert_not_called()

    def test_explicit_image_is_rechecked_and_does_not_change_the_default(self):
        sid, command = self.image_fixture()
        self.case.docker.side_effect = ["", cases.IMAGE, "", cases.IMAGE]
        with patch.dict(recovery.os.environ, CCBOX_IMAGE=cases.IMAGE):
            row = recovery.describe(self.state, self.old)
            self.assertEqual((row["action"], row["recoveryCommand"]), ("resume", command))
            self.assertEqual(recovery.recover(self.state, sid)["state"], "pending")
            self.assertEqual(recovery.os.environ["CCBOX_IMAGE"], cases.IMAGE)
        inspections = [c.args[1:] for c in self.case.docker.call_args_list if c.args[1] == "image"]
        self.assertEqual(inspections, [("image", "inspect", "-f", "{{.Id}}", "--", cases.IMAGE)] * 2)
        self.case.launch.assert_called_once()

    def test_matching_tag_is_pinned_only_on_this_recovery_ticket(self):
        sid, _ = self.image_fixture()
        self.case.docker.side_effect = ["", cases.IMAGE]
        self.case.place.env = {"CCBOX_IMAGE": "ccbox:latest"}
        with patch.dict(recovery.os.environ, CCBOX_IMAGE="ccbox:latest"):
            recovery.recover(self.state, sid)
            self.assertEqual(recovery.os.environ["CCBOX_IMAGE"], "ccbox:latest")
        self.assertEqual(self.case.docker.call_args.args[-1], "ccbox:latest")
        self.assertEqual(self.case.launch.call_args.args[3].env["CCBOX_IMAGE"], cases.IMAGE)

    def test_no_unsafe_copyable_command_or_replay_for_unrelated_blocks(self):
        sid, _ = self.image_fixture()
        for bad in ("123", sid + "\n", sid + " && unwanted", "", None):
            self.assertIsNone(recovery.recovery_command(dict(self.old, id=bad)))
        for changes in ({"image": cases.IMAGE + "\n"}, {"image": "ccbox:latest"}, {"image": None},
                        {"custom": True}, {"mounts": [["rw", "/demo"]]}, {"verified": False},
                        {"exitCode": 0}, {"historyVersion": ""}, {"claim": "in-flight"}):
            row = recovery.describe(self.state, dict(self.old, recovery=dict(self.rec, **changes)))
            self.assertEqual(row["action"], "blocked")
            self.assertIsNone(row["recoveryCommand"])
        self.case.docker.assert_not_called()


if __name__ == "__main__":
    unittest.main()
