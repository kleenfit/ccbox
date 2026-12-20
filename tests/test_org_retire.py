"""The original task and the lifetime of its local writer are separate."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture
from test_org_lineage import team
import org_cli as cli
import org_closeout as page
import org_policy as policy
import org_state as db
from worktree_host import Refused


class Retire(unittest.TestCase):
    def setUp(self):
        self.home = new_fixture()
        self.enterContext(patch.dict(os.environ, dict(HOME=str(self.home), PATH="/usr/bin:/bin",
            CCBOX_ORCA_BIN="/usr/bin/false", CCBOX_ORCA_DOCKER="/usr/bin/false"), clear=True))
        self.s, self.d, _, _ = team()
        self.s["sessions"] = {"D": self.d}
        self.r = policy.register(self.s, dict(id="A", role="worker", root=str(db.ROOT),
                common=self.d["common"], native=False, cid="d"*64, mode="run", runtime="local",
                agent="codex", project=str(self.home), tree="tree", term="term", instance="p:i",
                pid=900001, priv=str(self.home/"ccbox-orca.a"), recovery=dict(engine="e", source="container"),
                job=dict(id="job", state="working")), "D")
        self.t = dict(handle="term", worktreeId="tree", worktreePath=str(self.home), executionHostId="local",
                      ptyId="p", incarnationId="i", connected=False, writable=False, status="exited")
        self.e = dict(terminal=dict(state="exited"), container=dict(state="absent"),
                      bridge=dict(state="unknown"), unknown=[])
        self.stub(page.org_resources,"inspect",return_value=self.e)
        self.host = self.stub(db,"Local").return_value
        self.host.project = str(self.home)
        self.host.call.return_value = dict(terminal=self.t)
        self.host.native.return_value = None
        self.stub(cli,"Local",return_value=self.host)
        self.stub(cli,"cid_for",return_value="")
        self.stub(page.stop,"cid_for",return_value="")
        self.docker = self.stub(page.org_resources,"docker",side_effect=lambda h,cmd,*a:"e" if cmd=="info" else "")
        self.stub(cli,"verify",side_effect=lambda row,*a: self.host if row["status"]=="active" else
                  (_ for _ in ()).throw(Refused("offline")))
        self.stub(db,"marked",return_value=False)
        self.signal = self.stub(os,"kill",side_effect=ProcessLookupError)
        self.stub(cli.recovery,"decide",return_value=("blocked","test","test"))

    def stub(self,obj,key,**kw):
        return self.enterContext(patch.object(obj,key,**kw))

    def actions(self):
        before = deepcopy(self.s)
        with patch.object(db,"commit",side_effect=AssertionError("read only")):
            item = page.inspect(self.s,"A")["sessions"][0]
        self.assertEqual(self.s,before)
        return [a["action"] for a in item["actions"]]

    def submit(self):
        cli.operate(self.s,"A",["complete","原交付"])
        self.assertEqual("submitted",self.r["job"]["state"])

    def end(self):
        return cli.operate(self.s,None,["resolve","A","--end-job","job"])

    def test_submitted_loss_needs_explicit_audited_end_then_resolve(self):
        self.submit()
        policy.depart(self.s,"A","lost")
        with self.assertRaises(Refused):
            cli.operate(self.s,"D",["accept","A"])
        with self.assertRaises(Refused):
            cli.resolve(self.s,"A")
        self.assertNotIn("resolve",self.actions())
        self.assertIn("end-job",self.actions())
        for actor,job in (("D","job"),(None,"different")):
            with self.assertRaises((Refused,ValueError)):
                cli.operate(self.s,actor,["resolve","A","--end-job",job])
        self.end()
        job = self.r["job"]
        self.assertEqual(("terminated","submitted","Owner","原交付","lost"),
            (job["state"],job["previousState"],job["endedBy"],job["report"],self.r["status"]))
        self.assertNotIn("acceptedBy",job)
        self.assertEqual("job",self.s["events"][-1]["job"])
        with self.assertRaises(Refused):
            self.end()
        self.assertIn("resolve",self.actions())
        cli.resolve(self.s,"A")
        self.assertEqual("closed",self.r["status"])
        self.assertEqual("原交付",job["report"])

    def test_live_accept_before_exit(self):
        self.submit()
        with self.assertRaises(Refused):
            cli.close(self.s,None,"A")
        cli.operate(self.s,"D",["accept","A"])
        policy.depart(self.s,"A","lost")
        cli.resolve(self.s,"A")
        self.assertEqual("D",self.r["job"]["acceptedBy"])

    def test_working_and_native_children_block_the_same_actions(self):
        with self.assertRaises(Refused):
            cli.close(self.s,None,"A")
        policy.depart(self.s,"A","lost")
        self.assertNotIn("resolve",self.actions())
        with self.assertRaises(Refused):
            cli.resolve(self.s,"A")
        self.end()
        child = self.s["sessions"]["W"] = dict(id="W", creator="A", status="lost",
                native=True, custody=dict(dispatch="first"), role="worker", lastCloseout=dict(dispatch="old"))
        self.assertNotIn("resolve",self.actions())
        with self.assertRaises(Refused):
            cli.resolve(self.s,"A")
        child["lastCloseout"]["dispatch"] = "first"
        self.assertIn("resolve",self.actions())
        cli.resolve(self.s,"A")

    def test_confirmed_resume_does_not_inherit_or_strand_job(self):
        policy.depart(self.s,"A","lost")
        self.r["recovery"].update(claim="op",resumedBy="B")
        self.s["starts"]["op"] = dict(state="started",actor="A",session="B",cid="b"*64)
        new = policy.register(self.s, dict(id="B", native=False, role="worker", cid="b"*64,
            recovery=dict(resumedFrom="A", outcome="failed")), None)
        with self.assertRaises(Refused):
            self.end()
        new["recovery"]["outcome"] = "confirmed"
        self.end()
        cli.resolve(self.s,"A")
        self.assertNotIn("job",new)
        self.assertEqual("active",new["status"])
        self.assertEqual("op",self.r["recovery"]["claim"])

    def active(self):
        self.r.pop("job")
        self.r.update(manager=None, creator=None, worktree="instance", branch="main",
                      device=self.home.stat().st_dev, inode=self.home.stat().st_ino)
        self.stub(page.org_resources,"_tree")
        self.d.update(pid=900002,priv=str(self.home/"ccbox-orca.d"),cid="a"*64)
        db.commit(self.s)

    def confirm(self):
        with patch.object(cli,"stale",side_effect=AssertionError("global sweep")), redirect_stdout(StringIO()):
            cli.main("owner","resolve","A","--confirm-loss")

    def test_missing_exit_trap_is_read_only_until_targeted_confirmation(self):
        self.active()
        registry = db.store()/"registry.json"
        before = registry.read_bytes()
        self.assertIn("confirm-loss",self.actions())
        self.assertEqual(before,registry.read_bytes())
        self.confirm()
        with db.locked() as s:
            self.assertEqual("active",s["sessions"]["D"]["status"])
            row = s["sessions"]["A"]
            self.assertEqual("lost",row["status"])
            self.assertIn("departure",row)
            self.assertNotIn("lastCloseout",row)
            cli.resolve(s,"A")
            self.assertEqual("closed",row["status"])
        with self.assertRaises(Refused):
            self.confirm()

    def test_exact_detached_container_keeps_its_recovery_path(self):
        self.active()
        self.e["container"]["state"] = "running"
        with patch.object(page.org_resources,"_container",return_value=dict(state="running")), \
             patch.object(page.stop,"cid_for",return_value=self.r["cid"]):
            self.assertIn("confirm-loss",self.actions())
            self.confirm()
            with db.locked() as s:
                self.assertEqual("lost",s["sessions"]["A"]["status"])
                with self.assertRaises(Refused):
                    cli.resolve(s,"A")
        self.assertTrue(all(c.args[1]==0 for c in self.signal.call_args_list))

    def test_recheck_original_identity_before_marking_loss(self):
        self.active()
        registry = db.store()/"registry.json"
        before = registry.read_bytes()
        self.assertIn("confirm-loss",self.actions())
        for probe in (patch.object(db,"bridge_gone",side_effect=[True,False]),
                patch.object(self.host,"native",side_effect=[None,{"owner":"other"}]),
                patch.object(page.org_resources,"_container",side_effect=[dict(state="absent"),dict(state="running")]),
                patch.object(page.org_resources,"_terminal",side_effect=[dict(state="exited"),dict(state="identity_changed")]),
                patch.object(page.org_resources,"_tree",side_effect=Refused("drift")),
                patch.object(page.stop,"cid_for",return_value="a"*64)):
            with self.subTest(probe=probe),probe,self.assertRaises(Refused):
                self.confirm()
            self.assertEqual(before,registry.read_bytes())
        with patch.object(os,"kill",return_value=None):
            self.assertNotIn("confirm-loss",self.actions())
            with self.assertRaises(Refused):
                self.confirm()
        self.assertEqual(before,registry.read_bytes())

    def test_confirm_loss_respects_ongoing_work_and_other_appointments(self):
        self.active()
        self.r["role"] = "leader"
        child = dict(self.r, id="B", role="worker", creator="A", manager="A", term="child", cid="b"*64)
        native = dict(child, status="lost", native=True, custody=dict(dispatch="original"),
                      manager=None, lastCloseout=dict(dispatch="other"))
        registry = db.store()/"registry.json"
        for label, change in (
                ("start", patch.dict(self.s["starts"], first=dict(actor="A",state="pending"))),
                ("authorized", patch.dict(self.s["starts"], second=dict(session="A",state="authorized"))),
                ("review", patch.dict(self.s, reviews=[dict(manager="A",runId="R",taskId="T")])),
                ("active", patch.dict(self.s["sessions"], B=child)),
                ("closing", patch.dict(self.s["sessions"], B=dict(child,status="closing"))),
                ("unsettled", patch.dict(self.s["sessions"], B=native))):
            with self.subTest(label=label), change:
                db.commit(self.s)
                before = registry.read_bytes()
                with self.assertRaises(Refused):
                    self.confirm()
                self.assertEqual(registry.read_bytes(),before)
                self.assertNotIn("confirm-loss",self.actions())
        native["lastCloseout"]["dispatch"] = "original"
        self.s["sessions"]["B"] = native
        db.commit(self.s)
        self.confirm()
        with db.locked() as s:
            self.assertEqual(s["sessions"]["B"],native)

    def test_loss_only_records_the_departure_of_a_writer_with_a_job(self):
        self.active()
        self.r["job"] = dict(id="job",state="working")
        db.commit(self.s)
        self.assertIn("confirm-loss",self.actions())
        self.confirm()
        with db.locked() as s:
            self.assertEqual(s["sessions"]["A"]["status"],"lost")
            self.assertEqual(s["sessions"]["A"]["job"],self.r["job"])
            with self.assertRaises(Refused):
                cli.resolve(s,"A")

    def shell(self):
        priv = Path(self.r["priv"])
        priv.mkdir(mode=0o700)
        (priv/"mounts.json").write_text(json.dumps(dict(agent="codex",terminal="term",mode="shell",
                project=str(self.home),common=self.d["common"])))
        (priv/"pid").write_text("900001")
        (priv/"cid").write_text("d"*64)
        wt = dict(branch="main", instanceId="shell-tree")
        self.image, self.started = "sha256:"+"e"*64, "2024-01-02T03:04:05.123456789Z"
        self.found = "d"*64
        def docker(host, cmd, *args):
            if cmd == "info":
                return "e"
            if cmd == "ps":
                return self.found
            self.assertEqual((cmd,args[0],args[-1]),("container","inspect","d"*64))
            fields = "|".join(["d"*64,"true","true","true","1","term","shell",str(self.home),"codex"])
            return "\n".join((fields,self.image,self.started))
        self.docker.side_effect = docker
        with patch.object(db,"lookup",return_value=(self.host,wt)),patch.object(db,"docker",return_value="e"):
            shell = db.identity(priv,"local","p:i","tree")
        with patch.object(db,"lookup",return_value=(self.host,wt)), \
             patch.object(db,"docker",side_effect=["e","other"]),self.assertRaises(Refused):
            db.identity(priv,"local","p:i","tree")
        shell["id"] = "A"
        del self.s["sessions"]["A"]
        policy.register(self.s,shell,None)
        return shell

    def test_running_shell_requires_original_image_and_start_time(self):
        shell = self.shell()
        resources = page.org_resources
        self.assertNotIn("recovery",shell)
        self.assertEqual(resources._container(self.host,shell)["state"],"running")
        self.e["container"]["state"] = "running"
        self.stub(resources,"_tree")
        self.stub(db,"bridge_gone",return_value=True)
        db.commit(self.s)
        with patch.object(page.stop,"cid_for",return_value=shell["cid"]):
            self.assertIn("confirm-loss",self.actions())
            for field, value in (("image","sha256:"+"f"*64),("started","2024-01-02T03:04:06Z")):
                with self.subTest(field=field), patch.object(self,field,value):
                    self.assertNotIn("confirm-loss",self.actions())
                    with self.assertRaises(Refused):
                        self.confirm()
            with patch.dict(shell, shellIdentity=None),self.assertRaises(Refused):
                resources._container(self.host,shell)
            self.confirm()
        with db.locked() as s:
            self.assertEqual(s["sessions"]["A"]["status"],"lost")
            with self.assertRaises(Refused):
                cli.resolve(s,"A")

    def test_explicit_shell_stop_rechecks_the_running_instance(self):
        shell = self.shell()
        with patch.object(cli,"docker",return_value="e"),patch.object(cli,"cid_for",return_value=shell["cid"]), \
             patch.object(cli,"badge"),patch.object(self,"started","reused"),self.assertRaises(Refused):
            try:
                cli.close(self.s,None,"A")
            finally:
                self.assertEqual("active",shell["status"])

    def test_shell_capture_self_exit_and_never_invent_old_engine(self):
        shell = self.shell()
        self.found = ""
        policy.depart(self.s,"A","lost")
        self.assertIn("resolve",self.actions())
        with patch.object(page.org_resources,"docker",return_value="other"),self.assertRaises(Refused):
            cli.resolve(self.s,"A")
        cli.resolve(self.s,"A")
        self.assertEqual("closed",shell["status"])

    def test_shell_close_cannot_overwrite_or_invent_engine(self):
        self.r.pop("job")
        self.r.pop("recovery")
        self.r["mode"] = "shell"
        for engine in (None,"old"):
            with self.subTest(engine=engine),patch.dict(self.r,{} if not engine else dict(closingEngine=engine)), \
                 patch.object(cli,"badge"),patch.object(cli,"cid_for",return_value=self.r["cid"]), \
                 patch.object(cli,"docker",return_value="new") as run:
                with self.assertRaises(Refused):
                    cli.close(self.s,None,"A")
                self.assertFalse(any(c.args[1]=="stop" for c in run.call_args_list))
                self.assertEqual(self.r.get("closingEngine"),engine)
        policy.depart(self.s,"A","lost")
        self.assertNotIn("resolve",self.actions())
        with self.assertRaises(Refused):
            cli.resolve(self.s,"A")

    def test_preview_is_not_permission_to_retire(self):
        self.submit()
        policy.depart(self.s,"A","lost")
        for obj, change in ((self.r,dict(stopFence="x")), (self.t,dict(incarnationId="new")),
                             (self.t,dict(status="running")), (self.r["recovery"],dict(engine="new"))):
            with self.subTest(change=change), patch.dict(obj,change):
                self.assertNotIn("end-job", self.actions())
                with self.assertRaises(Refused):
                    self.end()
        self.assertEqual("submitted",self.r["job"]["state"])


if __name__ == "__main__":
    unittest.main()
