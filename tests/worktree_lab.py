"""A fresh Git repository, temporary user, and real bridge/shim for every test."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import unittest
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

ROOT = Path(__file__).resolve().parents[1]
CATEGORIES = ("cat-prod", "cat-ref", "cat-qa", "cat-next", "cat-old")


def tree(path, branch):
    """Model the 1.4.310 worktree list row. Keep the ID independent of its label."""
    instance = "i-" + path.name
    return dict(id=f"test::{path}", repoId="test", instanceId=instance, path=str(path),
                hostId="local", branch="refs/heads/" + branch, isMainWorktree=branch == "main",
                identity=dict(key="wt2:local:" + quote(instance, safe=""), executionHostId="local",
                              instanceId=instance),
                isBare=False, displayName=branch, displayNameMode="automatic", comment="",
                parentWorktreeId=None, childWorktreeIds=[], lineage=None,
                linkedIssue=88, linkedPR=81, workspaceStatus="in-progress")


def reparent(state, child, parent):
    trees = state["trees"]
    pid = parent["id"] if parent else None
    child["parentWorktreeId"] = pid
    child["lineage"] = None if not parent else dict(
        worktreeId=child["id"], worktreeInstanceId=child["instanceId"],
        parentWorktreeId=pid, parentWorktreeInstanceId=parent["instanceId"],
        origin="manual", capture={"source": "manual-action", "confidence": "explicit"},
        createdAt=state["sets"] + 1,
    )
    for t in trees.values():
        t["childWorktreeIds"] = [c["id"] for c in trees.values() if c["parentWorktreeId"] == t["id"]]


class Lab(unittest.TestCase):
    """Subclasses may edit state() then save(state) to inject errors between calls."""

    initial = (*CATEGORIES, "legacy")

    def setUp(self):
        home = new_fixture("w-")
        self.lab = home / "lab"
        self.project = self.lab / "proj"
        self.priv = self.lab / "priv-lead"
        self.project.mkdir(parents=True)
        self.env = dict(
            PATH=f"{Path(sys.executable).parent}:/usr/bin:/bin:/usr/sbin:/sbin",
            HOME=str(home), TMPDIR=str(home), LAB=str(self.lab),
            # Keep Apple's Git tool lookup cache outside the simulated project.
            xcrun_db=str(home / "xcrun_db"),
            GIT_CONFIG_NOSYSTEM="1", GIT_CEILING_DIRECTORIES=str(home),
            GIT_AUTHOR_NAME="Fixture", GIT_COMMITTER_NAME="Fixture",
            GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid",
            SHIM=str(ROOT / "orca/shim"), ORCA_TERMINAL_HANDLE="term_lead",
            CCBOX_ORCA_BIN=str(ROOT / "tests/fake-worktrees"),
            CCBOX_ORCA_DOCKER=str(ROOT / "tests/fake-docker"),
            CCBOX_ORCA_LOG=str(self.lab / "bridge.log"),
            CCBOX_ORCA_DIR=str(self.lab / "relay-lead"),
            CCBOX_ORCA_COMMON=str(self.project / ".git"),
            CCBOX_ORCA_LEAD_AGENTS="claude,codex,antigravity,cursor",
            CCBOX_ORCA_WAIT_READY="5", CCBOX_ORCA_WAIT_REPLY="90", CCBOX_ORCA_IDLE="5",
            PYTHONDONTWRITEBYTECODE="1",
        )
        self.git("init", "-q", "-b", "main")
        (self.project / "asset.dat").write_bytes(b"preserve me\x00")
        self.git("add", "asset.dat")
        self.git("commit", "-qm", "base")
        main = dict(tree(self.project, "main"), head=self.git("rev-parse", "main"))
        self.save(dict(
            trees={main["id"]: main}, sets=0, reports=[], dispatches={},
            runs={"run_A": "term_lead", "run_B": "term_other"},
            terminal=dict(handle="term_lead", worktreeId=main["id"], worktreePath=str(self.project),
                          ptyId="pty", incarnationId="original", connected=True, orphaned=False,
                          executionHostId="local", preview="private-preview"),
            repo=dict(id="test", path=str(self.project), kind="git", executionHostId="local"),
        ))
        for name in self.initial:
            self.add(name)
        if "cat-prod" in self.initial:
            self.git("commit", "-qm", "different parent tip", "--allow-empty",
                     cwd=self.lab / "cat-prod")
            state = self.state()
            state["trees"][self.wid("cat-prod")]["head"] = self.git("rev-parse", "cat-prod")
            self.save(state)
        (self.lab / "containers").write_text("a" * 64 + " term_lead exits\n")
        self.start_bridge(self.priv, self.env, lead=True)

    def git(self, *args, cwd=None):
        return subprocess.check_output(
            ["git", *args], cwd=cwd or self.project, env=self.env, text=True
        ).rstrip("\n")

    def wid(self, name):
        return f"test::{self.lab / name}"

    def state(self):
        return json.loads((self.lab / "state.json").read_text())

    def save(self, state):
        (self.lab / "state.json").write_text(json.dumps(state))

    def calls(self):
        return [json.loads(s) for s in (self.lab / "calls.jsonl").read_text().splitlines()]

    def add(self, name):
        self.assertRegex(name, r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")
        path = self.lab / name
        self.git("worktree", "add", "-q", "-b", name, str(path), "main")
        state = self.state()
        state["trees"][self.wid(name)] = dict(tree(path, name), head=self.git("rev-parse", name))
        self.save(state)
        return self.wid(name)

    def start_bridge(self, priv, env, lead=False, project=None, cid="a" * 64):
        project = project or self.project
        priv.mkdir(mode=0o700)
        (priv / "cid").write_text(cid + "\n")
        if lead:
            (priv / "lead").touch()
        proc = subprocess.Popen(
            ["/bin/bash", ROOT / "orca/bridge", priv, project, "fixture",
             "shell" if lead else ""],
            cwd=project, env=env, start_new_session=True,
        )

        def stop():
            # Do not trigger any asynchronous Leader cleanup after the test.
            (priv / "lead").unlink(missing_ok=True)
            if proc.poll() is not None:
                return
            # First close the mock docker-exec end. The real bridge sees EOF
            # just as it would on container exit. Signalling both Bash readers
            # at once can leave the macOS read -t builtin spinning in a trap.
            try:
                relay = int((Path(env["CCBOX_ORCA_DIR"]) / "pid").read_text())
                if relay > 1 and relay != proc.pid and os.getpgid(relay) == proc.pid:
                    os.kill(relay, signal.SIGTERM)
            except (OSError, ValueError):
                pass
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                # start_new_session isolates only this temporary fixture.
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
                self.fail("Fixture bridge failed to exit after relay EOF")

        self.addCleanup(stop)
        for _ in range(150):
            if (Path(env["CCBOX_ORCA_DIR"]) / "pid").exists():
                return
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        self.fail((self.lab / "bridge.log").read_text())

    def call(self, *args, code=0, stdin="", env=None):
        result = subprocess.run(
            ["/bin/bash", self.env["SHIM"], *args], env=env or self.env, cwd=self.project,
            input=stdin, text=True, capture_output=True, timeout=100,
        )
        self.assertEqual(result.returncode, code, (args, result.stdout[:600], result.stderr))
        return result

    def report(self, handle):
        self.assertIsNotNone(re.fullmatch(r"term_\d+", handle))
        record = next(d for d in self.state()["dispatches"].values() if d["terminal"] == handle)
        child = Path(record["worktreeId"].split("::", 1)[1])
        self.assertEqual(child.parent, self.lab)
        env = dict(self.env, ORCA_TERMINAL_HANDLE=handle,
                   CCBOX_ORCA_DIR=str(self.lab / ("relay-" + handle)))
        self.start_bridge(self.lab / ("priv-" + handle), env, project=child)
        return self.call("orchestration", "send", "--type", "worker_done", "--outcome",
                         "succeeded", "--body", "done", "--to", "term_other", "--json", env=env)
