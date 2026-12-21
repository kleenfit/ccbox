"""Managed admission with the real launcher, bridge, relay and synthetic local identities."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "orca/lib")]
from fixture_paths import new_fixture
import org_cli
import org_recovery as recovery
import org_state as db
import test_session_probe as evidence

ID = evidence.A
VOLUME = "ccbox-claude-home"
KEY = "b" * 32
GRANT = "00000000-0000-7000-8000-000000000003"


class Admission(unittest.TestCase):
    def setUp(self):
        case = new_fixture("admit-")
        self.home, self.project = case / "home", case / "demo"
        self.priv = self.home / "ccbox-orca.test"
        self.priv.mkdir(mode=0o700, parents=True)
        common = self.project / ".git"
        common.mkdir(parents=True)
        (common / "HEAD").write_text("ref: refs/heads/main\n")
        self.env = dict(HOME=str(self.home), TMPDIR=str(self.home), PATH="/usr/bin:/bin",
                        # Keep Apple's tool cache inside the fixture and compare stderr verbatim.
                        xcrun_db=str(case / "xcrun_db"),
                        CCBOX_DIR=str(ROOT), HOME_VOL=VOLUME, ORCA_TERMINAL_HANDLE="term_new",
                        CCBOX_ORCA_BIN=str(self.home / "orca"), CCBOX_ORCA_DOCKER=str(self.home / "docker"),
                        CCBOX_ORCA_COMMON=str(common), CCBOX_ORCA_DIR=str(self.home / ".ccbox-orca"),
                        CCBOX_ORCA_LOG=str(self.home / "log"), CASE=str(self.priv), CCBOX_TEAM_MANUAL="")

    def launch(self, *args, bad=False):
        script = r'''
set -eo pipefail
source "$CCBOX_DIR/orca/session.sh"
die() { echo "$1" >&2; exit 1; }
PASS=("$@"); AGENT=claude; TTY=-it; ORCA_PRIV="$CASE"
GIT_COMMON="$CCBOX_ORCA_COMMON"; PROJ="$PWD"; EXPLICIT_RO=(); EXPLICIT_RW=()
MOUNTS=(--mount "type=bind,source=$PWD,target=$PWD")
if [ -n "$BAD" ]; then MOUNTS=(); fi
session_mounts run "$CCBOX_DIR/orca/shim" "$CCBOX_ORCA_BIN"
printf '%s\0' "${launch_prefix[@]}" "${ARGS[@]}" "${MOUNTS[@]}"
'''
        p = subprocess.run(["/bin/bash", "-c", script, "sh", *args], cwd=self.project,
                           env=dict(self.env, BAD="1" if bad else ""), capture_output=True, timeout=8)
        if bad:
            self.assertNotEqual(p.returncode, 0)
            self.assertFalse(p.stdout)
            return
        self.assertEqual(0, p.returncode, p.stderr)
        prefix = p.stdout.decode().split("\0")
        self.assertEqual(prefix[:2], ["-ISB", "-c"])
        self.assertEqual(prefix[2], (ROOT / "orca/lib/launch_gate.py").read_text().rstrip())
        self.assertEqual(prefix[3], "")
        self.assertRegex(prefix[4], "^[0-9a-f]{32}$")
        self.assertEqual(prefix[5:8], ["--entrypoint", "/usr/bin/python3", "--mount"])
        self.assertIn(str(self.project), prefix[8])
        return prefix[4], p.stderr.decode()

    def gate(self, registration=KEY, grant="", timeout=5):
        program = (ROOT / "orca/lib/launch_gate.py").read_text()
        program = program.replace("/tmp/", str(self.home) + "/").replace(
            "/opt/ccbox/entrypoint.sh", "/bin/echo").replace("monotonic() + 30", f"monotonic() + {timeout}")
        return subprocess.run([sys.executable, "-ISB", "-c", program, grant, registration, "CLIENT"],
                              cwd=self.project, env=self.env, capture_output=True, text=True, timeout=timeout + 3)

    def test_snapshot_required_and_selectors_warn_without_leaking_arguments(self):
        self.launch("--resume", ID, bad=True)
        for args in (["--resume"], ["--resume", "PRIVATE-LABEL"], ["--continue"], ["-c"],
                     ["--permission-mode", "plan", "--resume"]):
            _, warning = self.launch(*args)
            self.assertIn("shared history", warning)
            self.assertIn("无法提前排重", warning)
            self.assertNotIn("PRIVATE-LABEL", warning + (self.priv / "mounts.json").read_text())
        for args in ([], ["--resume=" + ID], ["--resume", ID, "--fork-session"]):
            self.assertFalse(self.launch(*args)[1])

    def test_no_fallback_on_missing_bridge_or_explicit_management(self):
        script = r'''
set -eo pipefail
source "$CCBOX_DIR/orca/session.sh"
die() { echo "$1" >&2; exit 1; }
orca_bridge() { :; }
orca_front() { :; }
TTY=-it; NET=web; launch_prefix=()
session_prepare run
echo CLIENT
'''
        for extra, ok in (({"GIT_COMMON": str(self.project / ".git")}, False),
                          ({"MANUAL": "manual"}, False), ({"LEAD": "1"}, False),
                          ({}, True), ({"GIT_COMMON": "unused", "CCBOX_ORCA": "0"}, True)):
            p = subprocess.run(["/bin/bash", "-c", script], env=dict(self.env, **extra),
                               cwd=self.project, capture_output=True, timeout=4)
            self.assertEqual((p.returncode == 0, b"CLIENT" in p.stdout), (ok, ok), p.stderr)

    def test_grant_alone_timeout_replay_and_ticket(self):
        permit = self.home / ("ccbox-grant-" + GRANT)
        permit.touch()
        reply = self.home / (".ccbox-orca.J" + KEY)
        (self.home / (".ccbox-orca.J" + "a"*32)).write_text("registered\n")
        self.assertIn("Registration", self.gate(grant=GRANT, timeout=.1).stderr)
        self.assertTrue(permit.exists())
        reply.write_text("registered\n")
        self.assertEqual(self.gate(grant=GRANT).stdout.strip(), "CLIENT")
        self.assertFalse(reply.exists() or permit.exists())
        self.assertNotEqual(self.gate(timeout=.1).returncode, 0)
        reply.write_text("registered\n")
        self.assertIn("grant", self.gate(grant=GRANT, timeout=.1).stderr)
        permit.touch()
        self.assertEqual(self.gate("", GRANT).stdout.strip(), "CLIENT")
        reply.write_text("term_original\n")
        stopped = self.gate()
        self.assertNotEqual(stopped.returncode, 0)
        self.assertIn("term_original", stopped.stderr)
        self.assertIn("原终端", stopped.stderr)
        self.assertFalse(stopped.stdout)

    def bridge_case(self, valid, duplicate=False):
        nonce, _ = self.launch("--resume", ID)
        (self.priv / "cid").write_text("a"*64)
        path = str(self.project)
        tab = dict(handle="term_new", ptyId="pty", incarnationId="v1", executionHostId="local",
                   worktreeId="demo::" + path, connected=True, orphaned=False, status="running",
                   worktreePath=path if valid else str(self.home))
        tree = dict(id=tab["worktreeId"], path=path, instanceId="tree", hostId="local", repoId="demo",
                    identity=dict(instanceId="tree", key="wt2:local:tree", executionHostId="local"),
                    displayNameMode="fixed", displayName="demo", comment="", parentWorktreeId=None,
                    lineage=None, isMainWorktree=True, branch="refs/heads/main",
                    address=dict(worktree="identity:wt2:local:tree"))
        data = dict(terminal=tab, worktree=tree, scope=dict(source="all"), workers=[],
                    page=dict(total=0, hasMore=False))
        (self.home / "reply").write_text(json.dumps(dict(ok=True, _meta=dict(runtimeId="rt"), result=data)))
        if duplicate:
            # The first synthetic client already owns the profile and the live lease.
            (self.home / "prior").write_text(json.dumps(dict(ok=True, _meta=dict(runtimeId="rt"),
                result=dict(data, terminal=dict(tab, handle="term_old")))))
            original = self.home / "ccbox-orca.first"
            original.mkdir(mode=0o700)
            for filename, value in (("cid", "b"*64), ("pid", str(os.getpid())), ("team-id", "old")):
                (original / filename).write_text(value)
            descriptor = VOLUME + "|local|created|/volume"
            mounts = [dict(Name=VOLUME, Destination="/home/dev/.claude", Type="volume")]
            (self.home / "mounts").write_text(json.dumps(mounts))
            (self.home / "lease").write_text(json.dumps(dict(verified=True, sessionId=ID)))
            info = self.project.stat()
            row = DuplicateResume.row("old", ID)
            # The client already owns the native lease, ahead of its observer.
            row["recovery"]["sessionId"] = None
            row.update(pid=os.getpid(), priv=str(original), cid="b"*64, runtime="rt", root=str(ROOT),
                       project=path, common=str(self.project / ".git"), branch=tree["branch"],
                       tree=tree["id"], worktree="tree", instance="pty:v1", device=info.st_dev, inode=info.st_ino)
            row["recovery"].update(image="sha256:"+"c"*64, mountIdentity=recovery.mount_identity(mounts),
                                   volumeIdentity=hashlib.sha256(descriptor.encode()).hexdigest())
            with patch.dict(os.environ, self.env):
                with db.locked() as state:
                    state["sessions"]["old"] = row
                    db.commit(state)
        for tool, body in (("orca", """case "$1 $2" in
  "terminal show"|"terminal read"|"worktree show"|"orchestration worker-list")
    if [ "$4" = term_old ]; then cat "$HOME/prior"; else cat "$HOME/reply"; fi ;;
  *) exit 99 ;;
esac"""), ("docker", """case "$1 $2" in
  "exec -i") exec /bin/bash "$CCBOX_DIR/orca/shim" __relay ;;
  "exec -u") [ "${!#}" = lease ] && cat "$HOME/lease" ;;
  "info -f") echo local ;;
  "volume inspect") echo "$5|local|created|/volume" ;;
  "container inspect")
    if [ "$4" = '{{.State.Status}}' ]; then echo running; exit 0; fi
    case "$5" in b*) handle=term_old ;; *) handle=term_new ;; esac
    echo "$5|true|true|true|1|$handle|run|$PWD|"
    if [[ "$4" = *Mounts* ]] && [ -e "$HOME/mounts" ]; then
      echo "sha256:$(printf 'c%.0s' {1..64})"
      echo start
      cat "$HOME/mounts"
    fi ;;
  *) exit 99 ;;
esac""")):
            exe = self.home / tool
            exe.write_text("#!/bin/bash\n" + body + "\n")
            exe.chmod(0o700)
        # The allowed case omits optional recovery metadata. No real client,
        # daemon or exit observer is needed for this admission test.
        proc = subprocess.Popen([ROOT / "orca/bridge", self.priv, path, "fixture", "run"],
                                cwd=self.project, env=dict(self.env, CCBOX_JOIN_GATE=nonce),
                                stdin=subprocess.DEVNULL)
        try:
            p = self.gate(nonce, timeout=9)
            started = valid and not duplicate
            self.assertEqual(started, p.returncode == 0, (p.stderr, (self.home / "log").read_text()))
            self.assertEqual(started, p.stdout.strip() == "CLIENT")
            if duplicate:
                self.assertIn("term_old", p.stderr)
                self.assertNotIn(ID, p.stderr)
                rows = json.loads((self.home / ".config/ccbox/team/registry.json").read_text())["sessions"]
                self.assertEqual(rows, {"old": row})
            elif valid:
                sid = (self.priv / "team-id").read_text()
                rows = json.loads((self.home / ".config/ccbox/team/registry.json").read_text())["sessions"]
                self.assertEqual(rows[sid]["term"], "term_new")
            else:
                self.assertIn("未启动", p.stderr)
                self.assertFalse((self.priv / "team-id").exists())
                self.assertTrue((self.priv / "team-managed").read_text().startswith("failed\n"))
        finally:
            proc.terminate()
            proc.wait(timeout=8)

    def test_full_duplicate_refusal_keeps_original_registration(self):
        self.bridge_case(True, duplicate=True)

    def test_bridge_commits_before_admission(self):
        self.bridge_case(True)

    def test_late_workspace_mismatch_never_runs_client(self):
        self.bridge_case(False)


class DuplicateResume(unittest.TestCase):
    def setUp(self):
        self.s = db.initial()
        self.old = self.row("old", ID)
        self.s["sessions"]["old"] = self.old
        self.new = self.row("new", ID)
        self.meta = self.old["recovery"]
        self.checked = self.enterContext(patch.object(recovery, "verify", return_value=Mock()))
        self.engine = self.enterContext(patch.object(recovery, "docker", return_value="local"))
        self.enterContext(patch.object(recovery, "marked", return_value=True))
        self.actual = self.enterContext(patch.object(recovery, "container", return_value=dict(
            image="base", containerStart="start", volumeIdentity="volume", mountIdentity="mounts")))
        self.live = self.enterContext(patch.object(recovery, "probe"))
        self.register = self.enterContext(patch.object(db.policy, "register", wraps=db.policy.register,
                                                      side_effect=LookupError("allowed")))

    @staticmethod
    def row(name, sid):
        rec = recovery.metadata("claude", VOLUME, False, "", [], [], ["--resume", sid])
        rec.update(engine="local", volumeIdentity="volume", image="base", containerStart="start",
                   mountIdentity="mounts", verified=False)
        return dict(id=name, mode="run", status="active", runtime="here", term="term_" + name,
                    cid=name, agent="claude", recovery=rec, project="/demo", worktree="same")

    def test_same_volume_and_live_session_reject_then_legitimate_next_launch(self):
        # A disconnected remote control session says nothing about the TUI.
        self.old.update(remoteControl="disconnected", role="worker", title="different")
        self.new.update(project="/another", worktree="different", role="leader")
        with self.assertRaises(recovery.ActiveClaude) as busy:
            db.record(self.s, self.new, None)
        self.assertEqual(self.live.call_args.args[1:], (self.old, ID, "lease"))
        with patch.object(org_cli, "join", side_effect=busy.exception), patch("builtins.print") as out:
            self.assertEqual(org_cli.main("join"), 126)
            out.assert_called_once_with("term_old")
        self.register.assert_not_called()
        self.old["status"] = "closed"
        with self.assertRaisesRegex(LookupError, "allowed"):
            db.record(self.s, self.new, None)

    def test_labels_ids_roles_and_snapshots_do_not_block_by_themselves(self):
        self.old["title"] = self.new["title"] = "same"
        for change in (dict(volume="ccbox-other"), dict(volumeIdentity="recreated"),
                       dict(sessionId=evidence.B), dict(engine="other"), dict(unconfirmed=True),
                       dict(exitCode=0), dict(volume="ccbox-other", sessionId=None)):
            with self.subTest(change=change), patch.dict(self.meta, change):
                with self.assertRaisesRegex(LookupError, "allowed"):
                    db.record(self.s, self.row("new", ID), None)
        self.checked.assert_not_called()
        with patch.dict(self.old, project="/different", worktree="other"), patch.dict(self.meta, volume="ccbox-other"):
            recovery.conflicts(self.s, self.new)
        for invalid in (patch.object(self.live, "side_effect", recovery.Refused("stale")),
                        patch.object(self.checked, "side_effect", recovery.Refused("replacement")),
                        patch.object(self.engine, "return_value", "changed"),
                        patch.dict(self.meta, mountIdentity="other")):
            with invalid, self.assertRaisesRegex(LookupError, "allowed"):
                db.record(self.s, self.row("new", ID), None)

    def test_missing_id_uses_only_matching_live_lease(self):
        self.meta["sessionId"] = None
        with self.assertRaises(recovery.ActiveClaude) as busy:
            db.record(self.s, self.new, None)
        self.assertEqual(busy.exception.term, "term_old")
        self.live.assert_called_once_with(self.checked.return_value, self.old, ID, "lease")
        self.assertIsNone(self.meta["sessionId"])
        self.live.side_effect = recovery.Refused("absent or different lease")
        with self.assertRaisesRegex(LookupError, "allowed"):
            db.record(self.s, self.new, None)
        self.assertIsNone(self.meta["sessionId"])

    def test_parallel_exact_resumes_only_one_admitted_before_lease(self):
        import concurrent.futures
        import threading
        home = new_fixture("resume-")
        wait = threading.Barrier(2)
        self.live.side_effect = recovery.Refused("client not ready")
        def admit(name):
            row = self.row(name, ID)
            priv = home / name
            priv.mkdir()
            row.update(priv=str(priv), role="worker", pid=os.getpid())
            (priv / "pid").write_text(str(row["pid"]))
            (priv / "cid").write_text(row["cid"])
            wait.wait(timeout=4)
            try:
                with db.locked() as state:
                    db.record(state, row, None)
            except recovery.Refused as error:
                return str(error)
            return "admitted"
        self.register.side_effect = None
        with patch.dict(os.environ, HOME=str(home)):
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                results = list(pool.map(admit, ("first", "second")))
            self.assertEqual(results.count("admitted"), 1, results)
            with db.locked() as state:
                winner, = state["sessions"].values()
                self.assertIn(winner["term"], " ".join(results))
                # Without a live lease this must not become a permanent veto.
                with patch.object(recovery.time, "time", return_value=recovery.time.time()+60):
                    recovery.check_claude(state, self.new)
                winner["status"] = "closed"
                recovery.check_claude(state, self.new)

    def test_pending_exact_never_blocks_other_targets_and_clears_on_observation(self):
        from contextlib import nullcontext
        self.meta.update(resumePendingUntil=recovery.time.time()+29)
        self.live.side_effect = recovery.Refused("no lease")
        for different in (dict(sessionId=evidence.B), dict(volumeIdentity="other"),
                          dict(containerStart="replacement"), dict(exitCode=0)):
            with patch.dict(self.meta, different):
                recovery.check_claude(self.s, self.new)
        self.live.assert_not_called()
        for changes in (dict(verified=True), dict(exitCode=0)):
            with patch.dict(self.meta, {}), patch.object(recovery, "locked", return_value=nullcontext(self.s)), \
                    patch.object(recovery, "commit"):
                recovery.update("old", "old", **changes)
                self.assertNotIn("resumePendingUntil", self.meta)
                recovery.check_claude(self.s, self.new)
        self.assertEqual(self.live.call_count, 1)

    def test_parse_explicit_only_no_auto_fork(self):
        def choice(*args):
            return recovery.metadata("claude", VOLUME, False, "", [], [], args)
        for flags in (["--resume", ID], ["--resume=" + ID], ["-r", ID]):
            self.assertEqual(choice(*flags)["resumeKind"], "exact")
        for flags in (["--session-id", ID], ["--resume"], ["--continue"], ["--resume", "same"],
                      ["--resume", ID, "--resume", evidence.B], ["--", "--resume", ID],
                      ["--resume", ID, "--fork-session"], ["user text", "--resume", ID]):
            self.assertNotEqual(choice(*flags).get("resumeKind"), "exact")
        self.assertIsNone(choice("--fork-session", "--resume", ID)["sessionId"])

    def test_resume_after_explicit_permission_mode(self):
        for mode in (["--permission-mode", "plan"], ["--permission-mode=plan"]):
            def choice(*args):
                return recovery.metadata("claude", VOLUME, False, "", [], [], [*mode, *args])
            rec = choice("--resume", ID)
            self.assertEqual((rec["resumeKind"], rec["sessionId"]), ("exact", ID))
            self.assertTrue(rec["custom"])
            self.assertNotIn("plan", json.dumps(rec))
            self.assertIsNone(choice("--resume", ID, "--fork-session")["sessionId"])
            for boundary in ("--", "prompt"):
                self.assertIsNone(choice(boundary, "--resume", ID)["sessionId"])

    def test_real_lease_probe_no_history_or_command_line(self):
        demo = evidence.SessionProbe()
        demo.setUp()
        self.addCleanup(demo.doCleanups)
        (demo.process(7, "claude") / "cmdline").unlink()
        demo.claude_session().unlink()
        lease = demo.claude / "sessions/7.json"
        fields = dict(json.loads(lease.read_text()), kind="interactive", entrypoint="cli",
                      version="2.1.346", procStart="12345", startedAt=42, title=evidence.SECRET)
        for change in ({}, dict(sessionId=evidence.B), dict(procStart="12346"), dict(pid=8),
                       dict(kind="background"), dict(cwd="/elsewhere")):
            lease.write_text(json.dumps(dict(fields, **change)))
            self.assertEqual(demo.run_probe("claude", ID, "lease")["verified"], not change)
        lease.unlink()
        self.assertEqual(demo.run_probe("claude", ID, "lease"), evidence.NO)


if __name__ == "__main__":
    unittest.main()
