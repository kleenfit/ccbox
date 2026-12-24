"""Check Claude lease and transcript evidence with the embedded probe."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_session_probe as probes


class ClaudeVersionEvidence(unittest.TestCase):
    def test_lease_and_latest_answer_are_separate_from_first_event(self):
        fixture = probes.SessionProbe()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.process(7, "claude")
        log = fixture.claude_session()
        lease = fixture.claude / "sessions/7.json"
        active = dict(json.loads(lease.read_text()), kind="interactive", entrypoint="cli",
                      version="2.2.0", procStart="12345", startedAt=42, status="idle")
        lease.write_text(json.dumps(active))
        with log.open("a") as stream:
            for event in (dict(type="user", permissionMode="default"),
                          dict(type="assistant", requestedModel="example",
                               message=dict(model="example", stop_reason="end_turn")),
                          dict(type="system", subtype="turn_duration")):
                stream.write("\n" + json.dumps(dict(event, sessionId=probes.A, uuid=probes.B,
                                                  cwd=str(fixture.project), version="2.2.0")))
        for mode in ("live", "continuation"):
            data = fixture.run_probe("claude", probes.A, mode)
            self.assertTrue(data["verified"])
            self.assertEqual((data["version"], data["clientVersion"]), ("2.1.346", "2.2.0"))
        self.assertTrue(data["idle"] and data["observed"]["answered"])
        lease.write_text(json.dumps(dict(active, version="2.2.1")))
        self.assertEqual(fixture.run_probe("claude", probes.A, "continuation"), probes.NO)
        lease.write_text(json.dumps(dict(active, procStart="12346")))
        self.assertEqual(fixture.run_probe("claude", probes.A), probes.NO)
        lease.unlink()
        data = fixture.run_probe("claude", probes.A, "history")
        self.assertEqual(data["version"], "2.1.346")
        self.assertNotIn("clientVersion", data)


if __name__ == "__main__":
    unittest.main()
