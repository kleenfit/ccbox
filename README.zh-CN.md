# ccbox 中文入门

[English](README.md) · [离线起步](#离线起步) · [更新客户端](#更新客户端) · [接入 Orca](#接入-orca) · [海港图鉴示例](#海港图鉴示例) · [宿主操作](docs/operations.md)

ccbox 在 Mac 上用 Docker 运行编程智能体。从项目目录启动，按需指定智能体还可以读写哪些目录。默认镜像包含 Claude Code 和 Codex CLI，可选装 Antigravity 和 Cursor。

- **独立运行**时用 `CCBOX_ORCA=0` 启动一个客户端。加上 `--isolated` 可为它单独保存当前项目的配置。无需 Orca，也无需在每个仓库添加配置文件。
- **接入本地 Orca** 后，仍使用原生任务、消息和派发。宿主桥转发请求前会核对职级、直属关系、工作树和本次派发。

![macOS 上的 ccbox 核对挂载并启动 Linux 容器中的客户端。按需接入 Orca 后，容器内的命令经宿主桥访问原生任务和消息。](docs/diagrams/architecture.zh-CN.svg)

**接触真实文件前**请先看[安全边界](SECURITY.md)。当前项目默认可写，配置卷可能保留凭据，允许的网络通信仍可传出项目数据。Claude 新配置默认关闭自动远控，同时默认跳过逐项审批。

[MIT 许可证](LICENSE) · [第三方软件](THIRD_PARTY.md) · [变更历史](CHANGELOG.md)

## 离线起步

克隆默认分支或解压源码，进入包含 `ccbox` 的目录。选择本人独占的物理路径，与其他项目分开，避开软链接、共享可写目录和已有凭据。按代码块分步执行，失败即停。离线步骤无需账号、Docker 引擎或 Orca 服务。

有 `/bin/bash` 和 Python 3.11+ 的 POSIX 系统可先执行以下检查。

```sh
python3 -IB tools/maint.py portable
```

符合[宿主要求](#支持范围)的 Mac 可继续查看帮助、预演安装并跑完整离线测试。前两条命令让 Apple 系统工具在测试沙盒限制写入前初始化查找缓存。预演应打印 `Plan only`。如果已有安装入口，即使是断链，安装器也会停止。

```sh
/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/git --version &&
/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/python3 --version &&
./ccbox --help &&
python3 -IB tools/install.py --dry-run &&
python3 -IB tools/maint.py check
```

**预演一次独立启动。** 以下命令在个人主目录下新建空项目并打印 Docker 命令。执行完仍在源码目录，`PROJECT` 留给下一步使用。

```sh
SOURCE_DIR="$(pwd -P)" &&
PROJECT="$(mktemp -d "$HOME/ccbox-demo.XXXXXXXX")" && (
  cd "$PROJECT" &&
  CCBOX_ORCA=0 CCBOX_IMAGE=ccbox:local-review CCBOX_DRYRUN=1 \
    "$SOURCE_DIR/ccbox" --isolated --agent codex -- --help
)
```

预演中应包含新目录、一个 Codex 配置卷和 `ccbox:local-review`，不应出现宿主 Docker 或 Orca 控制套接字。此时不会启动容器。预演只展示计划，实际挂载和网络限制仍需另行核实。不要公开原始输出。

## 支持范围

| 用途 | 平台与依赖 | 验证范围 |
| --- | --- | --- |
| 可移植检查 | POSIX、`/bin/bash`、Python 3.11+ | 语法和十三组合成数据测试 |
| 宿主启动、安装与完整检查 | macOS、Bash 3.2+、Command Line Tools 中的 `/usr/bin/git` 和 `/usr/bin/python3` 3.9+、维护用 Python 3.11+、sandbox-exec、lsof、mount | 本机账号、Git 工作树、模拟客户端与桥、本地回环测试 |
| 真实客户端 | Apple 芯片 Mac、Docker Desktop 的 Linux 容器、BuildKit、可挂载的项目目录 | 真实使用还需相应厂商账号 |
| 可选团队功能 | 兼容的本地 Orca CLI、交互终端和原生编排 | 仅本地接入，不透传控制套接字 |
| 其他环境 | Linux 可跑可移植检查 | 尚未验证 Intel Mac、Windows、Linux 宿主启动和其他 Docker 后端 |

## 首次构建与免登录检查

仅使用**全新的本地 Docker 环境**。先按[宿主操作](docs/operations.md#build-separately)核对依赖和资源重名。换镜像名仍可能共用 `ccbox-net` 和配置卷。已有业务或共享资源时请停止，另备隔离环境。

留在源码目录，沿用上面的终端和 `PROJECT`。构建需要联网。默认的 Claude 和 Codex 无需可选安装器摘要。[添加 Antigravity 或 Cursor](docs/operations.md#optional-clients) 时，分别使用 `AGY_INSTALLER_SHA256` 或 `CURSOR_INSTALLER_SHA256` 提供独立核验的摘要。不能直接信任首次下载所得的哈希。

```sh
export CCBOX="$(pwd -P)/ccbox" CCBOX_ORCA=0 CCBOX_IMAGE=ccbox:local-review
"$CCBOX" build &&
docker image inspect "$CCBOX_IMAGE" --format '{{.Id}} {{index .Config.Labels "ccbox.agents"}}'
```

检查标签为 `claude codex`，另行记下完整镜像 ID。在同一终端将独立核实的 ID 复制到变量 `REVIEWED_IMAGE`，保留 `sha256:` 前缀和全部 64 位小写十六进制数字。下面先比对标签再按 ID 预演。没有预演输出，或镜像、目录、挂载和资源限制不符合预期时，请停止。

```sh
export CCBOX_IMAGE="${REVIEWED_IMAGE:?set the verified full image ID}" &&
TAG_ID="$(docker image inspect --format '{{.Id}}' ccbox:local-review)" &&
test "$TAG_ID" = "$CCBOX_IMAGE" && (
  cd "${PROJECT:?choose an empty project}" &&
  CCBOX_DRYRUN=1 "$CCBOX" --isolated --agent codex -- --help
)
```

接下来四次调用会启动容器，可能创建配置卷和项目信任记录。每次应打印版本或帮助后退出，无需登录或发送模型请求。若要求登录，请停止。若资源不足，按 Docker 可用量设置 `CCBOX_CPUS` 和 `CCBOX_MEMORY`。

```sh
(
  cd "${PROJECT:?choose an empty project}" &&
  "$CCBOX" --isolated --agent codex -- --version &&
  "$CCBOX" --isolated --agent claude -- --version &&
  "$CCBOX" --isolated --agent codex -- --help &&
  "$CCBOX" --isolated --agent claude -- --help
)
```

## 独立运行

可以直接用源码中启动器的绝对路径。若希望创建用户入口，先复核源路径和目标路径。已有入口时跳过安装。

```sh
cd "${CCBOX%/ccbox}" &&
python3 -IB tools/install.py --dry-run
```

仅在核实计划后创建一次 `~/.local/bin/ccbox`，此后保留源码目录。

```sh
python3 -IB tools/install.py --apply
```

每开一个终端，先将 `PROJECT` 设为这次工作目录的物理绝对路径，`REVIEWED_IMAGE` 设为已记录的完整镜像 ID。未建链接时，将首行启动器改为源码中 `ccbox` 的绝对路径。安装器不会修改 shell 配置。

```sh
export CCBOX="$HOME/.local/bin/ccbox" CCBOX_ORCA=0
cd "${PROJECT:?set the physical project path}" &&
export CCBOX_IMAGE="${REVIEWED_IMAGE:?set the verified full image ID}" &&
TAG_ID="$(docker image inspect --format '{{.Id}}' ccbox:local-review)" &&
test "$TAG_ID" = "$CCBOX_IMAGE" &&
CCBOX_DRYRUN=1 "$CCBOX" --isolated --agent codex -- --help
```

确认预演无误后，按需选择**一行**，在同一物理目录分别登录和启动，保持客户端和 `--isolated` 一致。不同工作树可能对应不同配置卷。希望同一客户端跨项目共享登录和历史时，两次都省略 `--isolated`，Orca 中对应的启动脚本也要一致。可选客户端要核对对应镜像和标签。

| 客户端 | 首次登录 | 启动 |
| --- | --- | --- |
| Claude Code | `"$CCBOX" login --isolated --agent claude` | `"$CCBOX" --isolated --agent claude` |
| Codex CLI | `"$CCBOX" login --isolated --agent codex` | `"$CCBOX" --isolated --agent codex` |
| Antigravity | `"$CCBOX" login --isolated --agent agy` | `"$CCBOX" --isolated --agent agy` |
| Cursor | `"$CCBOX" login --isolated --agent cursor` | `"$CCBOX" --isolated --agent cursor` |

Claude 新配置采用 `remoteControlAtStartup: false`。普通启动和原生派工不主动开启远控。旧配置原样保留，包含此前主动开启自动连接的设置。按客户端及账号能力可手动使用 `/rc`、`/remote-control`、明确执行 `"$CCBOX" serve --isolated --agent claude`，也可自行开启自动连接。远控允许从别处操作项目。默认审批模式仍为 `bypassPermissions`。请分别核实[目录信任、挂载、审批范围与远控风险](docs/operations.md#claude-approval-and-remote-control)。

## 更新客户端

在宿主机暂停新启动和派工，新版客户端打开配置卷前先做好备份。即使日常启动已固定完整镜像 ID，管理镜像时仍用原标签。先核对本地清单，再打开 `ccbox update` 选择界面。

```sh
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image status --offline
CCBOX_IMAGE=ccbox:local-review "$CCBOX" update
```

可升级项默认全选。用 ↑/↓ 移动，空格切换勾选，A 全选或清空，Esc 取消。**按 Enter 会构建或复用已核验的候选镜像，并自动启用整批更新。** 有回退记录时可按 R 确认回退。

也可以直接选用下面一条命令。每次都从当前镜像开始，按需分批更新。`--only` 用逗号列出要更新的客户端，`--all` 只更新已安装的客户端。

```sh
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image build --only claude,codex
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image build --all
```

交互构建通过核验后自动启用。想先试用就加 `--candidate-only`。重定向标准输入或输出也只保存候选。沿用同一标签前缀，用 `image try --agent codex` 在临时卷试用，`image use` 选择并启用候选，`image rollback` 整批回退。无需手输摘要。

**每次切换或回退后**，核实目标镜像的完整 ID 并与标签比对，分别更新 `REVIEWED_IMAGE`、启动用的环境变量和各个固定 ID 的 Orca 启动脚本。已有容器仍用原镜像和原卷，回退不会还原卷数据。当前版本的交互启动、已核实的原生派工和独立派工均无需逐卷确认，也不会生成确认凭据。后台服务、非交互启动、受管恢复和卷核验见[更新指南](docs/image-updates.md)。

## 接入 Orca

1. **在 Mac 上**确认本地 Orca 支持交互终端和原生编排。核实实际环境里的 `command -v orca` 和 `command -v docker`。按[逐客户端配置](docs/operations.md#select-the-same-image-in-orca)给启动脚本设置 `CCBOX_ORCA=1` 和同一镜像 ID，分别配置 `--agent claude --`、`--agent codex --` 等参数。桌面应用可能不继承终端变量。
2. **在新接桥的容器内**运行下面两条只读命令。派工前逐级核实实际客户端、配置卷和镜像。缺少 Orca CLI、在普通终端启动或使用 `--strict` 时均无法接桥。

   ```sh
   orca team me &&
   orca team guide
   ```

3. **在宿主机**由 Owner 用 `"$CCBOX" lead` 查看会话并任命主管。任命后在容器内再次执行 `orca team me`。原生 Coordinator 身份不授予职级。手动启动且无主管的 Worker 可以独立工作。

### 员工与恢复

[员工页](docs/team-controls.md)只列 ccbox 登记的受管 Agent。空表不查 Orca，身份不明时只读。按 `X` 查异常恢复，`C` 查收尾。用 `Tab` 选职级，小写 `o` 切换 Director 与 OD，`Enter` 确认，`Esc` 取消。只有 Owner 能授予可跨项目管理的 OD 权限。

编号命令请用 `ccbox lead </dev/null` 重定向清单里的编号，不能套用交互树编号。无编号 `ccbox lead --off` 也会撤销受管 shell 的管理职级。若提示撤权未完成，用 `ccbox lead list` 逐项复核。

请在目标 Orca 工作树打开终端。允许进入树内普通子目录。启用桥时，若用 `cd` 跨到其他检出，启动或恢复会在 Docker 启动前被拒绝。受管 Claude 恢复优先用 `ccbox --resume <UUID>`。交互选择器和 `--continue` 无法提前确定目标 ID，请先核对原终端。

主管失联后，若原生员工已交付且 Orca 已自动释放资源，Owner 可在宿主机[按员工 SID 复核](docs/team.md#missing-receipts)。核实后只登记该员工的退出与释放结果，不自动停单或转管。

## 海港图鉴示例

虚构项目“海港图鉴”要增加地图图例。三人各用一棵 Git 工作树。图中箭头表示派工关系，侧栏父节点、分支基点与汇报关系可以分别指定。

![Director 在 main 派工给 review 树的 Leader，后者向 legend 树派发 Worker。图标只读，报告可写。先验收并释放 Worker，再验收并释放 Leader，保留树和文件。](docs/diagrams/harbor-atlas.zh-CN.svg)

1. Codex Director 从 `main` 用 `--keep-open` 向 `review` 派发 Claude，授予 `assets/` 只读和 `runs/` 读写权限。确认直属员工已就绪且符合条件后，Director 将其任命为 Leader。Leader 保留上行派发，另开自己的 Run。
2. Leader [开启审核](docs/team.md#review-and-release)，用 `--keep-open` 把 Codex Worker 派到空闲的 `legend` 树。Worker 在本树修改代码，通过 `-r "$ASSETS"` 只读 `assets/` 里的图标，通过 `-w "$MAIN/runs"` 向主仓的 `runs/report.md` 写入报告。主管只可委派实际拥有的权限，使用[核验过的完整 ID 或 selector](docs/team.md#independent-trees-and-precise-dispatch)，将 `ASSETS` 与 `MAIN` 分别设为已有素材目录和主仓的绝对路径。
3. Leader 检查代码差异和报告，审核通过后释放 Worker。Director 另行验收 Leader 的交付并释放 Leader。逐次按派发号核实回执，保留工作树和文件，供后续会话使用。

## 调整在职员工的模型

容器内先用 `orca team me` 和 `orca team list` 核对职级、直属关系和员工 SID。只有启动时明确选择了 `--model-control session` 并通过宿主核验的 Codex 会话支持原地调整。直属主管按模型清单选择兼容的型号和推理强度，每次请求用新编号。

```sh
orca team model list codex
orca team model show "$SID"
orca team model set "$SID" --request tune-01 --model "$MODEL" --effort high
orca team model check "$SID" --request tune-01
```

排队请求等待可核实的安全边界。下一轮有完整回答后再复核。中断不算回答。其他客户端可在启动时选型，换人须明确交接并按新会话处理。参见[能力和示例](docs/team-controls.md)、[团队操作](docs/team.md)和[原生权限核对](docs/native-review.md)。

## 延伸阅读

`-r` 追加只读目录，`-w` 追加读写目录。传给客户端的参数放在 `--` 后面。`--strict` 和 `serve` 仅适用于 Claude。升级、回退与卸载先按[宿主操作](docs/operations.md)核对依赖，通常只需撤下本人建立并已核实的链接。不要用全局清扫处理共享资源。另见[贡献与离线验证](CONTRIBUTING.md)和[第三方声明](THIRD_PARTY.md)。
