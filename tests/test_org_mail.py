"""Minimal 1.4.313 regressions. The implicit reader survives loss of a rank."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"orca/lib"))
import org_mail as mail
import org_policy as policy
from worktree_host import Refused


class Mail(unittest.TestCase):
    def setUp(self):
        self.run=dict(id="run_1",legacy=0,coordinator_handle="term_L",consumer_generation=1)
        self.s={"sessions":{},"version":1}
        self.rows=self.s["sessions"]
        for name,role in [('D','director'),('L','leader'),('X','director')]:
            policy.register(self.s,dict(id=name,role=role,term="term_"+name,instance="pty:"+name,
                runtime="rt",root="/candidate",common="/test/.git",project="/test",native=False),
                'D' if name=='L' else None)
        self.r=self.rows['L']
        self.r['reader']=mail.proof(self.r,self.run)
        self.msg=dict(id="msg_1",run_id="run_1",type="question",to_handle="run:run_1",from_handle="term_test")
        self.calls=[]

    def native(self, term):
        return None

    def call(self, family, sub, *args):
        self.calls.append(sub)
        if sub=="check":
            return dict(messages=[self.msg])
        if sub=="run-current":
            return dict(run=self.run if args[1]==self.run["coordinator_handle"] else None)
        if sub=="run-use":
            self.run.update(coordinator_handle="term_X",consumer_generation=2)
        return dict(run=self.run)

    def gate(self, *args, sid="L"):
        mail.begin(self.s,self.rows[sid],self,["orchestration",*args])

    def denied(self):
        for args in (["check"],["check","--peek"],["check","--all"],["check","--ack","delivery"],
                     ["check","--run","run_1"],["reply","--id","msg_1"],["check","--retry-request","r"],
                     ["request-show","--request","r"],["worker-start","--spec","job"]):
            with self.subTest(args=args), self.assertRaises(Refused):
                self.gate(*args)

    def test_implicit_reader_after_demotion(self):
        self.gate("reply","--id","msg_1")
        policy.change(self.s,None,"L","worker","D")
        self.calls.clear()
        self.denied()
        self.assertFalse(self.calls)
        self.assertEqual(self.run["coordinator_handle"],"term_L")
        policy.change(self.s,None,"L","leader","D")
        self.denied()

    def test_reassignment_exit_and_generation(self):
        self.run['consumer_generation']=3
        self.denied()
        self.run['consumer_generation']=1
        policy.change(self.s,None,'L','leader','X')
        self.denied()
        policy.depart(self.s,"L","lost")
        self.assertTrue(self.r["mailPending"])

    def test_successor_receives_old_question_but_not_stop_authority(self):
        policy.change(self.s,None,"L","worker","D")
        with patch("org_state.commit"),patch("org_state.verify",return_value=self):
            mail.transfer(self.s,"L","X","run_1")
        self.gate("check",sid="X")
        self.gate("reply","--id","msg_1",sid="X")
        with self.assertRaises(Refused):
            self.gate("worker-stop","--dispatch","ctx",sid="X")
        with self.assertRaises(Refused):
            self.gate("reply","--id","msg_1")
        self.assertEqual(self.calls.count('run-use'),1)

    def test_lost_transfer_receipt_is_observed_only(self):
        policy.change(self.s,None,"L","worker","D")
        with patch("org_state.commit"),patch("org_state.verify",return_value=self):
            original=self.call
            def lost(f,sub,*args):
                v=original(f,sub,*args)
                if sub=="run-use":
                    raise Refused("no receipt")
                return v
            with patch.object(self,"call",lost),self.assertRaises(Refused):
                mail.transfer(self.s,"L","X","run_1")
            self.denied()
            mail.transfer(self.s,"L","X","run_1")
            self.assertEqual(self.calls.count("run-use"),1)

    def test_reader_stays_on_independent_promotion(self):
        policy.change(self.s,None,"L","director")
        self.gate("check","--run","run_1")
        self.assertEqual(self.r['epoch'],self.r['reader']['epoch'])

    def test_unappointed_reader_and_foreign_threads(self):
        self.r.pop('reader')
        self.denied()
        self.r["reader"]=mail.proof(self.r,self.run)
        self.msg["to_handle"]="run:another"
        with self.assertRaises(Refused):
            self.gate("reply","--id","msg_1")

    def test_unread_dispatch_status_never_auto_consumed(self):
        self.msg.update(type="status",to_handle="dispatch:ctx_2")
        with self.assertRaisesRegex(Refused,"未读"):
            mail.clear_inbox(self,self.r)
        self.assertEqual(self.calls,["check"])
        with self.assertRaisesRegex(Refused,"普通通信"):
            self.gate("send","--to","dispatch:ctx_1","--type","status")

    def test_in_flight_answer_cannot_race_delivery(self):
        self.msg.update(from_handle="dispatch:ctx_1")
        self.rows["W"]=dict(runtime="rt",custody=dict(dispatch="ctx_1"),busy=True)
        info=dict(dispatch=dict(id="ctx_1",runId="run_1",status="dispatched",capabilityRevokedAt=None),
                  terminalResource=dict(ownerDispatchId="ctx_1"),worker=dict(state="ready"))
        original=self.call
        def show(f,sub,*args):
            return info if sub=="worker-show" else original(f,sub,*args)
        with patch.object(self,"call",show):
            with self.assertRaises(Refused):
                self.gate("reply","--id","msg_1")
            self.rows["W"]["busy"]=False
            self.gate("reply","--id","msg_1")
            self.assertEqual(self.r["replyTarget"],"ctx_1")
            mail.finish(self.s,self.r,1)
            self.assertNotIn("replyTarget",self.r)
            info["dispatch"]["status"]="completed"
            with self.assertRaises(Refused):
                self.gate("reply","--id","msg_1")


if __name__=="__main__":
    unittest.main()
