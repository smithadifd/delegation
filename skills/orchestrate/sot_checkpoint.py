#!/usr/bin/env python3
"""Push the wave-SoT repo's current HEAD to a disposable checkpoint branch.

This is a durability step, not a write-back path: it never edits, stages,
or commits anything in the SoT working tree, and it never touches `main`
(or any branch other than the one it is told to checkpoint to). It pushes
`HEAD` of the SoT repo named by `--sot-repo` to
`refs/heads/wip/roll-<session>` on `--remote` (default `origin`), so that a
lost workstation cannot erase a write-back that has already been committed
locally but not yet landed by hand.

CLI:
    sot_checkpoint.py --sot-repo PATH --session ID [--remote NAME] [--dry-run]

On success, prints exactly one line to stdout and exits 0:
    sot-checkpoint: pushed <sha> -> <remote>/wip/roll-<session>

On any failure (bad repo, no HEAD, rejected push, unreachable remote),
prints exactly one line to stdout and exits non-zero. The word "pushed"
never appears in a failure line, and a failure never claims durability:
    sot-checkpoint: FAILED (<reason>) -- NOT durable

`--dry-run` computes the sha and the destination and reports what would
happen without invoking `git push` at all:
    sot-checkpoint: DRY-RUN would push <sha> -> <remote>/wip/roll-<session>

`git` is PATH-resolved, exactly like this skill's other helpers resolve
`gh` (see `pr_body_edit.py`). The push uses an explicit `--force-with-lease`
because the destination branch is disposable and per-session: a later
checkpoint in the same session is expected to move its tip, so plain
`--force` is the wrong ceiling. `--force-with-lease` alone relies on a
local remote-tracking ref this process never keeps (it never fetches), so
it reads the branch's current remote value with `git ls-remote`
immediately before pushing and passes that as the lease's expected state
(`--force-with-lease=<ref>:<expected>`, empty when the branch does not
exist yet on the remote) -- this still refuses a push whose target moved
since that read, e.g. a concurrent write to the same disposable branch,
while letting this process's own sequential checkpoints through.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

_SESSION_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")


def _run_git(args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        # Shaped like a CompletedProcess so callers have one code path.
        return subprocess.CompletedProcess(
            args=["git", *args], returncode=127, stdout="", stderr="git not found on PATH"
        )


def _reason(proc: subprocess.CompletedProcess[str]) -> str:
    err = (proc.stderr or "").strip()
    if err:
        # First line only -- the one-line-output contract stays one line.
        return err.splitlines()[0]
    out = (proc.stdout or "").strip()
    if out:
        return out.splitlines()[0]
    return f"git exited {proc.returncode}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sot_checkpoint.py",
        description=(
            "Push the wave-SoT repo's HEAD to a disposable "
            "wip/roll-<session> branch. Commits nothing; never touches main."
        ),
    )
    parser.add_argument(
        "--sot-repo",
        required=True,
        metavar="PATH",
        help="path to the wave-SoT git repo (its HEAD is what gets pushed)",
    )
    parser.add_argument(
        "--session",
        required=True,
        metavar="ID",
        help="session id; the destination branch is wip/roll-<session>",
    )
    parser.add_argument(
        "--remote",
        default="origin",
        metavar="NAME",
        help="remote name to push the checkpoint branch to (default: origin)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report the sha and destination without pushing",
    )
    args = parser.parse_args(argv)

    if not _SESSION_PATTERN.match(args.session):
        print(
            "sot-checkpoint: FAILED (--session must match "
            f"{_SESSION_PATTERN.pattern!r}, got {args.session!r}) -- NOT durable"
        )
        return 2

    branch = f"wip/roll-{args.session}"

    head = _run_git(["-C", args.sot_repo, "rev-parse", "HEAD"])
    if head.returncode != 0:
        print(f"sot-checkpoint: FAILED ({_reason(head)}) -- NOT durable")
        return 1
    sha = head.stdout.strip()

    destination = f"{args.remote}/{branch}"

    if args.dry_run:
        print(f"sot-checkpoint: DRY-RUN would push {sha} -> {destination}")
        return 0

    ref = f"refs/heads/{branch}"
    ls_remote = _run_git(["-C", args.sot_repo, "ls-remote", args.remote, ref])
    if ls_remote.returncode != 0:
        print(f"sot-checkpoint: FAILED ({_reason(ls_remote)}) -- NOT durable")
        return 1
    expected = ""
    for line in ls_remote.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == ref:
            expected = parts[0]
            break

    push = _run_git(
        [
            "-C",
            args.sot_repo,
            "push",
            f"--force-with-lease={ref}:{expected}",
            args.remote,
            f"HEAD:{ref}",
        ]
    )
    if push.returncode != 0:
        print(f"sot-checkpoint: FAILED ({_reason(push)}) -- NOT durable")
        return 1

    print(f"sot-checkpoint: pushed {sha} -> {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
