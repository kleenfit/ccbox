# shellcheck shell=bash
# ---- 路径检查：太宽或太敏感的目录不让挂
abspath() {
  case "$1" in *$'\n'*|*$'\r'*) die "目录名不能包含换行" ;; esac
  [ -d "$1" ] || die "目录不存在：$1"
  (
    cd -P -- "$1" || exit 1
    case "$PWD" in *$'\n'*|*$'\r'*) die "目录名不能包含换行" ;; esac
    pwd -P
  )
}

deny_reason() {
  local p="$1"
  case "$p" in
    *,*|*\"*) echo "路径里有逗号或引号，docker --mount 处理不了"; return ;;
  esac
  case "$p" in
    /|/Users|/Volumes|/System|/System/*|/Library|/Library/*|/Applications|/Applications/*|\
    /private|/private/*|/usr|/usr/*|/opt|/opt/*|/etc|/etc/*|/var|/var/*|/tmp|/tmp/*|\
    /bin|/bin/*|/sbin|/sbin/*|/dev|/dev/*|/cores|/cores/*)
      echo "这是系统目录"; return ;;
  esac
  case "$p" in
    "$HOME") echo "这是整个家目录"; return ;;
    "$HOME"/Library|"$HOME"/Library/*|"$HOME"/.ssh|"$HOME"/.ssh/*|"$HOME"/.claude|"$HOME"/.claude/*|\
    "$HOME"/.docker|"$HOME"/.docker/*|"$HOME"/.config|"$HOME"/.config/*|"$HOME"/.kube|"$HOME"/.kube/*|\
    "$HOME"/.gnupg|"$HOME"/.gnupg/*|"$HOME"/.aws|"$HOME"/.aws/*|"$HOME"/.codex|"$HOME"/.codex/*|\
    "$HOME"/.gemini|"$HOME"/.gemini/*|"$HOME"/.cursor|"$HOME"/.cursor/*|"$HOME"/.local|"$HOME"/.local/*)
      echo "这里放着凭据或程序配置"; return ;;
  esac
  case "$HOME/" in
    "$p"/*) echo "它包含你的家目录"; return ;;
  esac
  case "$p" in
    /Volumes/*/*) ;;
    /Volumes/*) echo "这是整块磁盘"; return ;;
  esac
  case "$p" in
    */Dockers|*/Dockers/*|*/Dockers_*) echo "这里放着 Docker 的磁盘映像"; return ;;
  esac
  # 业务目录、-r/-w、Git 自动发现的主仓和同仓工作树必须走相同边界。
  # 自动发现不安全的目录直接跳过。显式挂载在启动 Docker 前拒绝。
  local policy="$CCBOX_DIR/lib/maintenance_mounts.py"
  if [ ! -x /usr/bin/python3 ]; then
    echo "缺少 /usr/bin/python3，无法核实挂载来源"; return
  fi
  if [ ! -f "$policy" ] || [ -L "$policy" ] || [ -L "$CCBOX_DIR/lib" ]; then
    echo "无法核实 ccbox 维护目录挂载检查程序"; return
  fi
  if ! (
    export CCBOX_TEST_TOKEN CCBOX_TEST_ROOT CCBOX_TEST_CASE CCBOX_TEST_SOURCE
    exec /usr/bin/python3 -ISB -X utf8 "$policy" "$PROJ" "$p"
  ); then
    echo "ccbox 维护目录受保护，或 /usr/bin/python3 挂载校验失败"; return
  fi
  echo ""
}

contains_ccbox() {
  # 宿主会直接执行 lib/、orca/ 下的文件。也保护构建输入、维护工具与 Git 配置副本。
  case "$CCBOX_DIR/" in
    "$1"/*) return 0 ;;
  esac
  case "$1/" in
    "$CCBOX_DIR"/lib/*|"$CCBOX_DIR"/orca/*|"$CCBOX_DIR"/pins/*|\
    "$CCBOX_DIR"/image/*|"$CCBOX_DIR"/tools/*|"$CCBOX_DIR"/tests/*) return 0 ;;
  esac
  return 1
}

MOUNTS=()
EXPLICIT_RO=()
EXPLICIT_RW=()
WRITABLE_TARGETS=()
MOUNT_TARGETS=""   # 已经挂过的目标路径，一行一个；同一个目标只挂第一次
NL='
'
mount_arg() {   # $1 来源，$2 容器里的目标，$3 = ro 或 rw
  case "$1$2" in
    *$'\n'*|*$'\r'*) die "挂载路径不能包含换行" ;;
    *,*|*\"*) die "路径里有逗号或引号，docker --mount 处理不了：$1" ;;
  esac
  case "$NL$MOUNT_TARGETS" in
    *"$NL$2$NL"*) return 0 ;;
  esac
  MOUNT_TARGETS="$MOUNT_TARGETS$2$NL"
  if [ "$3" = ro ]; then
    MOUNTS+=(--mount "type=bind,source=$1,target=$2,readonly")
  else
    WRITABLE_TARGETS+=("$2")
    MOUNTS+=(--mount "type=bind,source=$1,target=$2")
  fi
}

add_mount() {   # $1 目录，$2 = ro 或 rw
  local p r
  p="$(abspath "$1")"
  r="$(deny_reason "$p")"
  [ -z "$r" ] || die "不能挂载 ${p}：$r"
  if [ "$2" = rw ] && contains_ccbox "$p"; then
    die "不能可写挂载 ${p}：里面有 ccbox 自己的文件。请到具体的项目目录里运行"
  fi
  if [ "$2" = ro ]; then EXPLICIT_RO+=("$p"); fi
  mount_arg "$p" "$p" "$2"
}

slug_of() {   # 目录名 → 只含小写字母、数字、连字符的短名字
  local s
  # shellcheck disable=SC2018,SC2019  # 故意只保留 ASCII（LC_ALL=C）
  s="$(basename "$1" | LC_ALL=C tr 'A-Z' 'a-z' | LC_ALL=C tr -c 'a-z0-9' '-' | sed -e 's/--*/-/g' \
       | cut -c1-24 | sed -e 's/^-//' -e 's/-$//')"
  [ -n "$s" ] || s="proj"
  printf '%s' "$s"
}

set_project() {
  PROJ="$(abspath "$PWD")"
  SLUG="$(slug_of "$PROJ")"
  PHASH="$(printf '%s' "$PROJ" | shasum -a 256 | cut -c1-6)"
  if [ -n "$ISOLATED" ]; then HOME_VOL="$AGENT_VOL-$SLUG-$PHASH"; else HOME_VOL="$AGENT_VOL"; fi
  SERVE_NAME="ccbox-serve-$SLUG-$PHASH"
  PINDIR="$CCBOX_DIR/pins/$SLUG-$PHASH"   # 锁成只读用的 config 副本放这里（在 ccbox 自己的目录里，容器写不到）
}

project_mounts() {
  local p
  add_mount "$PROJ" rw
  for p in "${RO[@]}"; do add_mount "$p" ro; done
  for p in "${RW[@]}"; do add_mount "$p" rw; EXPLICIT_RW+=("$(abspath "$p")"); done
  git_mounts   # 放在 -r/-w 后面：同一个目录你已经指定了怎么挂，就按你的来
}
