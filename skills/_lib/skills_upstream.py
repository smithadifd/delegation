"""Resolve files from the toolkit's pinned skills checkout."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from typing import Mapping

UPSTREAM_DIR_ENV = "SKILLS_UPSTREAM_DIR"
_harness_root_spec = importlib.util.spec_from_file_location(
    "skills_upstream_harness_root", Path(__file__).with_name("harness_root.py")
)
if _harness_root_spec is None or _harness_root_spec.loader is None:
    raise RuntimeError("cannot load harness root resolver")
harness_root = importlib.util.module_from_spec(_harness_root_spec)
sys.modules[_harness_root_spec.name] = harness_root
_harness_root_spec.loader.exec_module(harness_root)


class SkillsUpstreamUnavailable(RuntimeError):
    """The required file is absent from the pinned skills checkout."""


def resolve_file(
    relative_path: str | Path,
    *,
    toolkit_root: Path,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Return ``relative_path`` inside the configured pinned checkout.

    ``toolkit_root`` is required: the caller names the checkout whose
    ``.skills-upstream`` directory is searched.
    """
    relative = Path(relative_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"upstream path must be relative: {relative}")

    env = os.environ if environ is None else environ
    configured_root = env.get(UPSTREAM_DIR_ENV)
    if configured_root:
        upstream_roots = (Path(configured_root).expanduser(),)
    else:
        toolkit_root = Path(toolkit_root)
        path = toolkit_root / ".skills-upstream" / relative
        if path.is_file():
            return path
        upstream_roots = (
            harness_root._main_worktree_root(toolkit_root) / ".skills-upstream",
        )

    for upstream_root in upstream_roots:
        path = upstream_root / relative
        if path.is_file():
            return path

    raise SkillsUpstreamUnavailable(
        f"pinned skills upstream file is unavailable: {path}"
    )
