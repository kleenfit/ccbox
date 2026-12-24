"""Owner recovery display with synthetic snapshots only."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
import lead_text
import lead_ui as ui
import org_recovery as recovery


SID = "1" * 32
IMAGE = "sha256:" + "a" * 64
COMMAND = f"CCBOX_IMAGE={IMAGE} ccbox lead recover {SID}"
INVENTORY = "ccbox lead recovery --all"


class RecoveryImage(unittest.TestCase):
    def setUp(self):
        self.attempts = []
        self.row = dict(id=SID, agent="codex", project="/sample", role="worker",
                        sessionId="11111111-2222-3333-4444-555555555555",
                        action="blocked", status="镜像不符", reason=recovery.IMAGE_HELP,
                        version="0.177.4", historyVersion="0.175.0", image=IMAGE,
                        recoveryCommand=COMMAND)

    def open(self, language="en", rows=None):
        screen = ui.Screen(lambda: dict(version=2, sessions=[], defaults={}), self.fail, self.fail,
                           recovery=lambda: dict(version=2, sessions=deepcopy(rows or [self.row])),
                           recover=lambda *args: self.attempts.append(args) or "ok",
                           language=language)
        screen.key("X")
        return screen

    def frame(self, screen, width):
        frame = screen.draw(width, 14, False)
        for code in ("\x1b[H", "\x1b[K", "\x1b[J"):
            frame = frame.replace(code, "")
        self.assertNotIn("\x1b", frame)
        self.assertNotIn("Enlarge", frame)
        self.assertNotIn("放大终端", frame)
        self.assertLessEqual(len(frame.splitlines()), 14)
        for line in frame.splitlines():
            self.assertLess(sum(map(ui.cells, line)), width)
        return frame

    def test_full_command_or_complete_read_only_hint(self):
        for language, label in (("en", "Wrong image"), ("zh-CN", "镜像不符")):
            screen = self.open(language)
            wide = self.frame(screen, len(COMMAND) + 1)
            self.assertIn(COMMAND, wide.splitlines())
            self.assertIn(label, wide)
            for version in ("0.175.0", "0.177.4"):
                self.assertIn(version, wide)
            for width in (len(COMMAND), 80, 48):
                small = self.frame(screen, width)
                self.assertIn(INVENTORY, small)
                self.assertNotIn("CCBOX_IMAGE=", small)
                self.assertNotIn("sha256:", small.replace(IMAGE, ""))
                self.assertIn(SID, small)
        self.assertFalse(self.attempts)

    def test_image_mismatch_and_unknown_never_arm_confirmation(self):
        for status in ("镜像不符", "镜像未核实"):
            # A contradictory action must not turn a warning into a recovery.
            self.row.update(status=status, action="resume")
            screen = self.open(rows=[self.row] + [dict(self.row, id=str(i)) for i in range(12)])
            screen.key("\r")
            self.assertIn("Blocked", self.frame(screen, 80))
            self.assertFalse(screen.interrupted.confirming)
            screen.key("Y")
            for _ in range(12):
                screen.key("down")
            self.assertIn("SID   11", self.frame(screen, 48))
        self.assertFalse(self.attempts)

    def test_bad_evidence_never_becomes_a_command(self):
        for bad in (dict(image="sha256:abc"), dict(recoveryCommand=COMMAND + " ; echo SECRET"),
                    dict(recoveryCommand=COMMAND.replace(SID, "f" * 32)),
                    dict(recoveryCommand=COMMAND.replace(IMAGE, "sha256:" + "b" * 64)),
                    dict(recoveryCommand=["SECRET"], image={"tag": "SECRET"}, action=[]),
                    dict(recoveryCommand=None, image=None), dict(sessionId=None)):
            row = dict(self.row, **bad)
            row.update(historyVersion="\x1b[2JSECRET", version={"bad": "SECRET"}, extra="SECRET")
            frame = self.frame(self.open(rows=[row]), 200)
            self.assertNotIn("SECRET", frame)
            self.assertNotIn("CCBOX_IMAGE=", frame)
            self.assertIn(INVENTORY, frame)

    def test_confirm_rechecks_image_and_legacy_rows_still_work(self):
        self.row.update(status="异常退出", action="resume", reason="ok")
        screen = self.open()
        screen.key("\r")
        self.row["image"] = "sha256:" + "b" * 64
        screen.key("Y")
        self.assertIn("List changed", self.frame(screen, 48))
        self.assertFalse(self.attempts)
        for field in ("image", "historyVersion", "recoveryCommand"):
            self.row.pop(field)
        screen.key("R")
        self.assertNotIn(INVENTORY, self.frame(screen, 48))
        screen.key("\r")
        screen.key("Y")
        self.assertEqual([(SID, 2)], self.attempts)

    def test_cli_image_error_and_late_ui_failure(self):
        row = dict(id=SID, recovery=dict(image=IMAGE))
        for issue in ("恢复镜像与原记录不一致", "恢复镜像未核实"):
            for isolation in (None, "on", "off"):
                command = recovery.recovery_command(row, isolation)
                original = f"{issue}。{recovery.IMAGE_HELP}。{command}"
                translated = lead_text.message(original, "en")
                self.assertTrue(translated.endswith(command))
                self.assertIn("volume", translated)
                self.assertEqual(original, lead_text.message(original, "zh-CN"))
                self.assertNotIn("SECRET", lead_text.message(original + "\nSECRET", "en"))
                screen = self.open()
                screen.message = screen.notice(original)
                frame = self.frame(screen, 80)
                self.assertIn(INVENTORY, frame)
                self.assertNotIn("CCBOX_IMAGE=", frame)


if __name__ == "__main__":
    unittest.main()
