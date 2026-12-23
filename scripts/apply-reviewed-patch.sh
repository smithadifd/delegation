#!/usr/bin/env bash
# Allow rule for the installed fixed path (add to Claude Code permissions):
# Bash(<install-root>/scripts/apply-reviewed-patch.sh *)
#
# scripts/apply-reviewed-patch.sh — apply a unified diff to a worktree only
# when both reviews of the pull request's head approved that exact diff.
#
#   apply-reviewed-patch.sh <patch> <worktree> --receipts DIR --pr <PR URL> \
#       [--hardening VALUE]...
#
# This is the single path by which an edit to authority text (permission
# settings, rules files, guard code) reaches a worktree: the builder writes
# the diff into its hand-back instead of editing the file, both reviews name
# the diff's sha256 in their receipts, and this command applies it. One allow
# line for this fixed script replaces a per-file edit rule for every such file.
#
# Indexed local receipts bind this HEAD, repository, exact patch bytes and the
# patch-path tier. Independently admitted review records are also required,
# including for zero findings. LEDGER_DB must name an absolute admitted database,
# and PATH must discover the supported ledger-hooks plugin's bin/ledger. Its root,
# database and documents must pass shipped StoreCheck; no checkout-ledger fallback.
# No PR body or metadata is fetched, and gh is never called by the apply.
# --pr must be https://github.com/<owner>/<repo>/pull/<n>, for the repository
# the worktree's origin remote names (origin in its https, git@ or ssh://
# GitHub form); owner and repository compare without regard to case. Every
# counted receipt must also name that repository as its pr_repo.
# Alongside two complete families, a known BUG count, no symlinks and the
# runner's exact index binding, every receipt on the head must carry
# `reviewed_patch_sha256` equal to the sha256 of the patch file's bytes.
# Every counted receipt must also reach the review tier the patch's own paths
# need (a renamed file counts by its old and new path); the pull request's
# full file list is checked at merge, not here.
#
# Every open block in every effective same-head round must be a located carry,
# with an integer raised_round from 1 below its receipt round and an exact
# open_bugs inventory. An own-round block is never lifted, even with a standing
# grant or a planted raised_round (receipt_open_bug).
# The port supplies the deciding receipts and exact original inline documents,
# standing exact-origin waiver proofs and document-derived hardening coverage.
# Each harden root needs a distinct child whose creation source is exactly
# <PR-item>:harden:<origin-id> and whose current child-of parent is the PR item;
# the PR item cannot cover itself. Repeated lane observations count once.
# Every local open block/harden root must occur in the port evidence. The port
# also asks earlier same-head rounds: a carried block there needs a standing
# waiver grant at the head (else open_bug_unwaived), a harden there a covered
# child (else hardening_missing). Such a round counts only as a tail bound to
# the local store; the apply never decides on it.
#
# For at least one tagged release after this cutover, body Waiver: lines and all
# --hardening operands are ignored. Exactly one static legacy_review_lines_ignored
# warning follows argument/store/URL validation, even without legacy input or on
# later refusal. Values are consumed but never parsed or echoed. They cannot
# repair absent records: use the responsible admitted ledger workflow, then rerun.
#
# Before the worktree changes, the patched-tree gate (review_receipts.py
# patched_tree_gate) builds the head plus the patch in a scratch clone under
# the temp directory and runs the PATCH_GATE text checks the patch's paths
# select, with only the checkers the table pins, restored from the head.
# A checker is applicable if its path is a regular file at the merge-base of
# HEAD with origin's default branch (refs/remotes/origin/HEAD), or at the head.
# If the default branch or merge-base cannot be read, every selected checker
# runs as before filtering; a missing checker still refuses patch_gate_check_missing.
#
# The receipt store is checked first, before the --pr URL, the patch or the
# worktree, by the check `review_receipts.py store` runs: it refuses a store
# that overlaps a lane-writable, temp or Claude sandbox write root the reader
# can name, a missing or unreadable index, and any receipt file the index does
# not name at its path and sha256 or that has a second link. Pass the store
# `scripts/review run` wrote, never a copy or hand-built one; the runner
# refuses, before any lane launches, a scratch under a temp root this check
# refuses (its default under $TMPDIR included), so give it a durable
# --scratch or REVIEW_SCRATCH.
#
# Order: argv, receipt store, PR URL, compatibility warning, exact patch/clean
# worktree/origin/paths, indexed receipt validation, local block eligibility,
# records admission/item/deciding documents, open_bugs, hardening, tracked paths,
# strict apply --check, scratch gate, fresh local/item/records recheck, final apply.
# Missing/malformed records fail closed with the port/loader's named refusal
# (records_unavailable, ledger_db_relative, ledger_plugin_missing, admission,
# receipt/document/version/settlement, open_bug_unwaived, grant_proof_invalid,
# grant_lookup_failed, hardening_missing and other port reasons).
# Adapter refusals: records_token_unrecognized, records_answer_invalid,
# apply_records_receipts_mismatch, records_moved_before_apply, records_read_failed.
# Existing patch, receipt, store and worktree refusals stay, including:
# a --pr that is not a pull request URL (pr_url_invalid); a worktree whose
# origin is missing or not a GitHub URL (pr_repo_unknown) or names another
# repository (pr_repo_mismatch); a receipt naming no repository
# (receipt_repo_unknown) or another one (receipt_repo_mismatch);
# a patch the gate refuses (a failed check, a patch touching a gate checker, a
# checker missing at the head, a scratch failure, a check over its budget);
# a symlinked, missing or empty patch; a patch
# renaming a file out of the guard set; a patch touching a path
# outside the worktree, under .git or not tracked; a patch that does not apply cleanly
# at the lines it states (an offset is refused, and context whitespace must match
# exactly); a worktree that is not a git top level, or has any change or untracked file.
# The patch bytes are read once; the digest, the checks and the apply all use
# those bytes. The apply leaves the change uncommitted for the caller.
# It changes no tracked file outside the worktree it was given (the gate's
# scratch clone is its own, under the temp directory) and never commits,
# pushes or merges.
#
# Commit it alone, as one commit on the reviewed head, and push. Then run each
# lane's next round with --base <the reviewed head> and no --patch: the review
# runner checks that the new head's only parent is the reviewed head and that its
# tree is that head plus exactly this patch, and refuses by name otherwise.
#
# Exit 0: exactly one stdout line ending hardening=<distinct authoritative harden
# root count>. Exit 2: empty stdout, one final single-line named stderr refusal
# after the optional static warning. Success leaves HEAD unchanged and writes no
# application records. A stop after final apply leaves an uncommitted patch;
# rerunning refuses worktree_dirty. The final recheck narrows the authority window,
# not an atomic cross-process lock; the target worktree still needs one caller.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
exec python3 -I "$here/apply_reviewed_patch.py" "$@"
