# shellcheck shell=bash
policy() {   # 读 ARGS[] KIND[]；写 DENY（空 = 放行）、FINAL[]、NOTES
  local n="${#ARGS[@]}" i a v k sub rest part role=worker has_agent="" wt="" has_retry="" keep_open=""
  local start_flags=" " source="" selection=""
  OWN_DISPATCH=""
  OWN_SUB=""
  START_KEPT_DEFAULT=""
  WT_MANAGE=""
  WT_GROUP=""
  WT_NAME=""
  WT_START=""
  COUNT_START=""
  WT_JSON=""
  WT_REPLAY=""
  WT_TARGET=""
  WT_RETRY=""
  WT_SEND=""
  WT_RUN=""
  WT_GRANTS=()
  if is_lead; then role=lead; fi
  if [ "$role" != "$LAST_ROLE" ]; then
    if [ "$role" = lead ]; then log "这个会话被任命为领导：可以派活（只能派给 ${LEAD_AGENTS}）"; else log "这个会话不再是领导"; fi
    LAST_ROLE="$role"
  fi
  DENY=""
  NOTES=""
  FINAL=()

  [ "${KIND[0]}" = A ] || { DENY="命令不能以文件开头"; return; }
  case "${ARGS[0]}" in
    --version|--help)
      [ "$n" -eq 1 ] || { DENY="${ARGS[0]} 后面不能再跟别的"; return; }
      FINAL=("${ARGS[0]}")
      return ;;
    skills)
      # 只读：orca skills get <名字> [--full] [--reference references/<文件>.md]
      [ "$n" -ge 3 ] && [ "${ARGS[1]}" = get ] && [ "${KIND[1]}" = A ] && [ "${KIND[2]}" = A ] \
        || { DENY="skills 只能用 skills get <名字>"; return; }
      case "${ARGS[2]}" in
        ''|*[!a-z0-9-]*) DENY="skill 名字不对"; return ;;
      esac
      FINAL=(skills get "${ARGS[2]}")
      i=3
      while [ "$i" -lt "$n" ]; do
        a="${ARGS[$i]}"
        [ "${KIND[$i]}" = A ] || { DENY="这里不能放文件"; return; }
        case "$a" in
          --full) FINAL+=(--full) ;;
          --reference)
            i=$((i + 1))
            [ "$i" -lt "$n" ] && [ "${KIND[$i]}" = A ] || { DENY="--reference 后面要跟文件名"; return; }
            v="${ARGS[$i]}"
            rest="${v#references/}"
            case "$v" in references/*) ;; *) DENY="--reference 只能是 references/<文件>.md"; return ;; esac
            case "$rest" in
              ''|*[!a-z0-9.-]*|.*|*..*) DENY="--reference 只能是 references/<文件>.md"; return ;;
              *.md) ;;
              *) DENY="--reference 只能是 references/<文件>.md"; return ;;
            esac
            FINAL+=(--reference "$v") ;;
          *) DENY="skills get 不认识参数 $(clean "$a" 40)"; return ;;
        esac
        i=$((i + 1))
      done
      return ;;
    worktree)
      [ "$role" = lead ] || { DENY="工作树整理仅供已任命的领导使用"; return; }
      # 不传给 run_orca。专用处理器只从已验证的宿主记录重建命令。
      for ((i=1; i<n; i++)); do
        if [ "${KIND[$i]}" = F ]; then
          [ "${ARGS[$((i-1))]}" = --body-file ] && [ "${ARGS[$i]}" = "$PRIV/f.1" ] ||
            { DENY="表格只能用 --body-file 传入一次"; return; }
        elif [ "${ARGS[$((i-1))]}" = --body-file ]; then
          DENY="只接收表格内容，不接受宿主路径"; return
        fi
      done
      WT_MANAGE=1
      return ;;
    orchestration) ;;
    *)
      DENY="只能用 orca orchestration（worker 的那几条）"
      return ;;
  esac

  if [ "$n" -eq 1 ]; then FINAL=(orchestration --help); return; fi
  [ "${KIND[1]}" = A ] || { DENY="子命令的位置不能放文件"; return; }
  sub="${ARGS[1]}"
  if [ "$sub" = --help ]; then FINAL=(orchestration --help); return; fi
  if in_list "$sub" "$WORKER_SUBS"; then
    :
  elif [ "$role" = lead ] && in_list "$sub" "$LEAD_SUBS"; then
    :
  elif [ "$role" = lead ]; then
    DENY="领导也不能用 orchestration $(clean "$sub" 40)。能用的：${WORKER_SUBS},${LEAD_SUBS}"
    return
  else
    DENY="worker 不能用 orchestration $(clean "$sub" 40)（派活、建任务、读别人的信箱都是 coordinator 的事）"
    return
  fi

  FINAL=(orchestration "$sub")
  i=2
  while [ "$i" -lt "$n" ]; do
    a="${ARGS[$i]}"
    [ "${KIND[$i]}" = A ] || { DENY="文件内容只能跟在 --body-file 这类参数后面"; return; }
    if [ "$a" = --help ]; then
      FINAL=(orchestration "$sub" --help)
      NOTES=""; WT_GRANTS=(); WT_TARGET=""; WT_RETRY=""
      return
    fi
    # 委派只由宿主处理。选项可重复，目录不进入原生 CLI 或 Agent 参数。
    if [ "$sub" = worker-start ] && [ "$role" = lead ]; then
      case "$a" in
        -r|--ro|-w|--rw)
          i=$((i + 1))
          [ "$i" -lt "$n" ] && [ "${KIND[$i]}" = A ] && [[ "${ARGS[$i]}" = /* ]] ||
            { DENY="委派需要已有目录的绝对物理路径"; return; }
          case "$a" in -r|--ro) k=ro ;; *) k=rw ;; esac
          WT_GRANTS+=("$k" "${ARGS[$i]}")
          i=$((i + 1))
          continue ;;
      esac
    fi
    case "$a" in
      --*=*) DENY="参数和值请分开写（${a%%=*} <值>）"; return ;;
      --*) ;;
      *) DENY="多出来一段不认识的内容：$(clean "$a" 40)。带空格的值要加引号；以 - 开头的正文用 --body-file"; return ;;
    esac
    if [ "$sub" = worker-start ]; then
      case "$start_flags" in *" $a "*) DENY="派发选项不能重复"; return ;; esac
      start_flags="$start_flags$a "
      case "$a" in
        --task|--spec|--spec-file)
          [ -z "$source" ] || { DENY="--task / --spec / --spec-file 只能选一个"; return; }
          source="$a" ;;
      esac
    fi
    k=""
    if [ "$role" = lead ]; then k="$(flag_kind_lead "$sub" "$a")"; fi
    [ -n "$k" ] || k="$(flag_kind "$sub" "$a")"
    case "$k" in
      "") DENY="orchestration $sub 不能带 $(clean "$a" 40)：$(why_not "$a")"; return ;;
      bool)
        if [ "$a" = --keep-open ]; then keep_open=1; fi
        if [ "$a" = --json ]; then WT_JSON=1; fi
        FINAL+=("$a"); i=$((i + 1)); continue ;;
    esac

    # 其余种类都带一个值
    i=$((i + 1))
    [ "$i" -lt "$n" ] || { DENY="$a 后面缺值"; return; }
    v="${ARGS[$i]}"
    if [ "$k" = file ]; then
      [ "${KIND[$i]}" = F ] || { DENY="$a 的内容没有传过来"; return; }
      if [ "$sub" = worker-start ] && ! LC_ALL=C grep -q '[^[:space:]]' "$v"; then
        DENY="派发说明为空"; return
      fi
      FINAL+=("$a" "$v")          # v 是桥自己刚写好的临时文件，不是容器给的路径
      i=$((i + 1))
      continue
    fi
    [ "${KIND[$i]}" = A ] || { DENY="$a 后面不能放文件"; return; }
    case "$v" in
      -*) DENY="$a 的值不能以 - 开头。这样的正文写进文件，用 --body-file 传"; return ;;
    esac
    case "$k" in
      strip)
        case "$a" in
          --to) NOTES="${NOTES}ccbox: 桥去掉了 --to：这里发的信只会到派活给你的 coordinator。
" ;;
          --from) [ "$v" = "$HANDLE" ] || NOTES="${NOTES}ccbox: 桥去掉了 --from：只能以本终端的身份发信。
" ;;
        esac ;;
      text)
        if [ "$sub" = worker-start ] && [ "$a" = --spec ] && [[ ! "$v" =~ [^[:space:]] ]]; then
          DENY="派发说明为空"; return
        fi
        FINAL+=("$a" "$v") ;;
      id)
        ok_id "$v" || { DENY="$a 的值不像一个编号"; return; }
        if [ "$a" = --retry-of ]; then has_retry=1; WT_RETRY="$v"; fi
        if [ "$sub" = send ] && [ "$a" = --run ]; then
          [ -z "$WT_RUN" ] || { DENY="--run 不能重复"; return; }
          WT_RUN="$v"
        fi
        if [ "$a" = --retry-request ]; then WT_REPLAY=1; fi
        if [ "$a" = --dispatch ]; then
          # 归属核验和真实命令必须针对同一个派发，不能依赖 CLI 对重复参数的取舍。
          [ -z "$OWN_DISPATCH" ] || { DENY="--dispatch 不能重复"; return; }
          OWN_DISPATCH="$v"
        fi
        FINAL+=("$a" "$v") ;;
      enum:*)
        in_list "$v" "${k#enum:}" || { DENY="$a 在这里只能是 ${k#enum:}"; return; }
        FINAL+=("$a" "$v") ;;
      worktree)
        wt="$v"
        case "$wt" in
          current|new-child) FINAL+=(--worktree "$wt") ;;
          identity:wt2:local:?*|?*::/*) WT_TARGET="$wt" ;; # 绝不加入 FINAL
          *) DENY="--worktree 只接受 current、new-child、本仓完整 ID 或实例 selector"; return ;;
        esac ;;
      num)
        case "$v" in
          ''|*[!0-9]*) DENY="$a 要是一个整数"; return ;;
        esac
        [ "${#v}" -le 6 ] || { DENY="$a 太大了"; return; }
        FINAL+=("$a" "$v") ;;
      group)
        [ -z "$WT_GROUP" ] && [ -n "$v" ] && [ "${#v}" -le 128 ] ||
          { DENY="--group 不能为空、过长或重复"; return; }
        WT_GROUP="$v" ;;  # 桥的参数，绝不传给 Orca
      name)
        [ -z "$WT_NAME" ] || { DENY="--name 不能重复"; return; }
        WT_NAME="$v"
        case "$v" in
          ''|.*|*[!A-Za-z0-9._-]*) DENY="$a 只能用字母、数字、点、下划线、连字符，不能以点开头"; return ;;
        esac
        [ "${#v}" -le 64 ] || { DENY="$a 太长了"; return; }
        FINAL+=("$a" "$v") ;;
      control)
        [ -n "${TEAM:-}" ] && [ "$v" = session ] ||
          { DENY="--model-control session 需要本版受管桥"; return; }
        selection=session ;;  # 宿主票据，绝不向 Orca 透传
      model)
        if [ -n "${TEAM:-}" ] && [ -z "$selection" ]; then selection=launch; fi
        case "$v" in
          # 模型名原样交给 Orca 和对方的 CLI，这里只挡掉不像模型名的写法；[] 留给 opus[1m] 这类写法
          ''|[!A-Za-z0-9_]*|*[!]A-Za-z0-9_.:/@+[-]*) DENY="$a 的值不像一个模型编号"; return ;;
        esac
        [ "${#v}" -le 120 ] || { DENY="$a 太长了"; return; }
        FINAL+=("$a" "$v") ;;
      idjson)
        [ -n "$v" ] && [ -z "$(printf '%s' "$v" | tr -d 'A-Za-z0-9_.:, "[]-')" ] && [ "${#v}" -le 4000 ] \
          || { DENY="$a 要是任务编号组成的 JSON 数组，例如 [\"task_1\",\"task_2\"]"; return; }
        if [ "$sub" = worker-start ] && ! printf '%s\n' "$v" | LC_ALL=C grep -Eq '^ *\[ *("[A-Za-z0-9_.:-]+" *(, *"[A-Za-z0-9_.:-]+" *)*)?\] *$'; then
          DENY="依赖必须是任务编号组成的 JSON 数组"; return
        fi
        FINAL+=("$a" "$v") ;;
      agent)
        in_list "$v" "$LEAD_AGENTS" || { DENY="只能把活派给装在 ccbox 容器里的 agent：${LEAD_AGENTS}"; return; }
        has_agent=1
        FINAL+=("$a" "$v") ;;
      dispatch)
        [ -z "$WT_SEND" ] || { DENY="--to 不能重复"; return; }
        case "$v" in
          dispatch:*) ok_id "${v#dispatch:}" || { DENY="$a 的值不对"; return; } ;;
          *) DENY="领导发信只能发给自己派出去的 worker：--to dispatch:<派发编号>。不带 --to 时发给派活给你的那一方"; return ;;
        esac
        WT_SEND="${v#dispatch:}"
        FINAL+=("$a" "$v") ;;
      types)
        case "$v" in
          ''|*[!a-z_,]*) DENY="$a 的值不对"; return ;;
        esac
        FINAL+=("$a" "$v") ;;
      path)
        ok_path "$v" || { DENY="$a 只能是相对路径，或项目目录里的路径"; return; }
        FINAL+=("$a" "$v") ;;
      paths)
        rest="$v"
        while :; do
          part="${rest%%,*}"
          ok_path "$part" || { DENY="$a 里的路径只能是相对路径，或项目目录里的路径"; return; }
          case "$rest" in *,*) rest="${rest#*,}" ;; *) break ;; esac
        done
        FINAL+=("$a" "$v") ;;
      own)
        [ -n "$HANDLE" ] && [ "$v" = "$HANDLE" ] || { DENY="$a 只能是这个终端自己的 handle"; return; }
        FINAL+=("$a" "$v") ;;
      *) DENY="桥的白名单写错了（${k}）"; return ;;
    esac
    i=$((i + 1))
  done

  if [ "$role" = lead ] && in_list "$sub" "$LEAD_OWNED_SUBS"; then
    [ -n "$OWN_DISPATCH" ] || { DENY="orchestration $sub 要用 --dispatch 指定是哪个 worker"; return; }
    OWN_SUB="$sub"   # handle() 在执行前向 Orca 核对归属（要跑 orca，不在这里做）
  fi
  if [ -n "$WT_SEND" ]; then OWN_SUB=send; OWN_DISPATCH="$WT_SEND"; fi

  if [ "$sub" = worker-start ]; then   # 只有领导能走到这里
    if [ -n "$selection" ]; then WT_GRANTS+=(selection "$selection"); fi
    if [ "${#WT_GRANTS[@]}" -gt 0 ]; then
      [ -z "$WT_REPLAY" ] || { DENY="不能通过 --retry-request 重放委派，请先核对原派发"; return; }
      [ -z "$has_retry" ] || [ -n "$wt" ] || { DENY="委派重试要明确指定 --worktree"; return; }
    fi
    [ -n "$has_agent" ] || { DENY="worker-start 要用 --agent 指定让谁干（${LEAD_AGENTS}）"; return; }
    [ -n "$source" ] || { DENY="派发需要 --task / --spec / --spec-file"; return; }
    if [ -n "$has_retry" ] && [ "$source" != --task ]; then
      DENY="--retry-of 需要指定 --task"; return
    fi
    if [ -n "$WT_TARGET" ] && { [ -n "$WT_NAME" ] || [ -n "$WT_REPLAY" ]; }; then
      DENY="已有树不能带 --name 或 --retry-request。先查原派发及 worktree dispatch-verify"; return
    fi
    # 新建的工作区不跑仓库自带的 setup 脚本（Orca 会在宿主机上直接执行它）。现有工作区本来就不跑，也不收这个参数
    if [ "$wt" = new-child ]; then
      FINAL+=(--setup skip)
      if [ -z "$WT_REPLAY" ]; then WT_START=1; fi
    fi
    if [ -n "$WT_GROUP" ] && [ -z "$WT_START" ]; then
      DENY="--group 只用于新派发的 new-child"; return
    fi
    # Orca 1.4.310：开在新工作区（new-child）的 worker，orca 命令行启动后会自己调一次 keep-open
    # （回执里的 keepOpenByDefault），终端记成 retained/user_requested，干完不会自动关。提醒领导要自己回收
    if [ "$wt" = new-child ] && [ -z "$keep_open" ]; then START_KEPT_DEFAULT=1; fi
    # 没写 --worktree 时明说用领导自己的工作区，不留给 Orca 去选默认值（重试沿用原来那次的工作区，不加）
    if [ -z "$wt" ] && [ -z "$has_retry" ]; then FINAL+=(--worktree current); fi
    COUNT_START=1  # 预检完成、实际调用 Orca 前才计入限流
  fi
}
