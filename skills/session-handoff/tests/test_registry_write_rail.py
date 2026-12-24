"""Registry-row write-rail check — the third mechanized close-time rail
(BO10, 2026-08-29; BN9 re-entry, ELECTED "(A) Confirm as MECHANICAL now"
2026-08-28).

Seams under test:

  find_wave_current_row_hits(diff_text)   diff-scan seam — every `+`/`-`
                                           line that opens the Active-waves
                                           registry's `wave-current` row
  check_registry_write_rail(...)          accounting seam (pass/violate)
  _main(argv)                             CLI seam, wired the same way as
                                           `origin_write_rail.py`'s

The two fixtures this row's own OUTCOME requires:

  (a) a primary close's SoT diff OMITS the added `wave-current` row -> STOPs
  (b) a primary close's SoT diff INCLUDES it, stamped with today's date and
      this session's number -> passes

Plus adjacent-behavior fixtures: a stale/wrong date, a wrong session number,
a malformed stamp cell, more than one added hit (ambiguous double-stamp —
D1), and the side-SoT exemption (rule 7b: a side close reports a registry
delta and writes nothing, so this rail never fires on one).
"""

from __future__ import annotations

import io

import registry_write_rail as rwr


def _registry_table_diff(last_stamp_cell: str, *, sign: str = "+", stem: str = "wave-current") -> str:
    """A minimal realistic `git diff` fragment over the `## 0` Active-waves
    registry table — the same shape `git diff HEAD -- <sot-file>` produces
    against a real primary-close edit (see `roadmaps/wave-current.md` §0's
    `### Active waves` table)."""
    return (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -40,7 +40,7 @@\n"
        " | stem | status (primary/side/merging/closed) | opened | last stamp | merge target |\n"
        " |---|---|---|---|---|\n"
        f"-| {stem} | **primary** | 2026-07-11 | 2026-08-28 (#220) | — (this file IS the merge target) |\n"
        f"{sign}| {stem} | **primary** | 2026-07-11 | {last_stamp_cell} | — (this file IS the merge target) |\n"
        " | homelab-infra | closed | 2026-08-08 | 2026-08-08 | `homelab-infra/ROADMAP.md` |\n"
    )


# ---------------------------------------------------------------------------
# (a) omitted -> STOPs
# ---------------------------------------------------------------------------


def test_a_primary_close_with_no_added_registry_row_stops():
    # A diff that touches the SoT but never re-stamps the wave-current row
    # at all (the row is absent from the diff, unchanged).
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -900,3 +900,4 @@\n"
        " some unrelated ledger prose\n"
        "+a new ledger line this close added\n"
    )
    passed, violations = rwr.check_registry_write_rail(
        diff_text, is_primary_close=True, today="2026-08-29", session_number=221
    )
    assert passed is False
    assert len(violations) == 1
    assert "no added" in violations[0]


def test_a_primary_close_diff_that_only_removes_the_row_still_stops():
    # The old row is removed but never replaced — a truncated/partial write.
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -40,3 +40,2 @@\n"
        "-| wave-current | **primary** | 2026-07-11 | 2026-08-28 (#220) | — (x) |\n"
        " | homelab-infra | closed | 2026-08-08 | 2026-08-08 | `homelab-infra/ROADMAP.md` |\n"
    )
    passed, violations = rwr.check_registry_write_rail(
        diff_text, is_primary_close=True, today="2026-08-29", session_number=221
    )
    assert passed is False
    assert "no added" in violations[0]


# ---------------------------------------------------------------------------
# (b) included, correctly stamped -> passes
# ---------------------------------------------------------------------------


def test_b_primary_close_with_the_row_stamped_today_and_session_passes():
    diff_text = _registry_table_diff("2026-08-29 (#221)")
    passed, violations = rwr.check_registry_write_rail(
        diff_text, is_primary_close=True, today="2026-08-29", session_number=221
    )
    assert passed is True
    assert violations == []


def test_b_session_number_may_be_passed_as_a_string():
    diff_text = _registry_table_diff("2026-08-29 (#221)")
    passed, violations = rwr.check_registry_write_rail(
        diff_text, is_primary_close=True, today="2026-08-29", session_number="221"
    )
    assert passed is True
    assert violations == []


# ---------------------------------------------------------------------------
# Adjacent behavior: wrong date, wrong session, malformed cell
# ---------------------------------------------------------------------------


def test_stale_date_on_the_added_row_stops():
    # A carried-forward stamp from a prior close, never advanced — the #189
    # class this row's ORIGIN cites (a close claims a write it didn't do).
    diff_text = _registry_table_diff("2026-08-28 (#221)")
    passed, violations = rwr.check_registry_write_rail(
        diff_text, is_primary_close=True, today="2026-08-29", session_number=221
    )
    assert passed is False
    assert "2026-08-28" in violations[0]


def test_wrong_session_number_on_the_added_row_stops():
    diff_text = _registry_table_diff("2026-08-29 (#999)")
    passed, violations = rwr.check_registry_write_rail(
        diff_text, is_primary_close=True, today="2026-08-29", session_number=221
    )
    assert passed is False
    assert "999" in violations[0]


def test_malformed_stamp_cell_stops():
    diff_text = _registry_table_diff("today, whenever this lands")
    passed, violations = rwr.check_registry_write_rail(
        diff_text, is_primary_close=True, today="2026-08-29", session_number=221
    )
    assert passed is False
    assert "does not match" in violations[0]


# ---------------------------------------------------------------------------
# D1: more than one added `wave-current` row hit is ambiguous -> stops
# ---------------------------------------------------------------------------


def test_two_added_wave_current_rows_in_one_diff_stops_as_ambiguous():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -40,3 +40,3 @@\n"
        "+| wave-current | **primary** | 2026-07-11 | 2026-08-29 (#221) | — (x) |\n"
        "@@ -900,3 +900,3 @@\n"
        "+| wave-current | **primary** | 2026-07-11 | 2026-08-29 (#221) | — (x) |\n"
    )
    passed, violations = rwr.check_registry_write_rail(
        diff_text, is_primary_close=True, today="2026-08-29", session_number=221
    )
    assert passed is False
    assert "2" in violations[0]


# ---------------------------------------------------------------------------
# Row-id specificity: another stem's row must never satisfy the primary's
# ---------------------------------------------------------------------------


def test_a_different_stems_added_row_does_not_satisfy_the_primary_row_requirement():
    diff_text = _registry_table_diff("2026-08-29 (#221)", stem="some-side-episode")
    passed, violations = rwr.check_registry_write_rail(
        diff_text, is_primary_close=True, today="2026-08-29", session_number=221
    )
    assert passed is False
    assert "no added" in violations[0]


# ---------------------------------------------------------------------------
# Side-SoT exemption (rule 7b) — this rail never fires on a side close
# ---------------------------------------------------------------------------


def test_side_close_is_exempt_even_with_no_registry_row_in_the_diff():
    diff_text = (
        "diff --git a/some-project/ROADMAP.md b/some-project/ROADMAP.md\n"
        "@@ -1,2 +1,2 @@\n"
        "+some project-local line, no registry table involved at all\n"
    )
    passed, violations = rwr.check_registry_write_rail(
        diff_text, is_primary_close=False, today="2026-08-29", session_number=221
    )
    assert passed is True
    assert violations == []


def test_side_close_is_exempt_even_if_a_wave_current_row_accidentally_appears():
    # Exempt means exempt — this rail does not police a side close's diff at
    # all; a different rail (rule 7b's own prose rule) owns that surface.
    diff_text = _registry_table_diff("wrong shape entirely")
    passed, violations = rwr.check_registry_write_rail(
        diff_text, is_primary_close=False, today="2026-08-29", session_number=221
    )
    assert passed is True
    assert violations == []


# ---------------------------------------------------------------------------
# find_wave_current_row_hits — the diff-scan seam directly
# ---------------------------------------------------------------------------


def test_find_hits_returns_both_signs_with_parsed_cells():
    diff_text = _registry_table_diff("2026-08-29 (#221)")
    hits = rwr.find_wave_current_row_hits(diff_text)
    signs = {h.sign for h in hits}
    assert signs == {"+", "-"}
    added = next(h for h in hits if h.sign == "+")
    assert added.cells[0] == "wave-current"
    assert added.cells[3] == "2026-08-29 (#221)"


def test_find_hits_ignores_unrelated_table_rows():
    diff_text = _registry_table_diff("2026-08-29 (#221)")
    hits = rwr.find_wave_current_row_hits(diff_text)
    assert all(h.cells[0] == "wave-current" for h in hits)


# ---------------------------------------------------------------------------
# Post-merge-review check (2026-08-29): BO16's review found a `+++`
# diff-file-header misread bug in a sibling rail and asked that this rail
# be checked for the identical pattern. It is safe
# by construction, not by luck — `_ROW_LINE_RE` requires `|` as the literal
# character immediately after the diff sign, so a `+++ b/<file>` header line
# (whose second character is always `+`) can never match. This fixture pins
# that safety down rather than leaving it an unverified claim.
# ---------------------------------------------------------------------------


def test_a_plus_plus_plus_file_header_can_never_match_the_row_pattern_even_with_a_trigger_shaped_filename():
    diff_text = (
        "diff --git a/roadmaps/wave-current-row.md b/roadmaps/wave-current-row.md\n"
        "+++ b/roadmaps/wave-current-row.md\n"
        "@@ -1,1 +1,1 @@\n"
        "+| wave-current | **primary** | 2026-07-11 | 2026-08-29 (#221) | — (x) |\n"
    )
    hits = rwr.find_wave_current_row_hits(diff_text)
    # Exactly the one genuine added row line — the +++ header never matches
    # (its second character is '+', never the required literal '|').
    assert len(hits) == 1
    assert hits[0].cells[0] == "wave-current"


# ---------------------------------------------------------------------------
# CLI wiring (mirrors origin_write_rail.py's `_main` seam)
# ---------------------------------------------------------------------------


def test_cli_prints_pass_and_exits_zero_on_a_correctly_stamped_primary_close(tmp_path, capsys):
    diff_text = _registry_table_diff("2026-08-29 (#221)")
    diff_file = tmp_path / "sot.diff"
    diff_file.write_text(diff_text)
    exit_code = rwr._main(
        [str(diff_file), "--primary-close", "--today", "2026-08-29", "--session", "221"]
    )
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("PASS")


def test_cli_prints_fail_and_exits_nonzero_on_a_missing_row(tmp_path, capsys):
    diff_text = "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n@@ -1,1 +1,1 @@\n+unrelated\n"
    diff_file = tmp_path / "sot.diff"
    diff_file.write_text(diff_text)
    exit_code = rwr._main(
        [str(diff_file), "--primary-close", "--today", "2026-08-29", "--session", "221"]
    )
    out = capsys.readouterr().out
    assert exit_code == 1
    assert out.startswith("FAIL")


def test_cli_reads_stdin_by_default(monkeypatch, capsys):
    diff_text = _registry_table_diff("2026-08-29 (#221)")
    monkeypatch.setattr("sys.stdin", io.StringIO(diff_text))
    exit_code = rwr._main(["--primary-close", "--today", "2026-08-29", "--session", "221"])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("PASS")


def test_cli_without_primary_close_flag_passes_unconditionally(tmp_path, capsys):
    diff_text = "diff --git a/x b/x\n@@ -1,1 +1,1 @@\n+unrelated\n"
    diff_file = tmp_path / "sot.diff"
    diff_file.write_text(diff_text)
    exit_code = rwr._main([str(diff_file)])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("PASS")


def test_cli_requires_today_and_session_with_primary_close(tmp_path, capsys):
    diff_text = _registry_table_diff("2026-08-29 (#221)")
    diff_file = tmp_path / "sot.diff"
    diff_file.write_text(diff_text)
    try:
        rwr._main([str(diff_file), "--primary-close"])
        raised = False
    except SystemExit:
        raised = True
    assert raised is True
