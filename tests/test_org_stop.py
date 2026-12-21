"""Offline regressions for Orca 1.4.313's cross-Run creator graph and stop receipts."""
from copy import deepcopy
from pathlib import Path
import json
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
import org_stop as stop
from worktree_host import Refused


class Fixture:
    runtime = "local-runtime"

    def __init__(self):
        self.workers, self.calls, self.containers = {}, [], {}
        self.scope, self.extra, self.paged = "all", [], False
        self.team = dict(sessions={})

    def add(self, sid, role, parent=None, *, creator=None):
        term, instance = "term_" + sid, "工作区 1:" + sid
        row = dict(id=sid, runtime=self.runtime, native=bool(parent), term=term, instance=instance,
                   epoch="epoch-" + sid, project="/tmp/工作区 1", common=".git", tree="tree",
                   worktree="guid", role=role, manager=parent, creator=parent, status="active",
                   cid="cid-" + sid, custody=None)
        self.team["sessions"][sid] = row
        self.containers[term] = row["cid"]
        if parent:
            actor = self.team["sessions"][parent]
            row["managerEpoch"] = actor["epoch"]
            did = "d" + sid
            run = "r" + parent
            task = "t" + sid
            actor["reader"] = dict(id=run, generation=1, terminal=actor["term"],
                                   instance=actor["instance"], runtime=self.runtime, epoch=actor["epoch"])
            edge = creator or (actor["custody"] or {}).get("dispatch")
            row["custody"] = dict(dispatch=did, owner=did, run=run, task=task, generation=1,
                                  endpoint=instance, coordinator=actor["term"])
            res = dict(id="resource" + sid, ownerDispatchId=did, originDispatchId=did,
                       priorOwnerDispatchIds=[], terminalHandle=term, endpointId=self.runtime,
                       endpointIncarnation=instance, worktreeId="tree", releaseState="retained",
                       retainedReason="user_requested", ownershipState="owned")
            eff = dict(kind="terminal", action="created", role="agent", id=term)
            self.workers[did] = dict(
                dispatch=dict(id=did, runId=run, taskId=task, creatorDispatchId=edge, followUpOf=None,
                              processIncarnation=instance, assigneeHandle=term,
                              hostScope=dict(kind="local",hostId="local")),
                worker=dict(state="active", dispatchId=did, agentTerminalHandle=term,
                            runtimeEpoch=self.runtime, worktreeId="tree", effects=[eff],
                            residualResources=[eff]),
                terminalResource=res, observation=dict(status="live", exactWorker=True))
        return row

    def call(self, *args):
        self.calls.append(args)
        if args[:2] == ("orchestration", "worker-list"):
            items = [dict(dispatchId=k, runId=v["dispatch"]["runId"], taskId=v["dispatch"]["taskId"],
                          projection=dict(host=dict(kind="local",id="local")))
                     for k, v in self.workers.items()]
            start = int(args[-1]) if "--cursor" in args else 0
            more = self.paged and start+1 < len(items)
            return dict(workers=items[start:start+1] if more else items[start:],
                        page=dict(hasMore=more, nextCursor=str(start+1) if more else None,
                                  total=len(items)), scope=dict(source=self.scope))
        if args[:2] == ("orchestration","dispatch-show"):
            d = next(i["dispatch"] for i in self.workers.values() if i["dispatch"]["taskId"] == args[3])
            return dict(dispatch=dict(id=d["id"],run_id=d["runId"],task_id=d["taskId"],
                    creator_handle="term_"+d["runId"][1:], assignee_handle=d["assigneeHandle"],
                    process_incarnation=d["processIncarnation"], status=d.get("status")))
        if args[:2] == ("orchestration","task-list"):
            tasks = [dict(id=d["taskId"], run_id=args[3], deps="[]", dispatch_id=d["id"],
                          status="blocked" if d.get("status") == "failed" else d.get("status"))
                     for d in (v["dispatch"] for v in self.workers.values()) if d["runId"] == args[3]]
            return dict(tasks=tasks, count=len(tasks), runId=args[3], legacyReadOnly=False)
        if args[:2] == ("orchestration","worker-show"):
            return deepcopy(self.workers[args[3]])
        if args[:2] == ("orchestration","run-show"):
            return dict(run=dict(id=args[3], coordinator_handle="term_" + args[3][1:],
                                 legacy=0, consumer_generation=1))
        if args[:2] == ("orchestration","run-current"):
            actor = self.team["sessions"][args[3].replace("term_","")]
            return dict(run=dict(id=actor["reader"]["id"], coordinator_handle=args[3], legacy=0,
                                 consumer_generation=1))
        if args[:2] == ("terminal","list"):
            items = [dict(handle=v["term"], worktreeId=v["tree"], worktreePath=v["project"],
                          executionHostId="local", orphaned=False, connected=True,
                          ptyId="工作区 1",incarnationId=v["id"])
                     for v in self.team["sessions"].values() if v["term"] in self.containers]
            items.extend(self.extra)
            return dict(terminals=items, totalCount=len(items), truncated=False,
                        hostScope=dict(hostIds=["local"],omittedHostIds=[]))
        raise AssertionError(args)

    def exit(self, did, *, released=True, state="stopped"):
        worker = self.workers[did]
        worker["worker"]["state"] = state
        if state == "stopped":
            worker["dispatch"]["status"] = "failed"
        resource = worker["terminalResource"]
        if released:
            resource.update(ownershipState="released", releaseState="released", retainedReason=None)
        self.containers.pop(resource["terminalHandle"], None)
        worker["observation"] = dict(status="exited", exactWorker=False)


class OrgStop(unittest.TestCase):
    def setUp(self):
        self.priv = new_fixture()
        self.host = Fixture()
        self.team = self.host.team
        self.d = self.host.add("D", "director")
        self.l = self.host.add("L", "leader", "D")
        self.d["priv"] = self.l["priv"] = str(self.priv)
        self.did = "dL"
        self.actor = self.d
        self.info = self.host.workers[self.did]
        for name, replacement in (
            ("verify", lambda row, custody: self.host),
            ("Local", lambda *args: self.host),
            ("cid_for", lambda host, term: host.containers.get(term, "")),
            ("commit", lambda s: None),
        ):
            mock = patch.object(stop, name, replacement)
            mock.start()
            self.addCleanup(mock.stop)

    def begin(self, sub=stop.STOP, *extra):
        args = ["orchestration", sub, "--dispatch", self.did, *extra]
        stop.begin(self.team, self.actor, self.host, sub, self.did, self.info, args)
        self.actor["busy"] = True

    def issue(self, cid=None):
        p = self.actor["stopPlan"]
        b = p["binding"]
        stop.issue(self.team, self.actor, p["sub"], self.did, b["term"], b["resource"],
                   b["instance"], cid or p["cid"])

    def receipt(self, supplement=False, **changes):
        result = dict(dispatchId=self.did, state="stopped", alreadySettled=False,
                      processAction="closed_agent_terminal",mutation=dict(requestId="req",replayed=False))
        result.update(changes)
        path = self.priv / ("release.json" if supplement else "main.out")
        path.write_text(json.dumps(dict(ok=True, _meta=dict(runtimeId=self.host.runtime),result=result)))

    def finish(self, phase):
        stop.finish(self.team, self.actor, phase)

    def test_old_settled_parent_with_transferred_run_never_sent(self):
        self.host.add("X", "leader")
        self.host.add("W3", "worker", "X", creator="dL")
        self.host.exit("dL", state="succeeded")
        for op in (stop.STOP, stop.RELEASE):
            with self.assertRaises(Refused):
                self.begin(op)
        self.assertNotIn("stopPlan", self.d)
        self.assertEqual(self.host.calls, [])

    def test_active_parent_sees_cross_run_through_finished_child(self):
        self.host.add("M", "worker", "L").update(status="lost", manager=None,
            lastCloseout=dict(dispatch="dM", operation="worker-release", release="released"))
        self.host.exit("dM",state="succeeded")
        self.host.add("X", "leader")
        self.host.add("W", "worker", "X", creator="dM")
        self.host.paged = True
        self.begin()
        with self.assertRaises(Refused):
            self.issue()
        stop.end(self.team, self.d)
        self.assertNotIn("stopPlan", self.d)
        self.assertNotIn("busy", self.l)

    def test_lost_leaf_must_be_settled_before_its_supervisor(self):
        w = self.host.add("W", "worker", "L")
        self.host.exit("dW", state="succeeded")
        w.update(status="lost",manager=None)
        for receipt in (None,dict(dispatch="earlier")):
            with patch.dict(w,lastCloseout=receipt),self.assertRaises(Refused):
                self.begin()
        w["lastCloseout"] = dict(dispatch="dW",release="released",operation="release-check")
        self.begin()
        self.issue()

    def test_fixed_team_bottom_up_stop_release(self):
        w = self.host.add("W", "worker", "L")
        with self.assertRaises(Refused):
            self.begin()
        self.actor, self.did, self.info = self.l, "dW", self.host.workers["dW"]
        self.info["worker"]["state"] = "succeeded"
        self.begin(stop.RELEASE)
        self.issue()
        self.receipt(state="released")
        self.finish("receipt")
        self.host.exit(self.did, state="succeeded")
        self.finish("0")
        self.assertNotIn("busy", w)
        self.l.pop("busy")
        w["status"] = "lost"
        self.actor, self.did, self.info = self.d, "dL", self.host.workers["dL"]
        self.begin()
        self.issue()
        self.receipt(helpers=[dict(dispatchId="dW", creatorDispatchId="dL",
                                   outcome="already_finished", state="succeeded")])
        self.finish("receipt")
        self.host.exit("dL",released=False)
        self.l["status"] = "lost"
        self.finish("supplement")
        with self.assertRaises(Refused):
            self.finish("supplement")
        self.receipt(supplement=True,state="released", processAction="none")
        self.host.exit("dL")
        self.finish("0")
        self.assertNotIn("stopPlan", self.d)
        self.assertNotIn("stopFence", self.l)

    def test_other_pending_sibling_does_not_block_leaf(self):
        self.host.add("Z","worker","D")["pending"] = "交接"
        self.begin()
        self.issue()
        self.assertTrue(self.l["stopFence"])

    def test_generation_term_creator_and_appointment_changes(self):
        self.begin()
        for row, field, value in ((self.l, "epoch", "next"), (self.l, "pending", "move"),
                                  (self.l, "busy", True), (self.l, "continuing", True),
                                  (self.d, "inheritedMail", True), (self.l, "manager", "X"),
                                  (self.l["custody"], "generation", 2), (self.d, "epoch", "next"),
                                  (self.info["dispatch"], "creatorDispatchId", "dX"),
                                  (self.info["terminalResource"], "endpointIncarnation", "replacement")):
            with self.subTest(field=field), patch.dict(row, {field:value}), self.assertRaises(Refused):
                self.issue()
        with self.assertRaises(Refused):
            self.issue("replacement")
        self.issue()
        with self.assertRaises(Refused):
            stop.require_free(self.l)
        with self.assertRaises(Refused):
            self.issue()

    def test_unknown_binding_and_bound_inventory(self):
        self.begin()
        self.host.scope = "bound"
        with self.assertRaises(Refused):
            self.issue()
        self.host.scope = "all"
        t = self.host.call("terminal","list")["terminals"][0]
        self.host.extra = [dict(t,handle="term_unknown")]
        with self.assertRaises(Refused):
            self.issue()
        self.host.extra = []
        self.info["worker"]["effects"].append(dict(kind="terminal",id="other",role="tab",action="created"))
        with self.assertRaises(Refused):
            self.issue()

    def test_replayed_or_unexpected_receipt_blocks_followup(self):
        with self.assertRaises(Refused):
            self.begin(stop.STOP,"--retry-request","req")
        self.begin()
        self.issue()
        # Exact shape of the D -> settled L -> W3 regression.
        self.receipt(state="succeeded", alreadySettled=True, processAction="none",
                     helpers=[dict(dispatchId="dW3", creatorDispatchId="dL",
                                   outcome="stopped", state="stopped")])
        with self.assertRaisesRegex(Refused, "意外下级"):
            self.finish("receipt")
        self.receipt(mutation=dict(requestId="req",replayed=True))
        with self.assertRaises(Refused):
            self.finish("receipt")
        self.receipt(helperStopError="unconfirmed")
        with self.assertRaises(Refused):
            self.finish("receipt")

    @patch("org_resources._container", return_value=dict(state="absent"))
    @patch("org_resources._terminal", return_value=dict(state="exited"))
    @patch("worktree_dispatch.docker", return_value="engine")
    def test_lost_receipt_owner_can_only_reconcile_proven_exit(self, docker, terminal, container):
        self.l["recovery"] = dict(engine="engine")
        self.begin()
        self.issue()
        stop.end(self.team, self.d)
        del self.d["busy"]
        with self.assertRaises(Refused):
            self.begin()
        with self.assertRaises(Refused):
            stop.reconcile(self.team,"D")
        self.host.exit("dL")
        self.host.containers["term_L"] = "replacement"
        with self.assertRaises(Refused):
            stop.reconcile(self.team,"D")
        del self.host.containers["term_L"]
        result = stop.reconcile(self.team,"D")
        self.assertTrue(result["exited"])
        self.assertFalse(result["receiptConfirmed"])
        self.assertNotIn("stopFence", self.l)

    def test_late_native_child_requires_owner_review(self):
        self.begin()
        self.issue()
        self.receipt()
        self.host.add("W","worker","L")
        self.host.exit(self.did)
        with self.assertRaises(Refused):
            self.finish("0")
        self.assertTrue(self.l["stopFence"])

    def test_child_setup_skip_requires_explicit_effect_and_verified_result(self):
        setup=dict(kind="setup",action="skip",requested="skip",effective="run",
                   state="not_configured",source="explicit_request")
        self.info["worker"]["startOptions"]=dict(setup="skip")
        self.info["worker"]["effects"].append(setup)
        self.begin()
        with self.assertRaises(Refused):
            self.issue()
        setup["effective"]="skip"
        self.issue()

    def test_reviewed_delivery_must_be_approved_or_returned_before_release(self):
        self.info["worker"]["state"]="succeeded"
        pin=dict(runtime=self.host.runtime,runId="rD",taskId="tL",returned={})
        self.team["reviews"]=[pin]
        with self.assertRaisesRegex(Refused,"审核"):
            self.begin(stop.RELEASE)
        # A local return entry cannot replace the native gate and decision.
        # The complete return path is exercised in test_org_release_review.
        pin["returned"][self.did]="m1"
        with self.assertRaisesRegex(Refused,"审核"):
            self.begin(stop.RELEASE)
        self.assertNotIn("stopPlan", self.d)

    def test_settled_renewal_moves_resource_to_unique_proven_descendant(self):
        w=self.host.add("W","worker","L")
        first=self.host.workers["dW"]
        first["worker"]["state"]="succeeded"
        first["dispatch"]["status"]="completed"
        final=self.host.workers["dT"]=deepcopy(first)
        final["dispatch"].update(id="dT",taskId="tT")
        final["worker"].update(dispatchId="dT",residualResources=[])
        final["worker"]["effects"][0]["action"]="reused"
        final["terminalResource"].update(ownerDispatchId="dT",priorOwnerDispatchIds=["dW"])
        first["terminalResource"]=None
        first["observation"]["status"]="identity_changed"
        w["custody"].update(dispatch="dT",owner="dT",task="tT")
        w["continuedFrom"]=["dW"]
        w.update(status="closed",lastCloseout=dict(dispatch="dT",release="released"))
        self.host.exit("dT",state="succeeded")
        self.begin()
        for rec,key,bad in ((first["dispatch"],"creatorDispatchId","other"),
                (first["dispatch"],"processIncarnation","other"),(first["worker"],"state","active"),
                (final["terminalResource"],"priorOwnerDispatchIds",[]),
                (final["terminalResource"],"releaseState","retained"),
                (final["dispatch"],"creatorDispatchId","other"),(w,"continuedFrom",[]),
                (w,"lastCloseout",{}),(w,"instance","other"),(w,"creator","other"),
                (first["worker"],"effects",[])):
            with self.subTest(key=key),patch.dict(rec,{key:bad}),self.assertRaises(Refused):
                self.issue()
        self.issue()
        prior=self.actor["stopPlan"]["descendants"]
        self.assertEqual(set(prior),{"dW","dT"})
        self.assertEqual({p["owner"] for p in prior.values()},{"dT"})

    def test_continuation_requires_host_lineage_and_original_effects(self):
        first = self.info
        self.did = "dL2"
        self.info = self.host.workers[self.did] = deepcopy(first)
        self.info["dispatch"].update(id=self.did,taskId="tL2")
        self.info["worker"].update(dispatchId=self.did,residualResources=[])
        self.info["worker"]["effects"][0]["action"] = "reused"
        self.info["terminalResource"].update(ownerDispatchId=self.did, priorOwnerDispatchIds=["dL"])
        first["worker"]["state"] = "succeeded"
        first["handedOnTo"] = self.did
        self.l["custody"].update(owner=self.did,dispatch=self.did,task="tL2")
        with self.assertRaises(Refused):
            self.begin()
        self.l["continuedFrom"] = ["dL"]
        self.info["dispatch"]["followUpOf"] = "dL"
        with self.assertRaises(Refused):
            self.begin()
        self.info["dispatch"]["followUpOf"] = None
        self.begin()
        first["worker"]["effects"].append(dict(kind="terminal",role="tab",id="extra",action="created"))
        with self.assertRaises(Refused):
            self.issue()
        first["worker"]["effects"].pop()
        first["terminalResource"] = None  # Orca 1.4.313 transfers the entire row
        self.issue()


if __name__ == "__main__":
    unittest.main()
