#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -eq 1 ] && [ "$1" = "--help" ]; then
  printf '%s\n' 'Usage: detach-session.sh <command> [args...]' \
    'Run the command in a new session, forwarding its arguments unchanged.'
  exit 0
fi

if command -v setsid >/dev/null 2>&1; then
  exec setsid "$@"
fi
exec python3 -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' "$@"
