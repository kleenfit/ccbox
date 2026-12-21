"""Read-only, versioned help. Render only known labels, never registry data."""
from worktree_host import require


ROLES = {
    "worker": "Worker。只处理获准的业务，无派工、任命或目录委派权。",
    "leader": "Leader。只管理 Worker。派工前核对本人的 Run 和目标树占用，详见 leader。",
    "director": "Director。可在权限内直接派工和任命辖内 Leader，详见 director。",
    "od": "O_Director。可跨项目管理，full 也须逐项核验。先确认授权范围，详见 director。",
}

ME_FIELDS = ("仅解释 orca team me 的会话字段。version 是客户端 CLI 版本，不能据此推断桥版本。"
             "verified 表示是否已取得原生客户端会话的核验证据。字段为空或缺失仅表示相应信息未取得，不猜版本。"
             "不能因 verified 为 false、为空或缺失就判定登录失败、身份无效或职级失效。"
             "verified=true 也不代表可恢复、可续单或有管理权。"
             "职级和直属主管分别看 role 和 manager，操作权限以宿主桥实时核验为准。")

WORKER = """执行者在本人容器操作。先用 orca team me 对照职级、主管、工作树和任务。manager 为空时如实说明没有登记的直属主管。权限不足时停在边界内，联系当前主管或 Owner。
例如要写主仓 runs/，请主管派工时仅额外授予该目录读写。extraMounts 只表示额外挂载记录，职级变化不会卸载目录，不要试写探权。
团队通知、独立任务与旧记录用 orca team inbox --peek 预览。普通消息使用 orca orchestration check --json --full 查收，按原生问题编号 reply。原生接收不代表已读，撤权前的旧信不赋权。获准后可用 orca team send "$SID" "请确认范围" note-01 联系主管，SID 取当前会话清单。普通消息不能续单。"""

NATIVE = """原生 Dispatch 的 DISPATCH 取 orca team me 的当前 dispatch，TASK 取下方 brief 返回的本单 taskId。有编号不代表尚未交付，不明时先找原主管核实。续单后重新核对两者，不能沿用旧号。
orca orchestration brief --dispatch "$DISPATCH" --json
有疑问时用 orca orchestration ask --question "需要附版本号吗？" --json，结束本轮并等回复。
orca orchestration check --peek --json --full 仅预览。本人用 orca orchestration check --json --full 查收。逐批核对地址、处理未读和提问，禁止批量标已读。
仅在本单确实成功、未交付且未读已处理后，按实际结果汇报一次。例如
orca orchestration send --type worker_done --task-id "$TASK" --dispatch-id "$DISPATCH" --outcome succeeded --subject "回归完成" --body "已提交测试和报告" --json"""

VERIFY = 'orca worktree dispatch-verify --worktree "$TREE" --dispatch "$DISPATCH" --json'
GRANTS = '-w "$MAIN/runs" -r "$ASSETS"'
LEADER = f"""仅现任有权主管在本人容器操作。先 orca team me 和 orca worktree list --json。TREE 取同仓可管理且空闲的完整 ID 或实例 selector。manageable 只说明可管理，仍须核对分支与占用，以派发时桥的复核为准，有冲突就停。缺少本人的 Run 时先用 orca orchestration run-create --objective "索引回归" --json。
MAIN 是主仓物理绝对路径，ASSETS 是已获准的素材目录。以下仅额外开放主仓 runs/ 读写和素材只读，目录须已存在，保留嵌套只读保护。
首派前选定流程。普通任务直接用下方 worker-start。需审核放行时先创建源任务，RUN 取本人 Run 的编号。
orca orchestration task-create --run "$RUN" --spec "验证索引更新，报告写入 $MAIN/runs" --json --full
TASK 取源任务号。建立下游依赖前用 orca team review open "$TASK" 开审，GATE 取 reviewId，下游只依赖 GATE。将下方 --spec 及其说明替换为 --task "$TASK" --run "$RUN"。受审任务首派、补做及重试均须保留 --keep-open。
orca orchestration worker-start --agent codex --worktree "$TREE" --keep-open {GRANTS} --spec "验证索引更新，报告写入 $MAIN/runs" --json --full
记下 runId、taskId、dispatchId 分别作为 RUN、TASK、DISPATCH。用原编号复核目标、资源和容器
{VERIFY}
Worker 保持本树权限，不自动继承全部挂载。extraMounts 只反映额外挂载记录，不能据此推断实际权限或试写探测。升降职不会卸载目录，缩权需交接到新容器。
用 orca orchestration check --run "$RUN" --json --full 实际收信。核对 worker_report、提交和测试。受审任务验收通过后用 orca team review approve "$GATE" "$DISPATCH" 放行。
主管选型与原地调整查 orca team guide model。收尾、中断、审批拒绝和撤派查 orca team guide control。普通沟通用 orca team send。仅同届直属主管（含符合条件的固定 Leader）可给本人精准派发且已成功交付的留任 Codex 或 Claude 续单，须核实会话、空闲与审批并按原样重授目录。上例确认已可续单后用
orca team continue --request index-02 --dispatch "$DISPATCH" {GRANTS} --spec "补测空值索引"
换新任务和派发号再核对。无后续时从下往上用 orca orchestration worker-release --dispatch "$DISPATCH" --json 释放，复核 released，保留树。
带上行 Dispatch 的固定 Leader 只能原生下派，不能用 team start。无上行派发的主管可另选独立任职
orca team start --request index-03 --agent codex --worktree "$TREE" --spec "复核更新"
用 orca team list 核对会话 SID 和 job，审查后 orca team accept "$SID"，确认下级已交接且无在途工作后才 orca team close "$SID"。"""

DIRECTOR = """仅有权的 Director 或 O_Director 在本人容器操作。用 orca team me 和 orca team list 确认自己的 SID、主管关系及目标 SID。原生 Coordinator 身份不授予职级。
普通 Director 管理辖内下级，可任命同仓独立的低职级员工，不能接管其他团队或授予同级。仅 Owner 能授予 O_Director。后者还可跨项目管理普通 Director 及以下职级，可显式用 orca full 查受限宿主信息。派工和工作树仍须通过相同权限检查。隔级选型查 orca team guide model。
固定团队由原 Director 将本人直属、已就绪且符合固定链条件的原生 Worker 任为 Leader。EMPLOYEE 为员工会话号，SELF 为本人会话号。
orca team appoint "$EMPLOYEE" leader "$SELF"
员工保留上行 Dispatch，另建下级 Run，原主管不能代收下级信。预计转组或独立晋升时从一开始用独立任职
orca team start --role leader --request lead-01 --agent claude --worktree "$TREE" --spec "带队验证"
TREE 取同仓空闲树的完整 ID 或 selector。两名 Leader 横向通信需各直属 Director 批准同一对会话
orca team link "$A" "$B"
任一直属 Director 可用 orca team unlink "$A" "$B" 撤回授权。通信权不传递。此前已获准投递的信仍可能可读。调岗或撤权后停止旧管理操作，查 orca team me，重新核实授权，勿沿用旧线程。原生归属未解除时先由 Owner 核对交接。"""

WORKTREE = f"""仅有权主管在本人容器操作。orca worktree list --json 查看同仓现有树。按实例、物理路径、分支和占用核对，使用完整 ID 或实例 selector，不用路径或简称。遇到活动写入者等原负责人释放。
独立建树要求 Owner 已配置建树根。MODULES 从清单选实体父树，名称和分支均须未占用。例如
orca worktree create --name "校验器" --branch modules/check --display-name "2.5 校验器" --base-branch main --parent-worktree "$MODULES" --json
Git 基点可选本地分支或已核实的完整提交 ID，与侧栏父节点、任务汇报关系相互独立。顶层用 --no-parent 替换父树参数，省略时可按分组规则路由。建树不启动 Agent。
建树回执的 verified 表示建树结果是否已核验。核对 id、selector、path、branch、head、parentWorktreeId，记录 operation。整理用 orca worktree set --worktree "$TREE" --display-name "索引" 预览，核实后 orca worktree apply --plan "$PLAN" 和 orca worktree verify --plan "$PLAN"。
派工另查 orca team guide leader。已有树用 --worktree "$TREE"，current 用当前树，new-child 随派工新建子树。精准派工后用原回执核对
{VERIFY}"""

RECOVERY = f"""结果不明、超时或返回 75 时保留原请求和编号，禁止重发或改名重试。126 或身份不符时停止操作。只有原会话仍有权时，才在容器按类型核对。
建树用 orca worktree create-verify --operation "$OP" --json，可能继续尚未开始的元数据计划。精准派工用 {VERIFY}。缺少派发号时先查 orca orchestration worker-list --run "$RUN" --full --json。有本届原生请求记录时查 orca orchestration request-show --request "$REQUEST" --full --json。
选型派发用 orca team model start-check，停止或释放用 orca team stop-check "$REQUEST"，投递用 orca team direct-check "$REQUEST"。独立启动用 orca team receipt "$REQUEST"。续单用 orca team continue-check "$REQUEST"。均须沿用原编号，不得凭旧回执恢复控制。
审核回执不明先用 orca team review show "$SOURCE" 核对源任务。开审仍未确认时，orca team review recover "$SOURCE" 在桥能证明原请求未发出或被拒且无副作用时可能继续原请求，创建审核任务。证据不足请 Owner 核对，切勿另建。
仅在桥明确提示复核收信或首次建立 Run 的回执时，由原会话用 orca team mail-check 找回原输出，勿再次消费。如返回 parts，按 1 到 parts 顺序用 orca team mail-check --part N 取各段，逐段解码 base64 后拼接并核对 size 和 sha256。
交付结果不明时核对 job 状态或请原主管核实原生报告，不要重复交付。若 orca team me 被锁定，保留原请求和编号，请原主管或 Owner 核对。
交接、回收未确认或身份异常请 Owner 在 Mac 用 ccbox lead handover "$SID" 核对，回收待核用 ccbox lead stop-check "$MANAGER_SID"，独立启动记录查 ccbox lead requests。异常退出由 Owner 用 ccbox lead recovery 判断能否恢复。恢复为独立 Worker 后重新核对职级、派工和挂载。撤权后不得继续管理。"""

MODEL = """主管用 orca team model list codex 查询本地目录。不能推断账号可用。原生 worker-start 和独立 team start 可选 --model "$MODEL" --effort high。按客户端给值，避免与已有设置重复。需保留原地控制能力的 Codex 在派工时显式加 --model-control session。
直属主管用 orca team model show "$SID" 区分请求、启动和实际轮次。空闲可申请，忙时排队，发出前可取消。请求名唯一。
orca team model set "$SID" --request tune-01 --model "$MODEL" --effort high
orca team model check "$SID" --request tune-01
orca team model cancel "$SID" --request tune-01
已核实当前模型时可只调强度。awaiting_turn 等下一次正常回答，不能自行发起收费调用。confirmed 只证明原客户端新一轮有匹配配置与回答。排队不保证赶在唤醒前。中断不视为回答。拒绝或不明先复核，不能重复施加。
Director 隔级用 orca team model propose "$SID" --request plan-01 --model "$MODEL"。直属主管核实后用 orca team model accept "$SID" --request local-01 --proposal "$PROPOSAL"。每次执行重查管理链。
Claude、Antigravity、Cursor 及未启用通道的 Codex 无受管原地切换。先核实成果、交接、验收并释放，明确选择原树新会话并重授目录。
选型派发回执不明用 orca team model start-check。仅已 failed 且已释放时，原主管用原 Run、Task、原树实例和 --retry-of "$DISPATCH" 改参派发一次。独立任职查 team receipt。"""

CONTROL = """普通通知按会话号走 Orca。orca team send "$SID" "请核对范围" note-01。本人用 orca orchestration check --json --full 收信，按原问题用 orca orchestration reply --id "$QUESTION" --body "已收到" --json。已投递的旧信可能可读。撤权后旧信不授权，普通信不能续单。
需当轮收尾时由原直属主管明确选一种方式。handover 请求协作收尾。interrupt 是原生尽力中断，可能降级普通通知。codex-interrupt 只针对已绑定的 Codex 活跃轮次。immediate 只要求立即投递。均非硬停。
orca team direct "$DISPATCH" --mode handover --request wrap-01 --body "保留成果并说明未完成项"
orca team direct-check wrap-01
员工收到收尾要求且核实工具和文件后，用 orca team acknowledge "$DISPATCH" wrap-01 partial "已保存，仍缺测试"。完整时改为 ready。原生接收不等于已读、执行或交付，部分完成不得报成功。
仅需拒绝本人收到的单次审批时用 orca team deny --dispatch "$DISPATCH" --prompt "$APPROVAL" --reason "请先缩小范围"，按原号 team deny-check 复核。
停止与释放另走 worker-stop 和 worker-release。结果不明先 orca team stop-check 查看，再按原请求号核对。不可代替中断。确需放弃时可用 orca team abandon --dispatch "$DISPATCH" --request leave-01 --reason "任务取消" --keep-resources，原号 team abandon-check 复核。撤派不终止进程、不回收容器或撤销已有挂载。"""

TOPICS = {"worker": WORKER, "leader": LEADER, "director": DIRECTOR,
          "worktree": WORKTREE, "recovery": RECOVERY, "model": MODEL, "control": CONTROL}
USAGE = "orca team guide [" + "|".join(TOPICS) + "]"


def guide(row, topics):
    """Caller holds the registry lock and verified this session and its custody."""
    require(not topics or (len(topics) == 1 and topics[0] in TOPICS), "用法 " + USAGE)
    role = row["role"]
    require(role in ROLES and row["status"] == "active")
    topic = topics[0] if topics else "default"
    if row["native"]:
        require(not row.get("job"))
        task = "native"
        flow = ("上行原生 Dispatch 向原派发主管汇报。续单后重新执行 orca team me，使用新编号。"
                'DISPATCH 取 me 的当前 dispatch。用 orca orchestration brief --dispatch "$DISPATCH" --json 看本单，TASK 取 brief 返回的 taskId。'
                "用 orca orchestration check --json --full 查收。"
                "仅未交付且确已完成时用 worker_done 汇报一次，详见 worker。")
        if role == "leader":
            flow += "下级另建 Run，区分两层收信，先验收和释放下级再向上汇报。"
    elif "job" in row:
        task = "job"
        state = row["job"]["state"]
        require(state in ("working", "submitted", "accepted"))
        flow = f"独立 job（{state}）。"
        if state == "working":
            flow += ('用 orca team progress "进度" 汇报，完成后用 orca team complete "交付说明" 交付一次。'
                     '发给当前直属主管，无主管时保存在任务记录中。')
        else:
            flow += "本单已交付，不再提交。"
    else:
        task = "none"
        flow = "当前无派单。按项目规则处理获准业务，不发送完工回执。"

    lines = [f"本会话为 {ROLES[role]}指南不授予权限。咨询流程时只查询，不执行示例。"]
    frozen = any(row.get(key) for key in ("pending", "mailPending", "busy", "continuing",
                                          "stopFence", "abandonFence"))
    if row.get("modelStarting"):
        lines.append("选型启动结果待核。原主管用 orca team model start-check，禁止重派。")
    if row.get("stopPlan"):
        lines.append("原回收待核，暂停管理涉及该员工、工作树或依赖任务的操作。用 orca team stop-check 复核。")
    if frozen:
        lines.append("当前待交接或操作未决。暂停管理和交付，按 recovery 核对原请求。"
                     "若 orca team me 被锁定，沿用原请求和编号，请原主管或 Owner 核对。")
    elif row.get("inheritedMail"):
        lines.append('仅接收转交的 Run。暂停管理和交付，核实 RUN 为转交编号后用 '
                     'orca orchestration check --run "$RUN" --full --json 收信，'
                     '按问题编号用 orca orchestration reply --id "$QUESTION" --body "答复" --json 回答。'
                     '转交不授予派工、审批或停止权。')
    elif topic == "default":
        lines.extend([flow, "先用 orca team me 核对主管、工作树和任务，变动或恢复后重新核对。"
                      "用 orca team inbox --peek 预览团队通知。普通消息用 orca orchestration check 查收。"])
    lines.append(ME_FIELDS)
    if topic == "default":
        lines.append("按需查询 " + USAGE)
    else:
        lines.append("以下为条件示例，仅在职级、任务与授权均符合时执行。用实际核实的值替换变量和示例请求名。")
        lines.append(TOPICS[topic])
        if topic == "worker" and not frozen and not row.get("inheritedMail"):
            lines.append(NATIVE if task == "native" else flow)
    return dict(role=role, task=task, topic=topic, guide="\n".join(lines))
