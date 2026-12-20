"""A Run reader is a capability of one appointment, terminal instance and generation."""
from pathlib import Path
import uuid

from worktree_host import Refused, decode, read, require, token

PENDING = "旧 Run 邮箱待解绑。原生仍可能提示收信，请 Owner 核对 lead transfer-mail"
STALE = "未核实本届任命的 Run 与消费代数，禁止处理旧信或重派"
MAIL = {"check", "reply", "send", "ask", "request-show"}
MUTATE = {"worker-start", "task-create", "task-update", "run-create"}


def option(args, key):
    require(args.count(key) <= 1, "选项不能重复")
    return args[args.index(key)+1] if key in args else None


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


def direct_unread(host, row):
    """An implicit peek can select a fixed Leader's downstream Run instead.
    Ask only for the recorded upstream mailbox. No arbitrary inbox selector
    or message text is ever returned to an employee by this helper.
    """
    c = row["custody"]
    target = "dispatch:"+token(c["dispatch"])
    page = host.call("orchestration","inbox","--terminal",target,"--limit","50","--full")
    messages = page["messages"]
    require(not page.get("hasMore") and not page.get("truncated") and
            page["count"] == len(messages) < 50 and all(
                m["to_handle"]==target and m["run_id"]==c["run"] and m["read"] in (0,1)
                for m in messages), "上行收件箱身份或完整性不明")
    return [m for m in messages if not m["read"]]


def clear_inbox(host, row):
    """Never acknowledge on behalf of the employee. Orca can follow through on unread mail."""
    page = mailbox(host, row)
    require(not page.get("hasMore") and not page.get("truncated") and page["messages"] == [],
            "仍有未读原生消息，可能自动追单。请本人 check 并处理后再交付或续单")
    if row.get("reader") and row.get("custody"):
        require(not mailbox(host,row,run=row["reader"]["id"])["messages"],"下级 Run 仍有未读消息")
        if page.get("runId")==row["reader"]["id"]:
            require(not direct_unread(host,row),"上行派发仍有未读消息，请先核对并处理")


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


def reply_scope(s, host, row, run, message):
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
            require(not c and addr == row["term"] and not msg.get("run_id"), STALE)
        require(msg["type"] == "question", "只有当前有效提问可用原生 reply，普通通信请用 team send")
        sender = msg["from_handle"]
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
            row["replyTarget"]=did
        else:
            require(sender.startswith("term_") and not host.native(token(sender)),
                    "问题来源已绑定派发，禁止回复旧地址")
        return
    raise Refused("请按原生当前邮箱的提问编号回复，旧线程或其他邮箱不可用")


def context(row):
    return [row["epoch"], dict(row.get("reader") or {}), (row.get("custody") or {}).get("dispatch")]


def begin(s, row, host, args):
    sub = args[1]
    if "--help" in args:
        return
    require("--dispatch-capability" not in args, "使用当前终端的原生归属，不接受外部派发凭证")
    run = option(args, "--run")
    if sub == "send" and option(args,"--to") and row["role"] != "worker":
        raise Refused("普通通信请用 team send，明确续单请用 team continue，禁止向派发地址发信")
    if sub == "send" and ("--interrupt" in args or "--thread-id" in args):
        raise Refused("请用当前问题的 reply 或 team send，不能续用历史线程")
    if sub not in MAIL | MUTATE and not run and sub not in ("run-current","run-list","run-show") and (
            not row.get("reader") and not row.get("mailPending")):
        return
    require(not row.get("mailPending"), PENDING)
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
            clear_inbox(host,row)
    if sub in MAIL | MUTATE:
        row["recordReceipt"] = sub


def finish(s, row, rc):
    from org_state import Local
    row.pop("replyTarget",None)
    creating = row.pop("newRun",None)
    checking = row.pop("checking",False)
    capture = row.pop("recordReceipt",False)
    if creating or checking:
        host = Local(row["runtime"],row["project"])
        run = current(host,row)
        if creating and run:
            require(run["consumer_generation"] == 1 and row["role"] != "worker"
                    and not row.get("mailPending") and not row.get("reader"), STALE)
            row["reader"] = proof(row,run)
        if checking:
            require((proof(row,run) if run else None)==row.get("reader"), STALE)
    if capture and rc == 0:
        try:
            obj = decode(read(Path(row["priv"])/"out", 524288))
            req = obj["result"]["mutation"]["requestId"]
            if obj.get("_meta",{}).get("runtimeId")==row["runtime"]:
                row.setdefault("receipts",{})[token(req)] = dict(method=capture,scope=context(row))
        except (KeyError, TypeError, AttributeError, OSError, ValueError, Refused):
            pass  # Text output is never a receipt or authority.


def transfer(s, source, target, run_id):
    """Owner-only transfer of a reader. Never transfer a Task or confer a role."""
    from org_state import verify, commit
    a, b = s["sessions"][source],s["sessions"][target]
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
