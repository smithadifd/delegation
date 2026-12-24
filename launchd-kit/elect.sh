#!/usr/bin/env bash
# elect.sh — serialize Discord ping, then emit validated ask-file content.
#
# DH7: notify call completes → verify/log 204 or failure → Ask content emitted.
# A non-204 prints the failure and still emits the Ask (D2): stalling the
# election is worse than a missed ping. Validation failures fail closed with
# no endpoint contact.
#
# DI11: before notify, refuse a ROW + QUESTION-ID pair that already has an
# ask in this scratch or a predecessor scratch passed via --inherit. Tokens:
# elect_reply_exists (print the reply path) and elect_duplicate_open_ask
# (print the open ask path). Asks without both fields keep today's behaviour.
#
# Usage:
#   elect.sh --scratch <seat-scratch-root> [--inherit <dir>] <ask-file> \
#            [--why ...] [--effort ...] [--default ...] [--source ...]
#
# The native AskUserQuestion / OMP ask is invoked by the seat AFTER this
# helper returns. This script never opens a native Ask. It reuses
# notify-owner.sh — no second notification transport.
#
# Exit codes:
#   0  ask content emitted (ping 204 or ping failed-and-printed)
#   2  usage / ask-file validation failed / duplicate election refused
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NEEDS="$HERE/notify-owner.sh"

ASK_FILE=""
SCRATCH_ROOT="${ROLL_SCRATCH:-}"
NA_FLAGS=()
INHERIT_DIRS=()

_el_endflags=0
while (( $# )); do
  if (( _el_endflags )); then
    if [[ -z "$ASK_FILE" ]]; then ASK_FILE="$1"; else
      echo "elect: extra argument after ask-file" >&2
      exit 2
    fi
    shift; continue
  fi
  case "$1" in
    --scratch)
      [[ $# -ge 2 ]] || { echo "elect: --scratch requires a value" >&2; exit 2; }
      SCRATCH_ROOT="$2"; shift 2 ;;
    --scratch=*)
      SCRATCH_ROOT="${1#--scratch=}"; shift ;;
    --inherit)
      [[ $# -ge 2 ]] || { echo "elect: --inherit requires a value" >&2; exit 2; }
      INHERIT_DIRS+=("$2"); shift 2 ;;
    --inherit=*)
      INHERIT_DIRS+=("${1#--inherit=}"); shift ;;
    --why|--effort|--default|--source)
      [[ $# -ge 2 ]] || { echo "elect: $1 requires a value" >&2; exit 2; }
      NA_FLAGS+=("$1" "$2"); shift 2 ;;
    --why=*|--effort=*|--default=*|--source=*)
      NA_FLAGS+=("$1"); shift ;;
    -h|--help)
      sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    --) _el_endflags=1; shift ;;
    -*)
      echo "elect: unknown flag $1" >&2; exit 2 ;;
    *)
      if [[ -z "$ASK_FILE" ]]; then ASK_FILE="$1"; shift
      else echo "elect: extra argument: $1" >&2; exit 2
      fi ;;
  esac
done
unset _el_endflags

if [[ -z "$ASK_FILE" ]]; then
  echo "elect: no ask-file given — usage: elect.sh --scratch <seat-scratch-root> [--inherit <dir>] <ask-file> [--why ...] [--effort ...] [--default ...] [--source ...]" >&2
  exit 2
fi
if [[ -z "$SCRATCH_ROOT" ]]; then
  echo "elect: seat scratch root required (--scratch or ROLL_SCRATCH)" >&2
  exit 2
fi

# Open through the caller-declared seat scratch root exactly once. Python is
# used because POSIX shell cannot express O_NOFOLLOW + openat + fstat. The
# trailing sentinel prevents command substitution from stripping source
# newlines; after this block, only ASK_CONTENT is used.
SNAPSHOT=""
if ! SNAPSHOT="$(python3 - "$SCRATCH_ROOT" "$ASK_FILE" <<'PY'
import errno
import os
import stat
import sys

root_arg, ask_arg = sys.argv[1:]
nofollow = getattr(os, "O_NOFOLLOW", None)
directory = getattr(os, "O_DIRECTORY", None)
if nofollow is None or directory is None:
    print("elect: no-follow file-open primitives unavailable", file=sys.stderr)
    raise SystemExit(2)

def refuse(message):
    print("elect: " + message, file=sys.stderr)
    raise SystemExit(2)

def check_directory(fd, label):
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode):
        refuse(label + " is not a directory")
    if info.st_uid != os.getuid():
        refuse(label + " is not owned by the invoking uid")
    if stat.S_IMODE(info.st_mode) & 0o022:
        refuse(label + " has unsafe mode")

root = os.path.abspath(root_arg)
ask = os.path.abspath(ask_arg)
relative = os.path.relpath(ask, root)
if relative == os.pardir or relative.startswith(os.pardir + os.sep) or os.path.isabs(relative):
    refuse("ask-file is outside the allowed seat scratch root")
parts = relative.split(os.sep)
if relative in ("", ".") or any(part in ("", ".", os.pardir) for part in parts):
    refuse("ask-file is outside the allowed seat scratch root")

dir_flags = os.O_RDONLY | nofollow | directory | getattr(os, "O_CLOEXEC", 0)
file_flags = os.O_RDONLY | nofollow | getattr(os, "O_CLOEXEC", 0)
opened = []
try:
    try:
        root_fd = os.open(root, dir_flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EMLINK):
            refuse("allowed seat scratch root is a symlink")
        refuse("allowed seat scratch root cannot be opened")
    opened.append(root_fd)
    check_directory(root_fd, "allowed seat scratch root")

    for part in parts[:-1]:
        try:
            next_fd = os.open(part, dir_flags, dir_fd=opened[-1])
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EMLINK, errno.ENOTDIR):
                refuse("ask-file parent path contains a symlink or non-directory")
            refuse("ask-file parent path cannot be opened")
        opened.append(next_fd)
        check_directory(next_fd, "ask-file parent directory")

    try:
        ask_fd = os.open(parts[-1], file_flags, dir_fd=opened[-1])
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EMLINK):
            refuse("ask-file is a symlink — refusing (unsafe)")
        if exc.errno == errno.ENOENT:
            refuse("ask-file missing")
        if exc.errno in (errno.EACCES, errno.EPERM):
            refuse("ask-file unreadable")
        refuse("ask-file cannot be opened")
    opened.append(ask_fd)
    info = os.fstat(ask_fd)
    mode = stat.S_IMODE(info.st_mode)
    if not stat.S_ISREG(info.st_mode):
        refuse("ask-file is not a regular file — refusing (unsafe)")
    if info.st_uid != os.getuid():
        refuse("ask-file is not owned by the invoking uid — refusing (unsafe)")
    if not mode & stat.S_IRUSR:
        refuse("ask-file unreadable")
    if mode & 0o022:
        refuse("ask-file has unsafe mode — group/other write is refused")

    chunks = []
    while True:
        chunk = os.read(ask_fd, 65536)
        if not chunk:
            break
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        refuse("ask-file is empty — refusing")
    if b"\0" in data:
        refuse("ask-file contains a NUL byte — refusing")
    if not any(line.strip() for line in data.splitlines()):
        refuse("ask-file has no non-empty line — refusing")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.write(b"\x1e")
finally:
    for fd in reversed(opened):
        os.close(fd)
PY
)"; then
  exit 2
fi
ASK_CONTENT="${SNAPSHOT%?}"
unset SNAPSHOT
# Duplicate-election check runs after the snapshot and before notify so a
# successor cannot ping the same ROW + QUESTION-ID again. Legacy asks that
# lack both fields skip this block (exit 0 from the helper).
ELECT_ASK_CONTENT="$ASK_CONTENT" python3 - "$ASK_FILE" "$SCRATCH_ROOT" \
  ${INHERIT_DIRS[@]+"${INHERIT_DIRS[@]}"} <<'PY' || exit $?
import os
import re
import stat
import sys

ASK_RE = re.compile(r"^ask-([0-9]+)\.md$")

current_ask = sys.argv[1]
scratch = sys.argv[2]
inherit = sys.argv[3:]
content = os.environ.get("ELECT_ASK_CONTENT", "")

def parse_identity(text):
    row = ""
    qid = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("ROW:") and not row:
            row = line[4:].strip()
        elif line.startswith("QUESTION-ID:") and not qid:
            qid = line[12:].strip()
    return row, qid

row, qid = parse_identity(content)
if not row or not qid:
    raise SystemExit(0)

def refuse(token, path):
    print("elect: " + token, file=sys.stderr)
    print(path, file=sys.stderr)
    raise SystemExit(2)

def read_nofollow(path):
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    flags = os.O_RDONLY | nofollow | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        data = b"".join(chunks)
        if b"\0" in data:
            return None
        return data.decode("utf-8", "replace")
    except OSError:
        return None
    finally:
        os.close(fd)

def reply_for(ask_path, number):
    reply = os.path.join(os.path.dirname(ask_path), "reply-%s.md" % number)
    try:
        info = os.lstat(reply)
    except OSError:
        return None
    if stat.S_ISREG(info.st_mode):
        return os.path.abspath(reply)
    return None

def is_current(path):
    try:
        return os.path.samefile(path, current_ask)
    except OSError:
        return os.path.abspath(path) == os.path.abspath(current_ask)

reply_hit = None
open_hit = None
for directory in [scratch, *inherit]:
    if not directory:
        continue
    try:
        info = os.lstat(directory)
    except OSError:
        continue
    if not stat.S_ISDIR(info.st_mode):
        continue
    try:
        names = os.listdir(directory)
    except OSError:
        continue
    for name in names:
        match = ASK_RE.match(name)
        if not match:
            continue
        ask_path = os.path.join(directory, name)
        if is_current(ask_path):
            continue
        data = read_nofollow(ask_path)
        if data is None:
            continue
        found_row, found_qid = parse_identity(data)
        if found_row != row or found_qid != qid:
            continue
        reply = reply_for(ask_path, match.group(1))
        if reply is not None:
            if reply_hit is None:
                reply_hit = reply
        elif open_hit is None:
            open_hit = os.path.abspath(ask_path)

if reply_hit is not None:
    refuse("elect_reply_exists", reply_hit)
if open_hit is not None:
    refuse("elect_duplicate_open_ask", open_hit)
raise SystemExit(0)
PY


ASK_LINE=""
while IFS= read -r _line || [[ -n "$_line" ]]; do
  _trim="${_line#"${_line%%[![:space:]]*}"}"
  case "$_trim" in
    ROW:*|QUESTION-ID:*) continue ;;
  esac
  if [[ -n "$_trim" ]]; then ASK_LINE="$_trim"; break; fi
done <<< "$ASK_CONTENT"
unset _line _trim

echo "elect: notify begin"
NOTIFY_RC=0
NOTIFY_OUTPUT="$(
  printf '%s' "$ASK_CONTENT" |
    bash "$NEEDS" ${NA_FLAGS[@]+"${NA_FLAGS[@]}"} -- "$ASK_LINE" 2>&1
)" || NOTIFY_RC=$?
if [[ -n "$NOTIFY_OUTPUT" ]]; then
  printf '%s\n' "$NOTIFY_OUTPUT"
fi

NOTIFY_STATUS=""
NOTIFY_STATUS_COUNT=0
while IFS= read -r _notify_line; do
  if [[ "$_notify_line" =~ ^discord-notify:\ ok\ \(([0-9][0-9][0-9])\)$ ]]; then
    NOTIFY_STATUS="${BASH_REMATCH[1]}"
    NOTIFY_STATUS_COUNT=$((NOTIFY_STATUS_COUNT + 1))
  elif [[ "$_notify_line" =~ ^discord-notify:\ HTTP\ ([0-9][0-9][0-9])$ ]]; then
    NOTIFY_STATUS="${BASH_REMATCH[1]}"
    NOTIFY_STATUS_COUNT=$((NOTIFY_STATUS_COUNT + 1))
  fi
done <<< "$NOTIFY_OUTPUT"
unset _notify_line NOTIFY_OUTPUT

if [[ $NOTIFY_RC -eq 0 && $NOTIFY_STATUS_COUNT -eq 1 && "$NOTIFY_STATUS" == 204 ]]; then
  echo "elect: notify 204"
elif [[ $NOTIFY_STATUS_COUNT -eq 1 ]]; then
  echo "elect: notify failed (HTTP $NOTIFY_STATUS, exit $NOTIFY_RC) — still emitting ask"
else
  echo "elect: notify failed (status unavailable, exit $NOTIFY_RC) — still emitting ask"
fi

echo "elect: ask begin"
printf '%s' "$ASK_CONTENT"
[[ "$ASK_CONTENT" == *$'\n' ]] || echo
echo "elect: ask end"
exit 0
