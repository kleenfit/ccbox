"""Independent stop requests, including old single-plan registries and delayed exits."""
from copy import deepcopy
from pathlib import Path
import json
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
import test_org_stop as original
import org_state as db
import org_stop as stop
import org_policy
from worktree_host import Refused


class Scope(unittest.TestCase):
    begin=original.OrgStop.begin
    issue=original.OrgStop.issue
    receipt=original.OrgStop.receipt
    finish=original.OrgStop.finish

    def setUp(self):
        original.OrgStop.setUp(self)
        self.team.update(version=0, starts={})
        self.manual=self.host.add("M","worker")
        self.other=self.host.add("B","leader","D")
        self.saved=deepcopy(self.manual)
        self.terminals={}
        for row in self.team["sessions"].values():
            row.update(root=str(db.ROOT),recovery=dict(engine="engine"),priv=str(self.priv))
        self.saved=deepcopy(self.manual)
        self.other.update(tree="separate",worktree="separate-guid",project="/test-b")
        self.host.workers["dB"]["terminalResource"]["worktreeId"]="separate"
        self.host.workers["dB"]["worker"]["worktreeId"]="separate"
        self.host.paged=True
        original_call=self.host.call
        def scope(*args):
            result=original_call(*args)
            if args[:2]==("terminal","list"):
                chosen="separate" if "separate-guid" in args[3] else "tree"
                items=[t for t in result["terminals"] if t["worktreeId"]==chosen]
                return dict(result,terminals=items,totalCount=len(items))
            return result
        self.host.call=scope
        for mock in (patch("org_resources._container",return_value=dict(state="absent")),
                     patch("org_resources._terminal",side_effect=lambda h,w:dict(state=self.terminals.get(w["id"],"exited"))),
                     patch("worktree_dispatch.docker",return_value="engine")):
            self.addCleanup(mock.stop)
            mock.start()

    def start(self,worker,receipt=False):
        self.did="d"+worker["id"]
        self.info=self.host.workers[self.did]
        self.begin()
        self.issue()
        if receipt:
            self.receipt()
            self.finish("receipt")
        stop.end(self.team,self.d)
        self.d.pop("busy")
        return self.d["stopPlan"]["id"]

    def exit(self,row):
        self.host.exit("d"+row["id"])
        org_policy.depart(self.team,row["id"],"lost")

    def tearDown(self):
        self.assertEqual(self.manual,self.saved)
        self.assertFalse(any(c[1] in ("check","send","worker-stop","worker-release","worker-abandon")
                             for c in self.host.calls))

    def test_late_first_after_second_success_restart_and_concurrent_review(self):
        first=self.start(self.l,receipt=True)
        second=self.start(self.other)
        self.assertNotEqual(first,second)
        self.assertRaises(Refused,stop.reconcile,self.team,"D")
        self.team=json.loads(json.dumps(self.team))
        self.host.team=self.team
        self.d,self.l,self.other=(self.team["sessions"][k] for k in ("D","L","B"))
        self.exit(self.other)
        result=stop.reconcile(self.team,"D",second)
        self.assertFalse(result["receiptConfirmed"])
        self.assertEqual(self.d["stopPlan"]["id"],first)
        self.assertRaises(Refused,stop.reconcile,self.team,"D",second)
        self.assertEqual(self.l["stopFence"],first)
        self.exit(self.l)
        result=stop.reconcile(self.team,"D",first)
        self.assertTrue(result["receiptConfirmed"])
        self.assertNotIn("stopPlan",self.d)
        self.assertNotIn("stopBacklog",self.d)
        self.assertEqual(stop.status(self.team,self.d,[first])["dispatch"],"dL")
        self.assertEqual(stop.status(self.team,self.d,[second])["dispatch"],"dB")
        self.assertNotIn("stopFence",self.other)

    def test_two_pending_departure_orders_and_old_request(self):
        first=self.start(self.l)
        second=self.start(self.other)
        self.exit(self.other)
        org_policy.depart(self.team,"D","lost")
        self.exit(self.l)
        self.assertTrue(stop.reconcile(self.team,"D",first)["exited"])
        self.assertEqual(self.other["stopFence"],second)
        self.assertTrue(stop.reconcile(self.team,"D",second)["exited"])
        self.assertNotIn("stopPlan",self.d)
        self.assertNotIn("stopBacklog",self.d)
        self.assertIn("mailPending",self.d)

    def test_complete_inventory_delay_unknown_peer_and_eventual_exit(self):
        first=self.start(self.l)
        self.exit(self.l)
        self.terminals["L"]="disconnected"
        self.assertEqual(stop.status(self.team,self.d,[first])["state"],"pending")
        self.terminals["L"]="exited"
        self.host.extra.append(dict(handle="term_unknown",worktreeId="tree",worktreePath=self.l["project"],
            connected=True,executionHostId="local",orphaned=False,ptyId="other",incarnationId="1"))
        self.assertEqual(stop.status(self.team,self.d,[first])["state"],"pending")
        self.assertIn("stopPlan",self.d)
        self.host.extra.clear()
        self.assertTrue(stop.status(self.team,self.d,[first])["exited"])
        self.assertFalse(stop.status(self.team,self.d,[first])["receiptConfirmed"])
        self.assertEqual(self.d.get("stopPlan"),None)

    def test_scoped_lookups_do_not_consume_mail_or_authorize_conflicting_work(self):
        first=self.start(self.l)
        def gate(*args):
            stop.gate_scope(self.team,self.d,self.host,list(args))
        for op in ("worker-show","worker-read","worker-list","task-list","run-current","request-show"):
            gate("orchestration",op)
        gate("worktree","list")
        gate("orchestration","check","--peek")
        gate("orchestration","task-create","--deps",'["tB"]')
        for args in (("check",),("check","--all"),("check","--peek","--ack","batch"),
                     ("task-create","--deps",'["tL"]'),("worker-start","--worktree","current"),
                     ("worker-keep-open","--dispatch","dL"),("unknown",)):
            self.assertRaises(Refused,gate,"orchestration",*args)
        self.assertRaises(Refused,gate,"worktree","create")
        self.exit(self.l)
        self.assertTrue(stop.status(self.team,self.d,["dL"])["exited"])
        self.assertEqual(first,stop.status(self.team,self.d,["dL"])["request"])

    def test_supplement_issued_once_even_when_receipt_lost(self):
        self.begin()
        p=self.d["stopPlan"]
        b=p["binding"]
        self.l["recovery"].update(image="image",containerStart="time",mountIdentity="mount",volumeIdentity="volume")
        identity=stop.org_review._digest(stop._pins(self.l))
        self.host.handle=self.d["term"]
        self.host.common=self.d["common"]
        self.host.env={}
        with patch.object(stop,"_live_container",return_value=identity):
            key=stop.issue(self.team,self.d,p["sub"],self.did,b["term"],b["resource"],b["instance"],p["cid"],"1",wire=True)
        self.receipt(mutation=dict(requestId=key,replayed=False))
        self.finish("receipt")
        stop.end(self.team,self.d)
        self.d.pop("busy")
        self.host.exit("dL",released=False)
        org_policy.depart(self.team,"L","lost")
        count=[]
        def lost(*args):
            count.append(args)
            raise OSError()
        with patch("worktree_host.Host",return_value=self.host),patch("worktree_dispatch.bound") as checked, \
                patch("org_mail.bound") as native:
            native.return_value.call.side_effect=lost
            self.assertEqual(stop.supplement(self.team,self.d,p["id"])["release"],"unknown")
            self.assertRaises(Refused,stop.supplement,self.team,self.d,p["id"])
            self.assertEqual(count,[("orchestration","worker-release","--dispatch","dL",
                                     "--retry-request",p["releaseRequest"],"--full")])
            self.assertEqual(checked.call_count,1)
        self.host.exit("dL")
        result=stop.status(self.team,self.d,[p["id"]])
        self.assertEqual(result["release"],"unknown")
        self.assertTrue(result["receiptConfirmed"] and result["exited"])
        self.assertEqual(result["releaseState"],"released")

    def test_automatic_only_after_known_evidence_and_explicit_recheck(self):
        first=self.start(self.l)
        stop.automatic(self.team,self.d)
        self.assertEqual(self.l["stopFence"],first)
        self.exit(self.l)
        stop.automatic(self.team,self.d)
        self.assertNotIn("stopFence",self.l)
        self.assertEqual(self.l["lastCloseout"]["request"],first)
        self.assertNotIn("stopPlan",self.d)

    def test_conflicting_tree_resource_or_missing_binding_remains_fenced(self):
        first=self.start(self.l)
        for field,value in (("tree","tree"),("term",self.l["term"]),("cid",self.l["cid"]),
                            ("instance",self.l["instance"]),("project",self.l["project"])):
            with patch.dict(self.other,{field:value}):
                self.assertRaises(Refused,self.start,self.other)
        with patch.dict(self.d["stopPlan"],binding={}):
            self.assertRaises(Refused,self.start,self.other)
        self.assertEqual(self.d["stopPlan"]["id"],first)
        self.assertRaises(Refused,self.start,self.l)


if __name__=="__main__":
    unittest.main()
