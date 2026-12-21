"""Original selected starts. No terminal or online model in this suite."""
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture
from test_org_stop import Fixture, Refused
import org_state as db
import org_cli
import org_mail as mail
import model_start as start
import org_stop as stop
import worktree_dispatch as dispatch

REQ="00000000-0000-7000-8000-000000000093"


class Starts(unittest.TestCase):
    def setUp(self):
        self.h=h=Fixture()
        self.s=h.team
        self.a=a=h.add("L","leader")
        self.w=w=h.add("W","worker","L")
        h.tree=a["tree"]
        h.priv=h.store=new_fixture()
        a.update(priv=str(h.priv),busy=True,recordReceipt="worker-start")
        (h.priv/"lead").touch()
        h.instance,h.handle=a["instance"],a["term"]
        h.guard=lambda: None
        w.update(manager=None,status="closed",agent="claude",branch="main",device=1,inode=5,
                 departure=dict(epoch="e",children=[]),
                 recovery=dict(previousEpoch="e",previousManager="L",previousRole="worker",
                               source="container",endedAt=123,handoff=False))
        self.tree=dict(id=w["tree"],instanceId=w["worktree"],path=w["project"],branch="main",dev=1,ino=5)
        self.opts={"--agent":"claude","--run":"rL","--task":"tW","--retry-of":"dW","--worktree":"current",
                   "--model":"opus","--effort":"high"}
        self.new={"--agent":"claude","--model":"opus","--effort":"high","--worktree":"current"}
        self.record=info=h.workers["dW"]
        info["dispatch"]["status"]="failed"
        info["worker"]["startOptions"]=dict(agent="claude")
        h.exit("dW",state="failed")
        self.wire=dict(runId="rL",taskId="tN",dispatchId="dN",state="ready",
                       launch=dict(requested=dict(agent="claude",model="opus",effort="high")),
                       mutation=dict(replayed=False,requestId=REQ),run=dict(id="rL",created=False))
        self.observation=dict(state="completed",requestId=REQ,method="orchestration.workerStart",receipt=self.wire)
        self.raw=h.call
        def call(*args):
            if args[:2]==("orchestration","request-show"):
                h.calls.append(args)
                self.assertEqual(args[2:],("--request",REQ,"--full"))
                return deepcopy(self.observation)
            return self.raw(*args)
        h.call=call
        for target,name,value in ((db,"current",a),(db,"verify",h),(org_cli,"verify",h),
                                  (db,"locked",nullcontext(self.s)),(db,"commit",None),
                                  (org_cli,"commit",None),(start,"checkout_identity",self.tree),
                                  (stop,"_gone",None)):
            p=patch.object(target,name,return_value=value)
            self.addCleanup(p.stop)
            p.start()

    def reserve(self, opts=None):
        start.reserve(self.h,REQ,opts or self.new,None)

    def finish(self, rc=0, raw=None):
        data = dict(ok=True,_meta=dict(runtimeId=self.h.runtime),result=self.wire)
        (self.h.priv/"out").write_bytes(json.dumps(data).encode() if raw is None else raw)
        try:
            mail.finish(self.s,self.a,rc)
        finally:
            self.a.pop("busy",None)

    def first(self):
        a=self.a
        self.reader=a.pop("reader")
        self.wire["run"]["created"]=True
        a.update(newRun="worker-start",mailProbe=dict(method="worker-start",identity=mail._identity(a),
                 full=True,json=True,run=None,consumes=False))
        with patch.object(mail,"current",return_value=None):
            self.reserve()
        def replacing(*args):
            if args[1]=="run-current":
                return dict(run=dict(id="rL",coordinator_handle="term_L",legacy=0,consumer_generation=1))
            return self.api(*args)
        self.api=self.h.call
        self.h.call=replacing

    def test_first_run_drift_before_issue(self):
        a=self.a
        a.pop("reader")
        a.update(newRun="worker-start")
        with patch.object(mail,"current",return_value={"id":"rNew"}),self.assertRaises(Refused):
            self.reserve()
        self.assertFalse(a.get("modelStarting") or a.get("receipts"))
        a.pop("newRun")
        with patch.object(mail,"current",return_value=None),self.assertRaises(Refused):
            self.reserve()

    def test_replayed_wrong_mutation_or_swapped_pins_are_not_a_recovered_receipt(self):
        self.reserve()
        self.finish(75,b"")
        for obj,key,bad in ((self.wire["mutation"],"requestId","previous"),
                            (self.wire["mutation"],"replayed",True),
                            (self.wire["launch"]["requested"],"model","different"),
                            (self.wire["run"],"id","rNew"),(self.wire,"state","starting"),
                            (self.a,"cid","other"),(self.a,"instance","other")):
            with patch.dict(obj,{key:bad}),self.assertRaises(Refused):
                start.review(self.s,self.a,self.h,REQ)
            self.assertEqual(self.a.get("modelStarting"),REQ)
        self.assertEqual(start.review(self.s,self.a,self.h,REQ)["dispatch"],"dN")
        self.assertNotIn("modelStarting",self.a)

    def test_before_readiness_requires_prior_claim_and_exact_failure(self):
        self.s["sessions"].pop("W")
        self.record["worker"]["stage"]="agent_readiness"
        self.record["dispatch"].update(assigneeHandle=None,processIncarnation=None)
        r=self.record["terminalResource"]
        proof=dict(request=REQ,checkout=self.tree,terminal=r["terminalHandle"],incarnation=r["endpointIncarnation"],
                   tree=self.tree["id"],dispatch="dW",task="tW",run="rL")
        self.wire.update(taskId="tW",dispatchId="dW",state="failed")
        self.reserve()
        self.finish()
        path=start.claim_path(self.h.store,r["terminalHandle"])
        def verified():
            return start.verify_retry(self.s,self.a,self.h,self.opts,self.tree)
        with patch.object(start,"cid_for",return_value="") as cid,patch.object(start,"confirm_exit") as exited:
            with self.assertRaises((Refused,OSError)):
                verified()
            path.write_text(json.dumps(proof))
            self.assertEqual(verified(),self.tree)
            exited.assert_called_once()
            cid.return_value="live"
            with self.assertRaises(Refused):
                verified()
            cid.return_value=""
            for change in (dict(checkout=dict(self.tree,ino=59)),dict(terminal="term_X"),dict(incarnation="new")):
                path.write_text(json.dumps(dict(proof,**change)))
                with self.assertRaises(Refused):
                    verified()
            path.write_text(json.dumps(proof))
            for obj,change in ((self.wire,dict(state="ready")),(self.wire["mutation"],dict(replayed=True)),
                               (self.wire["launch"]["requested"],dict(model="other"))):
                with patch.dict(obj,change),self.assertRaises(Refused):
                    verified()

    def test_original_receipt_releases_placeholder_and_preserves_requested_scope(self):
        self.reserve()
        self.finish()
        self.assertNotIn("modelStarting",self.a)
        self.assertEqual(self.a["modelStarts"][REQ]["dispatch"],"dN")
        self.assertEqual(self.a["receipts"][REQ]["scope"],mail.context(self.a))

    def test_lost_first_run_recover_only_exact_historical_receipt(self):
        self.first()
        with self.assertRaises(Refused):
            self.finish(75,b"")
        self.assertNotIn("reader",self.a)
        self.assertEqual(self.a["mailPending"],mail.REVIEW)
        for key,wrong in (("state","pending"),("requestId","other"),("method","orchestration.send")):
            with patch.dict(self.observation,{key:wrong}), self.assertRaises(Refused):
                start.review(self.s,self.a,self.h,REQ)
            self.assertNotIn("reader",self.a)
        self.assertEqual(start.review(self.s,self.a,self.h)["dispatch"],"dN")
        self.assertEqual(self.a["reader"],self.reader)
        self.assertFalse(self.a.get("mailPending") or self.a.get("modelStarting"))
        self.assertEqual(self.a["receipts"][REQ]["scope"],mail.context(self.a))
        self.assertEqual(start.review(self.s,self.a,self.h,REQ)["dispatch"],"dN")
        self.assertFalse(any("worker-start" in c for c in self.h.calls))

    def test_pending_request_blocks_reissue_including_unselected_calls(self):
        self.reserve()
        self.finish(75,b"")
        with self.assertRaisesRegex(Refused,"start-check"):
            org_cli.gate(self.s,self.a,["orchestration","worker-start","--agent","claude","--spec","A"])
        self.a["epoch"]="changed"
        with self.assertRaises(Refused):
            start.review(self.s,self.a,self.h,REQ)
        self.assertEqual(self.a["modelStarting"],REQ)

    def test_retry_exact_once_and_late_approval_cannot_undo_it(self):
        self.reserve(self.opts)
        self.assertEqual(self.a["modelRetries"]["dW"],REQ)
        self.wire["taskId"]="tW"
        self.finish()
        with self.assertRaises(Refused):
            start.verify_retry(self.s,self.a,self.h,self.opts,None)
        with self.assertRaisesRegex(Refused,"重试"):
            org_cli.gate(self.s,self.a,["orchestration","worker-start","--agent","claude","--run","rL",
                                        "--task","tW","--retry-of","dW","--worktree","current"])

    def test_failed_released_not_stopped_handed_off_or_moved(self):
        self.assertEqual(start.verify_retry(self.s,self.a,self.h,self.opts,None),self.tree)
        for target,change in ((self.record["worker"],dict(state="stopped")),
                              (self.record["terminalResource"],dict(retainedReason="user_kept")),
                              (self.record["dispatch"],dict(status="completed")),
                              (self.record["dispatch"],dict(creatorDispatchId="replaced")),
                              (self.w,dict(managerEpoch="other")),(self.w,dict(inode=8)),
                              (self.w,dict(stopFence="request")),(self.w,dict(abandonFence="request")),
                              (self.w["recovery"],dict(handoff=True)),(self.w["recovery"],dict(resumedBy="X")),
                              (self.opts,{"--task":"other"}),(self.opts,{"--run":"other"}),
                              (self.opts,{"--worktree":"new-child"})):
            with self.subTest(change=change), patch.dict(target,change), self.assertRaises(Refused):
                start.verify_retry(self.s,self.a,self.h,self.opts,None)
        with patch.object(stop,"_gone",side_effect=Refused("cid")),self.assertRaises(Refused):
            self.reserve(self.opts)
        self.assertNotIn("modelStarting",self.a)

    def test_original_child_requires_original_checkout_and_no_other_claim(self):
        opts=dict(self.opts,**{"--worktree":"identity:wt2:local:guid"})
        tree=start.verify_retry(self.s,self.a,self.h,opts,self.tree)
        with self.assertRaises(Refused):
            dispatch.check_previous(self.h,dict(workers={}),self.tree,"rL",opts)
        dispatch.check_previous(self.h,dict(workers={}),self.tree,"rL",opts,verified=tree)
        with self.assertRaises(Refused):
            dispatch.check_previous(self.h,dict(workers={}),self.tree,"rL",opts,verified=dict(tree,ino=77))


if __name__ == "__main__":
    unittest.main()
