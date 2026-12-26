#!/usr/bin/env bash
# scripts/roll-queue.sh — queue a pool-gated omp -p launch.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOLKIT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
GATE="${ROLL_GATE:-$SCRIPT_DIR/pool-gate.sh}"
PREREQ="${ROLL_PREREQ:-$TOOLKIT_ROOT/skills/orchestrate/managed_hook_prereq.py}"
RESULT_HELPER="$SCRIPT_DIR/lane_result.py"
SPAWN_LEDGER="$TOOLKIT_ROOT/scripts/lanes/spawn_ledger.py"
# Both optional: the engine's launch answer names whichever the caller leaves
# out. An empty ROLL_HOOK counts as left out; an empty ROLL_MODEL is refused.
HOOK="${ROLL_HOOK:-}"
MODEL="${ROLL_MODEL-}"
model_supplied="${ROLL_MODEL+yes}"
THINKING="${ROLL_THINKING:-high}"
source "$SCRIPT_DIR/model-selection.sh"
source "$SCRIPT_DIR/lib/lane-launch-op.sh"
ENGINE_FACADE="$SCRIPT_DIR/lane_engine_identity.py"

usage() {
  cat <<'EOF'
usage: roll-queue.sh [--dry-run] [--unattended | --attended] [--row-history TEXT] [--scratch DIR] [--parent-session UUID] [--size S|M|L] [--replace-stale] [-h] <id> <round> [brief]

Queue a pool-gated builder launch for <id> at <round>. A successful terminal
stream becomes run-r<round>.json (`lane-result/v1`); raw events remain in the
adjacent `.events.jsonl` file without tool_execution_update events. Gate and
command diagnostics go to run-r<round>.err; overrides must support --queued-stderr.
A failed filter makes no result. A --wait pool-gate exit 75 is terminal.
Only authorized stale replacement archives an unfinished pair in run-r<round>.qN.
Default brief: <scratch>/<id>/brief-<round>.md
Scratch dir: --scratch or ROLL_SCRATCH.
--size S|M|L passes --deadline 1800|3600|5400 to pool-gate. Absent: gate default.

ROLL_MODEL (<provider>/<model>) and ROLL_HOOK (the guard hook's absolute path)
are optional. The engine's launch answer names each one the caller leaves out;
with neither a caller value nor an answer the launcher refuses
(lane_engine_default_model_missing, lane_engine_default_hook_missing) before
anything is written. An empty ROLL_HOOK counts as left out; an empty
ROLL_MODEL is refused.

The engine's launch operation names the pool and its default cap from the
model's provider prefix (the xai pool: 6, or XAI_CAP; any other pool: 4); a
prefix it has no pool for is refused (lane_engine_pool_unknown). With no engine
declaration the launcher refuses (lane_engine_unconfigured) before anything is
written. ROLL_POOL_CAP overrides the per-pool default caps.
ROLL_PREREQ, when set and non-empty, must name an executable regular file
(roll_queue_prereq_invalid otherwise); unset or empty runs the shipped prereq.

A live launch needs the row's gate base, <scratch>/dispatch/<id>.base (one
line: a full 40-hex commit id, then a newline), which scripts/roll-dispatch.sh
writes before it queues the lane. roll-queue.sh reads it with
scripts/row_base.py and never writes, replaces or removes it, nor resolves a
base from a ref. A refusal comes before the done file, the hand-back dir, the
lane config, the prereq output and the queued job, and exits 2:
  roll_queue_base_record_missing        the record does not exist
  roll_queue_base_record_malformed      not a regular file holding exactly one
                                        40-hex id and a newline
  roll_queue_base_record_not_a_commit   the id names no commit
  roll_queue_base_record_not_ancestor   the id is not an ancestor of HEAD
  roll_queue_base_record_unconfined     the record would land inside the
                                        worktree, git common dir or hand-back dir
--dry-run does not read the record.

For rounds >=2 the detached waiter publishes dispatch/<id>-r<round>.head before
pool admission, using the same serialized publisher as lane-launch.sh. Grammar:
SHA LF, optional "ROUND KIND: evidence-only" LF, optional "DIFF MAIN: " SHA LF;
each at most once in that order, lowercase 40-hex SHA, maximum 119 bytes.
--round-kind code|evidence-only and --diff-main SHA are given at most once;
evidence-only and main elections require numeric fix round >=2. Main must be
independently observed by the trusted caller, never elected from text or refs.
Evidence fixes publish the strict snapshot exclusively, then .head last;
complete pairs are reused unchanged, incomplete/conflicting pairs refuse.
The lane cannot publish either record. Failure prevents lane entry with queue-log
reason roll_queue_round_head_invalid, malformed, conflict, unwritable, unconfined,
snapshot_incomplete or snapshot_invalid (same prefix). Dry runs and round 1
write no head record. SHA-only records remain ordinary and conservative.

One lane per key. The key is (<id>, <round>, the resolved worktree); its
record, <scratch>/<id>/lane-r<round>.key, is exactly six lines:
  roll-queue-key/v1
  row=<id>
  round=<round>
  worktree=<resolved worktree>
  pid=<the detached waiter's pid>
  result=<scratch>/<id>/run-r<round>.json (absolute)
The waiter holds the worktree's exclusive lock,
<scratch>/locks/worktree-<sha256 of the worktree, 24 hex>.lock, for the lane's
whole run, waiting and running, and starts nothing until the record names it
(a FIFO, a symlink or any non-regular file at the record path reads as not
naming it; the poll never blocks).
A live launch reads the record before anything is written, takes the lock
without waiting, and reads the record again under the lock. A refusal comes
before the done file and everything after it, and exits 2:
  roll_queue_key_live              the recorded pid is alive; prints that pid
                                   and the result path
  roll_queue_key_finished          the result exists; queue a new round
  roll_queue_key_stale             the recorded pid is gone and there is no
                                   result; --replace-stale replaces the record
                                   after reading the pid again under the lock
  roll_queue_key_record_malformed  the record is not a regular file holding
                                   exactly those six lines (pid: 1 to 10
                                   digits, no leading zero)
  roll_queue_key_record_mismatch   the record names another row, round,
                                   worktree or result
  roll_queue_key_pid_unreadable    the recorded pid's liveness cannot be read
  roll_queue_key_record_unwritable the record could not be written once the
                                   waiter started; the waiter then exits 2
                                   without starting the lane
                                   (roll_queue_key_record_absent in the queue
                                   log)
  roll_queue_worktree_locked       another lane holds the worktree's lock, or
                                   the holder record (below) names a live pid
                                   or a process group with a live member
  roll_queue_worktree_lock_unavailable
                                   the lock file could not be opened or locked,
                                   or is not the regular file at its path
  roll_queue_worktree_holder_malformed
                                   the lock is free and the holder record is
                                   not a regular file holding exactly the six
                                   lines below
  roll_queue_worktree_holder_pid_unreadable
                                   the lock is free and the liveness of a pid
                                   or process group the holder record names
                                   cannot be read
Nothing is replaced without --replace-stale, which never replaces a live,
finished, malformed, mismatched or unreadable record. --dry-run reads neither
the record nor the lock.

The gated lane never holds the lock: fd 9 is closed for it, so no lane process
or anything it leaves behind can keep or release it. The gate starts in its own
process group (setsid), so the group's id is the gate's pid, and every process
the gate starts is in that group unless it moves itself to another. The holder
record, <scratch>/locks/worktree-<the same 24 hex>.holder, is exactly seven
lines:
  roll-queue-holder/v1
  waiter=<the waiter's pid>
  gate=<the gated lane's pid, or - before it starts>
  pgid=<the gate's process group id, or - before it starts>
  row=<id>
  round=<round>
  result=<the result path>
gate and pgid are both - or both a pid. The launcher writes the record (gate=-,
pgid=-) before the key record. The waiter rewrites it with the gate's pid and
group before the gate starts; if it cannot, the lane is not started and the
waiter exits 2 (roll_queue_worktree_holder_unwritable in the queue log). When
the gate's pid exits, the waiter keeps the lock and the record until the gate's
process group has no live member, so a signal to the gate alone never frees the
worktree while the lane it started runs. Then the waiter removes the record,
releases the lock and publishes the done file; a waiter that ends while its
gate or the gate's group still runs (a signal) keeps the record. The worktree
is busy while the lock is held, a pid the record names is alive, or the group
it names has a live member, so the gate of a killed waiter still keeps it. A
refusal names only live pids and groups as the holder; a record whose pids and
group are all gone is named a stale record, and with the lock free it is
replaced.

Exit 87: the builder's hand-back names a commit (7–40 hex that resolves in
the worktree and is not the before-HEAD) but worktree HEAD did not move.
EOF
}

shell_line() {
  local rendered="" arg quoted
  for arg in "$@"; do
    printf -v quoted '%q' "$arg"
    rendered="${rendered}${rendered:+ }${quoted}"
  done
  printf '%s\n' "$rendered"
}

dry_print() {
  printf 'DRY-RUN %s\n' "$(shell_line "$@")"
}

scratch="${ROLL_SCRATCH:-}"
dry_run=0
parent_session_arg=""
unattended=0
attended=0
row_history=""
deadline=""
replace_stale=0
pos=()
round_kind_arg="" diff_main="" round_kind_given=0 diff_main_given=0
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --dry-run)
      dry_run=1
      shift
      ;;
    --unattended)
      unattended=1
      shift
      ;;
    --attended)
      attended=1
      shift
      ;;
    --replace-stale)
      replace_stale=1
      shift
      ;;
    --row-history)
      if [ $# -lt 2 ] || [ -z "$2" ]; then
        echo "roll-queue: --row-history needs a value" >&2
        exit 2
      fi
      row_history="$2"
      shift 2
      ;;
    --round-kind|--diff-main)
      option="$1"
      if [ $# -lt 2 ] || [ -z "$2" ]; then echo "roll-queue: $option needs a value" >&2; exit 2; fi
      if [ "$option" = --round-kind ]; then
        if [ "$round_kind_given" -eq 1 ]; then echo "roll-queue: repeated --round-kind" >&2; exit 2; fi
        round_kind_given=1; round_kind_arg="$2"
      else
        if [ "$diff_main_given" -eq 1 ]; then echo "roll-queue: repeated --diff-main" >&2; exit 2; fi
        diff_main_given=1; diff_main="$2"
      fi
      shift 2
      ;;
    --size)
      if [ $# -lt 2 ] || [ -z "$2" ]; then
        echo "roll-queue: --size needs a value" >&2
        exit 2
      fi
      case "$2" in
        S) deadline=1800 ;;
        M) deadline=3600 ;;
        L) deadline=5400 ;;
        *)
          echo "roll-queue: --size must be S, M, or L" >&2
          exit 2
          ;;
      esac
      shift 2
      ;;
    --scratch)
      if [ $# -lt 2 ]; then
        echo "roll-queue: --scratch needs a value" >&2
        exit 2
      fi
      scratch="$2"
      shift 2
      ;;
    --parent-session)
      if [ $# -lt 2 ]; then
        echo "roll-queue: --parent-session needs a value" >&2
        exit 2
      fi
      parent_session_arg="$2"
      if [ -n "$parent_session_arg" ] && ! [[ "$parent_session_arg" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
        echo "roll-queue: --parent-session is not a session id: $parent_session_arg" >&2
        exit 2
      fi
      shift 2
      ;;
    --)
      shift
      pos+=("$@")
      break
      ;;
    -*)
      echo "roll-queue: unrecognized argument: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      pos+=("$1")
      shift
      ;;
  esac
done

resolve_parent_session() {
  local candidate uuid_re='^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
  for candidate in "$parent_session_arg" "${CLAUDE_SESSION_ID:-}" "${CLAUDE_CODE_SESSION_ID:-}"; do
    if [[ "$candidate" =~ $uuid_re ]]; then
      printf '%s' "$candidate" | tr 'A-F' 'a-f'
      return
    fi
  done
  printf 'unknown'
}

if [ -z "$scratch" ]; then
  echo "roll-queue: scratch required (--scratch or ROLL_SCRATCH)" >&2
  exit 2
fi
if [ "${#pos[@]}" -lt 2 ]; then
  usage >&2
  exit 2
fi

id="${pos[0]}"
round="${pos[1]}"
job_dir="$scratch/$id"
wt="$job_dir/worktree"
brief="${pos[2]:-$job_dir/brief-$round.md}"
kind_args=()
if [ "$round_kind_given" -eq 1 ]; then kind_args=(--round-kind "$round_kind_arg"); fi
if [ "$diff_main_given" -eq 1 ] && ! [[ "$diff_main" =~ ^[0-9a-f]{40}$ ]]; then
  echo "roll-queue: --diff-main must be a full lowercase commit id" >&2
  exit 2
fi
if [ "$diff_main_given" -eq 1 ] || [ "$round_kind_arg" = evidence-only ]; then
  if ! [[ "$round" =~ ^0*([2-9]|[1-9][0-9]+)$ ]]; then
    echo "roll-queue: evidence-only and --diff-main require a numeric fix round >=2" >&2
    exit 2
  fi
fi
if [ "$attended" -eq 1 ] && [ "$unattended" -eq 1 ]; then
  echo "roll-queue: --attended and --unattended are mutually exclusive" >&2
  exit 2
fi
if [ -n "$row_history" ] && [ "$attended" -eq 1 ]; then
  echo "roll-queue: --row-history cannot be used with --attended" >&2
  exit 2
fi

# The model's checks, for the caller's value here and for the engine's default
# once the launch operation has answered.
check_model() {
  model_selection_check "$MODEL" || exit 2
  if [ -z "$MODEL" ]; then
    echo "roll-queue: empty model" >&2
    exit 2
  fi
  # Shape only, not a provider table: a model needs a slash and a non-empty part
  # after it. A bare provider (xai-oauth) or an empty remainder (xai-oauth/)
  # names no lane the census can count and is refused before any output.
  case "$MODEL" in
    */?*) ;;
    *)
      echo "roll-queue: unknown model provider prefix: $MODEL" >&2
      exit 2
      ;;
  esac
}

resolve_worktree() {
  wt_abs=$(cd "$wt" 2>/dev/null && pwd -P) || {
    echo "roll_queue_worktree_unresolved" >&2
    exit 2
  }
  case "$wt_abs" in
    /tmp|/tmp/*|/private/tmp|/private/tmp/*)
      echo "roll_queue_worktree_tmp_unconfined" >&2
      exit 2
      ;;
  esac
}

# Diagnose a supplied fix brief even before its worktree exists. With no
# brief, report worktree errors first. Only a round-one envelope preview
# can plan from the path alone; it never launches or publishes a record.
wt_abs=""
if [ ! -f "$brief" ]; then resolve_worktree; fi
if [ "$dry_run" -eq 1 ] && [ "$round" = 1 ] && [ "$round_kind_given" -eq 0 ] && [ ! -e "$brief" ] && [ ! -L "$brief" ]; then
  round_kind=code
else
  round_kind=$(python3 -I "$SCRIPT_DIR/lane_result.py" --brief-kind "$brief" ${kind_args[@]+"${kind_args[@]}"}) || exit 2
fi
if [ "$round_kind" = evidence-only ] && ! [[ "$round" =~ ^0*([2-9]|[1-9][0-9]+)$ ]]; then
  echo "roll-queue: evidence-only and --diff-main require a numeric fix round >=2" >&2
  exit 2
fi
evidence_only=0
if [ "$round_kind" = evidence-only ]; then evidence_only=1; fi
if [ "$attended" -ne 1 ] && [ "$round" != 1 ]; then
  expected_history="${row_history:-History: make a new commit; never amend and never force-push. The orchestrator lands it with a plain push.}"
  if [ "$evidence_only" -eq 1 ]; then
    if [ -n "$row_history" ]; then echo "roll-queue: evidence-only history is renderer-owned" >&2; exit 2; fi
    expected_history="History: evidence-only; keep the clean launch HEAD, do not manufacture a commit; never amend and never force-push."
  fi
  if [ ! -f "$brief" ] || ! grep -Fqx -- "$expected_history" "$brief"; then
    echo "roll-queue: unattended fix brief missing history instruction; render with scripts/mk-fix-brief.py --unattended" >&2
    exit 2
  fi
fi
[ -z "$model_supplied" ] || check_model
[ -n "$wt_abs" ] || resolve_worktree
git_common=$(git -C "$wt_abs" rev-parse --git-common-dir 2>/dev/null) || {
  echo "roll_queue_git_common_dir_unresolved" >&2
  exit 2
}
case "$git_common" in
  /*) git_common_abs=$(cd "$git_common" 2>/dev/null && pwd -P) ;;
  *) git_common_abs=$(cd "$wt_abs/$git_common" 2>/dev/null && pwd -P) ;;
esac || {
  echo "roll_queue_git_common_dir_unresolved" >&2
  exit 2
}
# The worktree's own git dir: the common dir itself for a main checkout, or
# <common>/worktrees/<name> for a linked worktree. It is read with GIT_DIR,
# GIT_COMMON_DIR and GIT_WORK_TREE dropped, so an inherited variable naming
# another worktree's git dir can never put that dir in the envelope. Any other
# location is refused before anything launches, a dry run included.
git_dir=$(unset GIT_DIR GIT_COMMON_DIR GIT_WORK_TREE; git -C "$wt_abs" rev-parse --git-dir 2>/dev/null) || git_dir=""
case "$git_dir" in
  '') git_dir_abs="" ;;
  /*) git_dir_abs=$(cd "$git_dir" 2>/dev/null && pwd -P) || git_dir_abs="" ;;
  *) git_dir_abs=$(cd "$wt_abs/$git_dir" 2>/dev/null && pwd -P) || git_dir_abs="" ;;
esac
if [ -z "$git_dir_abs" ]; then
  echo "roll_queue_git_dir_unresolved: git rev-parse --git-dir names no directory for $wt_abs" >&2
  exit 2
fi
git_dir_entries=()
if [ "$git_dir_abs" = "$git_common_abs" ]; then
  :
elif [ "${git_dir_abs%/*}" = "$git_common_abs/worktrees" ]; then
  git_dir_entries=("$git_common_abs/worktrees" read "$git_dir_abs" write)
else
  echo "roll_queue_git_dir_unconfined: $git_dir_abs is neither the git common dir $git_common_abs nor a directory directly under $git_common_abs/worktrees" >&2
  exit 2
fi
if [ -d "$scratch" ]; then
  scratch_abs=$(cd "$scratch" && pwd -P)
else
  scratch_abs=$(python3 -I -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$scratch")
fi
handback_dir="$scratch_abs/handback/${id}-r${round}"
done_path="$job_dir/${id}-build-r${round}.done"
# The ~/.omp root comes from the engine's roots operation (X roots).
omp_roots_json=$(python3 -I "$ENGINE_FACADE" engine X roots --request-json '{}') || exit 2
omp_root=$(printf '%s' "$omp_roots_json" | python3 -I -c 'import json,sys
roots = json.load(sys.stdin)["roots"]
if len(roots) != 1:
    raise SystemExit(1)
sys.stdout.write(roots[0])') || {
  echo "lane_engine_response_invalid: roots must name exactly one root" >&2
  exit 2
}
# The lane config is named for the runtime that reads it: its root's folder name
# without the leading dot.
runtime_name="${omp_root##*/}"
lane_config="$scratch_abs/$id/run-r$round.${runtime_name#.}-config.yml"
# codex-cli >= 0.153 replaced sandbox_mode/sandbox_workspace_write with named
# permission profiles and refuses to run without one. The profile is supplied
# inline so ~/.codex/config.toml needs no [permissions] table: `:workspace`
# is the built-in workspace-write shape (cwd + tmp writable, everything else
# read-only, network off). The lane adds write on the git common dir, ~/.omp
# and the per-lane hand-back root, and outbound network. Checked 2026-09-21
# against a real linked worktree: outside the worktree and $HOME denied,
# ~/.omp writable, network 200; the control without the extras denied
# git-common, ~/.omp and network.
# `:workspace` also makes the sandbox cwd's own git dir read-only, and that
# carve-out wins over the common-dir write. For a linked worktree the own git
# dir is <common>/worktrees/<name>, so with the common dir alone a lane cannot
# write its index or HEAD (`git add` fails on index.lock), while a sibling
# worktree's git dir under the same common dir stays writable. Verified
# 2026-11-21 against codex-cli 0.169.1 and a real linked worktree. So a linked
# worktree's lane also gets <common>/worktrees read-only, which puts every
# other worktree's git dir back to read-only, and its own git dir writable,
# the more specific entry: commit and branch create and delete then work, and
# a sibling's git dir, <common>/worktrees itself and the clone's working tree
# are refused (scripts/tests/test-lane-gitdir-envelope.sh runs this under a
# real codex sandbox). A main checkout's git dir is the common dir itself;
# its explicit write entry wins over the carve-out, so it gets no worktrees or
# own-dir entry, which would repeat a key.
# Keys are TOML basic strings; JSON string escaping is a valid subset, so a
# space, `$`, `#` or backslash in any path survives (probed 2026-09-21). A
# literal double quote does NOT: codex 0.153.4's Seatbelt profile compiler
# rejects it (`sandbox-exec: unbound variable`, exit 65) — it fails closed, no
# lane launches, so it is a known gap rather than an escape.
# The row's dispatch record, <scratch>/dispatch, holds the gate's base, which
# no lane may rewrite; `:workspace` makes the temp roots writable and a scratch
# can sit under one, so it is carved out read-only (as lane-launch.sh does).
# The launch operation (A launch, form queued-build) is called once per run,
# here, after the roots are built and before anything is read from the dispatch
# record or written. It returns the sandbox wrapper, the agent argv, the
# config text, the model and guard hook, the pool and its default cap, the
# spawn-row label and the harness name; no argv, default model, hook file, pool
# table or sandbox prefix is spelled in this file. A model or hook the caller
# left out is sent as null, and the facade refuses an answer without one.
launch_request=$(python3 -I -c 'import json,sys
a = sys.argv[1:]
model, thinking, wt, config, hook = a[:5]
roots = a[5:]
print(json.dumps({"form": "queued-build", "model": model or None, "thinking": thinking, "cwd": wt,
                  "wrapper_cwd": wt, "roots": [[p, m] for p, m in zip(roots[0::2], roots[1::2])],
                  "config_path": config, "background_threshold_ms": 60000, "hook_path": hook or None,
                  "output_schema": None, "result_path": None}))' \
  "$MODEL" "$THINKING" "$wt_abs" "$lane_config" "$HOOK" \
  "$git_common_abs" write ${git_dir_entries[@]+"${git_dir_entries[@]}"} "$omp_root" write "$handback_dir" write "$scratch_abs/dispatch" read) || {
  echo "roll-queue: could not build the launch request" >&2
  exit 2
}
lane_launch_op "$ENGINE_FACADE" "$launch_request" || exit 2
# The facade holds both to the caller's value when there was one.
MODEL="$LANE_LAUNCH_MODEL"
HOOK="$LANE_LAUNCH_HOOK_PATH"
[ -n "$model_supplied" ] || check_model
POOL="$LANE_LAUNCH_POOL"
CAP="${ROLL_POOL_CAP:-$LANE_LAUNCH_POOL_CAP}"
if ! [[ "$CAP" =~ ^[0-9]+$ ]] || [ "$CAP" -le 0 ]; then
  echo "roll-queue: invalid pool cap: $CAP" >&2
  exit 2
fi
for required_program in ${LANE_LAUNCH_REQUIRES[@]+"${LANE_LAUNCH_REQUIRES[@]}"}; do
  if ! command -v "$required_program" >/dev/null 2>&1; then
    echo "roll_queue_codex_missing" >&2
    exit 69
  fi
done
# An explicit ROLL_PREREQ must be an executable regular file; unset or empty
# keeps the shipped default (line 8), run under python3 as before.
if [ -n "${ROLL_PREREQ:-}" ] && { [ ! -f "$ROLL_PREREQ" ] || [ ! -x "$ROLL_PREREQ" ]; }; then
  echo "roll_queue_prereq_invalid: ROLL_PREREQ=$ROLL_PREREQ is not an executable regular file" >&2
  exit 2
fi

# The gate's base is the row's record, which scripts/roll-dispatch.sh writes
# before it queues the lane. This lane can write the git common dir and move a
# ref, so the launcher only reads the record: a missing or invalid one means the
# dispatcher was bypassed. A refusal comes before the done-file trap, the
# hand-back dir, the lane config and the prereq output, so it writes nothing.
if [ "$dry_run" -ne 1 ]; then
  base_record="$scratch_abs/dispatch/${id}.base"
  record_rc=0
  python3 -I "$SCRIPT_DIR/row_base.py" read --record "$base_record" --scratch "$scratch_abs" \
    --root "$wt_abs" --root "$git_common_abs" --root "$handback_dir" > /dev/null || record_rc=$?
  case "$record_rc" in
    0) ;;
    3)
      echo "roll_queue_base_record_missing: $base_record does not exist; scripts/roll-dispatch.sh writes the row's record before it queues the lane" >&2
      exit 2
      ;;
    5)
      echo "roll_queue_base_record_not_a_commit: $base_record names no commit in $wt_abs" >&2
      exit 2
      ;;
    6)
      echo "roll_queue_base_record_not_ancestor: $base_record names a commit that is not an ancestor of HEAD in $wt_abs" >&2
      exit 2
      ;;
    7)
      echo "roll_queue_base_record_unconfined: $base_record is not a dispatch record outside the worktree, git common dir and hand-back dir" >&2
      exit 2
      ;;
    *)
      echo "roll_queue_base_record_malformed: $base_record must be a regular file holding one full 40-hex commit id and a newline" >&2
      exit 2
      ;;
  esac
fi

# One lane per (<id>, <round>, worktree) key. The record names the detached
# waiter's pid and the lane's result path; liveness is the live pid, read at
# use time, and the record only says which pid to read. The worktree's lock is
# a kernel flock that the waiter holds for the lane's whole run. Both are read
# before the done file is cleared, so a refused call leaves the existing lane's
# done file, events, result and record as they were.
key_record="$scratch_abs/$id/lane-r$round.key"
result_abs="$scratch_abs/$id/run-r$round.json"
# The waiter's poll: prints "named" when the record is a regular file (never
# followed through a symlink, opened O_NONBLOCK so a FIFO cannot block it)
# holding the line pid=<argv 2>; anything else prints "absent".
key_names_pid_py='
import os, stat, sys
named = False
try:
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except OSError:
    fd = None
if fd is not None:
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            named = "pid=" + sys.argv[2] in os.read(fd, 65537).decode("utf-8", "replace").split("\n")
    except OSError:
        named = False
    finally:
        os.close(fd)
print("named" if named else "absent")
'
# The holder record writer: argv holder waiter gate row round result. gate is a
# pid, "-" (not started), or "parent": this process's parent, the waiter's
# subshell that then becomes the gate. pgid is recorded as the same value: the
# gate calls setsid before it runs, so its process group id is its pid. Written
# to a temporary file and renamed into place; anything unrecordable exits
# non-zero.
holder_write_py='
import os, re, sys
holder, waiter, gate, row, rnd, result = sys.argv[1:7]
if gate == "parent":
    gate = str(os.getppid())
pid = r"[1-9][0-9]{0,9}"
if not re.fullmatch(pid, waiter) or not (gate == "-" or re.fullmatch(pid, gate)) or any(ch in value for value in (row, rnd, result) for ch in "\r\n"):
    raise SystemExit("roll_queue_worktree_holder_unwritable: a holder field is not a pid or holds a line break")
data = "roll-queue-holder/v1\nwaiter=%s\ngate=%s\npgid=%s\nrow=%s\nround=%s\nresult=%s\n" % (waiter, gate, gate, row, rnd, result)
tmp = "%s.tmp.%d" % (holder, os.getpid())
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(data)
    os.replace(tmp, holder)
finally:
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
'
# The gate's exec: a new session, so a new process group whose id is this pid,
# then the gate itself in the same pid. macOS ships no setsid(1).
capture_helper="$SCRIPT_DIR/lane_process.py"
# The waiter's group wait: returns once the process group argv 1 has no live
# member. A group whose liveness cannot be read is waited on (fail closed).
group_empty_py='
import os, sys, time
pgid = int(sys.argv[1])
while True:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        break
    except (OSError, OverflowError):
        pass
    time.sleep(0.2)
'
key_check() {
  python3 -I -c '
import os, re, stat, sys
record, row, rnd, wt, result, replace = sys.argv[1:7]
key = "%s r%s worktree=%s" % (row, rnd, wt)
pid = None
try:
    fd = os.open(record, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except FileNotFoundError:
    fd = None
except OSError as exc:
    raise SystemExit("roll_queue_key_record_malformed: %s: %s cannot be read as a regular file (%s); inspect it and remove it by hand" % (key, record, exc.strerror))
if fd is not None:
    regular, data = False, b""
    try:
        regular = stat.S_ISREG(os.fstat(fd).st_mode)
        if regular:
            data = os.read(fd, 65537)
    except OSError:
        regular = False
    finally:
        os.close(fd)
    match = None
    if regular and len(data) <= 65536:
        try:
            match = re.fullmatch(r"roll-queue-key/v1\nrow=([^\r\n]*)\nround=([^\r\n]*)\nworktree=([^\r\n]*)\npid=([1-9][0-9]{0,9})\nresult=([^\r\n]*)\n", data.decode("utf-8"))
        except UnicodeDecodeError:
            match = None
    if match is None:
        raise SystemExit("roll_queue_key_record_malformed: %s: %s is not a roll-queue-key/v1 record; inspect it and remove it by hand" % (key, record))
    if match.group(1, 2, 3, 5) != (row, rnd, wt, result):
        raise SystemExit("roll_queue_key_record_mismatch: %s: %s records row=%s round=%s worktree=%s result=%s" % ((key, record) + match.group(1, 2, 3, 5)))
    pid = int(match.group(4))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        pass
    except (OSError, OverflowError) as exc:
        raise SystemExit("roll_queue_key_pid_unreadable: %s: the liveness of pid=%d cannot be read (%s); result=%s" % (key, pid, exc, result))
    else:
        raise SystemExit("roll_queue_key_live: %s: a lane is already waiting or running: pid=%d result=%s" % (key, pid, result))
if os.path.lexists(result):
    raise SystemExit("roll_queue_key_finished: %s: result=%s exists; queue a new round" % (key, result))
if pid is not None:
    if replace != "1":
        raise SystemExit("roll_queue_key_stale: %s: pid=%d is gone and result=%s does not exist; pass --replace-stale to replace it" % (key, pid, result))
    print("stale")
else:
    print("fresh")
' "$key_record" "$id" "$round" "$wt_abs" "$result_abs" "$replace_stale"
}
if [ "$dry_run" -ne 1 ]; then
  key_check > /dev/null || exit 2
  lock_tag=$(python3 -I -c 'import hashlib, os, sys; print(hashlib.sha256(os.fsencode(sys.argv[1])).hexdigest()[:24])' "$wt_abs")
  lock_path="$scratch_abs/locks/worktree-$lock_tag.lock"
  holder_path="$scratch_abs/locks/worktree-$lock_tag.holder"
  lock_unavailable() {
    echo "roll_queue_worktree_lock_unavailable: could not open or lock $lock_path for $wt_abs" >&2
    exit 2
  }
  mkdir -p "$scratch_abs/locks" 2>/dev/null || lock_unavailable
  # fd 9 is the lock. The detached waiter inherits it and closes it before it
  # publishes the done file; the gated lane never gets it.
  { exec 9>>"$lock_path"; } 2>/dev/null || lock_unavailable
  python3 -I -c '
import fcntl, os, re, stat, sys
lock, holder_path, wt = sys.argv[1:4]
def read_holder():
    # None: no record. "malformed": not a roll-queue-holder/v1 record. Else the match.
    try:
        fd = os.open(holder_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        return "malformed"
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return "malformed"
        data = os.read(fd, 65537)
    except OSError:
        return "malformed"
    finally:
        os.close(fd)
    match = None
    if len(data) <= 65536:
        try:
            match = re.fullmatch(r"roll-queue-holder/v1\nwaiter=([1-9][0-9]{0,9})\ngate=(-|[1-9][0-9]{0,9})\npgid=(-|[1-9][0-9]{0,9})\nrow=([^\r\n]*)\nround=([^\r\n]*)\nresult=([^\r\n]*)\n", data.decode("utf-8"))
        except UnicodeDecodeError:
            match = None
    if match is not None and (match.group(2) == "-") != (match.group(3) == "-"):
        match = None
    return match or "malformed"
def liveness(probe, number):
    # "live", "gone", or the error that kept it from being read.
    try:
        probe(number, 0)
    except ProcessLookupError:
        return "gone"
    except (OSError, OverflowError) as exc:
        return exc
    return "live"
def pid_states(match):
    # Each recorded pid, and the process group of the gate, with its liveness now.
    named = [("waiter pid", os.kill, int(match.group(1)))]
    if match.group(2) != "-":
        named.append(("gate pid", os.kill, int(match.group(2))))
        named.append(("gate pgid", os.killpg, int(match.group(3))))
    return [(name, number, liveness(probe, number)) for name, probe, number in named]
def describe(match, states):
    # Only a pid or group that is not gone is named as the holder.
    tail = "row=%s round=%s result=%s" % match.group(4, 5, 6)
    named = ["%s=%d%s" % (name, number, "" if state == "live" else " (liveness unreadable)") for name, number, state in states if state != "gone"]
    if named:
        return "%s %s" % (" ".join(named), tail)
    return "stale record, no recorded pid or process group is alive (%s) %s" % (" ".join("%s=%d" % (name, number) for name, number, _ in states), tail)
def locked(holder):
    raise SystemExit("roll_queue_worktree_locked: %s is held by another lane (lock %s; holder: %s)" % (wt, lock, holder))
try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    match = read_holder()
    if match is None:
        locked("unrecorded")
    if match == "malformed":
        locked("unreadable record %s" % holder_path)
    locked(describe(match, pid_states(match)))
except OSError:
    raise SystemExit("roll_queue_worktree_lock_unavailable: could not open or lock %s for %s" % (lock, wt))
try:
    held, named = os.fstat(9), os.lstat(lock)
except OSError:
    raise SystemExit("roll_queue_worktree_lock_unavailable: could not open or lock %s for %s" % (lock, wt))
if not stat.S_ISREG(named.st_mode) or (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino):
    raise SystemExit("roll_queue_worktree_lock_unavailable: could not open or lock %s for %s" % (lock, wt))
# The lock is free. The worktree is still busy while a pid the holder record
# names is alive or the process group of its gate has a live member: the gate of a
# killed waiter, and the lane it started, run on without the lock.
match = read_holder()
if match == "malformed":
    raise SystemExit("roll_queue_worktree_holder_malformed: %s: %s is not a roll-queue-holder/v1 record; inspect it and remove it by hand" % (wt, holder_path))
if match is not None:
    states = pid_states(match)
    if any(state == "live" for _, _, state in states):
        locked(describe(match, states))
    for name, number, state in states:
        if state not in ("live", "gone"):
            raise SystemExit("roll_queue_worktree_holder_pid_unreadable: %s: the liveness of %s=%d in %s cannot be read (%s)" % (wt, name, number, holder_path, state))
' "$lock_path" "$holder_path" "$wt_abs" || exit 2
  # Under the lock: the pid is read again, so --replace-stale replaces only a
  # record whose pid is still gone.
  key_mode=$(key_check) || exit 2
fi

source "$SCRIPT_DIR/lib/lane-done.sh"
if [ "$dry_run" -ne 1 ]; then
  rm -f "$done_path"
  trap write_done_file EXIT
fi

omp_argv=("${LANE_LAUNCH_AGENT[@]}")
if [ "$dry_run" -eq 1 ]; then
  omp_argv+=("$brief")
else
  if [ ! -f "$HOOK" ]; then
    echo "roll-queue: hook not found: $HOOK" >&2
    exit 2
  fi
  if [ ! -s "$brief" ]; then
    echo "brief missing/empty: $brief" >&2
    exit 2
  fi
  omp_argv+=("$(cat "$brief")")
fi
argv=("${LANE_LAUNCH_WRAPPER[@]}" "${omp_argv[@]}")

argv_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "${omp_argv[@]}")
out="$job_dir/run-r$round"
err="$job_dir/run-r$round.err"
meta="$job_dir/run-r$round.meta"
result="$out.json"
raw="$out.events.jsonl"
substantive="$out.output.md"
prereq_out="$job_dir/prereq-r$round.txt"
tsv="$scratch/spawns.tsv"
parent_session=$(resolve_parent_session)

if [ "$dry_run" -eq 1 ]; then
  printf 'HANDBACK_DIR=%s\n' "$handback_dir"
  printf 'LANE_RESULT_PATH=%s\n' "$result"
  printf 'LANE_RAW_OUTPUT_PATH=%s\n' "$raw"
  printf 'LANE_OUTPUT_PATH=%s\n' "$substantive"
  dry_print python3 "$PREREQ" --harness "$LANE_LAUNCH_HARNESS" --running-argv-json "$argv_json"
  gate_cmd=(bash "$GATE" "$POOL" --cap "$CAP")
  if [ -n "$deadline" ]; then
    gate_cmd+=(--deadline "$deadline")
  fi
  gate_cmd+=(--queued-stderr "$err" --wait --drop-tool-updates -- "${argv[@]}")
  printf 'DRY-RUN %s < /dev/null\n' "$(shell_line "${gate_cmd[@]}")"
  printf 'DRY-RUN append %s\n' "$tsv"
  exit 0
fi

mkdir -p "$handback_dir"
if ! printf '%s' "$LANE_LAUNCH_CONFIG_TEXT" > "$lane_config"; then
  echo "roll_queue_background_config_unwritable" >&2
  exit 2
fi

if [ -n "${ROLL_PREREQ:-}" ]; then
  "$PREREQ" --harness "$LANE_LAUNCH_HARNESS" --running-argv-json "$argv_json" | tee "$prereq_out"
else
  python3 "$PREREQ" --harness "$LANE_LAUNCH_HARNESS" --running-argv-json "$argv_json" | tee "$prereq_out"
fi
rc="${PIPESTATUS[0]}"
if [ "$rc" -ne 0 ]; then
  echo "refuse: prereq exit $rc" >&2
  exit "$rc"
fi
queue_log="$job_dir/queue-r$round.log"
nohup "$SCRIPT_DIR/lib/detach-session.sh" bash -c '
set -uo pipefail
GATE=$1; POOL=$2; CAP=$3; KEY_MODE=$4; OUT=$5; ERR=$6; META=$7
ID=$8; ROUND=$9; MODEL=${10}; QLOG=${11}; RESULT_HELPER=${12}; HANDBACK=${13}
done_path=${14}; LABEL=${15}; PARENT=${16}; SPAWN_LEDGER=${17}; SCRATCH=${18}; SCRIPT_DIR=${19}; WT=${20}
DEADLINE=${21}; KEY_RECORD=${22}; KEY_NAMES_PID_PY=${23}; HOLDER=${24}; HOLDER_WRITE_PY=${25}; RESULT_ABS=${26}
CAPTURE=${27}; GROUP_EMPTY_PY=${28}; EVIDENCE_ONLY=${29}
DIFF_MAIN=${30}; GIT_COMMON=${31}; ROUND_KIND=${32}
shift 32
source "$SCRIPT_DIR/lib/lane-done.sh"
source "$SCRIPT_DIR/lib/claimed-commit-check.sh"
# When the lane ends the holder record is removed and the worktree lock (fd 9)
# released, in that order, before the done file is published: a follower that
# waits on the done file finds the worktree free and no holder recorded. The
# record is removed while the lock is still held, so it belongs to this lane.
# A waiter that ends while its gate or the process group of the gate still runs
# (a signal runs this trap at once) keeps the record: the gate pid and group in
# it keep the worktree busy.
gate_running=0
lane_exit() {
  local rc=$?
  if [ "$gate_running" -eq 0 ]; then
    rm -f -- "$HOLDER" 2>/dev/null || :
  fi
  exec 9>&-
  ( exit "$rc" )
  write_done_file
}
trap lane_exit EXIT
# The launcher records this pid once the waiter has started. A waiter that no
# record names never starts the lane. The poll never blocks: a FIFO, a symlink
# or anything but a regular file at the record path reads as absent.
key_wait=0
until [ "$(python3 -I -c "$KEY_NAMES_PID_PY" "$KEY_RECORD" "$$" 2>/dev/null)" = named ]; do
  if [ "$key_wait" -ge 100 ]; then
    echo "roll_queue_key_record_absent: $KEY_RECORD does not name pid=$$; the lane was not started" >> "$QLOG"
    exit 2
  fi
  sleep 0.1
  key_wait=$((key_wait + 1))
done
RESULT="$OUT.json"
RAW="$OUT.events.jsonl"
OUTPUT="$OUT.output.md"
ts=$(date -u +%FT%TZ)
echo "started=$ts" > "$META"
before_head=$(git -C "$WT" rev-parse HEAD 2>/dev/null || true)
if [[ "$ROUND" =~ ^0*([2-9]|[1-9][0-9]+)$ ]]; then
  if ! python3 -I "$SCRIPT_DIR/lane_result.py" --publish-round "$SCRATCH/dispatch/${ID}-r${ROUND}.head" --head "$before_head" --scratch "$SCRATCH" --roots "$WT" "$GIT_COMMON" "$HANDBACK" --round-kind "$ROUND_KIND" --diff-main "$DIFF_MAIN" --prefix roll_queue >> "$QLOG" 2>&1; then
    exit 2
  fi
fi
deadline_flag=()
if [ -n "$DEADLINE" ]; then
  deadline_flag=(--deadline "$DEADLINE")
fi
# The gated lane never inherits the worktree lock (fd 9), so a process it
# leaves behind can neither keep nor release it. The gate starts in its own
# process group (setsid), so the group id is the gate pid. Its pid and group
# go in the holder record, beside the waiter pid, before it starts, so the
# worktree stays busy while it runs even if this waiter is killed. A gate pid
# that cannot be recorded starts no lane.
# pool-gate.sh --wait runs the lane as a background child, so a signal to the
# gate pid alone ends the gate and leaves the lane running. The waiter therefore
# holds the lock and the record until the process group of the gate is empty,
# not only until the gate pid exits. pool-gate.sh runs the lane under GNU
# timeout, which makes its own process group; the group of the gate then
# stays non-empty through the filter and diagnostic relay, which read the
# stdout and stderr of the lane until the lane closes them.
gate_running=1
(
  if ! python3 -I -c "$HOLDER_WRITE_PY" "$HOLDER" "$$" parent "$ID" "$ROUND" "$RESULT_ABS" 2>/dev/null; then
    echo "roll_queue_worktree_holder_unwritable: could not record the gate pid in $HOLDER; the lane was not started" >> "$QLOG"
    exit 2
  fi
  exec python3 -I -B "$CAPTURE" queue "$OUT" "$KEY_MODE" bash "$GATE" "$POOL" --cap "$CAP" ${deadline_flag[@]+"${deadline_flag[@]}"} --queued-stderr "$ERR" --wait --drop-tool-updates -- "$@" 9>&-
) >> "$META" 2>> "$QLOG" &
gate_pid=$!
rc=0
wait "$gate_pid" || rc=$?
until python3 -I -c "$GROUP_EMPTY_PY" "$gate_pid" 9>&- 2>/dev/null; do
  sleep 1
done
gate_running=0
# The exec helper reports only the ordinal and identities before redirecting
# the gate descriptors. Never infer successful capture from a gate exit.
capture=$(sed -n "2p" "$META")
if [ -z "$capture" ] || ! python3 -I -B "$CAPTURE" verify "$OUT" "queue:$capture" 2>> "$QLOG"; then
  echo "lane_capture_failed: inspect $RAW, $ERR and $OUT.qN" >> "$QLOG"
  exit 2
fi
attempt=${capture%% *}
after_head=$(git -C "$WT" rev-parse HEAD 2>/dev/null || true)
if [ "$rc" -eq 0 ] && ! grep -q -E "cap [0-9]+ reached" "$ERR" 2>/dev/null; then
  result_rc=0
  result_token=$(
    python3 -I -B "$CAPTURE" publish "$RESULT_HELPER" "queue:$capture" \
      --raw "$RAW" \
      --result "$RESULT" \
      --output "$OUTPUT" \
      --requested-model "$MODEL" \
      --exit-status "$rc" \
      --handback "$HANDBACK" 2>> "$QLOG"
  ) || result_rc=$?
  if [ "$result_rc" -ne 0 ]; then
    echo "finished=$(date -u +%FT%TZ) exit=$result_rc lane_exit=$rc result=$result_token" >> "$META"
    echo "abort attempt=$attempt exit=$result_rc $(date -u +%FT%TZ)" >> "$QLOG"
    printf "%s\n" "$result_token" >&2
    exit "$result_rc"
  fi
  claim_rc=0
  claim_args=()
  if [ "$EVIDENCE_ONLY" = 1 ]; then
    claim_args=(--evidence-only)
  fi
  check_claimed_commit_vs_head "$WT" "$HANDBACK" "$before_head" "$after_head" "roll-queue" ${claim_args[@]+"${claim_args[@]}"} || claim_rc=$?
  if [ "$claim_rc" -ne 0 ]; then
    echo "finished=$(date -u +%FT%TZ) exit=$claim_rc lane_exit=$rc" >> "$META"
    echo "abort attempt=$attempt exit=$claim_rc $(date -u +%FT%TZ)" >> "$QLOG"
    exit "$claim_rc"
  fi
  echo "finished=$(date -u +%FT%TZ) exit=0 lane_exit=$rc" >> "$META"
  spawn_line=$(printf "%s\tbuild:%s r%s\t%s\t%s\t%s/run-r%s.json\tparent=%s" \
    "$ts" "$ID" "$ROUND" "$MODEL" "$LABEL" "$ID" "$ROUND" "$PARENT")
  CLAUDE_SESSION_ID= CLAUDE_CODE_SESSION_ID= python3 -I "$SPAWN_LEDGER" --scratch "$SCRATCH" --spawn-line "$spawn_line" || exit $?
  echo "admitted $(date -u +%FT%TZ) attempt=$attempt" >> "$QLOG"
  exit 0
fi
if [ "$rc" -eq 0 ]; then
  rc=1
fi
echo "finished=$(date -u +%FT%TZ) exit=$rc" >> "$META"
if [ "$rc" -eq 75 ]; then
  echo "gave up after pool-gate'\''s --wait-max attempt=$attempt" >> "$QLOG"
  exit 75
fi
echo "abort attempt=$attempt exit=$rc $(date -u +%FT%TZ)" >> "$QLOG"
if [ -s "$ERR" ]; then
  echo "roll-queue: pool-gate exit $rc" >&2
  sed -n -e "1,20p" "$ERR" >&2
else
  echo "roll-queue: pool-gate exit $rc (empty stderr)" >&2
fi
exit "$rc"
' _ "$GATE" "$POOL" "$CAP" "$key_mode" "$out" "$err" "$meta" "$id" "$round" "$MODEL" "$queue_log" "$RESULT_HELPER" "$handback_dir" "$done_path" "$LANE_LAUNCH_LABEL" "$parent_session" "$SPAWN_LEDGER" "$scratch" "$SCRIPT_DIR" "$wt_abs" "$deadline" "$key_record" "$key_names_pid_py" "$holder_path" "$holder_write_py" "$result_abs" "$capture_helper" "$group_empty_py" "$evidence_only" "$diff_main" "$git_common_abs" "$round_kind" "${argv[@]}" \
  < /dev/null > /dev/null 2>&1 &
lane_pid=$!
# The holder record names the waiter before the key record does, so the
# waiter's rewrite with the gate's pid (made once it sees the key record) always
# comes last. Best effort here: the waiter's rewrite fails closed.
python3 -I -c "$holder_write_py" "$holder_path" "$lane_pid" - "$id" "$round" "$result_abs" 2>/dev/null || :
# Fresh: created exclusively. Stale: replaced, after the re-read under the lock.
if ! python3 -I -c '
import os, sys
record, mode, row, rnd, wt, pid, result = sys.argv[1:8]
if mode not in ("fresh", "stale") or any(ch in value for value in (row, rnd, wt, result) for ch in "\r\n"):
    raise SystemExit("roll_queue_key_record_unwritable: a key field holds a line break, or the mode is not fresh or stale")
data = "roll-queue-key/v1\nrow=%s\nround=%s\nworktree=%s\npid=%s\nresult=%s\n" % (row, rnd, wt, pid, result)
tmp = "%s.tmp.%d" % (record, os.getpid())
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(data)
    if mode == "fresh":
        os.link(tmp, record)
    else:
        os.replace(tmp, record)
finally:
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
' "$key_record" "$key_mode" "$id" "$round" "$wt_abs" "$lane_pid" "$result_abs" 2>/dev/null; then
  # The waiter owns the done file from here: it finds no record naming it,
  # exits 2 and publishes that.
  trap - EXIT
  echo "roll_queue_key_record_unwritable: could not record pid=$lane_pid in $key_record; the waiter exits 2 without starting the lane" >&2
  exit 2
fi
trap - EXIT
echo "QUEUED $id r$round"
exit 0
