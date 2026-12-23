#!/usr/bin/env python3
"""Check a patch on the worktree's head (or --base) before hand-back; the contract is in check-patched-tree.sh."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from apply_reviewed_patch import first_line, git, read_patch, worktree_top  # noqa: E402
from review_receipts import Refusal, patched_tree_gate, refuse  # noqa: E402

USAGE = "usage: check-patched-tree.sh <patch> <worktree> --scratch DIR [--base <commit>]"
# The gate's scratch tree, under --scratch; removed when the gate ends.
COPY = "patched-tree"
# The one form a --base value takes: a full lowercase commit id.
BASE_ID = re.compile(r"[0-9a-f]{40}")


def parse_args(argv: list) -> tuple:
    """The patch, the worktree, --scratch, and --base (None when it is not given)."""
    positional = []
    scratch = None
    base = None
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--scratch":
            if index + 1 >= len(argv) or scratch is not None or not argv[index + 1]:
                refuse(USAGE)
            scratch = argv[index + 1]
            index += 2
        elif arg == "--base":
            if base is not None:
                refuse("patch_gate_base_invalid: --base given more than once")
            if index + 1 >= len(argv):
                refuse("patch_gate_base_invalid: --base needs a value (a full 40-hex lowercase commit id)")
            value = argv[index + 1]
            if not BASE_ID.fullmatch(value):
                refuse("patch_gate_base_invalid: %r (not a full 40-hex lowercase commit id)" % value)
            base = value
            index += 2
        elif arg.startswith("-"):
            refuse(USAGE)
        else:
            positional.append(arg)
            index += 1
    if len(positional) != 2 or scratch is None:
        refuse(USAGE)
    return positional[0], positional[1], scratch, base


def scratch_dir(path: str, top: str) -> str:
    """The --scratch directory: never a symlink, never inside the worktree."""
    absolute = os.path.abspath(path)
    try:
        mode = os.lstat(absolute).st_mode
    except FileNotFoundError:
        mode = None
    except OSError as exc:
        refuse("scratch_unusable: %s (%s)" % (path, exc))
    if mode is not None and not stat.S_ISDIR(mode):
        refuse("scratch_unusable: %s is %s" % (path, "a symlink" if stat.S_ISLNK(mode) else "not a directory"))
    resolved = os.path.realpath(absolute)
    if os.path.commonpath([top, resolved]) == top:
        refuse("scratch_in_worktree: %s (the gate's clone would dirty %s)" % (path, top))
    return absolute


def base_commit(top: str, base: str, head: str) -> str:
    """`base`, once it names a commit in the worktree's objects that is `head` or an ancestor of it.

    Both reads are live, at use time, with replace refs ignored. Any doubt
    refuses; nothing falls back to `head`.
    """
    shown = git(top, ["--no-replace-objects", "rev-parse", "--verify", "--quiet", base + "^{commit}"])
    if shown.returncode != 0 or shown.stdout.decode("utf-8", "replace").strip() != base:
        refuse("patch_gate_base_missing: %s (no such commit in %s)" % (base, top))
    ancestor = git(top, ["--no-replace-objects", "merge-base", "--is-ancestor", base, head])
    if ancestor.returncode == 1:
        refuse("patch_gate_base_not_ancestor: %s (not HEAD %s or an ancestor of it)" % (base, head))
    if ancestor.returncode != 0:
        refuse("patch_gate_base_missing: %s (git merge-base: %s)" % (base, first_line(ancestor.stderr)))
    return base


def check(argv: list) -> str:
    patch, worktree, scratch, base = parse_args(argv)
    data = read_patch(patch)
    digest = hashlib.sha256(data).hexdigest()
    top = worktree_top(worktree)
    scratch = scratch_dir(scratch, top)
    head_run = git(top, ["rev-parse", "--verify", "HEAD^{commit}"])
    head = head_run.stdout.decode("utf-8", "replace").strip()
    if head_run.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", head):
        refuse("worktree_head_unreadable: %s" % worktree)
    # The commit the gate builds at: HEAD, or the checked --base.
    target = head if base is None else base_commit(top, base, head)
    try:
        results = patched_tree_gate(top, target, data, os.path.join(scratch, COPY))
    except OSError as exc:
        refuse("patch_gate_scratch_failed: %s: %s" % (type(exc).__name__, exc))
    ran_on = "" if base is None else " base=%s" % base
    return "check-patched-tree: ok sha256=%s head=%s%s checks=%s" % (
        digest, head, ran_on, ",".join(result.name for result in results)
    )


def main() -> int:
    try:
        print(check(sys.argv[1:]))
    except Refusal as refusal:
        print("check-patched-tree: refused: %s" % refusal, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
