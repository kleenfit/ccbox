"""Test the actual dev-init script in a disposable home, with a PTY and local CLI doubles."""
import json
import os
from pathlib import Path
import pty
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import dev_init, new_fixture


ROOT = Path(__file__).resolve().parents[1]
IMAGE = ROOT / "image"
FLAG = "--no-daemon"
SESSION = "00000000-0000-7000-8000-000000000001"
FAKE = r'''#!/bin/bash
if [ "$#" = 1 ] && [ "$1" = --help ] && [ ! -t 0 ]; then
  echo probe >> "$HOME/probes"
  case "$CAPABILITY" in
    unknown) exit 3 ;;
    old) echo 'No such option: --no-daemon'; exit 0 ;;
  esac
  printf 'Commands:\n  new-tool        A future command\n\nOptions:\n      --no-daemon\n'
  exit 0
fi
printf '%s\0' "${0##*/}" "$@" > "$HOME/argv"
'''


class CodexIsolation(unittest.TestCase):
    def setUp(self):
        base = new_fixture()
        self.home = base / "home"
        for name in (".claude", ".codex", ".gemini", ".cursor"):
            (self.home / name).mkdir(parents=True)
        layer = base / "layer"
        shutil.copytree(IMAGE / "seed", layer / "seed")
        shutil.copyfile(IMAGE / "bin/guide.py", layer / "guide.py")
        for agent in ("claude", "codex", "agy", "cursor"):
            (layer / agent).mkdir()
            shutil.copyfile(IMAGE / "policy/container-AGENTS.md", layer / agent / "AGENTS.md")
            (layer / agent / "trust.py").write_text("")
        self.script = dev_init(IMAGE / "bin/dev-init.sh")
        for name in ("codex", "claude", "agy", "cursor-agent", "bash"):
            app = base / name
            app.write_text(FAKE)
            app.chmod(0o700)
        self.env = dict(HOME=str(self.home), TMPDIR=str(self.home),
                        GIT_CEILING_DIRECTORIES=str(self.home.parent), LAYER=str(layer), LANG="en_US.UTF-8",
                        PATH=f"{base}:{Path(sys.executable).parent}:/usr/bin:/bin")

    def launch(self, *args, agent="codex", cmd="codex", tty=(True, True), capability="new",
               mode=None, rc=0, probes=0):
        env = dict(self.env, CAPABILITY=capability, CCBOX_AGENT=agent)
        if mode is not None:
            env["CCBOX_CODEX_ISOLATION"] = mode
        record = self.home / "argv"
        help_log = self.home / "probes"
        for output in (record, help_log):
            output.unlink(missing_ok=True)
        master, slave = pty.openpty()
        try:
            proc = subprocess.run(["/bin/bash", "-c", self.script, "fixture", cmd, *args],
                                  stdin=slave if tty[0] else subprocess.DEVNULL,
                                  stdout=slave if tty[1] else subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, cwd=self.home, env=env,
                                  timeout=8)
        finally:
            os.close(slave)
            os.close(master)
        self.assertEqual(proc.returncode, rc, proc.stderr)
        self.assertEqual(help_log.read_text().splitlines() if help_log.exists() else [],
                         ["probe"] * probes)
        self.stderr = proc.stderr
        if rc:
            self.assertFalse(record.exists())
            return None
        argv = record.read_bytes().decode().removesuffix("\0").split("\0")
        self.assertEqual(argv[0], cmd)
        return argv[1:]

    def test_default_and_explicit_enable(self):
        for mode in (None, "on"):
            self.assertEqual(self.launch(mode=mode, probes=1), [FLAG])
            self.assertEqual(self.launch("索引 回归", mode=mode, probes=1), [FLAG, "索引 回归"])

    def test_orca_and_dispatch_argv_unchanged(self):
        args = ["-c", "check_for_update_on_startup=false", FLAG,
                "--dangerously-bypass-approvals-and-sandbox", "--model", "gpt-6",
                "-c", 'model_reasoning_effort="high"', "检查索引更新并交付"]
        self.assertEqual(self.launch(*args, probes=1), args)
        self.assertEqual(self.launch(*args[:3], FLAG, *args[3:], probes=1), args)

    def test_exact_resume_fork_and_duplicate_flags(self):
        for name in ("resume", "fork"):
            args = ["-c", "check_for_update_on_startup=false", name, SESSION,
                    "--model", "gpt-6", "-c", 'model_reasoning_effort="medium"']
            self.assertEqual(self.launch(*args, probes=1), [FLAG, *args])
            self.assertEqual(self.launch(name, FLAG, SESSION, FLAG, probes=1), [name, FLAG, SESSION])
            self.assertEqual(self.launch(FLAG, name, FLAG, SESSION, probes=1), [FLAG, name, SESSION])

    def test_literal_arguments_and_flag_values(self):
        for args in (["--", FLAG], ["--", "agents"], ["--", "--remote"],
                     ["--model", "agents", "--profile", "exec", "resume", SESSION],
                     ["-C", "login", "fork", SESSION, "--", "queue"],
                     ["--config", "key=--no-daemon", "测试\n第二行"],
                     ["-c", 'name="$(exit 1)"', "恢复 ; $(echo x)"]):
            with self.subTest(args=args):
                self.assertEqual(self.launch(*args, probes=1), [FLAG, *args])
        self.assertEqual(self.launch(FLAG, "--", FLAG, probes=1), [FLAG, "--", FLAG])

    def test_disabled_preserves_native_configuration_even_on_old_client(self):
        for options in ([], ["resume", SESSION], ["-m", "gpt-6", "提示"]):
            self.assertEqual(self.launch(*options, mode="off", capability="old"), options)
        self.assertEqual(self.launch(FLAG, FLAG, "resume", SESSION, mode="off"),
                         [FLAG, "resume", SESSION])
        self.assertEqual(self.launch("--", FLAG, FLAG, mode="off"), ["--", FLAG, FLAG])

    def test_remote_cloud_and_agents_native_choices(self):
        for args in (["--remote", "unix:///endpoint", "resume", SESSION],
                     ["resume", "--remote=wss://demo.invalid", SESSION],
                     ["--cloud", "--env", "qa"], ["--model", "m", "agents"],
                     ["agents", "--remote", "ws://example.invalid"]):
            self.assertEqual(self.launch(*args), args)
        self.assertEqual(self.launch("agents", FLAG, FLAG), ["agents", FLAG])

    def test_non_tui_commands_and_probes(self):
        for args in (["login", "--device-auth"], ["logout"], ["--version"], ["-V"], ["--help"],
                     ["help", "resume"], ["resume", "--help"], ["-h"], ["queue", "demo"],
                     ["-c", "x=1", "exec", "resume", SESSION], ["e", "prompt"], ["review"],
                     ["-c", "features.plugins=false", "app-server"], ["mcp", "list"],
                     ["features", "list"], ["remote-control"], ["doctor"], ["sandbox", "bash"],
                     ["completion", "zsh"], ["archive", SESSION], ["delete", SESSION]):
            with self.subTest(args=args):
                self.assertEqual(self.launch(*args), args)
        self.assertEqual(self.launch("new-tool", "demo", probes=1), ["new-tool", "demo"])

    def test_user_rules_survive_supplement_resume_and_cli_modes(self):
        custom = self.home / ".codex/AGENTS.md"
        custom.write_text("custom")
        for mode in ("on", "off"):
            for operation in ("resume", "fork"):
                args = ["-a", "on-request", operation, SESSION, "业务原文"]
                result = self.launch(*args, mode=mode, probes=int(mode == "on"))
                if mode == "on":
                    self.assertEqual(result.pop(0), FLAG)
                self.assertEqual(result[0], "-c")
                key, value = result[1].split("=", 1)
                self.assertEqual(key, "developer_instructions")
                self.assertEqual(json.loads(value), (IMAGE / "policy/container-AGENTS.md").read_text())
                self.assertEqual(result[2:], args)
        for args in (["--version"], ["--help"], ["login", "--device-auth"], ["logout"]):
            self.assertEqual(self.launch(*args), args)
        for args in (["-c", 'developer_instructions="mine"'], ["--profile", "mine"],
                     ["--cd=other"], ["-C", "other"], ["-c", "profile=custom"]):
            self.assertEqual(self.launch(*args, mode="off"), args)
            self.assertIn("/opt/ccbox/guide.md", self.stderr)
        (self.home / ".codex/config.toml").write_text('developer_instructions="PRIVATE"')
        self.assertEqual(self.launch(mode="off"), [])
        self.assertIn("guide.md", self.stderr)
        self.assertNotIn("PRIVATE", self.stderr)
        self.assertEqual(custom.read_text(), "custom")

    def test_override_and_unsafe_rules(self):
        root = self.home / ".codex"
        rule = root / "AGENTS.md"
        override = root / "AGENTS.override.md"
        override.write_text("custom override")
        self.assertEqual(self.launch(mode="off")[:1], ["-c"])
        self.assertEqual(override.read_text(), "custom override")
        override.unlink()
        outside = self.home / "private"
        outside.write_text("ccbox-managed\nprivate")
        for link in (rule.symlink_to, rule.hardlink_to):
            link(outside)
            self.assertEqual(self.launch(mode="off"), [])
            self.assertIn("guide.md", self.stderr)
            self.assertEqual(outside.read_text(), "ccbox-managed\nprivate")
            rule.unlink()
        rule.write_text("custom\nccbox-managed\nkeep")
        self.launch(mode="off")
        self.assertEqual(rule.read_text(), "custom\nccbox-managed\nkeep")

    def test_legacy_update_and_secondary_rule_do_not_accumulate(self):
        text = (IMAGE / "policy/container-AGENTS.md").read_text()
        self.assertLess(len(text.encode()), 1200)
        for agent, root in (("codex", ".codex"), ("agy", ".gemini")):
            path = self.home / root / "AGENTS.md"
            path.write_text("<!-- ccbox-managed -->\nold")
            self.launch(agent=agent, cmd="bash")
            self.assertEqual(path.read_text(), text)
            stamp = path.stat().st_mtime_ns
            self.launch(agent=agent, cmd="bash")
            self.assertEqual(path.stat().st_mtime_ns, stamp)
            path.write_text(text.partition("\n")[2])
            self.assertEqual(self.launch(agent=agent, cmd="codex" if agent == "codex" else "agy",
                                         mode="off"), [])
            self.assertFalse((path.parent / "config/AGENTS.md").exists())
        path.write_text("custom")
        extra = path.parent / "config/AGENTS.md"
        private = self.home / "private"
        private.mkdir()
        extra.parent.symlink_to(private)
        self.launch(agent="agy", cmd="agy")
        self.assertIn("guide.md", self.stderr)
        self.assertEqual(list(private.iterdir()), [])
        extra.parent.unlink()
        self.launch(agent="agy", cmd="agy")
        self.assertEqual(extra.read_text(), text)
        self.assertEqual(path.read_text(), "custom")
        path.unlink()
        self.launch(agent="agy", cmd="agy")
        self.assertFalse(path.exists())
        extra.write_text(text.partition("\n")[2])
        self.launch(agent="agy", cmd="agy")
        self.assertFalse(path.exists())
        path.write_text("custom")
        extra.write_text("second custom")
        self.launch(agent="agy", cmd="agy")
        self.assertIn("guide.md", self.stderr)
        self.assertEqual(extra.read_text(), "second custom")

    def test_not_a_tty_or_not_codex(self):
        for tty in ((True, False), (False, True), (False, False)):
            self.assertEqual(self.launch("resume", SESSION, tty=tty), ["resume", SESSION])
        for agent, cmd in (("codex", "bash"), ("claude", "claude"), ("agy", "agy"),
                           ("cursor", "cursor-agent"), ("claude", "codex")):
            with self.subTest(agent=agent, cmd=cmd):
                self.assertEqual(self.launch("resume", SESSION, agent=agent, cmd=cmd),
                                 ["resume", SESSION])

    def test_unsupported_and_failed_probe(self):
        for capability in ("old", "unknown"):
            self.assertEqual(self.launch("resume", SESSION, capability=capability, probes=1),
                             ["resume", SESSION])
            self.assertIn("隔离未确认", self.stderr)
            self.launch(FLAG, "resume", SESSION, capability=capability, rc=64, probes=1)
            self.assertIn("未启动", self.stderr)


if __name__ == "__main__":
    unittest.main()
