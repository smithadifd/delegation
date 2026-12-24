#!/usr/bin/env python3
"""primary_clean_rail.py — post-stamp check that the primary clone's
`roadmaps/` working tree stayed clean.

After a close stamps its own root, this rail runs
`git -C <primary> status --porcelain roadmaps/` and fails if that output
is not empty. It never writes.

`--root` is the resolved root the close just stamped. `--primary` defaults
to the main worktree of `--root`'s repository, so the default can never name
a foreign tree. When the resolved root *is* the primary (or is not a git
checkout at all), the rail prints `primary_clean: n/a — root is the primary`
and exits 0.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional, Sequence

HERE = Path(__file__).resolve().parent
SKILLS_DIR = HERE.parent
_spec = importlib.util.spec_from_file_location(
    "session_handoff_primary_clean_harness_root",
    SKILLS_DIR / "_lib" / "harness_root.py",
)
harness_root = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = harness_root
_spec.loader.exec_module(harness_root)


def default_primary_path(root: Path) -> Path:
    """The main worktree of `root`'s repository, or `root` itself when git
    cannot say. Existence is not required here.
    """
    return harness_root._main_worktree_root(Path(root).expanduser())


def _same_tree(a: Path, b: Path) -> bool:
    try:
        return a.expanduser().resolve() == b.expanduser().resolve()
    except OSError:
        return os.path.normpath(str(a.expanduser())) == os.path.normpath(
            str(b.expanduser())
        )


def stray_paths(porcelain: str) -> list[str]:
    """Path column of each `git status --porcelain` line."""
    out: list[str] = []
    for line in porcelain.splitlines():
        if not line:
            continue
        rest = line[3:] if len(line) > 3 else line.lstrip()
        if " -> " in rest:
            rest = rest.split(" -> ", 1)[1]
        if len(rest) >= 2 and rest[0] == '"' and rest[-1] == '"':
            rest = rest[1:-1]
        out.append(rest)
    return out


def check_primary_clean(root: Path, primary: Path) -> tuple[int, list[str]]:
    """Exit code and print lines. Never writes."""
    root = Path(root).expanduser()
    primary = Path(primary).expanduser()
    if _same_tree(root, primary):
        return 0, ["primary_clean: n/a — root is the primary"]
    try:
        proc = subprocess.run(
            ["git", "-C", str(primary), "status", "--porcelain", "roadmaps/"],
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        return 2, [f"primary_clean: git failed: {exc}"]
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "git status failed").strip()
        return 2, [f"primary_clean: {err}"]
    paths = stray_paths(proc.stdout)
    if not paths:
        return 0, [f"primary_clean: {primary}"]
    return 1, [f"primary_clean: stray {p}" for p in paths]


def _main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="primary_clean_rail.py",
        description=(
            "Post-stamp check: git -C <primary> status --porcelain roadmaps/ "
            "must be empty. Never writes."
        ),
    )
    parser.add_argument(
        "--root",
        required=True,
        help="resolved root the close stamped",
    )
    parser.add_argument(
        "--primary",
        default=None,
        help=(
            "primary clone to inspect (default: the main worktree of --root)"
        ),
    )
    args = parser.parse_args(argv)
    root = Path(args.root)
    if args.primary:
        primary = Path(args.primary)
    else:
        primary = default_primary_path(root)
    rc, lines = check_primary_clean(root, primary)
    for line in lines:
        print(line)
    return rc


if __name__ == "__main__":
    raise SystemExit(_main())
