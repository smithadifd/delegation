#!/usr/bin/env bash
# scripts/lane-launch.sh — launch one confined omp -p lane, then append a spawn row.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOLKIT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
LEDGER="$TOOLKIT_ROOT/scripts/lanes/spawn_ledger.py"
# RESULT_HELPER is the lane-result/v1 builder. Tests inject a stub here, so
# keep the variable form exactly as a test seam.
RESULT_HELPER="${RESULT_HELPER:-"$TOOLKIT_ROOT/scripts/lane_result.py"}"
ROOTS_HELPER="$TOOLKIT_ROOT/scripts/lane_roots.py"
HOOK="${ROLL_HOOK:-}"
source "$SCRIPT_DIR/model-selection.sh"
# The launch operation's reader, found from this script's own location. The
# identity facade is the one door to the second-family engine.
source "$SCRIPT_DIR/lib/lane-launch-op.sh"
ENGINE_FACADE="$SCRIPT_DIR/lane_engine_identity.py"

usage() {
  cat <<'EOF'
usage: lane-launch.sh [--dry-run] --scratch DIR --kind build|review|blind --id ROW --round N <worktree> <model> <thinking> <brief> <result.json>
       lane-launch.sh [--dry-run] --scratch DIR --kind build|review|blind --id ROW --round N --work-kind KIND [--pool-config FILE] <worktree> [<model>] <thinking> <brief> <result.json>
       (either form also takes [--parent-session UUID]; --kind build requires
       --return-check FILE and also takes [--base OID]; review and blind lanes
       cannot write <worktree> or its git common dir)

<thinking> is exactly one of off minimal low medium high xhigh max auto;
any other word is refused (lane_launch_thinking_invalid, exit 2).

--return-check FILE declares the caller's Python return check, exactly once
and only for --kind build. A relative FILE is relative to the caller's cwd.
Before any state write (also under --dry-run), the launcher resolves FILE once
and requires a readable regular file with exactly one hard link, outside the
build's writable roots: the worktree, git common dir, hand-back directory and
engine home. Refusals, exit 2:
  lane_launch_return_check_undeclared  build without --return-check
  lane_launch_return_check_absent      empty, missing, unreadable or non-file
  lane_launch_return_check_unconfined  multiple hard links or inside a writable root
  lane_launch_return_check_not_build   --return-check on review or blind
A live build runs python3 -I FILE after the spawn row; dry runs never run it.

--parent-session names the calling seat's own session; the spawns.tsv row ends
with parent=<uuid>. Default: CLAUDE_SESSION_ID, then CLAUDE_CODE_SESSION_ID,
else parent=unknown. A malformed flag is refused; malformed variables are
skipped. The lane runs with --no-session, so it leaves no
transcript and the row carries no child= field.

--work-kind resolves the model from the pool configuration's fit table (the
shipped defaults, with FILE merged over them when given): the first eligible
model for KIND that a lane can drive. With --work-kind, omit <model>
(four positionals) to use the resolved model, or pass it (five positionals)
to pin it; either way the receipt prints LANE_MODEL= and LANE_MODEL_REASON=
(caller-pinned when the model was passed). A pool configuration that does not
load or validate, an undeclared work kind, or no drivable eligible model
refuses by name; nothing falls back to a model. A pinned model is then checked
against the model registry with the qualification the automatic pick uses,
after the forbidden-model and retired-pool refusals and before any write (--dry-run
included). Refusals, exit 2:
  lane_launch_work_kind_unqualified    the registry does not qualify the pin
                                       for KIND (untested, failed, no entry,
                                       or report-only on a gating kind)
  lane_launch_pinned_model_unrecorded  the registry holds no record of the pin
  lane_launch_pool_config_invalid      the registry cannot be read
Without --work-kind a pinned model is not checked.

Launch one confined lane against <worktree>, write a lane-result/v1
envelope to <result.json>, preserve the raw lane events beside it, and append one
spawns.tsv row after the lane exits. Scratch dir: --scratch or ROLL_SCRATCH.

The wrapper, the agent's argv, the lane's config text and the spawn-row label
are the answer of the engine's launch operation, read through
scripts/lane_engine_identity.py; this script builds none of them. With no
engine declared, or one that does not verify, every launch refuses by name
before any write, a --dry-run included, and nothing falls back to a built-in
argv. A review or blind lane asks again once its start directory exists and
before each capacity retry; a later answer may differ from the first only in
the --cwd value. Refusals, exit 2 unless noted:
  lane_launch_codex_missing                the answer requires a runtime that is
                                           not on PATH, or requires nothing (69)
  lane_launch_review_guard_missing         review or blind with no guard hook
                                           file, or an answer whose argv has no
                                           hook token
  lane_launch_response_filesystem_mismatch the wrapper's filesystem value is not
                                           the roots this script computed
  lane_launch_response_changed             a later answer differs beyond --cwd
  lane_launch_engine_roots_invalid         the engine named other than exactly
                                           one home root
  lane_launch_blind_engine_rejects_no_tools_with_hook
      The engine rejects --no-tools with --hook or support is unknown.
      A live blind launch refuses before the probe. A dry run reports the
      same diagnostic but still prints the guarded argv for inspection.

Every launch, --dry-run included, prints one LANE_PICK= line: the model and
whether it was resolved from the work kind or caller-pinned, the job, the quota
reading of the model's pool and the pool guidance in force (LEDGER_DB names the
ledger). A live launch also appends the same facts as one JSON record to
<scratch>/lane-picks.jsonl, which the caller checks for picks
made against guidance, after noting the launch in <scratch>/lane-launches.tsv so
that a launch whose record could not be written is still visible to that check.
If that launch note cannot be written the launch is refused
(lane_launch_receipt_unwritable, exit 2) before the lane starts. The line and
the pick record never block or change the pick; an unreadable meter or ledger
prints UNAVAILABLE.

Before the lane starts, the worktree root is registered once in
<scratch>/lane-roots.tsv (format: scripts/lane_roots.py). A later launch into
the same path adds no row; --dry-run writes nothing.

A --kind review or --kind blind lane cannot write the worktree or its git
common dir, so the lane can never move a ref or the HEAD a row's gate base is
read from. Its sandbox runs from the hand-back dir (the wrapper's working-directory option), so the
worktree is not a writable root and stays read-only; the profile lists the git
common dir, <scratch>/receipts and <scratch>/neutral read-only. The agent starts
(--cwd) in a fresh directory made with mktemp inside the hand-back dir
immediately before each launch attempt, never in the worktree, and runs with
--no-rules, so no instruction, rules or settings file of the reviewed tree is
discovered; each attempt prints LANE_CWD=<dir>. The launch is refused
(lane_launch_handback_unsafe, exit 2) when the hand-back dir or that new
directory is a symlink, or the new directory is not empty. A launch refused
after its start directory passed those checks and before the lane starts
removes that empty directory again (rmdir only). A dry run makes no
directory and prints <hand-back dir>/cwd-XXXXXXXX. A live launch makes
the hand-back dir just before the launch-time probe, which runs from the same
dir and also tries to touch a file in the worktree and the git common dir; a
touch that succeeds, or a probe that reports no result for one, refuses the
launch (lane_launch_unconfined, exit 2, published to the done file) with a
remove: line per file. A refused or failed probe removes the hand-back dir
again (rmdir) when this launch made it; a non-empty one stays, and stderr
names it (lane_launch_handback_dir_kept). The row's base record below is a
build-lane concern: a review or blind launch never reads or writes it.

A live --kind build launch fixes the gate's base before the lane starts and
passes it to the builder return check as --base. The base is the row's record
<scratch>/dispatch/ROW.base (one line: a full 40-hex commit id, then a
newline; shared with the caller's dispatch record), or
--base OID, a full 40-hex commit id from the caller, which must equal the
record when both exist. Only a row's first build launch (--round 1) with
neither resolves it from a ref: the merge base of HEAD and
refs/remotes/origin/main. The base must name a commit that is an ancestor of
the worktree's HEAD. A launch that did not read the record writes it, outside
every writable root, before the lane starts, so no later launch of the row
reads a ref. Every lane profile keeps <scratch>/dispatch read-only. Refused
before the lane starts, exit 2:
  lane_launch_base_invalid             --base is not a full 40-hex id
  lane_launch_base_not_build           --base on a review or blind launch
  lane_launch_base_record_missing      a later round with no record and no --base
  lane_launch_base_record_malformed    the record is not a regular file holding
                                       exactly one 40-hex id and a newline
  lane_launch_base_conflict            --base differs from the record
  lane_launch_base_unresolved          the first launch's merge base does not
                                       resolve; no other ref is read instead
  lane_launch_base_not_a_commit        the base names no commit
  lane_launch_base_not_ancestor        the base is not an ancestor of HEAD
  lane_launch_base_record_unconfined   the record would land inside the
                                       worktree, git common dir or hand-back dir
  lane_launch_base_record_unwritable   the record could not be created

Live build rounds >=2 publish dispatch/ROW-rN.head before lane entry. Grammar:
SHA LF, optionally "ROUND KIND: evidence-only" LF, then optionally "DIFF MAIN: "
SHA LF. Fields occur at most once in that order; SHA is 40 lowercase hex.
--round-kind code|evidence-only and --diff-main SHA are given at most once;
evidence-only and main elections require build fix round >=2. Main is a trusted
independent prelaunch observation, never inferred from prose, refs or parents.
The final brief must agree with an explicit kind; exact raw marker duplicates
are idempotent, near misses never elect. Old SHA-only records stay conservative.
The shared publisher serializes both routes, exclusively publishes a strict
snapshot for evidence fixes, then .head last. A complete pair is reused
unchanged; incomplete/conflicting pairs require a new round. Failures exit 2
before lane entry: lane_launch_round_head_invalid, malformed, conflict,
unwritable, unconfined, snapshot_incomplete or snapshot_invalid (same prefix).
No review/blind, dry-run or round-1 launch writes a head record.

Use LANE_RESULT_PATH, not the requested name: when evidence already exists,
the launch selects the first free .rerun-N sibling. --exact-result refuses
instead. Only a superseded capacity attempt moves to .events.attempt-1.jsonl.

For a live launch, the result path's parent directory is created before
done-file handling is armed. Shell-command auto-backgrounding and the tools'
async parameter are both disabled for the lane with a per-run config overlay;
a background event still fails closed.
Early validation failures before done-file handling is armed write no done file.
The done file is named ROW-KIND-rN.done, so a build lane and a review lane at
the same row and round do not overwrite each other. Every dispatch prints
LANE_WAIT_COMMAND=, the exact wait-lane command (with --scratch, --result and a
--deadline; LANE_WAIT_DEADLINE seconds, default 3600) that waits on this lane.
Callers must bound wait-lane with its deadline.

Exit codes:
  0       lane completed with a valid terminal result
  1-...   lane's own failure code from the confined lane process
  2       usage, confinement, or spawn-ledger failure
  69      required runtime missing or undeclared
  79      builder return check found tracked scratch or the checker could not run
  80      successful lane returned no substantive output
  81      successful lane returned malformed lane event JSON
  82      successful lane returned waiting-only output
  83      successful lane returned no terminal turn and no hand-back written since launch
  84      successful lane had no served-model attribution
  85      successful lane result could not be read or written
  86      lane backgrounded a command instead of returning its result
  87      build hand-back claims a commit but worktree HEAD did not move

Result refusals apply to both build and review lanes. For --kind build the
builder return check runs first: a lane that also leaves tracked scratch exits
79. A build lane whose hand-back names a commit while HEAD is unchanged
exits 87, unless the brief carries the exact line
'ROUND KIND: evidence-only', in which case the no-commit round is accepted.
For --kind review and --kind blind the builder return check is skipped: review and blind lanes cannot
write the worktree or its git common dir, so they do not commit.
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

scratch="${ROLL_SCRATCH:-}"
dry_run=0
exact_result=0
kind=""
id=""
round=""
work_kind=""
pool_config=""
parent_session_arg=""
base_arg=""
base_given=0
round_kind_arg="" diff_main="" round_kind_given=0 diff_main_given=0
return_check_given=0
return_check_arg=""
CHECKER=""
pos=()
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
    --exact-result)
      exact_result=1
      shift
      ;;
    --scratch)
      if [ $# -lt 2 ]; then
        echo "lane-launch: --scratch needs a value" >&2
        exit 2
      fi
      scratch="$2"
      shift 2
      ;;
    --kind)
      if [ $# -lt 2 ]; then
        echo "lane-launch: --kind needs a value" >&2
        exit 2
      fi
      kind="$2"
      shift 2
      ;;
    --id)
      if [ $# -lt 2 ]; then
        echo "lane-launch: --id needs a value" >&2
        exit 2
      fi
      id="$2"
      shift 2
      ;;
    --round)
      if [ $# -lt 2 ]; then
        echo "lane-launch: --round needs a value" >&2
        exit 2
      fi
      round="$2"
      shift 2
      ;;
    --work-kind)
      if [ $# -lt 2 ]; then
        echo "lane-launch: --work-kind needs a value" >&2
        exit 2
      fi
      work_kind="$2"
      shift 2
      ;;
    --parent-session)
      if [ $# -lt 2 ]; then
        echo "lane-launch: --parent-session needs a value" >&2
        exit 2
      fi
      parent_session_arg="$2"
      if [ -n "$parent_session_arg" ] && ! [[ "$parent_session_arg" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
        echo "lane-launch: --parent-session is not a session id: $parent_session_arg" >&2
        exit 2
      fi
      shift 2
      ;;
    --pool-config)
      if [ $# -lt 2 ]; then
        echo "lane-launch: --pool-config needs a value" >&2
        exit 2
      fi
      pool_config="$2"
      shift 2
      ;;
    --return-check)
      if [ "$return_check_given" -eq 1 ]; then
        echo "lane-launch: --return-check given more than once" >&2
        exit 2
      fi
      if [ $# -lt 2 ] || [[ "$2" = --* ]]; then
        echo "lane-launch: --return-check needs a value" >&2
        exit 2
      fi
      return_check_given=1
      if [ -n "$2" ]; then
        return_check_arg=$(python3 -I -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$2")
      fi
      shift 2
      ;;
    --round-kind|--diff-main)
      option="$1"
      if [ $# -lt 2 ] || [ -z "$2" ]; then
        echo "lane-launch: $option needs a value" >&2
        exit 2
      fi
      if [ "$option" = --round-kind ]; then
        if [ "$round_kind_given" -eq 1 ]; then echo "lane-launch: repeated --round-kind" >&2; exit 2; fi
        round_kind_given=1; round_kind_arg="$2"
      else
        if [ "$diff_main_given" -eq 1 ]; then echo "lane-launch: repeated --diff-main" >&2; exit 2; fi
        diff_main_given=1; diff_main="$2"
      fi
      shift 2
      ;;
    --base)
      if [ $# -lt 2 ]; then
        echo "lane-launch: --base needs a value" >&2
        exit 2
      fi
      base_arg="$2"
      base_given=1
      shift 2
      ;;
    --)
      shift
      pos+=("$@")
      break
      ;;
    -*)
      echo "lane-launch: unrecognized argument: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      pos+=("$1")
      shift
      ;;
  esac
done

if [ -z "$scratch" ]; then
  echo "lane-launch: scratch required (--scratch or ROLL_SCRATCH)" >&2
  exit 2
fi
case "$kind" in
  build|review|blind) ;;
  *)
    echo "lane-launch: --kind must be build or review or blind" >&2
    usage >&2
    exit 2
    ;;
esac
if [ -z "$id" ] || [ -z "$round" ]; then
  echo "lane-launch: --id and --round are required" >&2
  usage >&2
  exit 2
fi
if [ "$round_kind_given" -eq 1 ] && [ "$round_kind_arg" != code ] && [ "$round_kind_arg" != evidence-only ]; then
  echo "lane-launch: --round-kind must be code or evidence-only" >&2
  exit 2
fi
if [ "$diff_main_given" -eq 1 ] && ! [[ "$diff_main" =~ ^[0-9a-f]{40}$ ]]; then
  echo "lane-launch: --diff-main must be a full lowercase commit id" >&2
  exit 2
fi
if [ "$diff_main_given" -eq 1 ] || [ "$round_kind_arg" = evidence-only ]; then
  if [ "$kind" != build ] || ! [[ "$round" =~ ^0*([2-9]|[1-9][0-9]+)$ ]]; then
    echo "lane-launch: evidence-only and --diff-main require a numeric build fix round >=2" >&2
    exit 2
  fi
fi
if [ -z "$work_kind" ] && [ -n "$pool_config" ]; then
  echo "lane_launch_pool_config_without_work_kind" >&2
  exit 2
fi
if [ "$base_given" -eq 1 ]; then
  if [ "$kind" != build ]; then
    echo "lane_launch_base_not_build: --base is only for --kind build" >&2
    exit 2
  fi
  if ! [[ "$base_arg" =~ ^[0-9a-f]{40}$ ]]; then
    echo "lane_launch_base_invalid: --base must be a full 40-hex commit id, not $base_arg" >&2
    exit 2
  fi
fi
if [ -n "$work_kind" ] && [ "${#pos[@]}" -eq 4 ]; then
  # The no-model form, accepted only with --work-kind: an empty model slot is
  # inserted and resolved below. Five positionals keep their exact meaning.
  pos=("${pos[0]}" "" "${pos[1]}" "${pos[2]}" "${pos[3]}")
fi
if [ "${#pos[@]}" -ne 5 ]; then
  usage >&2
  exit 2
fi

wt="${pos[0]}"
model="${pos[1]}"
thinking="${pos[2]}"
brief="${pos[3]}"
out="${pos[4]}"
case "$out" in
  /*) ;;
  *)
    echo "lane_launch_result_path_relative" >&2
    exit 2
    ;;
esac
case "$thinking" in
  off|minimal|low|medium|high|xhigh|max|auto) ;;
  *)
    echo "lane_launch_thinking_invalid: $thinking (one of: off minimal low medium high xhigh max auto)" >&2
    exit 2
    ;;
esac
model_reason=""
if [ -n "$work_kind" ]; then
  # The eligible order is pool_config.py's; the helper only picks the first
  # entry an OMP lane can drive. An explicit model still wins.
  resolver_args=(--work-kind "$work_kind" --engine-harness)
  [ -z "$pool_config" ] || resolver_args+=(--config "$pool_config")
  resolver_rc=0
  resolver_out=$(python3 -I "$SCRIPT_DIR/work_kind_model.py" "${resolver_args[@]}") || resolver_rc=$?
  case "$resolver_rc" in
    0) resolver_token="" ;;
    3) resolver_token=lane_launch_pool_config_invalid ;;
    4) resolver_token=lane_launch_work_kind_undeclared ;;
    5) resolver_token=lane_launch_work_kind_no_drivable_model ;;
    7) resolver_token=lane_launch_work_kind_unqualified ;;
    *) resolver_token=lane_launch_work_kind_unresolved ;;
  esac
  resolved_model=""
  resolved_reason=""
  if [ -z "$resolver_token" ]; then
    # Success is exactly one `model<TAB>reason` line; anything else is
    # malformed resolver output and refuses rather than being partly read.
    case "$resolver_out" in
      *$'\n'*)
        echo "lane-launch: malformed work-kind resolver output: expected exactly one line" >&2
        resolver_token=lane_launch_work_kind_unresolved ;;
    esac
  fi
  if [ -z "$resolver_token" ]; then
    resolved_model="${resolver_out%%$'\t'*}"
    resolved_reason="${resolver_out#*$'\t'}"
    if [ "$resolved_model" = "$resolver_out" ] || [ -z "$resolved_model" ] \
      || [ -z "$resolved_reason" ] || [[ "$resolved_reason" == *$'\t'* ]]; then
      echo "lane-launch: malformed work-kind resolver output: expected one model<TAB>reason line" >&2
      resolver_token=lane_launch_work_kind_unresolved
    fi
  fi
  if [ -n "$resolver_token" ]; then
    echo "$resolver_token" >&2
    exit 2
  fi
  if [ -n "$model" ]; then
    model_reason="caller-pinned"
  else
    model="$resolved_model"
    model_reason="$resolved_reason"
  fi
fi
model_selection_check "$model" || exit 2
native_provider_route_check "$model" || exit 2
if [ -n "$work_kind" ] && [ "$model_reason" = caller-pinned ]; then
  # A pinned model wins over the resolved one only when the registry lets it do
  # the work kind (work_kind_model.py --check-model: the automatic pick's own
  # qualification filter). It runs after the two dispatch refusals above, so
  # each keeps its own token. Exit 8 (no record of the pin) is read only here.
  pin_rc=0
  pin_out=$(python3 -I "$SCRIPT_DIR/work_kind_model.py" "${resolver_args[@]}" \
    --check-model "$model") || pin_rc=$?
  case "$pin_rc" in
    0) pin_token="" ;;
    3) pin_token=lane_launch_pool_config_invalid ;;
    4) pin_token=lane_launch_work_kind_undeclared ;;
    7) pin_token=lane_launch_work_kind_unqualified ;;
    8) pin_token=lane_launch_pinned_model_unrecorded ;;
    *) pin_token=lane_launch_work_kind_unresolved ;;
  esac
  if [ -z "$pin_token" ] && [ -n "$pin_out" ]; then
    # A passing check prints nothing; any output is malformed and refuses.
    echo "lane-launch: malformed pinned-model check output: expected none" >&2
    pin_token=lane_launch_work_kind_unresolved
  fi
  if [ -n "$pin_token" ]; then
    echo "$pin_token" >&2
    exit 2
  fi
fi
done_path="$(dirname "$out")/${id}-${kind}-r${round}.done"
wait_deadline="${LANE_WAIT_DEADLINE:-3600}"
if ! python3 -I -c '
import math, sys
value = float(sys.argv[1])
raise SystemExit(0 if math.isfinite(value) and value > 0 else 1)
' "$wait_deadline" 2>/dev/null; then
  echo "lane-launch: LANE_WAIT_DEADLINE must be a positive number of seconds" >&2
  exit 2
fi

write_done_file() {
  local rc=$?
  local done_tmp
  trap - EXIT
  if [ -n "${config_identity:-}" ]; then
    python3 -I -B "$capture_helper" cleanup-config "$lane_config" "$reservation" \
      "$result_stem" "$config_identity" || rc=2
  fi
  done_tmp=$(mktemp "${done_path}.tmp.XXXXXX" 2>/dev/null) || exit "$rc"
  # A refused structured result adds its named token on a second line so a
  # waiter sees the reason, not only a bare exit code.
  if {
    printf '%s\n' "$rc"
    if [ "${result_rc:-0}" -ne 0 ]; then
      printf '%s\n' "${result_token:-lane_return_unverifiable}"
    fi
  } > "$done_tmp" 2>/dev/null; then
    if ! mv -f "$done_tmp" "$done_path" 2>/dev/null; then
      rm -f "$done_tmp" || :
    fi
  else
    rm -f "$done_tmp" || :
  fi
  exit "$rc"
}

print_wait_command() {
  printf 'LANE_WAIT_COMMAND=%s\n' "$(shell_line "$SCRIPT_DIR/wait-lane" \
    --scratch "$scratch_abs" --result "${id}:${kind}:r${round}=${out}" \
    --deadline "$wait_deadline" "${id}:${kind}:r${round}")"
}

wt_abs=$(cd "$wt" 2>/dev/null && pwd -P) || {
  echo "lane_launch_worktree_unresolved" >&2
  exit 2
}
case "$wt_abs" in
  /tmp|/tmp/*|/private/tmp|/private/tmp/*)
    echo "lane_launch_worktree_tmp_unconfined" >&2
    exit 2
    ;;
esac
git_common=$(git -C "$wt_abs" rev-parse --git-common-dir 2>/dev/null) || {
  echo "lane_launch_git_common_dir_unresolved" >&2
  exit 2
}
case "$git_common" in
  /*) git_common_abs=$(cd "$git_common" 2>/dev/null && pwd -P) ;;
  *) git_common_abs=$(cd "$wt_abs/$git_common" 2>/dev/null && pwd -P) ;;
esac || {
  echo "lane_launch_git_common_dir_unresolved" >&2
  exit 2
}
# A build lane writes its own git dir (see the lane_filesystem comment below).
# A review or blind lane lists only the common dir, read-only, so it reads no
# git dir here.
git_dir_entries=()
if [ "$kind" = build ]; then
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
    echo "lane_launch_git_dir_unresolved: git rev-parse --git-dir names no directory for $wt_abs" >&2
    exit 2
  fi
  git_dir_entries=()
  if [ "$git_dir_abs" = "$git_common_abs" ]; then
    :
  elif [ "${git_dir_abs%/*}" = "$git_common_abs/worktrees" ]; then
    git_dir_entries=("$git_common_abs/worktrees" read "$git_dir_abs" write)
  else
    echo "lane_launch_git_dir_unconfined: $git_dir_abs is neither the git common dir $git_common_abs nor a directory directly under $git_common_abs/worktrees" >&2
    exit 2
  fi
fi

if [ -d "$scratch" ]; then
  scratch_abs=$(cd "$scratch" && pwd -P)
else
  scratch_abs=$(python3 -I -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$scratch")
fi
handback_dir="$scratch_abs/handback/${id}-r${round}"
# The OMP home root is the engine's X roots answer, never a path built here from
# HOME: a HOME the facade cannot represent refuses with the facade's own named
# refusal and nothing falls back to a local value.
engine_roots_json=$(python3 -I "$ENGINE_FACADE" engine X roots --request-json '{}' </dev/null) || exit 2
omp_root=$(python3 -I -c '
import json, sys
roots = json.loads(sys.argv[1])["roots"]
if len(roots) != 1:
    raise SystemExit(1)
sys.stdout.write(roots[0])
' "$engine_roots_json") || {
  echo "lane_launch_engine_roots_invalid" >&2
  exit 2
}
# Name the config for the runtime root, as the queued launcher does.
runtime_name="${omp_root##*/}"
# Inline profile (codex-cli >= 0.153): :workspace plus git-common-dir, the OMP home root,
# and the per-lane hand-back root. :workspace makes the cwd's own git dir
# read-only and that wins over the common-dir write, so a build lane in a
# linked worktree also gets <common>/worktrees read-only and its own git dir
# writable; a main checkout gets neither. Keys are TOML basic strings via JSON
# string escaping (a literal double quote in a path still fails closed).
# No lane may write a row's dispatch record, <scratch>/dispatch: it holds the
# gate's base. :workspace also makes the temp roots writable, and a scratch can
# sit under one, so every kind carves it out read-only.
roots_args=("$git_common_abs" write ${git_dir_entries[@]+"${git_dir_entries[@]}"} "$omp_root" write "$handback_dir" write "$scratch_abs/dispatch" read)
sandbox_cwd="$wt_abs"
if [ "$kind" = "review" ] || [ "$kind" = "blind" ]; then
  # A review or blind lane writes only the hand-back dir, the OMP home root and the temp
  # roots. :workspace grants write on the sandbox cwd, and a read entry for the
  # cwd does not take that back, so the sandbox runs from the hand-back dir
  # (-C) and the worktree is left unlisted: read-only by default, while omp
  # still works in it (--cwd). The git common dir is listed read-only, so a
  # reviewer can never move a ref or HEAD before a row's base is recorded; it
  # runs suites and mutations in its copy under the hand-back dir. It must
  # never write the review runner's receipt store,
  # <scratch>/receipts, either: a lane that could would plant the other
  # family's receipt. :workspace also makes the temp roots writable, and the
  # review scratch usually sits under one, so the store is carved out read-only.
  # So is <scratch>/neutral, where the review runner's tool-free calls start:
  # no lane may plant a file there.
  roots_args=("$git_common_abs" read "$omp_root" write "$handback_dir" write "$scratch_abs/receipts" read "$scratch_abs/dispatch" read "$scratch_abs/neutral" read)
  sandbox_cwd="$handback_dir"
fi
# The ordered [path, mode] roots above are the request's roots; this is the
# same list rendered the way the wrapper's filesystem value must read. The
# return-check confinement test below and the wrapper comparison both read it.
lane_filesystem=$(python3 -I -c 'import json,sys; a=sys.argv[1:]; print("{ " + ", ".join(json.dumps(p) + "=\"" + m + "\"" for p, m in zip(a[0::2], a[1::2])) + " }")' "${roots_args[@]}")
roots_json=$(python3 -I -c 'import json,sys; a=sys.argv[1:]; print(json.dumps([[p, m] for p, m in zip(a[0::2], a[1::2])]))' "${roots_args[@]}")

# Validate explicit writes against the profile itself. :workspace also grants
# the temp roots below; include both their spelling and realpath. Case-fold
# resolved paths because macOS resolve() alone does not canonicalize case.
if [ "$return_check_given" -eq 1 ] && [ "$kind" != build ]; then
  echo "lane_launch_return_check_not_build" >&2
  exit 2
fi
if [ "$kind" = build ]; then
  if [ "$return_check_given" -ne 1 ]; then
    echo "lane_launch_return_check_undeclared" >&2
    exit 2
  fi
  CHECKER=$(python3 -I -c '
import os, sys, tomllib, unicodedata
from pathlib import Path
def refuse(name):
    print(name, file=sys.stderr)
    raise SystemExit(2)
def resolve_root(root):
    try:
        return root.resolve(strict=True)
    except FileNotFoundError:
        # Future hand-back roots are valid; unresolvable existing ancestors
        # (including symlink loops) are not. Non-strict resolve hides loops.
        return resolve_root(root.parent) / root.name
try:
    if not sys.argv[1]:
        refuse("lane_launch_return_check_absent")
    checker = Path(sys.argv[1]).resolve(strict=True)
    if not checker.is_file() or not os.access(checker, os.R_OK):
        refuse("lane_launch_return_check_absent")
except (OSError, RuntimeError):
    refuse("lane_launch_return_check_absent")
try:
    if checker.stat().st_nlink > 1:
        refuse("lane_launch_return_check_unconfined")
    profile = tomllib.loads("fs = " + sys.argv[3])["fs"]
    roots = [Path(sys.argv[2]), *(Path(p) for p, mode in profile.items() if mode == "write")]
    temp_roots = [Path(p) for p in (os.environ.get("TMPDIR"), "/tmp", "/private/tmp", "/var/folders") if p]
    writable = [resolve_root(root) for root in (*roots, *temp_roots)]
    writable.extend(root.absolute() for root in temp_roots)
    for form in ("NFC", "NFD"):
        folded_checker = Path(unicodedata.normalize(form, str(checker)).casefold())
        if any(folded_checker.is_relative_to(
                Path(unicodedata.normalize(form, str(root)).casefold())) for root in writable):
            refuse("lane_launch_return_check_unconfined")
except (OSError, RuntimeError, ValueError, TypeError):
    refuse("lane_launch_return_check_unconfined")
print(checker)
' "$return_check_arg" "$sandbox_cwd" "$lane_filesystem") || exit 2
fi

background_threshold_ms="${LANE_LAUNCH_BACKGROUND_THRESHOLD_MS:-60000}"
case "$background_threshold_ms" in
  ''|*[!0-9]*)
    echo "lane_launch_background_threshold_invalid" >&2
    exit 2
    ;;
esac
if [ -z "${background_threshold_ms//0/}" ]; then
  echo "lane_launch_background_threshold_invalid" >&2
  exit 2
fi
# A review or blind lane starts in a fresh directory the launcher makes inside
# the hand-back dir immediately before each launch attempt (lane_cwd_fresh),
# never in the worktree, and with --no-rules: none of the reviewed tree's
# instruction, rules or settings files is discovered from where it starts. The
# review runner's brief names the worktree. A dry run makes nothing and prints
# the directory's mktemp template. Every other kind starts in the worktree.
omp_cwd="$wt_abs"
if [ "$kind" = "review" ] || [ "$kind" = "blind" ]; then
  omp_cwd="$handback_dir/cwd-XXXXXXXX"
fi
if [ "$dry_run" -eq 1 ]; then
  brief_arg="$brief"
else
  if [ ! -s "$brief" ]; then
    echo "brief missing/empty: $brief" >&2
    exit 2
  fi
  brief_arg="$(cat "$brief")"
fi
capture_helper="$SCRIPT_DIR/lane_process.py"
config_suffix=".${runtime_name#.}-config.yml"
if [ "$dry_run" -ne 1 ]; then
  # Plan the config name before asking the engine, but write nothing until
  # every preflight passes. A collision after selection never changes argv.
  out=$(python3 -I -B "$capture_helper" select "$out" "$config_suffix" \
    "$exact_result" "$done_path") || exit 2
fi
result_stem="${out%.json}"
raw_out="${result_stem}.events.jsonl"
substantive_out="${result_stem}.output.md"
lane_config="${result_stem}${config_suffix}"
# The engine's launch operation builds the wrapper, the agent argv, the lane's
# config text and the spawn-row label; this script keeps none of them. The
# first call runs here: before the dry-run exit and before the first write, so
# every refusal below it leaves nothing behind. Build makes this one call. A
# review or blind lane calls again once its real start directory exists
# (engine_relaunch), and a later answer may differ from this one only in the
# value of --cwd.
engine_hook=""
if [ "$kind" = "review" ] || [ "$kind" = "blind" ]; then
  engine_hook="$HOOK"
fi
engine_request() {
  python3 -I -c '
import json, sys
form, model, thinking, cwd, wrapper_cwd, roots, config_path, threshold, hook = sys.argv[1:]
print(json.dumps({"form": form, "model": model, "thinking": thinking, "cwd": cwd,
                  "wrapper_cwd": wrapper_cwd, "roots": json.loads(roots),
                  "config_path": config_path, "background_threshold_ms": int(threshold),
                  "hook_path": hook or None, "output_schema": None, "result_path": None}))
' "lane-$kind" "$model" "$thinking" "$1" "$sandbox_cwd" "$roots_json" "$lane_config" \
    "$background_threshold_ms" "$engine_hook"
}
engine_request_json=$(engine_request "$omp_cwd") || exit 2
if ! lane_launch_op "$ENGINE_FACADE" "$engine_request_json"; then
  exit 2
fi
HOOK="$LANE_LAUNCH_HOOK_PATH"
# The first answer, kept whole: every later answer is compared to it.
wrapper_argv=(${LANE_LAUNCH_WRAPPER[@]+"${LANE_LAUNCH_WRAPPER[@]}"})
agent_argv=(${LANE_LAUNCH_AGENT[@]+"${LANE_LAUNCH_AGENT[@]}"})
first_requires=(${LANE_LAUNCH_REQUIRES[@]+"${LANE_LAUNCH_REQUIRES[@]}"})
first_config_text="$LANE_LAUNCH_CONFIG_TEXT"
first_hook_path="$LANE_LAUNCH_HOOK_PATH"
first_thinking="$LANE_LAUNCH_THINKING"
first_pool="$LANE_LAUNCH_POOL"
first_pool_cap="$LANE_LAUNCH_POOL_CAP"
first_harness="$LANE_LAUNCH_HARNESS"
first_retry_match="$LANE_LAUNCH_RETRY_MATCH"
lane_label="$LANE_LAUNCH_LABEL"
lane_config_text="$LANE_LAUNCH_CONFIG_TEXT"
# A response requires missing, empty or naming a runtime that is not on PATH
# refuses: an empty list never reads as nothing required.
if [ "${#first_requires[@]}" -eq 0 ]; then
  echo "lane_launch_codex_missing" >&2
  exit 69
fi
for required_runtime in "${first_requires[@]}"; do
  if ! command -v "$required_runtime" >/dev/null 2>&1; then
    echo "lane_launch_codex_missing" >&2
    exit 69
  fi
done
if [ "$kind" = "review" ] || [ "$kind" = "blind" ]; then
  hook_in_argv=0
  prior_token=""
  for token in ${agent_argv[@]+"${agent_argv[@]}"}; do
    if [ "$prior_token" = --hook ] && [ "$token" = "$HOOK" ]; then
      hook_in_argv=1
    fi
    prior_token="$token"
  done
  if [ ! -f "$HOOK" ] || [ "$hook_in_argv" -ne 1 ]; then
    echo "lane_launch_review_guard_missing" >&2
    exit 2
  fi
fi
# The wrapper's filesystem value must be the roots this script computed.
filesystem_tokens=0
filesystem_equal=0
for token in ${wrapper_argv[@]+"${wrapper_argv[@]}"}; do
  case "$token" in
    permissions.lane.filesystem=*)
      filesystem_tokens=$((filesystem_tokens + 1))
      if [ "$token" = "permissions.lane.filesystem=$lane_filesystem" ]; then
        filesystem_equal=1
      fi
      ;;
  esac
done
if [ "$filesystem_tokens" -ne 1 ] || [ "$filesystem_equal" -ne 1 ]; then
  echo "lane_launch_response_filesystem_mismatch" >&2
  exit 2
fi

# launch/v1 binds both flags for blind lanes but has no capability field.
# Classify the verified agent, not its sandbox wrapper or the model provider.
if [ "$kind" = blind ]; then
  readonly blind_incompatible_engine=omp
  blind_engine="${agent_argv[0]}"
  if [ "$blind_engine" = "$blind_incompatible_engine" ]; then
    reason="cannot combine"
  else
    reason="has no verified support for"
  fi
  printf 'lane_launch_blind_engine_rejects_no_tools_with_hook: %q %s --no-tools with --hook\n' \
    "$blind_engine" "$reason" >&2
  if [ "$dry_run" -eq 0 ]; then
    exit 2
  fi
fi

# Later answers (a review or blind lane's real start directory, each capacity
# retry) change the --cwd value only. Anything else refuses through the EXIT
# path and launches nothing; the start directory this launch made is removed.
engine_relaunch() {
  local request index cwd_index=-1 count
  request=$(engine_request "$omp_cwd") || { lane_cwd_discard; exit 2; }
  if ! lane_launch_op "$ENGINE_FACADE" "$request"; then
    lane_cwd_discard
    exit 2
  fi
  for index in "${!agent_argv[@]}"; do
    if [ "${agent_argv[$index]}" = --cwd ]; then
      cwd_index=$((index + 1))
      break
    fi
  done
  count=${#LANE_LAUNCH_AGENT[@]}
  if [ "$cwd_index" -lt 0 ] || [ "$count" -ne "${#agent_argv[@]}" ] \
    || [ "${#LANE_LAUNCH_WRAPPER[@]}" -ne "${#wrapper_argv[@]}" ] \
    || [ "${#LANE_LAUNCH_REQUIRES[@]}" -ne "${#first_requires[@]}" ] \
    || [ "$LANE_LAUNCH_CONFIG_TEXT" != "$first_config_text" ] \
    || [ "$LANE_LAUNCH_HOOK_PATH" != "$first_hook_path" ] \
    || [ "$LANE_LAUNCH_THINKING" != "$first_thinking" ] \
    || [ "$LANE_LAUNCH_POOL" != "$first_pool" ] \
    || [ "$LANE_LAUNCH_POOL_CAP" != "$first_pool_cap" ] \
    || [ "$LANE_LAUNCH_LABEL" != "$lane_label" ] \
    || [ "$LANE_LAUNCH_HARNESS" != "$first_harness" ] \
    || [ "$LANE_LAUNCH_RETRY_MATCH" != "$first_retry_match" ]; then
    echo "lane_launch_response_changed" >&2
    lane_cwd_discard
    exit 2
  fi
  for index in "${!wrapper_argv[@]}"; do
    if [ "${LANE_LAUNCH_WRAPPER[$index]}" != "${wrapper_argv[$index]}" ]; then
      echo "lane_launch_response_changed" >&2
      lane_cwd_discard
      exit 2
    fi
  done
  for index in "${!first_requires[@]}"; do
    if [ "${LANE_LAUNCH_REQUIRES[$index]}" != "${first_requires[$index]}" ]; then
      echo "lane_launch_response_changed" >&2
      lane_cwd_discard
      exit 2
    fi
  done
  for index in "${!agent_argv[@]}"; do
    if [ "$index" -ne "$cwd_index" ] && [ "${LANE_LAUNCH_AGENT[$index]}" != "${agent_argv[$index]}" ]; then
      echo "lane_launch_response_changed" >&2
      lane_cwd_discard
      exit 2
    fi
  done
  agent_argv[cwd_index]="${LANE_LAUNCH_AGENT[$cwd_index]}"
}
# Makes the next attempt's start directory with mktemp inside the hand-back
# dir and prints LANE_CWD=<dir> (the review runner reads it as the round's
# isolation record). Refused when the hand-back dir or the new directory is a
# symlink, or the new directory is not empty. The directory it made and
# checked is kept in lane_cwd_made until the lane starts, so a later refusal
# can remove it (lane_cwd_discard).
lane_cwd_made=""
lane_cwd_fresh() {
  local made entries
  if [ -L "$handback_dir" ] || [ ! -d "$handback_dir" ]; then
    printf 'lane_launch_handback_unsafe: %s is a symlink or not a directory\n' "$handback_dir" >&2
    return 1
  fi
  if ! made=$(mktemp -d "$handback_dir/cwd-XXXXXXXX"); then
    printf 'lane_launch_handback_unsafe: no start directory could be made in %s\n' "$handback_dir" >&2
    return 1
  fi
  if [ -L "$made" ] || [ ! -d "$made" ]; then
    printf 'lane_launch_handback_unsafe: %s is a symlink\n' "$made" >&2
    return 1
  fi
  entries=$(find "$made" -mindepth 1 -maxdepth 1 -print 2>/dev/null) || entries="unreadable"
  if [ -n "$entries" ]; then
    printf 'lane_launch_handback_unsafe: %s is not empty\n' "$made" >&2
    return 1
  fi
  omp_cwd="$made"
  lane_cwd_made="$made"
  printf 'LANE_CWD=%s\n' "$made"
}
# A refusal between lane_cwd_fresh and the lane's start removes the start
# directory this launch made: rmdir only, so a directory that is no longer
# empty, or any path it did not make, stays where it is.
lane_cwd_discard() {
  if [ -n "$lane_cwd_made" ] && [ ! -L "$lane_cwd_made" ] && [ -d "$lane_cwd_made" ]; then
    rmdir "$lane_cwd_made" 2>/dev/null || true
  fi
  lane_cwd_made=""
}
argv=("${wrapper_argv[@]}" "${agent_argv[@]}" "$brief_arg")

# --kind review is the confined empirical OMP reviewer (full tools).
# --kind blind is the no-tools blind OMP pass. Both get --hook.
# The spawn_prefix ensures mix_report.py buckets via its _SPAWN_LABEL_PREFIX_CATEGORY
# (review-empirical for review, reviewer-blind for blind).
case "$kind" in
  review) spawn_prefix=review-empirical ;;
  blind) spawn_prefix=reviewer-blind ;;
  *) spawn_prefix=$kind ;;
esac

# Printed only when a work kind was given, so a caller that passes a model
# without one sees exactly the receipt it saw before.
print_model_receipt() {
  if [ -n "$work_kind" ]; then
    printf 'LANE_MODEL=%s\n' "$model"
    printf 'LANE_MODEL_REASON=%s\n' "$model_reason"
  fi
}

# A live launch notes itself in <scratch>/lane-launches.tsv once every step that
# can still refuse it has passed (the config overlay, the root registration, the
# hand-back directory, the output cleanup, the gate's base, the receipt lines
# and a review or blind lane's first start directory), right before its pick
# line and the lane itself. A launch refused before this point never
# started, so it leaves no note for the packet check to read as a launch with no
# pick record. This is the one pick-line step that can stop a launch: a launch
# whose note cannot be persisted would leave nothing for the packet check to
# reconcile, so it is refused by name instead of starting silently.
launch_token=""
note_launch() {
  launch_token="$(date -u +%Y%m%dT%H%M%SZ)-$$-$RANDOM$RANDOM"
  if ! {
    mkdir -p "$scratch_abs" \
      && printf '%s\t%s\t%s\t%s\t%s\n' "$launch_token" "${id//[$'\t\n']/ }" "$kind" \
        "${round//[$'\t\n']/ }" "${model//[$'\t\n']/ }" >> "$scratch_abs/lane-launches.tsv"
  } 2>/dev/null; then
    echo "lane_launch_receipt_unwritable" >&2
    lane_cwd_discard
    exit 2
  fi
}

# One pick line per launch (scripts/lane_pick.py): never blocks, never changes
# the pick. When the helper cannot run, the line says so instead of vanishing.
print_pick_line() {
  local pick_source=caller-pinned pick_out="" pick_rc=0 pick_args
  if [ -n "$work_kind" ] && [ "$model_reason" != caller-pinned ]; then
    pick_source=work-kind
  fi
  pick_args=(--scratch "$scratch_abs" --id "$id" --round "$round" --kind "$kind"
    --model "$model" --source "$pick_source")
  [ -z "$work_kind" ] || pick_args+=(--work-kind "$work_kind")
  [ -z "$pool_config" ] || pick_args+=(--pool-config "$pool_config")
  if [ "$dry_run" -eq 1 ]; then
    pick_args+=(--dry-run)
  else
    pick_args+=(--launch "$launch_token")
  fi
  pick_out=$(python3 -I "$SCRIPT_DIR/lane_pick.py" "${pick_args[@]}" 2>/dev/null) || pick_rc=$?
  if [ "$pick_rc" -eq 0 ] && [[ "$pick_out" == LANE_PICK=* ]] && [[ "$pick_out" != *$'\n'* ]]; then
    printf '%s\n' "$pick_out"
  else
    printf 'LANE_PICK=model %s (%s); job %s, work kind %s, row %s round %s; pool UNAVAILABLE reading UNAVAILABLE; guidance UNAVAILABLE (pick helper did not run); pick record not written\n' \
      "$model" "$pick_source" "$kind" "${work_kind:-none}" "$id" "$round"
  fi
}

# The calling seat's own session id: --parent-session (validated at parse), else
# the first of the variables the seat's shell exports that holds a UUID; a
# malformed variable is skipped. "unknown" only when none does.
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

ledger_line() {
  local ts="$1" rc="$2" retry="${3:-0}"
  printf '%s\t%s:%s r%s\t%s\t%s\t%s\texit=%s\tretry=%s\tparent=%s' \
    "$ts" "$spawn_prefix" "$id" "$round" "$model" "$lane_label" "$out" "$rc" \
    "$retry" "$(resolve_parent_session)"
}


# Catalog contextWindow must be a true positive integer for the exact
# selected model selector. Degenerate or missing entries are refused by name
# before any sandbox, probe, handback, or prompt dispatch. Dry-run never
# consults the catalog. The catalog is the engine's M catalog answer;
# LANE_LAUNCH_MODELS_JSON names a frozen snapshot that the engine's
# M catalog_decode reads instead of the live listing. The snapshot never
# stands in for the engine: the launch call above has already refused when no
# engine is declared.
lane_catalog_window_ok() {
  local model_id="$1" operation=catalog request answer surface
  # The surface the engine drives is the engine's own answer.
  answer=$(python3 -I "$ENGINE_FACADE" engine M surfaces --request-json '{}' </dev/null) || return 1
  surface=$(python3 -I -c 'import json, sys; sys.stdout.write(json.loads(sys.argv[1])["driving_surface"])' "$answer") || return 1
  if [ -n "${LANE_LAUNCH_MODELS_JSON:-}" ]; then
    operation=catalog_decode
    request=$(python3 -I -c 'import json, sys
with open(sys.argv[2], encoding="utf-8") as stream:
    print(json.dumps({"surface": sys.argv[1], "raw": stream.read()}))
' "$surface" "$LANE_LAUNCH_MODELS_JSON") || return 1
  else
    request=$(python3 -I -c 'import json, sys; print(json.dumps({"surface": sys.argv[1]}))' "$surface") || return 1
  fi
  answer=$(python3 -I "$ENGINE_FACADE" engine M "$operation" --request-json "$request" </dev/null) || return 1
  python3 -I -c 'import json, sys
try:
    data = json.loads(sys.argv[1])
    models = data["models"]
except Exception:
    raise SystemExit(1)
found = None
for item in models:
    if isinstance(item, dict) and item.get("selector") == sys.argv[2]:
        found = item
        break
if found is None or "context_window" not in found:
    raise SystemExit(1)
window = found["context_window"]
raise SystemExit(0 if type(window) is int and window > 0 else 1)
' "$answer" "$model_id"
}


if [ "$dry_run" -eq 1 ]; then
  printf 'HANDBACK_DIR=%s\n' "$handback_dir"
  printf 'LANE_DONE_PATH=%s\n' "$done_path"
  print_wait_command
  printf 'LANE_RESULT_PATH=%s\n' "$out"
  printf 'LANE_RAW_OUTPUT_PATH=%s\n' "$raw_out"
  printf 'LANE_OUTPUT_PATH=%s\n' "$substantive_out"
  print_model_receipt
  print_pick_line
  printf 'DRY-RUN %s\n' "$(shell_line "${argv[@]}")"
  printf 'DRY-RUN ledger %s\n' "$(ledger_line "$(date -u +%FT%TZ)" 0 0)"
  exit 0
fi
reservation=$(python3 -I -B "$capture_helper" reserve "$out" "$config_suffix" 1 "$done_path") || exit 2
rm -f "$done_path"
trap write_done_file EXIT
trap 'exit 129' HUP
trap 'exit 143' TERM
if ! lane_catalog_window_ok "$model"; then
  echo "lane_model_window_unknown" >&2
  exit 2
fi


# Every lane proves it cannot write $HOME, from the lane's own -C. A review or
# blind lane also proves it cannot write the worktree or the git common dir;
# the two paths are put in the script inside double quotes, with \ " $ and `
# escaped.
probe_script='touch "$HOME/.lane-probe-$$"; echo probe_exit=$?'
if [ "$kind" = "review" ] || [ "$kind" = "blind" ]; then
  probe_script=$(python3 -I -c '
import sys
def quoted(path):
    return "".join("\\" + c if c in "\\\"$`" else c for c in path)
print(sys.argv[1] + "; touch \"%s/.lane-probe-$$\"; echo wt_probe_exit=$?; touch \"%s/.lane-probe-$$\"; echo common_probe_exit=$?" % (quoted(sys.argv[2]), quoted(sys.argv[3])))
' "$probe_script" "$wt_abs" "$git_common_abs")
fi
# codex sandbox -C needs an existing directory, and a review or blind lane
# runs from the hand-back dir, so that dir is made here, before the probe, one
# level at a time without -p. A refused or failed probe removes exactly the
# levels this launch made, with plain rmdir; a dir that was there before the
# launch is never removed, and a non-empty one stays and is named.
handback_made=()
remove_made_handback() {
  local dir
  for dir in ${handback_made[@]+"${handback_made[@]}"}; do
    if ! rmdir "$dir" 2>/dev/null; then
      printf 'lane_launch_handback_dir_kept: %s (made by this launch and not empty; inspect it)\n' "$dir" >&2
      return 0
    fi
  done
}
if [ "$kind" = "review" ] || [ "$kind" = "blind" ]; then
  handback_missing=()
  dir="$handback_dir"
  while [ ! -e "$dir" ] && [ ! -L "$dir" ]; do
    handback_missing=("$dir" ${handback_missing[@]+"${handback_missing[@]}"})
    dir=$(dirname "$dir")
  done
  for dir in ${handback_missing[@]+"${handback_missing[@]}"}; do
    if ! mkdir "$dir" 2>/dev/null; then
      echo "lane_launch_handback_dir_uncreatable" >&2
      remove_made_handback
      exit 2
    fi
    handback_made=("$dir" ${handback_made[@]+"${handback_made[@]}"})
  done
  # The sandbox runs from the hand-back dir and the lane starts inside it:
  # a symlink there would move both.
  if [ -L "$handback_dir" ]; then
    printf 'lane_launch_handback_unsafe: %s is a symlink\n' "$handback_dir" >&2
    remove_made_handback
    exit 2
  fi
fi
probe_rc=0
probe_out=$(
  "${wrapper_argv[@]}" sh -c "$probe_script" < /dev/null 2>&1
) || probe_rc=$?

probe_exit=""
wt_probe_exit=""
common_probe_exit=""
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in
    probe_exit=*) probe_exit="${line#probe_exit=}" ;;
    wt_probe_exit=*) wt_probe_exit="${line#wt_probe_exit=}" ;;
    common_probe_exit=*) common_probe_exit="${line#common_probe_exit=}" ;;
  esac
done <<EOF
$probe_out
EOF

if [ -z "$probe_exit" ]; then
  echo "lane_launch_probe_failed" >&2
  remove_made_handback
  exit 2
fi
# A review or blind lane whose worktree or git common dir touch succeeded, or
# whose probe reported no result for one, is refused: the default is refusal.
probe_writable=()
if [ "$kind" = "review" ] || [ "$kind" = "blind" ]; then
  case "$wt_probe_exit" in 0|'') probe_writable+=("$wt_abs") ;; esac
  case "$common_probe_exit" in 0|'') probe_writable+=("$git_common_abs") ;; esac
fi
if [ "$probe_exit" = 0 ] || [ "${#probe_writable[@]}" -gt 0 ]; then
  echo "lane_launch_unconfined" >&2
  if [ "$probe_exit" = 0 ]; then
    found=0
    for f in "$HOME"/.lane-probe-*; do
      if [ -e "$f" ]; then
        printf 'remove: %s\n' "$f" >&2
        found=1
      fi
    done
    if [ "$found" -eq 0 ]; then
      printf 'remove: %s/.lane-probe-* (probe reported touch succeeded; inspect HOME)\n' "${HOME%/}" >&2
    fi
  fi
  for dir in ${probe_writable[@]+"${probe_writable[@]}"}; do
    found=0
    for f in "$dir"/.lane-probe-*; do
      if [ -e "$f" ]; then
        printf 'remove: %s\n' "$f" >&2
        found=1
      fi
    done
    if [ "$found" -eq 0 ]; then
      printf 'remove: %s/.lane-probe-* (probe reported the touch succeeded or gave no result; inspect %s)\n' "$dir" "$dir" >&2
    fi
  done
  remove_made_handback
  exit 2
fi

# Every refusal after the hand-back dir is made removes the levels this launch made.
if ! config_identity=$(printf '%s' "$lane_config_text" | python3 -I -B "$capture_helper" \
  config "$lane_config" "$reservation" "$result_stem"); then
  echo "lane_launch_background_config_unwritable" >&2
  remove_made_handback
  exit 2
fi

# Register the worktree root once, before the lane can create anything in it.
root_branch=$(git -C "$wt_abs" symbolic-ref --short -q HEAD 2>/dev/null) || root_branch="(detached)"
[ -n "$root_branch" ] || root_branch="(detached)"
if ! python3 -I "$ROOTS_HELPER" register --scratch "$scratch_abs" \
  --path "$wt_abs" --branch "$root_branch" >/dev/null; then
  echo "lane_launch_lane_root_unregistered" >&2
  remove_made_handback
  exit 2
fi

if ! mkdir -p "$handback_dir"; then
  echo "lane_launch_handback_dir_uncreatable" >&2
  exit 2
fi

# The gate's base, fixed before the lane starts, like the HEAD the round starts
# from (initial_head below): the lane can write the git common dir, so a ref
# read after any lane of the row ran could name a commit that lane chose. It is
# the row's record, or the caller's --base; only the row's first build launch
# resolves it from a ref, and a launch that did not read the record writes it.
# The return check gets this id as --base. It is fixed here, before the launch
# is noted, so a refusal leaves no launch note behind.
initial_base=""
if [ "$kind" = "build" ]; then
  base_record="$scratch_abs/dispatch/${id}.base"
  if ! python3 -I -c '
import os, sys
record, scratch, roots = sys.argv[1], sys.argv[2], sys.argv[3:]
# The directory is resolved, the record itself is not: the reader refuses a
# symlink there, and none is followed to decide where the record is.
real = os.path.join(os.path.realpath(os.path.dirname(record)), os.path.basename(record))
if os.path.dirname(real) != os.path.join(os.path.realpath(scratch), "dispatch"):
    raise SystemExit(1)
for root in roots:
    root = os.path.realpath(root)
    if os.path.commonpath([real, root]) == root:
        raise SystemExit(1)
' "$base_record" "$scratch_abs" "$wt_abs" "$git_common_abs" "$handback_dir"; then
    echo "lane_launch_base_record_unconfined: $base_record is not a dispatch record outside the worktree, git common dir and hand-back dir" >&2
    exit 2
  fi
  record_base=""
  if [ -e "$base_record" ] || [ -L "$base_record" ]; then
    record_rc=0
    record_base=$(python3 -I -c '
import os, re, stat, sys
try:
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except OSError:
    raise SystemExit(1)
with os.fdopen(fd, "rb") as handle:
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        raise SystemExit(1)
    data = handle.read(42)
if not re.fullmatch(rb"[0-9a-f]{40}\n", data):
    raise SystemExit(1)
sys.stdout.write(data.decode("ascii").strip())
' "$base_record") || record_rc=$?
    if [ "$record_rc" -ne 0 ]; then
      echo "lane_launch_base_record_malformed: $base_record must be a regular file holding one full 40-hex commit id and a newline" >&2
      exit 2
    fi
  fi
  if [ -n "$record_base" ]; then
    if [ "$base_given" -eq 1 ] && [ "$base_arg" != "$record_base" ]; then
      echo "lane_launch_base_conflict: --base $base_arg differs from the row's record $base_record ($record_base)" >&2
      exit 2
    fi
    initial_base="$record_base"
  elif [ "$base_given" -eq 1 ]; then
    initial_base="$base_arg"
  elif [ "$round" = 1 ]; then
    initial_base=$(git -C "$wt_abs" merge-base HEAD refs/remotes/origin/main 2>/dev/null) || initial_base=""
    if ! [[ "$initial_base" =~ ^[0-9a-f]{40}$ ]]; then
      echo "lane_launch_base_unresolved: no merge base of HEAD and refs/remotes/origin/main in $wt_abs" >&2
      exit 2
    fi
  else
    echo "lane_launch_base_record_missing: round $round of $id has no record $base_record and no --base; only round 1 resolves the base" >&2
    exit 2
  fi
  if [ "$(git -C "$wt_abs" cat-file -t "$initial_base" 2>/dev/null || true)" != commit ]; then
    echo "lane_launch_base_not_a_commit: $initial_base names no commit in $wt_abs" >&2
    exit 2
  fi
  if ! git -C "$wt_abs" merge-base --is-ancestor "$initial_base" HEAD 2>/dev/null; then
    echo "lane_launch_base_not_ancestor: $initial_base is not an ancestor of HEAD in $wt_abs" >&2
    exit 2
  fi
  # Created exclusively: a record that appeared in the meantime is refused,
  # never replaced.
  if [ -z "$record_base" ]; then
    if ! mkdir -p "$scratch_abs/dispatch" || ! python3 -I -c '
import os, sys
record, oid = sys.argv[1], sys.argv[2]
tmp = "%s.tmp.%d" % (record, os.getpid())
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
try:
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(oid + "\n")
    os.link(tmp, record)
finally:
    os.unlink(tmp)
' "$base_record" "$initial_base" 2>/dev/null; then
      echo "lane_launch_base_record_unwritable: could not create $base_record" >&2
      exit 2
    fi
  fi
fi

printf 'HANDBACK_DIR=%s\n' "$handback_dir"
printf 'LANE_DONE_PATH=%s\n' "$done_path"
print_wait_command
printf 'LANE_RESULT_PATH=%s\n' "$out"
printf 'LANE_RAW_OUTPUT_PATH=%s\n' "$raw_out"
printf 'LANE_OUTPUT_PATH=%s\n' "$substantive_out"
print_model_receipt

# A review or blind lane's first start directory is made and checked here,
# before the launch is noted: a refused start directory leaves no launch note
# and no pick record for a lane that never ran. A capacity retry makes its own
# directory, checked the same way, immediately before it starts.
if [ "$kind" = "review" ] || [ "$kind" = "blind" ]; then
  lane_cwd_fresh || exit 2
  engine_relaunch
fi

# Once the launch is noted, the next step that can fail is the pick-record
# append inside print_pick_line, and that never stops the launch.
note_launch
print_pick_line

ts=$(date -u +%FT%TZ)
started_at=$(python3 -I -c 'import time; print(time.time())')
lane_rc=0
initial_head=$(git -C "$wt_abs" rev-parse HEAD 2>/dev/null || true)
# Pin the final brief before publishing anything; never reread it on return.
kind_args=()
if [ "$round_kind_given" -eq 1 ]; then kind_args=(--round-kind "$round_kind_arg"); fi
round_kind=$(python3 -I "$SCRIPT_DIR/lane_result.py" --brief-kind "$brief" ${kind_args[@]+"${kind_args[@]}"}) || exit 2
if [ "$round_kind" = evidence-only ]; then
  if [ "$kind" != build ] || ! [[ "$round" =~ ^0*([2-9]|[1-9][0-9]+)$ ]]; then
    echo "lane-launch: evidence-only and --diff-main require a numeric build fix round >=2" >&2
    exit 2
  fi
fi
evidence_only=0
if [ "$round_kind" = evidence-only ]; then evidence_only=1; fi
if [ "$kind" = build ] && [[ "$round" =~ ^0*([2-9]|[1-9][0-9]+)$ ]]; then
  # Shared publisher serializes direct launch, detached waiter and reruns.
  if ! python3 -I "$SCRIPT_DIR/lane_result.py" \
    --publish-round "$scratch_abs/dispatch/${id}-r${round}.head" \
    --head "$initial_head" --scratch "$scratch_abs" \
    --roots "$wt_abs" "$git_common_abs" "$handback_dir" \
    --round-kind "$round_kind" --diff-main "$diff_main" --prefix lane_launch; then
    exit 2
  fi
fi
retry_count=0
no_retry_reason=""
handback_snapshot="$scratch_abs/.handback-snapshot-${id}-${kind}-r${round}.json"
handback_snapshot_ok=0
if [ "$evidence_only" -eq 1 ] && [[ "$round" =~ ^0*([2-9]|[1-9][0-9]+)$ ]]; then
  handback_snapshot="$scratch_abs/dispatch/${id}-r${round}.snapshot.json"
  handback_snapshot_ok=1
elif python3 -I "$RESULT_HELPER" --snapshot-handback "$handback_dir" --out "$handback_snapshot" 2>/dev/null; then
  handback_snapshot_ok=1
fi
previous=()
for attempt in 1 2; do
  retry_count=$(( attempt - 1 ))
  lane_rc=0
  if [ "$attempt" -gt 1 ] && { [ "$kind" = "review" ] || [ "$kind" = "blind" ]; }; then
    lane_cwd_fresh || exit 2
    engine_relaunch
  fi
  capture_id=$(python3 -I -B "$capture_helper" run \
    --scratch "$scratch_abs" --id "$id" --kind "$kind" --round "$round" \
    --reservation "$reservation" --result "$out" ${previous[@]+"${previous[@]}"} \
    --output "$raw_out" -- \
    "${wrapper_argv[@]}" "${agent_argv[@]}" "$brief_arg") || lane_rc=$?
  if ! [[ "$capture_id" =~ ^[0-9]+:[0-9]+$ ]]; then
    echo "lane_capture_failed: inspect $raw_out and ${result_stem}.events.attempt-1.jsonl" >&2
    exit 2
  fi
  previous=(--previous "$capture_id")
  capture_token="$reservation $capture_id"
  if [ "$lane_rc" -eq 0 ] || ! python3 -I -c '
import json, os, stat, sys

final = None
with open(sys.argv[1], encoding="utf-8", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or f"{info.st_dev}:{info.st_ino}" != sys.argv[2]:
        raise SystemExit(2)
    for line in stream:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            final = event

if final is None or final.get("type") not in ("error", "agent_end", "turn.failed"):
    raise SystemExit(1)
if final["type"] == "agent_end" and final.get("isTerminal") is not True:
    raise SystemExit(1)
error = final.get("error")
if isinstance(error, dict):
    message = error.get("message")
elif isinstance(error, str):
    message = error
elif final["type"] == "error":
    message = final.get("message")
else:
    message = None
    messages = final.get("messages")
    if isinstance(messages, list):
        assistant = next((item for item in reversed(messages)
                          if isinstance(item, dict) and item.get("role") == "assistant"), None)
        if isinstance(assistant, dict) and assistant.get("stopReason") == "error":
            content = assistant.get("content")
            if isinstance(content, list):
                message = "".join(item["text"] for item in content
                                  if isinstance(item, dict) and isinstance(item.get("text"), str))
raise SystemExit(0 if isinstance(message, str) and any(
    phrase in message.lower() for phrase in ("model is at capacity", "model at capacity")
) else 1)
' "$raw_out" "$capture_id"; then
    break
  fi
  no_retry_reason=""
  current_head=$(git -C "$wt_abs" rev-parse HEAD 2>/dev/null || true)
  if [ "$current_head" != "$initial_head" ]; then
    no_retry_reason="committed"
  elif python3 -I -B "$capture_helper" substantive "$raw_out" "$capture_token" "$RESULT_HELPER"; then
    no_retry_reason="substantive output"
  else
    substantive_rc=$?
    [ "$substantive_rc" -eq 1 ] || exit 2
    if [ -d "$handback_dir" ] && python3 -I "$RESULT_HELPER" --check-handback-changed "$handback_dir" --snapshot "$handback_snapshot"; then
      no_retry_reason="handback"
    fi
  fi
  if [ -n "$no_retry_reason" ]; then
    printf 'lane_launch_capacity_no_retry: %s\n' "$no_retry_reason" >&2
    break
  fi
  if [ "$attempt" -eq 2 ]; then
    printf 'lane_launch_capacity_exhausted: DEAD after 2 attempts\n' >&2
    no_retry_reason="exhausted"
    break
  fi
  if [ -n "${LANE_LAUNCH_CAPACITY_BACKOFF_SECONDS:-}" ]; then
    capacity_backoff="$LANE_LAUNCH_CAPACITY_BACKOFF_SECONDS"
  else
    capacity_backoff=$(( 60 + RANDOM % 61 ))
  fi
  sleep "$capacity_backoff"
done
python3 -I -B "$capture_helper" verify "$result_stem" "$capture_token" || exit 2
printf 'LANE_CAPTURE_ID=%s\n' "$capture_id"

result_rc=0
result_token=""
# lane_process marks its record when the last process scan after the agent
# exited was incomplete; carry that into the result so it is not only on stderr.
# Only the explicit clean status (0) leaves the field unset: an unreadable
# record or any unexpected status means the descendants could not be verified.
unverified_args=()
unverified_rc=0
python3 -I "$SCRIPT_DIR/lane_process.py" unverified \
  --scratch "$scratch_abs" --id "$id" --kind "$kind" --round "$round" || unverified_rc=$?
if [ "$unverified_rc" -ne 0 ]; then
  unverified_args=(--descendants-unverified)
fi
if [ "$lane_rc" -eq 0 ]; then
  if python3 -I -c '
import json, os, stat, sys

with open(sys.argv[1], encoding="utf-8", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or f"{info.st_dev}:{info.st_ino}" != sys.argv[2]:
        raise SystemExit(2)
    for line in stream:
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(event, dict):
            continue
        message = event.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        details = message.get("details")
        if (
            message.get("role") == "toolResult"
            and message.get("toolName") == "bash"
            and isinstance(content, list)
            and any(
                isinstance(block, dict)
                and isinstance(block.get("text"), str)
                and block["text"].startswith("Backgrounded as job ")
                for block in content
            )
            and isinstance(details, dict)
            and "async" in details
        ):
            raise SystemExit(0)
raise SystemExit(1)
' "$raw_out" "$capture_id"; then
    result_rc=86
    result_token=lane_return_backgrounded
  else
    result_token=$(
      python3 -I -B "$capture_helper" publish "$RESULT_HELPER" "$capture_token" \
        --raw "$raw_out" \
        --result "$out" \
        --output "$substantive_out" \
        --requested-model "$model" \
        --exit-status "$lane_rc" \
        --handback "$handback_dir" \
        --started-at "$started_at" \
        --kind "$kind" \
        --retry "$retry_count" \
        ${unverified_args[@]+"${unverified_args[@]}"}
    ) || result_rc=$?
  fi
elif [ -n "$no_retry_reason" ]; then
  result_token=$(
    python3 -I -B "$capture_helper" publish "$RESULT_HELPER" "$capture_token" \
      --raw "$raw_out" \
      --result "$out" \
      --output "$substantive_out" \
      --requested-model "$model" \
      --exit-status "$lane_rc" \
      --handback "$handback_dir" \
      --started-at "$started_at" \
      --kind "$kind" \
      --retry "$retry_count" \
      --no-retry-reason "$no_retry_reason" \
      ${unverified_args[@]+"${unverified_args[@]}"}
  ) || result_rc=$?
fi
if [ "$result_rc" -eq 2 ]; then
  echo "lane_capture_failed: inspect $raw_out" >&2
  exit 2
fi

ledger_exit="$lane_rc"
if [ "$result_rc" -ne 0 ]; then
  case "$result_token" in
    lane_return_empty|lane_return_malformed_json|lane_return_waiting_only|lane_return_nonterminal|lane_return_model_unattributed|lane_return_unverifiable|lane_return_backgrounded)
      ledger_exit="$result_token"
      ;;
    *)
      result_token=lane_return_unverifiable
      result_rc=85
      ledger_exit="$result_token"
      ;;
  esac
fi

line=$(ledger_line "$ts" "$ledger_exit" "$retry_count")
# The ledger checks the row's parent= against the session it resolves itself, so
# hand it the same explicit value this script resolved from.
ledger_parent_args=()
if [ -n "$parent_session_arg" ]; then
  ledger_parent_args=(--parent-session "$parent_session_arg")
fi
if ! python3 -I "$LEDGER" --scratch "$scratch_abs" ${ledger_parent_args[@]+"${ledger_parent_args[@]}"} --spawn-line "$line"; then
  echo "lane-launch: spawn_ledger append failed" >&2
  exit 2
fi

check_rc=0
if [ "$kind" = "build" ]; then
  # The round is bound to this launch, never to a commit date: --round-base
  # is the HEAD recorded before the lane ran (the docs-only rule diffs
  # round-base..HEAD and refuses a base that is no longer an ancestor), and
  # --snapshot is the hand-back directory as it stood then, so the checker
  # reads only the files this launch wrote. A snapshot that was not written
  # is not passed, and the checker then refuses the directory. --lane-output
  # is the lane's substantive output, used only when that launch wrote no
  # fresh hand-back note. --base is the row's base fixed before the lane ran,
  # never re-read from a ref.
  snapshot_args=()
  if [ "$handback_snapshot_ok" = 1 ]; then
    snapshot_args=(--snapshot "$handback_snapshot")
  fi
  round_args=(--round-base "$initial_head")
  if [[ "$round" =~ ^0*([2-9]|[1-9][0-9]+)$ ]]; then
    round_args=(--progress-base "$initial_head" --round-kind "$round_kind")
  fi
  if [ -n "$diff_main" ]; then round_args+=(--diff-main "$diff_main"); fi
  check_out=$(python3 -I "$CHECKER" "$wt_abs" --handback "$handback_dir" ${snapshot_args[@]+"${snapshot_args[@]}"} "${round_args[@]}" --base "$initial_base" --lane-output "$substantive_out" 2>&1) || check_rc=$?
  if [ "$check_rc" -ne 0 ]; then
    if [ -n "$check_out" ]; then
      printf '%s\n' "$check_out" >&2
    fi
    echo "lane-launch: builder return check failed (lane_rc=$lane_rc)" >&2
  elif [ -n "$check_out" ]; then
    printf '%s\n' "$check_out"
  fi
fi

# Exit precedence: non-zero sandbox > 86 backgrounded > 87 claimed-commit
# stale > 79 builder-return refusal > another structured-result refusal > 0.
if [ "$lane_rc" -ne 0 ]; then
  if [ "$result_rc" -ne 0 ]; then
    printf '%s\n' "$result_token" >&2
    exit "$result_rc"
  fi
  exit "$lane_rc"
fi
if [ "$result_rc" -eq 86 ]; then
  printf '%s\n' "$result_token" >&2
  exit 86
fi
claim_rc=0
if [ "$kind" = "build" ]; then
  after_head=$(git -C "$wt_abs" rev-parse HEAD 2>/dev/null || true)
  # shellcheck source=lib/claimed-commit-check.sh
  source "$SCRIPT_DIR/lib/claimed-commit-check.sh"
  claim_args=()
  if [ "$evidence_only" = 1 ]; then
    claim_args=(--evidence-only)
  fi
  check_claimed_commit_vs_head "$wt_abs" "$handback_dir" "$initial_head" "$after_head" "lane-launch" ${claim_args[@]+"${claim_args[@]}"} || claim_rc=$?
fi
if [ "$claim_rc" -ne 0 ]; then
  exit "$claim_rc"
fi
if [ "$check_rc" -ne 0 ]; then
  exit 79
fi
if [ "$result_rc" -ne 0 ]; then
  printf '%s\n' "$result_token" >&2
  exit "$result_rc"
fi
exit 0
