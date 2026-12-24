"""The remaining markdown row-state readers parse Queue EF's blocks.

The fixture is a made-up slice in the shape of a real queue: EF53-EF57 carry the
`adr:` / `follow_up:` pair between ORIGIN and GOAL, and EF1 carries trailing
spaces on its heading and on every contract line. Each reader must accept both
shapes while still refusing a block that lacks a required key.
"""
from pathlib import Path

import pytest

import row_merge_probe as probe
import row_state_lint as lint
import row_state_writeback as writer

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = Path(__file__).with_name("fixtures") / "contract_blocks_queue_ef.md"
ROWS = ["EF1", "EF53", "EF54", "EF55", "EF56", "EF57"]



def source():
    """The clean committed slice, with EF1's heading and contract lines given
    the trailing spaces the real source carries (kept out of the tracked file so
    whitespace checks stay clean)."""
    lines = FIXTURE.read_text(encoding="utf-8").split("\n")
    start = lines.index("**EF1**")
    for index in range(start, start + 8):
        lines[index] += "  "
    return "\n".join(lines)


def read_writeback(text):
    return sorted(writer.parse_source(text, "EF")[2])


def read_probe(text):
    return sorted(row.row_id for row in probe.discover_rows(text, "EF") if len(row.text) > 6)




READERS = {
    "row_state_writeback": read_writeback,
    "row_state_lint": lambda text: (lint.findings(text, queue="EF"), read_writeback(text))[1],
    "row_merge_probe": read_probe,
}
REFUSALS = (ValueError,)


def drop_line(text, prefix, after):
    """Remove the first `prefix` line following the `after` marker line."""
    lines = text.split("\n")
    start = lines.index(after)
    for index in range(start, len(lines)):
        if lines[index].startswith(prefix):
            del lines[index]
            return "\n".join(lines)
    raise AssertionError(prefix)


@pytest.mark.parametrize("name", READERS)
def test_every_reader_parses_the_queue_ef_slice(name):
    assert READERS[name](source()) == sorted(ROWS)


def test_slice_keeps_the_shapes_under_test_byte_exact():
    text = source()
    assert "\nadr: 9999\nfollow_up: ZZ12\nGOAL: " in text
    assert "**EF1**  \ncontract: v3  \nINTENT: BOUNDED_EXPERIMENT  \n" in text


@pytest.mark.parametrize("name", READERS)
def test_trailing_spaces_on_every_contract_line_are_tolerated(name):
    text = source()
    lines = text.split("\n")
    start = lines.index("**EF53**")
    for index in range(start, start + 10):
        lines[index] = lines[index].rstrip() + "   "
    assert READERS[name]("\n".join(lines)) == sorted(ROWS)


def test_shared_parser_strips_trailing_whitespace_from_values():
    lines = ["contract: v3  ", "INTENT: CONFIRMED  ", "ORIGIN: x ", "adr: 9999 ",
             "follow_up: ZZ12\t", "GOAL: g  ", "OUTCOME: o", "QUESTIONS: none", "DECISIONS: d   "]
    _, fields = probe._sot_rows.parse_contract_fields(lines, 0)
    assert fields == {"INTENT": "CONFIRMED", "ORIGIN": "x", "adr": "9999",
                      "follow_up": "ZZ12", "GOAL": "g", "OUTCOME": "o",
                      "QUESTIONS": "none", "DECISIONS": "d"}


@pytest.mark.parametrize("name", READERS)
@pytest.mark.parametrize("row", ["EF53", "EF1"])
def test_a_block_missing_goal_still_fails(name, row):
    broken = drop_line(source(), "GOAL: ", f"**{row}**" + ("  " if row == "EF1" else ""))
    with pytest.raises(REFUSALS):
        READERS[name](broken)


@pytest.mark.parametrize("name", ["row_merge_probe"])
def test_an_unknown_key_between_origin_and_goal_still_fails(name):
    text = source().replace("\nadr: 9999\nfollow_up: ZZ12\n", "\nadr: 9999\nEVIDENCE: x\nfollow_up: ZZ12\n", 1)
    with pytest.raises(REFUSALS):
        READERS[name](text)


def test_writeback_still_tolerates_an_evidence_line():
    text = source().replace("\nfollow_up: ZZ12\n", "\nfollow_up: ZZ12\nEVIDENCE (x): y\n", 1)
    assert read_writeback(text) == sorted(ROWS)


@pytest.mark.parametrize("name", ["row_merge_probe"])
def test_missing_goal_is_refused_naming_the_goal_line(name):
    broken = drop_line(source(), "GOAL: ", "**EF53**")
    with pytest.raises(REFUSALS) as excinfo:
        READERS[name](broken)
    assert "GOAL" in str(excinfo.value)
