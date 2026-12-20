"""Offline evidence required for an exited tab or a failed, never assigned Dispatch."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
import worktree_dispatch as runtime
from worktree_host import Refused, selector


class Host:
    """Only the read operations used to check ownership are implemented."""

    repo = "demo"
    tree = "demo::/main"
    handle = "term_leader"
    instance = "leader-pty:original"
    runtime = "epoch"
    dispatch = "ctx_stopped"
    terminal = "term_initial"
    target = dict(id="demo::/索引 树", path="/索引 树", instanceId="catalog",
                  branch="refs/heads/catalog", dev=10, ino=123)

    def __init__(self, store):
        self.store = self.priv = store
        self.calls = []
        self.tabs, self.agents, self.cids = [], [], []
        self.run = dict(id="run_demo", coordinator_handle=self.handle)
        self.show = dict(handle=self.terminal, ptyId="child-pty", incarnationId="first",
                         executionHostId="local")
        self.read = dict(handle=self.terminal, status="exited")
        self.record = dict(tree=dict(self.target), leader=self.handle, session=self.instance,
                           runtime=self.runtime, dispatch=self.dispatch, run=self.run["id"],
                           task="task_demo", prior=[], agent="codex")
        key = self.target["id"]
        self.info = dict(
            dispatch=dict(id=self.dispatch, taskId=self.record["task"], runId=self.run["id"],
                          hostScope=None, status="failed", assigneeHandle=None,
                          processIncarnation=None, capabilityRevokedAt="2025-02-01T01:02:03Z",
                          lastFailure="stopped", retryOfDispatchId=None, followUpOf=None),
            worker=dict(dispatchId=self.dispatch, state="stopped", stage="process_stopped",
                        runtimeEpoch=self.runtime, agentTerminalHandle=self.terminal,
                        worktreeId=key, residualResources=[],
                        effects=[dict(kind="worktree", id=key, action="reused"),
                                 dict(kind="setup", action="not_applicable"),
                                 dict(kind="terminal", role="agent", id=self.terminal, action="created")],
                        startOptions=dict(worktree=selector(self.target), resolvedWorktreeId=key,
                                          agent="codex", terminal=None, setup="not_applicable",
                                          setupSource="existing_worktree")),
            terminalResource=dict(id="resource", terminalHandle=self.terminal, worktreeId=key,
                                  ownerDispatchId=self.dispatch, originDispatchId=self.dispatch,
                                  endpointIncarnation="child-pty:first", endpointId=self.runtime,
                                  priorOwnerDispatchIds=[], releaseState="released", retainedReason=None,
                                  ownershipState="released", releaseCompletedAt="2025-02-01T01:02:06Z",
                                  releaseError=None),
            observation=dict(status="identity_changed", exactWorker=False),
            handedOnTo=None, coordinatedFrom=None)

    def guard(self):
        pass

    def check_terminal(self):
        self.calls.append("check-leader")

    def resolve(self, value):
        if value != selector(self.target):
            raise Refused("unknown checkout")
        return self.target["id"]

    def call(self, cmd, sub, *args):
        self.calls.append(cmd + " " + sub)
        if (cmd, sub) == ("orchestration", "worker-show"):
            assert args == ("--dispatch", self.dispatch, "--full")
            return self.info
        if (cmd, sub) == ("orchestration", "run-show"):
            assert args == ("--id", self.run["id"], "--full")
            return {"run": self.run}
        if cmd == "terminal" and sub in ("read", "show"):
            assert args[:2] == ("--terminal", self.terminal)
            return {"terminal": getattr(self, sub)}
        if cmd in ("terminal", "agent") and sub == "list":
            assert args[:2] == ("--worktree", selector(self.target))
            items = self.tabs if cmd == "terminal" else self.agents
            return {"truncated": False, "totalCount": len(items), cmd + "s": items,
                    "hostScope": {"hostIds": ["local"], "omittedHostIds": []}}
        raise AssertionError(f"unexpected command {cmd} {sub}")

    def tab(self, **changes):
        row = dict(handle="term_preexisting", worktreeId=self.target["id"],
                   worktreePath=self.target["path"], executionHostId="local", orphaned=False,
                   connected=False, writable=False, verdict="exited", ptyId=None, incarnationId=None)
        row.update(changes)
        return row

    def docker(self, host, *args):
        assert host is self and args[:3] == ("ps", "-q", "--no-trunc")
        assert "label=ccbox.project=" + self.target["path"] in args
        self.calls.append("docker ps")
        return "\n".join(self.cids)


class Runtime(unittest.TestCase):
    def setUp(self):
        self.host = h = Host(new_fixture())
        for mock in [patch.object(runtime, "docker", h.docker),
                     patch.object(runtime, "target", return_value=h.target),
                     patch("subprocess.run", side_effect=AssertionError("offline only"))]:
            mock.start()
            self.addCleanup(mock.stop)

    def pending(self):
        h = self.host
        data = dict(repoId=h.repo, workers={}, pending={h.target["id"]: h.record})
        runtime.persist(h, data)
        return data

    def verify(self):
        h = self.host
        return runtime.verify(h, selector(h.target), h.dispatch)

    def blocked(self):
        before = self.pending()
        with self.assertRaises(Refused):
            self.verify()
        self.assertEqual(runtime.registry(self.host), before)

    def test_display_tab_is_idle_but_its_handle_stays_excluded(self):
        h = self.host
        h.tabs = [h.tab(), h.tab(handle="term_shell", connected=True, writable=True,
                                 verdict="live", ptyId="shell", incarnationId="initial")]
        self.assertEqual(runtime.idle(h, h.target), ["term_preexisting", "term_shell"])
        self.assertEqual(h.calls, ["terminal list", "agent list", "docker ps"])
        h.record["prior"] = [h.terminal]
        self.blocked()

    def test_display_tab_requires_every_inert_field(self):
        h = self.host
        for key, value in [("verdict", "lost"), ("writable", True), ("connected", True),
                           ("ptyId", "replacement"), ("incarnationId", "changed"),
                           ("executionHostId", "remote"), ("worktreeId", "foreign"),
                           ("worktreePath", "/elsewhere"), ("orphaned", True),
                           ("agentIdentity", {"agent": "codex"})]:
            with self.subTest(key=key):
                h.tabs = [h.tab(**{key: value})]
                with self.assertRaises(Refused):
                    runtime.idle(h, h.target)

    def test_display_tab_does_not_mask_actual_activity(self):
        h = self.host
        h.tabs = [h.tab()]
        for attr, occupant in [("agents", {"id": "other"}), ("cids", "b" * 64)]:
            with self.subTest(attr=attr):
                with patch.object(h, attr, [occupant]), self.assertRaises(Refused):
                    runtime.idle(h, h.target)

    def test_never_assigned_is_only_archived_and_replays_cannot_control(self):
        h = self.host
        h.tabs = [h.tab()]
        self.pending()
        result = self.verify()
        self.assertTrue(result["verified"])
        self.assertTrue(result["released"])
        self.assertEqual(result["state"], "stopped")
        after = runtime.registry(h)
        self.assertEqual(after["pending"], {})
        self.assertEqual(after["workers"], {})
        failed = after["failedStarts"][h.dispatch]
        self.assertTrue(failed["neverAssigned"] and failed["released"])
        self.assertEqual(failed["terminal"], h.terminal)
        self.assertEqual(failed["incarnation"], "child-pty:first")
        for evidence in ("orchestration run-show", "terminal show", "terminal read",
                         "terminal list", "agent list", "docker ps", "check-leader"):
            self.assertIn(evidence, h.calls)
        h.calls.clear()
        with self.assertRaises(Refused):
            self.verify()
        for op in ("send", "worker-stop", "worker-keep-open", "worker-release", "retry",
                   "supplement", "fence", "after"):
            with self.subTest(op=op), self.assertRaises(Refused):
                runtime.bound(h, op, h.dispatch, "f" * 64)
        self.assertEqual(h.calls, [])
        self.assertEqual(runtime.registry(h), after)

    def test_never_assigned_is_rejected_in_every_non_archive_path(self):
        h = self.host
        for op in (None, "send", "worker-stop", "worker-release", "retry", "fence", "supplement"):
            with self.subTest(op=op), self.assertRaises(Refused):
                runtime.observe(h, h.dispatch, h.record, new=True, closing=True, op=op)
        for new, closing in ((False, True), (True, False)):
            with self.subTest(new=new, closing=closing), self.assertRaises(Refused):
                runtime.observe(h, h.dispatch, h.record, new=new, closing=closing, op="retire")
        h.record.pop("dispatch")
        self.blocked()  # no original receipt

    def test_archive_requires_separate_exit_and_occupancy_proof(self):
        h = self.host
        h.info["observation"]["status"] = "missing"
        with patch.dict(h.show, incarnationId="other"):
            self.blocked()
        with patch.dict(h.show, executionHostId="remote"):
            self.blocked()
        with patch.dict(h.read, status="running"):
            self.blocked()
        with patch.object(h, "tabs", [h.tab(handle=h.terminal)]):
            self.blocked()  # an inert tab alone cannot prove release of that same Dispatch
        with patch.object(h, "agents", [{"id": "another"}]):
            self.blocked()
        with patch.object(h, "cids", ["e" * 64]):
            self.blocked()

    def test_archive_requires_unambiguous_revocation_and_no_previous_owner(self):
        h = self.host
        dispatch, resource = h.info["dispatch"], h.info["terminalResource"]
        for field, source in (("capabilityRevokedAt", dispatch), ("releaseCompletedAt", resource)):
            for value in (None, True, 1, "", "  ", "time\n"):
                with self.subTest(field=field, value=value), patch.dict(source, {field: value}):
                    self.blocked()
        for owners in (None, False, "", {}, ["ctx_prior"]):
            with self.subTest(owners=owners), patch.dict(resource, priorOwnerDispatchIds=owners):
                self.blocked()
        with patch.dict(resource, releaseError="identity_unproven"):
            self.blocked()
        with patch.dict(dispatch, followUpOf="ctx_prev"), patch.dict(h.record, previous="ctx_prev"):
            self.blocked()  # a matching historical record is still not a first assignment

    def test_archive_requires_exact_owner_stage_placement_and_release(self):
        h = self.host
        for obj, bad in [
            (h.record, dict(leader="term_other", session="other", dispatch="ctx_other",
                            runtime="other", run="run_other", task="task_other", previous="older")),
            (h.run, dict(coordinator_handle="term_other")),
            (h.info, dict(handedOnTo="ctx_next", server="remote", coordinatedFrom="remote")),
            (h.info["dispatch"], dict(id="ctx_other", status="succeeded", capabilityRevokedAt=None,
                                      lastFailure="unknown", processIncarnation="different",
                                      hostScope={"kind": "remote", "hostId": "remote"},
                                      retryOfDispatchId="ctx_prior", followUpOf="ctx_before")),
            (h.info["worker"], dict(dispatchId="ctx_other", state="failed", stage="active",
                                    worktreeId="other", agentTerminalHandle="term_other",
                                    effects=[], runtimeEpoch="other")),
            (h.info["worker"]["startOptions"], dict(worktree="current", agent="cursor",
                                                    resolvedWorktreeId="other", terminal="term_old",
                                                    setup="run", setupSource="inferred")),
            (h.info["worker"]["effects"][2], dict(action="reused", id="term_other")),
            (h.info["terminalResource"], dict(ownershipState="owned", releaseState="release_pending",
                                              retainedReason="user_kept", originDispatchId="ctx_old",
                                              ownerDispatchId="ctx_other", worktreeId="other",
                                              priorOwnerDispatchIds=["ctx_old"], releaseCompletedAt=None,
                                              endpointId="other", endpointIncarnation="child-pty:reused")),
            (h.info["observation"], dict(status="live", terminalHandle="term_other")),
        ]:
            for key, value in bad.items():
                with self.subTest(key=key, value=value), patch.dict(obj, {key: value}):
                    self.blocked()
        with patch.dict(h.record, grant="grant_test"):
            with self.assertRaises(Refused):
                runtime.observe(h, h.dispatch, h.record, new=True, closing=True, op="retire")


if __name__ == "__main__":
    unittest.main()
