"""Offline model of Orca's one-way dependency promotion and retained results."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
import org_cli
import org_mail
import org_review
from worktree_host import NoEffects, Refused


def task(name, deps=(), status="pending", spec="处理索引"):
    return dict(id=name, run_id="R", spec=spec, status=status, deps=json.dumps(deps), result=None,
                created_by_terminal_handle="boss", created_by_process_incarnation="pty",
                created_by_run_generation=1)


class Review(unittest.TestCase):
    def setUp(self):
        self.run = dict(id="R", coordinator_handle="boss", consumer_generation=1, legacy=0)
        self.boss = dict(id="B", role="leader", term="boss", instance="pty", runtime="local",
                         epoch=1, status="active", common="repo")
        self.boss["reader"] = org_mail.proof(self.boss, self.run)
        self.state = dict(sessions={"B": self.boss})
        self.rows = {"job": task("job", status="ready"), "plain": task("plain", status="ready")}
        self.writes, self.requests = [], []
        self.env = {}
        self.lose, self.fail = False, False
        self.receipt = "absent"
        for name, hook in (("verify", lambda row, custody: self), ("commit", self.commit)):
            handle = patch.object(org_review, name, hook)
            self.addCleanup(handle.stop)
            handle.start()

    def commit(self, state):
        self.durable = deepcopy(state)

    def call(self, family, verb, *args):
        if family == "terminal":
            self.assertEqual(args[:2], ("--terminal", self.worker["term"]))
            if verb == "show":
                return dict(terminal=dict(handle=self.worker["term"], executionHostId="local",
                                          ptyId=self.worker["instance"].split(":")[0],
                                          incarnationId=self.incarnation))
            self.assertEqual((verb, args[2:]), ("read", ("--limit", "1")))
            return dict(terminal=dict(handle=self.worker["term"], status=self.terminal_state))
        self.assertEqual(family, "orchestration")
        self.assertIn("--full", args)
        def opt(key):
            return args[args.index(key)+1]
        if verb == "request-show":
            self.assertEqual(self.env["ORCA_TERMINAL_HANDLE"], "boss")
            self.assertEqual(opt("--request"), self.requests[0])
            if self.receipt == "timeout":
                raise Refused("timeout")
            return dict(requestId=opt("--request"), state=self.receipt)
        if verb == "dispatch-show":
            self.assertEqual(opt("--task"), "job")
            return dict(dispatch=self.latest)
        if verb == "worker-show":
            self.assertEqual(opt("--dispatch"), self.latest["id"])
            return self.info
        self.assertEqual(opt("--from"), "boss")
        if verb == "run-current":
            return dict(run=self.run)
        self.assertEqual(opt("--run"), "R")
        if verb == "task-list":
            return dict(runId="R", legacyReadOnly=False, tasks=deepcopy(list(self.rows.values())),
                        count=len(self.rows))
        request = opt("--retry-request")
        self.assertEqual(self.durable["reviews"][0]["pending"]["request"], request)
        self.writes.append(verb)
        self.requests.append(request)
        if self.fail in ("rejected", "other"):
            raise NoEffects(request, "rpc", "runtime_error", dict(effectsApplied=False,
                            orchestrationRequestId=request if self.fail == "rejected" else "other"))
        if self.fail:
            raise Refused("unknown")
        if verb == "task-create":
            self.assertNotIn("gate", self.rows)
            row = self.rows["gate"] = task("gate", json.loads(opt("--deps")), spec=opt("--spec"))
        else:
            self.assertEqual(verb, "task-update")
            row = self.rows[opt("--id")]
            row.update(status=opt("--status"), result=opt("--result"))
            if row["status"] == "completed":
                self.promote()
        if self.lose:
            raise Refused("lost")
        return dict(mutation=dict(requestId=request), task=row)

    def promote(self):
        for row in self.rows.values():
            if row["status"] == "pending" and all(self.rows[k]["status"] == "completed"
                                                  for k in json.loads(row["deps"])):
                row["status"] = "ready"

    def deliver(self, dispatch):
        instance = "pty-" + dispatch + ":1"
        term = "term-" + dispatch
        self.worker = self.state["sessions"][term] = dict(
            term=term, runtime="local", instance=instance, tree="索引", native=True,
            id=term, role="worker", common="repo", status="active", manager="B", creator="B",
            managerEpoch=self.boss["epoch"], cid="a"*64,
            custody=dict(dispatch=dispatch, run="R", task="job", generation=1, owner=dispatch,
                         coordinator="boss", endpoint=instance))
        self.latest = dict(id=dispatch, run_id="R", task_id="job", creator_handle="boss",
                           status="completed", assignee_handle=term, process_incarnation=instance)
        self.info = dict(
            dispatch=dict(id=dispatch, runId="R", taskId="job", assigneeHandle=term, status="completed", hostScope=None,
                          processIncarnation=instance, creatorDispatchId=None),
            worker=dict(dispatchId=dispatch, runtimeEpoch="local", state="succeeded", worktreeId="索引",
                        agentTerminalHandle=term),
            terminalResource=dict(ownerDispatchId=dispatch, endpointId="local", terminalHandle=term,
                                  endpointIncarnation=instance, worktreeId="索引", priorOwnerDispatchIds=[],
                                  ownershipState="owned", releaseState="retained", retainedReason="user_requested"))
        report = dict(provenance="worker_report", outcome="succeeded", messageId="msg-"+dispatch,
                      completedBy=term, reportedBy=term, body="private delivery")
        self.rows["job"].update(status="completed", result=json.dumps(report))
        self.promote()

    def review(self, *args):
        return org_review.review(self.state, self.boss, list(args))

    def raw(self, *args):
        return org_review.guard(self.state, self.boss, self, ["orchestration", *args])

    def start(self):
        self.assertEqual(self.review("open", "job")["reviewId"], "gate")
        self.raw("task-create", "--deps", '["gate"]')
        self.rows["down"] = task("down", ["gate"])
        self.rows["tail"] = task("tail", ["down"])

    def test_native_work_needs_no_approval_by_default(self):
        self.raw("worker-start", "--task", "job")
        self.assertFalse(self.writes or self.state.get("reviews"))
        self.rows["down"] = task("down", ["job"])
        self.deliver("attempt1")
        self.assertEqual(self.rows["down"]["status"], "ready")
        with self.assertRaises(Refused):
            self.review("open", "job")
        self.assertFalse(self.writes)

    def test_deliver_return_redeliver_promote_exactly_once(self):
        self.start()
        self.assertEqual(self.review("open", "job")["reviewId"], "gate")
        self.raw("worker-start", "--task", "job", "--keep-open")
        self.deliver("a")
        self.assertEqual(self.rows["gate"]["status"], "ready")
        self.assertEqual(self.rows["down"]["status"], "pending")
        self.review("return", "gate", "a", "补测 private")
        self.assertEqual(self.rows["job"]["status"], "ready")
        self.assertEqual(self.rows["down"]["status"], "pending")
        with self.assertRaises(Refused):
            self.raw("worker-start", "--task", "job", "--keep-open")
        self.released("a")
        self.raw("worker-start", "--task", "job", "--keep-open")
        self.deliver("b")
        self.assertEqual(self.rows["down"]["status"], "pending")
        with self.assertRaises(Refused):
            self.review("approve", "gate", "a")
        self.boss.update(role="director", epoch=2)
        self.boss["reader"]["epoch"] = 2  # independent promotion, same manager of the W
        result = self.review("approve", "gate", "b")
        self.assertEqual((result["reviewStatus"], result["returns"]), ("completed", 1))
        self.assertEqual(self.rows["down"]["status"], "ready")
        self.assertEqual(self.rows["tail"]["status"], "pending")
        self.raw("worker-start", "--task", "down")
        with self.assertRaises(Refused):
            self.review("approve", "gate", "b")
        with self.assertRaises(Refused):
            self.raw("task-update", "--id", "gate", "--status", "ready")
        self.assertEqual(self.writes, ["task-create", "task-update", "task-update"])
        self.assertNotIn("private", json.dumps(self.durable["reviews"]))

    def test_bypass_direct_or_indirect_is_rejected(self):
        self.start()
        self.deliver("a")
        for key in ("job", "gate", "down", "tail", "other-run"):
            for args in (("task-update", "--id", key, "--status", "completed"),
                         ("worker-start", "--task", key, "--agent", "codex")):
                with self.subTest(args=args), self.assertRaises(Refused):
                    self.raw(*args)
        for args in (("task-create", "--deps", '["job"]'),
                     ("task-create", "--deps", '["plain"]', "--deps", '["job"]'),
                     ("worker-start", "--deps", '["gate"]'),
                     ("task-update", "--id", "plain", "--id", "gate"),
                     ("worker-start", "--task", "down", "--run", "other")):
            with self.subTest(args=args), self.assertRaises(Refused):
                self.raw(*args)
        self.raw("task-update", "--note", "进行中")
        self.raw("task-update", "--id", "plain", "--status", "completed")
        self.raw("worker-start", "--task", "plain")
        self.raw("worker-start", "--spec", "常规单")

    def test_authority_latest_dispatch_and_worker_proof(self):
        self.start()
        self.deliver("a")
        for obj, changes in (
                (self.boss, dict(role="worker")), (self.boss, dict(inheritedMail="R")),
                (self.boss, dict(pending=True)), (self.boss, dict(mailPending=True)),
                (self.boss, dict(busy=True)), (self.boss, dict(epoch=3)),
                (self.run, dict(consumer_generation=2)), (self.run, dict(coordinator_handle="other")),
                (self.rows["gate"], dict(deps="[]")), (self.rows["job"], dict(status="ready")),
                (self.rows["job"], dict(created_by_run_generation=3)),
                (self.rows["job"], dict(result='{"provenance":"manual"}')),
                (self.rows["gate"], dict(created_by_process_incarnation="other")),
                (self.latest, dict(creator_handle="other")), (self.latest, dict(id="other")),
                (self.info["dispatch"], dict(runId="other")), (self.info["worker"], dict(state="failed")),
                (self.info["terminalResource"], dict(ownerDispatchId="other")),
                (self.info["terminalResource"], dict(endpointIncarnation="other")),
                (self.info["dispatch"], dict(hostScope={"kind":"remote"})),
                (self.worker["custody"], dict(generation=2)), (self.worker["custody"], dict(owner="stale")),
                (self.worker, dict(role="director")), (self.worker, dict(common="other")),
                (self.worker, dict(manager="other")), (self.worker, dict(pending="待交接"))):
            with self.subTest(changes=changes), patch.dict(obj, changes), self.assertRaises(Refused):
                self.review("approve", "gate", "a")
        self.assertEqual(self.writes, ["task-create"])

    def test_previous_delivery_retained_on_native_reopen(self):
        self.start()
        self.deliver("a")
        old = self.rows["job"]["result"]
        self.review("return", "gate", "a", "补充")
        self.rows["job"].update(status="completed", result=old)
        with self.assertRaises(Refused):
            self.review("approve", "gate", "a")
        self.deliver("b")
        self.rows["job"]["result"] = self.rows["job"]["result"].replace("msg-b", "msg-a")
        with self.assertRaises(Refused):
            self.review("approve", "gate", "b")
        self.assertEqual(self.rows["down"]["status"], "pending")

    def test_unknown_response_reconciles_without_issuing_another_write(self):
        self.lose = True
        for args in (("open", "job"), ("return", "gate", "a", "补做"), ("approve", "gate", "b")):
            if args[0] != "open":
                self.deliver(args[2])
            with self.assertRaises(Refused):
                self.review(*args)
            self.state = deepcopy(self.durable)
            self.boss = self.state["sessions"]["B"]
            result = self.review("show", "job")
            self.assertEqual(result["reviewId"], "gate")
        self.assertEqual(self.rows["gate"]["status"], "completed")
        self.assertEqual(self.writes, ["task-create", "task-update", "task-update"])

    def test_uncertain_create_never_retried_and_existing_deps_not_repaired_retroactively(self):
        self.rows["early"] = task("early", ["job"])
        with self.assertRaises(Refused):
            self.review("open", "job")
        self.assertFalse(self.writes)
        del self.rows["early"]
        self.fail = True
        for _ in range(2):
            with self.assertRaises(Refused):
                self.review("open", "job")
        with self.assertRaises(Refused):
            self.raw("worker-start", "--task", "job", "--keep-open")
        self.raw("worker-start", "--task", "plain")
        self.assertEqual(self.writes, ["task-create"])

    def running(self):
        self.deliver("d")
        self.rows["job"].update(status="dispatched", dispatch_id="d", assignee_handle="term-d", result=None)
        self.latest.update(status="dispatched")
        self.info["dispatch"].update(status="dispatched", capabilityRevokedAt=None)
        self.info["worker"].update(state="ready")

    def departed(self, released=False):
        self.worker.update(status="closed" if released else "lost", manager=None,
                           recovery=dict(source="container", engine="test", handoff=False, previousManager="B",
                                         previousRole="worker", endedAt=10))
        self.incarnation, self.terminal_state = "1", "exited"
        self.info["observation"] = dict(status="identity_changed" if released else "exited")
        if released:
            self.info["terminalResource"].update(ownershipState="released", releaseState="released",
                                                retainedReason=None)

    def released(self, did):
        self.departed(released=True)
        self.info["observation"]["status"] = "exited"
        self.worker["lastCloseout"] = dict(dispatch=did, release="released", operation="worker-release")

    def test_keep_open_required_for_initial_and_rework_starts(self):
        self.start()
        for dispatch in ("d", "e"):
            with self.assertRaisesRegex(Refused, "keep-open"):
                self.raw("worker-start", "--task", "job")
            self.raw("worker-start", "--task", "job", "--keep-open")
            self.deliver(dispatch)
            self.review("return", "gate", dispatch, "补做")
            self.released(dispatch)
            self.assertEqual(self.rows["down"]["status"], "pending")
        self.assertEqual(self.writes.count("task-create"), 1)

    def test_retry_cannot_hide_target_or_omit_retention(self):
        self.start()
        self.deliver("d")
        self.rows["job"]["status"] = "failed"
        self.info["dispatch"]["status"] = "failed"
        for args in (["--keep-open"], ["--task", "plain", "--keep-open"], ["--task", "job"]):
            with self.subTest(args=args), self.assertRaises(Refused):
                self.raw("worker-start", "--retry-of", "d", *args)
        self.raw("worker-start", "--retry-of", "d", "--task", "job", "--keep-open")

    def test_running_open_requires_current_retained_dispatch_without_side_effects(self):
        self.running()
        resource = self.info["terminalResource"]
        for obj, change in ((resource, dict(releaseState="not_requested", retainedReason=None)),
                            (resource, dict(retainedReason="user_kept")), (resource, dict(ownerDispatchId="old")),
                            (self.info["dispatch"], dict(capabilityRevokedAt=1)),
                            (self.info["dispatch"], dict(creatorDispatchId="other")),
                            (self.rows["job"], dict(dispatch_id="old")),
                            (self.worker, dict(busy=True)),
                            (self.worker, dict(manager="other"))):
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(Refused):
                self.review("open", "job")
        self.assertFalse(self.writes or self.state.get("reviews"))
        self.start()
        self.assertEqual(self.writes, ["task-create"])

    def test_prepare_interrupted_then_issue_once_as_original_manager(self):
        def interrupt(state):
            self.commit(state)
            raise OSError("interrupted")
        with patch.object(org_review, "commit", interrupt), self.assertRaises(OSError):
            self.review("open", "job")
        self.state = self.durable
        self.boss = self.state["sessions"]["B"]
        op = self.state["reviews"][0]["pending"]
        self.assertEqual(op["phase"], "prepared")
        with self.assertRaises(Refused):
            self.review("open", "job")
        for obj, change in ((self.boss, dict(role="worker")), (self.boss, dict(epoch=2)),
                            (self.run, dict(consumer_generation=2)), (self.boss, dict(inheritedMail="R")),
                            (self.rows, dict(bypass=task("bypass", ["job"])))):
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(Refused):
                self.review("recover", "job")
        self.assertFalse(self.writes)
        for _ in range(2):
            self.assertEqual(self.review("recover", "job")["reviewId"], "gate")
        self.assertEqual(self.requests, [op["request"]])

    def test_delivered_before_prepared_recovery_must_have_provenance(self):
        self.running()
        def interrupt(state):
            self.commit(state)
            raise OSError("interrupted")
        with patch.object(org_review, "commit", interrupt), self.assertRaises(OSError):
            self.review("open", "job")
        self.deliver(self.latest["id"])
        with patch.dict(self.rows["job"],result="unverified"), self.assertRaises(Refused):
            self.review("recover", "job")
        self.assertFalse(self.writes)
        self.assertEqual(self.review("recover", "job")["reviewId"], "gate")
        self.assertEqual(self.writes, ["task-create"])

    def test_explicit_no_effects_also_needs_unchanged_tasks_and_absent_receipt(self):
        # Synthetic contract only. A normal CLI rejection may omit effectsApplied.
        self.fail = "rejected"
        with self.assertRaises(Refused):
            self.review("open", "job")
        self.fail = False
        for self.receipt in ("pending", "completed", "timeout"):
            with self.assertRaises(Refused):
                self.review("recover", "job")
        self.receipt = "absent"
        for obj, change in ((self.rows, dict(other=task("other"))), (self.rows["job"], dict(status="failed")),
                            (self.rows["plain"], dict(spec="changed"))):
            with patch.dict(obj, change), self.assertRaises(Refused):
                self.review("recover", "job")
        self.assertEqual(self.writes, ["task-create"])
        self.assertEqual(self.review("recover", "job")["reviewId"], "gate")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(len(set(self.requests)), 1)
        self.assertEqual(self.state["reviews"][0]["rejected"][0]["request"], self.requests[0])

    def test_unproven_or_conflicting_failure_never_reissued(self):
        self.fail = "other"
        with self.assertRaises(Refused):
            self.review("open", "job")
        self.fail = False
        for _ in range(2):
            with self.assertRaisesRegex(Refused, "禁止重复"):
                self.review("recover", "job")
        self.assertEqual(self.writes, ["task-create"])

    def test_lost_creation_receipt_recover_finds_exactly_one_gate(self):
        self.lose = True
        with self.assertRaises(Refused):
            self.review("open", "job")
        # The gate is visible natively even before the host knows its ID.
        with self.assertRaises(Refused):
            self.review("open", "gate")
        with patch.dict(self.rows, other=dict(self.rows["gate"], id="other")), self.assertRaises(Refused):
            self.review("recover", "job")
        self.assertEqual(self.review("recover", "job")["reviewId"], "gate")
        self.assertEqual(self.writes, ["task-create"])

    @patch.object(org_review, "docker", side_effect=lambda host, cmd, *args: "test" if cmd=="info" else "")
    @patch.object(org_review, "cid_for", return_value="")
    def test_auto_release_return_and_abnormal_exit_after_redelivery(self, cid, docker):
        self.start()
        self.deliver("old")
        self.departed(released=True)
        self.assertEqual(self.review("show", "job")["reviewStatus"], "ready")
        self.assertEqual(self.rows["down"]["status"], "pending")
        for self.incarnation, self.terminal_state in (("2", "exited"), ("1", "running")):
            with self.assertRaises(Refused):
                self.review("approve", "gate", "old")
        self.terminal_state = "exited"
        self.review("return", "gate", "old", "补充")
        self.raw("worker-start", "--task", "job", "--keep-open")
        self.deliver("new")
        self.departed()
        with self.assertRaises(Refused):
            self.review("approve", "gate", "old")
        self.assertEqual(self.rows["down"]["status"], "pending")
        self.review("approve", "gate", "new")
        self.assertEqual(self.rows["down"]["status"], "ready")
        with self.assertRaises(Refused):
            self.review("approve", "gate", "new")
        self.assertEqual(self.writes, ["task-create", "task-update", "task-update"])
        self.assertEqual(cid.call_count, 3)
        self.assertEqual(docker.call_count, 6)
        docker.assert_any_call(self, "ps", "-aq", "--no-trunc", "--filter", "id="+"a"*64)

    @patch.object(org_review, "docker", side_effect=lambda host, cmd, *args: "test" if cmd=="info" else "")
    @patch.object(org_review, "cid_for", return_value="")
    def test_archived_delivery_never_revives_authority_or_infers_exit(self, cid, docker):
        self.start()
        self.deliver("d")
        self.departed()
        old = self.worker["recovery"]
        for obj, change in (
                (self.worker, dict(role="leader")), (old, dict(handoff=True)), (old, dict(previousManager="other")),
                (self.worker, dict(managerEpoch=2)), (self.state["reviews"][0], dict(managerEpoch=2)),
                (old, dict(resumedBy="new")), (old, dict(engine="other")), (self.boss, dict(mailPending=True)),
                (self.boss, dict(epoch=2)), (self.boss, dict(inheritedMail="R")), (self.run, dict(consumer_generation=3)),
                (self.latest, dict(id="newer")), (self.rows["job"], dict(status="ready")),
                (self.info["observation"], dict(status="live")), (self.info["terminalResource"], dict(ownerDispatchId="next")),
                (self.info, dict(handedOnTo="other")), (self.info["worker"], dict(state="abandoned"))):
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(Refused):
                self.review("approve", "gate", "d")
        self.boss.update(role="director", epoch=2)
        self.boss["reader"]["epoch"] = 2
        with self.assertRaises(Refused):
            self.review("approve", "gate", "d")
        self.boss.update(role="leader", epoch=1)
        self.boss["reader"]["epoch"] = 1
        with patch.object(org_review, "docker", side_effect=["test", "a"*64]), self.assertRaises(Refused):
            self.review("approve", "gate", "d")
        cid.return_value = "occupied"
        with self.assertRaises(Refused):
            self.review("return", "gate", "d", "补做")
        self.assertEqual(self.writes, ["task-create"])
        self.assertEqual(self.rows["down"]["status"], "pending")

    def test_cli_routes_review_and_blocks_direct_native_approval(self):
        self.boss["native"] = False
        opened = org_cli.operate(self.state, "B", ["review", "open", "job"])
        with patch.object(org_cli, "verify", return_value=self), self.assertRaisesRegex(Refused, "team review"):
            org_cli.gate(self.state, self.boss, ["orchestration", "task-update", "--id", opened["reviewId"],
                                                 "--status", "completed"])
        self.assertFalse(self.boss.get("busy"))
        self.assertEqual(self.writes, ["task-create"])


if __name__ == "__main__":
    unittest.main()
