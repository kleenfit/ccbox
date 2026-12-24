"""Owner TTY. All authority and compare-and-swap checks live in the host."""
from contextlib import contextmanager
import os
import re
import select
import signal
import sys
import termios
import time
import tty
import unicodedata

from lead_text import IMAGE_COMMAND, IMAGE_ID, IMAGE_REASON, message as translate, preference


ROLES = {"worker": "Worker", "leader": "Leader", "director": "Director", "od": "O_Director"}
NEXT = {"worker": "leader", "leader": "director", "director": "worker", "od": "worker"}
CLIENTS = {"claude": "Claude", "codex": "Codex", "antigravity": "Antigravity", "cursor": "Cursor"}
MIN_WIDTH, MIN_HEIGHT = 48, 14


def clean(value):
    # Directory names, status strings and callback errors must never drive the terminal.
    return "".join("?" if unicodedata.category(c).startswith("C") else c
                   for c in unicodedata.normalize("NFC", str(value)))


def cells(c):
    return 0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1


def clip(text, width, tail=False):
    if width <= 0:
        return ""
    if sum(map(cells, text)) <= width:
        return text
    room = width - 1  # Reserve the ellipsis before choosing the last glyph.
    kept = []
    for c in reversed(text) if tail else text:
        room -= cells(c)
        if room < 0:
            break
        kept.append(c)
    if tail:
        while kept and unicodedata.combining(kept[-1]):
            kept.pop()
        return "…" + "".join(reversed(kept))
    return "".join(kept) + "…"


def wrap(text, width):
    # Preserve complete evidence in the scrollable closeout detail.
    start = used = 0
    for n, c in enumerate(text):
        if used and used + cells(c) > width:
            yield text[start:n]
            start, used = n, 0
        used += cells(c)
    yield text[start:]


def column(value, width, tail=False):
    text = clip(clean(value), width, tail)
    return text + " " * (width - sum(map(cells, text)))


def tree(rows, folded):
    """Directory order within each manager. Never use the creator or sidebar parent."""
    children = {None: []}
    for sid, row in rows.items():
        parent = row["manager"]
        children.setdefault(parent if parent in rows else None, []).append(sid)
    for group in children.values():
        group.sort(key=lambda sid: (rows[sid]["project"].casefold(), sid))
    numbers, counts, visible = {}, {}, []

    def visit(parent, prefix, show):
        for n, sid in enumerate(children.get(parent, ()), 1):
            numbers[sid] = prefix + str(n)
            if show:
                visible.append(sid)
            visit(sid, numbers[sid] + ".", show and sid not in folded)
            counts[sid] = sum(1 + counts[k] for k in children.get(sid, ()))

    visit(None, "", True)
    if len(numbers) != len(rows):
        raise ValueError("管理关系成环，未显示不可靠的清单")
    return numbers, counts, visible


class Page:
    def t(self, english, chinese):
        return chinese if self.language == "zh-CN" else english

    def notice(self, value):
        return clean(translate(value, self.language))


class Recovery(Page):
    """On-demand snapshot. Never recover by position, directory or latest history."""
    MODES = {"resume": "精确续接", "reconnect": "重连原实例", "blocked": "不可恢复"}
    IMAGE_BLOCKED = ("镜像不符", "镜像未核实")

    def __init__(self, load, recover, language):
        self.language = language
        self.load, self.recover = load, recover
        self.selected = None
        self.refresh(first=True)

    def refresh(self, data=None, first=False):
        self.confirming = False
        data = self.load() if data is None else data
        rows = Screen.index(data)
        if not all(isinstance(sid, str) and sid for sid in rows):
            raise ValueError("无法核实异常会话编号")
        self.version, self.rows = data["version"], rows
        self.stale = False
        if first:
            self.selected = next(iter(rows), None)
        elif self.selected not in rows:
            self.selected = None

    def mode(self, row):
        action = row.get("action")
        if (not self.recover or not isinstance(action, str) or action not in self.MODES
                or row.get("status") in self.IMAGE_BLOCKED or (action == "resume" and not row.get("sessionId"))):
            return "blocked"
        return action

    def mode_label(self, row):
        action = self.mode(row)
        return self.t({"resume": "Resume ID", "reconnect": "Reconnect", "blocked": "Blocked"}[action],
                      self.MODES[action])

    def key(self, key):
        # Consume the confirmation even on error, refresh, or an unrelated key.
        confirm, self.confirming = self.confirming, False
        sid = self.selected
        if key in ("r", "R"):
            self.refresh()
            return self.t("Refreshed. Verify original session", "已刷新，请核对原会话")
        if key == "\x1b":
            return self.t("Canceled", "已取消")
        if key in ("up", "down") and self.rows:
            ids = list(self.rows)
            step = 1 if key == "down" else -1
            i = ids.index(sid) + step if sid else (0 if step > 0 else len(ids) - 1)
            self.selected = ids[max(0, min(i, len(ids)-1))]
        elif sid and key in ("\r", "\n"):
            if self.mode(self.rows[sid]) == "blocked":
                return self.t("Recovery blocked. Check reason", "不可恢复，请核对原因")
            self.confirming = True
        elif sid and confirm and key in ("y", "Y"):
            fresh = self.load()
            target = Screen.index(fresh).get(sid)
            if fresh["version"] != self.version or target != self.rows[sid]:
                self.refresh(fresh)
                return self.t("List changed. Not recovered. Check again", "清单已变化，本次未恢复。请重新核对")
            if self.mode(target) == "blocked":
                return self.t("Recovery blocked. Check reason", "不可恢复，请核对原因")
            # An error might mean a missing receipt. Discard the entire stale
            # view before invoking the host and require an explicit refresh.
            self.selected, self.rows = None, {}
            self.stale = True
            return self.notice(self.recover(sid, self.version))
        return ""

    def image_details(self, row, width):
        """Display host evidence verbatim or point to the full inventory. Never run it."""
        image, command = row.get("image"), row.get("recoveryCommand")
        blocked = row.get("status") in self.IMAGE_BLOCKED
        if not (image or command or blocked or row.get("historyVersion")):
            return []
        lines = []
        versions = []
        for label, value in ((self.t("Client", "客户端"), row.get("version")),
                             (self.t("History", "历史"), row.get("historyVersion"))):
            if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}(?:[-+][0-9A-Za-z.-]{1,32})?", value):
                versions.append(label + " " + value)
        note = "  ".join(versions)
        if note and sum(map(cells, note)) <= width:
            lines.append(note)
        match = IMAGE_COMMAND.fullmatch(command) if isinstance(command, str) else None
        # The UI never requests a one-off Codex override.
        if (match and match.groups() == (image, row["id"], None) and len(command) <= width
                and row.get("sessionId")
                and ((blocked and row.get("action") == "blocked") or self.mode(row) == "resume")):
            lines.append(command)
            return lines
        if isinstance(image, str) and IMAGE_ID.fullmatch(image):
            label = self.t("Image  ", "镜像  ") + image
            if sum(map(cells, label)) <= width:
                lines.append(label)
                if not (command or blocked):
                    return lines
        if image or command or blocked or (note and not lines):
            lines.append(self.t("Image details  ", "镜像详情  ") + "ccbox lead recovery --all")
        return lines

    def draw(self, line, width, height, message):
        ids = list(self.rows)
        i = ids.index(self.selected) if self.selected else 0
        details = self.image_details(self.rows[self.selected], width) if self.selected else []
        capacity = max(1, height - 11 - len(details))
        start = max(0, min(i - capacity // 2, len(ids) - capacity))
        count = self.t("Recheck", "待复核") if self.stale else self.t(str(len(ids)), f"{len(ids)} 条")
        line(self.t(f"ccbox lead  Recovery {count}   X Staff", f"ccbox lead  异常会话 {count}   X 返回当前员工"))
        line("  " + column(self.t("Client", "客户端"), 13) + column(self.t("State", "状态"), 12) + column(self.t("Mode", "模式"), 12) + self.t("Path", "目录"))
        for sid in ids[start:start + capacity]:
            row = self.rows[sid]
            prefix = "> " if self.selected == sid else "  "
            line(prefix + column(CLIENTS.get(row["agent"], row["agent"]), 13) +
                 column(self.notice(row["status"]), 12) + column(self.mode_label(row), 12) +
                 clip(clean(row["project"]), width-39, True))
        if self.selected:
            row = self.rows[self.selected]
            role = ROLES.get(row["role"], self.t("Unknown", "未知"))
            line(self.t("SID   ", "记录  ") + clean(self.selected))
            line(self.t("Session  ", "原会话  ") + clean(row.get("sessionId") or self.t("Unverified", "未核实")))
            line(self.t("Path  ", "目录  ") + clip(clean(row["project"]), width-6, True))
            line(self.t("Prior role  ", "原职级  ") + role + self.t("   State  ", "   状态  ") + self.notice(row["status"]))
            reason = self.t("Why  ", "原因  ") + self.notice(row["reason"])
            if row["reason"] == IMAGE_REASON and sum(map(cells, reason)) > width:
                reason = self.t("Check image and volume first. One use only", "先核对原镜像与配置卷兼容性，仅本次使用")
            line(reason)
            for detail in details:
                line(detail)
        elif ids:
            line(self.t("Record changed. Use ↑ ↓ to select again", "原记录已变化，请用 ↑ ↓ 重新选择"))
        else:
            line(self.t("R to recheck. Do not repeat recovery", "请按 R 复核清单，勿重复恢复") if self.stale else self.t("No interrupted sessions", "没有异常会话"))
        if self.confirming:
            mode = self.mode_label(row)
            line(self.t(f"{mode} selected? Y yes  Esc cancel", f"仅对选中会话{mode}？ Y 确认  Esc 取消"))
        elif message:
            if "sha256:" in message and sum(map(cells, message)) > width:
                message = self.t("Check image  ", "请核对镜像  ") + "ccbox lead recovery --all"
            line(message)
        return [self.t("↑↓ select one  Enter check  R refresh", "↑↓ 选择单个会话  Enter 核对  R 刷新"), self.t("X Staff  Q quit", "X 返回当前员工  Q 退出")]


class Closeout(Page):
    """Two depths of read-only evidence. No command or confirmation callback."""
    def __init__(self, query, language):
        self.language = language
        self.query, self.sid, self.index, self.scroll = query, None, 0, 0
        self.page = query()
        self.history = False

    def rows(self):
        return self.page.get("normalExits", []) if self.history and not self.sid else self.page["sessions"]

    def key(self, key):
        rows = self.rows()
        if not self.sid and key in ("h", "H"):
            self.history = not self.history
            self.index = self.scroll = 0
            return
        if key in ("r", "R", "\x1b", "left"):
            if key in ("\x1b", "left"):
                self.sid = None
            self.page = self.query(self.sid)
            self.index = self.scroll = 0
        elif key in ("up","down"):
            step = 1 if key == "down" else -1
            if self.sid:
                self.scroll = max(0, self.scroll + step)
            else:
                self.index = max(0, min(len(rows)-1, self.index + step))
        elif rows and not self.sid and key in ("\r", "\n", "right"):
            sid = rows[self.index]["id"]
            self.page = self.query(sid)
            self.sid = sid
            self.scroll = 0

    def draw(self, line, width, height):
        rows = self.rows()
        capacity = max(1, height-6)
        section = self.t("Details", "会话详情") if self.sid else (self.t("Normal exits", "正常退出记录") if self.history else self.t("Pending", "待核项"))
        line(self.t("Closeout · read-only  ", "ccbox lead  收尾核对 · 只读  ") + section + self.t("  C Staff", "  C 返回员工"))
        line(self.notice(self.page["unknown"][0]) if self.page["unknown"] else
             self.t("Registry only. Check employees first", "仅覆盖宿主登记，先叶子后主管"))
        if not self.sid:
            start = max(0, min(self.index-capacity//2, len(rows)-capacity))
            for i, row in enumerate(rows[start:start+capacity], start):
                reason = self.t("Original container exited normally", "原容器正常退出") if self.history else next(iter(row["blockers"] + row["unknown"]), row["status"])
                line(("> " if i == self.index else "  ") + clean(row["id"]) + "  " + self.notice(reason))
            if not rows:
                line(self.t("No verified normal exits of solo Workers", "无可确认的独立 Worker 正常退出记录") if self.history else self.t("No open records. Other resources unknown", "未见待核登记，未登记资源状态未知"))
        elif rows:
            row = rows[0]
            line("SID  " + clean(self.sid))
            body = [row["role"]+"  "+row["status"]+self.t("  Manager ", "  直属 ")+str(row["manager"] or self.t("None", "无")),
                    self.t("Checked ", "核对时间 ")+time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["evidenceAt"]))]
            if row.get("disposition") == "normal_exit":
                body.append(self.t("Independent Worker exited 0. Keep record. No automatic recovery or cleanup", "独立 Worker 原容器正常退出，退出码 0。保留原登记，不自动恢复或回收"))
            body.extend(self.notice(v) for v in row["blockers"] + row["unknown"])
            body.extend(k+"  "+str(v) for k,v in row["task"].items())
            if row.get("reviewDecision"):
                labels = {"approved":self.t("Approved","已批准"), "returned":self.t("Returned","已退回"),
                          "pending":self.t("Pending","待审核")}
                body.append(self.t("Dispatch review  ", "本次派发历史审核  ") + labels.get(row["reviewDecision"], self.t("Unknown", "未知")))
            for k,v in (row.get("native") or {}).items():
                body.append(k+"  "+str(v))
            for k,v in row.get("resources",{}).items():
                if k != "unknown":
                    body.append(k+"  "+v["state"]+"  "+self.notice(v.get("note",v.get("evidence",""))))
            for item in self.page["relations"]:
                body.append(item["state"]+"  "+item["id"]+self.t("  via ", "  经 ")+item["via"])
            for action in row["actions"]:
                body.append(action["actor"]+"  "+action["action"]+"  "+self.notice(action.get("condition","")))
            body = [part for item in body for part in wrap(clean(item), width)]
            self.scroll = min(self.scroll, max(0,len(body)-capacity))
            for text in body[self.scroll:self.scroll+capacity]:
                line(clean(text))
        switch = "" if self.sid else (self.t("H Pending  ", "H 待核项  ") if self.history else
                    self.t("H Exits ", "H 正常退出 ") + str(len(self.page.get("normalExits", []))) + "  ")
        return [self.t("↑↓ select/scroll  Enter details  Esc back", "↑↓ 选择或滚动  Enter 查单人  Esc 返回清单"),
                switch + self.t("R refresh  C staff  Q quit", "R 刷新  C 当前员工  Q 退出")]


class Screen(Page):
    SOURCES = {
        "managed": ("Managed", "受管"), "disconnected": ("Check", "疑断链"),
        "closing": ("Closing", "关闭中"), "unknown": ("Unknown", "未知"),
    }

    def origin(self, row):
        return self.t(*self.SOURCES[row["source"]])

    def readonly_note(self, row):
        notes = {
            "disconnected": ("Possible disconnect · read-only · C to check", "疑似断链 · 只读 · 按 C 复核"),
            "closing": ("Closing · read-only", "关闭中 · 只读"),
        }
        return self.t(*notes.get(row.get("source"), ("Unverified · read-only", "未核实 · 只读")))

    def summary(self):
        """Redirected output uses the same order as the legacy numeric command."""
        for number, row in enumerate(self.rows.values(), 1):
            role = self.readonly_note(row) if row["readOnly"] else ROLES[row["role"]]
            yield clean(f'{number:2d}  {role}  {CLIENTS[row["agent"]]}  {row["id"]}  {row["project"]}')

    def __init__(self, load, change, defaults, closeout=None, *, recovery=None, recover=None,
                 language=None):
        if language is None:
            language = preference()
        self.language = language if language in ("en", "zh-CN") else "en"
        self.closeout, self.closing = closeout, None
        self.load, self.change, self.defaults = load, change, defaults
        self.recovery, self.recover = recovery, recover
        self.interrupted = None
        self.settings = False
        self.client = 0
        self.folded = set()
        self.selected = None
        self.message = ""
        self.refresh(first=True)

    @staticmethod
    def index(data):
        rows = {s["id"]: dict(s) for s in data["sessions"]}
        if len(rows) != len(data["sessions"]):
            raise ValueError("会话身份重复，无法安全选择")
        return rows

    def refresh(self, data=None, first=False):
        data = self.load() if data is None else data
        rows = self.index(data)
        self.folded.intersection_update(rows)
        numbers, counts, visible = tree(rows, self.folded)
        if first:
            self.selected = visible[0] if visible else None
        elif self.selected and self.selected not in rows:
            self.selected = None
        elif self.selected and self.selected not in visible:
            # A transfer may have moved the selected session beneath a closed node.
            parent = rows[self.selected]["manager"]
            while parent in rows:
                self.folded.discard(parent)
                parent = rows[parent]["manager"]
            numbers, counts, visible = tree(rows, self.folded)
        self.numbers, self.counts, self.visible = numbers, counts, visible
        self.rows, self.version = rows, data["version"]
        self.native_unknown = data.get("nativeUnknown", False)
        self.saved = dict(data["defaults"])
        self.cancel()

    def cancel(self):
        self.proposed = None
        self.choice = self.language
        self.options = self.saved.copy()

    def field(self):
        return "all" if self.options["unified"] else list(CLIENTS)[self.client]

    def dirty(self):
        return self.choice != self.language or self.options != self.saved or self.proposed is not None

    def move(self, key):
        if self.settings:
            if not self.options["unified"] and key in ("up", "down"):
                self.client = max(0, min(len(CLIENTS)-1, self.client + (1 if key == "down" else -1)))
            return
        if not self.visible:
            return
        if self.proposed:
            self.message = self.t("Enter to confirm or Esc to cancel first", "请先按 Enter 确认或 Esc 取消")
            return
        sid = self.selected
        if not sid:
            self.selected = self.visible[-1 if key == "up" else 0]
            return
        i = self.visible.index(sid)
        descendants = self.counts[sid]
        if key == "left":
            if descendants and sid not in self.folded:
                self.folded.add(sid)
            elif self.rows[sid]["manager"] in self.rows:
                self.selected = self.rows[sid]["manager"]
        elif key == "right" and descendants:
            if sid in self.folded:
                self.folded.remove(sid)
            else:
                self.selected = self.visible[i+1]
        elif key in ("up", "down"):
            offset = 1 if key == "down" else -1
            self.selected = self.visible[max(0, min(len(self.visible)-1, i+offset))]
        self.numbers, self.counts, self.visible = tree(self.rows, self.folded)

    def confirm(self):
        if not self.dirty():
            return
        if not self.settings and self.rows[self.selected].get("readOnly"):
            self.cancel()
            self.message = self.readonly_note(self.rows[self.selected])
            return
        if self.choice != self.language:
            self.language = preference(write=self.choice)
            self.message = self.t("Language saved", "语言已保存")
            return
        fresh = self.load()
        target = self.index(fresh).get(self.selected)
        if (fresh["version"] != self.version or
                (self.settings and fresh["defaults"] != self.saved) or
                (not self.settings and target != self.rows[self.selected])):
            self.refresh(fresh)
            self.message = self.t("List changed. Not saved. Select again", "清单已变化，本次未提交。请重新选择并确认")
            return
        if self.settings:
            result = self.defaults(self.options.copy(), self.version)
        else:
            result = self.change(self.selected, self.proposed, self.version)
        self.cancel()
        self.refresh()
        row = self.rows.get(self.selected, {})
        if not self.settings and row.get("pending"):
            self.message = self.t("Handover · ", "待交接 · ") + self.notice(row["pending"])
        else:
            self.message = self.notice(result) if isinstance(result, str) and result else self.t("Refreshed. Check the current record", "已刷新，见当前记录")

    def key(self, key):
        self.message = ""
        if key in ("q", "Q", "\x03", "\x04"):
            return False
        if key in ("c","C") and self.closeout and not self.settings and not self.interrupted:
            if self.closing:
                self.closing = None
                self.refresh()
            elif self.dirty():
                self.message = self.t("Confirm or cancel changes first", "请先确认或取消修改")
            else:
                self.closing = Closeout(self.closeout, self.language)
            return True
        if self.closing:
            self.closing.key(key)
            return True
        if key in ("x", "X") and self.recovery and not self.settings:
            if self.interrupted:
                self.interrupted = None
                self.refresh()
            elif self.dirty():
                self.message = self.t("Enter to confirm or Esc to cancel first", "请先按 Enter 确认或 Esc 取消")
            else:
                self.interrupted = Recovery(self.recovery, self.recover, self.language)
            return True
        if self.interrupted:
            self.message = self.interrupted.key(key)
            return True
        if key in ("up", "down", "left", "right"):
            self.move(key)
        elif key in ("s", "S"):
            if self.dirty():
                self.message = self.t("Enter to confirm or Esc to cancel first", "请先按 Enter 确认或 Esc 取消")
            else:
                self.settings = not self.settings
        elif key in ("r", "R"):
            self.refresh()
            self.message = self.t("Refreshed. Unsaved changes canceled", "已刷新，未提交的修改已取消")
        elif key == "\x1b":
            self.cancel()
            self.message = self.t("Canceled", "已取消")
        elif key in ("l", "L") and self.settings:
            if self.options != self.saved:
                self.message = self.t("Save or cancel role settings first", "请先保存或取消权限设置")
            else:
                self.choice = "zh-CN" if self.choice == "en" else "en"
        elif self.choice != self.language and key not in ("\r", "\n"):
            self.message = self.t("Enter saves language. Esc cancels", "Enter 保存语言，Esc 取消")
        elif key == " " and self.settings:
            self.options["unified"] = not self.options["unified"]
        elif key in ("i", "I") and self.settings:
            enabled = not self.options.get("codexIsolation", True)
            if enabled and "codexIsolation" not in self.saved:
                self.options.pop("codexIsolation")  # unchanged legacy snapshot
            else:
                self.options["codexIsolation"] = enabled
        elif key in ("\r", "\n"):
            self.confirm()
        elif key in ("o", "O", "\t") and (self.settings or self.selected):
            if self.settings:
                role = self.options[self.field()]
            elif self.rows[self.selected].get("readOnly"):
                self.message = self.readonly_note(self.rows[self.selected])
                return True
            else:
                role = self.proposed or self.rows[self.selected]["role"]
            if key == "\t":
                role = NEXT[role]
            elif role in ("director", "od"):
                role = "director" if role == "od" else "od"
            else:
                self.message = self.t("Only Directors can switch OD access", "只有 Director 可切换 OD 权限")
                return True
            if self.settings:
                self.options[self.field()] = role
            else:
                self.proposed = role if role != self.rows[self.selected]["role"] else None
        return True

    def draw(self, width, height, color):
        # Never print in the last column. A wrap would shift the highlighted row.
        width = max(1, width - 1)
        compact = width < 66
        lines = []

        def line(text="", od_at=None):
            text = clip(text, width)
            if color and od_at is not None and text.startswith("O_Director", od_at):
                text = text[:od_at] + "\033[31mO_Director\033[0m" + text[od_at+10:]
            lines.append(text)

        if self.closing:
            hints = self.closing.draw(line, width, height)
            if self.message:
                hints[0] = self.message
        elif self.interrupted:
            hints = self.interrupted.draw(line, width, height, self.message)
        elif self.settings:
            line(self.t("ccbox lead  2 / 2  Settings  S Staff", "ccbox lead  2 / 2  默认启动权限  S 当前员工"))
            names = {"en": "English", "zh-CN": "简体中文"}
            other = "en" if self.choice == "zh-CN" else "zh-CN"
            line(self.t("Language  ", "语言  ") + names[self.choice] + "    L → " + names[other])
            line(self.t("Manual roles only. Dispatch uses Worker", "默认职级只影响手动启动。委派默认 Worker。"))
            on, off = self.t("On", "开"), self.t("Off", "关")
            line(self.t("Shared role  ", "统一权限  ") + (on if self.options["unified"] else off) +
                 self.t("    Space toggle", "    空格切换"))
            for field, title in {"all": self.t("All clients", "所有客户端"), **CLIENTS}.items():
                active = (field == "all") == self.options["unified"]
                prefix = ("> " if field == self.field() else "  ") + column(title, 14)
                role = self.options[field]
                line(prefix + ROLES[role] + ("" if active else self.t("  (saved, inactive)", "  （已保留，未启用）")),
                     len(prefix) if role == "od" else None)
            isolation = self.options.get("codexIsolation", True)
            line(self.t("Codex isolation  ", "Codex 独立后台服务  ") + (on if isolation else off) +
                 self.t("    I toggle", "    I 切换"))
            if height > 14:
                line(self.t("New and resumed Codex only. Existing sessions stay unchanged",
                                "只影响 Codex 新启动和恢复，现有会话不变。"))
            next_role = self.options[self.field()]
        else:
            extra = (self.t(" C Check" if compact else "  C Closeout", "  C 收尾") if self.closeout else "")
            if self.recovery:
                extra += self.t(" X Lost" if compact else "  X Recovery", "  X 异常会话")
            title = "ccbox lead" if compact else "ccbox lead  1 / 2"
            settings = self.t("S Set", "S 默认") if compact else self.t("S Settings", "S 启动权限")
            label = self.t("Staff", "当前员工")
            line(f"{title}  {label} {len(self.rows)}  {settings}" + extra)
            if self.native_unknown:
                line(self.t("Unknown rows are read-only · R refresh", "未知员工只读 · 按 R 刷新"))
            w = min(16, max((len(v) for v in self.numbers.values()), default=1) + 1)
            rw, aw, sw = (11, 12, 8) if compact else (12, 13, 10)
            line("    " + column(self.t("No.", "序号"), max(4, w)) + column(self.t("Role", "职级"), rw) +
                 column(self.t("Client", "客户端"), aw) + column(self.t("State", "状态"), sw) + (self.t("Path", "目录") if compact else self.t("Directory", "工作目录")))
            capacity = max(1, height - 10 - int(self.native_unknown))
            i = self.visible.index(self.selected) if self.selected else 0
            start = max(0, min(i - capacity // 2, len(self.visible) - capacity))
            for sid in self.visible[start:start + capacity]:
                row = self.rows[sid]
                count = self.counts[sid]
                closed = count and sid in self.folded
                node = "+ " if closed else "- " if count else "  "
                prefix = ("> " if sid == self.selected else "  ") + node
                prefix += column(self.numbers[sid], max(4, w))
                agent, role = row["agent"], row["role"]
                state = self.t("Pending", "待交接") if row.get("pending") else row["status"]
                if row.get("source") and (row.get("readOnly") or not row.get("pending")):
                    state = self.origin(row)
                rank = ROLES[role]
                head = prefix + column(rank, rw) + column(CLIENTS.get(agent, agent), aw)
                head += column(state, sw) + (f"[+{count}] " if closed else "")
                line(head + clip(clean(row["project"]), width - sum(map(cells, head)), True),
                     len(prefix) if role == "od" else None)
            next_role = self.proposed
            if self.selected:
                row = self.rows[self.selected]
                manager = row["manager"]
                if manager in self.rows:
                    who = "#" + self.numbers[manager] + " " + clean(manager)
                elif manager:
                    who = self.t("Outside staff list  ", "不在员工清单内  ") + clean(manager)
                else:
                    who = self.t("Independent", "独立") if row["role"] in ("director", "od") else self.t("Unassigned", "待指定")
                    if (manager is None and row["role"] == "worker" and row.get("native") is False
                            and not any(row.get(k) for k in ("creator", "job", "pending"))):
                        who = self.t("Independent Worker", "独立 Worker")
                line(self.t("Session  ", "会话  ") + clean(row["id"]) + "  ·  " + self.notice(row["status"]))
                line(self.readonly_note(row) if row.get("readOnly") else self.t("Manager  ", "直属  ") + who)
                line(self.t("Path  ", "目录  ") + clip(clean(row["project"]), width-6, True))
                if row.get("pending"):
                    line(self.t("Handover  ", "待交接  ") + self.notice(row["pending"]))
                if self.proposed:
                    label = self.t("Proposed  ", "拟改为  ")
                    line(label + ROLES[self.proposed], len(label) if self.proposed == "od" else None)
            else:
                line(self.t("Session changed. Use ↑ ↓ to select again", "会话已变化，请用 ↑ ↓ 重新选择") if self.rows else self.t("No staff registered", "当前没有员工"))
        if not self.interrupted and not self.closing:
            if self.message:
                line(self.message)
            elif self.choice != self.language:
                line(self.t("Enter save language   Esc cancel", "Enter 保存语言   Esc 取消"))
            elif self.dirty() and (next_role == "od" or self.settings and any(
                    role == "od" and role != self.saved[key] for key, role in self.options.items())):
                line(self.t("OD spans projects. No undo on demotion", "OD 可跨项目管理和查询，降级无法撤销已发操作"))
            elif self.dirty():
                line(self.t("Unsaved    Enter confirm    Esc cancel", "尚未提交    Enter 确认    Esc 取消"))
            hints = [(self.t("↑↓client Space all", "↑↓客户端 空格统一") if self.settings else
                      self.t("↑↓select ←→tree", "↑↓选人 ←→层级")) +
                     self.t(" Tab role  o toggle OD", " Tab职级  o 切换OD"),
                     self.t("Enter save Esc cancel R refresh S page Q quit",
                            "Enter 确认  Esc 取消  R 刷新  S 切页  Q 退出")]
            if not self.settings and self.rows.get(self.selected, {}).get("readOnly"):
                hints = [self.t("↑↓ select   Read-only   R refresh", "↑↓ 选择  只读  R 刷新"),
                         self.t("S settings  C closeout  X recovery  Q quit", "S 设置  C 收尾  X 异常会话  Q 退出")]
        if width + 1 < MIN_WIDTH or height < MIN_HEIGHT or len(lines) + 2 > height:
            lines = [lines[0], self.t("Enlarge the terminal to continue", "请放大终端后操作"), self.t("Q quit", "Q 退出")]
        else:
            for hint in hints:
                line(hint)
        return "\033[H" + "\033[K\r\n".join(lines[:height]) + "\033[J"


@contextmanager
def terminal(fd, out):
    saved = termios.tcgetattr(fd)
    handlers = {}

    def stop(signum, frame):
        raise SystemExit(128 + signum)

    try:
        for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGQUIT):
            handlers[sig] = signal.signal(sig, stop)
        tty.setraw(fd, termios.TCSANOW)
        os.write(out, b"\033[?1049h\033[?25l\033[?2004h")
        yield
    finally:
        try:
            # Do not replay buffered UI keys to the Owner's shell. On macOS
            # TCSANOW would also leave PENDIN set on return to canonical mode.
            termios.tcsetattr(fd, termios.TCSAFLUSH, saved)
            os.write(out, b"\033[0m\033[?2004l\033[?25h\033[?1049l")
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)


def readkey(fd):
    data = os.read(fd, 1)
    if not data:
        return "q"
    if data == b"\x1b" and select.select([fd], [], [], .06)[0]:
        data = os.read(fd, 1)
        if data not in (b"[", b"O"):
            return "\x1b"
        seq = b""
        while len(seq) < 32 and select.select([fd], [], [], .06)[0]:
            c = os.read(fd, 1)
            if not c:
                return "q"
            seq += c
            if b"@" <= c <= b"~":
                break
        if seq == b"200~":
            # Ignore bracketed paste. A copied command must not edit permissions.
            end = b""
            while not end.endswith(b"\x1b[201~"):
                c = os.read(fd, 1)
                if not c or c == b"\x03":
                    return "q"
                end = end[-5:] + c
        return {b"A": "up", b"B": "down", b"C": "right", b"D": "left"}.get(seq, "")
    return data.decode("ascii", "ignore")


def run(load, change, defaults, closeout=None, *, recovery=None, recover=None):
    fd, out = sys.stdin.fileno(), sys.stdout.fileno()
    if not os.isatty(fd) or not os.isatty(out):
        raise ValueError("交互式职级管理需要终端")
    screen = Screen(load, change, defaults, closeout, recovery=recovery, recover=recover)
    color = "NO_COLOR" not in os.environ and os.environ.get("TERM", "") not in ("", "dumb")
    with terminal(fd, out):
        previous = None
        while True:
            size = os.get_terminal_size(out)
            if size != previous:
                os.write(out, screen.draw(size.columns or 80, size.lines or 24, color).encode("utf-8"))
                previous = size
            if not select.select([fd], [], [], .25)[0]:
                continue
            key = readkey(fd)
            if (size.columns or 80) < MIN_WIDTH or (size.lines or 24) < MIN_HEIGHT:
                if key in ("q", "Q", "\x03", "\x04"):
                    break
                continue
            try:
                if not screen.key(key):
                    break
            except ValueError as exc:
                screen.cancel()
                screen.message = screen.notice(exc)
            previous = None
    return 0
