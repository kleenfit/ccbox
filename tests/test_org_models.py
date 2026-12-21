"""Only synthetic sessions. The Docker suite exercises the real control transport separately."""
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"orca/lib"))
import model_choices as choices
import model_session as client
import org_cli
import org_mail
import org_models as api
import org_policy as policy
import org_recovery as recovery
import org_state as db
from worktree_host import Refused

FIRST = "00000000-0000-7000-8000-000000000001"
PROVIDER = "b"*64
POLICY = "a"*64
LOW = dict(model="alpha",effort="low")
HIGH = dict(model="beta",effort="high")
REQUEST = ["--model","beta","--effort","high"]
SELECT = dict(LOW,control="session")
FLAGS = ("process","writer","version","channel","initialTurn","initialObserved","model","effort","selection")
CATALOG = dict(agent="codex",version="codex-cli 1.2.3",inPlace=True,models=[
    dict(model=m,effort=["low","medium","high"],preservesFast=True,preservesPersistent=m=="alpha")
    for m in ("alpha","beta")])


class Team(unittest.TestCase):
    def setUp(self):
        self.host = self
        self.receipts = []
        self.s = db.initial()
        self.d = self.add("D","director")
        self.a = self.add("L","leader","D")
        self.w = self.add("W","worker","L")
        self.state = dict(model="alpha",effort="low",idle=True,provider=PROVIDER)
        self.seen = dict(**LOW,policy=POLICY,answered=True,id="1"*64)
        self.turn = "d"*64
        self.output = "accepted"
        self.sent = self.read = 0
        self.before = self.snapshot()
        self.catalog = deepcopy(CATALOG)
        self.patch(db,"commit",lambda s:self.receipts.append(deepcopy(s)))
        self.patch(db,"verify",lambda row,custody=True:self.host)
        self.patch(db,"locked",lambda:nullcontext(self.s))
        self.patch("org_resources","_bridge",lambda *args:None)
        self.patch(client,"pin",lambda *args:None)
        self.patch(client,"invoke",self.invoke)
        self.patch(choices,"catalog",lambda *args:self.catalog)

    def patch(self,obj,name,fn):
        p = patch(obj+"."+name,fn) if isinstance(obj,str) else patch.object(obj,name,fn)
        self.addCleanup(p.stop)
        return p.start()

    def add(self,sid,role,parent=None):
        rec = dict(sessionId=FIRST,verified=True,version="1.2.3",writer=[7,42],isolated=True,
                   process=dict(bypass=True,noDaemon=False,pid=3,start=1,digest="e"*64),
                   channel=[1,2,"f"*64],approvalOverride=True,initialTurn="d"*64,
                   initialObserved=dict(**LOW,policy=POLICY,answered=True,id="1"*64),
                   **LOW,selection=dict(SELECT),engine="eng",image="image",volume="ccbox-test",
                   volumeIdentity="same",mountIdentity="mount",containerStart="start")
        w = dict(id=sid,cid="cid-"+sid,instance="pty:"+sid,term="term_"+sid,agent="codex",
                 role=role,common="/common",runtime="rt",mode="run",native=False,recovery=rec,
                 tree="tree"+sid,worktree="id"+sid,project="/tree"+sid,branch="b"+sid,
                 device=12,inode=15,root=str(db.ROOT),priv="/unused/"+sid)
        policy.register(self.s,w,parent)
        if parent:
            w["job"]=dict(id="job"+sid,state="working",report="NEVER_COPY_PRIVATE")
            self.s["starts"][parent+"/"+sid] = dict(id="job"+sid,session=sid,agent="codex",
                actor=parent,tree=w["worktree"],state="started",cid=w["cid"],instance=w["instance"],
                terminal=w["term"],selection=dict(SELECT))
        return w

    def snapshot(self):
        return {k:deepcopy(self.w["recovery"].get(k)) for k in FLAGS}

    def invoke(self,host,w,**kw):
        rec = w["recovery"]
        live = dict({k:rec[k] for k in client.PINS},verified=True,settings=dict(self.state),
                    turn=self.turn,observed=dict(self.seen))
        client.proof(rec,live)
        if not kw:
            self.read += 1
            return live
        self.assertEqual(kw["expected"],live)
        self.assertEqual(set(kw["change"]),{"model","effort"})
        key=w["modelRequest"]
        self.assertEqual(self.receipts[-1]["modelRequests"][key]["state"],"issuing")
        self.assertEqual(self.receipts[-1]["sessions"][w["id"]]["recovery"]["modelUncertain"],key)
        if self.output in ("busy","refused"):
            return dict(outcome=self.output)
        self.sent += 1
        if self.output == "timeout":
            raise Refused("lost before receipt")
        self.state.update(kw["change"])
        if self.output == "lost":
            raise Refused("lost after apply")
        if self.output == "interrupt":
            raise KeyboardInterrupt
        if self.output == "drift":
            self.state.update(provider="c"*64)
        return dict(live,outcome="accepted",ack=True,settings=dict(self.state))

    def complete(self):
        self.seen.update(client.pair(self.state),id="2"*64)
        self.turn="e"*64

    def req(self,cmd="set",*args,name="one",sid="W",actor="L"):
        return org_cli.operate(self.s,actor,["model",cmd,sid,"--request",name,*args])

    def change(self,**kw):
        return self.req("set",*REQUEST,**kw)

    def tick(self):
        api.tick("W",self.w["cid"])

    def test_accepted_not_confirmed_until_an_answer_in_a_later_turn(self):
        response = self.change()
        self.assertEqual(response["state"],"awaiting_turn")
        self.assertEqual(response["launch"],LOW)
        self.assertEqual(client.pair(response["observed"]),LOW)
        self.assertEqual(client.pair(response["settings"]),HIGH)
        self.assertFalse(response["guaranteedBeforeWake"])
        self.assertTrue(response["receiptConfirmed"])
        self.assertEqual(self.req("check")["state"],"awaiting_turn")
        self.assertEqual(self.change(),response)
        self.assertRaises(Refused,self.change,name="two")
        self.assertRaises(Refused,self.req,"cancel")
        self.complete()
        self.seen["answered"]=False
        self.assertEqual(self.req("check")["state"],"awaiting_turn")
        self.seen["answered"]=True
        checked=self.req("check")
        self.assertEqual(checked["state"],"confirmed")
        self.assertEqual(client.pair(checked["observed"]),HIGH)
        self.assertEqual(self.change(),checked)
        self.assertEqual(self.before,self.snapshot())
        self.assertNotIn("NEVER_COPY_PRIVATE",json.dumps(self.s["modelRequests"]))
        for sid in ("W","L"):
            self.assertIn("confirmed",policy.inbox(self.s,sid,peek=True)[-1]["body"])
        self.assertEqual(self.sent,1)

    def test_effort_only_model_only_and_idempotency(self):
        self.req("set","--effort","high")
        self.assertEqual(client.pair(self.state),dict(LOW,effort="high"))
        self.assertRaises(Refused,self.change)
        self.complete()
        self.req("check")
        self.req("set","--model","beta",name="two")
        self.assertEqual(client.pair(self.state),HIGH)
        self.assertEqual(self.sent,2)

    def test_missing_or_incompatible_options_never_issue(self):
        for args in ([],["--model","--remote"],["--model","q\nz"],["--model","u;id"],["--model","no-such"],
                     ["--model","alpha","--model","beta"],["-c","foo"],["--effort","persistent"],
                     ["--effort","ultra"],["--terminal","term_W"],["--effort","fast"],["--config","x"]):
            with self.subTest(args=args), self.assertRaises(Refused):
                self.req("set",*args)
        self.catalog["models"][1]["preservesFast"]=False
        self.assertRaises(Refused,self.change)
        self.assertEqual(self.sent,0)
        self.assertNotIn("L/one",self.s.get("modelRequests",{}))

    def test_persistent_never_downgraded(self):
        for item in (self.seen,self.state,self.w["recovery"],self.w["recovery"]["initialObserved"]):
            item["effort"]="persistent"
        self.assertRaises(Refused,self.req,"set","--model","beta")
        self.assertRaises(Refused,self.req,"set","--effort","low")
        self.assertEqual(self.sent,0)

    def test_no_change_busy_cancel_and_executing_once(self):
        self.assertEqual(self.req("set","--model","alpha")["state"],"unchanged")
        self.state["idle"]=False
        self.assertEqual(self.change(name="later")["state"],"queued")
        self.assertEqual(self.req("check",name="later")["state"],"queued")
        self.tick()
        self.assertEqual(self.req("cancel",name="later")["state"],"cancelled")
        self.assertEqual(self.req("cancel",name="later")["state"],"cancelled")
        self.change(name="next")
        self.state["idle"]=True
        self.w["busy"]=True
        self.tick()
        self.assertEqual(self.sent,0)
        self.w.pop("busy")
        self.tick()
        self.tick()
        self.assertEqual(self.sent,1)
        self.complete()
        self.assertEqual(self.req("check",name="next")["state"],"confirmed")

    def test_automatic_wake_between_observation_and_final_socket_guard(self):
        self.output="busy"
        self.assertEqual(self.change()["state"],"queued")
        self.assertEqual(self.sent,0)
        self.output="accepted"
        self.seen["id"]="3"*64
        self.tick()
        self.assertEqual(self.sent,1)
        self.assertEqual(self.req("check")["state"],"awaiting_turn")
        self.assertEqual(self.s["modelRequests"]["L/one"]["priorId"],"3"*64)

    def test_lost_ack_only_checks_no_replay_no_forged_ack(self):
        self.output="lost"
        self.assertEqual(self.change()["state"],"unknown")
        self.assertFalse(self.change()["receiptConfirmed"])
        self.assertEqual(self.req("check")["state"],"unknown")
        self.assertRaises(Refused,self.change,name="two")
        self.complete()
        result=self.req("check")
        self.assertEqual(result["state"],"confirmed")
        self.assertFalse(result["receiptConfirmed"])
        self.assertEqual(self.sent,1)

    def test_bridge_killed_after_issue_persistent_barrier(self):
        self.output="interrupt"
        with self.assertRaises(KeyboardInterrupt):
            self.change()
        self.s=json.loads(json.dumps(self.receipts[-1]))
        self.a=self.s["sessions"]["L"]
        self.w=self.s["sessions"]["W"]
        self.assertEqual(self.change()["state"],"issuing")
        self.tick()
        self.complete()
        self.assertEqual(self.req("check")["state"],"confirmed")
        self.assertEqual(self.sent,1)

    def test_timeout_and_unknown_even_when_old_model_still_appears(self):
        self.output="timeout"
        self.change()
        self.assertEqual(self.req("check")["state"],"unknown")
        self.assertRaises(Refused,self.req,"cancel")
        self.assertRaises(Refused,self.change,name="two")
        self.assertRaises(Refused,recovery.resume_args,"codex",self.w["recovery"])
        self.assertRaises(Refused,client.continuation,self.host,self.w)
        self.assertEqual(self.sent,1)

    def test_recovery_pins_after_confirmation_without_replaying_approval(self):
        self.change()
        rec=self.w["recovery"]
        self.assertRaises(Refused,recovery.resume_args,"codex",rec)
        self.complete()
        self.req("check")
        self.assertEqual(recovery.resume_args("codex",rec),[
            "--model","beta","-c",'model_reasoning_effort="high"',"resume",FIRST])
        self.assertEqual(self.snapshot(),self.before)
        expected=client.continuation(self.host,self.w,accepting=True)
        self.seen["id"]="4"*64
        self.state["idle"]=False
        self.assertEqual(client.continuation(self.host,self.w),expected)
        self.assertRaises(Refused,client.continuation,self.host,self.w,accepting=True)
        self.state["idle"]=True
        self.seen.update(LOW)
        self.state.update(LOW)
        self.turn="d"*64
        self.assertRaises(Refused,client.continuation,self.host,self.w)

    def test_drift_after_receipt_and_manual_approval_drift(self):
        self.output="drift"
        self.assertEqual(self.change()["state"],"unknown")
        self.complete()
        self.assertEqual(self.req("check")["state"],"unknown")
        self.seen["policy"]="f"*64
        self.assertEqual(self.req("check")["state"],"unknown")
        self.assertEqual(self.sent,1)

    def test_queued_requests_expire_on_replacement_or_revocation(self):
        self.state["idle"]=False
        self.change()
        saved=deepcopy(self.s)
        for target,changes in (
                ("L",{"epoch":"other"}),("L",{"fullEpoch":"other"}),("L",{"role":"worker"}),
                ("W",{"manager":"D"}),("W",{"cid":"new"}),("W",{"term":"new"}),
                ("W",{"instance":"new"}),("W",{"runtime":"new"}),("W",{"worktree":"new"}),
                ("W",{"tree":"new"}),("W",{"device":999}),("W",{"job":{"id":"new","state":"working"}}),
                ("W",{"role":"leader"}),("W",{"status":"closed"}),("W",{"pending":"transfer"}),
                ("W",{"job":{"id":"jobW","state":"accepted"}}),("W",{"stopFence":True})):
            with self.subTest(target=target,changes=changes):
                self.s=deepcopy(saved)
                self.w=self.s["sessions"]["W"]
                self.s["sessions"][target].update(**changes)
                self.state["idle"]=True
                self.tick()
                self.assertEqual(self.sent,0)
                self.assertEqual(self.s["modelRequests"]["L/one"]["state"],"expired")

    def test_replaced_client_or_untrusted_hints(self):
        self.state["idle"]=False
        self.change()
        self.state["idle"]=True
        self.w["recovery"]["writer"]=[99,99]
        self.tick()
        self.assertEqual(self.sent,0)
        self.assertEqual(self.req("check")["state"],"expired")

    def test_request_expires_without_side_effects(self):
        self.state["idle"]=False
        self.change()
        self.s["modelRequests"]["L/one"]["expires"]=time.time()-1
        self.state["idle"]=True
        self.tick()
        self.assertEqual(self.req("check")["state"],"expired")
        self.assertEqual(self.sent,0)

    def test_fixed_and_manual_authority(self):
        for agent in ("claude","antigravity","cursor","codex"):
            self.w["agent"]=agent
            self.w["recovery"].pop("selection",None)
            self.assertEqual(self.req("set","--model","known",name=agent)["state"],"unsupported")
        self.assertEqual(self.sent,0)
        manual=self.add("X","worker")
        manual["project"]=self.w["project"]
        stranger=self.add("S","leader")
        self.s["links"]={"synthetic":dict(members=["S","W"],managers=["L","D"])}
        for actor,target in (("W","W"),("W","L"),("D","W"),("L","X"),("S","W"),("L","D")):
            with self.assertRaises((Refused,ValueError)):
                self.change(actor=actor,sid=target)
        self.assertRaises(Refused,api.handle,self.s,self.w,["list"])
        self.assertEqual(self.sent,0)

    def test_director_to_leader_and_direct_worker(self):
        for role in ("director","od"):
            with self.subTest(role=role):
                self.d["role"]=role
                target = self.add("T"+role,"worker","D")
                self.state.update(LOW)
                self.assertEqual(self.change(actor="D",sid=target["id"],name=role)["state"],"awaiting_turn")
        self.state.update(LOW)
        self.assertEqual(self.change(actor="D",sid="L")["state"],"awaiting_turn")
        self.assertEqual(self.sent,3)

    def test_director_proposes_leader_executes_receipt_only_upward(self):
        proposal=self.req("propose",*REQUEST,actor="D")
        self.assertEqual(proposal["state"],"proposed")
        self.assertEqual(self.read,0)
        self.assertEqual(self.sent,0)
        self.assertRaises(Refused,self.change,actor="D",name="direct")
        self.assertEqual(self.req("accept","--proposal",proposal["proposal"])["state"],"awaiting_turn")
        self.assertRaises(Refused,self.req,"accept","--proposal","D/one",name="duplicate")
        self.complete()
        self.req("check")
        answer=self.req("proposal",actor="D")
        self.assertEqual(answer["state"],"confirmed")
        self.assertEqual(client.pair(answer["observed"]),HIGH)
        self.assertEqual(self.sent,1)
        self.assertNotIn("run",answer)
        self.assertNotIn("dispatch",answer)

    def test_proposing_director_cannot_retain_deferred_control(self):
        self.req("propose",*REQUEST,actor="D")
        self.state["idle"]=False
        self.req("accept","--proposal","D/one")
        self.d["epoch"]="other"
        self.state["idle"]=True
        self.tick()
        self.assertEqual(self.req("check")["state"],"expired")
        self.assertEqual(self.sent,0)

    def native(self):
        a,w=self.a,self.w
        w.pop("job")
        self.runinfo=dict(id="R",coordinator_handle=a["term"],consumer_generation=1,legacy=0)
        a["reader"]=org_mail.proof(a,self.runinfo)
        w.update(native=True,managerEpoch=a["epoch"],custody=dict(
            run="R",task="t",dispatch="d",owner="d",endpoint=w["instance"],coordinator=a["term"],generation=1))
        req=dict(agent="codex",**LOW)
        self.info=dict(worker=dict(state="active",dispatchId="d",worktreeId=w["tree"],
            agentTerminalHandle=w["term"],runtimeEpoch="rt",startOptions=dict(launch=dict(requested=req,effective=req))),
            dispatch=dict(id="d",runId="R",taskId="t",status="dispatched",capabilityRevokedAt=None,
                creatorDispatchId=None,assigneeHandle=w["term"],processIncarnation=w["instance"],followUpOf=None),
            terminalResource=dict(id="res",ownerDispatchId="d",originDispatchId="d",priorOwnerDispatchIds=[],
                terminalHandle=w["term"],endpointIncarnation=w["instance"],endpointId="rt",
                worktreeId=w["tree"],ownershipState="owned",releaseState="not_requested"),
            observation=dict(exactWorker=True,status="live"))
        self.last=dict(id="d",run_id="R",task_id="t",status="dispatched",creator_handle=a["term"],
                       assignee_handle=w["term"],process_incarnation=w["instance"])

    def call(self,family,sub,*args):
        self.assertEqual(family,"orchestration")
        return {"worker-show":self.info,"dispatch-show":dict(dispatch=self.last),
                "run-current":dict(run=self.runinfo)}[sub]

    def test_native_order_fence_and_continuation(self):
        self.native()
        self.change()
        self.info["dispatch"]["status"]=self.last["status"]="completed"
        self.info["worker"]["state"]="succeeded"
        self.info["terminalResource"].update(releaseState="retained",retainedReason="user_requested")
        first=client.continuation(self.host,self.w,accepting=True)
        self.complete()
        self.assertEqual(first,client.continuation(self.host,self.w))
        self.w["custody"].update(dispatch="d2",owner="d2",task="t2")
        api.continued(self.s,self.w)
        self.assertRaises(Refused,self.req,"check")
        self.assertEqual(self.s["modelRequests"]["L/one"]["state"],"carried")
        self.assertEqual(self.sent,1)

    def pending_sibling(self):
        x = self.add("A", "worker", "L")
        self.a["stopPlan"] = dict(phase="unknown", id="frozen", target="A", actorEpoch=self.a["epoch"],
            sub="worker-stop", cid=x["cid"], epoch=x["epoch"],
            binding=dict(dispatch="dA",task="tA",run="R",resource="resA",tree=x["tree"],
                         runtime=x["runtime"],instance=x["instance"],term=x["term"],prior=[],creator=None))
        x.update(stopFence="frozen",busy="frozen",native=True,managerEpoch=self.a["epoch"],
                 custody=dict(run="R",task="tA",dispatch="dA",owner="dA",endpoint=x["instance"],
                              coordinator=self.a["term"],generation=1))
        return x

    def test_sibling_exit_unknown_does_not_expire_an_independent_request(self):
        self.native()
        self.state["idle"]=False
        self.assertEqual(self.change()["state"], "queued")
        x = self.pending_sibling()
        self.tick()
        self.assertEqual(self.s["modelRequests"]["L/one"]["state"],"queued")
        self.assertEqual(self.w["modelQueued"],"L/one")
        self.state["idle"]=True
        self.tick()
        self.tick()
        self.assertEqual(self.sent,1)
        self.complete()
        self.assertEqual(self.req("check")["state"],"confirmed")
        self.assertEqual(x["stopFence"],self.a["stopPlan"]["id"])

    def test_aborted_turn_is_never_a_reply_and_can_be_cancelled_before_continuation(self):
        self.native()
        self.state["idle"]=False
        self.change()
        self.state["idle"]=True
        self.seen.update(answered=False,aborted=True,id="8"*64)
        self.tick()
        r=self.req("check")
        self.assertEqual((self.sent,r["state"]),(0,"queued"))
        self.assertIn("未回答",r["next"])
        self.assertRaises(Refused,client.continuation,self.host,self.w,accepting=True)
        self.info["dispatch"]["status"]=self.last["status"]="completed"
        self.info["worker"]["state"]="succeeded"
        self.info["terminalResource"].update(releaseState="retained",retainedReason="user_requested")
        self.assertEqual(self.req("cancel")["state"],"cancelled")
        client.continuation(self.host,self.w,accepting=True)
        self.w["custody"].update(dispatch="d2",owner="d2",task="t2")
        api.continued(self.s,self.w)
        self.tick()
        self.assertEqual(self.sent,0)
        self.assertNotIn("modelQueued",self.w)

    def test_unsuccessful_turn_can_wait_until_the_next_actual_safe_boundary(self):
        self.native()
        self.state["idle"]=False
        self.change()
        self.state.update(idle=True)
        self.seen.update(answered=False,aborted=True,id="8"*64)
        self.tick()
        self.assertEqual(self.sent,0)
        self.seen.update(answered=True,aborted=False,id="9"*64)
        self.tick()
        self.tick()
        self.assertEqual(self.sent,1)
        self.seen.update(answered=False,aborted=True,id="7"*64,**HIGH)
        self.turn="c"*64
        self.assertNotEqual(self.req("check")["state"],"confirmed")
        self.seen.update(answered=True,aborted=False)
        self.complete()
        self.assertEqual(self.req("check")["state"],"confirmed")

    def test_generation_latest_dispatch_launch_and_owner_fenced(self):
        self.native()
        self.state["idle"]=False
        self.change()
        snapshot=deepcopy(self.s)
        self.state["idle"]=True
        for row,change in ((self.runinfo,dict(consumer_generation=2)),(self.runinfo,dict(coordinator_handle="term_X")),
                           (self.last,dict(id="new")),(self.last,dict(process_incarnation="new")),
                           (self.info["terminalResource"],dict(releaseState="released")),
                           (self.info["terminalResource"],dict(ownerDispatchId="new")),
                           (self.info["worker"]["startOptions"]["launch"],dict(effective=dict(LOW,agent="claude"))),
                           (self.info["observation"],dict(exactWorker=False))):
            self.s=deepcopy(snapshot)
            self.w=self.s["sessions"]["W"]
            with self.subTest(change=change),patch.dict(row,change):
                self.tick()
                self.assertEqual(self.req("check")["state"],"expired")
        self.assertEqual(self.sent,0)


if __name__=="__main__":
    unittest.main()
