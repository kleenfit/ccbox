"""Owner console against synthetic local terminals. Never open a real Orca or Docker endpoint."""
import json
import os
from pathlib import Path
import pty
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "orca/lib")]
from fixture_paths import new_fixture
from maint_paths import host_env
import lead_ui
import org_cli as cli
import org_state as db
from worktree_host import Host, Refused


def tab(handle="term_host", **changes):
    row = dict(handle=handle, ptyId="p-"+handle, incarnationId="first", executionHostId="local",
               worktreeId="demo::/root", worktreePath="/root", connected=True, writable=True,
               verdict="live", orphaned=False, agentIdentity="codex",
               title="secret-title", preview="secret-preview", command="secret-command")
    return dict(row, **changes)


class LocalOnly(unittest.TestCase):
    def setUp(self):
        self.case = new_fixture("console-")
        self.home = self.case / "home"
        self.home.mkdir()
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.orca = self.bin / "orca"
        self.orca.write_text("""#!/bin/bash
set -eu
[ -z "${ORCA_TERMINAL_HANDLE:-}${ORCA_ENVIRONMENT:-}${CCBOX_TEST_TOKEN:-}" ] || exit 98
echo "$*" >> "$HOME/calls"
case "$*" in
  'terminal list --limit 400 --environment local --json'|'terminal show --terminal term_host --environment local --json')
    cat "$HOME/reply" ;;
  *) exit 97 ;;
esac
""")
        self.orca.chmod(0o700)
        fake = self.bin / "docker"
        fake.write_text('#!/bin/bash\necho "$1" >> "$HOME/docker"\nexit 91\n')
        fake.chmod(0o700)
        self.env = dict(HOME=str(self.home), PATH=f"{self.bin}:/usr/bin:/bin",
                        TMPDIR=str(self.home), GIT_CEILING_DIRECTORIES=str(self.case),
                        GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
                        ORCA_TERMINAL_HANDLE="term_host", ORCA_ENVIRONMENT="remote")
        self.enterContext(patch.dict(os.environ, self.env))
        self.s = db.initial()
        self.actions = []
        self.reply([tab()])

    def reply(self, rows, runtime="rt", **changes):
        data = dict(terminals=rows, hostScope=dict(hostIds=["local"], omittedHostIds=[]),
                    truncated=False, totalCount=len(rows))
        data.update(changes)
        (self.home / "reply").write_text(json.dumps(dict(ok=True, _meta=dict(runtimeId=runtime),
                                                       result=data)))

    def register(self, item, sid="abc", **changes):
        path = self.home / ("ccbox-orca." + sid)
        path.mkdir(mode=0o700)
        row = dict(id=sid, role="worker", agent="codex", mode="run", native=False, manager=None,
                   status="active", priv=str(path), pid=os.getpid(), cid="c"*64, root=str(ROOT),
                   runtime="rt", term=item["handle"], tree=item["worktreeId"], project=item["worktreePath"],
                   instance=item["ptyId"]+":"+item["incarnationId"])
        row.update(changes)
        self.s["sessions"][sid] = row
        for name, key in (("team-id","id"), ("pid","pid"), ("cid","cid")):
            (path / name).write_text(str(row[key]))
        return row

    def screen(self, language="en"):
        def visit(load, appoint, defaults, closeout, **kwargs):
            return lead_ui.Screen(load, lambda *a: self.actions.append(a), self.fail, closeout,
                                  language=language, **kwargs)
        with patch.object(lead_ui, "run", visit):
            return cli.ui()

    def readonly(self, screen):
        for key in ("\t", "O", "D", "\r", "Y"):
            screen.key(key)
        self.assertIsNone(screen.proposed)
        self.assertFalse(self.actions)
        self.assertFalse((self.home / "docker").exists())

    def test_host_codex_is_visible_but_never_an_employee(self):
        self.assertEqual([], cli.view(self.s)["sessions"])
        screen = self.screen()
        text = screen.draw(100, 20, False)
        for label in ("Host", "Codex", "term_host", "read-only"):
            self.assertIn(label, text)
        self.assertNotIn("secret-", str(screen.rows) + text)
        self.readonly(screen)
        self.assertFalse((self.home / ".config").exists())
        self.assertEqual(["terminal list --limit 400 --environment local --json"],
                         (self.home / "calls").read_text().splitlines())

    def test_redirected_console_does_not_assign_a_number_or_change_machine_list(self):
        def lead(*args):
            return subprocess.run([ROOT / "ccbox", "lead", *args], env=self.env, cwd=self.case,
                                  capture_output=True, text=True, timeout=8)
        before = lead("list")
        self.assertFalse((self.home / "calls").exists())
        summary = lead()
        self.assertEqual((summary.returncode, summary.stdout), (0, ""))
        self.assertIn("term_host", summary.stderr)
        self.assertIn("read-only", summary.stderr)
        self.assertNotIn("secret-", summary.stderr)
        self.assertEqual([], json.loads(before.stdout)["sessions"])
        self.assertEqual(before.stdout, lead("list").stdout)
        self.assertFalse((self.home / ".config").exists())
        self.assertEqual(1, len((self.home / "calls").read_text().splitlines()))

    def test_registry_match_same_tree_duplicate_agent_and_replaced_instance(self):
        original = tab("term_own")
        self.register(original)
        db.commit(self.s)
        self.reply([original, tab(), tab("term_old", verdict="exited", connected=False,
                                       writable=False, ptyId=None, incarnationId=None)])
        before = (db.store() / "registry.json").read_bytes()
        with patch.object(cli, "stale", side_effect=AssertionError("sweep")), \
                patch.object(db, "commit", side_effect=AssertionError("write")):
            screen = self.screen()
            self.assertEqual(2, len(screen.rows))
            self.assertEqual("managed", screen.rows["abc"]["source"])
            self.assertIn("Independent Worker", screen.draw(100, 20, False))
            screen.key("\t")
            self.assertEqual("leader", screen.proposed)
            self.reply([dict(original, incarnationId="replacement"), tab()])
            screen.key("\r")
            self.assertFalse(self.actions)
            self.assertTrue(screen.rows["abc"]["readOnly"])
            self.assertEqual(3, len(screen.rows))
            self.readonly(screen)
            self.reply([original])
            screen.key("R")
            screen.key("\t")
            screen.key("\r")
            self.assertEqual([("abc", "leader", self.s["version"])], self.actions)
        self.assertEqual(before, (db.store() / "registry.json").read_bytes())

    def test_failed_registration_and_lost_record_distinct(self):
        row = self.register(tab("term_lost"), status="lost")
        db.commit(self.s)
        root = self.home / "ccbox-orca.failed"
        root.mkdir(mode=0o700)
        (root / "info").write_text("claude\n/other\nterm_host\ndate\n")
        (root / "pid").write_text(str(os.getpid()))
        (root / "team-managed").write_text("failed\nrt\nterm_host\np-term_host:first\ndemo::/root\n")
        screen = self.screen("zh-CN")
        self.assertEqual({"failed","lost"}, {r["source"] for r in screen.rows.values()})
        self.assertIn("登记失败", screen.draw(110, 22, False))
        self.assertIn("失联", screen.draw(110, 22, False))
        self.readonly(screen)
        screen.key("down")
        self.readonly(screen)
        self.reply([tab(incarnationId="new")])
        newer = self.screen()
        self.assertNotIn("failed", {r["source"] for r in newer.rows.values()})
        self.assertTrue(newer.rows[row["id"]]["readOnly"])
        self.assertNotIn("secret-", str(newer.rows))

    def test_old_bridge_no_receipt_not_treated_as_verified_or_transferred(self):
        root = self.home / "ccbox-orca.legacy"
        root.mkdir(mode=0o700)
        (root / "pid").write_text(str(os.getpid()))
        (root / "info").write_text("claude\n/wrong\nterm_host\ndate\n")
        (root / "team-managed").touch()
        screen = self.screen()
        self.assertIn("Registration unverified", screen.draw(90, 18, False))
        self.assertIn("/root", screen.draw(90, 18, False))
        self.assertIn("--resume", screen.draw(90, 18, False))
        self.readonly(screen)

    def test_real_bridge_failed_join_blocks_dispatch_and_legacy_appointment(self):
        # Simulate a workspace change after the launch precheck. The actual
        # bridge must refuse join and the shim must not forward a dispatch.
        priv = self.home / "ccbox-orca.test"
        priv.mkdir(mode=0o700)
        (priv / "info").write_text(f"claude\n{self.case}\nterm_host\ndate\n")
        (priv / "cid").write_text("b"*64)
        (priv / "lead").touch()
        (priv / "mounts.json").write_text(json.dumps(dict(terminal="term_host", agent="claude",
            mode="run", project=str(self.case), common=str(self.case / ".git"))))
        self.reply([tab()], terminal=tab())
        self.orca.write_text("""#!/bin/bash
echo "$*" >> "$HOME/calls"
case "$1 $2" in
  "terminal show"|"terminal list") cat "$HOME/reply" ;;
  "terminal read") echo '{"ok":true,"_meta":{"runtimeId":"rt"},"result":{"terminal":{"handle":"term_host","status":"running"}}}' ;;
  *) exit 97 ;;
esac
""")
        docker = self.bin / "docker"
        docker.write_text("""#!/bin/bash
case "$1 $2" in
  "container inspect") echo running ;;
  "exec -i") exec /bin/bash "$SHIM" __relay ;;
  *) exit 91 ;;
esac
""")
        env = dict(self.env, CCBOX_TEAM_MANUAL="", CCBOX_ORCA_BIN=str(self.orca),
                   CCBOX_ORCA_DOCKER=str(docker), CCBOX_ORCA_COMMON=str(self.case / ".git"),
                   CCBOX_ORCA_LOG=str(self.home / "bridge.log"), CCBOX_ORCA_DIR=str(self.home / "relay"),
                   CCBOX_ORCA_WAIT_READY="7", CCBOX_ORCA_WAIT_REPLY="7", SHIM=str(ROOT / "orca/shim"))
        bridge = subprocess.Popen([ROOT / "orca/bridge", priv, self.case, "test", "run"],
                                  cwd=self.case, env=env, stdin=subprocess.DEVNULL)
        try:
            denied = subprocess.run([env["SHIM"], "orchestration", "worker-start", "--agent", "codex",
                                     "--spec", "synthetic"], env=env, cwd=self.case, capture_output=True,
                                    timeout=16)
            self.assertEqual(126, denied.returncode, denied.stderr)
            self.assertNotIn("worker-start", (self.home / "calls").read_text())
            self.assertFalse((priv / "team-id").exists())
            self.assertFalse((priv / "lead").exists())
            self.assertIn("Registration failed", self.screen().draw(100, 20, False))
            legacy = subprocess.run([ROOT / "ccbox", "lead", "1"], env=self.env,
                                    cwd=self.case, capture_output=True, timeout=8)
            self.assertNotEqual(0, legacy.returncode)
            self.assertFalse((priv / "lead").exists())
        finally:
            bridge.terminate()
            bridge.wait(timeout=8)
        self.assertFalse(priv.exists())

    def test_missing_partial_malformed_and_incomplete_are_unknown_not_empty(self):
        for options in (dict(truncated=True), dict(totalCount=1), dict(runtime=""),
                        dict(hostScope=dict(hostIds=["local"], omittedHostIds=["other"]))):
            self.reply([], **options)
            text = self.screen().draw(48,14,False)
            self.assertIn("unknown", text.lower())
            self.assertNotIn("Staff 0", text)
            self.assertNotIn("No staff", text)
        for rows in ([tab(),tab()], [tab(executionHostId="remote")], [tab(orphaned=True)]):
            self.reply(rows)
            self.assertIn("unknown", self.screen().draw(80,18,False).lower())
        (self.home / "reply").write_text("{")
        self.assertIn("未知", self.screen("zh-CN").draw(48,14,False))
        self.reply([])
        self.assertIn("No staff", self.screen().draw(80,20,False))
        self.orca.unlink()
        self.assertIn("unknown", self.screen().draw(80,20,False).lower())

    def test_unknown_cannot_edit_and_missing_bridge_never_sweeps(self):
        record = self.register(tab())
        db.commit(self.s)
        self.reply([tab()], truncated=True)
        self.readonly(self.screen())
        self.reply([tab()])
        (Path(record["priv"]) / "team-id").unlink()
        screen = self.screen()
        self.assertTrue(screen.rows["abc"]["readOnly"])
        self.readonly(screen)
        self.assertEqual("active", json.loads((db.store() / "registry.json").read_text())["sessions"]["abc"]["status"])

    def launch(self, *, tty=True, resume=True):
        master, slave = pty.openpty()
        try:
            argv = [self.install / "ccbox", "--agent", "claude"]
            if resume:
                argv.extend(["--", "--resume", "secret-prompt"])
            fd = slave if tty else subprocess.DEVNULL
            return subprocess.run(argv, cwd=self.project, env=host_env(self.env), stdin=fd, stdout=fd,
                                  stderr=subprocess.PIPE, timeout=12, text=True)
        finally:
            os.close(slave)
            os.close(master)

    def install_launcher(self):
        self.install = self.case / "install"
        for folder in ("lib", "orca"):
            shutil.copytree(ROOT / folder, self.install / folder, ignore=shutil.ignore_patterns("as", "log"))
        shutil.copy2(ROOT / "ccbox", self.install / "ccbox")
        self.project = self.case / "main"
        self.project.mkdir()

    def test_resume_in_wrong_checkout_stops_before_docker_and_points_to_real_tab(self):
        self.install_launcher()
        child = self.case / "组件 layer"
        def git(*args):
            subprocess.run(["/usr/bin/git", "-c", "core.hooksPath=/dev/null", *args], cwd=self.project,
                           env=self.env, check=True, stdout=subprocess.DEVNULL)
        git("init", "-q")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "-qm", "fixture", "--allow-empty")
        git("worktree", "add", "-q", "--detach", str(child))
        current = tab(worktreeId="demo::"+str(child), worktreePath=str(child))
        self.reply([], terminal=current)
        result = self.launch()
        self.assertNotEqual(0, result.returncode)
        for token in (str(child), str(self.project), "Orca", "--resume"):
            self.assertIn(token, result.stderr)
        for token in ("secret-", "已接上"):
            self.assertNotIn(token, result.stderr)
        self.assertFalse((self.home / "docker").exists())
        self.assertFalse(list(self.home.glob("ccbox-orca.*")))
        self.project = child
        self.assertNotEqual(0, self.launch().returncode)  # sentinel Docker denies the next step
        self.assertTrue((self.home / "docker").exists())
        self.assertNotIn("secret-", (self.home / "calls").read_text())

    def test_workspace_guard_checks_subdirectories_redirects_and_unknown_before_docker(self):
        self.install_launcher()
        root = self.project
        (root / ".git").mkdir()
        current = tab(worktreeId="demo::"+str(root), worktreePath=str(root))
        self.reply([], terminal=current)
        marker = self.home / "docker"
        inside = root / "合法 子目录"
        nested = root / "linked"
        other = self.case / "main-other"
        for path in (inside, nested, other):
            path.mkdir()
        (nested / ".git").write_text("gitdir: inaccessible\n")
        (nested / "src").mkdir()
        (root / "alias").symlink_to(other, target_is_directory=True)
        for path, tty, resume in ((other, True, False), (root/"alias", False, True),
                                  (nested/"src", True, True)):
            self.project = path
            with self.subTest(path=path):
                result = self.launch(tty=tty, resume=resume)
                self.assertIn("Worktree mismatch", result.stderr)
                self.assertNotIn("secret-", result.stderr)
                self.assertFalse(marker.exists())
        self.project = inside
        for item in (dict(current, worktreeId="demo::"+str(other)),
                     dict(current, incarnationId=None), dict(current, executionHostId="remote")):
            self.reply([], terminal=item)
            result = self.launch()
            self.assertIn("unknown", result.stderr)
            self.assertNotIn("secret-", result.stderr)
            self.assertFalse(marker.exists())
        self.reply([], terminal=current)
        self.launch()
        self.assertTrue(marker.exists())  # legal subdirectory reaches sentinel, no extra mounts
        marker.unlink()
        before = (self.home / "calls").read_bytes()
        self.env.pop("ORCA_TERMINAL_HANDLE")
        self.project = other
        self.launch()
        self.assertTrue(marker.exists())
        self.assertEqual(before, (self.home / "calls").read_bytes())

    def test_postcheck_still_rejects_changed_path_or_reused_handle(self):
        original = tab()
        class Check:
            handle, instance, tree, project = "term_host", "p-term_host:first", "demo::/root", "/root"
            def call(self, *args):
                return {"terminal": self.term}
        host = Check()
        host.term = original
        Host.check_terminal(host)
        for changed in (dict(worktreePath="/other"), dict(worktreeId="other::/root"),
                        dict(incarnationId="other"), dict(executionHostId="remote")):
            host.term = dict(original, **changed)
            with self.assertRaises(Refused):
                Host.check_terminal(host)


if __name__ == "__main__":
    unittest.main()
