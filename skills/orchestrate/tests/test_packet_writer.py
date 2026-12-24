"""Tests for packet_writer.py and the open-PR diff helper.

Guards the contract: before `packet final`, every open `roll-*` PR from `gh`
across target repos is diffed against § 3 of the packet; any open PR
missing from § 3 is added with its identifier or flagged `UNOWNED`.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from skills.orchestrate import packet_pr_diff, packet_writer

FIXTURE_PACKET = """# handoff-1.txt
## § 0 Rules
The § 3 entries belong to session-1 until you receive "packet final" over SendMessage; start at the row named below and collect § 3 only after that.
START: DW17

## § 1 Rows
- DW15: DONE
- DW16: IN FLIGHT

## § 3 Lanes
- DW15: smithadifd/claude-toolkit#760 [READY]

## § 4 DONE
- DW15: merged

## § 6 Open elections
none
"""


def test_diff_helper_flags_unowned_when_open_pr_absent_from_section_3():
    """An open roll-* PR absent from § 3 with no row id in branch or title is flagged UNOWNED."""
    open_prs = [
        {
            "number": 760,
            "title": "fix: gated merge",
            "headRefName": "roll-dw/dw15",
            "url": "https://github.com/smithadifd/claude-toolkit/pull/760",
            "repo": "smithadifd/claude-toolkit",
        },
        {
            "number": 765,
            "title": "unowned experiment branch",
            "headRefName": "roll-scratch-held",
            "url": "https://github.com/smithadifd/claude-toolkit/pull/765",
            "repo": "smithadifd/claude-toolkit",
        },
    ]

    missing = packet_writer.diff_open_prs_against_section_3(FIXTURE_PACKET, open_prs)

    assert len(missing) == 1
    absent_entry = missing[0]
    assert absent_entry["pr"]["number"] == 765
    assert absent_entry["row_id"] == "UNOWNED"
    assert absent_entry["flagged"] == "UNOWNED"
    assert "UNOWNED: smithadifd/claude-toolkit#765" in absent_entry["formatted_line"]


def test_diff_helper_adds_row_id_when_branch_or_title_names_row():
    """An open roll-* PR absent from § 3 with an identifiable row id is added with that row id."""
    open_prs = [
        {
            "number": 763,
            "title": "feat(orchestrate): packet final PR diff",
            "headRefName": "roll-dw/dw16",
            "url": "https://github.com/smithadifd/claude-toolkit/pull/763",
            "repo": "smithadifd/claude-toolkit",
        },
        {
            "number": 764,
            "title": "DL-FYI: record close findings",
            "headRefName": "roll-dl-fyi",
            "url": "https://github.com/smithadifd/claude-toolkit/pull/764",
            "repo": "smithadifd/claude-toolkit",
        },
    ]

    missing = packet_writer.diff_open_prs_against_section_3(FIXTURE_PACKET, open_prs)

    assert len(missing) == 2
    assert missing[0]["row_id"] == "DW16"
    assert missing[0]["flagged"] is None
    assert "- DW16: smithadifd/claude-toolkit#763" in missing[0]["formatted_line"]

    assert missing[1]["row_id"] == "DL-FYI"
    assert missing[1]["flagged"] is None
    assert "- DL-FYI: smithadifd/claude-toolkit#764" in missing[1]["formatted_line"]


def test_diff_helper_clean_when_all_prs_present_in_section_3():
    """When all open roll-* PRs are already listed in § 3, diff is clean."""
    open_prs = [
        {
            "number": 760,
            "title": "fix: gated merge",
            "headRefName": "roll-dw/dw15",
            "url": "https://github.com/smithadifd/claude-toolkit/pull/760",
            "repo": "smithadifd/claude-toolkit",
        },
    ]

    missing = packet_writer.diff_open_prs_against_section_3(FIXTURE_PACKET, open_prs)
    assert missing == []


def test_reconcile_packet_section_3_appends_missing_prs_in_place():
    """Reconciling packet text appends missing PRs into § 3 without altering other sections."""
    open_prs = [
        {
            "number": 760,
            "title": "fix: gated merge",
            "headRefName": "roll-dw/dw15",
            "url": "https://github.com/smithadifd/claude-toolkit/pull/760",
        },
        {
            "number": 763,
            "title": "DW16 feature",
            "headRefName": "roll-dw/dw16",
            "url": "https://github.com/smithadifd/claude-toolkit/pull/763",
        },
        {
            "number": 765,
            "title": "unowned branch",
            "headRefName": "roll-mystery",
            "url": "https://github.com/smithadifd/claude-toolkit/pull/765",
        },
    ]

    updated, missing = packet_writer.reconcile_packet_section_3(FIXTURE_PACKET, open_prs)
    assert len(missing) == 2

    sec3 = packet_writer.extract_section_3(updated)
    assert "#760" in sec3
    assert "- DW16: smithadifd/claude-toolkit#763" in sec3
    assert "- UNOWNED: smithadifd/claude-toolkit#765" in sec3
    assert updated.startswith("# handoff-1.txt\n## § 0 Rules\n")
    assert "## § 4 DONE\n- DW15: merged" in updated
    assert "## § 6 Open elections\nnone" in updated


def test_reconcile_packet_section_3_creates_section_if_missing():
    """If § 3 is missing, reconcile inserts ## § 3 Lanes before ## § 4."""
    packet_without_sec3 = "# handoff.txt\n## § 0 Rules\nSTART: X\n## § 4 DONE\nnone\n"
    open_prs = [
        {
            "number": 100,
            "title": "scratch PR",
            "headRefName": "roll-scratch",
            "url": "https://github.com/smithadifd/claude-toolkit/pull/100",
        }
    ]
    updated, missing = packet_writer.reconcile_packet_section_3(packet_without_sec3, open_prs)
    assert len(missing) == 1
    assert "## § 3 Lanes\n- UNOWNED: smithadifd/claude-toolkit#100" in updated
    assert "## § 4 DONE" in updated


def test_cli_diff_flags_absent_pr_and_updates_file(tmp_path: Path):
    """CLI diff helper detects absent open PR, flags UNOWNED, and updates packet under --write."""
    pkt_file = tmp_path / "handoff-test.txt"
    pkt_file.write_text(FIXTURE_PACKET, encoding="utf-8")

    prs_file = tmp_path / "prs.json"
    prs_file.write_text(
        json.dumps([
            {
                "number": 760,
                "title": "fix: gated merge",
                "headRefName": "roll-dw/dw15",
                "url": "https://github.com/smithadifd/claude-toolkit/pull/760",
            },
            {
                "number": 800,
                "title": "held PR without row id",
                "headRefName": "roll-held-work",
                "url": "https://github.com/smithadifd/claude-toolkit/pull/800",
            },
        ]),
        encoding="utf-8",
    )

    script = Path(packet_writer.__file__).resolve()
    # Check-only run exits 1 when missing
    res_check = subprocess.run(
        [sys.executable, str(script), "--packet", str(pkt_file), "--prs-json", str(prs_file), "--check"],
        capture_output=True,
        text=True,
    )
    assert res_check.returncode == 1
    assert "Found 1 open roll-* PR(s) missing from § 3:" in res_check.stdout
    assert "#800 [UNOWNED]" in res_check.stdout

    # Run with --write to reconcile
    res_write = subprocess.run(
        [sys.executable, str(script), "--packet", str(pkt_file), "--prs-json", str(prs_file), "--write"],
        capture_output=True,
        text=True,
    )
    assert res_write.returncode == 0
    assert "Updated" in res_write.stdout

    # Now verify the packet on disk contains the flagged PR in § 3
    updated_content = pkt_file.read_text(encoding="utf-8")
    sec3 = packet_writer.extract_section_3(updated_content)
    assert "- UNOWNED: smithadifd/claude-toolkit#800" in sec3


def test_packet_pr_diff_alias_reexports():
    """packet_pr_diff module exports the same diff helper functions."""
    assert packet_pr_diff.diff_open_prs_against_section_3 is packet_writer.diff_open_prs_against_section_3
    assert packet_pr_diff.reconcile_packet_section_3 is packet_writer.reconcile_packet_section_3


def test_query_uses_supported_fields_and_explicit_limit(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        assert cmd[cmd.index("--json") + 1] == "number,title,headRefName,url,isDraft"
        assert "--limit" in cmd, "PR query must exceed the default result cap"
        assert int(cmd[cmd.index("--limit") + 1]) == 1000
        return subprocess.CompletedProcess(cmd, 0, "[]", "")

    monkeypatch.setattr(packet_writer.subprocess, "run", fake_run)
    assert packet_writer.list_open_roll_prs(["owner/first", "owner/second"]) == []
    assert [cmd[cmd.index("--repo") + 1] for cmd in calls] == ["owner/first", "owner/second"]


def test_query_failure_exits_nonzero(monkeypatch, tmp_path, capsys):
    packet = tmp_path / "packet.txt"
    packet.write_text(FIXTURE_PACKET)

    def fake_run(cmd, **kwargs):
        raise subprocess.CalledProcessError(1, cmd, stderr="unknown field")

    monkeypatch.setattr(packet_writer.subprocess, "run", fake_run)
    assert packet_writer.main(["--packet", str(packet), "--check"]) == 2
    assert "error: gh pr list failed" in capsys.readouterr().err


def test_empty_query_output_exits_nonzero(monkeypatch, tmp_path, capsys):
    packet = tmp_path / "packet.txt"
    packet.write_text(FIXTURE_PACKET)

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(packet_writer.subprocess, "run", fake_run)
    assert packet_writer.main(["--packet", str(packet), "--check"]) == 2, "empty gh output is invalid JSON"
    assert "error: gh pr list failed" in capsys.readouterr().err


def test_query_at_limit_exits_nonzero(monkeypatch, tmp_path, capsys):
    packet = tmp_path / "packet.txt"
    packet.write_text(
        "## § 3 Lanes\n"
        + "".join(f"- owner/first#{number}\n" for number in range(1, 1001))
    )
    prs = [{"number": number, "repo": "owner/first"} for number in range(1, 1001)]

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, json.dumps(prs), "")

    monkeypatch.setattr(packet_writer.subprocess, "run", fake_run)
    assert packet_writer.main(["--packet", str(packet), "--check"]) == 2, "a full page may omit open PRs"
    assert "invalid or saturated result" in capsys.readouterr().err


def test_repo_qualified_reference_matches_without_repo_field():
    pr = {
        "number": 784,
        "headRefName": "roll-dw/dw16",
        "url": "https://github.com/owner/first/pull/784",
    }
    assert packet_writer.diff_open_prs_against_section_3(
        "## § 3 Lanes\n- DW16: owner/first#784 [UNVERIFIED]\n", [pr]
    ) == []


def test_same_number_in_other_repository_does_not_match():
    prs = [
        {"number": 123, "headRefName": "roll-aa/aa1", "url": "https://github.com/owner/first/pull/123"},
        {"number": 123, "headRefName": "roll-bb/bb2", "url": "https://github.com/owner/second/pull/123"},
    ]
    missing = packet_writer.diff_open_prs_against_section_3("## § 3 Lanes\n- AA1: #123\n", prs)
    assert len(missing) == 2, "bare PR number cannot identify a repository"


def test_bare_number_does_not_match_a_single_queried_repository():
    pr = {"number": 123, "headRefName": "roll-bb/bb2", "url": "https://github.com/owner/second/pull/123"}
    missing = packet_writer.diff_open_prs_against_section_3(
        "## § 3 Lanes\n- AA1: owner/first#123\n- other item: #123\n", [pr]
    )
    assert len(missing) == 1, "bare PR number cannot identify a repository"


def test_branch_reference_requires_complete_token():
    pr = {"number": 784, "headRefName": "roll-dw/dw1", "url": "https://github.com/owner/first/pull/784"}
    missing = packet_writer.diff_open_prs_against_section_3(
        "## § 3 Lanes\n- DW1: roll-dw/dw160\n", [pr]
    )
    assert len(missing) == 1, "longer branch names cannot stand for this PR"


def test_branch_reference_requires_matching_repository_and_number():
    prs = [
        {"number": 999, "headRefName": "roll-dw/dw16", "url": "https://github.com/owner/first/pull/999"},
        {"number": 784, "headRefName": "roll-dw/dw16", "url": "https://github.com/owner/second/pull/784"},
    ]
    sec3 = "- DW16: owner/first#999 (roll-dw/dw16)\n"
    assert packet_writer.pr_matches_section_3(prs[0], sec3, branch_is_unique=True)
    assert not packet_writer.pr_matches_section_3(prs[1], sec3, branch_is_unique=True), "another repository's branch must not hide this PR"

    wrong_number = {"number": 784, "headRefName": "roll-dw/dw16", "url": prs[0]["url"].replace("999", "784")}
    assert not packet_writer.pr_matches_section_3(wrong_number, sec3, branch_is_unique=True), "a branch beside another PR number must not hide this PR"


def test_branch_reference_requires_repository_without_pr_number():
    pr = {"number": 784, "headRefName": "roll-dw/dw16", "url": "https://github.com/owner/second/pull/784"}
    packet = "## § 3 Lanes\n- DW16: owner/first (roll-dw/dw16)\n"
    missing = packet_writer.diff_open_prs_against_section_3(packet, [pr])
    assert len(missing) == 1, "a branch in another repository must not hide this PR"


def test_branch_reference_with_repository_and_no_pr_number_matches():
    pr = {"number": 784, "headRefName": "roll-dw/dw16", "url": "https://github.com/owner/first/pull/784"}
    sec3 = "- DW16: owner/first (roll-dw/dw16)\n"
    assert packet_writer.pr_matches_section_3(pr, sec3, branch_is_unique=True)
    missing = packet_writer.diff_open_prs_against_section_3("## § 3 Lanes\n" + sec3, [pr])
    assert len(missing) == 1, "a head line that does not parse lists no PR"


def test_branch_only_reference_does_not_hide_shared_head_prs():
    prs = [
        {"number": 10, "headRefName": "roll-dw/dw16", "url": "https://github.com/owner/first/pull/10"},
        {"number": 11, "headRefName": "roll-dw/dw16", "url": "https://github.com/owner/first/pull/11"},
    ]
    packet = "## § 3 Lanes\n- DW16: owner/first (roll-dw/dw16)\n"
    missing = packet_writer.diff_open_prs_against_section_3(packet, prs)
    assert [item["pr"]["number"] for item in missing] == [10, 11], "a shared branch cannot identify either PR"


def test_repo_qualified_reference_requires_number_boundary():
    pr = {"number": 784, "headRefName": "roll-dw/dw16", "url": "https://github.com/owner/first/pull/784"}
    packet = "## § 3 Lanes\n- DW16: owner/first#7840\n"
    missing = packet_writer.diff_open_prs_against_section_3(packet, [pr])
    assert len(missing) == 1, "a longer PR number must not match"


# § 3 round ledger (SD1): one `<label>: <value>` per indented line under a
# head line that holds only the row, the PR and the bracketed status. The PR
# title is the `title:` label, verbatim to end of line, never parsed.

SECTION_3_LEDGER_FIELDS = (
    "PR and head",
    "round per family",
    "last verdict per family",
    "open BUG ids",
    "hand-back and result paths",
    "grants and waivers",
    "next step",
    "title",
)
SEVEN_LEDGER_FIELDS = SECTION_3_LEDGER_FIELDS[:-1]
ROUND_4_PROBE_TITLE = (
    "a) - UNVERIFIED; PR and head: x; round per family: x; "
    "last verdict per family: x; open BUG ids: x; "
    "hand-back and result paths: x; grants and waivers: x; next step: x"
)


def _ledger_values():
    return {
        "PR and head": "owner/repo#1141@deadbeef",
        "round per family": "claude r2/3, sol r2/3",
        "last verdict per family": "claude CHANGES, sol APPROVE",
        "open BUG ids": "none",
        "hand-back and result paths": "/hb.md /run.json",
        "grants and waivers": "none",
        "next step": "r2 fix",
        "title": "feat(roll card): round-ledger packet rows",
    }


def _ledger_row(*, head="- CP1: owner/repo#1141 [UNVERIFIED]", omit=(), **overrides):
    """Build a multi-line § 3 row; overrides use `_` for spaces in labels."""
    values = _ledger_values()
    for key, value in overrides.items():
        values[key.replace("_", " ")] = value
    lines = [head]
    for name, value in values.items():
        if name in omit:
            continue
        lines.append(f"  {name}: {value}")
    return "\n".join(lines)


def _ledger_packet(row: str) -> str:
    return (
        "# handoff-1.txt\n"
        "## § 0 Rules\n"
        "START: CP1\n\n"
        f"## § 3 Lanes\n{row}\n\n"
        "## § 4 DONE\n"
    )


def _run_ledger_check(tmp_path: Path, packet_text: str, capsys, extra=()):
    packet = tmp_path / "handoff.txt"
    packet.write_text(packet_text, encoding="utf-8")
    prs = tmp_path / "prs.json"
    prs.write_text("[]", encoding="utf-8")
    argv = ["--packet", str(packet), "--prs-json", str(prs), "--check", *extra]
    code = packet_writer.main(argv)
    captured = capsys.readouterr()
    return code, f"{captured.out}\n{captured.err}"


def _missing(combined: str) -> set[str]:
    prefix = "error: CP1 missing ledger field: "
    return {
        line[len(prefix):]
        for line in combined.splitlines()
        if line.startswith(prefix)
    }


# 1. Well-formed row.
def test_check_accepts_well_formed_section_3_ledger_row(tmp_path: Path, capsys):
    code, combined = _run_ledger_check(tmp_path, _ledger_packet(_ledger_row()), capsys)
    assert code == 0, combined
    assert "error:" not in combined, combined


# 2. Each of the eight labels is required.
@pytest.mark.parametrize("field", SECTION_3_LEDGER_FIELDS)
def test_check_refuses_section_3_row_missing_one_ledger_field(tmp_path: Path, capsys, field: str):
    code, combined = _run_ledger_check(
        tmp_path, _ledger_packet(_ledger_row(omit=(field,))), capsys
    )
    assert code == 1, combined
    assert f"error: CP1 missing ledger field: {field}" in combined, combined
    assert _missing(combined) == {field}, combined


# 3. Round-4 forge: labels inside the title never count.
def test_check_refuses_ledger_labels_only_inside_title(tmp_path: Path, capsys):
    row = _ledger_row(omit=SEVEN_LEDGER_FIELDS, title=ROUND_4_PROBE_TITLE)
    code, combined = _run_ledger_check(tmp_path, _ledger_packet(row), capsys)
    assert code == 1, combined
    assert _missing(combined) == set(SEVEN_LEDGER_FIELDS), combined


def test_write_then_check_refuses_round_4_forged_title(tmp_path: Path, capsys):
    packet = tmp_path / "handoff.txt"
    packet.write_text(
        "# handoff-1.txt\n## § 0 Rules\nSTART: CP1\n\n## § 3 Lanes\n\n## § 4 DONE\n",
        encoding="utf-8",
    )
    prs = tmp_path / "prs.json"
    prs.write_text(
        json.dumps([{
            "number": 1186,
            "title": ROUND_4_PROBE_TITLE,
            "headRefName": "roll-ff/sd1-seat-drain",
            "url": "https://github.com/owner/repo/pull/1186",
        }]),
        encoding="utf-8",
    )
    base = ["--packet", str(packet), "--prs-json", str(prs)]
    assert packet_writer.main([*base, "--write"]) == 0
    capsys.readouterr()
    written = packet_writer.extract_section_3(packet.read_text(encoding="utf-8"))
    assert f"  title: {ROUND_4_PROBE_TITLE}\n" in written, written
    code = packet_writer.main([*base, "--check"])
    combined = capsys.readouterr().err
    assert code == 1, combined
    for field in SEVEN_LEDGER_FIELDS:
        assert f"missing ledger field: {field}" in combined, combined


# 4. Titles with delimiters are data, not structure.
@pytest.mark.parametrize("title", ["call();", "fix(a): b)", "x; y: z"])
def test_check_accepts_titles_with_delimiters(tmp_path: Path, capsys, title: str):
    row = _ledger_row(title=title)
    code, combined = _run_ledger_check(tmp_path, _ledger_packet(row), capsys)
    assert code == 0, combined
    assert "error:" not in combined, combined


# 5. The head line holds one bracketed status and no parentheses.
@pytest.mark.parametrize(
    "head",
    [
        "- CP1: owner/repo#1141 [UNVERIFIED] [READY]",
        "- CP1: owner/repo#1141 (title) [UNVERIFIED]",
        "- CP1: owner/repo#1141 [UNVERIFIED (r2)]",
        "- CP1: owner/repo#1141",
    ],
    ids=["two-brackets", "paren-title", "paren-in-status", "no-status"],
)
def test_check_refuses_malformed_head_line(tmp_path: Path, capsys, head: str):
    code, combined = _run_ledger_check(
        tmp_path, _ledger_packet(_ledger_row(head=head)), capsys
    )
    assert code == 1, combined
    assert "error: CP1 head line does not parse:" in combined, combined


def test_check_accepts_url_head_line(tmp_path: Path, capsys):
    row = _ledger_row(head="- CP1: https://github.com/owner/repo/pull/1141 [READY]")
    code, combined = _run_ledger_check(tmp_path, _ledger_packet(row), capsys)
    assert code == 0, combined


# 6. A status may hold several words.
@pytest.mark.parametrize("status", ["NEEDS FIX", "UNVERIFIED r2"])
def test_check_accepts_multi_word_status(tmp_path: Path, capsys, status: str):
    head = f"- CP1: owner/repo#1141 [{status}]"
    code, combined = _run_ledger_check(
        tmp_path, _ledger_packet(_ledger_row(head=head)), capsys
    )
    assert code == 0, combined
    code, combined = _run_ledger_check(
        tmp_path, _ledger_packet(_ledger_row(head=head, omit=("open BUG ids",))), capsys
    )
    assert code == 1, combined
    assert "head line does not parse" not in combined, combined
    assert _missing(combined) == {"open BUG ids"}, combined


# 7. An empty or whitespace value is missing.
@pytest.mark.parametrize("value", ["", "   "], ids=["empty", "whitespace"])
def test_check_refuses_empty_ledger_value(tmp_path: Path, capsys, value: str):
    row = _ledger_row(next_step=value)
    code, combined = _run_ledger_check(tmp_path, _ledger_packet(row), capsys)
    assert code == 1, combined
    assert _missing(combined) == {"next step"}, combined


# 8. A repeated label refuses.
def test_check_refuses_repeated_label(tmp_path: Path, capsys):
    row = _ledger_row() + "\n  next step: r3 review"
    code, combined = _run_ledger_check(tmp_path, _ledger_packet(row), capsys)
    assert code == 1, combined
    assert "error: CP1 repeated ledger label: next step" in combined, combined


# 9. An indented line with no ledger label refuses.
@pytest.mark.parametrize("line", ["  some note", "  note: held for CI", "  note: next step: x"])
def test_check_refuses_unlabelled_continuation_line(tmp_path: Path, capsys, line: str):
    row = _ledger_row() + "\n" + line
    code, combined = _run_ledger_check(tmp_path, _ledger_packet(row), capsys)
    assert code == 1, combined
    assert f"error: CP1 unlabelled line: {line.strip()!r}" in combined, combined


# 10. Labels after a blank line or on unindented lines are not the row's.
@pytest.mark.parametrize("separator", ["\n\n", "\n"], ids=["blank-line", "unindented"])
def test_check_ignores_labels_outside_the_row(tmp_path: Path, capsys, separator: str):
    note = "\n".join(
        f"{name}: {value}"
        for name, value in _ledger_values().items()
        if name != "title"
    )
    row = _ledger_row(omit=SEVEN_LEDGER_FIELDS) + separator + note
    code, combined = _run_ledger_check(tmp_path, _ledger_packet(row), capsys)
    assert code == 1, combined
    assert _missing(combined) == set(SEVEN_LEDGER_FIELDS), combined


# 11. Labels on the head line do not count.
def test_check_ignores_labels_on_head_line(tmp_path: Path, capsys):
    row = _ledger_row(head="- CP1: o/r#1 [UNVERIFIED] next step: x", omit=("next step",))
    code, combined = _run_ledger_check(tmp_path, _ledger_packet(row), capsys)
    assert code == 1, combined
    assert "missing ledger field: next step" in combined, combined


# 12. --write emits the whole skeleton with <fill> values; unfilled refuses.
def test_format_lane_entry_round_trips_as_unfilled_row(tmp_path: Path, capsys):
    pr = {
        "number": 1141,
        "title": "feat(x): y\r\nsecond line",
        "headRefName": "roll-cp/cp1",
        "url": "https://github.com/owner/repo/pull/1141",
    }
    entry = packet_writer.format_lane_entry(pr, row_id="CP1")
    head, fields, errors = packet_writer.parse_section_3_row(entry)
    assert errors == [], entry
    assert head == {"row": "CP1", "ref": "owner/repo#1141", "status": "UNVERIFIED"}
    assert list(fields) == list(SECTION_3_LEDGER_FIELDS), entry
    for field in SEVEN_LEDGER_FIELDS:
        assert fields[field] == "<fill>", entry
    assert fields["title"] == "feat(x): y second line", entry
    code, combined = _run_ledger_check(tmp_path, _ledger_packet(entry), capsys)
    assert code == 1, combined
    assert _missing(combined) == set(SEVEN_LEDGER_FIELDS), combined


# 13. The open-PR matcher still finds rows whose title is on a continuation line.
@pytest.mark.parametrize(
    "head",
    [
        "- CP1: owner/repo#1141 [UNVERIFIED]",
        "- CP1: https://github.com/owner/repo/pull/1141 [UNVERIFIED]",
    ],
    ids=["repo-number", "url"],
)
def test_pr_matcher_finds_multi_line_row(head: str):
    pr = {
        "number": 1141,
        "title": "feat(roll card): round-ledger packet rows",
        "headRefName": "roll-cp/cp1",
        "url": "https://github.com/owner/repo/pull/1141",
    }
    row = _ledger_row(head=head, PR_and_head="pending")
    packet = _ledger_packet(row)
    assert packet_writer.diff_open_prs_against_section_3(packet, [pr]) == []
    other = dict(
        pr,
        number=1142,
        url="https://github.com/owner/repo/pull/1142",
        headRefName="roll-cp/cp2",
    )
    assert len(packet_writer.diff_open_prs_against_section_3(packet, [other])) == 1


# 14. Kept from earlier rounds.
def test_check_refuses_packet_with_no_section_3(tmp_path: Path, capsys):
    packet_text = "# handoff-1.txt\n## § 0 Rules\nSTART: CP1\n\n## § 4 DONE\nnone\n"
    code, combined = _run_ledger_check(tmp_path, packet_text, capsys)
    assert code == 1, combined
    assert "missing § 3" in combined, combined


def test_check_with_scratch_refuses_missing_ledger_field(tmp_path: Path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    code, combined = _run_ledger_check(
        tmp_path,
        _ledger_packet(_ledger_row(omit=("next step",))),
        capsys,
        extra=["--scratch", str(scratch)],
    )
    assert code == 1, combined
    assert "missing ledger field: next step" in combined, combined


@pytest.mark.parametrize("bullet", ["*", "+", "1."])
def test_check_treats_other_bullets_as_rows(tmp_path: Path, capsys, bullet: str):
    head = f"{bullet} CP1: owner/repo#1141 [UNVERIFIED]"
    code, combined = _run_ledger_check(
        tmp_path, _ledger_packet(_ledger_row(head=head)), capsys
    )
    assert code == 0, combined
    code, combined = _run_ledger_check(
        tmp_path, _ledger_packet(_ledger_row(head=head, omit=("next step",))), capsys
    )
    assert code == 1, combined
    assert _missing(combined) == {"next step"}, combined


# Round 2: § 3 holds only rows; open PRs match row heads only; LF-only
# splitting; title last; partial <fill>.

OPEN_PR_1141 = {
    "number": 1141,
    "title": "feat(roll card): round-ledger packet rows",
    "headRefName": "roll-cp/cp1",
    "url": "https://github.com/owner/repo/pull/1141",
}
OPEN_PR_2 = {
    "number": 2,
    "title": "other lane",
    "headRefName": "roll-cp/cp2",
    "url": "https://github.com/owner/repo/pull/2",
}
STRAY_ERROR = "is not a row or its indented continuation"


def _run_check_with_prs(tmp_path: Path, packet_text: str, prs, capsys):
    packet = tmp_path / "handoff.txt"
    packet.write_text(packet_text, encoding="utf-8")
    prs_file = tmp_path / "prs.json"
    prs_file.write_text(json.dumps(prs), encoding="utf-8")
    code = packet_writer.main(
        ["--packet", str(packet), "--prs-json", str(prs_file), "--check"]
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# Item 1: a § 3 reference that is not a parsed row neither lists the PR nor
# passes the ledger check.
@pytest.mark.parametrize(
    "section_3",
    [
        "CP1: owner/repo#1141 [UNVERIFIED] next step: r2 fix",
        "| CP1 | owner/repo#1141 | UNVERIFIED |",
        "  - CP1: owner/repo#1141 [UNVERIFIED]",
        "• CP1: owner/repo#1141 [UNVERIFIED]",
        "  owner/repo#1141 [UNVERIFIED]",
    ],
    ids=["A-prose", "B-table", "C-indented-bullet", "D-unicode-bullet", "sol-indented-ref"],
)
def test_check_refuses_pr_named_outside_a_row(tmp_path: Path, capsys, section_3: str):
    code, out, err = _run_check_with_prs(
        tmp_path, _ledger_packet(section_3), [OPEN_PR_1141], capsys
    )
    assert code == 1, out + err
    assert STRAY_ERROR in err, err
    assert "missing from § 3" in out, out


def test_check_refuses_indented_row_after_blank_line(tmp_path: Path, capsys):
    section_3 = _ledger_row() + "\n\n  - CP2: owner/repo#2 [UNVERIFIED]"
    code, out, err = _run_check_with_prs(
        tmp_path, _ledger_packet(section_3), [OPEN_PR_1141, OPEN_PR_2], capsys
    )
    assert code == 1, out + err
    assert f"§ 3 line 11 {STRAY_ERROR}" in err, err
    assert "#2 [row: CP2]" in out, out


def test_open_pr_named_only_in_title_or_value_is_missing(tmp_path: Path, capsys):
    row = _ledger_row(
        title="supersedes owner/repo#2",
        next_step="rebase on https://github.com/owner/repo/pull/2",
    )
    code, out, err = _run_check_with_prs(
        tmp_path, _ledger_packet(row), [OPEN_PR_1141, OPEN_PR_2], capsys
    )
    assert code == 1, out + err
    assert "Found 1 open roll-* PR(s) missing from § 3:" in out, out
    assert "#2 [row: CP2]" in out, out
    assert "error:" not in err, err


# Item 2: only LF ends a § 3 line.
UNICODE_INJECTION = "x - CP2: owner/repo#2 [UNVERIFIED]" + "".join(
    f"   {name}: v" for name in SECTION_3_LEDGER_FIELDS
)


def test_check_does_not_split_rows_on_unicode_separators(tmp_path: Path, capsys):
    row = _ledger_row(title=UNICODE_INJECTION)
    code, out, err = _run_check_with_prs(
        tmp_path, _ledger_packet(row), [OPEN_PR_1141, OPEN_PR_2], capsys
    )
    assert code == 1, out + err
    assert "#2 [row: CP2]" in out, out


@pytest.mark.parametrize(
    "separator",
    ["\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", " ", " "],
    ids=["cr", "vt", "ff", "fs", "gs", "rs", "nel", "ls", "ps"],
)
def test_format_lane_entry_flattens_every_line_separator(separator: str):
    pr = dict(OPEN_PR_1141, title=f"a{separator}b")
    entry = packet_writer.format_lane_entry(pr, row_id="CP1")
    assert entry.endswith("\n  title: a b"), repr(entry)
    assert len(entry.splitlines()) == len(SECTION_3_LEDGER_FIELDS) + 1, repr(entry)


def test_write_then_check_unicode_separator_title(tmp_path: Path, capsys):
    packet = tmp_path / "handoff.txt"
    packet.write_text(
        "# handoff-1.txt\n## § 0 Rules\nSTART: CP1\n\n## § 3 Lanes\n\n## § 4 DONE\n",
        encoding="utf-8",
    )
    prs = tmp_path / "prs.json"
    prs.write_text(
        json.dumps([dict(OPEN_PR_1141, title=UNICODE_INJECTION)]), encoding="utf-8"
    )
    base = ["--packet", str(packet), "--prs-json", str(prs)]
    assert packet_writer.main([*base, "--write"]) == 0
    capsys.readouterr()
    written = packet.read_text(encoding="utf-8")
    assert " " not in written, repr(written)
    rows = packet_writer.iter_section_3_rows(packet_writer.extract_section_3(written))
    assert [row_id for row_id, _text in rows] == ["CP1"], rows
    code = packet_writer.main([*base, "--check"])
    err = capsys.readouterr().err
    assert code == 1, err
    assert "CP2" not in err, err
    assert _missing(err) == set(SEVEN_LEDGER_FIELDS), err


# Item 3: title is the last line of a row.
def test_check_refuses_line_after_title(tmp_path: Path, capsys):
    values = _ledger_values()
    lines = ["- CP1: owner/repo#1141 [UNVERIFIED]", f"  title: {values.pop('title')}"]
    lines += [f"  {name}: {value}" for name, value in values.items()]
    code, combined = _run_ledger_check(tmp_path, _ledger_packet("\n".join(lines)), capsys)
    assert code == 1, combined
    assert "error: CP1 line after title: 'PR and head: owner/repo#1141@deadbeef'" in combined, combined


# Item 6: a value that still holds <fill> anywhere is missing.
def test_check_refuses_partial_fill(tmp_path: Path, capsys):
    row = _ledger_row(round_per_family="claude r2/3, sol <fill>")
    code, combined = _run_ledger_check(tmp_path, _ledger_packet(row), capsys)
    assert code == 1, combined
    assert _missing(combined) == {"round per family"}, combined


# Round 3: open PRs match the parsed head `ref` only.
@pytest.mark.parametrize(
    "head",
    [
        "- CP1: owner/repo#1141 [UNVERIFIED, supersedes owner/repo#2]",
        "- owner/repo#2: owner/repo#1141 [UNVERIFIED]",
        "- CP1: owner/repo roll-cp/cp2 [UNVERIFIED]",
    ],
    ids=["P2-status-bracket", "P3-row-id-slot", "branch-form"],
)
def test_pr_named_outside_head_ref_is_missing(tmp_path: Path, capsys, head: str):
    code, out, err = _run_check_with_prs(
        tmp_path, _ledger_packet(_ledger_row(head=head)), [OPEN_PR_1141, OPEN_PR_2], capsys
    )
    assert code == 1, out + err
    assert "#2 [row: CP2]" in out, out


def test_check_refuses_lone_stray_line_with_every_pr_listed(tmp_path: Path, capsys):
    section_3 = _ledger_row() + "\nCP3 lane still running, no PR yet"
    code, out, err = _run_check_with_prs(
        tmp_path, _ledger_packet(section_3), [OPEN_PR_1141], capsys
    )
    assert "OK: all 1 open roll-* PR(s) present in § 3" in out, out
    assert f"§ 3 line 10 {STRAY_ERROR}" in err, err
    assert code == 1, out + err


# --- the ITEMS line: the ids a continuation launch moves ------------------------


def _items_packet(items_line: str) -> str:
    return _ledger_packet(_ledger_row()).replace("START: CP1\n", f"START: CP1\n{items_line}\n")


@pytest.mark.parametrize(
    "line",
    ["ITEMS: CP1", "ITEMS: CP1 (in review), CP2", "ITEMS: CP1 (waiting, blocked), CP2 (done)",
     "No items line here."],
)
def test_check_accepts_a_well_formed_items_line(tmp_path: Path, capsys, line: str):
    code, combined = _run_ledger_check(tmp_path, _items_packet(line), capsys)
    assert code == 0, combined
    assert "error:" not in combined, combined


@pytest.mark.parametrize(
    ("line", "reason"),
    [("ITEMS: CP1,CP2", "items_line_malformed"),
     ("ITEMS: CP1,", "items_line_empty_slot"),
     ("Items: CP1", "items_line_prefix"),
     ("- ITEMS: CP1", "items_line_bullet"),
     ("  ITEMS: CP1", "items_line_indent"),
     ("ITEMS:", "items_line_empty"),
     ("ITEMS:CP1", "items_line_spacing"),
     ("ITEMS: CP1 (open", "items_line_parens")],
)
def test_check_refuses_an_items_line_near_miss_by_name(tmp_path: Path, capsys, line: str, reason: str):
    # E1: the lint the launcher's continuation parse applies, before the packet is final.
    code, combined = _run_ledger_check(tmp_path, _items_packet(line), capsys)
    assert code == 1, combined
    assert f"error: ITEMS line: {reason}" in combined.splitlines(), combined


def test_the_items_lint_runs_only_under_check(tmp_path: Path, capsys):
    packet = tmp_path / "handoff.txt"
    packet.write_text(_items_packet("ITEMS: CP1,CP2"), encoding="utf-8")
    prs = tmp_path / "prs.json"
    prs.write_text("[]", encoding="utf-8")
    assert packet_writer.main(["--packet", str(packet), "--prs-json", str(prs)]) == 0
    assert "ITEMS line" not in capsys.readouterr().err
