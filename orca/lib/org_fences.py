"""Per-dispatch stop fences. A single top-level stopPlan remains visible to older readers.

Access under the host registry lock only. A busy CLI still has just one output
file. Archive its old uncertain plan before assigning that slot to an unrelated
dispatch. Never use the CLI files to reconstruct an earlier operation.
"""
from worktree_host import require, token

WAIT = "回收身份或冲突范围不明。请先 team stop-check 查看原请求"


def plans(actor):
    head = actor.get("stopPlan")
    tail = actor.get("stopBacklog", {})
    require(isinstance(tail,dict) and (not tail or head) and
            all(key == p.get("id") for key,p in tail.items()), WAIT)
    if not head:
        return []
    require(isinstance(head,dict) and head.get("id") not in tail,WAIT)
    return [head,*tail.values()]


def select(actor, key=None):
    entries=plans(actor)
    if key is not None:
        token(key)
        entries=[p for p in entries if p["id"] == key or p["binding"]["dispatch"] == key]
    require(len(entries)==1,"多笔或无匹配请求，先核对 stop-check 清单再指定原请求号")
    return entries[0]


def assign(actor,p):
    if actor.get("stopPlan"):
        prior=actor["stopPlan"]
        require(prior["phase"]=="unknown" and prior["id"]!=p["id"],WAIT)
        actor.setdefault("stopBacklog",{})[prior["id"]]=prior
    actor["stopPlan"]=p


def remove(actor,p):
    require(select(actor,p["id"]) is p, WAIT)
    tail=actor.get("stopBacklog",{})
    if actor["stopPlan"] is p:
        del actor["stopPlan"]
        if tail:
            actor["stopPlan"]=tail.pop(next(iter(tail)))
    else:
        del tail[p["id"]]
    if not tail:
        actor.pop("stopBacklog",None)


def pending(s,a):
    for p in plans(a):
        b=p.get("binding") or {}
        old=s["sessions"].get(p.get("target"))
        require(old and p.get("id") and p.get("phase")=="unknown" and a["epoch"]==p.get("actorEpoch")
                and old.get("stopFence")==p["id"]==old.get("busy")
                and old.get("cid")==p.get("cid") and old.get("creator")==a["id"]
                and old.get("managerEpoch")==a["epoch"] and old.get("runtime")==a["runtime"]
                and all(b.get(k) and b[k]==old.get(k) for k in ("term","instance","tree","runtime"))
                and all(b.get(k) and b[k]==(old.get("custody") or {}).get(k) for k in ("dispatch","run","task"))
                and b.get("resource") and isinstance(b.get("prior"),list), WAIT)
        yield p,b,old


def separate(s,a,w):
    """A pending sibling must have a different employee, tree, terminal, container and assignment."""
    for p,b,old in pending(s,a):
        c=w.get("custody") or {}
        did=c.get("dispatch")
        require(w["runtime"]==a["runtime"] and w["id"]!=old["id"] and
                all(w.get(k) and w[k]!=old.get(k) for k in ("tree","term","instance","project","cid"))
                and (not old.get("worktree") or w.get("worktree")!=old["worktree"])
                and w.get("manager")!=old["id"] and w.get("creator")!=old["id"]
                and old.get("manager")!=w["id"] and old.get("creator")!=w["id"]
                and c.get("task")!=b["task"] and did not in [b["dispatch"],*b["prior"]]
                and b["dispatch"] not in w.get("continuedFrom",[]) and did not in p.get("descendants",{})
                and (w.get("fixed") or {}).get("resource")!=b["resource"],
                f"与未决派发 {b['dispatch']} 冲突，先 team stop-check {p['id']}")


def withdrawn(s,a):
    # Native abandonment leaves the original terminal and its mounts live.
    for w in s.get("sessions",{}).values():
        if w.get("abandonFence") and w["runtime"]==a["runtime"]:
            yield w


def available(s,a,tree_id,task=None,did=None):
    for w in withdrawn(s,a):
        require(tree_id and tree_id!=w["tree"] and task!=w["custody"]["task"]
                and did!=w["custody"]["dispatch"],"撤派未释放，先核对原进程、终端和占用")


def tree(s,a,tree_id,task=None,did=None):
    available(s,a,tree_id,task,did)
    for p,b,old in pending(s,a):
        require(tree_id and tree_id!=old["tree"] and task!=b["task"] and did!=b["dispatch"]
                and did not in b["prior"] and did not in p.get("descendants",{}),WAIT)


def dependencies(s,a,rows,refs):
    from org_review import deps
    # Treat the task dependency component as one conflict domain.
    group=set(refs)
    require(group <= rows.keys(),WAIT)
    while True:
        n=len(group)
        for key,t in rows.items():
            related={key,*deps(t["deps"])}
            if group & related:
                group.update(related)
        if len(group)==n:
            break
    for w in withdrawn(s,a):
        require(w["custody"]["task"] not in group,"撤派未释放，关联任务或依赖不可变更")
    for _,b,_ in pending(s,a):
        require(b["task"] in rows and b["task"] not in group,WAIT)


def review(s,a,rows,source):
    if not plans(a):
        return
    dependencies(s,a,rows,{source})
    did=rows[source].get("dispatch_id")
    if not did:
        require(rows[source]["status"] in ("ready","blocked"),WAIT)
        return
    matches=[w for w in s["sessions"].values() if did and w["runtime"]==a["runtime"]
             and (w.get("custody") or {}).get("dispatch")==did]
    require(len(matches)==1,WAIT)
    separate(s,a,matches[0])
