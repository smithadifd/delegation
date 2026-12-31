#!/usr/bin/env bash
# test-launch-seat.sh — fake-cmux/process coverage for the reviewed seat launcher
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAUNCH="$HERE/scripts/launch-seat.sh"
export LAUNCH
if [ "$#" -gt 0 ] && { [ "$#" -ne 1 ] || { [ "$1" != --print-scratch-root ] && [ "$1" != --reap-probe ] && [ "$1" != --nested-probe-only ]; }; }; then
  printf 'Usage: %s [--print-scratch-root | --reap-probe | --nested-probe-only]\n' "$0" >&2
  exit 2
fi
if [ -n "${TEST_SCRATCH_ROOT:-}" ] && [ ! -d "$TEST_SCRATCH_ROOT" ]; then
  printf 'TEST_SCRATCH_ROOT is not an existing directory: %s\n' "$TEST_SCRATCH_ROOT" >&2
  exit 1
fi
TMP="$(mktemp -d "${TEST_SCRATCH_ROOT:-/tmp}/test-launch-seat.XXXXXX")"
mkdir -p "$TMP/home"
HOME="$TMP/home"
export HOME
# Every launch, whatever HOME it sets, reads one pinned scratch adapter. No OMP
# sessions folder is made: a watched OMP launch must arm without one.
XDG_CONFIG_HOME="$TMP/xdg"
export XDG_CONFIG_HOME
python3 "$HERE/scripts/lanes/tests/usage_engine_setup.py" "$TMP/engine" "$XDG_CONFIG_HOME"
python3 "$HERE/scripts/lanes/tests/usage_engine_setup.py" baseline "$XDG_CONFIG_HOME"
# The git stand-ins below forward the engine verification's three read forms on this folder.
POOL_TEST_ENGINE_REPO="$(cd "$TMP/engine" && pwd -P)"
POOL_TEST_REAL_GIT="$(command -v git)"
export POOL_TEST_ENGINE_REPO POOL_TEST_REAL_GIT
# Never inherit cleanup authority from the session running these fixtures.
unset CLEANUP_ITEMS_REGISTRY CLEANUP_SEAT
# Every temp path a test (or the Python suites it runs) creates lands under this
# run's own temp root, so a concurrent run on the same host never shares one. It
# sits beside the system temp directory, keeping the shape of the paths the
# fixtures see (the name has no character a shell would escape).
RUN_TMPDIR_BASE="${TMPDIR:-/tmp}"
RUN_TMPDIR="$(mktemp -d "${RUN_TMPDIR_BASE%/}/launch-seat-run-XXXXXX")"
TMPDIR="$RUN_TMPDIR"
export TMPDIR
printf '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' "$(cd "$TMP" && pwd -P)" >"$HOME/.claude.json"
trust_test_home() {
  printf '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' "$(cd "$CWD_DIR" && pwd -P)" >"$1/.claude.json"
}
# Every watcher pid the suite starts is appended here; the exit trap also
# sweeps each watcher.pid file under the scratch directory.
WATCHER_PIDS="$TMP/watcher-pids.txt"
: >"$WATCHER_PIDS"
REAP_BOUND_TENTHS="${TEST_LAUNCH_SEAT_REAP_BOUND_TENTHS:-50}"
record_watcher_pid() {
  case "${1-}" in ''|*[!0-9]*) return 0 ;; esac
  printf '%s\n' "$1" >>"$WATCHER_PIDS"
}
# Print the pids of live processes that belong to a recorded watcher (the
# watcher itself, a descendant, or a member of its process group) and whose
# command line
# still names this run's scratch directory. Anything else is never listed,
# so a recycled pid or an unrelated process is never signaled.
watcher_reap_targets() {
  local recorded
  recorded=$(
    {
      cat "$WATCHER_PIDS" 2>/dev/null || :
      find "$TMP" -type f -name watcher.pid -exec cat {} + 2>/dev/null || :
    } | awk '/^[0-9]+$/ && $1 > 1' | sort -u | tr '\n' ' '
  )
  [ -n "$recorded" ] || return 0
  ps -A -ww -o pid= -o ppid= -o pgid= -o command= 2>/dev/null |
    awk -v recorded="$recorded" -v scratch="$TMP/" -v self="$$" '
      BEGIN { n = split(recorded, list, " "); for (i = 1; i <= n; i++) want[list[i]] = 1 }
      {
        pid = $1; parent[pid] = $2; group[pid] = $3
        line = $0
        sub(/^[[:space:]]*[0-9]+[[:space:]]+[0-9]+[[:space:]]+[0-9]+[[:space:]]+/, "", line)
        command[pid] = line
        pids[pid] = 1
      }
      END {
        for (pid in pids) {
          if (pid == self || index(command[pid], scratch) == 0) continue
          ancestor = pid
          while (ancestor in parent) {
            if (ancestor in want || group[ancestor] in want) { print pid; break }
            next_ancestor = parent[ancestor]
            if (next_ancestor == ancestor) break
            ancestor = next_ancestor
          }
        }
      }'
}
reap_watchers() {
  local targets pid survivors tick=0
  targets=$(watcher_reap_targets)
  [ -n "$targets" ] || return 0
  for pid in $targets; do
    record_watcher_pid "$pid"
    kill -TERM "$pid" 2>/dev/null || :
  done
  while [ "$tick" -lt "$REAP_BOUND_TENTHS" ]; do
    survivors=$(watcher_reap_targets)
    [ -n "$survivors" ] || return 0
    sleep 0.1
    tick=$((tick + 1))
  done
  survivors=$(watcher_reap_targets)
  [ -n "$survivors" ] || return 0
  for pid in $survivors; do
    printf 'FAIL: test watcher survived the exit trap: pid %s\n' "$pid" >&2 || :
    kill -KILL "$pid" 2>/dev/null || :
  done
  return 1
}
cleanup() {
  local result=$?
  if ! reap_watchers; then
    [ "$result" -ne 0 ] || result=1
  fi
  if ! rm -r -- "$TMP"; then
    printf 'Failed to remove test scratch directory: %s\n' "$TMP" >&2 || :
  fi
  if ! rm -r -- "$RUN_TMPDIR"; then
    printf 'Failed to remove test temp directory: %s\n' "$RUN_TMPDIR" >&2 || :
  fi
  exit "$result"
}
trap cleanup EXIT
if [ "${1:-}" = --print-scratch-root ]; then
  printf '%s\n' "$TMP"
  exit 0
fi
# Start a real watcher that would outlive this run (no done.txt is ever
# written), detached into its own session the way the launcher detaches
# one, then exit and leave the exit trap to reap it. A pid named by
# TEST_LAUNCH_SEAT_REAP_FOREIGN_PID is recorded as well; its command line
# does not name this scratch directory, so it must be left alone.
if [ "${1:-}" = --reap-probe ]; then
  probe_scratch="$TMP/watch-reap-probe"
  mkdir -p "$probe_scratch"
  cp "$HERE/scripts/wait-reply.py" "$probe_scratch/wait-reply.py"
  python3 -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' \
    bash "$LAUNCH" watch --scratch "$probe_scratch" --timeout-min 1 \
    >"$probe_scratch/watcher.out" 2>&1 </dev/null &
  probe_pid=$!
  printf '%s\n' "$probe_pid" >"$probe_scratch/watcher.pid"
  record_watcher_pid "$probe_pid"
  foreground_scratch="$TMP/watch-reap-foreground"
  mkdir -p "$foreground_scratch"
  cp "$HERE/scripts/wait-reply.py" "$foreground_scratch/wait-reply.py"
  bash "$LAUNCH" watch --scratch "$foreground_scratch" --timeout-min 1 \
    >"$foreground_scratch/watcher.out" 2>&1 </dev/null &
  foreground_pid=$!
  printf '%s\n' "$foreground_pid" >"$foreground_scratch/watcher.pid"
  record_watcher_pid "$foreground_pid"
  if [ -n "${TEST_LAUNCH_SEAT_REAP_FOREIGN_PID:-}" ]; then
    mkdir -p "$TMP/watch-reap-foreign"
    printf '%s\n' "$TEST_LAUNCH_SEAT_REAP_FOREIGN_PID" >"$TMP/watch-reap-foreign/watcher.pid"
    record_watcher_pid "$TEST_LAUNCH_SEAT_REAP_FOREIGN_PID"
  fi
  probe_ready=0
  for _ in $(seq 1 50); do
    if [[ -n "$(ps -ww -p "$probe_pid" -o command= 2>/dev/null | grep 'launch-seat.sh watch')" ]] &&
      ps -A -o pgid= 2>/dev/null | awk -v g="$probe_pid" '$1 == g { n++ } END { exit n < 2 }' &&
      ps -A -ww -o ppid= -o command= 2>/dev/null |
        awk -v p="$foreground_pid" -v scratch="$foreground_scratch/" \
          '$1 == p && index($0, scratch) { found = 1 } END { exit !found }'; then
      probe_ready=1
      break
    fi
    sleep 0.1
  done
  if [ "$probe_ready" -ne 1 ]; then
    printf 'FAIL: reap probe did not start both watcher children\n' >&2
    exit 1
  fi
  printf 'REAP-PROBE scratch=%s watcher_pid=%s\n' "$TMP" "$probe_pid"
  exit 0
fi
FAKE_CMUX="$TMP/cmux"
FAKE_PGREP="$TMP/pgrep"
CMUX_LOG="$TMP/cmux.log"
PGREP_LOG="$TMP/pgrep.log"
PGREP_STATE="$TMP/pgrep.state"
# A watched Claude launch puts the session id it minted on its start line; the
# fake cmux records it here the way the seat would take it.
CLAUDE_SEAT_SESSION_FILE="$TMP/claude-seat-session"
DATE_BIN="$TMP/date-bin"
FIXED_DATE=2026-09-13T12:34:56Z
export CMUX_LOG PGREP_LOG PGREP_STATE FIXED_DATE CLAUDE_SEAT_SESSION_FILE

cat >"$FAKE_CMUX" <<'FAKE'
#!/usr/bin/env bash
printf '%s' "$#" >>"$CMUX_LOG"
printf '\t%s' "$@" >>"$CMUX_LOG"
printf '\n' >>"$CMUX_LOG"
count=$(wc -l <"$CMUX_LOG" | tr -d ' ')
if [ "${CMUX_FAIL_CALL:-0}" -eq "$count" ]; then exit 1; fi
if [ "${1-}" = new-workspace ]; then printf '%s\n' "${CMUX_WORKSPACE_OUTPUT:-workspace:42}"; fi
if [ "${1-}" = new-workspace ] && [ "${CMUX_CREATE_OMP_DECOY:-0}" = 1 ]; then
  mkdir -p "$(dirname "$CMUX_DECOY_TRANSCRIPT")"
  printf '%s\n' \
    "{\"type\":\"session\",\"version\":3,\"id\":\"$CMUX_DECOY_SESSION_ID\",\"timestamp\":\"2026-09-24T12:00:00Z\",\"cwd\":\"$CMUX_DECOY_CWD\",\"title\":\"decoy\"}" \
    '{"type":"message","id":"d1","timestamp":"2026-09-24T12:00:01Z","message":{"role":"assistant","content":[],"contextSnapshot":{"promptTokens":1000}}}' \
    >"$CMUX_DECOY_TRANSCRIPT"
fi
if [ "${1-}" = send ] && [ -n "${CMUX_SPAWN_GATE:-}" ] && [ ! -e "$CMUX_SPAWN_GATE" ]; then
  : >"$CMUX_SPAWN_GATE"
fi
# A Claude start line carrying --session-id starts a seat under that id: record
# it, and give the seat the case's fixture transcript (hard-linked, so the
# fixture's later writes and mtime changes show under the seat's own name).
if [ "${1-}" = send ]; then
  sent=${!#}
  case "$sent" in
    claude\ *--session-id\ *)
      seat_sid=$(printf '%s\n' "$sent" | sed -n 's/.*--session-id \([0-9a-f-]*\).*/\1/p')
      printf '%s\n' "$seat_sid" >"$CLAUDE_SEAT_SESSION_FILE"
      if [ -n "${AUTO_WATCH_SESSION_ID:-}" ] && [ -d "$HOME/.claude/projects" ]; then
        seat_fixture=$(find "$HOME/.claude/projects" -type f -name "$AUTO_WATCH_SESSION_ID.jsonl" -print -quit)
        if [ -n "$seat_fixture" ] && [ ! -e "${seat_fixture%/*}/$seat_sid.jsonl" ]; then
          ln "$seat_fixture" "${seat_fixture%/*}/$seat_sid.jsonl"
        fi
      fi
      ;;
  esac
fi
if [ "${1-}" = send ] && [ "${AUTO_WATCH_CREATE_OMP:-0}" = 1 ] &&
  [ ! -e "${AUTO_WATCH_TRANSCRIPT:-}" ]; then
  sent=${!#}
  case "$sent" in
    Read\ *)
      mkdir -p "$(dirname "$AUTO_WATCH_TRANSCRIPT")"
      python3 -c '
import json
import pathlib
import sys

target, session_id, cwd, marker, tokens = sys.argv[1:]
events = [
    {"type": "session", "version": 3, "id": session_id,
     "timestamp": "2026-09-24T12:00:00Z", "cwd": cwd, "title": "fixture"},
    {"type": "message", "id": "u1", "timestamp": "2026-09-24T12:00:01Z",
     "message": {"role": "user", "content": marker}},
    {"type": "message", "id": "a1", "timestamp": "2026-09-24T12:00:02Z",
     "message": {"role": "assistant", "content": [],
                 "contextSnapshot": {"promptTokens": int(tokens)},
                 "usage": {"input": int(tokens), "output": 1,
                           "cacheRead": 0, "cacheWrite": 0,
                           "totalTokens": int(tokens) + 1}}},
]
pathlib.Path(target).write_text(
    "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
)
' "$AUTO_WATCH_TRANSCRIPT" "$AUTO_WATCH_SESSION_ID" "$AUTO_WATCH_CWD" \
        "$sent" "${AUTO_WATCH_TOKENS:-1000}"
      ;;
  esac
fi
if [ "${1-}" = read-screen ]; then printf '%s\n' 'Working on the requested change'; fi
if [ "${1-}" = workspace ] && [ "${2-}" = list ]; then printf '%s\n' "${CMUX_WORKSPACE_LIST_OUTPUT:-}"; fi
if [ "${1-}" = list-pane-surfaces ]; then printf '%s\n' "${CMUX_SURFACE_LIST_OUTPUT:-}"; fi
if [ "${1-}" = --id-format ] && [ "${2-}" = both ] && [ "${3-}" = workspace ] && [ "${4-}" = list ]; then
  printf '%s\n' "${CMUX_WORKSPACE_LIST_OUTPUT:-}" |
    awk '{ for (i = 1; i <= NF; i++) if ($i ~ /^workspace:[0-9]+$/) $i = $i " " sprintf("00000000-0000-4000-8000-%012d", substr($i, 11)) } 1'
fi
if [ "${1-}" = --id-format ] && [ "${2-}" = both ] && [ "${3-}" = list-pane-surfaces ]; then
  printf '%s\n' "${CMUX_SURFACE_LIST_OUTPUT:-}" |
    awk '{ for (i = 1; i <= NF; i++) if ($i ~ /^surface:[0-9]+$/) $i = $i " " sprintf("00000000-0000-4000-9000-%012d", substr($i, 9)) } 1'
fi
FAKE
cat >"$FAKE_PGREP" <<'FAKE'
#!/usr/bin/env bash
printf '%s' "$#" >>"$PGREP_LOG"
printf '\t%s' "$@" >>"$PGREP_LOG"
printf '\n' >>"$PGREP_LOG"
count=0
[ ! -s "$PGREP_STATE" ] || count=$(sed -n '1p' "$PGREP_STATE")
count=$((count + 1))
printf '%s\n' "$count" >"$PGREP_STATE"
if [ "$#" -eq 4 ] && [ "$1" = -f ] && [ "$2" = -x ] && [ "$3" = -- ]; then
  pattern=$4
elif [ "$#" -eq 3 ] && [ "$1" = -f ] && [ "$2" = -- ]; then
  pattern=$3
else
  exit 1
fi
[ "$count" -ge "${PGREP_READY_ON:-1}" ] || exit 1
[[ "${PGREP_PROCESS_LINE:-}" =~ ^${pattern}$ ]] || exit 1
printf '%s\n' 4242
FAKE
mkdir -p "$DATE_BIN"
cat >"$DATE_BIN/date" <<'FAKE'
#!/usr/bin/env bash
if [ "${1-}" = -u ] && [ "${2-}" = +%Y-%m-%dT%H:%M:%SZ ]; then
  printf '%s\n' "$FIXED_DATE"
else
  /bin/date "$@"
fi
FAKE
chmod +x "$FAKE_CMUX" "$FAKE_PGREP" "$DATE_BIN/date"
PATH="$DATE_BIN:$PATH"
# The launcher refuses below a free-disk floor (30 GB by default). Report a
# fixed 100 GB free so no case here depends on the runner's real disk.
FAKE_DF="$TMP/fake-df"
cat >"$FAKE_DF" <<'FAKE'
#!/bin/sh
printf 'Filesystem 1K-blocks Used Available Capacity Mounted on\n/dev/disk 209715200 20000000 104857600 10%% /\n'
FAKE
chmod +x "$FAKE_DF"
export LAUNCH_SEAT_DF="$FAKE_DF"

FAILURES=0
pass() { printf 'PASS: %s\n' "$1"; }
fail() { printf 'FAIL: %s\n' "$1"; FAILURES=$((FAILURES + 1)); }
assert_rc() { local want="$1" got="$2" label="$3"; if [ "$want" -eq "$got" ]; then pass "$label"; else fail "$label (wanted $want, got $got)"; fi; }
assert_eq() { local want="$1" got="$2" label="$3"; if [ "$want" = "$got" ]; then pass "$label"; else fail "$label (wanted [$want], got [$got])"; fi; }
assert_has() { local text="$1" needle="$2" label="$3"; case "$text" in *"$needle"*) pass "$label" ;; *) fail "$label (missing $needle)" ;; esac; }
assert_not_has() { local text="$1" needle="$2" label="$3"; case "$text" in *"$needle"*) fail "$label (unexpected $needle)" ;; *) pass "$label" ;; esac; }
assert_files_equal() {
  local expected="$1" actual="$2" label="$3"
  if cmp -s "$expected" "$actual"; then
    pass "$label"
  else
    fail "$label"
    printf 'expected (od -c):\n' >&2; od -c "$expected" >&2
    printf 'actual (od -c):\n' >&2; od -c "$actual" >&2
  fi
}
assert_extract_tree() {
  local scratch="$1" name="$2" label="$3"
  local expected="$TMP/extract-tree-expected" actual="$TMP/extract-tree-actual"
  printf './gh-state\n./%s.md\n' "$name" >"$expected"
  {
    (cd "$scratch" && find . -mindepth 1 -maxdepth 1 -print | LC_ALL=C sort)
    (cd "$scratch/gh-state" && find . -mindepth 1 -maxdepth 1 -print | LC_ALL=C sort)
  } >"$actual"
  assert_files_equal "$expected" "$actual" "$label"
}
assert_empty_directory_target() {
  local scratch="$1" name="$2" label="$3"
  local target="$scratch/gh-state/$name.md" entries
  if [ -d "$target" ]; then pass "$label remains a directory"; else fail "$label is not a directory"; fi
  if [ -z "$(find "$target" -mindepth 1 -print -quit)" ]; then pass "$label remains empty"; else fail "$label contains residue"; fi
  entries=$(cd "$scratch/gh-state" && find . -mindepth 1 -maxdepth 1 -print | LC_ALL=C sort)
  assert_eq "./$name.md" "$entries" "$label is the only gh-state entry"
}
sha256_for() {
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 <"$1" | awk '{print $1}'
  else
    sha256sum <"$1" | awk '{print $1}'
  fi
}
argv_line() {
  local rendered="$#" arg
  for arg in "$@"; do rendered="${rendered}"$'\t'"${arg}"; done
  printf '%s\n' "$rendered"
}
# The expected text of a printed command. Bash 3.2 escapes the bytes of a
# non-ASCII character under %q and bash 5 does not, so such a word goes through
# %q one ASCII byte at a time, its other bytes unchanged. This is the test's own
# code on purpose: calling the launcher's quoting would compare it with itself.
shell_line() (
  LC_ALL=C
  rendered=""
  for arg in "$@"; do
    case "$arg" in
      *[![:ascii:]]*)
        quoted=""
        for ((i = 0; i < ${#arg}; i++)); do
          byte="${arg:i:1}"
          case "$byte" in
            [[:ascii:]]) printf -v byte '%q' "$byte" ;;
          esac
          quoted="${quoted}${byte}"
        done
        ;;
      *) printf -v quoted '%q' "$arg" ;;
    esac
    rendered="${rendered}${rendered:+ }${quoted}"
  done
  printf '%s\n' "$rendered"
)
assert_start_line() {
  local text="$1" command="$2" expected="$3" label="$4" line="" candidate
  while IFS= read -r candidate; do
    if [ "${candidate%% *}" = "$command" ]; then
      line="$candidate"
      break
    fi
  done <<<"$text"
  assert_eq "$expected" "$line" "$label"
}
reset_fakes() {
  : >"$CMUX_LOG"
  : >"$PGREP_LOG"
  : >"$PGREP_STATE"
  rm -f "$CLAUDE_SEAT_SESSION_FILE"
  unset CMUX_FAIL_CALL CMUX_WORKSPACE_OUTPUT CMUX_WORKSPACE_LIST_OUTPUT CMUX_SURFACE_LIST_OUTPUT PGREP_READY_ON PGREP_PROCESS_LINE CMUX_SPAWN_GATE
  unset CMUX_CREATE_OMP_DECOY CMUX_DECOY_TRANSCRIPT CMUX_DECOY_SESSION_ID CMUX_DECOY_CWD
}

# A failed nested pass prints why, each line marked so that none can pass for a
# result of this run: its FAIL lines, then its last 30 lines before its RESULT.
show_nested_failure() {
  printf 'nested FAIL lines:\n'
  sed -n 's/^FAIL/nested: FAIL/p' "$TMP/nested-output"
  printf 'nested last 30 lines:\n'
  sed '/^RESULT:/,$d' "$TMP/nested-output" | tail -n 30 | sed 's/^/nested: /'
}
run_nested_inherited_probe() {
  local failures_before=$FAILURES
  rc=0
  (
    unset TEST_SCRATCH_ROOT
    export TEST_LAUNCH_SEAT_NESTED=1 TEST_LAUNCH_SEAT_SCRATCH_PROBE=1
    "$HERE/test-launch-seat.sh"
  ) >"$TMP/nested-output" 2>&1 || rc=$?
  out=$(cat "$TMP/nested-output")
  assert_rc 0 "$rc" "inherited probe full suite exits successfully"
  assert_has "$out" "ALL TESTS PASSED" "inherited probe full suite reports completion"
  nested_passes=$(grep -c '^PASS' "$TMP/nested-output" || true)
  if [ "$nested_passes" -ge 200 ]; then
    pass "inherited probe full suite runs at least 200 assertions ($nested_passes)"
  else
    fail "inherited probe full suite runs at least 200 assertions ($nested_passes)"
  fi
  [ "$FAILURES" -eq "$failures_before" ] || show_nested_failure
}
if [ "${1:-}" = --nested-probe-only ]; then
  run_nested_inherited_probe
  if [ "$FAILURES" -ne 0 ]; then
    printf 'RESULT: %s TESTS FAILED\n' "$FAILURES"
    exit 1
  fi
  printf 'ALL TESTS PASSED\n'
  exit 0
fi


CWD_DIR="$TMP/cwd"
mkdir -p "$CWD_DIR"
BRIEF="$TMP/brief.md"
printf 'seat brief\n' >"$BRIEF"
base_args=(--kind CHART --harness omp --model openai-codex/gpt-test --thinking high --cwd "$CWD_DIR" --brief "$BRIEF" --name CW2-test --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --no-watch)
START_LINE="omp --cwd $CWD_DIR --model openai-codex/gpt-test --thinking high"
PROCESS_PATTERN=${START_LINE//./\\.}
CARD_ROOT=$(cd -P "$HERE" && pwd -P)
POINTER="Read $BRIEF in full before any other tool call — you are the CHART seat it describes. Seat card: $CARD_ROOT/skills/orchestrate/references/seat-cards/chart.md"
# A continuation is told the card of the seat its packet (handoff-<label>.txt)
# names, so each continuation fixture records that seat's launch in its scratch
# the way the launcher writes it: a lifecycle `launch` row and its ledger row.
# The packet itself must be <scratch>/handoff-<label>.txt.
seed_continued_seat() {
  local seed_scratch="$1" label="$2" seed_kind="$3" seed_harness="$4" seed_pid="${5:-7001}"
  mkdir -p "$seed_scratch"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    2026-11-02T00:00:00Z launch "$label" "$seed_harness" "$CWD_DIR" "workspace:$seed_pid" - \
    "$seed_pid" workspace - - - - >>"$seed_scratch/seat-lifecycle.tsv"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    2026-11-02T00:00:00Z "$seed_kind" "$seed_harness" model/test high "$CWD_DIR" "$BRIEF" \
    "workspace:$seed_pid" "$seed_pid" launched - - >>"$seed_scratch/launch-ledger.tsv"
}
cleanup_registry_for() {
  local target="$1" parent base
  parent=$(cd "$(dirname "$target")" && pwd -P)
  base=$(basename "$target")
  printf '%s/%s/watch-CW2-test/cleanup-items.tsv\n' "$parent" "$base"
}
new_workspace_cmd_for() {
  local target="$1" registry
  registry=$(cleanup_registry_for "$target")
  shell_line "$FAKE_CMUX" new-workspace --name CW2-test --cwd "$CWD_DIR" --focus false \
    --env "CLEANUP_ITEMS_REGISTRY=$registry" --env CLEANUP_SEAT=CW2-test
}
SEND_START=$(shell_line "$FAKE_CMUX" send --workspace workspace:42 -- "$START_LINE")
ENTER_START=$(shell_line "$FAKE_CMUX" send-key --workspace workspace:42 enter)
SEND_POINTER=$(shell_line "$FAKE_CMUX" send --workspace workspace:42 -- "$POINTER")
ENTER_POINTER=$(shell_line "$FAKE_CMUX" send-key --workspace workspace:42 enter)

# Deterministic ORIGIN extraction: header, verbatim range, and digest.
EXTRACT_SOURCE="$TMP/extract-source.md"
printf 'zero\none\ntwo\nthree\n' >"$EXTRACT_SOURCE"
EXTRACT_SPEC="$TMP/extract.tsv"
printf 'origin-a\t%s\t2\t3\tlines one and two\n' "$EXTRACT_SOURCE" >"$EXTRACT_SPEC"
EXTRACT_SCRATCH="$TMP/extract"
"$LAUNCH" extract --spec "$EXTRACT_SPEC" --scratch "$EXTRACT_SCRATCH"
EXTRACTED="$EXTRACT_SCRATCH/gh-state/origin-a.md"
expected_hash=$(sha256_for "$EXTRACT_SOURCE")
EXPECTED_EXTRACTED="$TMP/extract-expected.md"
printf 'source: %s:2-3 · sha256(file)=%s · extracted %s\none\ntwo\ndigest: lines one and two\n' \
  "$EXTRACT_SOURCE" "$expected_hash" "$FIXED_DATE" >"$EXPECTED_EXTRACTED"
assert_has "$(sed -n '1p' "$EXTRACTED")" "source: $EXTRACT_SOURCE:2-3 · sha256(file)=$expected_hash · extracted " "extract writes provenance header"
assert_files_equal "$EXPECTED_EXTRACTED" "$EXTRACTED" "extract happy path is byte-exact"
assert_extract_tree "$EXTRACT_SCRATCH" origin-a "happy extract stays within gh-state"
IDEMPOTENT="$TMP/extract-idempotent.md"
cp "$EXTRACTED" "$IDEMPOTENT"
"$LAUNCH" extract --spec "$EXTRACT_SPEC" --scratch "$EXTRACT_SCRATCH"
assert_files_equal "$IDEMPOTENT" "$EXTRACTED" "idempotent extract remains byte-exact"

# Line-exact rendering terminates the final line and preserves source bytes.
UNTERMINATED_SOURCE="$TMP/extract-unterminated.md"
printf 'prefix\nlast-no-nl' >"$UNTERMINATED_SOURCE"
UNTERMINATED_SPEC="$TMP/extract-unterminated.tsv"
printf 'unterminated\t%s\t2\t2\tfinal line\n' "$UNTERMINATED_SOURCE" >"$UNTERMINATED_SPEC"
UNTERMINATED_SCRATCH="$TMP/extract-unterminated"
"$LAUNCH" extract --spec "$UNTERMINATED_SPEC" --scratch "$UNTERMINATED_SCRATCH"
unterminated_hash=$(sha256_for "$UNTERMINATED_SOURCE")
UNTERMINATED_EXPECTED="$TMP/extract-unterminated-expected.md"
printf 'source: %s:2-2 · sha256(file)=%s · extracted %s\nlast-no-nl\ndigest: final line\n' \
  "$UNTERMINATED_SOURCE" "$unterminated_hash" "$FIXED_DATE" >"$UNTERMINATED_EXPECTED"
assert_files_equal "$UNTERMINATED_EXPECTED" "$UNTERMINATED_SCRATCH/gh-state/unterminated.md" "unterminated final line gains LF before digest"

CRLF_SOURCE="$TMP/extract-crlf.md"
printf 'first\r\nsecond\r\n' >"$CRLF_SOURCE"
CRLF_SPEC="$TMP/extract-crlf.tsv"
printf 'crlf\t%s\t1\t2\tCRLF lines\n' "$CRLF_SOURCE" >"$CRLF_SPEC"
CRLF_SCRATCH="$TMP/extract-crlf"
"$LAUNCH" extract --spec "$CRLF_SPEC" --scratch "$CRLF_SCRATCH"
crlf_hash=$(sha256_for "$CRLF_SOURCE")
CRLF_EXPECTED="$TMP/extract-crlf-expected.md"
printf 'source: %s:1-2 · sha256(file)=%s · extracted %s\nfirst\r\nsecond\r\ndigest: CRLF lines\n' \
  "$CRLF_SOURCE" "$crlf_hash" "$FIXED_DATE" >"$CRLF_EXPECTED"
assert_files_equal "$CRLF_EXPECTED" "$CRLF_SCRATCH/gh-state/crlf.md" "extract preserves CR bytes"

WHITESPACE_SOURCE="$TMP/extract-whitespace.md"
printf 'ignored\nleft\tright  \n' >"$WHITESPACE_SOURCE"
WHITESPACE_SPEC="$TMP/extract-whitespace.tsv"
printf 'whitespace\t%s\t2\t2\ttabs and spaces\n' "$WHITESPACE_SOURCE" >"$WHITESPACE_SPEC"
WHITESPACE_SCRATCH="$TMP/extract-whitespace"
"$LAUNCH" extract --spec "$WHITESPACE_SPEC" --scratch "$WHITESPACE_SCRATCH"
whitespace_hash=$(sha256_for "$WHITESPACE_SOURCE")
WHITESPACE_EXPECTED="$TMP/extract-whitespace-expected.md"
printf 'source: %s:2-2 · sha256(file)=%s · extracted %s\nleft\tright  \ndigest: tabs and spaces\n' \
  "$WHITESPACE_SOURCE" "$whitespace_hash" "$FIXED_DATE" >"$WHITESPACE_EXPECTED"
assert_files_equal "$WHITESPACE_EXPECTED" "$WHITESPACE_SCRATCH/gh-state/whitespace.md" "extract preserves tabs and trailing spaces"

# Source names that look special to command-line readers remain ordinary files.
DASH_DIR="$TMP/dash"
mkdir -p "$DASH_DIR"
printf 'dash-zero\ndash-one\ndash-two\n' >"$DASH_DIR/-"
printf 'assignment-zero\nassignment-one\nassignment-two\n' >"$DASH_DIR/v=x"
printf 'third-zero\nthird-one\nthird-two\n' >"$DASH_DIR/third.md"
DASH_SPEC="$DASH_DIR/extract-special.tsv"
printf 'dash-source\t-\t2\t3\tdash lines\nassignment-source\tv=x\t1\t2\tassignment lines\nthird-source\tthird.md\t2\t2\tthird line\n' >"$DASH_SPEC"
DASH_SCRATCH="$TMP/extract-special"
(cd "$DASH_DIR" && "$LAUNCH" extract --spec "$DASH_SPEC" --scratch "$DASH_SCRATCH")
if [ -f "$DASH_SCRATCH/gh-state/dash-source.md" ] &&
   [ -f "$DASH_SCRATCH/gh-state/assignment-source.md" ] &&
   [ -f "$DASH_SCRATCH/gh-state/third-source.md" ]; then
  pass "special source names produce all three extracts"
else
  fail "special source names did not produce all three extracts"
fi
for special_case in 'dash-source:-:2:3' 'assignment-source:v=x:1:2' 'third-source:third.md:2:2'; do
  IFS=: read -r special_name special_source special_start special_end <<<"$special_case"
  special_artifact="$DASH_SCRATCH/gh-state/$special_name.md"
  special_expected_body="$TMP/$special_name-body-expected"
  special_actual_body="$TMP/$special_name-body-actual"
  awk -v s="$special_start" -v e="$special_end" 'NR>=s && NR<=e {print}' <"$DASH_DIR/$special_source" >"$special_expected_body"
  sed '1d;$d' "$special_artifact" >"$special_actual_body"
  assert_files_equal "$special_expected_body" "$special_actual_body" "$special_name body is byte-exact"
  special_hash=$(sha256_for "$DASH_DIR/$special_source")
  assert_has "$(sed -n '1p' "$special_artifact")" "source: $special_source:$special_start-$special_end · sha256(file)=$special_hash · extracted " "$special_name header hashes the source file"
  cp "$special_artifact" "$TMP/$special_name-before-force.md"
done
(cd "$DASH_DIR" && "$LAUNCH" extract --spec "$DASH_SPEC" --scratch "$DASH_SCRATCH" --force)
for special_name in dash-source assignment-source third-source; do
  assert_files_equal "$TMP/$special_name-before-force.md" "$DASH_SCRATCH/gh-state/$special_name.md" "$special_name force rerun is byte-exact"
done

# Missing ranges refuse, and a changed spec cannot overwrite an existing extract.
MISSING_SPEC="$TMP/extract-missing.tsv"
printf 'missing\t%s\t2\t99\tbad range\n' "$EXTRACT_SOURCE" >"$MISSING_SPEC"
rc=0; out=$("$LAUNCH" extract --spec "$MISSING_SPEC" --scratch "$TMP/extract-missing" 2>&1) || rc=$?
assert_rc 2 "$rc" "missing extract range exits 2"; assert_has "$out" launch_seat_extract_range_missing "missing extract range names refusal"
BEFORE="$TMP/extract-before-refusal.md"
cp "$EXTRACTED" "$BEFORE"
printf 'origin-a\t%s\t2\t3\tchanged digest\n' "$EXTRACT_SOURCE" >"$EXTRACT_SPEC"
rc=0; out=$("$LAUNCH" extract --spec "$EXTRACT_SPEC" --scratch "$EXTRACT_SCRATCH" 2>&1) || rc=$?
assert_rc 2 "$rc" "differing extract exits 2"; assert_has "$out" launch_seat_extract_exists_differing "differing extract names refusal"
assert_files_equal "$BEFORE" "$EXTRACTED" "differing extract is not overwritten"
assert_extract_tree "$EXTRACT_SCRATCH" origin-a "refused extract stays within gh-state"
"$LAUNCH" extract --spec "$EXTRACT_SPEC" --scratch "$EXTRACT_SCRATCH" --force
printf 'source: %s:2-3 · sha256(file)=%s · extracted %s\none\ntwo\ndigest: changed digest\n' \
  "$EXTRACT_SOURCE" "$expected_hash" "$FIXED_DATE" >"$EXPECTED_EXTRACTED"
assert_files_equal "$EXPECTED_EXTRACTED" "$EXTRACTED" "force replaces differing extract byte-exactly"

# A directory-shaped extract target always refuses before creating a temp file.
DIRECTORY_SPEC="$TMP/extract-directory.tsv"
printf 'directory-target\t%s\t1\t1\tdirectory target\n' "$EXTRACT_SOURCE" >"$DIRECTORY_SPEC"
DIRECTORY_SCRATCH="$TMP/extract-directory"
mkdir -p "$DIRECTORY_SCRATCH/gh-state/directory-target.md"
rc=0; out=$("$LAUNCH" extract --spec "$DIRECTORY_SPEC" --scratch "$DIRECTORY_SCRATCH" 2>&1) || rc=$?
assert_rc 2 "$rc" "directory extract target exits 2"
assert_eq launch_seat_extract_exists_differing "$out" "directory extract target names exact refusal"
assert_empty_directory_target "$DIRECTORY_SCRATCH" directory-target "directory extract target"

FORCED_DIRECTORY_SCRATCH="$TMP/extract-directory-force"
mkdir -p "$FORCED_DIRECTORY_SCRATCH/gh-state/directory-target.md"
rc=0; out=$("$LAUNCH" extract --spec "$DIRECTORY_SPEC" --scratch "$FORCED_DIRECTORY_SCRATCH" --force 2>&1) || rc=$?
assert_rc 2 "$rc" "forced directory extract target exits 2"
assert_eq launch_seat_extract_exists_differing "$out" "forced directory extract target names exact refusal"
assert_empty_directory_target "$FORCED_DIRECTORY_SCRATCH" directory-target "forced directory extract target"

# Launch auto-runs a colocated extract.tsv before any seat operation.
AUTO="$TMP/auto-extract"; mkdir -p "$AUTO"
printf 'auto-origin\t%s\t1\t1\tautomatic\n' "$EXTRACT_SOURCE" >"$AUTO/extract.tsv"
reset_fakes
"$LAUNCH" "${base_args[@]}" --scratch "$AUTO" --dry-run >/dev/null
[ -f "$AUTO/gh-state/auto-origin.md" ] && pass "launch auto-runs extract.tsv" || fail "launch did not auto-run extract.tsv"

AUTO_DIRECTORY="$TMP/auto-extract-directory"
mkdir -p "$AUTO_DIRECTORY/gh-state/auto-directory.md"
printf 'auto-directory\t%s\t1\t1\tdirectory target\n' "$EXTRACT_SOURCE" >"$AUTO_DIRECTORY/extract.tsv"
reset_fakes
rc=0; out=$("$LAUNCH" "${base_args[@]}" --scratch "$AUTO_DIRECTORY" --dry-run 2>&1) || rc=$?
assert_rc 2 "$rc" "directory auto-extract target exits 2"
assert_eq launch_seat_extract_exists_differing "$out" "directory auto-extract target names exact refusal"
if [ ! -s "$CMUX_LOG" ]; then pass "directory auto-extract makes zero cmux calls"; else fail "directory auto-extract called cmux"; fi
if [ ! -e "$AUTO_DIRECTORY/workspace.txt" ]; then pass "directory auto-extract writes no workspace receipt"; else fail "directory auto-extract wrote workspace receipt"; fi

# Dry-run lays out scratch, invokes no fake, and prints the exact launch sequence.
reset_fakes
DRY="$TMP/dry"
out=$("$LAUNCH" "${base_args[@]}" --scratch "$DRY" --dry-run)
if [ ! -s "$CMUX_LOG" ] && [ ! -s "$PGREP_LOG" ] && [ -d "$DRY/gh-state" ] && [ -f "$DRY/wait-reply.py" ] && [ ! -e "$DRY/workspace.txt" ]; then
  pass "dry-run only creates scratch layout"
else
  fail "dry-run side effects"
fi
expected_dry=$(printf '%s\n' \
  "DRY-RUN $(shell_line "$HERE/scripts/mcp-json-rail.sh" "$CWD_DIR")" \
  "$START_LINE" \
  "DRY-RUN $(new_workspace_cmd_for "$DRY")" \
  "DRY-RUN $(shell_line "$FAKE_CMUX" send --workspace workspace:DRY-RUN -- "$START_LINE")" \
  "DRY-RUN $(shell_line "$FAKE_CMUX" send-key --workspace workspace:DRY-RUN enter)" \
  "DRY-RUN $(shell_line "$FAKE_PGREP" -f -x -- "$PROCESS_PATTERN")" \
  "DRY-RUN $(shell_line "$FAKE_CMUX" send --workspace workspace:DRY-RUN -- "$POINTER")" \
  "DRY-RUN $(shell_line "$FAKE_CMUX" send-key --workspace workspace:DRY-RUN enter)")
assert_eq "$expected_dry" "$out" "dry-run prints exact sequence"

# Happy path: every argv, readiness probe, and receipt is byte-exact.
reset_fakes
HAPPY="$TMP/happy"
out=$(PGREP_READY_ON=2 PGREP_PROCESS_LINE="$START_LINE" "$LAUNCH" "${base_args[@]}" --scratch "$HAPPY")
expected_cmux=$(printf '%s\n' \
  "$(argv_line new-workspace --name CW2-test --cwd "$CWD_DIR" --focus false --env "CLEANUP_ITEMS_REGISTRY=$(cleanup_registry_for "$HAPPY")" --env CLEANUP_SEAT=CW2-test)" \
  "$(argv_line send --workspace workspace:42 -- "$START_LINE")" \
  "$(argv_line send-key --workspace workspace:42 enter)" \
  "$(argv_line --id-format both workspace list)" \
  "$(argv_line send --workspace workspace:42 -- "$POINTER")" \
  "$(argv_line send-key --workspace workspace:42 enter)")
assert_eq "$expected_cmux" "$(cat "$CMUX_LOG")" "happy path exact ordered cmux argv"
expected_pgrep=$(printf '%s\n%s\n' "$(argv_line -f -x -- "$PROCESS_PATTERN")" "$(argv_line -f -x -- "$PROCESS_PATTERN")")
assert_eq "$expected_pgrep" "$(cat "$PGREP_LOG")" "happy path exact pgrep argv and pattern"
assert_eq workspace:42 "$(cat "$HAPPY/workspace.txt")" "workspace receipt exact"
expected_ledger="$FIXED_DATE"$'\t'"CHART"$'\t'"omp"$'\t'"openai-codex/gpt-test"$'\t'"high"$'\t'"$CWD_DIR"$'\t'"$BRIEF"$'\t'"workspace:42"$'\t'"4242"$'\t'"launched"$'\t'"-"$'\t'"-"
assert_eq "$expected_ledger" "$(cat "$HAPPY/launch-ledger.tsv")" "launched ledger exact row"
expected_lifecycle=$(printf '%s\n' \
  "$FIXED_DATE"$'\t'"launch"$'\t'"CW2-test"$'\t'"omp"$'\t'"$CWD_DIR"$'\t'"workspace:42"$'\t'"-"$'\t'"4242"$'\t'"workspace"$'\t'"-"$'\t'"-"$'\t'"-"$'\t'"30" \
  "$FIXED_DATE"$'\t'"watch-bypass"$'\t'"CW2-test"$'\t'"omp"$'\t'"$CWD_DIR"$'\t'"workspace:42"$'\t'"-"$'\t'"4242"$'\t'"$HAPPY/watch-CW2-test"$'\t'"-"$'\t'"-"$'\t'"-"$'\t'"-")
assert_eq "$expected_lifecycle" "$(cat "$HAPPY/seat-lifecycle.tsv")" "launch records the exact retirement identity and watch bypass"
assert_eq "$START_LINE"$'\n'"LAUNCHED workspace:42 pid=4242 scratch=$HAPPY model=openai-codex/gpt-test thinking=high" "$out" "success output exact"

for uuid_case in recorded wrong-name ambiguous; do
  case "$uuid_case" in
    recorded) uuid_list='workspace:42 CW2-test'; want_uuid=00000000-0000-4000-8000-000000000042 ;;
    wrong-name) uuid_list='workspace:42 someone-else'; want_uuid=- ;;
    ambiguous) uuid_list=$'workspace:42 CW2-test\nworkspace:42 CW2-test'; want_uuid=- ;;
  esac
  reset_fakes
  UUID_SCRATCH="$TMP/happy-uuid-$uuid_case"
  rc=0
  CMUX_WORKSPACE_LIST_OUTPUT="$uuid_list" PGREP_READY_ON=2 PGREP_PROCESS_LINE="$START_LINE" \
    "$LAUNCH" "${base_args[@]}" --scratch "$UUID_SCRATCH" >/dev/null 2>&1 || rc=$?
  assert_rc 0 "$rc" "launch with a $uuid_case UUID listing still succeeds"
  assert_eq "$want_uuid" "$(awk -F '\t' '$2 == "launch" { print $11 }' "$UUID_SCRATCH/seat-lifecycle.tsv")" \
    "launch with a $uuid_case UUID listing records workspace UUID $want_uuid"
done

# A prefixed/suffixed argv is not the expected process.
reset_fakes; rc=0
PREFIX="$TMP/prefix"
out=$(PGREP_PROCESS_LINE="prefix $START_LINE suffix" "$LAUNCH" "${base_args[@]}" --scratch "$PREFIX" --ready-timeout 0 2>&1) || rc=$?
assert_rc 2 "$rc" "prefixed process line exits 2"
assert_eq "$(argv_line -f -x -- "$PROCESS_PATTERN")" "$(cat "$PGREP_LOG")" "prefixed process uses exact pgrep argv"
expected_not_ready="$FIXED_DATE"$'\t'"CHART"$'\t'"omp"$'\t'"openai-codex/gpt-test"$'\t'"high"$'\t'"$CWD_DIR"$'\t'"$BRIEF"$'\t'"workspace:42"$'\t'"-"$'\t'"not_ready"$'\t'"-"$'\t'"-"
assert_eq "$expected_not_ready" "$(cat "$PREFIX/launch-ledger.tsv")" "not_ready ledger exact row"
assert_eq "$START_LINE"$'\n'"launch_seat_not_ready" "$out" "prefixed process refusal exact"

# Named rails stop before cmux.
run_refusal() {
  local label="$1" expected="$2"
  shift 2
  reset_fakes
  local rc=0 text
  text=$("$LAUNCH" "$@" 2>&1) || rc=$?
  assert_rc 2 "$rc" "$label exits 2"
  assert_eq "$expected" "$text" "$label names exact refusal"
  if [ ! -s "$CMUX_LOG" ]; then pass "$label makes zero cmux calls"; else fail "$label called cmux"; fi
}
# Relay uses an explicitly supplied workspace, with no launch or readiness probe.
# Reuse the same fake cmux boundary and argv log as launch and its fake pgrep.
RELAY_WS=workspace:999001
RELAY_LINE='-Read /tmp/seat notes/ask.md; literal $HOME `id` "quotes" and backslash \'
RELAY_SEND=$(shell_line "$FAKE_CMUX" send --workspace "$RELAY_WS" -- "$RELAY_LINE")
RELAY_ENTER=$(shell_line "$FAKE_CMUX" send-key --workspace "$RELAY_WS" enter)
RELAY_SEND_ARGV=$(argv_line send --workspace "$RELAY_WS" -- "$RELAY_LINE")
RELAY_ENTER_ARGV=$(argv_line send-key --workspace "$RELAY_WS" enter)
relay_args=(relay --workspace "$RELAY_WS" --line "$RELAY_LINE" --cmux "$FAKE_CMUX")
reset_fakes
out=$("$LAUNCH" "${relay_args[@]}")
assert_eq "" "$out" "relay success is silent"
assert_eq "$RELAY_SEND_ARGV"$'\n'"$RELAY_ENTER_ARGV" "$(cat "$CMUX_LOG")" "relay exact ordered argv preserves pointer bytes"
assert_eq 1 "$(grep -Fxc -- "$RELAY_SEND_ARGV" "$CMUX_LOG" || true)" "relay sends exactly one line"
assert_eq 1 "$(grep -Fxc -- "$RELAY_ENTER_ARGV" "$CMUX_LOG" || true)" "relay sends exactly one enter"
assert_eq 2 "$(wc -l <"$CMUX_LOG" | tr -d ' ')" "relay makes exactly two cmux calls, without discovery or screen reads"
assert_eq 0 "$(wc -l <"$PGREP_LOG" | tr -d ' ')" "relay does not probe readiness"

reset_fakes
out=$("$LAUNCH" "${relay_args[@]}" --dry-run)
assert_eq "DRY-RUN $RELAY_SEND"$'\n'"DRY-RUN $RELAY_ENTER" "$out" "relay dry-run prints the exact escaped pair"
assert_eq 0 "$(wc -l <"$CMUX_LOG" | tr -d ' ')" "relay dry-run makes zero cmux calls"
out=$("$LAUNCH" relay --workspace "$RELAY_WS" --line pointer --dry-run)
assert_eq "DRY-RUN cmux send --workspace $RELAY_WS -- pointer"$'\n'"DRY-RUN cmux send-key --workspace $RELAY_WS enter" "$out" "relay defaults to cmux and preserves an arbitrary explicit workspace"

run_refusal "relay missing workspace" launch_seat_relay_workspace_missing relay --cmux "$FAKE_CMUX" --line pointer
run_refusal "relay workspace without value" launch_seat_relay_workspace_missing relay --cmux "$FAKE_CMUX" --line pointer --workspace
run_refusal "relay empty workspace" launch_seat_relay_workspace_missing relay --cmux "$FAKE_CMUX" --workspace '' --line pointer
run_refusal "relay missing line" launch_seat_relay_line_missing relay --cmux "$FAKE_CMUX" --workspace "$RELAY_WS"
run_refusal "relay line without value" launch_seat_relay_line_missing relay --cmux "$FAKE_CMUX" --workspace "$RELAY_WS" --line
run_refusal "relay empty line" launch_seat_relay_line_missing relay --cmux "$FAKE_CMUX" --workspace "$RELAY_WS" --line ''
run_refusal "relay LF payload" launch_seat_relay_line_multiline relay --cmux "$FAKE_CMUX" --workspace "$RELAY_WS" --line $'first\nsecond'
run_refusal "relay CRLF payload" launch_seat_relay_line_multiline relay --cmux "$FAKE_CMUX" --workspace "$RELAY_WS" --line $'first\r\nsecond'
run_refusal "relay CR payload" launch_seat_relay_line_multiline relay --cmux "$FAKE_CMUX" --workspace "$RELAY_WS" --line $'first\rsecond'
run_refusal "relay trailing LF" launch_seat_relay_line_multiline relay --cmux "$FAKE_CMUX" --workspace "$RELAY_WS" --line $'pointer\n'
run_refusal "relay dry-run multiline" launch_seat_relay_line_multiline relay --cmux "$FAKE_CMUX" --workspace "$RELAY_WS" --line $'first\nsecond' --dry-run
run_refusal "relay unknown argument" launch_seat_argument_unknown "${relay_args[@]}" --unknown
run_refusal "relay cmux without value" launch_seat_argument_missing relay --workspace "$RELAY_WS" --line pointer --cmux

# Both failure stages stop immediately and print only the remaining commands.
reset_fakes
rc=0
out=$(CMUX_FAIL_CALL=1 "$LAUNCH" "${relay_args[@]}" 2>&1) || rc=$?
assert_rc 3 "$rc" "relay denied send exits 3"
assert_eq "DENIED at send-relay. Run by hand: ! $RELAY_SEND"$'\n'"  $RELAY_ENTER" "$out" "relay denied send prints the exact hand-finishable pair"
assert_eq "$RELAY_SEND_ARGV" "$(cat "$CMUX_LOG")" "relay denied send does not enter or retry"
assert_eq 1 "$(wc -l <"$CMUX_LOG" | tr -d ' ')" "relay denied send makes exactly one attempt"
reset_fakes
rc=0
out=$(CMUX_FAIL_CALL=2 "$LAUNCH" "${relay_args[@]}" 2>&1) || rc=$?
assert_rc 3 "$rc" "relay denied enter exits 3"
assert_eq "DENIED at enter-relay. Run by hand: ! $RELAY_ENTER" "$out" "relay denied enter prints only the remaining command"
assert_eq "$RELAY_SEND_ARGV"$'\n'"$RELAY_ENTER_ARGV" "$(cat "$CMUX_LOG")" "relay denied enter does not resend or retry"
assert_eq 2 "$(wc -l <"$CMUX_LOG" | tr -d ' ')" "relay denied enter makes exactly two attempts"

run_refusal "missing brief" launch_seat_brief_missing --kind CHART --harness omp --model p/m --thinking high --cwd "$CWD_DIR" --brief "$TMP/nope" --scratch "$TMP/r1" --name x --cmux "$FAKE_CMUX" --no-census
MCP_DIR="$TMP/mcp"; mkdir -p "$MCP_DIR"; touch "$MCP_DIR/.mcp.json"
run_refusal "mcp json" launch_seat_mcp_json_present --kind CHART --harness omp --model p/m --thinking high --cwd "$MCP_DIR" --brief "$BRIEF" --scratch "$TMP/r2" --name x --cmux "$FAKE_CMUX" --no-census
run_refusal "missing thinking" launch_seat_thinking_required --kind CHART --harness omp --model p/m --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$TMP/r3" --name x --cmux "$FAKE_CMUX" --no-census
run_refusal "hook resume" launch_seat_hook_invalid "${base_args[@]}" --scratch "$TMP/r4" --hook --resume
run_refusal "hook print" launch_seat_hook_invalid "${base_args[@]}" --scratch "$TMP/r5" --hook -p
run_refusal "hook metacharacters" launch_seat_hook_invalid "${base_args[@]}" --scratch "$TMP/r6" --hook 'x; rm y'
run_refusal "hook backslash" launch_seat_hook_invalid "${base_args[@]}" --scratch "$TMP/r6b" --hook '/tmp/x\y'
run_refusal "option-like name" launch_seat_name_invalid "${base_args[@]}" --scratch "$TMP/r7" --name --print
run_refusal "option-like model" launch_seat_argument_invalid "${base_args[@]}" --scratch "$TMP/r8" --model -r
FORBIDDEN_CWD="$TMP/cwd --resume suffix"; mkdir -p "$FORBIDDEN_CWD"
run_refusal "composed forbidden flag" launch_seat_forbidden_flag "${base_args[@]}" --scratch "$TMP/r9" --cwd "$FORBIDDEN_CWD" --dry-run
for bad_model in /x x/ '<pinned>' provider/model; do
  run_refusal "bad model $bad_model" launch_seat_model_unpinned "${base_args[@]}" --scratch "$TMP/model-${bad_model//\//_}" --model "$bad_model"
done

# Gemini Pro is never dispatched (owner decision 2026-09-27), seats included:
# launch-seat.sh's own --model path must refuse before any cmux call, the
# same as the three CLI dispatchers' shared scripts/model-selection.sh guard.
# Variants stay within launch-seat's own pre-existing pinned "provider/model"
# shape (lowercase provider, `/` required) so they actually reach the guard —
# an uppercase provider or a bare id with no `/` is already refused earlier,
# for an unrelated reason, as launch_seat_model_unpinned (still exit 2,
# still zero cmux calls; covered directly against scripts/model-selection.sh
# in scripts/tests/test_model_selection.py, which has no such pin format).
# The refusal's wording is the engine closure's: its token and the matched id, no replacement model.
for pro_model in \
  google-antigravity/gemini-3.1-pro \
  google-antigravity/Gemini-3.1-Pro \
  google-antigravity/GEMINI-3.1-PRO
do
  reset_fakes
  rc=0
  out=$("$LAUNCH" "${base_args[@]}" --scratch "$TMP/model-pro-${pro_model//\//_}" --model "$pro_model" 2>&1) || rc=$?
  assert_rc 2 "$rc" "gemini pro seat $pro_model exits 2"
  assert_has "$out" "gemini_pro_refused" "gemini pro seat $pro_model names the refusal token"
  if [ ! -s "$CMUX_LOG" ]; then pass "gemini pro seat $pro_model makes zero cmux calls"; else fail "gemini pro seat $pro_model called cmux"; fi
done

# DE-c18: continuation seats accept the exact trailing [1m] variant; ROLL joined them 2026-09-22 (below).
VARIANT_BRIEF="$TMP/handoff-variant.txt"
[ ! -L "$VARIANT_BRIEF" ] || exit 1
printf 'continuation brief\n' >"$VARIANT_BRIEF"
variant_args=(--harness claude --cwd "$CWD_DIR" --brief "$VARIANT_BRIEF" --name variant --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --dry-run --no-census --no-watch)
for variant_model in 'claude-fable-5-1[1m]' claude-fable-5-1; do
  seed_continued_seat "$TMP/variant-$variant_model" variant ROLL claude
  cp "$VARIANT_BRIEF" "$TMP/variant-$variant_model/handoff-variant.txt"
  reset_fakes; rc=0
  out=$("$LAUNCH" "${variant_args[@]}" --kind continuation --model "$variant_model" --scratch "$TMP/variant-$variant_model" --brief "$TMP/variant-$variant_model/handoff-variant.txt" 2>&1) || rc=$?
  assert_rc 0 "$rc" "continuation accepts $variant_model"
  assert_start_line "$out" claude \
    "$(shell_line claude --model "$variant_model" --name variant --effort medium)" \
    "continuation renders the exact start line for $variant_model"
  if [ ! -s "$CMUX_LOG" ] && [ ! -s "$PGREP_LOG" ]; then
    pass "continuation $variant_model dry-run makes zero process calls"
  else
    fail "continuation $variant_model dry-run called a process boundary"
  fi
done
# Packet continuations carry initial rules and open elections by heading.
PKT_BRIEF="$TMP/handoff-packet.txt"
printf '# packet\n## § 00 Decoy\nDECOY-ZEROZERO\n## § 10 Decoy\nDECOY-TEN\n## § 0 Rules\nSTART-ROW-ALPHA\nsecond line\n## § 1 Rows\nROW-BODY-ONE\n## § 3 Lanes\nLANE-BODY-THREE\n## § 4 DONE\nDONE-BODY-FOUR\n## § 40 Decoy\nDECOY-FORTY\n## § 6 Open elections\nELECTION-BODY-SIX\n' >"$PKT_BRIEF"
PKT_ARGS=(--harness claude --cwd "$CWD_DIR" --name pkt --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --dry-run --no-census --no-watch --model claude-fable-5-1)
seed_continued_seat "$TMP/pkt-both" packet ROLL claude
PKT_BOTH="$TMP/pkt-both/handoff-packet.txt"
cp "$PKT_BRIEF" "$PKT_BOTH"
reset_fakes; rc=0
out=$("$LAUNCH" "${PKT_ARGS[@]}" --brief "$PKT_BOTH" --kind continuation --scratch "$TMP/pkt-both" 2>&1) || rc=$?
assert_rc 0 "$rc" "continuation packet launch dry-run"
PKT_SEND() { printf '%s' "$1"; }
PKT_PLAIN() { printf '%s' "${1//\\/}"; }
PKT_CARD="$CARD_ROOT/skills/orchestrate/references/seat-cards/roll.md"
assert_has "$(PKT_PLAIN "$out")" "$(PKT_SEND "You are the continuation seat; your brief is $PKT_BOTH. Its § 0 and Open elections follow inline: [## § 0 Rules START-ROW-ALPHA second line ] [## § 6 Open elections ELECTION-BODY-SIX ] Page every other section by heading (grep -n '^## ' then a bounded sed -n), never read the packet whole. Seat card: $PKT_CARD")" "continuation pointer carries § 0 and open elections inline on one line"
assert_has "$out" "START-ROW-ALPHA" "continuation carries § 0 content"
assert_has "$out" "ELECTION-BODY-SIX" "continuation carries Open elections content"
assert_not_has "$out" "ROW-BODY-ONE" "continuation pointer omits § 1"
assert_not_has "$out" "LANE-BODY-THREE" "continuation pointer omits § 3"
assert_not_has "$out" "DONE-BODY-FOUR" "continuation pointer omits § 4 DONE"
assert_not_has "$out" "DECOY-ZEROZERO" "continuation pointer rejects § 00 as § 0"
assert_not_has "$out" "DECOY-TEN" "continuation pointer rejects § 10 as § 0"
assert_not_has "$out" "DECOY-FORTY" "continuation pointer omits § 40"
assert_not_has "$out" "in full before any other tool call" "continuation pointer drops the read-in-full wording"
PKT_NO4="$TMP/pkt-no4/handoff-no4.txt"
mkdir -p "$TMP/pkt-no4"
printf '# packet\n## 0 Rules\nSTART-ROW-ALPHA\n## 1 Rows\nROW-BODY-ONE\n' >"$PKT_NO4"
seed_continued_seat "$TMP/pkt-no4" no4 ROLL claude
reset_fakes; rc=0
out=$("$LAUNCH" "${PKT_ARGS[@]}" --brief "$PKT_NO4" --kind continuation --scratch "$TMP/pkt-no4" 2>&1) || rc=$?
assert_rc 0 "$rc" "continuation packet missing elections dry-run"
assert_has "$(PKT_PLAIN "$out")" "$(PKT_SEND "Read $PKT_NO4 in full before any other tool call — you are the continuation seat it describes. Seat card: $PKT_CARD")" "continuation missing elections keeps the full-read rule"
assert_not_has "$(PKT_PLAIN "$out")" "never read the packet whole" "continuation missing elections has no paging rule"
# director-handoff.md names no predecessor seat, so no card can be chosen
# for it: it is not a continuation brief, and the launch refuses up front.
DIRECTOR_HANDOFF="$TMP/director-handoff.md"
printf 'Continue the assigned work from this brief.\n' >"$DIRECTOR_HANDOFF"
seed_continued_seat "$TMP/director-handoff" director-1 DIRECTOR claude
reset_fakes; rc=0
out=$("$LAUNCH" "${PKT_ARGS[@]}" --brief "$DIRECTOR_HANDOFF" --kind continuation --scratch "$TMP/director-handoff" 2>&1) || rc=$?
assert_rc 2 "$rc" "director-handoff.md continuation names no predecessor and refuses"
assert_eq launch_seat_continuation_brief_invalid "$(printf '%s\n' "$out" | head -1)" \
  "director-handoff.md continuation refusal is named"
if [ ! -s "$CMUX_LOG" ]; then pass "director-handoff.md continuation makes zero cmux calls"; else fail "director-handoff.md continuation called cmux"; fi
for other_brief in handoff-close-stage1.txt; do
  other_path="$TMP/${other_brief%.*}/$other_brief"
  mkdir -p "$TMP/${other_brief%.*}"
  printf 'Continue the assigned work from this brief.\n' >"$other_path"
  seed_continued_seat "$TMP/${other_brief%.*}" close-stage1 ROLL claude
  reset_fakes; rc=0
  out=$("$LAUNCH" "${PKT_ARGS[@]}" --brief "$other_path" --kind continuation --scratch "$TMP/${other_brief%.*}" 2>&1) || rc=$?
  assert_rc 0 "$rc" "$other_brief continuation dry-run"
  assert_has "$(PKT_PLAIN "$out")" "$(PKT_SEND "Read $other_path in full before any other tool call — you are the continuation seat it describes. Seat card: $PKT_CARD")" "$other_brief keeps the full-read rule"
  assert_not_has "$(PKT_PLAIN "$out")" "never read the packet whole" "$other_brief has no paging rule"
done
for other_brief in handoff-close-stage1.txt; do
  other_path="$TMP/headings-${other_brief%.*}/$other_brief"
  mkdir -p "$TMP/headings-${other_brief%.*}"
  printf '# relay\n## § 0 Rules\nRELAY-START\n## § 4 Open elections\nRELAY-ELECTIONS\n' >"$other_path"
  seed_continued_seat "$TMP/headings-${other_brief%.*}" close-stage1 ROLL claude
  reset_fakes; rc=0
  out=$("$LAUNCH" "${PKT_ARGS[@]}" --brief "$other_path" --kind continuation --scratch "$TMP/headings-${other_brief%.*}" 2>&1) || rc=$?
  assert_rc 0 "$rc" "$other_brief with packet headings dry-run"
  assert_has "$(PKT_PLAIN "$out")" "$(PKT_SEND "Read $other_path in full before any other tool call — you are the continuation seat it describes. Seat card: $PKT_CARD")" "$other_brief with packet headings keeps full reading"
  assert_not_has "$(PKT_PLAIN "$out")" "never read the packet whole" "$other_brief with packet headings has no paging rule"
done
PKT_PLAIN_HEADINGS="$TMP/pkt-plain/handoff-plain.txt"
mkdir -p "$TMP/pkt-plain"
printf '# packet\n## 10 Decoy\nDECOY-TEN\n## 0 Rules\nPLAIN-ZERO\n## 40 Decoy\nDECOY-FORTY\n## 4 Open elections\nPLAIN-ELECTIONS\n' >"$PKT_PLAIN_HEADINGS"
seed_continued_seat "$TMP/pkt-plain" plain ROLL claude
reset_fakes; rc=0
out=$("$LAUNCH" "${PKT_ARGS[@]}" --brief "$PKT_PLAIN_HEADINGS" --kind continuation --scratch "$TMP/pkt-plain" 2>&1) || rc=$?
assert_rc 0 "$rc" "continuation plain headings dry-run"
assert_has "$out" "PLAIN-ZERO" "plain § 0 is carried"
assert_has "$out" "PLAIN-ELECTIONS" "open elections at § 4 are carried by heading"
assert_not_has "$out" "DECOY-TEN" "plain § 10 is not § 0"
assert_not_has "$out" "DECOY-FORTY" "plain § 40 is not elections"
reset_fakes; rc=0
out=$("$LAUNCH" "${PKT_ARGS[@]}" --brief "$PKT_BRIEF" --kind ROLL --scratch "$TMP/pkt-roll" 2>&1) || rc=$?
assert_rc 0 "$rc" "ROLL packet-shaped brief dry-run"
assert_has "$(PKT_PLAIN "$out")" "$(PKT_SEND "Read $PKT_BRIEF in full before any other tool call — you are the ROLL seat it describes. Seat card: $PKT_CARD")" "non-continuation kind keeps the plain pointer"
assert_not_has "$out" "START-ROW-ALPHA" "non-continuation kind inlines nothing"
for variant_kind in MERGE SWEEP; do
  run_refusal "$variant_kind rejects [1m]" launch_seat_model_unpinned "${variant_args[@]}" --kind "$variant_kind" --model 'claude-fable-5-1[1m]' --scratch "$TMP/variant-$variant_kind"
done
for variant_model in 'claude-fable-5-1[1m]' claude-fable-5-1 claude-opus-5-5; do
  reset_fakes; rc=0
  out=$("$LAUNCH" "${variant_args[@]}" --kind CHART --model "$variant_model" --scratch "$TMP/variant-chart-${variant_model//[^a-zA-Z0-9]/_}" 2>&1) || rc=$?
  assert_rc 0 "$rc" "CHART accepts $variant_model"
  assert_start_line "$out" claude \
    "$(shell_line claude --model "$variant_model" --name variant --effort medium)" \
    "CHART renders the exact start line for $variant_model"
done
for variant_model in claude-unpinned-0; do
  run_refusal "CHART rejects $variant_model" launch_seat_model_unpinned "${variant_args[@]}" --kind CHART --model "$variant_model" --scratch "$TMP/variant-chart-$variant_model"
done
for variant_model in 'claude-fable-5-1[2m]' 'claude-fable-5-1[1m]x' '[1m]' 'claude-INVALID[1m]'; do
  seed_continued_seat "$TMP/variant-$variant_model" variant ROLL claude
  cp "$VARIANT_BRIEF" "$TMP/variant-$variant_model/handoff-variant.txt"
  run_refusal "continuation rejects $variant_model" launch_seat_model_unpinned "${variant_args[@]}" --kind continuation --model "$variant_model" --scratch "$TMP/variant-$variant_model" --brief "$TMP/variant-$variant_model/handoff-variant.txt"
done

# Context diet (2026-09-22): ROLL accepts the exact trailing [1m] variant (a seat is born at ~56k, so a
# STANDARD ROLL had 94k to its 150k WRAP); Claude seats take --effort from the CLI's own set, OMP seats
# refuse it, an absent --effort defaults to medium, and the ledger's fifth column carries the effective
# value where OMP seats carry their --thinking level.
reset_fakes; rc=0
out=$("$LAUNCH" "${variant_args[@]}" --kind ROLL --model 'claude-opus-5[1m]' --scratch "$TMP/variant-roll-1m" 2>&1) || rc=$?
assert_rc 0 "$rc" "ROLL accepts claude-opus-5[1m]"
assert_start_line "$out" claude \
  "$(shell_line claude --model 'claude-opus-5[1m]' --name variant --effort medium)" \
  "ROLL renders the exact [1m] start line"
if [ ! -s "$CMUX_LOG" ] && [ ! -s "$PGREP_LOG" ]; then
  pass "ROLL [1m] dry-run makes zero process calls"
else
  fail "ROLL [1m] dry-run called a process boundary"
fi
for variant_model in 'claude-opus-5[2m]' 'claude-opus-5[1m]x' 'claude-INVALID[1m]'; do
  run_refusal "ROLL rejects $variant_model" launch_seat_model_unpinned "${variant_args[@]}" --kind ROLL --model "$variant_model" --scratch "$TMP/variant-roll-$variant_model"
done
for effort_level in low medium high xhigh max; do
  reset_fakes; rc=0
  out=$("$LAUNCH" "${variant_args[@]}" --kind ROLL --model claude-opus-5 --effort "$effort_level" --scratch "$TMP/effort-$effort_level" 2>&1) || rc=$?
  assert_rc 0 "$rc" "claude seat accepts --effort $effort_level"
  assert_start_line "$out" claude \
    "$(shell_line claude --model claude-opus-5 --name variant --effort "$effort_level")" \
    "claude seat renders the exact --effort $effort_level start line"
done
reset_fakes; rc=0
out=$("$LAUNCH" "${variant_args[@]}" --kind ROLL --model claude-opus-5 --scratch "$TMP/effort-absent" 2>&1) || rc=$?
assert_rc 0 "$rc" "claude seat without --effort still launches"
assert_start_line "$out" claude \
  "$(shell_line claude --model claude-opus-5 --name variant --effort medium)" \
  "claude seat without --effort defaults its exact start line to medium"
assert_has "$out" "--effort medium" "absent --effort adds the medium default"
run_refusal "bad effort" launch_seat_effort_invalid "${variant_args[@]}" --kind ROLL --model claude-opus-5 --effort bogus --scratch "$TMP/effort-bogus"
run_refusal "option-like effort" launch_seat_argument_invalid "${variant_args[@]}" --kind ROLL --model claude-opus-5 --effort -r --scratch "$TMP/effort-option"
run_refusal "effort on omp" launch_seat_effort_harness_invalid "${base_args[@]}" --scratch "$TMP/effort-omp" --effort high
reset_fakes
EFFORT_HAPPY="$TMP/effort-happy"
EFFORT_START_LINE="claude --model claude-opus-5 --name effort-test --effort medium"
out=$(PGREP_READY_ON=2 PGREP_PROCESS_LINE="$EFFORT_START_LINE" "$LAUNCH" --kind ROLL --harness claude --model claude-opus-5 --effort medium --cwd "$CWD_DIR" --brief "$VARIANT_BRIEF" --name effort-test --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --no-watch --scratch "$EFFORT_HAPPY")
expected_effort_ledger="$FIXED_DATE"$'\t'"ROLL"$'\t'"claude"$'\t'"claude-opus-5"$'\t'"medium"$'\t'"$CWD_DIR"$'\t'"$VARIANT_BRIEF"$'\t'"workspace:42"$'\t'"4242"$'\t'"launched"$'\t'"-"$'\t'"-"
assert_eq "$expected_effort_ledger" "$(cat "$EFFORT_HAPPY/launch-ledger.tsv")" "--effort lands in the ledger's fifth column"
assert_start_line "$out" claude \
  "$(shell_line claude --model claude-opus-5 --name effort-test --effort medium)" \
  "--effort happy path renders the exact start line"
assert_eq "LAUNCHED workspace:42 pid=4242 scratch=$EFFORT_HAPPY model=claude-opus-5 effort=medium" "${out#*$'\n'}" "--effort happy path reports the model and effort"

# An unparseable workspace never sends.
reset_fakes; rc=0
out=$(CMUX_WORKSPACE_OUTPUT=garbage PGREP_PROCESS_LINE="$START_LINE" "$LAUNCH" "${base_args[@]}" --scratch "$TMP/unparsed" 2>&1) || rc=$?
assert_rc 2 "$rc" "unparseable workspace exits 2"
assert_eq "$START_LINE"$'\n'"launch_seat_workspace_unparsed"$'\n'"LAUNCH-REFUSED workspace-leftover workspace=CW2-test"$'\n'"launch_seat_launch_incomplete" "$out" "unparseable workspace refusal exact"
assert_eq "$(argv_line new-workspace --name CW2-test --cwd "$CWD_DIR" --focus false --env "CLEANUP_ITEMS_REGISTRY=$(cleanup_registry_for "$TMP/unparsed")" --env CLEANUP_SEAT=CW2-test)" "$(cat "$CMUX_LOG")" "unparseable workspace leaves an unidentified target alone"
assert_has "$(cat "$TMP/unparsed/launch-ledger.tsv")" $'\t'"launch_refused"$'\t' "unparseable workspace records refusal"

# The fake pgrep's pid 4242 and the retire fixtures' pid 7001 stand for seats
# that have already exited. Say so through LAUNCH_SEAT_PS: left to the real ps,
# the launcher asks about whatever unrelated process holds that pid at that
# moment (a launch failure then keeps its workspace; a retirement is refused).
DEAD_PS="$TMP/dead-ps"
printf '#!/bin/sh\nexit 1\n' >"$DEAD_PS"
chmod +x "$DEAD_PS"

# Every cmux failure point prints its complete, exact fallback once and stops.
run_denial() {
  local call="$1" step="$2" fallback="$3" expected_calls="$4" rc=0 text
  reset_fakes
  text=$(CMUX_FAIL_CALL="$call" PGREP_PROCESS_LINE="$START_LINE" LAUNCH_SEAT_PS="$DEAD_PS" "$LAUNCH" "${base_args[@]}" --scratch "$TMP/denied-$call" 2>&1) || rc=$?
  assert_rc 3 "$rc" "$step denial exits 3"
  if [ "$call" -gt 1 ]; then
    fallback="$fallback"$'\n'"LAUNCH-REFUSED workspace-closed workspace=workspace:42"$'\n'"launch_seat_launch_incomplete"
    expected_calls=$((expected_calls + 1))
    assert_has "$(cat "$TMP/denied-$call/launch-ledger.tsv")" $'\t'"launch_refused"$'\t' "$step denial records refusal"
  else
    fallback="LAUNCH-REFUSED workspace-leftover workspace=CW2-test"$'\n'"launch_seat_new_workspace_failed"$'\n'"$fallback"
    assert_has "$(cat "$TMP/denied-$call/launch-ledger.tsv")" $'\t'"new_workspace_failed"$'\t' "$step denial records refusal"
  fi
  assert_eq "$START_LINE"$'\n'"$fallback" "$text" "$step denial exact fallback block"
  assert_eq "$expected_calls" "$(wc -l <"$CMUX_LOG" | tr -d ' ')" "$step denial exact call count"
}
run_denial 1 new-workspace "DENIED at new-workspace. Run by hand: ! $(new_workspace_cmd_for "$TMP/denied-1")" 1
run_denial 2 send-start "DENIED at send-start. Run by hand: ! $SEND_START"$'\n'"  $ENTER_START"$'\n'"  $SEND_POINTER"$'\n'"  $ENTER_POINTER" 2
run_denial 3 enter-start "DENIED at enter-start. Run by hand: ! $ENTER_START"$'\n'"  $SEND_POINTER"$'\n'"  $ENTER_POINTER" 3
# Call 4 is the UUID listing: the launch rows are written as soon as the pid
# is known, before the pointer is sent, so the pointer is calls 5 and 6.
run_denial 5 send-pointer "DENIED at send-pointer. Run by hand: ! $SEND_POINTER"$'\n'"  $ENTER_POINTER" 5
run_denial 6 enter-pointer "DENIED at enter-pointer. Run by hand: ! $ENTER_POINTER" 6

# QX18: an incomplete launch leaves exactly one launched ledger row and one
# lifecycle launch row from the moment its pid is known.
launch_rows_for() {  # <scratch>: "<launched ledger rows> <lifecycle launch rows for CW2-test>"
  printf '%s %s\n' \
    "$(awk -F '\t' '$10 == "launched" { n++ } END { print n + 0 }' "$1/launch-ledger.tsv")" \
    "$(awk -F '\t' '$2 == "launch" && $3 == "CW2-test" { n++ } END { print n + 0 }' "$1/seat-lifecycle.tsv")"
}
continue_from() {  # <scratch>: a continuation of CW2-test from that scratch (dry run)
  printf 'packet\n' >"$1/handoff-CW2-test.txt"
  reset_fakes; rc=0
  out=$("$LAUNCH" "${PKT_ARGS[@]}" --brief "$1/handoff-CW2-test.txt" --kind continuation --scratch "$1" 2>&1) || rc=$?
}
# (d) A dead seat's pointer denial ends launch_refused with its workspace
# closed; its one launch row is hidden, so a continuation of it still refuses.
for denied in 5 6; do
  assert_eq "1 1" "$(launch_rows_for "$TMP/denied-$denied")" "denial $denied leaves one launched row and one launch row"
  continue_from "$TMP/denied-$denied"
  assert_rc 2 "$rc" "continuation of a refused dead-seat launch (denial $denied) refuses"
  assert_eq launch_seat_continuation_predecessor_missing "$(printf '%s\n' "$out" | head -1)" \
    "continuation of a refused dead-seat launch (denial $denied) names predecessor_missing"
done
# (a) The same pointer failure on a live OMP seat (no "Socket closed before
# reply"): exit 3, the incomplete-launch token, pointer_unsent, the exact
# pointer text and no runnable send (nor INSPECT-PANE, since cmux answered with
# another error), the workspace left open, and one launched row plus one
# lifecycle launch row.
INCOMPLETE_LIVE_PS="$TMP/incomplete-live-ps"
printf '#!/bin/sh\nexit 0\n' >"$INCOMPLETE_LIVE_PS"
chmod +x "$INCOMPLETE_LIVE_PS"
INCOMPLETE="$TMP/incomplete-live"
reset_fakes; rc=0
text=$(CMUX_FAIL_CALL=5 PGREP_PROCESS_LINE="$START_LINE" LAUNCH_SEAT_PS="$INCOMPLETE_LIVE_PS" "$LAUNCH" "${base_args[@]}" --scratch "$INCOMPLETE" 2>&1) || rc=$?
assert_rc 3 "$rc" "live-seat pointer denial exits 3"
assert_has "$text" "DENIED at send-pointer. POINTER-UNSENT: the launcher types nothing more into this seat" "live-seat pointer failure names the failed step"
assert_not_has "$text" "Run by hand" "live-seat pointer failure prints no runnable send"
assert_not_has "$text" "$SEND_POINTER" "live-seat pointer failure prints no by-hand pointer send"
assert_has "$text" "POINTER-TEXT: $POINTER"$'\n' "live-seat pointer failure prints the exact pointer text"
assert_not_has "$text" "INSPECT-PANE" "live-seat pointer failure with another error prints no INSPECT-PANE"
assert_not_has "$text" "SENDMESSAGE" "live-seat OMP pointer failure prints no SENDMESSAGE"
assert_eq launch_seat_launch_incomplete "$(printf '%s\n' "$text" | tail -1)" "live-seat pointer denial ends launch_seat_launch_incomplete"
assert_has "$text" "WATCH-UNARMED live pid=4242 workspace=workspace:42" "live-seat pointer denial names the live seat"
assert_not_has "$text" "MANUAL RELEASE" "live-seat pointer denial prints no MANUAL RELEASE line"
assert_eq "launched pointer_unsent" "$(awk -F '\t' '{ printf "%s%s", (NR > 1 ? " " : ""), $10 }' "$INCOMPLETE/launch-ledger.tsv")" \
  "live-seat pointer failure records launched then pointer_unsent"
assert_eq "1 1" "$(launch_rows_for "$INCOMPLETE")" "live-seat pointer denial leaves one launched row and one launch row"
assert_eq 0 "$(awk -F '\t' '$2 == "close-workspace" { n++ } END { print n + 0 }' "$CMUX_LOG")" "live-seat pointer denial keeps the workspace"
# (b) A continuation of that label resolves its kind.
continue_from "$INCOMPLETE"
assert_rc 0 "$rc" "continuation of an incomplete live launch resolves"
assert_not_has "$out" launch_seat_continuation_predecessor_missing "continuation of an incomplete live launch finds its predecessor"
assert_has "$(PKT_PLAIN "$out")" "Seat card: $CARD_ROOT/skills/orchestrate/references/seat-cards/chart.md" "continuation of an incomplete live launch takes its CHART card"
# (c) Retire of that label: workspace gone and its recorded pid 4242 gone
# (DEAD_PS), retired as never armed; workspace still listed, the
# missing-transcript refusal, never a missing launch row or a stale identity.
# Retire reads the recorded pid before it reports a never-armed seat retired,
# so the real ps would answer for whatever process holds 4242.
reset_fakes; rc=0
out=$(CMUX_WORKSPACE_LIST_OUTPUT="workspace:7 other" LAUNCH_SEAT_PS="$DEAD_PS" "$LAUNCH" retire CW2-test --scratch "$INCOMPLETE" --cmux "$FAKE_CMUX" 2>&1) || rc=$?
assert_rc 0 "$rc" "retire of an incomplete launch whose workspace is gone exits 0"
assert_eq "retired CW2-test watcher=never-armed" "$(printf '%s\n' "$out" | head -1)" "retire of an incomplete launch whose workspace is gone prints never-armed"
reset_fakes; rc=0
out=$(CMUX_WORKSPACE_LIST_OUTPUT="workspace:42 CW2-test" "$LAUNCH" retire CW2-test --scratch "$INCOMPLETE" --cmux "$FAKE_CMUX" 2>&1) || rc=$?
assert_rc 2 "$rc" "retire of an incomplete launch whose workspace is listed refuses"
assert_eq launch_seat_retire_missing_transcript "$(printf '%s\n' "$out" | head -1)" \
  "retire of an incomplete launch whose workspace is listed names missing_transcript"
assert_not_has "$out" launch_seat_retire_stale_identity "retire of an incomplete launch is never a stale identity"
assert_not_has "$out" launch_seat_lifecycle_launch_missing "retire of an incomplete launch always finds its launch row"

# A worktree launch resolves the local base read-only and never fetches.
WORKTREE_BIN="$TMP/worktree-bin"; mkdir -p "$WORKTREE_BIN" "$TMP/source-repo"
WORKTREE_GIT_LOG="$TMP/worktree-git.log"; export WORKTREE_GIT_LOG
cat >"$WORKTREE_BIN/git" <<'FAKE'
#!/usr/bin/env bash
# The engine verification's three read forms reach the real git, unlogged.
if [ "${1:-}" = -C ] && [ "${2:-}" = "${POOL_TEST_ENGINE_REPO:-}" ]; then
  case "${3:-} ${4:-}" in
    "rev-parse --show-toplevel"|"cat-file blob"|"cat-file -t") exec "$POOL_TEST_REAL_GIT" "$@" ;;
  esac
fi
printf '%s' "$#" >>"$WORKTREE_GIT_LOG"; printf '\t%s' "$@" >>"$WORKTREE_GIT_LOG"; printf '\n' >>"$WORKTREE_GIT_LOG"
if [ "${4-}" = --verify ] && [ "${6-}" = origin/main ]; then
  [ "${ORIGIN_MAIN_MISSING:-0}" -eq 0 ] || exit 1
  printf '%s\n' 0123456789abcdef0123456789abcdef01234567
  exit 0
fi
exit 1
FAKE
chmod +x "$WORKTREE_BIN/git"
: >"$WORKTREE_GIT_LOG"
WT_CWD="$TMP/new-worktree"
out=$(PATH="$WORKTREE_BIN:$PATH" "$LAUNCH" --kind ROLL --harness omp --model google-antigravity/gemini-3.8-flash --thinking medium --worktree "$TMP/source-repo:$WT_CWD" --brief "$BRIEF" --scratch "$TMP/wt-scratch" --name roll-cw-records --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --dry-run --no-census)
assert_has "$out" "BASE origin/main 0123456789abcdef0123456789abcdef01234567" "worktree prints resolved base sha"
assert_has "$out" "DRY-RUN git -C $TMP/source-repo worktree add -b new-worktree $WT_CWD origin/main" "absolute worktree cwd happy path dry-run creates from origin/main"
assert_not_has "$out$(cat "$WORKTREE_GIT_LOG")" "fetch" "worktree paths never fetch"
: >"$WORKTREE_GIT_LOG"; rc=0
out=$(ORIGIN_MAIN_MISSING=1 PATH="$WORKTREE_BIN:$PATH" "$LAUNCH" --kind ROLL --harness omp --model p/m --thinking medium --worktree "$TMP/source-repo:$WT_CWD" --brief "$BRIEF" --scratch "$TMP/wt-missing" --name x --dry-run --no-census 2>&1) || rc=$?
assert_rc 2 "$rc" "missing origin/main exits 2"
assert_eq launch_seat_origin_main_missing "$out" "missing origin/main exact refusal"
# A --worktree cwd must be absolute and outside the repo. Relative and
# in-repo paths are refused before git worktree add.
: >"$WORKTREE_GIT_LOG"; rc=0
out=$(PATH="$WORKTREE_BIN:$PATH" "$LAUNCH" --kind ROLL --harness omp --model p/m --thinking medium --worktree "$TMP/source-repo:relative-wt" --brief "$BRIEF" --scratch "$TMP/wt-relative" --name x --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --dry-run --no-census 2>&1) || rc=$?
assert_rc 2 "$rc" "relative worktree cwd exits 2"
assert_eq launch_seat_worktree_relative "$out" "relative worktree cwd exact refusal"
assert_not_has "$out$(cat "$WORKTREE_GIT_LOG")" "worktree add" "relative worktree cwd never runs git worktree add"
: >"$WORKTREE_GIT_LOG"; rc=0
out=$(PATH="$WORKTREE_BIN:$PATH" "$LAUNCH" --kind ROLL --harness omp --model p/m --thinking medium --worktree "$TMP/source-repo:$TMP/source-repo/inside" --brief "$BRIEF" --scratch "$TMP/wt-in-repo" --name x --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --dry-run --no-census 2>&1) || rc=$?
assert_rc 2 "$rc" "in-repo worktree cwd exits 2"
assert_eq launch_seat_worktree_in_repo "$out" "in-repo worktree cwd exact refusal"
assert_not_has "$out$(cat "$WORKTREE_GIT_LOG")" "worktree add" "in-repo worktree cwd never runs git worktree add"

# Census records the real failure status from fake gh/git probes.
CENSUS_BIN="$TMP/census-bin"; mkdir -p "$CENSUS_BIN"
cat >"$CENSUS_BIN/git" <<'FAKE'
#!/usr/bin/env bash
# The engine verification's three read forms reach the real git, unlogged.
if [ "${1:-}" = -C ] && [ "${2:-}" = "${POOL_TEST_ENGINE_REPO:-}" ]; then
  case "${3:-} ${4:-}" in
    "rev-parse --show-toplevel"|"cat-file blob"|"cat-file -t") exec "$POOL_TEST_REAL_GIT" "$@" ;;
  esac
fi
case "$*" in
  *'rev-parse --show-toplevel') exit 1 ;;
  *'remote get-url origin') printf '%s\n' git@github.com:owner/repo.git; exit 0 ;;
  *'rev-parse HEAD') exit 23 ;;
  *'status --short') exit 0 ;;
esac
exit 1
FAKE
cat >"$CENSUS_BIN/gh" <<'FAKE'
#!/usr/bin/env bash
case "${1-} ${2-}" in
  'auth status') exit 17 ;;
  'pr list') printf '[]\n'; exit 0 ;;
esac
exit 1
FAKE
chmod +x "$CENSUS_BIN/git" "$CENSUS_BIN/gh"
CENSUS="$TMP/census"
PATH="$CENSUS_BIN:$PATH" "$LAUNCH" census --cwd "$CWD_DIR" --scratch "$CENSUS"
assert_eq $'gh-auth-status.txt\t17\ngit-head.txt\t23' "$(cat "$CENSUS/gh-state/census-errors.txt")" "census preserves failing probe statuses"

# Lint remains optional; a supplied failing lint refuses before cmux.
reset_fakes
if PGREP_PROCESS_LINE="$START_LINE" "$LAUNCH" "${base_args[@]}" --scratch "$TMP/no-lint" >/dev/null; then
  pass "absent lint is allowed"
else
  fail "absent lint refused"
fi
run_refusal "failing lint" launch_seat_lint_failed "${base_args[@]}" --scratch "$TMP/bad-lint" --lint false

# Foreground watcher returns when done.txt is created. This is the legacy
# invocation with every new context flag absent; compare its complete stdout
# bytes and status so the existing contract cannot drift.
WATCH="$TMP/watch"; mkdir -p "$WATCH"; cp "$HERE/scripts/wait-reply.py" "$WATCH/wait-reply.py"
( sleep 0.2; printf 'DONE test complete\n' >"$WATCH/done.txt" ) &
writer=$!
rc=0
"$LAUNCH" watch --scratch "$WATCH" --timeout-min 1 >"$TMP/watch-legacy.out" || rc=$?
wait "$writer"
printf 'done.txt: DONE test complete\n' >"$TMP/watch-legacy.expected"
assert_rc 0 "$rc" "legacy watch returns 0"
assert_files_equal "$TMP/watch-legacy.expected" "$TMP/watch-legacy.out" "legacy watch stdout remains byte-identical"

# DE2: the launcher-owned context watcher measures fixture Claude transcripts
# through spawn_ledger.py. Each scratch is the WATCHER'S ledger/channel; the
# transcript is never written. A pre-existing done.txt bounds each poll.
make_claude_fixture() {
  local target="$1" tokens="$2"
  printf '{"type":"assistant","message":{"role":"assistant","usage":{"input_tokens":%s,"cache_read_input_tokens":0,"cache_creation_input_tokens":0}}}\n' "$tokens" >"$target"
}
SEAT_FIXTURE_ID=11111111-2222-4333-8444-555555555555
# The override transcript must be named for the seat it measures: copy a
# fixture to <fixture>.bound/<session-id>.jsonl and print that path.
bind_fixture() {
  local fixture="$1" session="${2:-$SEAT_FIXTURE_ID}" bound
  bound="$fixture.bound/$session.jsonl"
  mkdir -p "$fixture.bound"
  cp "$fixture" "$bound"
  printf '%s\n' "$bound"
}
prepare_context_watch() {
  local target="$1"
  mkdir -p "$target"
  cp "$HERE/scripts/wait-reply.py" "$target/wait-reply.py"
  printf 'DONE fixture complete\n' >"$target/done.txt"
}
watch_fixture() {
  local fixture="$1" target="$2" label="$3"
  shift 3
  CLAUDE_TRANSCRIPT_PATH="$(bind_fixture "$fixture")" "$LAUNCH" watch \
    --scratch "$target" --timeout-min 1 --poll-interval 1 \
    --session-id 11111111-2222-4333-8444-555555555555 --label "$label" "$@"
}
marker_mtime_epoch() {
  local value
  if value=$(stat -f %m "$1" 2>/dev/null); then printf '%s\n' "$value"; else stat -c %Y "$1"; fi
}

LIMIT_FIXTURE="$TMP/limit-fixture.jsonl"
make_claude_fixture "$LIMIT_FIXTURE" 300001
LIMIT_WATCH="$TMP/limit-m1"; prepare_context_watch "$LIMIT_WATCH"
out=$(watch_fixture "$LIMIT_FIXTURE" "$LIMIT_WATCH" printed-limit-m1 --model 'claude-opus-5[1m]')
assert_has "$out" $'\tSTOP-AND-HAND-OFF\tprinted-limit-m1\tpeak=300001\tlimit=300000\t' "[1m] watcher measurement prints limit=300000"
LIMIT_WATCH="$TMP/limit-standard"; prepare_context_watch "$LIMIT_WATCH"
out=$(watch_fixture "$LIMIT_FIXTURE" "$LIMIT_WATCH" printed-limit-standard --model claude-opus-5)
assert_has "$out" $'\tSTOP-AND-HAND-OFF\tprinted-limit-standard\tpeak=300001\tlimit=200000\t' "standard watcher measurement prints limit=200000"
LIMIT_WATCH="$TMP/limit-omitted"; prepare_context_watch "$LIMIT_WATCH"
rc=0
out=$(watch_fixture "$LIMIT_FIXTURE" "$LIMIT_WATCH" printed-limit-omitted 2>&1) || rc=$?
limit_seen=no
case "$out" in *$'\tSTOP-AND-HAND-OFF\tprinted-limit-omitted\tpeak=300001\tlimit=200000\t'*) limit_seen=yes ;; esac
assert_eq "0 yes" "$rc $limit_seen" "watcher measurement without --model succeeds with limit=200000"

# An override transcript named for a different seat than --session-id is refused
# by name, never measured.
MISMATCH_WATCH="$TMP/limit-mismatch"; prepare_context_watch "$MISMATCH_WATCH"
rc=0
out=$(CLAUDE_TRANSCRIPT_PATH="$LIMIT_FIXTURE" "$LAUNCH" watch \
  --scratch "$MISMATCH_WATCH" --timeout-min 1 --poll-interval 1 \
  --session-id "$SEAT_FIXTURE_ID" --label limit-mismatch 2>&1) || rc=$?
assert_rc 2 "$rc" "override transcript for another seat exits 2"
assert_has "$out" "spawn_ledger_claude_transcript_seat_id_mismatch" "override transcript for another seat names the mismatch refusal"
assert_not_has "$out" "STOP-AND-HAND-OFF" "override transcript for another seat is never measured"

WRAP_FIXTURE="$TMP/wrap-fixture.jsonl"
WRAP_WATCH="$TMP/wrap-watch"
make_claude_fixture "$WRAP_FIXTURE" 160000
prepare_context_watch "$WRAP_WATCH"
out=$(watch_fixture "$WRAP_FIXTURE" "$WRAP_WATCH" wrap-fixture)
assert_eq 1 "$(find "$WRAP_WATCH" -maxdepth 1 -type f -name WRAP | wc -l | tr -d ' ')" "WRAP fixture creates exactly one WRAP marker"
assert_eq 0 "$(find "$WRAP_WATCH" -maxdepth 1 -type f -name STOP | wc -l | tr -d ' ')" "WRAP fixture creates no STOP marker"
assert_eq WRAP "$(sed -n '1p' "$WRAP_WATCH/WRAP")" "WRAP marker starts with the literal trigger"
touch -t 200001010000 "$WRAP_WATCH/WRAP"
wrap_mtime_before=$(marker_mtime_epoch "$WRAP_WATCH/WRAP" || printf missing)
case "$wrap_mtime_before" in ''|*[!0-9]*) fail "WRAP marker mtime is an epoch" ;; *) pass "WRAP marker mtime is an epoch" ;; esac
out=$(watch_fixture "$WRAP_FIXTURE" "$WRAP_WATCH" wrap-fixture-second-poll)
wrap_mtime_after=$(marker_mtime_epoch "$WRAP_WATCH/WRAP" || printf missing)
assert_eq "$wrap_mtime_before" "$wrap_mtime_after" "WRAP second poll leaves marker mtime unchanged"

STOP_FIXTURE="$TMP/stop-fixture.jsonl"
STOP_WATCH="$TMP/stop-watch"
make_claude_fixture "$STOP_FIXTURE" 200000
prepare_context_watch "$STOP_WATCH"
out=$(watch_fixture "$STOP_FIXTURE" "$STOP_WATCH" stop-fixture)
assert_eq 1 "$(find "$STOP_WATCH" -maxdepth 1 -type f -name STOP | wc -l | tr -d ' ')" "STOP fixture creates exactly one STOP marker"
assert_eq STOP "$(sed -n '1p' "$STOP_WATCH/STOP")" "STOP marker starts with the literal trigger"
touch -t 200001010000 "$STOP_WATCH/STOP"
stop_mtime_before=$(marker_mtime_epoch "$STOP_WATCH/STOP" || printf missing)
case "$stop_mtime_before" in ''|*[!0-9]*) fail "STOP marker mtime is an epoch" ;; *) pass "STOP marker mtime is an epoch" ;; esac
out=$(watch_fixture "$STOP_FIXTURE" "$STOP_WATCH" stop-fixture-second-poll)
stop_mtime_after=$(marker_mtime_epoch "$STOP_WATCH/STOP" || printf missing)
assert_eq "$stop_mtime_before" "$stop_mtime_after" "STOP second poll leaves marker mtime unchanged"

POOL_FIXTURE="$TMP/pool-fixture.jsonl"
POOL_WATCH="$TMP/pool-watch"
make_claude_fixture "$POOL_FIXTURE" 1000
prepare_context_watch "$POOL_WATCH"
out=$(watch_fixture "$POOL_FIXTURE" "$POOL_WATCH" pool-fixture)
assert_has "$out" "POOL status: idle — no directives; board absent or empty at $POOL_WATCH/provider-pool-board.tsv" "POOL without a DE8 directive prints the idle status"
assert_eq 0 "$(find "$POOL_WATCH" -maxdepth 1 -type f -name POOL | wc -l | tr -d ' ')" "POOL without a directive creates no POOL marker"

# DF1: timeout is a normal state, not a failure, and the pool board is
# diagnosable. These rows must be able to go red; the timeout path uses a
# stub wait-reply.py so the test exercises the launcher logic, not wall time.
prepare_timeout_watch() {
  local target="$1"
  mkdir -p "$target"
  cp "$HERE/scripts/wait-reply.py" "$target/wait-reply.py"
}

# Timeout path: a context watch with no arriving file exits 4 and prints the
# label, elapsed window, and last measured context/peak to stdout.
TIMEOUT_FIXTURE="$TMP/timeout-fixture.jsonl"
TIMEOUT_WATCH="$TMP/timeout-watch"
make_claude_fixture "$TIMEOUT_FIXTURE" 1000
prepare_timeout_watch "$TIMEOUT_WATCH"
printf '%s\n' 'import sys' 'sys.exit(1)' >"$TIMEOUT_WATCH/wait-reply.py"
rc=0
out=$(CLAUDE_TRANSCRIPT_PATH="$(bind_fixture "$TIMEOUT_FIXTURE")" "$LAUNCH" watch \
  --scratch "$TIMEOUT_WATCH" --timeout-min 1 --poll-interval 60 \
  --session-id 11111111-2222-4333-8444-555555555555 --label timeout-test 2>&1) || rc=$?
assert_rc 4 "$rc" "context watch timeout exits 4"
assert_has "$out" "timeout-test: poll window elapsed after 60 seconds" "timeout line names label and elapsed window"
assert_has "$out" "context=" "timeout line includes last measured context"
assert_has "$out" "peak=" "timeout line includes last measured peak"

# Default timeout_min is 240 minutes (4 hours) — assert the number so a silent
# revert goes red.
timeout_block=$(grep -E '^watch_command\(\) \{' -A 3 "$LAUNCH")
timeout_default=$(grep -m1 -oE 'timeout_min=[0-9]+' <<<"$timeout_block")
assert_eq "timeout_min=240" "$timeout_default" "context watch default timeout is 240 minutes"

# Absent board: the disarmed status line prints and the polling loop runs.
ABSENT_BOARD_WATCH="$TMP/absent-board-watch"
make_claude_fixture "$TMP/absent-board-fixture.jsonl" 1000
prepare_context_watch "$ABSENT_BOARD_WATCH"
rc=0
out=$(CLAUDE_TRANSCRIPT_PATH="$(bind_fixture "$TMP/absent-board-fixture.jsonl")" "$LAUNCH" watch \
  --scratch "$ABSENT_BOARD_WATCH" --timeout-min 1 --poll-interval 1 \
  --session-id 11111111-2222-4333-8444-555555555555 --label absent-board 2>&1) || rc=$?
assert_rc 0 "$rc" "absent board watch exits 0"
assert_has "$out" "POOL status: idle — no directives; board absent or empty at $ABSENT_BOARD_WATCH/provider-pool-board.tsv" "absent board prints idle status"
assert_has "$out" "context=" "absent board enters the polling loop"

# Empty board file: same behaviour as absent.
EMPTY_BOARD_WATCH="$TMP/empty-board-watch"
make_claude_fixture "$TMP/empty-board-fixture.jsonl" 1000
prepare_context_watch "$EMPTY_BOARD_WATCH"
: >"$EMPTY_BOARD_WATCH/provider-pool-board.tsv"
rc=0
out=$(CLAUDE_TRANSCRIPT_PATH="$(bind_fixture "$TMP/empty-board-fixture.jsonl")" "$LAUNCH" watch \
  --scratch "$EMPTY_BOARD_WATCH" --timeout-min 1 --poll-interval 1 \
  --session-id 11111111-2222-4333-8444-555555555555 --label empty-board 2>&1) || rc=$?
assert_rc 0 "$rc" "empty board watch exits 0"
assert_has "$out" "POOL status: idle — no directives; board absent or empty at $EMPTY_BOARD_WATCH/provider-pool-board.tsv" "empty board prints idle status"
assert_has "$out" "context=" "empty board enters the polling loop"

# Non-empty board file: refuses with an actionable message.
NONEMPTY_BOARD_WATCH="$TMP/nonempty-board-watch"
make_claude_fixture "$TMP/nonempty-board-fixture.jsonl" 1000
prepare_context_watch "$NONEMPTY_BOARD_WATCH"
printf 'directive-id\tprovider\tmodel\n' >"$NONEMPTY_BOARD_WATCH/provider-pool-board.tsv"
rc=0
out=$(CLAUDE_TRANSCRIPT_PATH="$(bind_fixture "$TMP/nonempty-board-fixture.jsonl")" "$LAUNCH" watch \
  --scratch "$NONEMPTY_BOARD_WATCH" --timeout-min 1 --poll-interval 1 \
  --session-id 11111111-2222-4333-8444-555555555555 --label nonempty-board 2>&1) || rc=$?
assert_rc 2 "$rc" "non-empty board exits 2"
assert_has "$out" "launch_seat_pool_directive_unsupported" "non-empty board names exact refusal"
assert_has "$out" "pool directives are not implemented" "non-empty board explains why"
assert_has "$out" "empty or absent board" "non-empty board states the supported state"
assert_not_has "$out" "context=" "non-empty board does not enter the polling loop"

# LAUNCH_SEAT_STOP_TOKENS / LAUNCH_SEAT_DRAIN_TOKENS: empty means default (the
# LAUNCH_SEAT_SOT_REPOS convention); any non-empty value must be a positive
# integer; the derived WRAP = STOP − 2×DRAIN must stay positive and a failure
# there is reported as wrap, not blamed on drain. Each refusal is asserted on
# its exact string and on writing no marker.
ENV_FIXTURE="$TMP/env-fixture.jsonl"
make_claude_fixture "$ENV_FIXTURE" 200000
env_watch() {
  local assignment="$1" fixture="$2" target="$3" label="$4"
  env "$assignment" CLAUDE_TRANSCRIPT_PATH="$(bind_fixture "$fixture")" "$LAUNCH" watch \
    --scratch "$target" --timeout-min 1 --poll-interval 1 \
    --session-id 11111111-2222-4333-8444-555555555555 --label "$label"
}
marker_count() { find "$1" -maxdepth 1 -type f \( -name STOP -o -name WRAP \) | wc -l | tr -d ' '; }
for env_var in LAUNCH_SEAT_STOP_TOKENS LAUNCH_SEAT_DRAIN_TOKENS; do
  env_reason="launch_seat_$(printf '%s' "${env_var#LAUNCH_SEAT_}" | tr '[:upper:]' '[:lower:]')_invalid"
  for bad_value in abc -1 0; do
    ENV_WATCH="$TMP/env-$env_var-$bad_value"; prepare_context_watch "$ENV_WATCH"; rc=0
    out=$(env_watch "$env_var=$bad_value" "$ENV_FIXTURE" "$ENV_WATCH" env-bad 2>&1) || rc=$?
    assert_rc 2 "$rc" "$env_var=$bad_value exits 2"
    assert_eq "$env_reason" "$out" "$env_var=$bad_value names exact refusal"
    assert_eq 0 "$(marker_count "$ENV_WATCH")" "$env_var=$bad_value writes no marker"
  done
  ENV_WATCH="$TMP/env-$env_var-empty"; prepare_context_watch "$ENV_WATCH"; rc=0
  out=$(env_watch "$env_var=" "$ENV_FIXTURE" "$ENV_WATCH" env-empty 2>&1) || rc=$?
  assert_rc 0 "$rc" "$env_var empty exits 0"
  assert_eq 1 "$(find "$ENV_WATCH" -maxdepth 1 -type f -name STOP | wc -l | tr -d ' ')" "$env_var empty means default: STOP fires at the 200000 default"
done
# A valid STOP override moves the threshold: 170000 tokens is WRAP territory
# under the default but STOP under LAUNCH_SEAT_STOP_TOKENS=150000.
ENV_STOP_FIXTURE="$TMP/env-stop-fixture.jsonl"; make_claude_fixture "$ENV_STOP_FIXTURE" 170000
ENV_WATCH="$TMP/env-stop-valid"; prepare_context_watch "$ENV_WATCH"; rc=0
out=$(env_watch LAUNCH_SEAT_STOP_TOKENS=150000 "$ENV_STOP_FIXTURE" "$ENV_WATCH" env-stop-valid 2>&1) || rc=$?
assert_rc 0 "$rc" "LAUNCH_SEAT_STOP_TOKENS=150000 exits 0"
assert_eq 1 "$(find "$ENV_WATCH" -maxdepth 1 -type f -name STOP | wc -l | tr -d ' ')" "LAUNCH_SEAT_STOP_TOKENS=150000 fires STOP at 170000"
# A valid DRAIN override moves WRAP: 185000 tokens fires WRAP under the default
# (200000 − 2×25000 = 150000) but not under LAUNCH_SEAT_DRAIN_TOKENS=5000 (190000).
ENV_DRAIN_FIXTURE="$TMP/env-drain-fixture.jsonl"; make_claude_fixture "$ENV_DRAIN_FIXTURE" 185000
ENV_WATCH="$TMP/env-drain-control"; prepare_context_watch "$ENV_WATCH"; rc=0
out=$(env_watch LAUNCH_SEAT_DRAIN_TOKENS= "$ENV_DRAIN_FIXTURE" "$ENV_WATCH" env-drain-control 2>&1) || rc=$?
assert_eq 1 "$(find "$ENV_WATCH" -maxdepth 1 -type f -name WRAP | wc -l | tr -d ' ')" "default drain fires WRAP at 185000 (control)"
ENV_WATCH="$TMP/env-drain-valid"; prepare_context_watch "$ENV_WATCH"; rc=0
out=$(env_watch LAUNCH_SEAT_DRAIN_TOKENS=5000 "$ENV_DRAIN_FIXTURE" "$ENV_WATCH" env-drain-valid 2>&1) || rc=$?
assert_rc 0 "$rc" "LAUNCH_SEAT_DRAIN_TOKENS=5000 exits 0"
assert_eq 0 "$(marker_count "$ENV_WATCH")" "LAUNCH_SEAT_DRAIN_TOKENS=5000 moves WRAP past 185000"
# A derived WRAP failure names wrap, not drain: STOP=20000 with the default
# drain (25000) gives 20000 − 50000 < 0.
ENV_WATCH="$TMP/env-wrap-derived"; prepare_context_watch "$ENV_WATCH"; rc=0
out=$(env_watch LAUNCH_SEAT_STOP_TOKENS=20000 "$ENV_FIXTURE" "$ENV_WATCH" env-wrap 2>&1) || rc=$?
assert_rc 2 "$rc" "derived non-positive WRAP exits 2"
assert_eq launch_seat_wrap_tokens_invalid "$out" "derived non-positive WRAP names the wrap refusal"
assert_eq 0 "$(marker_count "$ENV_WATCH")" "derived non-positive WRAP writes no marker"

# DH2 r1: EXIT_MISSING at birth is retryable for a bounded grace. The
# measurement loop invokes spawn_ledger.py by path; these cases inject a
# stub via PATH so they never call the real transcript reader.
BIRTH_REAL_PYTHON3=$(command -v python3)
BIRTH_BIN="$TMP/birth-grace-bin"
BIRTH_SESSION=11111111-2222-4333-8444-555555555555
BIRTH_FIXTURE="$TMP/birth-grace-fixture.jsonl"
make_claude_fixture "$BIRTH_FIXTURE" 1000
mkdir -p "$BIRTH_BIN"
cat >"$BIRTH_BIN/spawn_ledger_stub" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
state_dir=${STUB_LEDGER_STATE:?}
mkdir -p "$state_dir"
count_file="$state_dir/count"
n=0
if [ -f "$count_file" ]; then
  n=$(cat "$count_file")
fi
n=$((n + 1))
printf '%s\n' "$n" >"$count_file"
# DH2 r5: block this one call for real wall-clock seconds before it ever
# answers, so a caller waiting on us is genuinely still in-flight past a
# short arm-wait ceiling — not a retry-count race against that ceiling.
# Unused by every r1 birth-grace case above (STUB_HANG_SECONDS unset there).
if [ "${STUB_HANG_SECONDS:-0}" -gt 0 ] && [ "$n" -eq "${STUB_HANG_AT:-1}" ]; then
  printf '%s\n' "$$" >"$state_dir/hang.pid"
  sleep "$STUB_HANG_SECONDS"
fi
fail_n=${STUB_FAIL_N:-0}
fail_rc=${STUB_FAIL_RC:-1}
always=${STUB_ALWAYS:-0}
if [ "$always" = 1 ] || [ "$n" -le "$fail_n" ] || [ "$n" -eq "${STUB_FAIL_AT:-0}" ]; then
  printf 'UNAVAILABLE\n'
  exit "$fail_rc"
fi
label=watch
session_id=11111111-2222-4333-8444-555555555555
while [ "$#" -gt 0 ]; do
  case "$1" in
    --label) label="$2"; shift 2 ;;
    --session-id|--seat-id) session_id="$2"; shift 2 ;;
    --harness|--scratch|--model) shift 2 ;;
    *) shift ;;
  esac
done
printf '2026-09-24T00:00:00Z\tlaunch\t%s\tturns=1\tcontext=1000\tpeak=1000\tbound=self\tsession=%s.jsonl\n' \
  "$label" "$session_id"
exit 0
STUB
cat >"$BIRTH_BIN/python3" <<EOF
#!/usr/bin/env bash
if [ "\$#" -ge 1 ]; then
  case "\$1" in
    */spawn_ledger.py|spawn_ledger.py)
      shift
      exec "$BIRTH_BIN/spawn_ledger_stub" "\$@"
      ;;
    */wait-reply.py)
      if [ "\${STUB_WAIT_ONCE:-0}" = 1 ]; then
        if [ ! -e "\$STUB_LEDGER_STATE/waited" ]; then
          : >"\$STUB_LEDGER_STATE/waited"
          exit 1
        fi
        printf 'done.txt\\n'
        exit 0
      fi
      ;;
  esac
fi
exec "$BIRTH_REAL_PYTHON3" "\$@"
EOF
cat >"$BIRTH_BIN/sleep" <<'STUB'
#!/usr/bin/env bash
if [ "${STUB_FAKE_SLEEP:-0}" = 1 ]; then
  printf '%s\n' "$1" >>"$STUB_LEDGER_STATE/sleeps"
else
  exec /bin/sleep "$@"
fi
STUB
chmod +x "$BIRTH_BIN/spawn_ledger_stub" "$BIRTH_BIN/python3" "$BIRTH_BIN/sleep"

birth_watch() {
  local target="$1" label="$2"
  shift 2
  CLAUDE_TRANSCRIPT_PATH="$(bind_fixture "$BIRTH_FIXTURE")" PATH="$BIRTH_BIN:$PATH" \
    "$LAUNCH" watch \
      --scratch "$target" --timeout-min 1 --poll-interval 1 \
      --session-id "$BIRTH_SESSION" --label "$label" \
      --ready-file "$target/watcher.ready" "$@"
}

# 1. Birth race recovers.
BIRTH_RECOVER="$TMP/birth-recover"
prepare_context_watch "$BIRTH_RECOVER"
mkdir -p "$TMP/birth-recover-state"
rc=0
out=$(STUB_LEDGER_STATE="$TMP/birth-recover-state" STUB_FAIL_N=2 STUB_FAIL_RC=1 \
  LAUNCH_SEAT_BIRTH_GRACE_SECONDS=9 birth_watch "$BIRTH_RECOVER" birth-recover 2>&1) || rc=$?
assert_rc 0 "$rc" "birth race recovers"
assert_not_has "$out" launch_seat_context_unavailable "birth race recovers without context_unavailable"
retry_lines=$(printf '%s\n' "$out" | awk '/retrying \(elapsed / { n++ } END { print n + 0 }')
assert_eq 2 "$retry_lines" "birth race retries once per missing measurement"
assert_has "$(cat "$BIRTH_RECOVER/watcher.ready")" $'\t'"$BIRTH_SESSION"$'\t' "birth race writes the ready record"
assert_eq "$BIRTH_RECOVER" "$(awk -F '\t' 'NR == 1 { print $3 }' "$BIRTH_RECOVER/watcher.ready")" "birth race ready record names the watch scratch"
assert_eq 0 "$(awk -F '\t' '$2 == "watch" { count++ } END { print count + 0 }' "$BIRTH_RECOVER/seat-lifecycle.tsv")" \
  "birth race ready-file path does not also write a lifecycle watch row"

# 2. Grace exhausts.
BIRTH_EXHAUST="$TMP/birth-exhaust"
prepare_context_watch "$BIRTH_EXHAUST"
mkdir -p "$TMP/birth-exhaust-state"
rc=0
birth_exhaust_start=$(date +%s)
out=$(STUB_LEDGER_STATE="$TMP/birth-exhaust-state" STUB_ALWAYS=1 STUB_FAIL_RC=1 \
  LAUNCH_SEAT_BIRTH_GRACE_SECONDS=1 birth_watch "$BIRTH_EXHAUST" birth-exhaust 2>&1) || rc=$?
birth_exhaust_elapsed=$(( $(date +%s) - birth_exhaust_start ))
assert_rc 2 "$rc" "grace exhausts exits 2"
assert_has "$out" launch_seat_context_unavailable "grace exhausts names context_unavailable"
assert_has "$out" "retrying (elapsed " "grace exhausts retries before refusing"
assert_has "$out" "/ grace 1s)" "grace exhausts names the bound"
assert_eq 1 "$(printf '%s\n' "$out" | awk '/retrying \(elapsed / { n++ } END { print n + 0 }')" \
  "grace exhaustion logs only the in-bound retry"
if [ "$birth_exhaust_elapsed" -ge 1 ]; then
  pass "grace exhausts only after the bound"
else
  fail "grace exhausts only after the bound (elapsed ${birth_exhaust_elapsed}s)"
fi
if [ ! -e "$BIRTH_EXHAUST/watcher.ready" ]; then
  pass "grace exhausts writes no ready record"
else
  fail "grace exhausts wrote a ready record"
fi

# 3. EXIT_REFUSED is still immediately fatal.
BIRTH_REFUSED="$TMP/birth-refused"
prepare_context_watch "$BIRTH_REFUSED"
mkdir -p "$TMP/birth-refused-state"
rc=0
out=$(STUB_LEDGER_STATE="$TMP/birth-refused-state" STUB_FAIL_N=1 STUB_FAIL_RC=2 \
  LAUNCH_SEAT_BIRTH_GRACE_SECONDS=9 birth_watch "$BIRTH_REFUSED" birth-refused 2>&1) || rc=$?
assert_rc 2 "$rc" "EXIT_REFUSED is immediately fatal"
assert_has "$out" launch_seat_context_unavailable "EXIT_REFUSED names context_unavailable"
assert_not_has "$out" "retrying (elapsed " "EXIT_REFUSED emits no retry line"
if [ ! -e "$BIRTH_REFUSED/watcher.ready" ]; then
  pass "EXIT_REFUSED writes no ready record"
else
  fail "EXIT_REFUSED wrote a ready record"
fi

# 4. Override validation.
BIRTH_BAD="$TMP/birth-grace-bad"
prepare_context_watch "$BIRTH_BAD"
rc=0
out=$(LAUNCH_SEAT_BIRTH_GRACE_SECONDS=abc CLAUDE_TRANSCRIPT_PATH="$(bind_fixture "$BIRTH_FIXTURE")" \
  "$LAUNCH" watch --scratch "$BIRTH_BAD" --timeout-min 1 --poll-interval 1 \
  --session-id "$BIRTH_SESSION" --label birth-bad 2>&1) || rc=$?
assert_rc 2 "$rc" "non-integer LAUNCH_SEAT_BIRTH_GRACE_SECONDS exits 2"
assert_eq launch_seat_birth_grace_seconds_invalid "$out" "non-integer LAUNCH_SEAT_BIRTH_GRACE_SECONDS names exact refusal"

BIRTH_ZERO="$TMP/birth-grace-zero"
prepare_context_watch "$BIRTH_ZERO"
rc=0
out=$(LAUNCH_SEAT_BIRTH_GRACE_SECONDS=0 CLAUDE_TRANSCRIPT_PATH="$(bind_fixture "$BIRTH_FIXTURE")" \
  "$LAUNCH" watch --scratch "$BIRTH_ZERO" --timeout-min 1 --poll-interval 1 \
  --session-id "$BIRTH_SESSION" --label birth-zero 2>&1) || rc=$?
assert_rc 2 "$rc" "LAUNCH_SEAT_BIRTH_GRACE_SECONDS=0 exits 2"
assert_eq launch_seat_birth_grace_seconds_invalid "$out" "LAUNCH_SEAT_BIRTH_GRACE_SECONDS=0 names exact refusal"

BIRTH_EMPTY="$TMP/birth-grace-empty"
prepare_context_watch "$BIRTH_EMPTY"
mkdir -p "$TMP/birth-empty-state"
rc=0
out=$(STUB_LEDGER_STATE="$TMP/birth-empty-state" STUB_FAIL_N=1 STUB_FAIL_RC=1 \
  env LAUNCH_SEAT_BIRTH_GRACE_SECONDS= PATH="$BIRTH_BIN:$PATH" \
  CLAUDE_TRANSCRIPT_PATH="$(bind_fixture "$BIRTH_FIXTURE")" "$LAUNCH" watch \
  --scratch "$BIRTH_EMPTY" --timeout-min 1 --poll-interval 1 \
  --session-id "$BIRTH_SESSION" --label birth-empty \
  --ready-file "$BIRTH_EMPTY/watcher.ready" 2>&1) || rc=$?
assert_rc 0 "$rc" "empty LAUNCH_SEAT_BIRTH_GRACE_SECONDS falls back to the default"
assert_has "$out" "/ grace 90s)" "empty LAUNCH_SEAT_BIRTH_GRACE_SECONDS uses the 90s default"
assert_not_has "$out" launch_seat_context_unavailable "empty grace default recovers"
assert_has "$(cat "$BIRTH_EMPTY/watcher.ready")" $'\t'"$BIRTH_SESSION"$'\t' "empty grace default writes the ready record"

# A successful measurement ends birth. A later EXIT_MISSING must be fatal.
BIRTH_LATER="$TMP/birth-later"
prepare_context_watch "$BIRTH_LATER"
mkdir -p "$TMP/birth-later-state"
rc=0
out=$(STUB_LEDGER_STATE="$TMP/birth-later-state" STUB_FAIL_AT=2 STUB_WAIT_ONCE=1 \
  LAUNCH_SEAT_BIRTH_GRACE_SECONDS=9 birth_watch "$BIRTH_LATER" birth-later 2>&1) || rc=$?
assert_rc 2 "$rc" "later EXIT_MISSING is immediately fatal"
assert_has "$out" launch_seat_context_unavailable "later EXIT_MISSING names context_unavailable"
assert_not_has "$out" "retrying (elapsed " "later EXIT_MISSING never enters birth grace"
assert_eq 2 "$(cat "$TMP/birth-later-state/count")" "later EXIT_MISSING stops on its own measurement"

# Record the requested sleep, without waiting, to check the two distinct
# clamps. The DEBUG hook makes the otherwise minute-aligned remaining budget
# smaller than the three-second birth chunk for this boundary case.
BIRTH_CLAMP="$TMP/birth-clamp"
prepare_context_watch "$BIRTH_CLAMP"
mkdir -p "$TMP/birth-clamp-state"
rc=0
out=$(STUB_LEDGER_STATE="$TMP/birth-clamp-state" STUB_ALWAYS=1 STUB_FAKE_SLEEP=1 \
  LAUNCH_SEAT_BIRTH_GRACE_SECONDS=1 birth_watch "$BIRTH_CLAMP" birth-clamp 2>&1) || rc=$?
assert_eq 1 "$(cat "$TMP/birth-clamp-state/sleeps")" "birth sleep is clamped to grace remaining"

BIRTH_REMAINING="$TMP/birth-remaining"
prepare_context_watch "$BIRTH_REMAINING"
mkdir -p "$TMP/birth-remaining-state"
cat >"$TMP/birth-remaining-env" <<'STUB'
set -T
trap 'if [ "${STUB_FORCE_REMAINING:-0}" = 1 ] && [ "$BASH_COMMAND" = "chunk=\$birth_grace_sleep" ]; then remaining=2; fi' DEBUG
STUB
rc=0
out=$(BASH_ENV="$TMP/birth-remaining-env" STUB_FORCE_REMAINING=1 \
  STUB_LEDGER_STATE="$TMP/birth-remaining-state" STUB_ALWAYS=1 STUB_FAKE_SLEEP=1 \
  LAUNCH_SEAT_BIRTH_GRACE_SECONDS=9 birth_watch "$BIRTH_REMAINING" birth-remaining 2>&1) || rc=$?
assert_eq 2 "$(cat "$TMP/birth-remaining-state/sleeps")" "birth sleep is clamped to watch remaining"


# Model-aware STOP and DRAIN defaults: a standard Claude model keeps 200000 with
# DRAIN 25000 (WRAP 150000); a model pinned with the [1m] suffix gets 300000 with
# DRAIN 30000 (WRAP 240000). The env overrides beat the model defaults; a
# malformed --model refuses.
model_watch() {
  local model="$1" fixture="$2" target="$3" label="$4"
  CLAUDE_TRANSCRIPT_PATH="$(bind_fixture "$fixture")" "$LAUNCH" watch \
    --scratch "$target" --timeout-min 1 --poll-interval 1 \
    --session-id 11111111-2222-4333-8444-555555555555 --label "$label" --model "$model"
}
M1_STOP_FIXTURE="$TMP/m1-stop-fixture.jsonl"; make_claude_fixture "$M1_STOP_FIXTURE" 300000
M1_WRAP_FIXTURE="$TMP/m1-wrap-fixture.jsonl"; make_claude_fixture "$M1_WRAP_FIXTURE" 240000
M1_LOW_FIXTURE="$TMP/m1-low-fixture.jsonl"; make_claude_fixture "$M1_LOW_FIXTURE" 200000
M1_MID_FIXTURE="$TMP/m1-mid-fixture.jsonl"; make_claude_fixture "$M1_MID_FIXTURE" 239999
M_WATCH="$TMP/m1-stop"; prepare_context_watch "$M_WATCH"; rc=0
out=$(model_watch 'claude-fable-5-1[1m]' "$M1_STOP_FIXTURE" "$M_WATCH" m1-stop 2>&1) || rc=$?
assert_rc 0 "$rc" "[1m] model watch exits 0"
assert_eq 1 "$(find "$M_WATCH" -maxdepth 1 -type f -name STOP | wc -l | tr -d ' ')" "[1m] model fires STOP at 300000"
M_WATCH="$TMP/m1-wrap"; prepare_context_watch "$M_WATCH"; rc=0
out=$(model_watch 'claude-fable-5-1[1m]' "$M1_WRAP_FIXTURE" "$M_WATCH" m1-wrap 2>&1) || rc=$?
assert_eq 1 "$(find "$M_WATCH" -maxdepth 1 -type f -name WRAP | wc -l | tr -d ' ')" "[1m] model fires WRAP at 240000"
assert_eq 0 "$(find "$M_WATCH" -maxdepth 1 -type f -name STOP | wc -l | tr -d ' ')" "[1m] model does not STOP at 240000"
M_WATCH="$TMP/m1-mid"; prepare_context_watch "$M_WATCH"; rc=0
out=$(model_watch 'claude-fable-5-1[1m]' "$M1_MID_FIXTURE" "$M_WATCH" m1-mid 2>&1) || rc=$?
assert_eq 0 "$(marker_count "$M_WATCH")" "[1m] model writes no marker at 239999"
M_WATCH="$TMP/m1-low"; prepare_context_watch "$M_WATCH"; rc=0
out=$(model_watch 'claude-fable-5-1[1m]' "$M1_LOW_FIXTURE" "$M_WATCH" m1-low 2>&1) || rc=$?
assert_eq 0 "$(marker_count "$M_WATCH")" "[1m] model writes no marker at 200000 (the standard STOP)"
M_WATCH="$TMP/std-stop"; prepare_context_watch "$M_WATCH"; rc=0
out=$(model_watch claude-opus-5 "$M1_LOW_FIXTURE" "$M_WATCH" std-stop 2>&1) || rc=$?
assert_rc 0 "$rc" "standard model watch exits 0"
assert_eq 1 "$(find "$M_WATCH" -maxdepth 1 -type f -name STOP | wc -l | tr -d ' ')" "standard model fires STOP at 200000"
STD_WRAP_FIXTURE="$TMP/std-wrap-fixture.jsonl"; make_claude_fixture "$STD_WRAP_FIXTURE" 150000
STD_MID_FIXTURE="$TMP/std-mid-fixture.jsonl"; make_claude_fixture "$STD_MID_FIXTURE" 149999
M_WATCH="$TMP/std-wrap"; prepare_context_watch "$M_WATCH"; rc=0
out=$(model_watch claude-opus-5 "$STD_WRAP_FIXTURE" "$M_WATCH" std-wrap 2>&1) || rc=$?
assert_eq 1 "$(find "$M_WATCH" -maxdepth 1 -type f -name WRAP | wc -l | tr -d ' ')" "standard model fires WRAP at exactly 150000 (the boundary)"
assert_eq 0 "$(find "$M_WATCH" -maxdepth 1 -type f -name STOP | wc -l | tr -d ' ')" "standard model does not STOP at 150000"
M_WATCH="$TMP/std-mid"; prepare_context_watch "$M_WATCH"; rc=0
out=$(model_watch claude-opus-5 "$STD_MID_FIXTURE" "$M_WATCH" std-mid 2>&1) || rc=$?
assert_eq 0 "$(marker_count "$M_WATCH")" "standard model writes no marker at 149999 (just under the 150k WRAP)"
M_WATCH="$TMP/m1-drain-override"; prepare_context_watch "$M_WATCH"; rc=0
out=$(LAUNCH_SEAT_DRAIN_TOKENS=15000 model_watch 'claude-fable-5-1[1m]' "$M1_WRAP_FIXTURE" "$M_WATCH" m1-drain-override 2>&1) || rc=$?
assert_eq 0 "$(marker_count "$M_WATCH")" "LAUNCH_SEAT_DRAIN_TOKENS=15000 overrides the [1m] drain default (WRAP 270000, no marker at 240000)"
M_WATCH="$TMP/m1-override"; prepare_context_watch "$M_WATCH"; rc=0
out=$(LAUNCH_SEAT_STOP_TOKENS=150000 model_watch 'claude-fable-5-1[1m]' "$M1_LOW_FIXTURE" "$M_WATCH" m1-override 2>&1) || rc=$?
assert_eq 1 "$(find "$M_WATCH" -maxdepth 1 -type f -name STOP | wc -l | tr -d ' ')" "LAUNCH_SEAT_STOP_TOKENS=150000 overrides the [1m] default"
for bad_model in 'claude-fable-5-1[2m]' 'gpt-5' '[1m]' 'claude-INVALID'; do
  M_WATCH="$TMP/m-bad-${bad_model//[^a-z0-9]/_}"; prepare_context_watch "$M_WATCH"; rc=0
  out=$(model_watch "$bad_model" "$M1_LOW_FIXTURE" "$M_WATCH" m-bad 2>&1) || rc=$?
  assert_rc 2 "$rc" "watch --model $bad_model exits 2"
  assert_eq launch_seat_model_unpinned "$out" "watch --model $bad_model names exact refusal"
  assert_eq 0 "$(marker_count "$M_WATCH")" "watch --model $bad_model writes no marker"
done

# DG2: the public OMP watch form takes the seat-card session UUID. The fixture
# lives under a different cwd so only UUID resolution can reach it from this
# shell; forwarding the UUID as a --session path makes these assertions red.
OMP_CATALOG_EXTENDED="$HERE/tests/fixtures/spawn_ledger/omp_models_extended.json"
OMP_CATALOG_STANDARD="$HERE/tests/fixtures/spawn_ledger/omp_models_standard.json"
OMP_WATCH_SESSION_ID=aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee
OMP_WATCH_SESSION_BASENAME=2026-09-22T00-00-00-000Z_${OMP_WATCH_SESSION_ID}.jsonl
make_omp_watch_session() {
  local home="$1" tokens="$2"
  local session="$home/.omp/agent/sessions/-fixture/$OMP_WATCH_SESSION_BASENAME"
  mkdir -p "$(dirname "$session")"
  printf '%s\n' \
    "{\"type\":\"session\",\"version\":3,\"id\":\"$OMP_WATCH_SESSION_ID\",\"timestamp\":\"2026-09-22T00:00:00Z\",\"cwd\":\"/tmp/not-this-seat\",\"title\":\"REDACTED\"}" \
    "{\"type\":\"message\",\"id\":\"a1\",\"timestamp\":\"2026-09-22T00:01:00Z\",\"message\":{\"role\":\"assistant\",\"content\":[],\"contextSnapshot\":{\"promptTokens\":$tokens}}}" \
    >"$session"
  printf '%s\n' "$OMP_WATCH_SESSION_ID"
}
omp_watch() {
  local catalog="$1" model="$2" tokens="$3" target="$4" label="$5" home session_id
  home="$TMP/omp-home-$label"
  session_id=$(make_omp_watch_session "$home" "$tokens")
  HOME="$home" LAUNCH_SEAT_OMP_CATALOG="$catalog" "$LAUNCH" watch \
    --harness omp --scratch "$target" --timeout-min 1 --poll-interval 1 \
    --session-id "$session_id" --label "$label" --model "$model"
}

OMP_WATCH="$TMP/omp-extended-stop"; prepare_context_watch "$OMP_WATCH"; rc=0
out=$(omp_watch "$OMP_CATALOG_EXTENDED" openai-codex/gpt-5.6-sol 300000 "$OMP_WATCH" omp-extended-stop 2>&1) || rc=$?
assert_rc 0 "$rc" "OMP extended catalog watch exits 0"
assert_has "$(cat "$OMP_WATCH/STOP" 2>/dev/null || true)" "stop=300000" "OMP extended catalog STOP is capped at 300000"
assert_has "$out" $'\tlaunch\tomp-extended-stop\tturns=1\tcontext=300000\tpeak=300000\tbound=match\tsession='"$OMP_WATCH_SESSION_BASENAME" "OMP UUID watch prints the fixture measurement"
assert_eq 1 "$(find "$OMP_WATCH" -maxdepth 1 -type f -name WRAP | wc -l | tr -d ' ')" "OMP extended catalog also fires WRAP by 300000"

OMP_WATCH="$TMP/omp-extended-wrap"; prepare_context_watch "$OMP_WATCH"; rc=0
out=$(omp_watch "$OMP_CATALOG_EXTENDED" openai-codex/gpt-5.6-sol 240000 "$OMP_WATCH" omp-extended-wrap 2>&1) || rc=$?
assert_eq 1 "$(find "$OMP_WATCH" -maxdepth 1 -type f -name WRAP | wc -l | tr -d ' ')" "OMP extended catalog WRAP fires at 240000"
assert_eq 0 "$(find "$OMP_WATCH" -maxdepth 1 -type f -name STOP | wc -l | tr -d ' ')" "OMP extended catalog does not STOP at WRAP 240000"

OMP_WATCH="$TMP/omp-standard-stop"; prepare_context_watch "$OMP_WATCH"; rc=0
out=$(omp_watch "$OMP_CATALOG_STANDARD" openai-codex/gpt-5.6-sol 272000 "$OMP_WATCH" omp-standard-stop 2>&1) || rc=$?
assert_rc 0 "$rc" "OMP standard catalog watch exits 0"
assert_has "$(cat "$OMP_WATCH/STOP" 2>/dev/null || true)" "stop=272000" "OMP standard catalog STOP uses 272000"

OMP_WATCH="$TMP/omp-standard-wrap"; prepare_context_watch "$OMP_WATCH"; rc=0
out=$(omp_watch "$OMP_CATALOG_STANDARD" openai-codex/gpt-5.6-sol 222000 "$OMP_WATCH" omp-standard-wrap 2>&1) || rc=$?
assert_eq 1 "$(find "$OMP_WATCH" -maxdepth 1 -type f -name WRAP | wc -l | tr -d ' ')" "OMP standard catalog WRAP fires at 222000"
assert_eq 0 "$(find "$OMP_WATCH" -maxdepth 1 -type f -name STOP | wc -l | tr -d ' ')" "OMP standard catalog does not STOP at WRAP 222000"

OMP_WATCH="$TMP/omp-agreement"; prepare_context_watch "$OMP_WATCH"; rc=0
out=$(omp_watch "$OMP_CATALOG_EXTENDED" openai-codex/gpt-5.6-sol 300001 "$OMP_WATCH" omp-agreement 2>&1) || rc=$?
printed_limit=$(printf '%s\n' "$out" | awk -F '\t' '$2 == "STOP-AND-HAND-OFF" { for (i = 1; i <= NF; i++) if ($i ~ /^limit=/) { sub(/^limit=/, "", $i); print $i; exit } }')
file_limit=$(sed -n 's/.* stop=\([0-9][0-9]*\)$/\1/p' "$OMP_WATCH/STOP" 2>/dev/null || true)
assert_eq "300000 300000" "$file_limit $printed_limit" "OMP file rail and printed limit agree for the same model"

for unknown_model in xai-oauth/grok-4.7 openai-codex/not-in-catalog; do
  OMP_WATCH="$TMP/omp-unknown-${unknown_model//[^a-z0-9]/_}"; prepare_context_watch "$OMP_WATCH"; rc=0
  out=$(omp_watch "$OMP_CATALOG_EXTENDED" "$unknown_model" 1000 "$OMP_WATCH" omp-unknown 2>&1) || rc=$?
  assert_rc 2 "$rc" "OMP $unknown_model unknown window exits 2"
  assert_eq launch_seat_model_window_unknown "$out" "OMP $unknown_model names the window refusal"
done

for wrong_model in claude-opus-5 provider/model; do
  OMP_WATCH="$TMP/omp-wrong-${wrong_model//[^a-z0-9]/_}"; prepare_context_watch "$OMP_WATCH"; rc=0
  out=$(omp_watch "$OMP_CATALOG_EXTENDED" "$wrong_model" 1000 "$OMP_WATCH" omp-wrong 2>&1) || rc=$?
  assert_rc 2 "$rc" "OMP $wrong_model guard exits 2"
  assert_eq launch_seat_model_unpinned "$out" "OMP $wrong_model names the model refusal"
done

OMP_WATCH="$TMP/claude-provider-model"; prepare_context_watch "$OMP_WATCH"; rc=0
out=$(LAUNCH_SEAT_OMP_CATALOG="$OMP_CATALOG_EXTENDED" CLAUDE_TRANSCRIPT_PATH="$(bind_fixture "$M1_LOW_FIXTURE")" "$LAUNCH" watch \
  --harness claude --scratch "$OMP_WATCH" --timeout-min 1 --poll-interval 1 \
  --session-id 11111111-2222-4333-8444-555555555555 --label claude-provider \
  --model openai-codex/gpt-5.6-sol 2>&1) || rc=$?
assert_rc 2 "$rc" "Claude provider/model guard exits 2"
assert_eq launch_seat_model_unpinned "$out" "Claude provider/model names the model refusal"

OMP_WATCH="$TMP/invalid-watch-harness"; prepare_context_watch "$OMP_WATCH"; rc=0
out=$(LAUNCH_SEAT_OMP_CATALOG="$OMP_CATALOG_EXTENDED" "$LAUNCH" watch \
  --harness invalid --scratch "$OMP_WATCH" --timeout-min 1 --poll-interval 1 \
  --session-id fixture --label invalid-harness --model openai-codex/gpt-5.6-sol 2>&1) || rc=$?
assert_rc 2 "$rc" "invalid watch harness exits 2"
assert_eq launch_seat_harness_invalid "$out" "invalid watch harness names exact refusal"

# CX5 / NY-145: a --cwd at a SoT-bearing repo's shared primary clone is
# refused; --worktree, a linked worktree, or a non-SoT-bearing repo is
# untouched; --allow-shared-clone --reason overrides and logs to the ledger.
# Real throwaway git repos under $TMP (never a real clone) per the brief.
TMP_REAL=$(cd "$TMP" && pwd -P)
SOT_ROOT="$TMP_REAL/sot-fixtures"; mkdir -p "$SOT_ROOT"
PRIMARY_FOUNDRY="$SOT_ROOT/foundry"
git init -q "$PRIMARY_FOUNDRY"
LINKED_FOUNDRY_WT="$TMP_REAL/foundry-linked-worktree"
git -C "$PRIMARY_FOUNDRY" worktree add -q -b linked-wt "$LINKED_FOUNDRY_WT"
NON_SOT_PRIMARY="$SOT_ROOT/some-other-repo"
git init -q "$NON_SOT_PRIMARY"

# Seam 1: primary clone of the default SoT-bearing repo ("foundry") refuses,
# names the stable token and the --worktree fix, and makes zero cmux calls.
reset_fakes; rc=0
out=$(PGREP_PROCESS_LINE="omp --cwd $PRIMARY_FOUNDRY --model p/m --thinking high" "$LAUNCH" --kind CHART --harness omp --model p/m --thinking high --cwd "$PRIMARY_FOUNDRY" --brief "$BRIEF" --scratch "$TMP/shared-refused" --name x --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census 2>&1) || rc=$?
assert_rc 2 "$rc" "shared primary foundry clone exits 2"
assert_has "$out" "launch_seat_shared_clone_refused" "shared primary foundry clone names the stable token"
assert_has "$out" "--worktree $PRIMARY_FOUNDRY:<branch-dir>" "shared primary foundry clone names the --worktree fix"
if [ ! -s "$CMUX_LOG" ]; then pass "shared primary clone refusal makes zero cmux calls"; else fail "shared primary clone refusal called cmux"; fi
if [ ! -e "$TMP/shared-refused" ]; then pass "shared primary clone refusal creates no scratch layout"; else fail "shared primary clone refusal created scratch layout"; fi

# Seam 2: --allow-shared-clone --reason overrides the refusal, proceeds, and
# the exact reason lands in the launch-ledger.tsv row.
reset_fakes
OVERRIDE_SCRATCH="$TMP/shared-override"
FOUNDRY_START_LINE="omp --cwd $PRIMARY_FOUNDRY --model p/m --thinking high"
out=$(PGREP_READY_ON=1 PGREP_PROCESS_LINE="$FOUNDRY_START_LINE" "$LAUNCH" --kind CHART --harness omp --model p/m --thinking high --cwd "$PRIMARY_FOUNDRY" --brief "$BRIEF" --scratch "$OVERRIDE_SCRATCH" --name x --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --no-watch --allow-shared-clone --reason "director sitting, single-writer briefly")
assert_eq "$FOUNDRY_START_LINE"$'\n'"LAUNCHED workspace:42 pid=4242 scratch=$OVERRIDE_SCRATCH model=p/m thinking=high" "$out" "override proceeds to a normal launch"
expected_override_ledger="$FIXED_DATE"$'\t'"CHART"$'\t'"omp"$'\t'"p/m"$'\t'"high"$'\t'"$PRIMARY_FOUNDRY"$'\t'"$BRIEF"$'\t'"workspace:42"$'\t'"4242"$'\t'"launched"$'\t'"director sitting, single-writer briefly"$'\t'"-"
assert_eq "$expected_override_ledger" "$(cat "$OVERRIDE_SCRATCH/launch-ledger.tsv")" "override reason lands in the launch ledger exact row"

# Seam 3a: a --cwd that is already a linked worktree of a SoT-bearing repo
# is untouched (never refused), even though it shares the repo.
reset_fakes
LINKED_START_LINE="omp --cwd $LINKED_FOUNDRY_WT --model p/m --thinking high"
out=$(PGREP_READY_ON=1 PGREP_PROCESS_LINE="$LINKED_START_LINE" "$LAUNCH" --kind CHART --harness omp --model p/m --thinking high --cwd "$LINKED_FOUNDRY_WT" --brief "$BRIEF" --scratch "$TMP/linked-untouched" --name x --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --no-watch)
assert_eq "$LINKED_START_LINE"$'\n'"LAUNCHED workspace:42 pid=4242 scratch=$TMP/linked-untouched model=p/m thinking=high" "$out" "a linked worktree of a SoT-bearing repo launches unrefused"

# Seam 3b: a --cwd at the primary clone of a repo that is NOT SoT-bearing
# is untouched.
reset_fakes
NONSOT_START_LINE="omp --cwd $NON_SOT_PRIMARY --model p/m --thinking high"
out=$(PGREP_READY_ON=1 PGREP_PROCESS_LINE="$NONSOT_START_LINE" "$LAUNCH" --kind CHART --harness omp --model p/m --thinking high --cwd "$NON_SOT_PRIMARY" --brief "$BRIEF" --scratch "$TMP/nonsot-untouched" --name x --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --no-watch)
assert_eq "$NONSOT_START_LINE"$'\n'"LAUNCHED workspace:42 pid=4242 scratch=$TMP/nonsot-untouched model=p/m thinking=high" "$out" "a non-SoT-bearing repo's primary clone launches unrefused"

# Seam 3c (finding 7): a --worktree launch of a SoT-bearing sandbox repo
# proceeds (never refused), and the rendered start line names that worktree.
WORKTREE_SOT_ROOT="$TMP_REAL/worktree-sot-fixtures"; mkdir -p "$WORKTREE_SOT_ROOT"
WORKTREE_SOT_REPO="$WORKTREE_SOT_ROOT/foundry"
git init -q "$WORKTREE_SOT_REPO"
git -C "$WORKTREE_SOT_REPO" commit -q --allow-empty -m "chore: seed CX5 worktree fixture"
git -C "$WORKTREE_SOT_REPO" update-ref refs/remotes/origin/main HEAD
WORKTREE_SOT_NEW="$TMP_REAL/foundry-fresh-worktree"
reset_fakes
out=$(PGREP_READY_ON=1 "$LAUNCH" --kind CHART --harness omp --model p/m --thinking high --worktree "$WORKTREE_SOT_REPO:$WORKTREE_SOT_NEW" --brief "$BRIEF" --scratch "$TMP/worktree-sot-launch" --name x --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --dry-run)
assert_has "$out" "BASE origin/main" "a --worktree launch of a SoT-bearing repo still resolves its base"
assert_start_line "$out" omp \
  "$(shell_line omp --cwd "$WORKTREE_SOT_NEW" --model p/m --thinking high)" \
  "a --worktree launch renders the exact start line"

# The SoT-bearing list is configurable: LAUNCH_SEAT_SOT_REPOS (colon-separated)
# replaces the "foundry" default, so a differently-named repo can be refused.
reset_fakes; rc=0
out=$(LAUNCH_SEAT_SOT_REPOS="$(basename "$NON_SOT_PRIMARY")" PGREP_PROCESS_LINE="$NONSOT_START_LINE" "$LAUNCH" --kind CHART --harness omp --model p/m --thinking high --cwd "$NON_SOT_PRIMARY" --brief "$BRIEF" --scratch "$TMP/configured-repo-refused" --name x --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census 2>&1) || rc=$?
assert_rc 2 "$rc" "LAUNCH_SEAT_SOT_REPOS override refuses a configured repo"
assert_has "$out" "launch_seat_shared_clone_refused" "LAUNCH_SEAT_SOT_REPOS override names the stable token"
reset_fakes
out=$(LAUNCH_SEAT_SOT_REPOS="$(basename "$NON_SOT_PRIMARY")" PGREP_READY_ON=1 PGREP_PROCESS_LINE="$FOUNDRY_START_LINE" "$LAUNCH" --kind CHART --harness omp --model p/m --thinking high --cwd "$PRIMARY_FOUNDRY" --brief "$BRIEF" --scratch "$TMP/configured-repo-foundry-now-untouched" --name x --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --no-watch)
assert_eq "$FOUNDRY_START_LINE"$'\n'"LAUNCHED workspace:42 pid=4242 scratch=$TMP/configured-repo-foundry-now-untouched model=p/m thinking=high" "$out" "LAUNCH_SEAT_SOT_REPOS override REPLACES the foundry default, not adds to it"

# Finding 6a: an unset/empty LAUNCH_SEAT_SOT_REPOS both mean "use the
# default list" — the shared-clone protection is never silently disabled
# by an accidentally-empty override.
reset_fakes; rc=0
out=$(LAUNCH_SEAT_SOT_REPOS="" PGREP_PROCESS_LINE="$FOUNDRY_START_LINE" "$LAUNCH" --kind CHART --harness omp --model p/m --thinking high --cwd "$PRIMARY_FOUNDRY" --brief "$BRIEF" --scratch "$TMP/empty-override-still-refuses" --name x --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census 2>&1) || rc=$?
assert_rc 2 "$rc" "LAUNCH_SEAT_SOT_REPOS=empty falls back to the default list"
assert_has "$out" "launch_seat_shared_clone_refused" "LAUNCH_SEAT_SOT_REPOS=empty still refuses the default-list repo"

# Finding 6b: a LAUNCH_SEAT_SOT_REPOS value containing glob metacharacters
# is matched literally, never expanded against files in the process's cwd.
GLOB_CWD="$TMP_REAL/glob-cwd"; mkdir -p "$GLOB_CWD"
touch "$GLOB_CWD/some-other-repo"
reset_fakes
out=$(cd "$GLOB_CWD" && LAUNCH_SEAT_SOT_REPOS="some-*-repo" PGREP_READY_ON=1 PGREP_PROCESS_LINE="$NONSOT_START_LINE" "$LAUNCH" --kind CHART --harness omp --model p/m --thinking high --cwd "$NON_SOT_PRIMARY" --brief "$BRIEF" --scratch "$TMP/glob-safe" --name x --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --no-watch)
assert_eq "$NONSOT_START_LINE"$'\n'"LAUNCHED workspace:42 pid=4242 scratch=$TMP/glob-safe model=p/m thinking=high" "$out" "a glob-metacharacter LAUNCH_SEAT_SOT_REPOS value is matched literally, not expanded against a same-named file in cwd"

# --allow-shared-clone and --reason must be paired; each alone refuses.
run_refusal "allow-shared-clone without reason" launch_seat_shared_clone_reason_missing "${base_args[@]}" --scratch "$TMP/r10" --allow-shared-clone
run_refusal "reason without allow-shared-clone" launch_seat_shared_clone_reason_without_override "${base_args[@]}" --scratch "$TMP/r11" --reason "why"
run_refusal "reason with a tab" launch_seat_argument_invalid "${base_args[@]}" --scratch "$TMP/r12" --allow-shared-clone --reason "$(printf 'bad\ttab')"

# CX4 regression: interactive OMP seats must own their transcript.
# The first (B) launch (pid 21249, ws:89) hunted for a session file and
# nearly bound the retired Grok transcript because start=(omp --no-session
# ...) was built unconditionally at :381 — spawn_ledger.py, close_ask_rail.py
# and omp_error_ledger.py all bind to the seat's OWN transcript, so an
# interactive --harness omp seat must render without --no-session. `kind`
# never shapes the start line (only `harness`/`hook` do — every kind takes
# the same branch), so one representative kind (ROLL) covers the omp case
# and the claude case; a per-kind loop here would be tautological. The
# start line is addressed by its leading token (`omp `/`claude `), not by
# output line position, so the assertion survives incidental reordering of
# the surrounding dry-run print sequence.
MATRIX_CWD="$TMP/matrix-cwd"; mkdir -p "$MATRIX_CWD"

reset_fakes
omp_out=$("$LAUNCH" --kind ROLL --harness omp --model openai-codex/gpt-test --thinking high --cwd "$MATRIX_CWD" --brief "$BRIEF" --scratch "$TMP/matrix-omp" --name matrix-omp --dry-run --no-census)
assert_not_has "$omp_out" "--no-session" "omp interactive dry-run output carries no --no-session anywhere"
assert_start_line "$omp_out" omp \
  "$(shell_line omp --cwd "$MATRIX_CWD" --model openai-codex/gpt-test --thinking high)" \
  "omp interactive start line is exact"

reset_fakes
claude_out=$("$LAUNCH" --kind ROLL --harness claude --model claude-test-model --cwd "$MATRIX_CWD" --brief "$BRIEF" --scratch "$TMP/matrix-claude" --name matrix-claude --dry-run --no-census)
assert_not_has "$claude_out" "--no-session" "claude harness dry-run output carries no --no-session anywhere"
assert_start_line "$claude_out" claude \
  "$(shell_line claude --model claude-test-model --name matrix-claude --effort medium)" \
  "claude harness start line is exact"
claude_pgrep_line=$(printf '%s\n' "$claude_out" | grep '^DRY-RUN pgrep ')
assert_eq "DRY-RUN $(shell_line pgrep -f -- '^([^[:space:]]*/)?claude([[:space:]]+[^[:space:]]+)*[[:space:]]+--model[[:space:]]+claude-test-model([[:space:]]+[^[:space:]]+)*$')" "$claude_pgrep_line" "claude dry-run pgrep argv exact"

# cmux decorates Claude's argv between argv[0] and the requested model pair.
# Report that fabricated process shape through the fake pgrep boundary so this
# exercises readiness and pointer delivery without spawning a seat.
CMUX_CLAUDE_MODEL=claude-opus-5-5
CMUX_CLAUDE_SCRATCH="$TMP/claude-cmux-ready"
CMUX_CLAUDE_START="claude --model $CMUX_CLAUDE_MODEL --name cmux-claude-ready --effort medium"
CMUX_CLAUDE_PROCESS='claude --session-id 12345678-1234-1234-1234-123456789abc --settings {"permissions":{"allow":["Bash(git:*)"]}} --model '"$CMUX_CLAUDE_MODEL"
CMUX_CLAUDE_POINTER="Read $BRIEF in full before any other tool call — you are the CHART seat it describes. Seat card: $CARD_ROOT/skills/orchestrate/references/seat-cards/chart.md"
reset_fakes
out=$(PGREP_READY_ON=2 PGREP_PROCESS_LINE="$CMUX_CLAUDE_PROCESS" "$LAUNCH" --kind CHART --harness claude --model "$CMUX_CLAUDE_MODEL" --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$CMUX_CLAUDE_SCRATCH" --name cmux-claude-ready --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --no-watch --ready-timeout 0)
assert_eq "$CMUX_CLAUDE_START"$'\n'"LAUNCHED workspace:42 pid=4242 scratch=$CMUX_CLAUDE_SCRATCH model=$CMUX_CLAUDE_MODEL effort=medium" "$out" "cmux-shaped Claude argv is detected ready"
assert_has "$(cat "$CMUX_LOG")" "$(argv_line send --workspace workspace:42 -- "$CMUX_CLAUDE_POINTER")" "cmux-shaped Claude seat receives the brief pointer"
assert_eq workspace:42 "$(cat "$CMUX_CLAUDE_SCRATCH/workspace.txt")" "cmux-shaped Claude readiness writes workspace receipt"

reset_fakes; rc=0
out=$(PGREP_READY_ON=2 PGREP_PROCESS_LINE="python --session-id synthetic --model $CMUX_CLAUDE_MODEL" "$LAUNCH" --kind CHART --harness claude --model "$CMUX_CLAUDE_MODEL" --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$TMP/claude-cmux-non-claude" --name cmux-claude-non-claude --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --ready-timeout 0 2>&1) || rc=$?
assert_rc 2 "$rc" "cmux-shaped non-Claude argv is refused"
assert_not_has "$(cat "$CMUX_LOG")" "$CMUX_CLAUDE_POINTER" "non-Claude argv receives no brief pointer"

reset_fakes; rc=0
out=$(PGREP_READY_ON=2 PGREP_PROCESS_LINE='claude --session-id synthetic --settings {"permissions":{}}' "$LAUNCH" --kind CHART --harness claude --model "$CMUX_CLAUDE_MODEL" --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$TMP/claude-cmux-no-model" --name cmux-claude-no-model --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --ready-timeout 0 2>&1) || rc=$?
assert_rc 2 "$rc" "cmux-shaped Claude argv without requested model pair is refused"
assert_not_has "$(cat "$CMUX_LOG")" "$CMUX_CLAUDE_POINTER" "Claude argv without requested model pair receives no brief pointer"



# Every accepted --kind maps to one seat-card file. Observable: the pointer
# line dry-run prints. Unknown kinds fail closed before any send.
assert_kind_card() {
  local kind="$1" rel="$2" brief="$BRIEF"
  local card="$HERE/$rel"
  if [ -f "$card" ]; then pass "$kind card is a file"; else fail "$kind card is not a file ($card)"; fi
  if [ "$kind" = continuation ]; then
    brief="$TMP/card-$kind/handoff-1.txt"
    mkdir -p "$TMP/card-$kind"
    printf 'continuation brief\n' >"$brief"
    seed_continued_seat "$TMP/card-$kind" 1 ROLL omp
  fi
  reset_fakes
  local out
  out=$("$LAUNCH" --kind "$kind" --harness omp --model p/m --thinking high --cwd "$CWD_DIR" --brief "$brief" --scratch "$TMP/card-$kind" --name "card-$kind" --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --dry-run --no-census)
  assert_has "$out" "$rel" "$kind pointer names $rel"
}
assert_kind_card CHART skills/orchestrate/references/seat-cards/chart.md
assert_kind_card ROLL skills/orchestrate/references/seat-cards/roll.md
assert_kind_card MERGE skills/orchestrate/references/seat-cards/merge-sweep.md
assert_kind_card SWEEP skills/orchestrate/references/seat-cards/merge-sweep.md
assert_kind_card continuation skills/orchestrate/references/seat-cards/roll.md
run_refusal "unknown kind" launch_seat_kind_invalid --kind unknown --harness omp --model p/m --thinking high --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$TMP/card-unknown" --name x --cmux "$FAKE_CMUX" --no-census

# Claude readiness matches only a new process whose argv0 ends in claude and
# carries the requested --model token pair. A pre-existing process that merely
# carries --model <id> must not satisfy readiness. These rows use
# real pgrep against fixture processes — never a real claude.
write_sleeper() {
  printf '%s\n' '#!/usr/bin/env python3' 'import time' 'time.sleep(60)' >"$1"
  chmod +x "$1"
}
write_claude_standin() {
  PATH=/usr/bin:/bin /usr/bin/cc -o "$1" -x c - <<'EOF'
#include <unistd.h>
int main(void) { pause(); return 0; }
EOF
}


STRAY_MODEL=claude-opus-5-5
STRAY_SCRATCH="$TMP/claude-stray-ready"
STRAY_START="claude --model $STRAY_MODEL --name stray-ready --effort medium"
write_sleeper "$TMP/stray-claude"
reset_fakes
"$TMP/stray-claude" --model "$STRAY_MODEL" &
stray_pid=$!
sleep 0.2
rc=0
out=$("$LAUNCH" --kind CHART --harness claude --model "$STRAY_MODEL" --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$STRAY_SCRATCH" --name stray-ready --cmux "$FAKE_CMUX" --no-census --ready-timeout 0 2>&1) || rc=$?
kill "$stray_pid" 2>/dev/null || true
wait "$stray_pid" 2>/dev/null || true
assert_rc 2 "$rc" "pre-existing stray --model process exits 2"
# A watched launch starts its seat under the session id it minted.
assert_eq "$STRAY_START --session-id $(cat "$CLAUDE_SEAT_SESSION_FILE")"$'\n'"launch_seat_not_ready" "$out" "pre-existing stray --model process refusal exact"
assert_not_has "$out" "pid=$stray_pid" "pre-existing stray pid is never launched"

CLAUDE_WRAP_BIN="$TMP/claude-wrap-bin"
CLAUDE_STANDIN="$TMP/claude-standin/claude"
mkdir -p "$CLAUDE_WRAP_BIN" "$TMP/claude-standin"
write_claude_standin "$CLAUDE_STANDIN"
printf '%s\n' '#!/bin/sh' "exec \"$CLAUDE_STANDIN\" \"\$@\"" >"$CLAUDE_WRAP_BIN/claude"
chmod +x "$CLAUDE_WRAP_BIN/claude"
WRAP_MODEL=claude-opus-5-5
WRAP_SCRATCH="$TMP/claude-wrap-ready"
WRAP_START="claude --model $WRAP_MODEL --name wrap-ready --effort medium"
WRAP_GATE="$TMP/wrap.gate"
reset_fakes
out=$(PGREP_READY_ON=2 PGREP_PROCESS_LINE="$CLAUDE_STANDIN --model $WRAP_MODEL" \
  "$LAUNCH" --kind CHART --harness claude --model "$WRAP_MODEL" \
  --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$WRAP_SCRATCH" \
  --name wrap-ready --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" \
  --no-census --no-watch --ready-timeout 0)
assert_eq "$WRAP_START"$'\n'"LAUNCHED workspace:42 pid=4242 scratch=$WRAP_SCRATCH model=$WRAP_MODEL effort=medium" "$out" "wrapped claude ready output exact"

CLAUDE_UNWRAP_BIN="$TMP/claude-unwrap-bin"
mkdir -p "$CLAUDE_UNWRAP_BIN"
write_claude_standin "$CLAUDE_UNWRAP_BIN/claude"
UNWRAP_MODEL=claude-opus-5-5
UNWRAP_SCRATCH="$TMP/claude-unwrap-ready"
UNWRAP_START="claude --model $UNWRAP_MODEL --name unwrap-ready --effort medium"
reset_fakes
out=$(PGREP_READY_ON=2 PGREP_PROCESS_LINE="$CLAUDE_UNWRAP_BIN/claude --model $UNWRAP_MODEL" \
  "$LAUNCH" --kind CHART --harness claude --model "$UNWRAP_MODEL" \
  --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$UNWRAP_SCRATCH" \
  --name unwrap-ready --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" \
  --no-census --no-watch --ready-timeout 0)
assert_eq "$UNWRAP_START"$'\n'"LAUNCHED workspace:42 pid=4242 scratch=$UNWRAP_SCRATCH model=$UNWRAP_MODEL effort=medium" "$out" "unwrapped claude ready output exact"


ABSENT_MODEL=claude-opus-5-5
ABSENT_SCRATCH="$TMP/claude-absent-ready"
ABSENT_START="claude --model $ABSENT_MODEL --name absent-ready --effort medium"
reset_fakes
rc=0
out=$("$LAUNCH" --kind CHART --harness claude --model "$ABSENT_MODEL" --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$ABSENT_SCRATCH" --name absent-ready --cmux "$FAKE_CMUX" --no-census --ready-timeout 0 2>&1) || rc=$?
assert_rc 2 "$rc" "absent claude process exits 2"
assert_eq "$ABSENT_START --session-id $(cat "$CLAUDE_SEAT_SESSION_FILE")"$'\n'"launch_seat_not_ready" "$out" "absent claude process refusal exact"
expected_absent_ledger="$FIXED_DATE"$'\t'"CHART"$'\t'"claude"$'\t'"$ABSENT_MODEL"$'\t'"medium"$'\t'"$CWD_DIR"$'\t'"$BRIEF"$'\t'"workspace:42"$'\t'"-"$'\t'"not_ready"$'\t'"-"$'\t'"-"
assert_eq "$expected_absent_ledger" "$(cat "$ABSENT_SCRATCH/launch-ledger.tsv")" "absent claude not_ready ledger exact row"

# --- DC15: census gains a workspace-presence check (peer-SendMessage fallback) ---
# S1: tracked workspace absent from `cmux workspace list`, recorded pid alive -> exact print.
WSPRES_BIN="$TMP/wspres-cmux"
cat >"$WSPRES_BIN" <<'FAKE'
#!/usr/bin/env bash
if [ "${1-}" = workspace ] && [ "${2-}" = list ]; then
  printf '%s\n' "${WSPRES_LIST_OUTPUT-}"
  exit 0
fi
exit 1
FAKE
chmod +x "$WSPRES_BIN"
WSPRES_PS="$TMP/wspres-ps"
cat >"$WSPRES_PS" <<'FAKE'
#!/usr/bin/env bash
[ "$#" -eq 2 ] && [ "$1" = -p ] && [ "$2" = "${PS_LIVE_PID:-}" ]
FAKE
chmod +x "$WSPRES_PS"

WSGONE_SCRATCH="$TMP/wsgone"; mkdir -p "$WSGONE_SCRATCH"
printf 'workspace:999001\n' >"$WSGONE_SCRATCH/workspace.txt"
alive_pid=999101
printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
  "$FIXED_DATE" CHART claude claude-test - "$CWD_DIR" "$BRIEF" workspace:999001 "$alive_pid" launched - \
  >"$WSGONE_SCRATCH/launch-ledger.tsv"
out=$(PATH="$CENSUS_BIN:$PATH" LAUNCH_SEAT_PS="$WSPRES_PS" PS_LIVE_PID="$alive_pid" \
  WSPRES_LIST_OUTPUT=$'workspace:1\nworkspace:2' "$LAUNCH" census \
  --cwd "$CWD_DIR" --scratch "$WSGONE_SCRATCH" --cmux "$WSPRES_BIN")
assert_eq "workspace_gone workspace:999001 pid_alive $alive_pid" "$out" "census prints workspace_gone when tracked workspace vanished and pid lives"

# S2: tracked workspace still present in `cmux workspace list` -> silent.
WSPRESENT_SCRATCH="$TMP/wspresent"; mkdir -p "$WSPRESENT_SCRATCH"
printf 'workspace:999002\n' >"$WSPRESENT_SCRATCH/workspace.txt"
present_pid=999102
printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
  "$FIXED_DATE" CHART claude claude-test - "$CWD_DIR" "$BRIEF" workspace:999002 "$present_pid" launched - \
  >"$WSPRESENT_SCRATCH/launch-ledger.tsv"
out=$(PATH="$CENSUS_BIN:$PATH" LAUNCH_SEAT_PS="$WSPRES_PS" PS_LIVE_PID="$present_pid" \
  WSPRES_LIST_OUTPUT=$'workspace:999002\nworkspace:2' "$LAUNCH" census \
  --cwd "$CWD_DIR" --scratch "$WSPRESENT_SCRATCH" --cmux "$WSPRES_BIN")
assert_not_has "$out" "workspace_gone" "census stays silent when the tracked workspace is still present"

# S3: tracked workspace absent, but the recorded pid already exited -> silent
# (proves the presence check gates on liveness, not on absence alone).
WSDEAD_SCRATCH="$TMP/wsdead"; mkdir -p "$WSDEAD_SCRATCH"
printf 'workspace:999003\n' >"$WSDEAD_SCRATCH/workspace.txt"
dead_pid=999103
printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
  "$FIXED_DATE" CHART claude claude-test - "$CWD_DIR" "$BRIEF" workspace:999003 "$dead_pid" launched - \
  >"$WSDEAD_SCRATCH/launch-ledger.tsv"
out=$(PATH="$CENSUS_BIN:$PATH" LAUNCH_SEAT_PS="$WSPRES_PS" PS_LIVE_PID=999999 \
  WSPRES_LIST_OUTPUT=$'workspace:1\nworkspace:2' "$LAUNCH" census \
  --cwd "$CWD_DIR" --scratch "$WSDEAD_SCRATCH" --cmux "$WSPRES_BIN")
assert_not_has "$out" "workspace_gone" "census stays silent when the recorded pid is no longer alive"

# --- DC15 r2: exact-id comparison, not digit-only-boundary substring match ---
# The prior boundary regex `(^|[^0-9])<id>([^0-9]|$)` treats any NON-digit as a
# valid boundary, so `workspace:7a` and `workspace:7-2` false-match a tracked
# `workspace:7` and the presence check reports the vanished workspace as
# present (silent). Required matrix (brief): workspace:7 is present ONLY for
# a literal `workspace:7` line; absent for workspace:70, workspace:71,
# workspace:7a, workspace:7-2, workspace:17, and an empty list.
wsboundary_case() {
  local label="$1" list_output="$2" want_gone="$3"
  local safe_label scratch pid out
  safe_label=$(printf '%s' "$label" | tr -c 'A-Za-z0-9' '-')
  scratch="$TMP/wsboundary-$safe_label"
  mkdir -p "$scratch"
  printf 'workspace:7\n' >"$scratch/workspace.txt"
  pid=999107
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    "$FIXED_DATE" CHART claude claude-test - "$CWD_DIR" "$BRIEF" workspace:7 "$pid" launched - \
    >"$scratch/launch-ledger.tsv"
  out=$(PATH="$CENSUS_BIN:$PATH" LAUNCH_SEAT_PS="$WSPRES_PS" PS_LIVE_PID="$pid" \
    WSPRES_LIST_OUTPUT="$list_output" "$LAUNCH" census \
    --cwd "$CWD_DIR" --scratch "$scratch" --cmux "$WSPRES_BIN")
  if [ "$want_gone" -eq 1 ]; then
    assert_eq "workspace_gone workspace:7 pid_alive $pid" "$out" "$label"
  else
    assert_not_has "$out" "workspace_gone" "$label"
  fi
}

wsboundary_case "boundary: workspace:7a in list must not satisfy presence for workspace:7" $'workspace:7a\nworkspace:2' 1
wsboundary_case "boundary: workspace:7-2 in list must not satisfy presence for workspace:7" $'workspace:7-2\nworkspace:2' 1
wsboundary_case "boundary: workspace:70 in list must not satisfy presence for workspace:7" $'workspace:70\nworkspace:2' 1
wsboundary_case "boundary: workspace:71 in list must not satisfy presence for workspace:7" $'workspace:71\nworkspace:2' 1
wsboundary_case "boundary: workspace:17 in list must not satisfy presence for workspace:7" $'workspace:17\nworkspace:2' 1
wsboundary_case "boundary: empty workspace list reports workspace:7 gone" '' 1
wsboundary_case "boundary: literal workspace:7 in list is present (silent)" $'workspace:7\nworkspace:2' 0

# S(failure): the cmux workspace-list probe itself fails (non-zero exit) ->
# stdout stays free of workspace_gone (we don't know presence, so we do not
# assert absence either) and the failure is recorded only into
# census-errors.txt, exactly like every other census probe's failure mode.
WSFAIL_BIN="$TMP/wsfail-cmux"
cat >"$WSFAIL_BIN" <<'FAKE'
#!/usr/bin/env bash
if [ "${1-}" = workspace ] && [ "${2-}" = list ]; then
  printf 'cmux: workspace list failed\n' >&2
  exit 9
fi
exit 1
FAKE
chmod +x "$WSFAIL_BIN"
WSFAIL_SCRATCH="$TMP/wsfail"; mkdir -p "$WSFAIL_SCRATCH"
printf 'workspace:999005\n' >"$WSFAIL_SCRATCH/workspace.txt"
sleep 30 & fail_pid=$!
printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
  "$FIXED_DATE" CHART claude claude-test - "$CWD_DIR" "$BRIEF" workspace:999005 "$fail_pid" launched - \
  >"$WSFAIL_SCRATCH/launch-ledger.tsv"
out=$(PATH="$CENSUS_BIN:$PATH" "$LAUNCH" census --cwd "$CWD_DIR" --scratch "$WSFAIL_SCRATCH" --cmux "$WSFAIL_BIN")
kill "$fail_pid" 2>/dev/null || true
wait "$fail_pid" 2>/dev/null || true
assert_not_has "$out" "workspace_gone" "census stays silent on stdout when the cmux workspace-list probe itself fails"
assert_eq $'gh-auth-status.txt\t17\ngit-head.txt\t23\ncmux-workspace-list.txt\t9' "$(cat "$WSFAIL_SCRATCH/gh-state/census-errors.txt")" "cmux workspace-list probe failure recorded only in census-errors.txt"


# DH2: every orchestrator kind arms a harness-matched watcher. The launcher
# process exits before the assertion probes the watcher, then done.txt proves
# that the detached watcher is still alive and functional.
AUTO_PS="$TMP/auto-watch-ps"
cat >"$AUTO_PS" <<'FAKE'
#!/usr/bin/env bash
if [ "$#" -eq 5 ] && [ "$1" = -ww ] && [ "$2" = -p ] && [ "$3" = 4242 ] &&
  [ "$4" = -o ] && [ "$5" = command= ]; then
  seat_sid=$AUTO_WATCH_SESSION_ID
  [ ! -s "$CLAUDE_SEAT_SESSION_FILE" ] || seat_sid=$(cat "$CLAUDE_SEAT_SESSION_FILE")
  printf 'claude --session-id %s --model %s\n' "$seat_sid" "$AUTO_WATCH_MODEL"
  exit 0
fi
if [ "$#" -eq 5 ] && [ "$1" = -ww ] && [ "$2" = -p ] &&
  [ "$4" = -o ] && [ "$5" = command= ]; then
  [ "${AUTO_PS_WATCHER_DEAD:-0}" -eq 0 ] || exit 1
  printf '%s watch --fixture\n' "$LAUNCH"
  exit 0
fi
if [ "$#" -eq 2 ] && [ "$1" = -p ] && [ "$2" = 4242 ]; then
  [ "${AUTO_PS_SEAT_DEAD:-0}" -eq 0 ] || exit 1
  exit 0
fi
if [ "${1-}" = -p ]; then
  /bin/ps "$@" >/dev/null 2>&1
  exit $?
fi
exit 1
FAKE
chmod +x "$AUTO_PS"

FOREIGN_HIGH="$TMP/foreign-high.jsonl"
make_claude_fixture "$FOREIGN_HIGH" 300000

auto_watch_case() {
  local harness="$1" kind="$2" index="$3" tokens="${4:-1000}" pre_dry="${5:-0}" wrap="${6:-}"
  local expected_wrap="${7:-auto}" expected_stop="${8:-auto}"
  local case_name case_scratch home session_id model transcript start claude_slug
  local case_brief="$BRIEF" watcher_pid launcher_pid rc=0 out
  local -a thinking=() wrap_args=()
  [ -z "$wrap" ] || wrap_args=(--wrap "$wrap")
  case_name="auto-$harness-$kind-$index"
  case_scratch="$TMP/$case_name"
  home="$TMP/home-$case_name"
  session_id=$(printf '12345678-1234-4abc-8def-%012d' "$index")
  mkdir -p "$home"
  if [ "$kind" = continuation ]; then
    case_brief="$case_scratch/handoff-$case_name-prior.txt"
    mkdir -p "$case_scratch"
    printf 'continuation fixture\n' >"$case_brief"
    seed_continued_seat "$case_scratch" "$case_name-prior" ROLL "$harness"
  fi
  if [ "$harness" = omp ]; then
    model=openai-codex/gpt-5.6-sol
    thinking=(--thinking high)
    transcript="$home/.omp/agent/sessions/-fixture/2026-09-24T12-00-00-000Z_${session_id}.jsonl"
    start="omp --cwd $CWD_DIR --model $model --thinking high"
    reset_fakes
    if [ "$pre_dry" -eq 1 ]; then
      HOME="$home" LAUNCH_SEAT_OMP_CATALOG="$OMP_CATALOG_EXTENDED" \
        "$LAUNCH" --kind "$kind" --harness omp --model "$model" ${thinking[@]+"${thinking[@]}"} \
        ${wrap_args[@]+"${wrap_args[@]}"} --cwd "$CWD_DIR" --brief "$case_brief" --scratch "$case_scratch" \
        --name "$case_name" --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" \
        --no-census --ready-timeout 2 --dry-run >/dev/null
      if [ ! -e "$case_scratch/watch-$case_name" ]; then
        pass "dry-run creates no watcher scratch"
      else
        fail "dry-run created watcher scratch"
      fi
      assert_eq 0 "$(awk -F '\t' '$2 ~ /^watch/ { count++ } END { print count + 0 }' "$case_scratch/seat-lifecycle.tsv")" \
        "dry-run creates no watcher lifecycle residue"
    fi
    reset_fakes
    HOME="$home" LAUNCH_SEAT_PS="$AUTO_PS" AUTO_WATCH_CREATE_OMP=1 \
      AUTO_WATCH_TRANSCRIPT="$transcript" AUTO_WATCH_SESSION_ID="$session_id" \
      AUTO_WATCH_CWD="$CWD_DIR" AUTO_WATCH_TOKENS="$tokens" \
      LAUNCH_SEAT_OMP_CATALOG="$OMP_CATALOG_EXTENDED" \
      PGREP_PROCESS_LINE="$start" "$LAUNCH" --kind "$kind" --harness omp \
      --model "$model" ${thinking[@]+"${thinking[@]}"} ${wrap_args[@]+"${wrap_args[@]}"} --cwd "$CWD_DIR" \
      --brief "$case_brief" --scratch "$case_scratch" --name "$case_name" \
      --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --ready-timeout 2 \
      >"$case_scratch.out" 2>"$case_scratch.err" &
  else
    model=claude-opus-5
    [ "$kind" = CHART ] && model=claude-opus-5-5
    claude_slug=$(python3 -c 'import pathlib,sys; print(str(pathlib.Path(sys.argv[1]).resolve()).replace("/", "-"))' "$CWD_DIR")
    transcript="$home/.claude/projects/$claude_slug/$session_id.jsonl"
    trust_test_home "$home"
    mkdir -p "$(dirname "$transcript")"
    make_claude_fixture "$transcript" "$tokens"
    start="claude --model $model"
    reset_fakes
    HOME="$home" CLAUDE_TRANSCRIPT_PATH="$FOREIGN_HIGH" LAUNCH_SEAT_PS="$AUTO_PS" \
      AUTO_WATCH_SESSION_ID="$session_id" AUTO_WATCH_MODEL="$model" \
      PGREP_READY_ON=2 PGREP_PROCESS_LINE="$start" "$LAUNCH" --kind "$kind" --harness claude \
      --model "$model" ${wrap_args[@]+"${wrap_args[@]}"} --cwd "$CWD_DIR" --brief "$case_brief" \
      --scratch "$case_scratch" --name "$case_name" --cmux "$FAKE_CMUX" \
      --pgrep "$FAKE_PGREP" --no-census --ready-timeout 2 \
      >"$case_scratch.out" 2>"$case_scratch.err" &
  fi
  launcher_pid=$!
  wait "$launcher_pid" || rc=$?
  if [ "$rc" -ne 0 ]; then
    cat "$case_scratch.err" >&2
  fi
  assert_rc 0 "$rc" "$harness $kind automatic watcher launch exits 0"
  [ "$rc" -eq 0 ] || return 0
  if [ "$harness" = claude ]; then
    # The seat owns the session id the launcher minted for it, not the
    # fixture's placeholder id.
    session_id=$(cat "$CLAUDE_SEAT_SESSION_FILE")
    assert_not_has "$session_id" "12345678-1234-4abc-8def-" "$harness $kind seat runs under a launch-minted session id"
  fi
  out=$(cat "$case_scratch.out")
  watcher_pid=$(sed -n 's/.* watcher_pid=\([0-9][0-9]*\) watcher_scratch=.*/\1/p' "$case_scratch.out")
  record_watcher_pid "$watcher_pid"
  record_watcher_pid "$(cat "$case_scratch/watch-$case_name/watcher.pid" 2>/dev/null || true)"
  pass "$harness $kind launching process exited"
  assert_has "$out" \
    "watcher_pid=$watcher_pid watcher_scratch=$case_scratch/watch-$case_name" \
    "$harness $kind receipt names watcher pid and exact scratch"
  assert_eq "$session_id $watcher_pid $case_scratch/watch-$case_name" \
    "$(awk -F '\t' -v label="$case_name" '$2 == "watch" && $3 == label { print $7, $8, $9 }' "$case_scratch/seat-lifecycle.tsv")" \
    "$harness $kind lifecycle records exact session, watcher pid, and scratch"
  if [ "$expected_wrap" != auto ]; then
    if [ "$expected_wrap" -eq 1 ]; then
      [ -f "$case_scratch/watch-$case_name/WRAP" ] &&
        pass "$harness $kind WRAP is observable at exact watcher scratch" ||
        fail "$harness $kind WRAP missing from exact watcher scratch"
    else
      [ ! -e "$case_scratch/watch-$case_name/WRAP" ] &&
        pass "$harness $kind WRAP is absent at exact watcher scratch" ||
        fail "$harness $kind WRAP unexpectedly present at exact watcher scratch"
    fi
    if [ "$expected_stop" -eq 1 ]; then
      [ -f "$case_scratch/watch-$case_name/STOP" ] &&
        pass "$harness $kind STOP is observable at exact watcher scratch" ||
        fail "$harness $kind STOP missing from exact watcher scratch"
    else
      [ ! -e "$case_scratch/watch-$case_name/STOP" ] &&
        pass "$harness $kind STOP is absent at exact watcher scratch" ||
        fail "$harness $kind STOP unexpectedly present at exact watcher scratch"
    fi
  elif [ "$tokens" -ge 300000 ]; then
    if [ "$kind" = CHART ]; then
      [ ! -e "$case_scratch/watch-$case_name/WRAP" ] &&
        pass "$harness $kind WRAP is absent at exact watcher scratch" ||
        fail "$harness $kind WRAP unexpectedly present at exact watcher scratch"
      [ ! -e "$case_scratch/watch-$case_name/STOP" ] &&
        pass "$harness $kind STOP is absent at exact watcher scratch" ||
        fail "$harness $kind STOP unexpectedly present at exact watcher scratch"
    else
      [ -f "$case_scratch/watch-$case_name/WRAP" ] &&
        pass "$harness $kind WRAP is observable at exact watcher scratch" ||
        fail "$harness $kind WRAP missing from exact watcher scratch"
      [ -f "$case_scratch/watch-$case_name/STOP" ] &&
        pass "$harness $kind STOP is observable at exact watcher scratch" ||
        fail "$harness $kind STOP missing from exact watcher scratch"
    fi
  elif [ "$harness" = claude ]; then
    if [ ! -e "$case_scratch/watch-$case_name/WRAP" ] &&
      [ ! -e "$case_scratch/watch-$case_name/STOP" ]; then
      pass "$harness $kind inherited foreign high-token transcript cannot fire rails"
    else
      fail "$harness $kind inherited foreign high-token transcript fired rails"
    fi
    assert_has "$(cat "$case_scratch/watch-$case_name/watcher.out")" \
      "session=$session_id.jsonl" \
      "$harness $kind first measurement resolves the discovered UUID"
    assert_not_has "$(cat "$case_scratch/watch-$case_name/watcher.out")" \
      "session=$(basename "$FOREIGN_HIGH")" \
      "$harness $kind foreign transcript cannot claim launch success"
  fi
  printf 'DONE detached watcher fixture\n' >"$case_scratch/watch-$case_name/done.txt"
  local completion_line="done.txt: DONE detached watcher fixture"
  if [ -f "$case_scratch/watch-$case_name/WRAP" ]; then
    touch -t 200001010000 "$transcript"
    completion_line="wrapped transcript quiet for 5 minutes"
  fi
  for _ in $(seq 1 50); do
    case "$(cat "$case_scratch/watch-$case_name/watcher.out" 2>/dev/null || true)" in
      *"$completion_line"*) break ;;
    esac
    sleep 0.1
  done
  assert_has "$(cat "$case_scratch/watch-$case_name/watcher.out")" \
    "$completion_line" "$harness $kind detached watcher remains functional"
  # The watcher is not a child of this shell, so poll its pid with a bound.
  local watcher_gone=0
  for _ in $(seq 1 100); do
    if [ -z "$watcher_pid" ] || ! kill -0 "$watcher_pid" 2>/dev/null; then
      watcher_gone=1
      break
    fi
    sleep 0.1
  done
  if [ "$watcher_gone" -eq 1 ] && [ -n "$watcher_pid" ]; then
    pass "$harness $kind detached watcher exits after done.txt"
  else
    fail "$harness $kind detached watcher exits after done.txt (pid ${watcher_pid:-none} still alive)"
  fi
  watch_pointer="Watcher scratch: $case_scratch/watch-$case_name. Poll WRAP, STOP, done.txt, and ask-*.md there. Lane-scratch asks at $case_scratch or one direct non-watch-* subdirectory are also surfaced; reply beside each ask."
  if [ "$harness" = claude ]; then
    watch_pointer="$watch_pointer To be woken by a context-growth warning, wait for one in the background. Stop this wait before your packet final. Run this now, and again after each warning it prints: python3 $case_scratch/watch-$case_name/wait-reply.py $case_scratch/watch-$case_name --growth-warn $case_scratch/handoff-$case_name.txt"
    assert_has "$(cat "$CMUX_LOG")" "$watch_pointer" \
      "$harness $kind seat receives the growth wait command"
    assert_has "$(cat "$case_scratch/watch-$case_name/watcher.out")" \
      "launch-seat watch: growth-warning wait not running for $case_name" \
      "$harness $kind watcher shows the seat has no growth wait"
  else
    assert_not_has "$(cat "$CMUX_LOG")" "--growth-warn" \
      "$harness $kind seat is asked for no growth wait"
  fi
  assert_has "$(cat "$CMUX_LOG")" "$watch_pointer" \
    "$harness $kind seat receives the exact watcher scratch after arming"
}

auto_index=1
for auto_harness in omp claude; do
  for auto_kind in CHART ROLL continuation; do
    auto_watch_case "$auto_harness" "$auto_kind" "$auto_index"
    auto_index=$((auto_index + 1))
  done
done
auto_watch_case omp CHART 90 300000 1
auto_watch_case omp continuation 91 250000 0 300000 0 0
auto_watch_case omp continuation 92 310000 0 300000 1 0
auto_watch_case omp continuation 93 250000 0 "" 0 0
auto_watch_case omp continuation 94 300000 0 "" 1 0
run_refusal "CHART rejects --wrap" launch_seat_wrap_tokens_roll_only \
  --kind CHART --harness claude --model claude-opus-5-5 --wrap 300000 \
  --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$TMP/chart-wrap" --name chart-wrap \
  --cmux "$FAKE_CMUX" --dry-run --no-census --no-watch

# A same-cwd OMP transcript born after the baseline is not the launched seat
# unless it contains the exact unguessable pointer sent to that seat.
DECOY_HOME="$TMP/decoy-home"
DECOY="$TMP/decoy"
DECOY_ID=aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee
DECOY_TRANSCRIPT="$DECOY_HOME/.omp/agent/sessions/-fixture/2026-09-24T12-00-00-000Z_${DECOY_ID}.jsonl"
DECOY_START="omp --cwd $CWD_DIR --model openai-codex/gpt-5.6-sol --thinking high"
reset_fakes; rc=0
out=$(HOME="$DECOY_HOME" LAUNCH_SEAT_OMP_CATALOG="$OMP_CATALOG_EXTENDED" \
  CMUX_CREATE_OMP_DECOY=1 CMUX_DECOY_TRANSCRIPT="$DECOY_TRANSCRIPT" \
  CMUX_DECOY_SESSION_ID="$DECOY_ID" CMUX_DECOY_CWD="$CWD_DIR" \
  LAUNCH_SEAT_PS="$DEAD_PS" \
  PGREP_PROCESS_LINE="$DECOY_START" "$LAUNCH" --kind CHART --harness omp \
  --model openai-codex/gpt-5.6-sol --thinking high --cwd "$CWD_DIR" \
  --brief "$BRIEF" --scratch "$DECOY" --name decoy --cmux "$FAKE_CMUX" \
  --pgrep "$FAKE_PGREP" --no-census --ready-timeout 0 2>&1) || rc=$?
assert_rc 2 "$rc" "same-cwd post-baseline OMP decoy exits 2"
assert_has "$out" launch_seat_watch_unarmed "same-cwd OMP decoy fails closed"
assert_not_has "$out" LAUNCHED "same-cwd OMP decoy cannot print launched receipt"
assert_eq 0 "$(awk -F '\t' -v id="$DECOY_ID" '$7 == id { count++ } END { print count + 0 }' "$DECOY/seat-lifecycle.tsv")" \
  "same-cwd OMP decoy cannot bind as the discovered session"
if [ ! -e "$DECOY/watch-decoy" ]; then
  pass "same-cwd OMP decoy never layouts a watcher scratch"
else
  fail "same-cwd OMP decoy laid out a watcher scratch"
fi


# A watcher that exits before arming leaves a durable launch identity, so the
# exact same launch name is refused on retry.
UNARMED_HOME="$TMP/unarmed-home"; mkdir -p "$UNARMED_HOME"
trust_test_home "$UNARMED_HOME"
UNARMED="$TMP/unarmed"
UNARMED_ID=12345678-1234-4abc-8def-000000000099
UNARMED_MODEL=claude-opus-5-5
UNARMED_START="claude --model $UNARMED_MODEL"
UNARMED_SLUG=$(python3 -c 'import pathlib,sys; print(str(pathlib.Path(sys.argv[1]).resolve()).replace("/", "-"))' "$CWD_DIR")
UNARMED_TRANSCRIPT="$UNARMED_HOME/.claude/projects/$UNARMED_SLUG/$UNARMED_ID.jsonl"
# The startup bounds are additive in the parent. Pin both to their minimum
# valid values so this refusal-path fixture remains fast; delayed transcript
# coverage lives in the focused Python suite.
reset_fakes; rc=0
out=$(HOME="$UNARMED_HOME" LAUNCH_SEAT_PS="$AUTO_PS" AUTO_PS_WATCHER_DEAD=1 AUTO_PS_SEAT_DEAD=1 \
  AUTO_WATCH_SESSION_ID="$UNARMED_ID" AUTO_WATCH_MODEL="$UNARMED_MODEL" \
  PGREP_READY_ON=2 PGREP_PROCESS_LINE="$UNARMED_START" \
  LAUNCH_SEAT_BIRTH_GRACE_SECONDS=1 \
  LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS=1 \
  "$LAUNCH" --kind CHART --harness claude --model "$UNARMED_MODEL" \
  --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$UNARMED" --name unarmed \
  --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --ready-timeout 0 2>&1) || rc=$?
assert_rc 2 "$rc" "failed automatic watcher arming exits 2"
assert_has "$out" launch_seat_watch_unarmed "failed automatic watcher names stable refusal"
assert_not_has "$out" LAUNCHED "failed automatic watcher prints no launched receipt"
assert_eq launched "$(awk -F '\t' 'NR == 1 { print $10 }' "$UNARMED/launch-ledger.tsv")" "failed automatic watcher retains launched status"
assert_eq watch_unarmed "$(awk -F '\t' 'NR == 2 { print $10 }' "$UNARMED/launch-ledger.tsv")" "failed automatic watcher also records unarmed status"
assert_eq 12 "$(awk -F '\t' 'NR == 1 { print NF }' "$UNARMED/launch-ledger.tsv")" "failed automatic watcher writes the current launch ledger shape"
assert_eq 1 "$(awk -F '\t' '$2 == "launch" { count++ } END { print count + 0 }' "$UNARMED/seat-lifecycle.tsv")" "failed automatic watcher retains one launch lifecycle identity"
if [ ! -e "$UNARMED/workspace.txt" ]; then pass "failed automatic watcher writes no workspace receipt"; else fail "failed automatic watcher wrote workspace receipt"; fi
assert_eq 0 "$(awk -F '\t' '$2 == "watch" { count++ } END { print count + 0 }' "$UNARMED/seat-lifecycle.tsv")" "failed automatic watcher writes no watched event"
if [ ! -e "$UNARMED/watch-unarmed" ]; then
  pass "failed automatic watcher removes only its unowned fresh scratch"
else
  fail "failed automatic watcher left fresh scratch residue"
fi

mkdir -p "$(dirname "$UNARMED_TRANSCRIPT")"
make_claude_fixture "$UNARMED_TRANSCRIPT" 1000
reset_fakes; rc=0
out=$(HOME="$UNARMED_HOME" LAUNCH_SEAT_PS="$AUTO_PS" \
  AUTO_WATCH_SESSION_ID="$UNARMED_ID" AUTO_WATCH_MODEL="$UNARMED_MODEL" \
  PGREP_READY_ON=2 PGREP_PROCESS_LINE="$UNARMED_START" \
  LAUNCH_SEAT_BIRTH_GRACE_SECONDS=1 \
  "$LAUNCH" --kind CHART --harness claude --model "$UNARMED_MODEL" \
  --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$UNARMED" --name unarmed \
  --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --ready-timeout 2 2>&1) || rc=$?
assert_rc 2 "$rc" "exact same-name retry is refused"
assert_has "$out" launch_seat_name_reused "same-name retry names reused identity"
assert_eq 0 "$(wc -l <"$CMUX_LOG" | tr -d ' ')" "same-name retry makes zero cmux calls"

STALE_WATCH="$TMP/stale-watch"
mkdir -p "$STALE_WATCH/watch-stale-watch"
reset_fakes; rc=0
out=$("$LAUNCH" --kind CHART --harness omp --model p/m --thinking high \
  --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$STALE_WATCH" --name stale-watch \
  --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census 2>&1) || rc=$?
assert_rc 2 "$rc" "pre-existing watcher scratch exits 2"
assert_eq launch_seat_watch_unarmed "$out" "pre-existing watcher scratch names stable refusal"
assert_eq 0 "$(wc -l <"$CMUX_LOG" | tr -d ' ')" "pre-existing watcher scratch makes zero cmux calls"

# The only bypass is explicit and visible on stderr while remaining durable.
BYPASS="$TMP/explicit-bypass"
reset_fakes
PGREP_PROCESS_LINE="$START_LINE" "$LAUNCH" "${base_args[@]}" --scratch "$BYPASS" \
  >"$BYPASS.out" 2>"$BYPASS.err"
assert_has "$(cat "$BYPASS.err")" "NO-WATCH EXPLICIT BYPASS" "explicit no-watch is conspicuous"
assert_eq "$BYPASS/watch-CW2-test" "$(awk -F '\t' '$2 == "watch-bypass" { print $9 }' "$BYPASS/seat-lifecycle.tsv")" "explicit no-watch records its exact skipped watcher scratch"
assert_eq 12 "$(awk -F '\t' 'NR == 1 { print NF }' "$BYPASS/launch-ledger.tsv")" "explicit no-watch writes the current launch ledger shape"

# DH1: retirement is evidence-gated, exact-identity-only, and process-signal free.
RETIRE_TARGET=dh-retired
RETIRE_SUCCESSOR=dh-successor
RETIRE_UUID=12345678-1234-4abc-8def-123456789abc
RETIRE_WS_UUID=00000000-0000-4000-8000-000000000501
RETIRE_SURFACE_UUID=00000000-0000-4000-9000-000000000071
test_stat_device() {
  local value
  if value=$(stat -f %d "$1" 2>/dev/null); then printf '%s\n' "$value"; else stat -c %d "$1"; fi
}
test_stat_inode() {
  local value
  if value=$(stat -f %i "$1" 2>/dev/null); then printf '%s\n' "$value"; else stat -c %i "$1"; fi
}
retire_close_count() {
  awk -F '\t' '$2 == "close-workspace" || $2 == "close-surface" { count++ } END { print count + 0 }' "$CMUX_LOG"
}
prepare_retire_fixture() {
  local target="$1" harness="$2" mode="$3" successor="$4" ack="$5" watch="$6"
  local transcript device=1 inode=1 surface=- watcher_scratch="$target/watch-$RETIRE_TARGET"
  mkdir -p "$target" "$watcher_scratch"
  cp "$HERE/scripts/wait-reply.py" "$target/wait-reply.py"
  cp "$HERE/scripts/wait-reply.py" "$watcher_scratch/wait-reply.py"
  if [ "$harness" = claude ]; then
    transcript="$target/$RETIRE_UUID.jsonl"
    printf '{"type":"assistant","message":{"role":"assistant","usage":{"input_tokens":1000}}}\n' >"$transcript"
  else
    transcript="$target/home/.omp/agent/sessions/-fixture/2026-09-24T00-00-00-000Z_${RETIRE_UUID}.jsonl"
    mkdir -p "$(dirname "$transcript")"
    printf '%s\n' \
      "{\"type\":\"session\",\"version\":3,\"id\":\"$RETIRE_UUID\",\"timestamp\":\"2026-09-24T00:00:00Z\",\"cwd\":\"$CWD_DIR\",\"title\":\"REDACTED\"}" \
      '{"type":"message","id":"m1","timestamp":"2026-09-24T00:01:00Z","message":{"role":"assistant","content":[],"contextSnapshot":{"promptTokens":1000}}}' \
      >"$transcript"
  fi
  touch -t 202001010000 "$transcript"
  device=$(test_stat_device "$transcript")
  inode=$(test_stat_inode "$transcript")
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    "$FIXED_DATE" ROLL "$harness" model/test high "$CWD_DIR" "$BRIEF" workspace:501 7001 launched - \
    >"$target/launch-ledger.tsv"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    "$FIXED_DATE" launch "$RETIRE_TARGET" "$harness" "$CWD_DIR" workspace:501 - 7001 "$mode" "$surface" "$RETIRE_WS_UUID" - - \
    >"$target/seat-lifecycle.tsv"
  if [ "$mode" = shared ]; then
    surface=surface:71
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$FIXED_DATE" launch "$RETIRE_TARGET" "$harness" "$CWD_DIR" workspace:501 - 7001 shared "$surface" "$RETIRE_WS_UUID" "$RETIRE_SURFACE_UUID" - \
      >"$target/seat-lifecycle.tsv"
  fi
  if [ "$watch" = yes ]; then
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$FIXED_DATE" watch "$RETIRE_TARGET" "$harness" "$CWD_DIR" - "$RETIRE_UUID" 999999 "$watcher_scratch" - - "$device" "$inode" \
      >>"$target/seat-lifecycle.tsv"
  fi
  if [ "$successor" = yes ]; then
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$FIXED_DATE" continuation "$harness" model/test high "$CWD_DIR" "$BRIEF" workspace:502 7002 launched - \
      >>"$target/launch-ledger.tsv"
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$FIXED_DATE" launch "$RETIRE_SUCCESSOR" "$harness" "$CWD_DIR" workspace:502 - 7002 workspace - - - - \
      >>"$target/seat-lifecycle.tsv"
  fi
  if [ "$ack" = yes ]; then
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$FIXED_DATE" ack "$RETIRE_TARGET" - - - - - - - "$RETIRE_SUCCESSOR" - - \
      >>"$target/seat-lifecycle.tsv"
  fi
  RETIRE_TRANSCRIPT="$transcript"
}
# The fixtures record the target seat as pid 7001, which has exited; a caller
# that needs another answer exports its own LAUNCH_SEAT_PS.
run_retire_fixture() {
  local target="$1" harness="$2"
  shift 2
  if [ "$harness" = claude ]; then
    CLAUDE_TRANSCRIPT_PATH="$target/$RETIRE_UUID.jsonl" LAUNCH_SEAT_PS="${LAUNCH_SEAT_PS:-$DEAD_PS}" \
      "$LAUNCH" retire "$RETIRE_TARGET" --scratch "$target" --cmux "$FAKE_CMUX" "$@"
  else
    HOME="$target/home" LAUNCH_SEAT_PS="${LAUNCH_SEAT_PS:-$DEAD_PS}" \
      "$LAUNCH" retire "$RETIRE_TARGET" --scratch "$target" --cmux "$FAKE_CMUX" "$@"
  fi
}
assert_retire_refusal() {
  local label="$1" reason="$2" target="$3" harness="$4" rc=0 out
  reset_fakes
  out=$(CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' \
    run_retire_fixture "$target" "$harness" 2>&1) || rc=$?
  assert_rc 2 "$rc" "$label exits 2"
  assert_eq "$reason" "${out%%$'\n'*}" "$label names stable reason"
  assert_eq 0 "$(retire_close_count)" "$label makes no cmux close"
}

# Retirement without a watcher still hands cleanup ownership to its caller.
# Rows for vanished trees stay recorded and print "gone", never a removal.
RETIRE_CLEANUP="$(cd "$TMP" && pwd -P)/retire-cleanup"
prepare_retire_fixture "$RETIRE_CLEANUP" claude workspace no no no
RETIRE_CALLER="$(cd "$TMP" && pwd -P)/retire-caller/watch-director"
mkdir -p "$RETIRE_CALLER"
chmod 700 "$RETIRE_CALLER" "$RETIRE_CLEANUP/watch-$RETIRE_TARGET"
RETIRE_SOURCE="$RETIRE_CLEANUP/watch-$RETIRE_TARGET/cleanup-items.tsv"
RETIRE_DEST="$RETIRE_CALLER/cleanup-items.tsv"
printf 'repo\tpath\tkind\tseat\trow\tcreated_at\n' >"$RETIRE_DEST"
printf 'repo\tpath\tkind\tseat\trow\tcreated_at\n%s\t%s\tworktree\t%s\tROW\t2026-01-01T00:00:00Z\n' \
  "$(cd "$CWD_DIR" && pwd -P)" "$RETIRE_CLEANUP/gone-wt" "$RETIRE_TARGET" >"$RETIRE_SOURCE"
chmod 600 "$RETIRE_SOURCE" "$RETIRE_DEST"
reset_fakes
out=$(CLEANUP_SEAT=director CLEANUP_ITEMS_REGISTRY="$RETIRE_DEST" \
  CMUX_WORKSPACE_LIST_OUTPUT='workspace:999 other' run_retire_fixture "$RETIRE_CLEANUP" claude)
assert_has "$out" "cleanup_transfer: 1 rows from $RETIRE_TARGET to director" "retire transfers cleanup rows to its caller"
assert_has "$out" "gone $RETIRE_CLEANUP/gone-wt" "retire plans transferred rows under the caller"
assert_eq director "$(awk -F '\t' 'NR == 2 { print $4 }' "$RETIRE_DEST")" "retire cleanup row is caller-owned"
reset_fakes
out=$(CLEANUP_SEAT=director CLEANUP_ITEMS_REGISTRY="$RETIRE_CALLER/not-the-registry.tsv" \
  CMUX_WORKSPACE_LIST_OUTPUT='workspace:999 other' run_retire_fixture "$RETIRE_CLEANUP" claude 2>&1)
assert_has "$out" "warning: cleanup transfer from $RETIRE_TARGET to the caller incomplete:" "non-rebuilding caller registry names skipped transfer"
assert_not_has "$out" "cleanup_transfer:" "non-rebuilding caller registry transfers nothing"

RETIRE_OK="$TMP/retire-ok"
prepare_retire_fixture "$RETIRE_OK" claude workspace yes no yes
out=$("$LAUNCH" acknowledge "$RETIRE_TARGET" --successor "$RETIRE_SUCCESSOR" --scratch "$RETIRE_OK")
assert_eq "ACKNOWLEDGED $RETIRE_TARGET by $RETIRE_SUCCESSOR" "$out" "packet-final acknowledgement is durable"
reset_fakes
out=$(CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' run_retire_fixture "$RETIRE_OK" claude)
assert_has "$out" "$(shell_line "$FAKE_CMUX" close-workspace --workspace "$RETIRE_WS_UUID")" "retired seat prints the exact workspace close"
assert_has "$out" "retired $RETIRE_TARGET watcher=dead pid=999999" "already-dead watcher is reported honestly"
assert_eq 1 "$(retire_close_count)" "retired seat closes exactly once"
assert_eq "$(argv_line close-workspace --workspace "$RETIRE_WS_UUID")" "$(awk -F '\t' '$2 == "close-workspace" { print }' "$CMUX_LOG")" "ordinary retirement closes only its recorded workspace"
assert_eq "workspace closed: workspace:501" "$(cat "$RETIRE_OK/watch-$RETIRE_TARGET/retired-$RETIRE_TARGET.txt")" "retirement receipt records the close reason in exact watcher scratch"

# A missing subagents directory is quiet.
if [ ! -d "${RETIRE_TRANSCRIPT%/*}/$RETIRE_UUID/subagents" ]; then
  pass "retirement proceeds without a sub-agent transcript directory"
else
  fail "retirement fixture unexpectedly has a sub-agent transcript directory"
fi

RETIRE_SUBAGENT_WRITING="$TMP/retire-subagent-writing"
prepare_retire_fixture "$RETIRE_SUBAGENT_WRITING" claude workspace yes yes yes
RETIRE_SUBAGENT_DIR="${RETIRE_TRANSCRIPT%/*}/$RETIRE_UUID/subagents"
RETIRE_SUBAGENT_TRANSCRIPT="$RETIRE_SUBAGENT_DIR/agent-1.jsonl"
mkdir -p "$RETIRE_SUBAGENT_DIR"
printf '{"type":"assistant"}\n' >"$RETIRE_SUBAGENT_TRANSCRIPT"
SETTLE_BIN="$RETIRE_SUBAGENT_WRITING/bin"
mkdir -p "$SETTLE_BIN"
cat >"$SETTLE_BIN/sleep" <<'FAKE'
#!/bin/sh
if [ "${1-}" = 3 ]; then printf '{"type":"progress"}\n' >>"$RETIRE_SETTLE_MUTATE"; fi
/bin/sleep 0.01
FAKE
chmod +x "$SETTLE_BIN/sleep"
reset_fakes
rc=0
out=$(PATH="$SETTLE_BIN:$PATH" RETIRE_SETTLE_MUTATE="$RETIRE_SUBAGENT_TRANSCRIPT" \
  CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' \
  run_retire_fixture "$RETIRE_SUBAGENT_WRITING" claude 2>&1) || rc=$?
assert_rc 2 "$rc" "changing sub-agent transcript retirement exits 2"
assert_has "$out" "launch_seat_retire_live_writing" "changing sub-agent transcript names stable reason"
assert_has "$out" "$RETIRE_SUBAGENT_TRANSCRIPT" "changing sub-agent transcript refusal names active file"
assert_eq 0 "$(retire_close_count)" "changing sub-agent transcript makes no cmux close"

RETIRE_SUBAGENT_QUIET="$TMP/retire-subagent-quiet"
prepare_retire_fixture "$RETIRE_SUBAGENT_QUIET" claude workspace yes yes yes
RETIRE_SUBAGENT_DIR="${RETIRE_TRANSCRIPT%/*}/$RETIRE_UUID/subagents"
RETIRE_SUBAGENT_TRANSCRIPT="$RETIRE_SUBAGENT_DIR/agent-1.jsonl"
mkdir -p "$RETIRE_SUBAGENT_DIR"
printf '{"type":"assistant"}\n' >"$RETIRE_SUBAGENT_TRANSCRIPT"
touch -t 202001010000 "$RETIRE_SUBAGENT_TRANSCRIPT"
reset_fakes
out=$(CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' \
  run_retire_fixture "$RETIRE_SUBAGENT_QUIET" claude)
assert_eq 1 "$(retire_close_count)" "quiet parent and sub-agent transcripts retire exactly once"
assert_has "$out" "retired $RETIRE_TARGET" "quiet parent and sub-agent transcripts retire successfully"

RETIRE_WRITING="$TMP/retire-writing"
prepare_retire_fixture "$RETIRE_WRITING" claude workspace yes yes yes
touch "$RETIRE_TRANSCRIPT"
reset_fakes
out=$(CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' \
  run_retire_fixture "$RETIRE_WRITING" claude)
assert_eq 1 "$(retire_close_count)" "fresh transcript settles after its process is gone"

RETIRE_NO_SUCCESSOR="$TMP/retire-no-successor"
prepare_retire_fixture "$RETIRE_NO_SUCCESSOR" claude workspace no yes yes
assert_retire_refusal "missing-successor retirement" launch_seat_retire_missing_successor "$RETIRE_NO_SUCCESSOR" claude

RETIRE_NO_ACK="$TMP/retire-no-ack"
prepare_retire_fixture "$RETIRE_NO_ACK" claude workspace yes no yes
assert_retire_refusal "unacknowledged retirement" launch_seat_retire_no_ack "$RETIRE_NO_ACK" claude

RETIRE_DONE="$TMP/retire-done"
prepare_retire_fixture "$RETIRE_DONE" claude workspace yes no yes
printf 'DONE packet final acknowledged\n' >"$RETIRE_DONE/watch-$RETIRE_TARGET/done.txt"
reset_fakes
out=$(CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' run_retire_fixture "$RETIRE_DONE" claude)
assert_eq 1 "$(retire_close_count)" "target done.txt is accepted as durable acknowledgement"

# Self-contained seats need no successor; their own done receipt is the evidence.
RETIRE_CLOSE="$TMP/retire-close"
prepare_retire_fixture "$RETIRE_CLOSE" claude workspace no no yes
sed -i.bak 's/\tROLL\t/\tCLOSE\t/' "$RETIRE_CLOSE/launch-ledger.tsv"
printf 'DONE close finished\n' >"$RETIRE_CLOSE/watch-$RETIRE_TARGET/done.txt"
reset_fakes
out=$(CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' run_retire_fixture "$RETIRE_CLOSE" claude)
assert_has "$out" "retired $RETIRE_TARGET watcher=dead" "CLOSE seat with done.txt retires with no successor"
assert_eq 1 "$(retire_close_count)" "CLOSE seat retirement closes exactly once"

# CHART and RETRO seats use done.txt in place of acknowledgement.
for self_kind in CHART RETRO; do
  RETIRE_SELF="$TMP/retire-self-$self_kind"
  prepare_retire_fixture "$RETIRE_SELF" claude workspace yes no yes
  sed -i.bak "s/\tROLL\t/\t$self_kind\t/" "$RETIRE_SELF/launch-ledger.tsv"
  printf 'DONE %s finished\n' "$self_kind" >"$RETIRE_SELF/watch-$RETIRE_TARGET/done.txt"
  reset_fakes
  rc=0
  out=$(CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' run_retire_fixture "$RETIRE_SELF" claude 2>&1) || rc=$?
  assert_rc 0 "$rc" "$self_kind seat with done.txt retires with exit 0"
  assert_has "$out" "retired $RETIRE_TARGET watcher=dead" "$self_kind seat with done.txt retires after a later launch"
  assert_eq 1 "$(retire_close_count)" "$self_kind seat retirement closes exactly once"
  RETIRE_SELF_NO_DONE="$TMP/retire-self-no-done-$self_kind"
  prepare_retire_fixture "$RETIRE_SELF_NO_DONE" claude workspace yes no yes
  sed -i.bak "s/\tROLL\t/\t$self_kind\t/" "$RETIRE_SELF_NO_DONE/launch-ledger.tsv"
  assert_retire_refusal "$self_kind seat without done.txt" launch_seat_retire_no_ack "$RETIRE_SELF_NO_DONE" claude
done

RETIRE_CLOSE_NO_DONE="$TMP/retire-close-no-done"
prepare_retire_fixture "$RETIRE_CLOSE_NO_DONE" claude workspace yes no yes
sed -i.bak 's/\tROLL\t/\tCLOSE\t/' "$RETIRE_CLOSE_NO_DONE/launch-ledger.tsv"
assert_retire_refusal "CLOSE seat without done.txt" launch_seat_retire_no_ack "$RETIRE_CLOSE_NO_DONE" claude

RETIRE_CLOSE_LINK="$TMP/retire-close-link"
prepare_retire_fixture "$RETIRE_CLOSE_LINK" claude workspace yes no yes
sed -i.bak 's/\tROLL\t/\tCLOSE\t/' "$RETIRE_CLOSE_LINK/launch-ledger.tsv"
printf 'DONE elsewhere\n' >"$RETIRE_CLOSE_LINK/elsewhere.txt"
ln -s "$RETIRE_CLOSE_LINK/elsewhere.txt" "$RETIRE_CLOSE_LINK/watch-$RETIRE_TARGET/done.txt"
assert_retire_refusal "CLOSE seat with symlinked done.txt" launch_seat_retire_no_ack "$RETIRE_CLOSE_LINK" claude

# A non-CLOSE seat still needs a successor even when done.txt exists.
RETIRE_ROLL_DONE="$TMP/retire-roll-done"
prepare_retire_fixture "$RETIRE_ROLL_DONE" claude workspace no no yes
printf 'DONE roll\n' >"$RETIRE_ROLL_DONE/watch-$RETIRE_TARGET/done.txt"
assert_retire_refusal "ROLL seat with done.txt but no successor" launch_seat_retire_missing_successor "$RETIRE_ROLL_DONE" claude

# A seat whose watcher never armed gets a terminal state once its workspace is gone.
RETIRE_NEVER_ARMED="$TMP/retire-never-armed"
prepare_retire_fixture "$RETIRE_NEVER_ARMED" claude workspace no no no
reset_fakes
rc=0
out=$(CMUX_WORKSPACE_LIST_OUTPUT='workspace:999 other' run_retire_fixture "$RETIRE_NEVER_ARMED" claude) || rc=$?
assert_rc 0 "$rc" "never-armed seat with a gone workspace exits 0"
assert_eq "retired $RETIRE_TARGET watcher=never-armed" "$out" "never-armed seat with a gone workspace gets a named terminal state"
assert_eq 0 "$(retire_close_count)" "never-armed terminal state makes no cmux close"

RETIRE_NEVER_ARMED_LIVE="$TMP/retire-never-armed-live"
prepare_retire_fixture "$RETIRE_NEVER_ARMED_LIVE" claude workspace no no no
assert_retire_refusal "never-armed seat with a live workspace" launch_seat_retire_missing_transcript "$RETIRE_NEVER_ARMED_LIVE" claude

# A failing `cmux workspace list` must not be read as "workspace gone".
RETIRE_NEVER_ARMED_LISTFAIL="$TMP/retire-never-armed-listfail"
prepare_retire_fixture "$RETIRE_NEVER_ARMED_LISTFAIL" claude workspace no no no
reset_fakes
rc=0
out=$(CMUX_FAIL_CALL=1 CMUX_WORKSPACE_LIST_OUTPUT='workspace:999 other' \
  run_retire_fixture "$RETIRE_NEVER_ARMED_LISTFAIL" claude 2>&1) || rc=$?
assert_rc 2 "$rc" "never-armed seat with a failing workspace list exits 2"
assert_eq launch_seat_retire_missing_transcript "${out%%$'\n'*}" "never-armed seat with a failing workspace list names stable reason"
assert_eq 0 "$(retire_close_count)" "never-armed seat with a failing workspace list makes no cmux close"

# Clock skew alone is harmless after exit when the snapshot stays unchanged.
RETIRE_SUBAGENT_SKEW="$TMP/retire-subagent-skew"
prepare_retire_fixture "$RETIRE_SUBAGENT_SKEW" claude workspace yes yes yes
RETIRE_SUBAGENT_DIR="${RETIRE_TRANSCRIPT%/*}/$RETIRE_UUID/subagents"
mkdir -p "$RETIRE_SUBAGENT_DIR"
printf '{"type":"assistant"}\n' >"$RETIRE_SUBAGENT_DIR/agent-1.jsonl"
touch -t 203501010000 "$RETIRE_SUBAGENT_DIR/agent-1.jsonl"
reset_fakes
out=$(CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' \
  run_retire_fixture "$RETIRE_SUBAGENT_SKEW" claude)
assert_eq 1 "$(retire_close_count)" "unchanged future-dated sub-agent transcript retires"

# A symlinked sub-agent file is not counted, even when its target is fresh.
RETIRE_SUBAGENT_LINK="$TMP/retire-subagent-link"
prepare_retire_fixture "$RETIRE_SUBAGENT_LINK" claude workspace yes yes yes
RETIRE_SUBAGENT_DIR="${RETIRE_TRANSCRIPT%/*}/$RETIRE_UUID/subagents"
mkdir -p "$RETIRE_SUBAGENT_DIR"
printf '{"type":"assistant"}\n' >"$RETIRE_SUBAGENT_LINK/fresh-target.jsonl"
ln -s "$RETIRE_SUBAGENT_LINK/fresh-target.jsonl" "$RETIRE_SUBAGENT_DIR/agent-1.jsonl"
reset_fakes
out=$(CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' \
  run_retire_fixture "$RETIRE_SUBAGENT_LINK" claude)
assert_eq 1 "$(retire_close_count)" "symlinked sub-agent transcript is ignored and retirement proceeds"

RETIRE_AMBIGUOUS="$TMP/retire-ambiguous"
prepare_retire_fixture "$RETIRE_AMBIGUOUS" claude workspace yes yes yes
printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
  "$FIXED_DATE" launch "$RETIRE_TARGET" claude "$CWD_DIR" workspace:503 - 7003 workspace - - - - \
  >>"$RETIRE_AMBIGUOUS/seat-lifecycle.tsv"
assert_retire_refusal "ambiguous-label retirement" launch_seat_retire_ambiguous_label "$RETIRE_AMBIGUOUS" claude

RETIRE_MISSING_TRANSCRIPT="$TMP/retire-missing-transcript"
prepare_retire_fixture "$RETIRE_MISSING_TRANSCRIPT" claude workspace yes yes yes
mv "$RETIRE_TRANSCRIPT" "$RETIRE_TRANSCRIPT.missing"
assert_retire_refusal "missing-transcript retirement" launch_seat_retire_missing_transcript "$RETIRE_MISSING_TRANSCRIPT" claude

RETIRE_STALE="$TMP/retire-stale"
prepare_retire_fixture "$RETIRE_STALE" claude workspace yes yes no
printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
  "$FIXED_DATE" watch "$RETIRE_TARGET" claude "$CWD_DIR" - "$RETIRE_UUID" 999999 \
  "$RETIRE_STALE/watch-$RETIRE_TARGET" - - "$(test_stat_device "$RETIRE_TRANSCRIPT")" 1 >>"$RETIRE_STALE/seat-lifecycle.tsv"
assert_retire_refusal "stale-identity retirement" launch_seat_retire_stale_identity "$RETIRE_STALE" claude

RETIRE_MALFORMED="$TMP/retire-malformed"
prepare_retire_fixture "$RETIRE_MALFORMED" claude workspace yes yes yes
printf 'bad\trow\n' >>"$RETIRE_MALFORMED/launch-ledger.tsv"
assert_retire_refusal "malformed-ledger retirement" launch_seat_retire_malformed_ledger "$RETIRE_MALFORMED" claude

# A scratch with no ledgers is a wrong --scratch, not a torn row: its own name,
# and the detail names the file and the folder.
RETIRE_NO_LEDGERS="$TMP/retire-no-ledgers"
mkdir -p "$RETIRE_NO_LEDGERS"
assert_retire_refusal "ledger-missing retirement" launch_seat_retire_ledger_missing "$RETIRE_NO_LEDGERS" claude
rc=0
out=$(run_retire_fixture "$RETIRE_NO_LEDGERS" claude 2>&1) || rc=$?
assert_rc 2 "$rc" "ledger-missing retirement detail run exits 2"
assert_eq "launch-ledger.tsv in $RETIRE_NO_LEDGERS is missing" "$(printf '%s\n' "$out" | awk 'NR == 2')" \
  "ledger-missing retirement names the file and the folder"

RETIRE_UNRESOLVED="$TMP/retire-unresolved"
prepare_retire_fixture "$RETIRE_UNRESOLVED" claude workspace yes yes yes
reset_fakes
rc=0
out=$(CMUX_WORKSPACE_LIST_OUTPUT='workspace:999 other' run_retire_fixture "$RETIRE_UNRESOLVED" claude 2>&1) || rc=$?
assert_rc 2 "$rc" "unresolved-workspace retirement exits 2"
assert_eq launch_seat_retire_unresolved_workspace "${out%%$'\n'*}" "unresolved-workspace retirement names stable reason"
assert_eq 0 "$(retire_close_count)" "unresolved-workspace retirement makes no cmux close"

RETIRE_PARTIAL_REF="$TMP/retire-partial-ref"
prepare_retire_fixture "$RETIRE_PARTIAL_REF" claude workspace yes yes yes
reset_fakes
rc=0
out=$(CMUX_WORKSPACE_LIST_OUTPUT='workspace:5010 lookalike' \
  run_retire_fixture "$RETIRE_PARTIAL_REF" claude 2>&1) || rc=$?
assert_rc 2 "$rc" "partial-workspace retirement exits 2"
assert_eq launch_seat_retire_unresolved_workspace "${out%%$'\n'*}" "partial workspace field cannot satisfy exact identity"
assert_eq 0 "$(retire_close_count)" "partial workspace field makes no cmux close"

RETIRE_SHARED="$TMP/retire-shared"
prepare_retire_fixture "$RETIRE_SHARED" claude shared yes yes yes
reset_fakes
out=$(CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' \
  CMUX_SURFACE_LIST_OUTPUT=$'surface:71 target\nsurface:72 neighbor' \
  run_retire_fixture "$RETIRE_SHARED" claude)
assert_has "$out" "$(shell_line "$FAKE_CMUX" close-surface --surface "$RETIRE_SURFACE_UUID")" "shared-workspace retirement prints the exact surface close"
assert_eq 1 "$(retire_close_count)" "shared-workspace retirement closes exactly once"
assert_eq 0 "$(awk -F '\t' '$2 == "close-workspace" { count++ } END { print count + 0 }' "$CMUX_LOG")" "shared-workspace retirement never closes its workspace"

RETIRE_OMP="$TMP/retire-omp"
prepare_retire_fixture "$RETIRE_OMP" omp workspace yes yes yes
reset_fakes
out=$(CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' run_retire_fixture "$RETIRE_OMP" omp)
assert_eq 1 "$(retire_close_count)" "OMP session resolution authorizes one exact close"
assert_has "$out" "retired $RETIRE_TARGET watcher=dead" "OMP retirement reports its watcher state"

RETIRE_LIVE="$TMP/retire-live"
prepare_retire_fixture "$RETIRE_LIVE" claude workspace yes yes no
LIVE_PS="$RETIRE_LIVE/ps"
cat >"$LIVE_PS" <<'FAKE'
#!/usr/bin/env bash
if [ "$#" -eq 2 ] && [ "$1" = -p ] && [ "$2" = 7001 ]; then
  exit 0
fi
if [ "$#" -eq 5 ] && [ "$1" = -ww ] && [ "$2" = -p ] &&
  [ "$3" = "$PS_EXPECTED_PID" ] && [ "$4" = -o ] && [ "$5" = command= ]; then
  printf '%s watch --fixture\n' "$LAUNCH"
  exit 0
fi
exit 1
FAKE
chmod +x "$LIVE_PS"
LAUNCH_SEAT_PS="$LIVE_PS" CLAUDE_TRANSCRIPT_PATH="$RETIRE_TRANSCRIPT" "$LAUNCH" watch \
  --scratch "$RETIRE_LIVE/watch-$RETIRE_TARGET" --lifecycle-scratch "$RETIRE_LIVE" \
  --cwd "$CWD_DIR" --timeout-min 1 --poll-interval 1 \
  --session-id "$RETIRE_UUID" --label "$RETIRE_TARGET" --model claude-opus-5 \
  >"$RETIRE_LIVE/watch.out" 2>&1 &
retire_watch_pid=$!
record_watcher_pid "$retire_watch_pid"
printf '%s\n' "$retire_watch_pid" >"$RETIRE_LIVE/watch-$RETIRE_TARGET/watcher.pid"
test_stat_inode "$RETIRE_LIVE/watch-$RETIRE_TARGET/watcher.pid" \
  >"$RETIRE_LIVE/watch-$RETIRE_TARGET/watcher.pid.inode"
for _ in $(seq 1 100); do
  if awk -F '\t' -v label="$RETIRE_TARGET" '$2 == "watch" && $3 == label { found = 1 } END { exit !found }' "$RETIRE_LIVE/seat-lifecycle.tsv"; then
    break
  fi
  sleep 0.05
done
RETIRE_PS="$RETIRE_LIVE/retire-ps"
cat >"$RETIRE_PS" <<'FAKE'
#!/usr/bin/env bash
if [ "$#" -eq 2 ] && [ "$1" = -p ] && [ "$2" = "$PS_EXPECTED_PID" ]; then
  exit 0
fi
if [ "$#" -eq 5 ] && [ "$1" = -ww ] && [ "$2" = -p ] &&
  [ "$3" = "$PS_EXPECTED_PID" ] && [ "$4" = -o ] && [ "$5" = command= ]; then
  printf '%s watch --fixture\n' "$LAUNCH"
  exit 0
fi
exit 1
FAKE
chmod +x "$RETIRE_PS"
reset_fakes
out=$(LAUNCH_SEAT_PS="$RETIRE_PS" PS_EXPECTED_PID="$retire_watch_pid" \
  CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' \
  run_retire_fixture "$RETIRE_LIVE" claude)
wait "$retire_watch_pid" 2>/dev/null || true
if kill -0 "$retire_watch_pid" 2>/dev/null; then
  fail "live watcher consumes the retirement receipt and exits"
else
  pass "live watcher consumes the retirement receipt and exits"
fi
assert_has "$out" "watcher=live pid=$retire_watch_pid" "retire reports the matching live watcher without signaling it"

RETIRE_DENIED="$TMP/retire-denied"
prepare_retire_fixture "$RETIRE_DENIED" claude workspace yes yes yes
reset_fakes
rc=0
out=$(CMUX_FAIL_CALL=4 CMUX_WORKSPACE_LIST_OUTPUT=$'workspace:501 target\nworkspace:502 successor' \
  run_retire_fixture "$RETIRE_DENIED" claude 2>&1) || rc=$?
close_line=$(shell_line "$FAKE_CMUX" close-workspace --workspace "$RETIRE_WS_UUID")
assert_eq "DENIED at retire. Run by hand: ! $close_line" "$out" "retirement denial prints the exact hand-run command once"
assert_eq 1 "$(retire_close_count)" "retirement denial makes one close attempt and never retries"
if [ ! -e "$RETIRE_DENIED/watch-$RETIRE_TARGET/retired-$RETIRE_TARGET.txt" ]; then pass "retirement denial writes no success receipt"; else fail "retirement denial wrote a success receipt"; fi

# Run the full suite once with the former probe variable inherited. The guard
# skips only this block in the child; all other assertions still execute.
# TEST_LAUNCH_SEAT_SKIP_NESTED is honoured only by the parent.
if [ "${TEST_LAUNCH_SEAT_NESTED:-}" != 1 ]; then
  if [ "${TEST_LAUNCH_SEAT_SKIP_NESTED:-}" = 1 ]; then
    printf 'SKIP: nested inherited-probe pass delegated to its own CI job\n'
  else
    run_nested_inherited_probe
  fi
fi

# An inherited probe variable must not bypass invocation validation. The extra
# argument bounds the child: it must fail, never start another full suite.
for probe_value in 1 0; do
  rc=0
  out=$(TEST_LAUNCH_SEAT_SCRATCH_PROBE="$probe_value" "$HERE/test-launch-seat.sh" --print-scratch-root --unexpected 2>&1) || rc=$?
  assert_rc 2 "$rc" "inherited probe=$probe_value cannot bypass argument validation"
  assert_has "$out" "Usage:" "inherited probe=$probe_value reports the invalid invocation"
done

# --nested-probe-only is a valid singleton; combining it with another argument is refused.
rc=0
out=$("$HERE/test-launch-seat.sh" --unexpected 2>&1) || rc=$?
assert_rc 2 "$rc" "--unexpected exits 2"
assert_has "$out" "Usage:" "--unexpected reports Usage"
assert_has "$out" "--nested-probe-only" "Usage lists --nested-probe-only as accepted"
rc=0
out=$("$HERE/test-launch-seat.sh" --nested-probe-only --unexpected 2>&1) || rc=$?
assert_rc 2 "$rc" "--nested-probe-only combined with another argument exits 2"
assert_has "$out" "Usage:" "--nested-probe-only combined with another argument reports Usage"

# Scratch allocation uses the requested root and cleans up when the run exits.
SCRATCH_PROBE_ROOT="$TMP/scratch-probe-root"
mkdir -p "$SCRATCH_PROBE_ROOT"
SCRATCH_PROBE_ROOT_REAL=$(cd "$SCRATCH_PROBE_ROOT" && pwd -P)
rc=0
out=$(TEST_SCRATCH_ROOT="$SCRATCH_PROBE_ROOT" "$HERE/test-launch-seat.sh" --print-scratch-root) || rc=$?
assert_rc 0 "$rc" "scratch override probe exits successfully"
assert_eq "$SCRATCH_PROBE_ROOT_REAL" "$(cd "$(dirname "$out")" && pwd -P)" "scratch override uses the resolved requested root"
case "$(basename "$out")" in
  test-launch-seat.*) pass "scratch override creates a run directory" ;;
  *) fail "scratch override creates a run directory" ;;
esac
if [ -n "$out" ] && [ ! -e "$out" ]; then pass "scratch override run directory is removed on exit"; else fail "scratch override run directory is removed on exit"; fi
rc=0
out=$(unset TEST_SCRATCH_ROOT; "$HERE/test-launch-seat.sh" --print-scratch-root) || rc=$?
assert_rc 0 "$rc" "default scratch probe exits successfully"
assert_eq "$(cd /tmp && pwd -P)" "$(cd "$(dirname "$out")" && pwd -P)" "default scratch root resolves under /tmp"
if [ -n "$out" ] && [ ! -e "$out" ]; then pass "default run directory is removed on exit"; else fail "default run directory is removed on exit"; fi

# The exit trap reaps a watcher that would otherwise outlive the run. The
# child run starts a real detached watcher, never writes done.txt, and exits;
# afterwards no process may still name the child's scratch directory. A
# foreign process with a look-alike command line is recorded in the child's
# scratch as well and must survive untouched.
REAP_ROOT="$TMP/reap-root"
mkdir -p "$REAP_ROOT"
REAP_ROOT_REAL=$(cd "$REAP_ROOT" && pwd -P)
python3 -c 'import time; time.sleep(120)' \
  "$REAP_ROOT_REAL/test-launch-seat.lookalike/watch-reap-probe" launch-seat.sh watch &
reap_foreign_pid=$!
rc=0
out=$(TEST_SCRATCH_ROOT="$REAP_ROOT_REAL" TEST_LAUNCH_SEAT_REAP_FOREIGN_PID="$reap_foreign_pid" \
  "$HERE/test-launch-seat.sh" --reap-probe 2>&1) || rc=$?
reap_scratch=$(printf '%s\n' "$out" | sed -n 's/^REAP-PROBE scratch=\([^ ]*\) watcher_pid=[0-9]*$/\1/p')
reap_watcher=$(printf '%s\n' "$out" | sed -n 's/^REAP-PROBE scratch=[^ ]* watcher_pid=\([0-9]*\)$/\1/p')
assert_rc 0 "$rc" "reap probe exits 0 once its outliving watcher is reaped"
if [ -n "$reap_scratch" ] && [ -n "$reap_watcher" ]; then
  pass "reap probe reports its scratch and watcher pid"
else
  fail "reap probe reports its scratch and watcher pid (got [$out])"
fi
reap_survivors=""
if [ -n "$reap_scratch" ]; then
  reap_survivors=$(pgrep -f -- "$reap_scratch/" || true)
fi
assert_eq "" "$reap_survivors" "no process names the reap probe scratch after it exits"
if [ -n "$reap_scratch" ] && [ ! -e "$reap_scratch" ]; then
  pass "reap probe removes its scratch after reaping"
else
  fail "reap probe removes its scratch after reaping"
fi
if kill -0 "$reap_foreign_pid" 2>/dev/null; then
  pass "a recorded foreign look-alike process is never signaled by the exit trap"
else
  fail "a recorded foreign look-alike process is never signaled by the exit trap"
fi
kill "$reap_foreign_pid" 2>/dev/null || true
wait "$reap_foreign_pid" 2>/dev/null || true

# ---------------------------------------------------------------------------
# DH2 r5: H1 (arm_timeout must be at least birth_grace_seconds, derived from
# a shared resolver) and H2 (the residual orphaned watcher is terminated,
# never fuzzy-matched). Every case below drives the FULL launch path
# ("$LAUNCH" --kind ...), never "$LAUNCH" watch directly — H1 was precisely
# that the grace is unreachable through the path the row exists to fix.
# ---------------------------------------------------------------------------
dh2r5_wait_for_watcher_pid() {
  local pid_file="$1" out_var="$2" found=""
  local i
  for i in $(seq 1 100); do
    if [ -s "$pid_file" ]; then
      found=$(cat "$pid_file")
      break
    fi
    sleep 0.1
  done
  printf -v "$out_var" '%s' "$found"
}

dh2r5_wait_dead() {
  local pid="$1" i
  for i in $(seq 1 30); do
    kill -0 "$pid" 2>/dev/null || return 0
    sleep 0.2
  done
  return 1
}

# resolve_session_identity (called before the birth-grace-protected
# measurement loop, with no grace of its own) needs a real transcript file
# at the exact HOME-relative path it scans, matching --session-id — the
# same fixture auto_watch_case's claude branch builds. Without this every
# case below would refuse at launch_seat_context_unavailable before ever
# reaching the spawn_ledger.py call our PATH-injected stub intercepts.
dh2r5_prepare_claude_home() {
  local home="$1" session_id="$2" cwd="$3" slug transcript
  slug=$(python3 -c 'import pathlib,sys; print(str(pathlib.Path(sys.argv[1]).resolve()).replace("/", "-"))' "$cwd")
  transcript="$home/.claude/projects/$slug/$session_id.jsonl"
  mkdir -p "$(dirname "$transcript")"
  make_claude_fixture "$transcript" 1000
}

# A ps fake identical to AUTO_PS's seat-process branch (pid 4242), but whose
# watcher-process branch reports a live, unrelated command line instead of
# "launch-seat.sh watch --fixture" — proving watcher_process_matches, not
# mere liveness, gates termination.
DH2R5_GATE_PS="$TMP/dh2r5-gate-ps"
cat >"$DH2R5_GATE_PS" <<'GATEFAKE'
#!/usr/bin/env bash
if [ "$#" -eq 5 ] && [ "$1" = -ww ] && [ "$2" = -p ] && [ "$3" = 4242 ] &&
  [ "$4" = -o ] && [ "$5" = command= ]; then
  seat_sid=$AUTO_WATCH_SESSION_ID
  [ ! -s "$CLAUDE_SEAT_SESSION_FILE" ] || seat_sid=$(cat "$CLAUDE_SEAT_SESSION_FILE")
  printf 'claude --session-id %s --model %s\n' "$seat_sid" "$AUTO_WATCH_MODEL"
  exit 0
fi
if [ "$#" -eq 2 ] && [ "$1" = -p ] && [ "$2" = 4242 ]; then
  exit 0
fi
if [ "$#" -eq 5 ] && [ "$1" = -ww ] && [ "$2" = -p ] && [ "$4" = -o ] && [ "$5" = command= ]; then
  printf 'an-unrelated-process --nothing-to-see-here\n'
  exit 0
fi
exit 1
GATEFAKE
chmod +x "$DH2R5_GATE_PS"

# H1-A: the child needs 3 birth-grace retries (~9s of real 3s sleeps) to
# succeed — past the pre-fix ceiling (ready_timeout 0 + 5 = 5s) but inside
# the post-fix one (birth_grace_seconds 20). Proves the launch ARMS, not
# refuses, through the automatic-arm path (not "$LAUNCH" watch).
DH2R5_A="$TMP/dh2r5-a"
DH2R5_A_HOME="$TMP/dh2r5-a-home"; mkdir -p "$DH2R5_A_HOME"
trust_test_home "$DH2R5_A_HOME"
DH2R5_A_ID=aaaaaaaa-1111-4aaa-8aaa-aaaaaaaaaaaa
DH2R5_A_MODEL=claude-opus-5-5
DH2R5_A_START="claude --model $DH2R5_A_MODEL"
mkdir -p "$TMP/dh2r5-a-state"
dh2r5_prepare_claude_home "$DH2R5_A_HOME" "$DH2R5_A_ID" "$CWD_DIR"
reset_fakes; rc=0
out=$(HOME="$DH2R5_A_HOME" PATH="$BIRTH_BIN:$PATH" \
  STUB_LEDGER_STATE="$TMP/dh2r5-a-state" STUB_FAIL_N=3 \
  LAUNCH_SEAT_PS="$AUTO_PS" AUTO_WATCH_SESSION_ID="$DH2R5_A_ID" AUTO_WATCH_MODEL="$DH2R5_A_MODEL" \
  PGREP_READY_ON=2 PGREP_PROCESS_LINE="$DH2R5_A_START" \
  LAUNCH_SEAT_BIRTH_GRACE_SECONDS=20 \
  LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS=1 \
  "$LAUNCH" --kind CHART --harness claude --model "$DH2R5_A_MODEL" \
  --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$DH2R5_A" --name dh2r5-a \
  --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --ready-timeout 0 2>&1) || rc=$?
assert_rc 0 "$rc" "H1: full launch path arms once retries exceed the pre-fix ~5s ceiling"
assert_has "$out" LAUNCHED "H1: arming full-launch prints the launched receipt"
dh2r5_a_watcher_pid=$(printf '%s' "$out" | sed -n 's/.* watcher_pid=\([0-9][0-9]*\) watcher_scratch=.*/\1/p')
assert_eq "$(cat "$CLAUDE_SEAT_SESSION_FILE") $dh2r5_a_watcher_pid $DH2R5_A/watch-dh2r5-a" \
  "$(awk -F '\t' -v label=dh2r5-a '$2 == "watch" && $3 == label { print $7, $8, $9 }' "$DH2R5_A/seat-lifecycle.tsv")" \
  "H1: lifecycle records the exact session, watcher pid, and scratch once armed"
record_watcher_pid "$dh2r5_a_watcher_pid"
[ -z "$dh2r5_a_watcher_pid" ] || kill "$dh2r5_a_watcher_pid" 2>/dev/null || true

# H1-A2 (preservation): an explicit --ready-timeout that already clears a
# small grace must still win. birth_grace_seconds=1 alone would give a ~2s
# ceiling; ready_timeout 15 + 5 = 20 must be the one that governs. The
# child blocks in a single hung measurement for 8s — past the small-grace
# ceiling, inside the ready_timeout-derived one.
DH2R5_A2="$TMP/dh2r5-a2"
DH2R5_A2_HOME="$TMP/dh2r5-a2-home"; mkdir -p "$DH2R5_A2_HOME"
trust_test_home "$DH2R5_A2_HOME"
DH2R5_A2_ID=aaaaaaaa-2222-4aaa-8aaa-aaaaaaaaaaaa
DH2R5_A2_MODEL=claude-opus-5-5
DH2R5_A2_START="claude --model $DH2R5_A2_MODEL"
mkdir -p "$TMP/dh2r5-a2-state"
dh2r5_prepare_claude_home "$DH2R5_A2_HOME" "$DH2R5_A2_ID" "$CWD_DIR"
reset_fakes; rc=0
out=$(HOME="$DH2R5_A2_HOME" PATH="$BIRTH_BIN:$PATH" \
  STUB_LEDGER_STATE="$TMP/dh2r5-a2-state" STUB_HANG_SECONDS=8 \
  LAUNCH_SEAT_PS="$AUTO_PS" AUTO_WATCH_SESSION_ID="$DH2R5_A2_ID" AUTO_WATCH_MODEL="$DH2R5_A2_MODEL" \
  PGREP_READY_ON=2 PGREP_PROCESS_LINE="$DH2R5_A2_START" \
  LAUNCH_SEAT_BIRTH_GRACE_SECONDS=1 \
  LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS=1 \
  "$LAUNCH" --kind CHART --harness claude --model "$DH2R5_A2_MODEL" \
  --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$DH2R5_A2" --name dh2r5-a2 \
  --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --ready-timeout 15 2>&1) || rc=$?
assert_rc 0 "$rc" "H1 preserved: an explicit --ready-timeout already clearing a small grace still wins"
assert_has "$out" LAUNCHED "H1 preserved: arming prints the launched receipt despite a 1s grace"
dh2r5_a2_watcher_pid=$(printf '%s' "$out" | sed -n 's/.* watcher_pid=\([0-9][0-9]*\) watcher_scratch=.*/\1/p')
record_watcher_pid "$dh2r5_a2_watcher_pid"
[ -z "$dh2r5_a2_watcher_pid" ] || kill "$dh2r5_a2_watcher_pid" 2>/dev/null || true

# H2-B: with (1) in place the parent still refuses in the residual case — a
# single hung measurement call outlasts even the coupled ceiling (grace=1,
# ready_timeout 0 + 5 = 5s; the child blocks for 15s). Its detached child is
# genuinely alive (a real fork, real ps, no LAUNCH_SEAT_PS fake) when the
# parent gives up. Proves the launcher terminates it rather than leaving it
# to poll unmanaged.
DH2R5_B="$TMP/dh2r5-b"
DH2R5_B_HOME="$TMP/dh2r5-b-home"; mkdir -p "$DH2R5_B_HOME"
trust_test_home "$DH2R5_B_HOME"
DH2R5_B_ID=bbbbbbbb-3333-4bbb-8bbb-bbbbbbbbbbbb
DH2R5_B_MODEL=claude-opus-5-5
DH2R5_B_START="claude --model $DH2R5_B_MODEL"
mkdir -p "$TMP/dh2r5-b-state"
dh2r5_prepare_claude_home "$DH2R5_B_HOME" "$DH2R5_B_ID" "$CWD_DIR"
reset_fakes; rc=0
(
  HOME="$DH2R5_B_HOME" PATH="$BIRTH_BIN:$PATH" \
  STUB_LEDGER_STATE="$TMP/dh2r5-b-state" STUB_HANG_SECONDS=15 \
  LAUNCH_SEAT_PS="$AUTO_PS" AUTO_WATCH_SESSION_ID="$DH2R5_B_ID" AUTO_WATCH_MODEL="$DH2R5_B_MODEL" \
  PGREP_READY_ON=2 PGREP_PROCESS_LINE="$DH2R5_B_START" \
  LAUNCH_SEAT_BIRTH_GRACE_SECONDS=1 \
  LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS=1 \
  "$LAUNCH" --kind CHART --harness claude --model "$DH2R5_B_MODEL" \
  --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$DH2R5_B" --name dh2r5-b \
  --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --ready-timeout 0 \
  >"$DH2R5_B.out" 2>"$DH2R5_B.err"
) &
dh2r5_b_launcher_pid=$!
dh2r5_wait_for_watcher_pid "$DH2R5_B/watch-dh2r5-b/watcher.pid" dh2r5_b_watcher_pid
if [ -n "$dh2r5_b_watcher_pid" ]; then
  pass "H2: fixture recorded a live watcher pid before the parent's window closed"
else
  fail "H2: fixture recorded a live watcher pid before the parent's window closed"
fi
rc=0; wait "$dh2r5_b_launcher_pid" || rc=$?
out=$(cat "$DH2R5_B.out" "$DH2R5_B.err" 2>/dev/null)
assert_rc 2 "$rc" "H2: parent still refuses in the residual case (a hung child outlasts the coupled ceiling)"
assert_has "$out" launch_seat_watch_unarmed "H2: residual refusal names the stable refusal"
if [ -n "$dh2r5_b_watcher_pid" ] && dh2r5_wait_dead "$dh2r5_b_watcher_pid"; then
  pass "H2: the genuinely alive orphaned watcher is terminated after the parent refuses"
else
  fail "H2: the genuinely alive orphaned watcher is terminated after the parent refuses (pid $dh2r5_b_watcher_pid still alive)"
fi
record_watcher_pid "$dh2r5_b_watcher_pid"
[ -z "$dh2r5_b_watcher_pid" ] || kill "$dh2r5_b_watcher_pid" 2>/dev/null || true

# H2-B2 (never fuzzy-match): same hang, same coupled ceiling, but this run's
# LAUNCH_SEAT_PS reports the watcher pid's live command line as unrelated to
# "launch-seat.sh watch" (DH2R5_GATE_PS). The recorded pid is genuinely
# alive throughout; watcher_process_matches must refuse to vouch for it, so
# the launcher must never signal it.
DH2R5_C="$TMP/dh2r5-c"
DH2R5_C_HOME="$TMP/dh2r5-c-home"; mkdir -p "$DH2R5_C_HOME"
trust_test_home "$DH2R5_C_HOME"
DH2R5_C_ID=cccccccc-4444-4ccc-8ccc-cccccccccccc
DH2R5_C_MODEL=claude-opus-5-5
DH2R5_C_START="claude --model $DH2R5_C_MODEL"
mkdir -p "$TMP/dh2r5-c-state"
dh2r5_prepare_claude_home "$DH2R5_C_HOME" "$DH2R5_C_ID" "$CWD_DIR"
reset_fakes; rc=0
(
  HOME="$DH2R5_C_HOME" PATH="$BIRTH_BIN:$PATH" \
  STUB_LEDGER_STATE="$TMP/dh2r5-c-state" STUB_HANG_SECONDS=15 \
  LAUNCH_SEAT_PS="$DH2R5_GATE_PS" AUTO_WATCH_SESSION_ID="$DH2R5_C_ID" AUTO_WATCH_MODEL="$DH2R5_C_MODEL" \
  PGREP_READY_ON=2 PGREP_PROCESS_LINE="$DH2R5_C_START" \
  LAUNCH_SEAT_BIRTH_GRACE_SECONDS=1 \
  LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS=1 \
  "$LAUNCH" --kind CHART --harness claude --model "$DH2R5_C_MODEL" \
  --cwd "$CWD_DIR" --brief "$BRIEF" --scratch "$DH2R5_C" --name dh2r5-c \
  --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --ready-timeout 0 \
  >"$DH2R5_C.out" 2>"$DH2R5_C.err"
) &
dh2r5_c_launcher_pid=$!
dh2r5_wait_for_watcher_pid "$DH2R5_C/watch-dh2r5-c/watcher.pid" dh2r5_c_watcher_pid
if [ -n "$dh2r5_c_watcher_pid" ]; then
  pass "H2 gate: fixture recorded a live watcher pid before the parent's window closed"
else
  fail "H2 gate: fixture recorded a live watcher pid before the parent's window closed"
fi
rc=0; wait "$dh2r5_c_launcher_pid" || rc=$?
out=$(cat "$DH2R5_C.out" "$DH2R5_C.err" 2>/dev/null)
assert_rc 2 "$rc" "H2 gate: parent still refuses (its own ps-derived check does not match either)"
if [ -n "$dh2r5_c_watcher_pid" ] && ! dh2r5_wait_dead "$dh2r5_c_watcher_pid"; then
  pass "H2 gate: a live watcher.pid whose command line does not match launch-seat.sh watch is never signaled"
else
  fail "H2 gate: a live watcher.pid whose command line does not match launch-seat.sh watch is never signaled"
fi
record_watcher_pid "$dh2r5_c_watcher_pid"
[ -z "$dh2r5_c_watcher_pid" ] || kill "$dh2r5_c_watcher_pid" 2>/dev/null || true

# Time-boxed burn override receipts. Snapshot is silent on launch stdout.
# Missing dir → explicit none. One file → byte-identical echo. Two active
# files → named refusal before cmux.
reset_fakes
DIR_NONE="$TMP/directive-none"
mkdir -p "$DIR_NONE"
out=$(PGREP_READY_ON=1 PGREP_PROCESS_LINE="$START_LINE" "$LAUNCH" "${base_args[@]}" --scratch "$DIR_NONE")
assert_eq "$START_LINE"$'\n'"LAUNCHED workspace:42 pid=4242 scratch=$DIR_NONE model=openai-codex/gpt-test thinking=high" "$out" "none-directive launch stdout unchanged"
printf 'none\n' >"$TMP/none-expected"
assert_files_equal "$TMP/none-expected" "$DIR_NONE/gh-state/burn-directive" "missing directives dir writes the none token"
assert_eq '{"status": "none"}' "$(python3 -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1]))))' "$DIR_NONE/gh-state/burn-directive.meta")" "none meta is the explicit none status"

DIRECTIVES_ONE="$TMP/directives-one"
mkdir -p "$DIRECTIVES_ONE"
python3 -c 'import json,sys; json.dump({"author":"andrew","reason":"quota_window","issued":"2026-09-24T12:00:00Z","ttl_seconds":3600,"pool_priority":"grok"}, open(sys.argv[1],"w"), indent=2); open(sys.argv[1],"a").write("\n")' "$DIRECTIVES_ONE/override.json"
reset_fakes
SCR_A="$TMP/directive-seat-a"
SCR_B="$TMP/directive-seat-b"
out=$(LAUNCH_SEAT_DIRECTIVES_DIR="$DIRECTIVES_ONE" LAUNCH_SEAT_DIRECTIVE_NOW=2026-09-24T12:30:00Z \
  PGREP_READY_ON=1 PGREP_PROCESS_LINE="$START_LINE" "$LAUNCH" "${base_args[@]}" --scratch "$SCR_A")
assert_eq "$START_LINE"$'\n'"LAUNCHED workspace:42 pid=4242 scratch=$SCR_A model=openai-codex/gpt-test thinking=high" "$out" "active-directive launch stdout unchanged"
assert_files_equal "$DIRECTIVES_ONE/override.json" "$SCR_A/gh-state/burn-directive" "launch receipt echo is byte-identical to the source"
reset_fakes
out=$(LAUNCH_SEAT_DIRECTIVES_DIR="$DIRECTIVES_ONE" LAUNCH_SEAT_DIRECTIVE_NOW=2026-09-24T12:30:00Z \
  PGREP_READY_ON=1 PGREP_PROCESS_LINE="$START_LINE" "$LAUNCH" "${base_args[@]}" --scratch "$SCR_B")
assert_files_equal "$SCR_A/gh-state/burn-directive" "$SCR_B/gh-state/burn-directive" "two launches snapshot identical bytes"
assert_eq "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["content_hash"])' "$SCR_A/gh-state/burn-directive.meta")" \
  "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["content_hash"])' "$SCR_B/gh-state/burn-directive.meta")" \
  "two launches snapshot identical content hashes"

reset_fakes
EXPIRED="$TMP/directive-expired"
mkdir -p "$EXPIRED"
cp "$DIRECTIVES_ONE/override.json" "$EXPIRED/override.json"
EXP_SCRATCH="$TMP/directive-expired-scratch"
out=$(LAUNCH_SEAT_DIRECTIVES_DIR="$EXPIRED" LAUNCH_SEAT_DIRECTIVE_NOW=2026-09-24T13:00:00Z \
  PGREP_READY_ON=1 PGREP_PROCESS_LINE="$START_LINE" "$LAUNCH" "${base_args[@]}" --scratch "$EXP_SCRATCH")
assert_eq "$START_LINE"$'\n'"LAUNCHED workspace:42 pid=4242 scratch=$EXP_SCRATCH model=openai-codex/gpt-test thinking=high" "$out" "expired-directive launch stdout unchanged"
assert_files_equal "$TMP/none-expected" "$EXP_SCRATCH/gh-state/burn-directive" "expired directive resolves to the none token"

DIRECTIVES_TWO="$TMP/directives-two"
mkdir -p "$DIRECTIVES_TWO"
cp "$DIRECTIVES_ONE/override.json" "$DIRECTIVES_TWO/one.json"
python3 -c 'import json,sys; json.dump({"author":"andrew","reason":"human_instruction","issued":"2026-09-24T12:00:00Z","ttl_seconds":3600,"pool_priority":"grok"}, open(sys.argv[1],"w"), indent=2); open(sys.argv[1],"a").write("\n")' "$DIRECTIVES_TWO/two.json"
reset_fakes
CONCURRENT="$TMP/directive-concurrent"
rc=0
out=$(LAUNCH_SEAT_DIRECTIVES_DIR="$DIRECTIVES_TWO" LAUNCH_SEAT_DIRECTIVE_NOW=2026-09-24T12:30:00Z \
  "$LAUNCH" "${base_args[@]}" --scratch "$CONCURRENT" 2>&1) || rc=$?
assert_rc 2 "$rc" "concurrent directives exit 2"
assert_eq burn_directive_concurrent "$out" "concurrent directives name the refusal"
assert_eq 0 "$(wc -l <"$CMUX_LOG" | tr -d ' ')" "concurrent directives make zero cmux calls"

# The default directive home belongs to the launcher harness, not either
# seat's working directory. Exercise a temporary harness so the test never
# writes a directive into the source checkout.
DEFAULT_HARNESS="$TMP/default-directive-harness"
mkdir -p "$DEFAULT_HARNESS/scripts" "$DEFAULT_HARNESS/skills/launch-seat" \
  "$DEFAULT_HARNESS/roadmaps/directives"
cp "$HERE/scripts/launch-seat.sh" "$HERE/scripts/wait-reply.py" \
  "$HERE/scripts/mcp-json-rail.sh" "$HERE/scripts/model-selection.sh" \
  "$HERE/scripts/model-identity.sh" "$HERE/scripts/lane_engine_identity.py" \
  "$HERE/scripts/lane_engine.py" "$HERE/scripts/cmux-calls.sh" "$DEFAULT_HARNESS/scripts/"
mkdir -p "$DEFAULT_HARNESS/skills/_lib"
cp "$HERE/skills/_lib/overrides.py" "$DEFAULT_HARNESS/skills/_lib/"
mkdir -p "$DEFAULT_HARNESS/scripts/lib"
cp "$HERE/scripts/lib/sandbox-envelope.sh" "$DEFAULT_HARNESS/scripts/lib/"
cp "$HERE/skills/launch-seat/burn_directive.py" "$HERE/skills/launch-seat/launch_rows.py" \
  "$DEFAULT_HARNESS/skills/launch-seat/"
python3 -c 'import json,sys; json.dump({"author":"andrew","reason":"quota_window","issued":"2026-09-24T12:00:00Z","ttl_seconds":3600,"pool_priority":"grok"}, open(sys.argv[1],"w"), indent=2); open(sys.argv[1],"a").write("\n")' \
  "$DEFAULT_HARNESS/roadmaps/directives/override.json"
DEFAULT_CWD_A="$TMP/default-cwd-a"
DEFAULT_CWD_B="$TMP/default-cwd-b"
mkdir -p "$DEFAULT_CWD_A" "$DEFAULT_CWD_B"
DEFAULT_SCR_A="$TMP/default-directive-seat-a"
DEFAULT_SCR_B="$TMP/default-directive-seat-b"
default_args_a=(--kind CHART --harness omp --model openai-codex/gpt-test --thinking high --cwd "$DEFAULT_CWD_A" --brief "$BRIEF" --name default-a --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --no-watch)
default_args_b=(--kind CHART --harness omp --model openai-codex/gpt-test --thinking high --cwd "$DEFAULT_CWD_B" --brief "$BRIEF" --name default-b --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --no-watch)
default_start_a="omp --cwd $DEFAULT_CWD_A --model openai-codex/gpt-test --thinking high"
default_start_b="omp --cwd $DEFAULT_CWD_B --model openai-codex/gpt-test --thinking high"
reset_fakes
env -u LAUNCH_SEAT_DIRECTIVES_DIR LAUNCH_SEAT_DIRECTIVE_NOW=2026-09-24T12:30:00Z \
  PGREP_READY_ON=1 PGREP_PROCESS_LINE="$default_start_a" \
  "$DEFAULT_HARNESS/scripts/launch-seat.sh" "${default_args_a[@]}" --scratch "$DEFAULT_SCR_A" >/dev/null
reset_fakes
env -u LAUNCH_SEAT_DIRECTIVES_DIR LAUNCH_SEAT_DIRECTIVE_NOW=2026-09-24T12:30:00Z \
  PGREP_READY_ON=1 PGREP_PROCESS_LINE="$default_start_b" \
  "$DEFAULT_HARNESS/scripts/launch-seat.sh" "${default_args_b[@]}" --scratch "$DEFAULT_SCR_B" >/dev/null
assert_files_equal "$DEFAULT_HARNESS/roadmaps/directives/override.json" \
  "$DEFAULT_SCR_A/gh-state/burn-directive" \
  "default directive home: first seat snapshots the harness-root directive"
assert_files_equal "$DEFAULT_SCR_A/gh-state/burn-directive" \
  "$DEFAULT_SCR_B/gh-state/burn-directive" \
  "default directive home: seats with independent cwd snapshot identical bytes"

# --sandbox: the claude seat execs under `codex sandbox` workspace-write with
# five writable roots, two child env vars and a pinned --session-id. A stub
# codex records its argv and env; a stub pgrep replays the start line the
# launcher typed into the (fake) cmux through that stub, so the readiness
# pattern is matched against the real process argv the launcher produced.
session_id_after_flag() {
  local label="$1" argument
  shift
  EXTRACTED_SESSION_ID=
  while [ "$#" -gt 0 ]; do
    argument="$1"
    shift
    if [ "$argument" = --session-id ]; then
      if [ "$#" -eq 0 ]; then
        fail "$label: --session-id has no following value"
        return
      fi
      EXTRACTED_SESSION_ID="$1"
      return
    fi
  done
  fail "$label: --session-id is absent"
}
SB="$TMP/sandbox"
mkdir -p "$SB/bin" "$SB/home-trusted" "$SB/home-untrusted" "$SB/home-worktree-only" "$SB/home-missing"
git init -q "$SB/repo"
git -C "$SB/repo" -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m init
git -C "$SB/repo" worktree add -q -b sb-wt "$SB/wt"
git -C "$SB/repo" worktree add -q -b sb-flag "$SB/wt --dangerously-skip-permissions x"
git -C "$SB/repo" worktree add -q -b sb-space "$SB/wt with space"
SB_REPO=$(cd "$SB/repo" && pwd -P)
SB_WT=$(cd "$SB/wt" && pwd -P)
SB_SLUG=$(printf '%s' "$SB_WT" | sed 's/[^A-Za-z0-9]/-/g')
printf '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' "$SB_REPO" >"$SB/home-trusted/.claude.json"
printf '{"projects": {"%s": {"hasTrustDialogAccepted": false}}}\n' "$SB_REPO" >"$SB/home-untrusted/.claude.json"
printf '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' "$SB_WT" >"$SB/home-worktree-only/.claude.json"
export CODEX_ARGV_LOG="$SB/codex-argv.log" CODEX_ENV_LOG="$SB/codex-env.log"
NEEDS_LOG="$SB/needs.log"
NEEDS_STUB="$SB/notify-owner.sh"
export NEEDS_LOG
cat >"$NEEDS_STUB" <<'FAKE'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$NEEDS_LOG"
FAKE
cat >"$SB/bin/codex" <<'FAKE'
#!/usr/bin/env bash
printf '%s\n' "$@" >"$CODEX_ARGV_LOG"
printf '%s\n%s\n' "${CLAUDE_SEAT_UNATTENDED-unset}" "${SEAT_SCRATCH-unset}" >"$CODEX_ENV_LOG"
session_id=""
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
  if [ "${args[$i]}" = --session-id ] && [ $((i + 1)) -lt ${#args[@]} ]; then
    session_id=${args[$((i + 1))]}
  fi
done
case "${SB_TRANSCRIPT_MODE:-missing}" in
  grow)
    printf 'first\n' >"$SB_TRANSCRIPT_DIR/$session_id.jsonl"
    (sleep 1; printf 'second\n' >>"$SB_TRANSCRIPT_DIR/$session_id.jsonl") >/dev/null 2>&1 &
    ;;
  static) printf 'first\n' >"$SB_TRANSCRIPT_DIR/$session_id.jsonl" ;;
  missing) ;;
esac
FAKE
cat >"$SB/pgrep" <<'FAKE'
#!/usr/bin/env bash
printf '%s' "$#" >>"$PGREP_LOG"
printf '\t%s' "$@" >>"$PGREP_LOG"
printf '\n' >>"$PGREP_LOG"
[ "$#" -eq 3 ] && [ "$1" = -f ] && [ "$2" = -- ] || exit 1
line=$(awk -F '\t' '$2 == "send" { l = $NF } END { print l }' "$CMUX_LOG")
[ -n "$line" ] || exit 1
env -u CLAUDE_SEAT_UNATTENDED -u SEAT_SCRATCH bash -c "$line" || exit 1
proc="codex $(tr '\n' ' ' <"$CODEX_ARGV_LOG")"
[[ "${proc% }" =~ ^${3}$ ]] || exit 1
printf '%s\n' 4242
FAKE
chmod +x "$SB/bin/codex" "$SB/pgrep" "$NEEDS_STUB"
GNU_STAT_BIN="$SB/gnu-stat-bin"
mkdir -p "$GNU_STAT_BIN"
cat >"$GNU_STAT_BIN/stat" <<'FAKE'
#!/usr/bin/env bash
if [ "${1-}" = -f ] && [ "${2-}" = %z ]; then
  printf '  File: "%s"\n    ID: fixture Namelen: 255 Type: apfs\n' "${3-}"
  exit 1
fi
if [ "${1-}" = -c ] && [ "${2-}" = %s ]; then
  wc -c <"$3" | tr -d ' '
  printf '\n'
  exit 0
fi
exec /usr/bin/stat "$@"
FAKE
chmod +x "$GNU_STAT_BIN/stat"
: >"$NEEDS_LOG"
sandbox_args=(--kind ROLL --harness claude --model claude-opus-5 --cwd "$SB_WT" --brief "$VARIANT_BRIEF" --name sandbox-test --cmux "$FAKE_CMUX" --pgrep "$SB/pgrep" --no-census --no-watch)

reset_fakes
SB_SCRATCH="$SB/scratch-ok"
rc=0
out=$(HOME="$SB/home-trusted" PATH="$SB/bin:$GNU_STAT_BIN:$PATH" LAUNCH_SEAT_SOT_REPOS=fixture-never-shared \
  LAUNCH_SEAT_NEEDS_ANDREW="$NEEDS_STUB" SB_TRANSCRIPT_MODE=grow \
  SB_TRANSCRIPT_DIR="$SB/home-trusted/.claude/projects/$SB_SLUG" \
  "$LAUNCH" "${sandbox_args[@]}" --sandbox --transcript-timeout 2 --scratch "$SB_SCRATCH" 2>&1) || rc=$?
assert_rc 0 "$rc" "--sandbox launch succeeds with a trusted main repo"
SB_SCRATCH_ABS=$(cd "$SB_SCRATCH" && pwd -P)
sb_argv=()
while IFS= read -r sb_line; do sb_argv+=("$sb_line"); done <"$CODEX_ARGV_LOG"
session_id_after_flag "--sandbox argv extraction" "${sb_argv[@]}"
SB_UUID="$EXTRACTED_SESSION_ID"
if [[ "$SB_UUID" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]; then pass "--sandbox mints a uuid --session-id"; else fail "--sandbox session id shape ($SB_UUID)"; fi
SB_ROOTS="[\"$SB_WT\",\"$SB_REPO/.git\",\"$SB/home-trusted/.claude/projects/$SB_SLUG\",\"$SB/home-trusted/.claude/session-env/$SB_UUID\",\"$SB_SCRATCH_ABS\",\"$SB_REPO/.git/worktrees/wt\"]"
expected_sb_argv=$(printf '%s\n' sandbox -c 'sandbox_mode="workspace-write"' -c 'sandbox_workspace_write.network_access=true' \
  -c "sandbox_workspace_write.writable_roots=$SB_ROOTS" -- claude --model claude-opus-5 --name sandbox-test --effort medium --session-id "$SB_UUID")
assert_eq "$expected_sb_argv" "$(cat "$CODEX_ARGV_LOG")" "--sandbox execs claude under codex sandbox with the five base roots plus the worktree git dir"
assert_eq "1"$'\n'"$SB_SCRATCH_ABS" "$(cat "$CODEX_ENV_LOG")" "--sandbox exports CLAUDE_SEAT_UNATTENDED=1 and SEAT_SCRATCH to the child"
assert_not_has "$SB_ROOTS" ".claude.json" "--sandbox roots never name .claude.json"
assert_not_has "$SB_ROOTS" "/memory" "--sandbox roots never name the memory dir"
assert_not_has "$SB_ROOTS" "\"$SB/home-trusted/.claude\"" "--sandbox roots never name ~/.claude as a whole"
[ -d "$SB/home-trusted/.claude/projects/$SB_SLUG" ] && pass "--sandbox pre-creates the transcript dir" || fail "--sandbox transcript dir missing"
[ -d "$SB/home-trusted/.claude/session-env/$SB_UUID" ] && pass "--sandbox pre-creates the session-env dir" || fail "--sandbox session-env dir missing"
assert_eq "projects"$'\n'"session-env" "$(cd "$SB/home-trusted/.claude" && find . -mindepth 1 -maxdepth 1 | sed 's|^\./||' | LC_ALL=C sort)" "--sandbox touches nothing else under ~/.claude"
# The sourced envelope helper yields exactly the codex prefix this launch used
# (the launcher's argv is the same prefix followed by the claude argv).
sb_helper_prefix="$SB/helper-prefix.bin"
(
  HOME="$SB/home-trusted" PATH="$SB/bin:$PATH"
  # shellcheck source=scripts/lib/sandbox-envelope.sh
  source "$HERE/scripts/lib/sandbox-envelope.sh"
  sandbox_envelope_prefix "$SB_WT" "$SB_UUID" "$SB_SCRATCH"
) >"$sb_helper_prefix"
sb_prefix_expected=$(printf '%s\0' codex "${sb_argv[@]:0:8}" | tr '\0' '\n')
assert_eq "$sb_prefix_expected" "$(tr '\0' '\n' <"$sb_helper_prefix")" "sandbox_envelope_prefix matches the codex prefix --sandbox launched with"
assert_eq "--" "${sb_argv[7]}" "--sandbox prefix ends at the -- separator before claude"
assert_has "$out" "LAUNCHED workspace:42 pid=4242" "--sandbox readiness matched the wrapped process"
assert_not_has "$(cat "$CMUX_LOG")" "--dangerously-skip-permissions" "--sandbox never sends the skip-permissions flag"
assert_not_has "$out" launch_seat_transcript_missing "--sandbox growing transcript is accepted"
assert_not_has "$out" 'File:' "--sandbox transcript sizing ignores GNU stat output"
assert_eq 0 "$(wc -l <"$NEEDS_LOG" | tr -d ' ')" "--sandbox growing transcript sends no ping"
assert_eq 0 "$(awk -F '\t' '$2 == "close-workspace" { count++ } END { print count + 0 }' "$CMUX_LOG")" "--sandbox growing transcript keeps the process running"
SB_PATTERN=$(awk -F '\t' 'END { print $NF }' "$PGREP_LOG")

# A missing transcript and a transcript that never grows both refuse, notify
# once, and close the exact workspace. The same timeout flag on a regular
# launch is inert.
reset_fakes
: >"$NEEDS_LOG"
SB_MISSING="$SB/scratch-transcript-missing"
rc=0
out=$(HOME="$SB/home-trusted" PATH="$SB/bin:$PATH" LAUNCH_SEAT_SOT_REPOS=fixture-never-shared \
  LAUNCH_SEAT_NEEDS_ANDREW="$NEEDS_STUB" SB_TRANSCRIPT_MODE=missing \
  SB_TRANSCRIPT_DIR="$SB/home-trusted/.claude/projects/$SB_SLUG" \
  "$LAUNCH" "${sandbox_args[@]}" --sandbox --transcript-timeout 1 --scratch "$SB_MISSING" 2>&1) || rc=$?
assert_rc 2 "$rc" "--sandbox missing transcript exits 2"
assert_has "$out" launch_seat_transcript_missing "--sandbox missing transcript names refusal"
assert_eq 1 "$(wc -l <"$NEEDS_LOG" | tr -d ' ')" "--sandbox missing transcript sends exactly one ping"
assert_eq 1 "$(awk -F '\t' '$2 == "close-workspace" { count++ } END { print count + 0 }' "$CMUX_LOG")" "--sandbox missing transcript stops the process"
assert_eq 1 "$(awk -F '\t' '$10 == "transcript_missing" { count++ } END { print count + 0 }' "$SB_MISSING/launch-ledger.tsv")" "--sandbox missing transcript ledgers exactly one transcript_missing row"
assert_eq "launched"$'\n'"transcript_missing" "$(awk -F '\t' '{ print $10 }' "$SB_MISSING/launch-ledger.tsv")" "--sandbox missing transcript ledger is launched then transcript_missing"
assert_eq "workspace:42" "$(awk -F '\t' '$10 == "transcript_missing" { print $8 }' "$SB_MISSING/launch-ledger.tsv")" "--sandbox transcript_missing row names the closed workspace"
assert_eq 12 "$(awk -F '\t' '$10 == "transcript_missing" { print NF }' "$SB_MISSING/launch-ledger.tsv")" "--sandbox transcript_missing row has the current ledger shape"
assert_eq "launch"$'\n'"watch-unarmed" "$(awk -F '\t' '{ print $2 }' "$SB_MISSING/seat-lifecycle.tsv")" "--sandbox missing transcript lifecycle is launch then watch-unarmed"
assert_eq "workspace:42" "$(awk -F '\t' '$2 == "watch-unarmed" { print $6 }' "$SB_MISSING/seat-lifecycle.tsv")" "--sandbox transcript_missing lifecycle row names the workspace"

# The default transcript window is 90 seconds: with no --transcript-timeout the
# static-transcript poll sleeps once per second, exactly 90 times. The stub
# sleep counts calls and returns at once so the check costs no wall time.
reset_fakes
: >"$NEEDS_LOG"
SB_SLEEP_BIN="$SB/sleep-bin"
mkdir -p "$SB_SLEEP_BIN"
cat >"$SB_SLEEP_BIN/sleep" <<'FAKE'
#!/bin/sh
[ "$1" = 1 ] && printf '1\n' >>"$SB_SLEEP_COUNT"
exit 0
FAKE
chmod +x "$SB_SLEEP_BIN/sleep"
SB_SLEEP_COUNT="$SB/sleep-count"
: >"$SB_SLEEP_COUNT"
SB_DEFAULT_WINDOW="$SB/scratch-transcript-default-window"
rc=0
out=$(HOME="$SB/home-trusted" PATH="$SB_SLEEP_BIN:$SB/bin:$PATH" LAUNCH_SEAT_SOT_REPOS=fixture-never-shared \
  LAUNCH_SEAT_NEEDS_ANDREW="$NEEDS_STUB" SB_TRANSCRIPT_MODE=static SB_SLEEP_COUNT="$SB_SLEEP_COUNT" \
  SB_TRANSCRIPT_DIR="$SB/home-trusted/.claude/projects/$SB_SLUG" \
  "$LAUNCH" "${sandbox_args[@]}" --sandbox --scratch "$SB_DEFAULT_WINDOW" 2>&1) || rc=$?
assert_rc 2 "$rc" "--sandbox default window on a static transcript exits 2"
assert_has "$out" launch_seat_transcript_missing "--sandbox default window names the refusal"
assert_eq 90 "$(wc -l <"$SB_SLEEP_COUNT" | tr -d ' ')" "--sandbox transcript window defaults to 90 seconds"

# Bad --transcript-timeout values refuse before anything launches.
for bad_timeout in 0 abc 1x; do
  reset_fakes
  rc=0
  out=$("$LAUNCH" "${sandbox_args[@]}" --sandbox --transcript-timeout "$bad_timeout" --scratch "$SB/scratch-bad-timeout-$bad_timeout" 2>&1) || rc=$?
  assert_rc 2 "$rc" "--transcript-timeout $bad_timeout exits 2"
  assert_has "$out" launch_seat_timeout_invalid "--transcript-timeout $bad_timeout refuses launch_seat_timeout_invalid"
  assert_eq "launch_seat_timeout_invalid" "$out" "--transcript-timeout $bad_timeout prints only the stable refusal token"
  assert_eq 0 "$(wc -l <"$CMUX_LOG" | tr -d ' ')" "--transcript-timeout $bad_timeout launches nothing"
done

reset_fakes
SB_NO_NOTIFIER="$SB/missing-notify-owner.sh"
SB_MISSING_NOTIFIER="$SB/scratch-transcript-missing-notifier"
rc=0
out=$(HOME="$SB/home-trusted" PATH="$SB/bin:$PATH" LAUNCH_SEAT_SOT_REPOS=fixture-never-shared \
  LAUNCH_SEAT_NEEDS_ANDREW="$SB_NO_NOTIFIER" SB_TRANSCRIPT_MODE=missing \
  SB_TRANSCRIPT_DIR="$SB/home-trusted/.claude/projects/$SB_SLUG" \
  "$LAUNCH" "${sandbox_args[@]}" --sandbox --transcript-timeout 1 --scratch "$SB_MISSING_NOTIFIER" 2>&1) || rc=$?
assert_rc 2 "$rc" "--sandbox missing notifier preserves refusal exit"
assert_has "$out" "launch-seat: notifier is not executable: $SB_NO_NOTIFIER" "--sandbox missing notifier names its path on stderr"
assert_has "$out" launch_seat_transcript_missing "--sandbox missing notifier preserves refusal token"

reset_fakes
: >"$NEEDS_LOG"
SB_STATIC="$SB/scratch-transcript-static"
rc=0
out=$(HOME="$SB/home-trusted" PATH="$SB/bin:$PATH" LAUNCH_SEAT_SOT_REPOS=fixture-never-shared \
  LAUNCH_SEAT_NEEDS_ANDREW="$NEEDS_STUB" SB_TRANSCRIPT_MODE=static \
  SB_TRANSCRIPT_DIR="$SB/home-trusted/.claude/projects/$SB_SLUG" \
  "$LAUNCH" "${sandbox_args[@]}" --sandbox --transcript-timeout 1 --scratch "$SB_STATIC" 2>&1) || rc=$?
assert_rc 2 "$rc" "--sandbox static transcript exits 2"
assert_has "$out" launch_seat_transcript_missing "--sandbox static transcript names refusal"
assert_eq 1 "$(wc -l <"$NEEDS_LOG" | tr -d ' ')" "--sandbox static transcript sends exactly one ping"
assert_eq 1 "$(awk -F '\t' '$2 == "close-workspace" { count++ } END { print count + 0 }' "$CMUX_LOG")" "--sandbox static transcript stops the process"

reset_fakes
: >"$NEEDS_LOG"
NON_SANDBOX="$SB/scratch-non-sandbox"
rc=0
out=$(LAUNCH_SEAT_NEEDS_ANDREW="$NEEDS_STUB" PGREP_READY_ON=1 PGREP_PROCESS_LINE="$START_LINE" \
  "$LAUNCH" "${base_args[@]}" --transcript-timeout 1 --scratch "$NON_SANDBOX" 2>&1) || rc=$?
assert_rc 0 "$rc" "non-sandbox launch ignores transcript check"
assert_not_has "$out" launch_seat_transcript_missing "non-sandbox launch has no transcript refusal"
assert_eq 0 "$(wc -l <"$NEEDS_LOG" | tr -d ' ')" "non-sandbox launch sends no transcript ping"
assert_eq 0 "$(awk -F '\t' '$2 == "close-workspace" { count++ } END { print count + 0 }' "$CMUX_LOG")" "non-sandbox launch is not stopped by transcript check"

# The widened readiness pattern accepts the wrapper parent and the claude child
# and rejects look-alikes.
sb_match() { [[ "$1" =~ ^${SB_PATTERN}$ ]]; }
SB_PARENT="codex ${expected_sb_argv//$'\n'/ }"
if sb_match "$SB_PARENT"; then pass "readiness pattern matches the codex wrapper parent"; else fail "readiness pattern vs wrapper parent"; fi
if sb_match "/opt/homebrew/bin/codex ${expected_sb_argv//$'\n'/ }"; then pass "readiness pattern matches a path-qualified codex parent"; else fail "readiness pattern vs path-qualified parent"; fi
if sb_match "claude --model claude-opus-5 --name sandbox-test --session-id $SB_UUID"; then pass "readiness pattern matches the bare claude child"; else fail "readiness pattern vs claude child"; fi
if sb_match "codex sandbox -c x -- other --model claude-opus-5"; then fail "readiness pattern matched a non-claude wrapped command"; else pass "readiness pattern rejects a non-claude wrapped command"; fi
if sb_match "prefix $SB_PARENT"; then fail "readiness pattern matched a prefixed wrapper"; else pass "readiness pattern rejects a prefixed wrapper"; fi
if sb_match "claude --model claude-opus-5x --session-id $SB_UUID"; then fail "readiness pattern matched a different model"; else pass "readiness pattern rejects a different model"; fi

# Untrusted main repo: refused before cmux and before any directory exists.
for sb_home in home-untrusted home-worktree-only home-missing; do
  reset_fakes; rc=0
  out=$(HOME="$SB/$sb_home" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --sandbox --scratch "$SB/scratch-$sb_home" 2>&1) || rc=$?
  assert_rc 2 "$rc" "--sandbox untrusted ($sb_home) exits 2"
  if [ "$sb_home" = home-worktree-only ]; then
    assert_eq "launch_seat_sandbox_untrusted_repo" "$out" "--sandbox untrusted ($sb_home) refusal exact"
  else
    assert_eq "Trust this folder before launching: $SB_WT"$'\n'"use --worktree <repo-checkout>:<new-path>"$'\n'"launch_seat_trust_missing" "$out" "--sandbox untrusted ($sb_home) refusal exact"
  fi
  if [ ! -s "$CMUX_LOG" ] && [ ! -e "$SB/$sb_home/.claude" ]; then pass "--sandbox untrusted ($sb_home) has no side effects"; else fail "--sandbox untrusted ($sb_home) side effects"; fi
done
# The trust check runs before a new worktree is created.
reset_fakes; rc=0
out=$(HOME="$SB/home-untrusted" PATH="$SB/bin:$PATH" "$LAUNCH" --kind ROLL --harness claude --model claude-opus-5 --worktree "$SB/repo:$SB/never-created" --brief "$VARIANT_BRIEF" --name sandbox-wt --cmux "$FAKE_CMUX" --pgrep "$SB/pgrep" --no-census --no-watch --sandbox --scratch "$SB/scratch-never" 2>&1) || rc=$?
assert_rc 2 "$rc" "--sandbox untrusted --worktree exits 2"
if [ ! -e "$SB/never-created" ]; then pass "--sandbox untrusted refusal creates no worktree"; else fail "--sandbox untrusted created a worktree"; fi

# --sandbox is a claude-harness flag.
run_refusal "sandbox on omp" launch_seat_sandbox_harness_invalid "${base_args[@]}" --sandbox --scratch "$SB/scratch-omp"

# The forbidden-flag check still runs under --sandbox; roots that cannot be
# rendered into the pattern refuse by their own token.
reset_fakes; rc=0
out=$(HOME="$SB/home-trusted" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --cwd "$SB/wt --dangerously-skip-permissions x" --sandbox --dry-run --scratch "$SB/scratch-flag" 2>&1) || rc=$?
assert_rc 2 "$rc" "--sandbox composed forbidden flag exits 2"
assert_eq "launch_seat_forbidden_flag" "$out" "--sandbox composed forbidden flag refusal exact"
reset_fakes; rc=0
out=$(HOME="$SB/home-trusted" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --cwd "$SB/wt with space" --sandbox --dry-run --scratch "$SB/scratch-space" 2>&1) || rc=$?
assert_rc 2 "$rc" "--sandbox root with whitespace exits 2"
assert_eq "launch_seat_process_pattern_unrepresentable" "$out" "--sandbox root with whitespace refusal exact"

# Dry-run prints the wrapped start line and the directory pre-creation without
# creating either directory.
reset_fakes; rc=0
mkdir -p "$SB/home-missing-dry"
cp "$SB/home-trusted/.claude.json" "$SB/home-missing-dry/.claude.json"
sb_path_uuid=00000000-0000-4000-8000-000000000000
sb_dry_scratch="$SB/$sb_path_uuid/scratch-dry"
out=$(HOME="$SB/home-missing-dry" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --sandbox --dry-run --scratch "$sb_dry_scratch" 2>&1) || rc=$?
assert_rc 0 "$rc" "--sandbox dry-run succeeds"
assert_has "$out" "DRY-RUN mkdir -p $SB/home-missing-dry/.claude/projects/$SB_SLUG $SB/home-missing-dry/.claude/session-env/" "--sandbox dry-run prints the pre-creation"
assert_has "$out" "CLAUDE_SEAT_UNATTENDED=1 SEAT_SCRATCH=" "--sandbox dry-run start line carries both env vars"
if [ ! -e "$SB/home-missing-dry/.claude" ] && [ ! -s "$CMUX_LOG" ]; then pass "--sandbox dry-run creates no state dirs and calls no cmux"; else fail "--sandbox dry-run side effects"; fi
# Equivalence: the codex prefix on the dry-run start line is exactly the
# NUL-separated output of sandbox_envelope_prefix for the same worktree,
# session id and scratch (one composition, no drift between the two paths).
sb_dry_line=$(printf '%s\n' "$out" | grep '^CLAUDE_SEAT_UNATTENDED=1 ')
eval "sb_dry_argv=($sb_dry_line)"
session_id_after_flag "--sandbox dry-run argv extraction" "${sb_dry_argv[@]}"
sb_dry_uuid="$EXTRACTED_SESSION_ID"
if [[ "$sb_dry_uuid" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]; then pass "--sandbox dry-run session id has UUID shape"; else fail "--sandbox dry-run session id shape ($sb_dry_uuid)"; fi
if [ "$sb_dry_uuid" != "$sb_path_uuid" ]; then pass "--sandbox dry-run extracts the --session-id value instead of a path UUID"; else fail "--sandbox dry-run extracted the path UUID instead of the --session-id value"; fi
sb_dry_launch_prefix="$SB/dry-launch-prefix.bin"
printf '%s\0' "${sb_dry_argv[@]:2:9}" >"$sb_dry_launch_prefix"
sb_dry_helper_prefix="$SB/dry-helper-prefix.bin"
(
  HOME="$SB/home-missing-dry" PATH="$SB/bin:$PATH"
  source "$HERE/scripts/lib/sandbox-envelope.sh"
  sandbox_envelope_prefix "$SB_WT" "$sb_dry_uuid" "$sb_dry_scratch"
) >"$sb_dry_helper_prefix"
if cmp -s "$sb_dry_launch_prefix" "$sb_dry_helper_prefix" && [ -s "$sb_dry_helper_prefix" ]; then pass "--sandbox dry-run prefix equals sandbox_envelope_prefix byte for byte"; else fail "--sandbox dry-run prefix differs from sandbox_envelope_prefix"; fi

# A dry-run for a not-yet-created linked worktree previews exactly the roots
# the real launch renders after creating it (the worktree's own git dir is the
# sixth root in both).
reset_fakes; rc=0
sb_new_dest="$SB/dry-new-wt"
git -C "$SB/repo" update-ref refs/remotes/origin/main HEAD
out=$(HOME="$SB/home-missing-dry" PATH="$SB/bin:$PATH" "$LAUNCH" --kind ROLL --harness claude --model claude-opus-5 --worktree "$SB_REPO:$sb_new_dest" --brief "$VARIANT_BRIEF" --name sandbox-dry-wt --cmux "$FAKE_CMUX" --pgrep "$SB/pgrep" --no-census --no-watch --sandbox --dry-run --scratch "$SB/scratch-dry-wt" 2>&1) || rc=$?
assert_rc 0 "$rc" "--sandbox --worktree dry-run for an absent destination succeeds"
if [ ! -e "$sb_new_dest" ]; then pass "--sandbox --worktree dry-run creates no worktree"; else fail "--sandbox --worktree dry-run created the worktree"; fi
sb_new_line=$(printf '%s\n' "$out" | grep '^CLAUDE_SEAT_UNATTENDED=1 ')
eval "sb_new_argv=($sb_new_line)"
session_id_after_flag "--sandbox new-worktree argv extraction" "${sb_new_argv[@]}"
sb_new_uuid="$EXTRACTED_SESSION_ID"
if [[ "$sb_new_uuid" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]; then pass "--sandbox new-worktree dry-run session id has UUID shape"; else fail "--sandbox new-worktree dry-run session id shape ($sb_new_uuid)"; fi
sb_new_dry_prefix="$SB/dry-new-prefix.bin"
printf '%s\0' "${sb_new_argv[@]:2:9}" >"$sb_new_dry_prefix"
git -C "$SB/repo" worktree add -q -b sb-dry-new "$sb_new_dest"
sb_new_real_prefix="$SB/real-new-prefix.bin"
(
  HOME="$SB/home-missing-dry" PATH="$SB/bin:$PATH"
  source "$HERE/scripts/lib/sandbox-envelope.sh"
  sandbox_envelope_prefix "$sb_new_dest" "$sb_new_uuid" "$SB/scratch-dry-wt"
) >"$sb_new_real_prefix"
if cmp -s "$sb_new_dry_prefix" "$sb_new_real_prefix" && [ -s "$sb_new_real_prefix" ]; then pass "--sandbox --worktree dry-run roots equal the roots rendered once the worktree exists"; else fail "--sandbox --worktree dry-run roots differ from the real launch's"; fi
case "$(tr '\0' '\n' <"$sb_new_dry_prefix")" in
  *"\"$SB_REPO/.git/worktrees/dry-new-wt\""*) pass "--sandbox --worktree dry-run previews the new worktree's git dir root" ;;
  *) fail "--sandbox --worktree dry-run omits the new worktree's git dir root" ;;
esac

# Main repo root for a --separate-git-dir repo is its worktree, never the
# metadata dir; a trust entry keyed on the metadata dir does not admit it.
git init -q --separate-git-dir "$SB/sepmeta" "$SB/sepwork"
git -C "$SB/sepwork" -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m init
SB_SEP=$(cd "$SB/sepwork" && pwd -P)
SB_SEPMETA=$(cd "$SB/sepmeta" && pwd -P)
git --git-dir="$SB_SEPMETA" config core.worktree "$SB_SEP"
git -C "$SB/sepwork" worktree add -q -b sep-wt "$SB/sepwt"
mkdir -p "$SB/home-sep-ok" "$SB/home-sep-meta"
printf '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' "$SB_SEP" >"$SB/home-sep-ok/.claude.json"
printf '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' "$SB_SEPMETA" >"$SB/home-sep-meta/.claude.json"
# A linked worktree of the separate-git-dir repo resolves to the worktree
# root and is admitted by the trust entry for that root.
reset_fakes; rc=0
out=$(HOME="$SB/home-sep-ok" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --cwd "$SB/sepwt" --sandbox --dry-run --scratch "$SB/scratch-sep" 2>&1) || rc=$?
assert_rc 0 "$rc" "--sandbox accepts a separate-git-dir repo trusted at its worktree root"
# The main checkout passes the trust check (its root is the worktree, not the
# metadata dir) and is then stopped by the memory-dir rule, not the trust rule.
reset_fakes; rc=0
out=$(HOME="$SB/home-sep-ok" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --cwd "$SB/sepwork" --sandbox --dry-run --scratch "$SB/scratch-sep" 2>&1) || rc=$?
assert_eq "launch_seat_sandbox_forbidden_root" "$out" "--sandbox separate-git-dir main checkout is trusted at its worktree root"
# A trust entry keyed on the metadata dir admits neither.
for sb_cwd in "$SB/sepwork" "$SB/sepwt"; do
  reset_fakes; rc=0
  out=$(HOME="$SB/home-sep-meta" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --cwd "$sb_cwd" --sandbox --dry-run --scratch "$SB/scratch-sep" 2>&1) || rc=$?
  assert_rc 2 "$rc" "--sandbox refuses a trust entry keyed on the metadata dir ($sb_cwd)"
  assert_eq "Trust this folder before launching: $sb_cwd"$'\n'"use --worktree <repo-checkout>:<new-path>"$'\n'"launch_seat_trust_missing" "$out" "--sandbox metadata-dir trust refusal exact ($sb_cwd)"
done

# No root may be, contain, or sit inside ~/.claude, ~/.claude.json or the
# project's memory dir.
mkdir -p "$SB/home-fc"
git init -q "$SB/home-fc/.claude"
SB_FC_CLAUDE=$(cd "$SB/home-fc/.claude" && pwd -P)
printf '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' "$SB_FC_CLAUDE" >"$SB/home-fc/.claude.json"
reset_fakes; rc=0
out=$(HOME="$SB/home-fc" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --cwd "$SB_FC_CLAUDE" --sandbox --dry-run --scratch "$SB/scratch-fc" 2>&1) || rc=$?
assert_rc 2 "$rc" "--sandbox refuses a worktree equal to ~/.claude"
assert_eq "launch_seat_sandbox_forbidden_root" "$out" "--sandbox worktree=~/.claude refusal exact"
mkdir -p "$SB/home-fm"
git init -q "$SB/repo-fm"
git -C "$SB/repo-fm" -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m init
SB_FM=$(cd "$SB/repo-fm" && pwd -P)
SB_FM_MEM="$SB/home-fm/.claude/projects/$(printf '%s' "$SB_FM" | sed 's/[^A-Za-z0-9]/-/g')/memory"
mkdir -p "$SB_FM_MEM"
git -C "$SB/repo-fm" worktree add -q -b fm-wt "$SB_FM_MEM/wt"
printf '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' "$SB_FM" >"$SB/home-fm/.claude.json"
reset_fakes; rc=0
out=$(HOME="$SB/home-fm" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --cwd "$SB_FM_MEM/wt" --sandbox --dry-run --scratch "$SB/scratch-fm" 2>&1) || rc=$?
assert_rc 2 "$rc" "--sandbox refuses a worktree inside the memory dir"
assert_eq "launch_seat_sandbox_forbidden_root" "$out" "--sandbox worktree-in-memory refusal exact"
reset_fakes; rc=0
out=$(HOME="$SB/home-fm" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --cwd "$SB_FM" --sandbox --dry-run --scratch "$SB/scratch-fm2" 2>&1) || rc=$?
assert_rc 2 "$rc" "--sandbox refuses a slug dir that contains the memory dir (launch from the main checkout)"
assert_eq "launch_seat_sandbox_forbidden_root" "$out" "--sandbox slug-contains-memory refusal exact"

# A root strictly inside ~/.claude (other than the slug and session-env dirs)
# is refused; the ordinary linked-worktree case stays accepted.
mkdir -p "$SB/home-fi"
git init -q "$SB/repo-fi"
git -C "$SB/repo-fi" -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m init
SB_FI=$(cd "$SB/repo-fi" && pwd -P)
printf '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' "$SB_FI" >"$SB/home-fi/.claude.json"
mkdir -p "$SB/home-fi/.claude/cache" "$SB/home-fi/.claude/other"
git -C "$SB/repo-fi" worktree add -q -b fi-wt "$SB/home-fi/.claude/other/wt"
git -C "$SB/repo-fi" worktree add -q -b fi-ok "$SB/wt-fi-ok"
reset_fakes; rc=0
out=$(HOME="$SB/home-fi" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --cwd "$SB/wt-fi-ok" --sandbox --dry-run --scratch "$SB/home-fi/.claude/cache" 2>&1) || rc=$?
assert_rc 2 "$rc" "--sandbox refuses a scratch inside ~/.claude"
assert_eq "launch_seat_sandbox_forbidden_root" "$out" "--sandbox scratch-in-~/.claude refusal exact"
reset_fakes; rc=0
out=$(HOME="$SB/home-fi" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --cwd "$SB/home-fi/.claude/other/wt" --sandbox --dry-run --scratch "$SB/scratch-fi" 2>&1) || rc=$?
assert_rc 2 "$rc" "--sandbox refuses a worktree inside ~/.claude"
assert_eq "launch_seat_sandbox_forbidden_root" "$out" "--sandbox worktree-in-~/.claude refusal exact"
reset_fakes; rc=0
out=$(HOME="$SB/home-fi" PATH="$SB/bin:$PATH" "$LAUNCH" "${sandbox_args[@]}" --cwd "$SB/wt-fi-ok" --sandbox --dry-run --scratch "$SB/scratch-fi" 2>&1) || rc=$?
assert_rc 0 "$rc" "--sandbox accepts an ordinary linked worktree (slug and session-env dirs under ~/.claude)"

# Isolated watcher_process_matches fixtures (DI21). Own process, own ps stub.
isolated_rc=0
bash "$HERE/test-watcher-process-matches.sh" || isolated_rc=$?
assert_rc 0 "$isolated_rc" "isolated watcher_process_matches suite"
isolated_rc=0
bash "$HERE/test-quote-word.sh" || isolated_rc=$?
assert_rc 0 "$isolated_rc" "isolated quote_word suite"
# A fresh launch's ROWS claims (the brief's ROWS line or --rows): launcher-level
# cases with their own fakes, dummy seat processes and scratch ledgers.
isolated_rc=0
bash "$HERE/skills/launch-seat/tests/launch-rows-cases.sh" || isolated_rc=$?
assert_rc 0 "$isolated_rc" "isolated launch-rows cases suite"

if [ "$FAILURES" -ne 0 ]; then
  printf 'RESULT: %s TESTS FAILED\n' "$FAILURES"
  exit 1
fi
printf 'ALL TESTS PASSED\n'
