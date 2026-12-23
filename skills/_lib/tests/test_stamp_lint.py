import importlib.util
from pathlib import Path


PATH = Path(__file__).resolve().parents[1] / "stamp_lint.py"
SPEC = importlib.util.spec_from_file_location("stamp_lint", PATH)
LINT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LINT)


def test_backwards_pair_fails():
    errors = LINT.backwards_stamps("- 09:35 first\n- 08:57 second\n")
    assert len(errors) == 1, "a backwards ledger pair must fail"
    assert "line 2" in errors[0]


def test_monotone_block_passes():
    assert LINT.backwards_stamps("- 08:57 first\n- 08:57 second\n- 09:35 third\n") == [], (
        "equal and ascending stamps must pass"
    )


def test_explicit_next_date_allows_midnight():
    assert LINT.backwards_stamps(
        "- 2026-10-02 23:59 first\n- 2026-10-03 00:01 second\n"
    ) == [], "an explicit next date must allow midnight"


def test_bold_bullets_fail():
    assert len(LINT.backwards_stamps("- **09:35 EDT** first\n- **08:57 EDT** second\n")) == 1


def test_tilde_and_brackets_fail():
    assert len(LINT.backwards_stamps("- ~09:35 ET first\n- [08:57 ET] second\n")) == 1


def test_undated_et_and_edt_fail():
    errors = LINT.backwards_stamps("- ~09:35 ET\n- 08:57 EDT\n")
    assert len(errors) == 1, "undated ET and EDT must be compared as Eastern clock times"
    assert "line 2" in errors[0]


def test_labelled_stamp_after_other_time_fails():
    errors = LINT.backwards_stamps(
        "- meeting at 07:00 EDT; stamp: 09:35 ET\n"
        "- meeting at 12:00 EDT; stamp: 08:57 EDT\n"
    )
    assert len(errors) == 1, "an earlier mentioned time must not replace the labelled stamp"
    assert "line 2" in errors[0]


def test_first_stamp_precedes_later_zoned_mention():
    assert LINT.backwards_stamps(
        "- meeting at 07:00; 09:35 ET\n"
        "- meeting at 12:00; 08:57 EDT\n"
    ) == [], "the first time on each line is its stamp without a stamp: label"


def test_leading_stamp_precedes_later_zoned_event_time():
    errors = LINT.backwards_stamps(
        "- 09:35 status: event at 08:00 EDT\n"
        "- 08:57 status: event at 09:00 EDT\n"
    )
    assert len(errors) == 1, "a later zoned event time must not replace a leading stamp"
    assert "line 2" in errors[0]


def test_later_table_column_fails():
    assert len(LINT.backwards_stamps("| first | 09:35 |\n| second | 08:57 |\n")) == 1


def test_iso_stamp_fails():
    assert len(LINT.backwards_stamps("- 2026-10-02T09:35 first\n- 2026-10-02T08:57 second\n")) == 1


def test_stamped_heading_is_checked():
    assert len(LINT.backwards_stamps("### ~09:35 ET first\n- 08:57 ET second\n")) == 1


def test_blank_line_resets_block():
    assert LINT.backwards_stamps("- 09:35 first\n\n- 08:57 second\n") == []


def test_unstamped_heading_resets_block():
    assert LINT.backwards_stamps("- 09:35 first\n### Next block\n- 08:57 second\n") == []


def test_invalid_date_is_reported():
    assert LINT.backwards_stamps("- 2026-13-45 09:35 invalid\n") == [
        "line 1: invalid stamp date 2026-13-45"
    ]


def test_fenced_code_is_ignored():
    assert LINT.backwards_stamps(
        "- 09:35 first\n```text\n- 09:35 sample\n- 08:57 sample\n```\n- 08:57 new block\n"
    ) == []


def test_z_stamps_are_compared():
    assert len(LINT.backwards_stamps("- 09:35Z first\n- 08:57Z second\n")) == 1


def test_mixed_z_and_eastern_use_utc():
    assert len(LINT.backwards_stamps("- 13:35Z first\n- 08:57 EDT second\n")) == 1
    assert LINT.backwards_stamps("- 09:35Z first\n- 08:57 EDT later in UTC\n") == []


def test_dated_et_uses_local_offset():
    assert len(LINT.backwards_stamps("- 2026-10-02 13:35Z first\n- 2026-10-02 08:57 ET second\n")) == 1
    assert LINT.backwards_stamps("- 2026-10-02 09:35Z first\n- 2026-10-02 08:57 ET later in UTC\n") == []


def test_unzoned_stamps_compare_only_each_other():
    assert LINT.backwards_stamps("- 09:35Z first\n- 08:57 unzoned\n") == []
    assert len(LINT.backwards_stamps("- 09:35 first\n- 08:57 second\n")) == 1


def test_missing_file_exits_two_without_traceback(tmp_path, monkeypatch, capsys):
    import sys

    monkeypatch.setattr(sys, "argv", ["stamp_lint.py", str(tmp_path / "absent.md")])
    assert LINT.main() == 2
    output = capsys.readouterr().out
    assert len(output.splitlines()) == 1
    assert "absent.md" in output


def test_unreadable_path_exits_two(tmp_path, monkeypatch, capsys):
    import sys

    monkeypatch.setattr(sys, "argv", ["stamp_lint.py", str(tmp_path)])
    assert LINT.main() == 2
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_est_offset_uses_utc():
    assert len(LINT.backwards_stamps("- 14:35Z first\n- 08:57 EST second\n")) == 1
    assert LINT.backwards_stamps("- 09:35Z first\n- 08:57 EST later in UTC\n") == []


def test_findings_exit_one(tmp_path, monkeypatch, capsys):
    import sys

    path = tmp_path / "ledger.md"
    path.write_text("- 09:35 first\n- 08:57 second\n")
    monkeypatch.setattr(sys, "argv", ["stamp_lint.py", str(path)])
    assert LINT.main() == 1
    assert "line 2" in capsys.readouterr().out
