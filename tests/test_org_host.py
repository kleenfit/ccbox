"""Host authority and rollback tests. No live Orca, home, Docker or network."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT / "orca/lib"))
import org_state as db
import org_policy as policy
import legacy_mail
import org_cli as cli
import org_spawn as spawn
from worktree_host import Refused


class Host(unittest.TestCase):
    def setUp(self):
        self.home = new_fixture()
        env = patch.dict(os.environ, dict(HOME=str(self.home), TMPDIR=str(self.home),
                                          GIT_CEILING_DIRECTORIES=str(self.home.parent), ORCA_TERMINAL_HANDLE="term_fake",
                                          PATH="/usr/bin:/bin"),clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.s = db.initial()

    def add(self, name, role="worker", manager=None):
        priv = self.home / ("ccbox-orca."+name)
        priv.mkdir(mode=0o700)
        row = dict(priv=str(priv),pid=os.getpid(),id=name,role=role,project="/project/"+name,
                   term="term_"+name,cid=name*64,agent="codex",common="/project/.git",
                   native=False,root=str(ROOT),runtime="r")
        (priv/"cid").write_text(row["cid"])
        (priv/"pid").write_text(str(row["pid"]))
        return db.record(self.s,row,manager)

    def test_full_does_not_turn_unreviewed_permissions_into_native_calls(self):
        r=self.add("a","od")
        host=Mock(bin="/fixture/bin/orca",project=str(self.home),env={})
        with patch.object(cli,"current",return_value=r),patch.object(cli,"verify",return_value=host), \
             patch.object(cli.subprocess,"Popen") as proc:
            proc.return_value.wait.return_value=0
            for argv in (["future-write"],["status","--new-permission"],["--help","--exec","x"],
                         ["repo","list","--environment","elsewhere"],["terminal","send","--text","x"],
                         ["orchestration","approve"],["worktree","rm","--force"],
                         ["orchestration","worker-start","--terminal","term_other"],
                         ["repo","show","--repo","path:/other"]):
                with self.subTest(args=argv):
                    self.assertRaises(Refused,cli.full,r["priv"],argv)
            proc.assert_not_called()
            for argv in (["--version"],["status","--json"],["repo","list"],["repo","show","--repo","id:repo1"]):
                self.assertEqual(cli.full(r["priv"],argv),0)
                called=proc.call_args.args[0]
                self.assertEqual(called[0],host.bin)
                self.assertEqual(called[1:],argv if argv==["--version"] else [*argv,"--environment","local"])
            for changes in (dict(role="director"),dict(status="lost"),dict(transfer=True),
                            dict(pending=True),dict(fullEpoch=None),dict(abandonFence="q")):
                with patch.dict(r,changes):
                    self.assertRaises(Refused,cli.full,r["priv"],["--version"])
            self.assertEqual(proc.call_count,4)
            with db.locked() as state:
                self.assertEqual(len(state["fullCalls"]),4)
                self.assertNotIn("repo1",str(state["fullCalls"]))

    def test_defaults_for_all_agents_never_ambient(self):
        opts = db.DEFAULTS.copy()
        for name in db.LABELS:
            self.assertEqual(db.startup(opts,name,True,False,False),"worker")
        opts.update(all="od",codex="director",claude="leader")
        for name in db.LABELS:
            self.assertEqual(db.startup(opts,name,True,False,False),"od")
            self.assertEqual(db.startup(opts,name,False,False,False),"worker")
            for m in (False,True):
                self.assertEqual(db.startup(opts,name,m,True,True),"worker")
                self.assertEqual(db.startup(opts,name,m,False,True),"worker")
        self.assertEqual(db.startup(opts,"claude",False,True,False),"leader")
        opts["unified"]=False
        for name in db.LABELS:
            self.assertEqual(db.startup(opts,name,True,False,False),opts[name])
        with self.assertRaises(Refused):
            db.validate_defaults(dict(opts,unified=1))

    def test_cli_default_toggle_and_no_resume(self):
        def run(*args):
            return subprocess.run([ROOT/"ccbox",*args],cwd=self.home,text=True,capture_output=True)
        for client, value in [("codex","director"),("all","od"),("unified","off"),
                              ("unified","on"),("unified","off")]:
            self.assertEqual(run("lead","defaults",client,value).returncode,0)
        data = json.loads(run("lead","defaults").stdout)
        self.assertEqual((data["codex"],data["all"],data["unified"]),("director","od",False))
        self.assertNotEqual(run("manual","--resume").returncode,0)
        self.assertNotEqual(run("manual","--lead").returncode,0)
        self.assertNotEqual(run("lead","defaults","codex","root").returncode,0)
        self.assertEqual((db.store()/"registry.json").stat().st_mode&0o777,0o600)

    def test_reject_symlinks_bad_mode_and_replaced_cid(self):
        row=self.add("a")
        self.assertTrue(db.marked(row))
        (Path(row["priv"])/"cid").write_text("b"*64)
        self.assertFalse(db.marked(row))
        f=db.store()/"registry.json"
        f.rename(f.with_suffix(".old"))
        f.symlink_to(f.with_suffix(".old"))
        with self.assertRaises(Refused), db.locked():
            pass
        f.parent.chmod(0o755)
        with self.assertRaises(Refused):
            db.store()

    def test_busy_old_manager_rolls_back_before_move(self):
        self.add("d","director")
        self.add("l","leader","d")
        self.add("w","worker","l")
        self.s["sessions"]["l"]["busy"]=True
        with patch.object(db,"verify"),self.assertRaises(Refused):
            db.change(self.s,None,"w","director")
        with db.locked() as actual:
            self.assertEqual(actual["sessions"]["w"]["manager"],"l")
            self.assertFalse((Path(actual["sessions"]["w"]["priv"])/"lead").exists())

    def test_a_lost_stop_receipt_fences_followup(self):
        self.add("d","director")
        row=self.add("w","worker","d")
        with patch.object(cli,"verify"),patch.object(cli,"cid_for",return_value=row["cid"]),\
             patch.object(cli,"docker",side_effect=Refused("unknown")),self.assertRaises(Refused):
            cli.close(self.s,"d","w")
        with db.locked() as actual:
            self.assertEqual(actual["sessions"]["w"]["status"],"closing")
            with self.assertRaises(ValueError):
                policy.change(actual,None,"w","director")
            with self.assertRaises(ValueError):
                policy.close_plan(actual,"d","w")

    def test_real_file_lock_serializes_close_and_promotion(self):
        self.add("l","leader")
        self.add("w","worker","l")
        barrier=threading.Barrier(2)
        def attempt(action):
            barrier.wait(timeout=3)
            with db.locked() as s:
                try:
                    if action=="promote":
                        db.change(s,None,"w","director")
                    else:
                        for k in policy.close_plan(s,"l","w"):
                            policy.depart(s,k,"closed","l")
                        db.commit(s)
                except ValueError:
                    return False
                return True
        with patch.object(db,"verify"), ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(attempt,("close","promote"))),1)
        with db.locked() as s:
            row=s["sessions"]["w"]
            self.assertIn((row["status"],row["role"]),[("closed","worker"),("active","director")])

    def test_preflight_private_peer_view_and_no_default_director(self):
        d=self.add("d","director")
        d["job"]=dict(spec="private task")
        self.add("b","director")
        self.add("l","leader","d")
        self.add("w","worker","l")
        peer=next(x for x in cli.visible(self.s,"b") if x["id"]=="d")
        self.assertEqual(peer,dict(id="d",role="director"))
        self.assertNotIn("w",[r["id"] for r in cli.visible(self.s,"b")])
        with self.assertRaisesRegex(Refused,"只能创建下级"):
            spawn.start(self.s,"l",["--role","leader","--worktree","identity:wt2:local:aa",
                                    "--agent","codex","--spec","test","--request","a"])

    def test_owner_pending_cannot_be_cleared_by_old_leader(self):
        self.add("l","leader")
        row=self.add("w","worker","l")
        row["native"]=True
        policy.change(self.s,None,"w","director")
        with self.assertRaises(ValueError):
            policy.change(self.s,"l","w","worker")
        self.assertTrue(row["pending"])

    def test_owner_supersedes_same_handoff_after_reload(self):
        self.add("d","director")
        self.add("l","leader","d")
        row = self.add("w","worker","l")
        row["native"] = True
        with patch.object(db,"verify"):
            db.change(self.s,"d","w","leader","d")
            db.change(self.s,None,"w","leader","d")
        with db.locked() as actual:
            event = policy.audit(actual,None)[-1]
            self.assertEqual(event["before"]["pendingBy"],"d")
            self.assertIsNone(event["after"]["pendingBy"])
            self.assertEqual(event["result"],"pending")
            with self.assertRaises(ValueError):
                policy.change(actual,"d","w","worker")
            self.assertTrue(actual["sessions"]["w"]["pending"])

    def test_verified_close_clears_pending_in_audit(self):
        row = self.add("w")
        with patch.object(cli,"verify"),patch.object(cli,"cid_for",side_effect=[row["cid"],None]),\
             patch.object(cli,"docker"):
            cli.close(self.s,None,"w")
        with db.locked() as actual:
            event = policy.audit(actual,None)[-1]
            self.assertTrue(event["before"]["pending"])
            self.assertIsNone(event["after"]["pending"])
            self.assertEqual(event["result"],"ok")

    def test_replay_never_launches_twice(self):
        self.add("d","director")
        self.s["starts"]["d/r1"]=dict(state="pending")
        with patch.object(spawn,"verify"),patch.object(spawn,"Placement") as place,\
             self.assertRaisesRegex(Refused,"已使用"):
            spawn.start(self.s,"d",["--request","r1","--agent","codex","--spec","QA",
                                    "--worktree","identity:wt2:local:abc"])
        place.assert_not_called()

    def test_cli_args_not_shell_and_agent_profiles(self):
        base=["--request","job1","--worktree","identity:wt2:local:abc","--spec","test $(bad)"]
        for name in db.LABELS:
            opts, grants=spawn.parse(base+["--agent",name,"--model","qa-1","-w","/中文 路径","-r","/r"])
            self.assertEqual(grants,[["rw","/中文 路径"],["ro","/r"]])
            self.assertEqual(spawn.argv(opts,["--host-profile"])[:3],["--host-profile","--model","qa-1"])
            task = spawn.argv(opts,[])[-1]
            self.assertIn("$(bad)", task)
            self.assertTrue(task.endswith("\n" + opts["--spec"]))
            self.assertIn("独立任务", task)
            for hint in ("orca team", "worker_done", "/opt/ccbox/"):
                self.assertNotIn(hint, task)
        for extra in (["--terminal","term_A"],["--command","sh"],["--role","od"],
                      ["--agent","claude"],["--effort","low"],["--model","x;bad"],
                      ["--request","z"],["--worktree","path:/tmp"],["--setup","run"]):
            with self.assertRaises(Refused):
                spawn.parse(base+["--agent","codex"]+extra)
        with patch.dict(os.environ, {"CCBOX_ORCA_LEAD_AGENTS": "claude"}),self.assertRaises(Refused):
            spawn.parse(base+["--agent","codex"])

    def test_session_choice_profile_conflicts_and_explicit_effort(self):
        base=["--request","t1","--worktree","identity:wt2:local:one","--spec","one"]
        extra=["--agent","codex","--model-control","session"]
        flags=["--model","test-v1","--effort","high"]
        opts,_=spawn.parse(base+extra+flags)
        self.assertEqual(spawn.argv(opts,[])[:-1],["--model","test-v1","-c",'model_reasoning_effort="high"'])
        for profile in (["-m","test-v1"],["--model=test-v1"],["-c",'model="test"'],
                        ["--config","model_reasoning_effort=low"],["--remote","unix://test"],
                        ["--profile","someone"],["-c","model_provider='other'"]):
            with self.subTest(profile=profile), self.assertRaises(Refused):
                spawn.argv(opts,profile)
        profile=["--model","test-v1"]
        effort,_=spawn.parse(base+extra+flags[2:],{"codex":profile})
        self.assertEqual(spawn.argv(effort,profile),spawn.argv(opts,[]))
        for other in (["--agent","cursor","--model-control","session"],
                      ["--agent","cursor","--model","x","--effort","low"],
                      extra+["--codex-isolation","off"],extra+["-c","key=val"],
                      extra+["--model","--sandbox"],extra+["--model","x\ny"],
                      extra+["--model","a b"],extra+["--model","x","--effort","fast"]):
            with self.subTest(args=other),self.assertRaises(Refused):
                spawn.parse(base+other)

    def test_native_scope_and_claimed_actor(self):
        row=self.add("d","director")
        with self.assertRaises(Refused):
            db.current(self.s,row["priv"])
        fake=Mock()
        fake.call.return_value=dict(run=None)
        with patch.object(cli,"verify",return_value=fake),self.assertRaises(Refused):
            cli.gate(self.s,row,["orchestration","worker-list"])
        self.assertNotIn("busy",row)
        self.assertNotIn("ORCA_TERMINAL_HANDLE",db.safe_env())

    def test_peer_rechecks_native_custody_before_sending_and_receiving(self):
        self.add("l","leader")
        row = self.add("w","worker","l")
        row.update(native=True, custody=dict(dispatch="ctx"))
        legacy_mail.send(self.s,"w","l","待核验")
        def verify_peer(r, custody=False):
            if custody and r["native"]:
                raise Refused("归属已变")
        with patch.object(cli,"verify",side_effect=verify_peer):
            for args in (["send","w","下一轮"],["inbox"],["inbox","--peek"]):
                with self.assertRaisesRegex(Refused,"归属已变"):
                    cli.operate(self.s,"l",args)
        self.assertEqual(self.s["mail"][-1]["status"],"queued")

    def test_native_read_requires_original_endpoint_and_transfer(self):
        leader = self.add("l","leader")
        leader.update(instance="pty:0")
        run = dict(id="run",coordinator_handle=leader["term"],legacy=0,consumer_generation=1)
        leader["reader"] = cli.org_mail.proof(leader,run)
        child = self.add("w","worker","l")
        child.update(native=True, custody=dict(dispatch="ctx",generation=1),instance="pty:1",tree="tree")
        resource = dict(terminalHandle=child["term"], endpointId="r", endpointIncarnation="pty:1",
                        ownerDispatchId="next", worktreeId="tree", priorOwnerDispatchIds=["ctx"])
        info = dict(dispatch=dict(id="next",runId="run"),
                    worker=dict(agentTerminalHandle=child["term"],dispatchId="next"))
        host = Mock()
        args = ["orchestration","worker-read","--dispatch","next"]
        with patch.object(cli,"verify",return_value=host),patch.object(cli,"own_run"), \
                patch.object(cli.org_mail,"current",return_value=run):
            host.call.return_value = dict(info,terminalResource=resource)
            with self.assertRaises(Refused):
                cli.gate(self.s,leader,args)  # priorOwner alone cannot adopt an autonomous Dispatch
            child["continuedFrom"]=["ctx"]
            child["custody"]["dispatch"]="next"
            for mismatch in (dict(endpointIncarnation="pty:2"), dict(endpointId="new"),
                             dict(worktreeId="replacement"), dict(priorOwnerDispatchIds=[]),
                             dict(ownerDispatchId="ctx"), dict(terminalHandle="another")):
                host.call.return_value = dict(info,terminalResource={**resource,**mismatch})
                with self.assertRaises(Refused):
                    cli.gate(self.s,leader,args)
                self.assertNotIn("busy",leader)
            host.call.return_value = dict(info,terminalResource=resource)
            cli.gate(self.s,leader,args)
            self.assertTrue(leader["busy"])

    def test_late_stop_release_and_retry_are_never_forwarded(self):
        leader=self.add("m","director")
        leader["instance"]="pm"
        run=dict(id="run",coordinator_handle=leader["term"],legacy=0,consumer_generation=1)
        leader["reader"]=cli.org_mail.proof(leader,run)
        w=self.add("w","worker","m")
        w.update(native=True,custody=dict(dispatch="next",generation=1),instance="pw",tree="tree")
        host=Mock()
        host.call.return_value=dict(dispatch=dict(id="first",runId="run"),terminalResource=None,
                                    worker=dict(agentTerminalHandle=w["term"],dispatchId="first"))
        with patch.object(cli,"verify",return_value=host),patch.object(cli,"own_run"), \
                patch.object(cli.org_mail,"current",return_value=run):
            for sub,flag in (("worker-stop","--dispatch"),("worker-release","--dispatch"),
                             ("worker-start","--retry-of"),("worker-keep-open","--dispatch")):
                with self.subTest(sub=sub),self.assertRaises(Refused):
                    cli.gate(self.s,leader,["orchestration",sub,flag,"first"])
                self.assertNotIn("busy",leader)

    def test_all_runs_inventory_forbids_implicit_single_terminal_selection(self):
        # After the last child exits there may be only one live coordinator.
        os.environ["CCBOX_ORCA_BIN"] = "/fixture/orca"
        host = db.Local("r", "/project")
        host.env["ORCA_TERMINAL_HANDLE"] = "term_bound"
        with patch.object(db.Host, "call", autospec=True) as query:
            query.return_value = dict(scope=dict(source="bound"), page=dict(total=0), workers=[])
            with self.assertRaisesRegex(Refused, "范围不完整"):
                host.native("term_worker")
            inventory = query.call_args.args[0]
            self.assertNotIn("ORCA_TERMINAL_HANDLE", inventory.env)
            self.assertEqual(inventory.env["ORCA_STRUCTURED_SESSION"], "1")
            self.assertEqual(inventory.env["PWD"], str(ROOT / "orca/lib"))
            host.call("orchestration", "worker-list", "--run", "explicit")
            self.assertIs(query.call_args.args[0], host)
            self.assertEqual(host.env["ORCA_TERMINAL_HANDLE"], "term_bound")
            self.assertNotIn("ORCA_STRUCTURED_SESSION", host.env)

    def test_paginated_owner_may_follow_resource_less_ancestor(self):
        host=Mock(runtime="r")
        old=dict(agentTerminalHandle="term_w",dispatchId="old",resource=None,runId="run")
        res=dict(ownerDispatchId="new",terminalHandle="term_w",endpointId="r",
                 endpointIncarnation="pw",priorOwnerDispatchIds=["old"])
        new=dict(old,taskId="task",runId="run",dispatchId="new",resource=res)
        def page(item,more):
            return dict(workers=[item],scope=dict(source="all"),
                        page=dict(total=2,hasMore=more,nextCursor="page2" if more else None))
        after=dict(run=dict(id="run",coordinator_handle="term_m",consumer_generation=1))
        for a,b in ((old,new),(new,old),(dict(old,agentTerminalHandle=None),new)):
            host.call.side_effect=[page(a,True),page(b,False),after]
            self.assertEqual(db.Local.native(host,"term_w")["dispatch"],"new")
        for a,b in ((old,old),(old,dict(new,resource=dict(res,priorOwnerDispatchIds=[]))),
                    (old,dict(new,resource=None)),(dict(old,agentTerminalHandle="term_X"),new)):
            host.call.side_effect=[page(a,True),page(b,False),after]
            with self.assertRaises(Refused):
                db.Local.native(host,"term_w")
        host.call.side_effect=[page(old,False)]
        with self.assertRaises(Refused):
            db.Local.native(host,"term_other")

    def test_disallow_replaced_identity_even_after_role_upgrade(self):
        row=self.add("a")
        with patch.object(db,"verify"):
            db.change(self.s,None,"a","director")
        with patch.object(db,"lookup",return_value=(Mock(),dict(branch="x",instanceId="bad"))):
            row.update(project=str(self.home),branch="x",device=self.home.stat().st_dev,
                       inode=self.home.stat().st_ino,worktree="old")
            with self.assertRaisesRegex(Refused,"身份已变"):
                db.verify(row)


if __name__ == "__main__":
    unittest.main()
