# shellcheck shell=bash
# ---- 子命令
cmd_image() {
  local module
  for module in image.py image_sources.py image_probe.py image_layers.py image_ui.py; do
    [ -f "$CCBOX_DIR/lib/$module" ] && [ ! -L "$CCBOX_DIR/lib/$module" ] || die "镜像管理模块异常"
  done
  /usr/bin/python3 -ISB -X utf8 "$CCBOX_DIR/lib/image.py" "$@"
}

# Check reviewed tags and full IDs before unattended launches.
check_image_volume() {
  local pinned
  local native_options=()
  if [ "${1:-}" = run ] && [ -n "${ORCA_TERMINAL_HANDLE:-}" ] && [ -z "${CCBOX_TEAM_BOOT:-}" ]; then
    native_options+=(--native)
    # The helper's stdout is captured, so use the launcher's original TTY pair.
    if [ "$TTY" = -it ]; then
      local CCBOX_ORCA_BIN
      CCBOX_ORCA_BIN="$(command -v orca 2>/dev/null || true)"
      case "$CCBOX_ORCA_BIN" in /*) ;; *) die "找不到 Orca，无法核对终端派发归属" ;; esac
      export CCBOX_ORCA_BIN
      native_options+=(--orca-tty)
    fi
  fi
  [ -z "$DRYRUN" ] || return 0
  if [ -e "$HOME/.config/ccbox/image" ] || [ -L "$HOME/.config/ccbox/image" ]; then
    pinned="$(cmd_image check-volume "$AGENT" "$HOME_VOL" "${native_options[@]}")" || die "未能确认镜像和配置卷"
    if [[ "$pinned" == foreground:sha256:* ]]; then
      orca_foreground=1
      pinned="${pinned#foreground:}"
    fi
    [ "$pinned" = "$IMAGE" ] || [[ "$pinned" =~ ^sha256:[a-f0-9]{64}$ ]] || die "镜像编号无效"
    IMAGE="$pinned"
  fi
}

cmd_build() {
  # 可选安装器只接收明确提供的摘要，禁止从宿主环境隐式取值。
  local item pending="" value
  for item in "${PASS[@]}"; do
    if [ -n "$pending" ]; then
      pending=""
      value="$item"
    else
      case "$item" in
        --build-arg) pending=1; continue ;;
        --build-arg=*) value="${item#--build-arg=}" ;;
        *) continue ;;
      esac
    fi
    case "${value%%=*}" in
      AGY_INSTALLER_SHA256|CURSOR_INSTALLER_SHA256)
        [[ "$value" =~ ^(AGY|CURSOR)_INSTALLER_SHA256=[0123456789abcdef]{64}$ ]] ||
          die "${value%%=*} 需要显式提供独立核验的 64 位小写十六进制摘要，不安装此客户端时请省略该参数" ;;
    esac
  done
  # Reject extra output destinations, including combined short options, before Docker runs.
  local staging arg
  for arg in "${PASS[@]}"; do
    case "$arg" in
      --tag|--tag=*|--output|--output=*|--push|--push=*)
        die "完整构建只允许一个本地目标，请用 CCBOX_IMAGE 设置空闲标签" ;;
      --*|-q|-f*|-m*|-c*) ;;
      -?*) die "请用单独的长选项，完整构建不接受组合短参数或额外标签" ;;
    esac
  done
  need_docker
  if [ -n "$DRYRUN" ]; then
    staging="$IMAGE"
  else
    staging="$(cmd_image new-tag)" || die "无法核实引擎和空闲标签，未开始构建"
    [[ "$staging" =~ ^ccbox:initial-[0-9a-f]{24}$ ]] || die "临时构建标签无效"
  fi
  say "构建镜像 ${IMAGE}。第一次要下载不少东西，大概十来分钟……"
  docker_ build --pull -t "$staging" --build-arg "CC_CACHEBUST=$(date +%Y%m%d%H%M%S)" "${PASS[@]}" "$CCBOX_DIR"
  if [ -z "$DRYRUN" ]; then
    cmd_image publish-initial "$staging" || die "未能确认目标标签，请核对 ${IMAGE} 和临时标签 ${staging}"
  fi
  ensure_network
  say "构建完成。默认包含 Claude Code 和 Codex。agy、Cursor 仅在传入相应安装器的已审核摘要时加入。"
  say "先核对 ccbox.agents 标签，在空项目里用 --isolated 和 -- --version 检查，再按需登录。"
}

cmd_login() {
  set_project
  need_docker
  ensure_ready
  base_args login
  tty_flag
  local command=("$AGENT_BIN")
  if [ "$AGENT" != claude ]; then command+=(login); fi
  case "$AGENT" in
    codex)
      # 容器里没有浏览器，也收不到浏览器登录的回调，所以默认用设备码登录。
      # 想换别的登录方式：ccbox login --agent codex -- <codex login 的参数>
      say "用设备码登录 Codex：终端里会出现一个网址和一次性代码，在 Mac 的浏览器里打开网址、登录、输入代码。"
      say "如果提示账号不允许设备码登录：先到 ChatGPT 的 设置 → 账户安全与登录 里打开设备码登录，再运行一次。"
      if [ ${#PASS[@]} -eq 0 ]; then PASS=(--device-auth); fi
      ;;
    agy)
      # agy 在容器里（没有系统钥匙串）把登录信息存成文件，放在 ~/.gemini/antigravity-cli/ 下，也就是卷里。
      # agy login --no-browser 不开浏览器，也不用本机回调：它打印网址，再从终端读回代码。
      # 想换别的登录方式：ccbox login --agent agy -- <agy login 的参数>
      say "登录 agy：终端里会出现一个 Google 的登录网址，在 Mac 的浏览器里打开并授权，"
      say "再把网页上给的代码粘回这里，回车。"
      say "如果提示没有 login 这个命令（agy 版本太旧）：改成在项目目录里运行 ccbox --agent agy，在它的界面里登录。"
      if [ ${#PASS[@]} -eq 0 ]; then PASS=(--no-browser); fi
      ;;
    cursor)
      # 容器里没有系统钥匙串，镜像里设了 AGENT_CLI_CREDENTIAL_STORE=file，登录信息存成文件，落在卷里。
      # NO_OPEN_BROWSER=1（也在镜像里设了）让它只打印网址，不去开浏览器。
      # 想换别的登录方式：ccbox login --agent cursor -- <cursor-agent login 的参数>
      say "登录 Cursor：终端里会出现一个网址，在 Mac 上登录过 Cursor 的浏览器里打开并确认，终端这边会自己完成。"
      ;;
    *)
      say "选用 Claude 账号登录。终端里会出现一个网址（也可以按 c 复制），在 Mac 的浏览器里打开并授权，"
      say "仅把代码粘回自己的登录终端。此镜像默认 bypassPermissions，会跳过逐项审批。只在已核实的环境中继续。"
      say "目录信任和 Remote Control 请分别决定。新配置默认不自动连接，可用 /rc 或 /remote-control 主动开启。登录好后用 /exit 退出。"
      ;;
  esac
  docker_ run --rm "$TTY" --detach-keys "$DETACH_KEYS" "${ARGS[@]}" \
    -w /home/dev "$IMAGE" "${command[@]}" "${PASS[@]}"
}

# 前台 Agent 和调试 shell 共用同一个容器准备流程。
cmd_interactive() {
  local mode="$1" binary="$2" orca_foreground=""
  local launch_prefix=()
  set_project
  if [ -n "${ORCA_TERMINAL_HANDLE:-}" ]; then session_check_workspace "$mode"; fi
  project_mounts
  need_docker
  ensure_ready
  tty_flag
  if [ "$mode" = run ] && { [ "$TTY" != -it ] || [ -n "${ORCA_TERMINAL_HANDLE:-}${CCBOX_TEAM_BOOT:-}" ] || [ "${CCBOX_ORCA:-}" = 1 ]; }; then
    check_image_volume run
  fi
  base_args "$mode"
  if [ "$mode" = run ] && [ "$AGENT" = codex ] && [ "$TTY" = -it ]; then
    if [ -z "$CODEX_ISOLATION" ]; then
      CODEX_ISOLATION="$(/usr/bin/python3 -ISB -X utf8 "$CCBOX_DIR/orca/lib/org_cli.py" isolation)" ||
        die "读取 Codex 后台设置失败，未启动"
    fi
    ARGS+=(-e "CCBOX_CODEX_ISOLATION=$CODEX_ISOLATION")
  fi
  session_prepare "$mode"
  # A missing bridge, a disabled integration or an early return must not
  # let an independent launch run outside its one-use authorization gate.
  [ -z "${CCBOX_TEAM_BOOT:-}" ] || [ "${#launch_prefix[@]}" -gt 0 ] ||
    die "独立启动或续接缺少宿主放行程序"
  if [ "$mode" = run ] && [ "$AGENT" = claude ] && [ -z "$DRYRUN" ] && [ "${#launch_prefix[@]}" -eq 0 ]; then
    local option
    for option in "${PASS[@]}"; do
      case "$option" in
        --) break ;;
        --resume|--resume=*|-r|-r=*|-c|--continue)
          say "Unmanaged resume. Check the original terminal to avoid concurrent history writes. / 非受管恢复无法排重，请核对原终端，避免共写历史。"
          break ;;
      esac
    done
  fi
  local run_args=(run --rm "$TTY" --detach-keys "$DETACH_KEYS" "${ARGS[@]}" "${MOUNTS[@]}"
                  -w "$PROJ" "$IMAGE" "${launch_prefix[@]}" "$binary" "${PASS[@]}")
  if [ -n "$FRONT" ]; then
    trap - EXIT HUP TERM
    exec "$FRONT" "${run_args[@]}"
  fi
  docker_ "${run_args[@]}"
}

cmd_serve() {
  [ "$AGENT" = claude ] || die "serve（Remote Control 后台服务）只支持 claude"
  set_project
  project_mounts
  need_docker
  ensure_ready
  if [ -z "$DRYRUN" ] && docker container inspect "$SERVE_NAME" >/dev/null 2>&1; then
    die "这个项目的后台服务已经在了（${SERVE_NAME}）。看状态用 ccbox logs；要重开先 ccbox stop"
  fi
  check_image_volume
  base_args serve
  # 先停在前台：第一次可能要回答「信任这个目录」「Enable Remote Control」。
  # 看到连接信息后按 Ctrl-] 两次，容器转到后台继续跑；之后随 Docker Desktop 自动恢复。
  if [ -t 0 ] && [ -t 1 ]; then RUNMODE="-it"; else RUNMODE="-dit"; fi
  say "你已选择 Remote Control 后台服务 ${SERVE_NAME}。它允许远程操作项目并使用 bypassPermissions，容器可自动重启。"
  say "信任目录和远程访问请分别核实，按需要决定。要保留连接，可按 Ctrl-] 两次转入后台。结束服务请用 ccbox stop。"
  # --stop-signal SIGINT：ccbox stop 时发的信号和按 Ctrl-C 一样，服务会先跟 Anthropic 注销再退出，
  # 手机上马上显示离线
  if docker_ run "$RUNMODE" --name "$SERVE_NAME" --restart unless-stopped --detach-keys "$DETACH_KEYS" \
      --stop-signal SIGINT \
      "${ARGS[@]}" "${MOUNTS[@]}" -w "$PROJ" "$IMAGE" \
      claude remote-control --name "$(basename "$PROJ")" --permission-mode bypassPermissions "${PASS[@]}"; then
    say "后台服务在跑：${SERVE_NAME}。回到界面：ccbox attach；看日志：ccbox logs；停掉：ccbox stop"
  else
    die "后台服务没起来，看看日志：ccbox logs"
  fi
}

cmd_attach() {
  set_project
  need_docker
  say "回到后台服务的界面；按 Ctrl-] 两次离开（服务继续跑）。"
  docker_ attach --detach-keys "$DETACH_KEYS" "$SERVE_NAME"
}

cmd_logs() {
  set_project
  need_docker
  docker_ logs -f --tail 200 "$SERVE_NAME"
}

cmd_stop() {   # 先正常停止（给服务时间注销 Remote Control），再删除容器
  local ids
  need_docker
  if [ "${PASS[0]:-}" = "--all" ]; then
    if [ -n "$DRYRUN" ]; then
      docker_ ps -aq --filter label=ccbox=1
      say "dry-run：实际执行时会停止并删除所有匹配容器"
      return 0
    fi
    ids="$(docker ps -aq --filter label=ccbox=1)"
    if [ -z "$ids" ]; then
      say "没有 ccbox 容器"
      return 0
    fi
    say "正在停止所有 ccbox 容器……"
    # shellcheck disable=SC2086  # 故意按空格拆成多个容器 ID
    docker_ stop -t 15 $ids >/dev/null 2>&1 || true
    # shellcheck disable=SC2086
    docker_ rm -f $ids >/dev/null
    say "已停掉所有 ccbox 容器"
  else
    set_project
    if [ -z "$DRYRUN" ] && ! docker container inspect "$SERVE_NAME" >/dev/null 2>&1; then
      die "这个目录没有后台服务（${SERVE_NAME}）。用 ccbox ps 看看服务在哪个目录"
    fi
    say "正在停止 ${SERVE_NAME}……"
    docker_ stop -t 15 "$SERVE_NAME" >/dev/null 2>&1 || true
    docker_ rm -f "$SERVE_NAME" >/dev/null
    say "已停掉 $SERVE_NAME"
  fi
}

cmd_ps() {
  need_docker
  docker_ ps -a --filter label=ccbox=1 \
    --format 'table {{.Names}}\t{{.Status}}\t{{.Label "ccbox.mode"}}\t{{.Label "ccbox.agent"}}\t{{.Label "ccbox.project"}}'
}

cmd_uninstall() {
  local ans ids vols
  need_docker
  if [ -n "$DRYRUN" ]; then
    docker_ ps -aq --filter label=ccbox=1
    docker_ image rm "$IMAGE"
    docker_ network rm "$NETWORK"
    docker_ volume ls -q --filter label=ccbox=1
    say "dry-run：未查询或删除任何资源。实际执行时另行询问是否删除卷。"
    return 0
  fi
  echo "确认无容器及恢复依赖后，移除镜像引用 ${IMAGE} 和网络 ${NETWORK}。候选和回退标签保留。"
  printf '继续吗？[y/N] '
  read -r ans
  case "$ans" in y|Y) ;; *) echo "已取消"; return 0 ;; esac
  cmd_image check-removal || die "引用检查未通过，未执行卸载"
  ids="$(docker ps -aq --filter label=ccbox=1)"
  [ -z "$ids" ] || die "容器清单已变化，未删除镜像"
  docker image rm "$IMAGE" >/dev/null || die "镜像删除失败。请保留旧镜像、候选和回退标签，核对 image status"
  docker network rm "$NETWORK" >/dev/null 2>&1 || true
  echo "已删除指定镜像引用，候选和回退标签保留。"
  vols="$(docker volume ls -q --filter label=ccbox=1 | tr '\n' ' ')"
  if [ -n "$vols" ]; then
    echo "这些卷里存着登录信息、设置和会话记录：$vols"
    printf '也删掉吗？[y/N] '
    read -r ans
    case "$ans" in
      y|Y)
        cmd_image check-volumes || die "仍有恢复依赖或容器，未删除卷"
        # shellcheck disable=SC2086  # 故意按空格拆开
        docker volume rm $vols >/dev/null
        echo "卷已删除。" ;;
      *) echo "卷保留。" ;;
    esac
  fi
  echo "最后请手动删掉 ~/.local/bin/ccbox；不要的话再删掉 $CCBOX_DIR"
}
