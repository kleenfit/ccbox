# shellcheck shell=bash
IMAGE="${CCBOX_IMAGE:-ccbox:latest}"
NETWORK="ccbox-net"
MEMORY="${CCBOX_MEMORY:-8g}"
CPUS="${CCBOX_CPUS:-10}"
PIDS="${CCBOX_PIDS:-1024}"
DRYRUN="${CCBOX_DRYRUN:-}"          # 设成 1 时只打印 docker 命令，不执行
DETACH_KEYS="ctrl-],ctrl-]"         # 别占用 Ctrl-P（docker 默认的脱离键）
export DOCKER_CLI_HINTS=false       # 不要 docker 命令后面的广告提示

# Agent 名称、命令、配置目录、卷。新增时同步 Dockerfile 和 image/bin/dev-init.sh。
AGENT="${CCBOX_AGENT:-claude}"
set_agent() {   # 定下：容器里的命令、它的配置目录、存登录信息的卷
  if [ "$AGENT" = antigravity ]; then AGENT=agy; fi   # Orca 里的名字
  if [ "$AGENT" = cursor-agent ]; then AGENT=cursor; fi   # 它自己的命令名
  case "$AGENT" in
    claude) AGENT_BIN=claude; AGENT_HOME=/home/dev/.claude; AGENT_VOL=ccbox-home ;;
    codex)  AGENT_BIN=codex;  AGENT_HOME=/home/dev/.codex;  AGENT_VOL=ccbox-codex-home ;;
    agy)    AGENT_BIN=agy;    AGENT_HOME=/home/dev/.gemini; AGENT_VOL=ccbox-agy-home ;;
    cursor) AGENT_BIN=cursor-agent; AGENT_HOME=/home/dev/.cursor; AGENT_VOL=ccbox-cursor-home ;;
    *) die "不认识的 agent：${AGENT}（现在支持 claude、codex、agy、cursor）" ;;
  esac
}
