#!/usr/bin/env python3
"""Read-only inventory for the host Owner. Never evaluates live readiness."""
from hashlib import sha256
import json
from pathlib import Path
import sys

if __name__ == "__main__" and (len(sys.argv) != 1 or not sys.flags.isolated or not sys.dont_write_bytecode):
    sys.exit("仅由 Owner 在获准的宿主环境使用 python3 -IB 运行，不接受参数")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release


def ref(key):
    if not isinstance(key, str) or not key:
        raise ValueError
    return sha256(key.encode()).hexdigest()[:16]


def projection_clear(state):
    try:
        release.dependencies(state)
    except release.Refused:
        return False
    return True


def explain(state):
    # Only the unmodified, complete snapshot determines the result.
    try:
        release.drained(state)
    except release.Unavailable:
        raise
    except release.Refused:
        clear = False
    else:
        clear = True
    sessions, reviews, starts = state["sessions"], state.get("reviews", []), state["starts"]
    items = []
    receivers = {(row["runtime"], row["inheritedMail"]) for row in sessions.values() if row.get("inheritedMail")}
    for key, op in starts.items():
        if not projection_clear(dict(sessions={}, reviews=[], starts={key: op})):
            items.append(dict(ref=ref(key), reason="启动票据未结", actor="原申请方与 Owner"))
    for sid, row in sessions.items():
        if not projection_clear(dict(sessions={sid: row}, starts={})):
            item = dict(ref=ref(sid), status=row["status"])
            if "job" in row and row["job"]["state"] in ("working", "submitted"):
                active = row["status"] == "active"
                items.append(dict(item, reason="独立任务未结", job=row["job"]["state"],
                                  actor="原员工和在职主管" if active else "Owner 单独评审"))
                # Keep a coexisting writer/fence visible. This projection is
                # explanatory only. 'clear' always uses the untouched snapshot.
                other = {k: v for k, v in row.items() if k != "job"}
                if projection_clear(dict(sessions={sid: other}, starts={})):
                    continue
            items.append(dict(item, reason="仍在职、归属或收尾未确认", actor="原版本负责人和 Owner"))
    for pin in reviews:
        if not projection_clear(dict(sessions={}, starts={}, reviews=[pin])):
            old = sessions.get(pin["manager"], {})
            receiver = (pin["runtime"], pin["runId"]) in receivers
            active = (old.get("status") == "active" and not old.get("inheritedMail")
                      and old.get("runtime") == pin["runtime"] and old.get("epoch")
                      and old["epoch"] == pin.get("managerEpoch")
                      and (old.get("reader") or {}).get("id") == pin["runId"]
                      and type(pin.get("generation")) is int
                      and (old.get("reader") or {}).get("generation") == pin["generation"])
            items.append(dict(ref=ref(pin["taskId"]), manager=ref(pin["manager"]), mailTransferred=receiver,
                              reason="审核请求待核" if "pending" in pin else
                                     "退回未结" if pin.get("returned") else "审核未批准",
                              actor="原主管核验任期" if active else "Owner 单独评审"))
    if clear != (not items):
        raise ValueError
    return dict(registry="未见阻塞" if clear else "阻断", blockers=items, live="未核验")


def read():
    try:
        with release.registry_snapshot() as (state, _):
            return explain(state)
    except (release.Unavailable, KeyError, TypeError, AttributeError, ValueError, RuntimeError):
        return dict(registry="未知，暂停切换", live="未核验")


if __name__ == "__main__":
    result = read()
    print(json.dumps(result, ensure_ascii=False))
    sys.exit({"未见阻塞": 0, "阻断": 1}.get(result["registry"], 2))
