"""Explicit Owner settlement. Terminals, native state and the engine are synthetic."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture
from test_org_stop import Fixture
import org_cli as cli
import org_closeout as closeout
import org_policy as policy
import org_resources as resources
import org_state as db
import org_stop as stop
from worktree_host import Refused


class Native(unittest.TestCase):
    def setUp(self):
        self.home = new_fixture()
        self.stub(patch.dict(os.environ, dict(HOME=str(self.home), PATH="/usr/bin:/bin",
                        TMPDIR=str(self.home), CCBOX_ORCA_BIN="/usr/bin/false",
                        CCBOX_ORCA_DOCKER="/usr/bin/false"), clear=True))
        self.setup_observation(str(self.home))

    def setup_observation(self, private):
        """Synthetic native responses, shared with read-only in-memory cases."""
        h = self.host = Fixture()
        self.s = h.team
        self.s.update(db.initial())
        self.d = h.add("D", "director")
        self.w = h.add("W", "worker", "D")
        for n, r in enumerate((self.d, self.w), 1):
            r.update(root=str(db.ROOT), pid=99999999, priv=private, mode="run", agent="codex",
                     recovery=dict(source="container", engine="engine"), cid=str(n)*64)
            h.containers[r["term"]] = r["cid"]
        self.info = h.workers["dW"]
        self.info["worker"]["state"] = "succeeded"
        self.info["dispatch"]["status"] = "completed"
        self.run = dict(id="rD", coordinator_handle="term_D", consumer_generation=1, legacy=0)
        self.term = dict(handle="term_W", ptyId="工作区 1", incarnationId="W", connected=False,
                         writable=False, executionHostId="local", worktreeId="tree",
                         worktreePath=self.w["project"], orphaned=False)
        self.task = dict(id="tW", run_id="rD", deps="[]", status="completed", dispatch_id="dW")
        self.task["result"] = json.dumps(dict(provenance="worker_report", outcome="succeeded",
                                              messageId="msg", reportedBy="term_W", completedBy="term_W"))
        self.tasks = [self.task]
        self.latest = "dW"
        self.engine, self.found = "engine", ""
        original = h.call

        def call(*args):
            if args[1] in ("run-show", "run-current", "task-list", "read", "show"):
                h.calls.append(args)
                if args[1] == "show":
                    return dict(terminal=self.term.copy())
                if args[1] == "read":
                    return dict(terminal=dict(handle="term_W", status="exited"))
                if args[1] == "task-list":
                    return dict(tasks=deepcopy(self.tasks), count=len(self.tasks), runId="rD", legacyReadOnly=False)
                return dict(run=self.run)
            result = original(*args)
            if args[1] == "dispatch-show":
                result["dispatch"].update(id=self.latest, status=self.info["dispatch"]["status"])
            return result

        def docker(host, *args):
            if args == ("info", "-f", "{{.ID}}"):
                return self.engine
            if args == ("ps", "-aq", "--no-trunc", "--filter", "id="+self.w["cid"]):
                return self.found
            self.fail("unexpected Docker action: " + args[0])

        h.call = call
        for module, name, fn in ((db, "Local", lambda *a: h), (stop, "Local", lambda *a: h),
                                 (db, "verify", lambda *a: h), (stop, "verify", lambda *a: h),
                                 (cli, "verify", lambda *a: h), (cli, "badge", lambda *a: None),
                                 (resources, "docker", docker), (stop, "cid_for", self.cid),
                                 (cli, "cid_for", self.cid)):
            self.stub(patch.object(module, name, fn))
        self.stub(patch("worktree_dispatch.docker", docker))
        self.stub(patch("org_review.docker", docker))
        self.stub(patch("org_review.cid_for", self.cid))

    def cid(self, host, term):
        return host.containers.get(term, "")

    def stub(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def exit(self):
        self.host.exit("dW", state="succeeded")
        policy.depart(self.s, "W", "lost")

    def no_send(self):
        self.assertFalse(any(c[1] in ("worker-stop", "worker-release", "check", "send",
                                     "task-create", "task-update", "worker-start")
                             for c in self.host.calls))

    def observe(self):
        return cli.operate(self.s, None, ["release-check", "W"])

    def reject(self):
        before = deepcopy(self.s)
        with self.assertRaises((Refused, ValueError)):
            self.observe()
        self.assertEqual(before, self.s)
        self.no_send()


class AutoRelease(Native):
    def test_owner_only_observation_then_parent_close(self):
        self.exit()
        with self.assertRaises(Refused):
            cli.close(self.s, None, "D")
        with self.assertRaises(ValueError):
            cli.operate(self.s, "D", ["release-check", "W"])
        self.assertFalse(self.observe()["receiptConfirmed"])
        rec = self.w["lastCloseout"]
        self.assertEqual(("release-check", "released", "dW", False),
                         (rec["operation"], rec["release"], rec["dispatch"], rec["receiptConfirmed"]))
        self.assertNotIn("stopPlan", self.d)
        self.reject()
        self.no_send()
        def close(host, *args):
            if args[0] == "info":
                return self.engine
            self.assertEqual(("stop", "-t", "5", self.d["cid"]), args)
            del self.host.containers["term_D"]
        with patch.object(cli, "docker", close):
            self.assertEqual(["D"], cli.close(self.s, None, "D")["closed"])

    def test_bridge_exit_before_leave_only_marks_selected_worker_on_success(self):
        self.w["priv"] = str(self.home / "ccbox-orca.removed")
        self.host.exit("dW", state="succeeded")
        before = deepcopy(self.s)
        with patch.object(os, "kill", return_value=None):
            self.reject()
        with patch.object(os, "kill", side_effect=ProcessLookupError):
            with patch.dict(self.term, incarnationId="changed"):
                self.reject()
            self.assertEqual(before, self.s)
            self.observe()
        self.assertEqual("lost", self.s["sessions"]["W"]["status"])
        self.assertEqual("active", self.s["sessions"]["D"]["status"])
        self.no_send()

    def test_reject_stale_report_keep_open_and_returned_attempt(self):
        self.exit()
        for key, value in (("reportedBy", "term_X"), ("provenance", "manual"), ("outcome", "failed")):
            with patch.dict(self.task, result=json.dumps(dict(json.loads(self.task["result"]), **{key: value}))):
                self.reject()
        with patch.dict(self.info["worker"], startOptions=dict(keepOpen=True)):
            self.reject()
        self.s["reviews"] = [dict(manager="D", runtime=self.host.runtime, runId="rD", taskId="tW",
                                  returned={"dW": "msg"})]
        self.reject()

    def test_read_only_preview_only_for_exited_worker(self):
        self.exit()
        before = deepcopy(self.s)
        proof = dict(unknown=[], terminal=dict(state="exited"), container=dict(state="absent"))
        with patch.object(resources, "inspect", return_value=proof):
            item = closeout.inspect(self.s, "W")["sessions"][0]
            self.assertIn("release-check", [x["action"] for x in item["actions"]])
            proof["container"]["state"] = "stopped"
            item = closeout.inspect(self.s, "W")["sessions"][0]
            self.assertNotIn("release-check", [x["action"] for x in item["actions"]])
        self.assertEqual(before, self.s)
        self.no_send()

    def test_reject_transfer_then_exit_and_unrelated_stop(self):
        self.w["manager"] = "X"
        self.exit()
        self.reject()
        self.w["recovery"]["previousManager"] = "D"
        self.s["sessions"]["other"] = dict(id="other", stopPlan=dict(target="W"))
        self.reject()

    def test_reject_holds_new_owner_and_replacement(self):
        self.exit()
        for row, key, value in (
                (self.info["terminalResource"], "releaseState", "retained"),
                (self.info["terminalResource"], "retainedReason", "user_kept"),
                (self.info["terminalResource"], "retainedReason", "user_requested"),
                (self.info["terminalResource"], "ownerDispatchId", "new"),
                (self.info["observation"], "status", "live"),
                (self.info["dispatch"], "creatorDispatchId", "new"),
                (self.info["worker"], "runtimeEpoch", "other"),
                (self.term, "incarnationId", "replacement"), (self.term, "connected", True),
                (self.run, "consumer_generation", 2), (self.w, "managerEpoch", "new"),
                (self.d, "epoch", "new"), (self.d, "stopPlan", {"id": "pending"}),
                (self.w, "continuedFrom", ["prev"]), (self.w, "role", "leader"),
                (self.w, "busy", True), (self.w, "pending", "transfer"),
                (self.w, "root", "/old"), (self.w, "cid", "short"),
                (self.w["recovery"], "unconfirmed", True),
                (self.task, "status", "ready"), (self.task, "dispatch_id", "new")):
            with self.subTest(key=key), patch.dict(row, {key: value}):
                self.reject()
        for k, value in (("latest", "new"), ("engine", "other")):
            with patch.object(self, k, value):
                self.reject()
        self.host.containers["term_W"] = "replacement"
        self.reject()

    def test_reject_pending_review_start_and_late_child(self):
        self.exit()
        self.s["reviews"] = [dict(runtime=self.host.runtime, runId="rD", taskId="tW", manager="D")]
        self.reject()
        self.s["reviews"].clear()
        self.s["starts"]["op"] = dict(actor="W", state="authorized")
        self.reject()
        self.s["starts"].clear()
        self.host.add("Z", "worker", "W")
        self.reject()

    def test_reject_drift_on_second_probe_and_missing_evidence(self):
        self.exit()
        original = resources._container
        with patch.object(resources, "_container", side_effect=[dict(state="absent"), dict(state="stopped")]):
            self.reject()
        self.assertIs(resources._container, original)
        self.w["recovery"].clear()
        self.reject()
        self.w["recovery"]["engine"] = self.engine
        self.w["departure"].clear()
        self.reject()

    def test_reject_pending_transfer_before_departure(self):
        self.w["pending"] = "transfer"
        self.exit()
        self.reject()


class PendingRequest(Native):
    def issue(self, sub=stop.RELEASE, auto_release="0"):
        args = ["orchestration", sub, "--dispatch", "dW"]
        stop.begin(self.s, self.d, self.host, sub, "dW", self.info, args)
        self.d["busy"] = True
        stop.issue(self.s, self.d, sub, "dW", "term_W", "resourceW",
                   self.w["instance"], self.w["cid"], auto_release)
        stop.end(self.s, self.d)
        self.d.pop("busy")
        self.plan = self.d["stopPlan"]

    def lose(self, manager_first=True, sub=stop.RELEASE):
        self.issue(sub)
        if manager_first:
            policy.depart(self.s, "D", "lost")
            self.assertIsNone(self.w["manager"])
            self.assertNotEqual(self.plan["epoch"], self.w["epoch"])
            self.assertTrue(self.w["pending"])
        self.exit()
        if not manager_first:
            policy.depart(self.s, "D", "lost")

    def check(self):
        return cli.operate(self.s, None, ["stop-check", "D"])

    def blocked(self):
        before = deepcopy(self.s)
        with self.assertRaises(Refused):
            self.check()
        self.assertEqual(before, self.s)
        self.no_send()

    def settled(self):
        request = self.plan["id"]
        result = self.check()
        self.assertFalse(result["receiptConfirmed"])
        self.assertEqual(self.info["terminalResource"]["releaseState"], result["releaseState"])
        self.assertEqual(request, self.w["lastCloseout"]["request"])
        self.assertFalse(self.w["lastCloseout"]["receiptConfirmed"])
        self.assertNotIn("stopPlan", self.d)
        self.assertNotIn("stopFence", self.w)
        self.assertFalse(policy.can_manage(self.s, "D", "W"))
        self.assertEqual(("lost", "lost"), (self.d["status"], self.w["status"]))
        self.assertIn("mailPending", self.d)
        self.blocked()


class LostRequest(PendingRequest):
    def test_manager_first_exact_request_cleared_once(self):
        self.lose()
        self.settled()

    def test_worker_first_has_no_handover(self):
        self.lose(False)
        self.settled()

    def test_release_cannot_settle_by_stop_evidence(self):
        self.info["worker"]["state"] = "stopped"
        self.issue()
        self.host.exit("dW", released=False)
        policy.depart(self.s, "W", "lost")
        self.info["terminalResource"].update(releaseState="not_requested", retainedReason=None)
        self.blocked()
        policy.depart(self.s, "D", "lost")
        self.blocked()

    def test_reader_detached_by_exact_manager_exit_only(self):
        self.lose()
        self.run.update(coordinator_handle=None, consumer_generation=2)
        self.blocked()
        def terminal(host, row):
            return dict(state="exited")
        with patch.object(resources, "_terminal", terminal), \
                patch.object(resources, "_container", return_value=dict(state="absent")):
            del self.host.containers["term_D"]
            with patch.dict(self.run, coordinator_handle="term_X"):
                self.blocked()
            with patch.dict(self.run, consumer_generation=3):
                self.blocked()
            self.settled()

    def test_bridge_died_before_end_clears_only_issued_busy_flag(self):
        self.lose()
        self.plan["phase"] = "issued"
        self.d["busy"] = True
        self.settled()
        self.assertNotIn("busy", self.d)

    def test_worker_still_alive_and_missing_wait(self):
        self.issue()
        policy.depart(self.s, "D", "lost")
        self.blocked()
        self.exit()
        self.term["writable"] = True
        self.blocked()
        self.term["writable"] = False
        self.engine = "moved"
        self.blocked()

    def test_reopened_same_task_rejected(self):
        self.lose()
        self.task["status"] = "ready"
        self.blocked()

    def test_worker_left_manager_still_active_requires_original_exit(self):
        self.issue()
        self.exit()
        with patch.dict(self.term, incarnationId="new"):
            self.blocked()
        with patch.object(resources, "_container", return_value=dict(state="stopped")):
            self.blocked()
        self.assertFalse(self.check()["receiptConfirmed"])
        self.no_send()

    def test_transferred_or_promoted_after_issue_is_not_departure_only(self):
        self.issue()
        self.host.add("X", "director")
        policy._apply(self.s, None, self.w, "worker", "X")
        policy.depart(self.s, "D", "lost")
        self.exit()
        self.blocked()

    def test_promotion_and_return_before_departure(self):
        self.issue()
        policy._apply(self.s, None, self.w, "leader", "D")
        policy._apply(self.s, None, self.w, "worker", "D")
        policy.depart(self.s, "D", "lost")
        self.exit()
        self.blocked()

    def test_late_child_even_if_actor_departed_second(self):
        self.lose(False)
        self.host.add("Z", "worker", "W")
        self.blocked()

    def test_new_generation_reassignment_review_and_continuation(self):
        self.lose(False)
        for obj, field, value in ((self.run, "consumer_generation", 2), (self.w, "role", "leader"),
                (self.w, "continuedFrom", ["prior"]), (self.d, "continuing", "unconfirmed"),
                (self.w, "manager", "X"), (self.w["custody"], "dispatch", "new"),
                (self.d, "transfer", "unconfirmed"), (self.w["recovery"], "engine", "new"),
                (self.s, "reviews", [dict(runtime=self.host.runtime, runId="rD", taskId="tW")])):
            with self.subTest(field=field), patch.dict(obj, {field: value}):
                self.blocked()
        self.latest = "other"
        self.blocked()

    def test_incomplete_events_and_replaced_request(self):
        self.lose()
        for row, field in ((self.d, "departure"), (self.w, "departure"), (self.w, "stopFence")):
            with self.subTest(field=field), patch.dict(row, {field: None}):
                self.blocked()
        with patch.dict(self.s, events=self.s["events"][1:]):
            self.blocked()
        self.plan["id"] = self.w["busy"] = self.w["stopFence"] = "another"
        self.blocked()

    def test_departure_exception_cannot_authorize_supplement_or_docker(self):
        self.lose()
        for phase in ("0", "supplement", "docker"):
            with self.assertRaises(Refused):
                stop._check(self.s, self.d, self.host, self.plan, phase)
        self.no_send()


class ActiveReader:
    def setUp(self):
        super().setUp()
        if self.sub == stop.STOP:
            self.info["worker"]["state"] = "active"
        self.issue(self.sub)
        if self.sub == stop.STOP:
            self.host.exit("dW")
            self.info["dispatch"]["status"] = "failed"
            self.task.update(status="blocked", result=None)
            policy.depart(self.s, "W", "lost")
        else:
            self.exit()
        self.host.calls.clear()

    def test_live_reader_confirmed_at_both_ends(self):
        with patch.object(stop, "verify", wraps=stop.verify) as verify:
            self.assertFalse(self.check()["receiptConfirmed"])
            self.assertGreaterEqual(verify.call_count, 2)
        for command in ("run-current", "run-show"):
            self.assertGreaterEqual(sum(c[1] == command for c in self.host.calls), 2)
        self.assertEqual("active", self.d["status"])
        self.blocked()

    def test_released_still_requires_original_pty_and_absent_cid(self):
        with patch.object(resources, "_container", return_value=dict(state="stopped")):
            self.blocked()
        with patch.dict(self.term, incarnationId="replaced"):
            self.blocked()
        with patch.dict(self.w["recovery"], unconfirmed=True):
            self.blocked()

    def test_coordinator_changed_without_registry_change(self):
        self.run["coordinator_handle"] = "term_X"
        self.blocked()

    def test_new_generation_same_terminal(self):
        self.run["consumer_generation"] = 2
        self.blocked()

    def test_changed_during_validation(self):
        original = self.host.call
        def drift(*args):
            result = original(*args)
            if args[1] == "dispatch-show":
                self.run["consumer_generation"] += 1
            return result
        with patch.object(self.host, "call", drift):
            self.blocked()

    def test_conflicting_run_missing_generation_and_timeout(self):
        original = self.host.call
        def inconsistent(*args):
            if args[1] == "run-show":
                return dict(run=dict(self.run, coordinator_handle=None))
            return original(*args)
        with patch.object(self.host, "call", inconsistent):
            self.blocked()
        for key, value in (("legacy", 1), ("consumer_generation", True),
                           ("consumer_generation", None), ("id", "other")):
            with self.subTest(key=key), patch.dict(self.run, {key: value}):
                self.blocked()
        def timeout(*args):
            if args[1] == "run-current":
                raise Refused("超时")
            return original(*args)
        with patch.object(self.host, "call", timeout):
            self.blocked()

    def test_appointment_and_terminal_must_match(self):
        for obj, field, value in ((self.d, "epoch", "next"), (self.d, "role", "worker"),
                                  (self.d, "cid", "a"*64), (self.d, "instance", "other"),
                                  (self.d["reader"], "instance", "other"),
                                  (self.d, "pending", "transfer"), (self.d, "mailPending", True)):
            with self.subTest(field=field), patch.dict(obj, {field: value}):
                self.blocked()
        with patch.object(stop, "verify", side_effect=[self.host, Refused("实例变化")]):
            self.blocked()


class ActiveStop(ActiveReader, PendingRequest):
    sub = stop.STOP


class ActiveRelease(ActiveReader, PendingRequest):
    sub = stop.RELEASE


class LostStop(PendingRequest):
    def setUp(self):
        super().setUp()
        self.resource = self.info["terminalResource"]
        self.resource.update(releaseState="not_requested", retainedReason=None)
        self.info["worker"]["state"] = "ready"
        self.info["dispatch"]["status"] = "dispatched"
        self.task.update(status="dispatched", result=None)

    def exit(self):
        self.host.exit("dW", released=False)
        self.info["dispatch"]["status"] = "failed"
        self.task["status"] = "blocked"
        policy.depart(self.s, "W", "lost")

    def confirm_stop(self):
        self.settled()
        rec = self.w["lastCloseout"]
        self.assertEqual((stop.STOP, "not_requested"), (rec["operation"], rec["release"]))
        self.assertEqual("owned", self.resource["ownershipState"])

    def test_manager_first_unretained(self):
        self.lose(sub=stop.STOP)
        self.confirm_stop()

    def test_worker_first_unretained_matching_task(self):
        self.lose(False, stop.STOP)
        self.task["status"] = "failed"
        self.info["observation"]["status"] = "missing"
        self.confirm_stop()

    def test_stop_already_released_with_blocked_task(self):
        self.lose(sub=stop.STOP)
        self.resource.update(ownershipState="released", releaseState="released")
        self.settled()
        self.assertEqual("released", self.w["lastCloseout"]["release"])

    def test_retained_at_issue_cannot_become_unretained(self):
        self.resource.update(releaseState="retained", retainedReason="user_requested")
        self.lose(sub=stop.STOP)
        self.blocked()
        self.resource.update(releaseState="not_requested", retainedReason=None)
        self.blocked()

    def test_old_shell_without_retention_evidence(self):
        stop.begin(self.s, self.d, self.host, stop.STOP, "dW", self.info, ["--dispatch", "dW"])
        self.d["busy"] = True
        stop.issue(self.s, self.d, stop.STOP, "dW", "term_W", "resourceW",
                   self.w["instance"], self.w["cid"])
        stop.end(self.s, self.d)
        self.d.pop("busy")
        policy.depart(self.s, "D", "lost")
        self.exit()
        self.blocked()

    def test_shell_retention_or_missing_original_proof(self):
        self.issue(stop.STOP, "1")
        policy.depart(self.s, "D", "lost")
        self.exit()
        self.blocked()
        del self.plan["unretainedStop"]
        self.blocked()

    def test_missing_proof_user_kept_exit_drift_and_late_child(self):
        self.lose(sub=stop.STOP)
        for row, field, value in (
                (self.resource, "retainedReason", "user_kept"),
                (self.resource, "retainedReason", "user_requested"),
                (self.resource, "ownerDispatchId", "replacement"),
                (self.info["worker"], "keepOpenByDefault", True),
                (self.info["observation"], "status", "identity_changed"),
                (self.w, "managerEpoch", "next"), (self.plan, "supplement", True),
                (self.plan, "engine", None), (self.term, "incarnationId", "next"),
                (self.term, "writable", True), (self.task, "status", "ready"),
                (self.task, "dispatch_id", "other"), (self.w["recovery"], "unconfirmed", True)):
            with self.subTest(field=field), patch.dict(row, {field: value}):
                self.blocked()
        with patch.object(resources, "_container", return_value=dict(state="stopped")):
            self.blocked()
        with patch.object(self, "latest", "other"):
            self.blocked()
        self.host.add("Z", "worker", "W")
        self.blocked()


if __name__ == "__main__":
    unittest.main()
