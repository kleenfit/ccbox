# shellcheck shell=bash
# Host-only controls. Both staff views and numbered actions use the registry.
lead_text() {
  if [ "$lead_language" = zh-CN ]; then printf '%s' "$2"; else printf '%s' "$1"; fi
}

lead_display() {
  /usr/bin/python3 -ISB -X utf8 "$CCBOX_DIR/orca/lib/org_cli.py" "$@"
}

owner_team() {
  [ -z "$DRYRUN" ] || { say "$(lead_text "dry-run: no role changes" "dry-run：不修改组织权限")"; return 0; }
  /usr/bin/python3 -ISB -X utf8 "$CCBOX_DIR/orca/lib/org_cli.py" owner "$@"
}

cmd_lead() {
  local a off="" pick="" lead_language=en
  case "${PASS[0]:-}" in
    --help|-h|help) lead_display lead-help; return ;;
  esac
  if [ "${#PASS[@]}" -eq 0 ] && [ -t 0 ] && [ -t 1 ]; then
    owner_team ui
    return
  fi
  case "${PASS[0]:-}" in
    list|appoint|link|unlink|audit|defaults|close|profile|requests|resolve|recovery|recover|handoff|transfer-mail|stop-check|release-check|handover|closeout)
      owner_team "${PASS[@]}"
      return ;;
  esac
  lead_language="$(lead_display lead-language)" || return 1
  for a in "${PASS[@]}"; do
    case "$a" in
      --off) off=1 ;;
      ''|*[!0-9]*) die "$(lead_text "Use N from ccbox lead </dev/null. ccbox lead N or ccbox lead --off [N] (omit N for all, including managed shells)" "编号只取自 ccbox lead </dev/null。ccbox lead N 任命，ccbox lead --off [N] 撤销，省略 N 包括受管 shell")" ;;
      *) pick="$a" ;;
    esac
  done

  if [ -n "$DRYRUN" ]; then
    say "$(lead_text "dry-run: no role changes" "dry-run：不修改组织权限")"
  elif [ -z "$pick" ] && [ -z "$off" ]; then
    lead_display lead-summary
  else
    lead_display lead-number "$pick" "$off"
  fi
}
