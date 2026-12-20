# shellcheck shell=bash
# ---- 领导的任命（在 Mac 上做；记在桥的临时目录里，容器里够不着）
LEAD_DIRS=()
LEAD_N=0
lead_scan() {   # 找出现在接着桥的会话，放进 LEAD_DIRS[1..LEAD_N]；$1 = show 时顺便打印清单
  local d pid agent proj since role
  LEAD_DIRS=()
  LEAD_N=0
  for d in "${TMPDIR:-/tmp}"/ccbox-orca.*; do
    [ -d "$d" ] && [ ! -L "$d" ] && [ -O "$d" ] && [ -f "$d/info" ] && [ -f "$d/pid" ] || continue
    [ ! -L "$d/info" ] && [ ! -L "$d/pid" ] && [ ! -L "$d/lead" ] || continue
    pid="$(head -n 1 "$d/pid" 2>/dev/null || true)"
    case "$pid" in
      ''|*[!0-9]*) continue ;;
    esac
    kill -0 "$pid" 2>/dev/null || continue          # 桥已经不在了的不算
    LEAD_N=$((LEAD_N + 1))
    LEAD_DIRS[$LEAD_N]="$d"
    if [ "${1:-}" = show ]; then
      agent=""; proj=""; since=""
      { IFS= read -r agent; IFS= read -r proj; IFS= read -r _; IFS= read -r since; } < "$d/info" || true
      role="worker"
      if [ -f "$d/lead" ]; then role="领导  "; fi   # 手工补到 6 格：printf 的宽度按字节还是按字算，各版本 bash 不一样
      printf '%2d  %s  %-6s  %s  %s\n' "$LEAD_N" "$role" "$agent" "$since" "$proj"
    fi
  done
}

lead_set() {   # $1 会话的目录，$2 = on / off / toggle
  local d="$1" how="$2" agent="" proj=""
  { IFS= read -r agent; IFS= read -r proj; } < "$d/info" || true
  if [ "$how" = toggle ]; then
    if [ -f "$d/lead" ]; then how=off; else how=on; fi
  fi
  if [ -n "$DRYRUN" ]; then
    say "dry-run：领导权限 $how，未修改会话 $proj"
    return 0
  fi
  if [ -f "$d/team-id" ]; then
    owner_team legacy "$d" "$how"
    return
  fi
  [ ! -e "$d/team-managed" ] || die "此会话尚未完成身份核实，不能按编号任命"
  [ ! -L "$d/lead" ] || die "任命标记不能是符号链接"
  if [ "$how" = on ]; then
    : > "$d/lead"
    say "已任命为领导：${agent}  $proj"
  elif [ -f "$d/lead" ]; then
    rm -f "$d/lead"
    say "已撤销：${agent}  $proj"
  fi
}

owner_team() {
  [ -z "$DRYRUN" ] || { say "dry-run：不修改组织权限"; return 0; }
  /usr/bin/python3 -ISB -X utf8 "$CCBOX_DIR/orca/lib/org_cli.py" owner "$@"
}

cmd_lead() {
  local a i off="" pick="" ans
  if [ "${#PASS[@]}" -eq 0 ] && [ -t 0 ] && [ -t 1 ]; then
    owner_team ui
    return
  fi
  case "${PASS[0]:-}" in
    list|appoint|link|unlink|audit|defaults|close|profile|requests|resolve|recovery|recover|handoff|transfer-mail|stop-check|release-check|handover|closeout)
      owner_team "${PASS[@]}"
      return ;;
  esac
  for a in "${PASS[@]}"; do
    case "$a" in
      --off) off=1 ;;
      ''|*[!0-9]*) die "用法：ccbox lead（列出会话，在终端里可以直接选）；ccbox lead <编号>（任命）；ccbox lead --off [编号]（撤销，不写编号是全部撤销）" ;;
      *) pick="$a" ;;
    esac
  done

  if [ -z "$pick" ] && [ -z "$off" ]; then
    lead_scan show
    if [ "$LEAD_N" -eq 0 ]; then
      say "现在没有从 Orca 启动、接着桥的 ccbox 会话"
      return 0
    fi
    if [ ! -t 0 ] || [ ! -t 1 ]; then
      say "任命：ccbox lead <编号>；撤销：ccbox lead --off <编号>"
      return 0
    fi
    # 在终端里：输编号就切换，改完重新列一遍，直接回车结束
    while :; do
      printf '输入编号，在 worker 和领导之间切换；直接回车结束：'
      IFS= read -r ans || break
      case "$ans" in
        '') break ;;
        *[!0-9]*) say "请输入清单最左边的编号"; continue ;;
      esac
      if [ "${#ans}" -le 4 ] && [ "$ans" -ge 1 ] && [ "$ans" -le "$LEAD_N" ]; then
        lead_set "${LEAD_DIRS[10#$ans]}" toggle
      else
        say "清单里没有 ${ans} 号"
        continue
      fi
      lead_scan show
      if [ "$LEAD_N" -eq 0 ]; then break; fi
    done
    return 0
  fi

  lead_scan
  if [ "$LEAD_N" -eq 0 ]; then
    say "现在没有从 Orca 启动、接着桥的 ccbox 会话"
    return 0
  fi
  if [ -n "$pick" ]; then
    if [ "${#pick}" -gt 4 ] || [ "$pick" -lt 1 ] || [ "$pick" -gt "$LEAD_N" ]; then
      die "没有编号为 ${pick} 的会话。先运行 ccbox lead 看清单"
    fi
    if [ -n "$off" ]; then lead_set "${LEAD_DIRS[10#$pick]}" off; else lead_set "${LEAD_DIRS[10#$pick]}" on; fi
    return 0
  fi
  i=1
  while [ "$i" -le "$LEAD_N" ]; do      # ccbox lead --off：全部撤销
    lead_set "${LEAD_DIRS[$i]}" off
    i=$((i + 1))
  done
  return 0
}
