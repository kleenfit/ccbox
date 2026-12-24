"""Prove an expired appointment for Owner observation only. No authority is restored."""
import re

import org_policy as policy
from worktree_host import require


def _departed(row):
    departure = row.get("departure") or {}
    old = row.get("recovery") or {}
    require(row.get("status") == "lost" and row.get("manager") is None
            and row.get("mode") == "run" and old.get("source") == "container"
            and old.get("engine") and old.get("endedAt")
            and re.fullmatch("[0-9a-f]{64}", row.get("cid") or "")
            and departure.get("epoch") and row.get("epoch") and row["epoch"] != departure["epoch"]
            and old.get("previousEpoch") == departure["epoch"]
            and old.get("previousRole") == row["role"] and "previousManager" in old
            and not any(old.get(k) for k in ("unconfirmed", "claim", "resumedBy", "handedTo", "attached"))
            and not any(k in row for k in ("stopPlan", "stopFence", "lastCloseout"))
            and not any(row.get(k) for k in (
                "busy", "pending", "pendingBy", "continuing", "continuedFrom", "transfer", "inheritedMail",
                "stopBacklog", "abandonFence", "mailProbe", "mailRecovery", "checking", "newRun")),
            "离任、原容器或交接依据不完整，保留原记录")
    return departure, old


def appointment(s, actor, worker):
    """Check the original role transitions in order, including unrelated siblings interleaving.

    No stop was issued, so there are no request-bound epoch stamps on the events.
    The saved departure, recovery, reader and worker must agree independently.
    """
    ad, ar = _departed(actor)
    wd, wr = _departed(worker)
    aid, wid = actor["id"], worker["id"]
    reader = actor.get("reader") or {}
    children = ad.get("children")
    require(worker.get("native") is True and not actor.get("native") and not actor.get("custody")
            and actor["role"] in ("director", "od", "leader") and ar["previousManager"] is None
            and ar.get("handoff") is False and actor.get("mailPending") == policy.OFFLINE_READER
            and actor["runtime"] == worker["runtime"] and actor["common"] == worker["common"]
            and actor["term"] != worker["term"] and actor["instance"] != worker["instance"]
            and ad["epoch"] == worker.get("managerEpoch") == reader.get("epoch")
            and reader.get("id") and type(reader.get("generation")) is int and reader["generation"] > 0
            and type(worker["custody"].get("generation")) is int
            and isinstance(children, list) and len(set(children)) == len(children) and wd.get("children") == []
            and not any(x.get("inheritedMail") == reader.get("id") and x["runtime"] == actor["runtime"]
                        for x in s["sessions"].values()),
            "原主管、邮箱、任期或下属清单已变化")
    first = wid in children
    require(wr.get("handoff") is first and wr["previousManager"] == (None if first else aid),
            "原直属关系或交接记录不符")

    # Only the original direct worker may have become an orphan on this departure.
    direct = dict(policy._snapshot(worker), status="active", manager=aid)
    orphan = dict(direct, manager=None, pending=policy.ORPHANED)
    parent = dict(policy._snapshot(actor), status="active")
    expected = [(aid, "失联", parent, policy._snapshot(actor))]
    if first:
        expected.insert(0, (wid, "待交接", direct, orphan))
        expected.append((wid, "失联", orphan, policy._snapshot(worker)))
    else:
        expected.insert(0, (wid, "失联", direct, policy._snapshot(worker)))
    events = [e for e in s.get("events", ()) if e.get("target") in (aid, wid)
              and isinstance(e.get("after"), dict) and "role" in e["after"]]
    observed = [(e["target"], e["event"], e.get("before"), e["after"]) for e in events]
    previous = observed[:-len(expected)]
    require(len(previous) >= 2 and previous[-1] == (wid, "任命", None, direct)
            and previous[-2][0] == aid and previous[-2][3] == parent
            and all(item[0] == aid for item in previous[:-1])
            and observed[-len(expected):] == expected
            and all(not e.get("stopRequest") and not e.get("stopRequests") and e.get("actor") is None
                    for e in events[-len(expected):]),
            "缺少原主管及员工离任事件，或发生过转管")
    return ad["epoch"]
