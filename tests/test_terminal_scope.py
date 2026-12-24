"""No live endpoints. Exercise the real host bridge and the registry's two-phase stop."""
from contextlib import nullcontext
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_reuse as reuse
import test_org_stop as fixture
import org_stop as stop
import org_cli as cli
import terminal_scope as scope
import lead_text
import worktree_dispatch as dispatch
from worktree_host import Refused


class Bridge(reuse.ReuseLab):
    initial = ("legacy",)

    def test_unverified_same_tree_shell_never_issues_start(self):
        state = self.state()
        key = self.wid("legacy")
        shell = dict(state["terminal"], handle="term_shell", worktreeId=key,
                     worktreePath=str(self.lab / "legacy"), title="zsh", ptyId="other",
                     writable=True, verdict="live")
        self.save(dict(state, terminals=[shell]))
        result = self.start(key, code=126)
        self.assertEqual([], self.starts())
        self.assertFalse((self.priv / "issued").exists())
        for text in ("term_shell", "not sent", "未发出"):
            self.assertIn(text, result.stderr)
        self.assertNotIn("private-preview", result.stderr)
        self.assertNotIn("stop-check", result.stderr)
        self.save(state)  # independent shell exited normally
        self.start(key, "codex", "--keep-open")
        self.assertEqual(1, len(self.starts()))


class Boundaries(unittest.TestCase):
    begin = fixture.OrgStop.begin
    issue = fixture.OrgStop.issue
    receipt = fixture.OrgStop.receipt
    finish = fixture.OrgStop.finish

    def setUp(self):
        fixture.OrgStop.setUp(self)
        # Real verify() binds the host to the authenticated caller's project.
        self.host.project = self.d["project"]

    def shell(self, **changes):
        row = dict(handle="term_shell", executionHostId="local", worktreeId="tree",
                   worktreePath=self.l["project"], tabId="tab-a", leafId="leaf-a",
                   ptyId="shell-pty", incarnationId="first", verdict="live", orphaned=False,
                   writable=True, connected=True, title="zsh", preview="private-preview")
        return dict(row, **changes)

    def simulate_native(self, shell):
        self.host.extra = [shell]
        self.shown = dict(shell)
        original = self.host.call

        def call(*args):
            if args[:2] == ("terminal", "show"):
                self.assertEqual(args[2:], ("--terminal", "term_shell"))
                return dict(terminal=self.shown)
            if args[:2] == ("agent", "list"):
                self.assertEqual(args[2:], ("--worktree", scope.selector(scope.tree_of(self.l))))
                return dict(agents=[], truncated=False, hostScope=dict(hostIds=["local"], omittedHostIds=[]))
            result = original(*args)
            if args[:2] == ("terminal", "list"):
                self.assertEqual(args[2:], ("--worktree", scope.selector(scope.tree_of(self.l)),
                                            "--limit", "10000"))
                for row in result["terminals"]:
                    row.setdefault("leafId", "leaf-" + row["handle"])
                    row.setdefault("tabId", "tab-" + row["handle"])
            return result
        self.host.call = call

    def launch(self, *, precise=False, replay=False):
        self.simulate_native(self.shell())
        (self.priv / "lead").touch()
        # No claim from the future worker exists before its launch.
        employee = self.team["sessions"].pop("L")
        self.host.containers.pop(employee["term"])
        if precise:
            self.host.priv = self.priv
            (self.priv / "team-id").write_text("D")
            self.d.update(tree="elsewhere", worktree="other", project="/elsewhere", busy=True,
                          recordReceipt="worker-start")
            self.host.containers.pop(self.d["term"])
            with patch("org_state.locked", return_value=nullcontext(self.team)), \
                 patch("org_state.commit"), patch("model_start.actor", return_value=self.d), \
                 patch("worktree_dispatch.containers", return_value=[]):
                self.assertEqual(["term_shell"], dispatch.idle(self.host, scope.tree_of(employee), dispatch={}))
        else:
            with patch.object(cli, "verify", return_value=self.host), patch.object(cli, "commit"), \
                 patch("sys.stdout", new_callable=io.StringIO) as out:
                cli.gate(self.team, self.d, ["orchestration", "worker-start", "--spec", "secret", "--agent", "codex"])
                self.assertEqual("pin-start", out.getvalue().strip())
        self.team["sessions"]["L"] = employee
        self.host.containers[employee["term"]] = employee["cid"]
        result = dict(mutation=dict(requestId="req", replayed=replay), runId="rD", dispatchId=self.did,
                      taskId="tL", state="ready", effects=[dict(kind="worktree", action="reused", id="tree"),
                      *self.info["worker"]["effects"]])
        (self.priv / "out").write_text(json.dumps(dict(ok=True, _meta=dict(runtimeId=self.host.runtime),
                                                      result=result)))
        self.end(0)

    def end(self, rc):
        with patch.object(cli, "locked", return_value=nullcontext(self.team)), \
             patch.object(cli, "current", return_value=self.d), patch.object(cli, "commit"):
            cli.main("end", self.d["priv"], str(rc))
        self.assertNotIn("busy", self.d)

    def test_unchanged_preexisting_endpoint_survives_release(self):
        self.launch()
        self.assertNotIn("launchPeers", self.d)
        self.assertNotIn("private-preview", str(self.d))
        self.assertNotIn("shell-pty", str(self.d))
        self.assertNotIn("terminalOrigins", cli.public(self.d))
        self.info["worker"]["state"] = "succeeded"
        self.begin(stop.RELEASE)
        self.issue()
        self.receipt(state="released")
        self.finish("receipt")
        self.host.exit(self.did, state="succeeded")
        self.finish("0")
        self.assertNotIn("stopFence", self.l)
        self.assertEqual([self.shell()], self.host.extra)
        self.assertNotIn("terminalOrigins", self.d)

    def test_precise_pins_cannot_follow_replacement_or_override_bindings(self):
        self.launch(precise=True)
        self.host.containers[self.d["term"]] = self.d["cid"]
        self.d.update(tree="tree", worktree="guid", project=self.l["project"])
        self.begin()
        for change in (dict(tabId="new"), dict(leafId="new"), dict(incarnationId="new"),
                       dict(ptyId="new"), dict(agentIdentity="codex"), dict(writable=False),
                       dict(tabId="another-tab", leafId="leaf-term_L")):
            with self.subTest(change=change):
                self.shown = self.host.extra[0] = self.shell(**change)
                with self.assertRaisesRegex(Refused, "term_shell"):
                    self.issue()
                self.assertEqual("prepared", self.d["stopPlan"]["phase"])
        self.shown = self.host.extra[0] = self.shell()
        self.info["worker"]["residualResources"].append(
            dict(kind="terminal", action="created", id="term_shell", role="configured_tab"))
        with self.assertRaisesRegex(Refused, "bound terminal"):
            self.issue()
        self.info["worker"]["residualResources"].pop()
        self.issue()

    def test_missing_or_conflicting_preflight_and_cross_tree_privacy(self):
        self.simulate_native(self.shell())
        tree = scope.tree_of(self.d)
        for bad in (dict(leafId=""), dict(tabId=None), dict(incarnationId="new"), dict(connected=False)):
            self.shown = self.shell(**bad)
            with self.assertRaisesRegex(Refused, "not sent"):
                scope.prepare(self.team, self.d, self.host, tree, self.host.extra)
        self.shown = self.shell()
        with self.assertRaisesRegex(Refused, "not sent"):
            scope.prepare(self.team, self.d, self.host, tree,
                          scope.inventory(self.host, tree, "start"), retry=True)
        self.assertNotIn("launchPeers", self.d)
        self.host.extra = [self.shell(worktreeId="other", handle="term_secret")]
        with self.assertRaises(Refused) as error:
            scope.inventory(self.host, tree, "start")
        self.assertNotIn("secret", str(error.exception))

    def test_arrival_during_final_show_and_server_side_partial_inventory(self):
        self.launch()
        self.begin()
        original = self.host.call
        def late(*args):
            result = original(*args)
            if args[:2] == ("terminal", "show"):
                self.host.extra.append(self.shell(handle="term_late", tabId="late", ptyId="new"))
            return result
        with patch.object(self.host, "call", side_effect=late), self.assertRaisesRegex(Refused, "term_late"):
            self.issue()
        self.assertEqual("prepared", self.d["stopPlan"]["phase"])
        self.host.extra.pop()
        partial = dict(original("terminal", "list", "--worktree", scope.selector(scope.tree_of(self.l)),
                                "--limit", "10000"), totalCount=100)
        with patch.object(self.host, "call", return_value=partial), self.assertRaisesRegex(Refused, "inventory"):
            scope.inventory(self.host, scope.tree_of(self.d), "start")
        self.issue()

    def test_unavailable_target_inventory_does_not_fall_back_or_issue(self):
        (self.priv / "lead").touch()
        original = self.host.call
        calls = []
        def unavailable(*args):
            if args[:2] == ("terminal", "list"):
                calls.append(args)
                raise OSError("offline")
            return original(*args)
        expected = ("terminal", "list", "--worktree", scope.selector(scope.tree_of(self.l)), "--limit", "10000")
        with patch.object(self.host, "call", side_effect=unavailable), \
             patch.object(cli, "verify", return_value=self.host), patch.object(cli, "commit") as commit:
            with self.assertRaisesRegex(Refused, "Start not sent"):
                cli.gate(self.team, self.d, ["orchestration", "worker-start", "--spec", "synthetic",
                                             "--agent", "codex", "--worktree", "current"])
            commit.assert_not_called()
            self.assertEqual(calls, [expected])
        self.begin()
        with patch.object(self.host, "call", side_effect=unavailable), self.assertRaisesRegex(Refused, "not sent"):
            self.issue()
        self.assertEqual(calls, [expected, expected])
        self.assertEqual("prepared", self.d["stopPlan"]["phase"])
        self.issue()

    def test_current_preflight_is_scoped_and_never_treats_new_child_as_current(self):
        (self.priv / "lead").touch()
        self.host.extra = [self.shell(tabId=None)]
        args = ["orchestration", "worker-start", "--spec", "secret", "--agent", "claude"]
        with patch.object(cli, "verify", return_value=self.host), patch.object(cli, "commit") as commit:
            with self.assertRaisesRegex(Refused, "term_shell"):
                cli.gate(self.team, self.d, args + ["--worktree","current"])
            self.assertNotIn("busy", self.d)
            commit.assert_not_called()
            cli.gate(self.team, self.d, args + ["--worktree","new-child"])
            commit.assert_called_once()
            self.assertNotIn("launchPeers", self.d)

    def test_replayed_receipt_creates_no_exemption(self):
        with self.assertRaisesRegex(Refused, "Do not resend"):
            self.launch(replay=True)
        self.assertNotIn("launchPeers", self.d)
        self.assertNotIn("terminalOrigins", self.d)
        self.begin()
        with self.assertRaisesRegex(Refused, "term_shell"):
            self.issue()

    def test_stop_issued_supplement_block_is_pending_not_a_new_release(self):
        self.begin()
        self.issue()
        self.receipt()
        self.finish("receipt")
        self.host.exit(self.did, released=False)
        self.host.extra = [self.shell()]
        with self.assertRaises(Refused) as error:
            self.finish("supplement")
        message = str(error.exception)
        self.assertIn("term_shell", message)
        self.assertIn("stop-check", message)
        self.assertIn("Do not resend", lead_text.message(message, "en"))
        self.assertIn("禁止重发", lead_text.message(message, "zh-CN"))
        self.assertIn("附加释放未发出", message)
        self.assertNotIn("supplement", self.d["stopPlan"])
        self.assertEqual(stop.end(self.team, self.d), self.l["stopFence"])
        self.d.pop("busy")
        p = self.d["stopPlan"]
        p["releaseAuthorized"] = True
        status = stop.pending_status(self.team, self.d, p, "pending")
        self.assertIn("term_shell", status["missing"])
        self.assertEqual("not-sent", status["release"])
        self.assertNotIn("stop-release", status["next"])
        self.host.extra.clear()
        self.assertIn("stop-release", stop.pending_status(self.team, self.d, p, "pending")["next"])

    def test_after_delivery_late_shell_is_not_a_pending_release(self):
        self.info["worker"]["state"] = "succeeded"
        self.begin(stop.RELEASE)
        self.host.extra = [self.shell()]
        with self.assertRaises(Refused) as error:
            self.issue()
        for text in ("term_shell", "not sent", "未发出"):
            self.assertIn(text, str(error.exception))
        self.assertNotIn("private-preview", str(error.exception))
        self.assertNotIn("stop-check", str(error.exception))
        self.end(126)
        self.assertNotIn("stopPlan", self.d)
        self.assertNotIn("stopFence", self.l)
        self.host.extra.clear()
        self.begin(stop.RELEASE)
        self.issue()
        self.receipt(state="released")
        self.finish("receipt")
        self.host.exit(self.did, state="succeeded")
        self.finish("0")
        self.assertNotIn("stopFence", self.l)


if __name__ == "__main__":
    unittest.main()
