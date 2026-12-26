#!/usr/bin/env bash
# test-roll-queue.sh — --dry-run plan plus live-path checks of scripts/roll-queue.sh
# via PATH shims; never a live codex, gh, omp, or git process.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd -P)"
SCRIPT="${ROLL_QUEUE_SCRIPT:-$ROOT/scripts/roll-queue.sh}"
GATE_SCRIPT="${ROLL_GATE:-$ROOT/scripts/pool-gate.sh}"
COMPLETED_FIXTURE="$HERE/fixtures/lane-result-completed.jsonl"
ERROR_FIXTURE="$HERE/fixtures/lane-result-error.jsonl"
MODEL="xai-oauth/grok-4.7"
export ROLL_MODEL="$MODEL"
TMP_PARENT="${TMPDIR:-/tmp}"
TMP="$(mktemp -d "${TMP_PARENT%/}/test-roll-queue.XXXXXX")"
PRIVATE_TMP_BASE=/tmp
case "$OSTYPE" in darwin*) PRIVATE_TMP_BASE=/private/tmp ;; esac
PRIVATE_TMP_TARGET="$(mktemp -d "$PRIVATE_TMP_BASE/test-roll-queue-target.XXXXXX")"
PRIVATE_TMP_ROOT="$(cd "$PRIVATE_TMP_BASE" && pwd -P)"
cleanup() {
  local dir
  for dir in "$TMP" "$PRIVATE_TMP_TARGET" "${RQ_INSIDE:-}"; do
    [ ! -d "$dir" ] || find "$dir" -depth -delete
  done
}
trap cleanup EXIT

FAILURES=0
pass() { echo "PASS: $1"; }
fail() { echo "FAIL: $1"; FAILURES=$((FAILURES + 1)); }
assert_rc() { local want="$1" got="$2" label="$3"; if [ "$want" -eq "$got" ]; then pass "$label"; else fail "$label (wanted $want, got $got)"; fi; }
assert_has() { local text="$1" needle="$2" label="$3"; case "$text" in *"$needle"*) pass "$label" ;; *) fail "$label (missing [$needle] in [$text])" ;; esac; }
assert_not_has() { local text="$1" needle="$2" label="$3"; case "$text" in *"$needle"*) fail "$label (unexpected [$needle] in [$text])" ;; *) pass "$label" ;; esac; }
assert_eq() { local want="$1" got="$2" label="$3"; if [ "$want" = "$got" ]; then pass "$label"; else fail "$label (wanted [$want], got [$got])"; fi; }
assert_absent() { if [ -e "$1" ] || [ -L "$1" ]; then fail "$2 (exists: $1)"; else pass "$2"; fi; }
wait_done() {
  local path="$1" n=0
  while [ ! -f "$path" ] && [ "$n" -lt 50 ]; do
    sleep 0.1
    n=$((n + 1))
  done
  [ -f "$path" ]
}

# Second-family engine fixture. A temporary git repository at a physical path
# holds byte copies of the lanes part's own engine fixture (adapter, engine and
# model policy under scripts/tests/fixtures/lanes-engine), and a
# declaration under an XDG_CONFIG_HOME inside the scratch directory pins it.
# Git runs with GIT_* cleared and global and system config disabled. The
# machine's own declaration is never read. Usage:
# make_engine_fixture <scratch dir> <repository root>; prints the XDG_CONFIG_HOME.
make_engine_fixture() {
  local base repo xdg revision source_dir
  base=$(cd "$1" && pwd -P) || return 1
  source_dir="$2/scripts/tests/fixtures/lanes-engine"
  repo="$base/engine-repo"
  xdg="$base/engine-xdg"
  mkdir -p "$repo" "$xdg/harness-core" || return 1
  cp "$source_dir/adapter.json" "$source_dir/engine.py" "$source_dir/model-policy.json" "$repo/" || return 1
  revision=$(
    for name in $(compgen -e); do
      case "$name" in (GIT_*) unset "$name" ;; esac
    done
    export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
    git -C "$repo" -c init.defaultBranch=main init -q &&
      git -C "$repo" add adapter.json engine.py model-policy.json &&
      git -C "$repo" -c user.name=pool-gate-test -c user.email=pool-gate-test@example.invalid \
        commit -q -m "Pin the engine fixture" &&
      git -C "$repo" rev-parse HEAD
  ) || return 1
  python3 -c '
import hashlib, json, sys
adapter, revision, out = sys.argv[1:]
with open(adapter, "rb") as handle:
    digest = hashlib.sha256(handle.read()).hexdigest()
with open(out, "w") as handle:
    json.dump({"schema": "second-family-engine/v1", "adapter": adapter,
               "revision": revision, "sha256": digest}, handle)
' "$repo/adapter.json" "$revision" "$xdg/harness-core/second-family-engine.json" || return 1
  printf '%s\n' "$xdg"
}

# pool-gate asks the engine for second-family patterns: the fixture declaration
# serves the real gate's --print-pattern calls below.
ENGINE_XDG=$(make_engine_fixture "$TMP" "$ROOT") || { echo "FAIL: engine fixture could not be built"; exit 1; }
# roll-queue asks the engine for its launch argv, pool and ~/.omp root: every run
# below sees the fixture declaration unless a case names another.
export XDG_CONFIG_HOME="$ENGINE_XDG"
# The ~/.omp root comes from the engine's roots operation, which only represents
# plain path segments; a HOME it cannot represent is refused (see the quoted HOME
# case below), so the suite's own HOME is plain.
QUOTED_HOME="$TMP/home \"quoted\" \\backslash"
HOME="$TMP/home-plain"
mkdir -p "$HOME"
# The guard asks the declared engine about the non-Claude model; the git stand-in
# forwards the engine verification's three read forms to the real git.
export XDG_CONFIG_HOME="$ENGINE_XDG"
POOL_TEST_ENGINE_REPO="$(cd "$TMP" && pwd -P)/engine-repo"
POOL_TEST_REAL_GIT="$(command -v git)"
export POOL_TEST_ENGINE_REPO POOL_TEST_REAL_GIT
mkdir -p "$HOME/.claude/hooks"
: > "$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs"
BIN="$TMP/bin"
mkdir -p "$BIN"
SHIM_LOG="$TMP/shim.log"
: > "$SHIM_LOG"
for cmd in codex gh omp; do
  cat > "$BIN/$cmd" <<EOF
#!/usr/bin/env bash
printf '%s\n' "$cmd \$*" >> "$SHIM_LOG"
echo "shim: unexpected live call: $cmd" >&2
exit 97
EOF
  chmod +x "$BIN/$cmd"
done
COMMON_DIR="$TMP/known-git-common"
mkdir -p "$COMMON_DIR"
COMMON_DIR_ABS=$(cd "$COMMON_DIR" && pwd -P)
REL_COMMON=$(python3 -c 'import os,sys; print(os.path.relpath(sys.argv[1], sys.argv[2]))' "$COMMON_DIR" "$ROOT")
# The engine facade verifies its pinned files with git inside the fixture
# repository; the shim hands exactly those calls to the real git.
REAL_GIT=$(command -v git)
ENGINE_REPO="$(cd "$TMP" && pwd -P)/engine-repo"
cat > "$BIN/git" <<EOF
#!/usr/bin/env bash
# The engine verification's three read forms reach the real git, unlogged.
if [ "\${1:-}" = -C ] && [ "\${2:-}" = "\${POOL_TEST_ENGINE_REPO:-}" ]; then
  case "\${3:-} \${4:-}" in
    "rev-parse --show-toplevel"|"cat-file blob"|"cat-file -t") exec "\$POOL_TEST_REAL_GIT" "\$@" ;;
  esac
fi
if [ "\$#" -ge 2 ] && [ "\$1" = -C ] && [ "\$2" = "$ENGINE_REPO" ]; then
  exec "$REAL_GIT" "\$@"
fi
if [ "\${ROLL_TEST_GIT_COMMON_FAIL:-0}" = 1 ]; then
  exit 1
fi
# The worktree's own git dir: the common dir (a main checkout's shape), unless
# ROLL_TEST_GIT_DIR_FAIL makes the lookup fail (1) or name no directory (missing).
if [ "\$#" -eq 4 ] && [ "\$1" = -C ] && [ "\$2" = "$ROOT" ] && [ "\$3" = rev-parse ] && [ "\$4" = --git-dir ]; then
  case "\${ROLL_TEST_GIT_DIR_FAIL:-0}" in
    1) exit 1 ;;
    missing) printf '%s\n' '$TMP/no-such-git-dir'; exit 0 ;;
  esac
  printf '%s\n' '$REL_COMMON'
  exit 0
fi
if [ "\$#" -eq 4 ] && [ "\$1" = -C ] && [ "\$2" = "$ROOT" ] && [ "\$3" = rev-parse ] && [ "\$4" = --git-common-dir ]; then
  printf '%s\n' '$REL_COMMON'
  exit 0
fi
if [ "\$1" = -C ] && [ "\$3" = rev-parse ] && [ "\$4" = HEAD ]; then
  if [ -n "\${ROLL_TEST_HEAD_MOVED_MARKER:-}" ] && [ -f "\$ROLL_TEST_HEAD_MOVED_MARKER" ]; then
    printf '%s\n' "\${ROLL_TEST_HEAD_AFTER:-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb}"
  else
    printf '%s\n' "\${ROLL_TEST_HEAD_BEFORE:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
  fi
  exit 0
fi
if [ "\$1" = -C ] && [ "\$3" = rev-parse ] && [ "\$4" = --verify ]; then
  tok="\$5"
  tok="\${tok%'^{commit}'}"
  tok_lc=\$(printf '%s' "\$tok" | tr 'A-F' 'a-f')
  for full in "\${ROLL_TEST_HEAD_BEFORE:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}" "\${ROLL_TEST_HEAD_AFTER:-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb}" "\${ROLL_TEST_CLAIMED_COMMIT:-}"; do
    [ -n "\$full" ] || continue
    full_lc=\$(printf '%s' "\$full" | tr 'A-F' 'a-f')
    case "\$full_lc" in
      "\$tok_lc"*) printf '%s\n' "\$full"; exit 0 ;;
    esac
  done
  exit 1
fi
# The row's gate base record (scripts/row_base.py checks it). These answer
# silently, so "never invokes git" still means the lane's own git calls.
FIXTURE_BASE=cccccccccccccccccccccccccccccccccccccccc
FOREIGN_BASE=dddddddddddddddddddddddddddddddddddddddd
ORIGIN_FORK=eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee
if [ "\$1" = -C ] && [ "\$3" = cat-file ] && [ "\$4" = -t ]; then
  case "\$5" in
    "\$FIXTURE_BASE"|"\$FOREIGN_BASE"|"\$ORIGIN_FORK") printf '%s\n' commit; exit 0 ;;
  esac
  exit 1
fi
if [ "\$1" = -C ] && [ "\$3" = merge-base ] && [ "\$4" = --is-ancestor ]; then
  case "\$5" in
    "\$FIXTURE_BASE"|"\$ORIGIN_FORK") exit 0 ;;
  esac
  exit 1
fi
if [ "\$1" = -C ] && [ "\$3" = merge-base ] && [ "\$4" = HEAD ] && [ "\$5" = refs/remotes/origin/main ]; then
  printf '%s\n' "\$ORIGIN_FORK"
  exit 0
fi
printf '%s\n' "git \$*" >> "$SHIM_LOG"
exit 97
EOF
chmod +x "$BIN/git"

SCRATCH="$TMP/scratch"
JOB=JOB1
ROUND=1
mkdir -p "$SCRATCH/$JOB"
SCRATCH_ABS=$(cd "$SCRATCH" && pwd -P)
ln -s "$ROOT" "$SCRATCH/$JOB/worktree"
printf 'brief body\n' > "$SCRATCH/$JOB/brief-$ROUND.md"

# --- resolved kind: a brief marker cannot bypass fix-round admission ---
for marker_round in 1 next 2; do
  marker_scratch="$TMP/marker-$marker_round"
  mkdir -p "$marker_scratch/MARKER"
  ln -s "$ROOT" "$marker_scratch/MARKER/worktree"
  printf 'ROUND KIND: evidence-only\n' > "$marker_scratch/MARKER/brief-$marker_round.md"
  rc=0
  PATH="$BIN:$PATH" "$SCRIPT" --dry-run --attended --scratch "$marker_scratch" MARKER "$marker_round" \
    >"$TMP/marker-$marker_round.out" 2>"$TMP/marker-$marker_round.err" || rc=$?
  if [ "$marker_round" = 2 ]; then
    assert_rc 0 "$rc" "resolved evidence kind round 2: fix plan succeeds"
    assert_has "$(cat "$TMP/marker-$marker_round.out")" "DRY-RUN" "resolved evidence kind round 2: plan emitted"
  else
    assert_rc 2 "$rc" "resolved evidence kind round $marker_round: launch refused"
    assert_has "$(cat "$TMP/marker-$marker_round.err")" \
      "roll-queue: evidence-only and --diff-main require a numeric fix round >=2" \
      "resolved evidence kind round $marker_round: named refusal"
    assert_eq "" "$(cat "$TMP/marker-$marker_round.out")" "resolved evidence kind round $marker_round: no launch plan"
  fi
  if [ -e "$marker_scratch/dispatch/MARKER-r$marker_round.head" ]; then
    fail "resolved evidence kind round $marker_round: admission never publishes"
  else
    pass "resolved evidence kind round $marker_round: admission never publishes"
  fi
done
# --- end resolved kind cases ---

# --- round-head writer: detached waiter publishes before pool admission ---
RH_PREREQ="$TMP/rh-prereq"
printf '#!/bin/sh\nexit 0\n' > "$RH_PREREQ"
chmod +x "$RH_PREREQ"
RH_GATE="$TMP/rh-gate"
cat > "$RH_GATE" <<'RH'
#!/bin/sh
cat "$RH_RECORD" > "$RH_ENTERED"
exit 1
RH
chmod +x "$RH_GATE"
for rh_case in new identical conflict malformed; do
  rh_scratch="$TMP/round-head-$rh_case"
  mkdir -p "$rh_scratch/RH" "$rh_scratch/dispatch"
  ln -s "$ROOT" "$rh_scratch/RH/worktree"
  printf 'brief\n' > "$rh_scratch/RH/brief-2.md"
  printf '%s\n' cccccccccccccccccccccccccccccccccccccccc > "$rh_scratch/dispatch/RH.base"
  rh_record="$rh_scratch/dispatch/RH-r2.head"
  case "$rh_case" in
    identical) printf '%s\n' aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa > "$rh_record" ;;
    conflict) printf '%s\n' cccccccccccccccccccccccccccccccccccccccc > "$rh_record" ;;
    malformed) printf 'bad\n' > "$rh_record" ;;
  esac
  rc=0
  PATH="$BIN:$PATH" ROLL_PREREQ="$RH_PREREQ" ROLL_GATE="$RH_GATE" \
    RH_RECORD="$rh_record" RH_ENTERED="$TMP/rh-entered-$rh_case" \
    "$SCRIPT" --attended --scratch "$rh_scratch" RH 2 >"$TMP/rh-$rh_case.out" 2>"$TMP/rh-$rh_case.err" || rc=$?
  assert_rc 0 "$rc" "round head $rh_case: parent queued"
  if wait_done "$rh_scratch/RH/RH-build-r2.done"; then
    case "$rh_case" in
      new|identical)
        assert_eq aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa "$(cat "$TMP/rh-entered-$rh_case")" \
          "round head $rh_case: captured pre-lane HEAD visible before gate entry"
        ;;
      *)
        assert_eq 2 "$(cat "$rh_scratch/RH/RH-build-r2.done")" "round head $rh_case: waiter refuses"
        assert_has "$(cat "$rh_scratch/RH/queue-r2.log")" "roll_queue_round_head_$rh_case" "round head $rh_case: named refusal"
        if [ -e "$TMP/rh-entered-$rh_case" ]; then fail "round head $rh_case: gate must not enter"; else pass "round head $rh_case: gate never entered"; fi
        ;;
    esac
  else
    fail "round head $rh_case: done file published"
  fi
done
rh_scratch="$TMP/round-head-dry"
mkdir -p "$rh_scratch/RH"
ln -s "$ROOT" "$rh_scratch/RH/worktree"
printf 'brief\n' > "$rh_scratch/RH/brief-2.md"
rc=0
PATH="$BIN:$PATH" "$SCRIPT" --dry-run --attended --scratch "$rh_scratch" RH 2 \
  >"$TMP/rh-dry.out" 2>"$TMP/rh-dry.err" || rc=$?
assert_rc 0 "$rc" "round head dry-run: plan succeeds"
if [ -e "$rh_scratch/dispatch/RH-r2.head" ]; then fail "round head dry-run: never publishes"; else pass "round head dry-run: never publishes"; fi
# --- end isolated round-head cases ---
FIX_ROUND=2
printf 'brief body\n' > "$SCRATCH/$JOB/brief-$FIX_ROUND.md"
rc=0
PATH="$BIN:$PATH" "$SCRIPT" --dry-run --unattended --scratch "$SCRATCH" "$JOB" "$FIX_ROUND" >"$TMP/fix-missing.out" 2>"$TMP/fix-missing.err" || rc=$?
assert_rc 2 "$rc" "unattended fix brief without history is refused"
assert_has "$(cat "$TMP/fix-missing.err")" "mk-fix-brief.py --unattended" "unattended refusal points at the renderer"
assert_eq "" "$(cat "$TMP/fix-missing.out")" "refused fix brief emits no dispatch"
rc=0
PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$FIX_ROUND" >"$TMP/fix-omitted.out" 2>"$TMP/fix-omitted.err" || rc=$?
assert_rc 2 "$rc" "fix brief without history is refused when mode is omitted"
assert_has "$(cat "$TMP/fix-omitted.err")" "mk-fix-brief.py --unattended" "omitted mode still requires history"
assert_eq "" "$(cat "$TMP/fix-omitted.out")" "omitted mode emits no dispatch"
rc=0
PATH="$BIN:$PATH" "$SCRIPT" --dry-run --attended --scratch "$SCRATCH" "$JOB" "$FIX_ROUND" >"$TMP/fix-attended.out" 2>"$TMP/fix-attended.err" || rc=$?
assert_rc 0 "$rc" "explicit attended fix brief dispatches without history"
printf 'History: make a new commit; never amend and never force-push. The orchestrator lands it with a plain push.\nbrief body\n' > "$SCRATCH/$JOB/brief-$FIX_ROUND.md"
rc=0
PATH="$BIN:$PATH" "$SCRIPT" --dry-run --unattended --scratch "$SCRATCH" "$JOB" "$FIX_ROUND" >"$TMP/fix-valid.out" 2>"$TMP/fix-valid.err" || rc=$?
assert_rc 0 "$rc" "unattended fix brief with history dispatches"
assert_has "$(cat "$TMP/fix-valid.out")" "DRY-RUN" "valid fix brief emits dispatch"
rc=0
PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$FIX_ROUND" >"$TMP/fix-valid-omitted.out" 2>"$TMP/fix-valid-omitted.err" || rc=$?
assert_rc 0 "$rc" "valid fix brief dispatches when mode is omitted"
printf 'custom history\nbrief body\n' > "$SCRATCH/$JOB/brief-$FIX_ROUND.md"
rc=0
PATH="$BIN:$PATH" "$SCRIPT" --dry-run --unattended --row-history 'custom history' --scratch "$SCRATCH" "$JOB" "$FIX_ROUND" >"$TMP/fix-override.out" 2>"$TMP/fix-override.err" || rc=$?
assert_rc 0 "$rc" "explicit row history dispatches"
BEFORE=$(find "$SCRATCH" -print | sort)

rc=0
out=$(PATH="$BIN:$PATH" env -u ROLL_MODEL "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/err") || rc=$?
assert_rc 0 "$rc" "dry-run exits 0: $(cat "$TMP/err")"
assert_eq "HANDBACK_DIR=$SCRATCH_ABS/handback/$JOB-r$ROUND" "$(printf '%s\n' "$out" | sed -n '/^HANDBACK_DIR=/p')" "dry-run prints the absolute per-lane handback dir"
assert_has "$out" "DRY-RUN" "dry-run prefixes planned commands"
assert_has "$out" "managed_hook_prereq.py" "dry-run names the prereq checker"
assert_has "$out" "--harness omp" "dry-run passes --harness omp"
assert_has "$out" "--running-argv-json" "dry-run passes --running-argv-json"
assert_has "$out" "pool-gate.sh" "dry-run names pool-gate.sh"
assert_has "$out" " xai " "dry-run uses the xai pool"
assert_has "$out" "--wait" "dry-run passes --wait to pool-gate"
assert_has "$out" "--queued-stderr $SCRATCH/$JOB/run-r$ROUND.err" "dry-run passes the separate diagnostic label"
assert_has "$out" "codex sandbox" "dry-run wraps the builder in codex sandbox"
assert_has "$out" " -C $ROOT " "dry-run makes the resolved worktree the sandbox cwd"
assert_has "$out" "--permission-profile lane" "dry-run names the inline permission profile (codex-cli >= 0.153 refuses to run without one)"
assert_has "$out" "permissions.lane.extends=" "dry-run extends the built-in :workspace profile"
assert_has "$out" ":workspace" "dry-run extends the built-in :workspace profile (value)"
assert_has "$out" "permissions.lane.network=" "dry-run grants builder network access"
assert_has "$out" "enabled=true" "dry-run grants builder network access (value)"
assert_has "$out" "permissions.lane.filesystem=" "dry-run sets explicit extra writable roots"
roots_rc=0
roots_line=$(printf '%s\n' "$out" | sed -n '/permissions\.lane\.filesystem=/ { s/^DRY-RUN //; p; }')
roots_value=$(
  eval "set -- $roots_line"
  for arg in "$@"; do
    case "$arg" in
      (permissions.lane.filesystem=*) printf '%s\n' "${arg#*=}" ;;
    esac
  done
)
ROOTS_VALUE="$roots_value" EXPECT_GIT_COMMON="$COMMON_DIR_ABS" EXPECT_OMP_ROOT="$HOME/.omp" EXPECT_HANDBACK="$SCRATCH_ABS/handback/$JOB-r$ROUND" EXPECT_DISPATCH="$SCRATCH_ABS/dispatch" python3 -c '
import os, tomllib

table = tomllib.loads("fs = " + os.environ["ROOTS_VALUE"])["fs"]
assert table == {
    os.environ["EXPECT_GIT_COMMON"]: "write",
    os.environ["EXPECT_OMP_ROOT"]: "write",
    os.environ["EXPECT_HANDBACK"]: "write",
    os.environ["EXPECT_DISPATCH"]: "read",
}, table
' || roots_rc=$?
assert_rc 0 "$roots_rc" "dry-run grants write on exactly the git common dir, ~/.omp, and the handback dir, keeps the dispatch records read-only, metacharacter-bearing paths intact"
assert_has "$out" " -- omp -p" "dry-run separates codex sandbox from OMP argv"
assert_has "$out" "< /dev/null" "dry-run closes builder stdin"
assert_has "$out" "omp -p" "dry-run plans omp -p"
assert_has "$out" "--model" "dry-run pins --model"
assert_has "$out" "xai-oauth/grok-4.7" "dry-run default model is xai-oauth/grok-4.7"
assert_has "$out" "--thinking" "dry-run pins thinking"
assert_has "$out" "--config" "dry-run passes the no-autobackground config overlay"
assert_has "$out" "--cap" "dry-run passes --cap"
assert_eq "" "$(cat "$SHIM_LOG")" "dry-run never launches codex/gh/omp"
AFTER=$(find "$SCRATCH" -print | sort)
assert_eq "$BEFORE" "$AFTER" "dry-run writes nothing under scratch"

# Relative scratch inputs still produce an absolute engine config path.
rc=0
relative_out=$(
  cd "$TMP"
  PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch ./scratch "$JOB" "$ROUND" 2>"$TMP/relative.err"
) || rc=$?
assert_rc 0 "$rc" "relative scratch dry-run exits 0"
assert_has "$relative_out" "--config $SCRATCH_ABS/$JOB/run-r$ROUND.omp-config.yml" \
  "relative scratch dry-run passes an absolute config path"
assert_eq "$BEFORE" "$(find "$SCRATCH" -print | sort)" "relative scratch dry-run writes nothing under scratch"

# Verify pool-gate invocation and pattern matching for default model (xai)
assert_has "$out" "pool-gate.sh xai --cap 6" "dry-run default model prints xai --cap 6"
assert_not_has "$out" "--deadline" "dry-run without --size omits --deadline"

rc=0
size_s_out=$(PATH="$BIN:$PATH" "$SCRIPT" --dry-run --size S --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/size-s.err") || rc=$?
assert_rc 0 "$rc" "--size S dry-run exits 0"
assert_has "$size_s_out" "--deadline 1800" "--size S passes --deadline 1800"

rc=0
size_m_out=$(PATH="$BIN:$PATH" "$SCRIPT" --dry-run --size M --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/size-m.err") || rc=$?
assert_rc 0 "$rc" "--size M dry-run exits 0"
assert_has "$size_m_out" "--deadline 3600" "--size M passes --deadline 3600"

rc=0
size_l_out=$(PATH="$BIN:$PATH" "$SCRIPT" --dry-run --size L --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/size-l.err") || rc=$?
assert_rc 0 "$rc" "--size L dry-run exits 0"
assert_has "$size_l_out" "--deadline 5400" "--size L passes --deadline 5400"

rc=0
PATH="$BIN:$PATH" "$SCRIPT" --dry-run --size Q --scratch "$SCRATCH" "$JOB" "$ROUND" >"$TMP/size-q.out" 2>"$TMP/size-q.err" || rc=$?
assert_rc 2 "$rc" "--size Q is refused"
assert_has "$(cat "$TMP/size-q.err")" "--size" "--size Q names --size"
assert_eq "" "$(cat "$TMP/size-q.out")" "--size Q emits no dispatch"
xai_pattern=$(XDG_CONFIG_HOME="$ENGINE_XDG" "$GATE_SCRIPT" --print-pattern xai)
python3 -c '
import re, sys
pattern = sys.argv[1]
assert re.search(pattern, sys.argv[2]), f"argv does not match xai pool pattern: {sys.argv[2]}"
' "$xai_pattern" "$out"
pass "dry-run default model argv matches xai pool pattern"

# XAI_CAP=3 honoured for xai
rc=0
xai_cap_out=$(XAI_CAP=3 PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/xai-cap.err") || rc=$?
assert_rc 0 "$rc" "XAI_CAP dry-run exits 0"
assert_has "$xai_cap_out" "pool-gate.sh xai --cap 3" "XAI_CAP=3 still honoured for xai"

# ROLL_POOL_CAP=2 overrides xai default and XAI_CAP
rc=0
override_xai_out=$(ROLL_POOL_CAP=2 XAI_CAP=3 PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/override-xai.err") || rc=$?
assert_rc 0 "$rc" "override xai dry-run exits 0"
assert_has "$override_xai_out" "pool-gate.sh xai --cap 2" "ROLL_POOL_CAP=2 overrides xai default and XAI_CAP"

# Gemini mapping and cap 4
rc=0
gemini_out=$(ROLL_MODEL=google-antigravity/gemini-3.8-flash PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/gemini.err") || rc=$?
assert_rc 0 "$rc" "gemini dry-run exits 0"
assert_has "$gemini_out" "pool-gate.sh gemini --cap 4" "dry-run with ROLL_MODEL=google-antigravity/gemini-3.8-flash prints pool-gate.sh gemini --cap 4"
gemini_pattern=$(XDG_CONFIG_HOME="$ENGINE_XDG" "$GATE_SCRIPT" --print-pattern gemini)
python3 -c '
import re, sys
pattern = sys.argv[1]
assert re.search(pattern, sys.argv[2]), f"argv does not match gemini pool pattern: {sys.argv[2]}"
' "$gemini_pattern" "$gemini_out"
pass "dry-run gemini argv matches gemini pool pattern"

# ROLL_POOL_CAP=2 overrides gemini default
rc=0
override_gemini_out=$(ROLL_MODEL=google-antigravity/gemini-3.8-flash ROLL_POOL_CAP=2 PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/override-gemini.err") || rc=$?
assert_rc 0 "$rc" "override gemini dry-run exits 0"
assert_has "$override_gemini_out" "pool-gate.sh gemini --cap 2" "ROLL_POOL_CAP=2 overrides gemini default"

# Codex mapping and cap 4
rc=0
codex_out=$(ROLL_MODEL=openai-codex/gpt-5.6-sol PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/codex.err") || rc=$?
assert_rc 0 "$rc" "codex dry-run exits 0"
assert_has "$codex_out" "pool-gate.sh openai-codex --cap 4" "dry-run with ROLL_MODEL=openai-codex/gpt-5.6-sol prints pool-gate.sh openai-codex --cap 4"
codex_pattern=$(XDG_CONFIG_HOME="$ENGINE_XDG" "$GATE_SCRIPT" --print-pattern openai-codex)
python3 -c '
import re, sys
pattern = sys.argv[1]
assert re.search(pattern, sys.argv[2]), f"argv does not match openai-codex pool pattern: {sys.argv[2]}"
' "$codex_pattern" "$codex_out"
pass "dry-run codex argv matches openai-codex pool pattern"

# ROLL_POOL_CAP=2 overrides codex default
rc=0
override_codex_out=$(ROLL_MODEL=openai-codex/gpt-5.6-sol ROLL_POOL_CAP=2 PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/override-codex.err") || rc=$?
assert_rc 0 "$rc" "override codex dry-run exits 0"
assert_has "$override_codex_out" "pool-gate.sh openai-codex --cap 2" "ROLL_POOL_CAP=2 overrides codex default"

# Unknown prefix refusal exits nonzero with clear stderr line and launches nothing
rc=0
unknown_dry_out=$(ROLL_MODEL=foo/bar PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" >"$TMP/unknown-dry.out" 2>"$TMP/unknown-dry.err") || rc=$?
assert_rc 2 "$rc" "unknown prefix foo/bar dry-run exits 2"
assert_eq "" "$(cat "$TMP/unknown-dry.out")" "unknown prefix emits no dispatch output"
assert_has "$(cat "$TMP/unknown-dry.err")" "lane_engine_pool_unknown" "unknown prefix emits the engine's refusal name"

rc=0
unknown_live_out=$(ROLL_MODEL=foo/bar PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --scratch "$SCRATCH" "$JOB" "$ROUND" >"$TMP/unknown-live.out" 2>"$TMP/unknown-live.err") || rc=$?
assert_rc 2 "$rc" "unknown prefix foo/bar live exits 2"
assert_eq "" "$(cat "$TMP/unknown-live.out")" "unknown prefix live launches nothing"
assert_has "$(cat "$TMP/unknown-live.err")" "lane_engine_pool_unknown" "unknown prefix live emits the engine's refusal name"
assert_not_has "$(cat "$TMP/unknown-live.err")" "hook not found" "unknown prefix live does not fail on missing hook"

# F1: Empty ROLL_MODEL refusal exits 2, emits stderr line, launches nothing
rc=0
empty_dry_out=$(ROLL_MODEL="" PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" >"$TMP/empty-dry.out" 2>"$TMP/empty-dry.err") || rc=$?
assert_rc 2 "$rc" "empty ROLL_MODEL dry-run exits 2"
assert_eq "" "$(cat "$TMP/empty-dry.out")" "empty ROLL_MODEL emits no dispatch output"
assert_has "$(cat "$TMP/empty-dry.err")" "roll-queue: empty model" "empty ROLL_MODEL dry-run emits refusal stderr"

rc=0
empty_live_out=$(ROLL_MODEL="" PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --scratch "$SCRATCH" "$JOB" "$ROUND" >"$TMP/empty-live.out" 2>"$TMP/empty-live.err") || rc=$?
assert_rc 2 "$rc" "empty ROLL_MODEL live exits 2"
assert_eq "" "$(cat "$TMP/empty-live.out")" "empty ROLL_MODEL live launches nothing"
assert_has "$(cat "$TMP/empty-live.err")" "roll-queue: empty model" "empty ROLL_MODEL live emits refusal stderr"
assert_not_has "$(cat "$TMP/empty-live.err")" "hook not found" "empty ROLL_MODEL live does not fail on missing hook"

# F2: Empty model remainder refusals for all three provider prefixes. roll-queue's
# own shape check does this (the engine would map the prefix to a pool and plan it).
for empty_pfx in "xai-oauth/" "google-antigravity/" "openai-codex/" "xai-oauth" "google-antigravity" "openai-codex"; do
  tag=$(printf '%s' "$empty_pfx" | tr -d '/')
  rc=0
  out_pfx=$(ROLL_MODEL="$empty_pfx" PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" >"$TMP/pfx-$tag.out" 2>"$TMP/pfx-$tag.err") || rc=$?
  assert_rc 2 "$rc" "empty model $empty_pfx dry-run exits 2"
  assert_eq "" "$(cat "$TMP/pfx-$tag.out")" "empty model $empty_pfx emits no dispatch output"
  assert_has "$(cat "$TMP/pfx-$tag.err")" "roll-queue: unknown model provider prefix: $empty_pfx" "empty model $empty_pfx emits refusal stderr"

  rc=0
  out_pfx_live=$(ROLL_MODEL="$empty_pfx" PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --scratch "$SCRATCH" "$JOB" "$ROUND" >"$TMP/pfx-$tag-live.out" 2>"$TMP/pfx-$tag-live.err") || rc=$?
  assert_rc 2 "$rc" "empty model $empty_pfx live exits 2"
  assert_eq "" "$(cat "$TMP/pfx-$tag-live.out")" "empty model $empty_pfx live launches nothing"
  assert_has "$(cat "$TMP/pfx-$tag-live.err")" "roll-queue: unknown model provider prefix: $empty_pfx" "empty model $empty_pfx live emits refusal stderr"
  assert_not_has "$(cat "$TMP/pfx-$tag-live.err")" "hook not found" "empty model $empty_pfx live does not fail on missing hook"
done

# F3: Invalid ROLL_POOL_CAP values (abc, -1, 0) refuse before launch in dry-run and live
for bad_cap in "abc" "-1" "0"; do
  rc=0
  out_cap=$(ROLL_POOL_CAP="$bad_cap" PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" >"$TMP/badcap-$bad_cap.out" 2>"$TMP/badcap-$bad_cap.err") || rc=$?
  assert_rc 2 "$rc" "invalid ROLL_POOL_CAP=$bad_cap dry-run exits 2"
  assert_eq "" "$(cat "$TMP/badcap-$bad_cap.out")" "invalid ROLL_POOL_CAP=$bad_cap emits no dispatch output"
  assert_has "$(cat "$TMP/badcap-$bad_cap.err")" "roll-queue: invalid pool cap: $bad_cap" "invalid ROLL_POOL_CAP=$bad_cap dry-run emits refusal stderr"

  rc=0
  out_cap_live=$(ROLL_POOL_CAP="$bad_cap" PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --scratch "$SCRATCH" "$JOB" "$ROUND" >"$TMP/badcap-$bad_cap-live.out" 2>"$TMP/badcap-$bad_cap-live.err") || rc=$?
  assert_rc 2 "$rc" "invalid ROLL_POOL_CAP=$bad_cap live exits 2"
  assert_eq "" "$(cat "$TMP/badcap-$bad_cap-live.out")" "invalid ROLL_POOL_CAP=$bad_cap live launches nothing"
  assert_has "$(cat "$TMP/badcap-$bad_cap-live.err")" "roll-queue: invalid pool cap: $bad_cap" "invalid ROLL_POOL_CAP=$bad_cap live emits refusal stderr"
  assert_not_has "$(cat "$TMP/badcap-$bad_cap-live.err")" "hook not found" "invalid ROLL_POOL_CAP=$bad_cap live does not fail on missing hook"
done

# F3: Invalid XAI_CAP=abc refuses before launch for xai in dry-run and live
rc=0
out_xai_bad=$(XAI_CAP=abc PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" >"$TMP/bad-xai-cap.out" 2>"$TMP/bad-xai-cap.err") || rc=$?
assert_rc 2 "$rc" "invalid XAI_CAP=abc dry-run exits 2"
assert_eq "" "$(cat "$TMP/bad-xai-cap.out")" "invalid XAI_CAP=abc emits no dispatch output"
assert_has "$(cat "$TMP/bad-xai-cap.err")" "roll-queue: invalid pool cap: abc" "invalid XAI_CAP=abc dry-run emits refusal stderr"

rc=0
out_xai_bad_live=$(XAI_CAP=abc PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --scratch "$SCRATCH" "$JOB" "$ROUND" >"$TMP/bad-xai-cap-live.out" 2>"$TMP/bad-xai-cap-live.err") || rc=$?
assert_rc 2 "$rc" "invalid XAI_CAP=abc live exits 2"
assert_eq "" "$(cat "$TMP/bad-xai-cap-live.out")" "invalid XAI_CAP=abc live launches nothing"
assert_has "$(cat "$TMP/bad-xai-cap-live.err")" "roll-queue: invalid pool cap: abc" "invalid XAI_CAP=abc live emits refusal stderr"
assert_not_has "$(cat "$TMP/bad-xai-cap-live.err")" "hook not found" "invalid XAI_CAP=abc live does not fail on missing hook"

rc=0
help_out=$("$SCRIPT" -h 2>"$TMP/help.err") || rc=$?
assert_rc 0 "$rc" "-h exits 0"
assert_has "$help_out" "usage:" "-h prints usage"
assert_has "$help_out" "provider prefix" "-h says the pool comes from the model's provider prefix"
assert_has "$help_out" "lane_engine_pool_unknown" "-h names the unknown-prefix refusal"
assert_has "$help_out" "lane_engine_default_model_missing, lane_engine_default_hook_missing" "-h names the missing-default refusals"
assert_has "$help_out" "ROLL_POOL_CAP" "-h documents ROLL_POOL_CAP override"

rc=0
PATH="$BIN:$PATH" "$SCRIPT" --dry-run "$JOB" "$ROUND" >/dev/null 2>"$TMP/noscratch.err" || rc=$?
assert_rc 2 "$rc" "missing scratch exits 2"

# An unresolved worktree is distinguishable from other exit-2 refusals.
MISSING_JOB=MISSINGJOB
rc=0
PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$MISSING_JOB" 1 \
  >"$TMP/worktree-unresolved.out" 2>"$TMP/worktree-unresolved.err" || rc=$?
assert_rc 2 "$rc" "unresolved worktree exits 2"
assert_eq "roll_queue_worktree_unresolved" "$(cat "$TMP/worktree-unresolved.err")" "unresolved worktree names refusal"
rc=0
PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --dry-run --attended --scratch "$SCRATCH" "$MISSING_JOB" 2 \
  >"$TMP/fix-worktree-unresolved.out" 2>"$TMP/fix-worktree-unresolved.err" || rc=$?
assert_rc 2 "$rc" "missing-brief fix with unresolved worktree exits 2"
assert_eq "roll_queue_worktree_unresolved" "$(cat "$TMP/fix-worktree-unresolved.err")" "missing-brief fix resolves worktree before reading kind"
assert_eq "" "$(cat "$TMP/fix-worktree-unresolved.out")" "unresolved fix plans nothing"

# With a regular brief, kind and history errors take precedence. A valid
# attended brief must still reach the same worktree checks as an absent one.
check_brief_refusal() {
  local job="$1" expected="$2" label="$3" rc=0
  shift 3
  PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$@" "$job" 2 \
    >"$TMP/brief.out" 2>"$TMP/brief.err" || rc=$?
  assert_rc 2 "$rc" "$label exits 2"
  assert_eq "$expected" "$(cat "$TMP/brief.err")" "$label names refusal"
  assert_eq "" "$(cat "$TMP/brief.out")" "$label plans nothing"
}
mkdir -p "$SCRATCH/$MISSING_JOB"
printf 'ROUND KIND: evidence-only\n' > "$SCRATCH/$MISSING_JOB/brief-2.md"
check_brief_refusal "$MISSING_JOB" "round_kind_invalid: round_kind_conflict" \
  "kind conflict before missing worktree" --round-kind code --attended
printf 'brief body\n' > "$SCRATCH/$MISSING_JOB/brief-2.md"
check_brief_refusal "$MISSING_JOB" \
  "roll-queue: unattended fix brief missing history instruction; render with scripts/mk-fix-brief.py --unattended" \
  "missing history before missing worktree" --unattended
check_brief_refusal "$MISSING_JOB" roll_queue_worktree_unresolved \
  "regular brief with unresolved worktree" --attended

# Each temporary-worktree spelling is outside this sandbox profile's boundary.
for tmp_case in literal-tmp literal-private-tmp symlink-into-private-tmp; do
  tmp_job="TMPJOB-$tmp_case"
  mkdir -p "$SCRATCH/$tmp_job"
  case "$tmp_case" in
    literal-tmp) ln -s /tmp "$SCRATCH/$tmp_job/worktree" ;;
    literal-private-tmp) ln -s "$PRIVATE_TMP_ROOT" "$SCRATCH/$tmp_job/worktree" ;;
    symlink-into-private-tmp)
      ln -s "$PRIVATE_TMP_TARGET" "$SCRATCH/$tmp_job/worktree"
      ;;
  esac
  rc=0
  PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$tmp_job" 1 \
    >"$TMP/$tmp_case.out" 2>"$TMP/$tmp_case.err" || rc=$?
  assert_rc 2 "$rc" "$tmp_case worktree exits 2"
  assert_eq "roll_queue_worktree_tmp_unconfined" "$(cat "$TMP/$tmp_case.err")" "$tmp_case worktree names refusal"
  rc=0
  PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --dry-run --attended --scratch "$SCRATCH" "$tmp_job" 2 \
    >"$TMP/fix-$tmp_case.out" 2>"$TMP/fix-$tmp_case.err" || rc=$?
  assert_rc 2 "$rc" "missing-brief fix $tmp_case worktree exits 2"
  assert_eq "roll_queue_worktree_tmp_unconfined" "$(cat "$TMP/fix-$tmp_case.err")" "missing-brief fix $tmp_case confines worktree before reading kind"
  assert_eq "" "$(cat "$TMP/fix-$tmp_case.out")" "unconfined fix $tmp_case plans nothing"
  printf 'brief body\n' > "$SCRATCH/$tmp_job/brief-2.md"
  check_brief_refusal "$tmp_job" roll_queue_worktree_tmp_unconfined \
    "regular brief with $tmp_case worktree" --attended
done

# A resolved, confined fix worktree still requires a readable brief before any
# history check or launch. Attended mode cannot turn a missing brief into code.
mkdir -p "$SCRATCH/MISSINGBRIEF"
ln -s "$ROOT" "$SCRATCH/MISSINGBRIEF/worktree"
rc=0
preview=$(PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" MISSINGBRIEF 1 \
  2>"$TMP/preview.err") || rc=$?
assert_rc 0 "$rc" "round-one preview without a brief plans as code"
assert_has "$preview" "DRY-RUN bash" "round-one preview plans the gate"
assert_has "$preview" "MISSINGBRIEF/brief-1.md" "round-one preview passes the future brief path"
for missing_brief_mode in --attended --unattended; do
  rc=0
  PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --dry-run "$missing_brief_mode" --scratch "$SCRATCH" MISSINGBRIEF 2 \
    >"$TMP/missing-brief.out" 2>"$TMP/missing-brief.err" || rc=$?
  assert_rc 2 "$rc" "resolved fix $missing_brief_mode missing brief exits 2"
  assert_has "$(cat "$TMP/missing-brief.err")" "round_kind_invalid:" "resolved fix $missing_brief_mode missing brief refuses kind"
  assert_eq "" "$(cat "$TMP/missing-brief.out")" "resolved fix $missing_brief_mode missing brief plans nothing"
done

# A failed git-common-dir lookup has its own fail-closed diagnostic.
rc=0
ROLL_TEST_GIT_COMMON_FAIL=1 PATH="$BIN:$PATH" HOME="$HOME" \
  "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" \
  >"$TMP/git-common-unresolved.out" 2>"$TMP/git-common-unresolved.err" || rc=$?
assert_rc 2 "$rc" "unresolved git common dir exits 2"
assert_eq "roll_queue_git_common_dir_unresolved" "$(cat "$TMP/git-common-unresolved.err")" \
  "unresolved git common dir names refusal"

# So does a git dir lookup that fails or names no directory: nothing is planned.
for git_dir_case in 1 missing; do
  rc=0
  ROLL_TEST_GIT_DIR_FAIL=$git_dir_case PATH="$BIN:$PATH" HOME="$HOME" \
    "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" \
    >"$TMP/git-dir-unresolved.out" 2>"$TMP/git-dir-unresolved.err" || rc=$?
  assert_rc 2 "$rc" "unresolved git dir ($git_dir_case) exits 2"
  assert_eq "roll_queue_git_dir_unresolved: git rev-parse --git-dir names no directory for $ROOT" \
    "$(cat "$TMP/git-dir-unresolved.err")" "unresolved git dir ($git_dir_case) names roll_queue_git_dir_unresolved"
  assert_eq "" "$(cat "$TMP/git-dir-unresolved.out")" "unresolved git dir ($git_dir_case) plans nothing"
done

# Dependency refusal is checked before any builder argv can be emitted.
NO_CODEX_BIN="$TMP/no-codex-bin"
mkdir -p "$NO_CODEX_BIN"
# The engine facade needs the python the suite runs under, not the system one on /usr/bin.
# The guard asks the engine facade, which needs the interpreter this suite runs, even
# on a stripped PATH: link it into the stripped folder (codex stays absent).
ln -s "$(command -v python3)" "$NO_CODEX_BIN/python3"
rc=0
PATH="$NO_CODEX_BIN:/usr/bin:/bin" HOME="$HOME" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" \
  >"$TMP/no-codex.out" 2>"$TMP/no-codex.err" || rc=$?
assert_rc 69 "$rc" "missing codex exits 69"
assert_eq "roll_queue_codex_missing" "$(cat "$TMP/no-codex.err")" "missing codex names refusal"
assert_eq "" "$(cat "$TMP/no-codex.out")" "missing codex emits no fallback argv"

# Every live launch below reads its row's gate base record, which
# roll-dispatch.sh writes before it queues the lane; seed a valid one per job.
FIXTURE_BASE=cccccccccccccccccccccccccccccccccccccccc
mkdir -p "$SCRATCH/dispatch"
for seeded_job in "$JOB" JOB-PREREQ JOB-SIZE-M JOB-NOSIZE JOB-NOSIZE-BASH JOB-STALE JOB75 \
  JOB-CAP JOB-SUCCESS PARENT-session PARENT-code PARENT-unknown JOB-CLAIM-STALE \
  JOB-CLAIM-MOVED JOB-ERROR JOB-SILENT; do
  printf '%s\n' "$FIXTURE_BASE" > "$SCRATCH/dispatch/$seeded_job.base"
done

# --- live path: abort on non-cap pool-gate failure (F2) ---

mkdir -p "$HOME/.claude/hooks"
: > "$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs"

PREREQ_STUB="$TMP/prereq-stub"
cat > "$PREREQ_STUB" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
chmod +x "$PREREQ_STUB"

PREREQ_FAIL_STUB="$TMP/prereq-fail-stub"
cat > "$PREREQ_FAIL_STUB" <<'EOF'
#!/usr/bin/env bash
exit 42
EOF
chmod +x "$PREREQ_FAIL_STUB"
JOB_PREREQ=JOB-PREREQ
mkdir -p "$SCRATCH/$JOB_PREREQ"
ln -s "$ROOT" "$SCRATCH/$JOB_PREREQ/worktree"
printf 'brief body\n' > "$SCRATCH/$JOB_PREREQ/brief-1.md"
rc=0
PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_FAIL_STUB" \
  "$SCRIPT" --scratch "$SCRATCH" "$JOB_PREREQ" 1 >"$TMP/prereq.out" 2>"$TMP/prereq.err" || rc=$?
assert_rc 42 "$rc" "prereq refusal exits 42"
assert_eq 42 "$(cat "$SCRATCH/$JOB_PREREQ/$JOB_PREREQ-build-r1.done")" "prereq refusal publishes exit 42"

GATE_LOG="$TMP/gate.log"
: > "$GATE_LOG"
GATE_STUB="$TMP/pool-gate-stub"
cat > "$GATE_STUB" <<EOF
#!/usr/bin/env bash
printf '%s\n' "pool-gate \$*" >> "$GATE_LOG"
echo "auth failed: bad argv" >&2
exit 1
EOF
chmod +x "$GATE_STUB"

: > "$SHIM_LOG"
rc=0
q_out=$(PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" ROLL_GATE="$GATE_STUB" \
  "$SCRIPT" --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/qlive.err") || rc=$?
assert_rc 0 "$rc" "queue live parent exits 0 (backgrounded)"
if [ -d "$SCRATCH_ABS/handback/$JOB-r$ROUND" ]; then
  handback_created=1
else
  handback_created=0
fi
assert_eq 1 "$handback_created" "live queue creates the per-lane handback dir"
assert_eq "bash:
  autoBackground:
    enabled: false
    thresholdMs: 60000
async:
  enabled: false" \
  "$(cat "$SCRATCH/$JOB/run-r$ROUND.omp-config.yml")" \
  "live queue writes the no-autobackground config overlay"
assert_has "$q_out" "QUEUED $JOB r$ROUND" "queue live prints QUEUED"

meta="$SCRATCH/$JOB/run-r$ROUND.meta"
qlog="$SCRATCH/$JOB/queue-r$ROUND.log"
found=0
n=0
while [ "$n" -lt 50 ]; do
  if [ -f "$meta" ] && grep -q 'exit=1' "$meta"; then
    found=1
    break
  fi
  sleep 0.1
  n=$((n + 1))
done
assert_eq 1 "$found" "F2 retry loop records exit=1"
abort_done="$SCRATCH/$JOB/$JOB-build-r$ROUND.done"
if wait_done "$abort_done"; then
  assert_eq 1 "$(cat "$abort_done")" "first-call death publishes exit 1"
else
  fail "first-call death publishes a done file"
fi
if [ -f "$qlog" ]; then
  qlog_txt=$(cat "$qlog")
else
  qlog_txt=""
fi
assert_has "$qlog_txt" "abort attempt=1 exit=1" "F2 aborts on non-cap exit 1"
case "$qlog_txt" in
  *"refused attempt=2"*) fail "F2 does not retry a non-cap failure" ;;
  *) pass "F2 does not retry a non-cap failure" ;;
esac
gate_lines=$(wc -l < "$GATE_LOG" | tr -d ' ')
assert_eq 1 "$gate_lines" "F2 pool-gate shim runs once"
assert_eq "" "$(cat "$SHIM_LOG")" "F2 live path never invokes gh/omp/git"

# --- live path: --size reaches inner deadline_flag / pool-gate argv ---

: > "$GATE_LOG"
: > "$SHIM_LOG"
JOB_SIZE_M=JOB-SIZE-M
mkdir -p "$SCRATCH/$JOB_SIZE_M"
ln -s "$ROOT" "$SCRATCH/$JOB_SIZE_M/worktree"
printf 'brief body\n' > "$SCRATCH/$JOB_SIZE_M/brief-1.md"
rc=0
PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" ROLL_GATE="$GATE_STUB" \
  "$SCRIPT" --size M --scratch "$SCRATCH" "$JOB_SIZE_M" 1 >"$TMP/qsize-m.out" 2>"$TMP/qsize-m.err" || rc=$?
assert_rc 0 "$rc" "--size M live parent exits 0 (backgrounded)"
assert_has "$(cat "$TMP/qsize-m.out")" "QUEUED $JOB_SIZE_M r1" "--size M live prints QUEUED"
size_m_done="$SCRATCH/$JOB_SIZE_M/$JOB_SIZE_M-build-r1.done"
if wait_done "$size_m_done"; then
  pass "--size M live publishes a done file"
else
  fail "--size M live publishes a done file"
fi
size_m_gate_lines=$(wc -l < "$GATE_LOG" | tr -d ' ')
assert_eq 1 "$size_m_gate_lines" "--size M live pool-gate shim runs once"
assert_has "$(cat "$GATE_LOG")" "--deadline 3600" "--size M live gate argv carries --deadline 3600"
assert_eq "" "$(cat "$SHIM_LOG")" "--size M live path never invokes gh/omp/git"

: > "$GATE_LOG"
: > "$SHIM_LOG"
JOB_NOSIZE=JOB-NOSIZE
mkdir -p "$SCRATCH/$JOB_NOSIZE"
ln -s "$ROOT" "$SCRATCH/$JOB_NOSIZE/worktree"
printf 'brief body\n' > "$SCRATCH/$JOB_NOSIZE/brief-1.md"
rc=0
PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" ROLL_GATE="$GATE_STUB" \
  "$SCRIPT" --scratch "$SCRATCH" "$JOB_NOSIZE" 1 >"$TMP/qnosize.out" 2>"$TMP/qnosize.err" || rc=$?
assert_rc 0 "$rc" "no-size live parent exits 0 (backgrounded)"
assert_has "$(cat "$TMP/qnosize.out")" "QUEUED $JOB_NOSIZE r1" "no-size live prints QUEUED"
nosize_done="$SCRATCH/$JOB_NOSIZE/$JOB_NOSIZE-build-r1.done"
if wait_done "$nosize_done"; then
  pass "no-size live publishes a done file"
else
  fail "no-size live publishes a done file"
fi
nosize_gate_lines=$(wc -l < "$GATE_LOG" | tr -d ' ')
assert_eq 1 "$nosize_gate_lines" "no-size live pool-gate shim runs once"
assert_not_has "$(cat "$GATE_LOG")" "--deadline" "no-size live gate argv carries no --deadline"
assert_eq "" "$(cat "$SHIM_LOG")" "no-size live path never invokes gh/omp/git"

bash32_major=$(/bin/bash -c 'printf %s "${BASH_VERSINFO[0]}"')
bash32_minor=$(/bin/bash -c 'printf %s "${BASH_VERSINFO[1]}"')
if [ "$bash32_major" -lt 4 ] || { [ "$bash32_major" -eq 4 ] && [ "$bash32_minor" -lt 4 ]; }; then
  : > "$GATE_LOG"
  : > "$SHIM_LOG"
  BASH_FIRST="$TMP/bash-first"
  mkdir -p "$BASH_FIRST"
  ln -s /bin/bash "$BASH_FIRST/bash"
  JOB_NOSIZE_BASH=JOB-NOSIZE-BASH
  mkdir -p "$SCRATCH/$JOB_NOSIZE_BASH"
  ln -s "$ROOT" "$SCRATCH/$JOB_NOSIZE_BASH/worktree"
  printf 'brief body\n' > "$SCRATCH/$JOB_NOSIZE_BASH/brief-1.md"
  rc=0
  PATH="$BASH_FIRST:$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" ROLL_GATE="$GATE_STUB" \
    "$SCRIPT" --scratch "$SCRATCH" "$JOB_NOSIZE_BASH" 1 >"$TMP/qnosize-bash.out" 2>"$TMP/qnosize-bash.err" || rc=$?
  assert_rc 0 "$rc" "no-size live under /bin/bash parent exits 0 (backgrounded)"
  assert_has "$(cat "$TMP/qnosize-bash.out")" "QUEUED $JOB_NOSIZE_BASH r1" "no-size live under /bin/bash prints QUEUED"
  nosize_bash_done="$SCRATCH/$JOB_NOSIZE_BASH/$JOB_NOSIZE_BASH-build-r1.done"
  if wait_done "$nosize_bash_done"; then
    pass "no-size live under /bin/bash publishes a done file"
  else
    fail "no-size live under /bin/bash publishes a done file"
  fi
  nosize_bash_gate_lines=$(wc -l < "$GATE_LOG" | tr -d ' ')
  assert_eq 1 "$nosize_bash_gate_lines" "no-size live under /bin/bash pool-gate shim runs once"
  assert_not_has "$(cat "$GATE_LOG")" "--deadline" "no-size live under /bin/bash gate argv carries no --deadline"
  assert_eq "" "$(cat "$SHIM_LOG")" "no-size live under /bin/bash never invokes gh/omp/git"
else
  pass "no-size live under /bin/bash does not apply: /bin/bash ${bash32_major}.${bash32_minor} is 4.4 or newer, so an empty array expansion under set -u does not abort"
fi

# --- live path: a stale done file is cleared before queuing ---

STALE_JOB=JOB-STALE
mkdir -p "$SCRATCH/$STALE_JOB"
ln -s "$ROOT" "$SCRATCH/$STALE_JOB/worktree"
printf 'brief body\n' > "$SCRATCH/$STALE_JOB/brief-1.md"
stale_done="$SCRATCH/$STALE_JOB/$STALE_JOB-build-r1.done"
printf '23\n' > "$stale_done"

STALE_GATE_LOG="$TMP/stale-gate.log"
: > "$STALE_GATE_LOG"
STALE_GATE_FIFO="$TMP/stale-gate.fifo"
mkfifo "$STALE_GATE_FIFO"
STALE_GATE_STUB="$TMP/pool-gate-stale-stub"
cat > "$STALE_GATE_STUB" <<EOF
#!/usr/bin/env bash
printf '%s\n' "pool-gate \$*" >> "$STALE_GATE_LOG"
# Open read-write so the open itself never blocks; the read waits for the
# test's release line.
exec 3<> "$STALE_GATE_FIFO"
read -r _ <&3
echo "auth failed: bad argv" >&2
exit 1
EOF
chmod +x "$STALE_GATE_STUB"

: > "$SHIM_LOG"
rc=0
PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" ROLL_GATE="$STALE_GATE_STUB" \
  "$SCRIPT" --scratch "$SCRATCH" "$STALE_JOB" 1 >"$TMP/stale-q.out" 2>"$TMP/stale-q.err" || rc=$?
assert_rc 0 "$rc" "stale done-file queue parent exits 0 (backgrounded)"
assert_has "$(cat "$TMP/stale-q.out")" "QUEUED $STALE_JOB r1" "stale done-file queue prints QUEUED"
held_n=0
while ! grep -q 'pool-gate' "$STALE_GATE_LOG" && [ "$held_n" -lt 50 ]; do
  sleep 0.1
  held_n=$((held_n + 1))
done
assert_has "$(cat "$STALE_GATE_LOG")" "pool-gate" "stale done-file gate stub started before the release"
if [ -e "$stale_done" ]; then
  fail "stale done file is absent while the queued gate is still blocked"
else
  pass "stale done file is absent while the queued gate is still blocked"
fi
exec 4<> "$STALE_GATE_FIFO"
printf 'go\n' >&4
exec 4<&-
if wait_done "$stale_done"; then
  assert_eq 1 "$(cat "$stale_done")" "stale done-file queue publishes the fresh exit"
else
  fail "stale done-file queue publishes the fresh exit"
fi
stale_gate_lines=$(wc -l < "$STALE_GATE_LOG" | tr -d ' ')
assert_eq 1 "$stale_gate_lines" "stale done-file queue pool-gate shim runs once"
assert_eq "" "$(cat "$SHIM_LOG")" "stale done-file queue never invokes gh/omp/git"

# --- live path: --wait exit 75 is terminal (no outer retry) ---

GATE75_LOG="$TMP/gate75.log"
: > "$GATE75_LOG"
GATE75_STUB="$TMP/pool-gate-75-stub"
cat > "$GATE75_STUB" <<EOF
#!/usr/bin/env bash
printf '%s\n' "pool-gate \$*" >> "$GATE75_LOG"
echo "pool-gate: cap 6 reached — waited 0s, giving up (exit 75)" >&2
exit 75
EOF
chmod +x "$GATE75_STUB"

JOB75=JOB75
ROUND75=1
mkdir -p "$SCRATCH/$JOB75"
ln -s "$ROOT" "$SCRATCH/$JOB75/worktree"
printf 'brief body\n' > "$SCRATCH/$JOB75/brief-$ROUND75.md"

: > "$SHIM_LOG"
rc=0
q75_out=$(PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" ROLL_GATE="$GATE75_STUB" \
  "$SCRIPT" --scratch "$SCRATCH" "$JOB75" "$ROUND75" 2>"$TMP/q75.err") || rc=$?
assert_rc 0 "$rc" "queue exit-75 parent exits 0 (backgrounded)"
assert_has "$q75_out" "QUEUED $JOB75 r$ROUND75" "queue exit-75 prints QUEUED"

meta75="$SCRATCH/$JOB75/run-r$ROUND75.meta"
qlog75="$SCRATCH/$JOB75/queue-r$ROUND75.log"
found75=0
n=0
while [ "$n" -lt 50 ]; do
  if [ -f "$meta75" ] && grep -q 'exit=75' "$meta75"; then
    found75=1
    break
  fi
  sleep 0.1
  n=$((n + 1))
done
assert_eq 1 "$found75" "waited exit 75 records exit=75"
giveup_done="$SCRATCH/$JOB75/$JOB75-build-r$ROUND75.done"
if wait_done "$giveup_done"; then
  assert_eq 75 "$(cat "$giveup_done")" "waited give-up publishes exit 75"
else
  fail "waited give-up publishes a done file"
fi
if [ -f "$qlog75" ]; then
  qlog75_txt=$(cat "$qlog75")
else
  qlog75_txt=""
fi
assert_has "$qlog75_txt" "gave up after pool-gate's --wait-max" "waited exit 75 is terminal in the queue log"
case "$qlog75_txt" in
  *"refused attempt=2"*) fail "waited exit 75 does not retry" ;;
  *) pass "waited exit 75 does not retry" ;;
esac
gate75_lines=$(wc -l < "$GATE75_LOG" | tr -d ' ')
assert_eq 1 "$gate75_lines" "waited exit 75 pool-gate shim runs once"
assert_eq "" "$(cat "$SHIM_LOG")" "waited exit 75 live path never invokes gh/omp/git"

GATE_CAP_STUB="$TMP/pool-gate-cap-stub"
cat > "$GATE_CAP_STUB" <<'EOF'
#!/usr/bin/env bash
echo 'pool-gate: cap 6 reached' >&2
exit 0
EOF
chmod +x "$GATE_CAP_STUB"
JOB_CAP=JOB-CAP
mkdir -p "$SCRATCH/$JOB_CAP"
ln -s "$ROOT" "$SCRATCH/$JOB_CAP/worktree"
printf 'brief body\n' > "$SCRATCH/$JOB_CAP/brief-1.md"
rc=0
PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" \
  ROLL_GATE="$GATE_CAP_STUB" "$SCRIPT" --scratch "$SCRATCH" \
  "$JOB_CAP" 1 >"$TMP/qcap.out" 2>"$TMP/qcap.err" || rc=$?
assert_rc 0 "$rc" "cap-marked queue parent exits 0"
if wait_done "$SCRATCH/$JOB_CAP/$JOB_CAP-build-r1.done"; then
  assert_eq 1 "$(cat "$SCRATCH/$JOB_CAP/$JOB_CAP-build-r1.done")" "cap-marked abort publishes nonzero exit"
else
  fail "cap-marked abort publishes a done file"
fi

# --- live path: successful streams become lane-result envelopes ---

GATE_SUCCESS_STUB="$TMP/pool-gate-success-stub"
cat > "$GATE_SUCCESS_STUB" <<EOF
#!/usr/bin/env bash
cat "$COMPLETED_FIXTURE"
exit 0
EOF
chmod +x "$GATE_SUCCESS_STUB"

JOB_SUCCESS=JOB-SUCCESS
mkdir -p "$SCRATCH/$JOB_SUCCESS"
ln -s "$ROOT" "$SCRATCH/$JOB_SUCCESS/worktree"
printf 'brief body\n' > "$SCRATCH/$JOB_SUCCESS/brief-1.md"
rc=0
success_out=$(PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" \
  ROLL_GATE="$GATE_SUCCESS_STUB" ROLL_THINKING=medium \
  CLAUDE_SESSION_ID=11111111-2222-3333-4444-555555555555 \
  "$SCRIPT" --scratch "$SCRATCH" --parent-session AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE \
  "$JOB_SUCCESS" 1 2>"$TMP/qsuccess.err") || rc=$?
assert_rc 0 "$rc" "successful queue parent exits 0"
assert_has "$success_out" "QUEUED $JOB_SUCCESS r1" "successful queue prints QUEUED"
success_meta="$SCRATCH/$JOB_SUCCESS/run-r1.meta"
found_success=0
n=0
while [ "$n" -lt 50 ]; do
  if [ -f "$success_meta" ] && grep -q 'exit=0' "$success_meta"; then
    found_success=1
    break
  fi
  sleep 0.1
  n=$((n + 1))
done
assert_eq 1 "$found_success" "successful queue records completion"
success_done="$SCRATCH/$JOB_SUCCESS/$JOB_SUCCESS-build-r1.done"
if wait_done "$success_done"; then
  assert_eq 0 "$(cat "$success_done")" "successful queue publishes exit 0"
else
  fail "successful queue publishes a done file"
fi
wait_rc=0
wait_out=$(python3 "$ROOT/scripts/wait-lane" --scratch "$SCRATCH" --deadline 1 \
  --result "$JOB_SUCCESS:build:r1=$SCRATCH/$JOB_SUCCESS/run-r1.json" \
  "$JOB_SUCCESS:build:r1") || wait_rc=$?
assert_rc 0 "$wait_rc" "successful queue is waitable"
assert_has "$wait_out" "$JOB_SUCCESS:build r1 done exit=0" "wait-lane reads the successful completion"
ledger=$(cat "$SCRATCH/spawns.tsv")
assert_has "$ledger" "kind=build(omp -p --thinking medium --mode json)" "ledger records selected thinking"
assert_has "$ledger" "parent=aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee" "explicit parent wins and is normalized"
for parent_case in session code unknown; do
  parent_job="PARENT-$parent_case"
  mkdir -p "$SCRATCH/$parent_job"
  ln -s "$ROOT" "$SCRATCH/$parent_job/worktree"
  printf 'brief body\n' > "$SCRATCH/$parent_job/brief-1.md"
  case "$parent_case" in
    session)
      parent_env=(CLAUDE_SESSION_ID=ABCDEFAB-1111-2222-3333-444444444444 CLAUDE_CODE_SESSION_ID=55555555-6666-7777-8888-999999999999)
      expected_parent=abcdefab-1111-2222-3333-444444444444
      ;;
    code)
      parent_env=(CLAUDE_SESSION_ID=invalid CLAUDE_CODE_SESSION_ID=55555555-6666-7777-8888-999999999999)
      expected_parent=55555555-6666-7777-8888-999999999999
      ;;
    unknown)
      parent_env=(CLAUDE_SESSION_ID=invalid CLAUDE_CODE_SESSION_ID=invalid)
      expected_parent=unknown
      ;;
  esac
  rc=0
  env PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" \
    ROLL_GATE="$GATE_SUCCESS_STUB" "${parent_env[@]}" \
    "$SCRIPT" --scratch "$SCRATCH" "$parent_job" 1 >"$TMP/$parent_job.out" 2>"$TMP/$parent_job.err" || rc=$?
  assert_rc 0 "$rc" "$parent_case parent queue starts"
  if wait_done "$SCRATCH/$parent_job/$parent_job-build-r1.done"; then
    parent_line=$(grep -F "build:$parent_job r1" "$SCRATCH/spawns.tsv")
    assert_has "$parent_line" "parent=$expected_parent" "$parent_case parent resolution"
  else
    fail "$parent_case parent queue publishes a done file"
  fi
done
rc=0
PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --dry-run --scratch "$SCRATCH" \
  --parent-session invalid "$JOB" "$ROUND" >"$TMP/invalid-parent.out" 2>"$TMP/invalid-parent.err" || rc=$?
assert_rc 2 "$rc" "invalid explicit parent is rejected"
assert_has "$(cat "$TMP/invalid-parent.err")" "is not a session id" "invalid explicit parent names refusal"
queue_contract_rc=0
RESULT="$SCRATCH/$JOB_SUCCESS/run-r1.json" \
RAW="$SCRATCH/$JOB_SUCCESS/run-r1.events.jsonl" \
OUTPUT="$SCRATCH/$JOB_SUCCESS/run-r1.output.md" \
HANDBACK="$SCRATCH_ABS/handback/$JOB_SUCCESS-r1" \
REQUESTED="$MODEL" python3 -c '
import json
import os

with open(os.environ["RESULT"], encoding="utf-8") as handle:
    result = json.load(handle)
assert result == {
    "schema": "lane-result/v1",
    "requested_model": os.environ["REQUESTED"],
    "served_model": "grok-4.6",
    "completion_state": "completed",
    "exit_status": 0,
    "output_path": os.environ["OUTPUT"],
    "handback_path": os.environ["HANDBACK"],
    "raw_output_path": os.environ["RAW"],
}, result
for key in ("output_path", "handback_path", "raw_output_path"):
    assert os.path.exists(result[key]), (key, result[key])
' || queue_contract_rc=$?
assert_rc 0 "$queue_contract_rc" \
  "successful queue writes one structured result with existing artifact paths"
if cmp -s "$COMPLETED_FIXTURE" "$SCRATCH/$JOB_SUCCESS/run-r1.events.jsonl"; then
  pass "successful queue preserves raw OMP events separately"
else
  fail "successful queue preserves raw OMP events separately"
fi
assert_absent "$SCRATCH/$JOB_SUCCESS/pool-r1.log" "success has no duplicate pool log"

# Claimed commit vs HEAD on the build path.
CLAIMED_SHA="1111111111111111111111111111111111111111"
JOB_CLAIM_STALE=JOB-CLAIM-STALE
mkdir -p "$SCRATCH/$JOB_CLAIM_STALE"
ln -s "$ROOT" "$SCRATCH/$JOB_CLAIM_STALE/worktree"
printf 'brief body\n' > "$SCRATCH/$JOB_CLAIM_STALE/brief-1.md"
CLAIM_STALE_HB="$SCRATCH_ABS/handback/$JOB_CLAIM_STALE-r1"
GATE_CLAIM_STALE="$TMP/pool-gate-claim-stale-real"
cat > "$GATE_CLAIM_STALE" <<EOF
#!/usr/bin/env bash
mkdir -p "$CLAIM_STALE_HB"
printf 'landed %s\n' "$CLAIMED_SHA" > "$CLAIM_STALE_HB/handback.md"
cat "$COMPLETED_FIXTURE"
exit 0
EOF
chmod +x "$GATE_CLAIM_STALE"
rc=0
PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" \
  ROLL_GATE="$GATE_CLAIM_STALE" ROLL_TEST_CLAIMED_COMMIT="$CLAIMED_SHA" \
  "$SCRIPT" --scratch "$SCRATCH" "$JOB_CLAIM_STALE" 1 \
  >"$TMP/qclaim-stale.out" 2>"$TMP/qclaim-stale.err" || rc=$?
assert_rc 0 "$rc" "claimed-commit stale queue parent exits 0"
claim_stale_done="$SCRATCH/$JOB_CLAIM_STALE/$JOB_CLAIM_STALE-build-r1.done"
if wait_done "$claim_stale_done"; then
  assert_eq 87 "$(cat "$claim_stale_done")" "claimed commit with unchanged HEAD publishes exit 87"
else
  fail "claimed-commit stale queue publishes a done file"
fi

for claim_case in evidence-only suffix lowercase late; do
  claim_job="JOB-CLAIM-$claim_case"
  mkdir -p "$SCRATCH/$claim_job"
  printf '%s\n' "$FIXTURE_BASE" > "$SCRATCH/dispatch/$claim_job.base"
  ln -s "$ROOT" "$SCRATCH/$claim_job/worktree"
  claim_brief="$TMP/$claim_job.brief.md"
  claim_expected=87
  claim_round=1
  case "$claim_case" in
    evidence-only)
      printf 'brief body\nROUND KIND: evidence-only\nHistory: evidence-only; keep the clean launch HEAD, do not manufacture a commit; never amend and never force-push.\n' > "$claim_brief"
      claim_round=2
      claim_expected=0
      ;;
    suffix) printf 'ROUND KIND: evidence-only.\n' > "$claim_brief" ;;
    lowercase) printf 'round kind: evidence-only\n' > "$claim_brief" ;;
    late) printf 'brief body\n' > "$claim_brief" ;;
  esac
  claim_hb="$SCRATCH_ABS/handback/$claim_job-r$claim_round"
  claim_gate="$TMP/pool-gate-$claim_job"
  cat > "$claim_gate" <<EOF
#!/usr/bin/env bash
mkdir -p "$claim_hb"
printf 'landed %s\n' "$CLAIMED_SHA" > "$claim_hb/handback.md"
if [ "$claim_case" = late ]; then
  printf 'ROUND KIND: evidence-only\n' > "$claim_brief"
fi
cat "$COMPLETED_FIXTURE"
exit 0
EOF
  chmod +x "$claim_gate"
  if [ "$claim_case" = evidence-only ]; then
    rc=0
    PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" \
      ROLL_GATE="$claim_gate" ROLL_TEST_CLAIMED_COMMIT="$CLAIMED_SHA" \
      "$SCRIPT" --scratch "$SCRATCH" "$claim_job" 1 "$claim_brief" \
      >"$TMP/$claim_job-r1.out" 2>"$TMP/$claim_job-r1.err" || rc=$?
    assert_rc 2 "$rc" "round-1 evidence-only claim marker refuses"
    assert_has "$(cat "$TMP/$claim_job-r1.err")" \
      "roll-queue: evidence-only and --diff-main require a numeric fix round >=2" \
      "round-1 evidence-only claim marker names refusal"
    if [ -e "$SCRATCH/dispatch/$claim_job-r1.head" ]; then
      fail "round-1 evidence-only claim marker publishes no launch record"
    else
      pass "round-1 evidence-only claim marker publishes no launch record"
    fi
  fi
  rc=0
  PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" \
    ROLL_GATE="$claim_gate" ROLL_TEST_CLAIMED_COMMIT="$CLAIMED_SHA" \
    "$SCRIPT" --scratch "$SCRATCH" "$claim_job" "$claim_round" "$claim_brief" \
    >"$TMP/$claim_job.out" 2>"$TMP/$claim_job.err" || rc=$?
  assert_rc 0 "$rc" "$claim_case claimed-commit queue parent exits 0"
  claim_done="$SCRATCH/$claim_job/$claim_job-build-r$claim_round.done"
  if wait_done "$claim_done"; then
    assert_eq "$claim_expected" "$(cat "$claim_done")" \
      "$claim_case brief with unchanged HEAD publishes exit $claim_expected"
    if [ "$claim_case" = late ]; then
      assert_eq "ROUND KIND: evidence-only" "$(cat "$claim_brief")" \
        "fake lane changed the brief after starting"
    fi
  else
    fail "$claim_case claimed-commit queue publishes a done file"
  fi
done

JOB_CLAIM_MOVED=JOB-CLAIM-MOVED
mkdir -p "$SCRATCH/$JOB_CLAIM_MOVED"
ln -s "$ROOT" "$SCRATCH/$JOB_CLAIM_MOVED/worktree"
printf 'brief body\n' > "$SCRATCH/$JOB_CLAIM_MOVED/brief-1.md"
CLAIM_MOVED_HB="$SCRATCH_ABS/handback/$JOB_CLAIM_MOVED-r1"
HEAD_MOVED_MARKER="$TMP/roll-head-moved.marker"
rm -f "$HEAD_MOVED_MARKER"
GATE_CLAIM_MOVED="$TMP/pool-gate-claim-moved"
cat > "$GATE_CLAIM_MOVED" <<EOF
#!/usr/bin/env bash
mkdir -p "$CLAIM_MOVED_HB"
printf 'landed %s\n' "$CLAIMED_SHA" > "$CLAIM_MOVED_HB/handback.md"
: > "$HEAD_MOVED_MARKER"
cat "$COMPLETED_FIXTURE"
exit 0
EOF
chmod +x "$GATE_CLAIM_MOVED"
rc=0
PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" \
  ROLL_GATE="$GATE_CLAIM_MOVED" ROLL_TEST_CLAIMED_COMMIT="$CLAIMED_SHA" \
  ROLL_TEST_HEAD_MOVED_MARKER="$HEAD_MOVED_MARKER" \
  "$SCRIPT" --scratch "$SCRATCH" "$JOB_CLAIM_MOVED" 1 \
  >"$TMP/qclaim-moved.out" 2>"$TMP/qclaim-moved.err" || rc=$?
assert_rc 0 "$rc" "claimed-commit moved queue parent exits 0"
claim_moved_done="$SCRATCH/$JOB_CLAIM_MOVED/$JOB_CLAIM_MOVED-build-r1.done"
if wait_done "$claim_moved_done"; then
  assert_eq 0 "$(cat "$claim_moved_done")" "claimed commit with moved HEAD publishes exit 0"
else
  fail "claimed-commit moved queue publishes a done file"
fi

# An exit-0 OMP stream ending in an assistant error is a result refusal, not
# an admitted build.
GATE_ERROR_STUB="$TMP/pool-gate-error-stub"
cat > "$GATE_ERROR_STUB" <<EOF
#!/usr/bin/env bash
cat "$ERROR_FIXTURE"
exit 0
EOF
chmod +x "$GATE_ERROR_STUB"

JOB_ERROR=JOB-ERROR
mkdir -p "$SCRATCH/$JOB_ERROR"
ln -s "$ROOT" "$SCRATCH/$JOB_ERROR/worktree"
printf 'brief body\n' > "$SCRATCH/$JOB_ERROR/brief-1.md"
rc=0
error_out=$(PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" \
  ROLL_GATE="$GATE_ERROR_STUB" "$SCRIPT" --scratch "$SCRATCH" \
  "$JOB_ERROR" 1 2>"$TMP/qerror.err") || rc=$?
assert_rc 0 "$rc" "error-stream queue parent exits 0"
assert_has "$error_out" "QUEUED $JOB_ERROR r1" "error-stream queue prints QUEUED"
error_qlog="$SCRATCH/$JOB_ERROR/queue-r1.log"
found_error=0
n=0
while [ "$n" -lt 50 ]; do
  if [ -f "$error_qlog" ] && grep -q 'exit=83' "$error_qlog"; then
    found_error=1
    break
  fi
  sleep 0.1
  n=$((n + 1))
done
assert_eq 1 "$found_error" "error-stream queue records result refusal"
error_done="$SCRATCH/$JOB_ERROR/$JOB_ERROR-build-r1.done"
if wait_done "$error_done"; then
  assert_eq 83 "$(cat "$error_done")" "result refusal publishes exit 83"
else
  fail "result refusal publishes a done file"
fi
if [ ! -e "$SCRATCH/$JOB_ERROR/run-r1.json" ] && \
   [ ! -e "$SCRATCH/$JOB_ERROR/run-r1.output.md" ]; then
  pass "error-stream queue publishes no completed result or output"
else
  fail "error-stream queue publishes no completed result or output"
fi
if cmp -s "$ERROR_FIXTURE" "$SCRATCH/$JOB_ERROR/run-r1.events.jsonl"; then
  pass "error-stream queue preserves raw OMP events separately"
else
  fail "error-stream queue preserves raw OMP events separately"
fi
assert_absent "$SCRATCH/$JOB_ERROR/pool-r1.log" "failure has no duplicate pool log"

# A gate that prints nothing and exits 0 is a refused return, not a build.
GATE_SILENT_STUB="$TMP/pool-gate-silent-stub"
printf '#!/usr/bin/env bash\nexit 0\n' > "$GATE_SILENT_STUB"
chmod +x "$GATE_SILENT_STUB"
JOB_SILENT=JOB-SILENT
mkdir -p "$SCRATCH/$JOB_SILENT"
ln -s "$ROOT" "$SCRATCH/$JOB_SILENT/worktree"
printf 'brief body\n' > "$SCRATCH/$JOB_SILENT/brief-1.md"
rc=0
PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" \
  ROLL_GATE="$GATE_SILENT_STUB" "$SCRIPT" --scratch "$SCRATCH" \
  "$JOB_SILENT" 1 >"$TMP/qsilent.out" 2>"$TMP/qsilent.err" || rc=$?
assert_rc 0 "$rc" "silent-gate queue parent exits 0"
silent_qlog="$SCRATCH/$JOB_SILENT/queue-r1.log"
found_silent=0
n=0
while [ "$n" -lt 50 ]; do
  if [ -f "$silent_qlog" ] && grep -q 'exit=80' "$silent_qlog"; then
    found_silent=1
    break
  fi
  sleep 0.1
  n=$((n + 1))
done
assert_eq 1 "$found_silent" "silent-gate queue records lane_return_empty as exit 80"
silent_done="$SCRATCH/$JOB_SILENT/$JOB_SILENT-build-r1.done"
if wait_done "$silent_done"; then
  assert_eq 80 "$(cat "$silent_done")" "silent-gate publishes exit 80"
else
  fail "silent-gate publishes a done file"
fi
if [ ! -e "$SCRATCH/$JOB_SILENT/run-r1.json" ]; then
  pass "silent-gate queue publishes no completed result"
else
  fail "silent-gate queue publishes no completed result"
fi

# --- the row's gate base record: required and read-only, before anything is written ---

FOREIGN_BASE=dddddddddddddddddddddddddddddddddddddddd
NO_COMMIT_BASE=ffffffffffffffffffffffffffffffffffffffff
RQ_GATE_LOG="$TMP/rq-gate.log"
RQ_PREREQ_LOG="$TMP/rq-prereq.log"
RQ_GATE="$TMP/pool-gate-rq-stub"
cat > "$RQ_GATE" <<EOF
#!/usr/bin/env bash
printf '%s\n' "pool-gate \$*" >> "$RQ_GATE_LOG"
echo "auth failed: bad argv" >&2
exit 1
EOF
chmod +x "$RQ_GATE"
RQ_PREREQ="$TMP/prereq-rq-stub"
cat > "$RQ_PREREQ" <<EOF
#!/usr/bin/env bash
printf '%s\n' "prereq \$*" >> "$RQ_PREREQ_LOG"
exit 0
EOF
chmod +x "$RQ_PREREQ"
rq_case() { # name [parent]: a fresh scratch (under $TMP by default) holding one job whose worktree is this repository
  RQ_NAME="$1"
  RQ_SCRATCH="${2:-$TMP}/scratch-rq-$1"
  RQ_JOB="RQ-$1"
  mkdir -p "$RQ_SCRATCH/$RQ_JOB"
  ln -s "$ROOT" "$RQ_SCRATCH/$RQ_JOB/worktree"
  printf 'brief body\n' > "$RQ_SCRATCH/$RQ_JOB/brief-1.md"
  RQ_SCRATCH_ABS=$(cd "$RQ_SCRATCH" && pwd -P)
  RQ_RECORD="$RQ_SCRATCH_ABS/dispatch/$RQ_JOB.base"
  : > "$RQ_GATE_LOG"
  : > "$RQ_PREREQ_LOG"
}
rq_seed() { # contents (printf format argument) -> the record
  mkdir -p "$RQ_SCRATCH_ABS/dispatch"
  printf "$1" > "$RQ_RECORD"
}
rq_launch() { # [roll-queue flags...]; RQ_RC, $TMP/rq-<name>.out/.err; bounded at 10 s (124)
  RQ_RC=0
  PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$RQ_PREREQ" ROLL_GATE="$RQ_GATE" python3 -c '
import subprocess, sys
try:
    raise SystemExit(subprocess.run(sys.argv[1:], stdin=subprocess.DEVNULL, timeout=10).returncode)
except subprocess.TimeoutExpired:
    raise SystemExit(124)
' "$SCRIPT" "$@" --scratch "$RQ_SCRATCH" "$RQ_JOB" 1 >"$TMP/rq-$RQ_NAME.out" 2>"$TMP/rq-$RQ_NAME.err" || RQ_RC=$?
}
rq_assert_refused() { # label token
  local label="$1" token="$2" job_dir="$RQ_SCRATCH/$RQ_JOB"
  assert_rc 2 "$RQ_RC" "$label (exit 2)"
  assert_has "$(sed -n 1p "$TMP/rq-$RQ_NAME.err")" "$token: $RQ_RECORD" "$label (names $token and the record)"
  assert_not_has "$(cat "$TMP/rq-$RQ_NAME.out")" "QUEUED" "$label (no QUEUED line)"
  assert_absent "$job_dir/$RQ_JOB-build-r1.done" "$label (no done file)"
  assert_absent "$job_dir/run-r1.meta" "$label (no run-r1.meta)"
  assert_absent "$RQ_SCRATCH/spawns.tsv" "$label (no spawns.tsv)"
  assert_absent "$RQ_SCRATCH_ABS/handback/$RQ_JOB-r1" "$label (no hand-back dir)"
  assert_absent "$job_dir/run-r1.omp-config.yml" "$label (no lane config)"
  assert_absent "$job_dir/prereq-r1.txt" "$label (no prereq output)"
  assert_eq "" "$(cat "$RQ_PREREQ_LOG")" "$label (prereq never run)"
  assert_eq "" "$(cat "$RQ_GATE_LOG")" "$label (detached job never started)"
}

# C1
rq_case missing
rq_launch
rq_assert_refused "roll-queue refuses with no record" roll_queue_base_record_missing
assert_has "$(cat "$TMP/rq-$RQ_NAME.err")" "scripts/roll-dispatch.sh" \
  "roll-queue refuses with no record (points at scripts/roll-dispatch.sh)"

# C2
rq_case symlink
printf '%s\n' "$FIXTURE_BASE" > "$RQ_SCRATCH_ABS/elsewhere.base"
mkdir -p "$RQ_SCRATCH_ABS/dispatch"
ln -s "$RQ_SCRATCH_ABS/elsewhere.base" "$RQ_RECORD"
rq_launch
rq_assert_refused "roll-queue refuses a symlinked record" roll_queue_base_record_malformed

# C3
rq_case short
rq_seed 'ccccccc\n'
rq_launch
rq_assert_refused "roll-queue refuses a short or bare record (short)" roll_queue_base_record_malformed
rq_case bare
rq_seed "$FIXTURE_BASE"
rq_launch
rq_assert_refused "roll-queue refuses a short or bare record (bare)" roll_queue_base_record_malformed

# C4: the FIFO holds a valid line from a writer that keeps it open.
rq_case fifo
mkdir -p "$RQ_SCRATCH_ABS/dispatch"
mkfifo "$RQ_RECORD"
exec 7<> "$RQ_RECORD"
printf '%s\n' "$FIXTURE_BASE" >&7
rq_launch
exec 7>&-
assert_rc 2 "$RQ_RC" "roll-queue refuses a FIFO record without hanging (exit 2 within 10 s)"
rq_assert_refused "roll-queue refuses a FIFO record without hanging" roll_queue_base_record_malformed

# C5
rq_case nocommit
rq_seed "$NO_COMMIT_BASE\n"
rq_launch
rq_assert_refused "roll-queue refuses a record that names no commit" roll_queue_base_record_not_a_commit

# C6
rq_case foreign
rq_seed "$FOREIGN_BASE\n"
rq_launch
rq_assert_refused "roll-queue refuses a record that is not an ancestor of HEAD" roll_queue_base_record_not_ancestor

# C7: <scratch>/dispatch is a symlink into the worktree, which holds a valid record.
rq_case unconfined
RQ_INSIDE="$(mktemp -d "$ROOT/.test-roll-queue-unconfined.XXXXXX")"
printf '%s\n' "$FIXTURE_BASE" > "$RQ_INSIDE/$RQ_JOB.base"
ln -s "$RQ_INSIDE" "$RQ_SCRATCH_ABS/dispatch"
rq_launch
rq_assert_refused "roll-queue refuses a record that resolves inside the worktree" roll_queue_base_record_unconfined

# C7b: the scratch dir itself lies inside the worktree, so <scratch>/dispatch is
# a real directory (no symlink) holding a valid record. It sits under C7's
# directory, which the cleanup trap removes.
rq_case inside "$RQ_INSIDE"
rq_seed "$FIXTURE_BASE\n"
rq_launch
rq_assert_refused "roll-queue refuses a record whose scratch dir lies inside the worktree" roll_queue_base_record_unconfined

# C8
rq_case valid
rq_seed "$FIXTURE_BASE\n"
record_stat() { python3 -c 'import os, sys; s = os.lstat(sys.argv[1]); print(s.st_ino, s.st_mtime_ns, open(sys.argv[1], "rb").read().hex())' "$RQ_RECORD"; }
c8_before=$(record_stat)
rq_launch
assert_rc 0 "$RQ_RC" "roll-queue launches on a valid record and never rewrites it (exit 0)"
assert_has "$(cat "$TMP/rq-$RQ_NAME.out")" "QUEUED $RQ_JOB r1" "roll-queue launches on a valid record and never rewrites it (QUEUED)"
if wait_done "$RQ_SCRATCH/$RQ_JOB/$RQ_JOB-build-r1.done"; then
  pass "roll-queue launches on a valid record and never rewrites it (the job publishes a done file)"
else
  fail "roll-queue launches on a valid record and never rewrites it (the job publishes a done file)"
fi
assert_eq 1 "$(wc -l < "$RQ_GATE_LOG" | tr -d ' ')" "roll-queue launches on a valid record and never rewrites it (detached job ran once)"
assert_eq "$c8_before" "$(record_stat)" "roll-queue launches on a valid record and never rewrites it (bytes, inode and mtime unchanged)"

# C9
rq_case establish
rq_launch
rq_assert_refused "roll-queue never establishes a missing record" roll_queue_base_record_missing
assert_absent "$RQ_SCRATCH_ABS/dispatch" "roll-queue never establishes a missing record (no dispatch dir)"

# C10
rq_case dryrun
rc=0
c10_out=$(PATH="$BIN:$PATH" HOME="$HOME" "$SCRIPT" --dry-run --scratch "$RQ_SCRATCH" "$RQ_JOB" 1 2>"$TMP/rq-dryrun.err") || rc=$?
assert_rc 0 "$rc" "roll-queue dry-run needs no record (exit 0)"
assert_has "$c10_out" "HANDBACK_DIR=$RQ_SCRATCH_ABS/handback/$RQ_JOB-r1" "roll-queue dry-run needs no record (hand-back line)"
assert_has "$c10_out" "managed_hook_prereq.py" "roll-queue dry-run needs no record (prereq plan)"
assert_has "$c10_out" "pool-gate.sh xai --cap 6" "roll-queue dry-run needs no record (gate plan)"
assert_has "$c10_out" "DRY-RUN append $RQ_SCRATCH/spawns.tsv" "roll-queue dry-run needs no record (ledger plan)"
assert_eq "" "$(cat "$TMP/rq-dryrun.err")" "roll-queue dry-run needs no record (no refusal)"

# C12
rq_case beforefiles
rq_launch
assert_rc 2 "$RQ_RC" "roll-queue refuses before the hand-back dir, lane config and prereq output exist (exit 2)"
assert_absent "$RQ_SCRATCH_ABS/handback/$RQ_JOB-r1" "roll-queue refuses before the hand-back dir, lane config and prereq output exist (no hand-back dir)"
assert_absent "$RQ_SCRATCH/$RQ_JOB/run-r1.omp-config.yml" "roll-queue refuses before the hand-back dir, lane config and prereq output exist (no lane config)"
assert_absent "$RQ_SCRATCH/$RQ_JOB/prereq-r1.txt" "roll-queue refuses before the hand-back dir, lane config and prereq output exist (no prereq output)"
assert_absent "$RQ_SCRATCH/$RQ_JOB/pool-r1.log" "roll-queue refuses before the hand-back dir, lane config and prereq output exist (no pool log)"

# E1
rq_case beforetrap
rq_launch
assert_rc 2 "$RQ_RC" "roll-queue reads the record before the done-file trap is armed (exit 2)"
assert_absent "$RQ_SCRATCH/$RQ_JOB/$RQ_JOB-build-r1.done" "roll-queue reads the record before the done-file trap is armed"

# --- one lane per (row, round, worktree) key, and one lane per worktree ---
# Every job below runs in this repository through a symlinked worktree, so all
# of them share one worktree lock in KQ_SCRATCH. The hold gate blocks on a FIFO
# until kq_release (at most 30 s, so a failed run leaves no blocked stub), then
# fails (exit 1, no result).

KQ_SCRATCH="$TMP/scratch-key"
mkdir -p "$KQ_SCRATCH/dispatch"
KQ_SCRATCH_ABS=$(cd "$KQ_SCRATCH" && pwd -P)
KQ_GATE_LOG="$TMP/kq-gate.log"
: > "$KQ_GATE_LOG"
KQ_FIFO="$TMP/kq-gate.fifo"
mkfifo "$KQ_FIFO"
KQ_HOLD_GATE="$TMP/pool-gate-kq-hold"
cat > "$KQ_HOLD_GATE" <<EOF
#!/usr/bin/env bash
printf '%s\n' "pool-gate \$*" >> "$KQ_GATE_LOG"
exec 3<> "$KQ_FIFO"
read -r -t 30 _ <&3 || :
echo "auth failed: bad argv" >&2
exit 1
EOF
chmod +x "$KQ_HOLD_GATE"
KQ_LOCK_TAG=$(python3 -c 'import hashlib, os, sys; print(hashlib.sha256(os.fsencode(sys.argv[1])).hexdigest()[:24])' "$ROOT")
KQ_LOCK="$KQ_SCRATCH_ABS/locks/worktree-$KQ_LOCK_TAG.lock"
KQ_HOLDER="$KQ_SCRATCH_ABS/locks/worktree-$KQ_LOCK_TAG.holder"
kq_job() { # scratch id: a job whose worktree is this repository, with a valid base record
  mkdir -p "$1/dispatch"
  mkdir "$1/$2" || exit 1
  ln -s "$ROOT" "$1/$2/worktree"
  printf 'brief body\n' > "$1/$2/brief-1.md"
  printf '%s\n' "$FIXTURE_BASE" > "$1/dispatch/$2.base"
}
kq_queue() { # name gate scratch id [roll-queue flags...] -> KQ_RC, $TMP/kq-<name>.out/.err
  local name="$1" gate="$2" scratch="$3" job="$4"
  shift 4
  KQ_RC=0
  PATH="$BIN:$PATH" HOME="$HOME" ROLL_PREREQ="$PREREQ_STUB" ROLL_GATE="$gate" \
    "$SCRIPT" "$@" --scratch "$scratch" "$job" 1 >"$TMP/kq-$name.out" 2>"$TMP/kq-$name.err" || KQ_RC=$?
}
kq_first_err() { sed -n 1p "$TMP/kq-$1.err"; }
kq_pid() { sed -n 's/^pid=//p' "$KQ_SCRATCH/$1/lane-r1.key" 2>/dev/null || :; }
kq_gate_lines() { wc -l < "$KQ_GATE_LOG" | tr -d ' '; }
kq_wait_gate() { # lines: wait until the hold gate has started that many times
  local n=0
  while [ "$(kq_gate_lines)" -lt "$1" ] && [ "$n" -lt 50 ]; do
    sleep 0.1
    n=$((n + 1))
  done
}
kq_release() { # one line for one blocked hold gate; call only once it has started
  exec 4<> "$KQ_FIFO"
  printf 'go\n' >&4
  exec 4<&-
}
kq_wait_gone() { # pid
  local n=0
  while kill -0 "$1" 2>/dev/null && [ "$n" -lt 100 ]; do
    sleep 0.1
    n=$((n + 1))
  done
  if kill -0 "$1" 2>/dev/null; then return 1; fi
  return 0
}
kq_try_lock() { # lock path -> held | free
  python3 -c '
import fcntl, sys
with open(sys.argv[1], "a") as handle:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("held")
    else:
        print("free")
' "$1"
}
kq_dead_pid() { # a pid that has exited
  local pid
  sleep 0 &
  pid=$!
  wait "$pid" || :
  printf '%s\n' "$pid"
}
kq_record() { # id pid [worktree]: a well-formed record in KQ_SCRATCH
  printf 'roll-queue-key/v1\nrow=%s\nround=1\nworktree=%s\npid=%s\nresult=%s\n' \
    "$1" "${3:-$ROOT}" "$2" "$KQ_SCRATCH_ABS/$1/run-r1.json"
}

# K1: a second queue call for a key whose lane is waiting refuses by name.
kq_job "$KQ_SCRATCH" KQ-A
KQ_A_RESULT="$KQ_SCRATCH_ABS/KQ-A/run-r1.json"
KQ_A_DONE="$KQ_SCRATCH/KQ-A/KQ-A-build-r1.done"
kq_queue first "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-A
assert_rc 0 "$KQ_RC" "key: the first queue call for a key queues (exit 0)"
assert_has "$(cat "$TMP/kq-first.out")" "QUEUED KQ-A r1" "key: the first queue call for a key queues (QUEUED)"
kq_wait_gate 1
kq_a_pid=$(kq_pid KQ-A)
assert_eq "$(kq_record KQ-A "$kq_a_pid")" "$(cat "$KQ_SCRATCH/KQ-A/lane-r1.key")" \
  "key: the record names the row, round, worktree, waiter pid and result path"
if [ -n "$kq_a_pid" ] && kill -0 "$kq_a_pid" 2>/dev/null; then
  pass "key: the recorded pid is the live waiter"
else
  fail "key: the recorded pid is the live waiter (pid [$kq_a_pid])"
fi
assert_eq held "$(kq_try_lock "$KQ_LOCK")" "lock: the waiting lane holds the worktree's lock"
kq_a_record=$(cat "$KQ_SCRATCH/KQ-A/lane-r1.key")
kq_queue second "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-A
assert_rc 2 "$KQ_RC" "key: a second queue call for a live key refuses (exit 2)"
assert_has "$(kq_first_err second)" "roll_queue_key_live: KQ-A r1 worktree=$ROOT:" \
  "key: a second queue call for a live key refuses by name (roll_queue_key_live)"
assert_has "$(kq_first_err second)" "pid=$kq_a_pid result=$KQ_A_RESULT" \
  "key: the refusal prints the existing lane's pid and result path"
assert_not_has "$(cat "$TMP/kq-second.out")" "QUEUED" "key: the refused call prints no QUEUED line"
assert_eq "$kq_a_record" "$(cat "$KQ_SCRATCH/KQ-A/lane-r1.key")" "key: the refused call leaves the record as it was"
assert_absent "$KQ_A_DONE" "key: the refused call publishes no done file over the waiting lane"
kq_queue replace-live "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-A --replace-stale
assert_rc 2 "$KQ_RC" "key: --replace-stale never replaces a live key (exit 2)"
assert_has "$(kq_first_err replace-live)" "roll_queue_key_live: KQ-A r1 worktree=$ROOT:" \
  "key: --replace-stale never replaces a live key (roll_queue_key_live)"
assert_eq 1 "$(kq_gate_lines)" "key: the refused calls start no lane"

# K2: once the waiter's pid is gone with no result, a plain call refuses stale.
kq_release
if wait_done "$KQ_A_DONE"; then
  assert_eq 1 "$(cat "$KQ_A_DONE")" "key: the first lane ends without a result (exit 1)"
else
  fail "key: the first lane publishes a done file"
fi
if kq_wait_gone "$kq_a_pid"; then pass "key: the first lane's pid is gone"; else fail "key: the first lane's pid is gone"; fi
assert_eq free "$(kq_try_lock "$KQ_LOCK")" "lock: the lane releases the worktree's lock when it ends"
assert_absent "$KQ_HOLDER" "holder: the lane removes the holder record when it ends"
kq_queue stale-plain "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-A
assert_rc 2 "$KQ_RC" "key: a plain call for a stale key refuses (exit 2)"
assert_has "$(kq_first_err stale-plain)" "roll_queue_key_stale: KQ-A r1 worktree=$ROOT:" \
  "key: a plain call for a stale key refuses by name (roll_queue_key_stale)"
assert_has "$(kq_first_err stale-plain)" "pid=$kq_a_pid" "key: the stale refusal names the gone pid"
assert_has "$(kq_first_err stale-plain)" "--replace-stale" "key: the stale refusal names --replace-stale"
assert_eq 1 "$(cat "$KQ_A_DONE")" "key: the stale refusal leaves the ended lane's done file as it was"
assert_eq "$kq_a_record" "$(cat "$KQ_SCRATCH/KQ-A/lane-r1.key")" "key: the stale refusal leaves the record as it was"
assert_eq 1 "$(kq_gate_lines)" "key: the stale refusal starts no lane"

# K3: --replace-stale re-reads the pid and replaces the record; a plain call still refuses.
kq_pair() {
  python3 -B - "$@" <<'PY'
import os, sys
def identity(path):
    st = os.lstat(path)
    assert st.st_nlink == 1
    return f"{st.st_dev}:{st.st_ino}"
print("raw=" + identity(sys.argv[1]) + " err=" + identity(sys.argv[2]))
PY
}
kq_out="$KQ_SCRATCH/KQ-A/run-r1"
kq_first=$(kq_pair "$kq_out.events.jsonl" "$kq_out.err")
assert_eq "$kq_first" "$(cat "$kq_out.q1/id" 2>/dev/null || :)" "first pair has a recorded identity"
kq_queue replace "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-A --replace-stale
assert_rc 0 "$KQ_RC" "key: --replace-stale replaces a stale key (exit 0)"
assert_has "$(cat "$TMP/kq-replace.out")" "QUEUED KQ-A r1" "key: --replace-stale replaces a stale key (QUEUED)"
kq_wait_gate 2
assert_eq "auth failed: bad argv" "$(cat "$kq_out.q1/stderr" 2>/dev/null || :)" "archived diagnostics stay intact"
assert_eq "$kq_first" "$(kq_pair "$kq_out.q1/events.jsonl" "$kq_out.q1/stderr" 2>/dev/null || :)" "stale pair moved without copying"
kq_second=$(kq_pair "$kq_out.events.jsonl" "$kq_out.err")
assert_eq "$kq_second" "$(cat "$kq_out.q2/id" 2>/dev/null || :)" "replacement records identity before exec"
[ "$kq_first" != "$kq_second" ] && pass "replacement uses new inodes" || fail "replacement reused inodes"
kq_a2_pid=$(kq_pid KQ-A)
if [ -n "$kq_a2_pid" ] && [ "$kq_a2_pid" != "$kq_a_pid" ] && kill -0 "$kq_a2_pid" 2>/dev/null; then
  pass "key: the replaced record names the new live waiter"
else
  fail "key: the replaced record names the new live waiter (old [$kq_a_pid], new [$kq_a2_pid])"
fi
kq_queue after-replace "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-A
assert_rc 2 "$KQ_RC" "key: a plain call after --replace-stale still refuses (exit 2)"
assert_has "$(kq_first_err after-replace)" "roll_queue_key_live: KQ-A r1 worktree=$ROOT: a lane is already waiting or running: pid=$kq_a2_pid result=$KQ_A_RESULT" \
  "key: a plain call after --replace-stale still refuses (roll_queue_key_live, new pid)"

# K4: two lanes on one worktree cannot both hold the lock.
kq_job "$KQ_SCRATCH" KQ-B
kq_queue locked "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-B
assert_rc 2 "$KQ_RC" "lock: a second lane on a locked worktree refuses (exit 2)"
kq_a2_gate=$(sed -n 's/^gate=//p' "$KQ_HOLDER" 2>/dev/null || :)
if [ -n "$kq_a2_gate" ] && [ "$kq_a2_gate" != "$kq_a2_pid" ] && kill -0 "$kq_a2_gate" 2>/dev/null; then
  pass "lock: the holder record names the running gate's pid beside the waiter's"
else
  fail "lock: the holder record names the running gate's pid beside the waiter's (gate [$kq_a2_gate])"
fi
assert_has "$(kq_first_err locked)" "roll_queue_worktree_locked: $ROOT is held by another lane (lock $KQ_LOCK; holder: waiter pid=$kq_a2_pid gate pid=$kq_a2_gate gate pgid=$kq_a2_gate row=KQ-A round=1 result=$KQ_A_RESULT)" \
  "lock: a second lane on a locked worktree refuses by name (roll_queue_worktree_locked, holder)"
assert_not_has "$(cat "$TMP/kq-locked.out")" "QUEUED" "lock: the refused lane prints no QUEUED line"
assert_absent "$KQ_SCRATCH/KQ-B/lane-r1.key" "lock: the refused lane writes no key record"
assert_absent "$KQ_SCRATCH/KQ-B/KQ-B-build-r1.done" "lock: the refused lane publishes no done file"
assert_absent "$KQ_SCRATCH/KQ-B/run-r1.omp-config.yml" "lock: the refused lane writes no lane config"
assert_absent "$KQ_SCRATCH_ABS/handback/KQ-B-r1" "lock: the refused lane makes no hand-back dir"
assert_eq 2 "$(kq_gate_lines)" "lock: the refused lane starts nothing"
kq_release
if wait_done "$KQ_A_DONE"; then pass "key: the replacing lane publishes a done file"; else fail "key: the replacing lane publishes a done file"; fi
kq_wait_gone "$kq_a2_pid" || fail "key: the replacing lane's pid is gone"
assert_has "$(cat "$KQ_SCRATCH/KQ-A/queue-r1.log")" "abort attempt=2 exit=1" "replacement logs its ordinal"
kq_queue unlocked "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-B
assert_rc 0 "$KQ_RC" "lock: the second lane queues once the first has ended (exit 0)"
kq_wait_gate 3
kq_b_pid=$(kq_pid KQ-B)
kq_release
if wait_done "$KQ_SCRATCH/KQ-B/KQ-B-build-r1.done"; then pass "lock: the second lane runs"; else fail "lock: the second lane runs"; fi
kq_wait_gone "$kq_b_pid" || fail "lock: the second lane's pid is gone"

# K5: a key with a result is finished, with or without a record.
kq_job "$KQ_SCRATCH" KQ-F
kq_queue finished-first "$GATE_SUCCESS_STUB" "$KQ_SCRATCH" KQ-F
assert_rc 0 "$KQ_RC" "key: a lane that writes its result queues (exit 0)"
if wait_done "$KQ_SCRATCH/KQ-F/KQ-F-build-r1.done"; then
  assert_eq 0 "$(cat "$KQ_SCRATCH/KQ-F/KQ-F-build-r1.done")" "key: the finished lane publishes exit 0"
else
  fail "key: the finished lane publishes a done file"
fi
kq_wait_gone "$(kq_pid KQ-F)" || fail "key: the finished lane's pid is gone"
for flags in plain --replace-stale; do
  if [ "$flags" = plain ]; then
    kq_queue "finished-$flags" "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-F
  else
    kq_queue "finished-$flags" "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-F "$flags"
  fi
  assert_rc 2 "$KQ_RC" "key: a finished key refuses ($flags, exit 2)"
  assert_has "$(kq_first_err "finished-$flags")" "roll_queue_key_finished: KQ-F r1 worktree=$ROOT: result=$KQ_SCRATCH_ABS/KQ-F/run-r1.json exists; queue a new round" \
    "key: a finished key refuses by name ($flags, roll_queue_key_finished)"
done
if [ -f "$KQ_SCRATCH/KQ-F/run-r1.json" ]; then pass "key: the finished refusals keep the result"; else fail "key: the finished refusals keep the result"; fi
kq_job "$KQ_SCRATCH" KQ-LEGACY
printf '{}\n' > "$KQ_SCRATCH/KQ-LEGACY/run-r1.json"
kq_queue legacy "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-LEGACY --replace-stale
assert_rc 2 "$KQ_RC" "key: a result with no record is finished (exit 2)"
assert_has "$(kq_first_err legacy)" "roll_queue_key_finished: KQ-LEGACY r1" "key: a result with no record is finished (roll_queue_key_finished)"
assert_eq 3 "$(kq_gate_lines)" "key: the finished refusals start no lane"

# A stale key alone cannot authorize replacing evidence of uncertain ownership.
for collision in split bad-id gap ordinal hardlink symlink legacy output changed missing-id; do
  job="KQ-capture-$collision"
  kq_job "$KQ_SCRATCH" "$job"
  stem="$KQ_SCRATCH/$job/run-r1"
  kq_record "$job" "$kq_a_pid" > "$KQ_SCRATCH/$job/lane-r1.key"
  printf held > "$stem.events.jsonl"
  printf diagnostic > "$stem.err"
  mkdir "$stem.q1"
  kq_pair "$stem.events.jsonl" "$stem.err" > "$stem.q1/id"
  case "$collision" in
    split) mv "$stem.err" "$stem.q1/stderr" ;;
    bad-id) printf ' ' >> "$stem.q1/id" ;;
    gap) mv "$stem.q1" "$stem.q2" ;;
    ordinal) mv "$stem.q1" "$stem.q01" ;;
    hardlink) ln "$stem.err" "$stem.alias" ;;
    symlink) ln -s "$stem.err" "$stem.q1/events.jsonl" ;;
    legacy) mv "$stem.q1" "$stem.legacy" ;;
    output) printf prior > "$stem.output.md" ;;
    changed) mv "$stem.err" "$stem.saved"; printf diagnostic > "$stem.err" ;;
    missing-id) mv "$stem.q1/id" "$stem.saved" ;;
  esac
  kq_queue "$collision" "$GATE_SUCCESS_STUB" "$KQ_SCRATCH" "$job" --replace-stale
  assert_rc 0 "$KQ_RC" "capture $collision: submission queues (exit 0)"
  [ "$KQ_RC" -eq 0 ] || exit 1
  wait_done "$KQ_SCRATCH/$job/$job-build-r1.done" || fail "capture $collision: missing completion"
  assert_eq 2 "$(cat "$KQ_SCRATCH/$job/$job-build-r1.done" 2>/dev/null || :)" "capture $collision: refusal"
  assert_eq held "$(cat "$stem.events.jsonl" 2>/dev/null || :)" "capture $collision: preserves raw"
  if [ "$collision" != gap ]; then assert_absent "$stem.q2" "capture $collision: no replacement attempt"; fi
  if [ "$collision" = split ]; then
    assert_eq diagnostic "$(cat "$stem.q1/stderr")" "split preserves archived diagnostic"
    assert_absent "$stem.err" "split never recreates diagnostics"
  fi
  assert_absent "$stem.json" "capture $collision: no result"
  assert_has "$(cat "$KQ_SCRATCH/$job/queue-r1.log")" "lane_capture_failed" "capture $collision: named diagnostic"
done
for raced in json output.md; do
  job="KQ-RACE-${raced%%.*}"
  kq_job "$KQ_SCRATCH" "$job"
  stem="$KQ_SCRATCH/$job/run-r1"
  cat > "$TMP/race-gate" <<EOF
#!/bin/sh
printf prior > "$stem.$raced"
cat "$COMPLETED_FIXTURE"
EOF
  chmod +x "$TMP/race-gate"
  kq_queue race "$TMP/race-gate" "$KQ_SCRATCH" "$job"
  wait_done "$KQ_SCRATCH/$job/$job-build-r1.done" || fail "publication race: missing completion"
  assert_eq 2 "$(cat "$KQ_SCRATCH/$job/$job-build-r1.done")" "publication race: nonzero completion"
  assert_has "$(cat "$KQ_SCRATCH/$job/queue-r1.log")" "lane_capture_failed" "publication race: named refusal"
  assert_eq prior "$(cat "$stem.$raced")" "publication preserves competing $raced"
  assert_not_has "$(cat "$KQ_SCRATCH/spawns.tsv")" "build:$job " "publication race: no spawn receipt"
  if [ "$raced" = json ]; then
    assert_absent "$stem.output.md" "publication collision leaves no output"
  else
    assert_absent "$stem.json" "publication collision leaves no result"
  fi
done

# K6: the record's grammar. Each near miss refuses by name, with or without --replace-stale.
kq_job "$KQ_SCRATCH" KQ-M
KQ_DEAD=$(kq_dead_pid)
KQ_M_RECORD="$KQ_SCRATCH/KQ-M/lane-r1.key"
KQ_M_VALID=$(kq_record KQ-M "$KQ_DEAD")
kq_m_clear() {
  if [ -d "$KQ_M_RECORD" ] && [ ! -L "$KQ_M_RECORD" ]; then
    rmdir "$KQ_M_RECORD"
  else
    rm -f "$KQ_M_RECORD"
  fi
}
for near in garbage header-case leading-space pid-zero pid-leading-zero pid-eleven-digits missing-result \
  extra-line crlf bullet no-final-newline symlink directory fifo; do
  kq_m_clear
  case "$near" in
    garbage) printf 'not a record\n' > "$KQ_M_RECORD" ;;
    header-case) printf '%s\n' "$KQ_M_VALID" | sed '1s/.*/Roll-Queue-Key\/v1/' > "$KQ_M_RECORD" ;;
    leading-space) printf '%s\n' "$KQ_M_VALID" | sed "s/^pid=/pid= /" > "$KQ_M_RECORD" ;;
    pid-zero) printf '%s\n' "$KQ_M_VALID" | sed "s/^pid=.*/pid=0/" > "$KQ_M_RECORD" ;;
    pid-leading-zero) printf '%s\n' "$KQ_M_VALID" | sed "s/^pid=/pid=0/" > "$KQ_M_RECORD" ;;
    pid-eleven-digits) printf '%s\n' "$KQ_M_VALID" | sed "s/^pid=.*/pid=12345678901/" > "$KQ_M_RECORD" ;;
    missing-result) printf '%s\n' "$KQ_M_VALID" | sed '/^result=/d' > "$KQ_M_RECORD" ;;
    extra-line) printf '%s\nextra=1\n' "$KQ_M_VALID" > "$KQ_M_RECORD" ;;
    crlf) printf '%s\n' "$KQ_M_VALID" | python3 -c 'import sys; sys.stdout.write(sys.stdin.read().replace("\n", "\r\n"))' > "$KQ_M_RECORD" ;;
    bullet) printf '%s\n' "$KQ_M_VALID" | sed 's/^pid=/- pid=/' > "$KQ_M_RECORD" ;;
    no-final-newline) printf '%s' "$KQ_M_VALID" > "$KQ_M_RECORD" ;;
    symlink)
      printf '%s\n' "$KQ_M_VALID" > "$TMP/kq-m-elsewhere.key"
      ln -s "$TMP/kq-m-elsewhere.key" "$KQ_M_RECORD"
      ;;
    directory) mkdir "$KQ_M_RECORD" ;;
    fifo) mkfifo "$KQ_M_RECORD" ;;
  esac
  for flags in plain --replace-stale; do
    if [ "$flags" = plain ]; then
      kq_queue "malformed-$near" "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-M
    else
      kq_queue "malformed-$near" "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-M "$flags"
    fi
    assert_rc 2 "$KQ_RC" "key: a $near record refuses ($flags, exit 2)"
    assert_has "$(kq_first_err "malformed-$near")" "roll_queue_key_record_malformed: KQ-M r1 worktree=$ROOT: $KQ_SCRATCH_ABS/KQ-M/lane-r1.key" \
      "key: a $near record refuses by name ($flags, roll_queue_key_record_malformed)"
  done
done
kq_m_clear
assert_absent "$KQ_SCRATCH/KQ-M/KQ-M-build-r1.done" "key: the malformed refusals publish no done file"
assert_eq 3 "$(kq_gate_lines)" "key: the malformed refusals start no lane"

# K7: a record for another key refuses by name, with or without --replace-stale.
kq_job "$KQ_SCRATCH" KQ-X
for other in worktree row; do
  case "$other" in
    worktree) kq_record KQ-X "$KQ_DEAD" "$KQ_SCRATCH_ABS/elsewhere" > "$KQ_SCRATCH/KQ-X/lane-r1.key" ;;
    row) kq_record KQ-X "$KQ_DEAD" | sed 's/^row=.*/row=KQ-OTHER/' > "$KQ_SCRATCH/KQ-X/lane-r1.key" ;;
  esac
  kq_queue "mismatch-$other" "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-X --replace-stale
  assert_rc 2 "$KQ_RC" "key: a record for another $other refuses (exit 2)"
  assert_has "$(kq_first_err "mismatch-$other")" "roll_queue_key_record_mismatch: KQ-X r1 worktree=$ROOT:" \
    "key: a record for another $other refuses by name (roll_queue_key_record_mismatch)"
done

# K8: a pid whose liveness cannot be read refuses by name. The record names a
# live pid this test owns. A python3 shim on PATH (the same PATH-shim seam as
# the git stub above; roll-queue.sh itself carries none) makes os.kill raise
# PermissionError for the one pid ROLL_TEST_KILL_EPERM_PID names (and os.killpg
# for the process group of that number), so K8 does not depend on the uid or on
# what pid 1 is on the host.
KQ_REAL_PY=$(command -v python3)
KQ_EPERM_BIN="$TMP/kq-eperm-bin"
mkdir -p "$KQ_EPERM_BIN"
cat > "$KQ_EPERM_BIN/prelude.py" <<'EOF'
import os as _kq_os, re as _kq_re
_kq_named = _kq_os.environ.get("ROLL_TEST_KILL_EPERM_PID", "")
if _kq_re.fullmatch(r"[1-9][0-9]{0,9}", _kq_named):
    def _kq_kill(pid, sig, _real=_kq_os.kill, _named=int(_kq_named)):
        if pid == _named:
            raise PermissionError(1, "Operation not permitted")
        return _real(pid, sig)
    def _kq_killpg(pgid, sig, _real=_kq_os.killpg, _named=int(_kq_named)):
        if pgid == _named:
            raise PermissionError(1, "Operation not permitted")
        return _real(pgid, sig)
    _kq_os.kill = _kq_kill
    _kq_os.killpg = _kq_killpg
    del _kq_kill, _kq_killpg
del _kq_os, _kq_re, _kq_named
EOF
cat > "$KQ_EPERM_BIN/python3" <<EOF
#!/usr/bin/env bash
if [ "\$#" -ge 3 ] && [ "\$1" = -I ] && [ "\$2" = -c ]; then
  code=\$3
  shift 3
  exec "$KQ_REAL_PY" -I -c "\$(cat "$KQ_EPERM_BIN/prelude.py")
\$code" "\$@"
fi
exec "$KQ_REAL_PY" "\$@"
EOF
chmod +x "$KQ_EPERM_BIN/python3"
sleep 300 >/dev/null 2>&1 &
kq_live=$!
kq_live_stop() { kill "$kq_live" 2>/dev/null || :; wait "$kq_live" 2>/dev/null || :; }
# The shim must take effect before K8 relies on it; otherwise the suite stops.
kq_seam_rc=0
ROLL_TEST_KILL_EPERM_PID="$kq_live" "$KQ_EPERM_BIN/python3" -I -c 'import os, sys; os.kill(int(sys.argv[1]), 0)' "$kq_live" \
  >/dev/null 2>"$TMP/kq-seam.err" || kq_seam_rc=$?
if [ "$kq_seam_rc" -ne 1 ] || ! grep -q '^PermissionError: ' "$TMP/kq-seam.err"; then
  fail "key: the PermissionError shim for pid=$kq_live did not take effect (rc=$kq_seam_rc: $(cat "$TMP/kq-seam.err")); K8 cannot run"
  kq_live_stop
  exit 1
fi
pass "key: the PermissionError shim takes effect for the owned pid"
kq_job "$KQ_SCRATCH" KQ-U
kq_record KQ-U "$kq_live" > "$KQ_SCRATCH/KQ-U/lane-r1.key"
kq_queue unreadable-control "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-U --replace-stale
assert_rc 2 "$KQ_RC" "key: the owned live pid without the shim refuses (exit 2)"
assert_has "$(kq_first_err unreadable-control)" "roll_queue_key_live: KQ-U r1 worktree=$ROOT: a lane is already waiting or running: pid=$kq_live result=" \
  "key: the owned live pid reads as live without the shim (roll_queue_key_live)"
PATH="$KQ_EPERM_BIN:$PATH" ROLL_TEST_KILL_EPERM_PID="$kq_live" \
  kq_queue unreadable "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-U --replace-stale
assert_rc 2 "$KQ_RC" "key: an unreadable pid refuses (exit 2)"
assert_has "$(kq_first_err unreadable)" "roll_queue_key_pid_unreadable: KQ-U r1 worktree=$ROOT: the liveness of pid=$kq_live cannot be read" \
  "key: an unreadable pid refuses by name (roll_queue_key_pid_unreadable)"
kq_live_stop
assert_eq 3 "$(kq_gate_lines)" "key: the mismatch and unreadable refusals start no lane"

# K9: two queue calls racing for one fresh key: exactly one lane starts.
kq_job "$KQ_SCRATCH" KQ-R
kq_queue_rc() { kq_queue "$@"; printf '%s\n' "$KQ_RC" > "$TMP/kq-$1.rc"; }
kq_queue_rc race1 "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-R &
kq_race1=$!
kq_queue_rc race2 "$KQ_HOLD_GATE" "$KQ_SCRATCH" KQ-R &
kq_race2=$!
wait "$kq_race1" "$kq_race2" || :
kq_race_rcs="$(cat "$TMP/kq-race1.rc") $(cat "$TMP/kq-race2.rc")"
case "$kq_race_rcs" in
  "0 2") kq_loser=race2 ;;
  "2 0") kq_loser=race1 ;;
  *) kq_loser="" ;;
esac
if [ -n "$kq_loser" ]; then
  pass "race: one of two concurrent calls for one key queues and the other refuses"
else
  fail "race: one of two concurrent calls for one key queues and the other refuses (exits [$kq_race_rcs])"
fi
case "$(kq_first_err "${kq_loser:-race2}")" in
  "roll_queue_key_live: KQ-R r1 "*|"roll_queue_worktree_locked: $ROOT "*) pass "race: the losing call refuses by name" ;;
  *) fail "race: the losing call refuses by name (got [$(kq_first_err "${kq_loser:-race2}")])" ;;
esac
kq_wait_gate 4
kq_r_pid=$(kq_pid KQ-R)
kq_release
if wait_done "$KQ_SCRATCH/KQ-R/KQ-R-build-r1.done"; then pass "race: the winning lane runs"; else fail "race: the winning lane runs"; fi
kq_wait_gone "$kq_r_pid" || fail "race: the winning lane's pid is gone"
assert_eq 4 "$(kq_gate_lines)" "race: exactly one lane started"

# K10: the lock file must be the regular file at its path.
for lock_case in directory symlink; do
  kq_lock_scratch="$TMP/scratch-key-lock-$lock_case"
  kq_job "$kq_lock_scratch" KQ-L
  kq_lock_scratch_abs=$(cd "$kq_lock_scratch" && pwd -P)
  mkdir -p "$kq_lock_scratch_abs/locks"
  kq_lock_path="$kq_lock_scratch_abs/locks/worktree-$KQ_LOCK_TAG.lock"
  case "$lock_case" in
    directory) mkdir "$kq_lock_path" ;;
    symlink)
      : > "$kq_lock_scratch_abs/elsewhere.lock"
      ln -s "$kq_lock_scratch_abs/elsewhere.lock" "$kq_lock_path"
      ;;
  esac
  kq_queue "lock-$lock_case" "$KQ_HOLD_GATE" "$kq_lock_scratch" KQ-L
  assert_rc 2 "$KQ_RC" "lock: a $lock_case at the lock path refuses (exit 2)"
  assert_eq "roll_queue_worktree_lock_unavailable: could not open or lock $kq_lock_path for $ROOT" "$(kq_first_err "lock-$lock_case")" \
    "lock: a $lock_case at the lock path refuses by name (roll_queue_worktree_lock_unavailable)"
  assert_absent "$kq_lock_scratch/KQ-L/lane-r1.key" "lock: a $lock_case at the lock path writes no key record"
  assert_absent "$kq_lock_scratch/KQ-L/KQ-L-build-r1.done" "lock: a $lock_case at the lock path publishes no done file"
done
assert_eq 4 "$(kq_gate_lines)" "lock: the unavailable-lock refusals start no lane"

# K11: a record that cannot be written refuses, and the waiter never starts the
# lane. A row id holding a newline cannot be recorded. While that waiter polls
# for its record, a FIFO is planted at the record path: the poll must read it as
# absent and never block on it.
KQ_NL=$'KQ\nNL'
kq_job "$KQ_SCRATCH" "$KQ_NL"
kq_queue unwritable "$KQ_HOLD_GATE" "$KQ_SCRATCH" "$KQ_NL"
assert_rc 2 "$KQ_RC" "key: an unwritable record refuses (exit 2)"
assert_has "$(cat "$TMP/kq-unwritable.err")" "roll_queue_key_record_unwritable: could not record pid=" \
  "key: an unwritable record refuses by name (roll_queue_key_record_unwritable)"
assert_not_has "$(cat "$TMP/kq-unwritable.out")" "QUEUED" "key: an unwritable record prints no QUEUED line"
KQ_NL_RECORD="$KQ_SCRATCH/$KQ_NL/lane-r1.key"
if ! mkfifo "$KQ_NL_RECORD" 2>/dev/null; then
  fail "key: a FIFO can be planted where the unwritable record would be (the path already exists)"
fi
kq_nl_done="$KQ_SCRATCH/$KQ_NL/$KQ_NL-build-r1.done"
n=0
while [ ! -f "$kq_nl_done" ] && [ "$n" -lt 300 ]; do
  sleep 0.1
  n=$((n + 1))
done
if [ -f "$kq_nl_done" ]; then
  pass "key: a FIFO at the record path never blocks the polling waiter"
  assert_eq 2 "$(cat "$kq_nl_done")" "key: the unrecorded waiter publishes exit 2"
else
  fail "key: a FIFO at the record path never blocks the polling waiter (no done file after 30 s)"
fi
assert_has "$(cat "$KQ_SCRATCH/$KQ_NL/queue-r1.log" 2>/dev/null)" "roll_queue_key_record_absent: " \
  "key: the unrecorded waiter never starts the lane (roll_queue_key_record_absent)"
assert_eq 4 "$(kq_gate_lines)" "key: the unrecorded waiter starts no lane"
n=0
while [ "$(kq_try_lock "$KQ_LOCK")" != free ] && [ "$n" -lt 50 ]; do
  sleep 0.1
  n=$((n + 1))
done
assert_eq free "$(kq_try_lock "$KQ_LOCK")" "lock: the unrecorded waiter releases the worktree's lock"
# A waiter that did block on the FIFO (only a broken poll does) is released:
# a writer opens it, the path goes, and the reader sees end of file.
exec 5<> "$KQ_NL_RECORD"
rm -f "$KQ_NL_RECORD"
exec 5>&-

# --- the holder record: the gated lane never holds the worktree lock, and the
# worktree stays busy while the waiter, the gate pid it recorded or the gate's
# process group is alive ---
# These jobs share one worktree lock and holder record in KH_SCRATCH. Each gate
# logs "start pid=<its own pid>". The hold gate blocks on its FIFO until
# kh_release (at most 30 s); the fail gate exits 1 at once; the orphan gate
# leaves a background sleep running in a process group of its own (as GNU
# timeout makes one for the lane under pool-gate.sh) and exits 1.
KH_SCRATCH="$TMP/scratch-holder"
mkdir -p "$KH_SCRATCH/dispatch"
KH_SCRATCH_ABS=$(cd "$KH_SCRATCH" && pwd -P)
KH_LOCK="$KH_SCRATCH_ABS/locks/worktree-$KQ_LOCK_TAG.lock"
KH_HOLDER="$KH_SCRATCH_ABS/locks/worktree-$KQ_LOCK_TAG.holder"
KH_GATE_LOG="$TMP/kh-gate.log"
: > "$KH_GATE_LOG"
KH_FIFO="$TMP/kh-gate.fifo"
mkfifo "$KH_FIFO"
KH_ORPHAN_PID="$TMP/kh-orphan.pid"
KH_HOLD_GATE="$TMP/pool-gate-kh-hold"
KH_FAIL_GATE="$TMP/pool-gate-kh-fail"
KH_ORPHAN_GATE="$TMP/pool-gate-kh-orphan"
cat > "$KH_HOLD_GATE" <<EOF
#!/usr/bin/env bash
printf 'start pid=%s\n' "\$\$" >> "$KH_GATE_LOG"
exec 3<> "$KH_FIFO"
read -r -t 30 _ <&3 || :
exit 1
EOF
cat > "$KH_FAIL_GATE" <<EOF
#!/usr/bin/env bash
printf 'start pid=%s\n' "\$\$" >> "$KH_GATE_LOG"
exit 1
EOF
cat > "$KH_ORPHAN_GATE" <<EOF
#!/usr/bin/env bash
printf 'start pid=%s\n' "\$\$" >> "$KH_GATE_LOG"
"$KQ_REAL_PY" -c 'import os, sys; os.setpgid(0, 0); os.execvp(sys.argv[1], sys.argv[1:])' sleep 20 </dev/null >/dev/null 2>&1 &
printf '%s\n' "\$!" > "$KH_ORPHAN_PID"
exit 1
EOF
chmod +x "$KH_HOLD_GATE" "$KH_FAIL_GATE" "$KH_ORPHAN_GATE"
kh_lines() { wc -l < "$KH_GATE_LOG" | tr -d ' '; }
kh_wait_lines() { # lines: wait until the gates have started that many times
  local n=0
  while [ "$(kh_lines)" -lt "$1" ] && [ "$n" -lt 50 ]; do
    sleep 0.1
    n=$((n + 1))
  done
}
kh_gate_pid() { sed -n "${1}s/^start pid=//p" "$KH_GATE_LOG"; } # line number -> that gate's pid
kh_release() { # one line for one blocked hold gate; call only once it has started
  exec 4<> "$KH_FIFO"
  printf 'go\n' >&4
  exec 4<&-
}
kh_key_pid() { sed -n 's/^pid=//p' "$KH_SCRATCH/$1/lane-r1.key" 2>/dev/null || :; }
kh_done() { printf '%s' "$KH_SCRATCH/$1/$1-build-r1.done"; }
kh_holder() { # waiter gate row [pgid]: the holder record a lane on this worktree writes (pgid: the gate pid by default)
  printf 'roll-queue-holder/v1\nwaiter=%s\ngate=%s\npgid=%s\nrow=%s\nround=1\nresult=%s\n' \
    "$1" "$2" "${4:-$2}" "$3" "$KH_SCRATCH_ABS/$3/run-r1.json"
}
kh_pgid() { ps -o pgid= -p "$1" 2>/dev/null | tr -d ' '; } # pid -> its process group id
kh_wait_pgid() { # pid want: poll (at most 5 s) until the pid's group reads as want; print the last value read
  local n=0 got
  got=$(kh_pgid "$1")
  while [ "$got" != "$2" ] && [ "$n" -lt 50 ]; do
    sleep 0.1
    n=$((n + 1))
    got=$(kh_pgid "$1")
  done
  printf '%s' "$got"
}
kh_read_holder() { cat "$KH_HOLDER" 2>/dev/null || :; }
kh_locked() { # holder text -> the exact roll_queue_worktree_locked line
  printf 'roll_queue_worktree_locked: %s is held by another lane (lock %s; holder: %s)' "$ROOT" "$KH_LOCK" "$1"
}
kh_clear() {
  if [ -d "$KH_HOLDER" ] && [ ! -L "$KH_HOLDER" ]; then
    rmdir "$KH_HOLDER"
  else
    rm -f "$KH_HOLDER"
  fi
}
kh_stop() { kill "$1" 2>/dev/null || :; wait "$1" 2>/dev/null || :; } # a background job of this shell

# KH1: the waiter records the gate's own pid beside its own before the gate
# starts, and removes the record before it publishes the done file.
kq_job "$KH_SCRATCH" KH-A
kq_queue kh-a "$KH_HOLD_GATE" "$KH_SCRATCH" KH-A
assert_rc 0 "$KQ_RC" "holder: a lane queues (exit 0)"
kh_wait_lines 1
kh_a_waiter=$(kh_key_pid KH-A)
kh_a_gate=$(kh_gate_pid 1)
assert_eq "$(kh_holder "$kh_a_waiter" "$kh_a_gate" KH-A)" "$(kh_read_holder)" \
  "holder: the record names the waiter, the gate's own pid and group, the row, round and result"
assert_eq "$kh_a_gate" "$(kh_pgid "$kh_a_gate")" "holder: the gate runs in a process group of its own, whose id is its pid"
assert_eq held "$(kq_try_lock "$KH_LOCK")" "holder: the waiter holds the worktree lock while its gate runs"
kh_release
if wait_done "$(kh_done KH-A)"; then
  assert_absent "$KH_HOLDER" "holder: the record is gone by the time the done file is published"
else
  fail "holder: the lane publishes a done file"
fi
kq_wait_gone "$kh_a_waiter" || fail "holder: the lane's waiter is gone"

# KH2: a gate that leaves behind a background process that has left the gate's
# process group. No gate descendant gets fd 9 and the gate's group is empty, so
# once the waiter has ended the worktree is free while the orphan still runs,
# and the next lane queues.
kq_job "$KH_SCRATCH" KH-O
kq_queue kh-o "$KH_ORPHAN_GATE" "$KH_SCRATCH" KH-O
assert_rc 0 "$KQ_RC" "orphan: a lane whose gate leaves a process behind queues (exit 0)"
kh_o_waiter=$(kh_key_pid KH-O)
if wait_done "$(kh_done KH-O)"; then pass "orphan: the lane publishes a done file"; else fail "orphan: the lane publishes a done file"; fi
kq_wait_gone "$kh_o_waiter" || fail "orphan: the lane's waiter is gone"
kh_orphan=$(cat "$KH_ORPHAN_PID" 2>/dev/null || :)
if [ -n "$kh_orphan" ] && kill -0 "$kh_orphan" 2>/dev/null; then
  pass "orphan: the gate's background child outlives the lane"
else
  fail "orphan: the gate's background child outlives the lane (pid [$kh_orphan])"
fi
assert_eq "$kh_orphan" "$(kh_pgid "$kh_orphan")" "orphan: the background child runs in a process group of its own"
assert_eq free "$(kq_try_lock "$KH_LOCK")" "orphan: a process the gate leaves behind does not hold the worktree lock"
assert_absent "$KH_HOLDER" "orphan: the ended lane leaves no holder record"
kq_job "$KH_SCRATCH" KH-P
kq_queue kh-p "$KH_FAIL_GATE" "$KH_SCRATCH" KH-P
assert_rc 0 "$KQ_RC" "orphan: the next lane on the worktree queues while the orphan runs (exit 0)"
assert_has "$(cat "$TMP/kq-kh-p.out")" "QUEUED KH-P r1" "orphan: the next lane on the worktree queues while the orphan runs (QUEUED)"
if wait_done "$(kh_done KH-P)"; then pass "orphan: the next lane runs"; else fail "orphan: the next lane runs"; fi
kq_wait_gone "$(kh_key_pid KH-P)" || fail "orphan: the next lane's waiter is gone"
if [ -n "$kh_orphan" ]; then
  kill "$kh_orphan" 2>/dev/null || :
  kq_wait_gone "$kh_orphan" || :
fi

# KH3: a waiter killed (SIGKILL, and SIGTERM, which runs its exit trap at once)
# while its gate runs. The gate runs on without the lock, and its recorded pid
# keeps the worktree busy: the next queue refuses by name, naming the live gate
# pid and the row and never the dead waiter. Once the gate is gone too, the
# next queue succeeds.
kh_k_n=0
for kh_sig in KILL TERM; do
  kh_k_n=$((kh_k_n + 1))
  kh_k_row="KH-K$kh_k_n"
  kh_k_next="KH-N$kh_k_n"
  kq_job "$KH_SCRATCH" "$kh_k_row"
  kq_job "$KH_SCRATCH" "$kh_k_next"
  kh_k_line=$(( $(kh_lines) + 1 ))
  kq_queue "kh-k-$kh_sig" "$KH_HOLD_GATE" "$KH_SCRATCH" "$kh_k_row"
  assert_rc 0 "$KQ_RC" "killed waiter ($kh_sig): the lane queues (exit 0)"
  kh_wait_lines "$kh_k_line"
  kh_k_waiter=$(kh_key_pid "$kh_k_row")
  kh_k_gate=$(kh_gate_pid "$kh_k_line")
  kh_k_record=$(kh_holder "$kh_k_waiter" "$kh_k_gate" "$kh_k_row")
  assert_eq "$kh_k_record" "$(kh_read_holder)" "killed waiter ($kh_sig): the record names the waiter and its running gate"
  kill "-$kh_sig" "$kh_k_waiter" 2>/dev/null || :
  if kq_wait_gone "$kh_k_waiter"; then pass "killed waiter ($kh_sig): the waiter is gone"; else fail "killed waiter ($kh_sig): the waiter is gone"; fi
  if [ -n "$kh_k_gate" ] && kill -0 "$kh_k_gate" 2>/dev/null; then
    pass "killed waiter ($kh_sig): its gate still runs"
  else
    fail "killed waiter ($kh_sig): its gate still runs (pid [$kh_k_gate])"
  fi
  assert_eq free "$(kq_try_lock "$KH_LOCK")" "killed waiter ($kh_sig): the lock itself is free (the gate never held it)"
  assert_eq "$kh_k_record" "$(kh_read_holder)" "killed waiter ($kh_sig): the record still names the running gate"
  kh_k_before=$(kh_lines)
  kq_queue "kh-k-$kh_sig-busy" "$KH_HOLD_GATE" "$KH_SCRATCH" "$kh_k_next"
  assert_rc 2 "$KQ_RC" "killed waiter ($kh_sig): a queue while its gate runs refuses (exit 2)"
  assert_eq "$(kh_locked "gate pid=$kh_k_gate gate pgid=$kh_k_gate row=$kh_k_row round=1 result=$KH_SCRATCH_ABS/$kh_k_row/run-r1.json")" "$(kq_first_err "kh-k-$kh_sig-busy")" \
    "killed waiter ($kh_sig): the refusal names the live gate pid, its group and the row (roll_queue_worktree_locked)"
  assert_not_has "$(kq_first_err "kh-k-$kh_sig-busy")" "waiter pid=" "killed waiter ($kh_sig): the refusal never names the dead waiter"
  assert_absent "$KH_SCRATCH/$kh_k_next/lane-r1.key" "killed waiter ($kh_sig): the refused queue writes no key record"
  assert_eq "$kh_k_before" "$(kh_lines)" "killed waiter ($kh_sig): the refused queue starts no lane"
  kh_release
  if kq_wait_gone "$kh_k_gate"; then pass "killed waiter ($kh_sig): its gate ends"; else fail "killed waiter ($kh_sig): its gate ends"; fi
  kq_queue "kh-k-$kh_sig-free" "$KH_FAIL_GATE" "$KH_SCRATCH" "$kh_k_next"
  assert_rc 0 "$KQ_RC" "killed waiter ($kh_sig): once the waiter and its gate are gone, the next queue succeeds (exit 0)"
  if wait_done "$(kh_done "$kh_k_next")"; then pass "killed waiter ($kh_sig): the next lane runs"; else fail "killed waiter ($kh_sig): the next lane runs"; fi
  kq_wait_gone "$(kh_key_pid "$kh_k_next")" || fail "killed waiter ($kh_sig): the next lane's waiter is gone"
done

# KH4 mv shim helpers. The shim's real mv is the system mv by fixed path, never
# a PATH lookup: a directory already first on PATH (another shim, or a guard
# wrapper that runs mv by name again) must not decide it, or the shim reaches
# itself and forks without end. The writer refuses a real mv that is not an
# absolute executable outside every test shim directory, and the shim refuses
# to run inside itself (a depth guard carried in its environment), so any loop
# that is still possible fails at once.
unset KH_MV_SHIM_DEPTH
kh_resolve_mv() { # [candidate...] -> the first executable candidate (default /bin/mv /usr/bin/mv)
  local candidate
  [ "$#" -gt 0 ] || set -- /bin/mv /usr/bin/mv
  for candidate in "$@"; do
    if [ -f "$candidate" ] && [ -x "$candidate" ]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  echo "kh_mv_shim_no_system_mv: none of [$*] is an executable file" >&2
  return 1
}
kh_mv_shim_body() { # real-mv: the KH4 mv shim text; it runs real-mv once and refuses to run inside itself
  cat <<EOF
#!/usr/bin/env bash
case "\${KH_MV_SHIM_DEPTH:-0}" in
  0) ;;
  *) echo "kh_mv_shim_recursion: \$0 ran inside itself (KH_MV_SHIM_DEPTH=\$KH_MV_SHIM_DEPTH); refusing" >&2; exit 70 ;;
esac
KH_MV_SHIM_DEPTH=1 "$1" "\$@" || exit \$?
case "\${!#}" in
  */KH-D/KH-D-build-r1.done) sleep 5 ;;
esac
exit 0
EOF
}
kh_write_mv_shim() { # dir real-mv: write dir/mv, or refuse by name and write nothing
  local dir="$1" real="$2" real_phys tmp_phys
  case "$real" in
    /*) ;;
    *) echo "kh_mv_shim_real_not_absolute: [$real] is not an absolute path" >&2; return 1 ;;
  esac
  if [ ! -f "$real" ] || [ ! -x "$real" ]; then
    echo "kh_mv_shim_real_missing: $real is not an executable file" >&2
    return 1
  fi
  real_phys=$("$KQ_REAL_PY" -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$real") || return 1
  tmp_phys=$(cd "$TMP" && pwd -P) || return 1
  case "$real_phys" in
    "$tmp_phys"/*|*/test-roll-queue.*/*)
      echo "kh_mv_shim_real_in_shim_dir: $real is inside a test shim directory ($real_phys)" >&2
      return 1
      ;;
  esac
  mkdir -p "$dir"
  kh_mv_shim_body "$real" > "$dir/mv"
  chmod +x "$dir/mv"
}
# kh_bounded ceiling seconds out err argv...: run argv in a process group of its
# own; past ceiling processes in that group, or past seconds, SIGKILL the whole
# group. Prints one line: rc=<n> max=<most group processes seen> killed=<none|ceiling|timeout|stragglers>.
kh_bounded() {
  "$KQ_REAL_PY" -I -c '
import os, signal, subprocess, sys, time
ceiling, limit, out, err = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3], sys.argv[4]
with open(out, "wb") as o, open(err, "wb") as e:
    child = subprocess.Popen(sys.argv[5:], stdin=subprocess.DEVNULL, stdout=o, stderr=e, start_new_session=True)
group = str(child.pid)
def members():
    ps = subprocess.run(["ps", "-A", "-o", "pgid="], capture_output=True, text=True).stdout
    return ps.split().count(group)
def kill_group():
    for _ in range(100):
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.02)
most, killed, deadline = 0, "none", time.monotonic() + limit
while child.poll() is None:
    count = members()
    most = max(most, count)
    if count > ceiling:
        killed = "ceiling"
        break
    if time.monotonic() > deadline:
        killed = "timeout"
        break
    time.sleep(0.02)
if killed != "none":
    kill_group()
rc = child.wait()
if members():
    kill_group()
    if killed == "none":
        killed = "stragglers"
print("rc=%d max=%d killed=%s" % (rc, most, killed))
' "$@"
}
kh_check_run() { # kh_bounded-line want-rc label: the run exited want-rc, was never killed, and stayed at a handful of processes
  local line="$1" want="$2" label="$3" most
  assert_eq "rc=$want killed=none" "$(printf '%s\n' "$line" | sed 's/ max=[0-9]*//')" \
    "$label: exits $want, never killed by the process ceiling or the timeout"
  most=$(printf '%s\n' "$line" | sed -n 's/.* max=\([0-9]*\) .*/\1/p')
  if [ -n "$most" ] && [ "$most" -le 5 ]; then
    pass "$label: at most 5 processes ($most)"
  else
    fail "$label: at most 5 processes (got [$line])"
  fi
}

# KH4a: the mv shim cannot recurse through PATH. A directory pre-seeded first on
# PATH holds an mv wrapper of a PATH guard's shape: it drops its own directory
# from PATH and runs mv by name again, so a shim whose real mv came from a PATH
# lookup reaches itself through it. Every shim run here goes through
# kh_bounded, which kills the run's process group past 20 processes or 20 s, so
# a regression fails at once instead of flooding the machine.
KH_PRESEED_BIN="$TMP/kh-preseed-bin"
mkdir -p "$KH_PRESEED_BIN"
cat > "$KH_PRESEED_BIN/mv" <<'EOF'
#!/usr/bin/env bash
self_dir=$(cd "$(dirname "$0")" && pwd)
kept=
set -f
IFS=:
for entry in $PATH; do
  [ "$entry" = "$self_dir" ] || kept="${kept:+$kept:}$entry"
done
unset IFS
PATH=$kept
export PATH
exec mv "$@"
EOF
chmod +x "$KH_PRESEED_BIN/mv"
kh_pre_old=$(PATH="$KH_PRESEED_BIN:$PATH"; command -v mv)
assert_eq "$KH_PRESEED_BIN/mv" "$kh_pre_old" "mv shim: with a shim directory pre-seeded first on PATH, a PATH lookup of mv names its wrapper"
kh_pre_new=$(PATH="$KH_PRESEED_BIN:$PATH"; kh_resolve_mv)
case "$kh_pre_new" in
  /bin/mv|/usr/bin/mv) pass "mv shim: with the pre-seeded PATH, the real mv is the system mv by fixed path" ;;
  *) fail "mv shim: with the pre-seeded PATH, the real mv is the system mv by fixed path (got [$kh_pre_new])" ;;
esac
rc=0
kh_resolve_mv "$TMP/kh-no-such-mv" >/dev/null 2>"$TMP/kh-resolve-none.err" || rc=$?
assert_rc 1 "$rc" "mv shim: with no executable system mv the resolver refuses (exit 1)"
assert_eq "kh_mv_shim_no_system_mv: none of [$TMP/kh-no-such-mv] is an executable file" "$(sed -n 1p "$TMP/kh-resolve-none.err")" \
  "mv shim: with no executable system mv the resolver refuses by name (kh_mv_shim_no_system_mv)"
KH_PRESEED_PHYS="$(cd "$KH_PRESEED_BIN" && pwd -P)/mv"
for kh_bad in shim-dir bare missing; do
  case "$kh_bad" in
    shim-dir)
      kh_bad_real="$kh_pre_old"
      kh_bad_want="kh_mv_shim_real_in_shim_dir: $kh_pre_old is inside a test shim directory ($KH_PRESEED_PHYS)"
      ;;
    bare)
      kh_bad_real=mv
      kh_bad_want="kh_mv_shim_real_not_absolute: [mv] is not an absolute path"
      ;;
    missing)
      kh_bad_real=/nonexistent-kh-mv/mv
      kh_bad_want="kh_mv_shim_real_missing: /nonexistent-kh-mv/mv is not an executable file"
      ;;
  esac
  rc=0
  kh_write_mv_shim "$TMP/kh-refused-$kh_bad" "$kh_bad_real" 2>"$TMP/kh-refused-$kh_bad.err" || rc=$?
  assert_rc 1 "$rc" "mv shim: a $kh_bad real mv is refused (exit 1)"
  assert_eq "$kh_bad_want" "$(sed -n 1p "$TMP/kh-refused-$kh_bad.err")" "mv shim: a $kh_bad real mv is refused by name"
  assert_absent "$TMP/kh-refused-$kh_bad/mv" "mv shim: a refused $kh_bad real mv writes no shim"
done
# The shim as KH4 writes it, run under the pre-seeded PATH: one move, no loop.
KH_SAFE_BIN="$TMP/kh-safe-bin"
kh_write_mv_shim "$KH_SAFE_BIN" "$kh_pre_new" || { echo "FAIL: mv shim: the shim could not be written"; exit 1; }
printf 'moved\n' > "$TMP/kh-safe.src"
kh_run=$(kh_bounded 20 20 "$TMP/kh-safe.out" "$TMP/kh-safe.err" \
  env PATH="$KH_SAFE_BIN:$KH_PRESEED_BIN:$PATH" "$KH_SAFE_BIN/mv" -f "$TMP/kh-safe.src" "$TMP/kh-safe.dst")
kh_check_run "$kh_run" 0 "mv shim: under the pre-seeded PATH the shim"
assert_eq moved "$(cat "$TMP/kh-safe.dst" 2>/dev/null || :)" "mv shim: under the pre-seeded PATH the shim moves the file"
assert_absent "$TMP/kh-safe.src" "mv shim: under the pre-seeded PATH the moved source is gone"
# The depth guard: a shim whose real mv is the old PATH lookup's answer (the
# wrapper, which runs mv back through PATH to the shim), and a shim whose real
# mv is itself, each refuse at the second level instead of recursing.
KH_LOOP_BIN="$TMP/kh-loop-bin"
KH_SELF_BIN="$TMP/kh-self-bin"
mkdir -p "$KH_LOOP_BIN" "$KH_SELF_BIN"
kh_mv_shim_body "$kh_pre_old" > "$KH_LOOP_BIN/mv"
kh_mv_shim_body "$KH_SELF_BIN/mv" > "$KH_SELF_BIN/mv"
chmod +x "$KH_LOOP_BIN/mv" "$KH_SELF_BIN/mv"
for kh_loop in loop self; do
  case "$kh_loop" in
    loop) kh_loop_bin="$KH_LOOP_BIN"; kh_loop_path="$KH_LOOP_BIN:$KH_PRESEED_BIN:$PATH"; kh_loop_label="a shim whose real mv runs mv back through PATH" ;;
    self) kh_loop_bin="$KH_SELF_BIN"; kh_loop_path="$KH_SELF_BIN:$PATH"; kh_loop_label="a shim whose real mv is itself" ;;
  esac
  printf 'kept\n' > "$TMP/kh-$kh_loop.src"
  kh_run=$(kh_bounded 20 20 "$TMP/kh-$kh_loop.out" "$TMP/kh-$kh_loop.err" \
    env PATH="$kh_loop_path" "$kh_loop_bin/mv" -f "$TMP/kh-$kh_loop.src" "$TMP/kh-$kh_loop.dst")
  kh_check_run "$kh_run" 70 "mv shim: $kh_loop_label"
  assert_eq "kh_mv_shim_recursion: $kh_loop_bin/mv ran inside itself (KH_MV_SHIM_DEPTH=1); refusing" "$(sed -n 1p "$TMP/kh-$kh_loop.err")" \
    "mv shim: $kh_loop_label refuses by name at the second level (kh_mv_shim_recursion)"
  assert_eq kept "$(cat "$TMP/kh-$kh_loop.src" 2>/dev/null || :)" "mv shim: $kh_loop_label moves nothing"
done

# KH4: the lock is released, and the holder record removed, before the done
# file is published. An mv shim holds the waiter for 5 s right after it
# publishes KH-D's done file, so a follower started by the done file alone
# (never waiting for the waiter's pid) runs while the waiter is still alive.
# KH4a's wrapper directory stays pre-seeded on PATH while the shim is written
# and while the lane runs, so this case also holds with a shim already first.
KH_MV_BIN="$TMP/kh-mv-bin"
KH_REAL_MV=$(PATH="$KH_PRESEED_BIN:$PATH"; kh_resolve_mv) || { echo "FAIL: done file: no system mv for the KH4 shim"; exit 1; }
kh_write_mv_shim "$KH_MV_BIN" "$KH_REAL_MV" || { echo "FAIL: done file: the KH4 mv shim could not be written"; exit 1; }
kq_job "$KH_SCRATCH" KH-D
kq_job "$KH_SCRATCH" KH-E
PATH="$KH_MV_BIN:$KH_PRESEED_BIN:$PATH" kq_queue kh-d "$KH_FAIL_GATE" "$KH_SCRATCH" KH-D
assert_rc 0 "$KQ_RC" "done file: the lane queues (exit 0)"
kh_d_waiter=$(kh_key_pid KH-D)
if wait_done "$(kh_done KH-D)"; then
  if kill -0 "$kh_d_waiter" 2>/dev/null; then
    pass "done file: the waiter is still alive when its done file appears"
  else
    fail "done file: the waiter is still alive when its done file appears (the mv shim did not hold it)"
  fi
  assert_eq free "$(kq_try_lock "$KH_LOCK")" "done file: the worktree lock is free once the done file is out"
  assert_absent "$KH_HOLDER" "done file: the holder record is gone once the done file is out"
  kq_queue kh-e "$KH_FAIL_GATE" "$KH_SCRATCH" KH-E
  assert_rc 0 "$KQ_RC" "done file: a follower started by the done file alone queues (exit 0)"
else
  fail "done file: the lane publishes a done file"
fi
kq_wait_gone "$kh_d_waiter" || fail "done file: the held waiter is gone"
if wait_done "$(kh_done KH-E)"; then pass "done file: the follower runs"; else fail "done file: the follower runs"; fi
kq_wait_gone "$(kh_key_pid KH-E)" || fail "done file: the follower's waiter is gone"

# KH5: the key is read again under the lock. A python3 shim (a PATH shim like
# K8's) runs a hook right after the lock helper takes the lock, between the two
# key reads. The hook makes a stale record live, or finishes the key; a
# --replace-stale call that read the record as stale before the lock refuses.
KH_BETWEEN_BIN="$TMP/kh-between-bin"
KH_BETWEEN_HOOK="$TMP/kh-between-hook.sh"
KH_BETWEEN_RAN="$TMP/kh-between.ran"
mkdir -p "$KH_BETWEEN_BIN"
cat > "$KH_BETWEEN_BIN/python3" <<EOF
#!/usr/bin/env bash
if [ "\$#" -ge 4 ] && [ "\$1" = -I ] && [ "\$2" = -c ]; then
  case "\$4" in
    */locks/worktree-*.lock)
      rc=0
      "$KQ_REAL_PY" "\$@" || rc=\$?
      if [ "\$rc" -eq 0 ]; then bash "$KH_BETWEEN_HOOK"; fi
      exit "\$rc"
      ;;
  esac
fi
exec "$KQ_REAL_PY" "\$@"
EOF
chmod +x "$KH_BETWEEN_BIN/python3"
kh_key_record() { # id pid: a well-formed key record in KH_SCRATCH
  printf 'roll-queue-key/v1\nrow=%s\nround=1\nworktree=%s\npid=%s\nresult=%s\n' \
    "$1" "$ROOT" "$2" "$KH_SCRATCH_ABS/$1/run-r1.json"
}
sleep 300 >/dev/null 2>&1 &
kh_live=$!
kq_job "$KH_SCRATCH" KH-S
KH_S_RECORD="$KH_SCRATCH/KH-S/lane-r1.key"
KH_S_RESULT="$KH_SCRATCH_ABS/KH-S/run-r1.json"
kh_key_record KH-S "$KQ_DEAD" > "$KH_S_RECORD"
kq_queue kh-s-stale "$KH_FAIL_GATE" "$KH_SCRATCH" KH-S
assert_has "$(kq_first_err kh-s-stale)" "roll_queue_key_stale: KH-S r1 worktree=$ROOT:" "re-read: the record reads as stale before the hook runs"
kh_key_record KH-S "$kh_live" > "$TMP/kh-s-live.key"
kh_s_before=$(kh_lines)
cat > "$KH_BETWEEN_HOOK" <<EOF
cp "$TMP/kh-s-live.key" "$KH_S_RECORD"
: > "$KH_BETWEEN_RAN"
EOF
PATH="$KH_BETWEEN_BIN:$PATH" kq_queue kh-s-live "$KH_FAIL_GATE" "$KH_SCRATCH" KH-S --replace-stale
if [ -f "$KH_BETWEEN_RAN" ]; then pass "re-read: the hook ran between the two key reads (live)"; else fail "re-read: the hook ran between the two key reads (live)"; fi
assert_rc 2 "$KQ_RC" "re-read: a record that went live under the lock refuses --replace-stale (exit 2)"
assert_eq "roll_queue_key_live: KH-S r1 worktree=$ROOT: a lane is already waiting or running: pid=$kh_live result=$KH_S_RESULT" "$(kq_first_err kh-s-live)" \
  "re-read: a record that went live under the lock refuses --replace-stale by name (roll_queue_key_live)"
assert_eq "$(cat "$TMP/kh-s-live.key")" "$(cat "$KH_S_RECORD")" "re-read: the live record is not replaced"
assert_absent "$(kh_done KH-S)" "re-read: the refusal publishes no done file"
kh_key_record KH-S "$KQ_DEAD" > "$KH_S_RECORD"
rm -f "$KH_BETWEEN_RAN"
cat > "$KH_BETWEEN_HOOK" <<EOF
printf '{}\n' > "$KH_S_RESULT"
: > "$KH_BETWEEN_RAN"
EOF
PATH="$KH_BETWEEN_BIN:$PATH" kq_queue kh-s-finished "$KH_FAIL_GATE" "$KH_SCRATCH" KH-S --replace-stale
if [ -f "$KH_BETWEEN_RAN" ]; then pass "re-read: the hook ran between the two key reads (finished)"; else fail "re-read: the hook ran between the two key reads (finished)"; fi
assert_rc 2 "$KQ_RC" "re-read: a key finished under the lock refuses --replace-stale (exit 2)"
assert_eq "roll_queue_key_finished: KH-S r1 worktree=$ROOT: result=$KH_S_RESULT exists; queue a new round" "$(kq_first_err kh-s-finished)" \
  "re-read: a key finished under the lock refuses --replace-stale by name (roll_queue_key_finished)"
assert_eq "{}" "$(cat "$KH_S_RESULT" 2>/dev/null || :)" "re-read: the finished result is kept"
assert_eq "$kh_s_before" "$(kh_lines)" "re-read: the refusals start no lane"
kh_stop "$kh_live"

# KH6: the holder record's grammar, read with the lock free. Each near miss
# refuses by name and starts nothing; a well-formed record whose pids are all
# gone is stale and is replaced.
kq_job "$KH_SCRATCH" KH-M
KH_DEAD2=$(kq_dead_pid)
KH_VALID=$(kh_holder "$KQ_DEAD" "$KH_DEAD2" KH-Z)
kh_m_before=$(kh_lines)
for near in garbage header-case leading-space waiter-zero waiter-eleven-digits gate-empty gate-leading-zero \
  missing-result extra-line crlf bullet no-final-newline symlink directory fifo \
  pgid-missing pgid-zero pgid-dash-with-gate gate-dash-with-pgid six-line-v1; do
  kh_clear
  case "$near" in
    garbage) printf 'not a record\n' > "$KH_HOLDER" ;;
    header-case) printf '%s\n' "$KH_VALID" | sed '1s/.*/Roll-Queue-Holder\/v1/' > "$KH_HOLDER" ;;
    leading-space) printf '%s\n' "$KH_VALID" | sed 's/^waiter=/waiter= /' > "$KH_HOLDER" ;;
    waiter-zero) printf '%s\n' "$KH_VALID" | sed 's/^waiter=.*/waiter=0/' > "$KH_HOLDER" ;;
    waiter-eleven-digits) printf '%s\n' "$KH_VALID" | sed 's/^waiter=.*/waiter=12345678901/' > "$KH_HOLDER" ;;
    gate-empty) printf '%s\n' "$KH_VALID" | sed 's/^gate=.*/gate=/' > "$KH_HOLDER" ;;
    gate-leading-zero) printf '%s\n' "$KH_VALID" | sed 's/^gate=/gate=0/' > "$KH_HOLDER" ;;
    missing-result) printf '%s\n' "$KH_VALID" | sed '/^result=/d' > "$KH_HOLDER" ;;
    extra-line) printf '%s\nextra=1\n' "$KH_VALID" > "$KH_HOLDER" ;;
    crlf) printf '%s\n' "$KH_VALID" | python3 -c 'import sys; sys.stdout.write(sys.stdin.read().replace("\n", "\r\n"))' > "$KH_HOLDER" ;;
    bullet) printf '%s\n' "$KH_VALID" | sed 's/^gate=/- gate=/' > "$KH_HOLDER" ;;
    no-final-newline) printf '%s' "$KH_VALID" > "$KH_HOLDER" ;;
    symlink)
      printf '%s\n' "$KH_VALID" > "$TMP/kh-elsewhere.holder"
      ln -s "$TMP/kh-elsewhere.holder" "$KH_HOLDER"
      ;;
    directory) mkdir "$KH_HOLDER" ;;
    fifo) mkfifo "$KH_HOLDER" ;;
    pgid-missing) printf '%s\n' "$KH_VALID" | sed '/^pgid=/d' > "$KH_HOLDER" ;;
    pgid-zero) printf '%s\n' "$KH_VALID" | sed 's/^pgid=.*/pgid=0/' > "$KH_HOLDER" ;;
    pgid-dash-with-gate) printf '%s\n' "$KH_VALID" | sed 's/^pgid=.*/pgid=-/' > "$KH_HOLDER" ;;
    gate-dash-with-pgid) printf '%s\n' "$KH_VALID" | sed 's/^gate=.*/gate=-/' > "$KH_HOLDER" ;;
    six-line-v1)
      printf 'roll-queue-holder/v1\nwaiter=%s\ngate=%s\nrow=KH-Z\nround=1\nresult=%s\n' \
        "$KQ_DEAD" "$KH_DEAD2" "$KH_SCRATCH_ABS/KH-Z/run-r1.json" > "$KH_HOLDER"
      ;;
  esac
  kq_queue "kh-malformed-$near" "$KH_FAIL_GATE" "$KH_SCRATCH" KH-M
  assert_rc 2 "$KQ_RC" "holder: a $near record refuses (exit 2)"
  assert_eq "roll_queue_worktree_holder_malformed: $ROOT: $KH_HOLDER is not a roll-queue-holder/v1 record; inspect it and remove it by hand" \
    "$(kq_first_err "kh-malformed-$near")" "holder: a $near record refuses by name (roll_queue_worktree_holder_malformed)"
done
assert_absent "$KH_SCRATCH/KH-M/lane-r1.key" "holder: the malformed refusals write no key record"
assert_eq "$kh_m_before" "$(kh_lines)" "holder: the malformed refusals start no lane"
kh_clear
printf '%s\n' "$KH_VALID" > "$KH_HOLDER"
kq_queue kh-stale-free "$KH_FAIL_GATE" "$KH_SCRATCH" KH-M
assert_rc 0 "$KQ_RC" "holder: with the lock free, a record whose pids are all gone is stale and the queue proceeds (exit 0)"
if wait_done "$(kh_done KH-M)"; then pass "holder: the lane after a stale record runs"; else fail "holder: the lane after a stale record runs"; fi
kq_wait_gone "$(kh_key_pid KH-M)" || fail "holder: the lane after a stale record has ended"
assert_absent "$KH_HOLDER" "holder: the stale record is gone once that lane has ended"

# KH7: with the lock free, a live recorded gate pid refuses by name, and a pid
# whose liveness cannot be read refuses by name (K8's python3 shim makes
# os.kill and os.killpg raise PermissionError for that one number). The owned
# process leads a process group of its own, as the gate does.
"$KQ_REAL_PY" -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' sleep 300 >/dev/null 2>&1 &
kh_owned=$!
n=0
while [ "$(kh_pgid "$kh_owned")" != "$kh_owned" ] && [ "$n" -lt 50 ]; do
  sleep 0.1
  n=$((n + 1))
done
assert_eq "$kh_owned" "$(kh_pgid "$kh_owned")" "holder: the owned process leads a process group of its own"
kh_holder "$KQ_DEAD" "$kh_owned" KH-Z > "$KH_HOLDER"
kq_job "$KH_SCRATCH" KH-U
kh_u_before=$(kh_lines)
kq_queue kh-u-live "$KH_FAIL_GATE" "$KH_SCRATCH" KH-U
assert_rc 2 "$KQ_RC" "holder: with the lock free, a live recorded gate pid refuses (exit 2)"
assert_eq "$(kh_locked "gate pid=$kh_owned gate pgid=$kh_owned row=KH-Z round=1 result=$KH_SCRATCH_ABS/KH-Z/run-r1.json")" "$(kq_first_err kh-u-live)" \
  "holder: with the lock free, a live recorded gate pid refuses by name (roll_queue_worktree_locked)"
PATH="$KQ_EPERM_BIN:$PATH" ROLL_TEST_KILL_EPERM_PID="$kh_owned" \
  kq_queue kh-u-unreadable "$KH_FAIL_GATE" "$KH_SCRATCH" KH-U
assert_rc 2 "$KQ_RC" "holder: a recorded pid whose liveness cannot be read refuses (exit 2)"
assert_has "$(kq_first_err kh-u-unreadable)" "roll_queue_worktree_holder_pid_unreadable: $ROOT: the liveness of gate pid=$kh_owned in $KH_HOLDER cannot be read" \
  "holder: a recorded pid whose liveness cannot be read refuses by name (roll_queue_worktree_holder_pid_unreadable)"
# The gate pid is gone; only the recorded group is alive.
kh_holder "$KQ_DEAD" "$KH_DEAD2" KH-Z "$kh_owned" > "$KH_HOLDER"
kq_queue kh-u-group "$KH_FAIL_GATE" "$KH_SCRATCH" KH-U
assert_rc 2 "$KQ_RC" "holder: with the lock free, a live recorded gate group refuses (exit 2)"
assert_eq "$(kh_locked "gate pgid=$kh_owned row=KH-Z round=1 result=$KH_SCRATCH_ABS/KH-Z/run-r1.json")" "$(kq_first_err kh-u-group)" \
  "holder: with the lock free, a live recorded gate group refuses by name, never naming the gone pids (roll_queue_worktree_locked)"
PATH="$KQ_EPERM_BIN:$PATH" ROLL_TEST_KILL_EPERM_PID="$kh_owned" \
  kq_queue kh-u-group-unreadable "$KH_FAIL_GATE" "$KH_SCRATCH" KH-U
assert_rc 2 "$KQ_RC" "holder: a recorded group whose liveness cannot be read refuses (exit 2)"
assert_has "$(kq_first_err kh-u-group-unreadable)" "roll_queue_worktree_holder_pid_unreadable: $ROOT: the liveness of gate pgid=$kh_owned in $KH_HOLDER cannot be read" \
  "holder: a recorded group whose liveness cannot be read refuses by name (roll_queue_worktree_holder_pid_unreadable)"
kh_stop "$kh_owned"
assert_absent "$KH_SCRATCH/KH-U/lane-r1.key" "holder: the live and unreadable refusals write no key record"
assert_eq "$kh_u_before" "$(kh_lines)" "holder: the live and unreadable refusals start no lane"
kh_clear

# KH8: the lock is held but every pid the record names is gone: the refusal
# names the record as stale and never names a dead pid as the holder; with no
# record it says unrecorded. A python process stands in for the lock's holder.
KH_FLOCK_READY="$TMP/kh-flock.ready"
python3 -c '
import fcntl, sys, time
handle = open(sys.argv[1], "a")
fcntl.flock(handle, fcntl.LOCK_EX)
open(sys.argv[2], "w").close()
time.sleep(30)
' "$KH_LOCK" "$KH_FLOCK_READY" &
kh_flock=$!
n=0
while [ ! -f "$KH_FLOCK_READY" ] && [ "$n" -lt 50 ]; do
  sleep 0.1
  n=$((n + 1))
done
assert_eq held "$(kq_try_lock "$KH_LOCK")" "holder: the stand-in holds the worktree lock"
printf '%s\n' "$KH_VALID" > "$KH_HOLDER"
kq_job "$KH_SCRATCH" KH-V
kq_queue kh-v-stale "$KH_FAIL_GATE" "$KH_SCRATCH" KH-V
assert_rc 2 "$KQ_RC" "holder: a held lock with a stale record refuses (exit 2)"
assert_eq "$(kh_locked "stale record, no recorded pid or process group is alive (waiter pid=$KQ_DEAD gate pid=$KH_DEAD2 gate pgid=$KH_DEAD2) row=KH-Z round=1 result=$KH_SCRATCH_ABS/KH-Z/run-r1.json")" "$(kq_first_err kh-v-stale)" \
  "holder: a held lock whose record names only gone pids names it stale (roll_queue_worktree_locked)"
kh_clear
kq_queue kh-v-unrecorded "$KH_FAIL_GATE" "$KH_SCRATCH" KH-V
assert_rc 2 "$KQ_RC" "holder: a held lock with no record refuses (exit 2)"
assert_eq "$(kh_locked unrecorded)" "$(kq_first_err kh-v-unrecorded)" \
  "holder: a held lock with no record says unrecorded (roll_queue_worktree_locked)"
kh_stop "$kh_flock"

# KH9: a gate pid that cannot be recorded starts no lane. A python3 shim fails
# only the waiter's rewrite of the holder record (the call that records its
# parent as the gate).
KH_HFAIL_BIN="$TMP/kh-hfail-bin"
mkdir -p "$KH_HFAIL_BIN"
cat > "$KH_HFAIL_BIN/python3" <<EOF
#!/usr/bin/env bash
if [ "\$#" -ge 6 ] && [ "\$1" = -I ] && [ "\$2" = -c ] && [ "\$6" = parent ]; then
  case "\$4" in
    */locks/worktree-*.holder) echo "shim: holder write refused" >&2; exit 1 ;;
  esac
fi
exec "$KQ_REAL_PY" "\$@"
EOF
chmod +x "$KH_HFAIL_BIN/python3"
kq_job "$KH_SCRATCH" KH-W
kh_w_before=$(kh_lines)
PATH="$KH_HFAIL_BIN:$PATH" kq_queue kh-w "$KH_FAIL_GATE" "$KH_SCRATCH" KH-W
assert_rc 0 "$KQ_RC" "holder unwritable: the launcher queues (exit 0)"
kh_w_waiter=$(kh_key_pid KH-W)
if wait_done "$(kh_done KH-W)"; then
  assert_eq 2 "$(cat "$(kh_done KH-W)")" "holder unwritable: the waiter publishes exit 2"
else
  fail "holder unwritable: the waiter publishes a done file"
fi
assert_has "$(cat "$KH_SCRATCH/KH-W/queue-r1.log" 2>/dev/null || :)" \
  "roll_queue_worktree_holder_unwritable: could not record the gate pid in $KH_HOLDER; the lane was not started" \
  "holder unwritable: the waiter refuses by name (roll_queue_worktree_holder_unwritable)"
assert_eq "$kh_w_before" "$(kh_lines)" "holder unwritable: the gate never starts"
kq_wait_gone "$kh_w_waiter" || fail "holder unwritable: the waiter is gone"
assert_absent "$KH_HOLDER" "holder unwritable: the waiter removes the launcher's record when it ends"

# KH10 and KH11: a signal to the gate pid alone while the lane it started still
# runs. The group gate runs its lane as a background child and waits on it, the
# way pool-gate.sh --wait does; the child blocks on its own FIFO until
# kh_pg_release (at most 30 s) and stays in the gate's process group.
KH_PG_FIFO="$TMP/kh-pg.fifo"
mkfifo "$KH_PG_FIFO"
KH_PG_CHILD="$TMP/kh-pg-child.pid"
KH_GROUP_GATE="$TMP/pool-gate-kh-group"
cat > "$KH_GROUP_GATE" <<EOF
#!/usr/bin/env bash
printf 'start pid=%s\n' "\$\$" >> "$KH_GATE_LOG"
(
  exec 3<> "$KH_PG_FIFO"
  read -r -t 30 _ <&3 || :
) </dev/null >/dev/null 2>&1 &
child=\$!
printf '%s\n' "\$child" > "$KH_PG_CHILD"
rc=0
wait "\$child" || rc=\$?
wait || true
exit "\$rc"
EOF
chmod +x "$KH_GROUP_GATE"
kh_pg_release() {
  exec 4<> "$KH_PG_FIFO"
  printf 'go\n' >&4
  exec 4<&-
}
kh_pg_start() { # row: queue the group gate, then wait for its gate and lane child
  local line n=0
  rm -f "$KH_PG_CHILD"
  line=$(( $(kh_lines) + 1 ))
  kq_queue "kh-pg-$1" "$KH_GROUP_GATE" "$KH_SCRATCH" "$1"
  kh_wait_lines "$line"
  while [ ! -s "$KH_PG_CHILD" ] && [ "$n" -lt 50 ]; do
    sleep 0.1
    n=$((n + 1))
  done
  KH_PG_GATE=$(kh_gate_pid "$line")
  KH_PG_LANE=$(cat "$KH_PG_CHILD" 2>/dev/null || :)
}

# KH10: SIGTERM to the recorded gate pid. The gate ends; its lane child runs on
# in the gate's process group, so the waiter keeps the lock and the record and
# publishes nothing, and the next queue refuses by name, naming the group. Once
# the child has exited, the waiter ends the lane and the next queue succeeds.
kq_job "$KH_SCRATCH" KH-G
kq_job "$KH_SCRATCH" KH-H
kh_pg_start KH-G
assert_rc 0 "$KQ_RC" "group: the lane queues (exit 0)"
kh_g_waiter=$(kh_key_pid KH-G)
kh_g_record=$(kh_holder "$kh_g_waiter" "$KH_PG_GATE" KH-G)
assert_eq "$kh_g_record" "$(kh_read_holder)" "group: the record names the waiter, the gate pid and the gate's group"
assert_eq "$KH_PG_GATE" "$(kh_wait_pgid "$KH_PG_LANE" "$KH_PG_GATE")" "group: the lane child runs in the gate's process group"
kill -TERM "$KH_PG_GATE" 2>/dev/null || :
if kq_wait_gone "$KH_PG_GATE"; then pass "group: the gate pid is gone after SIGTERM"; else fail "group: the gate pid is gone after SIGTERM"; fi
if [ -n "$KH_PG_LANE" ] && kill -0 "$KH_PG_LANE" 2>/dev/null; then
  pass "group: the lane child the gate started still runs"
else
  fail "group: the lane child the gate started still runs (pid [$KH_PG_LANE])"
fi
n=0
while [ ! -f "$(kh_done KH-G)" ] && [ "$n" -lt 30 ]; do
  sleep 0.1
  n=$((n + 1))
done
assert_absent "$(kh_done KH-G)" "group: the waiter publishes no done file while the gate's group has a live member"
if kill -0 "$kh_g_waiter" 2>/dev/null; then
  pass "group: the waiter waits while the gate's group has a live member"
else
  fail "group: the waiter waits while the gate's group has a live member (pid [$kh_g_waiter])"
fi
assert_eq held "$(kq_try_lock "$KH_LOCK")" "group: the worktree lock stays held while the gate's group has a live member"
assert_eq "$kh_g_record" "$(kh_read_holder)" "group: the record stays while the gate's group has a live member"
kh_g_before=$(kh_lines)
kq_queue kh-g-busy "$KH_FAIL_GATE" "$KH_SCRATCH" KH-H
assert_rc 2 "$KQ_RC" "group: a second queue on the worktree while the lane child runs refuses (exit 2)"
assert_eq "$(kh_locked "waiter pid=$kh_g_waiter gate pgid=$KH_PG_GATE row=KH-G round=1 result=$KH_SCRATCH_ABS/KH-G/run-r1.json")" "$(kq_first_err kh-g-busy)" \
  "group: the refusal names the live group and the row, never the gone gate pid (roll_queue_worktree_locked)"
assert_absent "$KH_SCRATCH/KH-H/lane-r1.key" "group: the refused queue writes no key record"
assert_eq "$kh_g_before" "$(kh_lines)" "group: the refused queue starts no lane"
kh_pg_release
if kq_wait_gone "$KH_PG_LANE"; then pass "group: the lane child ends"; else fail "group: the lane child ends"; fi
if wait_done "$(kh_done KH-G)"; then
  assert_eq 143 "$(cat "$(kh_done KH-G)")" "group: once the group is empty the waiter publishes the gate's exit (143)"
  assert_absent "$KH_HOLDER" "group: the record is gone once the group is empty and the done file is out"
else
  fail "group: the waiter publishes a done file once the group is empty"
fi
kq_wait_gone "$kh_g_waiter" || fail "group: the waiter is gone"
kq_queue kh-g-free "$KH_FAIL_GATE" "$KH_SCRATCH" KH-H
assert_rc 0 "$KQ_RC" "group: once the gate's group is empty, the next queue succeeds (exit 0)"
if wait_done "$(kh_done KH-H)"; then pass "group: the next lane runs"; else fail "group: the next lane runs"; fi
kq_wait_gone "$(kh_key_pid KH-H)" || fail "group: the next lane's waiter is gone"

# KH11: the waiter is killed (SIGKILL, so its record stays), then the gate pid
# gets SIGTERM. Waiter and gate pid are gone and the lock is free, but the lane
# child runs on in the recorded group: the next queue refuses, naming the
# group. Once the child has exited, the record is stale and the queue proceeds.
kq_job "$KH_SCRATCH" KH-J
kq_job "$KH_SCRATCH" KH-I
kh_pg_start KH-J
assert_rc 0 "$KQ_RC" "group, killed waiter: the lane queues (exit 0)"
kh_j_waiter=$(kh_key_pid KH-J)
kh_j_record=$(kh_holder "$kh_j_waiter" "$KH_PG_GATE" KH-J)
kill -KILL "$kh_j_waiter" 2>/dev/null || :
kq_wait_gone "$kh_j_waiter" || fail "group, killed waiter: the waiter is gone"
kill -TERM "$KH_PG_GATE" 2>/dev/null || :
kq_wait_gone "$KH_PG_GATE" || fail "group, killed waiter: the gate pid is gone"
if [ -n "$KH_PG_LANE" ] && kill -0 "$KH_PG_LANE" 2>/dev/null; then
  pass "group, killed waiter: the lane child still runs"
else
  fail "group, killed waiter: the lane child still runs (pid [$KH_PG_LANE])"
fi
assert_eq free "$(kq_try_lock "$KH_LOCK")" "group, killed waiter: the lock itself is free"
assert_eq "$kh_j_record" "$(kh_read_holder)" "group, killed waiter: the record still names the gate's group"
kh_j_before=$(kh_lines)
kq_queue kh-j-busy "$KH_FAIL_GATE" "$KH_SCRATCH" KH-I
assert_rc 2 "$KQ_RC" "group, killed waiter: a queue while the lane child runs refuses (exit 2)"
assert_eq "$(kh_locked "gate pgid=$KH_PG_GATE row=KH-J round=1 result=$KH_SCRATCH_ABS/KH-J/run-r1.json")" "$(kq_first_err kh-j-busy)" \
  "group, killed waiter: the refusal names the live group and the row (roll_queue_worktree_locked)"
assert_eq "$kh_j_before" "$(kh_lines)" "group, killed waiter: the refused queue starts no lane"
kh_pg_release
kq_wait_gone "$KH_PG_LANE" || fail "group, killed waiter: the lane child ends"
kq_queue kh-j-free "$KH_FAIL_GATE" "$KH_SCRATCH" KH-I
assert_rc 0 "$KQ_RC" "group, killed waiter: once the group is empty, the next queue succeeds (exit 0)"
if wait_done "$(kh_done KH-I)"; then pass "group, killed waiter: the next lane runs"; else fail "group, killed waiter: the next lane runs"; fi
kq_wait_gone "$(kh_key_pid KH-I)" || fail "group, killed waiter: the next lane's waiter is gone"
assert_absent "$KH_HOLDER" "group, killed waiter: the stale record is gone once the next lane has ended"

# Builder confinement must not alter any interactive judgment-seat start line.
LAUNCH="$ROOT/scripts/launch-seat.sh"
JUDGMENT_CWD="$ROOT"
JUDGMENT_BRIEF="$TMP/judgment-brief.md"
CONTINUATION_BRIEF="$TMP/judgment-continuation/handoff-judgment.txt"
printf 'judgment brief\n' > "$JUDGMENT_BRIEF"
mkdir -p "$TMP/judgment-continuation"
printf 'continuation brief\n' > "$CONTINUATION_BRIEF"
# A continuation is told the card of the seat its packet names, so the ROLL
# seat `judgment` is recorded in its scratch as its own launch wrote it.
mkdir -p "$TMP/judgment-continuation"
printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
  2026-11-02T00:00:00Z launch judgment omp "$JUDGMENT_CWD" workspace:7001 - 7001 \
  workspace - - - - >"$TMP/judgment-continuation/seat-lifecycle.tsv"
printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
  2026-11-02T00:00:00Z ROLL omp p/m high "$JUDGMENT_CWD" "$JUDGMENT_BRIEF" workspace:7001 \
  7001 launched - - >"$TMP/judgment-continuation/launch-ledger.tsv"
for kind in CHART ROLL MERGE SWEEP continuation; do
  brief="$JUDGMENT_BRIEF"
  [ "$kind" != continuation ] || brief="$CONTINUATION_BRIEF"
  judgment_out=$(HOME="$HOME" "$LAUNCH" --kind "$kind" --harness omp --model p/m \
    --thinking high --cwd "$JUDGMENT_CWD" --brief "$brief" \
    --scratch "$TMP/judgment-$kind" --name "judgment-$kind" --dry-run --no-census)
  judgment_start=$(printf '%s\n' "$judgment_out" | grep '^omp ')
  assert_eq "omp --cwd $JUDGMENT_CWD --model p/m --thinking high" \
    "$judgment_start" "$kind judgment start line exact"
done

# --- engine socket: roll-queue takes every argv from the engine's launch operation ---
# Rows 1 to 10 of the launch-operation parity table; row 11 is the empty-remainder
# loop above and row 6 the missing-codex case above.
SK_SCRIPT_DIR="$(cd "$(dirname "$SCRIPT")" && pwd)"
SK_GATE="$SK_SCRIPT_DIR/pool-gate.sh"
SK_PREREQ="$(cd "$SK_SCRIPT_DIR/.." && pwd)/skills/orchestrate/managed_hook_prereq.py"
SK_HOOK="$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs"
sk_q() {
  local r="" a q
  for a in "$@"; do printf -v q '%q' "$a"; r="$r${r:+ }$q"; done
  printf '%s' "$r"
}
sk_job() { # scratch job
  mkdir -p "$1/$2" "$1/dispatch"
  [ -e "$1/$2/worktree" ] || ln -s "$ROOT" "$1/$2/worktree"
  printf 'brief body\n' > "$1/$2/brief-1.md"
  printf '%s\n' "$FIXTURE_BASE" > "$1/dispatch/$2.base"
}
sk_snapshot() { find "$1" -print | sort; }

# Row 1: the planned prereq and gate lines equal today's argv, token for token.
# Expected lines are spelled out here, in today's order, not read from the engine.
sk_expect_dry() { # model pool cap
  local model="$1" pool="$2" cap="$3" fs json
  fs="{ \"$COMMON_DIR_ABS\"=\"write\", \"$HOME/.omp\"=\"write\", \"$SCRATCH_ABS/handback/$JOB-r$ROUND\"=\"write\", \"$SCRATCH_ABS/dispatch\"=\"read\" }"
  local agent=(omp -p --model "$model" --thinking high --no-session --cwd "$ROOT" --mode json
    --config "$SCRATCH_ABS/$JOB/run-r$ROUND.omp-config.yml" --hook "$SK_HOOK"
    --tools=bash,edit,glob,grep,read,write "$SCRATCH/$JOB/brief-$ROUND.md")
  local wrapper=(codex sandbox -C "$ROOT" --permission-profile lane -c 'permissions.lane.extends=":workspace"'
    -c "permissions.lane.filesystem=$fs" -c 'permissions.lane.network={ enabled=true }' --)
  json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "${agent[@]}")
  printf 'DRY-RUN %s\n' "$(sk_q python3 "$SK_PREREQ" --harness omp --running-argv-json "$json")"
  printf 'DRY-RUN %s < /dev/null\n' "$(sk_q bash "$SK_GATE" "$pool" --cap "$cap" --queued-stderr "$SCRATCH/$JOB/run-r$ROUND.err" --wait --drop-tool-updates -- "${wrapper[@]}" "${agent[@]}")"
}
for sk_case in "xai-oauth/grok-4.7 xai 6" "google-antigravity/gemini-3.8-flash gemini 4" "openai-codex/gpt-5.6-sol openai-codex 4"; do
  read -r sk_model sk_pool sk_cap <<< "$sk_case"
  rc=0
  sk_out=$(ROLL_MODEL="$sk_model" PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/sk-dry.err") || rc=$?
  assert_rc 0 "$rc" "engine parity: $sk_model dry-run exits 0"
  assert_eq "$(sk_expect_dry "$sk_model" "$sk_pool" "$sk_cap")" "$(printf '%s\n' "$sk_out" | grep -E '^DRY-RUN (python3|bash) ')" \
    "engine parity: $sk_model prereq and gate lines equal today's"
done

# Row 3: caps. XAI_CAP is read by the engine; ROLL_POOL_CAP wins; empty values are unset.
rc=0
sk_out=$(XAI_CAP=3 PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>/dev/null) || rc=$?
assert_has "$sk_out" "pool-gate.sh xai --cap 3 " "engine caps: XAI_CAP=3 with ROLL_POOL_CAP unset gives 3"
sk_out=$(XAI_CAP=3 ROLL_POOL_CAP=2 PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>/dev/null) || rc=$?
assert_has "$sk_out" "pool-gate.sh xai --cap 2 " "engine caps: ROLL_POOL_CAP wins over XAI_CAP"
sk_out=$(XAI_CAP= ROLL_POOL_CAP= PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>/dev/null) || rc=$?
assert_has "$sk_out" "pool-gate.sh xai --cap 6 " "engine caps: empty XAI_CAP and empty ROLL_POOL_CAP behave as unset"
sk_out=$(XAI_CAP=3 ROLL_POOL_CAP= PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>/dev/null) || rc=$?
assert_has "$sk_out" "pool-gate.sh xai --cap 3 " "engine caps: empty ROLL_POOL_CAP leaves XAI_CAP in force"

# Row 2: no engine declaration refuses by name before any write, dry run and live.
SK_EMPTY_XDG="$TMP/sk-empty-xdg"
mkdir -p "$SK_EMPTY_XDG"
SK_LOG="$TMP/sk-prereq.log"
SK_LOGGER="$TMP/sk-prereq-logger"
cat > "$SK_LOGGER" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "$SK_LOG"
exit 0
EOF
chmod +x "$SK_LOGGER"
SK_SC="$TMP/sk-scratch"
sk_job "$SK_SC" SK-NOENGINE
: > "$SK_LOG"
: > "$SHIM_LOG"
for sk_mode in dry live; do
  sk_flags=()
  [ "$sk_mode" = dry ] && sk_flags=(--dry-run)
  sk_before=$(sk_snapshot "$SK_SC")
  rc=0
  PATH="$BIN:$PATH" XDG_CONFIG_HOME="$SK_EMPTY_XDG" ROLL_PREREQ="$SK_LOGGER" "$SCRIPT" ${sk_flags[@]+"${sk_flags[@]}"} --scratch "$SK_SC" SK-NOENGINE 1 >"$TMP/sk-noengine.out" 2>"$TMP/sk-noengine.err" || rc=$?
  [ "$rc" -ne 0 ] && pass "no engine $sk_mode: exits nonzero" || fail "no engine $sk_mode: exits nonzero"
  assert_has "$(cat "$TMP/sk-noengine.err")" "lane_engine_unconfigured" "no engine $sk_mode: refuses by name"
  assert_eq "" "$(cat "$TMP/sk-noengine.out")" "no engine $sk_mode: prints no plan"
  assert_eq "$sk_before" "$(sk_snapshot "$SK_SC")" "no engine $sk_mode: no lock folder, done file, hand-back dir, config or queued job"
  assert_eq "" "$(cat "$SK_LOG")" "no engine $sk_mode: the prereq never ran"
  assert_eq "" "$(cat "$SHIM_LOG")" "no engine $sk_mode: nothing launched"
done

# Row 5: the engine's launch operation is called once per run.
SK_PYSHIM="$TMP/sk-pyshim"
SK_LAUNCH_LOG="$TMP/sk-launch.log"
mkdir -p "$SK_PYSHIM"
SK_REAL_PY="$(command -v python3)"
cat > "$SK_PYSHIM/python3" <<EOF
#!/usr/bin/env bash
case "\$*" in *"engine A launch"*) printf 'launch\n' >> "$SK_LAUNCH_LOG" ;; esac
exec "$SK_REAL_PY" "\$@"
EOF
chmod +x "$SK_PYSHIM/python3"
sk_job "$SK_SC" SK-ONCE
: > "$SK_LAUNCH_LOG"
rc=0
PATH="$SK_PYSHIM:$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SK_SC" SK-ONCE 1 >/dev/null 2>&1 || rc=$?
assert_rc 0 "$rc" "launch count: dry run exits 0"
assert_eq 1 "$(wc -l < "$SK_LAUNCH_LOG" | tr -d ' ')" "launch count: dry run calls the launch operation once"
: > "$SK_LAUNCH_LOG"
: > "$SK_LOG"
rc=0
PATH="$SK_PYSHIM:$BIN:$PATH" ROLL_PREREQ="$SK_LOGGER" ROLL_GATE="$GATE_STUB" "$SCRIPT" --scratch "$SK_SC" SK-ONCE 1 >/dev/null 2>&1 || rc=$?
assert_rc 0 "$rc" "launch count: live run exits 0"
wait_done "$SK_SC/SK-ONCE/SK-ONCE-build-r1.done" || fail "launch count: live run publishes a done file"
assert_eq 1 "$(wc -l < "$SK_LAUNCH_LOG" | tr -d ' ')" "launch count: live run calls the launch operation once"

# Row 7: the prereq is handed the response harness and the running argv.
assert_has "$(cat "$SK_LOG")" "--harness omp --running-argv-json [" "prereq harness: the live prereq gets --harness omp and the argv"

# The roll-queue copy below runs without ROLL_PREREQ, so it needs its own toolkit
# root: scripts from the script under test, and a stub in the default prereq path.
SK_TK="$TMP/sk-toolkit"
mkdir -p "$SK_TK/skills/orchestrate"
mkdir "$SK_TK/scripts"
for entry in "$SK_SCRIPT_DIR"/*; do
  case "${entry##*/}" in dev|tests) continue ;; esac
  cp -R "$entry" "$SK_TK/scripts/"
done
ln -s "$ROOT/skills/_lib" "$SK_TK/skills/_lib"
cat > "$SK_TK/skills/orchestrate/managed_hook_prereq.py" <<'EOF'
import json, os, sys
with open(os.environ["SK_PREREQ_LOG"], "a") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\n")
sys.exit(int(os.environ.get("SK_PREREQ_RC", "0")))
EOF
chmod 644 "$SK_TK/skills/orchestrate/managed_hook_prereq.py"
SK_TK_SCRIPT="$SK_TK/scripts/roll-queue.sh"

# Row 8: ROLL_PREREQ unset keeps today's behaviour: the default path runs under
# python3 (the stub is not executable), with today's arguments, and its exit code
# passes through. The dry-run line is unchanged.
sk_job "$SK_SC" SK-DEFAULT
: > "$SK_LOG"
rc=0
env -u ROLL_PREREQ SK_PREREQ_LOG="$SK_LOG" SK_PREREQ_RC=7 PATH="$BIN:$PATH" "$SK_TK_SCRIPT" --scratch "$SK_SC" SK-DEFAULT 1 >"$TMP/sk-default.out" 2>"$TMP/sk-default.err" || rc=$?
assert_rc 7 "$rc" "prereq unset: the default prereq's exit code passes through"
assert_has "$(cat "$TMP/sk-default.err")" "refuse: prereq exit 7" "prereq unset: names the refusal"
assert_has "$(cat "$SK_LOG")" '["--harness", "omp", "--running-argv-json", "[\"omp\", \"-p\", \"--model\"' "prereq unset: the default prereq ran with today's arguments"
rc=0
sk_out=$(env -u ROLL_PREREQ PATH="$BIN:$PATH" "$SK_TK_SCRIPT" --dry-run --scratch "$SK_SC" SK-DEFAULT 1 2>/dev/null) || rc=$?
assert_has "$sk_out" "DRY-RUN python3 $SK_TK/skills/orchestrate/managed_hook_prereq.py --harness omp --running-argv-json" "prereq unset: the dry-run prereq line is unchanged"

# Row 9: an empty ROLL_PREREQ is unset; an explicit invalid value refuses before any write.
sk_job "$SK_SC" SK-EMPTYPREREQ
: > "$SK_LOG"
rc=0
ROLL_PREREQ= SK_PREREQ_LOG="$SK_LOG" SK_PREREQ_RC=7 PATH="$BIN:$PATH" "$SK_TK_SCRIPT" --scratch "$SK_SC" SK-EMPTYPREREQ 1 >/dev/null 2>&1 || rc=$?
assert_rc 7 "$rc" "prereq empty: behaves as unset"
SK_NOEXEC="$TMP/sk-prereq-noexec"
printf '#!/usr/bin/env bash\nexit 0\n' > "$SK_NOEXEC"
chmod 644 "$SK_NOEXEC"
for sk_bad in "$TMP/sk-prereq-missing" "$SK_NOEXEC" "$TMP"; do
  for sk_mode in dry live; do
    sk_flags=()
    [ "$sk_mode" = dry ] && sk_flags=(--dry-run)
    sk_job "$SK_SC" SK-BADPREREQ
    sk_before=$(sk_snapshot "$SK_SC")
    rc=0
    PATH="$BIN:$PATH" ROLL_PREREQ="$sk_bad" "$SCRIPT" ${sk_flags[@]+"${sk_flags[@]}"} --scratch "$SK_SC" SK-BADPREREQ 1 >"$TMP/sk-bad.out" 2>"$TMP/sk-bad.err" || rc=$?
    assert_rc 2 "$rc" "prereq invalid ($sk_bad) $sk_mode: exits 2"
    assert_has "$(cat "$TMP/sk-bad.err")" "roll_queue_prereq_invalid" "prereq invalid ($sk_bad) $sk_mode: refuses by name"
    assert_eq "$sk_before" "$(sk_snapshot "$SK_SC")" "prereq invalid ($sk_bad) $sk_mode: nothing written"
  done
done

# Row 10: a HOME the engine's roots operation cannot represent (quote and backslash)
# is refused by the facade before any write; there is no local fallback.
mkdir -p "$QUOTED_HOME/.claude/hooks"
sk_job "$SK_SC" SK-QUOTED
for sk_mode in dry live; do
  sk_flags=()
  [ "$sk_mode" = dry ] && sk_flags=(--dry-run)
  sk_before=$(sk_snapshot "$SK_SC")
  rc=0
  PATH="$BIN:$PATH" HOME="$QUOTED_HOME" ROLL_PREREQ="$SK_LOGGER" "$SCRIPT" ${sk_flags[@]+"${sk_flags[@]}"} --scratch "$SK_SC" SK-QUOTED 1 >"$TMP/sk-quoted.out" 2>"$TMP/sk-quoted.err" || rc=$?
  assert_rc 2 "$rc" "quoted HOME $sk_mode: exits 2"
  assert_has "$(cat "$TMP/sk-quoted.err")" "lane_engine_response_invalid" "quoted HOME $sk_mode: refused by the facade"
  assert_eq "" "$(cat "$TMP/sk-quoted.out")" "quoted HOME $sk_mode: prints no plan"
  assert_eq "$sk_before" "$(sk_snapshot "$SK_SC")" "quoted HOME $sk_mode: nothing written"
done

# --- live path: the real gate drops update events, and a dead filter makes no result ---
# The codex stand-in plays the lane's event stream; the pgrep stand-in reports no
# holder; the python3 stand-in changes only the gate's filter call.
DU_BIN="$TMP/du-bin"
mkdir -p "$DU_BIN"
DU_EVENTS="$TMP/du-events.jsonl"
{
  printf '%s\n' '{"type":"tool_execution_update","toolCallId":"t1","partialResult":{"details":{"trace":["du-trace"]}}}'
  cat "$COMPLETED_FIXTURE"
} > "$DU_EVENTS"
DU_REAL_PY="$(command -v python3)"
cat > "$DU_BIN/codex" <<EOF
#!/usr/bin/env bash
cat "$DU_EVENTS"
printf diagnostic-tail >&2
EOF
printf '#!/usr/bin/env bash\nexit 1\n' > "$DU_BIN/pgrep"
cat > "$DU_BIN/python3" <<EOF
#!/usr/bin/env bash
case "\$*" in
  *tool_execution_update*)
    if [ "\${DU_FILTER_MODE:-}" = forward-then-fail ]; then cat; exit 3; fi
    ;;
esac
exec "$DU_REAL_PY" "\$@"
EOF
chmod +x "$DU_BIN/codex" "$DU_BIN/pgrep" "$DU_BIN/python3"
for du_case in healthy dead; do
  du_job="DU-$du_case"
  du_mode=""
  [ "$du_case" = healthy ] || du_mode=forward-then-fail
  sk_job "$SK_SC" "$du_job"
  rc=0
  PATH="$DU_BIN:$BIN:$PATH" DU_FILTER_MODE="$du_mode" ROLL_PREREQ="$SK_LOGGER" ROLL_GATE="$SK_GATE" ROLL_POOL_CAP=9 \
    "$SCRIPT" --scratch "$SK_SC" "$du_job" 1 >"$TMP/$du_job.out" 2>"$TMP/$du_job.err" || rc=$?
  assert_rc 0 "$rc" "update filter $du_case: the queue parent exits 0"
  du_done="$SK_SC/$du_job/$du_job-build-r1.done"
  du_n=0
  while [ ! -f "$du_done" ] && [ "$du_n" -lt 600 ]; do
    sleep 0.1
    du_n=$((du_n + 1))
  done
  du_events=$(cat "$SK_SC/$du_job/run-r1.events.jsonl" 2>/dev/null || true)
  assert_absent "$SK_SC/$du_job/pool-r1.log" "update filter $du_case: no mixed log"
  du_err=$(cat "$SK_SC/$du_job/run-r1.err" 2>/dev/null || :)
  assert_has "$du_err" "diagnostic-tail" "update filter $du_case: stderr tail retained"
  assert_not_has "$du_err" "agent_end" "update filter $du_case: events stay out of stderr"
  assert_has "$du_events" '"type":"agent_end"' "update filter $du_case: the terminal event reaches the events file"
  if [ "$du_case" = healthy ]; then
    assert_eq 0 "$(cat "$du_done" 2>/dev/null || true)" "update filter healthy: the lane publishes exit 0"
    assert_not_has "$du_events" "tool_execution_update" "update filter healthy: the queued gate keeps update events out of the events file"
    cmp -s "$COMPLETED_FIXTURE" "$SK_SC/$du_job/run-r1.events.jsonl" && pass "filtered queue bytes match" || fail "filtered queue bytes differ"
    [ -f "$SK_SC/$du_job/run-r1.json" ] && pass "update filter healthy: a lane result is written" || fail "update filter healthy: a lane result is written"
  else
    assert_eq 70 "$(cat "$du_done" 2>/dev/null || true)" "update filter dead: the lane publishes the gate's failure"
    [ ! -e "$SK_SC/$du_job/run-r1.json" ] && pass "update filter dead: no lane result despite a terminal event" || fail "update filter dead: no lane result despite a terminal event"
    assert_has "$(cat "$SK_SC/$du_job/run-r1.err" 2>/dev/null || true)" "pool_gate_filter_failed" "update filter dead: the refusal names the filter"
  fi
done

# Only stderr stays open across the timeout group's exit. The relay must
# keep the waiter from releasing the worktree before this last writer drains.
sk_job "$SK_SC" DU-drain
cat > "$DU_BIN/codex" <<EOF
#!/usr/bin/env bash
cat "$COMPLETED_FIXTURE"
exec 1>&-
(
  touch "$TMP/du-writer"
  for n in {1..150}; do [ ! -f "$TMP/du-release" ] || break; sleep 0.1; done
  printf drained >&2
) &
EOF
PATH="$DU_BIN:$BIN:$PATH" ROLL_PREREQ="$SK_LOGGER" ROLL_GATE="$SK_GATE" ROLL_POOL_CAP=9 \
  "$SCRIPT" --scratch "$SK_SC" DU-drain 1 >"$TMP/drain.out" 2>"$TMP/drain.err"
du_done="$SK_SC/DU-drain/DU-drain-build-r1.done"
wait_done "$TMP/du-writer" || fail "stderr writer did not start"
sleep 1
assert_absent "$du_done" "stderr-only writer delays completion"
assert_eq held "$(kq_try_lock "$SK_SC/locks/worktree-$KQ_LOCK_TAG.lock")" "stderr-only writer holds worktree lock"
touch "$TMP/du-release"
if wait_done "$du_done"; then
  assert_has "$(cat "$SK_SC/DU-drain/run-r1.err")" "drained" "stderr drained before done"
else
  fail "stderr drain: missing completion"
fi
assert_eq free "$(kq_try_lock "$SK_SC/locks/worktree-$KQ_LOCK_TAG.lock")" "drain releases lock before done"

# --- builder model and guard hook: the caller's value, else the engine's answer ---
# sk_engine <name> <python>: a pinned engine fixture with <python> appended to
# its engine; prints the XDG_CONFIG_HOME. The repository is <TMP>/<name>/engine-repo.
sk_engine() {
  local xdg repo revision
  mkdir -p "$TMP/$1" || return 1
  xdg=$(make_engine_fixture "$TMP/$1" "$ROOT") || return 1
  repo="$(cd "$TMP/$1" && pwd -P)/engine-repo"
  printf '\n%s\n' "$2" >> "$repo/engine.py"
  revision=$(
    for name in $(compgen -e); do
      case "$name" in (GIT_*) unset "$name" ;; esac
    done
    export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
    git -C "$repo" -c user.name=roll-queue-test -c user.email=roll-queue-test@example.invalid \
      commit -q -am "Change the engine fixture" &&
      git -C "$repo" rev-parse HEAD
  ) || return 1
  python3 -c '
import json, sys
path, revision = sys.argv[1:]
with open(path) as handle:
    document = json.load(handle)
document["revision"] = revision
with open(path, "w") as handle:
    json.dump(document, handle)
' "$xdg/harness-core/second-family-engine.json" "$revision" || return 1
  printf '%s\n' "$xdg"
}

# The fixture's defaults differ from the shipped ones, so a value this script
# held itself could not pass for the engine's answer.
DF_XDG=$(sk_engine df-engine 'QUEUED_BUILD_MODEL = "xai-oauth/fixture-default"
QUEUED_BUILD_HOOK = "~/.claude/hooks/fixture-guard.mjs"')
DF_REPO="$(cd "$TMP/df-engine" && pwd -P)/engine-repo"
DF_HOOK="$HOME/.claude/hooks/fixture-guard.mjs"
: > "$DF_HOOK"
DF_CALLER_HOOK="$TMP/caller-guard.mjs"
: > "$DF_CALLER_HOOK"
DF_CALLER_MODEL=openai-codex/gpt-5.6-sol
df_dry() { # env words...
  env -u ROLL_MODEL -u ROLL_HOOK XDG_CONFIG_HOME="$DF_XDG" POOL_TEST_ENGINE_REPO="$DF_REPO" PATH="$BIN:$PATH" "$@" \
    "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" 2>"$TMP/df.err" | grep '^DRY-RUN bash '
}
df_case() { # label model hook env words...
  local label="$1" model="$2" hook="$3" line
  shift 3
  line=$(df_dry "$@") || line="(refused: $(cat "$TMP/df.err"))"
  assert_has "$line" " --model $model " "$label: the model"
  assert_has "$line" " --hook $hook " "$label: the guard hook"
}
df_case "defaults: caller model and hook both win" "$DF_CALLER_MODEL" "$DF_CALLER_HOOK" \
  ROLL_MODEL="$DF_CALLER_MODEL" ROLL_HOOK="$DF_CALLER_HOOK"
df_case "defaults: a model-only override keeps the engine's hook" "$DF_CALLER_MODEL" "$DF_HOOK" \
  ROLL_MODEL="$DF_CALLER_MODEL"
df_case "defaults: a hook-only override keeps the engine's model" xai-oauth/fixture-default "$DF_CALLER_HOOK" \
  ROLL_HOOK="$DF_CALLER_HOOK"
df_case "defaults: the engine answer supplies both" xai-oauth/fixture-default "$DF_HOOK"
df_case "defaults: an empty ROLL_HOOK is left out" xai-oauth/fixture-default "$DF_HOOK" ROLL_HOOK=

# Live: the answered hook is the file checked, and the answered model is the one
# the spawn row records.
sk_job "$SK_SC" SK-ANSWERED
rc=0
env -u ROLL_MODEL -u ROLL_HOOK XDG_CONFIG_HOME="$DF_XDG" POOL_TEST_ENGINE_REPO="$DF_REPO" PATH="$BIN:$PATH" \
  ROLL_PREREQ="$PREREQ_STUB" ROLL_GATE="$GATE_SUCCESS_STUB" \
  "$SCRIPT" --scratch "$SK_SC" SK-ANSWERED 1 >"$TMP/df-live.out" 2>"$TMP/df-live.err" || rc=$?
assert_rc 0 "$rc" "defaults live: queues with neither value supplied"
if wait_done "$SK_SC/SK-ANSWERED/SK-ANSWERED-build-r1.done"; then
  assert_eq 0 "$(cat "$SK_SC/SK-ANSWERED/SK-ANSWERED-build-r1.done")" "defaults live: the lane completes"
else
  fail "defaults live: publishes a done file"
fi
assert_has "$(grep 'build:SK-ANSWERED ' "$SK_SC/spawns.tsv" 2>/dev/null || :)" "$(printf '\txai-oauth/fixture-default\t')" \
  "defaults live: the spawn row records the answered model"

# No caller value and no answer: refused by name, each default on its own, before
# anything is written.
DF_NONE_XDG=$(sk_engine df-none '_answered = _launch
def _launch(request):
    response = _answered(request)
    if request["model"] is None:
        response["model"] = None
    if request["hook_path"] is None:
        response["hook_path"] = None
    return response')
DF_NONE_REPO="$(cd "$TMP/df-none" && pwd -P)/engine-repo"
sk_job "$SK_SC" SK-UNANSWERED
: > "$SK_LOG"
: > "$SHIM_LOG"
for df_missing in model hook; do
  case "$df_missing" in
    model) df_env=(ROLL_HOOK="$DF_CALLER_HOOK") ;;
    hook) df_env=(ROLL_MODEL="$DF_CALLER_MODEL") ;;
  esac
  for sk_mode in dry live; do
    sk_flags=()
    [ "$sk_mode" = dry ] && sk_flags=(--dry-run)
    sk_before=$(sk_snapshot "$SK_SC")
    rc=0
    env -u ROLL_MODEL -u ROLL_HOOK XDG_CONFIG_HOME="$DF_NONE_XDG" POOL_TEST_ENGINE_REPO="$DF_NONE_REPO" PATH="$BIN:$PATH" \
      ROLL_PREREQ="$SK_LOGGER" ROLL_GATE="$GATE_STUB" "${df_env[@]}" \
      "$SCRIPT" ${sk_flags[@]+"${sk_flags[@]}"} --scratch "$SK_SC" SK-UNANSWERED 1 >"$TMP/df-none.out" 2>"$TMP/df-none.err" || rc=$?
    assert_rc 2 "$rc" "no $df_missing answer $sk_mode: exits 2"
    assert_has "$(cat "$TMP/df-none.err")" "lane_engine_default_${df_missing}_missing" "no $df_missing answer $sk_mode: refuses by name"
    assert_eq "" "$(cat "$TMP/df-none.out")" "no $df_missing answer $sk_mode: prints no plan"
    assert_eq "$sk_before" "$(sk_snapshot "$SK_SC")" "no $df_missing answer $sk_mode: nothing written"
  done
done
assert_eq "" "$(cat "$SK_LOG")" "no answer: the prereq never ran"
assert_eq "" "$(cat "$SHIM_LOG")" "no answer: nothing launched"

# The engine's default model passes the same checks as a supplied one.
DF_SHAPE_XDG=$(sk_engine df-shape 'QUEUED_BUILD_MODEL = "xai-oauth/"')
DF_SHAPE_REPO="$(cd "$TMP/df-shape" && pwd -P)/engine-repo"
rc=0
env -u ROLL_MODEL XDG_CONFIG_HOME="$DF_SHAPE_XDG" POOL_TEST_ENGINE_REPO="$DF_SHAPE_REPO" PATH="$BIN:$PATH" \
  "$SCRIPT" --dry-run --scratch "$SCRATCH" "$JOB" "$ROUND" >"$TMP/df-shape.out" 2>"$TMP/df-shape.err" || rc=$?
assert_rc 2 "$rc" "default model shape: a bare provider default exits 2"
assert_has "$(cat "$TMP/df-shape.err")" "unknown model provider prefix: xai-oauth/" "default model shape: refused as a supplied one is"
assert_eq "" "$(cat "$TMP/df-shape.out")" "default model shape: prints no plan"

[ "$FAILURES" -eq 0 ] || exit 1
printf 'ALL TESTS PASSED\n'
