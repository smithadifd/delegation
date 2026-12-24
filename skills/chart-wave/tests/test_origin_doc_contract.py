"""Keep operator-facing ORIGIN grammar aligned with the lint reference."""

import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SKILL_DIR = Path(os.environ.get("CHART_WAVE_SKILL_DIR", ROOT / "skills/chart-wave"))
REFERENCE = Path("skills/orchestrate/references/contract-enums.md")
DOCS = (
    Path("skills/chart-wave/SKILL.md"),
    Path("skills/session-handoff/references/contract-v3-fields.md"),
    Path("skills/session-handoff/references/91-safety-rails.md"),
)


def origin_forms(path: Path) -> set[str]:
    lines = re.findall(r"^\s*ORIGIN: ([^\n]+)$", (ROOT / path).read_text(), re.MULTILINE)
    grammar = [line for line in lines if " | " in line]
    assert len(grammar) == 1, f"{path}: expected one ORIGIN grammar line, found {len(grammar)}"
    forms = set()
    for alternative in grammar[0].split(" | "):
        match = re.match(
            r"(verbatim-Andrew|structured-election|AI-inferred|AI-invented|sharpen-transcript)\b",
            alternative,
        )
        assert match, f"{path}: unrecognized ORIGIN alternative: {alternative}"
        forms.add(match.group(1))
    return forms


@pytest.mark.parametrize("doc", DOCS)
def test_origin_forms_match_contract_enums(doc: Path) -> None:
    expected = origin_forms(REFERENCE)
    actual = origin_forms(doc)
    assert actual == expected, (
        f"{doc}: ORIGIN forms {sorted(actual)} != contract-enums.md {sorted(expected)}"
    )


def test_accepted_adr_followups_are_confirmed_origin() -> None:
    body = (SKILL_DIR / "SKILL.md").read_text()
    phrase = "An accepted ADR's follow-up list is confirmed origin"
    assert phrase in body, f"skills/chart-wave/SKILL.md: missing {phrase!r}"


def test_accepted_adr_followups_record_acceptance_as_origin() -> None:
    body = (SKILL_DIR / "references/01-intent-contracts.md").read_text()
    phrase = "follow-up list sets the row's scope, not its evidence"
    assert phrase in body, (
        f"skills/chart-wave/references/01-intent-contracts.md: missing {phrase!r}"
    )
