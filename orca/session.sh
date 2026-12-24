# shellcheck shell=bash
# 领导能把活派给哪些 agent（逗号分隔）。前提是它们在 Orca 设置里的启动命令都是 ccbox：
# 桥只认名字，分不清 Orca 实际启动的是不是容器。把某个 agent 改回直接运行时，从这里去掉它。
# 这里写的是 Orca 里的名字（worker-start --agent 后面跟的那个）：agy 在 Orca 里叫 antigravity。
# 先在宿主逐项确认启动命令，未接入的客户端必须移出名单。
ORCA_LEAD_AGENTS="claude,codex,antigravity,cursor"

session_labels() {
  # 从 Orca 的终端里启动时，记下是哪个终端开的这个容器：领导回收 worker 之后，桥靠这个标签确认它的容器
  # 真的退出了（只认 ccbox 开的、标着那个终端的容器）。不在 Orca 里时没有这一项，docker 命令不变
  case "${ORCA_TERMINAL_HANDLE:-}" in
    ''|*[!A-Za-z0-9_.:-]*) ;;
    *) ARGS+=(--label "ccbox.orca.terminal=$ORCA_TERMINAL_HANDLE") ;;
  esac
}

session_check_workspace() {
  local bin
  [ -z "$DRYRUN" ] && [ "$NET" != strict ] || return 0
  case "${CCBOX_ORCA:-1}" in 0|off|no|false) return 0 ;; esac
  # A redirected restore is still a launch. Only noninteractive shell
  # commands and version/help probes are outside the client launch path.
  if [ ! -t 0 ] || [ ! -t 1 ]; then
    [ "$1" = run ] || return 0
    if [ "${#PASS[@]}" -eq 1 ]; then
      case "${PASS[0]}" in --version|-V|--help|-h) return 0 ;; esac
    fi
  fi
  bin="$(command -v orca 2>/dev/null || true)"
  case "$bin" in /*) ;; *) die "Orca CLI unavailable. Not started. 找不到 Orca，无法核对工作树，未启动。" ;; esac
  # Check the terminal's worktree before preparing Git pins, grants or Docker.
  # A match here never substitutes for the bridge's later identity checks.
  CCBOX_ORCA_BIN="$bin" /usr/bin/python3 -ISB -X utf8 "$CCBOX_DIR/orca/lib/org_cli.py" \
    check-workspace "$ORCA_TERMINAL_HANDLE" "$PROJ"
}

session_prepare() {
  local registration="" managed=""
  if [ -z "$DRYRUN" ]; then
    case "${CCBOX_ORCA:-1}" in
      0|off|no|false) ;;
      *) if [ "$NET" != strict ] && [ "$TTY" = -it ] && [ -n "$GIT_COMMON" ]; then managed=1; fi ;;
    esac
    if [ -n "$MANUAL$LEAD" ] && [ -z "$managed" ]; then
      die "Managed launch requires a linked Orca terminal at the Git root. 请从已接桥的 Orca 终端在工作树根目录启动，未执行。"
    fi
  fi
  orca_bridge "$1"
  if [ -n "$managed" ] && [ "${#launch_prefix[@]}" -eq 0 ]; then
    die "Registration unavailable. Client not started. 无法等待宿主登记，客户端未启动。"
  fi
  if [ "$1" = run ] && [ -n "$ORCA_TERMINAL_HANDLE" ] && [ -z "$DRYRUN" ]; then
    # 从 Orca 启动时，用 exec 把这个脚本自己换成 docker，而且是一份改了名的 docker（见 orca_front）：
    # 终端前台就只剩一个进程，名字是 claude / codex / agy / cursor-agent。Orca 靠这个认 agent、决定往不往里打任务。
    # 换掉之后没有 ccbox 来收尾了：桥盯着这个进程号（exec 不换进程号），容器结束它自己退出并清理。
    orca_front
  fi
}

# ---- Orca 桥：从 Orca 的终端里启动时，让容器里的 CC 能用 orca orchestration 的 worker 命令
#
# 容器连不到 Mac 上的 Orca，这是故意的。桥是一条很窄的通道：容器里的 orca 只是个替身
# （orca/shim，只读挂进去），它把命令交给 Mac 上的 orca/bridge；bridge 按白名单核对之后
# 才用真的 orca 执行。两边走 docker exec 的文字流，不共享任何可写目录，也不开网络。
# 不是从 Orca 启动的（没有 ORCA_TERMINAL_HANDLE）时，这一段什么都不做。
ORCA_PRIV=""
ORCA_BRIDGE_PID=""

orca_bridge_stop() {
  local i
  [ -n "$ORCA_PRIV" ] && [ -d "$ORCA_PRIV" ] || return 0
  if [ -z "$ORCA_BRIDGE_PID" ]; then
    # 尚未创建桥。成功交接后由桥独占目录，避免抢先清除 CID 和任命。
    rm -f "$ORCA_PRIV/info" "$ORCA_PRIV/lead" "$ORCA_PRIV/mounts.json" "$ORCA_PRIV/binds" "$ORCA_PRIV/team-managed"
    rmdir "$ORCA_PRIV" 2>/dev/null || true
    return 0
  fi
  if [ "$(cat "$ORCA_PRIV/pid" 2>/dev/null)" = "$ORCA_BRIDGE_PID" ]; then
    kill "$ORCA_BRIDGE_PID" 2>/dev/null || true
  fi
  [ "$TTY" != -it ] || return 0
  for ((i=0; i<20; i++)); do
    [ -d "$ORCA_PRIV" ] || break
    sleep 0.1
  done
}

session_mounts() {
  local file id="" bind control=""
  [ -n "${GIT_COMMON:-}" ] || return 0
  # Version checks and other non-interactive processes cannot claim a TUI Worker.
  [ "$TTY" = -it ] || return 0
  for file in "$CCBOX_DIR"/orca/lib/{grant_launch,grant_paths,worktree_host}.py; do
    [ -f "$file" ] && [ ! -L "$file" ] && [ ! -L "$CCBOX_DIR/orca/lib" ] || die "无法核实挂载处理器"
  done
  # The private launch snapshot only retains structured, allowlisted fields.
  # Send client arguments on a pipe, never in a recovery log or process title.
  printf '%s\0' "$HOME_VOL" "$ISOLATED" "$CODEX_ISOLATION" "${#EXPLICIT_RW[@]}" \
    "${EXPLICIT_RW[@]}" "${PASS[@]}" |
  CCBOX_CAPTURE_LAUNCH=1 CCBOX_REQUIRE_JOIN=1 /usr/bin/python3 -ISB -X utf8 "$CCBOX_DIR/orca/lib/grant_launch.py" \
    "$ORCA_PRIV" "$PROJ" "$GIT_COMMON" "$ORCA_TERMINAL_HANDLE" "$AGENT" "$1" "$2" "$3" \
    "${#EXPLICIT_RO[@]}" "${EXPLICIT_RO[@]}" "${MOUNTS[@]}" > "$ORCA_PRIV/binds" ||
    die "Launch or grant could not be verified. Not started. 无法核实启动记录或目录委派，未启动。"
  {
    IFS= read -r id || die "Missing launch gate. 缺少启动放行编号。"
    if [ -z "${CCBOX_TEAM_BOOT:-}" ]; then
      [[ "$id" =~ ^join:[0-9a-f]{32}$ ]] || die "Invalid registration gate. 登记放行编号异常。"
      registration="${id#join:}"
      IFS= read -r id || id=""
    fi
    if [ -n "$id" ]; then
      case "$id" in
        */session)
          [ "$AGENT" = codex ] && [ "$1" = run ] || die "独立控制通道仅用于 Codex"
          control=1
          id="${id%/session}" ;;
      esac
      [[ "$id" =~ ^[0-9a-f-]{36}$ ]] || die "委派编号异常"
      MOUNTS=()
      while IFS= read -r bind; do MOUNTS+=(--mount "$bind"); done
      [ "${#MOUNTS[@]}" -gt 0 ] || die "缺少已核验挂载"
      ARGS+=(--label "ccbox.grant=$id")
    fi
  } < "$ORCA_PRIV/binds"
  # A native grant and registration are independent. A team ticket already covers both.
  if [ -n "$id$registration" ]; then
    file="$CCBOX_DIR/orca/lib/launch_gate.py"
    [ -s "$file" ] && [ -f "$file" ] && [ ! -L "$file" ] || die "Missing launch gate. 缺少启动放行程序。"
    ARGS+=(--entrypoint /usr/bin/python3)
    launch_prefix=(-ISB -c "$(<"$file")" "$id" "$registration")
    if [ -n "$control" ]; then
      file="$CCBOX_DIR/orca/lib/codex_session.py"
      [ -s "$file" ] && [ -f "$file" ] && [ ! -L "$file" ] || die "未核实 Codex 会话启动器"
      # 由原 entrypoint 安装防火墙、降权并初始化后才执行，绝不挂入宿主服务或代码目录。
      launch_prefix+=(/usr/bin/python3 -ISB -c "$(<"$file")")
    fi
  fi
  rm -f "$ORCA_PRIV/binds"
}

orca_bridge() {   # $1 = run / shell。往 ARGS 里加挂载，并在后台启动桥
  local bin a note prev="" interactive=""
  local shim="$CCBOX_DIR/orca/shim" bridge="$CCBOX_DIR/orca/bridge" logdir="$CCBOX_DIR/orca/log"
  [ -n "${ORCA_TERMINAL_HANDLE:-}" ] || return 0
  case "${CCBOX_ORCA:-1}" in
    0|off|no|false) return 0 ;;
  esac
  if [ "$NET" = strict ]; then
    say "strict 模式不接 Orca 桥：容器里没有 orca 命令，这个会话不能向 Orca 汇报"
    return 0
  fi
  if [ ! -f "$shim" ] || [ -L "$shim" ] || [ ! -f "$bridge" ] || [ -L "$bridge" ]; then
    say "没接 Orca 桥：$CCBOX_DIR/orca/ 里缺 shim 或 bridge"
    return 0
  fi
  if [ ! -x "$shim" ] || [ ! -x "$bridge" ]; then
    say "没接 Orca 桥：orca/shim 和 orca/bridge 要有执行权限（chmod +x \"$CCBOX_DIR\"/orca/shim \"$CCBOX_DIR\"/orca/bridge）"
    return 0
  fi
  bin="$(command -v orca 2>/dev/null || true)"
  case "$bin" in
    /*) ;;
    *) say "没接 Orca 桥：这个终端里找不到 orca 命令"; return 0 ;;
  esac
  case "$shim$bin" in
    *,*|*\"*) say "没接 Orca 桥：路径里有逗号或引号"; return 0 ;;
  esac
  if [ -L "$logdir" ] || [ -L "$logdir/bridge.log" ] || [ -L "$logdir/bridge.log.1" ]; then
    die "拒绝向符号链接写入 Orca 日志"
  fi
  ARGS+=(--mount "type=bind,source=$shim,target=/usr/local/bin/orca,readonly")
  # 派活说明里如果写的是 Mac 上 orca 的完整路径，容器里照着敲也能找到替身
  if [ "$bin" != /usr/local/bin/orca ]; then
    ARGS+=(--mount "type=bind,source=$shim,target=$bin,readonly")
  fi
  if [ -n "$DRYRUN" ]; then
    say "（dry-run：不启动 Orca 桥）"
    return 0
  fi
  # 桥自己的临时目录在 Mac 的临时目录里，不挂进容器
  ORCA_PRIV="$(mktemp -d "${TMPDIR:-/tmp}/ccbox-orca.XXXXXX")" || { say "没接 Orca 桥：建不了临时目录"; return 0; }
  trap orca_bridge_stop EXIT
  trap 'exit 129' HUP
  trap 'exit 143' TERM
  session_mounts "$1" "$shim" "$bin"
  if [ -n "${CCBOX_TEAM_BOOT:-}" ] && [ "${#launch_prefix[@]}" -eq 0 ]; then
    die "独立启动缺少宿主放行程序"
  fi
  ARGS+=(--cidfile "$ORCA_PRIV/cid")
  # Block legacy numeric appointments before the new bridge can expose its PID.
  : > "$ORCA_PRIV/team-managed"
  # 这个会话的基本情况，给 ccbox lead 列清单用；--lead 就是启动时直接任命
  printf '%s\n' "$AGENT" "$PROJ" "$ORCA_TERMINAL_HANDLE" "$(date '+%m-%d %H:%M')" > "$ORCA_PRIV/info" 2>/dev/null || true
  if [ -n "$LEAD" ]; then : > "$ORCA_PRIV/lead"; fi
  (umask 077; mkdir -p "$logdir")
  if [ -f "$logdir/bridge.log" ] && [ "$(( $(wc -c < "$logdir/bridge.log") ))" -gt 1048576 ]; then
    mv -f "$logdir/bridge.log" "$logdir/bridge.log.1"
  fi
  (umask 077; : >> "$logdir/bridge.log")
  # 启动参数可能包含提示词或密钥，仅保留常用开关和模型编号。
  # 变量名后面紧跟全角字符时一律写成 ${名字}：Mac 自带的 bash 3.2 会把全角字符的第一个字节并进变量名
  note="模式 $1"
  if [ "$AGENT" != claude ]; then note="${note}（${AGENT}）"; fi
  note="${note}，ccbox 收到 ${#PASS[@]} 个参数："
  for a in "${PASS[@]}"; do
    case "$a" in
      --model|--force|--disable-auto-update|--dangerously-skip-permissions|--dangerously-bypass-approvals-and-sandbox)
        note="$note $a" ;;
      *)
        if [ "$prev" = --model ] && [[ "$a" =~ ^[a-zA-Z0-9_./:@+-]{1,120}$ ]]; then
          note="$note $a"
        else
          note="$note <${#a} 字>"
        fi ;;
    esac
    prev="$a"
  done
  # 桥要放进它自己的进程组（set -m 期间启动的后台任务各自成组）。Orca 往终端里打任务之前
  # 会看前台进程组里是什么程序，看到 shell 就不打（agent_not_in_foreground）；桥是个 bash 脚本，
  # 留在前台进程组里就可能被当成那个 shell。disown：它的结束不归这个脚本管，也不要任何提示。
  if [ "$TTY" = -it ]; then interactive="$1"; fi
  set -m 2>/dev/null || true
  CCBOX_ORCA_FOREGROUND="${orca_foreground:-}" \
  CCBOX_JOIN_GATE="$registration" CCBOX_TEAM_MANUAL="$MANUAL" CCBOX_TEAM_ISOLATED="$ISOLATED" \
  CCBOX_ORCA_COMMON="${GIT_COMMON:-}" CCBOX_ORCA_BIN="$bin" CCBOX_ORCA_LOG="$logdir/bridge.log" CCBOX_ORCA_LEAD_AGENTS="$ORCA_LEAD_AGENTS" \
    "$bridge" "$ORCA_PRIV" "$PROJ" "$note" "$interactive" </dev/null >/dev/null 2>&1 &
  ORCA_BRIDGE_PID=$!
  set +m 2>/dev/null || true
  disown "$ORCA_BRIDGE_PID" 2>/dev/null || true
  if [ "${#launch_prefix[@]}" -gt 0 ]; then
    say "Orca bridge starting. Waiting for registration. / Orca 桥正在启动，等待宿主登记。"
  elif [ -n "$interactive" ]; then
    say "Outside managed mode. Use the worktree root for registration. / 当前不受管，如需登记请在工作树根目录启动。"
  fi
}

# ---- 让 Orca 认得出终端前台是哪个 agent
#
# Orca 往一个终端里打任务（派活的说明、叫醒）之前，要先认出那里跑着的是 agent，靠的是终端前台
# 进程的名字；认不出就拒绝（agent_not_in_foreground、agent_unconfigured）。容器里的 agent 在 Mac
# 这边看到的只是 ccbox（bash）和 docker，两个名字它都不认，bash 还会被当成「前台是 shell」。
# 办法：把 docker 命令行程序复制一份，文件名就叫 agent 的名字，用它来启动容器。
# 这份副本只有 Docker 更新之后才会重新复制（几十 MB）。
#
# 副本放在哪也有讲究：路径里不能有空白。Orca 有一处是拿 ps 给出的整条命令行来认 agent 的，按空白切开、
# 取第一段的文件名。安装路径没有空白时，副本放在受保护的 orca/as/ 下。
# 有空白时，在 Mac 上改放到家目录的缓存目录（~/Library 同样不让挂进容器）。
# 两处都有空白就只能放在自己目录下，并提示一句。
orca_front_dir() {
  local d="$CCBOX_DIR/orca/as"
  case "$d" in
    *[[:space:]]*)
      if [ "$(uname -s 2>/dev/null)" = Darwin ]; then
        case "$HOME" in
          *[[:space:]]*) ;;
          /*) d="$HOME/Library/Caches/ccbox/as" ;;
        esac
      fi ;;
  esac
  printf '%s' "$d"
}
orca_front() {
  local src link dst dir
  dir="$(orca_front_dir)"
  FRONT=docker
  src="$(command -v docker 2>/dev/null || true)"
  case "$src" in /*) ;; *) return 0 ;; esac
  while [ -L "$src" ]; do            # docker 通常是个软链接，找到真正的程序文件
    link="$(readlink "$src")"
    case "$link" in
      /*) src="$link" ;;
      *) src="$(dirname "$src")/$link" ;;
    esac
  done
  [ -f "$src" ] || return 0
  dst="$dir/$AGENT_BIN"
  if [ ! -f "$dst" ] || [ -L "$dst" ] || ! cmp -s "$src" "$dst"; then
    # 先写到临时名字再改名：直接覆盖一个签过名的程序，macOS 会拒绝运行它
    if mkdir -p "$dir" 2>/dev/null && cp -f "$src" "$dst.new.$$" 2>/dev/null \
        && chmod 755 "$dst.new.$$" && mv -f "$dst.new.$$" "$dst"; then
      :
    else
      rm -f "$dst.new.$$" 2>/dev/null
      say "没能在 $dir 里准备好名为 ${AGENT_BIN} 的 docker 副本；Orca 可能认不出这个终端里的 agent，派活时不往里打任务"
      return 0
    fi
  fi
  case "$dst" in
    *[[:space:]]*) say "docker 副本的路径里有空格（${dst}）：Orca 可能把这个终端里的 agent 认成别的（比如图标显示成 Claude）" ;;
  esac
  FRONT="$dst"
}
