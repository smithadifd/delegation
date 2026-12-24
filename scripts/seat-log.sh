#!/usr/bin/env bash
# seat-log.sh — installed by launch-seat.sh into a DIRECTOR / ROLL seat's scratch as log.sh.
# Usage: bash <scratch>/log.sh <text-file>
# Appends exactly one line `- <UTC stamp> <text>` to tick-log.md beside this script.
# The text comes from the file, never from the command line, so the caller's shell
# has nothing to evaluate. It is data here too: never evaluated, expanded or split;
# newlines and carriage returns are flattened to spaces.
set -u

usage() {
  echo 'usage: log.sh <text-file>  (exactly one argument: a regular, readable, non-empty file)' >&2
  exit 2
}

[ "$#" -eq 1 ] || usage
file=$1
if [ -L "$file" ]; then
  echo "log.sh: refusing a symlinked text file: $file" >&2
  exit 2
fi
[ -f "$file" ] && [ -r "$file" ] && [ -s "$file" ] || usage

here=${BASH_SOURCE[0]%/*}
[ "$here" != "${BASH_SOURCE[0]}" ] || here=.
log_file="$here/tick-log.md"

text=$(cat -- "$file") || usage
text=${text//$'\r'/ }
text=${text//$'\n'/ }
case "$text" in
  *[![:space:]]*) ;;
  *) usage ;;
esac
text=${text%"${text##*[![:space:]]}"}

if [ -L "$log_file" ]; then
  echo "log.sh: refusing to write through a symlink: $log_file" >&2
  exit 1
fi

stamp=$(date -u '+%Y-%m-%dT%H:%M:%SZ') || stamp=unknown-time
if ! printf '%s\n' "- $stamp $text" 2>/dev/null >>"$log_file"; then
  echo "log.sh: cannot write $log_file" >&2
  exit 1
fi
