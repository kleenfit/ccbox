"""Orca 1.4.312 startup receipts, before the new terminal runs its Agent."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
from grant_binding import bind
from grant_dispatch import failed_start
from worktree_host import Host, Refused, selector


class Binding(unittest.TestCase):
    def setUp(self):
        # Git checks belong to worktree_host / worktree_dispatch and are exercised
        # with real checkouts in test_reuse. Here vary each stage of Orca startup.
        self.heads = self.patched("grant_binding.check_heads")
        self.target = self.patched("worktree_dispatch.target")
        self.prepare()

    def patched(self, name):
        p = patch(name)
        self.addCleanup(p.stop)
        return p.start()

    def prepare(self, mode="current", agent="claude"):
        main = "/modules/示例库"
        parent = "repo::" + main
        path = main if mode == "current" else "/modules/索引 树"
        tree = "repo::" + path
        self.host = Mock(spec=Host, runtime="local_runtime", tree=parent, project=main,
                         instance="lead:initial", repo="repo", handle="term_leader")
        self.host.show.return_value = dict(id=tree, parentWorktreeId=parent)
        self.expected = None
        if mode == "existing":
            self.expected = dict(id=tree, branch="refs/heads/catalog", path=path,
                                 instanceId="catalog", dev=1, ino=32)
            self.target.return_value = dict(self.expected)
            mode = selector(self.expected)
        self.opts = {"--worktree": mode, "--agent": agent}
        self.uuid = str(uuid4())
        self.term = "term_fresh"
        self.agent = "agy" if agent == "antigravity" else agent
        self.path = path
        self.req = dict(requestId=self.uuid, method="orchestration.workerStart", state="pending",
                        receipt=dict(accepted=dict(dispatchId="ctx_new", taskId="task_new")))
        self.dispatch = dict(id="ctx_new", runId="run_one", taskId="task_new", status="pending",
                             retryOfDispatchId=None, followUpOf=None, capabilityRevokedAt=None,
                             assigneeHandle=None, processIncarnation=None, hostScope=None)
        self.owner = dict(id="run_one", coordinator_handle=self.host.handle)
        self.resource = dict(terminalHandle=self.term, originDispatchId="ctx_new", ownerDispatchId="ctx_new",
                             endpointId=self.host.runtime, endpointIncarnation="pty:fresh",
                             priorOwnerDispatchIds=[], ownershipState="owned",
                             releaseState="not_requested", worktreeId=tree)
        self.terminal = dict(handle=self.term, connected=True, orphaned=False, executionHostId="local",
                             worktreeId=tree, worktreePath=path, ptyId="pty", incarnationId="fresh")
        self.start = dict(agent=agent, terminal=None, mode=dict(mode="terminal"), baseBranch=None,
                          launch=dict(requested=dict(agent=agent, model=None, effort=None),
                                      effective=dict(agent=agent)), name=None, repo=None,
                          worktree=mode, resolvedWorktreeId=tree, setup="not_applicable",
                          setupSource="existing_worktree")
        self.placement = dict(kind="worktree", action="reused", id=tree)
        self.created = dict(kind="terminal", role="agent", action="created", id=self.term)
        self.setup = dict(kind="setup", state="not_applicable", action="not_applicable")
        if mode == "new-child":
            self.opts.update({"--name": "catalog", "--setup": "skip"})
            self.start.update(name="catalog", repo="repo", resolvedWorktreeId=None, setup="skip",
                              setupSource="explicit_request")
            self.placement.update(action="created_child", hostScope='{"kind":"local","hostId":"local"}')
            self.setup.update(action="skip", requested="skip", effective="skip", state="not_configured",
                              source="explicit_request")
        self.worker = dict(dispatchId="ctx_new", runtimeEpoch=self.host.runtime, state="starting",
                           stage="terminal_readying", worktreeId=tree, agentTerminalHandle=self.term,
                           setupState=self.setup["state"], effects=[self.placement, self.setup, self.created],
                           startOptions=self.start)
        self.info = dict(dispatch=self.dispatch, worker=self.worker, terminalResource=self.resource,
                         observation=dict(status="identity_changed", exactWorker=False))
        responses = {
            ("orchestration", "request-show", "--request", self.uuid, "--full"): self.req,
            ("orchestration", "worker-show", "--dispatch", "ctx_new", "--full"): self.info,
            ("orchestration", "run-show", "--id", "run_one", "--full"): dict(run=self.owner),
            ("terminal", "show", "--terminal", self.term): dict(terminal=self.terminal),
        }
        self.host.call.side_effect = lambda *args: responses[args]

    def bind(self):
        return bind(self.host, self.uuid, self.opts, self.term, self.path, self.agent, self.expected)

    def denied(self, obj, **changes):
        for key, value in changes.items():
            with self.subTest(key=key, value=value), patch.dict(obj, {key: value}):
                with self.assertRaises(Refused):
                    self.bind()

    def test_agent_and_placement_matrix(self):
        for mode in ("current", "new-child", "existing"):
            for agent in ("claude", "codex", "antigravity", "cursor"):
                with self.subTest(mode=mode, agent=agent):
                    self.prepare(mode, agent)
                    result = dict(dispatch="ctx_new", task="task_new", run="run_one", terminal=self.term,
                                  incarnation="pty:fresh", tree="repo::" + self.path)
                    self.assertEqual(self.bind(), result)
                    self.assertEqual(self.bind(), result)
                    self.assertEqual(self.host.refresh.call_count, 2)
                    self.assertEqual(self.host.check_terminal.call_count, 2)

    def test_model_and_effort_pinned_for_each_agent_and_checkout(self):
        import model_choices
        import org_recovery
        for mode in ("current","new-child","existing"):
            for agent in ("claude","codex","antigravity","cursor"):
                with self.subTest(mode=mode,agent=agent):
                    self.prepare(mode,agent)
                    self.opts.update({"--model":"fixture-v1"})
                    if agent != "cursor":
                        self.opts["--effort"]="high"
                    selection=model_choices.selected(self.opts,native=True)
                    self.start["launch"]["requested"].update(selection)
                    self.start["launch"]["effective"].update(selection)
                    actual=model_choices.independent(self.opts,[])
                    proof=org_recovery.metadata(agent,"fixture",True,None,[],[],actual)
                    model_choices.match_launch(proof,selection,self.start["launch"]["effective"])
                    self.assertEqual(self.bind()["terminal"],self.term)
                    self.denied(self.start["launch"]["requested"],model="swapped",effort="low")
                    with self.assertRaises(Refused):
                        model_choices.match_launch(dict(proof,model="other"),selection)
                    if mode=="new-child":
                        self.denied(self.setup,effective="run")

    def test_request_and_dispatch(self):
        self.denied(self.req, state="completed", method="orchestration.send", requestId="wrong", receipt={})
        self.denied(self.req["receipt"]["accepted"], taskId="another", dispatchId="ctx_other")
        self.denied(self.info, handedOnTo="ctx_next", server="remote", coordinatedFrom="peer")
        self.denied(self.dispatch, id="other", status="active", followUpOf="old", capabilityRevokedAt=1,
                    assigneeHandle="term_other", processIncarnation="pty:old",
                    hostScope=dict(kind="local", hostId="other"))
        self.denied(self.owner, id="other", coordinator_handle="term_other")

    def test_failed_before_permission_grant_requires_exit_and_an_empty_checkout(self):
        self.prepare("existing")
        record = dict(tree=self.expected, leader=self.host.handle, session=self.host.instance,
                      runtime=self.host.runtime, grant=self.uuid, agent="claude", run="run_one",
                      task=None, retry=None, prior=[])
        self.req.update(state="completed", receipt=dict(dispatchId="ctx_new", runId="run_one",
                                                       taskId="task_new", effects=self.worker["effects"]))
        self.dispatch["status"] = "failed"
        self.worker.update(state="failed", stage="agent_readiness")
        exited = self.patched("worktree_dispatch.confirm_exit")
        idle = self.patched("worktree_dispatch.idle")
        cid = self.patched("grant_dispatch.cid_for")
        cid.return_value = "a" * 64
        with self.assertRaises(Refused):
            failed_start(self.host, "ctx_new", record)
        cid.return_value = ""
        idle.return_value = [self.term]
        with self.assertRaises(Refused):
            failed_start(self.host, "ctx_new", record)
        idle.return_value = []
        result = failed_start(self.host, "ctx_new", record)
        self.assertEqual(result["terminal"], self.term)
        exited.assert_called_with(self.host, self.resource)
        self.worker["stage"] = "settled"
        with self.assertRaises(Refused):
            failed_start(self.host, "ctx_new", record)

    def test_retry_and_launch_options(self):
        self.opts.update({"--task": "task_new", "--retry-of": "ctx_old", "--run": "run_one",
                          "--model": "model1", "--effort": "high"})
        self.dispatch.update(retryOfDispatchId="ctx_old")
        self.start["launch"]["requested"].update(model="model1", effort="high")
        self.bind()
        self.denied(self.opts, **{k: "other" for k in self.opts})
        self.denied(self.start, terminal="term_old", resolvedWorktreeId=None, mode=dict(mode="chat"),
                    agent="codex", setupSource="explicit_request")
        self.denied(self.start["launch"]["effective"], agent="cursor")

    def test_new_terminal_only(self):
        self.denied(self.worker, runtimeEpoch="old", state="ready", stage="accepted", agentTerminalHandle="other",
                    effects=self.worker["effects"] + [self.created])
        self.denied(self.created, action="reused", id="term_old", role="setup")
        self.denied(self.resource, endpointId="old", endpointIncarnation="pty:old", priorOwnerDispatchIds=["old"],
                    releaseState="released", ownerDispatchId="other", originDispatchId="other", worktreeId="old")
        self.denied(self.terminal, executionHostId="remote", connected=False, orphaned=True, incarnationId="old",
                    worktreeId="other", worktreePath="/modules/other")
        self.host.check_terminal.side_effect = Refused("revoked")
        with self.assertRaises(Refused):
            self.bind()

    def test_precise_tree_replaced(self):
        self.prepare("existing")
        self.denied(self.target.return_value, ino=33, dev=2, branch="refs/heads/new", instanceId="new")
        self.denied(self.placement, action="created_child", id="repo::/other")
        self.expected = None
        with self.assertRaises(Refused):
            self.bind()

    def test_child_requires_original_parent_and_skipped_setup(self):
        self.prepare("new-child")
        self.setup["state"] = self.worker["setupState"] = "skipped"
        self.bind()
        self.denied(self.host.show.return_value, parentWorktreeId="other")
        self.denied(self.placement, hostScope=dict(kind="local", hostId="other"), action="reused")
        self.denied(self.setup, effective="run", source="project", terminalHandle="term_setup", state="running")
        self.denied(self.start, repo="other", name="other", setup="run", resolvedWorktreeId="old")


if __name__ == "__main__":
    unittest.main()
