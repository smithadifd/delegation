"""Template lint for the CHART launch brief.

The canonical template carries both the `BINDING CONSTRAINT:` and
`Director scratch:` lines. Empty constraint is allowed only as
`BINDING CONSTRAINT: none named`. The lint checks the canonical template and
proves it fails a brief that omits or fakes the binding constraint line. The
CHART seat card's own pins live in the seats part's
skills/orchestrate/tests/test_seat_card_loop_pins.py.
"""

from __future__ import annotations

from pathlib import Path

import chart_brief_lint
import pytest

SKILL_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = SKILL_DIR.parent.parent
BRIEF_TEMPLATE = SKILL_DIR / "references" / "08-chart-brief.md"


KICKOFF_EMITTER = (
    REPO_ROOT
    / "skills"
    / "session-handoff"
    / "references"
    / "23-step-05-next-session-kickoff.md"
)


def test_canonical_template_carries_binding_constraint_line():
    text = BRIEF_TEMPLATE.read_text(encoding="utf-8")
    # The template shows the line only as an unfilled placeholder example plus
    # the explicit empty form; the filled `none named` block must lint clean.
    assert "BINDING CONSTRAINT: none named" in text
    assert "BINDING CONSTRAINT:" in text


def test_canonical_template_carries_director_scratch_line():
    text = BRIEF_TEMPLATE.read_text(encoding="utf-8")
    assert "Director scratch: <absolute path>" in text


def test_kickoff_emitter_requires_binding_constraint_line():
    text = KICKOFF_EMITTER.read_text(encoding="utf-8")
    assert "Every emitted CHART kickoff carries a `BINDING CONSTRAINT:" in text
    assert "BINDING CONSTRAINT: none named" in text
    assert "chart_brief_lint.py" in text


def test_unfilled_placeholder_fails_lint():
    text = "WAVE: foundry/wave-current.md\nBINDING CONSTRAINT: <constraint>\n"
    errors = chart_brief_lint.check_binding_constraint(text)
    assert len(errors) == 1
    assert "placeholder" in errors[0]


def test_verbatim_template_fails_lint():
    text = BRIEF_TEMPLATE.read_text(encoding="utf-8")
    assert chart_brief_lint.check_binding_constraint(text) != []


def test_brief_without_line_fails_lint():
    text = "WAVE: foundry/wave-current.md\n"
    errors = chart_brief_lint.check_binding_constraint(text)
    assert errors == ["missing required `BINDING CONSTRAINT:` line"]


def test_brief_with_none_named_passes():
    text = "WAVE: foundry/wave-current.md\nBINDING CONSTRAINT: none named\n"
    assert chart_brief_lint.check_binding_constraint(text) == []


def test_brief_with_empty_constraint_fails():
    text = "WAVE: foundry/wave-current.md\nBINDING CONSTRAINT:\n"
    errors = chart_brief_lint.check_binding_constraint(text)
    assert len(errors) == 1
    assert "empty" in errors[0]


def test_brief_with_director_filled_constraint_passes():
    text = "WAVE: foundry/wave-current.md\nBINDING CONSTRAINT: CI saturation, freeze until Tuesday\n"
    assert chart_brief_lint.check_binding_constraint(text) == []


def test_lint_cli_reports_missing_line(tmp_path):
    brief = tmp_path / "brief.md"
    brief.write_text("WAVE: foundry/wave-current.md\n", encoding="utf-8")
    assert chart_brief_lint.main([str(brief)]) == 1


def test_lint_cli_passes_valid_brief(tmp_path):
    brief = tmp_path / "brief.md"
    brief.write_text(
        "WAVE: foundry/wave-current.md\nBINDING CONSTRAINT: pool floor\n",
        encoding="utf-8",
    )
    assert chart_brief_lint.main([str(brief)]) == 0
