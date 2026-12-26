#!/usr/bin/env bash
# pool-gate.sh — per-pool spawn cap and detached execution (CE1)
# Usage: pool-gate.sh <pool> [--cap N] [--log <file> | --queued-stderr <label>] [--wait] [--wait-max <secs>] [--drop-tool-updates] [--deadline <secs>] -- <cmd...>
#        pool-gate.sh --print-pattern <pool>
# --drop-tool-updates (only with --wait): the command's stdout reaches this
# script's stdout and the log without its tool_execution_update event lines;
# stderr is untouched. A filter that fails ends the run with exit 70.
# --queued-stderr labels the already-open fd 2; the queue owns both sinks.
# Env: POOL_GATE_PGREP_PATTERN_PREFIX — optional test seam; ANDed into the
# pgrep pattern as <prefix>.*<pool-pattern>. Unset in production.
#      POOL_GATE_WAIT_INTERVAL — seconds between --wait census reads (default 45).
set -euo pipefail
if [ "$#" -eq 1 ] && [ "$1" = "--help" ]; then
  printf '%s\n' \
    'Usage: pool-gate.sh <pool> [--cap N] [--log <file> | --queued-stderr <label>] [--wait] [--wait-max <secs>] [--drop-tool-updates] [--deadline <secs>] -- <cmd...>' \
    '       --queued-stderr requires --wait --drop-tool-updates and writes no log.' \
    '       pool-gate.sh --print-pattern <pool>' \
    'Limit concurrent pool spawns; run the command detached, or wait with --wait.'
  exit 0
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

ENGINE_FACADE="$SCRIPT_DIR/lane_engine_identity.py"

# Ask the second-family engine one Q question through the identity facade's
# own main(). Prints its output with stderr folded in: on success one JSON
# answer line, on refusal its one-line "lane_engine: <token>: <detail>".
# Returns the facade's status. The question's text travels on stdin, never in
# argv: a candidate's command line in this helper's argv would match the pool
# pattern in a concurrent gate's census and count as a holder there. The
# request is built by the JSON encoder in the same Python process as the facade
# call, never by shell quoting. Text that is not valid UTF-8 is never sent: the
# helper returns 3 with no output and no facade call.
engine_question() {
  local operation="$1" field="$2" value="$3"
  printf '%s' "$value" | python3 -I -c '
import importlib.util, json, sys
path, operation, field = sys.argv[1:]
value = sys.stdin.buffer.read().decode("utf-8", "surrogateescape")
try:
    value.encode("utf-8")
except UnicodeEncodeError:
    sys.exit(3)
spec = importlib.util.spec_from_file_location("_pool_gate_engine_facade", path)
facade = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = facade
spec.loader.exec_module(facade)
sys.exit(facade.main(["engine", "Q", operation, "--request-json", json.dumps({field: value})]))
' "$ENGINE_FACADE" "$operation" "$field" 2>&1
}

# Pool name to process pattern. claude is this toolkit's own runtime and stays
# local. Every other pool's pattern is the engine's Q pattern answer, whose
# accepted grammar is exactly one line {"pool":"<pool>","pattern":"<text>"},
# the requested pool echoed, and <text> nonempty with no quote or backslash.
# A refusal relays the facade's line on stderr; an answer outside the grammar
# refuses as "engine pattern answer invalid". Either returns 1.
pool_pattern() {
  local pool_name="$1" answer prefix suffix pattern_text
  if [ "$pool_name" = claude ]; then
    printf '%s\n' 'claude -p'
    return 0
  fi
  if ! answer=$(engine_question pattern pool "$pool_name"); then
    printf '%s\n' "$answer" >&2
    return 1
  fi
  prefix="{\"pool\":\"${pool_name}\",\"pattern\":\""
  suffix='"}'
  pattern_text=""
  case "$answer" in
    "$prefix"*"$suffix")
      pattern_text=${answer#"$prefix"}
      pattern_text=${pattern_text%"$suffix"}
      ;;
  esac
  case "$pattern_text" in
    ''|*'"'*|*'\'*|*$'\n'*)
      echo "pool-gate: engine pattern answer invalid: $answer" >&2
      return 1
      ;;
  esac
  printf '%s\n' "$pattern_text"
}

# Any pool name that is not one nonempty token without whitespace is a usage
# error. The name's meaning is the engine's, except claude, which stays local.
require_pool_token() {
  case "$1" in
    ''|*[[:space:]]*) usage_error "pool name must be one nonempty token without whitespace" ;;
  esac
}

usage_error() {
  echo "error: $1" >&2
  echo "usage: pool-gate.sh <pool> [--cap N] [--log <file> | --queued-stderr <label>] [--wait] [--wait-max <secs>] [--drop-tool-updates] [--deadline <secs>] -- <cmd...>" >&2
  echo "       pool-gate.sh --print-pattern <pool>" >&2
  exit 2
}

resolve_timeout() {
  local gtimeout_bin
  if [ -x /opt/homebrew/bin/timeout ]; then
    printf '%s\n' /opt/homebrew/bin/timeout
    return 0
  fi
  if [ -x /usr/local/bin/timeout ]; then
    printf '%s\n' /usr/local/bin/timeout
    return 0
  fi
  if command -v timeout >/dev/null 2>&1; then
    command -v timeout
    return 0
  fi
  # GNU coreutils can install timeout only as gtimeout. It is checked last, so a
  # host with any timeout above resolves exactly as before. Only an absolute
  # path to an executable regular file found by the PATH search counts: type -P
  # never returns a function, alias or builtin, and a relative PATH entry or a
  # directory falls through to the refusal.
  gtimeout_bin=$(type -P gtimeout 2>/dev/null || true)
  case "$gtimeout_bin" in
    /*)
      if [ -f "$gtimeout_bin" ] && [ -x "$gtimeout_bin" ]; then
        printf '%s\n' "$gtimeout_bin"
        return 0
      fi
      ;;
  esac
  usage_error "timeout not found (expected /opt/homebrew/bin/timeout or timeout on PATH)"
}

# Read a matched pid's argv into POOL_GATE_CMD. Returns 1 when the pid
# vanished (kill -0 fails), so the caller skips it. When ps returns nothing
# for a pid that is still alive, enumeration cannot be trusted: refuse with
# the same exit 1 as a pgrep failure rather than silently dropping a holder.
read_holder_cmd() {
  local pid="$1"
  POOL_GATE_CMD=$(ps -p "$pid" -o command= 2>/dev/null || true)
  [ -n "$POOL_GATE_CMD" ] && return 0
  if kill -0 "$pid" 2>/dev/null; then
    echo "error: failed to enumerate processes for pool (ps could not read pid $pid)" >&2
    exit 1
  fi
  return 1
}

# Set CANDIDATE_WRAPPER to 1 or 0 from the engine's Q wrapper answer for one
# candidate's command line; asked once per candidate pid per census. Accepted
# grammar: exactly {"is_wrapper":true} or {"is_wrapper":false}. Recognizing a
# wrapper is second-family knowledge, so the claude pool asks no engine and
# every matching ancestor stays a holder: that can only overcount. A command
# line that is not valid UTF-8 is never sent and is not a wrapper, so its
# holder stays. Any refusal or answer outside the grammar fails closed with
# exit 1, as an enumeration failure does.
candidate_is_wrapper() {
  local pid="$1" command_line="$2" answer status=0
  if [ "$pool" = claude ]; then
    CANDIDATE_WRAPPER=0
    return 0
  fi
  answer=$(engine_question wrapper command "$command_line") || status=$?
  if [ "$status" -eq 3 ]; then
    CANDIDATE_WRAPPER=0
    return 0
  fi
  if [ "$status" -eq 0 ]; then
    case "$answer" in
      '{"is_wrapper":true}') CANDIDATE_WRAPPER=1; return 0 ;;
      '{"is_wrapper":false}') CANDIDATE_WRAPPER=0; return 0 ;;
    esac
  fi
  printf '%s\n' "$answer" >&2
  echo "error: failed to enumerate processes for pool (no wrapper answer for pid $pid)" >&2
  exit 1
}

# Collect live PIDs matching the pool pattern, excluding this script's PID
# and any process whose argv0 is timeout, gtimeout, or pool-gate.sh. A
# --wait launch leaves the gate and timeout alive with the pool pattern on
# their command lines; dropping those argv0s keeps one lane as one holder.
# Also drop a timeout wrapper when its child is already in the process list
# (detached path). Finally, drop a candidate the engine names a sandbox wrapper
# when a matching descendant exists, so wrapper plus child is one holder.
#
# When POOL_GATE_PGREP_PATTERN_PREFIX is set, AND it into the pgrep pattern
# so only argv that also contain the prefix are counted. The prefix must
# appear before the pool pattern in the command line. Leave unset in
# production so the bare pool pattern is used unchanged.
list_pool_pids() {
  local pattern="$1"
  local pid cmd pids=""
  local listed pgrep_rc=0
  local comm argv0 other ppid has_child
  local candidate ancestor descendant current depth chain_ok is_dropped index seen
  local raw_pids=() candidate_pids=() candidate_wrappers=() chain_drops=() dropped_pids=()
  if [ -n "${POOL_GATE_PGREP_PATTERN_PREFIX:-}" ]; then
    pattern="${POOL_GATE_PGREP_PATTERN_PREFIX}.*${pattern}"
  fi
  listed=$(pgrep -f "$pattern" 2>/dev/null) || pgrep_rc=$?
  if [ "$pgrep_rc" -gt 1 ]; then
    echo "error: failed to enumerate processes for pool (pgrep exited $pgrep_rc)" >&2
    exit 1
  fi
  for pid in $listed; do
    case "$pid" in
      ''|*[!0-9]*) continue ;;
    esac
    [ "$pid" = "$$" ] && continue
    read_holder_cmd "$pid" || continue
    cmd="$POOL_GATE_CMD"
    case "$cmd" in
      *pool-gate.sh*) continue ;;
    esac
    comm=$(ps -p "$pid" -o comm= 2>/dev/null | tr -d '[:space:]')
    case "$comm" in
      timeout|gtimeout|pool-gate.sh) continue ;;
    esac
    argv0=${cmd%% *}
    argv0=${argv0##*/}
    case "$argv0" in
      timeout|gtimeout|pool-gate.sh) continue ;;
    esac
    raw_pids+=("$pid")
  done

  for pid in "${raw_pids[@]+"${raw_pids[@]}"}"; do
    [ -n "$pid" ] || continue
    read_holder_cmd "$pid" || continue
    cmd="$POOL_GATE_CMD"
    case "$cmd" in
      *timeout\ [0-9]*|*/timeout\ [0-9]*)
        has_child=0
        for other in "${raw_pids[@]+"${raw_pids[@]}"}"; do
          [ "$other" = "$pid" ] && continue
          ppid=$(ps -p "$other" -o ppid= 2>/dev/null | tr -d '[:space:]' || true)
          if [ "$ppid" = "$pid" ]; then
            has_child=1
            break
          fi
        done
        if [ "$has_child" -eq 1 ]; then
          continue
        fi
        ;;
    esac
    candidate_is_wrapper "$pid" "$cmd"
    candidate_pids+=("$pid")
    candidate_wrappers+=("$CANDIDATE_WRAPPER")
  done

  # For each candidate leaf, walk its ancestors and remember any other
  # candidates in that chain. Commit those drops only when the walk ended by
  # reaching a parent PID of 1 or less. Reaching the 16-step bound, meeting a
  # PID twice, or a failed/empty ps read commits none, so an incomplete walk
  # over-counts.
  for descendant in "${candidate_pids[@]+"${candidate_pids[@]}"}"; do
    current="$descendant"
    depth=0
    chain_ok=1
    chain_drops=()
    seen=" $descendant "
    while [ "$current" -gt 1 ]; do
      ppid=$(ps -p "$current" -o ppid= 2>/dev/null | tr -d '[:space:]' || true)
      case "$ppid" in
        ''|*[!0-9]*)
          chain_ok=0
          break
          ;;
      esac
      [ "$ppid" -gt 1 ] || break
      case "$seen" in
        *" $ppid "*)
          chain_ok=0
          break
          ;;
      esac
      seen="$seen$ppid "
      index=0
      for ancestor in "${candidate_pids[@]+"${candidate_pids[@]}"}"; do
        # Only a sandbox wrapper collapses into its matching descendant; any
        # other matching ancestor (a second real lane) stays a holder.
        if [ "$ancestor" != "$descendant" ] && [ "$ancestor" = "$ppid" ] \
          && [ "${candidate_wrappers[$index]}" = 1 ]; then
          chain_drops+=("$ancestor")
        fi
        index=$((index + 1))
      done
      current="$ppid"
      depth=$((depth + 1))
      if [ "$depth" -ge 16 ]; then
        chain_ok=0
        break
      fi
    done
    if [ "$chain_ok" -eq 1 ]; then
      for candidate in "${chain_drops[@]+"${chain_drops[@]}"}"; do
        is_dropped=0
        for ancestor in "${dropped_pids[@]+"${dropped_pids[@]}"}"; do
          [ "$ancestor" = "$candidate" ] && is_dropped=1
        done
        [ "$is_dropped" -eq 1 ] || dropped_pids+=("$candidate")
      done
    fi
  done

  for pid in "${candidate_pids[@]+"${candidate_pids[@]}"}"; do
    is_dropped=0
    for candidate in "${dropped_pids[@]+"${dropped_pids[@]}"}"; do
      [ "$candidate" = "$pid" ] && is_dropped=1
    done
    [ "$is_dropped" -eq 1 ] && continue
    if [ -z "$pids" ]; then
      pids="$pid"
    else
      pids="$pids $pid"
    fi
  done
  printf '%s\n' "$pids"
}

# Ask the engine for the pool's pattern again. A refusal, or an answer that is
# not the pattern the census used, ends the run with exit 2 before any spawn.
# Nothing is cached across a wait.
recheck_pattern() {
  local fresh
  fresh=$(pool_pattern "$pool") || exit 2
  if [ "$fresh" != "$pattern" ]; then
    echo "pool-gate: pool_gate_pattern_changed: the pattern for pool ${pool} changed since the census began" >&2
    exit 2
  fi
}

# The --drop-tool-updates filter. It copies stdin to stdout line by line,
# flushing each, and drops a line only when it ends in a newline and parses,
# decoded as UTF-8, as one JSON object whose top-level type is exactly
# tool_execution_update. Every other line is written as it was read, an
# unterminated last line included. This text travels in argv, so it must never
# contain a pool pattern: the census reads command lines.
update_event_filter='
import json, sys
out = sys.stdout.buffer
for line in iter(sys.stdin.buffer.readline, b""):
    if line.endswith(b"\n"):
        try:
            event = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            event = None
        if isinstance(event, dict) and event.get("type") == "tool_execution_update":
            continue
    out.write(line)
    out.flush()
'

if [ $# -lt 1 ]; then
  usage_error "pool name required"
fi

if [ "$1" = "--print-pattern" ]; then
  [ $# -ge 2 ] || usage_error "--print-pattern requires a pool name"
  require_pool_token "$2"
  # A refusal has already printed the facade's one line on stderr.
  pattern=$(pool_pattern "$2") || exit 2
  printf '%s\n' "$pattern"
  exit 0
fi

pool="$1"
shift
require_pool_token "$pool"

# A refusal has already printed the facade's one line on stderr.
pattern=$(pool_pattern "$pool") || exit 2

cap=2
log_file=""
log_given=0
queued_stderr=""
wait_mode=0
wait_max=5400
wait_max_set=0
drop_updates=0
deadline=1800

while [ $# -gt 0 ]; do
  case "$1" in
    --cap)
      [ $# -ge 2 ] || usage_error "--cap requires an argument"
      cap="$2"
      case "$cap" in
        ''|*[!0-9]*) usage_error "--cap must be a non-negative integer" ;;
      esac
      shift 2
      ;;
    --log)
      [ $# -ge 2 ] || usage_error "--log requires an argument"
      log_file="$2"
      log_given=1
      shift 2
      ;;
    --queued-stderr)
      [ -z "$queued_stderr" ] && [ -n "${2:-}" ] || usage_error "--queued-stderr requires one nonempty label"
      queued_stderr="$2"
      shift 2
      ;;
    --wait)
      wait_mode=1
      shift
      ;;
    --drop-tool-updates)
      drop_updates=1
      shift
      ;;
    --wait-max)
      [ $# -ge 2 ] || usage_error "--wait-max requires an argument"
      wait_max="$2"
      wait_max_set=1
      case "$wait_max" in
        ''|*[!0-9]*) usage_error "--wait-max must be a positive integer" ;;
      esac
      if [ "$wait_max" -eq 0 ]; then
        usage_error "--wait-max must be a positive integer"
      fi
      shift 2
      ;;
    --deadline)
      [ $# -ge 2 ] || usage_error "--deadline requires an argument"
      deadline="$2"
      case "$deadline" in
        ''|*[!0-9]*) usage_error "--deadline must be an integer from 300 to 7200" ;;
      esac
      # Strip leading zeros to a canonical decimal so 0800 is 800, not
      # octal. An all-zero string becomes 0, which the range check refuses.
      # Length at most 4 digits (ceiling 7200) on the canonical value so
      # an oversized digit string cannot overflow Bash integers.
      deadline="${deadline#"${deadline%%[!0]*}"}"
      if [ -z "$deadline" ]; then
        deadline=0
      fi
      if [ "${#deadline}" -gt 4 ]; then
        usage_error "--deadline must be an integer from 300 to 7200"
      fi
      if [ "$deadline" -lt 300 ] || [ "$deadline" -gt 7200 ]; then
        usage_error "--deadline must be an integer from 300 to 7200"
      fi
      shift 2
      ;;
    --)
      shift
      break
      ;;
    *)
      usage_error "unexpected option: $1"
      ;;
  esac
done

if [ $# -lt 1 ]; then
  usage_error "command required after --"
fi
if [ "$wait_max_set" -eq 1 ] && [ "$wait_mode" -eq 0 ]; then
  usage_error "--wait-max requires --wait"
fi
if [ "$drop_updates" -eq 1 ] && [ "$wait_mode" -eq 0 ]; then
  usage_error "--drop-tool-updates requires --wait"
fi
if [ -n "$queued_stderr" ] && { [ "$log_given" = 1 ] || [ "$wait_mode" != 1 ] || [ "$drop_updates" != 1 ]; }; then
  usage_error "--queued-stderr requires --wait --drop-tool-updates without --log"
fi

wait_interval="${POOL_GATE_WAIT_INTERVAL:-45}"
if [ "$wait_mode" -eq 1 ]; then
  case "$wait_interval" in
    ''|*[!0-9]*) usage_error "POOL_GATE_WAIT_INTERVAL must be a positive integer" ;;
  esac
  if [ "$wait_interval" -eq 0 ]; then
    usage_error "POOL_GATE_WAIT_INTERVAL must be a positive integer"
  fi
fi


if [ -z "$queued_stderr" ] && [ -z "$log_file" ]; then
  log_file="/tmp/pool-gate-${pool}-$$.log"
fi

pids=$(list_pool_pids "$pattern")
count=0
for _pid in $pids; do
  count=$((count + 1))
done

if [ "$count" -ge "$cap" ]; then
  if [ "$wait_mode" -eq 0 ]; then
    echo "refusing spawn on ${pool}: cap ${cap} reached (running pids: ${pids})" >&2
    exit 75
  fi
  started=$(date +%s)
  while [ "$count" -ge "$cap" ]; do
    now=$(date +%s)
    elapsed=$((now - started))
    remaining=$((wait_max - elapsed))
    if [ "$remaining" -le 0 ]; then
      echo "pool-gate: cap ${cap} reached — waited ${elapsed}s, giving up (exit 75) (running pids: ${pids})" >&2
      exit 75
    fi
    sleep_for="$wait_interval"
    if [ "$sleep_for" -gt "$remaining" ]; then
      sleep_for="$remaining"
    fi
    sleep "$sleep_for"
    recheck_pattern
    pids=$(list_pool_pids "$pattern")
    count=0
    for _pid in $pids; do
      count=$((count + 1))
    done
  done
fi

# The engine is asked once more just before the spawn, as its own check: a
# changed pattern or any refusal ends the run before the log is touched.
recheck_pattern

timeout_bin=$(resolve_timeout)

if [ -n "$queued_stderr" ]; then
  # Keep a reader in the gate group for each pipe. The command may close
  # stdout while a descendant in timeout's group still holds stderr.
  set +e
  {
    exec 3>&1
    {
      "$timeout_bin" "$deadline" "$@" 2>&1 1>&3 3>&- &
      pid=$!
      exec 3>&-
      rc=0
      echo "pid=${pid} log=${queued_stderr}" >&2 || rc=70
      wait "$pid" || { status=$?; [ "$rc" = 70 ] || rc=$status; }
      exit "$rc"
    } | cat 3>&- >&2
    nested=("${PIPESTATUS[@]}")
    [ "${nested[1]}" = 0 ] || exit 70
    exit "${nested[0]}"
  } | python3 -I -B -c "$update_event_filter"
  statuses=("${PIPESTATUS[@]}")
  if [ "${statuses[1]}" -ne 0 ]; then
    echo "pool-gate: pool_gate_filter_failed: the update-event filter exited ${statuses[1]}; the lane output is not trusted" >&2
    exit 70
  fi
  exit "${statuses[0]}"
fi

if [ "$wait_mode" -eq 1 ]; then
  : >"$log_file"
  if [ "$drop_updates" -eq 1 ]; then
    # Only stdout is filtered. The command, the filter and tee are stages of one
    # pipeline, not process substitutions, so this shell waits for the filter
    # and reads its status (bash 3.2 cannot wait for a process substitution).
    set +e
    {
      "$timeout_bin" "$deadline" "$@" 2> >(tee -a "$log_file" >&2) &
      pid=$!
      echo "pid=${pid} log=${log_file}" >&2
      rc=0
      wait "$pid" || rc=$?
      wait || true
      exit "$rc"
    } | python3 -I -c "$update_event_filter" | tee -a "$log_file"
    statuses=("${PIPESTATUS[@]}")
    set -e
    # A failed filter may have lost output, even after it passed a terminal
    # event on, so it outranks the command's status.
    if [ "${statuses[1]}" -ne 0 ]; then
      echo "pool-gate: pool_gate_filter_failed: the update-event filter exited ${statuses[1]}; the lane output is not trusted" >&2
      exit 70
    fi
    exit "${statuses[0]}"
  fi
  "$timeout_bin" "$deadline" "$@" > >(tee -a "$log_file") 2> >(tee -a "$log_file" >&2) &
  pid=$!
  echo "pid=${pid} log=${log_file}" >&2
  rc=0
  wait "$pid" || rc=$?
  wait || true
  exit "$rc"
fi

nohup "$SCRIPT_DIR/lib/detach-session.sh" "$timeout_bin" "$deadline" "$@" </dev/null >"$log_file" 2>&1 &
pid=$!
disown "$pid" 2>/dev/null || true

echo "pid=${pid} log=${log_file}"
exit 0
