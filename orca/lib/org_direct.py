"""Native questions, answers and interrupt intent. All mutations hold the host registry lock.

Never address a Dispatch with status, dispatch or handoff. Those types can start new work.
An ordinary message is potentially known from the moment of native admission. The registry
keeps hashes and capability/receipt evidence only. It is neither a mailbox nor a replay queue.
"""
from hashlib import sha256
import time
import uuid

import org_mail
from org_mail import bound
from org_models import binding as identity, direct, manager
import org_policy
import org_state as db
import org_stop
from worktree_host import NoEffects, Refused, require, token

MODES = ("notice", "immediate", "handover", "interrupt", "codex-interrupt")
STOPPING = ("handover", "interrupt", "codex-interrupt")
COMMANDS = ("direct", "direct-check", "acknowledge")
UNKNOWN = "只按原请求 direct-check。不要重发、续单或把消息当成交付"
SCOPE = "请核对在职任期、合法授权、原终端、邮箱及当前派发"
ERRORS = org_stop.OBSERVE_ERRORS
FALLBACK = "not available for this agent (delivered as normal mail)"


def binding(row):
    # OD adds a separate privilege. A Director-to-OD switch does not transfer
    # the original Run or an ordinary message. Recheck the live grant each time.
    return identity(dict(row,role="director",fullEpoch=None)
                    if row["role"] in ("director","od") else row)


def note(value):
    require(isinstance(value,str) and value.strip() and len(value.encode()) <= 4096
            and not value.lstrip().startswith("-") and all(c=="\n" or c.isprintable() for c in value),
            "请提供不含控制符的正文，最多 4096 字节")
    return value


def digest(body):
    return sha256(body.encode()).hexdigest()


def fields(args, names):
    require(len(args) == len(names)*2 and set(args[::2]) == set(names), "选项缺失、重复或不允许")
    return dict(zip(args[::2], args[1::2]))


def recipient(s, a, did):
    candidates = [w for w in s["sessions"].values() if w["runtime"] == a["runtime"]
                  and w["status"] == "active" and (w.get("custody") or {}).get("dispatch") == did]
    require(len(candidates) == 1, SCOPE)
    return candidates[0]


def target(s, a, did, *, delivering=False):
    """Use both Run and physical assignment evidence, not just a remembered SID."""
    w = recipient(s,a,did)
    require(w["native"] and not a.get("busy") and not w.get("busy") and a["common"] == w["common"]
            and a.get("reader") and not w.get("abandonFence"), SCOPE)
    host = manager(s, a)
    direct(s, a, w)
    db.eligible(s,w)
    db.verify(w,True)
    c = w["custody"]
    org_mail.authorize(s,a,host,c["run"])
    info = org_mail.active(host,w)
    b = org_stop._binding(info)
    require(b["term"] == w["term"] and b["tree"] == w["tree"] and b["prior"] == w.get("continuedFrom",[])
            and b["creator"] == (a.get("custody") or {}).get("dispatch")
            and info["worker"]["startOptions"]["launch"]["effective"]["agent"] == w["agent"]
            and org_stop.latest(host,a,b)["status"] == "dispatched", SCOPE)
    org_stop._live(org_stop.STOP,info)
    if w.get("reader"):
        org_mail.authorize(s,w,db.verify(w,True),w["reader"]["id"])
    if delivering:
        require(not (w.get("recovery") or {}).get("modelUncertain"), "选型请求不明，请先核对。协作收尾可用 handover")
    pin = dict(source=binding(a), target=binding(w), reader=dict(a["reader"]), binding=b)
    return bound(host,a),w,pin,info


def control_target(s,a,did):
    """A control which affects a live prompt or revokes a capability needs the original container too."""
    host,w,pin,info=target(s,a,did)
    require(org_stop.cid_for(host,w["term"])==w["cid"], SCOPE)
    pin["container"]=org_stop._live_container(host,w)
    return host,w,pin,info


def endpoint(row):
    if row.get("reader"):
        return "run:"+token(row["reader"]["id"])
    if row.get("custody"):
        return "dispatch:"+token(row["custody"]["dispatch"])
    return token(row["term"])


def run_id(row):
    return (row.get("reader") or {}).get("id") or (row.get("custody") or {}).get("run")


def member(s,row):
    require(row is org_policy._active(s,row["id"]) and not any(row.get(k) for k in
            ("pending","busy","inheritedMail","mailPending","transfer","abandonFence")),SCOPE)
    org_stop.require_free(row,scoped=True)
    db.eligible(s,row)
    host=db.verify(row,True)
    if row.get("reader"):
        org_mail.authorize(s,row,host,row["reader"]["id"])
    else:
        require(org_mail.current(host,row) is None,org_mail.STALE)
    if row["native"]:
        info=org_mail.active(host,row)
        b=org_stop._binding(info)
        require(b["term"]==row["term"] and b["tree"]==row["tree"] and b["prior"]==row.get("continuedFrom",[])
                and b["runtime"]==row["runtime"] and info["observation"]["exactWorker"] is True,SCOPE)
    return host


def route(s,a,w,reply=False):
    """A peer grant allows mail only. Control modes must also pass target()."""
    org_policy._proof(s,a["id"],w["id"],reply)
    require(a["runtime"]==w["runtime"] and a["term"]!=w["term"] and a["instance"]!=w["instance"]
            and a["cid"]!=w["cid"],SCOPE)
    org_stop.fences.separate(s,a,w)
    org_stop.fences.separate(s,w,a)
    host=member(s,a)
    member(s,w)
    return bound(host,a)


def subject(op):
    label="ccbox "+op["mode"]+" "+op["request"]
    if op.get("legacy"):
        label+=" reply "+op["legacy"]
    if op["mode"] in STOPPING:
        label+=" "+op["dispatch"]+" · team acknowledge partial/ready"
    return label


def record(s,op,state):
    op.update(state=state,updatedAt=time.time())
    org_policy._record(s,op["actor"],"原生通信 "+op["mode"]+" "+op["request"],[op["sid"]],None,
                       dict(dispatch=op["dispatch"],state=state),[],result=state)
    s["version"]+=1
    db.commit(s)


def result(op):
    value={k:op.get(k) for k in ("request","mode","dispatch","sid","state","receiptConfirmed",
        "receiptSource","message","wake","interrupt","interrupted","collected","acknowledged",
        "outcome","answer","createdAt","collectedAt","confirmedAt","refusal","collectionSource",
        "wire","warnings","deliveryContract","reply","answerWire","answerState")}
    value.update(id=op.get("message"),sender=op["actor"],to=op["sid"],at=op["createdAt"],kind="message",
                 status=op["state"],via="orca")
    value["next"]=(UNKNOWN if op["state"] in ("issuing","unknown") else
        "原生拒绝，未另投。需要时另行选择普通通知或协作收尾" if op["state"]=="refused" else
        "本人已交接，请核对文件、工具和原单结果。部分交付不能报成功" if op.get("outcome") else
        "有原生回复，请在当前邮箱核对。回复不代表执行或完成" if op.get("answer") else
        "等待原员工核对后明确交接，尚未证明工具停止或交付。硬停止须另选 worker-stop"
        if op["mode"] in STOPPING else
        "原生接受或收取不能证明阅读或执行。收件和答复使用 orchestration check 和 reply")
    return value


def verify_message(op,m):
    require(m["to_handle"]==op["address"] and m["from_handle"]==op["fromTerm"]
            and m["run_id"]==op["run"] and digest(m["body"])==op["bodyHash"],UNKNOWN)
    if op.get("reply"):
        require(m["type"]=="status" and m["thread_id"]==op["reply"],UNKNOWN)
    else:
        require(m["type"]=="question" and m["subject"]==subject(op),UNKNOWN)
    return token(m["id"])


def accept(op,raw,*,historical=False):
    if not historical:
        require(raw["mutation"]["requestId"]==op["wire"] and raw["mutation"]["replayed"] is False,UNKNOWN)
    require(not any(k in raw for k in ("delivery","followUpOf","dispatchId","taskId","lifecycle","messages")),UNKNOWN)
    key=verify_message(op,raw["message"])
    notices=[token(v["code"]) for v in raw.get("warnings",[])]
    if op["mode"]=="interrupt":
        value=raw.get("interrupt")
        op["interrupt"]=("requested" if value=="stop requested" else "normal-mail" if value==FALLBACK else "unknown")
    op.update(message=key,receiptConfirmed=True,warnings=notices,
              deliveryContract=raw["message"].get("delivery_contract"),
              wake="held" if "recipient_delivery_held" in notices else "unconfirmed",
              receiptSource="request-show" if historical else "native",state="accepted")


def receipt(host,key,method):
    res=host.call("orchestration","request-show","--request",key,"--full")
    require(res["requestId"]==key and res["state"]=="completed"
            and res["method"]=="orchestration."+method,UNKNOWN)
    return res["receipt"]


def collected(host,op):
    if op.get("collected") or not op.get("message"):
        return
    page=host.call("orchestration","inbox","--terminal",op["address"],"--limit","1001","--full")
    matches=[m for m in org_mail._complete(page) if m["id"]==op["message"]]
    if len(matches)==1 and verify_message(op,matches[0])==op["message"]:
        if type(matches[0].get("read")) is int and matches[0]["read"]==1:
            op.update(collected=True,collectedAt=time.time(),collectionSource="native inbox.read")


def answering(op,m):
    require(m["type"]=="status" and m["thread_id"]==op["message"] and m["from_handle"]==op["toTerm"]
            and m["to_handle"]==op["returnTo"] and m["run_id"]==op["returnRun"],UNKNOWN)
    if op["mode"] in STOPPING:
        require(op.get("answerHash") and op["answerHash"]==digest(m["body"]),UNKNOWN)
        op.update(outcome=op["answerKind"],answerState="confirmed")
    op.update(acknowledged=True,confirmedAt=time.time(),answer=token(m["id"]))


def inspect(s,host,op):
    before=dict(op)
    if op["state"]=="refused":
        return result(op)
    try:
        if op["state"] in ("issuing","unknown"):
            method="reply" if op.get("reply") else "send"
            accept(op,receipt(host,op["wire"],method),historical=True)
        if op["mode"]=="codex-interrupt" and op.get("turn"):
            client_check(s,op)
    except ERRORS:
        pass
    # Only the original manager may observe the original dispatch read marker.
    # Other readers report their own native check, never a peer's Run history.
    if op["address"].startswith("dispatch:") and op.get("control"):
        try:
            w=s["sessions"][op["sid"]]
            require(w["status"]=="active" and binding(w)==op["pin"]["target"] and not w.get("abandonFence"))
            db.verify(w,True)
            collected(host,op)
        except ERRORS:
            pass
    if op.get("message") and not op.get("answer") and not op.get("reply"):
        try:
            actor=s["sessions"][op["actor"]]
            row=org_mail.mailbox(host,actor,run=(actor.get("reader") or {}).get("id"),history=True)
            for m in row["messages"]:
                if m.get("thread_id")==op["message"] and m["from_handle"]==op["toTerm"]:
                    answering(op,m)
                    break
        except ERRORS:
            pass
    if op!=before:
        db.commit(s)
    return result(op)


def client_snapshot(w):
    import model_session
    require(model_session.configured(w), "仅支持显式启用独立会话控制的 Codex。可改选协作收尾 handover")
    local=db.verify(w,True)
    model_session.pin(local,w)
    live=model_session.invoke(local,w)
    model_session.authorized(w,live,continuing=True)
    return local,live


def executing(w):
    local,live=client_snapshot(w)
    seen=live["observed"]
    require(live["settings"].get("working") and not seen["answered"] and not seen.get("aborted"),
            "无法确认该轮正在推理。可显式选择协作收尾 handover")
    return local,live


def client_stop(s,a,w,op,original):
    """The single native question is already accepted. Signal exactly that same turn, never a new one."""
    import model_session
    op["interrupt"]="not-sent"
    try:
        _,worker,pin,_=target(s,a,op["dispatch"],delivering=True)
        require(worker is w and pin==op["pin"],SCOPE)
        local,live=executing(w)
        require(live["observed"]["id"]==original["observed"]["id"] and
                all(live[k]==original[k] for k in model_session.PINS),SCOPE)
        op.update(turn=live["observed"]["id"],process=model_session.digest([live[k] for k in model_session.PINS]),
                  interrupt="unknown")
        db.commit(s)
        reply=model_session.invoke(local,w,interrupt=op["turn"],expected=live)
        if reply.get("ack") and reply.get("outcome")=="requested":
            op["interrupt"]="requested"
        elif reply.get("outcome")=="refused" and not reply.get("ack"):
            op["interrupt"]="not-sent"
    except ERRORS:
        pass
    db.commit(s)


def client_check(s,op):
    import model_session
    if op["interrupted"]!="unconfirmed":
        return
    w=s["sessions"][op["sid"]]
    if w.get("status")!="active" or w.get("abandonFence") or binding(w)!=op["pin"]["target"]:
        return
    _,live=client_snapshot(w)
    require(op["process"]==model_session.digest([live[k] for k in model_session.PINS]),SCOPE)
    seen=live["observed"]
    if seen["id"]==op["turn"] and live["settings"]["idle"]:
        if seen.get("aborted") and not seen["answered"]:
            op["interrupted"]="turn_aborted"
        elif seen["answered"]:
            op["interrupted"]="answered"


def key_for(a,key):
    require(len(token(key))<=96,"请求号过长")
    return a["id"]+"/"+key


def replay(op,a,sid,mode,did,reply,body):
    require(op["pin"]["source"]==binding(a) and op["pin"]["reader"]==a.get("reader")
            and (op["sid"],op["mode"],op["dispatch"],op.get("reply"),op["bodyHash"])
                 ==(sid,mode,did,reply,digest(body)),"同号内容、目标、派发或任期不一致")
    return result(op)


def transmit(s,a,w,body,key,mode="notice",*,did=None,reply=None,legacy=None):
    """One logical request. The lock also serializes worker_done, renewal, transfers, model writes and stop."""
    body=note(body)
    log=s.setdefault("directRequests",{})
    name=key_for(a,key)
    if name in log:
        require(log[name].get("legacy")==legacy,SCOPE)
        return replay(log[name],a,w["id"],mode,did,reply,body)
    require(sum(p["createdAt"]>time.time()-60 and p["actor"]==a["id"] for p in log.values())<20
            and len(log)<4096,"通知频率或去重记录达到上限，请稍后或由 Owner 归档")
    require(not any(p["actor"]==a["id"] and p["sid"]==w["id"] and p["state"] in ("issuing","unknown")
                    and p["pin"]["source"]==binding(a) for p in log.values()),UNKNOWN)
    host=route(s,a,w,reply is not None)
    pin=dict(source=binding(a),target=binding(w),reader=a.get("reader"))
    if did:
        direct(s,a,w)
        require(w is recipient(s,a,did) and not reply,SCOPE)
    if mode in STOPPING:
        require(not any(p["dispatch"]==did and p["mode"] in STOPPING and p["state"]!="refused"
                and not p["acknowledged"] for p in log.values()),"已有收尾要求，先核对本人回执")
    address=endpoint(w)
    if mode in ("immediate","interrupt"):
        require(address=="dispatch:"+did,
                "目标正在协调下级 Run，无法向该邮箱保证立即投递或中断。请用 notice 或 handover")
    if mode=="codex-interrupt":
        _,original=executing(w)
    if reply:
        org_mail.reply_scope(s,host,a,(a.get("reader") or {}).get("id"),reply,expected=w["id"])
    root=run_id(w) or run_id(a) or "run_unbound"
    op=dict(actor=a["id"],sid=w["id"],dispatch=did,mode=mode,control=bool(did),bodyHash=digest(body),
            fromTerm=a["term"],toTerm=w["term"],address=address,run=root,returnTo=endpoint(a),
            returnRun=run_id(a) or root,reply=reply,legacy=legacy,pin=pin,request=key,wire=str(uuid.uuid4()),
            createdAt=time.time(),receiptConfirmed=False,collected=False,acknowledged=False,
            interrupt="unknown" if mode in ("interrupt","codex-interrupt") else "not-requested",
            interrupted="unconfirmed",wake="unconfirmed")
    if reply:
        args=["reply","--id",reply,"--body",body]
    else:
        args=["send","--to",address,"--type","question","--subject",subject(op),"--body",body]
        if mode=="immediate":
            args+=["--delivery","immediate"]
        elif mode=="interrupt":
            args+=["--interrupt"]
    if did:
        host,worker,latest,_=target(s,a,did,delivering=mode!="handover")
        require(w is worker and all(latest[k]==v for k,v in pin.items()),SCOPE)
        op["pin"]=latest
    else:
        host=route(s,a,w,bool(reply))
    log[name]=op
    record(s,op,"issuing")
    try:
        raw=host.call("orchestration",*args,"--retry-request",op["wire"],"--full")
        accept(op,raw)
    except NoEffects as exc:
        if exc.request==op["wire"] and exc.data.get("effectsApplied") is False:
            op.update(state="refused",refusal=exc.code,wake="not-sent",interrupt="not-sent")
        else:
            op["state"]="unknown"
    except ERRORS:
        op["state"]="unknown"
    record(s,op,op["state"])
    if mode=="codex-interrupt" and op["state"]=="accepted":
        client_stop(s,a,w,op,original)
    return result(op)


def send(s,a,args):
    require(args,SCOPE)
    did=token(args[0])
    opts=fields(args[1:],("--request","--mode","--body"))
    key,mode,body=opts["--request"],opts["--mode"],note(opts["--body"])
    require(mode in MODES,"请选择 notice、immediate、interrupt、codex-interrupt 或 handover 中的一项")
    previous=s.get("directRequests",{}).get(key_for(a,key))
    if previous:
        return replay(previous,a,previous["sid"],mode,did,None,body)
    w=recipient(s,a,did)
    return transmit(s,a,w,body,key,mode,did=did)


def ordinary(s,a,w,body,*,request=None,reply=None):
    # A legacy key can only identify its existing letter. Never post it again.
    if request is not None and any(m.get("sender")==a["id"] and m.get("request")==request
                                   for m in s.get("mail",[]) if m["kind"]=="message"):
        return org_policy.legacy_receipt(s,a["id"],w["id"],body,reply,request)
    legacy=None
    if reply:
        original=next((m for m in s.get("mail",[]) if m["kind"]=="message" and m["id"]==reply),None)
        if original:
            # No native thread exists for these old IDs. Start one authorized
            # native exchange with the original reference. Never duplicate the body.
            require(original["sender"]==w["id"] and original["to"]==a["id"]
                    and org_policy._valid(s,original),SCOPE)
            legacy,reply=reply,None
    did=(w.get("custody") or {}).get("dispatch") if not reply and w.get("manager")==a["id"] else None
    return transmit(s,a,w,body,request if request is not None else uuid.uuid4().hex,did=did,reply=reply,legacy=legacy)


def original(s,w,m,expected=None,*,ack=False):
    """Check current authorization for replies. Possession of an old thread never grants it."""
    entries=[op for op in s.get("directRequests",{}).values() if op.get("message")==m["id"]]
    if not entries:
        require(not (m.get("subject") or "").startswith("ccbox ") and expected is None,
                "缺少本次原生指令的发送证据，请原发送人复核 direct-check")
        return None
    require(len(entries)==1 and entries[0]["sid"]==w["id"],SCOPE)
    op=entries[0]
    require(verify_message(op,m)==op["message"] and (expected is None or expected==op["actor"]),SCOPE)
    a=s["sessions"][op["actor"]]
    require(op["pin"]["source"]==binding(a) and op["pin"]["target"]==binding(w)
            and op["pin"]["reader"]==a.get("reader") and op["address"]==endpoint(w)
            and op["returnTo"]==endpoint(a),SCOPE)
    route(s,w,a,reply=True)
    if op["mode"] in STOPPING:
        require(ack,"收尾要求请用 team acknowledge 明确已完成或部分交接")
    return op


def observed(s,w,messages):
    # Called on a successful, consuming native check by its own reader.
    by_id={m["id"]:m for m in messages}
    for op in s.get("directRequests",{}).values():
        if op.get("message") in by_id and w["id"]==op["sid"] and binding(w)==op["pin"]["target"]:
            m=by_id[op["message"]]
            if not op["collected"] and verify_message(op,m)==op["message"]:
                op.update(collected=True,collectedAt=time.time(),collectionSource="native check")


def acknowledge(s,w,args):
    require(len(args)==4 and args[2] in ("partial","ready"),"需要原派发号、请求号、partial 或 ready 和交接说明")
    did,key,kind,text=args
    a=s["sessions"].get(w.get("manager"))
    require(a and w.get("native") and w["custody"]["dispatch"]==token(did),SCOPE)
    op=s.get("directRequests",{}).get(key_for(a,key))
    require(op and op["sid"]==w["id"] and op["dispatch"]==did and op["mode"] in STOPPING
            and op["state"]=="accepted" and op.get("message"),SCOPE)
    _,worker,pin,_=target(s,a,did)
    require(worker is w and pin==op["pin"],SCOPE)
    host=route(s,w,a,reply=True)
    body=note(kind+" "+note(text))
    if op.get("answerWire"):
        require(op["answerHash"]==digest(body),"不可覆盖原交接")
        if not op.get("answer"):
            try:
                answering(op,receipt(host,op["answerWire"],"reply")["message"])
                db.commit(s)
            except ERRORS:
                pass
        return result(op)
    collected(host,op)
    require(op["collected"],"请本人先用 orchestration check 核对原始收尾要求")
    org_mail.reply_scope(s,host,w,(w.get("reader") or {}).get("id"),op["message"],expected=a["id"],ack=True)
    op.update(answerWire=str(uuid.uuid4()),answerKind=kind,answerHash=digest(body),answerState="unknown")
    db.commit(s)
    try:
        raw=host.call("orchestration","reply","--id",op["message"],"--body",body,
                      "--retry-request",op["answerWire"],"--full")
        require(raw["mutation"]["requestId"]==op["answerWire"] and raw["mutation"]["replayed"] is False,UNKNOWN)
        answering(op,raw["message"])
    except ERRORS:
        pass
    record(s,op,"accepted")
    return result(op)


def before_change(s,row,role):
    if row["role"] in ("director","od") and role in ("director","od"):
        return
    for op in s.get("directRequests",{}).values():
        if op["state"]=="refused" or row["id"] not in (op["actor"],op["sid"]):
            continue
        w=s["sessions"][op["sid"]]
        if w["status"]=="active" and op.get("dispatch")== (w.get("custody") or {}).get("dispatch"):
            require(not (op.get("control") and (op["state"] in ("issuing","unknown")
                    or (op["mode"] in STOPPING and not op.get("answer")))),
                    "请先核实原派发收尾或消息回执 "+op["request"])


def guard(s,w,*,outcome=None,continuing=False):
    # Check the original Dispatch even following an unexpected change of employee epoch.
    did=(w.get("custody") or {}).get("dispatch")
    for op in s.get("directRequests",{}).values():
        if (not did or op["state"]=="refused" or op["sid"]!=w["id"] or
                not (op["dispatch"]==did or op["address"]=="dispatch:"+did)):
            continue
        require(op["state"] not in ("unknown","issuing"),UNKNOWN)
        if op["mode"] in STOPPING:
            require(op.get("answer") and op.get("outcome") in ("partial","ready"),
                    "请先按原派发和请求号 team acknowledge 交接")
            if op["outcome"]=="partial":
                require(not continuing and outcome=="failed","部分交接须 --outcome failed，不能当作已完成或续单")


def handle(s,row,cmd,args):
    if cmd=="direct":
        return send(s,row,args)
    if cmd=="direct-check":
        require(len(args)==1,SCOPE)
        op=s.get("directRequests",{}).get(key_for(row,args[0]))
        require(op and op["pin"]["source"]==binding(row) and op["pin"]["reader"]==row.get("reader"),SCOPE)
        host=member(s,row)
        return inspect(s,bound(host,row),op)
    return acknowledge(s,row,args)
