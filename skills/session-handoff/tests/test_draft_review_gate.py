"""Draft-PR-and-review gate — the close-time check that a row may never be
stamped DONE while its PR is still draft or missing its transcribed
`**Review:**` block (NY-29(a); `<roadmaps>/needs-you.md` § NY-29,
elected at session #225; the serotine#215 / session
#221 incident this closes).

Seams under test:

  has_review_block(body)             the **Review:** / **Review
                                      (codex-built):** / `## Review`
                                      detection seam
  check_pr_readiness(records)        accounting seam (pass/violate)
  _records_from_json(payload)        CLI JSON-parse seam
  _main(argv)                        CLI seam, wired the same way as
                                      `origin_write_rail.py`'s

The three state-sensitive fixtures this gate requires:

  (a) a merged draft with a Review block -> passes
  (b) a merged draft without a Review block -> STOPs
  (c) an open draft with a Review block -> STOPs

Plus adjacent regression fixtures: a compliant open non-draft passes; both
conditions failing on the same row name both reasons; the codex-built block
variant also satisfies the check; a passing mention of "review" elsewhere in
the body does not satisfy it; multiple rows only name the offending ones; an
empty candidate list passes trivially (nothing this session stamped
DONE-with-a-PR); and the CLI reads both a file argument and stdin, exiting 0/1
to match.

This module never calls `gh` and no test here makes a live call — every
record parsed from JSON is a fixtured `gh pr view --json state,isDraft,body`
response shape, per this row's own Decision-authority rail.
"""

from __future__ import annotations

import io
import json

import pytest

import draft_review_gate as drg


# ---------------------------------------------------------------------------
# (a) a compliant PR -> passes
# ---------------------------------------------------------------------------


def test_a_compliant_pr_passes():
    record = drg.PrReadinessRecord(
        item_id="BQ10",
        is_draft=False,
        body=(
            "Implements the gate.\n\n"
            "**Review:**\n"
            "fresh-reviewer: 0 found (0 unique · 0 shared)\n"
            "codex (gpt-5.6-sol, requested effort: medium): 0 found (0 unique · 0 shared), verdict: cleared\n"
            "inversions: none\n"
            "contested readings: none\n"
        ),
        pr_ref="claude-toolkit#900",
    )
    passed, violations = drg.check_pr_readiness([record])
    assert passed is True
    assert violations == []


# ---------------------------------------------------------------------------
# PR state: merged ignores GitHub's stale draft flag; open does not
# ---------------------------------------------------------------------------


def test_merged_draft_with_review_block_passes():
    [record] = drg._records_from_json(
        [
            {
                "item_id": "EJ25",
                "state": "MERGED",
                "isDraft": True,
                "body": "**Review:**\nfresh-reviewer: 0 found\n",
                "pr_ref": "claude-toolkit#925",
            }
        ]
    )

    assert drg.check_pr_readiness([record]) == (True, [])


def test_merged_draft_without_review_block_fails():
    [record] = drg._records_from_json(
        [
            {
                "item_id": "EJ25",
                "state": "MERGED",
                "isDraft": True,
                "body": "Implements the fix.",
                "pr_ref": "claude-toolkit#925",
            }
        ]
    )

    passed, violations = drg.check_pr_readiness([record])
    assert passed is False
    assert violations == [
        "EJ25 (pr: claude-toolkit#925) — PR body carries no transcribed **Review:** block"
    ]


def test_open_draft_with_review_block_fails():
    [record] = drg._records_from_json(
        [
            {
                "item_id": "AZ99",
                "state": "OPEN",
                "isDraft": True,
                "body": "**Review:**\nfresh-reviewer: 0 found\n",
                "pr_ref": "serotine#215",
            }
        ]
    )

    passed, violations = drg.check_pr_readiness([record])
    assert passed is False
    assert violations == [
        "AZ99 (pr: serotine#215) — PR is still draft (isDraft: true)"
    ]


# ---------------------------------------------------------------------------
# A review-less open PR -> STOPs, naming the row
# ---------------------------------------------------------------------------


def test_b_review_less_pr_stops_and_names_the_row():
    record = drg.PrReadinessRecord(
        item_id="AZ100",
        is_draft=False,
        body="Implements the thing. LGTM, merging.",
        pr_ref="serotine#215",
    )
    passed, violations = drg.check_pr_readiness([record])
    assert passed is False
    assert len(violations) == 1
    assert "AZ100" in violations[0]
    assert "no transcribed **Review:** block" in violations[0]


# ---------------------------------------------------------------------------
# Both conditions failing on the same row -> both reasons named, one line
# ---------------------------------------------------------------------------


def test_both_draft_and_review_less_names_both_reasons_on_one_line():
    record = drg.PrReadinessRecord(item_id="AZ101", is_draft=True, body="no review here")
    passed, violations = drg.check_pr_readiness([record])
    assert passed is False
    assert len(violations) == 1
    assert "draft" in violations[0]
    assert "no transcribed **Review:** block" in violations[0]


# ---------------------------------------------------------------------------
# The codex-built block variant also satisfies the check
# ---------------------------------------------------------------------------


def test_codex_built_review_block_variant_also_passes():
    body = (
        "**Review (codex-built):**\n"
        "fresh-reviewer: 1 found (1 unique · 0 shared) — unique: minor typo\n"
        "second-claude-reviewer (claude-opus-5, requested effort: medium): 1 found (1 unique · 0 shared), verdict: cleared\n"
        "codex: not run (codex-built)\n"
        "inversions: none\n"
        "contested readings: none\n"
    )
    assert drg.has_review_block(body) is True
    record = drg.PrReadinessRecord(item_id="BQ11", is_draft=False, body=body)
    passed, violations = drg.check_pr_readiness([record])
    assert passed is True
    assert violations == []


# ---------------------------------------------------------------------------
# A passing mention of "review" elsewhere in the body never satisfies this
# ---------------------------------------------------------------------------


def test_passing_mention_of_review_in_prose_does_not_satisfy_the_check():
    body = "Please review this carefully before merging — no formal review block yet."
    assert drg.has_review_block(body) is False
    record = drg.PrReadinessRecord(item_id="BQ12", is_draft=False, body=body)
    passed, violations = drg.check_pr_readiness([record])
    assert passed is False
    assert "no transcribed **Review:** block" in violations[0]


# ---------------------------------------------------------------------------
# Regression (codex-flagged, claude-toolkit#211 second-review pass): the
# heading regex was backwards on strictness — it accepted trailing same-line
# prose on the heading, and rejected case/indentation variants that should
# still count. Both directions get their own fixture so neither regresses
# silently again.
# ---------------------------------------------------------------------------


def test_heading_with_trailing_same_line_prose_does_not_satisfy_the_check():
    """`**Review:** looks fine, merging` is NOT a transcribed block — the
    real template always opens `fresh-reviewer:` on the *next* line, so
    content crammed onto the heading's own line is deliberately rejected,
    never accepted as a lucky prefix match."""
    body = "**Review:** looks fine, merging\n"
    assert drg.has_review_block(body) is False
    record = drg.PrReadinessRecord(item_id="BQ21", is_draft=False, body=body)
    passed, violations = drg.check_pr_readiness([record])
    assert passed is False
    assert "no transcribed **Review:** block" in violations[0]


def test_codex_built_heading_with_trailing_same_line_prose_does_not_satisfy_the_check():
    body = "**Review (codex-built):** cleared, no findings\n"
    assert drg.has_review_block(body) is False


def test_lowercase_heading_still_satisfies_the_check():
    """`**review:**` is the same heading, just differently cased — the
    convention's grammar is about the block's shape, not its letter case."""
    body = "**review:**\nfresh-reviewer: 0 found (0 unique · 0 shared)\n"
    assert drg.has_review_block(body) is True
    record = drg.PrReadinessRecord(item_id="BQ22", is_draft=False, body=body)
    passed, violations = drg.check_pr_readiness([record])
    assert passed is True
    assert violations == []


def test_indented_heading_inside_a_nested_list_still_satisfies_the_check():
    """A nested-list write-back (`  **Review:**`, indented under a bullet)
    is the same heading, only differently indented — the anchor allows
    leading whitespace, it never requires column zero."""
    body = "  **Review:**\n  fresh-reviewer: 0 found (0 unique · 0 shared)\n"
    assert drg.has_review_block(body) is True


def test_heading_with_only_trailing_whitespace_still_satisfies_the_check():
    """A heading line with trailing spaces (a common markdown hard-break
    artifact) is still just the heading alone on its line — trailing
    *whitespace* is never confused with trailing *prose*."""
    body = "**Review:**   \nfresh-reviewer: 0 found (0 unique · 0 shared)\n"
    assert drg.has_review_block(body) is True


# ---------------------------------------------------------------------------
# Labeled headings and same-line first bullet — forms the gate used to
# miss. Grammar: ledger-formats.md § Per-reviewer attribution, Accepted
# heading forms.
# ---------------------------------------------------------------------------


def test_round_label_heading_still_satisfies_the_check():
    """`**Review (round 2):**` is the labeled heading — any parenthetical,
    not only `(codex-built)`."""
    body = (
        "**Review (round 2):**\n"
        "fresh-reviewer: 0 found (0 unique · 0 shared)\n"
    )
    assert drg.has_review_block(body) is True


def test_light_batch_label_heading_still_satisfies_the_check():
    body = (
        "**Review (light batch):**\n"
        "fresh-reviewer: 0 found (0 unique · 0 shared)\n"
    )
    assert drg.has_review_block(body) is True


def test_heading_on_same_line_as_first_bullet_still_satisfies_the_check():
    """The heading may share its line with the first bullet
    (`**Review:** fresh-reviewer: …`)."""
    body = "**Review:** fresh-reviewer: 0 found (0 unique · 0 shared)\n"
    assert drg.has_review_block(body) is True


def test_labeled_heading_on_same_line_as_first_bullet_still_satisfies_the_check():
    """The labeled heading may share its line with the first bullet
    (`**Review (round 2):** fresh-reviewer: …`)."""
    body = "**Review (round 2):** fresh-reviewer: 0 found (0 unique · 0 shared)\n"
    assert drg.has_review_block(body) is True


# ---------------------------------------------------------------------------
# Structured same-line rounds evidence — generated review summaries may keep
# their round/head provenance on the heading line, but only in this grammar.
# ---------------------------------------------------------------------------


def test_same_line_rounds_form_with_plain_heads_satisfies_the_check():
    body = "**Review:** rounds 1–2 (heads abc, def)\n"
    assert drg.has_review_block(body) is True


def test_same_line_rounds_form_with_backticked_heads_and_period_satisfies_the_check():
    body = "**Review:** rounds 1–2 (heads `2c96ec7`, `133e352`).\n"
    assert drg.has_review_block(body) is True


def test_same_line_rounds_form_with_three_heads_satisfies_the_check():
    body = "**Review:** rounds 1–3 (heads 4fa89e8, 428adc3, 773a301).\n"
    assert drg.has_review_block(body) is True


def test_same_line_rounds_form_heads_through_a_single_sha_satisfies_the_check():
    body = "**Review:** rounds 1–3 (heads through `e653b6f`).\n"
    assert drg.has_review_block(body) is True


def test_same_line_rounds_form_with_ascii_hyphen_and_single_round_satisfies_the_check():
    assert drg.has_review_block("**Review:** rounds 1-2 (heads abc, def)\n") is True
    assert drg.has_review_block("**Review:** rounds 1 (heads abc)\n") is True


def test_same_line_rounds_form_labeled_indented_uppercase_and_crlf_satisfies_the_check():
    body = "\t **REVIEW (round 3):** ROUNDS 1–3 (HEADS ABC, `DEF`)  \r\n"
    assert drg.has_review_block(body) is True


def test_same_line_rounds_form_inside_a_larger_body_satisfies_the_check():
    body = (
        "## Summary\n"
        "Makes valid review evidence visible to the close gate.\n\n"
        "**Review:** rounds 1–2 (heads `2c96ec7`, `133e352`).\n"
        "- fresh reviewer: cleared\n"
        "- contested readings: none\n"
    )
    assert drg.has_review_block(body) is True


def test_pr_with_only_the_same_line_rounds_form_passes_the_gate_when_not_draft_and_still_fails_when_draft():
    body = "**Review:** rounds 1–2 (heads abc, def)\n"
    ready = drg.PrReadinessRecord(item_id="EF16", is_draft=False, body=body)
    draft = drg.PrReadinessRecord(item_id="EF16", is_draft=True, body=body)

    assert drg.check_pr_readiness([ready]) == (True, [])
    assert drg.check_pr_readiness([draft]) == (
        False,
        ["EF16 (pr: unknown) — PR is still draft (isDraft: true)"],
    )


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "**Review:** rounds 1–2 (heads abc, def) looks fine\n",
            id="closing-paren-prose",
        ),
        pytest.param(
            "**Review:** rounds 1–2 (heads many)\n",
            id="prose-instead-of-heads",
        ),
        pytest.param(
            "**Review:** rounds 1–2 (heads xyz)\n",
            id="non-hex-head",
        ),
        pytest.param(
            "**Review:** rounds 1–2 (heads )\n",
            id="empty-heads",
        ),
        pytest.param(
            "**Review:** rounds 1–2 heads abc\n",
            id="missing-parentheses",
        ),
        pytest.param(
            "**Review:** rounds 1–N (heads …)\n",
            id="template-placeholders",
        ),
        pytest.param(
            "**Review:** 1–2 (heads abc, def)\n",
            id="missing-rounds",
        ),
        pytest.param(
            "**Review:** rounds 1–2 (heads abc def)\n",
            id="space-separated-heads",
        ),
        pytest.param(
            "**Review:** rounds 1–2 (heads through abc, def)\n",
            id="through-head-list",
        ),
        pytest.param(
            "Evidence: **Review:** rounds 1–2 (heads abc, def)\n",
            id="mid-line-mention",
        ),
        pytest.param(
            "**Review:** rounds 1–2 (heads abc, def). More prose\n",
            id="second-same-line-prose",
        ),
        pytest.param(
            "**Review:** rounds 1–2 (heads `abc, def)\n",
            id="unbalanced-backtick",
        ),
        pytest.param(
            "**Review:** rounds 1–2 (heads ab)\n",
            id="sha-shorter-than-three",
        ),
    ],
)
def test_structured_rounds_lookalikes_do_not_satisfy_the_check(body):
    assert drg.has_review_block(body) is False


def test_same_line_rounds_form_with_trailing_prose_does_not_satisfy_the_check():
    body = "**Review:** rounds 1–2 (heads abc, def) looks fine\n"
    assert drg.has_review_block(body) is False


def test_under_queue_variant_is_not_accepted():
    body = "**Review:** rounds 1–3 under Queue ED (heads abc, def)\n"
    assert drg.has_review_block(body) is False


def test_reviewer_notes_heading_does_not_satisfy_the_check():
    """`**Reviewer notes:**` is a different heading, not a transcribed
    Review block."""
    body = "**Reviewer notes:** looks done\n"
    assert drg.has_review_block(body) is False


# ---------------------------------------------------------------------------
# The standalone `## Review` Markdown heading form — a PR body that uses a
# real heading instead of the bold `**Review:**` form still carries a
# transcribed review block. Invariant: a review block is either a line
# `**Review:**` or a standalone heading line `## Review` (optional trailing
# whitespace); a prose mention of "review" and any other heading such as
# `## Review notes` or `## Reviewers` are not.
# ---------------------------------------------------------------------------


def test_standalone_review_heading_satisfies_the_check():
    body = "Implements the gate.\n\n## Review\n\nfresh-reviewer: 0 found\n"
    assert drg.has_review_block(body) is True


def test_standalone_review_heading_with_trailing_whitespace_satisfies_the_check():
    body = "## Review   \n"
    assert drg.has_review_block(body) is True


def test_bold_review_form_still_satisfies_the_check():
    body = "**Review:**\nfresh-reviewer: 0 found\n"
    assert drg.has_review_block(body) is True


def test_review_notes_heading_does_not_satisfy_the_check():
    """`## Review notes` is a different heading, not the transcribed
    `## Review` block heading."""
    body = "## Review notes\nall clear\n"
    assert drg.has_review_block(body) is False


def test_reviewers_heading_does_not_satisfy_the_check():
    body = "## Reviewers\n- codex\n"
    assert drg.has_review_block(body) is False


def test_h3_review_heading_does_not_satisfy_the_check():
    body = "### Review\nall clear\n"
    assert drg.has_review_block(body) is False


def test_prose_review_colon_line_does_not_satisfy_the_check():
    """A prose sentence containing "Review:" is not a transcribed block,
    bold form or heading form."""
    body = "As noted, Review: everything here was checked by hand.\n"
    assert drg.has_review_block(body) is False


def test_crlf_review_heading_satisfies_the_check():
    body = "Implements the gate.\r\n\r\n## Review\r\n\r\nfresh-reviewer: 0 found\r\n"
    assert drg.has_review_block(body) is True


# ---------------------------------------------------------------------------
# Fenced code blocks are illustrative text, not transcribed review evidence.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "review_line",
    [
        pytest.param("## Review", id="markdown-heading"),
        pytest.param("**Review:**", id="bold-heading"),
        pytest.param(
            "**Review:** fresh-reviewer: no findings",
            id="same-line-fresh-reviewer",
        ),
        pytest.param(
            "**Review:** rounds 1 (heads abc)",
            id="same-line-rounds",
        ),
    ],
)
def test_each_accepted_review_form_inside_backtick_fence_does_not_satisfy_the_check(review_line):
    body = f"```\n{review_line}\n```\n"
    assert drg.has_review_block(body) is False


@pytest.mark.parametrize(
    "review_line",
    [
        pytest.param("## Review", id="markdown-heading"),
        pytest.param("**Review:**", id="bold-heading"),
        pytest.param(
            "**Review:** fresh-reviewer: no findings",
            id="same-line-fresh-reviewer",
        ),
        pytest.param(
            "**Review:** rounds 1 (heads abc)",
            id="same-line-rounds",
        ),
    ],
)
def test_each_accepted_review_form_inside_tilde_fence_does_not_satisfy_the_check(review_line):
    body = f"~~~\n{review_line}\n~~~\n"
    assert drg.has_review_block(body) is False


def test_review_form_inside_four_backtick_fence_does_not_satisfy_the_check():
    body = "````\n**Review:** rounds 1 (heads abc)\n````\n"
    assert drg.has_review_block(body) is False


def test_unclosed_fence_ignores_an_otherwise_valid_review_line():
    body = "```text\nexample\n**Review:** rounds 1 (heads abc)\n"
    assert drg.has_review_block(body) is False


def test_fence_with_three_leading_spaces_ignores_review_line():
    body = "   ```markdown\n**Review:** rounds 1 (heads abc)\n   ```\n"
    assert drg.has_review_block(body) is False


def test_longer_fence_run_closes_a_shorter_fence():
    body = "```\nexample\n````\n**Review:** rounds 1 (heads abc)\n"
    assert drg.has_review_block(body) is True


def test_other_fence_character_does_not_close_the_fence():
    body = (
        "```\n"
        "~~~\n"
        "**Review:** rounds 1 (heads abc)\n"
        "```\n"
    )
    assert drg.has_review_block(body) is False


def test_valid_review_line_after_a_closed_fence_satisfies_the_check():
    body = "```\nexample\n```\n**Review:** rounds 1 (heads abc)\n"
    assert drg.has_review_block(body) is True


def test_valid_review_line_before_a_fence_satisfies_the_check():
    body = "**Review:** rounds 1 (heads abc)\n```\nexample\n```\n"
    assert drg.has_review_block(body) is True


def test_backtick_fence_with_info_string_ignores_review_line():
    body = "```markdown\n**Review:** rounds 1 (heads abc)\n```\n"
    assert drg.has_review_block(body) is False


def test_shorter_backtick_run_does_not_close_a_longer_fence():
    body = (
        "````markdown\n"
        "```\n"
        "**Review:** rounds 1 (heads abc)\n"
        "````\n"
    )
    assert drg.has_review_block(body) is False


@pytest.mark.parametrize(
    "indent",
    [
        pytest.param("    ", id="four-spaces"),
        pytest.param("\t", id="tab"),
    ],
)
@pytest.mark.parametrize(
    "review_line",
    [
        pytest.param("## Review", id="markdown-heading"),
        pytest.param("**Review:**", id="bold-heading"),
        pytest.param(
            "**Review:** fresh-reviewer: no findings",
            id="same-line-fresh-reviewer",
        ),
        pytest.param(
            "**Review:** rounds 1 (heads abc)",
            id="same-line-rounds",
        ),
    ],
)
def test_each_accepted_review_form_inside_indented_list_fence_does_not_satisfy_the_check(
    indent, review_line
):
    body = (
        f"- example\n{indent}```markdown\n"
        f"{indent}{review_line}\n"
        f"{indent}```\n"
    )
    assert drg.has_review_block(body) is False


def test_backtick_in_backtick_fence_info_string_does_not_open_a_fence():
    body = "```foo`bar\n## Review\n"
    assert drg.has_review_block(body) is True


def test_backtick_fence_prose_line_does_not_hide_a_real_rounds_form():
    body = "```code``` is how you write it\n**Review:** rounds 1 (heads abc)\n"
    assert drg.has_review_block(body) is True


def test_backtick_in_tilde_fence_info_string_still_opens_a_fence():
    body = "~~~foo`bar\n**Review:** rounds 1 (heads abc)\n~~~\n"
    assert drg.has_review_block(body) is False


def test_backtick_closer_with_info_string_does_not_close_the_fence():
    body = (
        "```markdown\n"
        "```js\n"
        "**Review:** rounds 1 (heads abc)\n"
        "```\n"
    )
    assert drg.has_review_block(body) is False


@pytest.mark.parametrize(
    "separator",
    [
        pytest.param("\u2028", id="line-separator"),
        pytest.param("\u2029", id="paragraph-separator"),
        pytest.param("\x0b", id="vertical-tab"),
        pytest.param("\x0c", id="form-feed"),
        pytest.param("\x85", id="next-line"),
    ],
)
def test_non_newline_separator_cannot_fake_a_fence_closer(separator):
    body = f"```\nx{separator}```\n**Review:** rounds 1 (heads abc)\n```\n"
    assert drg.has_review_block(body) is False


def test_crlf_fences_keep_review_lines_hidden_and_close_normally():
    fenced = "```markdown\r\n**Review:** rounds 1 (heads abc)\r\n```\r\n"
    after = fenced + "**Review:** rounds 2 (heads def)\r\n"
    assert drg.has_review_block(fenced) is False
    assert drg.has_review_block(after) is True


@pytest.mark.parametrize(
    "review_line",
    [
        pytest.param("**Review:** rounds 1 (heads abc)", id="same-line-rounds"),
        pytest.param("**Review:** fresh-reviewer: no findings", id="same-line-fresh"),
        pytest.param("## Review", id="heading"),
    ],
)
def test_bare_cr_ends_a_fence_opener_line(review_line):
    # CommonMark: a bare CR is a line ending, so "```\rfoo" is an opener
    # line followed by "foo", and the fence stays open over the review line.
    body = f"```\rfoo\n{review_line}\n"
    assert drg.has_review_block(body) is False


def test_bare_cr_line_endings_close_a_fence_normally():
    body = "```\rhidden\r```\r**Review:** rounds 1 (heads abc)\r"
    assert drg.has_review_block(body) is True


def test_bare_cr_after_closed_fence_does_not_hide_a_hidden_review_line():
    body = "```\r**Review:** rounds 1 (heads abc)\r```\r"
    assert drg.has_review_block(body) is False


def test_crlf_bare_bold_review_heading_satisfies_the_check():
    assert drg.has_review_block("Implements the gate.\r\n\r\n**Review:**\r\n- fresh-reviewer: ok\r\n") is True


def test_crlf_bare_labeled_bold_review_heading_satisfies_the_check():
    assert drg.has_review_block("**Review (codex-built):**\r\n- ok\r\n") is True


def test_bare_cr_bare_bold_review_heading_satisfies_the_check():
    assert drg.has_review_block("x\r**Review:**\r- ok\r") is True


# ---------------------------------------------------------------------------
# Multiple rows: only the offending ones are named
# ---------------------------------------------------------------------------


def test_multiple_rows_only_offenders_named():
    compliant = drg.PrReadinessRecord(
        item_id="BQ13",
        is_draft=False,
        body="**Review:**\nfresh-reviewer: 0 found (0 unique · 0 shared)\n",
    )
    draft = drg.PrReadinessRecord(item_id="BQ14", is_draft=True, body="**Review:**\nfresh-reviewer: 0 found\n")
    review_less = drg.PrReadinessRecord(item_id="BQ15", is_draft=False, body="no block")
    passed, violations = drg.check_pr_readiness([compliant, draft, review_less])
    assert passed is False
    assert len(violations) == 2
    joined = "\n".join(violations)
    assert "BQ13" not in joined
    assert "BQ14" in joined
    assert "BQ15" in joined


# ---------------------------------------------------------------------------
# An empty candidate list passes trivially
# ---------------------------------------------------------------------------


def test_empty_candidate_list_passes_trivially():
    passed, violations = drg.check_pr_readiness([])
    assert passed is True
    assert violations == []


# ---------------------------------------------------------------------------
# _records_from_json — the CLI's parse seam
# ---------------------------------------------------------------------------


def test_records_from_json_parses_the_gh_pr_view_shape():
    payload = [
        {
            "item_id": "BQ16",
            "state": "OPEN",
            "isDraft": False,
            "body": "**Review:**\nx\n",
            "pr_ref": "claude-toolkit#901",
        },
        {
            "item_id": "BQ17",
            "state": "MERGED",
            "isDraft": True,
            "body": "",
        },
    ]
    records = drg._records_from_json(payload)
    assert records[0].item_id == "BQ16"
    assert records[0].state == "OPEN"
    assert records[0].is_draft is False
    assert records[0].pr_ref == "claude-toolkit#901"
    assert records[1].pr_ref == "unknown"
    assert records[1].state == "MERGED"
    assert records[1].is_draft is True


# ---------------------------------------------------------------------------
# CLI — file argument
# ---------------------------------------------------------------------------


def test_cli_prints_pass_and_exits_zero_on_a_compliant_file(tmp_path, capsys):
    payload = [{"item_id": "BQ18", "state": "OPEN", "isDraft": False, "body": "**Review:**\nx\n"}]
    records_file = tmp_path / "records.json"
    records_file.write_text(json.dumps(payload))
    exit_code = drg._main([str(records_file)])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("PASS")


def test_cli_prints_fail_and_exits_nonzero_on_a_draft_pr_in_a_file(tmp_path, capsys):
    payload = [
        {
            "item_id": "BQ19",
            "state": "OPEN",
            "isDraft": True,
            "body": "**Review:**\nx\n",
            "pr_ref": "serotine#215",
        }
    ]
    records_file = tmp_path / "records.json"
    records_file.write_text(json.dumps(payload))
    exit_code = drg._main([str(records_file)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert out.startswith("FAIL")
    assert "BQ19" in out
    assert "serotine#215" in out


def test_cli_treats_a_record_without_state_as_open_and_fails_a_draft(tmp_path, capsys):
    payload = [
        {
            "item_id": "BQ21",
            "isDraft": True,
            "body": "**Review:**\nx\n",
            "pr_ref": "serotine#216",
        }
    ]
    records_file = tmp_path / "records.json"
    records_file.write_text(json.dumps(payload))
    exit_code = drg._main([str(records_file)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert out.startswith("FAIL")
    assert "BQ21" in out
    assert "PR is still draft (isDraft: true)" in out


def test_cli_passes_a_merged_record_that_carries_a_review_block(tmp_path, capsys):
    payload = [
        {
            "item_id": "BQ22",
            "state": "MERGED",
            "isDraft": True,
            "body": "**Review:**\nx\n",
        }
    ]
    records_file = tmp_path / "records.json"
    records_file.write_text(json.dumps(payload))
    exit_code = drg._main([str(records_file)])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("PASS")


def test_cli_reports_existing_not_ready_reason_when_only_review_line_is_fenced(tmp_path, capsys):
    payload = [
        {
            "item_id": "EF16",
            "state": "OPEN",
            "isDraft": False,
            "body": "```markdown\n**Review:** rounds 1 (heads abc)\n```\n",
            "pr_ref": "claude-toolkit#905",
        }
    ]
    records_file = tmp_path / "records.json"
    records_file.write_text(json.dumps(payload))

    exit_code = drg._main([str(records_file)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert out.startswith("FAIL")
    assert "PR body carries no transcribed **Review:** block" in out


@pytest.mark.parametrize(
    "indent",
    [
        pytest.param("    ", id="four-spaces"),
        pytest.param("\t", id="tab"),
    ],
)
def test_cli_reports_existing_not_ready_reason_for_indented_list_fence(
    indent, tmp_path, capsys
):
    payload = [
        {
            "item_id": "EF16",
            "state": "OPEN",
            "isDraft": False,
            "body": (
                f"- example\n{indent}```markdown\n"
                f"{indent}**Review:** rounds 1 (heads abc)\n"
                f"{indent}```\n"
            ),
            "pr_ref": "claude-toolkit#905",
        }
    ]
    records_file = tmp_path / "records.json"
    records_file.write_text(json.dumps(payload))

    exit_code = drg._main([str(records_file)])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert out.startswith("FAIL")
    assert "PR body carries no transcribed **Review:** block" in out


# ---------------------------------------------------------------------------
# CLI — stdin (default)
# ---------------------------------------------------------------------------


def test_cli_reads_stdin_by_default(monkeypatch, capsys):
    payload = [
        {
            "item_id": "BQ20",
            "state": "OPEN",
            "isDraft": False,
            "body": "no review block here",
        }
    ]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    exit_code = drg._main([])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert out.startswith("FAIL")
    assert "BQ20" in out


def test_cli_empty_stdin_passes(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    exit_code = drg._main([])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("PASS")
