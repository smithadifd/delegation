#!/usr/bin/env bash
# Check-in writer and director-tick reader for supervised seats.
#
#   checkin.sh <scratch> <seat> <state> <ask> [--watch-scratch <dir>] [--log <file>] [--ask-n <n>]
#   checkin.sh --tick <scratch>
#   checkin.sh --ack <scratch> <cursor>
#
# Write mode appends one line to <scratch>/checkins.md:
#   <time> | <seat> | <state> | ask: <ask>
# An ask other than `none` is a blocking question. It is refused unless
#   (a) <watch-scratch>/ask-<n>.md exists, is non-empty and contains the ask
#       text (whitespace collapsed), and
#   (b) <log> holds a line `<anything> SendMessage ask-<n>.md sha256=<hex>`
#       where <hex> is the sha256 of that ask file as it is now, the record the
#       seat writes in its own log when it sends the ask message.
#       Hasher failure or a non-64-lowercase-hex digest is refused as ask_digest_unavailable.
# so a blocking ask can never reach only the check-in file, and an old send
# record cannot vouch for a different question or an edited ask file.
#
# Tick mode reads the lines of <scratch>/checkins.md past the count kept in
# <scratch>/checkins-seen and prints one `ASK <seat>: <ask>` line per non-`none`
# ask (and one `UNPARSED: <line>` for a line without the shape above), then
# `CURSOR <n>`. It does not advance the count: the director relays each ASK,
# then runs `--ack <scratch> <n>`, so an interrupted relay is printed again at
# the next tick. Exit 0 whether or not anything was printed.
#
# Exit: 0 ok, 1 refused (one stderr line `checkin: refused: <reason>`), 2 usage.
set -u

usage() {
  echo "usage: checkin.sh <scratch> <seat> <state> <ask> [--watch-scratch <dir>] [--log <file>] [--ask-n <n>]" >&2
  echo "       checkin.sh --tick <scratch>" >&2
  echo "       checkin.sh --ack <scratch> <cursor>" >&2
  exit 2
}

refuse() {
  echo "checkin: refused: $1" >&2
  exit 1
}

oneline() {
  # Collapse whitespace runs (newlines included) to single spaces.
  printf '%s' "$1" | tr '\n\r\t' '   ' | sed 's/  */ /g; s/^ //; s/ $//'
}

tick() {
  local scratch="$1" file seen_file seen total line seat ask
  file="$scratch/checkins.md"
  seen_file="$scratch/checkins-seen"
  [ -f "$file" ] || exit 0
  seen=0
  if [ -f "$seen_file" ]; then
    seen=$(cat "$seen_file")
    case "$seen" in ''|*[!0-9]*) seen=0 ;; esac
  fi
  total=$(wc -l < "$file" | tr -d ' ')
  [ "$total" -gt "$seen" ] || exit 0
  while IFS= read -r line; do
    case "$line" in
      *' | ask: '*)
        seat=$(printf '%s' "$line" | sed 's/^[^|]*| *\([^|]*[^| ]\) *|.*$/\1/')
        ask=$(printf '%s' "$line" | sed 's/^[^|]*|[^|]*|[^|]*| ask: //')
        if ! printf '%s' "$line" | grep -Eq '^[^|]*\|[^|]*\|[^|]*\| ask: '; then
          echo "UNPARSED: $line"
        elif [ "$ask" != "none" ]; then
          echo "ASK $seat: $ask"
        fi
        ;;
      '') ;;
      *) echo "UNPARSED: $line" ;;
    esac
  done < <(sed -n "$((seen + 1)),${total}p" "$file")
  echo "CURSOR $total"
  exit 0
}

ack() {
  local scratch="$1" cursor="$2" file seen total
  case "$cursor" in ''|*[!0-9]*) refuse "ack_cursor_invalid" ;; esac
  file="$scratch/checkins.md"
  [ -f "$file" ] || refuse "ack_cursor_invalid"
  total=$(wc -l < "$file" | tr -d ' ')
  seen=0
  [ -f "$scratch/checkins-seen" ] && seen=$(cat "$scratch/checkins-seen")
  case "$seen" in ''|*[!0-9]*) seen=0 ;; esac
  { [ "$cursor" -le "$total" ] && [ "$cursor" -ge "$seen" ]; } || refuse "ack_cursor_invalid"
  printf '%s\n' "$cursor" > "$scratch/checkins-seen"
  exit 0
}

sha256_of() {
  local out
  if command -v sha256sum > /dev/null 2>&1; then
    out=$(sha256sum "$1") || return $?
  else
    out=$(shasum -a 256 "$1") || return $?
  fi
  printf '%s' "${out%% *}"
}

[ "$#" -ge 1 ] || usage

if [ "$1" = "--tick" ]; then
  [ "$#" -eq 2 ] || usage
  tick "$2"
fi
if [ "$1" = "--ack" ]; then
  [ "$#" -eq 3 ] || usage
  ack "$2" "$3"
fi

[ "$#" -ge 4 ] || usage
scratch="$1"; seat="$2"; state="$3"; ask="$4"
shift 4
watch=""; log=""; ask_n=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --watch-scratch) [ "$#" -ge 2 ] || usage; watch="$2"; shift 2 ;;
    --log) [ "$#" -ge 2 ] || usage; log="$2"; shift 2 ;;
    --ask-n) [ "$#" -ge 2 ] || usage; ask_n="$2"; shift 2 ;;
    *) usage ;;
  esac
done

[ -d "$scratch" ] || refuse "scratch_missing"
seat=$(oneline "$seat" | tr '|' '/')
state=$(oneline "$state" | tr '|' '/')
ask=$(oneline "$ask")
[ -n "$seat" ] || refuse "seat_empty"
[ -n "$state" ] || refuse "state_empty"
[ -n "$ask" ] || refuse "ask_empty"

if [ "$ask" != "none" ]; then
  [ -n "$watch" ] && [ -n "$log" ] && [ -n "$ask_n" ] || refuse "ask_args_missing"
  case "$ask_n" in ''|*[!0-9]*) refuse "ask_n_invalid" ;; esac
  [ -s "$watch/ask-$ask_n.md" ] || refuse "ask_file_missing"
  ask_file_text=$(oneline "$(cat "$watch/ask-$ask_n.md")")
  case "$ask_file_text" in *"$ask"*) ;; *) refuse "ask_text_not_in_file" ;; esac
  [ -f "$log" ] && grep -Eq "(^| )SendMessage ask-$ask_n\.md( |\$)" "$log" ||
    refuse "sendmessage_not_recorded"
  digest=$(sha256_of "$watch/ask-$ask_n.md") || refuse "ask_digest_unavailable"
  [[ "$digest" =~ ^[0-9a-f]{64}$ ]] || refuse "ask_digest_unavailable"
  grep -Eq "(^| )SendMessage ask-$ask_n\.md sha256=$digest( |\$)" "$log" ||
    refuse "ask_digest_mismatch"
fi

printf '%s | %s | %s | ask: %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$seat" "$state" "$ask" >> "$scratch/checkins.md"
