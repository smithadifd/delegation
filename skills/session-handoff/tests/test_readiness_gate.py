"""Readiness gate — the mechanical per-row check that a Queue-row's own
`contract: v3` block (chart-wave/SKILL.md § Intent contracts) plus its
Item/Constraints cell text clears five conditions before a triage seat or a
ROLL pre-spawn print may treat the row as headless-ready (Queue BX row BX1,
`<roadmaps>/wave-current.md`).

Seams under test:

  check(sot_text, row_id) -> Verdict     the external CLI-boundary seam —
                                          every fixture below drives this one
  find_row_cells(sot_text, row_id)       internal seam: table-row parse
  find_contract_block(sot_text, row_id)  internal seam: contract-block parse
  _main(argv)                            CLI seam, wired the same way as
                                          `draft_review_gate.py`'s/
                                          `origin_write_rail.py`'s

The six fixtures this row's own OUTCOME requires (§ Verification bar):

  (a) one fully READY row
  (b) fails condition 1 — AI-inferred ORIGIN
  (c) fails condition 2 — a BLOCKING question
  (d) fails condition 3 — QUESTIONS text carries the literal `SHARPEN-class`
  (e) fails condition 4 — Item/Constraints text hits the keyword list
  (f) fails condition 5 — an OUTCOME command that fails `bash -n`
      (unbalanced quote)

Plus adjacent regression fixtures for the parse seams and the CLI.

Post-review bypass regression (both lanes returned real gaps on PR #241;
codex demonstrated concrete crafted-input bypasses on conditions 1, 2 and 4
— see the `# --- post-review bypass regressions ---` sections below, one
group per condition, each fixture named after the exact crafted string the
review gave)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import readiness_gate as rg


# ---------------------------------------------------------------------------
# Fixture builder — every row needs the same Queue-table + contract-block
# shape; only the fields under test vary per fixture.
# ---------------------------------------------------------------------------


def _sot(
    row_id="BX1",
    item="**The mechanical per-row readiness gate.** A pure function.",
    who="sonnet",
    size="M",
    source="brief must-do 2",
    constraints="**full** (MC-2 — a new pure-function module with fixtures; no schema, no auth).",
    intent="CONFIRMED",
    origin=(
        'verbatim-Andrew "the sample row clears its fixture '
        'gate before lunch." (sharpen-brief roadmaps/sharpen-sample-row-'
        "2026-03-04.md § Sample criteria A6, RATIFIED 2026-03-04)"
    ),
    goal="SAMPLE — sample.md §1 (a): prints the sample card before the lunch break",
    outcome=(
        "`python3 readiness_gate.py check SOT --row BX1` prints READY or "
        "NOT-READY with every failing condition named; the fixture set "
        "passes ⊢ runnable (pytest)"
    ),
    questions="none",
    decisions="none yet",
):
    header = "| # | Item | Who | Size | Source | Constraints / gate |\n"
    header += "|---|---|---|---|---|---|\n"
    row = f"| {row_id} | {item} | {who} | {size} | {source} | {constraints} |\n"
    block = (
        f"\n**{row_id}**\n"
        "contract: v3\n"
        f"INTENT: {intent}\n"
        f"ORIGIN: {origin}\n"
        f"GOAL: {goal}\n"
        f"OUTCOME: {outcome}\n"
        f"QUESTIONS: {questions}\n"
        f"DECISIONS: {decisions}\n"
    )
    return header + row + block


# ---------------------------------------------------------------------------
# (a) a fully READY row -> passes all five conditions
# ---------------------------------------------------------------------------


def test_a_fully_ready_row_passes():
    verdict = rg.check(_sot(), "BX1")
    assert verdict.ready is True
    assert verdict.reasons == []


# ---------------------------------------------------------------------------
# (b) condition 1 — AI-inferred ORIGIN fails
# ---------------------------------------------------------------------------


def test_b_ai_inferred_origin_fails_condition_1():
    sot = _sot(
        origin="AI-inferred(from a prior finding already on the record; a bugfix of an already-confirmed rule)"
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("AI-inferred" in r for r in verdict.reasons)


def test_b2_ai_invented_origin_fails_condition_1():
    sot = _sot(origin="AI-invented")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("AI-invented" in r for r in verdict.reasons)


# ---------------------------------------------------------------------------
# (c) condition 2 — a BLOCKING question fails
# ---------------------------------------------------------------------------


def test_c_blocking_question_fails_condition_2():
    sot = _sot(
        questions="Q1 (BLOCKING): which shape ships — undecided, no default"
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("BLOCKING" in r and "Q1" in r for r in verdict.reasons)


def test_c2_defaultable_question_missing_a_default_also_fails_condition_2():
    sot = _sot(questions="Q1 (DEFAULTABLE): which shape ships — TBD later")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("Q1" in r and "default" in r for r in verdict.reasons)


def test_c3_every_question_defaultable_with_a_default_passes_condition_2():
    sot = _sot(
        questions=(
            "Q1 (DEFAULTABLE): thresholds — default 5 rows / 7 days; "
            "reversible (two constants)"
        )
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is True


# ---------------------------------------------------------------------------
# (d) condition 3 — literal `SHARPEN-class` text fails
# ---------------------------------------------------------------------------


def test_d_sharpen_class_text_fails_condition_3():
    sot = _sot(
        questions=(
            "Q1 (DEFAULTABLE): SHARPEN-class scope question — default: "
            "park it, revisit next wave"
        )
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("SHARPEN-class" in r for r in verdict.reasons)


# ---------------------------------------------------------------------------
# (e) condition 4 — Item/Constraints text hits the keyword list
# ---------------------------------------------------------------------------


def test_e_constraints_keyword_hit_fails_condition_4():
    sot = _sot(
        constraints="**full** (MC-3) — edits a launchd plist wrapper on the live box"
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("launchd" in r for r in verdict.reasons)


def test_e2_item_keyword_hit_also_fails_condition_4():
    sot = _sot(item="**Rotate the credential** used by the scoped wrapper.")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("credential" in r for r in verdict.reasons)


def test_e3_keyword_match_is_case_insensitive():
    sot = _sot(constraints="**full** (MC-1) — touches a 1Password item")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("password" in r.lower() for r in verdict.reasons)


def test_e4_previous_keywords_still_fail_condition_4_in_both_cells():
    previous_keywords = (
        "secret",
        "launchd",
        "plist",
        "wrapper",
        "force-push",
        "history rewrite",
        "production migration",
        "credential",
        "1password",
        "keychain",
    )
    for keyword in previous_keywords:
        for cell in ("item", "constraints"):
            verdict = rg.check(_sot(**{cell: f"touches a {keyword.title()} item"}), "BX1")
            assert verdict.ready is False, (keyword, cell, verdict)
            assert any("condition 4" in reason for reason in verdict.reasons), (keyword, cell, verdict)


def test_e5_generic_password_fails_condition_4():
    verdict = rg.check(_sot(constraints="touches a Password item"), "BX1")
    assert verdict.ready is False
    assert any("condition 4" in reason and "password" in reason for reason in verdict.reasons)


# ---------------------------------------------------------------------------
# (f) condition 5 — an OUTCOME command that fails `bash -n`
# ---------------------------------------------------------------------------


def test_f_outcome_command_failing_bash_n_fails_condition_5():
    sot = _sot(
        outcome='`echo "unterminated` prints an error; never executed, syntax-checked only'
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("bash -n" in r for r in verdict.reasons)


def test_f2_outcome_with_no_backticked_command_passes_condition_5():
    sot = _sot(outcome="the row ships a design doc only, no runnable command")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is True


def test_f3_outcome_command_never_executed_only_syntax_checked(tmp_path):
    """A syntactically-valid command that would fail if actually RUN (e.g. a
    missing file) must still pass condition 5 — `bash -n` never executes."""
    sot = _sot(outcome="`python3 /this/path/does/not/exist.py --row BX1` prints the verdict")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is True


def test_f4_outcome_command_is_never_actually_executed_side_effect_proof(tmp_path):
    """Stronger than f3 (codex, PR #241 review): assert the ABSENCE of a
    side effect directly, not just that the return value happens to read
    READY. A `touch <marker>` command is syntactically valid (so condition 5
    reads READY) but must never actually run — if `check_outcome_commands`
    ever executed the command instead of only syntax-checking it, the
    marker file would exist afterward."""
    marker = tmp_path / "never-created.marker"
    assert not marker.exists()
    sot = _sot(outcome=f"`touch {marker}` should never actually run this")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is True  # syntactically valid -> condition 5 passes
    assert not marker.exists(), "OUTCOME command was EXECUTED, not just syntax-checked"


# ---------------------------------------------------------------------------
# Multiple failing conditions on the same row -> every reason is named
# ---------------------------------------------------------------------------


def test_multiple_failing_conditions_all_named():
    sot = _sot(
        origin="AI-inferred(from nothing in particular)",
        constraints="**full** (MC-3) — a launchd change",
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("AI-inferred" in r for r in verdict.reasons)
    assert any("launchd" in r for r in verdict.reasons)
    assert len(verdict.reasons) >= 2


# ---------------------------------------------------------------------------
# Internal seam: find_row_cells — table-row parsing, including the escaped
# `\|` shell-pipe case the real SoT carries inside backticked commands.
# ---------------------------------------------------------------------------


def test_find_row_cells_returns_item_and_constraints():
    item, constraints = rg.find_row_cells(_sot(), "BX1")
    assert "readiness gate" in item
    assert "MC-2" in constraints


def test_find_row_cells_honors_escaped_pipe_inside_a_cell():
    sot = _sot(
        constraints="**full** (MC-2) — probe: `git grep -n readiness \\| grep -c foo` -> 0"
    )
    item, constraints = rg.find_row_cells(sot, "BX1")
    assert "grep -n readiness | grep -c foo" in constraints


def test_find_row_cells_raises_on_missing_row():
    try:
        rg.find_row_cells(_sot(), "BX99")
        assert False, "expected SotParseError"
    except rg.SotParseError:
        pass


def test_find_row_cells_does_not_confuse_a_prefix_row_id():
    """BX1 and BX10 share a prefix; the row lookup must match the WHOLE
    trimmed cell, never a substring."""
    two_rows = (
        "| # | Item | Who | Size | Source | Constraints / gate |\n"
        "|---|---|---|---|---|---|\n"
        "| BX1 | **row one** | sonnet | M | src | **full** (MC-2) |\n"
        "| BX10 | **row ten** | sonnet | M | src | **full** (MC-2) — a launchd job |\n"
    )
    item, constraints = rg.find_row_cells(two_rows, "BX1")
    assert "row one" in item
    assert "launchd" not in constraints


# ---------------------------------------------------------------------------
# Internal seam: find_contract_block — the six-key `contract: v3` grammar
# ---------------------------------------------------------------------------


def test_find_contract_block_returns_all_six_keys_in_order():
    block = rg.find_contract_block(_sot(), "BX1")
    assert list(block.keys()) == ["INTENT", "ORIGIN", "GOAL", "OUTCOME", "QUESTIONS", "DECISIONS"]
    assert block["INTENT"] == "CONFIRMED"


def test_find_contract_block_raises_on_missing_marker():
    try:
        rg.find_contract_block(_sot(), "BX99")
        assert False, "expected SotParseError"
    except rg.SotParseError:
        pass


def test_check_returns_not_ready_with_a_reason_on_missing_row_never_raises():
    """`check()` is the total external seam — a malformed/missing row is a
    NOT-READY verdict naming the parse failure, never an unhandled
    exception (D1, see PR body)."""
    verdict = rg.check(_sot(), "BX99")
    assert verdict.ready is False
    assert len(verdict.reasons) == 1
    assert "BX99" in verdict.reasons[0]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _ledger_spec(tmp_path, text, **fields):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib"))
    from ledger.store import open_ledger
    from ledger.verbs.spec import set_spec

    db = tmp_path / "ledger.db"
    with open_ledger(db) as lg:
        lg.append(kind="item.created", item_id="BX1", idempotency_key="fixture:BX1",
                  payload={"type": "ticket", "title": "Readiness fixture"})
        set_spec(lg, "BX1", {"title": "Readiness fixture", "body_md": text,
                             "size": "S", "merge_class": "MC-2", **fields})
    return db


def test_cli_prints_ready_and_exits_zero(tmp_path, capsys):
    db = _ledger_spec(tmp_path, _sot())
    exit_code = rg._main(["check", "--db", str(db), "--item", "BX1"])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("READY")


def test_cli_prints_not_ready_and_every_reason_and_exits_nonzero(tmp_path, capsys):
    db = _ledger_spec(tmp_path, _sot(origin="AI-invented"))
    exit_code = rg._main(["check", "--db", str(db), "--item", "BX1"])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert out.startswith("NOT-READY")
    assert "AI-invented" in out


def test_cli_refuses_sensitive_keyword_in_title_only(tmp_path, capsys):
    db = _ledger_spec(tmp_path, _sot(), title="Rotate launchd configuration")
    exit_code = rg._main(["check", "--item", "BX1", "--db", str(db)])
    out = capsys.readouterr().out
    assert exit_code == 1, out
    assert out.startswith("NOT-READY")
    assert "condition 4: spec/title/acceptance text touches keyword(s): launchd" in out


def test_cli_refuses_sensitive_keyword_in_acceptance_only(tmp_path, capsys):
    db = _ledger_spec(tmp_path, _sot(), acceptance="Rotate credential")
    exit_code = rg._main(["check", "--item", "BX1", "--db", str(db)])
    out = capsys.readouterr().out
    assert exit_code == 1, out
    assert out.startswith("NOT-READY")
    assert "condition 4: spec/title/acceptance text touches keyword(s): credential" in out


# Independent, hand-written literal list — NOT derived from `rg.KEYWORDS`
# (codex, PR #241 review: the prior version asserted against the same
# constant the code under test reads, so omitting a keyword from BOTH the
# constant and the printed output would still pass). The maintained list is
# a superset of the brief's list: "password" also covers the product word.
# A future edit that silently drops one of these words is a real failure,
# not a tautology.
_BRIEF_REQUIRED_KEYWORDS = [
    "secret",
    "launchd",
    "plist",
    "wrapper",
    "force-push",
    "history rewrite",
    "production migration",
    "credential",
    "password",
    "keychain",
]


def test_cli_always_prints_the_maintained_keyword_list_on_ready():
    sot = _sot()
    verdict = rg.check(sot, "BX1")
    printed = rg.format_verdict(verdict)
    for kw in _BRIEF_REQUIRED_KEYWORDS:
        assert kw in printed


def test_cli_always_prints_the_maintained_keyword_list_on_not_ready():
    sot = _sot(origin="AI-invented")
    verdict = rg.check(sot, "BX1")
    printed = rg.format_verdict(verdict)
    for kw in _BRIEF_REQUIRED_KEYWORDS:
        assert kw in printed


# ===========================================================================
# Post-review bypass regressions (PR #241 — codex fail-open findings on
# conditions 1, 2 and 4). Every fixture below is named after, and uses
# verbatim, the exact crafted string the review gave; each one FAILED to
# fail (i.e. incorrectly read READY) under the pre-fix implementation.
# ===========================================================================

# ---------------------------------------------------------------------------
# Condition 1 (ORIGIN) bypass regressions
# ---------------------------------------------------------------------------


def test_bypass1_fabricated_ai_inferred_wrapping_structured_election_fails():
    """`AI-Inferred(from structured-election(fake) 2026-09-02)` — wrong-case
    `AI-Inferred` plus a fabricated `structured-election(` substring and a
    real-looking date. The OLD check matched `structured-election(` as a
    bare substring anywhere in the value and then found a date -> READY.
    Must fail: this is not a recognized leading form at all."""
    sot = _sot(origin="AI-Inferred(from structured-election(fake) 2026-09-02)")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 1" in r for r in verdict.reasons)


def test_bypass2_structured_election_with_unratified_substring_fails():
    """`structured-election(x) UNRATIFIED brief` — the OLD check matched
    the substring `RATIFIED` INSIDE `UNRATIFIED` and passed with no real
    date or reference at all. Must fail."""
    sot = _sot(origin="structured-election(x) UNRATIFIED brief")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 1" in r for r in verdict.reasons)


def test_bypass3_verbatim_andrew_with_no_actual_quote_fails():
    """`verbatim-Andrew no-quote 2026-09-02` — no real quoted span of
    Andrew's own words, just a bare date. The OLD check accepted any
    verbatim-Andrew-prefixed value carrying a date, quote or not. Must
    fail: verbatim-Andrew REQUIRES an actual `"..."` quoted span."""
    sot = _sot(origin="verbatim-Andrew no-quote 2026-09-02")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 1" in r and "quot" in r for r in verdict.reasons)


def test_bypass_condition1_real_ratified_verbatim_andrew_still_passes():
    """Positive control: the BX1-style form must still pass after the
    anchoring fix — a quoted span, a full ref, `RATIFIED <date>` (the words,
    path and dates are invented)."""
    origin = (
        'verbatim-Andrew "the sample row clears its fixture '
        'gate before lunch." (sharpen-brief roadmaps/sharpen-sample-row-'
        "2026-03-04.md § Sample criteria A6, RATIFIED 2026-03-04)"
    )
    assert rg.check_origin(origin) == []


def test_bypass_condition1_real_bare_structured_election_still_passes():
    """Positive control: a real structured-election with no verbatim-Andrew
    quote at all (BX19's shape) — leading token, five-field record, a real
    date — must still pass."""
    origin = (
        'structured-election(AskUserQuestion) — elected "Print as drawn '
        '(Recommended)" · description "..." · question "..." · 2026-09-02 · '
        "rejected: Print it in blue · Leave it out for now"
    )
    assert rg.check_origin(origin) == []


def test_bypass_condition1_dated_source_without_ratified_still_passes():
    """Positive control: a real dated-Andrew-source form with NO literal
    `RATIFIED` token at all (BX15's shape: a resolved needs-you.md line) —
    a real quote plus a bare date — must still pass (the brief's "OR a
    dated Andrew source" branch, not just the RATIFIED branch)."""
    origin = (
        'verbatim-Andrew "North -> South -> Stop." (needs-you.md § NY-900, '
        "resolved 2026-03-04 at session #900)"
    )
    assert rg.check_origin(origin) == []


def test_bypass_condition1_sharpen_transcript_form_recognized():
    """The fifth ORIGIN form (`delegation-loop.md` § v3, added 2026-08-19)
    — a `/sharpen` interview answer, CONFIRMED-bearing the same as
    verbatim-Andrew/structured-election. Recognized here per the
    coordinator's explicit direction to conform to delegation-loop.md § v3
    (chart-wave/SKILL.md's own 4-form summary is stale — see PR body D5)."""
    origin = (
        'sharpen-transcript — elected "shape as answered" · description '
        '"in full" · question "text" · 2026-08-19 · rejected: none'
    )
    assert rg.check_origin(origin) == []


def test_bypass_condition1_sharpen_transcript_with_no_date_fails():
    origin = "sharpen-transcript — no date anywhere in this record"
    reasons = rg.check_origin(origin)
    assert reasons != []


# ---------------------------------------------------------------------------
# Condition 2 (QUESTIONS) bypass regressions
# ---------------------------------------------------------------------------


def test_bypass4_wrong_bracket_type_is_invisible_to_the_old_regex_fails():
    """`Q1 [BLOCKING]: undecided` — square brackets, not parens. The OLD
    `Qn(...)` regex simply never matched this at all, so zero entries were
    found and the field silently passed. Must fail: a bare `Qn` marker not
    immediately followed by `(` makes the whole field unparseable."""
    sot = _sot(questions="Q1 [BLOCKING]: undecided")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 2" in r for r in verdict.reasons)


def test_bypass5_not_defaultable_substring_match_fails():
    """`Q1 (NOT DEFAULTABLE): default x` — the OLD check used
    `"DEFAULTABLE" in qtype.upper()`, a substring match that `NOT
    DEFAULTABLE` satisfies. Must fail: the type token must equal
    `DEFAULTABLE` exactly, not merely contain it."""
    sot = _sot(questions="Q1 (NOT DEFAULTABLE): default x")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 2" in r for r in verdict.reasons)


def test_bypass6_the_word_default_with_no_affirmative_value_fails():
    """`Q1 (DEFAULTABLE): there is no default` — the OLD check only tested
    for the substring `default` appearing anywhere in the clause, which
    `no default` satisfies despite stating the opposite. Must fail: a
    negation word (`no`/`not`/`without`) directly before `default` never
    counts as an affirmatively-stated value."""
    sot = _sot(questions="Q1 (DEFAULTABLE): there is no default")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 2" in r and "Q1" in r for r in verdict.reasons)


def test_bypass_condition2_default_no_as_a_real_value_still_passes():
    """Positive control (BC1's real shape, `wave-current.md:1097`):
    `Default: NO — ship the active indicator only, keep the order`. `NO`
    here is a real, affirmatively-stated boolean default value, not the
    negation phrase `no default` — must NOT be caught by the bypass-6 fix."""
    questions = (
        "Q1 (DEFAULTABLE): also reorder /chronic-lateness out of the "
        "prominent 2nd nav slot? Default: NO — ship the active indicator "
        "only, keep the order (reversible: one array edit)"
    )
    assert rg.check_questions(questions) == []


def test_bypass_condition2_compound_blocking_annotations_still_fail():
    """Positive control (real shapes): `Q1 (BLOCKING, ELECTION-class)` and
    `Q1 (BLOCKING → ANSWERED 2026-08-29)` both still classify as
    BLOCKING (first-token extraction), not as "unparseable"."""
    for questions in (
        "Q1 (BLOCKING, ELECTION-class): which sanctioned mechanism ships",
        "Q1 (BLOCKING → ANSWERED 2026-08-29): gate it behind its first signal",
    ):
        reasons = rg.check_questions(questions)
        assert any("BLOCKING" in r for r in reasons), questions


def test_bypass_condition2_multi_question_real_shape_still_parses():
    """Positive control: a real multi-question field, `·`-separated,
    every entry DEFAULTABLE with a real default — must still pass."""
    questions = (
        "Q1 (DEFAULTABLE): thresholds — default 5 rows / 7 days; "
        "reversible (two constants) · Q2 (DEFAULTABLE): home file "
        "path — default skills/orchestrate/references/codex-exec-"
        "form.md; reversible"
    )
    assert rg.check_questions(questions) == []


# ---------------------------------------------------------------------------
# Condition 4 (keyword scan) bypass regression — table-cell miscounting
# ---------------------------------------------------------------------------


def test_bypass7_extra_unescaped_pipe_shifts_constraints_out_of_scan_range():
    """An extra, genuinely unescaped `|` gives the row 9 cells instead of
    the well-formed 8 — the OLD code only required `>= 8` cells and always
    read positions 2/6, so the real `launchd wrapper` text (pushed to
    position 7 by the extra column) was silently never scanned and the row
    read READY. Must NOT read READY: an 8-cell-shaped row is now REQUIRED
    (D6) — this row is a parse failure, not a silent miss."""
    sot = (
        "| # | Item | Who | Size | Source | Constraints / gate |\n"
        "|---|---|---|---|---|---|\n"
        "| BX1 | safe | who | M | src | safe | launchd wrapper |\n"
        "\n**BX1**\n"
        "contract: v3\n"
        "INTENT: CONFIRMED\n"
        'ORIGIN: verbatim-Andrew "quote" (ref, RATIFIED 2026-09-02)\n'
        "GOAL: GROWTH\n"
        "OUTCOME: `echo hi` prints hi\n"
        "QUESTIONS: none\n"
        "DECISIONS: none yet\n"
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False, "malformed 9-cell row must never silently read READY"
    # Whichever way it fails, it must NOT be because it silently accepted
    # the miscounted row as clean.
    joined = " ".join(verdict.reasons)
    assert "launchd" in joined.lower() or "could not parse" in joined.lower()


def test_find_row_cells_rejects_a_row_with_too_many_cells():
    sot = (
        "| # | Item | Who | Size | Source | Constraints / gate |\n"
        "|---|---|---|---|---|---|\n"
        "| BX1 | safe | who | M | src | safe | launchd wrapper |\n"
    )
    try:
        rg.find_row_cells(sot, "BX1")
        assert False, "expected SotParseError on a 9-cell row"
    except rg.SotParseError:
        pass


# ===========================================================================
# Round 3 post-review bypass regressions (PR #241, codex third pass — 6 more
# MAJOR findings on top of round 2's fixes). Named after the exact crafted
# strings the review gave.
# ===========================================================================

# ---------------------------------------------------------------------------
# Round 3 #1 — ORIGIN validation still prefix-only (no full grammar / no
# real calendar-date validation)
# ---------------------------------------------------------------------------


def test_r3bypass1_structured_election_fabricated_invalid_date_fails():
    """`structured-election() fabricated 2026-02-30` — empty instrument,
    no five-field record, and 2026-02-30 isn't a real calendar date
    (February never has 30 days) even though it's digit-shape-valid."""
    sot = _sot(origin="structured-election() fabricated 2026-02-30")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 1" in r for r in verdict.reasons)


def test_r3bypass1b_sharpen_transcript_nonsense_fails():
    sot = _sot(origin="sharpen-transcript nonsense 2026-09-02")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 1" in r for r in verdict.reasons)


def test_r3bypass1c_verbatim_andrew_invalid_calendar_date_fails():
    """`verbatim-Andrew junk "quote" junk 2026-99-99` — has a real quoted
    span, but 2026-99-99 is not shaped like a real date at all (month 99),
    and no OTHER real date exists anywhere in the value."""
    sot = _sot(origin='verbatim-Andrew junk "quote" junk 2026-99-99')
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 1" in r for r in verdict.reasons)


def test_r3bypass_condition1_real_five_field_structured_election_still_passes():
    origin = (
        'structured-election(AskUserQuestion) — elected "Print as drawn '
        '(Recommended)" · description "Print it as a single S card." · '
        'question "Blue for the sample it is. What happens to NY-900?" · '
        "2026-09-02 · rejected: Carry to the next sample sheet"
    )
    assert rg.check_origin(origin) == []


# ---------------------------------------------------------------------------
# Round 3 #2 — RATIFIED matching not structurally sound (negated compounds
# pass, valid punctuation forms rejected)
# ---------------------------------------------------------------------------


def test_r3bypass2a_un_ratified_hyphen_compound_fails():
    """The negated compound is followed by a REAL date with just
    whitespace between (the exact shape the old `\\bRATIFIED\\s+<date>`
    regex would wrongly accept, since `\\b` fires at the hyphen-to-letter
    transition) — and no verbatim-Andrew quote at all, so this must fail
    on both the missing-quote leg AND the negated-RATIFIED leg."""
    sot = _sot(
        origin='verbatim-Andrew junk "quote" junk (UN-RATIFIED 2026-09-02, no real ref at all)'
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False


def test_r3bypass2b_de_ratified_hyphen_compound_fails():
    sot = _sot(
        origin='verbatim-Andrew junk "quote" junk (DE-RATIFIED 2026-09-02, no real ref at all)'
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False


def test_r3bypass2c_not_ratified_space_compound_fails():
    sot = _sot(
        origin='verbatim-Andrew junk "quote" junk (NOT RATIFIED 2026-09-02, no real ref at all)'
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False


def test_r3bypass2_has_ratified_or_dated_ref_rejects_all_negated_compounds():
    """Unit-level proof, at the internal seam: none of the negated forms —
    including their trailing REAL date, which must not leak through the
    'any bare date anywhere' fallback either, since that date's only
    attachment in the string is to a negated ratification attempt — are
    read as a valid ref."""
    for negated in (
        "UN-RATIFIED 2026-09-02",
        "DE-RATIFIED 2026-09-02",
        "NOT RATIFIED 2026-09-02",
        "UNRATIFIED 2026-09-02",
    ):
        assert rg._has_ratified_or_dated_ref(negated) is False, negated


def test_r3bypass2d_ratified_with_comma_punctuation_still_passes():
    """`RATIFIED, 2026-09-02` — a real, valid punctuation form (comma
    between the token and the date) must still pass."""
    origin = 'verbatim-Andrew "real quote" (ref, RATIFIED, 2026-09-02)'
    assert rg.check_origin(origin) == []


# ---------------------------------------------------------------------------
# Round 3 #3 — QUESTIONS field parsing still not fully anchored (missing
# colon, malformed type with valid substring)
# ---------------------------------------------------------------------------


def test_r3bypass3a_missing_colon_fails():
    sot = _sot(questions="Q1(DEFAULTABLE) default yes")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 2" in r for r in verdict.reasons)


def test_r3bypass3b_malformed_type_with_valid_substring_fails():
    """`Q1(DEFAULTABLE garbage): default yes` — a bare space then more
    letters after the type token is not a recognized real-world
    continuation (unlike a comma or an arrow, which real rows use)."""
    sot = _sot(questions="Q1(DEFAULTABLE garbage): default yes")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 2" in r for r in verdict.reasons)


def test_r3bypass_condition2_real_compound_annotations_still_pass_or_fail_correctly():
    """Positive control: real compound annotations (comma / arrow
    continuations) must still classify correctly, not become collateral
    damage from the stricter malformed-type check."""
    blocking_forms = [
        "Q1 (BLOCKING, ELECTION-class): which sanctioned mechanism ships",
        "Q1 (BLOCKING → ANSWERED 2026-08-29): gate it behind its first signal",
    ]
    for questions in blocking_forms:
        reasons = rg.check_questions(questions)
        assert any("BLOCKING" in r for r in reasons), questions
    assert rg.check_questions("Q1 (DEFAULTABLE): thresholds — default 5 rows / 7 days") == []


# ---------------------------------------------------------------------------
# Round 3 #4 — affirmative-default heuristic accepts explicit-absence
# statements
# ---------------------------------------------------------------------------


def test_r3bypass4a_default_does_not_exist_fails():
    sot = _sot(questions="Q1 (DEFAULTABLE): the default does not exist")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 2" in r for r in verdict.reasons)


def test_r3bypass4b_default_value_absent_fails():
    sot = _sot(questions="Q1 (DEFAULTABLE): default value absent")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 2" in r for r in verdict.reasons)


def test_r3bypass_condition2_default_no_as_a_real_value_STILL_passes():
    """Re-confirm round 2's positive control survives round 3's stricter
    after-word negation check too."""
    questions = "Q1 (DEFAULTABLE): also reorder the nav slot? Default: NO — ship the active indicator only"
    assert rg.check_questions(questions) == []


# ---------------------------------------------------------------------------
# Round 3 #5 — pipe-escaping ignores backslash parity
# ---------------------------------------------------------------------------


def test_r3bypass5_doubled_backslash_before_pipe_is_not_an_escape():
    """A row carrying a DOUBLED backslash IMMEDIATELY before a pipe (no
    space) is an escaped backslash (an EVEN count), NOT an escaped pipe —
    the pipe IS a real column separator and must be counted as a split
    point. Round 2's `(?<!\\)\\|` lookbehind only ever checks the single
    character directly before the pipe, so it wrongly treats ANY
    backslash there as escaping — even a second one that actually pairs
    with the first (round 3, PR #241 review, codex)."""
    line = r"| BX1 | item text | who | M | src\\| launchd wrapper here |"
    cells = rg._split_table_row(line)
    assert len(cells) == 8, cells
    assert any("launchd" in c for c in cells)


def test_r3bypass5_single_backslash_before_pipe_is_still_an_escape():
    """One backslash (odd count) before a pipe IS a real escape — the
    pipe stays inside its cell, unchanged from round 2's fix."""
    line = r"| BX1 | item text | who | M | probe: `a \| b` | safe text |"
    cells = rg._split_table_row(line)
    assert len(cells) == 8
    assert "a | b" in cells[5]


def test_r3bypass5_triple_backslash_before_pipe_is_an_escape():
    """Three backslashes (odd count) before a pipe: the pipe IS escaped
    (the third backslash escapes it), same as a single backslash."""
    line = r"| BX1 | item text | who | M | probe: `a \\\| b` | safe text |"
    cells = rg._split_table_row(line)
    assert len(cells) == 8


# ---------------------------------------------------------------------------
# Round 3 #6 — row lookup isn't bound to the actual Queue table
# ---------------------------------------------------------------------------


def test_r3bypass6_decoy_row_before_the_real_queue_table_is_rejected():
    """A decoy 8-cell row sharing the target's row id, sitting OUTSIDE any
    real Queue-shaped table (no real header+separator above it), must
    never be read as the row — only rows inside an actual
    `| # | Item | ... |` table body count."""
    decoy_then_real = (
        "some unrelated prose line\n"
        "| BX1 | DECOY safe text | who | M | src | safe (no keyword here) |\n"
        "\n"
        + _sot()
    )
    item, constraints = rg.find_row_cells(decoy_then_real, "BX1")
    assert "DECOY" not in item


def test_r3bypass6_duplicate_rows_across_queue_tables_raises_not_silently_picks_first():
    """Two DIFFERENT, real, well-formed Queue tables both carrying a row
    for the same id is an unresolvable ambiguity from this module's
    parsing-only vantage point — must raise, never silently prefer
    whichever one happens to come first in the file (D9, PR body)."""
    one_table = _sot()
    two_tables = one_table + "\n" + one_table
    try:
        rg.find_row_cells(two_tables, "BX1")
        assert False, "expected SotParseError on an ambiguous duplicate row id"
    except rg.SotParseError:
        pass


# ===========================================================================
# Round 4 post-review bypass regressions (PR #241, codex fourth pass — 5
# more findings, one of them a disputed convergence call with a real-usage
# argument, not adversarial-only).
# ===========================================================================

# ---------------------------------------------------------------------------
# Round 4 #1 — negation immunity incomplete (natural phrasings + underscore)
# ---------------------------------------------------------------------------


def test_r4bypass1a_not_yet_ratified_fails():
    """'NOT YET RATIFIED, 2026-09-02' — a two-word negation ('NOT' two
    tokens back from RATIFIED, with 'YET' between) is plausible REAL text
    given how carefully delegation-loop.md distinguishes ratified-vs-not."""
    assert rg._has_ratified_or_dated_ref("NOT YET RATIFIED, 2026-09-02") is False


def test_r4bypass1b_not_ratified_as_of_date_fails():
    """'NOT RATIFIED as of 2026-09-02' — the date is not IMMEDIATELY
    adjacent to RATIFIED (separated by 'as of'), so it must not leak
    through the bare-date fallback as an independent, unrelated source."""
    assert rg._has_ratified_or_dated_ref("NOT RATIFIED as of 2026-09-02") is False


def test_r4bypass1c_underscore_joined_not_ratified_fails():
    assert rg._has_ratified_or_dated_ref("NOT_RATIFIED, 2026-09-02") is False


def test_r4bypass1_positive_controls_still_pass():
    """Every round-2/round-3 positive control must still pass after the
    more structural clause-scoped rewrite."""
    assert rg._has_ratified_or_dated_ref(
        '(sharpen-brief roadmaps/sharpen-sample-row-2026-03-04.md '
        "§ Sample criteria A6, RATIFIED 2026-03-04)"
    ) is True
    assert rg._has_ratified_or_dated_ref("ref, RATIFIED, 2026-09-02") is True
    assert rg._has_ratified_or_dated_ref(
        "needs-you.md § NY-900, resolved 2026-03-04 at session #900"
    ) is True  # dated source, no RATIFIED token at all


def test_r4bypass1_end_to_end_via_check_origin():
    sot = _sot(
        origin='verbatim-Andrew junk "quote" junk (NOT YET RATIFIED, 2026-09-02, no real ref)'
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False


# ---------------------------------------------------------------------------
# Round 4 #2 — five-field grammar only non-emptiness-checked, not shape
# ---------------------------------------------------------------------------


def test_r4bypass2_garbage_description_and_question_fields_fail():
    origin = (
        'structured-election(x) — elected "x" · garbage · garbage · '
        "2026-09-02 · rejected: y"
    )
    ok, reason = rg._parse_five_field_record(origin[len("structured-election(x) — "):])
    assert ok is False
    assert "description" in reason or "question" in reason


def test_r4bypass2_end_to_end_via_check_origin():
    sot = _sot(
        origin=(
            'structured-election(x) — elected "x" · garbage · garbage · '
            "2026-09-02 · rejected: y"
        )
    )
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 1" in r for r in verdict.reasons)


def test_r4bypass2_real_labeled_shape_still_passes():
    origin = (
        'structured-election(AskUserQuestion) — elected "Approve as drawn" '
        '· description "I mark STATUS: RATIFIED 2026-09-02." · question '
        '"Approve?" (full text at the sample\'s STATUS line) · 2026-09-02 · '
        "rejected: Approve with edits"
    )
    assert rg.check_origin(origin) == []


# ---------------------------------------------------------------------------
# Round 4 #3 — type-matching bypassable via a conflicting continuation
# ---------------------------------------------------------------------------


def test_r4bypass3a_defaultable_comma_blocking_conflict_rejected():
    assert rg._classify_type_token("DEFAULTABLE, BLOCKING") is None


def test_r4bypass3b_defaultable_arrow_blocking_conflict_rejected():
    assert rg._classify_type_token("DEFAULTABLE → BLOCKING") is None


def test_r4bypass3_end_to_end_via_check_questions():
    sot = _sot(questions="Q1(DEFAULTABLE, BLOCKING): default yes")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 2" in r for r in verdict.reasons)

    sot2 = _sot(questions="Q1(DEFAULTABLE → BLOCKING): default yes")
    verdict2 = rg.check(sot2, "BX1")
    assert verdict2.ready is False
    assert any("condition 2" in r for r in verdict2.reasons)


def test_r4bypass3_real_non_conflicting_continuations_still_classify():
    assert rg._classify_type_token("BLOCKING, ELECTION-class") == "BLOCKING"
    assert rg._classify_type_token("BLOCKING → ANSWERED 2026-08-29") == "BLOCKING"
    assert rg._classify_type_token("DEFAULTABLE") == "DEFAULTABLE"


# ---------------------------------------------------------------------------
# Round 4 #4 [disputed convergence, real-usage] — affirmative-default
# heuristic misfires on plausible CHART-authored placeholder wording
# ---------------------------------------------------------------------------


def test_r4bypass4a_default_remains_undecided_fails():
    assert rg._clause_states_an_affirmative_default("the default remains undecided") is False


def test_r4bypass4b_default_tbd_fails():
    assert rg._clause_states_an_affirmative_default("default TBD") is False


def test_r4bypass4_end_to_end_via_check():
    sot = _sot(questions="Q1 (DEFAULTABLE): which shape ships — the default remains undecided")
    verdict = rg.check(sot, "BX1")
    assert verdict.ready is False
    assert any("condition 2" in r for r in verdict.reasons)

    sot2 = _sot(questions="Q1 (DEFAULTABLE): which shape ships — default TBD")
    verdict2 = rg.check(sot2, "BX1")
    assert verdict2.ready is False
    assert any("condition 2" in r for r in verdict2.reasons)


def test_r4bypass4_positive_controls_still_pass():
    """Every earlier round's real/positive-control default phrasing must
    still pass the broadened heuristic."""
    assert rg._clause_states_an_affirmative_default("Default: NO — ship the active indicator only") is True
    assert rg._clause_states_an_affirmative_default("default 5 rows / 7 days") is True
    assert rg._clause_states_an_affirmative_default("there is no default") is False
    assert rg._clause_states_an_affirmative_default("the default does not exist") is False
    assert rg._clause_states_an_affirmative_default("default value absent") is False


# ---------------------------------------------------------------------------
# Round 4 #5 — contract-block lookup inconsistent with the Queue-row fix
# (silently picks first match instead of raising on ambiguity)
# ---------------------------------------------------------------------------


def test_r4bypass5_duplicate_contract_blocks_raises_not_silently_picks_first():
    one = _sot()
    two_blocks = one + "\n" + one
    try:
        rg.find_contract_block(two_blocks, "BX1")
        assert False, "expected SotParseError on duplicate contract: v3 blocks"
    except rg.SotParseError:
        pass


def test_r4bypass5_single_contract_block_still_works():
    block = rg.find_contract_block(_sot(), "BX1")
    assert block["INTENT"] == "CONFIRMED"


@pytest.mark.parametrize("person,other", [("Andrew", "Morgan2"), ("Morgan2", "Andrew")])
def test_configured_person_origin(monkeypatch, tmp_path, person, other):
    monkeypatch.setenv("ORIGIN_PERSON", person)
    monkeypatch.setenv("HOME", str(tmp_path))
    script = Path(rg.__file__)
    probe = f"""
import runpy
gate = runpy.run_path({str(script)!r})
assert gate['check_origin']('verbatim-{other} "Ship it" (2026-09-02)'), 'foreign person accepted'
assert gate['check_origin']('verbatim-{person} "Ship it" (2026-09-02)') == [], 'configured person refused'
assert gate['check_origin']('verbatim-{person}-suffix "Ship it" (2026-09-02)') == [], 'word boundary narrowed'
assert gate['check_origin']('verbatim-{person}Extra "Ship it" (2026-09-02)'), 'word boundary widened'
"""
    result = subprocess.run([sys.executable, "-c", probe], env=os.environ.copy(), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_table_free_contract_is_ready():
    text = _sot().split("\n**BX1**", 1)[1]
    verdict = rg.check("**BX1**" + text, "BX1")
    assert verdict.ready, verdict.reasons


def test_table_free_sensitive_scope_is_not_ready():
    text = _sot().split("\n**BX1**", 1)[1]
    verdict = rg.check("credential rotation\n\n**BX1**" + text, "BX1")
    assert not verdict.ready and any("condition 4" in reason for reason in verdict.reasons)
