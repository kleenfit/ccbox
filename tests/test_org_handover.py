"""Synthetic Owner preflight. No access to real terminals, volumes or mailboxes."""
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
import org_cli
import org_handover as handover
import org_mail
import org_recovery as recovery
from worktree_host import Refused


ROOT = "/examples/示例库 项目"
CATALOG = ROOT + "/.claude/worktrees/索引"
MEDIA = "/examples/素材"
RUNS = ROOT + "/runs"
THREAD = "00000000-0000-7000-8000-000000000001"


class Handover(unittest.TestCase):
    def stub(self, obj, key, **kwargs):
        handle = patch.object(obj, key, **kwargs)
        self.addCleanup(handle.stop)
        return handle.start()

    def setUp(self):
        self.run = dict(id="R", coordinator_handle="L", consumer_generation=3, legacy=0)
        self.row = dict(id="L", term="L", role="leader", manager="D", status="active", epoch="v1",
                        worktree="catalog", tree="id-catalog", branch="catalog", common=ROOT+"/.git",
                        runtime="local", instance="pty", agent="codex", project=CATALOG, native=True,
                        priv="private", cid="cid", custody=dict(run="A", task="job", dispatch="d", coordinator="D"),
                        recovery=dict(sessionId=THREAD, verified=True, writer=[91, 2789], approvalOverride=True,
                                      process=dict(digest="secret"), delegated=[["rw", RUNS], ["ro", MEDIA]],
                                      volume="secret", mountIdentity="mount-fingerprint"))
        self.row["reader"] = org_mail.proof(self.row, self.run)
        self.child = dict(self.row, id="W", status="active", role="worker", manager="L",
                          worktree="other", branch="other", project="/examples/其他",
                          recovery=dict(delegated=[["rw", RUNS+"/截图"]]))
        self.s = dict(sessions={"L":self.row, "W":self.child}, mail=[
            dict(id="q", kind="message", to="L", sender="D", status="queued", body="secret"),
            dict(id="sent", kind="message", to="W", sender="L", status="queued", body="secret"),
            dict(id="read", kind="notice", to="L", status="delivered", body="secret")],
            reviews=[dict(manager="L", runId="R", taskId="pending", reviewId="gate", spec="secret")])
        self.calls = []
        self.verify = self.stub(handover, "verify", return_value=self)
        self.stub(recovery, "match_runtime")
        self.meta = self.stub(recovery, "container", return_value=dict(mountIdentity="mount-fingerprint"))
        self.stub(recovery, "docker", side_effect=AssertionError("unexpected docker"))
        self.decision = self.stub(recovery, "decide", return_value=("resume", "异常退出", "只读历史"))
        self.stub(handover, "containers", return_value=["cid"])
        self.snap = dict(mounts=[], layers={
            CATALOG:dict(kind="business", mode="rw"), RUNS:dict(kind="business", mode="rw"),
            RUNS+"/参考":dict(kind="business", mode="ro"), MEDIA:dict(kind="business", mode="ro"),
            ROOT:dict(kind="business", mode="ro"), "/secret":dict(kind="private", mode="ro"),
            CATALOG+"/.git":dict(kind="git", mode="ro")})
        self.stub(handover, "launch_data", return_value=dict(terminal="L", project=CATALOG, common=ROOT+"/.git",
                                                             snapshot=self.snap, mounts=[]))
        self.snapshot = self.stub(handover.grant_paths, "snapshot", return_value=deepcopy(self.snap))
        self.truncated = False

    def call(self, family, verb, *args):
        self.calls.append((family, verb, args))
        if family in ("terminal", "agent"):
            self.assertEqual(verb, "list")
            items = [] if family == "agent" else [
                dict(handle="L", worktreeId="id-catalog", worktreePath=CATALOG, executionHostId="local", preview="secret")]
            return dict(truncated=False, hostScope=dict(hostIds=["local"], omittedHostIds=[]),
                        totalCount=len(items), **{family+"s":items})
        self.assertEqual(family, "orchestration")
        self.assertIn("--full", args)
        if verb == "worker-show":
            return dict(dispatch=dict(id="d", runId="A", taskId="job", status="dispatched", assigneeHandle="L",
                                      processIncarnation="pty", hostScope=None, launch_token_hash="secret"),
                        worker=dict(dispatchId="d", state="active", runtimeEpoch="local"),
                        terminalResource=dict(ownerDispatchId="d", terminalHandle="L", worktreeId="id-catalog",
                                              endpointId="local", endpointIncarnation="pty", releaseState="retained"))
        if verb == "run-current":
            return dict(run=self.run)
        if verb == "task-list":
            return dict(runId="R", legacyReadOnly=False, count=2, tasks=[
                dict(run_id="R", id="pending", deps="[]", status="dispatched", dispatch_id="active", spec="secret"),
                dict(run_id="R", id="done", deps="[]", status="completed", result="secret")])
        self.assertEqual(verb, "check")
        self.assertIn("--peek", args)
        self.assertNotIn("--ack", args)
        self.assertNotIn("--all", args)
        run, target = ("R", "run:R") if "--run" in args else ("A", "dispatch:d")
        msg = dict(id="msg-"+run, run_id=run, type="question", to_handle=target, subject="secret", body="secret")
        return dict(count=1, acknowledged=None, runId=run, dispatchId="d" if run=="A" else None,
                    messages=[msg], truncated=self.truncated)

    def inspect(self):
        before = deepcopy(self.s)
        result = handover.inspect(self.s, "L")
        self.assertEqual(self.s, before)
        self.assertNotIn("secret", json.dumps(result))
        return result

    def test_pending_continuation_exposes_only_public_recovery_fields(self):
        self.row["continuing"] = "L/next-02"
        op = dict(request="original", state="pending", phase="prepared", run="R", old="old",
                  oldTask="task", worker="W", createdAt=17)
        self.s["continuations"] = {"L/next-02":dict(op, spec="secret", cid="secret", live="secret")}
        result = self.inspect()
        self.assertEqual(result["pendingContinuation"], dict(
            op, continuing="L/next-02", next="请原主管用 orca team continue-check next-02"))
        self.assertIsNone(result["mail"]["native"])

    def test_both_mailboxes_and_only_unfinished_tasks(self):
        result = self.inspect()
        self.assertEqual(result["unknown"], [])
        self.assertEqual(result["recommendation"]["mode"], "retain")
        self.assertEqual(result["tasks"], [dict(id="pending", status="dispatched", dispatch_id="active")])
        self.assertEqual(result["upstream"]["current"]["worker"], "active")
        self.assertEqual(result["children"][0]["id"], "W")
        self.assertEqual(result["reviews"][0]["reviewId"], "gate")
        self.assertEqual([m["id"] for m in result["mail"]["team"]], ["q", "sent"])
        self.assertEqual({m["id"] for m in result["mail"]["native"]}, {"msg-A", "msg-R"})
        self.assertEqual(result["conversation"]["sessionId"], THREAD)
        self.assertEqual(result["conversation"]["observedWriter"], dict(pid=91, start=2789))
        self.assertTrue(result["conversation"]["approvalOverrideRecorded"])
        self.decision.assert_not_called()

    def test_implicit_peek_selected_lower_run_twice(self):
        original = self.call
        def query(family,verb,*args):
            if verb=="inbox":
                self.assertEqual(args[1],"dispatch:d")
                return dict(count=2,messages=[dict(id="m"+str(read),read=read,run_id="A",
                            to_handle="dispatch:d",type="status") for read in (0,1)])
            if verb=="check" and "--run" not in args:
                args=(*args,"--run","R")
            return original(family,verb,*args)
        self.call=query
        result=self.inspect()
        self.assertEqual({m["id"] for m in result["mail"]["native"]}, {"m0","msg-R"})

    def test_business_layers_shared_writers_and_no_private_binds(self):
        result = self.inspect()
        layers = result["mounts"]["currentBusiness"]
        for path, mode in ((ROOT,"ro"), (CATALOG,"rw"), (RUNS,"rw"), (MEDIA,"ro"), (RUNS+"/参考","ro")):
            self.assertIn([mode, path], layers)
        self.assertEqual(len(layers), 5)
        self.assertEqual(result["writers"]["currentTree"]["containers"], ["cid"])
        self.assertEqual(result["writers"]["candidates"][1], dict(
            id="W", status="active", reasons=["可写路径可能重叠"]))
        self.assertTrue(any("缩权" in x for x in result["impact"]))

    def test_no_old_inbox_lookup_after_revocation_generation_change_or_pending_replay(self):
        for target, change in ((self.run, dict(consumer_generation=4)), (self.row, dict(mailPending=True)),
                               (self.row, dict(transfer={"request":"secret"})), (self.row, dict(busy=True)),
                               (self.row, dict(continuing="secret"))):
            with self.subTest(change=change), patch.dict(target, change):
                self.calls.clear()
                result = self.inspect()
                self.assertIsNone(result["mail"]["native"])
                self.assertIsNone(result["tasks"])
                self.assertTrue(result["unknown"])
                self.assertEqual(result["recommendation"]["mode"], "manual")
                self.assertFalse(any(v in ("task-list", "check") for _, v, _ in self.calls))

    def test_unresolved_transfer_still_reports_current_upstream_and_directory_risk(self):
        self.row["pending"] = "待交接"
        self.row.pop("reader")
        self.run = None
        result = self.inspect()
        self.assertEqual(result["mail"]["native"][0]["id"], "msg-A")
        self.assertEqual(result["recommendation"]["mode"], "manual")
        self.assertEqual(result["upstream"]["recorded"]["dispatch"], "d")
        self.assertIn(["rw", RUNS], result["mounts"]["currentBusiness"])

    def test_unknown_is_not_empty_and_exception_details_do_not_leak(self):
        self.truncated = True
        self.meta.return_value = dict(mountIdentity="different")
        result = self.inspect()
        self.assertIsNone(result["mounts"]["currentBusiness"])
        self.assertIsNone(result["mail"]["native"])
        self.assertTrue(result["unknown"])
        self.verify.side_effect = Refused("secret")
        self.calls.clear()
        result = self.inspect()
        self.assertFalse(self.calls)
        self.assertIsNone(result["writers"]["currentTree"])
        self.assertIn(["rw", RUNS], result["mounts"]["recordedExtras"])

    def test_recovery_candidate_only_after_independent_exit_and_existing_policy(self):
        self.row.update(status="lost")
        self.assertEqual(self.inspect()["recommendation"]["mode"], "manual")
        self.decision.assert_not_called()
        self.row.update(native=False, custody=None, reader=None)
        self.child.update(manager=None)
        self.s["reviews"].clear()
        for action in ("resume", "reconnect", "blocked"):
            self.decision.return_value = (action, "待核实", "无审批权")
            self.assertEqual(self.inspect()["recommendation"]["mode"], "manual" if action=="blocked" else action)
        self.s["starts"] = {"secret":dict(id="attempt", actor="L", state="pending")}
        self.assertEqual(self.inspect()["recommendation"]["mode"], "manual")
        self.assertFalse(self.calls)

    def test_drifted_upstream_and_missing_writer_block_native_mail(self):
        self.row["custody"]["dispatch"] = "previous"
        self.row["recovery"].update(verified=False, writer=None)
        result = self.inspect()
        self.assertIsNone(result["upstream"]["current"])
        self.assertIsNone(result["mail"]["native"])
        self.assertIsNone(result["conversation"]["observedWriter"])
        self.assertFalse(any(v == "check" for _, v, _ in self.calls))

    def test_only_owner_cli_can_inspect_without_side_effects(self):
        self.stub(org_cli, "locked", return_value=nullcontext(self.s))
        self.stub(org_cli, "stale", side_effect=AssertionError("must not mutate departed sessions"))
        self.stub(org_cli, "commit", side_effect=AssertionError("must not commit"))
        with patch("builtins.print") as printed:
            org_cli.main("owner", "handover", "L")
        self.assertEqual(json.loads(printed.call_args.args[0])["id"], "L")
        with self.assertRaises(ValueError):
            org_cli.operate(self.s, "L", ["handover", "W"])

    def test_invalid_id_never_queries_host(self):
        with self.assertRaises(Refused):
            handover.inspect(self.s, "other")
        self.verify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
