#!/usr/bin/env python3
"""PR-count prose auto-diff — session-handoff's close-time check that a
close's own printed PR-total prose agrees with its own per-item outcome
table (NY-29(c); `<roadmaps>/needs-you.md` § NY-29, elected
at session #225).

Normative sources:
  `<roadmaps>/needs-you.md` § NY-29 — "(c) a close's PR-count prose
    auto-diffed against its own merge table," charted after the session #221
    incident: the (FU) ROLL Queue BO ledger stamp's own headline sentence
    read "... landed at recommend rung across 15 PRs in 4 repos (serotine
    ×7 incl. one live-directed follow-up, claude-toolkit ×6, foundry ×1,
    feed-condenser ×1) ..." — a hand-carried repo-group tally (7+6+1+1=15)
    that was never actually counted against the real per-item list. The
    true count was 16: the toolkit sub-count undercounted by one (six
    named, seven actually merged — `wave-current.md` § Session #222's own
    retro line: "the (FV) block says 'THE 15 PRs' and enumerates 16 (#221's
    ledger counted claude-toolkit ×6; it was ×7)"). Nobody caught the
    mismatch until the next session's own merge-sitting kickoff, which had
    independently derived 16, read the two headlines side by side, and
    filed it as an inherited-claim delta.
  `wave-current.md` § Session #223 SWEEP #45, CHART input (e) — the fix this
    row charters: the (FV) block said 15 PRs and listed 16, so the list a
    close emits is counted mechanically before any total is written, and
    the count is printed. This module is that count, mechanized.
  `skills/session-handoff/SKILL.md` § 3 (Stamp the
    just-completed session) — the close-time step that runs this check on
    the header/summary prose it is about to print, against the per-item
    outcome table step 3 has already built from live recon (step 2). The
    check runs BEFORE the ledger stamp lands, in the same "mechanized,
    before landing" family as `origin_write_rail.py` and
    `registry_write_rail.py`.
  `skills/session-handoff/references/ledger-formats.md`
    § *The outcome table* — the five outcomes (DONE / DEFERRED / BLOCKED /
    ROUTED / HELD) and what each row's record carries; only a DONE row
    ordinarily names a PR, but this module places no such restriction on
    the caller — it counts whatever `pr_refs` the caller attaches to each
    row's record.

Why a diff-of-the-*prose* check, not a diff-of-the-*rendered-text* check
(unlike its three write-rail siblings): the #221 defect was NOT a diff
grep could have caught. The flawed sentence was internally self-consistent
as WRITTEN (7+6+1+1 really does equal 15) — the bug was that the tally
itself was hand-carried from memory rather than counted from the real
per-item list this same close had already derived in step 2's recon. A
grep over the diff's added lines has no access to "what the real list was"
— only the close itself does, at the moment step 3 builds the per-item
outcome table. So this module's pure-function core takes that real,
already-derived list as its second argument (the caller assembles it from
step 2's live recon — the same live-PR knowledge step 3 already needs to
write each row's DONE record — never a fresh `gh` call this module makes
or a test mocks): the division of labor `draft_review_gate.py` (NY-29(a))
already established for this same row-of-three.

Post-review fix (PR #216, both the fresh reviewer and an independent review
found this): the original `_PR_COUNT_CLAIM_RE` required "PRs" to sit
immediately next to the "in"/"across" connector, so it silently returned
`None` (read as "no claim, nothing to check") on every real merge-sitting
close — session #188 ("7/7 PRs MERGED across 4 repos"), #192 ("9/9 PRs
MERGED across 4 repos"), #196 ("7/7 PRs merged across 5 repos") — the
exact "no claim found -> silent false PASS" failure this row exists to
prevent, and precisely the highest-stakes close type (the one that
actually lands PRs). Fixed two ways: (1) the pattern now tolerates up to
three words between "PRs" and the connector, non-greedy so it never
swallows the connector itself; (2) a `None` parse result is no longer
automatically a pass — `_looks_like_unparsed_pr_count_claim` fails the
check closed whenever PR-count-shaped language survives near a repo
count that the strict pattern still could not parse (e.g. "PRs MERGED in
the binding order across N repos"), rather than ever guessing or staying
silent.

Path vocabulary (CS4, D1): `<roadmaps>`, `<standards>`, `<decisions>` are
`harness_root`'s subkeys (`skills/_lib/harness_root.py` — env `HARNESS_ROOT`
> `config.json`'s `harness_root` > the resolver's default), resolved for this
skill by `harness_paths.py`; the bare names are `config.json`'s own keys.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Matches the close's own "<N> PRs ... in/across <M> repos" headline claim —
# the shape every prior close in `wave-current.md` uses (with or without a
# "draft" qualifier, and with or without a verb between the count and the
# connector): "15 PRs in 4 repos", "16 draft PRs across 8 repos", "7 draft
# PRs in 4 repos", "7/7 PRs MERGED across 4 repos" (the merge-sitting close
# type's own convention — session #188/#192/#196, all real), "9/9 PRs
# MERGED across 4 repos".
#
# `(?<![\d/])(?P<num>\d+)(?:/(?P=num))?` — the leading count is either a
# bare integer or an "N/N" fraction whose two halves are IDENTICAL (a
# backreference, not a second capture group): a merge-sitting close reports
# "all N of N merged" as "N/N", and this is the only fraction shape ever
# observed. A genuinely mismatched fraction ("18/20 PRs...", nothing merges
# partially in the observed corpus) deliberately does NOT match here — this
# module never guesses which half of a real X/Y split "the total" means; it
# falls through to `_looks_like_unparsed_pr_count_claim` instead (fail
# closed, never a silent pick). The `(?<![\d/])` lookbehind stops the regex
# from re-anchoring on the second half of a real fraction as if it were a
# bare number of its own (`.search()` tries every start position; without
# the guard, "18/20 PRs..." would silently match starting at "20").
#
# `(?:\s+[A-Za-z][\w'-]*){0,3}?` — UP TO 3 words may sit between "PRs" and
# the connector (non-greedy: the engine takes the fewest words that still
# let "in"/"across" follow, so it never swallows the connector itself). This
# is the fix for the bug both review lanes independently found: the
# original pattern required immediate adjacency and silently returned `None`
# — a silent false PASS — on every real merge-sitting close, because ALL of
# them read "PRs MERGED across N repos" / "PRs merged across N repos", never
# bare "PRs across N repos". A phrase with a longer or stranger gap (e.g.
# "PRs MERGED in the binding order across N repos", session #222's own
# wording) still won't match this pattern — that is caught by the
# fail-closed check below instead of by trying to enumerate every verb.
_PR_COUNT_CLAIM_RE = re.compile(
    r"(?<![\d/])(?P<num>\d+)(?:/(?P=num))?\s+(?:draft\s+|recommend-rung\s+)?PRs?"
    r"(?:\s+[A-Za-z][\w'-]*){0,3}?\s+(?:in|across)\s+(?P<repos>\d+)\s+repos?",
    re.IGNORECASE,
)

# The fail-closed safety net (both review lanes' second ask): prose that
# clearly LOOKS like it is making a PR-count claim near a repo count, but
# does not match the strict pattern above, must never silently read as "no
# claim, nothing to check" — that is the exact "no claim found -> silent
# false PASS" failure mode this row exists to close, and it is precisely
# what the merge-sitting close type's own wording used to trigger. This is
# deliberately loose: any "PRs"/"PR" mention followed, within ~80
# characters and never crossing a sentence boundary, by "<digits> repo(s)"
# is enough to flag ambiguity — false positives here cost a STOP a human
# rereads; false negatives cost exactly the #221/#188/#192/#196 class of
# bug this check exists to prevent, which is the worse failure to risk.
_PR_COUNT_LOOSE_RE = re.compile(
    r"\bPRs?\b[^.\n]{0,80}?\b\d+\s+repos?\b",
    re.IGNORECASE,
)


def _looks_like_unparsed_pr_count_claim(prose: str) -> bool:
    """True iff `prose` carries PR-count-shaped language (§
    `_PR_COUNT_LOOSE_RE`) that `extract_prose_pr_total` could not parse.
    Only meaningful — and only called — once the caller already knows the
    strict parse returned `None`; a prose the strict regex DID parse is
    never "unparsed" regardless of what the loose pattern would also
    match."""
    return bool(_PR_COUNT_LOOSE_RE.search(prose))


@dataclass(frozen=True)
class LedgerItemRecord:
    """One row of the close's own per-item outcome table
    (`ledger-formats.md` § *The outcome table*), as the caller has already
    derived it from step 2's live recon — never re-derived by this module.

    `pr_refs` is zero or more `<repo>#<number>` pointers this row's own
    record names. Most rows name at most one; a row whose outcome is not
    DONE ordinarily names none. A single PR can carry more than one row
    (a bundled/multi-row PR, the `orchestrate` § *PR-body-as-record*
    shape) — those rows share the identical `pr_refs` entry, and the count
    below counts that shared PR once, not once per row."""

    item_id: str
    outcome: str = "DONE"
    pr_refs: tuple[str, ...] = field(default_factory=tuple)


def extract_prose_pr_total(prose: str) -> int | None:
    """The PR-total this close's own header/summary prose claims, or
    `None` when the prose carries no such claim `_PR_COUNT_CLAIM_RE`
    recognizes. `None` covers two DIFFERENT populations the caller must
    not conflate (`check_pr_count_autodiff` tells them apart):
    genuinely no PR-count claim at all (a PR-less DONE row, a CHART close,
    a merge sitting whose own headline counts merges rather than PRs — a
    real, legitimate silence), and PR-count-shaped language this pattern
    simply failed to parse (the failure mode this row exists to close).
    This function alone cannot distinguish the two; that is
    `_looks_like_unparsed_pr_count_claim`'s job, run only on a `None`
    result."""
    m = _PR_COUNT_CLAIM_RE.search(prose)
    return int(m.group("num")) if m else None


def distinct_pr_refs(records: list[LedgerItemRecord]) -> set[str]:
    """Every distinct PR pointer named anywhere across the per-item table —
    the real, mechanically-counted set a bundled/multi-row PR belongs to
    only once, exactly the "count the list you emit" fix this row
    charters."""
    return {ref for rec in records for ref in rec.pr_refs}


def table_pr_total(records: list[LedgerItemRecord]) -> int:
    """The per-item table's own true PR count — `len(distinct_pr_refs(...))`,
    never a hand-carried repo-group tally."""
    return len(distinct_pr_refs(records))


@dataclass(frozen=True)
class AutodiffResult:
    """The check's verdict. `message` is `None` iff `passed`; on a failure
    it names both numbers, exactly this row's own OUTCOME ("STOPS, naming
    both numbers")."""

    passed: bool
    prose_total: int | None
    table_total: int
    message: str | None = None


def check_pr_count_autodiff(prose: str, records: list[LedgerItemRecord]) -> AutodiffResult:
    """The mechanical PR-count auto-diff. Compares the close's own prose
    PR-total claims against its own per-item
    table's real, distinct-PR count (`table_pr_total`).

    **The genuine no-claim case is a pass, not a violation.** A close that
    never mentions PRs at all (a PR-less DONE row, a CHART close with
    nothing yet merged) has made no claim for this check to contradict —
    this mirrors `draft_review_gate.py`'s own "an empty records list passes
    trivially" rule: the gate enforces internal *consistency* of a claim
    that exists, it does not mandate that one be printed.

    **An UNPARSED claim fails closed — it is never treated as no claim
    (both review lanes' fix on this row's first pass).** When
    no recognized claim is found, this function does NOT
    stop there: `_looks_like_unparsed_pr_count_claim` checks whether the
    prose still carries PR-count-shaped language near a repo count. If it
    does, this is the exact "no claim found -> silent false PASS" bug the
    original version of this check shipped with — every real merge-sitting
    close (session #188 "7/7 PRs MERGED across 4 repos", #192 "9/9 PRs
    MERGED across 4 repos", #196 "7/7 PRs merged across 5 repos") silently
    passed unchecked, which is precisely the highest-stakes close type
    (the one that actually lands PRs) to leave unguarded. Only prose with
    NEITHER a parsed claim NOR PR-count-shaped language is a genuine pass.

    **A mismatch (parsed-and-wrong, or unparsed-but-shaped) fails, never
    silently** — a parsed mismatch names BOTH numbers (the prose's claimed
    total and the table's real, distinct-PR-counted total, plus the
    table's own PR list, so the close can see exactly which count to
    trust — the #221 class: "15 PRs in 4 repos" prose beside a table whose
    real, counted total was 16); an unparsed-but-shaped claim names
    neither (there is no number to compare — that IS the failure) and
    instead says so, directing the close to recount by hand or widen the
    pattern.
    """
    claims = [int(match.group("num")) for match in _PR_COUNT_CLAIM_RE.finditer(prose)]
    table_total = table_pr_total(records)

    if not claims:
        if _looks_like_unparsed_pr_count_claim(prose):
            message = (
                "PR-count claim could not be parsed: the prose appears to "
                "name a PR total near a repo count (a 'PRs'/'PR' mention "
                "followed by '<N> repo(s)') but does not match this "
                "module's recognized phrasing — failing closed rather "
                "than silently passing an unverified claim. Recount by "
                "hand against the per-item table, rewrite the sentence in "
                "the recognized '<N> PRs ... in/across <M> repos' shape, "
                "or widen _PR_COUNT_CLAIM_RE to cover this wording."
            )
            return AutodiffResult(False, None, table_total, message)
        return AutodiffResult(True, None, table_total)

    for prose_total in claims:
        if prose_total != table_total:
            refs = ", ".join(sorted(distinct_pr_refs(records))) or "(none named)"
            message = (
                f"PR-count mismatch: prose claims {prose_total} PRs; the per-item "
                f"table's own count is {table_total} distinct PR(s) — {refs}"
            )
            return AutodiffResult(False, prose_total, table_total, message)
    return AutodiffResult(True, claims[0], table_total)


def _records_from_json(payload: list[dict]) -> list[LedgerItemRecord]:
    """Parse the CLI's JSON input shape into `LedgerItemRecord`s. Each entry
    carries the row's `item_id` (mandatory — the naming key every other
    close-time check already keys on), an optional `outcome` (defaults to
    `DONE`, the only outcome that ordinarily names a PR), and an optional
    `pr_refs` list (defaults to none)."""
    records: list[LedgerItemRecord] = []
    for entry in payload:
        records.append(
            LedgerItemRecord(
                item_id=entry["item_id"],
                outcome=entry.get("outcome") or "DONE",
                pr_refs=tuple(entry.get("pr_refs") or ()),
            )
        )
    return records


def _main(argv: list[str] | None = None) -> int:
    """CLI entry point, wired the same way as `draft_review_gate.py`'s and
    its write-rail siblings: reads a JSON object from stdin or a path
    argument — `{"prose": "<the close's header/summary text>", "items":
    [{"item_id", "outcome"?, "pr_refs"?}, ...]}` — and runs
    `check_pr_count_autodiff`, printing PASS/FAIL plus the mismatch message
    on a fail. Exit code is 0 on pass, 1 on fail — a close should STOP on a
    nonzero exit exactly as it would on any other rail's, per this row's
    own OUTCOME.

    This entry point never calls `gh` itself and reads no file but the
    JSON it is given: the caller (session-handoff's step 3) is responsible
    for handing it the header/summary prose it is about to print and the
    per-item table it has already derived from step 2's live recon — the
    same division of labor `draft_review_gate.py` keeps with `gh pr view`,
    so this module's own tests fixture the arithmetic only and never make
    a live call.
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="pr_count_autodiff.py",
        description=(
            "PR-count prose auto-diff: PASS/FAIL a close's own header/"
            "summary PR-total claim against its own per-item outcome "
            "table's real, distinct-PR count. See this module's docstring "
            "and SKILL.md § 3 for the normative rule."
        ),
    )
    parser.add_argument(
        "input_file",
        nargs="?",
        default="-",
        help=(
            "Path to a JSON file, or '-' (default) to read stdin — a JSON "
            "object {prose, items: [{item_id, outcome?, pr_refs?}, ...]}."
        ),
    )
    args = parser.parse_args(argv)

    raw = sys.stdin.read() if args.input_file == "-" else Path(args.input_file).read_text()
    payload = json.loads(raw) if raw.strip() else {}
    prose = payload.get("prose", "") or ""
    records = _records_from_json(payload.get("items") or [])

    result = check_pr_count_autodiff(prose, records)
    print("PASS" if result.passed else "FAIL")
    if result.message:
        print(f"  {result.message}")
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(_main())
