"""Real Git, bridge and shim. Simulate only Orca, Docker and the agent's work."""
from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from worktree_lab import Lab, tree

START = ("orchestration", "worker-start")


class ReuseLab(Lab):
    def wt(self, *args, **options):
        return json.loads(self.call("worktree", *args, "--json", **options).stdout)

    def start(self, target, agent="claude", *args, **options):
        if "--task" not in args and "--spec-file" not in args:
            args = (*args, "--spec", "复核并继续")
        return self.call(*START, "--worktree", target, "--agent", agent, *args, "--json", **options)

    def starts(self):
        return [args for args in self.calls() if tuple(args[:2]) == START]

    def other_leader(self, checkout):
        state = self.state()
        handle = state["runs"]["run_B"]
        state["otherTerminals"] = {
            handle: dict(state["terminal"], handle=handle, incarnationId="second",
                         worktreeId=f"test::{checkout}", worktreePath=str(checkout))
        }
        self.save(state)
        env = dict(self.env, ORCA_TERMINAL_HANDLE=handle, CCBOX_ORCA_DIR=str(self.lab / "relay-other"))
        self.start_bridge(self.lab / "priv-other", env, lead=True, project=checkout, cid="b" * 64)
        return env

    def finish(self, dispatch, outcome="succeeded", check_role=False):
        record = self.state()["dispatches"][dispatch]
        child = Path(record["worktreeId"].split("::", 1)[1])
        self.assertIn(self.lab, child.resolve(strict=True).parents)
        handle = record["terminal"]
        env = dict(self.env, ORCA_TERMINAL_HANDLE=handle,
                   CCBOX_ORCA_DIR=str(self.lab / ("relay-" + handle)))
        if not record.get("previous"):
            self.start_bridge(self.lab / ("priv-" + handle), env, project=child, cid=record["cid"])
        if check_role:
            self.start(record["worktreeId"], code=126, env=env)
            for op in ("list", "create", "dispatch-verify"):
                self.call("worktree", op, code=126, env=env)
        # A test agent leaves a small piece of work in its actual assigned checkout.
        with (child / "交付.txt").open("a") as file:
            print(record["agent"], dispatch, outcome, file=file)
        self.call("orchestration", "send", "--type", "worker_done", "--outcome", outcome,
                  "--subject", "交付报告", "--dispatch-id", dispatch, "--task-id", record["taskId"],
                  "--body", "已交付", "--files-modified", "交付.txt", "--to", "term_wrong", "--json", env=env)

    def release(self, dispatch, env=None):
        result = self.call("orchestration", "worker-release", "--dispatch", dispatch, "--json", env=env)
        self.assertEqual(json.loads(result.stdout)["result"]["state"], "released")
        record = self.state()["dispatches"][dispatch]
        self.assertNotIn(record["cid"], (self.lab / "containers").read_text())
        self.assertTrue(Path(record["worktreeId"].split("::", 1)[1], "交付.txt").is_file())


class Modules(ReuseLab):
    initial = ()

    def apply(self, plan):
        self.wt("apply", "--plan", plan["plan"])
        self.assertTrue(self.wt("verify", "--plan", plan["plan"])["verified"])

    def test_two_leaders_eight_long_lived_trees(self):
        root = self.project / ".claude/worktrees"
        root.mkdir(parents=True)
        orca = self.lab / "Orca 工作树"
        orca.mkdir()
        branches = ["catalog", "paging", "parser", "renderer", "validation"]
        names = ["索引", "分页器", "解析器", "渲染器", "校验器"]
        for branch, name in [("modules", "组件层"), *zip(branches[:4], names)]:
            self.git("worktree", "add", "-q", "-b", branch, str(root / ("原 " + name)), "main")
        self.git("commit", "-qm", "语法第一版", "--allow-empty", cwd=root / "原 解析器")
        base = self.git("rev-parse", "parser")
        self.git("commit", "-qm", "语法第二版", "--allow-empty", cwd=root / "原 解析器")
        self.assertNotIn(base, [self.git("rev-parse", b) for b in ("main", "parser")])

        listing = self.wt("list")
        rows = {r["branch"].removeprefix("refs/heads/"): r for r in listing["worktrees"]}
        self.assertEqual(set(rows), {"main", "modules", *branches[:4]})
        config = self.lab.parent / ".config/ccbox/worktrees" / listing["configKey"]
        roots = config / "roots.json"
        roots.write_text(json.dumps(dict(repoId="test", default="orca",
                                         roots=dict(orca=str(orca), project=str(root)))))
        roots.chmod(0o600)
        layer = rows["modules"]
        groups = {"2 组件层": dict(parent=layer["selector"], prefixes=["unit-"])}
        (config / "groups.json").write_text(json.dumps(dict(repoId="test", groups=groups)))
        rows["validation"] = self.wt("create", "--name", "unit-校验器", "--branch", "validation",
                               "--base-branch", "main", "--layout", "project")
        export = self.wt("create", "--name", "导出 包", "--branch", "export", "--base-branch", base,
                         "--parent-worktree", layer["id"])
        self.assertEqual(rows["validation"]["head"], self.git("rev-parse", "main"))
        self.assertEqual(rows["validation"]["parentWorktreeId"], layer["id"])
        self.assertEqual(export["head"], base)
        self.assertEqual(export["parentWorktreeId"], layer["id"])
        self.assertFalse(self.state()["dispatches"])
        self.assertFalse(self.starts())
        for b, name in (("main", "1 通用层"), ("modules", "2 组件层")):
            self.apply(self.wt("set", "--worktree", rows[b]["id"], "--display-name", name))
        self.apply(self.wt("set", "--worktree", export["selector"], "--display-name", "3 导出层",
                           "--no-parent"))
        table = "分组\t默认\t建议显示名\t工作树\t分支\t路径\n"
        for i, (b, label) in enumerate(zip(branches, names), 1):
            row = rows[b]
            table += f"2 组件层\t展开\t2.{i} {label}\t{row['selector']}\t{b}\t{row['path']}\n"
        self.apply(self.wt("preview", "--body-file", "-", stdin=table))
        arranged = self.wt("list")["worktrees"]
        self.assertEqual({r["displayName"] for r in arranged},
                         {"1 通用层", "2 组件层", "3 导出层", *[f"2.{i} {n}" for i, n in enumerate(names, 1)]})
        for r in arranged:
            self.assertEqual(r["parentWorktreeId"], layer["id"] if r["displayName"].startswith("2.") else None)
        original = self.git("worktree", "list", "--porcelain", "-z")
        self.assertEqual(original.count("worktree "), 8)
        self.assertEqual(set(self.git("branch", "--format=%(refname:short)").splitlines()),
                         {"main", "modules", "export", *branches})

        first = self.start(rows["catalog"]["id"], "claude", "--model", "opus", "--run", "run_A", "--keep-open")
        second = self.start(rows["parser"]["selector"], "codex", "--model", "model-1", "--effort", "high",
                            "--spec-file", "-", "--keep-open", stdin="检查语法\n给出交付")
        dispatched = [json.loads(res.stdout)["result"]["dispatchId"] for res in (first, second)]
        self.assertEqual(self.state()["dispatches"][dispatched[1]]["spec"], "检查语法\n给出交付")
        for d, branch in zip(dispatched, ["catalog", "parser"]):
            self.assertEqual(self.state()["dispatches"][d]["worktreeId"], rows[branch]["id"])
            self.finish(d, check_role=branch == "catalog")
        self.assertEqual(self.state()["reports"], ["term_lead", "term_lead"])
        for d in dispatched:
            worker = self.call("orchestration", "worker-show", "--dispatch", d, "--full", "--json")
            self.assertEqual(json.loads(worker.stdout)["result"]["worker"]["state"], "succeeded")
            self.release(d)
        self.assertEqual(self.git("worktree", "list", "--porcelain", "-z"), original)
        self.assertFalse((self.priv / "f.1").exists())
        (self.priv / "lead").unlink()
        other = self.other_leader(self.project)
        catalog = self.wt("show", "--worktree", rows["catalog"]["id"], env=other)
        self.assertEqual(catalog["selector"], rows["catalog"]["selector"])
        result = self.start(catalog["selector"], "codex", "--keep-open", env=other)
        last = json.loads(result.stdout)["result"]["dispatchId"]
        self.finish(last)
        self.assertEqual(self.state()["reports"][-1], "term_other")
        self.release(last, env=other)
        self.assertEqual((Path(catalog["path"]) / "交付.txt").read_text().splitlines(),
                         [f"claude {dispatched[0]} succeeded", f"codex {last} succeeded"])
        self.assertEqual(self.git("worktree", "list", "--porcelain", "-z"), original)
        self.assertEqual(self.wt("list", env=other)["worktrees"], arranged)
        self.assertEqual(len(self.starts()), 3)
        for call, b in zip(self.starts(), ["catalog", "parser", "catalog"]):
            self.assertEqual(call[call.index("--worktree") + 1], rows[b]["selector"])
            self.assertFalse({"--terminal", "--setup", "--repo", "--group", "--name"}.intersection(call))
        self.assertIn("opus", self.starts()[0])
        self.assertIn("high", self.starts()[1])
        for file in (self.lab / "bridge.log", config / "dispatches.json"):
            self.assertNotIn("复核并继续", file.read_text())
            self.assertNotIn("检查语法", file.read_text())


class Dispatch(ReuseLab):
    initial = ("legacy", "other")

    def setUp(self):
        super().setUp()
        self.key = self.wid("legacy")

    def test_only_exact_authorized_targets_and_arguments(self):
        for target in ("active", "name:legacy", "branch:legacy", "path:" + str(self.lab / "legacy"),
                       "folder:legacy", "identity:wt2:remote:i-legacy", self.key + "/../other",
                       self.key.replace("test::", "other::"), "test", "term_lead"):
            self.start(target, code=126)
        for args in (("--worktree", "current"), ("--name", "extra"), ("--group", "group"),
                     ("--setup", "run"), ("--terminal", "term_lead"), ("--on", "other"),
                     ("--retry-request", "stale"), ("--run", "run_B"), ("--task", "task_unknown")):
            self.start(self.key, "codex", *args, code=126)
        self.start(self.key, "untrusted", code=126)
        (self.priv / "lead").unlink()
        self.start(self.key, code=126)
        self.assertFalse(self.starts())
        (self.priv / "lead").touch()
        self.start("id:" + self.key, "cursor")
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(self.state()["dispatches"]["ctx_1"]["agent"], "cursor")

    def test_broken_git_and_orca_identities(self):
        base = self.state()
        for change in (dict(removing=True), dict(prunable=True), dict(branch="refs/heads/main"),
                       dict(identity=None), dict(executionHostId="ssh:server"), dict(hostId="remote"),
                       dict(environment=dict(id="external")), dict(head="0" * 40)):
            with self.subTest(change=change):
                state = copy.deepcopy(base)
                state["trees"][self.key].update(change)
                self.save(state)
                self.start(self.key, code=126)
        foreign = self.lab / "foreign"
        self.git("init", "-q", "-b", "other", str(foreign))
        self.git("commit", "-qm", "foreign", "--allow-empty", cwd=foreign)
        state = copy.deepcopy(base)
        t = tree(foreign, "foreign")
        state["trees"][t["id"]] = dict(t, head=self.git("rev-parse", "HEAD", cwd=foreign))
        self.save(state)
        self.start(t["id"], code=126)
        self.save(base)
        reverse = self.project / ".git/worktrees/legacy/gitdir"
        original = reverse.read_bytes()
        reverse.write_text(str(self.lab / "other/.git") + "\n")
        self.start(self.key, code=126)
        reverse.write_bytes(original)
        link = self.lab / "legacy/.git"
        link.rename(link.with_suffix(".save"))
        link.symlink_to(link.with_suffix(".save"))
        self.start(self.key, code=126)
        link.unlink()
        link.with_suffix(".save").rename(link)
        for fault in ("truncated", "wrong-runtime", "revoke"):
            self.save(dict(base, fault=fault))
            self.start(self.key, code=126)
        self.assertFalse((self.priv / "lead").exists())
        self.assertFalse(self.starts())

    def test_busy_and_incomplete_results_do_not_trigger_takeover(self):
        base = self.state()
        busy = dict(base["terminal"], worktreeId=self.key, worktreePath=str(self.lab / "legacy"),
                    handle="term_busy", agentIdentity="codex")
        for fields in (dict(fault="terminal-truncated"), dict(fault="agent-truncated"),
                       dict(terminals=[busy]), dict(agents=[dict(kind="chat", state="working",
                                                                  agent="codex", worktreeId=self.key)])):
            with self.subTest(fields=fields):
                self.save(dict(base, **fields))
                self.start(self.key, code=126)
        self.save(base)
        container = self.lab / "containers"
        with container.open("a") as stream:
            print("c" * 64 + f" term_busy exits\t{self.lab / 'legacy'}\tcodex", file=stream)
        denial = self.start(self.key, code=126)
        self.assertIn("占用", denial.stderr)
        self.assertNotIn("private-preview", denial.stderr)
        self.assertIn("term_busy", container.read_text())
        self.assertNotIn("docker stop", (self.lab / "docker-calls.log").read_text())
        self.assertFalse(any(c[1] in ("send", "close", "worker-start", "worker-stop") for c in self.calls()))

    def test_hidden_duplicate_branch_and_git_lock(self):
        self.git("worktree", "lock", str(self.lab / "legacy"))
        self.start(self.key, code=126)
        self.git("worktree", "unlock", str(self.lab / "legacy"))
        self.git("worktree", "add", "-q", "--force", str(self.lab / "hidden"), "legacy")
        self.save(dict(self.state(), fault="hide-discovery"))
        self.start(self.key, code=126)
        self.assertFalse(self.starts())

    def test_stale_leader_and_pending_branch_with_a_new_address(self):
        old = self.git("rev-parse", "main")
        self.git("commit", "-qm", "changed while Orca cached the old head", "--allow-empty")
        self.start(self.key, code=126)
        self.git("update-ref", "refs/heads/main", old)
        self.save(dict(self.state(), fault="lost-start"))
        self.start(self.key, "codex", code=75)
        # An independent Git action frees the old branch and reuses it at a
        # different address. Neither a new ID nor a new inode cancels a claim.
        self.git("switch", "-qc", "moved", cwd=self.lab / "legacy")
        self.git("worktree", "add", "-q", str(self.lab / "relocated"), "legacy")
        self.save(dict(self.state(), fault=None))
        result = self.start(self.wid("relocated"), "claude", code=126)
        self.assertIn("禁止重派", result.stderr)
        self.assertEqual(len(self.starts()), 1)

    def test_current_and_new_child_still_release_after_targeted_dispatch(self):
        self.start(self.key, "claude", "--keep-open")
        self.finish("ctx_1")
        self.release("ctx_1")
        self.start("current", "codex", "--keep-open")
        self.finish("ctx_2")
        self.release("ctx_2")
        self.start("new-child", "codex", "--name", "new")
        self.finish("ctx_3")
        self.release("ctx_3")
        self.assertEqual(self.state()["reports"], ["term_lead"] * 3)
        self.assertEqual(len(self.starts()), 3)

    def test_predecessor_new_child_and_later_auto_release(self):
        self.start("new-child", "claude", "--name", "old")
        self.finish("ctx_1")
        self.release("ctx_1")
        target = self.wid("old")
        before = self.git("worktree", "list", "--porcelain", "-z")
        successor = self.other_leader(self.lab / "other")
        self.start(target, "codex", env=successor)
        self.finish("ctx_2")
        # Simulate Orca's normal grace-period close, without calling worker-release.
        state = self.state()
        state["dispatches"]["ctx_2"]["release"] = "released"
        self.save(state)
        self.start(target, "cursor", code=126)
        containers = self.lab / "containers"
        containers.write_text("".join(line for line in containers.read_text().splitlines(keepends=True)
                                       if not line.startswith(state["dispatches"]["ctx_2"]["cid"])))
        self.start(target, "cursor")
        self.assertEqual(len(self.starts()), 3)
        self.assertEqual(self.state()["reports"], ["term_lead", "term_other"])
        self.assertEqual(self.git("worktree", "list", "--porcelain", "-z"), before)
        self.assertEqual(self.state()["trees"][target]["parentWorktreeId"], self.wid("proj"))

    def test_racing_leaders_and_use_after_revocation(self):
        other = self.other_leader(self.lab / "other")
        self.save(dict(self.state(), fault="pause-start"))
        with ThreadPoolExecutor(1) as executor:
            launch = executor.submit(self.start, self.key, "antigravity")
            try:
                for _ in range(250):
                    if (self.lab / "starting").exists() or launch.done():
                        break
                    time.sleep(.02)
                self.assertTrue((self.lab / "starting").exists())
                self.start("identity:wt2:local:i-legacy", "cursor", code=126, env=other)
            finally:
                (self.lab / "continue").touch()
            launch.result()
        self.start(self.key, "cursor", code=126, env=other)
        self.start(self.key, code=126)
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(self.state()["dispatches"]["ctx_1"]["agent"], "antigravity")
        (self.priv / "lead").unlink()
        for env in (self.env, other):
            for action in ("worker-release", "worker-keep-open", "worker-stop"):
                self.call("orchestration", action, "--dispatch", "ctx_1", code=126, env=env)
        self.call("orchestration", "send", "--to", "dispatch:ctx_1", "--body", "cross", code=126, env=other)
        blocked = {"worker-stop", "worker-release", "worker-keep-open", "send", "close"}
        self.assertFalse(any(c[1] in blocked for c in self.calls()))

    def test_reconcile_lost_start_and_verify_after_release(self):
        self.save(dict(self.state(), fault="lost-start"))
        self.start(self.key, "claude", "--keep-open", code=75)
        self.save(dict(self.state(), fault=None))
        self.start(self.key, code=126)
        self.call("worktree", "dispatch-verify", "--worktree", self.wid("other"),
                  "--dispatch", "ctx_1", code=126)
        verified = self.wt("dispatch-verify", "--worktree", self.key, "--dispatch", "ctx_1")
        self.assertTrue(verified["verified"])
        self.assertEqual(len(self.starts()), 1)
        self.finish("ctx_1")
        self.release("ctx_1")
        self.assertTrue(self.wt("dispatch-verify", "--worktree", self.key, "--dispatch", "ctx_1")["released"])
        self.start(self.key, "codex")
        self.assertEqual(len(self.starts()), 2)

    def test_inconsistent_receipt_and_container_are_uncertain(self):
        for fault, target in (("bad-receipt", self.key), ("container-project", self.wid("other"))):
            with self.subTest(fault=fault):
                self.save(dict(self.state(), fault=fault))
                self.start(target, code=75)
                self.start(target, code=126)
        self.assertEqual(len(self.starts()), 2)
        self.assertNotIn("docker stop", (self.lab / "docker-calls.log").read_text())

    def test_claude_missing_agent_label_is_not_a_literal_placeholder(self):
        result = self.start(self.key, "claude", "--keep-open")
        dispatch = json.loads(result.stdout)["result"]["dispatchId"]
        verify = ("dispatch-verify", "--worktree", self.key, "--dispatch", dispatch)
        containers = self.lab / "containers"
        original = containers.read_text()
        suffix = f"\t{self.lab / 'legacy'}\t\n"
        self.assertEqual(original.count(suffix), 1)
        for label in ("<no value>", "codex", "0"):
            with self.subTest(label=label):
                containers.write_text(original.replace(suffix, suffix[:-1] + label + "\n"))
                self.call("worktree", *verify, code=126)
                self.call("orchestration", "worker-stop", "--dispatch", dispatch, code=126)
        self.assertFalse(any(c[1] == "worker-stop" for c in self.calls()))
        self.assertNotIn("docker stop", (self.lab / "docker-calls.log").read_text())
        containers.write_text(original)
        self.assertTrue(self.wt(*verify)["verified"])
        self.assertEqual(len(self.starts()), 1)

    def test_exit_needs_original_terminal_and_recovery_keeps_tree(self):
        self.start(self.key, "codex", "--keep-open")
        self.finish("ctx_1")
        self.save(dict(self.state(), fault="exit-replaced"))
        self.call("orchestration", "worker-release", "--dispatch", "ctx_1", code=75)
        self.start(self.key, "claude", code=126)
        self.save(dict(self.state(), fault="exit-identity"))
        result = self.wt("dispatch-verify", "--worktree", self.key, "--dispatch", "ctx_1")
        self.assertTrue(result["released"])
        self.start(self.key, "claude")
        self.assertEqual(len(self.starts()), 2)
        self.assertNotIn("docker stop", (self.lab / "docker-calls.log").read_text())

    def test_null_scope_needs_verified_start_options(self):
        self.save(dict(self.state(), fault="null-scope"))
        self.start(self.key, "claude")
        self.save(dict(self.state(), fault="null-scope-mismatch"))
        self.start(self.wid("other"), "codex", code=75)
        another = self.add("third")
        self.save(dict(self.state(), fault="remote-dispatch"))
        self.start(another, "codex", code=75)
        waiting = self.add("waiting")
        self.save(dict(self.state(), fault="starting"))
        result = self.start(waiting, "claude", code=75)
        dispatch = json.loads(result.stdout)["result"]["dispatchId"]
        self.start(waiting, code=126)
        state = self.state()
        state["dispatches"][dispatch]["state"] = "ready"
        self.save(dict(state, fault=None))
        verified = self.wt("dispatch-verify", "--worktree", waiting, "--dispatch", dispatch)
        self.assertTrue(verified["verified"])
        self.assertEqual(len(self.starts()), 4)

    def test_handoff_same_terminal_and_release(self):
        self.start(self.key, "codex", "--keep-open")
        self.finish("ctx_1")
        # A worker may advance HEAD without changing the branch or checkout identity.
        checkout = self.lab / "legacy"
        self.git("add", "交付.txt", cwd=checkout)
        self.git("commit", "-qm", "交付", cwd=checkout)
        state = self.state()
        state["trees"][self.key]["head"] = self.git("rev-parse", "legacy")
        self.save(dict(state, fault="handoff"))
        self.call("orchestration", "send", "--to", "dispatch:ctx_1", "--body", "补充复核", "--json")
        self.save(dict(self.state(), fault=None))
        self.call("orchestration", "worker-release", "--dispatch", "ctx_1", code=126)
        self.finish("ctx_2")
        self.release("ctx_2")
        self.start(self.key, "claude")
        self.assertEqual(self.git("show", "legacy:交付.txt"), "codex ctx_1 succeeded")
        self.assertEqual(len(self.starts()), 2)
        self.assertEqual(self.state()["reports"], ["term_lead", "term_lead"])

    def test_target_change_blocks_followup_reclaim_and_retry(self):
        self.start(self.key, "codex", "--keep-open")
        send = ("orchestration", "send", "--to", "dispatch:ctx_1", "--body", "继续")
        self.call(*send)
        self.call(*send, "--run", "run_B", code=126)
        state = self.state()
        for changed, op in ((dict(incarnation="replacement"), "worker-stop"),
                            (dict(worktreeId=self.wid("other")), "worker-keep-open"),
                            (dict(resource="wtr_other"), "worker-release"),
                            (dict(owner="ctx_other"), "send")):
            drift = copy.deepcopy(state)
            drift["dispatches"]["ctx_1"].update(changed)
            self.save(drift)
            if op == "send":
                self.call(*send, code=126)
            else:
                self.call("orchestration", op, "--dispatch", "ctx_1", code=126)
        drift = copy.deepcopy(state)
        drift["trees"][self.key] = dict(tree(self.lab / "legacy", "legacy"),
                                        head=state["trees"][self.key]["head"],
                                        instanceId="new", identity=dict(instanceId="new", executionHostId="local",
                                                                        key="wt2:local:new"))
        self.save(drift)
        self.call(*send, code=126)
        for op in ("worker-stop", "worker-release", "worker-keep-open"):
            self.call("orchestration", op, "--dispatch", "ctx_1", code=126)
            self.assertFalse(any(c[1] == op for c in self.calls()))
        self.assertEqual(sum(c[1] == "send" for c in self.calls()), 1)
        self.save(state)
        self.finish("ctx_1", outcome="failed")
        retry = ("--task", "task_1", "--retry-of", "ctx_1", "--run", "run_A")
        self.start(self.key, "codex", *retry, code=126)
        self.release("ctx_1")
        self.start(self.wid("other"), "codex", *retry, code=126)
        self.call(*START, "--agent", "codex", *retry, code=126)
        other = self.other_leader(self.lab / "other")
        self.call(*START, "--agent", "codex", *retry, code=126, env=other)
        self.start(self.key, "codex", *retry)
        self.assertEqual(len(self.starts()), 2)
        self.assertIn("--retry-of", self.starts()[-1])
        self.assertEqual(self.state()["dispatches"]["ctx_2"]["taskId"], "task_1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
