"""One explicit native abandonment. No process action, retry loop or resource release."""
import time
import uuid

import org_direct as direct
import org_mail
import org_policy
import org_review
import org_state as db
import org_stop as stop
import terminal_scope
from worktree_host import NoEffects, require, token

SCOPE = "仅可撤销本届直属在途派发。需 --dispatch、--request、--reason 及 --keep-resources，仍可能留有活进程和挂载"
PENDING = "撤派仍未核实，仅按原请求 team abandon-check，保留终端、挂载和工作树，禁止重发或重派"


def record(s,op,state):
    op.update(state=state,updatedAt=time.time())
    org_policy._record(s,op["actor"],"显式撤派 "+op["request"],[op["sid"]],None,
            dict(dispatch=op["dispatch"],wire=op["wire"],reasonHash=op["reasonHash"],state=state),[],result=state)
    s["version"]+=1
    db.commit(s)


def status(op):
    data={k:op.get(k) for k in ("state","request","dispatch","sid","wire","receiptConfirmed",
           "processAction","releaseState","refusal","updatedAt","releasedBy")}
    data["next"]=("已观察到原生释放并核实退出，未发送释放请求" if op.get("releasedBy") else
                  "只撤派。可能仍有进程、工具和挂载。原会话自行退出后用 team abandon-check 核实原生释放。禁止重派或强停"
                  if op["state"]=="abandoned" else "未撤派，请核对当前任务和原生回执" if op["state"]=="refused"
                  else PENDING)
    return data


def snapshot(s,a,did):
    host,w,pin,info=direct.control_target(s,a,did)
    b=pin["binding"]
    require(stop._target(s,a,b) is w and not any(row.get("manager")==w["id"]
            and row["status"] in ("active","closing") for row in s["sessions"].values()),SCOPE)
    stop._effects(host,info,b)
    pin["descendants"]=stop._descendants(host,did,expected=b,s=s)
    rows=org_review.tasks(host,a,b["run"])
    task=rows[b["task"]]
    require(task["dispatch_id"]==did and task["status"]=="dispatched",SCOPE)
    gate=org_review.closeout_pin(s,b)
    org_review.check_closeout(a,b,rows,gate,a["epoch"],unfinished=True)
    pin["gate"]=org_review._digest(gate)
    return host,w,pin


def verify_state(info,task,current):
    d=info["dispatch"]
    require(info["worker"]["state"]=="abandoned" and d["lastFailure"]=="abandoned"
            and d["capabilityRevokedAt"] and d["status"]==current["status"]=="failed"
            and task["status"]=="blocked" and task.get("dispatch_id") in (None,d["id"]),PENDING)


def exit_evidence(s,a,w,host,op):
    # An abandoned terminal may stay owned indefinitely. Only the original
    # appointment, a real departure AND the original physical exit can settle it.
    from org_closeout import unsettled_child
    pin=op["pin"]
    b=pin["binding"]
    dep,rec=w.get("departure") or {},w.get("recovery") or {}
    require(w["status"]=="lost" and w["id"]==op["sid"] and w["root"]==a["root"]==str(db.ROOT)
            and w.get("abandonFence")==direct.key_for(a,op["request"]) and w.get("manager") is None
            and dep.get("epoch")==rec.get("previousEpoch")==op["employeeEpoch"]
            and rec.get("previousManager")==a["id"]==w["creator"] and not rec.get("handoff")
            and rec.get("previousRole")==w["role"] and dep["children"]==[] and not unsettled_child(s,w)
            and not any(w.get(k) for k in ("stopFence","stopPlan","lastCloseout","busy","pending","continuing"))
            and direct.binding(dict(w,manager=a["id"],epoch=dep["epoch"]))==pin["target"],PENDING)
    org_mail.authorize(s,a,host,b["run"])
    info=stop._show(host,b["dispatch"])
    require(stop._binding(info)==b and stop._descendants(host,b["dispatch"],expected=b,s=s)
            ==pin["descendants"],PENDING)
    stop._effects(host,info,b)
    stop._terminals(s,host,w,live=False,settlement=True)
    stop._gone(host,w,info)
    rows=org_review.tasks(host,a,b["run"])
    verify_state(info,rows[b["task"]],stop.latest(host,a,b))
    gate=org_review.closeout_pin(s,b)
    require(org_review._digest(gate)==pin["gate"],PENDING)
    org_review.check_closeout(a,b,rows,gate,a["epoch"],unfinished=True)
    org_mail.authorize(s,a,db.verify(a,True),b["run"])


def settle(s,a,op):
    import org_closeout
    if op["state"]!="abandoned" or op.get("releasedBy"):
        return
    w=s["sessions"][op["sid"]]
    if w["status"]=="active":
        return
    host=direct.manager(s,a)
    for _ in range(2):
        exit_evidence(s,a,w,host,op)
    org_closeout.record(w,"release-check",False,release="released")
    terminal_scope.forget(a, op["pin"]["binding"])
    w["lastCloseout"].update(abandonRequest=op["wire"],resource=op["pin"]["binding"]["resource"],
                             terminal="exited",container="absent")
    op.update(releasedBy="native-observed",releaseState="released",verifiedAt=time.time())
    del w["abandonFence"]
    record(s,op,"abandoned")


def observe(s,a,op):
    pin=op["pin"]
    b=pin["binding"]
    require(a["id"]==op["actor"] and direct.binding(a)==pin["source"]
            and a.get("reader")==pin["reader"],SCOPE)
    host=org_mail.bound(direct.manager(s,a),a)
    org_mail.authorize(s,a,host,b["run"])
    if op["state"] in ("refused","abandoned"):
        return status(op)
    w=s["sessions"][op["sid"]]
    require(w.get("abandonFence")==direct.key_for(a,op["request"]),PENDING)
    try:
        r=direct.receipt(host,op["wire"],"workerAbandon")
        require(r["dispatchId"]==b["dispatch"] and r["processAction"]=="none"
                and r["mutation"]["requestId"]==op["wire"] and r["mutation"]["replayed"] is False
                and r["stale"] is False and r["alreadySettled"] is False and r["state"]=="abandoned",PENDING)
        info=stop._show(host,b["dispatch"])
        require(stop._binding(info)==b and r["residualResources"]==info["worker"]["residualResources"]
                and any(e["kind"]=="terminal" and e["id"]==b["term"] and e["role"]=="agent"
                        for e in r["residualResources"]),PENDING)
        stop._effects(host,info,b)
        require(stop._descendants(host,b["dispatch"],expected=b,s=s)==pin["descendants"],PENDING)
        rows=org_review.tasks(host,a,b["run"])
        verify_state(info,rows[b["task"]],stop.latest(host,a,b))
        org_mail.authorize(s,a,host,b["run"])
    except direct.ERRORS:
        if op["state"]!="unknown":
            record(s,op,"unknown")
    else:
        op.update(receiptConfirmed=True,processAction="none",releaseState=info["terminalResource"]["releaseState"],
                  receiptDigest=org_review._digest(r))
        record(s,op,"abandoned")
    return status(op)


def handle(s,a,cmd,args):
    if cmd=="abandon-check":
        require(len(args)==1,SCOPE)
        op=s.get("abandonRequests",{}).get(direct.key_for(a,args[0]))
        require(op,SCOPE)
        observe(s,a,op)
        settle(s,a,op)
        return status(op)
    require(cmd=="abandon" and args.count("--keep-resources")==1,SCOPE)
    opts=direct.fields([v for v in args if v!="--keep-resources"],("--dispatch","--request","--reason"))
    did,key=token(opts["--dispatch"]),opts["--request"]
    reason=direct.note(opts["--reason"].strip())
    name=direct.key_for(a,key)
    log=s.setdefault("abandonRequests",{})
    require(name not in log and len(log)<4096,PENDING)
    host,w,pin=snapshot(s,a,did)
    host,again,current=snapshot(s,a,did)
    require(again is w and pin==current,SCOPE)
    op=dict(actor=a["id"],sid=w["id"],dispatch=did,request=key,pin=pin,wire=str(uuid.uuid4()),
            employeeEpoch=w["epoch"],reasonHash=direct.digest(reason),createdAt=time.time(),receiptConfirmed=False)
    log[name]=op
    w["abandonFence"]=name
    record(s,op,"issuing")
    try:
        # The native operation has no reason field. Never mail the reason or follow with a stop.
        host.call("orchestration","worker-abandon","--dispatch",did,"--retry-request",op["wire"],"--full")
    except NoEffects as exc:
        if exc.request==op["wire"] and exc.data.get("effectsApplied") is False:
            # No-effect errors carry no authority to restore a changed assignment.
            del w["abandonFence"]
            try:
                require(snapshot(s,a,did)[2]==pin,PENDING)
            except direct.ERRORS:
                w["abandonFence"]=name
            else:
                op["refusal"]=exc.code
                record(s,op,"refused")
                return status(op)
    except direct.ERRORS:
        pass
    return observe(s,a,op)
