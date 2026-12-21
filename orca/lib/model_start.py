"""Scope selected native launches to the original admission. No inference from a missing reply."""
from pathlib import Path

from grant_dispatch import cid_for
from grant_launch import claim_path
import org_mail
import org_state as db
import org_stop
from worktree_dispatch import checkout_identity, closed, confirm_exit
from worktree_host import Refused, decode, read, require, token

RETRY = "只可按原 Run、Task、派发和当前或原树实例，重试已失败且确已释放的本届员工"
WAIT = "选型派发回执未确认。请用 orca team model start-check 核对原请求和员工状态，禁止重发"


def verify_retry(s,a,host,opts,tree):
    did = token(opts["--retry-of"])
    task = token(opts["--task"])
    run = token(opts["--run"])
    require(not a.get("modelRetries",{}).get(did) and
            opts.get("--worktree") != "new-child" and (opts.get("--worktree") == "current" or tree),RETRY)
    org_mail.authorize(s,a,host,run)
    info = org_stop._show(host,did)
    d, w, r = info["dispatch"],info["worker"],info["terminalResource"]
    ident = tree or checkout_identity(host,host.tree)
    require(d["status"] == w["state"] == "failed" and d["taskId"] == task and d["runId"] == run
            and d["creatorDispatchId"] == (a.get("custody") or {}).get("dispatch")
            and not d.get("followUpOf") and not info.get("handedOnTo") and not info.get("server")
            and not info.get("coordinatedFrom") and w["startOptions"]["agent"] == opts["--agent"]
            and w["runtimeEpoch"] == r["endpointId"] == host.runtime and not r["priorOwnerDispatchIds"]
            and r["ownershipState"] == r["releaseState"] == "released" and not r.get("retainedReason")
            and r["originDispatchId"] == r["ownerDispatchId"] == did and closed(host,info)
            and r["worktreeId"] == w["worktreeId"] == ident["id"]
            and r["terminalHandle"] == w["agentTerminalHandle"] != host.handle, RETRY)
    last = host.call("orchestration","dispatch-show","--task",task,"--full")["dispatch"]
    require(last["id"] == did and last["task_id"] == task and last["run_id"] == run
            and last["creator_handle"] == a["term"] and last["status"] == "failed",RETRY)
    previous = [u for u in s["sessions"].values() if u["runtime"] == a["runtime"]
                and (u.get("custody") or {}).get("dispatch") == did]
    if previous:
        require(len(previous) == 1,RETRY)
        u = previous[0]
        c = u["custody"]
        org_stop._binding(info)
        old = u.get("recovery") or {}
        require(u["status"] in ("lost","closed") and u.get("departure") and u.get("manager") is None
                and not any(u.get(k) for k in ("stopFence","abandonFence","pending","continuing"))
                and old.get("source") == "container" and old.get("previousRole") == u["role"] == "worker"
                and old.get("previousEpoch") == u["departure"]["epoch"] and old.get("endedAt")
                and not any(old.get(k) for k in ("unconfirmed","resumedBy","handedTo","attached","claim"))
                and u["creator"] == a["id"] and u["managerEpoch"] == a["epoch"]
                and old.get("previousManager") == a["id"] and old.get("handoff") is False
                and u["agent"] == opts["--agent"] and c["coordinator"] == a["term"]
                and c["owner"] == did and c["run"] == run and c["task"] == task
                and c["generation"] == a["reader"]["generation"] and u["common"] == a["common"]
                and u["term"] == r["terminalHandle"] == last["assignee_handle"]
                and u["instance"] == c["endpoint"] == r["endpointIncarnation"] == last["process_incarnation"]
                and u["tree"] == ident["id"] and u["worktree"] == ident["instanceId"]
                and u["project"] == ident["path"] and u["branch"] == ident["branch"]
                and (u["device"],u["inode"]) == (ident["dev"],ident["ino"]),RETRY)
        org_stop._gone(host,u,info)
    else:
        # A pre-readiness failure can have no assignee. Require the host's
        # durable pre-grant binding and the original, completed request.
        evidence = decode(read(claim_path(host.store,token(r["terminalHandle"]))))
        req = evidence["request"]
        require(evidence["checkout"] == ident and evidence["terminal"] == r["terminalHandle"]
                and evidence["incarnation"] == r["endpointIncarnation"]
                and evidence["task"] == task and evidence["run"] == run
                and evidence["dispatch"] == did and w["stage"] == "agent_readiness"
                and a["modelStarts"][req]["scope"] == org_mail.context(a)
                and a["modelStarts"][req]["dispatch"] == did and not d["assigneeHandle"]
                and not d["processIncarnation"] and not last["assignee_handle"] and not last["process_incarnation"],RETRY)
        original = host.call("orchestration","request-show","--request",token(req),"--full")
        require(original["state"] == "completed" and original["requestId"] == req
                and original["method"] == "orchestration.workerStart"
                and original["receipt"]["dispatchId"] == did
                and original["receipt"]["taskId"] == task and original["receipt"]["runId"] == run,RETRY)
        item = a["modelStarts"][req]
        _receipt(item,req,original["receipt"])
        require(item["state"] == "observed" and item["nativeState"] == original["receipt"]["state"] == "failed"
                and item["issuer"] == [a["instance"],a["cid"],a["runtime"],a["term"],a["worktree"]]
                and item["task"] == task and item["run"] == run,RETRY)
        confirm_exit(host,r)
        require(not cid_for(host,r["terminalHandle"]),RETRY)
    return ident


def actor(s,host,opts,tree):
    a = db.current(s,str(host.priv))
    require(a["busy"] is True and a.get("recordReceipt") == "worker-start" and a["role"] != "worker"
            and a["runtime"] == host.runtime and a["term"] == host.handle and a["instance"] == host.instance
            and not a.get("modelStarting") and not a.get("continuing"), WAIT)
    org_stop.require_free(a,scoped=True)
    org_stop.fences.tree(s,a,tree["id"] if tree else a["tree"],opts.get("--task"),opts.get("--retry-of"))
    db.eligible(s,a)
    db.verify(a,True)
    return a


def precheck(host,opts,tree):
    with db.locked() as s:
        a = actor(s,host,opts,tree)
        if opts.get("--retry-of"):
            return verify_retry(s,a,host,opts,tree)


def reserve(host,request,opts,tree):
    # The bridge holds the nonblocking repository lock. Grant a read-back
    # capability before issue, never a receipt or a replay capability.
    with db.locked() as s:
        a = actor(s,host,opts,tree)
        if a.get("reader"):
            org_mail.authorize(s,a,host,opts.get("--run") or a["reader"]["id"])
        else:
            require(a.get("newRun") == "worker-start" and not opts.get("--run")
                    and org_mail.current(host,a) is None,org_mail.STALE)
        retry = opts.get("--retry-of")
        if retry:
            verify_retry(s,a,host,opts,tree)
            a.setdefault("modelRetries",{})[retry] = request
        require(request not in a.setdefault("modelStarts",{}) and request not in a.get("receipts",{}))
        a["modelStarting"] = request
        a["modelStarts"][request] = dict(scope=org_mail.context(a), state="issuing", retry=retry,
                target=opts.get("--task"), pins={k:opts.get("--"+k) for k in ("agent","model","effort")},
                issuer=[a["instance"],a["cid"],a["runtime"],a["term"],a["worktree"]])
        a.setdefault("receipts",{})[request] = dict(method="worker-start",scope=org_mail.context(a))
        host.guard()
        db.commit(s)


def _receipt(item,key,data):
    require(data["mutation"]["requestId"] == key and data["mutation"]["replayed"] is False
            and data["launch"]["requested"] == item["pins"] and data["state"] in ("ready","failed")
            and item["target"] in (None,data["taskId"]) and token(data["taskId"])
            and token(data["dispatchId"]) and token(data["runId"]) == data["run"]["id"],WAIT)


def _remember(row,key,data):
    item = row["modelStarts"][key]
    item.update(scope=org_mail.context(row),state="observed",dispatch=data["dispatchId"],
                run=data["runId"],task=data["taskId"],nativeState=data["state"])
    row["receipts"][key] = dict(method="worker-start",scope=org_mail.context(row))
    row.pop("modelStarting")


def finish(row,rc,raw=None):
    key = row.get("modelStarting")
    if not key:
        return
    item = row["modelStarts"][key]
    try:
        value = decode(read(Path(row["priv"])/"out",org_mail.WIRE) if raw is None else raw)
        require(rc == 0 and value["ok"] is True and value["_meta"]["runtimeId"] == row["runtime"])
        data = value["result"]
        _receipt(item,key,data)
        require(data["runId"] == row["reader"]["id"])
        _remember(row,key,data)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,Refused):
        item["state"] = "unknown"


def review(s,a,host,key=None):
    """Recover only this admission. Never infer a Run from find-by-actor or issue a second start."""
    key = token(key or a.get("modelStarting") or "")
    item = a.get("modelStarts",{}).get(key)
    require(item and a["status"] == "active" and a["role"] != "worker" and not any(
            a.get(k) for k in ("busy","pending","transfer","abandonFence","inheritedMail","continuing"))
            and item["issuer"] == [a["instance"],a["cid"],a["runtime"],a["term"],a["worktree"]]
            and item["scope"] == org_mail.context(a) == a.get("receipts",{}).get(key,{}).get("scope"),WAIT)
    org_stop.require_free(a,scoped=True)
    db.verify(a,True)
    pending = a.get("mailPending")
    if pending:
        probe = a.get("mailRecovery") or {}
        require(pending == org_mail.REVIEW and a.get("modelStarting") == key and not a.get("reader")
                and probe.get("method") == "worker-start" and probe.get("identity") == org_mail._identity(a)
                and not probe.get("complete"),WAIT)
    else:
        db.eligible(s,a)
    if a.get("reader"):
        org_mail.authorize(s,a,host,a["reader"]["id"])
    if item["state"] != "observed":
        require(a.get("modelStarting") == key,WAIT)
        original = host.call("orchestration","request-show","--request",key,"--full")
        require(original["state"] == "completed" and original["requestId"] == key
                and original["method"] == "orchestration.workerStart",WAIT)
        data = original["receipt"]
        _receipt(item,key,data)
        current = org_mail.current(host,a)
        require(current and current["id"] == data["runId"],WAIT)
        db.verify(a,True)
        if not a.get("reader"):
            require(data["run"]["created"] is True and current["consumer_generation"] == 1,WAIT)
            a["reader"] = org_mail.proof(a,current)
            a.pop("mailPending",None)
            org_mail._forget(a)
        else:
            require(a["reader"] == org_mail.proof(a,current),WAIT)
        _remember(a,key,data)
        db.commit(s)
    return dict(request=key,state="observed",nativeState=item["nativeState"],dispatch=item["dispatch"],
                run=item["run"],task=item["task"],next="按原派发 worker-show 核对员工、交互和释放。精准派工另用 worktree dispatch-verify")
