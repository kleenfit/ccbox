"""Departure edges are historical evidence, never authority."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
import org_lineage as lineage
import org_policy as policy
import org_handover as handover
import org_state as db


def team():
    s = db.initial()
    def add(sid, role="worker", parent=None):
        row = dict(id=sid, role=role, common="/sample/.git", native=bool(parent),
                   root=str(db.ROOT), agent="codex", branch="refs/heads/"+sid,
                   worktree="tree-"+sid, project="/sample/示例库 "+sid,
                   term="term_"+sid, runtime="local", instance="pty:"+sid)
        if parent:
            row.update(managerEpoch=s["sessions"][parent]["epoch"],
                       custody=dict(run="run_"+parent, task="task_"+sid, dispatch="ctx_"+sid,
                                    owner="ctx_"+sid, coordinator="term_"+parent,
                                    endpoint="pty:"+sid, generation=1))
        return policy.register(s,row,parent)
    director = add("D","director")
    leader = add("L",parent="D")
    policy.change(s, "D", "L", "leader", "D", fixed=dict(managerEpoch=director["epoch"]))
    return s,director,leader,add("W",parent="L")


class Departure(unittest.TestCase):
    def inspect(self, s, sid):
        before = deepcopy(s)
        with patch.object(handover,"verify",side_effect=AssertionError("offline manager")):
            report = handover.inspect(s,sid)
        self.assertEqual(before,s)
        self.assertEqual([],report["children"])
        self.assertIn("relations",report, "直属清空后遗失原下属")
        rows = report["relations"]
        self.assertEqual(len(rows),len({r["id"] for r in rows}))
        return {r["id"]:r for r in rows}

    def verify_loss(self, first, second):
        # Both orders were originally exercised in the isolated 9351e9 batch.
        s, d, l, w = team()
        for sid in (first, second):
            policy.depart(s, sid, "lost")
            if sid == first:
                if sid == "D":
                    self.assertTrue(l["pending"])
                    self.assertEqual(w["manager"], "L")
                else:
                    self.assertTrue(w["pending"])
                    self.assertIsNone(w["manager"])
        before = deepcopy(s)
        relations, unknown = lineage.inspect(s, "D")
        by_id = {x["id"]:x for x in relations}
        self.assertEqual(set(by_id), {"L", "W"})
        self.assertEqual(len(relations), 2)
        self.assertEqual((by_id["W"]["via"], by_id["W"]["depth"], by_id["W"]["state"]), ("L", 2, "pending"))
        self.assertEqual(d["departure"]["children"], ["L"] if first == "D" else [])
        self.assertEqual(l["departure"]["children"], ["W"])
        self.assertTrue(w["pending"])
        self.assertEqual(w["status"], "active")
        self.assertIsNone(w["manager"])
        self.assertEqual(w["creator"], "L")
        for sid in ("D", "L"):
            self.assertFalse(policy.can_manage(s, sid, "W"))
            with self.assertRaises(ValueError):
                policy.close_plan(s, sid, "W")
        if first == "D":
            self.assertFalse(by_id["W"]["creatorTermMatches"])
            self.assertTrue(unknown)
        self.assertEqual(s, before)

    def test_director_first(self):
        self.verify_loss("D", "L")

    def test_leader_first(self):
        self.verify_loss("L", "D")

    def test_director_lost_pending_leader_and_its_worker(self):
        s,d,l,w = team()
        policy.depart(s,"D","lost")
        self.assertTrue(l["pending"])
        self.assertEqual(("active",None,"L"),(l["status"],l["manager"],w["manager"]))
        rows = self.inspect(s,"D")
        self.assertTrue(rows["L"]["atDeparture"])
        self.assertEqual("pending",rows["L"]["state"])
        self.assertEqual(("current",2,"L"),tuple(rows["W"][k] for k in ("state","depth","via")))
        self.assertFalse(policy.can_manage(s,"D","L"))
        policy.depart(s,"D","closed")
        self.assertTrue(self.inspect(s,"D")["L"]["atDeparture"])

    def test_leader_crash_and_later_director_exit(self):
        s,d,l,w = team()
        policy.depart(s,"L","lost")
        self.assertEqual(("active",None), (w["status"],w["manager"]))
        self.assertTrue(w["pending"])
        self.assertEqual("pending",self.inspect(s,"L")["W"]["state"])
        policy.depart(s,"D","lost")
        rows = self.inspect(s,"D")
        self.assertEqual("ended",rows["L"]["state"])
        self.assertEqual(2,rows["W"]["depth"])

    def test_legacy_event_never_grants_ownership_or_claims_departure(self):
        s,d,l,w = team()
        policy.depart(s,"D","lost")
        d.pop("departure",None)
        l.pop("creator")
        row = self.inspect(s,"D")["L"]
        self.assertIsNone(row["atDeparture"])
        self.assertIn("event", row["sources"])
        self.assertFalse(policy.can_manage(s,"D","L"))
        s["events"].clear()
        l["creator"]="D"
        self.assertIsNone(self.inspect(s,"D")["L"]["atDeparture"])
        self.assertIn("未知",str(handover.inspect(s,"D")["unknown"]))

    def test_independent_director_and_transferred_employee_are_not_controlled(self):
        s,d,l,w = team()
        od=policy.register(s,dict(d,id="OD",role="od"),None)
        other=policy.register(s,dict(d,id="D2",creator=None),od["id"])
        policy.depart(s,"OD","lost")
        self.assertFalse(self.inspect(s,"OD"))
        worker=policy.register(s,dict(d,id="W2",role="worker",creator=None),"D")
        policy.change(s,None,"W2","worker","D2")
        leader=policy.register(s,dict(d,id="L2",role="leader",creator=None),"D")
        policy.change(s,None,"L2","director",None)
        policy.depart(s,"D","lost")
        rows=self.inspect(s,"D")
        self.assertEqual(("transferred","independent"),(rows["W2"]["state"],rows["L2"]["state"]))
        self.assertFalse(rows["W2"]["atDeparture"])
        self.assertFalse(policy.can_manage(s,"D","W2"))
        self.assertTrue(policy.can_manage(s,"D2","W2"))
        self.assertEqual("director",other["role"])

    def test_missing_record_and_cycle_never_make_a_clean_report(self):
        s,d,l,w=team()
        policy.depart(s,"D","lost")
        w["creator"]="L"
        l["creator"]="W"
        rows=self.inspect(s,"D")
        self.assertEqual(set(rows),{"L","W"})
        self.assertIn("环",str(handover.inspect(s,"D")["unknown"]))
        del s["sessions"]["L"]
        self.assertEqual("unknown",self.inspect(s,"D")["L"]["state"])


if __name__ == "__main__":
    unittest.main()
