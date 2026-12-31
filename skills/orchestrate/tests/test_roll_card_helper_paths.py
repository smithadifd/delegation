"""Lint the ROLL and director cards' helper paths and the continuation-brief basename contract.

Both tests read the card with its JIT files (`_seat_card.corpus_from`).
Override inputs with ROLL_CARD_LINT_CARD / ROLL_CARD_LINT_LAUNCH_SEAT.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _seat_card import corpus_from  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
ROLL_CARD = ROOT / "skills" / "orchestrate" / "references" / "seat-cards" / "roll.md"
DIRECTOR_CARD = ROLL_CARD.with_name("director.md")
LAUNCH_SEAT = ROOT / "scripts" / "launch-seat.sh"

ABS_HELPER_RE = re.compile(r"(?:^|[\s`])((?:/|~/)[^\s`]+\.(?:py|sh))\b")
PLACEHOLDER_PREFIX = "/abs/"
LAUNCHER_CASE_RE = re.compile(
    r'case "\$\{brief##\*/\}" in ([^)]+)\)\s*;;\s*\*\)\s*refuse '
    r'"launch_seat_continuation_brief_invalid"'
)
CARD_CONTRACT_RE = re.compile(
    r"continuation-brief basename contract is `([^`]+)`"
)


def _card_path() -> Path:
    raw = os.environ.get("ROLL_CARD_LINT_CARD")
    return Path(raw) if raw else ROLL_CARD


def _launch_seat_path() -> Path:
    raw = os.environ.get("ROLL_CARD_LINT_LAUNCH_SEAT")
    return Path(raw) if raw else LAUNCH_SEAT


def absolute_helper_paths(text: str) -> list[str]:
    seen: list[str] = []
    for path in ABS_HELPER_RE.findall(text):
        # Card prose may show a generic, normalised example path.
        if path.startswith(PLACEHOLDER_PREFIX) and not any(
            segment in {".", ".."} for segment in path.split("/")
        ):
            continue
        if path not in seen:
            seen.append(path)
    return seen


def test_placeholder_abs_paths_are_not_helper_paths() -> None:
    text = (
        "Probes are script files: Write at a literal absolute path, run exactly "
        "`bash /abs/x.sh > /abs/out.txt 2>&1`, Read the output.\n"
        "Real helper: /Users/nobody/missing-helper.sh\n"
        "Traversal: /abs/../Users/nobody/missing-helper.sh\n"
        "Nested traversal: /abs/./../Users/nobody/x.sh\n"
        "Current directory segment: /abs/./x.sh\n"
        "Lookalike: /absolute/missing-helper.sh\n"
        "Home form: `~/claude-toolkit/scripts/checkin.sh`\n"
        "`python3 ~/claude-toolkit/skills/_lib/sot_rows.py`\n"
    )
    paths = absolute_helper_paths(text)
    for example in ("/abs/x.sh", "/abs/out.txt"):
        assert example not in paths, f"{example} must remain an exempt example path"
    for helper in (
        "/Users/nobody/missing-helper.sh",
        "/abs/../Users/nobody/missing-helper.sh",
        "/abs/./../Users/nobody/x.sh",
        "/abs/./x.sh",
        "/absolute/missing-helper.sh",
        "~/claude-toolkit/scripts/checkin.sh",
        "~/claude-toolkit/skills/_lib/sot_rows.py",
    ):
        assert helper in paths, f"{helper} must remain subject to the helper-path lint"


def resolve_helper(abs_path: str, root: Path = ROOT) -> Path | None:
    # A home-relative checkout path names a file of the checkout under test,
    # never of the runner's home, and no other suffix match may stand in.
    if abs_path.startswith("~/claude-toolkit/"):
        candidate = root / abs_path.removeprefix("~/claude-toolkit/")
        return candidate if candidate.is_file() else None
    candidate = Path(abs_path)
    if candidate.is_file():
        return candidate
    parts = Path(abs_path).parts
    for i in range(1, len(parts)):
        cand = root.joinpath(*parts[i:])
        if cand.is_file():
            return cand
    return None


def test_home_relative_helper_requires_its_full_checkout_path(tmp_path: Path) -> None:
    helper = tmp_path / "scripts" / "checkin.sh"
    helper.parent.mkdir()
    helper.write_text("#!/bin/sh\n", encoding="utf-8")

    assert resolve_helper("~/claude-toolkit/scripts/checkin.sh", tmp_path) == helper
    assert resolve_helper("~/claude-toolkit/nowhere/scripts/checkin.sh", tmp_path) is None, (
        "a shorter existing suffix must not resolve a missing home-relative helper"
    )


def card_basename_set(text: str) -> set[str]:
    match = CARD_CONTRACT_RE.search(text)
    if match is None:
        raise AssertionError(
            "ROLL card does not state the continuation-brief basename contract"
        )
    return {part for part in match.group(1).split("|") if part}


def launcher_basename_set(text: str) -> set[str]:
    match = LAUNCHER_CASE_RE.search(text)
    if match is None:
        raise AssertionError(
            "launch-seat.sh continuation brief case pattern not found"
        )
    return {part for part in match.group(1).split("|") if part}


def test_roll_card_absolute_helper_paths_exist() -> None:
    text = corpus_from(_card_path())
    paths = absolute_helper_paths(text)
    assert paths, "ROLL card cites no cwd-independent .py/.sh helper paths"
    missing: list[str] = []
    for path in paths:
        resolved = resolve_helper(path)
        if resolved is None:
            print(f"MISSING {path}")
            missing.append(path)
        else:
            print(f"OK {path} -> {resolved}")
    assert missing == [], f"cwd-independent helper paths missing: {missing}"


def test_director_card_home_relative_helper_paths_exist():
    paths = [
        path
        for path in absolute_helper_paths(corpus_from(DIRECTOR_CARD))
        if path.startswith("~/")
    ]
    assert paths, "director card cites no home-relative .py/.sh helper paths"
    missing = [path for path in paths if resolve_helper(path) is None]
    assert missing == [], f"director card helper paths missing: {missing}"


def test_roll_card_continuation_basenames_match_launch_seat() -> None:
    card_set = card_basename_set(corpus_from(_card_path()))
    launcher_set = launcher_basename_set(
        _launch_seat_path().read_text(encoding="utf-8")
    )
    print(f"card={sorted(card_set)} launcher={sorted(launcher_set)}")
    assert card_set == launcher_set, (
        "continuation-brief basename sets differ: "
        f"card={sorted(card_set)} launcher={sorted(launcher_set)}"
    )
