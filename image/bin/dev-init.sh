#!/bin/bash
# 以 dev 身份运行：第一次用时放入默认设置，然后执行命令。
# 之后你在容器里改的设置保存在配置卷里，这里不会覆盖。
set -euo pipefail

cfg="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
if [ ! -w "$cfg" ]; then
  echo "ccbox: $cfg 不可写（配置卷的权限不对）" >&2
  exit 1
fi
[ -e "$cfg/settings.json" ] || cp /opt/ccbox/seed/settings.json "$cfg/settings.json"
[ -e "$cfg/CLAUDE.md" ] || cp /opt/ccbox/seed/CLAUDE.md "$cfg/CLAUDE.md"

# 「Quick safety check … trust this folder?」：CC 第一次进一个没被信任过的目录都会停下来问，光标默认在
# No, exit 上；--dangerously-skip-permissions 管不了它。没人点就卡住，Orca 替你按的回车还会让 CC 退出。
# 启动前把当前项目目录记成信任（strict 模式、CCBOX_CLAUDE_TRUST=0、家目录里都不记）。原因见脚本开头。
if [ "${CCBOX_AGENT:-claude}" = claude ]; then
  python3 -I /opt/ccbox/claude/trust.py "$cfg" || true
fi

# ccbox --agent codex：Codex 的配置卷（ccbox-codex-home）
if [ "${CCBOX_AGENT:-claude}" = codex ]; then
  cx="${CODEX_HOME:-$HOME/.codex}"
  if [ ! -w "$cx" ]; then
    echo "ccbox: $cx 不可写（Codex 配置卷的权限不对）" >&2
    exit 1
  fi
  [ -e "$cx/config.toml" ] || cp /opt/ccbox/seed/codex-config.toml "$cx/config.toml"
  # 「Trust this folder?」：Codex 每进一个没记录过的仓库都会停下来问，没人按回车就卡住
  # （Orca 派的活会一直等）。启动前把当前项目记成信任；login 时在家目录里，不用记。原因见脚本开头。
  if [ "$PWD" != "$HOME" ]; then
    python3 -I /opt/ccbox/codex/trust.py "$cx/config.toml" || true
  fi
fi

# ccbox --agent agy：Antigravity CLI 的配置卷（ccbox-agy-home，挂在 ~/.gemini）
if [ "${CCBOX_AGENT:-claude}" = agy ]; then
  gm="$HOME/.gemini"
  if [ ! -w "$gm" ]; then
    echo "ccbox: $gm 不可写（agy 配置卷的权限不对）" >&2
    exit 1
  fi
  mkdir -p "$gm/antigravity-cli"
  # 默认设置只在第一次放一次，之后归你改（agy 自己也会往这个文件里写）
  [ -e "$gm/antigravity-cli/settings.json" ] || cp /opt/ccbox/seed/agy-settings.json "$gm/antigravity-cli/settings.json"
  # 「要不要信任这个目录」：agy 只认一模一样的路径，每个新 worktree 都会问一次，没人答就卡住。
  # 启动前把当前目录记成信任。原因见脚本开头。
  python3 -I /opt/ccbox/agy/trust.py "$gm/antigravity-cli/settings.json" || true
fi

# ccbox --agent cursor：Cursor CLI 的配置卷（ccbox-cursor-home，挂在 ~/.cursor）
if [ "${CCBOX_AGENT:-claude}" = cursor ]; then
  cu="$HOME/.cursor"
  if [ ! -w "$cu" ]; then
    echo "ccbox: $cu 不可写（Cursor 配置卷的权限不对）" >&2
    exit 1
  fi
  # Linux 上 cursor-agent 把登录文件和一部分设置放在 ~/.config/cursor，不在 ~/.cursor。
  # 容器的家目录用完即删，所以把那个目录指进卷里，登录才留得住。
  mkdir -p "$cu/ccbox-config" "$HOME/.config"
  if [ ! -e "$HOME/.config/cursor" ] || [ -L "$HOME/.config/cursor" ]; then
    ln -sfn "$cu/ccbox-config" "$HOME/.config/cursor"
  fi
  # 「要不要信任这个目录」：每个新 worktree 都会问一次，没人答就卡住。启动前先放好信任标记。
  python3 -I /opt/ccbox/cursor/trust.py "$cu" || true
fi

# 只安装本地短规则，不等桥、不触发模型。自管卷冲突时保留原文件。
if [[ "${CCBOX_AGENT:-claude}" = codex || "${CCBOX_AGENT:-claude}" = agy ]]; then
  if supplement="$(python3 -I /opt/ccbox/guide.py "$CCBOX_AGENT" "$@")"; then
    if [ -n "$supplement" ] && [ "${1:-}" = codex ]; then
      set -- codex -c "$supplement" "${@:2}"
    fi
  else
    echo "ccbox: 未能自动安装说明，可在容器内读 /opt/ccbox/guide.md" >&2
  fi
fi

# 在最终的容器客户端上判断能力。宿主的 codex 可能是另一个版本或 Orca 的 shell 函数。
# 这里只处理本地 TUI，不改配置卷、审批策略或服务状态。
codex_tui() {
  local mode="${CCBOX_CODEX_ISOLATION:-on}" explicit="" first="" help
  local argv=(codex)
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --) argv+=("$@"); break ;;  # 之后即使是 --no-daemon 也只是正文
      --help|-h|--version|-V|--no-daemon=*) return 0 ;;
      --no-daemon)
        if [ -n "$explicit" ]; then shift; continue; fi
        explicit=1 ;;
      --remote|--remote=*|--remote-auth-token-env|--remote-auth-token-env=*|--cloud)
        mode=off ;;
      -c|--config|-m|--model|-i|--image|-p|--profile|-s|--sandbox|-a|--ask-for-approval|\
      -C|--cd|--add-dir|--enable|--disable|--local-provider|--env)
        # 值可以恰好等于子命令名，必须成对保留。
        [ "$#" -ge 2 ] || return 0
        argv+=("$1" "$2"); shift 2; continue ;;
      -*) ;;
      *)
        if [ -z "$first" ]; then
          first="$1"
          case "$first" in
            agents) mode=off ;;  # 用户显式选择嵌入式服务时仍保留该选项
            exec|e|review|login|logout|mcp|mcp-server|plugin|app|app-server|remote-control|\
            completion|update|doctor|sandbox|debug|queue|archive|delete|migrate-rollouts|\
            migrate-nfs-db|unarchive|exec-server|features|help|apply|a|cloud) return 0 ;;
          esac
        fi ;;
    esac
    argv+=("$1"); shift
  done
  if [ "$mode" = off ]; then exec "${argv[@]}"; fi
  if ! help="$(LC_ALL=C codex --help </dev/null 2>/dev/null)" ||
     ! grep -Eq '^[[:blank:]]*--no-daemon([[:blank:]]|$)' <<< "$help"; then
    if [ -n "$explicit" ]; then
      echo "ccbox: 无法确认此版 Codex 支持 --no-daemon，未启动请求独立运行的会话" >&2
      exit 64
    fi
    echo "ccbox: 无法确认此版 Codex 支持 --no-daemon，沿用客户端默认行为，后台隔离未确认" >&2
    return 0
  fi
  # 新版新增的子命令由原生客户端处理。只给普通交互、resume 和 fork 补齐参数。
  if [ -z "$explicit" ] && [ "$first" != resume ] && [ "$first" != fork ] &&
     [[ "$first" =~ ^[a-zA-Z0-9_-]+$ ]] && grep -Eq "^  ${first}[[:blank:]]" <<< "$help"; then
    return 0
  fi
  if [ -n "$explicit" ]; then exec "${argv[@]}"; fi
  exec codex --no-daemon "${argv[@]:1}"
}

if [ "${CCBOX_AGENT:-claude}" = codex ] && [ "${1:-}" = codex ] && [ -t 0 ] && [ -t 1 ]; then
  codex_tui "${@:2}"
fi
exec "$@"
