"""The launcher and the packet writer against launch_rows.py and its line grammars.

The launcher runs the helper isolated, and packet_writer.py reads an ITEMS line as
the helper and ledger-drift.py do. The lines and those two parsers come from
test_launch_rows.py, which tests the helper itself. The launcher-level cases are in
launch-rows-cases.sh beside this file, run by test-launch-seat.sh.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from test_launch_rows import ITEMS_PIN_LINES, drift_parse, launch_rows, load_by_path, rows_parse

HERE = Path(__file__).resolve().parent
LAUNCHER = HERE.parents[2] / "scripts" / "launch-seat.sh"
PACKET_WRITER = load_by_path("packet_writer_pin", HERE.parents[1] / "orchestrate" / "packet_writer.py")


# --- S4: isolated mode (T15) --------------------------------------------------


def test_every_launcher_invocation_runs_isolated():
    lines = LAUNCHER.read_text(encoding="utf-8").splitlines()
    runs = [line for line in lines if re.search(r'python3\b[^\n]*"\$launch_rows_helper"', line)]
    # The ROWS parse, the ITEMS parse of a continuation, and the runner.
    assert len(runs) == 3, runs
    for line in runs:
        assert 'python3 -I "$launch_rows_helper"' in line, line
    for line in lines:
        if "launch_rows_helper" in line and "python3" not in line:
            assert re.search(r'launch_rows_helper=|\[ -f "\$launch_rows_helper" \]', line), line


# --- the ITEMS grammar (a continuation packet's ids) ---------------------------


def writer_parse(line: str):
    reasons = PACKET_WRITER.items_line_reasons(line)
    if reasons:
        return ("refused", reasons[0])
    return ("ids", launch_rows.parse_items_line(line))


@pytest.mark.parametrize("line", ITEMS_PIN_LINES)
def test_the_three_items_grammars_agree_line_by_line(line):
    # E2: ledger-drift's parser, launch_rows --grammar items and packet_writer's
    # lint give the same ids and the same refusal reason for every line.
    expected = drift_parse(line)
    assert rows_parse(line) == expected, line
    assert writer_parse(line) == expected, line
