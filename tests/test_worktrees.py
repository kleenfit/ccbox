"""Run a real bridge, shim and Git. Only Orca RPCs, Docker and agent work are simulated."""
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from worktree_lab import CATEGORIES, Lab, reparent, tree

HEADER = "分组\t默认\t建议显示名\t工作树\t分支\t路径\n"
GROUPS = ("制作", "调研", "审核", "待接续", "历史")
START = ("orchestration", "worker-start", "--agent", "claude", "--spec", "example")


class Groups(Lab):
    def wt(self, *args, **kw):
        return json.loads(self.call("worktree", *args, **kw).stdout)

    def configure(self):
        listing = self.wt("list", "--json")
        self.assertNotIn("linkedPR", str(listing))
        self.assertNotIn("comment", str(listing))
        self.assertNotIn("private-preview", str(listing))
        key = hashlib.sha256(str(self.project / ".git").encode()).hexdigest()
        self.assertEqual(listing["configKey"], key)
        self.store = self.lab.parent / ".config/ccbox/worktrees" / key
        self.config = self.store / "groups.json"
        self.rules = dict(repoId="test", groups={
            label: dict(parent="identity:wt2:local:i-" + anchor, prefixes=prefix)
            for label, anchor, prefix in zip(GROUPS, CATEGORIES, (["prod-", "audio-"], ["ref-"], ["qa-"], [], []))
        })
        self.config.write_text(json.dumps(self.rules))

    def start(self, name, *args, **kw):
        return self.call(*START, "--worktree", "new-child", "--name", name, *args, **kw)

    def row(self, name, index=0):
        i = index % 5
        fold = "收起" if i > 2 else "展开"
        return f"{GROUPS[i]}\t{fold}\t示例 {index}\t{name}\t{name}\t{self.lab / name}\n"

    def table(self, data):
        return self.wt("preview", "--body-file", "-", stdin=HEADER + data)

    def plan(self, op, p, **kw):
        return self.wt(op, "--plan", p["plan"], **kw)

    def test_new_child_base_reporting_and_undo(self):
        self.configure()
        self.assertEqual(self.wt("route", "--name", "audio-a")["group"], "制作")
        self.assertEqual(self.wt("route", "--name", "ref-a")["group"], "调研")
        self.assertEqual(self.wt("route", "--name", "qa-a")["group"], "审核")
        self.assertIsNone(self.wt("route", "--name", "misc")["group"])
        for name, args, parent in (("prod-one", (), "cat-prod"),
                                   ("qa-two", ("--json", "--full", "--group", "调研"), "cat-ref")):
            receipt = self.start(name, *args)
            self.assertIn("已归类", receipt.stderr)
            self.assertIn("默认一直留着", receipt.stderr)
            state = self.state()
            task = state["dispatches"][json.loads(receipt.stdout)["result"]["dispatchId"]]
            self.assertEqual(task["worktreeId"], self.wid(name))
            self.assertEqual(state["runs"][task["runId"]], "term_lead")
            self.assertEqual(state["trees"][self.wid(name)]["parentWorktreeId"], self.wid(parent))
            self.assertEqual(self.git("rev-parse", name), self.git("rev-parse", "main"))
            self.assertNotEqual(self.git("rev-parse", name), self.git("rev-parse", "cat-prod"))
            self.assertEqual(self.git("branch", "--show-current", cwd=self.lab / name), name)
            self.report(task["terminal"])
        self.assertEqual(self.state()["reports"], ["term_lead", "term_lead"])
        p = dict(plan=re.search(r"分类计划 ([a-f0-9]{32})", receipt.stderr)[1])
        self.plan("undo", p)
        self.assertEqual(self.state()["trees"][self.wid("qa-two")]["parentWorktreeId"], self.wid("proj"))
        self.assertEqual(len(self.state()["dispatches"]), 2)
        for args in self.calls():
            if args[0] in ("repo", "worktree"):
                self.assertEqual(args[args.index("--environment")+1], "local")
                self.assertIn("--json", args)
            if args[:2] == list(START[:2]):
                self.assertIn("--setup", args)
                for forbidden in ("--group", "--repo", "--parent-worktree", "--base-branch"):
                    self.assertNotIn(forbidden, args)

    def test_34_old_checkouts_two_batches_and_restoration(self):
        self.configure()
        names = ["legacy"] + [f"old-{i}" for i in range(33)]
        for name in names[1:]:
            self.add(name)
        initial = self.state()["trees"]
        original = self.git("worktree", "list", "--porcelain")
        (self.lab / "legacy" / "raw.dat").write_bytes(b"untracked\x00")
        plans = []
        for start in (0, 17):
            data = "".join(self.row(names[i], i) for i in range(start, start + 17))
            p = self.table(data)
            self.assertIn("休眠", p["warning"])
            self.assertEqual(self.state()["sets"], start)
            self.assertEqual(len(p["rows"]), 17)
            self.plan("apply", p)
            self.assertTrue(all(r["after"] for r in self.plan("verify", p)["rows"]))
            self.plan("apply", p)
            self.assertEqual(self.state()["sets"], start + 17)
            plans.append(p)
        for i, name in enumerate(names):
            actual = self.state()["trees"][self.wid(name)]
            self.assertEqual(actual["parentWorktreeId"], self.wid(CATEGORIES[i % 5]))
            self.assertEqual(actual["displayName"], f"示例 {i}")
        self.assertEqual(self.git("worktree", "list", "--porcelain"), original)
        for plan in reversed(plans):
            self.plan("undo", plan)
            self.plan("undo", plan)
            self.assertTrue(all(r["before"] for r in self.plan("verify", plan)["rows"]))
        self.assertEqual(self.state()["sets"], 68)
        self.assertEqual(self.state()["trees"], initial)
        self.assertEqual(self.git("worktree", "list", "--porcelain"), original)
        self.assertEqual((self.lab / "legacy" / "raw.dat").read_bytes(), b"untracked\x00")
        for name in names:
            self.assertEqual((self.lab / name / "asset.dat").read_bytes(), b"preserve me\x00")
        print("34 old checkouts, 5 existing parents, 2 batches, 34 set + 34 undo, Git and assets unchanged")

    def test_numbered_full_inventory(self):
        self.configure()
        self.rules["groups"] = {f"{i} {k}": v for i, (k, v) in enumerate(self.rules["groups"].items(), 1)}
        self.config.write_text(json.dumps(self.rules, ensure_ascii=False))
        for n in range(27):
            self.add(f"old-{n}")
        state = self.state()
        main = state["trees"][self.wid("proj")]
        for child in list(state["trees"].values())[1:]:
            reparent(state, child, main)
        self.assertEqual(len(main["childWorktreeIds"]), 33)
        self.save(state)
        original = self.git("worktree", "list", "--porcelain")
        data = HEADER
        for i, (label, names) in enumerate(zip(self.rules["groups"], [
                ["proj", "cat-prod", "legacy"], ["cat-ref"], ["cat-qa", "old-0"],
                ["cat-next", "old-1", "old-2"], ["cat-old"] + [f"old-{n}" for n in range(3, 27)]
        ])):
            fold = "展开" if i < 3 else "收起"
            for name in names:
                branch = "main" if name == "proj" else name
                data += f"{label}\t{fold}\t{label} · {name}\t{branch}\t{branch}\t{self.lab / name}\n"
        file = self.project / "原始 分组.tsv"
        file.write_text(data)
        p = self.wt("preview", "--body-file", str(file))
        self.assertEqual(len(p["rows"]), 34)
        self.assertEqual([r["protected"] for r in p["rows"] if r["status"] == "protected"],
                         ["main"] + ["anchor"] * 5)
        self.assertEqual(self.state(), state)
        for op, writes in (("apply", 28), ("undo", 56), ("apply", 84)):
            self.plan(op, p)
            self.assertTrue(self.plan("verify", p)["verified"])
            current = self.state()
            self.assertEqual(current["sets"], writes)
            self.assertFalse(current["dispatches"])
            for r in p["rows"]:
                item = current["trees"][r["before"]["id"]]
                if op == "undo" or r.get("protected"):
                    for field in ("parentWorktreeId", "displayName", "displayNameMode", "comment"):
                        self.assertEqual(item[field], r["before"][field])
                else:
                    group = int(r["group"][0]) - 1
                    self.assertEqual(item["parentWorktreeId"], self.wid(CATEGORIES[group]))
            self.assertEqual(self.git("worktree", "list", "--porcelain"), original)
            self.assertEqual(file.read_text(), data)
        self.assertEqual([len(current["trees"][self.wid(k)]["childWorktreeIds"])
                          for k in ("proj", *CATEGORIES)], [5, 1, 0, 1, 2, 24])

    def test_quota_only_on_dispatch(self):
        self.configure()
        for _ in range(6):
            denied = self.start("x", "--group", "不存在", code=126)
            self.assertIn("未知分类", denied.stderr)
        for args in ((), ("--spec", " "), ("--spec", "s", "--task", "x"),
                     ("--spec", "s", "--agent", "claude"), ("--spec", "s", "--retry-of", "ctx_1"),
                     ("--spec", "s", "--deps", "invalid")):
            self.call(*START[:4], *args, code=126)
        self.wt("route", "--name", "prod-next")
        p = self.table(self.row("legacy"))
        for op in ("apply", "verify", "undo"):
            self.plan(op, p)
        self.assertFalse(self.state()["dispatches"])
        for n in range(6):
            self.start(f"prod-valid-{n}")
        self.assertIn("派得太快", self.start("prod-last", code=126).stderr)
        self.assertEqual(len(self.state()["dispatches"]), 6)
        self.wt("list")
        self.assertTrue(self.plan("verify", p)["verified"])

    def test_label_taken_between_batches_both_directions(self):
        self.configure()
        self.add("second")
        def rename(name, label):
            return self.wt("set", "--worktree", self.wid(name), "--display-name", label)
        p = rename("legacy", "换名")
        block = rename("second", "换名")
        self.plan("apply", block)
        self.call("worktree", "apply", "--plan", p["plan"], code=126)
        self.assertIn("conflict", self.plan("verify", p, code=75)["rows"][0])
        self.plan("undo", block)
        self.plan("apply", p)
        taken = rename("second", "legacy")
        self.plan("apply", taken)
        before = self.state()
        err = self.call("worktree", "undo", "--plan", p["plan"], code=126)
        self.assertIn("占用", err.stderr)
        self.assertEqual(self.state(), before)
        self.assertFalse(self.plan("verify", p, code=75)["verified"])
        self.plan("undo", taken)
        self.plan("undo", p)
        self.assertTrue(self.plan("verify", p)["verified"])

    def test_unrelated_detached_and_invalid_checkout(self):
        path = self.lab / "发布 目录"
        self.git("worktree", "add", "-q", "--detach", str(path), "HEAD")
        state = self.state()
        detached = dict(tree(path, "release"), branch="", head=self.git("rev-parse", "HEAD"))
        detached["instanceId"] = detached["identity"]["instanceId"] = "detached-instance"
        detached["identity"]["key"] = "wt2:local:detached-instance"
        state["trees"][detached["id"]] = detached
        state["trees"][self.wid("cat-old")]["identity"] = None
        self.save(state)
        self.start("no-config")
        self.assertFalse(any(c[:2] == ["worktree", "list"] for c in self.calls()))
        self.configure()
        listing = self.wt("list")
        self.assertEqual(listing["unverifiableCount"], 1)
        self.assertEqual(listing["readOnly"][0]["id"], detached["id"])
        self.start("unmatched")
        self.start("audio-track")
        self.start("stale", "--group", "历史", code=126)
        self.call("worktree", "set", "--worktree", detached["id"], "--comment", "x", code=126)
        self.call("worktree", "set", "--worktree", self.wid("legacy"),
                  "--parent-worktree", detached["id"], code=126)
        state = self.state()
        reparent(state, state["trees"][self.wid("cat-prod")], detached)
        self.save(state)
        self.start("audio-invalid-ancestor", code=126)
        self.assertEqual(len(self.state()["dispatches"]), 3)


    def test_single_detach_cycle_comment_and_guard(self):
        key = self.wid("legacy")
        anchor = self.wid("cat-old")
        opts = ("--worktree", "id:" + key)
        p = self.wt("set", *opts, "--parent-worktree", anchor, "--comment", "待复核",
                    "--display-name", "来自前任")
        self.assertEqual(self.state()["sets"], 0)
        self.plan("apply", p)
        self.assertEqual(self.wt("show", *opts)["comment"], "待复核")
        self.call("worktree", "set", "--worktree", anchor, "--parent-worktree", key, code=126)
        detach = self.wt("set", *opts, "--no-parent", "--comment", "")
        self.plan("apply", detach)
        self.assertIsNone(self.wt("show", *opts)["parentWorktreeId"])
        self.plan("undo", detach)
        self.plan("undo", p)
        self.assertEqual(self.wt("show", *opts)["displayNameMode"], "automatic")
        self.assertEqual(self.wt("show", *opts)["comment"], "")

    def test_refuse_role_parameters_and_injection(self):
        self.configure()
        key = self.wid("legacy")
        before = len(self.calls())
        (self.priv / "lead").unlink()
        for op in ("list", "show", "set", "preview", "apply", "verify", "undo", "route"):
            self.call("worktree", op, code=126)
        self.start("prod-denied", "--group", "制作", code=126)
        self.assertEqual(len(self.calls()), before)
        (self.priv / "lead").touch()
        self.call(*START, "--worktree", "current", "--group", "制作", code=126)
        for args in (("rm", "--force"), ("list", "--repo", "id:other"), ("list", "--environment", "local"),
                     ("apply", "--plan", "../other"), ("list", "--json", "--json"), ("show", "--worktree", "active"),
                     ("show", "--worktree", "foreign::/not-a-project"),
                     ("set", "--worktree", key, "--parent-worktree", "folder:bogus"),
                     ("set", "--worktree", key, "--parent-worktree", key),
                     ("set", "--worktree", key, "--parent-worktree", key, "--no-parent"),
                     ("set", "--worktree", key, "--comment", "--no-parent"),
                     ("set", "--worktree", key, "--display-name", "name\n--repo"),
                     ("set", "--worktree", key, "--display-name=x"),
                     ("set", "--worktree", key, "--workspace-status", "completed"),
                     ("set", "--worktree", key, "--comment", "a", "--comment", "b")):
            self.call("worktree", *args, code=126)
        self.start("prod-1", "--group", "制作", "--group", "调研", code=126)
        self.start("prod-1", "--group", "未配置", code=126)
        self.start("prod-1", "--name", "ref-1", code=126)
        self.rules["groups"]["历史"]["prefixes"].append("prod-")
        self.config.write_text(json.dumps(self.rules))
        self.start("prod-1", code=126)
        self.assertFalse(self.state()["dispatches"])
        self.assertEqual(self.state()["sets"], 0)

    def test_bad_tsv_and_host_file_boundary(self):
        self.configure()
        row = self.row("legacy")
        for data in (row + row, row.replace("展开", "打开"), row.replace("制作", "声音"),
                     row.replace("示例 0", "--no-parent"), row.replace("示例 0", "ab\0cd"),
                     row.replace("\tlegacy\t", "\tother\t"), row.replace("legacy\t/", "main\t/"),
                     row.replace(str(self.lab), "/other"), row.replace("展开", "展开\t删除")):
            self.call("worktree", "preview", "--body-file", "-", stdin=HEADER + data, code=126)
        marker = self.lab / "not-executed"
        literal = f"note $(touch {marker})"
        plan = self.table(row.replace("示例 0", literal))
        self.plan("apply", plan)
        self.assertFalse(marker.exists())
        self.assertEqual(self.state()["trees"][self.wid("legacy")]["displayName"], literal)
        self.assertNotIn(literal, (self.lab / "bridge.log").read_text())

    def test_relay_rejects_forged_file_path(self):
        import base64
        import time

        relay = Path(self.env["CCBOX_ORCA_DIR"])
        fields = ["worktree", "preview", "--body-file", str(self.lab / "state.json")]
        line = "Q forged " + " ".join("A:" + base64.b64encode(v.encode()).decode() for v in fields)
        (relay / "q.forged").write_text(line + "\n")
        before = len(self.calls())
        with (relay / "in").open("w") as pipe:
            print("forged", file=pipe)
        answer = relay / "r.forged"
        for _ in range(100):
            if answer.exists():
                break
            time.sleep(0.03)
        self.assertTrue(answer.read_text().startswith("126 "))
        self.assertEqual(len(self.calls()), before)

    def test_partial_failure_reverse_only_confirmed(self):
        self.configure()
        self.add("other")
        p = self.table(self.row("legacy") + self.row("other", 1))
        self.save(dict(self.state(), fault="set-fail", faultAt=2))
        self.call("worktree", "apply", "--plan", p["plan"], code=126)
        self.assertEqual([r["status"] for r in self.plan("verify", p, code=75)["rows"]], ["applied", "failed"])
        self.call("worktree", "apply", "--plan", p["plan"], code=126)
        self.assertEqual(self.state()["sets"], 2)
        self.plan("undo", p)
        self.assertEqual(self.state()["sets"], 3)
        self.assertTrue(all(r["before"] for r in self.plan("verify", p)["rows"]))

    def test_lost_receipt_never_relaunch(self):
        self.configure()
        self.save(dict(self.state(), fault="set-lost"))
        receipt = self.start("audio-x")
        self.assertIn("禁止重新派发", receipt.stderr)
        p = dict(plan=re.search(r"分类计划 ([a-f0-9]{32})", receipt.stderr)[1])
        self.assertTrue(self.plan("verify", p)["rows"][0]["after"])
        self.plan("undo", p)
        for fault in ("foreign-owner", "bad-receipt", "foreign-scope", "duplicate-scope"):
            self.save(dict(self.state(), fault=fault))
            out = self.start("qa-" + fault)
            self.assertIn("禁止重新派发", out.stderr)
        self.assertEqual(len(self.state()["dispatches"]), 5)
        self.assertEqual(self.state()["sets"], 2)
        self.assertEqual(sum(a[:2] == list(START[:2]) for a in self.calls()), 5)

    def test_mismatch_foreign_git_and_revocation(self):
        self.configure()
        base = self.state()
        key = self.wid("legacy")
        for fault in ("duplicate", "truncated", "wrong-runtime"):
            self.save(dict(base, fault=fault))
            self.call("worktree", "list", code=126)
        for field, updates in (("terminal", {"executionHostId": "ssh:bad"}),
                               ("terminal", {"incarnationId": "replaced"}),
                               ("terminal", {"worktreeId": key}),
                               ("repo", {"connectionId": "ssh"}),
                               ("repo", {"path": str(self.lab)})):
            state = copy.deepcopy(base)
            state[field].update(updates)
            self.save(state)
            self.call("worktree", "list", code=126)
        for change in (dict(hostId="ssh:bad"), dict(repoId="other"), dict(identity=None),
                       dict(environment={"id": "paired"}), dict(botOwner={"how": "handed-over"}),
                       dict(workspaceLineage={"parentWorkspaceKey": "folder:1"}), dict(crossStoreLineage={}),
                       dict(pendingFirstAgentMessageRename=True)):
            state = copy.deepcopy(base)
            state["trees"][key].update(change)
            self.save(state)
            self.call("worktree", "set", "--worktree", key, "--display-name", "x", code=126)
        other = self.lab / "unrelated"
        self.git("init", "-q", "-b", "legacy", str(other))
        self.git("commit", "-qm", "other", "--allow-empty", cwd=other)
        state = copy.deepcopy(base)
        state["trees"][key].update(path=str(other), id=self.wid("unrelated"))
        self.save(state)
        listing = self.wt("list")
        self.assertEqual(listing["unverifiableCount"], 1)
        self.assertNotIn(str(other), str(listing))
        self.call("worktree", "show", "--worktree", self.wid("unrelated"), code=126)
        self.save(dict(base, fault="revoke"))
        self.start("prod-revoke", code=126)
        self.assertFalse((self.priv / "lead").exists())
        self.assertFalse(any(a[:2] in (list(START[:2]), ["worktree", "set"]) for a in self.calls()))

    def test_linked_leader_can_organize_predecessor_but_not_take_worker(self):
        self.configure()
        state = self.state()
        state["dispatches"]["ctx_1"] = dict(worktreeId=self.wid("legacy"), runId="run_B", terminal="term_1")
        state["terminal"].update(worktreeId=self.wid("cat-next"), worktreePath=str(self.lab / "cat-next"),
                                 handle="term_new", incarnationId="second")
        state["trees"][self.wid("legacy")].update(displayName="前任留下的树", displayNameMode="fixed")
        self.save(state)
        env = dict(self.env, CCBOX_ORCA_DIR=str(self.lab / "relay-new"), ORCA_TERMINAL_HANDLE="term_new")
        self.start_bridge(self.lab / "priv-new", env, lead=True, project=self.lab / "cat-next")
        data = HEADER + self.row("legacy").replace("legacy", "前任留下的树", 1)
        plan = self.wt("preview", "--body-file", "-", stdin=data, env=env)
        self.wt("apply", "--plan", plan["plan"], env=env)
        self.assertEqual(self.state()["trees"][self.wid("legacy")]["parentWorktreeId"], self.wid("cat-prod"))
        for op in ("worker-stop", "worker-release", "worker-keep-open"):
            denied = self.call("orchestration", op, "--dispatch", "ctx_1", code=126, env=env)
            self.assertIn("不是由这个终端协调", denied.stderr)
            self.assertFalse(any(a[:2] == ["orchestration", op] for a in self.calls()))
        self.wt("undo", "--plan", plan["plan"], env=env)
        self.assertEqual(self.state()["trees"], state["trees"])
        self.assertEqual(self.state()["dispatches"], state["dispatches"])
        self.assertEqual(self.state()["runs"], state["runs"])

    def test_configuration_drift_ambiguity_and_unchanged(self):
        self.configure()
        self.add("other")
        row = self.row("legacy")
        for data in (row.replace("示例 0", "cat-prod"),
                     row + self.row("other", 1).replace("示例 1", "示例 0")):
            self.call("worktree", "preview", "--body-file", "-", stdin=HEADER + data, code=126)
        p = self.table(row)
        self.assertFalse(self.plan("verify", p, code=75)["verified"])
        rules = copy.deepcopy(self.rules)
        rules["groups"]["制作"]["parent"] = "identity:wt2:local:i-other"
        self.config.write_text(json.dumps(rules))
        self.call("worktree", "apply", "--plan", p["plan"], code=126)
        self.assertEqual(self.state()["sets"], 0)
        self.config.write_text(json.dumps(self.rules))
        self.plan("apply", p)
        repeat = self.table(row)
        self.assertEqual(repeat["rows"][0]["status"], "unchanged")
        self.plan("apply", repeat)
        self.plan("undo", repeat)
        self.assertEqual(self.state()["sets"], 1)
        self.config.unlink()
        self.plan("undo", p)
        self.assertEqual(self.state()["sets"], 2)

    def test_stale_snapshot_and_repository_lock(self):
        self.configure()
        p = self.table(self.row("legacy"))
        lock = os.open(self.store, os.O_RDONLY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.call("worktree", "apply", "--plan", p["plan"], code=126)
        finally:
            os.close(lock)
        state = self.state()
        for name in ("cat-prod", "legacy"):
            modified = copy.deepcopy(state)
            modified["trees"][self.wid(name)]["displayName"] = "outside edit"
            self.save(modified)
            self.call("worktree", "apply", "--plan", p["plan"], code=126)
        self.save(state)
        self.plan("apply", p)
        modified = self.state()
        modified["trees"][self.wid("legacy")]["comment"] = "external"
        self.save(modified)
        self.call("worktree", "undo", "--plan", p["plan"], code=126)
        self.assertFalse(self.plan("verify", p, code=75)["verified"])
        self.assertEqual(self.state()["sets"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
