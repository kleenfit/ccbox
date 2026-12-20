"""Explicit same-incarnation continuation. Only host records supply the terminal.
Lock order: team registry then non-blocking repository lock, as for independent starts.
"""
import hashlib
import os
import time
import uuid

import grant_dispatch
import grant_paths
import org_mail
import org_recovery as recovery
from org_spawn import launch_data
from org_state import commit, verify
import worktree_dispatch as dispatches
from worktree_host import Host, Refused, decode, read, require, token

PENDING = "续单切换未确认，禁止重发。原主管请用 orca team continue-check 原请求名"
SCOPE = "仅支持同届独立主管在原指定树、原留任 Codex 会话续单，请核实或交接"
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
    c = w["custody"]
    require(actor["role"]!="worker" and not actor.get("inheritedMail") and actor.get("reader")
            and not actor["native"]
            and w["role"]=="worker" and w["native"] and w["agent"]=="codex"
            and w["common"]==actor["common"] and not w.get("job") and not w.get("reader")
            and w["manager"]==w["creator"]==actor["id"] and w["managerEpoch"]==actor["epoch"]
            and c["owner"]==did and c["endpoint"]==w["instance"] and c["coordinator"]==actor["term"]
            and (c["run"],c["generation"])==(actor["reader"]["id"],actor["reader"]["generation"])
            and all(r.get("continuing")==pending and not any(r.get(k) for k in
                ("pending","mailPending","stopFence","stopPlan","busy")) for r in (actor,w)),SCOPE)
    require(not any(pin["runtime"]==actor["runtime"] and pin["taskId"]==c["task"]
                    and not pin.get("approved") for pin in s.get("reviews",[])),
            "审核未结，请先完成验收或按原任务退回补做")
    return w


def live(host,a,w,record,grants):
    rec=w["recovery"]
    require(rec["verified"] and rec["sessionId"] and not rec.get("mounts") and not rec.get("unconfirmed")
            and w["cid"]==record["cid"] and record["agent"]=="codex", RIGHTS)
    leader,worker = launch_data(a["priv"]),launch_data(w["priv"])
    for launch,row in ((leader,a),(worker,w)):
        require(launch["terminal"]==row["term"] and launch["project"]==row["project"]
                and launch["common"]==str(host.common), RIGHTS)
    require(all(worker["recovery"].get(k)==rec.get(k) for k in
                ("model","effort","approvalOverride","daemonPreference","delegated","mounts","volume")),RIGHTS)
    require(("codex" in os.environ.get("CCBOX_ORCA_LEAD_AGENTS","claude,codex").split(","))
            and bool(grants)==bool(record.get("grant")),RIGHTS)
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
    physical=grant_dispatch.inspect(host,a["cid"],leader,checks)
    require(physical==grant_dispatch.inspect(host,w["cid"],worker,checks,record.get("grant")),RIGHTS)
    recovery.match_runtime(host,w)
    require(all(rec[k]==v for k,v in recovery.container(host,w,rec["volume"]).items()),RIGHTS)
    proof=recovery.probe(host,w,rec["sessionId"],"live")
    require(proof.get("turn") and proof.get("writer") and proof.get("process")
            and all(proof[k]==rec[k] for k in ("process","writer","version","isolated"))
            and proof["process"]["bypass"]==bool(rec.get("approvalOverride"))
            and rec.get("initialTurn") in (None,proof["turn"]),RIGHTS)
    return dict(physical=physical,proof=proof)


def before(host,a,w,record,info):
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
    require(launch["effective"]["agent"]=="codex", RIGHTS)
    dispatches.observe(host,c["dispatch"],record,info=info)


def receipt(op, result, w):
    require(result["requestId"]==op["request"] and result["state"]=="completed"
            and result["method"]=="orchestration.workerStart", PENDING)
    r=result["receipt"]
    require(r["state"]=="ready" and r["stage"]=="input_accepted" and r["runId"]==op["run"]
            and token(r["dispatchId"])!=op["old"] and token(r["taskId"])!=op["oldTask"],PENDING)
    effects=r["effects"]
    require(len(effects)==4 and [(e["kind"],e.get("action"),e.get("id")) for e in effects]==[
        ("worktree","reused",w["tree"]),("setup","not_applicable",None),
        ("terminal","reused",w["term"]),("dispatch_input",None,w["term"])]
        and effects[2]["role"]=="agent" and effects[3]["state"]=="accepted",PENDING)
    return r["dispatchId"],r["taskId"]


def reconcile(s,a,host,data,key,op):
    w=employee(s,a,op["old"],key)
    require((a["epoch"],w["id"],w["epoch"],w["cid"])==
            (op["actorEpoch"],op["worker"],op["workerEpoch"],op["cid"]),PENDING)
    local=verify(w,False)
    org_mail.authorize(s,a,verify(a,True),op["run"])
    result=host.call("orchestration","request-show","--request",op["request"],"--full")
    new,task=receipt(op,result,w)
    workers=data["workers"]
    old=workers[op["old"]]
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
            and d["status"]=="dispatched" and start["terminal"]==w["term"]
            and start["launch"]["effective"]["agent"]=="codex"
            and start["setup"]=="not_applicable" and info["terminalResource"]["originDispatchId"]==lineage[0],
            PENDING)
    checked,state=dispatches.observe(host,new,row,info=info)
    require(state in ("ready","active") and live(host,a,w,row,op["grants"])==op["live"],PENDING)
    custody=dict(w["custody"],dispatch=new,task=task,owner=new)
    require(local.native(w["term"])==custody,PENDING)
    # The registry fence was saved before issuing. If either write is lost,
    # the same request can finish the two-file transition without a launch.
    workers[new]=checked
    old["successor"]=new
    dispatches.persist(host,data)
    w.update(custody=custody, continuedFrom=lineage)
    for r in (a,w):
        r.pop("continuing")
        r.pop("receipts",None)
    op.update(state="confirmed",dispatchId=new,taskId=task,confirmedAt=time.time())
    s["version"]+=1
    commit(s)
    return outcome(op)


def outcome(op):
    return dict(state=op["state"],requestId=op["request"],runId=op["run"],previous=op["old"],
                taskId=op["taskId"],dispatchId=op["dispatchId"],worker=op["worker"])


def handle(s,a,args,*,check=False):
    entries=s.setdefault("continuations",{})
    if check:
        require(len(args)==1)
        key=a["id"]+"/"+token(args[0])
        op=entries[key]
        require(a["epoch"]==op["actorEpoch"],SCOPE)
        if op["state"]=="confirmed":
            return outcome(op)
    else:
        name,did,spec,grants=parse(args)
        key=a["id"]+"/"+name
        require(key not in entries and not a.get("continuing"),PENDING)
    host=Host(a["priv"],a["project"],a["runtime"],a["instance"],a["tree"],60)
    data=dispatches.registry(host)
    if not check:
        w=employee(s,a,did)
        org_mail.authorize(s,a,verify(a,True),w["custody"]["run"])
        local=verify(w,True)
        record=data["workers"].get(did)
        require(record and w["tree"] not in data["pending"],SCOPE)
        info=host.call("orchestration","worker-show","--dispatch",did,"--full")
        before(host,a,w,record,info)
        pins=live(host,a,w,record,grants)
        org_mail.clear_inbox(local,w)
        op=entries[key]=dict(actorEpoch=a["epoch"],worker=w["id"],workerEpoch=w["epoch"],cid=w["cid"],
                old=did,oldTask=record["task"],run=record["run"],grants=grants,live=pins,
                request=str(uuid.uuid4()),digest=hashlib.sha256(spec.encode()).hexdigest(),
                state="pending",createdAt=time.time())
        a["continuing"]=w["continuing"]=key
        commit(s)
        (host.priv/"issued").touch()
        try:
            host.call("orchestration","worker-start","--terminal",w["term"],"--run",op["run"],
                      "--spec",spec,"--retry-request",op["request"],"--full")
        except Refused:
            pass  # Lost receipt: read the original request; never issue another.
    try:
        return reconcile(s,a,host,data,key,op)
    except (OSError,KeyError,Refused,TypeError,ValueError) as exc:
        raise Refused(PENDING+" "+key.split("/",1)[1]+"。"+str(exc)) from exc
