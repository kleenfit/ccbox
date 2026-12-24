"""In-memory engine, lifecycle and failure injection. No daemon or profiles."""
from contextlib import nullcontext, redirect_stdout, redirect_stderr
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import image as im
import image_layers
import image_ui

A, B, C = ("sha256:" + char * 64 for char in "abc")
TAG = "ccbox:latest"
ENGINE = ["desktop-linux", "fixture overlay2"]
CX = "ccbox-codex-home"
CUR = "2026.12.20-abc1234"
ALL = {k: [CUR if k == "cursor" else "1.1.0", "d"*64] for k in im.VOLUMES}


def row(iid):
    cfg = dict(Entrypoint=["/opt/ccbox/entrypoint.sh"], Labels={"ccbox.agents": " ".join(ALL)})
    return dict(Id=iid, Os="linux", Architecture="arm64", Config=cfg,
                RootFS={"Layers": ["base"] if iid == A else ["base", "new"]})


def upgraded(agent="codex"):
    changed = deepcopy(ALL)
    changed[agent] = ["2026.12.21-def4567" if agent == "cursor" else "1.2.0", "e"*64]
    return changed


class Check(unittest.TestCase):
    def setUp(self):
        self.layers = self.start(patch.object(image_layers, "verify_layers"))
        self.out = io.StringIO()
        printing = redirect_stdout(self.out)
        printing.__enter__()
        self.addCleanup(printing.__exit__, None, None, None)
        self.start(patch.object(im, "DEFAULT", TAG))
        self.start(patch.dict(os.environ, {"CCBOX_DRYRUN": ""}))
        self.docker = self.mock("docker", side_effect=AssertionError("unexpected docker"))
        self.start(patch.object(im.sources, "latest", side_effect=AssertionError("unexpected network")))
        self.run = self.start(patch.object(im.subprocess, "run", side_effect=AssertionError("process")))
        self.state = dict(engine=ENGINE, images={A: dict(versions=ALL, layers=["base"]),
                          B: dict(versions=upgraded(), base=A, agent="codex", layers=["base", "new"])},
                          pending=None, history=[], confirmed={})
        self.name = CX

    def start(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def mock(self, name, **options):
        return self.start(patch.object(im, name, **options))

    def test_versions(self):
        for name, text, result in [("claude", "2.1.354 (Claude Code)", "2.1.354"),
                                   ("codex", "codex-cli 0.179.0", "0.179.0"),
                                   ("agy", "agy v1.1.0", "1.1.0"), ("cursor", "v"+CUR, CUR)]:
            self.assertEqual(im.version(name, text), result)
        for text in ["", "1.0.0 1.1.0", "1.0", "1.2.3-beta.2"]:
            self.assertRaises(ValueError, im.version, "claude", text)
        self.assertEqual(im.classify("codex", "1.9.1", "1.10.0"), "可升级")
        self.assertEqual(im.classify("agy", "1.1.0", "1.1.0"), "已是最新")
        self.assertEqual(im.classify("cursor", CUR, CUR[:-1]+"5"), "同日不同构建")
        self.assertEqual(im.classify("claude", "3.0.0", None), "查询失败")
        self.assertEqual(im.classify("claude", "3.0.0", "2.9.9"), "比上游新")

    def test_reject_ambiguous_invocations(self):
        with redirect_stderr(io.StringIO()):
            for argv in [["build"], ["build", "--only", "codex", "--only=agy"],
                         ["build", "--on", "codex"], ["use", "tag", "--yes"],
                         ["confirm", "--agent", "unknown"]]:
                self.assertRaises(SystemExit, im.main, argv)
            for short in ["latest", "sha256:123", A[7:], A.upper()]:
                self.assertRaises(ValueError, im.main, ["use", short])
            with patch.dict(os.environ, {"CCBOX_DRYRUN": "1"}):
                self.assertRaises(ValueError, im.main, ["status"])
            with patch.object(im, "DEFAULT", "ccbox:candidate-1"):
                self.assertRaises(ValueError, im.main, ["use", B])

    def test_nondefault_management_tag_is_preserved(self):
        with patch.object(im, "DEFAULT", "ccbox:local-review"):
            self.assertEqual(im.manage("use"), "CCBOX_IMAGE=ccbox:local-review ccbox image use")

    def test_inspect(self):
        self.docker.side_effect = None
        self.docker.return_value = json.dumps([row(A)])
        self.assertEqual(im.inspect(A)["Id"], A)
        self.assertRaises(ValueError, im.inspect, B)
        for key, value in [("OnBuild", ["RUN false"]), ("Entrypoint", []),
                           ("Volumes", {"p": {}}), ("User", "dev")]:
            other = row(A)
            other["Config"][key] = value
            self.docker.return_value = json.dumps([other])
            self.assertRaises(ValueError, im.inspect, A)

    def test_disconnected_probe(self):
        self.docker.side_effect = None
        base = row(A)
        base["Config"]["Labels"]["ccbox.agents"] = "claude codex"
        data = dict(ALL, cursor=None, agy=None)
        self.docker.return_value = json.dumps(data)
        with patch.object(im.Path, "read_bytes", return_value=b"synthetic script"), \
             patch.object(im.Path, "is_file", return_value=True), \
             patch.object(im.Path, "is_symlink", return_value=False):
            self.assertEqual(set(im.probe(base, True)), {"claude", "codex"})
            command = self.docker.call_args.args
            self.assertTrue({"-i", "--read-only", "--network=none", "--user=dev", A} <= set(command))
            self.assertNotIn("--mount", command)
            self.assertEqual(self.docker.call_args.kwargs["data"], b"synthetic script")
            self.docker.return_value = json.dumps(dict(data, claude="error"))
            self.assertIsNone(im.probe(base)["claude"])
            self.assertRaises(ValueError, im.probe, base, True)

    def test_candidate_tampering(self):
        for key, value in [("Architecture", "amd64"), ("Id", A), ("RootFS", {"Layers": ["x", "y"]}),
                           ("Config", dict(row(A)["Config"], Env=["X=Y"]))]:
            candidate = row(B)
            candidate[key] = value
            self.assertRaises(ValueError, im.verify_candidate, row(A), candidate,
                              ALL, upgraded(), {"codex": "1.2.0"})
        for bad in [dict(upgraded(), claude=["1.1.0", "f"*64]), ALL, {"codex": upgraded()["codex"]}]:
            self.assertRaises(ValueError, im.verify_candidate, row(A), row(B),
                              ALL, bad, {"codex": "1.2.0"})

    def test_project_volumes(self):
        name = im.isolated_name("codex", Path("/p/My JOB"))
        self.assertRegex(name, "^ccbox-codex-home-my-job-[0-9a-f]{6}$")
        self.assertNotEqual(name, im.isolated_name("codex", Path("/other/My JOB")))
        self.assertIn("-proj-", im.isolated_name("agy", Path("/p/测试")))
        self.docker.side_effect = None
        self.docker.return_value = "\n".join([CX, name, CX+"-bad", "ccbox-home"])
        self.assertEqual(im.tracked_volumes("codex"), [CX, name])
        self.mock("volume_key", return_value="key")
        self.state["confirmed"] = {CX: [B, "key"]}
        self.assertEqual(im.pending_volumes(self.state, B, "codex"), [name])

    def test_volume_identity_includes_mount_and_rejects_bind(self):
        self.docker.side_effect = None
        self.docker.return_value = CX + "|local|t1|/data/vol|null"
        first = im.volume_key(CX)
        self.docker.return_value = CX + "|local|t1|/other/vol|{}"
        self.assertNotEqual(first, im.volume_key(CX))
        self.docker.return_value = CX + '|local|t1|/data/vol|{"o":"bind"}'
        self.assertRaises(ValueError, im.volume_key, CX)

    def test_no_silent_approval(self):
        with patch.object(im.sys, "stdin", Mock(isatty=lambda: False)):
            self.assertRaises(ValueError, im.switch, B)
        self.mock("interactive")
        with patch("builtins.input", return_value="y"):
            self.assertRaises(ValueError, im.ask, "target", B[7:19])

    def test_trial_is_anonymous_and_strict(self):
        self.docker.side_effect = None
        self.docker.return_value = "ccbox-net bridge"
        self.run.side_effect = None
        self.run.return_value = SimpleNamespace(returncode=0)
        self.mock("interactive")
        self.mock("state_dir", return_value=None)
        self.mock("load", return_value=self.state)
        self.mock("inspect", return_value=row(B))
        self.mock("probe", return_value=upgraded())
        im.main(["try", B, "--agent", "codex"])
        argv = self.run.call_args.args[0]
        self.assertIn("type=volume,target=/home/dev/.codex", argv)
        self.assertIn("CCBOX_NET=strict", argv)
        self.assertIn("--rm", argv)
        self.assertFalse(any(t in str(argv) for t in ("source=", "type=bind", CX, "bypass", "docker.sock")))
        self.assertEqual(argv[-2:], [B, "codex"])
        self.assertRaises(ValueError, im.main, ["try", B, "--agent", "claude"])
        self.run.return_value.returncode = 1
        self.assertRaises(ValueError, im.run_client, B, "codex", CX)

    def simulate(self):
        self.active = A
        self.snapshots = []
        self.versions = {A: ALL, B: upgraded()}
        self.mock("engine", return_value=ENGINE)
        self.mock("locked", side_effect=lambda: nullcontext((None, self.state)))
        self.mock("inspect", side_effect=lambda ref: row(self.active if ref == TAG else
                  B if ref.startswith(("ccbox:candidate-", "ccbox:checking-")) else A if ref.startswith("ccbox:base-") else ref))
        self.probe = self.mock("probe", side_effect=lambda item, *a: self.versions[item["Id"]])
        self.save = self.mock("save", side_effect=lambda _, s: self.snapshots.append(deepcopy(s)))
        self.mock("interactive")
        self.ask = self.mock("ask")
        self.refs = self.mock("recovery_refs", side_effect=lambda: nullcontext([]))
        self.running = self.mock("containers", return_value=[])
        self.volumes = self.mock("tracked_volumes", return_value=[CX])
        def apply(iid, name):
            if name == TAG:
                self.active = iid
        self.pin = self.mock("pin", side_effect=apply)

    def test_four_independent_candidates(self):
        self.simulate()
        self.docker.side_effect = None
        self.docker.return_value = "builder digest is not necessarily an image ID"
        recipe = self.start(patch.object(im.sources, "dockerfile", return_value="FROM fixture\n"))
        for agent in ALL:
            self.versions[B] = upgraded(agent)
            wanted = self.versions[B][agent][0]
            im.main(["build", "--only", agent, "--version", wanted, "--candidate-only"])
            self.layers.assert_called_with(B, ["new"], im.sources.ROOTS[agent])
            self.assertEqual(recipe.call_args.args[:3], (agent, "arm64", wanted))
            self.assertEqual(self.snapshots[-1]["images"][B]["agent"], agent)
            self.assertEqual(self.active, A)
            self.assertFalse(self.state["history"])
            self.assertNotIn(TAG, self.pin.call_args.args)
            build = self.docker.call_args_list[-3]
            self.assertIn("--pull=false", build.args)
            self.assertIn("--load", build.args)
            self.assertNotIn(TAG, build.args)
            self.assertEqual(build.args[-1], "-")
            self.assertEqual(build.kwargs["data"], b"FROM fixture\n")
            self.assertEqual(self.docker.call_args.args[:3], ("image", "rm", "--no-prune"))
            self.assertTrue(self.docker.call_args.args[-1].startswith("ccbox:base-"))
        self.ask.assert_not_called()

    def test_batch_selection_validation(self):
        with redirect_stderr(io.StringIO()):
            for options in [["--all", "--only", "codex"], ["--all", "--all"], ["--all=true"],
                            *[["--only", v] for v in ["", "agy,", "agy,,codex", "claude,other", "agy,agy"]]]:
                self.assertRaises(SystemExit, im.main, ["build", *options])
        for options in [["--all"], ["--only", "codex,claude"]]:
            for flag in ["--version", "--sha256", "--agy-build"]:
                self.assertRaises(ValueError, im.main, ["build", *options, flag, "1.2.0"])
        self.docker.assert_not_called()
        im.sources.latest.assert_not_called()

    def test_all_installed_only_and_no_change(self):
        self.simulate()
        base = row(A)
        base["Config"]["Labels"]["ccbox.agents"] = "codex claude"
        im.inspect.side_effect = lambda ref: base
        self.versions[A] = {k: ALL[k] for k in ("claude", "codex")}
        im.sources.latest.side_effect = lambda a, arch: self.versions[A][a][0]
        self.assertRaises(ValueError, im.main, ["build", "--only", "codex,agy"])
        im.sources.latest.assert_not_called()
        im.main(["build", "--all"])
        self.assertEqual([c.args[0] for c in im.sources.latest.call_args_list], ["claude", "codex"])
        self.pin.assert_not_called()
        self.save.assert_not_called()
        self.docker.assert_not_called()

    def batch(self):
        self.simulate()
        del self.state["images"][B]
        self.versions[B] = dict(upgraded(), claude=upgraded("claude")["claude"])
        def inspect_batch(ref):
            item = row(self.active if ref == TAG else A if ref == A or ref.startswith("ccbox:base-") else B)
            if item["Id"] == B:
                item["RootFS"]["Layers"].append("new2")
            return item
        im.inspect.side_effect = inspect_batch
        self.docker.side_effect = None
        im.sources.latest.side_effect = lambda a, arch: self.versions[B][a][0]
        return self.start(patch.object(image_layers, "verify_batch_layers"))

    def test_one_batch_one_candidate_switch_and_rollback(self):
        layers = self.batch()
        im.main(["build", "--only", "codex,agy,claude", "--candidate-only"])
        builds = [c for c in self.docker.call_args_list if c.args[0] == "build"]
        self.assertEqual(len(builds), 1)
        layers.assert_called_once_with(B, ["new", "new2"], [im.sources.ROOTS[k] for k in ("codex", "claude")])
        self.assertEqual(self.state["images"][B]["agent"], "codex,claude")
        self.assertEqual(self.active, A)
        self.assertEqual(self.out.getvalue().count("ccbox image use"), 1)
        self.assertIn("ccbox image try --agent codex", self.out.getvalue())
        self.assertRaises(ValueError, im.gate_state, self.state, B, "codex", CX, False)
        self.mock("state_dir", return_value=None)
        self.mock("load", return_value=self.state)
        run = self.mock("run_client")
        for name in ["codex", "claude"]:
            im.main(["try", B, "--agent", name])
            run.assert_called_with(B, name)
        self.assertRaises(ValueError, im.main, ["try", B, "--agent", "agy"])
        self.state["confirmed"] = {CX: [A, "key"], "ccbox-home": [A, "claude"],
                                   "ccbox-agy-home": [A, "agy"]}
        im.switch(B)
        self.assertEqual(self.active, B)
        self.ask.assert_called_once()
        self.assertEqual(self.state["required"], ["claude", "codex"])
        self.assertEqual(self.state["confirmed"], {"ccbox-agy-home": [B, "agy"]})
        im.switch(A)
        self.assertEqual(self.active, A)
        self.assertEqual(self.state["confirmed"], {"ccbox-agy-home": [A, "agy"]})

    def test_interactive_build_activates_after_cleanup_only(self):
        original = deepcopy(self.state)
        for options in (["--all"], ["--only", "claude,codex"]):
            with self.subTest(options=options):
                self.state = deepcopy(original)
                self.batch()
                self.docker.reset_mock()
                with patch.object(im.sys, "stdin", Mock(isatty=lambda: True)), \
                        patch.object(self.out, "isatty", return_value=True):
                    im.main(["build", *options])
                self.assertEqual(self.active, B)
                self.ask.assert_not_called()
                self.assertEqual(self.state["required"], ["claude", "codex"])
                self.assertFalse(self.state["confirmed"])
                self.assertEqual(len(self.state["history"]), 1)
                self.assertEqual(self.state["history"][0]["old"], A)
                self.assertIsNone(self.state["pending"])
                self.assertIn("rollback", self.state["images"][A])
                self.assertNotIn("sha256:", self.out.getvalue())
                self.assertTrue(self.docker.call_args.args[-1].startswith("ccbox:base-"))
                self.assertEqual(sum(c.args == (B, TAG) for c in self.pin.call_args_list), 1)

    def test_noninteractive_and_candidate_only_do_not_switch(self):
        self.batch()
        for istty, flags in [(False, []), (True, ["--candidate-only"])]:
            with patch.object(im.sys, "stdin", Mock(isatty=lambda: istty)), \
                    patch.object(self.out, "isatty", return_value=istty):
                im.main(["build", "--all", *flags])
            self.assertEqual(self.active, A)
            self.assertIn(B, self.state["images"])
            self.assertFalse(self.state["history"])

    def test_update_keys_and_disabled_items(self):
        rows = {"claude": ("1", "2", "可升级"), "codex": ("2", "2", "已是最新"),
                "agy": ("1", "2", "可升级"), "cursor": ("1", "-", "查询失败")}
        screen = image_ui.Picker(rows, {frozenset(("claude", "agy")): B}, True)
        self.assertIn("复用", screen.draw(80, 24, TAG, "", False))
        self.assertEqual(screen.selected, {"claude", "agy"})
        screen.press("down")
        screen.press(" ")
        self.assertEqual(screen.selected, {"claude"})
        self.assertNotIn("复用", screen.draw(80, 24, TAG, "", False))
        screen.press("A")
        screen.press("a")
        self.assertFalse(screen.selected)
        self.assertIsNone(screen.press("\r"))
        screen.press("up")
        screen.press(" ")
        self.assertEqual(screen.press("\r"), "apply")
        self.assertEqual(screen.press("r"), "rollback")
        self.assertEqual(screen.press("\x1b"), "cancel")
        self.assertIn("放大", screen.draw(34, 8, TAG, "", False))

    def test_update_matches_only_exact_previously_verified_batch(self):
        self.batch()
        im.main(["build", "--all", "--candidate-only"])
        self.pin.reset_mock()
        self.docker.reset_mock()
        with patch.object(image_ui, "choose", return_value=("apply", ("claude", "codex"))) as choose:
            im.main(["update"])
        self.assertEqual(choose.call_args.args[1], {frozenset(("claude", "codex")): B})
        self.docker.assert_not_called()
        self.ask.assert_not_called()
        self.assertEqual(self.active, B)
        self.assertEqual(self.state["required"], ["claude", "codex"])
        im.main(["rollback"])
        self.assertEqual(self.active, A)
        self.ask.assert_called_once()
        self.assertEqual(self.ask.call_args.args[-1], "y")

    def test_update_cancel_and_partial_selection(self):
        self.batch()
        im.main(["build", "--all", "--candidate-only"])
        self.save.reset_mock()
        self.pin.reset_mock()
        with patch.object(image_ui, "choose", return_value=("cancel", ())):
            im.main(["update"])
        with patch.object(image_ui, "choose", return_value=("apply", ("codex",))), \
                patch.object(im, "construct") as construct:
            im.main(["update"])
            self.assertEqual(construct.call_args.args[3:], ({"codex": "1.2.0"}, True))
        self.save.assert_not_called()
        self.pin.assert_not_called()

    def test_update_no_cached_candidate_on_version_or_metadata_mismatch(self):
        self.simulate()
        self.state["images"][B]["tag"] = "ccbox:candidate-one"
        rows = {"codex": "1.3.0"}
        self.assertFalse(im.cached_choices(self.state, row(A), ALL, rows))
        rows["codex"] = "1.2.0"
        self.state["images"][C] = dict(self.state["images"][B], tag="ccbox:candidate-two")
        im.inspect.side_effect = lambda ref: row(B if ref.endswith("one") else C)
        self.assertFalse(im.cached_choices(self.state, row(A), ALL, rows))
        im.inspect.side_effect = RuntimeError("tag removed")
        self.assertFalse(im.cached_choices(self.state, row(A), ALL, rows))
        im.inspect.side_effect = lambda ref: row(C)
        self.assertRaises(ValueError, im.cached_choices, self.state, row(A), ALL, rows)

    def test_interactive_command_reuses_exact_build(self):
        self.batch()
        im.main(["build", "--only", "claude,codex", "--candidate-only"])
        self.docker.reset_mock()
        with patch.object(im.sys, "stdin", Mock(isatty=lambda: True)), \
                patch.object(self.out, "isatty", return_value=True):
            im.main(["build", "--all"])
        self.docker.assert_not_called()
        self.ask.assert_not_called()
        self.assertEqual(self.active, B)

    def test_interactive_command_does_not_reuse_larger_batch(self):
        self.batch()
        im.main(["build", "--all", "--candidate-only"])
        self.versions[C] = upgraded()
        original = im.inspect.side_effect
        def another(ref):
            return row(C) if ref == C or ref.startswith("ccbox:checking-") or ref == TAG and self.active == C else original(ref)
        im.inspect.side_effect = another
        with patch.object(image_ui, "choose", return_value=("apply", ("codex",))), \
                patch.object(im, "activate") as activate:
            im.main(["update"])
        self.assertEqual(activate.call_args.args[2], C)
        self.assertEqual(self.state["images"][C]["agent"], "codex")
        self.assertEqual(self.state["images"][C]["versions"]["claude"], ALL["claude"])


    def test_activation_rejects_drift_without_retag(self):
        self.simulate()
        self.state["images"][B]["tag"] = "ccbox:candidate-x"
        original = deepcopy(self.state)
        for change in [dict(pending=[A, B]), dict(history=[dict(old=C, new=A)]),
                       dict(engine=["new", "other"]), dict(images={A: self.state["images"][A]})]:
            self.state = dict(original, **change)
            self.assertRaises(ValueError, im.switch, B, prepared=(A, original))
        self.state = deepcopy(original)
        self.state["images"][B]["tag"] = "ccbox:candidate-other"
        self.assertRaises(ValueError, im.switch, B, prepared=(A, original))
        self.state = deepcopy(original)
        self.active = C
        self.assertRaises(ValueError, im.switch, B, prepared=(A, original))
        self.active = A
        im.inspect.side_effect = lambda ref: row(A)
        self.assertRaises(ValueError, im.switch, B, prepared=(A, original))
        self.pin.assert_not_called()
        self.save.assert_not_called()

    def test_use_without_digest_and_cancel_default(self):
        self.simulate()
        self.mock("state_dir", return_value=None)
        self.mock("load", return_value=self.state)
        run = self.mock("run_client")
        im.main(["try", "--agent", "codex"])
        run.assert_called_once_with(B, "codex")
        im.main(["use"])
        self.assertEqual(self.active, B)
        self.ask.assert_called_once()
        self.assertEqual(self.ask.call_args.args[-1], "y")
        self.assertRaises(ValueError, im.main, ["use"])

    def test_multiple_candidates_require_explicit_choice(self):
        self.simulate()
        self.state["images"][C] = dict(self.state["images"][B], versions=upgraded("claude"), agent="claude")
        with patch("builtins.input", return_value=""):
            self.assertRaises(ValueError, im.main, ["use"])
        self.pin.assert_not_called()
        with patch("builtins.input", return_value="1"):
            im.main(["use"])
        self.assertEqual(self.active, B)

    def test_batch_unavailable_or_ambiguous_stops_before_build(self):
        self.simulate()
        im.sources.latest.side_effect = ["1.2.0", RuntimeError("no release")]
        self.assertRaises(RuntimeError, im.main, ["build", "--only", "claude,codex"])
        for version in ["1.0.0", CUR[:-1]+"5"]:
            im.sources.latest.side_effect = ["1.2.0", version]
            self.assertRaises(ValueError, im.main, ["build", "--only",
                              "claude,codex" if version == "1.0.0" else "claude,cursor"])
        self.pin.assert_not_called()
        self.save.assert_not_called()

    def test_no_partial_candidate_on_batch_failure(self):
        layers = self.batch()
        layers.side_effect = ValueError("unexpected layer")
        self.assertRaises(ValueError, im.main, ["build", "--all"])
        layers.assert_called_once()
        self.assertEqual(self.probe.call_count, 1)
        layers.side_effect = None
        latest = deepcopy(self.versions[B])
        im.sources.latest.side_effect = lambda a, arch: latest[a][0]
        for bad in [upgraded(), dict(latest, agy=["1.1.0", "0"*64])]:
            self.versions[B] = bad
            self.assertRaises(ValueError, im.main, ["build", "--all"])
        self.assertNotIn(B, self.state["images"])
        self.assertEqual(self.active, A)
        self.save.assert_not_called()

    def test_all_only_one_outdated(self):
        self.simulate()
        self.docker.side_effect = None
        im.sources.latest.side_effect = lambda a, arch: self.versions[B][a][0]
        im.main(["build", "--all"])
        self.layers.assert_called_once_with(B, ["new"], im.sources.ROOTS["codex"])
        self.assertEqual(self.state["images"][B]["agent"], "codex")

    def test_unexpected_layer_never_executes_candidate(self):
        self.simulate()
        self.docker.side_effect = None
        self.layers.side_effect = ValueError("unexpected layer")
        self.assertRaises(ValueError, im.main, ["build", "--only", "codex", "--version", "1.2.0"])
        self.assertEqual(self.probe.call_count, 1)
        self.assertEqual(self.probe.call_args.args[0]["Id"], A)
        self.save.assert_not_called()
        self.assertEqual(self.active, A)
        self.assertEqual(self.pin.call_count, 1)

    def test_never_implicitly_downgrade(self):
        self.simulate()
        im.sources.latest.side_effect = None
        im.sources.latest.return_value = "1.0.9"
        self.assertRaises(ValueError, im.main, ["build", "--only", "codex"])
        self.pin.assert_not_called()

    def test_no_change_no_build_and_failed_build(self):
        self.simulate()
        im.main(["build", "--only", "codex", "--version", "1.1.0"])
        self.assertRaises(ValueError, im.main, ["build", "--only", "codex", "--version", ""])
        self.pin.assert_not_called()
        self.docker.side_effect = [RuntimeError("offline"), ""]
        self.assertRaises(RuntimeError, im.main, ["build", "--only", "codex", "--version", "1.2.0"])
        self.assertEqual(self.active, A)
        self.save.assert_not_called()

    def test_status_separates_failures(self):
        self.simulate()
        self.mock("load", return_value=self.state)
        self.mock("state_dir", return_value=None)
        self.versions[A] = dict(codex=ALL["codex"], claude=ALL["claude"], agy=None)
        self.running.return_value = [("f"*64, B, "running", True)]
        self.refs.side_effect = lambda: nullcontext([(A, "e"*32, True)])
        im.main(["status", "--offline"])
        im.sources.latest.assert_not_called()
        def latest(k, _):
            if k == "codex":
                raise RuntimeError("failed")
            return ALL[k][0]
        im.sources.latest.side_effect = latest
        im.main(["status"])
        for text in ["已是最新", "未安装", "核验失败", "查询失败", "离线", "serve", A, B, "lead recover"]:
            self.assertIn(text, self.out.getvalue())

    def test_rollback_and_volume_proof(self):
        self.simulate()
        self.state["confirmed"] = {CX: [A, "key"], CX+"-x-abcdef": [A, "other"],
                                   "ccbox-home": [A, "claude"]}
        im.switch(B)
        self.assertEqual(self.active, B)
        self.assertEqual(self.snapshots[0]["pending"], [A, B])
        self.assertIsNone(self.state["pending"])
        self.assertEqual(self.state["confirmed"], {"ccbox-home": [B, "claude"]})
        self.assertEqual(self.state["required"], ["codex"])
        self.assertEqual(self.ask.call_args.args[-1], "y")
        im.switch(A)
        self.assertEqual(self.active, A)
        self.assertEqual(self.state["history"][-1]["old"], B)

    def test_interrupted_after_retag_can_finish_or_revert(self):
        for choice in (A, B):
            self.simulate()
            def interrupted(folder, state):
                if state["pending"]:
                    self.snapshots.append(deepcopy(state))
                else:
                    raise OSError("power loss")
            self.save.side_effect = interrupted
            self.assertRaises(OSError, im.switch, B)
            self.assertEqual(self.active, B)
            self.state = self.snapshots[-1]
            self.assertRaises(ValueError, im.gate_state, self.state, B, "codex", CX, False)
            self.state["images"][C] = dict(versions=ALL)
            self.assertRaises(ValueError, im.transition, self.state, B, C)
            self.save.side_effect = None
            im.switch(choice)
            self.assertEqual(self.active, choice)
            self.assertIsNone(self.state["pending"])

    def test_fail_before_switch(self):
        self.simulate()
        self.ask.side_effect = ValueError("cancel")
        self.assertRaises(ValueError, im.switch, B)
        self.ask.side_effect = None
        self.running.side_effect = [[], [("c", B, "running", True)]]
        self.assertRaises(ValueError, im.switch, B)
        self.running.side_effect = None
        self.volumes.side_effect = [[CX], []]
        self.assertRaises(ValueError, im.switch, B)
        self.volumes.side_effect = None
        self.versions[B] = ALL
        self.assertRaises(ValueError, im.switch, B)
        self.versions[B] = upgraded()
        im.engine.return_value = ["changed", "other driver"]
        self.assertRaises(ValueError, im.switch, B)
        self.pin.assert_not_called()
        self.save.assert_not_called()

    def test_unresolved_isolated_target_cannot_use_shared_proof(self):
        self.simulate()
        im.switch(B)
        self.mock("volume_key", return_value="key")
        self.state["confirmed"] = {CX: [B, "key"]}
        im.gate_state(self.state, B, "codex", CX, True)
        im.gate_state(self.state, B, "claude", None, True)
        with self.assertRaisesRegex(ValueError, "目标目录"):
            im.gate_state(self.state, B, "codex", None, True)
        name = im.isolated_name("codex", Path("/p/demo"))
        self.state["confirmed"] = {name: [B, "key"]}
        im.gate_state(self.state, B, "codex", name, True)
        self.assertRaises(ValueError, im.gate_state, self.state, B, "codex", CX, True)

    def test_orca_hand_launch_needs_no_volume_approval_and_does_not_grant_one(self):
        state = dict(self.state, history=[dict(old=A, new=B)], required=list(ALL))
        for agent, (shared, _) in im.VOLUMES.items():
            for name in (shared, shared+"-project-123456"):
                im.gate_state(state, B, agent, name, True, foreground=True)
                with self.assertRaisesRegex(ValueError, "image confirm"):
                    im.gate_state(state, B, agent, name, True)
                self.assertRaises(ValueError, im.gate_state, state, A, agent, name, False, foreground=True)
        self.assertEqual(state["confirmed"], {})
        self.assertRaises(ValueError, im.gate_state, state, A, "codex", CX, True, foreground=True)
        self.assertRaises(ValueError, im.gate_state, dict(state, pending=[B,C]), B,
                          "codex", CX, True, foreground=True)
        self.assertRaises(ValueError, im.gate_state, self.state, B, "codex", CX, True, foreground=True)

    def test_orca_button_vs_dispatched_terminal_and_tickets(self):
        import lead_sessions as sessions
        tab = dict(handle="term_main", connected=True, orphaned=False, executionHostId="local",
                   worktreePath="/fixture", worktreeId="repo::/fixture", ptyId="p", incarnationId="i")
        args = ["check-volume", "claude", "ccbox-home", "--native", "--orca-tty"]
        gate = self.mock("gated_image", return_value=B)
        with patch.dict(os.environ, ORCA_TERMINAL_HANDLE="term_main", CCBOX_TEAM_BOOT=""), \
             patch.object(im.sys, "stdin", Mock(isatty=Mock(return_value=True))) as stdin, \
             patch.object(sessions, "_query", return_value=("r", {"terminal":tab})), \
             patch.object(sessions.db, "Local") as local:
            lookup = local.return_value.native
            lookup.return_value = None
            im.main(args)
            self.assertEqual(self.out.getvalue().strip(), "foreground:"+B)
            gate.assert_called_with("claude", "ccbox-home", TAG, launch=True, foreground=True, dispatch=False)
            lookup.return_value = dict(dispatch="worker")
            im.main(args)
            gate.assert_called_with("claude", "ccbox-home", TAG, launch=True, foreground=False, dispatch=True)
            lookup.side_effect = sessions.Refused("incomplete")
            with self.assertRaisesRegex(ValueError, "终端派发归属"):
                im.main(args)
            self.assertEqual(gate.call_count, 2)
            lookup.reset_mock()
            with patch.dict(os.environ, CCBOX_TEAM_BOOT="ticket"):
                self.assertFalse(im.orca_foreground())
            im.main(args[:-1])
            self.assertFalse(gate.call_args.kwargs["foreground"])
            self.assertFalse(gate.call_args.kwargs["dispatch"])
            stdin.isatty.return_value = False
            im.main(args)
            self.assertFalse(gate.call_args.kwargs["foreground"])
            self.assertFalse(gate.call_args.kwargs["dispatch"])
            lookup.assert_not_called()

    def dispatch_fixture(self):
        book = im.read_book(None, ENGINE)
        book["tags"][TAG] = dict(history=[dict(old=A, new=B)], pending=None,
                                 images=self.state["images"], required=list(ALL))
        self.mock("state_dir", return_value=Path("/mock"))
        self.start(patch.object(im.os, "open", return_value=123))
        self.start(patch.object(im.os, "close"))
        self.start(patch.object(im.fcntl, "flock"))
        self.start(patch.dict(os.environ, CCBOX_TEAM_ISOLATED="", CCBOX_IMAGE=TAG))
        self.mock("engine", return_value=ENGINE)
        self.mock("inspect", return_value=row(B))
        self.mock("read_book", side_effect=lambda *args: deepcopy(book))
        self.mock("write_book", side_effect=lambda folder, x: book.update(deepcopy(x)))
        key = self.mock("volume_key", return_value="key")
        return book, key

    def test_dispatch_after_update_works_without_approving_recovery_or_services(self):
        book, key = self.dispatch_fixture()
        for agent in ALL:
            for project in (None, "/p/pool"):
                with patch.dict(os.environ, CCBOX_TEAM_ISOLATED="1" if project else ""):
                    self.assertEqual(im.preflight(agent, project, native=True), B)
                self.assertEqual(im.preflight(agent, project, dispatch=True), B)
                self.assertRaisesRegex(ValueError, "image confirm", im.preflight, agent, project, B)
        self.assertEqual(len(book["dispatchKeys"]), 2 * len(ALL))
        args = ["check-volume", "claude", "ccbox-home"]
        self.mock("orca_foreground", return_value=False)
        im.main(args + ["--native", "--orca-tty"])
        with patch.dict(os.environ, CCBOX_TEAM_DISPATCH="1", CCBOX_TEAM_BOOT="ticket",
                        ORCA_TERMINAL_HANDLE="term"), patch.object(im.sys, "stdin", Mock()) as stdin:
            stdin.isatty.return_value = True
            im.main(args)
            stdin.isatty.return_value = False
            self.assertRaisesRegex(ValueError, "image confirm", im.main, args)
            stdin.isatty.return_value = True
            with patch.dict(os.environ, CCBOX_TEAM_DISPATCH=""):
                self.assertRaisesRegex(ValueError, "image confirm", im.main, args)
        self.assertEqual(book["confirmed"], {})
        self.assertEqual(book["native"], {})
        key.return_value = "replacement"
        self.assertRaisesRegex(ValueError, "卷已更换", im.preflight, "claude", native=True)
        self.assertRaisesRegex(ValueError, "卷已更换", im.main, args + ["--native", "--orca-tty"])

    def test_dispatch_rejects_changed_volume_stale_tag_and_wrong_profile(self):
        book, key = self.dispatch_fixture()
        key.side_effect = ["first", "second"]
        self.assertRaisesRegex(ValueError, "首次核对", im.preflight, "codex", native=True)
        self.assertNotIn("dispatchKeys", book)
        key.side_effect = None
        self.assertRaises(ValueError, im.gated_image, "claude", CX, TAG, dispatch=True)
        with patch.object(im, "inspect", side_effect=lambda ref: row(A if ref == TAG else B)):
            self.assertRaises(ValueError, im.preflight, "codex", reference=B, dispatch=True)
            self.assertRaises(ValueError, im.preflight, "codex", native=True)
        book["tags"][TAG]["pending"] = [A, B]
        self.assertRaises(ValueError, im.preflight, "codex", native=True)
        self.assertNotIn("dispatchKeys", book)

    def test_concurrent_first_dispatch_merges_only_new_volume_keys(self):
        book, _ = self.dispatch_fixture()
        snapshot = deepcopy(book)
        book["dispatchKeys"] = {"ccbox-home": "other"}
        with patch.object(im.fcntl, "flock", side_effect=[None, BlockingIOError(), None]), \
             patch.object(im.time, "sleep") as pause:
            im.dispatch_profile(Path("/mock"), 123, ENGINE, snapshot, CX)
        pause.assert_called_once()
        self.assertEqual(book["dispatchKeys"], {"ccbox-home": "other", CX: "key"})
        book["tags"][TAG]["pending"] = [B, C]
        self.assertRaises(ValueError, im.dispatch_profile, Path("/mock"), 123, ENGINE, snapshot, CX)

    def test_dispatch_preserves_identity_when_old_approval_expires(self):
        book, key = self.dispatch_fixture()
        book["confirmed"][CX] = [A, "previous"]
        state = im.tag_state(deepcopy(book), TAG, ENGINE)
        state["confirmed"].clear()
        im.update_book(book, TAG, state)
        self.assertRaisesRegex(ValueError, "卷已更换", im.preflight, "codex", dispatch=True)
        state["confirmed"][CX] = [B, "key"]
        im.update_book(book, TAG, state)
        self.assertEqual(im.preflight("codex", dispatch=True), B)

    def test_orca_late_dispatch_denied_before_registration(self):
        import org_state as db
        from worktree_host import Refused
        row = dict(pid=os.getppid(), term="term_main", native=True)
        with patch.dict(os.environ, ORCA_TERMINAL_HANDLE="term_main", CCBOX_ORCA_FOREGROUND="1"), \
             patch.object(db, "identity", return_value=row), patch.object(db, "locked") as locked:
            with self.assertRaisesRegex(Refused, "终端已绑定派发"):
                db.join("priv", "runtime", "instance", "tree", "")
            locked.assert_not_called()

    def test_alias_and_volume_recreation(self):
        self.simulate()
        self.assertRaises(ValueError, im.gate_state, self.state, B, "codex", CX, False)
        im.switch(B)
        key = self.mock("volume_key", return_value="original")
        for selected in (False, True):
            self.assertRaises(ValueError, im.gate_state, self.state, B, "codex", CX, selected)
        self.state["confirmed"][CX] = [B, "original"]
        im.gate_state(self.state, B, "codex", CX, False)
        self.assertRaises(ValueError, im.gate_state, self.state, B, "codex", CX+"-p-123456", True)
        self.assertRaises(ValueError, im.gate_state, self.state, A, "codex", CX, True)
        key.return_value = "recreated"
        self.assertRaises(ValueError, im.gate_state, self.state, B, "codex", CX, False)

    def test_confirm_idle_and_unchanged_only(self):
        self.simulate()
        im.switch(B)
        proof = self.mock("volume_key", return_value="key")
        client = self.mock("run_client")
        self.docker.side_effect = None
        self.docker.return_value = "f"*64
        command = ["confirm", "--agent", "codex"]
        self.assertRaises(ValueError, im.main, command)
        client.assert_not_called()
        self.docker.return_value = ""
        proof.side_effect = ["key", "key", "replaced"]
        self.assertRaises(ValueError, im.main, command)
        self.assertFalse(self.state["confirmed"])
        proof.side_effect = None
        im.main(command)
        self.assertEqual(self.state["confirmed"], {CX: [B, "key"]})
        with patch.object(Path, "cwd", return_value=Path("/p/demo")):
            im.main(command+["--isolated"])
        self.assertEqual(len(self.state["confirmed"]), 2)
        self.assertIn("ccbox-codex-home-demo-", client.call_args.args[-1])

    def test_historical_id_needs_its_own_volume_proof(self):
        self.simulate()
        im.switch(B)
        self.mock("volume_key", return_value="same")
        client = self.mock("run_client")
        self.mock("idle_volume")
        self.assertRaises(ValueError, im.gate_state, self.state, A, "codex", CX, False)
        im.main(["confirm", "--agent", "codex", "--image", A])
        client.assert_called_once_with(A, "codex", CX)
        self.assertEqual(self.active, B)
        im.gate_state(self.state, A, "codex", CX, False)
        self.assertRaises(ValueError, im.gate_state, self.state, A, "codex", CX+"-p-123456", False)
        self.assertRaises(ValueError, im.gate_state, self.state, B, "codex", CX, False)
        im.main(["confirm", "--agent", "codex"])
        im.gate_state(self.state, B, "codex", CX, False)
        self.assertRaises(ValueError, im.gate_state, self.state, A, "codex", CX, False)
        self.assertRaises(ValueError, im.main, ["confirm", "--agent", "codex", "--image", C])
        self.assertEqual(client.call_count, 2)
        client.side_effect = ValueError("client stopped")
        self.assertRaises(ValueError, im.main, ["confirm", "--agent", "codex", "--image", A])
        self.assertNotIn(CX, self.snapshots[-1]["confirmed"])
        self.assertRaises(ValueError, im.gate_state, self.state, B, "codex", CX, False)

    def test_unregistered_release_and_recovery_image(self):
        self.simulate()
        im.switch(B)
        self.assertRaises(ValueError, im.known_release, [self.state], C, "codex")
        im.known_release([self.state], A, "codex")
        im.known_release([self.state], B, "codex")
        im.known_release([self.state], C, "claude")

    def test_preflight_agent_mapping_and_no_state(self):
        self.mock("state_dir", return_value=None)
        self.assertEqual(im.preflight("antigravity", reference=B), B)
        self.assertRaises(ValueError, im.preflight, "bogus")
        gate = self.mock("gated_image", return_value=B)
        self.assertEqual(im.preflight("antigravity", "/p/proj", B), B)
        self.assertEqual(gate.call_args.args, ("agy", im.isolated_name("agy", Path("/p/proj")), B))
        gate.side_effect = OSError("error")
        self.assertRaises(ValueError, im.preflight, "codex")

    def test_layer_drift_rejects_trial_and_switch(self):
        self.simulate()
        self.mock("state_dir", return_value=None)
        self.mock("load", return_value=self.state)
        self.state["images"][B]["layers"] = ["other"]
        self.assertRaises(ValueError, im.switch, B)
        self.assertRaises(ValueError, im.main, ["try", B, "--agent", "codex"])
        self.pin.assert_not_called()

    def test_registry_tracks_unresolved_and_active_references(self):
        def entry(**changes):
            rec = dict(source="container", verified=True, image=A, exitCode=1)
            rec.update(changes)
            return dict(status="lost", agent="claude", recovery=rec)
        sessions = {"1"*32: entry(), "2"*32: entry(exitCode=0), "3"*32: entry(handedTo="1"*32),
                    "4"*32: entry(resumedBy="2"*32), "5"*32: entry(resumedBy="6"*32),
                    "6"*32: entry(exitCode=143), "7"*32: entry(), "8"*32: entry()}
        sessions["2"*32]["recovery"]["outcome"] = "confirmed"
        sessions["7"*32].update(status="active")
        sessions["8"*32].update(status="closed")
        registry = SimpleNamespace(read_window=lambda: nullcontext(),
                                   locked=lambda: nullcontext(dict(sessions=sessions)))
        with patch.dict(sys.modules, org_state=registry, worktree_host=SimpleNamespace(Refused=RuntimeError)):
            with im.recovery_refs() as refs:
                self.assertEqual(refs, [(A, "1"*32, True), (A, "5"*32, False), (A, "7"*32, False)])
            sessions["1"*32]["recovery"]["image"] = "unknown"
            with self.assertRaises(ValueError), im.recovery_refs():
                self.fail("missing evidence must block")

    def test_uninstall_rejects_image_dependencies(self):
        self.simulate()
        self.refs.side_effect = lambda: nullcontext([(A, "a"*32, True)])
        self.assertRaises(ValueError, im.check_removal)
        self.refs.side_effect = lambda: nullcontext([])
        self.running.return_value = [("c", A, "running", True)]
        self.assertRaises(ValueError, im.check_removal)
        self.running.return_value = []
        im.check_removal()
        self.docker.assert_not_called()

    def test_engine_book_shares_approval_across_tags_only_on_that_engine(self):
        self.assertNotEqual(im.engine_folder(ENGINE), im.engine_folder([ENGINE[0], "second overlay2"]))
        self.assertEqual(im.engine_folder(ENGINE), im.engine_folder(["other-context", ENGINE[1]]))
        book = im.read_book(None, ENGINE)
        first = im.tag_state(book, TAG, ENGINE)
        first.update(history=[dict(old=A, new=B)], required=["codex"])
        first["confirmed"][CX] = [B, "exact"]
        im.update_book(book, TAG, first)
        # Round trip before each lookup. Never rely on a shared Python reference.
        book = json.loads(json.dumps(book))
        second = im.tag_state(book, "ccbox:other", ENGINE)
        self.assertEqual(second["history"], [])
        second["confirmed"].pop(CX)
        im.update_book(book, "ccbox:other", second)
        restored = im.tag_state(json.loads(json.dumps(book)), TAG, ENGINE)
        self.assertRaises(ValueError, im.gate_state, restored, B, "codex", CX, True)
        second["confirmed"][CX] = [C, "exact"]
        im.update_book(book, "ccbox:other", second)
        restored = im.tag_state(json.loads(json.dumps(book)), TAG, ENGINE)
        self.assertRaises(ValueError, im.gate_state, restored, B, "codex", CX, True)
        self.assertRaises(ValueError, im.update_book, book, TAG, dict(first, engine=["other","other driver"]))

    def test_native_binding_uses_worker_image_and_mode_even_with_old_leader(self):
        self.simulate()
        im.switch(B)
        self.mock("volume_key", return_value="key")
        self.mock("idle_volume")
        self.mock("run_client")
        with patch.object(Path, "cwd", return_value=Path("/p/example")):
            im.main(["confirm", "--agent", "codex", "--isolated", "--native"])
        self.assertEqual(self.ask.call_args.args[-1], "y")
        expected = im.isolated_name("codex", Path("/p/example"))
        book = im.read_book(None, ENGINE)
        im.update_book(book, TAG, self.state)
        with patch.dict(os.environ, CCBOX_TEAM_ISOLATED=""):
            self.assertEqual(im.native_target(book, "codex", "/p/example", A), (B, expected))
            self.assertEqual(im.native_target(book, "codex", None, A), (B, None))
            im.check_native_launch(book, "codex", B, expected)
            self.assertRaises(ValueError, im.check_native_launch, book, "codex", B, CX)
            self.assertRaises(ValueError, im.check_native_launch, book, "codex", A, expected)
        self.assertRaises(ValueError, im.main, ["confirm", "--agent", "codex", "--native", "--image", A])
        self.active = A
        self.assertRaises(ValueError, im.native_target, book, "codex", "/p/example", A)

    def test_native_default_honors_mode_without_registration(self):
        book = im.read_book(None, ENGINE)
        with patch.dict(os.environ, CCBOX_TEAM_ISOLATED=""):
            self.assertEqual(im.native_target(book, "codex", "/p/example", A), (A, CX))
        with patch.dict(os.environ, CCBOX_TEAM_ISOLATED="1"):
            expected = im.isolated_name("codex", Path("/p/example"))
            self.assertEqual(im.native_target(book, "codex", "/p/example", A), (A, expected))
            self.assertEqual(im.native_target(book, "codex", None, A), (A, None))

    def test_initial_build_only_publishes_to_still_empty_tag(self):
        self.simulate()
        self.state["images"] = {}
        self.docker.side_effect = None
        self.docker.return_value = ""
        im.main(["new-tag"])
        staging = self.out.getvalue().strip()
        self.assertRegex(staging, r"^ccbox:initial-[0-9a-f]{24}$")
        self.assertRaises(ValueError, im.main, ["publish-initial", "ccbox:initial-" + "f"*24])
        self.docker.return_value = B
        self.assertRaises(ValueError, im.main, ["publish-initial", staging])
        self.pin.assert_not_called()
        self.docker.return_value = ""
        im.engine.return_value = ["different", "second overlay2"]
        self.assertRaises(ValueError, im.main, ["publish-initial", staging])
        self.pin.assert_not_called()
        im.engine.return_value = ENGINE
        im.inspect.side_effect = lambda ref: row(A)
        im.main(["publish-initial", staging])
        self.pin.assert_called_once_with(A, TAG)
        self.assertRaises(ValueError, im.main, ["publish-initial", staging])
        self.assertRaises(ValueError, im.gated_image, "codex", CX, staging)
        self.assertEqual(self.pin.call_count, 1)

    def test_cancelled_switch_keeps_last_real_rollback(self):
        self.simulate()
        self.active = B
        self.state["history"] = [dict(old=A, new=B)]
        self.state["pending"] = [B, A]
        self.state["confirmed"][CX] = [B, "key"]
        im.switch(B)
        self.assertEqual(self.state["history"], [dict(old=A, new=B)])
        self.assertEqual(self.state["confirmed"][CX], [B, "key"])
        self.assertIsNone(self.state["pending"])
        self.assertEqual(self.state["lastCancelled"]["candidate"], A)
        self.pin.assert_not_called()

    def test_uninstall_protects_other_image_and_late_recovery(self):
        self.simulate()
        im.check_removal()
        self.refs.side_effect = lambda: nullcontext([(B, "b"*32, True)])
        self.assertRaises(ValueError, im.check_removal)
        self.assertRaises(ValueError, im.main, ["check-volumes"])
        self.refs.side_effect = lambda: nullcontext([])
        self.running.return_value = [("c", B, "running", False)]
        self.assertRaises(ValueError, im.main, ["check-volumes"])
        self.running.return_value = []
        im.main(["check-volumes"])
        self.docker.assert_not_called()

    def test_stale_candidate_and_unknown_target(self):
        self.assertRaises(ValueError, im.transition, self.state, A, C)
        self.state["images"][C] = dict(base=B, versions=ALL)
        self.assertRaises(ValueError, im.transition, self.state, A, C)
        self.state["history"] = [dict(old=C, new=B)]
        self.assertRaises(ValueError, im.transition, self.state, A, B)


if __name__ == "__main__":
    unittest.main()
