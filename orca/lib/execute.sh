# shellcheck shell=bash
# ------------------------------------------------------------------ 执行和回复
# 只记录已放行的命令、选项名和有限的诊断值。绝不因记录日志打开请求中的路径。
describe() {
  local a prev="" out="" i=0
  for a in "$@"; do
    i=$((i + 1))
    case "$i:$a" in
      1:*|2:*|*:--*) out="$out $a" ;;
      *)
        case "$prev" in
          --agent|--worktree|--model|--type|--outcome) out="$out $a" ;;
          *) out="$out <${#a} 字节>" ;;
        esac ;;
    esac
    prev="$a"
  done
  printf '%s' "${out# }"
}

run_orca() {   # 用 FINAL 跑真的 orca；输出在 $PRIV/out、$PRIV/err，退出码在 RC
  local opid wpid i
  : > "$PRIV/out"
  : > "$PRIV/err"
  (
    if [ -n "$ORIG_LC_ALL_SET" ]; then LC_ALL="$ORIG_LC_ALL"; export LC_ALL; else unset LC_ALL; fi
    # 钉在这台机器的 Orca 上：不管外面的 shell 里设过什么，都不连别的服务器
    unset ORCA_ENVIRONMENT ORCA_PAIRING_CODE ORCA_REMOTE_PAIRING
    if [ -n "$PROJ" ]; then cd "$PROJ" 2>/dev/null || cd /; fi
    exec "$ORCA_BIN" "${FINAL[@]}" </dev/null >"$PRIV/out" 2>"$PRIV/err"
  ) &
  opid=$!
  CUR_OPID="$opid"
  (
    i=0
    while [ "$i" -lt "$CMD_TIMEOUT" ]; do
      sleep 1
      kill -0 "$opid" 2>/dev/null || exit 0
      i=$((i + 1))
    done
    : > "$PRIV/timedout"
    kill -TERM "$opid" 2>/dev/null
    sleep 2
    kill -KILL "$opid" 2>/dev/null
  ) >/dev/null 2>&1 &
  wpid=$!
  wait "$opid" 2>/dev/null
  RC=$?
  CUR_OPID=""
  { kill "$wpid"; wait "$wpid"; } >/dev/null 2>&1
  if [ -e "$PRIV/timedout" ]; then
    rm -f "$PRIV/timedout"
    RC=124
    printf 'ccbox: 这条 orca 命令跑了 %s 秒没结束，桥把它停了。它可能已经生效：不要直接重试，先用 orca orchestration request-show 核对。\n' "$CMD_TIMEOUT" >> "$PRIV/err"
  fi
}

orca_json() {   # $1 存输出的文件，其余是 orca 的参数。借用 run_orca（它用 FINAL、写 out/err、设 RC），完了把 FINAL 还原
  local outf="$1" saved
  shift
  saved=("${FINAL[@]}")
  FINAL=("$@")
  run_orca
  cp "$PRIV/out" "$outf" 2>/dev/null || : > "$outf"
  FINAL=("${saved[@]}")
}
