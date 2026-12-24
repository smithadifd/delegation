from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CLI = ROOT / "skills" / "_lib" / "sot_rows.py"
FIXTURE = Path(__file__).parent / "fixtures" / "sectioned_sot.md"


def run_section(*args: str) -> tuple[str, str, int, int]:
    completed = subprocess.run(
        [sys.executable, str(CLI), "section", str(FIXTURE), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    header, body = completed.stdout.split("\n", 1)
    match = re.fullmatch(
        r"# sot_rows section .+ lines=(\d+)-(\d+) bytes=(\d+) of (\d+)",
        header,
    )
    assert match is not None
    return header, body, int(match.group(3)), int(match.group(4))


def assert_section(args: tuple[str, ...], expected: str, absent: tuple[str, ...]) -> None:
    _, body, byte_count, total = run_section(*args)
    assert body == expected
    assert byte_count == len(expected.encode("utf-8"))
    assert byte_count < total == len(FIXTURE.read_bytes())
    for marker in absent:
        assert marker not in body


def test_current_queue_reads_only_queue_dh_bytes():
    text = FIXTURE.read_text()
    expected = text[text.index("## Queue DH") : text.index("## Session #1")]
    assert_section(
        ("--queue", "DH"),
        expected,
        ("DF_QUEUE_ONLY", "DG_QUEUE_ONLY", "ROLL_DF_ONLY", "ROLL_DG_ONLY"),
    )


def test_roll_locator_reads_only_the_requested_queue_stamp():
    text = FIXTURE.read_text()
    expected = text[text.index("### ROLL DH-3") :]
    assert_section(
        ("--roll", "DH"),
        expected,
        ("DF_QUEUE_ONLY", "DG_QUEUE_ONLY", "ROLL_DF_ONLY", "ROLL_DG_ONLY"),
    )


def test_last_session_reads_only_the_newest_session_stamp():
    text = FIXTURE.read_text()
    expected = text[text.index("## Session #3") :]
    assert_section(
        ("--sessions", "--last", "1"),
        expected,
        ("DF_QUEUE_ONLY", "DG_QUEUE_ONLY", "ROLL_DF_ONLY", "ROLL_DG_ONLY"),
    )


def test_exact_heading_reads_only_state_notes():
    text = FIXTURE.read_text()
    expected = text[text.index("## 0. State notes") : text.index("## 2. Needs-design-first")]
    assert_section(
        ("--heading", "## 0. State notes"),
        expected,
        ("DF_QUEUE_ONLY", "DG_QUEUE_ONLY", "DH_QUEUE_ONLY"),
    )



def test_each_named_h2_section_reports_only_its_own_bytes():
    text = FIXTURE.read_text()
    headings = (
        ("## 2. Needs-design-first", "NEEDS_DESIGN_ONLY"),
        ("## 3. Supervised queue", "SUPERVISED_ONLY"),
        ("## 4. Andrew-only", "ANDREW_ONLY"),
        ("## 5. Calendar gates & validations", "CALENDAR_ONLY"),
        ("## 6. Kickoff prompts", "KICKOFF_ONLY"),
    )
    all_markers = tuple(marker for _, marker in headings)
    for heading, marker in headings:
        start = text.index(heading)
        next_heading = re.search(r"(?m)^## ", text[start + len(heading) :])
        assert next_heading is not None
        end = start + len(heading) + next_heading.start()
        assert_section(
            ("--heading", heading),
            text[start:end],
            tuple(other for other in all_markers if other != marker)
            + ("DF_QUEUE_ONLY", "DG_QUEUE_ONLY", "DH_QUEUE_ONLY"),
        )


def test_all_session_pages_each_report_their_exact_span_bytes():
    completed = subprocess.run(
        [sys.executable, str(CLI), "section", str(FIXTURE), "--sessions"],
        check=True,
        capture_output=True,
        text=True,
    )
    header_re = re.compile(
        r"(?m)^# sot_rows section sessions lines=(\d+)-(\d+) bytes=(\d+) of (\d+)\n"
    )
    matches = list(header_re.finditer(completed.stdout))
    assert len(matches) == 3
    fixture_text = FIXTURE.read_text()
    expected = [
        fixture_text[fixture_text.index(f"## Session #{number}") : (
            fixture_text.index(f"## Session #{number + 1}")
            if number < 3
            else len(fixture_text)
        )]
        for number in range(1, 4)
    ]
    for index, (match, section) in enumerate(zip(matches, expected)):
        body_end = matches[index + 1].start() if index + 1 < len(matches) else len(completed.stdout)
        body = completed.stdout[match.end() : body_end]
        assert body == section
        assert int(match.group(3)) == len(section.encode("utf-8"))
        assert int(match.group(3)) < int(match.group(4)) == len(FIXTURE.read_bytes())
        assert "DF_QUEUE_ONLY" not in body
        assert "DG_QUEUE_ONLY" not in body
        assert "DH_QUEUE_ONLY" not in body

def test_grep_prints_only_numbered_width_capped_hits(tmp_path: Path):
    fixture = tmp_path / "grep.md"
    fixture.write_text("miss\nneedle " + "x" * 200 + "\nneedle short\n")
    completed = subprocess.run(
        [sys.executable, str(CLI), "grep", str(fixture), "needle"],
        check=True,
        capture_output=True,
        text=True,
    )
    lines = completed.stdout.splitlines()
    assert lines[0].startswith("2:needle ")
    assert len(lines[0].split(":", 1)[1]) == 160
    assert lines[1] == "3:needle short"
    assert len(lines) == 2
