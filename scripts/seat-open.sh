#!/usr/bin/env bash
# scripts/seat-open.sh — one-call seat-open preflight.
#
# Pulls foundry and claude-toolkit (`git pull --ff-only`), reports live-wrapper
# changes in HEAD..@{upstream} (launchd-kit/ and *.plist), prints meters,
# the model-routing Per-role seat table excerpt and the managed-hook
# prereq_state line.
#
# A failed step is named (step, exit code, first error line) and the script
# continues. Exit 1 if any step failed, 2 for usage. Writes nothing beyond
# the two clones' normal pull.
set -u

usage() {
  printf 'usage: seat-open.sh [--foundry DIR] [--toolkit DIR] [--harness claude|omp]\n' >&2
  exit 2
}

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
TOOLKIT=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
FOUNDRY=${HARNESS_ROOT-}
HARNESS=claude

while [ $# -gt 0 ]; do
  case $1 in
    --foundry)
      [ $# -ge 2 ] || usage
      FOUNDRY=$2
      shift 2
      ;;
    --toolkit)
      [ $# -ge 2 ] || usage
      TOOLKIT=$2
      shift 2
      ;;
    --harness)
      [ $# -ge 2 ] || usage
      HARNESS=$2
      shift 2
      ;;
    -h|--help)
      usage
      ;;
    *)
      usage
      ;;
  esac
done

case $HARNESS in
  claude|omp) ;;
  *) usage ;;
esac

if [ -n "$FOUNDRY" ]; then
  if [ -d "$FOUNDRY" ]; then
    FOUNDRY=$(CDPATH= cd -- "$FOUNDRY" && pwd) || FOUNDRY=
  fi
  case $FOUNDRY in
    /*)
      export HARNESS_ROOT="$FOUNDRY"
      ;;
  esac
fi

SEAT_OPEN_FAILED=0
WORK=$(mktemp -d "${TMPDIR:-/tmp}/seat-open.XXXXXX") || exit 1
OUT=$WORK/out
ERR=$WORK/err
cleanup() {
  rm -f "$OUT" "$ERR"
  rmdir "$WORK" 2>/dev/null || :
}
trap cleanup EXIT

first_error_line() {
  awk 'NF { sub(/\r$/, ""); print; exit }' "$1" 2>/dev/null
}

record_fail() {
  local step=$1 rc=$2 errfile=$3 line
  line=$(first_error_line "$errfile")
  [ -n "$line" ] || line="no error output"
  printf '%s: fail exit=%s: %s\n' "$step" "$rc" "$line"
  SEAT_OPEN_FAILED=1
}

is_live_wrapper() {
  case $1 in
    launchd-kit/*|*.plist) return 0 ;;
  esac
  return 1
}

print_live_wrappers() {
  local label=$1 namesfile=$2 path live
  live=
  while IFS= read -r path || [ -n "$path" ]; do
    [ -n "$path" ] || continue
    if is_live_wrapper "$path"; then
      if [ -n "$live" ]; then
        live="$live $path"
      else
        live=$path
      fi
    fi
  done < "$namesfile"
  [ -n "$live" ] || live=none
  printf 'live-wrappers %s: %s\n' "$label" "$live"
}

pull_repo() {
  local label=$1 dir=$2 step live_step rc
  step="pull $label"
  live_step="live-wrappers $label"

  if [ -z "$dir" ]; then
    printf '%s: fail exit=2: root unset (set --foundry/--toolkit or HARNESS_ROOT)\n' "$step"
    printf '%s: none\n' "$live_step"
    SEAT_OPEN_FAILED=1
    return
  fi
  if [ ! -d "$dir" ]; then
    printf '%s: fail exit=2: directory missing: %s\n' "$step" "$dir"
    printf '%s: none\n' "$live_step"
    SEAT_OPEN_FAILED=1
    return
  fi

  GIT_TERMINAL_PROMPT=0 git -C "$dir" fetch origin >"$OUT" 2>"$ERR"
  rc=$?
  if [ "$rc" -ne 0 ]; then
    record_fail "$step" "$rc" "$ERR"
    printf '%s: none\n' "$live_step"
    return
  fi

  GIT_TERMINAL_PROMPT=0 git -C "$dir" diff --name-only 'HEAD..@{upstream}' >"$OUT" 2>"$ERR"
  rc=$?
  if [ "$rc" -ne 0 ]; then
    record_fail "$live_step" "$rc" "$ERR"
  else
    print_live_wrappers "$label" "$OUT"
  fi

  GIT_TERMINAL_PROMPT=0 git -C "$dir" pull --ff-only >"$OUT" 2>"$ERR"
  rc=$?
  if [ "$rc" -ne 0 ]; then
    record_fail "$step" "$rc" "$ERR"
  else
    printf '%s: ok\n' "$step"
  fi
}

print_model_routing() {
  local routing=$1 rc
  if [ -z "${FOUNDRY}" ]; then
    printf 'model-routing: fail exit=2: missing file: standards/model-routing.md\n'
    SEAT_OPEN_FAILED=1
    return
  fi
  if [ ! -f "$routing" ]; then
    printf 'model-routing: fail exit=2: missing file: %s\n' "$routing"
    SEAT_OPEN_FAILED=1
    return
  fi
  awk '
    /^##+ Per-role seat table/ { in_sec=1; next }
    in_sec && /^##/ { in_sec=0 }
    in_sec && /\*\*Current state/ {
      if (seen_cur) next
      seen_cur=1
      cur=1
    }
    cur {
      if ($0 ~ /^Every id below/ || $0 ~ /^\| Role/ || $0 ~ /^### /) { cur=0 }
      else print
    }
    /\*\*Home second-family lane/ { print }
  ' "$routing" >"$OUT" 2>"$ERR"
  rc=$?
  if [ "$rc" -ne 0 ]; then
    record_fail "model-routing" "$rc" "$ERR"
    return
  fi
  if ! grep -q "Current state" "$OUT" || ! grep -q "Home second-family lane" "$OUT"; then
    printf 'model-routing: fail exit=1: Current state or Home second-family lane missing\n'
    SEAT_OPEN_FAILED=1
    return
  fi
  printf 'model-routing:\n'
  cat "$OUT"
}

run_python() {
  local step=$1 script=$2
  shift 2
  local rc
  : >"$OUT"
  : >"$ERR"
  if [ ! -f "$script" ]; then
    printf '%s: fail exit=2: missing file: %s\n' "$step" "$script"
    SEAT_OPEN_FAILED=1
    return 1
  fi
  python3 "$script" "$@" >"$OUT" 2>"$ERR"
  rc=$?
  if [ "$rc" -ne 0 ]; then
    if [ -s "$OUT" ]; then
      cat "$OUT"
    fi
    record_fail "$step" "$rc" "$ERR"
    return 1
  fi
  return 0
}

printf 'seat-open\n'
pull_repo foundry "$FOUNDRY"
pull_repo toolkit "$TOOLKIT"

if run_python meters "$TOOLKIT/scripts/lanes/meter_board.py"; then
  printf 'meters:\n'
  cat "$OUT"
fi

print_model_routing "$FOUNDRY/standards/model-routing.md"

if [ "$HARNESS" = omp ]; then
  : >"$OUT"
  printf 'managed-hook: fail exit=2: OMP preflight has no live --running-argv-json\n'
  SEAT_OPEN_FAILED=1
else
  if run_python managed-hook "$TOOLKIT/skills/orchestrate/managed_hook_prereq.py" --harness "$HARNESS"; then
    cat "$OUT"
  fi
fi
if [ -f "$OUT" ] && grep -q '^prereq_state:' "$OUT"; then
  :
else
  printf 'managed-hook: fail exit=1: prereq_state line missing\n'
  SEAT_OPEN_FAILED=1
fi

if [ "$SEAT_OPEN_FAILED" -ne 0 ]; then
  exit 1
fi
exit 0
