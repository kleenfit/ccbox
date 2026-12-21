"""In-memory policy checks. All IDs and paths are synthetic."""
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
import org_policy as policy
sys.path.insert(0,str(Path(__file__).resolve().parent))
import legacy_mail


class OrgPolicy(unittest.TestCase):
    def setUp(self):
        self.state = {"sessions": {}, "version": 0}
        self.sessions = self.state["sessions"]
        self.add("O", "od", root="/公司")
        self.add("D", "director", "O")
        self.add("L", "leader", "D")
        self.add("W", creator="L")

    def add(self, sid, role="worker", creator=None, root="/示例库", **fields):
        row = dict(id=sid, project=root + "/" + sid, common=root + "/.git", agent="codex",
                   role=role, branch="refs/heads/" + sid, worktree="tree-" + sid,
                   terminal="terminal-" + sid, instance="instance-" + sid,
                   cid="container-" + sid, dispatch=None, runtime="local", readonly=[root])
        row.update(fields)
        return policy.register(self.state, row, creator)

    def change(self, actor, sid, role, manager="auto"):
        return policy.change(self.state, actor, sid, role, manager)

    def messages(self, sid, peek=False):
        return [m for m in policy.inbox(self.state, sid, peek) if m["kind"] == "message"]

    def denied(self, operation, *args, **kwargs):
        before = copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            operation(*args, **kwargs)
        self.assertEqual(self.state, before)

    def test_od_creation_weak_edge_and_independent_continuation(self):
        self.assertEqual(self.sessions["D"]["creator"], "O")
        self.assertIsNone(self.sessions["D"]["manager"])
        self.assertEqual(policy.close_plan(self.state, None, "O"), ["O"])
        initial = copy.deepcopy(self.sessions["D"])
        policy.depart(self.state, "O", "closed")
        self.assertEqual(self.sessions["D"], initial)
        self.add("W2", creator="D")
        msg = legacy_mail.send(self.state, "W2", "D", "任务完成")
        received = self.messages("D")
        self.assertEqual([m["id"] for m in received], [msg["id"]])
        self.assertEqual(received[0]["status"], "delivered")
        self.assertEqual(policy.close_plan(self.state, "D", "W2"), ["W2"])

    def test_od_switch_preserves_ordinary_team_and_local_communications(self):
        self.add("O2", "od", root="/另一项目")
        self.add("A", "leader", "O", root="/公司")
        self.add("B", "leader", "O", root="/公司")
        policy.link(self.state, "O", "A", "B", True)
        legacy_mail.send(self.state, "B", "A", "已授权")
        legacy_mail.send(self.state, "O", "W", "原全局权限")
        self.change(None, "O", "director")
        self.assertEqual(self.sessions["O2"]["role"], "od")
        self.assertEqual(self.sessions["A"]["manager"], "O")
        self.assertEqual(self.messages("A")[0]["body"], "已授权")
        legacy_mail.send(self.state, "A", "B", "收到")
        self.assertEqual(self.messages("W"), [])
        self.assertFalse(policy.can_manage(self.state, "O", "W"))
        self.denied(self.add, "X", "director", "O")
        self.add("X", "worker", "O", root="/公司")

    def test_promoted_director_and_its_team_survive_original_leader(self):
        self.add("W2", creator="L")
        before = copy.deepcopy(self.sessions["W"])
        self.change("O", "W", "director")
        self.add("T", "leader", "W")
        self.add("U", creator="T")
        self.denied(policy.close_plan, self.state, "L", "W")
        self.denied(legacy_mail.send, self.state, "L", "W", "旧指令")
        plan = policy.close_plan(self.state, "D", "L")
        self.assertEqual(plan, ["W2", "L"])
        for sid in plan:
            policy.depart(self.state, sid, "closed", "D")
        for field in ("id", "creator", "project", "common", "agent", "terminal", "instance",
                      "branch", "worktree", "cid", "dispatch", "readonly"):
            self.assertEqual(before[field], self.sessions["W"][field], field)
        self.assertIsNone(self.sessions["W"]["manager"])
        self.assertEqual(policy.close_plan(self.state, "W", "T"), ["U", "T"])
        legacy_mail.send(self.state, "U", "W", "直达负责人")

    def test_fenced_close_precedes_promotion(self):
        for sid in policy.close_plan(self.state, "D", "L"):
            self.sessions[sid]["status"] = "closing"
        self.denied(self.change, "O", "W", "director")
        self.denied(legacy_mail.send, self.state, "W", "L", "迟到的回执")
        self.denied(self.add, "X", "worker", "L")
        for sid in ("W", "L"):
            policy.depart(self.state, sid, "closed", "D")
        self.denied(self.add, "W", "director", "O")
        self.denied(self.change, None, "W", "leader")

    def test_carry_team_and_transfer_new_leader(self):
        self.change(None, "L", "director")
        self.assertIsNone(self.sessions["L"]["manager"])
        self.assertEqual(self.sessions["W"]["manager"], "L")
        self.assertFalse(policy.can_manage(self.state, "D", "W"))
        self.change("L", "W", "leader")
        self.assertEqual(self.sessions["W"]["manager"], "L")
        self.add("W2", creator="W")
        self.change("O", "W", "leader", "D")
        self.assertEqual(self.sessions["W"]["manager"], "D")
        self.assertEqual(self.sessions["W"]["creator"], "L")
        self.assertTrue(policy.can_manage(self.state, "D", "W2"))
        self.assertFalse(policy.can_manage(self.state, "L", "W2"))
        self.denied(self.change, "L", "W", "worker")
        self.assertEqual(policy.close_plan(self.state, "O", "L"), ["L"])

    def test_demote_leader_with_subordinates_and_override(self):
        self.add("B", "leader", "D")
        self.change("D", "W", "worker", "B")
        self.assertFalse(policy.can_manage(self.state, "L", "W"))
        self.change("D", "B", "worker", "D")
        for sid in ("W", "B"):
            self.assertEqual(self.sessions[sid]["manager"], "D")
        self.assertEqual(self.sessions["W"]["creator"], "L")
        self.assertEqual(self.sessions["B"]["status"], "active")

    def test_refuse_unresolved_demotion(self):
        self.add("solo", "director", root="/独立")
        self.add("member", "leader", "solo", root="/独立")
        self.denied(self.change, None, "solo", "worker")
        self.assertEqual(self.sessions["member"]["manager"], "solo")

    def test_no_partial_move_if_native_child_blocks_demotion(self):
        self.add("N", creator="L", native=True, dispatch="ctx0")
        self.denied(self.change, "D", "L", "worker", "D")
        self.assertEqual(self.sessions["W"]["manager"], "L")

    def test_native_pending_no_assignment_or_stop(self):
        self.denied(self.add, "N", "director", "O", native=True)
        row = self.add("N", creator="L", native=True, dispatch="ctx1")
        self.change("O", "N", "director")
        self.assertEqual((row["role"], row["manager"], row["dispatch"]), ("worker", "L", "ctx1"))
        self.assertIn("待交接", row["pending"])
        self.assertEqual(self.state["events"][-1]["result"], "pending")
        self.denied(self.add, "X", "worker", "N")
        self.denied(policy.close_plan, self.state, "D", "L")
        policy.depart(self.state, "L", "lost")
        self.assertIsNone(row["manager"])
        self.assertIn("待交接", row["pending"])

    def test_directory_assignment_ignores_sidebar_creator_and_label(self):
        self.add("X", "director", project="/示例库/索引")
        self.add("P", creator="L", project="/示例库/索引/玩法", displayParent="D")
        # Owner can change teams. A closer verified path outranks creation history.
        self.change(None, "P", "leader")
        self.assertEqual(self.sessions["P"]["manager"], "X")
        self.assertEqual(self.sessions["P"]["displayParent"], "D")
        self.assertEqual(self.sessions["P"]["creator"], "L")
        self.add("free")
        self.change(None, "free", "leader")
        self.assertIsNone(self.sessions["free"]["manager"])

    def test_no_self_peer_upward_or_step_up(self):
        self.add("D2", "director")
        for actor, target, role in [
                ("W", "W", "leader"), ("L", "W", "leader"), ("L", "L", "worker"),
                ("W", "L", "worker"), ("D", "D2", "leader"), ("D", "L", "director"),
                ("D", "O", "worker"), ("O", "D", "od"), ("O", "O", "director")]:
            with self.subTest(actor=actor, target=target, role=role):
                self.denied(self.change, actor, target, role)
        self.change("D", "W", "leader")
        self.denied(self.change, "W", "L", "worker")
        self.denied(self.change, "D", "W", "director")
        self.denied(self.add, "X", "worker", "W", root="/无权项目")
        self.denied(self.add, "X", "worker", "L", manager="D")
        self.denied(policy.register, self.state, dict(id="X", common="/示例库/.git",
                                                     creator="W"), "L")

    def test_native_coordinator_does_not_confer_leadership(self):
        self.add("coordinator", native=True, custody={"run": "r", "dispatch": "d",
                                                      "coordinator": "coordinator"})
        self.denied(self.add, "X", "worker", "coordinator")
        self.denied(self.change, "coordinator", "coordinator", "director")
        self.denied(policy.close_plan, self.state, "coordinator", "W")
        self.change(None, "coordinator", "leader")
        self.assertEqual(self.sessions["coordinator"]["role"], "worker")
        self.denied(self.add, "X", "worker", "coordinator")

    def test_same_repository_does_not_authorize_takeover(self):
        self.add("D2", "director")
        self.add("X", creator="D2")
        self.denied(self.change, "D", "X", "leader")
        self.denied(policy.close_plan, self.state, "D", "X")
        self.add("free")
        self.assertFalse(policy.can_manage(self.state, "D", "free"))
        self.change("D", "free", "leader")
        self.assertEqual(self.sessions["free"]["manager"], "D")
        self.assertTrue(policy.can_manage(self.state, "D", "free"))
        self.denied(self.change, "D2", "free", "worker")

    def test_manager_scope_and_cycles(self):
        self.add("other", "director", root="/另一项目")
        self.add("X", "worker", "other", root="/另一项目")
        self.denied(self.change, "D", "X", "leader")
        self.denied(self.change, "D", "W", "worker", "other")
        self.denied(self.change, None, "D", "worker", "L")
        self.denied(self.change, None, "W", "worker", "W")
        self.denied(self.change, "L", "W", "worker", None)
        self.assertFalse(policy.can_manage(self.state, "D", "X"))
        self.denied(policy.close_plan, self.state, "D", "X")
        self.denied(legacy_mail.send, self.state, "D", "X", "无法越权")
        self.sessions["L"]["manager"] = "W"
        self.assertFalse(policy.can_manage(self.state, "L", "W"))
        self.denied(policy.close_plan, self.state, None, "W")

    def test_audit_notice_recipients_delivery_failure_and_dedup(self):
        self.add("B", "leader", "D")
        self.change("D", "W", "worker", "B")
        event = policy.audit(self.state, None)[-1]
        self.assertEqual(event["delivery"], {"L": "queued", "B": "queued", "W": "queued"})
        self.assertEqual(event["before"]["manager"], "L")
        self.assertEqual(event["after"]["manager"], "B")
        self.assertEqual(event["actor"], "D")
        self.change("D", "W", "worker", "B")
        self.assertEqual(policy.audit(self.state, "O")[-1], event)
        for peek in (True, True, False):
            self.assertEqual(sum(m.get("event") == event["id"] for m in
                                 policy.inbox(self.state, "W", peek)), 1)
        self.assertEqual(policy.inbox(self.state, "W"), [])
        policy.depart(self.state, "L", "lost")
        record = next(e for e in policy.audit(self.state, None) if e["id"] == event["id"])
        self.assertEqual(record["delivery"], {"W": "delivered", "B": "queued", "L": "failed"})
        self.denied(policy.audit, self.state, "D")
        self.denied(policy.audit, self.state, "W")
        json.dumps(self.state)


    def test_director_mail_is_not_command_authority(self):
        self.add("D2", "director", root="/素材")
        self.add("L2", "leader", "D2", root="/素材")
        message = legacy_mail.send(self.state, "D", "D2", "请确认接口")
        received = self.messages("D2")[0]
        self.assertEqual(received["id"], message["id"])
        self.assertNotIn("proof", received)
        self.assertNotIn("project", received)
        legacy_mail.send(self.state, "D2", "D", "明天交付", reply=received["id"])
        self.assertEqual(self.messages("D")[0]["body"], "明天交付")
        self.denied(legacy_mail.send, self.state, "D", "L2", "无权限")
        self.denied(self.change, "D", "L2", "worker")
        self.denied(policy.close_plan, self.state, "D", "L2")
        self.denied(legacy_mail.send, self.state, "W", "L", "冒用回复", reply=message["id"])
        audit = json.dumps(policy.audit(self.state, None), ensure_ascii=False)
        self.assertNotIn("明天交付", audit)

    def test_leaders_consent_is_bidirectional_local_and_not_transitive(self):
        self.add("B", "leader", "D")
        self.add("C", "leader", "D")
        self.denied(legacy_mail.send, self.state, "L", "B", "未授权")
        self.denied(policy.link, self.state, "L", "L", "B", True)
        self.denied(policy.link, self.state, "D", "W", "B", True)
        self.denied(policy.link, self.state, "D", "B", "B", True)
        grant = policy.link(self.state, "D", "L", "B", True)
        self.assertTrue(grant["active"])
        event = policy.audit(self.state, None)[-1]
        self.assertEqual(set(event["delivery"]), {"D", "L", "B"})
        self.assertEqual(policy.link(self.state, "D", "B", "L", True), grant)
        self.assertEqual(event, policy.audit(self.state, None)[-1])
        policy.link(self.state, "D", "B", "C", True)
        message = legacy_mail.send(self.state, "L", "B", "请确认")
        legacy_mail.send(self.state, "B", "L", "确认", reply=message["id"])
        self.assertEqual(self.messages("L")[0]["body"], "确认")
        self.denied(legacy_mail.send, self.state, "L", "C", "不可传递")
        self.denied(legacy_mail.send, self.state, "B", "W", "不向对方员工发令")
        self.denied(policy.close_plan, self.state, "B", "W")
        self.denied(self.change, "B", "W", "worker", "B")

    def test_two_directors_consensus_and_unilateral_veto(self):
        self.add("D2", "director", root="/素材")
        self.add("X", "leader", "D2", root="/素材")
        grant = policy.link(self.state, "D", "L", "X", True)
        self.assertEqual(grant, {"active": False, "approvals": ["D"]})
        grant["approvals"].append("D2")
        self.assertFalse(policy.link(self.state, "D", "X", "L", True)["active"])
        self.denied(policy.link, self.state, "O", "X", "L", True)
        self.denied(legacy_mail.send, self.state, "L", "X", "需双方同意")
        self.assertTrue(policy.link(self.state, "D2", "X", "L", True)["active"])
        legacy_mail.send(self.state, "L", "X", "可以来往")
        self.assertEqual(self.messages("X")[0]["body"], "可以来往")
        self.assertFalse(policy.link(self.state, "D", "L", "X", False)["active"])
        self.denied(legacy_mail.send, self.state, "X", "L", "已撤销")
        self.assertFalse(policy.link(self.state, "D2", "X", "L", True)["active"])

    def test_revoke_queued_retry_and_reply_even_after_regrant(self):
        self.add("B", "leader", "D")
        policy.link(self.state, "D", "B", "L", True)
        sent = legacy_mail.send(self.state, "L", "B", "重复请求", request="once")
        replay = legacy_mail.send(self.state, "L", "B", "重复请求", request="once")
        self.assertEqual(sent, replay)
        self.denied(legacy_mail.send, self.state, "L", "B", "篡改正文", request="once")
        self.assertEqual(len(self.messages("B")), 1)
        legacy_mail.send(self.state, "L", "B", "已排队", request="queued")
        self.assertEqual(len(self.messages("B", True)), 1)
        policy.link(self.state, "D", "B", "L", False)
        self.assertEqual(self.messages("B", True), [])
        self.denied(legacy_mail.send, self.state, "B", "L", "沿用线程", reply=sent["id"])
        policy.link(self.state, "D", "B", "L", True)
        self.denied(legacy_mail.send, self.state, "L", "B", "重复请求", request="once")
        self.denied(legacy_mail.send, self.state, "L", "B", "已排队", request="queued")
        self.denied(legacy_mail.send, self.state, "B", "L", "沿用线程", reply=sent["id"])
        self.assertEqual(self.messages("B"), [])
        legacy_mail.send(self.state, "W", "L", "工作继续")
        self.assertEqual(self.messages("L")[0]["body"], "工作继续")

    def test_transfer_out_and_back_rejects_old_commands_and_links(self):
        self.add("B", "leader", "D")
        self.add("D2", "director")
        policy.link(self.state, "D", "B", "L", True)
        old = legacy_mail.send(self.state, "D", "W", "旧管理链")
        legacy_mail.send(self.state, "L", "B", "旧授权")
        self.change("O", "L", "leader", "D2")
        self.assertEqual(self.messages("W"), [])
        self.denied(legacy_mail.send, self.state, "D", "W", "已移交")
        self.assertFalse(policy.can_manage(self.state, "D", "W"))
        self.assertTrue(policy.can_manage(self.state, "D2", "W"))
        self.change("O", "L", "leader", "D")
        self.assertEqual(self.messages("B"), [])
        self.denied(legacy_mail.send, self.state, "L", "B", "要重新授权")
        self.denied(legacy_mail.send, self.state, "W", "D", "旧线程", reply=old["id"])
        legacy_mail.send(self.state, "W", "D", "新交付")

    def test_depart_and_new_session_never_inherit_pair_privilege(self):
        self.add("B", "leader", "D")
        policy.link(self.state, "D", "B", "L", True)
        old = legacy_mail.send(self.state, "L", "B", "旧内容")
        policy.depart(self.state, "L", "lost")
        policy.depart(self.state, "L", "closed")
        self.denied(policy.depart, self.state, "L", "lost")
        new = self.add("new", "leader", "D", project=self.sessions["L"]["project"],
                       terminal=self.sessions["L"]["terminal"])
        self.assertNotEqual(new["epoch"], self.sessions["L"]["epoch"])
        self.assertIsNone(self.sessions["W"]["manager"])
        self.assertEqual(self.messages("B"), [])
        self.denied(legacy_mail.send, self.state, "B", "new", "未授权")
        policy.link(self.state, "D", "B", "new", True)
        self.denied(legacy_mail.send, self.state, "B", "new", "旧线程", reply=old["id"])

    def test_retained_approval_never_follows_changed_principals(self):
        self.add("D2", "director")
        self.add("B", "leader", "D2")
        self.assertFalse(policy.link(self.state, "D", "L", "B", True)["active"])
        self.change(None, "L", "leader", "D2")
        self.change(None, "L", "leader", "D")
        approval = policy.link(self.state, "D2", "L", "B", True)
        self.assertEqual(approval, {"active": False, "approvals": ["D2"]})
        self.denied(legacy_mail.send, self.state, "L", "B", "待原主管重新同意")

    def test_global_thread_revoked_on_switch_even_after_regrant(self):
        old = legacy_mail.send(self.state, "O", "W", "仅全局可达")
        legacy_mail.send(self.state, "W", "O", "已知悉", reply=old["id"])
        self.change(None, "O", "director")
        self.change(None, "O", "od")
        self.assertEqual(self.messages("O"), [])
        self.assertEqual(self.messages("W"), [])
        self.denied(legacy_mail.send, self.state, "W", "O", "复用旧权限", reply=old["id"])

    def test_quota_and_input_validation(self):
        for body in ("   ", "空" * 1400, None):
            self.denied(legacy_mail.send, self.state, "L", "W", body)
        self.denied(legacy_mail.send, self.state, "L", "L", "自发自收")
        self.denied(legacy_mail.send, self.state, "L", "W", "过长请求号", request="x" * 129)
        for i in range(64):
            legacy_mail.send(self.state, "L", "W", str(i))
        self.denied(legacy_mail.send, self.state, "L", "W", "上限")
        self.assertEqual(len(self.messages("W")), 64)
        legacy_mail.send(self.state, "L", "W", "重新开放")


if __name__ == "__main__":
    unittest.main()
