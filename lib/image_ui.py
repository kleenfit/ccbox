"""Interactive image selection. No Docker, profile or registry mutations here."""
import os
import select
import sys

from lead_ui import clean, clip, readkey, terminal

NAMES = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity", "cursor": "Cursor"}


class Picker:
    def __init__(self, rows, cached, rollback):
        self.rows = rows
        self.cached = cached
        self.rollback = rollback
        self.available = [k for k, (_, _, status) in rows.items() if status == "可升级"]
        self.selected = set(self.available)
        self.index = 0

    def press(self, key):
        if key in ("q", "Q", "\x03", "\x04", "\x1b"):
            return "cancel"
        if key.lower() == "r" and self.rollback:
            return "rollback"
        if not self.available:
            return None
        if key in ("up", "k", "down", "j"):
            step = -1 if key in ("up", "k") else 1
            self.index = (self.index + step) % len(self.available)
        elif key == " ":
            self.selected.symmetric_difference_update([self.available[self.index]])
        elif key.lower() == "a":
            self.selected = set() if len(self.selected) == len(self.available) else set(self.available)
        elif key in ("\r", "\n") and self.selected:
            return "apply"
        return None

    def draw(self, width, height, tag, impact, color):
        width = max(1, width - 1)
        focus = self.available[self.index] if self.available else None
        def line(s, style=""):
            text = clip(clean(s), width)
            return "\033[" + style + "m" + text + "\033[0m" if color and style else text
        lines = [line("  ccbox  /  更新客户端     " + tag, "1;36"), ""]
        wide = width >= 75
        if wide:
            lines.append(line("       客户端           当前版本               目标版本                状态", "2"))
        for k, (old, target, status) in self.rows.items():
            active = k == focus
            box = "[x]" if k in self.selected else "[ ]" if k in self.available else " - "
            prefix = ("› " if active else "  ") + box + "  " + NAMES[k].ljust(14)
            if wide:
                text = prefix + clip(old, 21).ljust(21) + "→  " + clip(target, 21).ljust(21) + status
            else:
                text = prefix + (old + " → " + target if k in self.available else old + "  " + status)
            lines.append(line(text, "1;7" if active else "32" if k in self.selected else "2"))
        if self.selected:
            action = "复用已验证候选，直接启用" if frozenset(self.selected) in self.cached else "构建、校验并自动启用"
            summary = "  已选 %d 项  ·  %s" % (len(self.selected), action)
        else:
            summary = "  尚未选择客户端" if self.available else "  没有可直接升级的项目"
        lines += ["", line(summary, "1;32"), line("  " + impact), line("  保留旧会话和回退点，不打开登录卷。", "2"),
                  "", line("  ↑↓ 移动   空格 勾选   A 全选/清空", "36"),
                  line("  Enter 更新并启用   " + ("R 回退   " if self.rollback else "") + "Esc 退出", "1;36")]
        if width < 47 or height < len(lines):
            lines = [line("请放大终端至至少 48 × 14，或按 Esc 退出")]
        return "\033[H" + "\033[K\r\n".join(lines) + "\033[J"


def choose(rows, cached, rollback, tag, impact):
    screen = Picker(rows, cached, rollback)
    fd, out = sys.stdin.fileno(), sys.stdout.fileno()
    color = "NO_COLOR" not in os.environ and os.getenv("TERM") != "dumb"
    previous = None
    with terminal(fd, out):
        while True:
            size = os.get_terminal_size(out)
            width, height = size.columns or 80, size.lines or 24
            if previous != size:
                os.write(out, screen.draw(width, height, tag, impact, color).encode("utf-8"))
                previous = size
            if not select.select([fd], [], [], .25)[0]:
                continue
            key = readkey(fd)
            if (width < 48 or height < 14) and key not in ("q", "Q", "\x03", "\x04", "\x1b"):
                continue
            action = screen.press(key)
            if action:
                return action, tuple(k for k in rows if k in screen.selected)
            previous = None
