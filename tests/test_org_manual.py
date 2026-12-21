"""A standalone Worker has no implicit manager or cleanup obligation."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / "orca/lib")]
from fixture_paths import new_fixture
import lead_ui
import org_cli as cli
import org_closeout as closeout
import org_policy as policy
import org_resources as resources
import org_state as db


class Manual(unittest.TestCase):
    def setUp(self):
        self.home = new_fixture()
        self.enterContext(patch.dict(os.environ, dict(HOME=str(self.home), PATH="/usr/bin:/bin",
            TMPDIR=str(self.home), CCBOX_ORCA_BIN="/usr/bin/false", CCBOX_ORCA_DOCKER="/usr/bin/false"), clear=True))
        self.s = db.initial()
        self.sid = "a" * 32
        self.w = policy.register(self.s, dict(id=self.sid, role="worker", native=False, mode="run",
                    root=str(db.ROOT), cid="f"*64, priv=str(self.home), pid=100, agent="codex",
                    runtime="local", term="term", instance="p:i", created=time.time()-10, project="/组件 索引",
                    recovery=dict(engine="engine", source="container", containerStart="started")), None)
        self.evidence = dict(unknown=[], terminal=dict(state="live"), bridge=dict(state="observed"),
                             container=dict(state="running"), workspace=dict(state="active", otherTerminals=2))
        self.enterContext(patch.object(resources, "inspect", return_value=self.evidence))
        self.marked = self.enterContext(patch.object(db, "marked", return_value=True))
        self.kill = self.enterContext(patch.object(os, "kill", return_value=None))
        for module, name in ((cli, "close"), (cli, "resolve"), (cli, "stale"), (cli.recovery, "recover"),
                             (cli, "docker"), (db, "verify"), (closeout.stop, "reconcile")):
            self.enterContext(patch.object(module, name, side_effect=AssertionError("unexpected " + name)))

    def leave(self, code):
        self.marked.return_value = False
        self.w["recovery"].update(exitCode=code, exitAt=time.time())
        policy.depart(self.s, self.sid, "lost")
        self.evidence.update(terminal=dict(state="exited"), container=dict(state="absent"),
                             bridge=dict(state="unknown"))

    def test_healthy_no_manager_not_an_orphan(self):
        before = deepcopy(self.s)
        self.assertEqual([], closeout.inspect(self.s)["sessions"])
        row = closeout.inspect(self.s, self.sid)["sessions"][0]
        self.assertFalse(row["blockers"])
        self.assertIsNone(row["manager"])
        self.assertEqual(["handover"], [a["action"] for a in row["actions"]])
        self.assertEqual(self.s, before)
        self.assertTrue(all(c.args == (100, 0) for c in self.kill.call_args_list))

    def test_independent_ui_and_no_writes(self):
        screen = lead_ui.Screen(lambda: cli.view(self.s), self.fail, self.fail, cli.closeout, language="zh-CN")
        self.assertIn("独立 Worker", screen.draw(110, 24, False))

    def test_normal_exit_separate_despite_other_terminals_keeps_lost_history(self):
        self.leave(0)
        report = closeout.inspect(self.s)
        self.assertEqual([], report["sessions"])
        self.assertEqual([self.sid], [row["id"] for row in report["normalExits"]])
        row = closeout.inspect(self.s, self.sid)["sessions"][0]
        self.assertEqual(("lost", "normal_exit"), (row["status"], row["disposition"]))
        self.assertEqual(0, row["exitCode"])
        self.assertEqual("blocked", row["recovery"]["mode"])
        self.assertEqual(2, row["resources"]["workspace"]["otherTerminals"])
        self.assertEqual(["handover"], [a["action"] for a in row["actions"]])
        self.assertNotIn("lastCloseout", self.w)

    def test_unresolved_or_incomplete_exit_stays_visible(self):
        self.leave(0)
        for obj, key, value in ((self.w, "busy", True), (self.w, "root", "/old"),
                (self.w, "job", {"state": "submitted"}), (self.w, "cid", "short"),
                (self.w["recovery"], "exitAt", None), (self.w["recovery"], "exitCode", False),
                (self.w["recovery"], "claim", "pending"), (self.w["recovery"], "unconfirmed", True),
                (self.w["recovery"], "handoff", True), (self.w["recovery"], "previousManager", "D"),
                (self.s, "starts", {"req": dict(actor=self.sid, state="authorized")}),
                (self.s, "reviews", [dict(manager=self.sid)])):
            with self.subTest(key=key), patch.dict(obj, {key:value}):
                self.assertTrue(closeout.inspect(self.s)["sessions"])
        self.evidence["container"]["state"] = "running"
        row = closeout.inspect(self.s, self.sid)["sessions"][0]
        self.assertTrue(row["unknown"])
        self.assertNotEqual(row.get("disposition"), "normal_exit")

    def test_nonzero_and_missing_wait_do_not_disappear(self):
        self.leave(137)
        for code in (1, 130, 137, 143, None):
            self.w["recovery"]["exitCode"] = code
            self.assertEqual(self.sid, closeout.inspect(self.s)["sessions"][0]["id"])

    def test_native_without_manager_is_still_pending(self):
        self.w.update(native=True, pending="原生待交接", creator="D")
        row = closeout.inspect(self.s)["sessions"][0]
        self.assertIn("主管未知", str(row["unknown"]))
        self.assertTrue(row["blockers"])
        self.leave(0)
        self.assertTrue(closeout.inspect(self.s)["sessions"])

    def test_history_and_detail_never_mutate_registry_or_hint(self):
        self.leave(0)
        db.commit(self.s)
        (self.home / "team-unread").touch()
        def files():
            return [(p, p.read_bytes(), p.stat().st_mtime_ns) for p in self.home.rglob("*") if p.is_file()]
        before = files()
        with patch.object(db, "commit", side_effect=AssertionError("write")):
            screen = lead_ui.Screen(lambda: cli.view(self.s), self.fail, self.fail, cli.closeout, language="zh-CN")
            for key in ("C", "H", "\r", "R", "y"):
                screen.key(key)
            self.assertIn("正常退出", screen.draw(110, 24, False))
            self.assertEqual(self.sid, screen.closing.sid)
            screen.key("\x1b")
            screen.key("H")
            self.assertIsNone(screen.closing.sid)
            self.assertEqual(before, files())


if __name__ == "__main__":
    unittest.main()
