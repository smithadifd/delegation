#!/usr/bin/env bash
# scripts/roll-land.sh — READY-flip a PR (ledger item facts + CI capture + MERGE-ASK).
#
# Design: the READY flip creates and pushes no commit. Only the run that flips
# the PR ready certifies it. That run reads the PR head once before it posts
# anything (the pre-flip snapshot) and again after `gh pr ready`, and refuses
# if they differ; the head it reads back is the only head it certifies.
# Between the two, it flips only when the snapshot head holds a clean
# two-family receipt pair in <scratch>/receipts (`review_receipts.py ready`:
# one receipt per family naming that head and --repo, no open BUG); otherwise it
# refuses roll_land_reviews_not_clean with nothing posted or flipped. Review
# rounds run while the PR is a draft, so the long tier runs once, from the
# flip. --train and --open take no receipt gate. The flip itself starts the
# post-READY runs: every gating workflow lists ready_for_review in its
# pull_request types, and roll-land refuses roll_land_ready_not_triggered
# before posting when one does not (a required workflow whose
# on.pull_request.types lack it, GitHub's default types among them, would
# start no run at the flip, and the wait would run to its bound). The
# workflows it waits for are the ones merge-pr.sh
# requires for that head and the PR's base, read before anything is posted
# by scripts/roll_land_required.py with merge-pr.sh's own reads and
# review_receipts.py's own selection (expected_workflows): a workflow whose
# paths filter matches no file of the PR never starts a run, so it is not
# waited for, and one stderr line names it as skipped. A PR state, changed-file
# list, trigger or filter that cannot be read exactly (a paths-ignore pattern
# outside the reader's grammar among them), or a base that is not the repository's default branch
# (pr_base_not_default, as merge-pr.sh refuses it), refuses by the reader's
# name with nothing posted, before any wait. A selection with no required
# workflow has no run to certify, so it refuses there too
# (roll_land_no_required_workflow, or `no workflow file at SHA` for a head
# with no workflow file), and so does an empty recompute after the flip.
# The set is computed again with
# the same reads, printing no skipped lines, right after the flip's read-back
# (before the wait) and inside every verdict call below; one that differs from
# the set waited for, compared as a sorted path list, refuses
# roll_land_required_set_moved, and one that cannot be made refuses by its
# reader's name, never falling back to the waited set. roll-land reads no
# workflow catalog.
# roll-land certifies with merge-pr's direct-path verdict and judges no run,
# job or READY time of its own. roll_land_required.py --runs-verdict calls
# scripts/merge_pr_runs.py's bound_runs_verdict, the one function
# merge-pr.sh's direct path (merge_pr_runs.py's check) calls, so roll-land
# certifies a head exactly when that path accepts the same reads. The run
# binding is pinned by one identity read made right after the flip's
# read-back (roll_land_required.py --pin-identity, merge-pr.sh's identity
# query) and read again at every verdict, so a run counts only when it is a
# pull_request run of this PR's head branch and repository on the flipped
# head. A verdict is green, not_yet (a required workflow has no bound run
# yet, or such a run has not completed) or refused. CI is
# certified only on the flipped head: after the flip, the flip run polls, and
# each poll reads the PR head (one that is not the flipped head refuses
# roll_land_head_changed_after_ready) and asks for a verdict. Green ends the
# wait; not_yet waits 30 seconds and polls again, for up to --ci-wait-min
# minutes (default 60) of waiting; a refusal (a failed GitHub read arrives as
# one) is retried, 8 tries 2 seconds apart. A required workflow that never
# starts (disabled, or absent from GitHub) waits to the bound and refuses with
# the verdict's reason. The flip run can therefore take that long, plus the
# time the polls take, so a seat runs it as one background call: an agent's
# foreground tool timeout is shorter. Once CI has finished, the merge state and
# the head are read again just before the MERGE-ASK (a change refuses), and
# the verdict is asked once more: only green certifies. A pending final
# verdict or UNSTABLE, BLOCKED or UNKNOWN merge state resumes the wait within
# the same budget; any other final refusal exits at once. An explicitly
# allowed merge state still passes, except UNKNOWN. The MERGE-ASK lines name
# only the last verdict's runs, regardless of when they were created.
# roll-land certifies the direct path only: it flips only a head
# `review_receipts.py ready` passed, a clean
# two-family pair naming that head, so merge-pr's receipt gate takes its direct
# path for it; a head that needs merge-pr's unrelated-update fallback, or a
# train, is not certified here. The one exception is the delta carry
# (review_receipts.py's docstring): when `ready` refuses only because the
# snapshot head holds Claude-family receipts and no GPT-family one
# (`receipt_one_family_only: have claude, need claude and gpt on <head> (`),
# roll-land reads the pull request's state (PR_STATE_QUERY) and its
# comparison's file list (COMPARE_FILES_JQ) as merge-pr.sh reads them, runs
# `review_receipts.py unrelated <head> ... --without-ci` on them, and goes on
# to post and flip only when that line names the snapshot head as both its
# approved head and its head and ends ` carry_delta=docs carried=<A>` or
# ` carry_delta=tests carried=<A>`. Any other line, a refusal or a failed
# read leaves the ready refusal as it was, with nothing posted or flipped.
# merge-pr.sh proves that carry again at merge. The other exception is the
# Sol refusal pair (owner election of 2026-11-20): when `ready` passes with
# exactly `ok ready head=<head> families=claude sol_refused` (the store
# records two cyber_policy refusals of the Sol review on that head),
# roll-land prints the body line with `review_receipts.py sol-refused-line`
# and writes it at the top of the PR body through `pr_body_edit.py
# --prepend`, which reads the current body itself after its draft-state
# read, unless that exact line is already one of the body's visible lines,
# after the required-workflow read and before the review block, the optics
# check and the flip. It then reads the body back and refuses
# roll_land_sol_refused_line_hidden, before the flip, unless the line is
# among its visible lines. merge-pr.sh requires that line, byte for byte,
# among the body's visible lines. Any other line ending ` sol_refused`, or a
# line the command cannot print, refuses with nothing posted or flipped.
# No head is ever read from a
# file. A PR that is
# already ready when roll-land starts was flipped by an earlier run, and
# nothing binds that READY event to the head the PR held then, so it is
# refused as roll_land_rerun_requires_reflip, green CI or not. A flip run that
# ends without certifying (CI still pending when the bound expires, for one)
# prints "not certified". Either way the fix is a new draft-to-ready cycle
# (gh pr ready --undo, then roll-land flips it again). The flip records the
# head it flipped in a
# per-row baseline for display only; certification never reads it. Prior
# baselines are accepted only as single-link regular files, moved with an
# atomic no-replace rename (renameatx_np RENAME_EXCL on macOS, renameat2
# RENAME_NOREPLACE on Linux, refused by name where unavailable), reverified,
# and left in place: retirement never unlinks a path. New baselines use
# O_EXCL|O_NOFOLLOW, and a failed write leaves its file in place for the next
# draft cycle to quarantine.
# Each exit 7 (its reason lines) and each MERGE-ASK line is also appended, one
# timestamped line each, to <scratch>/cleanup.log, as is each worktree the
# --confirm-merge cleanup plan keeps; a line that cannot be written is dropped
# and changes nothing else.
# Item facts: the READY path first reads the row's shape facts from its
# ledger item, never from the PR body: `row-item.sh facts <id> --pr <this
# PR's URL>` with LEDGER_DB and the labels roll-land and roll-land:<id>
# (row_item.py's docstring, Shape facts). The flip needs at least one valid
# builder fact, a decided: note or the decisions-none note, and either no pr
# link or one naming this PR. Each refusal exits 2 with nothing read from
# GitHub, posted or flipped: roll_land_ledger_unset, roll_land_item_missing,
# roll_land_item_facts_unreadable (any other row-item refusal, or a line
# outside the facts grammar), roll_land_item_facts_malformed: builder (no
# valid builder fact and a malformed note under a builder key),
# roll_land_item_facts_missing: builder, roll_land_item_facts_missing:
# decisions and roll_land_item_pr_mismatch. There is no fallback to the
# body. The facts carry no authority. The review block is rendered only from
# the receipt documents this run's READY gate certifies, never seat text.
# The renderer validates every printed field; its grammar is render_review's
# docstring in review_receipts.py. It and the block's public-optics check run
# before any body edit, including the Sol refusal prepend. A legacy
# review-block.md is ignored with one stderr line. Private render files are
# removed on exit; concurrent receipt writers cannot change the documents
# already held by the gate. A body edit or flip failure keeps the existing
# draft/reflip recovery: no new remote operation or retry is introduced.
# Output boundary: text a pull request, GitHub or a row file supplies never
# reaches the screen or cleanup.log raw. Every refusal and reason line prints
# through render_lines, which applies refusal_line from
# scripts/roll_land_required.py: each flagged character (is_flagged) is
# written as the escape ascii() gives it. Every line roll_land_required.py
# prints goes through the same refusal_line, and what the reader writes to
# stderr while it judges is printed again through it, one line per write. A
# MERGE-ASK line is built only from validated fields: the PR number and run
# id as positive integers, the head as 40 lowercase hex, and the workflow
# name expected_workflows gives the run's path, with no flagged character
# (else roll_land_workflow_control_character, exit 7). After those lines, a
# certified row prints one stderr-only `roll-land: next:` line for the absolute
# merge-pr.sh beside this script, the final PR URL, certified head, receipt
# store and the row id as `--items`. The id must be one item id: it may hold
# no `,` (the item list's only separator; else items_id_not_single), and it
# must pass train_pr.items_problem, merge-pr.sh's shared grammar. The final
# URL must equal the github.com URL
# built from --repo and the PR number. Either failure prints its named finding,
# logs it, keeps certification at exit 0, and prints no merge line.
# --open: one commit, hook-vector check, push, open a draft PR.
# Worktree: --wt PATH (a Claude-builder lane), else <scratch>/<id>/worktree
# (a nested-worktree lane); with neither, roll-land refuses by name.
# --train <train id>: the READY flip and CI certification of a merge train's
# pull request, run by scripts/train-pr.sh ready; it takes only --scratch
# (the receipt store's parent) and --repo. The train is read from
# <scratch>/trains/<id>/ through scripts/train_pr.py (roll_land_train), never
# from a row directory, and none of the row checks run: no ledger item
# facts or review block, no public-optics read (train-pr.sh form
# writes the train pull request's whole text) and no merge state (it is never
# merged). The flip is the same marker-free gh pr ready, with the head read
# before and after it, and ready-baseline.json is written in the train's
# directory. At every read of the train pull request its head's tree must be
# the manifest's final_tree (train_head_tree_mismatch); any head with that
# tree passes. A train pull request that is already ready is certified
# without a flip, against its newest ready_for_review event: the tree is
# pinned, and the latest attempt of a rerun run counts (train pull requests
# only; a row keeps the rule above). Runs count only when created after the
# READY second and are judged job by job as merge-pr.sh --train judges them.
# There is no wait. One outcome is printed on stdout: a
# `TRAIN-ASK: <repo> train#<T> head=<sha> tree=<tree> run=<id> (<workflow>)`
# line per expected workflow (exit 0), `TRAIN-RED: train#<T> run=<id>
# jobs=<names>` lines (exit 7), or one `train_ci_pending: ...` line (exit 75);
# no ready_for_review event yet is also exit 75 (`pending:
# train_ready_event_missing: ...` on stderr), since GitHub's timeline can lag
# the flip; a refusal is exit 2. Any of these after the flip leaves the train
# pull request ready, and the next step is printed, with the reflip
# (gh pr ready <T> --undo, then train-pr.sh ready). Each train-pr.sh command
# it prints is on its own `roll-land: next: <command>` line and runs as
# printed from any directory: its first word is the absolute path of the
# train-pr.sh beside this script (never a PATH lookup), then the verb,
# --receipts <scratch>/receipts and --scratch <scratch> (absolute), and the
# train id.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOLKIT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
# Both texts are review_receipts.PR_STATE_QUERY and COMPARE_FILES_JQ,
# verbatim: the delta carry's reads before the READY flip.
PR_STATE_QUERY='query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){defaultBranchRef{name} pullRequest(number:$number){headRefOid baseRefName baseRefOid state isDraft body changedFiles}}}'
COMPARE_FILES_JQ='.files[] | [.filename, .previous_filename] | tojson'
# The one `unrelated --without-ci` line the READY flip takes in place of a
# clean two-family pair: a delta carry (approved head, head, kind, carried head).
CARRY_DELTA_READY_LINE='^ok unrelated approved=([0-9a-f]{40}) head=([0-9a-f]{40}) conditions=a,b,c,d base=[^ ]+ base_oid=[0-9a-f]{40} files_sha256=[0-9a-f]{64} carry_delta=(docs|tests) carried=([0-9a-f]{40})$'
PR_BODY_EDIT="$TOOLKIT_ROOT/skills/orchestrate/pr_body_edit.py"
PR_OPTICS="$TOOLKIT_ROOT/scripts/check-pr-optics.py"
SWEEP_HELPER="$TOOLKIT_ROOT/scripts/worktree-sweep.py"
BOUNDED_RUN="$TOOLKIT_ROOT/scripts/lib/bounded-run.py"
readonly CLEANUP_PLAN_SECONDS=15
# The flip run's CI wait: one poll every CI_WAIT_INTERVAL_SECONDS while CI on
# the flipped head is pending, stopping after --ci-wait-min minutes of waiting
# between polls (CI_WAIT_DEFAULT_MIN when the option is not given).
readonly CI_WAIT_INTERVAL_SECONDS=30
readonly CI_WAIT_DEFAULT_MIN=60
# The certifier's exit status when CI on the flipped head is still pending.
readonly CI_PENDING_RC=75
# --train's exit status for a red run on the train head.
readonly TRAIN_RED_RC=7
# The train-pr.sh beside this script, by absolute path: --train's hints print
# it, never a PATH name.
TRAIN_PR_SH="$(CDPATH='' cd -- "$SCRIPT_DIR" && pwd -P)/train-pr.sh"
readonly TRAIN_PR_SH

usage() {
  cat <<'EOF'
usage: roll-land.sh [--dry-run] [--scratch DIR] [--repo OWNER/REPO] [--wt PATH] [--decision-return PATH] [--open [--title TEXT]] [--allow-merge-state STATES] [--ci-wait-min N] [--confirm-merge --packet PATH] [-h] <id>
       roll-land.sh [--scratch DIR] [--repo OWNER/REPO] --train <train id>

READY-flip: read the row's ledger item facts (row-item.sh facts, LEDGER_DB: a
builder fact, a decided: note or decisions-none, no pr link or one naming this
PR; the PR body is not read for them), read the PR head, require a clean
two-family receipt pair on that head for --repo in <scratch>/receipts
(review_receipts.py ready), or a Claude-only head that review_receipts.py
unrelated --without-ci accepts as a delta carry (carry_delta=docs|tests);
else roll_land_reviews_not_clean, nothing posted. Read
the workflows merge-pr.sh requires for that head and the PR's base
(roll_land_required.py: a workflow whose paths filter matches no changed file
is skipped, named on stderr, and not waited for; an unreadable PR state,
changed-file list, trigger or filter refuses by its reader's name, nothing
posted; a base that is not the default branch refuses pr_base_not_default, so
a stacked PR is retargeted to the default branch before roll-land flips it;
the flip starts every required run, because each required workflow lists
ready_for_review in its on.pull_request.types, and roll-land refuses
roll_land_ready_not_triggered before posting when one does not),
Before READY, require the proposal at the local-equals-remote head to agree
with --decision-return (default <scratch>/<id>/decision-return.md), re-derived
by roll-prepare-decisions.py --check. A missing/malformed return or proposal,
drift, or an unequal carried-head proposal refuses roll_land_decisions_unprepared
(exit 2: preparation is required, not a transient CI wait). No body edit,
READY flip, MERGE-ASK or merge guidance follows. This check never proposes.
render and optics-check the certified receipts' review block, append it, run the
public-optics check on the PR text, mark the PR ready with gh pr ready (no
commit is created or pushed), require the PR head to be unchanged across the
flip, pin the PR's identity (merge-pr's identity query), read the required
workflows again (a set that moved refuses roll_land_required_set_moved), and
certify CI only on that flipped head with merge-pr's own direct-path verdict
(merge_pr_runs.py's bound_runs_verdict, through roll_land_required.py
--runs-verdict): every bound run after READY green, and one for each required
workflow. Then read the merge state and the head again, ask for the verdict
once more, and print one MERGE-ASK line naming that head for each required
workflow. Only the run that flips the PR ready certifies. A PR that is already
ready is refused (roll_land_rerun_requires_reflip), whether or not CI is green
and whether or not the head changed. After the flip, the run waits for CI on
the flipped head: it polls every 30 seconds while a required workflow has no
bound run after READY yet or such a run has not completed, for up to
--ci-wait-min N minutes of waiting (N a positive integer; default 60). The
flip run can therefore take N minutes, plus the time the polls take: run it as
one background call, because an agent's foreground tool timeout is shorter
than that. A flip run that ends without certifying (CI still pending when the
wait ends, a refused verdict, merge state not CLEAN, a head pushed after the
flip, or any other refusal after the flip) prints "not certified". Either way
the fix is gh pr ready <n> --repo <r> --undo, then roll-land again.
--open: verify one commit + pr-body.md + hook-vector, push, gh pr create --draft.
The title is --title TEXT, else the request-table row in <scratch>/<id>/brief-*.md
(roll_land_no_title when neither gives one).
Worktree: --wt PATH, for a lane dispatched with roll-dispatch.sh --claude (its
worktree is wherever roll-dispatch.sh --wt put it); else <scratch>/<id>/worktree,
the nested-worktree lane layout. With neither, roll-land refuses (roll_land_no_worktree).
The body is read from <scratch>/<id>/pr-body.md; a lane launched before that
convention (body inside the worktree) is still read, with a warning.
Scratch dir: --scratch or ROLL_SCRATCH. Repo: --repo or ROLL_REPO.
Merge only through scripts/merge-pr.sh <PR URL> <full sha> --items ID[,ID].
Use the live full 40-hex lowercase head SHA and the PR's ledger item ids;
optional --remediation=JOB[,JOB...] requires a standing grant.
To reconcile an already-merged PR, use --confirm-merge with the packet path;
it confirms the merge, never performs one.
--allow-merge-state: comma-separated extra GitHub mergeStateStatus values
permitted besides CLEAN (default empty). UNKNOWN always refuses with a retry
hint; GitHub is still computing that status.
--train <train id>: flip a merge train's pull request ready (when it is a
draft) and certify CI on its head, for scripts/train-pr.sh ready; --scratch
is the receipt store's parent. Prints TRAIN-ASK lines (exit 0), TRAIN-RED
lines (exit 7), or train_ci_pending or train_ready_event_missing (exit 75);
there is no wait.
EOF
}

shell_line() {
  local rendered="" arg quoted
  for arg in "$@"; do
    printf -v quoted '%q' "$arg"
    rendered="${rendered}${rendered:+ }${quoted}"
  done
  printf '%s\n' "$rendered"
}

dry_print() {
  printf 'DRY-RUN %s\n' "$(shell_line "$@")"
}


# render_lines <line>...: print each argument as exactly one line, through
# roll_land_required.py's refusal_line: every flagged character (is_flagged:
# a Unicode control, format, surrogate, private-use or unassigned character, a
# line or paragraph separator, or any character str.splitlines breaks a line
# on, the newline among them) as the escape ascii() gives it, and whitespace
# folded. A newline inside an argument is text to escape, never a line break,
# so a caller passes each line as its own argument. It is the one renderer
# at roll-land's print boundaries (refuse, exit_7, not_certified,
# train_not_certified and the MERGE-ASK lines), so no text a pull request,
# GitHub or a row file supplies can hide or forge a line. If that module
# cannot be loaded, every byte of an argument other than printable ASCII
# prints as `?` instead.
RENDER_PY='import sys
sys.path.insert(0, sys.argv[1])
from roll_land_required import refusal_line
text = "".join(refusal_line(arg) + "\n" for arg in sys.argv[2:])
sys.stdout.buffer.write(text.encode("utf-8"))'
render_lines() {
  local rendered arg
  [ "$#" -gt 0 ] || return 0
  if rendered=$(python3 -I -B -c "$RENDER_PY" "$SCRIPT_DIR" "$@" </dev/null 2>/dev/null); then
    printf '%s\n' "$rendered"
  else
    for arg in "$@"; do
      printf '%s' "$arg" | LC_ALL=C tr -c ' -~' '?'
      printf '\n'
    done
  fi
}

refuse() {
  render_lines "refuse: $1" >&2
  exit 2
}

# carry_delta_ready <head>: the READY gate's delta carry. Reads the pull
# request's state and its comparison's file list as merge-pr.sh does, runs
# `review_receipts.py unrelated <head> <store> <pr> --without-ci` on them and
# prints its line, returning 0, only when that line is CARRY_DELTA_READY_LINE
# with <head> as both its approved head and its head. Any failed read, any
# refusal and any other line return 1 with nothing printed. Its two temp
# files are removed before it returns.
carry_delta_ready() {
  local head="$1" owner name dir endpoint line rc=1
  owner="${repo%%/*}"
  name="${repo#*/}"
  dir=$(mktemp -d "${TMPDIR:-/tmp}/roll-land-carry.XXXXXX") || return 1
  if gh api graphql -f query="$PR_STATE_QUERY" -f owner="$owner" -f name="$name" -F number="$pr" > "$dir/state.json" \
    && endpoint=$(python3 -I "$SCRIPT_DIR/review_receipts.py" compare "$owner" "$name" < "$dir/state.json") \
    && [[ "$endpoint" =~ ^repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/compare/[0-9a-f]{40}\.\.\.[0-9a-f]{40}$ ]] \
    && gh api --jq "$COMPARE_FILES_JQ" "$endpoint" > "$dir/files" \
    && line=$(python3 -I "$SCRIPT_DIR/review_receipts.py" unrelated "$head" "$receipts_store" "$pr" --files "$dir/files" --owner "$owner" --repo "$name" --without-ci --render "$review_dir" < "$dir/state.json") \
    && [[ "$line" =~ $CARRY_DELTA_READY_LINE ]] \
    && [ "${BASH_REMATCH[1]}" = "$head" ] && [ "${BASH_REMATCH[2]}" = "$head" ]; then
    printf '%s\n' "$line"
    rc=0
  fi
  case "${line:-}" in
    review_render_*) printf '%s\n' "$line"; rc=0 ;;
  esac
  rm -f -- "$dir/state.json" "$dir/files"
  rmdir -- "$dir" 2>/dev/null || true
  return "$rc"
}

# cleanup_log <text>: one timestamped line `<UTC time> roll-land <id> <text>`
# appended to <scratch>/cleanup.log. In the id and the text a backslash is
# doubled and every flagged character (roll_land_required.py's is_flagged, the
# renderer's predicate) is written as the escape ascii() gives it, a newline
# as \n and a carriage return as \r among them, so the line stays one line. It
# only records: a line that cannot be written (an unwritable scratch, a path
# that is a directory, a symlink or a fifo with no reader, a full disk) is
# dropped, and no exit code, output or decision changes. As in merge-pr.sh's
# REFUSAL_LOG_PY, the writer never shortens the log: it writes the whole line
# (looping on partial writes), and on a failure it cannot finish past (a short
# write, EFBIG past a file-size limit) it stops and leaves the fragment. Before
# writing it reads the log's last byte (pread; the log is opened read-write),
# and if the log is not empty and does not end in a newline it writes a newline
# first, so a torn tail is closed off and this line starts on its own. A torn
# fragment can remain as one unparseable line; no other writer's line is ever
# lost. SIGXFSZ is ignored in the writer, a child process, so a file-size limit
# can never kill this shell. Appenders take a non-blocking flock and drop the
# line when it is busy. Only a regular file is written.
CLEANUP_LOG_PY='import datetime, fcntl, os, signal, stat, sys
path, row, text, script_dir = sys.argv[1:5]
sys.path.insert(0, script_dir)
from roll_land_required import is_flagged
stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def escaped(value):
    value = value.replace("\\", "\\\\")
    return "".join(ascii(char)[1:-1] if is_flagged(char) else char for char in value)
data = "{} roll-land {} {}\n".format(stamp, escaped(row), escaped(text)).encode("utf-8")
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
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
cleanup_log() {
  python3 -I -B -c "$CLEANUP_LOG_PY" "${scratch%/}/cleanup.log" "$id" "$1" "$SCRIPT_DIR" </dev/null >/dev/null 2>&1 || true
}

# exit_7 <line>...: print each line to stderr through render_lines, record
# them in cleanup.log as one `exit-7:` line, and exit 7.
exit_7() {
  local line joined=""
  render_lines "$@" >&2
  for line in "$@"; do
    joined="${joined}${joined:+$'\n'}${line}"
  done
  cleanup_log "exit-7: $joined"
  exit 7
}

resolve_base() {
  local ref json
  if [ -n "${ROLL_BASE:-}" ]; then
    printf '%s\n' "$ROLL_BASE"
    return 0
  fi
  ref=$(git -C "$wt" symbolic-ref refs/remotes/origin/HEAD 2>/dev/null || true)
  if [ -n "$ref" ]; then
    printf '%s\n' "${ref##*/}"
    return 0
  fi
  json=$(gh repo view "$repo" --json defaultBranchRef 2>/dev/null || true)
  if [ -n "$json" ]; then
    printf '%s' "$json" | python3 -c 'import json,sys
raw=sys.stdin.read().strip()
data=json.loads(raw) if raw else {}
ref=data.get("defaultBranchRef") or {}
print(ref.get("name") or "")'
    return 0
  fi
  return 1
}

# The prior READY baseline, retired before a flip: argv is the directory that
# holds the row (or train) directory, then that directory's name.
BASELINE_DIR_PY='import contextlib,os,sys
stack=contextlib.ExitStack()
def baseline_dir(scratch_path, row_name, handoff):
    if handoff:
        scripts, token=handoff
        sys.path.insert(0, scripts)
        import train_pr
        try:
            guard=stack.enter_context(train_pr.operation(
                os.path.dirname(scratch_path), row_name, inherited=token))
            return guard.check(guard.path)
        except train_pr.Refusal as exc:
            print("refuse: {}".format(exc), file=sys.stderr)
            raise SystemExit(2)
    directory_flags=os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    scratch_fd=os.open(scratch_path, directory_flags)
    try:
        row_fd=os.open(row_name, directory_flags, dir_fd=scratch_fd)
        stack.callback(os.close, row_fd)
        return row_fd
    finally:
        os.close(scratch_fd)
'
RETIRE_BASELINE_PY="${BASELINE_DIR_PY}"'import ctypes,errno,platform,secrets,stat
row_fd=baseline_dir(*sys.argv[1:3], sys.argv[3:])
UNAVAILABLE="atomic no-replace rename is unavailable on this platform or filesystem"
def stable_regular(value):
    return stat.S_ISREG(value.st_mode) and value.st_nlink == 1
def identity(value):
    return value.st_dev, value.st_ino
def rename_no_replace(dir_fd, source, destination):
    # Never fall back to os.rename or os.replace: either would replace a file
    # planted at the destination.
    system=platform.system()
    if system == "Darwin":
        symbol, flag = "renameatx_np", 0x00000004  # RENAME_EXCL
    elif system == "Linux":
        symbol, flag = "renameat2", 0x00000001  # RENAME_NOREPLACE
    else:
        raise OSError(UNAVAILABLE)
    try:
        function=getattr(ctypes.CDLL(None, use_errno=True), symbol)
    except (AttributeError, OSError):
        raise OSError(UNAVAILABLE)
    function.argtypes=[
        ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint
    ]
    function.restype=ctypes.c_int
    if function(
        dir_fd, os.fsencode(source), dir_fd, os.fsencode(destination), flag
    ) == 0:
        return
    # errno is read only on failure: a successful call does not clear it.
    code=ctypes.get_errno()
    if code == errno.EEXIST:
        raise OSError("READY baseline quarantine destination already exists")
    if code in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP):
        raise OSError(UNAVAILABLE)
    raise OSError(code, os.strerror(code))
fd=None
quarantine_fd=None
try:
    try:
        path_stat=os.stat("ready-baseline.json", dir_fd=row_fd, follow_symlinks=False)
    except FileNotFoundError:
        raise SystemExit(0)
    if not stable_regular(path_stat):
        raise OSError("prior READY baseline is not a single-link regular file")
    file_flags=os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd=os.open("ready-baseline.json", file_flags, dir_fd=row_fd)
    file_stat=os.fstat(fd)
    current_stat=os.stat("ready-baseline.json", dir_fd=row_fd, follow_symlinks=False)
    if (
        not stable_regular(file_stat)
        or not stable_regular(current_stat)
        or identity(path_stat) != identity(file_stat)
        or identity(current_stat) != identity(file_stat)
    ):
        raise OSError("prior READY baseline changed during inspection")
    quarantine_name=".ready-baseline.json.quarantine-{}-{}".format(
        os.getpid(), secrets.token_hex(16)
    )
    rename_no_replace(row_fd, "ready-baseline.json", quarantine_name)
    quarantine_stat=os.stat(
        quarantine_name, dir_fd=row_fd, follow_symlinks=False
    )
    quarantine_fd=os.open(quarantine_name, file_flags, dir_fd=row_fd)
    quarantine_file_stat=os.fstat(quarantine_fd)
    retired_stat=os.fstat(fd)
    if (
        not stable_regular(quarantine_stat)
        or not stable_regular(quarantine_file_stat)
        or not stable_regular(retired_stat)
        or {
            identity(quarantine_stat),
            identity(quarantine_file_stat),
            identity(retired_stat),
        } != {identity(file_stat)}
    ):
        raise OSError("prior READY baseline changed during quarantine")
    # The verified file stays at its quarantine name, inert: certification
    # reads only ready-baseline.json. POSIX cannot unlink by inode, so any
    # pathname unlink here could destroy a file planted after verification.
    os.fsync(row_fd)
except OSError as error:
    if len(error.args) == 1 and isinstance(error.args[0], str):
        print(error.args[0])
    else:
        print("prior READY baseline could not be retired: {}".format(error))
    raise SystemExit(1)
finally:
    if quarantine_fd is not None:
        os.close(quarantine_fd)
    if fd is not None:
        os.close(fd)
    stack.close()'
# The new READY baseline, written after a flip: the same two names, then the
# flipped head.
WRITE_BASELINE_PY="${BASELINE_DIR_PY}"'import json
ready_head=sys.argv[3]
row_fd=baseline_dir(*sys.argv[1:3], sys.argv[4:])
fd=None
try:
    file_flags=os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd=os.open("ready-baseline.json", file_flags, 0o600, dir_fd=row_fd)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        fd=None
        json.dump({"ready_head": ready_head}, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.fsync(row_fd)
except BaseException:
    # Close the held descriptor and leave the failed baseline in place for the
    # next draft cycle to quarantine. Never unlink by pathname here: a file
    # planted after the created inode was renamed aside would be destroyed.
    if fd is not None:
        os.close(fd)
    raise
finally:
    stack.close()'

# --train: scripts/train_pr.py's roll_land_train reads the train and GitHub.
TRAIN_STEP_PY='import sys
sys.path.insert(0, sys.argv[1])
import train_pr
sys.exit(train_pr.roll_land_train(sys.argv[2:]))'
train_step() {
  python3 -I -c "$TRAIN_STEP_PY" "$SCRIPT_DIR" "$@"
}

# One row id, checked as exactly one item, then by the parity-tested copy of
# merge-pr.sh's --items grammar. That grammar reads a comma-separated list,
# so an id holding its separator would name several items and close each of
# them; it is refused as items_id_not_single before the grammar runs. An
# invalid id prints its first refusal reason and exits 1.
ITEMS_PROBLEM_PY='import sys
sys.path.insert(0, sys.argv[1])
import train_pr
value = sys.argv[2]
if len(value.split(",")) != 1:
    print("items_id_not_single: " + value)
    raise SystemExit(1)
problem = train_pr.items_problem(value)
if problem is not None:
    print(problem)
    raise SystemExit(1)'

# train_command <verb> [<arg>...]: this train's train-pr.sh command, one
# shell-quoted line that runs as printed from any directory: the train-pr.sh
# beside this script, the runner's store <scratch>/receipts, the scratch and
# the id.
train_command() {
  local verb="$1"
  shift
  shell_line "$TRAIN_PR_SH" "$verb" --receipts "$train_scratch/receipts" --scratch "$train_scratch" \
    "$train_id" "$@"
}

# train_not_certified <rc> [<reason line>...]: the train pull request is ready
# and not certified. Print the reasons, the next step for <rc> (each
# train-pr.sh command on its own `roll-land: next:` line), and the reflip,
# all through render_lines.
train_not_certified() {
  local rc="$1"
  shift
  local lines=()
  case "$rc" in
    "$TRAIN_RED_RC")
      lines+=("roll-land: train#$train_pr is ready and not certified: a run on its head failed. Next: gh run rerun <run> --failed --repo $repo for each TRAIN-RED run, then run ready again (the latest attempt of a run on the train head counts), or abort the train (reason ci_red) and split the members")
      lines+=("roll-land: next: $(train_command ready)")
      lines+=("roll-land: next: $(train_command abort --reason ci_red)")
      ;;
    "$CI_PENDING_RC")
      lines+=("roll-land: train#$train_pr is ready and not certified yet: CI on its head has not finished, or GitHub's timeline does not list the READY event yet. Next: wait for it (scripts/wait-pr --repo $repo --pr $train_pr --ci), then run ready again")
      lines+=("roll-land: next: $(train_command ready)")
      ;;
    *)
      lines+=("roll-land: train#$train_pr is ready and not certified. Next: fix the cause above, then run ready again")
      lines+=("roll-land: next: $(train_command ready)")
      ;;
  esac
  lines+=("roll-land: or start a new READY cycle: gh pr ready $train_pr --repo $repo --undo, then run ready again")
  render_lines "$@" "${lines[@]}" >&2
  exit "$rc"
}

# train_ready: --train's flip and certification; it always exits.
train_ready() {
  local view was_draft pre_head post_view post_draft post_head certified rc line retire_reason train_scratch
  id="$train_id"
  train_pr=""
  view=$(train_step view "$scratch" "$train_id" "$repo" "$train_handoff") || exit $?
  # The hints' scratch, absolute, as train_pr.py resolves it.
  train_scratch=$(CDPATH='' cd -- "$scratch" && pwd -P) || train_scratch="$scratch"
  IFS=$'\t' read -r was_draft pre_head train_pr <<< "$view"
  if [ "$was_draft" = true ]; then
    rc=0
    retire_reason=$(python3 -I -c "$RETIRE_BASELINE_PY" "$scratch/trains" "$train_id" "$SCRIPT_DIR" "$train_handoff") || rc=$?
    if [ "$rc" -ne 0 ]; then
      [ "$rc" -ne 2 ] || exit 2
      exit_7 "roll-land: the train's prior READY baseline is not a stable regular file; refusing before READY" \
        "roll-land: reason: ${retire_reason:-unknown}"
    fi
    # The same marker-free flip as a row's: no commit is created or pushed.
    rc=0
    train_step flip "$scratch" "$train_id" "$repo" "$train_handoff" "$train_pr" >&2 || rc=$?
    if [ "$rc" -ne 0 ]; then
      [ "$rc" -ne 2 ] || exit 2
      exit_7 "roll-land: could not mark train PR #$train_pr ready; run ready again" \
        "roll-land: next: $(train_command ready)"
    fi
    rc=0
    post_view=$(train_step view "$scratch" "$train_id" "$repo" "$train_handoff") || rc=$?
    if [ "$rc" -ne 0 ]; then
      train_not_certified "$rc" "roll-land: train PR #$train_pr could not be read back after the flip"
    fi
    IFS=$'\t' read -r post_draft post_head _ <<< "$post_view"
    if [ "$post_draft" != false ]; then
      train_not_certified 7 "roll-land: train PR #$train_pr still reads draft after gh pr ready"
    fi
    if [ "$post_head" != "$pre_head" ]; then
      train_not_certified 7 "roll-land: train PR head changed across the READY flip (was $pre_head, now $post_head); nothing is certified"
    fi
    rc=0
    python3 -I -c "$WRITE_BASELINE_PY" "$scratch/trains" "$train_id" "$pre_head" "$SCRIPT_DIR" "$train_handoff" || rc=$?
    if [ "$rc" -ne 0 ]; then
      [ "$rc" -ne 2 ] || exit 2
      train_not_certified 7 "roll-land: the train's READY baseline path was not exclusive"
    fi
  else
    echo "roll-land: train PR #$train_pr is already ready: no flip; certifying against its newest READY event" >&2
  fi
  rc=0
  certified=$(train_step certify "$scratch" "$train_id" "$repo" "$train_handoff" "$pre_head") || rc=$?
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    printf '%s\n' "$line"
    case "$line" in
      TRAIN-ASK:*|TRAIN-RED:*) cleanup_log "$line" ;;
    esac
  done <<< "$certified"
  if [ "$rc" -ne 0 ]; then
    train_not_certified "$rc"
  fi
  exit 0
}

scratch="${ROLL_SCRATCH:-}"
repo="${ROLL_REPO:-}"
dry_run=0
open_mode=0
confirm_merge=0
allow_merge_state=""
ci_wait_min="$CI_WAIT_DEFAULT_MIN"
sot=""
decision_return=""
packet=""
wt_arg=""
title_arg=""
train_id=""
train_handoff=""
ci_wait_given=0
allow_given=0
pos=()
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --dry-run)
      dry_run=1
      shift
      ;;
    --open)
      open_mode=1
      shift
      ;;
    --confirm-merge)
      confirm_merge=1
      shift
      ;;
    --sot|--decision-return|--packet)
      if [ $# -lt 2 ]; then usage >&2; exit 2; fi
      case "$1" in
        --sot) sot="$2" ;;
        --decision-return) decision_return="$2" ;;
        --packet) packet="$2" ;;
      esac
      shift 2
      ;;
    --allow-merge-state)
      if [ $# -lt 2 ]; then
        echo "roll-land: --allow-merge-state needs a value" >&2
        exit 2
      fi
      allow_merge_state="$2"
      allow_given=1
      shift 2
      ;;
    --ci-wait-min)
      # Minutes: a positive integer with no leading zero and at most 9 digits,
      # so the wait arithmetic never overflows. Anything else is a usage error.
      if [ $# -lt 2 ] || ! [[ "$2" =~ ^[1-9][0-9]{0,8}$ ]]; then
        echo "roll-land: --ci-wait-min needs a positive integer of minutes" >&2
        usage >&2
        exit 2
      fi
      ci_wait_min="$2"
      ci_wait_given=1
      shift 2
      ;;
    --scratch)
      if [ $# -lt 2 ]; then
        echo "roll-land: --scratch needs a value" >&2
        exit 2
      fi
      scratch="$2"
      shift 2
      ;;
    --repo)
      if [ $# -lt 2 ]; then
        echo "roll-land: --repo needs a value" >&2
        exit 2
      fi
      repo="$2"
      shift 2
      ;;
    --train-supervised)
      if [ -z "$train_id" ] || [ -n "$train_handoff" ] || [ -z "${2:-}" ]; then
        refuse "train_manifest_lock_unavailable: invalid supervisor handoff"
      fi
      train_handoff="$2"
      shift 2
      ;;
    --train)
      if [ $# -lt 2 ] || [ -z "$2" ]; then
        echo "roll-land: --train needs a train id" >&2
        exit 2
      fi
      train_id="$2"
      shift 2
      ;;
    --wt|--title)
      if [ $# -lt 2 ] || [ -z "$2" ]; then
        echo "roll-land: $1 needs a value" >&2
        exit 2
      fi
      case "$1" in
        --wt) wt_arg="$2" ;;
        --title) title_arg="$2" ;;
      esac
      shift 2
      ;;
    --)
      shift
      pos+=("$@")
      break
      ;;
    -*)
      echo "roll-land: unrecognized argument: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      pos+=("$1")
      shift
      ;;
  esac
done

if [ -z "$scratch" ]; then
  echo "roll-land: scratch required (--scratch or ROLL_SCRATCH)" >&2
  exit 2
fi
if [ -z "$repo" ]; then
  echo "roll-land: repo required (--repo or ROLL_REPO)" >&2
  exit 2
fi
if [ "$confirm_merge" -eq 0 ] && { [ -n "$sot" ] || [ -n "$packet" ]; }; then
  refuse "writeback options require --confirm-merge"
fi
if [ -n "$train_id" ]; then
  if [ "$dry_run" -eq 1 ] || [ "$open_mode" -eq 1 ] || [ "$confirm_merge" -eq 1 ] \
    || [ -n "$wt_arg" ] || [ -n "$title_arg" ] || [ "$allow_given" -eq 1 ] \
    || [ "$ci_wait_given" -eq 1 ] || [ -n "$decision_return" ] || [ "${#pos[@]}" -ne 0 ]; then
    refuse "roll_land_train_usage: --train <train id> takes only --scratch and --repo"
  fi
  if [ -z "$train_handoff" ]; then
    exec python3 -I -c "$TRAIN_STEP_PY" "$SCRIPT_DIR" supervise "$scratch" "$train_id" "$repo"
  fi
  train_ready
fi
if [ "${#pos[@]}" -lt 1 ]; then
  usage >&2
  exit 2
fi

id="${pos[0]}"
job_dir="$scratch/$id"
if [ -n "$title_arg" ] && [ "$open_mode" -eq 0 ]; then
  refuse "--title applies only to --open"
fi
case "$title_arg" in
  *$'\n'*|*$'\r'*) refuse "--title must be one line" ;;
esac
# A lane dispatched with roll-dispatch.sh --claude has its worktree wherever
# --wt put it and names it here; a nested-worktree lane keeps <scratch>/<id>/worktree.
if [ -n "$wt_arg" ]; then
  wt="$wt_arg"
else
  wt="$job_dir/worktree"
fi
if [ "$confirm_merge" -eq 0 ] && [ ! -d "$wt" ]; then
  if [ -n "$wt_arg" ]; then
    refuse "roll_land_wt_missing: --wt $wt is not a directory"
  fi
  refuse "roll_land_no_worktree: no worktree for $id: $job_dir/worktree is absent and no --wt PATH was given"
fi
pr_file="$job_dir/pr-number.txt"
seat_review_block="$job_dir/review-block.md"
pr_body="$job_dir/pr-body.md"
row_title="$job_dir/row-title.txt"
legacy_body=0
if [ ! -e "$pr_body" ] && [ -e "$wt/pr-body.md" ]; then
  pr_body="$wt/pr-body.md"
  legacy_body=1
  echo "warn: pr-body.md read from the worktree (legacy lane); write it to $job_dir/pr-body.md" >&2
fi

if [ "$open_mode" -eq 1 ]; then
  if [ "$dry_run" -eq 1 ]; then
    dry_print git -C "$wt" rev-list --count origin/main..HEAD
    dry_print git -C "$wt" status --porcelain
    dry_print git -C "$wt" diff --name-only origin/main..HEAD
    dry_print python3 "$PR_BODY_EDIT" - --check-body "$pr_body" --worktree "$wt" --base main --branch '<branch>'
    dry_print git -C "$wt" push -u origin HEAD
    plan_title="<row title from brief>"
    [ -z "$title_arg" ] || plan_title="$title_arg"
    dry_print gh pr create --repo "$repo" --draft --title "$plan_title" --body-file "$pr_body" --head "<branch>" --base main
    dry_print "$SCRIPT_DIR/row-item.sh" link-pr "$id" '<url from pr-url.txt>' --harness roll-land --agent "roll-land:$id"
    exit 0
  fi

  if [ ! -s "$pr_body" ]; then
    echo "no pr-body.md (expected $job_dir/pr-body.md)" >&2
    exit 2
  fi
  if [ -n "$title_arg" ]; then
    title="$title_arg"
    title_source="--title"
  else
    title_source="brief row title"
    title=$(python3 - "$job_dir" "$id" <<'PY'
import glob
import pathlib
import re
import sys

job, row = sys.argv[1:]
titles = set()
for name in glob.glob(str(pathlib.Path(job) / "brief-*.md")):
    for line in pathlib.Path(name).read_text(encoding="utf-8").splitlines():
        match = re.match(r"\|\s*" + re.escape(row) + r"\s*\|\s*\*\*(.+?)\*\*", line)
        if match:
            titles.add(match.group(1).strip())
if len(titles) != 1:
    sys.exit("missing or conflicting row title in brief-*.md")
print(titles.pop())
PY
    ) || refuse "roll_land_no_title: cannot derive row title from $job_dir/brief-*.md; a lane without a brief request table passes --title TEXT"
  fi
  if [ -e "$row_title" ] && [ "$(cat "$row_title")" != "$title" ]; then
    refuse "row-title.txt differs from $title_source"
  fi
  if [ -e "$wt/BLOCKED.md" ]; then
    echo "BLOCKED.md present" >&2
    cat "$wt/BLOCKED.md" >&2
    exit 3
  fi
  base=$(resolve_base) || refuse "could not resolve default branch"
  n=$(git -C "$wt" rev-list --count "origin/${base}..HEAD")
  if [ "$n" -ne 1 ]; then
    echo "expected 1 commit, got $n" >&2
    git -C "$wt" log --oneline "origin/${base}..HEAD" >&2
    exit 4
  fi
  tolerated_msgs='commit-msg.txt|commit-message.txt|\.commit-msg|commit-msg|\.cz[0-9]*-commit-msg|commit-msg\.md|COMMIT_MSG|\.commit_msg\.txt|commit-msg(-wt2?)?\.txt|commit-msg-(foundry|toolkit)\.txt'
  tolerated="^\?\? ($tolerated_msgs)\$"
  # Only a legacy lane keeps its body in the worktree; anywhere else a stray
  # pr-body.md is an untracked file and reads dirty.
  if [ "$legacy_body" -eq 1 ]; then
    tolerated="^\?\? (pr-body.md|$tolerated_msgs)\$"
  fi
  if git -C "$wt" status --porcelain | grep -v -E "$tolerated" | grep -q .; then
    echo "dirty tree:" >&2
    git -C "$wt" status --porcelain >&2
    exit 5
  fi
  if git -C "$wt" diff --name-only "origin/${base}..HEAD" | grep -E '^(\.git/|\.githooks)'; then
    echo "hook-vector touched" >&2
    exit 6
  fi
  br=$(git -C "$wt" branch --show-current)
  visibility=$(gh repo view "$repo" --json visibility --jq .visibility)
  public_flag=()
  if [ "$visibility" = PUBLIC ]; then
    public_flag=(--public)
  elif [ "$visibility" != PRIVATE ] && [ "$visibility" != INTERNAL ]; then
    refuse "unknown repository visibility: $visibility"
  fi
  python3 "$PR_BODY_EDIT" - --check-body "$pr_body" --worktree "$wt" --base "$base" --branch "$br" ${public_flag[@]+"${public_flag[@]}"} || refuse "invalid PR body"
  git -C "$wt" push -q -u origin "$br"
  url=$(gh pr create --repo "$repo" --draft --title "$title" --body-file "$pr_body" --head "$br" --base "$base")
  echo "$url" | tee "$job_dir/pr-url.txt"
  # Creation is irreversible. A failed ledger write is repaired by hand, never
  # by repeating --open (which would create another pull request).
  link_rc=0
  link_result=$("$SCRIPT_DIR/row-item.sh" link-pr "$id" "$url" --harness roll-land --agent "roll-land:$id" 2>&1) || link_rc=$?
  if [ "$link_rc" -ne 0 ] || [[ "$link_result" == *row_item_loop_managed* ]]; then
    printf 'roll-land: finding: open_pr_link_failed: %s; rerun: ' "${link_result%%$'\n'*}" >&2
    printf '%q ' "$SCRIPT_DIR/row-item.sh" link-pr "$id" "$url" --harness roll-land --agent "roll-land:$id" >&2
    printf '\n' >&2
  fi
  echo "${url##*/}" > "$job_dir/pr-number.txt"
  exit 0
fi

if [ ! -s "$pr_file" ]; then
  echo "roll-land: missing $pr_file" >&2
  exit 2
fi
pr=$(tr -d '[:space:]' < "$pr_file")

if [ "$confirm_merge" -eq 1 ]; then
  if [ -n "$sot" ]; then
    echo "roll-land: --sot is ignored (SOT-RETIRE1b)" >&2
  fi
  [ -n "$packet" ] || refuse "--confirm-merge requires --packet"
  if [ "$dry_run" -eq 1 ]; then
    dry_print gh pr view "$pr" --repo "$repo" --json mergedAt,mergeCommit,headRefOid
    dry_print python3 "$TOOLKIT_ROOT/skills/session-handoff/row_state_writeback.py" --row "$id" --pr "$repo#$pr" --head '<headRefOid>' --merged '<mergeCommit>' --decision-return "$decision_return" --receipts "${scratch%/}/receipts" --packet "$packet" --harness "${LEDGER_HARNESS:-roll-land}" --agent roll-land
    exit 0
  fi
  merge_view=$(gh pr view "$pr" --repo "$repo" --json mergedAt,mergeCommit,headRefOid)
  merge_fields=$(printf '%s' "$merge_view" | python3 -c 'import json,re,sys
data=json.load(sys.stdin)
head=data.get("headRefOid") or ""
commit=(data.get("mergeCommit") or {}).get("oid") or ""
if not data.get("mergedAt") or not re.fullmatch(r"[0-9a-fA-F]{7,40}", head) or not re.fullmatch(r"[0-9a-fA-F]{7,40}", commit):
    raise SystemExit("merge not confirmed")
print(head, commit)') || refuse "merge not confirmed"
  read -r confirmed_head confirmed_commit <<< "$merge_fields"
  writer_args=(--row "$id" --pr "$repo#$pr" --head "$confirmed_head" --merged "$confirmed_commit" --decision-return "$decision_return")
  writer_args+=(--packet "$packet" --receipts "${scratch%/}/receipts")
  # The writer copies the approved proposal into the ledger receipt; it does
  # not read or write the markdown decision value. A refusal fails this step.
  writer_args+=(--harness "${LEDGER_HARNESS:-roll-land}" --agent roll-land)
  if [ -n "${LEDGER_DB:-}" ]; then
    writer_args+=(--db "$LEDGER_DB")
  fi
  if ! python3 "$TOOLKIT_ROOT/skills/session-handoff/row_state_writeback.py" "${writer_args[@]}"; then
    echo "DECISIONS writeback failed: $id" >&2
    if ! grep -Fxq "DECISIONS writeback failed: $id" "$packet" 2>/dev/null; then
      printf 'DECISIONS writeback failed: %s\n' "$id" >> "$packet"
    fi
    exit 2
  fi
  if [ -n "${CLEANUP_ITEMS_REGISTRY:-}" ]; then
    sweep_rc=0
    sweep_deadline=$(python3 "$BOUNDED_RUN" --deadline-in "$CLEANUP_PLAN_SECONDS") || sweep_rc=$?
    if [ "$sweep_rc" -eq 0 ]; then
      python3 "$BOUNDED_RUN" "$sweep_deadline" -- \
        python3 -I "$SWEEP_HELPER" plan --registry "$CLEANUP_ITEMS_REGISTRY" --row "$id" \
        --cleanup-log "${scratch%/}/cleanup.log" || sweep_rc=$?
    fi
    if [ "$sweep_rc" -ne 0 ]; then
      printf 'warning: cleanup plan unavailable for row %s (exit %s)\n' "$id" "$sweep_rc" >&2
    fi
  fi
  exit 0
fi
if [ -e "$seat_review_block" ] || [ -L "$seat_review_block" ]; then
  printf 'roll-land: review-block.md is ignored; the review block is rendered from receipts\n' >&2
fi
review_block='<render directory>/review.md'

if [ "$dry_run" -eq 1 ]; then
  dry_print "$SCRIPT_DIR/row-item.sh" facts "$id" --pr "https://github.com/$repo/pull/$pr" --harness roll-land --agent "roll-land:$id"
  dry_print gh pr view "$pr" --repo "$repo" --json isDraft,headRefOid,headRefName
  dry_print git -C "$wt" rev-parse HEAD
  dry_print python3 "$SCRIPT_DIR/roll-prepare-decisions.py" "$id" "${decision_return:-${scratch%/}/$id/decision-return.md}" '<pre-flip head>' --pr "$repo#$pr" --check
  dry_print python3 -I "$SCRIPT_DIR/review_receipts.py" ready '<pre-flip head>' "${scratch%/}/receipts" "$pr" --repo "$repo" --render '<render directory>'
  dry_print python3 "$PR_OPTICS" --body "$review_block"
  dry_print python3 -I "$SCRIPT_DIR/roll_land_required.py" "$repo" "$pr" '<pre-flip head>' "$wt"
  printf 'DRY-RUN (only when the READY gate ends sol_refused) %s\n' "$(shell_line python3 "$PR_BODY_EDIT" "$pr" --repo "$repo" --prepend '<sol-refused line file>')"
  dry_print python3 "$PR_BODY_EDIT" "$pr" --repo "$repo" --append "$review_block"
  dry_print python3 "$PR_OPTICS" --repo "$repo" --pr "$pr"
  dry_print gh pr ready "$pr" --repo "$repo"
  dry_print gh pr view "$pr" --repo "$repo" --json isDraft,headRefOid,headRefName
  dry_print python3 -I "$SCRIPT_DIR/roll_land_required.py" --pin-identity "$repo" "$pr" '<identity pin file>'
  dry_print python3 -I "$SCRIPT_DIR/roll_land_required.py" --revalidate '<waited set>' "$repo" "$pr" '<flipped head>' "$wt"
  dry_print gh pr view "$pr" --repo "$repo" --json state,isDraft,headRefOid,headRefName,url,mergeStateStatus
  dry_print python3 -I "$SCRIPT_DIR/roll_land_required.py" --runs-verdict '<waited set>' "$repo" "$pr" '<flipped head>' "$wt" --pinned '<identity pin file>'
  dry_print gh pr view "$pr" --repo "$repo" --json state,isDraft,headRefOid,headRefName,url,mergeStateStatus
  dry_print python3 -I "$SCRIPT_DIR/roll_land_required.py" --runs-verdict '<waited set>' "$repo" "$pr" '<current PR head>' "$wt" --pinned '<identity pin file>'
  printf -v dry_ask 'DRY-RUN MERGE-ASK: %s #%s head=<current PR head> run=<newest bound run after READY of each required workflow> (<workflow name>)' "$repo" "$pr"
  render_lines "$dry_ask"
  exit 0
fi

# Item facts (the header's Item facts paragraph): one read-only call, before
# any GitHub read. Its stderr goes to a temp file so the one stdout line is
# parsed alone; the first stderr line names a refusal.
facts_pr_url="https://github.com/$repo/pull/$pr"
facts_fix="nothing was posted and the PR is still a draft"
facts_builder_fix="row-item.sh builder $id --round <N> (--envelope <scratch>/$id/run-r<N>.json | --built-by <model> --harness-label <harness>)"
if [ -z "${LEDGER_DB:-}" ]; then
  refuse "roll_land_ledger_unset: LEDGER_DB is not set, so the row's builder and decision facts cannot be read; $facts_fix. Set LEDGER_DB to the ledger that holds the row's item, then rerun roll-land"
fi
if ! facts_err_file=$(mktemp "${TMPDIR:-/tmp}/roll-land-facts.XXXXXX"); then
  refuse "roll_land_item_facts_unreadable: no temp file for the facts read; $facts_fix"
fi
facts_rc=0
facts_line=$("$SCRIPT_DIR/row-item.sh" facts "$id" --pr "$facts_pr_url" --harness roll-land --agent "roll-land:$id" </dev/null 2>"$facts_err_file") || facts_rc=$?
facts_err=$(head -n 1 "$facts_err_file" 2>/dev/null || true)
rm -f -- "$facts_err_file"
if [ "$facts_rc" -ne 0 ]; then
  case "$facts_err" in
    row_item_not_found|"row_item_not_found "*)
      refuse "roll_land_item_missing: no ledger item for row $id ($facts_err); $facts_fix. Create it with row-item.sh ensure, write its builder and decision facts, then rerun roll-land"
      ;;
  esac
  refuse "roll_land_item_facts_unreadable: row-item.sh facts exited $facts_rc: ${facts_err:-no reason printed}; $facts_fix"
fi
facts_re='^facts item=([^ ]+) builder=(0|[1-9][0-9]*) builder_malformed=(0|[1-9][0-9]*) decided=(0|[1-9][0-9]*) decisions_none=([01]) pr_links=(0|[1-9][0-9]*) pr_match=([01])$'
if ! [[ "$facts_line" =~ $facts_re ]]; then
  refuse "roll_land_item_facts_unreadable: the facts line is outside its grammar: $facts_line; $facts_fix"
fi
facts_item="${BASH_REMATCH[1]}"
facts_builder="${BASH_REMATCH[2]}"
facts_malformed="${BASH_REMATCH[3]}"
facts_decided="${BASH_REMATCH[4]}"
facts_decisions_none="${BASH_REMATCH[5]}"
facts_pr_links="${BASH_REMATCH[6]}"
facts_pr_match="${BASH_REMATCH[7]}"
# The item is the row's own (rm-<id> or <id>), and a match needs a link.
if { [ "$facts_item" != "$id" ] && [ "$facts_item" != "rm-$id" ]; } \
  || { [ "$facts_pr_match" = 1 ] && [ "$facts_pr_links" = 0 ]; }; then
  refuse "roll_land_item_facts_unreadable: the facts line is outside its grammar: $facts_line; $facts_fix"
fi
if [ "$facts_builder" = 0 ]; then
  if [ "$facts_malformed" != 0 ]; then
    refuse "roll_land_item_facts_malformed: builder: item $facts_item holds $facts_malformed malformed note(s) under a builder key and no valid builder fact; $facts_fix. Write the fact under the next round number or the right model: $facts_builder_fix, then rerun roll-land"
  fi
  refuse "roll_land_item_facts_missing: builder: item $facts_item has no builder fact; $facts_fix. Write it: $facts_builder_fix, then rerun roll-land"
fi
if [ "$facts_decided" = 0 ] && [ "$facts_decisions_none" = 0 ]; then
  refuse "roll_land_item_facts_missing: decisions: item $facts_item has no decided: note and no decisions-none note; $facts_fix. Write each decision as an item note that starts decided:, or run row-item.sh decisions-none $id, then rerun roll-land"
fi
if [ "$facts_pr_match" != 1 ]; then
  refuse "roll_land_item_pr_mismatch: item $facts_item has no link matching $facts_pr_url (pr_links=$facts_pr_links); $facts_fix. Run row-item.sh link-pr $id $facts_pr_url --harness roll-land --agent roll-land:$id, then rerun roll-land"
fi

# The pre-flip snapshot: one read of the PR's draft state, head and branch,
# taken before anything is posted. The review gate below runs on this head,
# and the read-back after the flip must show the same head, so a push after
# this read is refused there and nothing is certified. Every step between
# this read and gh pr ready is one the gate or the flip needs, which keeps
# that span short.
if ! pre_ready_view=$(gh pr view "$pr" --repo "$repo" --json isDraft,headRefOid,headRefName); then
  exit_7 "roll-land: could not read the PR draft state before marking it ready; retry roll-land"
fi
if ! pre_ready_fields=$(printf '%s' "$pre_ready_view" | python3 -c 'import json,re,sys
data=json.load(sys.stdin)
is_draft=data.get("isDraft") if isinstance(data, dict) else None
head=data.get("headRefOid") if isinstance(data, dict) else None
head_ref=data.get("headRefName") if isinstance(data, dict) else None
if (
    not isinstance(is_draft, bool)
    or not isinstance(head, str)
    or not re.fullmatch(r"[0-9a-fA-F]{40}", head)
    or not isinstance(head_ref, str)
    or not head_ref
    or "\t" in head_ref
):
    raise SystemExit(1)
print("{}\t{}\t{}".format("true" if is_draft else "false", head, head_ref))' 2>/dev/null); then
  exit_7 "roll-land: could not parse the PR draft state, head, and branch before marking it ready; retry roll-land"
fi
IFS=$'\t' read -r was_draft pre_ready_head pre_ready_ref <<< "$pre_ready_fields"
# Only the run that flips the PR ready certifies. A PR that is already ready
# was flipped by an earlier run, and nothing binds that READY event to the
# head the PR held then, so a rerun never certifies: not when CI is green, and
# not when the head is unchanged.
if [ "$was_draft" != true ]; then
  exit_7 "roll-land: roll_land_rerun_requires_reflip: PR $pr is already ready; only the run that flips it ready certifies. Fix: gh pr ready $pr --repo $repo --undo, then rerun roll-land"
fi
local_head=$(git -C "$wt" rev-parse HEAD)
if [ "$local_head" != "$pre_ready_head" ]; then
  exit_7 "roll-land: local HEAD does not match the PR head recorded before READY; refresh the worktree and retry"
fi
# Read-only preparation preflight: the same return and value parser the
# post-merge writer uses. Never seed a proposal here after review.
preflight_return="${decision_return:-${scratch%/}/$id/decision-return.md}"
if ! python3 "$SCRIPT_DIR/roll-prepare-decisions.py" "$id" "$preflight_return" "$pre_ready_head" --pr "$repo#$pr" --check >&2; then
  refuse "roll_land_decisions_unprepared: proposal missing, malformed or drifted at $pre_ready_head; nothing was posted and the PR is still a draft"
fi
# The review gate (R2): the PR goes READY, and so its one full-tier run
# starts, only when the snapshot head holds a clean two-family receipt pair
# in the review runner's store, <scratch>/receipts: one receipt per family
# naming that head, none with an open BUG, held to the merge check's
# per-head predicate (review_receipts.py ready). The receipts must name
# $repo, the repository the snapshot was read from, as their pr_repo: a
# store shared across repositories can hold another repository's pull
# request with this number and head. Any refusal, a missing or refused
# store included, stops here with nothing posted or flipped.
receipts_store="${scratch%/}/receipts"
# The Sol refusal pair's body line, when the READY gate passes on it.
sol_refused_line=""
if ! review_dir=$(mktemp -d "${TMPDIR:-/tmp}/roll-land-review.XXXXXX"); then
  refuse "review_render_unwritable: private render directory"
fi
review_block="$review_dir/review.md"
cleanup_review() {
  rm -f -- "$review_dir/review.md" "$review_dir/sol-line"
  rmdir -- "$review_dir" 2>/dev/null || true
}
trap cleanup_review EXIT
if ready_reason=$(python3 -I "$SCRIPT_DIR/review_receipts.py" ready "$pre_ready_head" "$receipts_store" "$pr" --repo "$repo" --render "$review_dir"); then
  case "$ready_reason" in
    *" sol_refused")
      if [ "$ready_reason" != "ok ready head=$pre_ready_head families=claude sol_refused" ]; then
        refuse "roll_land_reviews_not_clean: unexpected READY gate line: $ready_reason; nothing was posted and the PR is still a draft"
      fi
      if ! sol_refused_line=$(cat "$review_dir/sol-line"); then
        refuse "roll_land_sol_refused_line_unavailable: ${sol_refused_line:-review_receipts.py sol-refused-line failed}; nothing was posted and the PR is still a draft"
      fi
      ;;
  esac
else
  # The delta carry: only a head whose one missing family is GPT's is read again.
  carry_line=""
  case "$ready_reason" in
    "receipt_one_family_only: have claude, need claude and gpt on $pre_ready_head ("*)
      carry_line=$(carry_delta_ready "$pre_ready_head") || carry_line=""
      ;;
  esac
  case "$carry_line" in
    review_render_*) refuse "$carry_line; nothing was posted and the PR is still a draft" ;;
  esac
  if [ -z "$carry_line" ]; then
    refuse "roll_land_reviews_not_clean: ${ready_reason:-review_receipts.py ready failed}; nothing was posted and the PR is still a draft: review head $pre_ready_head in both families (no open BUG), then rerun roll-land"
  fi
  # The carry reader's closed grammar names the earlier reviewed head. As
  # merge-pr requires, its stored proposal must be byte-identical, dates too.
  if ! [[ "$carry_line" =~ $CARRY_DELTA_READY_LINE ]]; then
    refuse "roll_land_decisions_unprepared: malformed carry line; nothing was posted and the PR is still a draft"
  fi
  carried_head="${BASH_REMATCH[4]}"
  if ! python3 "$SCRIPT_DIR/roll-prepare-decisions.py" "$id" "$preflight_return" "$pre_ready_head" --pr "$repo#$pr" --check --carried "$carried_head" >&2; then
    refuse "roll_land_decisions_unprepared: carried proposal missing or different at $carried_head; nothing was posted and the PR is still a draft"
  fi
  render_lines "roll-land: review gate: delta carry: $carry_line" >&2
fi
# Both ordinary READY and delta carry rendered the documents they certified
# in their gate process, before returning success. Optics precedes every edit.
block_optics_rc=0
python3 "$PR_OPTICS" --body "$review_block" >&2 || block_optics_rc=$?
case "$block_optics_rc" in
  0|3) ;;
  *) refuse "public-optics check failed on rendered review (exit $block_optics_rc) before it was posted; nothing was written to the PR: fix the receipt text (or pattern-list error), then rerun roll-land" ;;
esac
# The required workflows: exactly the ones merge-pr.sh requires for the
# snapshot head and the PR's base. roll_land_required.py makes merge-pr.sh's
# reads (the PR state, then the changed files of the comparison of its base
# and head, with the same 300-file cap) and decides with review_receipts.py's
# expected_workflows over the row worktree's objects at that head. A workflow
# whose paths filter matches no changed file never starts a run, so it is not
# waited for; the helper prints one `roll-land: skipped:` line for it. A
# workflow with no paths filter stays required. A read it cannot make exactly
# refuses here by the reader's name (workflow_paths_unreadable for a filter
# or trigger it cannot read, an out-of-grammar paths-ignore pattern among them;
# compare_files_capped, pr_files_count_mismatch or pr_files_unresolved for the
# file list; pr_base_not_default for a base that is not the repository's
# default branch, which merge-pr.sh's state_gate refuses too), with nothing
# posted and the PR still a draft, so before any wait. A selection with no
# required workflow refuses here the same way: roll_land_no_required_workflow
# (every workflow file at the head is skipped by its trigger or its paths
# filter), or `no workflow file at SHA`, since there is no run to certify.
# The two later reads refuse an empty recompute, or an empty waited set, by
# that name too, through not_certified. The flip's read-back
# must show this same head, so the set is the certified head's. This is the
# waited set: the two later reads below must compute it again exactly.
if ! required_workflows=$(python3 -I "$SCRIPT_DIR/roll_land_required.py" "$repo" "$pr" "$pre_ready_head" "$wt"); then
  refuse "${required_workflows:-roll_land_required_failed: roll_land_required.py printed no reason}; nothing was posted and the PR is still a draft"
fi
# SOL_LINE_BODY_PY <reader> <line file>, with the PR's `gh pr view --json
# body` on stdin: whether the line in <line file> is one of the body's
# visible lines, read by review_receipts.visible_lines, the reader
# merge-pr.sh's gate uses. It exits 0 when it is and 1 when it is not. An
# unreadable body or line exits 2.
SOL_LINE_BODY_PY='import importlib.util,json,sys
reader_path, line_path = sys.argv[1:3]
try:
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    with open(line_path, encoding="utf-8") as handle:
        line = handle.read()
except (OSError, ValueError):
    raise SystemExit(2)
if not isinstance(data, dict) or "body" not in data:
    raise SystemExit(2)
body = data["body"] if isinstance(data["body"], str) else ""
if line.endswith("\n"):
    line = line[:-1]
if not line or "\n" in line or "\r" in line:
    raise SystemExit(2)
spec = importlib.util.spec_from_file_location("roll_land_body_reader", reader_path)
reader = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(reader)
visible = line in reader.visible_lines(body)
raise SystemExit(0 if visible else 1)'
# The Sol refusal pair's line goes into the body first, through the same
# helper's --prepend mode, at the top of the body, so merge-pr.sh's gate
# finds it among the visible lines. The helper reads the current body itself,
# after its draft-state read, so an edit saved while that read ran is kept.
# A line already visible there is not written again, so a rerun adds no
# second copy; the helper skips nothing on its own. The body is then read
# back, and a line that is not among its visible lines refuses before the
# flip.
if [ -n "$sol_refused_line" ]; then
  sol_line_file=$(mktemp "${TMPDIR:-/tmp}/roll-land-sol-refused.XXXXXX") \
    || refuse "roll_land_sol_refused_line_unwritten: mktemp failed; nothing was posted and the PR is still a draft"
  printf '%s\n' "$sol_refused_line" > "$sol_line_file"
  if ! sol_body_json=$(gh pr view "$pr" --repo "$repo" --json body); then
    rm -f -- "$sol_line_file"
    refuse "roll_land_sol_refused_line_unwritten: could not read the PR body; nothing was posted and the PR is still a draft: rerun roll-land"
  fi
  sol_line_rc=0
  python3 -I -c "$SOL_LINE_BODY_PY" "$SCRIPT_DIR/review_receipts.py" "$sol_line_file" <<< "$sol_body_json" || sol_line_rc=$?
  case "$sol_line_rc" in
    0) ;;
    1)
      sol_edit_rc=0
      python3 "$PR_BODY_EDIT" "$pr" --repo "$repo" --prepend "$sol_line_file" > /dev/null || sol_edit_rc=$?
      if [ "$sol_edit_rc" -ne 0 ]; then
        rm -f -- "$sol_line_file"
        refuse "roll_land_sol_refused_line_unwritten: pr_body_edit.py exited $sol_edit_rc; the PR is still a draft: rerun roll-land"
      fi
      ;;
    *)
      rm -f -- "$sol_line_file"
      refuse "roll_land_sol_refused_line_unwritten: could not read the line or the PR body (exit $sol_line_rc); nothing was posted and the PR is still a draft: rerun roll-land"
      ;;
  esac
  # Read the body back: the line must be among its visible lines now.
  sol_check_rc=0
  if sol_body_json=$(gh pr view "$pr" --repo "$repo" --json body); then
    python3 -I -c "$SOL_LINE_BODY_PY" "$SCRIPT_DIR/review_receipts.py" "$sol_line_file" <<< "$sol_body_json" || sol_check_rc=$?
  else
    sol_check_rc=3
  fi
  rm -f -- "$sol_line_file"
  if [ "$sol_check_rc" -ne 0 ]; then
    refuse "roll_land_sol_refused_line_hidden: the line review_receipts.py sol-refused-line derived is not among the visible lines of the PR body read back after the edit (check exit $sol_check_rc), so merge-pr.sh would refuse it; the PR is still a draft: put the line above the first HTML comment, link reference or fence, then rerun roll-land"
  fi
fi
python3 "$PR_BODY_EDIT" "$pr" --repo "$repo" --append "$review_block" > /dev/null
# Then the PR body as it will read at READY, every commit message and this
# account's own comments, for every repository visibility, with the same exit
# handling. The review block already passed on its own, so a hit here is in
# the rest of the body or in a commit message.
optics_rc=0
python3 "$PR_OPTICS" --repo "$repo" --pr "$pr" >&2 || optics_rc=$?
case "$optics_rc" in
  0|3) ;;
  *) refuse "public-optics check failed (exit $optics_rc) on the PR text above; the review block is already on the PR and passed its own check, so leave it as it is: edit the PR body outside it, or fix the commit message, pattern list or gh error named above, then rerun roll-land" ;;
esac
if ! retire_reason=$(python3 -c "$RETIRE_BASELINE_PY" "$scratch" "$id" 2>/dev/null); then
  retire_lines=("roll-land: prior READY baseline path is not a stable regular file; refusing before READY")
  if [ -n "$retire_reason" ]; then
    retire_lines+=("roll-land: reason: $retire_reason")
  fi
  exit_7 "${retire_lines[@]}"
fi
# gh pr ready changes only the draft state. No commit is created or pushed,
# so the head the review receipts name stays the PR head.
if ! gh pr ready "$pr" --repo "$repo" >&2; then
  exit_7 "roll-land: could not mark the PR ready; retry roll-land"
fi
post_ready_view=$(gh pr view "$pr" --repo "$repo" --json isDraft,headRefOid,headRefName) || post_ready_view=""
if ! post_ready_head=$(printf '%s' "$post_ready_view" | python3 -c 'import json,sys
try:
    data=json.load(sys.stdin)
except ValueError:
    raise SystemExit(1)
if not isinstance(data, dict) or data.get("isDraft") is not False:
    raise SystemExit(1)
head=data.get("headRefOid")
if not isinstance(head, str) or not head or data.get("headRefName") != sys.argv[1]:
    raise SystemExit(1)
print(head)' "$pre_ready_ref" 2>/dev/null); then
  exit_7 "roll-land: PR is ready but its draft state, head and branch could not be read back after the flip; convert it to draft and rerun roll-land"
fi
if [ "$post_ready_head" != "$pre_ready_head" ]; then
  exit_7 "roll-land: PR head changed across the READY flip (was $pre_ready_head, now $post_ready_head); nothing is certified; convert it to draft and rerun roll-land"
fi
# The baseline records the flipped head for display only. Certification
# never reads it.
if ! python3 -c "$WRITE_BASELINE_PY" "$scratch" "$id" "$pre_ready_head"; then
  exit_7 "roll-land: PR is ready but its READY baseline path was not exclusive; convert it to draft and rerun roll-land"
fi

# The head read back after the flip, equal to the head read before it: the
# only head this run certifies.
flipped_head="$post_ready_head"

# From here the PR is ready, flipped by this run, and a rerun never certifies,
# so every exit that prints no MERGE-ASK names the undo-then-reflip fix.
# not_certified <rc> [<reason line>...]: print the reason lines, then the fix,
# through render_lines. An exit 7 is recorded in cleanup.log like exit_7's,
# reasons and fix together.
not_certified() {
  local rc="$1"
  shift
  local fix="roll-land: not certified: PR $pr is ready, and only the run that flips it ready certifies. Fix: gh pr ready $pr --repo $repo --undo, then rerun roll-land"
  if [ "$rc" -eq 7 ]; then
    exit_7 "$@" "$fix"
  fi
  render_lines "$@" "$fix" >&2
  exit "$rc"
}

# The identity pin: merge-pr.sh's identity query (head branch, labels, head
# repository, head OID), read once right after the read-back by
# roll_land_required.py --pin-identity into a new file in a private temporary
# directory this run removes when it exits. Every verdict call reads the same
# query again and binds runs only when both reads agree and name the flipped
# head (merge_pr_runs.bound_identity), so a renamed branch, a fork head or a
# moved head refuses there. The gh pr view headRefName never feeds the binding.
if ! pin_dir=$(mktemp -d "${TMPDIR:-/tmp}/roll-land-pin.XXXXXX"); then
  not_certified 7 "roll-land: could not create a private directory for the identity pin"
fi
pin_file="$pin_dir/identity.json"
trap 'cleanup_review; rm -f -- "$pin_file"; rmdir -- "$pin_dir" 2>/dev/null || true' EXIT
if ! pin_reason=$(python3 -I "$SCRIPT_DIR/roll_land_required.py" --pin-identity "$repo" "$pr" "$pin_file"); then
  not_certified 7 "roll-land: ${pin_reason:-roll_land_required_failed: roll_land_required.py printed no reason}"
fi

# The required set again, right after the read-back and before the wait.
# roll_land_required.py --revalidate makes the same reads for the flipped
# head (the PR state, then its compare file list) and the same selection,
# printing no skipped lines. A set that differs from the waited set, as a
# sorted path list, refuses roll_land_required_set_moved, so a retarget or a
# changed file list between the pre-flip read and the flip refuses at once
# instead of waiting for a run that will not start. A base that is not the
# default branch refuses pr_base_not_default. A recompute that cannot be made
# refuses by its reader's name and never falls back to the waited set. Only
# the set is compared: a new baseRefOid that selects the same workflows passes.
if ! required_flipped=$(python3 -I "$SCRIPT_DIR/roll_land_required.py" --revalidate "$required_workflows" "$repo" "$pr" "$flipped_head" "$wt"); then
  not_certified 7 "roll-land: ${required_flipped:-roll_land_required_failed: roll_land_required.py printed no reason}"
fi

# verdict_call: one roll_land_required.py --runs-verdict call on the flipped
# head, merge-pr's direct-path verdict: its stdout into $verdict (rows on
# green, else one reason line; its stderr, already rendered, goes straight to
# roll-land's stderr and never into $verdict) and its exit status into
# $verdict_rc: 0 green, CI_PENDING_RC not_yet, anything else refused.
verdict_call() {
  verdict_rc=0
  verdict=$(python3 -I "$SCRIPT_DIR/roll_land_required.py" --runs-verdict "$required_workflows" "$repo" "$pr" "$flipped_head" "$wt" --pinned "$pin_file") || verdict_rc=$?
}

# The wait. The flip starts the post-READY runs, and they take minutes, so
# this run asks for the verdict at a fixed interval while it is not_yet, and
# stops at the --ci-wait-min bound with the last verdict's reason. Each poll
# reads the PR head first, so a push during the wait is refused by name at
# once. A refused verdict, a failed read from GitHub among them, is retried,
# 8 tries in all, 2 seconds apart.
ci_wait_sleeps=$((ci_wait_min * 60 / CI_WAIT_INTERVAL_SECONDS))
ci_waits=0
refusals=0
verdict=""
verdict_rc=2
while :; do
  view_json=$(gh pr view "$pr" --repo "$repo" --json state,isDraft,headRefOid,headRefName,url,mergeStateStatus) || view_json=""
  if [ -z "$view_json" ]; then
    verdict="could not read PR $pr from GitHub"
    verdict_rc=2
  elif ! head_oid=$(printf '%s' "$view_json" | python3 -c 'import json,sys
data=json.load(sys.stdin)
head=data.get("headRefOid") if isinstance(data, dict) else None
if (
    not isinstance(data, dict)
    or data.get("state") != "OPEN"
    or data.get("isDraft") is not False
    or not isinstance(head, str)
    or not head
):
    raise SystemExit(1)
print(head)' 2>/dev/null); then
    not_certified 7 "roll-land: PR must be open and ready with a readable head before CI can be certified"
  elif [ "$head_oid" != "$flipped_head" ]; then
    not_certified 7 "roll-land: roll_land_head_changed_after_ready: PR head $head_oid is not the head this run flipped ready ($flipped_head); nothing is certified"
  else
    verdict_call
  fi
  if [ "$verdict_rc" -ne 0 ]; then
    if [ "$verdict_rc" -eq "$CI_PENDING_RC" ]; then
      if [ "$ci_waits" -ge "$ci_wait_sleeps" ]; then
        not_certified 7 "roll-land: ${verdict:-roll_land_required_failed: roll_land_required.py printed no reason}" \
          "roll-land: not certified; CI still pending on the current PR head sha $flipped_head after $ci_wait_min min"
      fi
      ci_waits=$((ci_waits + 1))
      sleep "$CI_WAIT_INTERVAL_SECONDS"
      continue
    fi
    refusals=$((refusals + 1))
    if [ "$refusals" -ge 8 ]; then
      not_certified 7 "roll-land: ${verdict:-roll_land_required_failed: roll_land_required.py printed no reason}"
    fi
    sleep 2
    continue
  fi
  head_oid="$flipped_head"

  # Read the PR head again just before the MERGE-ASK: a push during
  # certification leaves CI certified on a head that is no longer the PR head.
  final_view=$(gh pr view "$pr" --repo "$repo" --json state,isDraft,headRefOid,headRefName,url,mergeStateStatus) || final_view=""
  final_head=$(printf '%s' "$final_view" | python3 -c 'import json,sys
data=json.load(sys.stdin)
head=data.get("headRefOid") if isinstance(data, dict) else None
if not isinstance(head, str) or not head:
    raise SystemExit(1)
print(head)' 2>/dev/null) || final_head=""
  if [ "$final_head" != "$head_oid" ]; then
    not_certified 7 "roll-land: PR head changed during CI certification (was $head_oid, now ${final_head:-unreadable}); nothing is certified"
  fi
  # The verdict once more, after the final head read and before the MERGE-ASK:
  # recompute the required set and judge current runs through the same direct
  # path. Pending resumes the wait only within its existing budget; a refusal
  # exits at once. MERGE-ASK rows are this call's, never the earlier poll's.
  # A change after these reads is merge-pr.sh's to catch with its own reads.
  verdict_call
  if [ "$verdict_rc" -eq "$CI_PENDING_RC" ] && [ "$ci_waits" -lt "$ci_wait_sleeps" ]; then
    ci_waits=$((ci_waits + 1))
    sleep "$CI_WAIT_INTERVAL_SECONDS"
    continue
  fi
  if [ "$verdict_rc" -ne 0 ]; then
    not_certified 7 "roll-land: ${verdict:-roll_land_required_failed: roll_land_required.py printed no reason}"
  fi
  # The merge state comes from the same final view. GitHub may still report
  # pending checks or be computing it after a green verdict.
  merge_state=$(printf '%s' "$final_view" | python3 -c 'import json,sys
data=json.load(sys.stdin)
merge_state=data.get("mergeStateStatus") if isinstance(data, dict) else None
print(merge_state if isinstance(merge_state, str) else "")' 2>/dev/null) || merge_state=""
  merge_allowed=0
  if [ "$merge_state" = CLEAN ]; then
    merge_allowed=1
  elif [ "$merge_state" != UNKNOWN ]; then
    case "$merge_state" in
      ''|*[!A-Z_]*)
        ;;
      *)
        allow_rest="${allow_merge_state},"
        while [ -n "$allow_rest" ]; do
          allow_item="${allow_rest%%,*}"
          allow_rest="${allow_rest#*,}"
          allow_item="${allow_item#"${allow_item%%[![:space:]]*}"}"
          allow_item="${allow_item%"${allow_item##*[![:space:]]}"}"
          if [ -n "$allow_item" ] && [ "$allow_item" = "$merge_state" ]; then
            merge_allowed=1
            break
          fi
        done
        ;;
    esac
  fi
  if [ "$merge_allowed" -ne 1 ]; then
    case "$merge_state" in
      UNSTABLE|BLOCKED|UNKNOWN)
        if [ "$ci_waits" -lt "$ci_wait_sleeps" ]; then
          ci_waits=$((ci_waits + 1))
          sleep "$CI_WAIT_INTERVAL_SECONDS"
          continue
        fi
        ;;
    esac
    if [ -z "$merge_state" ] || [ "$merge_state" = UNKNOWN ]; then
      echo "roll-land: merge state UNKNOWN (GitHub still computing; retry)" >&2
      not_certified 2
    fi
    not_certified 2 "roll-land: merge state $merge_state"
  fi
  break
done

# The MERGE-ASK lines, typed: the final verdict's stdout on green holds only
# "<run id>TAB<workflow>" rows, one per required workflow. Each line is built
# only from validated fields: the PR number and the run id as positive
# integers, the head as 40 lowercase hex, and a non-empty workflow name the
# helper checked with is_flagged. Every row is checked before any line
# prints, and each line prints and is logged through render_lines.
merge_asks=()
while IFS=$'\t' read -r run_id workflow; do
  [ -n "$run_id$workflow" ] || continue
  if ! [[ "$run_id" =~ ^[1-9][0-9]*$ ]] || ! [[ "$pr" =~ ^[1-9][0-9]*$ ]] \
    || ! [[ "$head_oid" =~ ^[0-9a-f]{40}$ ]] || [ -z "$workflow" ] || [[ "$workflow" == *$'\t'* ]]; then
    not_certified 7 "roll-land: roll_land_merge_ask_field_invalid: a verdict row for PR $pr at head $head_oid is not a positive run id and a workflow name; nothing is certified"
  fi
  printf -v merge_ask 'MERGE-ASK: %s #%s head=%s run=%s (%s)' "$repo" "$pr" "$head_oid" "$run_id" "$workflow"
  merge_asks+=("$merge_ask")
done <<< "$verdict"
for merge_ask in ${merge_asks[@]+"${merge_asks[@]}"}; do
  rendered_ask=$(render_lines "$merge_ask")
  printf '%s\n' "$rendered_ask"
  cleanup_log "$rendered_ask"
done

# The merge line comes after every MERGE-ASK and only from fields certified or
# validated here. Its --items value is the row id byte for byte and names one
# item: no `,`, rm- prefix, round suffix or trimming. A finding does not revoke
# the certification above;
# it fails closed only for this convenience line. The URL parser exits 1 with
# its refusal named; its stderr is dropped because the finding below prints
# that same name once, rendered and logged like every other roll-land line.
items_reason=""
if ! items_reason=$(python3 -I -c "$ITEMS_PROBLEM_PY" "$SCRIPT_DIR" "$id" 2>/dev/null); then
  rendered_finding=$(render_lines "roll-land: finding: roll_land_merge_line_items_invalid: ${items_reason:-items grammar could not be checked}")
  printf '%s\n' "$rendered_finding" >&2
  cleanup_log "$rendered_finding"
  exit 0
fi
final_url=$(printf '%s' "$final_view" | python3 -c 'import json,sys
data=json.load(sys.stdin)
url=data.get("url") if isinstance(data, dict) else None
if not isinstance(url, str) or not url:
    raise SystemExit("roll_land_merge_line_url_invalid: final PR URL is unreadable")
print(url)' 2>/dev/null) || final_url=""
expected_url="https://github.com/$repo/pull/$pr"
if [ -z "$final_url" ]; then
  rendered_finding=$(render_lines "roll-land: finding: roll_land_merge_line_url_invalid: final PR URL is unreadable")
  printf '%s\n' "$rendered_finding" >&2
  cleanup_log "$rendered_finding"
  exit 0
fi
if [ "$final_url" != "$expected_url" ]; then
  rendered_finding=$(render_lines "roll-land: finding: roll_land_merge_line_url_invalid: expected $expected_url, got $final_url")
  printf '%s\n' "$rendered_finding" >&2
  cleanup_log "$rendered_finding"
  exit 0
fi
merge_command=$(shell_line "$TOOLKIT_ROOT/scripts/merge-pr.sh" "$final_url" "$head_oid" --receipts "$receipts_store" --items "$id")
rendered_next=$(render_lines "roll-land: next: $merge_command")
printf '%s\n' "$rendered_next" >&2
cleanup_log "$rendered_next"
exit 0
