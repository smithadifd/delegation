import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "skills" / "_lib"))

from sot_rows import iter_queue_table_bodies, split_table_row  # noqa: E402


FIXTURE = Path(__file__).parent / "fixtures" / "queue_size_l.md"
MALFORMED_FIXTURE = Path(__file__).parent / "fixtures" / "queue_size_l_malformed.md"
REAL_SHAPE_FIXTURE = Path(__file__).parent / "fixtures" / "queue_size_l_real_shape.md"
TAIL_RULES_FIXTURE = Path(__file__).parent / "fixtures" / "queue_tail_rules.md"
NO_SLICE_FIXTURE = Path(__file__).parent / "fixtures" / "queue_no_slice.md"


def tail_rule_violations(text: str) -> list[str]:
    rows = [
        split_table_row(line, trim_outer=True)
        for body in iter_queue_table_bodies(text)
        for line in body
    ]
    early_generator_review = any(
        "generator and exclusions" in cells[1].lower()
        and "Generator review: EARLY" in cells[5]
        for cells in rows
    )

    violations = []
    for cells in rows:
        row_id, item = cells[0], cells[1].lower()
        if "regenerate" in item and not early_generator_review:
            violations.append(f"{row_id}: generated work lacks an EARLY generator review")
    return violations


CEREMONY_RE = re.compile(r"\*\*(light|full)\*\* \(MC-[0-4]")
TAG_RE = re.compile(r"TAG: (GROWTH|BAU|RECORDS)")


def chart_cell_violations(text: str) -> list[str]:
    """Grep-contract rails on a Queue table. SLICE is not required."""
    violations = []
    for body in iter_queue_table_bodies(text):
        for line in body:
            cells = split_table_row(line, trim_outer=True)
            if len(cells) != 6:
                raise AssertionError(
                    f"malformed Queue table row: expected 6 cells, got {len(cells)}: {line}"
                )
            row_id, constraints = cells[0], cells[5]
            if not CEREMONY_RE.search(constraints):
                violations.append(f"{row_id}: missing ceremony prefix")
            if not TAG_RE.search(constraints):
                violations.append(f"{row_id}: missing TAG:")
    return violations


def size_l_rows_without_decomposition(text: str) -> list[str]:
    missing = []
    for body in iter_queue_table_bodies(text):
        for line in body:
            cells = split_table_row(line, trim_outer=True)
            if len(cells) != 6:
                raise AssertionError(
                    f"malformed Queue table row: expected 6 cells, got {len(cells)}: {line}"
                )

            size = cells[3]
            if size not in {"S", "M", "L"}:
                raise AssertionError(f"unsupported Queue Size cell: {size}")
            if size != "L":
                continue

            marker = "SPLIT:"
            if marker not in cells[5]:
                missing.append(cells[0])
                continue
            remainder = cells[5].partition(marker)[2]
            payload = re.split(r"(?:\.\s*)?(?:SLICE|TAG):", remainder, maxsplit=1)[
                0
            ].strip()
            if not payload:
                raise AssertionError(f"empty SPLIT payload for Queue row {cells[0]}")
    return missing


def test_size_l_rows_carry_decomposition_notes():
    text = FIXTURE.read_text(encoding="utf-8")
    assert size_l_rows_without_decomposition(text) == []


def test_size_l_row_without_decomposition_note_fails_lint():
    text = FIXTURE.read_text(encoding="utf-8").replace("SPLIT:", "PARTS:")
    assert size_l_rows_without_decomposition(text) == ["Q1a"]


def test_malformed_queue_row_fails_lint():
    text = MALFORMED_FIXTURE.read_text(encoding="utf-8")
    with pytest.raises(AssertionError, match=r"expected 6 cells, got 5"):
        size_l_rows_without_decomposition(text)


def test_real_queue_shape_ignores_non_queue_tables():
    text = REAL_SHAPE_FIXTURE.read_text(encoding="utf-8")
    assert size_l_rows_without_decomposition(text) == []


def test_empty_split_payload_fails_lint():
    text = FIXTURE.read_text(encoding="utf-8").replace(
        "SPLIT: Q1a, Q1b — parser boundary.", "SPLIT:"
    )
    with pytest.raises(AssertionError, match=r"empty SPLIT payload for Queue row Q1a"):
        size_l_rows_without_decomposition(text)


@pytest.mark.parametrize("size", ["**L**", "L (big)"])
def test_noncanonical_size_fails_lint(size: str):
    text = FIXTURE.read_text(encoding="utf-8").replace("| L |", f"| {size} |", 1)
    with pytest.raises(AssertionError, match=r"unsupported Queue Size cell"):
        size_l_rows_without_decomposition(text)


def test_generated_tail_work_has_an_early_generator_review():
    text = TAIL_RULES_FIXTURE.read_text(encoding="utf-8")
    assert tail_rule_violations(text) == []


def test_generator_review_scheduled_only_at_tail_fails_lint():
    text = TAIL_RULES_FIXTURE.read_text(encoding="utf-8").replace(
        "Generator review: EARLY, in parallel.",
        "Generator review: LAST.",
    )
    assert tail_rule_violations(text) == [
        "Q2: generated work lacks an EARLY generator review"
    ]


def test_queue_row_without_slice_passes_chart_rails():
    text = NO_SLICE_FIXTURE.read_text(encoding="utf-8")
    assert "SLICE:" not in text
    assert chart_cell_violations(text) == []
    assert size_l_rows_without_decomposition(text) == []
    assert tail_rule_violations(text) == []


def test_existing_slice_clause_still_passes_chart_rails():
    text = FIXTURE.read_text(encoding="utf-8")
    assert "SLICE:" in text
    assert chart_cell_violations(text) == []


def test_ceremony_chapter_omits_slice_grep_contract():
    text = (ROOT / "skills/chart-wave/references/00-ceremony-and-merge-class.md").read_text(
        encoding="utf-8"
    )
    assert "grep -E 'SLICE:" not in text
    assert "SLICE: (thin|thick)" not in text


def test_write_queue_chapter_omits_last_row_reattest_rule():
    text = (ROOT / "skills/chart-wave/references/14-step-4-write-queue.md").read_text(
        encoding="utf-8"
    )
    assert "conditional LAST-row rule" not in text
    assert "Charter the harness-map re-attest as the LAST row" not in text


def test_ceremony_chapter_requires_design_clause_with_four_parts():
    text = (ROOT / "skills/chart-wave/references/00-ceremony-and-merge-class.md").read_text(
        encoding="utf-8"
    )
    assert "`DESIGN:` is a required cell element" in text, "DESIGN: element not required"
    assert (
        "on any row that touches guard, certification, lint, parser or merge-path code."
        in text
    ), "DESIGN: row set differs"
    start = text.index("`DESIGN:` is a required cell element")
    definition = text[start : text.index("Example cell fragment", start)]
    for part in (
        "the **invariant** the code must hold",
        "the **observable inputs** the check reads",
        "the **accepted input grammar**",
        "the **fail-closed default**",
    ):
        assert part in definition, f"DESIGN: part missing from the definition: {part}"
    assert "before the `TAG:` suffix" in definition, "DESIGN: placement before TAG: not stated"
