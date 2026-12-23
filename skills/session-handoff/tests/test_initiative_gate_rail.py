"""Required DI29 fixtures for the initiative-standing write rail."""

import io
from pathlib import Path

import initiative_gate_rail as rail
import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "initiative_gate"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def _complete_block() -> str:
    # Keep the charter marker in one place so each case changes one field.
    return _fixture("complete.md").replace(
        "DI1 is chartered but unmerged", "DI1 is planned but unmerged"
    )


def _cli_from_stdin(monkeypatch, capsys, text: str, mode: str, *args: str):
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    code = rail._main(["--mode", mode, "--mapped-row", "DI1", *args])
    return code, capsys.readouterr().out


_COMMON_FIELDS = [
    (
        "definition", "Andrew's definition of done condition",
        "Delivery condition", "definition-of-done",
    ),
    (
        "gate table", "| # | Gate | State | Owner · expected wave |",
        "| # | Work | State | Owner · expected wave |", "gate table",
    ),
    (
        "table columns", "| # | Gate | State | Owner · expected wave |",
        "| # | Gate | State | Lead · expected wave |", "gate table headers",
    ),
    (
        "gate rows",
        "| G10 | allocator contract | cleared #401 (test evidence) | — |\n"
        "| G11 | portable allocation | open — DI1 is planned but unmerged | Queue DI |",
        "", "no gate rows",
    ),
    ("gate id", "| G11 | portable allocation", "|  | portable allocation", "gate id"),
    pytest.param(
        "gate name", "| G11 | portable allocation |", "| G11 |  |", "Gate field",
        marks=pytest.mark.xfail(
            strict=True,
            reason="the rail accepts a gate row with an empty Gate cell",
        ),
        id="gate name",
    ),
    (
        "gate state", "| open — DI1 is planned but unmerged |",
        "| pending — DI1 is planned but unmerged |", "State field",
    ),
    (
        "gate owner", "| open — DI1 is planned but unmerged | Queue DI |",
        "| open — DI1 is planned but unmerged |  |", "Owner · expected wave field",
    ),
    ("progress", "Gates cleared 1 of 2", "Progress 1/2", "Gates cleared n of m"),
    ("left", "left: G11", "remaining: G11", "gates-left field"),
]


def _missing_field(monkeypatch, capsys, mode, old, new, named_field):
    complete = _complete_block()
    assert complete.count(old) == 1
    code, output = _cli_from_stdin(monkeypatch, capsys, complete, mode)
    assert code == 0, output
    assert output.startswith("PASS:")

    code, output = _cli_from_stdin(monkeypatch, capsys, complete.replace(old, new), mode)
    assert code == 1, output
    assert named_field in output


def test_complete_live_initiative_is_accepted():
    for mode in ("chart", "close"):
        passed, reasons = rail.check_initiative_gate_rail(
            _fixture("complete.md"), mode=mode, mapped_rows=["DI1"]
        )
        assert passed is True
        assert reasons == []


def test_incomplete_live_initiative_is_rejected_naming_missing_field():
    for mode in ("chart", "close"):
        passed, reasons = rail.check_initiative_gate_rail(
            _fixture("incomplete.md"), mode=mode, mapped_rows=["DI1"]
        )
        assert passed is False
        assert reasons == [
            'initiative "Harness + loop": missing \'Gates cleared n of m\' field'
        ]


def test_no_initiative_accepts_omission():
    for mode in ("chart", "close"):
        passed, reasons = rail.check_initiative_gate_rail(
            _fixture("no-initiative.md"), mode=mode
        )
        assert passed is True
        assert reasons == []


def test_known_mapping_cannot_omit_initiative_block():
    passed, reasons = rail.check_initiative_gate_rail(
        _fixture("no-initiative.md"), mode="chart", mapped_rows=["DI29"]
    )
    assert passed is False
    assert reasons == ["mapped Queue row(s) DI29 have no INITIATIVE block"]


def test_cli_fires_on_incomplete_live_initiative(capsys):
    exit_code = rail._main(
        [
            "--mode",
            "chart",
            "--mapped-row",
            "DI1",
            str(FIXTURES / "incomplete.md"),
        ]
    )
    output = capsys.readouterr().out
    assert exit_code == 1
    assert output.startswith("FAIL: initiative gate rail")
    assert "missing 'Gates cleared n of m' field" in output


@pytest.mark.parametrize(
    "field,old,new,named_field",
    _COMMON_FIELDS + [
        (
            "chartered", "Queue DI is chartered to clear",
            "Queue DI is assigned to clear", "chartered-gates field",
        ),
        ("finish plan", "FINISH PLAN:", "Completion plan:", "FINISH PLAN field"),
    ],
    ids=[case[0] for case in _COMMON_FIELDS] + ["chartered", "finish plan"],
)
def test_chart_mode_missing_field_matrix(monkeypatch, capsys, field, old, new, named_field):
    _missing_field(monkeypatch, capsys, "chart", old, new, named_field)


@pytest.mark.parametrize(
    "field,old,new,named_field",
    _COMMON_FIELDS + [
        ("cleared", "this session cleared:", "this session resolved:", "cleared-gates field"),
    ],
    ids=[case[0] for case in _COMMON_FIELDS] + ["cleared"],
)
def test_close_mode_missing_field_matrix(monkeypatch, capsys, field, old, new, named_field):
    _missing_field(monkeypatch, capsys, "close", old, new, named_field)


@pytest.mark.parametrize("mode", ["chart", "close"])
def test_mapped_row_omission(monkeypatch, capsys, mode):
    complete = _complete_block()
    code, output = _cli_from_stdin(monkeypatch, capsys, complete, mode)
    assert code == 0, output

    missing_block = complete.replace(
        '### INITIATIVE — "Harness + loop"', '### Status — "Harness + loop"'
    )
    code, output = _cli_from_stdin(monkeypatch, capsys, missing_block, mode)
    assert code == 1, output
    assert "mapped Queue row(s) DI1 have no INITIATIVE block" in output


@pytest.mark.parametrize("mode", ["chart", "close"])
def test_cli_io(monkeypatch, capsys, tmp_path, mode):
    complete = _complete_block()
    code, output = _cli_from_stdin(monkeypatch, capsys, complete, mode, "-")
    assert code == 0
    assert output == "PASS: initiative gate rail clean\n"

    output_file = tmp_path / "initiative.md"
    output_file.write_text(complete)
    code = rail._main(["--mode", mode, "--mapped-row", "DI1", str(output_file)])
    assert code == 0
    assert capsys.readouterr().out == "PASS: initiative gate rail clean\n"

    with pytest.raises(FileNotFoundError, match="absent.md"):
        rail._main(["--mode", mode, str(tmp_path / "absent.md")])
