#!/usr/bin/env python3
"""在临时目录测试 verify-mac.py，模拟 Orca JSON，真实执行 jget。"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

HERE = Path(__file__).resolve().parent


class Verification(unittest.TestCase):
    def setUp(self):
        root = new_fixture("v-")
        self.tests = root / "tests"
        self.out = self.tests / "out"
        self.out.mkdir(parents=True)
        (root / "orca").mkdir()
        self.bridge = root / "orca" / "bridge"
        shutil.copyfile(HERE.parent / "orca" / "bridge", self.bridge)
        self.report = self.tests / "mac-check2.out"
        self.report.write_text("""== A. 样例
  worker-list 退出码 0
  run-show 退出码 0
  worker-show ctx_aaa 退出码 0
  worker-show ctx_bbb 退出码 0
== B. 样例
  result.dispatch.runId              run_abc
  result.run.coordinator_handle       term_lead
== C. 样例
== 完成
""", encoding="utf-8")
        self.save("worker-list", {"workers": [{"dispatchId": d} for d in ("ctx_aaa", "ctx_bbb")]})
        self.save("run-show", {"run": {"id": "run_abc", "coordinator_handle": "term_lead"}})
        self.save("worker-show-ctx_aaa", {"dispatch": {"id": "ctx_aaa", "runId": "run_abc"}})
        self.actual = {
            "dispatch": {"id": "ctx_bbb", "runId": "run_abc"},
            "terminalResource": {"ownerDispatchId": "ctx_bbb", "terminalHandle": "term_bbb", "ownershipState": "owned",
                                 "releaseState": "retained", "retainedReason": "user_requested"},
            "worker": {"state": "succeeded", "agentTerminalHandle": "term_bbb"},
            "observation": {"status": "missing"}}

    def save(self, stem, data):
        (self.out / (stem + ".json")).write_text(
            json.dumps({"ok": True, "result": data}), encoding="utf-8")

    def check(self, success=False):
        self.save("worker-show-ctx_bbb", self.actual)
        r = subprocess.run([sys.executable, "-IB", str(HERE / "verify-mac.py"), str(self.tests),
                            "--run", "run_abc"], text=True, capture_output=True, timeout=40)
        self.assertEqual(r.returncode, 0 if success else 1, r.stdout + r.stderr)
        self.assertNotIn("term_bbb", r.stdout + r.stderr)
        self.assertNotIn("term_lead", r.stdout + r.stderr)

    def test_accepts_owner_with_null_peer(self):
        self.check(True)
        self.actual["terminalResource"].update(releaseState="released", retainedReason=None)
        self.check(True)

    def test_unbound_historical_run(self):
        self.save("run-show", {"run":{"id":"run_abc","coordinator_handle":None}})
        self.report.write_text(self.report.read_text().replace("term_lead", "<null>"))
        self.check()
        self.report.write_text(self.report.read_text().replace("== 完成", "历史 Run 当前未绑定协调者，已在副本中核实。\n== 完成"))
        self.check(True)

    def test_rejects_absent_coordinator(self):
        self.save("run-show", {"run":{"id":"run_abc"}})
        self.check()

    def test_rejects_concise_run(self):
        self.save("run-show", {"runId":"run_abc", "objective":"demo", "removedWork":{}})
        self.check()

    def test_rejects_concise_worker(self):
        self.actual = {"dispatchId":"ctx_bbb", "runId":"run_abc", "state":"succeeded",
                       "terminal":"term_bbb", "terminalState":"retained", "liveness":"unverifiable"}
        self.check()

    def test_run_mismatch(self):
        self.actual["dispatch"]["runId"] = "run_def"
        self.check()

    def test_rejects_missing_owner(self):
        self.actual["terminalResource"] = None
        self.check()

    def test_rejects_stale_owner(self):
        self.actual["terminalResource"]["ownerDispatchId"] = "ctx_abc"
        self.check()

    def test_rejects_changed_function(self):
        self.bridge.write_text("jget() {\n  echo modified\n}\n", encoding="utf-8")
        self.check()

    def test_rejects_nonzero_even_if_finished(self):
        self.report.write_text(self.report.read_text().replace("run-show 退出码 0", "run-show 退出码 1"))
        self.check()

    def test_rejects_invalid_json(self):
        (self.out / "run-show.json").write_text("bad")
        self.check()

    def test_rejects_missing_retained_reason(self):
        self.actual["terminalResource"].pop("retainedReason")
        self.check()

    def test_rejects_terminal_mismatch(self):
        self.actual["worker"]["agentTerminalHandle"] = "term_wrong"
        self.check()


if __name__ == "__main__":
    unittest.main()
