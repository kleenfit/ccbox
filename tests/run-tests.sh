#!/bin/bash
# usage: run-tests.sh <bridge> <shim>
unset CDPATH
export -n CCBOX_TEST_TOKEN
here="$(cd "$(dirname "$0")" && pwd -P)" || exit 1
BRIDGE="${1:-$here/../orca/bridge}"; export SHIM="${2:-$here/../orca/shim}"
umask 077
HOME="$(export CCBOX_TEST_TOKEN; python3 -ISB "$here/fixture_paths.py" bridge)" || exit 1
unset CCBOX_TEST_TOKEN
export HOME TMPDIR="$HOME" GIT_CEILING_DIRECTORIES="$HOME" PYTHONDONTWRITEBYTECODE=1
BPID=""
finish() {
  if [ -n "${BPID:-}" ]; then stop_bridge; fi
}
trap finish EXIT
export LAB="$HOME/lab/t$$"; mkdir -p "$LAB/proj" || exit 1
cp "$here/fake-orca" "$here/fake-docker" "$HOME/lab/" || exit 1
chmod u+x "$HOME/lab/fake-orca" "$HOME/lab/fake-docker" || exit 1
export CCBOX_ORCA_WAIT_READY=5 CCBOX_ORCA_WAIT_REPLY=35
PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); echo "  PASS $*"; }
bad() { FAIL=$((FAIL+1)); echo "  FAIL $*"; }
reset_state() {
  printf '%s\n' '{"runs": {"run_A": "term_lead", "run_B": "term_other"},
 "dispatches": {
  "ctx_done1":  {"run": "run_A", "term": "term_w1", "state": "succeeded", "release": "not_requested", "obs": "live"},
  "ctx_auto":   {"run": "run_A", "term": "term_wc", "state": "'"${auto_state:-ready}"'", "release": "retained", "reason": "user_requested", "obs": "live"},
  "ctx_active": {"run": "run_A", "term": "term_w2", "state": "active",    "release": "not_requested", "obs": "live"},
  "ctx_other":  {"run": "run_B", "term": "term_w3", "state": "succeeded", "release": "not_requested", "obs": "live"},
  "ctx_keep":   {"run": "run_A", "term": "term_w4", "state": "succeeded", "release": "not_requested", "obs": "live"},
  "ctx_stuck":  {"run": "run_A", "term": "term_w5", "state": "succeeded", "release": "not_requested", "obs": "live"},
  "ctx_old":    {"run": "run_A", "term": "term_w6", "state": "succeeded", "release": "not_requested", "obs": "live"},
  "ctx_kept30": {"run": "run_A", "term": "term_w7", "state": "succeeded", "release": "retained", "reason": "user_requested", "obs": "live"},
  "ctx_ukept":  {"run": "run_A", "term": "term_w8", "state": "succeeded", "release": "retained", "reason": "user_kept", "obs": "live"},
  "ctx_first":  {"run": "run_A", "term": "term_w9", "state": "succeeded", "release": "retained", "reason": "user_requested", "obs": "live", "owner": "ctx_follow"},
  "ctx_follow": {"run": "run_A", "term": "term_w9", "state": "succeeded", "release": "retained", "reason": "user_requested", "obs": "live"},
  "ctx_slow":   {"run": "run_A", "term": "term_wa", "state": "succeeded", "release": "retained", "reason": "user_requested", "obs": "live", "slow": true},
  "ctx_busy":   {"run": "run_A", "term": "term_wb", "state": "active", "release": "not_requested", "obs": "live"}}}' > "$LAB/state.json"
  printf '%s\n' "c1 term_w1 exits" "c2 term_w2 exits" "c3 term_w3 exits" "c4 term_w4 exits" "c5 term_w5 stuck" \
    "c7 term_w7 exits" "c8 term_w8 exits" "c9 term_w9 exits" "ca term_wa exits" "cb term_wb exits" "cc term_wc ${auto_exit:-stuck}" | awk '{printf "%s%062d %s %s\n",$1,0,$2,$3}' > "$LAB/containers"
  : > "$LAB/orca-calls.log"; : > "$LAB/docker-calls.log"
}
start_bridge() {   # $1 = lead|worker
  PRIV="$LAB/priv-$1"; mkdir "$PRIV" || exit 1
  printf '%064d\n' 0 | tr 0 a > "$PRIV/cid"
  [ "$1" = lead ] && : > "$PRIV/lead"
  export CCBOX_ORCA_DIR="$LAB/relay-$1-${trial:-default}"
  ORCA_TERMINAL_HANDLE=term_$1 CCBOX_ORCA_BIN="$HOME/lab/fake-orca" CCBOX_ORCA_LOG="$LAB/bridge.log" \
    CCBOX_ORCA_DOCKER="$HOME/lab/fake-docker" CCBOX_ORCA_LEAD_AGENTS=claude,codex,antigravity,cursor \
    CCBOX_ORCA_CONFIRM_WAIT="${WAIT_FOR_TEST:-4}" CCBOX_ORCA_IDLE=5 CCBOX_ORCA_LEAD_MAX="${LEADMAX:-6}" \
    bash "$BRIDGE" "$PRIV" "$LAB/proj" "test" "${2:-}" &
  BPID=$!
  for i in $(seq 1 50); do [ -p "$CCBOX_ORCA_DIR/in" ] && break; sleep 0.1; done
}
stop_bridge() { kill "$BPID" 2>/dev/null; wait "$BPID" 2>/dev/null; BPID=""; }
call() {   # runs shim, captures stdout/stderr/rc
  OUT="$(bash "$SHIM" "$@" 2>"$LAB/err")"; RC=$?; ERR="$(cat "$LAB/err")"
}
reached() { grep -c -- "$1" "$LAB/orca-calls.log"; }
running() { awk -v t="$1" '$2==t' "$LAB/containers" | wc -l | tr -d ' '; }

echo "== worker session (not lead)"
reset_state; start_bridge worker
call orchestration worker-release --dispatch ctx_done1
[ "$RC" = 126 ] && [ "$(reached 'worker-release')" = 0 ] && ok "worker cannot worker-release (rc 126, never reached orca)" || bad "worker release rc=$RC"
call orchestration worker-keep-open --dispatch ctx_done1
[ "$RC" = 126 ] && ok "worker cannot worker-keep-open" || bad "worker keep-open rc=$RC"
call orchestration worker-stop --dispatch ctx_active
[ "$RC" = 126 ] && ok "worker cannot worker-stop" || bad "worker stop rc=$RC"
call orchestration send --type worker_done --outcome succeeded --body hi
[ "$RC" = 0 ] && ok "worker send worker_done still allowed" || bad "worker send rc=$RC $ERR"
stop_bridge

echo "== lead session"
reset_state; start_bridge lead
call orchestration worker-release --dispatch ctx_done1
[ "$RC" = 0 ] && echo "$OUT" | grep -q 'state=released' && ok "lead releases own settled worker (state=released)" || bad "release own rc=$RC out=$OUT err=$ERR"
[ "$(running term_w1)" = 0 ] && echo "$ERR" | grep -q '已确认' && ok "container of released worker confirmed gone + reported" || bad "confirm: running=$(running term_w1) err=$ERR"
call orchestration worker-release --dispatch ctx_done1
echo "$OUT" | grep -q 'already_released' && [ "$RC" = 0 ] && ok "repeat release -> already_released (idempotent)" || bad "repeat: $OUT"
echo "$ERR" | grep -q '没找到这个终端还在运行的容器' && ok "repeat release: honest note, no false claim" || bad "repeat note: $ERR"
call orchestration worker-release --dispatch ctx_other
[ "$RC" = 126 ] && echo "$ERR" | grep -q '不是由这个终端协调' && [ "$(reached 'worker-release --dispatch ctx_other')" = 0 ] && ok "lead cannot release a worker of another Run (never reached orca)" || bad "other-run release rc=$RC err=$ERR"
[ "$(running term_w3)" = 1 ] && ok "other Run's container untouched" || bad "other container touched"
call orchestration worker-stop --dispatch ctx_other
[ "$RC" = 126 ] && [ "$(reached 'worker-stop --dispatch ctx_other')" = 0 ] && ok "lead cannot stop a worker of another Run (new check)" || bad "other-run stop rc=$RC"
call orchestration worker-keep-open --dispatch ctx_keep
[ "$RC" = 0 ] && echo "$OUT" | grep -q 'state=retained' && [ "$(running term_w4)" = 1 ] && ok "keep-open retains worker, container untouched" || bad "keep-open rc=$RC $OUT"
call orchestration worker-stop --dispatch ctx_active
[ "$RC" = 0 ] && echo "$OUT" | grep -q 'closed_agent_terminal' && [ "$(running term_w2)" = 0 ] && echo "$ERR" | grep -q '已确认' && ok "stop active worker: terminal closed, container confirmed gone (observation path)" || bad "stop active rc=$RC out=$OUT err=$ERR run=$(running term_w2)"
call orchestration worker-stop --dispatch ctx_done1
echo "$OUT" | grep -q 'processAction=none' && ok "worker-stop on settled worker -> processAction=none (as in production log)" || bad "stop settled: $OUT"
call orchestration worker-release --dispatch ctx_stuck
[ "$(running term_w5)" = 0 ] && echo "$ERR" | grep -q 'docker stop' && grep -q 'stop -t 10 c5' "$LAB/docker-calls.log" && ok "container ignoring hang-up: stopped by bridge after wait, only c5" || bad "stuck: running=$(running term_w5) err=$ERR"
call orchestration worker-release --dispatch ctx_old
[ "$RC" = 0 ] && echo "$ERR" | grep -q '没有这个标签' && ok "pre-update container without label: no false 'confirmed' claim" || bad "old: $ERR"
grep -q ' stop ' "$LAB/docker-calls.log" && [ "$(grep -c ' stop ' "$LAB/docker-calls.log")" = 1 ] && ok "docker stop issued exactly once in whole lead run" || bad "stop count $(grep -c ' stop ' "$LAB/docker-calls.log")"
call orchestration worker-release
[ "$RC" = 126 ] && echo "$ERR" | grep -q -- '--dispatch' && ok "release without --dispatch denied" || bad "no dispatch rc=$RC"
call orchestration worker-release --dispatch 'ctx_x;rm'
[ "$RC" = 126 ] && ok "bad dispatch id denied" || bad "bad id rc=$RC"
call orchestration worker-release --dispatch ctx_nope
[ "$RC" = 126 ] && echo "$ERR" | grep -q '查不到这个派发' && ok "unknown dispatch -> denied with reason (fail closed)" || bad "unknown rc=$RC err=$ERR"
call orchestration worker-release --help
[ "$RC" = 0 ] && ok "worker-release --help allowed" || bad "help rc=$RC"
call orchestration worker-release --dispatch ctx_done1 --retry-request req_1
[ "$RC" = 0 ] && ok "--retry-request accepted" || bad "retry rc=$RC $ERR"
call orchestration worker-release --dispatch ctx_done1 --terminal term_w1
[ "$RC" = 126 ] && ok "--terminal still refused on release" || bad "terminal rc=$RC"
for m in 'opus[1m]' grok-4.7-high claude-opus-5-5 gpt-5.5-codex-high-fast 'anthropic/claude-x@2026' ; do
  call orchestration worker-start --spec s --agent cursor --model "$m" --worktree new-child --name n1
  [ "$RC" = 0 ] && grep -q -F -- "--model $m" "$LAB/orca-calls.log" && ok "model '$m' passed through verbatim" || bad "model $m rc=$RC $ERR"
done
for m in 'bad model' '-x' 'a;b' '$(id)'; do
  call orchestration worker-start --spec s --agent cursor --model "$m" --worktree new-child --name n2
  [ "$RC" = 126 ] && ok "model '$m' rejected" || bad "model $m rc=$RC"
done
call orchestration worker-start --spec s --agent claude --worktree new-child --name n3 --keep-open
grep -q 'worker-start .*--keep-open.*--setup skip' "$LAB/orca-calls.log" && ok "worker-start --keep-open allowed, --setup skip still forced" || bad "keepopen start"
sleep 1; : > "$LAB/lead-rate-reset"
stop_bridge
echo "== lead (fresh session): Orca 1.4.310 default keep-open on new-child, follow-ups, user keep, slow close"
reset_state; LEADMAX=50 start_bridge lead
call orchestration worker-start --spec s --agent claude --worktree new-child --name nc
[ "$RC" = 0 ] && echo "$ERR" | grep -q 'Orca 默认一直留着' && ok "new-child start: leader told it stays open until released" || bad "nc note: $ERR"
call orchestration worker-start --spec s --agent claude --worktree new-child --name nk --keep-open
[ "$RC" = 0 ] && ! echo "$ERR" | grep -q 'Orca 默认一直留着' && ok "explicit --keep-open: started, no default note" || bad "nk rc=$RC err=$ERR"
call orchestration worker-start --spec s --agent claude --name cur
[ "$RC" = 0 ] && ! echo "$ERR" | grep -q 'Orca 默认一直留着' && ok "--worktree current (bridge default): started, no note" || bad "cur rc=$RC err=$ERR"
call orchestration worker-release --dispatch ctx_kept30
[ "$RC" = 0 ] && echo "$OUT" | grep -q 'state=released' && [ "$(running term_w7)" = 0 ] && echo "$ERR" | grep -q '已确认' && ok "retained/user_requested (the 30-worker case) is released, container confirmed gone" || bad "kept30 rc=$RC out=$OUT err=$ERR"
call orchestration worker-release --dispatch ctx_ukept
echo "$OUT" | grep -q 'user_kept' && [ "$(running term_w8)" = 1 ] && echo "$ERR" | grep -q '保持打开' && ok "user's own Keep open respected: nothing closed, leader told why" || bad "ukept out=$OUT err=$ERR"
call orchestration worker-release --dispatch ctx_first
echo "$OUT" | grep -q 'ownership_transferred' && [ "$(running term_w9)" = 1 ] && echo "$ERR" | grep -q 'ctx_follow' && ok "old dispatch after follow-up: no close, leader pointed at ctx_follow" || bad "first out=$OUT err=$ERR"
call orchestration worker-release --dispatch ctx_follow
[ "$(running term_w9)" = 0 ] && echo "$ERR" | grep -q '已确认' && ok "releasing the follow-up dispatch closes the worker" || bad "follow err=$ERR"
call orchestration worker-release --dispatch ctx_slow
echo "$OUT" | grep -q 'release_pending' && [ "$(running term_wa)" = 0 ] && echo "$ERR" | grep -q '已确认' && ok "release_pending: bridge waits for Orca to finish, then confirms container" || bad "slow out=$OUT err=$ERR run=$(running term_wa)"
call orchestration worker-stop --dispatch ctx_kept30
echo "$ERR" | grep -q 'worker-stop 不会关' && ok "worker-stop on a finished worker: leader told to use worker-release" || bad "stop-settled hint: $ERR"
call orchestration worker-release --dispatch ctx_busy
[ "$RC" != 0 ] && [ "$(running term_wb)" = 1 ] && ok "release of a still-working worker refused by Orca, container untouched" || bad "busy rc=$RC run=$(running term_wb)"
[ "$(grep -c ' stop ' "$LAB/docker-calls.log")" = 0 ] && ok "no docker stop needed in this session (all containers exited on their own)" || bad "stop count $(grep -c ' stop ' "$LAB/docker-calls.log")"
stop_bridge
echo "== Docker errors and identity changes"
WAIT_FOR_TEST=1 LEADMAX=80 start_bridge lead
identity_cases="identity_omit_id identity_null_endpointId identity_empty_endpointIncarnation identity_space_endpointIncarnation identity_number_id"
changed_cases="identity_late_id identity_late_endpointId identity_late_endpointIncarnation identity_swap_id identity_swap_endpointId"
for trial in $identity_cases $changed_cases before_fail after_fail between_fail changed both_ids pre_empty pre_many wrong_id changed_last final_fail owner_changed run_changed status_changed user_kept_late user_owned_late external_late unknown_ownership orca_failed stop_error post_stop_fail; do
  reset_state
  echo 0 > "$LAB/n"; echo 0 > "$LAB/queries"
  echo "$trial" > "$LAB/testcase"
  call orchestration worker-release --dispatch ctx_stuck
  count="$(grep -c ' stop ' "$LAB/docker-calls.log")"
  pass_case=false
  if [ "$trial" = post_stop_fail ] || [ "$trial" = stop_error ]; then
    [ "$count" = 1 ] && grep -q "stop -t 10 c5" "$LAB/docker-calls.log" && pass_case=true
  elif [ "$count" = 0 ]; then pass_case=true; fi
  [ "$trial" != orca_failed ] || [ "$RC" -eq 1 ] || pass_case=false
  [ "$trial" = orca_failed ] || [ "$RC" -eq 0 ] || pass_case=false
  if echo "$ERR" | grep -q "已确认"; then pass_case=false; fi
  if ! echo "$ERR" | grep -Eq '失败|未主动|不执行|未确认|没有这个标签|未停止|未执行|无法确认'; then pass_case=false; fi
  if "$pass_case"; then ok "$trial"; else bad "$trial stops=$count rc=$RC err=$ERR"; fi
done
for trial in compact_worker compact_run unbound_run; do
  reset_state
  echo "$trial" > "$LAB/testcase"
  echo 0 > "$LAB/queries"
  call orchestration worker-release --dispatch ctx_stuck
  if [ "$RC" = 126 ] && [ "$(reached 'worker-release --dispatch')" = 0 ] && [ ! -s "$LAB/docker-calls.log" ]; then
    ok "$trial: reject incomplete authority before release"
  else
    bad "$trial rc=$RC err=$ERR"
  fi
done
echo "== retained stop: guarded release and final evidence"
reset_state
rm -f "$LAB/testcase"
call orchestration worker-stop --dispatch ctx_ukept
[ "$RC" = 126 ] && [ "$(reached 'worker-stop --dispatch')" = 0 ] && [ "$(running term_w8)" = 1 ] && ok "user kept: refuse stop before invoking Orca" || bad "user kept stop rc=$RC"
for trial in $identity_cases $changed_cases retained_live retained_missing already_stopped wrong_dispatch exited_on_stop exit_record wrong_instance still_live changed_stuck retained_again \
             owner_changed run_changed coordinator_changed changed_instance changed_terminal user_kept_late \
             user_owned_late external_late unknown_ownership auto_changed auto_many after_fail before_fail \
             pre_empty not_stopped orca_failed stop_failed stop_error revoked; do
  auto_exit=stuck; auto_state=ready
  case "$trial" in
    retained_live) auto_exit=exits; auto_state=active ;;
    already_stopped) auto_state=stopped ;;
    exited_on_stop|exit_record) auto_exit=exits ;;
  esac
  reset_state
  echo 0 > "$LAB/n"; echo 0 > "$LAB/queries"
  echo "$trial" > "$LAB/testcase"
  call orchestration worker-stop --dispatch ctx_auto --json --full
  release=0; stops=0; remaining=1; expected=75; forwarded=1
  case "$trial" in
    identity_omit_*|identity_null_*|identity_empty_*|identity_space_*|identity_number_*) expected=126; forwarded=0 ;;
    retained_live|exited_on_stop|exit_record) release=1; remaining=0; expected=0 ;;
    retained_missing) release=1; stops=1; remaining=0; expected=0 ;;
    stop_failed) expected=1 ;;
    stop_error) release=1; stops=1 ;;
    retained_again|orca_failed|changed_stuck|wrong_instance|still_live) release=1 ;;
  esac
  pass_case=true
  [ "$RC" = "$expected" ] || pass_case=false
  [ "$(reached 'worker-stop --dispatch ctx_auto')" = "$forwarded" ] || pass_case=false
  [ "$(reached 'worker-release --dispatch ctx_auto')" = "$release" ] || pass_case=false
  [ "$(grep -c ' stop ' "$LAB/docker-calls.log")" = "$stops" ] || pass_case=false
  [ "$stops" = 0 ] || grep -Eq 'stop -t 10 cc0{62}$' "$LAB/docker-calls.log" || pass_case=false
  [ "$(running term_wc)" = "$remaining" ] && [ "$(running term_w3)" = 1 ] || pass_case=false
  if [ "$expected" = 0 ]; then
    echo "$OUT" | grep -q 'closed_agent_terminal' && echo "$ERR" | grep -q '已确认' || pass_case=false
  elif echo "$ERR" | grep -q '已确认'; then pass_case=false; fi
  if "$pass_case"; then ok "stop: $trial"; else bad "stop: $trial rc=$RC err=$ERR"; fi
done
unset auto_exit auto_state
[ ! -e "$PRIV/terminal.json" ] && [ ! -e "$PRIV/release.json" ] && ok "discard intermediate replies after request" || bad "JSON kept during session"
# Simulate interruption while the two private responses still exist.
touch "$PRIV/terminal.json" "$PRIV/release.json"
stop_bridge
[ ! -e "$PRIV" ] && ok "bridge removes both JSON files and private directory on TERM" || bad "private files remain"
echo "== routing and argument boundaries"
reset_state; rm -f "$LAB/testcase"
LEADMAX=1 start_bridge lead
call orchestration worker-release --dispatch ctx_other --dispatch ctx_done1
[ "$RC" = 126 ] && [ ! -s "$LAB/orca-calls.log" ] && ok "reject duplicate dispatch before lookup" || bad "ambiguous dispatch"
call orchestration worker-start --agent claude --worktree new-child --worktree current
[ "$RC" = 126 ] && [ ! -s "$LAB/orca-calls.log" ] && ok "reject duplicate worktree before launch" || bad "ambiguous worktree"
call orchestration worker-start --agent claude --spec 'mention --keep-open in prose' --worktree new-child
[ "$RC" = 0 ] && echo "$ERR" | grep -q 'Orca 默认一直留着' && ok "spec text is not a flag" || bad "keep-open text"
call orchestration worker-start --agent claude --spec next
[ "$RC" = 126 ] && [ "$(reached 'worker-start')" = 1 ] && ok "start rate enforced" || bad "rate limit"
rm -f "$PRIV/lead"
call orchestration worker-list
[ "$RC" = 126 ] && [ "$(reached 'worker-list')" = 0 ] && ok "revocation takes effect on next request" || bad "role revocation"
call orchestration send --from term_other --to term_other --body sampleBody --dispatch-capability sampleCapability
[ "$RC" = 0 ] && grep -q 'send --body sampleBody' "$LAB/orca-calls.log" && ! grep -Eq 'sampleBody|sampleCapability' "$LAB/bridge.log" && ok "strip routing fields and redact body and capability" || bad "routing or log redaction"
call orchestration send --body-file /dev/null
[ "$RC" = 66 ] && ok "reject non-regular body file" || bad "special file"
printf '%s\n' "stdin body" > "$LAB/stdin"
call orchestration send --body-file - < "$LAB/stdin"
[ "$RC" = 0 ] && grep -Fq "send --body-file $PRIV/f.1" "$LAB/orca-calls.log" && ok "body is passed via bridge-owned file" || bad "body-file"
for option in "--wait" "--resume" "--on" "--environment"; do
  call orchestration check "$option"
  [ "$RC" = 126 ] && [ "$(reached 'orchestration check')" = 0 ] && ok "worker cannot use $option" || bad "$option"
done
stop_bridge
echo "== leader session: exact terminal, original container only"
for trial in shell_session run_session delayed_exit live show_error new_pty revoke_late \
             wrong_mode wrong_project not_tty auto_changed auto_many after_fail missing_cid noninteractive; do
  reset_state
  rm -f "$LAB/closing" "$LAB/pending"
  echo 0 > "$LAB/n"; echo "$trial" > "$LAB/testcase"
  original="$(printf '%064d' 0 | tr 0 a)"
  echo "$original term_lead stuck" >> "$LAB/containers"
  mode=shell; expected=0
  case "$trial" in
    run_session) mode=run; expected=1 ;;
    shell_session) expected=1 ;;
    delayed_exit) touch "$LAB/pending"; expected=1 ;;
    noninteractive) mode="" ;;
  esac
  start_bridge lead "$mode"
  [ -p "$CCBOX_ORCA_DIR/in" ] || bad "$trial: relay not ready"
  if [ "$trial" = missing_cid ]; then rm -f "$PRIV/cid"; fi
  touch "$LAB/closing"
  stop_bridge
  # The one-shot cleanup can outlive the terminating shell.
  for i in $(seq 1 150); do [ -d "$PRIV" ] || break; sleep 0.1; done
  calls="$(grep -c ' stop ' "$LAB/docker-calls.log")"
  if [ ! -e "$PRIV" ] && [ "$calls" = "$expected" ] && [ "$(running term_w3)" = 1 ] &&
     [ "$(running term_lead)" = "$((1 - expected))" ] &&
     { [ "$expected" = 0 ] || grep -Fxq "docker stop -t 5 $original" "$LAB/docker-calls.log"; }; then
    ok "leader: $trial"
  else
    bad "leader: $trial stops=$calls expected=$expected"
  fi
done
echo; echo "RESULT: $PASS passed, $FAIL failed"

[ "$FAIL" -eq 0 ] || exit 1
