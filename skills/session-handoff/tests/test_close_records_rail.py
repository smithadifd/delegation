"""Unit tests for close_records_rail.py (CF3, INPUTs (aa) (bb) + (u)).

Seams under test:

  check_close_records_rail(stamp, scratch)   accounting seam (pass/violate)
  main(argv)                                 CLI seam, wired like
                                             inseat_build_rail.py

This row's own OUTCOME requires three fixtures:

  (1) a fixture shaped like the #294 stamp (review rounds omitted
      REQUEST_CHANGES; spawn count disagreed; no CI column) + a simulated
      scratch dir → fails three ways naming the rows
  (2) a fixture shaped like the #295 stamp with matching spawns.tsv and
      review files → passes with exit 0
  (3) a blank CI cell → fails

Fixtures are redacted shapes under tests/fixtures/close_records/, never
live scratch or transcript files.
"""

from __future__ import annotations

from pathlib import Path

import close_records_rail as rail

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "close_records"
STAMP_294 = FIXTURES / "stamp_294.md"
STAMP_295 = FIXTURES / "stamp_295.md"
STAMP_BLANK_CI = FIXTURES / "stamp_blank_ci.md"
SCRATCH_294 = FIXTURES / "scratch_294"
SCRATCH_295 = FIXTURES / "scratch_295"


def test_budget_check_reconciles_the_seats_own_transcript_automatically(
    tmp_path, monkeypatch
):
    import spawn_ledger

    parent_id = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
    fixture = (
        Path(__file__).resolve().parents[3] / "scripts" / "lanes" / "tests"
        / "fixtures" / "spawn_ledger" / "agent_calls_synthetic.jsonl"
    )
    (tmp_path / "spawns.tsv").write_text(
        "2026-09-29T10:00:30Z\tagent review by hand\tclaude-opus-5-5\t"
        "kind=agent-review\t-\n"
    )
    projects = tmp_path / "claude-projects"
    project = projects / "-actual-seat"
    project.mkdir(parents=True)
    (project / f"{parent_id}.jsonl").write_bytes(fixture.read_bytes())
    monkeypatch.setattr(spawn_ledger, "CLAUDE_PROJECTS_DIR", projects)
    assert rail.count_spawns_tsv(tmp_path) == 1
    # The real budget-check entry point, no reconcile flag: the unledgered
    # Agent spawn is counted.
    status = spawn_ledger.main([
        "--scratch", str(tmp_path), "--harness", "claude", "--seat-id", parent_id,
    ])
    assert status == 0
    assert rail.count_spawns_tsv(tmp_path) == 2
    assert (tmp_path / "context.tsv").exists()  # the ordinary check still ran


# ---------------------------------------------------------------------------
# (1) #294 shape → fails three ways naming the rows
# ---------------------------------------------------------------------------


def test_1_stamp_294_fails_three_ways_naming_the_rows(capsys):
    exit_code = rail.main([str(STAMP_294), "--scratch", str(SCRATCH_294)])
    out = capsys.readouterr().out
    assert exit_code == 1

    # (1) spawn ledger: stamp total 4 disagrees with 6 TSV lines
    assert "FAIL: spawn ledger:" in out
    assert "stamp total 4" in out
    assert "spawns.tsv line count 6" in out

    # (2) review rounds omitted REQUEST_CHANGES (and overwrite-shape files)
    assert "review-CE1-sonnet-r1.txt" in out
    assert "CE1" in out
    assert "missing from stamp" in out
    assert "review-CE2-sonnet-r1.txt" in out
    assert "review-CE3-sonnet-r1.txt" in out
    assert "review-CE1-codex-r1.txt" in out
    assert "review-CE1-codex-r2.txt" in out
    assert "review-CE6-codex-r1.txt" in out
    assert "review-CE6-codex-r2.txt" in out
    assert "review-CE1-codex.txt" in out
    assert "overwrite shape" in out

    # (3) CI cells missing (no CI column on the #294 candidate table)
    assert "FAIL: CI cell:" in out
    assert "CE1 (`claude-toolkit#295`)" in out or "CE1 (claude-toolkit#295)" in out
    assert "is missing" in out
    assert "CE2" in out
    assert "CE3" in out
    assert "CE6" in out


# ---------------------------------------------------------------------------
# (2) #295 shape with matching scratch → exit 0
# ---------------------------------------------------------------------------


def test_2_stamp_295_matching_scratch_passes(capsys):
    exit_code = rail.main([str(STAMP_295), "--scratch", str(SCRATCH_295)])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.strip().startswith("PASS")
    assert "FAIL:" not in out


# ---------------------------------------------------------------------------
# (3) blank CI cell → fails
# ---------------------------------------------------------------------------


def test_3_blank_ci_cell_fails(capsys):
    exit_code = rail.main([str(STAMP_BLANK_CI), "--scratch", str(SCRATCH_295)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL: CI cell:" in out
    assert "CE3" in out
    assert "is blank" in out
    # spawn + review match the #295 scratch, so those checks stay clean
    assert "FAIL: spawn ledger:" not in out
    assert "FAIL: review rounds:" not in out


def test_verdict_mismatch_fails(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: REQUEST_CHANGES\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · APPROVE · review-cf3-sonnet-r1.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "verdict mismatch" in out


def test_missing_explicit_spawn_total_fails(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("l1\nl2\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "- Grok: 1\n"
        "- Claude: 1\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL: spawn ledger:" in out


def test_missing_verdict_in_review_file_fails(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("No verdict here\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · APPROVE · review-cf3-sonnet-r1.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "has no parseable VERDICT:" in out


def test_duplicate_review_entries_fail(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: APPROVE\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · APPROVE · review-cf3-sonnet-r1.txt\n"
        "- CF3 · sonnet · r1 · APPROVE · review-cf3-sonnet-r1.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "has duplicate entries in stamp" in out


def test_filename_versus_tuple_mismatch_fails(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: APPROVE\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · APPROVE · wrong-filename.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "missing from stamp" in out


def test_reviewer_less_filename_fails(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-r1.txt").write_text("VERDICT: APPROVE\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · APPROVE · review-cf3-r1.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "missing required reviewer component" in out


def test_extract_file_verdict_rejects_malformed_and_unsupported(tmp_path):
    path = tmp_path / "review.txt"
    path.write_text("VERDICT: APPROVE\n")
    assert rail.extract_file_verdict(path) == "APPROVE"
    path.write_text("VERDICT: APPROVE_WITH_FINDINGS\n")
    assert rail.extract_file_verdict(path) == "APPROVE_WITH_FINDINGS"
    path.write_text("VERDICT: REQUEST_CHANGES\n")
    assert rail.extract_file_verdict(path) == "REQUEST_CHANGES"
    path.write_text("VERDICT: APPROVE!!!\n")
    assert rail.extract_file_verdict(path) is None
    path.write_text("VERDICT: BANANA\n")
    assert rail.extract_file_verdict(path) is None
    path.write_text("VERDICT: REQUEST CHANGES\n")
    assert rail.extract_file_verdict(path) is None
    path.write_text("VERDICT: approve\n")
    assert rail.extract_file_verdict(path) is None
    path.write_text("VERDICT: request-changes\n")
    assert rail.extract_file_verdict(path) is None
    path.write_text("VERDICT: approve-with-findings\n")
    assert rail.extract_file_verdict(path) is None
    path.write_text("verdict: APPROVE\n")
    assert rail.extract_file_verdict(path) is None


def test_malformed_verdict_suffix_fails(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: APPROVE!!!\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · APPROVE · review-cf3-sonnet-r1.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "has no parseable VERDICT:" in out


def test_unsupported_file_verdict_fails_even_when_stamp_matches(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: BANANA\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · BANANA · review-cf3-sonnet-r1.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "stamp verdict 'BANANA' is not" in out


def test_unsupported_file_verdict_with_valid_stamp_fails(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: BANANA\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · APPROVE · review-cf3-sonnet-r1.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "has no parseable VERDICT:" in out


def test_unsupported_stamp_verdict_fails(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: APPROVE\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · BANANA · review-cf3-sonnet-r1.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "stamp verdict 'BANANA' is not" in out


def test_lowercase_file_verdict_fails(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: approve\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · APPROVE · review-cf3-sonnet-r1.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "has no parseable VERDICT:" in out


def test_hyphenated_file_verdict_fails(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: request-changes\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · REQUEST_CHANGES · review-cf3-sonnet-r1.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "has no parseable VERDICT:" in out


def test_lowercase_matching_verdicts_fail_end_to_end(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: approve\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · approve · review-cf3-sonnet-r1.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "stamp verdict 'approve' is not" in out


def test_hyphenated_matching_verdicts_fail_end_to_end(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("dummy\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: request-changes\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · request-changes · review-cf3-sonnet-r1.txt\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "stamp verdict 'request-changes' is not" in out


def test_missing_scratch_dir_fails(tmp_path, capsys):
    missing = tmp_path / "does-not-exist"
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 0\n\n"
        "| PR | CI |\n"
        "|---|---|\n"
        "| #1 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(missing)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL: scratch dir" in out
    assert "does not exist or is not a directory" in out


def test_missing_spawns_tsv_fails_even_when_stamp_claims_zero(tmp_path, capsys):
    """F2: a missing spawns.tsv is unverifiable, not an empty ledger.

    Literal stamp input from the F2 finding (foundry#305 close-records
    review): scratch dir exists, no spawns.tsv, stamp claims a
    zero-spawn total. This must FAIL, not read as a matching zero.
    """
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 0\n\n"
        "| PR | Row(s) | CI |\n"
        "|---|---|---|\n"
        "| #1 | CF3 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL: spawn ledger:" in out
    assert "spawns.tsv" in out
    assert "absent" in out or "unverifiable" in out


def test_spawns_tsv_present_but_empty_matches_zero_claim_passes(tmp_path, capsys):
    """Passing control for F2: an actually-present, empty spawns.tsv is a
    real zero — the fix must not become a blanket refusal."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 0\n\n"
        "| PR | Row(s) | CI |\n"
        "|---|---|---|\n"
        "| #1 | CF3 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.strip().startswith("PASS")
    assert "FAIL:" not in out


# ---------------------------------------------------------------------------
# F1: check_review_rounds must be bidirectional — a stamp round entry that
# names a file which does not exist on disk must FAIL naming that file.
# ---------------------------------------------------------------------------


def test_fabricated_review_round_with_no_file_on_disk_fails(tmp_path, capsys):
    """F1 literal repro (foundry#305 close-records review): a scratch dir
    with zero review files plus a stamp claiming two fabricated rounds —
    one APPROVE, one REQUEST_CHANGES — for files that do not exist."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 0\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · APPROVE · review-cf3-sonnet-r1.txt\n"
        "- CF3 · codex · r1 · REQUEST_CHANGES · review-cf3-codex-r1.txt\n\n"
        "| PR | Row(s) | CI |\n"
        "|---|---|---|\n"
        "| #1 | CF3 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    (scratch / "spawns.tsv").write_text("")
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL: review rounds:" in out
    assert "review-cf3-sonnet-r1.txt" in out
    assert "review-cf3-codex-r1.txt" in out
    assert "does not exist" in out or "not on disk" in out


def test_one_fabricated_round_among_real_ones_fails_only_that_one(tmp_path, capsys):
    """A stamp with one real, matching round and one fabricated round only
    refuses the fabricated one — the fix is not a blanket refusal."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: APPROVE\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 0\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · APPROVE · review-cf3-sonnet-r1.txt\n"
        "- CF3 · codex · r1 · REQUEST_CHANGES · review-cf3-codex-r1.txt\n\n"
        "| PR | Row(s) | CI |\n"
        "|---|---|---|\n"
        "| #1 | CF3 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "review-cf3-codex-r1.txt" in out
    # the genuinely-matching sonnet round must not be named in any FAIL line
    fail_lines = [line for line in out.splitlines() if line.startswith("FAIL:")]
    assert not any("review-cf3-sonnet-r1.txt" in line for line in fail_lines)


# ---------------------------------------------------------------------------
# F3: the CI-cell check must not be vacuously satisfiable.
# ---------------------------------------------------------------------------


def test_no_candidate_table_at_all_fails(tmp_path, capsys):
    """F3 (codex): a close with no candidate table at all must not read
    as compliant — CI cells cannot be verified against records that were
    never written down."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 0\n\n"
        "This close never wrote a candidate PR table.\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL: CI cell:" in out
    assert "no candidate table" in out


def test_blank_pr_cell_candidate_row_not_exempt_from_ci_check(tmp_path, capsys):
    """F3 (fresh reviewer): `_is_candidate_pr` used to exempt a candidate
    row with a blank PR cell from the CI check. A row in a recognized
    candidate table (PR + Row headers present) is a candidate regardless
    of whether its PR cell is filled in yet."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 0\n\n"
        "| PR | Row(s) | CI |\n"
        "|---|---|---|\n"
        "|  | CF3 |  |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL: CI cell:" in out
    assert "CF3" in out
    assert "is blank" in out or "is missing" in out


# ---------------------------------------------------------------------------
# F4: the advertised unified-diff input seam (`git diff HEAD -- <sot>`).
# ---------------------------------------------------------------------------


def test_extract_stamp_body_from_unified_diff_multi_file_multi_session():
    """extract_stamp_body on a multi-file, multi-hunk unified diff: only
    added lines count, unrelated files are excluded, and only the LAST
    `## Session #N` heading's append is kept."""
    diff_text = (
        "diff --git a/roadmaps/other.md b/roadmaps/other.md\n"
        "index 1111111..2222222 100644\n"
        "--- a/roadmaps/other.md\n"
        "+++ b/roadmaps/other.md\n"
        "@@ -1,2 +1,3 @@\n"
        " unrelated file\n"
        "+this line must NOT show up in the extracted stamp body\n"
        " more unrelated context\n"
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "index 3333333..4444444 100644\n"
        "--- a/roadmaps/wave-current.md\n"
        "+++ b/roadmaps/wave-current.md\n"
        "@@ -10,4 +10,8 @@ some context\n"
        " existing line\n"
        "+## Session #299 — earlier session, must be superseded\n"
        "+spawn ledger:\n"
        "+Total spawns: 9\n"
        "+\n"
        " more context\n"
        "@@ -40,4 +48,8 @@ later context\n"
        " existing later line\n"
        "+## Session #300 — this close's own append\n"
        "+spawn ledger:\n"
        "+Total spawns: 1\n"
        "+\n"
        " trailing context\n"
    )
    body = rail.extract_stamp_body(diff_text)
    assert "must NOT show up" not in body
    assert "#299" not in body
    assert "## Session #300" in body
    assert "Total spawns: 1" in body


def test_cli_accepts_unified_diff_file_end_to_end(tmp_path, capsys):
    """The CLI's documented input form is `git diff HEAD -- <sot>`; feed
    it a real unified diff file and confirm the whole pipeline (extract →
    check) runs off the diff, not just a bare stamp file."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("")
    diff_text = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "index 3333333..4444444 100644\n"
        "--- a/roadmaps/wave-current.md\n"
        "+++ b/roadmaps/wave-current.md\n"
        "@@ -1,2 +1,10 @@\n"
        " existing line\n"
        "+## Session #300 — this close's own append\n"
        "+spawn ledger:\n"
        "+Total spawns: 0\n"
        "+\n"
        "+| PR | Row(s) | CI |\n"
        "+|---|---|---|\n"
        "+| #1 | CF3 | passed |\n"
        " trailing context\n"
    )
    diff_file = tmp_path / "diff.patch"
    diff_file.write_text(diff_text)
    exit_code = rail.main([str(diff_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.strip().startswith("PASS")


# ---------------------------------------------------------------------------
# Combined passing control: a stamp whose review rounds, spawn ledger, and
# CI cells all genuinely match the disk must still PASS after F1-F3.
# ---------------------------------------------------------------------------


def test_genuinely_matching_stamp_with_real_candidate_row_passes(tmp_path, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("l1\nl2\n")
    (scratch / "review-cf3-sonnet-r1.txt").write_text("VERDICT: APPROVE\n")
    (scratch / "review-cf3-codex-r1.txt").write_text("VERDICT: REQUEST_CHANGES\n")
    stamp = (
        "## Session #300\n"
        "spawn ledger:\n"
        "Total spawns: 2\n\n"
        "review rounds:\n"
        "- CF3 · sonnet · r1 · APPROVE · review-cf3-sonnet-r1.txt\n"
        "- CF3 · codex · r1 · REQUEST_CHANGES · review-cf3-codex-r1.txt\n\n"
        "| PR | Row(s) | CI |\n"
        "|---|---|---|\n"
        "| #1 | CF3 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.strip().startswith("PASS")
    assert "FAIL:" not in out


# ---------------------------------------------------------------------------
# (4) context hand-off ledger (CO3 / CM8) — a recorded peak over the
#     applicable limit with no STOP-AND-HAND-OFF line cannot be certified
# ---------------------------------------------------------------------------

import json  # noqa: E402
import os  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402

import spawn_ledger  # noqa: E402,F401 — sibling helper, same skill dir

SPAWN_LEDGER_SCRIPT = (
    Path(__file__).resolve().parents[3]
    / "scripts" / "lanes" / "spawn_ledger.py"
)
SPAWN_LEDGER_FIXTURES = (
    Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "spawn_ledger"
)
FIXTURE_324 = SPAWN_LEDGER_FIXTURES / "session_324_redacted.jsonl"
OMP_CATALOG_EXTENDED = SPAWN_LEDGER_FIXTURES / "omp_models_extended.json"


_MINIMAL_STAMP = (
    "## Session #333\n"
    "spawn ledger:\n"
    "Total spawns: 1\n\n"
    "| PR | Row | CI |\n"
    "|---|---|---|\n"
    "| #1 | CO3 | passed |\n"
)


def _write_usage_transcript(path: Path, timestamp: str) -> None:
    path.write_text(
        json.dumps(
            {
                "type": "assistant",
                "timestamp": timestamp,
                "message": {
                    "id": "msg-1",
                    "role": "assistant",
                    "usage": {"input_tokens": 1},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )


def _clean_scratch(tmp_path):
    """A scratch dir that satisfies checks (1)-(3), so only (4) can fail."""
    scratch = tmp_path / "scratch"
    scratch.mkdir(parents=True)
    (scratch / "spawns.tsv").write_text("omp -p · CO3\n")
    for name in (
        "redacted.jsonl",
        "x.jsonl",
        "run-session.jsonl",
        "close-session.jsonl",
        "agent_close-session.jsonl",
    ):
        _write_usage_transcript(scratch / name, "2026-09-08T02:10:00Z")
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(_MINIMAL_STAMP)
    return scratch, stamp_file


def _write_launch_record(
    scratch: Path,
    *,
    kind: str,
    model: str,
    harness: str = "claude",
    label: str = "measurement",
    status: str = "launched",
    append: bool = False,
    cwd: str | None = None,
    workspace: str = "workspace:42",
    pid: str = "4242",
) -> None:
    fields = [
        "2026-09-29T12:00:00Z",
        kind,
        harness,
        model,
        "medium",
        cwd or f"/work/{label}",
        "/tmp/input.txt",
        workspace,
        pid,
        status,
        "-",
        "-",
    ]
    mode = "a" if append else "w"
    with (scratch / "launch-ledger.tsv").open(mode) as ledger:
        ledger.write("\t".join(fields) + "\n")


def _write_context_peak(
    scratch: Path,
    peak: int,
    *,
    label: str = "measurement",
    session: str = "redacted.jsonl",
    append: bool = False,
) -> None:
    mode = "a" if append else "w"
    with (scratch / "context.tsv").open(mode) as ledger:
        ledger.write(
            f"2026-09-29T12:01:00Z\tlaunch\t{label}\tturns=8\t"
            f"context={peak}\tpeak={peak}\tbound=self\tsession={session}\n"
        )


def _write_lifecycle_launch(
    launch_scratch: Path,
    *,
    label: str,
    harness: str = "claude",
    cwd: str | None = None,
    workspace: str = "workspace:42",
    pid: str = "4242",
) -> None:
    """Append the 13-field lifecycle `launch` row the launcher writes."""
    fields = [
        "2026-09-29T12:00:10Z",
        "launch",
        label,
        harness,
        cwd or f"/work/{label}",
        workspace,
        "-",
        pid,
        "workspace",
        "-",
        "11111111-2222-4333-8444-555555555555",
        "-",
        "-",
    ]
    with (launch_scratch / "seat-lifecycle.tsv").open("a") as ledger:
        ledger.write("\t".join(fields) + "\n")


def _write_lifecycle_watch(
    launch_scratch: Path,
    *,
    label: str,
    session_id: str,
    watch_scratch: Path | str,
    harness: str = "claude",
    cwd: str | None = None,
) -> None:
    """Append the 13-field lifecycle `watch` row the launcher writes."""
    fields = [
        "2026-09-29T12:00:30Z",
        "watch",
        label,
        harness,
        cwd or f"/work/{label}",
        "-",
        session_id,
        "4343",
        str(watch_scratch),
        "-",
        "-",
        "1",
        "2",
    ]
    with (launch_scratch / "seat-lifecycle.tsv").open("a") as ledger:
        ledger.write("\t".join(fields) + "\n")


def _bind_seat(
    launch_scratch: Path,
    scratch: Path | None = None,
    *,
    label: str = "measurement",
    session_id: str = "redacted",
    harness: str = "claude",
    cwd: str | None = None,
    workspace: str = "workspace:42",
    pid: str = "4242",
) -> None:
    """The lifecycle `launch` + `watch` pair one seat's launch leaves.

    Its identity matches `_write_launch_record`'s defaults for the same label,
    and the watch row names `scratch` (default: the launch scratch itself).
    """
    _write_lifecycle_launch(
        launch_scratch,
        label=label,
        harness=harness,
        cwd=cwd,
        workspace=workspace,
        pid=pid,
    )
    _write_lifecycle_watch(
        launch_scratch,
        label=label,
        session_id=session_id,
        watch_scratch=launch_scratch if scratch is None else scratch,
        harness=harness,
        cwd=cwd,
    )


def _close_410_fixture(tmp_path: Path, transcript_timestamp: str):
    launch_scratch = tmp_path / "launch"
    scratch = launch_scratch / "watch-close-1"
    scratch.mkdir(parents=True)
    (scratch / "spawns.tsv").write_text("one\n", encoding="utf-8")
    _write_context_peak(
        scratch,
        250_000,
        label="close-410",
        session="session-410.jsonl",
    )
    transcript = scratch / "session-410.jsonl"
    _write_usage_transcript(transcript, transcript_timestamp)
    _write_launch_record(
        launch_scratch,
        kind="CLOSE",
        model="claude-opus-5-5",
        label="close-410",
    )
    _bind_seat(
        launch_scratch, scratch, label="close-410", session_id="session-410"
    )
    diff_file = tmp_path / "close-410.diff"
    diff_file.write_text(
        "diff --git a/roadmaps/current.md b/roadmaps/current.md\n"
        "--- a/roadmaps/current.md\n"
        "+++ b/roadmaps/current.md\n"
        "@@ -1,1 +1,15 @@\n"
        "+## Session #410 — close\n"
        "+spawn ledger:\n"
        "+Total spawns: 1\n"
        "+\n"
        "+| PR | Row | CI |\n"
        "+|---|---|---|\n"
        "+| #1 | A1 | passed |\n"
        "+\n"
        "+## Session #411 — maintenance\n"
        "+spawn ledger:\n"
        "+Total spawns: 99\n"
        "+\n"
        "+| PR | Row | CI |\n"
        "+|---|---|---|\n"
        "+| #2 | A2 |  |\n",
        encoding="utf-8",
    )
    return launch_scratch, scratch, transcript, diff_file


def test_parent_launch_metadata_and_own_session_section_pass(
    tmp_path, capsys
):
    launch_scratch, scratch, transcript, diff_file = _close_410_fixture(
        tmp_path, "2026-09-29T12:20:00Z"
    )

    exit_code = rail.main(
        [
            str(diff_file),
            "--scratch",
            str(scratch),
            "--transcript",
            str(transcript),
        ]
    )
    out = capsys.readouterr().out

    assert exit_code == 0, out
    assert f"launch metadata: {launch_scratch}" in out
    assert "19 minutes" in out
    assert "stamp total 99" not in out
    assert "A2" not in out


def test_context_coverage_fails_for_69_minute_gap(tmp_path, capsys):
    _, scratch, transcript, diff_file = _close_410_fixture(
        tmp_path, "2026-09-29T13:10:00Z"
    )

    exit_code = rail.main(
        [
            str(diff_file),
            "--scratch",
            str(scratch),
            "--transcript",
            str(transcript),
        ]
    )
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "FAIL: context coverage: 69-minute unwatched gap" in out


def test_launch_scratch_override_wins(tmp_path, capsys):
    launch_scratch, scratch, transcript, diff_file = _close_410_fixture(
        tmp_path, "2026-09-29T12:20:00Z"
    )
    _write_launch_record(
        launch_scratch,
        kind="ROLL",
        model="claude-opus-5",
        label="close-410",
    )
    override = tmp_path / "explicit-launch"
    override.mkdir()
    _write_launch_record(
        override,
        kind="CLOSE",
        model="claude-opus-5-5",
        label="close-410",
    )
    _bind_seat(override, scratch, label="close-410", session_id="session-410")

    exit_code = rail.main(
        [
            str(diff_file),
            "--scratch",
            str(scratch),
            "--launch-scratch",
            str(override),
            "--transcript",
            str(transcript),
        ]
    )
    out = capsys.readouterr().out

    assert exit_code == 0, out
    assert f"launch metadata: {override}" in out


def test_same_directory_launch_metadata_still_works(tmp_path, capsys):
    _, scratch, transcript, diff_file = _close_410_fixture(
        tmp_path, "2026-09-29T12:20:00Z"
    )
    _write_launch_record(
        scratch,
        kind="CLOSE",
        model="claude-opus-5-5",
        label="close-410",
    )
    _bind_seat(scratch, label="close-410", session_id="session-410")

    exit_code = rail.main(
        [
            str(diff_file),
            "--scratch",
            str(scratch),
            "--transcript",
            str(transcript),
        ]
    )
    out = capsys.readouterr().out

    assert exit_code == 0, out
    assert f"launch metadata: {scratch}" in out


def test_duplicate_message_id_uses_last_usage_occurrence(tmp_path, capsys):
    _, scratch, transcript, diff_file = _close_410_fixture(
        tmp_path, "2026-09-29T12:20:00Z"
    )
    later_stream_copy = json.dumps(
        {
            "type": "assistant",
            "timestamp": "2026-09-29T13:10:00Z",
            "message": {
                "id": "msg-1",
                "role": "assistant",
                "usage": {"input_tokens": 1},
            },
        }
    )
    transcript.write_text(
        later_stream_copy + "\n" + transcript.read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    exit_code = rail.main(
        [
            str(diff_file),
            "--scratch",
            str(scratch),
            "--transcript",
            str(transcript),
        ]
    )
    out = capsys.readouterr().out

    assert exit_code == 0, out
    assert "19 minutes" in out


def test_unavailable_transcript_is_explicit_failure(tmp_path, capsys):
    _, scratch, transcript, diff_file = _close_410_fixture(
        tmp_path, "2026-09-29T12:20:00Z"
    )
    missing = transcript.with_name("missing.jsonl")

    exit_code = rail.main(
        [
            str(diff_file),
            "--scratch",
            str(scratch),
            "--transcript",
            str(missing),
        ]
    )
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "FAIL: context coverage: UNAVAILABLE" in out


def test_close_kind_at_320k_needs_no_handoff_record(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(scratch, kind="CLOSE", model="claude-opus-5-5")
    _bind_seat(scratch)
    _write_context_peak(scratch, 320_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 0, out
    assert out.strip().startswith("PASS")


def test_large_window_model_uses_shared_context_limit(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(scratch, kind="ROLL", model="claude-opus-5-5")
    _bind_seat(scratch)
    _write_context_peak(scratch, 250_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 0, out
    assert out.strip().startswith("PASS")


def test_standard_model_at_250k_without_handoff_record_fails(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(scratch, kind="ROLL", model="claude-opus-5")
    _bind_seat(scratch)
    _write_context_peak(scratch, 250_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert (
        "peak of 250000 tokens (over 200000) with no STOP-AND-HAND-OFF line"
        in out
    )


def test_measured_session_ignores_later_nonmatching_launch(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="ROLL", model="claude-opus-5", label="run-a"
    )
    _write_launch_record(
        scratch,
        kind="CLOSE",
        model="claude-opus-5-5",
        label="close-a",
        append=True,
    )
    _bind_seat(scratch, label="run-a", session_id="run-session")
    _bind_seat(scratch, label="close-a", session_id="close-session")
    _write_context_peak(
        scratch,
        320_000,
        label="work in progress",
        session="run-session.jsonl",
    )

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "peak of 320000 tokens (over 200000)" in out


def test_self_contained_session_matches_its_own_launch(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="ROLL", model="claude-opus-5", label="run-a"
    )
    _write_launch_record(
        scratch,
        kind="CLOSE",
        model="claude-opus-5-5",
        label="close-a",
        append=True,
    )
    _bind_seat(scratch, label="run-a", session_id="run-session")
    _bind_seat(scratch, label="close-a", session_id="close-session")
    _write_context_peak(
        scratch,
        320_000,
        label="closing",
        session="close-session.jsonl",
    )

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 0, out
    assert out.strip().startswith("PASS")


def test_lifecycle_without_matching_watch_fails_naming_the_missing_watch_row(
    tmp_path, capsys
):
    """The context label never binds (matrix C3, C13).

    A CLOSE record whose worktree is named after the context label would have
    exempted this 320k peak; with no watch row for the measured session the
    close FAILs naming that step instead.
    """
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="CLOSE", model="claude-opus-5-5", label="close-a"
    )
    _bind_seat(scratch, label="other", session_id="other-session")
    _write_context_peak(
        scratch, 320_000, label="close-a", session="close-session.jsonl"
    )

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 1, out
    assert (
        "no successful launch record is bound to this context ledger: "
        "no seat-lifecycle watch row records session close-session"
    ) in out


def test_prefixed_session_filename_matches_lifecycle_session_id(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="CLOSE", model="claude-opus-5-5", label="close-a"
    )
    _bind_seat(scratch, label="close-a", session_id="close-session")
    _write_context_peak(
        scratch,
        320_000,
        label="unrelated",
        session="agent_close-session.jsonl",
    )

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 0, out
    assert out.strip().startswith("PASS")


def test_multiple_measured_sessions_fail_instead_of_pricing_at_200k(
    tmp_path, capsys
):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="CLOSE", model="claude-opus-5-5", label="close-a"
    )
    _write_context_peak(
        scratch, 320_000, label="run-a", session="run-session.jsonl"
    )
    _write_context_peak(
        scratch,
        60_000,
        label="close-a",
        session="close-session.jsonl",
        append=True,
    )

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "cannot resolve the context window for model None" in out
    assert "no successful launch record is bound" in out


def test_pinned_omp_model_limit_is_capped_at_300k(
    tmp_path, capsys, monkeypatch, usage_engine
):
    scratch, stamp_file = _clean_scratch(tmp_path)
    monkeypatch.setenv("LAUNCH_SEAT_OMP_CATALOG", str(OMP_CATALOG_EXTENDED))
    _write_launch_record(
        scratch,
        kind="ROLL",
        model="openai-codex/gpt-5.6-sol",
        harness="omp",
    )
    _bind_seat(scratch, harness="omp")
    _write_context_peak(scratch, 320_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "peak of 320000 tokens (over 300000)" in out


def test_non_launched_matching_record_fails_instead_of_pricing_at_200k(
    tmp_path, capsys
):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch,
        kind="CLOSE",
        model="claude-opus-5-5",
        status="refused",
    )
    _bind_seat(scratch)
    _write_context_peak(scratch, 100_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "cannot resolve the context window for model None" in out
    assert "no successful launch record is bound" in out
    assert "Traceback" not in out


def test_unresolvable_omp_window_fails_naming_model_and_harness(
    tmp_path, capsys
):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="ROLL", model="not-pinned", harness="omp"
    )
    _bind_seat(scratch, harness="omp")
    _write_context_peak(scratch, 100_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "cannot resolve the context window" in out
    assert "'not-pinned'" in out
    assert "'omp'" in out
    assert "Traceback" not in out


def test_unresolvable_claude_window_fails_instead_of_pricing_at_200k(
    tmp_path, capsys
):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(scratch, kind="ROLL", model="Opus")
    _bind_seat(scratch)
    _write_context_peak(scratch, 100_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "cannot resolve the context window for model 'Opus'" in out
    assert "'claude'" in out


def test_claude_model_absent_from_window_table_fails_instead_of_200k(
    tmp_path, capsys
):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(scratch, kind="ROLL", model="claude-unlisted-9-9")
    _bind_seat(scratch)
    _write_context_peak(scratch, 100_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "cannot resolve the context window for model 'claude-unlisted-9-9'" in out
    assert "absent from the model-window table" in out
    assert "Traceback" not in out


def test_standard_window_claude_close_is_priced_at_200k(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(scratch, kind="ROLL", model="claude-opus-5")
    _bind_seat(scratch)
    _write_context_peak(scratch, 250_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "peak of 250000 tokens (over 200000)" in out
    assert "cannot resolve" not in out


def test_one_million_claude_window_limit_is_300k(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(scratch, kind="ROLL", model="claude-opus-5-5")
    _bind_seat(scratch)
    _write_context_peak(scratch, 320_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "peak of 320000 tokens (over 300000)" in out


def test_sub_million_claude_window_uses_the_launcher_stop_of_200k(
    tmp_path, capsys, monkeypatch
):
    # The launcher keeps a Claude seat's STOP at 200,000 unless the window is
    # at least 1,000,000, so a 250,000 window must not raise the limit.
    table = tmp_path / "model-windows.tsv"
    table.write_text("model\tclaude-mid-window\t250000\n", encoding="utf-8")
    monkeypatch.setattr(rail.spawn_ledger, "MODEL_WINDOW_TABLE", table)
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(scratch, kind="ROLL", model="claude-mid-window")
    _bind_seat(scratch)
    _write_context_peak(scratch, 225_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "peak of 225000 tokens (over 200000)" in out


def test_retro_kind_is_self_contained(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(scratch, kind="RETRO", model="claude-opus-5")
    _bind_seat(scratch)
    _write_context_peak(scratch, 320_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 0, out
    assert out.strip().startswith("PASS")


def test_chart_kind_is_self_contained(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(scratch, kind="CHART", model="claude-opus-5")
    _bind_seat(scratch)
    _write_context_peak(scratch, 320_000)

    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out

    assert exit_code == 0, out
    assert out.strip().startswith("PASS")


def test_process_stop_override_does_not_change_certification_limit(
    tmp_path, capsys, monkeypatch
):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(scratch, kind="ROLL", model="claude-opus-5-5")
    _bind_seat(scratch)
    _write_context_peak(scratch, 250_000)

    for override in ("123", "bad"):
        monkeypatch.setenv("LAUNCH_SEAT_STOP_TOKENS", override)
        exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
        out = capsys.readouterr().out
        assert exit_code == 0, f"{override}: {out}"
        assert out.strip().startswith("PASS")


def test_4_recorded_peak_over_the_limit_without_handoff_line_fails(
    tmp_path, capsys
):
    """The row's OUTCOME. #324's own peak, hand-written into the ledger with
    the hand-off line stripped — the shape a seat that skipped the hand-off
    leaves behind."""
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="ROLL", model="claude-opus-5", label="CM8-seat"
    )
    _bind_seat(scratch, label="CM8-seat")
    (scratch / "context.tsv").write_text(
        "2026-09-08T02:10:00Z\tlaunch\tCM8-seat\tturns=8\t"
        "context=51284\tpeak=235667\tbound=self\tsession=redacted.jsonl\n"
    )
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL: context hand-off:" in out
    assert "235667" in out
    assert "STOP-AND-HAND-OFF" in out
    # Only check (4) fires; the other three ledgers agree with disk.
    assert "FAIL: spawn ledger:" not in out
    assert "FAIL: review rounds:" not in out
    assert "FAIL: CI cell:" not in out


def test_4_recorded_peak_over_the_limit_with_handoff_line_passes(
    tmp_path, capsys
):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="ROLL", model="claude-opus-5", label="CM8-seat"
    )
    _bind_seat(scratch, label="CM8-seat")
    (scratch / "context.tsv").write_text(
        "2026-09-08T02:10:00Z\tlaunch\tCM8-seat\tturns=8\t"
        "context=51284\tpeak=235667\tbound=self\tsession=redacted.jsonl\n"
        "2026-09-08T02:10:00Z\tSTOP-AND-HAND-OFF\tCM8-seat\tpeak=235667\t"
        "limit=200000\thand off to a continuation seat before the next launch\n"
    )
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 0, out
    assert out.strip().startswith("PASS")


def test_4_recorded_peak_under_the_limit_needs_no_handoff_line(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="ROLL", model="claude-opus-5", label="CO3-builder"
    )
    _bind_seat(scratch, label="CO3-builder")
    (scratch / "context.tsv").write_text(
        "2026-09-08T03:11:00Z\tlaunch\tCO3-builder\tturns=3\t"
        "context=148203\tpeak=148203\tbound=self\tsession=redacted.jsonl\n"
    )
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 0, out
    assert "FAIL: context hand-off" not in out
    assert "context hand-off: bound to CO3-builder (ROLL," in out


def test_4_diet_warn_line_in_context_ledger_is_accepted(tmp_path, capsys):
    """A DIET-WARN line is a recognized record kind in context.tsv (CV7)."""
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="ROLL", model="claude-opus-5", label="CV7-seat"
    )
    _bind_seat(scratch, label="CV7-seat")
    (scratch / "context.tsv").write_text(
        "2026-09-08T03:11:00Z\tlaunch\tCV7-seat\tturns=3\t"
        "context=148203\tpeak=148203\tbound=self\tsession=redacted.jsonl\n"
        "2026-09-08T03:11:00Z\tDIET-WARN\tCV7-seat\tpeak=148203\t"
        "limit=120000\tseat context diet warning: peak crossed 120,000 tokens\n"
    )
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 0, out
    assert out.strip().startswith("PASS")


def test_4_growth_warn_line_in_context_ledger_is_accepted(tmp_path, capsys):
    """A GROWTH-WARN line is a recognized record kind in context.tsv."""
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="ROLL", model="claude-opus-5", label="fill-seat"
    )
    _bind_seat(scratch, label="fill-seat")
    (scratch / "context.tsv").write_text(
        "2026-09-08T03:11:00Z\tlaunch\tfill-seat\tturns=3\t"
        "context=172526\tpeak=172526\tbound=self\tsession=redacted.jsonl\n"
        "2026-09-08T03:11:00Z\tGROWTH-WARN\tfill-seat\ttrigger=rise\t"
        "peak=172526\tsession=redacted.jsonl\tcontext rose\n"
    )
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 0, out
    assert out.strip().startswith("PASS")


def test_4_growth_warn_line_without_a_peak_is_a_defect(tmp_path, capsys):
    """A GROWTH-WARN row cut off before its counter is named, like the others."""
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="ROLL", model="claude-opus-5", label="fill-seat"
    )
    _bind_seat(scratch, label="fill-seat")
    (scratch / "context.tsv").write_text(
        "2026-09-08T03:11:00Z\tlaunch\tfill-seat\tturns=3\t"
        "context=172526\tpeak=172526\tbound=self\tsession=redacted.jsonl\n"
        "2026-09-08T03:11:00Z\tGROWTH-WARN\tfill-seat\ttrigger=rise\n"
    )
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code != 0, out
    assert "GROWTH-WARN record with no readable peak= counter" in out

def test_4_absent_context_ledger_is_not_a_failure(tmp_path, capsys):
    """Compatibility: sittings that predate the helper wrote no context.tsv.
    An absent ledger records no crossing, so this check has nothing to say —
    unlike spawns.tsv, whose absence makes an existing claim unverifiable."""
    scratch, stamp_file = _clean_scratch(tmp_path)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 0, out
    assert "context hand-off" not in out


def test_4_outcome_end_to_end_from_the_redacted_324_fixture(tmp_path, capsys, usage_engine):
    """⊢ runnable, the contract's own acceptance test.

    The redacted #324 transcript (peak 235,667) is installed under a fake
    seat UUID in a scratch HOME's sessions root. The helper runs from an
    unrelated cwd, resolves the explicit UUID, records `bound=match`, and
    writes the ledger. The close rail then certifies that ledger, and refuses
    the same close once the hand-off line is taken out of it.
    """
    fake_home = tmp_path / "fake-home"
    seat_cwd = tmp_path / "seat-cwd"
    seat_cwd.mkdir(parents=True)
    sessions = fake_home / ".omp" / "agent" / "sessions" / "-seat"
    sessions.mkdir(parents=True)
    seat_id = "33333333-3333-4333-8333-333333333333"
    own = sessions / f"2026-09-08T02-00-00-000Z_{seat_id}.jsonl"
    lines = FIXTURE_324.read_text(encoding="utf-8").splitlines()
    head = json.loads(lines[0])
    head["id"] = seat_id
    lines[0] = json.dumps(head)
    own.write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")

    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="ROLL", model="claude-opus-5", label="CM8-seat"
    )
    _bind_seat(scratch, label="CM8-seat", session_id=seat_id)
    launched = subprocess.run(
        [
            sys.executable,
            str(SPAWN_LEDGER_SCRIPT),
            "--scratch",
            str(scratch),
            "--seat-id",
            seat_id,
            "--label",
            "CM8-seat",
        ],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(seat_cwd),
        env={**os.environ, "HOME": str(fake_home)},
    )
    assert launched.returncode == 3, launched.stderr
    assert "STOP-AND-HAND-OFF" in launched.stdout
    ledger = scratch / "context.tsv"
    assert "bound=match" in ledger.read_text(encoding="utf-8")
    assert "peak=235667" in ledger.read_text(encoding="utf-8")

    assert rail.main(
        [
            str(stamp_file),
            "--scratch",
            str(scratch),
            "--transcript",
            str(own),
        ]
    ) == 0
    assert capsys.readouterr().out.strip().startswith("PASS")

    kept = [
        line
        for line in ledger.read_text(encoding="utf-8").splitlines()
        if line.split("\t")[1:2] != ["STOP-AND-HAND-OFF"]
    ]
    ledger.write_text("".join(line + "\n" for line in kept), encoding="utf-8")

    assert rail.main(
        [
            str(stamp_file),
            "--scratch",
            str(scratch),
            "--transcript",
            str(own),
        ]
    ) == 1
    out = capsys.readouterr().out
    assert "FAIL: context hand-off:" in out
    assert "235667" in out


def test_4_handoff_token_inside_a_launch_label_does_not_satisfy_the_rail(
    tmp_path, capsys
):
    """The line has to BE a hand-off record, not merely contain the words.

    `spawn_ledger.py --label` is free text a seat controls; if the rail
    matched the token anywhere on a line, `--label STOP-AND-HAND-OFF` would
    buy certification for a crossing nobody handed off.
    """
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_launch_record(
        scratch, kind="ROLL", model="claude-opus-5", label="STOP-AND-HAND-OFF"
    )
    _bind_seat(scratch, label="STOP-AND-HAND-OFF")
    (scratch / "context.tsv").write_text(
        "2026-09-08T02:10:00Z\tlaunch\tSTOP-AND-HAND-OFF\tturns=8\t"
        "context=51284\tpeak=235667\tbound=self\tsession=redacted.jsonl\n"
    )
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL: context hand-off:" in out
    assert "235667" in out


def test_4_present_but_unusable_ledgers_fail_naming_the_defect(tmp_path, capsys):
    """An ABSENT ledger and a BROKEN one are different facts.

    D2 keeps absent → PASS: closes that predate the helper wrote no ledger. But
    a `context.tsv` that EXISTS and cannot be read as a ledger is a record that
    was tampered with, truncated, or never written properly, and certifying it
    is the fail-open a seat could use to dodge the rail — empty it, garbage it,
    or cut the crossing counter off the end.
    """
    cases = {
        "empty": "",
        "whitespace": "   \n\n",
        "garbage": "not a ledger at all\nrandom bytes\n",
        "counter-free": "2026-09-08T02:10:00Z\tlaunch\tCM8\tturns=8\tsession=x.jsonl\n",
        "truncated": (
            "2026-09-08T02:10:00Z\tlaunch\tCM8\tturns=8\tcontext=51284\t"
            "peak=235667\tbound=self\tsession=x.jsonl\n"
            "2026-09-08T02:11:00Z\tlaunch\tCM8\tturns=9\tcontext=51284\tpea"
        ),
        "unknown-kind": (
            "2026-09-08T02:10:00Z\tnotarecord\tCM8\tturns=8\tcontext=1\tpeak=1\t"
            "session=x.jsonl\n"
        ),
        "one-field": "just-a-timestamp\n",
    }
    for name, text in cases.items():
        scratch, stamp_file = _clean_scratch(tmp_path / name)
        (scratch / "context.tsv").write_text(text)
        exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
        out = capsys.readouterr().out
        assert exit_code == 1, f"{name} certified: {out}"
        assert "FAIL: context hand-off:" in out, f"{name}: {out}"


def test_4_a_truncated_ledger_names_truncation(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    (scratch / "context.tsv").write_text(
        "2026-09-08T02:10:00Z\tlaunch\tCM8\tturns=8\tcontext=51284\tpeak=235667\t"
        "bound=self\tsession=x.jsonl\n"
        "2026-09-08T02:11:00Z\tlaunch\tCM8\tturns=9\tcontext=51284\tpea"
    )
    assert rail.main([str(stamp_file), "--scratch", str(scratch)]) == 1
    out = capsys.readouterr().out
    assert "truncated" in out


def test_4_absent_ledger_still_passes_after_the_present_but_broken_split(
    tmp_path, capsys
):
    """The control for the split above: D2 is unchanged."""
    scratch, stamp_file = _clean_scratch(tmp_path)
    assert not (scratch / "context.tsv").exists()
    assert rail.main([str(stamp_file), "--scratch", str(scratch)]) == 0
    assert "context hand-off" not in capsys.readouterr().out


def test_4_an_unverified_reading_cannot_certify_a_close(tmp_path, capsys):
    """`bound=unverified` means the helper could not show the numbers came
    from the seat's own transcript. A ledger that cannot say which session it
    measured is not evidence that no crossing happened."""
    scratch, stamp_file = _clean_scratch(tmp_path)
    (scratch / "context.tsv").write_text(
        "2026-09-08T02:10:00Z\tlaunch\tCM8-seat\tturns=8\tcontext=900\tpeak=900\t"
        "bound=unverified\tsession=someone-elses.jsonl\n"
    )
    assert rail.main([str(stamp_file), "--scratch", str(scratch)]) == 1
    out = capsys.readouterr().out
    assert "FAIL: context hand-off:" in out
    assert "unverified" in out


def test_4_a_launch_record_with_no_binding_at_all_is_a_defect(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    (scratch / "context.tsv").write_text(
        "2026-09-08T02:10:00Z\tlaunch\tCM8-seat\tturns=8\tcontext=900\tpeak=900\t"
        "session=x.jsonl\n"
    )
    assert rail.main([str(stamp_file), "--scratch", str(scratch)]) == 1
    assert "bound=" in capsys.readouterr().out


def test_4_bound_self_and_bound_match_both_certify(tmp_path, capsys):
    for bound in ("self", "match"):
        scratch, stamp_file = _clean_scratch(tmp_path / bound)
        _write_launch_record(
            scratch, kind="ROLL", model="claude-opus-5", label="CM8-seat"
        )
        _bind_seat(scratch, label="CM8-seat", session_id="x")
        (scratch / "context.tsv").write_text(
            "2026-09-08T02:10:00Z\tlaunch\tCM8-seat\tturns=8\tcontext=900\t"
            f"peak=900\tbound={bound}\tsession=x.jsonl\n"
        )
        assert rail.main([str(stamp_file), "--scratch", str(scratch)]) == 0
        assert capsys.readouterr().out.strip().startswith("PASS")


def test_4_a_context_tsv_that_is_not_a_regular_file_is_unusable(tmp_path, capsys):
    """The reader must refuse every shape the writer refuses.

    `append_ledger` already refuses a symlink or a non-regular file at
    `context.tsv`. Gating the reader on `is_file()` alone read a DIRECTORY (and
    a fifo) as "never written" — the absent branch, which passes by D2 — so a
    rail whose writer refuses a shape its reader silently accepted. Low
    severity on its own (it grants nothing that deleting the file does not),
    but it belongs in the same absent-vs-present-but-unusable split.
    """
    valid = tmp_path / "a-real-ledger.tsv"
    valid.write_text(
        "2026-09-08T02:10:00Z\tlaunch\tCM8\tturns=8\tcontext=900\tpeak=900\t"
        "bound=self\tsession=x.jsonl\n",
        encoding="utf-8",
    )
    shapes = {
        "directory": lambda p: p.mkdir(),
        "symlink-to-a-valid-ledger": lambda p: p.symlink_to(valid),
        "fifo": lambda p: os.mkfifo(p),
    }
    for name, make in shapes.items():
        scratch, stamp_file = _clean_scratch(tmp_path / name)
        make(scratch / "context.tsv")
        exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
        out = capsys.readouterr().out
        assert exit_code == 1, f"{name} certified: {out}"
        assert "FAIL: context hand-off:" in out, f"{name}: {out}"
        assert ("not a regular file" in out or "symlink" in out), f"{name}: {out}"


def test_4_a_missing_context_tsv_is_still_the_absent_branch(tmp_path, capsys):
    """Control for the shape check above: nothing at that path is D2's PASS."""
    scratch, stamp_file = _clean_scratch(tmp_path)
    assert not (scratch / "context.tsv").exists()
    assert rail.main([str(stamp_file), "--scratch", str(scratch)]) == 0
    assert "context hand-off" not in capsys.readouterr().out


# ---------------------------------------------------------------------------
# CX6 (E1, option A): `--harness claude` seats are OMP-session-bound and
# `spawn_ledger.py` does not apply to them. The stamp may instead carry the
# exact literal `spawn ledger: n/a (Claude Code seat)`, which PASSes check
# (1) with no `spawns.tsv` file required. Any other block content — including
# a near-miss of the literal — still goes through the normal
# stamp-total-vs-spawns.tsv-line-count match, unchanged for OMP seats.
# ---------------------------------------------------------------------------

_CLAUDE_SEAT_STAMP = (
    "## Session #400\n"
    "spawn ledger: n/a (Claude Code seat)\n\n"
    "| PR | Row | CI |\n"
    "|---|---|---|\n"
    "| #1 | CX6 | passed |\n"
)


def test_claude_seat_exemption_literal_passes_with_no_spawns_tsv(tmp_path, capsys):
    """CX6/E1(A): the exact literal PASSes even with no spawns.tsv on disk
    at all (not merely an empty one — the OMP-shaped zero-claim FAIL from
    F2 must not fire for a Claude Code seat that never writes the file)."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    assert not (scratch / "spawns.tsv").exists()
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(_CLAUDE_SEAT_STAMP)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.strip().startswith("PASS")
    assert "FAIL:" not in out


def test_claude_seat_exemption_ignores_a_stray_spawns_tsv(tmp_path, capsys):
    """The exemption is a property of the stamp's declared literal, not of
    the scratch dir's contents — a spawns.tsv left over on disk (e.g. from
    an earlier row in the same scratch dir) must not force the normal
    total-vs-count comparison once the literal is present."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("grok -p · CX10\n")
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(_CLAUDE_SEAT_STAMP)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.strip().startswith("PASS")
    assert "FAIL:" not in out


def test_claude_seat_exemption_requires_the_exact_literal(tmp_path, capsys):
    """A near-miss of the literal (missing the parenthetical) is NOT
    exempted and falls through to the normal spawns.tsv path, which FAILs
    on the missing file — proving the acceptance is exact-match, not a
    prefix or fuzzy match on `n/a`."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    stamp = (
        "## Session #400\n"
        "spawn ledger: n/a\n\n"
        "| PR | Row | CI |\n"
        "|---|---|---|\n"
        "| #1 | CX6 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL: spawn ledger:" in out
    assert "spawns.tsv" in out
    assert "absent" in out or "unverifiable" in out


def test_omp_shaped_stamp_still_requires_matching_total(tmp_path, capsys):
    """Control: an OMP-shaped stamp (unrelated to the CX6 literal) is
    unchanged — a mismatched total against spawns.tsv still FAILs."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("l1\nl2\nl3\n")
    stamp = (
        "## Session #400\n"
        "spawn ledger:\n"
        "Total spawns: 1\n\n"
        "| PR | Row | CI |\n"
        "|---|---|---|\n"
        "| #1 | CO3 | passed |\n"
    )
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(stamp)
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL: spawn ledger:" in out
    assert "stamp total 1" in out
    assert "spawns.tsv line count 3" in out


_LATE_DENIAL_ID = "toolu_016ggBCNj6Cq518ceuphLN8H"


def _denial_fixture(tmp_path):
    scratch, stamp_file = _clean_scratch(tmp_path)
    denials = [
        {
            "tool_name": "Bash",
            "tool_use_id": f"toolu_0{i:02d}",
            "timestamp": "2026-10-02T14:40:00Z",
        }
        for i in range(1, 9)
    ]
    denials.append(
        {
            "tool_name": "Bash",
            "tool_use_id": _LATE_DENIAL_ID,
            "timestamp": "2026-10-02T14:41:24Z",
        }
    )
    stamp_file.write_text(
        _MINIMAL_STAMP
        + "permission denials:\n"
        + "\n".join(f"- {entry['tool_use_id']}" for entry in denials[:8])
        + "\n"
    )
    return scratch, stamp_file, denials


def test_denial_fixture_requires_ninth_id(tmp_path, capsys):
    scratch, stamp_file, denials = _denial_fixture(tmp_path)
    (scratch / "permission-denials.json").write_text(json.dumps(denials))

    assert rail.main([str(stamp_file), "--scratch", str(scratch)]) == 1
    assert _LATE_DENIAL_ID in capsys.readouterr().out

    stamp_file.write_text(stamp_file.read_text() + f"- {_LATE_DENIAL_ID}\n")
    assert rail.main([str(stamp_file), "--scratch", str(scratch)]) == 0
    assert "PASS: close records rail clean" in capsys.readouterr().out


def test_denial_with_stated_reason_passes(tmp_path, capsys):
    scratch, stamp_file, denials = _denial_fixture(tmp_path)
    denials[-1]["reason"] = "The requested path was outside the grant."
    (scratch / "permission-denials.json").write_text(json.dumps(denials))

    assert rail.main([str(stamp_file), "--scratch", str(scratch)]) == 0
    assert "PASS: close records rail clean" in capsys.readouterr().out


def test_denial_added_during_final_checks_fails(tmp_path, monkeypatch, capsys):
    scratch, stamp_file, denials = _denial_fixture(tmp_path)
    record = scratch / "permission-denials.json"
    record.write_text(json.dumps(denials[:8]))
    original = rail.check_context_handoff

    def add_late_denial(*args, **kwargs):
        record.write_text(json.dumps(denials))
        return original(*args, **kwargs)

    monkeypatch.setattr(rail, "check_context_handoff", add_late_denial)
    assert rail.main([str(stamp_file), "--scratch", str(scratch)]) == 1
    assert _LATE_DENIAL_ID in capsys.readouterr().out


def test_live_transcript_denials_require_coverage(tmp_path):
    scratch, _ = _clean_scratch(tmp_path)
    transcript = FIXTURES / "live_denials.jsonl"
    passed, messages = rail.check_close_records_rail(
        _MINIMAL_STAMP + "toolu_001\n", scratch, transcript=transcript, headless=True
    )
    assert not passed
    assert "toolu_002" in " ".join(messages)
    assert "toolu_005" in " ".join(messages), "hook error denial must be covered"
    assert "toolu_006" in " ".join(messages), "rejected tool use must be covered"
    passed, messages = rail.check_close_records_rail(
        _MINIMAL_STAMP + "toolu_001 toolu_002 toolu_005 toolu_006\n", scratch,
        transcript=transcript, headless=True,
    )
    assert passed, messages


def test_headless_absent_sources_fail_attended_passes(tmp_path):
    scratch, _ = _clean_scratch(tmp_path)
    passed, messages = rail.check_close_records_rail(
        _MINIMAL_STAMP, scratch, headless=True
    )
    assert not passed
    assert "no readable transcript or denial record" in " ".join(messages)
    passed, messages = rail.check_close_records_rail(_MINIMAL_STAMP, scratch)
    assert passed, messages


def test_headless_unreadable_transcript_fails(tmp_path):
    scratch, _ = _clean_scratch(tmp_path)
    passed, messages = rail.check_close_records_rail(
        _MINIMAL_STAMP, scratch, transcript=scratch / "missing.jsonl", headless=True
    )
    assert not passed
    assert "is not a regular file" in " ".join(messages)


def test_denial_id_requires_whole_boundary(tmp_path):
    (tmp_path / "permission-denials.json").write_text(
        json.dumps([{"tool_use_id": "toolu_001"}])
    )
    assert "toolu_001" in " ".join(
        rail.check_permission_denials("toolu_0010", tmp_path)
    )


def test_malformed_denial_json_fails(tmp_path):
    (tmp_path / "permission-denials.json").write_text("{broken")
    assert "cannot read" in " ".join(rail.check_permission_denials("", tmp_path))


def test_non_list_denial_record_fails(tmp_path):
    (tmp_path / "permission-denials.json").write_text("{}")
    assert "must contain a JSON array" in " ".join(
        rail.check_permission_denials("", tmp_path)
    )


def test_denial_without_tool_id_fails(tmp_path):
    (tmp_path / "permission-denials.json").write_text("[{}]")
    assert "entry 1 has no tool_use_id" in " ".join(
        rail.check_permission_denials("", tmp_path)
    )


def test_whitespace_reason_does_not_cover_denial(tmp_path):
    (tmp_path / "permission-denials.json").write_text(
        json.dumps([{"tool_use_id": "toolu_001", "reason": "  \t "}])
    )
    assert "toolu_001" in " ".join(rail.check_permission_denials("", tmp_path))


def test_count_spawns_tsv_counts_old_and_new_rows_alike(tmp_path):
    (tmp_path / "spawns.tsv").write_text(
        "ts\ta\tm\tkind=x\t-\n"
        "ts\tb\tm\tkind=x\t-\texit=0\tparent=0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d\n"
        "ts\tc\tm\tkind=x\tagent=t\tparent=0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d\tchild=abc\n",
        encoding="utf-8",
    )
    assert rail.count_spawns_tsv(tmp_path) == 3


# ---------------------------------------------------------------------------
# EOR22: a context ledger binds to its launch only through the measured
# session id — context.tsv `session=` → the lifecycle `watch` row recording it
# → the last `launch` row for that row's label before it → the `launched`
# launch-ledger row with the same (harness, cwd, workspace, pid). A worktree
# basename or a context label never binds. Test names carry the design
# matrix's case ids.
# ---------------------------------------------------------------------------

import types  # noqa: E402

import pytest  # noqa: E402

_WT = "/work/wt"


def _rail_out(capsys, stamp_file, scratch, *extra):
    exit_code = rail.main([str(stamp_file), "--scratch", str(scratch), *extra])
    return exit_code, capsys.readouterr().out


def _bound_note(label, kind, harness, model, workspace, pid, session):
    return (
        f"context hand-off: bound to {label} ({kind}, {harness}, {model}; "
        f"{workspace}, pid {pid}) via session {session}"
    )


def _unbound_text(step):
    return f"no successful launch record is bound to this context ledger: {step}"


def _seat_a1(
    tmp_path,
    *,
    kind="CLOSE",
    model="claude-opus-5-5",
    harness="claude",
    peak=320_000,
    session="s1.jsonl",
    status="launched",
    watch_scratch=None,
):
    """Matrix A1: one seat launched into a worktree not named after it."""
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_usage_transcript(scratch / "s1.jsonl", "2026-09-29T12:05:00Z")
    _write_launch_record(
        scratch,
        kind=kind,
        model=model,
        harness=harness,
        label="a",
        cwd=_WT,
        status=status,
    )
    _write_lifecycle_launch(scratch, label="a", harness=harness, cwd=_WT)
    _write_lifecycle_watch(
        scratch,
        label="a",
        session_id="s1",
        harness=harness,
        cwd=_WT,
        watch_scratch=scratch if watch_scratch is None else watch_scratch,
    )
    _write_context_peak(scratch, peak, label="a", session=session)
    return scratch, stamp_file


def _write_ready(scratch, session_id, watch_scratch, *, fields=5):
    values = ["4343", session_id, str(watch_scratch), "16777220", "99"][:fields]
    (scratch / "watcher.ready").write_text(
        "\t".join(values) + "\n", encoding="utf-8"
    )


def _rewrite_line(path, number, transform):
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[number - 1] = transform(lines[number - 1])
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


A1_NOTE = _bound_note(
    "a", "CLOSE", "claude", "claude-opus-5-5", "workspace:42", "4242", "s1"
)


# --- A. the binding chain, one seat -----------------------------------------


def test_a1_close_seat_binds_its_own_launch_through_the_session(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 0, out
    assert out.startswith("PASS")
    assert A1_NOTE in out


def test_a2_roll_seat_is_priced_by_its_launched_record(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path, kind="ROLL")
    # A later row for the same launch that is not `launched` never answers.
    _write_launch_record(
        scratch,
        kind="ROLL",
        model="-",
        label="a",
        cwd=_WT,
        status="launch_refused",
        append=True,
    )

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert "peak of 320000 tokens (over 300000)" in out
    assert _bound_note(
        "a", "ROLL", "claude", "claude-opus-5-5", "workspace:42", "4242", "s1"
    ) in out


def test_a3_omp_seat_binds_its_omp_record_not_a_claude_row_on_the_same_launch(
    tmp_path, capsys, monkeypatch, usage_engine
):
    monkeypatch.setenv("LAUNCH_SEAT_OMP_CATALOG", str(OMP_CATALOG_EXTENDED))
    scratch, stamp_file = _seat_a1(
        tmp_path, kind="ROLL", model="openai-codex/gpt-5.6-sol", harness="omp"
    )
    _write_launch_record(
        scratch, kind="ROLL", model="claude-opus-5", label="a", cwd=_WT, append=True
    )

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert "peak of 320000 tokens (over 300000)" in out
    assert _bound_note(
        "a", "ROLL", "omp", "openai-codex/gpt-5.6-sol", "workspace:42", "4242", "s1"
    ) in out


def test_a4_d6_prefixed_session_file_binds_and_matches_watcher_ready(
    tmp_path, capsys
):
    scratch, stamp_file = _seat_a1(tmp_path, session="agent_s1.jsonl")
    _write_usage_transcript(scratch / "agent_s1.jsonl", "2026-09-29T12:05:00Z")

    exit_code, out = _rail_out(capsys, stamp_file, scratch)
    assert exit_code == 0, out
    assert A1_NOTE in out

    _write_ready(scratch, "s1", scratch)
    exit_code, out = _rail_out(capsys, stamp_file, scratch)
    assert exit_code == 0, out
    assert "watcher.ready" not in out


def test_a5_d8_absolute_session_path_binds_by_its_basename(tmp_path, capsys):
    transcript = tmp_path / "scratch" / "s1.jsonl"
    scratch, stamp_file = _seat_a1(tmp_path, session=str(transcript))

    exit_code, out = _rail_out(capsys, stamp_file, scratch)
    assert exit_code == 0, out
    assert f"context coverage: {transcript} ends" in out
    assert A1_NOTE in out

    _write_ready(scratch, "s1", scratch)
    exit_code, out = _rail_out(capsys, stamp_file, scratch)
    assert exit_code == 0, out
    assert "watcher.ready" not in out


def _parent_seat(tmp_path):
    """A1 with the launch metadata one directory up, as the launcher lays it."""
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_usage_transcript(scratch / "s1.jsonl", "2026-09-29T12:05:00Z")
    _write_launch_record(
        tmp_path, kind="CLOSE", model="claude-opus-5-5", label="a", cwd=_WT
    )
    _bind_seat(tmp_path, scratch, label="a", session_id="s1", cwd=_WT)
    _write_context_peak(scratch, 320_000, label="a", session="s1.jsonl")
    return scratch, stamp_file


def test_a6_launch_metadata_in_the_parent_binds(tmp_path, capsys):
    scratch, stamp_file = _parent_seat(tmp_path)

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 0, out
    assert f"launch metadata: {tmp_path}\n" in out
    assert A1_NOTE in out


def test_a7_explicit_launch_scratch_wins_over_a_decoy_beside_the_scratch(
    tmp_path, capsys
):
    scratch, stamp_file = _parent_seat(tmp_path)
    _write_launch_record(
        scratch, kind="ROLL", model="claude-opus-5", label="a", cwd=_WT
    )
    _bind_seat(scratch, label="a", session_id="s1", cwd=_WT)

    # Control: the decoy is what the rail reads when nothing selects the parent.
    exit_code, out = _rail_out(capsys, stamp_file, scratch)
    assert exit_code == 1
    assert "peak of 320000 tokens (over 200000)" in out

    exit_code, out = _rail_out(
        capsys, stamp_file, scratch, "--launch-scratch", str(tmp_path)
    )
    assert exit_code == 0, out
    assert f"launch metadata: {tmp_path}\n" in out
    assert A1_NOTE in out


def _seat_a8(tmp_path):
    """A relaunch: the first launch was refused, the second launched."""
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_usage_transcript(scratch / "s1.jsonl", "2026-09-29T12:05:00Z")
    _write_launch_record(
        scratch,
        kind="CLOSE",
        model="claude-opus-5-5",
        label="a",
        cwd=_WT,
        workspace="workspace:41",
        pid="4000",
        status="launch_refused",
    )
    _write_launch_record(
        scratch, kind="CLOSE", model="claude-opus-5-5", label="a", cwd=_WT, append=True
    )
    _write_lifecycle_launch(
        scratch, label="a", cwd=_WT, workspace="workspace:41", pid="4000"
    )
    _write_lifecycle_launch(scratch, label="a", cwd=_WT)
    _write_lifecycle_watch(
        scratch, label="a", session_id="s1", cwd=_WT, watch_scratch=scratch
    )
    _write_context_peak(scratch, 320_000, label="a", session="s1.jsonl")
    return scratch, stamp_file


def test_a8_relaunch_binds_the_last_launch_row_before_the_watch_row(
    tmp_path, capsys
):
    scratch, stamp_file = _seat_a8(tmp_path)

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 0, out
    assert A1_NOTE in out


def test_a9_a_rearmed_watcher_for_one_label_binds_once(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    _write_lifecycle_watch(
        scratch, label="a", session_id="s1", cwd=_WT, watch_scratch=scratch
    )

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 0, out
    assert out.count("context hand-off: bound to") == 1
    assert A1_NOTE in out


def test_a10_a_later_status_row_for_the_launch_does_not_unbind_it(
    tmp_path, capsys
):
    scratch, stamp_file = _seat_a1(tmp_path)
    _write_launch_record(
        scratch,
        kind="CLOSE",
        model="claude-opus-5-5",
        label="a",
        cwd=_WT,
        status="watch_unarmed_unverified",
        append=True,
    )

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 0, out
    assert A1_NOTE in out


def test_a11_an_eleven_field_launch_record_binds(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    _rewrite_line(
        scratch / "launch-ledger.tsv", 1, lambda line: "\t".join(line.split("\t")[:11])
    )

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 0, out
    assert A1_NOTE in out


def test_a12_c4_a_launch_row_after_the_watch_row_does_not_bind(tmp_path, capsys):
    scratch, stamp_file = _clean_scratch(tmp_path)
    _write_usage_transcript(scratch / "s1.jsonl", "2026-09-29T12:05:00Z")
    _write_launch_record(
        scratch, kind="CLOSE", model="claude-opus-5-5", label="a", cwd=_WT
    )
    _write_lifecycle_watch(
        scratch, label="a", session_id="s1", cwd=_WT, watch_scratch=scratch
    )
    _write_lifecycle_launch(scratch, label="a", cwd=_WT)
    _write_context_peak(scratch, 320_000, label="a", session="s1.jsonl")

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert _unbound_text("no launch row for a precedes its watch row") in out


# --- B. two seats launched into one worktree --------------------------------


def _two_seats(
    tmp_path,
    *,
    a_kind="CLOSE",
    a_model="claude-opus-5-5",
    a_peak=120_000,
    b_model="claude-opus-5",
    b_workspace="workspace:67",
    b_pid="19074",
    third=False,
):
    """Seats close-19 and close-19b, both launched into `/work/close-19`."""
    parent = tmp_path / "roll"
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(_MINIMAL_STAMP)
    cwd = "/work/close-19"
    scratches = {}
    for label, session_id, peak in (
        ("close-19", "sA", a_peak),
        ("close-19b", "sB", 120_000),
    ):
        scratch = parent / f"watch-{label}"
        scratch.mkdir(parents=True)
        (scratch / "spawns.tsv").write_text("omp -p · CO3\n")
        _write_usage_transcript(
            scratch / f"{session_id}.jsonl", "2026-09-29T12:05:00Z"
        )
        _write_context_peak(scratch, peak, label=label, session=f"{session_id}.jsonl")
        scratches[label] = scratch
    _write_launch_record(
        parent,
        kind=a_kind,
        model=a_model,
        label="close-19",
        cwd=cwd,
        workspace="workspace:66",
        pid="73386",
    )
    _bind_seat(
        parent,
        scratches["close-19"],
        label="close-19",
        session_id="sA",
        cwd=cwd,
        workspace="workspace:66",
        pid="73386",
    )
    _write_launch_record(
        parent,
        kind="CLOSE",
        model=b_model,
        label="close-19b",
        cwd=cwd,
        workspace=b_workspace,
        pid=b_pid,
        append=True,
    )
    _bind_seat(
        parent,
        scratches["close-19b"],
        label="close-19b",
        session_id="sB",
        cwd=cwd,
        workspace=b_workspace,
        pid=b_pid,
    )
    if third:
        _write_launch_record(
            parent,
            kind="CLOSE",
            model="claude-sonnet-5-5",
            label="close-19c",
            cwd=cwd,
            workspace="workspace:68",
            pid="5555",
            append=True,
        )
        _write_lifecycle_launch(
            parent, label="close-19c", cwd=cwd, workspace="workspace:68", pid="5555"
        )
    return parent, scratches["close-19"], scratches["close-19b"], stamp_file


def test_b1_the_newer_seat_binds_its_own_record(tmp_path, capsys):
    _, _, scratch_b, stamp_file = _two_seats(tmp_path)

    exit_code, out = _rail_out(capsys, stamp_file, scratch_b)

    assert exit_code == 0, out
    assert "model None" not in out
    assert _bound_note(
        "close-19b", "CLOSE", "claude", "claude-opus-5", "workspace:67", "19074", "sB"
    ) in out


def test_b2_the_older_seat_binds_its_own_pid_when_the_workspace_is_shared(
    tmp_path, capsys
):
    _, scratch_a, _, stamp_file = _two_seats(tmp_path, b_workspace="workspace:66")

    exit_code, out = _rail_out(capsys, stamp_file, scratch_a)

    assert exit_code == 0, out
    assert _bound_note(
        "close-19", "CLOSE", "claude", "claude-opus-5-5", "workspace:66", "73386", "sA"
    ) in out


def test_b3_same_model_seats_are_told_apart_by_workspace_and_pid(
    tmp_path, capsys
):
    parent, scratch_a, _, stamp_file = _two_seats(
        tmp_path, b_model="claude-opus-5-5", b_pid="73386"
    )

    exit_code, out = _rail_out(capsys, stamp_file, scratch_a)

    assert exit_code == 0, out
    assert _bound_note(
        "close-19", "CLOSE", "claude", "claude-opus-5-5", "workspace:66", "73386", "sA"
    ) in out
    binding = rail._bind_launch(scratch_a, parent, rail.read_context_ledger(scratch_a))
    assert isinstance(binding, rail.LaunchBinding), binding
    assert (binding.label, binding.workspace, binding.pid) == (
        "close-19",
        "workspace:66",
        "73386",
    )


def test_shared_worktree_seats_bind_to_their_own_launch(tmp_path, capsys):
    """Matrix B4 (replaces the old newest-basename-wins test).

    The ROLL seat's worktree is named after it, and a newer CLOSE seat shares
    that worktree. Binding by basename priced the ROLL seat's 320k peak by the
    CLOSE record and passed it as self-contained.
    """
    _, scratch_a, _, stamp_file = _two_seats(tmp_path, a_kind="ROLL", a_peak=320_000)

    exit_code, out = _rail_out(capsys, stamp_file, scratch_a)

    assert exit_code == 1
    assert "peak of 320000 tokens (over 300000)" in out
    assert _bound_note(
        "close-19", "ROLL", "claude", "claude-opus-5-5", "workspace:66", "73386", "sA"
    ) in out


def test_b5_both_seats_on_one_worktree_each_bind_their_own_record(
    tmp_path, capsys
):
    _, scratch_a, scratch_b, stamp_file = _two_seats(tmp_path)

    exit_a, out_a = _rail_out(capsys, stamp_file, scratch_a)
    exit_b, out_b = _rail_out(capsys, stamp_file, scratch_b)

    assert (exit_a, exit_b) == (0, 0), out_a + out_b
    assert _bound_note(
        "close-19", "CLOSE", "claude", "claude-opus-5-5", "workspace:66", "73386", "sA"
    ) in out_a
    assert _bound_note(
        "close-19b", "CLOSE", "claude", "claude-opus-5", "workspace:67", "19074", "sB"
    ) in out_b


def test_b6_a_later_third_launch_into_the_worktree_never_answers(
    tmp_path, capsys
):
    _, scratch_a, _, stamp_file = _two_seats(tmp_path, third=True)

    exit_code, out = _rail_out(capsys, stamp_file, scratch_a)

    assert exit_code == 0, out
    assert "close-19c" not in out
    assert _bound_note(
        "close-19", "CLOSE", "claude", "claude-opus-5-5", "workspace:66", "73386", "sA"
    ) in out


# --- C. every step that does not bind FAILs by name -------------------------


def test_c1_a_context_ledger_with_no_session_fails(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    (scratch / "context.tsv").write_text(
        "2026-09-29T12:01:00Z\tlaunch\ta\tturns=8\tcontext=320000\t"
        "peak=320000\tbound=self\n"
    )

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert _unbound_text("context.tsv records no session") in out


def test_c2_no_lifecycle_file_fails_naming_the_watch_row(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    (scratch / "seat-lifecycle.tsv").unlink()

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert _unbound_text("no seat-lifecycle watch row records session s1") in out


def test_c5_no_launch_ledger_fails_naming_it(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    (scratch / "launch-ledger.tsv").unlink()

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert _unbound_text("launch-ledger.tsv is unreadable") in out
    assert "Traceback" not in out


_A1_IDENTITY = "('claude', '/work/wt', 'workspace:42', '4242')"


def test_c6_a_launch_with_no_launched_record_fails_naming_its_identity(
    tmp_path, capsys
):
    scratch, stamp_file = _seat_a1(tmp_path, status="refused")

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert _unbound_text(
        f"no launched launch-ledger row has identity {_A1_IDENTITY}"
    ) in out
    assert "Traceback" not in out


@pytest.mark.parametrize(
    "field, value",
    [
        ("pid", "9999"),  # C7a
        ("workspace", "workspace:43"),  # C7b
        ("cwd", "/work/other"),  # C7c
        ("harness", "omp"),  # C7d
    ],
)
def test_c7_each_identity_field_must_match(tmp_path, capsys, field, value):
    scratch, stamp_file = _seat_a1(tmp_path)
    record = {"cwd": _WT, "workspace": "workspace:42", "pid": "4242", "harness": "claude"}
    record[field] = value
    _write_launch_record(
        scratch, kind="CLOSE", model="claude-opus-5-5", label="a", **record
    )

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert _unbound_text(
        f"no launched launch-ledger row has identity {_A1_IDENTITY}"
    ) in out


@pytest.mark.parametrize("kind", ["CLOSE", "ROLL"])
@pytest.mark.parametrize("model", ["-", ""])
def test_c8b_a_blank_model_fails_for_every_kind(tmp_path, capsys, kind, model):
    scratch, stamp_file = _seat_a1(tmp_path, kind=kind, model=model)

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1, out
    assert (
        "FAIL: context hand-off: cannot resolve the context window for model "
        "None on harness 'claude' (the launch record carries no model)"
    ) in out
    assert _bound_note("a", kind, "claude", "-", "workspace:42", "4242", "s1") in out


def test_c8c_a_close_seat_with_a_real_model_still_passes(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path, kind="CLOSE", model="claude-opus-5-5")

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 0, out
    assert out.startswith("PASS")
    assert A1_NOTE in out
    assert "carries no model" not in out


def test_c8_a_bound_record_with_no_model_fails_naming_it(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path, kind="ROLL", model="-")

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert (
        "cannot resolve the context window for model None on harness 'claude' "
        "(the launch record carries no model)"
    ) in out


def test_c9_two_measured_sessions_fail_unbound(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    _write_context_peak(scratch, 60_000, label="b", session="s2.jsonl", append=True)

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert _unbound_text(
        "context.tsv records more than one session (s1.jsonl, s2.jsonl)"
    ) in out


def test_c9b_many_measured_sessions_list_three_basenames_then_a_count(
    tmp_path, capsys
):
    scratch, stamp_file = _seat_a1(tmp_path, session="s5.jsonl")
    for session in ("/abs/path/s3.jsonl", "s1.jsonl", "s4.jsonl", "s2.jsonl"):
        _write_context_peak(
            scratch, 60_000, label="b", session=session, append=True
        )

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert _unbound_text(
        "context.tsv records more than one session "
        "(s1.jsonl, s2.jsonl, s3.jsonl, +2 more)"
    ) in out


def test_c10_watch_rows_naming_two_labels_for_one_session_fail(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    _write_lifecycle_watch(
        scratch, label="b", session_id="s1", cwd=_WT, watch_scratch=scratch
    )

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert _unbound_text("watch rows for session s1 name two labels (a, b)") in out


def test_c11_a_watch_row_naming_another_scratch_fails(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path, watch_scratch="/tmp/elsewhere")

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert (
        "FAIL: context hand-off: the watch row for session s1 names scratch "
        "/tmp/elsewhere, not this scratch"
    ) in out


def test_c12_a_bypassed_watcher_leaves_nothing_to_bind(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    lifecycle = scratch / "seat-lifecycle.tsv"
    _rewrite_line(lifecycle, 2, lambda line: line.replace("\twatch\t", "\twatch-bypass\t"))
    (scratch / "context.tsv").write_text(
        (scratch / "context.tsv").read_text().replace("bound=self", "bound=match")
    )

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert _unbound_text("no seat-lifecycle watch row records session s1") in out


def test_c14_a_session_that_only_ends_with_the_id_does_not_match(
    tmp_path, capsys
):
    scratch, stamp_file = _seat_a1(tmp_path, session="xs1.jsonl")
    _write_usage_transcript(scratch / "xs1.jsonl", "2026-09-29T12:05:00Z")

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert _unbound_text("no seat-lifecycle watch row records session xs1") in out


def test_c15_a_symlinked_lifecycle_file_fails_unreadable(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    lifecycle = scratch / "seat-lifecycle.tsv"
    real = tmp_path / "real-lifecycle.tsv"
    lifecycle.rename(real)
    lifecycle.symlink_to(real)

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert (
        "FAIL: context hand-off: seat-lifecycle.tsv is unreadable "
        "(not a regular file)"
    ) in out
    assert "Traceback" not in out


@pytest.mark.parametrize("name", ["seat-lifecycle.tsv", "launch-ledger.tsv"])
def test_c16_a_launch_metadata_directory_fails_unreadable(tmp_path, capsys, name):
    scratch, stamp_file = _seat_a1(tmp_path)
    (scratch / name).unlink()
    (scratch / name).mkdir()

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert f"FAIL: context hand-off: {name} is unreadable (not a regular file)" in out
    assert "Traceback" not in out


def test_c16_a_lifecycle_fifo_fails_unreadable_without_blocking(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    (scratch / "seat-lifecycle.tsv").unlink()
    os.mkfifo(scratch / "seat-lifecycle.tsv")

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert (
        "FAIL: context hand-off: seat-lifecycle.tsv is unreadable "
        "(not a regular file)"
    ) in out


def test_c17_a_truncated_watch_row_fails_malformed(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    _rewrite_line(
        scratch / "seat-lifecycle.tsv", 2, lambda line: "\t".join(line.split("\t")[:8])
    )

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert "FAIL: context hand-off: seat-lifecycle.tsv line 2 is malformed (8 fields)" in out
    assert "Traceback" not in out


def test_c18_a_truncated_launch_row_fails_malformed_not_binding_an_earlier_one(
    tmp_path, capsys
):
    scratch, stamp_file = _seat_a8(tmp_path)
    _rewrite_line(
        scratch / "seat-lifecycle.tsv", 2, lambda line: "\t".join(line.split("\t")[:7])
    )

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert "FAIL: context hand-off: seat-lifecycle.tsv line 2 is malformed (7 fields)" in out


def test_c19_a_launch_ledger_row_of_another_width_fails_malformed(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    with (scratch / "launch-ledger.tsv").open("a") as ledger:
        ledger.write("\t".join(["x"] * 10) + "\n")

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert "FAIL: context hand-off: launch-ledger.tsv line 2 is malformed (10 fields)" in out


def test_c20_an_unreadable_lifecycle_file_fails_naming_why(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    lifecycle = scratch / "seat-lifecycle.tsv"
    lifecycle.chmod(0)
    try:
        exit_code, out = _rail_out(capsys, stamp_file, scratch)
    finally:
        lifecycle.chmod(0o644)

    assert exit_code == 1
    assert (
        "FAIL: context hand-off: seat-lifecycle.tsv is unreadable "
        "(Permission denied)"
    ) in out
    assert "Traceback" not in out


# --- D. watcher.ready corroborates, never binds -----------------------------


def test_d1_a_matching_watcher_ready_passes_silently(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    _write_ready(scratch, "s1", scratch)

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 0, out
    assert "watcher.ready" not in out
    assert A1_NOTE in out


def test_d2_watcher_ready_naming_another_session_fails(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    _write_ready(scratch, "s9", scratch)

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert (
        f"FAIL: context hand-off: watcher.ready names session s9 / scratch "
        f"{scratch}, not the measured session s1 / this scratch"
    ) in out


def test_d3_watcher_ready_naming_another_scratch_fails_compared_resolved(
    tmp_path, capsys
):
    scratch, stamp_file = _seat_a1(tmp_path)
    _write_ready(scratch, "s1", "/tmp/other")
    exit_code, out = _rail_out(capsys, stamp_file, scratch)
    assert exit_code == 1
    assert "watcher.ready names session s1 / scratch /tmp/other, not the measured" in out

    # The same scratch reached through a symlink is this scratch.
    _write_ready(scratch, "s1", scratch)
    link = tmp_path / "scratch-link"
    link.symlink_to(scratch)
    exit_code, out = _rail_out(capsys, stamp_file, link)
    assert exit_code == 0, out
    assert "watcher.ready" not in out


def test_d4_an_absent_watcher_ready_is_a_note(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 0, out
    assert "watcher.ready absent; bound through seat-lifecycle.tsv alone" in out


def test_d5_a_watcher_ready_directory_or_one_field_file_fails_unreadable(
    tmp_path, capsys
):
    scratch, stamp_file = _seat_a1(tmp_path)
    (scratch / "watcher.ready").mkdir()
    exit_code, out = _rail_out(capsys, stamp_file, scratch)
    assert exit_code == 1
    assert "FAIL: context hand-off: watcher.ready is unreadable (not a regular file)" in out
    assert "Traceback" not in out

    (scratch / "watcher.ready").rmdir()
    (scratch / "watcher.ready").write_text("4343\n")
    exit_code, out = _rail_out(capsys, stamp_file, scratch)
    assert exit_code == 1
    assert "FAIL: context hand-off: watcher.ready is unreadable (1 fields)" in out
    assert "Traceback" not in out


def test_d7_a_relative_scratch_matches_watcher_ready(tmp_path, capsys, monkeypatch):
    scratch, stamp_file = _seat_a1(tmp_path)
    _write_ready(scratch, "s1", scratch)
    monkeypatch.chdir(tmp_path)

    exit_code, out = _rail_out(capsys, stamp_file, Path("scratch"))

    assert exit_code == 0, out
    assert "watcher.ready" not in out


def test_d9_a_four_field_watcher_ready_fails_unreadable(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    _write_ready(scratch, "s1", scratch, fields=4)

    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 1
    assert "FAIL: context hand-off: watcher.ready is unreadable (4 fields)" in out


# --- E. the transcript resolves through the bound watch row -----------------


def test_e1_claude_transcript_resolves_through_the_bound_watch_row(
    tmp_path, capsys, monkeypatch
):
    scratch, stamp_file = _seat_a1(tmp_path)
    (scratch / "s1.jsonl").unlink()
    # A watch row for another session and cwd, written last.
    _bind_seat(scratch, label="decoy", session_id="other", cwd="/work/decoy")
    transcript = tmp_path / "resolved.jsonl"
    _write_usage_transcript(transcript, "2026-09-29T12:05:00Z")
    calls = []

    def resolve(*, session_id, cwd, **_):
        calls.append((session_id, cwd))
        return types.SimpleNamespace(path=transcript, close=lambda: None)

    monkeypatch.setattr(rail.spawn_ledger, "resolve_claude_transcript", resolve)
    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 0, out
    assert calls == [("s1", Path(_WT))]
    assert f"context coverage: {transcript} ends" in out


def test_e2_omp_transcript_resolves_the_bound_session(tmp_path, capsys, monkeypatch):
    scratch, stamp_file = _seat_a1(tmp_path, harness="omp", model="openai-codex/gpt-5.6-sol")
    (scratch / "s1.jsonl").unlink()
    transcript = tmp_path / "resolved.jsonl"
    _write_usage_transcript(transcript, "2026-09-29T12:05:00Z")
    calls = []

    def resolve(session_id, sessions_dir=None):
        calls.append(session_id)
        return transcript

    monkeypatch.setattr(rail.spawn_ledger, "resolve_omp_transcript", resolve)
    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 0, out
    assert calls == ["s1"]


def test_e3_an_explicit_transcript_still_wins(tmp_path, capsys):
    scratch, stamp_file = _seat_a1(tmp_path)
    explicit = tmp_path / "explicit.jsonl"
    _write_usage_transcript(explicit, "2026-09-29T13:10:00Z")

    exit_code, out = _rail_out(
        capsys, stamp_file, scratch, "--transcript", str(explicit)
    )

    assert exit_code == 1
    assert "FAIL: context coverage: 69-minute unwatched gap" in out
    assert A1_NOTE in out


def test_e4_a_session_file_beside_the_scratch_wins_over_the_resolver(
    tmp_path, capsys, monkeypatch
):
    scratch, stamp_file = _seat_a1(tmp_path)

    def resolve(**_):
        raise AssertionError("the resolver must not run")

    monkeypatch.setattr(rail.spawn_ledger, "resolve_claude_transcript", resolve)
    exit_code, out = _rail_out(capsys, stamp_file, scratch)

    assert exit_code == 0, out


@pytest.fixture
def usage_engine(tmp_path, monkeypatch):
    """Declare a pinned adapter only for tests that consume OMP context."""
    root = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(root / "scripts/tests"))
    from test_lane_engine_identity import real_engine

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    for key in tuple(os.environ):
        if key.startswith("GIT_") and key not in {"GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL"}:
            monkeypatch.delenv(key)
    return real_engine.__wrapped__(tmp_path, None)
