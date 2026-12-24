#!/usr/bin/env bash
# seat-ping.sh — installed by launch-seat.sh into a DIRECTOR / ROLL seat's scratch as ping.sh.
# Usage: bash <scratch>/ping.sh <message-file> [--fyi]
# The first line of the file is the ask; the remaining lines are the detail (sent on stdin).
# The text is data: it is never evaluated or expanded. The notifier path is the one
# launch-seat.sh recorded in notify-owner.path beside this script at install time.
set -u

usage() {
  echo 'usage: ping.sh <message-file> [--fyi]' >&2
  exit 2
}

[ "$#" -ge 1 ] && [ "$#" -le 2 ] || usage
file=$1
fyi=0
if [ "$#" -eq 2 ]; then
  [ "$2" = "--fyi" ] || usage
  fyi=1
fi
[ -f "$file" ] && [ -r "$file" ] && [ -s "$file" ] || usage

ask=""
IFS= read -r ask <"$file" || true
ask=${ask//$'\r'/}
case "$ask" in
  *[![:space:]]*) ;;
  *) usage ;;
esac

here=${BASH_SOURCE[0]%/*}
[ "$here" != "${BASH_SOURCE[0]}" ] || here=.
notifier=""
if [ -f "$here/notify-owner.path" ]; then
  IFS= read -r notifier <"$here/notify-owner.path" || true
fi
if [ -z "$notifier" ] || [ ! -f "$notifier" ]; then
  echo "ping.sh: notifier not found (notify-owner.path missing or stale)" >&2
  exit 1
fi

args=()
[ "$fyi" -eq 0 ] || args+=(--fyi)
args+=(-- "$ask")
tail -n +2 -- "$file" | bash "$notifier" "${args[@]}"
