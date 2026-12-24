#!/usr/bin/env python3
"""Refuse a SoT-write claim unless its roadmap commit is durably checkpointed.

Seams under test:

  checkpoint_ref(session)       validated checkpoint-ref construction
  check_sot_claim(...)          read-only git verification seam
  _main(argv)                   CLI/refusal-grammar seam

The check never writes, commits, or pushes. It requires a clean ``roadmaps/``
working tree and an exact match between ``HEAD`` and the remote
``refs/heads/wip/roll-<session>`` checkpoint created by ``sot_checkpoint.py``.
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional, Sequence

_primary_clean_spec = importlib.util.spec_from_file_location(
    "session_handoff_sot_claim_primary_clean",
    Path(__file__).resolve().parent / "primary_clean_rail.py",
)
_primary_clean_rail = importlib.util.module_from_spec(_primary_clean_spec)
sys.modules[_primary_clean_spec.name] = _primary_clean_rail
_primary_clean_spec.loader.exec_module(_primary_clean_rail)
stray_paths = _primary_clean_rail.stray_paths

_SESSION_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")
_REFUSAL_DOMAIN = "refuse_handoff_claim"
_UNCOMMITTED = "handoff_claim_uncommitted"
_UNVERIFIABLE = "handoff_claim_unverifiable"


def checkpoint_ref(session: str) -> str | None:
    """Return the checkpoint ref, or ``None`` for an impossible session id."""
    if not _SESSION_PATTERN.fullmatch(session):
        return None
    return f"refs/heads/wip/roll-{session}"


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(
            args=["git", "-C", str(repo), *args],
            returncode=127,
            stdout="",
            stderr=str(exc),
        )


def _git_error(operation: str, proc: subprocess.CompletedProcess[str]) -> str:
    message = (proc.stderr or proc.stdout).strip()
    first_line = message.splitlines()[0] if message else f"git exited {proc.returncode}"
    return f"{operation} failed: {first_line}"


def _refusal(reason: str, detail: str) -> str:
    return f"{_REFUSAL_DOMAIN}: {reason} ({detail})"

def unverifiable_refusal(detail: str) -> str:
    """Format a fail-closed refusal for callers missing verification inputs."""
    return _refusal(_UNVERIFIABLE, detail)


def check_sot_claim(
    sot_repo: Path,
    session: str,
    remote: str = "origin",
) -> tuple[int, list[str]]:
    """Return ``(0, [])`` when the claim is durable, else refusal lines.

    Every git call is read-only. Git failures and malformed session ids are
    unverifiable rather than uncommitted, so neither can masquerade as a
    missing checkpoint.
    """
    ref = checkpoint_ref(session)
    if ref is None:
        return 2, [
            _refusal(
                _UNVERIFIABLE,
                f"--session must match {_SESSION_PATTERN.pattern!r}, got {session!r}",
            )
        ]

    repo = Path(sot_repo)
    status = _run_git(repo, "status", "--porcelain", "roadmaps/")
    if status.returncode != 0:
        return 2, [_refusal(_UNVERIFIABLE, _git_error("git status", status))]
    paths = stray_paths(status.stdout)
    if paths:
        return 2, [
            _refusal(_UNCOMMITTED, f"dirty roadmaps: {', '.join(paths)}")
        ]

    head_proc = _run_git(repo, "rev-parse", "HEAD")
    if head_proc.returncode != 0:
        return 2, [_refusal(_UNVERIFIABLE, _git_error("git rev-parse HEAD", head_proc))]
    head = head_proc.stdout.strip()
    if not head:
        return 2, [_refusal(_UNVERIFIABLE, "git rev-parse HEAD returned no sha")]

    remote_proc = _run_git(repo, "ls-remote", remote, ref)
    if remote_proc.returncode != 0:
        return 2, [
            _refusal(
                _UNVERIFIABLE,
                _git_error(f"git ls-remote {remote} {ref}", remote_proc),
            )
        ]

    checkpoint = None
    for line in remote_proc.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == ref:
            checkpoint = parts[0]
            break

    branch = ref.removeprefix("refs/heads/")
    if checkpoint is None:
        return 2, [
            _refusal(
                _UNCOMMITTED,
                f"checkpoint {remote}/{branch} was never pushed",
            )
        ]
    if checkpoint != head:
        return 2, [
            _refusal(
                _UNCOMMITTED,
                f"checkpoint {remote}/{branch} is stale: remote {checkpoint}, HEAD {head}",
            )
        ]
    return 0, []


def _main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sot_claim_rail.py",
        description=(
            "Allow a SoT-write claim only when roadmaps/ is clean and HEAD "
            "matches the session's remote checkpoint. Never writes."
        ),
    )
    parser.add_argument("--sot-repo", required=True, metavar="PATH")
    parser.add_argument("--session", required=True, metavar="ID")
    parser.add_argument("--remote", default="origin", metavar="NAME")
    args = parser.parse_args(argv)

    rc, lines = check_sot_claim(Path(args.sot_repo), args.session, args.remote)
    for line in lines:
        sys.stderr.write(f"{line}\n")
    return rc


if __name__ == "__main__":
    raise SystemExit(_main())
