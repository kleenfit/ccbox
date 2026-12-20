"""Dry-run the actual ccbox launcher against the linked trees built by the bridge."""
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_cli import docker_argv
from test_create import CreateLab
from worktree_lab import ROOT
from maint_paths import host_env


class TargetMounts(CreateLab):
    # /tmp and /private are intentionally refused by ccbox's mount policy.
    # The external layout cannot sit inside any other repository either.
    initial = ()

    def test_mounts_and_labels_for_both_layouts(self):
        bin_dir = self.lab.parent / "bin"
        bin_dir.mkdir()
        calls = self.lab / "unexpected-call"
        for tool in ("docker", "orca"):
            exe = bin_dir / tool
            exe.write_text('#!/bin/bash\ntouch "$LAB/unexpected-call"\nexit 99\n')
            exe.chmod(0o700)
        env = dict(self.env, PATH=f"{bin_dir}:/usr/bin:/bin", CCBOX_DRYRUN="1",
                   ORCA_TERMINAL_HANDLE="term_test", LC_ALL="C")
        for layout in ("project", "orca"):
            rec = self.create("测试 " + layout, "--layout", layout, "--no-parent", branch="test/" + layout)
            path = Path(rec["path"])
            common = self.project / ".git"
            admin = common / "worktrees" / ("ccbox-" + rec["operation"])
            for agent, label in (("claude", None), ("codex", "codex"), ("antigravity", "agy"), ("cursor", "cursor")):
                plan = docker_argv(subprocess.check_output(
                    [ROOT / "ccbox", "--agent", agent], cwd=path, env=host_env(env), text=True,
                    stderr=subprocess.PIPE, timeout=15))
                for arg in ("ccbox=1", "ccbox.mode=run", "ccbox.project=" + str(path),
                            "ccbox.orca.terminal=term_test", "ccbox-net", "no-new-privileges=true"):
                    self.assertIn(arg, plan)
                self.assertEqual([a for a in plan if a.startswith("ccbox.agent=")],
                                 ["ccbox.agent=" + label] if label else [])
                for p in (self.project, common / "hooks", common / "config", common / "worktrees",
                          admin / "commondir", path / ".git", "/usr/local/bin/orca"):
                    self.assertTrue(any(a.endswith(f"target={p},readonly") for a in plan), p)
                for p in (path, common, admin):
                    self.assertIn(f"type=bind,source={p},target={p}", plan)
                for forbidden in ("docker.sock", "orca.sock", str(self.store), "--privileged"):
                    self.assertFalse(any(forbidden in a for a in plan))
        self.assertFalse(calls.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
