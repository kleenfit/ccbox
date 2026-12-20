"""Read-only relationship evidence. This graph is never a permission check."""
from collections import defaultdict, deque


def index(s):
    edges = defaultdict(dict)
    def add(parent, child, source, at=None):
        if isinstance(parent, str) and parent and isinstance(child, str) and child:
            edges[parent].setdefault(child, {})[source] = at

    for event in s.get("events", ()):
        for side in ("before", "after"):
            record = event.get(side)
            if isinstance(record, dict):
                add(record.get("manager"), event.get("target"), "event", event.get("at"))
    for sid, row in s["sessions"].items():
        add(row.get("manager"), sid, "manager", row.get("created"))
        if row.get("native"):
            add(row.get("creator"), sid, "native", row.get("created"))
        rec = row.get("recovery") or {}
        add(rec.get("previousManager"), sid, "previous", rec.get("endedAt"))
        departure = row.get("departure") or {}
        for child in departure.get("children", ()):
            add(sid, child, "departure", departure.get("at"))
    return edges


def state(row, via):
    if not row or row.get("status") not in ("lost", "closed", "active", "closing"):
        return "unknown"
    if row["status"] in ("lost", "closed"):
        return "ended"  # Registry state only. No inference about the process.
    if row.get("pending"):
        return "pending"
    if row.get("manager") == via:
        return "current"
    if row.get("manager"):
        return "transferred"
    return "unknown" if row.get("native") else "independent"


def inspect(s, sid):
    rows, edges = s["sessions"], index(s)
    todo, seen = deque([(sid, 0)]), {sid}
    result, unknown = [], []
    while todo:
        parent, depth = todo.popleft()
        row = rows.get(parent, {})
        departure = row.get("departure")
        if row.get("status") in ("lost", "closed") and not departure:
            unknown.append(parent + " 离任时的完整直属清单未知，仅有历史线索")
        for child, sources in edges.get(parent, {}).items():
            if child in seen:
                unknown.append(child + " 存在重复路径或历史环，已停止重复展开")
                continue
            seen.add(child)
            item = rows.get(child, {})
            relation = state(item, parent)
            if relation == "unknown":
                unknown.append(child + " 登记或当前关系未知")
            at = sources.get("departure") or sources.get("event") or sources.get("previous")
            term = (departure or {}).get("epoch") or row.get("epoch")
            epoch = item.get("managerEpoch") if "native" in sources else None
            match = epoch == term if epoch and term else None
            if match is False:
                unknown.append(child + " 原生创建者与当前或离任任期不符")
            result.append(dict(id=child, via=parent, depth=depth+1, sources=sorted(sources),
                               evidenceAt=at or item.get("created"), state=relation,
                               atDeparture=("departure" in sources) if departure else None,
                               registeredStatus=item.get("status"), manager=item.get("manager"),
                               nativeCreator=item.get("creator") if item.get("native") else None,
                               creatorTermMatches=match))
            # Do not expand a transferred independent team's new employees
            # under its former manager. Native creator edges remain a stop risk.
            if relation not in ("transferred", "independent") or "native" in sources:
                todo.append((child, depth+1))
    return result, unknown
