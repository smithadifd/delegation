#!/usr/bin/env bash
# Allow rule for the installed fixed path (add to Claude Code permissions):
# Bash(<install-root>/scripts/check-patched-tree.sh *)
#
# scripts/check-patched-tree.sh — run the reviewed-patch gate on a builder's
# patch before hand-back, changing nothing in the worktree.
#
#   check-patched-tree.sh <patch> <worktree> --scratch DIR [--base <commit>]
#
# The builder of an authority-text row writes its change as a patch in the
# hand-back directory instead of editing the file. This command builds the
# worktree's HEAD plus that patch in a scratch clone under --scratch, with the
# patch applied strictly (no offset, whitespace exact) to the clone's index and
# worktree, restores the gate's pinned checkers from HEAD, and runs the
# PATCH_GATE text checks the patch's paths select: the same gate
# (review_receipts.py patched_tree_gate) `scripts/review run --patch` and
# scripts/apply-reviewed-patch.sh run. The clone is removed when the gate ends.
# Pass a --scratch outside the worktree (the hand-back directory is the place).
#
# --base <commit> builds the scratch clone at that commit instead of HEAD: the
# patch is applied strictly there, the pinned checkers are restored from there,
# and the same checks run. It is for a builder that already committed the
# change, with the patch written against an earlier commit; no worktree of that
# commit is needed. The value is exactly one full 40-hex lowercase commit id,
# given at most once, naming a commit in the worktree's objects that is HEAD or
# an ancestor of HEAD (git merge-base --is-ancestor, read when the gate runs).
# Any doubt about it refuses; the gate never falls back to HEAD. Without
# --base the gate runs on HEAD, as before.
#
# A checker is applicable when its path is a regular file at the merge-base
# of HEAD with origin's default branch (refs/remotes/origin/HEAD), or at the
# construction head (HEAD or --base). If the default branch or merge-base
# cannot be read, every checker is applicable, as before filtering.
# Unreadable checker trees or objects still refuse. Neither the branch nor
# the patch can disable a checker carried at the start. A selected checker
# absent at both the start and construction head emits:
#
#   check-patched-tree: skip <name> <path> (not a regular file at start <commit>)
#
# Applicable checkers still refuse patch_gate_check_missing when missing or
# non-regular at the construction head or in the scratch tree. The success
# line below lists only checks run, with the same grammar as before.
#
# Exit 0 passed, with one line on stdout to paste into the hand-back beside the
# patch path and its sha256:
#
#   check-patched-tree: ok sha256=<digest of the patch bytes> head=<HEAD> checks=<name>,<name>,...
#
# With --base the line also names the commit the gate ran on, after head=:
#
#   check-patched-tree: ok sha256=<digest> head=<HEAD> base=<commit> checks=<name>,...
#
# Exit 2 refused, changing nothing, with `check-patched-tree: refused: <reason>`
# on stderr: a usage error (--scratch is required); a symlinked, missing,
# unreadable or empty patch; a worktree that is not a git top level, or has any
# change or untracked file; a --scratch that is a symlink or inside the
# worktree; and every refusal of the gate itself (patch_not_at_head,
# patch_gate_failed, patch_gate_touches_checker, patch_gate_check_missing,
# patch_gate_scratch_failed, patch_gate_check_timeout, and a patch path
# outside the worktree). With --base: patch_gate_base_invalid (a value that is
# not one full 40-hex lowercase commit id, such as a short id, a ref name or an
# empty value; a missing value; --base given twice), patch_gate_base_missing
# (no such commit in the worktree's objects) and patch_gate_base_not_ancestor
# (a commit that is neither HEAD nor an ancestor of HEAD); a patch that does
# not apply at --base refuses patch_not_at_head. A refused patch is fixed
# before hand-back.
#
# The patch bytes are read once; the digest and the gate use those bytes.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
exec python3 -I "$here/check_patched_tree.py" "$@"
