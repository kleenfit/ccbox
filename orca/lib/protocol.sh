# shellcheck shell=bash
reply() {   # $1 请求编号，$2 退出码；正文取自 $PRIV/out、$PRIV/err
  local o e
  if [ -n "${GATED:-}" ]; then
    GATED=""
    if ! team_tool end "$PRIV" "$2" 2>> "$PRIV/err"; then
      : > "$PRIV/out"
      printf 'ccbox: 请求结果未核实，请核对原操作，禁止重发。\n' >> "$PRIV/err"
      set -- "$1" 75
    fi
  fi
  if [ -n "${TEAM:-}" ] && [ -f "$PRIV/team-unread" ]; then
    printf '\nccbox: 有团队通知或历史记录，请用 orca team inbox 查收。普通来信用 orca orchestration check。\n' >> "$PRIV/err"
  fi
  o="$(head -c "$MAX_OUT" "$PRIV/out" 2>/dev/null | b64e)"
  e="$(head -c "$MAX_OUT" "$PRIV/err" 2>/dev/null | b64e)"
  printf '%s %s O:%s E:%s\n' "$1" "$2" "$o" "$e" >&7 2>/dev/null
}

reply_deny() {   # $1 请求编号，$2 原因
  : > "$PRIV/out"
  {
    printf 'ccbox: 桥没有放行这条命令：%s\n' "$2"
    printf '已登记会话用 orca team me 核对身份，用 orca team guide 查询流程。未登记时可查看镜像内的 /opt/ccbox/guide.md（若有）。\n'
    printf '无法核实请交给 Owner 在 Mac 上复核，不要换个写法重试。\n'
  } > "$PRIV/err"
  reply "$1" 126
}

handle() {   # 处理一行请求
  local line="$1" id n i t v f size deferred="" GATED="" od=""
  T=()
  IFS=' ' read -r -a T < <(printf "%s\n" "$line")
  if [ "${T[0]:-}" != Q ]; then log "忽略一行看不懂的内容（${#line} 字节）"; return 0; fi
  id="${T[1]:-}"
  case "$id" in
    ''|*[!A-Za-z0-9]*) log "忽略：请求编号不合法"; return 0 ;;
  esac
  [ "${#id}" -le 32 ] || { log "忽略：请求编号太长"; return 0; }

  ARGS=()
  KIND=()
  n=$(( ${#T[@]} - 2 ))
  if [ "$n" -lt 1 ] || [ "$n" -gt "$MAX_ARGS" ]; then
    log "拒绝 #$id 参数个数不对（${n}）"
    reply_deny "$id" "参数个数不对（最多 $MAX_ARGS 个）"
    return 0
  fi
  f=0
  i=2
  while [ "$i" -lt "${#T[@]}" ]; do
    t="${T[$i]}"
    case "$t" in
      A:*)
        case "${t#A:}" in
          *[!A-Za-z0-9+/=]*) log "拒绝 #$id 参数编码不对"; reply_deny "$id" "参数编码不对"; return 0 ;;
        esac
        v="$(printf '%s' "${t#A:}" | b64d && printf x)" || {
          reply_deny "$id" "参数解码失败"; return 0
        }
        v="${v%x}"
        # Bash 字符串不能保存 NUL，拒绝解码后内容发生变化的参数。
        if [ "$(printf '%s' "$v" | b64e)" != "${t#A:}" ]; then
          reply_deny "$id" "参数编码不一致"; return 0
        fi
        if [ "${#v}" -gt "$MAX_ARG" ]; then
          log "拒绝 #$id 单个参数太长（${#v} 字节）"
          reply_deny "$id" "有一个参数太长（${#v} 字节，上限 ${MAX_ARG}）。长正文写进文件，用 --body-file 传"
          return 0
        fi
        ARGS+=("$v")
        KIND+=(A) ;;
      F:*)
        if [ "${ARGS[0]:-}" = team ] && [ "${ARGS[1]:-}" = guide ]; then
          reply_deny "$id" '用法 orca team guide [worker|leader|director|worktree|recovery|model|control]'
          return 0
        fi
        f=$((f + 1))
        if [ "$f" -gt 2 ]; then log "拒绝 #$id 文件太多"; reply_deny "$id" "一条命令最多带 2 个文件"; return 0; fi
        if [ -n "$(printf '%s' "${t#F:}" | tr -d 'A-Za-z0-9+/=' | head -c 1)" ]; then
          log "拒绝 #$id 文件编码不对"; reply_deny "$id" "文件编码不对"; return 0
        fi
        printf '%s' "${t#F:}" | b64d > "$PRIV/f.$f" || {
          reply_deny "$id" "文件解码失败"; return 0
        }
        size=$(( $(wc -c < "$PRIV/f.$f") ))
        if [ "$size" -gt "$MAX_FILE" ]; then
          log "拒绝 #$id 文件太大（$size 字节）"
          reply_deny "$id" "文件太大（$size 字节，上限 ${MAX_FILE}）"
          return 0
        fi
        ARGS+=("$PRIV/f.$f")
        KIND+=(F) ;;
      *)
        log "拒绝 #$id 请求格式不对"
        reply_deny "$id" "请求格式不对"
        return 0 ;;
    esac
    i=$((i + 1))
  done

  if [ -z "${TEAM:-}" ] && [ -f "$PRIV/team-managed" ] &&
     { [ -n "$SESSION_MODE" ] || is_lead; }; then
    reply_deny "$id" "尚未核实本机职级和派发，请 Owner 复核原启动"
    return
  fi
  # A full prefix cannot opt out of managed custody, selectors or launch limits.
  if [ "${ARGS[0]}" = full ]; then
    case "${ARGS[1]:-}" in
      orchestration|worktree|skills)
        if [ -z "${TEAM:-}" ] || [ "$f" != 0 ]; then
          reply_deny "$id" "full 只接受已登记主管的文字参数"
          return
        fi
        ARGS=("${ARGS[@]:1}")
        KIND=("${KIND[@]:1}")
        n=$((n-1))
        od=od- ;;
    esac
  fi
  # This is a managed alias. Never forward a raw approval capability.
  if [ "${ARGS[0]}" = orchestration ] && [ "${ARGS[1]:-}" = deny ]; then
    ARGS=(team deny "${ARGS[@]:2}")
  elif [ "${ARGS[0]}" = orchestration ] && [ "${ARGS[1]:-}" = worker-abandon ]; then
    ARGS=(team abandon "${ARGS[@]:2}")
  fi
  if [ "${ARGS[0]}" = team ] || [ "${ARGS[0]}" = full ]; then
    if [ -z "${TEAM:-}" ] || [ "$f" != 0 ]; then
      reply_deny "$id" "需要本地独立身份，仅接受文字参数"
      return
    fi
    if [ "${ARGS[0]}" = team ] && [ "${ARGS[1]:-}" = continue ]; then
      if ! is_lead || ! reserve_start check; then
        reply_deny "$id" "没有主管任命或已达到派发限额"
        return
      fi
      deferred=continuation
      rm -f "$PRIV/issued"
    fi
    team_tool "${od}${ARGS[0]}" "$PRIV" "${ARGS[@]:1}" > "$PRIV/out" 2> "$PRIV/err"
    RC=$?
    if [ "$deferred" = continuation ] && [ -f "$PRIV/issued" ]; then
      reserve_start
      rm -f "$PRIV/issued"
    fi
    log "组织请求 #$id → 退出码 $RC"
    reply "$id" "$RC"
    return
  fi
  if [ -n "${TEAM:-}" ]; then
    if ! team_tool "${od}begin" "$PRIV" "${ARGS[@]}" > "$PRIV/out" 2> "$PRIV/err"; then
      reply "$id" 126
      return
    fi
    GATED=1
  fi
  handle_native "$id" "$n"
}

handle_native() {
  local id="$1" n="$2" deferred="" flag full=""
  policy
  # Only the host can request a complete first-Run or terminal-origin receipt.
  # Keep ordinary check output unchanged, including text mode.
  if [ -n "${GATED:-}" ] && [ -z "$DENY" ] && [[ "$(cat "$PRIV/out")" =~ ^(new-run|pin-start)$ ]]; then
    if [ -z "$WT_JSON" ]; then FINAL+=(--json); WT_JSON=1; fi
    for flag in "${FINAL[@]}"; do
      if [ "$flag" = --full ]; then full=1; fi
    done
    if [ -z "$full" ]; then FINAL+=(--full); fi
  fi
  if [ -z "$DENY" ] && [ -n "$OWN_SUB" ]; then
    own_check "$OWN_DISPATCH" || DENY="$OWN_WHY"
    if [ -z "$DENY" ] && [ -n "$WT_RUN" ] && [ "$WT_RUN" != "$OWN_RUN" ]; then
      DENY="发信的 Run 与派发不一致"
    fi
    if [ -z "$DENY" ]; then check_binding "$OWN_SUB" "$OWN_DISPATCH" || DENY="$OWN_WHY"; fi
    is_lead || DENY="任命已撤销，拒绝操作 worker"
  fi
  if [ -z "$DENY" ] && [ -n "$WT_RETRY" ] && [ -z "$WT_TARGET" ]; then
    # 即使省略 --worktree，Orca 也会沿用原目标。不可绕过原 Run 及已有树记录。
    if ! own_check "$WT_RETRY" || ! check_binding retry "$WT_RETRY"; then DENY="$OWN_WHY"; fi
  fi
  if [ -z "$DENY" ] && [ -n "$WT_START" ]; then
    prepare_group
  fi
  if [ -z "$DENY" ] && [ -n "$COUNT_START" ]; then
    if [ -n "$WT_TARGET" ] || [ "${#WT_GRANTS[@]}" -gt 0 ]; then deferred=check; fi
    if ! is_lead; then
      DENY="领导任命已撤销，未派发"
    elif ! reserve_start "$deferred"; then
      DENY="派得太快了：${LEAD_WINDOW} 秒里最多起 ${LEAD_MAX} 个 worker。等已经派出去的干完再派"
    fi
  fi
  if [ -n "$DENY" ]; then
    # 未通过策略的输入可能夹带自由文本，详情只回给调用者。
    log "拒绝 #$id 策略检查未通过（$n 个参数）"
    reply_deny "$id" "$DENY"
  elif [ -n "${TEAM:-}" ] && [ "${FINAL[0]:-}" = orchestration ] && [ "${FINAL[1]:-}" = run-list ] &&
       [ "${FINAL[2]:-}" != --help ]; then
    local run_opts=() pos
    for ((pos=2; pos<${#FINAL[@]}; pos++)); do
      case "${FINAL[$pos]}" in
        --cursor|--limit) run_opts+=("${FINAL[$pos]}" "${FINAL[$((pos+1))]}"); pos=$((pos+1)) ;;
      esac
    done
    team_tool runs "$PRIV" "${run_opts[@]}" > "$PRIV/out" 2> "$PRIV/err"
    reply "$id" "$?" || return 1
  elif [ -n "${GATED:-}" ] && [ "${FINAL[1]:-}" = reply ] && [ "$(cat "$PRIV/out")" = pinned-reply ]; then
    team_tool pinned-reply "$PRIV" "${FINAL[@]}" > "$PRIV/out" 2> "$PRIV/err"
    reply "$id" "$?" || return 1
  elif [ -n "$WT_MANAGE" ]; then
    worktree_helper manage "${ARGS[@]:1}" > "$PRIV/out" 2> "$PRIV/err"
    RC=$?
    log "工作树请求 #$id → 退出码 $RC"
    reply "$id" "$RC" || return 1
  elif [ -n "$WT_TARGET" ] || [ "${#WT_GRANTS[@]}" -gt 0 ]; then
    # Python 持仓库锁直到回执及容器复核结束。限流只计已进入写入阶段的请求。
    rm -f "$PRIV/issued"
    if [ "${#WT_GRANTS[@]}" -gt 0 ]; then
      worktree_helper delegate "$WT_TARGET" "$CMD_TIMEOUT" "${#WT_GRANTS[@]}" "${WT_GRANTS[@]}" "${FINAL[@]:2}" > "$PRIV/out" 2> "$PRIV/err"
    else
      worktree_helper dispatch "$WT_TARGET" "$CMD_TIMEOUT" "${FINAL[@]:2}" > "$PRIV/out" 2> "$PRIV/err"
    fi
    RC=$?
    if [ -f "$PRIV/issued" ]; then reserve_start; rm -f "$PRIV/issued"; fi
    if [ "$WT_START" = grouped ]; then finish_group; fi
    log "工作树派发 #$id 委派 $((${#WT_GRANTS[@]} / 2)) 项 → 退出码 $RC"
    reply "$id" "$RC" || return 1
  else
    if ! prepare_stop; then reply_deny "$id" "$OWN_WHY"; return; fi
    run_orca
    if [ "$WT_START" = grouped ]; then finish_group; fi
    log "放行 #$id $(describe "${FINAL[@]}") → 退出码 $RC"
    case "$OWN_SUB" in
      worker-stop|worker-release)
        # 下面还要跑 orca 和 docker，先把这条命令自己的输出收好
        mv -f "$PRIV/out" "$PRIV/main.out"; mv -f "$PRIV/err" "$PRIV/main.err"
        CONFIRM_RC="$RC"
        confirm_worker_container
        rm -f "$PRIV/terminal.json" "$PRIV/release.json"
        mv -f "$PRIV/main.out" "$PRIV/out"; mv -f "$PRIV/main.err" "$PRIV/err"
        RC="$CONFIRM_RC"
        if [ "$RC" = 75 ] && [ -z "${TEAM:-}" ]; then
          NOTES="${NOTES}ccbox: 未确认回收。先查 orca orchestration worker-show --dispatch ${OWN_DISPATCH}，不要直接重试。
"
        fi ;;
    esac
    if [ -n "$OWN_SUB" ] && [ "$RC" = 0 ] && ! check_binding after "$OWN_DISPATCH"; then
      RC=75
      NOTES="${NOTES}ccbox: ${OWN_WHY}。操作可能已生效，请先核对派发和工作树。
"
    fi
    if [ -n "$START_KEPT_DEFAULT" ] && [ "$RC" -eq 0 ]; then
      NOTES="${NOTES}ccbox: 这个 worker 开在新工作区（new-child），Orca 默认一直留着它的终端和容器，干完也不会自动关。验收完、不再给它发后续任务，就 orca orchestration worker-release --dispatch <派发编号> 回收。
"
    fi
    [ -z "$NOTES" ] || printf '%s' "$NOTES" >> "$PRIV/err"
    reply "$id" "$RC" || { log "回复写不出去，连接断了"; return 1; }
  fi
  rm -f "$PRIV"/f.[0-9]*
  return 0
}
