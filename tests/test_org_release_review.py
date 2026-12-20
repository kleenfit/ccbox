"""Normal bridge release, with the same offline native graph as Owner recovery."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_org_review_closeout as cases
import org_cli as cli
import org_state as db
import org_stop as stop
from worktree_host import Refused


class Release(cases.Reviewed):
    def setUp(self):
        super().setUp()
        self.host.handle = self.d["term"]
        (self.home / "lead").touch()
        self.sent = []

    def begin(self):
        cli.gate(self.s, self.d, ["orchestration", stop.RELEASE, "--dispatch", "dW"])

    def issue_release(self):
        stop.issue(self.s, self.d, stop.RELEASE, "dW", "term_W", "resourceW",
                   self.w["instance"], self.w["cid"], "0")
        # The shell can run its one native command only after stop-issue succeeds.
        self.sent.append("dW")

    def receipt(self, state="released", request="original"):
        result = dict(dispatchId="dW", state=state, processAction="closed_agent_terminal",
                      mutation=dict(requestId=request, replayed=False))
        (self.home / "main.out").write_text(json.dumps(
            dict(ok=True, _meta=dict(runtimeId=self.host.runtime), result=result)))

    def start(self, action="approve"):
        self.decide(action)
        self.begin()
        self.issue_release()
        self.receipt()

    def finish(self, phase):
        stop.finish(self.s, self.d, phase)

    def fenced(self, phase):
        before = deepcopy(self.pin)
        with self.assertRaises(Refused):
            self.finish(phase)
        self.assertEqual(self.pin, before)
        self.assertEqual(self.w["stopFence"], self.d["stopPlan"]["id"])
        self.assertNotIn("lastCloseout", self.w)
        self.assertEqual(self.sent, ["dW"])
        self.no_send()

    def test_reopened_or_missing_before_begin(self):
        self.decide()
        with patch.dict(self.gate, status="ready"), self.assertRaises(Refused):
            self.begin()
        self.tasks.remove(self.gate)
        with self.assertRaises(Refused):
            self.begin()
        self.assertNotIn("stopPlan", self.d)
        self.assertNotIn("busy", self.d)
        self.no_send()

    def test_missing_local_pin_cannot_skip_native_review(self):
        self.decide()
        self.s["reviews"].clear()
        with self.assertRaises(Refused):
            self.begin()
        self.assertNotIn("stopPlan", self.d)

    def test_last_check_before_issue(self):
        self.decide()
        self.begin()
        changes = [(self.gate, "status", "ready"), (self.gate, "result", "replacement"),
                   (self.gate, "created_by_process_incarnation", "changed"),
                   (self.gate, "deps", "[]"), (self.gate, "dispatch_id", "new"),
                   (self.task, "dispatch_id", "new"), (self.pin, "managerEpoch", "old"),
                   (self.pin, "pending", dict(action="approve")), (self.run, "consumer_generation", 2)]
        for change in (dict(body="replacement"), dict(messageId="new"), dict(reportedBy="other")):
            changes.append((self.task, "result", json.dumps(dict(json.loads(self.task["result"]), **change))))
        for row, key, value in changes:
            with self.subTest(key=key), patch.dict(row, {key:value}), self.assertRaises(Refused):
                self.issue_release()
        with patch.object(self, "latest", "other"), self.assertRaises(Refused):
            self.issue_release()
        self.assertEqual("prepared", self.d["stopPlan"]["phase"])
        self.assertNotIn("stopFence", self.w)
        self.assertFalse(self.sent)
        stop.end(self.s, self.d)
        self.assertNotIn("stopPlan", self.d)
        self.no_send()

    def test_cannot_drop_both_records_after_begin(self):
        self.decide()
        self.begin()
        self.s["reviews"].clear()
        self.tasks.remove(self.gate)
        with self.assertRaises(Refused):
            self.issue_release()
        self.assertFalse(self.sent)

    def test_changed_run_show_at_issue(self):
        self.decide()
        self.begin()
        original = self.host.call
        def changed(*args):
            if args[1] == "run-show":
                return dict(run=dict(self.run, consumer_generation=2))
            return original(*args)
        with patch.object(self.host, "call", changed), self.assertRaises(Refused):
            self.issue_release()
        self.assertFalse(self.sent)

    def test_approval_normal_receipt_may_precede_exit(self):
        self.start()
        self.finish("receipt")
        self.assertIn("stopFence", self.w)
        self.exit()
        self.finish("0")
        record = self.w["lastCloseout"]
        self.assertTrue(record["receiptConfirmed"])
        self.assertEqual("released", record["release"])
        self.assertNotIn("stopPlan", self.d)
        self.assertEqual(["dW"], self.sent)
        self.no_send()

    def test_reopen_after_send_keeps_actual_receipt_across_bridge_end(self):
        self.start()
        self.receipt("already_released")
        self.exit()
        self.gate["status"] = "ready"
        self.fenced("receipt")
        # Simulate the separate end process. It must see the committed receipt,
        # even if the bridge has already moved the original native output away.
        (self.home / "main.out").unlink()
        with patch.object(cli, "current", lambda s, priv: s["sessions"]["D"]):
            cli.main("end", str(self.home), "75")
        with db.locked() as actual:
            self.s = actual
            self.d, self.w = (actual["sessions"][sid] for sid in ("D", "W"))
            self.assertEqual("already_released", self.d["stopPlan"]["releaseReceipt"])
            self.assertEqual("unknown", self.d["stopPlan"]["phase"])
            self.blocked()
            with self.assertRaises(Refused):
                self.begin()
            self.gate["status"] = "completed"
            self.assertTrue(self.check()["receiptConfirmed"])
            self.assertEqual("released", self.w["lastCloseout"]["release"])
            self.assertEqual("already_released", self.w["lastCloseout"]["releaseReceipt"])
            self.blocked()
        self.assertEqual(["dW"], self.sent)
        self.no_send()

    def test_change_after_receipt_blocks_docker_fallback(self):
        self.start()
        self.finish("receipt")
        self.info["terminalResource"].update(ownershipState="released", releaseState="released",
                                             retainedReason=None)
        self.info["observation"]["status"] = "exited"
        self.tasks.remove(self.gate)
        self.fenced("docker")

    def test_original_approval_cannot_survive_a_generation_change(self):
        self.start()
        self.finish("receipt")
        self.exit()
        self.run["consumer_generation"] = 2
        self.fenced("0")

    def test_native_audit_timeout_after_send_preserves_proof(self):
        self.start()
        with patch.object(cases.review, "tasks", side_effect=Refused("timeout")):
            self.fenced("receipt")
        self.assertEqual("released", self.d["stopPlan"]["releaseReceipt"])
        self.assertNotIn("lastCloseout", self.w)

    def test_untrusted_reply_is_not_durable_evidence(self):
        self.start()
        self.receipt("not_requested")
        self.fenced("receipt")
        self.assertNotIn("releaseReceipt", self.d["stopPlan"])

    def test_changed_delivery_at_final_check(self):
        self.start()
        self.finish("receipt")
        self.exit()
        self.task["result"] = json.dumps(dict(json.loads(self.task["result"]), body="changed"))
        self.fenced("0")

    def test_missing_receipt_digest_must_not_repin_from_later_output(self):
        self.start()
        self.finish("receipt")
        del self.d["stopPlan"]["receiptDigest"]
        self.exit()
        self.receipt(request="late")
        self.fenced("0")
        self.assertNotIn("receiptDigest", self.d["stopPlan"])

    def test_task_disappeared_along_with_gate(self):
        self.decide()
        self.s["reviews"].clear()
        self.tasks.clear()
        with self.assertRaises(Refused):
            self.begin()
        self.assertFalse(self.sent)

    def test_unreviewed_release_still_uses_original_task(self):
        self.s["reviews"].clear()
        self.tasks.remove(self.gate)
        self.begin()
        with patch.dict(self.task, dispatch_id="other"), self.assertRaises(Refused):
            self.issue_release()
        self.issue_release()
        self.receipt()
        self.finish("receipt")
        self.exit()
        self.finish("0")
        self.assertEqual(["dW"], self.sent)
        self.assertTrue(self.w["lastCloseout"]["receiptConfirmed"])
        self.assertFalse(self.s["reviews"])
        self.no_send()

    def test_receipt_replacement_cannot_overwrite_initial_proof(self):
        self.start()
        self.finish("receipt")
        self.exit()
        self.receipt(request="replacement")
        self.fenced("0")

    def test_return_allows_only_original_dispatch_and_exact_reason(self):
        self.decide("return")
        self.begin()
        with patch.dict(self.task, result=self.task["result"] + "!"), self.assertRaises(Refused):
            self.issue_release()
        self.issue_release()
        self.receipt()
        self.finish("receipt")
        self.exit()
        self.finish("0")
        self.assertNotIn("approved", self.pin)
        self.assertEqual(("ready", "ready"), (self.task["status"], self.gate["status"]))
        self.assertEqual(["dW"], self.sent)
        self.no_send()

    def test_return_reopened_after_receipt_cannot_clear_fence(self):
        self.start("return")
        self.finish("receipt")
        self.exit()
        self.task["status"] = "completed"
        self.fenced("0")
        self.assertNotIn("approved", self.pin)

    def test_lost_reply_and_review_drift_do_not_invent_receipt(self):
        self.decide()
        self.begin()
        self.issue_release()
        stop.end(self.s, self.d)
        self.d.pop("busy")
        self.exit()
        with patch.dict(self.gate, status="ready"):
            self.blocked()
        self.assertFalse(self.check()["receiptConfirmed"])
        self.assertNotIn("releaseReceipt", self.w["lastCloseout"])
        self.assertEqual(["dW"], self.sent)
        self.no_send()


if __name__ == "__main__":
    unittest.main()
