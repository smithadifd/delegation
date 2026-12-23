#!/usr/bin/env bash
# Type into a pane only after the shared prompt detector reports a clear capture.
set -u

cmux_bin=cmux
require_idle=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --cmux)
      [ "$#" -ge 2 ] || {
        printf 'Usage: safe-send.sh [--cmux <bin>] [--require-idle] {workspace|surface}:<n>|{workspace|surface}-id:<uuid> "<message>"\n' >&2
        exit 2
      }
      cmux_bin="$2"
      shift 2
      ;;
    --require-idle)
      require_idle=1
      shift
      ;;
    *) break ;;
  esac
done
if [ "$#" -ne 2 ]; then
  printf 'Usage: safe-send.sh [--cmux <bin>] [--require-idle] {workspace|surface}:<n>|{workspace|surface}-id:<uuid> "<message>"\n' >&2
  exit 2
fi

target="$1"
message="$2"
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

# `cmux send` returns before Claude Code has drawn the typed text, so the
# first read after the send can still show the empty input row (sampled on an
# idle, unselected pane: the text appeared 64 to 126 ms after the send
# returned). Only "typed text not visible" (detector exit 6) earns another
# read of the same full check: reads start within RECHECK_WINDOW_SECONDS of
# the first and number at most RECHECK_MAX_READS. Every other outcome ends at
# once. Reads may repeat; the text is typed once and Enter is pressed at most
# once, only after one read passes the whole check.
RECHECK_WINDOW_SECONDS=3
RECHECK_INTERVAL_SECONDS=0.25
RECHECK_MAX_READS=12

# A short ref (workspace:<n>, surface:<n>) is passed to cmux as written. A
# UUID target (workspace-id:<uuid>, surface-id:<uuid>) is passed as the bare
# UUID, which cmux never reuses for another workspace or surface.
cmux_target="$target"
if [[ "$target" =~ ^(workspace|surface)-id:([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})$ ]]; then
  cmux_target="${BASH_REMATCH[2]}"
elif [[ ! "$target" =~ ^(workspace|surface):[0-9]+$ ]]; then
  printf 'safe_send_refused_target: target must be workspace:<n>, surface:<n>, workspace-id:<uuid> or surface-id:<uuid>; nothing typed\n' >&2
  exit 2
fi

if ! python3 "$script_dir/watch-pane-prompt.py" --check-message="$message"; then
  printf 'safe_send_refused_message: message may act as an interactive choice or cannot be verified exactly; nothing typed\n' >&2
  exit 7
fi

target_option=--workspace
[[ "$target" == surface* ]] && target_option=--surface

check_args=(--check-only --cmux "$cmux_bin" "$target_option" "$cmux_target")
[ "$require_idle" -eq 0 ] || check_args+=(--require-idle)
python3 "$script_dir/watch-pane-prompt.py" "${check_args[@]}" >/dev/null 2>&1
check_rc=$?
case "$check_rc" in
  0) ;;
  3)
    printf 'safe_send_refused_prompt: %s is showing an interactive prompt; nothing typed\n' "$target" >&2
    exit 3
    ;;
  4)
    printf 'safe_send_refused_capture: could not capture %s; nothing typed\n' "$target" >&2
    exit 4
    ;;
  8)
    printf 'safe_send_refused_not_idle: %s is not at an empty top-level input; nothing typed\n' "$target" >&2
    exit 8
    ;;
  *)
    printf 'safe_send_refused_check: prompt check failed for %s; nothing typed\n' "$target" >&2
    exit 5
    ;;
esac

# A transport failure gets its own exit status, so a cmux exit code never
# reads as one of the statuses above (8 is reserved for "not idle; nothing
# typed").
if ! "$cmux_bin" send "$target_option" "$cmux_target" -- "$message" >/dev/null; then
  printf 'safe_send_failed_send: cmux send to %s failed; text may be partly typed; Enter not pressed\n' "$target" >&2
  exit 10
fi

recheck_args=(--check-only --cmux "$cmux_bin" "$target_option" "$cmux_target" --expect-input="$message")
[ "$require_idle" -eq 0 ] || recheck_args+=(--require-idle)
# SECONDS counts whole seconds, so the window is more than WINDOW-1 seconds
# and at most WINDOW seconds long.
recheck_deadline=$((SECONDS + RECHECK_WINDOW_SECONDS))
recheck_reads=0
while :; do
  check_detail=$(python3 "$script_dir/watch-pane-prompt.py" "${recheck_args[@]}" 2>&1 >/dev/null)
  check_rc=$?
  recheck_reads=$((recheck_reads + 1))
  [ "$check_rc" -eq 6 ] || break
  [ "$recheck_reads" -lt "$RECHECK_MAX_READS" ] || break
  [ "$SECONDS" -lt "$recheck_deadline" ] || break
  sleep "$RECHECK_INTERVAL_SECONDS" || break
done
case "$check_rc" in
  0) ;;
  8)
    printf 'safe_send_refused_busy_after_send: %s became busy after text was typed; typed text left unsubmitted in the input; Enter not pressed\n' "$target" >&2
    exit 9
    ;;
  3)
    printf 'safe_send_refused_prompt_after_send: %s showed an interactive prompt after text was typed; Enter not pressed\n' "$target" >&2
    exit 3
    ;;
  4)
    printf 'safe_send_refused_capture_after_send: could not recapture %s after text was typed; Enter not pressed\n' "$target" >&2
    exit 4
    ;;
  6)
    printf 'safe_send_refused_input_unconfirmed: %s; typed text was not visible on %s input line after %s reads; Enter not pressed\n' "$check_detail" "$target" "$recheck_reads" >&2
    exit 6
    ;;
  *)
    printf 'safe_send_refused_recheck: prompt re-check failed for %s; Enter not pressed\n' "$target" >&2
    exit 5
    ;;
esac

if ! "$cmux_bin" send-key "$target_option" "$cmux_target" Enter >/dev/null; then
  printf 'safe_send_failed_enter: cmux send-key Enter to %s failed; text typed; Enter may not have been submitted\n' "$target" >&2
  exit 11
fi
printf 'sent %s\n' "$target"
