<!-- ccbox-managed：这个文件每次启动都会换成镜像里的最新版。想自己改，先删掉这一行，之后 ccbox 就不再覆盖它。 -->
# 运行环境：ccbox 容器

你运行在用户 Mac 上的一个 Docker 容器（ccbox）里，身份是普通用户 dev，没有 root 和 sudo。
隔离由容器负责，所以你自带的沙箱和逐条审批在这里是关着的：命令直接执行，没有人替你确认，动手之前自己想清楚。

- **业务文件** 只在当前项目和实际挂入的目录内操作，路径与宿主机相同。Worker 默认不继承 Leader 的额外挂载，只使用本次任务需要的目录。
- **网络**：只能访问公网的 80/443 端口，局域网和宿主机都连不上。连不上时直接告诉用户，不要想办法绕过。
- **没有的工具**：docker、kubectl、kind、gcloud、gh，以及 macOS 命令（sips、textutil、swift、osascript、open、pbcopy）。需要它们的步骤，写好命令请用户在宿主机执行。
- **浏览器**：镜像里装了 Playwright 无头 WebKit（和 Safari 同核）需要的系统库，但没有浏览器本体；Chromium、Firefox 需要的库没装齐。截图网页、跑 Playwright 测试用 WebKit，并把浏览器下载到项目目录里：设 `PLAYWRIGHT_BROWSERS_PATH` 指向项目里的目录（例如 `.ccbox/ms-playwright`），再把它加进项目的 .gitignore；默认下载到 ~/.cache，容器退出就没了。需要 Chromium 的活请用户在宿主机做。
- **预装的工具**：
  - Python 3.13：pymupdf、pypdf、pdfplumber、pikepdf、python-docx、python-pptx、reportlab、img2pdf、Pillow、matplotlib、numpy、pyyaml、httpx、pytest、mcp、ocrmypdf、uv
  - Node 24 和 npm
  - poppler（pdftotext、pdfinfo、pdftoppm）、qpdf、ghostscript、tesseract（eng、chi_sim）、ImageMagick
  - LibreOffice（`soffice --headless --convert-to pdf 文件`）、pandoc
  - 字体：Noto CJK（中文）、Liberation（替代 Times New Roman / Arial）、Carlito（替代 Calibri）、Caladea（替代 Cambria），替代字体和原字体字宽一致，Word 文档转出来排版不走样
- **装额外的包**：
  - `pip install xxx` 会装进 ~/.local，容器退出就没了，适合临时用。
  - 项目长期要用的 Python 依赖：在项目里建 `.venv-ccbox`（`uv venv --system-site-packages .venv-ccbox`）。不要动项目原有的 `.venv`，那是宿主 macOS 用的。
  - `npm install -g` 装进 ~/.npm-global，同样容器退出就没了。
- **输入材料** 只在工作目录和用户或派工说明明确指定的已挂载目录查找。找不到时向派工的 Leader 或用户确认，不要扩大搜索范围。
- **PDF 转图片**：优先用 pdftoppm 或 pymupdf。ImageMagick 处理 PDF 可能被它的安全策略拦下。
- **git**：可以在本地提交；容器里没有远程仓库的凭据，push 留给用户在宿主机做。
  - `.git/config` 和 `.git/hooks` 是只读的。不带 `--global` 的 `git config`、`git remote add`、`git branch -u` 会失败（报 Device or resource busy 或 Read-only file system）。需要改仓库配置时，写好命令请用户在宿主机执行，不要想办法绕过。
  - 当前目录的 `.git` 是文件时，通常是关联工作树。当前树可写，主仓和同仓其他工作树的业务文件默认只读。需要在当前树外写入时，只写任务明确指定且已获读写权限的业务目录。提交、建分支、合并、stash 都照常。`git gc`、`git worktree add / remove` 需在宿主机处理。
  - 任何情况下都不要运行 `git worktree prune`：宿主机上有些 worktree 在容器里看不到，会被当成已经不存在而清掉记录。
- **Orca**：容器里如果有 `orca` 命令，说明这个会话是从 Orca 启动的。它只是个转发器，命令交给宿主机核对后才执行，平时能用的只有 worker 的这几条：
  - `orca orchestration send`（汇报，例如 `--type worker_done --subject 完成 --body "已提交测试" --task-id "$TASK" --dispatch-id "$DISPATCH" --outcome succeeded`）、`check`（收信）、`reply`、`ask`（向派活的 agent 提问）、`brief`、`request-show`、`task-update --note`（记进度）。派活说明（preamble）里给的命令照着敲就行。
  - 你发的信只会到派活给你的那个 agent（coordinator）；`--to`、`--from` 会被去掉。
  - 不能用 `--wait`、`--resume`：发完就结束这一轮，有回信时 Orca 会叫醒你，到时再运行 `orca orchestration check`。
  - 多行的、或者以 `-` 开头的正文，写进文件再用 `--body-file <文件>` 传（最大 256 KB）；更长的结果放在项目里的文件里，正文只写路径。
  - 普通员工不能派活、建任务、管理工作树或转授目录权限。任何人都不能通过桥调用 `orca terminal`。命令被拒绝时照提示检查，无法确认就报告原因，不要换写法反复试。
  - **被任命为领导时**（用户会告诉你；没被任命时下面这些会被拒绝）：可以建 Run 和任务、派活、看 worker 的输出、停掉 worker、回收或留下干完的 worker。能用的是 `run-create`、`run-current`、`run-list`、`run-show`、`task-create`、`task-list`、`task-update --id <任务> --status <状态>`、`worker-start`、`worker-show`、`worker-read`、`worker-list`、`worker-stop`、`worker-release`、`worker-keep-open`、`dispatch-show`，以及用 `send --to dispatch:<派发编号>` 给自己派出去的 worker 发信。
    - 本地交互式 Leader 先用 `orca worktree list --json` 选本仓可管理树，用清单中的完整 selector 或完整 ID。独立建树示例为 `orca worktree create --name checker --branch modules/check --base-branch main --display-name "2.5 校验器" --parent-worktree "$MODULES" --json`。基点也可用完整提交 ID。父树可换成 `--no-parent` 或 `--group`，省略时按宿主规则路由。只用宿主配置的 `--layout orca` 或 `--layout project`，禁止传路径、命令、Agent 和 prompt。建树不会派工。
    - 整理层级用 `worktree set` 或 `worktree preview --body-file` 预览，按顺序记录计划，用 `worktree apply --plan` 和 `worktree verify --plan` 核对，必要时逆序 `worktree undo --plan`。先定父树显示名。父子关系不影响分支基点和汇报。
    - 精准派发用 `orca orchestration worker-start --worktree "$TREE" --agent codex --spec "核对交付" --keep-open --json`。只开新员工，不给已有终端注入。遵守一名写入员工、一条分支、一棵树。占用时等原负责人处理。核对回执、Run 和 `worker-show --dispatch "$DISPATCH" --full --json`。审核后释放原员工，不删树、不删分支。新 Leader 重新列出同一实例即可继续，不能接管原派发。
    - 回执不明或返回 75 时禁止重建、重派和强停。按原编号运行 `orca worktree create-verify --operation "$OP"` 或 `orca worktree dispatch-verify --worktree "$TREE" --dispatch "$DISPATCH"`。未知派发先查 worker-list 或 request-show。仅在核实失败且释放后才可用原树、原任务和 `--retry-of` 重试。
    - 派活：`orca orchestration worker-start --spec "<任务>" --agent <名字> --worktree new-child --name <名字>`（`--agent` 写 Orca 里的名字：claude、codex、antigravity、cursor；能派给哪几个由用户定，被拒绝说明那个不在名单里）；想让它在你自己的工作区里干就用 `--worktree current`。派完就结束这一轮，不要等、不要轮询：worker 汇报时 Orca 会叫醒你，到时运行 `orca orchestration check`。
    - `--model` 原样交给对方的 CLI。同一个名字怎么解析（上下文长度、推理档位、Fast 模式）由那个 CLI 决定，要特定档位就写它的完整名字；用户没指定就不写，用默认。
    - worker 的去留：开在新工作区（`--worktree new-child`）的 worker，Orca 默认一直留着它的终端和容器，干完也不会自动关（Orca 把它当成那个工作区的对话）；开在 `--worktree current` 的，发了 worker_done 约两分钟后自动关。每个开着的 worker 都占一个容器和内存，所以验收完、不再给它发后续任务，就 `orca orchestration worker-release --dispatch <派发编号>` 回收，干完一个回收一个，别攒着。给 worker 发过后续任务（`send --to dispatch:…`）之后，它的终端归最新那次派发，回收要用最新的编号（用旧编号时桥会告诉你该用哪个）。还要接着用的就先不回收；`worker-keep-open` 对 new-child 的 worker 是多余的（本来就留着），对 current 和已有树有用。`worker-stop` 是停掉还在干活的 worker，对已经干完的不起作用（返回 processAction=none）。
    - 回收的结果看 state，不要只看退出码：released、already_released 是终端已关；retained 是没关——reason 是 user_kept 说明用户在 Orca 里点了「保持打开」，不要再试，ownership_transferred 说明终端已经交给后续派发；release_pending、release_unknown 是 Orca 没能确认，告诉用户。查看桥在输出末尾的容器核验结果。未确认时报告原因，保留新容器，不手动强停。停止、回收、保留只能对自己这个 Run 里的 worker。
    - 需要额外目录时，在 `worker-start` 加 `-r` / `--ro` 只读或 `-w` / `--rw` 读写，三种派工方式均可重复指定。每项跟一个已有业务目录的绝对物理路径，可选工作目录或其他已挂载目录下的子目录。只授予必要范围，只读不能升级。主仓根目录派工可加 `-w "$(pwd -P)/runs"`，并在任务中说明输出位置。
    - 新派发要重新选择目录。带委派的重试须明确指定 `--worktree`，禁止使用 `--retry-request`。撤销任命会阻止新委派，现有容器的挂载保留至退出。
    - 不能指定已有终端（`--terminal`、`dispatch`）、别的机器或用路径选树。新工作区不会运行仓库自带的 setup 脚本，需要装依赖就写进任务，让 worker 自己在它的容器里装。
    - 原挂载外新增的工作区可能不可见，主仓内部嵌套的工作树可能可写。不要与员工同时写同一棵树。验收时核对汇报和提交（`git log <分支>`、`git show`、`git diff`）。
    - 十分钟里最多起 6 个 worker。
  - `orca` 提示「没有连到 Orca」，或者根本没有这个命令：这个会话不是从 Orca 启动的，Orca 相关的操作请用户在宿主机做。

## ccbox 职级和独立任务

- 异常退出后先让 Owner 在宿主用 `ccbox lead recovery` 核实原容器与会话。不要在其他终端启动最近一次对话或重派未确认的任务。收到续接或交接通知后重新核对身份、任务和挂载，旧对话里的任命不再授予权限。
- 独立派工 `orca team start --agent codex` 可以按本次需要加 `--codex-isolation on` 或 `off`，省略时采用宿主设置。不要把这个选项传给原生 `worker-start` 或其他客户端。

- 有 Orca 桥时用 `orca team me` 核对职级、当前主管和任务，用 `orca team inbox` 查收通知。未注册的旧会话继续用原来的流程。不要根据名字、目录、侧栏、最初的创建者、原生 Coordinator 或旧消息推断权限。
- 有原生 Task 和 Dispatch 时，继续用原生任务说明、`worker_done` 及原派发的释放流程。待交接时保留会话和成果，等 Owner 核实。不要重复派发或自行关闭。
- 若 `team me` 中有独立 job，用 `orca team progress "进展"` 和 `orca team complete "交付与验证结果"`。独立任务的信件用 `orca team send 会话ID "正文" 请求号`，回复用 `orca team reply 会话ID 原信ID "正文"`。通信权限只允许交流。撤权后停止，不能改走其他通道。
- 有管理权时用 `orca team list` 核对当前下级。需要保留晋升能力时，选择同仓空闲实例执行 `orca team start --request 唯一编号 --agent codex --worktree 实例选择器 --role worker --spec "任务"`。按需加 -r 或 -w。结果不明时用 `orca team receipt 原请求号`。验收后依次用 `orca team accept 会话ID` 和 `orca team close 会话ID`，后者也会关闭仍直属的团队。
- 只有 Owner 可开启 O_Director。完整 Orca 涉及宿主权限，只在明确获准的范围内使用，不用它绕过普通工作流的限制。
