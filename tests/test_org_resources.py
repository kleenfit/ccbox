"""No live Orca/Docker. TCP probes are limited to listeners created in this batch."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SOURCE / p) for p in ("tests", "tools", "orca/lib")]
from fixture_paths import new_fixture
from maint_paths import test_root
import org_resources as resources
import maint_service


class ResourceView(unittest.TestCase):
    def setUp(self):
        case = new_fixture("资源 ")
        project = case / "示例库"
        git = project / ".git"
        git.mkdir(parents=True)
        branch = "refs/heads/main"
        (git / "HEAD").write_text("ref: " + branch + "\n")
        st = project.stat()
        self.row = dict(id="1"*32, cid="c"*64, priv=str(case / "ccbox-orca.gone"),
                        pid=500, agent="codex", mode="run", root=str(case / "old"),
                        runtime="r", instance="p:i", term="term_abc", tree="repo::"+str(project),
                        project=str(project), common=str(git), worktree="wt", branch=branch,
                        device=st.st_dev, inode=st.st_ino,
                        recovery=dict(engine="engine", image="sha256:"+"e"*64, containerStart="when"))
        self.wt = dict(path=str(project), id=self.row["tree"], instanceId="wt", branch=branch,
                       address={"worktree":"identity:wt2:local:wt"}, hostId="local", repoId="repo",
                       identity=dict(executionHostId="local", instanceId="wt", key="wt2:local:wt"),
                       displayNameMode="automatic", displayName="示例库", comment="", lineage=None,
                       parentWorktreeId=None, isMainWorktree=True)
        self.term = dict(handle="term_abc", worktreeId=self.row["tree"], worktreePath=str(project),
                         executionHostId="local", ptyId="p", incarnationId="i", connected=False,
                         writable=False, orphaned=False, preview="SECRET", agentIdentity=None)
        self.scope = dict(truncated=False, hostScope=dict(hostIds=["local"], omittedHostIds=[]))
        self.terms, self.tabs, self.agents, self.ports = [], [], [], []
        self.status = "exited"
        self.host = SimpleNamespace(project=str(project), runtime="r", deadline=time.monotonic()+20,
                                    call=self.call)
        self.found, self.running, self.servers = "", "true", ""
        self.commands = []
        fake = patch.object(resources, "docker", side_effect=self.docker)
        self.addCleanup(fake.stop)
        self.docker_mock = fake.start()

    def call(self, *args):
        self.commands.append(args)
        if "--worktree" in args:
            self.assertEqual(args[args.index("--worktree")+1], "identity:wt2:local:wt")
        if args[:2] == ("terminal", "show"):
            return dict(terminal=self.term.copy())
        if args[:2] == ("terminal", "read"):
            return dict(terminal=dict(status=self.status, handle=self.term["handle"], text="SECRET"))
        if args[:2] == ("worktree", "show"):
            return dict(worktree=self.wt)
        if args[:2] == ("terminal", "list"):
            return dict(self.scope, terminals=self.terms, totalCount=len(self.terms))
        if args[:2] == ("agent", "list"):
            return dict(self.scope, agents=self.agents)
        if args[:2] == ("tab", "list"):
            return dict(tabs=self.tabs)
        if args[0] == "ports":
            return dict(executionHostId="local", ports=self.ports)
        self.fail("unexpected operation")

    def docker(self, host, *args):
        if args == ("info","-f","{{.ID}}"):
            return "engine"
        if args[0] == "ps":
            if "id="+self.row["cid"] in args:
                return self.found
            if "label=ccbox.mode=serve" in args and "label=ccbox.project="+host.project in args:
                return self.servers
        if args[:2] == ("container","inspect") and args[-1] == self.row["cid"]:
            return "|".join([self.found, self.running, "true", "true", "1", "term_abc",
                             "run", host.project, "codex"])+"\nsha256:"+"e"*64+"\nwhen"
        self.fail("unexpected operation")

    def view(self, **opts):
        data = resources.inspect(self.row, host=self.host, **opts)
        result = json.dumps(data)
        self.assertNotIn("SECRET", result)
        self.assertNotIn(self.row["project"], result)
        return data

    def test_shared_workspace_and_servers_survive_terminal_exit(self):
        self.terms.append(dict(self.term, handle="term_other", connected=True, writable=True,
                               ptyId="other", verdict="live"))
        self.tabs.append(dict(kind="browser", worktreeId=self.row["tree"], url="SECRET"))
        self.agents.append(dict(kind="chat", worktreeId=self.row["tree"], lastAssistantMessage="SECRET"))
        self.ports.append(dict(port=3456, pid=34, kind="workspace", protocol="tcp", advertisedUrl="SECRET",
                               owner=dict(kind="workspace", path=self.row["project"],
                                          worktreeId=self.row["tree"], confidence="cwd")))
        self.servers = "f"*64+"|running"
        data = self.view()
        self.assertEqual(data["terminal"]["state"], "exited")
        self.assertEqual(data["container"]["state"], "absent")
        self.assertEqual(data["services"]["state"], "preserved")
        self.assertEqual(data["ports"]["state"], "unattributed")
        self.assertEqual(data["workspace"]["state"], "active")
        for key in ("otherTerminals","browsers","chats"):
            self.assertEqual(data["workspace"][key], 1)
        self.assertEqual(data["bridge"]["version"], "previous")

    def test_original_occupancy_cannot_classify_after_close(self):
        from org_handover import _occupancy
        from worktree_host import Refused
        self.tabs.append(dict(worktreeId=self.row["tree"], loaded=True))
        with patch("org_handover.containers", return_value=[]):
            with self.assertRaises(Refused):
                _occupancy(self.host, self.row)
        self.assertEqual(self.view()["workspace"]["browsers"], 1)
        self.tabs[0]["loaded"] = False
        self.assertEqual(self.view()["workspace"]["loaded"], 0)

    def test_live_bridge_requires_both_private_fifos(self):
        private = Path(self.row["priv"])
        private.mkdir(mode=0o700)
        self.row["pid"] = os.getpid()
        for file, field in (("team-id","id"), ("pid","pid"), ("cid","cid")):
            (private / file).write_text(str(self.row[field]))
        for name in ("to","from"):
            os.mkfifo(private / name, 0o600)
        with os.fdopen(os.open(private / "to", os.O_RDWR | os.O_NONBLOCK)) as a:
            self.assertEqual(self.view()["bridge"]["state"], "unknown")
            with os.fdopen(os.open(private / "from", os.O_RDWR | os.O_NONBLOCK)) as b:
                with patch.object(resources, "_RELAY_FDS", f"{a.fileno()},{b.fileno()}"):
                    self.assertEqual(self.view()["bridge"]["state"], "observed")
                (private / "team-id").write_text("2"*32)
                self.assertEqual(self.view()["bridge"]["state"], "unknown")

    def test_live_agent_and_container_without_terminal_are_distinct(self):
        self.found = self.row["cid"]
        self.term.update(agentIdentity="codex", connected=True, writable=True)
        self.terms.append(self.term)
        data = self.view()
        self.assertEqual(data["agent"]["state"], "observed")
        self.assertEqual(data["terminal"]["state"], "live")
        self.host.call = unittest.mock.Mock(side_effect=PermissionError("SECRET"))
        data = self.view()
        self.assertEqual(data["container"]["state"], "running")
        self.assertEqual(data["terminal"]["state"], "unknown")
        self.assertEqual(data["agent"]["state"], "unknown")
        self.row["recovery"]["containerStart"] = "new"
        self.assertEqual(self.view()["container"]["state"], "unknown")

    def test_shell_with_missing_engine(self):
        self.found = self.row["cid"]
        self.running = "false"
        self.row["mode"] = "shell"
        del self.row["recovery"]
        data = self.view()
        self.assertEqual(data["agent"]["state"], "shell")
        self.assertEqual(data["container"]["state"], "unknown")
        self.docker_mock.assert_not_called()

    def test_worktree_terminal_container_and_host_change_during_reads(self):
        def change(*args):
            if args[0] == "ports":
                self.wt["instanceId"] = "moved"
                self.term["incarnationId"] = "new"
                self.found = self.row["cid"]
            return self.call(*args)
        self.host.call = change
        data = self.view()
        for key in ("workspace", "ports", "terminal", "container"):
            self.assertEqual(data[key]["state"], "unknown")
        self.host.runtime = "remote"
        self.commands.clear()
        self.assertTrue(self.view()["unknown"])
        self.assertFalse(self.commands)

    def test_unattributed_forward_or_foreign_owners(self):
        for kind in ("container", "forward", "workspace"):
            self.ports = [dict(kind=kind, port=80,
                               owner=dict(path=self.row["project"], worktreeId="elsewhere"))]
            self.assertEqual(self.view()["ports"]["state"], "unknown")
        self.assertTrue(all("--all" not in cmd for cmd in self.commands))

    def test_ended_does_not_prove_sleep(self):
        self.assertEqual(self.view()["workspace"]["note"], "活动已结束，休眠未核实")

    def test_drop_manual_close_identity_change_and_stopped_container(self):
        self.found = self.row["cid"]
        self.status = "running"
        data = self.view()
        self.assertEqual(data["terminal"]["state"], "disconnected")
        self.assertEqual(data["container"]["state"], "running")
        self.assertEqual(data["agent"]["state"], "unknown")
        self.term["incarnationId"] = "changed"
        self.running = "false"
        data = self.view()
        self.assertEqual(data["terminal"]["state"], "identity_changed")
        self.assertEqual(data["container"]["state"], "stopped")
        self.assertTrue(data["unknown"])

    def test_truncated_denied_expired_scope_and_drift(self):
        self.scope["truncated"] = True
        self.assertEqual(self.view()["workspace"]["state"], "unknown")
        self.scope["truncated"] = False
        self.docker_mock.side_effect = PermissionError("SECRET")
        self.assertEqual(self.view()["container"]["state"], "unknown")
        self.commands.clear()
        self.assertTrue(self.view(deadline=time.monotonic()-1)["unknown"])
        self.assertFalse(self.commands)
        self.wt["instanceId"] = "new"
        self.assertEqual(self.view()["workspace"]["state"], "unknown")
        self.assertTrue(resources.inspect({}, host=self.host)["unknown"])


class Service(unittest.TestCase):
    def test_registered_normal_exit(self):
        with maint_service.listener(test_root()) as event:
            self.assertEqual(event["state"], "listening")
            with socket.create_connection(("127.0.0.1", event["port"]), timeout=1):
                pass
        from maint_batch import _services
        self.assertIn((event["id"], "closed"), [(e["id"], e["evidence"]) for e in _services(test_root())])

    def test_termination_and_failure(self):
        for stop in (signal.SIGTERM, signal.SIGINT, None):
            rows = []
            prior = signal.getsignal(stop) if stop else None
            with self.assertRaises((SystemExit,KeyboardInterrupt,ValueError)):
                with maint_service.listener(test_root(), record=rows.append):
                    if stop:
                        signal.raise_signal(stop)
                    raise ValueError("exception")
            self.assertEqual([r["state"] for r in rows], ["intent","listening","closed"])
            self.assertIs(rows[-1]["exited"], True)
            if stop:
                self.assertEqual(signal.getsignal(stop), prior)

    def test_unacknowledged_and_unknown_preserve(self):
        rows = []
        def reject(event):
            rows.append(event)
            if event["state"] == "listening":
                raise RuntimeError("receipt lost")
        with self.assertRaisesRegex(RuntimeError, "receipt lost"):
            with maint_service.listener(test_root(), record=reject):
                self.fail("unconfirmed listener handed to caller")
        self.assertTrue(rows[-1]["exited"])
        self.assertEqual(rows[-1]["state"], "closed")
        with patch.object(maint_service, "_after", return_value="unknown"):
            with maint_service.listener(test_root(), record=rows.append):
                pass
        self.assertEqual(rows[-1]["state"], "unknown")
        with self.assertRaises(ValueError):
            with maint_service.listener(new_fixture(), record=rows.append):
                self.fail("wrong root")

    def test_wildcard_takeover_and_pid_reuse_do_not_authorize_action(self):
        for owner, expected in [(42,"replaced"), (88,"unknown")]:
            output = f"p{owner}\nn*:12345\n".encode()
            sample = subprocess.CompletedProcess([], 0, output, b"")
            with patch("maint_service.subprocess.run", return_value=sample):
                self.assertEqual(maint_service._after(12345, 88), expected)

    def test_new_owner_preserved(self):
        rows = []
        probe = maint_service._after
        with socket.socket() as new_owner:
            def replace(port, pid):
                new_owner.bind(("127.0.0.1", port))
                new_owner.listen(1)
                return probe(port, pid)
            with patch.object(maint_service, "_after", side_effect=replace):
                with maint_service.listener(test_root(), record=rows.append):
                    pass
            self.assertEqual(rows[-1]["state"], "replaced")
            self.assertTrue(rows[-1]["exited"])
            new_owner.settimeout(1)
            with socket.create_connection(new_owner.getsockname(), timeout=1):
                new_owner.accept()[0].close()


if __name__ == "__main__":
    unittest.main()
