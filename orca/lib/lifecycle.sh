# shellcheck shell=bash
# 空输出仅在查询成功时代表无匹配。只接受唯一、完整的容器 ID。
docker_ids() {
  local found
  found="$("$DOCKER" ps -q --no-trunc --filter "label=ccbox=1" \
    --filter "label=ccbox.orca.terminal=$1" 2>/dev/null)" || return 1
  [ -n "$found" ] || return 0
  case "$found" in *[!a-f0-9]*) return 2 ;; esac
  [ "${#found}" -eq 64 ] || return 2
  printf '%s' "$found"
}

container_note() {
  NOTES="${NOTES}ccbox: $1
"
  log "确认容器：${OWN_DISPATCH} $1"
}

OWN_WHY=""
OWN_TERM=""
OWN_PRE_IDS=""
OWN_PRE_OK=0
OWN_RUN=""
OWN_STATE=""
own_check() {   # $1 = 派发编号。0 = 它所在的 Run 由本终端协调；顺带记下 worker 的终端和容器
  local d="$1" run coord
  OWN_WHY=""
  OWN_TERM=""
  OWN_PRE_IDS=""
  OWN_PRE_OK=0
  OWN_RUN=""
  OWN_STATE=""
  OWN_AUTO_RELEASE=0
  OWN_RETAINED_STOP=0
  [ -n "$HANDLE" ] || { OWN_WHY="这个终端没有 ORCA_TERMINAL_HANDLE，没法核对"; return 1; }
  orca_json "$PRIV/own-w.json" orchestration worker-show --dispatch "$d" --json --full
  [ "$RC" -eq 0 ] || { OWN_WHY="Orca 查不到这个派发（worker-show 退出码 ${RC}）"; return 1; }
  [ "$(jget "$PRIV/own-w.json" result.dispatch.id)" = "$d" ] || { OWN_WHY="派发回执的编号与请求不符"; return 1; }
  run="$(jget "$PRIV/own-w.json" result.dispatch.runId)" && ok_id "$run" \
    || { OWN_WHY="看不出这个派发属于哪个 Run"; return 1; }
  orca_json "$PRIV/own-r.json" orchestration run-show --id "$run" --json --full
  [ "$RC" -eq 0 ] || { OWN_WHY="Orca 查不到 Run ${run}（run-show 退出码 ${RC}）"; return 1; }
  [ "$(jget "$PRIV/own-r.json" result.run.id)" = "$run" ] || { OWN_WHY="Run 回执的编号与请求不符"; return 1; }
  coord="$(jget "$PRIV/own-r.json" result.run.coordinator_handle)" || coord=""
  if [ -z "$coord" ] || [ "$coord" != "$HANDLE" ]; then
    OWN_WHY="这个派发在 Run ${run} 里，那个 Run 不是由这个终端协调的。只能管自己派出去的 worker；别的请用户在 Mac 上处理"
    return 1
  fi
  OWN_TERM="$(jget "$PRIV/own-w.json" result.terminalResource.terminalHandle)" \
    || OWN_TERM="$(jget "$PRIV/own-w.json" result.worker.agentTerminalHandle)" || OWN_TERM=""
  case "$OWN_TERM" in ''|*[!A-Za-z0-9_.:-]*) OWN_TERM="" ;; esac
  OWN_RUN="$run"
  [ -z "$OWN_TERM" ] || [ "$OWN_TERM" != "$HANDLE" ] || { OWN_WHY="拒绝操作领导自己的终端"; return 1; }
  local w="$PRIV/own-w.json"
  OWN_RESOURCE="$(jget "$w" result.terminalResource.id)" || OWN_RESOURCE=""
  OWN_ENDPOINT="$(jget "$w" result.terminalResource.endpointId)" || OWN_ENDPOINT=""
  OWN_INSTANCE="$(jget "$w" result.terminalResource.endpointIncarnation)" || OWN_INSTANCE=""
  OWN_STATE="$(jget "$w" result.worker.state)" || OWN_STATE=""
  if [ "$OWN_SUB" = worker-stop ]; then
    if [ "$(jget "$w" result.terminalResource.retainedReason)" = user_kept ]; then
      OWN_WHY="用户在 Orca 里选择保持打开，拒绝停止这个 worker"
      return 1
    fi
    # 已结算的派发仍可能递归停止后代。组织桥在 begin 和 stop-issue 拦截，不能用停止来探测。
    case "$OWN_STATE" in
      succeeded|failed|abandoned) ;;
      stopped)
        if requested_retention "$w"; then OWN_RETAINED_STOP=1; fi ;;
      *)
        same_terminal "$w" && [ "$(jget "$w" result.terminalResource.ownershipState)" = owned ] ||
          { OWN_WHY="无法确认这个 worker 独占原终端，拒绝停止"; return 1; }
        case "$OWN_STATE" in
          active|ready) if requested_retention "$w"; then OWN_AUTO_RELEASE=1; fi ;;
        esac ;;
    esac
  fi
  if [ -n "$OWN_TERM" ] && [ "$OWN_SUB" != worker-keep-open ] && [ "$OWN_SUB" != send ]; then
    if OWN_PRE_IDS="$(docker_ids "$OWN_TERM")"; then OWN_PRE_OK=1; fi
  fi
  return 0
}

# 所有自动操作都绑定完整的派发、Run、终端和原容器，不能追随交接后的新 owner。
same_terminal() {
  local w="$1" observed worker_dispatch resource endpoint instance
  # jget 失败也可能没有输出。先验证原快照，再要求本次三项读取均成功。
  # 实例串包含工作树的实际路径，允许空格、中文和路径分隔符。
  ok_id "$OWN_RESOURCE" && ok_id "$OWN_ENDPOINT" || return 1
  case "$OWN_INSTANCE" in
    *[[:cntrl:]]*) return 1 ;;
    *[![:space:]]*) ;;
    *) return 1 ;;
  esac
  resource="$(jget "$w" result.terminalResource.id)" &&
    endpoint="$(jget "$w" result.terminalResource.endpointId)" &&
    instance="$(jget "$w" result.terminalResource.endpointIncarnation)" &&
    [ "$resource" = "$OWN_RESOURCE" ] && [ "$endpoint" = "$OWN_ENDPOINT" ] &&
    [ "$instance" = "$OWN_INSTANCE" ] || return 1
  [ -n "$OWN_TERM" ] &&
    [ "$(jget "$w" result.dispatch.runId)" = "$OWN_RUN" ] &&
    [ "$(jget "$w" result.dispatch.id)" = "$OWN_DISPATCH" ] &&
    [ "$(jget "$w" result.terminalResource.ownerDispatchId)" = "$OWN_DISPATCH" ] &&
    [ "$(jget "$w" result.terminalResource.terminalHandle)" = "$OWN_TERM" ] &&
    [ "$(jget "$w" result.worker.agentTerminalHandle)" = "$OWN_TERM" ] &&
    [ -z "$(jget "$w" result.handedOnTo)" ] || return 1
  worker_dispatch="$(jget "$w" result.worker.dispatchId)" || worker_dispatch=""
  [ -z "$worker_dispatch" ] || [ "$worker_dispatch" = "$OWN_DISPATCH" ] || return 1
  observed="$(jget "$w" result.observation.terminalHandle)" || observed=""
  [ -z "$observed" ] || [ "$observed" = "$OWN_TERM" ]
}

# 1.4.310 会对已经退出的终端返回 identity_changed。只能用原实例的退出
# 记录佐证自然退出，不能凭这个状态执行 docker stop。查询内容不返回容器。
original_terminal_exited() {
  [ -n "$OWN_RESOURCE" ] && [ -n "$OWN_ENDPOINT" ] && [ -n "$OWN_INSTANCE" ] &&
    terminal_exited "$OWN_TERM" "$OWN_ENDPOINT" "$OWN_INSTANCE"
}

requested_retention() {
  [ "$(jget "$1" result.terminalResource.ownershipState)" = owned ] &&
    [ "$(jget "$1" result.terminalResource.releaseState)" = retained ] &&
    [ "$(jget "$1" result.terminalResource.retainedReason)" = user_requested ]
}

refresh_owner() {
  local w="$PRIV/own-w.json" r="$PRIV/own-r.json"
  orca_json "$r" orchestration run-show --id "$OWN_RUN" --json --full
  [ "$RC" -eq 0 ] &&
    [ "$(jget "$r" result.run.id)" = "$OWN_RUN" ] &&
    [ "$(jget "$r" result.run.coordinator_handle)" = "$HANDLE" ] || return 1
  orca_json "$w" orchestration worker-show --dispatch "$OWN_DISPATCH" --json --full
  [ "$RC" -eq 0 ] && same_terminal "$w" && is_lead
}

# stop 与 release 是两个独立的 Orca 请求。只有原先就由本次派发要求保留、
# 已停止且仍由它独占的终端才可补发一次 release，不重试不确定的操作。
release_after_stop() {
  local w="$PRIV/own-w.json" ids
  [ "$OWN_AUTO_RELEASE" = 1 ] && [ "$OWN_PRE_OK" = 1 ] && [ -n "$OWN_PRE_IDS" ] &&
    refresh_owner && requested_retention "$w" &&
    [ "$(jget "$w" result.worker.state)" = stopped ] || return 1
  ids="$(docker_ids "$OWN_TERM")" || return 1
  case "$(jget "$w" result.observation.status)" in
    live) [ "$ids" = "$OWN_PRE_IDS" ] || return 1 ;;
    missing|exited) [ -z "$ids" ] || [ "$ids" = "$OWN_PRE_IDS" ] || return 1 ;;
    identity_changed) [ -z "$ids" ] && original_terminal_exited || return 1 ;;
    *) return 1 ;;
  esac
  check_binding supplement "$OWN_DISPATCH" && is_lead && stop_check supplement || return 1
  if [ -n "${TEAM:-}" ]; then
    local release_key
    release_key="$(cat "$PRIV/err")"
    ok_id "$release_key" || return 1
    orca_json "$PRIV/release.json" orchestration worker-release --dispatch "$OWN_DISPATCH" --retry-request "$release_key" --json --full
  else
    orca_json "$PRIV/release.json" orchestration worker-release --dispatch "$OWN_DISPATCH" --json --full
  fi
  [ "$RC" -eq 0 ] || return 1
  container_note "派发已停止，已追加一次 worker-release，正在核对终端和容器。"
}

closed_terminal() {
  local w="$PRIV/own-w.json" state obs
  case "$(jget "$w" result.terminalResource.ownershipState)" in
    owned|released) ;;
    *) return 1 ;;
  esac
  [ "$(jget "$w" result.terminalResource.retainedReason)" != user_kept ] || return 1
  state="$(jget "$w" result.terminalResource.releaseState)" || return 1
  obs="$(jget "$w" result.observation.status)" || return 1
  case "$obs" in
    exited|missing) ;;
    identity_changed)
      [ "$1" = confirm ] && [ "$state" = released ] &&
        [ "$(jget "$w" result.terminalResource.ownershipState)" = released ] &&
        original_terminal_exited || return 1 ;;
    *) return 1 ;;
  esac
  if [ "$OWN_SUB" = worker-stop ]; then
    [ "$(jget "$w" result.worker.state)" = stopped ] || return 1
  fi
  case "$state" in
    released) return 0 ;;
    not_requested) [ "$OWN_SUB" = worker-stop ] && [ "$OWN_AUTO_RELEASE" != 1 ] ;;
    *) return 1 ;;
  esac
}

# Commit the exact terminal and container we just checked before any mutation.
prepare_stop() {
  case "$OWN_SUB" in worker-stop|worker-release) ;; *) return 0 ;; esac
  if [ -z "${TEAM:-}" ]; then
    [ ! -f "$PRIV/team-managed" ] && return 0
    OWN_WHY="未登记当前任命，禁止回收"
    return 1
  fi
  if ! team_tool stop-issue "$PRIV" "$OWN_SUB" "$OWN_DISPATCH" "$OWN_TERM" "$OWN_RESOURCE" \
      "$OWN_INSTANCE" "$OWN_PRE_IDS" "$OWN_AUTO_RELEASE" > "$PRIV/err" 2>&1; then
    OWN_WHY="Stop/release not sent. 回收未执行。$(head -c 1024 "$PRIV/err")"
    return 1
  fi
  local key
  key="$(cat "$PRIV/err")"
  ok_id "$key" || { OWN_WHY="回收请求号不明，请复核原操作"; return 1; }
  FINAL=(orchestration "$OWN_SUB" --dispatch "$OWN_DISPATCH" --retry-request "$key" --environment local --json --full)
}

stop_check() {
  [ -n "${TEAM:-}" ] || return 0
  team_tool stop-check "$PRIV" "$1" > "$PRIV/err" 2>&1 || {
    container_note "Original request pending. Do not resend. 回收待复核。$(head -c 1024 "$PRIV/err") 请 Owner 执行 ccbox lead stop-check $(cat "$PRIV/team-id")，勿重试。"
    CONFIRM_RC=75
    return 1
  }
}

CONFIRM_WAIT="${CCBOX_ORCA_CONFIRM_WAIT:-20}"
confirm_worker_container() {
  if [ -n "${TEAM:-}" ]; then
    if [ "$RC" != 0 ]; then
      CONFIRM_RC=75
      container_note "Receipt unknown. Do not resend. 原请求回执不明。请用 orca team stop-check，必要时请 Owner 执行 ccbox lead stop-check $(cat "$PRIV/team-id")，勿重试。"
      return 0
    fi
    stop_check receipt || return 0
  fi
  confirm_primary_container
  stop_check "$CONFIRM_RC" || return 0
}

confirm_primary_container() {
  local st obs ids owner why i=0 stop_rc=0 attempted=0 w="$PRIV/own-w.json"
  if [ "$RC" != 0 ]; then
    container_note "Orca 回收命令未成功，未主动停止容器。"
    return 0
  fi
  if [ "$OWN_SUB" = worker-stop ]; then
    case "$OWN_STATE" in
      succeeded|failed)
        NOTES="${NOTES}ccbox: 这个 worker 已经干完（${OWN_STATE}），worker-stop 不会关它的终端。要回收用 orca orchestration worker-release --dispatch ${OWN_DISPATCH}。
"
        return 0 ;;
    esac
  fi
  # 不覆盖原始 stdout 或 Orca 错误码。对在途 stop，确认关闭前不报告成功。
  case "$OWN_SUB/$OWN_STATE" in
    worker-stop/active|worker-stop/ready) CONFIRM_RC=75 ;;
  esac
  if [ "$OWN_RETAINED_STOP" = 1 ]; then
    CONFIRM_RC=75
    container_note "派发此前已停止但终端仍保留，请先核对是否需要 worker-release。"
  fi
  [ -n "$OWN_TERM" ] || { NOTES="${NOTES}ccbox: 没拿到这个 worker 的终端编号，没法确认它的容器。
"; return 0; }
  while :; do
    orca_json "$PRIV/own-w.json" orchestration worker-show --dispatch "$OWN_DISPATCH" --json --full
    if [ "$RC" -ne 0 ]; then
      container_note "Orca 状态查询失败，无法确认容器，未主动停止。"
      return 0
    fi
    st="$(jget "$PRIV/own-w.json" result.terminalResource.releaseState)" || st=""
    obs="$(jget "$PRIV/own-w.json" result.observation.status)" || obs=""
    case "$st/$obs" in
      requested/*|releasing/*|released/live)
        [ "$i" -lt 15 ] || break
        sleep 1; i=$((i + 1)); continue ;;
      retained/*)
        if [ "$attempted" = 0 ] && [ "$OWN_AUTO_RELEASE" = 1 ] &&
           same_terminal "$w" && requested_retention "$w" &&
           [ "$(jget "$w" result.worker.state)" = stopped ]; then
          attempted=1
          if ! release_after_stop; then
            container_note "追加回收的归属复核或 worker-release 失败，未主动停止容器。"
            return 0
          fi
          continue
        fi ;;
    esac
    break
  done
  i=0
  owner="$(jget "$w" result.terminalResource.ownerDispatchId)" || owner=""
  why="$(jget "$w" result.terminalResource.retainedReason)" || why=""
  if [ -n "$owner" ] && [ "$owner" != "$OWN_DISPATCH" ] && ok_id "$owner"; then
    NOTES="${NOTES}ccbox: 这个 worker 的终端已经交给后续派发 ${owner}（发过后续任务），这次没关它。要回收请对 ${owner} 运行 worker-release。
"
    log "确认容器：${OWN_DISPATCH} 的终端现在归 ${owner}，不动容器"
    return 0
  fi
  if [ "$st" = retained ] && [ "$why" = user_kept ]; then
    NOTES="${NOTES}ccbox: 用户在 Orca 里给这个 worker 点了「保持打开」，Orca 不让领导关它。这是用户的决定，不要再试。
"
    log "确认容器：终端 ${OWN_TERM} 被用户保持打开，不动容器"
    return 0
  fi
  case "$st/$obs" in
    retained/*|*/live) container_note "终端仍保留或在使用中，未主动停止容器。"; return 0 ;;
    released/*|not_requested/exited|not_requested/missing) ;;
    *) container_note "终端状态尚未确认，未主动停止容器。"; return 0 ;;
  esac
  if ! same_terminal "$w" || ! closed_terminal confirm || ! is_lead; then
    container_note "未确认原派发的终端归属与关闭状态，未主动停止容器。"
    return 0
  fi
  if [ "$OWN_PRE_OK" != 1 ]; then
    container_note "操作前 Docker 查询失败或标签匹配不唯一，无法确认容器，未主动停止。"
    return 0
  fi
  if [ -z "$OWN_PRE_IDS" ]; then
    container_note "没找到这个终端还在运行的容器。旧容器可能没有这个标签，无法确认。"
    return 0
  fi
  while :; do
    if ! ids="$(docker_ids "$OWN_TERM")"; then
      container_note "Docker 查询失败或标签匹配不唯一，无法确认容器，未主动停止。"
      return 0
    fi
    if [ -z "$ids" ]; then
      CONFIRM_RC=0
      container_note "已确认：操作前的容器已不在该终端的运行列表中。"
      return 0
    fi
    if [ "$ids" != "$OWN_PRE_IDS" ]; then
      container_note "终端关联的容器已变化，未停止新容器。"
      return 0
    fi
    [ "$i" -lt "$CONFIRM_WAIT" ] || break
    sleep 1
    i=$((i + 1))
  done
  if [ "$obs" = identity_changed ] || ! refresh_owner || ! closed_terminal stop; then
    container_note "复核未通过，无法确认终端归属与关闭状态，未主动停止容器。"
    return 0
  fi
  if ! check_binding fence "$OWN_DISPATCH" || ! ids="$(docker_ids "$OWN_TERM")" ||
     [ "$ids" != "$OWN_PRE_IDS" ] || ! is_lead || ! stop_check docker; then
    container_note "停止前无法确认唯一的原容器，未执行 docker stop。"
    return 0
  fi
  # 始终绑定操作前的完整 ID。最后一次查询之后启动的替代容器也不能成为目标。
  "$DOCKER" stop -t 10 "$OWN_PRE_IDS" >/dev/null 2>&1 || stop_rc=$?
  if ! ids="$(docker_ids "$OWN_TERM")"; then
    container_note "docker stop 返回 $stop_rc，后续查询失败或匹配不唯一，无法确认退出。"
  elif [ "$stop_rc" -ne 0 ]; then
    container_note "docker stop 返回 $stop_rc，未确认成功，请检查原容器。"
  elif [ -z "$ids" ]; then
    CONFIRM_RC=0
    container_note "已确认：等待 ${CONFIRM_WAIT} 秒后执行了 docker stop，原容器已不在运行列表中。"
  elif [ "$ids" != "$OWN_PRE_IDS" ]; then
    container_note "docker stop 后出现新容器，未操作新容器。"
  else
    container_note "docker stop 后原容器仍在运行，请检查。"
  fi
  return 0
}
