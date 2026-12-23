"""Tests for delegation-loop.md:265 certification pair in orchestrate SKILL.md."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / "skills" / "orchestrate" / "SKILL.md"


def test_intent_disposition_carries_delegation_loop_265_citation():
    text = SKILL.read_text(encoding="utf-8")
    assert "delegation-loop.md:265" in text


def test_intent_disposition_carries_certification_pair_sentence():
    text = " ".join(SKILL.read_text(encoding="utf-8").split())
    expected_pair = (
        "when the contract states `CONFIRMED` and the fresh-context pre-spawn lint "
        "re-derives `MECHANICAL`, or re-derives `BOUNDED_EXPERIMENT` with the experiment's "
        "budget declared in-contract"
    )
    assert expected_pair in text


def test_skill_does_not_instruct_reading_slice_clause():
    text = SKILL.read_text(encoding="utf-8")
    assert "Read the row's `SLICE:` clause first" not in text
