#!/usr/bin/env bash
# test-lane-launch.sh — --dry-run argv, ledger row, confinement-gate refusals
# for scripts/lane-launch.sh via PATH shims; never a live codex, omp, or git process.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
SCRIPT="${LANE_LAUNCH_SCRIPT:-$ROOT/scripts/lane-launch.sh}"
WAIT="$ROOT/scripts/wait-lane"
CATALOG_FIXTURE="$HERE/fixtures/lane-launch-models.json"
COMPLETED_FIXTURE="$HERE/fixtures/lane-result-completed.jsonl"
BARE_COMPLETED_FIXTURE="$HERE/fixtures/lane-result-synthetic-bare-completed.jsonl"
EMPTY_RESULT_FIXTURE="$HERE/fixtures/lane-result-empty.jsonl"
WAITING_FIXTURE="$HERE/fixtures/lane-result-waiting.jsonl"
MALFORMED_FIXTURE="$HERE/fixtures/lane-result-malformed.jsonl"
NONTERMINAL_FIXTURE="$HERE/fixtures/lane-result-nonterminal.jsonl"
AGENT_END_NONTERMINAL_FIXTURE="$HERE/fixtures/lane-result-agent-end-nonterminal.jsonl"
ERROR_FIXTURE="$HERE/fixtures/lane-result-error.jsonl"
ABORTED_FIXTURE="$HERE/fixtures/lane-result-aborted.jsonl"
UNATTRIBUTED_FIXTURE="$HERE/fixtures/lane-result-model-unattributed.jsonl"
export LANE_LAUNCH_MODELS_JSON="$CATALOG_FIXTURE"
# The spawn row names the calling seat's session; keep the runner's own out.
unset CLAUDE_SESSION_ID CLAUDE_CODE_SESSION_ID
PARENT_UUID="0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
ENV_UUID="11111111-2222-4333-8444-555555555555"

# Keep checker stubs outside every tested worktree and every workspace temp
# grant. .pytest_cache is already ignored, including on a failed run.
SOURCE_ROOT="$ROOT"
TMP=""
PRIVATE_TMP_TARGET=""
CHECK_DIR=""
cleanup() {
  local dir
  for dir in "$TMP" "$PRIVATE_TMP_TARGET" "$CHECK_DIR"; do
    [ -z "$dir" ] && continue
    [ ! -d "$dir" ] || find "$dir" -depth -delete
  done
}
trap cleanup EXIT
mkdir -p "$SOURCE_ROOT/.pytest_cache" || { echo "FAIL: cannot create checker fixture parent" >&2; exit 1; }
CHECK_DIR=$(mktemp -d "$SOURCE_ROOT/.pytest_cache/lane-launch-checkers.XXXXXX") || {
  echo "FAIL: cannot create checker fixture folder" >&2
  exit 1
}
ROOT="$CHECK_DIR/worktree"
mkdir "$ROOT"
RC_WT="$ROOT/return-check-wt"

python3 -m pytest -q -p no:cacheprovider "$HERE/test_lane_stop.py"
python3 "$HERE/test_model_selection.py"
python3 "$HERE/test_lane_launch_work_kind.py"

TMP_BASE="${TMPDIR:-$(python3 -c 'import tempfile; print(tempfile.gettempdir())')}"
TMP="$(mktemp -d "${TMP_BASE%/}/test-lane-launch.XXXXXX")"
TMP="$(cd "$TMP" && pwd -P)"
PRIVATE_TMP_BASE=/tmp
case "$OSTYPE" in darwin*) PRIVATE_TMP_BASE=/private/tmp ;; esac
PRIVATE_TMP_TARGET="$(mktemp -d "$PRIVATE_TMP_BASE/test-lane-launch-target.XXXXXX")"
PRIVATE_TMP_ROOT="$(cd "$PRIVATE_TMP_BASE" && pwd -P)"

FAILURES=0
pass() { echo "PASS: $1"; }
fail() { echo "FAIL: AssertionError: $1"; FAILURES=$((FAILURES + 1)); }
assert_rc() { local want="$1" got="$2" label="$3"; if [ "$want" -eq "$got" ]; then pass "$label"; else fail "$label (wanted $want, got $got)"; fi; }
assert_has() { local text="$1" needle="$2" label="$3"; case "$text" in *"$needle"*) pass "$label" ;; *) fail "$label (missing [$needle] in [$text])" ;; esac; }
assert_eq() { local want="$1" got="$2" label="$3"; if [ "$want" = "$got" ]; then pass "$label"; else fail "$label (wanted [$want], got [$got])"; fi; }

HOME="$TMP/home"
mkdir -p "$HOME"
mkdir -p "$HOME/.claude/hooks"
# The pinned scratch adapter, declared in this HOME. The git stub below passes
# calls on its folder through to the real git, which verifies it.
XDG_CONFIG_HOME="$HOME/.config"
export XDG_CONFIG_HOME
ENGINE_DIR="$TMP/engine"
python3 "$SOURCE_ROOT/scripts/lanes/tests/usage_engine_setup.py" "$ENGINE_DIR" "$XDG_CONFIG_HOME" "$HOME"
python3 "$SOURCE_ROOT/scripts/lanes/tests/usage_engine_setup.py" baseline "$XDG_CONFIG_HOME"
HOOK="$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs"
BIN="$TMP/bin"
mkdir -p "$BIN"
SHIM_LOG="$TMP/shim.log"
# The pick line reads the pool meter with `omp usage`; those reads are logged
# apart from SHIM_LOG so "never launches omp" keeps meaning a model launch.
METER_LOG="$TMP/meter.log"
MV_LOG="$TMP/mv.log"
CONFIG_LOG="$TMP/config.log"
: > "$CONFIG_LOG"
: > "$MV_LOG"
: > "$SHIM_LOG"
: > "$METER_LOG"
REAL_MV=$(command -v mv)
# The stubs write the lane's hand-back through this helper. The launcher counts a
# hand-back as the run's own only when its mtime is not before the run's start,
# and a file system stamps mtime from a clock that can trail time.time() by a
# tick, so a stub that writes at once can look older than the start. The helper
# rewrites until the stamped mtime is not before a clock reading taken at the
# stub (which is itself after the start), failing loudly at a bounded deadline.
WRITE_HANDBACK_HELPER="$TMP/write-handback.sh"
cat > "$WRITE_HANDBACK_HELPER" <<'HBEOF'
#!/usr/bin/env bash
path=$1
content=$(cat)
floor=$(python3 -I -c 'import time; print(time.time())')
tries=0
while :; do
  printf '%s\n' "$content" > "$path"
  if python3 -I -c 'import os, sys; sys.exit(0 if os.stat(sys.argv[1]).st_mtime >= float(sys.argv[2]) else 1)' "$path" "$floor"; then
    exit 0
  fi
  tries=$((tries + 1))
  if [ "$tries" -ge 500 ]; then
    echo "write-handback: mtime of $path never reached the stub start time" >&2
    exit 1
  fi
  sleep 0.01
done
HBEOF
cat > "$BIN/codex" <<EOF
#!/usr/bin/env bash
printf '%s\n' "codex \$*" >> "$SHIM_LOG"
case "\$*" in
  *lane-probe*)
    [ -z "\${LANE_TEST_PROBE_MARKER:-}" ] || : > "\$LANE_TEST_PROBE_MARKER"
    # LANE_TEST_PROBE_CWD_LOG records whether the probe's -C dir (argv 3) exists.
    [ -z "\${LANE_TEST_PROBE_CWD_LOG:-}" ] || { if [ -d "\$3" ]; then echo present; else echo absent; fi; } > "\$LANE_TEST_PROBE_CWD_LOG"
    case "\${LANE_PROBE_MODE:-confined}" in
      unconfined)
        echo "probe_exit=0"
        exit 0
        ;;
      fail)
        echo "sandbox could not start" >&2
        exit 1
        ;;
      wt-writable)
        printf '%s\n' probe_exit=1 wt_probe_exit=0 common_probe_exit=1
        exit 0
        ;;
      common-writable)
        printf '%s\n' probe_exit=1 wt_probe_exit=1 common_probe_exit=0
        exit 0
        ;;
      wt-unreported)
        printf '%s\n' probe_exit=1 common_probe_exit=1
        exit 0
        ;;
      *)
        printf '%s\n' probe_exit=1 wt_probe_exit=1 common_probe_exit=1
        exit 0
        ;;
    esac
    ;;
  *)
    if [ -n "\${LANE_TEST_REQUIRED_HEAD_RECORD:-}" ]; then
      [ "\$(cat "\$LANE_TEST_REQUIRED_HEAD_RECORD")" = aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa ] || exit 97
    fi
    json_mode=0
    config_path=""
    omp_cwd_arg=""
    while [ "\$#" -gt 0 ]; do
      if [ "\$1" = --mode ] && [ "\${2:-}" = json ] || [ "\$1" = --mode=json ]; then
        json_mode=1
      fi
      if [ "\$1" = --config ] && [ -n "\${2:-}" ]; then
        config_path="\$2"
      fi
      if [ "\$1" = --cwd ] && [ -n "\${2:-}" ]; then
        omp_cwd_arg="\$2"
      fi
      shift
    done
    if [ "\$json_mode" -eq 1 ]; then
      # LANE_TEST_CWD_LOG: one line per lane launch naming omp's --cwd, whether
      # it is a directory, a symlink or missing, and its entry count then.
      if [ -n "\${LANE_TEST_CWD_LOG:-}" ]; then
        if [ -L "\$omp_cwd_arg" ]; then cwd_state=symlink
        elif [ -d "\$omp_cwd_arg" ]; then cwd_state=dir
        else cwd_state=missing; fi
        cwd_entries=\$(find "\$omp_cwd_arg" -mindepth 1 -maxdepth 1 2>/dev/null | wc -l | tr -d ' ')
        printf 'cwd=%s state=%s entries=%s\n' "\$omp_cwd_arg" "\$cwd_state" "\$cwd_entries" >> "\$LANE_TEST_CWD_LOG"
      fi
      [ -z "\$config_path" ] || cat "\$config_path" >> "$CONFIG_LOG"
      [ -z "\${LANE_TEST_RUN_MARKER:-}" ] || : > "\$LANE_TEST_RUN_MARKER"
      [ -z "\${LANE_TEST_DELAY:-}" ] || sleep "\$LANE_TEST_DELAY"
      [ -z "\${LANE_TEST_LANE_HOOK:-}" ] || bash "\$LANE_TEST_LANE_HOOK"
      [ -z "\${LANE_TEST_HEAD_MOVED_MARKER:-}" ] || : > "\$LANE_TEST_HEAD_MOVED_MARKER"
      [ -z "\${LANE_TEST_APPEND_MARKER_TO:-}" ] || printf 'ROUND KIND: evidence-only\\n' >> "\$LANE_TEST_APPEND_MARKER_TO"
      [ -z "\${LANE_TEST_WRITE_HANDBACK:-}" ] || printf 'STATUS: DONE\\nfiles changed: none\\n' | bash "$WRITE_HANDBACK_HELPER" "\$LANE_TEST_WRITE_HANDBACK" || exit 97
      # A build hand-back is written during the lane, after the launcher's
      # pre-launch snapshot; LANE_TEST_HANDBACK_TEXT replaces the default text.
      [ -z "\${LANE_TEST_HANDBACK_TEXT:-}" ] || printf '%s\\n' "\$LANE_TEST_HANDBACK_TEXT" | bash "$WRITE_HANDBACK_HELPER" "\$LANE_TEST_WRITE_HANDBACK" || exit 97
      cat "\${LANE_TEST_OUTPUT_FILE:-$COMPLETED_FIXTURE}"
      if [ "\${LANE_TEST_BACKGROUND_EVENT:-0}" = 1 ]; then
        echo '{"type":"message_start","message":{"role":"toolResult","toolName":"bash","content":[{"type":"text","text":"Backgrounded as job bg_test; result will be delivered automatically."}],"details":{"async":{"state":"running","jobId":"bg_test","type":"bash"}}}}'
      fi
      if [ "\${LANE_TEST_BACKGROUND_EVENT_OFFSET:-0}" = 1 ]; then
        echo '{"type":"message_start","message":{"role":"toolResult","toolName":"bash","content":[{"type":"text","text":"ordinary output"},{"type":"text","text":"Backgrounded as job bg_offset; result will be delivered automatically."}],"details":{"async":{"state":"running","jobId":"bg_offset","type":"bash"}}}}'
      fi
    else
      printf 'Working...\nlane completed\n'
    fi
    if [ -n "\${LANE_TEST_EXIT_STATUS_FILE:-}" ]; then
      exit "\$(cat "\$LANE_TEST_EXIT_STATUS_FILE")"
    fi
    exit "\${LANE_EXIT:-0}"
esac
EOF
chmod +x "$BIN/codex"
cat > "$BIN/mv" <<EOF
#!/usr/bin/env bash
printf '%s\t%s\t%s\n' "\${1:-}" "\${2:-}" "\${3:-}" >> "$MV_LOG"
exec "$REAL_MV" "\$@"
EOF
chmod +x "$BIN/mv"
REAL_MKTEMP=$(command -v mktemp)
cat > "$BIN/mktemp" <<EOF
#!/usr/bin/env bash
# LANE_TEST_MKTEMP_MODE plants what the launcher's start-directory mktemp
# (a cwd-XXXXXXXX template) returns: symlink, a symlink to an empty directory;
# nonempty, a new directory already holding a file. Every other call is the
# real mktemp.
# LANE_TEST_MKTEMP_ON_CWD names a script that runs just before a start-directory
# mktemp, so a test can change the engine's declaration between two launch calls.
case "\${2:-}" in
  */cwd-XXXXXXXX) [ -z "\${LANE_TEST_MKTEMP_ON_CWD:-}" ] || bash "\$LANE_TEST_MKTEMP_ON_CWD" ;;
esac
case "\${LANE_TEST_MKTEMP_MODE:-}:\${2:-}" in
  symlink:*/cwd-XXXXXXXX)
    planted="\${2%XXXXXXXX}planted"
    mkdir -p "\$LANE_TEST_MKTEMP_TARGET"
    ln -s "\$LANE_TEST_MKTEMP_TARGET" "\$planted"
    printf '%s\n' "\$planted"
    exit 0
    ;;
  nonempty:*/cwd-XXXXXXXX)
    made=\$("$REAL_MKTEMP" "\$@") || exit 1
    : > "\$made/planted"
    printf '%s\n' "\$made"
    exit 0
    ;;
esac
exec "$REAL_MKTEMP" "\$@"
EOF
chmod +x "$BIN/mktemp"
cat > "$BIN/omp" <<EOF
#!/usr/bin/env bash
if [ "\$#" -eq 1 ] && [ "\$1" = usage ]; then
  printf '%s\n' "omp usage" >> "$METER_LOG"
  exit 1
fi
printf '%s\n' "omp \$*" >> "$SHIM_LOG"
if [ "\$#" -eq 2 ] && [ "\$1" = models ] && [ "\$2" = --json ]; then
  cat "$CATALOG_FIXTURE"
  exit 0
fi
echo "shim: unexpected live call: omp" >&2
exit 97
EOF
chmod +x "$BIN/omp"
REAL_PYTHON3=$(command -v python3)
cat > "$BIN/python3" <<EOF
#!/usr/bin/env bash
# LANE_TEST_UNVERIFIED_STATUS makes only the lane_process "unverified" call exit
# with that status; every other call runs the real interpreter.
case "\$*" in
  *lane_process.py*unverified*)
    [ -z "\${LANE_TEST_UNVERIFIED_STATUS:-}" ] || exit "\$LANE_TEST_UNVERIFIED_STATUS"
    ;;
esac
exec "$REAL_PYTHON3" "\$@"
EOF
chmod +x "$BIN/python3"
REAL_GIT=$(command -v git)
COMMON_DIR="$TMP/known-clone/.git"
mkdir -p "$COMMON_DIR"
COMMON_DIR_ABS=$(cd "$COMMON_DIR" && pwd -P)
cat > "$BIN/git" <<EOF
#!/usr/bin/env bash
if [ "\${LANE_TEST_REAL_GIT:-0}" = 1 ]; then
  exec "$REAL_GIT" "\$@"
fi
# The pinned adapter's own repository: the engine's identity check reads it.
if [ "\${1:-}" = -C ]; then
  case "\${2:-}" in
    "$ENGINE_DIR"|"$ENGINE_DIR"/*) exec "$REAL_GIT" "\$@" ;;
  esac
fi
if [ "\${LANE_TEST_GIT_COMMON_FAIL:-0}" = 1 ]; then
  exit 1
fi
# Registration probes: every path is reported as a linked worktree of known-clone.
if [ "\$1" = -C ] && [ "\$3" = rev-parse ] && [ "\$4" = HEAD ]; then
  if [ -n "\${LANE_TEST_HEAD_MOVED_MARKER:-}" ] && [ -f "\$LANE_TEST_HEAD_MOVED_MARKER" ]; then
    # Let capacity admission see the unchanged head once, then model another
    # writer moving it before attempt 2. A retry must keep its published base.
    if [ "\${LANE_TEST_DEFER_HEAD_MOVE:-0}" = 1 ] && [ ! -s "\$LANE_TEST_HEAD_MOVED_MARKER" ]; then
      printf 'moved\n' > "\$LANE_TEST_HEAD_MOVED_MARKER"
      printf '%s\n' "\${LANE_TEST_HEAD_BEFORE:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
      exit 0
    fi
    printf '%s\n' "\${LANE_TEST_HEAD_AFTER:-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb}"
  else
    printf '%s\n' "\${LANE_TEST_HEAD_BEFORE:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
  fi
  exit 0
fi
if [ "\$1" = -C ] && [ "\$3" = rev-parse ] && [ "\$4" = --verify ]; then
  tok="\$5"
  tok="\${tok%'^{commit}'}"
  tok_lc=\$(printf '%s' "\$tok" | tr 'A-F' 'a-f')
  for full in "\${LANE_TEST_HEAD_BEFORE:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}" "\${LANE_TEST_HEAD_AFTER:-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb}" "\${LANE_TEST_CLAIMED_COMMIT:-}"; do
    [ -n "\$full" ] || continue
    full_lc=\$(printf '%s' "\$full" | tr 'A-F' 'a-f')
    case "\$full_lc" in
      "\$tok_lc"*) printf '%s\n' "\$full"; exit 0 ;;
    esac
  done
  exit 1
fi
if [ "\$1" = -C ] && [ "\$3" = rev-parse ]; then
  case "\$4 \$5" in
    "--show-toplevel ") printf '%s\n' "\$2"; exit 0 ;;
    # A build lane's own git dir: the common dir (a main checkout's shape),
    # unless LANE_TEST_GIT_DIR_FAIL makes it fail (1) or name no directory.
    "--git-dir ")
      case "\${LANE_TEST_GIT_DIR_FAIL:-0}" in
        1) exit 1 ;;
        missing) printf '%s\n' '$TMP/no-such-git-dir'; exit 0 ;;
      esac
      printf '%s\n' '$COMMON_DIR_ABS'; exit 0 ;;
    "--path-format=absolute --git-dir") printf '%s\n' '$COMMON_DIR_ABS/worktrees/fake'; exit 0 ;;
    "--path-format=absolute --git-common-dir") printf '%s\n' '$COMMON_DIR_ABS'; exit 0 ;;
    "--show-superproject-working-tree ") exit 0 ;;
  esac
fi
if [ "\$1" = -C ] && [ "\$3" = config ]; then
  exit 1
fi
if [ "\$1" = -C ] && [ "\$3" = rev-parse ] && [ "\$4" = --git-common-dir ]; then
  printf '%s\n' '$COMMON_DIR_ABS'
  exit 0
fi
if [ "\$1" = -C ] && [ "\$3" = ls-files ] && [ "\$4" = -z ]; then
  if [ -n "\${LANE_TEST_TRACKED_FILE_LIST:-}" ] && [ -f "\$LANE_TEST_TRACKED_FILE_LIST" ]; then
    while IFS= read -r path || [ -n "\$path" ]; do
      printf '%s\0' "\$path"
    done < "\$LANE_TEST_TRACKED_FILE_LIST"
  fi
  exit 0
fi
# The gate's base the launcher records: a full commit id the checker accepts
# (it names a commit, an ancestor of HEAD); the tree under it holds no map.
FIXTURE_BASE=cccccccccccccccccccccccccccccccccccccccc
if [ "\$1" = -C ] && [ "\$3" = merge-base ]; then
  if [ "\$4" = --is-ancestor ]; then
    commit="\$5"
    commit_lc=\$(printf '%s' "\$commit" | tr 'A-F' 'a-f')
    before_lc=\$(printf '%s' "\${LANE_TEST_HEAD_BEFORE:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}" | tr 'A-F' 'a-f')
    case "\$before_lc" in
      "\$commit_lc"*) exit 0 ;;
    esac
    [ "\$commit_lc" = "\$FIXTURE_BASE" ] && exit 0
    exit 1
  fi
  printf '%s\n' "\$FIXTURE_BASE"
  exit 0
fi
if [ "\$1" = -C ] && [ "\$3" = cat-file ] && [ "\$4" = -t ] && [ "\$5" = "\$FIXTURE_BASE" ]; then
  printf '%s\n' commit
  exit 0
fi
if [ "\$1" = -C ] && [ "\$3" = ls-tree ]; then
  exit 0
fi
if [ "\$1" = -C ] && { [ "\$3" = diff ] || [ "\$3" = log ]; }; then
  # The return check reads the round's commits (log) and changes (diff); the
  # shimmed repo has none.
  exit 0
fi
printf '%s\n' "git \$*" >> "$SHIM_LOG"
exit 97
EOF
chmod +x "$BIN/git"

SCRATCH="$TMP/scratch"
mkdir -p "$SCRATCH"
SCRATCH_ABS=$(cd "$SCRATCH" && pwd -P)
JOB=JOB1
ROUND=1
MODEL="xai-oauth/grok-4.6"
THINKING=high
BRIEF="$TMP/brief.md"
OUT="$SCRATCH/run.json"
printf 'brief body\n' > "$BRIEF"
HANDBACK_DIR="$SCRATCH_ABS/handback/${JOB}-r${ROUND}"
RAW_OUT="$SCRATCH/run.events.jsonl"
SUBSTANTIVE_OUT="$SCRATCH/run.output.md"
DONE="$SCRATCH/${JOB}-build-r${ROUND}.done"
OMP_ROOT="$HOME/.omp"
CHECK_STUB="$CHECK_DIR/checker.py"
printf 'pass\n' > "$CHECK_STUB"
# Existing loop-pairing cases keep the real check behind a caller-owned stub.
LOOP_CHECKER="$CHECK_DIR/loop-pairing.py"
printf 'import runpy\nrunpy.run_path(%s, run_name="__main__")\n' \
  "\"$SOURCE_ROOT/skills/orchestrate/builder_return_check.py\"" > "$LOOP_CHECKER"

launch() {
  local args=("$@") arg prior="" build=0 declared=0
  for arg in "$@"; do
    [ "$prior:$arg" != --kind:build ] || build=1
    [ "$arg" != --return-check ] || declared=1
    prior="$arg"
  done
  if [ "$build" -eq 1 ] && [ "$declared" -eq 0 ]; then
    args+=(--return-check "$CHECK_STUB")
  fi
  PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" "${args[@]}"
}

# --- resolved kind: a brief marker cannot bypass build fix-round admission ---
marker_brief="$TMP/marker-brief.md"
printf 'ROUND KIND: evidence-only\n' > "$marker_brief"
for marker_round in 1 next 2; do
  marker_scratch="$TMP/marker-$marker_round"
  mkdir -p "$marker_scratch/dispatch"
  printf '%s\n' cccccccccccccccccccccccccccccccccccccccc > "$marker_scratch/dispatch/MARKER.base"
  : > "$SHIM_LOG"
  rc=0
  launch --scratch "$marker_scratch" --kind build --id MARKER --round "$marker_round" \
    "$ROOT" "$MODEL" "$THINKING" "$marker_brief" "$marker_scratch/result.json" \
    >"$TMP/marker-$marker_round.out" 2>"$TMP/marker-$marker_round.err" || rc=$?
  if [ "$marker_round" = 2 ]; then
    assert_rc 0 "$rc" "resolved evidence kind round 2: fix launch succeeds"
    assert_has "$(cat "$SHIM_LOG")" "--mode json" "resolved evidence kind round 2: lane entered"
    assert_eq "$(printf 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\nROUND KIND: evidence-only')" \
      "$(cat "$marker_scratch/dispatch/MARKER-r2.head")" "resolved evidence kind round 2: protected election"
    if [ -f "$marker_scratch/dispatch/MARKER-r2.snapshot.json" ]; then
      pass "resolved evidence kind round 2: protected snapshot"
    else
      fail "resolved evidence kind round 2: protected snapshot"
    fi
  else
    assert_rc 2 "$rc" "resolved evidence kind round $marker_round: launch refused"
    assert_has "$(cat "$TMP/marker-$marker_round.err")" \
      "lane-launch: evidence-only and --diff-main require a numeric build fix round >=2" \
      "resolved evidence kind round $marker_round: named refusal"
    case "$(cat "$SHIM_LOG")" in
      *"--mode json"*) fail "resolved evidence kind round $marker_round: lane must not enter" ;;
      *) pass "resolved evidence kind round $marker_round: lane never entered" ;;
    esac
    if [ -e "$marker_scratch/dispatch/MARKER-r$marker_round.head" ]; then
      fail "resolved evidence kind round $marker_round: no launch record"
    else
      pass "resolved evidence kind round $marker_round: no launch record"
    fi
  fi
done
# --- end resolved kind cases ---

# --- round-head writer: publication precedes lane entry; refusal starts no agent ---
for rh_case in new identical conflict malformed; do
  rh_scratch="$TMP/round-head-$rh_case"
  mkdir -p "$rh_scratch/dispatch"
  printf '%s\n' cccccccccccccccccccccccccccccccccccccccc > "$rh_scratch/dispatch/RH.base"
  case "$rh_case" in
    identical) printf '%s\n' aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa > "$rh_scratch/dispatch/RH-r2.head" ;;
    conflict) printf '%s\n' cccccccccccccccccccccccccccccccccccccccc > "$rh_scratch/dispatch/RH-r2.head" ;;
    malformed) printf 'bad\n' > "$rh_scratch/dispatch/RH-r2.head" ;;
  esac
  : > "$SHIM_LOG"
  rc=0
  LANE_TEST_REQUIRED_HEAD_RECORD="$rh_scratch/dispatch/RH-r2.head" launch --scratch "$rh_scratch" --kind build --id RH --round 2 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$rh_scratch/result.json" \
    >"$TMP/rh-$rh_case.out" 2>"$TMP/rh-$rh_case.err" || rc=$?
  case "$rh_case" in
    new|identical)
      assert_rc 0 "$rc" "round head $rh_case: launch succeeds"
      assert_eq aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa "$(cat "$rh_scratch/dispatch/RH-r2.head")" \
        "round head $rh_case: captured pre-lane HEAD, not row base"
      assert_has "$(cat "$SHIM_LOG")" "--mode json" "round head $rh_case: lane entered"
      ;;
    *)
      assert_rc 2 "$rc" "round head $rh_case: launch refuses"
      assert_has "$(cat "$TMP/rh-$rh_case.err")" "lane_launch_round_head_$rh_case" "round head $rh_case: named refusal"
      case "$(cat "$SHIM_LOG")" in
        *"--mode json"*) fail "round head $rh_case: lane must not enter" ;;
        *) pass "round head $rh_case: lane never entered" ;;
      esac
      ;;
  esac
done
rh_scratch="$TMP/round-head-retry"
mkdir -p "$rh_scratch/dispatch"
printf '%s\n' cccccccccccccccccccccccccccccccccccccccc > "$rh_scratch/dispatch/RH.base"
rh_marker="$TMP/rh-retry-head-moved"
rh_events="$TMP/rh-retry-events"
rh_hook="$TMP/rh-retry-hook"
rh_status="$TMP/rh-retry-status"
cat > "$rh_hook" <<EOF
if [ -f "$rh_marker" ]; then
  cp "$COMPLETED_FIXTURE" "$rh_events"
  printf '0\n' > "$rh_status"
else
  printf '%s\n' '{"type":"error","message":"Selected model is at capacity. Please try a different model."}' > "$rh_events"
  printf '1\n' > "$rh_status"
fi
EOF
: > "$SHIM_LOG"
rc=0
LANE_TEST_REQUIRED_HEAD_RECORD="$rh_scratch/dispatch/RH-r2.head" \
  LANE_TEST_HEAD_MOVED_MARKER="$rh_marker" LANE_TEST_DEFER_HEAD_MOVE=1 LANE_TEST_LANE_HOOK="$rh_hook" \
  LANE_TEST_OUTPUT_FILE="$rh_events" LANE_TEST_EXIT_STATUS_FILE="$rh_status" LANE_LAUNCH_CAPACITY_BACKOFF_SECONDS=0 \
  launch --scratch "$rh_scratch" --kind build --id RH --round 2 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$rh_scratch/result.json" \
  >"$TMP/rh-retry.out" 2>"$TMP/rh-retry.err" || rc=$?
assert_rc 0 "$rc" "round head capacity retry: both attempts complete"
assert_eq 2 "$(grep -c -- '--mode json' "$SHIM_LOG")" "round head capacity retry: two lane entries"
assert_eq aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa "$(cat "$rh_scratch/dispatch/RH-r2.head")" \
  "round head capacity retry: no recapture after first attempt moved HEAD"

for rh_kind in review blind; do
  rh_scratch="$TMP/round-head-$rh_kind"
  rc=0
  launch --scratch "$rh_scratch" --kind "$rh_kind" --id RH --round 2 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$rh_scratch/result.json" \
    >"$TMP/rh-$rh_kind.out" 2>"$TMP/rh-$rh_kind.err" || rc=$?
  assert_rc 0 "$rc" "round head $rh_kind: launch succeeds"
  if [ -e "$rh_scratch/dispatch/RH-r2.head" ]; then fail "round head $rh_kind: never publishes"; else pass "round head $rh_kind: never publishes"; fi
done
rh_scratch="$TMP/round-head-dry"
rc=0
launch --dry-run --scratch "$rh_scratch" --kind build --id RH --round 2 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$rh_scratch/result.json" \
  >"$TMP/rh-dry.out" 2>"$TMP/rh-dry.err" || rc=$?
assert_rc 0 "$rc" "round head dry-run: plan succeeds"
if [ -e "$rh_scratch/dispatch/RH-r2.head" ]; then fail "round head dry-run: never publishes"; else pass "round head dry-run: never publishes"; fi
# --- end isolated round-head cases ---

# --- isolated inline Python call sites ---

OS_SHADOW="$TMP/os-shadow"
mkdir -p "$OS_SHADOW"
cat > "$OS_SHADOW/os.py" <<'PY'
raise RuntimeError("HIJACKED-OS")
PY
cat > "$OS_SHADOW/sitecustomize.py" <<'PY'
import os

os.path.abspath = lambda path: "/HIJACKED-SCRATCH"
PY
MISSING_SCRATCH="$TMP/missing-scratch"
rc=0
scratch_isolation_out=$(
  cd "$OS_SHADOW"
  PYTHONPATH="$OS_SHADOW" launch --dry-run --scratch "$MISSING_SCRATCH" \
    --kind review --id PYPATH --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT"
) || rc=$?
assert_rc 0 "$rc" "scratch path calculation ignores hostile Python startup modules"
assert_has "$scratch_isolation_out" \
  "HANDBACK_DIR=$MISSING_SCRATCH/handback/PYPATH-r1" \
  "scratch path calculation uses the real os module"
case "$scratch_isolation_out" in
  *HIJACKED*) fail "scratch path calculation excludes PYTHONPATH hijacks" ;;
  *) pass "scratch path calculation excludes PYTHONPATH hijacks" ;;
esac

JSON_SHADOW="$TMP/json-shadow"
mkdir -p "$JSON_SHADOW"
cat > "$JSON_SHADOW/json.py" <<'PY'
def dumps(value):
    return '"HIJACKED-JSON"'
PY
rc=0
filesystem_isolation_out=$(
  cd "$JSON_SHADOW"
  launch --dry-run --scratch "$SCRATCH" --kind review --id JSON --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT"
) || rc=$?
assert_rc 0 "$rc" "filesystem profile calculation ignores a hostile json module"
assert_has "$filesystem_isolation_out" "$COMMON_DIR_ABS" \
  "filesystem profile calculation uses the real json module"
case "$filesystem_isolation_out" in
  *HIJACKED-JSON*) fail "filesystem profile excludes cwd module shadowing" ;;
  *) pass "filesystem profile excludes cwd module shadowing" ;;
esac


# --- isolated Python helper call sites ---

HELPER_SHADOW="$TMP/helper-shadow"
mkdir -p "$HELPER_SHADOW"
cat > "$HELPER_SHADOW/sitecustomize.py" <<'PY'
import os
import sys

if os.path.basename(sys.argv[0]) == os.environ.get("LANE_TEST_POISON_PYTHON"):
    os._exit(91)
PY

LEDGER_ISOLATION_SCRATCH="$TMP/scratch-ledger-isolation"
mkdir -p "$LEDGER_ISOLATION_SCRATCH"
rc=0
PYTHONPATH="$HELPER_SHADOW" LANE_TEST_POISON_PYTHON=spawn_ledger.py \
launch --scratch "$LEDGER_ISOLATION_SCRATCH" --kind review \
  --id LEDGERISO --round 1 "$ROOT" "$MODEL" "$THINKING" "$BRIEF" \
  "$LEDGER_ISOLATION_SCRATCH/run.out" \
  >"$TMP/ledger-isolation.out" 2>"$TMP/ledger-isolation.err" || rc=$?
ledger_isolation_result="launcher-exit=$rc"
if [ -f "$LEDGER_ISOLATION_SCRATCH/spawns.tsv" ]; then
  ledger_isolation_result=$(cut -f6 "$LEDGER_ISOLATION_SCRATCH/spawns.tsv")
fi
assert_eq "exit=0" "$ledger_isolation_result" \
  "spawn ledger ignores hostile Python startup modules"

STANDALONE_CHECKER="$CHECK_DIR/standalone-checker.py"
CHECKER_MARKER="$TMP/standalone-checker.args"
cat > "$STANDALONE_CHECKER" <<'PY'
import os
from pathlib import Path
import sys

Path(os.environ["LANE_TEST_CHECKER_MARKER"]).write_text(
    " <> ".join(sys.argv[1:]), encoding="utf-8"
)
PY
CHECKER_ISOLATION_SCRATCH="$TMP/scratch-checker-isolation"
mkdir -p "$CHECKER_ISOLATION_SCRATCH"
CHECKER_ISOLATION_SCRATCH_ABS=$(cd "$CHECKER_ISOLATION_SCRATCH" && pwd -P)
rc=0
PYTHONPATH="$HELPER_SHADOW" LANE_TEST_POISON_PYTHON=standalone-checker.py \
LANE_TEST_CHECKER_MARKER="$CHECKER_MARKER" \
launch --return-check "$STANDALONE_CHECKER" --scratch "$CHECKER_ISOLATION_SCRATCH" --kind build \
  --id CHECKERISO --round 1 "$ROOT" "$MODEL" "$THINKING" "$BRIEF" \
  "$CHECKER_ISOLATION_SCRATCH/run.out" \
  >"$TMP/checker-isolation.out" 2>"$TMP/checker-isolation.err" || rc=$?
checker_marker_result="launcher-exit=$rc"
if [ -f "$CHECKER_MARKER" ]; then
  checker_marker_result=$(cat "$CHECKER_MARKER")
fi
# The round is bound to the launch: the hand-back directory's pre-launch
# snapshot and the HEAD recorded before the lane ran (the shim's aaaa...).
assert_eq "$ROOT <> --handback <> $CHECKER_ISOLATION_SCRATCH_ABS/handback/CHECKERISO-r1 <> --snapshot <> $CHECKER_ISOLATION_SCRATCH_ABS/.handback-snapshot-CHECKERISO-build-r1.json <> --round-base <> aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa <> --base <> cccccccccccccccccccccccccccccccccccccccc <> --lane-output <> $CHECKER_ISOLATION_SCRATCH/run.out.output.md" \
  "$checker_marker_result" \
  "standalone builder return checker ignores hostile Python startup modules and is given the snapshot, round base, recorded base and lane output"

RESULT_SHADOW="$TMP/result-shadow"
mkdir -p "$RESULT_SHADOW"
for module in json pathlib tempfile; do
  cat > "$RESULT_SHADOW/$module.py" <<'PY'
raise RuntimeError("HIJACKED-LANE-RESULT")
PY
done
RESULT_ISOLATION_SCRATCH="$TMP/scratch-result-isolation"
mkdir -p "$RESULT_ISOLATION_SCRATCH"
RESULT_ISOLATION_RESULT="$RESULT_ISOLATION_SCRATCH/run.json"
rc=0
(
  cd "$RESULT_SHADOW"
  PYTHONPATH="$RESULT_SHADOW" LANE_TEST_OUTPUT_FILE="$BARE_COMPLETED_FIXTURE" \
    launch --scratch "$RESULT_ISOLATION_SCRATCH" --kind review \
    --id RESULTISO --round 1 "$ROOT" "$MODEL" "$THINKING" "$BRIEF" \
    "$RESULT_ISOLATION_RESULT"
) >"$TMP/result-isolation.out" 2>"$TMP/result-isolation.err" || rc=$?
assert_rc 0 "$rc" "lane result normalization ignores hostile worktree modules"
result_isolation_rc=0
RESULT="$RESULT_ISOLATION_RESULT" REQUESTED="$MODEL" python3 -c '
import json
import os

with open(os.environ["RESULT"], encoding="utf-8") as handle:
    result = json.load(handle)
assert result["schema"] == "lane-result/v1", result
assert result["requested_model"] == os.environ["REQUESTED"], result
assert result["served_model"] == "grok-build", result
assert result["completion_state"] == "completed", result
for key in ("output_path", "handback_path", "raw_output_path"):
    assert os.path.exists(result[key]), (key, result[key])
' || result_isolation_rc=$?
assert_rc 0 "$result_isolation_rc" \
  "synthetic OMP completion records truthful requested and bare served identities with existing artifact paths"
if cmp -s "$BARE_COMPLETED_FIXTURE" "$RESULT_ISOLATION_SCRATCH/run.events.jsonl"; then
  pass "synthetic OMP completion remains byte-for-byte raw across the wrapper boundary"
else
  fail "synthetic OMP completion remains byte-for-byte raw across the wrapper boundary"
fi

# --- descendants_unverified follows the lane_process "unverified" status ---

unverified_case() {
  # $1 label, $2 shimmed status ("" runs the real call), $3 expected: set | absent
  local label="$1" status="$2" want="$3" scratch="$TMP/scratch-unv-$1" case_rc=0 check_rc=0
  mkdir -p "$scratch"
  LANE_TEST_UNVERIFIED_STATUS="$status" LANE_TEST_OUTPUT_FILE="$BARE_COMPLETED_FIXTURE" \
    launch --scratch "$scratch" --kind review --id "UNV$label" --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$scratch/run.json" \
    >"$TMP/unv-$label.out" 2>"$TMP/unv-$label.err" || case_rc=$?
  assert_rc 0 "$case_rc" "unverified status [$label] keeps the lane exit status and publishes"
  RESULT="$scratch/run.json" WANT="$want" python3 -c '
import json
import os

with open(os.environ["RESULT"], encoding="utf-8") as handle:
    result = json.load(handle)
if os.environ["WANT"] == "set":
    assert result.get("descendants_unverified") is True, result
else:
    assert "descendants_unverified" not in result, result
' || check_rc=$?
  assert_rc 0 "$check_rc" "unverified status [$label] envelope descendants_unverified is $want"
}
unverified_case unreadable 11 set
unverified_case unexpected 7 set
unverified_case flagged 10 set
unverified_case clean 0 absent
unverified_case real "" absent

: > "$SHIM_LOG"
: > "$METER_LOG"

# --- dry-run argv shape ---

BEFORE=$(find "$SCRATCH" -print | sort)
rc=0
out=$(launch --dry-run --scratch "$SCRATCH" --kind build --id "$JOB" --round "$ROUND" \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT" 2>"$TMP/err") || rc=$?
assert_rc 0 "$rc" "dry-run exits 0"
# Later dry runs in this section (the review and blind receipt-store checks)
# read the meter too, so keep this launch's own reads apart.
main_meter_reads=$(cat "$METER_LOG")
assert_has "$out" "HANDBACK_DIR=$HANDBACK_DIR" "dry-run prints HANDBACK_DIR"
assert_has "$out" "LANE_DONE_PATH=$DONE" "dry-run prints the done-file path"
assert_has "$out" "LANE_RESULT_PATH=$OUT" "dry-run prints the result envelope path"
assert_has "$out" "LANE_RAW_OUTPUT_PATH=$RAW_OUT" "dry-run prints the raw event path"
assert_has "$out" "LANE_OUTPUT_PATH=$SUBSTANTIVE_OUT" "dry-run prints the substantive output path"
assert_has "$out" "DRY-RUN" "dry-run prefixes planned commands"
assert_has "$out" "codex sandbox" "dry-run wraps the builder in codex sandbox"
assert_has "$out" " -C $ROOT " "dry-run makes the resolved worktree the sandbox cwd"
assert_has "$out" "--permission-profile lane" "dry-run names the inline permission profile"
assert_has "$out" "permissions.lane.extends=" "dry-run extends the built-in :workspace profile"
assert_has "$out" ":workspace" "dry-run extends the built-in :workspace profile (value)"
assert_has "$out" "permissions.lane.network=" "dry-run grants builder network access"
assert_has "$out" "enabled=true" "dry-run grants builder network access (value)"
assert_has "$out" "permissions.lane.filesystem=" "dry-run sets explicit extra writable roots"
roots_rc=0
roots_line=$(printf '%s\n' "$out" | sed -n '/permissions\.lane\.filesystem=/ { s/^DRY-RUN //; p; }')
roots_value=$(
  eval "set -- $roots_line"
  for arg in "$@"; do
    case "$arg" in
      permissions.lane.filesystem=*) printf '%s\n' "${arg#*=}" ;;
    esac
  done
)
ROOTS_VALUE="$roots_value" EXPECT_GIT_COMMON="$COMMON_DIR_ABS" EXPECT_OMP_ROOT="$OMP_ROOT" \
  EXPECT_HANDBACK="$HANDBACK_DIR" EXPECT_DISPATCH="$SCRATCH_ABS/dispatch" python3 -c '
import os, tomllib

table = tomllib.loads("fs = " + os.environ["ROOTS_VALUE"])["fs"]
assert table == {
    os.environ["EXPECT_GIT_COMMON"]: "write",
    os.environ["EXPECT_OMP_ROOT"]: "write",
    os.environ["EXPECT_HANDBACK"]: "write",
    os.environ["EXPECT_DISPATCH"]: "read",
}, table
' || roots_rc=$?
assert_rc 0 "$roots_rc" "dry-run TOML grants write on git common dir, ~/.omp, and the handback root; a build lane's writable roots exclude the dispatch records (read-only)"
for review_kind in review blind; do
  rc=0
  review_roots_out=$(launch --dry-run --scratch "$SCRATCH" --kind "$review_kind" --id STORE --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$SCRATCH/store-$review_kind.json" 2>"$TMP/store.err") || rc=$?
  assert_rc 0 "$rc" "$review_kind dry-run exits 0"
  review_roots_line=$(printf '%s\n' "$review_roots_out" | sed -n '/permissions\.lane\.filesystem=/ { s/^DRY-RUN //; p; }')
  review_roots_value=$(
    eval "set -- $review_roots_line"
    for arg in "$@"; do
      case "$arg" in
        permissions.lane.filesystem=*) printf '%s\n' "${arg#*=}" ;;
      esac
    done
  )
  roots_rc=0
  ROOTS_VALUE="$review_roots_value" EXPECT_GIT_COMMON="$COMMON_DIR_ABS" EXPECT_OMP_ROOT="$OMP_ROOT" \
    EXPECT_HANDBACK="$SCRATCH_ABS/handback/STORE-r1" EXPECT_STORE="$SCRATCH_ABS/receipts" \
    EXPECT_DISPATCH="$SCRATCH_ABS/dispatch" EXPECT_NEUTRAL="$SCRATCH_ABS/neutral" python3 -c '
import os, tomllib

table = tomllib.loads("fs = " + os.environ["ROOTS_VALUE"])["fs"]
assert table == {
    os.environ["EXPECT_GIT_COMMON"]: "read",
    os.environ["EXPECT_OMP_ROOT"]: "write",
    os.environ["EXPECT_HANDBACK"]: "write",
    os.environ["EXPECT_STORE"]: "read",
    os.environ["EXPECT_DISPATCH"]: "read",
    os.environ["EXPECT_NEUTRAL"]: "read",
}, table
' || roots_rc=$?
  assert_rc 0 "$roots_rc" "$review_kind dry-run TOML carves the receipt store out read-only"
done

# --- review and blind lanes cannot write the worktree or the git common dir ---

ROOT_ABS=$(cd "$ROOT" && pwd -P)
profile_value() { # dry-run stdout -> the permissions.lane.filesystem value
  local line
  line=$(printf '%s\n' "$1" | sed -n '/permissions\.lane\.filesystem=/ { s/^DRY-RUN //; p; }')
  (
    eval "set -- $line"
    for arg in "$@"; do
      case "$arg" in
        permissions.lane.filesystem=*) printf '%s\n' "${arg#*=}" ;;
      esac
    done
  )
}
review_profile_rc() { # value handback scratch -> exit 0 when the map is the review map
  # The worktree is not listed: the sandbox runs from the hand-back dir, so the
  # worktree is read-only by default.
  ROOTS_VALUE="$1" EXPECT_HANDBACK="$2" EXPECT_GIT_COMMON="$COMMON_DIR_ABS" \
    EXPECT_OMP_ROOT="$OMP_ROOT" EXPECT_STORE="$3/receipts" \
    EXPECT_DISPATCH="$3/dispatch" EXPECT_NEUTRAL="$3/neutral" python3 -c '
import os, tomllib

table = tomllib.loads("fs = " + os.environ["ROOTS_VALUE"])["fs"]
assert table == {
    os.environ["EXPECT_OMP_ROOT"]: "write",
    os.environ["EXPECT_HANDBACK"]: "write",
    os.environ["EXPECT_GIT_COMMON"]: "read",
    os.environ["EXPECT_STORE"]: "read",
    os.environ["EXPECT_DISPATCH"]: "read",
    os.environ["EXPECT_NEUTRAL"]: "read",
}, table
'
}
# A1
rc=0
a1_out=$(launch --dry-run --scratch "$SCRATCH" --kind review --id PROFILE --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$SCRATCH/profile-review.json" 2>"$TMP/a1.err") || rc=$?
assert_rc 0 "$rc" "review dry-run profile lists the git common dir read-only and leaves the worktree unlisted (exit 0)"
a1_rc=0
review_profile_rc "$(profile_value "$a1_out")" "$SCRATCH_ABS/handback/PROFILE-r1" "$SCRATCH_ABS" || a1_rc=$?
assert_rc 0 "$a1_rc" "review dry-run profile lists the git common dir read-only and leaves the worktree unlisted"
assert_has "$a1_out" " --cwd $SCRATCH_ABS/handback/PROFILE-r1/cwd-XXXXXXXX " \
  "review dry-run profile lists the git common dir read-only and leaves the worktree unlisted (omp starts in a fresh directory in the hand-back dir)"
# A2
rc=0
a2_out=$(launch --dry-run --scratch "$SCRATCH" --kind blind --id PROFILE --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$SCRATCH/profile-blind.json" 2>"$TMP/a2.err") || rc=$?
assert_rc 0 "$rc" "blind dry-run profile matches the review profile (exit 0)"
a2_rc=0
review_profile_rc "$(profile_value "$a2_out")" "$SCRATCH_ABS/handback/PROFILE-r1" "$SCRATCH_ABS" || a2_rc=$?
assert_rc 0 "$a2_rc" "blind dry-run profile matches the review profile"
assert_has "$a2_out" "--no-tools" "blind dry-run profile matches the review profile (--no-tools still present)"
# A3
rc=0
a3_out=$(launch --dry-run --scratch "$SCRATCH" --kind build --id PROFILEB --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$SCRATCH/profile-build.json" 2>"$TMP/a3.err") || rc=$?
assert_rc 0 "$rc" "build dry-run profile is unchanged (exit 0)"
a3_rc=0
ROOTS_VALUE="$(profile_value "$a3_out")" EXPECT_GIT_COMMON="$COMMON_DIR_ABS" EXPECT_OMP_ROOT="$OMP_ROOT" \
  EXPECT_HANDBACK="$SCRATCH_ABS/handback/PROFILEB-r1" EXPECT_DISPATCH="$SCRATCH_ABS/dispatch" python3 -c '
import os, tomllib

table = tomllib.loads("fs = " + os.environ["ROOTS_VALUE"])["fs"]
assert table == {
    os.environ["EXPECT_GIT_COMMON"]: "write",
    os.environ["EXPECT_OMP_ROOT"]: "write",
    os.environ["EXPECT_HANDBACK"]: "write",
    os.environ["EXPECT_DISPATCH"]: "read",
}, table
' || a3_rc=$?
assert_rc 0 "$a3_rc" "build dry-run profile is unchanged"
# The sandbox cwd: review and blind run codex from the hand-back dir, so the
# :workspace cwd grant never covers the worktree; build runs it from the worktree.
SANDBOX_CWD_LABEL="review and blind lanes run codex from the hand-back dir, build lanes from the worktree"
assert_has "$a1_out" " -C $SCRATCH_ABS/handback/PROFILE-r1 " "$SANDBOX_CWD_LABEL (review dry-run)"
assert_has "$a2_out" " -C $SCRATCH_ABS/handback/PROFILE-r1 " "$SANDBOX_CWD_LABEL (blind dry-run)"
assert_has "$a3_out" " -C $ROOT_ABS " "$SANDBOX_CWD_LABEL (build dry-run)"
# A9: a worktree path and a scratch path holding a space, $, # and a backslash
# (outside /tmp, which the launcher refuses). The review profile lists no
# worktree entry, so the metacharacters reach it through the scratch's paths.
META_BASE="$(mktemp -d "$ROOT/.test-lane-launch-meta.XXXXXX")"
META_WT="$META_BASE/"'wt dir $x #y \z'
mkdir -p "$META_WT"
META_SCRATCH="$META_BASE/"'scratch dir $x #y \z'
mkdir -p "$META_SCRATCH"
META_SCRATCH_ABS=$(cd "$META_SCRATCH" && pwd -P)
rc=0
a9_out=$(launch --dry-run --scratch "$META_SCRATCH" --kind review --id META --round 1 \
  "$META_WT" "$MODEL" "$THINKING" "$BRIEF" "$SCRATCH/profile-meta.json" 2>"$TMP/a9.err") || rc=$?
assert_rc 0 "$rc" "review profile survives metacharacters in the worktree and scratch paths (exit 0)"
a9_rc=0
review_profile_rc "$(profile_value "$a9_out")" "$META_SCRATCH_ABS/handback/META-r1" "$META_SCRATCH_ABS" || a9_rc=$?
assert_rc 0 "$a9_rc" "review profile survives metacharacters in the worktree and scratch paths"
assert_has "$out" " -- omp -p" "dry-run separates codex sandbox from OMP argv"
assert_has "$out" "omp -p" "dry-run plans omp -p"
assert_has "$out" "--model" "dry-run pins --model"
assert_has "$out" "$MODEL" "dry-run pins the given model"
assert_has "$out" "--thinking" "dry-run pins thinking"
assert_has "$out" "$THINKING" "dry-run pins the given thinking"
assert_has "$out" "--config" "dry-run disables OMP command auto-backgrounding with a per-run config"
assert_has "$out" "DRY-RUN ledger " "dry-run prints the ledger line it would append"
ledger_line=$(printf '%s\n' "$out" | sed -n 's/^DRY-RUN ledger //p')
ledger_rc=0
LEDGER_LINE="$ledger_line" EXPECT_LABEL="build:${JOB} r${ROUND}" EXPECT_MODEL="$MODEL" \
  EXPECT_KIND="kind=build(omp -p --thinking ${THINKING})" EXPECT_OUT="$OUT" python3 -c '
import os
fields = os.environ["LEDGER_LINE"].split("\t")
assert len(fields) == 8, fields
assert fields[1] == os.environ["EXPECT_LABEL"], fields
assert fields[2] == os.environ["EXPECT_MODEL"], fields
assert fields[3] == os.environ["EXPECT_KIND"], fields
assert fields[4] == os.environ["EXPECT_OUT"], fields
assert fields[5] == "exit=0", fields
assert fields[6] == "retry=0", fields
assert fields[7] == "parent=unknown", fields
' || ledger_rc=$?
assert_rc 0 "$ledger_rc" "dry-run ledger line is the 8-field spawn row with exit=0, retry=0 and parent=unknown"
assert_eq "" "$(cat "$SHIM_LOG")" "dry-run never launches codex/omp"
assert_eq "omp usage" "$main_meter_reads" "dry-run reads the pool meter once, through omp usage"
assert_eq 1 "$(printf '%s\n' "$out" | grep -c '^LANE_PICK=')" "dry-run prints exactly one pick line"
assert_has "$out" "LANE_PICK=model $MODEL (caller-pinned); job build, work kind none, row $JOB round $ROUND; pool xai-grok reading UNAVAILABLE" \
  "dry-run pick line names the pinned model, the job and an unreadable pool reading"
AFTER=$(find "$SCRATCH" -print | sort)
assert_eq "$BEFORE" "$AFTER" "dry-run writes nothing under scratch"
if [ -e "$DONE" ]; then
  fail "dry-run writes no done file"
else
  pass "dry-run writes no done file"
fi

# The test-only threshold seam accepts only positive integer milliseconds.
rc=0
invalid_threshold_out=$(
  LANE_LAUNCH_BACKGROUND_THRESHOLD_MS=-1 \
  launch --dry-run --scratch "$SCRATCH" --kind build --id BADTHRESHOLD --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT" 2>"$TMP/invalid-threshold.err"
) || rc=$?
assert_rc 2 "$rc" "non-positive background threshold exits 2"
assert_eq "lane_launch_background_threshold_invalid" \
  "$(cat "$TMP/invalid-threshold.err")" \
  "non-positive background threshold names its refusal"
assert_eq "" "$invalid_threshold_out" \
  "non-positive background threshold emits no launch plan"

rc=0
all_zero_threshold_out=$(
  LANE_LAUNCH_BACKGROUND_THRESHOLD_MS=000 \
  launch --dry-run --scratch "$SCRATCH" --kind build --id ZEROTHRESHOLD --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT" 2>"$TMP/all-zero-threshold.err"
) || rc=$?
assert_rc 2 "$rc" "all-zero background threshold exits 2"
assert_eq "lane_launch_background_threshold_invalid" \
  "$(cat "$TMP/all-zero-threshold.err")" \
  "all-zero background threshold uses the named refusal"
assert_eq "" "$all_zero_threshold_out" \
  "all-zero background threshold emits no launch plan"

rc=0
help_out=$("$SCRIPT" -h 2>"$TMP/help.err") || rc=$?
assert_rc 0 "$rc" "-h exits 0"
assert_has "$help_out" "usage:" "-h prints usage"
assert_has "$help_out" "85      successful lane result could not be read or written" \
  "-h describes the structured-result refusal range"
assert_has "$help_out" "86      lane backgrounded a command" \
  "-h describes the background-event refusal"
assert_has "$help_out" "87      build hand-back claims a commit" \
  "-h describes the claimed-commit HEAD refusal"
assert_has "$help_out" "Early validation failures before done-file handling is armed write no done file." \
  "-h explains that early validation failures publish no done file"
assert_has "$help_out" "bound wait-lane with its deadline" \
  "-h tells callers to bound wait-lane"
assert_has "$help_out" "result path's parent directory is created" \
  "-h explains that live launches create the result parent"

# --- live stub run: ledger row shape ---

: > "$SHIM_LOG"
rc=0
BORROWED_CLEANUP_REGISTRY="$TMP/watch-seat/cleanup-items.tsv"
live_out=$(CLEANUP_ITEMS_REGISTRY="$BORROWED_CLEANUP_REGISTRY" CLEANUP_SEAT=seat \
  LANE_TEST_WRITE_HANDBACK="$HANDBACK_DIR/handback.md" \
  LANE_TEST_HANDBACK_TEXT='builder hand-back' \
  launch --scratch "$SCRATCH" --kind build --id "$JOB" --round "$ROUND" \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT" 2>"$TMP/live.err") || rc=$?
assert_rc 0 "$rc" "stub run exits 0"
[ ! -e "$BORROWED_CLEANUP_REGISTRY" ] && \
  pass "a sprint lane in another seat's tree writes no cleanup ownership row" || \
  fail "a sprint lane in another seat's tree wrote a cleanup ownership row"
assert_has "$live_out" "HANDBACK_DIR=$HANDBACK_DIR" "stub run prints HANDBACK_DIR"
assert_has "$live_out" "LANE_DONE_PATH=$DONE" "stub run prints the done-file path"
assert_eq "0" "$(cat "$DONE")" "stub run writes its exit code to the done file"
assert_has "$(cat "$CONFIG_LOG")" "thresholdMs: 60000" \
  "live launch uses the 60-second production background threshold"
assert_has "$(cat "$CONFIG_LOG")" "enabled: false" \
  "live launch disables OMP command auto-backgrounding"
atomic_done_rc=0
DONE_PATH="$DONE" MV_LOG="$MV_LOG" python3 -c '
import os
from pathlib import Path

fields = Path(os.environ["MV_LOG"]).read_text(encoding="utf-8").splitlines()[-1].split("\t")
assert fields[0] == "-f", fields
temporary = Path(fields[1])
done = Path(fields[2])
assert done == Path(os.environ["DONE_PATH"]), fields
assert temporary.parent == done.parent, fields
assert temporary.name.startswith(done.name + ".tmp."), fields
' || atomic_done_rc=$?
assert_rc 0 "$atomic_done_rc" "done file is published by atomic rename from the same directory"

assert_has "$live_out" "LANE_RESULT_PATH=$OUT" "stub run prints the result envelope path"
assert_has "$live_out" "LANE_RAW_OUTPUT_PATH=$RAW_OUT" "stub run prints the raw event path"
assert_has "$live_out" "LANE_OUTPUT_PATH=$SUBSTANTIVE_OUT" "stub run prints the substantive output path"
if [ -d "$HANDBACK_DIR" ]; then
  pass "stub run creates the handback root"
else
  fail "stub run creates the handback root (missing $HANDBACK_DIR)"
fi
if [ -f "$SCRATCH/spawns.tsv" ]; then
  pass "stub run writes spawns.tsv"
else
  fail "stub run writes spawns.tsv"
fi
result_contract_rc=0
RESULT="$OUT" RAW="$RAW_OUT" OUTPUT="$SUBSTANTIVE_OUT" REQUESTED="$MODEL" \
  HANDBACK="$HANDBACK_DIR" python3 -c '
import json
import os

with open(os.environ["RESULT"], encoding="utf-8") as handle:
    result = json.load(handle)
assert result == {
    "schema": "lane-result/v1",
    "requested_model": os.environ["REQUESTED"],
    "served_model": "grok-4.6",
    "completion_state": "completed",
    "exit_status": 0,
    "retry": 0,
    "output_path": os.environ["OUTPUT"],
    "handback_path": os.environ["HANDBACK"],
    "raw_output_path": os.environ["RAW"],
}, result
with open(os.environ["OUTPUT"], encoding="utf-8") as handle:
    assert handle.read() == "lane completed\n"
' || result_contract_rc=$?
assert_rc 0 "$result_contract_rc" "stub run writes the lane-result/v1 observable contract"
if cmp -s "$COMPLETED_FIXTURE" "$RAW_OUT"; then
  pass "stub run preserves raw OMP events separately"
else
  fail "stub run preserves raw OMP events separately"
fi
live_ledger_rc=0
SPAWNS="$SCRATCH/spawns.tsv" EXPECT_LABEL="build:${JOB} r${ROUND}" EXPECT_MODEL="$MODEL" \
  EXPECT_KIND="kind=build(omp -p --thinking ${THINKING})" EXPECT_OUT="$OUT" python3 -c '
import os
lines = [ln for ln in open(os.environ["SPAWNS"], encoding="utf-8").read().splitlines() if ln.strip()]
assert len(lines) == 1, lines
fields = lines[0].split("\t")
assert len(fields) == 8, fields
assert fields[1] == os.environ["EXPECT_LABEL"], fields
assert fields[2] == os.environ["EXPECT_MODEL"], fields
assert fields[3] == os.environ["EXPECT_KIND"], fields
assert fields[4] == os.environ["EXPECT_OUT"], fields
assert fields[5] == "exit=0", fields
assert fields[6] == "retry=0", fields
assert fields[7] == "parent=unknown", fields
' || live_ledger_rc=$?
assert_rc 0 "$live_ledger_rc" "stub run appends one 8-field spawn row with exit=0, retry=0 and parent=unknown"
codex_calls=$(sed -n '/^codex /p' "$SHIM_LOG" | wc -l | tr -d ' ')
assert_eq 2 "$codex_calls" "stub run invokes codex twice (probe then launch)"
assert_eq "" "$(sed -n '/^omp /p' "$SHIM_LOG")" "stub run never invokes omp directly"
assert_has "$live_out" "LANE_PICK=model $MODEL (caller-pinned); job build, work kind none, row $JOB round $ROUND;" \
  "stub run prints the pick line"
assert_has "$(tail -n 1 "$SCRATCH/lane-picks.jsonl")" "\"model\": \"$MODEL\"" \
  "stub run appends its pick record to the scratch picks log"
assert_has "$(tail -n 1 "$SCRATCH/lane-launches.tsv")" "$(printf '\t%s\t%s\t%s\t%s' "$JOB" build "$ROUND" "$MODEL")" \
  "stub run notes its launch for the packet check"

# Claimed commit vs HEAD: refuse when the hand-back names a commit and HEAD
# did not move; accept when HEAD moved.
CLAIMED_SHA="1111111111111111111111111111111111111111"
CLAIM_SCRATCH="$TMP/scratch-claim-stale"
mkdir -p "$CLAIM_SCRATCH"
CLAIM_SCRATCH_ABS=$(cd "$CLAIM_SCRATCH" && pwd -P)
CLAIM_HB="$CLAIM_SCRATCH_ABS/handback/CLAIMSTALE-r1"
mkdir -p "$CLAIM_HB"
printf 'landed %s\n' "$CLAIMED_SHA" > "$CLAIM_HB/handback.md"
rc=0
LANE_TEST_CLAIMED_COMMIT="$CLAIMED_SHA" \
launch --scratch "$CLAIM_SCRATCH" --kind build --id CLAIMSTALE --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$CLAIM_SCRATCH/run.json" \
  >"$TMP/claim-stale.out" 2>"$TMP/claim-stale.err" || rc=$?
assert_rc 87 "$rc" "claimed commit with unchanged HEAD exits 87"
assert_has "$(cat "$TMP/claim-stale.err")" "HEAD did not move" \
  "unchanged-HEAD refusal names the miss"
assert_has "$(cat "$TMP/claim-stale.err")" "$CLAIMED_SHA" \
  "unchanged-HEAD refusal names the claimed commit"
assert_eq "87" "$(cat "$CLAIM_SCRATCH/CLAIMSTALE-build-r1.done")" \
  "unchanged-HEAD refusal publishes exit 87"

CLAIM_MOVED_SCRATCH="$TMP/scratch-claim-moved"
mkdir -p "$CLAIM_MOVED_SCRATCH"
CLAIM_MOVED_ABS=$(cd "$CLAIM_MOVED_SCRATCH" && pwd -P)
CLAIM_MOVED_HB="$CLAIM_MOVED_ABS/handback/CLAIMMOVED-r1"
HEAD_MOVED_MARKER="$TMP/head-moved.marker"
rm -f "$HEAD_MOVED_MARKER"
rc=0
LANE_TEST_CLAIMED_COMMIT="$CLAIMED_SHA" \
LANE_TEST_HEAD_MOVED_MARKER="$HEAD_MOVED_MARKER" \
LANE_TEST_WRITE_HANDBACK="$CLAIM_MOVED_HB/handback.md" \
LANE_TEST_HANDBACK_TEXT="landed $CLAIMED_SHA" \
launch --scratch "$CLAIM_MOVED_SCRATCH" --kind build --id CLAIMMOVED --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$CLAIM_MOVED_SCRATCH/run.json" \
  >"$TMP/claim-moved.out" 2>"$TMP/claim-moved.err" || rc=$?
assert_rc 0 "$rc" "claimed commit with moved HEAD exits 0"
assert_eq "0" "$(cat "$CLAIM_MOVED_SCRATCH/CLAIMMOVED-build-r1.done")" \
  "moved-HEAD build publishes exit 0"

# Evidence-only fix round: the exact marker exempts the claimed-commit check,
# not the full return verifier. Round-1 marker refusal is covered separately above.
# Lookalikes and late insertion retain the normal no-commit refusal (exit 87).
EVIDENCE_BRIEF="$TMP/brief-evidence-only.txt"
printf 'ROUND KIND: evidence-only\nInvestigate without a commit.\n' > "$EVIDENCE_BRIEF"
CLAIM_EV_SCRATCH="$TMP/scratch-claim-evidence-only"
mkdir -p "$CLAIM_EV_SCRATCH/dispatch"
printf '%s\n' cccccccccccccccccccccccccccccccccccccccc > "$CLAIM_EV_SCRATCH/dispatch/CLAIMEVID.base"
CLAIM_EV_ABS=$(cd "$CLAIM_EV_SCRATCH" && pwd -P)
rc=0
LANE_TEST_CLAIMED_COMMIT="$CLAIMED_SHA" \
LANE_TEST_WRITE_HANDBACK="$CLAIM_EV_ABS/handback/CLAIMEVID-r2/handback.md" \
LANE_TEST_HANDBACK_TEXT="landed $CLAIMED_SHA" \
launch --scratch "$CLAIM_EV_SCRATCH" --kind build --id CLAIMEVID --round 2 \
  "$ROOT" "$MODEL" "$THINKING" "$EVIDENCE_BRIEF" "$CLAIM_EV_SCRATCH/run.json" \
  >"$TMP/claim-evidence.out" 2>"$TMP/claim-evidence.err" || rc=$?
assert_rc 0 "$rc" "evidence-only round with unchanged HEAD exits 0"
assert_eq "0" "$(cat "$CLAIM_EV_SCRATCH/CLAIMEVID-build-r2.done")" \
  "evidence-only build publishes exit 0"

LOOKALIKE_BRIEF="$TMP/brief-evidence-lookalike.txt"
printf 'ROUND KIND: evidence-only please\nround kind: evidence-only\n' > "$LOOKALIKE_BRIEF"
CLAIM_LK_SCRATCH="$TMP/scratch-claim-lookalike"
mkdir -p "$CLAIM_LK_SCRATCH"
CLAIM_LK_ABS=$(cd "$CLAIM_LK_SCRATCH" && pwd -P)
mkdir -p "$CLAIM_LK_ABS/handback/CLAIMLOOK-r1"
printf 'landed %s\n' "$CLAIMED_SHA" > "$CLAIM_LK_ABS/handback/CLAIMLOOK-r1/handback.md"
rc=0
LANE_TEST_CLAIMED_COMMIT="$CLAIMED_SHA" \
launch --scratch "$CLAIM_LK_SCRATCH" --kind build --id CLAIMLOOK --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$LOOKALIKE_BRIEF" "$CLAIM_LK_SCRATCH/run.json" \
  >"$TMP/claim-lookalike.out" 2>"$TMP/claim-lookalike.err" || rc=$?
assert_rc 87 "$rc" "brief without the exact evidence-only line still exits 87"
assert_eq "87" "$(cat "$CLAIM_LK_SCRATCH/CLAIMLOOK-build-r1.done")" \
  "lookalike brief publishes exit 87"

# The marker is read once, before the lane runs: a brief without it that gains
# it during the run (the brief can sit in the writable worktree) is still refused.
LATE_BRIEF="$TMP/brief-evidence-late.txt"
printf 'Investigate without a commit.\n' > "$LATE_BRIEF"
CLAIM_LATE_SCRATCH="$TMP/scratch-claim-late"
mkdir -p "$CLAIM_LATE_SCRATCH"
CLAIM_LATE_ABS=$(cd "$CLAIM_LATE_SCRATCH" && pwd -P)
mkdir -p "$CLAIM_LATE_ABS/handback/CLAIMLATE-r1"
printf 'landed %s\n' "$CLAIMED_SHA" > "$CLAIM_LATE_ABS/handback/CLAIMLATE-r1/handback.md"
rc=0
LANE_TEST_CLAIMED_COMMIT="$CLAIMED_SHA" \
LANE_TEST_APPEND_MARKER_TO="$LATE_BRIEF" \
launch --scratch "$CLAIM_LATE_SCRATCH" --kind build --id CLAIMLATE --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$LATE_BRIEF" "$CLAIM_LATE_SCRATCH/run.json" \
  >"$TMP/claim-late.out" 2>"$TMP/claim-late.err" || rc=$?
assert_has "$(cat "$LATE_BRIEF")" "ROUND KIND: evidence-only" \
  "stub lane appended the marker to the brief during the run"
assert_rc 87 "$rc" "marker added to the brief during the run still exits 87"
assert_eq "87" "$(cat "$CLAIM_LATE_SCRATCH/CLAIMLATE-build-r1.done")" \
  "late-marker brief publishes exit 87"

# Ancestor SHAs in a hand-back are not claims. Real git, not the PATH stub.
CLAIM_REPO="$TMP/claim-real-repo"
mkdir -p "$CLAIM_REPO"
CLAIM_GIT() {
  GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid \
    GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid \
    GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null \
    "$REAL_GIT" -C "$CLAIM_REPO" "$@"
}
CLAIM_GIT init -q -b main
printf 'base\n' > "$CLAIM_REPO/file.txt"
CLAIM_GIT add file.txt
CLAIM_GIT commit -q -m base
BASE_FULL=$(CLAIM_GIT rev-parse HEAD)
BASE_SHORT=$(CLAIM_GIT rev-parse --short=7 HEAD)
printf 'head\n' > "$CLAIM_REPO/file.txt"
CLAIM_GIT add file.txt
CLAIM_GIT commit -q -m head
HEAD_FULL=$(CLAIM_GIT rev-parse HEAD)
CLAIM_GIT checkout -q -b other
printf 'other\n' > "$CLAIM_REPO/other.txt"
CLAIM_GIT add other.txt
CLAIM_GIT commit -q -m other
OTHER_FULL=$(CLAIM_GIT rev-parse HEAD)
CLAIM_GIT checkout -q main
ANCESTOR_LOG=$(CLAIM_GIT log --oneline)
claim_check() {
  local hb="$1"
  # shellcheck source=../lib/claimed-commit-check.sh
  source "$HERE/../lib/claimed-commit-check.sh"
  (
    PATH="$(dirname "$REAL_GIT"):/usr/bin:/bin:/usr/local/bin"
    check_claimed_commit_vs_head "$CLAIM_REPO" "$hb" "$HEAD_FULL" "$HEAD_FULL"
  )
}
CLAIM_HB_BASE_SHORT="$TMP/hb-base-short"
mkdir -p "$CLAIM_HB_BASE_SHORT"
printf 'based on %s\n' "$BASE_SHORT" > "$CLAIM_HB_BASE_SHORT/handback.md"
rc=0
claim_check "$CLAIM_HB_BASE_SHORT" || rc=$?
assert_rc 0 "$rc" "unchanged HEAD citing base short sha exits 0"
CLAIM_HB_BASE_FULL="$TMP/hb-base-full"
mkdir -p "$CLAIM_HB_BASE_FULL"
printf 'based on %s\n' "$BASE_FULL" > "$CLAIM_HB_BASE_FULL/handback.md"
rc=0
claim_check "$CLAIM_HB_BASE_FULL" || rc=$?
assert_rc 0 "$rc" "unchanged HEAD citing full base sha exits 0"
CLAIM_HB_OTHER="$TMP/hb-other"
mkdir -p "$CLAIM_HB_OTHER"
printf 'landed %s\n' "$OTHER_FULL" > "$CLAIM_HB_OTHER/handback.md"
rc=0
claim_check "$CLAIM_HB_OTHER" || rc=$?
assert_rc 87 "$rc" "unchanged HEAD citing a non-ancestor commit exits 87"
CLAIM_HB_HEAD="$TMP/hb-head"
mkdir -p "$CLAIM_HB_HEAD"
printf 'HEAD is %s\n' "$HEAD_FULL" > "$CLAIM_HB_HEAD/handback.md"
rc=0
claim_check "$CLAIM_HB_HEAD" || rc=$?
assert_rc 0 "$rc" "unchanged HEAD citing HEAD itself exits 0"
CLAIM_HB_LOG="$TMP/hb-log"
mkdir -p "$CLAIM_HB_LOG"
printf '%s\n' "$ANCESTOR_LOG" > "$CLAIM_HB_LOG/handback.md"
rc=0
claim_check "$CLAIM_HB_LOG" || rc=$?
assert_rc 0 "$rc" "unchanged HEAD citing ancestor git log --oneline exits 0"
MISSING_PARENT_OUT="$SCRATCH/missing-parent/run.json"
MISSING_PARENT_DONE="$SCRATCH/missing-parent/PARENT-review-r1.done"
rc=0
launch --scratch "$SCRATCH" --kind review --id PARENT --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$MISSING_PARENT_OUT" \
  >"$TMP/missing-parent.out" 2>"$TMP/missing-parent.err" || rc=$?
assert_rc 0 "$rc" "result under a missing parent launches successfully"
if [ -f "$MISSING_PARENT_DONE" ]; then
  pass "result under a missing parent publishes its done file"
else
  fail "result under a missing parent publishes its done file (missing $MISSING_PARENT_DONE)"
fi
STALE_SCRATCH="$TMP/scratch-stale-done"
mkdir -p "$STALE_SCRATCH"
STALE_DONE="$STALE_SCRATCH/STALE-review-r1.done"
STALE_MARKER="$STALE_SCRATCH/probe-started"
# Observe the relaunch while it is blocked inside its probe, not after a
# guessed startup delay or before a fast lane can publish its new done file.
# Only this case uses the wrapper; all probe/agent behavior still delegates to
# the shared codex shim. Missing observations fail closed after launch exits.
STALE_BIN="$STALE_SCRATCH/bin"
mkdir -p "$STALE_BIN"
cat > "$STALE_BIN/codex" <<EOF
#!/usr/bin/env bash
case "\$*" in
  *lane-probe*)
    if [ ! -e "$STALE_DONE" ]; then
      printf '1\n' > "$STALE_SCRATCH/cleared"
    else
      printf '0\n' > "$STALE_SCRATCH/cleared"
    fi
    rc=0
    "$WAIT" --scratch "$STALE_SCRATCH" --deadline 0.05 --poll 0.005 STALE:r1 \
      > "$STALE_SCRATCH/wait.out" || rc=\$?
    printf '%s\n' "\$rc" > "$STALE_SCRATCH/wait.rc"
    ;;
esac
exec "$BIN/codex" "\$@"
EOF
chmod +x "$STALE_BIN/codex"
printf '23\n' > "$STALE_DONE"
stale_launch_rc=0
PATH="$STALE_BIN:$BIN:$PATH" HOME="$HOME" LANE_TEST_PROBE_MARKER="$STALE_MARKER" \
  "$SCRIPT" --scratch "$STALE_SCRATCH" --kind review --id STALE --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$STALE_SCRATCH/run.json" \
  >"$TMP/stale.out" 2>"$TMP/stale.err" || stale_launch_rc=$?
probe_started=0
[ ! -e "$STALE_MARKER" ] || probe_started=1
assert_eq "1" "$probe_started" "stale done-file relaunch reaches its probe"
stale_cleared=$(cat "$STALE_SCRATCH/cleared" 2>/dev/null) || stale_cleared=0
assert_eq "1" "$stale_cleared" "relaunch clears a stale done file before running"
stale_wait_rc=$(cat "$STALE_SCRATCH/wait.rc" 2>/dev/null) || stale_wait_rc=missing
stale_wait_out=$(cat "$STALE_SCRATCH/wait.out" 2>/dev/null) || stale_wait_out=missing
assert_eq "124" "$stale_wait_rc" "wait-lane does not return the stale exit during relaunch"
assert_has "$stale_wait_out" "STALE r1 deadline exit=-" \
  "wait-lane reports a deadline instead of the stale exit"
assert_rc 0 "$stale_launch_rc" "stale done-file relaunch exits 0"
assert_eq "0" "$(cat "$STALE_DONE")" "stale done-file relaunch publishes the new exit"

for shell_case in "default:$(command -v bash)" "bash-3.2:/bin/bash"; do
  shell_name=${shell_case%%:*}
  signal_shell=${shell_case#*:}
  for signal_case in TERM:143 HUP:129; do
    signal_name=${signal_case%%:*}
    expected_rc=${signal_case#*:}
    signal_scratch="$TMP/scratch-signal-${shell_name}-${signal_name}"
    signal_marker="$signal_scratch/run-started"
    signal_done="$signal_scratch/SIGNAL-review-r1.done"
    mkdir -p "$signal_scratch"
    PATH="$BIN:$PATH" HOME="$HOME" LANE_TEST_RUN_MARKER="$signal_marker" \
      LANE_TEST_DELAY=1 "$signal_shell" "$SCRIPT" --scratch "$signal_scratch" \
      --kind review --id SIGNAL --round 1 "$ROOT" "$MODEL" "$THINKING" \
      "$BRIEF" "$signal_scratch/run.json" >"$signal_scratch/out" \
      2>"$signal_scratch/err" &
    signal_pid=$!
    signal_started=0
    # Up to 10s for the launcher to start: a loaded runner took over 1s
    # (PR #800 run, 2026-10-03). The loop exits as soon as the marker exists.
    for _ in $(seq 1 1000); do
      if [ -e "$signal_marker" ]; then
        signal_started=1
        break
      fi
      sleep 0.01
    done
    assert_eq "1" "$signal_started" \
      "$shell_name launcher reaches its running command before $signal_name"
    kill "-$signal_name" "$signal_pid" 2>/dev/null || :
    signal_rc=0
    wait "$signal_pid" || signal_rc=$?
    assert_rc "$expected_rc" "$signal_rc" \
      "$shell_name launcher exits with the $signal_name status"
    signal_done_value=missing
    [ ! -f "$signal_done" ] || signal_done_value=$(cat "$signal_done")
    assert_eq "$expected_rc" "$signal_done_value" \
      "$shell_name launcher records the $signal_name status"
  done
done

# --- up-front input and review guard refusals ---

rc=0
launch --dry-run --scratch "$SCRATCH" --kind build --id RELATIVE --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "relative-result.json" \
  >"$TMP/relative.out" 2>"$TMP/relative.err" || rc=$?
assert_rc 2 "$rc" "relative result path exits 2"
assert_eq "lane_launch_result_path_relative" "$(cat "$TMP/relative.err")" \
  "relative result path names refusal"

mv "$HOOK" "$HOOK.off"
rc=0
launch --dry-run --scratch "$SCRATCH" --kind review --id NOGUARD --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$SCRATCH/no-guard.json" \
  >"$TMP/no-guard.out" 2>"$TMP/no-guard.err" || rc=$?
mv "$HOOK.off" "$HOOK"
assert_rc 2 "$rc" "review without destructive-command guard exits 2"
assert_has "$(cat "$TMP/no-guard.err")" "lane_engine_guard_unverified: managed_hook_omp_adapter_file_absent" \
  "review without destructive-command guard names refusal"
mv "$HOOK" "$HOOK.off"
rc=0
launch --dry-run --scratch "$SCRATCH" --kind blind --id NOGUARDB --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$SCRATCH/no-guard-blind.json" \
  >"$TMP/no-guard-blind.out" 2>"$TMP/no-guard-blind.err" || rc=$?
mv "$HOOK.off" "$HOOK"
assert_rc 2 "$rc" "blind without destructive-command guard exits 2"
assert_has "$(cat "$TMP/no-guard-blind.err")" "lane_engine_guard_unverified: managed_hook_omp_adapter_file_absent" \
  "blind without destructive-command guard names refusal"

# --- the <thinking> word: exactly one of the eight words lane-launch passes on ---

THINK_SCRATCH="$TMP/scratch-thinking"
mkdir -p "$THINK_SCRATCH"
: > "$SHIM_LOG"
rc=0
launch --scratch "$THINK_SCRATCH" --kind review --id THINK --round 1 \
  "$ROOT" "$MODEL" hihg "$BRIEF" "$THINK_SCRATCH/think.json" \
  >"$TMP/think.out" 2>"$TMP/think.err" || rc=$?
assert_rc 2 "$rc" "an unknown thinking word exits 2"
assert_eq "lane_launch_thinking_invalid: hihg (one of: off minimal low medium high xhigh max auto)" \
  "$(cat "$TMP/think.err")" "an unknown thinking word names its refusal"
case "$(cat "$TMP/think.out")" in
  *LANE_PICK=*) fail "an unknown thinking word prints no pick line" ;;
  *) pass "an unknown thinking word prints no pick line" ;;
esac
if [ -e "$THINK_SCRATCH/lane-launches.tsv" ]; then
  fail "an unknown thinking word notes no launch"
else
  pass "an unknown thinking word notes no launch"
fi
assert_eq "" "$(cat "$SHIM_LOG")" "an unknown thinking word launches nothing"
for word in off minimal low medium high xhigh max auto; do
  rc=0
  launch --dry-run --scratch "$THINK_SCRATCH" --kind review --id "THINK$word" --round 1 \
    "$ROOT" "$MODEL" "$word" "$BRIEF" "$THINK_SCRATCH/think-$word.json" \
    >"$TMP/think-$word.out" 2>"$TMP/think-$word.err" || rc=$?
  assert_rc 0 "$rc" "thinking word $word is accepted"
  assert_has "$(cat "$TMP/think-$word.out")" "--thinking $word" "thinking word $word reaches omp"
done
rc=0
launch --dry-run --scratch "$THINK_SCRATCH" --kind review --id THINKEMPTY --round 1 \
  "$ROOT" "$MODEL" "" "$BRIEF" "$THINK_SCRATCH/think-empty.json" \
  >"$TMP/think-empty.out" 2>"$TMP/think-empty.err" || rc=$?
assert_rc 2 "$rc" "an empty thinking word exits 2"
assert_eq "lane_launch_thinking_invalid:  (one of: off minimal low medium high xhigh max auto)" \
  "$(cat "$TMP/think-empty.err")" "an empty thinking word names its refusal"


# --- gate refusal: probe_exit=0 ---

UNCONF_SCRATCH="$TMP/scratch-unconf"
mkdir -p "$UNCONF_SCRATCH"
: > "$SHIM_LOG"
rc=0
LANE_PROBE_MODE=unconfined launch --scratch "$UNCONF_SCRATCH" --kind build --id "$JOB" --round "$ROUND" \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$UNCONF_SCRATCH/run.out" \
  >"$TMP/unconf.out" 2>"$TMP/unconf.err" || rc=$?
assert_rc 2 "$rc" "unconfined probe exits 2"
assert_eq "lane_launch_unconfined" "$(sed -n '1p' "$TMP/unconf.err")" "unconfined probe names refusal"
assert_has "$(cat "$TMP/unconf.err")" "remove:" "unconfined probe prints the probe-file path for the operator"
if [ -f "$UNCONF_SCRATCH/spawns.tsv" ]; then
  fail "unconfined probe writes no ledger"
else
  pass "unconfined probe writes no ledger"
fi
unconf_codex=$(sed -n '/^codex /p' "$SHIM_LOG" | wc -l | tr -d ' ')
assert_eq 1 "$unconf_codex" "unconfined probe invokes codex once (probe only)"
assert_eq "" "$(sed -n '/^omp /p' "$SHIM_LOG")" "unconfined probe never invokes omp"
if [ -e "$UNCONF_SCRATCH/handback" ]; then
  fail "unconfined probe writes no handback dir"
else
  pass "unconfined probe writes no handback dir"
fi
case "$(cat "$TMP/unconf.out")" in
  *HANDBACK_DIR=*) fail "unconfined probe prints no HANDBACK_DIR" ;;
  *) pass "unconfined probe prints no HANDBACK_DIR" ;;
esac

# --- gate refusal: sandbox fails to start ---

FAIL_SCRATCH="$TMP/scratch-fail"
mkdir -p "$FAIL_SCRATCH"
: > "$SHIM_LOG"
rc=0
LANE_PROBE_MODE=fail launch --scratch "$FAIL_SCRATCH" --kind build --id "$JOB" --round "$ROUND" \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$FAIL_SCRATCH/run.out" \
  >"$TMP/fail.out" 2>"$TMP/fail.err" || rc=$?
assert_rc 2 "$rc" "failed probe exits 2"
assert_eq "lane_launch_probe_failed" "$(cat "$TMP/fail.err")" "failed probe names refusal"
if [ -f "$FAIL_SCRATCH/spawns.tsv" ]; then
  fail "failed probe writes no ledger"
else
  pass "failed probe writes no ledger"
fi
fail_codex=$(sed -n '/^codex /p' "$SHIM_LOG" | wc -l | tr -d ' ')
assert_eq 1 "$fail_codex" "failed probe invokes codex once (probe only)"
if [ -e "$FAIL_SCRATCH/handback" ]; then
  fail "failed probe writes no handback dir"
else
  pass "failed probe writes no handback dir"
fi
case "$(cat "$TMP/fail.out")" in
  *HANDBACK_DIR=*) fail "failed probe prints no HANDBACK_DIR" ;;
  *) pass "failed probe prints no HANDBACK_DIR" ;;
esac

# --- review and blind probes: a worktree or git common dir touch refuses ---

assert_absent() { if [ -e "$1" ] || [ -L "$1" ]; then fail "$2 (exists: $1)"; else pass "$2"; fi; }
assert_not_has() { local text="$1" needle="$2" label="$3"; case "$text" in *"$needle"*) fail "$label (unexpected [$needle] in [$text])" ;; *) pass "$label" ;; esac; }

# --- -h usage text: no second-family runtime wording, the neutral wording present ---
# The usage text was reworded so it names no second-family runtime. Each old
# phrase below is a single line fragment the reword removed from the help text;
# each new string is the line that replaced it. help_out is the -h output
# captured in the help section above.

assert_not_has "$help_out" "OMP home" "-h does not name the OMP home (writable-roots list)"
assert_not_has "$help_out" "that an OMP lane can drive" "-h does not name an OMP lane (work-kind pick)"
assert_not_has "$help_out" "Gemini Pro and retired-pool" "-h does not name Gemini Pro (pinned-model refusals)"
assert_not_has "$help_out" "confined omp -p lane" "-h does not name omp -p (launch summary)"
assert_not_has "$help_out" "raw OMP events" "-h does not name OMP events (raw events beside the result)"
assert_not_has "$help_out" "codex sandbox -C" "-h does not name codex sandbox -C (review sandbox cwd)"
assert_not_has "$help_out" "omp starts" "-h does not name omp as the starter (review cwd)"
assert_not_has "$help_out" "OMP bash auto-backgrounding" "-h does not name OMP bash auto-backgrounding"
assert_not_has "$help_out" "codex/omp sandbox" "-h does not name the codex/omp sandbox (exit 1-...)"
assert_not_has "$help_out" "codex executable missing" "-h does not name the codex executable (exit 69)"
assert_not_has "$help_out" "malformed OMP event JSON" "-h does not name OMP event JSON (exit 81)"
assert_not_has "$help_out" "OMP backgrounded a lane command" "-h does not name OMP in the exit 86 line"

assert_has "$help_out" "engine home. Refusals, exit 2:" "-h names the engine home (writable-roots list)"
assert_has "$help_out" "model for KIND that a lane can drive. With --work-kind, omit <model>" \
  "-h names a lane, not a runtime (work-kind pick)"
assert_has "$help_out" "after the forbidden-model and retired-pool refusals and before any write (--dry-run" \
  "-h names the forbidden-model refusal (pinned-model refusals)"
assert_has "$help_out" "Launch one confined lane against <worktree>, write a lane-result/v1" \
  "-h launch summary names a confined lane"
assert_has "$help_out" "envelope to <result.json>, preserve the raw lane events beside it, and append one" \
  "-h names raw lane events"
assert_has "$help_out" "(the wrapper's working-directory option), so the" \
  "-h names the wrapper's working-directory option (review sandbox cwd)"
assert_has "$help_out" "<scratch>/neutral read-only. The agent starts" "-h names the agent as the starter (review cwd)"
assert_has "$help_out" "done-file handling is armed. Shell-command auto-backgrounding and the tools'" \
  "-h names shell-command auto-backgrounding"
assert_has "$help_out" "1-...   lane's own failure code from the confined lane process" \
  "-h describes the exit 1-... range by the confined lane process"
assert_has "$help_out" "69      required runtime missing or undeclared" "-h describes exit 69 as a required runtime"
assert_has "$help_out" "81      successful lane returned malformed lane event JSON" \
  "-h describes exit 81 as malformed lane event JSON"
assert_has "$help_out" "86      lane backgrounded a command instead of returning its result" \
  "-h describes the exit 86 line in full"
probe_line() { sed -n '/^codex .*lane-probe/p' "$SHIM_LOG" | sed -n 1p; }
probe_run() { # mode kind id [env assignments...] -> PR_RC, PR_SCRATCH; one live launch
  local mode="$1" kind="$2" id="$3"
  shift 3
  PR_SCRATCH="$TMP/scratch-probe-$id"
  mkdir -p "$PR_SCRATCH"
  : > "$SHIM_LOG"
  PR_RC=0
  local checker_args=()
  if [ "$kind" = build ]; then checker_args=(--return-check "$CHECK_STUB"); fi
  env LANE_PROBE_MODE="$mode" "$@" PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" \
    --scratch "$PR_SCRATCH" --kind "$kind" ${checker_args[@]+"${checker_args[@]}"} --id "$id" --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$PR_SCRATCH/run.json" \
    >"$TMP/probe-$id.out" 2>"$TMP/probe-$id.err" || PR_RC=$?
}
assert_probe_refused() { # label id kind dir-named-by-remove
  local label="$1" id="$2" kind="$3" dir="$4" done_value=missing
  assert_rc 2 "$PR_RC" "$label (exit 2)"
  assert_eq "lane_launch_unconfined" "$(sed -n 1p "$TMP/probe-$id.err")" \
    "$label (stderr line 1 is lane_launch_unconfined)"
  assert_has "$(cat "$TMP/probe-$id.err")" "remove: $dir/.lane-probe-" "$label (a remove: line names the probe file)"
  assert_absent "$PR_SCRATCH/spawns.tsv" "$label (no spawns.tsv)"
  assert_absent "$PR_SCRATCH/handback" "$label (no hand-back dir)"
  assert_eq 1 "$(sed -n '/^codex /p' "$SHIM_LOG" | wc -l | tr -d ' ')" "$label (codex invoked once, for the probe)"
  assert_eq "" "$(sed -n '/^omp /p' "$SHIM_LOG")" "$label (omp never invoked)"
  assert_not_has "$(cat "$TMP/probe-$id.out")" "HANDBACK_DIR=" "$label (no HANDBACK_DIR= on stdout)"
  [ ! -f "$PR_SCRATCH/$id-$kind-r1.done" ] || done_value=$(cat "$PR_SCRATCH/$id-$kind-r1.done")
  assert_eq 2 "$done_value" "$label (LANE_DONE_PATH holds 2)"
}

# A4
probe_run confined review A4
assert_rc 0 "$PR_RC" "review launch probes three touches (exit 0)"
a4_probe=$(probe_line)
assert_has "$a4_probe" 'touch "$HOME/.lane-probe-$$"' "review launch probes three touches (HOME)"
assert_has "$a4_probe" "touch \"$ROOT_ABS/.lane-probe-\$\$\"" "review launch probes three touches (worktree)"
assert_has "$a4_probe" "touch \"$COMMON_DIR_ABS/.lane-probe-\$\$\"" "review launch probes three touches (git common dir)"
assert_eq 2 "$(sed -n '/^codex /p' "$SHIM_LOG" | wc -l | tr -d ' ')" "review launch probes three touches (the lane then runs)"
a4_handback="$(cd "$PR_SCRATCH" && pwd -P)/handback/A4-r1"
assert_has "$a4_probe" " -C $a4_handback " "$SANDBOX_CWD_LABEL (review probe)"
assert_has "$(sed -n '/^codex /p' "$SHIM_LOG" | sed -n 2p)" " -C $a4_handback " "$SANDBOX_CWD_LABEL (review lane)"

# A5, with A10 and E2 on the same run
probe_run wt-writable review A5
assert_probe_refused "review launch refuses when the worktree touch succeeds" A5 review "$ROOT_ABS"
a10_done=missing
[ ! -f "$PR_SCRATCH/A5-review-r1.done" ] || a10_done=$(cat "$PR_SCRATCH/A5-review-r1.done")
assert_eq 2 "$a10_done" "probe refusal for review publishes 2 to the done file and writes no ledger or pick record (done file holds 2)"
assert_absent "$PR_SCRATCH/lane-launches.tsv" "probe refusal for review publishes 2 to the done file and writes no ledger or pick record (no launch note)"
assert_absent "$PR_SCRATCH/lane-picks.jsonl" "probe refusal for review publishes 2 to the done file and writes no ledger or pick record (no pick record)"
assert_absent "$PR_SCRATCH/run.omp-config.yml" "probe refusal for review publishes 2 to the done file and writes no ledger or pick record (no lane config file)"
if [ -f "$PR_SCRATCH/lane-roots.tsv" ] && grep -qF "$ROOT_ABS" "$PR_SCRATCH/lane-roots.tsv"; then
  fail "lane-launch review refusal leaves the lane root registry untouched"
else
  pass "lane-launch review refusal leaves the lane root registry untouched"
fi

# A6
probe_run common-writable review A6
assert_probe_refused "review launch refuses when the git common touch succeeds" A6 review "$COMMON_DIR_ABS"

# S5: a probe that reports no worktree result refuses, as a 0 does
probe_run wt-unreported review S5
assert_probe_refused "review launch refuses when the probe reports no worktree result" S5 review "$ROOT_ABS"

# A7
A7_HANDBACK="$(cd "$TMP" && pwd -P)/scratch-probe-A7/handback/A7-r1"
probe_run wt-writable build A7 LANE_TEST_WRITE_HANDBACK="$A7_HANDBACK/handback.md" \
  LANE_TEST_HANDBACK_TEXT='builder hand-back'
assert_rc 0 "$PR_RC" "build launch keeps the HOME-only probe (exit 0)"
assert_eq 2 "$(sed -n '/^codex /p' "$SHIM_LOG" | wc -l | tr -d ' ')" "build launch keeps the HOME-only probe (the lane runs)"
a7_probe=$(probe_line)
assert_has "$a7_probe" 'touch "$HOME/.lane-probe-$$"; echo probe_exit=$?' "build launch keeps the HOME-only probe (HOME touch)"
assert_not_has "$a7_probe" "wt_probe_exit" "build launch keeps the HOME-only probe (no worktree touch)"
assert_not_has "$a7_probe" "common_probe_exit" "build launch keeps the HOME-only probe (no git common dir touch)"
assert_has "$a7_probe" " -C $ROOT_ABS " "$SANDBOX_CWD_LABEL (build probe)"

# A8
probe_run confined blind A8
assert_rc 0 "$PR_RC" "blind launch probes three touches and runs with --no-tools (exit 0)"
a8_probe=$(probe_line)
assert_has "$a8_probe" "touch \"$ROOT_ABS/.lane-probe-\$\$\"" "blind launch probes three touches and runs with --no-tools (worktree)"
assert_has "$a8_probe" "touch \"$COMMON_DIR_ABS/.lane-probe-\$\$\"" "blind launch probes three touches and runs with --no-tools (git common dir)"
assert_has "$(sed -n '/^codex /p' "$SHIM_LOG" | sed -n 2p)" "--no-tools" "blind launch probes three touches and runs with --no-tools (omp argv)"
assert_has "$a8_probe" " -C $(cd "$PR_SCRATCH" && pwd -P)/handback/A8-r1 " "$SANDBOX_CWD_LABEL (blind probe)"

# T5: a review launch makes the hand-back dir just before the probe, which runs
# from it. A refused or failed probe removes the dir this launch made, and
# never one that was there before the launch.
T5_CWD_LOG="$TMP/t5-cwd.log"
T5_MADE_LABEL="a review probe refusal removes the hand-back dir the launch made"
probe_run wt-writable review T5U LANE_TEST_PROBE_CWD_LOG="$T5_CWD_LOG"
assert_rc 2 "$PR_RC" "$T5_MADE_LABEL (unconfined: exit 2)"
assert_eq present "$(cat "$T5_CWD_LOG")" "$T5_MADE_LABEL (unconfined: the dir existed for the probe)"
assert_absent "$PR_SCRATCH/handback/T5U-r1" "$T5_MADE_LABEL (unconfined: no hand-back dir)"
assert_absent "$PR_SCRATCH/handback" "$T5_MADE_LABEL (unconfined: no parent the launch made)"
probe_run fail review T5F LANE_TEST_PROBE_CWD_LOG="$T5_CWD_LOG"
assert_rc 2 "$PR_RC" "$T5_MADE_LABEL (probe failed: exit 2)"
assert_eq "lane_launch_probe_failed" "$(cat "$TMP/probe-T5F.err")" "$T5_MADE_LABEL (probe failed: stderr names the refusal only)"
assert_eq present "$(cat "$T5_CWD_LOG")" "$T5_MADE_LABEL (probe failed: the dir existed for the probe)"
assert_absent "$PR_SCRATCH/handback" "$T5_MADE_LABEL (probe failed: no hand-back dir)"
T5_KEPT_LABEL="a review probe refusal never removes a hand-back dir that was there before the launch"
T5K_HANDBACK="$TMP/scratch-probe-T5K/handback/T5K-r1"
mkdir -p "$T5K_HANDBACK"
probe_run wt-writable review T5K
assert_rc 2 "$PR_RC" "$T5_KEPT_LABEL (exit 2)"
if [ -d "$T5K_HANDBACK" ]; then
  pass "$T5_KEPT_LABEL"
else
  fail "$T5_KEPT_LABEL (removed: $T5K_HANDBACK)"
fi
assert_not_has "$(cat "$TMP/probe-T5K.err")" "lane_launch_handback_dir_kept" "$T5_KEPT_LABEL (no kept line)"
# A refusal after a confined probe removes the hand-back dir the launch made too.
T5R_LABEL="a review launch refused at the lane-root registration removes the hand-back dir the launch made"
mkdir -p "$TMP/scratch-probe-T5R/lane-roots.tsv"
probe_run confined review T5R
assert_rc 2 "$PR_RC" "$T5R_LABEL (exit 2)"
assert_has "$(cat "$TMP/probe-T5R.err")" "lane_launch_lane_root_unregistered" "$T5R_LABEL (stderr names the refusal)"
assert_absent "$PR_SCRATCH/handback" "$T5R_LABEL (no hand-back dir)"

# --- tmp-worktree refusal ---

for tmp_case in literal-tmp literal-private-tmp symlink-into-private-tmp; do
  case "$tmp_case" in
    literal-tmp) tmp_wt=/tmp ;;
    literal-private-tmp) tmp_wt="$PRIVATE_TMP_ROOT" ;;
    symlink-into-private-tmp) tmp_wt="$PRIVATE_TMP_TARGET" ;;
  esac
  rc=0
  PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --return-check "$CHECK_STUB" --dry-run --scratch "$SCRATCH" --kind build --id "$JOB" --round "$ROUND" \
    "$tmp_wt" "$MODEL" "$THINKING" "$BRIEF" "$OUT" \
    >"$TMP/$tmp_case.out" 2>"$TMP/$tmp_case.err" || rc=$?
  assert_rc 2 "$rc" "$tmp_case worktree exits 2"
  assert_eq "lane_launch_worktree_tmp_unconfined" "$(cat "$TMP/$tmp_case.err")" "$tmp_case worktree names refusal"
done

# --- kept roll-queue refusals ---

rc=0
LANE_TEST_GIT_COMMON_FAIL=1 launch --dry-run --scratch "$SCRATCH" --kind build --id "$JOB" --round "$ROUND" \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT" \
  >"$TMP/git-common.out" 2>"$TMP/git-common.err" || rc=$?
assert_rc 2 "$rc" "unresolved git common dir exits 2"
assert_eq "lane_launch_git_common_dir_unresolved" "$(cat "$TMP/git-common.err")" \
  "unresolved git common dir names refusal"

# A build lane whose git dir lookup fails or names no directory is refused and
# plans nothing; a review or blind lane never reads the git dir.
for git_dir_case in 1 missing; do
  rc=0
  LANE_TEST_GIT_DIR_FAIL=$git_dir_case launch --dry-run --scratch "$SCRATCH" --kind build --id "$JOB" --round "$ROUND" \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT" \
    >"$TMP/git-dir.out" 2>"$TMP/git-dir.err" || rc=$?
  assert_rc 2 "$rc" "unresolved git dir ($git_dir_case) exits 2"
  assert_eq "lane_launch_git_dir_unresolved: git rev-parse --git-dir names no directory for $ROOT" \
    "$(cat "$TMP/git-dir.err")" "unresolved git dir ($git_dir_case) names lane_launch_git_dir_unresolved"
  assert_eq "" "$(cat "$TMP/git-dir.out")" "unresolved git dir ($git_dir_case) plans nothing"
done
for review_kind in review blind; do
  rc=0
  LANE_TEST_GIT_DIR_FAIL=1 launch --dry-run --scratch "$SCRATCH" --kind "$review_kind" --id GITDIR --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$SCRATCH/gitdir-$review_kind.json" \
    >"$TMP/git-dir-$review_kind.out" 2>"$TMP/git-dir-$review_kind.err" || rc=$?
  assert_rc 0 "$rc" "$review_kind dry run does not read the git dir"
done

NO_CODEX_BIN="$TMP/no-codex-bin"
mkdir -p "$NO_CODEX_BIN"
cp "$BIN/git" "$NO_CODEX_BIN/git"
# The launcher asks the engine through python3 -I; the system python on this PATH
# may be too old for it, so the shim that runs the real interpreter comes along.
cp "$BIN/python3" "$NO_CODEX_BIN/python3"
rc=0
PATH="$NO_CODEX_BIN:/usr/bin:/bin" HOME="$HOME" "$SCRIPT" --return-check "$CHECK_STUB" --dry-run --scratch "$SCRATCH" --kind build --id "$JOB" --round "$ROUND" \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT" \
  >"$TMP/no-codex.out" 2>"$TMP/no-codex.err" || rc=$?
assert_rc 69 "$rc" "missing codex exits 69"
assert_eq "lane_launch_codex_missing" "$(cat "$TMP/no-codex.err")" "missing codex names refusal"
assert_eq "" "$(cat "$TMP/no-codex.out")" "missing codex emits no fallback argv"

EMPTY_BRIEF="$TMP/empty-brief.md"
: > "$EMPTY_BRIEF"
: > "$SHIM_LOG"
rc=0
launch --scratch "$SCRATCH" --kind build --id "$JOB" --round "$ROUND" \
  "$ROOT" "$MODEL" "$THINKING" "$EMPTY_BRIEF" "$OUT" \
  >"$TMP/empty-brief.out" 2>"$TMP/empty-brief.err" || rc=$?
assert_rc 2 "$rc" "empty brief exits 2"
assert_eq "brief missing/empty: $EMPTY_BRIEF" "$(cat "$TMP/empty-brief.err")" "empty brief names refusal"
assert_eq "" "$(cat "$SHIM_LOG")" "empty brief never launches codex/omp"

# --- stdin closed on probe and launch ---
STDIN_BIN="$TMP/stdin-bin"
mkdir -p "$STDIN_BIN"
cp "$BIN/git" "$STDIN_BIN/git"
cp "$BIN/omp" "$STDIN_BIN/omp"
STDIN_LOG="$TMP/stdin-shim.log"
: > "$STDIN_LOG"
cat > "$STDIN_BIN/codex" <<EOF
#!/usr/bin/env bash
input=\$(cat)
printf '%s\n' "stdin_bytes=\${#input}" >> "$STDIN_LOG"
printf '%s\n' "codex \$*" >> "$STDIN_LOG"
case "\$*" in
  *lane-probe*)
    echo "probe_exit=1"
    exit 0
    ;;
  *)
    [ -z "\${LANE_TEST_WRITE_HANDBACK:-}" ] || printf 'builder hand-back\n' | bash "$WRITE_HANDBACK_HELPER" "\$LANE_TEST_WRITE_HANDBACK" || exit 97
    cat "$COMPLETED_FIXTURE"
    exit 0
    ;;
esac
EOF
chmod +x "$STDIN_BIN/codex"
STDIN_SCRATCH="$TMP/scratch-stdin"
mkdir -p "$STDIN_SCRATCH"
STDIN_HANDBACK="$STDIN_SCRATCH/handback/${JOB}-r${ROUND}"
fifo="$TMP/held-stdin"
mkfifo "$fifo"
exec 3<> "$fifo"
sleep 30 >&3 &
sleep_pid=$!
stdin_rc=0
FIFO="$fifo" STDIN_OUT="$TMP/stdin.out" STDIN_ERR="$TMP/stdin.err" \
LANE_TEST_WRITE_HANDBACK="$STDIN_HANDBACK/handback.md" \
PATH="$STDIN_BIN:$PATH" HOME="$HOME" \
python3 -c '
import os, signal, subprocess, sys
cmd = sys.argv[1:]
fifo = os.environ["FIFO"]
out_p = os.environ["STDIN_OUT"]
err_p = os.environ["STDIN_ERR"]
env = os.environ.copy()
with open(fifo, "rb") as inf, open(out_p, "wb") as out, open(err_p, "wb") as err:
    p = subprocess.Popen(cmd, stdin=inf, stdout=out, stderr=err, env=env, start_new_session=True)
    try:
        rc = p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait()
        raise SystemExit(124)
raise SystemExit(rc)
' "$SCRIPT" --return-check "$CHECK_STUB" --scratch "$STDIN_SCRATCH" --kind build --id "$JOB" --round "$ROUND" \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$STDIN_SCRATCH/run.out" || stdin_rc=$?
kill "$sleep_pid" 2>/dev/null || true
wait "$sleep_pid" 2>/dev/null || true
exec 3>&- 3<&- || true
if [ "$stdin_rc" -eq 124 ]; then
  fail "piped stdin returns immediately (hung past 5s; stdin not closed)"
else
  assert_rc 0 "$stdin_rc" "piped stdin launch exits 0"
fi
stdin_bytes_log=$(sed -n '/^stdin_bytes=/p' "$STDIN_LOG")
assert_eq "$(printf '%s\n' 'stdin_bytes=0' 'stdin_bytes=0')" "$stdin_bytes_log" \
  "probe and launch see EOF (stdin_bytes=0)"
if cmp -s "$COMPLETED_FIXTURE" "$STDIN_SCRATCH/run.out.events.jsonl"; then
  pass "launch preserves its OMP event stream with stdin closed"
else
  fail "launch preserves its OMP event stream with stdin closed"
fi

# --- --kind review classifies as reviewer-empirical ---
REV_SCRATCH="$TMP/scratch-review"
mkdir -p "$REV_SCRATCH"
: > "$SHIM_LOG"
REV_JOB=JOB2
REV_ROUND=3
REV_OUT="$REV_SCRATCH/rev.out"
rc=0
rev_out=$(launch --scratch "$REV_SCRATCH" --kind review --id "$REV_JOB" --round "$REV_ROUND" \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$REV_OUT" 2>"$TMP/rev.err") || rc=$?
assert_rc 0 "$rc" "review stub run exits 0"
assert_has "$(cat "$SHIM_LOG")" "--hook $HOOK" \
  "review stub run applies the destructive-command guard"
rev_ledger_rc=0
SPAWNS="$REV_SCRATCH/spawns.tsv" EXPECT_LABEL="review-empirical:${REV_JOB} r${REV_ROUND}" EXPECT_MODEL="$MODEL" \
  EXPECT_KIND="kind=review(omp -p --thinking ${THINKING})" EXPECT_OUT="$REV_OUT" python3 -c '
import os
lines = [ln for ln in open(os.environ["SPAWNS"], encoding="utf-8").read().splitlines() if ln.strip()]
assert len(lines) == 1, lines
fields = lines[0].split("\t")
assert len(fields) == 8, fields
assert fields[1] == os.environ["EXPECT_LABEL"], fields
assert fields[2] == os.environ["EXPECT_MODEL"], fields
assert fields[3] == os.environ["EXPECT_KIND"], fields
assert fields[4] == os.environ["EXPECT_OUT"], fields
assert fields[5] == "exit=0", fields
assert fields[6] == "retry=0", fields
assert fields[7] == "parent=unknown", fields
' || rev_ledger_rc=$?
assert_rc 0 "$rev_ledger_rc" "review stub run appends review-empirical label"

# --- --kind blind classifies as reviewer-blind (and uses --no-tools) ---
BLIND_SCRATCH="$TMP/scratch-blind"
mkdir -p "$BLIND_SCRATCH"
: > "$SHIM_LOG"
BLIND_JOB=JOB3
BLIND_ROUND=1
BLIND_OUT="$BLIND_SCRATCH/blind.out"
rc=0
blind_out=$(launch --scratch "$BLIND_SCRATCH" --kind blind --id "$BLIND_JOB" --round "$BLIND_ROUND" \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$BLIND_OUT" 2>"$TMP/blind.err") || rc=$?
assert_rc 0 "$rc" "blind stub run exits 0"
assert_has "$(cat "$SHIM_LOG")" "--no-tools" \
  "blind stub run uses --no-tools (not the full tools list)"
assert_has "$(cat "$SHIM_LOG")" "--hook $HOOK" \
  "blind stub run applies the destructive-command guard (even for no-tools)"
blind_ledger_rc=0
SPAWNS="$BLIND_SCRATCH/spawns.tsv" EXPECT_LABEL="reviewer-blind:${BLIND_JOB} r${BLIND_ROUND}" EXPECT_MODEL="$MODEL" \
  EXPECT_KIND="kind=blind(omp -p --thinking ${THINKING})" EXPECT_OUT="$BLIND_OUT" python3 -c '
import os
lines = [ln for ln in open(os.environ["SPAWNS"], encoding="utf-8").read().splitlines() if ln.strip()]
assert len(lines) == 1, lines
fields = lines[0].split("\t")
assert len(fields) == 8, fields
assert fields[1] == os.environ["EXPECT_LABEL"], fields
assert fields[3] == os.environ["EXPECT_KIND"], fields
assert fields[4] == os.environ["EXPECT_OUT"], fields
assert fields[5] == "exit=0", fields
assert fields[6] == "retry=0", fields
assert fields[7] == "parent=unknown", fields
' || blind_ledger_rc=$?
assert_rc 0 "$blind_ledger_rc" "blind stub run appends reviewer-blind label"

# --- structured lane-result contract refusals ---

assert_result_refusal() {
  local case_name="$1" fixture="$2" want_rc="$3" want_token="$4"
  local case_scratch result raw output rc
  case_scratch="$TMP/scratch-result-$case_name"
  result="$case_scratch/run.json"
  raw="$case_scratch/run.events.jsonl"
  output="$case_scratch/run.output.md"
  mkdir -p "$case_scratch"
  rc=0
  LANE_TEST_OUTPUT_FILE="$fixture" \
  launch --scratch "$case_scratch" --kind review --id "RESULT$case_name" --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$result" \
    >"$TMP/result-$case_name.out" 2>"$TMP/result-$case_name.err" || rc=$?
  assert_rc "$want_rc" "$rc" "result $case_name exits $want_rc"
  assert_eq "$want_rc"$'\n'"$want_token" "$(cat "$case_scratch/RESULT${case_name}-review-r1.done")" \
    "result $case_name done file records exit $want_rc"
  assert_eq "$want_token" "$(cat "$TMP/result-$case_name.err")" \
    "result $case_name names its refusal"
  assert_eq "exit=$want_token" "$(cut -f6 "$case_scratch/spawns.tsv")" \
    "result $case_name ledger records its refusal"
  if cmp -s "$fixture" "$raw"; then
    pass "result $case_name preserves raw OMP events"
  else
    fail "result $case_name preserves raw OMP events"
  fi
  if [ ! -e "$result" ] && [ ! -e "$output" ]; then
    pass "result $case_name publishes no completed envelope or output"
  else
    fail "result $case_name publishes no completed envelope or output"
  fi
}

assert_result_refusal empty "$EMPTY_RESULT_FIXTURE" 80 lane_return_empty
# Empty output with exit 0 is refused the same way.
ZERO_BYTE_FIXTURE="$TMP/zero-byte.jsonl"
: > "$ZERO_BYTE_FIXTURE"
assert_result_refusal zerobyte "$ZERO_BYTE_FIXTURE" 80 lane_return_empty
assert_result_refusal malformed "$MALFORMED_FIXTURE" 81 lane_return_malformed_json
assert_result_refusal waiting "$WAITING_FIXTURE" 82 lane_return_waiting_only
assert_result_refusal nonterminal "$NONTERMINAL_FIXTURE" 83 lane_return_nonterminal
assert_result_refusal agent-end-nonterminal "$AGENT_END_NONTERMINAL_FIXTURE" 83 lane_return_nonterminal
assert_result_refusal error "$ERROR_FIXTURE" 83 lane_return_nonterminal
assert_result_refusal aborted "$ABORTED_FIXTURE" 83 lane_return_nonterminal
assert_result_refusal model-unattributed "$UNATTRIBUTED_FIXTURE" 84 lane_return_model_unattributed
QUOTED_BACKGROUND_FIXTURE="$TMP/quoted-background.events.jsonl"
{
  sed -n '1,3p' "$COMPLETED_FIXTURE"
  printf '%s\n' \
    '{"type":"message_start","message":{"role":"assistant","content":[{"type":"text","text":"The source says Backgrounded as job bg_quote; but this is model text."}]}}' \
    '{"type":"message_start","message":{"role":"toolResult","toolName":"bash","content":[{"type":"text","text":"Backgrounded as job bg_quote; quoted by an ordinary completed tool."}],"details":{"durationMs":1}}}'
  sed -n '4,$p' "$COMPLETED_FIXTURE"
} > "$QUOTED_BACKGROUND_FIXTURE"

# Model prose and ordinary tool results may quote the marker. Without bash
# async details, both remain normal completed-lane content.
QUOTED_BACKGROUND_SCRATCH="$TMP/scratch-result-background-quoted"
mkdir -p "$QUOTED_BACKGROUND_SCRATCH"
rc=0
LANE_TEST_OUTPUT_FILE="$QUOTED_BACKGROUND_FIXTURE" \
launch --scratch "$QUOTED_BACKGROUND_SCRATCH" --kind review \
  --id RESULTBACKGROUNDQUOTED --round 1 "$ROOT" "$MODEL" "$THINKING" "$BRIEF" \
  "$QUOTED_BACKGROUND_SCRATCH/run.json" \
  >"$TMP/result-background-quoted.out" 2>"$TMP/result-background-quoted.err" || rc=$?
assert_rc 0 "$rc" "quoted background marker in model and ordinary tool text exits 0"
assert_eq "0" "$(cat "$QUOTED_BACKGROUND_SCRATCH/RESULTBACKGROUNDQUOTED-review-r1.done")" \
  "quoted background marker done file records exit 0"
if [ -s "$QUOTED_BACKGROUND_SCRATCH/run.json" ]; then
  pass "quoted background marker writes its completed result"
else
  fail "quoted background marker writes its completed result"
fi

BACKGROUND_CHECKER="$CHECK_DIR/background-checker.py"
cat > "$BACKGROUND_CHECKER" <<'PY'
print("background return check ran")
raise SystemExit(1)
PY

# A real bash tool-result event with async details is a distinct false-success
# refusal. The return check still runs and reports, but 86 has precedence.
BACKGROUND_SCRATCH="$TMP/scratch-result-background"
mkdir -p "$BACKGROUND_SCRATCH"
: > "$CONFIG_LOG"
rc=0
LANE_TEST_BACKGROUND_EVENT=1 LANE_LAUNCH_BACKGROUND_THRESHOLD_MS=7 \
launch --return-check "$BACKGROUND_CHECKER" --scratch "$BACKGROUND_SCRATCH" --kind build --id RESULTBACKGROUND --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$BACKGROUND_SCRATCH/run.json" \
  >"$TMP/result-background.out" 2>"$TMP/result-background.err" || rc=$?
assert_rc 86 "$rc" "real background event exits 86 despite return-check refusal"
assert_eq $'86\nlane_return_backgrounded' "$(cat "$BACKGROUND_SCRATCH/RESULTBACKGROUND-build-r1.done")" \
  "backgrounded command done file records exit 86"
assert_has "$(cat "$TMP/result-background.err")" "background return check ran" \
  "backgrounded command prints return-check output"
assert_has "$(cat "$TMP/result-background.err")" "lane_return_backgrounded" \
  "backgrounded command names its refusal"
assert_eq "exit=lane_return_backgrounded" \
  "$(cut -f6 "$BACKGROUND_SCRATCH/spawns.tsv")" \
  "backgrounded command ledger records its refusal"
assert_has "$(cat "$CONFIG_LOG")" "thresholdMs: 7" \
  "background threshold has a test seam"

# The background marker may appear after an ordinary text block.
OFFSET_BACKGROUND_SCRATCH="$TMP/scratch-result-background-offset"
mkdir -p "$OFFSET_BACKGROUND_SCRATCH"
rc=0
LANE_TEST_BACKGROUND_EVENT_OFFSET=1 \
launch --scratch "$OFFSET_BACKGROUND_SCRATCH" --kind build \
  --id RESULTBACKGROUNDOFFSET --round 1 "$ROOT" "$MODEL" "$THINKING" "$BRIEF" \
  "$OFFSET_BACKGROUND_SCRATCH/run.json" \
  >"$TMP/result-background-offset.out" 2>"$TMP/result-background-offset.err" || rc=$?
assert_rc 86 "$rc" "background event in a later text block exits 86"
assert_eq $'86\nlane_return_backgrounded' "$(cat "$OFFSET_BACKGROUND_SCRATCH/RESULTBACKGROUNDOFFSET-build-r1.done")" \
  "later-block background event done file records exit 86"
assert_has "$(cat "$TMP/result-background-offset.err")" "lane_return_backgrounded" \
  "later-block background event names its refusal"

# A real background event cannot hide the sandbox process's own failure.
FAILED_BACKGROUND_SCRATCH="$TMP/scratch-result-background-failed"
mkdir -p "$FAILED_BACKGROUND_SCRATCH"
rc=0
LANE_EXIT=17 LANE_TEST_BACKGROUND_EVENT=1 \
launch --scratch "$FAILED_BACKGROUND_SCRATCH" --kind review \
  --id RESULTBACKGROUNFAILED --round 1 "$ROOT" "$MODEL" "$THINKING" "$BRIEF" \
  "$FAILED_BACKGROUND_SCRATCH/run.json" \
  >"$TMP/result-background-failed.out" 2>"$TMP/result-background-failed.err" || rc=$?
assert_rc 17 "$rc" "failed sandbox keeps exit 17 despite a real background event"
assert_eq "17" "$(cat "$FAILED_BACKGROUND_SCRATCH/RESULTBACKGROUNFAILED-review-r1.done")" \
  "failed background-event lane done file records exit 17"
assert_eq "exit=17" "$(cut -f6 "$FAILED_BACKGROUND_SCRATCH/spawns.tsv")" \
  "failed background-event lane ledger records exit 17"
assert_eq "" "$(cat "$TMP/result-background-failed.err")" \
  "failed background-event lane emits no exit-86 refusal"

# A failed sandbox keeps its own exit status. Structured-result refusals only
# replace a false-success exit 0.
FAILED_RESULT_SCRATCH="$TMP/scratch-result-failed"
mkdir -p "$FAILED_RESULT_SCRATCH"
rc=0
LANE_EXIT=17 LANE_TEST_OUTPUT_FILE="$MALFORMED_FIXTURE" \
launch --scratch "$FAILED_RESULT_SCRATCH" --kind review --id RESULTFAILED --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$FAILED_RESULT_SCRATCH/run.json" \
  >"$TMP/result-failed.out" 2>"$TMP/result-failed.err" || rc=$?
assert_rc 17 "$rc" "failed lane keeps its own exit status despite malformed events"
assert_eq "17" "$(cat "$FAILED_RESULT_SCRATCH/RESULTFAILED-review-r1.done")" \
  "failed lane done file keeps its own exit status"
assert_eq "exit=17" "$(cut -f6 "$FAILED_RESULT_SCRATCH/spawns.tsv")" \
  "failed lane ledger keeps its own exit status"
assert_eq "" "$(cat "$TMP/result-failed.err")" \
  "failed lane emits no false-success result refusal"

FAILED_COMPLETED_SCRATCH="$TMP/scratch-result-failed-completed"
mkdir -p "$FAILED_COMPLETED_SCRATCH"
rc=0
LANE_EXIT=17 LANE_TEST_OUTPUT_FILE="$COMPLETED_FIXTURE" \
launch --scratch "$FAILED_COMPLETED_SCRATCH" --kind review --id RESULTFAILEDCOMPLETED --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$FAILED_COMPLETED_SCRATCH/run.json" \
  >"$TMP/result-failed-completed.out" 2>"$TMP/result-failed-completed.err" || rc=$?
assert_rc 17 "$rc" "failed lane with terminal events keeps its own exit status"
if [ ! -e "$FAILED_COMPLETED_SCRATCH/run.json" ] && \
   [ ! -e "$FAILED_COMPLETED_SCRATCH/run.output.md" ]; then
  pass "failed lane with terminal events publishes no completed envelope or output"
else
  fail "failed lane with terminal events publishes no completed envelope or output"
fi

# --- builder return check ---

mkdir -p "$RC_WT"
RC_BRIEF="$TMP/rc-brief.md"
printf 'brief body\n' > "$RC_BRIEF"
TRACKED_LIST="$TMP/tracked.list"

# build lane with a tracked handback file fires the check but still appends the ledger row
RC_SCRATCH_TRACKED="$TMP/scratch-rc-tracked"
mkdir -p "$RC_SCRATCH_TRACKED"
printf 'handback-p5-r1.md\n' > "$TRACKED_LIST"
: > "$SHIM_LOG"
rc=0
LANE_TEST_TRACKED_FILE_LIST="$TRACKED_LIST" \
launch --return-check "$LOOP_CHECKER" --scratch "$RC_SCRATCH_TRACKED" --kind build --id RCTR --round 1 \
  "$RC_WT" "$MODEL" "$THINKING" "$RC_BRIEF" "$RC_SCRATCH_TRACKED/run.out" \
  >"$TMP/rc-tracked.out" 2>"$TMP/rc-tracked.err" || rc=$?
assert_rc 79 "$rc" "tracked handback exits 79"
assert_has "$(cat "$TMP/rc-tracked.err")" "refuse_builder_return: scratch_committed (handback-p5-r1.md)" "tracked handback prints check finding"
assert_has "$(cat "$TMP/rc-tracked.err")" "lane_rc=0" "tracked handback preserves original lane rc"
if [ -f "$RC_SCRATCH_TRACKED/spawns.tsv" ]; then
  pass "tracked handback still appends ledger"
else
  fail "tracked handback still appends ledger"
fi
tracked_ledger_rc=0
SPAWNS="$RC_SCRATCH_TRACKED/spawns.tsv" python3 -c '
import os
lines = [ln for ln in open(os.environ["SPAWNS"], encoding="utf-8").read().splitlines() if ln.strip()]
assert len(lines) == 1, lines
assert lines[0].endswith("\texit=0\tretry=0\tparent=unknown"), lines[0]
' || tracked_ledger_rc=$?
assert_rc 0 "$tracked_ledger_rc" "tracked handback ledger row records lane exit=0"

# Successful checker diagnostics remain visible to the caller.
VISIBLE_CHECKER="$CHECK_DIR/visible-checker.py"
cat > "$VISIBLE_CHECKER" <<'PY'
print("UNCHECKED non-Python test change (scripts/tests/example.sh)")
PY
RC_SCRATCH_VISIBLE="$TMP/scratch-rc-visible"
mkdir -p "$RC_SCRATCH_VISIBLE"
rc=0
launch --return-check "$VISIBLE_CHECKER" --scratch "$RC_SCRATCH_VISIBLE" --kind build --id RCVISIBLE --round 1 \
  "$RC_WT" "$MODEL" "$THINKING" "$RC_BRIEF" "$RC_SCRATCH_VISIBLE/run.out" \
  >"$TMP/rc-visible.out" 2>"$TMP/rc-visible.err" || rc=$?
assert_rc 0 "$rc" "successful checker diagnostic launch exits 0"
assert_has "$(cat "$TMP/rc-visible.out")" \
  "UNCHECKED non-Python test change (scripts/tests/example.sh)" \
  "successful checker diagnostics are printed"

# build lane that returns empty AND has tracked scratch: the return check runs
# first, so 79 wins over 80, and the ledger row still records the empty return
RC_SCRATCH_BOTH="$TMP/scratch-rc-both"
mkdir -p "$RC_SCRATCH_BOTH"
printf 'handback-p5-r1.md\n' > "$TRACKED_LIST"
rc=0
LANE_TEST_OUTPUT_FILE="$EMPTY_RESULT_FIXTURE" LANE_TEST_TRACKED_FILE_LIST="$TRACKED_LIST" \
launch --return-check "$LOOP_CHECKER" --scratch "$RC_SCRATCH_BOTH" --kind build --id RCBOTH --round 1 \
  "$RC_WT" "$MODEL" "$THINKING" "$RC_BRIEF" "$RC_SCRATCH_BOTH/run.out" \
  >"$TMP/rc-both.out" 2>"$TMP/rc-both.err" || rc=$?
assert_rc 79 "$rc" "empty return with tracked scratch exits 79 not 80"
assert_has "$(cat "$TMP/rc-both.err")" "refuse_builder_return: scratch_committed (handback-p5-r1.md)" \
  "empty return with tracked scratch prints the check finding"
assert_eq "exit=lane_return_empty" "$(cut -f6 "$RC_SCRATCH_BOTH/spawns.tsv")" \
  "empty return with tracked scratch ledger records lane_return_empty"
case "$(cat "$TMP/rc-both.err")" in
  *lane_return_empty*) fail "empty return with tracked scratch does not emit the exit-80 refusal" ;;
  *) pass "empty return with tracked scratch does not emit the exit-80 refusal" ;;
esac

# The tracked-scratch integrity refusal also wins over malformed OMP JSON,
# while the ledger preserves the result-parser fact for later readers.
RC_SCRATCH_MALFORMED="$TMP/scratch-rc-malformed"
mkdir -p "$RC_SCRATCH_MALFORMED"
printf 'handback-p5-r1.md\n' > "$TRACKED_LIST"
rc=0
LANE_TEST_OUTPUT_FILE="$MALFORMED_FIXTURE" LANE_TEST_TRACKED_FILE_LIST="$TRACKED_LIST" \
launch --return-check "$LOOP_CHECKER" --scratch "$RC_SCRATCH_MALFORMED" --kind build --id RCMALFORMED --round 1 \
  "$RC_WT" "$MODEL" "$THINKING" "$RC_BRIEF" "$RC_SCRATCH_MALFORMED/run.json" \
  >"$TMP/rc-malformed.out" 2>"$TMP/rc-malformed.err" || rc=$?
assert_rc 79 "$rc" "malformed result with tracked scratch exits 79 not 81"
assert_has "$(cat "$TMP/rc-malformed.err")" \
  "refuse_builder_return: scratch_committed (handback-p5-r1.md)" \
  "malformed result with tracked scratch prints the integrity finding"
assert_eq "exit=lane_return_malformed_json" \
  "$(cut -f6 "$RC_SCRATCH_MALFORMED/spawns.tsv")" \
  "malformed result with tracked scratch records lane_return_malformed_json"
case "$(cat "$TMP/rc-malformed.err")" in
  *lane_return_malformed_json*) fail "tracked scratch suppresses the exit-81 refusal" ;;
  *) pass "tracked scratch suppresses the exit-81 refusal" ;;
esac

# build lane with the same file present but untracked is a clean pass
RC_SCRATCH_UNTRACKED="$TMP/scratch-rc-untracked"
mkdir -p "$RC_SCRATCH_UNTRACKED"
RC_UNTRACKED_HANDBACK="$RC_SCRATCH_UNTRACKED/handback/RCUT-r1"
touch "$RC_WT/handback-p5-r1.md"
: > "$SHIM_LOG"
rc=0
LANE_TEST_WRITE_HANDBACK="$RC_UNTRACKED_HANDBACK/handback.md" \
LANE_TEST_HANDBACK_TEXT='builder hand-back' \
launch --return-check "$LOOP_CHECKER" --scratch "$RC_SCRATCH_UNTRACKED" --kind build --id RCUT --round 1 \
  "$RC_WT" "$MODEL" "$THINKING" "$RC_BRIEF" "$RC_SCRATCH_UNTRACKED/run.out" \
  >"$TMP/rc-untracked.out" 2>"$TMP/rc-untracked.err" || rc=$?
assert_rc 0 "$rc" "untracked handback exits 0"
assert_eq "" "$(cat "$TMP/rc-untracked.err")" "untracked handback emits no check error"
if [ -f "$RC_SCRATCH_UNTRACKED/spawns.tsv" ]; then
  pass "untracked handback appends ledger"
else
  fail "untracked handback appends ledger"
fi
rm -f "$RC_WT/handback-p5-r1.md"

# a lane that failed and has tracked scratch is not masked as clean
RC_SCRATCH_FAIL="$TMP/scratch-rc-failtracked"
mkdir -p "$RC_SCRATCH_FAIL"
printf 'handback-p5-r1.md\n' > "$TRACKED_LIST"
rc=0
LANE_EXIT=1 LANE_TEST_TRACKED_FILE_LIST="$TRACKED_LIST" \
launch --return-check "$LOOP_CHECKER" --scratch "$RC_SCRATCH_FAIL" --kind build --id RCFL --round 1 \
  "$RC_WT" "$MODEL" "$THINKING" "$RC_BRIEF" "$RC_SCRATCH_FAIL/run.out" \
  >"$TMP/rc-failtracked.out" 2>"$TMP/rc-failtracked.err" || rc=$?
assert_rc 1 "$rc" "failed lane exit takes precedence over builder-return refusal"
assert_has "$(cat "$TMP/rc-failtracked.err")" "lane_rc=1" "failed lane with tracked scratch preserves lane rc"
assert_has "$(cat "$TMP/rc-failtracked.err")" "refuse_builder_return" "failed lane still reports return check"
fail_ledger_rc=0
SPAWNS="$RC_SCRATCH_FAIL/spawns.tsv" python3 -c '
import os
lines = [ln for ln in open(os.environ["SPAWNS"], encoding="utf-8").read().splitlines() if ln.strip()]
assert len(lines) == 1, lines
assert lines[0].endswith("\texit=1\tretry=0\tparent=unknown"), lines[0]
' || fail_ledger_rc=$?
assert_rc 0 "$fail_ledger_rc" "failed lane ledger row records lane exit=1"

# --kind review skips the check: review lanes do not commit
RC_SCRATCH_REVIEW="$TMP/scratch-rc-review"
mkdir -p "$RC_SCRATCH_REVIEW"
printf 'handback-p5-r1.md\n' > "$TRACKED_LIST"
rc=0
LANE_TEST_TRACKED_FILE_LIST="$TRACKED_LIST" \
launch --scratch "$RC_SCRATCH_REVIEW" --kind review --id RCRV --round 1 \
  "$RC_WT" "$MODEL" "$THINKING" "$RC_BRIEF" "$RC_SCRATCH_REVIEW/rev.out" \
  >"$TMP/rc-review.out" 2>"$TMP/rc-review.err" || rc=$?
assert_rc 0 "$rc" "review lane with tracked scratch exits 0 (check skipped)"
assert_eq "" "$(cat "$TMP/rc-review.err")" "review lane emits no check error"
review_ledger_rc=0
SPAWNS="$RC_SCRATCH_REVIEW/spawns.tsv" EXPECT_LABEL="review-empirical:RCRV r1" \
python3 -c '
import os
lines = [ln for ln in open(os.environ["SPAWNS"], encoding="utf-8").read().splitlines() if ln.strip()]
assert len(lines) == 1, lines
assert lines[0].split("\t")[1] == os.environ["EXPECT_LABEL"], lines
' || review_ledger_rc=$?
assert_rc 0 "$review_ledger_rc" "review skip still appends review-empirical row"

# missing or unrunnable checker fails closed
RC_SCRATCH_NOCHECK="$TMP/scratch-rc-nochecker"
mkdir -p "$RC_SCRATCH_NOCHECK"
rc=0
launch --return-check "$TMP/no-such-checker.py" --scratch "$RC_SCRATCH_NOCHECK" --kind build --id RCNC --round 1 \
  "$RC_WT" "$MODEL" "$THINKING" "$RC_BRIEF" "$RC_SCRATCH_NOCHECK/run.out" \
  >"$TMP/rc-nochecker.out" 2>"$TMP/rc-nochecker.err" || rc=$?
assert_rc 2 "$rc" "missing checker exits 2 before launch"
assert_has "$(cat "$TMP/rc-nochecker.err")" "lane_launch_return_check_absent" "missing checker names absence"
for path in "$RC_SCRATCH_NOCHECK/RCNC-build-r1.done" "$RC_SCRATCH_NOCHECK/handback" \
  "$RC_SCRATCH_NOCHECK/dispatch" "$RC_SCRATCH_NOCHECK/lane-launches.tsv" "$RC_SCRATCH_NOCHECK/spawns.tsv"; do
  [ ! -e "$path" ] || fail "missing checker wrote $path"
done

# --- catalog model-window refusal ---

: > "$SHIM_LOG"
WINDOW_OK_SCRATCH="$TMP/scratch-window-ok"
mkdir -p "$WINDOW_OK_SCRATCH"
WINDOW_OK_SCRATCH_ABS=$(cd "$WINDOW_OK_SCRATCH" && pwd -P)
WINDOW_OK_HANDBACK="$WINDOW_OK_SCRATCH_ABS/handback/WINOK-r1"
rc=0
window_ok_out=$(LANE_TEST_WRITE_HANDBACK="$WINDOW_OK_HANDBACK/handback.md" \
  LANE_TEST_HANDBACK_TEXT='builder hand-back' \
  launch --scratch "$WINDOW_OK_SCRATCH" --kind build --id WINOK --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$WINDOW_OK_SCRATCH/run.out" \
  2>"$TMP/window-ok.err") || rc=$?
assert_rc 0 "$rc" "positive integer window reaches the stub launch"
assert_eq "" "$(cat "$TMP/window-ok.err")" "positive integer window emits no refusal"
assert_has "$window_ok_out" "HANDBACK_DIR=$WINDOW_OK_HANDBACK" \
  "positive integer window prints HANDBACK_DIR"
assert_eq "exit=0" "$(cut -f6 "$WINDOW_OK_SCRATCH/spawns.tsv")" \
  "positive integer window ledger records ordinary success"
window_ok_codex=$(sed -n '/^codex /p' "$SHIM_LOG" | wc -l | tr -d ' ')
assert_eq 2 "$window_ok_codex" "positive integer window invokes codex twice (probe then launch)"
assert_eq "" "$(sed -n '/^omp /p' "$SHIM_LOG")" \
  "positive integer window does not invoke omp when the catalog seam is set"

# The Sol lane's window comes from the model catalog (not a window table):
# a catalog entry for its selector with a positive contextWindow passes.
: > "$SHIM_LOG"
SOL_SCRATCH="$TMP/scratch-window-sol"
rc=0
LANE_TEST_WRITE_HANDBACK="$SOL_SCRATCH/handback/WINSOL-r1/handback.md" \
LANE_TEST_HANDBACK_TEXT='builder hand-back' \
launch --scratch "$SOL_SCRATCH" --kind build --id WINSOL --round 1 \
  "$ROOT" openai-codex/gpt-5.6-sol "$THINKING" "$BRIEF" "$SOL_SCRATCH/run.out" \
  >"$TMP/window-sol.out" 2>"$TMP/window-sol.err" || rc=$?
assert_rc 0 "$rc" "gpt-5.6-sol resolves its window from the catalog and launches"
assert_eq "" "$(cat "$TMP/window-sol.err")" "gpt-5.6-sol with a catalog window emits no refusal"
assert_eq 2 "$(sed -n '/^codex /p' "$SHIM_LOG" | wc -l | tr -d ' ')" \
  "gpt-5.6-sol passes the window gate (codex probe then launch)"

# The same selector against a catalog that lacks it is refused by name.
: > "$SHIM_LOG"
SOL_ABSENT_SCRATCH="$TMP/scratch-window-sol-absent"
mkdir -p "$SOL_ABSENT_SCRATCH"
rc=0
LANE_LAUNCH_MODELS_JSON="$HERE/fixtures/lane-launch-models-without-sol.json" \
launch --scratch "$SOL_ABSENT_SCRATCH" --kind build --id WINSOLABS --round 1 \
  "$ROOT" openai-codex/gpt-5.6-sol "$THINKING" "$BRIEF" "$SOL_ABSENT_SCRATCH/run.out" \
  >"$TMP/window-sol-absent.out" 2>"$TMP/window-sol-absent.err" || rc=$?
assert_rc 2 "$rc" "gpt-5.6-sol absent from the catalog exits 2"
assert_eq "lane_model_window_unknown" "$(cat "$TMP/window-sol-absent.err")" \
  "gpt-5.6-sol absent from the catalog is refused by name"
assert_eq "" "$(sed -n '/^codex /p' "$SHIM_LOG")" "gpt-5.6-sol absent from the catalog never invokes codex"

assert_window_refusal() {
  local case_name="$1" model_id="$2"
  local case_scratch rc omp_lines
  case_scratch="$TMP/scratch-window-$case_name"
  mkdir -p "$case_scratch"
  : > "$SHIM_LOG"
  rc=0
  launch --scratch "$case_scratch" --kind build --id "WIN$case_name" --round 1 \
    "$ROOT" "$model_id" "$THINKING" "$BRIEF" "$case_scratch/run.out" \
    >"$TMP/window-$case_name.out" 2>"$TMP/window-$case_name.err" || rc=$?
  assert_rc 2 "$rc" "window $case_name exits 2"
  assert_eq "lane_model_window_unknown" "$(cat "$TMP/window-$case_name.err")" \
    "window $case_name stderr is the refusal token"
  assert_eq "lane_model_window_unknown" "$(cat "$TMP/window-$case_name.out")$(cat "$TMP/window-$case_name.err")" \
    "window $case_name stdout/stderr is exactly the refusal token"
  assert_eq "" "$(sed -n '/^codex /p' "$SHIM_LOG")" \
    "window $case_name never invokes codex"
  omp_lines=$(sed -n '/^omp /p' "$SHIM_LOG")
  case "$omp_lines" in
    *'omp -p'*) fail "window $case_name never prompt-dispatches omp" ;;
    *) pass "window $case_name never prompt-dispatches omp" ;;
  esac
  if [ -e "$case_scratch/handback" ]; then
    fail "window $case_name writes no handback dir"
  else
    pass "window $case_name writes no handback dir"
  fi
  if [ -f "$case_scratch/spawns.tsv" ]; then
    fail "window $case_name writes no success ledger"
  else
    pass "window $case_name writes no success ledger"
  fi
  if [ -e "$case_scratch/run.out" ]; then
    fail "window $case_name writes no launch out"
  else
    pass "window $case_name writes no launch out"
  fi
}

assert_window_refusal missing fixture/missing-window
assert_window_refusal null fixture/null-window
assert_window_refusal zero fixture/zero-window
assert_window_refusal string fixture/string-window
assert_window_refusal bool fixture/bool-window
assert_window_refusal unknown-selector fixture/absent-from-catalog

: > "$SHIM_LOG"
CATALOG_CMD_SCRATCH="$TMP/scratch-catalog-cmd"
mkdir -p "$CATALOG_CMD_SCRATCH"
CATALOG_CMD_HANDBACK="$CATALOG_CMD_SCRATCH/handback/WINCMD-r1"
rc=0
LANE_TEST_WRITE_HANDBACK="$CATALOG_CMD_HANDBACK/handback.md" \
LANE_TEST_HANDBACK_TEXT='builder hand-back' \
LANE_LAUNCH_MODELS_JSON= launch --scratch "$CATALOG_CMD_SCRATCH" --kind build \
  --id WINCMD --round 1 "$ROOT" "$MODEL" "$THINKING" "$BRIEF" \
  "$CATALOG_CMD_SCRATCH/run.out" \
  >"$TMP/window-cmd.out" 2>"$TMP/window-cmd.err" || rc=$?
assert_rc 0 "$rc" "live catalog path still launches a healthy window"
assert_eq "omp models --json" "$(sed -n '/^omp /p' "$SHIM_LOG")" \
  "catalog call is exactly omp models --json"
case "$(sed -n '/^omp /p' "$SHIM_LOG")" in
  *'omp -p'*) fail "catalog call is distinguishable from a prompt dispatch" ;;
  *) pass "catalog call is distinguishable from a prompt dispatch" ;;
esac
catalog_cmd_codex=$(sed -n '/^codex /p' "$SHIM_LOG" | wc -l | tr -d ' ')
assert_eq 2 "$catalog_cmd_codex" "live catalog path still probes then launches"

: > "$SHIM_LOG"
rc=0
dry_nofixture_out=$(LANE_LAUNCH_MODELS_JSON= launch --dry-run --scratch "$SCRATCH" \
  --kind build --id "$JOB" --round "$ROUND" \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT" 2>"$TMP/dry-nofixture.err") || rc=$?
assert_rc 0 "$rc" "dry-run without a catalog fixture exits 0"
assert_eq "" "$(cat "$TMP/dry-nofixture.err")" "dry-run without a catalog fixture emits no refusal"
assert_has "$dry_nofixture_out" "DRY-RUN" "dry-run without a catalog fixture still prints the plan"
assert_has "$dry_nofixture_out" "codex sandbox" "dry-run without a catalog fixture still plans codex sandbox"
assert_has "$dry_nofixture_out" "omp -p" "dry-run without a catalog fixture still plans omp -p"
assert_eq "" "$(cat "$SHIM_LOG")" "dry-run without a catalog fixture never launches codex/omp"

# --- kind-qualified done files, dispatch wait line, exit-83 hand-back ---

SAME_SCRATCH="$TMP/scratch-same-round"
mkdir -p "$SAME_SCRATCH"
same_build_out=$(LANE_TEST_WRITE_HANDBACK="$SAME_SCRATCH/handback/SAME-r1/handback.md" \
  LANE_TEST_HANDBACK_TEXT='builder hand-back' \
  launch --scratch "$SAME_SCRATCH" --kind build --id SAME --round 1 \
  "$RC_WT" "$MODEL" "$THINKING" "$BRIEF" "$SAME_SCRATCH/build.json" 2>"$TMP/same-build.err")
same_review_out=$(launch --scratch "$SAME_SCRATCH" --kind review --id SAME --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$SAME_SCRATCH/review.json" 2>"$TMP/same-review.err")
assert_has "$same_build_out" "LANE_DONE_PATH=$SAME_SCRATCH/SAME-build-r1.done" \
  "build lane prints a done path that names its kind"
assert_has "$same_review_out" "LANE_DONE_PATH=$SAME_SCRATCH/SAME-review-r1.done" \
  "review lane prints a done path that names its kind"
if [ -f "$SAME_SCRATCH/SAME-build-r1.done" ] && [ -f "$SAME_SCRATCH/SAME-review-r1.done" ]; then
  pass "a build lane and a review lane at one id and round keep separate done files"
else
  fail "a build lane and a review lane at one id and round keep separate done files"
fi
rm -f "$SAME_SCRATCH/SAME-build-r1.done"
same_wait_rc=0
same_wait=$(python3 "$WAIT" --scratch "$SAME_SCRATCH" --deadline 2 --poll 0.05 \
  SAME:build:r1 SAME:review:r1 2>&1) || same_wait_rc=$?
assert_has "$same_wait" "SAME:review r1 done exit=0" "wait-lane matches the review done file by kind"
assert_has "$same_wait" "SAME:build r1 waiting" "wait-lane does not read the review file as the build lane's"
assert_rc 0 "$same_wait_rc" "wait-lane returns once one named lane finishes"

# A refused structured result publishes its token under the exit code, and
# wait-lane reports it beside the exit instead of rejecting the file.
TOKEN_SCRATCH="$TMP/scratch-token-wait"; mkdir -p "$TOKEN_SCRATCH"
printf '80\nlane_return_empty\n' > "$TOKEN_SCRATCH/TOK-build-r1.done"
token_wait_rc=0
token_wait=$(python3 "$WAIT" --scratch "$TOKEN_SCRATCH" --deadline 2 --poll 0.05 \
  TOK:build:r1 2>&1) || token_wait_rc=$?
assert_has "$token_wait" "TOK:build r1 done exit=80 result=lane_return_empty" "wait-lane reports the refusal token beside the exit"
assert_rc 1 "$token_wait_rc" "wait-lane still fails a lane whose done file carries a token"

wait_line=$(printf '%s\n' "$same_build_out" | sed -n 's/^LANE_WAIT_COMMAND=//p')
assert_has "$wait_line" "$SOURCE_ROOT/scripts/wait-lane" "dispatch prints the wait-lane path"
assert_has "$wait_line" "--scratch $(cd "$SAME_SCRATCH" && pwd -P)" "dispatch wait command names the scratch"
assert_has "$wait_line" "--deadline 3600" "dispatch wait command carries the default deadline"
assert_has "$wait_line" "SAME:build:r1" "dispatch wait command names the kind and round"
assert_has "$wait_line" "--result SAME:build:r1=$SAME_SCRATCH/build.json" \
  "dispatch wait command maps the result path"
assert_eq 1 "$(printf '%s\n' "$same_build_out" | grep -c '^LANE_WAIT_COMMAND=')" \
  "dispatch prints the wait command once, on its own line"
dry_wait=$(LANE_WAIT_DEADLINE=90 launch --dry-run --scratch "$SCRATCH" --kind review \
  --id DRYWAIT --round 2 "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT" 2>/dev/null)
assert_has "$dry_wait" "--deadline 90" "dry-run also prints the wait command, with the caller's deadline"
assert_has "$dry_wait" "DRYWAIT:review:r2" "dry-run wait command names its kind"

# Blind lanes publish a kind-qualified done file and wait-lane accepts it.
BLIND_WAIT_SCRATCH="$TMP/scratch-blind-wait"
mkdir -p "$BLIND_WAIT_SCRATCH"
rc=0
blind_wait_out=$(launch --scratch "$BLIND_WAIT_SCRATCH" --kind blind --id BLINDWAIT --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$BLIND_WAIT_SCRATCH/result.json" 2>"$TMP/blind-wait.err") || rc=$?
assert_rc 0 "$rc" "blind lane stub run exits 0"
assert_has "$blind_wait_out" "LANE_DONE_PATH=$BLIND_WAIT_SCRATCH/BLINDWAIT-blind-r1.done" \
  "blind lane prints a done path that names its kind"
blind_wait_line=$(printf '%s\n' "$blind_wait_out" | sed -n 's/^LANE_WAIT_COMMAND=//p')
assert_has "$blind_wait_line" "$SOURCE_ROOT/scripts/wait-lane" "blind dispatch prints the wait-lane path"
assert_has "$blind_wait_line" "--scratch $(cd "$BLIND_WAIT_SCRATCH" && pwd -P)" \
  "blind dispatch wait command names the scratch"
assert_has "$blind_wait_line" "--deadline 3600" "blind dispatch wait command carries the default deadline"
assert_has "$blind_wait_line" "BLINDWAIT:blind:r1" "blind dispatch wait command names the kind and round"
assert_has "$blind_wait_line" "--result BLINDWAIT:blind:r1=$BLIND_WAIT_SCRATCH/result.json" \
  "blind dispatch wait command maps the result path"
blind_cmd_rc=0
blind_cmd_out=$(eval "$blind_wait_line" 2>&1) || blind_cmd_rc=$?
assert_rc 0 "$blind_cmd_rc" "wait-lane returns on the printed blind wait command"
assert_has "$blind_cmd_out" "BLINDWAIT:blind r1 done exit=0" \
  "wait-lane matches the blind done file by kind"

for bad_deadline in soon 0 -1 inf nan; do
  rc=0
  LANE_WAIT_DEADLINE="$bad_deadline" launch --dry-run --scratch "$SCRATCH" --kind review \
    --id DRYWAIT --round 2 "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT" \
    >/dev/null 2>"$TMP/badwait.err" || rc=$?
  assert_rc 2 "$rc" "wait deadline '$bad_deadline' is refused"
done

# exit 83 with a complete hand-back is terminal; without one it stays 83
HB_SCRATCH="$TMP/scratch-handback-complete"
mkdir -p "$HB_SCRATCH/handback/HBOK-r1"
rc=0
LANE_TEST_WRITE_HANDBACK="$HB_SCRATCH/handback/HBOK-r1/handback.md" \
LANE_TEST_OUTPUT_FILE="$NONTERMINAL_FIXTURE" \
launch --scratch "$HB_SCRATCH" --kind build --id HBOK --round 1 \
  "$RC_WT" "$MODEL" "$THINKING" "$BRIEF" "$HB_SCRATCH/run.json" \
  >"$TMP/hbok.out" 2>"$TMP/hbok.err" || rc=$?
assert_rc 0 "$rc" "no terminal turn plus a complete hand-back exits terminal"
assert_eq "0" "$(cat "$HB_SCRATCH/HBOK-build-r1.done")" "complete hand-back done file records success"
assert_has "$(cat "$HB_SCRATCH/run.json")" "terminal_handback" "envelope records the hand-back terminal state"

HB_BAD="$TMP/scratch-handback-incomplete"
mkdir -p "$HB_BAD"
rc=0
LANE_TEST_WRITE_HANDBACK="$HB_BAD/handback/HBBAD-r1/handback.md" \
LANE_TEST_HANDBACK_TEXT='partial notes, no status line' \
LANE_TEST_OUTPUT_FILE="$NONTERMINAL_FIXTURE" \
launch --scratch "$HB_BAD" --kind build --id HBBAD --round 1 \
  "$RC_WT" "$MODEL" "$THINKING" "$BRIEF" "$HB_BAD/run.json" \
  >"$TMP/hbbad.out" 2>"$TMP/hbbad.err" || rc=$?
assert_rc 83 "$rc" "no terminal turn with an incomplete hand-back still exits 83"
assert_eq $'83\nlane_return_nonterminal' "$(cat "$HB_BAD/HBBAD-build-r1.done")" "incomplete hand-back done file records 83"

# a sibling build hand-back written after a review run started does not rescue it
HB_SIB="$TMP/scratch-handback-sibling"
mkdir -p "$HB_SIB/handback/HBSIB-r1"
rc=0
LANE_TEST_WRITE_HANDBACK="$HB_SIB/handback/HBSIB-r1/handback.md" \
LANE_TEST_OUTPUT_FILE="$NONTERMINAL_FIXTURE" \
launch --scratch "$HB_SIB" --kind review --id HBSIB --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$HB_SIB/run.json" \
  >"$TMP/hbsib.out" 2>"$TMP/hbsib.err" || rc=$?
assert_rc 83 "$rc" "a fresh hand-back does not rescue a review run's exit 83"
assert_eq $'83\nlane_return_nonterminal' "$(cat "$HB_SIB/HBSIB-review-r1.done")" "review run done file records 83"

# a complete hand-back written before the run started is not this run's
HB_OLD="$TMP/scratch-handback-stale"
mkdir -p "$HB_OLD/handback/HBOLD-r1"
printf 'STATUS: DONE\n' > "$HB_OLD/handback/HBOLD-r1/handback.md"
touch -t 202001010000 "$HB_OLD/handback/HBOLD-r1/handback.md"
rc=0
LANE_TEST_OUTPUT_FILE="$NONTERMINAL_FIXTURE" \
launch --return-check "$LOOP_CHECKER" --scratch "$HB_OLD" --kind build --id HBOLD --round 1 \
  "$RC_WT" "$MODEL" "$THINKING" "$BRIEF" "$HB_OLD/run.json" \
  >"$TMP/hbold.out" 2>"$TMP/hbold.err" || rc=$?
# The result still records the run as nonterminal; the return check also
# refuses the directory, since nothing in it was written by this launch, and
# its exit 79 takes precedence over 83.
assert_rc 79 "$rc" "a hand-back older than the run start does not rescue the run"
assert_eq $'79\nlane_return_nonterminal' "$(cat "$HB_OLD/HBOLD-build-r1.done")" \
  "stale hand-back done file records the return-check exit and lane_return_nonterminal"
assert_has "$(cat "$TMP/hbold.err")" "refuse_builder_return: handback_not_fresh" \
  "the stale hand-back is refused as not fresh"

# --- parent= on the spawn row: explicit flag, exported variables, malformed ---
parent_case() {
  local name="$1" want="$2"; shift 2
  local sc="$TMP/scratch-parent-$name" rc=0
  mkdir -p "$sc"
  launch --scratch "$sc" --kind review --id "PAR$name" --round 1 "$@" \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$sc/run.json" \
    >"$TMP/parent-$name.out" 2>"$TMP/parent-$name.err" || rc=$?
  assert_rc 0 "$rc" "parent case $name exits 0"
  assert_eq "retry=0" "$(cut -f7 "$sc/spawns.tsv")" "parent case $name records retry=0"
  assert_eq "parent=$want" "$(cut -f8 "$sc/spawns.tsv")" "parent case $name records parent=$want"
  assert_eq "8" "$(awk -F'\t' '{print NF}' "$sc/spawns.tsv")" \
    "parent case $name adds no child= field (the lane runs with --no-session)"
}
parent_case flag "$PARENT_UUID" --parent-session "$PARENT_UUID"
CLAUDE_CODE_SESSION_ID="$ENV_UUID" parent_case codeenv "$ENV_UUID"
CLAUDE_SESSION_ID="$PARENT_UUID" CLAUDE_CODE_SESSION_ID="$ENV_UUID" parent_case sessionenv "$PARENT_UUID"
CLAUDE_CODE_SESSION_ID="$ENV_UUID" parent_case flagwins "$PARENT_UUID" --parent-session "$PARENT_UUID"
CLAUDE_SESSION_ID="not-a-uuid" CLAUDE_CODE_SESSION_ID="$ENV_UUID" parent_case badenvskips "$ENV_UUID"
CLAUDE_SESSION_ID="not-a-uuid" parent_case badenvonly unknown
# a malformed explicit flag refuses and writes nothing
sc="$TMP/scratch-parent-badflag"; mkdir -p "$sc"; rc=0
CLAUDE_CODE_SESSION_ID="$ENV_UUID" launch --scratch "$sc" --kind review --id PARbadflag --round 1 \
  --parent-session "not-a-uuid" "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$sc/run.json" \
  >"$TMP/parent-badflag.out" 2>"$TMP/parent-badflag.err" || rc=$?
assert_rc 2 "$rc" "a malformed --parent-session is refused"
grep -q 'lane-launch: --parent-session is not a session id' "$TMP/parent-badflag.err" \
  && printf 'PASS: malformed --parent-session is refused up front\n' \
  || { printf 'FAIL: malformed --parent-session was not refused up front\n'; FAILURES=$((FAILURES+1)); }
[ ! -e "$sc/spawns.tsv" ] && printf 'PASS: malformed --parent-session writes no ledger\n' \
  || { printf 'FAIL: malformed --parent-session wrote a ledger\n'; FAILURES=$((FAILURES+1)); }
parent_case unset unknown

# --- lane root registry: one row per worktree root, deduplicated ---
python3 "$HERE/test_lane_roots.py"
RR_SC="$TMP/scratch-roots"; mkdir -p "$RR_SC"
RR_REG="$RR_SC/lane-roots.tsv"
# A real repo with a linked worktree, outside /tmp (the launcher refuses /tmp roots).
RR_BASE="$(mktemp -d "$ROOT/.test-lane-roots.XXXXXX")"
RR_BASE=$(cd "$RR_BASE" && pwd -P)
RR_GIT() { GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid GIT_COMMITTER_NAME=t \
  GIT_COMMITTER_EMAIL=t@example.invalid GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null \
  "$REAL_GIT" "$@"; }
RR_PRIMARY="$RR_BASE/primary"; mkdir -p "$RR_PRIMARY"
RR_GIT -C "$RR_PRIMARY" init -q -b main
RR_GIT -C "$RR_PRIMARY" commit -q --allow-empty -m init
# A build launch records its base from origin/main, as in a real clone.
RR_GIT -C "$RR_PRIMARY" update-ref refs/remotes/origin/main HEAD
RR_WT="$RR_BASE/wt"
RR_GIT -C "$RR_PRIMARY" worktree add -q -b rrwt "$RR_WT"
mkdir -p "$RR_WT/sub"
rr_launch() { # id round path
  LANE_TEST_REAL_GIT=1 launch --scratch "$RR_SC" --kind review --id "$1" --round "$2" \
    "$3" "$MODEL" "$THINKING" "$BRIEF" "$RR_SC/$1.json"
}
# --dry-run writes no registry
launch --dry-run --scratch "$RR_SC" --kind build --id RRDRY --round 1 \
  "$RR_WT" "$MODEL" "$THINKING" "$BRIEF" "$RR_SC/dry.json" >/dev/null 2>&1 || true
[ ! -e "$RR_REG" ] && pass "a dry run writes no lane-roots registry" \
  || fail "a dry run wrote a lane-roots registry"
# a worktree subdirectory is refused by name and writes no row
rc=0; rr_launch RRSUB 1 "$RR_WT/sub" >"$TMP/rrsub.out" 2>"$TMP/rrsub.err" || rc=$?
assert_rc 2 "$rc" "a launch into a worktree subdirectory is refused"
assert_has "$(cat "$TMP/rrsub.err")" "lane_roots_not_linked_worktree" "the subdirectory refusal is named"
assert_has "$(cat "$TMP/rrsub.err")" "lane_launch_lane_root_unregistered" "the launch refuses before the lane starts"
[ ! -e "$RR_REG" ] && pass "a refused subdirectory writes no row" || fail "a refused subdirectory wrote a row"
# the primary checkout is refused by name and writes no row
rc=0; rr_launch RRPRIM 1 "$RR_PRIMARY" >"$TMP/rrprim.out" 2>"$TMP/rrprim.err" || rc=$?
assert_rc 2 "$rc" "a launch into the primary checkout is refused"
assert_has "$(cat "$TMP/rrprim.err")" "lane_roots_not_linked_worktree" "the primary-checkout refusal is named"
[ ! -e "$RR_REG" ] && pass "a refused primary checkout writes no row" || fail "a refused primary checkout wrote a row"
rc=0
rr_launch RR1 1 "$RR_WT" >"$TMP/rr1.out" 2>"$TMP/rr1.err" || rc=$?
assert_rc 0 "$rc" "first launch into a linked worktree exits 0"
assert_eq "path	repo	branch	created_at" "$(sed -n 1p "$RR_REG")" "registry starts with the documented header"
assert_eq "2" "$(wc -l < "$RR_REG" | tr -d ' ')" "a lane launch appends exactly one row (header + 1)"
assert_eq "$RR_WT" "$(sed -n 2p "$RR_REG" | cut -f1)" "the row names the resolved worktree root"
assert_eq "$RR_PRIMARY" "$(sed -n 2p "$RR_REG" | cut -f2)" "the row names the owning clone"
assert_eq "rrwt" "$(sed -n 2p "$RR_REG" | cut -f3)" "the row names the checked-out branch"
assert_eq "4" "$(sed -n 2p "$RR_REG" | awk -F'\t' '{print NF}')" "the row has four columns"
rc=0
rr_launch RR1 2 "$RR_WT" >"$TMP/rr2.out" 2>"$TMP/rr2.err" || rc=$?
assert_rc 0 "$rc" "a second launch into the same root still runs"
assert_eq "2" "$(wc -l < "$RR_REG" | tr -d ' ')" "a second launch into the same path is deduplicated"

# --- build return: the real checker, real git, the argv lane-launch builds ---
# A stub lane commits during its run; an earlier round already committed a
# test file. The checker must judge only this round: the commits after the
# HEAD recorded at launch, whatever their dates, and only the hand-back files
# this launch wrote.
rd_worktree() { # name -> linked worktree with an earlier test-changing commit
  local wt="$RR_BASE/$1"
  RR_GIT -C "$RR_PRIMARY" worktree add -q -b "$1" "$wt"
  mkdir -p "$wt/tests"
  printf 'def test_a():\n    assert True\n' > "$wt/tests/test_a.py"
  RR_GIT -C "$wt" add tests/test_a.py
  GIT_AUTHOR_DATE=2020-01-01T00:00:00Z GIT_COMMITTER_DATE=2020-01-01T00:00:00Z \
    RR_GIT -C "$wt" commit -q -m "earlier round: a test"
}
rd_hook() { # hook-file worktree path contents
  cat > "$1" <<HOOK
set -eu
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid GIT_COMMITTER_NAME=t \
  GIT_COMMITTER_EMAIL=t@example.invalid GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null
mkdir -p "\$(dirname "$2/$3")"
printf '%s\n' '$4' > "$2/$3"
"$REAL_GIT" -C "$2" add "$3"
"$REAL_GIT" -C "$2" commit -q -m "this round"
HOOK
}
rd_launch() { # id worktree hook
  local sc="$TMP/scratch-return-$1"
  mkdir -p "$sc"
  LANE_TEST_REAL_GIT=1 LANE_TEST_LANE_HOOK="$3" \
  LANE_TEST_WRITE_HANDBACK="$sc/handback/$1-r1/handback-$1.md" \
  launch --return-check "$LOOP_CHECKER" --scratch "$sc" --kind build --id "$1" --round 1 \
    "$2" "$MODEL" "$THINKING" "$BRIEF" "$sc/run.json" \
    >"$TMP/rd-$1.out" 2>"$TMP/rd-$1.err"
}
rd_worktree rddocs
rd_hook "$TMP/rd-hook-docs.sh" "$RR_BASE/rddocs" docs/note.md "docs only"
rc=0
rd_launch RDDOCS "$RR_BASE/rddocs" "$TMP/rd-hook-docs.sh" || rc=$?
assert_rc 0 "$rc" "a docs-only build round after an earlier test-changing round is accepted"
assert_eq "" "$(cat "$TMP/rd-RDDOCS.err")" "the accepted docs-only round prints no refusal"
rd_worktree rdcode
rd_hook "$TMP/rd-hook-code.sh" "$RR_BASE/rdcode" tests/test_b.py "def test_b(): assert True"
rc=0
rd_launch RDCODE "$RR_BASE/rdcode" "$TMP/rd-hook-code.sh" || rc=$?
assert_rc 79 "$rc" "a build round that changes a test and has no table still exits 79"
assert_has "$(cat "$TMP/rd-RDCODE.err")" "mutation_table_absent" \
  "the code round is refused by the mutation-table name"
# A test commit backdated before the launch, then a current-dated docs commit.
rd_worktree rdback
cat > "$TMP/rd-hook-back.sh" <<HOOK
set -eu
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid GIT_COMMITTER_NAME=t \
  GIT_COMMITTER_EMAIL=t@example.invalid GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null
printf 'def test_b():\n    assert True\n' > "$RR_BASE/rdback/tests/test_b.py"
"$REAL_GIT" -C "$RR_BASE/rdback" add tests/test_b.py
GIT_AUTHOR_DATE=2020-06-01T00:00:00Z GIT_COMMITTER_DATE=2020-06-01T00:00:00Z \
  "$REAL_GIT" -C "$RR_BASE/rdback" commit -q -m "backdated test"
mkdir -p "$RR_BASE/rdback/docs"
printf 'docs\n' > "$RR_BASE/rdback/docs/note.md"
"$REAL_GIT" -C "$RR_BASE/rdback" add docs/note.md
"$REAL_GIT" -C "$RR_BASE/rdback" commit -q -m "fresh docs"
HOOK
rc=0
rd_launch RDBACK "$RR_BASE/rdback" "$TMP/rd-hook-back.sh" || rc=$?
assert_rc 79 "$rc" "a backdated test commit followed by a fresh docs commit exits 79"
assert_has "$(cat "$TMP/rd-RDBACK.err")" "mutation_table_absent" \
  "the backdated test commit is judged in this round (mutation-table name)"
# An earlier launch left a valid mutation table; this launch writes only a
# status file and changes a test.
rd_worktree rdstale
rd_hook "$TMP/rd-hook-stale.sh" "$RR_BASE/rdstale" tests/test_b.py "def test_b(): assert True"
mkdir -p "$TMP/scratch-return-RDSTALE/handback/RDSTALE-r1"
printf '%s\n' \
  '| observed GREEN summary | production mutation | guarded condition | observed RED summary |' \
  '| --- | --- | --- | --- |' \
  '| 2 passed in 0.10s | changed the guarded branch | the guarded branch | 1 failed in 0.10s — AssertionError: expected observed RED |' \
  > "$TMP/scratch-return-RDSTALE/handback/RDSTALE-r1/evidence.md"
rc=0
rd_launch RDSTALE "$RR_BASE/rdstale" "$TMP/rd-hook-stale.sh" || rc=$?
assert_rc 79 "$rc" "a stale valid table beside a fresh status-only hand-back exits 79"
assert_has "$(cat "$TMP/rd-RDSTALE.err")" "mutation_table_absent" \
  "the stale table is not read (mutation-table name)"
# The pre-launch snapshot cannot be written: the checker is not handed one,
# and refuses the hand-back directory rather than read every file in it.
rd_worktree rdsnap
rd_hook "$TMP/rd-hook-snap.sh" "$RR_BASE/rdsnap" docs/note.md "docs only"
mkdir -p "$TMP/scratch-return-RDSNAP/.handback-snapshot-RDSNAP-build-r1.json"
rc=0
rd_launch RDSNAP "$RR_BASE/rdsnap" "$TMP/rd-hook-snap.sh" || rc=$?
assert_rc 79 "$rc" "a launch whose hand-back snapshot failed exits 79"
assert_has "$(cat "$TMP/rd-RDSNAP.err")" "a round-bound hand-back directory needs --snapshot" \
  "the failed snapshot is not passed and the directory is refused by name"

# --- review and blind lanes start outside the reviewed tree ---
# A review or blind lane starts in a fresh directory made with mktemp inside
# its hand-back dir immediately before each launch, with --no-rules; a build
# lane is unchanged.

# L8, L4: the dry-run omp argv of a review and a blind lane.
for iso_kind in review blind; do
  rc=0
  iso_out=$(launch --dry-run --scratch "$SCRATCH" --kind "$iso_kind" --id ISO --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$SCRATCH/iso-$iso_kind.json" 2>"$TMP/iso-$iso_kind.err") || rc=$?
  assert_rc 0 "$rc" "L-$iso_kind: dry-run exits 0"
  assert_has "$iso_out" " --cwd $SCRATCH_ABS/handback/ISO-r1/cwd-XXXXXXXX " \
    "L-$iso_kind: omp starts in a fresh directory inside the hand-back dir"
  assert_not_has "$iso_out" " --cwd $ROOT_ABS " "L-$iso_kind: omp does not start in the worktree"
  assert_has "$iso_out" " --no-rules " "L-$iso_kind: omp loads no rules"
done
# L5 (negative control): a build lane's omp argv is unchanged.
rc=0
iso_build_out=$(launch --dry-run --scratch "$SCRATCH" --kind build --id ISOBUILD --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$SCRATCH/iso-build.json" 2>"$TMP/iso-build.err") || rc=$?
assert_rc 0 "$rc" "L5: build dry-run exits 0"
l5_rc=0
DRY="$iso_build_out" EXPECT="omp -p --model $MODEL --thinking $THINKING --no-session --mode json --cwd $ROOT_ABS --config $SCRATCH/iso-build.omp-config.yml --tools=bash,edit,glob,grep,read,write $BRIEF" python3 -c '
import os, shlex
line = next(l for l in os.environ["DRY"].splitlines() if l.startswith("DRY-RUN codex "))
argv = shlex.split(line[len("DRY-RUN "):])
omp = argv[argv.index("--") + 1:]
assert omp == shlex.split(os.environ["EXPECT"]), omp
' 2>"$TMP/l5.py.err" || l5_rc=$?
assert_rc 0 "$l5_rc" "L5: a build lane's omp argv is unchanged (worktree cwd, no --no-rules) $(tail -1 "$TMP/l5.py.err")"

# (a): a live review launch whose hand-back dir already holds probes and
# mutate starts in a new, empty directory inside it, never the dir itself.
ISO_SC="$TMP/scratch-iso-live"
mkdir -p "$ISO_SC/handback/ISOA-r1/probes" "$ISO_SC/handback/ISOA-r1/mutate"
printf 'echo probed\n' > "$ISO_SC/handback/ISOA-r1/probes/x.sh"
ISO_SC_ABS=$(cd "$ISO_SC" && pwd -P)
ISO_A_LOG="$TMP/iso-cwd-a.log"
: > "$ISO_A_LOG"
rc=0
LANE_TEST_CWD_LOG="$ISO_A_LOG" launch --scratch "$ISO_SC" --kind review --id ISOA --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$ISO_SC/isoa.json" >"$TMP/isoa.out" 2>"$TMP/isoa.err" || rc=$?
assert_rc 0 "$rc" "(a) a review launch with probes and mutate in its hand-back dir exits 0"
iso_a_rc=0
CWD_LOG="$ISO_A_LOG" HANDBACK="$ISO_SC_ABS/handback/ISOA-r1" OUT_FILE="$TMP/isoa.out" python3 -c '
import os, re
lines = open(os.environ["CWD_LOG"], encoding="utf-8").read().splitlines()
assert len(lines) == 1, lines
cwd, state, entries = re.fullmatch(r"cwd=(.*) state=(\S+) entries=(\d+)", lines[0]).groups()
assert os.path.dirname(cwd) == os.environ["HANDBACK"], "omp --cwd %s is not inside the hand-back dir" % cwd
assert os.path.basename(cwd).startswith("cwd-"), "omp --cwd %s is not a fresh cwd- directory" % cwd
assert (state, entries) == ("dir", "0"), "omp --cwd %s was %s with %s entries at launch" % (cwd, state, entries)
printed = [l for l in open(os.environ["OUT_FILE"], encoding="utf-8").read().splitlines() if l.startswith("LANE_CWD=")]
assert printed == ["LANE_CWD=" + cwd], printed
' 2>"$TMP/isoa.py.err" || iso_a_rc=$?
assert_rc 0 "$iso_a_rc" "(a) the lane starts in a fresh empty directory beside probes and mutate $(tail -1 "$TMP/isoa.py.err")"

# (b): the review runner's malformed-return retry launches the same id and
# round twice; each launch starts in a directory of its own.
ISO_B_LOG="$TMP/iso-cwd-b.log"
: > "$ISO_B_LOG"
for iso_attempt in 1 2; do
  rc=0
  LANE_TEST_CWD_LOG="$ISO_B_LOG" launch --scratch "$ISO_SC" --kind review --id ISOB --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$ISO_SC/isob-$iso_attempt.json" \
    >"$TMP/isob-$iso_attempt.out" 2>"$TMP/isob-$iso_attempt.err" || rc=$?
  assert_rc 0 "$rc" "(b) launch $iso_attempt of one id and round exits 0"
done
iso_b_rc=0
CWD_LOG="$ISO_B_LOG" HANDBACK="$ISO_SC_ABS/handback/ISOB-r1" python3 -c '
import os, re
lines = open(os.environ["CWD_LOG"], encoding="utf-8").read().splitlines()
assert len(lines) == 2, lines
seen = [re.fullmatch(r"cwd=(.*) state=(\S+) entries=(\d+)", line).groups() for line in lines]
for cwd, state, entries in seen:
    assert os.path.dirname(cwd) == os.environ["HANDBACK"], cwd
    assert (state, entries) == ("dir", "0"), (cwd, state, entries)
assert seen[0][0] != seen[1][0], "the second launch reused the first launch directory %s" % seen[0][0]
' 2>"$TMP/isob.py.err" || iso_b_rc=$?
assert_rc 0 "$iso_b_rc" "(b) a second launch of one id and round starts in a second fresh directory $(tail -1 "$TMP/isob.py.err")"

# (c): a hand-back dir that is a symlink refuses before the probe runs.
ISO_C="$TMP/scratch-iso-link"
mkdir -p "$ISO_C/handback" "$TMP/iso-link-target"
ln -s "$TMP/iso-link-target" "$ISO_C/handback/ISOC-r1"
: > "$SHIM_LOG"
rc=0
launch --scratch "$ISO_C" --kind review --id ISOC --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$ISO_C/isoc.json" >"$TMP/isoc.out" 2>"$TMP/isoc.err" || rc=$?
assert_rc 2 "$rc" "(c) a hand-back dir that is a symlink refuses the launch"
assert_has "$(cat "$TMP/isoc.err")" "lane_launch_handback_unsafe: " "(c) the refusal is named"
assert_not_has "$(cat "$SHIM_LOG")" "codex " "(c) neither the probe nor the lane ran"

# (d): a new start directory that is a symlink refuses before the lane runs.
ISO_D="$TMP/scratch-iso-d"
mkdir -p "$ISO_D"
: > "$SHIM_LOG"
rc=0
LANE_TEST_MKTEMP_MODE=symlink LANE_TEST_MKTEMP_TARGET="$TMP/iso-d-target" \
  launch --scratch "$ISO_D" --kind review --id ISOD --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$ISO_D/isod.json" >"$TMP/isod.out" 2>"$TMP/isod.err" || rc=$?
assert_rc 2 "$rc" "(d) a start directory that is a symlink refuses the launch"
assert_has "$(cat "$TMP/isod.err")" "lane_launch_handback_unsafe: " "(d) the refusal is named"
assert_has "$(cat "$TMP/isod.err")" "is a symlink" "(d) the refusal names the symlink"
assert_not_has "$(cat "$SHIM_LOG")" "--mode json" "(d) the lane never ran"
assert_absent "$ISO_D/lane-launches.tsv" "(d) a refused start directory leaves no launch note"
assert_absent "$ISO_D/lane-picks.jsonl" "(d) a refused start directory leaves no pick record"
assert_not_has "$(cat "$TMP/isod.out")" "LANE_PICK=" "(d) a refused start directory prints no pick line"

# L9: a new start directory that is not empty refuses before the lane runs.
ISO_E="$TMP/scratch-iso-e"
mkdir -p "$ISO_E"
: > "$SHIM_LOG"
rc=0
LANE_TEST_MKTEMP_MODE=nonempty \
  launch --scratch "$ISO_E" --kind review --id ISOE --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$ISO_E/isoe.json" >"$TMP/isoe.out" 2>"$TMP/isoe.err" || rc=$?
assert_rc 2 "$rc" "L9: a start directory that is not empty refuses the launch"
assert_has "$(cat "$TMP/isoe.err")" "lane_launch_handback_unsafe: " "L9: the refusal is named"
assert_has "$(cat "$TMP/isoe.err")" "is not empty" "L9: the refusal names the planted entry"
assert_not_has "$(cat "$SHIM_LOG")" "--mode json" "L9: the lane never ran"
assert_absent "$ISO_E/lane-launches.tsv" "L9: a refused start directory leaves no launch note"
assert_absent "$ISO_E/lane-picks.jsonl" "L9: a refused start directory leaves no pick record"
assert_not_has "$(cat "$TMP/isoe.out")" "LANE_PICK=" "L9: a refused start directory prints no pick line"

# --- engine cutover: every lane starts through the engine's launch operation ---
# The rows below run against a fixture declaration under the scratch config home
# (XDG_CONFIG_HOME above): they pass on a machine with no declaration and never
# read or write the real one. The wrapper, the agent argv, the config text and
# the spawn-row label are the engine's; the oracle here builds the expected
# argv from the plain pieces, never from the launcher.
ENG_DECL="$XDG_CONFIG_HOME/harness-core/second-family-engine.json"
case "$XDG_CONFIG_HOME" in
  "$TMP"/*) pass "engine fixture: the declaration lives under the scratch config home" ;;
  *) fail "engine fixture: XDG_CONFIG_HOME is outside the scratch dir: $XDG_CONFIG_HOME" ;;
esac
if [ -f "$ENG_DECL" ]; then pass "engine fixture: the fixture declaration exists"; else fail "engine fixture: no declaration at $ENG_DECL"; fi

eng_q() {
  local out="" arg quoted
  for arg in "$@"; do
    printf -v quoted '%q' "$arg"
    out="$out${out:+ }$quoted"
  done
  printf '%s\n' "$out"
}

# eng_expected <kind> <worktree abs> <scratch abs> <result.json> <home> <home as
# passed>: the DRY-RUN line the launcher must print, built from the plain pieces.
# The engine expands its hook default from HOME and normalizes a trailing slash.
eng_expected() {
  local kind="$1" wt="$2" scratch="$3" out="$4" home="$5" home_arg="$6" hb cfg sandbox_cwd cwd fs
  hb="$scratch/handback/${JOB}-r${ROUND}"
  cfg="${out%.json}.omp-config.yml"
  local fs_py='import json,sys; a=sys.argv[1:]; print("{ " + ", ".join("%s=\"%s\"" % (json.dumps(a[i]), a[i + 1]) for i in range(0, len(a), 2)) + " }")'
  if [ "$kind" = build ]; then
    sandbox_cwd="$wt"
    cwd="$wt"
    fs=$(python3 -I -c "$fs_py" "$COMMON_DIR_ABS" write "$home/.omp" write "$hb" write "$scratch/dispatch" read)
  else
    sandbox_cwd="$hb"
    cwd="$hb/cwd-XXXXXXXX"
    fs=$(python3 -I -c "$fs_py" "$COMMON_DIR_ABS" read "$home/.omp" write "$hb" write "$scratch/receipts" read "$scratch/dispatch" read "$scratch/neutral" read)
  fi
  local -a argv=(codex sandbox -C "$sandbox_cwd" --permission-profile lane
    -c 'permissions.lane.extends=":workspace"' -c "permissions.lane.filesystem=$fs"
    -c 'permissions.lane.network={ enabled=true }' --
    omp -p --model "$MODEL" --thinking "$THINKING" --no-session --mode json --cwd "$cwd" --config "$cfg")
  [ "$kind" = build ] || argv+=(--no-rules)
  if [ "$kind" = blind ]; then argv+=(--no-tools); else argv+=(--tools=bash,edit,glob,grep,read,write); fi
  [ "$kind" = build ] || argv+=(--hook "$home/.claude/hooks/destructive-command-guard.omp-hook.mjs")
  argv+=("$BRIEF")
  printf 'DRY-RUN %s\n' "$(eng_q "${argv[@]}")"
}

# Row 1 and 8: dry-run argv, token for token, for each kind; the same with a
# worktree and scratch path holding spaces, quotes and a newline, and a HOME
# with a trailing slash. Row 9: a build lane has no --hook token.
eng_parity() {
  local label="$1" wt="$2" scratch="$3" home_arg="$4" kind rc=0 wt_abs scratch_abs out_json expected actual
  mkdir -p "$wt"
  wt_abs=$(cd "$wt" && pwd -P)
  scratch_abs=$(python3 -I -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$scratch")
  for kind in build review blind; do
    out_json="$scratch/res-$kind.json"
    rc=0
    PATH="$BIN:$PATH" HOME="$home_arg" "$SCRIPT" --dry-run \
      $([ "$kind" != build ] || printf '%s\n%s' --return-check "$CHECK_STUB") \
      --scratch "$scratch" --kind "$kind" --id "$JOB" --round "$ROUND" \
      "$wt" "$MODEL" "$THINKING" "$BRIEF" "$out_json" \
      >"$TMP/eng-$label-$kind.out" 2>"$TMP/eng-$label-$kind.err" || rc=$?
    assert_rc 0 "$rc" "engine parity ($label, $kind): dry run exits 0"
    expected=$(eng_expected "$kind" "$wt_abs" "$scratch_abs" "$out_json" "$HOME" "$home_arg")
    actual=$(grep '^DRY-RUN codex ' "$TMP/eng-$label-$kind.out" || true)
    assert_eq "$expected" "$actual" "engine parity ($label, $kind): argv equals the plain-pieces oracle token for token"
    assert_has "$(grep '^DRY-RUN ledger ' "$TMP/eng-$label-$kind.out")" "kind=$kind(omp -p --thinking $THINKING)" \
      "engine parity ($label, $kind): the spawn-row label is today's"
    if [ "$kind" = build ]; then
      case "$actual" in
        '') fail "engine parity ($label, build): a build lane carries no --hook (no dry-run line to read)" ;;
        *--hook*) fail "engine parity ($label, build): a build lane carries no --hook" ;;
        *) pass "engine parity ($label, build): a build lane carries no --hook" ;;
      esac
    fi
  done
}
: > "$SHIM_LOG"
# The worktrees sit under $CHECK_DIR: the launcher refuses a worktree under /tmp,
# which is where $TMP is on Linux.
eng_parity plain "$CHECK_DIR/eng-wt-plain" "$TMP/eng-scratch-plain" "$HOME"
WEIRD_WT="$CHECK_DIR/eng wt \"q\" 'sq' sp"$'\n'"x"
WEIRD_SCRATCH="$TMP/eng scratch \"q\" sp"$'\n'"y"
eng_parity weird "$WEIRD_WT" "$WEIRD_SCRATCH" "$HOME/"
assert_eq "" "$(cat "$SHIM_LOG")" "engine parity: a dry run starts no process"

# Row 2 and 17: no declaration refuses by name, dry run and live, each kind,
# with or without the models-JSON seam; nothing is written and nothing runs.
NO_ENGINE_XDG="$TMP/no-engine-config"
for eng_kind in build review blind; do
  for eng_mode in dry live; do
    for eng_seam in with-seam no-seam; do
      eng_sc="$TMP/noeng-$eng_kind-$eng_mode-$eng_seam"
      eng_flag=()
      [ "$eng_mode" != dry ] || eng_flag=(--dry-run)
      eng_catalog="$CATALOG_FIXTURE"
      [ "$eng_seam" = with-seam ] || eng_catalog=""
      : > "$SHIM_LOG"
      rc=0
      XDG_CONFIG_HOME="$NO_ENGINE_XDG" LANE_LAUNCH_MODELS_JSON="$eng_catalog" \
        launch ${eng_flag[@]+"${eng_flag[@]}"} --scratch "$eng_sc" --kind "$eng_kind" --id NOENG --round 1 \
        "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$eng_sc/res.json" \
        >"$TMP/noeng-$eng_kind-$eng_mode-$eng_seam.out" 2>"$TMP/noeng-$eng_kind-$eng_mode-$eng_seam.err" || rc=$?
      eng_label="no declaration ($eng_kind, $eng_mode, $eng_seam)"
      assert_rc 2 "$rc" "$eng_label: exits 2"
      assert_has "$(cat "$TMP/noeng-$eng_kind-$eng_mode-$eng_seam.err")" "lane_engine_unconfigured" "$eng_label: refuses by name"
      assert_eq "" "$(cat "$TMP/noeng-$eng_kind-$eng_mode-$eng_seam.out")" "$eng_label: prints no plan"
      assert_absent "$eng_sc" "$eng_label: nothing under the scratch or hand-back dir"
      assert_eq "" "$(cat "$SHIM_LOG")" "$eng_label: no process started"
    done
  done
done

# Row 3: a declaration whose pinned digest is wrong refuses, dry run included.
BAD_DECL_XDG="$TMP/bad-digest-config"
mkdir -p "$BAD_DECL_XDG/harness-core"
python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); d["sha256"]="0"*64; json.dump(d, open(sys.argv[2], "w"))' \
  "$ENG_DECL" "$BAD_DECL_XDG/harness-core/second-family-engine.json"
rc=0
XDG_CONFIG_HOME="$BAD_DECL_XDG" launch --dry-run --scratch "$TMP/bad-digest-sc" --kind review --id BADDIG --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$TMP/bad-digest-sc/res.json" \
  >"$TMP/bad-digest.out" 2>"$TMP/bad-digest.err" || rc=$?
assert_rc 2 "$rc" "wrong adapter digest: dry run exits 2"
assert_has "$(cat "$TMP/bad-digest.err")" "lane_engine_adapter_unverified" "wrong adapter digest: refuses by name"
assert_eq "" "$(cat "$TMP/bad-digest.out")" "wrong adapter digest: prints no plan"
assert_absent "$TMP/bad-digest-sc" "wrong adapter digest: nothing written"

# A HOME the facade cannot represent refuses with the facade's own name; the
# launcher builds no local ~/.omp root. Give this home its own matching pair.
SPACE_HOME="$TMP/home with space"
mkdir -p "$SPACE_HOME/.claude"
cp -R "$HOME/.claude/hooks" "$SPACE_HOME/.claude/"
for eng_kind in build review; do
  rc=0
  PATH="$BIN:$PATH" HOME="$SPACE_HOME" "$SCRIPT" --dry-run \
    $([ "$eng_kind" != build ] || printf '%s\n%s' --return-check "$CHECK_STUB") \
    --scratch "$TMP/space-home-sc-$eng_kind" --kind "$eng_kind" --id SPH --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$TMP/space-home-sc-$eng_kind/res.json" \
    >"$TMP/space-home-$eng_kind.out" 2>"$TMP/space-home-$eng_kind.err" || rc=$?
  assert_rc 2 "$rc" "unrepresentable HOME ($eng_kind): exits 2"
  assert_has "$(cat "$TMP/space-home-$eng_kind.err")" "lane_engine: lane_engine_response_invalid" "unrepresentable HOME ($eng_kind): refuses with the facade's named refusal"
  assert_eq "" "$(cat "$TMP/space-home-$eng_kind.out")" "unrepresentable HOME ($eng_kind): no local fallback plan"
  assert_absent "$TMP/space-home-sc-$eng_kind" "unrepresentable HOME ($eng_kind): nothing written"
done

# Row 4, 5 and 19: a review lane asks again once its start directory exists, and
# again before each capacity retry. A declaration that stops verifying between
# the calls refuses through the EXIT path: the start directory is removed, the
# done file is written, no launch is noted, no spawn row opens and nothing runs.
FLIP_XDG="$TMP/flip-config"
mkdir -p "$FLIP_XDG/harness-core"
FLIP_DECL="$FLIP_XDG/harness-core/second-family-engine.json"
FLIP_COUNT="$TMP/flip.count"
FLIP_SCRIPT="$TMP/flip-declaration.sh"
cat > "$FLIP_SCRIPT" <<EOF
#!/usr/bin/env bash
n=\$(cat "\$LANE_TEST_FLIP_COUNT" 2>/dev/null || echo 0)
n=\$((n + 1))
echo "\$n" > "\$LANE_TEST_FLIP_COUNT"
if [ "\$n" -ge "\$LANE_TEST_FLIP_AT" ]; then cp "$BAD_DECL_XDG/harness-core/second-family-engine.json" "$FLIP_DECL"; fi
EOF
CAPACITY_EVENTS="$TMP/capacity-events.jsonl"
printf '%s\n' '{"type":"error","message":"Selected model is at capacity. Please try a different model."}' > "$CAPACITY_EVENTS"

# attempt 1: the declaration breaks before the real start directory's call.
FLIP_SC="$TMP/flip-sc-1"
mkdir -p "$FLIP_SC"
cp "$ENG_DECL" "$FLIP_DECL"
echo 0 > "$FLIP_COUNT"
: > "$SHIM_LOG"
rc=0
XDG_CONFIG_HOME="$FLIP_XDG" LANE_TEST_MKTEMP_ON_CWD="$FLIP_SCRIPT" LANE_TEST_FLIP_COUNT="$FLIP_COUNT" LANE_TEST_FLIP_AT=1 \
  launch --scratch "$FLIP_SC" --kind review --id FLIP1 --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$FLIP_SC/res.json" >"$TMP/flip1.out" 2>"$TMP/flip1.err" || rc=$?
assert_rc 2 "$rc" "digest changes before attempt 1's call: the launch exits 2"
assert_has "$(cat "$TMP/flip1.err")" "lane_engine_adapter_unverified" "digest changes before attempt 1's call: refused by name"
assert_eq "2" "$(head -n 1 "$FLIP_SC/FLIP1-review-r1.done")" "digest changes before attempt 1's call: the done file is written"
assert_eq "0" "$(find "$FLIP_SC/handback" -name 'cwd-*' | wc -l | tr -d ' ')" "digest changes before attempt 1's call: the start directory is discarded"
assert_absent "$FLIP_SC/lane-launches.tsv" "digest changes before attempt 1's call: no launch is noted"
assert_absent "$FLIP_SC/spawns.tsv" "digest changes before attempt 1's call: no spawn row opens"
assert_absent "$FLIP_SC/lane-picks.jsonl" "digest changes before attempt 1's call: no pick record"
assert_eq "0" "$( { grep -c -- '--mode json' "$SHIM_LOG" || true; } )" "digest changes before attempt 1's call: no agent process"

# the capacity retry: attempt 1 runs, the retry's call refuses.
FLIP_SC="$TMP/flip-sc-2"
mkdir -p "$FLIP_SC"
cp "$ENG_DECL" "$FLIP_DECL"
echo 0 > "$FLIP_COUNT"
: > "$SHIM_LOG"
rc=0
XDG_CONFIG_HOME="$FLIP_XDG" LANE_TEST_MKTEMP_ON_CWD="$FLIP_SCRIPT" LANE_TEST_FLIP_COUNT="$FLIP_COUNT" LANE_TEST_FLIP_AT=2 \
  LANE_TEST_OUTPUT_FILE="$CAPACITY_EVENTS" LANE_EXIT=1 LANE_LAUNCH_CAPACITY_BACKOFF_SECONDS=0 \
  launch --scratch "$FLIP_SC" --kind review --id FLIP2 --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$FLIP_SC/res.json" >"$TMP/flip2.out" 2>"$TMP/flip2.err" || rc=$?
assert_rc 2 "$rc" "digest changes before the retry's call: the launch exits 2"
assert_has "$(cat "$TMP/flip2.err")" "lane_engine_adapter_unverified" "digest changes before the retry's call: refused by name"
assert_eq "2" "$(head -n 1 "$FLIP_SC/FLIP2-review-r1.done")" "digest changes before the retry's call: the done file is written"
assert_eq "1" "$(find "$FLIP_SC/handback" -name 'cwd-*' | wc -l | tr -d ' ')" "digest changes before the retry's call: only attempt 1's start directory remains"
assert_absent "$FLIP_SC/spawns.tsv" "digest changes before the retry's call: no spawn row opens"
assert_eq "1" "$( { grep -c -- '--mode json' "$SHIM_LOG" || true; } )" "digest changes before the retry's call: the agent ran once, for attempt 1 only"

# Row 5: with the engine healthy, the retry's argv differs from attempt 1's only
# in the --cwd value.
RETRY_SC="$TMP/retry-sc"
mkdir -p "$RETRY_SC"
: > "$SHIM_LOG"
rc=0
LANE_TEST_OUTPUT_FILE="$CAPACITY_EVENTS" LANE_EXIT=1 LANE_LAUNCH_CAPACITY_BACKOFF_SECONDS=0 \
  launch --scratch "$RETRY_SC" --kind review --id RETRY --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$RETRY_SC/res.json" >"$TMP/retry.out" 2>"$TMP/retry.err" || rc=$?
RETRY_LINES=$(grep -- '--mode json' "$SHIM_LOG" || true)
assert_eq "2" "$(printf '%s\n' "$RETRY_LINES" | grep -c -- '--mode json' || true)" "capacity retry: two agent starts"
retry_first=$(printf '%s\n' "$RETRY_LINES" | sed -n 1p)
retry_second=$(printf '%s\n' "$RETRY_LINES" | sed -n 2p)
retry_cwd_1=$(printf '%s\n' "$retry_first" | sed 's/.* --cwd \([^ ]*\) .*/\1/')
retry_cwd_2=$(printf '%s\n' "$retry_second" | sed 's/.* --cwd \([^ ]*\) .*/\1/')
if [ "$retry_cwd_1" != "$retry_cwd_2" ] && [ -n "$retry_cwd_1" ] && [ -n "$retry_cwd_2" ]; then
  pass "capacity retry: the retry starts in a new directory"
else
  fail "capacity retry: the retry starts in a new directory ([$retry_cwd_1] vs [$retry_cwd_2])"
fi
assert_eq "${retry_first//$retry_cwd_1/CWD}" "${retry_second//$retry_cwd_2/CWD}" \
  "capacity retry: the second argv differs from the first only in --cwd"

# Row 6, 12, 13, 14, 15: a copy of the scripts tree whose identity facade is
# patched to edit the engine's answer after its own validation, so the launcher's
# own checks of the answer can be reached. The copy lives under $TMP; the
# scripts tree itself is untouched.
FARM="$TMP/farm"
mkdir -p "$FARM/scripts"
for eng_entry in "$SOURCE_ROOT"/scripts/*; do
  eng_name=$(basename "$eng_entry")
  [ "$eng_name" = lane_engine_identity.py ] || ln -s "$eng_entry" "$FARM/scripts/$eng_name"
done
ln -s "$SOURCE_ROOT/skills" "$FARM/skills"
python3 -I -c '
import sys
source, target = sys.argv[1:]
text = open(source, encoding="utf-8").read()
old = "        response = engine_call(args.entry, args.operation, request)\n"
assert text.count(old) == 1
hook = old + (
    "        _edit = os.environ.get(\"LANE_FARM_EDIT\")\n"
    "        if _edit and tuple(os.environ.get(\"LANE_FARM_OP\", \"A launch\").split()) == (args.entry, args.operation):\n"
    "            _counter = os.environ[\"LANE_FARM_COUNTER\"]\n"
    "            _n = (int(open(_counter).read() or 0) if os.path.exists(_counter) else 0) + 1\n"
    "            open(_counter, \"w\").write(str(_n))\n"
    "            if int(os.environ.get(\"LANE_FARM_ON\", \"0\")) in (0, _n):\n"
    "                exec(_edit, {\"response\": response, \"request\": request})\n"
)
open(target, "w", encoding="utf-8").write(text.replace(old, hook))
' "$SOURCE_ROOT/scripts/lane_engine_identity.py" "$FARM/scripts/lane_engine_identity.py"
FARM_LAUNCHER="$FARM/scripts/lane-launch.sh"

# farm_case <label> <on-call> <op> <edit> <kind> <dry|live>: sets FC_RC, FC_SC.
farm_case() {
  local label="$1" on="$2" op="$3" edit="$4" kind="$5" mode="$6" flag=()
  FC_SC="$TMP/fc-$label"
  FC_ERR="$TMP/fc-$label.err"
  FC_OUT="$TMP/fc-$label.out"
  [ "$mode" != dry ] || flag=(--dry-run)
  mkdir -p "$FC_SC"
  echo 0 > "$TMP/fc-$label.count"
  : > "$SHIM_LOG"
  FC_RC=0
  SCRIPT="$FARM_LAUNCHER" LANE_FARM_COUNTER="$TMP/fc-$label.count" LANE_FARM_ON="$on" LANE_FARM_OP="$op" LANE_FARM_EDIT="$edit" \
    launch ${flag[@]+"${flag[@]}"} --scratch "$FC_SC" --kind "$kind" --id "FC$label" --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$FC_SC/res.json" >"$FC_OUT" 2>"$FC_ERR" || FC_RC=$?
}
FARM_WRAPPER='response["wrapper"] = response["wrapper"][:-1] + ["-c", "x=1", "--"]'
FARM_AGENT='i = response["agent"].index("--model") + 1; response["agent"][i] = "other/model"'
FARM_CONFIG='response["config_text"] = response["config_text"] + "#"'
FARM_REQUIRES='response["requires"] = []'
FARM_NOHOOK='a = response["agent"]; i = a.index("--hook"); del a[i:i + 2]'
FARM_FS='w = response["wrapper"]; k = [j for j, t in enumerate(w) if t.startswith("permissions.lane.filesystem=")][0]; w[k] = w[k][:-2] + ", \"/extra-root\"=\"write\" }"'

# the unedited farm launches exactly as the real tree does
farm_case sane 0 "A launch" 'pass' review dry
assert_rc 0 "$FC_RC" "farm: an unedited answer plans the review lane"

# Row 6 and 15: a later answer that differs from the first in anything but the
# --cwd value refuses before the lane starts.
for farm_edit_name in wrapper agent config hook; do
  case "$farm_edit_name" in
    wrapper) farm_edit="$FARM_WRAPPER" ;;
    agent) farm_edit="$FARM_AGENT" ;;
    config) farm_edit="$FARM_CONFIG" ;;
    hook) farm_edit='response["hook_path"] = response["hook_path"] + ".changed"; a = response["agent"]; a[a.index("--hook") + 1] = response["hook_path"]' ;;
  esac
  farm_case "late-$farm_edit_name" 2 "A launch" "$farm_edit" review live
  assert_rc 2 "$FC_RC" "a later answer with a different $farm_edit_name: exits 2"
  assert_has "$(cat "$FC_ERR")" "lane_launch_response_changed" "a later answer with a different $farm_edit_name: refused by name"
  assert_eq "2" "$(head -n 1 "$FC_SC/FClate-$farm_edit_name-review-r1.done")" "a later answer with a different $farm_edit_name: the done file is written"
  assert_eq "0" "$(find "$FC_SC/handback" -name 'cwd-*' | wc -l | tr -d ' ')" "a later answer with a different $farm_edit_name: the start directory is discarded"
  assert_eq "0" "$( { grep -c -- '--mode json' "$SHIM_LOG" || true; } )" "a later answer with a different $farm_edit_name: no agent process"
  assert_absent "$FC_SC/spawns.tsv" "a later answer with a different $farm_edit_name: no spawn row"
done
# the same edit on a build lane (one call only) is never read
farm_case build-one-call 2 "A launch" "$FARM_WRAPPER" build dry
assert_rc 0 "$FC_RC" "a build lane makes one call: an edit to a second answer is never seen"

# Row 12: a response requiring nothing refuses (exit 69), never reads as nothing required.
farm_case no-requires 0 "A launch" "$FARM_REQUIRES" build dry
assert_rc 69 "$FC_RC" "an empty requires list: exits 69"
assert_eq "lane_launch_codex_missing" "$(cat "$FC_ERR")" "an empty requires list: refused by name"
assert_eq "" "$(cat "$FC_OUT")" "an empty requires list: plans nothing"

# Row 13: a review or blind answer whose argv has no hook token refuses, dry run included.
for eng_kind in review blind; do
  farm_case "no-hook-$eng_kind" 0 "A launch" "$FARM_NOHOOK" "$eng_kind" dry
  assert_rc 2 "$FC_RC" "$eng_kind answer with no hook token: exits 2"
  assert_eq "lane_launch_review_guard_missing" "$(cat "$FC_ERR")" "$eng_kind answer with no hook token: refused by name"
  assert_eq "" "$(cat "$FC_OUT")" "$eng_kind answer with no hook token: plans nothing"
done

# Row 14: a wrapper whose filesystem value differs from the launcher's roots refuses.
for eng_kind in build review blind; do
  farm_case "fs-$eng_kind" 0 "A launch" "$FARM_FS" "$eng_kind" dry
  assert_rc 2 "$FC_RC" "$eng_kind wrapper with one extra writable root: exits 2"
  assert_eq "lane_launch_response_filesystem_mismatch" "$(cat "$FC_ERR")" "$eng_kind wrapper with one extra writable root: refused by name"
  assert_eq "" "$(cat "$FC_OUT")" "$eng_kind wrapper with one extra writable root: plans nothing"
done

# The farm changes an already validated answer. Real caller paths must match G.
ANSWER_HOOK="$TMP/answer-guard.mjs"
: > "$ANSWER_HOOK"
for eng_kind in review blind; do
  farm_case "answered-hook-$eng_kind" 0 "A launch" \
    "response['hook_path'] = '$ANSWER_HOOK'; a = response['agent']; a[a.index('--hook') + 1] = response['hook_path']" "$eng_kind" dry
  assert_rc 0 "$FC_RC" "$eng_kind consumes the answered hook"
  assert_has "$(cat "$FC_OUT")" "--hook $ANSWER_HOOK" "$eng_kind argv uses the answered hook"
  rc=0
  ROLL_HOOK="$ANSWER_HOOK" launch --dry-run --scratch "$FC_SC" --kind "$eng_kind" --id PINHOOK --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$FC_SC/pin.json" \
    >"$TMP/pin-hook.out" 2>"$TMP/pin-hook.err" || rc=$?
  assert_rc 2 "$rc" "$eng_kind rejects a different caller hook"
  assert_has "$(cat "$TMP/pin-hook.err")" "lane_engine_guard_unverified" "$eng_kind names the hook refusal"
  rc=0
  ROLL_HOOK="$HOOK" launch --dry-run --scratch "$FC_SC" --kind "$eng_kind" --id PINHOOK --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$FC_SC/res.json" \
    >"$TMP/pin-hook.out" 2>"$TMP/pin-hook.err" || rc=$?
  assert_rc 0 "$rc" "$eng_kind accepts a matching caller hook"
  assert_has "$(cat "$TMP/pin-hook.out")" "--hook $HOOK" "$eng_kind keeps a matching caller hook"
done
farm_case runtime-root 0 "X roots" 'response["roots"] = [response["roots"][0] + "-other"]' build dry
assert_rc 0 "$FC_RC" "a different engine root names the config"
assert_has "$(cat "$FC_OUT")" ".omp-other-config.yml" "config suffix comes from the engine root"

# An X roots answer of more than one root is not a root for the OMP home.
farm_case two-roots 0 "X roots" 'response["roots"].append("/extra-root")' build dry
assert_rc 2 "$FC_RC" "two OMP home roots: exits 2"
assert_eq "lane_launch_engine_roots_invalid" "$(cat "$FC_ERR")" "two OMP home roots: refused by name"

# A missing installed hook now refuses before the runtime probe, even on a dry run.
mv "$HOOK" "$HOOK.off"
rc=0
PATH="$NO_CODEX_BIN:/usr/bin:/bin" HOME="$HOME" "$SCRIPT" --dry-run --scratch "$TMP/both-missing-sc" --kind review --id BOTH --round 1 \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$TMP/both-missing-sc/res.json" \
  >"$TMP/both-missing.out" 2>"$TMP/both-missing.err" || rc=$?
mv "$HOOK.off" "$HOOK"
assert_rc 2 "$rc" "no hook file and no codex: guard verification comes first"
assert_has "$(cat "$TMP/both-missing.err")" "managed_hook_omp_adapter_file_absent" "missing hook named"
assert_absent "$TMP/both-missing-sc" "no hook file and no codex: nothing written"

# Row 16: a successful launch starts exactly one agent process (one probe, no
# agent in the probe); a refusal starts none.
for eng_kind in build review blind; do
  eng_sc="$TMP/proc-$eng_kind"
  mkdir -p "$eng_sc"
  : > "$SHIM_LOG"
  : > "$CONFIG_LOG"
  rc=0
  launch --scratch "$eng_sc" --kind "$eng_kind" --id "PROC$eng_kind" --round 1 \
    "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$eng_sc/res.json" >"$TMP/proc-$eng_kind.out" 2>"$TMP/proc-$eng_kind.err" || rc=$?
  assert_rc 0 "$rc" "$eng_kind launch through the engine exits 0"
  assert_eq "1" "$( { grep -c -- '--mode json' "$SHIM_LOG" || true; } )" "$eng_kind launch: exactly one agent process"
  assert_eq "1" "$( { grep -c 'lane-probe' "$SHIM_LOG" || true; } )" "$eng_kind launch: one probe, and the probe holds no agent"
  case "$(grep 'lane-probe' "$SHIM_LOG")" in
    *'omp -p'*) fail "$eng_kind launch: the probe was handed the agent argv" ;;
    *) pass "$eng_kind launch: the probe was not handed the agent argv" ;;
  esac
  printf 'bash:\n  autoBackground:\n    enabled: false\n    thresholdMs: 60000\nasync:\n  enabled: false\n' > "$TMP/proc-expected-config"
  if cmp -s "$TMP/proc-expected-config" "$CONFIG_LOG"; then
    pass "$eng_kind launch: the lane's config file bytes are today's"
  else
    fail "$eng_kind launch: the lane's config file bytes differ from today's"
  fi
  assert_eq "kind=$eng_kind(omp -p --thinking $THINKING)" "$(cut -f4 "$eng_sc/spawns.tsv")" "$eng_kind launch: the spawn-row label is today's"
done

if [ "$FAILURES" -ne 0 ]; then
  printf '%d failed\n' "$FAILURES"
  exit 1
fi
printf 'ALL TESTS PASSED\n'
