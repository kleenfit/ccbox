"""Only offer actions that pass the same checks as the locked operation."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_org_review_closeout as cases
import org_closeout as page
import org_state as db
import org_stop as stop
import org_review as review
from worktree_host import Refused


class Advice(cases.Reviewed):
    def read(self, sid="W", live=True):
        evidence = dict(unknown=[], terminal=dict(state="live" if live else "exited"),
                        container=dict(state="running" if live else "absent"),
                        bridge=dict(state="observed" if live else "unknown"))
        before = deepcopy(self.s)
        with patch.object(db, "marked", return_value=True), patch.object(os, "kill"), \
             patch.object(page.org_resources, "inspect", return_value=evidence), \
             patch.object(stop, "commit", side_effect=AssertionError("write")), \
             patch.object(db, "commit", side_effect=AssertionError("write")):
            item = page.inspect(self.s, sid)["sessions"][0]
        self.assertEqual(before, self.s)
        self.no_send()
        return item

    def actions(self, live=True):
        return [v["action"] for v in self.read(live=live)["actions"]]

    def test_review_reopened_body_changed_or_missing_pin_no_release(self):
        self.decide()
        self.assertIn(stop.RELEASE, self.actions())
        for obj, changes in ((self.gate, dict(status="ready")), (self.gate, dict(result="other")),
                             (self.s, dict(reviews=[])), (self.task, dict(result="changed")),
                             (self.pin, dict(managerEpoch="old")), (self.task, dict(dispatch_id="other"))):
            with self.subTest(changes=changes), patch.dict(obj, changes):
                self.assertNotIn(stop.RELEASE, self.actions())
        self.assertNotIn("stopPlan",self.d)
        self.assertIn(stop.RELEASE, self.actions())

    def test_automatic_observation_rechecks_same_evidence(self):
        self.decide()
        self.exit()
        self.assertIn("release-check", self.actions(False))
        for obj, changes in ((self.gate, dict(status="ready")), (self.w, dict(departure=None)),
                             (self.task, dict(result="changed")), (self.run, dict(consumer_generation=2)),
                             (self.info["worker"], dict(startOptions=dict(keepOpen=True)))):
            with self.subTest(changes=changes), patch.dict(obj, changes):
                self.assertNotIn("release-check", self.actions(False))
        self.assertFalse(self.observe()["receiptConfirmed"])
        self.assertNotIn("release-check", self.actions(False))

    def test_return_rework_needs_prior_release_then_new_tree_decision(self):
        self.decide("return")
        args = ["orchestration", "worker-start", "--task", "tW", "--keep-open"]
        with self.assertRaises(Refused):
            review.guard(self.s, self.d, self.host, args)
        self.assertIn(stop.RELEASE, self.actions())
        self.issue()
        self.exit()
        with self.assertRaises(Refused):
            review.guard(self.s, self.d, self.host, args)
        self.check()
        with patch.dict(self.info["terminalResource"],releaseState="retained"), self.assertRaises(Refused):
            review.guard(self.s, self.d, self.host, args)
        with patch.object(self, "latest", "replacement"), self.assertRaises(Refused):
            review.guard(self.s, self.d, self.host, args)
        with patch.dict(self.w["custody"], generation=3), self.assertRaises(Refused):
            review.guard(self.s, self.d, self.host, args)
        review.guard(self.s, self.d, self.host, args)
        self.redeliver()
        first = self.read(live=False)
        self.assertIs(first["reviewApproved"],False)
        self.assertEqual("returned",first["reviewDecision"])
        self.assertNotIn(stop.RELEASE,[v["action"] for v in first["actions"]])
        current = self.read("X")
        self.assertTrue(current["reviewApproved"],current)
        self.assertIn(stop.RELEASE,[v["action"] for v in current["actions"]])

    def redeliver(self):
        other = self.host.add("X","worker","D")
        other.update(tree="other", worktree="other-guid", project="/另一棵树",root=str(db.ROOT),
                     pid=99999999, priv=str(self.home), mode="run", agent="codex",cid="3"*64)
        self.host.containers["term_X"] = other["cid"]
        other["custody"]["task"] = "tW"
        self.latest = "dX"
        info = self.host.workers["dX"]
        info["worker"].update(state="succeeded", worktreeId="other")
        info["dispatch"].update(taskId="tW", status="completed")
        info["terminalResource"]["worktreeId"] = "other"
        self.task.update(status="completed",dispatch_id="dX",result=json.dumps(dict(
            provenance="worker_report",outcome="succeeded",messageId="next",
            reportedBy="term_X",completedBy="term_X")))
        original = self.host.call
        def update(*args):
            if args[1] == "task-update":
                self.gate.update(status="completed",result=args[args.index("--result")+1])
                return dict(mutation=dict(requestId=args[args.index("--retry-request")+1]))
            answer = original(*args)
            if args[1] == "list" and args[0] == "terminal":
                answer["terminals"] = [t for t in answer["terminals"] if t["worktreeId"] == "other"]
                answer["totalCount"] = len(answer["terminals"])
            if args[1] == "dispatch-show":
                answer["dispatch"].update(assignee_handle="term_X",process_incarnation=other["instance"])
            return answer
        self.stub(patch.object(self.host,"call",update))
        with patch.object(review,"verify",return_value=self.host),patch.object(review,"commit"):
            review.review(self.s,self.d,["approve","gate","dX"])

    def test_truncation_or_timeout_not_permission(self):
        self.decide()
        for fault in (patch.object(self.host,"scope","bound"),
                      patch.object(stop,"_inventory",side_effect=TimeoutError)):
            with fault:
                item = self.read()
                self.assertTrue(item["unknown"])
                self.assertNotIn(stop.RELEASE,[a["action"] for a in item["actions"]])
        self.assertIn(stop.RELEASE,self.actions())

    def test_large_history_summary_is_bounded_and_exact_sid_still_available(self):
        self.decide()
        for n in range(1200):
            key = "old"+str(n)
            self.s["sessions"][key] = dict(id=key, status="closed", role="worker", native=False,
                                           root=str(db.ROOT),runtime="old",tree="old",term=key)
        report = page.inspect(self.s)
        self.assertIn("SID",str(report["unknown"]))
        self.assertIn(stop.RELEASE,self.actions())


if __name__ == "__main__":
    unittest.main()
