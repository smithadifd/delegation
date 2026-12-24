"""Retained section readers preserve bounded contents and absolute locations."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib"))
import sot_rows

TABLE = (
    "| # | Item | Who | Size | Source | Constraints / gate |\n"
    "|---|------|-----|------|--------|--------------------|\n"
)
SOT = (
    "# Wave\n"
    "preamble\n"
    "## Queue DG\n"
    + TABLE
    + "| DG1 | Old queue row | builder | S | fixture | TAG: BAU |\n"
    "## Queue DH\n"
    + TABLE
    + "| DH1 | Current row | builder | S | fixture | TAG: BAU |\n"
    "| DH2 | Second current row | builder | S | fixture | TAG: BAU |\n"
    "## Session #4 (2026-10-01)\n"
    "stamp\n"
    "## Session #5 (2026-10-02)\n"
    "stamp\n"
)


@pytest.fixture
def sot(tmp_path: Path) -> Path:
    path = tmp_path / "wave-current.md"
    path.write_text(SOT, encoding="utf-8")
    return path


@pytest.mark.parametrize("queue,offset", [(None, 6), ("DG", 2), ("DH", 6)])
def test_queue_section_retains_absolute_location_and_contents(sot, queue, offset):
    start, body = sot_rows.read_queue_section(sot, queue)
    assert start == offset
    expected = SOT.splitlines(keepends=True)[offset:6 if queue == "DG" else None]
    assert body == "".join(expected)


def test_queue_section_missing_is_absent(sot):
    assert sot_rows.read_queue_section(sot, "ZZ") is None


@pytest.mark.parametrize("session,line", [(4, 12), (5, 14), (99, None)])
def test_session_heading_line_preserves_absolute_location(sot, session, line):
    assert sot_rows.session_heading_line(sot, session) == line
