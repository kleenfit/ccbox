"""The only follow-up allowed to take over a pin is an explicit, confirmed same-worker request."""
from contextlib import ExitStack
from contextlib import nullcontext, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"orca/lib"))
import org_continue as cont
import org_cli
import org_guide
from worktree_host import Host, NoEffects, Refused


class Continue(unittest.TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        self.tmp = new_fixture()
        self.a=dict(id="M",role="leader",native=False,reader=dict(id="R",generation=1),status="active",
                    runtime="rt",epoch="E",common="/main/.git",instance="p:M",priv=str(self.tmp),tree="T",
                    project="/main",term="term_M",cid="A")
        self.w=dict(id="W",role="worker",agent="codex",native=True,manager="M",creator="M",status="active",
                    epoch="F",managerEpoch="E",cid="B",term="term_W",tree="P",project="/P",runtime="rt",
                    common="/main/.git",instance="p:W",priv="test",
                    custody=dict(dispatch="d1",task="t1",run="R",owner="d1",endpoint="p:W",
                                 coordinator="term_M",generation=1))
        self.s=dict(sessions=dict(M=self.a,W=self.w),version=1)
        self.args=["--request","two","--dispatch","d1","--spec","secret prompt"]
        self.orig=dict(dispatch="d1",task="t1",run="R",tree=dict(id="P"),cid="B",terminal="term_W",
                       agent="codex",requested=dict(agent="codex",model=None,effort=None),
                       released=False,incarnation="p:W")
        self.data=dict(workers=dict(d1=self.orig),pending={})
        self.effects=[dict(kind="worktree",action="reused",id="P"),dict(kind="setup",action="not_applicable"),
                      dict(kind="terminal",role="agent",action="reused",id="term_W"),
                      dict(kind="dispatch_input",id="term_W",state="accepted")]
        self.rc=dict(stage="input_accepted",state="ready",runId="R",dispatchId="d2",taskId="t2",effects=self.effects)
        self.start=dict(terminal="term_W",launch=dict(effective=dict(agent="codex")),setup="not_applicable")
        self.info=dict(dispatch=dict(status="dispatched",creatorDispatchId=None),
                       worker=dict(startOptions=self.start),terminalResource=dict(originDispatchId="d1"))
        self.calls=[]
        self.lost=False
        self.host=Mock(priv=self.tmp,common=Path("/main/.git"))
        self.host.call.side_effect=self.call
        self.host.native.return_value=dict(self.w["custody"],dispatch="d2",owner="d2",task="t2")
        def stub(module, name, result=None):
            return stack.enter_context(patch.object(module,name,return_value=result))
        stub(cont,"Host",self.host)
        stub(cont,"verify",self.host)
        self.before=stub(cont,"before","delivery")
        self.approval=stub(cont,"validate_delivery","delivery")
        self.inventory=stub(cont,"inventory","unchanged")
        self.live=stub(cont,"live",dict(proof="p"))
        self.commit=stub(cont,"commit")
        stub(cont.org_mail,"authorize")
        stub(cont.org_mail,"clear_inbox")
        stub(cont.dispatches,"registry",self.data)
        self.persist=stub(cont.dispatches,"persist")
        self.observe=stub(cont.dispatches,"observe")
        self.observe.side_effect=lambda host,did,row,info:(row,"ready")

    def call(self,family,sub,*args):
        self.calls.append(sub)
        if sub=="worker-start":
            self.assertEqual(args[1],"term_W")
            self.assertEqual(self.w["continuing"],self.a["continuing"])
            self.assertEqual(self.s["continuations"]["M/two"]["request"],args[args.index("--retry-request")+1])
            raise Refused("lost start response")
        if sub=="request-show":
            if self.lost:
                raise Refused("response not available")
            return dict(requestId=args[1],method="orchestration.workerStart",state="completed",receipt=self.rc)
        self.assertEqual(sub,"worker-show")
        return self.info

    def run_order(self):
        return cont.handle(self.s,self.a,self.args)

    def recover(self):
        return cont.handle(self.s,self.a,["two"],check=True)

    def test_lost_start_queries_one_request_and_moves_both_records(self):
        result=self.run_order()
        self.assertEqual(result,self.recover())
        self.assertEqual(result["dispatchId"],"d2")
        self.assertEqual(self.w["custody"]["task"],"t2")
        self.assertEqual(self.data["workers"]["d2"]["lineage"],["d1"])
        self.assertEqual(self.data["workers"]["d1"]["successor"],"d2")
        self.assertNotIn("secret prompt",json.dumps(self.s))
        with self.assertRaises(Refused):
            self.run_order()
        self.assertEqual(self.calls.count("worker-start"),1)

    def test_unconfirmed_blocks_old_and_new_then_only_observes(self):
        self.lost=True
        with self.assertRaisesRegex(Refused,"continue-check"):
            self.run_order()
        self.assertEqual(self.w["custody"]["dispatch"],"d1")
        self.assertNotIn("worker_done",org_guide.guide(self.w,["worker"])["guide"])
        for r in (self.w,self.a):
            with self.assertRaisesRegex(Refused,"continue-check"):
                org_cli.gate(self.s,r,["orchestration","check"])
        with self.assertRaises(Refused):
            self.run_order()
        self.lost=False
        out=io.StringIO()
        with patch.object(org_cli,"locked",return_value=nullcontext(self.s)), \
             patch.object(org_cli,"current",return_value=self.a),patch.object(org_cli,"stale"), \
             patch.object(org_cli,"verify",return_value=self.host),redirect_stdout(out):
            org_cli.main("team",self.a["priv"],"continue-check","two")
        self.assertEqual(json.loads(out.getvalue())["dispatchId"],"d2")
        self.assertEqual(org_cli.public(self.w)["dispatch"],"d2")
        page = org_guide.guide(self.w, [])
        self.assertEqual(page["task"],"native")
        for cue in ("orca team me","新编号","worker_done"):
            self.assertIn(cue,page["guide"])
        self.assertEqual(self.calls.count("worker-start"),1)
        self.assertNotIn("continuing",self.w)

    def test_mismatched_effects_and_replaced_terminal_never_authorize(self):
        self.effects[2]["action"]="created"
        with self.assertRaises(Refused):
            self.run_order()
        self.effects[2]["action"]="reused"
        self.start["terminal"]="term_other"
        with self.assertRaises(Refused):
            self.recover()
        self.persist.assert_not_called()
        self.assertEqual(self.calls.count("worker-start"),1)

    def test_crash_between_registry_writes_is_recoverable(self):
        self.persist.side_effect=OSError("fsync")
        with self.assertRaises(Refused):
            self.run_order()
        self.persist.side_effect=None
        self.recover()
        self.assertEqual(self.calls.count("worker-start"),1)
        self.assertEqual(self.w["custody"]["owner"],"d2")

    def test_verified_claude_retains_identity_and_receipt(self):
        self.w["agent"]=self.orig["agent"]=self.orig["requested"]["agent"]="claude"
        self.start["launch"]["effective"]["agent"]="claude"
        old=(self.w["id"],self.w["cid"],self.w["instance"],self.w["term"],self.w["tree"])
        result=self.run_order()
        self.assertEqual(result["state"],"confirmed")
        self.assertEqual(old,tuple(self.w[k] for k in ("id","cid","instance","term","tree")))
        self.assertEqual(self.calls.count("worker-start"),1)
        self.assertEqual(result,self.recover())

    def test_verified_fixed_leader_under_original_director(self):
        self.a.update(native=True,fixed=dict(dispatch="ctx_M"),custody=dict(dispatch="ctx_M"))
        self.info["dispatch"]["creatorDispatchId"]="ctx_M"
        with patch("org_state.fixed_chain") as chain:
            self.assertEqual(self.run_order()["state"],"confirmed")
            self.assertTrue(chain.called)
            self.assertEqual(self.calls.count("worker-start"),1)

    def test_changed_delivery_before_send_does_not_freeze_the_original(self):
        self.before.side_effect=["decision", "reopened"]
        self.assertRaises(Refused,self.run_order)
        self.assertNotIn("worker-start",self.calls)
        self.assertEqual(self.recover()["state"],"not-issued")
        for row in self.w,self.a:
            self.assertNotIn("continuing",row)

    def test_after_issue_only_recover_matching_delivery(self):
        self.approval.return_value="changed"
        self.assertRaises(Refused,self.run_order)
        self.assertRaises(Refused,self.recover)
        self.assertEqual(self.w["continuing"],"M/two")
        self.approval.return_value="delivery"
        self.assertEqual(self.recover()["state"],"confirmed")
        self.assertEqual(self.calls.count("worker-start"),1)

    def test_no_renewal_via_conversation_name_or_legacy_authority(self):
        for agent in ("cursor","antigravity"):
            with patch.dict(self.w,agent=agent),patch.dict(self.orig,agent=agent):
                self.assertRaises(Refused,self.run_order)
        self.a.update(native=True,fixed=dict(dispatch="ctx_M"),custody=dict(dispatch="ctx_M"))
        self.info["dispatch"]["creatorDispatchId"]="ctx_M"
        with patch("org_state.fixed_chain",side_effect=Refused("former manager")):
            self.assertRaises(Refused,self.run_order)
        self.assertNotIn("worker-start",self.calls)

    def test_claude_live_requires_untouched_dialog_policy_and_original_identity(self):
        self.orig["agent"]=self.w["agent"]="claude"
        proof=dict(sessionId="known",version="2.1.346",writer=[7,9,11,13,15],isolated=None,
                   turn="turn",idle=True,process=dict(bypass=False,start=9),
                   observed=dict(model="claude-sonnet-example",effort="high",answered=True))
        self.w["recovery"]=rec=dict(verified=True,model="sonnet",effort="high",volume="v",delegated=[],
            initialTurn=proof["turn"],initialObserved=dict(proof["observed"]),
            **{k:proof[k] for k in ("process","writer","version","sessionId","isolated")})
        def load(priv):
            row=self.w if priv=="test" else self.a
            return dict(common=row["common"],terminal=row["term"],project=row["project"],
                        mode="run",agent="claude",recovery=rec)
        def call(accepting=True):
            return REAL_LIVE(self.host,self.a,self.w,self.orig,[],accepting=accepting)
        with patch.object(cont,"launch_data",side_effect=load),patch.object(cont.grant_dispatch,"inspect",return_value={}), \
             patch.object(cont.recovery,"match_runtime"),patch.object(cont.recovery,"container",return_value={}), \
             patch.object(cont.recovery,"probe",return_value=proof):
            initial=call()
            for key,value in (("idle",False),("turn","drift"),("process",dict(bypass=True,start=9)),
                              ("writer",[7,1]),("observed",dict(proof["observed"],answered=False)),
                              ("observed",dict(proof["observed"],effort="low"))):
                with self.subTest(key=key),patch.dict(proof,{key:value}):
                    self.assertRaises(Refused,call)
            with patch.dict(proof,idle=False,observed=dict(proof["observed"],answered=False,id="next")):
                self.assertEqual(call(False),initial)

    def test_wrong_request_appointment_or_generation(self):
        for field,value in (("managerEpoch","old"),("pending","frozen"),("creator","old"),
                            ("busy",True),("manager","X"),("role","leader"),("agent","claude")):
            with self.subTest(field=field),patch.dict(self.w,{field:value}),self.assertRaises(Refused):
                self.run_order()
        self.w["custody"]["generation"]=2
        with self.assertRaises(Refused):
            self.run_order()
        self.assertEqual(self.calls,[])

    def test_no_terminal_model_approval_or_spec_injection(self):
        for arg in ("--terminal","--agent","--request","--model","--yolo","--config","--effort"):
            with self.assertRaises(Refused):
                cont.parse([*self.args,arg,"yes"])
        with self.assertRaises(Refused):
            cont.parse([*self.args[:-1],"--terminal"])
        self.assertEqual(cont.parse([*self.args,"-w","/工程 1/runs","-r","/素材"])[-1],
                         [["ro","/素材"],["rw","/工程 1/runs"]])

    def test_review_or_replaced_process_blocks_adoption(self):
        self.s["reviews"]=[dict(runtime="rt",taskId="t1")]
        with self.assertRaises(Refused):
            self.run_order()
        self.s["reviews"].clear()
        self.live.side_effect=[dict(writer=[1,2]),dict(writer=[1,9])]
        with self.assertRaises(Refused):
            self.run_order()
        self.persist.assert_not_called()

    def test_smaller_grant_cannot_reuse_writable_container(self):
        self.w["recovery"]=dict(verified=True,sessionId="X",delegated=[["rw","/main/runs"]],volume="v")
        self.orig["grant"]="original"
        def load(priv):
            row=self.w if priv=="test" else self.a
            return dict(common=row["common"],terminal=row["term"],project=row["project"],
                        mode="run",agent="codex",recovery=self.w["recovery"])
        with patch.object(cont,"launch_data",side_effect=load),patch.object(cont,"live",REAL_LIVE):
            with self.assertRaisesRegex(Refused,"缩权"):
                self.run_order()
        self.assertNotIn("worker-start",self.calls)

    def test_request_recovery_checks_original_epoch(self):
        self.lost=True
        with self.assertRaises(Refused):
            self.run_order()
        self.a["epoch"]="reappointed"
        self.lost=False
        with self.assertRaises(Refused):
            self.recover()
        self.assertEqual(self.calls.count("request-show"),1)

    def test_prepared_crash_is_not_issued_and_other_employee_is_manageable(self):
        self.host.native.return_value=self.w["custody"]
        self.lost=True
        with patch.object(Path,"touch",side_effect=OSError("interrupted")),self.assertRaises(OSError):
            self.run_order()
        self.inventory.return_value="other-employee-completed"
        result=self.recover()
        self.assertEqual(result["state"],"not-issued")
        self.assertEqual(self.recover(),result)
        with self.assertRaises(Refused):
            self.run_order()
        self.assertNotIn("worker-start",self.calls)
        self.assertEqual(self.w["custody"]["task"],"t1")
        self.assertNotIn("continuing",self.w)
        other=dict(self.w,id="other",custody=dict(self.w["custody"],dispatch="other",owner="other"))
        self.s["sessions"]["other"]=other
        org_cli.org_stop.require_free(self.a)
        self.assertIs(cont.employee(self.s,self.a,"other"),other)

    def test_inventory_ignores_other_reports_but_not_new_dispatches(self):
        rows={"t1":dict(status="completed"), "t2":dict(status="dispatched")}
        items={"d1":("R","t1"),"d2":("R","t2")}
        with patch.object(cont.org_review,"tasks",return_value=rows), \
             patch.object(cont.org_stop,"_inventory",return_value=items):
            initial=REAL_INVENTORY(self.host,self.a,"R")
            rows["t2"].update(status="completed",result="report")
            self.assertEqual(REAL_INVENTORY(self.host,self.a,"R"),initial)
            items["d3"]=("R","t2")
            self.assertNotEqual(REAL_INVENTORY(self.host,self.a,"R"),initial)

    def test_failed_after_accepted_input_switches_only_to_verified_new_dispatch(self):
        self.info["dispatch"].update(status="failed")
        self.info["worker"].update(state="failed")
        self.info["observation"]=dict(status="live")
        self.observe.side_effect=lambda host,did,row,**kw:(row,"failed")
        result=self.run_order()
        self.assertEqual(result["state"],"settled")
        self.assertEqual(self.w["custody"]["task"],"t2")
        self.assertEqual(self.recover(),result)
        self.assertEqual(self.calls.count("worker-start"),1)
        self.assertNotIn("continuing",self.a)

    def test_partial_input_and_missing_request_never_mean_rejected(self):
        self.lost=True
        with self.assertRaises(Refused):
            self.run_order()
        self.lost=False
        self.effects.pop()
        with self.assertRaises(Refused):
            self.recover()
        for r in self.w,self.a:
            with self.assertRaises(Refused):
                org_cli.org_stop.require_free(r)
        self.assertEqual(self.calls.count("worker-start"),1)

    def refusal(self, family, sub, *args):
        if sub=="worker-start":
            self.calls.append(sub)
            import worktree_host
            raise worktree_host.NoEffects(args[args.index("--retry-request")+1],"rpc","terminal_busy",
                    dict(dispatchId="d1",taskId="t1",effectsApplied=False))
        if sub=="request-show" and not self.lost:
            self.calls.append(sub)
            return dict(requestId=args[1],state="absent")
        return self.call(family,sub,*args)

    def test_refusal_requires_native_evidence_same_old_worker_and_no_new_task(self):
        self.host.native.return_value=self.w["custody"]
        self.host.call.side_effect=self.refusal
        self.lost=True
        with self.assertRaises(Refused):
            self.run_order()
        self.lost=False
        self.assertEqual(self.recover()["state"],"rejected")
        self.assertEqual(self.recover()["dispatchId"],"d1")
        self.assertNotIn("continuing",self.w)
        self.assertEqual(self.calls.count("worker-start"),1)

    def test_rejection_with_changed_tasks_or_foreign_worker_stays_fenced(self):
        self.host.call.side_effect=self.refusal
        self.host.native.return_value=self.w["custody"]
        self.inventory.side_effect=["unchanged","new-task","unchanged"]
        with self.assertRaises(Refused):
            self.run_order()
        self.host.native.return_value=dict(self.w["custody"],generation=2)
        with self.assertRaises(Refused):
            self.recover()
        self.assertEqual(self.calls.count("worker-start"),1)
        self.assertEqual(self.a["continuing"],"M/two")

    def test_lost_start_absent_is_not_a_negative_receipt(self):
        def call(family,sub,*args):
            if sub=="request-show":
                return dict(requestId=args[1],state="absent")
            return self.call(family,sub,*args)
        self.host.call.side_effect=call
        with self.assertRaises(Refused):
            self.run_order()
        with self.assertRaises(Refused):
            self.recover()
        self.assertEqual(self.a["continuing"],self.w["continuing"])
        self.assertEqual(self.calls.count("worker-start"),1)

    def test_only_exact_structured_orca_refusal_is_evidence(self):
        self.host.runtime="rt"
        self.host.deadline=10**12
        args=["orchestration","worker-start","--retry-request","ticket"]
        reply=dict(id="rpc",ok=False,error=dict(code="terminal_busy",data=dict(effectsApplied=False)),
                   _meta=dict(runtimeId="rt"))
        with patch("worktree_host.subprocess.run") as run:
            run.return_value.returncode=1
            run.return_value.stdout=json.dumps(reply).encode()
            with self.assertRaises(NoEffects) as denial:
                Host.call(self.host,*args)
            self.assertEqual(denial.exception.request,"ticket")
            for change in (dict(_meta=dict(runtimeId="other")), dict(result={}),
                           dict(error=dict(code="terminal_busy",data={})),
                           dict(error=dict(code="terminal_busy",data=dict(effectsApplied=0))),
                           dict(error=dict(code="terminal_busy",data=dict(effectsApplied=False,requestId="old")))):
                run.return_value.stdout=json.dumps(dict(reply,**change)).encode()
                with self.assertRaises(Refused) as failure:
                    Host.call(self.host,*args)
                self.assertNotIsInstance(failure.exception,NoEffects)

    def test_broken_pin_without_grant_sends_zero_inputs(self):
        self.w["recovery"]=dict(verified=True,sessionId="X",delegated=[],volume="v")
        self.host.common=self.tmp
        self.host.handle=self.a["term"]
        config=self.tmp/"config"
        config.touch()
        def load(priv):
            row=self.w if priv=="test" else self.a
            return dict(common=str(self.tmp),terminal=row["term"],project=row["project"],
                        recovery=self.w["recovery"],agent="codex",mode="run",shims={},
                        gitConfigIdentity=[1,1],mounts=[f"type=bind,source=/pin,target={config},readonly"])
        def docker(host,*args):
            if args[0]=="container":
                cid=args[-1]
                row=self.w if cid=="B" else self.a
                return "|".join([cid,"true","true","true","1",row["term"],"run",row["project"],"codex"])+"\n"+json.dumps(
                    [dict(Type="bind",Destination=str(config),Source="/pin",RW=False,Propagation="rprivate")])
            # A lost mount only passes the old Leader exception.
            if args[-1]==str(config):
                self.assertEqual(args[3],"A")
                return "{}"
            raise Refused("config mount missing")
        with patch.object(cont,"launch_data",side_effect=load),patch.object(cont,"live",REAL_LIVE), \
             patch.object(cont.grant_dispatch,"docker",side_effect=docker), \
             patch.dict(os.environ,CCBOX_ORCA_LEAD_AGENTS="codex"):
            with self.assertRaisesRegex(Refused,"员工"):
                self.run_order()
        self.assertNotIn("worker-start",self.calls)
        self.assertFalse(self.s["continuations"])
        self.persist.assert_not_called()

    def test_prepared_before_worker_exit_does_not_restore_worker(self):
        with patch.object(Path,"touch",side_effect=OSError("interrupted")),self.assertRaises(OSError):
            self.run_order()
        self.w.update(status="lost",manager=None,epoch="gone",
                      recovery=dict(previousManager="M",previousRole="worker",previousEpoch="F"))
        self.info["dispatch"].update(status="completed")
        self.info["terminalResource"]["priorOwnerDispatchIds"]=[]
        self.observe.side_effect=lambda host,did,row,**kw:(dict(row,released=True),"succeeded")
        with patch.object(cont,"Local",return_value=self.host), \
             patch.object(cont.recovery,"evidence",return_value="exited"):
            self.assertTrue(self.recover()["originalExited"])
        self.assertNotIn("worker-start",self.calls)
        self.assertNotIn("continuing",self.a)
        self.assertEqual(self.w["status"],"lost")

    def test_ended_before_recheck_requires_exit_and_never_reactivates(self):
        self.lost=True
        with self.assertRaises(Refused):
            self.run_order()
        self.w.update(status="lost",manager=None,epoch="gone",
                      recovery=dict(previousManager="M",previousRole="worker",previousEpoch="F"))
        with patch.object(cont,"Local",return_value=self.host):
            self.check_exited()

    def check_exited(self):
        self.info["dispatch"].update(status="failed")
        self.info["worker"].update(state="stopped")
        self.info["observation"]=dict(status="exited")
        self.observe.side_effect=lambda host,did,row,**kw:(dict(row,released=True),"stopped")
        self.lost=False
        with patch.object(cont.recovery,"evidence",return_value="detached") as check:
            with self.assertRaises(Refused):
                self.recover()
            check.return_value="exited"
            self.assertEqual(self.recover()["state"],"exited")
        self.assertEqual(self.w["status"],"lost")
        self.assertNotIn("continuing",self.a)
        self.assertEqual(self.calls.count("worker-start"),1)


REAL_LIVE=cont.live
REAL_INVENTORY=cont.inventory

if __name__=="__main__":
    unittest.main()
