#!/usr/bin/env bash
# test-lane-gitdir-envelope.sh: the build-lane write envelope of
# scripts/lane-launch.sh --kind build, rendered by its --dry-run and then run
# under a real `codex sandbox` against a fixture clone with linked worktrees.
# The roll-queue half of this table is test-roll-queue-gitdir-envelope.sh.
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
LANE="${LANE_LAUNCH_SCRIPT:-$ROOT/scripts/lane-launch.sh}"
REAL_CODEX=$(command -v codex 2>/dev/null || true)
unset CLAUDE_SESSION_ID CLAUDE_CODE_SESSION_ID GIT_DIR GIT_COMMON_DIR GIT_WORK_TREE

mkdir -p "$ROOT/.pytest_cache" || { echo "FAIL: cannot create checker fixture parent" >&2; exit 1; }
FIX_PARENT="${LANE_GITDIR_TEST_ROOT:-$ROOT/.pytest_cache}"
CHECK_DIR=""
FIX=""
cleanup() {
  local dir
  for dir in "$FIX" "$CHECK_DIR"; do
    [ -z "$dir" ] || [ ! -d "$dir" ] || find "$dir" -depth -delete
  done
}
trap cleanup EXIT
CHECK_DIR=$(mktemp -d "$ROOT/.pytest_cache/lane-gitdir-checkers.XXXXXX") || {
  echo "FAIL: cannot create checker fixture folder" >&2
  exit 1
}
FIX=$(mktemp -d "$FIX_PARENT/.test-lane-gitdir.XXXXXX") || { echo "FAIL: cannot create checker fixture folder under $FIX_PARENT" >&2; exit 1; }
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

# Dry runs: a stub codex (a dry run never calls it), a fixture HOME and scratch.
STUB="$FIX/stub-bin"
FIX_HOME="$FIX/home"
mkdir -p "$STUB" "$FIX_HOME/.omp" "$FIX/scratch/dispatch"
printf '#!/bin/sh\necho "stub codex called: $*" >&2\nexit 97\n' > "$STUB/codex"
chmod +x "$STUB/codex"
# The lane's pin is not a Claude id, so the model guard needs a declared engine
# under the fixture's own config home.
export XDG_CONFIG_HOME="$FIX_HOME/.config"
python3 "$ROOT/scripts/lanes/tests/usage_engine_setup.py" "$FIX/engine" "$XDG_CONFIG_HOME" "$FIX_HOME" \
  || { echo "FAIL: engine fixture could not be built" >&2; exit 1; }
SCRATCH="$FIX/scratch"
: > "$FIX/brief.md"
CHECKER="$CHECK_DIR/checker.py"
printf 'pass\n' > "$CHECKER"

lane_dry() { # kind row worktree [VAR=value...] -> DRY_OUT, DRY_RC
  local kind="$1" row="$2" wt="$3"; shift 3
  local checker_args=()
  if [ "$kind" = build ]; then checker_args=(--return-check "$CHECKER"); fi
  DRY_RC=0
  DRY_OUT=$(env ${1+"$@"} HOME="$FIX_HOME" XDG_CONFIG_HOME="$FIX_HOME/.config" PATH="$STUB:$PATH" \
    bash "$LANE" --dry-run --scratch "$SCRATCH" --kind "$kind" ${checker_args[@]+"${checker_args[@]}"} --id "$row" --round 1 \
    "$wt" xai-oauth/grok-4.6 high "$FIX/brief.md" "$SCRATCH/$row-$kind.json" 2>&1) || DRY_RC=$?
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
OMP="$FIX_HOME/.omp"
DISPATCH="$SCRATCH/dispatch"

# --- Render: linked worktree ---
lane_dry build LL "$WT"
assert_eq 0 "$DRY_RC" "lane-launch build linked dry run exits 0"
codex_argv "$DRY_OUT" || fail "lane-launch build linked dry run plans no codex filesystem table"
LANE_LINKED_ARGV=("${CODEX_ARGV[@]}")
check_table "lane-launch build linked: common write, worktrees read, own git dir write, nothing else added" "$FS_VALUE" \
  "$COMMON=write" "$COMMON/worktrees=read" "$WT_GITDIR=write" "$OMP=write" "$HB/LL-r1=write" "$DISPATCH=read"

# Review and blind lanes keep their read-only git entry and gain nothing.
for kind in review blind; do
  lane_dry "$kind" "LV$kind" "$WT"
  assert_eq 0 "$DRY_RC" "lane-launch $kind linked dry run exits 0"
  [ "$DRY_RC" -eq 0 ] || printf '%s\n' "$DRY_OUT"
  codex_argv "$DRY_OUT" || fail "lane-launch $kind dry run plans no codex filesystem table"
  check_table "lane-launch $kind linked: the read-only envelope is unchanged" "$FS_VALUE" \
    "$COMMON=read" "$OMP=write" "$HB/LV$kind-r1=write" "$SCRATCH/receipts=read" "$DISPATCH=read" "$SCRATCH/neutral=read"
done

# --- Render: main checkout (git dir == common dir) ---
lane_dry build LM "$FIX/clone"
assert_eq 0 "$DRY_RC" "lane-launch build main-checkout dry run exits 0"
codex_argv "$DRY_OUT" || fail "lane-launch main-checkout dry run plans no codex filesystem table"
LANE_MAIN_ARGV=("${CODEX_ARGV[@]}")
check_table "lane-launch build main checkout: no worktrees or own-dir entry, no repeated key" "$FS_VALUE" \
  "$COMMON=write" "$OMP=write" "$HB/LM-r1=write" "$DISPATCH=read"

# --- Render: an inherited GIT_DIR naming the sibling's git dir changes nothing ---
lane_dry build LG "$WT" GIT_DIR="$SIB_GITDIR"
assert_eq 0 "$DRY_RC" "lane-launch dry run with an inherited sibling GIT_DIR exits 0"
codex_argv "$DRY_OUT" || fail "lane-launch inherited-GIT_DIR dry run plans no codex filesystem table"
check_table "lane-launch: an inherited GIT_DIR naming the sibling still grants only the lane's own git dir" "$FS_VALUE" \
  "$COMMON=write" "$COMMON/worktrees=read" "$WT_GITDIR=write" "$OMP=write" "$HB/LG-r1=write" "$DISPATCH=read"

# --- Render: a git dir outside the common dir is refused by name, nothing planned ---
lane_dry build LO "$FIX/wt3"
assert_eq 2 "$DRY_RC" "lane-launch build refuses a git dir outside the common dir (exit 2)"
assert_has "$DRY_OUT" "lane_launch_git_dir_unconfined: $FIX/elsewhere/wt3 " "lane-launch names lane_launch_git_dir_unconfined"
assert_not_has "$DRY_OUT" "DRY-RUN" "lane-launch plans nothing for an unconfined git dir"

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
  confined LANE_LINKED_ARGV 'true'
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
  linked_checks lane-launch LANE_LINKED_ARGV ll

  # Main checkout: commit works, as it did before this envelope change (the
  # explicit common-dir write wins over :workspace's carve-out of <cwd>/.git).
  main_check() { # launcher argv-name tag
    local who="$1" argv="$2" tag="$3" before after
    before=$(git -C "$FIX/clone" rev-parse HEAD)
    confined "$argv" "echo $tag >> m.txt && git add m.txt && $GC commit -qm $tag"
    after=$(git -C "$FIX/clone" rev-parse HEAD)
    if [ "$CONF_RC" -eq 0 ] && [ "$before" != "$after" ]; then pass "$who main checkout: commit still succeeds"; else fail "$who main checkout: commit refused (rc=$CONF_RC): $CONF_OUT"; fi
  }
  main_check lane-launch LANE_MAIN_ARGV lm
fi

if [ "$FAILURES" -ne 0 ]; then
  printf 'RESULT: %s TESTS FAILED\n' "$FAILURES"
  exit 1
fi
printf 'ALL TESTS PASSED\n'
