#!/usr/bin/env bash
# test-mcp-json-rail.sh — exercises scripts/mcp-json-rail.sh both branches
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RAIL="$HERE/scripts/mcp-json-rail.sh"
TMP="$(mktemp -d /tmp/test-mcp-rail.XXXXXX)"
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT

FAILURES=0
pass() { echo "PASS: $1"; }
fail() { echo "FAIL: $1"; FAILURES=$((FAILURES + 1)); }

# 1. Clean worktree (no .mcp.json) -> exit 0
CLEAN_DIR="$TMP/clean"
mkdir -p "$CLEAN_DIR"
if "$RAIL" "$CLEAN_DIR"; then
  pass "clean worktree exits 0"
else
  fail "clean worktree exited non-zero"
fi

# 2. Worktree with .mcp.json -> exit 1 with one-line reason
DIRTY_DIR="$TMP/dirty"
mkdir -p "$DIRTY_DIR"
touch "$DIRTY_DIR/.mcp.json"
OUT="$("$RAIL" "$DIRTY_DIR" 2>&1 || true)"
RC=0
"$RAIL" "$DIRTY_DIR" >/dev/null 2>&1 || RC=$?
if [ "$RC" -eq 1 ]; then
  pass "worktree with .mcp.json exits 1"
else
  fail "expected exit 1, got $RC"
fi

if grep -qi "refusing worktree carrying .mcp.json" <<<"$OUT"; then
  pass "prints one-line refusal reason"
else
  fail "missing refusal reason: $OUT"
fi

# 3. Worktree with symlink .mcp.json (even dangling) -> exit 1
SYMLINK_DIR="$TMP/symlink"
mkdir -p "$SYMLINK_DIR"
ln -s "/nonexistent/path" "$SYMLINK_DIR/.mcp.json"
RC=0
"$RAIL" "$SYMLINK_DIR" >/dev/null 2>&1 || RC=$?
if [ "$RC" -eq 1 ]; then
  pass "worktree with dangling .mcp.json symlink exits 1"
else
  fail "expected exit 1 for symlink, got $RC"
fi

# 4. Default argument (cwd)
(
  cd "$CLEAN_DIR"
  if "$RAIL"; then
    pass "default argument uses cwd (clean -> exit 0)"
  else
    fail "default argument exited non-zero on clean dir"
  fi
)

(
  cd "$DIRTY_DIR"
  RC=0
  "$RAIL" >/dev/null 2>&1 || RC=$?
  if [ "$RC" -eq 1 ]; then
    pass "default argument uses cwd (dirty -> exit 1)"
  else
    fail "default argument exited $RC on dirty dir"
  fi
)

# 5. Non-existent directory -> exit 2
RC=0
"$RAIL" "$TMP/nonexistent" >/dev/null 2>&1 || RC=$?
if [ "$RC" -eq 2 ]; then
  pass "nonexistent directory exits 2"
else
  fail "expected exit 2 for nonexistent dir, got $RC"
fi

# 6. Explicit empty argument is an error, never an implicit cwd fallback
RC=0
"$RAIL" "" >/dev/null 2>&1 || RC=$?
if [ "$RC" -eq 2 ]; then
  pass "empty target argument exits 2"
else
  fail "expected exit 2 for empty target, got $RC"
fi

# 7. An unreadable/untraversable target cannot be reported clean
DENIED_DIR="$TMP/denied"
mkdir -p "$DENIED_DIR"
touch "$DENIED_DIR/.mcp.json"
chmod 000 "$DENIED_DIR"
RC=0
"$RAIL" "$DENIED_DIR" >/dev/null 2>&1 || RC=$?
chmod 700 "$DENIED_DIR"
if [ "$RC" -eq 2 ]; then
  pass "uninspectable target exits 2"
else
  fail "expected exit 2 for uninspectable target, got $RC"
fi

if [ "$FAILURES" -eq 0 ]; then
  echo "ALL TESTS PASSED"
  exit 0
else
  echo "$FAILURES test(s) failed"
  exit 1
fi
