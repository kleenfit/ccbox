"""Owner settlement must not perform review recovery or trust only local approval."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_org_release_check as fixture
import org_review as review


class Reviewed(fixture.PendingRequest):
    def setUp(self):
        super().setUp()
        author = dict(created_by_terminal_handle=self.d["term"],
                      created_by_process_incarnation=self.d["instance"], created_by_run_generation=1)
        self.task.update(author, spec="模拟交付")
        self.pin = dict(runtime=self.host.runtime, runId="rD", manager="D", generation=1,
                        managerEpoch=self.d["epoch"], taskId="tW", reviewId="gate", returned={},
                        request="open", spec="主管验收 tW open")
        self.s["reviews"] = [self.pin]
        self.gate = dict(author, id="gate", run_id="rD", spec=self.pin["spec"],
                         deps='["tW"]', status="ready", result=None)
        self.tasks.append(self.gate)

    def decide(self, action="approve"):
        # Only the real supervisor review step may issue a task update.
        original = self.host.call
        writes = []
        def update(*args):
            if args[1] != "task-update":
                return original(*args)
            writes.append(args[1])
            dest = next(t for t in self.tasks if t["id"] == args[args.index("--id")+1])
            dest.update(status=args[args.index("--status")+1], result=args[args.index("--result")+1])
            return dict(mutation=dict(requestId=args[args.index("--retry-request")+1]))
        with patch.object(self.host, "call", update), patch.object(review, "verify", return_value=self.host):
            reason = ["补测 private"] if action == "return" else []
            review.review(self.s, self.d, [action, "gate", "dW", *reason])
        self.assertEqual(writes, ["task-update"])
        self.assertNotIn("private", str(self.pin))
        self.stub(patch.object(review, "commit", side_effect=AssertionError("must not recover a review")))


class GateCases:
    def test_same_approved_delivery(self):
        self.prepare()
        self.assertFalse(self.confirm()["receiptConfirmed"])
        self.assertEqual("released", self.w["lastCloseout"]["release"])
        self.no_send()

    def test_source_unchanged_gate_reopened(self):
        self.prepare()
        self.gate["status"] = "ready"
        self.deny()

    def test_review_gate_cannot_have_its_own_dispatch(self):
        self.prepare()
        for key, value in (("dispatch_id", "other"), ("assignee_handle", "term_X")):
            with self.subTest(key=key), patch.dict(self.gate, {key: value}):
                self.deny()

    def test_promotion_before_live_approval_preserves_the_same_reader(self):
        self.d["role"] = "leader"
        fixture.policy.change(self.s, None, "D", "director")
        self.assertNotEqual(self.pin["managerEpoch"], self.d["epoch"])
        self.assertEqual(self.d["epoch"], self.w["managerEpoch"])
        self.prepare()
        self.assertFalse(self.confirm()["receiptConfirmed"])
        self.no_send()

    def test_approval_result_replaced(self):
        self.prepare()
        self.gate["result"] = "ccbox approve other replacement"
        self.deny()

    def test_missing_decision_or_marker_of_another_dispatch(self):
        self.prepare()
        with patch.dict(self.pin, decision=None):
            self.deny()
        other = "ccbox approve dNext " + self.pin["decision"]["request"]
        with patch.dict(self.pin, approved=other), patch.dict(self.gate, result=other):
            self.deny()

    def test_gate_missing(self):
        self.prepare()
        self.tasks.remove(self.gate)
        self.deny()

    def test_missing_local_pin(self):
        self.prepare()
        self.s["reviews"].clear()
        self.deny()

    def test_approval_bound_to_delivery_message_and_body(self):
        self.prepare()
        for change in (dict(messageId="other"), dict(body="changed"), dict(reportedBy="term_X"),
                       dict(completedBy="term_X"), dict(provenance="manual"), dict(outcome="failed")):
            result = json.dumps(dict(json.loads(self.task["result"]), **change))
            with self.subTest(change=change), patch.dict(self.task, result=result):
                self.deny()

    def test_identity_dependency_or_decision_conflict(self):
        self.prepare()
        for row, key, value in (
                (self.gate, "id", "another"), (self.gate, "spec", "changed"), (self.gate, "deps", "[]"),
                (self.gate, "created_by_process_incarnation", "next"),
                (self.task, "created_by_terminal_handle", "other"), (self.task, "created_by_run_generation", 2),
                (self.task, "dispatch_id", "next"), (self.pin, "reviewId", None),
                (self.pin, "pending", dict(action="approve")), (self.pin, "generation", 2),
                (self.pin, "managerEpoch", "changed"), (self.pin, "approved", None)):
            with self.subTest(key=key), patch.dict(row, {key: value}):
                self.deny()
        self.latest = "next"
        self.deny()

    def test_native_gate_changes_on_second_probe(self):
        self.prepare()
        original = self.host.call
        def drift(*args):
            result = original(*args)
            if args[1] == "task-list":
                self.gate["status"] = "ready"
            return result
        with patch.object(self.host, "call", drift):
            self.deny()


class ByRequest(GateCases, Reviewed):
    def prepare(self):
        self.decide()
        self.issue()
        self.exit()

    def confirm(self):
        return self.check()

    def deny(self):
        self.blocked()

    def test_stop_before_any_delivery_leaves_gate_pending(self):
        self.info["worker"]["state"] = "active"
        self.gate["status"] = "pending"
        self.issue(fixture.stop.STOP)
        self.host.exit("dW")
        self.task.update(status="blocked", result=None)
        fixture.policy.depart(self.s, "W", "lost")
        with patch.dict(self.gate, status="completed"):
            self.blocked()
        with patch.dict(self.gate, dispatch_id="other"):
            self.blocked()
        self.assertFalse(self.check()["receiptConfirmed"])
        self.assertEqual("pending", self.gate["status"])
        self.assertNotIn("approved", self.pin)
        self.no_send()

    def test_failed_attempt_does_not_require_fake_approval(self):
        self.info["worker"]["state"] = "failed"
        self.info["dispatch"]["status"] = "failed"
        self.task.update(status="failed", result=None)
        self.gate["status"] = "pending"
        self.issue()
        self.host.exit("dW", state="failed")
        fixture.policy.depart(self.s, "W", "lost")
        with patch.dict(self.task, status="ready"):
            self.blocked()
        self.assertFalse(self.check()["receiptConfirmed"])
        self.assertNotIn("approved", self.pin)
        self.no_send()

    def test_original_reader_departed(self):
        self.decide()
        self.lose()
        with patch.dict(self.gate, status="ready"):
            self.blocked()
        self.settled()

    def test_no_pin_or_gate_after_issue(self):
        self.prepare()
        self.s["reviews"].clear()
        self.tasks.remove(self.gate)
        self.deny()

    def test_return_settles_only_exact_attempt_without_approval(self):
        self.decide("return")
        self.issue()
        self.exit()
        with patch.dict(self.task, result=self.task["result"]+"!"):
            self.blocked()
        with patch.dict(self.gate, status="completed"):
            self.blocked()
        with patch.object(self, "latest", "next"):
            self.blocked()
        self.assertFalse(self.check()["receiptConfirmed"])
        self.assertNotIn("approved", self.pin)
        self.assertEqual("ready", self.task["status"])
        self.no_send()


class ByEmployee(GateCases, Reviewed):
    def prepare(self):
        self.decide()
        self.exit()

    def confirm(self):
        return self.observe()

    def deny(self):
        self.reject()

    def test_return_is_not_approval(self):
        self.decide("return")
        self.exit()
        self.reject()


if __name__ == "__main__":
    unittest.main()
