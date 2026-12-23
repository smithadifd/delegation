#!/usr/bin/env bash
# Isolated fixtures for watcher_process_matches. Extracts the function from
# scripts/launch-seat.sh; never launches cmux, never signals a pid this
# process did not start.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAUNCH="$HERE/scripts/launch-seat.sh"
ONLY="${1-}"

TMP="$(mktemp -d "${TMPDIR:-/tmp}/test-watcher-process-matches.XXXXXX")"
CHILD=""
cleanup() {
  local result=$?
  if [ -n "${CHILD:-}" ]; then
    kill "$CHILD" 2>/dev/null || true
    wait "$CHILD" 2>/dev/null || true
  fi
  if ! rm -r -- "$TMP"; then
    printf 'Failed to remove test scratch directory: %s\n' "$TMP" >&2 || :
  fi
  exit "$result"
}
trap cleanup EXIT

FAILURES=0
pass() { printf 'PASS: %s\n' "$1"; }
fail() { printf 'FAIL: %s\n' "$1"; FAILURES=$((FAILURES + 1)); }
assert_rc() {
  local want="$1" got="$2" label="$3"
  if [ "$want" -eq "$got" ]; then
    pass "$label"
  else
    fail "$label (wanted $want, got $got)"
  fi
}

# Extracts watcher_pid_file_inode, watcher_process_matches and
# cleanup_watch_scratch_if_unowned as a block: the production two-/
# three-arg path runs through all three, not watcher_process_matches alone.
eval "$(awk '
  /^(watcher_pid_file_inode|watcher_process_matches|cleanup_watch_scratch_if_unowned)\(\)/ { keep = 1 }
  keep { print }
  keep && /^}/ { keep = 0 }
' "$LAUNCH")"

CHILD_PID_FILE="$TMP/child.pid"
CHILD_DEAD_FILE="$TMP/child.dead"
FAKE_PS="$TMP/ps"
cat >"$FAKE_PS" <<'FAKE'
#!/usr/bin/env bash
# Emulate `ps -ww -p PID -o command=`. Live identity comes from files this
# test owns; never probes or signals any other pid.
if [ "$#" -eq 5 ] && [ "$1" = -ww ] && [ "$2" = -p ] && [ "$4" = -o ] && [ "$5" = command= ]; then
  pid=$3
  live=$(cat "$CHILD_PID_FILE" 2>/dev/null || true)
  if [ -n "$live" ] && [ "$pid" = "$live" ] && [ ! -f "$CHILD_DEAD_FILE" ]; then
    printf '%s\n' "${WATCHER_PS_CMD:-/tmp/launch-seat.sh watch --fixture}"
    exit 0
  fi
fi
exit 1
FAKE
chmod +x "$FAKE_PS"
export LAUNCH_SEAT_PS="$FAKE_PS" CHILD_PID_FILE CHILD_DEAD_FILE

sleep 30 &
CHILD=$!
printf '%s\n' "$CHILD" >"$CHILD_PID_FILE"

pid_inode() {
  local value
  # GNU stat first: there `stat -f` is filesystem status and `%i` would print a
  # filesystem id, not the file's inode. BSD stat rejects -c and falls through.
  if value=$(stat -c %i "$1" 2>/dev/null); then
    printf '%s\n' "$value"
    return 0
  fi
  stat -f %i "$1"
}

write_pid_file() {
  printf '%s\n' "$1" >"$2"
}

should_run() {
  [ -z "$ONLY" ] || [ "$ONLY" = "$1" ]
}

call_match() {
  local rc=0
  watcher_process_matches "$@" || rc=$?
  printf '%s\n' "$rc"
}

if should_run test_exact_match; then
  pid_file="$TMP/exact.pid"
  write_pid_file "$CHILD" "$pid_file"
  inode=$(pid_inode "$pid_file")
  rc=$(call_match "$CHILD" "$pid_file" "$inode")
  assert_rc 0 "$rc" "test_exact_match"
fi

if should_run test_recorded_pid_differs; then
  pid_file="$TMP/differs.pid"
  write_pid_file "999999" "$pid_file"
  inode=$(pid_inode "$pid_file")
  rc=$(call_match "$CHILD" "$pid_file" "$inode")
  assert_rc 1 "$rc" "test_recorded_pid_differs"
fi

if should_run test_pid_file_missing; then
  missing="$TMP/no-such-watcher.pid"
  rc=$(call_match "$CHILD" "$missing")
  assert_rc 1 "$rc" "test_pid_file_missing"
  # Same predicate also refuses a symlink even when the target is a live match
  # — deleting `[ -f && ! -L ]` would accept the symlink.
  real="$TMP/symlink-target.pid"
  link="$TMP/symlink.pid"
  write_pid_file "$CHILD" "$real"
  ln -s "$real" "$link"
  inode=$(pid_inode "$link")
  rc=$(call_match "$CHILD" "$link" "$inode")
  assert_rc 1 "$rc" "test_pid_file_missing (symlink is not a regular pid-file)"
fi

if should_run test_pid_file_inode_changed; then
  pid_file="$TMP/inode.pid"
  write_pid_file "$CHILD" "$pid_file"
  orig_inode=$(pid_inode "$pid_file")
  write_pid_file "$CHILD" "$TMP/inode-replacement.pid"
  mv -f "$TMP/inode-replacement.pid" "$pid_file"
  new_inode=$(pid_inode "$pid_file")
  if [ "$orig_inode" = "$new_inode" ]; then
    fail "test_pid_file_inode_changed (replacement kept inode $orig_inode)"
  else
    rc=$(call_match "$CHILD" "$pid_file" "$orig_inode")
    assert_rc 1 "$rc" "test_pid_file_inode_changed"
  fi
fi

if should_run test_command_identity_mismatch; then
  pid_file="$TMP/cmd.pid"
  write_pid_file "$CHILD" "$pid_file"
  inode=$(pid_inode "$pid_file")
  rc=$(WATCHER_PS_CMD='sleep 30' call_match "$CHILD" "$pid_file" "$inode")
  assert_rc 1 "$rc" "test_command_identity_mismatch"
fi

if should_run test_missing_expected_inode; then
  # Legacy state / a call site that forgot to wire $3: no recorded inode at
  # all (not even a wrong one). Must refuse, never silently accept.
  pid_file="$TMP/no-inode.pid"
  write_pid_file "$CHILD" "$pid_file"
  rc=$(call_match "$CHILD" "$pid_file")
  assert_rc 1 "$rc" "test_missing_expected_inode"
fi

# --- production two-/three-arg path: cleanup_watch_scratch_if_unowned ---
# This drives the real call site (scripts/launch-seat.sh:cleanup_watch_scratch_if_unowned)
# end to end, through watcher_pid_file_inode's sibling-file read, not a
# direct $3 call. Deleting the `-n` gate in watcher_process_matches, or
# dropping $3 at that call site, turns this RED because a same-content
# pid-file replacement would then be (wrongly) treated as still-owned and
# cleanup would leave the stale scratch in place (rc=1) instead of reaping
# it (rc=0).
if should_run test_cleanup_rejects_replaced_pid_file; then
  scratch="$TMP/cleanup-replaced"
  mkdir -p "$scratch"
  pid_file="$scratch/watcher.pid"
  write_pid_file "$CHILD" "$pid_file"
  orig_inode=$(pid_inode "$pid_file")
  printf '%s\n' "$orig_inode" >"$pid_file.inode"
  # Same pid, same bytes, new inode — exactly the swap the inode predicate
  # exists to catch.
  write_pid_file "$CHILD" "$scratch/replacement.pid"
  mv -f "$scratch/replacement.pid" "$pid_file"
  new_inode=$(pid_inode "$pid_file")
  if [ "$orig_inode" = "$new_inode" ]; then
    fail "test_cleanup_rejects_replaced_pid_file (replacement kept inode $orig_inode)"
  else
    rc=0
    cleanup_watch_scratch_if_unowned "$scratch" || rc=$?
    assert_rc 0 "$rc" "test_cleanup_rejects_replaced_pid_file"
    if [ -e "$pid_file" ]; then
      fail "test_cleanup_rejects_replaced_pid_file (stale pid-file not reaped)"
    else
      pass "test_cleanup_rejects_replaced_pid_file (stale pid-file reaped)"
    fi
  fi
fi

if should_run test_cleanup_keeps_matching_pid_file; then
  # Control for the above: an untouched pid-file (same inode as recorded)
  # is owned, so cleanup must leave it alone (rc=1, files untouched).
  scratch="$TMP/cleanup-matching"
  mkdir -p "$scratch"
  pid_file="$scratch/watcher.pid"
  write_pid_file "$CHILD" "$pid_file"
  inode=$(pid_inode "$pid_file")
  printf '%s\n' "$inode" >"$pid_file.inode"
  rc=0
  cleanup_watch_scratch_if_unowned "$scratch" || rc=$?
  assert_rc 1 "$rc" "test_cleanup_keeps_matching_pid_file"
  if [ -e "$pid_file" ]; then
    pass "test_cleanup_keeps_matching_pid_file (live pid-file kept)"
  else
    fail "test_cleanup_keeps_matching_pid_file (live pid-file wrongly reaped)"
  fi
fi

if should_run test_process_exited; then
  pid_file="$TMP/exited.pid"
  write_pid_file "$CHILD" "$pid_file"
  inode=$(pid_inode "$pid_file")
  kill "$CHILD"
  wait "$CHILD" 2>/dev/null || true
  : >"$CHILD_DEAD_FILE"
  CHILD=""
  rc=$(call_match "$(cat "$CHILD_PID_FILE")" "$pid_file" "$inode")
  assert_rc 1 "$rc" "test_process_exited"
fi

[ "$FAILURES" -eq 0 ] || exit 1
printf 'ALL TESTS PASSED\n'
