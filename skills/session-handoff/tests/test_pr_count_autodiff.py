"""PR-count prose auto-diff — the close-time check that a close's own
printed PR-total prose agrees with its own per-item outcome table
(NY-29(c); the session #221 incident this row closes).

Seams under test:

  extract_prose_pr_total(prose)      the "<N> PRs in/across <M> repos"
                                      headline-claim parse seam
  table_pr_total(records)            the real, distinct-PR-counted seam
  check_pr_count_autodiff(...)       accounting seam (pass/violate)
  _records_from_json(payload)        CLI JSON-parse seam
  _main(argv)                        CLI seam, wired the same way as
                                      `draft_review_gate.py`'s

The two fixtures this row's own OUTCOME requires:

  (a) a stamp whose prose total matches its table count -> passes
  (b) the #221 shape itself, replayed: prose claims "15 PRs in 4 repos"
      while the real per-item table (correctly counted) holds 16 distinct
      PRs (the claude-toolkit undercount: 6 named, 7 actually merged) ->
      STOPs, naming both numbers

Plus adjacent regression fixtures: a bundled/multi-row PR shared by two
rows counts once, not twice; "in" vs "across" wording and a "draft PRs"
qualifier all parse; a stamp with no PR-total claim at all passes
trivially (nothing to contradict); a claim against zero real PRs fails
naming 0; the CLI reads both a file argument and stdin, exiting 0/1 to
match.

This module never calls `gh` and no test here makes a live call — every
record is caller-assembled from already-known session data, per this
row's own Decision-authority rail.
"""

from __future__ import annotations

import json

import pr_count_autodiff as pca


# ---------------------------------------------------------------------------
# (a) prose total matches the table's real count -> passes
# ---------------------------------------------------------------------------


def test_a_matching_prose_and_table_passes():
    prose = (
        "8/8 buildable rows built + reviewed and landed at recommend rung "
        "across 7 PRs in 3 repos (serotine ×4, claude-toolkit ×2 carrying "
        "3 rows, investing_companion ×1)."
    )
    records = [
        pca.LedgerItemRecord("BP1", "DONE", ("serotine#210",)),
        pca.LedgerItemRecord("BP2", "DONE", ("serotine#211",)),
        pca.LedgerItemRecord("BP3", "DONE", ("serotine#212",)),
        pca.LedgerItemRecord("BP4", "DONE", ("serotine#213",)),
        # a bundled PR: two rows, one PR — the "carrying 3 rows" shape.
        pca.LedgerItemRecord("BP8", "DONE", ("claude-toolkit#300",)),
        pca.LedgerItemRecord("BP9", "DONE", ("claude-toolkit#300",)),
        pca.LedgerItemRecord("BP10", "DONE", ("claude-toolkit#301",)),
        pca.LedgerItemRecord("BP7", "DONE", ("investing_companion#88",)),
    ]
    result = pca.check_pr_count_autodiff(prose, records)
    assert result.passed is True
    assert result.prose_total == 7
    assert result.table_total == 7
    assert result.message is None


def test_later_conflicting_claim_fails_naming_that_claim():
    records = [pca.LedgerItemRecord("A", "DONE", ("repo#1", "repo#2"))]
    result = pca.check_pr_count_autodiff("2 PRs in 1 repo. 3 PRs in 1 repo.", records)
    assert result.passed is False
    assert result.prose_total == 3
    assert result.table_total == 2
    assert "prose claims 3 PRs" in result.message


def test_earlier_conflicting_claim_fails_naming_that_claim():
    records = [pca.LedgerItemRecord("A", "DONE", ("repo#1", "repo#2"))]
    result = pca.check_pr_count_autodiff("3 PRs in 1 repo. 2 PRs in 1 repo.", records)
    assert result.passed is False
    assert result.prose_total == 3
    assert result.table_total == 2
    assert "prose claims 3 PRs" in result.message


def test_repeated_matching_claims_pass():
    records = [pca.LedgerItemRecord("A", "DONE", ("repo#1", "repo#2"))]
    result = pca.check_pr_count_autodiff("2 PRs in 1 repo. 2 PRs in 1 repo.", records)
    assert result.passed is True
    assert result.prose_total == 2
    assert result.table_total == 2
    assert result.message is None


def test_claim_free_close_passes():
    records = [pca.LedgerItemRecord("A", "DONE", ("repo#1", "repo#2"))]
    result = pca.check_pr_count_autodiff("Two changes landed; all rows done.", records)
    assert result.passed is True
    assert result.prose_total is None
    assert result.table_total == 2
    assert result.message is None


# ---------------------------------------------------------------------------
# (b) the #221 shape: prose says 15, the real table counts 16 -> STOPs,
#     naming both numbers
# ---------------------------------------------------------------------------


def _bo_records_true_sixteen():
    """The real (correctly counted) Queue BO per-item table: serotine x7,
    claude-toolkit x7 (the #221 close's own prose undercounted this at 6),
    foundry x1, feed-condenser x1 = 16 distinct PRs."""
    records = []
    for i, pr in enumerate(
        [f"serotine#{200 + i}" for i in range(7)]
        + [f"claude-toolkit#{300 + i}" for i in range(7)]
        + ["foundry#104", "feed-condenser#24"]
    ):
        records.append(pca.LedgerItemRecord(f"BO{i + 1}", "DONE", (pr,)))
    return records


def test_b_the_221_shape_stops_naming_both_numbers():
    prose = (
        "20/20 buildable rows built, reviewed, and landed at recommend rung "
        "across 15 PRs in 4 repos (serotine ×7 incl. one live-directed "
        "follow-up, claude-toolkit ×6, foundry ×1, feed-condenser ×1); "
        "BO9 stayed PARKED pre-lint."
    )
    records = _bo_records_true_sixteen()
    result = pca.check_pr_count_autodiff(prose, records)
    assert result.passed is False
    assert result.prose_total == 15
    assert result.table_total == 16
    assert "15" in result.message
    assert "16" in result.message


# ---------------------------------------------------------------------------
# Regression fixtures
# ---------------------------------------------------------------------------


def test_bundled_pr_shared_by_two_rows_counts_once():
    records = [
        pca.LedgerItemRecord("BP8", "DONE", ("claude-toolkit#300",)),
        pca.LedgerItemRecord("BP9", "DONE", ("claude-toolkit#300",)),
    ]
    assert pca.table_pr_total(records) == 1
    assert pca.distinct_pr_refs(records) == {"claude-toolkit#300"}


def test_across_wording_and_draft_qualifier_both_parse():
    assert pca.extract_prose_pr_total("16 draft PRs across 8 repos") == 16
    assert pca.extract_prose_pr_total("7 draft PRs in 4 repos") == 7
    assert pca.extract_prose_pr_total("15 PRs in 4 repos") == 15
    assert pca.extract_prose_pr_total("landed across 8 PRs across 2 repos in this list") == 8


def test_case_insensitive_prs():
    assert pca.extract_prose_pr_total("9 prs in 2 repos") == 9


# ---------------------------------------------------------------------------
# Post-review fix (PR #216, both the fresh reviewer and codex independently
# found this): the verb-between merge-sitting wording. Real historical
# sentences from `<roadmaps>/wave-current.md` sessions #188, #192,
# #196 — before the fix, `extract_prose_pr_total` returned `None` on every
# one of these, and `None` was unconditionally treated as "no claim, pass" —
# a silent false PASS on the highest-stakes close type (the one that
# actually lands PRs).
# ---------------------------------------------------------------------------


def test_session_188_wording_parses():
    assert pca.extract_prose_pr_total("7/7 PRs MERGED across 4 repos, zero delegated") == 7


def test_session_192_wording_parses():
    assert pca.extract_prose_pr_total("9/9 PRs MERGED across 4 repos, zero delegated") == 9


def test_session_196_wording_parses():
    assert (
        pca.extract_prose_pr_total(
            "7/7 PRs merged across 5 repos, serotine DEPLOYED (`7d176ce`, health green)"
        )
        == 7
    )


def test_merge_sitting_wording_checked_end_to_end_not_silently_passed():
    """Before the fix this prose parsed to `None` and passed trivially
    regardless of the real table. Now it parses (7) and is checked for
    real against a table whose true count is wrong (6) -> correctly FAILs."""
    prose = "7/7 PRs MERGED across 4 repos, zero delegated"
    records = [pca.LedgerItemRecord(f"X{i}", "DONE", (f"repo#{i}",)) for i in range(6)]
    result = pca.check_pr_count_autodiff(prose, records)
    assert result.passed is False
    assert result.prose_total == 7
    assert result.table_total == 6


# ---------------------------------------------------------------------------
# Post-review fix: fail closed on PR-count-shaped prose the strict pattern
# still cannot parse — never silently pass an unverified claim.
# ---------------------------------------------------------------------------


def test_mismatched_fraction_fails_closed_not_silently():
    """"18/20 PRs..." never merges partially in the real corpus; this
    module refuses to guess which half is "the total" and fails closed
    instead of silently picking one."""
    prose = "18/20 PRs MERGED across 5 repos"
    records = [pca.LedgerItemRecord("X1", "DONE", ("repo#1",))]
    result = pca.check_pr_count_autodiff(prose, records)
    assert result.passed is False
    assert result.prose_total is None
    assert "could not be parsed" in result.message


def test_verb_phrase_too_long_to_parse_fails_closed_not_silently():
    """The session #222 wording — a verb PHRASE, not a single verb, sits
    between "PRs" and the connector. The strict pattern still can't parse
    it (by design, rather than trying to enumerate every phrasing), but
    this must fail closed, never silently pass as "no claim"."""
    prose = "16/16 Queue BO PRs MERGED in the binding order across 4 repos"
    result = pca.check_pr_count_autodiff(prose, [])
    assert result.passed is False
    assert result.prose_total is None
    assert "could not be parsed" in result.message


def test_genuinely_no_pr_mention_still_passes_trivially():
    """The fail-closed net is scoped to PR-count-SHAPED language — a
    stamp that never mentions PRs at all is still a genuine, legitimate
    no-claim pass (unchanged from before the fix)."""
    prose = "9/9 rows DONE; 0 merges, 0 deploys, nothing armed."
    result = pca.check_pr_count_autodiff(prose, [])
    assert result.passed is True
    assert result.prose_total is None
    assert result.message is None


def test_no_claim_in_prose_passes_trivially():
    prose = "9/9 rows DONE; 0 merges, 0 deploys, nothing armed."
    records = [pca.LedgerItemRecord("X1", "DONE", ("repo#1",))]
    result = pca.check_pr_count_autodiff(prose, records)
    assert result.passed is True
    assert result.prose_total is None
    assert result.table_total == 1
    assert result.message is None


def test_claim_against_zero_real_prs_fails_naming_zero():
    prose = "landed at recommend rung across 3 PRs in 1 repo."
    result = pca.check_pr_count_autodiff(prose, [])
    assert result.passed is False
    assert result.prose_total == 3
    assert result.table_total == 0
    assert "3" in result.message
    assert "0" in result.message
    assert "(none named)" in result.message


def test_non_done_rows_never_contribute_a_pr_by_default():
    records = [
        pca.LedgerItemRecord("D1", "DEFERRED"),
        pca.LedgerItemRecord("B1", "BLOCKED"),
        pca.LedgerItemRecord("R1", "ROUTED"),
        pca.LedgerItemRecord("H1", "HELD"),
        pca.LedgerItemRecord("K1", "DONE", ("repo#9",)),
    ]
    assert pca.table_pr_total(records) == 1


# ---------------------------------------------------------------------------
# CLI seam — file arg and stdin, exit codes match PASS/FAIL
# ---------------------------------------------------------------------------


def _payload_matching():
    return {
        "prose": "landed at recommend rung across 2 PRs in 1 repo.",
        "items": [
            {"item_id": "A1", "outcome": "DONE", "pr_refs": ["repo#1"]},
            {"item_id": "A2", "outcome": "DONE", "pr_refs": ["repo#2"]},
        ],
    }


def _payload_mismatching():
    return {
        "prose": "landed at recommend rung across 15 PRs in 4 repos.",
        "items": [
            {"item_id": f"BO{i}", "outcome": "DONE", "pr_refs": [f"repo#{i}"]}
            for i in range(16)
        ],
    }


def test_cli_stdin_pass(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(_payload_matching())))
    rc = pca._main(["-"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip() == "PASS"


def test_cli_stdin_fail_names_both_numbers(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(_payload_mismatching())))
    rc = pca._main(["-"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAIL" in out
    assert "15" in out
    assert "16" in out


def test_cli_file_arg_pass(tmp_path, capsys):
    p = tmp_path / "stamp.json"
    p.write_text(json.dumps(_payload_matching()))
    rc = pca._main([str(p)])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip() == "PASS"


def test_cli_empty_input_passes_trivially(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(""))
    rc = pca._main(["-"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip() == "PASS"
