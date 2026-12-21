"""A Run reader is a capability of one appointment, terminal instance and generation."""
import base64
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import uuid

from worktree_host import Refused, decode, read, require, token

PENDING = "旧 Run 邮箱待解绑。原生仍可能提示收信，请 Owner 核对 lead transfer-mail"
REVIEW = "本次邮箱结果待核实，请原会话运行 orca team mail-check，勿重复收信或创建 Run"
WIRE = 524288
CHUNK = 262144
STALE = "未核实本届任命的 Run 与消费代数，禁止处理旧信或重派"
MAIL = {"check", "reply", "send", "ask", "request-show"}
MUTATE = {"worker-start", "task-create", "task-update", "run-create"}


def option(args, key):
    require(args.count(key) <= 1, "选项不能重复")
    return args[args.index(key)+1] if key in args else None


def bound(host, actor):
    from copy import copy
    out = copy(host)
    out.env = dict(host.env, ORCA_TERMINAL_HANDLE=actor["term"])
    return out


def current(host, row):
    run = host.call("orchestration", "run-current", "--from", token(row["term"]), "--full")["run"]
    if run is not None:
        require(run["coordinator_handle"] == row["term"] and run["legacy"] == 0
                and type(run["consumer_generation"]) is int and run["consumer_generation"] > 0, STALE)
        token(run["id"])
    return run


def proof(row, run):
    return dict(id=run["id"], generation=run["consumer_generation"], epoch=row["epoch"],
                terminal=row["term"], instance=row["instance"], runtime=row["runtime"])


def authorize(s, row, host, run_id):
    require(row["role"] != "worker" and not row.get("mailPending"), PENDING)
    run = current(host, row)
    require(run and run["id"] == run_id and row.get("reader") == proof(row, run), STALE)
    return run


def changed(row, before):
    """Called on policy transitions, including involuntary departure of a manager."""
    reader = row.get("reader")
    if before["manager"] == row.get("manager") and before["role"] == row["role"]:
        return
    row.pop("receipts", None)
    # An unresolved check is not a new appointment, even after promotion.
    if row.get("mailPending") == REVIEW:
        row["mailPending"] = PENDING
    if not reader:
        return
    if (before["role"], row["role"]) in (("leader","director"), ("leader","od"),
                                        ("director","od"), ("od","director")):
        # The same independent manager retains their team and Run on promotion.
        if not row.get("mailPending"):
            reader["epoch"] = row["epoch"]
    else:
        row["mailPending"] = PENDING
    row["pastReader"] = True


def mailbox(host, row, *, run=None, history=False):
    args = ["--terminal", row["term"], "--all" if history else "--peek", "--full"]
    if run:
        args.extend(["--run", run])
    return host.call("orchestration", "check", *args)


def _complete(page):
    items = page["messages"]
    require(isinstance(items, list) and type(page.get("count")) is int
            and page["count"] == len(items) and not page.get("acknowledged")
            and not page.get("hasMore") and not page.get("nextCursor") and not page.get("truncated")
            and len({token(m["id"]) for m in items}) == len(items), "邮箱分页或条数不完整")
    return items


def direct_unread(host, row):
    """inbox is a newest-first *prefix*, not a page with a total or a cursor.

    Grow the prefix with overlap. A page full to the requested limit (including
    exactly 50) cannot prove exhaustion. Also ask the exact Dispatch for unread
    mail, independently of the implicit terminal's choice of downstream Run.
    """
    c = row["custody"]
    target = "dispatch:" + token(c["dispatch"])
    previous = []
    for limit in (50, 100, 200, 400, 800, 1001):
        messages = _complete(host.call("orchestration", "inbox", "--terminal", target,
                                       "--limit", str(limit), "--full"))
        require(len(messages) <= limit and all(
            m["to_handle"] == target and m["run_id"] == c["run"]
            and type(m["read"]) is int and m["read"] in (0, 1)
            for m in messages), "上行收件箱身份或完整性不明")
        if previous or len(messages) == limit:
            # Other mailboxes interleave. Sequence numbers decrease, not by one.
            prefix = [(token(m["id"]), m.get("sequence"), m["read"]) for m in messages]
            require(all(type(seq) is int for _, seq, _ in prefix)
                    and all(a[1] > b[1] for a, b in zip(prefix, prefix[1:]))
                    and prefix[:len(previous)] == previous,
                    "上行邮箱记录重复、缺失或发生变化，请重新核实")
            previous = prefix
        if len(messages) == limit:
            continue
        unread = [m for m in messages if not m["read"]]
        if previous:
            peek = host.call("orchestration", "check", "--terminal", target, "--peek", "--full")
            items = _complete(peek)
            require(peek.get("runId", c["run"]) == c["run"]
                    and peek.get("dispatchId", c["dispatch"]) == c["dispatch"]
                    and all(m["run_id"] == c["run"] and m["to_handle"] == target for m in items)
                    and {m["id"] for m in items} == {m["id"] for m in unread},
                    "上行邮箱未读清单不一致，请先核对并处理")
        return unread
    raise Refused("上行邮箱达到 1001 条核验上限，请 Owner 用 lead handover 核对并人工交接，禁止盲目交付")


def clear_inbox(host, row):
    """Never acknowledge on behalf of the employee. Orca can follow through on unread mail."""
    page = mailbox(host, row)
    require(not page.get("hasMore") and not page.get("nextCursor") and not page.get("truncated")
            and not page.get("acknowledged") and page.get("count",0)==0 and page["messages"] == [],
            "仍有未读原生消息，可能自动追单。请本人 check 并处理后再交付或续单")
    if row.get("reader") and row.get("custody"):
        run, c = row["reader"]["id"], row["custody"]
        lower = mailbox(host, row, run=run)
        require(lower["runId"] == run and not _complete(lower), "下级 Run 仍有未读消息")
        _complete(page)
        if page.get("runId") == run and not page.get("dispatchId"):
            require(not direct_unread(host, row), "上行派发仍有未读消息，请先核对并处理")
        else:
            require(page.get("runId") == c["run"] and page.get("dispatchId") == c["dispatch"],
                    "未核实上行派发邮箱")


def active(host, row):
    c = row["custody"]
    info = host.call("orchestration","worker-show","--dispatch",token(c["dispatch"]),"--full")
    d, w, res = info["dispatch"], info["worker"], info["terminalResource"]
    require(d["id"] == res["ownerDispatchId"] == w["dispatchId"] == c["dispatch"]
            and d["runId"] == c["run"] and d["taskId"] == c["task"]
            and d["status"] == "dispatched" and d["capabilityRevokedAt"] is None
            and w["state"] in ("ready","active")
            and d["assigneeHandle"] == res["terminalHandle"] == row["term"]
            and d["processIncarnation"] == res["endpointIncarnation"] == row["instance"]
            and res["endpointId"] == row["runtime"] and not info.get("handedOnTo"),
            "上行派发已结束或实例变更，不能继续使用旧权限")
    return info


def reply_scope(s, host, row, run, message, *, expected=None, ack=False):
    # Orca accepts replies by ID. Prove membership from a non-consuming read
    # of the actual mailbox, never from a caller-provided address.
    data = mailbox(host, row, run=run, history=True)
    c = row.get("custody")
    for msg in data["messages"]:
        if msg["id"] != message:
            continue
        addr = msg["to_handle"]
        if c and not run and addr == "dispatch:"+c["dispatch"] and msg["run_id"] == c["run"]:
            active(host, row)
        elif row.get("reader") and addr == "run:"+row["reader"]["id"]:
            require(msg["run_id"] == row["reader"]["id"], STALE)
        else:
            require(not c and not row.get("reader") and addr == row["term"] and
                    (not msg.get("run_id") or msg.get("run_id")=="run_unbound" or s.get("directRequests")), STALE)
        require(msg["type"] == "question", "只有当前有效提问可用原生 reply，普通通信请用 team send")
        sender = msg["from_handle"]
        if s.get("directRequests") or expected is not None:
            from org_direct import original
            op=original(s,row,msg,expected,ack=ack)
            if op:
                if expected is None:
                    other=s["sessions"][op["actor"]]
                    row["replyRecipient"]=other["id"]
                    row["replyMessage"]=message
                    if other.get("custody"):
                        row["replyTarget"]=other["custody"]["dispatch"]
                return
        require(not expected and (not addr.startswith("term_") or not msg.get("run_id")),STALE)
        if sender.startswith("dispatch:"):
            # A question answer can itself be an unread status. Serialize
            # answers against worker_done so that they cannot start a new job.
            did = token(sender[9:])
            info = host.call("orchestration","worker-show","--dispatch",did,"--full")
            d = info["dispatch"]
            require(d["id"] == info["terminalResource"]["ownerDispatchId"] == did
                    and d["runId"] == msg["run_id"] and d["status"] == "dispatched"
                    and d["capabilityRevokedAt"] is None and info["worker"]["state"] in ("ready","active")
                    and not any(t.get("busy") or t.get("continuing") or t.get("stopFence")
                                for t in s["sessions"].values() if t["runtime"]==row["runtime"]
                                and (t.get("custody") or {}).get("dispatch")==did),
                    "提问人已交付、正在交付或派发已变，请核对当前问题")
            if row.get("stopPlan"):
                import org_fences
                matches=[t for t in s["sessions"].values() if t["runtime"]==row["runtime"]
                         and (t.get("custody") or {}).get("dispatch")==did]
                require(len(matches)==1,org_fences.WAIT)
                org_fences.separate(s,row,matches[0])
            row["replyTarget"]=did
        else:
            # Term-addressed mail from a managed peer needs an authenticated original.
            require(not any(t["runtime"]==row["runtime"] and t.get("term")==sender
                            for t in s["sessions"].values()),"旧信不授予新权限，请用 team send 重新核对当前收件人")
            require(sender.startswith("term_") and not host.native(token(sender)),
                    "问题来源已绑定派发，禁止回复旧地址")
        return
    raise Refused("请按原生当前邮箱的提问编号回复，旧线程或其他邮箱不可用")


def pinned_reply(s,row,args):
    """Last-mile grant check for raw native replies to managed letters.

    Called only after shell policy validated FINAL, never directly from a shim.
    Preserve native CLI formatting and files. A grant cannot be revoked between
    the second check and issue. An in-flight RPC is not a new authorization.
    """
    from org_state import verify
    require(row.get("busy") is True and row.get("replyRecipient") and row.get("recordReceipt")=="reply"
            and args[:2]==["orchestration","reply"] and "--help" not in args
            and row["replyMessage"]==token(option(args,"--id")) and "--retry-request" not in args,STALE)
    host=verify(row,True)
    row.pop("busy")
    try:
        reply_scope(s,host,row,option(args,"--run"),row["replyMessage"],expected=row["replyRecipient"])
    finally:
        row["busy"]=True
    return subprocess.run([host.bin,*args,"--environment","local"],cwd=host.project,env=bound(host,row).env,
                          stdin=subprocess.DEVNULL,timeout=25).returncode


def context(row):
    return [row["epoch"], dict(row.get("reader") or {}), (row.get("custody") or {}).get("dispatch")]


def begin(s, row, host, args):
    require(not row.get("abandonFence"),"撤派或结果待核，禁止收发与执行")
    sub = args[1]
    if "--help" in args:
        return
    require("--dispatch-capability" not in args, "使用当前终端的原生归属，不接受外部派发凭证")
    run = option(args, "--run")
    if sub == "send" and option(args,"--to") and row["role"] != "worker":
        raise Refused("普通通信请用 team send，明确续单请用 team continue，禁止向派发地址发信")
    if sub in ("ask","send","reply"):
        require(option(args,"--from") in (None,row["term"]) and "--to" not in args,
                "请使用本人的原生默认地址。其他已授权收件人用 team send 指定会话编号")
    if sub == "send" and ("--interrupt" in args or "--thread-id" in args):
        raise Refused("请用当前问题的 reply 或 team send，不能续用历史线程")
    if sub not in MAIL | MUTATE and not run and sub not in ("run-current","run-list","run-show") and (
            not row.get("reader") and not row.get("mailPending")):
        return
    require(not row.get("mailPending"), row.get("mailPending") or PENDING)
    if row.get("reader"):
        require(not row.get("pending"),"管理关系待交接，无法处理下级 Run")
        authorize(s, row, host, run or row["reader"]["id"])
        if sub == "run-show":
            require(option(args,"--id")==row["reader"]["id"], STALE)
        if row["reader"].get("id") == row.get("inheritedMail"):
            require(sub in ("check","reply","run-current","run-show","run-list"), "转交只授予收信和回答权限")
    else:
        require(not run and sub != "run-show" and current(host,row) is None, STALE)
    if sub == "run-create":
        require(not row.get("reader"), "已有本人的 Run，请使用当前 Run 或另任独立主管")
    if sub in ("worker-start","run-create","task-create") and not row.get("reader"):
        require(row["role"]!="worker" and not row.get("pending"), "需先完成主管任命")
        row["newRun"] = sub
    if sub == "reply":
        reply_scope(s, host, row, run, token(option(args,"--id")))
    if sub == "check":
        require("--ack" not in args, "当前版本 check 自行处理批次，不允许旧批次确认")
        row["checking"] = True
    if sub == "request-show" or "--retry-request" in args:
        key = option(args,"--request" if sub == "request-show" else "--retry-request")
        item = row.get("receipts",{}).get(token(key))
        require(item and item.get("scope")==context(row)
                and (sub == "request-show" or sub == item["method"] == "check"),
                "请求号未绑定当前会话、任命及派发，请先按原编号复核")
    c = row.get("custody")
    if sub in ("ask","send") or (sub=="task-update" and "--id" not in args):
        if c:
            require(option(args,"--dispatch-id") in (None, c["dispatch"])
                    and option(args,"--task-id") in (None, c["task"]), "只能处理本次派发")
            active(host,row)
        if sub=="send" and option(args,"--type")=="worker_done":
            require(c and option(args,"--dispatch-id")==c["dispatch"]
                    and option(args,"--task-id")==c["task"], "交付必须写明当前 Task 和 Dispatch")
            require(not any(x.get("manager")==row["id"] and x["status"]=="active"
                            for x in s["sessions"].values()), "请先结清并释放下属再汇总交付")
            require(not any(x["runtime"]==row["runtime"] and x.get("replyTarget")==c["dispatch"]
                            for x in s["sessions"].values()), "回复在途，请先核对并处理原生信件")
            if s.get("directRequests"):
                import org_direct
                org_direct.guard(s,row,outcome=option(args,"--outcome"))
            clear_inbox(host,row)
    if row.get("checking") or row.get("newRun"):
        # Commit with gate's busy marker BEFORE the native command. In particular
        # a plain Worker has no Run reader, but does have a Dispatch generation.
        row["mailProbe"] = dict(method=sub, identity=_identity(row), run=run,
                                json="--json" in args or sub != "check",
                                full="--full" in args or sub != "check",
                                consumes=sub=="check" and not set(args).intersection(("--peek","--all")))
    if sub in MAIL | MUTATE:
        row["recordReceipt"] = sub


def _identity(row):
    return deepcopy({key: row.get(key) for key in (
        "id", "runtime", "term", "instance", "cid", "project", "common", "tree", "worktree",
        "manager", "role", "epoch", "fullEpoch", "reader", "inheritedMail", "custody", "fixed")})


def _cache(row):
    from org_state import store
    return store() / ("mail-" + token(row["id"]) + ".bin")


def _save(row, probe, data):
    # Private host file only. The registry has the digest, never the message.
    path = _cache(row)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    probe.update(size=len(data), sha256=hashlib.sha256(data).hexdigest(), received=0)
    row["mailRecovery"] = probe


def _forget(row):
    if row.pop("mailRecovery", None):
        _cache(row).unlink(missing_ok=True)


def _receipt(row, method, data):
    try:
        obj = decode(data)
        req = obj["result"]["mutation"]["requestId"]
        if obj.get("_meta",{}).get("runtimeId")==row["runtime"]:
            row.setdefault("receipts",{})[token(req)] = dict(method=method,scope=context(row))
    except (KeyError, TypeError, AttributeError, OSError, ValueError, Refused):
        pass  # Text output is never a receipt or authority.


def _created(row, method, data):
    obj = decode(data)
    result = obj["result"]
    require(obj["ok"] is True and obj["_meta"]["runtimeId"] == row["runtime"]
            and result["mutation"]["replayed"] is False and token(result["mutation"]["requestId"]), STALE)
    if method == "task-create":
        task = result["task"]
        require(task["created_by_terminal_handle"] == row["term"]
                and task["created_by_process_incarnation"] == row["instance"]
                and task["created_by_run_generation"] == 1, STALE)
        return token(task["run_id"])
    run = result["run"]
    if method == "worker-start":
        if row.get("modelStarting"):
            import model_start
            key = row["modelStarting"]
            model_start._receipt(row["modelStarts"][key],key,result)
        require(run["created"] is True and run["id"] == result["runId"], STALE)
    else:
        require(method == "run-create" and run["coordinator_handle"] == row["term"]
                and run["consumer_generation"] == 1 and run["legacy"] == 0, STALE)
    return token(run["id"])


def _confirm(row, host, probe, data):
    require(probe["identity"] == _identity(row) and not row.get("transfer")
            and row["status"] == "active", STALE)
    run = current(host, row)
    if probe["method"] == "check":
        require((proof(row, run) if run else None) == row.get("reader"), STALE)
    elif run or probe["rc"] == 0:
        # Never infer ownership from finding *some* first-generation Run after
        # a timeout. Match the successful native receipt to this exact binding.
        require(probe["rc"] == 0 and run and row["role"] != "worker" and not row.get("reader")
                and run["consumer_generation"] == 1
                and _created(row, probe["method"], data) == run["id"], STALE)
        return proof(row, run)


def finish(s, row, rc):
    from org_state import verify
    row.pop("replyTarget", None)
    row.pop("replyRecipient", None)
    row.pop("replyMessage", None)
    row.pop("newRun", None)
    row.pop("checking", None)
    capture = row.pop("recordReceipt", None)
    probe = row.pop("mailProbe", None)
    path = Path(row["priv"]) / "out" if probe or (capture and rc == 0) else None
    if probe:
        probe["rc"] = rc
        data = None
        try:
            data = read(path, 32 * 1024 * 1024)
            require(len(data) <= WIRE, REVIEW)
            reader = _confirm(row, verify(row, True), probe, data)
        except (Refused, OSError, ValueError, TypeError, KeyError, AttributeError,
                subprocess.SubprocessError) as exc:
            # protocol.sh withholds the original stdout on any end failure.
            # Preserve it before that truncation, without marking any mail read.
            row["mailPending"] = REVIEW
            row.pop("mailRecovery", None)
            if data is not None:
                _save(row, probe, data)
            if row.get("modelStarting") and capture == "worker-start":
                import model_start
                raise Refused(model_start.WAIT) from exc
            raise Refused(REVIEW) from exc
        if reader:
            row["reader"] = reader
        _forget(row)
        if probe.get("consumes") and rc==0 and probe.get("json") and s.get("directRequests"):
            import org_direct
            try:
                obj=decode(data)
                if obj["ok"] is True and obj["_meta"]["runtimeId"]==row["runtime"]:
                    org_direct.observed(s,row,obj["result"]["messages"])
            except org_direct.ERRORS:
                pass  # Missing optional collection evidence is not a failed native check.
    if capture == "worker-start" and row.get("modelStarting"):
        import model_start
        model_start.finish(row,rc)
        return
    if capture and rc == 0:
        try:
            _receipt(row, capture, read(path, WIRE))
        except (OSError, Refused):
            pass


def reconcile(s, row, host, *args):
    """Only the original bridge, after verify(row, True). No native check or mutation."""
    from org_state import commit
    probe = row.get("mailRecovery")
    require(probe and not row.get("busy") and not row.get("pending") and not row.get("transfer")
            and row.get("mailPending") == (None if probe.get("complete") else REVIEW),
            "无本人待核实的邮箱回执，撤权或交接请由 Owner 核对")
    require(probe["identity"] == _identity(row), STALE)
    data = read(_cache(row), probe["size"])
    require(len(data) == probe["size"] and hashlib.sha256(data).hexdigest() == probe["sha256"],
            "私有回执不完整，禁止重收或按猜测恢复")
    if row.get("custody"):
        active(host, row)
    if probe.get("complete"):
        require(probe["method"] == "check" or row.get("reader"), STALE)
        run = current(host, row)
        require((proof(row, run) if run else None) == row.get("reader"), STALE)
        reader = None
    else:
        reader = _confirm(row, host, probe, data)
    require(probe["rc"] == 0, "原命令没有成功回执，请 Owner 核对原请求，禁止重发")
    if probe["json"]:
        raw = decode(data)
        # Concise check --json omits _meta. Treat it like text: present only
        # after live custody verification, never use it to issue a reader.
        require(raw.get("ok") is True, STALE)
        if probe["full"] or "_meta" in raw:
            require(raw.get("_meta", {}).get("runtimeId") == row["runtime"], STALE)
        if probe["method"] == "check":
            result, c, reader_id = raw["result"], row.get("custody"), (row.get("reader") or {}).get("id")
            if result.get("dispatchId"):
                require(c and result["dispatchId"] == c["dispatch"] and result["runId"] == c["run"]
                        and not probe.get("run"), STALE)
            elif result.get("runId"):
                require((reader_id and result["runId"] == reader_id) or
                        (not probe["full"] and c and not probe["run"] and result["runId"] == c["run"]),
                        STALE)
            for item in result.get("messages", []):
                target = item.get("to_handle")
                if target:
                    require((c and target == "dispatch:" + c["dispatch"] and item["run_id"] == c["run"])
                            or (reader_id and target == "run:" + reader_id and item["run_id"] == reader_id)
                            or target == row["term"], STALE)
    if len(data) > WIRE:
        count = (len(data) + CHUNK - 1) // CHUNK
        value = dict(size=len(data), sha256=probe["sha256"], parts=count,
                     next="orca team mail-check --part N")
        if not args:
            return json.dumps(value).encode() + b"\n"
        require(len(args) == 2 and args[0] == "--part" and args[1].isascii() and args[1].isdigit(),
                "请按顺序用 orca team mail-check --part N 取回原回执")
        part = int(args[1])
        require(1 <= part <= min(count, probe["received"]+1), "请先取回上一段")
        part_data = data[CHUNK*(part-1):CHUNK*part]
        value.update(part=part, base64=base64.b64encode(part_data).decode())
        output = json.dumps(value).encode() + b"\n"
        probe["received"] = max(probe["received"], part)
        if part < count:
            commit(s)
            return output
    else:
        require(not args, "请直接用 orca team mail-check 取回原回执")
        output = data
    if not probe.get("complete"):
        if reader:
            row["reader"] = reader
        if probe["method"] == "worker-start" and row.get("modelStarting"):
            import model_start
            model_start.finish(row,0,data)
        else:
            _receipt(row, probe["method"], data)
        row.pop("mailPending")
        probe.update(complete=True, identity=_identity(row))
        commit(s)
    return output


def transfer(s, source, target, run_id):
    """Owner-only transfer of a reader. Never transfer a Task or confer a role."""
    from org_state import verify, commit
    a, b = s["sessions"][source],s["sessions"][target]
    require(a.get("reader") and a.get("mailPending") != REVIEW,
            "临时收信复核请原会话用 orca team mail-check，不可转交")
    reader = a["reader"]
    require(source != target and a["runtime"] == b["runtime"] and a["common"] == b["common"]
            and a["root"] == b["root"] and reader["id"] == token(run_id)
            and (a.get("mailPending") or a["status"] in ("lost","closed"))
            and b["role"] != "worker" and not b["native"] and not b.get("pending")
            and not b.get("reader") and not b.get("mailPending")
            and not any(x.get("manager")==target and x["status"]=="active" for x in s["sessions"].values())
            and not any(r.get(k) for r in (a,b) for k in ("busy","continuing","stopPlan","stopFence")),
            "需要同仓、独立、无其他 Run 的空闲主管")
    host = verify(b, True)
    def show():
        run=host.call("orchestration","run-show","--id",run_id,"--full")["run"]
        require(run["id"] == run_id and run["legacy"] == 0)
        return run
    run=show()
    if not a.get("transfer"):
        require(current(host,b) is None and (
                (run["coordinator_handle"] == a["term"] and run["consumer_generation"] == reader["generation"]
                 and a["status"]=="active" and verify(a,True))
                or (run["coordinator_handle"] is None and run["consumer_generation"] == reader["generation"]+1)),
                "Run 读者或消费代数已变化")
        a["transfer"]=dict(target=target, request=str(uuid.uuid4()), epoch=b["epoch"],
                           generation=run["consumer_generation"])
        commit(s)
        host.call("orchestration","run-use","--id",run_id,"--from",b["term"],
                  "--retry-request",a["transfer"]["request"],"--full")
    op=a["transfer"]
    run=show()
    require(op["target"]==target and op["epoch"]==b["epoch"] and run==current(host,b)
            and run["coordinator_handle"]==b["term"] and run["consumer_generation"]==op["generation"]+1,
            "邮箱接任未确认，请核对原请求与消费代数，禁止重发")
    b.update(reader=proof(b,run), inheritedMail=run_id, pastReader=True)
    a.pop("reader")
    a.pop("inheritedMail",None)
    a.pop("transfer")
    a.pop("mailPending",None)
    s["version"]+=1
    commit(s)
    return dict(runId=run_id, previous=source, reader=target, generation=run["consumer_generation"],
                scope="仅收信与回答，未转移派发或历史停止权")
