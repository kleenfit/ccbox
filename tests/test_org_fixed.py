"""Fixed D -> L -> W teams, with a private host registry and no external processes."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
import org_mail as mail
import org_policy as policy
import org_state as db
import org_stop as stop
from worktree_host import Refused


class FixedTeam(unittest.TestCase):
    runtime = "rt"

    def setUp(self):
        self.home = new_fixture()
        env = patch.dict(os.environ, {"HOME": str(self.home), "TMPDIR": str(self.home), "PATH": ""}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.s = db.initial()
        self.d = self.add("D", "director")
        self.runs = {"term_D": dict(id="run_D", coordinator_handle="term_D",
                                   consumer_generation=1, legacy=0)}
        self.d["reader"] = mail.proof(self.d, self.runs["term_D"])
        self.l = self.add("L", "worker", "D", managerEpoch=self.d["epoch"], custody=dict(
            run="run_D", task="task_L", dispatch="ctx_L", owner="ctx_L", coordinator="term_D",
            endpoint="pty:L", generation=1))
        self.info = dict(
            dispatch=dict(id="ctx_L", runId="run_D", taskId="task_L", status="dispatched",
                          creatorDispatchId=None, followUpOf=None, capabilityRevokedAt=None,
                          assigneeHandle="term_L", processIncarnation="pty:L"),
            worker=dict(state="ready", dispatchId="ctx_L", runtimeEpoch="rt", worktreeId="tree_L",
                        agentTerminalHandle="term_L"),
            terminalResource=dict(id="res_L", worktreeId="tree_L", terminalHandle="term_L",
                                  endpointIncarnation="pty:L", endpointId="rt", ownershipState="owned",
                                  releaseState="retained", retainedReason="user_requested",
                                  originDispatchId="ctx_L", ownerDispatchId="ctx_L",
                                  priorOwnerDispatchIds=[]),
            observation=dict(status="live", exactWorker=True))
        self.badge = Path(self.l["priv"]) / "lead"
        authenticated = patch.object(db, "verify", side_effect=self.verify)
        authenticated.start()
        self.addCleanup(authenticated.stop)

    def add(self, sid, role, manager=None, **extra):
        private = self.home / ("ccbox-orca." + sid)
        private.mkdir(mode=0o700)
        row = dict(id=sid, role=role, native=bool(extra.get("custody")), term="term_"+sid,
                   agent="codex", pid=os.getpid(), cid=sid * 64, priv=str(private),
                   runtime=self.runtime, common="/示例库/.git", project="/示例库/工作树 "+sid,
                   tree="tree_"+sid, instance="pty:"+sid, **extra)
        (private / "cid").write_text(row["cid"])
        (private / "pid").write_text(str(row["pid"]))
        return db.record(self.s, row, manager)

    def verify(self, row, custody):
        self.assertTrue(custody)
        if row["status"] != "active" or not db.marked(row):
            raise Refused("lost")
        return self

    def call(self, *args):
        if args[:3] == ("orchestration", "run-current", "--from"):
            return dict(run=self.runs.get(args[3]))
        if args == ("orchestration", "worker-show", "--dispatch", self.info["dispatch"]["id"], "--full"):
            return deepcopy(self.info)
        raise AssertionError(args)

    def appoint(self):
        return db.change(self.s, "D", "L", "leader")

    def test_older_sibling_stop_does_not_revoke_fixed_leader_on_separate_tree(self):
        self.appoint()
        other=self.add("A","worker","D",managerEpoch=self.d["epoch"],custody=dict(
            dispatch="ctx_A",run="run_D",task="task_A",owner="ctx_A",coordinator="term_D",generation=1))
        policy.change(self.s,"D","A","leader",fixed=dict(dispatch="ctx_A",resource="res_A",
                      managerEpoch=self.d["epoch"]))
        self.assertEqual(other["role"],"leader")
        other["busy"]=other["stopFence"]="wait"
        self.d["stopPlan"]=dict(id="wait",target="A",phase="unknown",cid=other["cid"],
            actorEpoch=self.d["epoch"],binding=dict(dispatch="ctx_A",run="run_D",task="task_A",
            resource="res_A",prior=[],**{k:other[k] for k in ("tree","term","instance","runtime")}))
        self.runs["term_L"]=dict(id="run_L",legacy=0,coordinator_handle="term_L",consumer_generation=1)
        self.l["reader"]=mail.proof(self.l,self.runs["term_L"])
        worker=self.add("W","worker","L",custody=dict(dispatch="ctx_W",task="task_W",run="run_L"))
        db.eligible(self.s,self.l)
        self.assertEqual(mail.authorize(self.s,self.l,self,"run_L")["id"],"run_L")
        self.assertTrue(policy.can_manage(self.s,"L","W"))
        with patch.dict(self.l,tree=other["tree"]),self.assertRaises(Refused):
            db.eligible(self.s,self.l)
        with patch.dict(other,cid="different"),self.assertRaises(Refused):
            db.eligible(self.s,self.l)
        # The sibling's employee can still deliver. Its manager can then
        # report upstream after its own employee has actually closed.
        args=lambda letter:["orchestration","send","--type","worker_done","--task-id","task_"+letter,
                            "--dispatch-id","ctx_"+letter,"--body","delivered"]
        with patch.object(mail,"clear_inbox") as empty:
            item=deepcopy(self.info)
            item["dispatch"].update(id="ctx_W",runId="run_L",taskId="task_W",creatorDispatchId="ctx_L",
                                    processIncarnation="pty:W",assigneeHandle="term_W")
            item["worker"].update(dispatchId="ctx_W")
            item["terminalResource"].update(ownerDispatchId="ctx_W",endpointIncarnation="pty:W",
                                             terminalHandle="term_W")
            with patch.dict(self.info,item):
                mail.begin(self.s,worker,self,args("W"))
            self.assertEqual(worker.pop("recordReceipt"),"send")
            self.assertRaises(Refused,mail.begin,self.s,self.l,self,args("L"))
            worker["status"]="closed"
            db.eligible(self.s,self.l)
            mail.begin(self.s,self.l,self,args("L"))
            self.assertEqual(self.l.pop("recordReceipt"),"send")
            self.assertEqual(empty.call_count,2)
        self.assertEqual(other["stopFence"],"wait")

    def test_fixed_appointment_preserves_native_binding_and_distinct_runs(self):
        original = deepcopy(self.l["custody"])
        old_epoch = self.l["epoch"]
        result = self.appoint()
        self.assertTrue(result["fixedLeader"] and self.badge.is_file())
        self.assertEqual(result["manager"], "D")
        self.assertNotEqual(self.l["epoch"], old_epoch)
        self.assertEqual(self.l["custody"], original)
        self.assertEqual(self.l["fixed"], dict(resource="res_L", dispatch="ctx_L",
                                              managerEpoch=self.d["epoch"]))
        self.assertNotIn("reader", self.l)
        self.runs["term_L"] = dict(id="run_L", coordinator_handle="term_L",
                                   consumer_generation=1, legacy=0)
        self.l["reader"] = mail.proof(self.l, self.runs["term_L"])
        self.add("W", "worker", "L", custody=dict(dispatch="ctx_W"))
        db.eligible(self.s, self.l)
        self.assertTrue(policy.can_manage(self.s, "L", "W"))
        self.assertEqual(mail.authorize(self.s, self.l, self, "run_L")["id"], "run_L")
        with self.assertRaises(Refused):
            mail.authorize(self.s, self.l, self, "run_D")

    def test_owner_can_appoint_under_original_od_but_unrelated_director_cannot(self):
        self.add("X", "director")
        with self.assertRaises(ValueError):
            db.change(self.s, "X", "L", "leader")
        self.assertFalse(self.badge.exists())
        db.change(self.s, None, "D", "od")
        result = db.change(self.s, None, "L", "leader", manager="D")
        self.assertTrue(result["fixedLeader"])
        db.eligible(self.s, self.l)

    def test_plain_policy_cannot_infer_a_native_appointment_from_rank(self):
        result = policy.change(self.s, "D", "L", "leader")
        self.assertEqual(result["role"], "worker")
        self.assertTrue(result["pending"])
        self.assertNotIn("fixed", result)
        with self.assertRaises(Refused):
            self.appoint()
        policy.change(self.s, "D", "L", "worker")
        with self.assertRaises(ValueError):
            policy.change(self.s, "D", "L", "leader", fixed={"managerEpoch": "stale"})
        with patch.dict(self.l, role="leader"), self.assertRaises(Refused):
            db.eligible(self.s, self.l)

    def test_unappointed_or_unverified_supervisor_cannot_grant_privileges(self):
        for item, change in (
            (self.d, dict(role="leader")), (self.d, dict(native=True)),
            (self.d, dict(mailPending="待解绑")), (self.d, dict(inheritedMail="run_D")),
            (self.d, dict(pending="待交接")), (self.d, dict(status="lost")),
            (self.d, dict(common="/另一仓库/.git")), (self.d, dict(runtime="other")),
            (self.d, dict(epoch="reappointed")), (self.l, dict(creator="X")),
            (self.l, dict(continuedFrom=["old"])), (self.l, dict(mailPending="旧信")),
            (self.l, dict(reader=self.d["reader"])),
        ):
            with self.subTest(change=change), patch.dict(item, change), self.assertRaises(Refused):
                db.fixed_chain(self.s, self.l, self, appoint=True)
        self.runs["term_L"] = dict(id="other", legacy=0, coordinator_handle="term_L",
                                   consumer_generation=1)
        with self.assertRaises(Refused):
            self.appoint()
        self.assertFalse(self.badge.exists())

    def test_every_use_rechecks_upstream_generation_creator_terminal_and_resource(self):
        self.appoint()
        for item, change in (
            (self.runs["term_D"], dict(consumer_generation=2)),
            (self.runs["term_D"], dict(coordinator_handle="term_X")),
            (self.d["reader"], dict(instance="replaced")),
            (self.l["custody"], dict(generation=2)), (self.l["custody"], dict(owner="old")),
            (self.info["dispatch"], dict(creatorDispatchId="ctx_foreign")),
            (self.info["dispatch"], dict(processIncarnation="pty:replaced")),
            (self.info["dispatch"], dict(capabilityRevokedAt="now")),
            (self.info["worker"], dict(state="outcome_unknown")),
            (self.info["worker"], dict(state="succeeded")),
            (self.info["terminalResource"], dict(id="replacement")),
            (self.info["terminalResource"], dict(priorOwnerDispatchIds=["old"])),
            (self.info["terminalResource"], dict(ownershipState="released")),
            (self.info["terminalResource"], dict(worktreeId="another")),
            (self.info["observation"], dict(exactWorker=False)),
            (self.info, dict(handedOnTo="successor")),
        ):
            with self.subTest(change=change), patch.dict(item, change), self.assertRaises(Refused):
                db.eligible(self.s, self.l)
        (Path(self.d["priv"]) / "cid").write_text("replacement")
        with self.assertRaises(Refused):
            db.eligible(self.s, self.l)

    def test_pending_transfer_blocks_management_but_keeps_original_owner(self):
        self.appoint()
        self.add("X", "director")
        result = db.change(self.s, None, "L", "leader", manager="X")
        self.assertTrue(result["pending"])
        self.assertEqual(result["manager"], "D")
        with self.assertRaises(Refused):
            db.eligible(self.s, self.l)
        self.assertFalse(policy.can_manage(self.s, "X", "L"))
        db.change(self.s, None, "L", "leader", manager="D")
        db.eligible(self.s, self.l)
        policy.depart(self.s, "D", "lost")
        with self.assertRaises(Refused):
            db.eligible(self.s, self.l)

    def test_stop_or_continuation_first_cannot_commit_a_concurrent_promotion(self):
        for sid, field in (("D", "busy"), ("D", "stopPlan"), ("L", "busy"),
                           ("L", "continuing"), ("D", "continuing")):
            with self.subTest(sid=sid, field=field):
                with db.locked() as s:
                    s["sessions"][sid][field] = True
                    with self.assertRaises(Refused):
                        db.change(s, "D", "L", "leader")
                with db.locked() as actual:
                    self.assertEqual(actual["sessions"]["L"]["role"], "worker")
                    self.assertNotIn("fixed", actual["sessions"]["L"])
                    self.assertFalse(self.badge.exists())

    def test_promotion_first_requires_leaf_reclamation_and_fresh_stop_request(self):
        request = ["orchestration", "worker-stop", "--dispatch", "ctx_L"]
        stop.begin(self.s, self.d, self, stop.STOP, "ctx_L", self.info, request)
        stale = self.d.pop("stopPlan")
        self.appoint()
        with patch.dict(self.d, busy=True, stopPlan=stale), patch.object(stop, "verify", return_value=self):
            with self.assertRaises(Refused):
                stop.issue(self.s, self.d, stop.STOP, "ctx_L", "term_L", "res_L", "pty:L", self.l["cid"])
        self.add("W", "worker", "L", custody=dict(dispatch="ctx_W"))
        with self.assertRaises(Refused):
            stop.begin(self.s, self.d, self, stop.STOP, "ctx_L", self.info, request)
        self.assertNotIn("stopFence", self.l)

    def test_mount_warning_survives_transfer_without_disclosing_private_launch_data(self):
        self.l["recovery"] = dict(mounts=[["ro","/素材 目录"]], delegated=[["rw","/主仓库/runs"]],
                                  private="secret")
        result = self.appoint()
        pending = db.change(self.s, None, "L", "worker")
        self.assertTrue(pending["pending"])
        for view in (result, pending):
            self.assertEqual(view["extraMounts"], [["ro","/素材 目录"],["rw","/主仓库/runs"]])
            self.assertIn("不会卸载", view["mountWarning"])
            self.assertNotIn("private", view)
        self.assertNotIn("extraMounts", db.public(self.d))


if __name__ == "__main__":
    unittest.main()
