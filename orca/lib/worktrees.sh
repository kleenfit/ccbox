# shellcheck shell=bash
# 宿主专用。只有已经绑定本地交互终端的 Leader 才能进入。
worktree_helper() {
  local py=/usr/bin/python3 helper="$modules/worktrees.py"
  if ! is_lead || [ -z "$SESSION_RUNTIME" ] || [ -z "$SESSION_INSTANCE" ] ||
     [ -z "$SESSION_TREE" ] || [ -z "${CCBOX_ORCA_COMMON:-}" ]; then
    echo "ccbox: 未核实 Leader 的本地终端或 Git 仓库" >&2
    return 126
  fi
  if [ ! -x "$py" ] || [ ! -f "$helper" ] || [ -L "$helper" ] || [ -L "$modules" ] ||
     [ ! -f "$modules/worktree_host.py" ] || [ -L "$modules/worktree_host.py" ]; then
    echo "ccbox: 缺少受信任的工作树处理器或 /usr/bin/python3" >&2
    return 126
  fi
  "$py" -ISB -X utf8 "$helper" "$PRIV" "$PROJ" "$SESSION_RUNTIME" "$SESSION_INSTANCE" "$SESSION_TREE" "$@"
}

prepare_group() {
  local key config
  # 没有配置且没有显式分类时，保留原派发路径和输出格式。
  if [ -z "$WT_GROUP" ]; then
    [ -n "${CCBOX_ORCA_COMMON:-}" ] && [ -d "$HOME/.config/ccbox/worktrees" ] || return 0
    key="$(printf '%s' "$CCBOX_ORCA_COMMON" | /usr/bin/shasum -a 256)" || { DENY="无法定位本仓分类规则"; return; }
    config="$HOME/.config/ccbox/worktrees/${key%% *}/groups.json"
    [ -e "$config" ] || [ -L "$config" ] || return 0
  fi
  rm -f "$PRIV/group-start"
  if ! worktree_helper prepare "$WT_NAME" "$WT_GROUP" > /dev/null 2> "$PRIV/group-check"; then
    DENY="派发前分类检查失败，未派发。$(head -c 500 "$PRIV/group-check")"
  elif [ -f "$PRIV/group-start" ]; then
    WT_START=grouped
    if [ -z "$WT_JSON" ]; then FINAL+=(--json); fi
  else
    NOTES="${NOTES}ccbox: 未命中本仓分类规则，保留 Orca 原来的 new-child 关系。
"
  fi
  is_lead || DENY="领导任命已撤销，未派发"
}

finish_group() {
  # 派发与归类是两笔操作。无论后者的结果如何，绝不再调 worker-start。
  if [ "$RC" -ne 0 ] || ! worktree_helper finish >> "$PRIV/err" 2>&1; then
    printf '%s\n' 'ccbox: 未确认归类。派发可能已生效，禁止重新派发。先核对回执、worker-show 和 worktree list，再单独整理。' >> "$PRIV/err"
  fi
  rm -f "$PRIV/group-start"
}
