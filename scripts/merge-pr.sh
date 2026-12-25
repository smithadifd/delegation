#!/usr/bin/env bash
# scripts/merge-pr.sh — squash-merge one pull request at a pinned head, through
# the review-gate entry scripts/merge_pr_gate.py. This script merges nothing
# itself and reads no review receipt: it checks its arguments, runs the entry
# once, reports the result and, after a confirmed merge, closes the named
# ledger items and names their review-finding records that are still open.
#
#   merge-pr.sh <PR URL> <full 40-hex lowercase sha> --items ID[,ID]
#               [--remediation=JOB[,JOB]] [--receipts DIR]
#
# What is checked before the merge (reviews, waivers, hardens, the round cap,
# CI, main's state, the base, the decisions proposals) is the entry's; see it
# and skills/_lib/review_gate. The entry reads the ledger LEDGER_DB names; this
# script sets no default for it. A waiver is a ledger grant and a harden needs a
# ledger child item; on the direct path a pull request body line does neither. A
# hardening_missing
# refusal is followed by one `merge-pr: hint: ...` stderr line naming
# scripts/merge_pr_harden_sources.py, which prints the recipe for the children.
#
# --items is required to merge: absent, it is passed on as absent and the entry
# refuses items_missing. --remediation=JOB[,JOB], at most once, is passed on
# unchanged; it names main's red jobs. --receipts DIR is accepted for older
# callers, warned about once and never read. --train always refuses
# train_merge_unsupported, without running the entry: merge each pull request
# on its own. Any other flag, a repeated flag, a flag with no value or a third
# positional is a usage error.
#
# The URL, the sha and each --items id are checked here, because the refusal log
# and the item closes use them. The --items value is one comma-separated list of
# row ids, each in scripts/row_item.py's row-id grammar: LABEL_RE as a full
# match, no `rm-` prefix in any case, and no round suffix (ROUND_END_RE or
# ROUND_FIX_RE anywhere in it). Nothing is trimmed. An empty element, a
# malformed id and an exact repeat refuse items_element_empty, items_id_invalid
# and items_id_duplicate. The entry's own id grammar is narrower (no `@` or
# `+`, at most 128 characters) and refuses the rest.
#
# The entry's stdout and stderr go to two private temp files. Its stderr is
# relayed to stderr first, in every outcome; its stdout reaches this script's
# stdout only for a confirmed merge, and otherwise goes to stderr. The outcomes:
#   - entry exit 0, and its stdout is zero or more `unrelated_update_accepted: `
#     lines followed by exactly `merge-pr: merged <url> head=<sha> squash` and a
#     newline: merged. stdout is relayed unchanged, the merge is logged, the
#     items are closed, the open finding records are named, and the exit is 0.
#   - entry exit 2: refused, this run merged nothing. The reason is the last non-blank
#     stderr line that does not start `merge-pr: ` (evaluator_failed when there
#     is none), printed as `merge-pr: refused: <reason>` and logged. Exit 2.
#   - anything else (exit 4 or 1, a signal, a missing interpreter, or exit 0
#     without that exact stdout): the outcome is unknown. Nothing is closed, no
#     merge is logged, nothing is retried, and the exit is 4. Read the pull
#     request's state; if it reads MERGED, do not rerun.
# A rerun after an exit 4 that did merge refuses merge_not_by_gate with exit 2;
# that refusal says nothing about whether an earlier run merged.
# The entry owns the merge call and its write-ahead intent in the ledger, so a
# rerun after any stop is judged by the entry. A stop after the merge and before
# the item closes leaves those items open; a rerun does not close them (close
# each with row-item.sh). A signal sent to this script ends it with the shell's
# own code, after relaying whatever the entry had written.
#
# Every refusal (`merge-pr: refused: ...`) is appended as one JSON line
# `{time, repo, pr, head, reason, stage}` to $MERGE_PR_REFUSAL_LOG, by default
# $HOME/.local/state/merge-pr/refusals.jsonl, and a confirmed merge as
# `{time, repo, pr, head, outcome: "merged"}`. repo is the URL's owner/repo,
# pr its number and head the pinned sha, each null until this run has
# validated it. stage is arguments, temp_files or entry. A line that cannot be
# written is dropped and no outcome or output changes.
#
# Items close only after a confirmed merge. For each id, in the order given,
# `row-item.sh close <id> --pr <url> --why "merged by merge-pr.sh at head
# <sha>"` runs with `--harness $LEDGER_HARNESS` (`merge-pr` when unset or empty)
# and `--agent merge-pr`. Merge never adds a PR link: the one PR-linked item was
# admitted before its first review. Each call gets 3 s, then its whole process
# group is killed. Every call prints one stderr line:
# `merge-pr: items: <verb> <id> (<status>)`, or a finding, items_loop_managed,
# items_write_failed or items_write_timeout, each failure ending with a
# `rerun: row-item.sh ...` hint (a written= or no-op status that comes with any
# stderr is items_write_failed); a missing row-item.sh prints
# items_helper_missing once and makes no call. No post-merge ledger outcome
# changes the exit code or stdout. The write ignores SIGINT.
#
# Last, after a confirmed merge only, each finding record that is still open is
# named; nothing closes it. A finding record of a ticket is a ledger item whose
# creation source is `<ticket>:harden:<finding id>`, linked or not. The tickets
# are the --items ids and the ticket linked to the pull request. One stderr
# line each:
# `merge-pr: open finding record: <record id> of ticket <ticket id>`.
# merge_pr_harden_sources.py open-records reads them through the gate's
# read-only reader, in its own session; after 10 s its whole process group is
# killed. A read that fails or runs out of time, or a linked ticket that cannot
# be looked up, prints one line starting
# `merge-pr: open finding records could not be listed`. The listing ignores
# SIGINT and SIGPIPE, writes nothing to the ledger, and changes neither the exit
# code, stdout nor the merge log.
#
# The decisions-shadow-v2 record is retired at this swap; recording stops here.
#
# The temp files are removed on every exit; one that cannot be made refuses
# temp_file_unavailable. After the entry has run, every write to stdout or
# stderr is made in a subshell that ignores SIGPIPE, its status ignored, so a
# closed pipe changes no exit code.
#
# Exit 0 merged; 2 this run merged nothing; 4 outcome not confirmed.
set -euo pipefail

usage() {
  echo "usage: merge-pr.sh <PR URL> <full sha> --items ID[,ID] [--remediation=JOB[,JOB]] [--receipts DIR]" >&2
}

# One stderr line that a closed pipe or descriptor cannot turn into another exit.
say() {
  ( trap '' PIPE; printf '%s\n' "$1" >&2 ) || true
}

refuse() {
  say "merge-pr: refused: $1"
  case "$1" in
    hardening_missing | hardening_missing:*)
      say "merge-pr: hint: each harden needs a ledger child; python3 -I $here/merge_pr_harden_sources.py $url $sha --items $items prints the recipe"
      ;;
  esac
  log_refusal refused "$1"
  exit 2
}

refusal_log="${MERGE_PR_REFUSAL_LOG:-${HOME:+$HOME/.local/state/merge-pr/refusals.jsonl}}"
# What the refusal log names: each is empty (logged as null) until this run
# has validated it, so a line never carries a guess. refusal_stage is
# arguments, temp_files or entry, set as each phase starts.
log_repo=""
log_pr=""
log_head=""
refusal_stage="arguments"

# log_refusal refused <reason> | log_refusal merged
# One JSON line per refusal, and one per confirmed merge so a retry pairs with
# its outcome. It only measures: a line that cannot be written (no HOME, an
# unwritable or non-directory parent, a path that is a directory, a symlink, a
# fifo with no reader, a full disk) is dropped, and no exit code, output or
# decision changes. The code is an argument, not a here-document, so a refusal
# with no usable TMPDIR still logs.
# The writer never shortens the log. It writes the whole record, looping on
# partial writes; on a failure it cannot finish past (a short write, an OSError
# such as EFBIG past a file-size limit) it stops and leaves the fragment. Before
# writing, it reads the log's last byte: if the log is not empty and does not
# end in a newline, an earlier writer left a torn tail, and this record is
# written after a newline so it starts on its own line. The trade-off: a torn
# fragment can remain as one unparseable line, but no other writer's record is
# ever lost, including one from a writer that skips the lock (an older copy of
# this code, say), which a rollback could have cut away. SIGXFSZ is ignored in
# the writer, so a file-size limit fails the write rather than killing it; the
# writer is a child process, so the signal could never reach this shell.
# Appenders take a non-blocking flock on the log and drop their line when it is
# busy. The log is opened read-write so the last byte can be read with pread on
# the same descriptor. Only a regular file is written.
REFUSAL_LOG_PY='import datetime, fcntl, json, os, re, signal, stat, sys
path, repo, pr, head, stage, outcome = sys.argv[1:7]
entry = {
    "time": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "repo": repo or None,
    "pr": int(pr) if re.fullmatch(r"[1-9][0-9]*", pr) else None,
    "head": head or None,
}
if outcome == "merged":
    entry["outcome"] = "merged"
else:
    entry["reason"] = sys.argv[7]
    entry["stage"] = stage
data = (json.dumps(entry, sort_keys=True) + "\n").encode("utf-8")
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
flags = os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
handle = os.open(path, flags, 0o600)
try:
    if not stat.S_ISREG(os.fstat(handle).st_mode):
        raise OSError("not a regular file")
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    # Nothing here ever shortens the log. A torn tail left by an earlier
    # writer is closed off with a newline, so this line starts on its own.
    size = os.fstat(handle).st_size
    if size and os.pread(handle, 1, size - 1) != b"\n":
        data = b"\n" + data
    done = 0
    while done < len(data):
        written = os.write(handle, data[done:])
        if written <= 0:
            raise OSError("short write")
        done += written
finally:
    os.close(handle)'
log_refusal() {
  [ -n "$refusal_log" ] || return 0
  python3 -I -c "$REFUSAL_LOG_PY" "$refusal_log" "$log_repo" "$log_pr" "$log_head" "$refusal_stage" "$@" </dev/null >/dev/null 2>&1 || true
}

# The --items grammar: scripts/row_item.py's LABEL_RE, ROUND_END_RE and
# ROUND_FIX_RE, its check_row_id `rm-` rule and validate's round check, copied
# verbatim; a parity test holds the two copies equal. The grammar is checked
# without importing row_item.py. It prints `ok`, or the one refusal reason for
# the first bad element.
ITEMS_GRAMMAR_PY='import re, sys
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}")
ROUND_END_RE = re.compile(r"-r[0-9]+(fix|reviewfix|cifix)\Z", re.IGNORECASE)
ROUND_FIX_RE = re.compile(r"-fix-r[0-9]+", re.IGNORECASE)
seen = set()
for position, element in enumerate(sys.argv[1].split(","), 1):
    if element == "":
        print("items_element_empty: %d" % position)
        raise SystemExit(1)
    if (not LABEL_RE.fullmatch(element) or element[:3].lower() == "rm-"
            or ROUND_END_RE.search(element) or ROUND_FIX_RE.search(element)):
        print("items_id_invalid: " + element)
        raise SystemExit(1)
    if element in seen:
        print("items_id_duplicate: " + element)
        raise SystemExit(1)
    seen.add(element)
print("ok")'

# The --items ledger write, run only after the merge is confirmed. Each
# row-item.sh call runs in its own session with a 3 s bound; on timeout the
# whole group (row_item.py and its scripts/ledger children) is killed, which
# is safe because every ledger batch is one transaction and every event has
# an idempotency key. Every outcome is one stderr line, and the runner always
# exits 0: nothing here can change merge-pr.sh's exit code.
ITEMS_WRITE_PY='import os, shlex, signal, subprocess, sys
signal.signal(signal.SIGINT, signal.SIG_IGN)
signal.signal(signal.SIGPIPE, signal.SIG_IGN)
BOUND = 3


def say(line):
    try:
        os.write(2, (line + "\n").encode("utf-8", "replace"))
    except BaseException:
        pass


def first_line(data):
    lines = data.decode("utf-8", "replace").splitlines()
    return (lines[0] if lines else "")[:300]


def call(helper, verb, item, rest, harness, hint):
    argv = ["bash", helper, verb, item, *rest, "--harness", harness, "--agent", "merge-pr"]
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=BOUND)
    except BaseException as exc:
        # A timeout, or anything else: the whole group goes, never a lone PID.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()
        if not isinstance(exc, subprocess.TimeoutExpired):
            raise
        say("merge-pr: finding: items_write_timeout %s %s: row-item %s did not finish in %ds; %s"
            % (verb, item, verb, BOUND, hint))
        return
    status_line = first_line(out)
    finding = first_line(err)
    if proc.returncode == 0 and status_line.startswith("row-item %s " % verb) and ": " in status_line:
        status = status_line.split(": ", 1)[1]
        if status == "finding row_item_loop_managed" and finding.startswith("row_item_loop_managed "):
            say("merge-pr: finding: items_loop_managed %s %s: %s" % (verb, item, finding))
            return
        # Only the loop-managed branch above takes stderr: a written= or
        # no-op status with any stderr is a failure, and its finding is shown.
        if status.startswith(("written=", "no-op ")) and not err:
            say("merge-pr: items: %s %s (%s)" % (verb, item, status))
            return
    say("merge-pr: finding: items_write_failed %s %s rc=%d: %s; %s"
        % (verb, item, proc.returncode, finding or status_line or "-", hint))


verb = item = "-"
try:
    helper, url, head, items, harness = sys.argv[1:6]
    if not os.path.isfile(helper):
        say("merge-pr: finding: items_helper_missing: " + helper)
    else:
        for item in items.split(","):
            verb = "close"
            rest = ["--pr", url, "--why", "merged by merge-pr.sh at head " + head]
            words = [verb, item, *rest, "--harness", harness, "--agent", "merge-pr"]
            hint = "rerun: row-item.sh " + " ".join(shlex.quote(word) for word in words)
            try:
                call(helper, verb, item, rest, harness, hint)
            except BaseException as exc:
                say("merge-pr: finding: items_write_failed %s %s runner: %s; %s"
                    % (verb, item, type(exc).__name__, hint))
except BaseException as exc:
    say("merge-pr: finding: items_write_failed %s %s runner: %s" % (verb, item, type(exc).__name__))
os._exit(0)'

# record_items: after a confirmed merge only. It writes the --items ledger
# closes; its status is never used (`record_items || true`).
record_items() {
  python3 -I -c "$ITEMS_WRITE_PY" "$here/row-item.sh" "$url" "$sha" "$items" "${LEDGER_HARNESS:-merge-pr}" </dev/null >/dev/null
}

# The open finding records, read only after a confirmed merge. The reader runs
# in its own session with a 10 s bound; on timeout its whole group is killed. It
# only reads. The runner relays its lines to stderr, prints one line when there
# is no answer, and always exits 0.
OPEN_RECORDS_PY='import os, signal, subprocess, sys
BOUND = 10


def say(line):
    try:
        os.write(2, (line + "\n").encode("utf-8", "replace"))
    except BaseException:
        pass


def read(helper, url, head, items):
    """(the lines to print, why there are none or None)"""
    proc = subprocess.Popen([sys.executable, "-I", helper, "open-records", url, head, "--items", items],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True)
    try:
        out, err = proc.communicate(timeout=BOUND)
    except BaseException as exc:
        # A timeout, or anything else: the whole group goes, never a lone PID.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()
        if not isinstance(exc, subprocess.TimeoutExpired):
            raise
        return [], "the read did not finish in %ds" % BOUND
    if proc.returncode != 0:
        lines = err.decode("utf-8", "replace").splitlines()
        return [], "rc=%d: %s" % (proc.returncode, (lines[0] if lines else "-")[:300])
    return out.decode("utf-8", "replace").splitlines(), None


try:
    lines, problem = read(*sys.argv[1:5])
except BaseException as exc:
    lines, problem = [], "runner: " + type(exc).__name__
for line in lines:
    say(line)
if problem is not None:
    say("merge-pr: open finding records could not be listed: " + problem)
os._exit(0)'

# list_open_records: after a confirmed merge only; its status is never used
# (`list_open_records || true`). The ignored signals are set before python3
# starts, and python3 inherits them.
list_open_records() {
  (
    trap '' INT PIPE
    python3 -I -c "$OPEN_RECORDS_PY" "$here/merge_pr_harden_sources.py" "$url" "$sha" "$items" </dev/null >/dev/null
  )
}

# Exits 0 only when the file is the success grammar for this URL and sha: zero
# or more `unrelated_update_accepted: ` lines, then the merged line, each ended
# by a newline, and nothing after.
MERGED_LINE_PY='import os, sys
path, url, head = sys.argv[1:4]
with open(path, "rb") as handle:
    lines = handle.read().split(b"\n")
want = b"merge-pr: merged " + os.fsencode(url) + b" head=" + os.fsencode(head) + b" squash"
ok = (len(lines) >= 2 and lines[-1] == b"" and lines[-2] == want
      and all(line.startswith(b"unrelated_update_accepted: ") for line in lines[:-2]))
raise SystemExit(0 if ok else 1)'

url=""
sha=""
positionals=0
items=""
items_given=""
remediation=""
receipts_given=""
train_given=""
while [ $# -gt 0 ]; do
  case "$1" in
    --receipts)
      [ "$#" -ge 2 ] && [ -z "$receipts_given" ] || { usage; exit 2; }
      receipts_given=1
      shift 2
      ;;
    --train)
      [ "$#" -ge 2 ] && [ -z "$train_given" ] || { usage; exit 2; }
      train_given=1
      shift 2
      ;;
    --items)
      [ "$#" -ge 2 ] && [ -z "$items_given" ] || { usage; exit 2; }
      items="$2"
      items_given=1
      shift 2
      ;;
    --remediation=*)
      [ -z "$remediation" ] || { usage; exit 2; }
      remediation="$1"
      shift
      ;;
    -*)
      usage
      exit 2
      ;;
    *)
      positionals=$((positionals + 1))
      case "$positionals" in
        1) url="$1" ;;
        2) sha="$1" ;;
        *)
          usage
          exit 2
          ;;
      esac
      shift
      ;;
  esac
done
[ -n "$url" ] && [ -n "$sha" ] || { usage; exit 2; }
[ -z "$receipts_given" ] || say "merge-pr: warning: --receipts is ignored; the review-gate entry reads the ledger, not a receipt store"

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"

case "$url" in
  https://github.com/*/*/pull/*) ;;
  *) refuse "pr_url_invalid: $url" ;;
esac
if ! printf '%s' "$url" | grep -Eq '^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*$'; then
  refuse "pr_url_invalid: $url"
fi
slug="${url#https://github.com/}"
slug="${slug%/pull/*}"
owner="${slug%%/*}"
name="${slug#*/}"
number="${url##*/}"
log_repo="$owner/$name"
log_pr="$number"
if ! printf '%s' "$sha" | grep -Eq '^[0-9a-f]{40}$'; then
  refuse "sha_invalid: pass the full 40-hex commit"
fi
log_head="$sha"
if [ -n "$train_given" ]; then
  refuse "train_merge_unsupported: merge trains are not supported; merge each pull request without --train"
fi
# The --items value, checked before the entry runs.
if [ -n "$items_given" ]; then
  if ! reason="$(python3 -I -c "$ITEMS_GRAMMAR_PY" "$items")"; then
    refuse "${reason:-items_id_invalid: evaluator_failed}"
  fi
  [ "$reason" = "ok" ] || refuse "items_id_invalid: evaluator_failed: $reason"
fi

# The trap is set before the first temp file exists, over empty paths, so no
# exit leaves one behind. A *_pending flag marks entry output not yet relayed.
out_path=""
err_path=""
out_pending=""
err_pending=""
relay_err() {
  [ -n "$err_pending" ] || return 0
  err_pending=""
  ( trap '' PIPE; cat -- "$err_path" >&2 2>/dev/null ) || true
}
# The entry's stdout as diagnostics: never on stdout, where it would read as merged.
relay_out_as_err() {
  [ -n "$out_pending" ] || return 0
  out_pending=""
  ( trap '' PIPE; cat -- "$out_path" >&2 2>/dev/null ) || true
}
relay_out() {
  [ -n "$out_pending" ] || return 0
  out_pending=""
  ( trap '' PIPE; cat -- "$out_path" 2>/dev/null ) || true
}
cleanup() {
  relay_err
  relay_out_as_err
  if [ -n "$out_path" ]; then rm -f -- "$out_path" || true; fi
  if [ -n "$err_path" ]; then rm -f -- "$err_path" || true; fi
}
trap cleanup EXIT
refusal_stage="temp_files"
temp_dir="${TMPDIR:-/tmp}"
out_path="$(mktemp "${temp_dir%/}/merge-pr.XXXXXXXX")" || refuse "temp_file_unavailable: mktemp failed"
err_path="$(mktemp "${temp_dir%/}/merge-pr.XXXXXXXX")" || refuse "temp_file_unavailable: mktemp failed"

# The one call that can merge. Absent flags are passed on as absent.
refusal_stage="entry"
entry_args=("$url" "$sha")
[ -z "$items_given" ] || entry_args+=(--items "$items")
[ -z "$remediation" ] || entry_args+=("$remediation")
out_pending=1
err_pending=1
rc=0
python3 -I "$here/merge_pr_gate.py" "${entry_args[@]}" >"$out_path" 2>"$err_path" || rc=$?
relay_err

if [ "$rc" -eq 2 ]; then
  reason=""
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      "merge-pr: "*) ;;
      *[![:space:]]*) reason="$line" ;;
    esac
  done < "$err_path"
  relay_out_as_err
  refuse "${reason:-evaluator_failed}"
fi

if [ "$rc" -ne 0 ] || ! python3 -I -c "$MERGED_LINE_PY" "$out_path" "$url" "$sha" </dev/null >/dev/null 2>&1; then
  relay_out_as_err
  say "merge-pr: not confirmed: $url head=$sha (entry exit $rc): read the PR state; if MERGED do not rerun, report to the director; the ledger intent may stay started"
  exit 4
fi

log_refusal merged
relay_out
# Last: the --items ledger write, then the open finding records; the run exits 0.
record_items || true
list_open_records || true
