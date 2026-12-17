#!/usr/bin/env python3
"""Read a row's gate base record, <scratch>/dispatch/<row>.base.

usage: row_base.py read --record P --scratch S --root W --root G --root H

The record is one line: a full 40-hex commit id, then a newline. It is written
once per row, before any lane of the row runs, by scripts/roll-dispatch.sh (both
modes) or by the row's first scripts/lane-launch.sh --kind build launch. This
reader never writes, replaces or removes it. The first --root is the worktree;
the commit checks run there. The other roots are the git common dir and the
hand-back dir; the record must lie outside all of them.

The checks run in this order; the first that fails sets the exit status:
  7  unconfined     the record's resolved directory is not <realpath S>/dispatch,
                    or the record lies inside a --root. The directory is
                    resolved; the record itself is not followed.
  3  missing        nothing exists at the record path
  4  malformed      not a regular file holding exactly one 40-hex id and a
                    newline; it is opened O_RDONLY|O_NOFOLLOW|O_NONBLOCK, so a
                    symlink or a FIFO is refused without blocking
  5  not_a_commit   the id names no commit in the worktree
  6  not_ancestor   the id is not an ancestor of the worktree's HEAD
  0  the record is valid; the id is printed on stdout
  2  usage
"""

from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
import sys

EXIT_CODES = {"missing": 3, "malformed": 4, "not_a_commit": 5, "not_ancestor": 6, "unconfined": 7}


class RecordRefused(Exception):
    """The record cannot be used; args[0] names the reason."""


def _confined(record: str, scratch: str, roots: list[str]) -> bool:
    real = os.path.join(os.path.realpath(os.path.dirname(record)), os.path.basename(record))
    if os.path.dirname(real) != os.path.join(os.path.realpath(scratch), "dispatch"):
        return False
    for root in roots:
        root = os.path.realpath(root)
        if os.path.commonpath([real, root]) == root:
            return False
    return True


def _read(record: str) -> str:
    try:
        fd = os.open(record, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise RecordRefused("malformed") from None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise RecordRefused("malformed")
        data = handle.read(42)
    if not re.fullmatch(rb"[0-9a-f]{40}\n", data):
        raise RecordRefused("malformed")
    return data.decode("ascii").strip()


def _git(worktree: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", worktree, *args], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True)


def read_record(record: str, scratch: str, roots: list[str]) -> str:
    """The recorded id, or RecordRefused naming the first check that failed."""
    if not _confined(record, scratch, roots):
        raise RecordRefused("unconfined")
    if not os.path.lexists(record):
        raise RecordRefused("missing")
    oid = _read(record)
    worktree = roots[0]
    kind = _git(worktree, "cat-file", "-t", oid)
    if kind.returncode != 0 or kind.stdout.strip() != "commit":
        raise RecordRefused("not_a_commit")
    if _git(worktree, "merge-base", "--is-ancestor", oid, "HEAD").returncode != 0:
        raise RecordRefused("not_ancestor")
    return oid


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="row_base.py", description=__doc__.split("\n\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    read = commands.add_parser("read", help="validate the record and print its id")
    read.add_argument("--record", required=True)
    read.add_argument("--scratch", required=True)
    read.add_argument("--root", action="append", required=True,
                      help="the worktree first, then the git common dir and the hand-back dir")
    args = parser.parse_args(argv)
    try:
        oid = read_record(args.record, args.scratch, args.root)
    except RecordRefused as exc:
        return EXIT_CODES[exc.args[0]]
    print(oid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
