"""Run the exact probe using private simulated /proc, HOME and client binaries."""
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
from session_probe import PROBE

A = "00000000-0000-7000-8000-000000000001"
B = "00000000-0000-7000-8000-000000000002"
NO = dict(sessionId=None, version=None, isolated=None, verified=False)
SECRET = "fixture-only:" + "never show this value"


class SessionProbe(unittest.TestCase):
    def setUp(self):
        self.base = new_fixture()
        self.home, self.proc, self.local = [self.base / n for n in ("home", "proc", "usr-local")]
        self.project = self.base / "中文 目录"
        self.project.mkdir()
        self.program = PROBE.replace('Path("/home/dev")', f"Path({str(self.home)!r})").replace(
            'Path("/proc")', f"Path({str(self.proc)!r})").replace(
            'Path("/usr/local")', f"Path({str(self.local)!r})").replace(
            "DEV, ROOT = 1000, 0", f"DEV, ROOT = {os.getuid()}, {os.getuid()}")
        self.process(1, "docker-init", parent=0)
        self.codex = self.home / ".codex"
        self.claude = self.home / ".claude"
        self.logdir = self.codex / "sessions" / "2024/01/02"
        self.lockdir = self.codex / "thread-writer-locks"
        self.logdir.mkdir(parents=True)
        self.lockdir.mkdir()

    def process(self, pid=7, name="codex", parent=1, session=1, tty=34816, args=("--no-daemon",)):
        process = self.proc / str(pid)
        (process / "fd").mkdir(parents=True)
        (process / "fdinfo").mkdir()
        binary = self.local / "bin" / name
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.touch(mode=0o755)
        (process / "exe").symlink_to(binary)
        data = [pid, f"({name})", "S", parent, session, session, tty, session if tty else -1,
                *([0] * 13), 12345, 0]
        (process / "stat").write_text(" ".join(map(str, data)))
        self.cmdline(process, args, name)
        return process

    def cmdline(self, process, args, name="codex"):
        (process / "cmdline").write_bytes("\0".join([name, *args, SECRET, ""]).encode())

    def run_probe(self, agent="codex", expected="", mode="live"):
        p = subprocess.run([sys.executable, "-ISB", "-X", "utf8", "-c", self.program,
                            agent, str(self.project), expected, mode],
                           cwd=self.base, env={"LANG": "en_US.UTF-8", "HOME": str(self.home),
                                               "TMPDIR": str(self.base)}, capture_output=True, timeout=5)
        self.assertEqual(p.returncode, 0)
        self.assertFalse(p.stderr)
        self.assertNotIn(SECRET.encode(), p.stdout)
        self.assertNotIn(str(self.base).encode(), p.stdout)
        return json.loads(p.stdout)

    def log(self, sid=A, cwd=None):
        path = self.logdir / f"rollout-2024-01-02T03-04-33-{sid}.jsonl"
        payload = dict(cwd=str(cwd or self.project), cli_version="0.177.4", id=sid, private=SECRET)
        path.write_text(json.dumps(dict(type="session_meta", payload=payload)) + "\n" + SECRET)
        lock = self.lockdir / f"{sid}.lock"
        lock.touch()
        return lock, path

    def writer(self, process, sid=A, number=4):
        lock, path = self.log(sid)
        (process / "fd" / str(number)).symlink_to(lock)
        (process / "fd" / str(number+1)).symlink_to(path)
        details = f"flags:\t02400002\nlock:\t1: FLOCK  ADVISORY  WRITE {process.name} 00:3f:455193 0 EOF\n"
        (process / "fdinfo" / str(number)).write_text(details)
        return lock, path

    def daemon(self, parent=7):
        self.process(args=("--no-alt-screen",))
        pid = self.process(41, parent=parent, session=41, tty=0,
                           args=("app-server", "--listen", "local", "--managed-daemon"))
        cached = self.codex / "packages/app-server-daemon/releases/0.177.4-linux/bin/codex"
        cached.parent.mkdir(parents=True)
        cached.write_bytes((pid / "exe").read_bytes())
        (pid / "exe").unlink()
        (pid / "exe").symlink_to(cached)
        helper = self.process(93, parent=parent, session=93, tty=0,
                              args=("app-server", "daemon", "pid-update-loop"))
        (helper / "exe").unlink()
        (helper / "exe").symlink_to(cached)
        _, path = self.writer(pid)
        path.write_text(path.read_text().replace('"payload": {', '"payload": {"originator":"codex-tui",'))
        return pid

    def claude_session(self, active=True):
        folder = self.claude / "sessions"
        folder.mkdir(parents=True)
        row = dict(sessionId=A, cwd=str(self.project), pid=7)
        if active:
            (folder / "7.json").write_text(json.dumps(row))
        encoded = re.sub("[^a-zA-Z0-9]", "-", str(self.project))
        project = self.claude / "projects" / encoded
        project.mkdir(parents=True)
        log = project / f"{A}.jsonl"
        log.write_text('{"type":"snapshot"}\n' + json.dumps(dict(row, version="2.1.346", private=SECRET)))
        return log

    def test_unique_live_ignores_other_docker_exec(self):
        self.writer(self.process())
        self.writer(self.process(pid=17, parent=0, session=17), B)
        self.assertEqual(self.run_probe(),
                         dict(sessionId=A, version="0.177.4", verified=True, isolated=True))
        self.assertEqual(self.run_probe(expected=B), NO)

    def test_npm_tui_and_unrelated_sibling(self):
        self.process(7, "node")
        self.writer(self.process(9, parent=7))
        self.assertTrue(self.run_probe()["verified"])
        self.writer(self.process(13, parent=7), B)
        self.assertEqual(self.run_probe(), NO)

    def test_continuation_export_is_opt_in_and_checks_writer_and_turn(self):
        proc=self.process(args=("--no-daemon","--yolo"))
        _,log=self.writer(proc)
        context=dict(type="turn_context",payload=dict(model="qa",effort="high",
                     approval_policy="never",sandbox_policy=dict(mode="lab"),text=SECRET))
        with log.open("a") as out:
            out.write("\n"+json.dumps(context)+"\n")
        first=self.run_probe(mode="continuation")
        self.assertTrue(first["process"]["bypass"])
        self.assertTrue(first["process"]["noDaemon"])
        self.assertEqual(first["writer"],[7,12345])
        self.assertNotIn("turn",self.run_probe())
        context["payload"]["approval_policy"]="on-request"
        with log.open("a") as out:
            out.write(json.dumps(context)+"\n")
        self.assertNotEqual(first["turn"],self.run_probe(mode="continuation")["turn"])
        self.assertEqual(self.run_probe(mode="continuation",expected=B),NO)

    def test_exec_or_nested_shell_is_not_the_tui(self):
        self.writer(self.process(8, parent=0, session=8))
        self.assertEqual(self.run_probe(), NO)
        self.process(7, "bash")
        self.writer(self.process(12, parent=7), B)
        self.assertEqual(self.run_probe(), NO)

    def test_conflicting_writers_refused_even_with_expected_id(self):
        pid = self.process()
        self.writer(pid)
        self.writer(pid, B, 6)
        self.assertEqual(self.run_probe(expected=A), NO)

    def test_actual_foreground_writer_without_flag(self):
        self.writer(self.process(args=("--no-alt-screen",)))
        self.assertEqual(self.run_probe(),
                         dict(sessionId=A, version="0.177.4", verified=True, isolated=True))

    def test_flag_in_prompt_or_option_value_allows_proven_daemon(self):
        self.daemon()
        for args in (("--", "--no-daemon"), ("resume", A, "--", "--no-daemon"),
                     ("-c", "--no-daemon"), ("--config=name=--no-daemon",),
                     ("fork", "--profile", "--no-daemon", A),
                     ("resume", A, "--model", "--no-daemon"),
                     ("--image", "--no-daemon"), ("--env", "--no-daemon")):
            with self.subTest(args=args):
                self.cmdline(self.proc / "7", args)
                self.assertEqual(self.run_probe(),
                                 dict(sessionId=A, version="0.177.4", verified=True, isolated=False))

    def test_real_flag_anywhere_forbids_daemon_fallback(self):
        self.daemon()
        for args in (("--no-daemon",), ("--no-alt-screen", "--no-daemon"),
                     ("--profile", "qa", "--model=gpt-6", "--no-daemon", "resume", A),
                     ("resume", "--no-daemon", A), ("fork", A, "--no-daemon", "--", SECRET),
                     ("resume", A, "-c", 'model_reasoning_effort="high"', "--no-daemon"),
                     ("--config", "a=" + "x"*17000, "resume", A, "--no-daemon")):
            with self.subTest(first=args[0], count=len(args)):
                self.cmdline(self.proc / "7", args)
                self.assertEqual(self.run_probe(expected=A), NO)

    def test_partial_or_wrong_foreground_proof_forbids_daemon_fallback(self):
        self.daemon()
        tui = self.proc / "7"
        self.writer(tui, B)
        self.assertEqual(self.run_probe(expected=A), NO)
        self.assertEqual(self.run_probe(),
                         dict(sessionId=B, version="0.177.4", verified=True, isolated=True))
        (tui / "fd/5").unlink()
        self.assertEqual(self.run_probe(expected=A), NO)

    def test_daemon_checks_terminal_parent_and_unique_writer(self):
        pid = self.daemon()
        self.assertEqual(self.run_probe(),
                         dict(sessionId=A, version="0.177.4", verified=True, isolated=False))
        self.writer(pid, B, 6)
        self.assertEqual(self.run_probe(expected=A), NO)

    def test_daemon_orphan_cannot_establish_ownership(self):
        self.daemon(parent=1)
        self.assertEqual(self.run_probe(expected=A), NO)

    def test_different_daemon_binary_refused(self):
        pid = self.daemon()
        (pid / "exe").write_bytes(b"different binary")
        self.assertEqual(self.run_probe(expected=A), NO)

    def test_open_but_unlocked_is_not_live(self):
        pid = self.process()
        self.writer(pid)
        (pid / "fdinfo/4").write_text("flags: 02400002\n")
        self.assertEqual(self.run_probe(), NO)

    def test_history_uses_exact_id_with_same_directory(self):
        self.log()
        self.log(B)
        self.assertEqual(self.run_probe(expected=A, mode="history"),
                         dict(sessionId=A, version="0.177.4", verified=True, isolated=None))
        self.assertEqual(self.run_probe(mode="history"), NO)
        self.assertEqual(self.run_probe(mode="history", expected="../" + A), NO)
        self.assertEqual(self.run_probe(mode="other", expected=A), NO)

    def test_writer_conflict_and_after_sigkill(self):
        lock, _ = self.log()
        with lock.open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertEqual(self.run_probe(mode="history", expected=A), NO)
        self.assertTrue(self.run_probe(mode="history", expected=A)["verified"])
        lock.unlink()
        self.assertEqual(self.run_probe(mode="history", expected=A), NO)

    def test_wrong_cwd_duplicate_keys_and_ambiguous_files(self):
        _, path = self.log(cwd=self.base)
        self.assertEqual(self.run_probe(mode="history", expected=A), NO)
        self.log()
        path.write_text(path.read_text().replace('"id":', '"id":"other","id":'))
        self.assertEqual(self.run_probe(mode="history", expected=A), NO)
        self.log()
        duplicate = path.parent / path.name.replace("33-", "36-")
        self.assertNotEqual(path, duplicate)
        duplicate.write_bytes(path.read_bytes())
        self.assertEqual(self.run_probe(mode="history", expected=A), NO)

    def test_symlink_and_hard_link_are_not_evidence(self):
        _, path = self.writer(self.process())
        os.link(path, self.base / "copy")
        self.assertEqual(self.run_probe(), NO)
        (self.base / "copy").unlink()
        new = self.logdir.rename(self.base / "moved")
        self.logdir.symlink_to(new)
        self.assertEqual(self.run_probe(), NO)
        self.assertEqual(self.run_probe(mode="history", expected=A), NO)

    def test_claude_live_pid_and_transcript(self):
        self.process(7, "claude")
        data = self.claude_session()
        self.assertEqual(self.run_probe("claude"),
                         dict(sessionId=A, version="2.1.346", verified=True, isolated=None))
        self.assertEqual(self.run_probe("claude", B), NO)
        self.assertEqual(self.run_probe("claude", A, "history"), NO)
        data.write_text(data.read_text().replace(A, B))
        self.assertEqual(self.run_probe("claude"), NO)

    def test_claude_npm_binary_only_at_the_verified_install_path(self):
        proc=self.process(7, "claude.exe")
        self.claude_session()
        self.assertEqual(self.run_probe("claude"),NO)
        binary=self.local/"lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe"
        binary.parent.mkdir(parents=True)
        binary.touch(mode=0o755)
        (proc/"exe").unlink()
        (proc/"exe").symlink_to(binary)
        self.assertTrue(self.run_probe("claude")["verified"])
        binary.chmod(0o777)
        self.assertEqual(self.run_probe("claude"),NO)

    def test_claude_history_cwd_collision(self):
        data = self.claude_session(False)
        self.assertTrue(self.run_probe("claude", A, "history")["verified"])
        data.write_text(json.dumps(dict(sessionId=A, cwd=str(self.base))))
        self.assertEqual(self.run_probe("claude", A, "history"), NO)

    def test_unsupported_agents_never_guess(self):
        self.writer(self.process())
        for name in ("antigravity", "cursor", "other"):
            self.assertEqual(self.run_probe(name, A, "live"), NO)
            self.assertEqual(self.run_probe(name, A, "history"), NO)


if __name__ == "__main__":
    unittest.main()
