#!/usr/bin/env bash
# scripts/mcp-json-rail.sh — exit 1 if .mcp.json exists in target worktree, else exit 0
set -euo pipefail

TARGET="${1-.}"

if [ ! -d "$TARGET" ]; then
  echo "mcp-json-rail: target directory does not exist: $TARGET" >&2
  exit 2
fi

if [ ! -r "$TARGET" ] || [ ! -x "$TARGET" ]; then
  echo "mcp-json-rail: target directory cannot be inspected: $TARGET" >&2
  exit 2
fi

if [ -e "$TARGET/.mcp.json" ] || [ -L "$TARGET/.mcp.json" ]; then
  echo "refusing worktree carrying .mcp.json: $TARGET/.mcp.json is present" >&2
  exit 1
fi

exit 0
