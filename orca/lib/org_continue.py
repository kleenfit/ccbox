"""Explicit same-incarnation continuation. Only host records supply the terminal.
Lock order: team registry then non-blocking repository lock, as for independent starts.
"""
import hashlib
import json
import os
import time
import uuid

import grant_dispatch
import grant_paths
import org_mail
import org_review
import org_stop
import org_state as db
import model_choices as choices
import org_recovery as recovery
from org_spawn import launch_data
from org_state import Local, commit, verify
import worktree_dispatch as dispatches
from worktree_host import Host, NoEffects, Refused, decode, read, require, token

PENDING = "续单切换未确认，禁止重发。原主管请用 orca team continue-check 原请求名"
SCOPE = "需同届原主管、原指定树和已核实的留任 Codex 或 Claude。"+choices.HANDOVER
RIGHTS = "启动或目录授权不同。请按原单逐项重授，缩权须先交接再启动新容器"


def parse(args):
    flags, grants = {}, []
    require(len(args)%2 == 0)
    for key,value in zip(args[::2],args[1::2]):
        if key in ("-w","-r","--rw","--ro"):
            grants.append(["rw" if key in ("-w","--rw") else "ro",value])
            continue
        require(key in ("--dispatch","--request","--spec") and key not in flags, SCOPE)
        flags[key] = value
    require(len(flags)==3 and flags["--spec"].strip() and not flags["--spec"].lstrip().startswith("-")
            and len(flags["--spec"].encode())<=16384 and len(grants)<=32, SCOPE)
    return token(flags["--request"]),token(flags["--dispatch"]),flags["--spec"],sorted(grants)


def employee(s, actor, did, pending=None):
    rows = [r for r in s["sessions"].values() if r["status"]=="active"
            and r["runtime"]==actor["runtime"] and (r.get("custody") or {}).get("dispatch")==did]
    require(len(rows)==1,SCOPE)
    w = rows[0]
    org_stop.fences.separate(s,actor,w)
    org_stop.require_free(w,reviewing=pending is not None)
    c = w["custody"]
    require(actor["role"] in ("leader","director","od") and not actor.get("inheritedMail") and actor.get("reader")
            and (not actor["native"] or actor.get("fixed"))
            and w["role"]=="worker" and w["native"] and w["agent"] in ("codex","claude")
            and w["common"]==actor["common"] and not w.get("job") and not w.get("reader")
            and w["manager"]==w["creator"]==actor["id"] and w["managerEpoch"]==actor["epoch"]
            and c["owner"]==did and c["endpoint"]==w["instance"] and c["coordinator"]==actor["term"]
            and (c["run"],c["generation"])==(actor["reader"]["id"],actor["reader"]["generation"])
            and all(r.get("continuing")==pending and not any(r.get(k) for k in
                ("pending","mailPending","stopFence","busy","transfer","abandonFence")) for r in (actor,w)),SCOPE)
    if actor["native"]:
        db.fixed_chain(s,actor,verify(actor,True))
    require(not any(pin["runtime"]==actor["runtime"] and pin["taskId"]==c["task"]
                    and not pin.get("approved") for pin in s.get("reviews",[])),
            "审核未结，请先完成验收或按原任务退回补做")
    if s.get("directRequests"):
        import org_direct
        org_direct.guard(s,w,continuing=True)
    return w


def live(host,a,w,record,grants,*,accepting=False):
    rec=w["recovery"]
    require(rec["verified"] and rec["sessionId"] and not rec.get("mounts") and not rec.get("unconfirmed")
            and w["cid"]==record["cid"] and record["agent"]==w["agent"] and not rec.get("duplicateSelection")
            and not w.get("modelQueued") and not rec.get("modelUncertain"), RIGHTS)
    leader,worker = launch_data(a["priv"]),launch_data(w["priv"])
    for launch,row in ((leader,a),(worker,w)):
        require(launch["terminal"]==row["term"] and launch["project"]==row["project"]
                and launch["common"]==str(host.common), RIGHTS)
    require(worker["agent"]==w["agent"] and worker["mode"]=="run" and
            all(worker["recovery"].get(k)==rec.get(k) for k in
                ("model","effort","approvalOverride","daemonPreference","delegated","mounts","volume")),RIGHTS)
    require((w["agent"] in os.environ.get("CCBOX_ORCA_LEAD_AGENTS","claude,codex").split(","))
            and bool(grants)==bool(record.get("hasGrants",record.get("grant"))),RIGHTS)
    if record.get("selection"):
        require(worker["recovery"].get("selection")==rec.get("selection")==record["selection"], RIGHTS)
        ticket=decode(read(host.store/("grant-"+token(record["grant"])+".json")))
        require(ticket["selection"]==record["selection"] and ticket["leaderCid"]==a["cid"]
                and ticket["cid"]==w["cid"] and ticket["dispatch"]==record.get("origin",record["dispatch"])
                and sorted(ticket["requests"])==grants,RIGHTS)
    checks={}
    if grants:
        key=token(record["grant"])
        audit=decode(read(host.store/("grant-"+key+".json")))
        plan=grant_paths.plan(leader["snapshot"],grants)
        require(audit["leaderCid"]==a["cid"] and audit["cid"]==w["cid"]
                and audit["dispatch"]==record.get("origin",record["dispatch"])
                and sorted(audit["requests"])==grants and plan["paths"]==audit["paths"]
                and sorted(rec["delegated"])==sorted([[m,p] for p,m in plan["paths"].items()]),RIGHTS)
        checks={p:"ro" for p in plan["guards"]}
        checks.update(plan["paths"])
    else:
        require(not rec.get("delegated"),RIGHTS)
    physical=grant_dispatch.inspect(host,a["cid"],leader,checks,leader_source=True)
    require(physical==grant_dispatch.inspect(host,w["cid"],worker,checks,record.get("grant")),RIGHTS)
    recovery.match_runtime(host,w)
    require(all(rec[k]==v for k,v in recovery.container(host,w,rec["volume"]).items()),RIGHTS)
    import model_session as client
    if client.configured(w):
        proof=client.continuation(host,w,accepting=accepting)
        return dict(physical=physical,proof=proof)
    proof=recovery.probe(host,w,rec["sessionId"],"live")
    require(proof.get("turn") and proof.get("writer") and proof.get("process")
            and all(proof[k]==rec[k] for k in ("process","writer","version","isolated"))
            and proof["process"]["bypass"]==bool(rec.get("approvalOverride"))
            and rec.get("initialTurn")==proof["turn"],client.CHANGED)
    seen=proof.get("observed") or {}
    if w["agent"]=="claude":
        require(not rec.get("custom") and seen and rec.get("initialObserved")
                and client.pair(rec["initialObserved"])==client.pair(seen)
                and (not rec.get("effort") or rec["effort"]==seen["effort"]),client.CHANGED)
        wanted=rec.get("model")
        require(not wanted or wanted==seen["model"] or (wanted in ("opus","sonnet","haiku")
                and seen["model"].startswith("claude-"+wanted+"-")),client.CHANGED)
        require(not accepting or (proof.get("idle") is True and seen.get("answered") is True),
                "未核实 Claude 空闲、完整回答或提示框状态。请本人处理后再续单")
    elif accepting:
        require(seen.get("answered") is True,"未确认 Codex 已完整回答。请核查中断或未结工作")
    # A second prompt may already have produced a new turn. Compare stable
    # process, policy, model and session evidence across the receipt boundary.
    pins={k:proof[k] for k in ("sessionId","version","writer","process","isolated","turn")}
    return dict(physical=physical,proof=pins)


def validate_delivery(s,a,host,w):
    c=w["custody"]
    b=dict(c,runtime=w["runtime"],term=w["term"],instance=w["instance"])
    tasks=org_review.tasks(host,a,c["run"])
    task=tasks.get(c["task"])
    require(task and task["status"]=="completed" and task["dispatch_id"] in (None,c["dispatch"])
            and org_stop.latest(host,a,b)["status"]=="completed",SCOPE)
    pin=org_review.closeout_pin(s,b)
    org_review.check_closeout(a,b,tasks,pin,a["epoch"])
    return org_review._digest([c["dispatch"],task.get("result"),pin])


def before(host,a,w,record,info,*,team):
    c=w["custody"]
    d,agent,res=info["dispatch"],info["worker"],info["terminalResource"]
    require(record["dispatch"]==c["dispatch"] and record["terminal"]==w["term"]
            and record["incarnation"]==w["instance"] and record["tree"]["id"]==w["tree"]
            and record["task"]==c["task"] and record["run"]==c["run"]
            and not record.get("successor") and not record["released"]
            and d["creatorDispatchId"]==((a.get("custody") or {}).get("dispatch"))
            and d["status"]=="completed" and agent["state"]=="succeeded"
            and res["releaseState"]=="retained" and res["retainedReason"]=="user_requested"
            and not info.get("autoReleaseAt") and not res.get("autoReleaseAt")
            and res["priorOwnerDispatchIds"]==w.get("continuedFrom",[])
            and res["originDispatchId"]==record.get("origin",c["dispatch"]), SCOPE)
    launch=agent["startOptions"]["launch"]
    if not record.get("previous"):
        require(launch["requested"]==record["requested"],RIGHTS)
        for k in ("model","effort"):
            value=launch["effective"][k]
            require((not record["requested"][k] or record["requested"][k]==value)
                    and (not value or value==w["recovery"][k]),RIGHTS)
    require(launch["effective"]["agent"]==record["agent"]==w["agent"], RIGHTS)
    delivery=validate_delivery(team,a,host,w)
    dispatches.observe(host,c["dispatch"],record,info=info)
    return delivery


def receipt(op, result, w):
    require(result["requestId"]==op["request"] and result["state"]=="completed"
            and result["method"]=="orchestration.workerStart", PENDING)
    r=result["receipt"]
    require(r["state"]=="ready" and (r["stage"]=="input_accepted" or
            (r["stage"]=="settled" and r["workerOutcome"] in ("succeeded","failed")))
            and r["runId"]==op["run"]
            and token(r["dispatchId"])!=op["old"] and token(r["taskId"])!=op["oldTask"],PENDING)
    effects=r["effects"]
    require(len(effects)==4 and [(e["kind"],e.get("action"),e.get("id")) for e in effects]==[
        ("worktree","reused",w["tree"]),("setup","not_applicable",None),
        ("terminal","reused",w["term"]),("dispatch_input",None,w["term"])]
        and effects[2]["role"]=="agent" and effects[3]["state"]=="accepted",PENDING)
    return r["dispatchId"],r["taskId"]


def inventory(local, a, run):
    """A negative receipt needs independent checks for newly created tasks and dispatches."""
    rows = org_review.tasks(local,a,run)
    items = org_stop._inventory(local)
    scope = sorted((d,t) for d,(rid,t) in items.items() if rid==run)
    # Another employee may deliver while this request is fenced. A change in
    # their report is not a new task. Verify the original worker separately.
    return hashlib.sha256(json.dumps([sorted(rows),scope]).encode()).hexdigest()


def identity(r):
    return {k:r.get(k) for k in ("id","cid","term","instance","runtime","project","common","tree",
                                 "worktree","branch","device","inode","root","role","agent","creator",
                                 "managerEpoch","custody","reader","continuedFrom")}


def complete(s,a,w,op,state,did,task):
    for r in (a,w):
        r.pop("continuing")
        if did!=op["old"]:
            r.pop("receipts",None)
    if did!=op["old"]:
        # Legacy queued letters predate Dispatch-bound native mail. Keep
        # their history, but never show or reply from a different assignment.
        for letter in s.get("mail",[]):
            if letter["kind"]=="message" and w["id"] in (letter["sender"],letter["to"]):
                letter.setdefault("sealedByDispatch",op["old"])
    if did!=op["old"] and w.get("modelRequest"):
        from org_models import continued
        continued(s,w)
    op.update(state=state,dispatchId=did,taskId=task,confirmedAt=time.time())
    s["version"]+=1
    commit(s)
    return outcome(op)


def reconcile(s,a,host,data,key,op):
    w=s["sessions"][op["worker"]]
    departed=w["status"] in ("lost","closed")
    require(a.get("continuing")==w.get("continuing")==key and op["actorEpoch"]==a["epoch"]
            and op["cid"]==w["cid"] and not a.get("busy") and not a.get("pending")
            and w["tree"] not in data["pending"],PENDING)
    if "identities" in op:
        require(op["identities"]==[identity(a),identity(w)],PENDING)
    if departed:
        rec=w["recovery"]
        require("identities" in op and rec["previousManager"]==a["id"]
                and rec["previousRole"]=="worker" and rec["previousEpoch"]==op["workerEpoch"]
                and not rec.get("handoff") and not rec.get("resumedBy"),PENDING)
        local=Local(w["runtime"],w["project"])
    else:
        require(employee(s,a,op["old"],key) is w and w["epoch"]==op["workerEpoch"],PENDING)
        local=verify(w,False)
    manager=verify(a,True)
    org_mail.authorize(s,a,manager,op["run"])
    workers=data["workers"]
    old=workers[op["old"]]
    if "record" in op:
        require({k:v for k,v in old.items() if k!="successor"}==op["record"],PENDING)
    prepared=op.get("phase")=="prepared"
    if not prepared:
        result=host.call("orchestration","request-show","--request",op["request"],"--full")
    if prepared or op.get("rejection"):
        # A missing request is NOT proof. Either our issue barrier was never
        # crossed or the original invocation explicitly certified no effects.
        if not prepared:
            require(op["rejection"]["request"]==result["requestId"]==op["request"]
                    and result["state"]=="absent" and set(result)<={"requestId","state","interpretation"}
                    and inventory(manager,a,op["run"])==op["inventory"],PENDING)
        require(not old.get("successor"),PENDING)
        info=host.call("orchestration","worker-show","--dispatch",op["old"],"--full")
        if departed:
            checked,state=dispatches.observe(host,op["old"],old,info=info,closing=True,op="worker-release")
            require(state=="succeeded" and info["dispatch"]["status"]=="completed"
                    and info["terminalResource"]["originDispatchId"]==old.get("origin",op["old"])
                    and info["terminalResource"]["priorOwnerDispatchIds"]==w.get("continuedFrom",[])
                    and recovery.evidence(local,w)=="exited",PENDING)
            op["originalExited"]=True
        else:
            require(local.native(w["term"])==w["custody"],PENDING)
            before(host,a,w,old,info,team=s)
            require(live(host,a,w,old,op["grants"])==op["live"],PENDING)
        org_mail.authorize(s,a,manager,op["run"])
        return complete(s,a,w,op,"not-issued" if prepared else "rejected",op["old"],op["oldTask"])
    new,task=receipt(op,result,w)
    if "delivery" in op:
        require(validate_delivery(s,a,manager,w)==op["delivery"],PENDING)
    require(old.get("successor") in (None,new) and (new not in workers
            or workers[new].get("continuationId")==op["request"]),PENDING)
    lineage=w.get("continuedFrom",[])+[op["old"]]
    row=dict(old,dispatch=new,task=task,previous=op["old"],retry=None,origin=lineage[0],
             explicitContinuation=True,lineage=lineage,continuationId=op["request"])
    row.pop("successor",None)
    host.refresh()
    info=host.call("orchestration","worker-show","--dispatch",new,"--full")
    d,start=info["dispatch"],info["worker"]["startOptions"]
    require(d["creatorDispatchId"]==((a.get("custody") or {}).get("dispatch"))
            and start["terminal"]==w["term"]
            and start["launch"]["effective"]["agent"]==old["agent"]==w["agent"]
            and start["setup"]=="not_applicable" and info["terminalResource"]["originDispatchId"]==lineage[0],
            PENDING)
    if departed:
        checked,state=dispatches.observe(host,new,row,info=info,closing=True)
    else:
        checked,state=dispatches.observe(host,new,row,info=info)
    active=state in ("ready","active") and d["status"]=="dispatched"
    ended=((state=="succeeded" and d["status"]=="completed") or
           (state in ("failed","stopped","abandoned") and d["status"] in ("failed","circuit_broken")))
    require(active or ended,PENDING)
    if result["receipt"]["stage"]=="settled":
        require(ended and state==result["receipt"]["workerOutcome"],PENDING)
    custody=dict(w["custody"],dispatch=new,task=task,owner=new)
    if departed:
        require(ended and checked["released"] and recovery.evidence(local,w)=="exited",PENDING)
    else:
        require(live(host,a,w,row,op["grants"])==op["live"]
                and local.native(w["term"])==custody,PENDING)
    org_mail.authorize(s,a,manager,op["run"])
    # The registry fence was saved before issuing. If either write is lost,
    # the same request can finish the two-file transition without a launch.
    workers[new]=checked
    old["successor"]=new
    dispatches.persist(host,data)
    w.update(custody=custody, continuedFrom=lineage)
    return complete(s,a,w,op,"exited" if departed else "confirmed" if active else "settled",new,task)


def outcome(op):
    return dict(state=op["state"],requestId=op["request"],runId=op["run"],previous=op["old"],
                originalExited=op.get("originalExited",False),
                taskId=op["taskId"],dispatchId=op["dispatchId"],worker=op["worker"])


def handle(s,a,args,*,check=False):
    entries=s.setdefault("continuations",{})
    if check:
        require(len(args)==1)
        key=a["id"]+"/"+token(args[0])
        op=entries[key]
        require(a["epoch"]==op["actorEpoch"],SCOPE)
        if op["state"] in ("confirmed","settled","exited","not-issued","rejected"):
            return outcome(op)
    else:
        name,did,spec,grants=parse(args)
        key=a["id"]+"/"+name
        require(key not in entries and not a.get("continuing"),PENDING)
        w=employee(s,a,did)
    host=Host(a["priv"],a["project"],a["runtime"],a["instance"],a["tree"],60)
    data=dispatches.registry(host)
    if not check:
        manager=verify(a,True)
        org_mail.authorize(s,a,manager,w["custody"]["run"])
        local=verify(w,True)
        record=data["workers"].get(did)
        require(record and record.get("agent")==w["agent"] and w["tree"] not in data["pending"],SCOPE)
        info=host.call("orchestration","worker-show","--dispatch",did,"--full")
        delivery=before(host,a,w,record,info,team=s)
        observed=inventory(manager,a,record["run"])
        pins=live(host,a,w,record,grants,accepting=True)
        org_mail.clear_inbox(local,w)
        op=entries[key]=dict(actorEpoch=a["epoch"],worker=w["id"],workerEpoch=w["epoch"],cid=w["cid"],
                old=did,oldTask=record["task"],run=record["run"],grants=grants,live=pins,
                request=str(uuid.uuid4()),digest=hashlib.sha256(spec.encode()).hexdigest(),
                phase="prepared",inventory=observed,record=dict(record),identities=[identity(a),identity(w)],
                delivery=delivery,
                state="pending",createdAt=time.time())
        a["continuing"]=w["continuing"]=key
        commit(s)
        try:
            # Commit-to-issue gap. A human or another native tool outside
            # this lock may have moved the Run, Task, reader or client.
            require(delivery and employee(s,a,did,key) is w and identity(w)==op["identities"][1],SCOPE)
            org_mail.authorize(s,a,verify(a,True),op["run"])
            verify(w,True)
            fresh=host.call("orchestration","worker-show","--dispatch",did,"--full")
            require(before(host,a,w,record,fresh,team=s)==delivery
                    and live(host,a,w,record,grants,accepting=True)==pins,SCOPE)
            org_mail.clear_inbox(local,w)
        except (OSError, KeyError, Refused, TypeError, ValueError, AttributeError, IndexError):
            # Definitely before our only native issue. Preserve this request
            # as not-issued, without freezing ordinary review or handover.
            complete(s,a,w,op,"not-issued",did,record["task"])
            raise
        (host.priv/"issued").touch()
        # Only a *persisted* prepared phase proves the native call was never attempted.
        op["phase"]="issuing"
        commit(s)
        try:
            host.call("orchestration","worker-start","--terminal",w["term"],"--run",op["run"],
                      "--spec",spec,"--retry-request",op["request"],"--full")
        except NoEffects as exc:
            detail=exc.data
            if (exc.request==op["request"] and detail.get("effectsApplied") is False
                    and detail.get("dispatchId",did)==did and detail.get("taskId",op["oldTask"])==op["oldTask"]
                    and detail.get("runId",op["run"])==op["run"]):
                op.update(phase="refused",rejection=dict(request=exc.request,rpc=exc.rpc,code=exc.code))
                commit(s)
        except Refused:
            pass  # Lost receipt: read the original request; never issue another.
    try:
        return reconcile(s,a,host,data,key,op)
    except (OSError,KeyError,Refused,TypeError,ValueError,AttributeError,IndexError) as exc:
        raise Refused(PENDING+" "+key.split("/",1)[1]+"。"+str(exc)) from exc
