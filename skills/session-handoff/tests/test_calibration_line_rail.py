"""Calibration-line write-rail check (BX18(m), § #256 (m); § #255 (i)).

Seams under test:

  validate_calibration_line(text)          the row's own declared seam —
                                            one line in, (passed, reasons)
                                            out
  find_calibration_line_hits(diff_text)    diff-scan seam — every ADDED
                                            line that carries a
                                            `**Calibration:**` line
  check_calibration_line_write_rail(diff)  accounting seam (pass/violate)
  _main(argv)                              CLI seam, wired the same way as
                                            `origin_write_rail.py`'s

This row's own OUTCOME requires two fixtures directly:
  (1) a fixture line with prose in the CAL-CHK token slot -> rejected
  (2) the canonical shape -> accepted
Plus adjacent regression fixtures: the MINTED/packet co-requirement, the
AWAITING-RATIFICATION embedded-separator edge case, and the same diff-scan
plumbing (hunk-state tracking, CLI wiring) the sibling rails already cover.
"""

from __future__ import annotations

import io

import calibration_line_rail as clr


CANONICAL_MINTED = (
    "**Calibration:** mode GROWTH (ratified 2026-08-11, STALE 2026-10-06) · "
    "growth-share 38% (BL 12/18 · BM 6/11 · BN 5/12) · "
    "CAL-CHK: CAL-CHK-4 MINTED 2026-08-29 · "
    "packet: https://claude.ai/code/artifact/6de2182e-1b8d-416d-8f53-99351f68432d"
)

CANONICAL_NONE = (
    "**Calibration:** mode GROWTH (ratified 2026-08-11, STALE 2026-10-06) · "
    "growth-share 38% (BL 12/18 · BM 6/11 · BN 5/12) · CAL-CHK: NONE"
)

PROSE_IN_TOKEN_SLOT = (
    "**Calibration:** mode GROWTH (ratified 2026-08-11, STALE 2026-10-06) · "
    "growth-share 38% (BL 12/18 · BM 6/11 · BN 5/12) · "
    "CAL-CHK: Sounds good, we'll ratify at the next sitting"
)


# ---------------------------------------------------------------------------
# (1) prose in the CAL-CHK token slot -> rejected
# ---------------------------------------------------------------------------


def test_1_prose_in_token_slot_is_rejected():
    passed, reasons = clr.validate_calibration_line(PROSE_IN_TOKEN_SLOT)
    assert passed is False
    assert any("nine fixed forms" in r for r in reasons)


# ---------------------------------------------------------------------------
# (2) the canonical shape -> accepted
# ---------------------------------------------------------------------------


def test_2_canonical_minted_shape_is_accepted():
    passed, reasons = clr.validate_calibration_line(CANONICAL_MINTED)
    assert passed is True
    assert reasons == []


def test_2_canonical_none_shape_with_no_packet_clause_is_accepted():
    passed, reasons = clr.validate_calibration_line(CANONICAL_NONE)
    assert passed is True
    assert reasons == []


# ---------------------------------------------------------------------------
# Structural rejections
# ---------------------------------------------------------------------------


def test_missing_calibration_prefix_is_rejected():
    passed, reasons = clr.validate_calibration_line("mode GROWTH · CAL-CHK: NONE")
    assert passed is False
    assert any("does not start with" in r for r in reasons)


def test_malformed_mode_segment_is_rejected():
    line = (
        "**Calibration:** MODE IS GROWTH · "
        "growth-share 38% (BL 12/18) · CAL-CHK: NONE"
    )
    passed, reasons = clr.validate_calibration_line(line)
    assert passed is False
    assert any("mode segment" in r for r in reasons)


def test_growth_share_label_missing_is_rejected():
    line = (
        "**Calibration:** mode GROWTH (ratified 2026-08-11, STALE 2026-10-06) · "
        "56 percent growth, no list · CAL-CHK: NONE"
    )
    passed, reasons = clr.validate_calibration_line(line)
    assert passed is False
    assert any("growth-share" in r for r in reasons)


def test_growth_share_segment_present_but_malformed_is_rejected():
    line = (
        "**Calibration:** mode GROWTH (ratified 2026-08-11, STALE 2026-10-06) · "
        "growth-share not-a-ratio-with-no-parens · CAL-CHK: NONE"
    )
    passed, reasons = clr.validate_calibration_line(line)
    assert passed is False
    assert any("growth-share segment" in r for r in reasons)


def test_unknown_token_shape_is_rejected_even_without_free_prose():
    # Close to a real token but not exactly one of the nine fixed forms
    # (missing the date) — must still fail, not partial-match.
    line = (
        "**Calibration:** mode GROWTH (ratified 2026-08-11, STALE 2026-10-06) · "
        "growth-share 38% (BL 12/18) · CAL-CHK: CAL-CHK-4 MINTED"
    )
    passed, reasons = clr.validate_calibration_line(line)
    assert passed is False
    assert any("nine fixed forms" in r for r in reasons)


# ---------------------------------------------------------------------------
# The MINTED/packet co-requirement
# ---------------------------------------------------------------------------


def test_minted_token_with_no_packet_clause_is_rejected():
    line = (
        "**Calibration:** mode GROWTH (ratified 2026-08-11, STALE 2026-10-06) · "
        "growth-share 38% (BL 12/18) · CAL-CHK: CAL-CHK-4 MINTED 2026-08-29"
    )
    passed, reasons = clr.validate_calibration_line(line)
    assert passed is False
    assert any("carries no 'packet:" in r for r in reasons)


def test_packet_clause_on_a_non_minted_token_is_rejected():
    line = (
        "**Calibration:** mode GROWTH (ratified 2026-08-11, STALE 2026-10-06) · "
        "growth-share 38% (BL 12/18) · CAL-CHK: NONE · "
        "packet: https://claude.ai/code/artifact/abc123"
    )
    passed, reasons = clr.validate_calibration_line(line)
    assert passed is False
    assert any("not a MINTED form" in r for r in reasons)


def test_packet_clause_with_trailing_prose_after_a_valid_url_is_rejected():
    # PR #246 review, finding 6 (codex): a genuine URL followed by trailing
    # content must not pass just because a valid URL token is PRESENT
    # somewhere in the clause — the whole clause must be exactly one bounded
    # URL and nothing else.
    line = (
        "**Calibration:** mode GROWTH (ratified 2026-08-11, STALE 2026-10-06) · "
        "growth-share 38% (BL 12/18) · CAL-CHK: CAL-CHK-4 MINTED 2026-08-29 · "
        "packet: https://claude.ai/code/artifact/abc · unexpected: prose"
    )
    passed, reasons = clr.validate_calibration_line(line)
    assert passed is False
    assert any("no trailing content" in r for r in reasons)


def test_packet_clause_with_a_lookalike_url_is_rejected():
    line = (
        "**Calibration:** mode GROWTH (ratified 2026-08-11, STALE 2026-10-06) · "
        "growth-share 38% (BL 12/18) · CAL-CHK: CAL-CHK-4 MINTED 2026-08-29 · "
        "packet: https://evil.example/?next=https://claude.ai/code/artifact/abc"
    )
    passed, reasons = clr.validate_calibration_line(line)
    assert passed is False
    assert any("no genuine artifact URL" in r for r in reasons)


# ---------------------------------------------------------------------------
# AWAITING-RATIFICATION's embedded ' · CAL-CHK-<n>' separator
# ---------------------------------------------------------------------------


def test_awaiting_ratification_bare_is_accepted():
    line = (
        "**Calibration:** mode GROWTH (ratified 2026-08-11, STALE 2026-10-06) · "
        "growth-share 38% (BL 12/18) · CAL-CHK: AWAITING-RATIFICATION 2026-08-01"
    )
    passed, reasons = clr.validate_calibration_line(line)
    assert passed is True, reasons
    assert reasons == []


def test_awaiting_ratification_with_embedded_cal_chk_id_is_accepted():
    # This token's own grammar embeds a further ' · CAL-CHK-<n>' clause —
    # the parser must not shear it into a spurious fourth "segment."
    line = (
        "**Calibration:** mode GROWTH (ratified 2026-08-11, STALE 2026-10-06) · "
        "growth-share 38% (BL 12/18) · "
        "CAL-CHK: AWAITING-RATIFICATION 2026-08-01 · CAL-CHK-4"
    )
    passed, reasons = clr.validate_calibration_line(line)
    assert passed is True, reasons
    assert reasons == []


# ---------------------------------------------------------------------------
# find_calibration_line_hits / check_calibration_line_write_rail — diff-scan
# ---------------------------------------------------------------------------


def test_diff_with_canonical_added_line_passes():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -900,1 +900,1 @@\n"
        f"+{CANONICAL_MINTED}\n"
    )
    passed, violations = clr.check_calibration_line_write_rail(diff_text)
    assert passed is True
    assert violations == []


def test_diff_with_prose_in_token_slot_fails():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -900,1 +900,1 @@\n"
        f"+{PROSE_IN_TOKEN_SLOT}\n"
    )
    passed, violations = clr.check_calibration_line_write_rail(diff_text)
    assert passed is False
    assert len(violations) >= 1


def test_removed_calibration_line_never_triggers():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -900,1 +900,0 @@\n"
        f"-{PROSE_IN_TOKEN_SLOT}\n"
    )
    passed, violations = clr.check_calibration_line_write_rail(diff_text)
    assert passed is True
    assert violations == []


def test_diff_with_no_calibration_line_passes_trivially():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -1,1 +1,1 @@\n"
        "+some unrelated ledger prose\n"
    )
    passed, violations = clr.check_calibration_line_write_rail(diff_text)
    assert passed is True
    assert violations == []


def test_diff_file_header_plus_plus_plus_is_never_misread_as_an_added_line():
    diff_text = (
        "diff --git a/roadmaps/Calibration-note.md b/roadmaps/Calibration-note.md\n"
        "+++ b/roadmaps/Calibration-note.md\n"
        "@@ -1,1 +1,1 @@\n"
        "+unrelated content, no calibration line here\n"
    )
    passed, violations = clr.check_calibration_line_write_rail(diff_text)
    assert passed is True
    assert violations == []


def test_find_hits_returns_only_added_calibration_lines():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -1,2 +1,2 @@\n"
        f"-{CANONICAL_NONE}\n"
        f"+{CANONICAL_MINTED}\n"
        " unrelated context line\n"
    )
    hits = clr.find_calibration_line_hits(diff_text)
    assert len(hits) == 1
    assert "MINTED" in hits[0].content


# ---------------------------------------------------------------------------
# CLI wiring (mirrors origin_write_rail.py's `_main` seam)
# ---------------------------------------------------------------------------


def test_cli_prints_pass_and_exits_zero_on_canonical_line(tmp_path, capsys):
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -1,1 +1,1 @@\n"
        f"+{CANONICAL_MINTED}\n"
    )
    diff_file = tmp_path / "sot.diff"
    diff_file.write_text(diff_text)
    exit_code = clr._main([str(diff_file)])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("PASS")


def test_cli_prints_fail_and_exits_nonzero_on_prose_token(tmp_path, capsys):
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -1,1 +1,1 @@\n"
        f"+{PROSE_IN_TOKEN_SLOT}\n"
    )
    diff_file = tmp_path / "sot.diff"
    diff_file.write_text(diff_text)
    exit_code = clr._main([str(diff_file)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert out.startswith("FAIL")


def test_cli_reads_stdin_by_default(monkeypatch, capsys):
    diff_text = f"+{CANONICAL_MINTED}\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(diff_text))
    exit_code = clr._main([])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("PASS")
