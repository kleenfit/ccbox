"""Exercise the private, one-use handoff with the actual launcher and synthetic receipts."""
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "orca/lib"
sys.path.insert(0, str(LIB))
import grant_dispatch as grants
from grant_launch import claim_path, receive, send, SOCKET
from grant_paths import snapshot
from worktree_host import Refused, save


def bind(p, ro=False):
    return f"type=bind,source={p},target={p}" + (",readonly" if ro else "")


class Handoff(unittest.TestCase):
    def setUp(self):
        root = new_fixture()
        self.addCleanup(os.chdir, os.getcwd())
        proj = root / "主仓"
        self.catalog = root / "索引"
        self.runs = proj / "runs"
        common = proj / ".git"
        self.priv = root / "bridge"
        self.worker = root / "worker"
        key = hashlib.sha256(str(common).encode()).hexdigest()
        store = root / ".config" / "ccbox" / "worktrees" / key
        for p in (self.runs, common, self.catalog, self.priv, self.worker, store):
            p.mkdir(parents=True, mode=0o700)
        (self.priv / "lead").touch()
        (self.priv / "cid").write_text("a"*64)
        state = snapshot(str(proj), [bind(proj)])
        save(self.priv / "mounts.json", dict(terminal="term_lead", mode="shell", agent="claude",
                                            project=str(proj), common=str(common), shims={}, snapshot=state))
        self.host = Mock(priv=self.priv, project=str(proj), common=common, store=store,
                         handle="term_lead", instance="actor", runtime="local", rows={
                             "catalog": dict(instanceId="catalog", branch="catalog", head="abcd")},
                         env=dict(HOME=str(root), TMPDIR=str(root), PATH="/usr/bin:/bin"), deadline=time.monotonic()+10)
        self.command = [sys.executable, "-ISB", str(LIB / "grant_launch.py"), str(self.worker),
                        str(self.catalog), str(common), "term_pool", "codex", "run", str(ROOT / "orca/shim"),
                        "/usr/local/bin/orca", "0", "--mount", bind(self.catalog), "--mount", bind(proj, True)]
        self.binding = dict(dispatch="ctx_1", task="task1", run="run1", terminal="term_pool",
                            incarnation="pty:1", tree="catalog")
        custody = dict(worker=dict(agentTerminalHandle="term_pool"), dispatch=dict(id="ctx_1"),
                       terminalResource=dict(ownerDispatchId="ctx_1", terminalHandle="term_pool"))
        self.fake("pending", return_value=("ctx_1", "task1", custody))
        self.binder = self.fake("bind", return_value=self.binding)
        self.ids = self.fake("cid_for", side_effect=lambda h, t: "a"*64 if t == h.handle else "")
        self.probe = self.fake("inspect", return_value={"path": [2, 3]})
        self.gate = self.fake("docker", return_value="")
        self.grant = grants.Grant(self.host, [["rw", str(self.runs)]])
        self.offer = dict(terminal="term_pool", project=str(self.catalog), mode="run",
                          common=str(common), agent="codex", readonly=[], mounts=[bind(self.catalog)])
        self.ids.side_effect = ["", "b"*64, "a"*64]

    def fake(self, name, **kwargs):
        mock = patch.object(grants, name, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def connect(self):
        a, b = socket.socketpair()
        with a, b:
            send(a, self.offer)
            self.grant.serve(b, {}, None)
            return receive(a)

    def test_real_host_only_socket_and_launcher_cannot_replay(self):
        # The native CLI would start a separate ccbox with no mount flags.
        # This stand-in strips the bridge's private request id before launching.
        args = ["/bin/bash", "-c", 'exec "${@:1:$(($#-2))}"', "mock-orca", *self.command]
        result = self.grant.run(args, {}, None, 8)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.decode().splitlines(), [
            self.grant.id, bind(self.catalog), bind(self.host.project, True), bind(self.runs)])
        self.assertEqual(self.binder.call_count, 2)
        self.gate.assert_called_once()
        self.assertEqual(self.gate.call_args.args[-1], self.grant.id)
        self.assertFalse((self.host.store / SOCKET).exists())
        self.assertEqual(self.grant.approved["cid"], "b"*64)
        self.assertEqual(json.loads((self.worker / "mounts.json").read_bytes())
                         ["snapshot"]["layers"][str(self.runs)]["mode"], "rw")
        again = subprocess.run(self.command, env=self.host.env, capture_output=True, timeout=4)
        self.assertNotEqual(again.returncode, 0)
        self.assertFalse(again.stdout)
        with self.assertRaises(Refused):
            self.grant.receipt(dict(dispatchId="other", taskId="task1", runId="run1"))
        receipt = dict(dispatchId="ctx_1", taskId="task1", runId="run1",
                       mutation=dict(requestId=self.grant.id, replayed=True))
        with self.assertRaises(Refused):
            self.grant.receipt(receipt)

    def selected(self, *, extra=True, conflict=False):
        import model_choices
        import model_start
        import worktree_dispatch
        term = self.binding["terminal"]
        checkout = dict(id="catalog", instanceId="one", path=str(self.catalog))
        self.host.env.update(CCBOX_CAPTURE_LAUNCH="1", ORCA_TERMINAL_HANDLE=term)
        self.ids.side_effect = ["a"*64, "", "b"*64, "a"*64]
        flags = ["-c", "shell_environment_policy.set.ORCA_TERMINAL_HANDLE='term_pool'",
                 "-m", "other" if conflict else "test", "-c", "model_reasoning_effort=high"]
        selector = dict(model="test",effort="high",control="session")
        request = dict(model="test",effort="high",agent="codex")
        _,_,native = grants.pending.return_value
        native["worker"]["startOptions"]=dict(launch=dict(requested=request,effective=request))
        grant = self.grant = grants.Grant(
            self.host,[["rw",str(self.runs)]] if extra else [],selector)
        opts={"--agent":"codex","--model":"test","--effort":"high","--worktree":"identity:wt2:local:one"}
        payload = b"\0".join(v.encode() for v in ["test", "1", "on", "0", *flags, ""])
        script = ("import subprocess,sys; sys.exit(subprocess.run(sys.argv[1:-2],input="+repr(payload)+").returncode)")
        command = [sys.executable,"-IB","-c",script,*self.command]
        with patch.object(worktree_dispatch,"checkout_identity",return_value=checkout), \
                patch.object(model_start,"reserve") as claim, patch.object(model_choices,"preflight") as check:
            result = grant.run(command,opts,checkout,8)
            claim.assert_called_once_with(self.host,grant.id,opts,checkout)
            self.assertTrue(grant.submitted)
        if conflict:
            self.assertNotEqual(result.returncode,0)
            self.assertFalse(self.gate.called or check.called or grant.approved or result.stdout)
            return
        self.assertEqual(result.returncode,0,result.stderr)
        selected,*mounts=result.stdout.decode().splitlines()
        self.assertEqual(selected,grant.id+"/session")
        self.assertEqual(mounts,[bind(self.catalog),bind(self.host.project,True)]+([bind(self.runs)] if extra else []))
        self.assertEqual(json.loads(claim_path(self.host.store,term).read_bytes())["checkout"],checkout)
        launch=json.loads((self.worker/"mounts.json").read_bytes())
        self.assertEqual(launch["recovery"]["selection"],selector)
        self.assertEqual(launch["recovery"]["delegated"],[["rw",str(self.runs)]] if extra else [])
        self.assertEqual(check.call_args.args[-1],"session")
        self.assertEqual(check.call_args.args[1],dict(cid="b"*64))
        self.assertEqual(self.gate.call_count,1)
        self.assertEqual(grant.approved["selection"],selector)

    def test_selected_codex_with_explicit_grant(self):
        self.selected()

    def test_selected_codex_adds_no_unrequested_grants(self):
        self.selected(extra=False)

    def test_selected_conflict_never_opens_worker_gate(self):
        self.selected(conflict=True)

    def test_concurrent_other_session_does_not_claim(self):
        self.offer["terminal"] = "term_other"
        self.assertIsNone(self.connect())
        self.assertFalse(self.grant.claimed)
        self.assertFalse(self.gate.called)
        self.assertFalse(claim_path(self.host.store, "term_other").exists())

    def test_revoke_and_reappoint_during_launch(self):
        def revoke(*args):
            lead = self.priv / "lead"
            lead.rename(self.priv / "old")
            lead.touch()
            return self.binding
        self.probe.side_effect = revoke
        with self.assertRaises(Refused):
            self.connect()
        self.assertFalse(self.gate.called)

    def test_cannot_swap_directory_or_terminal_after_claim(self):
        def change(*args):
            self.runs.rename(self.runs.parent / "old")
            self.runs.mkdir()
            return self.binding
        self.binder.side_effect = lambda *args: change() if self.ids.call_count >= 2 else self.binding
        with self.assertRaises(Refused):
            self.connect()
        self.assertFalse(self.gate.called)

    def test_changed_worker_directory_mapping_never_opens_gate(self):
        self.probe.side_effect = [{"path": [1, 3]}, {"path": [2, 3]}]
        with self.assertRaises(Refused):
            self.connect()
        self.assertFalse(self.gate.called)

    def test_worker_instance_mismatch_cannot_restore_default_write(self):
        self.binder.side_effect = [self.binding, dict(self.binding, incarnation="other")]
        with self.assertRaises(Refused):
            self.connect()
        self.assertTrue(claim_path(self.host.store, self.binding["terminal"]).is_file())
        self.assertFalse(self.gate.called)


if __name__ == "__main__":
    unittest.main(verbosity=2)
