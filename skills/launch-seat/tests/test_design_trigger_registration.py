"""The seats layer's design-trigger registration, pinned from the seats side.

`skills/orchestrate/design_block.py` (a loop file) names no seats file: the
seats layer registers its two parser files and its launcher in
`skills/orchestrate/design-triggers.d/seats.json`, which the module reads at
import. These tests pin that registration by equality, read from the
repository module, and pin what a row naming each file gets (trigger match,
design-tier floor, brief_invariants tags, and the pattern a bare file name
reports) to the values it got on main, when the names were held in code.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
ORCHESTRATE = ROOT / "skills" / "orchestrate"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, path
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


DB = _load("seats_registration_design_block", ORCHESTRATE / "design_block.py")
DT = _load("seats_registration_design_tier", ORCHESTRATE / "design_tier.py")
BI = _load("seats_registration_brief_invariants", ORCHESTRATE / "brief_invariants.py")

LAUNCHER = "scripts/launch-seat.sh"
PARSERS = ("skills/orchestrate/packet_writer.py", "skills/orchestrate/packet_pr_diff.py")


def test_launch_patterns_are_exactly_the_seat_launcher() -> None:
    assert DB.REGISTERED_LAUNCH_PATTERNS == (LAUNCHER,)
    assert DB.LAUNCH_PATTERNS == (LAUNCHER,)


def test_registered_parser_names_are_exactly_the_two_seats_parsers() -> None:
    assert DB.REGISTERED_PARSER_PATTERNS == PARSERS
    # Registered first, then the loop's own names: one complete tuple.
    assert DB.PARSER_PATTERNS == PARSERS + DB.CODE_PARSER_PATTERNS


def test_the_seats_registration_is_the_only_one() -> None:
    """Exactly one registration file, and it is this layer's."""
    files = sorted(path.name for path in DB.DESIGN_TRIGGERS_DIR.iterdir())
    assert files == ["seats.json"]


# A row naming each file: its trigger matches, design-tier floor (with the
# signals and evidence) and brief_invariants tags, as they were on main.
VALUES_ON_MAIN = {
    "skills/orchestrate/packet_writer.py": (
        [("skills/orchestrate/packet_writer.py", "skills/orchestrate/packet_writer.py")],
        2,
        ["parser"],
        ["parser=skills/orchestrate/packet_writer.py→skills/orchestrate/packet_writer.py"],
        frozenset({"all", "parser"}),
    ),
    "skills/orchestrate/packet_pr_diff.py": (
        [("skills/orchestrate/packet_pr_diff.py", "skills/orchestrate/packet_pr_diff.py")],
        2,
        ["parser"],
        ["parser=skills/orchestrate/packet_pr_diff.py→skills/orchestrate/packet_pr_diff.py"],
        frozenset({"all", "parser"}),
    ),
    "scripts/launch-seat.sh": (
        [("scripts/launch-seat.sh", "scripts/launch-seat.sh")],
        1,
        [],
        ["trigger=scripts/launch-seat.sh→scripts/launch-seat.sh"],
        frozenset({"all", "guard", "launch", "merge-path"}),
    ),
}


@pytest.mark.parametrize("path", list(VALUES_ON_MAIN))
def test_a_row_naming_each_file_gets_the_match_floor_and_tags_of_main(path: str) -> None:
    matches, floor, signals, evidence, tags = VALUES_ON_MAIN[path]
    text = f"Collision group: {path}\n"
    assert [tuple(match) for match in DB.trigger_matches(text)] == matches
    tier = DT.assess("R1", text + "DESIGN-TIER: 3\n")
    assert (tier.floor, list(tier.signals), list(tier.evidence)) == (floor, signals, evidence)
    assert BI.path_tags(text) == tags
    assert DB.design_refusal("R1", text) == "design_block_missing: R1"


# Each bare file name: the pattern it reports against the whole trigger set
# and against the parser names alone, as on main. The matcher takes the first
# pattern whose last segment matches, so the exact registered name must come
# before the loop's `skills/_lib/packet_writer*` glob.
BARE_ON_MAIN = {
    "packet_writer.py": ("skills/orchestrate/packet_writer.py", "skills/orchestrate/packet_writer.py"),
    "packet_pr_diff.py": ("skills/orchestrate/packet_pr_diff.py", "skills/orchestrate/packet_pr_diff.py"),
    "launch-seat.sh": ("scripts/launch-seat.sh", None),
}


@pytest.mark.parametrize("bare", list(BARE_ON_MAIN))
def test_each_bare_file_name_reports_the_pattern_of_main(bare: str) -> None:
    whole, parser = BARE_ON_MAIN[bare]
    assert DB.token_triggers(bare, DB.trigger_patterns()) == whole
    assert DB.token_triggers(bare, DB.PARSER_PATTERNS) == parser
    assert [tuple(match) for match in DB.trigger_matches(f"Collision group: {bare}\n")] == [(bare, whole)]
