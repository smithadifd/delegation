"""The orchestrate skill asks no reviewer and no close seat to check the harness map."""
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "SKILL.md"


def _flat_text():
    """The skill with every whitespace run as one space, so rewrapping hides nothing."""
    return " ".join(SKILL.read_text(encoding="utf-8").split())


def test_the_skill_carries_no_harness_map_pre_merge_gate():
    text = _flat_text()
    for gone in (
        "Harness-map PRE-merge gate",
        "docs/harness-map/render.py",
        "docs/harness-map/tests",
    ):
        assert gone not in text, f"the orchestrate skill still names {gone!r}"


def test_the_close_ritual_keeps_its_step_without_a_harness_map_check():
    text = _flat_text()
    assert "harness-map check" not in text, "the close ritual still runs a harness-map check"
    assert (
        "runs every write rail, publishes or records step 10's explicit no-op, "
        "performs its own delivery, and only then writes `done.txt`."
    ) in text
