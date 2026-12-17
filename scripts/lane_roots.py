#!/usr/bin/env python3
"""Per-seat registry of lane worktree roots.

This module is the single definition of the registry format; readers (the
orchestrator's cleanup step, and any guard that decides whether a worktree may
be removed) rely on this description and nothing else.

File: <scratch>/lane-roots.tsv  (scratch is the seat's durable scratch dir)

Tab-separated, UTF-8, one header line then one line per worktree root:

    path <TAB> repo <TAB> branch <TAB> created_at

  path        absolute, symlink-resolved worktree root the lane runs in
  repo        absolute path of the primary clone that owns the worktree
              (the directory to pass to `git -C <repo> worktree remove <path>`);
              derived from the git common dir's parent, never supplied
  branch      branch checked out at registration, or "(detached)"
  created_at  UTC timestamp, YYYY-MM-DDTHH:MM:SSZ

Only the toplevel of a LINKED worktree of a normal clone is registered. The
primary checkout, a subdirectory of any worktree, a worktree of a bare repo
and a submodule are refused by name (see below) and nothing is written.

Rules: a row is written once per path, when a lane is launched into it. A later
launch into the same path (a fix round, a review lane) adds no row. Rows are
only ever appended; nothing edits or deletes one. Readers must use this file
and never a glob over worktree directories.

Usage:
    lane_roots.py register --scratch DIR --path P --branch B
        prints "added" or "exists"; exit 0. Exit 2 on a bad argument or a
        refusal, with one of these names on stderr:
          lane_roots_not_linked_worktree  P is not the toplevel of a linked worktree
          lane_roots_bare_repo            the owning repo is bare (no clone to name)
          lane_roots_submodule            P is inside a submodule
          lane_roots_repo_underivable     the common dir is not <clone>/.git
    lane_roots.py list --scratch DIR
        prints the data rows (no header).
"""
import argparse
import datetime
import fcntl
import os
import subprocess
import sys

REGISTRY = "lane-roots.tsv"
HEADER = "path\trepo\tbranch\tcreated_at"


def _clean(field):
    if not field or "\t" in field or "\n" in field or "\r" in field:
        raise ValueError("field must be non-empty and free of tabs and newlines")
    return field


class Refused(ValueError):
    """A path that must not be registered; the message is the refusal name."""


def _git(path, *args):
    done = subprocess.run(
        ["git", "-C", path, *args], capture_output=True, text=True
    )
    if done.returncode != 0:
        raise Refused("lane_roots_not_linked_worktree")
    return done.stdout.strip()


def resolve_repo(path):
    """Return the owning clone for `path`, or raise Refused with the reason."""
    top = _git(path, "rev-parse", "--show-toplevel")
    if os.path.realpath(top) != os.path.realpath(path):
        raise Refused("lane_roots_not_linked_worktree")
    if _git(path, "rev-parse", "--show-superproject-working-tree"):
        raise Refused("lane_roots_submodule")
    git_dir = _git(path, "rev-parse", "--path-format=absolute", "--git-dir")
    common = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if os.path.realpath(git_dir) == os.path.realpath(common):
        raise Refused("lane_roots_not_linked_worktree")
    bare = subprocess.run(
        ["git", "-C", path, "config", "--bool", "--get", "core.bare"],
        capture_output=True, text=True,
    )
    if bare.stdout.strip() == "true":
        raise Refused("lane_roots_bare_repo")
    common = os.path.realpath(common)
    if os.path.basename(common) != ".git":
        raise Refused("lane_roots_repo_underivable")
    return os.path.dirname(common)


def register(scratch, path, branch, now=None):
    path, branch = _clean(path), _clean(branch)
    if not os.path.isabs(path):
        raise ValueError("path must be absolute")
    path = os.path.realpath(path)
    repo = _clean(resolve_repo(path))
    os.makedirs(scratch, exist_ok=True)
    reg = os.path.join(scratch, REGISTRY)
    stamp = (now or datetime.datetime.now(datetime.timezone.utc)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    # The lock file is separate so parallel launches serialize the whole
    # check-then-append, and the registry itself is only ever appended to.
    with open(reg + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = ""
        if os.path.exists(reg):
            with open(reg, encoding="utf-8") as stream:
                existing = stream.read()
        rows = existing.splitlines()
        if any(row.split("\t")[0] == path for row in rows[1:]):
            return "exists"
        out = ""
        if not existing:
            out += HEADER + "\n"
        elif not existing.endswith("\n"):
            out += "\n"
        out += "\t".join((path, repo, branch, stamp)) + "\n"
        with open(reg, "a", encoding="utf-8") as stream:
            stream.write(out)
    return "added"


def rows(scratch):
    reg = os.path.join(scratch, REGISTRY)
    if not os.path.exists(reg):
        return []
    with open(reg, encoding="utf-8") as stream:
        return [line.rstrip("\n") for line in stream.readlines()[1:]]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    reg = sub.add_parser("register")
    reg.add_argument("--scratch", required=True)
    reg.add_argument("--path", required=True)
    reg.add_argument("--branch", required=True)
    lst = sub.add_parser("list")
    lst.add_argument("--scratch", required=True)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code
    try:
        if args.cmd == "register":
            print(register(args.scratch, args.path, args.branch))
        else:
            for row in rows(args.scratch):
                print(row)
    except (ValueError, OSError) as exc:
        print("lane_roots: %s" % exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
