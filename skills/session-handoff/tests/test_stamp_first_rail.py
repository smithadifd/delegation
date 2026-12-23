"""Stamp-first write-rail check — the pre-write guard closing the #339
write-ordering defect (§ Session #339 externally-caught error (2): five
cross-stamp lines landed in the working tree before the ledger stamp
existed, and the seat then died on a blocking `AskUserQuestion`, leaving
the SoT dirty overnight with no stamp explaining the cross-stamps).

Seams under test (declared before any test below is written):

  find_cross_stamp_hits(diff_text)        cross-stamp detector seam — which
                                           ADDED-line patterns count as a
                                           cross-stamp, and ONLY when their
                                           own hunk does not also add a new
                                           session header ("only inside a
                                           prior section")
  find_new_session_header_hits(diff_text) new-stamp detector seam — which
                                           ADDED lines open a new
                                           `## Session #N` / `### Session
                                           #N` ledger stamp
  check_stamp_first_rail(diff_text)       accounting seam (pass/violate) —
                                           the four contract fixtures live
                                           here
  _main(argv)                             CLI/function-boundary seam:
                                           PASS/FAIL/REFUSE text + exit
                                           codes 0/1/2

The four fixtures this row's own OUTCOME requires:

  (a) stamp+cross — a new session header AND scattered cross-stamp edits
      in the same diff -> PASS
  (b) cross-only — cross-stamp edits with no new session header -> FAIL
  (c) stamp-only — a new session header, no cross-stamp edits elsewhere
      -> PASS
  (d) non-diff input -> REFUSE (exit 2, distinct from FAIL's exit 1)

Per-seam absence/malformed case: an empty diff for the cross-stamp
detector (nothing to find), a diff of an unrelated, non-SoT-shaped file
for the new-stamp detector (nothing to find), and binary garbage for the
CLI/function boundary (REFUSE, not a false-clean PASS).
"""

from __future__ import annotations

import io

import stamp_first_rail as sfr


# ---------------------------------------------------------------------------
# Realistic literal fixtures, built from the actual § Session #339 shape
# (five scattered cross-stamp lines: the registry row, a `## 3` DONE-CLOSE,
# a `## 5` maturation row, a DECISIONS transcription, and the seat's own
# `cross-stamps applied: 5` accounting line) plus a plausible new stamp
# header hunk with its own per-item outcomes table.
# ---------------------------------------------------------------------------

_CROSS_STAMP_HUNKS = (
    "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
    "@@ -40,3 +40,3 @@\n"
    " | stem | status | opened | last stamp | merge target |\n"
    "-| wave-current | **primary** | 2026-07-11 | 2026-09-10 (#338) | — |\n"
    "+| wave-current | **primary** | 2026-07-11 | 2026-09-11 (#339) | — |\n"
    "@@ -6820,3 +6820,3 @@\n"
    " ## 3. Supervised queue\n"
    "-| G7 | plist arming | HELD |\n"
    "+| G7 | plist arming | ~~HELD~~ **DONE-CLOSE** |\n"
    "@@ -6900,3 +6900,3 @@\n"
    " ## 5. Calendar gates\n"
    "-2026-09-18 pending\n"
    "+2026-09-18 matured ✅\n"
    "@@ -7100,2 +7100,3 @@\n"
    " some prior close's own recon line\n"
    "+cross-stamps applied: 5\n"
)

_STAMP_HEADER_HUNK = (
    "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
    "@@ -9000,0 +9001,6 @@\n"
    "+### Session #339 — MERGE SITTING\n"
    "+\n"
    "+| row | outcome |\n"
    "+|---|---|\n"
    "+| G7 | **DONE-CLOSE** — plist loaded |\n"
    "+\n"
)


def _stamp_plus_cross_diff() -> str:
    # Two file-section hunks in the same diff, exactly the shape a real
    # `git diff HEAD -- roadmaps/wave-current.md` produces when both the
    # tail-appended stamp and the scattered cross-stamps land together.
    return _STAMP_HEADER_HUNK + _CROSS_STAMP_HUNKS.split("diff --git", 1)[1]


def _cross_only_diff() -> str:
    return _CROSS_STAMP_HUNKS


def _stamp_only_diff() -> str:
    return _STAMP_HEADER_HUNK


# ---------------------------------------------------------------------------
# (a) stamp+cross -> PASS
# ---------------------------------------------------------------------------


def test_a_stamp_and_cross_stamps_in_the_same_diff_passes():
    passed, violations = sfr.check_stamp_first_rail(_stamp_plus_cross_diff())
    assert passed is True
    assert violations == []


# ---------------------------------------------------------------------------
# (b) cross-only -> FAIL
# ---------------------------------------------------------------------------


def test_b_cross_stamps_with_no_new_header_stops():
    passed, violations = sfr.check_stamp_first_rail(_cross_only_diff())
    assert passed is False
    # Three of the four scattered hunks carry a counted pattern (the
    # registry-row hunk's own content changes a date/session cell, not a
    # DONE-CLOSE/checkmark/strike-through/cross-stamps-applied token, so it
    # is correctly not a hit itself — the FAIL still fires because the
    # other three are, and no new header exists anywhere in the diff).
    assert len(violations) == 3
    assert any("DONE-CLOSE" in v for v in violations)
    assert any("cross-stamps applied:" in v for v in violations)


# ---------------------------------------------------------------------------
# (c) stamp-only -> PASS
# ---------------------------------------------------------------------------


def test_c_stamp_with_no_cross_stamps_elsewhere_passes():
    passed, violations = sfr.check_stamp_first_rail(_stamp_only_diff())
    assert passed is True
    assert violations == []


# ---------------------------------------------------------------------------
# (d) non-diff input -> REFUSE (CLI seam; exit 2, distinct from FAIL's 1)
# ---------------------------------------------------------------------------


def test_d_cli_refuses_plain_prose_with_no_diff_markers(tmp_path, capsys):
    input_file = tmp_path / "not-a-diff.txt"
    input_file.write_text("hello, this is a status update, not a diff at all.")
    exit_code = sfr._main([str(input_file)])
    out = capsys.readouterr().out
    assert exit_code == 2
    assert out.startswith("REFUSE")


def test_d_cli_refuses_binary_garbage(tmp_path, capsys):
    input_file = tmp_path / "garbage.bin"
    input_file.write_bytes(b"\xff\xfe\x00\x01binary garbage \x00\x00\x80\x81")
    exit_code = sfr._main([str(input_file)])
    out = capsys.readouterr().out
    assert exit_code == 2
    assert out.startswith("REFUSE")


def test_refuse_exit_code_is_distinct_from_pass_and_fail_exit_codes(tmp_path, capsys):
    pass_file = tmp_path / "pass.diff"
    pass_file.write_text(_stamp_only_diff())
    fail_file = tmp_path / "fail.diff"
    fail_file.write_text(_cross_only_diff())
    refuse_file = tmp_path / "refuse.txt"
    refuse_file.write_text("not a diff")

    pass_exit = sfr._main([str(pass_file)])
    capsys.readouterr()
    fail_exit = sfr._main([str(fail_file)])
    capsys.readouterr()
    refuse_exit = sfr._main([str(refuse_file)])
    capsys.readouterr()

    assert {pass_exit, fail_exit, refuse_exit} == {0, 1, 2}


# ---------------------------------------------------------------------------
# cross-stamp detector seam: which patterns count
# ---------------------------------------------------------------------------


def test_done_close_token_counts_as_a_cross_stamp():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -1,1 +1,1 @@\n"
        " ## 3. Supervised queue\n"
        "-| G7 | HELD |\n"
        "+| G7 | **DONE-CLOSE** |\n"
    )
    hits = sfr.find_cross_stamp_hits(diff_text)
    assert len(hits) == 1
    assert hits[0].pattern == "DONE-CLOSE"


def test_checkmark_counts_as_a_cross_stamp():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -1,1 +1,1 @@\n"
        " ## 5. Calendar gates\n"
        "+2026-09-18 matured ✅\n"
    )
    hits = sfr.find_cross_stamp_hits(diff_text)
    assert len(hits) == 1
    assert hits[0].pattern == "checkmark"


def test_strikethrough_counts_as_a_cross_stamp():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -1,1 +1,1 @@\n"
        " ## 4. Andrew-only\n"
        "+~~O13: op-call timeouts~~ resolved elsewhere\n"
    )
    hits = sfr.find_cross_stamp_hits(diff_text)
    assert len(hits) == 1
    assert hits[0].pattern == "strike-through"


def test_cross_stamps_applied_line_counts_as_a_cross_stamp():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -1,1 +1,1 @@\n"
        " some close-time recon line\n"
        "+cross-stamps applied: 5\n"
    )
    hits = sfr.find_cross_stamp_hits(diff_text)
    assert len(hits) == 1
    assert hits[0].pattern == "cross-stamps applied:"


def test_an_added_line_with_none_of_the_four_patterns_is_not_a_hit():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -1,1 +1,1 @@\n"
        " some prior line\n"
        "+an ordinary prose edit, nothing cross-stamp-shaped about it\n"
    )
    hits = sfr.find_cross_stamp_hits(diff_text)
    assert hits == []


# ---------------------------------------------------------------------------
# cross-stamp detector seam: "only inside a prior section" — the key
# discriminator. A DONE-CLOSE-shaped line inside the SAME hunk that adds
# the new session header is the stamp narrating itself, never a hit.
# ---------------------------------------------------------------------------


def test_done_close_inside_the_new_stamps_own_hunk_is_not_a_cross_stamp_hit():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -9000,0 +9001,4 @@\n"
        "+### Session #339 — MERGE SITTING\n"
        "+\n"
        "+| G7 | **DONE-CLOSE** — plist loaded |\n"
        "+\n"
    )
    hits = sfr.find_cross_stamp_hits(diff_text)
    assert hits == []
    # The header IS found, though — it is the same hunk's content read by
    # the other detector.
    assert len(sfr.find_new_session_header_hits(diff_text)) == 1


def test_done_close_in_a_different_hunk_from_the_header_still_counts():
    # Same diff as above, but the DONE-CLOSE line is in its OWN hunk, not
    # the header's — this is the real #339 shape and must still be caught.
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -9000,0 +9001,2 @@\n"
        "+### Session #339 — MERGE SITTING\n"
        "+\n"
        "@@ -200,1 +200,1 @@\n"
        "-| G7 | HELD |\n"
        "+| G7 | **DONE-CLOSE** |\n"
    )
    hits = sfr.find_cross_stamp_hits(diff_text)
    assert len(hits) == 1
    assert hits[0].pattern == "DONE-CLOSE"


# ---------------------------------------------------------------------------
# cross-stamp detector seam: absence case — an empty diff has nothing to
# find (per-seam malformed/absence case #1)
# ---------------------------------------------------------------------------


def test_cross_stamp_detector_on_an_empty_diff_finds_nothing():
    assert sfr.find_cross_stamp_hits("") == []


# ---------------------------------------------------------------------------
# new-stamp detector seam: which lines count
# ---------------------------------------------------------------------------


def test_new_session_header_at_three_hash_level_is_found():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -9000,0 +9001,1 @@\n"
        "+### Session #341 — CHART\n"
    )
    hits = sfr.find_new_session_header_hits(diff_text)
    assert len(hits) == 1
    assert "Session #341" in hits[0].content


def test_new_session_header_at_two_hash_level_is_also_found():
    # Level-agnostic on purpose (module docstring) — a future reformat of
    # the stamp's own heading level must not silently defeat the detector.
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -9000,0 +9001,1 @@\n"
        "+## Session #341 — CHART\n"
    )
    hits = sfr.find_new_session_header_hits(diff_text)
    assert len(hits) == 1


def test_a_removed_session_header_is_never_counted_as_a_new_one():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -9000,1 +9000,0 @@\n"
        "-### Session #200 — stale draft, reverted\n"
    )
    hits = sfr.find_new_session_header_hits(diff_text)
    assert hits == []


def test_an_unchanged_context_line_naming_a_session_is_never_counted():
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "@@ -9000,1 +9000,2 @@\n"
        " ### Session #200 — already on disk, unchanged\n"
        "+a new line right after it, not a header itself\n"
    )
    hits = sfr.find_new_session_header_hits(diff_text)
    assert hits == []


# ---------------------------------------------------------------------------
# new-stamp detector seam: absence/malformed case — a diff of an unrelated,
# non-SoT-shaped file carries no header (per-seam malformed/absence case #2)
# ---------------------------------------------------------------------------


def test_new_stamp_detector_on_an_unrelated_non_sot_file_finds_nothing():
    diff_text = (
        "diff --git a/skills/session-handoff/some_other_script.py "
        "b/skills/session-handoff/some_other_script.py\n"
        "@@ -1,1 +1,2 @@\n"
        " def f():\n"
        "+    return 1\n"
    )
    hits = sfr.find_new_session_header_hits(diff_text)
    assert hits == []
    # Nothing cross-stamp-shaped here either — the check as a whole passes.
    passed, violations = sfr.check_stamp_first_rail(diff_text)
    assert passed is True
    assert violations == []


# ---------------------------------------------------------------------------
# looks_like_diff — the CLI's own shape gate, tested directly
# ---------------------------------------------------------------------------


def test_looks_like_diff_accepts_an_empty_string():
    assert sfr.looks_like_diff("") is True
    assert sfr.looks_like_diff("   \n  \n") is True


def test_looks_like_diff_accepts_real_diff_markers():
    assert sfr.looks_like_diff(_stamp_only_diff()) is True


def test_looks_like_diff_rejects_prose_with_no_diff_markers():
    assert sfr.looks_like_diff("just some notes, nothing diff-shaped here") is False


# ---------------------------------------------------------------------------
# CLI wiring (mirrors registry_write_rail.py's `_main` seam)
# ---------------------------------------------------------------------------


def test_cli_prints_pass_and_exits_zero_on_stamp_plus_cross(tmp_path, capsys):
    diff_file = tmp_path / "sot.diff"
    diff_file.write_text(_stamp_plus_cross_diff())
    exit_code = sfr._main([str(diff_file)])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("PASS")


def test_cli_prints_fail_and_exits_one_on_cross_only(tmp_path, capsys):
    diff_file = tmp_path / "sot.diff"
    diff_file.write_text(_cross_only_diff())
    exit_code = sfr._main([str(diff_file)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert out.startswith("FAIL")


def test_cli_prints_pass_on_stamp_only(tmp_path, capsys):
    diff_file = tmp_path / "sot.diff"
    diff_file.write_text(_stamp_only_diff())
    exit_code = sfr._main([str(diff_file)])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("PASS")


def test_cli_reads_stdin_by_default(monkeypatch, capsys):
    import types

    fake_stdin = types.SimpleNamespace(buffer=io.BytesIO(_stamp_only_diff().encode("utf-8")))
    monkeypatch.setattr(sfr.sys, "stdin", fake_stdin)
    exit_code = sfr._main([])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("PASS")


def test_cli_refusal_names_a_reason_not_just_the_word_refuse(tmp_path, capsys):
    input_file = tmp_path / "not-a-diff.txt"
    input_file.write_text("no diff markers anywhere in this file")
    sfr._main([str(input_file)])
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == "REFUSE"
    assert len(lines) >= 2
    assert lines[1].strip() != ""
