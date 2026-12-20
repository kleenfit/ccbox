# shellcheck shell=bash
# ---- git：认出 worktree；把宿主机 git 会当成代码来执行的文件锁成只读
#
# 为什么要锁：容器里的 CC 如果能写 .git/hooks 或 .git/config，之后你在 Mac 上对这个仓库
# 运行 git（或 Orca 之类的工具替你运行）时，它写进去的命令就会在 Mac 上执行。
# 怎么锁：把这些路径单独再挂一层只读。光挂文件不够，还得让它们的每一级上级目录都是
# 挂载点，否则容器里可以把上级目录整个改名，再建一个同名的新目录顶替。
GIT_MODE=""      # repo = 普通仓库；worktree = git worktree；空 = 不是 git 仓库
GIT_COMMON=""    # 仓库的 .git 目录（worktree 模式下是主仓库的那个）
GIT_ADMIN=""     # worktree 模式：主仓库 .git/worktrees/ 下属于这个 worktree 的目录
GIT_ROOT=""      # worktree 模式：主仓库的工作目录（裸仓库没有）
GIT_ROOT_RO=""   # 主仓库已经只读挂进容器时为 1
GIT_OTHERS=0     # 另外只读挂进来的 worktree 个数

first_line() {   # 输出文件第一行（去掉行尾回车）；不是普通文件就什么也不输出
  local line="" cr
  cr="$(printf '\r')"
  [ -f "$1" ] && [ ! -L "$1" ] || return 0
  IFS= read -r line < "$1" || true
  printf '%s' "${line%"$cr"}"
}

resolve_dir() {   # $1 路径（可以是相对的），$2 相对路径的基准目录。输出物理路径；目录不存在就什么也不输出
  local p="$1"
  case "$p" in
    /*) ;;
    *) p="$2/$p" ;;
  esac
  [ -d "$p" ] || return 0
  (cd "$p" 2>/dev/null && pwd -P) || true
}

gitfile_target() {   # $1 = 一个 .git 文件。输出它指向的目录（物理路径）；不是这种文件就什么也不输出
  local line
  line="$(first_line "$1")"
  case "$line" in
    "gitdir: "*) resolve_dir "${line#gitdir: }" "$(dirname "$1")" ;;
  esac
}

detect_git() {
  local g="$PROJ/.git" admin common back
  [ ! -L "$g" ] || return 0
  if [ -d "$g" ]; then
    if [ -f "$g/config" ] && [ -d "$g/objects" ]; then
      GIT_MODE=repo
      GIT_COMMON="$g"
    fi
    return 0
  fi
  # .git 是文件：worktree 的 .git 指向 <主仓库>/.git/worktrees/<名字>
  admin="$(gitfile_target "$g")"
  [ -n "$admin" ] || return 0
  [ "$(basename "$(dirname "$admin")")" = worktrees ] || return 0   # 子模块等别的用法，不管
  common="$(dirname "$(dirname "$admin")")"
  # 三个指针必须互相对得上。.git 这个文件在 worktree 里，以前的会话可能改过它；
  # 不核对就照着挂，等于让它指定把 Mac 上哪个目录挂进容器。
  [ -f "$common/config" ] && [ -d "$common/objects" ] \
    || die "这个目录的 .git 指向 ${admin}，但 $common 不是一个 git 仓库"
  case "$common/" in
    "$PROJ"/*) die "这个目录的 .git 指向它自己里面的 ${common}，git 不会这样建 worktree，文件可能被改过。先在 Mac 上检查 $g" ;;
  esac
  [ "$(resolve_dir "$(first_line "$admin/commondir")" "$admin")" = "$common" ] \
    || die "worktree 的指针对不上：$admin/commondir 没有指向 ${common}。目录挪动过的话，先在 Mac 上运行 git worktree repair"
  back="$(first_line "$admin/gitdir")"
  [ "$(basename "$back")" = .git ] && [ "$(resolve_dir "$(dirname "$back")" "$admin")" = "$PROJ" ] \
    || die "worktree 的指针对不上：$admin/gitdir 没有指回这个目录。目录挪动过的话，先在 Mac 上运行 git worktree repair"
  GIT_MODE=worktree
  GIT_COMMON="$common"
  GIT_ADMIN="$admin"
  if [ "$(basename "$common")" = .git ]; then GIT_ROOT="$(dirname "$common")"; fi
}

# 显式 -w 先于 Git 保护处理，不允许以相同目标或子目录覆盖只读层。
protect_git_directory() {
  local dst
  for dst in "${WRITABLE_TARGETS[@]}"; do
    case "$dst/" in
      "$1"/*) die "不能可写挂载 $dst：$1 需要保持只读" ;;
    esac
  done
  mount_arg "$1" "$1" ro
}

pin_dir() {   # 把目录只读挂在它自己上面；没有就先在 Mac 上建一个空的（不然容器里可以自己建）
  [ ! -L "$1" ] || die "$1 是符号链接，ccbox 没法把它锁成只读"
  if [ ! -d "$1" ]; then
    [ ! -e "$1" ] || die "$1 应该是个目录"
    if [ -z "$DRYRUN" ]; then mkdir "$1"; fi
  fi
  protect_git_directory "$1"
}

pin_file() {   # 把文件只读挂在它自己上面
  [ -f "$1" ] && [ ! -L "$1" ] || die "$1 不是普通文件，ccbox 没法把它锁成只读"
  mount_arg "$1" "$1" ro
}

pin_copy() {   # $1 = 仓库里的文件，$2 = 副本名。把副本只读挂到 $1 的位置上
  # 用副本而不直接挂原文件：Mac 上的 git 改 config 时是「写新文件再改名替换」，原文件
  # 一被替换，容器里那个挂载点就指向一个已删除的文件，容器里的 git 可能读不到。
  # 副本只在内容变了的时候原地重写，不删除重建。
  local dst="$PINDIR/$2"
  [ ! -L "$1" ] || die "$1 是符号链接，ccbox 没法把它锁成只读"
  [ ! -L "$CCBOX_DIR/pins" ] && [ ! -L "$PINDIR" ] && [ ! -L "$dst" ] ||
    die "Git 配置副本路径包含符号链接：$dst"
  [ ! -e "$dst" ] || [ -f "$dst" ] || die "Git 配置副本不是普通文件：$dst"
  if [ -z "$DRYRUN" ]; then
    mkdir -p "$PINDIR"
    if [ -f "$1" ]; then
      cmp -s "$1" "$dst" 2>/dev/null || cat "$1" > "$dst"
    elif [ ! -f "$dst" ] || [ -s "$dst" ]; then
      : > "$dst"                       # 原文件不存在：挂一个空的占住位置
    fi
  fi
  mount_arg "$dst" "$1" ro
}

has_worktree_config() {   # 仓库开了 extensions.worktreeConfig 时，每个 worktree 还有一份自己的 config.worktree
  grep -Eiq '^[[:space:]]*worktreeconfig[[:space:]]*=[[:space:]]*(true|yes|on|1)[[:space:]]*$' "$GIT_COMMON/config"
}

other_worktrees() {   # 同一仓库的其他 worktree：还不在容器里的，只读挂进来
  local d wt r
  for d in "$GIT_COMMON"/worktrees/*; do
    [ -d "$d" ] && [ ! -L "$d" ] || continue
    [ "$d" != "$GIT_ADMIN" ] || continue
    wt="$(first_line "$d/gitdir")"
    [ "$(basename "$wt")" = .git ] || continue
    wt="$(resolve_dir "$(dirname "$wt")" "$d")"
    [ -n "$wt" ] || continue
    [ "$(gitfile_target "$wt/.git")" = "$d" ] || continue   # 它自己的 .git 也得指回来才算数
    case "$wt/" in
      "$PROJ"/*) continue ;;                                # 已经在项目目录里
    esac
    if [ -n "$GIT_ROOT_RO" ]; then
      case "$wt/" in
        "$GIT_ROOT"/*) continue ;;                          # 已经随主仓库挂进来了
      esac
    fi
    r="$(deny_reason "$wt")"
    [ -z "$r" ] || continue
    mount_arg "$wt" "$wt" ro
    GIT_OTHERS=$((GIT_OTHERS + 1))
  done
}

git_mounts() {
  local r
  detect_git
  case "$GIT_MODE" in
    repo)
      # 让 .git 自己也是挂载点，容器里就没法把它整个改名换掉
      mount_arg "$GIT_COMMON" "$GIT_COMMON" rw
      ;;
    worktree)
      if [ -n "$GIT_ROOT" ]; then
        r="$(deny_reason "$GIT_ROOT")"
        if [ -z "$r" ]; then
          mount_arg "$GIT_ROOT" "$GIT_ROOT" ro
          GIT_ROOT_RO=1
        else
          say "主仓库 $GIT_ROOT 不挂进容器（${r}），容器里看不到它的文件"
        fi
      fi
      add_mount "$GIT_COMMON" rw                                   # 对象库和分支：提交要写
      protect_git_directory "$GIT_COMMON/worktrees"   # 别的 worktree 的状态：只读
      mount_arg "$GIT_ADMIN" "$GIT_ADMIN" rw                       # 这个 worktree 自己的 HEAD、暂存区
      pin_file "$GIT_ADMIN/commondir"
      pin_file "$PROJ/.git"
      ;;
    *) return 0 ;;
  esac
  pin_dir "$GIT_COMMON/hooks"
  pin_copy "$GIT_COMMON/config" config
  if has_worktree_config; then
    pin_copy "$GIT_COMMON/config.worktree" config.worktree
    if [ -n "$GIT_ADMIN" ]; then pin_copy "$GIT_ADMIN/config.worktree" config.worktree.own; fi
  fi
  other_worktrees
  if [ "$GIT_MODE" = worktree ]; then
    if [ -n "$GIT_ROOT_RO" ]; then
      say "git worktree：主仓库 $GIT_ROOT 只读可见，能写的只有当前目录"
    else
      say "git worktree：能写的只有当前目录"
    fi
    if [ "$GIT_OTHERS" -gt 0 ]; then say "另外只读挂了同一仓库的 $GIT_OTHERS 个 worktree"; fi
  fi
}
