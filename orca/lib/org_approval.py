"""Single native denials. The original Run owns the event and the answer, including any reason mail."""
from datetime import datetime
import json
import re
import time
import uuid

import org_direct as direct
import org_mail
import org_policy
import org_state as db
from worktree_host import NoEffects, decode, require, token

SCOPE = "仅能拒绝直属在途员工、本届 Run 中仍待处理的原生审批。请核对原始 escalation 及完整审批号"
PENDING = "仅按原审批号 team deny-check 复核，不重发、不另寄理由"


def event_id(did, key, suffix=""):
    # The pinned native stop-report protocol, not a text match on the subject.
    pair=json.dumps([did,"approval:"+key+suffix],separators=(",",":"))
    return "msg_stop_"+direct.digest(pair)[:24]


def timestamp(value):
    require(isinstance(value,str) and value.endswith("Z"),SCOPE)
    return datetime.fromisoformat(value[:-1]+"+00:00").timestamp()


def evidence(host, a, op, *, resolving=False):
    did,key,b=op["dispatch"],op["prompt"],op["pin"]["binding"]
    page=org_mail.mailbox(host,a,run=b["run"],history=True)
    require(page.get("runId")==b["run"],SCOPE)
    messages={m["id"]:m for m in org_mail._complete(page)}
    ident=dict(dispatchId=did,taskId=b["task"],handle=b["term"])

    def read(suffix):
        mid=event_id(did,key,suffix)
        m=messages.get(mid)
        require(m and m["type"]==("status" if suffix else "escalation")
                and m["run_id"]==b["run"] and m["from_handle"]==b["term"]
                and m["to_handle"]=="run:"+b["run"] and m.get("thread_id") is None
                and m.get("delivery_contract")=="current_delivery" and isinstance(m["payload"],str),SCOPE)
        data=decode(m["payload"].encode())
        p=data["approval"]
        require(all(data[k]==v for k,v in ident.items()) and p["worker"]==ident
                and type(p["v"]) is int and p["v"]==1 and p["approvalId"]==key
                and not p.get("fromHelper") and (suffix or data.get("stopReason")=="needs-input"),SCOPE)
        return m,p

    original,p=read("")
    at=timestamp(original["created_at"])
    # A native report has second precision. Treat the boundary second
    # of a changed appointment as ambiguous, never as authorization.
    require(op["since"]<at<=time.time()+1 and p["state"]=="open" and "outcome" not in p
            and p["allowedActions"] in (["deny"],["allow","deny"]),SCOPE)
    marker=direct.digest(original["payload"])
    require(not op.get("eventHash") or marker==op["eventHash"],SCOPE)
    closed=[k for k in (":closed",":refined") if event_id(did,key,k) in messages]
    if not resolving:
        require(not closed and ("expiresAt" not in p or timestamp(p["expiresAt"])>time.time()+1),SCOPE)
        return marker
    require(closed==[":closed"],PENDING)
    _,resolved=read(":closed")
    out=resolved["outcome"]
    require(resolved["state"]=="answered" and resolved["allowedActions"]==[]
            and out["by"]=="coordinator" and out["decision"]=="deny"
            and direct.digest(out["reason"])==op["reasonHash"]
            and type(out["reasonDelivered"]) is bool,PENDING)
    return out["reasonDelivered"]


def record(s,op,state):
    op.update(state=state,updatedAt=time.time())
    org_policy._record(s,op["actor"],"单次拒绝 "+op["prompt"],[op["sid"]],None,
                       dict(dispatch=op["dispatch"],state=state,wire=op["wire"]),[],result=state)
    s["version"]+=1
    db.commit(s)


def status(op):
    item={k:op.get(k) for k in ("state","sid","dispatch","prompt","wire","receiptConfirmed",
                                 "reasonMessageId","refusal","event","option","updatedAt")}
    item["next"]=("已拒绝。原生已另寄原因，不证明已读，禁止重复投递" if op.get("reasonMessageId")
                  else "原生已确认本次拒绝，未授予其他审批权限" if op["state"]=="denied"
                  else "原生拒绝，未补发。请核对当前提示" if op["state"]=="refused" else PENDING)
    return item


def observe(s,a,op):
    require(a["id"]==op["actor"] and direct.binding(a)==op["pin"]["source"]
            and a.get("reader")==op["pin"]["reader"],SCOPE)
    host=org_mail.bound(direct.manager(s,a),a)
    org_mail.authorize(s,a,host,op["pin"]["binding"]["run"])
    if op["state"] not in ("refused","denied"):
        try:
            r=direct.receipt(host,op["wire"],"approvalAnswer")
            require(r["dispatchId"]==op["dispatch"] and r["approvalId"]==op["prompt"]
                    and r["decision"]=="deny" and r["mutation"]["requestId"]==op["wire"]
                    and r["mutation"]["replayed"] is False and r["option"]
                    and len(r["option"])<=128,PENDING)
            sent=r["reasonMessageId"]
            require(sent is None or token(sent).startswith("msg_"),PENDING)
            delivered=evidence(host,a,op,resolving=True)
            require(delivered==(sent is None),PENDING)
            org_mail.authorize(s,a,host,op["pin"]["binding"]["run"])
        except direct.ERRORS:
            if op["state"]!="unknown":
                record(s,op,"unknown")
        else:
            op.update(receiptConfirmed=True,reasonMessageId=sent,option=r["option"])
            record(s,op,"denied")
    return status(op)


def handle(s,a,cmd,args):
    if cmd=="deny-check":
        require(len(args)==1,SCOPE)
        return observe(s,a,s.get("denials",{})[a["runtime"]+"/"+token(args[0])])
    require(cmd=="deny" and args.count("--full")<=1 and args.count("--json")<=1,SCOPE)
    opts=direct.fields([v for v in args if v not in ("--json","--full")],("--dispatch","--prompt","--reason"))
    key=token(opts["--prompt"])
    did=token(opts["--dispatch"])
    reason=direct.note(opts["--reason"].strip())
    require(re.fullmatch("apr_[a-f0-9]{16}",key) and len(reason.encode())<=2000,SCOPE)
    name=a["runtime"]+"/"+key
    host,w,pin,_=direct.control_target(s,a,did)
    require(w["agent"] in ("claude","antigravity"),SCOPE)
    log=s.setdefault("denials",{})
    require(name not in log and len(log)<4096,PENDING)
    op=dict(actor=a["id"],sid=w["id"],dispatch=did,pin=pin,prompt=key,wire=str(uuid.uuid4()),
            event=event_id(did,key),reasonHash=direct.digest(reason),createdAt=time.time(),receiptConfirmed=False,
            since=max(r.get("appointmentChangedAt",0) for r in (a,w)))
    op["eventHash"]=evidence(host,a,op)
    host,again,current,_=direct.control_target(s,a,did)
    require(w is again and pin==current and evidence(host,a,op)==op["eventHash"],SCOPE)
    log[name]=op
    record(s,op,"issuing")
    try:
        # The CLI's reduced deny output lacks runtime metadata even with
        # --full. A matching request-show and closed event are both required.
        host.call("orchestration","deny","--dispatch",did,"--prompt",key,"--reason",reason,
                  "--retry-request",op["wire"],"--full")
    except NoEffects as exc:
        if exc.request==op["wire"] and exc.data.get("effectsApplied") is False:
            op["refusal"]=exc.code
            record(s,op,"refused")
            return status(op)
    except direct.ERRORS:
        pass
    return observe(s,a,op)
