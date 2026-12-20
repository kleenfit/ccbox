"""Isolated host-path checks. No Docker, Orca or project configuration."""
import json
import os
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orca/lib"))
import grant_paths as grants
from worktree_host import Refused


def bind(target, mode="rw", source=None):
    return f"type=bind,source={source or target},target={target}" + (",readonly" if mode == "ro" else "")


class Grants(unittest.TestCase):
    def setUp(self):
        # The normal host policy intentionally disallows /private and /tmp.
        self.root = new_fixture("g-")
        self.main = self.root / "示例库 主仓库"
        self.catalog = self.main / ".trees/索引"
        self.runs = self.main / "runs"
        self.assets = self.root / "素材 目录"
        self.common = self.main / ".git"
        self.hooks = self.common / "hooks"
        self.admin = self.common / "worktrees/catalog"
        self.config = self.root / "pins/config"
        for directory in (self.catalog, self.runs, self.assets, self.hooks,
                          self.admin, self.config.parent):
            directory.mkdir(parents=True)
        for file in (self.catalog / ".git", self.config, self.common / "config",
                     self.admin / "commondir"):
            file.touch()
        git = [bind(self.common), bind(self.hooks, "ro"),
               bind(self.common / "config", "ro", self.config)]
        self.leader = [bind(self.main), bind(self.assets, "ro"), *git]
        self.worker = [bind(self.catalog), bind(self.main, "ro"), *git,
                       bind(self.admin.parent, "ro"), bind(self.admin),
                       bind(self.admin / "commondir", "ro"), bind(self.catalog / ".git", "ro")]
        self.state = grants.snapshot(str(self.main), self.leader)

    def request(self, *pairs, state=None):
        return grants.plan(self.state if state is None else state,
                           [[mode, str(path)] for mode, path in pairs])

    def merge(self, plan):
        return grants.merge(plan, str(self.catalog), self.worker)

    def test_pool_runs_only(self):
        plan = self.request(("rw", self.runs))
        self.assertEqual(plan["paths"], {str(self.runs): "rw"})
        self.assertEqual(self.merge(plan), [*self.worker, bind(self.runs)])
        self.assertEqual(self.merge(self.request(("rw", str(self.runs) + "/"))), self.merge(plan))
        self.assertEqual(grants.plan(json.loads(json.dumps(self.state)), plan["requests"]),
                         json.loads(json.dumps(plan)))

    def test_whole_main_preserves_worker_and_git_layers(self):
        plan = self.request(("rw", self.main))
        self.assertEqual(self.merge(plan), [bind(self.catalog), bind(self.main), *self.worker[2:],
                                            bind(self.catalog.parent)])
        self.assertEqual(self.merge(self.request(("ro", self.main))), self.worker)
        self.assertEqual(self.merge(self.request(("rw", self.catalog))), self.worker)
        with self.assertRaises(Refused):
            self.merge(self.request(("ro", str(self.catalog) + "/")))
        incomplete = [m for m in self.worker if m != bind(self.hooks, "ro")]
        with self.assertRaises(Refused):
            grants.merge(plan, str(self.catalog), incomplete)

    def test_current_can_narrow_child(self):
        plan = self.request(("ro", self.runs))
        self.assertEqual(grants.merge(plan, str(self.main), self.leader),
                         [*self.leader, bind(self.runs, "ro")])
        with self.assertRaises(Refused):
            grants.merge(self.request(("ro", self.main)), str(self.main), self.leader)
        view = self.runs / "内部只读"
        view.mkdir()
        actual = grants.merge(self.request(("ro", view)), str(self.main), self.leader)
        self.assertIn(bind(view, "ro"), actual)
        self.assertIn(bind(self.runs), actual)

    def test_worker_explicit_readonly_outranks_delegation(self):
        grant = self.request(("rw", self.runs))
        with self.assertRaises(Refused):
            grants.merge(grant, str(self.catalog), self.worker, [str(self.main)])
        protected = self.runs / "其他/只读"
        protected.mkdir(parents=True)
        mounts = grants.merge(grant, str(self.catalog), [*self.worker, bind(protected, "ro")],
                              [str(protected)])
        self.assertIn(bind(protected.parent), mounts)
        self.assertIn(bind(protected, "ro"), mounts)

    def test_grant_parent_preserves_nested_worker_default_write(self):
        state = grants.snapshot(str(self.main), [*self.leader, bind(self.catalog, "ro")])
        plan = self.request(("rw", self.main), state=state)
        self.assertEqual(plan["paths"][str(self.catalog)], "ro")
        self.assertEqual(self.merge(plan)[0], bind(self.catalog))

    def test_external_rw_downgrade_and_nested_ro(self):
        write = self.root / "项目 (设计)"
        view = write / "只读"
        edit = view / "有权修改"
        leaf = edit / "a=b"
        leaf.mkdir(parents=True)
        state = grants.snapshot(str(self.main), [*self.leader, bind(view, "ro"), bind(write), bind(edit)])
        parent = self.request(("rw", write), state=state)
        self.assertEqual(self.merge(parent), [*self.worker, bind(write), bind(view, "ro")])
        # In particular the writable grandchild is not implicitly passed on.
        plan = self.request(("ro", write), ("rw", leaf), state=state)
        self.assertEqual(self.merge(plan), [*self.worker, bind(write, "ro"), bind(leaf), bind(view, "ro")])
        self.assertEqual(self.merge(self.request(("ro", self.assets))),
                         [*self.worker, bind(self.assets, "ro")])
        for path in (self.assets, view):
            with self.assertRaises(Refused):
                self.request(("rw", path), state=state)

    def test_other_repository_and_linked_checkout_cannot_expose_writable_git(self):
        obj = self.runs / "临时/.git"
        obj.mkdir(parents=True)
        dot = self.runs / "linked/.git"
        dot.parent.mkdir()
        dot.touch()
        merged = self.merge(self.request(("rw", self.runs)))
        self.assertIn(bind(obj, "ro"), merged)
        self.assertIn(bind(obj.parent), merged)
        self.assertIn(bind(dot, "ro"), merged)
        for path in (self.common, self.admin, self.hooks, self.catalog / ".git", obj, dot):
            with self.assertRaises(Refused):
                self.request(("ro", path))

    def test_intermediate_mounts_only_under_granted_writable_roots(self):
        protected = self.runs / "中文/只读目录"
        protected.mkdir(parents=True)
        state = grants.snapshot(str(self.main), [*self.leader, bind(protected, "ro")])
        plan = self.request(("rw", self.runs), state=state)
        self.assertEqual(self.merge(plan), [*self.worker, bind(self.runs),
                                           bind(protected, "ro"), bind(protected.parent)])
        self.assertEqual(self.merge(self.request(("ro", self.runs), state=state)),
                         [*self.worker, bind(self.runs, "ro"), bind(protected, "ro")])

    def test_untrusted_paths_and_ambiguous_syntax(self):
        similar = self.root / (self.main.name + "_old")
        similar.mkdir()
        for path in (similar, self.root, "runs", "/", "/proc", "/home/dev/.codex", self.config,
                     str(self.main) + "/../runs", str(self.main) + "/./runs", self.runs / "missing",
                     str(self.main) + "//runs", str(self.runs) + "//", str(self.runs) + "\n",
                     str(self.runs) + ",target=/other", str(self.runs) + '"'):
            with self.subTest(path=path), self.assertRaises(Refused):
                self.request(("ro", path))
        with self.assertRaises(Refused):
            self.request(("rw", self.runs), ("ro", self.runs))
        with self.assertRaises(Refused):
            self.request(("write", self.runs))
        with self.assertRaises(Refused):
            grants.snapshot(str(self.main), [*self.leader, "type=volume,source=abc,target=/home/dev"])
        with self.assertRaises(Refused):
            grants.snapshot(str(self.main), [*self.leader, bind(self.main, "ro")])

    def test_symlink_and_case_aliases(self):
        view = self.main / "View"
        (view / "file").mkdir(parents=True)
        state = grants.snapshot(str(self.main), [*self.leader, bind(view, "ro")])
        link = self.main / "link"
        link.symlink_to(view)
        for path in (link, link / "file", self.main / "view/file", self.main / ".GIT"):
            with self.assertRaises(Refused):
                self.request(("rw", path), state=state)
        (self.runs / ".git").symlink_to(self.common)
        with self.assertRaises(Refused):
            self.request(("rw", self.runs))

    def test_remapped_private_or_missing_layer_fails_closed(self):
        under = self.runs / "internal"
        under.mkdir()
        record = grants.snapshot(str(self.main), [*self.leader, bind(under, "ro", self.assets)])
        for path in (self.main, self.runs, under):
            with self.assertRaises(Refused):
                self.request(("ro", path), state=record)
        record = grants.snapshot(str(self.main), [*self.leader, bind(under, "ro")])
        under.rename(self.root / "before")
        under.mkdir()
        with self.assertRaises(Refused):
            self.request(("rw", self.runs), state=record)

    def test_replacements_after_plan_are_rejected(self):
        plan = self.request(("rw", self.runs))
        old = self.main / "old"
        self.runs.rename(old)
        self.runs.mkdir()
        with self.assertRaises(Refused):
            self.merge(plan)
        self.runs.rmdir()
        self.runs.symlink_to(self.assets)
        with self.assertRaises(Refused):
            self.merge(plan)
        self.runs.unlink()
        old.rename(self.runs)
        (self.runs / ".git").mkdir()
        with self.assertRaises(Refused):
            self.merge(plan)

    def test_internal_mounts_cannot_be_authority(self):
        home = self.root / "home"
        hidden = home / ".config/ccbox"
        hidden.mkdir(parents=True)
        with patch.dict(os.environ, HOME=str(home)):
            for target in (hidden, ROOT, ROOT / "orca", "/home/dev/.claude", "/etc", "/run"):
                state = grants.snapshot(str(self.main), [*self.leader, bind(target, "ro")])
                with self.assertRaises(Refused):
                    self.request(("ro", target), state=state)

    def test_host_socket_and_walk_limit(self):
        with socket.socket(socket.AF_UNIX) as server:
            old = Path.cwd()
            try:
                os.chdir(self.runs)
                server.bind("endpoint")
            finally:
                os.chdir(old)
            with self.assertRaises(Refused):
                self.request(("ro", self.main))
        with patch.object(grants, "LIMIT", 0):
            # Snapshot cost is independent of the project's file count.
            state = grants.snapshot(str(self.main), self.leader)
            with self.assertRaises(Refused):
                self.request(("rw", self.main), state=state)


if __name__ == "__main__":
    unittest.main(verbosity=2)
