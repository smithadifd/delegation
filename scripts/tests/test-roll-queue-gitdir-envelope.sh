#!/usr/bin/env bash
# test-roll-queue-gitdir-envelope.sh: the build-lane write envelope of
# scripts/roll-queue.sh, rendered by its --dry-run and then run under a real
# `codex sandbox` against a fixture clone with linked worktrees. The lane-launch
# half of this table is test-lane-gitdir-envelope.sh.
#
# `:workspace` makes the sandbox cwd's own git dir read-only, and that wins over
# a write entry on the git common dir. A linked worktree's lane therefore needs
# <common>/worktrees read-only and its own git dir writable: it can then add,
# commit and move refs, while a sibling worktree's git dir, <common>/worktrees
# itself and the clone's working tree stay refused. A main checkout gets
# neither entry. A git dir anywhere else is refused before anything launches.
#
# The confined checks need a real codex; with none on PATH they print SKIP and
# only the dry-run render checks run. The fixture must not sit under a temp
# root (`:workspace` makes those writable), so it goes under this checkout, or
# under LANE_GITDIR_TEST_ROOT when that is set.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
ROOT="$(cd "$HERE/../.." && pwd -P)"
ROLL="${ROLL_QUEUE_SCRIPT:-$ROOT/scripts/roll-queue.sh}"
REAL_CODEX=$(command -v codex 2>/dev/null || true)
unset CLAUDE_SESSION_ID CLAUDE_CODE_SESSION_ID GIT_DIR GIT_COMMON_DIR GIT_WORK_TREE
unset ROLL_GATE ROLL_PREREQ ROLL_HOOK ROLL_POOL_CAP ROLL_SCRATCH

mkdir -p "$ROOT/.pytest_cache" || { echo "FAIL: cannot create checker fixture parent" >&2; exit 1; }
FIX_PARENT="${LANE_GITDIR_TEST_ROOT:-$ROOT/.pytest_cache}"
FIX=""
cleanup() {
  [ -z "$FIX" ] || [ ! -d "$FIX" ] || find "$FIX" -depth -delete
}
trap cleanup EXIT
FIX=$(mktemp -d "$FIX_PARENT/.test-roll-queue-gitdir.XXXXXX") || { echo "FAIL: cannot create checker fixture folder under $FIX_PARENT" >&2; exit 1; }
FIX=$(cd "$FIX" && pwd -P)

FAILURES=0
pass() { printf 'PASS: %s\n' "$1"; }
fail() { printf 'FAIL: %s\n' "$1"; FAILURES=$((FAILURES + 1)); }
assert_eq() { if [ "$1" = "$2" ]; then pass "$3"; else fail "$3 (wanted [$1], got [$2])"; fi; }
assert_has() { case "$1" in *"$2"*) pass "$3" ;; *) fail "$3 (missing [$2] in [$1])" ;; esac; }
assert_not_has() { case "$1" in *"$2"*) fail "$3 (unexpected [$2] in [$1])" ;; *) pass "$3" ;; esac; }

case "$FIX/" in
  /tmp/*|/private/tmp/*|/var/folders/*|/private/var/folders/*|"${TMPDIR:-/nonexistent-tmpdir}"*)
    fail "fixture $FIX sits under a temp root that :workspace makes writable; set LANE_GITDIR_TEST_ROOT"
    ;;
esac

G() { git -c user.name=t -c user.email=t@example.invalid -c init.defaultBranch=main "$@"; }

# The fixture: a clone (main checkout), the lane's linked worktree wt, a
# sibling wt2, and wt3 whose git dir is moved outside the common dir.
G init -q "$FIX/clone"
G -C "$FIX/clone" commit -q --allow-empty -m init
G -C "$FIX/clone" worktree add -q -b lane "$FIX/wt"
G -C "$FIX/clone" worktree add -q -b sib "$FIX/wt2"
G -C "$FIX/clone" worktree add -q -b outside "$FIX/wt3"
COMMON=$(cd "$FIX/clone/.git" && pwd -P)
WT=$(cd "$FIX/wt" && pwd -P)
WT_GITDIR="$COMMON/worktrees/wt"
SIB_GITDIR="$COMMON/worktrees/wt2"
mkdir -p "$FIX/elsewhere"
cp -R "$COMMON/worktrees/wt3" "$FIX/elsewhere/wt3"
printf '%s\n' "$COMMON" > "$FIX/elsewhere/wt3/commondir"
printf 'gitdir: %s\n' "$FIX/elsewhere/wt3" > "$FIX/wt3/.git"
assert_eq "$FIX/elsewhere/wt3" "$(cd "$(git -C "$FIX/wt3" rev-parse --git-dir)" && pwd -P)" "fixture: wt3's git dir is outside the common dir"
assert_eq "$COMMON" "$(cd "$(git -C "$FIX/wt3" rev-parse --git-common-dir)" && pwd -P)" "fixture: wt3 still names the clone's common dir"

# roll-queue takes its argv, sandbox prefix and ~/.omp root from the second-family
# engine. A repository of byte copies of the lanes part's own engine fixture
# (adapter, engine and model policy), pinned by a declaration under an
# XDG_CONFIG_HOME in the fixture, serves
# it; the machine's own declaration is never read.
ENGINE_REPO="$FIX/engine-repo"
ENGINE_XDG="$FIX/engine-xdg"
mkdir -p "$ENGINE_REPO" "$ENGINE_XDG/harness-core"
# The lanes part ships this stand-in engine; no integrations folder is read.
ENGINE_SRC="$ROOT/scripts/tests/fixtures/lanes-engine"
cp "$ENGINE_SRC/adapter.json" "$ENGINE_SRC/engine.py" "$ENGINE_SRC/model-policy.json" "$ENGINE_REPO/"
ENGINE_REV=$(
  for name in $(compgen -e); do
    case "$name" in (GIT_*) unset "$name" ;; esac
  done
  export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
  git -C "$ENGINE_REPO" -c init.defaultBranch=main init -q &&
    git -C "$ENGINE_REPO" add adapter.json engine.py model-policy.json &&
    git -C "$ENGINE_REPO" -c user.name=t -c user.email=t@example.invalid commit -q -m "Pin the engine fixture" &&
    git -C "$ENGINE_REPO" rev-parse HEAD
) || { echo "FAIL: engine fixture could not be built"; exit 1; }
python3 -c '
import hashlib, json, sys
adapter, revision, out = sys.argv[1:]
with open(adapter, "rb") as handle:
    digest = hashlib.sha256(handle.read()).hexdigest()
with open(out, "w") as handle:
    json.dump({"schema": "second-family-engine/v1", "adapter": adapter, "revision": revision, "sha256": digest}, handle)
' "$ENGINE_REPO/adapter.json" "$ENGINE_REV" "$ENGINE_XDG/harness-core/second-family-engine.json" \
  || { echo "FAIL: engine declaration could not be written"; exit 1; }

# Dry runs: a stub codex (a dry run never calls it), a fixture HOME and scratch.
STUB="$FIX/stub-bin"
mkdir -p "$STUB" "$FIX/home/.omp" "$FIX/scratch/dispatch"
printf '#!/bin/sh\necho "stub codex called: $*" >&2\nexit 97\n' > "$STUB/codex"
chmod +x "$STUB/codex"
# A review or blind lane's dry run wants the guard hook file to exist.
mkdir -p "$FIX/home/.claude/hooks"
: > "$FIX/home/.claude/hooks/destructive-command-guard.omp-hook.mjs"
# The lane's pin is not a Claude id, so the model guard needs a declared engine
# under the fixture's own config home.
export XDG_CONFIG_HOME="$FIX/home/.config"
python3 "$ROOT/scripts/lanes/tests/usage_engine_setup.py" "$FIX/engine" "$XDG_CONFIG_HOME" \
  || { echo "FAIL: engine fixture could not be built" >&2; exit 1; }
SCRATCH="$FIX/scratch"
for row in RL RM RO RG; do mkdir -p "$SCRATCH/$row"; done
ln -s "$WT" "$SCRATCH/RL/worktree"
ln -s "$FIX/clone" "$SCRATCH/RM/worktree"
ln -s "$FIX/wt3" "$SCRATCH/RO/worktree"
ln -s "$WT" "$SCRATCH/RG/worktree"
: > "$FIX/brief.md"

roll_dry() { # row [VAR=value...] -> stdout+stderr of a roll-queue dry run; DRY_RC
  local row="$1"; shift
  DRY_RC=0
  DRY_OUT=$(env ${1+"$@"} HOME="$FIX/home" XDG_CONFIG_HOME="$ENGINE_XDG" PATH="$STUB:$PATH" ROLL_MODEL=xai-oauth/grok-4.6 \
    bash "$ROLL" --dry-run --scratch "$SCRATCH" "$row" 1 2>&1) || DRY_RC=$?
}
# The codex argv a dry run plans, from `codex` to the `--` before omp, into
# CODEX_ARGV; its filesystem table value into FS_VALUE.
codex_argv() {
  local line arg on=0
  line=$(printf '%s\n' "$1" | grep -m1 'permissions\.lane\.filesystem=' | sed 's/^DRY-RUN //; s/ < \/dev\/null$//')
  CODEX_ARGV=()
  FS_VALUE=""
  [ -n "$line" ] || return 1
  eval "set -- $line"
  for arg in "$@"; do
    if [ "$on" -eq 0 ]; then
      [ "$arg" = codex ] || continue
      on=1
    fi
    [ "$arg" = -- ] && break
    CODEX_ARGV+=("$arg")
    case "$arg" in permissions.lane.filesystem=*) FS_VALUE="${arg#permissions.lane.filesystem=}" ;; esac
  done
  [ -n "$FS_VALUE" ]
}
# check_table label value key=mode...: the TOML table holds exactly these keys
# (tomllib refuses a repeated key, so a duplicate fails too).
check_table() {
  local label="$1" value="$2" got
  shift 2
  got=$(python3 -I -c '
import sys, tomllib
try:
    table = tomllib.loads("fs = " + sys.argv[1])["fs"]
except Exception as exc:
    print("unparsable: %s" % exc)
    raise SystemExit(0)
want = dict(arg.rsplit("=", 1) for arg in sys.argv[2:])
print("ok" if table == want else "differs: %r" % (table,))
' "$value" "$@")
  assert_eq ok "$got" "$label"
}

HB="$SCRATCH/handback"
OMP="$FIX/home/.omp"
DISPATCH="$SCRATCH/dispatch"

# --- Render: linked worktree ---
roll_dry RL
assert_eq 0 "$DRY_RC" "roll-queue linked dry run exits 0"
codex_argv "$DRY_OUT" || fail "roll-queue linked dry run plans no codex filesystem table"
ROLL_LINKED_ARGV=("${CODEX_ARGV[@]}")
check_table "roll-queue linked: common write, worktrees read, own git dir write, nothing else added" "$FS_VALUE" \
  "$COMMON=write" "$COMMON/worktrees=read" "$WT_GITDIR=write" "$OMP=write" "$HB/RL-r1=write" "$DISPATCH=read"

# --- Render: main checkout (git dir == common dir) ---
roll_dry RM
assert_eq 0 "$DRY_RC" "roll-queue main-checkout dry run exits 0"
codex_argv "$DRY_OUT" || fail "roll-queue main-checkout dry run plans no codex filesystem table"
ROLL_MAIN_ARGV=("${CODEX_ARGV[@]}")
check_table "roll-queue main checkout: no worktrees or own-dir entry, no repeated key" "$FS_VALUE" \
  "$COMMON=write" "$OMP=write" "$HB/RM-r1=write" "$DISPATCH=read"

# --- Render: an inherited GIT_DIR naming the sibling's git dir changes nothing ---
roll_dry RG GIT_DIR="$SIB_GITDIR"
assert_eq 0 "$DRY_RC" "roll-queue dry run with an inherited sibling GIT_DIR exits 0"
codex_argv "$DRY_OUT" || fail "roll-queue inherited-GIT_DIR dry run plans no codex filesystem table"
check_table "roll-queue: an inherited GIT_DIR naming the sibling still grants only the lane's own git dir" "$FS_VALUE" \
  "$COMMON=write" "$COMMON/worktrees=read" "$WT_GITDIR=write" "$OMP=write" "$HB/RG-r1=write" "$DISPATCH=read"

# --- Render: a git dir outside the common dir is refused by name, nothing planned ---
roll_dry RO
assert_eq 2 "$DRY_RC" "roll-queue refuses a git dir outside the common dir (exit 2)"
assert_has "$DRY_OUT" "roll_queue_git_dir_unconfined: $FIX/elsewhere/wt3 " "roll-queue names roll_queue_git_dir_unconfined"
assert_not_has "$DRY_OUT" "DRY-RUN" "roll-queue plans nothing for an unconfined git dir"

# --- Confined: the planned codex argv, run for real ---
if [ -z "$REAL_CODEX" ]; then
  printf 'SKIP: confined checks: codex is not on PATH (they need a real codex sandbox)\n'
else
  confined() { # argv-name command -> CONF_OUT, CONF_RC
    local name="$1[@]"
    local argv=("${!name}")
    CONF_RC=0
    CONF_OUT=$(HOME="$FIX/home" "$REAL_CODEX" "${argv[@]:1}" -- bash -c "$2" < /dev/null 2>&1) || CONF_RC=$?
  }
  GC='git -c user.name=t -c user.email=t@example.invalid'
  confined ROLL_LINKED_ARGV 'true'
  assert_eq 0 "$CONF_RC" "codex sandbox runs here (preflight; output: $CONF_OUT)"

  linked_checks() { # launcher argv-name tag
    local who="$1" argv="$2" tag="$3" before after
    before=$(git -C "$WT" rev-parse HEAD)
    confined "$argv" "echo $tag >> f.txt && git add f.txt && $GC commit -qm $tag && echo COMMIT_OK"
    after=$(git -C "$WT" rev-parse HEAD)
    if [ "$CONF_RC" -eq 0 ] && [ "$before" != "$after" ]; then
      pass "$who linked: git add and commit succeed in the lane's own worktree"
    else
      fail "$who linked: git add and commit refused (rc=$CONF_RC, HEAD $before -> $after): $CONF_OUT"
    fi
    confined "$argv" "git branch side-$tag && git branch -D side-$tag && echo REFS_OK"
    assert_eq "0 REFS_OK" "$CONF_RC $(printf '%s\n' "$CONF_OUT" | grep -x REFS_OK)" "$who linked: branch create and delete succeed"
    confined "$argv" "touch '$SIB_GITDIR/probe-$tag'"
    if [ "$CONF_RC" -ne 0 ] && [ ! -e "$SIB_GITDIR/probe-$tag" ]; then pass "$who linked: a sibling worktree's git dir is refused"; else fail "$who linked: a sibling worktree's git dir was writable (rc=$CONF_RC)"; fi
    confined "$argv" "touch '$COMMON/worktrees/probe-$tag'"
    if [ "$CONF_RC" -ne 0 ] && [ ! -e "$COMMON/worktrees/probe-$tag" ]; then pass "$who linked: <common>/worktrees itself is refused"; else fail "$who linked: <common>/worktrees was writable (rc=$CONF_RC)"; fi
    confined "$argv" "touch '$FIX/clone/probe-$tag'"
    if [ "$CONF_RC" -ne 0 ] && [ ! -e "$FIX/clone/probe-$tag" ]; then pass "$who linked: the clone's working tree is refused"; else fail "$who linked: the clone's working tree was writable (rc=$CONF_RC)"; fi
  }
  linked_checks roll-queue ROLL_LINKED_ARGV rl

  # Main checkout: commit works, as it did before this envelope change (the
  # explicit common-dir write wins over :workspace's carve-out of <cwd>/.git).
  main_check() { # launcher argv-name tag
    local who="$1" argv="$2" tag="$3" before after
    before=$(git -C "$FIX/clone" rev-parse HEAD)
    confined "$argv" "echo $tag >> m.txt && git add m.txt && $GC commit -qm $tag"
    after=$(git -C "$FIX/clone" rev-parse HEAD)
    if [ "$CONF_RC" -eq 0 ] && [ "$before" != "$after" ]; then pass "$who main checkout: commit still succeeds"; else fail "$who main checkout: commit refused (rc=$CONF_RC): $CONF_OUT"; fi
  }
  main_check roll-queue ROLL_MAIN_ARGV rm
fi

if [ "$FAILURES" -ne 0 ]; then
  printf 'RESULT: %s TESTS FAILED\n' "$FAILURES"
  exit 1
fi
printf 'ALL TESTS PASSED\n'
