"""No live HOME, Docker, Orca or journal. Reject before a launch has side effects."""
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_recovery as cases
import grant_dispatch as grants
import org_cli as cli
import org_recovery as recovery
import org_spawn as spawn
import worktree_dispatch as dispatch
from worktree_host import Refused


class ImageDispatch(unittest.TestCase):
    def setUp(self):
        self.home = MagicMock()
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.run = self.stub(dispatch.subprocess, "run", side_effect=AssertionError("external call"))
        self.boss = dict(id="boss", role="director", status="active", native=False,
                         term="leader", priv="/fixture", cid="fake")
        self.state = dict(sessions={"boss": self.boss}, starts={}, profiles={})
        self.host = Mock(env={"CCBOX_IMAGE": "ccbox:latest"})
        self.place = Mock(lock=101, target=dict(path="/fixture/project", instanceId="target", id="tree"))
        self.denied = Refused("confirm volume")

    def stub(self, obj, name, **options):
        return self.enterContext(patch.object(obj, name, **options))

    def test_absent_journal_only_and_no_module_substitution(self):
        marker = self.home / ".config/ccbox/image"
        factory = self.stub(dispatch.importlib.util, "spec_from_file_location")
        marker.lstat.side_effect = FileNotFoundError()
        self.assertEqual(dispatch.image_preflight("claude", reference=cases.IMAGE), cases.IMAGE)
        marker.lstat.side_effect = PermissionError()
        self.assertRaises(Refused, dispatch.image_preflight, "codex")
        marker.lstat.side_effect = None
        with patch.dict(sys.modules, image_sources=Mock(__file__="/wrong/image_sources.py")):
            self.assertRaises(Refused, dispatch.image_preflight, "codex")
        factory.assert_not_called()
        self.run.assert_not_called()

    def test_preflight_uses_exact_module_and_propagates_denial(self):
        module = self.stub(dispatch.importlib.util, "module_from_spec").return_value
        factory = self.stub(dispatch.importlib.util, "spec_from_file_location")
        module.preflight.side_effect = ValueError("confirm this volume")
        original = list(sys.path)
        factory.return_value.loader.exec_module.side_effect = lambda m: sys.path.insert(0, "fixture")
        with patch.dict(sys.modules, image=Mock()) as loaded:
            loaded.pop("image_sources", None)
            with self.assertRaisesRegex(Refused, "confirm this volume"):
                dispatch.image_preflight("antigravity", "/tree", cases.IMAGE)
        self.assertEqual(factory.call_args.args[1], Path(__file__).resolve().parents[1] / "lib/image.py")
        module.preflight.assert_called_once_with("antigravity", project="/tree", reference=cases.IMAGE)
        self.assertEqual(sys.path, original)
        self.run.assert_not_called()

    def test_native_refuses_before_run_mail_or_busy_reservation(self):
        check = self.stub(dispatch, "image_preflight", side_effect=self.denied)
        self.stub(cli, "verify", return_value=self.host)
        self.stub(cli, "eligible")
        self.stub(cli.org_stop, "require_free")
        self.stub(cli.org_stop.fences, "withdrawn", return_value=[])
        begin = self.stub(cli.org_mail, "begin", side_effect=AssertionError("mail reservation"))
        commit = self.stub(cli, "commit")
        for agent in dispatch.LABELS:
            for mode in ("current", "new-child", "identity:wt2:local:xyz"):
                args = ["orchestration", "worker-start", "--agent", agent, "--worktree", mode]
                with self.assertRaisesRegex(Refused, "confirm volume"):
                    cli.gate(self.state, self.boss, args)
                if mode == "current":
                    check.assert_called_with(agent, self.host.project, native=True)
                elif mode == "new-child":
                    check.assert_called_with(agent, native=True)
                else:
                    check.assert_called_with(agent, native=True, defer_unknown=True)
        self.assertNotIn("busy", self.boss)
        begin.assert_not_called()
        commit.assert_not_called()
        self.host.call.assert_not_called()

    def test_native_isolated_preflight_never_substitutes_shared_or_caller_path(self):
        self.enterContext(patch.dict(spawn.os.environ, CCBOX_TEAM_ISOLATED="1"))
        self.host.project = "/fixture/director"
        check = self.stub(dispatch, "image_preflight", side_effect=self.denied)
        self.stub(cli, "verify", return_value=self.host)
        self.stub(cli, "eligible")
        self.stub(cli.org_stop, "require_free")
        self.stub(cli.org_stop.fences, "withdrawn", return_value=[])
        begin = self.stub(cli.org_mail, "begin", side_effect=AssertionError("mail reservation"))
        for mode in ([], ["--worktree", "current"], ["--worktree", "new-child"]):
            args = ["orchestration", "worker-start", "--agent", "codex", *mode]
            with self.assertRaisesRegex(Refused, "confirm volume"):
                cli.gate(self.state, self.boss, args)
            if "new-child" in mode:
                check.assert_called_with("codex", native=True)
            else:
                check.assert_called_with("codex", "/fixture/director", native=True)
        begin.assert_not_called()

        self.stub(dispatch, "target", return_value=self.place.target)
        self.stub(dispatch, "registry", return_value={"pending": {}})
        self.stub(dispatch, "check_tasks", return_value=None)
        self.stub(grants, "check_tasks", return_value=None)
        guard = self.stub(grants, "image_preflight", side_effect=self.denied)
        args = ["--agent", "codex", "--spec", "synthetic"]
        with self.assertRaisesRegex(Refused, "confirm volume"):
            dispatch.start(self.host, "selector", 10, *args)
        check.assert_called_with("codex", "/fixture/project", native=True)
        with self.assertRaisesRegex(Refused, "confirm volume"):
            grants.delegate(self.host, "", 10, 2, "ro", "/fixture", *args, "--worktree", "current")
        guard.assert_called_once_with("codex", "/fixture/director", native=True)
        self.run.assert_not_called()

    def test_precise_and_delegated_paths_refuse_before_any_dispatch(self):
        self.stub(dispatch, "target", return_value=self.place.target)
        self.stub(dispatch, "registry", return_value={"pending": {}})
        self.stub(dispatch, "check_tasks", return_value=None)
        self.stub(dispatch, "check_previous")
        idle = self.stub(dispatch, "idle")
        persist = self.stub(dispatch, "persist")
        check = self.stub(dispatch, "image_preflight", side_effect=self.denied)
        self.stub(grants, "check_tasks", return_value=None)
        guard = self.stub(grants, "image_preflight", side_effect=self.denied)
        grant = self.stub(grants, "Grant", side_effect=AssertionError("grant"))
        args = ["--agent", "codex", "--spec", "synthetic"]
        with self.assertRaisesRegex(Refused, "confirm volume"):
            dispatch.start(self.host, "selector", 10, *args)
        with self.assertRaisesRegex(Refused, "confirm volume"):
            grants.delegate(self.host, "", 10, 2, "ro", "/fixture", *args, "--worktree", "current")
        check.assert_called_once_with("codex", "/fixture/project", native=True)
        guard.assert_called_once_with("codex", self.host.project, native=True)
        idle.assert_not_called()
        persist.assert_not_called()
        grant.assert_not_called()
        self.run.assert_not_called()

    def test_team_start_uses_verified_target_only_for_separate_volume(self):
        self.stub(spawn, "verify", return_value=self.host)
        self.stub(spawn, "Placement", return_value=self.place)
        self.stub(spawn, "launch_data", return_value={})
        self.stub(spawn, "inspect")
        check = self.stub(spawn, "image_preflight", side_effect=self.denied)
        store = self.stub(spawn, "store")
        close = self.stub(spawn.os, "close")
        for isolated, path in (("", None), ("1", "/fixture/project")):
            with patch.dict(spawn.os.environ, CCBOX_TEAM_ISOLATED=isolated, CCBOX_ORCA_LEAD_AGENTS="cursor"):
                with self.assertRaisesRegex(Refused, "confirm volume"):
                    cli.operate(self.state, "boss", ["start", "--agent", "cursor", "--request", "req",
                                "--spec", "synthetic", "--worktree", "identity:wt2:local:target"])
            check.assert_called_with("cursor", path, dispatch=True)
        self.assertEqual(self.state["starts"], {})
        self.assertEqual(close.call_count, 2)
        self.place.call.assert_not_called()
        store.assert_not_called()

    def test_recovery_preflight_uses_original_image_before_claim(self):
        case = cases.TestRecovery()
        self.addCleanup(case.doCleanups)
        case.setUp()
        guard = self.stub(dispatch, "image_preflight", side_effect=self.denied)
        self.stub(recovery.os, "close")
        for separate, path in ((False, None), (True, cases.PROJECT)):
            case.rec["separate"] = separate
            case.docker.side_effect = ["", cases.IMAGE]
            with self.assertRaisesRegex(Refused, "confirm volume"):
                recovery.recover(case.s, "old")
            guard.assert_called_with("codex", path, reference=cases.IMAGE)
            self.assertNotIn("claim", case.rec)
        case.launch.assert_not_called()
        case.commit.assert_not_called()

    def test_ticket_only_inherits_checked_id_and_missing_recovery_claim_is_refused(self):
        self.stub(spawn, "image_preflight", return_value=cases.IMAGE)
        store = self.stub(spawn, "store", return_value=MagicMock())
        self.stub(spawn, "commit")
        self.stub(spawn.os, "close")
        self.stub(spawn.uuid, "uuid4", return_value="synthetic")
        save = self.stub(spawn, "save", side_effect=Refused("stop after snapshot"))
        args = [self.state, self.boss, "boss/request", self.place, "codex", [],
                "worker", False, None, [], None, {}]
        with self.assertRaisesRegex(Refused, "恢复镜像未核实"):
            spawn.launch(*args)
        store.assert_not_called()
        self.place.call.assert_not_called()
        self.place.prior = []
        self.place.call.return_value = dict(terminal=dict(handle="new", worktreeId="tree",
                                   executionHostId="local", ptyId="p", incarnationId="i"))
        with self.assertRaisesRegex(Refused, "stop after snapshot"):
            spawn.launch(*args, delegation=(self.host, {}, {}))
        self.assertEqual(save.call_args.args[1]["env"]["CCBOX_IMAGE"], cases.IMAGE)
        self.assertEqual(save.call_args.args[1]["env"]["CCBOX_TEAM_DISPATCH"], "1")
        self.assertEqual(self.host.env["CCBOX_IMAGE"], "ccbox:latest")


if __name__ == "__main__":
    unittest.main()
