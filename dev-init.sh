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
  # 环境说明每次启动都换成镜像里的最新版（ccbox build 之后就能生效）。
  # 第一行带 ccbox-managed 才覆盖；你把那一行删掉，这个文件就归你自己管了。
  if [ ! -e "$cx/AGENTS.md" ] || head -n 1 "$cx/AGENTS.md" | grep -q 'ccbox-managed'; then
    cp /opt/ccbox/codex/AGENTS.md "$cx/AGENTS.md"
  fi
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
  # 环境说明：~/.gemini/AGENTS.md 是 agy 的全局规则文件。和 Codex 那份一样，第一行带 ccbox-managed 才覆盖
  if [ ! -e "$gm/AGENTS.md" ] || head -n 1 "$gm/AGENTS.md" | grep -q 'ccbox-managed'; then
    cp /opt/ccbox/agy/AGENTS.md "$gm/AGENTS.md"
  fi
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

exec "$@"
