"""Same-tree terminal evidence for a fresh worker and its original resource.

1.4.313 binds configured/setup tabs at launch and newly created panes to
the resource origin. It does not enumerate all such bindings. A pre-existing
pane is an exception only with the same physical endpoint *and* a fresh
creation receipt. Nothing here grants control of another terminal.
"""
import hashlib
import json
from pathlib import Path
import subprocess

from worktree_host import Refused, clean, decode, read, require, selector, token

ERRORS = (Refused, OSError, KeyError, TypeError, ValueError, AttributeError, subprocess.SubprocessError)
REASONS = {
    "inventory": ("incomplete local inventory", "本机终端清单不完整"),
    "identity": ("unverified terminal identity", "终端实例未核实"),
    "binding": ("cannot exclude a linked terminal", "无法排除连带关闭"),
    "changed": ("terminal or pane changed", "终端实例或窗格已变"),
    "bound": ("additional bound terminal", "存在额外关联终端"),
    "agent": ("agent terminal occupied", "已有 Agent 终端占用"),
}
STEPS = {
    "start": ("Start not sent. Check with the owner or choose another tree.",
              "派工未发出。请联系终端使用者核实，或另选工作树。"),
    "stop": ("Stop/release not sent. Check with the owner or wait for normal exit.",
             "停止或释放未发出。请联系终端使用者核实，或等其正常退出。"),
    "pending": ("Original request may have executed. Use team stop-check. Do not resend.",
                "原请求可能已执行，待复核。只用 team stop-check 核对，禁止重发。"),
    "supplement": ("Stop confirmed. Follow-up release not sent. Use team stop-check. Do not resend.",
                   "停止已确认，附加释放未发出。原请求待复核，请用 team stop-check，禁止重发。"),
    "view": ("Check with the owner. Preserve the terminal.", "请联系使用者核实，保留终端。"),
}


class Blocked(Refused):
    """Safe, scoped reason for the caller and the request review."""


def block(phase, reason, handle=None):
    # No free-form title, command, output, path or handle from another tree.
    try:
        term = token(handle)
        require(term.startswith("term_"))
    except Refused:
        term = "?"
    en, zh = REASONS[reason]
    next_en, next_zh = STEPS[phase]
    raise Blocked(f"Terminal {term} - {en}. {next_en}\n终端 {term} - {zh}。{next_zh}")


def tree_of(row):
    return dict(id=row["tree"], path=row["project"], instanceId=row["worktree"])


def local(item, tree):
    return (item["executionHostId"] == "local" and item["worktreeId"] == tree["id"]
            and item["worktreePath"] == tree["path"])


def inventory(host, tree, phase):
    try:
        data = host.call("terminal", "list", "--worktree", selector(tree), "--limit", "10000")
        items, scope = data["terminals"], data["hostScope"]
        require(isinstance(items, list) and data["truncated"] is False
                and type(data["totalCount"]) is int and data["totalCount"] == len(items)
                and scope["hostIds"] == ["local"] and scope["omittedHostIds"] == [])
    except ERRORS:
        block(phase, "inventory")
    seen, instances, panes = set(), set(), set()
    for item in items:
        term = None
        try:
            require(local(item, tree))
            term = token(item["handle"])
            require(term not in seen and item["orphaned"] is False)
            seen.add(term)
            if item.get("ptyId") and item.get("incarnationId"):
                instance = clean(item["ptyId"]), token(item["incarnationId"])
                require(instance not in instances)
                instances.add(instance)
            # Orca can resolve the same leaf after it moves between tabs.
            if item.get("leafId"):
                pane = clean(item["leafId"])
                require(pane not in panes)
                panes.add(pane)
        except ERRORS:
            block(phase, "identity", term)
    return items


def exited(item):
    return (item.get("verdict") == "exited" and item.get("connected") is False
            and item.get("writable") is False)


def display_only(item):
    return exited(item) and item.get("ptyId", False) is None and item.get("incarnationId", False) is None


def fingerprint(host, tree, item, phase):
    """Only a positive list + show match can identify an independent live pane."""
    term = item["handle"]

    def fields(t):
        require(local(t, tree) and t["handle"] == term and term.startswith("term_")
                and t["orphaned"] is False and t["connected"] is True and t["writable"] is True
                and t.get("verdict", "live") == "live" and t.get("agentIdentity") is None)
        return [host.runtime, tree["id"], tree["instanceId"], term, clean(t["tabId"]),
                clean(t["leafId"]), clean(t["ptyId"]), token(t["incarnationId"])]

    try:
        exact = fields(item)
        require(exact == fields(host.call("terminal", "show", "--terminal", term)["terminal"]))
    except ERRORS:
        block(phase, "identity", term)
    return hashlib.sha256(json.dumps(exact).encode()).hexdigest()


def compare(s, host, tree, items, phase, *, target=None, live=True, settlement=False, pins=None):
    """Registered endpoints use their own identity. Other live panes need origin evidence."""
    known, conflicts = {}, set()
    handles = {item["handle"] for item in items}
    for row in s["sessions"].values():
        if row["runtime"] != host.runtime or row["term"] not in handles:
            continue
        if (row["status"] == "active" or (not live and row is target)
                or (settlement and row["status"] in ("lost", "closed") and row.get("departure"))):
            if (row["tree"] == tree["id"] and row["project"] == tree["path"]
                    and row.get("worktree") == tree["instanceId"]):
                known.setdefault(row["term"], []).append(row)
            else:
                conflicts.add(row["term"])
    alive, peers = set(), {}
    for item in items:
        term = item["handle"]
        rows = known.get(term, [])
        if display_only(item):
            continue  # never proves a particular worker exited
        if term in conflicts:
            block(phase, "changed", term)
        if not rows or (pins and term in pins):
            if len(peers) >= 32 or (phase != "start" and term not in (pins or {})):
                block(phase, "binding", term)
            peers[term] = fingerprint(host, tree, item, phase)
            if phase != "start" and peers[term] != pins[term]:
                block(phase, "changed", term)
            if not rows:
                continue
        try:
            require(len(rows) == 1 and clean(item["ptyId"]) + ":" + token(item["incarnationId"])
                    == rows[0]["instance"])
            if exited(item):
                continue
            if target is not None and term == target["term"] and not live:
                import org_resources
                require(item["connected"] is False and item.get("writable") is False
                        and org_resources._terminal(host, target)["state"] == "exited")
                continue
            require(item["connected"] is True and item.get("verdict", "live") == "live")
        except ERRORS:
            block(phase, "changed", term)
        alive.add(term)
    if live and target is not None and target["term"] not in alive:
        block(phase, "identity", target["term"])
    if peers:
        for item in items:
            if not display_only(item) and not item.get("leafId"):
                block(phase, "identity", item["handle"])
        # An individual show can race a replacement or an additional arrival.
        # Compare only endpoint facts, never changing previews or titles.
        def endpoints(rows):
            keys = ("ptyId", "incarnationId", "tabId", "leafId", "verdict", "connected",
                    "writable", "agentIdentity")
            return {r["handle"]: tuple(r.get(k) for k in keys) for r in rows}
        before, after = endpoints(items), endpoints(inventory(host, tree, phase))
        for term in before.keys() | after.keys():
            if before.get(term) != after.get(term):
                block(phase, "changed", term)
    return peers


def prepare(s, actor, host, tree, items, *, current=False, retry=False):
    peers = compare(s, host, tree, items, "start", target=actor if current else None)
    if peers:
        # A retry may also touch the predecessor's setup tabs.
        if retry or actor.get("launchPeers"):
            block("start", "binding", next(iter(peers)))
        actor["launchPeers"] = dict(tree=tree["id"], worktree=tree["instanceId"], peers=peers)


def finish(actor, rc):
    pending = actor.pop("launchPeers", None)
    if not pending or rc:
        return
    # Seal only with this bridge's own unmodified, non-replayed native receipt.
    from worktree_dispatch import placement
    try:
        reply = decode(read(Path(actor["priv"]) / "out", 32 * 1024 * 1024))
        result = reply["result"]
        require(reply["ok"] is True and reply["_meta"]["runtimeId"] == actor["runtime"]
                and result["state"] == "ready" and result["mutation"]["replayed"] is False
                and token(result["mutation"]["requestId"]))
        term = placement(result["effects"], {"id": pending["tree"]})
        did = token(result["dispatchId"])
        require(did not in actor.get("terminalOrigins", {}) and term != actor["term"]
                and term not in pending["peers"] and result["runId"] == actor["reader"]["id"])
        actor.setdefault("terminalOrigins", {})[did] = dict(pending, term=term, run=result["runId"],
                                                            task=token(result["taskId"]))
    except ERRORS as exc:
        raise Refused("Start receipt unverified. Do not resend. 派工回执未核实，禁止重派。") from exc


def prior(s, target):
    actor = s["sessions"].get(target.get("creator"))
    c = target.get("custody") or {}
    origin = (target.get("continuedFrom") or [c.get("dispatch")])[0]
    record = (actor or {}).get("terminalOrigins", {}).get(origin)
    if (record and actor["runtime"] == target["runtime"] and c["coordinator"] == actor["term"]
            and record["run"] == c["run"] and (origin != c["dispatch"] or record["task"] == c["task"])
            and all(record[k] == target[k] for k in ("tree", "worktree", "term"))):
        return record["peers"]
    return {}


def forget(actor, binding):
    """No exception survives settlement of its resource."""
    origin = (binding["prior"] or [binding["dispatch"]])[0]
    actor.get("terminalOrigins", {}).pop(origin, None)
    if not actor.get("terminalOrigins"):
        actor.pop("terminalOrigins", None)
