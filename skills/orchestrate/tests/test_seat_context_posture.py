"""orchestrate SKILL.md seat context posture matches the ROLL card."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / "skills" / "orchestrate" / "SKILL.md"


def _seat_context_posture(text: str) -> str:
    heading = "### Seat context posture"
    start = text.index(heading)
    rest = text[start:]
    end = rest.find("\n### ", 1)
    return rest if end < 0 else rest[:end]


def test_skill_md_does_not_say_orchestrator_never_runs_1m():
    posture = " ".join(_seat_context_posture(SKILL.read_text(encoding="utf-8")).split())
    assert "never a 1M/long-context model variant by default" not in posture
    assert "never a 1M" not in posture


def test_skill_md_seat_posture_matches_roll_card():
    posture = _seat_context_posture(SKILL.read_text(encoding="utf-8"))
    flat = " ".join(posture.split())
    assert "claude-opus-5-5" in posture
    assert "native 1M" in posture
    assert "never a `[1m]` suffix" in posture
    assert "WRAP 300k" in posture
    assert "STOP 360k" in posture
    assert "150k WRAP" in posture
    assert "#209" in posture
    assert "`[1m]` Sonnet wave" in flat
    assert "Seat: <model id> · context <standard or 1M>" in posture
