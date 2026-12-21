"""Abandon cancels one native assignment. It never releases a resource or starts other work."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_org_direct import Team
import org_cli
import org_mail
import org_models
import org_policy
import org_state as db
import org_stop as stop
from worktree_host import NoEffects,Refused


class Withdraw(Team, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(stop,"cid_for",lambda h,t:self.f.containers.get(t)))
        self.pin=self.stack.enter_context(patch.object(stop,"_live_container",return_value="image-and-volume"))
        self.opts=["--dispatch",self.did,"--request","one","--reason","different priorities","--keep-resources"]
        self.sent=[]
        self.result={}
        self.variant="ok"
        self.before=deepcopy(self.other)

    def call(self,*args):
        if args[:2]==("orchestration","worker-abandon"):
            self.assertEqual(args[2:5],("--dispatch",self.did,"--retry-request"))
            wire=args[5]
            self.assertEqual(args[6:],("--full",))
            self.assertTrue(any(wire in str(d) and d["sessions"]["W"].get("abandonFence") for d in self.saves))
            self.sent.append(wire)
            if self.variant=="no":
                raise NoEffects(wire,"orchestration.workerAbandon","denied",dict(effectsApplied=False))
            self.info["worker"]["state"]="abandoned"
            self.info["dispatch"].update(status="failed",lastFailure="abandoned",capabilityRevokedAt="now")
            self.result=dict(dispatchId=self.did,processAction="none",alreadySettled=False,stale=False,
                             state="abandoned",residualResources=self.info["worker"]["residualResources"],
                             mutation=dict(requestId=wire,replayed=False))
            if self.variant=="crash":
                raise KeyboardInterrupt
            if self.variant=="lost":
                raise OSError
            if self.variant=="late":
                self.result["alreadySettled"]=True
            return deepcopy(self.result)
        if args[:2]==("orchestration","request-show"):
            if self.variant=="lost":
                raise OSError
            return dict(method="orchestration.workerAbandon",requestId=self.sent[0],
                        state="completed",receipt=deepcopy(self.result))
        return super().call(*args)

    def request(self):
        return self.act("L","abandon",*self.opts)

    def check(self):
        return self.act("L","abandon-check","one")

    def plan(self):
        return stop.plan(self.s,self.a,self.f,stop.RELEASE,self.did,self.info,
                         ["orchestration","worker-release","--dispatch",self.did])

    def test_native_revocation_separate_from_release_and_shutdown(self):
        result=self.request()
        self.assertEqual(result["state"],"abandoned")
        self.assertTrue(result["receiptConfirmed"])
        self.assertEqual(result["processAction"],"none")
        self.assertEqual(self.check(),result)
        self.assertEqual(self.w["status"],"active")
        self.assertEqual(self.other,self.before)
        self.assertFalse(self.w.get("lastCloseout"))
        self.assertEqual(self.f.containers[self.tty],self.w["cid"])
        self.assertNotIn("different priorities",str(self.s))
        self.assertEqual(self.info["terminalResource"]["releaseState"],"retained")
        self.assertRaises(Refused,self.plan)
        self.assertRaises((Refused,ValueError),self.send)
        self.assertRaises((Refused,ValueError),self.request)
        with patch.dict(self.info["dispatch"],capabilityRevokedAt=None):
            self.assertRaises(Refused,self.plan)
        self.assertEqual(len(self.sent),1)
        self.assertFalse(self.calls)

    def test_fence_precedes_send_only_original_can_check_after_dropped_reply(self):
        self.variant="lost"
        self.assertEqual(self.request()["state"],"unknown")
        self.assertRaises(Refused,self.plan)
        self.assertRaises(Refused,db.eligible,self.s,self.w)
        self.assertRaises(Refused,org_models.active,self.s,"W")
        self.assertRaises(Refused,org_mail.begin,self.s,self.w,self.f,["orchestration","check"])
        self.assertRaises(ValueError,org_policy.change,self.s,None,"W","leader")
        self.assertRaises(ValueError,org_policy.change,self.s,None,"L","director")
        self.assertRaises(ValueError,org_policy._proof,self.s,"L","W")
        self.assertRaises(Refused,org_cli.gate,self.s,self.w,["orchestration","ask","--body","no"])
        for sub,flags in (("task-update",["--id","tW","--status","completed"]),
                          ("worker-start",["--worktree","current","--spec","no"]),
                          ("worker-start",["--task","tW","--retry-of","dW"]),
                          ("worker-keep-open",["--dispatch","dW"])):
            self.assertRaises(Refused,org_cli.gate,self.s,self.a,["orchestration",sub,*flags])
        self.assertEqual(self.other,self.before)
        self.assertEqual(self.check()["state"],"unknown")
        self.variant="ok"
        with patch.dict(self.a,epoch="replacement"):
            self.assertRaises(Refused,self.check)
        self.result["mutation"].update(replayed=True)
        self.assertEqual(self.check()["state"],"unknown")
        self.result["mutation"].update(replayed=False)
        self.assertEqual(self.check()["state"],"abandoned")
        self.assertRaises((ValueError,Refused),self.request)
        self.assertEqual(len(self.sent),1)

    def test_interruption_and_uncertain_receipt_never_replay(self):
        self.variant="crash"
        self.assertRaises(KeyboardInterrupt,self.request)
        for values in (dict(stale=True),dict(alreadySettled=True),dict(processAction="stopped"),
                       dict(dispatchId="dX"),dict(residualResources=[])):
            with patch.dict(self.result,values):
                self.assertEqual(self.check()["state"],"unknown")
                self.assertRaises((Refused,ValueError),self.request)
        with patch.dict(self.info["dispatch"],lastFailure="unknown"):
            self.assertEqual(self.check()["state"],"unknown")
        self.assertEqual(self.check()["state"],"abandoned")
        self.assertEqual(len(self.sent),1)

    def test_explicit_complete_authorization_and_current_physical_target_required(self):
        for actor,flags in (("X",self.opts),("W",self.opts),("L",self.opts[:-1]),
                            ("L",self.opts+["--force"]),("L",self.opts[:-2]+["","--keep-resources"]),
                            ("L",["--dispatch","dX",*self.opts[2:]])):
            self.assertRaises((Refused,ValueError),self.act,actor,"abandon",*flags)
        for d,values in ((self.w,dict(native=False)),(self.a,dict(epoch="new")),
                         (self.w,dict(instance="new")),(self.w,dict(busy=True)),
                         (self.info["terminalResource"],dict(retainedReason="user_kept")),
                         (self.info["worker"],dict(state="succeeded"))):
            with patch.dict(d,values):
                self.assertRaises((ValueError,Refused),self.request)
        self.pin.side_effect=["a","changed"]
        self.assertRaises(Refused,self.request)
        self.assertFalse(self.sent)

    def test_active_descendant_even_if_unregistered_is_not_abandoned(self):
        row=self.f.add("Y","worker","W")
        del self.s["sessions"]["Y"]
        self.w.pop("reader")
        self.assertRaises(Refused,self.request)
        self.assertFalse(self.sent)
        self.assertEqual(self.f.containers[row["term"]],row["cid"])

    @patch("org_resources._container",return_value=dict(state="absent"))
    @patch("org_resources._terminal",return_value=dict(state="exited"))
    def test_release_observed_only_after_original_exit(self,terminal,container):
        self.w["recovery"]=dict(engine="original")
        result=self.request()
        self.assertEqual(self.check(),result)
        org_policy.depart(self.s,"W","lost")
        self.assertRaises(Refused,self.check)
        self.f.exit("dW",state="abandoned")
        for place,values in ((self.w["departure"],dict(epoch="other")),
                             (self.w["recovery"],dict(engine="replacement")),
                             (self.w["custody"],dict(generation=2)),
                             (self.info["terminalResource"],dict(retainedReason="user_kept")),
                             (self.info["dispatch"],dict(lastFailure="changed"))):
            with patch.dict(place,values):
                self.assertRaises(Refused,self.check)
        terminal.return_value=dict(state="identity_changed")
        self.assertRaises(Refused,self.check)
        terminal.return_value=dict(state="exited")
        container.side_effect=[dict(state="absent"),dict(state="running")]
        self.assertRaises(Refused,self.check)
        self.assertTrue(self.w.get("abandonFence"))
        self.assertNotIn("lastCloseout",self.w)
        container.side_effect=None
        observed=self.check()
        self.assertEqual(observed["releasedBy"],"native-observed")
        self.assertFalse(self.w["lastCloseout"]["receiptConfirmed"])
        self.assertEqual(self.w["lastCloseout"]["abandonRequest"],result["wire"])
        self.assertNotIn("abandonFence",self.w)
        self.assertEqual(self.check(),observed)
        self.assertEqual(len(self.sent),1)
        self.assertEqual(self.other,self.before)

    def test_native_refusal_is_not_abandonment(self):
        self.variant="no"
        self.assertEqual(self.request()["state"],"refused")
        self.assertNotIn("abandonFence",self.w)
        self.assertEqual(self.check()["state"],"refused")
        self.assertRaises(Refused,self.request)
        self.assertEqual(len(self.sent),1)


if __name__=="__main__":
    unittest.main()
