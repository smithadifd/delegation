#!/usr/bin/env python3
"""Make a git-less mutation copy of a worktree's HEAD, or run a command in one.

    mut-copy.sh <WT> <name>
    mut-copy.sh run <WT> <name> -- <command...>

The first form makes <WT>/.mut/<name>/ from `git archive` of HEAD, with no git
directory, writes <WT>/.mut/.gitignore holding `*`, and ties the copy to HEAD:
every path `git ls-tree -r HEAD` lists must be in the copy with the bytes of
its blob (compared by `git hash-object`), and the copy holds no other file. On
success it prints one line, `mut-copy: ok <copy> head=<sha> paths=<n>`.

The second form runs <command...> with the copy as its working directory and
GIT_CEILING_DIRECTORIES=<WT>, set here, so no git command run through it can
discover the worktree's git directory: a copy sits inside the worktree, and a
plain git command run in it finds the worktree's own .git.

<WT> is the absolute path of a worktree's root; <name> is letters, digits and
hyphens. Everything this writes is under <WT>/.mut/. A refusal exits 2 with
`mut-copy: <reason>: <detail>` as its first stderr line:

  mut_copy_usage               the arguments are not one of the two forms
  mut_copy_worktree_invalid    <WT> is not absolute, holds a colon, or is not
                               the root of a git worktree
  mut_copy_name_invalid        <name> is outside letters, digits and hyphens
  mut_copy_mut_dir_invalid     <WT>/.mut is a symlink or not a directory
  mut_copy_worktree_dirty      the worktree has a change or an untracked file
                               (the first one is named)
  mut_copy_exists              <WT>/.mut/<name> already exists
  mut_copy_ignore_file_invalid <WT>/.mut/.gitignore exists and is not `*`
  mut_copy_git_failed          a git or tar step failed
  mut_copy_gitlink             HEAD holds a submodule, which a copy cannot hold
  mut_copy_tie_mismatch        a HEAD path is missing from the copy or differs;
                               the detail is its tie line, `<blob> <path>`
  mut_copy_tie_extra           the copy holds a path HEAD does not
  mut_copy_missing             `run` names a copy that does not exist
  mut_copy_ceiling_differs     `run` found GIT_CEILING_DIRECTORIES already set
                               to something other than <WT>
  mut_copy_git_env_set         `run` found a variable that points git at a
                               repository (GIT_DIR and the like) already set

A refusal after extraction began leaves nothing under <WT>/.mut/<name>: the
extraction happens in a hidden folder beside it (a leading dot, so never a copy
name), which a second stderr line names and which is left for inspection.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
import tempfile

EXIT_REFUSED = 2
NAME_RE = re.compile(r"[A-Za-z0-9-]+")
IGNORE_TEXT = b"*\n"
SYMLINK_MODE = "120000"
GITLINK_TYPE = "commit"
# Each of these points git at a repository whatever the working directory, so
# with any of them set the ceiling would not keep a command away from <WT>.
GIT_LOCATION_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)


class Refused(Exception):
    def __init__(self, reason: str, detail: str, note: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail
        self.note = note


def _git_env() -> dict[str, str]:
    """The environment for this helper's own git calls: no lock taken, no location override."""
    env = {name: value for name, value in os.environ.items() if name not in GIT_LOCATION_VARS}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def git(wt: str, *args: str, stdin: bytes | None = None) -> bytes:
    done = subprocess.run(
        ["git", "-C", wt, *args],
        input=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_git_env(),
    )
    if done.returncode != 0:
        why = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise Refused("mut_copy_git_failed", "git %s: %s" % (args[0], why[0] if why else "exit %d" % done.returncode))
    return done.stdout


def check_worktree(wt: str) -> None:
    if not os.path.isabs(wt) or ":" in wt or "\n" in wt:
        raise Refused("mut_copy_worktree_invalid", "%s is not an absolute path without a colon" % wt)
    try:
        top = git(wt, "rev-parse", "--show-toplevel").decode("utf-8").rstrip("\n")
    except Refused as exc:
        raise Refused("mut_copy_worktree_invalid", "%s is not a git worktree: %s" % (wt, exc.detail)) from None
    if top != wt:
        raise Refused("mut_copy_worktree_invalid", "%s is not the worktree root %s" % (wt, top))


def check_name(name: str) -> None:
    if not NAME_RE.fullmatch(name):
        raise Refused("mut_copy_name_invalid", "%r is not letters, digits and hyphens" % name)


def mut_dir(wt: str, create: bool) -> str:
    path = os.path.join(wt, ".mut")
    if os.path.islink(path) or (os.path.lexists(path) and not os.path.isdir(path)):
        raise Refused("mut_copy_mut_dir_invalid", "%s is a symlink or not a directory" % path)
    if create and not os.path.lexists(path):
        os.mkdir(path)
    return path


def write_ignore_file(mut: str) -> None:
    path = os.path.join(mut, ".gitignore")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except FileExistsError:
        info = os.lstat(path)
        with open(path, "rb") as stream:
            held = stream.read() if stat.S_ISREG(info.st_mode) else None
        if held != IGNORE_TEXT:
            raise Refused("mut_copy_ignore_file_invalid", "%s does not hold the single line *" % path) from None
        return
    with os.fdopen(fd, "wb") as stream:
        stream.write(IGNORE_TEXT)


def check_clean(wt: str) -> None:
    status = git(wt, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none")
    if status:
        first = status.split(b"\0", 1)[0].decode("utf-8", "replace")
        raise Refused("mut_copy_worktree_dirty", first)


def head_tree(wt: str, head: str) -> list[tuple[str, str, str, str]]:
    """(mode, type, blob, path) for every entry of HEAD's tree, recursively."""
    entries = []
    for record in git(wt, "ls-tree", "-r", "-z", "--full-tree", head).split(b"\0"):
        if not record:
            continue
        meta, path = record.split(b"\t", 1)
        mode, kind, blob = meta.decode("ascii").split(" ")
        entries.append((mode, kind, blob, path.decode("utf-8", "surrogateescape")))
    return entries


def extract(wt: str, head: str, into: str) -> None:
    archive = subprocess.Popen(
        ["git", "-C", wt, "-c", "core.autocrlf=false", "archive", "--format=tar", head],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_git_env(),
    )
    untar = subprocess.run(["tar", "-x", "-f", "-", "-C", into], stdin=archive.stdout, capture_output=True)
    archive.stdout.close()
    archive_err = archive.stderr.read()
    archive.stderr.close()
    if archive.wait() != 0:
        raise Refused("mut_copy_git_failed", "git archive: %s" % archive_err.decode("utf-8", "replace").strip())
    if untar.returncode != 0:
        raise Refused("mut_copy_git_failed", "tar -x: %s" % untar.stderr.decode("utf-8", "replace").strip())


def copied_paths(root: str) -> set[str]:
    """Every non-directory entry under root, as a path relative to root."""
    found = set()
    for here, dirs, files in os.walk(root):
        for entry in [*dirs, *files]:
            full = os.path.join(here, entry)
            if os.path.islink(full) or not os.path.isdir(full):
                found.add(os.path.relpath(full, root))
    return found


def blob_of(wt: str, path: str, symlink: bool) -> str:
    """`git hash-object` of one copied path: its bytes, or a symlink's target."""
    if symlink:
        target = os.fsencode(os.readlink(path))
        return git(wt, "hash-object", "--no-filters", "--stdin", stdin=target).decode("ascii").strip()
    return git(wt, "hash-object", "--no-filters", "--", path).decode("ascii").strip()


def tie(wt: str, head: str, copy: str) -> int:
    """Refuse on the first path where the copy and HEAD differ; return the path count."""
    entries = head_tree(wt, head)
    expected = {path: (mode, kind, blob) for mode, kind, blob, path in entries}
    present = copied_paths(copy)
    files = [path for path in expected if expected[path][0] != SYMLINK_MODE and expected[path][1] != GITLINK_TYPE]
    # One hash-object call for every regular file whose name fits a line.
    batch = [path for path in files if "\n" not in path and os.path.isfile(os.path.join(copy, path))
             and not os.path.islink(os.path.join(copy, path))]
    hashes = {}
    if batch:
        listing = "".join(os.path.join(copy, path) + "\n" for path in batch).encode("utf-8", "surrogateescape")
        out = git(wt, "hash-object", "--no-filters", "--stdin-paths", stdin=listing).decode("ascii").split()
        hashes = dict(zip(batch, out))
    for path in sorted(set(expected) | present):
        if path not in expected:
            raise Refused("mut_copy_tie_extra", path)
        mode, kind, blob = expected[path]
        if kind == GITLINK_TYPE:
            raise Refused("mut_copy_gitlink", "%s %s" % (blob, path))
        on_disk = os.path.join(copy, path)
        symlink = mode == SYMLINK_MODE
        if path not in present or os.path.islink(on_disk) != symlink or not (symlink or os.path.isfile(on_disk)):
            raise Refused("mut_copy_tie_mismatch", "%s %s" % (blob, path))
        actual = hashes.get(path) or blob_of(wt, on_disk, symlink)
        if actual != blob:
            raise Refused("mut_copy_tie_mismatch", "%s %s" % (blob, path))
    return len(entries)


def make_copy(wt: str, name: str) -> str:
    check_worktree(wt)
    check_name(name)
    mut = mut_dir(wt, create=False)
    check_clean(wt)
    head = git(wt, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    mut = mut_dir(wt, create=True)
    write_ignore_file(mut)
    target = os.path.join(mut, name)
    # Claim the name before anything else is written: an existing name, or a
    # second writer racing for it, refuses here.
    try:
        os.mkdir(target)
    except FileExistsError:
        raise Refused("mut_copy_exists", target) from None
    staging = tempfile.mkdtemp(prefix=".partial-%s-" % name, dir=mut)
    try:
        extract(wt, head, staging)
        count = tie(wt, head, staging)
        # Replaces the empty claim; refuses if anything was put in it meanwhile.
        os.rename(staging, target)
    except Refused as exc:
        _release(target)
        raise Refused(exc.reason, exc.detail, "partial copy left at %s" % staging) from None
    except OSError as exc:
        _release(target)
        raise Refused("mut_copy_exists", "%s: %s" % (target, exc), "partial copy left at %s" % staging) from None
    return "mut-copy: ok %s head=%s paths=%d" % (target, head, count)


def _release(target: str) -> None:
    """Give back the claimed name; only ever an empty folder, never anything in it."""
    try:
        os.rmdir(target)
    except OSError:
        pass


def run_in_copy(wt: str, name: str, command: list[str]) -> None:
    check_worktree(wt)
    check_name(name)
    ceiling = os.environ.get("GIT_CEILING_DIRECTORIES")
    if ceiling is not None and ceiling != wt:
        raise Refused("mut_copy_ceiling_differs", "GIT_CEILING_DIRECTORIES is %r, not %s" % (ceiling, wt))
    for variable in GIT_LOCATION_VARS:
        if variable in os.environ:
            raise Refused("mut_copy_git_env_set", "%s is set" % variable)
    copy = os.path.join(mut_dir(wt, create=False), name)
    if os.path.islink(copy) or not os.path.isdir(copy):
        raise Refused("mut_copy_missing", copy)
    env = dict(os.environ)
    env["GIT_CEILING_DIRECTORIES"] = wt
    os.chdir(copy)
    try:
        os.execvpe(command[0], command, env)
    except OSError as exc:
        print("mut-copy: cannot run %s: %s" % (command[0], exc), file=sys.stderr)
        sys.exit(127)


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 2 and argv[0] != "run":
            print(make_copy(argv[0], argv[1]))
            return 0
        if len(argv) >= 5 and argv[0] == "run" and argv[3] == "--":
            run_in_copy(argv[1], argv[2], argv[4:])
        raise Refused("mut_copy_usage", "mut-copy.sh <WT> <name> | mut-copy.sh run <WT> <name> -- <command...>")
    except Refused as exc:
        print("mut-copy: %s: %s" % (exc.reason, exc.detail), file=sys.stderr)
        if exc.note:
            print("mut-copy: %s" % exc.note, file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
