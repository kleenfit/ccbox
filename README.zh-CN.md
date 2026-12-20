# ccbox 中文入门

[English](README.md) · [宿主操作](docs/operations.md) · [团队与工作树](docs/team.md) · [变更历史](CHANGELOG.md)

ccbox 让 Mac 上的本地项目在 Linux 容器内使用 Claude Code、Codex CLI、Antigravity 或 Cursor。宿主准备挂载和 Git 保护，容器提供通用指南。普通项目无需逐仓安装规则。使用团队派工时才需要兼容的本地 Orca。

**当前为本地候选。** 许可证、署名和首次分发仍待 Owner 确认。交付只含源码与测试材料。仅评审候选末端，旧快照不用于安装。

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
CCBOX_ORCA=0 CCBOX_DRYRUN=1 "$SOURCE_DIR/ccbox" --agent codex -- --help
```

核对计划中的目录、只读标记、单一客户端配置卷和网络策略。真实运行默认可写当前项目，客户端可能自动信任项目、跳过逐次审批并把登录信息保存在卷内。允许的网络仍可传出内容。仅用无敏感信息的样例开始。详见[安全边界](SECURITY.md)。

## 从预演到使用

在源码目录执行 `python3 -IB tools/install.py --apply` 可新建 `~/.local/bin/ccbox` 链接。保留源码并自行核实 PATH。真实运行面向 Apple 芯片 Mac 和支持 Linux 容器的 Docker Desktop。须先独立核对依赖、安装脚本摘要和供应商授权，再按[构建与登录说明](docs/operations.md)操作。此候选未验证联网构建与登录。Windows、Linux 宿主启动、Intel Mac 和其他 Docker 后端均未验证。

| 客户端 | 首次登录 | 在获准的项目启动 |
| --- | --- | --- |
| Claude Code | `ccbox login` | `ccbox` |
| Codex CLI | `ccbox login --agent codex` | `ccbox --agent codex` |
| Antigravity | `ccbox login --agent agy` | `ccbox --agent agy` |
| Cursor | `ccbox login --agent cursor` | `ccbox --agent cursor` |

`-r` 追加只读目录，`-w` 追加读写目录。传给客户端的参数放在 `--` 后面。`--isolated` 为当前项目单独选卷，登录和启动须一致。不要用真实登录卷测试。`--strict` 和 `serve` 仅适用于 Claude。

团队成员在容器内先确认身份。无主管的独立 Worker 可以正常工作。需派工时由宿主任命，工作树保留与员工释放分开处理。参见[团队操作](docs/team.md)、[贡献与离线验证](CONTRIBUTING.md)和[第三方声明](THIRD_PARTY.md)。
