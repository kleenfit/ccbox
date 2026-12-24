"""Presentation only. Keep the language outside the registry and machine responses."""
import json
import os
import re
import stat

from worktree_host import Refused, read, save


# Only a complete image ID and host SID may appear in a copyable command.
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
IMAGE_COMMAND = re.compile(r"CCBOX_IMAGE=(" + IMAGE_ID.pattern + r") ccbox lead recover ([0-9a-f]{32})"
                           r"(?: --codex-isolation (on|off))?")
IMAGE_REASON = "请核对原镜像和配置卷，确认兼容后仅为本次恢复指定原镜像"
IMAGE_ERRORS = ("恢复镜像与原记录不一致", "恢复镜像未核实")


def preference(*, write=None):
    import org_state as db
    try:
        with db.read_window() if write is None else db.locked():
            root = db.store()
            if root is None:
                return "en"
            path = root / "lead-language.json"
            try:
                info = path.lstat()
            except FileNotFoundError:
                if write is None:
                    return "en"
            else:
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_mode & 0o022 or info.st_nlink != 1):
                    raise Refused()
            if write is None:
                return "zh-CN" if json.loads(read(path, 64).decode()) == "zh-CN" else "en"
            if write not in ("en", "zh-CN"):
                raise ValueError()
            save(path, write)
            return write
    except (Refused, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if write is None:
            return "en"
        raise ValueError("语言未保存，请核对宿主配置权限") from exc


def help_text():
    if preference() == "zh-CN":
        return """ccbox lead  宿主管理
↑↓ 选择员工，←→ 折叠或展开，Tab 选择职级，按小写 o 切换 Director / OD。
S 设置，L 选择 English / 简体中文，Enter 保存，Esc 取消。默认 English。
空格切换统一职级，I 切换 Codex 独立后台。OD 可跨项目管理，降级不撤回已发操作。
C 只读收尾，H 正常退出，X 异常会话，R 刷新，Q 退出。
只列 ccbox 登记的受管员工。状态未知时只读。cd 不会切换 Orca 工作区。
ccbox lead list  受管登记 JSON。任命用 ccbox lead appoint SID ROLE。
编号仅取自 ccbox lead </dev/null，不能使用交互树编号。
ccbox lead N / ccbox lead --off [N]。省略 N 撤销所有管理职级，包括受管 shell。"""
    return """ccbox lead  Host controls
Up/down select, left/right fold, Tab cycles roles, press o to switch Director / OD.
S settings, L selects English / 简体中文, Enter saves, Esc cancels. Default English.
Space toggles shared roles. I toggles Codex isolation. OD can manage across projects.
Demotion cannot undo issued actions. C closeout (read-only), H exit history,
X recovery, R refresh, Q quit.
Registered ccbox agents only. Unknown rows are read-only. cd does not switch Orca workspaces.
ccbox lead list  Registry JSON. Assign a role with ccbox lead appoint SID ROLE.
Use numbers from ccbox lead </dev/null only. Never use interactive tree numbers.
ccbox lead N / ccbox lead --off [N]. Omit N to revoke all roles, including managed shells."""


# Translate host-owned status and reason fields only, never paths, names or IDs.
_MESSAGES = {
    "没有这个员工编号，请刷新": "No such staff number. Refresh first",
    "员工身份未核实，不能修改职级": "Staff identity unverified. Role unchanged",
    "已回收": "Closed", "已交接": "Handed off", "已续接": "Resumed", "续接未确认": "Unverified",
    "已处理或冻结": "Frozen", "身份不明": "Unknown ID", "任务已终止": "Terminated",
    "已交付": "Submitted", "正常退出": "Normal exit", "已停止": "Stopped",
    "仍在运行": "Running", "容器仍在": "Container up", "原生待核": "Check Orca",
    "指令未决": "Pending", "正在结算": "Settling", "需重新授权": "New grant",
    "正在重连": "Connecting", "退出未明": "Check exit", "仅手工核实": "Manual",
    "选型未核实": "Check model", "需人工核实": "Manual", "缺少证据": "Unverified",
    "镜像不符": "Wrong image", "镜像未核实": "Check image",
    "恢复镜像与原记录不一致": "Recovery image differs from the original",
    "恢复镜像未核实": "Recovery image unverified",
    IMAGE_REASON: "Check image and volume compatibility. Use the original image for this recovery only",
    "异常退出": "Interrupted", "待核实": "Unverified", "未知": "Unknown",
    "已主动关闭或已结清": "Already closed or settled",
    "已由 Owner 确认新会话交接": "Owner confirmed the handover",
    "原会话已按 ID 续接": "Resumed by original session ID",
    "请核实新容器、原生会话和放行回执": "Check the new container, session and receipt",
    "先核实关闭或恢复回执": "Verify the close or recovery receipt first",
    "缺少本版宿主容器记录，宿主会话请在原宿主核验": "No matching container record. Check on the original host",
    "保留交付和终止记录": "Keep the delivery and termination records",
    "不能恢复已提交或已验收的任务": "Cannot resume submitted or accepted work",
    "保留历史，不重新启动": "Keep history. Do not restart",
    "返回原 Orca 标签页，不能重复启动": "Return to the original Orca tab. Do not start again",
    "原终端仍在线，桥失联，请回原标签页": "Terminal live, bridge lost. Return to the original tab",
    "派发归属未解除，请原协调者复核任务、停止和回收": "Still assigned. Ask the original coordinator to check task, stop and release",
    "先核实旧操作": "Check the earlier action first",
    "等待原桥确认退出后刷新": "Refresh after the original bridge confirms exit",
    "已有重连占用": "A reconnect is already in progress",
    "原 PTY 已退出，仅将本终端接回原容器，不重启或重新任命": "Reattach only to the original container. No restart or role change",
    "缺少原容器退出回执，请人工核实": "Verify the missing container exit receipt",
    "缺少客户端写锁和历史证明，请核实原 ID 和配置卷": "Check the ID and volume. Writer lock or history unverified",
    "保留原回执。未确认变更后的轮次，请核实或按原树交接": "Model turn unverified. Keep receipt and check or hand over on the original tree",
    "特殊参数或自定义配置不能自动重建": "Custom flags or settings require manual recovery",
    "未核实原生会话 ID 或版本，不能按目录猜测": "Session ID or version unverified. Do not guess from a path",
    "按原 ID 新开 Worker，重新核实历史和写锁，不继承任命、任务或审批豁免": "New Worker with the same ID. Recheck history and lock. No inherited grants",
    "已放行原 ID 的续接请求，请用 lead list 核实 verified 与新会话号": "Resume requested. Check verified and the new SID in lead list",
    "原上级下线，原生派发待交接": "Manager offline. Native dispatch needs handover",
    "待交接，原关系不授予控制权": "Handover pending. Previous authority does not apply",
    "启动请求未结，请核对原请求，不重派": "Check pending start. Do not dispatch again",
    "审核未结，交付不等于验收": "Review pending. Delivery alone is not acceptance",
    "存在在途、冻结或邮箱交接，禁止重复发起": "Action pending, frozen or transferring mail. Do not repeat",
    "独立任务进行中": "Independent task in progress",
    "已交付，待在职验收或离线后由 Owner 明确终止": "Submitted. Accept while active or have Owner explicitly end after loss",
    "独立任务状态不明": "Independent task status unknown",
    "user_kept，用户保留，禁止回收": "user_kept. Do not release",
    "原生显示已释放，原回执和实际退出待核实": "Orca reports release. Verify original receipt and exit",
    "无原请求时仅复核已释放的员工，证据齐全后记账，不发送释放": "Verify observed release only. No release request is sent",
    "派发未结，员工在线身份未知": "Dispatch pending. Live identity unknown",
    "撤派记录缺失，请核对原生请求和原终端，禁止推断已释放": "Abandon record missing. Check original request and terminal",
    "已交付未释放，保留留任或续单选择，禁止用 worker-stop 探测": "Delivered, not released. Keep or continue. Never probe with worker-stop",
    "派发已结算未释放，保留留任或续单选择，禁止用 worker-stop 探测": "Settled, not released. Never probe with worker-stop",
    "确认无需留任或续单后，由本届直属主管重新核验": "Current manager must recheck after ruling out retention or continuation",
    "旧桥或旧版本恢复依赖，保留原检出、镜像与卷，不能跨版本接管": "Old version. Keep checkout, image and volume. No takeover",
    "在职登记与桥接活性未能同时核实，可能已断链": "Registration and live bridge do not match. Check for a disconnect",
    "直属主管失联或待交接，请从原主管 SID 核对完整链": "Manager lost or transferring. Check chain by original manager SID",
    "关闭未确认": "Close unconfirmed", "登记失联，不代表员工或容器退出": "Registration lost. Worker and container exit unverified",
    "仅复核这一笔原请求，可解除对应冻结": "Recheck only the original request to clear its freeze",
    "邮箱接任只转收信权，不转员工或停止权": "Mailbox transfer grants reading only",
    "续单需由在职原主管按原请求 continue-check，禁止重派": "Original manager must use continue-check. Do not redispatch",
    "当前主管未知，禁止接管": "Manager unknown. No takeover",
    "Owner 可先核实同仓空闲接任者、读者和代数，再评估 transfer-mail": "Owner must verify successor, reader and generation before transfer-mail",
    "关联派发只列登记，请按此 SID 核验原生状态": "Registry only. Check native state by SID",
    "最新任务、审核、任期、终端或跨 Run 派发范围未知，禁止停止或释放": "Task, review, term, terminal or dispatch uncertain. Do not stop or release",
    "有正常退出记录，当前容器、原终端或桥状态仍待核实": "Normal exit recorded. Verify container, terminal and bridge",
    "桥、原终端、容器或工作树未同时核实，保留在职登记": "Bridge, terminal, container or tree unverified. Keep registration",
    "独立登记或原退出证据未通过复核，保留会话": "Original registration or exit unverified. Keep session",
    "确认无需恢复后仅结清旧登记": "Settle only the old record if no recovery is needed",
    "复核原写入者，实际操作重新检查": "Verify original writer again at execution",
    "只交接文件时由 Owner 核查新独立 Worker 和 handoff 条件": "Owner must verify the new independent Worker before file handoff",
    "恢复条件未知，请核对 recovery --all": "Recovery unknown. Check recovery --all",
    "无宿主登记，现场状态未知": "Registry absent. Live state unknown",
    "有未结审核或启动请求缺少主管登记": "Pending review or start has no manager record",
    "登记范围过大，仅展开 256 条，其余未知，请用完整 SID 单独复核": "Only 256 records shown. Check others by full SID",
    "派发分页或运行时已变化，原生状态未知": "Dispatch pages or runtime changed. Native state unknown",
    "仅查宿主登记，未登记的资源和工作区活动未知": "Registry only. Unregistered resources and workspaces unknown",
    "原登记与桥接双管道句柄相符": "Both bridge pipes match",
    "PTY 实例变化，禁止据此停止": "PTY changed. Do not stop",
    "原 PTY 可写": "Original PTY writable", "原 PTY 不可写且状态为 exited": "Original PTY exited and not writable",
    "连接异常，未证实退出": "Disconnected. Exit unconfirmed",
    "原引擎、完整容器 ID、标签、镜像与启动时间一致": "Engine, ID, labels, image and start time match",
    "原引擎含停止容器的清单未见原完整 ID": "Original ID absent including stopped containers",
    "同路径 ccbox serve 独立保留，不推断其他服务归属": "Keep separate ccbox serve instances",
    "Orca 工作树监听候选，未核实会话归属、转发或共享，禁止触碰": "Listener ownership unknown. Do not touch",
    "仍有工作区活动或打开的页面，保留工作区": "Keep workspace. Active items or pages remain",
    "仅余 Agent 记录或原终端状态未核实": "Agent records only or terminal unverified",
    "活动已结束，休眠未核实": "Activity ended. Sleep unverified",
    "工作树实例、分支或本地运行时未核实": "Tree, branch or runtime unverified",
    "只登记了 shell": "Shell only", "原执行容器已停止或消失，不代表交付或释放": "Container stopped or absent. Delivery and release unverified",
    "原容器及终端类型匹配，不代表模型正在执行任务": "Container and client match. Task activity unknown",
    "登记、路径、运行时或查询时限未核实": "Registry, path or runtime unverified or timed out",
    "限时内未核实": "Timed out", "查询失败、权限不足或证据不全": "Query failed, denied or incomplete",
    "语言未保存，请核对宿主配置权限": "Language not saved. Check config permissions",
    "管理变更进行中，请核对原操作": "Change in progress. Check the original action",
    "管理关系已变更，请刷新": "Reporting line changed. Refresh",
    "核验失败，请刷新": "Verification failed. Refresh",
    "登记已变化，请重新查看": "Registry changed. Refresh",
    "查看超时，范围未知，请按单个 SID 复核": "Timed out. Check one SID at a time",
    "登记不可读、权限不足或查询超时": "Registry unreadable, denied or timed out",
    "会话身份重复，无法安全选择": "Duplicate session ID. Cannot select safely",
    "管理关系成环，未显示不可靠的清单": "Reporting cycle. Cannot show a reliable list",
    "无法核实异常会话编号": "Unverified recovery session ID",
    "交互式职级管理需要终端": "Interactive management needs a terminal",
    "已保存。职级仅用于之后的手动启动，Codex 后台设置用于新启动及恢复": "Saved. Manual roles and new or resumed Codex only",
    "任命已更新": "Appointment updated",
    "身份或元数据不明确": "Identity or metadata unclear",
    "无权管理该会话": "No authority over this session",
    "会话不在职或身份不明": "Inactive session or unknown identity",
    "会话已结束、版本不同或身份不符": "Session ended, version or identity mismatch",
    "工作树身份已变": "Worktree identity changed",
    "原生归属发生变化，待交接": "Native ownership changed. Handover needed",
    "本地终端与启动记录不符": "Local terminal differs from launch record",
    "下属尚未交接": "Hand over employees first",
    "请先明确下属的新上级，再降级": "Select a new manager before demotion",
    "此会话有指令在执行，请待原回执确认": "Wait for the original action receipt",
    "原主管指令仍在执行": "Original manager has an action in progress",
    "工作树已被其他容器占用": "Worktree in use by another container",
    "目标已占用": "Target in use",
    "无法核实原始实例": "Original instance unverified",
    "无法核实宿主、会话或操作结果": "Host, session or outcome unverified",
}


def message(value, language):
    text = str(value)
    if text == "镜像未核实，" + IMAGE_REASON:
        return text if language == "zh-CN" else "Image unverified. " + _MESSAGES[IMAGE_REASON]
    if text.startswith(IMAGE_ERRORS):
        issue, _, rest = text.partition("。")
        reason, _, command = rest.partition("。")
        if (issue in IMAGE_ERRORS and reason == IMAGE_REASON
                and (IMAGE_COMMAND.fullmatch(command) or IMAGE_ID.fullmatch(command))):
            return text if language == "zh-CN" else f"{_MESSAGES[issue]}. {_MESSAGES[reason]}. {command}"
        if text not in IMAGE_ERRORS:
            return ("请核对镜像  " if language == "zh-CN" else "Check image  ") + "ccbox lead recovery --all"
    if text.startswith("Terminal ") and "\n终端 " in text:
        return text.split("\n", 1)[int(language == "zh-CN")]
    if language == "zh-CN" or text.isascii():
        return text
    if text in _MESSAGES:
        return _MESSAGES[text]
    suffix = "，范围未知，请保留原对象，使用完整 SID 单独复核"
    if text.endswith(suffix):
        return message(text[:-len(suffix)], language) + ". Keep original. Check by full SID"
    for prefix, english in (("额外挂载尚未重新授予 ", "Mounts need new grants "),
                            ("原生创建链尚未核实退出，保留主管，先复核 ", "Keep manager. First check "),
                            ("已撤派，原进程和挂载可能仍在，原主管 team abandon-check ", "Process may remain. Manager team abandon-check "),
                            ("撤派结果未知，不得再发，原主管 team abandon-check ", "Do not repeat. Manager team abandon-check ")):
        if text.startswith(prefix):
            return english + text[len(prefix):]
    if text.endswith(" 有未知项"):
        return text[:-5] + " has unknowns"
    if text.startswith("resolve "):
        return text.split("，")[0] + " (record only)"
    pending = re.fullmatch(r"待交接至 (\w+)，直属 (.+)，原生派发未解绑", text)
    if pending:
        return "Still assigned. Requested " + pending[1] + " under " + (
            "independent" if pending[2] == "独立" else pending[2])
    for key, label in (("宿主桥", "Bridge"), ("终端实例", "Terminal"), ("容器", "Container"),
                       ("独立服务", "Service"), ("监听端口", "Listener"), ("工作区", "Workspace"), ("Agent", "Agent")):
        if text in (key + "未知", key + "前后不一致"):
            return label + (" unknown" if text.endswith("未知") else " changed")
    action = re.search(r"(?:ccbox lead|orca team|orca orchestration) [a-z-]+ [\w -]+$", text)
    if action:
        return "Blocked. Verify first: " + action[0]
    return "Unverified. Check the original record by SID"
