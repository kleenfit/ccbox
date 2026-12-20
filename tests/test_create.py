"""Standalone creation through the real shim, bridge and Git, in a fresh Lab only."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from worktree_lab import Lab


class CreateLab(Lab):
    initial = ("cat-prod", "legacy")

    def setUp(self):
        super().setUp()
        listing = self.wt("list")
        self.store = self.lab.parent / ".config/ccbox/worktrees" / listing["configKey"]
        self.orca = self.lab / "Orca 工作树"
        self.project_root = self.project / ".claude/worktrees"
        for path in (self.orca, self.project_root):
            path.mkdir(mode=0o700, parents=True)
        self.config = self.store / "roots.json"
        self.roots = dict(repoId="test", default="orca",
                          roots=dict(orca=str(self.orca), project=str(self.project_root)))
        self.configure(self.roots)

    def configure(self, config):
        self.config.write_text(json.dumps(config))
        self.config.chmod(0o600)

    def wt(self, *args, **kwargs):
        return json.loads(self.call("worktree", *args, "--json", **kwargs).stdout)

    def create(self, name, *args, branch=None, base="main", code=0):
        response = self.call("worktree", "create", "--name", name, "--branch", branch or name,
                             "--base-branch", base, *args, "--json", code=code)
        if code == 126:
            return response.stderr
        data = json.loads(response.stdout)
        self.assertIs(data["verified"], code == 0)
        self.assertTrue(data["operation"])
        return data

    def inventory(self):
        return self.git("worktree", "list", "--porcelain", "-z"), self.git("show-ref")


class CreateSHA256(CreateLab):
    def git(self, *args, cwd=None):
        if args[0] == "init":
            args += ("--object-format=sha256",)
        return super().git(*args, cwd=cwd)

    def test_sha256_commit(self):
        oid = self.git("rev-parse", "main")
        self.assertEqual(len(oid), 64)
        self.assertEqual(self.create("sha256", base=oid)["head"], oid)
        self.git("fsck", "--full", "--no-progress")


class Create(CreateLab):
    def commit_staged(self, message):
        self.git("commit", "-qm", message)
        state = self.state()
        state["trees"][self.wid("proj")]["head"] = self.git("rev-parse", "main")
        self.save(state)

    def test_both_layouts_routing_and_independent_base(self):
        (self.store / "groups.json").write_text(json.dumps(dict(repoId="test", groups={
            "制作": dict(parent="identity:wt2:local:i-cat-prod", prefixes=["prod-"]),
            "旧版": dict(parent="identity:wt2:local:i-legacy", prefixes=[]),
        })))
        main = self.git("rev-parse", "main")
        separate = self.git("rev-parse", "cat-prod")
        self.assertNotEqual(main, separate)
        a = self.create("prod-checker", "--display-name", "2.5 校验器", base="refs/heads/main")
        b = self.create("导出 包", "--layout", "project", "--parent-worktree", a["selector"],
                        branch="exports/语法", base=separate)
        c = self.create("prod-top", "--no-parent")
        d = self.create("prod-other", "--group", "旧版")
        for result, path, branch, head, parent in (
            (a, self.orca / "prod-checker", "prod-checker", main, self.wid("cat-prod")),
            (b, self.project_root / "导出 包", "exports/语法", separate, a["id"]),
            (c, self.orca / "prod-top", "prod-top", main, None),
            (d, self.orca / "prod-other", "prod-other", main, self.wid("legacy")),
        ):
            self.assertEqual(result["id"], "test::" + str(path))
            self.assertEqual(result["path"], str(path))
            self.assertEqual(result["branch"], "refs/heads/" + branch)
            self.assertEqual(result["head"], head)
            self.assertEqual(result["parentWorktreeId"], parent)
            self.assertEqual(self.git("rev-parse", "HEAD", cwd=path), head)
            self.assertEqual(self.git("symbolic-ref", "HEAD", cwd=path), result["branch"])
            self.assertEqual((path / "asset.dat").read_bytes(), b"preserve me\x00")
            self.assertEqual(self.git("status", "--porcelain", cwd=path), "")
            actual = self.wt("show", "--worktree", result["selector"])
            self.assertEqual(actual["id"], result["id"])
            self.assertEqual(actual["parentWorktreeId"], parent)
        self.assertEqual(a["displayName"], "2.5 校验器")
        before = self.inventory()
        self.wt("undo", "--plan", d["plan"])
        self.assertTrue(self.wt("verify", "--plan", d["plan"])["verified"])
        self.assertEqual(self.inventory(), before)
        self.git("fsck", "--full", "--no-progress")
        self.assertFalse(self.state()["dispatches"])
        self.assertFalse(any(c[0] in ("agent", "orchestration") or
                             c[:2] in (["worktree", "create"], ["terminal", "create"], ["repo", "set"])
                             for c in self.calls()))

    def test_no_worker_authority_or_native_flags(self):
        before = self.inventory()
        (self.priv / "lead").unlink()
        self.create("blocked", code=126)
        self.call("worktree", "create-verify", "--operation", "0" * 32, code=126)
        (self.priv / "lead").touch()
        for opts in (("--agent", "codex"), ("--prompt", "do it"), ("--command", "true"),
                     ("--setup", "run"), ("--run-hooks",), ("--activate",),
                     ("--repo", "id:test"), ("--environment", "local"), ("--pairing-code", "x"),
                     ("--path", str(self.lab)), ("--layout", str(self.orca)),
                     ("--retry-request", "fake"), ("--name", "twice"),
                     ("--no-parent", "--parent-worktree", self.wid("legacy")),
                     ("--parent-worktree", "other::" + str(self.project)),
                     ("--parent-worktree", "path:" + str(self.project))):
            with self.subTest(opts=opts):
                self.create("blocked", *opts, code=126)
        self.call("worktree", "create-verify", "--operation", "../roots", code=126)
        state = self.state()
        state["trees"][self.wid("legacy")]["removing"] = True
        self.save(state)
        self.create("blocked", "--parent-worktree", self.wid("legacy"), code=126)
        del state["trees"][self.wid("legacy")]["removing"]
        state["terminal"]["incarnationId"] = "replaced"
        self.save(state)
        self.create("blocked", code=126)
        state["terminal"]["incarnationId"] = "original"
        self.save(dict(state, fault="revoke"))
        self.create("blocked", code=126)
        self.assertFalse((self.priv / "lead").exists())
        self.assertEqual(self.inventory(), before)
        self.assertFalse(any(self.orca.iterdir()))

    def test_only_literal_names_and_verified_local_commits(self):
        self.git("tag", "not-a-branch")
        self.git("update-ref", "refs/remotes/origin/other", "HEAD")
        before = self.inventory()
        for name in ("../outside", str(self.lab / "outside"), "a/b", ".git", "a\n--agent"):
            self.create(name, branch="ok", code=126)
        for branch in ("../escape", "x..y", "x@{1}", "-b", "a/b.lock"):
            self.create("blocked", branch=branch, code=126)
        for base in ("not-a-branch", "refs/remotes/origin/other", "HEAD^{}", "main~0",
                     "0" * 40, self.git("rev-parse", "main:asset.dat"), self.git("rev-parse", "--short", "main")):
            self.create("blocked", base=base, code=126)
        self.assertEqual(self.inventory(), before)
        self.assertFalse((self.lab / "outside").exists())
        marker = self.lab / "never-executed"
        literal = f"说明 $(touch {marker})"
        self.assertEqual(self.create("safe", "--display-name", literal)["displayName"], literal)
        self.assertFalse(marker.exists())
        self.assertNotIn(literal, (self.lab / "bridge.log").read_text())

    def test_trusted_roots_and_symlinks(self):
        before = self.inventory()
        self.config.unlink()
        self.create("x", code=126)
        self.configure(dict(self.roots, repoId="other"))
        self.create("x", code=126)
        self.configure(self.roots)
        real = self.config.with_name("original.json")
        self.config.rename(real)
        self.config.symlink_to(real)
        self.create("x", code=126)
        self.config.unlink()
        self.configure(self.roots)
        self.config.chmod(0o666)
        self.create("x", code=126)
        outside = self.lab / "outside"
        outside.mkdir()
        for invalid in (str(outside), ".claude/worktrees", str(self.project / ".git")):
            self.configure(dict(self.roots, default="project", roots=dict(project=invalid)))
            self.create("x", code=126)
        self.configure(self.roots)
        (self.project / ".claude").rename(self.project / "moved")
        (outside / "worktrees").mkdir()
        (self.project / ".claude").symlink_to(outside, target_is_directory=True)
        self.create("x", "--layout", "project", code=126)
        (self.orca / "x").symlink_to(outside / "not-yet")
        self.create("x", code=126)
        self.assertEqual(list(outside.iterdir()), [outside / "worktrees"])
        self.assertFalse(any((outside / "worktrees").iterdir()))
        self.assertEqual(self.inventory(), before)

    def test_git_control_paths_cannot_escape(self):
        before = self.inventory()
        elsewhere = self.lab / "outside"
        elsewhere.mkdir()
        for directory in ("refs/heads", "logs/refs/heads"):
            link = self.project / ".git" / directory / "nested"
            link.symlink_to(elsewhere, target_is_directory=True)
            self.create("test", branch="nested/new", code=126)
            link.unlink()
            self.assertFalse(any(elsewhere.iterdir()))
        admin = self.project / ".git/worktrees"
        admin.rename(elsewhere / "original")
        admin.symlink_to(elsewhere / "original", target_is_directory=True)
        self.create("test", code=126)
        admin.unlink()
        (elsewhere / "original").rename(admin)
        alternates = self.project / ".git/objects/info/alternates"
        alternates.write_text(str(elsewhere) + "\n")
        self.create("test", code=126)
        alternates.unlink()
        self.assertEqual(self.inventory(), before)

    def test_forged_commit_and_linked_refs(self):
        # cat-file -t alone accepts a loose commit copied under the wrong hash.
        before = self.inventory()
        oid = self.git("rev-parse", "main")
        forged = "a" * len(oid)
        common = self.project / ".git"
        objects = common / "objects"
        (objects / forged[:2]).mkdir(exist_ok=True)
        shutil.copyfile(objects / oid[:2] / oid[2:], objects / forged[:2] / forged[2:])
        self.create("forged", base=forged, code=126)
        alias = common / "refs/heads/alias"
        alias.symlink_to(common / "refs/heads/main")
        self.create("linked", base="alias", code=126)
        alias.unlink()
        self.git("pack-refs", "--all")
        packed = common / "packed-refs"
        original = packed.rename(common / "original")
        packed.symlink_to(original)
        self.create("packed", code=126)
        packed.unlink()
        original.rename(packed)
        self.assertEqual(self.inventory(), before)
        self.assertFalse(any(self.orca.iterdir()))

    def test_foreign_object_format_in_shared_store(self):
        # Valid SHA-256 content in a SHA-1 repository must not select the
        # algorithm used for the new index, references and administrative data.
        other = self.lab / "other"
        self.git("init", "-q", "--object-format=sha256", "-b", "main", str(other))
        self.git("commit", "-qm", "other format", "--allow-empty", cwd=other)
        oid = self.git("rev-parse", "main", cwd=other)
        for obj in (other / ".git/objects").glob("??/*"):
            target = self.project / ".git/objects" / obj.parent.name
            target.mkdir(exist_ok=True)
            shutil.copyfile(obj, target / obj.name)
        before = self.inventory()
        self.assertIn("对象格式", self.create("mixed", base=oid, code=126))
        self.assertEqual(self.inventory(), before)
        self.assertFalse(any(self.orca.iterdir()))

    def test_include_blocks_create_but_not_existing_dispatch(self):
        self.git("config", "include.path", "./local-options")
        self.create("no-include", code=126)
        self.call("orchestration", "worker-start", "--agent", "codex", "--worktree", self.wid("legacy"),
                  "--spec", "复核", "--json")
        self.assertEqual(len(self.state()["dispatches"]), 1)
        self.assertFalse(any(self.orca.iterdir()))

    def test_locked_or_missing_parent_and_stale_leader(self):
        parent = ("--parent-worktree", self.wid("legacy"))
        self.git("worktree", "lock", str(self.lab / "legacy"))
        self.assertNotIn(self.wid("legacy"), {t["id"] for t in self.wt("list")["worktrees"]})
        self.create("bad-parent", *parent, code=126)
        self.git("worktree", "unlock", str(self.lab / "legacy"))
        self.git("update-ref", "-d", "refs/heads/legacy")
        self.create("bad-parent", *parent, code=126)
        self.git("update-ref", "refs/heads/legacy", "main")
        self.git("update-ref", "refs/heads/main", "cat-prod")
        self.create("bad-leader", "--no-parent", base="legacy", code=126)
        self.assertFalse(any(self.orca.iterdir()))
        self.assertEqual(self.state()["sets"], 0)

    def test_parent_commit_moves_before_discovery(self):
        self.save(dict(self.state(), fault="hide-discovery"))
        first = self.create("delayed-parent", "--parent-worktree", self.wid("legacy"), code=75)
        self.git("commit", "-qm", "new parent tip", "--allow-empty", cwd=self.lab / "legacy")
        self.save(dict(self.state(), fault=None))
        self.wt("create-verify", "--operation", first["operation"], code=75)
        self.assertEqual(self.state()["sets"], 0)

    def test_checkout_links_cannot_escape_after_installation(self):
        # This target resolves inside the private scratch checkout only.
        (self.project / "jump").symlink_to("../checkout/asset.dat")
        self.git("add", "jump")
        self.commit_staged("unsafe link")
        before = self.inventory()
        self.create("links", code=126)
        self.assertEqual(self.inventory(), before)
        self.assertFalse(any(self.orca.iterdir()))

    def test_never_runs_git_hooks_or_checkout_filters(self):
        (self.project / ".gitattributes").write_text("*.dat filter=fixture\n")
        self.git("add", ".gitattributes")
        self.commit_staged("filter requested by this checkout")
        marker = self.lab / "unexpected-host-execution"
        touch = "touch " + shlex.quote(str(marker))
        for name in ("post-checkout", "reference-transaction"):
            hook = self.project / ".git/hooks" / name
            hook.write_text("#!/bin/sh\n" + touch + "\n")
            hook.chmod(0o700)
        self.git("config", "filter.fixture.smudge", touch + " && cat")
        self.git("config", "filter.fixture.required", "true")
        result = self.create("hooks", "--no-parent")
        self.assertFalse(marker.exists())
        self.assertEqual((Path(result["path"]) / "asset.dat").read_bytes(), b"preserve me\x00")

    def test_preexisting_directory_ref_or_display_label(self):
        # No matching checkout, loose ref or reflog. Only packed-refs records this branch.
        self.git("-c", "core.logAllRefUpdates=false", "branch", "taken")
        self.git("pack-refs", "--all")
        self.assertFalse((self.project / ".git/refs/heads/taken").exists())
        self.assertFalse((self.project / ".git/logs/refs/heads/taken").exists())
        before = self.inventory()
        empty = self.orca / "empty"
        empty.mkdir()
        self.create("empty", code=126)
        (empty / "keep").write_text("original")
        self.create("empty", code=126)
        self.create("other", branch="taken", code=126)
        self.create("other", branch="legacy", code=126)
        self.create("other", "--display-name", "legacy", code=126)
        self.assertEqual((empty / "keep").read_text(), "original")
        self.assertEqual(list(self.orca.iterdir()), [empty])
        self.assertEqual(self.inventory(), before)

    def test_repository_lock_and_persistent_quota(self):
        lock = os.open(self.store, os.O_RDONLY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.create("first", code=126)
        finally:
            os.close(lock)
        self.create("bad", "--group", "不存在", code=126)
        for n in range(6):
            self.create(f"tree-{n}", "--no-parent")
        before = self.inventory()
        self.create("too-many", "--layout", "project", code=126)
        self.assertEqual(self.inventory(), before)
        self.assertEqual(len(list(self.orca.iterdir())), 6)

    def test_cached_discovery_polls_without_recreating(self):
        state = self.state()
        state["repo"]["externalWorktreeVisibility"] = "show"
        self.save(dict(state, fault="hide-discovery"))
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(self.create, "cached")
            # Reveal only after the first inventory missed the new checkout.
            while not job.done():
                if (self.orca / "cached/.git").is_file() and self.calls()[-1][:2] == ["worktree", "show"]:
                    update = self.lab / "visible.json"
                    update.write_text(json.dumps(state))
                    update.replace(self.lab / "state.json")
                    break
                time.sleep(0.1)
            self.assertTrue(job.result()["verified"])
        self.assertEqual(self.state()["sets"], 1)
        self.assertEqual(list(self.orca.iterdir()), [self.orca / "cached"])
        self.assertEqual(len(json.loads((self.store / "create-times.json").read_text())), 1)

    def test_visibility_lag_never_recreates(self):
        self.save(dict(self.state(), fault="hide-discovery"))
        pending = self.create("delayed", "--display-name", "迟到的树", code=75)
        operation = pending["operation"]
        before = self.inventory()
        self.assertTrue((self.orca / "delayed/.git").is_file())
        self.assertFalse(self.wt("create-verify", "--operation", operation, code=75)["verified"])
        self.save(dict(self.state(), fault=None))
        result = self.wt("create-verify", "--operation", operation)
        self.assertTrue(result["verified"])
        self.assertEqual(result["id"], "test::" + str(self.orca / "delayed"))
        self.assertEqual(result["parentWorktreeId"], self.wid("proj"))
        self.assertEqual(result["displayName"], "迟到的树")
        self.create("delayed", "--display-name", "迟到的树", code=126)
        self.assertEqual(self.inventory(), before)
        self.assertEqual(self.state()["sets"], 1)

    def test_replay_recovers_only_the_original_git_checkout(self):
        self.save(dict(self.state(), fault="hide-discovery"))
        first = self.create("replay", "--no-parent", code=75)
        before = self.inventory()
        self.save(dict(self.state(), fault=None))
        recovered = self.create("replay", "--no-parent")
        self.assertEqual(recovered["operation"], first["operation"])
        self.assertEqual(self.inventory(), before)
        self.assertEqual(self.state()["sets"], 0)

    def test_replaced_directory_at_the_same_path(self):
        self.save(dict(self.state(), fault="hide-discovery"))
        first = self.create("waiting", code=75)
        self.save(dict(self.state(), fault=None))
        tree = self.orca / "waiting"
        original = tree.rename(self.orca / "original")
        shutil.copytree(original, tree)
        self.wt("create-verify", "--operation", first["operation"], code=75)
        self.assertEqual(self.state()["sets"], 0)

    def test_changed_head_while_waiting_for_discovery_stops_metadata_write(self):
        self.save(dict(self.state(), fault="hide-discovery"))
        first = self.create("drift", "--display-name", "未确认", code=75)
        self.git("commit", "-qm", "someone else's changes", "--allow-empty", cwd=self.orca / "drift")
        before = self.inventory()
        self.save(dict(self.state(), fault=None))
        result = self.wt("create-verify", "--operation", first["operation"], code=75)
        self.assertFalse(result["verified"])
        self.assertEqual(self.inventory(), before)
        self.assertEqual(self.state()["sets"], 0)

    def test_lost_metadata_reply_and_failed_set(self):
        self.save(dict(self.state(), fault="set-lost"))
        result = self.create("lost", "--display-name", "已落地")
        self.assertEqual(result["displayName"], "已落地")
        self.save(dict(self.state(), fault="set-fail", faultAt=2))
        pending = self.create("partial", "--no-parent", "--display-name", "需要补录", code=75)
        before = self.inventory()
        verify = ("create-verify", "--operation", pending["operation"])
        self.assertFalse(self.wt(*verify, code=75)["verified"])
        self.assertEqual(self.state()["sets"], 2)
        plan = self.wt("set", "--worktree", "test::" + str(self.orca / "partial"),
                       "--display-name", "需要补录")
        self.wt("apply", "--plan", plan["plan"])
        self.assertTrue(self.wt(*verify)["verified"])
        self.assertEqual(self.inventory(), before)
        self.assertEqual(self.state()["sets"], 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
