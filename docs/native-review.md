# 原生能力与权限核对

## 开发顺序

1. 从实际操作和参数看副作用。先核对当前 Orca 原生命令、回执、无副作用拒绝和超时表现。优先用原生接口。先尝试缩小目标、约束参数、核对归属与结果，必要时才补本地行为。
2. 用宿主记录辨认当前职级、任命及授权关系。按操作核实项目、工作树、运行时、终端、会话、Run、消费代数、Task、Dispatch、容器、状态和留用策略。区分指挥权、通信关系和 Owner 明示的特权。相同职级、目录、名称、旧关系或端口均不能代替授权。
3. 从 shim、原生转发、team、工作树、显式 OD full、程序调用和恢复路径核对相同策略。先处理别名、隐式目标、重放、跨运行时和组合选项。命令已知不意味着新增参数或能力获准。未知权限拒绝，其他已验证操作保持可用。
4. 只读、收取或确认、普通通信、唤醒、中断、开单与续单、交付与审核、树管理、停单、释放、撤派、拒绝、批准、宿主操作分别判断。在宿主锁内执行前再次验证，只调用一次对应操作。保留原生关键回执和失败原因。结果未知时只查原请求。不要转走另一通道、盲目重发或主动清理关联不明的资源。
5. 原生业务结果由 Orca 维护，隔离、Git 保护、职级、目录授权与撤权、必要的请求关联和补偿证据由 ccbox 维护。普通通信交给原生正文、check 和 reply。已合法投递即视为可能知悉，撤权不追删旧信。新发送、回复和执行检查当前权限。禁止让旧信进入别的派发、隐式开启新任务或仅凭已收取认定已执行。

## 代码评审记录

每次评审都写出下列五项的结论。无例外时也要说明核对了哪些入口。

- 能否原生直用，是否仍有多余封装或限制。写明版本、客户端、真实目标和副作用。
- 不同入口是否一致。列出成功、越权、撤权、未知选项、晚到或重复请求，以及拒绝后合法收尾的用例。
- 权威结果在哪里。列出新增持久字段的必要性、查看者、保存期和清理条件，避免复制正文与密钥。
- 如需例外，给出原生反例、最小范围、为何轻量办法不足、退出条件和测试。单个异常不得拖住无关任务。
- 如何识别升级差异、复验并退役补缺逻辑。迁移期间只走一条发送路径，旧记录保持可复核，说明撤回变更的界限。

## 1.4.313 受管能力对照

表中“各端”指经桥启动的 Claude Code、Codex、Antigravity 与 Cursor。原生命令都由宿主在已核实的本地运行时执行。表中样例是验收入口，不承诺登录账号具有特定模型权限。

| 操作与可用对象 | 原生行为与桥入口 | 授权与处理方式 | 反例、复验及可退役条件 |
| --- | --- | --- | --- |
| 各端查询、消费 | `run-current`、`check --peek`、`check`、`--all`、`inbox` | 第一个查归属，预览不消费。实际收取用当前终端或本届 Run。完整页和消费代数由宿主检查。原生 inbox 仅在授权目标内取读标记 | `test_org_mail_recovery` 覆盖满页、漏行及换届。上游给出完整页及不可重放消费回执后可简化补核 |
| 各端普通正文、提问及回复 | `team send SID BODY KEY` → 原生 question。原生 `check`、`reply`，可用 `team reply SID MSG BODY KEY`。默认上行仍用 `ask`、`send` | 通信关系和实际终端实例同时成立。优先本人 Run，其次当前派发，再选未绑定的原终端。原函仅存在原生邮箱。历史信件不转投。明确 transfer-mail 只授接任者该邮箱及受限回答权 | 独立原生场景 authorized、原生场景 direct、`test_org_direct`。撤权不保证原收件人看不到旧信，旧信不能授予新权限。旧信收完并备份核实后才可退役兼容读取 |
| 各端通知、唤醒和在途收尾 | `team direct` → `send --type question`，模式可选 `notice`、`immediate`、`handover`、`interrupt`。专属 Codex 还可选 `codex-interrupt` | 直属当前派发。忙时立即送达被拒不补发。原生中断可能只投普通信。父员工已有下级 Run 时用可核实的本人邮箱。只有明确交接才要求 `team acknowledge`，不代员工完成或停单 | 独立原生场景 delivery、原生场景 late、`direct`。迟到 status 能开新任务，故禁任意地址。上游支持绑定原派发且拒绝追单的原子控制后，重新评估 question 与私有轮次中断 |
| 各端派工、工作树与会话 | 原生 `worker-start`、`worktree create/set`，另有独立 `team start` | 主管按项目和实例授权。禁止代输、setup、跨机器和随意路径。派工时逐条显式授权实际可用目录。独立入口仅新建受管会话 | `test_org_host`、工作树及挂载回归。原生能验证启动器、完整挂载、Git 双向指针后才可替换这些检查 |
| 更新后的启动与派工 | 宿主 `ccbox update`，原生 `worker-start` 和独立 `team start` | 当前镜像的手动交互启动和已核实的派工无需逐卷确认，均不生成确认凭据。派工核实目标卷身份，受管恢复另核原镜像与原卷 | `test_image_update`、`test_image_dispatch`。同名卷可能已换，启动脚本也可能固定旧 ID。原生能在放行时核实实际镜像与卷实例后再简化 |
| 选择与接续 | 原生启动参数、`team model`、`team continue` | 直属主管按 SID 操作。隔级只能提议。Codex 私有会话控制另核后台与真实下一轮。留任精准派发的 Codex 和 Claude 可按原会话证据接续 | `test_org_models`、`test_org_continue`、独立原生场景 renew。仅识别客户端名称不够。原生有按轮控制和同一会话可证实的安全续单后可缩减本地控制 |
| 各端交付、审核、退回 | `worker_done`、`team review` 经原生任务和依赖 | 直属主管对照源任务、最新派发、员工交付和当前审核。只有正常完整交付才准批准。退回保留原派发记录 | `test_org_release_review`、独立原生场景 review。原生能证明原交付、任期和单次审核关联后再精简本地凭据 |
| 各端停止和释放 | `worker-stop`、`worker-release`，原请求用 `team stop-check` | 直属逐级执行，核实原终端、完整容器、相关树、子链和留用。单笔冻结。只读复核不重复发，明确已授权而尚未发的附加释放才可单独补齐 | `test_org_stop_scope`、独立原生场景 stop。当原生提供完整子链和实际退出证明，可替换多视图比对 |
| 主管失联后核实自动释放 | 仅宿主 Owner 用 `ccbox lead closeout "$WORKER_SID"` 查看，再用 `ccbox lead release-check "$WORKER_SID"` 结清 | 限无原请求、已成功交付且资源已释放的直属原生 Worker。仅登记该员工的结果，不补发、不转管、不代验收 | `test_org_orphan_release`、`test_org_release_check`。原生能提供关联原任期、交付、释放和实际退出的一致证据后，可精简双重复核 |
| 限定拒绝 | 原生 `deny` 与 `team deny` 同一入口。仅能识别原生升级提示的 Claude 和 Antigravity | 本届直属待审事件、派发、审批号和原因。仅拒绝一次。缩略输出不作凭证，核对原请求与关闭事件。禁止 approve 与批量操作 | `test_org_approval`、独立原生场景 approval。完整关联回执可替换双证据补核。真实原生提示由合成 Antigravity 产生 |
| 各端撤派 | 原生 `worker-abandon` 与 `team abandon` 同一入口 | 直属主管显式接受资源保留。未决即冻结原派发。原生撤权不会终止进程。原会话退出后 `abandon-check` 复核原生释放 | `test_org_abandon`、独立原生场景 abandon。上游同步撤销所有相关能力且可证实资源终态后，可缩小本地冻结 |
| 显式 OD | `full` 仅直达版本、帮助、status、repo list 和按完整 ID 的 repo show。其余受管别名复用原路径 | 限 Owner 明授的在职 OD。跨项目管理仍按职级。未审命令、主机选项、任意终端及新增权限拒绝。原生管理员操作交给 Owner | `test_org_guide`、`test_org_host`。旧版可转发未经审核的命令。只有逐个核实原生操作与范围后再增补 |

### 同树终端和启动目录

- 1.4.313 在启动时绑定配置及 setup 窗格，员工随后创建的窗格也可能绑定到原派发。原生清单没有完整的连带关闭清单，按叶窗格还可跨标签定位。因此各客户端的当前树、精准派工、委派与 OD 同路检查。新子树不查父树的无关终端。
- 对已有独立窗格，派工前用本机目标树的完整终端清单和单终端查询核对运行时、工作树实例、句柄、PTY、代次与窗格。只有本桥原始新建回执可关联例外。主管登记内暂存 `launchPeers`，确认后只留原派发所需的本机标识与实例摘要 `terminalOrigins`，结清后删除。无标题、预览、命令或正文，不授予该窗格权限。
- 停止、释放和补充释放在发出前核实资源归属、关联效果、下属和最新清单。旧记录不追补。重试不凭未登记窗格的事前快照放行。复核不重发。宿主锁不能冻结外部原生操作，最终读取与原生动作之间仍有竞态。若原生提供原子作用域检查则优先替换。升级须重核窗格绑定与重附着语义。
- `test_terminal_scope.py` 覆盖独立保留、晚到、同叶异标签、实例替换、回执重放和拒绝后合法收尾。`test_lead_sessions.py` 覆盖启动、重定向恢复与嵌套检出。启动核验不代替桥登记和原恢复票据。

### 登记放行与 Claude 恢复

- 员工页、重定向清单和编号命令均从宿主登记取人。只凭临时标记曾能给未登记终端改职级。空表不发原生请求，按登记句柄核验失败只读，任命须锁内再核。无编号撤权按登记中的管理职级核对，不能用可见行代替受管 shell 的授权范围。异常与收尾仍走原入口。`test_lead_sessions.py` 和 `test_lead_ui.py` 覆盖空表、错树、替换、任命和取消。
- 普通启动可能已与 shim 握手却未完成宿主登记。受管交互启动在原桥通道收一次性结果后才进入镜像入口。原生目录委派还须通过原挂载放行。独立启动和 Owner 续接沿用登记提交后的原票据。转发、team 和 OD 没有发送放行结果的命令，普通 RPC 编号无法占用该通道。
- 明确恢复 ID 时，从现有登记定位同引擎同配置卷的候选。复核原终端实例、容器、挂载和 Claude 前台进程的原生会话元数据。防重探针不读命令行或会话正文。只有本次被拒终端收到原终端句柄，放行标记随容器消失。无新增会话库、接管或角色权限。Owner 恢复仍核实原故障、历史和工作树独占。
- 原生 ID 可能晚于前台写锁登记。ID 尚缺时，只对指定 UUID 核实同卷前台的进程租约，两次读取需一致。并发明确恢复可在租约出现之前同时过检。宿主在登记锁内只给首个明确恢复增加 `resumePendingUntil`，限原引擎、卷、终端与容器身份。此时间戳只在启动的 30 秒内有效，核实成功或观察到退出即去除。它不证明会话存活，不对外授予权限。
- `test_launch_gate.py` 验证晚到的身份变化、登记失败、独立授权、同卷重复、并发放行与退出后重开。升级时复核 CLI 的进程元数据及桥回执。原生若能对账户卷和 ID 原子排重，优先用该能力替换局部检查。

### 镜像、配置卷与恢复

- Orca 手动启动先核实本地终端在线且无派发，登记时若已绑定派发则拒绝。原生派工默认按主管的镜像与卷模式预检，另有登记时以该客户端的登记为准。明确指定工作树、委派目录、重试与 OD 也须在发出前核实目标，启动时再核。独立派工用自己的单次票据。独立卷路径尚未确定时，先建树、在目标目录准备配置卷，再指定该树派工。
- 宿主按引擎私存镜像记录，按标签保留切换和回退依据。首次核对派工卷只记身份摘要，跨版本保留以识别同名替换。更换卷后先核对备份，再显式确认。每卷仅保留最近一次有效确认。每个客户端可用 `image confirm --native` 登记当前标签、完整 ID 和卷模式，登记过期须核实启动脚本后重新登记。只有 Owner 维护这些记录，桥按需核验，不向客户端开放。
- 新建后台服务、非交互启动和受管恢复新容器按需核对确认凭据。恢复另核原镜像、实际客户端版本、历史创建版本、会话和写锁。旧记录缺少历史创建版本时仍按原版本核实。`test_recovery_updates` 和 `test_recovery_image_ui` 覆盖版本漂移、单次指定原镜像与拒绝后重查。详见[镜像更新](image-updates.md)。

### 主管与员工先后失联

- 原生资源可能已自动释放，主管和员工却都已离线，无法再由原主管核对。已有停单或释放请求走原主管 SID 的 `stop-check`。无原请求时，Owner 只能逐个核实员工。核对无上级、非原生派发的原主管与直属原生 Worker 的任命、任期、离任先后和下属记录。原 Run 只允许原读者与原代数，或无接任者且解绑后代数恰好加一。
- 锁内两次核对运行时、工作树、最新任务与派发、原员工成功报告、审核和资源归属。双方原桥须已退出，原终端实例须证实退出，原引擎中完整容器 ID 须均已消失。留用、转管、邮箱转交、续单、未结子链或两次结果不同均拒绝。原生读取不冒用离任者身份。
- 仅在原员工登记中保留 `lastCloseout` 的派发、资源、退出与释放结果，`receiptConfirmed=false`。核对用的正文摘要与读者代数不另存。保留收尾记录供宿主复核和防重，随原登记归档。主管、同级员工和邮箱不变，不恢复权限。回归覆盖两种离任顺序、同级隔离、证据漂移与重复结清。

### 最少保存与升级检查

- 普通信件仅关联请求号、当时身份、地址、摘要、时间和原生结果。入箱、唤醒、领取、本人回复、执行成功是不同证据。撤权后不得新发、代投或复活失效控制。登记中的角色通知、独立任务报告和旧信继续按原权限处理。
- 如原生消费已发生而桥末端核验失败，现有 `mail-check` 可在原宿主会话私有目录取回同一份原始回执。此恢复缓存可能含正文，仅原身份和同一代数可取。下次核实正常检查后丢弃，不能用于普通投递或交给新员工。模型和撤派记录保留必要的身份与请求证据，未知结果不自动清除。旧请求和去重摘要随本机登记保留，达到上限前由 Owner 另行安排受控归档。
- 表中的独立原生场景指版本兼容性证据。自行复核需要单独授权的临时环境。公开包只带离线夹具，不能连接已有运行时取样。用下方本地差异脚本对照，不会更新基线或修改权限。

## Upgrade checks

Prefer a native operation, using the smallest verified target and the same authorization across every entry. Repeat checks before issue under the host lock. For each change record who owns the data, what an acknowledgement proves, failure recovery, test coverage, local metadata retention and the condition for retiring any bridge extension. See [contributor checks](../CONTRIBUTING.md) and [worked examples](team-controls.md).

The offline capability inventory covers selected Orca CLI verbs, aliases, option names and parser modes from version 1.4.313. Its presence grants no privileges. With a trusted local Node.js 22+ runtime, run the following self-check. It does not invoke Orca. The second command takes a separately reviewed, data-only inventory from a compatible release.

```sh
node tests/native-diff.cjs --self-test
node tests/native-diff.cjs "$REVIEWED_INVENTORY"
```

Use the shape of `tests/native-contract.json`. Each key is a command or alias. Its three values are the canonical command, argument mode and space-separated sorted flags. Compare version, added and removed verbs, changed arguments, `needsReview` and `retest`. Treat a nonzero result as requiring attention. Do not feed raw service data or credentials to this file. Recheck runtime ownership, JSON fields, side effects, no-effect rejections, lost receipts, reuse and migration with synthetic traffic on an isolated runtime before supporting a changed capability. Do not enable new rights just because the CLI recognizes them. Unaffected commands keep their existing boundaries.
