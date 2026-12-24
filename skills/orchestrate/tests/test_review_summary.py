"""CLI tests for skills/orchestrate/review_summary.py (CF8, CV8).

The Interface is the CLI: tests invoke the script as a subprocess against
fixtures in tests/fixtures/review_summary/ and never monkeypatch internals.

Required paths from the CF8 contract:
  1. two verdict files -> exactly two lines in the prescribed format
  2. a 0-byte file -> exit 2
  3. a non-existent file -> non-zero exit

Required paths from the CV8 contract (both live verdict shapes, never a
silent 0 findings on REQUEST_CHANGES; an unknown shape is loud, never a
silent zero):
  4. codex-exec JSON (REQUEST_CHANGES, 3 findings) -> correct verdict + count
  5. Sonnet plain text VERDICT:/FINDINGS (REQUEST_CHANGES, 2 findings) ->
     correct verdict + count
  6. a shape that is neither -> UNPARSED line, exit 3
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT.parent / "review_summary.py"
REPO = ROOT.parents[2]
FIXTURES = REPO / "tests" / "fixtures" / "review_summary"

SONNET = FIXTURES / "review-cf8-sonnet-r1.txt"
CODEX = FIXTURES / "review-cf8-codex-r1.txt"
EMPTY = FIXTURES / "review-cf8-sonnet-r2.txt"

# CV8: a codex-exec REQUEST_CHANGES review in the shape of a live one, its
# findings made up, and a fixture copied INERT and redacted (absolute home
# paths stripped) from a live Sonnet REQUEST_CHANGES review (review-cu2-sonnet-r3.txt). The
# nested sub-bullet in the Sonnet source was flattened to unmarked
# continuation prose during redaction so the finding count stays
# unambiguous (see the PR body's D1 decision record).
CODEX_JSON = FIXTURES / "review-cv8-codex-r1.json"
SONNET_R3 = FIXTURES / "review-cv8-sonnet-r3.txt"


def _run(*paths: Path | str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *[str(p) for p in paths]],
        capture_output=True,
        text=True,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )


def test_two_verdict_files_print_exactly_two_lines():
    proc = _run(SONNET, CODEX)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert len(lines) == 2
    assert lines[0] == (
        "cf8 · sonnet · r1 · APPROVE_WITH_FINDINGS · 2 findings · "
        "The helper truncates the first FINDINGS bullet at 120 characters "
        "so the orchestrator stays on a diet."
    )
    assert lines[1] == (
        "cf8 · codex · r1 · REQUEST_CHANGES · 1 findings · "
        "[BUG] never cat a verdict file into context; this is the first "
        "bullet the seat should see."
    )
    assert proc.stdout.count("\n") == 2


def test_zero_byte_file_exits_2():
    assert EMPTY.exists()
    assert EMPTY.stat().st_size == 0
    proc = _run(EMPTY)
    assert proc.returncode == 2
    assert "0 bytes" in proc.stderr
    assert proc.stdout == ""


def test_nonexistent_file_exits_nonzero():
    missing = FIXTURES / "review-cf8-ghost-r1.txt"
    assert not missing.exists()
    proc = _run(missing)
    assert proc.returncode != 0
    assert proc.returncode == 2
    assert "No such file or directory" in proc.stderr
    assert proc.stdout == ""

def test_ignores_echoed_template_and_handles_spaced_bullets(tmp_path):
    f = tmp_path / "review-cf8-codex-r3.txt"
    f.write_text(
        "prompt template:\n"
        "FINDINGS:\n"
        "- <bullet for each finding, or none>\n\n"
        "real review:\n"
        "FINDINGS:\n\n"
        "- first real bullet\n\n"
        "- second real bullet\n\n"
        "VERDICT: APPROVE\n"
    )
    proc = _run(f)
    assert proc.returncode == 0
    assert proc.stdout.strip() == (
        "cf8 · codex · r3 · APPROVE · 2 findings · first real bullet"
    )

def test_stops_at_intervening_prose_or_heading(tmp_path):
    f = tmp_path / "review-cf8-codex-r4.txt"
    f.write_text(
        "FINDINGS:\n"
        "- only finding 1\n\n"
        "Discussion:\n"
        "- unrelated list item 1\n"
        "- unrelated list item 2\n\n"
        "## Next Section\n"
        "- another item\n\n"
        "VERDICT: APPROVE\n"
    )
    proc = _run(f)
    assert proc.returncode == 0
    assert proc.stdout.strip() == (
        "cf8 · codex · r4 · APPROVE · 1 findings · only finding 1"
    )


def test_stops_at_markdown_heading_immediately(tmp_path):
    f = tmp_path / "review-cf8-codex-r5.txt"
    f.write_text(
        "FINDINGS:\n"
        "- only finding 1\n\n"
        "## Next Section\n"
        "- another item\n\n"
        "VERDICT: APPROVE\n"
    )
    proc = _run(f)
    assert proc.returncode == 0
    assert proc.stdout.strip() == (
        "cf8 · codex · r5 · APPROVE · 1 findings · only finding 1"
    )


# --- CV8: both live verdict shapes, never a silent "0 findings" ----------


def test_codex_json_shape_never_summarizes_request_changes_as_zero_findings():
    """REQUEST_CHANGES codex-exec JSON must not collapse to UNKNOWN/0."""
    assert CODEX_JSON.exists()
    proc = _run(CODEX_JSON)
    assert proc.returncode == 0, proc.stderr
    # Literal expected line (not recomputed the code's way): known-good
    # values read by hand from the static fixture — verdict
    # "REQUEST_CHANGES", 3 findings, first bullet is finding[0]'s
    # "[severity] issue" text truncated to 120 characters.
    assert proc.stdout.strip() == (
        "cv8 · codex · r1 · REQUEST_CHANGES · 3 findings · "
        "[blocker] Color parsing mistakes any label containing "
        "`e` for `teal`, then stops reading. Made-up probe `print-label --c"
    )


def test_sonnet_plaintext_shape_summarizes_request_changes_correctly():
    """The Sonnet VERDICT:/FINDINGS shape stays correct on a real capture."""
    assert SONNET_R3.exists()
    proc = _run(SONNET_R3)
    assert proc.returncode == 0, proc.stderr
    # Literal expected line: 2 real findings (the redacted continuation
    # line under finding 1 carries no bullet marker, so it is prose, not
    # a third finding — see D1 in the PR body).
    assert proc.stdout.strip() == (
        "cv8 · sonnet · r3 · REQUEST_CHANGES · 2 findings · "
        "[contractual-accuracy, high] agents/builder.md:27 — the "
        "CU-HARNESS line (\"builders run as confined bare Codex builders i"
    )


def test_unrecognized_shape_prints_unparsed_and_exits_nonzero(tmp_path):
    """Neither codex JSON nor a VERDICT: line -> loud UNPARSED, never 0."""
    f = tmp_path / "review-cv8-mystery-r1.txt"
    f.write_text(
        "Some build log noise with no VERDICT line and no JSON braces.\n"
        "Nothing here resembles either recognized shape.\n"
    )
    proc = _run(f)
    assert proc.returncode == 3
    assert proc.stdout.strip() == (
        "cv8 · mystery · r1 · UNPARSED · "
        "unrecognized verdict shape (neither JSON review object nor VERDICT: text)"
    )
    assert "0 findings" not in proc.stdout
    assert "WARNING" in proc.stderr
    assert str(f) in proc.stderr


def test_json_with_unrecognized_verdict_value_is_unparsed_not_plaintext_fallback(tmp_path):
    """F1: a JSON object is codex-shaped, full stop — no plain-text fallback.

    A "summary" field containing the substring "VERDICT: REQUEST_CHANGES"
    must NOT be picked up by the plain-text scanner once the input has
    already parsed as a JSON object with a "verdict" key; the "verdict"
    value itself ("SOMETHING_WEIRD") does not normalize to a known token,
    so the whole file must report UNPARSED + exit 3, never a plain-text
    fallback that reports a real-looking verdict with 0 findings.
    """
    f = tmp_path / "review-cv8-codex-r9.json"
    f.write_text(json.dumps({
        "verdict": "SOMETHING_WEIRD",
        "summary": "VERDICT: REQUEST_CHANGES — this text must be ignored",
        "findings": [],
    }))
    proc = _run(f)
    assert proc.returncode == 3
    line = proc.stdout.strip()
    assert line == (
        "cv8 · codex · r9 · UNPARSED · unrecognized verdict shape (JSON "
        "object with no recognizable \"verdict\" value)"
    )
    assert "· 0 findings ·" not in line
    assert "REQUEST_CHANGES" not in line
    assert "WARNING" in proc.stderr


def test_json_object_missing_verdict_key_is_unparsed_not_plaintext_fallback(tmp_path):
    """r2 residual of F1: a dict with NO "verdict" key at all must still
    commit to the codex-JSON adapter, not fall through to the plain-text
    scanner on a "summary" field that happens to contain "VERDICT: ..."."""
    f = tmp_path / "review-cv8-codex-r11.json"
    f.write_text(json.dumps({
        "summary": "VERDICT: REQUEST_CHANGES — this text must be ignored",
        "findings": [{"severity": "major", "issue": "some issue"}],
    }))
    proc = _run(f)
    assert proc.returncode == 3
    line = proc.stdout.strip()
    assert line == (
        "cv8 · codex · r11 · UNPARSED · unrecognized verdict shape (JSON "
        "object with no recognizable \"verdict\" value)"
    )
    assert "· 0 findings ·" not in line
    assert "REQUEST_CHANGES" not in line
    assert "WARNING" in proc.stderr


def test_json_array_is_unparsed_not_plaintext_fallback(tmp_path):
    """r4 residual of F1: a top-level JSON ARRAY must also stay terminal —
    never fall through to the plain-text scanner on a "summary" field
    inside one of its elements that happens to contain "VERDICT: ..."."""
    f = tmp_path / "review-cv8-codex-r13.json"
    f.write_text(json.dumps([
        {"summary": "VERDICT: REQUEST_CHANGES — this text must be ignored"},
    ]))
    proc = _run(f)
    assert proc.returncode == 3
    line = proc.stdout.strip()
    assert line == (
        "cv8 · codex · r13 · UNPARSED · unrecognized verdict shape (JSON, "
        "but not a top-level object — a JSON review object is required)"
    )
    assert "· 0 findings ·" not in line
    assert "REQUEST_CHANGES" not in line
    assert "WARNING" in proc.stderr


def test_codex_json_multiline_finding_text_collapses_to_one_line(tmp_path):
    """F2: an embedded newline in a finding field must not break the
    one-line-per-file output contract."""
    f = tmp_path / "review-cv8-codex-r10.json"
    f.write_text(json.dumps({
        "verdict": "REQUEST_CHANGES",
        "findings": [
            {
                "severity": "major",
                "issue": "first line of the issue\nsecond line of the issue\n  third, indented",
            }
        ],
    }))
    proc = _run(f)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert len(lines) == 1
    assert lines[0] == (
        "cv8 · codex · r10 · REQUEST_CHANGES · 1 findings · "
        "[major] first line of the issue second line of the issue third, indented"
    )


def test_codex_json_whitespace_only_key_falls_through_and_severity_collapses(tmp_path):
    """r3 polish: a whitespace-only "claim" must not shadow a real later
    key ("issue"), and a multi-line/padded "severity" must collapse too —
    both before the bracket-tag is built, so the output stays one line."""
    f = tmp_path / "review-cv8-codex-r12.json"
    f.write_text(json.dumps({
        "verdict": "REQUEST_CHANGES",
        "findings": [
            {
                "severity": "  major\n",
                "claim": "   ",
                "issue": "some real issue text",
            }
        ],
    }))
    proc = _run(f)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert len(lines) == 1
    assert lines[0] == (
        "cv8 · codex · r12 · REQUEST_CHANGES · 1 findings · "
        "[major] some real issue text"
    )


# --- heading shapes reviewers actually emit ------------------------------
#
# Same three findings, byte for byte, under three heading decorations. A
# `**Findings**` line used to report 0 findings against a report holding
# six, which reads on the summary line exactly like a clean review.

SHAPES_BOLD = FIXTURES / "review-shapes-bold-r1.txt"
SHAPES_CAPS = FIXTURES / "review-shapes-caps-r1.txt"
SHAPES_TITLE = FIXTURES / "review-shapes-title-r1.txt"
NESTED = FIXTURES / "review-nested-subbullets-r1.txt"
CONTRADICTION = FIXTURES / "review-contradiction-bare-r1.txt"
CLEAN_APPROVE = FIXTURES / "review-clean-approve-r1.txt"

_SHAPE_BULLET = "MINOR - the first finding, which a reader must be able to count."


def test_bold_findings_heading_is_counted():
    """A bold `**Findings**` line is a findings heading, not prose."""
    proc = _run(SHAPES_BOLD)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        f"shapes · bold · r1 · APPROVE_WITH_FINDINGS · 3 findings · "
        f"{_SHAPE_BULLET}"
    )


def test_allcaps_findings_heading_is_counted():
    proc = _run(SHAPES_CAPS)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        f"shapes · caps · r1 · APPROVE_WITH_FINDINGS · 3 findings · "
        f"{_SHAPE_BULLET}"
    )


def test_titlecase_findings_heading_is_counted():
    proc = _run(SHAPES_TITLE)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        f"shapes · title · r1 · APPROVE_WITH_FINDINGS · 3 findings · "
        f"{_SHAPE_BULLET}"
    )


def test_all_three_heading_shapes_agree_on_the_count():
    """The count must depend on the findings, never on the decoration."""
    proc = _run(SHAPES_BOLD, SHAPES_CAPS, SHAPES_TITLE)
    assert proc.returncode == 0, proc.stderr
    counts = [line.split(" · ")[4] for line in proc.stdout.splitlines()]
    assert counts == ["3 findings", "3 findings", "3 findings"]


def test_emphasized_list_marker_is_not_mistaken_for_a_heading(tmp_path):
    """`* Notes` is a bullet; only `*Notes*` is emphasized text.

    The decoration stripper must not eat a list marker, or a findings
    bullet whose text happens to be a section word would truncate the
    block and undercount.
    """
    f = tmp_path / "review-shapes-star-r1.txt"
    f.write_text(
        "VERDICT: APPROVE_WITH_FINDINGS\n\n"
        "**Findings**\n\n"
        "* Notes\n"
        "* a second finding follows the first\n\n"
        "ANALYSIS:\n"
        "not a finding\n"
    )
    proc = _run(f)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        "shapes · star · r1 · APPROVE_WITH_FINDINGS · 2 findings · Notes"
    )


# --- the count must not run high either ----------------------------------


def test_nested_sub_bullets_count_findings_not_bullets():
    """Indented sub-points belong to their finding, not beside it.

    The fixture holds four findings across seven bullet lines; counting
    the bullet lines reported six-for-four on a live report.
    """
    proc = _run(NESTED)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        "nested · subbullets · r1 · REQUEST_CHANGES · 4 findings · "
        "MAJOR - first finding, with its evidence broken out below it."
    )


def test_deeply_nested_bullets_still_count_only_the_top_level(tmp_path):
    """Three levels deep is still one finding."""
    f = tmp_path / "review-nested-deep-r1.txt"
    f.write_text(
        "VERDICT: REQUEST_CHANGES\n\n"
        "## Findings\n\n"
        "- the only finding\n"
        "  - its evidence\n"
        "    - a detail of the evidence\n"
        "\t- a tab-indented sub-point\n"
    )
    proc = _run(f)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        "nested · deep · r1 · REQUEST_CHANGES · 1 findings · the only finding"
    )


def test_tab_indented_and_four_space_indented_bullets_are_siblings(tmp_path):
    """A tab-indented bullet and a four-space-indented bullet are siblings.

    `_indent_width()` expands tabs to 4 columns before comparing indents, so
    a tab-indented first bullet and a four-space-indented second bullet land
    on the same column and count as two siblings, not one finding with the
    second folded in as a sub-point. Without the expansion the tab-indented
    bullet measures narrower than the four-space one, so the second bullet
    would be folded in as a sub-point and undercounted.
    """
    f = tmp_path / "review-mixedindent-tabspace-r1.txt"
    f.write_text(
        "VERDICT: REQUEST_CHANGES\n\n"
        "FINDINGS:\n"
        "\t- MAJOR the first finding, tab-indented\n"
        "    - MAJOR the sibling finding, four-space indented\n"
    )
    proc = _run(f)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        "mixedindent · tabspace · r1 · REQUEST_CHANGES · 2 findings · "
        "MAJOR the first finding, tab-indented"
    )


def test_tab_indented_and_eight_space_indented_bullets_are_not_siblings(tmp_path):
    """A tab-indented bullet and an eight-space-indented bullet are not siblings.

    `_indent_width()` expands tabs to 4 columns, landing the tab-indented
    first bullet narrower than the eight-space-indented second bullet, so
    the second folds in as a sub-point and the block counts as one finding.
    Expanding tabs to 8 instead would land both bullets on the same column
    and miscount two siblings as one finding — the expansion width, 4, is
    load-bearing and is pinned here against 8.
    """
    f = tmp_path / "review-mixedindent-tabeight-r1.txt"
    f.write_text(
        "VERDICT: REQUEST_CHANGES\n\n"
        "FINDINGS:\n"
        "\t- MAJOR the first finding, tab-indented\n"
        "        - MAJOR the sub-point, eight-space indented\n"
    )
    proc = _run(f)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        "mixedindent · tabeight · r1 · REQUEST_CHANGES · 1 findings · "
        "MAJOR the first finding, tab-indented"
    )


# --- the self-contradiction rail -----------------------------------------


def test_findings_asserting_verdict_with_no_findings_block_is_loud():
    """APPROVE_WITH_FINDINGS + zero parsed findings must never read clean.

    This is the path that survives the NEXT unlisted heading shape: an
    enumeration of known shapes cannot, by construction.
    """
    proc = _run(CONTRADICTION)
    assert proc.returncode == 4
    line = proc.stdout.strip()
    assert line == (
        "contradiction · bare · r1 · APPROVE_WITH_FINDINGS · "
        "FINDINGS-UNCOUNTED · verdict asserts findings, none parsed — "
        "read the file, this is not a clean review"
    )
    assert "0 findings" not in line
    assert "WARNING" in proc.stderr


def test_request_changes_with_no_findings_block_is_loud(tmp_path):
    """REQUEST_CHANGES asserts findings too."""
    f = tmp_path / "review-contradiction-changes-r1.txt"
    f.write_text(
        "VERDICT: REQUEST_CHANGES\n\n"
        "Prose under no heading this parser knows.\n"
    )
    proc = _run(f)
    assert proc.returncode == 4
    assert "FINDINGS-UNCOUNTED" in proc.stdout
    assert "NOT-COUNTED" not in proc.stdout
    assert "0 findings" not in proc.stdout


def test_codex_json_asserting_verdict_with_empty_findings_is_loud(tmp_path):
    """The rail is shape-independent: an empty JSON findings list too."""
    f = tmp_path / "review-contradiction-codex-r1.json"
    f.write_text(json.dumps({
        "verdict": "APPROVE_WITH_FINDINGS",
        "findings": [],
    }))
    proc = _run(f)
    assert proc.returncode == 4
    assert "FINDINGS-UNCOUNTED" in proc.stdout
    assert "0 findings" not in proc.stdout


def test_clean_approve_with_zero_findings_stays_quiet():
    """An explicit Findings section makes a zero-finding APPROVE count."""
    proc = _run(CLEAN_APPROVE)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        "clean · approve · r1 · APPROVE · 0 findings · none"
    )
    assert "FINDINGS-UNCOUNTED" not in proc.stdout
    assert "NOT-COUNTED" not in proc.stdout
    assert "WARNING" not in proc.stderr


def test_bare_approve_without_findings_or_evidence_is_not_counted(tmp_path):
    report = tmp_path / "review-blind-model-r1.txt"
    report.write_text("VERDICT: APPROVE\n")
    proc = _run(report)
    assert proc.returncode == 5
    assert proc.stdout.strip() == (
        f"NOT-COUNTED: {report} · blind APPROVE has no populated Findings "
        "section and no evidence line; evidence must be non-placeholder "
        "`Evidence: ...` or content below an Evidence heading"
    )
    assert "WARNING" in proc.stderr


def test_approve_with_none_findings_and_evidence_is_counted(tmp_path):
    report = tmp_path / "review-evidenced-model-r1.txt"
    report.write_text(
        "VERDICT: APPROVE\n\n"
        "## Findings\n"
        "- none\n\n"
        "Evidence: `python3 -m pytest skills/orchestrate/tests/"
        "test_review_summary.py -q`\n"
    )
    proc = _run(report)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        "evidenced · model · r1 · APPROVE · 0 findings · none"
    )
    assert "NOT-COUNTED" not in proc.stdout


@pytest.mark.parametrize("marker", ["none", "- none", "* None.", "- `none`", "<none>"])
def test_approve_with_none_findings_and_no_evidence_is_not_counted(tmp_path, marker):
    report = tmp_path / "review-none-blind-model-r1.txt"
    report.write_text(f"VERDICT: APPROVE\n\n## Findings\n{marker}\n")
    proc = _run(report)
    assert proc.returncode == 5, proc.stdout
    assert proc.stdout.startswith(f"NOT-COUNTED: {report} · blind APPROVE")
    assert "no populated Findings section and no evidence line" in proc.stdout


def test_approve_with_none_findings_and_placeholder_evidence_is_not_counted(tmp_path):
    report = tmp_path / "review-none-placeholder-model-r1.txt"
    report.write_text("VERDICT: APPROVE\n\n## Findings\n- none\n\nEvidence: n/a\n")
    proc = _run(report)
    assert proc.returncode == 5, proc.stdout
    assert proc.stdout.startswith("NOT-COUNTED:")


def test_approve_with_populated_findings_and_no_evidence_is_counted(tmp_path):
    report = tmp_path / "review-populated-model-r1.txt"
    report.write_text("VERDICT: APPROVE\n\n## Findings\n- NIT: a note\n")
    proc = _run(report)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        "populated · model · r1 · APPROVE · 1 findings · NIT: a note"
    )


def test_approve_with_evidence_heading_and_none_findings_is_counted(tmp_path):
    report = tmp_path / "review-evheading-model-r1.txt"
    report.write_text(
        "VERDICT: APPROVE\n\n## Findings\nnone\n\n## Evidence\n"
        "- pytest -q -> 3 passed\n"
    )
    proc = _run(report)
    assert proc.returncode == 0, proc.stderr
    assert "NOT-COUNTED" not in proc.stdout


def test_approve_with_evidence_line_but_no_findings_heading_is_counted(tmp_path):
    report = tmp_path / "review-evidence-only-model-r1.txt"
    report.write_text(
        "VERDICT: APPROVE\n\n"
        "Evidence: `python3 -m pytest skills/orchestrate/tests/"
        "test_review_summary.py -q`\n"
    )
    proc = _run(report)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        "evidence-only · model · r1 · APPROVE · 0 findings · none"
    )
    assert "NOT-COUNTED" not in proc.stdout


def test_unparsed_outranks_uncounted_in_the_exit_code(tmp_path):
    """Both failures at once still exits 3 — the older, wider signal."""
    mystery = tmp_path / "review-mix-mystery-r1.txt"
    mystery.write_text("no verdict line, no JSON braces, nothing\n")
    proc = _run(CONTRADICTION, mystery)
    assert proc.returncode == 3
    lines = proc.stdout.splitlines()
    assert len(lines) == 2
    assert "FINDINGS-UNCOUNTED" in lines[0]
    assert "UNPARSED" in lines[1]


def test_findings_uncounted_outranks_not_counted_in_the_exit_code(tmp_path):
    """Exit 4 wins when separate inputs also trigger exit 5."""
    blind = tmp_path / "review-mix-blind-r1.txt"
    blind.write_text("VERDICT: APPROVE\n")
    proc = _run(CONTRADICTION, blind)
    assert proc.returncode == 4, proc.stdout
    lines = proc.stdout.splitlines()
    assert len(lines) == 2
    assert "FINDINGS-UNCOUNTED" in lines[0]
    assert lines[1].startswith("NOT-COUNTED:")


@pytest.mark.parametrize("placeholder", ["none", "N/A", "na", "TBD", "-"])
def test_evidence_placeholder_does_not_support_approve(tmp_path, placeholder):
    report = tmp_path / "review-placeholder-model-r1.txt"
    report.write_text(f"VERDICT: APPROVE\n\nEvidence:  {placeholder}  \n")
    proc = _run(report)
    assert proc.returncode == 5
    assert proc.stdout.startswith("NOT-COUNTED:")


def test_empty_findings_heading_does_not_support_approve(tmp_path):
    report = tmp_path / "review-empty-findings-model-r1.txt"
    report.write_text(
        "VERDICT: APPROVE\n\n"
        "## Findings\n\n"
        "## Summary\n"
        "No issues were identified.\n"
    )
    proc = _run(report)
    assert proc.returncode == 5
    assert proc.stdout.startswith("NOT-COUNTED:")


# DE20 r2: real reports, reproducible directly through the CLI.

DE20_FIXTURES = ROOT / "fixtures" / "review_summary"

@pytest.mark.parametrize("name,count,first", [
    ("category", 3, "MAJOR A"),
    ("truncation", 3, "A"),
    ("paragraph", 2, "A"),
])
def test_de20_silent_miscounts(name, count, first):
    proc = _run(DE20_FIXTURES / f"review-de20-{name}-r1.txt")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().endswith(f" · {count} findings · {first}")


def test_fenced_findings_heading_does_not_support_approve():
    proc = _run(DE20_FIXTURES / "review-de20-fenced-r1.txt")
    assert proc.returncode == 5
    assert proc.stdout.startswith("NOT-COUNTED:")
    assert "no populated Findings section and no evidence line" in proc.stdout


def test_de20_nested_fence_does_not_mask_next_finding():
    proc = _run(DE20_FIXTURES / "review-de20-nestedfence-r3.txt")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        "de20 · nestedfence · r3 · REQUEST_CHANGES · 2 findings · MAJOR A"
    )


def test_de20_unclosed_nested_fence_is_uncounted():
    proc = _run(DE20_FIXTURES / "review-de20-unclosednestedfence-r4.txt")
    assert proc.returncode == 4, proc.stdout
    assert " · FINDINGS-UNCOUNTED · " in proc.stdout
    assert " findings · " not in proc.stdout
    assert "unclosed code fence" in proc.stdout
    assert "WARNING" in proc.stderr


@pytest.mark.parametrize("verdict", ["APPROVE", "REQUEST_CHANGES"])
@pytest.mark.parametrize("opener,closer", [
    ("```", ""), ("  - ~~~", "```"), ("  - ````", "```"),
    ("  - ```", "  - ```"), ("  - ```", "```text"),
])
def test_de20_unclosed_fence_never_certifies_a_count(tmp_path, verdict, opener, closer):
    report = tmp_path / "review-unclosed-model-r4.txt"
    report.write_text(
        f"VERDICT: {verdict}\nFindings\n- A\n{opener}\nevidence\n{closer}\n- B\n"
    )
    proc = _run(report)
    assert proc.returncode == 4, proc.stdout
    assert " · FINDINGS-UNCOUNTED · " in proc.stdout
    assert " findings · " not in proc.stdout


def test_de20_unparsed_outranks_unclosed_fence(tmp_path):
    mystery = tmp_path / "review-unparsed-model-r4.txt"
    mystery.write_text("No verdict\n```\n")
    proc = _run(DE20_FIXTURES / "review-de20-unclosednestedfence-r4.txt", mystery)
    assert proc.returncode == 3
    assert "FINDINGS-UNCOUNTED" in proc.stdout
    assert "UNPARSED" in proc.stdout


@pytest.mark.parametrize("prefix", [
    "  - ", "        * ", "\t+ ", "    12. ", "      2) ", "  - 1. + ",
])
@pytest.mark.parametrize("fence", ["```", "~~~"])
def test_de20_nested_fence_masks_headings_at_any_depth(tmp_path, prefix, fence):
    report = tmp_path / "review-nested-model-r1.txt"
    report.write_text(
        "VERDICT: REQUEST_CHANGES\nFindings\n- MAJOR A\n\n"
        f"{prefix}{fence}text\n    Findings\n    - fake\n    {fence}\n\n"
        "- MAJOR B\n"
    )
    proc = _run(report)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().endswith(" · 2 findings · MAJOR A")


@pytest.mark.parametrize("body,count,first", [
    ("  - A\n  - B\n  - C\n", 3, "A"),
    ("\t- A\n    - B\n\t- C\n", 3, "A"),
    ("1. A\n2) B\n3. C\n", 3, "A"),
    ("- A\n\n- B\n\n- C\n", 3, "A"),
    ("- A\n  ```python\n  # Findings\n  - fake\n  ```\n- B\n- C\n", 3, "A"),
    ("- A\n\n  Evidence:\n  - detail\n- B\n", 2, "A"),
    ("- Correctness:\n  - MAJOR A\n    - evidence\n  - MAJOR B\n"
     "- Security:\n  - MAJOR C\n", 3, "MAJOR A"),
    ("- A\n- Correctness:\n  - MAJOR B\n  - MAJOR C\n", 3, "A"),
    ("- A has evidence:\n  - detail\n- B\n", 2, "A has evidence:"),
    ("- **Correctness:**\n  - MAJOR A\n  - MAJOR B\n- C\n", 3, "MAJOR A"),
])
def test_de20_directed_lists(tmp_path, body, count, first):
    report = tmp_path / "review-directed-model-r1.txt"
    report.write_text("VERDICT: REQUEST_CHANGES\nFindings\n" + body)
    proc = _run(report)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().endswith(f" · {count} findings · {first}")


@pytest.mark.parametrize("heading,code", [
    ("Findings", 0), ("FINDINGS:", 0), ("## Findings", 0),
    ("**Findings**", 0), ("__Findings__", 0), ("Findings (3)", 0),
    ("Findings —", 4), ("Findings -", 4), ("| Findings |", 4),
    ("1. Findings", 4),
])
def test_de20_directed_headings(tmp_path, heading, code):
    report = tmp_path / "review-headings-model-r1.txt"
    report.write_text(f"VERDICT: REQUEST_CHANGES\n{heading}\n- A\n- B\n- C\n")
    proc = _run(report)
    assert proc.returncode == code, proc.stderr
    assert ("3 findings" if code == 0 else "FINDINGS-UNCOUNTED") in proc.stdout


@pytest.mark.parametrize("fence", ["````markdown", "~~~~markdown"])
def test_de20_fenced_headings_do_not_replace_real_findings(tmp_path, fence):
    report = tmp_path / "review-fences-model-r1.txt"
    report.write_text(
        "VERDICT: REQUEST_CHANGES\nFindings\n- A\n"
        f"  {fence}\nFindings\n- fake\n```\n- still fake\n"
        + (fence[:4] + "\n")
        + "- B\n"
    )
    proc = _run(report)
    assert proc.returncode == 0, proc.stderr
    assert "2 findings" in proc.stdout

def test_approve_with_decorated_placeholder_evidence_line_is_not_counted(tmp_path):
    """`Evidence: n/a` (decorated e.g. `n/a`) placeholder must end findings and not count as evidence (the if inline branch)."""
    report = tmp_path / "review-decor-placeholder-r1.txt"
    report.write_text(
        "VERDICT: APPROVE\n\n## Findings\n- none\n\nEvidence: `n/a`\n"
    )
    proc = _run(report)
    assert proc.returncode == 5, proc.stdout
    assert proc.stdout.startswith("NOT-COUNTED:")
    assert "no populated Findings section and no evidence line" in proc.stdout


def test_bare_decorated_none_under_evidence_heading_is_not_counted(tmp_path):
    """Bare `none` (e.g. - `none` or * None.) under ## Evidence heading must not read as evidence."""
    report = tmp_path / "review-none-under-ev-r1.txt"
    report.write_text(
        "VERDICT: APPROVE\n\n## Findings\nnone\n\n## Evidence\n- `none`\n"
    )
    proc = _run(report)
    assert proc.returncode == 5, proc.stdout
    assert proc.stdout.startswith("NOT-COUNTED:")
    assert "no populated Findings section and no evidence line" in proc.stdout
