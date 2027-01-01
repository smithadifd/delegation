#!/usr/bin/env bash
# launch-rows-cases.sh — launcher-level cases for a fresh launch's ROWS claims.
#
# Run by test-launch-seat.sh; runnable alone, optionally with case names
# (`bash launch-rows-cases.sh t2 t9ii`). Every case drives scripts/launch-seat.sh
# with a fake cmux, pgrep and ps, a scratch HOME and its own scratch ledger
# (LEDGER_DB under this run's temp root); no real seat is launched. The seat
# process is a dummy this suite starts, so no signal can reach a process the
# suite did not start. row-item.sh is reached through a logging stub that execs
# the real helper unless a case scripts another reply.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
LAUNCH="$ROOT/scripts/launch-seat.sh"
LEDGER_CLI="$ROOT/scripts/ledger"
ROW_ITEM="$ROOT/scripts/row-item.sh"
export LAUNCH ROW_ITEM

unset LEDGER_DB LEDGER_HARNESS LEDGER_AGENT ROW_ITEM_TEST_HOOK LAUNCH_SEAT_ROW_ITEM \
  LAUNCH_SEAT_ROW_ITEM_TIMEOUT CLAUDE_TRANSCRIPT_PATH CLAUDE_SESSION_ID LAUNCH_SEAT_DETACH_WATCHER

TMP="$(mktemp -d "${TMPDIR:-/tmp}/launch-rows-cases-XXXXXX")"
TMP="$(cd "$TMP" && pwd -P)"
# Every case's launch, whatever HOME it sets, reads one pinned scratch adapter.
# No OMP sessions folder is made: an OMP launch must arm without one.
XDG_CONFIG_HOME="$TMP/xdg"
export XDG_CONFIG_HOME
python3 "$ROOT/scripts/lanes/tests/usage_engine_setup.py" baseline "$XDG_CONFIG_HOME" || {
  printf 'FAIL: cannot install the example pool baseline\n'
  exit 1
}
python3 "$ROOT/scripts/lanes/tests/usage_engine_setup.py" "$TMP/engine" "$XDG_CONFIG_HOME" || {
  printf 'FAIL: cannot declare the scratch engine\n'
  exit 1
}
DUMMIES="$TMP/dummy-pids.txt"
: >"$DUMMIES"
FAILURES=0
SELECTED=" $* "

cleanup() {
  local pid
  while IFS= read -r pid; do
    [ -n "$pid" ] && kill -KILL "$pid" 2>/dev/null
  done <"$DUMMIES"
  # Watchers this suite's launches detached: only a recorded pid whose command
  # line still names this run's temp root.
  while IFS= read -r pid; do
    case "$pid" in ''|*[!0-9]*) continue ;; esac
    case "$(ps -ww -p "$pid" -o command= 2>/dev/null)" in
      *"$TMP"*) kill -TERM "$pid" 2>/dev/null ;;
    esac
  done < <(find "$TMP" -name watcher.pid -type f -exec cat {} + 2>/dev/null)
  sleep 0.3
  rm -r -- "$TMP" 2>/dev/null || true
}
trap cleanup EXIT

pass() { printf 'PASS: %s\n' "$1"; }
fail() { printf 'FAIL: %s\n' "$1"; FAILURES=$((FAILURES + 1)); }
assert_eq() { if [ "$1" = "$2" ]; then pass "$3"; else fail "$3 (wanted [$1], got [$2])"; fi; }
assert_has() { case "$1" in *"$2"*) pass "$3" ;; *) fail "$3 (missing [$2])" ;; esac; }
assert_not_has() { case "$1" in *"$2"*) fail "$3 (unexpected [$2])" ;; *) pass "$3" ;; esac; }
want() { [ "$SELECTED" = "  " ] || case "$SELECTED" in *" $1 "*) return 0 ;; *) return 1 ;; esac; }

# --- fakes ---------------------------------------------------------------------

CWD_DIR="$TMP/cwd"; mkdir -p "$CWD_DIR"
CWD_SLUG=$(printf '%s' "$CWD_DIR" | tr '/' '-')
FAKE_CMUX="$TMP/cmux"; FAKE_PGREP="$TMP/pgrep"; FAKE_PS="$TMP/ps"; FAKE_DF="$TMP/df"
STUB="$TMP/row-item-stub"; VIEW="$TMP/view.py"
MODEL=claude-opus-5-5
FOREIGN_SID=99999999-8888-4777-8666-555555555555
WS_UUID=00000000-0000-4000-8000-000000000042
# Another launch's holder label (<name>@<session>) for the race cases.
OTHER_HOLDER=rows-other@11111111-2222-4333-8444-555555555555
OMP_MODEL=openai-codex/gpt-5.6-sol
OMP_CATALOG="$ROOT/tests/fixtures/spawn_ledger/omp_models_extended.json"
export LAUNCH_SEAT_DF="$FAKE_DF" FOREIGN_SID MODEL
# A workspace UUID that is not this launch's: the workspace a concurrent retire
# hands this launch's short ref to.
OTHER_WS_UUID=00000000-0000-4000-8000-000000000099

# The fake cmux logs every call. Pointer mode models the launch pointer's
# faults (LAUNCH-SEAT-POINTER-UNSENT1); a pointer send is a send whose text
# starts "Read ":
#   CMUX_POINTER_SEND   the first pointer send: closed (exit 1, "Socket closed
#     before reply", nothing typed); typed-closed (the text is typed into the
#     input line, then closed); closed-die (the seat is killed, then closed);
#     other (exit 1 with another error). Any later pointer send is acknowledged.
#   CMUX_POINTER_ENTER  the first Enter after an acknowledged pointer send:
#     closed ("Socket closed before reply") or other (another error), exit 1.
#   CMUX_LISTING_AFTER_FAULT  the UUID listing once a pointer fault happened:
#     moved (the UUID on workspace:43), gone (no line holds the UUID), or
#     reassigned (the first listing after the fault is unchanged; from the
#     next one a concurrent retire has handed workspace:42 to another
#     workspace and this launch's UUID is on workspace:43), or die (the
#     listing is unchanged, and the seat is killed as it is read).
#   CMUX_UUID_UNRECORDED=1  the listing shows no UUID at all, so the launch
#     records none.
cat >"$FAKE_CMUX" <<'FAKE'
#!/usr/bin/env bash
printf '%s' "$#" >>"$CMUX_LOG"
printf '\t%s' "$@" >>"$CMUX_LOG"
printf '\n' >>"$CMUX_LOG"
count=$(wc -l <"$CMUX_LOG" | tr -d ' ')
if [ "${CMUX_FAIL_CALL:-0}" -eq "$count" ]; then exit 1; fi
case "${1-}" in
  new-workspace) printf 'workspace:42\n' ;;
  send)
    sent=${!#}
    printf '%s' "$sent" >"$CMUX_LOG.input"
    rm -f "$CMUX_LOG.after-pointer"
    case "$sent" in
      Read\ *)
        if [ -n "${CMUX_POINTER_SEND:-}" ] && [ ! -e "$CMUX_LOG.pointer-sent" ]; then
          : >"$CMUX_LOG.pointer-sent"
          case "$CMUX_POINTER_SEND" in
            closed | typed-closed | closed-die | other) : >"$CMUX_LOG.fault" ;;
          esac
          case "$CMUX_POINTER_SEND" in
            closed) printf 'Error: Socket closed before reply\n' >&2; exit 1 ;;
            typed-closed)
              printf '%s' "$sent" >"$CMUX_LOG.typed"
              printf 'Error: Socket closed before reply\n' >&2; exit 1 ;;
            closed-die)
              seat_pid=$(cat "$ROWS_SEAT_PID_FILE")
              kill -KILL "$seat_pid" 2>/dev/null
              gone_wait=0
              while kill -0 "$seat_pid" 2>/dev/null && [ "$gone_wait" -lt 50 ]; do
                sleep 0.1
                gone_wait=$((gone_wait + 1))
              done
              printf 'Error: Socket closed before reply\n' >&2; exit 1 ;;
            other) printf 'Error: unexpected reply from the cmux socket\n' >&2; exit 1 ;;
          esac
        fi
        : >"$CMUX_LOG.after-pointer"
        ;;
    esac
    if [ -n "${CMUX_FAIL_SEND_PREFIX:-}" ]; then
      case "$sent" in "$CMUX_FAIL_SEND_PREFIX"*) exit 1 ;; esac
    fi
    case "$sent" in
      *--session-id\ *)
        seat_sid=$(printf '%s\n' "$sent" | sed -n 's/.*--session-id \([0-9a-f-]*\).*/\1/p')
        printf '%s\n' "$seat_sid" >"$CLAUDE_SEAT_SESSION_FILE"
        fixture="$HOME/.claude/projects/$CWD_SLUG/fixture.jsonl"
        if [ -f "$fixture" ] && [ ! -e "${fixture%/*}/$seat_sid.jsonl" ]; then
          ln "$fixture" "${fixture%/*}/$seat_sid.jsonl"
        fi
        ;;
      Read\ *)
        # An OMP seat: its session file, carrying the pointer, under HOME.
        if [ -n "${OMP_SESSION_FILE:-}" ] && [ ! -e "$OMP_SESSION_FILE" ]; then
          mkdir -p "${OMP_SESSION_FILE%/*}"
          python3 -c '
import json, sys
target, session_id, cwd, marker = sys.argv[1:]
events = [
    {"type": "session", "version": 3, "id": session_id,
     "timestamp": "2026-09-24T12:00:00Z", "cwd": cwd, "title": "fixture"},
    {"type": "message", "id": "u1", "timestamp": "2026-09-24T12:00:01Z",
     "message": {"role": "user", "content": marker}},
    {"type": "message", "id": "a1", "timestamp": "2026-09-24T12:00:02Z",
     "message": {"role": "assistant", "content": [],
                 "contextSnapshot": {"promptTokens": 1000},
                 "usage": {"input": 1000, "output": 1, "cacheRead": 0,
                           "cacheWrite": 0, "totalTokens": 1001}}},
]
with open(target, "w", encoding="utf-8") as handle:
    handle.write("".join(json.dumps(event) + "\n" for event in events))
' "$OMP_SESSION_FILE" "$OMP_SESSION_ID" "$OMP_CWD" "$sent"
        fi
        ;;
    esac
    ;;
  send-key)
    if [ -e "$CMUX_LOG.after-pointer" ] && [ -n "${CMUX_POINTER_ENTER:-}" ] &&
      [ ! -e "$CMUX_LOG.pointer-entered" ]; then
      : >"$CMUX_LOG.pointer-entered"
      : >"$CMUX_LOG.fault"
      rm -f "$CMUX_LOG.after-pointer"
      case "$CMUX_POINTER_ENTER" in
        closed) printf 'Error: Socket closed before reply\n' >&2; exit 1 ;;
        *) printf 'Error: unexpected reply to the key press\n' >&2; exit 1 ;;
      esac
    fi
    rm -f "$CMUX_LOG.after-pointer"
    ;;
  read-screen)
    if [ "${CMUX_KEEP_INPUT:-0}" = 1 ] && [ -f "$CMUX_LOG.input" ]; then
      printf '❯ %s\n' "$(cat "$CMUX_LOG.input")"
    else
      printf 'Working on the requested change\n'
    fi
    ;;
  list-pane-surfaces) printf 'surface:42\n' ;;
  close-workspace)
    if [ "${CMUX_CLOSE_CONFIRM:-0}" = 1 ]; then
      case " $* " in
        *" --force "*) ;;
        *) printf 'Error: confirmation_required: the workspace has a running process\n'; exit 1 ;;
      esac
    fi
    ;;
  --id-format)
    if [ "${3-}" = workspace ] && [ "${4-}" = list ]; then
      listing_after=${CMUX_LISTING_AFTER_FAULT:-}
      [ -e "$CMUX_LOG.fault" ] || listing_after=""
      if [ "$listing_after" = reassigned ]; then
        if [ -e "$CMUX_LOG.listed-after-fault" ]; then
          listing_after=moved
          printf 'workspace:42 %s replacement-seat\n' 00000000-0000-4000-8000-000000000099
        else
          listing_after=""
        fi
        : >"$CMUX_LOG.listed-after-fault"
      fi
      if [ "$listing_after" = die ]; then
        seat_pid=$(cat "$ROWS_SEAT_PID_FILE")
        kill -KILL "$seat_pid" 2>/dev/null
        gone_wait=0
        while kill -0 "$seat_pid" 2>/dev/null && [ "$gone_wait" -lt 50 ]; do
          sleep 0.1
          gone_wait=$((gone_wait + 1))
        done
      fi
      if [ "${CMUX_UUID_UNRECORDED:-0}" = 1 ]; then
        printf 'workspace:42 %s\n' "${CMUX_WS_NAME:-}"
      elif [ "$listing_after" = moved ]; then
        printf 'workspace:43 %s %s\n' "$CMUX_WS_UUID" "${CMUX_WS_NAME:-}"
      elif [ "$listing_after" = gone ]; then
        printf 'workspace:42 %s %s\n' 00000000-0000-4000-8000-000000000098 "${CMUX_WS_NAME:-}"
      else
        printf 'workspace:42 %s %s\n' "$CMUX_WS_UUID" "${CMUX_WS_NAME:-}"
      fi
    fi
    ;;
esac
exit 0
FAKE

cat >"$FAKE_PGREP" <<'FAKE'
#!/usr/bin/env bash
count=0
[ ! -s "$PGREP_STATE" ] || count=$(cat "$PGREP_STATE")
count=$((count + 1))
printf '%s\n' "$count" >"$PGREP_STATE"
[ "$count" -ge "${PGREP_READY_ON:-2}" ] || exit 1
[ -z "${PGREP_EXTRA:-}" ] || printf '%s\n' "$PGREP_EXTRA"
cat "$ROWS_SEAT_PID_FILE"
FAKE

# The seat pid answers with this launch's session id and a start 60 s before
# the launch's `launched` row, or (by mode) a foreign id or a start 10 minutes
# before it, outside the 120 s window; `match-once` answers the
# launch's id once more and then a foreign one. Liveness is kill -0, except
# under `stuck`, where `ps -p <seat>` keeps answering present after the dummy
# is gone (a pid that never leaves within the stop's bounds). Any other pid is
# the detached watcher (its command line), or real ps. The process-table read
# (`-A -o pid=,ppid=,pgid=`) is real ps, except under `tree-fail`, where every
# such read fails, under `group-fail`, where the first one (the pre-signal
# snapshot) is real and every later one (the group read after the stop) fails,
# and under `table-malformed`, where every such read exits 0 with the real
# table plus one line whose pgid is not a number; under `child-unknown` a read
# of the wrapper dummy's child pid (seat-child.pid beside seat.pid) fails with
# output, an unknown state.
cat >"$FAKE_PS" <<'FAKE'
#!/usr/bin/env bash
seat=$(cat "$ROWS_SEAT_PID_FILE" 2>/dev/null || printf 0)
mode=$(cat "$ROWS_PS_MODE_FILE" 2>/dev/null || printf match)
child=$(cat "${ROWS_SEAT_PID_FILE%/*}/seat-child.pid" 2>/dev/null || printf 0)
if [ "$#" -eq 3 ] && [ "$1" = -A ] && [ "$2" = -o ] && [ "$3" = pid=,ppid=,pgid= ]; then
  [ "$mode" != tree-fail ] || exit 1
  if [ "$mode" = group-fail ]; then
    [ ! -e "$ROWS_PS_MODE_FILE.table-read" ] || exit 1
    : >"$ROWS_PS_MODE_FILE.table-read"
  fi
  /bin/ps -A -o pid=,ppid=,pgid= || exit $?
  [ "$mode" != table-malformed ] || printf '%s\n' '99999999 1 x'
  exit 0
fi
if [ "$mode" = child-unknown ] && [ "${1-}" = -p ] && [ "${2-}" = "$child" ]; then
  printf 'ps: injected read failure\n' >&2
  exit 2
fi
if [ "$#" -eq 5 ] && [ "$1" = -ww ] && [ "$2" = -p ] && [ "$4" = -o ] && [ "$5" = command= ]; then
  if [ "$3" = "$seat" ]; then
    kill -0 "$seat" 2>/dev/null || exit 1
    sid=$(cat "$CLAUDE_SEAT_SESSION_FILE" 2>/dev/null)
    case "$mode" in
      foreign) sid=$FOREIGN_SID ;;
      match-once) printf 'foreign\n' >"$ROWS_PS_MODE_FILE" ;;
    esac
    if [ -n "${ROWS_SEAT_ARGV:-}" ]; then
      printf '%s\n' "$ROWS_SEAT_ARGV"
      exit 0
    fi
    printf 'claude --session-id %s --model %s\n' "$sid" "$MODEL"
    exit 0
  fi
  [ "$3" != 4343 ] || exit 0
  case "$(/bin/ps -ww -p "$3" -o command= 2>/dev/null)" in
    *launch-seat.sh\ watch\ *) printf '%s watch --fixture\n' "$LAUNCH"; exit 0 ;;
  esac
  exit 1
fi
if [ "$#" -eq 4 ] && [ "$1" = -p ] && [ "$3" = -o ] && [ "$4" = lstart= ]; then
  [ "$2" = "$seat" ] && kill -0 "$seat" 2>/dev/null || exit 1
  # Relative to this launch's own `launched` row, whatever clock wrote it.
  launched=$(awk -F '\t' '$10 == "launched" { t = $1 } END { print t }' "$ROWS_LAUNCH_LEDGER" 2>/dev/null)
  [ -n "$launched" ] || exit 1
  offset=60
  [ "$mode" != old ] || offset=600
  LC_ALL=C python3 -c 'import datetime, sys, time; at = datetime.datetime.fromisoformat(sys.argv[1].replace("Z", "+00:00")).timestamp(); print(time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(at - int(sys.argv[2]))))' "$launched" "$offset"
  exit 0
fi
if [ "${1-}" = -p ] && [ "${2-}" = "$seat" ]; then
  [ "$mode" = stuck ] || kill -0 "$seat" 2>/dev/null || exit 1
  [ "${3-}" != -o ] || printf '%s\n' "$seat"
  exit 0
fi
if [ "${1-}" = -p ]; then
  /bin/ps "$@"
  exit $?
fi
exit 1
FAKE

cat >"$FAKE_DF" <<'FAKE'
#!/bin/sh
printf 'Filesystem 1K-blocks Used Available Capacity Mounted on\n/dev/disk 209715200 20000000 104857600 10%% /\n'
FAKE

# The row-item stub: logs every call, then execs the real helper unless the
# case's plan (STUB_PLAN) scripts this call. At the write point
# STUB_PS_MODE_AT_WRITE sets the fake ps mode; STUB_HANG_ID's claim is written
# by the real helper and then outlives the runner's bound; STUB_FAIL2_ID's
# claim is written and then answers row_item_ledger_failed (exit 2); a release
# of STUB_RELEASE_FAIL_ID answers row_item_ledger_failed; a release of
# STUB_RELEASE_HANG_ID outlives the runner's bound; STUB_SEAT_EXIT_AT_WRITE
# makes the seat exit (SIGKILL, then wait until it is gone) at the write point.
cat >"$STUB" <<'FAKE'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$STUB_LOG"
verb=${1-}
check=0
case " $* " in *" --check "*) check=1 ;; esac
if [ "$verb" = claim ] && [ "$check" -eq 0 ]; then
  [ -z "${STUB_PS_MODE_AT_WRITE:-}" ] || printf '%s\n' "$STUB_PS_MODE_AT_WRITE" >"$ROWS_PS_MODE_FILE"
  if [ -n "${STUB_SEAT_EXIT_AT_WRITE:-}" ]; then
    seat_pid=$(cat "$ROWS_SEAT_PID_FILE")
    kill -KILL "$seat_pid" 2>/dev/null || true
    gone_wait=0
    while kill -0 "$seat_pid" 2>/dev/null && [ "$gone_wait" -lt 50 ]; do
      sleep 0.1
      gone_wait=$((gone_wait + 1))
    done
  fi
  # Another holder takes this id between preflight and the write point.
  if [ -n "${STUB_RACE_ID:-}" ] && [ "${2-}" = "$STUB_RACE_ID" ]; then
    "$ROW_ITEM" claim "$2" --seat "$STUB_RACE_HOLDER" --ttl 43200 --harness fixture \
      --agent fixture >/dev/null 2>&1
  fi
  if [ -n "${STUB_HANG_ID:-}" ] && [ "${2-}" = "$STUB_HANG_ID" ]; then
    "$ROW_ITEM" "$@" >/dev/null 2>&1
    sleep 60
    exit 0
  fi
  if [ -n "${STUB_FAIL2_ID:-}" ] && [ "${2-}" = "$STUB_FAIL2_ID" ]; then
    "$ROW_ITEM" "$@" >/dev/null 2>&1
    printf 'row_item_ledger_failed %s -- injected\n' "$2" >&2
    exit 2
  fi
fi
if [ "$verb" = release ] && [ -n "${STUB_RELEASE_HANG_ID:-}" ] && [ "${2-}" = "$STUB_RELEASE_HANG_ID" ]; then
  sleep 60
  exit 0
fi
if [ "$verb" = release ] && [ -n "${STUB_RELEASE_FAIL_ID:-}" ] && [ "${2-}" = "$STUB_RELEASE_FAIL_ID" ]; then
  printf 'row_item_ledger_failed %s -- injected\n' "$2" >&2
  exit 2
fi
case "${STUB_PLAN:-real}:$verb:$check" in
  loop-held-write:claim:0|loop-held-write-*:claim:0)
    case "$STUB_PLAN" in
      loop-held-write-foreign) printf 'foreign\n' >"$ROWS_PS_MODE_FILE" ;;
      loop-held-write-old) printf 'old\n' >"$ROWS_PS_MODE_FILE" ;;
      loop-held-write-once) printf 'match-once\n' >"$ROWS_PS_MODE_FILE" ;;
    esac
    printf 'row_item_loop_held %s\n' "$2" >&2
    printf 'row-item claim %s: finding row_item_loop_held\nfooter\n' "$2"
    exit 0
    ;;
  loop-held-check:claim:1)
    printf 'row_item_loop_held %s\n' "$2" >&2
    printf 'row-item claim %s: check no-op\n' "$2"
    exit 0
    ;;
  link-fails:link-session:0)
    printf 'row_item_ledger_failed %s -- injected\n' "$2" >&2
    exit 2
    ;;
  group-timeout:claim:1)
    ( ( sleep 4; printf 'late\n' >"$STUB_MARKER" ) & ) &
    sleep 60
    exit 0
    ;;
  fifo-reader:claim:1)
    cat "$LEDGER_DB" >/dev/null
    exit 0
    ;;
  swap-at-write:claim:0)
    if [ ! -e "$LEDGER_DB.swapped" ]; then
      : >"$LEDGER_DB.swapped"
      mv "$LEDGER_DB" "$LEDGER_DB.orig"
      ln -s "$STUB_VICTIM" "$LEDGER_DB"
    fi
    ;;
esac
exec "$ROW_ITEM" "$@"
FAKE
chmod +x "$FAKE_CMUX" "$FAKE_PGREP" "$FAKE_PS" "$FAKE_DF" "$STUB"

cat >"$VIEW" <<'PY'
"""One line of ledger facts for an item: view.py <root> <db> <item> <what>."""
import sys
from pathlib import Path

root, db, item, what = sys.argv[1:5]
if not Path(db).exists():
    print("nodb")
    raise SystemExit(0)
sys.path.insert(0, str(Path(root) / "skills" / "_lib"))
from ledger import store  # noqa: E402

lg = store.open_ledger_readonly(db)
try:
    every = lg.events()
finally:
    lg.close()
mine = [e for e in every if e.item_id == item]
states = [e for e in mine if e.kind == "item.state"]
if what == "total":
    print(len(every))
elif what == "exists":
    print(int(any(e.kind == "item.created" for e in mine)))
elif what == "status":
    last = states[-1].payload if states else {}
    print(last.get("status", "open"), last.get("claim", "-"))
elif what == "expires":
    print(states[-1].payload.get("expires_at", "-") if states else "-")
elif what == "states":
    print(len(states))
elif what == "sessions":
    print(" ".join(e.payload["target"] for e in mine
                   if e.kind == "item.linked" and e.payload.get("rel") == "session"))
elif what == "alsoat":
    notes = [e for e in mine if e.kind == "item.note"
             and str(e.payload.get("text", "")).startswith("also at ")]
    print(len(notes), notes[-1].payload["text"] if notes else "-")
elif what == "count":
    print(len(mine))
elif what == "actors":
    # The actors of every event a fixture did not write.
    print(" ".join(sorted({e.actor for e in mine if e.actor not in (None, "fixture")})) or "-")
elif what == "released":
    print(" | ".join(str(e.payload["text"]) for e in mine if e.kind == "item.note"
                     and str(e.payload.get("text", "")).startswith("released from ")) or "-")
PY

# The launch's id record is the item ledger under its holder label
# (<name>@<session>): holds.py <root> <db> <label> current|history prints the
# ids, sorted and space-joined, from the two queries the launch-seat reference
# names. The ledger is opened read-only; a ledger that cannot be opened or
# queried raises, prints nothing and fails the case.
HOLDS="$TMP/holds.py"
cat >"$HOLDS" <<'PY'
import sys
from pathlib import Path

root, db, label, what = sys.argv[1:5]
sys.path.insert(0, str(Path(root) / "skills" / "_lib"))
from ledger import store  # noqa: E402

CURRENT = "SELECT item_id FROM v_leases WHERE holder = ? ORDER BY item_id"
HISTORY = (
    "SELECT DISTINCT item_id FROM events WHERE kind = 'item.state' "
    "AND json_extract(payload, '$.status') = 'claimed' "
    "AND COALESCE(json_extract(payload, '$.owner'), json_extract(payload, '$.claim')) = ? "
    "ORDER BY item_id"
)
sql = {"current": CURRENT, "history": HISTORY}[what]
lg = store.open_ledger_readonly(db)
try:
    ids = [row[0] for row in lg._conn.execute(sql, (label,))]
finally:
    lg.close()
print(" ".join(ids) if ids else "-")
PY

# Every launch runs in its own session under an outer wall-clock bound; past
# it the whole group is killed and the exit is 124, so a launch that blocks
# fails its case instead of hanging the suite.
BOUND="$TMP/bound.py"
cat >"$BOUND" <<'PY'
import os, signal, subprocess, sys
limit, argv = float(sys.argv[1]), sys.argv[3:]
proc = subprocess.Popen(argv, start_new_session=True)
try:
    raise SystemExit(proc.wait(timeout=limit))
except subprocess.TimeoutExpired:
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
    raise SystemExit(124)
PY

view() { python3 "$VIEW" "$ROOT" "$@"; }
holds() { python3 "$HOLDS" "$ROOT" "$@"; }
# The ids the ledger CLI reports as claimed under a label, via its documented
# JSON query (owner or claim equal to the label), sorted and space-joined.
cli_held() {
  LEDGER_HARNESS=fixture python3 "$LEDGER_CLI" --json --db "$1" query --status claimed --all |
    python3 -c 'import json, sys
label = sys.argv[1]
doc = json.load(sys.stdin)
ids = sorted(i["item_id"] for i in doc["data"]["items"] if (i.get("owner") or i.get("claim")) == label)
print(" ".join(ids) if ids else "-")' "$2"
}
ledger_cli() { LEDGER_HARNESS=fixture python3 "$LEDGER_CLI" --json --db "$1" "${@:2}" >/dev/null; }
mint() { ledger_cli "$1" new --type=ticket "--id=$2" "--title=title $2"; }
sha() { shasum -a 256 <"$1" | awk '{ print $1 }'; }
mtime() { stat -f %m "$1" 2>/dev/null || stat -c %Y "$1"; }

# The dummy seat. Every dummy leads its own process group, as a seat typed
# into a job-control shell's pane does. `wrapper` stands in for a sandboxed
# seat's wrapper: a process with one child (pid in seat-child.pid) that dies on
# SIGTERM and leaves its child running, as a Claude child can outlive its codex
# wrapper. `wrapper-forward` is the same, except that on SIGTERM it kills and
# reaps its child first, so the whole tree is gone. `late-fork` forks a child
# (pid in seat-late.pid) from its SIGTERM handler, after the launcher's tree
# snapshot, and then exits, so every pid the snapshot recorded is gone while
# that late child runs on in the seat's process group. `setsid-fork` is the
# same, except that the late child starts its own session (setsid), so it is
# in no pid tree or process group the launcher recorded.
start_dummy() {  # [ignore-term|wrapper|wrapper-forward|late-fork|setsid-fork]
  local pid_file="$CASE/seat.pid" child_file="$CASE/seat-child.pid" waited=0
  if [ "${1:-}" = ignore-term ]; then
    ( exec python3 -c 'import os, signal, time; os.setpgid(0, 0); signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(300)' \
      </dev/null >/dev/null 2>&1 & printf '%s\n' "$!" >"$pid_file" )
  elif [ "${1:-}" = late-fork ] || [ "${1:-}" = setsid-fork ]; then
    ( exec python3 -c '
import os, signal, subprocess, sys, time
os.setpgid(0, 0)
def fork_late(_signum, _frame):
    late = subprocess.Popen(["sleep", "300"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=sys.argv[2] == "setsid-fork")
    with open(sys.argv[1] + ".tmp", "w", encoding="utf-8") as handle:
        handle.write(f"{late.pid}\n")
    os.replace(sys.argv[1] + ".tmp", sys.argv[1])
    os._exit(0)
signal.signal(signal.SIGTERM, fork_late)
time.sleep(300)
' "$CASE/seat-late.pid" "$1" </dev/null >/dev/null 2>&1 & printf '%s\n' "$!" >"$pid_file" )
  elif [ "${1:-}" = wrapper ] || [ "${1:-}" = wrapper-forward ]; then
    ( exec python3 -c '
import os, signal, subprocess, sys, time
os.setpgid(0, 0)
child = subprocess.Popen(["sleep", "300"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
with open(sys.argv[1] + ".tmp", "w", encoding="utf-8") as handle:
    handle.write(f"{child.pid}\n")
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
if sys.argv[2] == "wrapper-forward":
    def forward(_signum, _frame):
        child.kill()
        child.wait()
        os._exit(0)
    signal.signal(signal.SIGTERM, forward)
time.sleep(300)
' "$child_file" "$1" </dev/null >/dev/null 2>&1 & printf '%s\n' "$!" >"$pid_file" )
    while [ ! -s "$child_file" ] && [ "$waited" -lt 100 ]; do
      sleep 0.05
      waited=$((waited + 1))
    done
    cat "$child_file" >>"$DUMMIES"
  else
    ( exec python3 -c 'import os, sys; os.setpgid(0, 0); os.execvp(sys.argv[1], sys.argv[1:])' sleep 300 \
      </dev/null >/dev/null 2>&1 & printf '%s\n' "$!" >"$pid_file" )
  fi
  cat "$pid_file" >>"$DUMMIES"
  ROWS_SEAT_PID_FILE=$pid_file
}
alive() { kill -0 "$(cat "$CASE/seat.pid")" 2>/dev/null; }
child_alive() { kill -0 "$(cat "$CASE/seat-child.pid")" 2>/dev/null; }
late_alive() { [ -s "$CASE/seat-late.pid" ] && kill -0 "$(cat "$CASE/seat-late.pid")" 2>/dev/null; }

# A fresh case directory: its HOME (trusted cwd, the Claude transcript
# fixture), scratch, ledger path, logs and a dummy seat.
new_case() {
  CASE="$TMP/$1"; NAME="$2"
  mkdir -p "$CASE/home/.claude/projects/$CWD_SLUG"
  printf '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' "$CWD_DIR" >"$CASE/home/.claude.json"
  printf '{"type":"assistant","message":{"role":"assistant","usage":{"input_tokens":1000,"cache_read_input_tokens":0,"cache_creation_input_tokens":0}}}\n' \
    >"$CASE/home/.claude/projects/$CWD_SLUG/fixture.jsonl"
  SCRATCH="$CASE/scratch"; DB="$CASE/ledger.db"; BRIEF="$CASE/brief.md"
  CMUX_LOG="$CASE/cmux.log"; STUB_LOG="$CASE/stub.log"; PGREP_STATE="$CASE/pgrep.state"
  CLAUDE_SEAT_SESSION_FILE="$CASE/seat-session"; ROWS_PS_MODE_FILE="$CASE/ps-mode"
  : >"$CMUX_LOG"; : >"$STUB_LOG"; : >"$PGREP_STATE"
  printf 'seat brief\n' >"$BRIEF"
  start_dummy "${3:-}"
}

# One launch of a watched Claude CHART seat. Extra launcher arguments follow;
# per-case environment goes in before the call (VAR=... launch ...).
launch() {
  RC=0
  HOME="$CASE/home" CWD_SLUG="$CWD_SLUG" CMUX_LOG="$CMUX_LOG" STUB_LOG="$STUB_LOG" \
    PGREP_STATE="$PGREP_STATE" CLAUDE_SEAT_SESSION_FILE="$CLAUDE_SEAT_SESSION_FILE" \
    ROWS_PS_MODE_FILE="$ROWS_PS_MODE_FILE" ROWS_SEAT_PID_FILE="$ROWS_SEAT_PID_FILE" \
    ROWS_LAUNCH_LEDGER="$SCRATCH/launch-ledger.tsv" \
    CMUX_WS_UUID="$WS_UUID" CMUX_WS_NAME="$NAME" LAUNCH_SEAT_PS="$FAKE_PS" \
    LAUNCH_SEAT_ROW_ITEM="$STUB" LEDGER_DB="${CASE_DB-$DB}" \
    LAUNCH_SEAT_BIRTH_GRACE_SECONDS=1 LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS=1 \
    python3 "$BOUND" "${LAUNCH_BOUND:-90}" -- \
    "${CASE_LAUNCH:-$LAUNCH}" --kind CHART --harness claude --model "$MODEL" --cwd "$CWD_DIR" \
    --brief "${CASE_BRIEF:-$BRIEF}" --scratch "$SCRATCH" --name "$NAME" --cmux "$FAKE_CMUX" \
    --pgrep "$FAKE_PGREP" --no-census --ready-timeout 2 "$@" \
    >"$CASE/out" 2>"$CASE/err" || RC=$?
  OUT=$(cat "$CASE/out"); ERR=$(cat "$CASE/err")
}

# One launch of a watched OMP CHART seat; the dummy seat answers ps with
# $SEAT_ARGV, and its session file appears when the pointer is sent.
omp_launch() {
  RC=0
  HOME="$CASE/home" CMUX_LOG="$CMUX_LOG" STUB_LOG="$STUB_LOG" PGREP_STATE="$PGREP_STATE" \
    CLAUDE_SEAT_SESSION_FILE="$CLAUDE_SEAT_SESSION_FILE" ROWS_PS_MODE_FILE="$ROWS_PS_MODE_FILE" \
    ROWS_SEAT_PID_FILE="$ROWS_SEAT_PID_FILE" ROWS_LAUNCH_LEDGER="$SCRATCH/launch-ledger.tsv" \
    ROWS_SEAT_ARGV="$SEAT_ARGV" OMP_SESSION_ID="$OMP_SID" OMP_CWD="$CWD_DIR" \
    OMP_SESSION_FILE="$CASE/home/.omp/agent/sessions/-fixture/2026-09-24T12-00-00-000Z_$OMP_SID.jsonl" \
    LAUNCH_SEAT_OMP_CATALOG="$OMP_CATALOG" \
    CMUX_WS_UUID="$WS_UUID" CMUX_WS_NAME="$NAME" LAUNCH_SEAT_PS="$FAKE_PS" \
    LAUNCH_SEAT_ROW_ITEM="$STUB" LEDGER_DB="$DB" \
    LAUNCH_SEAT_BIRTH_GRACE_SECONDS=1 LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS=1 \
    python3 "$BOUND" 90 -- \
    "$LAUNCH" --kind CHART --harness omp --model "$OMP_MODEL" --thinking high --cwd "$CWD_DIR" \
    --brief "$BRIEF" --scratch "$SCRATCH" --name "$NAME" --cmux "$FAKE_CMUX" \
    --pgrep "$FAKE_PGREP" --no-census --ready-timeout 2 "$@" \
    >"$CASE/out" 2>"$CASE/err" || RC=$?
  OUT=$(cat "$CASE/out"); ERR=$(cat "$CASE/err")
}

# Ends a launched case's watcher (done.txt), so nothing outlives the case.
finish_watcher() {
  local scratch="${1:-$SCRATCH}" name="${2:-$NAME}"
  [ -d "$scratch/watch-$name" ] && printf 'DONE fixture\n' >"$scratch/watch-$name/done.txt"
  return 0
}

ready_field2() { awk -F '\t' 'NR == 1 { print $2 }' "${1:-$SCRATCH}/watch-${2:-$NAME}/watcher.ready"; }
new_workspace_count() { awk -F '\t' '$2 == "new-workspace" { n++ } END { print n + 0 }' "$CMUX_LOG"; }
stub_calls() { grep -c . "$STUB_LOG" | tr -d ' '; }

# Refused before anything was created: exit 2, the name on stderr, no cmux
# call at all and no watcher scratch.
assert_refused_before_creation() {
  local name="$1" label="$2"
  assert_eq 2 "$RC" "$label exits 2"
  assert_has "$ERR" "$name" "$label refuses $name"
  assert_eq 0 "$(grep -c . "$CMUX_LOG" | tr -d ' ')" "$label makes no cmux call"
  assert_not_has "$OUT" LAUNCHED "$label prints no LAUNCHED"
  if [ ! -e "$SCRATCH/watch-$NAME" ]; then pass "$label lays out no watcher scratch"; else fail "$label laid out a watcher scratch"; fi
}

# --- T1: no line and no flag ---------------------------------------------------

if want t1; then
  new_case t1 rows-t1
  printf '# Brief\nNo row line here.\nRows: prose, not a line\n' >"$BRIEF"
  launch
  assert_eq 0 "$RC" "T1 a launch with no ROWS line exits 0"
  assert_has "$OUT" "LAUNCHED workspace:42" "T1 launches"
  assert_eq 0 "$(stub_calls)" "T1 makes no row-item call"
  if [ ! -e "$DB" ]; then pass "T1 creates no ledger"; else fail "T1 created a ledger"; fi
  assert_not_has "$OUT" "ITEM " "T1 prints no ITEM line"
  assert_not_has "$ERR" "launch_seat_" "T1 prints no launch_seat token"
  assert_eq "LAUNCHED" "$(printf '%s\n' "$OUT" | tail -1 | cut -d' ' -f1)" "T1 LAUNCHED is the last stdout line"
  finish_watcher
fi

# --- T2/T4: claims, mint, session links ------------------------------------------

if want t2 || want m1 || want m2; then
  new_case t2 rows-t2
  mint "$DB" BB2
  printf '# Brief\n\nROWS: AA1, BB2\n' >"$BRIEF"
  before=$(date -u +%s)
  launch
  assert_eq 0 "$RC" "T2 launch exits 0"
  field2=$(ready_field2)
  if [[ "$field2" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]; then
    pass "T4 watcher.ready field 2 is the session uuid"
  else
    fail "T4 watcher.ready field 2 is the session uuid ([$field2])"
  fi
  assert_eq "$(cat "$CLAUDE_SEAT_SESSION_FILE")" "$field2" "T4 field 2 is the seat's own session id"
  for id in AA1 BB2; do
    assert_eq "claimed rows-t2@$field2" "$(view "$DB" "$id" status)" "T2 $id is claimed by the seat name and its session"
    expires=$(view "$DB" "$id" expires)
    left=$(python3 -c 'import sys, datetime; e = datetime.datetime.fromisoformat(sys.argv[1].replace("Z", "+00:00")).timestamp(); print(int(e) - int(sys.argv[2]))' "$expires" "$before")
    if [ "$left" -ge 43000 ] && [ "$left" -le 43400 ]; then pass "T2 $id lease is 12 h"; else fail "T2 $id lease is 12 h (got ${left}s)"; fi
    assert_eq "$field2" "$(view "$DB" "$id" sessions)" "T2/T4 $id has one session link to watcher.ready field 2"
    assert_has "$OUT" "ITEM $id claimed seat=rows-t2 session=$field2" "T2 prints the ITEM line for $id"
  done
  assert_eq 1 "$(view "$DB" AA1 exists)" "T2 AA1 was minted"
  assert_eq "0 -" "$(view "$DB" AA1 alsoat)" "T2 a minted item carries no also-at note (its source stays in item.created)"
  assert_eq "0 -" "$(view "$DB" BB2 alsoat)" "T2 an existing item gets no also-at note"
  launched_line=$(printf '%s\n' "$OUT" | grep -n '^LAUNCHED' | cut -d: -f1)
  item_line=$(printf '%s\n' "$OUT" | grep -n '^ITEM ' | head -1 | cut -d: -f1)
  if [ -n "$launched_line" ] && [ -n "$item_line" ] && [ "$item_line" -gt "$launched_line" ]; then
    pass "T2 ITEM lines follow LAUNCHED"
  else
    fail "T2 ITEM lines follow LAUNCHED"
  fi

  # M1 (QW20 / LS5a2): the launch's claimed ids are queryable from the item
  # ledger by its holder label, which the lifecycle watch row joins to.
  # Red mutations: leave the last id out of the claim loop (BB2 missing from every
  # query); build the label from $watcher_pid instead of $ready_session (the
  # label query returns nothing and the watch-row join differs).
  label="rows-t2@$field2"
  watch_label=$(awk -F '\t' '$2 == "watch" && $3 == "rows-t2" { print $3 "@" $7 }' "$SCRATCH/seat-lifecycle.tsv")
  assert_eq "$label" "$watch_label" "M1 the watch row's field 3 and field 7 joined with @ are the holder label"
  assert_eq "AA1 BB2" "$(holds "$DB" "$label" current)" "M1 the v_leases holder query returns exactly the ROWS ids"
  assert_eq "AA1 BB2" "$(holds "$DB" "$label" history)" "M1 the claimed-event history query returns exactly the ROWS ids"
  assert_eq "AA1 BB2" "$(cli_held "$DB" "$label")" "M1 the ledger CLI claimed query kept by label returns exactly the ROWS ids"
  assert_eq "-" "$(holds "$DB" "rows-t2@" current)" "M1 a label with no session holds nothing"
  assert_eq "-" "$(holds "$DB" "rows-t2@$FOREIGN_SID" current)" "M1 another session's label holds nothing"

  # M2 (QW20 / LS5a2): the id record adds no launcher write to the scratch, a
  # lane-writable path: no launch-items.tsv, and the scratch's path set is the
  # one pinned here (what the launcher laid out for this case before the
  # sidecar was dropped). Red mutation: re-add a write after the claim loop
  # (: >"$scratch/launch-items.tsv").
  assert_eq "" "$(find "$SCRATCH" -name 'launch-items*' | sort)" "M2 no launch-items file anywhere under the scratch"
  m2_paths=$(cd "$SCRATCH" && find . -mindepth 1 -not -path './watch-rows-t2/*' | sort | tr '\n' ' ')
  assert_eq "./gh-state ./gh-state/burn-directive ./gh-state/burn-directive.meta ./launch-ledger.tsv ./seat-lifecycle.tsv ./transcript-baseline.tsv ./wait-reply.py ./watch-rows-t2 ./workspace.txt " "$m2_paths" \
    "M2 the scratch's path set outside the watcher's own directory is the pinned one"
  finish_watcher
fi

if want t2b; then
  new_case t2b rows-t2b
  printf 'ROWS: AA1\n' >"$BRIEF"
  launch
  assert_eq 0 "$RC" "T2 variant: an absent LEDGER_DB file launches"
  assert_eq "claimed rows-t2b@$(ready_field2)" "$(view "$DB" AA1 status)" "T2 variant: AA1 is minted and claimed in a new ledger"
  assert_has "$(head -2 "$STUB_LOG")" "ensure AA1 --title AA1 --source row:AA1 --check" "T2 variant: preflight checks the mint read-only"
  finish_watcher
fi

# --- T3: every refusal path after preflight leaves no claim --------------------

# A pre-minted, unclaimed AA1 and `ROWS: AA1`; the path's own refusal, never
# the claim refusal, and no new ledger event.
t3_setup() {
  new_case "t3-$1" "rows-t3-$1" "${2:-}"
  mint "$DB" AA1
  printf 'ROWS: AA1\n' >"$BRIEF"
  T3_EVENTS=$(view "$DB" AA1 total)
}
t3_assert() {
  local variant="$1" want_rc="$2" signature="$3"
  assert_eq "$want_rc" "$RC" "T3 $variant exits $want_rc"
  assert_has "$ERR" "$signature" "T3 $variant shows its own signature $signature"
  assert_not_has "$ERR" launch_seat_rows_claim_refused "T3 $variant is not a claim refusal"
  assert_not_has "$OUT" LAUNCHED "T3 $variant prints no LAUNCHED"
  assert_eq "open -" "$(view "$DB" AA1 status)" "T3 $variant leaves AA1 unclaimed"
  assert_eq "$T3_EVENTS" "$(view "$DB" AA1 total)" "T3 $variant writes no ledger event"
  finish_watcher
}

if want t3; then
  t3_setup name-reused
  mkdir -p "$SCRATCH"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    2026-11-02T00:00:00Z launch rows-t3-name-reused claude "$CWD_DIR" workspace:7 - 1 workspace - - - - \
    >"$SCRATCH/seat-lifecycle.tsv"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    2026-11-02T00:00:00Z CHART claude "$MODEL" medium "$CWD_DIR" "$BRIEF" workspace:7 1 launched - - \
    >"$SCRATCH/launch-ledger.tsv"
  launch
  t3_assert name-reused 2 launch_seat_name_reused

  t3_setup new-workspace
  CMUX_FAIL_CALL=1 launch
  t3_assert new-workspace 3 "DENIED at new-workspace"

  t3_setup not-ready
  PGREP_READY_ON=999 launch
  t3_assert not-ready 2 launch_seat_not_ready

  t3_setup ambiguous
  PGREP_EXTRA=4343 launch
  t3_assert ambiguous 2 launch_seat_session_ambiguous

  t3_setup kickoff
  CMUX_KEEP_INPUT=1 launch
  t3_assert kickoff 2 launch_seat_kickoff_unsubmitted

  t3_setup watch-unarmed
  LAUNCH_SEAT_DETACH_WATCHER=/usr/bin/true launch
  t3_assert watch-unarmed 2 launch_seat_watch_unarmed

  t3_setup pointer-send
  CMUX_FAIL_SEND_PREFIX="Watcher scratch:" launch
  t3_assert pointer-send 3 "DENIED at send-pointer"

  t3_setup workspace-txt
  mkdir -p "$SCRATCH/workspace.txt"
  launch
  t3_assert workspace-txt 1 launch_seat_launch_incomplete

  # QX18 (e): the brief pointer send fails on a live seat. The launch rows are
  # already written and no claim was ever taken, so nothing is held and no
  # MANUAL RELEASE line is printed. The live seat records pointer_unsent
  # (LAUNCH-SEAT-POINTER-UNSENT1).
  t3_setup brief-pointer
  CMUX_FAIL_SEND_PREFIX="Read " launch
  t3_assert brief-pointer 3 "DENIED at send-pointer"
  assert_has "$ERR" launch_seat_launch_incomplete "T3 brief-pointer ends launch_seat_launch_incomplete"
  assert_not_has "$ERR" "HELD:" "T3 brief-pointer prints no HELD line"
  assert_not_has "$ERR" "MANUAL RELEASE:" "T3 brief-pointer prints no MANUAL RELEASE line"
  assert_eq "1 1" "$(awk -F '\t' '$10 == "launched" { n++ } END { printf "%d ", n }' "$SCRATCH/launch-ledger.tsv")$(awk -F '\t' '$2 == "launch" { n++ } END { print n + 0 }' "$SCRATCH/seat-lifecycle.tsv")" \
    "T3 brief-pointer leaves one launched row and one launch row"
  assert_eq "launched pointer_unsent" "$(awk -F '\t' '{ printf "%s%s", (NR > 1 ? " " : ""), $10 }' "$SCRATCH/launch-ledger.tsv")" \
    "T3 brief-pointer records the live seat pointer_unsent"
fi

# The sandboxed seat's transcript never appears: refused at the transcript
# check, before any watcher, with nothing claimed.
if want t3sb; then
  t3_setup transcript-missing
  SBR="$CASE/repo"; SBW="$CASE/wt"
  git init -q "$SBR"
  git -C "$SBR" -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m init
  git -C "$SBR" worktree add -q -b rows-sb "$SBW"
  SBR=$(cd "$SBR" && pwd -P); SBW=$(cd "$SBW" && pwd -P)
  printf '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' "$SBR" >"$CASE/home/.claude.json"
  mkdir -p "$CASE/bin"
  printf '#!/usr/bin/env bash\nexit 0\n' >"$CASE/bin/codex"
  printf '#!/usr/bin/env bash\nexit 0\n' >"$CASE/notify"
  chmod +x "$CASE/bin/codex" "$CASE/notify"
  RC=0
  HOME="$CASE/home" PATH="$CASE/bin:$PATH" CWD_SLUG="$CWD_SLUG" CMUX_LOG="$CMUX_LOG" STUB_LOG="$STUB_LOG" \
    PGREP_STATE="$PGREP_STATE" CLAUDE_SEAT_SESSION_FILE="$CLAUDE_SEAT_SESSION_FILE" \
    ROWS_PS_MODE_FILE="$ROWS_PS_MODE_FILE" ROWS_SEAT_PID_FILE="$ROWS_SEAT_PID_FILE" \
    CMUX_WS_UUID="$WS_UUID" CMUX_WS_NAME="$NAME" LAUNCH_SEAT_PS="$FAKE_PS" \
    LAUNCH_SEAT_ROW_ITEM="$STUB" LEDGER_DB="$DB" LAUNCH_SEAT_SOT_REPOS=fixture-never-shared \
    LAUNCH_SEAT_NEEDS_ANDREW="$CASE/notify" \
    "$LAUNCH" --kind ROLL --harness claude --model claude-opus-5 --cwd "$SBW" --brief "$BRIEF" \
    --scratch "$SCRATCH" --name "$NAME" --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census \
    --ready-timeout 2 --sandbox --transcript-timeout 1 >"$CASE/out" 2>"$CASE/err" || RC=$?
  OUT=$(cat "$CASE/out"); ERR=$(cat "$CASE/err")
  t3_assert transcript-missing 2 launch_seat_transcript_missing
fi

# --- T5: a ledger that cannot be read refuses before creation ----------------------

if want t5; then
  new_case t5 rows-t5
  printf 'ROWS: AA1\n' >"$BRIEF"
  printf 'these bytes are not a database\n' >"$DB"
  junk=$(sha "$DB")
  launch
  assert_refused_before_creation "launch_seat_rows_claim_refused AA1 claim row_item_read_failed" "T5 a non-SQLite LEDGER_DB"
  assert_eq "$junk" "$(sha "$DB")" "T5 the file's bytes are unchanged"
fi

# --- T5b: a session link that fails is a finding, not a refusal --------------------

if want t5b; then
  new_case t5b rows-t5b
  printf 'ROWS: AA1\n' >"$BRIEF"
  STUB_PLAN=link-fails launch
  assert_eq 0 "$RC" "T5b a failed session link still launches with exit 0"
  assert_has "$OUT" "LAUNCHED workspace:42" "T5b prints LAUNCHED"
  assert_has "$OUT" "ITEM AA1 claimed seat=rows-t5b" "T5b prints the ITEM line"
  assert_has "$ERR" "launch_seat_items_finding AA1 link-session row_item_ledger_failed" "T5b names the finding"
  assert_eq "claimed rows-t5b@$(ready_field2)" "$(view "$DB" AA1 status)" "T5b the claim stands"
  assert_eq 0 "$(awk -F '\t' '$2 == "close-workspace" { n++ } END { print n + 0 }' "$CMUX_LOG")" "T5b closes no workspace"
  finish_watcher
fi

# --- T6: the runner reaps the helper's whole process group -------------------------

if want t6; then
  new_case t6 rows-t6
  printf 'ROWS: AA1\n' >"$BRIEF"
  marker="$CASE/late-write"
  started=$(date +%s)
  STUB_PLAN=group-timeout STUB_MARKER="$marker" LAUNCH_SEAT_ROW_ITEM_TIMEOUT=2 LAUNCH_BOUND=20 launch
  assert_refused_before_creation "launch_seat_rows_claim_refused AA1 claim timeout" "T6 a helper past its bound"
  elapsed=$(( $(date +%s) - started ))
  [ "$elapsed" -ge 6 ] || sleep $((6 - elapsed))
  if [ ! -e "$marker" ]; then pass "T6 no process of the helper's group wrote after the timeout"; else fail "T6 a grandchild outlived the timeout and wrote"; fi
fi

# --- T8: an existing item gets no also-at note ------------------------------------

if want t8; then
  new_case t8 rows-t8
  LEDGER_HARNESS=fixture LEDGER_DB="$DB" "$ROW_ITEM" ensure AA1 --title AA1 \
    --source roadmaps/x.md#AA1 --harness fixture --agent fixture >/dev/null
  printf 'ROWS: AA1\n' >"$BRIEF"
  launch
  assert_eq 0 "$RC" "T8 launch exits 0"
  assert_eq "1 also at roadmaps/x.md#AA1" "$(view "$DB" AA1 alsoat)" "T8 the newest also-at note is unchanged and no also-at note was added"
  assert_not_has "$(cat "$STUB_LOG")" "ensure AA1" "T8 ensure never runs on an existing item"
  finish_watcher
fi

# --- T9: a finding with exit 0 ---------------------------------------------------------

loop_held_db() {  # the T9 state: loop-managed, claimed unstamped by $1
  mint "$DB" AA1
  python3 - "$ROOT/skills/_lib" "$DB" <<'PY'
import sys, uuid
sys.path.insert(0, sys.argv[1])
from ledger import loop, store
with store.open_ledger(sys.argv[2]) as lg:
    loop.manage_item(lg, "AA1", idempotency_key=uuid.uuid4().hex, harness="loop-test")
PY
  ledger_cli "$DB" state --status=claimed "--claim=$1" AA1
}

if want t9i; then
  # The loop's unstamped claim, under the seat's own name: with the
  # launch-unique holder that is another holder's, so preflight reads
  # row_item_held.
  new_case t9i rows-t9i
  loop_held_db rows-t9i
  printf 'ROWS: AA1\n' >"$BRIEF"
  launch
  assert_refused_before_creation "launch_seat_rows_claim_refused AA1 claim row_item_held" "T9 (i) a loop-held item"

  # row-item's check answers a finding with exit 0 and a good status line:
  # still a preflight refusal, before anything is created.
  new_case t9i-finding rows-t9if
  mint "$DB" AA1
  printf 'ROWS: AA1\n' >"$BRIEF"
  STUB_PLAN=loop-held-check launch
  assert_refused_before_creation "launch_seat_rows_claim_refused AA1 claim row_item_loop_held" "T9 (i) a check finding with exit 0"
fi

# Write-point race: preflight passes, the real claim answers a finding with exit
# 0. The seat must be stopped and its workspace closed.
t9_write() {  # case plan [dummy-mode] [cmux-confirm]
  new_case "$1" "rows-$1" "${3:-}"
  mint "$DB" AA1
  printf 'ROWS: AA1\n' >"$BRIEF"
  STUB_PLAN="$2" CMUX_CLOSE_CONFIRM="${4:-0}" launch
  WATCHER=$(cat "$SCRATCH/watch-$NAME/watcher.pid" 2>/dev/null || printf none)
  sleep 0.5
  assert_eq 2 "$RC" "T9 $1 exits 2"
  assert_not_has "$OUT" LAUNCHED "T9 $1 prints no LAUNCHED"
  assert_not_has "$(cat "$STUB_LOG")" link-session "T9 $1 links no session"
  assert_not_has "$ERR" "RE-ARM:" "T9 $1 prints no RE-ARM line"
  if [ "$WATCHER" != none ] && ! kill -0 "$WATCHER" 2>/dev/null; then pass "T9 $1 the launch's watcher was stopped"; else fail "T9 $1 the launch's watcher was stopped ($WATCHER)"; fi
  assert_eq launch_refused "$(awk -F '\t' '$8 == "workspace:42" { s = $10 } END { print s }' "$SCRATCH/launch-ledger.tsv")" "T9 $1 the launch-ledger's last row is launch_refused"
  CLOSES=$(awk -F '\t' '$2 == "close-workspace" { print $0 }' "$CMUX_LOG")
}

if want t9ii; then
  t9_write t9ii loop-held-write
  assert_has "$ERR" "launch_seat_rows_claim_refused AA1 claim row_item_loop_held" "T9 (ii) refuses with the finding token"
  assert_has "$ERR" "LAUNCH-REFUSED workspace-closed workspace=workspace:42" "T9 (ii) reports the workspace closed"
  assert_eq "3	close-workspace	--workspace	$WS_UUID" "$CLOSES" "T9 (ii) closes this launch's workspace by its UUID, once, without --force"
  if alive; then fail "T9 (ii) the seat was stopped"; else pass "T9 (ii) the seat was stopped"; fi
  assert_has "$ERR" "RELAUNCH: the label rows-t9ii stays reserved in $SCRATCH; relaunch under a new --name" "T9 (ii) prints the relaunch instruction"
  # The refusing id's claim answered a finding with exit 0, so no claim of
  # this launch's was written: it is not maybe held, and nothing is named.
  assert_eq "open -" "$(view "$DB" AA1 status)" "T9 (ii) AA1 is not left claimed"
  assert_not_has "$(cat "$STUB_LOG")" "release AA1" "T9 (ii) runs no release"
  assert_not_has "$ERR" "HELD:" "T9 (ii) prints no HELD line, since no claim was written"
  assert_not_has "$ERR" "MANUAL RELEASE:" "T9 (ii) prints no manual release line"
fi

# OMP seats: the identity gate compares the exact argv this launch rendered,
# --hook included. A matching seat is stopped; a pid whose argv differs gets no
# signal. Either way a close that asks for confirmation is never forced, so
# the workspace is a leftover.
t9_omp() {  # case seat-argv
  new_case "$1" "rows-$1"
  mint "$DB" AA1
  printf 'ROWS: AA1\n' >"$BRIEF"
  HOOK="$CASE/hook.ts"; printf 'export default {};\n' >"$HOOK"
  OMP_SID=12345678-1234-4abc-8def-000000000901
  SEAT_ARGV=${2//@HOOK@/$HOOK}
  STUB_PLAN=loop-held-write CMUX_CLOSE_CONFIRM=1 omp_launch --hook "$HOOK"
  sleep 0.5
  assert_eq 2 "$RC" "T9 $1 exits 2"
  assert_eq "$OMP_SID" "$(ready_field2)" "T9 $1 watcher.ready field 2 is the OMP session"
  assert_has "$ERR" "launch_seat_rows_claim_refused" "T9 $1 is a write-point claim refusal"
  assert_has "$(cat "$STUB_LOG")" "claim AA1 --seat rows-$1@$OMP_SID --ttl 43200 --harness" "T9 $1 claimed under name@session at the write point"
  CLOSES=$(awk -F '\t' '$2 == "close-workspace" { print $0 }' "$CMUX_LOG")
}

if want t9omp; then
  t9_omp t9omp "omp --cwd $CWD_DIR --model $OMP_MODEL --thinking high --hook @HOOK@"
  assert_has "$ERR" "launch_seat_rows_claim_refused_workspace_leftover AA1 claim row_item_loop_held" "T9 (omp --hook) refuses as a leftover with the finding token"
  assert_has "$ERR" "MANUAL CLOSE:" "T9 (omp --hook) prints the manual close"
  if alive; then fail "T9 (omp --hook) the seat launched with --hook was stopped"; else pass "T9 (omp --hook) the seat launched with --hook was stopped"; fi
  assert_not_has "$CLOSES" "--force" "T9 (omp --hook) never forces the close"

  t9_omp t9omp-other "omp --cwd $CWD_DIR --model $OMP_MODEL --thinking high"
  assert_has "$ERR" "launch_seat_rows_claim_refused_workspace_leftover AA1 claim row_item_loop_held" "T9 (omp, argv without the rendered --hook) refuses as a leftover"
  if alive; then pass "T9 (omp, argv without the rendered --hook) the seat was not signalled"; else fail "T9 (omp, argv without the rendered --hook) the seat was not signalled"; fi
  assert_not_has "$CLOSES" "--force" "T9 (omp, argv without the rendered --hook) never forces the close"

  t9_omp t9omp-extra "omp --cwd $CWD_DIR --model $OMP_MODEL --thinking high --hook @HOOK@ --resume"
  assert_has "$ERR" "launch_seat_rows_claim_refused_workspace_leftover AA1 claim row_item_loop_held" "T9 (omp, argv with an extra argument) refuses as a leftover"
  if alive; then pass "T9 (omp, argv with an extra argument) the seat was not signalled"; else fail "T9 (omp, argv with an extra argument) the seat was not signalled"; fi
fi

t9_leftover() {
  local label="$1"
  assert_has "$ERR" "launch_seat_rows_claim_refused_workspace_leftover AA1 claim row_item_loop_held" "T9 $label refuses as a leftover"
  assert_has "$ERR" "MANUAL CLOSE:" "T9 $label prints the manual close"
  assert_not_has "$CLOSES" "--force" "T9 $label never forces the close"
  if alive; then pass "T9 $label the seat was not signalled"; else fail "T9 $label the seat was not signalled"; fi
}

if want t9iib; then
  t9_write t9iib loop-held-write-foreign "" 1
  t9_leftover "(ii-b) a foreign session on the seat pid"
fi

if want t9iic; then
  t9_write t9iic loop-held-write-old "" 1
  t9_leftover "(ii-c) a seat started 10 minutes before the launch"
fi

if want t9iid; then
  t9_write t9iid loop-held-write-once ignore-term 1
  t9_leftover "(ii-d) a seat whose identity changes before SIGKILL"
fi

# N3 (T9 ii-e): the seat is stopped and observed gone, and cmux asks for
# confirmation: the refused path never retries with --force, so the one plain
# close ends in the workspace-leftover exit and its MANUAL CLOSE line.
if want t9iie || want n3; then
  t9_write t9iie loop-held-write "" 1
  if alive; then fail "N3 the seat was stopped"; else pass "N3 the seat was stopped"; fi
  assert_eq "3	close-workspace	--workspace	$WS_UUID" "$CLOSES" "N3 one plain close by the UUID, never --force"
  assert_has "$ERR" "launch_seat_rows_claim_refused_workspace_leftover AA1 claim row_item_loop_held" "N3 the exit token is the workspace-leftover one"
  assert_not_has "$ERR" "LAUNCH-REFUSED workspace-closed" "N3 reports no closed workspace"
  assert_has "$ERR" "MANUAL CLOSE: $FAKE_CMUX close-workspace --workspace $WS_UUID" "N3 prints the plain MANUAL CLOSE line"
fi

# The seat ignores SIGTERM but stays this launch's seat: SIGKILL, then the close.
if want t9iif; then
  t9_write t9iif loop-held-write ignore-term
  assert_has "$ERR" "LAUNCH-REFUSED workspace-closed" "T9 (ii-f) closes the workspace"
  if alive; then fail "T9 (ii-f) SIGKILL stopped the seat"; else pass "T9 (ii-f) SIGKILL stopped the seat"; fi
fi

# --- T10: grammar at the launcher -----------------------------------------------------

if want t10; then
  for spec in \
    "ROWS:|launch_seat_rows_line_empty" \
    "ROWS:AA1|launch_seat_rows_line_spacing" \
    "ROWS: AA1,|launch_seat_rows_line_empty_slot" \
    "ROWS: AA1 (open)|launch_seat_rows_line_status" \
    "ROWS: AA1/x|launch_seat_rows_line_malformed" \
    "ROWS: rm-AA1|launch_seat_rows_id_invalid" \
    "ROWS: AA1, AA1|launch_seat_rows_id_repeated"; do
    line=${spec%|*}; refusal=${spec#*|}
    new_case "t10-${refusal#launch_seat_rows_}" rows-t10
    printf '%s\n' "$line" >"$BRIEF"
    launch
    assert_refused_before_creation "$refusal" "T10 [$line]"
    assert_eq 0 "$(stub_calls)" "T10 [$line] makes no row-item call"
    if [ ! -e "$DB" ]; then pass "T10 [$line] creates no ledger"; else fail "T10 [$line] created a ledger"; fi
  done
  new_case t10-duplicate rows-t10
  printf 'ROWS: AA1\nROWS: BB2\n' >"$BRIEF"
  launch
  assert_refused_before_creation launch_seat_rows_line_duplicate "T10 two opened lines"

  new_case t10-prose rows-t10p
  printf 'Rows: XX1\nrows: XX2\n  ROWS: XX3\n> ROWS: XX4\n-ROWS: XX5\n' >"$BRIEF"
  launch
  assert_eq 0 "$RC" "T10 prose spellings launch"
  assert_eq 0 "$(stub_calls)" "T10 prose spellings make no row-item call"
  if [ ! -e "$DB" ]; then pass "T10 prose spellings write no ledger"; else fail "T10 prose spellings wrote a ledger"; fi
  finish_watcher

  # A list bullet before ROWS: is prose, as scripts/ledger-drift.py reads the
  # same brief: nothing is claimed, and a malformed bulleted line is not refused.
  bullet_index=0
  for bullet in - '*' +; do
    bullet_index=$((bullet_index + 1))
    new_case "t10-bullet-$bullet_index" rows-t10b
    printf '%s ROWS: AA1\n%s ROWS:AA1,\n' "$bullet" "$bullet" >"$BRIEF"
    launch
    assert_eq 0 "$RC" "T10 [$bullet ROWS: AA1] is prose and launches"
    assert_eq 0 "$(stub_calls)" "T10 [$bullet ROWS: AA1] makes no row-item call"
    if [ ! -e "$DB" ]; then pass "T10 [$bullet ROWS: AA1] writes no ledger"; else fail "T10 [$bullet ROWS: AA1] wrote a ledger"; fi
    finish_watcher
  done
fi

# --- T11: one source, watched launches only, dry run -----------------------------------

if want t11; then
  new_case t11-conflict rows-t11
  printf 'ROWS: AA1\n' >"$BRIEF"
  launch --rows AA1
  assert_refused_before_creation launch_seat_rows_conflict "T11 the flag and a line"

  new_case t11-flag-unwatched rows-t11
  launch --rows AA1 --no-watch
  assert_refused_before_creation launch_seat_rows_unwatched "T11 the flag with --no-watch"

  new_case t11-line-unwatched rows-t11
  printf 'ROWS: AA1\n' >"$BRIEF"
  launch --no-watch
  assert_eq 0 "$RC" "T11 a line with --no-watch launches"
  assert_has "$ERR" launch_seat_items_unwatched "T11 a line with --no-watch names the finding"
  assert_eq 0 "$(stub_calls)" "T11 a line with --no-watch makes no row-item call"
  assert_not_has "$OUT" "ITEM " "T11 a line with --no-watch claims nothing"

  new_case t11-dry rows-t11
  launch --rows 'AA1, BB2' --dry-run
  assert_eq 0 "$RC" "T11 dry run with --rows exits 0"
  assert_has "$OUT" "DRY-RUN ROWS ids=AA1,BB2" "T11 dry run names the ids"
  assert_eq 0 "$(stub_calls)" "T11 dry run makes no row-item call"

  new_case t11-flag-flagged rows-t11
  launch --rows 'AA1, BB2'
  assert_eq 0 "$RC" "T11 the flag alone launches"
  assert_eq "claimed rows-t11@$(ready_field2)" "$(view "$DB" BB2 status)" "T11 the flag's ids are claimed"
  finish_watcher

  new_case t11-unset rows-t11
  printf 'ROWS: AA1\n' >"$BRIEF"
  CASE_DB= launch
  assert_refused_before_creation launch_seat_rows_ledger_unset "T11 no LEDGER_DB"
  assert_eq 0 "$(stub_calls)" "T11 no LEDGER_DB makes no row-item call"

  # --rows names no continuation's rows (they come from its packet's ITEMS
  # line, the D cases below): the flag refuses before anything is created.
  new_case t11-continuation rows-t11c
  mkdir -p "$SCRATCH"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    2026-11-02T00:00:00Z launch rows-prior claude "$CWD_DIR" workspace:7001 - 7001 workspace - - - - \
    >"$SCRATCH/seat-lifecycle.tsv"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    2026-11-02T00:00:00Z ROLL claude claude-opus-5 high "$CWD_DIR" "$BRIEF" workspace:7001 7001 launched - - \
    >"$SCRATCH/launch-ledger.tsv"
  printf 'seat packet\n' >"$SCRATCH/handoff-rows-prior.txt"
  RC=0
  HOME="$CASE/home" CWD_SLUG="$CWD_SLUG" CMUX_LOG="$CMUX_LOG" STUB_LOG="$STUB_LOG" \
    PGREP_STATE="$PGREP_STATE" CLAUDE_SEAT_SESSION_FILE="$CLAUDE_SEAT_SESSION_FILE" \
    ROWS_PS_MODE_FILE="$ROWS_PS_MODE_FILE" ROWS_SEAT_PID_FILE="$ROWS_SEAT_PID_FILE" \
    ROWS_LAUNCH_LEDGER="$SCRATCH/launch-ledger.tsv" CMUX_WS_UUID="$WS_UUID" CMUX_WS_NAME=rows-t11c \
    LAUNCH_SEAT_PS="$FAKE_PS" LAUNCH_SEAT_ROW_ITEM="$STUB" LEDGER_DB="$DB" \
    python3 "$BOUND" 90 -- \
    "$LAUNCH" --kind continuation --harness claude --model claude-opus-5 --cwd "$CWD_DIR" \
    --brief "$SCRATCH/handoff-rows-prior.txt" --scratch "$SCRATCH" --name rows-t11c --rows AA1 \
    --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" --no-census --ready-timeout 2 >"$CASE/out" 2>"$CASE/err" || RC=$?
  OUT=$(cat "$CASE/out"); ERR=$(cat "$CASE/err")
  assert_eq 2 "$RC" "T11 a continuation with --rows exits 2"
  assert_eq launch_seat_rows_continuation "$ERR" "T11 a continuation with --rows refuses by name"
  assert_eq 0 "$(stub_calls)" "T11 a continuation makes no row-item call"
fi

# --- T12: the holder is this launch alone (<name>@<session>) -------------------------------

if want t12; then
  # Same ledger, same name, a second scratch (the first scratch's lifecycle
  # would refuse the name): the first launch's live claim is another
  # holder's, so the relaunch refuses before anything is created.
  new_case t12 rows-t12
  printf 'ROWS: AA1\n' >"$BRIEF"
  launch
  assert_eq 0 "$RC" "T12 first launch exits 0"
  first_field2=$(ready_field2)
  assert_eq "claimed rows-t12@$first_field2" "$(view "$DB" AA1 status)" "T12 the first launch holds AA1 as name@session"
  events=$(view "$DB" AA1 total)
  finish_watcher
  SCRATCH="$CASE/scratch-2"; : >"$CLAUDE_SEAT_SESSION_FILE"; : >"$PGREP_STATE"; : >"$STUB_LOG"; : >"$CMUX_LOG"
  start_dummy
  launch
  assert_refused_before_creation "launch_seat_rows_claim_refused AA1 claim row_item_held" "T12 a same-name launch from another scratch"
  assert_eq "claimed rows-t12@$first_field2" "$(view "$DB" AA1 status)" "T12 the first launch's claim stands"
  assert_eq "$events" "$(view "$DB" AA1 total)" "T12 the refused relaunch writes no ledger event"
  assert_eq "$first_field2" "$(view "$DB" AA1 sessions)" "T12 the refused relaunch links no session"

  # A live claim under the bare name (another holder whose label is the
  # name alone): preflight refuses it too.
  new_case t12b rows-t12b
  mint "$DB" AA1
  LEDGER_DB="$DB" "$ROW_ITEM" claim AA1 --seat rows-t12b --harness fixture --agent fixture >/dev/null
  printf 'ROWS: AA1\n' >"$BRIEF"
  events=$(view "$DB" AA1 total)
  launch
  assert_refused_before_creation "launch_seat_rows_claim_refused AA1 claim row_item_held" "T12 (b) a live claim under the bare name"
  assert_eq "claimed rows-t12b" "$(view "$DB" AA1 status)" "T12 (b) the bare-name claim stands"
  assert_eq "$events" "$(view "$DB" AA1 total)" "T12 (b) writes no ledger event"

  # The same holder appears between preflight and the write point: the write
  # point refuses, stops the seat, and runs no release at all.
  new_case t12c rows-t12c
  mint "$DB" AA1
  printf 'ROWS: AA1\n' >"$BRIEF"
  STUB_RACE_ID=AA1 STUB_RACE_HOLDER=rows-t12c launch
  sleep 0.5
  assert_eq 2 "$RC" "T12 (c) a same-name claim taken before the write point exits 2"
  assert_has "$ERR" "launch_seat_rows_claim_refused AA1 claim row_item_held" "T12 (c) the write point refuses on the same-name holder"
  assert_has "$ERR" "LAUNCH-REFUSED workspace-closed" "T12 (c) closes the workspace"
  assert_eq "claimed rows-t12c" "$(view "$DB" AA1 status)" "T12 (c) the other holder's claim is never released"
  assert_eq "" "$(grep '^release ' "$STUB_LOG")" "T12 (c) runs no release call"
  assert_not_has "$ERR" "row-released" "T12 (c) releases nothing"
  assert_not_has "$ERR" "MANUAL RELEASE:" "T12 (c) names no id another holder owns"
  if alive; then fail "T12 (c) the seat was stopped"; else pass "T12 (c) the seat was stopped"; fi
fi

# --- T16 (R1-R18, N1-N5): a write-point refusal never releases a claim ---------------------

# A refusal at the write point never releases this launch's claims, whatever
# the stop observed: no unprivileged read proves every descendant of the seat
# gone. Each id this launch may hold gets a HELD line with its one-line reason
# and a MANUAL RELEASE line that names this launch's <name>@<session> label
# alone. The reason is `seat still running` unless the stop observed the seat's
# tracked tree gone.
held_reason() { printf '%s\n' "$ERR" | sed -n "s/^HELD: $1 holder=[^ ]* (\(.*\))\$/\1/p"; }
GONE_REASON="seat pid and tracked tree observed gone; a detached descendant cannot be ruled out"
RUNNING_REASON="seat still running"

manual_release_line() { printf '%s\n' "$ERR" | grep "^MANUAL RELEASE: .* release $1 " | sed 's/^MANUAL RELEASE: //'; }
relaunch_line() { printf '%s\n' "$ERR" | grep '^RELAUNCH: '; }
release_calls() { grep -c '^release ' "$STUB_LOG" | tr -d ' '; }

# A scratch copy of the toolkit (scripts and skills/launch-seat copied, every
# other entry linked) for the cases that need the launcher or its runner
# changed at one point.
rel_kit() {
  local entry base
  KIT="$CASE/kit"
  mkdir -p "$KIT/skills"
  cp -R "$ROOT/scripts" "$KIT/scripts"
  cp "$ROOT/guard-paths.json" "$KIT/guard-paths.json"
  cp -R "$ROOT/guard-paths.d" "$KIT/guard-paths.d"
  cp -R "$ROOT/skills/launch-seat" "$KIT/skills/launch-seat"
  for entry in "$ROOT"/*; do
    base=${entry##*/}
    case "$base" in scripts|skills|guard-paths.json|guard-paths.d) ;; *) ln -s "$entry" "$KIT/$base" ;; esac
  done
  for entry in "$ROOT/skills"/*; do
    base=${entry##*/}
    [ "$base" = launch-seat ] || ln -s "$entry" "$KIT/skills/$base"
  done
}

# R1, R6, R7: AA1 is claimed under this launch's label, then another holder
# takes BB2 before the write point reaches it; the seat stops cleanly and is
# observed gone, and AA1 is still held, never released.
if want t16 || want r1; then
  new_case r1 rows-r1
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" launch
  sleep 0.5
  field2=$(ready_field2)
  holder="rows-r1@$field2"
  assert_eq 2 "$RC" "R1 exits 2"
  assert_has "$ERR" "launch_seat_rows_claim_refused BB2 claim row_item_held" "R1 the refusal token is BB2's claim refusal"
  if alive; then fail "R1 the seat was stopped"; else pass "R1 the seat was stopped"; fi
  assert_eq 0 "$(release_calls)" "R1 no release is attempted after the seat is observed gone"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R1 AA1 stays claimed by this launch's label"
  assert_not_has "$ERR" "row-released" "R1 reports nothing released"
  assert_eq "$GONE_REASON" "$(held_reason AA1)" "R1 the HELD reason for AA1 is observed gone"
  r1_manual=$(manual_release_line AA1)
  assert_has "$r1_manual" "release AA1 --db $DB --from $holder --to launch-refused --harness launch-seat --agent rows-r1" \
    "R1 the MANUAL RELEASE line names --db and this launch's label"
  assert_eq "claimed $OTHER_HOLDER" "$(view "$DB" BB2 status)" "R1 the other holder's claim on BB2 is untouched"
  assert_eq "RELAUNCH: the label rows-r1 stays reserved in $SCRATCH; rows still held: AA1; once the seat is gone, run each MANUAL RELEASE line above, then relaunch under a new --name" \
    "$(relaunch_line)" "R1 the RELAUNCH line names AA1 and its MANUAL RELEASE recovery"
  assert_has "$ERR" "LAUNCH-REFUSED workspace-closed" "R1 closes the workspace"
  held_at=$(printf '%s\n' "$ERR" | grep -n '^HELD: AA1 ' | head -1 | cut -d: -f1)
  closed_at=$(printf '%s\n' "$ERR" | grep -n 'workspace-closed' | head -1 | cut -d: -f1)
  if [ -n "$held_at" ] && [ -n "$closed_at" ] && [ "$held_at" -lt "$closed_at" ]; then
    pass "R1 the HELD line comes before the workspace close"
  else
    fail "R1 the HELD line comes before the workspace close"
  fi
  # R6: BB2 (the refusing id, conclusively another holder's) is never named.
  assert_not_has "$ERR" "HELD: BB2" "R6 no HELD line for BB2"
  assert_not_has "$ERR" "release BB2" "R6 no MANUAL RELEASE line for BB2"
  # R7: no release argv at all, so none can name another label.
  assert_eq "" "$(grep '^release ' "$STUB_LOG")" "R7 no release argv is run"

  # R10: after the printed MANUAL RELEASE line runs, a relaunch under a new
  # name with the same ROWS passes preflight for AA1 and refuses on BB2, which
  # the other holder keeps.
  r10_rc=0
  env -u LEDGER_DB STUB_LOG="$CASE/manual.log" bash -c "$r1_manual" >/dev/null 2>&1 || r10_rc=$?
  assert_eq 0 "$r10_rc" "R10 the printed AA1 line runs"
  assert_eq "open -" "$(view "$DB" AA1 status)" "R10 the printed AA1 line releases AA1"
  NAME=rows-r10; SCRATCH="$CASE/scratch-r10"
  : >"$CLAUDE_SEAT_SESSION_FILE"; : >"$PGREP_STATE"; : >"$STUB_LOG"; : >"$CMUX_LOG"; : >"$ROWS_PS_MODE_FILE"
  start_dummy
  launch
  assert_refused_before_creation "launch_seat_rows_claim_refused BB2 claim row_item_held" "R10 a relaunch after R1's manual release"
  assert_not_has "$ERR" "AA1 claim row_item_held" "R10 preflight passes for the manually released AA1"
fi

# R2: as R1, but the identity gate fails (the seat answers a foreign session).
if want t16 || want r2; then
  new_case r2 rows-r2
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" STUB_PS_MODE_AT_WRITE=foreign launch
  sleep 0.5
  field2=$(ready_field2)
  holder="rows-r2@$field2"
  assert_eq 2 "$RC" "R2 exits 2"
  assert_has "$ERR" "launch_seat_rows_claim_refused BB2 claim row_item_held" "R2 the refusal token is BB2's claim refusal"
  if alive; then pass "R2 the seat pid is still alive (no signal)"; else fail "R2 the seat pid is still alive (no signal)"; fi
  assert_eq 0 "$(release_calls)" "R2 no release is attempted"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R2 AA1 stays claimed by this launch's label"
  assert_has "$ERR" "HELD: AA1 holder=$holder (seat still running)" "R2 prints HELD for AA1 with the running reason"
  line=$(manual_release_line AA1)
  assert_has "$line" "release AA1 --db $DB --from $holder --to launch-refused --harness launch-seat --agent rows-r2" "R2 the MANUAL RELEASE line names --db and this launch's label"
  assert_not_has "$ERR" "HELD: BB2" "R2 no HELD line for BB2 (its row_item_held is conclusive)"
  assert_not_has "$ERR" "release BB2" "R2 no MANUAL RELEASE line for BB2"
  assert_eq "RELAUNCH: the label rows-r2 stays reserved in $SCRATCH; rows still held: AA1; once the seat is gone, run each MANUAL RELEASE line above, then relaunch under a new --name" \
    "$(relaunch_line)" "R2 the RELAUNCH line names AA1 and its MANUAL RELEASE recovery"
  assert_not_has "$(relaunch_line)" "$SCRATCH; relaunch under a new --name" "R2 the RELAUNCH line gives no plain relaunch advice"
  held_at=$(printf '%s\n' "$ERR" | grep -n '^MANUAL RELEASE:' | head -1 | cut -d: -f1)
  relaunch_at=$(printf '%s\n' "$ERR" | grep -n '^RELAUNCH:' | head -1 | cut -d: -f1)
  if [ -n "$held_at" ] && [ -n "$relaunch_at" ] && [ "$held_at" -lt "$relaunch_at" ]; then
    pass "R2 the MANUAL RELEASE line comes before RELAUNCH"
  else
    fail "R2 the MANUAL RELEASE line comes before RELAUNCH"
  fi
  # The printed line works from a shell where LEDGER_DB is unset.
  manual_rc=0
  env -u LEDGER_DB STUB_LOG="$CASE/manual.log" bash -c "$line" >/dev/null 2>&1 || manual_rc=$?
  assert_eq 0 "$manual_rc" "R2 the printed AA1 line runs with LEDGER_DB unset"
  assert_eq "open -" "$(view "$DB" AA1 status)" "R2 the printed AA1 line releases AA1"
  assert_eq "claimed $OTHER_HOLDER" "$(view "$DB" BB2 status)" "R2 BB2 stays the other holder's"
fi

# R3: as R1, but the exit is not proven within the stop's bounds: the
# identity gate holds and the pid answers present after SIGTERM and SIGKILL.
if want t16 || want r3; then
  new_case r3 rows-r3 ignore-term
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" STUB_PS_MODE_AT_WRITE=stuck launch
  sleep 0.5
  field2=$(ready_field2)
  holder="rows-r3@$field2"
  assert_eq 2 "$RC" "R3 exits 2"
  assert_has "$ERR" "BB2 claim row_item_held" "R3 the refusal token is BB2's claim refusal"
  if alive; then fail "R3 SIGKILL reached the seat (its exit was then not seen)"; else pass "R3 SIGKILL reached the seat (its exit was then not seen)"; fi
  assert_eq 0 "$(release_calls)" "R3 no release is attempted"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R3 AA1 stays claimed by this launch's label"
  assert_has "$ERR" "HELD: AA1 holder=$holder" "R3 prints HELD for AA1"
  assert_eq "$RUNNING_REASON" "$(held_reason AA1)" "R3 the HELD reason is seat still running"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder" "R3 prints the MANUAL RELEASE line for AA1"
  assert_not_has "$ERR" "HELD: BB2" "R3 no HELD line for BB2"
  assert_has "$(relaunch_line)" "; rows still held: AA1; once the seat is gone, run each MANUAL RELEASE line above, then relaunch under a new --name" "R3 the RELAUNCH line names AA1 and its MANUAL RELEASE recovery"
fi

# R12: as R1, but the seat exits on its own during the refusal, before the
# first identity gate. An absent pid there is not a proven exit (the recorded
# pid can be a wrapper whose seat child outlives it), so the gate fails, no
# signal or release follows, and AA1 stays held with its MANUAL RELEASE line.
if want t16 || want r12; then
  new_case r12 rows-r12
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" STUB_SEAT_EXIT_AT_WRITE=1 launch
  sleep 0.5
  holder="rows-r12@$(ready_field2)"
  assert_eq 2 "$RC" "R12 exits 2"
  assert_has "$ERR" "launch_seat_rows_claim_refused BB2 claim row_item_held" "R12 the refusal token is BB2's claim refusal"
  if alive; then fail "R12 the seat exited before the stop"; else pass "R12 the seat exited before the stop"; fi
  assert_eq 0 "$(release_calls)" "R12 no release is attempted: an absent pid at the first gate is not a proven exit"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R12 AA1 stays claimed by this launch's label"
  assert_not_has "$ERR" "row-released id=AA1" "R12 AA1 is not reported released"
  assert_has "$ERR" "HELD: AA1 holder=$holder (seat still running)" "R12 prints HELD for AA1 with the running reason"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder --to launch-refused --harness launch-seat --agent rows-r12" \
    "R12 the MANUAL RELEASE line names --db and this launch's label"
  assert_not_has "$ERR" "HELD: BB2" "R12 no HELD line for BB2"
  assert_eq "claimed $OTHER_HOLDER" "$(view "$DB" BB2 status)" "R12 the other holder's claim on BB2 is untouched"
  assert_eq "RELAUNCH: the label rows-r12 stays reserved in $SCRATCH; rows still held: AA1; once the seat is gone, run each MANUAL RELEASE line above, then relaunch under a new --name" \
    "$(relaunch_line)" "R12 the RELAUNCH line names AA1 and its MANUAL RELEASE recovery"
fi

# R13: as R1, but the recorded seat pid is a wrapper that dies on SIGTERM
# while its child keeps running (a sandboxed seat whose Claude child outlives
# its codex wrapper). The child was in the tree snapshot and still reads
# present, so the HELD reason is seat still running (N5).
if want t16 || want r13; then
  new_case r13 rows-r13 wrapper
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" launch
  sleep 0.5
  holder="rows-r13@$(ready_field2)"
  assert_eq 2 "$RC" "R13 exits 2"
  assert_has "$ERR" "launch_seat_rows_claim_refused BB2 claim row_item_held" "R13 the refusal token is BB2's claim refusal"
  if alive; then fail "R13 SIGTERM ended the wrapper"; else pass "R13 SIGTERM ended the wrapper"; fi
  if child_alive; then pass "R13 the wrapper's child outlived it (no signal to a descendant)"; else fail "R13 the wrapper's child outlived it (no signal to a descendant)"; fi
  assert_eq 0 "$(release_calls)" "R13 no release is attempted while the child lives"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R13 AA1 stays claimed by this launch's label"
  assert_not_has "$ERR" "row-released id=AA1" "R13 AA1 is not reported released"
  assert_has "$ERR" "HELD: AA1 holder=$holder" "R13 prints HELD for AA1"
  assert_eq "$RUNNING_REASON" "$(held_reason AA1)" "R13 (N5) the HELD reason is seat still running"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder --to launch-refused --harness launch-seat --agent rows-r13" \
    "R13 the MANUAL RELEASE line names --db and this launch's label"
  assert_eq "RELAUNCH: the label rows-r13 stays reserved in $SCRATCH; rows still held: AA1; once the seat is gone, run each MANUAL RELEASE line above, then relaunch under a new --name" \
    "$(relaunch_line)" "R13 the RELAUNCH line names AA1 and its MANUAL RELEASE recovery"
  assert_not_has "$(relaunch_line)" "$SCRATCH; relaunch under a new --name" "R13 the RELAUNCH line gives no plain relaunch advice"
  kill -KILL "$(cat "$CASE/seat-child.pid")" 2>/dev/null
fi

# R14 (N2): as R13, but the wrapper kills and reaps its child on SIGTERM:
# the whole tracked tree is observed gone, and AA1 is still held, with the
# observed-gone reason and its MANUAL RELEASE line.
if want t16 || want r14 || want n2; then
  new_case r14 rows-r14 wrapper-forward
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" launch
  sleep 0.5
  holder="rows-r14@$(ready_field2)"
  assert_eq 2 "$RC" "R14 exits 2"
  assert_has "$ERR" "launch_seat_rows_claim_refused BB2 claim row_item_held" "R14 the refusal token is BB2's claim refusal"
  if alive; then fail "R14 the wrapper was stopped"; else pass "R14 the wrapper was stopped"; fi
  if child_alive; then fail "R14 the wrapper's child is gone"; else pass "R14 the wrapper's child is gone"; fi
  assert_eq 0 "$(release_calls)" "N2 no release is attempted after the tree is observed gone"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "N2 AA1 stays claimed by this launch's label"
  assert_not_has "$ERR" "row-released" "N2 reports nothing released"
  assert_eq "$GONE_REASON" "$(held_reason AA1)" "N2 the HELD reason for AA1 is observed gone"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder --to launch-refused --harness launch-seat --agent rows-r14" \
    "N2 the MANUAL RELEASE line names --db and this launch's label"
  assert_eq "RELAUNCH: the label rows-r14 stays reserved in $SCRATCH; rows still held: AA1; once the seat is gone, run each MANUAL RELEASE line above, then relaunch under a new --name" \
    "$(relaunch_line)" "N2 the RELAUNCH line names AA1 and its MANUAL RELEASE recovery"
fi

# R15: as R1 (a plain seat that ends on SIGTERM), but the process-table
# snapshot fails: the stop still signals as before, yet with no tree read the
# seat is never observed gone, so the HELD reason is seat still running (N5).
if want t16 || want r15; then
  new_case r15 rows-r15
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" STUB_PS_MODE_AT_WRITE=tree-fail launch
  sleep 0.5
  holder="rows-r15@$(ready_field2)"
  assert_eq 2 "$RC" "R15 exits 2"
  assert_has "$ERR" "launch_seat_rows_claim_refused BB2 claim row_item_held" "R15 the refusal token is BB2's claim refusal"
  if alive; then fail "R15 the seat was still signalled and stopped"; else pass "R15 the seat was still signalled and stopped"; fi
  assert_eq 0 "$(release_calls)" "R15 no release is attempted without a tree snapshot"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R15 AA1 stays claimed by this launch's label"
  assert_has "$ERR" "HELD: AA1 holder=$holder" "R15 prints HELD for AA1"
  assert_eq "$RUNNING_REASON" "$(held_reason AA1)" "R15 (N5) the HELD reason is seat still running"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder" "R15 prints the MANUAL RELEASE line for AA1"
fi

# R16: as R14 (the whole tree really goes), but every ps read of the child's
# pid fails with output: an unknown state is not absent, so the HELD reason is
# seat still running (N5).
if want t16 || want r16; then
  new_case r16 rows-r16 wrapper-forward
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" STUB_PS_MODE_AT_WRITE=child-unknown launch
  sleep 0.5
  holder="rows-r16@$(ready_field2)"
  assert_eq 2 "$RC" "R16 exits 2"
  if child_alive; then fail "R16 the wrapper's child is really gone"; else pass "R16 the wrapper's child is really gone"; fi
  assert_eq 0 "$(release_calls)" "R16 no release is attempted on an unknown descendant read"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R16 AA1 stays claimed by this launch's label"
  assert_has "$ERR" "HELD: AA1 holder=$holder" "R16 prints HELD for AA1"
  assert_eq "$RUNNING_REASON" "$(held_reason AA1)" "R16 (N5) the HELD reason is seat still running"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder" "R16 prints the MANUAL RELEASE line for AA1"
fi

# R17: as R1, but the seat's SIGTERM handler forks a child after the tree
# snapshot and then exits, so every pid the snapshot recorded reads absent
# while the late child runs on. The child is still in the seat's process
# group, so the HELD reason is seat still running.
if want t16 || want r17; then
  new_case r17 rows-r17 late-fork
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" launch
  sleep 0.5
  [ ! -s "$CASE/seat-late.pid" ] || cat "$CASE/seat-late.pid" >>"$DUMMIES"
  holder="rows-r17@$(ready_field2)"
  assert_eq 2 "$RC" "R17 exits 2"
  assert_has "$ERR" "launch_seat_rows_claim_refused BB2 claim row_item_held" "R17 the refusal token is BB2's claim refusal"
  if alive; then fail "R17 the recorded seat pid exited on SIGTERM"; else pass "R17 the recorded seat pid exited on SIGTERM"; fi
  if late_alive; then pass "R17 the child forked after the snapshot is still running"; else fail "R17 the child forked after the snapshot is still running"; fi
  assert_eq 0 "$(release_calls)" "R17 no release is attempted while the late child lives"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R17 AA1 stays claimed by this launch's label"
  assert_not_has "$ERR" "row-released id=AA1" "R17 AA1 is not reported released"
  assert_has "$ERR" "HELD: AA1 holder=$holder (seat still running)" "R17 prints HELD for AA1 with the running reason"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder --to launch-refused --harness launch-seat --agent rows-r17" \
    "R17 the MANUAL RELEASE line names --db and this launch's label"
  assert_eq "RELAUNCH: the label rows-r17 stays reserved in $SCRATCH; rows still held: AA1; once the seat is gone, run each MANUAL RELEASE line above, then relaunch under a new --name" \
    "$(relaunch_line)" "R17 the RELAUNCH line names AA1 and its MANUAL RELEASE recovery"
  [ ! -s "$CASE/seat-late.pid" ] || kill -KILL "$(cat "$CASE/seat-late.pid")" 2>/dev/null
fi

# R18: as R1 (a plain seat that ends on SIGTERM, its whole tree really gone),
# but the process-table read after the stop fails: a failed group read is
# never observed gone, so the HELD reason is seat still running (N5).
if want t16 || want r18; then
  new_case r18 rows-r18
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" STUB_PS_MODE_AT_WRITE=group-fail launch
  sleep 0.5
  holder="rows-r18@$(ready_field2)"
  assert_eq 2 "$RC" "R18 exits 2"
  if [ -e "$ROWS_PS_MODE_FILE.table-read" ]; then pass "R18 the pre-signal snapshot was read"; else fail "R18 the pre-signal snapshot was read"; fi
  if alive; then fail "R18 the seat was signalled and stopped"; else pass "R18 the seat was signalled and stopped"; fi
  assert_eq 0 "$(release_calls)" "R18 no release is attempted when the group read fails"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R18 AA1 stays claimed by this launch's label"
  assert_has "$ERR" "HELD: AA1 holder=$holder" "R18 prints HELD for AA1"
  assert_eq "$RUNNING_REASON" "$(held_reason AA1)" "R18 (N5) the HELD reason is seat still running"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder" "R18 prints the MANUAL RELEASE line for AA1"
fi

# N1: the seat's SIGTERM handler starts a child in a new session (setsid) and
# then exits, so the child is in no pid tree or process group the launcher
# recorded, and the tracked tree reads gone while it runs. cmux asks for
# confirmation on close. AA1 stays claimed by this launch's label, nothing is
# released, the close is never forced, and HELD plus MANUAL RELEASE name AA1.
if want t16 || want n1; then
  new_case n1 rows-n1 setsid-fork
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" CMUX_CLOSE_CONFIRM=1 launch
  sleep 0.5
  [ ! -s "$CASE/seat-late.pid" ] || cat "$CASE/seat-late.pid" >>"$DUMMIES"
  holder="rows-n1@$(ready_field2)"
  CLOSES=$(awk -F '\t' '$2 == "close-workspace" { print $0 }' "$CMUX_LOG")
  assert_eq 2 "$RC" "N1 exits 2"
  assert_has "$ERR" "launch_seat_rows_claim_refused_workspace_leftover BB2 claim row_item_held" "N1 refuses as a leftover with BB2's claim refusal"
  if alive; then fail "N1 the recorded seat pid exited on SIGTERM"; else pass "N1 the recorded seat pid exited on SIGTERM"; fi
  if late_alive; then pass "N1 the setsid child is still running"; else fail "N1 the setsid child is still running"; fi
  assert_eq 0 "$(release_calls)" "N1 no release is attempted"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "N1 AA1 stays claimed by this launch's label"
  assert_not_has "$ERR" "row-released" "N1 reports nothing released"
  assert_not_has "$CLOSES" "--force" "N1 never forces the close"
  assert_has "$ERR" "HELD: AA1 holder=$holder" "N1 prints HELD for AA1"
  assert_eq "$GONE_REASON" "$(held_reason AA1)" "N1 the HELD reason is observed gone (the setsid child is the descendant it cannot rule out)"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder --to launch-refused --harness launch-seat --agent rows-n1" \
    "N1 the MANUAL RELEASE line names --db and this launch's label"
  assert_has "$(relaunch_line)" "; rows still held: AA1; once the seat is gone, run each MANUAL RELEASE line above, then relaunch under a new --name" "N1 the RELAUNCH line names AA1 and its MANUAL RELEASE recovery"
  [ ! -s "$CASE/seat-late.pid" ] || kill -KILL "$(cat "$CASE/seat-late.pid")" 2>/dev/null
fi

# N4: as R1 (a plain seat that ends on SIGTERM, its whole tree really gone),
# but every process-table read exits 0 with one line whose pgid is not a
# number: an unparsable read is never observed gone.
if want t16 || want n4; then
  new_case n4 rows-n4
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" STUB_PS_MODE_AT_WRITE=table-malformed launch
  sleep 0.5
  holder="rows-n4@$(ready_field2)"
  assert_eq 2 "$RC" "N4 exits 2"
  if alive; then fail "N4 the seat was signalled and stopped"; else pass "N4 the seat was signalled and stopped"; fi
  assert_eq 0 "$(release_calls)" "N4 no release is attempted"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "N4 AA1 stays claimed by this launch's label"
  assert_eq "$RUNNING_REASON" "$(held_reason AA1)" "N4 the HELD reason after a malformed process-table line is seat still running"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder" "N4 prints the MANUAL RELEASE line for AA1"
fi

# R4: AA1's claim is written, then the runner's bound ends the call (fail -
# timeout); the seat is stopped and observed gone, and the write-ambiguous AA1
# is still held, never released.
if want t16 || want r4; then
  new_case r4 rows-r4
  mint "$DB" AA1
  printf 'ROWS: AA1\n' >"$BRIEF"
  STUB_HANG_ID=AA1 LAUNCH_SEAT_ROW_ITEM_TIMEOUT=3 launch
  sleep 0.5
  holder="rows-r4@$(ready_field2)"
  assert_eq 2 "$RC" "R4 exits 2"
  assert_has "$ERR" "launch_seat_rows_claim_refused AA1 claim timeout" "R4 refuses on the timed-out claim"
  if alive; then fail "R4 the seat was stopped"; else pass "R4 the seat was stopped"; fi
  assert_eq 0 "$(release_calls)" "R4 no release is attempted"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R4 AA1 (written, reported failed) stays claimed by this launch's label"
  assert_eq "$GONE_REASON" "$(held_reason AA1)" "R4 the HELD reason for AA1 is observed gone"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder" "R4 prints the MANUAL RELEASE line for AA1"
fi

# R5: as R1, but AA1's release would fail: no release runs, so there is no
# release finding, and AA1 is held with its MANUAL RELEASE line.
if want t16 || want r5; then
  new_case r5 rows-r5
  mint "$DB" AA1; mint "$DB" BB2
  printf 'ROWS: AA1, BB2\n' >"$BRIEF"
  STUB_RACE_ID=BB2 STUB_RACE_HOLDER="$OTHER_HOLDER" STUB_RELEASE_FAIL_ID=AA1 launch
  sleep 0.5
  holder="rows-r5@$(ready_field2)"
  assert_eq 2 "$RC" "R5 exits 2, the original refusal's exit code"
  assert_has "$ERR" "launch_seat_rows_claim_refused BB2 claim row_item_held" "R5 the refusal token is the original BB2 claim refusal"
  assert_eq 0 "$(release_calls)" "R5 no release is attempted"
  assert_not_has "$ERR" "launch_seat_items_finding AA1 release" "R5 names no release finding"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder --to launch-refused" "R5 prints the MANUAL RELEASE line for AA1"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R5 AA1 stays held"
  assert_not_has "$ERR" "row-released" "R5 reports nothing released"
  assert_has "$(relaunch_line)" "; rows still held: AA1; once the seat is gone, run each MANUAL RELEASE line above, then relaunch under a new --name" "R5 the RELAUNCH line names AA1 and its MANUAL RELEASE recovery"
fi

# R8: the session_mismatch refusal before any claim (forced in a scratch copy
# of the launcher whose session check fails): nothing attempted, nothing
# released, no hint.
if want t16 || want r8; then
  new_case r8 rows-r8
  mint "$DB" AA1
  printf 'ROWS: AA1\n' >"$BRIEF"
  rel_kit
  # The kit's reader refuses a linked guard folder, so the kit holds a real one.
  if [ -d "$KIT/guard-paths.d" ] && [ ! -L "$KIT/guard-paths.d" ]; then
    pass "R8 the kit's guard folder is a real directory"
  else
    fail "R8 the kit's guard folder is a real directory"
  fi
  python3 - "$KIT/scripts/launch-seat.sh" <<'PY'
import sys
path = sys.argv[1]
text = open(path, encoding="utf-8").read()
old = '  [ -n "$ready_session" ] && [ "$ready_session" = "$session_id" ] ||\n    refuse_claimed_launch'
assert text.count(old) == 1, "session check anchor"
open(path, "w", encoding="utf-8").write(text.replace(old, '  false ||\n    refuse_claimed_launch'))
PY
  CASE_LAUNCH="$KIT/scripts/launch-seat.sh" launch
  sleep 0.5
  assert_eq 2 "$RC" "R8 exits 2"
  assert_has "$ERR" "launch_seat_rows_claim_refused AA1 claim session_mismatch" "R8 refuses session_mismatch"
  if alive; then fail "R8 the seat was stopped (a proven exit)"; else pass "R8 the seat was stopped (a proven exit)"; fi
  assert_eq 0 "$(release_calls)" "R8 makes no release call"
  assert_not_has "$ERR" "HELD:" "R8 prints no HELD line"
  assert_not_has "$ERR" "MANUAL RELEASE:" "R8 prints no MANUAL RELEASE line"
  assert_eq "open -" "$(view "$DB" AA1 status)" "R8 AA1 was never claimed"
fi

# R9: a launch with no ROWS line runs no row-item call and prints none of the
# release lines.
if want t16 || want r9; then
  new_case r9 rows-r9
  launch
  assert_eq 0 "$RC" "R9 a launch with no ROWS line exits 0"
  assert_eq 0 "$(stub_calls)" "R9 makes no row-item call"
  for line in "HELD:" "MANUAL RELEASE:" "row-released" "RELAUNCH:" "rows still held"; do
    assert_not_has "$ERR" "$line" "R9 prints no [$line]"
  done
  finish_watcher
fi

# R11: AA1's claim is written and then times out (as R4), and the identity
# gate fails: a write-ambiguous claim counts as maybe held.
if want t16 || want r11; then
  new_case r11 rows-r11
  mint "$DB" AA1
  printf 'ROWS: AA1\n' >"$BRIEF"
  STUB_HANG_ID=AA1 STUB_PS_MODE_AT_WRITE=foreign LAUNCH_SEAT_ROW_ITEM_TIMEOUT=3 launch
  sleep 0.5
  holder="rows-r11@$(ready_field2)"
  assert_eq 2 "$RC" "R11 exits 2"
  assert_has "$ERR" "AA1 claim timeout" "R11 refuses on the timed-out claim"
  assert_eq 0 "$(release_calls)" "R11 nothing is released"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R11 AA1 stays claimed by this launch's label"
  assert_has "$ERR" "HELD: AA1 holder=$holder" "R11 prints HELD for the write-ambiguous AA1"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder" "R11 prints the MANUAL RELEASE line for AA1"
fi

# R11e: as R11, but AA1's claim answers exit 2 (row_item_ledger_failed) after
# the ledger wrote it: exit 2 is write-ambiguous too, so AA1 is maybe held.
if want t16 || want r11e; then
  new_case r11e rows-r11e
  mint "$DB" AA1
  printf 'ROWS: AA1\n' >"$BRIEF"
  STUB_FAIL2_ID=AA1 STUB_PS_MODE_AT_WRITE=foreign launch
  sleep 0.5
  holder="rows-r11e@$(ready_field2)"
  assert_eq 2 "$RC" "R11e exits 2"
  assert_has "$ERR" "AA1 claim row_item_ledger_failed" "R11e refuses on the exit-2 claim"
  assert_eq 0 "$(release_calls)" "R11e nothing is released"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R11e AA1 stays claimed by this launch's label"
  assert_has "$ERR" "HELD: AA1 holder=$holder" "R11e prints HELD for the exit-2 AA1"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder" "R11e prints the MANUAL RELEASE line for AA1"
fi

# R11u: as R11, but the runner reports the timed-out claim's group unreaped
# (fail - timeout_unreaped), through a scratch copy of the runner that runs
# the real one and replaces that one verdict.
if want t16 || want r11u; then
  new_case r11u rows-r11u
  mint "$DB" AA1
  printf 'ROWS: AA1\n' >"$BRIEF"
  rel_kit
  cat >"$KIT/skills/launch-seat/launch_rows.py" <<PY
#!/usr/bin/env python3
import subprocess, sys
args = sys.argv[1:]
proc = subprocess.run([sys.executable, "-I", "$ROOT/skills/launch-seat/launch_rows.py", *args],
                      capture_output=True, text=True)
sys.stderr.write(proc.stderr)
rest = args[args.index("--") + 1:] if args[:1] == ["run"] and "--" in args else []
if rest[:2] == ["claim", "AA1"] and "--check" not in rest:
    sys.stdout.write("fail - timeout_unreaped\n")
    raise SystemExit(0)
sys.stdout.write(proc.stdout)
raise SystemExit(proc.returncode)
PY
  STUB_PS_MODE_AT_WRITE=foreign CASE_LAUNCH="$KIT/scripts/launch-seat.sh" launch
  sleep 0.5
  holder="rows-r11u@$(ready_field2)"
  assert_eq 2 "$RC" "R11u exits 2"
  assert_has "$ERR" "AA1 claim timeout_unreaped" "R11u refuses on the unreaped claim"
  assert_eq 0 "$(release_calls)" "R11u nothing is released"
  assert_eq "claimed $holder" "$(view "$DB" AA1 status)" "R11u AA1 stays claimed by this launch's label"
  assert_has "$ERR" "HELD: AA1 holder=$holder" "R11u prints HELD for the write-ambiguous AA1"
  assert_has "$(manual_release_line AA1)" "release AA1 --db $DB --from $holder" "R11u prints the MANUAL RELEASE line for AA1"
fi

# --- T13 (i) and R10: the brief is read without following a link ---------------------

if want t13; then
  new_case t13-symlink rows-t13
  printf 'ROWS: AA1\n' >"$CASE/real-brief.md"
  ln -s "$CASE/real-brief.md" "$CASE/link-brief.md"
  CASE_BRIEF="$CASE/link-brief.md" launch
  assert_refused_before_creation launch_seat_rows_brief_unsafe "T13 (i) a symlinked brief with a ROWS line"
  assert_eq 0 "$(stub_calls)" "T13 (i) makes no row-item call"

  new_case t13-symlink-plain rows-t13
  ln -s "$BRIEF" "$CASE/link-brief.md"
  CASE_BRIEF="$CASE/link-brief.md" launch
  assert_refused_before_creation launch_seat_rows_brief_unsafe "R10 a symlinked brief with no ROWS line"

  new_case t13-directory rows-t13
  mkdir -p "$CASE/dir-brief.md"; printf 'x\n' >"$CASE/dir-brief.md/inside"
  CASE_BRIEF="$CASE/dir-brief.md" launch
  assert_refused_before_creation launch_seat_rows_brief_unsafe "R10 a directory brief"

  new_case t13-unopenable rows-t13
  chmod 000 "$BRIEF"
  launch
  chmod 600 "$BRIEF"
  assert_refused_before_creation launch_seat_rows_brief_unsafe "R10 an unopenable brief"
fi

# --- T14: the ledger file ------------------------------------------------------------------

if want t14; then
  new_case t14-symlink rows-t14
  printf 'ROWS: AA1\n' >"$BRIEF"
  mint "$CASE/victim.db" AA1
  victim_sha=$(sha "$CASE/victim.db"); victim_mtime=$(mtime "$CASE/victim.db")
  ln -s "$CASE/victim.db" "$DB"
  launch
  assert_refused_before_creation "launch_seat_rows_claim_refused AA1 claim row_item_read_failed" "T14 (i) a symlinked LEDGER_DB"
  assert_eq "$victim_sha $victim_mtime" "$(sha "$CASE/victim.db") $(mtime "$CASE/victim.db")" "T14 (i) the victim is unchanged"

  new_case t14-fifo rows-t14
  printf 'ROWS: AA1\n' >"$BRIEF"
  mkfifo "$DB"
  started=$(date +%s)
  LAUNCH_BOUND=20 launch
  assert_refused_before_creation "launch_seat_rows_claim_refused AA1 claim row_item_read_failed" "T14 (ii) a FIFO LEDGER_DB"
  if [ $(( $(date +%s) - started )) -lt 20 ]; then pass "T14 (ii) inside the bound"; else fail "T14 (ii) inside the bound"; fi

  new_case t14-fifo-reader rows-t14
  printf 'ROWS: AA1\n' >"$BRIEF"
  mkfifo "$DB"
  started=$(date +%s)
  STUB_PLAN=fifo-reader LAUNCH_SEAT_ROW_ITEM_TIMEOUT=2 LAUNCH_BOUND=20 launch
  assert_refused_before_creation "launch_seat_rows_claim_refused AA1 claim timeout" "T14 (ii) a helper blocked on the FIFO"
  if [ $(( $(date +%s) - started )) -lt 20 ]; then pass "T14 (ii) the blocked helper ends inside the bound"; else fail "T14 (ii) the blocked helper ends inside the bound"; fi

  new_case t14-directory rows-t14
  printf 'ROWS: AA1\n' >"$BRIEF"
  mkdir -p "$DB"
  launch
  assert_refused_before_creation "launch_seat_rows_claim_refused AA1 claim row_item_read_failed" "T14 (iii) a directory LEDGER_DB"

  new_case t14-swap rows-t14
  printf 'ROWS: AA1\n' >"$BRIEF"
  mint "$DB" AA1
  cp "$DB" "$CASE/victim.db"
  victim_sha=$(sha "$CASE/victim.db"); victim_mtime=$(mtime "$CASE/victim.db")
  STUB_PLAN=swap-at-write STUB_VICTIM="$CASE/victim.db" launch
  assert_eq 2 "$RC" "T14 (iv) a swap after preflight exits 2"
  assert_has "$ERR" "launch_seat_rows_claim_refused AA1 claim row_item_read_failed" "T14 (iv) the write point refuses"
  assert_has "$ERR" "LAUNCH-REFUSED workspace-closed" "T14 (iv) the workspace is closed"
  assert_eq "$victim_sha $victim_mtime" "$(sha "$CASE/victim.db") $(mtime "$CASE/victim.db")" "T14 (iv) the victim is unchanged"
fi

# --- T15 (ii): the helper itself -------------------------------------------------------------

kit_copy() {  # a scratch copy of the launcher with its own skills/launch-seat
  KIT="$CASE/kit"
  mkdir -p "$KIT/scripts" "$KIT/skills/launch-seat"
  cp "$ROOT/scripts/launch-seat.sh" "$ROOT/scripts/model-selection.sh" "$ROOT/scripts/model-identity.sh" "$ROOT/scripts/cmux-calls.sh" "$KIT/scripts/"
  cp -R "$ROOT/scripts/lib" "$KIT/scripts/lib"
}
kit_launch() {
  RC=0
  HOME="$CASE/home" LAUNCH_SEAT_ROW_ITEM="$STUB" STUB_LOG="$STUB_LOG" LEDGER_DB="$DB" \
    "$KIT/scripts/launch-seat.sh" --kind CHART --harness claude --model "$MODEL" --cwd "$CWD_DIR" \
    --brief "$BRIEF" --scratch "$SCRATCH" --name "$NAME" --cmux "$FAKE_CMUX" --pgrep "$FAKE_PGREP" \
    --no-census >"$CASE/out" 2>"$CASE/err" || RC=$?
  OUT=$(cat "$CASE/out"); ERR=$(cat "$CASE/err")
}

if want t15; then
  new_case t15-symlink rows-t15
  printf 'ROWS: AA1\n' >"$BRIEF"
  kit_copy
  ln -s "$ROOT/skills/launch-seat/launch_rows.py" "$KIT/skills/launch-seat/launch_rows.py"
  kit_launch
  assert_eq 2 "$RC" "T15 (ii) a symlinked helper exits 2"
  assert_eq launch_seat_rows_helper_missing "$ERR" "T15 (ii) a symlinked helper refuses by name"
  if [ ! -e "$SCRATCH" ]; then pass "T15 (ii) creates nothing"; else fail "T15 (ii) created the scratch"; fi

  new_case t15-missing rows-t15
  kit_copy
  kit_launch
  assert_eq launch_seat_rows_helper_missing "$ERR" "T15 (ii) a missing helper refuses by name"

  reply_index=0
  for reply in 'exit 5' 'printf "bad id!\\n"' 'printf "launch_seat_rows_unknown\\n" >&2; exit 2' 'printf "x\\n"; exit 3'; do
    reply_index=$((reply_index + 1))
    new_case "t15-parse-$reply_index" rows-t15
    kit_copy
    printf '#!/usr/bin/env python3\nimport os, sys\nos.system(%s)\n' "$(python3 -c 'import json, sys; print(json.dumps(sys.argv[1]))' "$reply")" \
      >"$KIT/skills/launch-seat/launch_rows.py"
    case "$reply" in
      'exit 5') printf 'raise SystemExit(5)\n' >>"$KIT/skills/launch-seat/launch_rows.py" ;;
      *'exit 2') printf 'raise SystemExit(2)\n' >>"$KIT/skills/launch-seat/launch_rows.py" ;;
      *'exit 3') printf 'raise SystemExit(3)\n' >>"$KIT/skills/launch-seat/launch_rows.py" ;;
    esac
    kit_launch
    case "$reply" in
      *'exit 3') assert_eq launch_seat_rows_brief_unsafe "$ERR" "T15 helper exit 3 is the unsafe-brief refusal" ;;
      *) assert_eq launch_seat_rows_parse_failed "$ERR" "T15 helper reply [$reply] is a parse failure" ;;
    esac
    assert_eq 2 "$RC" "T15 helper reply [$reply] exits 2"
  done
fi

# --- P1-P11: an unsent launch pointer (LAUNCH-SEAT-POINTER-UNSENT1) ----------
#
# The fake cmux's pointer mode (see the fake) fails the first pointer text send
# or its Enter. The launcher never retries: a launch is complete only when cmux
# acknowledged its own pointer text send and its Enter on the first try. On a
# live seat the launch records pointer_unsent and prints the recovery lines;
# from then on every cmux action targets the recorded workspace UUID. A Claude
# seat arms its watcher by that UUID; an OMP seat is never armed.

# Every pane send from the first pointer send on, in order: `pointer` (the
# pointer text), `watch` (the watch-pointer line), `other`, `enter` (any key).
pane_sends() {
  awk -F '\t' '
    $2 == "send" && $NF ~ /^Read / { seen = 1 }
    !seen { next }
    $2 == "send" { printf "%s%s", sep, ($NF ~ /^Read / ? "pointer" : ($NF ~ /^Watcher scratch:/ ? "watch" : "other")); sep = " " }
    $2 == "send-key" { printf "%senter", sep; sep = " " }
    END { print "" }' "$CMUX_LOG"
}
# The pointer text this launch tried to send (its first pointer send).
pointer_text() { awk -F '\t' '$2 == "send" && $NF ~ /^Read / { print $NF; exit }' "$CMUX_LOG"; }
ledger_statuses() { awk -F '\t' '{ printf "%s%s", (NR > 1 ? " " : ""), $10 }' "$SCRATCH/launch-ledger.tsv"; }
lifecycle_events() { awk -F '\t' -v n="$NAME" '$3 == n { printf "%s%s", sep, $2; sep = " " } END { print "" }' "$SCRATCH/seat-lifecycle.tsv"; }
# The cmux calls after the failed pointer step (fault: send, the pointer text
# send; enter, the Enter after it) that name a ref (any field equal to it).
calls_naming_after_fault() {  # <fault> <ref>
  awk -F '\t' -v fault="$1" -v ref="$2" '
    started { for (i = 2; i <= NF; i++) if ($i == ref) { n++; break } ; next }
    $2 == "send" && $NF ~ /^Read / { if (fault == "send") started = 1; else waiting = 1; next }
    waiting && $2 == "send-key" { started = 1 }
    END { print n + 0 }' "$CMUX_LOG"
}
# The exact watch-pointer line the success path sends.
expected_watch_pointer() {
  printf 'Watcher scratch: %s/watch-%s. Poll WRAP, STOP, done.txt, and ask-*.md there. Lane-scratch asks at %s or one direct non-watch-* subdirectory are also surfaced; reply beside each ask.' \
    "$SCRATCH" "$NAME" "$SCRATCH"
  printf ' To be woken by a context-growth warning, wait for one in the background. Stop this wait before your packet final. Run this now, and again after each warning it prints: python3 %s/watch-%s/wait-reply.py %s/watch-%s --growth-warn %s/handoff-%s.txt' \
    "$SCRATCH" "$NAME" "$SCRATCH" "$NAME" "$SCRATCH" "$NAME"
}
# Waits (at most 30 s) for the armed watcher's first pane scan to finish.
wait_watch_scan() {
  local waited=0
  while [ ! -s "$SCRATCH/watch-$NAME/.pane-status" ] && [ "$waited" -lt 300 ]; do
    sleep 0.1
    waited=$((waited + 1))
  done
  [ -s "$SCRATCH/watch-$NAME/.pane-status" ]
}
# No printed line is a runnable cmux send, and nothing claims LAUNCHED.
assert_no_runnable_send() {
  assert_not_has "$ERR" "Run by hand" "$1 prints no by-hand send"
  assert_not_has "$ERR" "$FAKE_CMUX send" "$1 prints no cmux send command"
  assert_not_has "$ERR" " send --workspace" "$1 prints no send command line"
  assert_not_has "$ERR" " send-key " "$1 prints no send-key command line"
  assert_not_has "$OUT" LAUNCHED "$1 prints no LAUNCHED"
  if [ ! -e "$SCRATCH/workspace.txt" ]; then pass "$1 writes no workspace.txt"; else fail "$1 wrote workspace.txt"; fi
  assert_eq 0 "$(awk -F '\t' '$2 == "close-workspace" { n++ } END { print n + 0 }' "$CMUX_LOG")" "$1 keeps the workspace"
}

# The Claude failure path with the watcher armed by UUID: exit 3 ending
# launch_seat_launch_incomplete, exactly the pane sends named, pointer_unsent,
# POINTER-TEXT, INSPECT-PANE after "Socket closed before reply" or any failed
# Enter, SENDMESSAGE, WATCH-POINTER with the exact watch pointer, and no cmux
# call after the fault on the short ref.
assert_claude_unsent() {  # <label> <pane sends> <inspect: yes|no> <fault: send|enter>
  local label="$1" sends="$2" inspect="$3" fault="$4" pointer
  pointer=$(pointer_text)
  assert_eq 3 "$RC" "$label exits 3"
  assert_eq launch_seat_launch_incomplete "$(printf '%s\n' "$ERR" | tail -1)" "$label ends launch_seat_launch_incomplete"
  assert_eq "$sends" "$(pane_sends)" "$label sends exactly [$sends] into the pane"
  assert_eq "launched pointer_unsent" "$(ledger_statuses)" "$label records launched then pointer_unsent"
  assert_eq "launch watch" "$(lifecycle_events)" "$label keeps its launch row and adds one watch row"
  if [ -s "$SCRATCH/watch-$NAME/watcher.ready" ]; then pass "$label arms the watcher"; else fail "$label arms the watcher"; fi
  if [ -n "$pointer" ]; then pass "$label tried a pointer send"; else fail "$label tried a pointer send"; fi
  assert_has "$ERR" $'\n'"POINTER-TEXT: $pointer"$'\n' "$label prints the exact pointer text"
  assert_has "$ERR" $'\n'"SENDMESSAGE: $NAME " "$label names the seat to send it to with SendMessage"
  assert_has "$ERR" $'\n'"WATCH-POINTER: $(expected_watch_pointer)"$'\n' "$label prints the exact watch pointer"
  assert_not_has "$ERR" "RE-ARM:" "$label prints no re-arm instruction"
  assert_no_runnable_send "$label"
  if [ "$inspect" = yes ]; then
    assert_has "$ERR" $'\n'"INSPECT-PANE: workspace_uuid=$WS_UUID " "$label names the pane to inspect by its UUID"
  else
    assert_not_has "$ERR" "INSPECT-PANE" "$label prints no INSPECT-PANE"
  fi
  if wait_watch_scan; then pass "$label watcher scans the pane"; else fail "$label watcher scans the pane"; fi
  assert_eq 0 "$(calls_naming_after_fault "$fault" workspace:42)" "$label names the short ref in no cmux call after the fault"
  if [ "$(calls_naming_after_fault "$fault" "$WS_UUID")" -ge 1 ]; then
    pass "$label watcher reads the pane by its UUID"
  else
    fail "$label watcher reads the pane by its UUID"
  fi
  finish_watcher
}

# The OMP failure path: no watcher, the re-arm instruction, POINTER-TEXT and
# INSPECT-PANE after "Socket closed before reply" or any failed Enter, no
# SENDMESSAGE, no WATCH-POINTER, pointer_unsent, exit 3.
assert_omp_unsent() {  # <label> <pane sends> <inspect: yes|no> <fault: send|enter>
  local label="$1" sends="$2" inspect="$3" fault="$4" pointer
  pointer=$(pointer_text)
  assert_eq 3 "$RC" "$label exits 3"
  assert_eq launch_seat_launch_incomplete "$(printf '%s\n' "$ERR" | tail -1)" "$label ends launch_seat_launch_incomplete"
  assert_eq "$sends" "$(pane_sends)" "$label sends exactly [$sends] into the pane"
  assert_eq "launched pointer_unsent" "$(ledger_statuses)" "$label records launched then pointer_unsent"
  assert_eq "launch" "$(lifecycle_events)" "$label keeps its launch row and adds no watch row"
  if [ ! -e "$SCRATCH/watch-$NAME/watcher.ready" ]; then pass "$label arms no watcher"; else fail "$label armed a watcher"; fi
  assert_has "$ERR" "WATCH-UNARMED live pid=" "$label prints the re-arm instruction"
  if [ -n "$pointer" ]; then pass "$label tried a pointer send"; else fail "$label tried a pointer send"; fi
  assert_has "$ERR" $'\n'"POINTER-TEXT: $pointer"$'\n' "$label prints the exact pointer text"
  assert_not_has "$ERR" "SENDMESSAGE" "$label prints no SENDMESSAGE"
  assert_not_has "$ERR" "WATCH-POINTER" "$label prints no WATCH-POINTER"
  assert_no_runnable_send "$label"
  if [ "$inspect" = yes ]; then
    assert_has "$ERR" $'\n'"INSPECT-PANE: workspace_uuid=$WS_UUID " "$label names the pane to inspect by its UUID"
  else
    assert_not_has "$ERR" "INSPECT-PANE" "$label prints no INSPECT-PANE"
  fi
  assert_eq 0 "$(calls_naming_after_fault "$fault" workspace:42)" "$label names the short ref in no cmux call after the fault"
}

# The Claude failure path with no watcher: the recovery lines, the re-arm
# instruction by the recorded UUID in place of WATCH-POINTER, an unarmed
# status after pointer_unsent, and launch_seat_launch_incomplete last.
assert_claude_unarmed() {  # <label> <pane sends> <unarmed status> <fault: send|enter>
  local label="$1" sends="$2" unarmed="$3" fault="$4" pointer rearm
  pointer=$(pointer_text)
  rearm=$(printf '%s\n' "$ERR" | grep '^RE-ARM: ' | head -1)
  assert_eq 2 "$RC" "$label exits 2"
  assert_has "$ERR" $'\n'"launch_seat_watch_unarmed"$'\n' "$label refuses launch_seat_watch_unarmed"
  assert_eq launch_seat_launch_incomplete "$(printf '%s\n' "$ERR" | tail -1)" "$label ends launch_seat_launch_incomplete"
  assert_eq "$sends" "$(pane_sends)" "$label sends exactly [$sends] into the pane"
  assert_eq "launched pointer_unsent $unarmed" "$(ledger_statuses)" "$label keeps pointer_unsent and records $unarmed"
  assert_eq "launch watch-unarmed" "$(lifecycle_events)" "$label records no watch row"
  if [ ! -e "$SCRATCH/watch-$NAME/watcher.ready" ]; then pass "$label reports no armed watcher"; else fail "$label reports an armed watcher"; fi
  assert_has "$ERR" $'\n'"POINTER-TEXT: $pointer"$'\n' "$label prints the exact pointer text"
  assert_has "$ERR" $'\n'"INSPECT-PANE: workspace_uuid=$WS_UUID " "$label names the pane to inspect by its UUID"
  assert_has "$ERR" $'\n'"SENDMESSAGE: $NAME " "$label names the seat to send it to with SendMessage"
  assert_not_has "$ERR" "WATCH-POINTER" "$label prints no WATCH-POINTER"
  assert_has "$rearm" " --workspace $WS_UUID" "$label re-arms by the recorded workspace UUID"
  assert_not_has "$rearm" "workspace:42" "$label re-arm instruction never names the short ref"
  assert_no_runnable_send "$label"
  assert_eq 0 "$(calls_naming_after_fault "$fault" workspace:42)" "$label names the short ref in no cmux call after the fault"
}

OMP_ARGV="omp --cwd $CWD_DIR --model $OMP_MODEL --thinking high"
omp_case() {  # <case>
  new_case "$1" "lpu-$1"
  OMP_SID=12345678-1234-4abc-8def-000000000951
  SEAT_ARGV=$OMP_ARGV
}

# P1: the first pointer send fails "Socket closed before reply" with nothing
# typed: no second send of any kind. Red: retry the send after a socket-closed
# failure.
if want p1; then
  new_case p1 lpu-p1
  CMUX_POINTER_SEND=closed launch
  assert_claude_unsent P1 pointer yes send
  assert_has "$ERR" "DENIED at send-pointer. POINTER-UNSENT:" "P1 names the failed step"
fi

# P2: the first send types the pointer into the input line, then closes: no
# Enter. And the text is acknowledged but its Enter closes the socket: exactly
# one Enter, the failed one. Red: send Enter after a failed text send; retry
# the Enter.
if want p2; then
  new_case p2 lpu-p2
  CMUX_POINTER_SEND=typed-closed launch
  assert_claude_unsent "P2 (typed, then closed)" pointer yes send

  new_case p2-enter lpu-p2e
  CMUX_POINTER_ENTER=closed launch
  assert_claude_unsent "P2 (Enter closed)" "pointer enter" yes enter
  assert_has "$ERR" "DENIED at enter-pointer. POINTER-UNSENT:" "P2 (Enter closed) names the failed Enter"
fi

# P3: a concurrent retire hands the short ref to another workspace after the
# UUID re-resolution: every later cmux action (the watcher's reads included)
# names the recorded UUID, and nothing reaches the replacement. Red: target
# $ws after re-resolution.
if want p3; then
  new_case p3 lpu-p3
  CMUX_POINTER_SEND=closed CMUX_LISTING_AFTER_FAULT=reassigned launch
  assert_claude_unsent P3 pointer yes send
  assert_eq 0 "$(awk -F '\t' -v u="$OTHER_WS_UUID" '{ for (i = 2; i <= NF; i++) if ($i == u) n++ } END { print n + 0 }' "$CMUX_LOG")" \
    "P3 no cmux call names the replacement workspace"
fi

# P4: a failure with any other stderr on a live seat, on the text send and on
# an acknowledged text's Enter (exactly one Enter attempt), takes the failure
# path; and the same on OMP. A failed text send prints no INSPECT-PANE; a
# failed Enter does, since the input line holds the acknowledged text. Red:
# print INSPECT-PANE on any failure; drop it after a failed Enter.
if want p4; then
  new_case p4 lpu-p4
  CMUX_POINTER_SEND=other launch
  assert_claude_unsent "P4 (other error)" pointer no send
  assert_has "$ERR" "SENDMESSAGE: lpu-p4 (send this seat the POINTER-TEXT text with SendMessage)" "P4 prints the plain SENDMESSAGE"

  new_case p4-enter lpu-p4e
  CMUX_POINTER_ENTER=other launch
  assert_claude_unsent "P4 (Enter, other error)" "pointer enter" yes enter
  assert_not_has "$ERR" "Run by hand" "P4 (Enter, other error) does not keep the old DENIED path"
  assert_has "$ERR" "SENDMESSAGE: lpu-p4e (the full pointer may sit typed but unsubmitted in the input line; if INSPECT-PANE cannot show it was submitted, submit or resend the POINTER-TEXT text with SendMessage, never send nothing)" \
    "P4 (Enter, other error) calls out an unsubmitted pointer"
  assert_has "$ERR" "INSPECT-PANE: workspace_uuid=$WS_UUID read the pane first; the full pointer may sit typed but unsubmitted in the input line; if the pane cannot show it was submitted, treat it as unsent and submit or resend the POINTER-TEXT text (never send nothing; this line is not itself a send)" \
    "P4 (Enter, other error) INSPECT-PANE calls out an unsubmitted pointer"

  omp_case p4-omp
  CMUX_POINTER_SEND=other omp_launch
  assert_omp_unsent "P4 (omp, other error)" pointer no send

  omp_case p4-omp-enter
  CMUX_POINTER_ENTER=other omp_launch
  assert_omp_unsent "P4 (omp, Enter other error)" "pointer enter" yes enter
  assert_has "$ERR" "INSPECT-PANE: workspace_uuid=$WS_UUID read the pane first; the full pointer may sit typed but unsubmitted in the input line; if the pane cannot show it was submitted, treat it as unsent and submit or resend the POINTER-TEXT text (never send nothing; this line is not itself a send)" \
    "P4 (omp, Enter other error) INSPECT-PANE calls out an unsubmitted pointer"
fi

# P5: the recorded UUID resolves to another short ref, does not resolve, or
# was never recorded: no further cmux action on the old ref, no watcher,
# pointer_unsent and the unarmed failure output. Red: arm the watcher on $ws
# without re-resolving.
if want p5; then
  new_case p5 lpu-p5
  CMUX_POINTER_SEND=closed CMUX_LISTING_AFTER_FAULT=moved launch
  assert_claude_unarmed "P5 (moved)" pointer watch_unarmed_unverified send

  new_case p5-gone lpu-p5g
  CMUX_POINTER_SEND=closed CMUX_LISTING_AFTER_FAULT=gone launch
  assert_claude_unarmed "P5 (gone)" pointer watch_unarmed_unverified send

  new_case p5-unrecorded lpu-p5u
  CMUX_POINTER_SEND=closed CMUX_UUID_UNRECORDED=1 launch
  assert_eq 2 "$RC" "P5 (unrecorded) exits 2"
  assert_eq launch_seat_launch_incomplete "$(printf '%s\n' "$ERR" | tail -1)" "P5 (unrecorded) ends launch_seat_launch_incomplete"
  assert_eq pointer "$(pane_sends)" "P5 (unrecorded) sends nothing more into the pane"
  assert_eq "launched pointer_unsent watch_unarmed_unverified" "$(ledger_statuses)" "P5 (unrecorded) keeps pointer_unsent"
  if [ ! -e "$SCRATCH/watch-$NAME/watcher.ready" ]; then pass "P5 (unrecorded) arms no watcher"; else fail "P5 (unrecorded) armed a watcher"; fi
  assert_has "$ERR" "INSPECT-PANE: workspace_uuid=- " "P5 (unrecorded) says no UUID was recorded"
  assert_has "$ERR" "workspace_uuid=- resolve the workspace UUID before re-arming" "P5 (unrecorded) prints no re-arm on the short ref"
  assert_not_has "$ERR" "RE-ARM:" "P5 (unrecorded) prints no RE-ARM command"
  assert_no_runnable_send "P5 (unrecorded)"
  assert_eq 0 "$(calls_naming_after_fault send workspace:42)" "P5 (unrecorded) names the short ref in no cmux call after the fault"

  # The seat dies after the UUID re-resolution, before its watcher arms: the
  # dead seat's workspace is closed by the recorded UUID, never the short ref.
  new_case p5-died lpu-p5d
  CMUX_POINTER_SEND=closed CMUX_LISTING_AFTER_FAULT=die launch
  assert_eq 2 "$RC" "P5 (dies after re-resolution) exits 2"
  assert_eq launch_seat_launch_incomplete "$(printf '%s\n' "$ERR" | tail -1)" "P5 (dies after re-resolution) ends launch_seat_launch_incomplete"
  assert_eq pointer "$(pane_sends)" "P5 (dies after re-resolution) sends nothing more into the pane"
  assert_eq "launched pointer_unsent watch_unarmed" "$(ledger_statuses)" "P5 (dies after re-resolution) records the dead seat unarmed"
  assert_eq "close-workspace --workspace $WS_UUID" \
    "$(awk -F '\t' '$2 == "close-workspace" { print $2, $3, $4 }' "$CMUX_LOG")" \
    "P5 (dies after re-resolution) closes the workspace by its UUID"
  assert_has "$ERR" "WATCH-UNARMED workspace-closed workspace=$WS_UUID" "P5 (dies after re-resolution) names the closed workspace by its UUID"
  assert_eq 0 "$(calls_naming_after_fault send workspace:42)" "P5 (dies after re-resolution) names the short ref in no cmux call after the fault"

  # The same after an earlier, dead launch used the short ref: the recorded
  # UUID names this launch's workspace alone, so the earlier use does not stop
  # the close. Red: count the short ref's launched rows on the UUID close.
  new_case p5-died-reused lpu-p5r
  mkdir -p "$SCRATCH"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    2026-11-02T00:00:00Z launch lpu-p5-prior claude "$CWD_DIR" workspace:42 - 1 workspace - - - - \
    >"$SCRATCH/seat-lifecycle.tsv"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    2026-11-02T00:00:00Z CHART claude "$MODEL" medium "$CWD_DIR" "$BRIEF" workspace:42 1 launched - - \
    2026-11-02T00:00:01Z CHART claude "$MODEL" medium "$CWD_DIR" "$BRIEF" workspace:42 1 launch_refused - - \
    >"$SCRATCH/launch-ledger.tsv"
  CMUX_POINTER_SEND=closed CMUX_LISTING_AFTER_FAULT=die launch
  assert_eq 2 "$RC" "P5 (dies, short ref reused) exits 2"
  assert_eq "launched launch_refused launched pointer_unsent watch_unarmed" "$(ledger_statuses)" \
    "P5 (dies, short ref reused) records the dead seat unarmed after the earlier launch"
  assert_eq "close-workspace --workspace $WS_UUID" \
    "$(awk -F '\t' '$2 == "close-workspace" { print $2, $3, $4 }' "$CMUX_LOG")" \
    "P5 (dies, short ref reused) closes the workspace once, by its UUID"
  assert_has "$ERR" "WATCH-UNARMED workspace-closed workspace=$WS_UUID" "P5 (dies, short ref reused) names the closed workspace by its UUID"
  assert_not_has "$ERR" launch_seat_watch_unarmed_workspace_leftover "P5 (dies, short ref reused) leaves no workspace behind"
  assert_not_has "$ERR" "MANUAL CLOSE" "P5 (dies, short ref reused) asks for no manual close"
fi

# P6: after pointer_unsent no pane send of any kind happens, the watch-pointer
# send included; WATCH-POINTER carries exactly the text it would have sent.
# Red: let the watch-pointer send run on pointer_unsent; print a different
# watch pointer.
if want p6; then
  new_case p6 lpu-p6
  CMUX_POINTER_SEND=closed launch
  assert_eq pointer "$(pane_sends)" "P6 sends no watch pointer into the pane"
  assert_eq 0 "$(awk -F '\t' '$2 == "send" && $NF ~ /^Watcher scratch:/ { n++ } END { print n + 0 }' "$CMUX_LOG")" "P6 makes no watch-pointer send"
  assert_eq "WATCH-POINTER: $(expected_watch_pointer)" "$(printf '%s\n' "$ERR" | grep '^WATCH-POINTER: ')" "P6 prints exactly the watch pointer the send would have carried"
  assert_claude_unsent P6 pointer yes send
fi

# P7: the OMP harness after a socket-closed failure, on the text send and on
# its Enter: no arm, POINTER-TEXT, INSPECT-PANE, no runnable send. Red: take
# the Claude arm path on OMP; print a cmux send command.
if want p7; then
  omp_case p7
  CMUX_POINTER_SEND=closed omp_launch
  assert_omp_unsent "P7 (omp, closed)" pointer yes send

  omp_case p7-enter
  CMUX_POINTER_ENTER=closed omp_launch
  assert_omp_unsent "P7 (omp, Enter closed)" "pointer enter" yes enter
fi

# P8: the seat dies at the socket-closed fault: no further send, today's
# DENIED, launch_refused, the workspace closed. Red: drop the live-seat
# condition.
if want p8; then
  new_case p8 lpu-p8
  CMUX_POINTER_SEND=closed-die launch
  assert_eq 3 "$RC" "P8 exits 3"
  assert_eq pointer "$(pane_sends)" "P8 sends nothing after the failed pointer send"
  assert_has "$ERR" "DENIED at send-pointer. Run by hand:" "P8 prints today's dead-seat DENIED"
  assert_eq "launched launch_refused" "$(ledger_statuses)" "P8 records launched then launch_refused"
  assert_has "$ERR" "LAUNCH-REFUSED workspace-closed workspace=workspace:42" "P8 closes the workspace"
  assert_eq launch_seat_launch_incomplete "$(printf '%s\n' "$ERR" | tail -1)" "P8 ends launch_seat_launch_incomplete"
  assert_not_has "$ERR" POINTER-TEXT "P8 prints no POINTER-TEXT"
  assert_not_has "$(ledger_statuses)" pointer_unsent "P8 records no pointer_unsent"
  if [ ! -e "$SCRATCH/watch-$NAME/watcher.ready" ]; then pass "P8 arms no watcher"; else fail "P8 armed a watcher"; fi
fi

# P9: a clean first send and Enter: a complete launch, unchanged. Red: mark
# every launch pointer_unsent.
if want p9; then
  new_case p9 lpu-p9
  launch
  p9_failures_before=${FAILURES-}
  assert_eq 0 "$RC" "P9 a clean pointer send completes the launch"
  assert_has "$OUT" "LAUNCHED workspace:42" "P9 prints LAUNCHED"
  p9_sends=$(pane_sends)
  assert_eq "pointer enter watch enter" "$p9_sends" "P9 sends the pointer, its Enter, then the watch pointer"
  p9_statuses=$(ledger_statuses)
  assert_eq launched "$p9_statuses" "P9 records no pointer_unsent"
  assert_not_has "$ERR" launch_seat_launch_incomplete "P9 is not incomplete"
  assert_not_has "$ERR" POINTER-TEXT "P9 prints no POINTER-TEXT"
  assert_not_has "$ERR" WATCH-POINTER "P9 prints no WATCH-POINTER"
  if ! [[ $p9_failures_before =~ ^[0-9]+$ ]] || [ "$p9_failures_before" != "${FAILURES-}" ]; then
    printf 'DIAG P9 exit: %s\n' "$RC"
    printf '%s\n' "$ERR" | sed 's/^/DIAG P9 stderr: /'
    printf '%s\n' "$OUT" | sed 's/^/DIAG P9 stdout: /'
    printf 'DIAG P9 ledger_statuses: %s\n' "$p9_statuses"
    printf 'DIAG P9 pane_sends: %s\n' "$p9_sends"
    for p9_file in "$SCRATCH/watch-$NAME"/watcher.{out,ready}; do
      if [ -f "$p9_file" ]; then
        head -n 200 "$p9_file" 2>&1 | awk -v label="${p9_file##*/}" '
          { printf "DIAG P9 %s: %s\n", label, $0 }
          END { if (!NR) printf "DIAG P9 %s: (empty)\n", label }'
      fi
    done
  fi
  finish_watcher
fi

# P10: the pointer send fails (socket closed) and the watcher arm then fails:
# pointer_unsent stays, watch_unarmed_seat_live is recorded (the seat's
# transcript grows), the recovery lines and the re-arm instruction by the
# recorded UUID are printed, no WATCH-POINTER. Red: report the watcher armed
# after a failed arm; print the re-arm instruction with the short ref.
if want p10; then
  new_case p10 lpu-p10
  # A detach that starts no watcher; the seat's transcript grows meanwhile.
  P10_DETACH="$CASE/detach-no-watcher"
  printf '%s\n' '#!/usr/bin/env bash' \
    'printf "{}\n" >>"$HOME/.claude/projects/$CWD_SLUG/fixture.jsonl"' 'exit 0' >"$P10_DETACH"
  chmod +x "$P10_DETACH"
  CMUX_POINTER_SEND=closed LAUNCH_SEAT_DETACH_WATCHER="$P10_DETACH" launch
  assert_claude_unarmed P10 pointer watch_unarmed_seat_live send
fi

# P11 (the launcher's half; the watcher's is in test_watch_pane_prompt.py):
# `watch --help` names both target forms --workspace accepts. Red: list the
# short ref alone.
if want p11; then
  P11_HELP=$("$LAUNCH" watch --help 2>&1)
  assert_has "$P11_HELP" "[--workspace workspace:<id>|<workspace-uuid>]" "P11 watch --help lists the workspace UUID target form"
fi

# --- D: a continuation moves its packet's ITEMS ------------------------------------
#
# The predecessor rows-prior launched in this scratch as a ROLL seat. Unless
# PRED_WATCH says otherwise, its `watch` row after its `launch` row records
# session PRED_SID, so its rows are held as rows-prior@PRED_SID. The successor is
# the case's own name; its packet is handoff-rows-prior.txt. PRED_WATCH=none
# leaves no `watch` row; PRED_WATCH=before puts the only one above the launch.
PRED_SID=aaaaaaaa-1111-4222-8333-444444444444
PRED_HOLDER=rows-prior@$PRED_SID
THIRD_HOLDER=rows-third@cccccccc-1111-4222-8333-444444444444

cont_case() {  # <case> <successor name> <packet line>
  local launch_row watch_row
  new_case "$1" "$2"
  mkdir -p "$SCRATCH"
  launch_row="$(printf '%s\t' 2026-11-02T00:00:00Z launch rows-prior claude "$CWD_DIR" workspace:7001 - 7001 workspace - - -)-"
  watch_row="$(printf '%s\t' 2026-11-02T00:00:01Z watch rows-prior claude "$CWD_DIR" - "$PRED_SID" 7002 "$SCRATCH/watch-rows-prior" - - 1)2"
  case "${PRED_WATCH:-after}" in
    after) printf '%s\n%s\n' "$launch_row" "$watch_row" ;;
    none) printf '%s\n' "$launch_row" ;;
    before) printf '%s\n%s\n' "$watch_row" "$launch_row" ;;
  esac >"$SCRATCH/seat-lifecycle.tsv"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    2026-11-02T00:00:00Z ROLL claude "$MODEL" high "$CWD_DIR" "$BRIEF" workspace:7001 7001 launched - - \
    >"$SCRATCH/launch-ledger.tsv"
  PACKET="$SCRATCH/handoff-rows-prior.txt"
  printf '# Handoff\n\n%s\n\nprose\n' "$3" >"$PACKET"
}

# One continuation launch of the case's successor from its packet.
cont_launch() {
  RC=0
  HOME="$CASE/home" CWD_SLUG="$CWD_SLUG" CMUX_LOG="$CMUX_LOG" STUB_LOG="$STUB_LOG" \
    PGREP_STATE="$PGREP_STATE" CLAUDE_SEAT_SESSION_FILE="$CLAUDE_SEAT_SESSION_FILE" \
    ROWS_PS_MODE_FILE="$ROWS_PS_MODE_FILE" ROWS_SEAT_PID_FILE="$ROWS_SEAT_PID_FILE" \
    ROWS_LAUNCH_LEDGER="$SCRATCH/launch-ledger.tsv" \
    CMUX_WS_UUID="$WS_UUID" CMUX_WS_NAME="$NAME" LAUNCH_SEAT_PS="$FAKE_PS" \
    LAUNCH_SEAT_ROW_ITEM="$STUB" LEDGER_DB="${CASE_DB-$DB}" \
    LAUNCH_SEAT_BIRTH_GRACE_SECONDS=1 LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS=1 \
    python3 "$BOUND" "${LAUNCH_BOUND:-90}" -- \
    "$LAUNCH" --kind continuation --harness claude --model "$MODEL" --cwd "$CWD_DIR" \
    --brief "$PACKET" --scratch "$SCRATCH" --name "$NAME" --cmux "$FAKE_CMUX" \
    --pgrep "$FAKE_PGREP" --no-census --ready-timeout 2 "$@" \
    >"$CASE/out" 2>"$CASE/err" || RC=$?
  OUT=$(cat "$CASE/out"); ERR=$(cat "$CASE/err")
}

# An item minted and claimed under a holder, by the fixture.
seed_claim() {
  mint "$DB" "$1"
  LEDGER_DB="$DB" "$ROW_ITEM" claim "$1" --seat "$2" --ttl 43200 --harness fixture --agent fixture >/dev/null
}

# D1-D5, D14: one packet, four rows. X1 (a status, which is no authority) is
# the predecessor's; X2 a third seat's; X3 absent; X4 open. Red: release only,
# with no claim after it (D1); take --from from the item's current holder (D2);
# pass the predecessor as the actor (D3); skip the mint (D4); refuse the launch
# on a release refusal (D5); skip an item with a status (D14).
if want d1 || want d2 || want d3 || want d4 || want d5 || want d14; then
  cont_case d1 rows-d1 'ITEMS: X1 (done), X2 (in review, waiting), X3, X4'
  seed_claim X1 "$PRED_HOLDER"
  seed_claim X2 "$THIRD_HOLDER"
  mint "$DB" X4
  d1_x2_events=$(view "$DB" X2 count)
  cont_launch
  d1_holder="rows-d1@$(ready_field2)"
  assert_eq 0 "$RC" "D1 the continuation exits 0"
  assert_has "$OUT" "LAUNCHED workspace:42" "D1 the continuation launches"
  assert_eq "claimed $d1_holder" "$(view "$DB" X1 status)" "D1/D14 X1 ends held by the successor"
  assert_eq "released from $PRED_HOLDER for $d1_holder" "$(view "$DB" X1 released)" \
    "D1 X1 was released from the predecessor's watch-session label"
  assert_eq rows-d1 "$(view "$DB" X1 actors)" "D3 every event the move wrote on X1 has the successor as actor"
  assert_eq "claimed $THIRD_HOLDER" "$(view "$DB" X2 status)" "D2 X2 stays held by the third seat"
  assert_eq "$d1_x2_events" "$(view "$DB" X2 count)" "D2 no event is written on X2"
  assert_has "$ERR" "launch_seat_rows_continuation_unmoved X2 claim row_item_held" "D2 X2 is one named finding"
  assert_eq "claimed $d1_holder" "$(view "$DB" X3 status)" "D4 the absent X3 is minted and held"
  assert_has "$ERR" "launch_seat_items_minted X3" "D4 the mint is named"
  assert_eq rows-d1 "$(view "$DB" X3 actors)" "D3 X3's mint and claim have the successor as actor"
  assert_eq "claimed $d1_holder" "$(view "$DB" X4 status)" "D5 the open X4 is held after its refused release"
  assert_has "$(cat "$STUB_LOG")" "release X4 --from $PRED_HOLDER --to $d1_holder" "D5 X4's release was tried"
  for d1_id in X1 X3 X4; do
    assert_not_has "$ERR" "unmoved $d1_id " "D1 $d1_id has no unmoved finding"
    assert_has "$OUT" "ITEM $d1_id claimed seat=rows-d1 session=$(ready_field2)" "D1 prints the ITEM line for $d1_id"
  done
  assert_not_has "$(cat "$STUB_LOG")" "--agent rows-prior" "D3 no call names the predecessor as actor"
  finish_watcher
fi

# D6: a rerun after a partial run released X1: the release does not write, the
# claim still does. Red: skip the claim when the release did not write.
if want d6; then
  cont_case d6 rows-d6 'ITEMS: X1'
  seed_claim X1 "$PRED_HOLDER"
  LEDGER_DB="$DB" "$ROW_ITEM" release X1 --from "$PRED_HOLDER" \
    --to rows-d6@dddddddd-1111-4222-8333-444444444444 --harness fixture --agent rows-d6 >/dev/null
  assert_eq "open -" "$(view "$DB" X1 status)" "D6 the partial run left X1 open"
  cont_launch
  assert_eq 0 "$RC" "D6 the rerun launches"
  assert_eq "claimed rows-d6@$(ready_field2)" "$(view "$DB" X1 status)" "D6 X1 ends held by the successor"
  assert_not_has "$ERR" "unmoved X1" "D6 no finding"
  finish_watcher
fi

# D7, D8: no predecessor session (no `watch` row, or one above its launch): no
# release; the claim on its row refuses; X4 still moves. Red: build --from from
# the item's holder or the packet; use any `watch` row of the label.
for d7_mode in none before; do
  d7_case=d7; d7_label=D7
  [ "$d7_mode" = none ] || { d7_case=d8; d7_label=D8; }
  if want "$d7_case"; then
    PRED_WATCH=$d7_mode cont_case "$d7_case" "rows-$d7_case" 'ITEMS: X1, X4'
    seed_claim X1 "$PRED_HOLDER"
    mint "$DB" X4
    d7_events=$(view "$DB" X1 count)
    cont_launch
    assert_eq 0 "$RC" "$d7_label the continuation launches"
    assert_not_has "$(cat "$STUB_LOG")" "release " "$d7_label no release is called"
    assert_eq "claimed $PRED_HOLDER" "$(view "$DB" X1 status)" "$d7_label X1 stays the predecessor's"
    assert_eq "$d7_events" "$(view "$DB" X1 count)" "$d7_label no event on X1"
    assert_has "$ERR" "launch_seat_rows_continuation_unmoved X1 release predecessor_session_unknown" \
      "$d7_label X1 is named with the missing session"
    assert_eq "claimed rows-$d7_case@$(ready_field2)" "$(view "$DB" X4 status)" "$d7_label X4 still moves"
    finish_watcher
  fi
done

# D9: X1's release times out; the claim still runs and refuses on the
# predecessor's claim; X4 moves. Red: skip the claim after a failed release, or
# refuse the launch on a continuation failure.
if want d9; then
  cont_case d9 rows-d9 'ITEMS: X1, X4'
  seed_claim X1 "$PRED_HOLDER"
  mint "$DB" X4
  STUB_RELEASE_HANG_ID=X1 LAUNCH_SEAT_ROW_ITEM_TIMEOUT=2 cont_launch
  assert_eq 0 "$RC" "D9 the continuation launches"
  assert_has "$OUT" "LAUNCHED workspace:42" "D9 prints LAUNCHED"
  assert_has "$(cat "$STUB_LOG")" "claim X1 --seat rows-d9@" "D9 X1's claim still runs"
  assert_has "$ERR" "launch_seat_rows_continuation_unmoved X1 claim row_item_held" "D9 X1 is named"
  assert_eq "claimed $PRED_HOLDER" "$(view "$DB" X1 status)" "D9 X1 stays the predecessor's"
  assert_eq "claimed rows-d9@$(ready_field2)" "$(view "$DB" X4 status)" "D9 X4 moves"
  finish_watcher
fi

# D10: X1's claim is written but answers exit 2: named, and listed as maybe
# held; the launch goes on. Red: refuse the launch on a continuation failure.
if want d10; then
  cont_case d10 rows-d10 'ITEMS: X1'
  seed_claim X1 "$PRED_HOLDER"
  STUB_FAIL2_ID=X1 cont_launch
  assert_eq 0 "$RC" "D10 the continuation launches"
  assert_has "$ERR" "launch_seat_rows_continuation_unmoved X1 claim row_item_ledger_failed" "D10 X1 is named"
  assert_has "$ERR" "launch_seat_rows_continuation_maybe_held X1" "D10 X1 is listed as maybe held"
  finish_watcher
fi

# D11: no LEDGER_DB: one finding per row, no row-item call, the launch goes on.
# Red: keep the fresh launch's launch_seat_rows_ledger_unset refusal.
if want d11; then
  cont_case d11 rows-d11 'ITEMS: X1, X4'
  CASE_DB= cont_launch
  assert_eq 0 "$RC" "D11 the continuation launches"
  assert_eq 0 "$(stub_calls)" "D11 makes no row-item call"
  assert_has "$ERR" "launch_seat_rows_continuation_unmoved X1 claim ledger_unset" "D11 X1 is named"
  assert_has "$ERR" "launch_seat_rows_continuation_unmoved X4 claim ledger_unset" "D11 X4 is named"
  finish_watcher
fi

# D12: a malformed ITEMS line refuses before anything is created. Red: ignore it.
if want d12; then
  cont_case d12 rows-d12 'ITEMS: X1,X2'
  cont_launch
  assert_refused_before_creation launch_seat_items_line_malformed "D12 ITEMS: X1,X2"
  assert_eq 0 "$(stub_calls)" "D12 makes no row-item call"
fi

# D13: a packet with no ITEMS line (a ROWS line instead) moves nothing. Red:
# fall back to the ROWS line.
if want d13; then
  cont_case d13 rows-d13 'ROWS: X1'
  mint "$DB" X1
  cont_launch
  assert_eq 0 "$RC" "D13 the continuation launches"
  assert_eq 0 "$(stub_calls)" "D13 makes no row-item call"
  assert_eq "open -" "$(view "$DB" X1 status)" "D13 X1 is untouched"
  assert_not_has "$ERR" "launch_seat_rows_continuation" "D13 no continuation finding"
  finish_watcher
fi

if [ "$FAILURES" -ne 0 ]; then
  printf 'RESULT: %s TESTS FAILED\n' "$FAILURES"
  exit 1
fi
printf 'ALL TESTS PASSED\n'
