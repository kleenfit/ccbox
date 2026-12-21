# ccbox 中文入门

[English](README.md) · [宿主操作](docs/operations.md) · [团队与工作树](docs/team.md) · [变更历史](CHANGELOG.md)

ccbox 在 Mac 上用 Docker 运行编程智能体。单独使用时可以控制项目挂载，接入 Orca 后可以把不同工作树的任务分给不同智能体。

| 使用方式 | 能做什么 |
| --- | --- |
| **独立运行** | 在 Linux 容器中打开当前项目，保护 Git 配置，按需添加只读或可写目录。用 `--isolated` 单独保存客户端配置。 |
| **接入 Orca** | 继续使用 Orca 原生任务和消息。宿主桥按职级、直属关系和工作树核验请求。主管可以派工、审核交付并释放员工。 |

例如，让 Codex 在独立工作树修改代码，只读共享素材，另外只给一个结果目录写权限。Claude 主管通过 Orca 审核成果。操作示例见[目录委派](docs/team.md)和[主管命令](docs/team-controls.md)。

默认构建安装 Claude Code 和 Codex CLI。Antigravity 和 Cursor 可选。无需逐仓添加 ccbox 配置文件。

[MIT 许可证](LICENSE) · [第三方软件](THIRD_PARTY.md) · [安全说明](SECURITY.md)

## 离线起步

将源码放在本人独占、可写且无软链接的专用目录，与业务仓库分开。不要放在系统临时目录或共享可写位置。使用普通账号，打开包含 `ccbox` 的目录。

```sh
python3 -IB tools/maint.py portable
./ccbox --help
python3 -IB tools/install.py --dry-run
python3 -IB tools/maint.py check
```

第一条仅需 POSIX、Bash 和 Python 3.11+。其余按 macOS 设计，需系统 Bash、Command Line Tools 中的 Git 和系统 Python 3.9+、维护用 Python 3.11+、sandbox-exec、lsof 和 mount。完整检查使用本地合成数据，包含回环监听测试。无需登录、安装客户端、启动 Docker 或接入 Orca。已有入口含断链时安装器会停止。

可在独立空目录预演。先将 `PROJECT` 设为该目录的物理绝对路径。

```sh
SOURCE_DIR="$(pwd -P)"
cd "${PROJECT:?请先指定独立空目录}"
CCBOX_ORCA=0 CCBOX_IMAGE=ccbox:local-review CCBOX_DRYRUN=1 "$SOURCE_DIR/ccbox" --isolated --agent codex -- --help
cd "$SOURCE_DIR"
```

核对计划中的目录、只读标记、单一客户端配置卷和网络策略。真实运行默认可写当前项目，客户端可能自动信任项目、跳过逐次审批并把登录信息保存在卷内。允许的网络仍可传出内容。仅用无敏感信息的样例开始。详见[安全边界](SECURITY.md)。

## 首次构建与免登录检查

仅在全新的本地 Docker 环境中操作。先按[宿主操作](docs/operations.md)核对依赖、构建清单和资源重名。默认桥为 `ccbox-net`，改镜像名仍可能共用网络和配置。已有业务时请另用隔离环境。从含 `ccbox` 的源码目录开始，保持以下变量在同一终端生效，将 `PROJECT` 设为源码之外的独立空目录。

```sh
export CCBOX="$(pwd -P)/ccbox" CCBOX_ORCA=0 CCBOX_IMAGE=ccbox:local-review
"$CCBOX" build
docker image inspect "$CCBOX_IMAGE" --format '{{.Id}} {{index .Config.Labels "ccbox.agents"}}'
```

核实并单独记录完整镜像 ID，确认标签为 `claude codex`，再做版本和帮助检查。

请先使用空白测试项目。项目默认可写，Claude 新配置默认跳过逐项审批并关闭自动远控。使用真实文件前，请[检查挂载与审批设置](docs/operations.md#claude-approval-and-remote-control)。

```sh
cd "${PROJECT:?choose an empty project}"
CCBOX_DRYRUN=1 "$CCBOX" --isolated --agent codex -- --help
"$CCBOX" --isolated --agent codex -- --version
"$CCBOX" --isolated --agent claude -- --version
"$CCBOX" --isolated --agent codex -- --help
"$CCBOX" --isolated --agent claude -- --help
```

默认安装 Claude Code 和 Codex CLI，预期标签为 `claude codex`，无需另外两个安装器的摘要。构建需联网，首次下载量较大。按 Docker 可用资源设置 `CCBOX_CPUS` 和 `CCBOX_MEMORY`。版本和帮助检查无需登录或发送任务，会生成专属配置卷和信任设置。可再运行 `"$CCBOX" shell --isolated --agent codex`，用 `id -u` 确认用户为 1000，用 `pwd` 核实项目，输入 `exit` 退出。

Antigravity 与 Cursor 可分别添加，也可同时添加。在新镜像名下使用 `build --`，按需传入 `--build-arg AGY_INSTALLER_SHA256=已审核值` 或 `--build-arg CURSOR_INSTALLER_SHA256=已审核值`。值必须是 64 位小写十六进制。请独立核对厂商来源、签名、重定向、脚本及下游载荷。不能把首次下载计算的值当作信任依据。缺少可信材料就省略相应参数。摘要错误会在执行脚本前中止，版本不符也会使构建失败。命令示例见[可选客户端说明](docs/operations.md)。

## 从预演到使用

上面构建后已进入临时项目。保留同一终端，用原先的 `CCBOX` 回到源码目录。分步执行，任何一步失败都先停止。核实安装器打印的源和目标，已有入口含断链都不要覆盖。

```sh
cd "${CCBOX%/ccbox}"
python3 -IB tools/install.py --dry-run
```

仅在首次安装时创建 `~/.local/bin/ccbox`，此后保留原源码路径。

```sh
python3 -IB tools/install.py --apply
```

每开一个新终端，先把 `PROJECT` 设为这次工作目录的物理绝对路径，把 `REVIEWED_IMAGE` 设为刚核实并记录的完整镜像 ID，包含 `sha256` 前缀。以下命令核对构建标签，直接选用该 ID 并恢复桥设置。预演结果不符请停止。安装器不改 shell 配置，也不需要 `ccbox:latest`。

```sh
export CCBOX="$HOME/.local/bin/ccbox"
export CCBOX_IMAGE="${REVIEWED_IMAGE:?set the verified full image ID}" CCBOX_ORCA=1
cd "${PROJECT:?set the same physical project path}" &&
test "$(docker image inspect --format '{{.Id}}' ccbox:local-review)" = "$CCBOX_IMAGE" &&
CCBOX_DRYRUN=1 "$CCBOX" --isolated --agent codex -- --help
```

Orca 可能不继承终端变量。按[宿主操作](docs/operations.md)给每个客户端分别指定同一个镜像 ID、启动器和项目配置方式。主会话和下级都要复核。仅在受支持的本地 Orca 终端内才接桥。

确认需要登录后，同一行两条命令在**同一个物理目录**执行，客户端和 `--isolated` 保持一致。不同树可能对应不同卷。希望同一客户端跨项目共享登录和历史时，登录、启动和 Orca 的对应配置都省略 `--isolated`。可选客户端还要选用含有相应客户端的已审核镜像。

| 客户端 | 首次登录 | 启动 |
| --- | --- | --- |
| Claude Code | `"$CCBOX" login --isolated --agent claude` | `"$CCBOX" --isolated --agent claude` |
| Codex CLI | `"$CCBOX" login --isolated --agent codex` | `"$CCBOX" --isolated --agent codex` |
| Antigravity | `"$CCBOX" login --isolated --agent agy` | `"$CCBOX" --isolated --agent agy` |
| Cursor | `"$CCBOX" login --isolated --agent cursor` | `"$CCBOX" --isolated --agent cursor` |

Claude 新配置采用 `remoteControlAtStartup: false`。普通启动和原生派工不主动开启远控。旧配置原样保留，包含此前主动开启自动连接的设置。按客户端及账号能力可手动使用 `/rc`、`/remote-control`、明确执行 `"$CCBOX" serve --isolated --agent claude`，也可自行开启自动连接。远控允许从别处操作项目。默认审批模式仍为 `bypassPermissions`。请分别核实目录信任、挂载、审批范围与远控风险。

## 派工与调节

容器内先用 `orca team me` 和 `orca team list` 核对职级、直属关系和员工 SID。只有启动时明确选择了 `--model-control session` 并通过宿主核验的 Codex 会话支持原地调整。按目录选择可用型号和档位，每次请求用新编号。

```sh
orca team model list codex
orca team model show "$SID"
orca team model set "$SID" --request tune-01 --model "$MODEL" --effort high
orca team model check "$SID" --request tune-01
```

排队请求等待可核实的安全边界。下一轮有完整回答后再复核。中断不算回答。其他客户端可在启动时选型，换人须明确交接并按新会话处理。参见[能力和示例](docs/team-controls.md)、[团队操作](docs/team.md)和[原生权限核对](docs/native-review.md)。

`-r` 追加只读目录，`-w` 追加读写目录。传给客户端的参数放在 `--` 后面。`--strict` 和 `serve` 仅适用于 Claude。升级、回退与卸载先按[宿主操作](docs/operations.md)核对依赖，通常只需撤下本人建立并已核实的链接。不要用全局清扫处理共享资源。另见[贡献与离线验证](CONTRIBUTING.md)和[第三方声明](THIRD_PARTY.md)。
