"""Owner TTY. Private pseudo-terminal, simulated host, no Orca or Docker."""
import copy
import fcntl
import os
from pathlib import Path
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
import lead_ui as ui
import lead_text


def row(sid, role, name, manager=None, agent="codex", pending=None):
    return dict(id=sid, project="/示例库 目录/" + name, manager=manager, role=role,
                agent=agent, status="active", pending=pending)


class Host:
    def __init__(self, fault=""):
        self.data = dict(version=1, sessions=[
            row("a", "od", "1 总览"),
            row("b", "director", "2 示例库"),
            row("c", "leader", "3 索引", "b", "claude"),
            row("d", "worker", "4 " + "长路径/" * 25 + "中文 交付", "c", "antigravity"),
            row("e", "worker", "5 旧员工", "b", "cursor", "待验证原生归属")
        ], defaults=dict(unified=True, all="worker", **{k: "worker" for k in ui.CLIENTS}))
        self.changes = []
        self.fault = fault
        self.reads = 0
        self.lost = dict(version=8, sessions=[
            dict(id="lost1", agent="codex", project="/项目/索引 树", status="exited",
                 reason="进程退出，历史已核实", action="resume", role="director", sessionId="codex-A"),
            dict(id="lost2", agent="codex", project="/项目/索引 树", status="host_lost",
                 reason="原容器仍在", action="reconnect", role="worker", sessionId="codex-B"),
            dict(id="lost3", agent="claude", project="/项目/导出", status="unknown",
                 reason="身份冲突", action="blocked", role="leader", sessionId=None),
            dict(id="lost4", agent="antigravity", project="/项目/索引 树", status="exited",
                 reason="缺少会话 ID", action="resume", role="worker", sessionId=None),
            dict(id="lost5", agent="cursor", project="/另外项目/导出", status="host_lost",
                 reason="容器仍在", action="reconnect", role="worker", sessionId=None),
        ])
        self.scans = 0
        self.attempts = []

    def recovery(self):
        self.scans += 1
        if self.fault == "stale" and self.scans == 2:
            self.lost["sessions"][0]["id"] = "swapped"
        return copy.deepcopy(self.lost)

    def recover(self, sid, version):
        self.attempts.append((sid, version))
        if self.fault == "busy":
            raise ValueError("目标已占用")
        return f"模拟处理 {sid} v{version}"

    def load(self):
        self.reads += 1
        if self.fault == "replace" and self.reads == 2:
            self.data["sessions"][0]["id"] = "replacement"
            self.data["version"] += 1
        return copy.deepcopy(self.data)

    def change(self, sid, role, version):
        if self.fault == "error":
            raise RuntimeError("mocked host fault")
        if version != self.data["version"]:
            raise ValueError("stale")
        self.changes.append((sid, role, version))
        self.data["version"] += 1
        target = next(x for x in self.data["sessions"] if x["id"] == sid)
        if not target["pending"]:
            target["role"] = role
        return "已核实 " + sid + " " + role

    def defaults(self, options, version):
        if version != self.data["version"]:
            raise ValueError("stale")
        self.changes.append((options, version))
        self.data.update(defaults=options, version=version+1)
        return "已保存默认值"

    def screen(self):
        return ui.Screen(self.load, self.change, self.defaults, language="zh-CN")


class Navigation(unittest.TestCase):
    def setUp(self):
        self.host = Host()
        self.screen = self.host.screen()

    def key(self, *keys):
        for k in keys:
            self.assertTrue(self.screen.key(k))
        return self.screen.selected

    def test_o_only_with_confirmation_on_both_pages(self):
        self.key("down", "D", "d", "\r")
        self.assertFalse(self.host.changes)
        self.key("o")
        self.assertEqual(self.screen.proposed, "od")
        self.key("\x1b", "\r")
        self.assertFalse(self.host.changes)
        self.key("o", "\r")
        self.assertEqual(self.host.changes[-1][:2], ("b", "od"))
        self.key("O", "\r")
        self.assertEqual(self.host.changes[-1][:2], ("b", "director"))
        self.key("s", "\t", "\t", "D")
        self.assertEqual(self.screen.options["all"], "director")
        self.key("o", "\x1b")
        self.assertEqual(self.screen.options["all"], "worker")
        self.key("\t", "\t", "o", "\r")
        self.assertEqual(self.screen.saved["all"], "od")

    def test_folding_and_numbers(self):
        self.assertEqual(self.screen.numbers, dict(a="1", b="2", c="2.1", d="2.1.1", e="2.2"))
        self.assertEqual(self.key("down", "right", "right"), "d")
        self.assertEqual(self.key("left", "left"), "c")
        self.assertEqual(self.screen.visible, list("abce"))
        self.assertEqual(self.key("left", "left"), "b")
        self.assertIn("[+3]", self.screen.draw(120, 24, False))
        self.assertEqual(self.screen.visible, list("ab"))
        self.assertEqual(self.key("right", "right", "right"), "c")
        self.assertEqual(self.key("right"), "d")

    def test_uncommitted_edit_stays_on_target(self):
        self.assertEqual(self.key("\t", "down", "s"), "a")
        self.assertFalse(self.screen.settings)
        self.assertEqual(self.screen.proposed, "worker")
        self.key("\x1b", "\r")
        self.assertEqual(self.host.changes, [])
        self.key("\t", "\r")
        self.assertEqual(self.host.changes, [("a", "worker", 1)])
        self.key("O", "\r")
        self.assertEqual(len(self.host.changes), 1)
        self.key("\t", "\t", "o", "\r")
        self.assertEqual(self.host.changes[-1], ("a", "od", 2))
        self.assertEqual(self.host.data["defaults"]["all"], "worker")

    def test_pending_never_reports_promotion(self):
        self.key("down", "down", "down", "down", "\t", "\r")
        self.assertEqual(self.screen.rows["e"]["role"], "worker")
        self.assertIn("待交接", self.screen.message)

    def test_refresh_between_edit_and_save(self):
        self.key("down", "\t")
        self.host.data["sessions"].insert(0, row("f", "director", "0 新项目"))
        self.host.data["version"] += 1
        self.assertEqual(self.key("\r"), "b")
        self.assertEqual(self.screen.numbers["b"], "3")
        self.assertIn("未提交", self.screen.message)
        self.key("\t")
        self.host.data["sessions"][2]["id"] = "new"
        self.assertIsNone(self.key("\r", "\t", "\r"))
        self.assertFalse(self.host.changes)
        self.assertEqual(self.key("down"), "f")

    def test_transfer_into_folded_team_preserves_selection(self):
        self.key("down", "left", "up")
        self.host.data["sessions"][0].update(role="worker", manager="c")
        self.assertEqual(self.key("R"), "a")
        self.assertIn("a", self.screen.visible)
        self.assertEqual(self.screen.numbers["a"], "1.1.1")

    def test_client_preferences_survive_unified_mode(self):
        self.key("s", " ", "down", "\t", "\t", "o", "\r")
        self.assertEqual(self.screen.saved["codex"], "od")
        self.assertFalse(self.screen.saved["unified"])
        self.key(" ", "\t", "\r")
        self.assertTrue(self.screen.saved["unified"])
        self.assertEqual(self.screen.saved["all"], "leader")
        self.key(" ", "\r")
        self.assertEqual(self.screen.field(), "codex")
        self.assertEqual(self.screen.saved["codex"], "od")
        self.key("\t", "\x1b", "\r")
        self.assertEqual(self.screen.saved["codex"], "od")
        self.key("\t")
        self.host.data["defaults"]["claude"] = "leader"
        self.key("\r")
        self.assertIn("未提交", self.screen.message)
        self.assertEqual(self.screen.saved["claude"], "leader")
        self.assertEqual(len(self.host.changes), 3)

    def test_codex_isolation_legacy_defaults_unchanged(self):
        original = dict(self.host.data["defaults"])
        self.key("I", "\r", "s")
        self.assertIn("Codex 独立后台服务  开", self.screen.draw(48, 14, False))
        self.key("i", "I", "\r", "I", "\x1b", "\r")
        self.assertFalse(self.host.changes)
        self.assertEqual(original, self.screen.saved)
        self.key("I", "\r")
        self.assertEqual(self.screen.saved, dict(original, codexIsolation=False))
        self.key(" ", "down", "\t", "I", "\r")
        self.assertEqual(self.screen.saved,
                         dict(original, codexIsolation=True, codex="leader", unified=False))
        self.assertEqual(len(self.host.changes), 2)

    def test_codex_isolation_stale_default_refused(self):
        self.key("s", "I")
        self.host.data["defaults"]["claude"] = "leader"
        self.key("\r")
        self.assertIn("未提交", self.screen.message)
        self.assertFalse(self.host.changes)

    def test_reject_ambiguous_identity_and_cycle(self):
        rows = self.host.data["sessions"]
        self.key("down", "\t")
        rows.append(rows[1])
        with self.assertRaises(ValueError):
            self.key("\r")
        self.assertEqual(self.host.changes, [])
        rows.pop()
        rows[1]["manager"] = "c"
        with self.assertRaises(ValueError):
            self.key("R")

    def test_compact_layout_warning_and_width(self):
        self.key("down", "left", "o")
        text = self.screen.draw(48, 14, False)
        for expected in ("[+3]", "降级无法撤销", "o 切换OD", "Q 退出"):
            self.assertIn(expected, text)
        for line in text.splitlines():
            self.assertLess(sum(map(ui.cells, re.sub(r"\x1b\[[HKJ]", "", line))), 48)
        self.assertEqual(ui.clip("a\u0300b", 1), "…")
        self.assertEqual(ui.clip("a\u0300b", 1, True), "…")

    def test_directory_controls_and_long_cjk(self):
        self.host.data["sessions"][4]["pending"] = "伪装\x1b[31m\x07\r\n带\u202e绕行"
        self.key("r", "down", "right", "right")
        text = self.screen.draw(80, 20, False)
        self.assertNotIn("\x1b[31m", text)
        self.assertNotIn("\x07", text)
        self.assertNotIn("\u202e", text)
        self.assertIn("…", text)
        self.assertIn("中文 交付", text)
        self.assertIn("直属  #2.1 c", text)
        self.assertIn("请放大终端", self.screen.draw(30, 8, True))
        for line in text.splitlines():
            raw = re.sub(r"\x1b\[[HKJ]", "", line)
            self.assertLess(sum(map(ui.cells, raw)), 80)


class Recovery(unittest.TestCase):
    def setUp(self):
        h = self.host = Host()
        self.screen = ui.Screen(h.load, h.change, h.defaults, recovery=h.recovery, recover=h.recover, language="zh-CN")

    def press(self, *keys):
        for key in keys:
            self.assertTrue(self.screen.key(key))
        return self.screen.draw(110, 25, False)

    def test_on_demand_and_no_page_confusion(self):
        self.assertIn("X 异常会话", self.press("down", "s", "x", "s"))
        self.press("\t", "x")
        self.assertEqual(self.host.scans, 0)
        text = self.press("\x1b", "X", "\t", "O", "S", "Y", "I")
        self.assertIn("原职级  Director", text)
        self.assertEqual(self.host.scans, 1)
        self.assertEqual(self.host.attempts, [])
        self.assertFalse(self.host.changes)
        self.assertIn("会话  b", self.press("x"))
        self.assertIn("当前员工", self.host.screen().draw(110, 25, False))

    def test_two_steps_no_repeat_or_batch(self):
        self.press("X", "\r", "\r", "\x1b", "y", "\r", "down", "Y")
        self.assertFalse(self.host.attempts)
        self.assertIn("重连原实例？", self.press("\r"))
        self.assertIn("模拟处理 lost2 v8", self.press("Y"))
        self.assertIn("勿重复恢复", self.press("\r", "Y", "down", "\r", "Y"))
        self.assertEqual(self.host.attempts, [("lost2", 8)])
        self.assertIn("重新选择", self.press("r"))

    def test_refresh_keeps_same_id_and_disarms(self):
        self.press("x", "down", "\r")
        self.host.lost["sessions"].reverse()
        self.assertIn("codex-B", self.press("R", "Y"))
        self.assertFalse(self.host.attempts)
        self.press("\r", "Y")
        self.assertEqual(self.host.attempts, [("lost2", 8)])

    def test_blocked_or_missing_session_id(self):
        self.assertIn("身份冲突", self.press("x", "down", "down", "\r", "Y"))
        self.assertIn("不可恢复", self.press("down", "\r", "Y"))
        self.assertFalse(self.host.attempts)
        self.press("down", "\r", "y")
        self.assertEqual(self.host.attempts, [("lost5", 8)])

    def test_same_id_changed_session_or_mode_or_role_or_version(self):
        self.press("x")
        for key, value in (("sessionId", "codex-B"), ("role", "worker"),
                           ("version", 9), ("action", "blocked")):
            self.press("\r")
            target = self.host.lost if key == "version" else self.host.lost["sessions"][0]
            target[key] = value
            self.assertIn("本次未恢复", self.press("Y"))
        self.assertFalse(self.host.attempts)

    def test_duplicate_identity_during_confirmation(self):
        self.press("x", "\r")
        self.host.lost["sessions"][1]["id"] = "lost1"
        with self.assertRaises(ValueError):
            self.press("y")
        self.assertFalse(self.host.attempts)
        self.assertFalse(self.screen.interrupted.confirming)

    def test_15_interrupted_rows_are_scrollable_and_sanitized(self):
        rows = self.host.lost["sessions"]
        for n in range(10):
            rows.append(dict(rows[0], id=f"extra{n}", reason="危险\x1b[31m\r\n"))
        self.press("x", *(["down"]*14))
        text = self.screen.draw(48, 14, False)
        self.assertIn("15 条", text)
        self.assertIn("extra9", text)
        self.assertNotIn("\x1b[31m", text)
        self.assertNotIn("放大终端", text)
        self.assertFalse(self.host.attempts)


class Language(unittest.TestCase):
    def setUp(self):
        self.home = new_fixture("language-")
        env = patch.dict(os.environ, HOME=str(self.home), LANG="zh_CN.UTF-8", LC_ALL="zh_CN.UTF-8")
        env.start()
        self.addCleanup(env.stop)
        self.host = Host()

    def open(self):
        h = self.host
        def closeout(sid=None):
            return dict(unknown=["无宿主登记，现场状态未知"], sessions=[], relations=[])
        return ui.Screen(h.load, h.change, h.defaults, closeout, recovery=h.recovery, recover=h.recover)

    def press(self, screen, *keys):
        for key in keys:
            screen.key(key)
        frame = screen.draw(48, 14, False)
        self.assertNotIn("Enlarge", frame)
        self.assertNotIn("放大终端", frame)
        for line in frame.splitlines():
            self.assertLess(sum(map(ui.cells, re.sub(r"\x1b\[[HKJ]", "", line))), 48)
        return frame

    def test_english_on_chinese_system_switch_cancel_reopen_and_invalid(self):
        h = self.host
        before = copy.deepcopy(h.data)
        screen = self.open()
        self.assertIn("Staff", self.press(screen))
        self.assertIn("English", self.press(screen, "S"))
        self.assertIn("简体中文", self.press(screen, "L"))
        self.press(screen, "\x1b", "\r")
        self.assertFalse(list(self.home.iterdir()))
        self.assertIn("语言已保存", self.press(screen, "L", "\t", "I", "\r"))
        self.assertIn("当前员工", self.press(self.open()))
        self.assertIn("宿主管理", lead_text.help_text())
        path = self.home / ".config/ccbox/team/lead-language.json"
        self.assertFalse((path.parent / "registry.json").exists())
        self.assertEqual(0o600, path.stat().st_mode & 0o777)
        self.assertIn("Language saved", self.press(screen, "l", "\r"))
        self.assertIn("Staff", self.press(self.open()))
        self.assertEqual(h.data, before)
        self.assertFalse(h.changes)
        for bad in (b"null", b"{}", b'"unknown"', b"\xff", b'"zh"', b"x"*90):
            path.write_bytes(bad)
            self.assertEqual("en", self.open().language)
            self.assertEqual(bad, path.read_bytes())
        path.unlink()
        keep = self.home / "keep"
        keep.write_text('"zh-CN"')
        path.symlink_to(keep)
        self.assertEqual("en", self.open().language)
        with self.assertRaises(ValueError):
            self.press(screen, "l", "\r")
        self.assertTrue(path.is_symlink())
        self.assertEqual('"zh-CN"', keep.read_text())

    def test_english_pages_messages_and_stale_edit(self):
        screen = self.open()
        self.assertIn("OD spans projects", self.press(screen, "down", "o"))
        self.host.data["version"] += 1
        self.assertIn("Not saved", self.press(screen, "\r"))
        self.assertIn("Staff", self.press(screen, "r"))
        self.assertIn("Recovery", self.press(screen, "x"))
        self.assertIn("Y yes", self.press(screen, "\r"))
        self.assertIn("Canceled", self.press(screen, "\x1b"))
        self.assertIn("Registry absent", self.press(screen, "x", "C"))
        self.assertIn("Normal exits", self.press(screen, "h"))
        self.host.data["sessions"] = []
        self.assertIn("No staff", self.press(screen, "c"))
        self.assertEqual("Review pending. Delivery alone is not acceptance",
                         screen.notice("审核未结，交付不等于验收"))
        self.assertIn("Refresh", screen.notice("管理关系已变更，请刷新"))
        self.assertIn("Enlarge", screen.draw(20, 10, False))
        self.assertFalse(self.host.changes)

    def test_help_and_json_do_not_depend_on_language(self):
        path = Path(__file__).resolve().parents[1] / "ccbox"
        def invoke(*args):
            return subprocess.check_output([path, "lead", *args], cwd=self.home,
                env=dict(HOME=str(self.home), TMPDIR=str(self.home), PATH="/usr/bin:/bin",
                         LANG="zh_CN.UTF-8")).decode()
        self.assertIn("Host controls", invoke("--help"))
        before = invoke("list")
        self.assertFalse(list(self.home.iterdir()))
        ui.preference(write="zh-CN")
        self.assertIn("宿主管理", invoke("-h"))
        self.assertEqual(before, invoke("list"))


class RealPTY(unittest.TestCase):
    def start(self, fault="", no_color=False):
        self.master, self.slave = pty.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, self.slave)
        self.before = termios.tcgetattr(self.slave)
        self.resize(25, 110)
        home = new_fixture("pty-")
        env = dict(TERM="xterm-256color", LANG="en_US.UTF-8", HOME=str(home), TMPDIR=str(home))
        if no_color:
            env["NO_COLOR"] = "1"
        self.proc = subprocess.Popen(
            [sys.executable, "-IB", str(Path(__file__).resolve()), "--tty", fault],
            cwd=home, env=env, stdin=self.slave, stdout=self.slave, stderr=subprocess.PIPE, close_fds=True)
        self.addCleanup(self.stop_child)
        screen = self.frame()
        self.assertFalse(termios.tcgetattr(self.slave)[3] & termios.ICANON)
        return screen

    def stop_child(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.communicate(timeout=5)

    def resize(self, height, width):
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))

    def frame(self, key=b"", end=b"\x1b[J"):
        if key:
            os.write(self.master, key)
        buf = b""
        limit = time.monotonic() + 5
        while end not in buf and time.monotonic() < limit:
            if select.select([self.master], [], [], .2)[0]:
                buf += os.read(self.master, 16384)
            elif self.proc.poll() is not None:
                break
        self.assertIn(end, buf)
        return buf.decode("utf-8")

    def restored(self, key=b"q", code=0):
        last = self.frame(key, b"\x1b[?1049l")
        self.assertIn("\x1b[?25h", last)
        _, errors = self.proc.communicate(timeout=5)
        self.assertEqual(self.proc.returncode, code, errors)
        if code == 1:
            self.assertIn(b"mocked host fault", errors)
        self.assertEqual(termios.tcgetattr(self.slave), self.before)

    def test_english_default_and_immediate_switch(self):
        self.assertIn("Staff", self.start(fault="english"))
        self.assertIn("English", self.frame(b"S"))
        self.assertIn("简体中文", self.frame(b"L"))
        self.assertIn("语言已保存", self.frame(b"\r"))
        self.assertIn("当前员工", self.frame(b"S"))
        self.restored()

    def test_arrows_red_od_cancel_commit_defaults_and_exit(self):
        screen = self.start()
        self.assertIn("\x1b[31mO_Director\x1b[0m", screen)
        self.assertIn("o 切换OD", screen)
        self.assertIn("会话  b", self.frame(b"\x1b[B"))
        self.assertIn("[+3]", self.frame(b"\x1b[D"))
        self.assertIn("会话  b", self.frame(b"\x1b[C"))
        self.assertIn("会话  c", self.frame(b"\x1b[C"))
        self.assertIn("会话  b", self.frame(b"\x1b[A"))
        self.assertIn("OD 可跨项目管理和查询", self.frame(b"o"))
        self.assertIn("已取消", self.frame(b"\x1b"))
        self.assertIn("拟改为", self.frame(b"O"))
        self.assertIn("已核实 b od", self.frame(b"\r"))
        self.assertIn("会话  b", self.frame(b"R"))
        self.assertIn("所有客户端", self.frame(b"S"))
        self.assertIn("统一权限  关", self.frame(b" "))
        self.assertIn("Leader", self.frame(b"\t"))
        self.assertIn("已保存默认值", self.frame(b"\r"))
        self.restored()

    def test_no_color_and_paste_ignored(self):
        self.assertNotIn("\x1b[31m", self.start(no_color=True))
        self.assertNotIn("已核实", self.frame(b"\x1b[200~\t\rQ\x1b[201~"))
        self.resize(8, 30)
        self.assertIn("放大终端", self.frame())
        self.resize(25, 110)
        self.assertIn("O_Director", self.frame())
        self.restored()

    def test_replacement_must_be_selected_again(self):
        self.start(fault="replace")
        self.assertIn("拟改为", self.frame(b"\t"))
        self.assertIn("未提交", self.frame(b"\r"))
        self.assertIn("重新选择", self.frame(b"\t"))
        self.assertNotIn("已核实", self.frame(b"\r"))
        self.assertIn("会话  replacement", self.frame(b"\x1b[B"))
        self.restored()

    def test_signal_restores_tty(self):
        self.start()
        self.proc.send_signal(signal.SIGTERM)
        self.restored(b"", 128 + signal.SIGTERM)

    def test_callback_exception_restores_tty(self):
        self.start(fault="error")
        self.frame(b"\t")
        self.restored(b"\r", 1)

    def test_single_recovery_reconnect_and_back(self):
        self.assertIn("X 异常会话", self.start())
        text = self.frame(b"X")
        for field in ("Codex", "Claude", "Cursor", "Antigravity", "索引 树", "codex-A",
                      "exited", "精确续接", "重连原实例", "不可恢复", "历史已核实"):
            self.assertIn(field, text)
        self.assertIn("Y 确认", self.frame(b"\r"))
        self.assertIn("已取消", self.frame(b"\x1b"))
        self.assertIn("codex-B", self.frame(b"\x1b[B"))
        self.assertIn("重连原实例？", self.frame(b"\r"))
        self.assertIn("模拟处理 lost2 v8", self.frame(b"Y"))
        self.assertIn("重新选择", self.frame(b"R"))
        self.assertIn("当前员工", self.frame(b"x"))
        self.restored()

    def test_recovery_stale_selection(self):
        self.start(fault="stale")
        self.frame(b"x")
        self.frame(b"\r")
        self.assertIn("本次未恢复", self.frame(b"y"))
        self.assertIn("重新选择", self.frame(b"\r"))
        self.restored()

    def test_recovery_host_refusal(self):
        self.start(fault="busy")
        self.frame(b"x")
        self.frame(b"\r")
        self.assertIn("目标已占用", self.frame(b"Y"))
        self.assertIn("勿重复恢复", self.frame(b"\r"))
        self.restored()

    def test_codex_isolation_switch_defaults_only(self):
        self.start()
        self.assertNotIn("独立后台服务", self.frame(b"I"))
        text = self.frame(b"S")
        self.assertIn("Codex 独立后台服务  开", text)
        self.assertIn("新启动和恢复", text)
        self.assertIn("I 切换", text)
        self.assertIn("独立后台服务  关", self.frame(b"i"))
        self.assertIn("独立后台服务  开", self.frame(b"\x1b"))
        self.frame(b"I")
        self.assertIn("已保存默认值", self.frame(b"\r"))
        self.assertIn("独立后台服务  关", self.frame(b"R"))
        self.restored()


if __name__ == "__main__":
    if "--tty" in sys.argv:
        fake = Host(fault=sys.argv[-1])
        if fake.fault != "english":
            ui.preference(write="zh-CN")
        sys.exit(ui.run(fake.load, fake.change, fake.defaults, recovery=fake.recovery,
                        recover=fake.recover))
    unittest.main()
