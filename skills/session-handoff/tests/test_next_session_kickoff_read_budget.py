"""Kickoff READ-BUDGET line is Under-1M seats only."""

from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parent.parent
TEMPLATE = SKILL_DIR / "references" / "23-step-05-next-session-kickoff.md"

READ_BUDGET_LINE = (
    "READ-BUDGET before-first-build: <tokens or %> of window; "
    "STOP if >60% before the first build."
)
UNDER_1M_ONLY = "Under-1M seats only:"


def _is_1m_window(model_context: str) -> bool:
    return "1m" in model_context.lower()


def _first_text_fence(template: str) -> str:
    start = template.index("```text")
    start = template.index("\n", start) + 1
    end = template.index("```", start)
    return template[start:end]


def emit_kickoff_literals(template: str, model_context: str) -> str:
    """Write the template's literal kickoff lines from a seat MODEL/context line."""
    lines = []
    for raw in _first_text_fence(template).splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(UNDER_1M_ONLY):
            payload = line[len(UNDER_1M_ONLY) :].lstrip()
            if not _is_1m_window(model_context):
                lines.append(payload)
            continue
        lines.append(line)
    return "\n".join(lines)


def test_template_marks_read_budget_under_1m_only():
    text = TEMPLATE.read_text(encoding="utf-8")
    assert UNDER_1M_ONLY in text
    assert READ_BUDGET_LINE in text
    fence = _first_text_fence(text)
    assert f"{UNDER_1M_ONLY} {READ_BUDGET_LINE}" in fence.splitlines()
    assert READ_BUDGET_LINE not in fence.splitlines()


def test_1m_kickoff_from_template_carries_no_read_budget_percentage():
    text = TEMPLATE.read_text(encoding="utf-8")
    emitted = emit_kickoff_literals(text, "claude-opus-5-5 — 1M")
    assert "READ-BUDGET before-first-build:" not in emitted
    assert not any(
        "READ-BUDGET" in line and "%" in line for line in emitted.splitlines()
    )


def test_standard_window_kickoff_keeps_60_percent_stop():
    text = TEMPLATE.read_text(encoding="utf-8")
    emitted = emit_kickoff_literals(
        text, "claude-opus-5 — STANDARD (≤200k) context"
    )
    assert READ_BUDGET_LINE in emitted.splitlines()
    assert "STOP if >60% before the first build." in emitted
