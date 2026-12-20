"""Use the real shim, bridge and Git with isolated Orca and Docker fixtures."""
import json
from pathlib import Path
import sys
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from worktree_lab import Lab, ROOT
sys.path.insert(0, str(ROOT / "orca/lib"))
from grant_paths import snapshot


START = ("orchestration", "worker-start")
FLAGS = ("-r", "--ro", "-w", "--rw")


class GrantLab(Lab):
    initial = ("catalog",)

    def setUp(self):
        super().setUp()
        self.paths = [str(self.project / name) for name in ("素材 目录", "参考", "runs", "结果")]
        for path in self.paths:
            Path(path).mkdir()
        self.grants = [arg for pair in zip(FLAGS, self.paths) for arg in pair]

    def start(self, *args, agent="codex", **options):
        return self.call(*START, "--agent", agent, "--spec", "示例库任务", *args, "--json", **options)

    def starts(self):
        return [a for a in self.calls() if tuple(a[:2]) == START]

    def no_leaks(self):
        for args in self.calls():
            self.assertTrue(set(FLAGS).isdisjoint(args))
            for path in self.paths:
                self.assertNotIn(path, " ".join(args))
        log = (self.lab / "bridge.log").read_text()
        for path in self.paths:
            self.assertNotIn(path, log)


class GrantBridge(GrantLab):
    def test_no_host_record_or_valid_appointment(self):
        for mode in ("current", "new-child", self.wid("catalog")):
            result = self.start("--worktree", mode, *self.grants, code=126)
            self.assertIn("缺少宿主启动挂载记录", result.stderr)
        (self.priv / "lead").unlink()
        self.assertIn("worker 不能用", self.start(*self.grants, code=126).stderr)
        env = dict(self.env, CCBOX_ORCA_DIR=str(self.lab / "relay-staff"),
                   ORCA_TERMINAL_HANDLE="term_staff")
        self.start_bridge(self.lab / "priv-staff", env, cid="b" * 64)
        self.assertIn("worker 不能用", self.start(*self.grants, env=env, code=126).stderr)
        self.assertFalse(self.starts())
        self.no_leaks()

    def test_bad_input_and_replay_never_reach_orca(self):
        for flag in FLAGS:
            self.start(flag, "runs", code=126)
            self.call("orchestration", "run-list", flag, self.paths[0], code=126)
        self.start("-w", self.paths[2], "--retry-request", str(uuid.uuid4()), code=126)
        self.call(*START, "--agent", "codex", "--task", "task_1", "--retry-of", "ctx_1",
                  *self.grants, code=126)
        self.call(*START, "--agent", "codex", "--spec", "test", "-r", code=126)
        self.assertFalse(self.starts())
        self.no_leaks()

    def test_ordinary_launches_do_not_require_or_reuse_a_grant(self):
        self.start(*self.grants, code=126)
        self.start(agent="claude")
        self.start("--worktree", "current", agent="antigravity")
        self.start("--worktree", "new-child", "--name", "validation", agent="cursor")
        self.start("--worktree", self.wid("catalog"), agent="codex")
        calls = self.starts()
        self.assertEqual([a[a.index("--worktree") + 1] for a in calls],
                         ["current", "current", "new-child", "identity:wt2:local:i-catalog"])
        self.assertEqual(calls[2][calls[2].index("--setup") + 1], "skip")
        self.assertFalse(any("--retry-request" in a for a in calls))
        self.no_leaks()


# Extend the existing relay fixture just enough to pass the Leader mount check.
# fake-worktrees acknowledges the native start but launches no ccbox process.
PROBE_DOCKER = """#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
project = os.path.join(os.environ["LAB"], "proj")
if a[:2] == ["container", "inspect"] and "{{json .Mounts}}" in a[3]:
    print(f"{a[4]}|true|true|true|1|term_lead|shell|{project}|")
    print(json.dumps([dict(Type="bind", Source=project, Destination=project, RW=True, Propagation="rprivate")]))
elif a[:3] == ["exec", "-u", "dev"]:
    paths, _ = json.loads(a[-1])
    print(json.dumps({path:[1, path, os.stat(path).st_ino] for path in paths}))
else:
    old = os.environ["FIXTURE_DOCKER"]
    os.execv(old, [old, *a])
"""


class NativeBoundary(GrantLab):
    def start_bridge(self, priv, env, *args, **kwargs):
        stub = self.lab / "docker-probe"
        stub.write_text(PROBE_DOCKER)
        stub.chmod(0o700)
        env = dict(env, FIXTURE_DOCKER=env["CCBOX_ORCA_DOCKER"], CCBOX_ORCA_DOCKER=str(stub))
        super().start_bridge(priv, env, *args, **kwargs)

    def test_original_command_has_no_mount_flags_and_unverified_delivery_fails(self):
        project = str(self.project)
        mounts = [f"type=bind,source={project},target={project}"]
        launch = dict(project=project, agent="claude", terminal="term_lead", mode="shell",
                      common=str(self.project / ".git"), shims={}, snapshot=snapshot(project, mounts))
        # The relay PID precedes the bridge's decision to join a managed team.
        # Wait for a real, denied request before inserting this synthetic record.
        # Otherwise it can be misread as a launch record during initialization.
        ready = self.start(*self.grants, code=126)
        self.assertIn("缺少宿主启动挂载记录", ready.stderr)
        self.assertFalse(self.starts())
        (self.priv / "mounts.json").write_text(json.dumps(launch))
        self.start("-w", str(self.lab), code=126)
        self.assertFalse(self.starts())
        for mode in ("current", "new-child", self.wid("catalog")):
            extra = ["--name", "validation"] if mode == "new-child" else []
            failed = self.start("--worktree", mode, *extra, *self.grants, code=75)
            self.assertIn("禁止重派", failed.stderr)
        # A missing grant receipt must also block a plain re-dispatch to the same tree.
        self.start("--worktree", self.wid("catalog"), code=126)
        native = self.starts()
        self.assertEqual([a[a.index("--worktree") + 1] for a in native],
                         ["current", "new-child", "identity:wt2:local:i-catalog"])
        ids = {uuid.UUID(a[a.index("--retry-request") + 1]) for a in native}
        self.assertEqual(len(ids), 3)
        self.assertTrue(all(k.version == 4 for k in ids))
        self.no_leaks()


if __name__ == "__main__":
    unittest.main()
