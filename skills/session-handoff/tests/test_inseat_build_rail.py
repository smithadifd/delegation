"""Unit tests for inseat_build_rail.py (CE3, INPUT (d)).

Seams under test:

  extract_stamp_body              first added Session heading on a diff
  extract_stamp_cutoff / extract_fix_forward_shas
                                  stamp-parse seams
  is_merge_commit / sha_listed    commit-classification seams
  check_inseat_build_rail(...)    accounting seam (pass/violate)
  main(argv)                      CLI seam

This row's own OUTCOME requires:

  (a) a clean stamp with no post-stamp commits → PASS
      ("PASS: in-seat build rail clean")
  (b) the #291 shape with every post-stamp commit listed in
      `fix-forward ledger:` → PASS
  (c) an unlisted post-stamp commit on a candidate branch → FAIL
      naming the SHA and branch
  (d) merge commits (multiple parents) are ignored
  (e) the #289/#290/#291 fixture: five in-seat fix-forwards, three
      detached Grok fixes, one CD14 in-seat edit
"""

from __future__ import annotations

import json
from io import StringIO

import pytest

import inseat_build_rail as rail


def _oid(short: str, fill: str = "a") -> str:
    return (short + fill * 40)[:40]


def _commit(
    oid: str,
    committed: str,
    headline: str,
    parents: list | None = None,
) -> dict:
    return {
        "oid": oid,
        "committedDate": committed,
        "messageHeadline": headline,
        "parents": parents if parents is not None else [_oid("parent0", "b")],
    }


def _pr(number: int, branch: str, commits: list[dict]) -> dict:
    return {"pr": number, "branch": branch, "commits": commits}


# Real short SHAs from § Session #290 / #291.
INSEAT_BATCH_T = _oid("7d85811", "b")  # live prefix 7d85811b7323
INSEAT_CD6_A = _oid("4b6ff05", "c")
INSEAT_CD11 = _oid("bb1bb3d", "d")
INSEAT_CD3 = _oid("c252291", "e")
INSEAT_CD6_B = _oid("7477286", "f")
GROK_CD6_A = _oid("2dafad8", "1")
GROK_CD6_B = _oid("c27c167", "2")
GROK_CD9 = _oid("d4f214a", "3")
CD14_INSEAT = _oid("02dd788", "4")  # live prefix 02dd788f74f5
ROLL_BUILD = _oid("f270e84", "9")
UNLISTED = _oid("deadbee", "e")
MERGE_OID = _oid("merge001", "0")

# Merge sitting opened 10:24 ET (14:24Z). In-seat / Grok / CD14 all after.
CUTOFF_STAMP = "2026-09-06 10:24 ET"

# In-seat Sol, 10:52–11:20 ET = 14:52–15:20Z.
C_BATCH_T = _commit(
    INSEAT_BATCH_T,
    "2026-09-06T14:52:00Z",
    "fix(orchestrate): batch-t review findings",
)
C_CD6_A = _commit(
    INSEAT_CD6_A,
    "2026-09-06T14:54:00Z",
    "fix(session-handoff): observer-line rail findings",
)
C_CD11 = _commit(
    INSEAT_CD11,
    "2026-09-06T14:55:00Z",
    "fix(burn-gauge): review findings (CD11)",
)
C_CD3 = _commit(
    INSEAT_CD3,
    "2026-09-06T15:19:00Z",
    "fix(scripts): mcp-json-rail review findings",
)
C_CD6_B = _commit(
    INSEAT_CD6_B,
    "2026-09-06T15:20:00Z",
    "fix(session-handoff): detect decorated observer claims",
)

# Detached Grok, #291 resume.
C_GROK_CD6_A = _commit(
    GROK_CD6_A,
    "2026-09-06T17:40:00Z",
    "fix(session-handoff): observer +++ file-header skip",
)
C_GROK_CD6_B = _commit(
    GROK_CD6_B,
    "2026-09-06T17:50:00Z",
    "fix(session-handoff): hunk-state tracking for observer rail",
)
C_GROK_CD9 = _commit(
    GROK_CD9,
    "2026-09-06T17:55:00Z",
    "fix(install,elicitation): wire --thinking (CD9)",
)

# CD14 in-seat edit, 18:34Z.
C_CD14 = _commit(
    CD14_INSEAT,
    "2026-09-06T18:34:10Z",
    "docs(harness-map): re-read 17 moved-ground explanations after Queue CD (CD14)",
)

# Original ROLL builder commit — before the 10:24 ET cutoff.
C_ROLL = _commit(
    ROLL_BUILD,
    "2026-09-06T12:00:00Z",
    "feat(install,orchestrate): make session-handoff loadable by name on OMP (CD1)",
)

C_MERGE = _commit(
    MERGE_OID,
    "2026-09-06T16:00:00Z",
    "Merge origin/main into roll-cd6-observer-rail",
    parents=[_oid("p1", "1"), _oid("p2", "2")],
)


def _ledger_lines(shorts: list[str], builder: str = "in-seat Sol", job: str = "(no job)") -> str:
    return "\n".join(f"- {s} · {builder} · {job}" for s in shorts)


def _stamp(ledger: str, extra: str = "") -> str:
    return (
        f"## Session #291 — (GAN-OMP-MERGE-RESUME) MERGE SITTING "
        f"(2026-09-06 14:40 ET)\n"
        f"Seat at open: openai-codex/gpt-5.6-sol · {CUTOFF_STAMP}\n"
        f"{extra}"
        f"fix-forward ledger:\n"
        f"{ledger}\n"
    )


FIVE_INSEAT_SHORTS = ["7d85811", "4b6ff05", "bb1bb3d", "c252291", "7477286"]
THREE_GROK_SHORTS = ["2dafad8", "c27c167", "d4f214a"]
CD14_SHORT = "02dd788"

SHAPE_291_PRS = [
    _pr(281, "roll-cd1-session-handoff-omp", [C_ROLL]),
    _pr(282, "roll-cd-batch-t", [C_BATCH_T]),
    _pr(283, "roll-cd3-mcp-json-rail", [C_CD3]),
    _pr(284, "roll-cd11-burn-gauge-attribution", [C_CD11]),
    _pr(
        285,
        "roll-cd6-observer-rail",
        [C_CD6_A, C_CD6_B, C_GROK_CD6_A, C_GROK_CD6_B, C_MERGE],
    ),
    _pr(286, "roll-cd9-omp-spawn-thinking", [C_GROK_CD9]),
    _pr(288, "roll-cd14-harness-map-re-attest", [C_CD14]),
]


def _full_ledger() -> str:
    inseat = _ledger_lines(FIVE_INSEAT_SHORTS, "in-seat Sol", "(no job)")
    grok = _ledger_lines(
        THREE_GROK_SHORTS, "grok-4.6", "/private/tmp/omp-roll-cd/grok.log"
    )
    cd14 = _ledger_lines(
        [CD14_SHORT], "in-seat Gemini", "docs/harness-map/render.py"
    )
    return f"{inseat}\n{grok}\n{cd14}"


# ---------------------------------------------------------------------------
# (a) clean stamp, no post-stamp commits → PASS
# ---------------------------------------------------------------------------


def test_clean_stamp_with_no_post_stamp_commits_passes():
    stamp = (
        "## Session #300 — ROLL close (2026-09-06 16:46 ET)\n"
        "fix-forward ledger:\n"
    )
    # 16:46 ET = 20:46Z; this commit is 16:00Z = 12:00 ET, before cutoff.
    prs = [
        _pr(
            1,
            "roll-ce3",
            [
                _commit(
                    _oid("abc1234", "d"),
                    "2026-09-06T16:00:00Z",
                    "feat(session-handoff): original builder commit",
                )
            ],
        )
    ]
    passed, reasons = rail.check_inseat_build_rail(stamp, prs)
    assert passed is True
    assert reasons == ["PASS: in-seat build rail clean"]


def test_no_candidate_prs_passes():
    stamp = _stamp(_full_ledger())
    passed, reasons = rail.check_inseat_build_rail(stamp, None)
    assert passed is True
    assert reasons == ["PASS: in-seat build rail clean"]


def test_empty_ledger_with_no_post_stamp_commits_passes():
    stamp = (
        "## Session #300 — ROLL (2026-09-06 16:46 ET)\n"
        "fix-forward ledger:\n"
    )
    passed, reasons = rail.check_inseat_build_rail(stamp, [])
    assert passed is True
    assert reasons == ["PASS: in-seat build rail clean"]


# ---------------------------------------------------------------------------
# (b) #291 shape: every post-stamp commit listed → PASS
# ---------------------------------------------------------------------------


def test_291_shape_with_listed_fix_forwards_passes():
    stamp = _stamp(_full_ledger())
    passed, reasons = rail.check_inseat_build_rail(stamp, SHAPE_291_PRS)
    assert passed is True
    assert reasons == ["PASS: in-seat build rail clean"]


# ---------------------------------------------------------------------------
# (c) unlisted post-stamp commit → FAIL naming SHA and branch
# ---------------------------------------------------------------------------


def test_unlisted_commit_on_candidate_branch_after_close_stamp_fails():
    stamp = _stamp(_full_ledger())
    extra = _pr(
        999,
        "roll-ce-rogue",
        [
            _commit(
                UNLISTED,
                "2026-09-06T18:00:00Z",
                "fix(session-handoff): sneaky in-seat edit",
            )
        ],
    )
    passed, reasons = rail.check_inseat_build_rail(stamp, [*SHAPE_291_PRS, extra])
    assert passed is False
    assert len(reasons) == 1
    assert "FAIL:" in reasons[0]
    assert "deadbee" in reasons[0].lower()
    assert "roll-ce-rogue" in reasons[0]
    assert "sneaky in-seat edit" in reasons[0]


def test_empty_ledger_with_post_stamp_commit_fails():
    stamp = (
        f"## Session #290 — MERGE SITTING ({CUTOFF_STAMP})\n"
        "0 in-seat builds or fix-forwards; all work detached.\n"
        "fix-forward ledger:\n"
    )
    prs = [_pr(282, "roll-cd-batch-t", [C_BATCH_T])]
    passed, reasons = rail.check_inseat_build_rail(stamp, prs)
    assert passed is False
    assert "7d85811" in reasons[0]
    assert "roll-cd-batch-t" in reasons[0]


# ---------------------------------------------------------------------------
# (d) merge commits (multiple parents) are ignored
# ---------------------------------------------------------------------------


def test_merge_commits_are_ignored():
    stamp = (
        f"## Session #291 — MERGE ({CUTOFF_STAMP})\n"
        "fix-forward ledger:\n"
    )
    prs = [
        _pr(
            285,
            "roll-cd6-observer-rail",
            [C_MERGE, C_ROLL],
        )
    ]
    passed, reasons = rail.check_inseat_build_rail(stamp, prs)
    assert passed is True
    assert reasons == ["PASS: in-seat build rail clean"]


def test_merge_commit_does_not_hide_sibling_unlisted_non_merge():
    stamp = (
        f"## Session #291 — MERGE ({CUTOFF_STAMP})\n"
        "fix-forward ledger:\n"
    )
    prs = [_pr(285, "roll-cd6-observer-rail", [C_MERGE, C_CD6_B])]
    passed, reasons = rail.check_inseat_build_rail(stamp, prs)
    assert passed is False
    assert "7477286" in reasons[0]
    assert "roll-cd6-observer-rail" in reasons[0]
    assert MERGE_OID not in reasons[0]


# ---------------------------------------------------------------------------
# (e) #289/#290/#291 shapes: five in-seat, three Grok, one CD14
# ---------------------------------------------------------------------------


def test_289_290_291_shapes_all_nine_listed_pass():
    """Corrected #291 shape: every historical fix-forward is ledger-listed."""
    stamp = _stamp(_full_ledger())
    passed, reasons = rail.check_inseat_build_rail(stamp, SHAPE_291_PRS)
    assert passed is True
    listed = rail.extract_fix_forward_shas(stamp)
    for short in [*FIVE_INSEAT_SHORTS, *THREE_GROK_SHORTS, CD14_SHORT]:
        assert short in listed


def test_290_shape_five_inseat_unlisted_fails_each_sha_and_branch():
    """#290 defect: five in-seat Sol commits, stamp claimed 0 in-seat builds."""
    stamp = (
        f"## Session #290 — (GAM-OMP-MERGE) MERGE SITTING ({CUTOFF_STAMP})\n"
        "0 in-seat builds or fix-forwards; all work detached.\n"
        "fix-forward ledger:\n"
    )
    prs = [
        _pr(282, "roll-cd-batch-t", [C_BATCH_T]),
        _pr(285, "roll-cd6-observer-rail", [C_CD6_A, C_CD6_B]),
        _pr(284, "roll-cd11-burn-gauge-attribution", [C_CD11]),
        _pr(283, "roll-cd3-mcp-json-rail", [C_CD3]),
    ]
    passed, reasons = rail.check_inseat_build_rail(stamp, prs)
    assert passed is False
    joined = "\n".join(reasons)
    assert "7d85811" in joined and "roll-cd-batch-t" in joined
    assert "4b6ff05" in joined and "roll-cd6-observer-rail" in joined
    assert "bb1bb3d" in joined and "roll-cd11-burn-gauge-attribution" in joined
    assert "c252291" in joined and "roll-cd3-mcp-json-rail" in joined
    assert "7477286" in joined
    assert len(reasons) == 5


def test_291_shape_three_grok_and_cd14_unlisted_fails():
    """#291 defect: three detached Grok fixes + CD14 in-seat edit omitted."""
    stamp = (
        f"## Session #291 — MERGE SITTING ({CUTOFF_STAMP})\n"
        "0 in-seat builds or fix-forwards; all work detached.\n"
        "fix-forward ledger:\n"
        f"{_ledger_lines(FIVE_INSEAT_SHORTS)}\n"
    )
    prs = [
        _pr(285, "roll-cd6-observer-rail", [C_GROK_CD6_A, C_GROK_CD6_B]),
        _pr(286, "roll-cd9-omp-spawn-thinking", [C_GROK_CD9]),
        _pr(288, "roll-cd14-harness-map-re-attest", [C_CD14]),
    ]
    passed, reasons = rail.check_inseat_build_rail(stamp, prs)
    assert passed is False
    joined = "\n".join(reasons)
    assert "2dafad8" in joined and "roll-cd6-observer-rail" in joined
    assert "c27c167" in joined
    assert "d4f214a" in joined and "roll-cd9-omp-spawn-thinking" in joined
    assert "02dd788" in joined and "roll-cd14-harness-map-re-attest" in joined
    assert len(reasons) == 4


def test_ledger_short_sha_matches_full_oid():
    stamp = _stamp("- 7d85811 · in-seat Sol · (no job)\n")
    prs = [_pr(282, "roll-cd-batch-t", [C_BATCH_T])]
    passed, reasons = rail.check_inseat_build_rail(stamp, prs)
    assert passed is True
    assert reasons == ["PASS: in-seat build rail clean"]


def test_pre_cutoff_roll_builder_commit_is_not_required():
    stamp = _stamp("")  # empty ledger
    prs = [_pr(281, "roll-cd1-session-handoff-omp", [C_ROLL])]
    passed, reasons = rail.check_inseat_build_rail(stamp, prs)
    assert passed is True


def test_unified_diff_containing_the_stamp_is_accepted():
    body = _stamp(_ledger_lines(["7d85811"]))
    diff = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "--- a/roadmaps/wave-current.md\n"
        "+++ b/roadmaps/wave-current.md\n"
        "@@ -19000,0 +19000,8 @@\n"
    )
    for line in body.splitlines():
        diff += f"+{line}\n"
    prs = [_pr(282, "roll-cd-batch-t", [C_BATCH_T])]
    passed, reasons = rail.check_inseat_build_rail(diff, prs)
    assert passed is True


def test_two_stamp_diff_roll_then_sweep_uses_first_heading():
    """A close that appends ROLL then a later SWEEP in one unified diff
    must score the ROLL stamp's ledger, not the SWEEP."""
    roll = (
        f"## Session #374 — ROLL close ({CUTOFF_STAMP})\n"
        "fix-forward ledger:\n"
        f"{_ledger_lines(['02dd788'])}\n"
    )
    sweep = (
        "## Session #375 — SWEEP (2026-09-06 14:00 ET)\n"
        "parking-lot sweep.\n"
        "fix-forward ledger:\n"
        "\n"
    )
    combined = roll + "\n" + sweep
    diff = (
        "diff --git a/roadmaps/wave-current.md b/roadmaps/wave-current.md\n"
        "--- a/roadmaps/wave-current.md\n"
        "+++ b/roadmaps/wave-current.md\n"
        "@@ -19000,0 +19000,20 @@\n"
    )
    for line in combined.splitlines():
        diff += f"+{line}\n"
    body = rail.extract_stamp_body(diff)
    assert body.startswith("## Session #374")
    assert "## Session #375" not in body
    prs = [_pr(288, "roll-cd14-harness-map-re-attest", [C_CD14])]
    passed, reasons = rail.check_inseat_build_rail(diff, prs)
    assert passed is True
    assert reasons == ["PASS: in-seat build rail clean"]


def test_full_sot_two_headings_picks_last():
    """A full SoT (not a unified diff) with two Session headings keeps
    the last heading — this close's append. An unconditional first-heading
    pick would fail this."""
    text = (
        "## Session #290 — prior close (2026-09-06 10:00 ET)\n"
        "old stamp body.\n"
        "\n"
        + _stamp(_ledger_lines(["7d85811"]))
    )
    body = rail.extract_stamp_body(text)
    assert body.startswith("## Session #291")
    assert "## Session #290" not in body


def test_full_sot_quoting_diff_git_picks_last_heading():
    """A full SoT that quotes a literal `diff --git a/x b/x` line still
    picks the last Session heading; a quoted patch is not a diff input."""
    text = (
        "diff --git a/x b/x\n"
        "## Session #290 — prior close (2026-09-06 10:00 ET)\n"
        "quoted the file-header line above.\n"
        "\n"
        + _stamp(_ledger_lines(["7d85811"]))
    )
    body = rail.extract_stamp_body(text)
    assert body.startswith("## Session #291")
    assert "## Session #290" not in body


def test_session_293_backticked_ledger_passes():
    """Session #293 real ledger format wraps lines in backticks."""
    stamp = (
        "## Session #293 — (GAP-GEMINI) ROLL Queue CE + close (2026-09-06 16:46 ET)\n"
        "**fix-forward ledger:**\n"
        "- `ec542a2 · orchestrator (Gemini) · review-finding fix for claude-toolkit#289`\n"
        "- `27e5984 · orchestrator (Gemini) · review-finding fix for claude-toolkit#291`\n"
        "\n"
        "**seat swap:** none\n"
    )
    c1 = _commit(_oid("ec542a2", "0"), "2026-09-06T20:50:00Z", "fix 289")
    c2 = _commit(_oid("27e5984", "0"), "2026-09-06T20:55:00Z", "fix 291")
    prs = [
        _pr(289, "roll-ce-batch-t", [c1]),
        _pr(291, "roll-ce5-install-omp-temp-refusal", [c2]),
    ]
    passed, reasons = rail.check_inseat_build_rail(stamp, prs)
    assert passed is True
    assert reasons == ["PASS: in-seat build rail clean"]

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_exit_codes(tmp_path, monkeypatch, capsys):
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(_stamp(_ledger_lines(["7d85811"])))
    candidates = tmp_path / "candidates.json"
    candidates.write_text(
        json.dumps(
            [
                _pr(282, "roll-cd-batch-t", [C_BATCH_T]),
                _pr(
                    999,
                    "roll-ce-rogue",
                    [
                        _commit(
                            UNLISTED,
                            "2026-09-06T18:00:00Z",
                            "fix: unlisted",
                        )
                    ],
                ),
            ]
        )
    )

    rc = rail.main([str(stamp_file), "--candidates", str(candidates)])
    assert rc == 1
    out = capsys.readouterr().out
    assert "FAIL:" in out
    assert "deadbee" in out.lower()
    assert "roll-ce-rogue" in out

    # Listed only → exit 0
    candidates.write_text(json.dumps([_pr(282, "roll-cd-batch-t", [C_BATCH_T])]))
    rc = rail.main([str(stamp_file), "--candidates", str(candidates)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "PASS: in-seat build rail clean" in out

    monkeypatch.setattr("sys.stdin", StringIO(stamp_file.read_text()))
    rc = rail.main(["-", "--candidates", str(candidates)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "PASS: in-seat build rail clean" in out


def test_cli_missing_candidates_file_exits_2(tmp_path, capsys):
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(_stamp(""))
    rc = rail.main([str(stamp_file), "--candidates", str(tmp_path / "nope.json")])
    assert rc == 2
    err = capsys.readouterr().err
    assert "ERROR:" in err


_NO_CANDIDATES_MSG = (
    "no candidates supplied — pass --candidates <json> or --no-candidates-expected"
)


def test_cli_refuses_unflagged_no_candidates(tmp_path, capsys):
    """CF6 / INPUT (hh): omitting --candidates is exit 2, not a vacuous PASS."""
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(_stamp(""))
    rc = rail.main([str(stamp_file)])
    assert rc == 2
    captured = capsys.readouterr()
    assert _NO_CANDIDATES_MSG in captured.err
    assert "PASS: in-seat build rail clean" not in captured.out


def test_cli_no_candidates_expected_passes(tmp_path, capsys):
    """The documented zero-candidates PASS survives only behind the flag."""
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(_stamp(""))
    rc = rail.main([str(stamp_file), "--no-candidates-expected"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "PASS: in-seat build rail clean" in out


def test_headRefName_is_accepted_as_branch():
    """candidates_from_stamp.py emits headRefName; the rail must name it."""
    stamp = _stamp("")
    prs = [
        {
            "headRefName": "roll-cf6",
            "commits": [
                _commit(
                    UNLISTED,
                    "2026-09-06T18:00:00Z",
                    "fix: unlisted",
                )
            ],
        }
    ]
    passed, reasons = rail.check_inseat_build_rail(stamp, prs)
    assert passed is False
    assert "roll-cf6" in reasons[0]
    assert "deadbee" in reasons[0].lower()


def test_cli_refuses_explicit_empty_candidates_file(tmp_path, capsys):
    """Passing --candidates with an empty JSON array must also exit 2 unless flagged."""
    stamp_file = tmp_path / "stamp.md"
    stamp_file.write_text(_stamp(""))
    cand_file = tmp_path / "empty.json"
    cand_file.write_text("[]")
    rc = rail.main([str(stamp_file), "--candidates", str(cand_file)])
    assert rc == 2
    captured = capsys.readouterr()
    assert _NO_CANDIDATES_MSG in captured.err


def test_non_merge_headline_not_treated_as_merge():
    """Colliding prefixes like 'Merge branch protection defaults' are not merge commits."""
    for headline in (
        "Merge configuration defaults",
        "Merge branch protection defaults",
        "Merge tag metadata into release notes",
        "Merge pull request # handling rules",
        "Merge branch 'main'protection defaults",
        "Merge tag 'v1.0'metadata",
        "Merge pull request #293-handling rules",
    ):
        commit = {"oid": "1234567890abcdef", "messageHeadline": headline}
        assert rail.is_merge_commit(commit) is False, f"falsely classified as merge: {headline}"

    for headline in (
        "Merge branch 'main' into feature",
        "Merge remote-tracking branch 'origin/main' into feature",
        "Merge pull request #293 from smithadifd/feature",
        "Merge tag 'v1.0' into main",
    ):
        merge_commit = {"oid": "abcdef1234567890", "messageHeadline": headline}
        assert rail.is_merge_commit(merge_commit) is True, f"failed to classify as merge: {headline}"
