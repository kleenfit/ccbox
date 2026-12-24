"""Read-only role and task help. No live Orca, Docker, accounts or model."""
import base64
from contextlib import redirect_stdout
import io
import json
import os
import select
import subprocess
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture
from worktree_lab import Lab, ROOT
sys.path.insert(0, str(ROOT / "orca/lib"))
import org_cli as cli
import org_continue
import org_state as db
from worktree_host import Refused


USAGE = "orca team guide [worker|leader|director|worktree|recovery|model|control]"
INVALID = (("unknown",), ("",), ("worker", "director"), ("../PRIVATE",),
           ("--body-file", "-"), ("--spec-file=PRIVATE",), ("--note-file", "PRIVATE"),
           ("worker\n",), ("$(touch PRIVATE)",))
DELIVERY = ("worker_done", "team progress", "team complete")


class Guide(unittest.TestCase):
    def setUp(self):
        home = new_fixture()
        self.priv = home / "ccbox-orca.worker"
        self.priv.mkdir(mode=0o700)
        env = patch.dict(os.environ, dict(HOME=str(home), PATH="", TMPDIR=str(home),
                                         ORCA_TERMINAL_HANDLE="term_W", CCBOX_ROLE="od"), clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.s = db.initial()
        row = dict(id="W", priv=str(self.priv), agent="codex", project=str(home),
                   common=str(home / ".git"), term="term_W", cid="c"*64, pid=os.getppid(),
                   runtime="r", root=str(ROOT), device=home.stat().st_dev, inode=home.stat().st_ino,
                   branch="refs/heads/main", worktree="w", native=False, role="worker")
        for key in ("pid", "cid"):
            (self.priv / key).write_text(str(row[key]))
        self.row = db.record(self.s, row, None)
        self.s["profiles"]["codex"] = ["PRIVATE_SETTINGS"]
        self.s["mail"][0]["body"] = "PRIVATE_MAIL"
        self.s["starts"]["other/PRIVATE_REQUEST"] = {"spec": "PRIVATE_JOB"}
        self.host = Mock()
        self.host.native.return_value = None
        lookup = patch.object(db, "lookup", return_value=(self.host, dict(
            branch=row["branch"], instanceId=row["worktree"])))
        lookup.start()
        self.addCleanup(lookup.stop)

    def query(self, *topic, task="none"):
        db.commit(self.s)
        reg = db.store() / "registry.json"
        before = reg.read_bytes(), reg.stat().st_mtime_ns
        unread = self.priv / "team-unread"
        self.assertTrue(unread.exists())
        checks = self.host.native.call_count
        output = io.StringIO()
        with patch.object(cli, "stale", side_effect=AssertionError("changed sessions")), \
                patch.object(cli, "operate", side_effect=AssertionError("routed to action")), \
                redirect_stdout(output):
            cli.main("team", str(self.priv), "guide", *topic)
        self.assertTrue(unread.exists())
        self.assertEqual((reg.read_bytes(), reg.stat().st_mtime_ns), before)
        self.assertEqual(self.host.native.call_count, checks + 1)
        self.host.call.assert_not_called()
        self.assertNotIn("PRIVATE", output.getvalue())
        value = json.loads(output.getvalue())
        self.assertEqual(set(value), {"role", "task", "topic", "guide"})
        self.assertEqual((value["role"], value["task"], value["topic"]),
                         (self.row["role"], task, topic[0] if topic else "default"))
        return value["guide"]

    def me(self):
        db.commit(self.s)
        output = io.StringIO()
        with redirect_stdout(output):
            cli.main("team", str(self.priv), "me")
        return json.loads(output.getvalue())

    def test_client_version_and_session_proof_do_not_determine_assignment(self):
        for role in ("worker", "leader"):
            db.change(self.s, None, "W", role)
            if role == "leader":
                self.row["job"] = dict(id="PRIVATE_JOB", state="working")
            for agent, version in (("antigravity", "1.5.30"), ("cursor", "2026.12.10-bbb5732")):
                with self.subTest(agent=agent, role=role):
                    self.row.update(agent=agent, recovery=dict(version=version, verified=False))
                    me = self.me()
                    self.assertEqual((me["role"], me["agent"], me["version"]), (role, agent, version))
                    self.assertIs(me["verified"], False)
                    self.assertEqual(me["job"], self.row.get("job"))
                    page = self.query(task="job" if role == "leader" else "none")
                    self.assertNotIn(version, page)
                    self.assertIn("客户端 CLI 版本", page)
                    self.assertIn("不能据此推断桥版本", page)
                    self.assertIn("原生客户端会话的核验证据", page)
                    self.assertIn("不能因 verified 为 false、为空或缺失就判定登录失败、身份无效或职级失效", page)
                    self.assertIn("role 和 manager", page)
                    self.assertIn("宿主桥实时核验", page)

    def test_me_fields_explained_once_on_every_page(self):
        for topic in ((), ("worker",), ("leader",), ("director",), ("worktree",), ("recovery",), ("model",), ("control",)):
            with self.subTest(topic=topic):
                page = self.query(*topic)
                self.assertEqual(page.count("orca team me 的会话字段"), 1)
                self.assertEqual(page.count("客户端 CLI 版本"), 1)
                self.assertEqual(page.count("原生客户端会话的核验证据"), 1)
                if topic == ("worktree",):
                    self.assertIn("建树回执的 verified 表示建树结果是否已核验", page)

    def test_optional_me_fields_leave_guide_unchanged(self):
        baseline = self.query()
        me = self.me()
        self.assertNotIn("version", me)
        self.assertNotIn("verified", me)
        for rec in ({}, dict(version=None, verified=None), dict(version="", verified=False),
                    dict(version="PRIVATE_VERSION", verified=True, sessionId="PRIVATE_SESSION")):
            with self.subTest(recovery=rec), patch.dict(self.row, recovery=rec):
                me = self.me()
                self.assertEqual(me["version"], rec.get("version"))
                self.assertIs(me["verified"], rec.get("verified"))
                self.assertEqual(self.query(), baseline)
        self.assertIn("为空或缺失", baseline)
        self.assertIn("不猜版本", baseline)
        self.assertIn("verified=true 也不代表可恢复、可续单或有管理权", baseline)

    def test_reading_guide_cannot_replace_continuation_evidence(self):
        manager = dict(id="M", role="leader", priv=str(self.priv.parent / "ccbox-orca.leader"))
        self.row.update(manager=manager["id"], native=True, custody=dict(dispatch="d1", owner="d1"))
        self.host.native.return_value = self.row["custody"]
        record = dict(agent="codex", cid=self.row["cid"])
        for verified, session in ((False, "PRIVATE_SESSION"), (True, None)):
            with self.subTest(verified=verified), patch.object(org_continue, "launch_data") as launch:
                self.row["recovery"] = dict(verified=verified, sessionId=session)
                self.query("worker", task="native")
                with self.assertRaises(Refused):
                    org_continue.live(self.host, manager, self.row, record, [])
                launch.assert_not_called()

    def test_live_role_after_owner_changes_and_demotion(self):
        for role, title in (("worker", "Worker"), ("leader", "Leader"), ("director", "Director"),
                            ("od", "O_Director"), ("worker", "Worker")):
            with self.subTest(role=role):
                db.change(self.s, None, "W", role)
                page = self.query()
                self.assertIn(title, page)
                self.assertIn("无派单", page)
                self.assertIn("orca team me", page)
                for command in DELIVERY:
                    self.assertNotIn(command, page)
                if role == "worker":
                    self.assertNotIn("worker-start", page)
                    worker = self.query("worker")
                    for command in DELIVERY:
                        self.assertNotIn(command, worker)
                if role in ("od", "director"):
                    director = self.query("director")
                    for command in ("team appoint", "team link", "O_Director"):
                        self.assertIn(command, director)
        self.assertFalse((self.priv / "lead").exists())

    def test_native_dispatch_and_independent_job_have_disjoint_delivery(self):
        self.row.update(native=True, custody=dict(dispatch="PRIVATE_DISPATCH", owner="PRIVATE_DISPATCH"))
        self.host.native.return_value = self.row["custody"]
        for role in ("worker", "leader"):
            self.row["role"] = role
            for page in (self.query(task="native"), self.query("worker", task="native")):
                for command in ("brief", "check", "worker_done"):
                    self.assertIn(command, page)
                for command in DELIVERY[1:]:
                    self.assertNotIn(command, page)
            if role == "leader":
                self.assertIn("下级", self.query(task="native"))
        self.host.native.return_value = None
        self.row.update(native=False, custody=None, job=dict(id="PRIVATE_ID", spec="PRIVATE_SPEC"))
        for state in ("working", "submitted", "accepted"):
            self.row["job"]["state"] = state
            for page in (self.query(task="job"), self.query("worker", task="job")):
                self.assertIn(state, page)
                self.assertNotIn("worker_done", page)
                for command in DELIVERY[1:]:
                    self.assertEqual(command in page, state == "working")

    def test_topics_and_pending_management(self):
        db.change(self.s, None, "W", "leader")
        leader = self.query("leader")
        for item in ("worker-start", "--worktree", "-w ", "runs", "-r ", "extraMounts",
                     "team review", "team continue", "worker-release"):
            self.assertIn(item, leader)
        self.assertIn("Claude",leader)
        model = self.query("model")
        for item in ("team model list","--model-control session","start-check","--retry-of","awaiting_turn","原树新会话"):
            self.assertIn(item,model)
        control = self.query("control")
        for item in ("team acknowledge","team direct-check","stop-check","deny-check","--keep-resources",
                     "不等于已读","撤权后旧信不授权","普通信不能续单"):
            self.assertIn(item,control)
        self.assertNotIn("普通消息用 orca team inbox",self.query("worker"))
        worktree = self.query("worktree")
        for item in ("worktree create", "selector", "基点", "占用"):
            self.assertIn(item, worktree)
        recovery = self.query("recovery")
        for item in ("Mac", "Owner", "request-show", "team receipt"):
            self.assertIn(item, recovery)
        for key in ("pending", "mailPending", "inheritedMail", "busy", "continuing", "stopPlan", "stopFence"):
            with self.subTest(key=key), patch.dict(self.row, {key: "PRIVATE_HANDOVER"}):
                page = self.query()
                self.assertIn("暂停管理", page)
                self.assertEqual(page.count("orca team me 的会话字段"), 1)
                self.assertLess(page.index("暂停管理"), page.index("orca team me 的会话字段"))
                self.assertNotIn("worker-start", page)

    def test_authorized_resume_drops_former_director_job_and_permissions(self):
        db.change(self.s, None, "W", "director")
        old = self.row
        rec = dict(engine="codex", volume="vol", volumeIdentity="key", image="sha256:" + "a"*64,
                   sessionId="019ef823-8c70-7a53-9900-ea40f55b7a01", verified=False)
        old.update(recovery=dict(rec, claim="claim", verified=True, version="1.2.3"),
                   job=dict(state="working"),
                   instance="orig", tree="tree")
        self.assertIn("team complete", self.query(task="job"))
        db.policy.depart(self.s, "W", "lost")
        self.priv = self.priv.parent / "ccbox-orca.resumed"
        self.priv.mkdir(mode=0o700)
        self.row = {k: old[k] for k in ("agent", "project", "common", "tree", "worktree", "branch",
                                        "runtime", "device", "inode", "pid", "root", "native")}
        self.row.update(id="R", priv=str(self.priv), cid="f"*64, term="term_R",
                        instance="new", recovery=rec)
        for key in ("pid", "cid"):
            (self.priv / key).write_text(str(self.row[key]))
        proof = dict(verified=True, sessionId=rec["sessionId"], version="1.2.3")
        with patch.object(cli.recovery, "evidence", return_value="exited"), \
                patch.object(cli.recovery, "docker", return_value=json.dumps(proof)) as docker:
            cli.recovery.authorize_resume(self.s, self.host, old, self.row)
        self.assertEqual(docker.call_args.args[-2:], (rec["sessionId"], "history"))
        self.assertEqual(rec["historyVersion"], "1.2.3")
        self.assertIs(rec["verified"], False)
        self.assertNotIn("job", self.row)
        self.assertIsNone(self.row["manager"])
        with patch.dict(os.environ, ORCA_TERMINAL_HANDLE="term_R"):
            page = self.query()
            self.assertNotIn(rec["sessionId"], page)
            self.assertIn("Worker", page)
            self.assertIn("无派单", page)
            self.assertNotIn("team complete", page)
            self.assertNotIn("Director", page)

    def test_host_validates_topics_and_identity_even_if_shim_is_bypassed(self):
        db.commit(self.s)
        for args in INVALID:
            with self.subTest(args=args), self.assertRaises(Refused) as denied:
                cli.main("team", str(self.priv), "guide", *args)
            self.assertIn(USAGE, str(denied.exception))
            self.assertNotIn("PRIVATE", str(denied.exception))
        for changed in (dict(status="lost"), dict(status="closing"), dict(cid="b"*64),
                        dict(branch="refs/heads/replaced"), dict(term="new"), dict(root="other")):
            with self.subTest(changed=changed), patch.dict(self.row, changed), self.assertRaises(Refused):
                self.query()
        self.host.native.return_value = dict(dispatch="new_owner")
        with self.assertRaises(Refused):
            self.query()


# Lab starts an interactive shell. Model the launcher record before the mock
# docker exec connects the real relay, and a globally empty native worker list.
# The fake CLI normally expects a bound handle even for unbound identity reads.
MANAGED = r"""#!/bin/bash
set -eu
case "$1 ${2:-}" in
  "--version ") echo fixture-version ;;
  "exec -i")
    rm -f "$LAB/ccbox-orca.guide/lead"
    printf '%s\n' "$LAUNCH" > "$LAB/ccbox-orca.guide/mounts.json"
    exec "$FIXTURE_DOCKER" "$@" ;;
  "info -f") echo fixture-engine ;;
  "container inspect")
    case "$4" in
      *State.StartedAt*) printf '%s|true|true|true|1|term_lead|shell|%s|codex\nsha256:%064d\n2024-01-02T03:04:05Z\n' "$5" "$LAB/proj" 1 ;;
      *ccbox.agent*) printf '%s|true|true|true|1|term_lead|shell|%s|codex\n' "$5" "$LAB/proj" ;;
      *) exec "$FIXTURE_DOCKER" "$@" ;;
    esac ;;
  "orchestration worker-list")
    printf '%s\n' '{"ok":true,"_meta":{"runtimeId":"r"},"result":{"scope":{"source":"all"},"workers":[],"page":{"total":0,"hasMore":false}}}' ;;
  *) export ORCA_TERMINAL_HANDLE=term_lead
    exec "$FIXTURE_ORCA" "$@" ;;
esac
"""


class ManagedBridge(Lab):
    initial = ()

    def start_bridge(self, priv, env, **kwargs):
        self.priv = self.lab / "ccbox-orca.guide"
        stub = self.lab / "services"
        stub.write_text(MANAGED)
        stub.chmod(0o700)
        launch = dict(agent="codex", mode="shell", terminal="term_lead",
                      project=str(self.project), common=str(self.project / ".git"))
        env.update(FIXTURE_DOCKER=env["CCBOX_ORCA_DOCKER"], FIXTURE_ORCA=env["CCBOX_ORCA_BIN"],
                   CCBOX_ORCA_DOCKER=str(stub), CCBOX_ORCA_BIN=str(stub),
                   CCBOX_TEAM_MANUAL="manual", CCBOX_ORCA_LEAD_MAX="1", LAUNCH=json.dumps(launch))
        super().start_bridge(self.priv, env, **kwargs)

    def test_real_shim_registered_worker_and_replaced_endpoint(self):
        (self.project / "AGENTS.md").write_text("PRIVATE_ROLE=od")
        env = dict(self.env, CCBOX_ROLE="od", ORCA_COORDINATOR="1")
        me = json.loads(self.call("team", "me").stdout)
        self.assertEqual(me["role"], "worker")
        registry = Path(env["HOME"]) / ".config/ccbox/team/registry.json"
        before = registry.read_bytes()
        shell = json.loads(before)["sessions"][me["id"]]
        self.assertEqual(shell["closingEngine"],"fixture-engine")
        self.assertEqual(shell["shellIdentity"],dict(image="sha256:"+"0"*63+"1",
                                                     containerStart="2024-01-02T03:04:05Z"))
        for topic in ("leader", "director", "worktree","model","control"):
            reply = self.call("team", "guide", topic, env=env)
            result = json.loads(reply.stdout)
            self.assertEqual((result["role"], result["task"]), ("worker", "none"))
            self.assertIn("Worker", result["guide"])
            self.assertNotIn("PRIVATE", reply.stdout)
        self.assertEqual(before, registry.read_bytes())
        self.assertFalse((self.priv / "lead").exists())
        allowed = (["terminal", "show"], ["terminal", "read"], ["worktree", "show"])
        self.assertTrue(all(a[:2] in allowed for a in self.calls()), self.calls())
        self.call("team", "appoint", me["id"], "od", code=126)
        self.call("full", "worktree", "list", code=126)
        self.call("orchestration", "worker-start", "--agent", "codex", "--spec", "no", code=126)
        self.assertEqual(json.loads(self.call("team", "me").stdout), me)
        state = self.state()
        state["terminal"]["incarnationId"] = "changed"
        self.save(state)
        self.assertFalse(self.call("team", "guide", code=126).stdout)
        self.assertTrue(all(a[:2] in (*allowed, ["orchestration", "run-current"])
                            for a in self.calls()), self.calls())

    def test_help_preserves_one_start_budget_and_tracks_live_revocation(self):
        sid = json.loads(self.call("team", "me").stdout)["id"]

        def appoint(role):
            with patch.dict(os.environ, self.env, clear=True), db.locked() as state:
                db.change(state, None, sid, role)

        appoint("leader")
        for args in ((), ("leader",)):
            page = json.loads(self.call("team", "guide", *args).stdout)
            self.assertEqual(page["role"], "leader")
        # With a one-start limit, only an untouched quota reaches argument validation.
        self.assertIn(org_continue.SCOPE, self.call("team", "continue", code=126).stderr)
        appoint("worker")
        self.assertEqual(json.loads(self.call("team", "guide").stdout)["role"], "worker")
        self.assertNotIn(org_continue.SCOPE, self.call("team", "continue", code=126).stderr)

    def test_od_aliases_share_authority_and_reject_unknown_capability(self):
        sid=json.loads(self.call("team","me").stdout)["id"]
        def appoint(role):
            with patch.dict(os.environ,self.env,clear=True), db.locked() as s:
                db.change(s,None,sid,role)
        self.call("full","--version",code=126)
        appoint("od")
        self.assertEqual(self.call("full","--version").stdout.strip(),"fixture-version")
        self.assertEqual(self.call("worktree","list").stdout,self.call("full","worktree","list").stdout)
        for argv in (("orchestration","approve","--dispatch","ctx_X"),
                     ("orchestration","worker-abandon","--dispatch","ctx_X"),
                     ("orchestration","deny","--all"),
                     ("orchestration","worker-start","--agent","codex","--terminal","term_X"),
                     ("worktree","rm","--force"),("worktree","create","--future-power")):
            for prefix in ((),("full",)):
                self.call(*prefix,*argv,code=126)
        for argv in (("terminal","send","--text","text"),("future",),("status","--host","r")):
            self.call("full",*argv,code=126)
        self.assertFalse(any(c[:2] in (["terminal","send"],["worktree","rm"],["worktree","create"],
                ["orchestration","worker-start"],["orchestration","approve"],["orchestration","worker-abandon"],
                ["orchestration","deny"]) for c in self.calls()))
        appoint("director")
        self.call("full","--version",code=126)
        self.call("full","worktree","list",code=126)
        self.call("worktree","list")

    def test_forged_file_token_is_rejected_before_materializing(self):
        relay = Path(self.env["CCBOX_ORCA_DIR"])
        packet = "Q guide1 A:dGVhbQ== A:Z3VpZGU= F:UFJJVkFURQ==\n"
        (relay / "q.guide1").write_text(packet)
        with (relay / "in").open("w") as pipe:
            print("guide1", file=pipe)
        response = relay / "r.guide1"
        for _ in range(200):
            if response.exists():
                break
            time.sleep(0.03)
        code, out, err = response.read_text().split()
        self.assertEqual((code, out), ("126", "O:"))
        self.assertIn(USAGE, base64.b64decode(err[2:]).decode())
        self.assertFalse((self.priv / "f.1").exists())


class Fallback(Lab):
    initial = ()

    def test_unregistered_bridge_and_no_bridge(self):
        denied = self.call("team", "guide", code=126)
        self.assertIn("/opt/ccbox/guide.md", denied.stderr)
        offline = dict(self.env, CCBOX_ORCA_DIR=str(self.lab / "missing"), CCBOX_ORCA_WAIT_READY="0")
        no_bridge = self.call("team", "guide", "worker", env=offline, code=69)
        self.assertIn("/opt/ccbox/guide.md", no_bridge.stderr)
        self.assertFalse(no_bridge.stdout)
        for args in INVALID:
            with self.subTest(args=args):
                response = self.call("team", "guide", *args, env=offline, code=126)
                self.assertIn(USAGE, response.stderr)
                self.assertNotIn("PRIVATE", response.stderr)
        self.assertFalse((self.project / "PRIVATE").exists())


class LegacyReply(unittest.TestCase):
    def test_old_team_error_reaches_caller_without_fallback_command(self):
        # Emulate an old bridge's error at the existing wire boundary.
        folder = new_fixture()
        env = dict(HOME=str(folder), TMPDIR=str(folder), CCBOX_ORCA_DIR=str(folder),
                   CCBOX_ORCA_WAIT_READY="0", CCBOX_ORCA_WAIT_REPLY="5")
        os.mkfifo(folder / "in", 0o600)
        fd = os.open(folder / "in", os.O_RDWR | os.O_NONBLOCK)
        self.addCleanup(os.close, fd)
        (folder / "pid").write_text(str(os.getpid()))
        with subprocess.Popen(["/bin/bash", ROOT / "orca/shim", "team", "guide"],
                              cwd=folder, env=env, text=True, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as shim:
            self.assertTrue(select.select([fd], [], [], 4)[0])
            key = os.read(fd, 100).decode().strip()
            self.assertRegex(key, "^[0-9a-f]{24}$")
            self.assertEqual((folder / ("q." + key)).read_text(), f"Q {key} A:dGVhbQ== A:Z3VpZGU=\n")
            denied = "ccbox: 无效的 team 请求"
            (folder / "out").write_text("126 O: E:" + base64.b64encode(denied.encode()).decode() + "\n")
            (folder / "out").rename(folder / ("r." + key))
            out, err = shim.communicate(timeout=7)
        self.assertEqual((shim.returncode, out, err), (126, "", denied))
        self.assertFalse(select.select([fd], [], [], 0)[0])


if __name__ == "__main__":
    unittest.main()
