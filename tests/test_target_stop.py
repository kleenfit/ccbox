"""Exercise the stop/release boundary for a worker placed on an existing tree."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_reuse import ReuseLab


class TargetStop(ReuseLab):
    initial = ("legacy",)

    def setUp(self):
        super().setUp()
        self.key = self.wid("legacy")
        self.original = self.git("worktree", "list", "--porcelain", "-z")

    def launch(self, *args):
        reply = self.start(self.key, "codex", *args)
        self.dispatch = json.loads(reply.stdout)["result"]["dispatchId"]
        self.cid = self.state()["dispatches"][self.dispatch]["cid"]

    def action(self, op, code=0):
        return self.call("orchestration", op, "--dispatch", self.dispatch, "--json", code=code)

    def check(self, releases):
        calls = [args for args in self.calls() if args[:2] == ["orchestration", "worker-release"]]
        self.assertEqual([args[args.index("--dispatch") + 1] for args in calls],
                         [self.dispatch] * releases)
        self.assertNotIn("docker stop", (self.lab / "docker-calls.log").read_text())
        self.assertEqual(self.git("worktree", "list", "--porcelain", "-z"), self.original)
        self.assertEqual((self.lab / "legacy/asset.dat").read_bytes(), b"preserve me\x00")

    def retained_stop(self, fault):
        self.launch("--keep-open")
        self.save(dict(self.state(), fault=fault))
        reply = self.action("worker-stop")
        self.assertEqual(json.loads(reply.stdout)["result"]["dispatchId"], self.dispatch)
        self.assertIn("已追加一次 worker-release", reply.stderr)
        self.assertEqual(self.state()["dispatches"][self.dispatch]["release"], "released")
        self.assertNotIn(self.cid, (self.lab / "containers").read_text())
        self.check(1)

    def test_stop_retained_live(self):
        self.retained_stop(None)

    def test_stop_container_exits_before_supplemental_release(self):
        self.retained_stop("stop-exit")

    def test_stop_replaced_terminal_is_not_released(self):
        self.launch("--keep-open")
        self.save(dict(self.state(), fault="stop-replace"))
        self.action("worker-stop", code=75)
        self.assertIn(self.cid, (self.lab / "containers").read_text())
        self.check(0)

    def test_retained_identity_change_requires_original_exit_record(self):
        self.launch("--keep-open")
        state = self.state()
        state["dispatches"][self.dispatch].update(state="stopped", observation="identity_changed")
        containers = self.lab / "containers"
        containers.write_text("".join(line for line in containers.read_text().splitlines(keepends=True)
                                      if not line.startswith(self.cid)))
        self.save(dict(state, fault="exit-replaced"))
        self.action("worker-release", code=126)
        self.check(0)
        self.save(state)
        self.action("worker-release")
        self.check(1)

    def test_pending_dispatch_cannot_escape_checks_by_changing_tree(self):
        self.save(dict(self.state(), fault="starting"))
        result = self.start(self.key, "codex", "--keep-open", code=75)
        self.dispatch = json.loads(result.stdout)["result"]["dispatchId"]
        drift = self.state()
        drift["dispatches"][self.dispatch].update(worktreeId=self.wid("proj"), state="ready")
        self.save(dict(drift, fault=None))
        self.call("orchestration", "send", "--to", "dispatch:" + self.dispatch,
                  "--body", "must not reach changed target", code=126)
        self.action("worker-stop", code=126)
        self.assertFalse(any(c[1] in ("send", "worker-stop") for c in self.calls()))
        self.check(0)

    def test_revoke_during_stop_then_explicit_release(self):
        self.launch()
        self.action("worker-keep-open")
        self.save(dict(self.state(), fault="stop-revoke"))
        self.action("worker-stop", code=75)
        self.assertNotIn(self.cid, (self.lab / "containers").read_text())
        self.action("worker-release", code=126)
        self.check(0)
        (self.priv / "lead").touch()
        self.call("orchestration", "send", "--to", "dispatch:" + self.dispatch,
                  "--body", "cannot resume an exited terminal", code=126)
        # An ambiguous terminal label must not be treated as proof of zero containers.
        containers = self.lab / "containers"
        clean = containers.read_text()
        handle = self.state()["dispatches"][self.dispatch]["terminal"]
        containers.write_text(clean + "".join(ch * 64 + f" {handle} exits\n" for ch in "bc"))
        self.action("worker-release", code=126)
        self.check(0)
        containers.write_text(clean)
        self.action("worker-release")
        self.assertEqual(self.state()["dispatches"][self.dispatch]["release"], "released")
        self.check(1)

    def test_stop_without_retention_does_not_leave_a_stale_claim(self):
        self.launch()
        self.action("worker-stop")
        self.assertNotIn(self.cid, (self.lab / "containers").read_text())
        self.start(self.key, "claude")
        self.assertEqual(len(self.starts()), 2)
        self.check(0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
