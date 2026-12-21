"""One field-only request per direct employee. All decisions are under the organization lock."""
import re
import time

import model_choices as choices
import model_session as client
import org_mail
import org_policy as policy
import org_recovery as recovery
import org_state as db
import org_stop
from worktree_host import Refused, require

SCOPE = "需要同届、在职、直接受管的下级和本单身份。通信授权、同目录和旧派发不授予控制权"
PENDING = "已有待处理选型。请按原 SID 和请求号 check，禁止重发"
STATES = {
    "queued": "尚未发出。等待可核验的空闲边界，允许 cancel。不保证赶在自动唤醒前",
    "cancelled": "未发出，已撤销",
    "expired": "未发出。身份或边界已变化、超时或无法核实，请重新核对原会话",
    "issuing": "可能已发出。只可 check 或正常收尾，禁止重发",
    "unknown": "回执或身份未确认。只可 check 或正常收尾，禁止重发",
    "awaiting_turn": "设置已回读，尚无后续响应证据。等正常业务轮次后 check，不自动发消息",
    "carried": "设置已回读后发生续单。旧请求已封存，新单可用 show 查看实际轮次",
    "confirmed": "同一客户端已记录匹配的新轮次和回答。无线上订阅、计费或服务端证明",
    "unchanged": "当前设置和已观察的轮次均符合要求，未发出变更",
    "refused": "写入前的身份或空闲条件不符，未发出。请核查原会话",
    "proposed": "只提交给直属主管。须由其在原管理链下明确接受",
    "unsupported": "没有可核验的原地控制通道。" + choices.HANDOVER,
}
ERRORS = (*recovery.ERRORS, AttributeError, RuntimeError)
TTL = 600


def active(s, sid, *, supervisor=False):
    row = policy._active(s,sid)
    org_stop.require_free(row,scoped=supervisor)
    require(not any(row.get(k) for k in ("pending","inheritedMail","transfer","mailPending","continuing","abandonFence")), SCOPE)
    return row


def manager(s, row):
    require(row is active(s,row["id"],supervisor=True) and row["role"] in ("leader","director","od"), SCOPE)
    db.eligible(s,row)
    return db.verify(row,True)


def direct(s, a, w):
    require(w is active(s,w["id"]) and w.get("manager") == a["id"]
            and w["runtime"] == a["runtime"] and w["role"] in ("worker","leader")
            and (w["role"] == "worker" or a["role"] in ("director","od"))
            and (a["common"] == w["common"] or a["role"] == "od")
            and w["mode"] == "run" and policy.can_manage(s,a["id"],w["id"]), SCOPE)
    org_stop.fences.separate(s,a,w)
    if w["native"]:
        c = w["custody"]
        require(w["managerEpoch"] == a["epoch"] and w["creator"] == a["id"]
                and c["coordinator"] == a["term"] and c["owner"] == c["dispatch"]
                and c["endpoint"] == w["instance"] and c["run"] == a["reader"]["id"]
                and c["generation"] == a["reader"]["generation"], SCOPE)
    else:
        require(not w.get("custody") and (w.get("job") or {}).get("id") and w.get("creator"), SCOPE)


def binding(row):
    rec = row.get("recovery") or {}
    return client.digest([*[row.get(k) for k in (
        "id","manager","managerEpoch","creator","role","epoch","fullEpoch","root","priv","pid","mode",
        "term","instance","runtime","tree","worktree","project","device","inode","common","branch",
        "cid","agent","native","custody","continuedFrom","fixed")],(row.get("job") or {}).get("id"),
        *[rec.get(k) for k in ("engine","containerStart","image","volumeIdentity","mountIdentity")]])


def audit(s, op, status, *, tell=True):
    op.update(state=status, updatedAt=time.time())
    w = s["sessions"][op["sid"]]
    if status not in ("queued","issuing") and w.get("modelQueued") == op["key"]:
        w.pop("modelQueued")
    if tell:
        who = [op["actor"], op["sid"]]
        if op.get("proposal"):
            prop = s["modelRequests"][op["proposal"]]
            d = s["sessions"][prop["actor"]]
            if binding(d) == prop["source"] and binding(w) == prop["target"]:
                who.append(d["id"])
                prop.update(state=status, updatedAt=op["updatedAt"],
                            observed=op.get("observed"),receiptConfirmed=op["receiptConfirmed"])
        if status in ("expired", "cancelled"):
            who = [sid for sid in who if s["sessions"][sid].get("status") == "active"
                   and (sid != op["actor"] or binding(s["sessions"][sid]) == op["source"])]
        if op.get("via"):
            who.append(op["via"])
        pair = op["requested"]
        label = "选型 {} {} {} {}".format(op["key"],pair["model"] or "沿用",pair["effort"] or "沿用",status)
        # This is an inbox notice, never PTY input or an automatic wake-up.
        policy._record(s,op["actor"],label,[op["sid"]],None,dict(state=status),who,result=status)
    s["version"] += 1
    db.commit(s)


def result(op):
    status = op["state"]
    return {**{k:op.get(k) for k in ("sid","request","state","requested","desired","receiptConfirmed",
                                     "createdAt","updatedAt","observed","launch","settings","via","acceptedBy")},
            "next":("空闲但该轮未回答，可能已中断。保留至下一次有完整回答的空闲边界或到期。"
                    "如先续单请用 team model cancel 取消未发选型，再核实原交付和留任"
                    if status=="queued" and op.get("noAnswer") else STATES[status]),
            "guaranteedBeforeWake":False}


def verify_order(s, a, w, op, *, issuing=False):
    require(op["actor"] == a["id"] and op["sid"] == w["id"]
            and binding(a) == op["source"] and binding(w) == op["target"],SCOPE)
    if op.get("proposal"):
        prop = s["modelRequests"][op["proposal"]]
        d = s["sessions"][prop["actor"]]
        require(prop["acceptedBy"] == op["key"] and prop["requested"] == op["requested"], SCOPE)
        indirect(s,d,w,prop)
    owner = manager(s,a)
    direct(s,a,w)
    db.eligible(s,w)
    local = db.verify(w,True)
    if issuing:
        require(op["expires"] > time.time() and not a.get("busy") and not w.get("busy"),SCOPE)
        from org_resources import _bridge
        for row in (a,w):
            _bridge(row,time.monotonic()+2)
    if w["native"]:
        c = w["custody"]
        org_mail.authorize(s,a,owner,c["run"])
        info = org_stop._show(owner,c["dispatch"])
        b = org_stop._binding(info)
        require(all(b[k] == c[k] for k in ("dispatch","task","run"))
                and all(b[k] == w[k] for k in ("term","instance","runtime","tree"))
                and b["creator"] == (a.get("custody") or {}).get("dispatch")
                and b["prior"] == w.get("continuedFrom",[]), SCOPE)
        dispatch = org_stop.latest(owner,a,b)
        kept = info["terminalResource"]
        if info["worker"]["state"] == "succeeded":
            org_stop._live(org_stop.RELEASE,info)
            require(dispatch["status"] == info["dispatch"]["status"] == "completed"
                    and kept["releaseState"] == "retained" and kept["retainedReason"] == "user_requested"
                    and not info.get("autoReleaseAt") and not kept.get("autoReleaseAt"), SCOPE)
        else:
            org_stop._live(org_stop.STOP,info)
            require(dispatch["status"] == info["dispatch"]["status"] == "dispatched"
                    and info["dispatch"]["capabilityRevokedAt"] is None, SCOPE)
        require(info["worker"]["startOptions"]["launch"]["effective"]["agent"] == w["agent"], SCOPE)
        if not w.get("continuedFrom"):
            launch = info["worker"]["startOptions"]["launch"]
            request = w["recovery"].get("selection") or {}
            require(all(launch["requested"][k] == request.get(k) for k in ("model","effort")),SCOPE)
            # An attached, verified client now has a session ID. pin() checks the
            # original channel, version, launcher, engine and container separately.
            choices.match_launch(w["recovery"], request, launch["effective"])
        stamp = [b["resource"],c["dispatch"],c["task"],c["generation"]]
    else:
        order = s["starts"].get(op["jobKey"])
        require(order and order["id"] == w["job"]["id"] and order["state"] == "started"
                and order["actor"] == w["creator"] and order["session"] == w["id"]
                and order["cid"] == w["cid"] and order["instance"] == w["instance"]
                and order["terminal"] == w["term"] and order["tree"] == w["worktree"]
                and order["agent"] == w["agent"] and order.get("selection") == w["recovery"]["selection"]
                and (not issuing or w["job"]["state"] == "working"), SCOPE)
        stamp = [w["job"]["id"]]
    require(op.get("order",stamp) == stamp, SCOPE)
    op["order"] = stamp
    client.pin(local,w)
    return local


def description(w):
    rec = w.get("recovery") or {}
    return dict(sid=w["id"], agent=w["agent"], launch=client.pair(rec), requested=rec.get("selection"),
                launchedAt=w.get("created"), source="host launcher argv", version=rec.get("version"),
                verifiedSession=rec.get("verified") is True, inPlace=client.configured(w))


def current(s,a,w):
    out = description(w)
    key = w.get("modelRequest")
    if key:
        op = s["modelRequests"][key]
        if binding(a) == op["source"] and binding(w) == op["target"]:
            out["lastRequest"] = result(op)
    if not out["inPlace"]:
        out.update(state="unsupported",next=STATES["unsupported"])
        if w["agent"] in ("claude","codex") and out["verifiedSession"]:
            try:
                row = w["recovery"]
                local = db.verify(w,True)
                recovery.match_runtime(local,w)
                p = recovery.probe(local,w,row["sessionId"],"continuation")
                require(all(p[k] == row[k] for k in ("process","writer","version","isolated")))
                if w["agent"]=="claude":
                    seen=p.get("observed") or {}
                    require(seen.get("answered") and choices.valid(seen["model"]) and
                            (seen["effort"] is None or seen["effort"] in choices.LEVELS["claude"]))
                    out["observed"]=dict(**client.pair(seen),source="Claude assistant + turn_duration",
                                         observedAt=time.time())
                else:
                    observe(out,p)
            except ERRORS:
                pass
        return out
    try:
        probe = template(s,a,w,"",{},None)
        local = verify_order(s,a,w,probe)
        live = client.invoke(local,w)
        observe(out,live)
        client.authorized(w,live,continuing=True)
        out.update(state="idle" if live["settings"]["idle"] else "busy",
                   next="空闲可申请变更，忙时排队。已发请求用 check 核对，不保证赶在自动唤醒前")
    except ERRORS:
        out.update(state="unverified",next=client.NO_PROOF+"。已有请求先 check，核对是否外部变更")
    return out


def observe(dest, live):
    seen = live.get("observed")
    now = time.time()
    if seen and seen["answered"] and client.safe_pair(seen):
        dest["observed"] = dict(**client.pair(seen),source="Codex turn_context + response + task_complete",
                                observedAt=now)
    if live.get("settings"):
        dest["settings"] = dict(**client.pair(live["settings"]),idle=live["settings"]["idle"],
                                source="Codex thread/read", observedAt=now)


def template(s,a,w,name,requested,proposal):
    now = time.time()
    op = dict(key=a["id"]+"/"+name, actor=a["id"],sid=w["id"],request=name,createdAt=now,
              source=binding(a),target=binding(w),requested=requested,proposal=proposal,
              receiptConfirmed=False,expires=now+TTL,launch=description(w)["launch"])
    if not w["native"] and client.configured(w):
        matches = [k for k,r in s["starts"].items() if r["id"] == w["job"]["id"]]
        require(len(matches) == 1,SCOPE)
        op["jobKey"] = matches[0]
    return op


def basis(w,op,confirmed=None):
    rec = w["recovery"]
    record = dict(request=op["key"],session=rec["sessionId"], authority=client.digest(
        [rec[k] for k in client.PINS]), desired=op["desired"], policy=op["policy"],provider=op["provider"],
        priorTurn=op["priorTurn"],priorId=op["priorId"],ack=op["receiptConfirmed"])
    if confirmed:
        record.update(confirmedTurn=confirmed["turn"], confirmedAt=time.time())
    rec["modelBasis"] = record
    rec.pop("modelUncertain",None)


def validate(w,op,live,*,first=False):
    current = live["settings"]
    seen = live["observed"]
    client.authorized(w,live)
    if first:
        wanted = op["requested"]
        require(not (current["effort"] == "persistent" and wanted["effort"]),
                "不能用档位变更退出 persistent。只能选同样支持它的模型")
        op.update(previous=client.pair(current),provider=current["provider"],policy=seen["policy"],
                  desired={k:wanted[k] or current[k] for k in ("model","effort")},
                  client=client.digest([live[k] for k in client.PINS]))
    require(op["provider"] == current["provider"] and op["policy"] == seen["policy"]
            and op["previous"] == client.pair(current) == client.pair(seen)
            and op["client"] == client.digest([live[k] for k in client.PINS]), client.CHANGED)
    observe(op,live)
    op["noAnswer"] = current["idle"] and not seen["answered"]
    return current["idle"] and seen["answered"]


def reconcile(s,a,w,op):
    # Never re-enter issue(), even if a prior bridge died after its fsync.
    if op["state"] not in ("issuing","unknown","awaiting_turn"):
        return result(op)
    require(w.get("modelRequest") == op["key"], PENDING)
    try:
        local = verify_order(s,a,w,op)
        live = client.invoke(local,w)
        seen, current = live["observed"], live["settings"]
        require(op["client"] == client.digest([live[k] for k in client.PINS])
                and seen["policy"] == op["policy"] and current["provider"] == op["provider"],client.CHANGED)
        require(client.pair(current) == op["desired"],client.CHANGED)
        if seen["id"] == op["priorId"] or not seen["answered"]:
            require(seen["id"] != op["priorId"] or live["turn"] == op["priorTurn"],client.CHANGED)
            return result(op)
        require(client.pair(seen) == op["desired"],client.CHANGED)
        verify_order(s,a,w,op)
    except ERRORS:
        w["recovery"]["modelUncertain"] = op["key"]
        if op["state"] != "unknown":
            audit(s,op,"unknown")
        return result(op)
    observe(op,live)
    basis(w,op,live)
    audit(s,op,"confirmed")
    return result(op)


def issue(s,a,w,op):
    require(op["state"] == "queued" and w.get("modelQueued") == op["key"] == w.get("modelRequest"), PENDING)
    if (w.get("busy") or a.get("busy")) and time.time() < op["expires"]:
        return result(op)
    try:
        local = verify_order(s,a,w,op,issuing=True)
        live = client.invoke(local,w)
        prior = op.get("noAnswer")
        if not validate(w,op,live):
            if prior != op.get("noAnswer"):
                db.commit(s)
            return result(op)
    except ERRORS:
        audit(s,op,"expired")
        return result(op)
    op["priorId"] = live["observed"]["id"]
    op["priorTurn"] = live["turn"]
    if op["previous"] == op["desired"]:
        audit(s,op,"unchanged")
        return result(op)
    rec = w["recovery"]
    rec["modelUncertain"] = op["key"]
    # Only an affirmative local refusal can leave this durable issue barrier.
    w.pop("modelQueued")
    audit(s,op,"issuing",tell=False)
    try:
        reply = client.invoke(local,w,change=op["desired"],expected=live)
    except ERRORS:
        reply = {}
    if reply.get("outcome") in ("refused","busy") and not reply.get("ack"):
        rec.pop("modelUncertain")
        if reply["outcome"] == "busy":
            w["modelQueued"] = op["key"]
            audit(s,op,"queued",tell=False)
        else:
            audit(s,op,"refused")
        return result(op)
    op["receiptConfirmed"] = reply.get("ack") is True
    try:
        require(op["receiptConfirmed"] and reply.get("outcome") == "accepted"
                and reply["settings"]["provider"] == op["provider"]
                and client.pair(reply["settings"]) == op["desired"],PENDING)
        # Do not claim another turn. Independently recheck ownership and reload
        # the same thread after the native mutation acknowledgement.
        local = verify_order(s,a,w,op)
        fresh = client.invoke(local,w)
        require(client.pair(fresh["settings"]) == op["desired"]
                and fresh["settings"]["provider"] == op["provider"]
                and fresh["observed"]["policy"] == op["policy"]
                and op["client"] == client.digest([fresh[k] for k in client.PINS]),PENDING)
        observe(op,fresh)
        basis(w,op)
    except ERRORS:
        audit(s,op,"unknown")
        return result(op)
    audit(s,op,"awaiting_turn")
    return result(op)


def continued(s,w):
    op = s["modelRequests"][w["modelRequest"]]
    require(op["state"] not in ("queued","unknown","issuing"),PENDING)
    if op["state"] == "awaiting_turn":
        require(op["receiptConfirmed"] and w["recovery"]["modelBasis"]["request"] == op["key"],PENDING)
        op.update(state="carried",updatedAt=time.time())
    # Never re-run a request against the next Dispatch. Keep the immutable
    # launcher and the authorized, same-client settings for live comparison.
    w.pop("modelRequest")


def tick(sid,cid):
    """Called only by the existing per-CID recovery observer. A hint grants no authority."""
    with db.locked() as s:
        w = s["sessions"][sid]
        key = w.get("modelQueued")
        if not key or w["cid"] != cid:
            return
        op = s["modelRequests"][key]
        issue(s,s["sessions"][op["actor"]],w,op)


def indirect(s,d,w,op=None):
    # A proposal never calls worker-show on a descendant or consumes a lower Run.
    require(d["role"] in ("director","od") and w["role"] == "worker",SCOPE)
    manager(s,d)
    leader = active(s,w["manager"],supervisor=True)
    org_stop.fences.separate(s,d,leader)
    org_stop.fences.separate(s,leader,w)
    require(leader["role"] == "leader" and leader["manager"] == d["id"]
            and w["creator"] and (w["native"] or w.get("job"))
            and d["runtime"] == leader["runtime"] == w["runtime"]
            and policy.can_manage(s,d["id"],w["id"]),SCOPE)
    if op:
        require(op.get("via") == leader["id"] and op["sid"] == w["id"]
                and binding(d) == op["source"] and binding(leader) == op["viaPin"]
                and binding(w) == op["target"],SCOPE)
    return leader


def parse(args, keys):
    require(len(args)%2 == 0)
    opts = {}
    for k,v in zip(args[::2],args[1::2]):
        require(k in keys and k not in opts and v and not v.startswith("-"), "选型选项无效或重复")
        opts[k] = v
    name = opts.get("--request","")
    require(re.fullmatch("[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}",name), "请提供唯一的 --request 名")
    return name,opts


def handle(s,a,args):
    host = manager(s,a)
    if args[:1] == ["list"] and len(args) <= 2:
        names = [args[1]] if len(args) == 2 else choices.LEVELS
        return [choices.catalog(host,a,name) for name in names]
    require(len(args) >= 2, "用法 orca team model list|show|set|check|cancel|propose|accept|proposal")
    command,sid,*rest = args
    w = active(s,sid)
    if command == "show":
        require(not rest)
        direct(s,a,w)
        db.verify(w,True)
        return current(s,a,w)
    require(command in ("set","propose","accept","proposal","cancel","check"))
    fields = ["--model","--effort"] if command in ("set","propose") else ["--proposal"] if command=="accept" else []
    name,opts = parse(rest,["--request",*fields])
    key = a["id"]+"/"+name
    log = s.setdefault("modelRequests",{})
    old = log.get(key)
    if command in ("check","cancel","proposal"):
        require(old and old["sid"] == sid and old["source"] == binding(a) and old["target"] == binding(w), SCOPE)
        if old.get("via"):
            indirect(s,a,w,old)
        else:
            direct(s,a,w)
            db.verify(w,True)
        if command == "cancel":
            require(old["state"] in ("queued","proposed","cancelled") and not old.get("acceptedBy"),
                    "只能撤销未执行、未被接受的请求")
            if old["state"] != "cancelled":
                audit(s,old,"cancelled")
        elif command == "check" and not old.get("via"):
            return reconcile(s,a,w,old)
        else:
            require(old.get("via"))
        return result(old)
    via = None
    if command == "propose":
        via = indirect(s,a,w)
    else:
        direct(s,a,w)
        db.verify(w,True)
    proposal = opts.get("--proposal")
    if command == "accept":
        require(proposal and proposal in log,SCOPE)
        prop = log[proposal]
        require(prop.get("via") == a["id"] and prop["sid"] == sid,SCOPE)
        indirect(s,s["sessions"][prop["actor"]],w,prop)
        requested = prop["requested"]
    else:
        requested = choices.choice(w["agent"],opts.get("--model"),opts.get("--effort"),single=True)
        require(any(requested.values()), "请选择 --model 或 --effort")
    if old:
        require(old["sid"] == sid and old["source"] == binding(a) and old["target"] == binding(w)
                and old.get("proposal") == proposal and bool(old.get("via")) == bool(via)
                and old["requested"] == requested, "请求号冲突或任期已变，禁止重复操作")
        return result(old)
    require(sum(v["actor"] == a["id"] and v["createdAt"] > time.time()-600
                for v in log.values()) < 24, "选型请求过于频繁，十分钟内最多 24 次")
    op = template(s,a,w,name,requested,proposal)
    if via:
        op.update(via=via["id"],viaPin=binding(via))
        log[key] = op
        audit(s,op,"proposed")
        return dict(result(op),proposal=key)
    if proposal:
        require(prop["state"] == "proposed" and not prop.get("acceptedBy")
                and time.time() < prop["expires"],SCOPE)
        prop["acceptedBy"] = key
    if not client.configured(w):
        log[key] = op
        audit(s,op,"unsupported")
        return result(op)
    prior = log.get(w.get("modelRequest"))
    require(not prior or prior["state"] not in ("queued","issuing","unknown","awaiting_turn"),PENDING)
    local = verify_order(s,a,w,op)
    live = client.invoke(local,w)
    idle = validate(w,op,live,first=True)
    catalog = choices.catalog(local,w,"codex")
    require(catalog.get("version") == "codex-cli " + live["version"], client.CHANGED)
    # The protocol does not always expose the speed tier. Demand compatibility
    # whenever the previous model could have been running fast.
    items = {v["model"]:v for v in catalog["models"]}
    prior = items.get(op["previous"]["model"])
    require(prior, "无法核对原模型和速度兼容性")
    choices.available(catalog,**op["desired"],fast=prior["preservesFast"] or w["recovery"].get("fast"))
    log[key] = op
    w["modelQueued"] = w["modelRequest"] = key
    audit(s,op,"queued",tell=bool(not idle or a.get("busy") or w.get("busy")))
    if not idle:
        return result(op)
    return issue(s,a,w,op)
