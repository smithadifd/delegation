"""Direct checks for the shared Markdown section and table grammar."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sot_rows as rows  # noqa: E402


@pytest.fixture
def sot(tmp_path: Path) -> tuple[Path, list[str]]:
    lines = [
        "# Index\n",
        "intro\n",
        "## Queue DU\n",
        f"{rows.QUEUE_TABLE_HEADER}\n",
        f"{rows.QUEUE_TABLE_SEPARATOR}\n",
        "| DU1 | Item | Us | S | source | gate |\n",
        "## Notes\n",
        "note\n",
        "## Session #1 (2026-10-01)\n",
        "first\n",
        "### ROLL DU-1 (2026-10-01)\n",
        "roll one\n",
        "## Session #2 (2026-10-02)\n",
        "second\n",
        "### ROLL DV-2 (2026-10-02)\n",
        "roll two\n",
        "## End\n",
        "x" * 170 + "MATCH\n",
    ]
    path = tmp_path / "source.md"
    path.write_text("".join(lines), encoding="utf-8")
    return path, lines


def test_row_ids_and_headings() -> None:
    assert rows.is_row_id("DU-1_a")
    for value in ("", "1DU", "DU 1", "DU.1"):
        assert not rows.is_row_id(value)
    for heading in ("**DU1**", "**DU1** — tail", "**DU1** (paren)"):
        assert rows.row_heading_id(heading) == "DU1"
    assert rows.row_heading_id("**DU1** loose tail") is None
    assert rows.queue_heading_id("## Queue DU") == "DU"
    assert rows.queue_heading_id("### Queue DU") is None


def test_queue_span_stops_at_requested_boundary(sot: tuple[Path, list[str]]) -> None:
    _, lines = sot
    assert rows.queue_span(lines, "DU", boundary="h2") == (2, 6)
    assert rows.queue_span(lines, "DU", boundary="queue") == (2, len(lines))
    assert rows.queue_span(lines, "MISSING") is None
    assert rows.queue_span(["plain\n"]) == (0, 1)


def test_split_table_row_handles_outer_cells_and_escaped_pipes() -> None:
    line = r"| a\|b | c |"
    assert rows.split_table_row(line) == ["", "a|b", "c", ""]
    assert rows.split_table_row(line, trim_outer=True) == ["a|b", "c"]
    assert rows.split_table_row(r"| a\\| b |", trim_outer=True) == [r"a\\", "b"]


def test_queue_tables_require_header_and_separator(sot: tuple[Path, list[str]]) -> None:
    _, lines = sot
    decoy = "| DU0 | other | Us | S | source | gate |\n"
    text = decoy + "bad heading\n" + "".join(lines[3:6]) + "end\n"
    assert list(rows.iter_queue_table_bodies(text)) == [[lines[5].rstrip("\n")]]
    assert list(rows.iter_queue_table_bodies(decoy + lines[3] + decoy)) == []


def test_contract_heading_and_all_fields() -> None:
    fields = [f"{name}: value-{name}" for name in rows.CONTRACT_FIELDS]
    lines = ["**DU1** — title", "", rows.CONTRACT_MARKER, *fields]
    assert rows.contract_heading_id(lines, 2) == "DU1"
    assert rows.contract_heading_id(lines, 2, allow_blank_line=False) is None
    assert rows.contract_heading_id(lines[1:], 1) is None
    block, values = rows.parse_contract_fields(lines, 2)
    assert block == "\n".join([rows.CONTRACT_MARKER, *fields]) + "\n"
    assert values == {name: f"value-{name}" for name in rows.CONTRACT_FIELDS}
    with pytest.raises(rows.ContractShapeError, match="incomplete"):
        rows.parse_contract_fields(lines[:4], 2)
    with pytest.raises(rows.ContractShapeError, match="expected INTENT"):
        rows.parse_contract_fields(lines[:3] + ["WRONG: value", *fields[1:]], 2)


def test_contract_fields_include_optional_structured_origin_pair() -> None:
    fields = [f"{name}: value-{name}" for name in rows.CONTRACT_FIELDS]
    fields[2:2] = ["adr: 0035", "follow_up: EL4"]
    lines = ["**DU1**", rows.CONTRACT_MARKER, *fields]

    block, values = rows.parse_contract_fields(lines, 1)

    assert block == "\n".join([rows.CONTRACT_MARKER, *fields]) + "\n"
    assert values["adr"] == "0035"
    assert values["follow_up"] == "EL4"
    assert values["DECISIONS"] == "value-DECISIONS"


def _contract_block(*, newline: str, terminate_last: bool) -> str:
    fields = [f"{name}: value-{name}" for name in rows.CONTRACT_FIELDS]
    fields[2:2] = ["adr: 0035", "follow_up: EL4"]
    text = newline.join([rows.CONTRACT_MARKER, *fields])
    if terminate_last:
        text += newline
    return text


def test_contract_parse_identical_for_lf_crlf_and_unterminated_lines() -> None:
    """Contract parsing is identical for LF, CRLF and unterminated lines."""
    expected = {name: f"value-{name}" for name in rows.CONTRACT_FIELDS}
    expected["adr"] = "0035"
    expected["follow_up"] = "EL4"
    variants = (
        _contract_block(newline="\n", terminate_last=True),
        _contract_block(newline="\r\n", terminate_last=True),
        _contract_block(newline="\n", terminate_last=False),
        _contract_block(newline="\r\n", terminate_last=False),
    )
    parsed_fields = []
    for text in variants:
        bare_block, bare_fields = rows.parse_contract_fields(text.splitlines(), 0)
        kept_block, kept_fields = rows.parse_contract_fields(
            text.splitlines(keepends=True), 0
        )
        assert bare_fields == expected
        assert kept_fields == bare_fields
        assert "\r" not in "".join(kept_fields.values())
        assert "\n" not in "".join(kept_fields.values())
        if "\r" not in text:
            assert kept_block == bare_block
        else:
            assert bare_block == text.replace("\r\n", "\n") + (
                "" if text.endswith("\n") else "\n"
            )
        if text.endswith("\n"):
            assert kept_block == text
        else:
            assert kept_block == text + "\n"
        parsed_fields.append(bare_fields)
    assert parsed_fields[0] == parsed_fields[1] == parsed_fields[2] == parsed_fields[3]


def test_session_headers_and_dates(sot: tuple[Path, list[str]]) -> None:
    text = "".join(sot[1])
    headers = list(rows.iter_session_headers(text))
    assert [(h.level, h.number, h.tail) for h in headers] == [
        (2, 1, " (2026-10-01)"), (2, 2, " (2026-10-02)"),
    ]
    assert text[headers[0].start:headers[0].end] == "## Session #1 (2026-10-01)"
    assert list(rows.iter_session_headers(text, levels=(3,))) == []
    assert [rows.session_header_date(h) for h in headers] == ["2026-10-01", "2026-10-02"]
    assert rows.session_header_date(rows.SessionHeader(0, 0, 2, 3, " no date")) is None


def test_roll_stamps_and_queue_filter(sot: tuple[Path, list[str]]) -> None:
    text = "".join(sot[1])
    stamps = list(rows.iter_roll_stamps(text))
    assert [(s.queue, s.number, s.line_start, s.line_end) for s in stamps] == [
        ("DU", 1, 10, 12), ("DV", 2, 14, 16),
    ]
    assert text[stamps[0].start:stamps[0].end] == "".join(sot[1][10:12])
    assert stamps[0].tail == " (2026-10-01)"
    assert list(rows.iter_roll_stamps(text, queue="DU")) == stamps[:1]
    assert list(rows.iter_roll_stamps(text, queue="XX")) == []


@pytest.mark.parametrize(
    ("selector", "label", "spans"),
    [
        (["--queue", "DU"], "queue=DU", [(2, 6)]),
        (["--roll", "DU"], "roll=DU", [(10, 12)]),
        (["--sessions"], "sessions", [(8, 12), (12, 16)]),
        (["--sessions", "--last", "1"], "sessions last=1", [(12, 16)]),
        (["--heading", "## Notes"], "heading='## Notes'", [(6, 8)]),
    ],
)
def test_section_cli_exact_banner_and_body(
    sot: tuple[Path, list[str]], capsys: pytest.CaptureFixture[str],
    selector: list[str], label: str, spans: list[tuple[int, int]],
) -> None:
    path, lines = sot
    assert rows._main(["section", str(path), *selector]) == 0
    captured = capsys.readouterr()
    expected = ""
    for start, end in spans:
        body = "".join(lines[start:end])
        expected += (
            f"# sot_rows section {label} lines={start + 1}-{end} "
            f"bytes={len(body.encode('utf-8'))} of {len(''.join(lines).encode('utf-8'))}\n"
            + body
        )
    assert captured.out == expected
    assert captured.err == ""


def test_section_cli_no_match(sot: tuple[Path, list[str]], capsys: pytest.CaptureFixture[str]) -> None:
    path, _ = sot
    assert rows._main(["section", str(path), "--queue", "XX"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "sot_rows: no section matched queue=XX\n"


@pytest.mark.parametrize(
    ("args", "message"),
    [(["--queue", "DU", "--last", "1"], "--last requires --sessions"),
     (["--sessions", "--last", "0"], "--last must be positive")],
)
def test_last_cli_rejects_invalid_use(
    sot: tuple[Path, list[str]], capsys: pytest.CaptureFixture[str],
    args: list[str], message: str,
) -> None:
    with pytest.raises(SystemExit) as error:
        rows._main(["section", str(sot[0]), *args])
    assert error.value.code == 2
    assert message in capsys.readouterr().err


def test_grep_cli_numbers_and_clips_at_160(
    sot: tuple[Path, list[str]], capsys: pytest.CaptureFixture[str],
) -> None:
    path, lines = sot
    assert rows._main(["grep", str(path), "MATCH|Queue DU"]) == 0
    assert capsys.readouterr().out == f"3:## Queue DU\n18:{lines[17][:160]}\n"
