"""Static guards on the skill's own files: body cap, seat card, write targets."""
from __future__ import annotations

import re
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
BODY_CAP = 15_000
FORBIDDEN = ("wave-current.md", "needs-you.md", "session-handoff")
PROHIBITION = re.compile(r"\b(never|not|no)\b", re.I)


def own_files():
    return [
        path
        for path in SKILL.rglob("*")
        if path.is_file()
        and "tests" not in path.relative_to(SKILL).parts
        and "__pycache__" not in path.parts
    ]


def test_skill_body_under_fifteen_kilobytes():
    size = (SKILL / "SKILL.md").stat().st_size
    assert size < BODY_CAP, f"SKILL.md is {size} bytes; the cap is {BODY_CAP}"


def test_seat_card_is_thin_and_names_item_model_and_rails():
    card = (SKILL / "references" / "seat-card.md").read_text()
    assert len(card.splitlines()) <= 60
    for heading in ("## Item", "## Model pin", "## Rails"):
        assert heading in card


def test_guard_scans_the_helper_and_the_prose():
    names = {path.name for path in own_files()}
    assert {"SKILL.md", "work_loop.py", "seat-card.md"} <= names


def test_no_code_names_a_queue_or_close_file():
    for path in own_files():
        if path.suffix == ".md":
            continue
        text = path.read_text()
        for name in FORBIDDEN:
            assert name not in text, f"{path.name} names {name}"


def test_prose_names_them_only_as_prohibitions():
    for path in own_files():
        if path.suffix != ".md":
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            for name in FORBIDDEN:
                if name in line:
                    assert PROHIBITION.search(line), (
                        f"{path.name}:{number} names {name} outside a prohibition"
                    )
