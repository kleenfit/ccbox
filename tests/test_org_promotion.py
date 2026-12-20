"""An appointment cannot strand an outstanding native release or review."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_org_review_closeout as cases
import org_policy as policy
import org_review as review
import org_state as db
import org_stop as stop
from worktree_host import Refused


class Promotion(cases.Reviewed):
    def setUp(self):
        super().setUp()
        self.d["role"] = "leader"
        self.old = self.d["epoch"]
        self.badges = self.stub(patch.object(db, "badge"))

    def change(self, role="director", manager=None):
        return db.change(self.s, None, "D", role, manager)

    def denied(self, hint, role="director", manager=None):
        before = deepcopy(self.s)
        with self.assertRaises((ValueError, Refused)) as refused:
            self.change(role, manager)
        for field in ("W", "dW", hint):
            self.assertIn(field, str(refused.exception))
        self.assertEqual(before, self.s)
        self.badges.assert_not_called()

    def release(self):
        cmd = ["orchestration", stop.RELEASE, "--dispatch", "dW"]
        stop.begin(self.s, self.d, self.host, stop.RELEASE, "dW", self.info, cmd)
        self.d["busy"] = True
        stop.issue(self.s, self.d, stop.RELEASE, "dW", "term_W", "resourceW",
                   self.w["instance"], self.w["cid"], "0")
        result = dict(dispatchId="dW", state="released", processAction="closed_agent_terminal",
                      mutation=dict(requestId="request", replayed=False))
        (self.home / "main.out").write_text(json.dumps(
            dict(ok=True, _meta=dict(runtimeId=self.host.runtime), result=result)))
        stop.finish(self.s, self.d, "receipt")
        self.exit()
        stop.finish(self.s, self.d, "0")
        self.d.pop("busy")
        self.assertTrue(self.w["lastCloseout"]["receiptConfirmed"])
        self.no_send()

    def test_promote_first_approve_as_same_live_manager(self):
        self.change()
        self.assertNotEqual(self.d["epoch"], self.old)
        self.assertEqual(self.w["managerEpoch"], self.d["reader"]["epoch"])
        self.decide()
        self.assertEqual(self.old, self.pin["decision"]["openedEpoch"])
        self.assertEqual(self.d["epoch"], self.pin["decision"]["epoch"])
        self.release()

    def test_approved_must_release_before_promotion(self):
        self.decide()
        self.denied("worker-release")
        self.denied("worker-release", "od")
        self.release()
        self.change()

    def test_returned_must_release_before_promotion(self):
        self.decide("return")
        self.denied("worker-release")
        self.release()
        self.change()
        self.assertEqual(self.old, self.pin["decision"]["epoch"])
        self.assertNotIn("approved", self.pin)

    def test_settled_review_is_history(self):
        self.decide()
        self.release()
        history = deepcopy((self.pin, self.w))
        self.change()
        self.assertEqual((self.pin, self.w), history)
        self.assertNotEqual(self.old, self.d["epoch"])
        self.assertFalse(policy.can_manage(self.s, "D", "W"))

    def test_completed_release_while_exit_notification_is_pending(self):
        self.decide()
        with patch.object(self, "exit", lambda: self.host.exit("dW", state="succeeded")):
            self.release()
        self.change()
        self.assertEqual(self.w["managerEpoch"], self.old)
        self.assertEqual(self.w["lastCloseout"]["dispatch"], "dW")

    def test_auto_release_first_needs_owner_settlement(self):
        self.s["reviews"].clear()
        self.tasks.remove(self.gate)
        self.exit()
        self.denied("release-check W")
        self.assertFalse(self.observe()["receiptConfirmed"])
        self.change()
        self.assertEqual(self.old, self.w["managerEpoch"])
        self.no_send()

    def test_auto_release_with_prior_approval(self):
        self.decide()
        self.exit()
        self.denied("release-check W")
        self.observe()
        self.change()
        self.assertEqual(self.old, self.pin["decision"]["epoch"])

    def test_unknown_release_reply_first_needs_stop_check(self):
        self.decide()
        self.issue()
        self.exit()
        self.denied("stop-check D")
        self.assertFalse(self.check()["receiptConfirmed"])
        self.change()

    def test_review_reply_lost_then_confirmed_without_replaying(self):
        original = self.host.call
        writes = []
        def lose(*args):
            if args[1] == "task-update":
                writes.append(args[1])
                self.gate.update(status="completed", result=args[args.index("--result")+1])
                raise Refused("lost")
            return original(*args)
        with patch.object(self.host, "call", lose), patch.object(review, "verify", return_value=self.host):
            with self.assertRaisesRegex(Refused, "lost"):
                review.review(self.s, self.d, ["approve", "gate", "dW"])
            self.denied("review show tW")
            review.review(self.s, self.d, ["show", "tW"])
            self.denied("worker-release")
        self.assertEqual(["task-update"], writes)
        self.release()
        self.change()

    def test_director_od_switch_retains_decision(self):
        self.d["role"] = "director"
        self.decide()
        for role in ("od", "director"):
            self.change(role)
            self.assertEqual(self.d["epoch"], self.old)
        self.release()

    def test_promotion_before_stop_with_missing_receipt(self):
        self.info["worker"]["state"] = "active"
        self.gate["status"] = "pending"
        self.change()
        self.issue(stop.STOP)
        self.host.exit("dW")
        self.task.update(status="blocked", result=None)
        policy.depart(self.s, "W", "lost")
        with patch.dict(self.d, reviewPromotion=None):
            self.blocked()
        for field, value in (("requests", {"tW":"other"}), ("previousEpoch", "different"), ("reader", {})):
            with patch.dict(self.d["reviewPromotion"], {field:value}):
                self.blocked()
        self.assertFalse(self.check()["receiptConfirmed"])
        self.assertNotIn("approved", self.pin)

    def test_promotion_then_worker_exits_before_approval(self):
        self.change()
        self.exit()
        with patch.dict(self.d, reviewPromotion=None), self.assertRaises(Refused):
            self.decide()
        self.decide()
        self.assertEqual(self.pin["decision"]["openedEpoch"], self.old)
        self.assertFalse(self.observe()["receiptConfirmed"])

    def test_earlier_return_cannot_authorize_this_attempt(self):
        self.pin.update(returned={"prior":"old-message"}, decision=dict(
            dispatch="prior", message="old-message", epoch=self.old, openedEpoch=self.old))
        before = deepcopy(self.pin)
        self.change()
        self.assertEqual(before, self.pin)
        with self.assertRaises(Refused):
            self.issue()
        self.decide()
        self.assertEqual(self.pin["decision"]["dispatch"], "dW")
        self.assertEqual(self.pin["decision"]["epoch"], self.d["epoch"])
        self.release()

    def test_foreign_and_former_terms_are_not_current_dependencies(self):
        self.s["reviews"].clear()
        self.tasks.remove(self.gate)
        former = self.host.add("old", "worker", "D")
        former.update(status="lost", manager=None, managerEpoch="old")
        foreign = self.host.add("X", "director")
        self.host.add("other", "worker", "X").update(status="lost", manager=None)
        foreign["status"] = "lost"
        self.change()
        self.assertEqual(self.w["managerEpoch"], self.d["epoch"])
        self.assertEqual(former["managerEpoch"], "old")

    def test_transfer_of_independent_supervisor_would_revoke_reader(self):
        self.host.add("X", "director").update(priv=str(self.home))
        self.denied("closeout", "leader", "X")
        self.denied("closeout", "worker", "X")
        self.decide()
        self.release()
        self.change("leader", "X")
        self.assertTrue(self.d["mailPending"])

    def test_older_closeout_cannot_mask_lost_child(self):
        self.exit()
        self.w["lastCloseout"] = dict(dispatch="prior")
        self.denied("release-check W")

    def test_demotion_moving_second_level_creator_cannot_orphan_lost_worker(self):
        self.host.add("X", "director").update(priv=str(self.home))
        self.host.add("Y", "director").update(priv=str(self.home))
        self.d["manager"] = "X"
        self.exit()
        before = deepcopy(self.s)
        with self.assertRaisesRegex(ValueError, "dW.*release-check W"):
            db.change(self.s, None, "X", "worker", "Y")
        self.assertEqual(before, self.s)
        self.badges.assert_not_called()

    def test_only_prepared_or_rejected_open_still_needs_original_epoch(self):
        self.pin.pop("reviewId")
        for phase in ("prepared", "rejected"):
            with patch.dict(self.pin, pending=dict(action="open", phase=phase)):
                with self.assertRaisesRegex(ValueError, "review recover tW"):
                    self.change()
        self.pin["pending"] = dict(action="open", phase="issued")
        self.change()
        with patch.object(review, "verify", return_value=self.host):
            review.review(self.s, self.d, ["show", "tW"])
        self.decide()
        self.release()


if __name__ == "__main__":
    unittest.main()
