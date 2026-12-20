# shellcheck shell=bash
# 只跟踪本次交互式 docker run 的容器。桥的退出、父进程消失和断开
# Docker 客户端均不构成停容器的依据，必须另行核实原 Orca 终端已退出。
SESSION_MODE="${4:-}"
SESSION_PARENT="$PPID"
SESSION_RUNTIME=""
SESSION_INSTANCE=""
SESSION_TREE=""

# 读取本会话或原 Worker 的终端元数据。终端预览只留在宿主的私有目录。
terminal_identity() {
  local t="$PRIV/terminal.json" pty incarnation
  orca_json "$t" terminal show --terminal "$1" --json
  [ "$RC" -eq 0 ] || { log "终端实例查询失败，退出码 $RC"; return 1; }
  [ "$(jget "$t" result.terminal.handle)" = "$1" ] &&
    PROBE_RUNTIME="$(jget "$t" _meta.runtimeId)" && ok_id "$PROBE_RUNTIME" &&
    pty="$(jget "$t" result.terminal.ptyId)" &&
    incarnation="$(jget "$t" result.terminal.incarnationId)" && ok_id "$incarnation" || return 1
  PROBE_INSTANCE="$pty:$incarnation"
  if [ -z "$SESSION_RUNTIME" ] && [ "$1" = "$HANDLE" ]; then
    SESSION_TREE="$(jget "$t" result.terminal.worktreeId)" || SESSION_TREE=""
  fi
}

terminal_status_is() {
  local t="$PRIV/terminal.json"
  orca_json "$t" terminal read --terminal "$1" --limit 1 --json
  [ "$RC" -eq 0 ] || { log "终端状态查询失败，退出码 $RC"; return 1; }
  [ "$(jget "$t" _meta.runtimeId)" = "$2" ] &&
    [ "$(jget "$t" result.terminal.handle)" = "$1" ] &&
    PROBE_STATUS="$(jget "$t" result.terminal.status)" && [ "$PROBE_STATUS" = "$3" ]
}

terminal_exited() {
  terminal_identity "$1" && [ "$PROBE_RUNTIME" = "$2" ] &&
    [ "$PROBE_INSTANCE" = "$3" ] && terminal_status_is "$1" "$2" exited
}

remember_session() {
  local CMD_TIMEOUT=5
  case "$SESSION_MODE" in shell|run) ;; *) return 0 ;; esac
  ok_id "$HANDLE" && [ -n "$PROJ" ] || return 0
  # 也记录可在启动后获任命的会话。未任命或已撤销时永远不回收。
  if terminal_identity "$HANDLE" && terminal_status_is "$HANDLE" "$PROBE_RUNTIME" running; then
    SESSION_RUNTIME="$PROBE_RUNTIME"
    SESSION_INSTANCE="$PROBE_INSTANCE"
  else
    log "未核实交互终端实例，禁用本会话的自动回收"
  fi
  rm -f "$PRIV/terminal.json" "$PRIV/out" "$PRIV/err"
}

session_container_matches() {
  local ids details
  is_lead && [ -n "$SESSION_RUNTIME" ] && [ -n "$SESSION_INSTANCE" ] || return 1
  [ "${#CID}" = 64 ] && [ ! -L "$PRIV/cid" ] && [ "$(cat "$PRIV/cid" 2>/dev/null)" = "$CID" ] || return 1
  ids="$(docker_ids "$HANDLE")" && [ "$ids" = "$CID" ] || return 1
  details="$("$DOCKER" container inspect -f '{{.Id}}|{{.State.Running}}|{{.HostConfig.AutoRemove}}|{{.Config.Tty}}|{{index .Config.Labels "ccbox"}}|{{index .Config.Labels "ccbox.orca.terminal"}}|{{index .Config.Labels "ccbox.mode"}}|{{index .Config.Labels "ccbox.project"}}' "$CID" 2>/dev/null)" || return 1
  [ "$details" = "$CID|true|true|true|1|$HANDLE|$SESSION_MODE|$PROJ" ]
}

close_leader_session() {
  local CMD_TIMEOUT=4 ids rc=0 attempt
  session_container_matches || return 0
  # 终端关闭与 HUP 到达的先后顺序不固定，给 Orca 一点时间发布退出状态。
  for attempt in 1 2 3 4; do
    sleep 1
    if ! terminal_identity "$HANDLE" || [ "$PROBE_RUNTIME" != "$SESSION_RUNTIME" ] ||
       [ "$PROBE_INSTANCE" != "$SESSION_INSTANCE" ]; then
      log "领导终端实例复核未通过，未主动停止"
      return 0
    fi
    PROBE_STATUS=""
    if terminal_status_is "$HANDLE" "$SESSION_RUNTIME" exited; then break; fi
    if [ "$PROBE_STATUS" != running ] || [ "$attempt" = 4 ]; then
      log "领导终端未确认退出，未主动停止"
      return 0
    fi
  done
  if ! session_container_matches || ! is_lead; then
    log "领导容器或任命复核未通过，未主动停止"
    return 0
  fi
  "$DOCKER" stop -t 5 "$CID" >/dev/null 2>&1 || rc=$?
  if [ "$rc" = 0 ] && ids="$(docker_ids "$HANDLE")" && [ -z "$ids" ]; then
    log "领导终端已退出，已确认本会话原容器退出"
  else
    log "领导终端已退出，无法确认原容器退出（docker stop 返回 $rc），未重试"
  fi
}
