"""Host Codex routing with a private HOME, dry-run Docker argv and a real PTY."""
import json
import os
from pathlib import Path
import pty
import select
import shlex
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture
from maint_paths import host_env

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orca/lib"))
import org_spawn
from worktree_host import Refused


SESSION = "00000000-0000-7000-8000-0000000000bc"
RESTORE = ["-c", "check_for_update_on_startup=false", "resume", SESSION]
SETTING = "--codex-isolation"
ENV = "CCBOX_CODEX_ISOLATION"


class IsolationLaunch(unittest.TestCase):
    def setUp(self):
        # System temporary directories are forbidden as ccbox projects.
        root = new_fixture("i-")
        home = root / "home"
        self.project = root / "test project"
        self.project.mkdir()
        programs = home / "bin"
        programs.mkdir(parents=True)
        self.registry = home / ".config/ccbox/team/registry.json"
        self.calls = home / "calls"
        for name in ("docker", "orca"):
            path = programs / name
            path.write_text('#!/bin/bash\necho "$0 $*" >> "$HOME/calls"\nexit 99\n')
            path.chmod(0o700)
        self.env = dict(PATH=f"{programs}:/usr/bin:/bin", HOME=str(home), TMPDIR=str(home),
                        GIT_CEILING_DIRECTORIES=str(root), TERM="xterm", LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", CCBOX_DRYRUN="1")

    def invoke(self, *args, tty=True, owner=False):
        env = self.env.copy()
        if owner:
            del env["CCBOX_DRYRUN"]
        master, slave = pty.openpty()
        output = bytearray()
        finished = threading.Event()
        def drain():
            # macOS can block a PTY writer well below the maximum length of
            # a valid dry-run argv. Read while the child is still running.
            while not finished.is_set() or select.select([master], [], [], 0)[0]:
                if select.select([master], [], [], 0.05)[0]:
                    block = os.read(master, 65536)
                    if not block:
                        return
                    output.extend(block)
        if tty:
            reader = threading.Thread(target=drain)
            reader.start()
        try:
            result = subprocess.run([ROOT / "ccbox", *args], cwd=self.project, env=host_env(env),
                                    stdin=slave if tty else subprocess.DEVNULL,
                                    stdout=slave if tty else subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, timeout=15)
        finally:
            if tty:
                finished.set()
                reader.join()
            os.close(slave)
            os.close(master)
        if tty:
            result.stdout = output.decode()
        self.assertFalse(self.calls.exists(), args)
        return result

    def defaults(self, *args):
        result = self.invoke("lead", "defaults", *args, tty=False, owner=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def launch(self, *args, setting=None, tty=True):
        result = self.invoke(*args, tty=tty)
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = shlex.split(result.stdout)
        self.assertEqual(argv[:4], ["docker", "run", "--rm", "-it" if tty else "-i"])
        values = [(argv[i-1], v) for i, v in enumerate(argv) if v.startswith(ENV + "=")]
        self.assertEqual(values, [("-e", f"{ENV}={setting}")] if setting else [])
        return argv[argv.index("ccbox:latest") + 1:]

    def reject(self, *args):
        result = self.invoke(*args)
        self.assertNotEqual(result.returncode, 0, args)
        self.assertEqual(result.stdout, "")
        return result.stderr

    def test_owner_setting_and_per_launch_override(self):
        self.assertIs(self.defaults()["codexIsolation"], True)
        self.assertEqual(self.launch("--agent", "codex", setting="on"), ["codex"])
        for saved, override in (("off", "on"), ("on", "off")):
            with self.subTest(saved=saved):
                self.assertIs(self.defaults("codex-isolation", saved)["codexIsolation"], saved == "on")
                self.assertEqual(self.launch("--agent", "codex", SETTING, override, "--", *RESTORE,
                                             setting=override), ["codex", *RESTORE])
                self.assertEqual(self.launch("--agent", "codex", "--", *RESTORE, setting=saved),
                                 ["codex", *RESTORE])
                self.assertIs(self.defaults()["codexIsolation"], saved == "on")

    def test_legacy_registry_defaults_to_on_without_rewriting(self):
        self.defaults("codex", "leader")
        old = json.loads(self.registry.read_text())
        del old["defaults"]["codexIsolation"]
        self.registry.write_text(json.dumps(old))
        self.launch("--agent", "codex", setting="on")
        self.assertEqual(self.defaults(), dict(old["defaults"], codexIsolation=True))
        self.assertEqual(json.loads(self.registry.read_text()), old)
        self.defaults("codex-isolation", "off")
        updated = json.loads(self.registry.read_text())
        self.assertEqual(updated["defaults"], dict(old["defaults"], codexIsolation=False))

    def test_invalid_setting_and_damaged_registry(self):
        self.defaults("codex-isolation", "off")
        before = self.registry.read_bytes()
        result = self.invoke("lead", "defaults", "codex-isolation", "false", tty=False, owner=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.registry.read_bytes(), before)
        for args in ([SETTING], [SETTING, "false"], [SETTING, "off", SETTING, "on"],
                     [SETTING, "off", "login"]):
            self.assertIn(SETTING, self.reject("--agent", "codex", *args))
        self.assertIn(SETTING, self.reject(SETTING, "on"))
        bad = json.loads(before)
        bad["defaults"]["codexIsolation"] = "false"
        self.registry.write_text(json.dumps(bad))
        self.assertIn("Codex", self.reject("--agent", "codex"))

    def test_other_entry_points_and_pipe_ignore_setting(self):
        self.defaults("codex-isolation", "off")
        self.assertEqual(self.launch("--agent", "codex", "login"), ["codex", "login", "--device-auth"])
        self.assertEqual(self.launch("--agent", "codex", "shell"), ["bash"])
        self.assertEqual(self.launch("--agent", "codex", "--", "exec", "check", tty=False),
                         ["codex", "exec", "check"])
        for agent, binary in (("claude", "claude"), ("agy", "agy"), ("cursor", "cursor-agent")):
            self.assertEqual(self.launch("--agent", agent), [binary])

    def test_ambiguous_codex_restore_never_reaches_claude(self):
        for args in (RESTORE, RESTORE[:2], RESTORE[2:], ["--no-daemon"]):
            with self.subTest(args=args):
                self.assertIn("Claude", self.reject(*args))
        for args in (["-c"], ["-c", "continue this work"], ["--resume", SESSION]):
            self.assertEqual(self.launch(*args), ["claude", *args])

    def test_team_start_validates_and_consumes_override(self):
        args = ["--request", "r1", "--worktree", "identity:wt2:local:instance", "--spec", "检查"]
        with patch.dict(os.environ, {"CCBOX_ORCA_LEAD_AGENTS": "codex,claude"}):
            plain, _ = org_spawn.parse([*args, "--agent", "codex"])
            self.assertNotIn(SETTING, plain)
            for setting in ("on", "off"):
                opts, grants = org_spawn.parse([*args, "--agent", "codex", SETTING, setting])
                self.assertEqual(opts[SETTING], setting)
                self.assertEqual(grants, [])
                self.assertEqual(org_spawn.argv(opts, []), org_spawn.argv(plain, []))
            for agent, tail in (("claude", ["on"]), ("codex", ["auto"]), ("codex", []),
                                ("codex", ["off", SETTING, "on"])):
                with self.subTest(agent=agent, tail=tail), self.assertRaises(Refused):
                    org_spawn.parse([*args, "--agent", agent, SETTING, *tail])


if __name__ == "__main__":
    unittest.main()
