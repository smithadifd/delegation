# scripts/lib/lane-done.sh — atomic done-file publisher for lane EXIT traps.
# Sourced by lane launchers; expects $done_path to name the done file.
# The EXIT trap publishes the caller's exit status so wait-lane can report it.
write_done_file() {
  local rc=$? done_tmp
  trap - EXIT
  done_tmp=$(mktemp "${done_path}.tmp.XXXXXX" 2>/dev/null) || exit "$rc"
  if printf '%s\n' "$rc" > "$done_tmp" 2>/dev/null; then
    if ! mv -f "$done_tmp" "$done_path" 2>/dev/null; then
      rm -f "$done_tmp" || :
    fi
  else
    rm -f "$done_tmp" || :
  fi
  exit "$rc"
}
