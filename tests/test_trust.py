"""Run container trust helpers in isolated Python mode with disposable settings."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

TRUST = Path(__file__).resolve().parents[1] / "image" / "trust"


class Trust(unittest.TestCase):
    def setUp(self):
        self.home = new_fixture()
        self.project = self.home / "项目 demo"
        self.project.mkdir()
        self.env = dict(HOME=str(self.home), TMPDIR=str(self.home), GIT_CEILING_DIRECTORIES=str(self.home),
                        PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1")

    def helper(self, agent, config, cwd=None, **env):
        return subprocess.run([sys.executable, "-IB", TRUST / f"{agent}-trust.py", config],
                              cwd=cwd or self.project, env={**self.env, **env}, capture_output=True,
                              text=True, timeout=20, check=True)

    def test_claude_scope(self):
        path = self.home / ".claude.json"
        self.helper("claude", self.home)
        self.assertFalse(path.exists())
        data = {"projects": {str(self.project): {"hasTrustDialogAccepted": False, "extra": 42}}, "other": 3}
        orig = json.dumps(data)
        path.write_text(orig)
        path.chmod(0o600)
        for kw in [{"CCBOX_NET": "strict"}, {"CCBOX_CLAUDE_TRUST": "0"}, {"cwd": self.home}, {"cwd": "/"}]:
            self.helper("claude", self.home, **kw)
            self.assertEqual(path.read_text(), orig)
        self.helper("claude", self.home)
        data["projects"][str(self.project)]["hasTrustDialogAccepted"] = True
        self.assertEqual(json.loads(path.read_text()), data)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.home / ".claude.json.lock").exists())

    def test_claude_concurrency(self):
        path = self.home / ".claude.json"
        path.write_text("{}")
        children = [self.project / str(i) for i in range(8)]
        for child in children:
            child.mkdir()
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda p: self.helper("claude", self.home, cwd=p), children))
        self.assertEqual(set(json.loads(path.read_text())["projects"]), set(map(str, children)))

    def test_bad_configs_unchanged(self):
        for agent, name in [("claude", ".claude.json"), ("codex", "config.toml"), ("agy", "settings.json")]:
            path = self.home / name
            path.write_text("{broken")
            r = self.helper(agent, self.home if agent == "claude" else path)
            self.assertEqual(path.read_text(), "{broken")
            self.assertIn("ccbox:", r.stderr)

    def test_codex_respects_explicit_distrust_and_adds_git_root(self):
        path = self.home / "config.toml"
        child = self.project / "sub"
        child.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.project, env=self.env, check=True)
        path.write_text(f'[projects."{child}"]\ntrust_level = "untrusted"\n')
        for _ in range(2):
            self.helper("codex", path, cwd=child)
        projects = tomllib.loads(path.read_text())["projects"]
        self.assertEqual(projects[str(child)]["trust_level"], "untrusted")
        self.assertEqual(projects[str(self.project)]["trust_level"], "trusted")

    def test_agy_preserve_bom_settings(self):
        path = self.home / "settings.json"
        path.write_text('\ufeff{"other": 1, "trustedWorkspaces": ["old"]}')
        path.chmod(0o640)
        for _ in range(2):
            self.helper("agy", path)
        self.assertEqual(json.loads(path.read_text()), {"other": 1, "trustedWorkspaces": ["old", str(self.project)]})
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_cursor_preserve_existing_marker(self):
        self.helper("cursor", self.home)
        marker, = (self.home / "projects").glob("*/.workspace-trusted")
        self.assertEqual(json.loads(marker.read_text())["workspacePath"], str(self.project))
        marker.write_text("unchanged")
        self.helper("cursor", self.home)
        self.assertEqual(marker.read_text(), "unchanged")


if __name__ == "__main__":
    unittest.main()
