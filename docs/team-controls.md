# 主管操作示例 · Manager examples

## 宿主界面 · Host interface

在宿主终端运行 `ccbox lead`。未保存语言或偏好无效时使用 English，不跟随系统语言。按 `S` 进入设置，按 `L` 选择 English 或简体中文，按 `Enter` 单独保存语言，当前页面立即切换，重开后保留。按 `Esc` 放弃修改。切换语言不改职级、Codex 后台或 JSON。权限编辑与语言分别确认。

Run `ccbox lead` in a host terminal. A missing or invalid preference selects English regardless of system locale. Press `S` for settings, `L` to choose English or 简体中文, then `Enter` to save. The screen changes immediately and remembers your selection next time. `Esc` cancels. Save role edits separately. Language has no effect on assignments, Codex isolation or JSON output.

| 快捷键 · Keys | 简体中文 | English |
| --- | --- | --- |
| ↑ ↓ / ← → | 选择员工或折叠、展开层级 | Select staff or fold and expand a team |
| `Tab` / `o` | `Tab` 预选职级，按小写 `o` 切换 Director 与 OD。OD 可跨项目管理 | `Tab` cycles roles. Press lowercase `o` to toggle Director and OD. OD can manage across projects |
| Enter / Esc | 确认或取消 | Confirm or cancel |
| S / Space / I | 设置页、统一职级、Codex 独立后台 | Settings, shared role, Codex isolation |
| C / H | 只读收尾、正常退出历史 | Read-only closeout and normal exit history |
| X / Enter / Y | 异常会话、核对原实例、确认单次恢复 | Recovery, inspect the selected instance, confirm one recovery |
| R / Q | 刷新并放弃未保存修改、退出 | Refresh and discard edits, quit |

最小尺寸为 48 列、14 行。可用 `ccbox lead --help` 复查。Minimum size is 48 columns by 14 rows. Use `ccbox lead --help` for a reminder.

### 核对会话 · Identifying sessions

员工页和重定向编号清单只列 ccbox 登记的当前受管 Agent。未登记的宿主终端、独立 shell、失联历史不计入人数。空表不查 Orca。有员工时只核对登记句柄、运行时、PTY 实例和工作树。状态未知、疑似断链或正在关闭的员工只读。按 `R` 刷新，`X` 查异常恢复，`C` 看收尾。手动启动的 Worker 可以没有主管。

The staff page and redirected numbered list count only current agents registered with ccbox. They exclude host terminals, standalone shells and past sessions. An empty list makes no Orca calls. For each registered handle, ccbox checks the runtime, PTY instance and worktree. Unknown, disconnected or closing rows are read-only. Press `R` to refresh, `X` for recovery or `C` for closeout. A manual Worker can work independently.

旧命令 `ccbox lead N` 和 `ccbox lead --off N` 只接受 `ccbox lead </dev/null` 重定向清单里的临时编号。不要使用交互树编号。省略编号的 `ccbox lead --off` 按登记逐一撤销管理职级，也包括不在员工页显示的受管 shell。核验失败或仍待交接时会报未完成。用 `ccbox lead list` 核对每一项，先前已完成的撤权仍生效。

For `ccbox lead N` and `ccbox lead --off N`, take N from the redirected `ccbox lead </dev/null` list. Never use the interactive tree numbers. Without a number, `ccbox lead --off` revokes management roles one at a time, including those held by registered shells outside the staff page. If verification fails or a handover is pending, the command reports incomplete revocation. Check `ccbox lead list`. Earlier revocations still apply.

在一个工作区内执行 `cd` 不会切换终端所属的 Orca 工作区。启用桥时，客户端启动和恢复都先核对物理目录。允许树内普通子目录，不跨嵌套检出，不扩大挂载或任命权限。工作树身份未知时先核实再启动。独立 CLI 无需 Orca 终端。若恢复前发现错树，回到提示的原目录，或在目标工作区打开终端，再核对原会话 ID 和配置后使用 `--resume`。桥启动提示只表示正在尝试登记。无须关闭旧会话。旧编号随清单变化，脚本请从 `ccbox lead list` 的登记 JSON 获取完整 SID。

Changing directory with `cd` does not move an Orca terminal. With the bridge enabled, launch and resume check the physical directory. A subdirectory is valid until a nested checkout boundary. Mounts and privileges do not expand. Resolve an unknown workspace before launch. Standalone CLI use needs no Orca terminal. If a worktree mismatch blocks launch, return to the indicated directory or open a terminal in the intended workspace. Verify the original session ID and profile before `--resume`. A starting bridge has not confirmed registration. Leave existing sessions alone. Numbering can change. Use full SIDs from the unchanged `ccbox lead list` JSON for scripts.

### 启动与恢复 · Launch and resume

启用桥、在 Orca 交互终端从 Git 工作树根目录启动时，新容器先等待宿主完成登记。有目录委派还要等授权。登记失败或等候超时，客户端不会执行。先用宿主 `ccbox lead` 核实原终端和派发，再决定是否重试。独立 CLI 和普通子目录不自动登记，要求受管时请回到树根。

With the bridge enabled, an interactive launch at the Git worktree root waits in a new container for host registration and any required mount approval. Failure or timeout prevents the client from running. Check the original terminal and dispatch in `ccbox lead` before retrying. Standalone CLI and ordinary subdirectory launches do not register automatically. Use the root for managed work.

受管 Claude 恢复优先用 `ccbox --resume <UUID>`。同一引擎和实际配置卷上，若已核实的前台客户端正在使用该 ID，请返回提示的原终端。即使原生 ID 尚未写入登记，桥也能用客户端的进程租约核实。两次明确恢复同时启动时，首个通过登记的请求会为该 ID 暂留最多 30 秒。确认运行后以实时租约为准，退出后可正常恢复。

Prefer `ccbox --resume <UUID>` for managed Claude sessions. If a verified foreground client uses that ID on the same engine and profile volume, check the indicated terminal. Its process lease can prove a match before the registry learns the ID. Concurrent explicit resumes reserve only the requested ID for up to 30 seconds during startup. Once verified, the live lease takes over. Normal exit permits a later resume.

交互选择器 `ccbox --resume`、名称、`--continue` 和非受管启动无法提前确定目标。客户端内切换或租约证据不足也可能漏检。请先核对原终端，避免共写历史。标题、项目、职级 SID 和远控状态不能证明重复。ccbox 不读对话正文排重，不自动分叉、关闭或接管。

Check the original terminal before using the interactive `ccbox --resume` picker, a name, `--continue` or an unmanaged client. The target may be unknown until selection. In-client switches or incomplete lease evidence can also leave two writers on shared history. Titles, projects, staff SIDs and Remote Control state cannot establish a match. This check reads no conversation text and never forks, closes or takes over a session.

先用 `orca team me` 和 `orca team list` 核对本人职级、员工完整 SID 及汇报关系。`TREE` 是当前仓库清单返回的已有树完整 ID 或实例 selector。`RUN`、`TASK`、`DISPATCH`、`QUESTION` 和 `APPROVAL` 都取自原生回执。示例按需要选择，不能把不同处理方式串在一起自动执行。以下均为员工容器内命令。宿主专用命令另行标明。

Check your role and the employee's current manager first. Use full session IDs, a verified checkout and the original native IDs. Examples are alternatives. Issue one request at a time and keep the key. Use the same key to check uncertain outcomes.

## 派工与选型 · Starting an employee

```sh
orca team guide model
orca team model list
orca team model list codex
orca orchestration worker-start --agent codex --worktree "$TREE" --keep-open \
  --model "$MODEL" --effort high --model-control session \
  --spec "复核边界条件并报告仍未通过的测试" --json --full
orca worktree dispatch-verify --worktree "$TREE" --dispatch "$DISPATCH" --json
orca team model show "$SID"
```

- `MODEL` 取实际客户端能识别的模型 ID。目录只证明本机能力。由宿主核实实际容器版本和参数，不自动联网列订阅。省略选型沿用原设置。不要重复 profile 中的同类参数。单独调整强度要能确认原模型。不要通过选型改变客户端、服务商、审批、fast 或 persistent。
- 原生 `current` 和 `new-child` 也可选型。目录按需显式加 `-w "$OUTPUT"` 或 `-r "$SOURCE"`。独立任职另用 `orca team start --request audit-01 --agent claude --worktree "$TREE" --model "$CLAUDE_MODEL" --effort high --spec "核对边界"`。有上行派发的固定 Leader 走原生链。
- 预检明确未发出时才可直接更正参数。原生选型派发回执不明用 `orca team model start-check`，已有原请求号可在后面加上它。核对原生 `worker-show`、精确派工回执及交互状态。存活但卡在提示的员工请联系 Owner，不要代按确认。独立任职查 `orca team receipt audit-01`。
- 只对本届本人原派发已失败且已释放、原终端与容器已核实退出的场景使用下例。保留原 Run、Task、Agent 和树，原来新建的子树此时用已有树实例。目录另行重授，原有审核约束继续生效。禁止为换模型故意报失败。

Use a client model ID from a trusted source. Only Codex offers a verified bundled catalog here. A listing cannot prove account access. Omit selection to keep defaults. Use `start-check` for an uncertain selected start and `team receipt` for a separate appointment. Retry a failed and released assignment only once with its original owner, IDs and checkout. Regrant directories explicitly.

```sh
orca orchestration worker-start --agent codex --worktree "$TREE" --keep-open \
  --run "$RUN" --task "$TASK" --retry-of "$DISPATCH" \
  --model "$MODEL" --effort medium --model-control session --json --full
```

## 运行中调整 · In-session control

直属 Leader 管 Worker，Director 可管直属 Worker 和直属 Leader。隔级只提议，由仍在任的直属主管核实接受。只有明确选择 `--model-control session` 且证实原进程和首轮的 Codex 才能原地调整。它使用本容器内私有 Unix 套接字，保留同一客户端。既有普通会话不自动加入。不能叠加独立后台参数或任意启动配置。兼容原生终端身份参数时仍逐项核对宿主来源。

```sh
orca team model set "$SID" --request tune-01 --model "$NEXT_MODEL" --effort high
orca team model check "$SID" --request tune-01
# 只在待发时取消 / Cancel before issue only
orca team model cancel "$SID" --request tune-01
# 仅调整已核实模型的档位 / Effort only, known model
orca team model set "$SID" --request tune-02 --effort medium
# 隔级由 Director 提议 / Director
orca team model propose "$SID" --request plan-01 --model "$NEXT_MODEL"
# PROPOSAL 取提议回执，由直属主管接受和复核 / Direct manager
orca team model accept "$SID" --request local-01 --proposal "$PROPOSAL"
orca team model check "$SID" --request local-01
# Director 查看结果，不读下层 Run / Result only
orca team model proposal "$SID" --request plan-01
```

`requested` 是要求，`launch` 是启动参数，`settings` 是设置回读，`observed` 是可核实的实际轮次。`queued` 在正常观察周期等待安全边界，最多十分钟。中断后仅有 `turn_aborted` 不算回答。可取消待发调整，或等之后正常回答并空闲。`awaiting_turn` 只确认设置，`confirmed` 还需同一会话另一轮匹配的回答。`unknown` 只复核，禁止重发。不会自动发起验证轮次，无法保证抢在唤醒前生效。

Only a Codex session started with the explicit control option supports in-place changes. A Director can propose changes for an indirect report. The direct manager must accept them. Read-back, a verified subsequent answer and provider-side execution are different facts. Wait for a normal turn. An aborted turn does not count. Cancel an unsent change before assigning further work if necessary.

| 客户端 / Client | 启动选型 / Launch | 原地变更 / Live | 原会话续单 / Renewal |
| --- | --- | --- | --- |
| Codex | model, compatible effort | 专属会话 / opt-in | 有条件 / conditional |
| Claude Code | model, compatible effort | 不支持交互式切换 / no TUI control | 有条件 / conditional |
| Antigravity | model, compatible effort | 无已验证通道 / unverified | 原树交接 / handover |
| Cursor | model | 无已验证通道 / unverified | 原树交接 / handover |

## 在途沟通与收尾 · Delivery and interruption

```sh
orca team guide control
orca team send "$SID" "请说明还缺哪些测试" note-01
orca team direct-check note-01
# 收件人按原消息号回复 / Recipient
orca orchestration check --json --full
orca orchestration reply --id "$QUESTION" --body "还缺空输入测试" --json
```

只要能安全定位，普通同事信与直属通知由 Orca 保存正文和投递。也可按原线程用 `orca team reply "$SID" "$QUESTION" "已收到" answer-01`。`team inbox` 继续提供旧信、管理通知和独立任务记录。原收件人可能在撤权后读到先前合法投递的未读信。旧信不授权回复、新发送、新动作或续单。不得继续读已移交的 Run。原生接收、唤醒、收取、本人回复和实际执行是不同的事实。回执不明时用原请求名复核，禁止换号重发。

Use native check and reply for ordinary mail. The original recipient may still see previously delivered mail after revocation. A previous message cannot authorize a new action or carry authority into a different session. Native acceptance does not prove reading or execution.

```sh
orca team direct "$DISPATCH" --mode handover --request wrap-01 \
  --body "保留已落盘成果，核实工具状态，说明未完成项，先别接新任务"
orca team direct-check wrap-01
# 原员工收到收尾请求并核实实际结果后 / Original assignee
orca team acknowledge "$DISPATCH" wrap-01 partial "草稿已保存，仍缺边界测试"
```

| 模式 / Mode | 用途与界限 / Semantics |
| --- | --- |
| `notice` | 原生问题，普通投递。Native question. |
| `immediate` | 要求立即投递，忙时可能拒绝。A busy peer may refuse. |
| `handover` | 保留进程，请本人明确交接。Request a handover. |
| `interrupt` | 一次原生尽力中断。可能只收到普通信，禁止补发。Best effort, possible mail fallback. |
| `codex-interrupt` | 先核对原生投递，再只针对已绑定的 Codex 活跃轮次发中断。Check the original turn for an actual abort. |

最后三种需原员工收件后明确 `partial` 或 `ready`。这是本次交接的业务答复。一般消息不需二次领取。仅中断一轮不保证工具退出，核实文件、工具与未决项后再走原生交付和审核。部分完成不能报成功或放行下游。若回执只证明收到中断要求，继续等待核实，不能自行升级为停止。目标正在管理下层 Run 时用其当前地址，不能保证立即投递或中断的路径会拒绝。

Only an explicit handover or interrupt needs a handover reply. Verify outstanding tools and files independently. A partial result cannot qualify as success. Continue through the original delivery and review process. Never infer an exit or silently stop an employee.

## 续单、拒绝审批与回收 · Renewal, denial and release

```sh
# 已审核成功且符合留用条件，按原样重授全部目录 / Repeat any original grants
orca team continue --request follow-01 --dispatch "$DISPATCH" --spec "补做另一组输入测试"
orca team continue-check follow-01
# 只拒绝本次升级的待审提示 / Deny one outstanding escalation
orca team deny --dispatch "$DISPATCH" --prompt "$APPROVAL" --reason "请先缩小范围"
orca team deny-check "$APPROVAL"
```

同届直属主管可对本人精准派发到已有树、明确留用且已结算的 Codex 或 Claude 续单。复核原 SID、客户端会话、终端、容器、权限、模型、挂载和审核后，明确新增一张任务。按新 Task 和 Dispatch 汇报。审批拒绝仅支持能核实原生升级事件的 Claude 和 Antigravity，拒绝原因可能由原生另投普通信，不再补发，无法代为批准。

Renew only a verified retained assignment on an existing checkout, with the same manager, client and grants. This creates one new task. Use its new IDs. Denial needs one verifiable pending Claude or Antigravity escalation. It grants no approval authority.

```sh
# 仅在真正决定终止时 / Explicit termination
orca orchestration worker-stop --dispatch "$ACTIVE" --json
# 已结算且待释放的留任员工 / Finished and retained
orca orchestration worker-release --dispatch "$RETAINED" --json
# 查询及复核 / Inspect or reconcile only
orca team stop-check
orca team stop-check "$REQUEST"
# 仅满足下文条件时 / First, previously authorized release only
orca team stop-release "$REQUEST"
# 明确撤派且接受保留资源时 / Explicitly leave resources in place
orca team abandon --dispatch "$DISPATCH" --request drop-01 --reason "本轮取消" --keep-resources
orca team abandon-check drop-01
```

派到当前树或已有树前，桥只在目标树核对关联终端。清单不可用或不完整时不发出操作。已证实独立的窗格可以保留。回收前重新核对原生绑定和实例。若提示“未发出”，请按终端编号找使用者核实，必要时等其正常退出，或另选树派工。此次拒绝没有产生新的待复核请求。不要关闭陌生终端。若原请求待复核，按原编号查 `orca team stop-check`，不要重发。

Before a current or existing worktree start, the bridge checks related terminals on the target tree only. An unavailable or incomplete inventory blocks the operation. Verified independent panes can stay open. It checks bindings and instances again before cleanup. If the request was **not sent**, check the terminal handle with its owner, wait for normal exit or choose another tree. No new request needs reconciliation. Leave unfamiliar terminals alone. For a **pending** request, use `orca team stop-check` with its original ID and do not resend.

停止后桥在原请求上有界复核。`receiptConfirmed=false` 表示缺少原回执。证实退出仍保留这一历史事实。已知无关的员工可以继续，关联派发、树、依赖和子链须等待。只有原主管确认停止已有原生回执、此前明确授权留任清理、原释放从未发出且身份与资源仍一致时，才可用 `stop-release` 在锁内首次补发释放。用户另行保留、结果不明、缺证据时不得替代执行。疑难时请 Owner 在宿主用 `ccbox lead stop-check "$MANAGER_SID"`，原生自动释放无停止计划时用 `ccbox lead release-check "$SID"`。

撤派会撤销原派发能力。进程和既有挂载仍可能存活。待本人退出并确认原生释放后才核对复用条件。手动 Worker、同目录其他终端和服务均须单独保护。换主管、换客户端或缺少原地能力时先在原任务核验、交接、审核并自下而上释放。Owner 可在宿主用 `ccbox lead handover "$SID"` 复核。原树重新派工是新会话，目录必须重授。恢复也不重放旧任命、审批覆盖或任意配置。

Check the original request after a timeout. A verified exit cannot recreate a missing receipt. Use `stop-release` only for a previously authorized first release following an acknowledged stop. Abandonment can leave live tools and mounts. Preserve the checkout and check actual resource ownership before reuse. For a change of manager or client, settle the old chain from the leaves, then start a new session on the same checkout with fresh grants.

`orca full` 仅为明确授予 O_Director 的受限入口。可查版本、帮助、状态和指定仓库元数据。派工、工作树等别名与普通入口走同一套权限，不再透传任意宿主命令。没有管理关系的手动 Worker 仍独立，不因共享目录而被接管。

The explicit O_Director interface permits a limited set of host metadata queries. Managed aliases use the same authorization gates. It cannot inject terminal input, bypass approval or control unrelated manual employees.
