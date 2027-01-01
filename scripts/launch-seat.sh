#!/usr/bin/env bash
# Reviewed interactive work launcher.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SWEEP_HELPER="$SCRIPT_DIR/worktree-sweep.py"
source "$SCRIPT_DIR/model-selection.sh"
source "$SCRIPT_DIR/lib/sandbox-envelope.sh"
# Every cmux call below is built by a named function in this file. Without the
# whole file the launcher stops here, before any cmux call. The file is tested
# before it is sourced: under set -e, bash 3.2 leaves the script with no message
# when source cannot open a file, even inside a condition.
if [ ! -f "$SCRIPT_DIR/cmux-calls.sh" ] || [ ! -r "$SCRIPT_DIR/cmux-calls.sh" ] ||
  ! source "$SCRIPT_DIR/cmux-calls.sh" 2>/dev/null ||
  ! declare -F cmux_calls_complete >/dev/null; then
  printf 'launch_seat_cmux_calls_unreadable: %s could not be loaded; no cmux call made\n' \
    "$SCRIPT_DIR/cmux-calls.sh" >&2
  exit 2
fi

# Builds one cmux call in cmux_call. The array is emptied first, so a function
# that is missing, fails or sets nothing can never leave an earlier call to be
# run again: the launcher stops here instead.
cmux_build() { # <function> <cmux> <value>...
  cmux_call=()
  if ! declare -F "$1" >/dev/null || ! "$@" ||
    [ "${#cmux_call[@]}" -lt 2 ] || [ "${cmux_call[0]}" != "$2" ]; then
    printf 'launch_seat_cmux_calls_unreadable: %s gave no argument list for %s; that cmux call was not made\n' \
      "$SCRIPT_DIR/cmux-calls.sh" "$1" >&2
    exit 2
  fi
}

# Every function this launcher uses is tried once with placeholder values, so a
# broken one stops the launcher before its first cmux call, not between two.
for cmux_function in \
  cmux_call_workspace_list cmux_call_workspace_list_with_ids \
  cmux_call_surface_list cmux_call_surface_list_with_ids \
  cmux_call_new_workspace cmux_call_send_text cmux_call_send_key \
  cmux_call_close_workspace cmux_call_close_workspace_force \
  cmux_call_close_surface cmux_call_close_surface_force; do
  cmux_build "$cmux_function" cmux 1 2 3 4
done

# The checkout this launcher file is in, as a real path. SCRIPT_DIR is the folder
# the launcher was called by, which may hold only a link to the file.
launcher_checkout() {
  local file="${BASH_SOURCE[0]}" folder target
  while [ -L "$file" ]; do
    folder=$(CDPATH='' cd -P -- "$(dirname -- "$file")" && pwd -P) || return 1
    target=$(command -p readlink "$file") || return 1
    case "$target" in
      /*) file=$target ;;
      *) file="$folder/$target" ;;
    esac
  done
  CDPATH='' cd -P -- "$(dirname -- "$file")/.." && pwd -P
}
# A seat works in another repository, so the cards are named by absolute path.
CHECKOUT=$(launcher_checkout)

SELF_CONTAINED_KINDS="CHART RETRO CLOSE DIRECTOR"
CMUX_UUID_PATTERN='^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$'
readonly KICKOFF_SUBMISSION_WAIT_SECONDS=5
readonly KICKOFF_SUBMISSION_RETRIES=2
RETIRE_EXIT_WAIT_SECONDS=60
RETIRE_SETTLE_SECONDS=3
# A busy predecessor is polled before /quit: at most 40 seconds on the
# monotonic clock, one poll every 5 seconds (9 polls). 40 seconds leaves room
# for the 60-second exit wait inside a 120-second tool-call timeout.
RETIRE_IDLE_WAIT_SECONDS=40
RETIRE_IDLE_POLL_SECONDS=5
RETIRE_IDLE_MAX_POLLS=9
readonly CLEANUP_PLAN_SECONDS=15
cleanup_plan_defer=0
ack_emit_successor_scratch=0
cleanup_transfer_output=""
cleanup_transfer_status=0
# Each close gate (before the plain close and before any --force retry) has
# its own deadline.
RETIRE_GATE_SECONDS=15
# Set only while a bounded retire phase runs; every external command in that
# phase then runs under it (see retire_run).
retire_deadline=""
# Set once a bounded retire phase has run past its deadline. The refusal that
# follows then reports the recorded pid as unknown instead of asking ps again.
retire_phase_timed_out=0

is_self_contained_kind() {
  case " $SELF_CONTAINED_KINDS " in
    *" $1 "*) return 0 ;;
  esac
  return 1
}

# A design seat launches as kind ROLL with column 12 of its launch-ledger row
# set to `design` (see ledger). It never hands off and has no successor, so
# retire treats it as self-contained: its evidence is an eligible done.txt,
# exactly as for the kinds above. $1 is the row's kind, $2 its column 12.
is_design_launch() {
  [ "$1" = ROLL ] && [ "$2" = design ]
}

is_orchestration_kind() {
  case "$1" in
    ROLL|continuation) return 0 ;;
  esac
  return 1
}

normalize_positive_decimal() {
  local value="$1"
  case "$value" in ''|*[!0-9]*) return 1 ;; esac
  while [ "${value#0}" != "$value" ]; do value=${value#0}; done
  [ -n "$value" ] || return 1
  printf '%s\n' "$value"
}

decimal_exceeds() {
  local value="$1" limit="$2"
  [ "${#value}" -gt "${#limit}" ] ||
    { [ "${#value}" -eq "${#limit}" ] && [[ "$value" > "$limit" ]]; }
}

refuse() {
  printf '%s\n' "$1" >&2
  shift
  while [ "$#" -gt 0 ]; do
    printf '%s\n' "$1" >&2
    shift
  done
  # A retire that has parsed its target sets this (retire_command), so every
  # refusal after that, including one raised inside a helper it calls, ends
  # with the hand-run close line.
  [ -z "${refuse_close_hook:-}" ] || "$refuse_close_hook"
  exit 2
}

unattended_director_model_allowed() {
  local requested_model="$1"
  local config_path="" launcher_path="$0" launcher_dir link_target verdict
  while [ -L "$launcher_path" ]; do
    case "$launcher_path" in
      */*) launcher_dir=${launcher_path%/*} ;;
      *) launcher_dir=. ;;
    esac
    launcher_dir=$(cd -P "$launcher_dir" >/dev/null 2>&1 && pwd) ||
      { launcher_path=""; break; }
    link_target=$(command -p readlink "$launcher_path") ||
      { launcher_path=""; break; }
    case "$link_target" in
      /*) launcher_path="$link_target" ;;
      *) launcher_path="$launcher_dir/$link_target" ;;
    esac
  done
  if [ -n "$launcher_path" ]; then
    case "$launcher_path" in
      */*) launcher_dir=${launcher_path%/*} ;;
      *) launcher_dir=. ;;
    esac
    launcher_dir=$(cd -P "$launcher_dir" >/dev/null 2>&1 && pwd) ||
      launcher_dir=""
    [ -z "$launcher_dir" ] ||
      config_path="$launcher_dir/../skills/launch-seat/config.json"
  fi
  verdict=$(command -p python3 -I -c '
import json
from pathlib import Path
import sys

default_models = ("claude-opus-5-5",)
try:
    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    models = data["unattended_director_models"]
    if (
        not isinstance(models, list)
        or not models
        or not all(isinstance(model, str) and model for model in models)
    ):
        raise ValueError
except (KeyError, OSError, RecursionError, TypeError, ValueError):
    models = default_models

print("admit" if sys.argv[2] in models else "deny")
' "$config_path" "$requested_model" 2>/dev/null) || verdict=""
  case "$verdict" in
    admit) return 0 ;;
    deny) return 1 ;;
    *) [ "$requested_model" = claude-opus-5-5 ] ;;
  esac
}


# Required sections from skills/orchestrate/references/seat-cards/director.md.
readonly DIRECTOR_MANDATE_HEADINGS=$'Stop condition\nPools and floors\nFreezes\nEscalation\nContingencies'

validate_director_mandate() {
  local mandate_path="$1" heading rc
  [ -f "$mandate_path" ] && [ -r "$mandate_path" ] ||
    refuse "launch_seat_director_mandate_unreadable"
  while IFS= read -r heading; do
    rc=0
    awk -v want="$heading" '
      {
        fence_line = $0
        leading = 0
        while (leading < 3 && substr(fence_line, 1, 1) == " ") {
          fence_line = substr(fence_line, 2)
          leading++
        }
        marker = substr(fence_line, 1, 1)
        run = 0
        if (marker == "`" || marker == "~") {
          while (substr(fence_line, run + 1, 1) == marker) run++
        }
        if (in_fence) {
          if (marker == fence_marker && run >= fence_length) {
            fence_tail = substr(fence_line, run + 1)
            if (fence_tail ~ /^[[:space:]]*$/) in_fence = 0
          }
          next
        }
        if (run >= 3) {
          in_fence = 1
          fence_marker = marker
          fence_length = run
          next
        }
        if ($0 == "### " want) {
          found++
          section = 1
          in_comment = 0
          next
        }
        if (section && /^#{1,6}[[:space:]]/) {
          section = 0
        }
        if (section) {
          raw_line = $0
          indent = 0
          offset = 1
          while (offset <= length(raw_line)) {
            char = substr(raw_line, offset, 1)
            if (char == " ") {
              indent++
            } else if (char == "\t") {
              indent += 4 - (indent % 4)
            } else {
              break
            }
            offset++
          }
          line = substr(raw_line, offset)
          sub(/[[:space:]]+$/, "", line)
          if (line ~ /^([-*+]|[0-9][0-9]*[.)])$/) next
          if (in_comment) {
            if (line ~ /-->/) in_comment = 0
            next
          }
          if (line ~ /^<!--/) {
            if (line !~ /-->/) in_comment = 1
            next
          }
          if (line ~ /^\[\/\/\]:[[:space:]]*#/) next
          placeholder = line
          sub(/^([-*+]|[0-9][0-9]*[.)])[[:space:]]*/, "", placeholder)
          if (placeholder ~ /^<[^<>]*>$/) next
          if (line != "" && indent < 4) content = 1
        }
      }
      END {
        if (found > 1) exit 5
        if (!found) exit 3
        if (!content) exit 4
      }
    ' "$mandate_path" || rc=$?
    case "$rc" in
      0) ;;
      3) refuse "launch_seat_director_mandate_heading_missing: expected ### ${heading}" ;;
      4) refuse "launch_seat_director_mandate_section_empty" ;;
      5) refuse "launch_seat_director_mandate_heading_duplicate" ;;
      *) refuse "launch_seat_director_mandate_unreadable" ;;
    esac
  done <<<"$DIRECTOR_MANDATE_HEADINGS"
}

# --mode and --mandate rules for a DIRECTOR seat, and for a continuation of one.
check_director_mode() {
  [ -n "$mode" ] || refuse "launch_seat_director_mode_required"
  case "$mode" in
    attended)
      [ -z "$mandate" ] || refuse "launch_seat_director_mandate_mode_invalid"
      ;;
    unattended)
      [ -n "$mandate" ] || refuse "launch_seat_director_mandate_missing"
      validate_director_mandate "$mandate"
      ;;
    *) refuse "launch_seat_director_mode_invalid" ;;
  esac
}

# A continuation's packet must be the predecessor's own packet in the launch
# scratch: exactly <scratch>/handoff-<label>.txt, the packet-lineage contract
# skills/orchestrate/packet_final_target.py follows. Only the directories are
# resolved (the scratch, and the directory the packet path names); the packet
# itself must be a regular file at that exact path, never a symlink, so a
# slot linked to a foreign packet of the same name does not pass.
packet_in_scratch() {
  python3 -I -c '
import os
import stat
import sys

packet, scratch, label = sys.argv[1:4]
expected = os.path.join(os.path.realpath(scratch), "handoff-" + label + ".txt")
directory, name = os.path.split(os.path.abspath(packet))
if os.path.join(os.path.realpath(directory), name) != expected:
    sys.exit(1)
try:
    mode = os.lstat(expected).st_mode
except OSError:
    sys.exit(1)
sys.exit(0 if stat.S_ISREG(mode) else 1)
' "$1" "$scratch" "$2"
}

# The predecessor label a continuation packet names: handoff-<label>.txt.
continued_label() {
  local base="${1##*/}" label
  case "$base" in handoff-*.txt) ;; *) return 1 ;; esac
  label="${base#handoff-}"
  label="${label%.txt}"
  [[ "$label" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || return 1
  printf '%s\n' "$label"
}

# A continuation seat is told the card of the seat it continues, never a
# default. Its packet names that seat (--brief <scratch>/handoff-<label>.txt,
# the link skills/orchestrate/packet_final_target.py follows; a packet that
# does not resolve to that exact path refuses, at every hop). <label>'s one
# effective `launch` row in this scratch's seat-lifecycle.tsv, joined to its
# one `launched` launch-ledger.tsv row on (harness, cwd, workspace, pid), gives
# the kind that seat launched as. A continuation there is followed to the seat
# its own packet names, so a chain resolves to the kind it started as. Sets
# seat_kind; anything short of exactly one known kind refuses before launch.
resolve_continued_kind() {
  local label lifecycle ledger seen=" " rows count identity_rows continued packet
  local row_harness row_cwd row_workspace row_pid
  lifecycle=$(lifecycle_path)
  ledger="$scratch/launch-ledger.tsv"
  label=$(continued_label "$brief") ||
    refuse "launch_seat_continuation_predecessor_missing" \
      "continuation brief ${brief##*/} names no predecessor seat; name the packet handoff-<predecessor>.txt"
  packet_in_scratch "$brief" "$label" ||
    refuse "launch_seat_continuation_packet_foreign" \
      "continuation brief $brief is not the regular file $scratch/handoff-$label.txt"
  { [ -e "$lifecycle" ] || [ -L "$lifecycle" ]; } &&
    { [ -e "$ledger" ] || [ -L "$ledger" ]; } ||
    refuse "launch_seat_continuation_predecessor_missing" \
      "no launch ledgers in $scratch to find $label's launch row"
  lifecycle_ledgers_well_formed ||
    refuse "launch_seat_continuation_ledger_malformed" \
      "the launch ledgers in $scratch are not as the launcher writes them"
  while :; do
    case "$seen" in
      *" $label "*)
        refuse "launch_seat_continuation_predecessor_ambiguous" \
          "the continuation chain in $scratch returns to $label" ;;
    esac
    seen="$seen$label "
    rows=$(effective_lifecycle_rows "$lifecycle" "$ledger" |
      awk -F '\t' -v label="$label" '$2 == "launch" && $3 == label')
    count=$(printf '%s\n' "$rows" | awk 'NF { n++ } END { print n + 0 }')
    [ "$count" -ne 0 ] ||
      refuse "launch_seat_continuation_predecessor_missing" \
        "no launch row in $lifecycle for $label"
    [ "$count" -eq 1 ] ||
      refuse "launch_seat_continuation_predecessor_ambiguous" \
        "$count launch rows in $lifecycle for $label"
    IFS=$'\t' read -r _ _ _ row_harness row_cwd row_workspace _ row_pid _ <<<"$rows"
    identity_rows=$(awk -F '\t' -v h="$row_harness" -v c="$row_cwd" \
      -v w="$row_workspace" -v p="$row_pid" '
        $3 == h && $6 == c && $8 == w && $9 == p && $10 == "launched" {
          print $2 "\t" $7
        }
      ' "$ledger")
    count=$(printf '%s\n' "$identity_rows" | awk 'NF { n++ } END { print n + 0 }')
    [ "$count" -ne 0 ] ||
      refuse "launch_seat_continuation_predecessor_missing" \
        "no launched row in $ledger for $label"
    [ "$count" -eq 1 ] ||
      refuse "launch_seat_continuation_predecessor_ambiguous" \
        "$count launched rows in $ledger for $label"
    continued="${identity_rows%%$'\t'*}"
    case "$continued" in
      CHART|ROLL|RETRO|CLOSE|MERGE|SWEEP|DIRECTOR)
        seat_kind=$continued
        return 0
        ;;
      continuation)
        packet="${identity_rows#*$'\t'}"
        label=$(continued_label "$packet") ||
          refuse "launch_seat_continuation_predecessor_missing" \
            "$label is a continuation whose packet names no predecessor seat"
        packet_in_scratch "$packet" "$label" ||
          refuse "launch_seat_continuation_packet_foreign" \
            "continuation packet $packet is not the regular file $scratch/handoff-$label.txt"
        ;;
      *)
        refuse "launch_seat_continuation_predecessor_kind_unknown" \
          "$label launched as kind $continued"
        ;;
    esac
  done
}

# Unattended DIRECTOR /loop interval: a whole brief line `Loop: <N>m` or
# `/loop <N>m` (N a positive integer) seeds the start prompt; otherwise 30.
director_loop_minutes_from_brief() {
  local minutes
  minutes=$(awk '
    {
      fence_line = $0
      leading = 0
      while (leading < 3 && substr(fence_line, 1, 1) == " ") {
        fence_line = substr(fence_line, 2)
        leading++
      }
      marker = substr(fence_line, 1, 1)
      run = 0
      if (marker == "`" || marker == "~") {
        while (substr(fence_line, run + 1, 1) == marker) run++
      }
      if (in_fence) {
        if (marker == fence_marker && run >= fence_length) {
          fence_tail = substr(fence_line, run + 1)
          if (fence_tail ~ /^[[:space:]]*$/) in_fence = 0
        }
        next
      }
      if (run >= 3) {
        in_fence = 1
        fence_marker = marker
        fence_length = run
        next
      }
    }
    /^Loop:[[:space:]]*[1-9][0-9]*m[[:space:]]*$/ {
      if (match($0, /[1-9][0-9]*/)) {
        print substr($0, RSTART, RLENGTH)
        exit
      }
    }
    /^\/loop[[:space:]]+[1-9][0-9]*m[[:space:]]*$/ {
      if (match($0, /[1-9][0-9]*/)) {
        print substr($0, RSTART, RLENGTH)
        exit
      }
    }
  ' "$1")
  if [ -n "$minutes" ]; then
    printf '%s\n' "$minutes"
  else
    printf '30\n'
  fi
}

# Shell-quote one word the way bash 4+ does. Bash 3.2 renders non-ASCII bytes
# as $'\NNN' escapes under %q, so quote the ASCII bytes one at a time and pass
# every byte >= 0x80 through untouched. A word holding ASCII control bytes
# (0x01-0x1F, 0x7F) becomes one $'...' word, as bash 4+ %q renders it.
quote_word() {
  local __out_var="$1" __word="$2" __result="" __i __ch __q __old_lc="${LC_ALL-}" __had_lc=0 __ctrl=0
  [ "${LC_ALL+set}" = set ] && __had_lc=1
  case "$__word" in
    '~') __result='\~' ;;
    *[!\ -~]*)
      LC_ALL=C
      for ((__i = 0; __i < ${#__word}; __i++)); do
        __ch="${__word:__i:1}"
        case "$__ch" in
          [$'\001'-$'\037'$'\177']) __ctrl=1; break ;;
        esac
      done
      for ((__i = 0; __i < ${#__word}; __i++)); do
        __ch="${__word:__i:1}"
        if [ "$__ctrl" -eq 1 ]; then
          case "$__ch" in
            $'\a') __q='\a' ;;
            $'\b') __q='\b' ;;
            $'\t') __q='\t' ;;
            $'\n') __q='\n' ;;
            $'\v') __q='\v' ;;
            $'\f') __q='\f' ;;
            $'\r') __q='\r' ;;
            $'\033') __q='\E' ;;
            \\) __q='\\' ;;
            \') __q="\\'" ;;
            [$'\001'-$'\037'$'\177']) printf -v __q '\\%03o' "'$__ch" ;;
            *) __q="$__ch" ;;
          esac
        else
          case "$__ch" in
            [\ -~]) printf -v __q '%q' "$__ch" ;;
            *) __q="$__ch" ;;
          esac
        fi
        __result="${__result}${__q}"
      done
      [ "$__ctrl" -eq 1 ] && __result="\$'${__result}'"
      if [ "$__had_lc" -eq 1 ]; then LC_ALL="$__old_lc"; else unset LC_ALL; fi
      ;;
    *) printf -v __result '%q' "$__word" ;;
  esac
  printf -v "$__out_var" '%s' "$__result"
}

shell_line() {
  local rendered="" arg quoted
  for arg in "$@"; do
    quote_word quoted "$arg"
    rendered="${rendered}${rendered:+ }${quoted}"
  done
  printf '%s\n' "$rendered"
}

canonical_watch_scratch() {
  local label="$1"
  printf '%s/watch-%s\n' "${scratch%/}" "$label"
}

print_cleanup_plan() {
  local label="$1" lifecycle_scratch="$2" registry rc=0 deadline previous_deadline
  shift 2
  registry=$(resolve_abs "${lifecycle_scratch%/}/watch-$label/cleanup-items.tsv")
  previous_deadline=$retire_deadline
  deadline=$(retire_deadline_after "$CLEANUP_PLAN_SECONDS") || deadline=""
  if [ -z "$deadline" ]; then
    rc=124
  else
    retire_deadline=$deadline
    retire_run python3 -I "$SWEEP_HELPER" plan --registry "$registry" --seat "$label" "$@" || rc=$?
  fi
  retire_deadline=$previous_deadline
  if [ "$rc" -ne 0 ]; then
    printf 'warning: cleanup plan unavailable for %s (exit %s)\n' "$label" "$rc" >&2
  fi
  return 0
}

# Hands the predecessor's open worktree cleanup rows to the successor: the
# helper appends a re-seated copy of each to the successor's own registry so
# the cleanup guard admits the successor's removal after the predecessor
# retires. The helper carries every worktree claim the predecessor holds,
# wherever its path lies. Both registries are derived from a scratch and a
# label, never from a caller-supplied registry path. A sixth argument of 1
# (accept-handoff) makes the helper refuse unless the lifecycle records the
# handoff to the successor. Sets cleanup_transfer_output,
# cleanup_transfer_status and cleanup_transfer_fault; never fails the caller
# (a refusal is reported). Only cleanup_transfer_complete reads the result as
# done.
transfer_cleanup_rows() {
  local label="$1" successor_label="$2" lifecycle_scratch="$3" successor_scratch="$4"
  local caller_registry="${5-}" accepted="${6-}" rc=0 deadline previous_deadline source_abs target_abs
  cleanup_transfer_output=""
  cleanup_transfer_fault=""
  if [ -z "$successor_scratch" ]; then
    cleanup_transfer_output="successor scratch unknown"
    cleanup_transfer_status=2
    return 0
  fi
  source_abs=$(resolve_abs "$lifecycle_scratch") || rc=2
  target_abs=$(resolve_abs "$successor_scratch") || rc=2
  previous_deadline=$retire_deadline
  if [ "$rc" -eq 0 ]; then
    deadline=$(retire_deadline_after "$CLEANUP_PLAN_SECONDS") || deadline=""
    if [ -z "$deadline" ]; then
      rc=124
    else
      retire_deadline=$deadline
      set -- --scratch "$source_abs" --successor-scratch "$target_abs" \
        --from="$label" --to="$successor_label"
      [ -z "$caller_registry" ] || set -- "$@" --caller-registry="$caller_registry" --report-paths
      [ "$accepted" != 1 ] || set -- "$@" --accepted
      cleanup_transfer_output=$(retire_run python3 -I "$SWEEP_HELPER" transfer "$@" 2>&1) || rc=$?
    fi
  fi
  retire_deadline=$previous_deadline
  cleanup_transfer_status=$rc
  if [ "$rc" -eq 0 ]; then
    cleanup_transfer_fault=$(cleanup_transfer_grammar_fault "$label" "$successor_label" \
      "${caller_registry:+1}")
  fi
  return 0
}

# The helper's transfer output (its stderr merged in), in order: one
# "cleanup_transfer_result: " line per predecessor worktree row, each a JSON
# object on one line; exactly one "cleanup_transfer: <N> rows from <from> to
# <to>" line, N a decimal count and the pair this call asked for; then, only
# when paths were asked for (--report-paths), one
# "cleanup_transfer_path: <absolute path>" line per carried row. A transfer
# that exits 0 writes nothing else. Prints the first fault, or nothing when
# the output fits: "line <n>: a result line after the summary", "line <n>: a
# malformed summary line" (another pair, another count form, a stray space),
# "line <n>: a second summary line", "line <n>: a path line not asked for",
# "line <n>: a path line before the summary", "line <n>: outside the transfer
# grammar" (any other line: a blank line, a bullet, a fence, another case, a
# warning), or "no summary line".
cleanup_transfer_grammar_fault() {
  local from="$1" to="$2" paths="${3:-0}"
  printf '%s\n' "$cleanup_transfer_output" |
    awk -v from="$from" -v to="$to" -v paths="$paths" '
      fault != "" { next }
      index($0, "cleanup_transfer_result: {") == 1 && substr($0, length($0)) == "}" {
        if (summaries) fault = "line " NR ": a result line after the summary"
        next
      }
      index($0, "cleanup_transfer: ") == 1 {
        rest = substr($0, 19)
        cut = index(rest, " rows from ")
        count = cut ? substr(rest, 1, cut - 1) : ""
        if (count !~ /^(0|[1-9][0-9]*)$/ || substr(rest, cut + 11) != from " to " to)
          fault = "line " NR ": a malformed summary line"
        else if (summaries++)
          fault = "line " NR ": a second summary line"
        next
      }
      index($0, "cleanup_transfer_path: /") == 1 {
        if (paths != 1) fault = "line " NR ": a path line not asked for"
        else if (!summaries) fault = "line " NR ": a path line before the summary"
        next
      }
      { fault = "line " NR ": outside the transfer grammar" }
      END {
        if (fault == "" && !summaries) fault = "no summary line"
        if (fault != "") print fault
      }
    '
}

# True only for a transfer that exited 0 with output in the grammar above.
# Exit 1 is a committed transaction whose conflicting rows stay with the
# predecessor, exit 2 an incomplete transfer, and any other exit a failure;
# none of them, and no exit 0 outside the grammar, is ever read as done.
cleanup_transfer_complete() {
  [ "$cleanup_transfer_status" -eq 0 ] && [ -z "$cleanup_transfer_fault" ]
}

# Names a transfer that is not complete, for the warning that reports it.
cleanup_transfer_outcome() {
  local from="$1" to="$2"
  case "$cleanup_transfer_status" in
    0) printf 'cleanup transfer from %s to %s not confirmed' "$from" "$to" ;;
    1) printf 'cleanup rows only partly transferred from %s to %s' "$from" "$to" ;;
    2) printf 'cleanup transfer from %s to %s incomplete' "$from" "$to" ;;
    *) printf 'cleanup transfer from %s to %s failed' "$from" "$to" ;;
  esac
}

cleanup_transfer_reason() {
  case "$cleanup_transfer_status" in
    0) printf 'exit 0, output outside the transfer grammar: %s' "$cleanup_transfer_fault" ;;
    1) printf 'exit 1, committed with conflicts' ;;
    *) printf 'exit %s' "$cleanup_transfer_status" ;;
  esac
}

report_cleanup_transfer() {
  local label="$1" successor_label="$2"
  if cleanup_transfer_complete; then
    printf '%s\n' "$cleanup_transfer_output"
  else
    printf 'warning: %s (%s): %s\n' \
      "$(cleanup_transfer_outcome "$label" "$successor_label")" \
      "$(cleanup_transfer_reason)" "${cleanup_transfer_output:--}" >&2
  fi
}

# The handoff seat-lifecycle.tsv records for the retired seat, read when the
# rows are offered. An `ack` row (column 2 `ack`, column 3 the seat) counts
# only in the form acknowledge writes it: 13 tab-separated fields, a UTC
# YYYY-MM-DDTHH:MM:SSZ stamp, `ack`, the seat, seven `-` fields, the
# successor's label, then two `-` fields. Rows of other events and other
# seats are not read. Returns 0 with recorded_successor set to that
# successor, or empty when no ack row names the seat. Returns 1 with
# recorded_handoff_fault set when the lifecycle is not a regular file that
# reads (a symlink included), when more than one ack row names the seat, or
# when an ack row for the seat is in any other form.
recorded_handoff_successor() {
  local label="$1" lifecycle="$2/seat-lifecycle.tsv" verdict=""
  recorded_successor=""
  recorded_handoff_fault="the handoff record $lifecycle could not be read"
  [ -f "$lifecycle" ] && [ ! -L "$lifecycle" ] && [ -r "$lifecycle" ] || return 1
  verdict=$(awk -F '\t' -v label="$label" '
    $2 == "ack" && $3 == label {
      acks++
      successor = $11
      if (NF != 13 || $12 != "-" || $13 != "-" ||
          $1 !~ /^[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z$/)
        malformed = 1
      for (i = 4; i <= 10; i++) if ($i != "-") malformed = 1
    }
    END {
      if (malformed) print "malformed"
      else if (acks > 1) print "ambiguous"
      else if (acks == 1) print "successor\t" successor
      else print "none"
    }
  ' "$lifecycle") || return 1
  case "$verdict" in
    none) return 0 ;;
    ambiguous)
      recorded_handoff_fault="more than one acknowledgement is recorded for $label in $lifecycle"
      return 1
      ;;
    successor$'\t'*)
      recorded_successor=${verdict#successor$'\t'}
      [[ "$recorded_successor" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] && return 0
      recorded_successor=""
      ;;
  esac
  recorded_handoff_fault="an acknowledgement for $label in $lifecycle is outside the form acknowledge writes"
  return 1
}

# Called only after this invocation proves retirement. accept-handoff defers
# this path and retains its explicit successor transfer. A failed transfer
# never changes retirement's outcome or writes through a raw registry path.
# One predecessor's rows go to at most one successor: when the lifecycle,
# read here as the rows are offered, records an `ack` that hands the retired
# seat to a seat other than the caller, nothing moves and the warning names that
# successor. The recorded successor, or any caller when no ack row names the
# seat, gets the rows. A lifecycle that cannot be read, more than one ack row
# for the seat, or an ack row outside its form also moves nothing, and the
# warning says which. Lifecycle appends take no lock, so an ack written after
# this read and before the transfer below is not seen by this run.
retire_cleanup_plan() {
  local label="$1" lifecycle_scratch="$2" caller_scratch line reason=""
  local recorded_successor="" recorded_handoff_fault=""
  local outcome="cleanup rows not transferred from $label to the caller"
  if [ -z "${CLEANUP_SEAT:-}" ]; then
    reason="CLEANUP_SEAT is unset"
  elif [ -z "${CLEANUP_ITEMS_REGISTRY:-}" ]; then
    reason="CLEANUP_ITEMS_REGISTRY is unset"
  elif [[ ! "$CLEANUP_SEAT" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]]; then
    reason="CLEANUP_SEAT is invalid"
  elif [[ "$CLEANUP_ITEMS_REGISTRY" != /* ]]; then
    reason="CLEANUP_ITEMS_REGISTRY must be absolute"
  elif [ "$CLEANUP_SEAT" = "$label" ]; then
    reason="caller is the retired seat"
  elif ! recorded_handoff_successor "$label" "$lifecycle_scratch"; then
    reason=$recorded_handoff_fault
  elif [ -n "$recorded_successor" ] && [ "$recorded_successor" != "$CLEANUP_SEAT" ]; then
    reason="the recorded handoff names $recorded_successor as the successor of $label, not the caller $CLEANUP_SEAT"
  else
    # Shape is only a candidate: transfer rebuilds it with seat_registry and
    # compares the exact canonical spelling before opening either registry.
    caller_scratch=$(dirname -- "$(dirname -- "$CLEANUP_ITEMS_REGISTRY")")
    transfer_cleanup_rows "$label" "$CLEANUP_SEAT" "$lifecycle_scratch" \
      "$caller_scratch" "$CLEANUP_ITEMS_REGISTRY"
    if cleanup_transfer_complete; then
      # --report-paths emits one exact "cleanup_transfer_path: <path>" per
      # carried row, including rows already present from an earlier transfer.
      # Registry fields cannot contain newlines. Keep these private selector
      # records out of the public transfer report and plan only their paths.
      set --
      while IFS= read -r line; do
        case "$line" in
          'cleanup_transfer_path: '*) set -- "$@" "--path=${line#cleanup_transfer_path: }" ;;
          *) printf '%s\n' "$line" ;;
        esac
      done <<<"$cleanup_transfer_output"
      [ "$#" -eq 0 ] || print_cleanup_plan "$CLEANUP_SEAT" "$caller_scratch" "$@"
      return 0
    fi
    outcome=$(cleanup_transfer_outcome "$label" "the caller")
    reason="$(cleanup_transfer_reason): ${cleanup_transfer_output:--}"
  fi
  reason=${reason//$'\n'/ }
  reason=${reason//$'\r'/ }
  printf 'warning: %s: %s; plan lines that follow were checked for the retired seat and will not pass the guard when the caller runs them\n' \
    "$outcome" "$reason" >&2
  print_cleanup_plan "$label" "$lifecycle_scratch"
}

validate_watch_scratch_lookup() {
  local label="$1" lifecycle="$2" canonical recorded
  canonical=$(canonical_watch_scratch "$label")
  recorded=$(awk -F '\t' -v label="$label" -v canonical="$canonical" '
    ($2 == "watch" || $2 == "watch-bypass" || $2 == "watch-unarmed") &&
      $3 == label && $9 != canonical { print $9; exit }
  ' "$lifecycle")
  if [ -n "$recorded" ]; then
    printf '%s\n' "launch_seat_lifecycle_watch_scratch_mismatch" >&2
    printf 'watch scratch mismatch for %s: recorded %s; canonical %s\n' \
      "$label" "$recorded" "$canonical" >&2
    exit 2
  fi
}

refuse_missing_launch_row() {
  local label="$1" cmux_bin="$2" lifecycle="$3"
  local reason recorded_refs recorded_count workspace="" workspace_list=""
  local discovered_refs discovered_count close_cmd
  reason="no launch row in seat-lifecycle.tsv for $label"
  recorded_refs=$(awk -F '\t' -v label="$label" '
    $3 == label && $6 ~ /^workspace:[0-9]+$/ { seen[$6] = 1 }
    END { for (workspace in seen) print workspace }
  ' "$lifecycle")
  recorded_count=$(printf '%s\n' "$recorded_refs" |
    awk 'NF { count++ } END { print count + 0 }')
  if [ "$recorded_count" -eq 1 ]; then
    workspace=$recorded_refs
  elif [ "$recorded_count" -eq 0 ]; then
    cmux_build cmux_call_workspace_list "$cmux_bin"
    if workspace_list=$("${cmux_call[@]}" 2>/dev/null); then
      discovered_refs=$(printf '%s\n' "$workspace_list" |
        awk -v label="$label" '{
          matches = 0
          for (i = 1; i <= NF; i++) if ($i == label) matches = 1
          if (matches) {
            for (i = 1; i <= NF; i++) {
              if ($i ~ /^workspace:[0-9]+$/) seen[$i] = 1
            }
          }
        } END { for (workspace in seen) print workspace }')
      discovered_count=$(printf '%s\n' "$discovered_refs" |
        awk 'NF { count++ } END { print count + 0 }')
      [ "$discovered_count" -ne 1 ] || workspace=$discovered_refs
    fi
  fi

  printf '%s\n' "launch_seat_lifecycle_launch_missing" >&2
  if [ -n "$workspace" ]; then
    cmux_build cmux_call_close_workspace "$cmux_bin" "$workspace"
    close_cmd=$(shell_line "${cmux_call[@]}")
    printf 'MANUAL CLOSE: %s; evidence: %s\n' "$close_cmd" "$reason" >&2
  else
    printf 'MANUAL CLOSE unavailable: no workspace ref recorded or discoverable for %s; evidence: %s\n' \
      "$label" "$reason" >&2
  fi
  exit 2
}

process_line() {
  local rendered="" arg
  for arg in "$@"; do
    rendered="${rendered}${rendered:+ }${arg}"
  done
  printf '%s\n' "$rendered"
}

ere_escape() {
  printf '%s' "$1" | sed 's/[][\\.^$*+?(){}|]/\\&/g'
}

build_claude_launch() {
  local claude_model="$1" claude_effort="$2" claude_name="$3"
  local claude_session="${4-}" roots_toml="${5-}"
  local model_ere argv0_ere claude_argv
  claude_argv=(claude --model "$claude_model" --name "$claude_name")
  [ -z "$claude_effort" ] || claude_argv+=(--effort "$claude_effort")
  [ -z "$claude_session" ] || claude_argv+=(--session-id "$claude_session")
  # The settings content is this fixed literal. The variable, checked at launch,
  # only turns it on: nothing read from the environment joins the argv.
  [ "${LAUNCH_SEAT_CLAUDE_SETTINGS-off}" != on ] ||
    claude_argv+=(--settings '{"enableArtifact":false,"skillListingMaxDescChars":60}')
  if [ -n "$roots_toml" ]; then
    # Sandboxed launch: the same claude argv, exec'd under the codex write
    # envelope (sandbox_codex_prefix, filled from sandbox_envelope_render).
    start=(${sandbox_codex_prefix[@]+"${sandbox_codex_prefix[@]}"} "${claude_argv[@]}")
  else
    start=("${claude_argv[@]}")
  fi
  # cmux decorates Claude's argv, so anchor argv0 and find the requested
  # --model token pair without requiring it to be adjacent to argv0.
  model_ere=$(ere_escape "$claude_model")
  argv0_ere='([^[:space:]]*/)?'
  if [ -n "$roots_toml" ]; then
    # Under the wrapper the process is either the codex parent (whose argv
    # carries the claude argv after `--`) or the claude child itself.
    expected_process_ere="^${argv0_ere}(codex[[:space:]]+sandbox([[:space:]]+[^[:space:]]+)*[[:space:]]+--[[:space:]]+${argv0_ere})?claude([[:space:]]+[^[:space:]]+)*[[:space:]]+--model[[:space:]]+${model_ere}([[:space:]]+[^[:space:]]+)*$"
  else
    expected_process_ere="^${argv0_ere}claude([[:space:]]+[^[:space:]]+)*[[:space:]]+--model[[:space:]]+${model_ere}([[:space:]]+[^[:space:]]+)*$"
  fi
}

safe_field() {
  case "$1" in
    *$'\t'*|*$'\n'*|*$'\r'*) return 1 ;;
  esac
}

whole_field_present() {
  local text="$1" expected="$2"
  printf '%s\n' "$text" |
    retire_run awk -v expected="$expected" '{
      for (i = 1; i <= NF; i++) {
        if ($i == expected) {
          found = 1
        }
      }
    } END { exit !found }'
}

file_mtime_epoch() {
  local path="$1" value
  if value=$(stat -f %m "$path" 2>/dev/null); then
    printf '%s\n' "$value"
    return 0
  fi
  stat -c %Y "$path" 2>/dev/null
}

lifecycle_path() {
  printf '%s/seat-lifecycle.tsv\n' "$scratch"
}

# An awk program (run with -F '\t') over launch-ledger.tsv. It prints
# `<line>\t<row>` for each `launched` row whose launch did not end refused, in
# ledger order. A terminal row (launch_refused, watch_unarmed or
# transcript_missing: the dead-seat statuses for which effective_lifecycle_rows
# hides a launch row) ends the most recent `launched` row above it with the
# same harness, cwd, workspace and pid (columns 3, 6, 8 and 9), and nothing
# else: earlier launches of that identity still count, so a reused identity
# stays ambiguous and fails closed, and a terminal row above every launch of
# its identity hides nothing. A launch with no later status, or with
# watch_unarmed_unverified, watch_unarmed_seat_live or pointer_unsent (a live
# seat), is printed. Since a launch writes its `launched` row before the pointer send,
# a refused launch leaves one; it is neither a later launch nor a lasting use
# of its workspace ref. -v after=<line> keeps only rows below that line; -v
# w=<ref> keeps only rows on that workspace.
UNREFUSED_LAUNCHED_ROWS_AWK='
  { key = $3 SUBSEP $6 SUBSEP $8 SUBSEP $9 }
  $10 == "launched" { launched[NR] = key; latest[key] = NR; workspace[NR] = $8; row[NR] = $0; next }
  $10 == "launch_refused" || $10 == "watch_unarmed" || $10 == "transcript_missing" {
    if (key in latest) refused[latest[key]] = 1
  }
  END {
    for (i = after + 1; i <= NR; i++)
      if ((i in launched) && !(i in refused) &&
          (w == "" || workspace[i] == w))
        print i "\t" row[i]
  }'

effective_lifecycle_rows() {
  local lifecycle="$1" ledger_path="${2:-$scratch/launch-ledger.tsv}"
  if [ ! -f "$ledger_path" ]; then
    retire_run cat "$lifecycle"
    return
  fi
  retire_run awk -F '\t' -v ledger_file="$ledger_path" '
    FILENAME == ledger_file {
      key = $3 SUBSEP $6 SUBSEP $8 SUBSEP $9
      terminal[key] = $10
      next
    }
    {
      if ($2 == "launch") {
        key = $4 SUBSEP $5 SUBSEP $6 SUBSEP $8
        identity_count[key]++
      }
      row[FNR] = $0
      identity[FNR] = key
      event[FNR] = $2
      total = FNR
    }
    END {
      for (i = 1; i <= total; i++) {
        status = terminal[identity[i]]
        if (event[i] == "launch" && identity_count[identity[i]] == 1 &&
            (status == "watch_unarmed" || status == "transcript_missing" ||
             status == "launch_refused")) continue
        print row[i]
      }
    }
  ' "$ledger_path" "$lifecycle"
}

repo_path_explicitly_denied() {
  python3 -c '
import json, os, sys
try:
    with open(os.path.join(os.environ["HOME"], ".claude.json"), encoding="utf-8") as fh:
        projects = json.load(fh).get("projects", {})
    home = os.path.realpath(os.environ["HOME"])
    path = os.path.realpath(sys.argv[1])
    while path not in (home, os.sep, os.path.dirname(path)):
        if path in projects:
            entry = projects[path]
            sys.exit(0 if not isinstance(entry, dict) or
                     entry.get("hasTrustDialogAccepted") is not True else 1)
        path = os.path.dirname(path)
except (OSError, ValueError, AttributeError):
    pass
sys.exit(1)
' "$1"
}

lifecycle_ledgers_well_formed() {
  local lifecycle
  lifecycle=$(lifecycle_path)
  [ -f "$scratch/launch-ledger.tsv" ] && [ ! -L "$scratch/launch-ledger.tsv" ] ||
    return 1
  [ -f "$lifecycle" ] && [ ! -L "$lifecycle" ] ||
    return 1
  awk -F '\t' 'NF != 11 && NF != 12 { bad = 1 } END { exit bad }' \
    "$scratch/launch-ledger.tsv" ||
    return 1
  awk -F '\t' -v uuid="$CMUX_UUID_PATTERN" '
    $2 == "launch" {
      if ($3 !~ /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/ ||
          ($4 != "claude" && $4 != "omp") ||
          $5 == "" || $6 !~ /^workspace:[0-9]+$/ ||
          $7 != "-" || $8 !~ /^[0-9]+$/ ||
          ($9 != "workspace" && $9 != "shared") ||
          ($9 == "workspace" && $10 != "-") ||
          ($9 == "shared" && $10 !~ /^surface:[0-9]+$/) ||
          ($11 != "-" && $11 !~ uuid) ||
          ($12 != "-" && ($9 != "shared" || $12 !~ uuid)) ||
          ($13 != "-" && $13 !~ /^[0-9]+$/)) bad = 1
      next
    }
    $2 == "watch" {
      if ($3 !~ /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/ ||
          ($4 != "claude" && $4 != "omp") ||
          $5 == "" || $6 != "-" ||
          $7 !~ /^[0-9a-fA-F-]{36}$/ || $8 !~ /^[0-9]+$/ ||
          $9 == "" || $10 != "-" || $11 != "-" ||
          $12 !~ /^[0-9]+$/ || $13 !~ /^[0-9]+$/) bad = 1
      next
    }
    $2 == "watch-bypass" || $2 == "watch-unarmed" {
      if ($3 !~ /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/ ||
          ($4 != "claude" && $4 != "omp") ||
          $5 == "" || $6 !~ /^workspace:[0-9]+$/ ||
          ($7 != "-" && $7 !~ /^[0-9a-fA-F-]{36}$/) ||
          ($8 != "-" && $8 !~ /^[0-9]+$/) ||
          $9 == "" || $10 != "-" || $11 != "-" ||
          $12 != "-" || $13 != "-") bad = 1
      next
    }
    $2 == "ack" {
      if ($3 !~ /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/ ||
          $4 != "-" || $5 != "-" || $6 != "-" || $7 != "-" ||
          $8 != "-" || $9 != "-" || $10 != "-" ||
          $11 !~ /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/ ||
          $12 != "-" || $13 != "-") bad = 1
      next
    }
    $2 == "quit-sent" {
      if ($3 !~ /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/ ||
          $4 != "-" || $5 != "-" || $6 != "-" || $7 != "-" ||
          $8 != "-" || $9 != "-" || $10 != "-" || $11 != "-" ||
          $12 != "-" || $13 != "-") bad = 1
      next
    }
    $2 == "quit-refused" {
      if ($3 !~ /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/ ||
          $4 !~ /^launch_seat_[a-z0-9_]+$/ ||
          $5 != "-" || $6 != "-" || $7 != "-" || $8 != "-" ||
          $9 != "-" || $10 != "-" || $11 != "-" ||
          $12 != "-" || $13 != "-") bad = 1
      next
    }
    $2 != "launch" && $2 != "watch" && $2 != "watch-bypass" &&
      $2 != "watch-unarmed" && $2 != "ack" && $2 != "quit-sent" &&
      $2 != "quit-refused" { bad = 1 }
    END { exit bad }
  ' "$lifecycle" || return 1
}

# A ledger path under --scratch that is absent, a symlink (dangling or not) or
# not a regular file means the scratch is the wrong folder, not that a row is
# torn. Prints which file in which folder for the first such path, in the order
# lifecycle_ledgers_well_formed checks them; returns 1 when both are regular
# files, so a row fault keeps its own name.
lifecycle_ledger_file_fault() {
  local path
  for path in "$scratch/launch-ledger.tsv" "$(lifecycle_path)"; do
    if [ -L "$path" ]; then
      printf '%s in %s is a symlink\n' "${path##*/}" "$scratch"
    elif [ ! -e "$path" ]; then
      printf '%s in %s is missing\n' "${path##*/}" "$scratch"
    elif [ ! -f "$path" ]; then
      printf '%s in %s is not a regular file\n' "${path##*/}" "$scratch"
    else
      continue
    fi
    return 0
  done
  return 1
}

# Refuses ledgers that are not as the launcher writes them. A ledger file fault
# takes launch_seat_retire_ledger_missing; a row fault, or anything the file
# check cannot name, keeps launch_seat_retire_malformed_ledger. Both exit 2.
validate_lifecycle_ledgers() {
  local fault
  lifecycle_ledgers_well_formed && return 0
  fault=$(lifecycle_ledger_file_fault) &&
    refuse "launch_seat_retire_ledger_missing" "$fault"
  refuse "launch_seat_retire_malformed_ledger"
}

lifecycle_append() {
  local event="$1" label="$2" row_harness="$3" row_cwd="$4"
  local workspace="$5" session_id="$6" watcher_pid="$7" mode="$8"
  local surface="$9" successor="${10}" device="${11}" inode="${12}" ts lifecycle
  lifecycle=$(lifecycle_path)
  [ ! -L "$lifecycle" ] || refuse "launch_seat_scratch_unsafe"
  ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    "$ts" "$event" "$label" "$row_harness" "$row_cwd" "$workspace" \
    "$session_id" "$watcher_pid" "$mode" "$surface" "$successor" \
    "$device" "$inode" >>"$lifecycle"
}

lifecycle_append_at() {
  local lifecycle_root="$1"
  shift
  local saved_scratch="$scratch"
  scratch="$lifecycle_root"
  lifecycle_append "$@"
  scratch="$saved_scratch"
}

successor_scratch_pointer_path() {
  local root="$1" label="$2"
  printf '%s/successor-scratch-%s\n' "${root%/}" "$label"
}

validate_lifecycle_ledgers_at() {
  local saved_scratch="$scratch" rc=0
  scratch="$1"
  lifecycle_ledgers_well_formed || rc=1
  scratch="$saved_scratch"
  return "$rc"
}

# When --scratch is the canonical watch scratch of a parent that already
# holds launch ledgers, record this launch's scratch as an absolute path
# in that parent so accept-handoff can follow it. No-op otherwise.
record_successor_scratch_pointer() {
  local scratch_abs parent base pointer existing
  scratch_abs=$(resolve_abs "$scratch")
  base=$(basename "$scratch_abs")
  [ "$base" = "watch-$name" ] || return 0
  parent=$(dirname "$scratch_abs")
  [ "$parent" != "/" ] && [ "$parent" != "$scratch_abs" ] || return 0
  [ -d "$parent" ] && [ ! -L "$parent" ] || return 0
  [ -f "$parent/launch-ledger.tsv" ] && [ ! -L "$parent/launch-ledger.tsv" ] || return 0
  [ -f "$parent/seat-lifecycle.tsv" ] && [ ! -L "$parent/seat-lifecycle.tsv" ] || return 0
  pointer=$(successor_scratch_pointer_path "$parent" "$name")
  [ ! -L "$pointer" ] || refuse "launch_seat_scratch_unsafe"
  if [ -f "$pointer" ]; then
    existing=$(awk 'NR==1 { print }' "$pointer")
    [ "$existing" = "$scratch_abs" ] || refuse "launch_seat_scratch_unsafe"
    return 0
  fi
  [ ! -e "$pointer" ] || refuse "launch_seat_scratch_unsafe"
  printf '%s\n' "$scratch_abs" >"$pointer" || refuse "launch_seat_scratch_unsafe"
}

# Prints the launcher-recorded successor scratch, or nothing when no pointer
# exists. Never reads a caller-supplied path.
recorded_successor_scratch() {
  local pointer recorded extra
  pointer=$(successor_scratch_pointer_path "$scratch" "$successor")
  [ -e "$pointer" ] || return 0
  [ -f "$pointer" ] && [ ! -L "$pointer" ] || refuse "launch_seat_scratch_unsafe"
  recorded=""
  extra=0
  while IFS= read -r line || [ -n "$line" ]; do
    if [ -z "$recorded" ]; then
      recorded=$line
    else
      extra=1
    fi
  done <"$pointer"
  [ "$extra" -eq 0 ] && [ -n "$recorded" ] ||
    refuse "launch_seat_retire_successor_scratch_mismatch" \
      "searched $scratch launched ${recorded:--}"
  case "$recorded" in
    /*) ;;
    *) refuse "launch_seat_retire_successor_scratch_mismatch" \
         "searched $scratch launched $recorded" ;;
  esac
  safe_field "$recorded" ||
    refuse "launch_seat_retire_successor_scratch_mismatch" \
      "searched $scratch launched $recorded"
  printf '%s\n' "$recorded"
}

# Sets successor_event, successor_harness, successor_cwd, successor_workspace,
# successor_pid, successor_count, successor_line, successor_lookup_scratch.
# Caller must have set scratch, successor, and target_line.
find_successor_launch() {
  local launched_scratch successor_rows successor_match successor_ts target_ts
  local successor_lifecycle successor_ledger
  successor_lookup_scratch=$scratch
  successor_lifecycle=$(lifecycle_path)
  successor_ledger="$scratch/launch-ledger.tsv"
  successor_rows=$(effective_lifecycle_rows "$successor_lifecycle" "$successor_ledger" |
    awk -F '\t' -v label="$successor" '$2 == "launch" && $3 == label')
  successor_count=$(printf '%s\n' "$successor_rows" | awk 'NF { count++ } END { print count + 0 }')
  if [ "$successor_count" -eq 0 ]; then
    launched_scratch=$(recorded_successor_scratch)
    if [ -z "$launched_scratch" ]; then
      refuse "launch_seat_retire_missing_successor" "searched $scratch"
    fi
    [ -d "$launched_scratch" ] && [ ! -L "$launched_scratch" ] ||
      refuse "launch_seat_retire_successor_scratch_mismatch" \
        "searched $scratch launched $launched_scratch"
    validate_lifecycle_ledgers_at "$launched_scratch" ||
      refuse "launch_seat_retire_successor_scratch_mismatch" \
        "searched $scratch launched $launched_scratch"
    successor_lookup_scratch=$launched_scratch
    successor_lifecycle="$launched_scratch/seat-lifecycle.tsv"
    successor_ledger="$launched_scratch/launch-ledger.tsv"
    successor_rows=$(effective_lifecycle_rows "$successor_lifecycle" "$successor_ledger" |
      awk -F '\t' -v label="$successor" '$2 == "launch" && $3 == label')
    successor_count=$(printf '%s\n' "$successor_rows" | awk 'NF { count++ } END { print count + 0 }')
    [ "$successor_count" -eq 1 ] ||
      refuse "launch_seat_retire_successor_scratch_mismatch" \
        "searched $scratch launched $launched_scratch"
  elif [ "$successor_count" -ne 1 ]; then
    refuse "launch_seat_retire_missing_successor" "searched $scratch"
  fi
  successor_event=$successor_rows
  IFS=$'\t' read -r _ _ _ successor_harness successor_cwd successor_workspace _ successor_pid _ _ _ _ _ <<<"$successor_event"
  successor_match=$(awk -F '\t' -v h="$successor_harness" -v c="$successor_cwd" \
    -v w="$successor_workspace" -v p="$successor_pid" '
      $3 == h && $6 == c && $8 == w && $9 == p && $10 == "launched" {
        count++; line = NR
      }
      END { print count + 0, line + 0 }
    ' "$successor_ledger")
  read -r successor_count successor_line <<<"$successor_match"
  if [ "$successor_lookup_scratch" = "$scratch" ]; then
    [ "$successor_count" -eq 1 ] && [ "$successor_line" -gt "$target_line" ] ||
      refuse "launch_seat_retire_missing_successor" "searched $scratch"
  else
    [ "$successor_count" -eq 1 ] ||
      refuse "launch_seat_retire_successor_scratch_mismatch" \
        "searched $scratch launched $successor_lookup_scratch"
    successor_ts=$(awk -F '\t' -v n="$successor_line" 'NR == n { print $1 }' "$successor_ledger")
    target_ts=$(awk -F '\t' -v n="$target_line" 'NR == n { print $1 }' "$scratch/launch-ledger.tsv")
    [ -n "$successor_ts" ] && [ -n "$target_ts" ] ||
      refuse "launch_seat_retire_successor_scratch_mismatch" \
        "searched $scratch launched $successor_lookup_scratch"
    awk -v a="$successor_ts" -v b="$target_ts" 'BEGIN { exit !(a > b) }' ||
      refuse "launch_seat_retire_successor_scratch_mismatch" \
        "searched $scratch launched $successor_lookup_scratch"
  fi
}

# The baseline a watched OMP launch takes. Success prints only the session
# ids. A failed listing prints one line on stderr, no traceback: the listing's
# `<root>: <why>`, or the engine's refusal (lane_engine_unconfigured, ...).
list_omp_session_ids() {
  local session_cwd="$1"
  local spawn_ledger="$SCRIPT_DIR/lanes/spawn_ledger.py"
  local listing_status=0 listing_reason=""
  [ -f "$spawn_ledger" ] || return 1
  { listing_reason=$(python3 -c '
import importlib.util
import pathlib
import sys

sys.excepthook = lambda kind, exc, trace: print(
    str(exc).replace("\n", " ") or kind.__name__, file=sys.stderr)
module_path, cwd = sys.argv[1:]
spec = importlib.util.spec_from_file_location("launch_seat_spawn_ledger", module_path)
if spec is None or spec.loader is None:
    raise SystemExit(1)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
root = module.SESSIONS_DIR
for path in root.glob("*/*.jsonl"):
    event = module._leading_session_event(path)
    if event is None or not module._cwd_matches(event.get("cwd"), pathlib.Path(cwd)):
        continue
    session_id = event.get("id")
    if isinstance(session_id, str) and module.CLAUDE_SESSION_ID_RE.fullmatch(session_id):
        print(session_id)
' "$spawn_ledger" "$session_cwd" 2>&1 >&3 3>&-) || listing_status=$?; } 3>&1
  if [ "$listing_status" -ne 0 ]; then
    [ -z "$listing_reason" ] || printf '%s\n' "$listing_reason" >&2
    return "$listing_status"
  fi
}

discover_omp_session_id() {
  local session_cwd="$1" baseline="$2" launch_marker="$3"
  local spawn_ledger="$SCRIPT_DIR/lanes/spawn_ledger.py"
  [ -f "$spawn_ledger" ] || return 1
  python3 -c '
import importlib.util
import json
import pathlib
import sys

module_path, cwd, baseline_text, marker = sys.argv[1:]
spec = importlib.util.spec_from_file_location("launch_seat_spawn_ledger", module_path)
if spec is None or spec.loader is None:
    raise SystemExit(1)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
baseline = set(baseline_text.splitlines())

def contains_marker(value):
    if isinstance(value, str):
        return value == marker
    if isinstance(value, list):
        return any(contains_marker(item) for item in value)
    if isinstance(value, dict):
        return any(contains_marker(item) for item in value.values())
    return False

matches = []
for path in module.SESSIONS_DIR.glob("*/*.jsonl"):
    event = module._leading_session_event(path)
    if event is None or not module._cwd_matches(event.get("cwd"), pathlib.Path(cwd)):
        continue
    session_id = event.get("id")
    if (
        not isinstance(session_id, str)
        or module.CLAUDE_SESSION_ID_RE.fullmatch(session_id) is None
        or session_id in baseline
    ):
        continue
    try:
        with path.open("r", encoding="utf-8") as handle:
            if any(contains_marker(json.loads(line)) for line in handle if line.strip()):
                matches.append(session_id)
    except (OSError, UnicodeError, json.JSONDecodeError):
        continue
if len(matches) > 1:
    # Two transcripts carry the one-time launch marker: refuse, never pick.
    raise SystemExit(3)
if len(matches) != 1:
    raise SystemExit(1)
print(matches[0])
' "$spawn_ledger" "$session_cwd" "$baseline" "$launch_marker" 2>/dev/null
}

discover_claude_session_id() {
  local seat_pid="$1" command_line
  command_line=$("${LAUNCH_SEAT_PS:-ps}" -ww -p "$seat_pid" -o command= 2>/dev/null) ||
    return 1
  # Exactly one distinct --session-id value, or nothing: a process that names
  # two sessions cannot say which transcript is its own.
  printf '%s\n' "$command_line" | python3 -c '
import re
import sys

text = sys.stdin.read()
values = set(re.findall(r"(?:^|\s)--session-id(?:\s+|=)(\S+)", text))
uuid = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
if len(values) != 1:
    raise SystemExit(1)
value = values.pop()
if uuid.fullmatch(value) is None:
    raise SystemExit(1)
print(value)
'
}

# Pick this launch's seat process from the new readiness candidates.
#
# Without a session binding (unwatched Claude launches, and OMP, whose session
# is bound later by its pointer marker) the first new candidate is taken, as
# before. With one, a candidate counts only when every --session-id on its
# command line is this launch's own id; another seat launched at the same
# moment carries a different id and is skipped. Prints the pid, prints nothing
# when no candidate is ours yet, and returns 3 when the candidates cannot be
# told apart: two processes that each claim the id, one process that names
# this id beside another, or two sandbox wrappers that both claim it. It also
# returns 3, printing the pid, when a candidate's command line cannot be read:
# that process might be the one claiming the id, so it is never skipped. A
# sandboxed seat's claude child is taken only when it descends, by parent pid,
# from the one wrapper claiming the id; unreadable ancestry is a refusal too.
select_launch_pid() {
  local binding="$1" candidates="$2" candidate command_line
  local -a pairs=()
  for candidate in $candidates; do
    case "$candidate" in ''|*[!0-9]*|"$$") continue ;; esac
    case $'\n'"${prior_pids:-}"$'\n' in
      *$'\n'"$candidate"$'\n'*) continue ;;
    esac
    if [ -z "$binding" ]; then
      printf '%s\n' "$candidate"
      return 0
    fi
    command_line=$("${LAUNCH_SEAT_PS:-ps}" -ww -p "$candidate" -o command= 2>/dev/null) ||
      command_line=""
    if [ -z "${command_line//[[:space:]]/}" ]; then
      printf '%s\n' "$candidate"
      return 3
    fi
    pairs+=("$candidate" "$command_line")
  done
  [ -n "$binding" ] && [ "${#pairs[@]}" -gt 0 ] || return 0
  python3 -c '
import re
import subprocess
import sys

ps = sys.argv[1]
binding = sys.argv[2]
items = sys.argv[3:]


def parent_of(pid):
    try:
        result = subprocess.run([ps, "-p", pid, "-o", "ppid="], capture_output=True,
                                text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip()
    if result.returncode != 0 or not value.isdigit():
        return None
    return int(value)


def descends(child, ancestor):
    # Walk the parent-pid chain; an unreadable link is not ownership.
    current, seen = int(child), set()
    for _ in range(64):
        parent = parent_of(str(current))
        if parent is None:
            return False
        if parent == int(ancestor):
            return True
        if parent <= 1 or parent in seen:
            return False
        seen.add(parent)
        current = parent
    return False


seats, wrappers = [], []
for pid, command_line in zip(items[0::2], items[1::2]):
    values = set(re.findall(r"(?:^|\s)--session-id(?:\s+|=)(\S+)", command_line))
    if binding not in values:
        continue
    if values != {binding}:
        raise SystemExit(3)
    words = command_line.split()
    argv0 = words[0].rsplit("/", 1)[-1] if words else ""
    # A sandboxed seat runs as `codex sandbox ... -- claude ...`; the codex
    # parent forwards the same argv, so it is the same seat, not a rival.
    (wrappers if argv0 == "codex" else seats).append(pid)
if len(seats) > 1 or len(wrappers) > 1:
    raise SystemExit(3)
if seats and wrappers and not descends(seats[0], wrappers[0]):
    # A claude process beside a wrapper that does not own it is a rival.
    raise SystemExit(3)
if seats or wrappers:
    print((seats or wrappers)[0])
' "${LAUNCH_SEAT_PS:-ps}" "$binding" "${pairs[@]}"
}

detach_watcher() {
  local pid_file="$1" output_file="$2"
  shift 2
  if [ -n "${LAUNCH_SEAT_DETACH_WATCHER:-}" ]; then
    "$LAUNCH_SEAT_DETACH_WATCHER" "$pid_file" "$output_file" "$@"
    return
  fi
  python3 -c '
import os
import pathlib
import sys

pid_path = pathlib.Path(sys.argv[1])
output_path = pathlib.Path(sys.argv[2])
argv = sys.argv[3:]
child = os.fork()
if child:
    _, status = os.waitpid(child, 0)
    raise SystemExit(os.waitstatus_to_exitcode(status))
os.setsid()
grandchild = os.fork()
if grandchild:
    os._exit(0)
stdin_fd = os.open(os.devnull, os.O_RDONLY)
output_fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
os.dup2(stdin_fd, 0)
os.dup2(output_fd, 1)
os.dup2(output_fd, 2)
os.close(stdin_fd)
os.close(output_fd)
temporary = pid_path.with_name(pid_path.name + ".tmp")
temporary.write_text(f"{os.getpid()}\n", encoding="ascii")
os.replace(temporary, pid_path)
inode_temporary = pid_path.with_name(pid_path.name + ".inode.tmp")
inode_path = pid_path.with_name(pid_path.name + ".inode")
inode_temporary.write_text(f"{pid_path.stat().st_ino}\n", encoding="ascii")
os.replace(inode_temporary, inode_path)
os.environ.pop("CLAUDE_TRANSCRIPT_PATH", None)
os.environ.pop("CLAUDE_SESSION_ID", None)
os.execv(argv[0], argv)
' "$pid_file" "$output_file" "$@"
}

resolve_session_identity() {
  local harness="$1" session_id="$2" session_cwd="$3" by_session_id="${4:-}"
  local spawn_ledger="$SCRIPT_DIR/lanes/spawn_ledger.py"
  [ -f "$spawn_ledger" ] || return 1
  retire_run python3 -c '
import importlib.util
import os
import pathlib
import stat
import sys

module_path, harness, session_id, cwd, by_session_id = sys.argv[1:]
spec = importlib.util.spec_from_file_location("launch_seat_spawn_ledger", module_path)
if spec is None or spec.loader is None:
    raise SystemExit(1)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
if harness == "claude":
    env = dict(os.environ)
    env.pop("CLAUDE_SESSION_ID", None)
    # By id: the unique <projects>/*/<id>.jsonl, whatever directory it is in.
    transcript = module.resolve_claude_transcript(
        session_id=session_id,
        cwd=pathlib.Path(cwd),
        environ=env,
        seat_id=session_id if by_session_id == "by-id" else None,
    )
    if transcript is None:
        raise SystemExit(1)
    try:
        print(
            f"{transcript.path}\t{transcript.device}\t"
            f"{transcript.inode}\t{transcript.mtime_ns}"
        )
    finally:
        transcript.close()
elif harness == "omp":
    path = module.resolve_omp_transcript(session_id)
    if path is None:
        raise SystemExit(1)
    metadata = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(metadata.st_mode):
        raise SystemExit(1)
    print(f"{path}\t{metadata.st_dev}\t{metadata.st_ino}\t{metadata.st_mtime_ns}")
else:
    raise SystemExit(1)
' "$spawn_ledger" "$harness" "$session_id" "$session_cwd" "$by_session_id" 2>/dev/null
}

resolve_workspace_surface() {
  local workspace="$1" listed
  cmux_build cmux_call_surface_list "$cmux_bin" "$workspace"
  listed=$("${cmux_call[@]}" 2>/dev/null) ||
    return 1
  printf '%s\n' "$listed" | awk '
    {
      for (field = 1; field <= NF; field++) {
        if ($field ~ /^surface:[0-9]+$/ && !seen[$field]++) {
          surface = $field
          count++
        }
      }
    }
    END {
      if (count == 1) print surface
      else exit 1
    }'
}

# Claude creates its transcript at start, so the file existing proves nothing:
# only the exact kickoff text inside the bound transcript shows submission.
claude_transcript_has_kickoff() {
  local identity transcript_path
  identity=$(resolve_session_identity "$harness" "$claude_session_binding" "$cwd") ||
    return 1
  transcript_path=${identity%%$'\t'*}
  python3 -c '
import json
import sys

path, marker = sys.argv[1:]

def contains_marker(value):
    if isinstance(value, str):
        return value == marker
    if isinstance(value, list):
        return any(contains_marker(item) for item in value)
    if isinstance(value, dict):
        return any(contains_marker(item) for item in value.values())
    return False

try:
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if contains_marker(event):
                raise SystemExit(0)
except (OSError, UnicodeError):
    pass
raise SystemExit(1)
' "$transcript_path" "$pointer" 2>/dev/null
}

kickoff_transcript_appeared() {
  local discover_rc=0
  if [ "$harness" = claude ]; then
    claude_transcript_has_kickoff
    return
  fi
  discover_omp_session_id "$cwd" "$omp_session_baseline" "$pointer" >/dev/null ||
    discover_rc=$?
  # Ambiguity still proves that the kickoff reached a transcript. The normal
  # identity-resolution gate below refuses to bind either candidate.
  [ "$discover_rc" -eq 0 ] || [ "$discover_rc" -eq 3 ]
}

kickoff_submission_observed() {
  local pane_rc=0 pane_reason
  pane_reason=$(python3 "$SCRIPT_DIR/watch-pane-prompt.py" --check-only \
    --cmux "$cmux_bin" --workspace "$ws" --reject-input="$pointer" \
    2>&1 >/dev/null) || pane_rc=$?
  case "$pane_rc" in
    0) return 0 ;;
    # A trust or permission dialog is on screen: another Enter would answer it
    # blindly, so stop without retrying.
    3) refuse "launch_seat_kickoff_blocked_by_prompt" ;;
    # The exact kickoff is still in the input box: nothing else can overrule it.
    8) case "$pane_reason" in
         *pane_input_still_visible*) return 1 ;;
       esac ;;
  esac
  # The shared pane matcher certifies absence only when the exact kickoff and
  # every other non-empty input are gone. Capture failures and ambiguous wraps
  # do not certify submission; only the kickoff text in a transcript does.
  kickoff_transcript_appeared
}

wait_for_kickoff_submission() {
  local elapsed=0
  while [ "$elapsed" -le "$KICKOFF_SUBMISSION_WAIT_SECONDS" ]; do
    kickoff_submission_observed && return 0
    [ "$elapsed" -lt "$KICKOFF_SUBMISSION_WAIT_SECONDS" ] || break
    sleep 1
    elapsed=$((elapsed + 1))
  done
  return 1
}

# The first Enter can be dropped while the input box is still taking the pasted
# kickoff, so one resend is not enough proof either way. Resend up to
# KICKOFF_SUBMISSION_RETRIES times, resolving the surface afresh and re-checking
# the pane after each key, and stop at the first observed submission.
confirm_kickoff_submission() {
  local surface attempt=0
  wait_for_kickoff_submission && return 0
  while [ "$attempt" -lt "$KICKOFF_SUBMISSION_RETRIES" ]; do
    attempt=$((attempt + 1))
    surface=$(resolve_workspace_surface "$ws") || return 1
    cmux_build cmux_call_send_key "$cmux_bin" surface "$surface" return
    "${cmux_call[@]}" || return 1
    wait_for_kickoff_submission && return 0
  done
  return 1
}

# Resolve an OMP model's context window from the catalog. Tests inject a frozen
# file; production asks OMP only when that seam is unset.
resolve_omp_context_window() {
  local model="$1" catalog
  if [ "${LAUNCH_SEAT_OMP_CATALOG+x}" = x ]; then
    [ -f "$LAUNCH_SEAT_OMP_CATALOG" ] || return 1
    catalog=$(<"$LAUNCH_SEAT_OMP_CATALOG") || return 1
  else
    catalog=$(omp models --json 2>/dev/null) || return 1
  fi
  printf '%s' "$catalog" | python3 -c '
import json
import sys

model = sys.argv[1]
catalog = json.load(sys.stdin)
models = catalog.get("models") if isinstance(catalog, dict) else None
if not isinstance(models, list):
    raise SystemExit(1)
for entry in models:
    if isinstance(entry, dict) and entry.get("selector") == model:
        window = entry.get("contextWindow")
        if type(window) is not int or window <= 0:
            raise SystemExit(1)
        print(window)
        raise SystemExit(0)
raise SystemExit(1)
' "$model" 2>/dev/null
}

# --- CX5 / NY-145: refuse a shared primary SoT-bearing clone; require --worktree ---
git_common_dir_abs() {
  local target="$1" common
  common=$(git -C "$target" rev-parse --git-common-dir 2>/dev/null) || return 1
  case "$common" in
    /*) resolve_abs "$common" ;;
    *) resolve_abs "$target/$common" ;;
  esac
}

# Unset OR empty LAUNCH_SEAT_SOT_REPOS both mean "use the default list" —
# an accidentally-empty override (e.g. LAUNCH_SEAT_SOT_REPOS="") never
# silently disables the shared-clone protection. There is deliberately no
# way to configure zero SoT-bearing repos; a name that will never match any
# real repo basename is the escape hatch if that is ever genuinely wanted.
sot_bearing_repo_names() {
  if [ -n "${LAUNCH_SEAT_SOT_REPOS:-}" ]; then
    printf '%s' "$LAUNCH_SEAT_SOT_REPOS" | tr ':' ' '
  else
    printf '%s' foundry
  fi
}

# Prints the repo's toplevel path and exits 0 when $1 is the PRIMARY checkout
# (not a linked worktree) of a repo whose basename is configured SoT-bearing
# (config mechanism: LAUNCH_SEAT_SOT_REPOS env override, colon-separated;
# default a single-entry list, "foundry" — see PR body D-record). Exits 1 for
# a non-repo path, a linked worktree of any repo, or a primary clone of a
# repo that is not on the SoT-bearing list.
cwd_is_shared_sot_primary_clone() {
  local target="$1" toplevel common common_abs git_dir_abs base name matched
  [ -d "$target" ] || return 1
  toplevel=$(git -C "$target" rev-parse --show-toplevel 2>/dev/null) || return 1
  common=$(git -C "$target" rev-parse --git-common-dir 2>/dev/null) || return 1
  case "$common" in
    /*) common_abs=$(resolve_abs "$common") ;;
    *) common_abs=$(resolve_abs "$target/$common") ;;
  esac
  git_dir_abs=$(resolve_abs "$toplevel/.git")
  [ "$common_abs" = "$git_dir_abs" ] || return 1
  base=$(basename "$toplevel")
  matched=0
  set -f
  for name in $(sot_bearing_repo_names); do
    if [ "$base" = "$name" ]; then
      matched=1
    fi
  done
  set +f
  [ "$matched" -eq 1 ] || return 1
  printf '%s\n' "$toplevel"
  return 0
}

guard_scratch() {
  local scratch_abs cwd_abs ancestor repo_root=""
  scratch_abs=$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve())' "$scratch")
  cwd_abs=$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve())' "$cwd")
  [ "$scratch_abs" != / ] || refuse "launch_seat_scratch_unsafe"
  case "$scratch_abs/" in
    "$cwd_abs/"*) refuse "launch_seat_scratch_unsafe" ;;
    "$HOME/.claude/"*|"$HOME/.omp/"*) refuse "launch_seat_scratch_unsafe" ;;
  esac
  ancestor="$scratch_abs"
  while [ ! -e "$ancestor" ] && [ "$ancestor" != / ]; do ancestor=${ancestor%/*}; [ -n "$ancestor" ] || ancestor=/; done
  repo_root=$(git -C "$ancestor" rev-parse --show-toplevel 2>/dev/null) || true
  if [ -n "$repo_root" ]; then
    case "$scratch_abs/" in "$repo_root/"*) refuse "launch_seat_scratch_unsafe" ;; esac
  fi
}
# Prints the path of the work-audit report, which lists what is taking the
# space. LAUNCH_SEAT_DISK_AUDIT_REPORT names it directly; otherwise it is
# claude-toolkit/work-audit/latest.txt under XDG_STATE_HOME, which defaults to
# $HOME/.local/state. With none of these set it prints nothing, and the
# refusal goes without report lines.
disk_audit_report_path() {
  if [ -n "${LAUNCH_SEAT_DISK_AUDIT_REPORT:-}" ]; then
    printf '%s\n' "$LAUNCH_SEAT_DISK_AUDIT_REPORT"
  elif [ -n "${XDG_STATE_HOME:-}" ]; then
    printf '%s\n' "$XDG_STATE_HOME/claude-toolkit/work-audit/latest.txt"
  elif [ -n "${HOME:-}" ]; then
    printf '%s\n' "$HOME/.local/state/claude-toolkit/work-audit/latest.txt"
  fi
}

# Prints the free-disk floor in GB. A supplied --disk-floor wins, and an empty
# one is invalid; otherwise LAUNCH_SEAT_DISK_FLOOR_GB, otherwise 30. Reads no
# disk.
resolve_disk_floor() {
  local f
  if [ "${disk_floor_set:-0}" -eq 1 ]; then
    f="$disk_floor"
  else
    f="${LAUNCH_SEAT_DISK_FLOOR_GB:-30}"
  fi
  case "$f" in
    ''|*[!0-9]*) refuse "launch_seat_disk_floor_invalid" ;;
  esac
  [ "$f" -ge 0 ] || refuse "launch_seat_disk_floor_invalid"
  printf '%s' "$f"
}

# Refuses unless the volume that holds $2 has at least $1 GB free. $2 may be
# relative or not exist yet: it is made absolute the same way guard_scratch
# does, then df reads its nearest existing ancestor. A floor of 0 reads no
# disk.
check_disk_floor() {
  local f="$1" target="$2" target_abs ancestor df_bin df_out avail_kb free_gb report
  [ "$f" -ne 0 ] || return 0
  target_abs=$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve())' "$target") ||
    refuse "launch_seat_disk_floor_unreadable"
  case "$target_abs" in /*) ;; *) refuse "launch_seat_disk_floor_unreadable" ;; esac
  ancestor="$target_abs"
  while [ ! -e "$ancestor" ] && [ "$ancestor" != / ]; do
    ancestor=${ancestor%/*}
    [ -n "$ancestor" ] || ancestor=/
  done
  [ -e "$ancestor" ] || refuse "launch_seat_disk_floor_unreadable"
  df_bin="${LAUNCH_SEAT_DF:-df}"
  df_out=$("$df_bin" -k "$ancestor" 2>/dev/null) || refuse "launch_seat_disk_floor_unreadable"
  avail_kb=$(printf '%s\n' "$df_out" | awk 'NR==2 && $4 ~ /^[0-9]+$/ { print $4; exit }')
  case "$avail_kb" in
    ''|*[!0-9]*) refuse "launch_seat_disk_floor_unreadable" ;;
  esac
  free_gb=$(( avail_kb / 1048576 ))
  if [ "$free_gb" -lt "$f" ]; then
    printf 'launch_seat_disk_floor: free=%sGB floor=%sGB (ancestor=%s)\n' "$free_gb" "$f" "$ancestor" >&2
    report=$(disk_audit_report_path)
    if [ -n "$report" ] && [ -f "$report" ]; then
      # Up to three lines that look like root entries (a path or "root").
      awk '
        ($0 ~ /^[[:space:]]*\/[^ ]/ || $0 ~ /root/) { print "  " $0; c++; if (c >= 3) exit }
      ' "$report" >&2 || true
    fi
    refuse "launch_seat_disk_floor"
  fi
}



layout_scratch() {
  [ ! -L "$scratch" ] || refuse "launch_seat_scratch_unsafe"
  mkdir -p "$scratch"
  [ ! -L "$scratch/gh-state" ] || refuse "launch_seat_scratch_unsafe"
  mkdir -p "$scratch/gh-state"
  [ ! -L "$scratch/wait-reply.py" ] || refuse "launch_seat_scratch_unsafe"
  refuse_symlinked_helper_targets
  [ ! -L "$scratch/launch-ledger.tsv" ] || refuse "launch_seat_scratch_unsafe"
  [ ! -L "$scratch/seat-lifecycle.tsv" ] || refuse "launch_seat_scratch_unsafe"
  [ ! -L "$scratch/workspace.txt" ] || refuse "launch_seat_scratch_unsafe"
  local receipt
  for receipt in census-errors.txt gh-auth-status.txt git-head.txt git-status-short.txt gh-pr-list.json omp-usage.txt date-utc.txt cmux-workspace-list.txt burn-directive burn-directive.meta; do
    [ ! -L "$scratch/gh-state/$receipt" ] || refuse "launch_seat_scratch_unsafe"
  done
  cp "$SCRIPT_DIR/wait-reply.py" "$scratch/wait-reply.py"
  install_seat_helpers
  [ -e "$scratch/launch-ledger.tsv" ] || touch "$scratch/launch-ledger.tsv"
  [ -e "$scratch/seat-lifecycle.tsv" ] || touch "$scratch/seat-lifecycle.tsv"
}

# The three files the seat helpers write into a scratch; a symlink in any of
# those places would redirect the install, so both install paths refuse first.
refuse_symlinked_helper_targets() {
  [ ! -L "$scratch/log.sh" ] || refuse "launch_seat_scratch_unsafe"
  [ ! -L "$scratch/ping.sh" ] || refuse "launch_seat_scratch_unsafe"
  [ ! -L "$scratch/notify-owner.path" ] || refuse "launch_seat_scratch_unsafe"
}

# A DIRECTOR / ROLL seat (and a continuation, which is one's successor) gets
# `log.sh` and `ping.sh` in its scratch, so state lines and pings are written
# by a tool and never by an inline echo/date/redirect or a prose command line.
# A hand-started seat gets the same files from `watch --install-helpers`.
install_seat_helpers() {
  case "${kind:-}" in DIRECTOR|ROLL|continuation) ;; *) return 0 ;; esac
  copy_seat_helpers
}

# ping.sh learns the notifier from `notify-owner.path`, resolved here the same
# way the launcher's own notifier is (LAUNCH_SEAT_NEEDS_ANDREW, else the sibling
# launchd-kit), so the helper carries no home path of its own.
copy_seat_helpers() {
  local helper notifier="${LAUNCH_SEAT_NEEDS_ANDREW:-$SCRIPT_DIR/../launchd-kit/notify-owner.sh}"
  for helper in seat-log.sh seat-ping.sh; do
    [ -f "$SCRIPT_DIR/$helper" ] && [ ! -L "$SCRIPT_DIR/$helper" ] || refuse "launch_seat_seat_helper_missing"
  done
  cp "$SCRIPT_DIR/seat-log.sh" "$scratch/log.sh"
  cp "$SCRIPT_DIR/seat-ping.sh" "$scratch/ping.sh"
  chmod 755 "$scratch/log.sh" "$scratch/ping.sh"
  case "$notifier" in
    /*) ;;
    *) notifier="$PWD/$notifier" ;;
  esac
  printf '%s\n' "$notifier" >"$scratch/notify-owner.path"
}

# Snapshot one time-boxed burn override into gh-state. Missing or empty
# directives dir resolves to the explicit token `none`. Two active files
# refuse. Does not change routing or spend.
snapshot_burn_directive() {
  local harness_root="$SCRIPT_DIR/.."
  local helper="$harness_root/skills/launch-seat/burn_directive.py"
  [ -f "$helper" ] && [ ! -L "$helper" ] || refuse "launch_seat_directive_helper_missing"
  local directives_dir
  if [ -n "${LAUNCH_SEAT_DIRECTIVES_DIR:-}" ]; then
    directives_dir="$LAUNCH_SEAT_DIRECTIVES_DIR"
  else
    directives_dir="$harness_root/roadmaps/directives"
  fi
  case "$directives_dir" in
    /*) ;;
    *) directives_dir="$cwd/$directives_dir" ;;
  esac
  local now_args=()
  if [ -n "${LAUNCH_SEAT_DIRECTIVE_NOW:-}" ]; then
    now_args=(--now "$LAUNCH_SEAT_DIRECTIVE_NOW")
  fi
  local rc=0 err
  err=$(python3 "$helper" snapshot --dir "$directives_dir" --receipt "$scratch/gh-state" ${now_args[@]+"${now_args[@]}"} 2>&1 >/dev/null) || rc=$?
  if [ "$rc" -ne 0 ]; then
    refuse "${err:-launch_seat_directive_failed}"
  fi
}

watch_scratch_has_only_retry_files() {
  local watch_scratch="$1" item registry_seen=0
  [ -d "$watch_scratch" ] && [ ! -L "$watch_scratch" ] || return 1
  for item in "$watch_scratch"/* "$watch_scratch"/.[!.]* "$watch_scratch"/..?*; do
    [ -e "$item" ] || [ -L "$item" ] || continue
    case "$item" in
      "$watch_scratch/cleanup-items.tsv")
        [ -f "$item" ] && [ ! -L "$item" ] || return 1
        registry_seen=1
        ;;
      "$watch_scratch/wait-reply.py")
        [ -f "$item" ] && [ ! -L "$item" ] &&
          cmp -s "$SCRIPT_DIR/wait-reply.py" "$item" || return 1
        ;;
      *) return 1 ;;
    esac
  done
  [ "$registry_seen" -eq 1 ]
}

layout_watch_scratch() {
  local watch_scratch="$1"
  if [ -e "$watch_scratch" ] || [ -L "$watch_scratch" ]; then
    watch_scratch_has_only_retry_files "$watch_scratch" ||
      refuse "launch_seat_watch_unarmed"
  else
    mkdir -p "$watch_scratch"
    printf 'repo\tpath\tkind\tseat\trow\tcreated_at\n' >"$watch_scratch/cleanup-items.tsv"
  fi
  chmod 700 "$watch_scratch"
  chmod 600 "$watch_scratch/cleanup-items.tsv"
  cp "$SCRIPT_DIR/wait-reply.py" "$watch_scratch/wait-reply.py"
}

# Reads the inode `detach_watcher` recorded for a pid-file at write time
# (the sibling "$pid_file.inode" file), so a later caller can prove the
# pid-file it is about to trust is the exact file that was written, not a
# same-content replacement. Missing/legacy state (no sibling file) prints
# nothing — watcher_process_matches then refuses rather than skipping the
# check, per the "missing recorded inode" decision below.
watcher_pid_file_inode() {
  local pid_file="$1" inode_file="$1.inode" value
  [ -f "$inode_file" ] && [ ! -L "$inode_file" ] || return 0
  read -r value <"$inode_file" 2>/dev/null || return 0
  printf '%s\n' "$value"
}

watcher_process_matches() {
  local watcher_pid="$1" pid_file="$2" expected_inode="${3-}" recorded_pid command_line current_inode
  case "$watcher_pid" in ''|*[!0-9]*) return 1 ;; esac
  [ -f "$pid_file" ] && [ ! -L "$pid_file" ] || return 1
  # No optional skip: a caller that cannot supply the inode it recorded at
  # write time (legacy state, or a call site that forgot to wire $3) is
  # refused rather than silently accepted — see brief DI21 r2.
  [ -n "$expected_inode" ] || return 1
  current_inode=$(stat -f %i "$pid_file" 2>/dev/null) ||
    current_inode=$(stat -c %i "$pid_file" 2>/dev/null) || return 1
  [ "$current_inode" = "$expected_inode" ] || return 1
  read -r recorded_pid <"$pid_file" || return 1
  [ "$recorded_pid" = "$watcher_pid" ] || return 1
  command_line=$("${LAUNCH_SEAT_PS:-ps}" -ww -p "$watcher_pid" -o command= 2>/dev/null) ||
    return 1
  case "$command_line" in
    *launch-seat.sh\ watch\ *) return 0 ;;
    *) return 1 ;;
  esac
}

cleanup_watch_scratch_if_unowned() {
  local watch_scratch="$1"
  # bash 5.3: a same-statement `local a=... b="$a/x"` treats $a as unset
  # while evaluating b's RHS under `set -u` — a pre-existing latent bug in
  # this exact declaration, surfaced by the new production-path test below.
  # Split, not a behavior change.
  local pid_file="$watch_scratch/watcher.pid" recorded_pid="" expected_inode
  if [ -f "$pid_file" ] && [ ! -L "$pid_file" ]; then
    read -r recorded_pid <"$pid_file" || recorded_pid=""
  fi
  expected_inode=$(watcher_pid_file_inode "$pid_file")
  if watcher_process_matches "$recorded_pid" "$pid_file" "$expected_inode"; then
    return 1
  fi
  [ -d "$watch_scratch" ] && [ ! -L "$watch_scratch" ] || return 0
  # A header-only registry owns no worktree and may be removed with the other
  # launcher-only files. A registry with a row is the durable ownership record
  # for a worktree this launch created, so a failed workspace must preserve it.
  if [ -f "$watch_scratch/cleanup-items.tsv" ] && [ ! -L "$watch_scratch/cleanup-items.tsv" ] &&
    [ "$(cat "$watch_scratch/cleanup-items.tsv" 2>/dev/null)" = $'repo\tpath\tkind\tseat\trow\tcreated_at' ]; then
    rm -f -- "$watch_scratch/cleanup-items.tsv"
  fi
  rm -f -- \
    "$watch_scratch/wait-reply.py" \
    "$watch_scratch/watcher.pid" \
    "$watch_scratch/watcher.pid.inode" \
    "$watch_scratch/watcher.ready" \
    "$watch_scratch/watcher.out" \
    "$watch_scratch/WRAP" \
    "$watch_scratch/STOP" \
    "$watch_scratch/GROWTH-WARN" \
    "$watch_scratch/GROWTH-WARN.seen" \
    "$watch_scratch/growth-wait.lock"
  rmdir "$watch_scratch" 2>/dev/null || true
}

# DH2 r5 / H1: birth_grace_seconds is resolved here once, so watch_command
# (the retry loop that owns the grace) and launch_command (the parent whose
# own arm-wait ceiling must never fall short of that grace) always agree on
# the same value with the same default and the same validation. Prints the
# resolved value on success; a non-empty non-digit or non-positive override
# returns 1 with nothing printed, so callers refuse with their own message
# rather than let a leaked bash diagnostic stand in for it.
resolve_birth_grace_seconds() {
  local value=${LAUNCH_SEAT_BIRTH_GRACE_SECONDS:-90}
  case "$value" in *[!0-9]*) return 1 ;; esac
  [ "$value" -gt 0 ] || return 1
  printf '%s\n' "$value"
}

resolve_transcript_wait_seconds() {
  local value=${LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS-180}
  case "$value" in ''|*[!0-9]*) return 1 ;; esac
  [ "$value" -gt 0 ] && [ "$value" -le 600 ] || return 1
  printf '%s\n' "$value"
}

file_size_bytes() {
  wc -c <"$1" 2>/dev/null | tr -d ' '
}

transcript_activity_snapshot() {
  local transcript_path="$1" session_id="$2" subagents_dir subagent_path
  local subagent_mtime subagent_size
  transcript_activity_path=$transcript_path
  transcript_activity_mtime=$(file_mtime_epoch "$transcript_path") || return 1
  transcript_activity_size=$(file_size_bytes "$transcript_path") || return 1
  transcript_activity_snapshot_text="$transcript_path"$'\t'"$transcript_activity_mtime"$'\t'"$transcript_activity_size"
  subagents_dir="${transcript_path%/*}/$session_id/subagents"
  if [ -d "$subagents_dir" ] && [ ! -L "$subagents_dir" ]; then
    for subagent_path in "$subagents_dir"/*.jsonl; do
      [ -f "$subagent_path" ] && [ ! -L "$subagent_path" ] || continue
      subagent_mtime=$(file_mtime_epoch "$subagent_path") || return 1
      subagent_size=$(file_size_bytes "$subagent_path") || return 1
      transcript_activity_snapshot_text+=$'\n'"$subagent_path"$'\t'"$subagent_mtime"$'\t'"$subagent_size"
      transcript_activity_size=$((transcript_activity_size + subagent_size))
      if [ "$subagent_mtime" -gt "$transcript_activity_mtime" ]; then
        transcript_activity_path=$subagent_path
        transcript_activity_mtime=$subagent_mtime
      fi
    done
  fi
}
transcript_activity_changed_path() {
  local before="$1" after="$2" parent="$3"
  transcript_activity_changed_path=$(
    printf '%s\036%s' "$before" "$after" | python3 -c '
import sys

parent = sys.argv[1]
before_text, separator, after_text = sys.stdin.read().partition("\x1e")
if not separator:
    raise SystemExit(1)

def snapshot(text):
    ordered = []
    values = {}
    for line in text.splitlines():
        path, mtime, size = line.split("\t")
        ordered.append(path)
        values[path] = (mtime, size)
    return ordered, values

before_order, before_values = snapshot(before_text)
after_order, after_values = snapshot(after_text)
for path in after_order:
    if path != parent and before_values.get(path) != after_values[path]:
        print(path)
        raise SystemExit
for path in before_order:
    if path != parent and path not in after_values:
        print(path)
        raise SystemExit
if before_values.get(parent) != after_values.get(parent):
    print(parent)
' "$parent"
  )
  [ -n "$transcript_activity_changed_path" ]
}


transcript_grew_within() {
  local transcript="$1" timeout="$2" elapsed=0 previous="" current
  while [ "$elapsed" -le "$timeout" ]; do
    if [ -f "$transcript" ] && [ ! -L "$transcript" ]; then
      current=$(file_size_bytes "$transcript") || current=""
      if [ -n "$current" ]; then
        if [ -n "$previous" ] && [ "$current" -gt "$previous" ]; then
          return 0
        fi
        previous=$current
      fi
    fi
    [ "$elapsed" -lt "$timeout" ] || break
    sleep 1
    elapsed=$((elapsed + 1))
  done
  return 1
}

notify_transcript_missing() {
  local notifier=${LAUNCH_SEAT_NEEDS_ANDREW:-"$SCRIPT_DIR/../launchd-kit/notify-owner.sh"}
  if [ ! -x "$notifier" ]; then
    printf 'launch-seat: notifier is not executable: %s\n' "$notifier" >&2
    return 1
  fi
  "$notifier" \
    "Sandboxed Claude transcript did not appear and grow; the process was stopped." \
    --source launch-seat.sh \
    --default "Inspect the launch scratch before retrying." >/dev/null 2>&1
}

ledger() {
  local ws="$1" pid="$2" status="$3" ts watch_override="${wrap_override:--}"
  # Column 12 is the watcher's rail override: a --wrap token count, or
  # "design" for a --design seat (the two refuse together).
  [ "${design_seat:-0}" -eq 0 ] || watch_override=design
  ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  ledger_last_ts=$ts
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    "$ts" "$kind" "$harness" "$model" "${thinking:-${effort:--}}" "$cwd" "$brief" \
    "$ws" "$pid" "$status" "${shared_clone_reason:--}" "$watch_override" \
    >>"$scratch/launch-ledger.tsv"
  [ "$status" = launched ] || launch_exit_recorded=1
}

launch_exit_guard() {
  local rc=$?
  [ "${launch_workspace_pending:-0}" -eq 1 ] || return "$rc"
  if [ "${launch_exit_recorded:-0}" -eq 0 ]; then
    [ -n "${pid:-}" ] || discover_new_pid
    if live_transcript_growing; then
      ledger "$ws" "$pid" watch_unarmed_seat_live
      print_rearm_instruction
      printf 'launch_seat_launch_incomplete\n' >&2
      return "$rc"
    fi
    if [ "$ws" = "$name" ]; then
      ledger "$ws" "${pid:--}" launch_refused
      printf 'LAUNCH-REFUSED workspace-leftover workspace=%s\n' "$ws" >&2
      printf 'launch_seat_launch_incomplete\n' >&2
      return "$rc"
    fi
    if [ -n "${pid:-}" ] && "${LAUNCH_SEAT_PS:-ps}" -p "$pid" >/dev/null 2>&1; then
      ledger "$ws" "$pid" watch_unarmed_unverified
      print_rearm_instruction
      printf 'launch_seat_launch_incomplete\n' >&2
      return "$rc"
    fi
    ledger "$ws" "${pid:--}" launch_refused
    cmux_build cmux_call_close_workspace "$cmux_bin" "$ws"
    if "${cmux_call[@]}"; then
      printf 'LAUNCH-REFUSED workspace-closed workspace=%s\n' "$ws" >&2
      [ "${watch_scratch_prelaid:-0}" -eq 0 ] ||
        cleanup_watch_scratch_if_unowned "$watch_scratch" || true
    else
      printf 'LAUNCH-REFUSED workspace-leftover workspace=%s\n' "$ws" >&2
    fi
    printf 'launch_seat_launch_incomplete\n' >&2
  elif [ "${pointer_unsent:-0}" -eq 1 ] && [ "${launch_incomplete_printed:-0}" -eq 0 ]; then
    # The pointer was not delivered (deliver_launch_pointer), so a launch
    # that stops anywhere after pointer_unsent is incomplete.
    echo 'launch_seat_launch_incomplete' >&2
  fi
  return "$rc"
}

# The cmux target of a launch action. Before any pointer-send failure it is the
# short ref. After one, a concurrent retire can reassign the short ref, so
# every later action targets the recorded workspace UUID, or "-" when the
# launch recorded none, and then no action is taken.
launch_action_target() {
  printf '%s\n' "${launch_cmux_target:-$ws}"
}

find_named_workspace() {
  local listed
  cmux_build cmux_call_workspace_list "$cmux_bin"
  listed=$("${cmux_call[@]}" 2>/dev/null) || return 1
  printf '%s\n' "$listed" | awk -v name="$name" '
    { for (i = 1; i <= NF; i++) if ($i == name)
        for (j = 1; j <= NF; j++) if ($j ~ /^workspace:[0-9]+$/) { candidate = $j; count++ } }
    END { if (count == 1) print candidate }'
}

discover_new_pid() {
  local candidates selected
  candidates=$("$pgrep_bin" "${pgrep_ready_args[@]}" 2>/dev/null) || return 0
  selected=$(select_launch_pid "${claude_session_binding:-}" "$candidates") || return 0
  [ -z "$selected" ] || pid=$selected
}

record_transcript_baseline() {
  local transcript size
  : >"$scratch/transcript-baseline.tsv"
  while IFS= read -r transcript; do
    size=$(file_size_bytes "$transcript") || continue
    printf '%s\t%s\n' "$transcript" "$size" >>"$scratch/transcript-baseline.tsv"
  done < <(live_transcript_paths)
}

live_transcript_paths() {
  local identity
  if [ -n "${session_id:-}" ]; then
    identity=$(resolve_session_identity "$harness" "$session_id" "$cwd") || identity=""
    if [ -n "$identity" ]; then
      printf '%s\n' "${identity%%$'\t'*}"
      return
    fi
  fi
  return 0
}

live_transcript_growing() {
  local transcript size baseline
  [ -n "${pid:-}" ] && "${LAUNCH_SEAT_PS:-ps}" -p "$pid" >/dev/null 2>&1 || return 1
  while IFS= read -r transcript; do
    [ -f "$transcript" ] && [ ! -L "$transcript" ] || continue
    size=$(file_size_bytes "$transcript") || continue
    baseline=$(awk -F '\t' -v path="$transcript" '$1 == path { print $2; found = 1; exit } END { if (!found) exit 1 }' "$scratch/transcript-baseline.tsv" 2>/dev/null) || continue
    [ "$size" -gt "$baseline" ] && return 0
  done < <(live_transcript_paths)
  return 1
}

print_rearm_instruction() {
  local rearm_target
  rearm_target=$(launch_action_target)
  if [ -n "${session_id:-}" ] && [ "$rearm_target" != - ]; then
    local rearm=("$SCRIPT_DIR/launch-seat.sh" watch --harness "$harness" --model "$model" --label "$name" --kind "${seat_kind:-$kind}" --scratch "$watch_scratch" --lifecycle-scratch "$scratch" --cwd "$cwd" --session-id "$session_id" --cmux "$cmux_bin" --workspace "$rearm_target")
    [ -z "${wrap_override:-}" ] || rearm+=(--wrap-tokens "$wrap_override")
    [ "${design_seat:-0}" -eq 0 ] || rearm+=(--design)
    printf 'RE-ARM: %s\n' "$(shell_line "${rearm[@]}")" >&2
  elif [ -n "${session_id:-}" ]; then
    printf 'WATCH-UNARMED live pid=%s workspace=%s workspace_uuid=- resolve the workspace UUID before re-arming\n' "$pid" "$ws" >&2
  else
    printf 'WATCH-UNARMED live pid=%s workspace=%s resolve session id before re-arming\n' "$pid" "$ws" >&2
  fi
}

refuse_watch_unarmed() {
  local watcher="${1:--}" reason="${2:-launch_seat_watch_unarmed}"
  if live_transcript_growing; then
    ledger "$ws" "$pid" watch_unarmed_seat_live
    lifecycle_append watch-unarmed "$name" "$harness" "$cwd" "$ws" "${session_id:--}" "$watcher" "$watch_scratch" - - - -
    print_rearm_instruction
    refuse "$reason"
  fi
  if [ -n "${pid:-}" ] && "${LAUNCH_SEAT_PS:-ps}" -p "$pid" >/dev/null 2>&1; then
    ledger "$ws" "$pid" watch_unarmed_unverified
    lifecycle_append watch-unarmed "$name" "$harness" "$cwd" "$ws" "${session_id:--}" "$watcher" "$watch_scratch" - - - -
    print_rearm_instruction
    refuse "$reason"
  fi
  ledger "$ws" "$pid" watch_unarmed
  lifecycle_append watch-unarmed "$name" "$harness" "$cwd" "$ws" "${session_id:--}" "$watcher" "$watch_scratch" - - - -
  resolve_refused_workspace
  refuse "$reason"
}

resolve_refused_workspace() {
  local launch_records close_cmd close_target
  close_target=$(launch_action_target)
  launch_records=$(awk -F '\t' -v w="$ws" \
    '$8 == w && $10 == "launched" { count++ } END { print count + 0 }' \
    "$scratch/launch-ledger.tsv")
  # Only the short ref can be ambiguous: an earlier launch on it may still own
  # it, so it is closed only when this launch is its one launched row. The
  # recorded workspace UUID names this launch's workspace alone, so earlier
  # uses of the short ref do not stop a close by UUID.
  cmux_build cmux_call_close_workspace "$cmux_bin" "$close_target"
  if [ "$close_target" != - ] &&
    { [ "$close_target" != "$ws" ] || [ "$launch_records" -eq 1 ]; } &&
    "${cmux_call[@]}"; then
    cleanup_watch_scratch_if_unowned "$watch_scratch" || true
    printf 'WATCH-UNARMED workspace-closed workspace=%s\n' "$close_target" >&2
    return
  fi

  [ "$close_target" != - ] || close_target=$ws
  cmux_build cmux_call_close_workspace "$cmux_bin" "$close_target"
  close_cmd=$(shell_line "${cmux_call[@]}")
  printf 'WATCH-UNARMED workspace-leftover workspace=%s\n' "$ws" >&2
  printf 'MANUAL CLOSE: %s\n' "$close_cmd" >&2
  refuse "launch_seat_watch_unarmed_workspace_leftover"
}

# --- Row claims at a fresh launch -------------------------------------------
# A fresh launch's ROWS line (or --rows) is parsed before anything is created,
# checked read-only before the first creation step (preflight), and written at
# the watcher-arm step (claim_launch_rows), after watcher.ready is verified and
# workspace.txt is written and before LAUNCHED. Every failure on the claim path
# refuses the launch; only a session link fails open, with one named finding.
# Each row-item call goes through launch_rows.py run, which bounds it and reaps
# its whole process group, and reads success from row-item's status line and
# tokens, never from the exit code alone.
#
# Sets launch_rows_verdict (ok|fail), launch_rows_rc (row-item's exit code, or
# - after a timeout) and launch_rows_token (the item on success, the failure
# token otherwise). A runner that fails, or a missing or malformed verdict, is
# fail - unparsed.
launch_rows_run() {
  local verdict="" rc=0
  launch_rows_verdict=fail; launch_rows_rc=-; launch_rows_token=unparsed
  verdict=$(python3 -I "$launch_rows_helper" run --timeout "$launch_rows_timeout" \
    --helper "$launch_rows_row_item" -- "$@" --harness launch-seat --agent "$name") || rc=$?
  if [ "$rc" -eq 0 ]; then
    if [[ "$verdict" =~ ^ok\ ([0-9]{1,9})\ ([A-Za-z0-9_.-]+)$ ]]; then
      launch_rows_verdict=ok
      launch_rows_rc=${BASH_REMATCH[1]}
      launch_rows_token=${BASH_REMATCH[2]}
    elif [[ "$verdict" =~ ^fail\ ([0-9]{1,9}|-)\ ([A-Za-z0-9_.-]+)$ ]]; then
      launch_rows_rc=${BASH_REMATCH[1]}
      launch_rows_token=${BASH_REMATCH[2]}
    fi
  fi
  # LS5a2 reads each call's verb, id, verdict, exit code and token from here,
  # a runner that itself failed included (fail - unparsed).
  launch_row_results+=("$1"$'\t'"$2"$'\t'"$launch_rows_verdict"$'\t'"$launch_rows_rc"$'\t'"$launch_rows_token")
}

# claim exits 1 with row_item_not_found when neither rm-<ID> nor <ID> exists;
# that one result means mint, never a refusal.
launch_rows_not_found() {
  [ "$launch_rows_verdict" = fail ] && [ "$launch_rows_rc" = 1 ] &&
    [ "$launch_rows_token" = row_item_not_found ]
}

# Read-only, before anything is created: every id must be claimable now, or
# mintable when it does not exist yet. row-item --check opens the ledger
# read-only and writes nothing; the launcher never opens LEDGER_DB itself.
#
# Holder identity. A launch claims under <name>@<session>, the session being
# watcher.ready field 2 (claim_launch_rows). Names match
# [A-Za-z0-9][A-Za-z0-9._-]{0,63} and carry no @, so the label is at most 101
# characters inside row-item's --seat grammar, and row-item compares holders as
# whole strings: a label is held by this launch alone. That session does not
# exist yet here, so the check asks for <name>@<fresh uuid4>, a label no one
# holds: any live claim, under this name or any other, is another holder's and
# refuses (row_item_held).
preflight_launch_rows() {
  local id verb preflight_uuid=""
  [ -n "${LEDGER_DB:-}" ] || refuse "launch_seat_rows_ledger_unset"
  preflight_uuid=$(python3 -I -c 'import uuid; print(uuid.uuid4())') || preflight_uuid=""
  [[ "$preflight_uuid" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    refuse "launch_seat_rows_claim_refused ${launch_row_ids[0]} claim holder_unminted"
  for id in "${launch_row_ids[@]}"; do
    verb=claim
    launch_rows_run claim "$id" --seat "$name@$preflight_uuid" --ttl 43200 --check
    if launch_rows_not_found; then
      verb=ensure
      launch_rows_run ensure "$id" --title "$id" --source "row:$id" --check
    fi
    [ "$launch_rows_verdict" = ok ] ||
      refuse "launch_seat_rows_claim_refused $id $verb $launch_rows_token"
  done
}

# The write point: claim each id under this launch's holder label,
# <name>@<watcher.ready field 2> (see preflight_launch_rows), minting it only
# after row_item_not_found, so an existing item never gets an `also at` note;
# then link this launch's session. A live claim another holder owns, a
# same-name launch from another scratch included, is row_item_held here too. A
# claim-path failure ends the seat (refuse_claimed_launch). LS5b adds its
# release step, from the predecessor's <name>@<session> label, before the
# claim.
#
# Two sets feed the refusal's HELD lines (release_launch_rows_after_stop):
# launch_row_attempted is every id this loop reached, recorded before its
# claim call runs, in claim order; launch_row_maybe_held is every id whose
# claim answered ok, plus the refusing id when its claim verdict is
# write-ambiguous: exit code - (the runner never saw row-item's exit: timeout,
# timeout_unreaped, unparsed) or exit 2 (row_item_ledger_failed,
# row_item_read_failed), so a claim the ledger wrote but the runner reported
# as a failure is still named. A conclusive refusal (exit 3, such as
# row_item_held) means the id is not this launch's, so it is never named.
claim_launch_rows() {
  local id verb
  # Unreachable: the watcher.ready check before the write point already
  # requires field 2 to equal session_id. Kept because the holder label is
  # built from it, and an empty field would leave the label <name>@, which
  # is not launch-unique.
  [ -n "$ready_session" ] && [ "$ready_session" = "$session_id" ] ||
    refuse_claimed_launch "${launch_row_ids[0]}" claim session_mismatch
  launch_rows_holder="$name@$ready_session"
  for id in "${launch_row_ids[@]}"; do
    verb=claim
    launch_row_attempted+=("$id")
    launch_rows_run claim "$id" --seat "$launch_rows_holder" --ttl 43200
    if launch_rows_not_found; then
      verb=ensure
      launch_rows_run ensure "$id" --title "$id" --source "row:$id"
      if [ "$launch_rows_verdict" = ok ]; then
        verb=claim
        launch_rows_run claim "$id" --seat "$launch_rows_holder" --ttl 43200
      fi
    fi
    if [ "$launch_rows_verdict" != ok ]; then
      if [ "$verb" = claim ] && { [ "$launch_rows_rc" = - ] || [ "$launch_rows_rc" = 2 ]; }; then
        launch_row_maybe_held+=("$id")
      fi
      refuse_claimed_launch "$id" "$verb" "$launch_rows_token"
    fi
    launch_row_claimed+=("$id")
    launch_row_maybe_held+=("$id")
    launch_rows_run link-session "$id" "$ready_session"
    [ "$launch_rows_verdict" = ok ] ||
      launch_row_findings+=("launch_seat_items_finding $id link-session $launch_rows_token")
  done
}

# --- Row moves at a continuation launch ---------------------------------------
# A continuation's ids come from its packet's ITEMS: line (launch_rows.py parse
# --grammar items), never from a ROWS line. They are moved at the same write
# point as a fresh launch's claims, after watcher.ready is verified and
# workspace.txt is written, and never refuse the launch: a row that does not
# end held by this launch is one finding on stderr after LAUNCHED,
#   launch_seat_rows_continuation_unmoved <ID> <verb> <token>
# Per id, in packet order: `release <ID> --from <predecessor>@<its session>
# --to <name>@<session>` (its verdict is recorded, never acted on: --to is only
# a note and leaves the row open), then always a `claim` under this launch's
# holder, minting the item (launch_seat_items_minted <ID>) on
# row_item_not_found, then the session link a fresh claim gets. The
# predecessor is the label the packet's name carries (handoff-<label>.txt,
# which resolve_continued_kind checked against the lifecycle); its session is
# the one its latest `watch` row after its latest `launch` row in this
# scratch's seat-lifecycle.tsv records. With no such row (a --no-watch or
# unarmed predecessor) there is no release, and a claim that then fails is
# reported as `release predecessor_session_unknown`. --from never comes from
# the packet's text or from the item's current holder. Every event's actor is
# this launch's own name (launch_rows_run's --agent). A claim whose verdict is
# write-ambiguous (exit code - or 2) is also named
#   launch_seat_rows_continuation_maybe_held <ID>
# With LEDGER_DB unset, no session, or --no-watch, no row-item call runs and
# every id gets its finding (ledger_unset, session_unknown).
continuation_predecessor_session() {
  local label="$1" session
  session=$(awk -F '\t' -v label="$label" '
    $3 == label && $2 == "launch" { seen = 1; s = "" }
    $3 == label && $2 == "watch" && seen { s = $7 }
    END { print s }
  ' "$(lifecycle_path)" 2>/dev/null) || session=""
  [[ "$session" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || session=""
  printf '%s\n' "$session"
}

continue_launch_items() {
  local id verb predecessor="" predecessor_session="" holder unmoved_token=""
  if [ "$no_watch" -eq 1 ] || [ -z "${ready_session:-}" ] || [ "$ready_session" != "${session_id:-}" ]; then
    unmoved_token=session_unknown
  elif [ -z "${LEDGER_DB:-}" ]; then
    unmoved_token=ledger_unset
  fi
  if [ -n "$unmoved_token" ]; then
    for id in "${launch_item_ids[@]}"; do
      launch_row_findings+=("launch_seat_rows_continuation_unmoved $id claim $unmoved_token")
    done
    return 0
  fi
  predecessor=$(continued_label "$brief") || predecessor=""
  [ -z "$predecessor" ] || predecessor_session=$(continuation_predecessor_session "$predecessor")
  holder="$name@$ready_session"
  for id in "${launch_item_ids[@]}"; do
    if [ -n "$predecessor_session" ]; then
      launch_rows_run release "$id" --from "$predecessor@$predecessor_session" --to "$holder"
    fi
    verb=claim
    launch_rows_run claim "$id" --seat "$holder" --ttl 43200
    if launch_rows_not_found; then
      verb=ensure
      launch_rows_run ensure "$id" --title "$id" --source "row:$id"
      if [ "$launch_rows_verdict" = ok ]; then
        launch_row_findings+=("launch_seat_items_minted $id")
        verb=claim
        launch_rows_run claim "$id" --seat "$holder" --ttl 43200
      fi
    fi
    if [ "$launch_rows_verdict" = ok ]; then
      launch_row_claimed+=("$id")
      launch_rows_run link-session "$id" "$ready_session"
      [ "$launch_rows_verdict" = ok ] ||
        launch_row_findings+=("launch_seat_items_finding $id link-session $launch_rows_token")
      continue
    fi
    if [ -z "$predecessor_session" ]; then
      launch_row_findings+=("launch_seat_rows_continuation_unmoved $id release predecessor_session_unknown")
    else
      launch_row_findings+=("launch_seat_rows_continuation_unmoved $id $verb $launch_rows_token")
    fi
    if [ "$verb" = claim ] && { [ "$launch_rows_rc" = - ] || [ "$launch_rows_rc" = 2 ]; }; then
      launch_row_findings+=("launch_seat_rows_continuation_maybe_held $id")
    fi
  done
}

# The seat process still is this launch's seat: its command line (Claude: the
# one --session-id; OMP: exactly the argv this launch rendered into start,
# after argv0, so an optional argument such as --hook is part of the match)
# and a start no more than 120 s before this launch's `launched` row, read
# live under a bounded gate deadline. Anything else matches nothing, and no
# signal is sent.
refused_seat_identity_holds() {
  local rc=0 rendered=""
  [ "$harness" != omp ] || rendered=$(process_line "${start[@]:1}")
  retire_deadline=$(retire_deadline_after "$RETIRE_GATE_SECONDS") || retire_deadline=""
  [ -n "$retire_deadline" ] || return 1
  retire_process_identity_matches "$pid" "$harness" "$session_id" "$cwd" "$model" \
    "$thinking" "$launch_launched_ts" "$rendered" || rc=$?
  retire_deadline=""
  return "$rc"
}

# One `ps -A -o pid=,ppid=,pgid=` read of the whole process table under a
# bounded gate deadline. Fails when the read fails or times out, or when any
# line is not exactly three decimal fields.
refused_seat_process_table() {
  local table rc=0
  retire_deadline=$(retire_deadline_after "$RETIRE_GATE_SECONDS") || retire_deadline=""
  [ -n "$retire_deadline" ] || return 1
  table=$(retire_run "${LAUNCH_SEAT_PS:-ps}" -A -o pid=,ppid=,pgid= 2>/dev/null) || rc=$?
  retire_deadline=""
  [ "$rc" -eq 0 ] || return 1
  printf '%s\n' "$table" | awk '
    NF != 3 || $1 !~ /^[0-9]+$/ || $2 !~ /^[0-9]+$/ || $3 !~ /^[0-9]+$/ { exit 1 }' ||
    return 1
  printf '%s\n' "$table"
}

# The seat's process tree and process groups, read once before the first
# signal. refused_seat_tree gets the recorded pid, then every pid whose
# parent-pid chain reaches it in that one process-table read; refused_seat_groups
# gets the process group of every pid in that tree. The recorded pid can be a
# sandbox wrapper (`codex sandbox ... -- claude ...`) whose Claude child
# outlives it, so the pid's absence alone never reads as the seat gone.
# Fails, leaving the recorded pid alone in the tree and no group, when the
# read fails (refused_seat_process_table) or does not list the recorded pid;
# the caller then never reports the seat observed gone.
refused_seat_snapshot_tree() {
  local table walked kind value
  refused_seat_tree=("$pid")
  refused_seat_groups=()
  table=$(refused_seat_process_table) || return 1
  walked=$(printf '%s\n' "$table" | awk -v root="$pid" '
    { parent[$1 + 0] = $2 + 0; group[$1 + 0] = $3 + 0; if ($1 + 0 == root + 0) seen = 1 }
    END {
      if (!seen) exit 1
      tree[root + 0] = 1
      do {
        grew = 0
        for (p in parent) {
          if (!(p in tree) && (parent[p] in tree)) { tree[p] = 1; grew = 1; print "pid", p }
        }
      } while (grew)
      for (p in tree) if (!(group[p] in named)) { named[group[p]] = 1; print "group", group[p] }
    }') || return 1
  while read -r kind value; do
    case "$kind" in
      pid) refused_seat_tree+=("$value") ;;
      group) refused_seat_groups+=("$value") ;;
    esac
  done <<<"$walked"
  [ "${#refused_seat_groups[@]}" -gt 0 ]
}

# True only when ps reads every pid in refused_seat_tree absent under
# retire_pid_state's rule (a silent exit 1; present or unknown is not gone),
# and then one fresh process-table read lists no process in any group of
# refused_seat_groups (a fork inherits its parent's process group, so this
# also sees a child forked after the snapshot that stayed in its group). A
# failed or unparsable read is not gone. With no snapshot there are no groups
# to read, only the pids are waited on, and stop_refused_seat never reports
# that stop as observed gone.
#
# This is an observation, never a proof that the seat exited. No unprivileged
# read can follow every descendant: a child can leave any pid tree, process
# group or session (setsid, setpgid into a new group, a reparent to pid 1)
# and keep running where ps shows no link back to the seat. So the result
# never frees a claim or forces a close; it only picks the HELD reason
# (release_launch_rows_after_stop).
refused_seat_tree_gone() {
  local member table
  for member in "${refused_seat_tree[@]}"; do
    [ "$(retire_pid_state "$member")" = absent ] || return 1
  done
  [ "${#refused_seat_groups[@]}" -gt 0 ] || return 0
  table=$(refused_seat_process_table) || return 1
  printf '%s\n' "$table" | awk -v groups="${refused_seat_groups[*]}" '
    BEGIN { n = split(groups, list, " "); for (k = 1; k <= n; k++) wanted[list[k] + 0] = 1 }
    ($3 + 0) in wanted { live = 1 }
    END { exit (n == 0 || live) ? 1 : 0 }'
}

# Waits up to $1 tenths of a second for ps to read the seat's tracked tree
# (the recorded pid, its snapshotted descendants, and every process left in
# their process groups) gone (refused_seat_tree_gone).
refused_seat_wait_gone() {
  local tenths="$1" waited=0
  while :; do
    if refused_seat_tree_gone; then
      return 0
    fi
    [ "$waited" -lt "$tenths" ] || return 1
    sleep 0.1
    waited=$((waited + 1))
  done
}

# Gate, snapshot the tree, SIGTERM, up to 5 s; gate again, SIGKILL, up to 2 s.
# Signals go to the recorded pid alone, never to a descendant. A failed gate
# sends nothing more. Returns 0 only when the seat is observed gone: the tree
# snapshot was read, the recorded pid and every descendant in it read absent,
# and no process is left in any of their process groups
# (refused_seat_tree_gone). That is an observation, not a proven exit (a
# detached descendant cannot be ruled out), so the caller uses it only for
# the HELD reason. A failed snapshot still signals as above, but is never
# observed gone. The identity gate runs first even when the pid is already
# gone: the recorded pid can be a wrapper (codex) whose seat child outlives
# it, and a gone pid has no tree left to read, so an absent pid at the first
# gate is not observed gone.
stop_refused_seat() {
  local tree_read=1
  refused_seat_tree=()
  refused_seat_groups=()
  [ -n "${pid:-}" ] || return 1
  refused_seat_identity_holds || return 1
  refused_seat_snapshot_tree || tree_read=0
  kill -TERM "$pid" 2>/dev/null || true
  if ! refused_seat_wait_gone 50; then
    refused_seat_identity_holds || return 1
    kill -KILL "$pid" 2>/dev/null || true
    refused_seat_wait_gone 20 || return 1
  fi
  [ "$tree_read" -eq 1 ]
}

# True when this launch may hold a claim on $1 (launch_row_maybe_held).
launch_row_maybe_held_has() {
  local held
  for held in ${launch_row_maybe_held[@]+"${launch_row_maybe_held[@]}"}; do
    [ "$held" != "$1" ] || return 0
  done
  return 1
}

# The one command that frees $1 from this launch's label by hand. The ledger
# path rides as --db, so the line works where LEDGER_DB is unset.
print_launch_row_manual_release() {
  printf 'MANUAL RELEASE: %s\n' "$(shell_line "$launch_rows_row_item" release "$1" \
    --db "${LEDGER_DB:-}" --from "$launch_rows_holder" --to launch-refused \
    --harness launch-seat --agent "$name")" >&2
}

# A write-point refusal's claims, named after the stop, never before it.
# Nothing is released here: no unprivileged read proves every descendant of
# the seat gone (refused_seat_tree_gone), so a refused launch holds every claim
# and strands none silently. Each attempted id this launch may hold
# (launch_row_maybe_held) gets one HELD line with its one-line reason, then
# its MANUAL RELEASE line, and joins launch_rows_still_held for the RELAUNCH
# line. $1 is 1 when stop_refused_seat observed the seat gone; it only picks
# the reason: `seat pid and tracked tree observed gone; a detached descendant
# cannot be ruled out`, else `seat still running` (which also covers a gate,
# snapshot or process-table read that failed). An id this launch never got is
# not named.
release_launch_rows_after_stop() {
  local seat_observed_gone="$1" id reason="seat still running"
  if [ "$seat_observed_gone" -eq 1 ]; then
    reason="seat pid and tracked tree observed gone; a detached descendant cannot be ruled out"
  fi
  launch_rows_still_held=()
  for id in ${launch_row_attempted[@]+"${launch_row_attempted[@]}"}; do
    launch_row_maybe_held_has "$id" || continue
    printf 'HELD: %s holder=%s (%s)\n' "$id" "$launch_rows_holder" "$reason" >&2
    print_launch_row_manual_release "$id"
    launch_rows_still_held+=("$id")
  done
  return 0
}

# A claim-path failure at the write point: the seat is live and its watcher is
# armed, so this stops the watcher and the seat, names every claim this launch
# may hold as HELD with its MANUAL RELEASE line (release_launch_rows_after_stop),
# then closes the workspace by the UUID recorded at launch (never the short
# ref, which cmux may reuse). It never releases a claim and never forces the
# close: no unprivileged read proves every descendant of the seat gone (a
# child can leave any pid tree or process group with setsid), so the stop's
# result is an observation that only picks the HELD reason. A close that asks
# for confirmation ends in the workspace-leftover exit and its MANUAL CLOSE
# line. The `watch` lifecycle row stays, so a relaunch takes a new --name.
# While any row stays held, a plain relaunch would refuse on this launch's own
# claim, so the RELAUNCH line points at the MANUAL RELEASE lines: release
# first, once the seat is gone, then relaunch.
refuse_claimed_launch() {
  local id="$1" verb="$2" token="$3" seat_observed_gone=0 close_rc=1 close_output="" close_target
  local relaunch_advice="relaunch under a new --name"
  if watcher_process_matches "$watcher_pid" "$watch_pid_file" "$watch_pid_inode"; then
    kill "$watcher_pid" 2>/dev/null || true
  fi
  stop_refused_seat && seat_observed_gone=1
  release_launch_rows_after_stop "$seat_observed_gone"
  if [ "${#launch_rows_still_held[@]}" -gt 0 ]; then
    relaunch_advice="rows still held: $(IFS=,; printf '%s' "${launch_rows_still_held[*]}"); once the seat is gone, run each MANUAL RELEASE line above, then relaunch under a new --name"
  fi
  close_target=$launch_workspace_uuid
  if [ "$close_target" != - ]; then
    close_rc=0
    cmux_build cmux_call_close_workspace "$cmux_bin" "$close_target"
    close_output=$("${cmux_call[@]}" 2>&1) || close_rc=$?
  else
    close_target=$ws
  fi
  ledger "$ws" "$pid" launch_refused
  printf 'RELAUNCH: the label %s stays reserved in %s; %s\n' \
    "$name" "$scratch" "$relaunch_advice" >&2
  if [ "$close_rc" -eq 0 ]; then
    printf 'LAUNCH-REFUSED workspace-closed workspace=%s\n' "$ws" >&2
    refuse "launch_seat_rows_claim_refused $id $verb $token"
  fi
  [ -z "$close_output" ] || printf '%s\n' "$close_output" >&2
  printf 'LAUNCH-REFUSED workspace-leftover workspace=%s\n' "$ws" >&2
  cmux_build cmux_call_close_workspace "$cmux_bin" "$close_target"
  printf 'MANUAL CLOSE: %s\n' "$(shell_line "${cmux_call[@]}")" >&2
  refuse "launch_seat_rows_claim_refused_workspace_leftover $id $verb $token"
}

record_probe() {
  local label="$1" status
  shift
  if "$@" >"$scratch/gh-state/$label" 2>&1; then
    return 0
  else
    status=$?
  fi
  printf '%s\t%s\n' "$label" "$status" >>"$scratch/gh-state/census-errors.txt"
  return 0
}

repo_slug() {
  local remote
  remote=$(git -C "$cwd" remote get-url origin 2>/dev/null) || return 1
  case "$remote" in
    git@github.com:*) remote=${remote#git@github.com:} ;;
    ssh://git@github.com/*) remote=${remote#ssh://git@github.com/} ;;
    https://github.com/*) remote=${remote#https://github.com/} ;;
    http://github.com/*) remote=${remote#http://github.com/} ;;
    *) return 1 ;;
  esac
  remote=${remote%.git}
  case "$remote" in
    */*) printf '%s\n' "$remote" ;;
    *) return 1 ;;
  esac
}

run_census() {
  : >"$scratch/gh-state/census-errors.txt"
  record_probe gh-auth-status.txt gh auth status
  record_probe git-head.txt git -C "$cwd" rev-parse HEAD
  record_probe git-status-short.txt git -C "$cwd" status --short
  local slug
  if slug=$(repo_slug); then
    record_probe gh-pr-list.json gh pr list --repo "$slug" --state open --json number,title,isDraft,headRefName
  fi
  if [ "$harness" = omp ]; then
    record_probe omp-usage.txt omp usage
  fi
  record_probe date-utc.txt date -u
  check_workspace_presence
}

# DC15: a workspace the launcher created can vanish from cmux's workspace
# list while the seat process it launched stays alive (workspace:7,
# 2026-09-18 — see skills/launch-seat/references/08-known-failures.md). Read-only:
# looks, never kills, never relaunches, never writes to the seat.
check_workspace_presence() {
  local ws pid row_ws row_pid list_output rc
  [ -f "$scratch/workspace.txt" ] || return 0
  ws=$(sed -n '1p' "$scratch/workspace.txt")
  [ -n "$ws" ] || return 0
  pid=""
  if [ -f "$scratch/launch-ledger.tsv" ]; then
    while IFS=$'\t' read -r _ _ _ _ _ _ _ row_ws row_pid _ _; do
      [ "$row_ws" = "$ws" ] || continue
      case "$row_pid" in ''|-) continue ;; esac
      pid="$row_pid"
    done <"$scratch/launch-ledger.tsv"
  fi
  [ -n "$pid" ] || return 0
  cmux_build cmux_call_workspace_list "$cmux_bin"
  if list_output=$("${cmux_call[@]}" 2>&1); then
    printf '%s\n' "$list_output" >"$scratch/gh-state/cmux-workspace-list.txt"
  else
    rc=$?
    printf '%s\n' "$list_output" >"$scratch/gh-state/cmux-workspace-list.txt"
    printf '%s\t%s\n' cmux-workspace-list.txt "$rc" >>"$scratch/gh-state/census-errors.txt"
    return 0
  fi
  # DC15 r2: exact-id comparison, not a substring/boundary regex. A digit-only
  # boundary (any non-digit satisfies it) let `workspace:7a` and
  # `workspace:7-2` false-match a tracked `workspace:7`. cmux's workspace
  # list emits (at least) one id per line, so split each line on
  # whitespace and require a whole field to equal the tracked id exactly —
  # a literal string compare, never a pattern, so no id needs escaping and
  # no id can partially match another.
  if whole_field_present "$list_output" "$ws"; then
    return 0
  fi
  "${LAUNCH_SEAT_PS:-ps}" -p "$pid" >/dev/null 2>&1 || return 0
  printf 'workspace_gone %s pid_alive %s\n' "$ws" "$pid"
}

dry_print() {
  printf 'DRY-RUN %s\n' "$(shell_line "$@")"
}

denied() {
  local step="$1"
  shift
  printf 'DENIED at %s. Run by hand: ! %s\n' "$step" "$1" >&2
  shift
  while [ "$#" -gt 0 ]; do
    printf '  %s\n' "$1" >&2
    shift
  done
  exit 3
}

send_line_pair() {
  local ws="$1" line="$2" stage="$3" send_cmd enter_cmd
  local -a send_call enter_call
  shift 3
  cmux_build cmux_call_send_text "$cmux_bin" workspace "$ws" "$line"
  send_call=("${cmux_call[@]}")
  cmux_build cmux_call_send_key "$cmux_bin" workspace "$ws" enter
  enter_call=("${cmux_call[@]}")
  if [ "$dry_run" -eq 1 ]; then
    dry_print "${send_call[@]}"
    dry_print "${enter_call[@]}"
    return 0
  fi
  send_cmd=$(shell_line "${send_call[@]}")
  enter_cmd=$(shell_line "${enter_call[@]}")
  "${send_call[@]}" || denied "send-$stage" "$send_cmd" "$enter_cmd" "$@"
  "${enter_call[@]}" || denied "enter-$stage" "$enter_cmd" "$@"
}

# --- The launch pointer: one send, never a retry ----------------------------
# A launch is complete only when cmux acknowledged this launcher's own send of
# the pointer text and its Enter, each on the first try. cmux can answer
# "Socket closed before reply" after it has typed the text, and such a send can
# still land after any pane read, so nothing here retries: a failed text send
# is followed by no Enter, a failed Enter is not repeated, and after either the
# launcher types nothing more into the pane (no second copy, no Enter, no watch
# pointer). No pane read decides a send. pointer_failed_step names the failed
# step; pointer_socket_closed is 1 when its stderr held "Socket closed before
# reply". pointer_inspect_pane is 1 after that failure, after which the pane may
# hold the pointer unseen, and after any failed Enter, since cmux acknowledged
# the text and the input line holds it; then the recovery output asks the
# operator to read the pane first.

# One cmux send step (a whole call). Passes cmux's stderr on to ours and keeps
# it in pointer_step_err. A scratch file that cannot be made sends nothing and
# fails with no stderr.
pointer_step() {
  local err_file step_rc=0
  pointer_step_err=""
  err_file=$(mktemp "$scratch/pointer-send-err.XXXXXX") || return 125
  "$@" 2>"$err_file" || step_rc=$?
  pointer_step_err=$(cat "$err_file")
  rm -f "$err_file"
  [ -z "$pointer_step_err" ] || printf '%s\n' "$pointer_step_err" >&2
  return "$step_rc"
}

deliver_launch_pointer() {
  local -a send_call enter_call
  pointer_failed_step=send-pointer
  pointer_socket_closed=0
  pointer_inspect_pane=0
  cmux_build cmux_call_send_text "$cmux_bin" workspace "$ws" "$pointer"
  send_call=("${cmux_call[@]}")
  cmux_build cmux_call_send_key "$cmux_bin" workspace "$ws" enter
  enter_call=("${cmux_call[@]}")
  if pointer_step "${send_call[@]}"; then
    pointer_failed_step=enter-pointer
    pointer_step "${enter_call[@]}" && return 0
  fi
  case "$pointer_step_err" in
    *"Socket closed before reply"*) pointer_socket_closed=1 ;;
  esac
  if [ "$pointer_socket_closed" -eq 1 ] || [ "$pointer_failed_step" = enter-pointer ]; then
    pointer_inspect_pane=1
  fi
  return 1
}

# Whether the recorded workspace UUID still names this launch's short ref: the
# UUID is on exactly one line of the --id-format both listing, and that line
# also holds $ws. Reads the listing only.
pointer_uuid_resolves() {
  local listing
  [ "${launch_workspace_uuid:--}" != - ] || return 1
  cmux_build cmux_call_workspace_list_with_ids "$cmux_bin"
  listing=$("${cmux_call[@]}" 2>/dev/null) || return 1
  cmux_listing_uuid "$listing" "$launch_workspace_uuid" >/dev/null || return 1
  cmux_listing_uuid "$listing" "$launch_workspace_uuid" "$ws" >/dev/null
}

# A live seat whose pointer was not delivered: pointer_unsent, then the
# recovery lines. No line printed here is a runnable send, since the pane may
# hold the pointer, part of it, or nothing. An OMP seat is found by the pointer
# marker in its session, which an unsent pointer never writes, so it stays
# unarmed and stops here; a Claude seat goes on to arm its watcher by UUID.
report_pointer_unsent() {
  ledger "$ws" "$pid" pointer_unsent
  printf 'DENIED at %s. POINTER-UNSENT: the launcher types nothing more into this seat\n' \
    "$pointer_failed_step" >&2
  [ "$harness" != omp ] || print_rearm_instruction
  printf 'POINTER-TEXT: %s\n' "$pointer" >&2
  if [ "$pointer_inspect_pane" -eq 1 ]; then
    printf 'INSPECT-PANE: workspace_uuid=%s read the pane first; the full pointer may sit typed but unsubmitted in the input line; if the pane cannot show it was submitted, treat it as unsent and submit or resend the POINTER-TEXT text (never send nothing; this line is not itself a send)\n' \
      "$launch_workspace_uuid" >&2
  fi
  if [ "$harness" = omp ]; then
    launch_incomplete_printed=1
    echo 'launch_seat_launch_incomplete' >&2
    exit 3
  fi
  if [ "$pointer_inspect_pane" -eq 1 ]; then
    printf 'SENDMESSAGE: %s (the full pointer may sit typed but unsubmitted in the input line; if INSPECT-PANE cannot show it was submitted, submit or resend the POINTER-TEXT text with SendMessage, never send nothing)\n' \
      "$name" >&2
  else
    printf 'SENDMESSAGE: %s (send this seat the POINTER-TEXT text with SendMessage)\n' \
      "$name" >&2
  fi
}

relay_command() {
  local ws="" line="" cmux_bin=cmux dry_run=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --workspace) [ "$#" -ge 2 ] || refuse "launch_seat_relay_workspace_missing"; ws="$2"; shift 2 ;;
      --line) [ "$#" -ge 2 ] || refuse "launch_seat_relay_line_missing"; line="$2"; shift 2 ;;
      --cmux) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; cmux_bin="$2"; shift 2 ;;
      --dry-run) dry_run=1; shift ;;
      *) refuse "launch_seat_argument_unknown" ;;
    esac
  done
  # Only an explicitly supplied workspace is addressed; no discovery or fallback.
  [ -n "$ws" ] || refuse "launch_seat_relay_workspace_missing"
  [ -n "$line" ] || refuse "launch_seat_relay_line_missing"
  case "$line" in *$'\n'*|*$'\r'*) refuse "launch_seat_relay_line_multiline" ;; esac
  send_line_pair "$ws" "$line" relay
}

acknowledge_command() {
  local target="${1-}" successor="" scratch_arg="" cmux_bin=cmux
  [ "$#" -gt 0 ] || refuse "launch_seat_retire_label_missing"
  shift
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --successor) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; successor="$2"; shift 2 ;;
      --scratch) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; scratch_arg="$2"; shift 2 ;;
      *) refuse "launch_seat_argument_unknown" ;;
    esac
  done
  [[ "$target" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] ||
    refuse "launch_seat_retire_label_invalid"
  [[ "$successor" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] ||
    refuse "launch_seat_retire_successor_invalid"
  scratch=${scratch_arg:-$PWD}
  [ -d "$scratch" ] && [ ! -L "$scratch" ] ||
    refuse "launch_seat_retire_malformed_ledger"
  validate_lifecycle_ledgers

  local target_rows successor_rows target_event successor_event
  local target_harness target_cwd target_workspace target_pid
  local successor_harness successor_cwd successor_workspace successor_pid
  local target_match successor_match target_count target_line successor_count successor_line
  target_rows=$(effective_lifecycle_rows "$(lifecycle_path)" |
    awk -F '\t' -v label="$target" '$2 == "launch" && $3 == label')
  target_count=$(printf '%s\n' "$target_rows" | awk 'NF { count++ } END { print count + 0 }')
  [ "$target_count" -ne 0 ] ||
    refuse_missing_launch_row "$target" "$cmux_bin" "$(lifecycle_path)"
  [ "$target_count" -eq 1 ] || refuse "launch_seat_retire_ambiguous_label"
  validate_watch_scratch_lookup "$target" "$(lifecycle_path)"
  target_event=$target_rows
  IFS=$'\t' read -r _ _ _ target_harness target_cwd target_workspace _ target_pid _ _ _ _ _ <<<"$target_event"

  target_match=$(awk -F '\t' -v h="$target_harness" -v c="$target_cwd" \
    -v w="$target_workspace" -v p="$target_pid" '
      $3 == h && $6 == c && $8 == w && $9 == p && $10 == "launched" {
        count++; line = NR
      }
      END { print count + 0, line + 0 }
    ' "$scratch/launch-ledger.tsv")
  read -r target_count target_line <<<"$target_match"
  [ "$target_count" -eq 1 ] || refuse "launch_seat_retire_stale_identity" \
    "the launch-ledger identity for $target is not unique"
  find_successor_launch

  local ack_rows
  ack_rows=$(awk -F '\t' -v target="$target" '$2 == "ack" && $3 == target' "$(lifecycle_path)")
  if [ -n "$ack_rows" ]; then
    [ "$(printf '%s\n' "$ack_rows" | awk 'NF { count++ } END { print count + 0 }')" -eq 1 ] &&
      [ "$(printf '%s\n' "$ack_rows" | awk -F '\t' 'NR == 1 { print $11 }')" = "$successor" ] ||
      refuse "launch_seat_retire_stale_identity" \
        "the recorded acknowledgement for $target does not name $successor uniquely"
  else
    lifecycle_append ack "$target" - - - - - - - "$successor" - -
  fi
  printf 'ACKNOWLEDGED %s by %s\n' "$target" "$successor"
  if [ "$ack_emit_successor_scratch" -eq 1 ]; then
    printf 'successor_scratch\t%s\n' "$successor_lookup_scratch"
  fi
}

accept_handoff_command() {
  local target="${1-}" successor="" scratch_arg="" cmux_bin=cmux result
  [ "$#" -gt 0 ] || refuse "launch_seat_retire_label_missing"
  shift
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --successor) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; successor="$2"; shift 2 ;;
      --scratch) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; scratch_arg="$2"; shift 2 ;;
      --cmux) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; cmux_bin="$2"; shift 2 ;;
      *) refuse "launch_seat_argument_unknown" ;;
    esac
  done
  [ -n "$scratch_arg" ] || refuse "launch_seat_argument_missing"
  ack_emit_successor_scratch=1
  if ! result=$(acknowledge_command "$target" --successor "$successor" --scratch "$scratch_arg" 2>&1); then
    ack_emit_successor_scratch=0
    printf 'accept-handoff denied: %s\n' "$result" >&2
    return 2
  fi
  ack_emit_successor_scratch=0
  local successor_scratch
  successor_scratch=$(printf '%s\n' "$result" |
    awk -F '\t' '$1 == "successor_scratch" && NF == 2 { print $2; exit }')
  local rc=0
  cleanup_plan_defer=1
  result=$(retire_command "$target" --scratch "$scratch_arg" --cmux "$cmux_bin" 2>&1) || rc=$?
  cleanup_plan_defer=0
  # The successor owns the predecessor's work once the handoff is accepted,
  # so it takes the predecessor's worktree cleanup rows whether or not the
  # retirement in this invocation succeeded. The acknowledgement above
  # recorded the acceptance (or found it already recorded for this
  # successor); no row moves before that, and the sweep helper re-reads the
  # recorded ack row (--accepted) before it opens either registry. Moving
  # rows never loosens retirement: a denied retire keeps its exit status and
  # its refusal, writes no receipt and prints no removal plan. The transfer
  # is append-only and idempotent, so a rerun (after a stop, or once the
  # predecessor is gone) carries nothing twice. A transfer that is refused,
  # commits with conflicts (exit 1), is incomplete (exit 2), fails otherwise
  # or prints anything outside the helper's grammar is named on stderr, never
  # reported as done, and never changes the retirement outcome.
  if [ "$rc" -ne 0 ]; then
    case "$result" in
      DENIED\ at\ retire.*) printf '%s\n' "$result" >&2 ;;
      *) printf 'accept-handoff denied: %s\n' "$result" >&2 ;;
    esac
    local refusal
    refusal=$(printf '%s\n' "$result" |
      awk '!found && /^launch_seat_[a-z0-9_]+$/ { print; found = 1 }')
    transfer_cleanup_rows "$target" "$successor" "$scratch_arg" "$successor_scratch" "" 1
    report_cleanup_transfer "$target" "$successor"
    printf 'warning: retirement of %s did not complete in this run (%s); cleanup rows were still offered to %s under the recorded handoff\n' \
      "$target" "${refusal:-retire exit $rc}" "$successor" >&2
    return "$rc"
  fi
  printf 'accepted %s by %s; %s\n' "$target" "$successor" "${result##*$'\n'}"
  transfer_cleanup_rows "$target" "$successor" "$scratch_arg" "$successor_scratch" "" 1
  report_cleanup_transfer "$target" "$successor"
  print_cleanup_plan "$target" "$scratch_arg"
}

# Run one command. While a bounded retire phase has set retire_deadline, the
# command runs under that monotonic deadline and its whole process group is
# killed when the deadline passes. The bounded command then exits 124 on a
# proven timeout, or 125 when the kill is unproven (bounded-run.py could not
# prove the process group empty). A command can exit 124 or 125 on its own,
# so callers must not infer the cause from the status alone: they treat any
# unexpected status as a failed read.
retire_run() {
  if [ -n "$retire_deadline" ]; then
    python3 "$SCRIPT_DIR/lib/bounded-run.py" "$retire_deadline" -- "$@"
  else
    "$@"
  fi
}

retire_deadline_after() {
  python3 "$SCRIPT_DIR/lib/bounded-run.py" --deadline-in "$1"
}

retire_deadline_passed() {
  [ -n "$retire_deadline" ] || return 1
  ! python3 "$SCRIPT_DIR/lib/bounded-run.py" --remaining "$retire_deadline" >/dev/null
}

# Prints present, absent or unknown for one pid. Presence is never trusted on
# its own (the process identity check always follows); only a silent exit 1 is
# proof that the pid is gone. Anything else (an error, a timeout) is unknown.
retire_pid_state() {
  local output rc=0
  output=$(retire_run "${LAUNCH_SEAT_PS:-ps}" -p "$1" -o pid= 2>&1) || rc=$?
  if [ "$rc" -eq 0 ]; then
    printf 'present\n'
  elif [ "$rc" -eq 1 ] && [ -z "$output" ]; then
    printf 'absent\n'
  else
    printf 'unknown\n'
  fi
}

# Ends a bounded retire phase. When its deadline has passed the phase timed
# out, which later refusals read as "ps was not asked again".
retire_end_phase() {
  if retire_deadline_passed; then
    retire_phase_timed_out=1
  fi
  retire_deadline=""
}

# Prints present, absent or unknown for the recorded pid, for a refusal's
# hand-run close line; prints nothing when no pid is recorded yet. ps never
# runs here without a deadline: the never-armed read is reused, a phase that
# already timed out is unknown without another read, and any other read runs
# under a gate deadline whose timeout is unknown too.
retire_refusal_pid_state() {
  [ -n "${target_pid:-}" ] || return 0
  if [ -n "${never_armed_pid_state:-}" ]; then
    printf '%s\n' "$never_armed_pid_state"
    return 0
  fi
  if [ "$retire_phase_timed_out" -eq 1 ]; then
    printf 'unknown\n'
    return 0
  fi
  if [ -z "$retire_deadline" ]; then
    retire_deadline=$(retire_deadline_after "$RETIRE_GATE_SECONDS") || retire_deadline=""
    if [ -z "$retire_deadline" ]; then
      printf 'unknown\n'
      return 0
    fi
  fi
  retire_pid_state "$target_pid"
}

# When ps could not say whether the recorded pid is running, the printed close
# line is the plain one; say that cmux needs --force if it refuses on a
# running process.
retire_print_unknown_pid_note() {
  [ "$1" = unknown ] || return 0
  printf 'note: ps could not say whether pid %s is running; if the close is refused on a running process, run it again with --force\n' \
    "${target_pid:-}" >&2
}

# Counts the listing lines that hold every given value as a whole field.
cmux_listing_line_count() {
  local listing="$1"
  shift
  printf '%s\n' "$listing" | retire_run awk -v want="$*" '
    BEGIN { n = split(want, need, " ") }
    {
      for (k = 1; k <= n; k++) {
        found = 0
        for (i = 1; i <= NF; i++) if ($i == need[k]) found = 1
        if (!found) next
      }
      count++
    }
    END { print count + 0 }'
}

# Prints the one UUID field on the one listing line that holds every given
# value as a whole field; fails when there is not exactly one such line with
# exactly one UUID field.
cmux_listing_uuid() {
  local listing="$1"
  shift
  printf '%s\n' "$listing" | awk -v want="$*" -v uuid="$CMUX_UUID_PATTERN" '
    BEGIN { n = split(want, need, " ") }
    {
      for (k = 1; k <= n; k++) {
        found = 0
        for (i = 1; i <= NF; i++) if ($i == need[k]) found = 1
        if (!found) next
      }
      lines++
      for (i = 1; i <= NF; i++) if ($i ~ uuid) { uuids++; value = $i }
    }
    END { if (lines == 1 && uuids == 1) print value; else exit 1 }'
}

# Refuses a step of a bounded retire phase (poll or gate). Once the phase
# deadline has passed (a step killed at the deadline fails), the refusal is the
# phase's timeout. Otherwise it is the step's own reason, with the hand-run
# close line when with_close is yes, or as a bare refusal when the recorded
# cmux target itself is no longer proven.
retire_bounded_refuse() {
  local phase="$1" reason="$2" close_cmd="$3" with_close="$4"
  shift 4
  if retire_deadline_passed; then
    retire_phase_timed_out=1
    retire_deadline=""
    if [ "$phase" = gate ]; then
      retire_refuse_with_close "launch_seat_retire_gate_timeout" "$close_cmd" \
        "the close gate did not finish within ${RETIRE_GATE_SECONDS}s" "$@"
    else
      retire_refuse_with_close "launch_seat_retire_idle_wait_timeout" "$close_cmd" \
        "the idle wait reached its ${RETIRE_IDLE_WAIT_SECONDS}s deadline" "$@"
    fi
    return $?
  fi
  retire_deadline=""
  if [ "$with_close" = yes ]; then
    retire_refuse_with_close "$reason" "$close_cmd" "$@"
    return $?
  fi
  retire_lift_quit_mute "$reason"
  printf '%s\n' "$reason" >&2
  while [ "$#" -gt 0 ]; do
    printf '  %s\n' "$1" >&2
    shift
  done
  return 2
}

# Prints the durable evidence a retirement rests on, one item per line, for
# exact comparison with the snapshot taken when it was first proven. Reads the
# variables of the calling retire_command.
retire_evidence_text() {
  local rows piece
  rows=$(effective_lifecycle_rows "$lifecycle") || return 1
  piece=$(printf '%s\n' "$rows" |
    retire_run awk -F '\t' -v label="$target" '$2 == "launch" && $3 == label') || return 1
  printf 'target-launch\t%s\n' "$piece"
  piece=$(retire_run awk -v n="$target_line" 'NR == n' "$scratch/launch-ledger.tsv") || return 1
  printf 'target-ledger\t%s\t%s\n' "$target_line" "$piece"
  piece=$(retire_run awk -F '\t' -v label="$target" '$2 == "watch" && $3 == label' "$lifecycle") ||
    return 1
  printf 'watch\t%s\n' "$piece"
  piece=$(retire_run awk -F '\t' -v label="$target" '$2 == "ack" && $3 == label' "$lifecycle") ||
    return 1
  printf 'ack\t%s\n' "$piece"
  if [ -n "$successor" ]; then
    local succ_root succ_lifecycle succ_ledger
    succ_root=${successor_lookup_scratch:-$scratch}
    succ_lifecycle="$succ_root/seat-lifecycle.tsv"
    succ_ledger="$succ_root/launch-ledger.tsv"
    piece=$(effective_lifecycle_rows "$succ_lifecycle" "$succ_ledger" |
      retire_run awk -F '\t' -v label="$successor" '$2 == "launch" && $3 == label') || return 1
    printf 'successor-launch\t%s\n' "$piece"
    piece=$(retire_run awk -v n="$successor_line" 'NR == n' "$succ_ledger") ||
      return 1
    printf 'successor-ledger\t%s\t%s\n' "$successor_line" "$piece"
    printf 'successor-scratch\t%s\n' "$succ_root"
  fi
  if [ "$done_evidence" -eq 1 ]; then
    # The first later launched row that did not end refused is the one that
    # qualified the fallback.
    piece=$(retire_run awk -F '\t' -v after="$target_line" \
      "$UNREFUSED_LAUNCHED_ROWS_AWK" "$scratch/launch-ledger.tsv") || return 1
    piece=${piece%%$'\n'*}
    printf 'later-launch\t%s\n' "$piece"
    piece=$(retire_run python3 -c '
import os
import stat
import sys

try:
    status = os.lstat(sys.argv[1])
except OSError:
    raise SystemExit(1)
if not stat.S_ISREG(status.st_mode):
    raise SystemExit(1)
print(f"{status.st_dev}:{status.st_ino}:{int(status.st_mtime)}")
' "$watcher_scratch/done.txt") || return 1
    printf 'done\t%s\n' "$piece"
  fi
}

# Re-proves, inside a bounded phase, everything a /quit or a close depends on
# apart from the process: the recorded cmux UUID is still listed, the session
# transcript is the same file, and the evidence is unchanged; on the done.txt
# path, done.txt is still no older than the transcript. The mtime reference
# is the current transcript, or (at a close gate after /quit was sent, which
# may itself write the transcript) the one read at the last pre-send poll.
retire_live_identity_holds() {
  local phase="$1" close_cmd="$2" mtime_reference="$3"
  local listing identity current_device current_inode mtime_ns evidence reference
  cmux_build cmux_call_workspace_list_with_ids "$cmux_bin"
  listing=$(retire_run "${cmux_call[@]}" 2>/dev/null) || {
    retire_bounded_refuse "$phase" "launch_seat_retire_unresolved_workspace" "$close_cmd" no \
      "cmux could not list workspaces"
    return $?
  }
  whole_field_present "$listing" "$target_ws_uuid" || {
    retire_bounded_refuse "$phase" "launch_seat_retire_unresolved_workspace" "$close_cmd" no \
      "the recorded workspace $target_ws_uuid is no longer listed; do not close it by ref"
    return $?
  }
  if [ "$target_mode" = shared ]; then
    cmux_build cmux_call_surface_list_with_ids "$cmux_bin" "$target_ws_uuid"
    listing=$(retire_run "${cmux_call[@]}" 2>/dev/null) || {
      retire_bounded_refuse "$phase" "launch_seat_retire_unresolved_workspace" "$close_cmd" no \
        "cmux could not list the recorded workspace's surfaces"
      return $?
    }
    whole_field_present "$listing" "$target_surface_uuid" || {
      retire_bounded_refuse "$phase" "launch_seat_retire_unresolved_workspace" "$close_cmd" no \
        "the recorded surface $target_surface_uuid is no longer listed; do not close it by ref"
      return $?
    }
  fi
  identity=$(resolve_session_identity "$target_harness" "$session_id" "$watch_cwd") || {
    retire_bounded_refuse "$phase" "launch_seat_retire_missing_transcript" "$close_cmd" yes
    return $?
  }
  IFS=$'\t' read -r _ current_device current_inode mtime_ns <<<"$identity"
  [ "$current_device" = "$recorded_device" ] && [ "$current_inode" = "$recorded_inode" ] || {
    retire_bounded_refuse "$phase" "launch_seat_retire_stale_identity" "$close_cmd" yes \
      "the session transcript was replaced"
    return $?
  }
  retire_poll_transcript_mtime=$((mtime_ns / 1000000000))
  evidence=$(retire_evidence_text) || {
    retire_bounded_refuse "$phase" "launch_seat_retire_stale_identity" "$close_cmd" yes \
      "the lifecycle, launch-ledger, acknowledgement or done.txt evidence could not be read"
    return $?
  }
  [ "$evidence" = "$retire_evidence_snapshot" ] || {
    retire_bounded_refuse "$phase" "launch_seat_retire_stale_identity" "$close_cmd" yes \
      "the lifecycle, launch-ledger, acknowledgement or done.txt evidence changed"
    return $?
  }
  if [ "$done_evidence" -eq 1 ]; then
    reference=$retire_poll_transcript_mtime
    [ "$mtime_reference" = current ] || reference=$mtime_reference
    [ "$retire_snapshot_done_mtime" -ge "$reference" ] || {
      retire_bounded_refuse "$phase" "launch_seat_retire_stale_identity" "$close_cmd" yes \
        "the session transcript is newer than done.txt"
      return $?
    }
  fi
}

# The close gate: run immediately before the plain close and again before any
# --force retry, under its own deadline. On top of retire_live_identity_holds,
# the retirement receipt must still be absent and the recorded pid must be
# provably gone.
retire_close_gate() {
  local close_cmd="$1" pid_state reference=current
  [ "$quit_sent" -eq 0 ] || reference=$retire_presend_transcript_mtime
  retire_deadline=$(retire_deadline_after "$RETIRE_GATE_SECONDS") || retire_deadline=""
  if [ -z "$retire_deadline" ]; then
    retire_refuse_with_close "launch_seat_retire_gate_timeout" "$close_cmd" \
      "the close-gate clock could not start"
    return $?
  fi
  retire_live_identity_holds gate "$close_cmd" "$reference" || return $?
  [ ! -e "$receipt" ] && [ ! -L "$receipt" ] || {
    retire_bounded_refuse gate "launch_seat_retire_stale_identity" "$close_cmd" yes \
      "a retirement receipt already exists"
    return $?
  }
  pid_state=$(retire_pid_state "$target_pid")
  case "$pid_state" in
    absent) ;;
    present)
      retire_bounded_refuse gate "launch_seat_retire_stale_identity" "$close_cmd" yes \
        "recorded pid $target_pid is running again"
      return $?
      ;;
    *)
      retire_bounded_refuse gate "launch_seat_retire_process_state_unknown" "$close_cmd" yes \
        "ps could not say whether pid $target_pid is gone"
      return $?
      ;;
  esac
  retire_deadline=""
}

retire_session_process_matches() {
  local harness="$1" command_line="$2" session_id="$3" session_cwd="$4"
  local model="$5" thinking="$6" rendered="${7-}"
  if [ "$harness" = claude ]; then
    printf '%s\n' "$command_line" | retire_run python3 -c '
import os
import re
import sys

expected = sys.argv[1]
line = sys.stdin.read().strip()
argv0 = line.split(maxsplit=1)[0] if line else ""
values = set(re.findall(r"(?:^|\s)--session-id(?:\s+|=)(\S+)", line))
raise SystemExit(
    0 if os.path.basename(argv0) == "claude" and values == {expected} else 1
)
' "$session_id"
    return
  fi
  [ "$harness" = omp ] || return 1
  # OMP does not put its session id on argv. Require the literal harness
  # binary and exact argv that launch_command rendered from the matched row.
  # A caller that holds the argv it rendered itself (the write-point refusal)
  # passes it, after argv0, as $7; it carries any optional argument such as
  # --hook. Without it, the fixed form.
  retire_run python3 -c '
import os
import sys

line, cwd, model, thinking, rendered = sys.argv[1:]
argv0, separator, rest = line.partition(" ")
expected = rendered or f"--cwd {cwd} --model {model} --thinking {thinking}"
raise SystemExit(
    0 if separator and os.path.basename(argv0) == "omp" and rest == expected else 1
)
' "$command_line" "$session_cwd" "$model" "$thinking" "$rendered"
}

retire_process_birth_matches() {
  local process_start="$1" launch_timestamp="$2"
  LC_ALL=C retire_run python3 -c '
import datetime
import sys
import time

# lstart carries no UTC offset, so a fall-back wall-clock time names two
# instants. Keep each DST fold that maps back to the same local wall clock.
try:
    parsed = time.strptime(sys.argv[1].strip(), "%a %b %d %H:%M:%S %Y")
    launched = datetime.datetime.fromisoformat(
        sys.argv[2].replace("Z", "+00:00")
    ).timestamp()
    starts = set()
    for isdst in (0, 1):
        started = time.mktime(time.struct_time(tuple(parsed[:8]) + (isdst,)))
        local = time.localtime(started)
        if tuple(local[:6]) == tuple(parsed[:6]) and local.tm_isdst == isdst:
            starts.add(started)
except (OverflowError, ValueError):
    raise SystemExit(1)
raise SystemExit(
    0 if any(0 <= launched - started <= 120 for started in starts) else 1
)
' "$process_start" "$launch_timestamp"
}

retire_process_identity_matches() {
  local pid="$1" harness="$2" session_id="$3" session_cwd="$4"
  local model="$5" thinking="$6" launch_timestamp="$7" rendered="${8-}"
  local command_line process_start
  command_line=$(retire_run "${LAUNCH_SEAT_PS:-ps}" -ww -p "$pid" -o command= 2>/dev/null) ||
    return 1
  process_start=$(LC_ALL=C retire_run "${LAUNCH_SEAT_PS:-ps}" -p "$pid" -o lstart= 2>/dev/null) ||
    return 1
  [ -n "$command_line" ] && [ -n "$process_start" ] &&
    retire_session_process_matches "$harness" "$command_line" "$session_id" \
      "$session_cwd" "$model" "$thinking" "$rendered" &&
    retire_process_birth_matches "$process_start" "$launch_timestamp"
}

# True only when the target pane shows Claude's exit-with-background-work
# dialog in full (the watcher helper's classifier names it). Any other pane, a
# capture that fails and a read past its deadline are false, so the caller keeps
# the stop-timeout refusal. Reads the pane only; never types.
retire_target_shows_exit_dialog() {
  local target="$1" cmux_bin="$2" option=--workspace saved_deadline="$retire_deadline" rc=0
  case "$target" in
    surface-id:*) option=--surface; target=${target#surface-id:} ;;
    workspace-id:*) target=${target#workspace-id:} ;;
    *) return 1 ;;
  esac
  retire_deadline=$(retire_deadline_after "$RETIRE_GATE_SECONDS") || retire_deadline=""
  [ -n "$retire_deadline" ] || return 1
  retire_run python3 "$SCRIPT_DIR/watch-pane-prompt.py" --classify-exit-dialog \
    --cmux "$cmux_bin" "$option" "$target" >/dev/null 2>&1 || rc=$?
  retire_deadline=$saved_deadline
  [ "$rc" -eq 0 ]
}

# Appends the `quit-refused` row that gives the owner pings back after a retire
# refuses once /quit was typed: the seat is still live. Best effort and silent
# (a failed append leaves the pings on and the refusal unchanged, so stderr
# still holds the one refusal token), and at most one row per retire. Reads and
# clears quit_lift_due, which retire_command declares and sets right after
# /quit; no other caller has it set.
retire_lift_quit_mute() {
  local reason="$1"
  [ "${quit_lift_due:-0}" -eq 1 ] || return 0
  quit_lift_due=0
  (lifecycle_append quit-refused "$target" "$reason" - - - - - - - - -) 2>/dev/null || true
}

retire_refuse_with_close() {
  local reason="$1" close_cmd="$2" hand_run pid_state=""
  shift 2
  retire_lift_quit_mute "$reason"
  hand_run=$close_cmd
  pid_state=$(retire_refusal_pid_state)
  if [ "$pid_state" = present ]; then
    case "$hand_run" in
      *' --force'*) ;;
      *) hand_run="$hand_run --force" ;;
    esac
  fi
  printf 'DENIED at retire. Run by hand: ! %s\n' "$hand_run" >&2
  printf '%s\n' "$reason" >&2
  while [ "$#" -gt 0 ]; do
    printf '  %s\n' "$1" >&2
    shift
  done
  retire_print_unknown_pid_note "$pid_state"
  return 2
}

live_predecessor_count() {
  local lifecycle="$1" retired_label="$2" cmux_bin="$3" workspace_list="$4"
  local rows head_label count=0 row_label row_workspace row_mode row_surface surface_list
  rows=$(effective_lifecycle_rows "$lifecycle" |
    awk -F '\t' '$2 == "launch"')
  head_label=$(printf '%s\n' "$rows" |
    awk -F '\t' 'NF { label=$3 } END { print label }')
  # A live predecessor is one launch row other than the retired target and the
  # newest launch row (the current head) whose recorded workspace, or recorded
  # shared surface, remains an exact whole field in cmux's corresponding list.
  while IFS=$'\t' read -r _ _ row_label _ _ row_workspace _ _ row_mode row_surface _ _ _; do
    [ -n "$row_label" ] || continue
    [ "$row_label" != "$retired_label" ] || continue
    [ "$row_label" != "$head_label" ] || continue
    if [ "$row_mode" = shared ]; then
      cmux_build cmux_call_surface_list "$cmux_bin" "$row_workspace"
      surface_list=$("${cmux_call[@]}" 2>/dev/null) ||
        {
          printf 'unknown\n'
          return 0
        }
      whole_field_present "$surface_list" "$row_surface" || continue
    else
      whole_field_present "$workspace_list" "$row_workspace" || continue
    fi
    count=$((count + 1))
  done <<<"$rows"
  printf '%s\n' "$count"
}

retire_close_output_requires_confirmation() {
  local output="$1" line
  while IFS= read -r line; do
    # Match cmux's namespaced diagnostic prefix, not incidental words in an
    # unrelated error. The prefix form tolerates future detail text.
    case "$line" in
      "Error: confirmation_required:"*) return 0 ;;
    esac
  done <<<"$output"
  return 1
}

# Closes the recorded workspace or shared surface by the cmux UUID recorded at
# launch (never by a short ref, which cmux may reuse). The close gate runs
# immediately before the plain close and again before any --force retry.
retire_close_target() {
  local process_exit_proven="$1" target_mode="$2" workspace_uuid="$3"
  local surface_uuid="$4" cmux_bin="$5" close_cmd="$6"
  local -a close_args force_args
  local close_output close_rc=0
  if [ "$target_mode" = shared ]; then
    cmux_build cmux_call_close_surface "$cmux_bin" "$surface_uuid"
    close_args=("${cmux_call[@]}")
    cmux_build cmux_call_close_surface_force "$cmux_bin" "$surface_uuid"
    force_args=("${cmux_call[@]}")
  else
    cmux_build cmux_call_close_workspace "$cmux_bin" "$workspace_uuid"
    close_args=("${cmux_call[@]}")
    cmux_build cmux_call_close_workspace_force "$cmux_bin" "$workspace_uuid"
    force_args=("${cmux_call[@]}")
  fi
  retire_close_gate "$close_cmd" || return $?
  close_output=$("${close_args[@]}" 2>&1) || close_rc=$?
  if [ "$close_rc" -eq 0 ]; then
    retire_successful_close_cmd=$close_cmd
  elif retire_close_output_requires_confirmation "$close_output"; then
    [ "$process_exit_proven" -eq 1 ] || {
      [ -z "$close_output" ] || printf '%s\n' "$close_output" >&2
      denied retire "$close_cmd"
    }
    retire_close_gate "$close_cmd" || return $?
    close_rc=0
    close_output=$("${force_args[@]}" 2>&1) || close_rc=$?
    [ "$close_rc" -eq 0 ] || {
      [ -z "$close_output" ] || printf '%s\n' "$close_output" >&2
      denied retire "$(shell_line "${force_args[@]}")"
    }
    retire_successful_close_cmd=$(shell_line "${force_args[@]}")
  else
    [ -z "$close_output" ] || printf '%s\n' "$close_output" >&2
    denied retire "$close_cmd"
  fi
}

# Prints the exact hand-run close for the recorded cmux UUID, or that no
# close line can be named. --force when the recorded pid is running, because
# the plain close would refuse on a running process.
retire_print_hand_run_close() {
  local uuid="" cmd_bin pid_state=""
  cmd_bin=${cmux_bin:-cmux}
  if [ "${target_mode:-}" = shared ]; then
    uuid=${target_surface_uuid:-}
    if [ -z "$uuid" ] || [ "$uuid" = - ]; then
      printf 'no close line can be named: no recorded workspace id\n' >&2
      return
    fi
  else
    uuid=${target_ws_uuid:-}
    if [ -z "$uuid" ] || [ "$uuid" = - ]; then
      printf 'no close line can be named: no recorded workspace id\n' >&2
      return
    fi
  fi
  pid_state=$(retire_refusal_pid_state)
  case "${target_mode:-}:$pid_state" in
    shared:present) cmux_build cmux_call_close_surface_force "$cmd_bin" "$uuid" ;;
    shared:*) cmux_build cmux_call_close_surface "$cmd_bin" "$uuid" ;;
    *:present) cmux_build cmux_call_close_workspace_force "$cmd_bin" "$uuid" ;;
    *) cmux_build cmux_call_close_workspace "$cmd_bin" "$uuid" ;;
  esac
  printf '%s\n' "$(shell_line "${cmux_call[@]}")" >&2
  retire_print_unknown_pid_note "$pid_state"
}

retire_refuse() {
  local reason="$1"
  shift
  printf '%s\n' "$reason" >&2
  while [ "$#" -gt 0 ]; do
    printf '%s\n' "$1" >&2
    shift
  done
  retire_print_hand_run_close
  exit 2
}

retire_command() {

  local target="${1-}" scratch_arg="" cmux_bin=cmux no_successor=0
  [ "$#" -gt 0 ] || retire_refuse "launch_seat_retire_label_missing"
  shift
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --scratch) [ "$#" -ge 2 ] || retire_refuse "launch_seat_argument_missing"; scratch_arg="$2"; shift 2 ;;
      --cmux) [ "$#" -ge 2 ] || retire_refuse "launch_seat_argument_missing"; cmux_bin="$2"; shift 2 ;;
      --no-successor) no_successor=1; shift ;;
      *) retire_refuse "launch_seat_argument_unknown" ;;
    esac
  done
  [[ "$target" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] ||
    retire_refuse "launch_seat_retire_label_invalid"
  scratch=${scratch_arg:-$PWD}
  [ -d "$scratch" ] && [ ! -L "$scratch" ] ||
    retire_refuse "launch_seat_retire_malformed_ledger"
  validate_lifecycle_ledgers

  local lifecycle target_rows target_count target_event
  local target_harness target_cwd target_workspace target_pid target_mode target_surface
  local target_ws_uuid target_surface_uuid
  local target_match target_line target_launch_timestamp target_model target_thinking workspace_uses
  lifecycle=$(lifecycle_path)
  target_rows=$(effective_lifecycle_rows "$lifecycle" |
    awk -F '\t' -v label="$target" '$2 == "launch" && $3 == label')
  target_count=$(printf '%s\n' "$target_rows" | awk 'NF { count++ } END { print count + 0 }')
  [ "$target_count" -ne 0 ] ||
    refuse_missing_launch_row "$target" "$cmux_bin" "$lifecycle"
  [ "$target_count" -eq 1 ] || retire_refuse "launch_seat_retire_ambiguous_label"
  validate_watch_scratch_lookup "$target" "$lifecycle"
  target_event=$target_rows
  IFS=$'\t' read -r _ _ _ target_harness target_cwd target_workspace _ target_pid target_mode target_surface target_ws_uuid target_surface_uuid _ <<<"$target_event"
  # From here every refusal, in a helper too, ends with the hand-run close.
  local refuse_close_hook=retire_print_hand_run_close
  target_match=$(awk -F '\t' -v h="$target_harness" -v c="$target_cwd" \
    -v w="$target_workspace" -v p="$target_pid" '
      $3 == h && $6 == c && $8 == w && $9 == p && $10 == "launched" {
        count++; line = NR
      }
      END { print count + 0, line + 0 }
    ' "$scratch/launch-ledger.tsv")
  read -r target_count target_line <<<"$target_match"
  [ "$target_count" -eq 1 ] || retire_refuse "launch_seat_retire_stale_identity" \
    "the launch-ledger identity for $target is not unique"
  read -r target_launch_timestamp target_model target_thinking < <(
    awk -F '\t' -v n="$target_line" 'NR == n { print $1, $4, $5 }' "$scratch/launch-ledger.tsv"
  )

  # A launch that ended refused (its seat dead, its workspace closed or left
  # for a hand close) is no lasting use of its ref, which cmux may hand to a
  # later seat; a live or unresolved prior use still counts and refuses.
  workspace_uses=$(awk -F '\t' -v w="$target_workspace" \
    "$UNREFUSED_LAUNCHED_ROWS_AWK" "$scratch/launch-ledger.tsv" |
    awk 'NF { count++ } END { print count + 0 }')
  if [ "$target_mode" = workspace ]; then
    [ "$workspace_uses" -eq 1 ] || retire_refuse "launch_seat_retire_stale_identity" \
      "the recorded workspace is still in use by another launch"
  else
    # The same for a shared surface: a refused launch's row is hidden here.
    [ "$(effective_lifecycle_rows "$lifecycle" | awk -F '\t' -v s="$target_surface" \
      '$2 == "launch" && $9 == "shared" && $10 == s { count++ } END { print count + 0 }')" \
      -eq 1 ] || retire_refuse "launch_seat_retire_stale_identity" \
        "the recorded shared surface is still in use by another launch"
  fi

  # --no-successor: a ROLL or continuation lane that ends with no successor
  # retires on its own eligible done.txt. The flag replaces only the
  # later-launch requirement, so it refuses here, before done.txt is read and
  # before anything is typed, on a target that does not need it: a kind that
  # is not ROLL or continuation (a design seat included), a recorded
  # acknowledgement, or a later launch row that did not end refused.
  if [ "$no_successor" -eq 1 ]; then
    local no_successor_kind no_successor_column12 no_successor_later
    no_successor_kind=$(awk -F '\t' -v n="$target_line" 'NR == n { print $2 }' "$scratch/launch-ledger.tsv")
    no_successor_column12=$(awk -F '\t' -v n="$target_line" 'NR == n { print $12 }' "$scratch/launch-ledger.tsv")
    if ! is_orchestration_kind "$no_successor_kind" ||
      is_design_launch "$no_successor_kind" "$no_successor_column12"; then
      retire_refuse "launch_seat_retire_no_successor_inapplicable" \
        "--no-successor applies only to a ROLL or continuation lane that is not a design seat; $target launched as kind $no_successor_kind (launch-ledger column 12: ${no_successor_column12:--})" \
        "rerun without --no-successor"
    fi
    [ -z "$(awk -F '\t' -v target="$target" '$2 == "ack" && $3 == target' "$lifecycle")" ] ||
      retire_refuse "launch_seat_retire_no_successor_inapplicable" \
        "an acknowledgement is already recorded for $target in $lifecycle" \
        "rerun without --no-successor"
    no_successor_later=$(awk -F '\t' -v after="$target_line" \
      "$UNREFUSED_LAUNCHED_ROWS_AWK" "$scratch/launch-ledger.tsv" |
      awk 'NF { count++ } END { print count + 0 }')
    [ "$no_successor_later" -eq 0 ] ||
      retire_refuse "launch_seat_retire_no_successor_inapplicable" \
        "a later launch row is already recorded after $target in $scratch/launch-ledger.tsv" \
        "rerun without --no-successor"
  fi

  local watch_rows watch_count workspace_list listed_status=0 never_armed_pid_state
  watch_rows=$(awk -F '\t' -v label="$target" '$2 == "watch" && $3 == label' "$lifecycle")
  watch_count=$(printf '%s\n' "$watch_rows" | awk 'NF { count++ } END { print count + 0 }')
  if [ "$watch_count" -eq 0 ]; then
    # The watcher never armed. Only a workspace that is already gone and a
    # recorded pid that is provably gone (retire_pid_state answers absent)
    # earn a terminal state. A listed workspace, a failing list, a live pid
    # or a pid ps cannot answer for stays refused. The workspace list and the
    # pid read run under one bounded gate deadline, so a stalled cmux or ps
    # (bounded-run exit 124 or 125) refuses instead of blocking retire.
    retire_deadline=$(retire_deadline_after "$RETIRE_GATE_SECONDS") || retire_deadline=""
    [ -n "$retire_deadline" ] ||
      retire_refuse "launch_seat_retire_missing_transcript"
    cmux_build cmux_call_workspace_list "$cmux_bin"
    workspace_list=$(retire_run "${cmux_call[@]}" 2>/dev/null) || {
      retire_deadline=""
      retire_refuse "launch_seat_retire_missing_transcript"
    }
    # whole_field_present exits 1 only when the listing does not name the
    # workspace; 0 (listed) and any other status (a timeout) refuse.
    whole_field_present "$workspace_list" "$target_workspace" || listed_status=$?
    [ "$listed_status" -eq 1 ] || {
      retire_deadline=""
      retire_refuse "launch_seat_retire_missing_transcript"
    }
    never_armed_pid_state=$(retire_pid_state "$target_pid")
    retire_deadline=""
    [ "$never_armed_pid_state" = absent ] ||
      retire_refuse "launch_seat_retire_missing_transcript"
    printf 'retired %s watcher=never-armed\n' "$target"
    [ "$cleanup_plan_defer" -eq 1 ] || retire_cleanup_plan "$target" "$scratch"
    return 0
  fi

  local ack_rows ack_count successor="" successor_rows successor_event
  local successor_harness successor_cwd successor_workspace successor_pid
  local successor_match successor_count successor_line later_count done_evidence=0
  local successor_lookup_scratch=$scratch
  local target_kind target_watch_override
  target_kind=$(awk -F '\t' -v n="$target_line" 'NR == n { print $2 }' "$scratch/launch-ledger.tsv")
  target_watch_override=$(awk -F '\t' -v n="$target_line" 'NR == n { print $12 }' "$scratch/launch-ledger.tsv")
  ack_rows=$(awk -F '\t' -v target="$target" '$2 == "ack" && $3 == target' "$lifecycle")
  ack_count=$(printf '%s\n' "$ack_rows" | awk 'NF { count++ } END { print count + 0 }')
  [ "$ack_count" -le 1 ] || retire_refuse "launch_seat_retire_stale_identity" \
    "more than one acknowledgement is recorded for $target"
  if [ "$no_successor" -eq 1 ]; then
    # Proven above: a ROLL or continuation lane with no acknowledgement and no
    # later launch row. Its own eligible done.txt is the evidence, and every
    # poll and close gate re-proves that neither has appeared.
    done_evidence=1
  elif is_self_contained_kind "$target_kind" ||
    is_design_launch "$target_kind" "$target_watch_override"; then
    # A self-contained seat (a design seat included) has no successor; its
    # done receipt is the evidence.
    done_evidence=1
  elif [ "$ack_count" -eq 1 ]; then
    successor=$(printf '%s\n' "$ack_rows" | awk -F '\t' 'NR == 1 { print $11 }')
    find_successor_launch
  else
    # A later launch that ended refused is no successor.
    later_count=$(awk -F '\t' -v after="$target_line" \
      "$UNREFUSED_LAUNCHED_ROWS_AWK" "$scratch/launch-ledger.tsv" |
      awk 'NF { count++ } END { print count + 0 }')
    [ "$later_count" -gt 0 ] ||
      retire_refuse "launch_seat_retire_missing_successor" "searched $scratch"
    done_evidence=1
  fi

  local watch_event watch_harness watch_cwd session_id watcher_pid watcher_scratch
  local recorded_device recorded_inode distinct_watch identity transcript_path
  local current_device current_inode transcript_mtime_ns transcript_mtime done_mtime
  local transcript_activity_path transcript_activity_mtime transcript_activity_size
  local transcript_activity_snapshot_text
  distinct_watch=$(printf '%s\n' "$watch_rows" |
    awk -F '\t' '{ key=$4 FS $5 FS $7 FS $9 FS $12 FS $13; seen[key]=1 }
      END { for (key in seen) count++; print count + 0 }')
  [ "$distinct_watch" -eq 1 ] || retire_refuse "launch_seat_retire_stale_identity" \
    "more than one watch identity is recorded for $target"
  watch_event=$(printf '%s\n' "$watch_rows" | awk 'NF { row=$0 } END { print row }')
  IFS=$'\t' read -r _ _ _ watch_harness watch_cwd _ session_id watcher_pid watcher_scratch _ _ recorded_device recorded_inode <<<"$watch_event"
  [ "$watch_harness" = "$target_harness" ] && [ "$watch_cwd" = "$target_cwd" ] ||
    retire_refuse "launch_seat_retire_stale_identity" \
      "the watch row harness or cwd does not match the launch"
  identity=$(resolve_session_identity "$target_harness" "$session_id" "$watch_cwd") ||
    retire_refuse "launch_seat_retire_missing_transcript"
  IFS=$'\t' read -r transcript_path current_device current_inode transcript_mtime_ns <<<"$identity"
  [ "$current_device" = "$recorded_device" ] && [ "$current_inode" = "$recorded_inode" ] ||
    retire_refuse "launch_seat_retire_stale_identity" \
      "the session transcript was replaced"
  [ -d "$watcher_scratch" ] && [ ! -L "$watcher_scratch" ] ||
    retire_refuse "launch_seat_retire_stale_identity" \
      "the recorded watcher scratch is not a directory"
  transcript_mtime=$((transcript_mtime_ns / 1000000000))
  transcript_activity_snapshot "$transcript_path" "$session_id" ||
    retire_refuse "launch_seat_retire_stale_identity" \
      "the session transcript activity could not be read"
  if [ "$done_evidence" -eq 1 ]; then
    [ -f "$watcher_scratch/done.txt" ] && [ ! -L "$watcher_scratch/done.txt" ] ||
      retire_refuse "launch_seat_retire_no_ack"
    done_mtime=$(file_mtime_epoch "$watcher_scratch/done.txt") ||
      retire_refuse "launch_seat_retire_stale_identity" \
        "done.txt mtime could not be read"
    [ "$done_mtime" -ge "$transcript_mtime" ] ||
      retire_refuse "launch_seat_retire_stale_identity" \
        "the session transcript is newer than done.txt"
  fi
  # Everything proven above is re-proven unchanged on every idle poll and at
  # every close gate.
  local retire_evidence_snapshot retire_snapshot_done_mtime=0
  local retire_poll_transcript_mtime=$transcript_mtime
  local retire_presend_transcript_mtime=$transcript_mtime quit_sent=0 quit_append_failed=0
  local quit_lift_due=0
  retire_evidence_snapshot=$(retire_evidence_text) ||
    retire_refuse "launch_seat_retire_stale_identity" \
      "the lifecycle, launch-ledger, acknowledgement or done.txt evidence could not be read"
  if [ "$done_evidence" -eq 1 ]; then
    retire_snapshot_done_mtime=$(printf '%s\n' "$retire_evidence_snapshot" |
      awk -F '\t' '$1 == "done" { n = split($2, part, ":"); print part[n] }')
    [ "$retire_snapshot_done_mtime" -ge "$transcript_mtime" ] ||
      retire_refuse "launch_seat_retire_stale_identity" \
        "the session transcript is newer than done.txt"
  fi

  local surface_list close_cmd target_ref receipt watcher_state
  local watcher_pid_file watcher_pid_inode
  cmux_build cmux_call_workspace_list "$cmux_bin"
  workspace_list=$("${cmux_call[@]}" 2>/dev/null) ||
    retire_refuse "launch_seat_retire_unresolved_workspace"
  whole_field_present "$workspace_list" "$target_workspace" ||
    retire_refuse "launch_seat_retire_unresolved_workspace"
  if [ "$target_mode" = shared ]; then
    cmux_build cmux_call_surface_list "$cmux_bin" "$target_workspace"
    surface_list=$("${cmux_call[@]}" 2>/dev/null) ||
      retire_refuse "launch_seat_retire_unresolved_workspace"
    whole_field_present "$surface_list" "$target_surface" ||
      retire_refuse "launch_seat_retire_unresolved_workspace"
    target_ref=$target_surface
    cmux_build cmux_call_close_surface "$cmux_bin" "$target_surface"
    close_cmd=$(shell_line "${cmux_call[@]}")
  else
    target_ref=$target_workspace
    cmux_build cmux_call_close_workspace "$cmux_bin" "$target_workspace"
    close_cmd=$(shell_line "${cmux_call[@]}")
  fi

  receipt="$watcher_scratch/retired-$target.txt"
  [ ! -e "$receipt" ] && [ ! -L "$receipt" ] ||
    retire_refuse "launch_seat_retire_stale_identity" \
      "a retirement receipt already exists"
  watcher_pid_file="$watcher_scratch/watcher.pid"
  watcher_pid_inode=$(watcher_pid_file_inode "$watcher_pid_file")
  if watcher_process_matches "$watcher_pid" "$watcher_pid_file" "$watcher_pid_inode"; then
    watcher_state=live
  else
    # A live pid that is not this watcher is a reuse, not this seat's watcher.
    watcher_state=dead
  fi

  # Bind the launch-recorded cmux UUID to the ref proven above. From here on
  # /quit and every close address only that UUID, which cmux never reuses.
  local send_target uuid_listing
  if [ "$target_ws_uuid" = - ] ||
    { [ "$target_mode" = shared ] && [ "$target_surface_uuid" = - ]; }; then
    retire_refuse "launch_seat_retire_target_uuid_unrecorded" \
      "the launch row records no cmux UUID; check that this is the seat before closing it by hand"
  fi
  cmux_build cmux_call_workspace_list_with_ids "$cmux_bin"
  uuid_listing=$("${cmux_call[@]}" 2>/dev/null) ||
    retire_refuse "launch_seat_retire_unresolved_workspace"
  [ "$(cmux_listing_line_count "$uuid_listing" "$target_workspace" "$target_ws_uuid")" -eq 1 ] ||
    retire_refuse "launch_seat_retire_unresolved_workspace"
  if [ "$target_mode" = shared ]; then
    cmux_build cmux_call_surface_list_with_ids "$cmux_bin" "$target_ws_uuid"
    uuid_listing=$("${cmux_call[@]}" 2>/dev/null) ||
      retire_refuse "launch_seat_retire_unresolved_workspace"
    [ "$(cmux_listing_line_count "$uuid_listing" "$target_surface" "$target_surface_uuid")" -eq 1 ] ||
      retire_refuse "launch_seat_retire_unresolved_workspace"
    send_target="surface-id:$target_surface_uuid"
    cmux_build cmux_call_close_surface "$cmux_bin" "$target_surface_uuid"
    close_cmd=$(shell_line "${cmux_call[@]}")
  else
    send_target="workspace-id:$target_ws_uuid"
    cmux_build cmux_call_close_workspace "$cmux_bin" "$target_ws_uuid"
    close_cmd=$(shell_line "${cmux_call[@]}")
  fi

  local stop_detail stop_rc elapsed=0 process_exit_proven=0 pid_state polls=0 nap
  pid_state=$(retire_pid_state "$target_pid")
  if [ "$pid_state" = unknown ]; then
    retire_refuse_with_close "launch_seat_retire_process_state_unknown" "$close_cmd" \
      "ps could not say whether pid $target_pid is running; nothing typed" || return $?
  fi
  if [ "$pid_state" = present ]; then
    # Identity is proven before any wait: a mismatch never polls.
    if ! retire_process_identity_matches "$target_pid" "$target_harness" "$session_id" \
      "$target_cwd" "$target_model" "$target_thinking" "$target_launch_timestamp"; then
      retire_refuse_with_close "launch_seat_retire_process_identity_unproven" "$close_cmd" ||
        return $?
    fi
    retire_deadline=$(retire_deadline_after "$RETIRE_IDLE_WAIT_SECONDS") || retire_deadline=""
    if [ -z "$retire_deadline" ]; then
      retire_refuse_with_close "launch_seat_retire_idle_wait_timeout" "$close_cmd" \
        "the idle-wait clock could not start; nothing typed" || return $?
    fi
    # Each poll re-proves the process, the cmux UUID, the transcript and the
    # evidence before safe-send looks at the pane. Only safe-send exit 8 (not
    # idle; nothing typed) waits for another poll.
    while :; do
      pid_state=$(retire_pid_state "$target_pid")
      case "$pid_state" in
        absent)
          # The proven process exited by itself: the recorded pid is quiet.
          process_exit_proven=1
          break
          ;;
        present) ;;
        *)
          retire_bounded_refuse poll "launch_seat_retire_process_state_unknown" "$close_cmd" yes \
            "ps could not say whether pid $target_pid is running; nothing typed" || return $?
          ;;
      esac
      if ! retire_process_identity_matches "$target_pid" "$target_harness" "$session_id" \
        "$target_cwd" "$target_model" "$target_thinking" "$target_launch_timestamp"; then
        retire_bounded_refuse poll "launch_seat_retire_process_identity_unproven" "$close_cmd" yes ||
          return $?
      fi
      if [ "$target_harness" = omp ]; then
        retire_deadline=""
        retire_refuse_with_close "launch_seat_retire_target_idle_unproven" "$close_cmd" \
          "OMP has no reviewed active-turn indicator; nothing typed" || return $?
      fi
      retire_live_identity_holds poll "$close_cmd" current || return $?
      retire_presend_transcript_mtime=$retire_poll_transcript_mtime
      stop_rc=0
      stop_detail=$(retire_run "$SCRIPT_DIR/safe-send.sh" --cmux "$cmux_bin" --require-idle \
        "$send_target" /quit 2>&1) || stop_rc=$?
      case "$stop_rc" in
        0)
          # /quit is now typed and submitted. This row is the watcher's only
          # cue to stop pinging the owner for this seat; no refusal before
          # this point writes it. A failed append leaves the pings on.
          # lifecycle_append refuses by exiting (a symlinked ledger), so it
          # runs in a subshell with stderr silenced: a refusal there warns,
          # sets a flag and retire still goes on to its exit wait, with no
          # row written and the pings on. After the exit wait the flag turns
          # into the one terminal refusal, so no close or receipt follows.
          if ! (lifecycle_append quit-sent "$target" - - - - - - - - - -) 2>/dev/null; then
            quit_append_failed=1
            printf 'warning: the quit-sent row for %s was not recorded; its watcher keeps pinging\n' \
              "$target" >&2
          fi
          # A refusal from here on tries to lift the mute, whether or not the
          # quit-sent append is known to have landed.
          quit_lift_due=1
          quit_sent=1
          break
          ;;
        8)
          polls=$((polls + 1))
          if [ "$polls" -ge "$RETIRE_IDLE_MAX_POLLS" ] || retire_deadline_passed; then
            retire_end_phase
            retire_refuse_with_close "launch_seat_retire_idle_wait_timeout" "$close_cmd" \
              "$stop_detail" \
              "the target stayed busy for up to ${RETIRE_IDLE_WAIT_SECONDS}s; nothing typed" ||
              return $?
          fi
          nap=$(python3 "$SCRIPT_DIR/lib/bounded-run.py" --remaining "$retire_deadline") ||
            nap=0
          [ "$nap" -le "$RETIRE_IDLE_POLL_SECONDS" ] || nap=$RETIRE_IDLE_POLL_SECONDS
          if [ "$nap" -le 0 ] || ! retire_run sleep "$nap"; then
            retire_end_phase
            retire_refuse_with_close "launch_seat_retire_idle_wait_timeout" "$close_cmd" \
              "$stop_detail" "the idle wait reached its ${RETIRE_IDLE_WAIT_SECONDS}s deadline; nothing typed" ||
              return $?
          fi
          ;;
        124)
          retire_end_phase
          retire_refuse_with_close "launch_seat_retire_idle_wait_timeout" "$close_cmd" \
            "$stop_detail" \
            "safe-send was stopped at the deadline; /quit may be typed and may be submitted; check the target input" ||
            return $?
          ;;
        9)
          retire_deadline=""
          retire_refuse_with_close "launch_seat_retire_stop_refused" "$close_cmd" \
            "$stop_detail" "/quit was typed but not submitted; clear it from the target input" ||
            return $?
          ;;
        10)
          retire_deadline=""
          retire_refuse_with_close "launch_seat_retire_stop_refused" "$close_cmd" \
            "$stop_detail" "/quit may be partly typed; Enter was not pressed; clear the target input" ||
            return $?
          ;;
        11)
          retire_deadline=""
          retire_refuse_with_close "launch_seat_retire_stop_refused" "$close_cmd" \
            "$stop_detail" "/quit was typed; Enter may not have been submitted; check the target input" ||
            return $?
          ;;
        *)
          retire_deadline=""
          retire_refuse_with_close "launch_seat_retire_stop_refused" "$close_cmd" "$stop_detail" ||
            return $?
          ;;
      esac
    done
    retire_deadline=""
    if [ "$quit_sent" -eq 1 ]; then
      while :; do
        pid_state=$(retire_pid_state "$target_pid")
        case "$pid_state" in
          absent) break ;;
          present) ;;
          *)
            retire_refuse_with_close "launch_seat_retire_process_state_unknown" "$close_cmd" \
              "ps could not say whether pid $target_pid exited; a /quit may be queued in the target pane" ||
              return $?
            ;;
        esac
        if [ "$elapsed" -ge "$RETIRE_EXIT_WAIT_SECONDS" ]; then
          if retire_target_shows_exit_dialog "$send_target" "$cmux_bin"; then
            # The warning comes before the close command: closing the target
            # would stop the very background work this refusal protects.
            printf 'WARNING: background work is running in the predecessor; closing it would stop that work. Let it finish, or stop it deliberately, before you run the close command below.\n' >&2
            retire_refuse_with_close "launch_seat_retire_background_work" "$close_cmd" \
              "background work is running in the predecessor; confirming its exit dialog would stop it" \
              "retire never answers that dialog; let the background work finish, or stop it deliberately in the target pane, and only then run the printed close" ||
              return $?
          fi
          retire_refuse_with_close "launch_seat_retire_stop_timeout" "$close_cmd" \
            "a /quit may be queued in the target pane" || return $?
        fi
        sleep 1
        elapsed=$((elapsed + 1))
      done
      process_exit_proven=1
    fi
    if [ "$quit_append_failed" -eq 1 ]; then
      retire_refuse_with_close "launch_seat_scratch_unsafe" "$close_cmd" \
        "the quit-sent row could not be written (seat-lifecycle.tsv is not a plain file); nothing was closed" ||
        return $?
    fi
  fi

  local settled_snapshot
  transcript_activity_snapshot "$transcript_path" "$session_id" ||
    {
      retire_refuse_with_close "launch_seat_retire_stale_identity" "$close_cmd" \
        "the session transcript activity could not be read" ||
        return $?
    }
  settled_snapshot=$transcript_activity_snapshot_text
  sleep "$RETIRE_SETTLE_SECONDS"
  transcript_activity_snapshot "$transcript_path" "$session_id" ||
    {
      retire_refuse_with_close "launch_seat_retire_stale_identity" "$close_cmd" \
        "the session transcript activity could not be read" ||
        return $?
    }
  if transcript_activity_changed_path "$settled_snapshot" \
    "$transcript_activity_snapshot_text" "$transcript_path"; then
    if [ "$transcript_activity_changed_path" != "$transcript_path" ]; then
      retire_refuse_with_close "launch_seat_retire_live_writing" "$close_cmd" \
        "active sub-agent transcript: $transcript_activity_changed_path" || return $?
    fi
    retire_refuse_with_close "launch_seat_retire_live_writing" "$close_cmd" ||
      return $?
  fi

  local retire_successful_close_cmd="" live_count
  retire_close_target "$process_exit_proven" "$target_mode" "$target_ws_uuid" \
    "$target_surface_uuid" "$cmux_bin" "$close_cmd" || return $?
  printf '%s\n' "$retire_successful_close_cmd"
  printf 'workspace closed: %s\n' "$target_ref" >"$receipt"
  cmux_build cmux_call_workspace_list "$cmux_bin"
  if workspace_list=$("${cmux_call[@]}" 2>/dev/null); then
    # The count exits only when a cmux call could not be built.
    live_count=$(live_predecessor_count "$lifecycle" "$target" "$cmux_bin" "$workspace_list") ||
      exit $?
  else
    live_count=unknown
  fi
  printf 'live predecessor seats: %s\n' "$live_count"
  printf 'retired %s watcher=%s pid=%s\n' "$target" "$watcher_state" "$watcher_pid"
  [ "$cleanup_plan_defer" -eq 1 ] || retire_cleanup_plan "$target" "$scratch"
}

launch_usage() {
  cat <<'EOF'
Usage: launch-seat.sh launch --kind <CHART|ROLL|RETRO|CLOSE|MERGE|SWEEP|DIRECTOR|continuation>
       --harness <claude|omp> --model <id> (--cwd <dir> | --worktree <repo:dir>)
       --brief <file> --scratch <dir> --name <label> [options]

DIRECTOR options:
  --mode attended|unattended  Required for DIRECTOR; invalid for other kinds.
  --mandate <file>            Required for unattended mode; invalid otherwise.
                              Every mandate-block heading must be filled as a ### heading.

DIRECTOR example:
  launch-seat.sh launch --kind DIRECTOR --harness claude --model claude-opus-5-5 --mode unattended --mandate <file> --worktree /Users/andrew/code/foundry:<path> --brief <file> --scratch <dir> --name <label>

Unattended DIRECTOR /loop interval: a whole brief line `Loop: <N>m` or `/loop <N>m` (N a positive integer) seeds the start prompt; otherwise 30m. Launch output prints LOOP <N>m either way.

Continuation seats: the brief is the predecessor's packet, exactly
<scratch>/handoff-<predecessor>.txt. The seat is launched as the kind
<predecessor> launched as, read from its launch row in <scratch> (a chain of
continuations resolves to the kind it started as): that kind's seat card,
model rule, watcher and kickoff. A DIRECTOR's continuation takes --mode and
--mandate as a DIRECTOR does. A packet elsewhere, no launch row, an ambiguous
one, or an unknown kind refuses before launch.

Unattended seats (Claude harness, watched kinds):
  --unattended                Start the seat with CLAUDE_SEAT_UNATTENDED=1 and
                              SEAT_SCRATCH=<watch scratch>, so a guard prompt
                              becomes a denial recorded in owed.log there.
                              DIRECTOR --mode unattended implies it.

Design seats (ROLL only):
  --design                    Arm the watcher with --design: it keeps
                              measuring context but never writes WRAP or
                              STOP. Refused with --wrap and with other kinds.
EOF
}

# Usage text for the watch subcommand. Keep it with the function so the
# timeout/exit contract is documented where it is implemented.
watch_usage() {
  cat <<'EOF'
Usage: launch-seat.sh watch --scratch <dir> [--timeout-min <min>]

Wait for done.txt or the next ask/reply in <dir>.
--install-helpers also installs log.sh, ping.sh and notify-owner.path into <dir>
(a hand-started seat gets the same helpers a launch installs).

Context-watch mode:
  --session-id <id> --label <row> [--poll-interval <sec>] [--model <id>]
  [--harness claude|omp] [--kind CHART|ROLL|RETRO|CLOSE|MERGE|SWEEP|DIRECTOR|continuation]
  [--cmux <path>] [--workspace workspace:<id>|<workspace-uuid>] [--design]
  --workspace is required for ROLL and continuation watches. It takes the
  short ref or the workspace UUID (a launch whose pointer send failed arms
  its watcher by UUID, which no retire can reassign).
  --design (ROLL only, never with --wrap-tokens): measure and record
  context.tsv, but never write WRAP, STOP or GROWTH-WARN.
  GROWTH-WARN holds this session's fast-context-growth rows from context.tsv;
  `wait-reply.py <dir> --growth-warn <handoff-packet>` waits for them.

Exit codes:
  0   success: an answer or done receipt arrived
  1   legacy non-context watch timed out (retained for compatibility)
  2   refused (any launch_seat_* refusal token)
  3   cmux command denied mid-operation
  4   context-watch poll window elapsed with no arrival (not a failure)

Default --timeout-min in context-watch mode is 240 minutes (4 hours).
An unwrapped watched seat gets one --fyi after 20 quiet transcript minutes,
only when --workspace is given and every pane in its recorded lineage is clear.
After WRAP, orchestration watches end after 5 quiet transcript minutes, or
after a same-lineage successor and receipt with at least 1 quiet minute.
EOF
}

claude_context_window() {
  local model="$1" table="$SCRIPT_DIR/../skills/_lib/model-windows.tsv"
  [ -f "$table" ] && [ ! -L "$table" ] || refuse "launch_seat_model_window_unknown"
  awk -F '\t' -v model="$model" '
    $1 == "model" && $2 == model { exact = $3 }
    $1 == "suffix" && length(model) >= length($2) &&
      substr(model, length(model) - length($2) + 1) == $2 { suffix = $3 }
    END {
      if (exact ~ /^[0-9]+$/ && exact > 0) print exact
      else if (suffix ~ /^[0-9]+$/ && suffix > 0) print suffix
      else print 200000
    }
  ' "$table"
}

claude_model_has_1m_window() {
  local window
  window=$(claude_context_window "$1") || return 1
  [ "$window" -ge 1000000 ]
}


wrapped_successor_ready() {
  local root="$1" label="$2" watch_scratch="$3"
  local lifecycle="$root/seat-lifecycle.tsv"
  [ -f "$lifecycle" ] && [ ! -L "$lifecycle" ] &&
    [ -f "$root/launch-ledger.tsv" ] && [ ! -L "$root/launch-ledger.tsv" ] || return 1
  if { [ ! -f "$watch_scratch/done.txt" ] || [ -L "$watch_scratch/done.txt" ]; } &&
    { [ ! -f "$watch_scratch/retired-$label.txt" ] || [ -L "$watch_scratch/retired-$label.txt" ]; }; then
    return 1
  fi
  awk -F '\t' -v target="$label" '
    function lineage(name, prefix) {
      prefix=name
      sub(/[0-9]+$/, "", prefix)
      return prefix == name ? "" : prefix
    }
    FNR == NR {
      if ($2 == "launch" && $3 == target) {
        targets++; th=$4; tc=$5; tw=$6; tp=$8
      }
      if ($2 == "ack" && $3 == target) { acks++; acknowledged=$11 }
      if ($2 == "launch") { launches[$3]++; row[$3]=$0 }
      next
    }
    $3 == th && $6 == tc && $8 == tw && $9 == tp && $10 == "launched" {
      target_count++; target_line=FNR
    }
    $2 == "continuation" && $10 == "launched" {
      for (name in launches) {
        if (name == target || launches[name] != 1) continue
        if (lineage(target) == "" || lineage(name) != lineage(target)) continue
        if (acks == 1 && name != acknowledged) continue
        split(row[name], fields, "\t")
        if (fields[5] == tc && $3 == fields[4] && $6 == fields[5] &&
            $8 == fields[6] && $9 == fields[8]) {
          successor_count++; successor_line=FNR
        }
      }
    }
    END {
      exit !(targets == 1 && acks <= 1 &&
        target_count == 1 && successor_count == 1 && successor_line > target_line)
    }
  ' <(effective_lifecycle_rows "$lifecycle" "$root/launch-ledger.tsv") "$root/launch-ledger.tsv"
}

# Copy this session's GROWTH-WARN rows from context.tsv to <watch>/GROWTH-WARN,
# whoever wrote them: one "<time> <warning>" line each. The file holds every
# warning so far, so a second trigger changes it, and it is replaced whole.
write_growth_warn() {
  local watch="$1" session="$2" warnings current=""
  [ -f "$watch/context.tsv" ] || return 0
  warnings=$(awk -F '\t' -v session="session=$session" \
    'NF == 7 && $2 == "GROWTH-WARN" && $6 == session { print $1 " " $7 }' \
    "$watch/context.tsv") || return 1
  [ -n "$warnings" ] || return 0
  [ ! -f "$watch/GROWTH-WARN" ] || current=$(cat "$watch/GROWTH-WARN")
  [ "$current" != "$warnings" ] || return 0
  rm -f -- "$watch/.GROWTH-WARN.tmp" &&
    printf '%s\n' "$warnings" >"$watch/.GROWTH-WARN.tmp" &&
    mv -f -- "$watch/.GROWTH-WARN.tmp" "$watch/GROWTH-WARN"
}

# Context watcher. Polls the scratch directory until a reply arrives, the
# context rails fire, or the timeout window elapses.
#
# Timeout contract:
#   * A timeout is a normal state, not a failure.
#   * In context-watch mode the watcher prints one line to stdout naming the
#     label, elapsed window, and last measured context/peak, then exits 4.
#   * The legacy non-context path is kept byte-for-byte and still returns 1.
#   * Default timeout_min is 240 minutes, overrideable with --timeout-min.
watch_command() {
  local timeout_min=240 session_id="" label=watch poll_interval=30 model="" harness=claude
  local context_watch=0 lifecycle_root="" watch_cwd_override="" ready_file="" watch_recorded=0 next_ask_override=""
  local watch_kind="" requested_wrap="" requested_wrap_set=0 cmux_bin=cmux watch_workspace="" watch_workspace_set=0 design_seat=0
  local quiet_minutes=5 quiet_seconds=300 install_helpers=0
  scratch=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --help) watch_usage; exit 0 ;;
      --install-helpers) install_helpers=1; shift ;;
      --scratch) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; scratch="$2"; shift 2 ;;
      --timeout-min) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; timeout_min="$2"; shift 2 ;;
      --session-id) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; session_id="$2"; context_watch=1; shift 2 ;;
      --label) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; label="$2"; context_watch=1; shift 2 ;;
      --poll-interval) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; poll_interval="$2"; context_watch=1; shift 2 ;;
      --model) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; model="$2"; context_watch=1; shift 2 ;;
      --harness) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; harness="$2"; context_watch=1; shift 2 ;;
      --kind) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; watch_kind="$2"; context_watch=1; shift 2 ;;
      --wrap-tokens) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; requested_wrap="$2"; requested_wrap_set=1; context_watch=1; shift 2 ;;
      --design) design_seat=1; context_watch=1; shift ;;
      --lifecycle-scratch) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; lifecycle_root="$2"; shift 2 ;;
      --cwd) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; watch_cwd_override="$2"; shift 2 ;;
      --ready-file) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; ready_file="$2"; shift 2 ;;
      --next-ask) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; next_ask_override="$2"; shift 2 ;;
      --cmux) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; cmux_bin="$2"; shift 2 ;;
      --workspace) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; watch_workspace="$2"; watch_workspace_set=1; shift 2 ;;
      *) refuse "launch_seat_argument_unknown" ;;
    esac
  done
  [ -n "$scratch" ] || refuse "launch_seat_scratch_missing"
  case "$timeout_min" in ''|*[!0-9]*) refuse "launch_seat_timeout_invalid" ;; esac
  [ "$timeout_min" -gt 0 ] || refuse "launch_seat_timeout_invalid"
  [ -x "$scratch/wait-reply.py" ] || [ -f "$scratch/wait-reply.py" ] || refuse "launch_seat_wait_helper_missing"
  if [ "$install_helpers" -eq 1 ]; then
    [ -d "$scratch" ] && [ ! -L "$scratch" ] || refuse "launch_seat_scratch_unsafe"
    refuse_symlinked_helper_targets
    copy_seat_helpers
  fi
  local next=1 arrived first remaining chunk
  while [ -e "$scratch/reply-$next.md" ]; do next=$((next + 1)); done
  if [ -n "$next_ask_override" ]; then
    case "$next_ask_override" in *[!0-9]*) refuse "launch_seat_argument_invalid" ;; esac
    [ "$next_ask_override" -gt 0 ] || refuse "launch_seat_argument_invalid"
    next=$next_ask_override
  fi

  # With the context flags absent, retain the original watcher byte-for-byte:
  # wait for the next reply/done receipt, print its first line, or time out.
  if [ "$context_watch" -eq 0 ]; then
    remaining=$((timeout_min * 60))
    while [ "$remaining" -gt 0 ]; do
      chunk=$remaining
      [ "$chunk" -le 1800 ] || chunk=1800
      if arrived=$(WAIT_REPLY_TIMEOUT_SECONDS="$chunk" python3 "$scratch/wait-reply.py" "$scratch" done.txt "ask-$next.md"); then
        first=$(sed -n '1p' "$scratch/$arrived")
        printf '%s: %s\n' "$arrived" "$first"
        return 0
      fi
      remaining=$((remaining - chunk))
    done
    return 1
  fi

  case "$poll_interval" in ''|*[!0-9]*) refuse "launch_seat_poll_interval_invalid" ;; esac
  [ "$poll_interval" -gt 0 ] && [ "$poll_interval" -le 300 ] || refuse "launch_seat_poll_interval_invalid"
  [ -n "$session_id" ] || refuse "launch_seat_session_id_missing"
  case "$harness" in claude|omp) ;; *) refuse "launch_seat_harness_invalid" ;; esac
  [[ "$label" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || refuse "launch_seat_label_invalid"
  case "$watch_kind" in ''|CHART|ROLL|RETRO|CLOSE|MERGE|SWEEP|DIRECTOR|continuation) ;; *) refuse "launch_seat_kind_invalid" ;; esac
  if [ "$design_seat" -eq 1 ]; then
    [ "$watch_kind" = ROLL ] || refuse "launch_seat_design_roll_only"
    [ "$requested_wrap_set" -eq 0 ] || refuse "launch_seat_design_wrap_conflict"
  fi
  if [ "$watch_workspace_set" -eq 1 ]; then
    # The short ref, or the workspace UUID (a launch whose pointer send failed
    # arms its watcher by UUID, which no concurrent retire can reassign).
    [[ "$watch_workspace" =~ ^workspace:[0-9]+$ ]] ||
      [[ "$watch_workspace" =~ $CMUX_UUID_PATTERN ]] ||
      refuse "launch_seat_argument_invalid"
  elif is_orchestration_kind "$watch_kind"; then
    refuse "launch_seat_argument_missing"
  fi
  if [ "$requested_wrap_set" -eq 1 ]; then
    requested_wrap=$(normalize_positive_decimal "$requested_wrap") ||
      refuse "launch_seat_wrap_tokens_invalid"
  fi

  local stop_tokens drain_tokens wrap_tokens default_stop=200000 default_drain=25000
  local context_window=200000 max_wrap self_contained=0
  local birth_grace_seconds birth_grace_sleep=3 birth_elapsed=0 birth_measured=0
  local transcript_wait_seconds transcript_wait_elapsed=0
  # Keep each harness's model grammar and window policy separate. Claude reads
  # the shared table; OMP reads its catalog. Directive thresholds are derived
  # only after the model's actual window is known.
  if [ "$harness" = claude ]; then
    if [ -n "$model" ]; then
      [[ "$model" =~ ^claude-[a-z0-9][a-z0-9.-]*(\[1m\])?$ ]] || refuse "launch_seat_model_unpinned"
      context_window=$(claude_context_window "$model")
      if [ "$context_window" -ge 1000000 ]; then
        default_stop=300000
        default_drain=30000
      fi
    fi
  else
    [[ "$model" =~ ^[a-z0-9][a-z0-9-]*/[A-Za-z0-9][A-Za-z0-9._:-]*$ ]] || refuse "launch_seat_model_unpinned"
    [ "$model" != provider/model ] || refuse "launch_seat_model_unpinned"
    context_window=$(resolve_omp_context_window "$model") ||
      refuse "launch_seat_model_window_unknown"
    if [ "$context_window" -ge 300000 ]; then
      default_stop=300000
      default_drain=30000
    else
      default_stop=$context_window
      default_drain=25000
    fi
  fi
  # Unset OR empty LAUNCH_SEAT_STOP_TOKENS / LAUNCH_SEAT_DRAIN_TOKENS both mean
  # "use the default" — the same convention as LAUNCH_SEAT_SOT_REPOS above: an
  # accidentally empty override restores the rail rather than disabling it, so
  # there is deliberately no empty-string case below. Any non-empty value must
  # be a positive integer and overrides the model-aware default. WRAP is
  # derived (STOP − 2×DRAIN); a non-positive result is its own refusal, since
  # either variable can cause it.
  stop_tokens=${LAUNCH_SEAT_STOP_TOKENS:-$default_stop}
  drain_tokens=${LAUNCH_SEAT_DRAIN_TOKENS:-$default_drain}
  case "$stop_tokens" in *[!0-9]*) refuse "launch_seat_stop_tokens_invalid" ;; esac
  case "$drain_tokens" in *[!0-9]*) refuse "launch_seat_drain_tokens_invalid" ;; esac
  [ "$stop_tokens" -gt 0 ] || refuse "launch_seat_stop_tokens_invalid"
  [ "$drain_tokens" -gt 0 ] || refuse "launch_seat_drain_tokens_invalid"
  # A design seat keeps kind ROLL for retirement and successor checks; only
  # its WRAP and STOP markers are suppressed, as for a self-contained kind.
  if is_self_contained_kind "$watch_kind" || [ "$design_seat" -eq 1 ]; then self_contained=1; fi
  if [ "$requested_wrap_set" -eq 1 ]; then
    [ "$context_window" -gt 60000 ] ||
      refuse "launch_seat_wrap_tokens_exceeds_window"
    max_wrap=$((context_window - 60000))
    decimal_exceeds "$requested_wrap" "$max_wrap" &&
      refuse "launch_seat_wrap_tokens_exceeds_window"
    wrap_tokens=$requested_wrap
    stop_tokens=$((requested_wrap + 60000))
  elif { [ "$watch_kind" = ROLL ] || [ "$watch_kind" = continuation ]; } \
    && [ "$context_window" -ge 1000000 ] \
    && [ -z "${LAUNCH_SEAT_STOP_TOKENS:-}" ] && [ "$stop_tokens" -eq 300000 ]; then
    wrap_tokens=300000
    stop_tokens=360000
  else
    wrap_tokens=$((stop_tokens - 2 * drain_tokens))
  fi
  [ "$wrap_tokens" -gt 0 ] || refuse "launch_seat_wrap_tokens_invalid"
  # A transcript may not exist while the process is still starting. Its
  # bounded wait is separate from the measurement grace, which starts only
  # after the transcript identity is available.
  birth_grace_seconds=$(resolve_birth_grace_seconds) ||
    refuse "launch_seat_birth_grace_seconds_invalid"
  transcript_wait_seconds=$(resolve_transcript_wait_seconds) ||
    refuse "launch_seat_transcript_wait_seconds_invalid"

  local lifecycle watch_cwd launch_rows launch_count launch_event launch_harness seat_pid=""
  local session_identity transcript_path session_device session_inode session_mtime_ns
  local spawn_ledger="$SCRIPT_DIR/lanes/spawn_ledger.py"
  local pool_board="$scratch/provider-pool-board.tsv"
  [ -f "$spawn_ledger" ] || refuse "launch_seat_context_helper_missing"
  lifecycle_root=${lifecycle_root:-$scratch}
  lifecycle="$lifecycle_root/seat-lifecycle.tsv"
  [ -d "$lifecycle_root" ] && [ ! -L "$lifecycle_root" ] ||
    refuse "launch_seat_scratch_unsafe"
  [ ! -L "$lifecycle" ] || refuse "launch_seat_scratch_unsafe"
  [ -e "$lifecycle" ] || touch "$lifecycle"
  watch_cwd=${watch_cwd_override:-$(pwd -P)}
  launch_rows=$(effective_lifecycle_rows "$lifecycle" "$lifecycle_root/launch-ledger.tsv" |
    awk -F '\t' -v label="$label" '$2 == "launch" && $3 == label')
  launch_count=$(printf '%s\n' "$launch_rows" | awk 'NF { count++ } END { print count + 0 }')
  [ "$launch_count" -le 1 ] || refuse "launch_seat_retire_ambiguous_label"
  if [ "$launch_count" -eq 1 ]; then
    launch_event=$launch_rows
    IFS=$'\t' read -r _ _ _ launch_harness watch_cwd _ _ seat_pid _ _ _ _ _ <<<"$launch_event"
    [ "$launch_harness" = "$harness" ] || refuse "launch_seat_retire_stale_identity" \
      "the watch harness does not match the recorded launch"
  fi
  # Without --cwd and without a launch row the working directory is only a
  # guess, so a transcript under another project directory would never be seen.
  # The session id is unique: find the transcript by id, or refuse now.
  local identity_mode=""
  if [ -z "$watch_cwd_override" ] && [ "$launch_count" -eq 0 ] &&
    [ "$harness" = claude ] && [ -z "${CLAUDE_TRANSCRIPT_PATH:-}" ]; then
    identity_mode=by-id
    resolve_session_identity "$harness" "$session_id" "$watch_cwd" "$identity_mode" >/dev/null || {
      printf 'launch-seat watch: no single transcript for session %s under the projects directory; pass --cwd\n' \
        "$session_id" >&2
      refuse "launch_seat_watch_cwd_required"
    }
  fi
  remaining=$((timeout_min * 60))
  while ! session_identity=$(resolve_session_identity "$harness" "$session_id" "$watch_cwd" "$identity_mode"); do
    if [ "$transcript_wait_elapsed" -ge "$transcript_wait_seconds" ] ||
      [ "$remaining" -le 0 ]; then
      refuse "launch_seat_transcript_unavailable"
    fi
    printf 'launch-seat watch: transcript unavailable; retrying (elapsed %ss / bound %ss)\n' \
      "$transcript_wait_elapsed" "$transcript_wait_seconds" >&2
    chunk=$birth_grace_sleep
    if [ $((transcript_wait_seconds - transcript_wait_elapsed)) -lt "$chunk" ]; then
      chunk=$((transcript_wait_seconds - transcript_wait_elapsed))
    fi
    if [ "$remaining" -lt "$chunk" ]; then
      chunk=$remaining
    fi
    [ "$chunk" -gt 0 ] || refuse "launch_seat_transcript_unavailable"
    sleep "$chunk"
    transcript_wait_elapsed=$((transcript_wait_elapsed + chunk))
    remaining=$((remaining - chunk))
  done
  IFS=$'\t' read -r transcript_path session_device session_inode session_mtime_ns <<<"$session_identity"

  # An absent board or a board with no directive rows is the supported,
  # healthy state. Only a board that actually contains content is refused.
  if [ ! -e "$pool_board" ] || [ ! -s "$pool_board" ]; then
    printf 'POOL status: idle — no directives; board absent or empty at %s\n' "$pool_board"
  else
    printf '%s\n' "POOL board at $pool_board contains directives; pool directives are not implemented. Use an empty or absent board." >&2
    refuse "launch_seat_pool_directive_unsupported"
  fi

  local measurement measure_rc launch_line context_tokens peak_tokens field measured_session
  local transcript_size previous_size="" transcript_mtime now wrapped_receipt_seen=0 idle_unwritable_mtime=""
  local transcript_activity_path transcript_activity_mtime transcript_activity_size
  local prompt_helper="$SCRIPT_DIR/watch-pane-prompt.py"
  local prompt_notifier=${LAUNCH_SEAT_NEEDS_ANDREW:-"$SCRIPT_DIR/../launchd-kit/notify-owner.sh"}
  local pane_status_file="$scratch/.pane-status" pane_state=unknown pane_reason=no_workspace pane_workspace=-
  local pane_shown=clear:- status_state status_reason status_workspace
  local growth_wait growth_wait_shown=""
  # The `watcher` hold is the persisted record, which an earlier watcher on
  # this scratch may have left open. Only a watcher that reads its own helper
  # status can close it, so a watch without --workspace never starts one.
  local watcher_hold_open=$watch_workspace_set watcher_hold_unrecorded=0 watcher_fallback_shown=""
  local -a measurement_args=(
    --harness "$harness" --scratch "$scratch" --label "$label"
    --seat-id "$session_id"
  )
  if [ -n "$model" ]; then
    measurement_args+=(--model "$model")
  fi
  # An unkinded watch has no fresh-work default, so its measurement resolves
  # the same plain rails as the watcher itself (MERGE is a non-fresh kind).
  measurement_args+=(--kind "${watch_kind:-MERGE}")
  # A design seat never hands off, so its measurement records context but
  # emits no STOP-AND-HAND-OFF or DIET-WARN directive.
  [ "$design_seat" -eq 0 ] || measurement_args+=(--no-directives)
  if [ -n "$requested_wrap" ]; then
    measurement_args+=(--wrap-tokens "$requested_wrap")
  fi
  context_tokens=""; peak_tokens=""; measured_session=""
  while [ "$remaining" -gt 0 ]; do
    if [ -n "$seat_pid" ] && ! "${LAUNCH_SEAT_PS:-ps}" -p "$seat_pid" >/dev/null 2>&1; then
      printf '%s: seat process gone pid=%s\n' "$label" "$seat_pid"
      return 0
    fi
    measure_rc=0
    measurement=$(cd "$watch_cwd" && python3 "$spawn_ledger" "${measurement_args[@]}" 2>&1) || measure_rc=$?
    if [ "$measure_rc" -eq 1 ] && [ "$birth_measured" -eq 0 ]; then
      if [ "$birth_elapsed" -ge "$birth_grace_seconds" ]; then
        printf '%s\n' "$measurement" >&2
        refuse "launch_seat_context_unavailable"
      fi
      printf 'launch-seat watch: birth measurement unavailable; retrying (elapsed %ss / grace %ss)\n' \
        "$birth_elapsed" "$birth_grace_seconds" >&2
      chunk=$birth_grace_sleep
      if [ $((birth_grace_seconds - birth_elapsed)) -lt "$chunk" ]; then
        chunk=$((birth_grace_seconds - birth_elapsed))
      fi
      if [ "$remaining" -lt "$chunk" ]; then
        chunk=$remaining
      fi
      if [ "$chunk" -le 0 ]; then
        printf '%s\n' "$measurement" >&2
        refuse "launch_seat_context_unavailable"
      fi
      sleep "$chunk"
      birth_elapsed=$((birth_elapsed + chunk))
      remaining=$((remaining - chunk))
      if [ "$remaining" -le 0 ]; then
        printf '%s\n' "$measurement" >&2
        refuse "launch_seat_context_unavailable"
      fi
      continue
    fi
    case "$measure_rc" in 0|3) ;; *) printf '%s\n' "$measurement" >&2; refuse "launch_seat_context_unavailable" ;; esac
    birth_measured=1
    printf '%s\n' "$measurement"
    launch_line=$(printf '%s\n' "$measurement" | awk -F '\t' '$2 == "launch" { line=$0 } END { print line }')
    [ -n "$launch_line" ] || refuse "launch_seat_context_unavailable"
    context_tokens=""
    peak_tokens=""
    measured_session=""
    while IFS= read -r field; do
      case "$field" in
        context=*) context_tokens=${field#context=} ;;
        peak=*) peak_tokens=${field#peak=} ;;
        session=*) measured_session=${field#session=} ;;
      esac
    done < <(printf '%s\n' "$launch_line" | tr '\t' '\n')
    if [ -n "$ready_file" ]; then
      case "$harness:$measured_session" in
        "claude:$session_id.jsonl") ;;
        "omp:"*_"$session_id.jsonl") ;;
        *) refuse "launch_seat_context_unavailable" ;;
      esac
    fi
    case "$context_tokens" in ''|*[!0-9]*) refuse "launch_seat_context_unavailable" ;; esac
    case "$peak_tokens" in ''|*[!0-9]*) refuse "launch_seat_context_unavailable" ;; esac
    if [ "$watch_recorded" -eq 0 ]; then
      if [ -n "$ready_file" ]; then
        [ ! -e "$ready_file" ] && [ ! -L "$ready_file" ] ||
          refuse "launch_seat_scratch_unsafe"
        printf '%s\t%s\t%s\t%s\t%s\n' "${BASHPID:-$$}" "$session_id" "$scratch" \
          "$session_device" "$session_inode" >"$ready_file"
      else
        lifecycle_append_at "$lifecycle_root" watch "$label" "$harness" "$watch_cwd" - "$session_id" \
          "${BASHPID:-$$}" "$scratch" - - "$session_device" "$session_inode"
      fi
      watch_recorded=1
    fi
    if [ "$self_contained" -eq 0 ] && [ "$peak_tokens" -ge "$wrap_tokens" ] && [ ! -e "$scratch/WRAP" ]; then
      (
        set -o noclobber
        # Only a ROLL or continuation seat runs from the ROLL card; MERGE and
        # SWEEP seats keep merge-sweep.md's own Stop rules.
        wrap_card=()
        if is_orchestration_kind "$watch_kind"; then
          wrap_card=("read $CHECKOUT/skills/orchestrate/references/seat-cards/roll-wrap.md § Stop rules")
        fi
        printf '%s\n' \
          WRAP \
          'take no new rows' \
          'finish in-flight rows to a solid stopping point, fast follows included' \
          'every lane writes its durable hand-back file' \
          'packet: the rows you keep + where the successor starts' \
          'hand off; wait for the ack' \
          ${wrap_card[@]+"${wrap_card[@]}"} >"$scratch/WRAP"
      ) 2>/dev/null || true
    fi
    if [ "$self_contained" -eq 0 ] && [ "$peak_tokens" -ge "$stop_tokens" ] && [ ! -e "$scratch/STOP" ]; then
      (
        set -o noclobber
        printf '%s\n' STOP "hard rail reached: context=$context_tokens peak=$peak_tokens stop=$stop_tokens" >"$scratch/STOP"
      ) 2>/dev/null || true
    fi

    # The early alarm, read back from context.tsv so a row the seat's own check
    # wrote is delivered too. A design seat gets no warning. Only a Claude seat
    # is asked to wait, and each change in whether it does is printed.
    if [ "$design_seat" -eq 0 ]; then
      write_growth_warn "$scratch" "$measured_session" ||
        printf 'launch-seat watch: GROWTH-WARN not written for %s\n' "$label" >&2
      if [ "$harness" = claude ]; then
        growth_wait="not running"
        # No lock file means no wait ever started here, so nothing to probe.
        if [ -e "$scratch/growth-wait.lock" ] &&
          python3 "$SCRIPT_DIR/wait-reply.py" "$scratch" --growth-wait-status; then
          growth_wait=running
        fi
        if [ "$growth_wait" != "$growth_wait_shown" ]; then
          growth_wait_shown=$growth_wait
          printf 'launch-seat watch: growth-warning wait %s for %s\n' "$growth_wait" "$label"
        fi
      fi
    fi

    # Invariant: every workspace in this launch lineage is scanned; each distinct
    # open prompt in each workspace produces exactly one ask file and one ping.
    # The pane is unknown until this poll's helper run writes a valid status,
    # and only a clear status lets the idle check below run. A watch without
    # --workspace has no pane to read, so its state stays unknown.
    if [ "$watch_workspace_set" -eq 1 ]; then
      pane_state=unknown pane_reason=helper_failed pane_workspace=$watch_workspace
      rm -f -- "$pane_status_file" 2>/dev/null || true
      if [ -e "$pane_status_file" ] || [ -L "$pane_status_file" ]; then
        pane_reason=status_stale
      fi
      python3 "$prompt_helper" --cmux "$cmux_bin" --workspace "$watch_workspace" \
        --scratch "$scratch" --lifecycle-scratch "$lifecycle_root" \
        --label "$label" --notifier "$prompt_notifier" \
        --status-file "$pane_status_file" || true
      if [ "$pane_reason" = helper_failed ] &&
        [ -f "$pane_status_file" ] && [ ! -L "$pane_status_file" ]; then
        status_state="" status_reason="" status_workspace=""
        IFS=$'\t' read -r status_state status_reason status_workspace <"$pane_status_file" || true
        case "$status_state" in
          clear|blocked|unknown|retired)
            pane_state=$status_state
            pane_reason=$status_reason
            pane_workspace=$status_workspace
            ;;
          *) pane_reason=status_unreadable ;;
        esac
      fi
    fi
    # The helper reports `retired` only when seat-lifecycle.tsv holds a
    # `quit-sent` row for this seat, which the retire path writes after
    # safe-send has typed /quit into it. From
    # there no owner ping is sent for the seat: no hold is recorded, no
    # fallback ping and no idle FYI. The watcher does not exit on that ground;
    # a retired receipt, done.txt, the poll window and the rest end it as
    # before. An unreadable ledger never reports `retired`.
    # A hold this loop decides itself (the helper failed, or its status could
    # not be read) is recorded by the helper's record mode under the key
    # `watcher`, as a pane's is: once per episode, pinged once it has persisted two polls over two minutes, and
    # closed once when the helper's own status is read again, whichever watcher
    # recorded it; a clear with no open record writes nothing. A watch without
    # --workspace is not a hold to record. When the record itself fails, the
    # notifier is called directly, once per shown state, and the end of the
    # hold re-arms that call.
    watcher_hold_unrecorded=0
    case "$pane_state:$pane_reason" in
      retired:*)
        watcher_fallback_shown=""
        ;;
      unknown:helper_failed | unknown:status_stale | unknown:status_unreadable)
        watcher_hold_open=1
        python3 "$prompt_helper" --record-hold "$pane_reason" --scratch "$scratch" \
          --label "$label" --notifier "$prompt_notifier" --workspace "$watch_workspace" ||
          watcher_hold_unrecorded=1
        ;;
      unknown:episode_state_failed)
        # The helper cannot read or write its own unknown-pane episode state, so
        # it cannot debounce a ping; the notifier is called directly, once per
        # shown state, rather than leaving the hold silent.
        watcher_hold_open=1
        watcher_hold_unrecorded=1
        ;;
      *)
        watcher_fallback_shown=""
        if [ "$watcher_hold_open" -eq 1 ] &&
          python3 "$prompt_helper" --record-hold clear --scratch "$scratch" \
            --label "$label" --notifier "$prompt_notifier" --workspace "$watch_workspace"; then
          watcher_hold_open=0
        fi
        ;;
    esac
    if [ "$pane_state:$pane_reason" != "$pane_shown" ]; then
      pane_shown="$pane_state:$pane_reason"
      if [ "$pane_state" = retired ]; then
        printf 'launch-seat watch: retire started for %s; owner pings stood down\n' "$label" >&2
      elif [ "$pane_state" != clear ]; then
        printf 'launch-seat watch: %s pane %s (%s) on %s; idle FYI held\n' \
          "$label" "$pane_state" "$pane_reason" "$pane_workspace" >&2
      fi
    fi
    if [ "$watcher_hold_unrecorded" -eq 1 ] && [ "$watcher_fallback_shown" != "$pane_shown" ]; then
      watcher_fallback_shown=$pane_shown
      "$prompt_notifier" \
        "$label watcher cannot read its own pane status ($pane_reason); its idle check is held" \
        --why "a seat whose watcher cannot read its status is never reported idle" \
        --source "$label" </dev/null >/dev/null 2>&1 || true
    fi

    # One FYI per idle episode: a live seat that has not wrapped and whose
    # transcript (or any sub-agent transcript) has been quiet for 45 minutes.
    # Never writes WRAP or STOP; the marker is written before the notifier runs.
    if [ "$pane_state" = clear ] && [ ! -e "$scratch/WRAP" ] && [ ! -e "$scratch/STOP" ] &&
      [ -f "$transcript_path" ] && [ ! -L "$transcript_path" ] &&
      [ ! -L "$scratch/idle-fyi.mtime" ] &&
      transcript_activity_snapshot "$transcript_path" "$session_id"; then
      local idle_fyi_seconds=2700 idle_now idle_marker=""
      idle_now=$(date -u +%s)
      if [ "$((idle_now - transcript_activity_mtime))" -ge "$idle_fyi_seconds" ]; then
        if [ -f "$scratch/idle-fyi.mtime" ]; then
          IFS= read -r idle_marker <"$scratch/idle-fyi.mtime" || idle_marker=""
        fi
        if [ "$idle_marker" != "$transcript_activity_mtime" ]; then
          # Fail closed: the FYI goes out only if the marker was written, so an
          # unwritable marker can never re-send it on every poll.
          if { printf '%s\n' "$transcript_activity_mtime" >"$scratch/idle-fyi.mtime"; } 2>/dev/null; then
            if ! "$prompt_notifier" \
              "$label: transcript idle for $(((idle_now - transcript_activity_mtime) / 60)) minutes; seat is live and not wrapped" \
              --fyi --source "$label" \
              --why "a stalled seat can sit silent for hours" \
              --default "no action needed; this FYI is not repeated for this idle stretch" >/dev/null 2>&1; then
              printf 'launch-seat watch: idle notification failed for %s\n' "$label" >&2
            fi
          elif [ "$idle_unwritable_mtime" != "$transcript_activity_mtime" ]; then
            idle_unwritable_mtime=$transcript_activity_mtime
            printf 'launch-seat watch: idle marker not writable for %s; idle FYI suppressed\n' "$label" >&2
          fi
        fi
      fi
    fi

    if is_orchestration_kind "$watch_kind" &&
      [ -f "$scratch/WRAP" ] && [ ! -L "$scratch/WRAP" ] &&
      [ -f "$transcript_path" ] && [ ! -L "$transcript_path" ]; then
      if transcript_activity_snapshot "$transcript_path" "$session_id"; then
        transcript_size=$transcript_activity_size
        transcript_mtime=$transcript_activity_mtime
      else
        transcript_size=""
        transcript_mtime=""
      fi
      now=$(date -u +%s)
      if [ -n "$transcript_size" ] && [ -n "$transcript_mtime" ]; then
        if [ -z "$previous_size" ] || [ "$transcript_size" -ne "$previous_size" ]; then
          previous_size=$transcript_size
        else
          if [ "$((now - transcript_mtime))" -ge "$quiet_seconds" ]; then
            printf '%s: wrapped transcript quiet for %s minutes\n' "$label" "$quiet_minutes"
            return 0
          fi
          if [ -n "$previous_size" ] && [ "$transcript_size" -eq "$previous_size" ] &&
            [ "$((now - transcript_mtime))" -ge 60 ] &&
            wrapped_successor_ready "$lifecycle_root" "$label" "$scratch"; then
            printf '%s: wrapped successor handoff recorded\n' "$label"
            return 0
          fi
          previous_size=$transcript_size
        fi
      fi
    fi

    chunk=$remaining
    [ "$chunk" -le 1800 ] || chunk=1800
    [ "$chunk" -le "$poll_interval" ] || chunk=$poll_interval
    local context_wait_remaining=$chunk pane_chunk
    while [ "$context_wait_remaining" -gt 0 ]; do
      pane_chunk=$context_wait_remaining
      [ "$pane_chunk" -le 15 ] || pane_chunk=15
      local -a wait_names=("ask-$next.md")
      if ! is_orchestration_kind "$watch_kind" || [ ! -f "$scratch/WRAP" ] ||
        [ "$wrapped_receipt_seen" -eq 0 ]; then
        wait_names=("retired-$label.txt" done.txt "ask-$next.md")
      fi
      if arrived=$(WAIT_REPLY_TIMEOUT_SECONDS="$pane_chunk" python3 "$scratch/wait-reply.py" \
        "$scratch" "${wait_names[@]}"); then
        first=$(sed -n '1p' "$scratch/$arrived")
        case "$arrived" in
          "retired-$label.txt")
            printf 'retired: %s\n' "$first"
            return 0
            ;;
          done.txt)
            if is_orchestration_kind "$watch_kind" && [ -f "$scratch/WRAP" ]; then
              wrapped_receipt_seen=1
              break
            fi
            printf '%s: %s\n' "$arrived" "$first"
            return 0
            ;;
          "ask-$next.md")
            printf '%s: %s\n' "$arrived" "$first"
            if [ -z "$ready_file" ]; then
              local successor_next=$((next + 1)) successor_pid="" successor_wait=0
              local successor_pid_file="$scratch/watcher.pid"
              local successor_output="$scratch/watcher.out"
              local successor_ready="$scratch/watcher.ready"
              local -a manual_args=(
                "$SCRIPT_DIR/launch-seat.sh" watch
                --scratch "$scratch" --timeout-min "$timeout_min"
                --session-id "$session_id" --label "$label"
                --poll-interval "$poll_interval" --harness "$harness"
                --next-ask "$successor_next"
              )
              [ -z "$model" ] || manual_args+=(--model "$model")
              [ -z "$watch_kind" ] || manual_args+=(--kind "$watch_kind")
              [ "$requested_wrap_set" -eq 0 ] ||
                manual_args+=(--wrap-tokens "$requested_wrap")
              [ "$design_seat" -eq 0 ] || manual_args+=(--design)
              [ -z "$lifecycle_root" ] ||
                manual_args+=(--lifecycle-scratch "$lifecycle_root")
              [ -z "$watch_cwd_override" ] ||
                manual_args+=(--cwd "$watch_cwd_override")
              manual_args+=(--cmux "$cmux_bin")
              [ "$watch_workspace_set" -eq 0 ] ||
                manual_args+=(--workspace "$watch_workspace")
              local -a successor_args=(
                "${manual_args[@]}" --ready-file "$successor_ready"
              )
              local successor_line successor_pid_inode=""
              local ready_pid="" ready_session="" ready_scratch="" ready_device="" ready_inode=""
              successor_line=$(shell_line "${manual_args[@]}")
              if [ -e "$successor_ready" ] || [ -L "$successor_ready" ]; then
                printf 'RE-ARM: %s\n' "$successor_line" >&2
                return 2
              fi
              # The re-arming watcher may own watcher.pid and watcher.pid.inode
              # in this scratch. A successor replaces the pid-file, so its
              # recorded inode differs from this one.
              local stale_pid_inode successor_inode_now="" successor_reason=""
              stale_pid_inode=$(watcher_pid_file_inode "$successor_pid_file")
              if detach_watcher "$successor_pid_file" "$successor_output" \
                "${successor_args[@]}"; then
                # detach_watcher returns when its first child exits; the
                # grandchild writes watcher.pid, then watcher.pid.inode, later.
                # Poll for both inside the same 5 s watcher.ready budget.
                while [ "$successor_wait" -lt 50 ]; do
                  if [ -z "$successor_pid" ]; then
                    successor_inode_now=$(watcher_pid_file_inode "$successor_pid_file")
                    if [ -n "$successor_inode_now" ] &&
                      [ "$successor_inode_now" != "$stale_pid_inode" ] &&
                      [ -f "$successor_pid_file" ] && [ ! -L "$successor_pid_file" ]; then
                      read -r successor_pid <"$successor_pid_file" || successor_pid=""
                      case "$successor_pid" in ''|*[!0-9]*) break ;; esac
                    fi
                  fi
                  if [ -n "$successor_pid" ]; then
                    [ ! -s "$successor_ready" ] || break
                    kill -0 "$successor_pid" 2>/dev/null || break
                  fi
                  sleep 0.1
                  successor_wait=$((successor_wait + 1))
                done
                if [ ! -f "$successor_pid_file" ] || [ -L "$successor_pid_file" ]; then
                  successor_reason="watcher.pid missing at $successor_pid_file"
                elif [ -z "$successor_inode_now" ]; then
                  successor_reason="watcher.pid.inode missing at $successor_pid_file.inode"
                elif [ "$successor_inode_now" = "$stale_pid_inode" ]; then
                  successor_reason="watcher.pid.inode at $successor_pid_file.inode not rewritten by the successor"
                else
                  case "$successor_pid" in
                    ''|*[!0-9]*) successor_reason="watcher.pid at $successor_pid_file is not a pid" ;;
                    *) [ -s "$successor_ready" ] ||
                      successor_reason="watcher.ready missing at $successor_ready" ;;
                  esac
                fi
                if [ -n "$successor_reason" ]; then
                  case "$successor_pid" in
                    '') successor_reason="$successor_reason after 5 s" ;;
                    *[!0-9]*) ;;
                    *)
                      if kill -0 "$successor_pid" 2>/dev/null; then
                        successor_reason="$successor_reason after 5 s"
                      else
                        successor_reason="$successor_reason; successor pid $successor_pid exited"
                      fi
                      ;;
                  esac
                fi
                if [ -n "$successor_reason" ]; then
                  printf 'RE-ARM-FAILED: %s\n' "$successor_reason" >&2
                  printf 'RE-ARM: %s\n' "$successor_line" >&2
                  return 2
                fi
                if [ -s "$successor_ready" ] && [ ! -L "$successor_ready" ]; then
                  IFS=$'\t' read -r ready_pid ready_session ready_scratch ready_device ready_inode \
                    <"$successor_ready" || ready_pid=""
                fi
                successor_pid_inode=$(watcher_pid_file_inode "$successor_pid_file")
                if [ "$ready_pid" = "$successor_pid" ] &&
                  [ "$ready_session" = "$session_id" ] &&
                  [ "$ready_scratch" = "$scratch" ] &&
                  [ -n "$ready_device" ] && [ -n "$ready_inode" ] &&
                  [ -n "$successor_pid_inode" ] &&
                  kill -0 "$successor_pid" 2>/dev/null; then
                  rm -f -- "$successor_ready"
                  printf 'RE-ARMED: %s\n' "$successor_pid" >&2
                  printf 'LATER ASKS: %s\n' "$successor_output" >&2
                  printf 'RE-ARM-IF-DEAD: %s\n' "$successor_line" >&2
                  return 0
                fi
              fi
              printf 'RE-ARM: %s\n' "$successor_line" >&2
              return 2
            fi
            next=$((next + 1))
            break
            ;;
        esac
      else
        remaining=$((remaining - pane_chunk))
        context_wait_remaining=$((context_wait_remaining - pane_chunk))
        if [ "$context_wait_remaining" -gt 0 ] && [ "$watch_workspace_set" -eq 1 ]; then
          python3 "$prompt_helper" --cmux "$cmux_bin" --workspace "$watch_workspace" \
            --scratch "$scratch" --lifecycle-scratch "$lifecycle_root" \
            --label "$label" --notifier "$prompt_notifier" || true
        fi
      fi
    done
  done
  # Timeout is a normal state for a director seat; report it distinctly from
  # any refusal so the caller can tell an expired window from a crash.
  printf '%s: poll window elapsed after %s seconds (context=%s peak=%s)\n' \
    "$label" "$((timeout_min * 60))" "$context_tokens" "$peak_tokens"
  return 4
}

census_command() {
  scratch=""
  cwd=""
  harness=claude
  cmux_bin=cmux
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --scratch) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; scratch="$2"; shift 2 ;;
      --cwd) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; cwd="$2"; shift 2 ;;
      --harness) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; harness="$2"; shift 2 ;;
      --cmux) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; cmux_bin="$2"; shift 2 ;;
      *) refuse "launch_seat_argument_unknown" ;;
    esac
  done
  [ -n "$scratch" ] || refuse "launch_seat_scratch_missing"
  [ -d "$cwd" ] || refuse "launch_seat_cwd_missing"
  case "$harness" in omp|claude) ;; *) refuse "launch_seat_harness_invalid" ;; esac
  guard_scratch
  layout_scratch
  run_census
}

sha256_file() {
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 <"$1" | awk '{print $1}'
  elif command -v sha256sum >/dev/null 2>&1; then
    sha256sum <"$1" | awk '{print $1}'
  else
    refuse "launch_seat_sha256_unavailable"
  fi
}

render_extract() {
  local target="$1" source="$2" start="$3" end="$4" digest="$5" extracted_ts="$6" hash="$7"
  {
    printf 'source: %s:%s-%s · sha256(file)=%s · extracted %s\n' \
      "$source" "$start" "$end" "$hash" "$extracted_ts"
    awk -v s="$start" -v e="$end" 'NR>=s && NR<=e {print}' <"$source"
    printf 'digest: %s\n' "$digest"
  } >"$target"
}

extract_spec() {
  local spec="$1" extract_scratch="$2" force="$3"
  [ -f "$spec" ] && [ ! -L "$spec" ] || refuse "launch_seat_extract_spec_missing"
  [ -n "$extract_scratch" ] || refuse "launch_seat_scratch_missing"
  [ ! -L "$extract_scratch" ] || refuse "launch_seat_scratch_unsafe"
  mkdir -p "$extract_scratch"
  local scratch_abs
  scratch_abs=$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve())' "$extract_scratch")
  [ "$scratch_abs" != / ] || refuse "launch_seat_scratch_unsafe"
  case "$scratch_abs/" in
    "$HOME/"|"$HOME/.claude/"*|"$HOME/.omp/"*) refuse "launch_seat_scratch_unsafe" ;;
  esac
  [ ! -L "$extract_scratch/gh-state" ] || refuse "launch_seat_scratch_unsafe"
  mkdir -p "$extract_scratch/gh-state"

  local raw name source start end digest tabs line_count hash target tmp
  local extracted_ts existing_ts
  while IFS= read -r raw <&3 || [ -n "$raw" ]; do
    [ -n "$raw" ] || continue
    tabs=$(printf '%s' "$raw" | awk -F '\t' '{print NF-1}')
    [ "$tabs" -eq 4 ] || refuse "launch_seat_extract_spec_invalid"
    IFS=$'\t' read -r name source start end digest <<<"$raw"
    case "$name" in ''|.|..|*[!A-Za-z0-9._-]*) refuse "launch_seat_extract_spec_invalid" ;; esac
    [ -n "$source" ] && [ -n "$digest" ] || refuse "launch_seat_extract_spec_invalid"
    case "$digest" in *$'\n'*|*$'\r'*) refuse "launch_seat_extract_spec_invalid" ;; esac
    case "$start:$end" in
      *[!0-9:]*|:*|*:) refuse "launch_seat_extract_range_missing" ;;
    esac
    [ "$start" -gt 0 ] && [ "$end" -ge "$start" ] || refuse "launch_seat_extract_range_missing"
    [ -f "$source" ] && [ ! -L "$source" ] || refuse "launch_seat_extract_range_missing"
    line_count=$(awk 'END {print NR}' <"$source")
    [ "$end" -le "$line_count" ] || refuse "launch_seat_extract_range_missing"
    hash=$(sha256_file "$source")
    target="$extract_scratch/gh-state/$name.md"
    [ ! -L "$target" ] || refuse "launch_seat_extract_exists_differing"
    if [ -e "$target" ] && [ ! -f "$target" ]; then
      refuse "launch_seat_extract_exists_differing"
    fi
    tmp=$(mktemp "$extract_scratch/gh-state/.launch-seat-extract.XXXXXX")
    trap 'rm -f "$tmp"' EXIT
    extracted_ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    if [ -f "$target" ]; then
      existing_ts=$(sed -n '1s/^.* · extracted //p' "$target")
      if [ -n "$existing_ts" ]; then
        render_extract "$tmp" "$source" "$start" "$end" "$digest" "$existing_ts" "$hash"
        if cmp -s "$tmp" "$target"; then
          rm -f "$tmp"
          tmp=""
          trap - EXIT
          continue
        fi
      fi
      if [ "$force" -ne 1 ]; then
        refuse "launch_seat_extract_exists_differing"
      fi
    fi
    render_extract "$tmp" "$source" "$start" "$end" "$digest" "$extracted_ts" "$hash"
    mv -f "$tmp" "$target"
    tmp=""
    trap - EXIT
  done 3<"$spec"
}

extract_command() {
  local spec="" extract_scratch="" force=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --spec) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; spec="$2"; shift 2 ;;
      --scratch) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; extract_scratch="$2"; shift 2 ;;
      --force) force=1; shift ;;
      *) refuse "launch_seat_argument_unknown" ;;
    esac
  done
  [ -n "$spec" ] || refuse "launch_seat_extract_spec_missing"
  extract_spec "$spec" "$extract_scratch" "$force"
}

command_name=launch
case "${1-}" in
  launch|relay|watch|census|extract|acknowledge|retire|accept-handoff) command_name="$1"; shift ;;
esac
case "$command_name" in
  relay) relay_command "$@"; exit 0 ;;
  watch) watch_command "$@"; exit $? ;;
  census) census_command "$@"; exit 0 ;;
  extract) extract_command "$@"; exit 0 ;;
  acknowledge) acknowledge_command "$@"; exit 0 ;;
  retire) retire_command "$@"; exit 0 ;;
  accept-handoff) accept_handoff_command "$@"; exit $? ;;
esac

kind=""; harness=""; model=""; thinking=""; effort=""; wrap_override=""; wrap_override_set=0
disk_floor=""; disk_floor_set=0; disk_floor_used=""
cwd=""; worktree=""; brief=""; scratch=""; name=""
hook=""; lint_cmd=""; cmux_bin=cmux; pgrep_bin=pgrep; ready_timeout=30; transcript_timeout=90; dry_run=0; do_census=1
allow_shared_clone=0; reason=""; shared_clone_reason="-"; no_watch=0
work_kind=""; pool_config=""; model_reason=""; sandbox=0; mode=""; mandate=""
unattended=0; design_seat=0; rows_flag=""; rows_flag_set=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --help) launch_usage; exit 0 ;;
    --rows) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; rows_flag="$2"; rows_flag_set=1; shift 2 ;;
    --kind) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; kind="$2"; shift 2 ;;
    --harness) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; harness="$2"; shift 2 ;;
    --model) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; model="$2"; shift 2 ;;
    --mode) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; mode="$2"; shift 2 ;;
    --mandate) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; mandate="$2"; shift 2 ;;
    --work-kind) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; work_kind="$2"; shift 2 ;;
    --pool-config) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; pool_config="$2"; shift 2 ;;
    --thinking) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; thinking="$2"; shift 2 ;;
    --effort) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; effort="$2"; shift 2 ;;
    --wrap) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; wrap_override="$2"; wrap_override_set=1; shift 2 ;;
    --cwd) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; cwd="$2"; shift 2 ;;
    --worktree) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; worktree="$2"; shift 2 ;;
    --brief) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; brief="$2"; shift 2 ;;
    --scratch) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; scratch="$2"; shift 2 ;;
    --name) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; name="$2"; shift 2 ;;
    --hook) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; hook="$2"; shift 2 ;;
    --lint) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; lint_cmd="$2"; shift 2 ;;
    --cmux) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; cmux_bin="$2"; shift 2 ;;
    --pgrep) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; pgrep_bin="$2"; shift 2 ;;
    --no-watch) no_watch=1; shift ;;
    --sandbox) sandbox=1; shift ;;
    --unattended) unattended=1; shift ;;
    --design) design_seat=1; shift ;;
    --ready-timeout) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; ready_timeout="$2"; shift 2 ;;
    --transcript-timeout) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; transcript_timeout="$2"; shift 2 ;;
    --dry-run) dry_run=1; shift ;;
    --no-census) do_census=0; shift ;;
    --allow-shared-clone) allow_shared_clone=1; shift ;;
    --reason) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; reason="$2"; shift 2 ;;
    --disk-floor) [ "$#" -ge 2 ] || refuse "launch_seat_argument_missing"; disk_floor="$2"; disk_floor_set=1; shift 2 ;;
    *) refuse "launch_seat_argument_unknown" ;;
  esac
done

case "$kind" in CHART|ROLL|RETRO|CLOSE|MERGE|SWEEP|DIRECTOR|continuation) ;; *) refuse "launch_seat_kind_invalid" ;; esac
case "$harness" in omp|claude) ;; *) refuse "launch_seat_harness_invalid" ;; esac
# LAUNCH_SEAT_CLAUDE_SETTINGS is unset, on or off, exactly; set but empty is
# refused. It is checked for both harnesses, though only a Claude seat's start
# command changes (build_claude_launch). The refusal never prints the value.
case "${LAUNCH_SEAT_CLAUDE_SETTINGS-off}" in on|off) ;; *) refuse "launch_seat_claude_settings_invalid" ;; esac
# seat_kind is the seat this launch is told it is: its own kind, or for a
# continuation the kind of the seat it continues, resolved before any
# kind-specific gate. Every gate below (mode and mandate, watcher, --wrap,
# model, kickoff, watcher kind) then treats a continuation exactly as a direct
# launch of that kind; the ledger still records it as a continuation.
seat_kind=$kind
if [ "$kind" = continuation ]; then
  case "${brief##*/}" in handoff-*.txt) ;; *) refuse "launch_seat_continuation_brief_invalid" ;; esac
  [ -n "$scratch" ] || refuse "launch_seat_scratch_missing"
  [ -s "$brief" ] || refuse "launch_seat_brief_missing"
  resolve_continued_kind
fi
if [ "$seat_kind" = DIRECTOR ]; then
  check_director_mode
else
  [ -z "$mode" ] || refuse "launch_seat_director_mode_kind_invalid"
  [ -z "$mandate" ] || refuse "launch_seat_director_mandate_kind_invalid"
fi
watch_required=0
case "$seat_kind" in CHART|ROLL|RETRO|CLOSE|DIRECTOR) watch_required=1 ;; esac
# Every continuation is watched, whatever it continues; its watcher's kind
# (and so its WRAP and STOP policy) is still the seat kind.
[ "$kind" != continuation ] || watch_required=1
[ -n "$scratch" ] || refuse "launch_seat_scratch_missing"
[ -n "$name" ] || refuse "launch_seat_name_missing"
[ -s "$brief" ] || refuse "launch_seat_brief_missing"
[ -z "$cwd" ] || [ -z "$worktree" ] || refuse "launch_seat_cwd_conflict"
[ -n "$cwd" ] || [ -n "$worktree" ] || refuse "launch_seat_cwd_missing"
case "$ready_timeout" in ''|*[!0-9]*) refuse "launch_seat_timeout_invalid" ;; esac
case "$transcript_timeout" in ''|*[!0-9]*) refuse "launch_seat_timeout_invalid" ;; esac
[ "$transcript_timeout" -gt 0 ] || refuse "launch_seat_timeout_invalid"
[[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || refuse "launch_seat_name_invalid"
for option_value in "$model" "$thinking" "$effort" "$wrap_override" "$cwd" "$brief" "$scratch" "$reason" "$work_kind" "$pool_config" "$mode" "$mandate"; do
  case "$option_value" in -*) refuse "launch_seat_argument_invalid" ;; esac
done
# Row claims: every launch reads its brief through launch_rows.py, one checked
# descriptor (a symlinked brief, a FIFO or a directory refuses), because only
# the read can say whether it holds a ROWS line. The grammar is in the
# helper's docstring. Nothing has been created yet.
launch_row_ids=(); launch_row_claimed=(); launch_row_findings=(); launch_row_results=()
launch_item_ids=()
launch_row_attempted=(); launch_row_maybe_held=(); launch_rows_still_held=()
refused_seat_tree=()
launch_rows_holder=""
launch_rows_helper="$SCRIPT_DIR/../skills/launch-seat/launch_rows.py"
launch_rows_row_item=${LAUNCH_SEAT_ROW_ITEM:-$SCRIPT_DIR/row-item.sh}
launch_rows_timeout=${LAUNCH_SEAT_ROW_ITEM_TIMEOUT:-15}
[ -f "$launch_rows_helper" ] && [ ! -L "$launch_rows_helper" ] ||
  refuse "launch_seat_rows_helper_missing"
launch_rows_args=(parse "$brief")
[ "$rows_flag_set" -eq 0 ] || launch_rows_args+=(--rows "$rows_flag")
launch_rows_parse_rc=0
launch_rows_out=$(python3 -I "$launch_rows_helper" "${launch_rows_args[@]}" 2>&1) ||
  launch_rows_parse_rc=$?
case "$launch_rows_parse_rc" in
  0)
    if [ -n "$launch_rows_out" ]; then
      while IFS= read -r launch_row_id; do
        [[ "$launch_row_id" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$ ]] ||
          refuse "launch_seat_rows_parse_failed"
        launch_row_ids+=("$launch_row_id")
      done <<<"$launch_rows_out"
    fi
    ;;
  2)
    case "$launch_rows_out" in
      launch_seat_rows_line_empty|launch_seat_rows_line_spacing|launch_seat_rows_line_empty_slot|\
launch_seat_rows_line_status|launch_seat_rows_line_malformed|launch_seat_rows_line_duplicate|\
launch_seat_rows_id_invalid|launch_seat_rows_id_repeated|launch_seat_rows_conflict)
        refuse "$launch_rows_out" ;;
      *) refuse "launch_seat_rows_parse_failed" ;;
    esac
    ;;
  3) refuse "launch_seat_rows_brief_unsafe" ;;
  *) refuse "launch_seat_rows_parse_failed" ;;
esac
# A continuation moves the ids of its packet's ITEMS: line (continue_launch_items)
# and claims nothing from a ROWS line, which it ignores; --rows names no
# continuation's rows and refuses. A malformed ITEMS line refuses by its name
# before anything is created.
if [ "$kind" = continuation ]; then
  [ "$rows_flag_set" -eq 0 ] || refuse "launch_seat_rows_continuation"
  launch_row_ids=()
  launch_items_rc=0
  launch_items_out=$(python3 -I "$launch_rows_helper" parse "$brief" --grammar items 2>&1) ||
    launch_items_rc=$?
  case "$launch_items_rc" in
    0)
      if [ -n "$launch_items_out" ]; then
        while IFS= read -r launch_item_id; do
          [[ "$launch_item_id" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] ||
            refuse "launch_seat_rows_parse_failed"
          launch_item_ids+=("$launch_item_id")
        done <<<"$launch_items_out"
      fi
      ;;
    2)
      case "$launch_items_out" in
        launch_seat_items_line_indent|launch_seat_items_line_bullet|launch_seat_items_line_prefix|\
launch_seat_items_line_empty|launch_seat_items_line_spacing|launch_seat_items_line_empty_slot|\
launch_seat_items_line_parens|launch_seat_items_line_malformed)
          refuse "$launch_items_out" ;;
        *) refuse "launch_seat_rows_parse_failed" ;;
      esac
      ;;
    3) refuse "launch_seat_rows_brief_unsafe" ;;
    *) refuse "launch_seat_rows_parse_failed" ;;
  esac
fi
if [ "${#launch_row_ids[@]}" -gt 0 ]; then
  if [ "$watch_required" -eq 0 ] || [ "$no_watch" -eq 1 ]; then
    # Only the flag refuses: a brief that arms no watcher may carry the line
    # for drift. Nothing is written for it.
    [ "$rows_flag_set" -eq 0 ] || refuse "launch_seat_rows_unwatched"
    printf 'launch_seat_items_unwatched\n' >&2
    launch_row_ids=()
  fi
fi
# A design seat's watcher never writes WRAP or STOP, so a WRAP override has
# nothing to set; only a ROLL row is designed.
if [ "$design_seat" -eq 1 ]; then
  [ "$kind" = ROLL ] || refuse "launch_seat_design_roll_only"
  [ "$wrap_override_set" -eq 0 ] || refuse "launch_seat_design_wrap_conflict"
fi
if [ "$wrap_override_set" -eq 1 ]; then
  wrap_override=$(normalize_positive_decimal "$wrap_override") ||
    refuse "launch_seat_wrap_tokens_invalid"
  case "$seat_kind" in ROLL) ;; *) refuse "launch_seat_wrap_tokens_roll_only" ;; esac
fi
# A work kind resolves the model through the pool configuration's fit table:
# the first eligible entry this harness can drive. An explicit --model still
# wins and is labelled caller-pinned. Every resolution failure refuses by name;
# nothing falls back to a model. The chosen id then passes through exactly the
# same checks below as an explicit one, the Gemini Pro refusal included.
if [ -z "$work_kind" ]; then
  [ -z "$pool_config" ] || refuse "launch_seat_pool_config_without_work_kind"
else
  resolver_args=(--work-kind "$work_kind" --harness "$harness")
  [ -z "$pool_config" ] || resolver_args+=(--config "$pool_config")
  resolver_rc=0
  resolver_out=$(python3 -I "$SCRIPT_DIR/work_kind_model.py" "${resolver_args[@]}") || resolver_rc=$?
  case "$resolver_rc" in
    0) ;;
    3) refuse "launch_seat_pool_config_invalid" ;;
    4) refuse "launch_seat_work_kind_undeclared" ;;
    5) refuse "launch_seat_work_kind_no_drivable_model" ;;
    7) refuse "launch_seat_work_kind_unqualified" ;;
    *) refuse "launch_seat_work_kind_unresolved" ;;
  esac
  # Success is exactly one `model<TAB>reason` line; anything else is malformed
  # resolver output and refuses rather than being partly read.
  case "$resolver_out" in
    *$'\n'*)
      printf 'launch-seat: malformed work-kind resolver output: expected exactly one line\n' >&2
      refuse "launch_seat_work_kind_unresolved" ;;
  esac
  resolved_model="${resolver_out%%$'\t'*}"
  resolved_reason="${resolver_out#*$'\t'}"
  if [ "$resolved_model" = "$resolver_out" ] || [ -z "$resolved_model" ] \
    || [ -z "$resolved_reason" ] || [[ "$resolved_reason" == *$'\t'* ]]; then
    printf 'launch-seat: malformed work-kind resolver output: expected one model<TAB>reason line\n' >&2
    refuse "launch_seat_work_kind_unresolved"
  fi
  if [ -n "$model" ]; then
    model_reason="caller-pinned"
  else
    model="$resolved_model"
    model_reason="$resolved_reason"
  fi
fi
# A continuation uses the same resumable-work instructions as a fresh launch.
if [ "$harness" = claude ]; then
  case "$model" in
    *[[:space:]]*) refuse "launch_seat_process_pattern_unrepresentable" ;;
  esac
fi
if [ "$allow_shared_clone" -eq 1 ]; then
  [ -n "$reason" ] || refuse "launch_seat_shared_clone_reason_missing"
elif [ -n "$reason" ]; then
  refuse "launch_seat_shared_clone_reason_without_override"
fi

launch_context_window=""
if [ "$harness" = omp ]; then
  [[ "$model" =~ ^[a-z0-9][a-z0-9-]*/[A-Za-z0-9][A-Za-z0-9._:-]*$ ]] || refuse "launch_seat_model_unpinned"
  [ "$model" != provider/model ] || refuse "launch_seat_model_unpinned"
  model_selection_check "$model" || exit 2
  case "$thinking" in off|minimal|low|medium|high|xhigh|max) ;; '') refuse "launch_seat_thinking_required" ;; *) refuse "launch_seat_thinking_invalid" ;; esac
  # OMP's reasoning knob is --thinking; --effort belongs to the Claude CLI only.
  [ -z "$effort" ] || refuse "launch_seat_effort_harness_invalid"
else
  # ROLL (and a ROLL's continuation) accepts plain ids or an exact `[1m]` suffix; CHART requires that suffix or a natively-1M id, while MERGE and SWEEP accept plain ids only.
  case "$seat_kind" in
    ROLL)
      [[ "$model" =~ ^claude-[a-z0-9][a-z0-9.-]*(\[1m\])?$ ]] ||
        refuse "launch_seat_model_unpinned"
      ;;
    CHART|RETRO|CLOSE|DIRECTOR)
      if [[ "$model" =~ ^claude-[a-z0-9][a-z0-9.-]*\[1m\]$ ]] ||
        { [[ "$model" =~ ^claude-[a-z0-9][a-z0-9.-]*$ ]] &&
          claude_model_has_1m_window "$model"; }; then
        :
      else
        refuse "launch_seat_model_unpinned"
      fi
      ;;
    *)
      [[ "$model" =~ ^claude-[a-z0-9][a-z0-9.-]*$ ]] ||
        refuse "launch_seat_model_unpinned"
      ;;
  esac
  [ -z "$thinking" ] || refuse "launch_seat_thinking_invalid"
  # --effort is the Claude CLI's reasoning level (the analogue of OMP's
  # --thinking); the accepted set is the CLI's own. Every Claude seat gets an
  # explicit value so machine-local settings cannot change the launch policy.
  case "$effort" in ''|low|medium|high|xhigh|max) ;; *) refuse "launch_seat_effort_invalid" ;; esac
  [ -n "$effort" ] || effort=medium
  [ -z "$hook" ] || refuse "launch_seat_hook_harness_invalid"
fi
if [ "$seat_kind" = DIRECTOR ] && [ "$mode" = unattended ]; then
  [ "$harness" = claude ] && unattended_director_model_allowed "$model" ||
    refuse "launch_seat_model_unpinned"
fi
# An unattended seat has nobody to answer a guard prompt. The Claude guard hook
# turns its ask into a denial when CLAUDE_SEAT_UNATTENDED=1 and appends the
# denial to $SEAT_SCRATCH/owed.log, which the supervising director reads. The
# flag is the only way in; an unattended DIRECTOR gets the same from its mode.
seat_unattended=$unattended
if [ "$seat_kind" = DIRECTOR ] && [ "$mode" = unattended ]; then
  seat_unattended=1
fi
if [ "$unattended" -eq 1 ]; then
  # The OMP guard hook does not read the variable: the flag would change nothing.
  [ "$harness" = claude ] || refuse "launch_seat_unattended_harness_invalid"
  [ "$seat_kind" != DIRECTOR ] || [ "$mode" != attended ] ||
    refuse "launch_seat_unattended_mode_invalid"
fi
if [ "$seat_unattended" -eq 1 ]; then
  # Denials are recorded in the seat's own watch scratch; without a watcher
  # there is none.
  { [ "$watch_required" -eq 1 ] && [ "$no_watch" -eq 0 ]; } ||
    refuse "launch_seat_unattended_watch_missing"
fi
if [ "$wrap_override_set" -eq 1 ]; then
  if [ "$harness" = claude ]; then
    launch_context_window=$(claude_context_window "$model")
  else
    launch_context_window=$(resolve_omp_context_window "$model") ||
      refuse "launch_seat_model_window_unknown"
  fi
  [ "$launch_context_window" -gt 60000 ] ||
    refuse "launch_seat_wrap_tokens_exceeds_window"
  max_wrap=$((launch_context_window - 60000))
  decimal_exceeds "$wrap_override" "$max_wrap" &&
    refuse "launch_seat_wrap_tokens_exceeds_window"
fi

if [ -n "$hook" ]; then
  case "$hook" in -*|*[[:space:]]*) refuse "launch_seat_hook_invalid" ;; esac
  case "$hook" in *\\*) refuse "launch_seat_hook_invalid" ;; esac
  for forbidden_char in ';' '|' '&' '$' '<' '>' '`' "'" '"' '(' ')' '{' '}' '*' '?' '[' ']'; do
    case "$hook" in *"$forbidden_char"*) refuse "launch_seat_hook_invalid" ;; esac
  done
  case "$hook" in
    \~) hook="$HOME" ;;
    \~/*) hook="$HOME/${hook:2}" ;;
  esac
  case "$hook" in /*) ;; *) refuse "launch_seat_hook_invalid" ;; esac
  [ -f "$hook" ] || refuse "launch_seat_hook_invalid"
fi

if [ "$sandbox" -eq 1 ] && [ "$harness" != claude ]; then
  refuse "launch_seat_sandbox_harness_invalid"
fi
# Check before creating a worktree or opening a workspace. The existing
# envelope resolves linked worktrees through their main checkout root.
if [ "$harness" = claude ] && { [ "$dry_run" -eq 0 ] || [ "$sandbox" -eq 1 ]; }; then
  trust_source="$cwd"
  [ -z "$worktree" ] || trust_source="${worktree%%:*}"
  trust_root=""
  trust_common=$(git -C "$trust_source" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || trust_common=""
  if [ -n "$trust_common" ]; then
    trust_common=$(resolve_abs "$trust_common")
    if [ "${trust_common##*/}" = .git ]; then
      trust_root="${trust_common%/*}"
    else
      trust_root=$(git -C "$trust_source" worktree list --porcelain 2>/dev/null |
        sed -n 's/^worktree //p' | head -1) || trust_root=""
      [ -z "$trust_root" ] || trust_root=$(resolve_abs "$trust_root")
      if [ "$trust_root" = "$trust_common" ]; then
        trust_root=$(git --git-dir="$trust_common" config --get core.worktree 2>/dev/null) || trust_root=""
        case "$trust_root" in
          ''|/*) ;;
          *) trust_root="$trust_common/$trust_root" ;;
        esac
      fi
    fi
  fi
  if ! repo_root_trusted "$trust_source" &&
    { repo_path_explicitly_denied "$trust_source" ||
      [ -z "$trust_root" ] || ! repo_root_trusted "$trust_root"; }; then
    printf 'Trust this folder before launching: %s\n' "$trust_source" >&2
    if [ -z "$worktree" ]; then
      printf 'use --worktree <repo-checkout>:<new-path>\n' >&2
    else
      printf 'trust the checkout instead\n' >&2
    fi
    refuse "launch_seat_trust_missing"
  fi
  if [ -n "$worktree" ]; then
    case "$worktree" in
      *:*)
        trust_destination="${worktree#*:}"
        if [ -n "$trust_destination" ] && repo_path_explicitly_denied "$trust_destination"; then
          printf 'Trust this folder before launching: %s\n' "$trust_destination" >&2
          printf 'use --worktree <repo-checkout>:<new-path>\n' >&2
          refuse "launch_seat_trust_missing"
        fi
        ;;
    esac
  fi
  if [ "$sandbox" -eq 1 ]; then
    sandbox_envelope_trust "$cwd" "$worktree"
  fi
fi

# Before the first thing this launch creates (the --worktree block below):
# a claim that cannot succeed now refuses with nothing created.
if [ "${#launch_row_ids[@]}" -gt 0 ] && [ "$dry_run" -eq 0 ]; then
  preflight_launch_rows
fi
watch_scratch="${scratch%/}/watch-$name"
cleanup_registry=$(resolve_abs "$watch_scratch/cleanup-items.tsv")
if [ -n "$worktree" ]; then
  case "$worktree" in *:*) repo=${worktree%%:*}; cwd=${worktree#*:} ;; *) refuse "launch_seat_worktree_invalid" ;; esac
  [ -d "$repo" ] || refuse "launch_seat_worktree_repo_missing"
  [ -n "$cwd" ] || refuse "launch_seat_worktree_invalid"
  branch=${cwd%/}; branch=${branch##*/}
  [ -n "$branch" ] || refuse "launch_seat_worktree_invalid"
  case "$cwd" in -*) refuse "launch_seat_argument_invalid" ;; esac
  case "$cwd" in /*) ;; *) refuse "launch_seat_worktree_relative" ;; esac
  repo_abs=$(resolve_abs "$repo")
  cwd_abs=$(resolve_abs "$cwd")
  case "$cwd_abs" in "$repo_abs"|"$repo_abs"/*) refuse "launch_seat_worktree_in_repo" ;; esac
  guard_scratch
  # The floor is checked before the worktree, its branch or its cleanup row
  # exists, on both volumes the seat will write: the scratch and the worktree.
  disk_floor_used=$(resolve_disk_floor) || exit $?
  check_disk_floor "$disk_floor_used" "$scratch"
  check_disk_floor "$disk_floor_used" "$cwd_abs"
  base_sha=$(git -C "$repo" rev-parse --verify --quiet origin/main) || refuse "launch_seat_origin_main_missing"
  printf 'BASE origin/main %s\n' "$base_sha"
  if [ -e "$cwd" ] || [ -L "$cwd" ]; then
    worktree_refusal=""
    existing_top=$(git -C "$cwd" rev-parse --show-toplevel 2>/dev/null) ||
      worktree_refusal="not a worktree: $cwd"
    if [ -z "$worktree_refusal" ]; then
      existing_top=$(resolve_abs "$existing_top")
      cwd_common=$(git_common_dir_abs "$cwd") ||
        worktree_refusal="not a worktree: $cwd"
    fi
    if [ -z "$worktree_refusal" ]; then
      repo_common=$(git_common_dir_abs "$repo") ||
        worktree_refusal="different repository: cannot resolve $repo"
    fi
    if [ -z "$worktree_refusal" ] &&
      { [ "$existing_top" != "$cwd_abs" ] || [ "$cwd_common" != "$repo_common" ]; }; then
      worktree_refusal="different repository: $cwd"
    fi
    if [ -z "$worktree_refusal" ]; then
      existing_status=$(git -C "$cwd" status --porcelain 2>/dev/null) ||
        worktree_refusal="not a worktree: $cwd"
    fi
    if [ -z "$worktree_refusal" ] && [ -n "$existing_status" ]; then
      worktree_refusal="dirty: $cwd"
    fi
    if [ -z "$worktree_refusal" ]; then
      existing_branch=$(git -C "$cwd" symbolic-ref --quiet --short HEAD 2>/dev/null) ||
        existing_branch="(detached)"
      if [ "$existing_branch" != "$branch" ]; then
        worktree_refusal="wrong branch: expected $branch, found $existing_branch"
      fi
    fi
    if [ -z "$worktree_refusal" ] &&
      ! git -C "$cwd" merge-base --is-ancestor HEAD origin/main 2>/dev/null; then
      worktree_refusal="not reachable from origin/main: $cwd"
    fi
    [ -z "$worktree_refusal" ] ||
      refuse "launch_seat_worktree_exists: $worktree_refusal"
    existing_sha=$(git -C "$cwd" rev-parse HEAD) ||
      refuse "launch_seat_worktree_exists: not a worktree: $cwd"
    printf 'ADOPTED existing worktree %s branch=%s sha=%s\n' \
      "$cwd" "$branch" "$existing_sha"
  elif [ "$dry_run" -eq 1 ]; then
    dry_print git -C "$repo" worktree add -b "$branch" "$cwd" origin/main
  else
    git -C "$repo" worktree add -b "$branch" "$cwd" origin/main
    if ! python3 -I "$SWEEP_HELPER" register --registry "$cleanup_registry" \
      --repo "$repo_abs" --path "$cwd_abs" --kind worktree --seat "$name" --row "$name" >/dev/null; then
      printf 'warning: cleanup item not registered: %s\n' "$cwd_abs" >&2
    fi
  fi
fi
[ "$dry_run" -eq 1 ] || [ -d "$cwd" ] || refuse "launch_seat_cwd_missing"
for field in "$kind" "$harness" "$model" "$thinking" "$effort" "$cwd" "$brief" "$name" "$hook" "$reason"; do
  safe_field "$field" || refuse "launch_seat_argument_invalid"
done

if shared_clone_toplevel=$(cwd_is_shared_sot_primary_clone "$cwd"); then
  if [ "$allow_shared_clone" -eq 1 ]; then
    shared_clone_reason="$reason"
  else
    refuse "launch_seat_shared_clone_refused: $cwd is the primary clone of SoT-bearing repo '$(basename "$shared_clone_toplevel")' — relaunch with --worktree $shared_clone_toplevel:<branch-dir>, or pass --allow-shared-clone --reason \"<why>\" to override"
  fi
fi

start=(omp --cwd "$cwd" --model "$model" --thinking "$thinking")
start_env=()
sandbox_session_id=""; sandbox_roots_toml=""
sandbox_slug_dir=""; sandbox_env_dir=""
if [ "$sandbox" -eq 1 ]; then
  sandbox_session_id=$(python3 -c 'import uuid; print(uuid.uuid4())')
  sandbox_envelope_roots "$cwd" "$sandbox_session_id" "$scratch"
  start_env=(${sandbox_env[@]+"${sandbox_env[@]}"})
  # The roots above are computed once; the prefix bytes are rendered from
  # them. The root check, the codex check and the pre-create stay below
  # (after the forbidden-flag refusal and the dry-run decision).
  sandbox_codex_prefix=()
  while IFS= read -r -d '' sandbox_prefix_arg; do
    sandbox_codex_prefix+=("$sandbox_prefix_arg")
  done < <(sandbox_envelope_render)
fi
if [ "$seat_unattended" -eq 1 ]; then
  # The watcher's own directory, absolute because the seat starts in its own
  # cwd. Under --sandbox it replaces the sandbox's SEAT_SCRATCH (the scratch
  # that contains it, so it stays writable), keeping every unattended seat's
  # denials in one place: <watch scratch>/owed.log.
  unattended_watch_scratch=$(resolve_abs "$(canonical_watch_scratch "$name")")
  unattended_env=()
  for start_env_entry in ${start_env[@]+"${start_env[@]}"}; do
    case "$start_env_entry" in
      CLAUDE_SEAT_UNATTENDED=*|SEAT_SCRATCH=*) ;;
      *) unattended_env+=("$start_env_entry") ;;
    esac
  done
  start_env=(CLAUDE_SEAT_UNATTENDED=1 "SEAT_SCRATCH=$unattended_watch_scratch"
    ${unattended_env[@]+"${unattended_env[@]}"})
fi
# A watched Claude seat is started with a session id this launch mints (or the
# sandbox id it already minted), so its watcher binds to that exact transcript
# (<project>/<uuid>.jsonl) and readiness accepts only the process that carries
# it. cmux's Claude wrapper keeps an explicit --session-id instead of injecting
# its own. A concurrent launch mints a different uuid4, so its seat can never
# satisfy this launch's binding. Unwatched launches keep the old readiness.
claude_launch_session=""; claude_session_binding=""
if [ "$harness" = claude ]; then
  claude_launch_session=$sandbox_session_id
  if [ "$dry_run" -eq 0 ] && [ "$watch_required" -eq 1 ] && [ "$no_watch" -eq 0 ]; then
    if [ -z "$claude_launch_session" ]; then
      claude_launch_session=$(python3 -c 'import uuid; print(uuid.uuid4())') ||
        refuse "launch_seat_watch_unarmed"
    fi
    claude_session_binding=$claude_launch_session
  fi
  build_claude_launch "$model" "$effort" "$name" "$claude_launch_session" "$sandbox_roots_toml"
elif [ -n "$hook" ]; then
  start+=(--hook "$hook")
fi
start_line=$(shell_line ${start_env[@]+"${start_env[@]}"} "${start[@]}")
expected_process=$(process_line "${start[@]}")
if [ "$harness" = claude ]; then
  pgrep_ready_args=( -f -- "$expected_process_ere" )
else
  expected_process_ere=$(ere_escape "$expected_process")
  pgrep_ready_args=( -f -x -- "$expected_process_ere" )
fi

case " $expected_process " in
  *' -p '*|*' --print '*|*' -r '*|*' --resume '*|*' --dangerously-skip-permissions '*|*' --approval-mode '*)
    refuse "launch_seat_forbidden_flag"
    ;;
esac
# A root that carries whitespace, a quote, a backslash or a comma cannot be
# rendered into the writable_roots array or matched by the readiness pattern.
if [ "$sandbox" -eq 1 ]; then
  sandbox_envelope_check_roots
fi
case "$seat_kind" in
  CHART) seat_card="skills/orchestrate/references/seat-cards/chart.md" ;;
  ROLL) seat_card="skills/orchestrate/references/seat-cards/roll.md" ;;
  RETRO|CLOSE|DIRECTOR) seat_card="skills/orchestrate/references/seat-cards/director.md" ;;
  MERGE|SWEEP) seat_card="skills/orchestrate/references/seat-cards/merge-sweep.md" ;;
  *) refuse "launch_seat_kind_invalid" ;;
esac
launch_binding=""
if [ "$dry_run" -eq 0 ] && [ "$watch_required" -eq 1 ] &&
  [ "$no_watch" -eq 0 ] && [ "$harness" = omp ]; then
  launch_binding=$(python3 -c 'import uuid; print(uuid.uuid4())') ||
    refuse "launch_seat_watch_unarmed"
fi
pointer="Read $brief in full before any other tool call — you are the $kind seat it describes. Seat card: $CHECKOUT/$seat_card"
if [ "$seat_kind" = DIRECTOR ] && [ "$mode" = unattended ]; then
  director_loop_minutes=$(director_loop_minutes_from_brief "$brief")
  pointer="/loop ${director_loop_minutes}m Read $brief in full before any other tool call — you are the DIRECTOR seat it describes. Seat card: $CHECKOUT/$seat_card Read $mandate in full before acting, then run the Tick protocol within that mandate."
fi
if [ "$kind" = continuation ] && [ "$seat_kind" = ROLL ] &&
  [[ "${brief##*/}" == handoff-*.txt ]] && [[ "${brief##*/}" != handoff-close-*.txt ]]; then
  # Carry the initial rules and the elections heading inline as one typed line.
  brief_section() {
    awk -v want="$1" '
      /^## / {
        if (want == "Open elections") keep = ($0 ~ /Open elections([[:space:]]|$)/)
        else keep = ($0 ~ "^## (§ ?)?" want "([^0-9]|$)")
        if (keep) found = 1
      }
      keep { print }
      END { exit(found ? 0 : 1) }
    ' "$brief" | tr '\n\t' '  ' | tr -s ' '
  }
  if brief_s0=$(brief_section 0) && brief_elections=$(brief_section 'Open elections'); then
    pointer="You are the $kind seat; your brief is $brief. Its § 0 and Open elections follow inline: [$brief_s0] [$brief_elections] Page every other section by heading (grep -n '^## ' then a bounded sed -n), never read the packet whole. Seat card: $CHECKOUT/$seat_card After packet final: $CHECKOUT/skills/orchestrate/references/seat-cards/roll-retire.md."
  fi
fi
if [ -n "$launch_binding" ]; then
  pointer="$pointer Launch binding: $launch_binding"
fi

if [ -z "$worktree" ]; then
  guard_scratch
  disk_floor_used=$(resolve_disk_floor) || exit $?
  check_disk_floor "$disk_floor_used" "$scratch"
fi
layout_scratch
snapshot_burn_directive
if [ "$sandbox" -eq 1 ]; then
  if [ "$dry_run" -eq 1 ]; then
    dry_print mkdir -p "$sandbox_slug_dir" "$sandbox_env_dir"
  else
    sandbox_envelope_precreate || exit $?
  fi
fi
cleanup_workspace_env=("CLEANUP_ITEMS_REGISTRY=$cleanup_registry" "CLEANUP_SEAT=$name")
if [ "$dry_run" -eq 0 ] && [ "$watch_required" -eq 1 ] && [ "$no_watch" -eq 0 ] &&
  { [ -e "$watch_scratch" ] || [ -L "$watch_scratch" ]; }; then
  watch_scratch_has_only_retry_files "$watch_scratch" ||
    refuse "launch_seat_watch_unarmed"
fi
if [ -f "$scratch/extract.tsv" ]; then
  extract_spec "$scratch/extract.tsv" "$scratch" 0
fi
if [ "$dry_run" -eq 1 ]; then
  dry_print "$SCRIPT_DIR/mcp-json-rail.sh" "$cwd"
  [ -z "$lint_cmd" ] || printf 'DRY-RUN %s\n' "$lint_cmd"
  if [ "$do_census" -eq 1 ]; then
    dry_print gh auth status
    dry_print git -C "$cwd" rev-parse HEAD
    dry_print git -C "$cwd" status --short
    dry_print gh pr list --repo '<owner/repo-if-present>' --state open --json number,title,isDraft,headRefName
    [ "$harness" != omp ] || dry_print omp usage
    dry_print date -u
  fi
else
  "$SCRIPT_DIR/mcp-json-rail.sh" "$cwd" >/dev/null 2>&1 || refuse "launch_seat_mcp_json_present"
  [ -z "$lint_cmd" ] || bash -c "$lint_cmd" || refuse "launch_seat_lint_failed"
  [ "$do_census" -eq 0 ] || run_census
fi

[ -z "$work_kind" ] || printf 'MODEL %s reason=%s\n' "$model" "$model_reason"
if [ "$seat_kind" = DIRECTOR ] && [ "$mode" = unattended ]; then
  printf 'LOOP %sm\n' "$director_loop_minutes"
fi
printf '%s\n' "$start_line"

cmux_build cmux_call_new_workspace "$cmux_bin" "$name" "$cwd" \
  "${cleanup_workspace_env[0]}" "${cleanup_workspace_env[1]}"
new_cmd=$(shell_line "${cmux_call[@]}")
if [ "$dry_run" -eq 1 ]; then
  dry_print "${cmux_call[@]}"
  send_line_pair workspace:DRY-RUN "$start_line" start
  dry_print "$pgrep_bin" "${pgrep_ready_args[@]}"
  send_line_pair workspace:DRY-RUN "$pointer" pointer
  if [ "$watch_required" -eq 1 ]; then
    if [ "$no_watch" -eq 1 ]; then
      printf 'DRY-RUN NO-WATCH EXPLICIT BYPASS label=%s watcher_scratch=%s\n' "$name" "$watch_scratch" >&2
    else
      quote_word model_quoted "$model"
      printf 'DRY-RUN AUTO-WATCH harness=%s model=%s label=%s scratch=%s' \
        "$harness" "$model_quoted" "$name" "$watch_scratch"
      [ -z "$wrap_override" ] || printf ' wrap=%s' "$wrap_override"
      [ "$design_seat" -eq 0 ] || printf ' design=1'
      printf '\n'
    fi
  fi
  if [ "${#launch_row_ids[@]}" -gt 0 ]; then
    printf 'DRY-RUN ROWS ids=%s\n' "$(IFS=,; printf '%s' "${launch_row_ids[*]}")"
  fi
  if [ "${#launch_item_ids[@]}" -gt 0 ]; then
    printf 'DRY-RUN ITEMS ids=%s\n' "$(IFS=,; printf '%s' "${launch_item_ids[*]}")"
  fi
  exit 0
fi

validate_lifecycle_ledgers
while IFS= read -r recorded_pid; do
  if [[ "$recorded_pid" =~ ^[0-9]+$ ]] &&
    { "${LAUNCH_SEAT_PS:-ps}" -p "$recorded_pid" >/dev/null 2>&1 ||
      kill -0 "$recorded_pid" 2>/dev/null; }; then
    refuse "launch_seat_name_reused"
  fi
done < <(awk -F '\t' -v label="$name" '$3 == label { print $8 }' "$(lifecycle_path)")
if effective_lifecycle_rows "$(lifecycle_path)" |
  awk -F '\t' -v label="$name" '$3 == label && ($2 == "launch" || $2 == "ack" || $2 == "watch") { found = 1 } END { exit !found }'; then
  refuse "launch_seat_name_reused"
fi
omp_session_baseline=""
if [ "$watch_required" -eq 1 ] && [ "$no_watch" -eq 0 ] && [ "$harness" = omp ]; then
  omp_session_baseline=$(list_omp_session_ids "$cwd") ||
    refuse "launch_seat_watch_unarmed"
fi

if [ ! -x "$cmux_bin" ] && ! command -v "$cmux_bin" >/dev/null 2>&1; then
  denied new-workspace "$new_cmd"
fi
watch_scratch_prelaid=0
# Lay out watcher files after preflight. A newly-created worktree's registry
# already exists; a failed launch may also leave that registry for a retry.
layout_watch_scratch "$watch_scratch"
watch_scratch_prelaid=1
# cmux can fail workspace creation transiently (errno 61). That one error, and
# only that one, earns a single retry after a short fixed wait; every attempt
# is recorded in the ledger, and a second failure refuses as before.
new_attempt=1
while :; do
  new_rc=0
  new_err_file=$(mktemp "$scratch/new-workspace-err.XXXXXX") ||
    refuse "launch_seat_scratch_unsafe"
  cmux_build cmux_call_new_workspace "$cmux_bin" "$name" "$cwd" \
    "${cleanup_workspace_env[0]}" "${cleanup_workspace_env[1]}"
  new_out=$("${cmux_call[@]}" 2>"$new_err_file") || new_rc=$?
  new_err=$(cat "$new_err_file")
  rm -f "$new_err_file"
  [ -z "$new_err" ] || printf '%s\n' "$new_err" >&2
  [ "$new_rc" -ne 0 ] || break
  failed_ws=$(printf '%s\n' "$new_out" | sed -nE 's/.*(workspace:[0-9]+).*/\1/p' | head -1)
  ledger "${failed_ws:--}" - new_workspace_failed
  cleanup_failed=0
  if [ -n "$failed_ws" ]; then
    cmux_build cmux_call_close_workspace "$cmux_bin" "$failed_ws"
    "${cmux_call[@]}" || {
      cleanup_failed=1
      printf 'LAUNCH-REFUSED workspace-leftover workspace=%s\n' "$failed_ws" >&2
    }
  fi
  if [ "$new_attempt" -eq 1 ] && [ "$cleanup_failed" -eq 0 ] &&
    printf '%s\n%s\n' "$new_out" "$new_err" | grep -Eiq 'errno[ =:]*61([^0-9]|$)'; then
    new_attempt=2
    sleep 1
    continue
  fi
  [ -n "$failed_ws" ] ||
    printf 'LAUNCH-REFUSED workspace-leftover workspace=%s\n' "$name" >&2
  printf 'launch_seat_new_workspace_failed\n' >&2
  cleanup_watch_scratch_if_unowned "$watch_scratch" || true
  denied new-workspace "$new_cmd"
done
ws="$name"
launch_workspace_pending=1
launch_exit_recorded=0
trap launch_exit_guard EXIT
parsed_ws=$(printf '%s\n' "$new_out" | sed -nE 's/.*(workspace:[0-9]+).*/\1/p' | head -1)
[ -z "$parsed_ws" ] || ws="$parsed_ws"
[ -n "$parsed_ws" ] || refuse "launch_seat_workspace_unparsed"

prior_pids=""
if [ "$harness" = claude ]; then
  prior_pids=$("$pgrep_bin" "${pgrep_ready_args[@]}" 2>/dev/null || true)
fi
cmux_build cmux_call_send_text "$cmux_bin" workspace "$ws" "$pointer"
send_pointer=$(shell_line "${cmux_call[@]}")
cmux_build cmux_call_send_key "$cmux_bin" workspace "$ws" enter
enter_pointer=$(shell_line "${cmux_call[@]}")
send_line_pair "$ws" "$start_line" start "$send_pointer" "$enter_pointer"

pid=""; elapsed=0
while [ "$elapsed" -le "$ready_timeout" ]; do
  candidates=$("$pgrep_bin" "${pgrep_ready_args[@]}" 2>/dev/null || true)
  pid=""
  if [ -n "$candidates" ]; then
    # macOS pgrep already excludes the caller and its ancestors; Linux pgrep
    # does not, so select_launch_pid skips $$ as well as the prior pids.
    select_rc=0
    pid=$(select_launch_pid "$claude_session_binding" "$candidates") || select_rc=$?
    if [ "$select_rc" -eq 3 ]; then
      ledger "$ws" - session_ambiguous
      printf 'SESSION-AMBIGUOUS workspace=%s candidates=%s%s\n' "$ws" \
        "$(printf '%s' "$candidates" | tr '\n' ',' | sed 's/,$//')" \
        "${pid:+ unresolved=$pid}" >&2
      refuse "launch_seat_session_ambiguous"
    fi
    [ "$select_rc" -eq 0 ] || pid=""
  fi
  [ -z "$pid" ] || break
  [ "$elapsed" -lt "$ready_timeout" ] || break
  sleep 2
  elapsed=$((elapsed + 2))
done

if [ -z "$pid" ]; then
  ledger "$ws" - not_ready
  refuse "launch_seat_not_ready"
fi

# The seat process exists from here on, so its launch is recorded now, before
# the pointer send and the kickoff confirmation: exactly one `launched` ledger
# row and one lifecycle `launch` row, each written once. A later step that
# fails ends in launch_exit_guard, which adds only a terminal ledger status: a
# dead seat ends launch_refused, which hides this launch row
# (effective_lifecycle_rows); a live one ends watch_unarmed_unverified,
# watch_unarmed_seat_live or pointer_unsent, and the row stays effective, so
# continuation and retire resolve the seat. No claim is taken here: ROWS claims wait for
# claim_launch_rows, after the watcher is armed.
ledger "$ws" "$pid" launched
launch_launched_ts=$ledger_last_ts
# Record cmux's UUID for the new workspace beside its short ref: retire closes
# by this UUID only. The one listing line must hold both the ref and the name
# this launch gave the workspace. Anything else records "-" (that seat is then
# closed by hand) and never stops the launch.
launch_workspace_uuid=-
cmux_build cmux_call_workspace_list_with_ids "$cmux_bin"
if launch_uuid_listing=$("${cmux_call[@]}" 2>/dev/null) &&
  launch_uuid_found=$(cmux_listing_uuid "$launch_uuid_listing" "$ws" "$name"); then
  launch_workspace_uuid=$launch_uuid_found
fi
lifecycle_append launch "$name" "$harness" "$cwd" "$ws" - "$pid" workspace - "$launch_workspace_uuid" - "$disk_floor_used"
record_successor_scratch_pointer

pointer_unsent=0
pointer_target_resolved=0
launch_cmux_target=""
deliver_launch_pointer || pointer_unsent=1
if [ "$pointer_unsent" -eq 1 ]; then
  # A dead seat keeps the path it always had: DENIED, then launch_exit_guard
  # records launch_refused and closes the workspace.
  if ! "${LAUNCH_SEAT_PS:-ps}" -p "$pid" >/dev/null 2>&1; then
    [ "$pointer_failed_step" = enter-pointer ] ||
      denied send-pointer "$send_pointer" "$enter_pointer"
    denied enter-pointer "$enter_pointer"
  fi
  # A live seat: from here on every cmux action targets the recorded UUID
  # (launch_action_target), and the watcher arms only when that UUID still
  # names this launch's workspace.
  launch_cmux_target=$launch_workspace_uuid
  pointer_uuid_resolves && pointer_target_resolved=1
  report_pointer_unsent
fi
if [ "$pointer_unsent" -eq 0 ] && [ "$watch_required" -eq 1 ] && [ "$no_watch" -eq 0 ]; then
  confirm_kickoff_submission || refuse "launch_seat_kickoff_unsubmitted"
fi

# A sandboxed seat with no pointer may never write its transcript; the watcher
# arm below stands for this check, and a dead seat is still refused there.
if [ "$pointer_unsent" -eq 0 ] && [ "$sandbox" -eq 1 ]; then
  sandbox_transcript="$sandbox_slug_dir/$sandbox_session_id.jsonl"
  if ! transcript_grew_within "$sandbox_transcript" "$transcript_timeout"; then
    ledger "$ws" "$pid" transcript_missing
    lifecycle_append watch-unarmed "$name" "$harness" "$cwd" "$ws" - "$pid" "$watch_scratch" - - - -
    notify_transcript_missing || true
    resolve_refused_workspace
    refuse "launch_seat_transcript_missing"
  fi
fi

session_id=""; watcher_pid=""
if [ "$watch_required" -eq 1 ] && [ "$no_watch" -eq 0 ]; then
  [ "$watch_scratch_prelaid" -eq 1 ] || layout_watch_scratch "$watch_scratch"
  elapsed=0
  while [ "$elapsed" -le "$ready_timeout" ]; do
    if [ "$harness" = claude ]; then
      session_id=$(discover_claude_session_id "$pid" || true)
      # The process must still name exactly the session this launch minted.
      [ "$session_id" = "$claude_session_binding" ] || session_id=""
    else
      discover_rc=0
      session_id=$(discover_omp_session_id "$cwd" "$omp_session_baseline" "$pointer") ||
        discover_rc=$?
      if [ "$discover_rc" -eq 3 ]; then
        session_id=""
        refuse_watch_unarmed - launch_seat_session_ambiguous
      fi
      [ "$discover_rc" -eq 0 ] || session_id=""
    fi
    [ -z "$session_id" ] || break
    [ "$elapsed" -lt "$ready_timeout" ] || break
    sleep 1
    elapsed=$((elapsed + 1))
  done
  if [ -z "$session_id" ]; then
    refuse_watch_unarmed "$pid"
  fi
  record_transcript_baseline
  # After pointer_unsent the watcher targets the recorded UUID, never the
  # short ref; an unrecorded, unresolved or moved UUID arms nothing.
  watch_target=$ws
  if [ "$pointer_unsent" -eq 1 ]; then
    [ "$pointer_target_resolved" -eq 1 ] || refuse_watch_unarmed -
    watch_target=$(launch_action_target)
  fi

  watch_pid_file="$watch_scratch/watcher.pid"
  watch_ready="$watch_scratch/watcher.ready"
  watch_output="$watch_scratch/watcher.out"
  watch_args=(
    --harness "$harness" --model "$model" --label "$name" --kind "$seat_kind"
    --scratch "$watch_scratch" --lifecycle-scratch "$scratch" --cwd "$cwd"
    --session-id "$session_id" --ready-file "$watch_ready"
    --cmux "$cmux_bin" --workspace "$watch_target"
  )
  [ -z "$wrap_override" ] || watch_args+=(--wrap-tokens "$wrap_override")
  [ "$design_seat" -eq 0 ] || watch_args+=(--design)
  detach_watcher "$watch_pid_file" "$watch_output" "$SCRIPT_DIR/launch-seat.sh" watch \
    "${watch_args[@]}" ||
    {
      refuse_watch_unarmed -
    }
  elapsed=0
  # The parent covers both bounded startup phases before declaring the
  # detached watcher unarmed.
  birth_grace_seconds=$(resolve_birth_grace_seconds) ||
    refuse "launch_seat_birth_grace_seconds_invalid"
  transcript_wait_seconds=$(resolve_transcript_wait_seconds) ||
    refuse "launch_seat_transcript_wait_seconds_invalid"
  arm_timeout=$((ready_timeout + 5))
  birth_arm_timeout=$((transcript_wait_seconds + birth_grace_seconds))
  [ "$arm_timeout" -ge "$birth_arm_timeout" ] || arm_timeout=$birth_arm_timeout
  while [ "$elapsed" -le "$arm_timeout" ] && [ ! -s "$watch_ready" ]; do
    sleep 1
    elapsed=$((elapsed + 1))
  done
  ready_device=""; ready_inode=""; detached_pid=""
  if [ -f "$watch_pid_file" ] && [ ! -L "$watch_pid_file" ]; then
    read -r detached_pid <"$watch_pid_file" || detached_pid=""
  fi
  # watch_pid_inode is the pid-file's OWN inode, recorded by detach_watcher
  # at write time (scripts/launch-seat.sh:watcher_pid_file_inode) — never
  # ready_inode above, which is the transcript inode the watcher itself
  # reports and is unrelated to this pid-file's identity.
  watch_pid_inode=$(watcher_pid_file_inode "$watch_pid_file")
  if [ -s "$watch_ready" ]; then
    IFS=$'\t' read -r watcher_pid ready_session ready_scratch ready_device ready_inode <"$watch_ready"
  fi
  if [ -z "$watcher_pid" ] || [ "$watcher_pid" != "$detached_pid" ] ||
    [ "$ready_session" != "$session_id" ] ||
    [ "$ready_scratch" != "$watch_scratch" ] ||
    ! watcher_process_matches "$watcher_pid" "$watch_pid_file" "$watch_pid_inode"; then
    # H2: (1) above closes the common case — the parent no longer gives up
    # while a healthy child is still inside its own grace. This is the
    # residual case: the parent refused anyway (a mismatch, or overhead
    # beyond the modeled retry budget) while its detached child may still be
    # alive. Terminate ONLY the pid this launch itself recorded in
    # watcher.pid, and only once watcher_process_matches confirms it is
    # still that exact watcher — never a fuzzy match, never a signal to a
    # pid we did not record, never a cmux surface.
    if watcher_process_matches "$detached_pid" "$watch_pid_file" "$watch_pid_inode"; then
      kill "$detached_pid" 2>/dev/null || true
    fi
    # A just-terminated watcher may not have exited yet. Close only the exact
    # workspace id returned by this launch; the refusal records that workspace
    # before leaving any unresolved cleanup for the operator.
    refuse_watch_unarmed "${watcher_pid:--}"
  fi
  watch_pointer="Watcher scratch: $watch_scratch. Poll WRAP, STOP, done.txt, and ask-*.md there. Lane-scratch asks at $scratch or one direct non-watch-* subdirectory are also surfaced; reply beside each ask."
  # A design seat gets no growth warning, so it is asked to wait for none.
  if [ "$harness" = claude ] && [ "$design_seat" -eq 0 ]; then
    watch_pointer="$watch_pointer To be woken by a context-growth warning, wait for one in the background. Stop this wait before your packet final. Run this now, and again after each warning it prints: $(shell_line python3 "$watch_scratch/wait-reply.py" "$watch_scratch" --growth-warn "${scratch%/}/handoff-$name.txt")"
  fi
  if [ "$pointer_unsent" -eq 1 ]; then
    # Nothing more is typed into the pane: the operator delivers this line.
    printf 'WATCH-POINTER: %s\n' "$watch_pointer" >&2
  else
    send_line_pair "$ws" "$watch_pointer" pointer
  fi
  lifecycle_append watch "$name" "$harness" "$cwd" - "$session_id" \
    "$watcher_pid" "$watch_scratch" - - "$ready_device" "$ready_inode"
fi
if [ "$pointer_unsent" -eq 1 ]; then
  # Incomplete: no claim is taken, LAUNCHED is not printed and workspace.txt
  # is not written.
  launch_incomplete_printed=1
  echo 'launch_seat_launch_incomplete' >&2
  exit 3
fi
printf '%s\n' "$ws" >"$scratch/workspace.txt"
if [ "$watch_required" -eq 1 ] && [ "$no_watch" -eq 0 ] && [ "${#launch_row_ids[@]}" -gt 0 ]; then
  claim_launch_rows
fi
if [ "$kind" = continuation ] && [ "${#launch_item_ids[@]}" -gt 0 ]; then
  continue_launch_items
fi
if [ "$harness" = claude ]; then
  receipt_reasoning="effort=$effort"
else
  receipt_reasoning="thinking=${thinking:--}"
fi
if [ "$watch_required" -eq 1 ] && [ "$no_watch" -eq 1 ]; then
  lifecycle_append watch-bypass "$name" "$harness" "$cwd" "$ws" - "$pid" "$watch_scratch" - - - -
  printf 'NO-WATCH EXPLICIT BYPASS label=%s watcher_scratch=%s\n' "$name" "$watch_scratch" >&2
  printf 'LAUNCHED %s pid=%s scratch=%s model=%s %s\n' \
    "$ws" "$pid" "$scratch" "$model" "$receipt_reasoning"
elif [ "$watch_required" -eq 1 ]; then
  printf 'LAUNCHED %s pid=%s scratch=%s watcher_pid=%s watcher_scratch=%s model=%s %s\n' \
    "$ws" "$pid" "$scratch" "$watcher_pid" "$watch_scratch" "$model" "$receipt_reasoning"
else
  printf 'LAUNCHED %s pid=%s scratch=%s model=%s %s\n' \
    "$ws" "$pid" "$scratch" "$model" "$receipt_reasoning"
fi
launch_workspace_pending=0
trap - EXIT
for launch_row_id in ${launch_row_claimed[@]+"${launch_row_claimed[@]}"}; do
  printf 'ITEM %s claimed seat=%s session=%s\n' "$launch_row_id" "$name" "$ready_session"
done
for launch_row_finding in ${launch_row_findings[@]+"${launch_row_findings[@]}"}; do
  printf '%s\n' "$launch_row_finding" >&2
done
