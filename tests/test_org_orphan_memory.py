"""No disk fixtures. Exercise only synthetic records and an observing Owner."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_org_release_check as fixture
from test_org_release_check import policy, resources, stop, db, Refused
import org_mail
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import release


class SwitchGuard(unittest.TestCase):
    def test_busy_switch_guard_is_never_taken_or_cleaned_up(self):
        link = Mock(spec=Path)
        guard = link.with_name.return_value
        guard.mkdir.side_effect = FileExistsError("already held")
        with release.lock(link, False):
            link.with_name.assert_not_called()
        with self.assertRaises(FileExistsError):
            with release.lock(link, True):
                self.fail("entered guarded write while another switch owns the guard")
        link.with_name.assert_called_once_with(".ccbox-switch.lock")
        guard.mkdir.assert_called_once_with(mode=0o700)
        guard.rmdir.assert_not_called()
        guard.unlink.assert_not_called()


class Expired(fixture.Native):
    def setUp(self):
        self.setup_observation(None)
        self.s["sessions"].clear()
        policy.register(self.s, self.d, None)
        self.d["reader"]["epoch"] = self.w["managerEpoch"] = self.d["epoch"]
        policy.register(self.s, self.w, None)
        self.persist = self.stub(patch.object(stop, "commit"))
        self.stub(patch.object(db, "bridge_gone", return_value=True))
        terminal, container = resources._terminal, resources._container
        def ended(host, row):
            return dict(state="exited") if row is self.d else terminal(host, row)
        def absent(host, row):
            return dict(state="absent") if row is self.d else container(host, row)
        self.stub(patch.object(resources, "_terminal", ended))
        self.stub(patch.object(resources, "_container", absent))
        self.root = str(db.ROOT)
        self.stub(patch.object(stop, "verify", side_effect=AssertionError("no login as manager")))
        self.stub(patch.object(stop, "authorize", side_effect=AssertionError("expired appointment")))

    def lose(self, first=True):
        if first:
            policy.depart(self.s, "D", "lost")
        self.exit()
        if not first:
            policy.depart(self.s, "D", "lost")
        self.host.containers.pop("term_D")

    def check(self):
        with self.assertRaises(release.Refused):
            release.drained(self.s)
        before = deepcopy(self.s)
        binding = stop.settlement(self.s, "W")[2]
        self.assertEqual(before, self.s)
        self.persist.assert_not_called()
        self.assertEqual("dW", binding["dispatch"])
        self.assertFalse(self.observe()["receiptConfirmed"])
        release.drained(self.s)
        self.assertEqual(before["sessions"]["D"], self.d)
        self.assertFalse(policy.can_manage(self.s, "D", "W"))
        self.assertEqual("lost", self.w["status"])
        self.assertFalse(self.w["lastCloseout"]["receiptConfirmed"])
        self.assertNotIn("observed", self.w["lastCloseout"])
        self.assertTrue(all("--from" not in c for c in self.host.calls))
        self.reject()
        self.persist.assert_called_once()

    def test_manager_first(self):
        self.lose()
        self.check()

    def test_original_request_reader_still_distinguishes_binding_from_detachment(self):
        self.lose()
        epoch = self.d["departure"]["epoch"]
        with patch.object(resources, "_terminal", return_value=dict(state="live")):
            self.assertEqual(1, stop._departed_generation(self.d, self.host, "rD", epoch))
            self.run.update(coordinator_handle=None, consumer_generation=2)
            with self.assertRaises(Refused):
                stop._departed_generation(self.d, self.host, "rD", epoch)
        self.assertEqual(2, stop._departed_generation(self.d, self.host, "rD", epoch))
        self.no_send()

    def test_active_manager_still_uses_live_authorization(self):
        self.exit()
        with patch.object(stop, "verify", return_value=self.host) as verify, \
                patch.object(stop, "authorize", wraps=org_mail.authorize) as auth:
            self.assertFalse(self.observe()["receiptConfirmed"])
            self.assertEqual(2, verify.call_count)
            self.assertEqual(2, auth.call_count)
        self.assertEqual("active", self.d["status"])
        self.no_send()

    def test_worker_first(self):
        self.lose(False)
        self.check()

    def test_detached_and_reassigned(self):
        self.lose()
        self.run.update(coordinator_handle=None, consumer_generation=2)
        with patch.dict(self.host.containers, term_D=self.d["cid"]):
            self.reject()
        with patch.object(resources, "_terminal", return_value=dict(state="exited")), \
                patch.object(resources, "_container", return_value=dict(state="absent")):
            with patch.dict(self.run, coordinator_handle="someone"):
                self.reject()
            with patch.dict(self.run, consumer_generation=3):
                self.reject()
            self.check()

    def test_unrelated_worker_does_not_clear(self):
        other = self.host.add("Z", "worker", "D")
        other.update(root=self.root, mode="run", recovery=dict(source="container", engine="engine"))
        self.lose()
        policy.depart(self.s, "Z", "lost")
        previous = deepcopy(other)
        self.observe()
        self.assertEqual(previous, other)
        with self.assertRaises(release.Refused):
            release.drained(self.s)

    def test_replaced_delivery_during_check(self):
        self.lose()
        original = self.host.call
        def drift(*args):
            result = original(*args)
            if args[1] == "task-list":
                self.task["result"] = json.dumps(dict(json.loads(self.task["result"]), body="changed"))
            return result
        self.host.call = drift
        self.reject()
        self.persist.assert_not_called()

    def test_missing_or_conflicting_evidence(self):
        self.lose()
        for row, field, value in (
                (self.s, "events", self.s["events"][1:]),
                (self.d, "mailPending", "changed"), (self.d, "mailRecovery", True),
                (self.d, "stopBacklog", {"pending":{}}), (self.d, "inheritedMail", "old"),
                (self.d["departure"], "children", []), (self.d["recovery"], "previousEpoch", "old"),
                (self.w["recovery"], "handoff", False), (self.w["recovery"], "claim", True),
                (self.w["recovery"], "previousManager", "D"), (self.w["recovery"], "unconfirmed", True),
                (self.w["custody"], "generation", True), (self.d["reader"], "epoch", "changed"),
                (self.term, "writable", True), (self.info["terminalResource"], "retainedReason", "user_kept"),
                (self.info["worker"], "state", "failed"), (self.task, "result", None),
                (self.task, "status", "ready"), (self.task, "dispatch_id", "d2"),
                (self.run, "consumer_generation", True), (self.run, "coordinator_handle", "term_X")):
            with self.subTest(field=field), patch.dict(row, {field: value}):
                self.reject()
        self.persist.assert_not_called()

    def test_native_approval_cannot_disappear(self):
        self.lose()
        self.tasks.append(dict(id="gate", run_id="rD", deps='["tW"]', spec="主管验收 tW req",
                               status="ready", result=None))
        self.reject()
        self.persist.assert_not_called()

    def test_approved_delivery_still_needs_original_gate(self):
        author = dict(created_by_terminal_handle=self.d["term"],
                      created_by_process_incarnation=self.d["instance"], created_by_run_generation=1)
        self.task.update(author)
        epoch = self.d["epoch"]
        marker = "ccbox approve dW decision"
        decision = dict(openedEpoch=epoch, epoch=epoch, dispatch="dW", request="decision",
                        message="msg", digest=stop.org_review._digest(self.task["result"]))
        pin = dict(manager="D", managerEpoch=epoch, runtime=self.d["runtime"],
                   taskId="tW", runId="rD", reviewId="gate", generation=1,
                   approved=marker, decision=decision, spec="主管验收 tW open", request="open", returned={})
        self.s["reviews"] = [pin]
        gate = dict(author, id="gate", run_id="rD", deps='["tW"]', spec=pin["spec"],
                    status="completed", result=marker)
        self.tasks.append(gate)
        self.lose()
        for row, key, value in ((gate, "status", "ready"), (pin, "managerEpoch", self.d["epoch"]),
                                (decision, "digest", "changed"), (pin, "pending", {"action":"return"}),
                                (gate, "created_by_process_incarnation", "other")):
            with self.subTest(key=key), patch.dict(row, {key:value}):
                self.reject()
        self.check()


if __name__ == "__main__":
    unittest.main()
