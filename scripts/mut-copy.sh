#!/usr/bin/env bash
# scripts/mut-copy.sh — make a git-less mutation copy of a worktree's HEAD
# under <WT>/.mut/<name>, or run a command in one with GIT_CEILING_DIRECTORIES
# set to the worktree, so nothing run there reaches the worktree's git
# directory. mut_copy.py holds the forms, refusals and exit codes.
set -euo pipefail
case "${BASH_SOURCE[0]}" in
  */*) here="${BASH_SOURCE[0]%/*}" ;;
  *) here=. ;;
esac
exec python3 -I "$here/mut_copy.py" "$@"
