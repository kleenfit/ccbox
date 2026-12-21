"""Owner inspection through command and UI, isolated registry + recorded Orca shapes."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture
from test_org_lineage import team
from test_org_stop import Fixture
import org_state as db
import org_cli as cli
import org_policy as policy
import org_stop as stop
import lead_ui
from worktree_host import Refused


class Owner(unittest.TestCase):
    def setUp(self):
        self.home=new_fixture()
        self.stub(patch.dict(os.environ,dict(HOME=str(self.home),PATH="/usr/bin:/bin",
                  TMPDIR=str(self.home),CCBOX_ORCA_BIN="/usr/bin/false",CCBOX_ORCA_DOCKER="/usr/bin/false"),clear=True))

    def stub(self,mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def inspect(self,*args):
        buf=StringIO()
        with patch.object(cli,"stale",side_effect=AssertionError("sweep")), \
                patch.object(stop,"reconcile",side_effect=AssertionError("unfreeze")), redirect_stdout(buf):
            cli.main("owner","closeout",*args)
        self.assertNotIn("SECRET",buf.getvalue())
        return json.loads(buf.getvalue())

    def test_no_registry_full_ids_and_no_employee_api(self):
        self.assertTrue(self.inspect()["unknown"])
        self.assertFalse(list(self.home.iterdir()))
        s,d,l,w=team()
        with self.assertRaises(ValueError):
            cli.operate(s,"D",["closeout","L"])
        self.assertTrue(self.inspect("invalid")["unknown"])

    def test_loss_still_running_descendants_and_frozen_requests(self):
        s,d,l,w=team()
        for row in (d,l,w):
            row.update(priv=str(self.home),pid=99999999,cid="a"*64)
        policy.depart(s,"D","lost")
        d["root"]="/retained/old"
        l["busy"]=True
        s["reviews"]=[dict(manager="L",runId="run_L",taskId="task_W",reviewId="review",spec="SECRET")]
        s["starts"]["L/request"]=dict(id="id",actor="L",state="pending",spec="SECRET")
        db.commit(s)
        p=db.store()/"registry.json"
        before=p.read_bytes()
        with patch.object(db,"marked",return_value=True),patch.object(os,"kill"):
            page=self.inspect("D","--json")
        self.assertEqual(before,p.read_bytes())
        rows={r["id"]:r for r in page["sessions"]}
        self.assertEqual({"D","L","W"},rows.keys())
        self.assertTrue(rows["D"]["legacy"])
        self.assertIn("待交接",str(rows["L"]["blockers"]))
        self.assertEqual("L",rows["W"]["manager"])
        self.assertIn("review",str(rows["L"]["reviews"]))
        self.assertIn("L/request",str(rows["L"]["starts"]))
        self.assertTrue(page["unknown"])
        self.assertFalse(self.inspect("L/")["sessions"])

    def test_busy_or_drift_does_not_return_actionable_data(self):
        for error in (PermissionError(), Refused("登记已变化"), TimeoutError()):
            with patch.object(cli,"locked",side_effect=error):
                report=self.inspect("D")
                self.assertTrue(report["unknown"])
                self.assertEqual([],report["sessions"])

    def test_ui_enter_and_refresh_are_only_queries(self):
        calls=[]
        def query(sid=None):
            calls.append(sid)
            return dict(sessions=[dict(id="D",role="director",status="lost",manager=None,
                        blockers=["冻结\x1b[2J"],actions=[],unknown=[],task={},evidenceAt=1)],
                        unknown=["未知"],relations=[])
        def write(*args):
            self.fail("write")
        screen=lead_ui.Screen(lambda:cli.view(db.initial()),write,write,query,language="zh-CN")
        for key in ("C","\r","y","R","s","\t"):
            screen.key(key)
        text=screen.draw(108,22,False)
        self.assertIn("收尾",text)
        self.assertNotIn("\x1b[2J",text)
        self.assertEqual([None,"D","D"],calls)
        screen.key("C")
        self.assertIsNone(screen.closing)

    def native(self):
        host=Fixture()
        s=host.team
        s.update(db.initial())
        d=host.add("D","director")
        l=host.add("L","worker","D")
        l["managerEpoch"]=d["epoch"]
        for n,r in enumerate((d,l),1):
            r.update(root=str(db.ROOT),pid=99999999,priv=str(self.home),agent="codex",cid=str(n)*64)
            host.containers[r["term"]]=r["cid"]
        for module,name,value in ((stop,"Local",lambda *a:host),(db,"Local",lambda *a:host),
                                   (stop,"verify",lambda *a:host),(db,"verify",lambda *a:host),
                                   (stop,"cid_for",lambda h,t:h.containers.get(t,"")),
                                   (cli,"Local",lambda *a:host)):
            self.stub(patch.object(module,name,value))
        return s,d,l,host

    @patch("org_resources._container", return_value=dict(state="absent"))
    @patch("org_resources._terminal", return_value=dict(state="exited"))
    @patch("worktree_dispatch.docker", return_value="engine")
    def test_lost_receipt_discover_select_existing_check_verify(self, docker, terminal, container):
        s,d,l,h=self.native()
        l["recovery"]=dict(engine="engine")
        stop.begin(s,d,h,stop.STOP,"dL",h.workers["dL"],["orchestration",stop.STOP,"--dispatch","dL"])
        d["busy"]=True
        stop.issue(s,d,stop.STOP,"dL","term_L","resourceL",l["instance"],l["cid"])
        stop.end(s,d)
        del d["busy"]
        db.commit(s)
        self.assertIn("stop-check",str(self.inspect()))
        h.exit("dL")
        before=self.inspect("D")
        self.assertTrue(before["sessions"][0]["stopRequest"])
        with db.locked() as actual:
            result=cli.operate(actual,None,["stop-check","D"])
        self.assertFalse(result["receiptConfirmed"])
        after=self.inspect("L")["sessions"][0]
        self.assertFalse(after["lastCloseout"]["receiptConfirmed"])
        self.assertEqual("released",after["native"]["release"])
        self.assertFalse(any("worker-stop" in call or "worker-release" in call for call in h.calls))

    def test_delivery_retention_scope_and_missing_identity(self):
        s,d,l,h=self.native()
        h.workers["dL"]["worker"]["state"]="succeeded"
        db.commit(s)
        item=self.inspect()["sessions"][-1]
        self.assertIn("已交付",str(item["blockers"]))
        h.workers["dL"]["terminalResource"]["retainedReason"]="user_kept"
        self.assertIn("user_kept",str(self.inspect()))
        h.scope="bound"
        self.assertIn("未知",str(self.inspect()["unknown"]))

    def test_mac_shell_entry_empty_home(self):
        executable = Path(__file__).resolve().parents[1]/"ccbox"
        result=subprocess.run([executable,"lead","closeout","--json"],cwd=self.home,
                              timeout=5,check=True,stdout=subprocess.PIPE)
        self.assertTrue(json.loads(result.stdout)["unknown"])
        self.assertFalse(list(self.home.iterdir()))

    def test_release_preview_requires_live_proof_and_rechecks_task_before_send(self):
        import org_resources
        s,d,l,h=self.native()
        info=h.workers["dL"]
        info["worker"]["state"]="succeeded"
        db.commit(s)
        evidence=dict(bridge=dict(state="observed"), terminal=dict(state="live"),
                      container=dict(state="running"), unknown=[])
        with patch.object(db,"marked",return_value=True),patch.object(os,"kill"), \
                patch.object(org_resources,"inspect",return_value=evidence):
            item=self.inspect("L")["sessions"][0]
            self.assertEqual(["handover","worker-release"],[x["action"] for x in item["actions"]])
            evidence["terminal"]["state"]="identity_changed"
            self.assertEqual(["handover"],[x["action"] for x in self.inspect("L")["sessions"][0]["actions"]])
        s["reviews"]=[dict(manager="L",runtime=h.runtime,runId="rL",taskId="tW")]
        args=["orchestration",stop.RELEASE,"--dispatch","dL"]
        with self.assertRaisesRegex(Refused,"审核"):
            stop.begin(s,d,h,stop.RELEASE,"dL",info,args)
        s["reviews"].clear()
        stop.begin(s,d,h,stop.RELEASE,"dL",info,args)
        d["busy"]=True
        call=h.call
        def changed(*args):
            data=call(*args)
            if args[1]=="dispatch-show":
                data["dispatch"]["id"]="replacement"
            return data
        with patch.object(h,"call",changed),self.assertRaisesRegex(Refused,"取消"):
            stop.issue(s,d,stop.RELEASE,"dL","term_L","resourceL",l["instance"],l["cid"])
        self.assertNotIn("stopFence",l)

    def test_only_intact_promotion_retains_run_and_employee(self):
        s,d,l,h=self.native()
        d["role"]="leader"
        old=d["epoch"]
        policy.change(s,None,"D","director",None)
        self.assertNotEqual(old,d["epoch"])
        self.assertEqual(d["epoch"],l["managerEpoch"])
        self.assertEqual(d["epoch"],d["reader"]["epoch"])
        stop.begin(s,d,h,stop.STOP,"dL",h.workers["dL"],["orchestration",stop.STOP,"--dispatch","dL"])

    def test_close_resolve_refuse_pending_and_drift(self):
        import org_resources
        s,d,l,h=self.native()
        d.pop("reader")
        l["status"]="lost"
        with self.assertRaises(Refused):
            cli.resolve(s,"L")
        with self.assertRaises(Refused):
            cli.close(s,None,"D")
        del s["sessions"]["L"]
        d.update(status="lost",stopFence="request")
        with self.assertRaises(Refused):
            cli.resolve(s,"D")
        d.pop("stopFence")
        terminal=dict(handle=d["term"],executionHostId="local",ptyId="工作区 1",incarnationId="D",
                      connected=False,writable=False,status="exited",worktreeId=d["tree"],worktreePath=d["project"])
        with patch.object(h,"call",return_value=dict(terminal=terminal)), \
             patch.object(stop,"cid_for",return_value=""), \
             patch.object(org_resources,"_container",return_value=dict(state="stopped")) as container:
            with self.assertRaises(Refused):
                cli.resolve(s,"D")
            container.return_value=dict(state="absent")
            with patch.object(cli.recovery,"terminal",return_value=dict(terminal,incarnationId="new")), \
                 self.assertRaises(Refused):
                cli.resolve(s,"D")
            self.assertEqual("lost",d["status"])
            cli.resolve(s,"D")
        self.assertEqual("closed",d["status"])
        self.assertEqual("resolve",d["lastCloseout"]["operation"])

    def test_historical_manager_cannot_use_native_release(self):
        s,d,l,h=self.native()
        l["managerEpoch"]="previous"
        with self.assertRaises(Refused):
            stop.begin(s,d,h,stop.STOP,"dL",h.workers["dL"],["orchestration",stop.STOP,"--dispatch","dL"])


if __name__ == "__main__":
    unittest.main()
