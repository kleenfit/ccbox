"""Owner release-check after both bridges departed, without a stop or release request."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_org_release_check as fixture
from test_release import release
import org_policy as policy
import org_resources as resources


class OrphanRelease(fixture.Native):
    def setUp(self):
        self.setup_observation(None)
        # Fixture.add supplies the native identities. Record real appointment events
        # as well, using the same Owner registration path as a native join.
        self.s["sessions"].clear()
        policy.register(self.s, self.d, None)
        self.d["reader"]["epoch"] = self.w["managerEpoch"] = self.d["epoch"]
        policy.register(self.s, self.w, None)
        self.task.update(created_by_terminal_handle=self.d["term"],
                         created_by_process_incarnation=self.d["instance"],
                         created_by_run_generation=self.d["reader"]["generation"])

        # Native supplies the worker's PTY and Docker probes. Add the departed
        # manager at the same boundary so both real identity checks still run.
        self.manager_term = dict(self.term, handle="term_D", incarnationId="D")
        call = self.host.call
        docker = resources.docker

        def read(*args):
            if args[:2] in (("terminal", "show"), ("terminal", "read")) and args[3] == "term_D":
                self.host.calls.append(args)
                if args[1] == "show":
                    return dict(terminal=self.manager_term.copy())
                return dict(terminal=dict(handle="term_D", status="exited"))
            self.assertNotIn("--from", args, "do not impersonate a departed reader")
            return call(*args)

        def inspect(host, *args):
            if args == ("ps", "-aq", "--no-trunc", "--filter", "id=" + self.d["cid"]):
                return ""
            return docker(host, *args)

        self.host.call = read
        self.stub(patch.object(resources, "docker", inspect))
        self.stub(patch.object(fixture.db, "bridge_gone", return_value=True))
        self.writes = []
        self.stub(patch.object(fixture.stop, "commit",
                               side_effect=lambda state: self.writes.append(deepcopy(state))))

    def depart(self, *, manager_first=True, detached=False):
        if manager_first:
            policy.depart(self.s, "D", "lost")
            self.assertEqual(policy.ORPHANED, self.w["pending"])
        self.exit()
        if not manager_first:
            policy.depart(self.s, "D", "lost")
        del self.host.containers["term_D"]
        if detached:
            self.run.update(coordinator_handle=None, consumer_generation=2)
        self.assertEqual(("lost", "lost"), (self.d["status"], self.w["status"]))
        self.assertEqual(manager_first, self.w["recovery"]["handoff"])
        self.assertIn("mailPending", self.d)
        for row in (self.d, self.w):
            for key in ("stopPlan", "stopBacklog", "stopFence", "lastCloseout"):
                self.assertNotIn(key, row)
        self.assertFalse(any("stopRequest" in e or "stopRequests" in e for e in self.s["events"]))

    def reject(self):
        count = len(self.writes)
        super().reject()  # Compares the entire registry and checks for native mutations.
        self.assertEqual(count, len(self.writes))

    def settled(self, *, manager_first, detached):
        self.depart(manager_first=manager_first, detached=detached)
        with self.assertRaisesRegex(release.Refused, "离线原生派发"):
            release.drained(self.s)
        expected = deepcopy(self.s)
        result = self.observe()
        self.assertEqual(("W", "dW", "released"),
                         (result["sid"], result["dispatch"], result["release"]))
        self.assertIs(result["receiptConfirmed"], False)
        rec = self.s["sessions"]["W"]["lastCloseout"]
        self.assertEqual(("release-check", "dW", "resourceW", "released", "exited", "absent"),
                         tuple(rec[k] for k in ("operation", "dispatch", "resource", "release",
                                                "terminal", "container")))
        self.assertIs(rec["receiptConfirmed"], False)
        self.assertIs(rec["runningBinding"], False)
        for key in ("request", "releaseReceipt", "receiptDigest", "observed"):
            self.assertNotIn(key, rec)
        expected["sessions"]["W"]["lastCloseout"] = rec
        expected["version"] += 1
        self.assertEqual(expected, self.s)
        self.assertEqual([expected], self.writes)
        self.assertFalse(policy.can_manage(self.s, "D", "W"))
        self.no_send()
        release.drained(self.s)
        self.reject()  # A second Owner check cannot write another closeout.

    def test_manager_first_original_reader(self):
        self.settled(manager_first=True, detached=False)

    def test_worker_first_original_reader(self):
        self.settled(manager_first=False, detached=False)

    def test_manager_first_detached_once(self):
        self.settled(manager_first=True, detached=True)

    def test_worker_first_detached_once(self):
        self.settled(manager_first=False, detached=True)

    def depart_pair(self):
        sibling = self.host.add("S", "worker", "D")
        sibling.update(root=self.w["root"], mode="run", agent="codex", cid="3" * 64,
                       recovery=deepcopy(self.w["recovery"]))
        policy.register(self.s, self.s["sessions"].pop("S"), None)
        self.host.exit("dS", state="succeeded")
        self.host.workers["dS"]["dispatch"]["status"] = "completed"
        report = dict(json.loads(self.task["result"]), messageId="other",
                      reportedBy="term_S", completedBy="term_S")
        self.tasks.append(dict(self.task, id="tS", dispatch_id="dS", result=json.dumps(report)))
        self.depart()
        policy.depart(self.s, "S", "lost")
        return sibling

    def test_sibling_under_the_same_manager_stays_unsettled(self):
        sibling = self.depart_pair()
        before = deepcopy(sibling)
        self.assertEqual("dW", self.observe()["dispatch"])
        self.assertEqual(before, self.s["sessions"]["S"])
        self.assertEqual(1, len(self.writes))
        self.no_send()
        with self.assertRaisesRegex(release.Refused, "离线原生派发"):
            release.drained(self.s)

    def test_two_departed_workers_need_separate_evidence_and_cannot_replay(self):
        sibling = self.depart_pair()
        manager = deepcopy(self.d)
        with self.assertRaisesRegex(release.Refused, "离线原生派发"):
            release.drained(self.s)
        self.assertEqual("dW", self.observe()["dispatch"])
        first = deepcopy(self.w)
        # W's terminal and engine replies cannot stand in for S.
        before = deepcopy(self.s)
        with self.assertRaises((fixture.Refused, ValueError)):
            fixture.cli.operate(self.s, None, ["release-check", "S"])
        self.assertEqual(before, self.s)
        self.assertEqual(1, len(self.writes))
        with self.assertRaisesRegex(release.Refused, "离线原生派发"):
            release.drained(self.s)

        self.w, self.info, self.latest = sibling, self.host.workers["dS"], "dS"
        self.term = dict(self.term, handle="term_S", incarnationId="S")
        call = self.host.call

        def read(*args):
            if args[:4] == ("terminal", "read", "--terminal", "term_S"):
                self.host.calls.append(args)
                return dict(terminal=dict(handle="term_S", status="exited"))
            return call(*args)

        with patch.object(self.host, "call", read):
            result = fixture.cli.operate(self.s, None, ["release-check", "S"])
            self.assertEqual(("S", "dS", False),
                             (result["sid"], result["dispatch"], result["receiptConfirmed"]))
            release.drained(self.s)
            after = deepcopy(self.s)
            for sid in ("S", "W"):
                with self.assertRaises((fixture.Refused, ValueError)):
                    fixture.cli.operate(self.s, None, ["release-check", sid])
            self.assertEqual(after, self.s)
        self.assertEqual(first, self.s["sessions"]["W"])
        self.assertEqual(manager, self.d)
        self.assertEqual(2, len(self.writes))
        self.no_send()

    def test_only_owner_and_only_the_worker_sid(self):
        self.depart()
        before = deepcopy(self.s)
        for actor, command, sid in (("D", "release-check", "W"), ("W", "release-check", "W"),
                                    (None, "release-check", "D"), (None, "stop-check", "D")):
            with self.subTest(actor=actor, command=command, sid=sid):
                with self.assertRaises((fixture.Refused, ValueError)):
                    fixture.cli.operate(self.s, actor, [command, sid])
                self.assertEqual(before, self.s)
                self.assertEqual([], self.writes)
                self.no_send()

    def test_retention_wrong_owner_or_incomplete_release(self):
        self.depart()
        resource = self.info["terminalResource"]
        for row, key, value in (
                (resource, "releaseState", "retained"), (resource, "ownershipState", "owned"),
                (resource, "retainedReason", "user_kept"), (resource, "retainedReason", "user_requested"),
                (resource, "ownerDispatchId", "dNext"), (self.info["observation"], "status", "live"),
                (self.info["worker"], "startOptions", dict(keepOpen=True)),
                (self.info["worker"], "keepOpenByDefault", True),
                (self.w, "continuedFrom", ["prior"]), (self.w, "busy", True)):
            with self.subTest(key=key, value=value), patch.dict(row, {key: value}):
                self.reject()

    def test_only_latest_successful_worker_report_without_outstanding_review(self):
        self.depart(manager_first=False)
        for change in (dict(outcome="failed"), dict(provenance="manual"), dict(messageId=None),
                       dict(reportedBy="term_X"), dict(completedBy="term_X")):
            result = json.dumps(dict(json.loads(self.task["result"]), **change))
            with self.subTest(change=change), patch.dict(self.task, result=result):
                self.reject()
        with patch.dict(self.task, status="ready"):
            self.reject()
        with patch.object(self, "latest", "dNext"):
            self.reject()
        with patch.dict(self.info["worker"], state="failed"):
            self.reject()
        with patch.dict(self.s, reviews=[dict(runtime=self.host.runtime, manager="D",
                                             runId="rD", taskId="tW", returned={})]):
            self.reject()
        with patch.object(self.host, "scope", "partial"):
            self.reject()

    def test_transfer_back_does_not_restore_original_appointment(self):
        self.host.add("X", "director")
        policy._apply(self.s, None, self.w, "worker", "X")
        policy._apply(self.s, None, self.w, "worker", "D")
        self.depart()
        self.reject()

    def test_another_session_inherited_the_same_run(self):
        self.depart(detached=True)
        successor = self.host.add("X", "director")
        successor["inheritedMail"] = self.run["id"]
        self.reject()

    def test_incomplete_departure_or_mail_transfer(self):
        self.depart()
        for row, key, value in (
                (self.d, "departure", None), (self.w, "departure", None),
                (self.d["departure"], "children", []), (self.w["departure"], "children", ["Z"]),
                (self.w, "managerEpoch", "other"), (self.d["reader"], "epoch", "other"),
                (self.w["recovery"], "previousEpoch", "other"), (self.w["recovery"], "handoff", False),
                (self.d["recovery"], "unconfirmed", True), (self.w["recovery"], "resumedBy", "X"),
                (self.d, "transfer", dict(target="X")), (self.d, "mailPending", None),
                (self.d, "reader", None), (self.w, "root", "/old")):
            with self.subTest(sid=row.get("id"), key=key), patch.dict(row, {key: value}):
                self.reject()
        events = self.s["events"]
        for i, event in enumerate(events):
            if event["event"] in ("待交接", "失联"):
                remaining = events[:i] + events[i + 1:]
                with self.subTest(missing=(event["target"], event["event"])), patch.dict(self.s, events=remaining):
                    self.reject()

    def test_worker_first_requires_the_original_direct_manager(self):
        self.depart(manager_first=False)
        with patch.dict(self.w["recovery"], previousManager="X"):
            self.reject()
        with patch.dict(self.d["departure"], children=["W"]):
            self.reject()

    def test_original_terminals_and_full_containers_must_have_exited(self):
        self.depart(detached=True)
        original = resources._container
        for row, term in ((self.d, self.manager_term), (self.w, self.term)):
            with self.subTest(sid=row["id"]):
                with patch.dict(term, incarnationId="replacement"):
                    self.reject()
                with patch.dict(term, connected=True, writable=True):
                    self.reject()
                with patch.dict(self.host.containers, {row["term"]: "f" * 64}):
                    self.reject()
                with patch.dict(row["recovery"], engine="other"):
                    self.reject()

                def stopped(host, target):
                    if target["id"] == row["id"]:
                        return dict(state="stopped")
                    return original(host, target)

                with patch.object(resources, "_container", stopped):
                    self.reject()

    def test_bound_reader_cannot_hide_a_live_manager_or_worker(self):
        self.depart()
        with patch.dict(self.manager_term, connected=True, writable=True):
            self.reject()
        with patch.dict(self.task, created_by_process_incarnation="replacement"):
            self.reject()
        with patch.object(fixture.db, "bridge_gone", side_effect=[True, True, True, False]):
            self.reject()

    def test_reader_reassignment_and_generation_mismatch(self):
        self.depart()
        for handle, generation in (("term_X", 1), ("term_X", 2), ("term_D", 2),
                                   ("term_D", True), (None, 1), (None, 3)):
            with self.subTest(handle=handle, generation=generation), \
                    patch.dict(self.run, coordinator_handle=handle, consumer_generation=generation):
                self.reject()
        with patch.dict(self.run, id="rOther"):
            self.reject()
        with patch.dict(self.d["reader"], generation=2):
            self.reject()
        with patch.dict(self.w["custody"], generation=2):
            self.reject()

    def reject_drift(self, command, change):
        call = self.host.call
        probes = 0

        def drift(*args):
            nonlocal probes
            result = call(*args)
            if args[:2] == ("orchestration", command):
                probes += 1
                if probes > 1:
                    result = deepcopy(result)
                    change(result)
            return result

        with patch.object(self.host, "call", drift):
            self.reject()
        self.assertGreaterEqual(probes, 2)

    def test_reader_detaches_between_otherwise_valid_observations(self):
        self.depart(manager_first=False)

        def detach(result):
            result["run"].update(coordinator_handle=None, consumer_generation=2)

        self.reject_drift("run-show", detach)

    def test_delivery_changes_while_message_id_stays_the_same(self):
        self.depart(detached=True)

        def replace_body(result):
            task = result["tasks"][0]
            task["result"] = json.dumps(dict(json.loads(task["result"]), body="changed"))

        self.reject_drift("task-list", replace_body)


if __name__ == "__main__":
    unittest.main()
