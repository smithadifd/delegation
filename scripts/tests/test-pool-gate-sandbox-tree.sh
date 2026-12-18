#!/usr/bin/env bash
# Exercise pool-gate's process-tree census with real parent/child relationships.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
GATE="$ROOT/scripts/pool-gate.sh"
# Scratch space goes under TMPDIR when it is set, else /tmp. The engine
# fixture resolves the physical path itself, so a symlinked TMPDIR is fine.
TMP_ROOT="${TMPDIR:-/tmp}"
TMP="$(mktemp -d "${TMP_ROOT%/}/test-pool-gate-sandbox-tree.XXXXXX")"
NS="pool-tree-$$-x"
HOLDER_PIDS=""
FAILURES=0
SELECTED="${1:-all}"
export POOL_GATE_PGREP_PATTERN_PREFIX="$NS"

# Second-family engine fixture. A temporary git repository at a physical path
# holds byte copies of the lanes fixture (adapter, engine and model policy),
# and a declaration under an XDG_CONFIG_HOME inside the scratch directory pins
# it. The fixture is held in this part. Git runs with GIT_* cleared and global
# and system config disabled. The machine's own declaration is never read.
# Usage: make_engine_fixture <scratch dir> <repository root>; prints the
# XDG_CONFIG_HOME.
make_engine_fixture() {
  local base repo xdg revision source_dir
  base=$(cd "$1" && pwd -P) || return 1
  source_dir="$2/scripts/tests/fixtures/pool-gate-engine"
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

ENGINE_XDG=$(make_engine_fixture "$TMP" "$ROOT") || { echo "FAIL: engine fixture could not be built"; exit 1; }
HOME="$(cd "$TMP" && pwd -P)/home"
mkdir -p "$HOME"
export XDG_CONFIG_HOME="$ENGINE_XDG"
# Holders never fork while they are alive. A holder that loops on an external
# sleep forks every second, and on Linux a forked child shows its parent's
# command line until it execs, so pgrep counts it as one more holder. Each
# holder instead opens this FIFO read-write (so it is its own writer and never
# sees end of file) and blocks in the builtin read. Nothing writes to it.
HOLD_FIFO="$TMP/hold.fifo"
mkfifo "$HOLD_FIFO" || { echo "FAIL: holder FIFO could not be made"; exit 1; }
export HOLD_FIFO
HOLD_BODY='exec 3<>"$HOLD_FIFO"; read -r _ <&3'
XAI_CENSUS="${NS}.*omp -p .*--model xai-oauth/"
EXPECTED_HOLDERS=0
LOOP_HELPER="$TMP/loop-holder.sh"
INTERMEDIATE_HELPER="$TMP/intermediate-holder.sh"
CHAIN_HELPER="$TMP/chain-holder.sh"
cat > "$LOOP_HELPER" <<'HELPER'
#!/usr/bin/env bash
exec 3<>"$HOLD_FIFO"
read -r _ <&3
HELPER
cat > "$INTERMEDIATE_HELPER" <<'HELPER'
#!/usr/bin/env bash
child_argv=$(cat "$1")
"$3" "$child_argv" &
child=$!
printf '%s\n' "$child" > "$2"
wait "$child"
HELPER
cat > "$CHAIN_HELPER" <<'HELPER'
#!/usr/bin/env bash
if [ "$1" -gt 0 ]; then
  "$0" "$(($1 - 1))" "$2" "$3" "$4" &
  wait "$!"
else
  child_argv=$(cat "$2")
  "$4" "$child_argv" &
  child=$!
  printf '%s\n' "$child" > "$3"
  wait "$child"
fi
HELPER
chmod +x "$LOOP_HELPER" "$INTERMEDIATE_HELPER" "$CHAIN_HELPER"

# Fake production wrapper. The census decides wrapper-ness from argv0 and argv1,
# so the wrapper must really be a process whose argv0 is codex and whose argv1
# is sandbox. Each $TMP/fake-<body>/ holds codex and notcodex symlinks to bash
# plus a script named sandbox; bash runs the script named by its first
# argument, found in the cwd, so that script is the fake codex body and the
# process keeps the argv "codex sandbox -C ... -- omp -p ...".
make_fake_dir() {
  mkdir -p "$TMP/fake-$1"
  ln -s "$(command -v bash)" "$TMP/fake-$1/codex"
  ln -s "$(command -v bash)" "$TMP/fake-$1/notcodex"
}
make_fake_dir direct
make_fake_dir intermediate
make_fake_dir exited
make_fake_dir chain
# The flagless wrapper's absolute argv0 holds the namespace, so the namespaced
# census lists a wrapper with nothing but "-- omp" after "sandbox".
make_fake_dir "${NS}-flagless"
cat > "$TMP/fake-direct/sandbox" <<'BODY'
"$LOOP_HELPER" "$FAKE_CHILD_ARGV" &
child=$!
printf '%s\n' "$child" > "$FAKE_CHILD_FILE"
wait "$child"
BODY
cat > "$TMP/fake-intermediate/sandbox" <<'BODY'
"$INTERMEDIATE_HELPER" "$FAKE_ARGV_FILE" "$FAKE_CHILD_FILE" "$LOOP_HELPER" &
intermediate=$!
printf '%s\n' "$intermediate" > "$FAKE_INTERMEDIATE_FILE"
wait "$intermediate"
BODY
cat > "$TMP/fake-exited/sandbox" <<'BODY'
bash -c 'sleep 0.15' -- "$FAKE_CHILD_ARGV" &
child=$!
printf '%s\n' "$child" > "$FAKE_CHILD_FILE"
wait "$child"
printf 'reaped\n' > "$FAKE_REAPED_FILE"
exec 3<>"$HOLD_FIFO"
read -r _ <&3
BODY
cat > "$TMP/fake-chain/sandbox" <<'BODY'
"$CHAIN_HELPER" "$FAKE_INTERMEDIATES" "$FAKE_ARGV_FILE" "$FAKE_CHILD_FILE" "$LOOP_HELPER" &
top=$!
wait "$top"
BODY
cp "$TMP/fake-direct/sandbox" "$TMP/fake-${NS}-flagless/sandbox"


pass() { printf 'PASS: %s\n' "$1"; }
fail() { printf 'FAIL: %s\n' "$1"; FAILURES=$((FAILURES + 1)); }

# Resolve before installing any mock, with only system directories in the
# lookup path. All suite-owned mocks live under TMP. Canonicalize symlinks so
# an absolute alias into that tree cannot pass as a real process tool.
MOCK_ROOT="$(cd "$TMP" && pwd -P)"
require_real_process_binary() {
  local name="$1" candidate="$2" real
  case "$candidate" in
    /*) ;;
    *) printf 'mock-real-binary-invalid: %s requires an absolute path\n' "$name" >&2; return 2 ;;
  esac
  real=$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$candidate") || return 2
  case "$real" in
    "$MOCK_ROOT"/*)
      printf 'mock-real-binary-is-mock: %s\n' "$name" >&2
      return 2
      ;;
  esac
  if [ ! -f "$real" ] || [ ! -x "$real" ]; then
    printf 'mock-real-binary-unavailable: %s\n' "$name" >&2
    return 2
  fi
  printf '%s\n' "$real"
}

resolve_real_process_binary() {
  local name="$1" candidate
  candidate=$(PATH=/usr/bin:/bin:/usr/sbin:/sbin type -P "$name") || candidate=""
  require_real_process_binary "$name" "$candidate"
}

# A nested mock must stop before any external command, even if a future edit
# accidentally delegates through PATH. An empty inherited marker counts too.
write_process_mock_header() {
  cat > "$1" <<'MOCK'
#!/bin/bash
if [ "${POOL_TREE_PROCESS_MOCK_ACTIVE+x}" = x ]; then
  printf 'mock-recursion: %s\n' "${0##*/}" >&2
  exit 2
fi
export POOL_TREE_PROCESS_MOCK_ACTIVE=1
MOCK
}

remember_pid() {
  HOLDER_PIDS="$HOLDER_PIDS $1"
}

stop_holders() {
  local pid
  for pid in $HOLDER_PIDS; do
    kill "$pid" 2>/dev/null || true
  done
  for pid in $HOLDER_PIDS; do
    wait "$pid" 2>/dev/null || true
  done
  pkill -f "${NS}.*omp -p .*--model xai-oauth/" 2>/dev/null || true
  HOLDER_PIDS=""
  EXPECTED_HOLDERS=0
}

cleanup() {
  stop_holders
  if [ -d "$TMP" ]; then
    rm -r "$TMP" || true
  fi
  return 0
}
trap cleanup EXIT
REAL_PGREP=$(resolve_real_process_binary pgrep) || { fail "real pgrep resolution refused"; exit 1; }
REAL_PS=$(resolve_real_process_binary ps) || { fail "real ps resolution refused"; exit 1; }
readonly REAL_PGREP REAL_PS

wait_for_pid() {
  local pid="$1" i
  for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    if kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
    sleep 0.05
  done
  return 1
}

wait_for_file() {
  local path="$1" i
  for i in $(seq 1 200); do
    if [ -s "$path" ]; then
      return 0
    fi
    sleep 0.05
  done
  return 1
}

# kill -0 succeeds as soon as a holder is forked, before it execs into its
# matching command line, so a holder can be missing from a census that runs
# straight after it starts. settle_census waits, with a bound, until pgrep
# shows exactly the expected number of matching processes, and fails by name
# if it never does. Usage: settle_census <count> <label> [<pattern>].
settle_census() {
  local want="$1" label="$2" pattern="${3:-$XAI_CENSUS}" seen="" i
  for i in $(seq 1 200); do
    seen=$(pgrep -f "$pattern" | wc -l | tr -d '[:space:]')
    if [ "$seen" -eq "$want" ]; then
      return 0
    fi
    sleep 0.05
  done
  fail "$label: pgrep never showed exactly $want matching processes within 10s (last saw $seen)"
  return 1
}

# hold_expect <added> <label>: this many more matching processes are now
# running; settle the xai census on the new total.
hold_expect() {
  EXPECTED_HOLDERS=$((EXPECTED_HOLDERS + $1))
  settle_census "$EXPECTED_HOLDERS" "$2"
}

# Start a holder whose argv is `bash -c <body> -- <argv>` and which never
# forks. Sets FLAT_HOLDER.
start_flat_holder() {
  bash -c "$HOLD_BODY" -- "$1" &
  FLAT_HOLDER=$!
  remember_pid "$FLAT_HOLDER"
}

assert_rc() {
  local expected="$1" actual="$2" message="$3"
  if [ "$actual" -eq "$expected" ]; then
    pass "$message"
  else
    fail "$message (expected exit $expected, got $actual; output: ${GATE_OUT:-})"
  fi
}

assert_contains() {
  local text="$1" needle="$2" message="$3"
  case "$text" in
    *"$needle"*) pass "$message" ;;
    *) fail "$message (missing [$needle] in [$text])" ;;
  esac
}

pid_list_from() {
  printf '%s\n' "$1" | sed -E -n 's/.*running pids: ([0-9 ]*).*/\1/p'
}

list_has_pid() {
  case " $1 " in
    *" $2 "*) return 0 ;;
    *) return 1 ;;
  esac
}

run_gate() {
  GATE_RC=0
  GATE_OUT=$("$GATE" xai --cap "$1" --log "$TMP/gate-$RANDOM.log" -- true 2>&1) || GATE_RC=$?
}

# Launch a real wrapper process: argv is `codex sandbox -C <dir containing the
# namespace> -- omp -p --model xai-oauth/<tag>`, with argv0 either bare `codex`
# (kind bare, found through PATH) or an absolute path ending in /codex (kind
# path). $3 names the fake codex directory whose sandbox script runs; $4 is the number of
# intermediates for the chain body. Sets TREE_WRAPPER.
launch_wrapper() {
  local tag="$1" kind="$2" body="$3" intermediates="${4:-0}"
  (
    local FAKE_DIR="$TMP/fake-$body"
    export LOOP_HELPER INTERMEDIATE_HELPER CHAIN_HELPER
    export FAKE_CHILD_ARGV="${NS}-${tag} omp -p --model xai-oauth/${tag}"
    export FAKE_CHILD_FILE="$TMP/$tag-child.pid" FAKE_ARGV_FILE="$TMP/$tag-child.argv"
    export FAKE_INTERMEDIATE_FILE="$TMP/$tag-intermediate.pid" FAKE_REAPED_FILE="$TMP/$tag-child-reaped"
    export FAKE_INTERMEDIATES="$intermediates"
    printf '%s\n' "$FAKE_CHILD_ARGV" > "$FAKE_ARGV_FILE"
    cd "$FAKE_DIR" || exit 1
    case "$kind" in
      bare)
        PATH="$FAKE_DIR:$PATH"
        exec codex sandbox -C "$TMP/${NS}-${tag}" -- omp -p --model "xai-oauth/${tag}"
        ;;
      path)
        exec "$FAKE_DIR/codex" sandbox -C "$TMP/${NS}-${tag}" -- omp -p --model "xai-oauth/${tag}"
        ;;
      nosep)
        PATH="$FAKE_DIR:$PATH"
        exec codex sandbox -C "$TMP/${NS}-${tag}" omp -p --model "xai-oauth/${tag}"
        ;;
      other)
        exec "$FAKE_DIR/notcodex" sandbox -C "$TMP/${NS}-${tag}" -- omp -p --model "xai-oauth/${tag}"
        ;;
      flagless-path)
        exec "$FAKE_DIR/codex" sandbox -- omp -p --model "xai-oauth/${tag}"
        ;;
      flagless-joined)
        PATH="$FAKE_DIR:$PATH"
        exec codex sandbox "${NS}-${tag}-x--" omp -p --model "xai-oauth/${tag}"
        ;;
    esac
  ) &
  TREE_WRAPPER=$!
  remember_pid "$TREE_WRAPPER"
}

start_tree() {
  local tag="$1" child_file="$TMP/$1-child.pid"

  launch_wrapper "$tag" "${2:-bare}" "${3:-direct}"
  if ! wait_for_file "$child_file"; then
    fail "$tag child pid was not published"
    TREE_CHILD=""
    return
  fi
  TREE_CHILD=$(cat "$child_file")
  remember_pid "$TREE_CHILD"
  wait_for_pid "$TREE_WRAPPER" || fail "$tag wrapper $TREE_WRAPPER did not stay alive"
  wait_for_pid "$TREE_CHILD" || fail "$tag child $TREE_CHILD did not stay alive"
  hold_expect 2 "$tag wrapper and child"
}

start_three_level_tree() {
  local tag="$1"
  local child_argv_file="$TMP/$1-child.argv"
  local intermediate_file="$TMP/$1-intermediate.pid"
  local child_file="$TMP/$1-child.pid"

  launch_wrapper "$tag" bare intermediate
  if ! wait_for_file "$intermediate_file" || ! wait_for_file "$child_file"; then
    fail "$tag three-level pid files were not published"
    TREE_INTERMEDIATE=""
    TREE_CHILD=""
    return
  fi
  TREE_INTERMEDIATE=$(cat "$intermediate_file")
  TREE_CHILD=$(cat "$child_file")
  remember_pid "$TREE_INTERMEDIATE"
  remember_pid "$TREE_CHILD"
  wait_for_pid "$TREE_WRAPPER" || fail "$tag wrapper $TREE_WRAPPER did not stay alive"
  wait_for_pid "$TREE_INTERMEDIATE" || fail "$tag intermediate $TREE_INTERMEDIATE did not stay alive"
  wait_for_pid "$TREE_CHILD" || fail "$tag child $TREE_CHILD did not stay alive"
  hold_expect 2 "$tag wrapper and leaf"
}

start_tree_with_exited_child() {
  local tag="$1" child_file="$TMP/$1-child.pid" reaped_file="$TMP/$1-child-reaped"

  launch_wrapper "$tag" bare exited
  if ! wait_for_file "$child_file"; then
    fail "$tag child pid was not published"
    TREE_CHILD=""
    return
  fi
  TREE_CHILD=$(cat "$child_file")
  remember_pid "$TREE_CHILD"
  if ! wait_for_file "$reaped_file"; then
    fail "$tag child was not reaped"
  fi
  wait_for_pid "$TREE_WRAPPER" || fail "$tag wrapper $TREE_WRAPPER did not stay alive"
  hold_expect 1 "$tag wrapper"
}

test_one_tree() {
  local list
  start_tree one
  run_gate 2
  assert_rc 0 "$GATE_RC" "one wrapper tree is admitted below cap 2"

  run_gate 1
  assert_rc 75 "$GATE_RC" "one wrapper tree is refused at cap 1"
  assert_contains "$GATE_OUT" "cap 1 reached" "cap-1 refusal names the reached cap"
  list=$(pid_list_from "$GATE_OUT")
  if [ "$list" = "$TREE_CHILD" ]; then
    pass "one wrapper tree at cap 1 lists exactly the child pid $TREE_CHILD"
  else
    fail "one wrapper tree at cap 1 must list only child $TREE_CHILD, not wrapper $TREE_WRAPPER (list=[$list])"
  fi
}

test_two_trees() {
  start_tree two-a
  local wrapper_a="$TREE_WRAPPER" child_a="$TREE_CHILD"
  start_tree two-b
  local wrapper_b="$TREE_WRAPPER" child_b="$TREE_CHILD"

  run_gate 2
  assert_rc 75 "$GATE_RC" "two wrapper trees refuse a third spawn at cap 2"
  run_gate 3
  assert_rc 0 "$GATE_RC" "two wrapper trees admit a third spawn at cap 3"
  wait_for_pid "$wrapper_a" || fail "first wrapper died during two-tree census"
  wait_for_pid "$child_a" || fail "first child died during two-tree census"
  wait_for_pid "$wrapper_b" || fail "second wrapper died during two-tree census"
  wait_for_pid "$child_b" || fail "second child died during two-tree census"
}

test_three_level() {
  local list
  start_three_level_tree three-level
  run_gate 2
  assert_rc 0 "$GATE_RC" "wrapper and OMP grandchild count once across a non-matching intermediate"
  run_gate 1
  assert_rc 75 "$GATE_RC" "three-level wrapper tree is refused at cap 1"
  list=$(pid_list_from "$GATE_OUT")
  if [ "$list" = "$TREE_CHILD" ]; then
    pass "three-level tree keeps only its OMP leaf $TREE_CHILD"
  else
    fail "three-level tree must list only leaf $TREE_CHILD, not wrapper $TREE_WRAPPER or intermediate $TREE_INTERMEDIATE (list=[$list])"
  fi
}

test_exited_child() {
  local list
  start_tree_with_exited_child exited
  run_gate 1
  assert_rc 75 "$GATE_RC" "wrapper remains one holder after its matching child exits"
  list=$(pid_list_from "$GATE_OUT")
  if [ "$list" = "$TREE_WRAPPER" ]; then
    pass "wrapper with an exited child lists the wrapper pid $TREE_WRAPPER"
  else
    fail "wrapper with exited child must list wrapper $TREE_WRAPPER once (list=[$list], child was $TREE_CHILD)"
  fi
}

test_siblings() {
  local sibling_a sibling_b list
  start_flat_holder "${NS}-sibling-a omp -p --model xai-oauth/sibling-a"
  sibling_a="$FLAT_HOLDER"
  start_flat_holder "${NS}-sibling-b omp -p --model xai-oauth/sibling-b"
  sibling_b="$FLAT_HOLDER"
  wait_for_pid "$sibling_a" || fail "first sibling did not start"
  wait_for_pid "$sibling_b" || fail "second sibling did not start"
  hold_expect 2 "two siblings"

  run_gate 2
  assert_rc 75 "$GATE_RC" "two matching siblings remain two holders at cap 2"
  list=$(pid_list_from "$GATE_OUT")
  if list_has_pid "$list" "$sibling_a" && list_has_pid "$list" "$sibling_b"; then
    pass "sibling refusal lists both unrelated pids $sibling_a and $sibling_b"
  else
    fail "sibling refusal must list both unrelated pids $sibling_a and $sibling_b (list=[$list])"
  fi
  run_gate 3
  assert_rc 0 "$GATE_RC" "two matching siblings are admitted below cap 3"
}

test_pgrep_failure() {
  local mock_bin="$TMP/pgrep-failure-bin"
  mkdir -p "$mock_bin"
  write_process_mock_header "$mock_bin/pgrep"
  cat >> "$mock_bin/pgrep" <<'MOCK'
exit 2
MOCK
  chmod +x "$mock_bin/pgrep"

  GATE_RC=0
  GATE_OUT=$(PATH="$mock_bin:$PATH" "$GATE" xai --cap 1 --log "$TMP/pgrep-failure.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 1 "$GATE_RC" "pgrep enumeration failure exits 1"
  assert_contains "$GATE_OUT" "failed to enumerate processes" "pgrep enumeration failure retains the fail-closed message"
}

test_ps_failure() {
  local mock_bin="$TMP/ps-failure-bin" list
  start_tree ps-failure
  mkdir -p "$mock_bin"
  write_process_mock_header "$mock_bin/ps"
  cat >> "$mock_bin/ps" <<MOCK
case " \$* " in
  *" -o ppid= "*) exit 1 ;;
esac
exec "$REAL_PS" "\$@"
MOCK
  chmod +x "$mock_bin/ps"

  GATE_RC=0
  GATE_OUT=$(PATH="$mock_bin:$PATH" "$GATE" xai --cap 2 --log "$TMP/ps-failure-cap2.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 75 "$GATE_RC" "failed ppid reads over-count a wrapper tree as two holders"
  list=$(pid_list_from "$GATE_OUT")
  if list_has_pid "$list" "$TREE_WRAPPER" && list_has_pid "$list" "$TREE_CHILD"; then
    pass "failed ppid reads retain both wrapper $TREE_WRAPPER and child $TREE_CHILD"
  else
    fail "failed ppid reads must retain wrapper $TREE_WRAPPER and child $TREE_CHILD (list=[$list])"
  fi

  GATE_RC=0
  GATE_OUT=$(PATH="$mock_bin:$PATH" "$GATE" xai --cap 3 --log "$TMP/ps-failure-cap3.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 0 "$GATE_RC" "failed ppid reads do not invent more than the two observed processes"
}

# Start parent -> child where the parent's argv is parent_argv (a bash -c
# whose arguments carry it) and the child is a matching omp holder.
start_parent_child() {
  local tag="$1" parent_argv="$2" child_file="$TMP/$1-child.pid"
  local child_argv="${NS}-${tag} omp -p --model xai-oauth/${tag}"

  bash -c '
    "$2" "$3" &
    child=$!
    printf "%s\n" "$child" > "$4"
    wait "$child"
  ' -- "$parent_argv" "$LOOP_HELPER" "$child_argv" "$child_file" &
  TREE_WRAPPER=$!
  remember_pid "$TREE_WRAPPER"
  if ! wait_for_file "$child_file"; then
    fail "$tag child pid was not published"
    TREE_CHILD=""
    return
  fi
  TREE_CHILD=$(cat "$child_file")
  remember_pid "$TREE_CHILD"
  wait_for_pid "$TREE_WRAPPER" || fail "$tag parent $TREE_WRAPPER did not stay alive"
  wait_for_pid "$TREE_CHILD" || fail "$tag child $TREE_CHILD did not stay alive"
  hold_expect 2 "$tag parent and child"
}

# Start a sandbox wrapper, then $2 non-matching intermediates, then an omp leaf.
# The wrapper is therefore the ($2 + 1)th ancestor of the leaf.
start_chain_tree() {
  local tag="$1" intermediates="$2"
  local argv_file="$TMP/$1-child.argv" child_file="$TMP/$1-child.pid"

  launch_wrapper "$tag" bare chain "$intermediates"
  if ! wait_for_file "$child_file"; then
    fail "$tag chain child pid was not published"
    TREE_CHILD=""
    return
  fi
  TREE_CHILD=$(cat "$child_file")
  remember_pid "$TREE_CHILD"
  wait_for_pid "$TREE_WRAPPER" || fail "$tag wrapper $TREE_WRAPPER did not stay alive"
  wait_for_pid "$TREE_CHILD" || fail "$tag child $TREE_CHILD did not stay alive"
  hold_expect 2 "$tag wrapper and leaf"
}

test_nested_omp() {
  local list
  start_parent_child nested "${NS}-nested omp -p --model xai-oauth/nested-parent"
  run_gate 2
  assert_rc 75 "$GATE_RC" "nested bare omp parent and omp child are two holders at cap 2"
  list=$(pid_list_from "$GATE_OUT")
  if list_has_pid "$list" "$TREE_WRAPPER" && list_has_pid "$list" "$TREE_CHILD"; then
    pass "nested omp refusal lists both parent $TREE_WRAPPER and child $TREE_CHILD"
  else
    fail "nested omp refusal must list parent $TREE_WRAPPER and child $TREE_CHILD (list=[$list])"
  fi
  run_gate 3
  assert_rc 0 "$GATE_RC" "nested bare omp pair is admitted below cap 3"
}

test_wrapper_shape() {
  start_parent_child shape-nosep "${NS}-shape-nosep codex sandbox -C x omp -p --model xai-oauth/shape-nosep-parent"
  run_gate 2
  assert_rc 75 "$GATE_RC" "codex sandbox without the -- omp separator does not collapse"
  stop_holders
  start_parent_child shape-tool "${NS}-shape-tool launcher --exec omp -p --model xai-oauth/shape-tool-parent"
  run_gate 2
  assert_rc 75 "$GATE_RC" "a non-sandbox parent whose argv contains omp does not collapse"
  stop_holders
  start_tree shape-real bare
  run_gate 2
  assert_rc 0 "$GATE_RC" "the exact sandbox wrapper shape still collapses into its child"
  stop_holders
  # Production shapes: argv0 is bare codex (roll-queue, lane-launch) or an
  # absolute path ending in /codex. Each wrapper plus its omp child is one holder.
  start_tree shape-bare bare
  run_gate 1
  assert_rc 75 "$GATE_RC" "a bare codex wrapper and its omp child are one holder at cap 1"
  if [ "$(pid_list_from "$GATE_OUT")" = "$TREE_CHILD" ]; then
    pass "bare codex wrapper collapses to its child $TREE_CHILD"
  else
    fail "bare codex wrapper must collapse to child $TREE_CHILD (output: $GATE_OUT)"
  fi
  run_gate 2
  assert_rc 0 "$GATE_RC" "a bare codex wrapper tree is admitted below cap 2"
  stop_holders
  start_tree shape-path path
  run_gate 1
  assert_rc 75 "$GATE_RC" "an absolute-path codex wrapper and its omp child are one holder at cap 1"
  if [ "$(pid_list_from "$GATE_OUT")" = "$TREE_CHILD" ]; then
    pass "absolute-path codex wrapper collapses to its child $TREE_CHILD"
  else
    fail "absolute-path codex wrapper must collapse to child $TREE_CHILD (output: $GATE_OUT)"
  fi
  run_gate 2
  assert_rc 0 "$GATE_RC" "an absolute-path codex wrapper tree is admitted below cap 2"
  stop_holders
  # argv0 codex and argv1 sandbox, but no -- omp separator: not a wrapper.
  start_tree shape-real-nosep nosep
  run_gate 2
  assert_rc 75 "$GATE_RC" "a real codex sandbox process without the -- omp separator does not collapse"
  stop_holders
  # argv0 other than codex (same argv1/argv shape) is not a wrapper.
  start_tree shape-other other
  run_gate 2
  assert_rc 75 "$GATE_RC" "a sandbox-shaped parent whose argv0 is not codex does not collapse"
  stop_holders
  # Text that merely contains a wrapper command line never makes a parent a wrapper.
  start_parent_child shape-prompt "${NS}-shape-prompt omp -p --model xai-oauth/shape-prompt-parent codex sandbox x -- omp -p y"
  run_gate 2
  assert_rc 75 "$GATE_RC" "an omp -p parent whose prompt contains a wrapper command line does not collapse"
  stop_holders
  start_parent_child shape-bashc "${NS}-shape-bashc /bin/echo codex sandbox x -- omp -p y; omp -p --model xai-oauth/shape-bashc-parent"
  run_gate 2
  assert_rc 75 "$GATE_RC" "a bash -c parent with wrapper text inside its body does not collapse"
}

test_ps_argv_failure() {
  local mock_bin="$TMP/ps-argv-bin"
  start_tree ps-argv
  mkdir -p "$mock_bin"
  write_process_mock_header "$mock_bin/ps"
  cat >> "$mock_bin/ps" <<MOCK
case " \$* " in
  *" -p $TREE_CHILD -o command= "*) exit 1 ;;
esac
exec "$REAL_PS" "\$@"
MOCK
  chmod +x "$mock_bin/ps"
  GATE_RC=0
  GATE_OUT=$(PATH="$mock_bin:$PATH" "$GATE" xai --cap 5 --log "$TMP/ps-argv-one.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 1 "$GATE_RC" "ps failing to read a live matched pid's argv refuses"
  assert_contains "$GATE_OUT" "failed to enumerate processes" "ps argv failure uses the enumeration-failure message"

  write_process_mock_header "$mock_bin/ps"
  cat >> "$mock_bin/ps" <<MOCK
exit 1
MOCK
  GATE_RC=0
  GATE_OUT=$(PATH="$mock_bin:$PATH" "$GATE" xai --cap 5 --log "$TMP/ps-argv-all.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 1 "$GATE_RC" "ps denied entirely with a tree running refuses instead of counting zero"
}

test_vanished_pid() {
  local mock_bin="$TMP/vanished-bin" dead
  start_tree vanished
  true &
  dead=$!
  wait "$dead" 2>/dev/null || true
  mkdir -p "$mock_bin"
  write_process_mock_header "$mock_bin/pgrep"
  cat >> "$mock_bin/pgrep" <<MOCK
"$REAL_PGREP" "\$@"
rc=\$?
echo $dead
exit \$rc
MOCK
  chmod +x "$mock_bin/pgrep"
  GATE_RC=0
  GATE_OUT=$(PATH="$mock_bin:$PATH" "$GATE" xai --cap 1 --log "$TMP/vanished-1.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 75 "$GATE_RC" "a vanished pid is skipped and the live tree still holds cap 1"
  if [ "$(pid_list_from "$GATE_OUT")" = "$TREE_CHILD" ]; then
    pass "vanished pid $dead is absent from the holder list"
  else
    fail "vanished pid $dead must be skipped (output: $GATE_OUT)"
  fi
  GATE_RC=0
  GATE_OUT=$(PATH="$mock_bin:$PATH" "$GATE" xai --cap 2 --log "$TMP/vanished-2.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 0 "$GATE_RC" "a vanished pid is not counted as a holder"
}

# Invalid resolution is a failure, not a skip. Exercise the same validator
# used before any mock can be installed, including a symlink into a mock dir.
test_mock_binary_refusal() {
  # Keep outside-root fixtures under TMP so the usual cleanup owns them too.
  local MOCK_ROOT="$MOCK_ROOT/resolution-mocks"
  local mock_bin="$MOCK_ROOT/bin" candidate out rc resolved
  mkdir -p "$mock_bin"
  write_process_mock_header "$mock_bin/pgrep"
  printf 'exit 97\n' >> "$mock_bin/pgrep"
  chmod +x "$mock_bin/pgrep"
  ln -s "$mock_bin/pgrep" "$MOCK_ROOT/pgrep-alias"
  ln -s "$mock_bin/pgrep" "$TMP/outside-pgrep-alias"
  for candidate in "" pgrep; do
    rc=0
    out=$(require_real_process_binary pgrep "$candidate" 2>&1) || rc=$?
    assert_rc 2 "$rc" "real binary refuses non-absolute path [$candidate]"
    assert_contains "$out" "mock-real-binary-invalid:" "non-absolute refusal is named"
  done
  for candidate in "$mock_bin/pgrep" "$MOCK_ROOT/pgrep-alias" "$TMP/outside-pgrep-alias"; do
    rc=0
    out=$(require_real_process_binary pgrep "$candidate" 2>&1) || rc=$?
    assert_rc 2 "$rc" "real binary refuses mock path [$candidate]"
    assert_contains "$out" "mock-real-binary-is-mock:" "mock path refusal is named"
  done
  rc=0
  out=$(require_real_process_binary pgrep /dev/null 2>&1) || rc=$?
  assert_rc 2 "$rc" "real binary refuses a non-executable outside the mock tree"
  assert_contains "$out" "mock-real-binary-unavailable:" "unavailable executable refusal is named"
  printf 'exit 97\n' > "$TMP/non-executable-pgrep"
  chmod 600 "$TMP/non-executable-pgrep"
  rc=0
  out=$(require_real_process_binary pgrep "$TMP/non-executable-pgrep" 2>&1) || rc=$?
  assert_rc 2 "$rc" "real binary refuses a non-executable regular file outside the mock tree"
  assert_contains "$out" "mock-real-binary-unavailable:" "non-executable regular file refusal is named"
  rc=0
  out=$(resolve_real_process_binary "missing-pool-tree-tool-$$" 2>&1) || rc=$?
  assert_rc 2 "$rc" "unresolvable real binary fails immediately"
  assert_contains "$out" "mock-real-binary-invalid:" "empty resolution refusal is named"
  resolved=$(PATH="$mock_bin:$PATH" resolve_real_process_binary pgrep)
  if [ "$resolved" = "$REAL_PGREP" ]; then
    pass "real pgrep resolution ignores a mock first on PATH"
  else
    fail "real pgrep resolution must ignore a mock first on PATH (got [$resolved])"
  fi
}

test_mock_recursion() {
  local name mock_bin out rc started
  for name in pgrep ps; do
    mock_bin="$TMP/recursive-$name-bin"
    mkdir -p "$mock_bin"
    write_process_mock_header "$mock_bin/$name"
    # Deliberately delegate through PATH, reproducing the bad lookup shape.
    # This independent fixture fuse bounds the guard-removal mutation to one
    # re-entry; it is not the guard under test and returns a distinct status.
    cat >> "$mock_bin/$name" <<'MOCK'
if [ "${POOL_TREE_REENTRY_FUSE-}" = 1 ]; then
  printf 'unguarded mock re-entry reached\n' >&2
  exit 97
fi
export POOL_TREE_REENTRY_FUSE=1
"${0##*/}" "$@"
MOCK
    chmod +x "$mock_bin/$name"
    rc=0
    started=$SECONDS
    out=$(PATH="$mock_bin:$PATH" "$mock_bin/$name" 2>&1) || rc=$?
    assert_rc 2 "$rc" "$name self-resolving PATH stops at the recursion guard"
    assert_contains "$out" "mock-recursion: $name" "$name nested call reports the recursion refusal"
    if [ "$((SECONDS - started))" -lt 5 ]; then
      pass "$name recursive mock fails within five seconds"
    else
      fail "$name recursive mock took five seconds or longer"
    fi
    # This body succeeds if reached: no nested invocation can mask a guard
    # that incorrectly treats an inherited empty marker as unset.
    write_process_mock_header "$mock_bin/$name"
    cat >> "$mock_bin/$name" <<'MOCK'
printf 'empty-marker body reached\n'
exit 0
MOCK
    rc=0
    out=$(POOL_TREE_PROCESS_MOCK_ACTIVE= PATH="$mock_bin:$PATH" "$mock_bin/$name" 2>&1) || rc=$?
    assert_rc 2 "$rc" "$name empty inherited marker also refuses immediately"
    assert_contains "$out" "mock-recursion: $name" "$name inherited marker refusal is named"
    case "$out" in
      *"empty-marker body reached"*) fail "$name empty inherited marker must not reach the body" ;;
      *) pass "$name empty inherited marker never reaches the body" ;;
    esac
  done
}

test_chain_ok() {
  local mock_bin="$TMP/chain-ok-bin" list
  start_tree chain-ok
  mkdir -p "$mock_bin"
  # The wrapper's own ppid read fails, so the walk from the child breaks after
  # it already saw the wrapper as an ancestor: that drop must not be committed.
  write_process_mock_header "$mock_bin/ps"
  cat >> "$mock_bin/ps" <<MOCK
case " \$* " in
  *" -p $TREE_WRAPPER -o ppid= "*) exit 1 ;;
esac
exec "$REAL_PS" "\$@"
MOCK
  chmod +x "$mock_bin/ps"
  GATE_RC=0
  GATE_OUT=$(PATH="$mock_bin:$PATH" "$GATE" xai --cap 2 --log "$TMP/chain-ok.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 75 "$GATE_RC" "a chain walk that fails mid-way commits no drops (over-counts)"
  list=$(pid_list_from "$GATE_OUT")
  if list_has_pid "$list" "$TREE_WRAPPER" && list_has_pid "$list" "$TREE_CHILD"; then
    pass "failed chain walk keeps wrapper $TREE_WRAPPER and child $TREE_CHILD"
  else
    fail "failed chain walk must keep wrapper $TREE_WRAPPER and child $TREE_CHILD (list=[$list])"
  fi
}

test_depth_bound() {
  local list
  # A walk that ends at the 16-step bound, and not at a parent PID of 1 or less,
  # is incomplete and commits no drops (60996). The leaf's ancestry here runs well
  # past 16 parents, so a wrapper inside the first 16 stays a holder too.
  # chain(14) is 15 intermediates: the wrapper is the 16th ancestor of the leaf.
  start_chain_tree depth-in 14
  run_gate 2
  assert_rc 75 "$GATE_RC" "a wrapper 16 hops above its omp child stays a holder: the walk never reached the top"
  stop_holders
  # chain(15) is 16 intermediates: the wrapper is the 17th ancestor, beyond the bound.
  start_chain_tree depth-out 15
  run_gate 2
  assert_rc 75 "$GATE_RC" "a wrapper 17 hops above its omp child is beyond the bound and over-counts"
  list=$(pid_list_from "$GATE_OUT")
  if list_has_pid "$list" "$TREE_WRAPPER" && list_has_pid "$list" "$TREE_CHILD"; then
    pass "beyond-bound refusal lists wrapper $TREE_WRAPPER and child $TREE_CHILD"
  else
    fail "beyond-bound refusal must list wrapper $TREE_WRAPPER and child $TREE_CHILD (list=[$list])"
  fi
}

# The named exception: a one-line wrapper with no space-separated token before
# "--" (a bare "sandbox -- omp", or a joined "<token>-- omp") is a wrapper by
# the engine's Q wrapper answer, so it and its matching child are one holder.
# The shell glob this gate used before the engine answered counted two.
test_flagless_wrapper() {
  local kind list argv want
  for kind in flagless-path flagless-joined; do
    start_tree "$kind" "$kind" "${NS}-flagless"
    argv=$(ps -p "$TREE_WRAPPER" -o command= 2>/dev/null || true)
    case "$kind" in
      flagless-path) want="$TMP/fake-${NS}-flagless/codex sandbox -- omp -p --model xai-oauth/$kind" ;;
      flagless-joined) want="codex sandbox ${NS}-$kind-x-- omp -p --model xai-oauth/$kind" ;;
    esac
    if [ "$argv" = "$want" ]; then
      pass "$kind wrapper argv has the flagless shape"
    else
      fail "$kind wrapper argv: wanted [$want], got [$argv]"
    fi
    run_gate 1
    assert_rc 75 "$GATE_RC" "$kind wrapper tree is refused at cap 1"
    list=$(pid_list_from "$GATE_OUT")
    if [ "$list" = "$TREE_CHILD" ]; then
      pass "$kind wrapper and its child count as one holder (lists child $TREE_CHILD only)"
    else
      fail "$kind wrapper tree must list only child $TREE_CHILD, not wrapper $TREE_WRAPPER (list=[$list])"
    fi
    run_gate 2
    assert_rc 0 "$GATE_RC" "$kind wrapper tree is admitted at cap 2"
    stop_holders
  done
}

# A python3 shim first on PATH logs each facade question the gate asks (its
# operation, and its whole argv) and then runs the real interpreter, unless
# PY_SHIM_PATTERN_ANSWER or PY_SHIM_WRAPPER_ANSWER is set: then it prints that
# answer and exits PY_SHIM_RC (default 0).
make_python_shim() {
  local real
  real=$(command -v python3)
  PY_SHIM_BIN="$TMP/python-shim-bin"
  mkdir -p "$PY_SHIM_BIN"
  cat > "$PY_SHIM_BIN/python3" <<SHIM
#!/usr/bin/env bash
case "\${4-}" in
  */lane_engine_identity.py)
    printf '%s\n' "\$5" >> "\${PY_SHIM_LOG:-/dev/null}"
    printf '%s\n' "\$*" >> "\${PY_SHIM_ARGV_LOG:-/dev/null}"
    if [ "\$5" = pattern ] && [ -n "\${PY_SHIM_PATTERN_ANSWER+x}" ]; then
      cat >/dev/null
      printf '%s\n' "\$PY_SHIM_PATTERN_ANSWER"
      exit "\${PY_SHIM_RC:-0}"
    fi
    if [ "\$5" = wrapper ] && [ -n "\${PY_SHIM_WRAPPER_ANSWER+x}" ]; then
      cat >/dev/null
      printf '%s\n' "\$PY_SHIM_WRAPPER_ANSWER"
      exit "\${PY_SHIM_RC:-0}"
    fi
    ;;
esac
exec "$real" "\$@"
SHIM
  chmod +x "$PY_SHIM_BIN/python3"
}

count_lines() {
  local count
  count=$(grep -c -x -- "$1" "$2" 2>/dev/null)
  printf '%s\n' "${count:-0}"
}

# pattern is asked once per run, wrapper once per candidate pid per census,
# and no helper's argv carries a candidate's command line (it would match the
# pool pattern in a concurrent gate's census).
test_engine_calls() {
  local sibling holders pattern_calls wrapper_calls
  make_python_shim
  start_tree calls bare
  start_flat_holder "${NS}-calls-sibling omp -p --model xai-oauth/calls-sibling"
  sibling="$FLAT_HOLDER"
  wait_for_pid "$sibling" || fail "calls sibling did not start"
  hold_expect 1 "calls sibling"
  holders=$(pgrep -f "${NS}.*omp -p .*--model xai-oauth/" | wc -l | tr -d '[:space:]')
  assert_rc 3 "$holders" "the census sees three candidates (wrapper, child, sibling)"

  : > "$TMP/calls.log"
  : > "$TMP/calls-argv.log"
  GATE_RC=0
  GATE_OUT=$(PY_SHIM_LOG="$TMP/calls.log" PY_SHIM_ARGV_LOG="$TMP/calls-argv.log" PATH="$PY_SHIM_BIN:$PATH" \
    "$GATE" xai --cap 9 --log "$TMP/calls-gate.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 0 "$GATE_RC" "three candidates are admitted below cap 9"
  pattern_calls=$(count_lines pattern "$TMP/calls.log")
  wrapper_calls=$(count_lines wrapper "$TMP/calls.log")
  # The pattern is asked for the census and once more just before the spawn.
  assert_rc 2 "$pattern_calls" "an admitted census asks pattern for the census and again before the spawn"
  assert_rc 3 "$wrapper_calls" "one census asks wrapper once per candidate pid"

  : > "$TMP/calls.log"
  GATE_RC=0
  GATE_OUT=$(POOL_GATE_WAIT_INTERVAL=1 PY_SHIM_LOG="$TMP/calls.log" PY_SHIM_ARGV_LOG="$TMP/calls-argv.log" \
    PATH="$PY_SHIM_BIN:$PATH" "$GATE" xai --cap 1 --wait --wait-max 2 --log "$TMP/calls-wait.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 75 "$GATE_RC" "a waiting run gives up at cap 1"
  pattern_calls=$(count_lines pattern "$TMP/calls.log")
  wrapper_calls=$(count_lines wrapper "$TMP/calls.log")
  # One pattern answer starts the run and one more is asked before every later census.
  if [ "$wrapper_calls" -ge 6 ] && [ $((wrapper_calls % 3)) -eq 0 ]; then
    assert_rc $((wrapper_calls / 3)) "$pattern_calls" "a waiting run asks pattern once per census"
  else
    fail "a waiting run must ask pattern once per census (pattern $pattern_calls, wrapper $wrapper_calls)"
  fi
  if [ "$wrapper_calls" -ge 6 ] && [ $((wrapper_calls % 3)) -eq 0 ]; then
    pass "a waiting run asks wrapper once per candidate pid per census ($wrapper_calls calls)"
  else
    fail "a waiting run must ask wrapper three times per census over at least two censuses (got $wrapper_calls)"
  fi
  if grep -q -- "$NS" "$TMP/calls-argv.log"; then
    fail "an engine helper's argv carried a candidate command line: $(cat "$TMP/calls-argv.log")"
  else
    pass "no engine helper's argv carries a candidate command line"
  fi
}

start_cost_holders() {
  local i="$1"
  while [ "$i" -le "$2" ]; do
    start_flat_holder "${NS}-cost-$i omp -p --model xai-oauth/cost-$i"
    wait_for_pid "$FLAT_HOLDER" || fail "cost holder $i did not start"
    i=$((i + 1))
  done
  hold_expect $(($2 - $1 + 1)) "cost holders up to $2"
}

# Best of three wall-clock runs of one admitted xai census, in milliseconds,
# with the real engine (no shim on PATH).
census_ms() {
  local best="" ms
  for _ in 1 2 3; do
    ms=$(python3 -c '
import subprocess, sys, time
start = time.monotonic()
subprocess.run(sys.argv[1:], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print(int((time.monotonic() - start) * 1000))
' "$GATE" xai --cap 99 --log "$TMP/cost-time.log" -- true)
    if [ -z "$best" ] || [ "$ms" -lt "$best" ]; then
      best="$ms"
    fi
  done
  printf '%s\n' "$best"
}

# One engine call per matching process. A census asks the facade once for the
# run's pattern and then exactly once per matching process, counting every
# operation, so a regression to several calls per process turns this red. The
# section also prints the census cost per matching process measured with the
# real engine; that figure is reported, never asserted.
test_engine_cost() {
  local n started=0 holders calls base_ms many_ms
  make_python_shim
  base_ms=$(census_ms)
  for n in 0 1 8; do
    start_cost_holders $((started + 1)) "$n"
    started="$n"
    holders=$(pgrep -f "${NS}.*omp -p .*--model xai-oauth/" | wc -l | tr -d '[:space:]')
    [ "$holders" -eq "$n" ] || fail "the cost census wanted $n matching processes, found $holders"
    : > "$TMP/cost.log"
    GATE_RC=0
    GATE_OUT=$(PY_SHIM_LOG="$TMP/cost.log" PATH="$PY_SHIM_BIN:$PATH" \
      "$GATE" xai --cap 99 --log "$TMP/cost-gate.log" -- true 2>&1) || GATE_RC=$?
    assert_rc 0 "$GATE_RC" "a census with $n matching processes is admitted below cap 99"
    calls=$(wc -l < "$TMP/cost.log" | tr -d '[:space:]')
    if [ "$calls" -eq $((n + 2)) ]; then
      pass "a census with $n matching processes asks the engine $calls times (pattern, once per process, pattern before the spawn)"
    else
      fail "a census with $n matching processes must ask the engine $((n + 2)) times (pattern, once per process, pattern before the spawn), got $calls: $(tr '\n' ' ' < "$TMP/cost.log")"
    fi
  done
  many_ms=$(census_ms)
  printf 'MEASURE: census wall time, best of 3 with the real engine: %s ms with 0 matching processes, %s ms with 8; cost per matching process %s ms\n' \
    "$base_ms" "$many_ms" "$(( (many_ms - base_ms) / 8 ))"
}

# Engine answers outside the stated grammar refuse by name. The claude pool
# asks the engine nothing: its holders are never collapsed.
test_engine_answers() {
  local answer claude_holder list
  make_python_shim
  for answer in \
    '{"pool":"xai","pattern":"omp -p x"} ' \
    ' {"pool":"xai","pattern":"omp -p x"}' \
    '{"pool":"xai", "pattern":"omp -p x"}' \
    '{"pattern":"omp -p x","pool":"xai"}' \
    '{"POOL":"xai","pattern":"omp -p x"}' \
    '{"pool":"grok","pattern":"omp -p x"}' \
    '{"pool":"xai","pattern":""}' \
    '{"pool":"xai","pattern":"omp\"x"}' \
    '{"pool":"xai","pattern":"omp\\x"}' \
    '{"pool":"xai"}' \
    "$(printf '{"pool":"xai","pattern":"omp -p x"}\n{"pool":"xai","pattern":"omp -p x"}')"; do
    GATE_RC=0
    GATE_OUT=$(PY_SHIM_PATTERN_ANSWER="$answer" PATH="$PY_SHIM_BIN:$PATH" \
      "$GATE" xai --cap 9 --log "$TMP/answer-pattern.log" -- true 2>&1) || GATE_RC=$?
    assert_rc 2 "$GATE_RC" "pattern answer [$answer] refuses with exit 2"
    assert_contains "$GATE_OUT" "engine pattern answer invalid" "pattern answer [$answer] is named invalid"
  done
  GATE_RC=0
  GATE_OUT=$(PY_SHIM_PATTERN_ANSWER='{"pool":"xai","pattern":"omp -p .*--model xai-oauth/"}' PATH="$PY_SHIM_BIN:$PATH" \
    "$GATE" --print-pattern xai 2>&1) || GATE_RC=$?
  assert_rc 0 "$GATE_RC" "the exact pattern grammar is accepted"
  if [ "$GATE_OUT" = "omp -p .*--model xai-oauth/" ]; then
    pass "the accepted pattern answer prints its pattern text"
  else
    fail "the accepted pattern answer must print its pattern text (got [$GATE_OUT])"
  fi
  GATE_RC=0
  GATE_OUT=$(PY_SHIM_PATTERN_ANSWER='lane_engine: lane_engine_operation_failed: boom' PY_SHIM_RC=1 PATH="$PY_SHIM_BIN:$PATH" \
    "$GATE" xai --cap 9 --log "$TMP/answer-pattern-refused.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 2 "$GATE_RC" "a pattern refusal with facade exit 1 still exits 2"
  assert_contains "$GATE_OUT" "lane_engine: lane_engine_operation_failed: boom" "a pattern refusal keeps the facade's line"

  start_tree answers bare
  for answer in \
    '{"is_wrapper": true}' \
    '{"is_wrapper":True}' \
    '{"is_wrapper":"true"}' \
    '{"is_wrapper":true} ' \
    '{"is_wrapper":1}' \
    '' \
    "$(printf '{"is_wrapper":true}\n{"is_wrapper":true}')"; do
    GATE_RC=0
    GATE_OUT=$(PY_SHIM_WRAPPER_ANSWER="$answer" PATH="$PY_SHIM_BIN:$PATH" \
      "$GATE" xai --cap 9 --log "$TMP/answer-wrapper.log" -- true 2>&1) || GATE_RC=$?
    assert_rc 1 "$GATE_RC" "wrapper answer [$answer] fails closed with exit 1"
    assert_contains "$GATE_OUT" "no wrapper answer for pid" "wrapper answer [$answer] is named"
  done
  GATE_RC=0
  GATE_OUT=$(PY_SHIM_WRAPPER_ANSWER='lane_engine: lane_engine_unconfigured: no second-family engine is configured' PY_SHIM_RC=2 \
    PATH="$PY_SHIM_BIN:$PATH" "$GATE" xai --cap 9 --log "$TMP/answer-wrapper-unconfigured.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 1 "$GATE_RC" "outside the claude pool, lane_engine_unconfigured from wrapper fails closed"
  assert_contains "$GATE_OUT" "no wrapper answer for pid" "outside the claude pool, the unconfigured wrapper refusal is named"
  stop_holders

  start_flat_holder "${NS}-answers-claude claude -p answers"
  claude_holder="$FLAT_HOLDER"
  wait_for_pid "$claude_holder" || fail "claude holder did not start"
  settle_census 1 "claude holder" "${NS}.*claude -p"
  : > "$TMP/answer-claude-calls.log"
  GATE_RC=0
  GATE_OUT=$(PY_SHIM_LOG="$TMP/answer-claude-calls.log" PY_SHIM_WRAPPER_ANSWER='{"is_wrapper":true}' \
    PATH="$PY_SHIM_BIN:$PATH" "$GATE" claude --cap 1 --log "$TMP/answer-claude.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 75 "$GATE_RC" "in the claude pool, a holder is never a wrapper"
  assert_rc 0 "$(wc -l < "$TMP/answer-claude-calls.log" | tr -d '[:space:]')" "the claude pool makes no engine call"
  list=$(pid_list_from "$GATE_OUT")
  if [ "$list" = "$claude_holder" ]; then
    pass "the claude census lists its holder $claude_holder"
  else
    fail "the claude census must list holder $claude_holder (list=[$list])"
  fi
  for answer in \
    'lane_engine: lane_engine_adapter_unverified: no' \
    'lane_engine: lane_engine_unconfigured_x: no' \
    ' lane_engine: lane_engine_unconfigured: no' \
    'lane_engine: LANE_ENGINE_UNCONFIGURED: no' \
    "$(printf 'lane_engine: lane_engine_unconfigured: no\nTraceback')"; do
    GATE_RC=0
    GATE_OUT=$(PY_SHIM_WRAPPER_ANSWER="$answer" PY_SHIM_RC=2 PATH="$PY_SHIM_BIN:$PATH" \
      "$GATE" claude --cap 9 --log "$TMP/answer-claude-other.log" -- true 2>&1) || GATE_RC=$?
    assert_rc 0 "$GATE_RC" "in the claude pool, refusal [$answer] is never asked, so it cannot fail the census"
  done
  GATE_RC=0
  GATE_OUT=$(PY_SHIM_WRAPPER_ANSWER='lane_engine: lane_engine_unconfigured: no' PY_SHIM_RC=0 PATH="$PY_SHIM_BIN:$PATH" \
    "$GATE" claude --cap 9 --log "$TMP/answer-claude-rc0.log" -- true 2>&1) || GATE_RC=$?
  assert_rc 0 "$GATE_RC" "in the claude pool, an unconfigured line is never asked"
}

run_case() {
  local name="$1" function_name="$2"
  if [ "$SELECTED" = "all" ] || [ "$SELECTED" = "$name" ]; then
    "$function_name"
    stop_holders
  fi
}

case "$SELECTED" in
  all|one-tree|two-trees|three-level|exited-child|siblings|pgrep-failure|ps-failure|nested-omp|wrapper-shape|ps-argv-failure|vanished-pid|mock-binary-refusal|mock-recursion|chain-ok|depth-bound|flagless-wrapper|engine-calls|engine-cost|engine-answers) ;;
  *)
    printf 'unknown test section: %s\n' "$SELECTED" >&2
    exit 2
    ;;
esac

run_case one-tree test_one_tree
run_case two-trees test_two_trees
run_case three-level test_three_level
run_case exited-child test_exited_child
run_case siblings test_siblings
run_case pgrep-failure test_pgrep_failure
run_case ps-failure test_ps_failure
run_case nested-omp test_nested_omp
run_case wrapper-shape test_wrapper_shape
run_case ps-argv-failure test_ps_argv_failure
run_case vanished-pid test_vanished_pid
run_case mock-binary-refusal test_mock_binary_refusal
run_case mock-recursion test_mock_recursion
run_case chain-ok test_chain_ok
run_case depth-bound test_depth_bound
run_case flagless-wrapper test_flagless_wrapper
run_case engine-calls test_engine_calls
run_case engine-cost test_engine_cost
run_case engine-answers test_engine_answers

if [ "$FAILURES" -eq 0 ]; then
  echo "ALL TESTS PASSED"
  exit 0
fi
echo "$FAILURES test(s) failed"
exit 1
