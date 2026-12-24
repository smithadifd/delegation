#!/usr/bin/env bash
# scripts/train-pr.sh — a merge train: one CI run on the predicted final tree
# of 2 to 6 approved, path-disjoint pull requests. Public train execution
# through merge-pr.sh remains suspended.
#
#   train-pr.sh form  --receipts DIR --scratch DIR [--member-receipts <PR URL>=<DIR>]...
#                     --member-items <PR URL>=<ID[,ID]> ...
#                     <PR URL> <full 40-hex sha> [<PR URL> <sha>]...
#   train-pr.sh land  --receipts DIR --scratch DIR <train id>
#   train-pr.sh close --receipts DIR --scratch DIR <train id>
#   train-pr.sh abort --receipts DIR --scratch DIR <train id> --reason <token>
#   train-pr.sh ready --receipts DIR --scratch DIR <train id>
#
# Each member is a literal pull request URL and the full sha of its reviewed
# head, as merge-pr.sh takes them; nothing is guessed. DIR is the train's home
# receipt store, the one `scripts/review run` wrote for this seat
# (`<scratch>/receipts`), and --scratch is its parent, where the open marker
# (`trains/open.json`), manifest (`trains/<id>/train.json`) and `trains.log`
# live. Each operation holds the persistent `trains/<id>/.lock`. Never
# remove it: `train_manifest_busy` refuses immediately; retry explicitly
# when the other operation ends. `train_manifest_lock_unavailable` means
# ownership could not be established safely. Every verb takes the home store.
# A member reviewed in another seat's
# store names it at `form` with `--member-receipts <PR URL>=<DIR>` (repeatable,
# once per member): that store is checked before admission
# (`train_member_store_refused: #N`) and recorded as the member's `receipts`; the
# train commit's `Train-Stores:` trailer binds it by digest, with the
# member's recorded approval, and its `Train-Home-Store:` trailer binds the
# home store by digest. A URL that is no
# member's refuses `train_member_receipts_unknown`, a second one for a member
# `train_member_receipts_duplicate`. Stores are provenance, never approval.
#
# `form` requires authenticated LEDGER_DB records through round cap, with
# the ordinary native proof for earlier approvals. It rechecks state and
# comparison files, not CI or merge intent. Every member's head must match
# the given sha and its approval must cover both families. The file lists are
# pairwise disjoint (renames at both paths), main since each member's
# merge-base touches none of its paths, their union is under the comparison
# cap, no member touches a path that must land alone, and each predicted tree
# is a clean `git merge-tree --write-tree` whose diff from the one before has
# exactly the member's paths and its reviewed verbatim patch-id, and at least
# one workflow runs on the members' paths (review_receipts.expected_workflows
# at the train head, recorded in the manifest). Then it
# writes a pending record naming the branch (`state: pending`), pushes one
# train commit (the final tree, its one parent main's tip) to `train/<id>`,
# opens a DRAFT pull request for it labelled `train` (never merged), and
# rewrites the record `formed`. A failure after the pending record is an
# abort: the train pull request is closed, the branch the record names is
# deleted, and the record reads `state: aborted`.
# One line on success: `TRAIN formed: train#<T> head=<sha> tree=<tree>
# members=#a,#b workflows=<name>,<name>`, then any
# `train_related_warning: #a #b <dir>/` lines.
#
# `form` requires exactly one --member-items mapping per member. The ordered
# IDs must pass review-gate grammar and toolkit closability checks before
# locking (`train_member_items_unknown`, `train_member_items_duplicate`,
# `train_member_items_missing`, `train_member_items_invalid`).
# `land` prepares the next member and prints a preparatory command:
#   <this directory>/merge-pr.sh <url> <head> --items <ids> --train <manifest>
# It repeats ledger admission on the reviewed and update heads and compares
# approval and carry evidence. It refuses `train_manifest_store_unbound`,
# `train_manifest_approval_unbound` or `train_manifest_home_unbound` when the
# train head's trailers do not bind the member to that store and approval and
# the train to the manifest's home store. The printed command still refuses
# `train_merge_unsupported`.
# Its first word is the absolute path of the merge-pr.sh beside this script,
# never a PATH lookup. It writes to GitHub only after the train is open and
# the member is next, the base branch is exactly where the train's last
# landing left it, no completed run on a landed member has a failed job, and
# the train pull request reads open and not a draft (`train_pr_draft`: run
# `ready` first). Then, only when the reviewed head is behind, `gh pr
# update-branch`, at most once per main tip within the settle time
# (TRAIN_UPDATE_SETTLE, 120 seconds): the request is recorded as the
# member's `update_requested` first, and a stale read of the old head inside
# that time refuses `train_update_pending` with no second call; once the
# settle time has passed and the head still reads the reviewed head, `land`
# makes one new call and records the request again. The landing head must have
# the parents (reviewed head, tip) and the member's predicted tree, or the
# member leaves the train (`left` in the manifest) and the train halts
# (`state: halted`, `halt_reason: member_left #N`): every later member's
# predicted tree holds the change that left, so no later member is prepared
# and every later `land` refuses `train_halted: member_left #N`. The next
# step is `abort`, then a new train. The update's own unfinished runs are
# cancelled, and the landing head is recorded as the member's `update_head`.
#
# `close` needs every member landed (a halted train can only be aborted) and
# the last landed member's
# landed commit to have its predicted tree; it closes the train pull request
# with the landed table as its comment, deletes the train branch and releases
# the marker. `abort` closes the train pull request with its reason, deletes the
# train branch, logs in `<scratch>/trains.log` and releases the marker;
# landed members stay landed. It also ends a formation that did not finish
# (a pending record), and releases a marker left with no record or a finished
# one (`TRAIN released: <id> (<state>|no record)`). A competing abort refuses
# busy. A crash can leave a log append without a finished record; remote
# completion is not guaranteed. Both verbs delete only their recorded
# branch, `train/<id>`, when `ls-remote` lists it.
# The train_pending and train_pr_draft refusals, land's train_member_refused
# (`; next: fix #N and run land again, or abort the train: <command>`), a
# closed train's train_not_open (its lock still held; the command releases
# it) and the abort hint after a member leaves print a command that starts
# with the absolute path of this script, never a PATH lookup. A member
# refused at form names no abort, since no train exists yet: `; next: drop
# #N from the members (it takes the per-PR path) or fix it, then run form
# again`.
#
# scripts/train_pr.py holds the checks and documents every refusal.
# Refusals are `train-pr: refused: <reason>` on stderr.
# Exit 0 done; 2 refused; 3 (form only) refused and a rollback step failed
# (named on `train-pr: rollback_failed:` lines).
#
# `ready` runs `roll-land.sh --train <id>` (scratch and repo from the train)
# and relays its output and exit code: the READY flip of the train pull
# request when it is a draft, then the certificate on its head, whose tree
# must be the train's final tree at every read. It prints
# `TRAIN-ASK: <repo> train#<T> head=<sha> tree=<tree> run=<id> (<workflow>)`
# for each expected workflow (exit 0), `TRAIN-RED: train#<T> run=<id>
# jobs=<names>` (exit 7) or `train_ci_pending: ...` (exit 75). No
# ready_for_review event yet (`train_ready_event_missing`: GitHub's timeline
# can lag the flip) is also exit 75, not a refusal: run `ready` again. It does not
# wait: the seat waits for CI and runs `ready` again, which certifies a ready
# train without a new flip, at the latest attempt of each run.
set -euo pipefail

usage() {
  echo "usage: train-pr.sh form --receipts DIR --scratch DIR [--member-receipts <PR URL>=<DIR>]... --member-items <PR URL>=<ID[,ID]> ... <PR URL> <full sha> [<PR URL> <full sha>]..." >&2
  echo "       train-pr.sh land|close|ready --receipts DIR --scratch DIR <train id>" >&2
  echo "       train-pr.sh abort --receipts DIR --scratch DIR <train id> --reason <token>" >&2
}

[ "$#" -ge 1 ] || { usage; exit 2; }
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
case "$1" in
  form|land|close|abort|ready)
    exec python3 -I "$here/train_pr.py" "$@"
    ;;
  *)
    usage
    exit 2
    ;;
esac
