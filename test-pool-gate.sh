#!/usr/bin/env bash
# test-pool-gate.sh — exercises scripts/pool-gate.sh spawn, log, cap, and table
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GATE="$HERE/scripts/pool-gate.sh"
# Scratch space goes under TMPDIR when it is set, else /tmp. The engine
# fixture resolves the physical path itself, so a symlinked TMPDIR is fine.
TMP_ROOT="${TMPDIR:-/tmp}"
TMP="$(mktemp -d "${TMP_ROOT%/}/test-pool-gate.XXXXXX")"
SPAWNED=""
HOLDER_PIDS=""
NS="ce1-test-$$-x"
# Namespace every pool-gate invocation so pgrep cannot count host processes
# that match the bare pool pattern (for example a live omp -p on a shared runner).
export POOL_GATE_PGREP_PATTERN_PREFIX="$NS"

kill_run_processes() {
  # Kill any child processes matching this run's namespace tokens
  pkill -f "$NS" 2>/dev/null || true
  pkill -f "google-antigravity/host-decoy-$$-x" 2>/dev/null || true
  pkill -f "google-antigravity/unset-prefix-decoy-$$-x" 2>/dev/null || true
  pkill -f "xai-oauth/decoy-$$-x" 2>/dev/null || true
}

cleanup() {
  for p in $HOLDER_PIDS $SPAWNED; do
    kill "$p" 2>/dev/null || true
    wait "$p" 2>/dev/null || true
  done
  kill_run_processes
  # Remove the scratch dir only if it still exists; never let cleanup change
  # the script's exit status.
  if [ -d "$TMP" ]; then
    rm -r "$TMP" || true
  fi
  return 0
}
trap cleanup EXIT

FAILURES=0
pass() { echo "PASS: $1"; }
fail() { echo "FAIL: $1"; FAILURES=$((FAILURES + 1)); }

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

ENGINE_XDG=$(make_engine_fixture "$TMP" "$HERE") || { echo "FAIL: engine fixture could not be built"; exit 1; }
TMP_PHYSICAL="$(cd "$TMP" && pwd -P)"
HOME="$TMP_PHYSICAL/home"
export XDG_CONFIG_HOME="$ENGINE_XDG"
# No declaration at all, and a declaration that is not JSON.
NO_ENGINE_XDG="$TMP_PHYSICAL/no-engine-xdg"
BAD_ENGINE_XDG="$TMP_PHYSICAL/bad-engine-xdg"
mkdir -p "$HOME" "$NO_ENGINE_XDG" "$BAD_ENGINE_XDG/harness-core"
printf '{\n' > "$BAD_ENGINE_XDG/harness-core/second-family-engine.json"

run_pattern_tests() {
  # 4. Pattern parity: claude stays local, and every second-family pool's
  # pattern is the engine's Q pattern answer, byte-equal to the table this
  # gate carried before it asked the engine.
  local row name want got
  for row in "claude|claude -p" \
    "antigravity|omp -p .*google-antigravity/" \
    "gemini|omp -p .*google-antigravity/" \
    "codex|codex exec" \
    "grok|grok -p" \
    "xai|omp -p .*--model xai-oauth/" \
    "openai-codex|omp -p .*--model openai-codex/"; do
    name=${row%%|*}
    want=${row#*|}
    got=$("$GATE" --print-pattern "$name" 2>&1) || got="exit $?: $got"
    if [ "$got" = "$want" ]; then
      pass "pattern for $name is [$want]"
    else
      fail "pattern for $name: wanted [$want], got [$got]"
    fi
  done

  # 4a. With no engine declared, claude still prints its local pattern and
  # every second-family pool refuses by the engine's name with exit 2.
  got=$(XDG_CONFIG_HOME="$NO_ENGINE_XDG" "$GATE" --print-pattern claude 2>&1) || got="exit $?: $got"
  if [ "$got" = "claude -p" ]; then
    pass "--print-pattern claude needs no engine declaration"
  else
    fail "--print-pattern claude with no engine declared: wanted [claude -p], got [$got]"
  fi
  local rc_ne out_ne
  for name in antigravity gemini codex grok xai openai-codex; do
    rc_ne=0
    out_ne=$(XDG_CONFIG_HOME="$NO_ENGINE_XDG" "$GATE" --print-pattern "$name" 2>&1) || rc_ne=$?
    if [ "$rc_ne" -eq 2 ] && grep -q "^lane_engine: lane_engine_unconfigured: " <<<"$out_ne"; then
      pass "--print-pattern $name with no engine declared refuses lane_engine_unconfigured with exit 2"
    else
      fail "--print-pattern $name with no engine declared: wanted exit 2 naming lane_engine_unconfigured, got $rc_ne: $out_ne"
    fi
  done

  # 4b. openai-codex pattern matching
  local codex_pat
  codex_pat=$("$GATE" --print-pattern openai-codex)
  if [ "$codex_pat" = 'omp -p .*--model openai-codex/' ]; then
    pass "openai-codex pattern is omp -p .*--model openai-codex/"
  else
    fail "openai-codex pattern mismatch: $codex_pat"
  fi

  if python3 -c 'import re, sys; assert re.search(sys.argv[1], sys.argv[2])' "$codex_pat" "omp -p --model openai-codex/x"; then
    pass "openai-codex pattern matches omp -p --model openai-codex/x argv"
  else
    fail "openai-codex pattern failed to match omp -p --model openai-codex/x"
  fi

  if python3 -c 'import re, sys; assert not re.search(sys.argv[1], sys.argv[2])' "$codex_pat" "omp -p --model xai-oauth/grok-4.6"; then
    pass "openai-codex pattern does not match xai argv"
  else
    fail "openai-codex pattern unexpectedly matched xai argv"
  fi

  if python3 -c 'import re, sys; assert not re.search(sys.argv[1], sys.argv[2])' "$codex_pat" "omp -p --model google-antigravity/gemini-3.8-flash"; then
    pass "openai-codex pattern does not match gemini argv"
  else
    fail "openai-codex pattern unexpectedly matched gemini argv"
  fi

  # 4c. --print-pattern validation
  for name in claude antigravity gemini codex grok xai openai-codex; do
    local p_val
    p_val=$("$GATE" --print-pattern "$name")
    if [ -n "$p_val" ]; then
      pass "--print-pattern $name outputs non-empty pattern"
    else
      fail "--print-pattern $name produced empty output"
    fi
  done

  local rc_pp1=0 out_pp1
  out_pp1=$("$GATE" --print-pattern 2>&1) || rc_pp1=$?
  if [ "$rc_pp1" -eq 2 ]; then
    pass "--print-pattern with missing pool exits 2"
  else
    fail "expected exit 2 on missing pool for --print-pattern, got $rc_pp1"
  fi

  local rc_pp2=0 out_pp2
  out_pp2=$("$GATE" --print-pattern unknownpool 2>&1) || rc_pp2=$?
  if [ "$rc_pp2" -eq 2 ]; then
    pass "--print-pattern with unknown pool exits 2"
  else
    fail "expected exit 2 on unknown pool for --print-pattern, got $rc_pp2"
  fi
  if grep -q "^lane_engine: lane_engine_pool_unknown: " <<<"$out_pp2"; then
    pass "--print-pattern with unknown pool keeps the engine's lane_engine_pool_unknown line"
  else
    fail "expected the engine's lane_engine_pool_unknown line for an unknown pool, got: $out_pp2"
  fi
  if grep -q "^error: unknown pool\|^usage:" <<<"$out_pp2"; then
    fail "an unknown pool must print only the engine's line, got: $out_pp2"
  else
    pass "--print-pattern with unknown pool prints only the engine's line, no usage text"
  fi

  local rc_pp3=0 out_pp3
  out_pp3=$(XDG_CONFIG_HOME="$NO_ENGINE_XDG" "$GATE" --print-pattern unknownpool 2>&1) || rc_pp3=$?
  if [ "$rc_pp3" -eq 2 ] && grep -q "^lane_engine: lane_engine_unconfigured: " <<<"$out_pp3"; then
    pass "--print-pattern with unknown pool and no engine declared exits 2 with the engine's line"
  else
    fail "expected exit 2 with the engine's line on unknown pool and no engine declared, got $rc_pp3: $out_pp3"
  fi
  if grep -q "^error: unknown pool\|^usage:" <<<"$out_pp3"; then
    fail "an unknown pool must print only the engine's line, got: $out_pp3"
  else
    pass "--print-pattern with unknown pool and no engine declared prints only the engine's line, no usage text"
  fi

  local rc_nl1=0 stdout_nl1="" stderr_nl1=""
  stdout_nl1=$("$GATE" xai --print-pattern 2>"$TMP/nl1.err") || rc_nl1=$?
  stderr_nl1=$(cat "$TMP/nl1.err")
  if [ "$rc_nl1" -eq 2 ]; then
    pass "xai --print-pattern exits 2"
  else
    fail "expected exit 2 on xai --print-pattern, got $rc_nl1"
  fi
  if grep -q "usage: pool-gate.sh" <<<"$stderr_nl1"; then
    pass "xai --print-pattern emits usage error"
  else
    fail "expected usage error on xai --print-pattern, got: $stderr_nl1"
  fi
  if [ -z "$stdout_nl1" ]; then
    pass "xai --print-pattern prints no pattern"
  else
    fail "expected no pattern on xai --print-pattern, got: $stdout_nl1"
  fi

  local rc_nl2=0 stdout_nl2="" stderr_nl2=""
  stdout_nl2=$("$GATE" xai --cap 1 --print-pattern 2>"$TMP/nl2.err") || rc_nl2=$?
  stderr_nl2=$(cat "$TMP/nl2.err")
  if [ "$rc_nl2" -eq 2 ]; then
    pass "xai --cap 1 --print-pattern exits 2"
  else
    fail "expected exit 2 on xai --cap 1 --print-pattern, got $rc_nl2"
  fi
  if grep -q "usage: pool-gate.sh" <<<"$stderr_nl2"; then
    pass "xai --cap 1 --print-pattern emits usage error"
  else
    fail "expected usage error on xai --cap 1 --print-pattern, got: $stderr_nl2"
  fi
  if [ -z "$stdout_nl2" ]; then
    pass "xai --cap 1 --print-pattern prints no pattern"
  else
    fail "expected no pattern on xai --cap 1 --print-pattern, got: $stdout_nl2"
  fi

  local rc_nl3=0 stdout_nl3="" stderr_nl3=""
  stdout_nl3=$("$GATE" xai --print-pattern -- echo hi 2>"$TMP/nl3.err") || rc_nl3=$?
  stderr_nl3=$(cat "$TMP/nl3.err")
  if [ "$rc_nl3" -eq 2 ]; then
    pass "xai --print-pattern -- echo hi exits 2"
  else
    fail "expected exit 2 on xai --print-pattern -- echo hi, got $rc_nl3"
  fi
  if grep -q "usage: pool-gate.sh" <<<"$stderr_nl3"; then
    pass "xai --print-pattern -- echo hi emits usage error"
  else
    fail "expected usage error on xai --print-pattern -- echo hi, got: $stderr_nl3"
  fi
  if [ -z "$stdout_nl3" ]; then
    pass "xai --print-pattern -- echo hi prints no pattern"
  else
    fail "expected no pattern on xai --print-pattern -- echo hi, got: $stdout_nl3"
  fi
}

if [ "${POOL_GATE_PATTERN_TEST_ONLY:-0}" = "1" ]; then
  run_pattern_tests
  if [ "$FAILURES" -eq 0 ]; then
    echo "ALL TESTS PASSED"
    exit 0
  fi
  echo "$FAILURES test(s) failed"
  exit 1
fi

wait_for_pid() {
  local pid="$1"
  local i
  for i in 1 2 3 4 5 6 7 8 9 10; do
    if kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
    sleep 0.1
  done
  return 1
}

wait_for_file() {
  local path="$1"
  local i
  for i in 1 2 3 4 5 6 7 8 9 10; do
    if [ -f "$path" ]; then
      return 0
    fi
    sleep 0.1
  done
  return 1
}

# --drop-tool-updates: the update-event filter on the --wait path. The gate runs
# under /bin/bash (3.2 on macOS, where `wait` does not collect a process
# substitution) with a pgrep stand-in that reports no holder. The python3
# stand-in changes only the filter call, which it knows by the event name in
# its code.
run_drop_update_tests() {
  local d="$TMP/drop" real_py rc i pool_name pool_re matched ready census_rc census_out census_list gate_pid
  mkdir -p "$d/no-holders" "$d/py-shim"
  printf '#!/usr/bin/env bash\nexit 1\n' > "$d/no-holders/pgrep"
  real_py=$(command -v python3)
  cat > "$d/py-shim/python3" <<SHIM
#!/usr/bin/env bash
case "\$*" in
  *tool_execution_update*)
    if [ -n "\${FILTER_ARGV_RECORD:-}" ]; then printf '%s\n' "\$*" > "\$FILTER_ARGV_RECORD"; fi
    case "\${FILTER_MODE:-}" in
      forward-then-fail) cat; exit 3 ;;
      fail-now) exit 3 ;;
      slow) sleep 2 ;;
    esac
    ;;
esac
exec "$real_py" "\$@"
SHIM
  chmod +x "$d/no-holders/pgrep" "$d/py-shim/python3"

  "$real_py" - "$d" <<'PY'
import pathlib, sys
d = pathlib.Path(sys.argv[1])
update = b'{"type":"tool_execution_update","toolCallId":"t1","partialResult":{"details":{"trace":["x"]}}}\n'
spaced = b' { "toolCallId" : "t1" , "type" : "tool_execution_update" } \r\n'
session = b'{"type":"session","id":"s"}\n'
end = b'{"type":"agent_end","isTerminal":true}\n'
(d / "plain.in").write_bytes(session + update + spaced + end)
(d / "plain.want").write_bytes(session + end)
kept = [
    session,
    b'{"type":"tool_execution_start","toolCallId":"t1"}\n',
    b'{"type":"tool_execution_end","result":"saw tool_execution_update"}\n',
    b'{"type":"message_end","message":{"type":"tool_execution_update"}}\n',
    b'{"type":"tool_execution_update_v2"}\n',
    b'{"type":"Tool_Execution_Update"}\n',
    b'{"type":"tool_execution_update "}\n',
    b'["tool_execution_update"]\n',
    b'"tool_execution_update"\n',
    b'tool_execution_update in plain text\n',
    b'{"type":"tool_execution_update"\n',
    b'{"type":"tool_execution_update"}{"type":"x"}\n',
    b'\xef\xbb\xbf{"type":"tool_execution_update"}\n',
    b'{"type":"tool_execution_update","raw":"\xff"}\n',
    b'{"type":"tool_execution_update","deep":' + b'[' * 1000000 + b']' * 1000000 + b'}\n',
    b'\n',
    end,
]
(d / "mixed.in").write_bytes(b"".join(update + line + spaced for line in kept))
(d / "mixed.want").write_bytes(b"".join(kept))
(d / "tail.in").write_bytes(session + b'{"type":"tool_execution_update","last":true}')
(d / "stderr.in").write_bytes(b'{"type":"tool_execution_update","on":"stderr"}\n')
PY

  # drop_gate <name> <FILTER_MODE> <cmd...>: one filtered --wait run; stdout,
  # stderr and log land in $d/<name>.out, .err and .log.
  drop_gate() {
    local name="$1" mode="$2"
    shift 2
    FILTER_MODE="$mode" PATH="$d/py-shim:$d/no-holders:$PATH" /bin/bash "$GATE" xai --cap 9 \
      --log "$d/$name.log" --wait --drop-tool-updates -- "$@" >"$d/$name.out" 2>"$d/$name.err"
  }

  rc=0
  drop_gate plain "" cat "$d/plain.in" || rc=$?
  if [ "$rc" -eq 0 ] && grep -q '"agent_end"' "$d/plain.out" && grep -q '"agent_end"' "$d/plain.log" &&
    ! grep -q '"partialResult"' "$d/plain.out" && ! grep -q '"partialResult"' "$d/plain.log"; then
    pass "drop: update events are absent from stdout and the log"
  else
    fail "drop: update events are absent from stdout and the log (rc=$rc err=$(cat "$d/plain.err"))"
  fi

  rc=0
  drop_gate mixed "" cat "$d/mixed.in" || rc=$?
  if [ "$rc" -eq 0 ] && cmp -s "$d/mixed.want" "$d/mixed.out" && cmp -s "$d/mixed.want" "$d/mixed.log"; then
    pass "drop: every other line survives byte for byte in stdout and the log"
  else
    fail "drop: every other line survives byte for byte in stdout and the log (rc=$rc, $(cmp "$d/mixed.want" "$d/mixed.out" 2>&1 || true))"
  fi

  rc=0
  drop_gate tail "" cat "$d/tail.in" || rc=$?
  if [ "$rc" -eq 0 ] && cmp -s "$d/tail.in" "$d/tail.out" && cmp -s "$d/tail.in" "$d/tail.log"; then
    pass "drop: an unterminated last line survives"
  else
    fail "drop: an unterminated last line survives (rc=$rc out=[$(cat "$d/tail.out")])"
  fi

  rc=0
  drop_gate status "" bash -c 'echo kept; exit 42' || rc=$?
  if [ "$rc" -eq 42 ] && [ "$(cat "$d/status.out")" = kept ]; then
    pass "drop: the command's exit status is the gate's"
  else
    fail "drop: the command's exit status is the gate's (wanted 42, got $rc: $(cat "$d/status.err"))"
  fi

  # Without the flag the output is untouched. That path's tee processes may
  # still be writing when the gate returns, so the read waits, bounded.
  rc=0
  PATH="$d/no-holders:$PATH" /bin/bash "$GATE" xai --cap 9 --log "$d/noflag.log" --wait -- cat "$d/mixed.in" \
    >"$d/noflag.out" 2>"$d/noflag.err" || rc=$?
  for i in $(seq 1 100); do
    cmp -s "$d/mixed.in" "$d/noflag.out" && cmp -s "$d/mixed.in" "$d/noflag.log" && break
    sleep 0.1
  done
  if [ "$rc" -eq 0 ] && cmp -s "$d/mixed.in" "$d/noflag.out" && cmp -s "$d/mixed.in" "$d/noflag.log"; then
    pass "drop: without the flag stdout and the log are byte-identical to the command's output"
  else
    fail "drop: without the flag stdout and the log are byte-identical to the command's output (rc=$rc)"
  fi

  rc=0
  PATH="$d/no-holders:$PATH" /bin/bash "$GATE" xai --cap 9 --drop-tool-updates --log "$d/nowait.log" -- \
    touch "$d/nowait.marker" >"$d/nowait.out" 2>"$d/nowait.err" || rc=$?
  sleep 1
  if [ "$rc" -eq 2 ] && grep -q -- '--drop-tool-updates requires --wait' "$d/nowait.err" &&
    [ ! -e "$d/nowait.marker" ] && [ ! -e "$d/nowait.log" ]; then
    pass "drop: --drop-tool-updates without --wait is a usage error and spawns nothing"
  else
    fail "drop: --drop-tool-updates without --wait is a usage error and spawns nothing (rc=$rc err=$(cat "$d/nowait.err"))"
  fi

  rc=0
  drop_gate stderr "" bash -c 'cat "$1" >&2' _ "$d/stderr.in" || rc=$?
  for i in $(seq 1 100); do
    grep -q '"on":"stderr"' "$d/stderr.err" && grep -q '"on":"stderr"' "$d/stderr.log" && break
    sleep 0.1
  done
  if [ "$rc" -eq 0 ] && grep -q '"on":"stderr"' "$d/stderr.err" && grep -q '"on":"stderr"' "$d/stderr.log"; then
    pass "drop: stderr is not filtered"
  else
    fail "drop: stderr is not filtered (rc=$rc err=[$(cat "$d/stderr.err")])"
  fi

  # No polling here: the gate returns only after the filter has finished.
  rc=0
  drop_gate slow slow cat "$d/plain.in" || rc=$?
  if [ "$rc" -eq 0 ] && cmp -s "$d/plain.want" "$d/slow.out" && cmp -s "$d/plain.want" "$d/slow.log"; then
    pass "drop: the gate waits for a slow filter before it returns"
  else
    fail "drop: the gate waits for a slow filter before it returns (rc=$rc out=[$(cat "$d/slow.out")])"
  fi

  rc=0
  drop_gate late forward-then-fail cat "$d/plain.in" || rc=$?
  if [ "$rc" -eq 70 ] && grep -q '"agent_end"' "$d/late.out" && grep -q 'pool_gate_filter_failed' "$d/late.err"; then
    pass "drop: a filter that fails after passing agent_end ends the gate with exit 70"
  else
    fail "drop: a filter that fails after passing agent_end ends the gate with exit 70 (rc=$rc err=$(cat "$d/late.err"))"
  fi

  rc=0
  drop_gate early fail-now cat "$d/mixed.in" || rc=$?
  if [ "$rc" -eq 70 ] && grep -q 'pool_gate_filter_failed' "$d/early.err"; then
    pass "drop: a filter that dies before reading ends the gate with exit 70"
  else
    fail "drop: a filter that dies before reading ends the gate with exit 70 (rc=$rc)"
  fi

  mkdir "$d/trace"
  printf '#!/bin/sh\necho tee >>"%s"\nexec "%s" "$@"\n' "$d/tees" "$(command -v tee)" > "$d/trace/tee"
  chmod +x "$d/trace/tee"
  queued_gate() {
    local name="$1" mode="$2"
    shift 2
    FILTER_MODE="$mode" PATH="$d/trace:$d/py-shim:$d/no-holders:$PATH" /bin/bash "$GATE" xai --cap 9 \
      --queued-stderr "$d/$name.err" --wait --drop-tool-updates -- "$@" >"$d/$name.out" 2>"$d/$name.err"
  }
  rc=0
  queued_gate queued "" bash -c 'cat "$1"; cat "$2" >&2; printf diagnostic-tail >&2; exit 42' \
    _ "$d/mixed.in" "$d/stderr.in" || rc=$?
  { cat "$d/stderr.in"; printf diagnostic-tail; } > "$d/diagnostics.want"
  python3 -B - "$d/queued.err" "$d/diagnostics.got" <<'PY'
import re, sys
from pathlib import Path
data = Path(sys.argv[1]).read_bytes()
Path(sys.argv[2]).write_bytes(re.sub(rb"(?m)^pid=[0-9]+ log=[^\n]*\n", b"", data))
PY
  if [ "$rc" = 42 ] && cmp -s "$d/mixed.want" "$d/queued.out" &&
    grep -q "^pid=[0-9][0-9]* log=$d/queued.err$" "$d/queued.err" &&
    cmp -s "$d/diagnostics.want" "$d/diagnostics.got"; then
    pass "queued: exact filtered bytes, separate diagnostics and command exit"
  else
    fail "queued: expected filtered bytes, diagnostic tail and exit 42 (got $rc)"
  fi
  if queued_gate qtail "" cat "$d/tail.in" && cmp -s "$d/tail.in" "$d/qtail.out"; then
    pass "queued: unterminated tail"
  else
    fail "queued: lost unterminated tail"
  fi
  queued_gate qlive "" bash -c 'echo ready; for n in {1..100}; do
    grep -qx ready "$1" && exit 0; sleep 0.05; done; exit 1' _ "$d/qlive.out" &&
    pass "queued: live flush" || fail "queued: no live flush"
  for mode in fail-now forward-then-fail; do
    rc=0
    queued_gate qfail "$mode" cat "$d/plain.in" || rc=$?
    if [ "$rc" = 70 ] && grep -q pool_gate_filter_failed "$d/qfail.err" &&
      { [ "$mode" = fail-now ] || grep -q agent_end "$d/qfail.out"; }; then
      pass "queued: filter $mode is fatal"
    else
      fail "queued: filter $mode was not fatal (got $rc)"
    fi
  done
  [ ! -e "$d/tees" ] && pass "queued: no transient tee" || fail "queued: transient duplicate sink"
  for bad in duplicate log missing-wait missing-filter empty; do
    opts=(--queued-stderr "$d/unused" --wait --drop-tool-updates)
    case "$bad" in
      duplicate) opts+=(--queued-stderr again) ;;
      log) opts+=(--log "") ;;
      missing-wait) opts=(--queued-stderr label --drop-tool-updates) ;;
      missing-filter) opts=(--queued-stderr label --wait) ;;
      empty) opts=(--queued-stderr "" --wait --drop-tool-updates) ;;
    esac
    rc=0
    PATH="$d/no-holders:$PATH" /bin/bash "$GATE" xai "${opts[@]}" -- touch "$d/spawned" 2>"$d/bad.err" || rc=$?
    if [ "$rc" = 2 ] && [ ! -e "$d/spawned" ]; then
      pass "queued: $bad refused before spawn"
    else
      fail "queued: $bad did not refuse before spawn"
    fi
  done
  # A writer outliving the timeout leader holds only stderr.
  if queued_gate qdrain "" bash -c 'exec 1>&-; (sleep 1; printf last >&2) &' &&
    [ "$(tail -c 4 "$d/qdrain.err")" = last ]; then
    pass "queued: drains late stderr before returning"
  else
    fail "queued: lost late stderr"
  fi
  for sink in stdout stderr; do
    rc=0
    (
      if [ "$sink" = stdout ]; then exec 1>&-; else exec 2>&-; fi
      PATH="$d/no-holders:$PATH" /bin/bash "$GATE" xai --cap 9 --queued-stderr label \
        --wait --drop-tool-updates -- bash -c 'echo event; echo diagnostic >&2'
    ) >"$d/sink.out" 2>"$d/sink.err" || rc=$?
    [ "$rc" = 70 ] && pass "queued: failed $sink sink is fatal" || fail "queued: $sink sink failure returned $rc"
  done
  printf '#!/bin/sh\nexit 9\n' > "$d/trace/cat"
  chmod +x "$d/trace/cat"
  rc=0
  queued_gate relay "" bash -c 'echo diagnostic >&2' || rc=$?
  [ "$rc" = 70 ] && pass "queued: failed relay is fatal" || fail "queued: relay failure returned $rc"

  rc=0
  FILTER_ARGV_RECORD="$d/filter.argv" drop_gate argv "" true || rc=$?
  matched=""
  for pool_name in claude antigravity gemini codex grok xai openai-codex; do
    pool_re=$("$GATE" --print-pattern "$pool_name")
    "$real_py" -c 'import re, sys; sys.exit(0 if re.search(sys.argv[1], open(sys.argv[2]).read(), re.S) else 1)' \
      "$pool_re" "$d/filter.argv" && matched="$matched $pool_name"
  done
  if [ "$rc" -eq 0 ] && [ -s "$d/filter.argv" ] && [ -z "$matched" ]; then
    pass "drop: the filter's command line matches no pool pattern"
  else
    fail "drop: the filter's command line matches no pool pattern (rc=$rc matched:$matched)"
  fi

  # A live filtered lane is one holder in the census, and its output line is
  # passed on while the command still runs.
  mkfifo "$d/census.fifo"
  HOLD_FIFO="$d/census.fifo" /bin/bash "$GATE" xai --cap 9 --log "$d/census.log" --wait --drop-tool-updates -- \
    bash -c 'exec 3<>"$HOLD_FIFO"; echo "{\"type\":\"ready\"}"; read -r _ <&3' -- "${NS} omp -p --model xai-oauth/ce1-drop-census" \
    >"$d/census.out" 2>"$d/census.err" &
  gate_pid=$!
  HOLDER_PIDS="$gate_pid"
  ready=0
  for i in $(seq 1 100); do
    if grep -q '"ready"' "$d/census.out"; then
      ready=1
      break
    fi
    sleep 0.1
  done
  if [ "$ready" -eq 1 ]; then
    pass "drop: each line is flushed while the command still runs"
  else
    fail "drop: each line is flushed while the command still runs (out=[$(cat "$d/census.out")])"
  fi
  census_rc=0
  census_out=$("$GATE" xai --cap 1 --log "$d/census-probe.log" -- true 2>&1) || census_rc=$?
  census_list=$(printf '%s\n' "$census_out" | sed -E -n 's/.*running pids: ([0-9 ]+).*/\1/p')
  if [ "$census_rc" -eq 75 ] && [ "$(printf '%s\n' "$census_list" | wc -w | tr -d ' ')" -eq 1 ]; then
    pass "drop: a live filtered lane counts as one holder"
  else
    fail "drop: a live filtered lane counts as one holder (rc=$census_rc: $census_out)"
  fi
  exec 4<>"$d/census.fifo"
  printf 'go\n' >&4
  rc=0
  wait "$gate_pid" || rc=$?
  exec 4>&-
  HOLDER_PIDS=""
}

if [ "${POOL_GATE_DROP_TEST_ONLY:-0}" = "1" ]; then
  run_drop_update_tests
  if [ "$FAILURES" -eq 0 ]; then
    echo "ALL TESTS PASSED"
    exit 0
  fi
  echo "$FAILURES test(s) failed"
  exit 1
fi

# Cleanup tokens include a trailing delimiter, so one run's PID cannot be a
# prefix of another run's token.
OVERLAP_NS="${NS%-x}0z-x"
printf '#!/usr/bin/env bash\nwhile :; do sleep 0.1; done\n' > "$TMP/$NS"
printf '#!/usr/bin/env bash\nwhile :; do sleep 0.1; done\n' > "$TMP/$OVERLAP_NS"
chmod +x "$TMP/$NS" "$TMP/$OVERLAP_NS"
"$TMP/$NS" &
THIS_RUN_PID=$!
"$TMP/$OVERLAP_NS" &
OTHER_RUN_PID=$!
HOLDER_PIDS="$THIS_RUN_PID $OTHER_RUN_PID"
wait_for_pid "$THIS_RUN_PID" || fail "own cleanup holder did not start"
wait_for_pid "$OTHER_RUN_PID" || fail "overlapping cleanup holder did not start"
DECOY_HOST="google-antigravity/host-decoy-$$-x"
DECOY_UNSET="google-antigravity/unset-prefix-decoy-$$-x"
DECOY_XAI="xai-oauth/decoy-$$-x"
GUARD_PIDS=""
OVERLAP_PIDS=""
for d in "$DECOY_HOST" "$DECOY_UNSET" "$DECOY_XAI"; do
  bash -c 'while :; do sleep 0.1; done' -- "omp -p /tmp/$d" &
  GUARD_PIDS="$GUARD_PIDS $!"
  # Prefix-sharing decoy from a run whose PID extends this one: must survive.
  bash -c 'while :; do sleep 0.1; done' -- "omp -p /tmp/${d%-x}0z-x" &
  OVERLAP_PIDS="$OVERLAP_PIDS $!"
done
HOLDER_PIDS="$HOLDER_PIDS $GUARD_PIDS $OVERLAP_PIDS"
for p in $GUARD_PIDS $OVERLAP_PIDS; do
  wait_for_pid "$p" || fail "cleanup decoy $p did not start"
done
kill_run_processes
# Wait (bounded) for everything that must die, then let survivors settle so a
# process that was just signalled cannot still pass kill -0. The bound is 10s
# rather than 2s: on a saturated runner a signalled bash loop can take over 2s
# to exit (main run 37112693361). The loop only waits; it never re-signals, so
# a cleanup that fails to kill still fails here, just later.
for i in $(seq 1 100); do
  alive=0
  kill -0 "$THIS_RUN_PID" 2>/dev/null && alive=1
  for p in $GUARD_PIDS; do kill -0 "$p" 2>/dev/null && alive=1; done
  [ "$alive" -eq 0 ] && break
  sleep 0.1
done
sleep 0.6
if [ "$NS" = "${NS%-x}" ]; then
  fail "cleanup namespace is missing its trailing delimiter"
elif kill -0 "$THIS_RUN_PID" 2>/dev/null; then
  fail "cleanup did not terminate the run in its own namespace"
elif ! kill -0 "$OTHER_RUN_PID" 2>/dev/null; then
  fail "cleanup namespace killed a run whose PID shares its prefix"
else
  pass "cleanup terminates its own run and spares a run whose PID shares its prefix"
fi
alive=0
for p in $GUARD_PIDS; do kill -0 "$p" 2>/dev/null && alive=1; done
if [ "$alive" -eq 0 ]; then
  pass "cleanup terminates its host and unset-prefix decoys"
else
  fail "cleanup left a decoy process running"
fi
overlap_alive=1
for p in $OVERLAP_PIDS; do kill -0 "$p" 2>/dev/null || overlap_alive=0; done
if [ "$overlap_alive" -eq 1 ]; then
  pass "cleanup spares prefix-sharing decoys of every family"
else
  fail "cleanup killed a prefix-sharing decoy"
fi
kill "$THIS_RUN_PID" "$OTHER_RUN_PID" $GUARD_PIDS $OVERLAP_PIDS 2>/dev/null || true
for p in "$THIS_RUN_PID" "$OTHER_RUN_PID" $GUARD_PIDS $OVERLAP_PIDS; do wait "$p" 2>/dev/null || true; done
HOLDER_PIDS=""
# Every decoy kill must go through kill_run_processes; an inline pkill on a
# decoy token elsewhere would bypass the overlap check above.
INLINE_DECOY_KILLS=$(grep -c 'pkill -f ".*-\$\$' "$HERE/test-pool-gate.sh" || true)
if [ "$INLINE_DECOY_KILLS" -eq 3 ]; then
  pass "decoy kills are confined to kill_run_processes"
else
  fail "decoy pkill outside kill_run_processes ($INLINE_DECOY_KILLS matching lines, expected 3)"
fi
if [ "${POOL_GATE_CLEANUP_TEST_ONLY:-0}" = "1" ]; then
  if [ "$FAILURES" -eq 0 ]; then
    echo "ALL TESTS PASSED"
    exit 0
  fi
  echo "$FAILURES test(s) failed"
  exit 1
fi

# 1. Launch and detach: stdout is "pid=<n> log=<path>" and process is running
OUT1=$("$GATE" antigravity --log "$TMP/launch.log" -- sleep 5)
PID1=$(printf '%s\n' "$OUT1" | sed -E -n 's/^pid=([0-9]+) .*/\1/p')
LOG1=$(printf '%s\n' "$OUT1" | sed -E -n 's/.* log=(.*)/\1/p')

if [ -n "$PID1" ] && [ -n "$LOG1" ]; then
  pass "stdout prints pid=<n> log=<path> ($OUT1)"
else
  fail "unexpected stdout format: $OUT1"
fi

if [ "$LOG1" = "$TMP/launch.log" ]; then
  pass "log path matches --log argument"
else
  fail "log path mismatch: expected $TMP/launch.log, got $LOG1"
fi

if wait_for_pid "$PID1"; then
  pass "detached process pid $PID1 is alive"
  SPAWNED="$PID1"
else
  fail "detached process pid $PID1 not running"
fi

if wait_for_file "$LOG1"; then
  pass "log file $LOG1 created"
else
  fail "log file $LOG1 was not created"
fi

kill "$PID1" 2>/dev/null || true
wait "$PID1" 2>/dev/null || true
SPAWNED=""

# 2. Default log path when --log omitted is /tmp/pool-gate-<pool>-*.log
OUT2=$("$GATE" codex -- sleep 5)
PID2=$(printf '%s\n' "$OUT2" | sed -E -n 's/^pid=([0-9]+) .*/\1/p')
LOG2=$(printf '%s\n' "$OUT2" | sed -E -n 's/.* log=(.*)/\1/p')

case "$LOG2" in
  /tmp/pool-gate-codex-*.log)
    pass "default log path matches /tmp/pool-gate-codex-*.log ($LOG2)"
    ;;
  *)
    fail "default log path unexpected: $LOG2"
    ;;
esac

if wait_for_pid "$PID2"; then
  pass "detached process with default log is alive"
  SPAWNED="$PID2"
else
  fail "detached process with default log not running"
fi

kill "$PID2" 2>/dev/null || true
wait "$PID2" 2>/dev/null || true
SPAWNED=""

# 3. Refuse at cap, and verify pool-gate itself does not double-count timeout wrapper + child
# Spawn first job through pool-gate with command matching antigravity pool pattern
# plus the namespace token (token first so prefix.*pattern matches).
OUT_S1=$("$GATE" antigravity --cap 2 --log "$TMP/gate-holder1.log" -- bash -c 'sleep 30; true' -- "${NS} omp -p /tmp/google-antigravity/ce1-test-antigravity-1")
P_WRAPPER1=$(printf '%s\n' "$OUT_S1" | sed -E -n 's/^pid=([0-9]+) .*/\1/p')
HOLDER_PIDS="$P_WRAPPER1"
sleep 0.5

# Spawn second job through pool-gate with command matching antigravity pool pattern
RC_S2=0
OUT_S2=$("$GATE" antigravity --cap 2 --log "$TMP/gate-holder2.log" -- bash -c 'sleep 30; true' -- "${NS} omp -p /tmp/google-antigravity/ce1-test-antigravity-2") || RC_S2=$?
if [ "$RC_S2" -eq 0 ]; then
  pass "second spawn allowed at cap 2 (wrapper not double-counted)"
  P_WRAPPER2=$(printf '%s\n' "$OUT_S2" | sed -E -n 's/^pid=([0-9]+) .*/\1/p')
  HOLDER_PIDS="$HOLDER_PIDS $P_WRAPPER2"
else
  fail "second spawn refused at cap 2 (possible double-count): exit $RC_S2, $OUT_S2"
fi
sleep 0.5

# Third spawn must be refused at cap 2 with exit 75
RC_S3=0
OUT_S3=$("$GATE" antigravity --cap 2 --log "$TMP/gate-holder3.log" -- sleep 1 2>&1) || RC_S3=$?
if [ "$RC_S3" -eq 75 ]; then
  pass "third spawn refused at cap 2 with exit 75"
else
  fail "expected exit 75 on third spawn at cap 2, got $RC_S3: $OUT_S3"
fi

if grep -q "refusing spawn on antigravity: cap 2 reached" <<<"$OUT_S3"; then
  pass "refusal message names pool and cap"
else
  fail "refusal message format mismatch: $OUT_S3"
fi

if grep -q "running pids:" <<<"$OUT_S3"; then
  pass "refusal message names running pids"
else
  fail "refusal message missing running pids: $OUT_S3"
fi

# Clean up holders
for p in $HOLDER_PIDS; do
  kill "$p" 2>/dev/null || true
  wait "$p" 2>/dev/null || true
done
pkill -f "$NS" 2>/dev/null || true
HOLDER_PIDS=""

run_pattern_tests

# 5. Argument validation
RC_ERR=0
ERR_OUT=$("$GATE" 2>&1) || RC_ERR=$?
if [ "$RC_ERR" -eq 2 ]; then
  pass "missing pool exits 2"
else
  fail "expected exit 2 on missing pool, got $RC_ERR: $ERR_OUT"
fi

RC_ERR2=0
ERR_OUT2=$("$GATE" unknownpool -- echo hi 2>&1) || RC_ERR2=$?
if [ "$RC_ERR2" -eq 2 ]; then
  pass "unknown pool exits 2"
else
  fail "expected exit 2 on unknown pool, got $RC_ERR2: $ERR_OUT2"
fi
if grep -q "^error: unknown pool\|^usage:" <<<"$ERR_OUT2"; then
  fail "an unknown pool must print only the engine's line, got: $ERR_OUT2"
else
  pass "unknown pool prints only the engine's line, no usage text"
fi

RC_ERR2N=0
ERR_OUT2N=$(XDG_CONFIG_HOME="$NO_ENGINE_XDG" "$GATE" unknownpool -- echo hi 2>&1) || RC_ERR2N=$?
if [ "$RC_ERR2N" -eq 2 ] && grep -q "^lane_engine: lane_engine_unconfigured: " <<<"$ERR_OUT2N"; then
  pass "unknown pool with no engine declared exits 2 and keeps the engine's line"
else
  fail "expected exit 2 with the engine's line on unknown pool and no engine declared, got $RC_ERR2N: $ERR_OUT2N"
fi
if grep -q "^error: unknown pool\|^usage:" <<<"$ERR_OUT2N"; then
  fail "an unknown pool must print only the engine's line, got: $ERR_OUT2N"
else
  pass "unknown pool with no engine declared prints only the engine's line, no usage text"
fi

NO_ENGINE_MARKER="$TMP/no-engine-should-not-run"
RC_NE=0
ERR_NE=$(XDG_CONFIG_HOME="$NO_ENGINE_XDG" "$GATE" xai --cap 9 --log "$TMP/no-engine-xai.log" -- bash -c "echo ran > \"$NO_ENGINE_MARKER\"" 2>&1) || RC_NE=$?
sleep 0.3
if [ "$RC_NE" -eq 2 ] && grep -q "^lane_engine: lane_engine_unconfigured: " <<<"$ERR_NE" && [ ! -e "$NO_ENGINE_MARKER" ]; then
  pass "a second-family pool with no engine declared refuses by name, exit 2, and runs nothing"
else
  fail "expected xai with no engine declared to refuse lane_engine_unconfigured with exit 2 and run nothing, got $RC_NE (marker: $([ -e "$NO_ENGINE_MARKER" ] && echo present || echo absent)): $ERR_NE"
fi

RC_ERR3=0
ERR_OUT3=$("$GATE" claude --cap notanint -- echo hi 2>&1) || RC_ERR3=$?
if [ "$RC_ERR3" -eq 2 ]; then
  pass "non-integer cap exits 2"
else
  fail "expected exit 2 on non-integer cap, got $RC_ERR3: $ERR_OUT3"
fi

# 6. Enumeration failure (pgrep error) fails closed
MOCK_BIN="$TMP/mock_bin"
mkdir -p "$MOCK_BIN"
cat > "$MOCK_BIN/pgrep" <<'MOCK'
#!/usr/bin/env bash
echo "mock pgrep: simulated error" >&2
exit 2
MOCK
chmod +x "$MOCK_BIN/pgrep"

RC_FAILOPEN=0
FAILOPEN_OUT=$(PATH="$MOCK_BIN:$PATH" "$GATE" claude -- echo hi 2>&1) || RC_FAILOPEN=$?
if [ "$RC_FAILOPEN" -eq 1 ]; then
  pass "pgrep enumeration failure exits 1 (fails closed)"
else
  fail "expected exit 1 on pgrep failure, got $RC_FAILOPEN: $FAILOPEN_OUT"
fi
if grep -q "failed to enumerate processes" <<<"$FAILOPEN_OUT"; then
  pass "pgrep failure prints error message"
else
  fail "missing enumeration failure message: $FAILOPEN_OUT"
fi

# 6b. claude runs with no engine declared: the claude pool asks no engine, so a
# claude holder counts once.
# The holder must be exactly one matching process at the census. It blocks in
# a builtin read on a FIFO it holds open read-write, so it never forks (on
# Linux a forked child shows the parent's command line until it execs), and
# the census waits until pgrep sees it, since kill -0 passes before the holder
# has exec'd into its matching command line.
mkfifo "$TMP/claude-hold.fifo"
HOLD_FIFO="$TMP/claude-hold.fifo" bash -c 'exec 3<>"$HOLD_FIFO"; read -r _ <&3' -- "${NS} claude -p no-engine-holder" &
CLAUDE_HOLDER=$!
HOLDER_PIDS="$CLAUDE_HOLDER"
if wait_for_pid "$CLAUDE_HOLDER"; then
  pass "claude holder is alive (pid $CLAUDE_HOLDER)"
else
  fail "claude holder pid $CLAUDE_HOLDER not running"
fi
CLAUDE_SEEN=""
for i in $(seq 1 100); do
  CLAUDE_SEEN=$(pgrep -f "${NS}.*claude -p" | wc -l | tr -d '[:space:]') || true
  [ "$CLAUDE_SEEN" -eq 1 ] && break
  sleep 0.1
done
if [ "$CLAUDE_SEEN" -ne 1 ]; then
  fail "claude holder: pgrep never showed exactly 1 matching process within 10s (last saw $CLAUDE_SEEN)"
fi
RC_CN1=0
OUT_CN1=$(XDG_CONFIG_HOME="$NO_ENGINE_XDG" "$GATE" claude --cap 1 --log "$TMP/claude-no-engine-1.log" -- true 2>&1) || RC_CN1=$?
CN1_LIST=$(printf '%s\n' "$OUT_CN1" | sed -E -n 's/.*running pids: ([0-9 ]+).*/\1/p')
if [ "$RC_CN1" -eq 75 ] && [ "$CN1_LIST" = "$CLAUDE_HOLDER" ]; then
  pass "claude census with no engine declared counts its holder once (exit 75 at cap 1)"
else
  fail "expected claude with no engine declared to refuse at cap 1 listing only $CLAUDE_HOLDER, got $RC_CN1: $OUT_CN1"
fi
RC_CN2=0
OUT_CN2=$(XDG_CONFIG_HOME="$NO_ENGINE_XDG" "$GATE" claude --cap 2 --log "$TMP/claude-no-engine-2.log" -- true 2>&1) || RC_CN2=$?
if [ "$RC_CN2" -eq 0 ]; then
  pass "claude with no engine declared is admitted below the cap"
else
  fail "expected claude with no engine declared to be admitted at cap 2, got $RC_CN2: $OUT_CN2"
fi

# 6c. The claude pool asks no engine (recognizing a wrapper is second-family
# knowledge): a declaration that is not JSON changes nothing for it.
RC_CB=0
OUT_CB=$(XDG_CONFIG_HOME="$BAD_ENGINE_XDG" "$GATE" claude --cap 9 --log "$TMP/claude-bad-engine.log" -- true 2>&1) || RC_CB=$?
if [ "$RC_CB" -eq 0 ] && ! grep -q "lane_engine" <<<"$OUT_CB"; then
  pass "claude census with an invalid declaration asks no engine and is admitted"
else
  fail "expected claude with an invalid declaration to be admitted without an engine line, got $RC_CB: $OUT_CB"
fi
kill "$CLAUDE_HOLDER" 2>/dev/null || true
wait "$CLAUDE_HOLDER" 2>/dev/null || true
HOLDER_PIDS=""

# 7. Namespaced cap ignores a decoy matching the bare pool pattern
# A host-like process whose argv matches omp -p .*google-antigravity/ but not
# the namespace token must not inflate the count: two namespaced spawns still
# fit under cap 2, and a third is still refused with exit 75.
bash -c 'sleep 30; true' -- "omp -p /tmp/google-antigravity/host-decoy-$$-x" &
DECOY_PID=$!
HOLDER_PIDS="$DECOY_PID"
if wait_for_pid "$DECOY_PID"; then
  pass "decoy matching bare antigravity pattern is alive (pid $DECOY_PID)"
else
  fail "decoy pid $DECOY_PID not running"
fi

OUT_D1=$("$GATE" antigravity --cap 2 --log "$TMP/decoy-holder1.log" -- bash -c 'sleep 30; true' -- "${NS} omp -p /tmp/google-antigravity/ce1-test-antigravity-d1")
P_DECOY1=$(printf '%s\n' "$OUT_D1" | sed -E -n 's/^pid=([0-9]+) .*/\1/p')
HOLDER_PIDS="$HOLDER_PIDS $P_DECOY1"
sleep 0.5

RC_D2=0
OUT_D2=$("$GATE" antigravity --cap 2 --log "$TMP/decoy-holder2.log" -- bash -c 'sleep 30; true' -- "${NS} omp -p /tmp/google-antigravity/ce1-test-antigravity-d2") || RC_D2=$?
if [ "$RC_D2" -eq 0 ] && kill -0 "$DECOY_PID" 2>/dev/null; then
  pass "namespaced cap 2 ignores decoy matching the bare pool pattern"
  P_DECOY2=$(printf '%s\n' "$OUT_D2" | sed -E -n 's/^pid=([0-9]+) .*/\1/p')
  HOLDER_PIDS="$HOLDER_PIDS $P_DECOY2"
else
  fail "second namespaced spawn refused with decoy running: exit $RC_D2, $OUT_D2"
fi
sleep 0.5

if ! kill -0 "$DECOY_PID" 2>/dev/null; then
  fail "decoy pid $DECOY_PID died before third spawn at namespaced cap"
fi
if ! kill -0 "$P_DECOY1" 2>/dev/null; then
  fail "holder pid $P_DECOY1 died before third spawn at namespaced cap"
fi
if [ -n "${P_DECOY2:-}" ] && ! kill -0 "$P_DECOY2" 2>/dev/null; then
  fail "holder pid $P_DECOY2 died before third spawn at namespaced cap"
fi
RC_D3=0
OUT_D3=$("$GATE" antigravity --cap 2 --log "$TMP/decoy-holder3.log" -- sleep 1 2>&1) || RC_D3=$?
if [ "$RC_D3" -eq 75 ] && kill -0 "$DECOY_PID" 2>/dev/null; then
  pass "third spawn refused at namespaced cap 2 with exit 75 while decoy runs"
else
  fail "expected exit 75 on third spawn at namespaced cap with decoy alive, got $RC_D3: $OUT_D3"
fi
# list_pool_pids drops the timeout wrapper; the refusal list carries the matching child.
P_COUNTED1=$(pgrep -P "$P_DECOY1" 2>/dev/null || true)
P_COUNTED2=""
if [ -n "${P_DECOY2:-}" ]; then
  P_COUNTED2=$(pgrep -P "$P_DECOY2" 2>/dev/null || true)
fi
D3_LIST=$(printf '%s\n' "$OUT_D3" | sed -E -n 's/.*running pids: ([0-9 ]+).*/\1/p')
decoy_listed=0
counted1_listed=0
counted2_listed=0
case " $D3_LIST " in
  *" $DECOY_PID "*) decoy_listed=1 ;;
esac
case " $D3_LIST " in
  *" $P_COUNTED1 "*) counted1_listed=1 ;;
esac
case " $D3_LIST " in
  *" $P_COUNTED2 "*) counted2_listed=1 ;;
esac
if [ -n "$P_COUNTED1" ] && [ -n "$P_COUNTED2" ] && [ "$decoy_listed" -eq 0 ] && [ "$counted1_listed" -eq 1 ] && [ "$counted2_listed" -eq 1 ]; then
  pass "namespaced refusal pid list omits decoy $DECOY_PID and contains counted holders $P_COUNTED1 $P_COUNTED2"
else
  fail "namespaced refusal pid list expected decoy omitted and both counted holders present (decoy=$DECOY_PID listed=$decoy_listed counted1=$P_COUNTED1 listed=$counted1_listed counted2=$P_COUNTED2 listed=$counted2_listed list=[$D3_LIST]): $OUT_D3"
fi

for p in $HOLDER_PIDS; do
  kill "$p" 2>/dev/null || true
  wait "$p" 2>/dev/null || true
done
kill_run_processes
HOLDER_PIDS=""

# 8. Unset prefix still counts a bare-pattern decoy (production path)
# Prefix is exported for the rest of the suite; this case unsets it so a
# concat bug or a stuck-on prefix cannot hide. Lower bound only: extra host
# processes must not flake the refusal.
bash -c 'sleep 30; true' -- "omp -p /tmp/google-antigravity/unset-prefix-decoy-$$-x" &
UNSET_DECOY_PID=$!
bash -c 'sleep 30; true' -- "${NS} omp -p /tmp/google-antigravity/unset-prefix-holder" &
UNSET_HOLDER_PID=$!
HOLDER_PIDS="$UNSET_DECOY_PID $UNSET_HOLDER_PID"
if wait_for_pid "$UNSET_DECOY_PID"; then
  pass "unset-prefix decoy matching bare antigravity pattern is alive (pid $UNSET_DECOY_PID)"
else
  fail "unset-prefix decoy pid $UNSET_DECOY_PID not running"
fi
if wait_for_pid "$UNSET_HOLDER_PID"; then
  pass "unset-prefix namespaced holder is alive (pid $UNSET_HOLDER_PID)"
else
  fail "unset-prefix holder pid $UNSET_HOLDER_PID not running"
fi

RC_U=0
OUT_U=$(env -u POOL_GATE_PGREP_PATTERN_PREFIX "$GATE" antigravity --cap 1 --log "$TMP/unset-prefix-cap1.log" -- sleep 1 2>&1) || RC_U=$?
if [ "$RC_U" -eq 75 ]; then
  pass "unset-prefix --cap 1 refused with exit 75"
else
  fail "expected exit 75 on unset-prefix --cap 1, got $RC_U: $OUT_U"
fi
UNSET_LIST=$(printf '%s\n' "$OUT_U" | sed -E -n 's/.*running pids: ([0-9 ]+).*/\1/p')
decoy_listed=0
holder_listed=0
case " $UNSET_LIST " in
  *" $UNSET_DECOY_PID "*) decoy_listed=1 ;;
esac
case " $UNSET_LIST " in
  *" $UNSET_HOLDER_PID "*) holder_listed=1 ;;
esac
if [ "$decoy_listed" -eq 1 ] && [ "$holder_listed" -eq 1 ]; then
  pass "unset-prefix refusal pid list contains decoy $UNSET_DECOY_PID and holder $UNSET_HOLDER_PID"
else
  fail "unset-prefix refusal pid list missing decoy or holder (decoy=$UNSET_DECOY_PID listed=$decoy_listed holder=$UNSET_HOLDER_PID listed=$holder_listed list=[$UNSET_LIST]): $OUT_U"
fi

for p in $HOLDER_PIDS; do
  kill "$p" 2>/dev/null || true
  wait "$p" 2>/dev/null || true
done
kill_run_processes
HOLDER_PIDS=""

# 9. Namespaced xai cap ignores a decoy matching the bare xai pattern
# A host-like process whose argv matches omp -p .*--model xai-oauth/ but not
# the namespace token must not inflate the count: two namespaced spawns still
# fit under cap 2, and a third is still refused with exit 75.
bash -c 'sleep 30; true' -- "omp -p --model xai-oauth/decoy-$$-x" &
XAI_DECOY_PID=$!
HOLDER_PIDS="$XAI_DECOY_PID"
if wait_for_pid "$XAI_DECOY_PID"; then
  pass "decoy matching bare xai pattern is alive (pid $XAI_DECOY_PID)"
else
  fail "xai decoy pid $XAI_DECOY_PID not running"
fi

OUT_X1=$("$GATE" xai --cap 2 --log "$TMP/xai-decoy-holder1.log" -- bash -c 'sleep 30; true' -- "${NS} omp -p --model xai-oauth/ce1-test-xai-d1")
P_XAI1=$(printf '%s\n' "$OUT_X1" | sed -E -n 's/^pid=([0-9]+) .*/\1/p')
HOLDER_PIDS="$HOLDER_PIDS $P_XAI1"
sleep 0.5

RC_X2=0
OUT_X2=$("$GATE" xai --cap 2 --log "$TMP/xai-decoy-holder2.log" -- bash -c 'sleep 30; true' -- "${NS} omp -p --model xai-oauth/ce1-test-xai-d2") || RC_X2=$?
if [ "$RC_X2" -eq 0 ] && kill -0 "$XAI_DECOY_PID" 2>/dev/null; then
  pass "namespaced xai cap 2 ignores decoy matching the bare xai pattern"
  P_XAI2=$(printf '%s\n' "$OUT_X2" | sed -E -n 's/^pid=([0-9]+) .*/\1/p')
  HOLDER_PIDS="$HOLDER_PIDS $P_XAI2"
else
  fail "second namespaced xai spawn refused with decoy running: exit $RC_X2, $OUT_X2"
fi
sleep 0.5

if ! kill -0 "$XAI_DECOY_PID" 2>/dev/null; then
  fail "xai decoy pid $XAI_DECOY_PID died before third namespaced spawn"
fi
RC_X3=0
OUT_X3=$("$GATE" xai --cap 2 --log "$TMP/xai-decoy-holder3.log" -- sleep 1 2>&1) || RC_X3=$?
if [ "$RC_X3" -eq 75 ] && kill -0 "$XAI_DECOY_PID" 2>/dev/null; then
  pass "third namespaced xai spawn refused at cap 2 with exit 75 while decoy runs"
else
  fail "expected exit 75 on third namespaced xai spawn with decoy alive, got $RC_X3: $OUT_X3"
fi

for p in $HOLDER_PIDS; do
  kill "$p" 2>/dev/null || true
  wait "$p" 2>/dev/null || true
done
kill_run_processes
HOLDER_PIDS=""

# 10. --wait --wait-max 2 at xai cap 2 with two live holders: give up after
# the bound; command does not run.
OUT_W1=$("$GATE" xai --cap 2 --log "$TMP/xai-wait-holder1.log" -- bash -c 'sleep 30; true' -- "${NS} omp -p --model xai-oauth/ce1-test-xai-w1")
P_WAIT1=$(printf '%s\n' "$OUT_W1" | sed -E -n 's/^pid=([0-9]+) .*/\1/p')
HOLDER_PIDS="$P_WAIT1"
sleep 0.5

RC_W2=0
OUT_W2=$("$GATE" xai --cap 2 --log "$TMP/xai-wait-holder2.log" -- bash -c 'sleep 30; true' -- "${NS} omp -p --model xai-oauth/ce1-test-xai-w2") || RC_W2=$?
if [ "$RC_W2" -eq 0 ]; then
  pass "second xai spawn allowed at cap 2 before --wait probe"
  P_WAIT2=$(printf '%s\n' "$OUT_W2" | sed -E -n 's/^pid=([0-9]+) .*/\1/p')
  HOLDER_PIDS="$HOLDER_PIDS $P_WAIT2"
else
  fail "second xai spawn refused before --wait probe: exit $RC_W2, $OUT_W2"
fi
sleep 0.5

if [ -n "$P_WAIT1" ] && ! kill -0 "$P_WAIT1" 2>/dev/null; then
  fail "xai holder pid $P_WAIT1 died before --wait give-up probe"
fi
if [ -n "${P_WAIT2:-}" ] && ! kill -0 "$P_WAIT2" 2>/dev/null; then
  fail "xai holder pid $P_WAIT2 died before --wait give-up probe"
fi
WAIT_MARKER="$TMP/wait-should-not-run"
RC_W3=0
W3_START=$(date +%s)
OUT_W3=$(POOL_GATE_WAIT_INTERVAL=1 "$GATE" xai --cap 2 --log "$TMP/xai-wait-refused.log" --wait --wait-max 2 -- bash -c "echo ran > \"$WAIT_MARKER\"; echo wait-should-not-print" 2>&1) || RC_W3=$?
W3_END=$(date +%s)
W3_ELAPSED=$((W3_END - W3_START))
if [ "$RC_W3" -eq 75 ]; then
  pass "--wait third xai spawn gave up at cap 2 with exit 75"
else
  fail "expected exit 75 on --wait third xai spawn, got $RC_W3: $OUT_W3"
fi
# Upper bound allows the engine questions each census asks (one per holder).
if [ "$W3_ELAPSED" -ge 2 ] && [ "$W3_ELAPSED" -le 6 ]; then
  pass "--wait --wait-max 2 gave up after the bound (${W3_ELAPSED}s)"
else
  fail "--wait --wait-max 2 elapsed ${W3_ELAPSED}s (wanted ~2s after the bound)"
fi
if [ -e "$WAIT_MARKER" ]; then
  fail "--wait give-up spawn still ran the command ($WAIT_MARKER exists)"
else
  pass "--wait give-up spawn did not run the command"
fi
if grep -q "wait-should-not-print" <<<"$OUT_W3"; then
  fail "--wait give-up spawn leaked command stdout: $OUT_W3"
else
  pass "--wait give-up spawn produced no command stdout"
fi

for p in $HOLDER_PIDS; do
  kill "$p" 2>/dev/null || true
  wait "$p" 2>/dev/null || true
done
pkill -f "$NS" 2>/dev/null || true
HOLDER_PIDS=""

# 11. --wait --wait-max 10 at cap 1 launches after a ~3s holder exits
HOLDER_EXIT_MARKER="$TMP/holder-exited"
WAIT_AFTER_MARKER="$TMP/wait-ran-after"
bash -c 'sleep "$1"; : > "$2"' "${NS} omp -p --model xai-oauth/ce1-test-xai-short" 3 "$HOLDER_EXIT_MARKER" &
P_SHORT=$!
HOLDER_PIDS="$P_SHORT"
if wait_for_pid "$P_SHORT"; then
  pass "cap-1 short holder is alive (pid $P_SHORT)"
else
  fail "cap-1 short holder pid $P_SHORT not running"
fi
SHORT_LISTED=0
for i in 1 2 3 4 5 6 7 8 9 10; do
  if pgrep -f "${NS}.*omp -p .*--model xai-oauth/" >/dev/null 2>&1; then
    SHORT_LISTED=1
    break
  fi
  sleep 0.1
done
if [ "$SHORT_LISTED" -eq 1 ]; then
  pass "cap-1 short holder is in the xai census"
else
  fail "cap-1 short holder never appeared in the xai census"
fi

RC_ADMIT=0
OUT_ADMIT=$(POOL_GATE_WAIT_INTERVAL=1 "$GATE" xai --cap 1 --log "$TMP/xai-wait-admit.log" --wait --wait-max 10 -- bash -c "if [ -f \"$HOLDER_EXIT_MARKER\" ]; then echo after > \"$WAIT_AFTER_MARKER\"; else echo before > \"$WAIT_AFTER_MARKER\"; fi" 2>"$TMP/xai-wait-admit.err") || RC_ADMIT=$?
if [ "$RC_ADMIT" -eq 0 ]; then
  pass "--wait admitted after holder exit with exit 0"
else
  fail "expected --wait admit exit 0, got $RC_ADMIT: $OUT_ADMIT err=$(cat "$TMP/xai-wait-admit.err" 2>/dev/null)"
fi
if [ -e "$WAIT_AFTER_MARKER" ]; then
  pass "--wait admitted command ran (marker exists)"
else
  fail "--wait admitted command did not run (missing marker)"
fi
if [ -e "$WAIT_AFTER_MARKER" ] && [ "$(cat "$WAIT_AFTER_MARKER")" = "after" ]; then
  pass "--wait admitted command ran after holder exit"
else
  fail "--wait admitted command ran before holder exit or missing marker: [$(cat "$WAIT_AFTER_MARKER" 2>/dev/null)]"
fi

wait "$P_SHORT" 2>/dev/null || true
HOLDER_PIDS=""
pkill -f "$NS" 2>/dev/null || true

# 12. --wait-shaped holders count as one: fixture processes match the real
# --wait shape (pool-gate.sh … --wait -- omp -p --model xai-oauth/… plus
# its child omp -p --model xai-oauth/…). A second --wait --wait-max 2
# launch gives up at cap 1; a third is admitted when the cap is raised to 2.
bash -c 'sleep 30; true' -- "${NS} pool-gate.sh xai --wait -- omp -p --model xai-oauth/ce1-test-xai-wait-gate" &
WAIT_SHAPE_GATE=$!
bash -c 'sleep 30; true' -- "${NS} omp -p --model xai-oauth/ce1-test-xai-wait-child" &
WAIT_SHAPE_CHILD=$!
HOLDER_PIDS="$WAIT_SHAPE_GATE $WAIT_SHAPE_CHILD"
if wait_for_pid "$WAIT_SHAPE_GATE"; then
  pass "--wait-shaped gate argv is alive (pid $WAIT_SHAPE_GATE)"
else
  fail "--wait-shaped gate pid $WAIT_SHAPE_GATE not running"
fi
if wait_for_pid "$WAIT_SHAPE_CHILD"; then
  pass "--wait-shaped child argv is alive (pid $WAIT_SHAPE_CHILD)"
else
  fail "--wait-shaped child pid $WAIT_SHAPE_CHILD not running"
fi

LIVE_WAIT_MARKER="$TMP/wait-live-should-not-run"
RC_L1=0
OUT_L1=$(POOL_GATE_WAIT_INTERVAL=1 "$GATE" xai --cap 1 --log "$TMP/xai-wait-live-cap1.log" --wait --wait-max 2 -- bash -c "echo ran > \"$LIVE_WAIT_MARKER\"; echo wait-live-leaked" 2>&1) || RC_L1=$?
if [ "$RC_L1" -eq 75 ]; then
  pass "second --wait launch gave up at cap 1 with exit 75"
else
  fail "expected exit 75 on second --wait at cap 1, got $RC_L1: $OUT_L1"
fi
if grep -q "giving up (exit 75) (running pids:" <<<"$OUT_L1"; then
  pass "second --wait give-up line includes the running-pid census"
else
  fail "second --wait give-up message format mismatch: $OUT_L1"
fi
if [ -e "$LIVE_WAIT_MARKER" ]; then
  fail "second --wait give-up spawn still ran the command ($LIVE_WAIT_MARKER exists)"
else
  pass "second --wait give-up spawn did not run the command"
fi
L1_LIST=$(printf '%s\n' "$OUT_L1" | sed -E -n 's/.*running pids: ([0-9 ]+).*/\1/p')
gate_listed=0
child_listed=0
case " $L1_LIST " in
  *" $WAIT_SHAPE_GATE "*) gate_listed=1 ;;
esac
case " $L1_LIST " in
  *" $WAIT_SHAPE_CHILD "*) child_listed=1 ;;
esac
if [ "$gate_listed" -eq 0 ] && [ "$child_listed" -eq 1 ]; then
  pass "--wait-shaped gate+child count as one holder (pid list omits gate $WAIT_SHAPE_GATE, contains child $WAIT_SHAPE_CHILD)"
else
  fail "--wait occupancy pid list expected gate omitted and child present (gate=$WAIT_SHAPE_GATE listed=$gate_listed child=$WAIT_SHAPE_CHILD listed=$child_listed list=[$L1_LIST]): $OUT_L1"
fi

RC_L2=0
OUT_L2=$("$GATE" xai --cap 2 --log "$TMP/xai-wait-live-cap2.log" --wait -- bash -c 'printf "wait-admitted\n"' 2>"$TMP/xai-wait-live-cap2.err") || RC_L2=$?
if [ "$RC_L2" -eq 0 ] && [ "$OUT_L2" = "wait-admitted" ]; then
  pass "third --wait launch admitted with cap raised to 2"
else
  fail "expected third --wait admitted at cap 2 with stdout wait-admitted, got exit $RC_L2: [$OUT_L2]"
fi

for p in $HOLDER_PIDS; do
  kill "$p" 2>/dev/null || true
  wait "$p" 2>/dev/null || true
done
pkill -f "$NS" 2>/dev/null || true
HOLDER_PIDS=""

# 13. --wait under the cap relays stdout and a non-zero exit verbatim
RC_W=0
WAIT_OUT=$("$GATE" xai --cap 2 --log "$TMP/xai-wait-relay.log" --wait -- bash -c 'printf "wait-stdout\n"; echo wait-stderr >&2; exit 42' 2>"$TMP/wait-relay.err") || RC_W=$?
if [ "$WAIT_OUT" = "wait-stdout" ]; then
  pass "--wait relays command stdout verbatim"
else
  fail "--wait stdout mismatch: [$WAIT_OUT]"
fi
if [ "$RC_W" -eq 42 ]; then
  pass "--wait relays command exit 42"
else
  fail "expected --wait exit 42, got $RC_W"
fi
WAIT_ERR=$(cat "$TMP/wait-relay.err")
if grep -q "wait-stderr" <<<"$WAIT_ERR"; then
  pass "--wait relays command stderr verbatim"
else
  fail "--wait stderr mismatch: [$WAIT_ERR]"
fi
if grep -Eq "pid=[0-9]+ log=$TMP/xai-wait-relay.log" <<<"$WAIT_ERR"; then
  pass "--wait prints pid= log= to stderr"
else
  fail "--wait missing pid= log= on stderr: [$WAIT_ERR]"
fi
if grep -q "wait-stdout" "$TMP/xai-wait-relay.log" && grep -q "wait-stderr" "$TMP/xai-wait-relay.log"; then
  pass "--wait --log file captures command stdout and stderr"
else
  fail "--wait --log file missing command output: [$(cat "$TMP/xai-wait-relay.log" 2>/dev/null)]"
fi

# 14. --wait-max 0 is a usage error
RC_WM0=0
ERR_WM0=$("$GATE" xai --cap 1 --wait --wait-max 0 --log "$TMP/wait-max-zero.log" -- true 2>&1) || RC_WM0=$?
if [ "$RC_WM0" -eq 2 ]; then
  pass "--wait-max 0 exits 2"
else
  fail "expected exit 2 on --wait-max 0, got $RC_WM0: $ERR_WM0"
fi
if grep -q "wait-max" <<<"$ERR_WM0"; then
  pass "--wait-max 0 names wait-max"
else
  fail "--wait-max 0 message mismatch: $ERR_WM0"
fi

# 15. missing --wait-max argument is a usage error
RC_WMM=0
ERR_WMM=$("$GATE" xai --wait --wait-max 2>&1) || RC_WMM=$?
if [ "$RC_WMM" -eq 2 ]; then
  pass "missing --wait-max argument exits 2"
else
  fail "expected exit 2 on missing --wait-max argument, got $RC_WMM: $ERR_WMM"
fi
if grep -q "wait-max" <<<"$ERR_WMM"; then
  pass "missing --wait-max argument names wait-max"
else
  fail "missing --wait-max argument message mismatch: $ERR_WMM"
fi

# 16. --wait-max without --wait is a usage error
RC_WMW=0
ERR_WMW=$("$GATE" xai --cap 1 --wait-max 10 --log "$TMP/wait-max-nowait.log" -- true 2>&1) || RC_WMW=$?
if [ "$RC_WMW" -eq 2 ]; then
  pass "--wait-max without --wait exits 2"
else
  fail "expected exit 2 on --wait-max without --wait, got $RC_WMW: $ERR_WMW"
fi
if grep -q -- "--wait" <<<"$ERR_WMW"; then
  pass "--wait-max without --wait names --wait"
else
  fail "--wait-max without --wait message mismatch: $ERR_WMW"
fi

# 17. POOL_GATE_WAIT_INTERVAL must be a positive integer
RC_INT0=0
ERR_INT0=$(POOL_GATE_WAIT_INTERVAL=0 "$GATE" xai --cap 1 --wait --log "$TMP/int0.log" -- true 2>&1) || RC_INT0=$?
if [ "$RC_INT0" -eq 2 ]; then
  pass "POOL_GATE_WAIT_INTERVAL=0 exits 2"
else
  fail "expected exit 2 on POOL_GATE_WAIT_INTERVAL=0, got $RC_INT0: $ERR_INT0"
fi
if grep -q "POOL_GATE_WAIT_INTERVAL" <<<"$ERR_INT0"; then
  pass "interval 0 names POOL_GATE_WAIT_INTERVAL"
else
  fail "interval 0 message mismatch: $ERR_INT0"
fi

RC_INTB=0
ERR_INTB=$(POOL_GATE_WAIT_INTERVAL=nope "$GATE" xai --cap 1 --wait --log "$TMP/intbad.log" -- true 2>&1) || RC_INTB=$?
if [ "$RC_INTB" -eq 2 ]; then
  pass "POOL_GATE_WAIT_INTERVAL=nope exits 2"
else
  fail "expected exit 2 on POOL_GATE_WAIT_INTERVAL=nope, got $RC_INTB: $ERR_INTB"
fi
if grep -q "POOL_GATE_WAIT_INTERVAL" <<<"$ERR_INTB"; then
  pass "non-integer interval names POOL_GATE_WAIT_INTERVAL"
else
  fail "non-integer interval message mismatch: $ERR_INTB"
fi

# 18. --wait-max is honoured exactly: interval 10 with --wait-max 2 gives up at ~2s
bash -c 'sleep 30; true' -- "${NS} omp -p --model xai-oauth/ce1-test-xai-exact" &
P_EXACT=$!
HOLDER_PIDS="$P_EXACT"
if wait_for_pid "$P_EXACT"; then
  pass "exact-bound holder is alive (pid $P_EXACT)"
else
  fail "exact-bound holder pid $P_EXACT not running"
fi
sleep 0.5
EXACT_MARKER="$TMP/exact-should-not-run"
RC_EXACT=0
EXACT_START=$(date +%s)
OUT_EXACT=$(POOL_GATE_WAIT_INTERVAL=10 "$GATE" xai --cap 1 --log "$TMP/xai-wait-exact.log" --wait --wait-max 2 -- bash -c "echo ran > \"$EXACT_MARKER\"" 2>&1) || RC_EXACT=$?
EXACT_END=$(date +%s)
EXACT_ELAPSED=$((EXACT_END - EXACT_START))
if [ "$RC_EXACT" -eq 75 ]; then
  pass "wait-max 2 with interval 10 exits 75"
else
  fail "expected exit 75 on wait-max 2 with interval 10, got $RC_EXACT: $OUT_EXACT"
fi
# The bound is the 2s clamp plus the gate's own work: the engine pattern
# question and one wrapper question per census each take a few tenths of a
# second outside the sleep. The interval is 10s, twice the bound, so a gate
# that ignores the clamp sleeps the whole interval and whole-second timing
# reads it as 9s at the very least (10s or more in practice), well past 5s.
if [ "$EXACT_ELAPSED" -le 5 ]; then
  pass "wait-max 2 with interval 10 gives up at ~2s (${EXACT_ELAPSED}s)"
else
  fail "wait-max 2 with interval 10 took ${EXACT_ELAPSED}s (wanted ~2s)"
fi
if [ -e "$EXACT_MARKER" ]; then
  fail "wait-max 2 with interval 10 still ran the command"
else
  pass "wait-max 2 with interval 10 does not launch the command"
fi

for p in $HOLDER_PIDS; do
  kill "$p" 2>/dev/null || true
  wait "$p" 2>/dev/null || true
done
pkill -f "$NS" 2>/dev/null || true
HOLDER_PIDS=""

# 19. --deadline default is 1800; a passed value is honoured; out-of-range,
# non-integer, and oversized-digit values are refused by name. Leading zeros
# are stripped to a canonical decimal and forwarded; all-zero and out-of-range
# canonical values are refused. Target is a short sleeper, never a real lane.
# Duration is observed via a recording timeout on a scratch copy of the gate
# (homebrew timeout wins resolve_timeout on PATH).
DL_GATE="$TMP/deadline-gate.sh"
cp "$GATE" "$DL_GATE"
# The scratch gate's SCRIPT_DIR is $TMP: the engine facade and the socket it
# loads by sibling path sit beside it.
ln -s "$HERE/scripts/lane_engine_identity.py" "$TMP/lane_engine_identity.py"
ln -s "$HERE/scripts/lane_engine.py" "$TMP/lane_engine.py"
python3 - "$DL_GATE" "$TMP/fake-timeout" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1])
fake = sys.argv[2]
t = p.read_text()
old = "resolve_timeout() {\n"
new = "resolve_timeout() {\n  printf '%s\\n' " + repr(fake) + "\n  return 0\n"
if t.count(old) != 1:
    raise SystemExit("resolve_timeout not unique in scratch gate")
t = t.replace(old, new, 1)
wait_old = '"$timeout_bin" "$deadline" "$@" > >(tee -a "$log_file") 2> >(tee -a "$log_file" >&2) &'
wait_new = '"$timeout_bin" "$deadline" "$@" >"$log_file" 2>&1 &'
if t.count(wait_old) != 1:
    raise SystemExit("wait timeout line not unique in scratch gate")
p.write_text(t.replace(wait_old, wait_new, 1))
PY
chmod +x "$DL_GATE"
cat > "$TMP/fake-timeout" <<'FAKE'
#!/usr/bin/env bash
printf '%s\n' "$1" > "${FAKE_TIMEOUT_RECORD:?}"
shift
exec "$@"
FAKE
chmod +x "$TMP/fake-timeout"
mkdir -p "$TMP/dl-bin"
cat > "$TMP/dl-bin/pgrep" <<'PGREP'
#!/usr/bin/env bash
exit 1
PGREP
chmod +x "$TMP/dl-bin/pgrep"

RC_DL_DEF=0
FAKE_TIMEOUT_RECORD="$TMP/deadline-default.secs" PATH="$TMP/dl-bin:$PATH" \
  "$DL_GATE" xai --cap 2 --log "$TMP/deadline-default.log" --wait -- sleep 0 \
  >"$TMP/deadline-default.out" 2>"$TMP/deadline-default.err" || RC_DL_DEF=$?
DEF_SECS=$(cat "$TMP/deadline-default.secs" 2>/dev/null || true)
if [ "$RC_DL_DEF" -eq 0 ] && [ "$DEF_SECS" = "1800" ]; then
  pass "default deadline is 1800"
else
  fail "expected recorded timeout 1800, rc=$RC_DL_DEF secs=[$DEF_SECS] err=[$(cat "$TMP/deadline-default.err")]"
fi

RC_DL_HON=0
FAKE_TIMEOUT_RECORD="$TMP/deadline-honoured.secs" PATH="$TMP/dl-bin:$PATH" \
  "$DL_GATE" xai --cap 2 --deadline 3600 --log "$TMP/deadline-honoured.log" --wait -- sleep 0 \
  >"$TMP/deadline-honoured.out" 2>"$TMP/deadline-honoured.err" || RC_DL_HON=$?
HON_SECS=$(cat "$TMP/deadline-honoured.secs" 2>/dev/null || true)
if [ "$RC_DL_HON" -eq 0 ] && [ "$HON_SECS" = "3600" ]; then
  pass "passed --deadline 3600 is honoured"
else
  fail "expected recorded timeout 3600, rc=$RC_DL_HON secs=[$HON_SECS] err=[$(cat "$TMP/deadline-honoured.err")]"
fi

RC_DL_LO=0
ERR_DL_LO=$("$GATE" xai --deadline 299 --log "$TMP/deadline-lo.log" -- true 2>&1) || RC_DL_LO=$?
if [ "$RC_DL_LO" -eq 2 ] && grep -q -- "--deadline" <<<"$ERR_DL_LO"; then
  pass "--deadline 299 is refused by name"
else
  fail "expected exit 2 naming --deadline for 299, got $RC_DL_LO: $ERR_DL_LO"
fi

RC_DL_HI=0
ERR_DL_HI=$("$GATE" xai --deadline 7201 --log "$TMP/deadline-hi.log" -- true 2>&1) || RC_DL_HI=$?
if [ "$RC_DL_HI" -eq 2 ] && grep -q -- "--deadline" <<<"$ERR_DL_HI"; then
  pass "--deadline 7201 is refused by name"
else
  fail "expected exit 2 naming --deadline for 7201, got $RC_DL_HI: $ERR_DL_HI"
fi

RC_DL_NI=0
ERR_DL_NI=$("$GATE" xai --deadline nope --log "$TMP/deadline-ni.log" -- true 2>&1) || RC_DL_NI=$?
if [ "$RC_DL_NI" -eq 2 ] && grep -q -- "--deadline" <<<"$ERR_DL_NI"; then
  pass "non-integer --deadline is refused by name"
else
  fail "expected exit 2 naming --deadline for non-integer, got $RC_DL_NI: $ERR_DL_NI"
fi

RC_DL_BIG=0
ERR_DL_BIG=$("$GATE" xai --deadline 99999999999999999999 --log "$TMP/deadline-big.log" -- true 2>&1) || RC_DL_BIG=$?
if [ "$RC_DL_BIG" -eq 2 ] && grep -q -- "--deadline" <<<"$ERR_DL_BIG"; then
  pass "--deadline 99999999999999999999 is refused by name"
else
  fail "expected exit 2 naming --deadline for 20-digit value, got $RC_DL_BIG: $ERR_DL_BIG"
fi

RC_DL_LZ300=0
FAKE_TIMEOUT_RECORD="$TMP/deadline-lz300.secs" PATH="$TMP/dl-bin:$PATH" \
  "$DL_GATE" xai --cap 2 --deadline 0300 --log "$TMP/deadline-lz300.log" --wait -- sleep 0 \
  >"$TMP/deadline-lz300.out" 2>"$TMP/deadline-lz300.err" || RC_DL_LZ300=$?
LZ300_SECS=$(cat "$TMP/deadline-lz300.secs" 2>/dev/null || true)
if [ "$RC_DL_LZ300" -eq 0 ] && [ "$LZ300_SECS" = "300" ]; then
  pass "--deadline 0300 is accepted and forwarded as 300"
else
  fail "expected recorded timeout 300, rc=$RC_DL_LZ300 secs=[$LZ300_SECS] err=[$(cat "$TMP/deadline-lz300.err")]"
fi

RC_DL_LZ800=0
FAKE_TIMEOUT_RECORD="$TMP/deadline-lz800.secs" PATH="$TMP/dl-bin:$PATH" \
  "$DL_GATE" xai --cap 2 --deadline 0800 --log "$TMP/deadline-lz800.log" --wait -- sleep 0 \
  >"$TMP/deadline-lz800.out" 2>"$TMP/deadline-lz800.err" || RC_DL_LZ800=$?
LZ800_SECS=$(cat "$TMP/deadline-lz800.secs" 2>/dev/null || true)
if [ "$RC_DL_LZ800" -eq 0 ] && [ "$LZ800_SECS" = "800" ]; then
  pass "--deadline 0800 is accepted and forwarded as 800"
else
  fail "expected recorded timeout 800, rc=$RC_DL_LZ800 secs=[$LZ800_SECS] err=[$(cat "$TMP/deadline-lz800.err")]"
fi

RC_DL_LZLONG=0
FAKE_TIMEOUT_RECORD="$TMP/deadline-lzlong.secs" PATH="$TMP/dl-bin:$PATH" \
  "$DL_GATE" xai --cap 2 --deadline 00000300 --log "$TMP/deadline-lzlong.log" --wait -- sleep 0 \
  >"$TMP/deadline-lzlong.out" 2>"$TMP/deadline-lzlong.err" || RC_DL_LZLONG=$?
LZLONG_SECS=$(cat "$TMP/deadline-lzlong.secs" 2>/dev/null || true)
if [ "$RC_DL_LZLONG" -eq 0 ] && [ "$LZLONG_SECS" = "300" ]; then
  pass "--deadline 00000300 is accepted and forwarded as 300"
else
  fail "expected recorded timeout 300, rc=$RC_DL_LZLONG secs=[$LZLONG_SECS] err=[$(cat "$TMP/deadline-lzlong.err")]"
fi

RC_DL_ZERO4=0
ERR_DL_ZERO4=$("$GATE" xai --deadline 0000 --log "$TMP/deadline-zero4.log" -- true 2>&1) || RC_DL_ZERO4=$?
if [ "$RC_DL_ZERO4" -eq 2 ] && grep -q -- "--deadline" <<<"$ERR_DL_ZERO4"; then
  pass "--deadline 0000 is refused by name"
else
  fail "expected exit 2 naming --deadline for 0000, got $RC_DL_ZERO4: $ERR_DL_ZERO4"
fi

RC_DL_ZERO=0
ERR_DL_ZERO=$("$GATE" xai --deadline 0 --log "$TMP/deadline-zero.log" -- true 2>&1) || RC_DL_ZERO=$?
if [ "$RC_DL_ZERO" -eq 2 ] && grep -q -- "--deadline" <<<"$ERR_DL_ZERO"; then
  pass "--deadline 0 is refused by name"
else
  fail "expected exit 2 naming --deadline for 0, got $RC_DL_ZERO: $ERR_DL_ZERO"
fi

RC_DL_LZHI=0
ERR_DL_LZHI=$("$GATE" xai --deadline 07201 --log "$TMP/deadline-lzhi.log" -- true 2>&1) || RC_DL_LZHI=$?
if [ "$RC_DL_LZHI" -eq 2 ] && grep -q -- "--deadline" <<<"$ERR_DL_LZHI"; then
  pass "--deadline 07201 is refused by name"
else
  fail "expected exit 2 naming --deadline for 07201, got $RC_DL_LZHI: $ERR_DL_LZHI"
fi

RC_DL_I64=0
ERR_DL_I64=$("$GATE" xai --deadline 9223372036854775808 --log "$TMP/deadline-i64.log" -- true 2>&1) || RC_DL_I64=$?
if [ "$RC_DL_I64" -eq 2 ] && grep -q -- "--deadline" <<<"$ERR_DL_I64"; then
  pass "--deadline 9223372036854775808 is refused by name"
else
  fail "expected exit 2 naming --deadline for 2^63, got $RC_DL_I64: $ERR_DL_I64"
fi

# 20. The detached path (no --wait) forwards --deadline to the timeout it runs
# under, and its default is 1800. Same scratch gate and recording timeout as
# case 19; the scratch gate's detach helper is copied beside it. The detached
# child records after the gate returns, so each read waits (bounded) for it.
mkdir -p "$TMP/lib"
cp "$HERE/scripts/lib/detach-session.sh" "$TMP/lib/detach-session.sh"
chmod +x "$TMP/lib/detach-session.sh"

wait_for_record() {
  local path="$1"
  local i
  for i in $(seq 1 50); do
    if [ -s "$path" ]; then
      return 0
    fi
    sleep 0.1
  done
  return 1
}

RC_DL_DET=0
OUT_DL_DET=$(FAKE_TIMEOUT_RECORD="$TMP/deadline-detached.secs" PATH="$TMP/dl-bin:$PATH" \
  "$DL_GATE" xai --cap 2 --deadline 3600 --log "$TMP/deadline-detached.log" -- sleep 0 \
  2>"$TMP/deadline-detached.err") || RC_DL_DET=$?
DET_SECS=""
if wait_for_record "$TMP/deadline-detached.secs"; then
  DET_SECS=$(cat "$TMP/deadline-detached.secs")
fi
if [ "$RC_DL_DET" -eq 0 ] && [ "$DET_SECS" = "3600" ]; then
  pass "detached --deadline 3600 is forwarded as 3600"
else
  fail "expected detached recorded timeout 3600, rc=$RC_DL_DET secs=[$DET_SECS] out=[$OUT_DL_DET] err=[$(cat "$TMP/deadline-detached.err")] log=[$(cat "$TMP/deadline-detached.log" 2>/dev/null)]"
fi

RC_DL_DETDEF=0
OUT_DL_DETDEF=$(FAKE_TIMEOUT_RECORD="$TMP/deadline-detached-default.secs" PATH="$TMP/dl-bin:$PATH" \
  "$DL_GATE" xai --cap 2 --log "$TMP/deadline-detached-default.log" -- sleep 0 \
  2>"$TMP/deadline-detached-default.err") || RC_DL_DETDEF=$?
DETDEF_SECS=""
if wait_for_record "$TMP/deadline-detached-default.secs"; then
  DETDEF_SECS=$(cat "$TMP/deadline-detached-default.secs")
fi
if [ "$RC_DL_DETDEF" -eq 0 ] && [ "$DETDEF_SECS" = "1800" ]; then
  pass "detached default deadline is 1800"
else
  fail "expected detached recorded timeout 1800, rc=$RC_DL_DETDEF secs=[$DETDEF_SECS] out=[$OUT_DL_DETDEF] err=[$(cat "$TMP/deadline-detached-default.err")] log=[$(cat "$TMP/deadline-detached-default.log" 2>/dev/null)]"
fi

# 21. --drop-tool-updates
run_drop_update_tests

if [ "$FAILURES" -eq 0 ]; then
  echo "ALL TESTS PASSED"
  exit 0
else
  echo "$FAILURES test(s) failed"
  exit 1
fi
