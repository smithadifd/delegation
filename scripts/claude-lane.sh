#!/usr/bin/env bash
# scripts/claude-lane.sh — launch one sandboxed Claude Code lane from its
# arguments alone. The lane's settings are rendered by claude_lane.py; run
# with --help for the arguments, refusals and exit codes.
set -euo pipefail
case "${BASH_SOURCE[0]}" in
  */*) here="${BASH_SOURCE[0]%/*}" ;;
  *) here=. ;;
esac
exec python3 -I "$here/claude_lane.py" "$@"
