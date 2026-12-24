# shellcheck shell=bash
# 运行时检查、Docker 参数和终端模式。所有模式共用同一套权限与资源限制。
docker_() {
  if [ -n "$DRYRUN" ]; then
    printf 'docker'
    printf ' %q' "$@"
    printf '\n'
    return 0
  fi
  docker "$@"
}

need_docker() {
  if [ -n "$DRYRUN" ]; then return 0; fi
  command -v docker >/dev/null 2>&1 || die "找不到 docker 命令（Docker Desktop 装好了吗？）"
  docker info >/dev/null 2>&1 || die "无法连接 Docker，请检查 Docker Desktop 和当前上下文"
}

ensure_network() {
  if [ -n "$DRYRUN" ]; then return 0; fi
  if ! docker network inspect "$NETWORK" >/dev/null 2>&1; then
    # enable_icc=false：同一网络里的 ccbox 容器之间也不能互连
    docker network create --driver bridge --label ccbox=1 \
      -o com.docker.network.bridge.enable_icc=false "$NETWORK" >/dev/null
  fi
}

ensure_ready() {   # 确认镜像、网络、配置卷都在
  if [ -n "$DRYRUN" ]; then return 0; fi
  docker image inspect "$IMAGE" >/dev/null 2>&1 || die "还没有镜像 ${IMAGE}，先运行：ccbox build"
  if [ "$AGENT" != claude ]; then
    # 旧镜像里只有 Claude Code。镜像自己用 ccbox.agents 标签写着装了哪些 agent
    case " $(docker image inspect -f '{{index .Config.Labels "ccbox.agents"}}' "$IMAGE" 2>/dev/null) " in
      *" $AGENT "*) ;;
      *)
        case "$AGENT" in
          agy) die "镜像未包含 agy。独立核验安装器后，构建时传 --build-arg AGY_INSTALLER_SHA256=已审核摘要。见 docs/operations.md" ;;
          cursor) die "镜像未包含 cursor。独立核验安装器后，构建时传 --build-arg CURSOR_INSTALLER_SHA256=已审核摘要。见 docs/operations.md" ;;
          *) die "镜像 ${IMAGE} 里还没有 ${AGENT}，请另选空闲标签完整构建（见 docs/image-updates.md）" ;;
        esac ;;
    esac
  fi
  ensure_network
  if ! docker volume inspect "$HOME_VOL" >/dev/null 2>&1; then
    docker volume create --label ccbox=1 "$HOME_VOL" >/dev/null
  fi
}

base_args() {   # $1 = 模式：run / serve / shell / login
  local gn ge
  # 这些能力只给入口脚本用：装防火墙（NET_ADMIN/NET_RAW）、切换到 dev（SETUID/SETGID/SETPCAP）；
  # KILL 留给 1 号进程转发停止信号。切到 dev 时它们全部清空，CC 一个也拿不到。
  ARGS=(--init --network "$NETWORK" --hostname "ccbox-$SLUG"
        --cap-drop ALL --cap-add NET_ADMIN --cap-add NET_RAW
        --cap-add SETUID --cap-add SETGID --cap-add SETPCAP --cap-add KILL
        --security-opt no-new-privileges=true
        --memory "$MEMORY" --cpus "$CPUS" --pids-limit "$PIDS"
        --label ccbox=1 --label "ccbox.mode=$1" --label "ccbox.project=$PROJ"
        --mount "type=volume,source=$HOME_VOL,target=$AGENT_HOME"
        -e "CCBOX_NET=$NET" -e "TERM=${TERM:-xterm-256color}")
  # 默认的 claude 不加这两项，docker 命令和以前逐字相同
  if [ "$AGENT" != claude ]; then ARGS+=(--label "ccbox.agent=$AGENT" -e "CCBOX_AGENT=$AGENT"); fi
  if [ -n "${COLORTERM:-}" ]; then ARGS+=(-e "COLORTERM=$COLORTERM"); fi
  if [ -n "${CCBOX_STRICT_EXTRA:-}" ]; then ARGS+=(-e "CCBOX_STRICT_EXTRA=$CCBOX_STRICT_EXTRA"); fi
  # 容器里的 CC 启动前会把当前项目目录记成「信任」（见 claude-trust.py）。设 CCBOX_CLAUDE_TRUST=0 就不记，
  # CC 照常问你。只有设成关的时候才传进去，平时 docker 命令不变
  case "${CCBOX_CLAUDE_TRUST:-}" in
    0|off|no|false) ARGS+=(-e "CCBOX_CLAUDE_TRUST=0") ;;
  esac
  session_labels
  # 让容器里的 git 提交用你的名字
  gn="$(git config --global user.name 2>/dev/null || true)"
  ge="$(git config --global user.email 2>/dev/null || true)"
  if [ -n "$gn" ]; then ARGS+=(-e "GIT_AUTHOR_NAME=$gn" -e "GIT_COMMITTER_NAME=$gn"); fi
  if [ -n "$ge" ]; then ARGS+=(-e "GIT_AUTHOR_EMAIL=$ge" -e "GIT_COMMITTER_EMAIL=$ge"); fi
  # .git/config 在容器里只读。从远程分支建新分支时 git 默认要往 config 里记「跟踪哪个远程分支」，
  # 写不进去会打出两行报错（分支照样建得出来）；容器里本来也不能 push/pull，干脆不记，省得看着像出错了。
  if [ -n "$GIT_MODE" ]; then
    ARGS+=(-e "GIT_CONFIG_COUNT=2" -e "GIT_CONFIG_KEY_0=branch.autoSetupMerge" -e "GIT_CONFIG_VALUE_0=false")
    if [ "$GIT_MODE" = worktree ]; then
      # 自动 gc 会去整理所有 worktree 的记录，别的 worktree 在这里是只读的，它会失败并反复报错。
      # 关掉；gc 留给 Mac 上的 git 做。
      ARGS+=(-e "GIT_CONFIG_KEY_1=gc.auto" -e "GIT_CONFIG_VALUE_1=0")
    else
      # gc 会顺手清掉「目录已经不存在」的 worktree 记录。容器启动之后才在 Mac 上建的 worktree，
      # 在容器里就是看不到的，别让它被当成不存在。
      ARGS+=(-e "GIT_CONFIG_KEY_1=gc.worktreePruneExpire" -e "GIT_CONFIG_VALUE_1=never")
    fi
  fi
}

tty_flag() {   # 终端里交互用 -it；被管道或脚本调用时只用 -i
  if [ -t 0 ] && [ -t 1 ]; then TTY="-it"; else TTY="-i"; fi
}
