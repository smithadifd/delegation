#!/usr/bin/env python3
"""Handoff-mirror directory resolution and session-number-gap scan.

The directory is resolved through session-handoff's
`harness_paths.handoff_mirror_path`. This skill's config key is the
fallback when delivery does not name a directory.

The effective config is `defaults.json` (tracked, neutral values), overlaid
by `config.json` when that file is present, overlaid by the per-user
override. A missing `config.json` is "no private settings"; a present one
that cannot be read, is not JSON or is not an object exits 2 and names the
path. A missing or malformed `defaults.json` exits 2 as
`chart_wave_defaults_unreadable: <path>`.

CLI: `python3 skills/chart-wave/mirror_gap.py` scans the resolved
directory. Exit 0 when the primary-stem sequence is clean, 2 when
gaps were found, 3 when the directory is absent or inapplicable
(no primary-stem files). `--dir` prints the resolved path and
exits 0. An unreadable or malformed `--config` exits 2 and prints
the path; defaults are not merged under an explicit `--config`. A missing
close-paths-meter declaration exits 2 and names it.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Union

HERE = Path(__file__).resolve().parent
SKILLS_DIR = HERE.parent
DEFAULTS_PATH = HERE / "defaults.json"
CONFIG_PATH = HERE / "config.json"
HARNESS_PATHS = SKILLS_DIR / "session-handoff" / "harness_paths.py"
OVERRIDES_LIB = SKILLS_DIR / "_lib" / "overrides.py"

# Same regex the regen script in the Claude scripts folder, regen-claude-next-index.sh, parses on.
CONFORMING = re.compile(
    r"^([0-9]{4}-[0-9]{2}-[0-9]{2})-(.+)-session([0-9]+)\.md$"
)


def _load_module(path: Path, name: str):
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load {name} from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _read_json_object(path: Path) -> dict[str, Any]:
    """Read one JSON object. Raises OSError or ValueError on any failure."""
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path} is not a JSON object")
    return document


def _load_shipped_defaults() -> dict[str, Any]:
    try:
        return _read_json_object(DEFAULTS_PATH)
    except (OSError, ValueError):
        raise ValueError(f"chart_wave_defaults_unreadable: {DEFAULTS_PATH}") from None


def _load_private_config() -> Optional[dict[str, Any]]:
    """The private `config.json`, or None when it is absent.

    Absent is "no private settings". A dangling symlink, an unreadable file,
    invalid JSON or a non-object is not absent and refuses by path.
    """
    try:
        return _read_json_object(CONFIG_PATH)
    except FileNotFoundError:
        if not CONFIG_PATH.is_symlink():
            return None
        raise ValueError(str(CONFIG_PATH)) from None
    except (OSError, ValueError):
        raise ValueError(str(CONFIG_PATH)) from None


def _load_config(
    config_path_or_dict: Union[str, Path, Mapping[str, Any], None] = None,
) -> Mapping[str, Any]:
    if isinstance(config_path_or_dict, Mapping):
        return config_path_or_dict
    overrides = _load_module(OVERRIDES_LIB, "chart_wave_overrides")
    if config_path_or_dict is None:
        base = _load_shipped_defaults()
        private = _load_private_config()
        if private is not None:
            base = overrides.deep_merge(base, private)
        return overrides.load_skill_overrides("chart-wave", base)
    path = Path(config_path_or_dict)
    try:
        explicit = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError(str(path)) from None
    return overrides.load_skill_overrides("chart-wave", explicit)


def resolve_handoff_mirror_path(
    config_path_or_dict: Union[str, Path, Mapping[str, Any], None] = None,
) -> Path:
    hp = _load_module(HARNESS_PATHS, "chart_wave_harness_paths")
    return hp.handoff_mirror_path(_load_config(config_path_or_dict))


@dataclass(frozen=True)
class MirrorGapResult:
    mirror_dir: Path
    primary_stem: str
    gaps: tuple[int, ...]
    checked: Optional[tuple[int, int]]


def scan(
    config_path_or_dict: Union[str, Path, Mapping[str, Any], None] = None,
) -> MirrorGapResult:
    config = _load_config(config_path_or_dict)
    mirror_dir = resolve_handoff_mirror_path(config)
    sot = str(config.get("sot_path") or "wave-current.md")
    primary_stem = Path(sot).stem

    if not mirror_dir.is_dir():
        return MirrorGapResult(mirror_dir, primary_stem, (), None)

    by_number: dict[int, list[str]] = {}
    primary_nums: set[int] = set()
    for child in mirror_dir.iterdir():
        if not child.is_file():
            continue
        match = CONFORMING.match(child.name)
        if not match:
            continue
        stem = match.group(2)
        number = int(match.group(3))
        by_number.setdefault(number, []).append(stem)
        if stem == primary_stem:
            primary_nums.add(number)

    if not primary_nums:
        return MirrorGapResult(mirror_dir, primary_stem, (), None)

    lo, hi = min(primary_nums), max(primary_nums)
    gaps = tuple(
        n
        for n in range(lo, hi + 1)
        if n not in primary_nums and n not in by_number
    )
    return MirrorGapResult(mirror_dir, primary_stem, gaps, (lo, hi))


def _main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="mirror_gap.py")
    parser.add_argument(
        "--dir",
        action="store_true",
        help="print only the resolved mirror directory",
    )
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)
    try:
        config = _load_config(args.config)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        _load_module(HARNESS_PATHS, "chart_wave_harness_paths")
    except OSError as exc:
        print(f"mirror_gap: {exc}", file=sys.stderr)
        return 2
    try:
        if args.dir:
            print(resolve_handoff_mirror_path(config))
            return 0
        result = scan(config)
    except LookupError as exc:
        print(f"mirror_gap: {exc}", file=sys.stderr)
        return 2
    print(result.mirror_dir)
    if result.checked is None:
        print("absent" if not result.mirror_dir.is_dir() else "inapplicable")
        return 3
    if result.gaps:
        print("gaps: " + ",".join(f"#{n}" for n in result.gaps))
        return 2
    print(f"checked #{result.checked[0]}–#{result.checked[1]}, 0 gaps")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
