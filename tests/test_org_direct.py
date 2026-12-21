"""Synthetic counterexamples. The orcad fixture separately checks live wire semantics."""
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_org_stop import Fixture
import org_cli
import org_mail
import org_state as db
import org_stop
from worktree_host import Refused, NoEffects


class Team:
    def setUp(self):
        f=self.f=Fixture()
        self.s=f.team
        self.s.update(version=0,starts={})
        self.a=f.add("L","leader")
        self.w=f.add("W","worker","L")
        self.other=f.add("X","worker")
        self.did="dW"
        self.tty=self.w["term"]
        for row in self.s["sessions"].values():
            row.update(mode="run",agent="antigravity",root=str(db.ROOT))
        self.info=f.workers["dW"]
        self.info["dispatch"].update(status="dispatched",capabilityRevokedAt=None)
        self.info["worker"]["startOptions"]=dict(launch=dict(effective=dict(agent="antigravity")))
        self.saves=[]
        self.calls=[]
        self.messages=[]
        self.answers=[]
        self.inject=""
        self.raw=deepcopy(self.other)
        self.stack=stack=ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(db,"commit",lambda s:self.saves.append(deepcopy(s))))
        stack.enter_context(patch.object(db,"verify",lambda *a:f))
        stack.enter_context(patch.object(org_cli,"verify",lambda *a:f))
        stack.enter_context(patch.object(org_cli,"commit",lambda s:None))
        stack.enter_context(patch.object(org_stop,"verify",lambda *a:f))
        self.receipt=None
        f.env={}
        self.original=f.call
        f.call=self.call

    def call(self, *args):
        if args[:2]==("orchestration","run-current") and args[3]==self.tty:
            return dict(run=None)
        if args[:2]==("orchestration","inbox"):
            return dict(messages=self.messages,count=len(self.messages))
        if args[:2]==("orchestration","check"):
            msgs=self.messages if args[3]==self.tty else self.answers
            return dict(messages=msgs,count=len(msgs))
        if args[:2]==("orchestration","reply"):
            params=lambda k:args[args.index(k)+1]
            m=dict(from_handle=self.w["term"],to_handle="run:rL",run_id="rL",id="m2",type="status",
                   thread_id=params("--id"),body=params("--body"))
            self.answers.append(m)
            if self.inject=="lost-answer":
                raise OSError("lost")
            return dict(message=m,mutation=dict(requestId=params("--retry-request"),replayed=False))
        if args[:2]==("orchestration","request-show"):
            return dict(requestId=args[3],method="orchestration.send",state="completed",receipt=self.receipt)
        if args[:2]!=("orchestration","send"):
            return self.original(*args)
        self.calls.append(args)
        params=lambda k:args[args.index(k)+1]
        request=params("--retry-request")
        self.assertTrue(any(request in str(d) and "issuing" in str(d) for d in self.saves))
        self.assertEqual(params("--to"),"dispatch:dW")
        self.assertEqual(params("--type"),"question")
        self.assertNotIn("private policy",str(self.s))
        if self.inject=="busy":
            raise NoEffects(request,"wire","recipient_busy",dict(effectsApplied=False))
        out=dict(message=dict(id="m1",run_id="rL",to_handle="dispatch:dW",from_handle=self.a["term"],
                 type="question",subject=params("--subject"),body=params("--body"),delivery_contract="current_delivery"))
        if "--interrupt" in args:
            out["interrupt"]="stop requested" if self.inject=="armed" else "not available for this agent (delivered as normal mail)"
        if self.inject=="held":
            out["warnings"]=[dict(code="recipient_delivery_held",recipient="dispatch:dW")]
        self.messages.append(dict(out["message"], read=0))
        self.receipt=deepcopy(out)
        if self.inject=="kill": raise KeyboardInterrupt
        if self.inject=="lost": raise Refused("late")
        if self.inject=="steer":
            out["message"]["to_handle"]="dispatch:dN"
        return dict(out,mutation=dict(requestId=request,replayed=False))

    def act(self,who,*args):
        return org_cli.operate(self.s,who,list(args))

    def send(self,mode="interrupt",key="one",body="private policy"):
        return self.act("L","direct","dW","--mode",mode,"--request",key,"--body",body)

    def query(self):
        return self.act("L","direct-check","one")

    def ack(self,kind="partial"):
        return self.act("W","acknowledge","dW","one",kind,"existing v1, missing v2")


class Direct(Team, unittest.TestCase):
    def test_old_request_cannot_be_posted_again_or_mutated(self):
        import legacy_mail,org_policy
        sent=legacy_mail.send(self.s,"L","W","old",request="old-key")
        prior=deepcopy(self.s["mail"])
        self.assertEqual(org_policy.send(self.s,"L","W","old",request="old-key")["id"],sent["id"])
        self.assertRaises(ValueError,self.act,"L","send","W","changed","old-key")
        self.assertEqual(self.s["mail"],prior)
        self.assertFalse(self.calls)
        self.assertEqual(self.act("W","inbox")[0]["body"],"old")

    def test_programmatic_mail_is_not_a_second_store_or_another_send(self):
        import org_policy
        sent=org_policy.send(self.s,"L","W","private policy",request="one")
        self.assertEqual(sent.get("via"),"orca")
        self.assertNotIn("private policy",str(self.s))
        self.assertEqual(self.act("L","send","W","private policy","one")["id"],sent["id"])
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.act("W","inbox"),[])
        self.assertFalse(sent["acknowledged"])
        self.assertFalse(sent["collected"])

    def test_native_body_one_delivery_no_parallel_mailbox(self):
        self.send("notice")
        self.assertIn("private policy",self.calls[0])
        self.assertNotIn("private policy",str(self.s))
        self.assertEqual(sum(m["kind"]=="message" for m in self.s.get("mail",[])),0)
        self.assertRaises(ValueError,self.act,"W","instructions")
        self.assertFalse(self.query()["acknowledged"])

    def test_default_downward_remains_denied_but_exact_interrupt_is_single_and_queryable(self):
        self.assertRaises(Refused,org_mail.begin,self.s,self.a,self.f,
              ["orchestration","send","--to","dispatch:dW","--interrupt"])
        out=self.send()
        self.assertEqual(out["interrupt"],"normal-mail")
        self.assertTrue(out["receiptConfirmed"])
        self.assertNotIn("worker-stop",str(self.calls))
        self.assertIn("--interrupt",self.calls[0])
        self.assertFalse(out["acknowledged"])
        self.assertEqual(self.send()["message"],"m1")
        self.assertRaises(Refused,self.send,body="different")
        self.assertRaises(Refused,self.send,mode="notice")
        self.assertFalse(self.query()["collected"])
        self.assertRaises(Refused,self.ack)
        self.messages[0]["read"]=1
        self.assertTrue(self.query()["collected"])
        self.assertFalse(self.query()["acknowledged"])
        self.assertRaises(ValueError,self.act,"W","instructions")
        self.assertRaises(Refused,self.act,"X","acknowledge","dW","one","ready","forged")
        self.assertEqual(self.ack()["outcome"],"partial")
        self.assertEqual(self.ack()["outcome"],"partial")
        self.assertRaises(Refused,self.ack,"ready")
        out=self.query()
        self.assertTrue(out["acknowledged"])
        self.assertNotIn("existing v1, missing v2",str(self.s))
        self.assertEqual([m["body"] for m in self.answers],["partial existing v1, missing v2"])
        self.assertEqual(out["answer"],"m2")
        self.assertEqual(out["interrupted"],"unconfirmed")
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.other,self.raw)
        self.assertEqual(list(self.f.workers),["dW"])

    def test_delivery_modes_and_lost_receipt(self):
        self.inject="busy"
        self.assertEqual(self.send("immediate","zero")["state"],"refused")
        self.assertIn("immediate",self.calls[0])
        self.assertNotIn("--interrupt",self.calls[0])
        self.inject="held"
        self.assertEqual(self.send("notice","slow")["wake"],"held")
        self.inject="lost"
        self.assertEqual(self.send()["state"],"unknown")
        self.assertEqual(self.send()["state"],"unknown")
        self.assertEqual(self.query()["state"],"accepted")
        self.assertEqual(len(self.calls),3)
        self.assertFalse(self.query()["acknowledged"])

    def test_cooperation_no_interrupt_no_implied_success(self):
        self.assertEqual(self.send("handover")["state"],"accepted")
        self.messages[0]["read"]=1
        self.ack()
        self.assertTrue(self.query()["acknowledged"])
        self.assertEqual(len(self.calls),1)
        self.assertNotIn("--interrupt",self.calls[0])
        args=["orchestration","send","--dispatch-id","dW","--task-id","tW","--type","worker_done"]
        with patch.object(org_mail,"clear_inbox"):
            for flags in ([],["--outcome","succeeded"]):
                self.assertRaises(Refused,org_mail.begin,self.s,self.w,self.f,args+flags)
            org_mail.begin(self.s,self.w,self.f,args+["--outcome","failed"])

    def test_durable_boundary_and_redelivery_barrier(self):
        self.inject="kill"
        self.assertRaises(KeyboardInterrupt,self.send)
        self.assertIn(self.send()["state"],("unknown","issuing"))
        self.assertEqual(self.query()["message"],"m1")
        self.assertEqual(len(self.calls),1)
        self.messages[0]["read"]=1
        self.ack("ready")
        self.inject="armed"
        out=self.send("interrupt","two")
        self.assertEqual(out["interrupt"],"requested")
        self.assertEqual(out["interrupted"],"unconfirmed")

    def test_revocation_cannot_retract_an_accepted_letter_but_blocks_control(self):
        self.send()
        saved=deepcopy(self.s)
        for who, changes in (("L",dict(epoch="later")),("W",dict(cid="changed")),("W",dict(role="leader")),
                             ("W",dict(instance="other")),("W",dict(manager="X")),("L",dict(inheritedMail="rL"))):
            with self.subTest(changes=changes):
                self.s=deepcopy(saved)
                self.s["sessions"][who].update(**changes)
                self.assertRaises((Refused,ValueError),self.ack)
                self.assertEqual(self.messages[0]["body"],"private policy")
        self.assertEqual(len(self.calls),1)

    def test_client_interrupt_cannot_be_mistaken_for_a_reply_or_resent(self):
        import model_session, org_direct
        fake=dict.fromkeys(model_session.PINS,"same")
        fake.update(settings=dict(working=True,idle=False),observed=dict(id="turnA",answered=False,aborted=False))
        self.w["agent"]=self.info["worker"]["startOptions"]["launch"]["effective"]["agent"]="codex"
        self.stack.enter_context(patch.object(org_direct,"client_snapshot",return_value=(self.f,fake)))
        send=self.stack.enter_context(patch.object(model_session,"invoke",side_effect=Refused("lost")))
        self.assertEqual(self.send("codex-interrupt")["state"],"accepted")
        self.assertTrue(self.send("codex-interrupt")["receiptConfirmed"])
        self.assertEqual(len(self.calls),1)
        self.assertNotIn("--interrupt",self.calls[0])
        self.assertEqual(send.call_count,1)
        self.assertEqual(send.call_args.kwargs,dict(interrupt="turnA",expected=fake))
        fake["settings"].update(working=False,idle=True)
        fake["observed"].update(id="other",aborted=True)
        self.assertEqual(self.query()["interrupted"],"unconfirmed")
        fake["observed"].update(id="turnA")
        status=self.query()
        self.assertEqual(status["interrupted"],"turn_aborted")
        self.assertTrue(status["receiptConfirmed"])
        self.assertEqual(status["interrupt"],"unknown")
        self.assertFalse(status["acknowledged"])
        self.messages[0]["read"]=1
        self.ack()
        self.assertEqual(send.call_count,1)
        self.assertEqual(self.other,self.raw)

    def test_delivery_excludes_completion_and_reassignment_while_pending(self):
        with patch.dict(self.w,busy=True):
            self.assertRaises(Refused,self.send)
        self.inject="steer"
        self.assertEqual(self.send()["state"],"unknown")
        self.assertRaises(Refused,self.send,key="again")
        self.assertEqual(len(self.calls),1)
        self.w["custody"].update(dispatch="next",owner="next",task="redo")
        self.assertRaises(ValueError,self.act,"W","instructions")
        self.assertRaises(Refused,self.ack)

    def test_lost_native_answer_can_be_observed_without_a_second_call(self):
        self.send("handover")
        self.messages[0]["read"]=1
        self.inject="lost-answer"
        self.assertEqual(self.ack()["answerState"],"unknown")
        self.assertEqual(self.ack()["answerState"],"unknown")
        self.assertEqual(self.query()["outcome"],"partial")
        self.assertEqual(self.ack()["outcome"],"partial")
        self.assertEqual(len(self.answers),1)

    def test_ordinary_team_send_and_native_reply_share_one_route(self):
        out=self.act("L","send","W","private policy","one")
        self.assertEqual(out["id"],"m1")
        self.assertEqual(self.send("notice")["message"],"m1")
        self.assertEqual(self.act("W","inbox"),[])
        self.messages[0]["read"]=1
        self.assertEqual(self.act("W","reply","L","m1","yes","two")["id"],"m2")
        self.assertEqual(self.act("W","reply","L","m1","yes","two")["id"],"m2")
        self.assertEqual(len(self.answers),1)
        self.assertEqual(self.query()["answer"],"m2")
        self.assertNotIn("private policy",str(self.s))

    def test_forwarded_native_reply_rechecks_grant_and_exact_question_at_issue(self):
        self.send("notice")
        self.f.bin,self.f.project="/fixture/orca","/fixture"
        args=["orchestration","reply","--id","m1","--body","yes"]
        org_mail.begin(self.s,self.w,self.f,args)
        self.assertEqual(self.w["replyRecipient"],"L")
        self.w["busy"]=True
        with patch("org_mail.subprocess.run") as issue:
            for row,field,value in ((self.w,"manager",None),(self.a,"epoch","other"),
                                    (self.w,"instance","other"),(self.a,"reader",None)):
                with patch.dict(row,{field:value}):
                    self.assertRaises((ValueError,Refused),org_mail.pinned_reply,self.s,self.w,args)
                self.assertTrue(self.w["busy"])
            self.assertRaises(Refused,org_mail.pinned_reply,self.s,self.w,args[:3]+["m2"]+args[4:])
            issue.assert_not_called()
            issue.return_value.returncode=7
            self.assertEqual(org_mail.pinned_reply(self.s,self.w,args),7)
            self.assertEqual(issue.call_args.args[0],[self.f.bin,*args,"--environment","local"])
            self.assertTrue(self.w["busy"])

    def test_no_renewal_with_incomplete_unread_page(self):
        for extra in (dict(nextCursor="continue"),dict(count=2),dict(truncated=True),dict(hasMore=True)):
            with patch.object(org_mail,"mailbox",return_value=dict({"messages":[],"count":0},**extra)):
                self.assertRaises(Refused,org_mail.clear_inbox,self.f,self.w)

    def test_change_before_mutation_and_manual_worker(self):
        for field,value in (("busy",True),("continuing","Q"),("stopFence","X"),("pending","X"),
                            ("managerEpoch","old"),("creator","X"),("native",False)):
            with patch.dict(self.w,{field:value}):
                self.assertRaises((Refused,ValueError),self.send)
        with patch.dict(self.info["worker"],state="succeeded"):
            self.assertRaises(Refused,self.send)
        with patch.dict(self.info["terminalResource"],retainedReason="user_kept"):
            self.assertRaises(Refused,self.send)
        self.assertRaises(Refused,self.send,mode="immediate --interrupt")
        self.assertRaises(Refused,self.send,body="bad\x1b")
        self.assertRaises(Refused,self.act,"L","direct","dX","--mode","notice","--request","x","--body","X")
        self.assertEqual(self.calls,[])


if __name__=="__main__":
    unittest.main()
