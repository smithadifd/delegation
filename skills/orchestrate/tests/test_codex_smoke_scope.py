"""The codex smoke fires once, before the first codex-built dispatch only.

An unconditional ROLL-open codex auth smoke (CS8) must not return: a ROLL with
no codex-built row never needs one.
"""

from __future__ import annotations

from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "SKILL.md"


def _text() -> str:
    return SKILL.read_text(encoding="utf-8")


def test_no_unconditional_roll_open_codex_smoke() -> None:
    text = _text()
    assert "Codex auth preflight" not in text
    assert "Phase-0 gate" not in text
    assert "Phase-0 smoke" not in text


def test_scoped_smoke_remains_for_first_codex_built_dispatch() -> None:
    text = _text()
    assert "**Smoke first, before a real build.**" in text
    assert "Before the first real codex-built" in text
    assert text.count("**Smoke first, before a real build.**") == 1


def test_failure_disposition_fork_is_gone() -> None:
    text = _text()
    assert "Failure-disposition fork" not in text
    assert "credential-failures-ping-immediately" not in text
