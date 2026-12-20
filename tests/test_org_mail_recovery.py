"""Offline mailbox regressions. Only the private registry and wire files are real."""
import base64
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
import org_cli
import org_handover
import org_mail as mail
import org_state as state
import org_stop
from worktree_host import Refused


class MailRecovery(unittest.TestCase):
    def setUp(self):
        self.home = new_fixture()
        self.priv = self.home / "ccbox-orca.worker"
        self.priv.mkdir(mode=0o700)
        self.context = patch.dict(os.environ, dict(HOME=str(self.home), TMPDIR=str(self.home), PATH="",
                                                   ORCA_TERMINAL_HANDLE="term_W"), clear=True)
        self.context.start()
        self.addCleanup(self.context.stop)
        self.s = state.initial()
        self.w = dict(id="W", role="worker", epoch="appointment", status="active", manager="L", creator="L",
                      managerEpoch="lead",
                      term="term_W", instance="pty:W", priv=str(self.priv), pid=os.getppid(), cid="a"*64,
                      project="工作树 1", common="repo", runtime="rt", tree="tree", native=True,
                      custody=dict(dispatch="ctx", run="upper", task="T", coordinator="term_L", owner="ctx",
                                   endpoint="pty:W", generation=1))
        self.l = dict(id="L", role="leader", epoch="lead", status="active", creator=None, manager=None,
                      common="repo", term="term_L", runtime="rt", native=False, priv=str(self.home),
                      reader=dict(id="upper", generation=1))
        self.l.update(pid=os.getpid(),cid="b"*64)
        for key, value in (("pid", str(os.getpid())), ("team-id","L"), ("cid",self.l["cid"])):
            (self.home / key).write_text(value)
        self.s["sessions"].update(W=self.w, L=self.l)
        for key, value in (("pid", str(os.getppid())), ("team-id","W"), ("cid",self.w["cid"])):
            (self.priv / key).write_text(value)
        self.out = self.priv / "out"
        self.run = None
        self.timeouts = 0
        self.calls = []
        self.info = dict(
            dispatch=dict(id="ctx", runId="upper", taskId="T", assigneeHandle="term_W",
                          processIncarnation="pty:W", status="dispatched", capabilityRevokedAt=None,
                          creatorDispatchId=None, followUpOf=None),
            worker=dict(dispatchId="ctx", state="ready", runtimeEpoch="rt",
                        worktreeId="tree", agentTerminalHandle="term_W"),
            terminalResource=dict(id="res", terminalHandle="term_W", worktreeId="tree", endpointId="rt",
                                  endpointIncarnation="pty:W", ownerDispatchId="ctx", originDispatchId="ctx",
                                  priorOwnerDispatchIds=[], releaseState="retained",
                                  retainedReason="user_requested", ownershipState="owned"),
            observation=dict(status="live", exactWorker=True))
        for module in (org_cli, state):
            auth = patch.object(module, "verify", return_value=self)
            auth.start()
            self.addCleanup(auth.stop)

    def call(self, family, verb, *args):
        self.assertEqual(family,"orchestration")
        self.calls.append(verb)
        if verb=="run-current":
            if self.timeouts:
                self.timeouts -= 1
                raise Refused("run-current timeout")
            return dict(run=self.run)
        if verb=="worker-show":
            return deepcopy(self.info)
        if verb=="check":
            self.assertIn("--peek", args)
            return dict(messages=[], count=0, runId="upper", dispatchId="ctx")
        raise AssertionError(verb)

    def start(self, *args):
        mail.begin(self.s, self.w, self, ["orchestration", *args])
        self.w["busy"] = True
        state.commit(self.s)

    def end(self, data, *, timeout=True, rc=0):
        self.out.write_bytes(data)
        self.timeouts = int(timeout)
        with self.assertRaisesRegex(Refused,"mail-check"):
            org_cli.main("end", str(self.priv), str(rc))
        self.out.write_bytes(b"")  # protocol.sh withholds failed end output
        self.refresh()

    def refresh(self):
        with state.locked() as current:
            self.s = current
            self.w, self.l = current["sessions"]["W"], current["sessions"]["L"]

    def restore(self, *args):
        with redirect_stdout(io.TextIOWrapper(io.BytesIO())) as wire:
            org_cli.main("team", str(self.priv), "mail-check", *args)
            output = wire.buffer.getvalue()
        self.refresh()
        return output

    @staticmethod
    def receipt(**values):
        values.setdefault("mutation",dict(requestId="req",replayed=False))
        return json.dumps(dict(ok=True, _meta=dict(runtimeId="rt"), result=values)).encode()

    def worker(self, **extra):
        data = self.receipt(dispatchId="ctx", runId="upper", messages=[dict(
            id="m", body="PRIVATE_MESSAGE", to_handle="dispatch:ctx", run_id="upper")], **extra)
        self.start("check","--json","--full")
        self.end(data)
        return data

    def leader(self, verb="run-create", *, replay=False):
        self.w.update(role="leader", native=False, custody=None)
        self.start(verb)
        self.run = dict(id="fresh", coordinator_handle="term_W", legacy=0, consumer_generation=1)
        if verb=="run-create":
            result = dict(run=self.run)
        elif verb=="task-create":
            result = dict(task=dict(run_id="fresh",created_by_terminal_handle="term_W",
                                    created_by_process_incarnation="pty:W",created_by_run_generation=1))
        else:
            result = dict(runId="fresh", run=dict(id="fresh",created=True))
        raw = self.receipt(**result, mutation=dict(requestId="req", replayed=replay))
        self.end(raw)
        return raw

    def test_worker_timeout_preserves_original_mail_without_consuming_twice(self):
        raw = self.worker()
        self.assertTrue(self.w["mailPending"])
        self.assertNotIn("reader", self.w)
        self.assertNotIn("PRIVATE_MESSAGE", (state.store()/"registry.json").read_text())
        self.assertEqual(mail._cache(self.w).stat().st_mode & 0o777, 0o600)
        with self.assertRaises(Refused):
            self.start("check")
        with self.assertRaises(Refused):
            org_stop._target(self.s, self.l, org_stop._binding(self.info))
        self.timeouts = 1
        with self.assertRaises(Refused):
            self.restore()
        self.assertEqual(self.restore(), raw)
        self.assertEqual(self.restore(), raw)  # lost local reply is a private reread
        self.assertNotIn("reader", self.w)
        self.assertNotIn("mailPending", self.w)
        self.assertNotIn("check", self.calls)
        self.assertIs(org_stop._target(self.s, self.l, org_stop._binding(self.info)), self.w)
        mail.begin(self.s,self.w,self,["orchestration","send","--type","worker_done",
                                      "--dispatch-id","ctx","--task-id","T"])
        self.assertEqual(self.calls.count("check"), 1)  # non-consuming delivery preflight

    def test_concise_json_without_metadata_still_requires_current_custody(self):
        data = b'{"ok":true,"result":{"messages":[]}}'
        self.start("check","--peek","--json")
        self.end(data)
        with patch.dict(self.info["dispatch"], processIncarnation="other"), self.assertRaises(Refused):
            self.restore()
        self.assertEqual(self.restore(),data)
        self.assertNotIn("reader",self.w)
        self.assertNotIn("receipts",self.w)
        self.start("check","--json","--full")
        self.end(data)
        with self.assertRaises(Refused):
            self.restore()

    def test_text_mode_replays_exact_bytes_until_next_check(self):
        raw = "上行问题 1\n".encode()
        self.start("check")
        self.end(raw)
        self.assertEqual(self.restore(),raw)
        self.start("check")
        self.out.write_bytes(b"second batch")
        org_cli.main("end",str(self.priv),"0")
        self.assertFalse(mail._cache(self.w).exists())
        with self.assertRaises(Refused):
            self.restore()

    def test_failed_or_forged_recovery_cannot_expose_another_batch(self):
        self.worker()
        for change in (dict(term="other"),dict(instance="new"),dict(epoch="new"),dict(role="leader"),
                       dict(cid="replaced"),dict(runtime="other"),dict(pending="move"),
                       dict(custody=dict(self.w["custody"],generation=2)),
                       dict(custody=dict(self.w["custody"],dispatch="other"))):
            with self.subTest(change=change),patch.dict(self.w,change),self.assertRaises(Refused):
                mail.reconcile(self.s,self.w,self)
        with patch.dict(self.info["dispatch"],status="completed"),self.assertRaises(Refused):
            self.restore()
        mail._cache(self.w).write_bytes(b"forged")
        with self.assertRaises(Refused):
            self.restore()

    def test_wrong_mailbox_or_failed_check_never_restored(self):
        self.start("check","--json","--full")
        self.end(self.receipt(runId="foreign",dispatchId="d",messages=[]))
        with self.assertRaises(Refused):
            self.restore()
        self.assertTrue(self.w.get("mailPending"))

    def test_oversize_recovery_requires_ordered_parts_before_unfreezing(self):
        data = b"x" * (mail.WIRE+1)
        self.start("check")
        self.end(data, timeout=False)
        meta = json.loads(self.restore())
        self.assertEqual(meta["parts"],3)
        with self.assertRaises(Refused):
            self.restore("--part","3")
        chunks = []
        for i in ("1","2","3"):
            self.assertTrue(self.w.get("mailPending"))
            wire = self.restore("--part", i)
            self.assertLess(len(wire), mail.WIRE)
            chunks.append(base64.b64decode(json.loads(wire)["base64"]))
        self.assertEqual(hashlib.sha256(b"".join(chunks)).hexdigest(),meta["sha256"])
        self.assertNotIn("mailPending",self.w)

    def test_first_run_timeout_recovers_only_receipted_generation(self):
        data = self.leader()
        for change in (dict(id="changed"),dict(consumer_generation=2),dict(coordinator_handle="term_X")):
            with self.subTest(change=change),patch.dict(self.run,change),self.assertRaises(Refused):
                self.restore()
        self.assertEqual(self.restore(),data)
        self.assertEqual(self.w["reader"],mail.proof(self.w,self.run))
        self.assertEqual(self.restore(),data)
        self.assertEqual(self.w["receipts"]["req"]["method"],"run-create")
        self.assertNotIn("run-create",self.calls)

    def test_first_task_created_by_original_terminal(self):
        self.assertEqual(self.leader("task-create"),self.restore())

    def test_first_worker_created_distinct_run(self):
        self.assertEqual(self.leader("worker-start"),self.restore())

    def test_reused_run_is_not_creation_authority_but_existing_reader_can_start_workers(self):
        self.w.update(role="leader", native=False, custody=None)
        self.start("worker-start")
        self.run = dict(id="fresh", coordinator_handle="term_W", legacy=0, consumer_generation=1)
        reused = self.receipt(runId="fresh", run=dict(id="fresh", created=False))
        self.end(reused, timeout=False)
        with self.assertRaises(Refused):
            self.restore()
        self.assertNotIn("reader", self.w)
        # A separate leader already owns this Run: native worker-start then
        # legitimately reports created=false, with no new reader acquisition.
        other = dict(id="X",role="leader",native=False,term="term_X",epoch="appointment",
                     runtime="rt",instance="pty:X",project="team",priv=str(self.priv))
        self.run["coordinator_handle"] = "term_X"
        other["reader"] = mail.proof(other,self.run)
        mail.begin(self.s,other,self,["orchestration","worker-start","--spec","next"])
        self.assertNotIn("newRun",other)
        self.out.write_bytes(reused)
        mail.finish(self.s,other,0)
        self.assertEqual(other["reader"],mail.proof(other,self.run))

    def test_replayed_creation_cannot_grant_a_reader(self):
        self.leader(replay=True)
        with self.assertRaises(Refused):
            self.restore()
        self.assertNotIn("reader",self.w)

    def test_demotion_between_timeout_and_recovery_is_final(self):
        self.w.update(role="leader",native=False,custody=None)
        self.run = dict(id="down", consumer_generation=1, coordinator_handle="term_W",legacy=0)
        self.w["reader"] = mail.proof(self.w,self.run)
        self.start("check","--run","down")
        self.end(b"private")
        before = dict(role="leader",manager="L")
        self.w.update(role="worker",epoch="revoked")
        mail.changed(self.w,before)
        with self.assertRaises(Refused):
            mail.reconcile(self.s,self.w,self)
        self.assertEqual(self.w["mailPending"],mail.PENDING)


class FixedInbox(unittest.TestCase):
    def setUp(self):
        self.run = dict(id="down",legacy=0,coordinator_handle="L",consumer_generation=1)
        self.row = dict(term="L", role="leader", epoch="e", runtime="rt", instance="pty",
                        custody=dict(dispatch="ctx",run="upper"))
        self.row["reader"] = mail.proof(self.row,self.run)
        self.calls, self.fault = [], None

    def populate(self, count):
        self.items = [dict(id=f"m{i}", run_id="upper", to_handle="dispatch:ctx", type="status",
                          sequence=2*i+1, read=1, body="private") for i in range(count,0,-1)]

    def call(self, family, verb, *args):
        self.calls.append((verb,args))
        self.assertEqual(family, "orchestration")
        if verb == "run-current":
            return dict(run=self.run)
        terminal = args[args.index("--terminal")+1]
        self.assertIn("--full",args)
        if verb == "check":
            self.assertIn("--peek",args)
            self.assertNotIn("--ack",args)
            if terminal == "L":
                return dict(runId="down",count=0,messages=[])
            self.assertEqual(terminal,"dispatch:ctx")
            items = [m for m in self.items if m["read"] == 0]
            if self.fault == "invisibleUnread":
                items = [dict(self.items[-1], read=0)]
            return dict(count=len(items),messages=items)
        self.assertEqual(terminal,"dispatch:ctx")
        self.assertEqual(verb,"inbox")
        size = int(args[args.index("--limit")+1])
        rows = deepcopy(self.items[:size])
        if size > 50:
            if self.fault == "duplicate":
                rows[-1] = rows[0]
            if self.fault == "gap":
                del rows[42]
            if self.fault == "reordered":
                rows[-1],rows[-2] = rows[-2],rows[-1]
            if self.fault == "missingSequence":
                rows[-1].pop("sequence")
            if self.fault == "incomplete":
                return dict(messages=rows,count=len(rows),hasMore=True)
        return dict(messages=rows,count=len(rows))

    def test_49_50_51_and_multiple_windows_fully_read(self):
        for count, limits in ((49,[50]),(50,[50,100]),(51,[50,100]),(103,[50,100,200]),
                              (400,[50,100,200,400,800])):
            with self.subTest(count=count):
                self.populate(count)
                self.calls.clear()
                mail.clear_inbox(self,self.row)
                self.assertEqual([int(a[a.index("--limit")+1]) for v,a in self.calls if v=="inbox"],limits)
                self.assertEqual(org_handover._mail({},self,self.row),[])

    def test_only_last_window_unread_preserved_for_owner_without_body(self):
        self.populate(103)
        self.items[-1]["read"] = 0
        with self.assertRaisesRegex(Refused,"未读"):
            mail.clear_inbox(self,self.row)
        self.assertEqual(org_handover._mail({},self,self.row),
                         [dict(id="m1",type="status",run_id="upper",to_handle="dispatch:ctx")])
        self.assertEqual(self.items[-1]["read"],0)

    def test_disagreeing_unread_duplicate_missing_reordered_and_incomplete(self):
        self.populate(103)
        for fault in ("invisibleUnread","duplicate","gap","reordered","missingSequence","incomplete"):
            self.fault=fault
            for check in (lambda: mail.clear_inbox(self,self.row),
                          lambda: org_handover._mail({},self,self.row)):
                with self.subTest(fault=fault),self.assertRaises(Refused):
                    check()

    def test_saturated_proof_limit_never_certifies_empty(self):
        self.populate(1002)
        self.items[-1]["read"] = 0
        with self.assertRaisesRegex(Refused,"1001"):
            mail.clear_inbox(self,self.row)
        with self.assertRaisesRegex(Refused,"1001"):
            org_handover._mail({},self,self.row)


if __name__=="__main__":
    unittest.main()
