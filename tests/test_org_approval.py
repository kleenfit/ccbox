"""Only a current native approval can be denied, once, by the bound manager."""
from copy import deepcopy
import datetime
import hashlib
import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_org_direct import Team
import org_cli
import org_stop
from worktree_host import Refused


def message_id(did, key, suffix=""):
    data=json.dumps([did,"approval:"+key+suffix],separators=(",",":"))
    return "msg_stop_"+hashlib.sha256(data.encode()).hexdigest()[:24]


class Decisions(Team,unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(org_stop,"cid_for",lambda h,t:self.f.containers.get(t)))
        self.pin=self.stack.enter_context(patch.object(org_stop,"_live_container",return_value="image-and-volume"))
        self.key="apr_1234567890abcdef"
        self.reason="Use only the prepared report"
        self.open=dict(v=1,approvalId=self.key,state="open",allowedActions=["deny"],
            summary=dict(title="Run this command?",detail="private text",reason=None),
            worker=dict(handle=self.tty,dispatchId=self.did,taskId="tW"))
        self.m=dict(id=message_id(self.did,self.key),run_id="rL",delivery_contract="current_delivery",
            from_handle=self.tty,to_handle="run:rL",type="escalation",thread_id=None,
            created_at="2026-10-01T02:00:00Z",body="private screen")
        self.issued=[]
        self.settled=False
        self.variant="success"
        self.options=["--dispatch",self.did,"--prompt",self.key,"--reason",self.reason]

    def call(self,*args):
        if args[:2]==("orchestration","check"):
            payload=dict(self.open["worker"],stopReason="needs-input",approval=self.open)
            msgs=[dict(self.m,payload=json.dumps(payload))]
            if self.settled:
                reason="drift" if self.variant=="changed" else self.reason
                close=dict(self.open,state="answered",allowedActions=[],
                    outcome=dict(by="coordinator",decision="deny",reason=reason,reasonDelivered=False))
                msgs.append(dict(self.m,id=message_id(self.did,self.key,":closed"),type="status",
                                payload=json.dumps(dict(self.open["worker"],approval=close))))
            return dict(runId="rL",messages=msgs,count=len(msgs),hasMore=self.variant=="paged")
        if args[:2]==("orchestration","deny"):
            wire=args[args.index("--retry-request")+1]
            self.assertTrue(any(wire in str(d) and "issuing" in str(d) for d in self.saves))
            self.issued.append(wire)
            self.assertEqual(args[2:8],("--dispatch",self.did,"--prompt",self.key,"--reason",self.reason))
            self.settled=True
            if self.variant=="killed":
                raise KeyboardInterrupt
            raise Refused("short output lacks runtime metadata")
        if args[:2]==("orchestration","request-show"):
            if self.variant=="lost":
                raise OSError("late")
            return dict(requestId=self.issued[0],state="completed",method="orchestration.approvalAnswer",
                        receipt=dict(dispatchId=self.did,approvalId=self.key,decision="deny",
                                     option="No, cancel",reasonMessageId="msg_reason",
                                     mutation=dict(requestId=self.issued[0],replayed=False)))
        return super().call(*args)

    def deny(self):
        return self.act("L","deny",*self.options)

    def check(self):
        return self.act("L","deny-check",self.key)

    def test_only_one_native_denial_with_original_reason_mail(self):
        result=self.deny()
        self.assertEqual(result["state"],"denied")
        self.assertEqual(result["reasonMessageId"],"msg_reason")
        self.assertTrue(result["receiptConfirmed"])
        self.assertEqual(self.check(),result)
        self.assertRaises(Refused,self.deny)
        self.assertEqual(len(self.issued),1)
        self.assertFalse(self.calls)
        for private in ("private screen","private text",self.reason):
            self.assertNotIn(private,str(self.s))

    def test_only_exact_native_open_event_for_current_appointment(self):
        for place,attr,invalid in ((self.open,"allowedActions",["allow"]),(self.open,"state","answered"),
                (self.open,"expiresAt","2020-09-01T00:00:00Z"),(self.open,"fromHelper",True),
                (self.m,"id","msg_other"),(self.m,"type","status"),(self.m,"to_handle","run:rX"),
                (self.m,"run_id","rY"),(self.m,"from_handle","term_M"),(self.m,"created_at","yesterday"),
                (self.a,"appointmentChangedAt",time.time()),(self.w,"appointmentChangedAt",time.time()),
                (self.w,"managerEpoch","former"),(self.w,"instance","other"),
                (self.open["worker"],"dispatchId","another"),(self.open["worker"],"taskId","tX")):
            with self.subTest(attr=attr),patch.dict(place,{attr:invalid}):
                self.assertRaises((ValueError,Refused),self.deny)
        self.settled=True
        self.assertRaises(Refused,self.deny)
        self.settled=False
        self.variant="paged"
        self.assertRaises(Refused,self.deny)
        self.assertFalse(self.issued)

    def test_container_change_during_verification_prevents_issue(self):
        self.pin.side_effect=["initial","different"]
        self.assertRaises(Refused,self.deny)
        self.assertFalse(self.issued)

    def test_cannot_approve_inject_loop_or_answer_across_teams(self):
        for cmd,args in (("approve",self.options),("deny",self.options[:-1]+[" "]),
                         ("deny",self.options+["--all"]),("deny",self.options+["--dispatch","dA"]),
                         ("deny",self.options+["--allow","1"]),("deny",self.options[:-1]+["--other"])):
            self.assertRaises((ValueError,Refused),self.act,"L",cmd,*args)
        self.assertRaises((ValueError,Refused),self.act,"W","deny",*self.options)
        self.assertRaises((ValueError,Refused),self.act,"X","deny",*self.options)
        self.assertFalse(self.issued)

    def test_no_replay_after_interruption_and_reappointment(self):
        self.variant="killed"
        self.assertRaises(KeyboardInterrupt,self.deny)
        self.assertRaises(Refused,self.deny)
        with patch.dict(self.a,epoch="other"):
            self.assertRaises(Refused,self.check)
        self.assertEqual(self.check()["state"],"denied")
        self.assertEqual(len(self.issued),1)

    def test_read_only_reconciliation_requires_both_evidence_sources(self):
        self.variant="lost"
        self.assertEqual(self.deny()["state"],"unknown")
        self.variant="changed"
        self.assertEqual(self.check()["state"],"unknown")
        self.variant="success"
        self.assertEqual(self.check()["state"],"denied")
        self.assertEqual(len(self.issued),1)


if __name__=="__main__":
    unittest.main()
