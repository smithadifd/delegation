#!/usr/bin/env bash
# scripts/unattended/seat-launcher.sh — CX15
#
# The owner-controlled launcher that
# launchd-kit/templates/com.andrew.unattended-seat.plist's `__PROGRAM__`
# placeholder names. Installing this file to /opt/unattended-seat/bin/ and
# `launchctl load`ing the rendered plist are a supervised §3 sitting — this
# repository does neither (see launchd-kit/README.md's "Excluding-principal
# seats" section: the template stays inert and unloaded).
#
# Pipeline (fail-closed, in order — nothing spawns until both evidence
# checks pass):
#   1. Pin the environment launchd does not hand a LaunchDaemon job that
#      names a UserName (the plist supplies only HOME/PATH/TMPDIR; USER and
#      LOGNAME are otherwise absent, and their absence is exactly what made
#      an `env -i` FORCE-run seat fail Keychain auth with "Not logged in").
#   2. Refuse unless the layer-1 dead-man evidence
#      (~/.claude/logs/portfolio-health/layer1-evidence.json by default) is
#      present and <=48h old — reusing
#      skills/orchestrate/managed_hook_prereq.py's own
#      `_layer1_evidence_failure` validator rather than re-implementing a
#      second staleness rule.
#   3. Refuse unless the confinement-evidence JSONL for the requested
#      harness is present, well-formed, and <=48h old — reusing
#      skills/orchestrate/codex_builder_launcher.py's own
#      `_validate_confinement_evidence` validator.
#   4. Run the spawn_ledger.py chain step (best-effort — see "Ledger step"
#      below).
#   5. Run the evidence-gated `codex_builder_launcher.py --unattended` call;
#      refuse a zero exit without substantive result content.
#
# Every refusal prints exactly one stable token line to stderr,
# `refuse_seat_launch: <reason>`, and exits non-zero. The missing toolkit root
# is refused before step 2, evidence refusals happen before step 4; result
# refusals happen after step 5.
#
# Ledger step (step 4) is best-effort, not a launch gate: spawn_ledger.py is
# designed to record an OMP/Claude seat's OWN context-size reading (CO3/
# CM8), identified by `--seat-id` or the launcher's watch-scratch
# `watcher.ready` receipt. An unattended launchd job is not itself such a
# seat and its ledger scratch has no watcher receipt, so the real
# spawn_ledger.py will legitimately decline with a missing-seat-id refusal.
# That is expected, and this launcher does not let it block the evidence-gated
# build the row exists to run — only the two evidence files above gate launch.
# See PR body decision D3.
#
# Fixed arguments: launchd-kit/README.md's "Excluding-principal seats"
# section is explicit that "its fixed arguments live in the script rather
# than in the plist" — i.e. the rendered plist's ProgramArguments stays a
# single inert program path, and whatever is specific to one seat (which
# worktree, brief, tier, harness) is supplied to THIS script, by the owner,
# at the same supervised §3 sitting that renders the plist. This build
# ships the general, reusable CLI; it fixes nothing to a specific worktree
# or brief.
set -euo pipefail

SEAT_LAUNCHER_SELF="$(basename "$0")"

usage() {
  cat <<'USAGE' >&2
Usage: seat-launcher.sh --harness {claude,omp} --tier {low,medium,high,xhigh} \
    --brief TEXT --worktree PATH --state PATH --control PATH --schema PATH \
    --result PATH [--confinement-evidence PATH] \
    [--layer1-evidence PATH] [--toolkit-root PATH] \
    [--running-argv-json JSON] [--prereq-path PATH] \
    [--ledger-scratch PATH] [--ledger-label TEXT] \
    [--builder-launcher PATH] [--ledger-script PATH]

       seat-launcher.sh --harness omp --dry-run --model ID --hook PATH \
    [--thinking high|low] [--worktree PATH]

The toolkit checkout comes from CLAUDE_TOOLKIT_ROOT or --toolkit-root (which
wins); there is no default, and with neither set the launch is refused.

Refuses (exit 2, "refuse_seat_launch: <reason>" on stderr) unless the
layer-1 dead-man evidence and the harness's confinement evidence are both
present and <=48h old. Only then does it run the spawn_ledger.py chain step
and run the evidence-gated codex_builder_launcher.py --unattended call.

--dry-run (omp only) prints one sandbox-exec-wrapped start line under the
_unattended UID and exits 0 without spawning, writing, or loading anything.
--model and --hook are required on that path; --thinking defaults to high.
USAGE
}

fail_usage() {
  echo "${SEAT_LAUNCHER_SELF}: $1" >&2
  usage
  exit 64
}

# ---------------------------------------------------------------------------
# 1. Env pin — mirror launchd's env, extended with the two vars the plist's
#    LaunchDaemon UserName job does not supply. Only fills in what is unset
#    or empty; a plist-provided HOME/PATH/TMPDIR passes through untouched.
# ---------------------------------------------------------------------------
_seat_launcher_user="${USER:-$(id -un)}"
export USER="$_seat_launcher_user"
export LOGNAME="${LOGNAME:-$_seat_launcher_user}"
export HOME="${HOME:-/Users/$_seat_launcher_user}"
export TMPDIR="${TMPDIR:-/tmp}"
export PATH="${PATH:-/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin}"

# ---------------------------------------------------------------------------
# Defaults + argument parsing
# ---------------------------------------------------------------------------
# No default: a launch with neither CLAUDE_TOOLKIT_ROOT nor --toolkit-root is
# refused below, before the evidence checks.
TOOLKIT_ROOT="${CLAUDE_TOOLKIT_ROOT:-}"
LAYER1_EVIDENCE=""
CONFINEMENT_EVIDENCE="/opt/unattended-seat/logs/confinement-evidence.jsonl"
HARNESS=""
TIER=""
BRIEF=""
WORKTREE=""
STATE=""
CONTROL=""
SCHEMA=""
RESULT=""
RUNNING_ARGV_JSON=""
PREREQ_PATH=""
LEDGER_SCRATCH=""
LEDGER_LABEL=""
BUILDER_LAUNCHER=""
LEDGER_SCRIPT_OVERRIDE=""
DRY_RUN=0
MODEL=""
HOOK=""
THINKING=""

while [ $# -gt 0 ]; do
  case "$1" in
    --harness)
      HARNESS="${2:-}"
      [ -n "$HARNESS" ] || fail_usage "--harness requires a value"
      shift 2
      ;;
    --tier)
      TIER="${2:-}"
      [ -n "$TIER" ] || fail_usage "--tier requires a value"
      shift 2
      ;;
    --brief)
      BRIEF="${2:-}"
      [ -n "$BRIEF" ] || fail_usage "--brief requires a value"
      shift 2
      ;;
    --worktree)
      WORKTREE="${2:-}"
      [ -n "$WORKTREE" ] || fail_usage "--worktree requires a value"
      shift 2
      ;;
    --state)
      STATE="${2:-}"
      [ -n "$STATE" ] || fail_usage "--state requires a value"
      shift 2
      ;;
    --control)
      CONTROL="${2:-}"
      [ -n "$CONTROL" ] || fail_usage "--control requires a value"
      shift 2
      ;;
    --schema)
      SCHEMA="${2:-}"
      [ -n "$SCHEMA" ] || fail_usage "--schema requires a value"
      shift 2
      ;;
    --result)
      RESULT="${2:-}"
      [ -n "$RESULT" ] || fail_usage "--result requires a value"
      shift 2
      ;;
    --confinement-evidence)
      CONFINEMENT_EVIDENCE="${2:-}"
      [ -n "$CONFINEMENT_EVIDENCE" ] || fail_usage "--confinement-evidence requires a value"
      shift 2
      ;;
    --layer1-evidence)
      LAYER1_EVIDENCE="${2:-}"
      [ -n "$LAYER1_EVIDENCE" ] || fail_usage "--layer1-evidence requires a value"
      shift 2
      ;;
    --toolkit-root)
      TOOLKIT_ROOT="${2:-}"
      [ -n "$TOOLKIT_ROOT" ] || fail_usage "--toolkit-root requires a value"
      shift 2
      ;;
    --running-argv-json)
      RUNNING_ARGV_JSON="${2:-}"
      [ -n "$RUNNING_ARGV_JSON" ] || fail_usage "--running-argv-json requires a value"
      shift 2
      ;;
    --prereq-path)
      PREREQ_PATH="${2:-}"
      [ -n "$PREREQ_PATH" ] || fail_usage "--prereq-path requires a value"
      shift 2
      ;;
    --ledger-scratch)
      LEDGER_SCRATCH="${2:-}"
      [ -n "$LEDGER_SCRATCH" ] || fail_usage "--ledger-scratch requires a value"
      shift 2
      ;;
    --ledger-label)
      LEDGER_LABEL="${2:-}"
      [ -n "$LEDGER_LABEL" ] || fail_usage "--ledger-label requires a value"
      shift 2
      ;;
    --builder-launcher)
      BUILDER_LAUNCHER="${2:-}"
      [ -n "$BUILDER_LAUNCHER" ] || fail_usage "--builder-launcher requires a value"
      shift 2
      ;;
    --ledger-script)
      LEDGER_SCRIPT_OVERRIDE="${2:-}"
      [ -n "$LEDGER_SCRIPT_OVERRIDE" ] || fail_usage "--ledger-script requires a value"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --model)
      MODEL="${2:-}"
      [ -n "$MODEL" ] || fail_usage "--model requires a value"
      shift 2
      ;;
    --hook)
      HOOK="${2:-}"
      [ -n "$HOOK" ] || fail_usage "--hook requires a value"
      shift 2
      ;;
    --thinking)
      THINKING="${2:-}"
      [ -n "$THINKING" ] || fail_usage "--thinking requires a value"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      fail_usage "unrecognized argument: $1"
      ;;
  esac
done

# --dry-run/--model/--hook/--thinking belong to the OMP start line. On the
# evidence-gated Claude path they are unrecognized arguments (exit 64).
if [ "$HARNESS" = "claude" ]; then
  [ "$DRY_RUN" -eq 0 ] || fail_usage "unrecognized argument: --dry-run"
  [ -z "$MODEL" ] || fail_usage "unrecognized argument: --model"
  [ -z "$HOOK" ] || fail_usage "unrecognized argument: --hook"
  [ -z "$THINKING" ] || fail_usage "unrecognized argument: --thinking"
fi

# ---------------------------------------------------------------------------
# --dry-run: print the omp start line and exit. Nothing spawns, nothing is
# written. claude has no start-line printer here; that path stays the
# evidence-gated builder launch below.
# ---------------------------------------------------------------------------
if [ "$DRY_RUN" -eq 1 ]; then
  if [ -z "$HARNESS" ]; then
    fail_usage "missing required flag(s): --harness"
  fi
  case "$HARNESS" in
    omp) ;;
    claude) fail_usage "--dry-run is only implemented for --harness omp" ;;
    *) fail_usage "--harness must be claude or omp, got: $HARNESS" ;;
  esac
  if [ -z "$MODEL" ]; then
    echo "refuse_seat_launch: seat_launcher_omp_model_missing" >&2
    exit 2
  fi
  if [ -z "$HOOK" ]; then
    echo "refuse_seat_launch: seat_launcher_omp_hook_missing" >&2
    exit 2
  fi
  if [ -z "$THINKING" ]; then
    THINKING=high
  fi
  case "$THINKING" in
    high|low) ;;
    *) fail_usage "--thinking must be high or low, got: $THINKING" ;;
  esac
  _seat_launcher_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  _omp_profile="$_seat_launcher_dir/omp.sb"
  _omp_worktree="${WORKTREE:-$TMPDIR}"
  # Canonicalize both roots via realpath before handing them to
  # sandbox-exec's -D params. macOS /tmp is a symlink to /private/tmp;
  # Seatbelt subpath matches the resolved vnode a write actually lands on.
  _omp_worktree_real="$(realpath "$_omp_worktree" 2>/dev/null)" || {
    echo "${SEAT_LAUNCHER_SELF}: refuse: worktree does not resolve to a real path: $_omp_worktree" >&2
    exit 2
  }
  _omp_tmp_real="$(realpath "$TMPDIR" 2>/dev/null)" || {
    echo "${SEAT_LAUNCHER_SELF}: refuse: TMPDIR does not resolve to a real path: $TMPDIR" >&2
    exit 2
  }
  printf 'env USER=_unattended LOGNAME=_unattended sandbox-exec -f %q -D OMP_WORKTREE=%q -D OMP_TMP=%q omp -p --model %q --hook %q --thinking %q --mode json --no-session\n' \
    "$_omp_profile" "$_omp_worktree_real" "$_omp_tmp_real" "$MODEL" "$HOOK" "$THINKING"
  exit 0
fi

missing=()
if [ -z "$HARNESS" ]; then missing+=(--harness); fi
if [ -z "$TIER" ]; then missing+=(--tier); fi
if [ -z "$BRIEF" ]; then missing+=(--brief); fi
if [ -z "$WORKTREE" ]; then missing+=(--worktree); fi
if [ -z "$STATE" ]; then missing+=(--state); fi
if [ -z "$CONTROL" ]; then missing+=(--control); fi
if [ -z "$SCHEMA" ]; then missing+=(--schema); fi
if [ -z "$RESULT" ]; then missing+=(--result); fi
if [ "${#missing[@]}" -gt 0 ]; then
  fail_usage "missing required flag(s): ${missing[*]}"
fi

case "$HARNESS" in
  claude|omp) ;;
  *) fail_usage "--harness must be claude or omp, got: $HARNESS" ;;
esac
case "$TIER" in
  low|medium|high|xhigh) ;;
  *) fail_usage "--tier must be one of low,medium,high,xhigh, got: $TIER" ;;
esac

if [ -z "$TOOLKIT_ROOT" ]; then
  echo "refuse_seat_launch: seat_launcher_toolkit_root_missing" >&2
  exit 2
fi

ORCHESTRATE_DIR="$TOOLKIT_ROOT/skills/orchestrate"
BUILDER_LAUNCHER="${BUILDER_LAUNCHER:-$ORCHESTRATE_DIR/codex_builder_launcher.py}"
LEDGER_SCRIPT_OVERRIDE="${LEDGER_SCRIPT_OVERRIDE:-$TOOLKIT_ROOT/scripts/lanes/spawn_ledger.py}"
LEDGER_SCRATCH="${LEDGER_SCRATCH:-$HOME/.claude/logs/unattended-seat-launcher/ledger}"
LEDGER_LABEL="${LEDGER_LABEL:-seat-launcher:$HARNESS:$TIER}"

# ---------------------------------------------------------------------------
# 2+3. Evidence precheck — reuse the real validators (pure functions, no
# subprocess, no live-state writes) instead of a second hand-rolled
# staleness/schema rule. Both checks happen before ANYTHING spawns.
# ---------------------------------------------------------------------------
set +e
evidence_result="$(python3 - "$ORCHESTRATE_DIR" "$LAYER1_EVIDENCE" "$CONFINEMENT_EVIDENCE" "$HARNESS" <<'PY'
import importlib.util
import sys
from pathlib import Path


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _check() -> str:
    orchestrate_dir, layer1_arg, confinement_arg, harness = sys.argv[1:5]
    orchestrate_path = Path(orchestrate_dir)
    sys.path.insert(0, str(orchestrate_path))

    prereq = _load("_seat_launcher_prereq", orchestrate_path / "managed_hook_prereq.py")
    builder = _load("_seat_launcher_builder", orchestrate_path / "codex_builder_launcher.py")

    layer1_path = (
        Path(layer1_arg).expanduser()
        if layer1_arg
        else Path(prereq.LAYER1_EVIDENCE).expanduser()
    )
    reason = prereq._layer1_evidence_failure(layer1_path, None)
    if reason:
        return reason

    try:
        builder._validate_confinement_evidence(Path(confinement_arg).expanduser(), harness)
    except builder.Refusal as exc:
        return str(exc)

    return "ok"


try:
    print(_check())
except Exception as exc:  # bad --toolkit-root or a corrupt sibling module
    print(f"evidence_precheck_error:{type(exc).__name__}")
    sys.exit(1)
PY
)"
evidence_rc=$?
set -e

if [ "$evidence_rc" -ne 0 ]; then
  echo "refuse_seat_launch: evidence_precheck_error" >&2
  exit 2
fi
if [ "$evidence_result" != "ok" ]; then
  echo "refuse_seat_launch: $evidence_result" >&2
  exit 2
fi

# ---------------------------------------------------------------------------
# 4. spawn_ledger.py chain step — best-effort, see header "Ledger step".
# ---------------------------------------------------------------------------
mkdir -p "$LEDGER_SCRATCH"
if ! python3 "$LEDGER_SCRIPT_OVERRIDE" --scratch "$LEDGER_SCRATCH" --label "$LEDGER_LABEL"; then
  echo "${SEAT_LAUNCHER_SELF}: spawn_ledger.py step did not complete (non-fatal, evidence already verified fresh)" >&2
fi

# ---------------------------------------------------------------------------
# 5. Evidence-gated builder launch.
# ---------------------------------------------------------------------------
builder_args=(
  --harness "$HARNESS"
  --unattended
  --confinement-evidence "$CONFINEMENT_EVIDENCE"
  --worktree "$WORKTREE"
  --state "$STATE"
  --control "$CONTROL"
  --schema "$SCHEMA"
  --result "$RESULT"
  --tier "$TIER"
  --brief "$BRIEF"
)
if [ -n "$RUNNING_ARGV_JSON" ]; then
  builder_args+=(--running-argv-json "$RUNNING_ARGV_JSON")
fi
if [ -n "$PREREQ_PATH" ]; then
  builder_args+=(--prereq-path "$PREREQ_PATH")
fi

# Clear any previous result before starting a new run.
rm -f "$RESULT"
builder_pid=""
interrupted=""
forward_builder_signal() {
  interrupted="$1"
  if [ -n "$builder_pid" ]; then
    kill -s "$1" "$builder_pid" 2>/dev/null || :
  fi
}
trap 'forward_builder_signal TERM' TERM
trap 'forward_builder_signal TERM' INT

builder_rc=0
python3 "$BUILDER_LAUNCHER" "${builder_args[@]}" &
builder_pid=$!
wait "$builder_pid" || builder_rc=$?
if [ -n "$interrupted" ]; then
  builder_rc=0
  wait "$builder_pid" || builder_rc=$?
fi
trap - TERM INT
if [ "$builder_rc" -ne 0 ]; then
  exit "$builder_rc"
fi
result_rc=0
result_token=$(python3 -I "$TOOLKIT_ROOT/scripts/lane_result.py" --check-structured-result "$RESULT") || result_rc=$?
if [ "$result_rc" -ne 0 ]; then
  echo "refuse_seat_launch: ${result_token:-lane_return_unverifiable}" >&2
  exit "$result_rc"
fi
exit 0
