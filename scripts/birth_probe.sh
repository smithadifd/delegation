#!/usr/bin/env bash
# birth_probe.sh - limited-write probe of the context a Claude Code session is born with.
#
#   scripts/birth_probe.sh plan [--profiles a,b]          # show profiles, run nothing
#   scripts/birth_probe.sh run  [--profiles a,b] ...      # single-turn `claude -p` per profile
#   scripts/birth_probe.sh launch [--profiles a,b] ...    # real interactive sessions under a pty; usage from each transcript
#   scripts/birth_probe.sh interactive [--limit N] ...    # first-turn usage from existing transcripts
#
# Writes only its private temp directory plus the CLI's own empty
# ~/.claude/session-env/<id> (and, for `launch`, the launched session's own
# transcript); never opens real settings or memory for writing. See birth_probe.py.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$HERE/birth_probe.py" "$@"
