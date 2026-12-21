# shellcheck shell=bash
# ------------------------------------------------------------------ 白名单
#
# 参数种类：
#   bool     不带值
#   text     任意文字（不能以 - 开头：那样的内容写进文件用 --body-file）
#   id       编号：只含字母、数字和 _ . : -
#   enum:…   只能是列出的值
#   types    逗号分隔的消息类型名
#   path     一个路径：相对路径，或项目目录里面的绝对路径；不能有 ..
#   paths    逗号分隔的多个路径，规则同上
#   file     文件内容（容器里的替身读好传来的）
#   own      只能是本终端自己的 handle
#   strip    连同它的值一起去掉
#   num      一个不大的整数
#   name     新工作区的名字：字母、数字、点、下划线、连字符
#   model    模型编号
#   idjson   编号组成的 JSON 数组，例如 ["task_1","task_2"]
#   agent    只能是允许派活的那几个 agent（LEAD_AGENTS）
#   dispatch 只能是 dispatch:<派发编号>
#   worktree current/new-child 用现有路径，其余仅作宿主清单查询键
#   空       不允许
flag_kind() {   # $1 子命令，$2 参数名
  case "$1 $2" in
    "send --subject"|"send --body"|"send --phase") echo text ;;
    "send --body-file") echo file ;;
    "send --type") echo "enum:status,worker_done,escalation,heartbeat" ;;
    "send --priority") echo "enum:normal,high,urgent" ;;
    "send --outcome") echo "enum:succeeded,failed" ;;
    "send --thread-id"|"send --task-id"|"send --dispatch-id"|"send --retry-request"|"send --dispatch-capability") echo id ;;
    "send --files-modified") echo paths ;;
    "send --report-path") echo path ;;
    "send --json"|"send --full") echo bool ;;
    "send --from"|"send --to") echo strip ;;

    "check --unread"|"check --peek"|"check --all"|"check --format"|"check --json"|"check --full") echo bool ;;
    "check --ack"|"check --retry-request") echo id ;;
    "check --types") echo types ;;
    "check --terminal") echo own ;;

    "reply --id"|"reply --retry-request") echo id ;;
    "reply --body") echo text ;;
    "reply --body-file") echo file ;;
    "reply --json"|"reply --full") echo bool ;;
    "reply --from") echo strip ;;

    "ask --question"|"ask --options") echo text ;;
    "ask --retry-request"|"ask --dispatch-capability") echo id ;;
    "ask --json"|"ask --full") echo bool ;;
    "ask --from"|"ask --to") echo strip ;;

    "brief --dispatch") echo id ;;
    "brief --json"|"brief --full") echo bool ;;

    "request-show --request") echo id ;;
    "request-show --json"|"request-show --full") echo bool ;;

    "task-update --note") echo text ;;
    "task-update --note-file") echo file ;;
    "task-update --retry-request"|"task-update --dispatch-capability") echo id ;;
    "task-update --json"|"task-update --full") echo bool ;;
    "task-update --from") echo strip ;;
  esac
}

why_not() {   # 给常见的被拒参数一句解释
  case "$1" in
    --wait|--timeout-ms|--resume)
      echo "桥不转发会一直等着的命令。结束这一轮就行：有回信时 Orca 会叫醒你，到时再运行 orca orchestration check" ;;
    --on|--on-client|--environment|--pairing-code|--include-remote)
      echo "不能指定别的机器" ;;
    --terminal)
      echo "只能让 Orca 新开一个 agent 终端来起 worker，不能指定已有的终端" ;;
    --setup|--repo|--base-branch|--comment)
      echo "新工作区只能从你自己的工作区分出来（--worktree new-child），仓库自带的 setup 脚本不会运行；需要装依赖的话让 worker 自己在容器里装" ;;
    --run)
      echo "不能指定 Run：这里只能用自己这次派发的信箱" ;;
    --file|--payload)
      echo "不能用 $1：正文用 --body 或 --body-file" ;;
    --interrupt|--delivery|--for|--chat|--item)
      echo "这是 coordinator 或 bot 用的参数" ;;
    --id|--status|--result)
      echo "worker 只能用 task-update --note 记进度，不能改任务状态" ;;
    *) echo "这个参数不在允许的范围里" ;;
  esac
}

ok_id() {
  case "$1" in
    ''|*[!A-Za-z0-9_.:-]*) return 1 ;;
  esac
  [ "${#1}" -le 200 ]
}

ok_path() {
  local p="$1"
  case "$p" in
    ''|-*) return 1 ;;
    ..|../*|*/..|*/../*) return 1 ;;
  esac
  case "$p" in
    /*)
      [ -n "$PROJ" ] || return 1
      case "$p" in
        "$PROJ"|"$PROJ"/*) ;;
        *) return 1 ;;
      esac ;;
  esac
  return 0
}

in_list() {   # $1 值，$2 逗号分隔的清单
  case "$1" in
    ''|*,*) return 1 ;;
  esac
  case ",$2," in
    *",$1,"*) return 0 ;;
  esac
  return 1
}

WORKER_SUBS="send,check,reply,ask,brief,request-show,task-update"

# ---- 领导（coordinator）
# 被你任命为领导的会话多放行下面这些。任命记在桥的临时目录里（$PRIV/lead），容器够不着：
# 启动时用 ccbox --lead，或者之后在 Mac 上用 ccbox lead。每条请求都现查，撤销立刻生效。
#
# 领导能做的是「指挥」：建任务、让 Orca 新开一个装在容器里的 agent 去干、看它的输出、给它发信、停掉它，
# 干完以后回收它的终端（worker-release），或者留着它继续用（worker-keep-open）。
# 停止、回收、保留只能对自己的 worker：派发所在的 Run 要由本终端协调（见 own_check，向 Orca 核对）。
# 堵住的三处（都是能绕出容器的口子）：
#   --terminal、dispatch       把任务打进一个已有的终端。目标要是 Mac 上的 shell，打进去的字会被当命令执行
#   --worktree path:… 等       把任意宿主机目录指定成 worker 的工作区
#   仓库自带的 setup 脚本      新建工作区时 Orca 在宿主机上直接执行它，而这个脚本容器里改得了：一律 --setup skip
LEAD_SUBS="run-create,run-current,run-list,run-show,task-create,task-list,worker-start,worker-show,worker-read,worker-list,worker-stop,worker-release,worker-keep-open,dispatch-show"
# 这几条会关终端或改终端的去留，只能对本终端协调的 Run 里的派发用
LEAD_OWNED_SUBS="worker-stop,worker-release,worker-keep-open"
LEAD_AGENTS="${CCBOX_ORCA_LEAD_AGENTS:-claude,codex}"   # 领导只能把活派给这些 agent：它们在 Orca 里的启动命令都得是 ccbox
LEAD_MAX="${CCBOX_ORCA_LEAD_MAX:-6}"                    # 每 LEAD_WINDOW 秒最多起几个 worker（防止失控地一直派）
LEAD_WINDOW="${CCBOX_ORCA_LEAD_WINDOW:-600}"
LEAD_STARTS=""
LAST_ROLE=worker

is_lead() { [ -f "$PRIV/lead" ] && [ ! -L "$PRIV/lead" ]; }

reserve_start() {   # 只在真正调用 worker-start 前计一次，失败回执也可能已有副作用
  local now t keep="" n=0
  now="$(date +%s)"
  for t in $LEAD_STARTS; do
    if [ $((now - t)) -lt "$LEAD_WINDOW" ]; then keep="$keep $t"; n=$((n + 1)); fi
  done
  LEAD_STARTS="$keep"
  [ "$n" -lt "$LEAD_MAX" ] || return 1
  if [ "${1:-}" = check ]; then return 0; fi
  LEAD_STARTS="$LEAD_STARTS $now"
  return 0
}

flag_kind_lead() {   # $1 子命令，$2 参数名。领导多出来的参数；这里没有的回到 worker 那张表
  case "$2" in
    --environment) echo "enum:local"; return ;;
  esac
  case "$1 $2" in
    "send --to") echo dispatch ;;
    "send --interrupt") echo bool ;;
    # Orca 叫醒领导时给的命令是 check --run <Run> --terminal <自己>。读的仍然只是自己的信箱
    "check --run"|"send --run"|"reply --run") echo id ;;

    "run-create --objective") echo text ;;
    "run-create --retry-request") echo id ;;
    "run-list --limit"|"worker-read --limit"|"worker-list --limit") echo num ;;
    "run-list --cursor"|"run-show --cursor"|"worker-read --cursor"|"worker-list --cursor") echo id ;;
    "run-show --id") echo id ;;
    "run-show --removed") echo bool ;;

    "task-create --spec"|"task-create --task-title"|"task-create --display-name") echo text ;;
    "task-create --spec-file") echo file ;;
    "task-create --deps") echo idjson ;;
    "task-create --parent"|"task-create --run"|"task-create --retry-request") echo id ;;
    "task-list --status"|"task-list --run") echo id ;;
    "task-list --ready"|"task-list --brief") echo bool ;;
    "task-update --id"|"task-update --status"|"task-update --run") echo id ;;
    "task-update --result") echo text ;;

    "worker-start --task"|"worker-start --parent"|"worker-start --retry-of"|"worker-start --run"|"worker-start --for") echo id ;;
    "worker-start --retry-request"|"worker-start --effort") echo id ;;
    "worker-start --spec"|"worker-start --task-title") echo text ;;
    "worker-start --spec-file") echo file ;;
    "worker-start --deps") echo idjson ;;
    "worker-start --keep-open") echo bool ;;
    "worker-start --agent") echo agent ;;
    "worker-start --model") echo model ;;
    "worker-start --model-control") echo control ;;
    "worker-start --worktree") echo worktree ;;
    "worker-start --name") echo name ;;
    "worker-start --group") echo group ;;

    "worker-show --dispatch"|"worker-read --dispatch"|"worker-stop --dispatch"|"worker-list --run"|"dispatch-show --task") echo id ;;
    "worker-release --dispatch"|"worker-keep-open --dispatch") echo id ;;
    "worker-stop --retry-request"|"worker-release --retry-request"|"worker-keep-open --retry-request") echo id ;;
    "worker-read --source") echo "enum:auto,transcript,terminal" ;;
    "worker-list --terminal-state") echo "enum:active,reclaimable,retained,release_pending,release_unknown,released" ;;
    "dispatch-show --preamble") echo bool ;;
    *)
      if in_list "$1" "$LEAD_SUBS"; then
        case "$2" in
          --json|--full) echo bool ;;
          --from) echo strip ;;
        esac
      fi ;;
  esac
}
