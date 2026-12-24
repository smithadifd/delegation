#!/usr/bin/env bash
# scripts/unattended/omp-shell.sh — OMP layer 2 (CX22)
#
# Set as the unattended OMP seat's `shellPath` config key: OMP invokes this
# script the same way it would invoke `$SHELL` for its bash tool — as
# "<shellPath> -c <command>" — for every command the tool runs. This
# wrapper `exec`s that command under a Seatbelt profile
# (scripts/unattended/omp.sb) via `sandbox-exec`, so every OMP tool command
# is kernel-confined under the same primitive Codex / Claude Code /
# Gemini CLI already use natively (E6 (A), ~/work/chart-e/reply-2b.md;
# ADR 0025 dual-layer).
#
# This wraps the SHELL OMP's bash tool spawns, not the `omp` process
# itself — the process-level wrap around the unattended OMP start line
# (the other half of the SandVault shape) is a separate, deferred piece;
# see the PR body's "pending-on: CX15 (#378)" section.
#
# Path parameterization (D-record, PR body): shellPath's invocation form
# is a single command STRING with no reserved argv slot for extra per-seat
# arguments, so the two writable roots the profile needs (this seat's
# worktree and its own scratch/tmp) are learned from environment
# variables — set by whatever launches the OMP seat, the same pattern
# scripts/unattended/seat-launcher.sh (CX15) already uses for
# USER/LOGNAME/HOME/TMPDIR — rather than from argv, which OMP itself
# controls and does not expose for this purpose.
#
# Required env:
#   OMP_SANDBOX_WORKTREE  - absolute path to the seat's worktree (write)
#   OMP_SANDBOX_TMP       - absolute path to the seat's scratch/tmp (write)
# Optional env:
#   OMP_SANDBOX_PROFILE   - override the profile path; defaults to
#                           omp.sb next to this script
#
# Fails closed: refuses (non-zero, nothing execs) if either required
# variable is unset/empty or the profile file is missing — never falls
# through to an unconfined shell.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROFILE="${OMP_SANDBOX_PROFILE:-$HERE/omp.sb}"

if [ -z "${OMP_SANDBOX_WORKTREE:-}" ]; then
  echo "omp-shell.sh: refuse: OMP_SANDBOX_WORKTREE is unset or empty" >&2
  exit 2
fi
if [ -z "${OMP_SANDBOX_TMP:-}" ]; then
  echo "omp-shell.sh: refuse: OMP_SANDBOX_TMP is unset or empty" >&2
  exit 2
fi
if [ ! -f "$PROFILE" ]; then
  echo "omp-shell.sh: refuse: profile not found at $PROFILE" >&2
  exit 2
fi

# D-record (PR body): canonicalize both roots via `realpath` before handing
# them to sandbox-exec's `-D` params. macOS's `/tmp` (and some `$TMPDIR`
# forms) is a symlink to `/private/tmp`; Seatbelt's `subpath` matches the
# resolved vnode path a write actually lands on, so a write INSIDE the
# intended root is wrongly DENIED if the symlinked spelling is what gets
# passed as the parameter, even though the write itself lands inside that
# same root. Found live by this row's own test fixture (a `mktemp -d`
# under `/tmp`), not a hypothetical. Reversible: drop the `realpath` calls
# if a future macOS/seat-launcher convention only ever supplies
# already-canonical paths.
OMP_WORKTREE_REAL="$(realpath "$OMP_SANDBOX_WORKTREE" 2>/dev/null)" || {
  echo "omp-shell.sh: refuse: OMP_SANDBOX_WORKTREE does not resolve to a real path: $OMP_SANDBOX_WORKTREE" >&2
  exit 2
}
OMP_TMP_REAL="$(realpath "$OMP_SANDBOX_TMP" 2>/dev/null)" || {
  echo "omp-shell.sh: refuse: OMP_SANDBOX_TMP does not resolve to a real path: $OMP_SANDBOX_TMP" >&2
  exit 2
}

# Fix-forward (real defect, found by the Grok lane): without this, a
# child's own `$TMPDIR` stays whatever the ambient environment set (e.g.
# macOS's per-user `/var/folders/.../T/`), which sits OUTSIDE both writable
# roots — so `mktemp` and every tool that writes through `$TMPDIR` fails
# under the profile even though the seat's own scratch root
# (`OMP_SANDBOX_TMP`) is write-allowed. Export the canonicalized scratch
# root as `TMPDIR` before exec so children inherit it. `seat-launcher.sh`
# (CX15) is the only other wrapper in this repo that sets a tmp-flavored
# env var, and it sets only `TMPDIR` (no `TMP`/`TEMP`) — matched here for
# the same reason: `TMP`/`TEMP` are Windows-convention names with no reader
# on this macOS toolchain.
export TMPDIR="$OMP_TMP_REAL"

# D-record (PR body): the election text (reply-2b.md) pins the interpreter
# literally as `/bin/zsh`, not `$SHELL` — chosen over `$SHELL` because a
# stripped launchd/unattended environment may not set `$SHELL` at all
# (the same class of gap FORCE-run launches hit for USER/LOGNAME), and the
# whole point of this wrapper is a known, fixed confinement target rather
# than whatever shell happens to be configured. Reversibility: trivial —
# swap to "${SHELL:-/bin/zsh}" if a future seat form needs it.
exec sandbox-exec \
  -f "$PROFILE" \
  -D OMP_WORKTREE="$OMP_WORKTREE_REAL" \
  -D OMP_TMP="$OMP_TMP_REAL" \
  /bin/zsh "$@"
