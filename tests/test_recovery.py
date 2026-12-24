"""Offline recovery decisions. Every terminal, process, volume and identity is synthetic."""
from contextlib import nullcontext
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
import lead_ui
import org_cli
import org_policy
import org_recovery as recovery
import org_spawn
import org_state
from worktree_host import Refused


FIRST = "00000000-0000-7000-8000-000000000001"
SECOND = "00000000-0000-7000-8000-000000000002"
VOLUME = "ccbox-codex-home"
IMAGE = "sha256:" + "a" * 64
PROJECT = "/示例库 项目/索引"


def metadata(agent, *args):
    return recovery.metadata(agent, VOLUME, False, "off", [], [], args)


class RecoveryMetadata(unittest.TestCase):
    def test_orca_codex_identity_is_not_a_manager_config_channel(self):
        import model_choices
        identity={"ORCA_TERMINAL_HANDLE":"term_session","ORCA_USER_DATA_PATH":"/fixture/test data",
                  "ORCA_PANE_KEY":"id:xyz","ORCA_WORKTREE_ID":"tree::/fixture","ORCA_WORKSPACE_ID":"repo"}
        prefix="shell_environment_policy.set."
        args=["-c",prefix+"SSH_CONNECTION=''"]
        for k,v in identity.items():
            args += ["-c",prefix+k+"='"+v+"'"]
        args+=["-c","check_for_update_on_startup=false","-c","disable_paste_burst=true","-m","example",
               "-c","model_reasoning_effort=high"]
        def session(argv,source):
            rec=recovery.metadata("codex",VOLUME,False,"on",[],[],argv,origin=source)
            model_choices.match_launch(rec,dict(model="example",effort="high"),session=True)
            return rec
        rec=session(args,identity)
        self.assertFalse(rec.get("custom"))
        self.assertNotIn("fixture",json.dumps(rec))
        self.assertNotIn("ORCA_",json.dumps(rec))
        with self.assertRaises(Refused):
            session(args,None)
        with self.assertRaises(Refused):
            session(args,dict(identity,ORCA_TERMINAL_HANDLE="changed"))
        for extra in ("approval_policy=never","hooks=true","disable_paste_burst=false",
                      prefix+"OTHER='a'",prefix+"SSH_CONNECTION='remote'",args[1],args[3]):
            with self.subTest(extra=extra), self.assertRaises(Refused):
                session([*args,"-c",extra],dict(identity,OTHER="a"))
        for value in ("value'","a\nkey='on","\x00","\t","","one\rtwo"):
            modified=[v.replace("term_session",value) for v in args]
            with self.subTest(value=value), self.assertRaises(Refused):
                session(modified,dict(identity,ORCA_TERMINAL_HANDLE=value))

    def test_redaction_and_safe_codex_resume(self):
        args = ["-c", "check_for_update_on_startup=false", "--model=test-model", "--no-daemon",
                "-c", 'model_reasoning_effort="high"', "--dangerously-bypass-approvals-and-sandbox",
                "resume", FIRST, "private prompt"]
        rec = recovery.metadata("codex", VOLUME, True, "off", ["/参考 图"], ["/生成"], args)
        self.assertEqual(rec["mounts"], [["ro", "/参考 图"], ["rw", "/生成"]])
        self.assertTrue(rec["separate"] and rec["explicitNoDaemon"] and rec["approvalOverride"])
        self.assertEqual(rec["daemonPreference"], "off")
        self.assertFalse(rec.get("custom") or rec["verified"])
        self.assertNotIn("private", json.dumps(rec))
        self.assertEqual(recovery.resume_args("codex", rec),
                         ["--model", "test-model", "-c", 'model_reasoning_effort="high"', "resume", FIRST])

    def test_codex_yolo_alias_detected_but_never_replayed(self):
        for flag in ("--yolo", "--dangerously-bypass-approvals-and-sandbox"):
            for args in ([flag, "resume", FIRST], ["resume", FIRST, flag]):
                with self.subTest(args=args):
                    rec = metadata("codex", *args)
                    self.assertTrue(rec["approvalOverride"])
                    self.assertFalse(rec.get("custom"))
                    self.assertEqual(recovery.resume_args("codex", rec), ["resume", FIRST])
            self.assertTrue(metadata("codex", flag+"=true")["custom"])
            for boundary in ("--", "prompt"):
                self.assertNotIn("approvalOverride", metadata("codex", boundary, flag))
        self.assertTrue(metadata("claude", "--yolo")["custom"])

    def test_only_exact_session_identifiers_and_client_switches(self):
        for agent, flag, resume in (("codex", "resume", "resume"), ("claude", "-r", "--resume"),
                                    ("claude", "--session-id", "--resume"),
                                    ("agy", "--conversation", "--conversation"),
                                    ("cursor", "--resume", "--resume")):
            with self.subTest(agent=agent, flag=flag):
                rec = metadata(agent, flag, FIRST)
                canonical = "antigravity" if agent == "agy" else agent
                self.assertEqual(recovery.resume_args(canonical, rec), [resume, FIRST])
        for args in (["--resume=latest"], ["--resume", FIRST + "/x"], ["-c"], ["--resume"],
                     ["--", "--resume", FIRST], ["prompt", "--resume", FIRST]):
            with self.subTest(args=args), self.assertRaises(Refused):
                recovery.resume_args("claude", metadata("claude", *args))

    def test_special_arguments_require_review_and_do_not_leak(self):
        for args in (["--remote", "private-url"], ["-c", "api_key=private"],
                     ["--add-dir", "/private"], ["--profile=private"], ["-C", "/private"]):
            with self.subTest(args=args):
                rec = metadata("codex", *args)
                self.assertTrue(rec["custom"])
                self.assertNotIn("private", json.dumps(rec))
        for key, value in (("model", "--remote"), ("effort", "unknown"), ("sessionId", "latest")):
            with self.subTest(key=key), self.assertRaises(Refused):
                recovery.resume_args("claude", {"sessionId": FIRST, key: value})

    def test_after_id_flags_are_checked_but_prompt_content_is_not_scanned(self):
        for agent, args in (("codex", ["resume", FIRST, "--sandbox", "read-only"]),
                            ("codex", ["resume", FIRST, "-a", "never"]),
                            ("codex", ["resume", FIRST, "resume", SECOND]),
                            ("claude", ["--resume", FIRST, "--permission-mode", "plan"]),
                            ("claude", ["--resume", FIRST, "--resume", SECOND])):
            with self.subTest(agent=agent, args=args):
                self.assertTrue(metadata(agent, *args)["custom"])
        rec = metadata("codex", "resume", "--model", "test", FIRST, "--no-daemon",
                       "--", "private", "--sandbox", "read-only")
        self.assertFalse(rec.get("custom"))
        self.assertTrue(rec["explicitNoDaemon"])
        self.assertNotIn("private", json.dumps(rec))
        self.assertEqual(recovery.resume_args("codex", rec), ["--model", "test", "resume", FIRST])

    def test_claude_arguments(self):
        rec = metadata("claude", "-m", "sonnet", "--effort", "high", "--resume=" + FIRST)
        self.assertEqual(recovery.resume_args("claude", rec),
                         ["--model", "sonnet", "--effort", "high", "--resume", FIRST])
        with self.assertRaises(Refused):
            recovery.resume_args("cursor", rec)


def session(sid="old", project=PROJECT, native_id=FIRST, agent="codex"):
    rec = metadata(agent)
    rec.update(engine="daemon", volumeIdentity="volume-A", image=IMAGE, containerStart="time",
               verified=True, version="1.2.3", sessionId=native_id, exitCode=137,
               previousManager="former", previousRole="director")
    return dict(id=sid, cid="cid-" + sid, instance="pty:" + sid, term="term-" + sid,
                tree="tree-" + sid, project=project, common=project + "/.git", role="director",
                runtime="local", worktree="instance-" + sid, device=5, inode=42, branch="develop",
                agent=agent, root=str(recovery.ROOT), manager=None, status="lost",
                recovery=rec, native=False, custody=None)


class TestRecovery(unittest.TestCase):
    def mock(self, module, name, **options):
        handle = patch.object(module, name, **options)
        self.addCleanup(handle.stop)
        return handle.start()

    def setUp(self):
        self.old = session()
        self.rec = self.old["recovery"]
        self.s = org_state.initial()
        self.s.update(version=7, sessions={"old": self.old})
        self.mock(recovery.subprocess, "Popen", side_effect=AssertionError("unexpected external call"))
        self.mock(recovery, "locked", side_effect=lambda: nullcontext(self.s))
        self.commit = self.mock(recovery, "commit")
        self.local = self.mock(recovery, "Local")
        self.mock(recovery, "marked", return_value=True)
        self.docker = self.mock(recovery, "docker", return_value="")
        self.cid = self.mock(recovery, "cid_for", return_value="")
        self.placement = self.mock(org_spawn, "Placement")
        self.launch = self.mock(org_spawn, "launch", return_value={"id": "new"})
        self.place = self.placement.return_value
        self.place.target = dict(path=PROJECT, branch="develop", instanceId="instance-old", dev=5, ino=42)
        self.place.common = self.old["common"]
        self.place.native.return_value = None
        self.place.lock = -1
        self.inspect_evidence = recovery.evidence
        self.evidence = self.mock(recovery, "evidence", return_value="exited")

    def blocked(self, row=None):
        row = row or self.old
        item = recovery.describe(self.s, row)
        self.assertEqual(item["action"], "blocked", item)
        self.assertTrue(item["reason"])
        return item

    def test_closed_delivery_stop_legacy_and_native_are_ineligible(self):
        for changes in ({"status": "closed"}, {"status": "closing"}, {"native": True},
                        {"custody": {"owner": "dispatch"}}, {"busy": "request"}, {"pending": "handoff"},
                        {"job": {"state": "accepted"}}, {"job": {"state": "submitted"}}, {"job": {"state": "terminated"}},
                        {"root": "/obsolete"}):
            with self.subTest(changes=changes):
                self.blocked(dict(self.old, **changes))
        legacy = self.old.copy()
        del legacy["recovery"]
        self.blocked(legacy)
        for changes in ({"exitCode": 0}, {"exitCode": 130}, {"exitCode": 143},
                        {"source": "host"}, {"unconfirmed": True}, {"handoff": True},
                        {"claim": "start"}, {"resumedBy": "another"}):
            with self.subTest(changes=changes):
                self.blocked(dict(self.old, recovery=dict(self.rec, **changes)))
        self.placement.assert_not_called()
        self.launch.assert_not_called()

    def test_missing_authority_or_evidence_never_falls_back_to_latest(self):
        for changes in ({"verified": False}, {"sessionId": None}, {"version": None}, {"custom": True},
                        {"mounts": [["rw", "/主仓库/runs"]]}, {"delegated": [["ro", "/素材"]]}):
            with self.subTest(changes=changes):
                item = self.blocked(dict(self.old, recovery=dict(self.rec, **changes)))
                for scope in changes.get("mounts", []) + changes.get("delegated", []):
                    self.assertIn(" ".join(scope), item["reason"])
        for agent in ("antigravity", "cursor"):
            self.blocked(session(agent=agent))
        del self.rec["exitCode"]
        self.blocked()
        with self.assertRaises(Refused):
            recovery.recover(self.s, "old")
        self.launch.assert_not_called()

    def test_inventory_keeps_identity_across_projects_and_same_directory(self):
        self.docker.side_effect = lambda host, *args: IMAGE if args[0] == "image" else ""
        self.s["sessions"].update(another=session("another", PROJECT, SECOND),
                                  remote=session("remote", "/第二项目", SECOND, "claude"),
                                  closed=dict(session("closed"), status="closed"),
                                  normal=session("normal"), alive=dict(session("alive", "/其他项目",
                                                                         SECOND), status="active"))
        self.s["sessions"]["normal"]["recovery"]["exitCode"] = 0
        self.evidence.side_effect = lambda host, r: "active" if r["id"] == "alive" else "exited"
        items = recovery.inventory(self.s)
        self.assertEqual(items["version"], 7)
        self.assertEqual({(i["id"], i["sessionId"], i["project"], i["action"]) for i in items["sessions"]},
                         {("old", FIRST, PROJECT, "resume"), ("another", SECOND, PROJECT, "blocked"),
                          ("remote", SECOND, "/第二项目", "resume")})
        self.assertEqual(len(recovery.inventory(self.s, True)["sessions"]), 6)
        self.launch.assert_not_called()

    def test_busy_session_worktree_or_project_and_pending_starts(self):
        for changes in ({"worktree": self.old["worktree"]}, {"project": PROJECT}, {}):
            with self.subTest(changes=changes):
                other = session("busy", "/别的目录", SECOND if changes else FIRST)
                other.update(status="active", **changes)
                self.s["sessions"]["busy"] = other
                self.assertIn("占用", self.blocked()["reason"])
                with self.assertRaises(Refused):
                    recovery.recover(self.s, "old")
        del self.s["sessions"]["busy"]
        for state in ("pending", "authorized"):
            self.s["starts"]["op"] = dict(state=state, tree=self.old["worktree"])
            self.assertIn("未决", self.blocked()["reason"])
        self.s["starts"].clear()
        self.docker.return_value = "other-cid"
        self.assertIn("占用", self.blocked()["reason"])
        self.launch.assert_not_called()

    def test_existing_process_only_reconnects_once_and_requires_tty(self):
        del self.rec["exitCode"]
        self.evidence.return_value = "active"
        self.blocked()
        self.evidence.return_value = "detached"
        self.assertEqual(recovery.decide(self.s, self.old)[0], "reconnect")
        with patch.object(sys, "stdin", Mock(isatty=lambda: False)), self.assertRaises(Refused):
            recovery.recover(self.s, "old")
        with patch.object(sys, "stdin", Mock(isatty=lambda: True)), patch.object(
                sys, "stdout", Mock(isatty=lambda: True)):
            with self.assertRaises(Refused):
                recovery.recover(self.s, "old", "on")
            with self.assertRaises(recovery.Attach):
                recovery.recover(self.s, "old")
            with self.assertRaises(Refused):
                recovery.recover(self.s, "old")
        self.commit.assert_called_once()
        self.placement.assert_not_called()
        self.launch.assert_not_called()

    def test_stale_owner_selection_rejected_before_action(self):
        def select(*args, recovery, recover):
            inventory = recovery()
            self.s["version"] += 1
            with self.assertRaisesRegex(ValueError, "刷新"):
                recover("old", inventory["version"])
        self.mock(org_cli, "locked", side_effect=lambda: nullcontext(self.s))
        self.mock(org_cli, "stale")
        self.mock(lead_ui, "run", side_effect=select)
        org_cli.ui()
        self.placement.assert_not_called()
        self.launch.assert_not_called()

    def test_exact_id_only_current_isolation_and_no_inherited_role_or_job(self):
        self.old.update(role="od", creator="former", job={"state": "working"})
        self.rec.update(daemonPreference="on", explicitNoDaemon=True, approvalOverride=True)
        self.docker.side_effect = ["", IMAGE]
        result = recovery.recover(self.s, "old", "off")
        self.assertEqual((result["state"], result["session"], result["sessionId"], result["role"]),
                         ("pending", "new", FIRST, "worker"))
        self.placement.assert_called_once_with(self.old, "identity:wt2:local:instance-old", resuming=True)
        self.launch.assert_called_once_with(self.s, self.old, self.rec["claim"], self.place, "codex",
                                             ["resume", FIRST], "worker", False, "off", [], None, {})
        with self.assertRaises(Refused):
            recovery.recover(self.s, "old")
        self.assertEqual(self.launch.call_count, 1)

    def test_recheck_identity_native_ownership_and_image_immediately_before_launch(self):
        with patch.object(recovery, "os", wraps=recovery.os) as fake_os:
            fake_os.close = Mock()
            for field in ("path", "branch", "instanceId", "dev", "ino"):
                with self.subTest(field=field), patch.dict(self.place.target, {field: "replaced"}):
                    with self.assertRaises(Refused):
                        recovery.recover(self.s, "old")
            self.place.native.return_value = {"owner": "dispatch"}
            with self.assertRaises(Refused):
                recovery.recover(self.s, "old")
            self.place.native.return_value = None
            self.docker.side_effect = ["", "other-image"]
            with self.assertRaises(Refused):
                recovery.recover(self.s, "old")
            self.docker.side_effect = None
            self.evidence.side_effect = ["exited", "active"]
            with self.assertRaises(Refused):
                recovery.recover(self.s, "old")
            self.assertEqual(fake_os.close.call_count, 8)
        self.assertNotIn("claim", self.rec)
        self.launch.assert_not_called()

    def test_lost_launch_receipt_fences_retry(self):
        self.old["agent"] = "claude"
        with self.assertRaises(Refused):
            recovery.recover(self.s, "old", "off")
        self.docker.side_effect = ["", IMAGE]
        self.launch.side_effect = ValueError("missing receipt")
        with self.assertRaisesRegex(ValueError, "receipt"):
            recovery.recover(self.s, "old")
        self.assertEqual(self.launch.call_args.args[4:9], ("claude", ["--resume", FIRST], "worker", False, None))
        with self.assertRaises(Refused):
            recovery.recover(self.s, "old")
        self.assertEqual(self.launch.call_count, 1)

    def replacement(self):
        self.rec["claim"] = "old/resume-once"
        new = session("new")
        new.update(status="active", worktree=self.old["worktree"], tree=self.old["tree"])
        new["recovery"] = dict(metadata("codex", "resume", FIRST), engine="daemon",
                               volumeIdentity="volume-A", image=IMAGE)
        self.mock(org_state, "record", side_effect=org_policy.register)
        return new

    def test_gate_refuses_identity_grant_history_or_version_change(self):
        new = self.replacement()
        for changes in ({"cid": self.old["cid"]}, {"term": self.old["term"]},
                        {"instance": self.old["instance"]}, {"native": True}, {"agent": "claude"}):
            with self.subTest(changes=changes), self.assertRaises(Refused):
                recovery.authorize_resume(self.s, self.place, self.old, dict(new, **changes))
        for changes in ({"image": "changed"}, {"engine": "changed"}, {"volumeIdentity": "changed"},
                        {"sessionId": SECOND}, {"volume": "changed"}, {"unconfirmed": True},
                        {"delegated": [["rw", "/生成"]]}, {"mounts": [["ro", "/素材"]]}):
            bad = dict(new, recovery=dict(new["recovery"], **changes))
            with self.subTest(changes=changes), self.assertRaises(Refused):
                recovery.authorize_resume(self.s, self.place, self.old, bad)
        self.evidence.return_value = "active"
        with self.assertRaises(Refused):
            recovery.authorize_resume(self.s, self.place, self.old, new)
        self.evidence.return_value = "exited"
        for verdict in (dict(verified=False), dict(verified=True, sessionId=SECOND),
                        dict(verified=True, sessionId=FIRST, version="9.9.9")):
            self.docker.return_value = json.dumps(verdict)
            with self.subTest(verdict=verdict), self.assertRaises(Refused):
                recovery.authorize_resume(self.s, self.place, self.old, new)
        self.assertNotIn("resumedBy", self.rec)
        org_state.record.assert_not_called()

    def test_gate_then_probe_notifies_but_never_reappoints_promoted_employee(self):
        self.s["defaults"]["all"] = "od"
        self.s["sessions"]["former"] = dict(session("former", "/其他", SECOND), status="active", role="director")
        self.old.update(creator="former", job=dict(state="working"), role="director")
        new = self.replacement()
        self.docker.return_value = json.dumps(dict(verified=True, version="1.2.3", sessionId=FIRST))
        recovery.authorize_resume(self.s, self.place, self.old, new)
        self.assertEqual(self.docker.call_args.args[-4:], ("codex", PROJECT, FIRST, "history"))
        self.assertEqual((self.rec["resumedBy"], new["recovery"]["resumedFrom"]), ("new", "old"))
        self.assertEqual((new["role"], new["manager"], new["creator"]), ("worker", None, None))
        self.assertNotIn("job", new)
        self.assertFalse(org_policy.can_manage(self.s, "former", "new"))
        self.assertEqual(self.s["events"][-1]["result"], "pending")
        with self.assertRaises(Refused):
            recovery.authorize_resume(self.s, self.place, self.old, new)
        with self.assertRaises(Refused):
            recovery.update("new", "foreign", verified=True)
        recovery.update("new", new["cid"], verified=True, version="1.2.3")
        self.assertEqual(new["recovery"]["outcome"], "confirmed")
        event = self.s["events"][-1]
        self.assertEqual(event["result"], "ok")
        self.assertEqual({m["to"] for m in self.s["mail"] if m["event"] == event["id"]
                          and m["status"] == "queued"}, {"new", "former"})
        count = len(self.s["events"])
        recovery.update("new", new["cid"], verified=True, version="1.2.3")
        self.assertEqual(len(self.s["events"]), count)

    def test_exit_before_confirmation_reports_failure(self):
        new = self.replacement()
        self.docker.return_value = json.dumps(dict(verified=True, version="1.2.3", sessionId=FIRST))
        recovery.authorize_resume(self.s, self.place, self.old, new)
        recovery.update("new", new["cid"], exitCode=1)
        self.assertEqual(new["recovery"]["outcome"], "failed")
        self.assertEqual(self.s["events"][-1]["result"], "failed")
        self.blocked()

    def test_docker_and_terminal_evidence_must_agree_on_instance(self):
        host = self.local.return_value
        row = self.old
        del self.rec["exitCode"]
        term = dict(handle=row["term"], executionHostId="local", worktreeId=row["tree"],
                    worktreePath=PROJECT, ptyId="pty", incarnationId="old", connected=False,
                    writable=False, orphaned=False)
        reading = dict(handle=row["term"], status="exited")
        host.call.side_effect = lambda _, cmd, *args: {"terminal": term if cmd == "show" else reading}
        self.mock(recovery, "volume_id", return_value="volume-A")
        self.mock(recovery, "container", return_value=dict(image=IMAGE, containerStart="time"))
        self.docker.side_effect = ["daemon", ""]
        self.assertEqual(self.inspect_evidence(host, row), "exited")
        self.cid.return_value = row["cid"]
        self.docker.side_effect = ["daemon", row["cid"]]
        self.assertEqual(self.inspect_evidence(host, row), "detached")
        term.update(connected=True, writable=True)
        reading["status"] = "running"
        self.docker.side_effect = ["daemon", row["cid"]]
        self.assertEqual(self.inspect_evidence(host, row), "active")
        for changes in ({"incarnationId": "new"}, {"worktreePath": "/other"},
                        {"executionHostId": "remote"}, {"orphaned": True}):
            self.docker.side_effect = ["daemon", row["cid"]]
            with self.subTest(changes=changes), patch.dict(term, changes), self.assertRaises(Refused):
                self.inspect_evidence(host, row)
        for results in (["replacement-engine"], ["daemon", ""], ["daemon", "foreign-cid"]):
            self.docker.side_effect = results
            with self.subTest(results=results), self.assertRaises(Refused):
                self.inspect_evidence(host, row)

    def handoff_pair(self):
        self.rec["exitAt"] = 100
        new = session("new", native_id=SECOND)
        new.update(role="worker", status="active", created=101,
                   worktree=self.old["worktree"], tree=self.old["tree"])
        del new["recovery"]["exitCode"]
        self.s["sessions"]["new"] = new
        self.mock(recovery, "verify", return_value=self.place)
        self.evidence.side_effect = lambda host, row: "exited" if row is self.old else "active"
        self.docker.return_value = json.dumps(dict(verified=True, version="1.2.3", sessionId=SECOND))
        return new

    def test_owner_handoff_is_only_a_notice_and_cannot_be_replayed(self):
        new = self.handoff_pair()
        former = dict(session("former", "/上级", None), role="director", status="active")
        self.s["sessions"]["former"] = former
        self.old["job"] = dict(id="old-job", state="working")
        args = ["handoff", "old", "new"]
        for actor in ("new", "former"):
            with self.subTest(actor=actor), self.assertRaises(ValueError):
                org_cli.operate(self.s, actor, args)
        self.commit.assert_not_called()
        result = org_cli.operate(self.s, None, args)
        self.assertEqual(result, dict(state="handoff", previous="old", session="new"))
        recovery.verify.assert_called_once_with(new, True)
        self.assertEqual(self.docker.call_args.args[-4:], ("codex", PROJECT, SECOND, "live"))
        self.assertEqual((self.rec["handedTo"], new["recovery"]["handedFrom"]), ("new", "old"))
        self.assertEqual((new["role"], new["manager"], new.get("job")), ("worker", None, None))
        self.assertFalse(org_policy.can_manage(self.s, "former", "new"))
        self.assertEqual({m["to"] for m in self.s["mail"] if m["status"] == "queued"}, {"former", "new"})
        self.assertEqual(self.blocked()["status"], "已交接")
        for action in (args, ["recover", "old"]):
            with self.assertRaises(Refused):
                org_cli.operate(self.s, None, action)
        self.commit.assert_called_once()
        self.launch.assert_not_called()

    def test_handoff_rejects_ownership_pending_work_and_ambiguous_history(self):
        new = self.handoff_pair()
        for obj, changes in ((self.old, [{"status": "active"}, {"status": "closing"}, {"native": True},
                                         {"custody": {"owner": "op"}}, {"pending": "review"},
                                         {"busy": True}, {"job": {"state": "submitted"}}, {"job": {"state": "terminated"}}]),
                             (self.rec, [{"exitCode": 0}, {"exitCode": 143}, {"exitCode": None},
                                         {"claim": "op"}, {"handoff": True}, {"resumedBy": "other"},
                                         {"attached": 1}, {"unconfirmed": True}]),
                             (new, [{"role": "leader"}, {"native": True}, {"manager": "former"},
                                    {"job": {"state": "working"}}, {"pending": "review"},
                                    {"created": 100}, {"branch": "changed"}, {"inode": 43}]),
                             (new["recovery"], [{"handedFrom": "other"}, {"resumedFrom": "other"},
                                                {"verified": False}, {"sessionId": FIRST}])):
            for change in changes:
                with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(Refused):
                    recovery.handoff(self.s, "old", "new")
        recovery.verify.assert_not_called()
        self.commit.assert_not_called()

    def test_handoff_rechecks_old_and_new_endpoints_and_live_writer(self):
        self.handoff_pair()
        for states in (["active"], ["detached"], ["exited", "exited"], ["exited", "detached"]):
            self.evidence.side_effect = states
            with self.subTest(states=states), self.assertRaises(Refused):
                recovery.handoff(self.s, "old", "new")
        self.place.native.return_value = {"dispatch": "other"}
        self.evidence.side_effect = ["exited"]
        with self.assertRaises(Refused):
            recovery.handoff(self.s, "old", "new")
        self.place.native.return_value = None
        self.evidence.side_effect = ["exited", "active"]
        self.docker.return_value = json.dumps(dict(verified=True, sessionId=FIRST))
        with self.assertRaises(Refused):
            recovery.handoff(self.s, "old", "new")
        self.assertNotIn("handedTo", self.rec)
        self.commit.assert_not_called()

    def test_detached_bridge_must_be_an_unassigned_worker(self):
        self.old.update(status="active", role="worker")
        del self.rec["exitCode"]
        self.evidence.return_value = "detached"
        self.assertTrue(recovery.detached_worker(self.old))
        self.assertEqual(recovery.decide(self.s, self.old)[0], "reconnect")
        for changes in ({"role": "leader"}, {"manager": "former"}, {"job": {"state": "working"}},
                        {"busy": "op"}, {"native": True}, {"pending": "review"}, {"status": "closing"}):
            with self.subTest(changes=changes), patch.dict(self.old, changes):
                self.assertFalse(recovery.detached_worker(self.old))
                self.blocked()
        recovery.marked.return_value = False
        self.assertFalse(recovery.detached_worker(self.old))
        self.blocked()

    def reconnect_fixture(self):
        del self.rec["exitCode"]
        self.evidence.return_value = "detached"
        self.place.project = PROJECT
        tree = dict(id=self.old["tree"], instanceId=self.old["worktree"], path=PROJECT, branch="develop")
        self.place.call.return_value = {"worktree": tree}
        self.mock(recovery.Host, "validate", return_value="manageable")
        directory = self.mock(recovery, "directory").return_value
        directory.stat.return_value = Mock(st_dev=5, st_ino=42)
        config = self.old["common"] + "/config"
        cfg = directory.__truediv__.return_value
        cfg.__str__.return_value = config
        cfg.lstat.return_value = Mock(st_dev=5, st_ino=55)
        mounts = [dict(Type="bind", Destination=dst, RW=rw)
                  for dst, rw in ((config, False), (PROJECT, True), ("/usr/local/bin/orca", False))]
        self.rec.update(gitConfigIdentity=[5, 55], mountIdentity=recovery.mount_identity(mounts))
        self.docker.side_effect = [json.dumps(mounts), "{}",
                                   json.dumps(dict(verified=True, sessionId=FIRST, version="1.2.3"))]
        return tree, mounts

    def test_reconnect_checks_original_tree_ro_overlays_and_writer(self):
        self.reconnect_fixture()
        recovery.reconnect_checks(self.s, self.place, self.old)
        self.assertEqual(self.docker.call_args.args[-4:], ("codex", PROJECT, FIRST, "live"))
        self.assertEqual(self.docker.call_count, 3)
        self.launch.assert_not_called()

    def test_reconnect_refuses_changed_tree_git_protection_or_container_mounts(self):
        tree, mounts = self.reconnect_fixture()
        for obj, change in ((tree, {"instanceId": "other"}), (tree, {"branch": "other"}),
                            (self.rec, {"gitConfigIdentity": [5, 56]}),
                            (self.rec, {"delegated": [["rw", "/业务"]]})):
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(Refused):
                recovery.reconnect_checks(self.s, self.place, self.old)
        self.docker.assert_not_called()
        mounts[0]["RW"] = True
        self.docker.side_effect = [json.dumps(mounts)] * 2
        with self.assertRaises(Refused):
            recovery.reconnect_checks(self.s, self.place, self.old)
        self.rec["mountIdentity"] = recovery.mount_identity(mounts)
        with self.assertRaisesRegex(Refused, "挂载保护"):
            recovery.reconnect_checks(self.s, self.place, self.old)

    def unresolved(self):
        key = self.rec["claim"] = "old/resume-once"
        op = dict(actor="old", state="pending", terminal="term-new", instance="pty:new",
                  tree=self.old["worktree"])
        self.s["starts"][key] = op
        term = dict(handle="term-new", ptyId="pty", incarnationId="new", executionHostId="local",
                    connected=False, writable=False)
        read = dict(handle="term-new", status="exited")
        host = self.mock(org_cli, "Local").return_value
        host.call.side_effect = lambda _, cmd, *args: {"terminal": term if cmd == "show" else read}
        self.mock(org_cli, "cid_for", return_value="")
        self.mock(org_cli, "commit")
        self.mock(recovery, "match_runtime")
        return key, op, term, read

    def test_owner_can_retire_proven_failed_pending_resume_once(self):
        key, op, _, _ = self.unresolved()
        self.assertEqual(org_cli.operate(self.s, None, ["resolve", key]), {"retired": key})
        self.assertEqual(op["state"], "retired")
        self.assertNotIn("claim", self.rec)
        recovery.match_runtime.assert_called_once_with(org_cli.Local.return_value, self.old)
        self.docker.side_effect = ["", IMAGE]
        self.assertEqual(recovery.decide(self.s, self.old)[0], "resume")
        with self.assertRaises(Refused):
            org_cli.resolve(self.s, key)
        org_cli.commit.assert_called_once()
        self.launch.assert_not_called()

    def test_resolution_requires_negative_evidence_and_never_reopens_authorized_start(self):
        key, op, term, read = self.unresolved()
        for obj, change in ((op, {"state": "authorized"}), (op, {"session": "released"}),
                            (term, {"connected": True}), (term, {"writable": True}),
                            (term, {"incarnationId": "changed"}), (read, {"status": "running"})):
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(Refused):
                org_cli.resolve(self.s, key)
        org_cli.cid_for.return_value = "live"
        with self.assertRaises(Refused):
            org_cli.resolve(self.s, key)
        org_cli.cid_for.return_value = ""
        recovery.match_runtime.side_effect = Refused("engine changed")
        with self.assertRaises(Refused):
            org_cli.resolve(self.s, key)
        self.assertEqual(self.rec["claim"], key)
        self.assertEqual(op["state"], "pending")
        org_cli.commit.assert_not_called()

    def test_handoff_rejects_busy_target_other_writer_and_pending_start(self):
        new = self.handoff_pair()
        with patch.dict(new, {"busy": "request"}), self.assertRaises(Refused):
            recovery.handoff(self.s, "old", "new")
        for status in ("active", "closing"):
            writer = dict(session("other", native_id=None), status=status)
            with self.subTest(status=status), patch.dict(self.s["sessions"], other=writer):
                with self.assertRaises(Refused):
                    recovery.handoff(self.s, "old", "new")
        for state in ("pending", "authorized"):
            op = dict(state=state, tree=new["worktree"])
            with self.subTest(state=state), patch.dict(self.s["starts"], other=op):
                with self.assertRaises(Refused):
                    recovery.handoff(self.s, "old", "new")
        self.commit.assert_not_called()
        recovery.verify.assert_not_called()
        self.assertNotIn("handedFrom", new["recovery"])


if __name__ == "__main__":
    unittest.main()
