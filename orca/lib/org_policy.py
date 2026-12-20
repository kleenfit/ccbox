"""Pure policy for the host's locked, verified session registry.

The host supplies authenticated session IDs (None means the human owner),
validates the actual processes and commits each operation under one lock.
There is no terminal, project or native Coordinator shortcut to a role.
"""
from pathlib import PurePosixPath
import time
import uuid


ROLES = ("worker", "leader", "director", "od")
ORPHANED = "原上级下线，原生派发待交接"


def _require(ok, reason="无权管理该会话"):
    if not ok:
        raise ValueError(reason)


def _id():
    return uuid.uuid4().hex


def _rank(role):
    _require(role in ROLES, "未知职级")
    return ROLES.index(role)


def _active(state, sid):
    _require(isinstance(sid, str) and sid, "会话编号无效")
    row = state["sessions"].get(sid)
    _require(row and row["id"] == sid and row["status"] == "active", "会话不在职或身份不明")
    _rank(row["role"])
    return row


def _line(state, row):
    """Live line of authority, nearest first. Strict rank bounds its length."""
    while row.get("manager") is not None:
        parent = _active(state, row["manager"])
        _require(_rank(parent["role"]) > _rank(row["role"]) and _rank(row["role"]) < 2,
                 "管理链无效")
        yield parent
        row = parent


def _children(state, target):
    return [r for r in state["sessions"].values()
            if r.get("manager") == target and r["status"] not in ("closed", "lost")]


def can_manage(state, actor, target):
    """Effective command authority only. Being eligible to appoint is separate."""
    try:
        row = _active(state, target)
        if actor is None:
            return True
        source = _active(state, actor)
        if _rank(source["role"]) <= _rank(row["role"]):
            return False
        return source["role"] == "od" or actor in [r["id"] for r in _line(state, row)]
    except ValueError:
        return False


def _snapshot(row):
    return {k: row.get(k) for k in ("role", "manager", "status", "pending", "pendingBy")}


def _record(state, actor, event, target, before, after, recipients, result="ok"):
    """The event and its per-recipient notices commit in the same transaction."""
    item = dict(id=_id(), at=time.time(), actor=actor, event=event, target=target,
                before=before, after=after, result=result)
    state.setdefault("events", []).append(item)
    who = actor if actor is not None else "Owner"
    if isinstance(target, list):
        detail = " ↔ ".join(target)
    else:
        old = (before or {}).get("role", "未任命")
        detail = "{} {} → {}，直属 {}，{}".format(
            target, old, after["role"], after["manager"] or "独立或待指定",
            after.get("pending") or after["status"])
        row = state["sessions"].get(target,{})
        rec = row.get("recovery",{})
        if before and (rec.get("mounts") or rec.get("delegated")):
            detail += "。职级变化不会卸载原目录，旧容器可能仍可写，缩权请交接到新容器"
        if row.get("mailPending"):
            detail += "。"+row["mailPending"]
    for sid in sorted(set(recipients) - {None}):
        live = state["sessions"].get(sid, {}).get("status") == "active"
        state.setdefault("mail", []).append(dict(
            id=_id(), at=item["at"], kind="notice", sender=None, to=sid, event=item["id"],
            body=f"{who} · {event} · {detail}", status="queued" if live else "failed"))


def _record_role(state, actor, event, row, before):
    _record(state, actor, event, row["id"], before, _snapshot(row),
            [row["id"], (before or {}).get("manager"), row.get("manager")],
            result="pending" if row.get("pending") else "ok")


def register(state, row, actor):
    """Record a *new* identity, never resurrect a previous launch or resume."""
    sid = row["id"]
    _require(isinstance(sid, str) and sid and sid not in state["sessions"], "会话编号已使用")
    role = row.get("role", "worker")
    rank = _rank(role)
    _require(row.get("status", "active") == "active" and not row.get("pending"), "启动状态无效")
    _require(not row.get("native") or role == "worker", "原生派发不能继承高职级")
    manager = row.get("manager")
    if actor is not None:
        source = _active(state, actor)
        _require(rank < _rank(source["role"]), "不能授予同级或更高权限")
        _require(source["role"] == "od" or
                 (source.get("common") and source["common"] == row.get("common")), "超出项目范围")
        # Even an OD who launched a Director has no strong ownership edge.
        expected = actor if rank < 2 else None
        _require(manager is None or manager == expected, "不能代替其他管理者启动")
        _require(row.get("creator") in (None, actor), "创建者不符")
        manager = expected
    if manager is not None:
        _require(rank < 2 and rank < _rank(_active(state, manager)["role"]), "直属关系无效")
    row.update(role=role, manager=manager, status="active", pending=None,
               creator=actor if actor is not None else row.get("creator"), epoch=_id(), fullEpoch=_id())
    state["sessions"][sid] = row
    _record_role(state, actor, "任命", row, None)
    return row


def _nearest(state, row, role, excluded, scope=None):
    """Prefer a verified local directory and current team, never a display parent."""
    if _rank(role) >= 2:
        return None
    ancestors = [r["id"] for r in _line(state, row)]
    project = PurePosixPath(row["project"])
    candidates = []
    for sid, parent in state["sessions"].items():
        if sid in excluded or parent["status"] != "active" or parent.get("pending"):
            continue
        if scope is not None and scope != sid and not can_manage(state, scope, sid):
            continue
        if _rank(role) >= _rank(parent["role"]):
            continue
        same = bool(row.get("common")) and row["common"] == parent.get("common")
        if not same and sid not in ancestors:
            continue
        root = PurePosixPath(parent["project"])
        distance = len(root.parts) if same and (root == project or root in project.parents) else 0
        # Do not guess between equally qualified sessions in the same project.
        score = (distance, sid in ancestors, -_rank(parent["role"]))
        candidates.append((score, sid))
    candidates.sort(reverse=True)
    if candidates and (len(candidates) == 1 or candidates[0][0] != candidates[1][0]):
        return candidates[0][1]
    return None


def _invalidate(state, actor, sid):
    """Revoke outstanding approvals, not just a previously active pair."""
    for key, pair in list(state.get("links", {}).items()):
        if sid in pair["members"] or sid in pair["managers"]:
            _unlink(state, actor, key)


def _apply(state, actor, row, role, manager, pending=None):
    before = _snapshot(row)
    old = row["role"]
    if old != role:
        row["fullEpoch"] = _id()
    # OD is a switch on a Director. Keep local links and ordinary messages.
    if row.get("manager") != manager or (old != role and min(_rank(old), _rank(role)) < 2):
        _invalidate(state, actor, row["id"])
        row.pop("reviewPromotion", None)
        row["epoch"] = _id()
    row.update(role=role, manager=manager, pending=pending)
    from org_mail import changed
    changed(row, before)
    if pending:
        row["pendingBy"] = actor
    else:
        row.pop("pendingBy", None)
    if before != _snapshot(row):
        event = "待交接" if pending else ("职级变更" if old != role else "管理关系变更")
        _record_role(state, actor, event, row, before)


def _before_epoch_change(state, row, role):
    """Keep the original path to settlement until the exact dispatch is closed."""
    if row["role"] in ("director", "od") and role in ("director", "od"):
        return [], {}  # Full Orca access rotates independently of the team appointment.
    sid, epoch = row["id"], row["epoch"]
    reader = row.get("reader") or {}
    carry = (row["role"] == "leader" and role in ("director", "od")
             and not row.get("mailPending") and reader.get("epoch") == epoch)
    pins = [p for p in state.get("reviews", ()) if p.get("manager") == sid
            and p.get("managerEpoch") == epoch and p.get("runtime") == row.get("runtime")
            and p.get("runId") == reader.get("id") and p.get("generation") == reader.get("generation")]
    plan = row.get("stopPlan")
    if plan:
        _require(isinstance(plan, dict) and plan.get("target") and (plan.get("binding") or {}).get("dispatch"),
                 "原回收请求身份不完整，禁止更换任期")
        raise ValueError(f"员工 {plan['target']} 派发 {plan['binding']['dispatch']} 回收未确认，"
                         f"请先核对原回执或由 Owner 执行 ccbox lead stop-check {sid}")
    # _children excludes departed sessions. Their creator and original
    # appointment are still needed for release-check or a pending review.
    carried = []
    for child in state["sessions"].values():
        if not (child.get("native") and child.get("creator") == sid and child.get("managerEpoch") == epoch):
            continue
        c = child.get("custody") or {}
        did = c.get("dispatch")
        if (did and (child.get("lastCloseout") or {}).get("dispatch") == did
                and not child.get("stopFence") and not child.get("stopPlan")):
            continue
        who = f"员工 {child['id']} 派发 {did or '未知'}"
        reviews = [p for p in pins if p.get("taskId") == c.get("task") and p.get("runId") == c.get("run")]
        for pin in reviews:
            pending = pin.get("pending") or {}
            if pending.get("dispatch") == did and pending.get("action") in ("approve", "return"):
                raise ValueError(f"{who} 审核回执未确认，请先由原主管 orca team review show {c['task']}")
        if child["status"] in ("lost", "closed"):
            raise ValueError(f"{who} 尚未结清，请先核对审核与退出，原生已自动释放时由 Owner 执行 "
                             f"ccbox lead release-check {child['id']}")
        _require(carry and child["status"] == "active" and child.get("manager") == sid
                 and not child.get("pending") and not child.get("stopFence")
                 and did and c.get("owner") == did and c.get("run") == reader.get("id")
                 and c.get("generation") == reader.get("generation"),
                 f"{who} 将失去原主管，请先由 Owner 核对 ccbox lead closeout {child['id']} 并结清")
        if any(p.get("approved") or did in p.get("returned", {})
               or (p.get("decision") or {}).get("dispatch") == did for p in reviews):
            raise ValueError(f"{who} 的审核决定属于原任期，请先由原主管执行 "
                             f"orca orchestration worker-release --dispatch {did}")
        carried.append(child)
    for pin in pins:
        op = pin.get("pending") or {}
        if op.get("action") == "open" and op.get("phase") in ("prepared", "rejected"):
            raise ValueError(f"主管 {sid} 的审核创建仍需原任期，请先 orca team review recover {pin['taskId']}")
    return carried, {p["taskId"]: p["request"] for p in pins
                     if carry and not p.get("approved") and p.get("request")}


def change(state, actor, target, role, manager="auto", *, fixed=None):
    row = _active(state, target)
    rank = _rank(role)
    scope = None
    if actor is not None:
        source = _active(state, actor)
        level = _rank(source["role"])
        _require(max(rank, _rank(row["role"])) < level, "不能自任、同级或向上任命")
        if level < 3:
            scope = actor
            free = (level == 2 and row.get("manager") is None and source.get("common")
                    and source["common"] == row.get("common"))
            _require(can_manage(state, actor, target) or free)
    # Work out every affected child before the first write. Refuse an
    # ambiguous demotion rather than silently making a team independent.
    children = _children(state, target)
    for child in children:
        _active(state, child["id"])
    excluded = {target, *(r["id"] for r in children)}
    if manager == "auto":
        if role == row["role"]:
            manager = row.get("manager")
        else:
            manager = _nearest(state, row, role, excluded, scope)
        if scope and manager is None:
            manager = scope
    if manager is not None:
        parent = _active(state, manager)
        _require(rank < 2 and rank < _rank(parent["role"]) and manager not in excluded,
                 "直属上级职级不符或形成循环")
        _require(target not in [r["id"] for r in _line(state, parent)], "不能把会话转交给其下属")
        _require(scope is None or manager == scope or can_manage(state, scope, manager),
                 "不能向辖区外调岗")
    else:
        _require(scope is None, "不能擅自解除直属关系")
    if row.get("pending") and actor is not None:
        grantor = row.get("pendingBy")
        _require(grantor == actor or (grantor is not None and can_manage(state, actor, grantor)),
                 "待交接只能由原申请人或更高管理者处理")
    if (role, manager) == (row["role"], row.get("manager")):
        if row.get("pending"):
            _apply(state, actor, row, role, manager)
        return row
    if row.get("native"):
        if fixed:
            _require(row["role"] == "worker" and role == "leader" and not children
                     and not row.get("pending") and actor in (None,manager)
                     and manager and manager == row["manager"] == row["creator"]
                     and parent["role"] in ("director","od") and not parent.get("native")
                     and fixed["managerEpoch"] == parent["epoch"])
            _apply(state, actor, row, role, manager)
            row["fixed"] = fixed
            return row
        _apply(state, actor, row, row["role"], row.get("manager"),
               f"待交接至 {role}，直属 {manager or '独立'}，原生派发未解绑")
        return row
    carried, reviews = _before_epoch_change(state, row, role)
    moves = []
    for child in children:
        if rank > _rank(child["role"]):
            continue
        _require(not child.get("native") and not child.get("pending"), "下属尚未交接")
        replacement = manager or _nearest(state, child, child["role"], excluded, scope)
        _require(replacement and _rank(state["sessions"][replacement]["role"]) >
                 _rank(child["role"]), "请先明确下属的新上级，再降级")
        _before_epoch_change(state, child, child["role"])
        moves.append((child, replacement))
    for child, replacement in moves:
        _apply(state, actor, child, child["role"], replacement)
    epoch = row["epoch"]
    _apply(state, actor, row, role, manager)
    # org_mail.changed preserves the same independent Leader's reader on
    # promotion. Only carry forward an intact, existing direct appointment.
    if carried or reviews:
        _require(row["reader"]["epoch"] == row["epoch"])
        if reviews:
            row["reviewPromotion"] = dict(previousEpoch=epoch, reader=dict(row["reader"]), requests=reviews)
        for child in carried:
            child["managerEpoch"] = row["epoch"]
    return row


def close_plan(state, actor, target):
    """Compute the whole strong subtree before the host fences any process."""
    _require(can_manage(state, actor, target))
    result = []

    def visit(sid):
        row = _active(state, sid)
        _require(not row.get("pending"), "下属待交接，不能关闭团队")
        for child in _children(state, sid):
            _require(_rank(child["role"]) < _rank(row["role"]) and
                     _rank(child["role"]) < 2, "管理链无效")
            visit(child["id"])
        result.append(sid)

    visit(target)
    return result


def depart(state, target, status, actor=None):
    """Host-only fact of exit/loss, never proof or instruction to stop anyone."""
    _require(status in ("closed", "lost"), "退出状态无效")
    row = state["sessions"][target]
    if row["status"] == status:
        return
    _require(row["status"] in ("active", "closing") or
             (row["status"] == "lost" and status == "closed"), "禁止重放退出记录")
    children = _children(state, target)
    # Preserve the original term on lost -> closed. These links are for
    # inspection only. _children and can_manage still use the live hierarchy.
    if row["status"] != "lost":
        row["departure"] = dict(at=time.time(), epoch=row["epoch"],
                                children=[child["id"] for child in children])
    request = (row.get("stopPlan") or {}).get("id") or row.get("stopFence")
    previous = row["epoch"]
    for child in children:
        pending = ORPHANED if child.get("native") else None
        prior = child["epoch"]
        _apply(state, actor, child, child["role"], None, pending)
        if request and request == child.get("stopFence"):
            state["events"][-1].update(stopRequest=request, epochs=[prior, child["epoch"]])
    _invalidate(state, actor, target)
    before = _snapshot(row)
    if row["status"] == "active" and "recovery" in row:
        row["recovery"].update(previousManager=row.get("manager"), previousRole=row["role"],
                               previousEpoch=row["epoch"],
                               endedAt=time.time(), handoff=bool(row.get("pending")))
    if row.get("reader"):
        row["mailPending"] = "旧 Run 读者已离线，请 Owner 复核接任"
    row.update(status=status, manager=None, epoch=_id(), pending=None)
    row.pop("pendingBy", None)
    _record_role(state, actor, "已关闭" if status == "closed" else "失联", row, before)
    if request:
        state["events"][-1].update(stopRequest=request, epochs=[previous, row["epoch"]])
    for message in state.get("mail", []):
        if message["to"] == target and message["status"] == "queued":
            message["status"] = "failed"


def _pair_key(a, b):
    # Stable even if session ids use punctuation.
    first, second = sorted((a, b))
    return f"{len(first)}:{first}{second}"


def _pair_result(pair):
    if not pair:
        return dict(active=False, approvals=[])
    return dict(active=pair["active"], approvals=list(pair["approvals"]))


def _unlink(state, actor, key):
    pair = state["links"].pop(key)
    _record(state, actor, "通信授权撤销", pair["members"], _pair_result(pair), _pair_result(None),
            pair["members"] + pair["managers"])


def link(state, actor, a, b, allow):
    """Either manager may veto. Cross-team consent is never transitive."""
    _require(type(allow) is bool and a != b, "请选择两个不同的 Leader")
    rows = [_active(state, a), _active(state, b)]
    _require(all(row["role"] == "leader" for row in rows), "仅能连接两名 Leader")
    managers = {row.get("manager") for row in rows}
    for manager in managers - {None}:
        _require(_rank(_active(state, manager)["role"]) >= 2, "直属管理者已变更")
    if actor is not None:
        role = _active(state, actor)["role"]
        _require(role in ("director", "od") and
                 (actor in managers or (role == "od" and not allow)), "请由直属 Director 授权")
        _require(not allow or None not in managers, "请先指定直属 Director")
    key = _pair_key(a, b)
    pairs = state.setdefault("links", {})
    if not allow:
        if key in pairs:
            _unlink(state, actor, key)
        return _pair_result(None)
    pair = pairs.get(key)
    if not pair:
        pair = dict(members=sorted([a, b]), managers=sorted(managers - {None}),
                    approvals=[], active=False, epoch=_id())
        pairs[key] = pair
    before = _pair_result(pair)
    _require(pair["managers"] == sorted(managers - {None}), "直属管理者已变更")
    if not pair["active"] and actor not in pair["approvals"]:
        pair["approvals"].append(actor)
        pair["active"] = actor is None or managers.issubset(pair["approvals"])
        _record(state, actor, "通信授权已生效" if pair["active"] else "通信授权待双方同意",
                pair["members"], before, _pair_result(pair), pair["members"] + pair["managers"])
    return _pair_result(pair)


def _proof(state, sender, to, reply=False):
    """Capture only this route. Any loss and re-grant produces a new proof."""
    _require(sender != to, "不能给自己发信")
    a, b = _active(state, sender), _active(state, to)
    ab, ba = list(_line(state, a)), list(_line(state, b))
    # Bind to both management chains, including intermediate authorities.
    proof = sorted({r["epoch"] for r in [a, b, *ab, *ba]})
    if a["role"] in ("director", "od") and b["role"] in ("director", "od"):
        return ["directors", *proof]
    if sender in [r["id"] for r in ba] or to in [r["id"] for r in ab]:
        return ["team", *proof]
    if a["role"] == b["role"] == "leader":
        pair = state.get("links", {}).get(_pair_key(sender, to))
        _require(pair and pair["active"] and
                 set(pair["managers"]) == {m for m in (a.get("manager"), b.get("manager")) if m},
                 "未获双向通信授权")
        return ["pair", pair["epoch"], *proof]
    if a["role"] == "od" or (reply and b["role"] == "od"):
        return ["global", (a if a["role"] == "od" else b)["fullEpoch"], *proof]
    raise ValueError("无权向该会话发信")


def _valid(state, message):
    try:
        return message["status"] in ("queued", "delivered") and message["proof"] == _proof(
            state, message["sender"], message["to"], reply=bool(message["reply"]))
    except ValueError:
        return False


def _public(message):
    return {k: v for k, v in message.items() if k not in ("proof", "request")}


def send(state, actor, to, body, reply=None, request=None):
    """Send ordinary mail only. Replies and retries re-check the original participants."""
    _require(isinstance(body, str) and body.strip() and len(body.encode("utf-8")) <= 4096,
             "信件正文须为 1 至 4096 字节")
    _require(request is None or (isinstance(request, str) and 0 < len(request) <= 128),
             "消息请求号无效")
    proof = _proof(state, actor, to, reply is not None)
    letters = [m for m in state.get("mail", []) if m["kind"] == "message"]
    if reply is not None:
        original = next((m for m in letters if m["id"] == reply), None)
        _require(original and (original["sender"], original["to"]) == (to, actor)
                 and _valid(state, original) and original["proof"] == proof, "原信件不属于当前授权")
    if request is not None:
        for prior in letters:
            if prior["sender"] == actor and prior.get("request") == request:
                _require(_valid(state, prior) and prior["to"] == to and prior["body"] == body
                         and prior["reply"] == reply, "消息请求号已失效或正文不一致")
                return _public(prior)
    # Preserve request tombstones rather than silently replaying a forgotten id.
    _require(len(letters) < 2048, "信件记录已满，请由宿主归档")
    _require(sum(m["sender"] == actor and m["status"] == "queued" and _valid(state, m)
                 for m in letters) < 64, "待收取信件过多")
    message = dict(id=_id(), at=time.time(), kind="message", sender=actor, to=to, body=body,
                   reply=reply, status="queued", request=request, proof=proof)
    state.setdefault("mail", []).append(message)
    return _public(message)


def inbox(state, actor, peek=False):
    _active(state, actor)
    result = []
    for message in state.get("mail", []):
        if message["to"] != actor or message["status"] != "queued":
            continue
        if message["kind"] == "message" and not _valid(state, message):
            if not peek:
                message["status"] = "revoked"
            continue
        if not peek:
            message["status"] = "delivered"
            message["deliveredAt"] = time.time()
        result.append(_public(message))
    return result


def audit(state, actor):
    """Include delivery status, never the content of private conversations."""
    _require(actor is None or _active(state, actor)["role"] == "od", "仅 Owner 或 OD 可查看审计")
    statuses = {}
    for message in state.get("mail", []):
        if message["kind"] == "notice":
            statuses.setdefault(message["event"], {})[message["to"]] = message["status"]
    return [dict(entry, delivery=statuses.get(entry["id"], {})) for entry in state.get("events", [])]
