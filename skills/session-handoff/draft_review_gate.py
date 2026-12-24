#!/usr/bin/env python3
"""Draft-PR-and-review gate — session-handoff's close-time check that a row
about to be stamped DONE has actually cleared review, not merely been
*claimed* clear (NY-29(a); `<roadmaps>/needs-you.md` § NY-29,
elected at session #225).

Normative sources:
  `<roadmaps>/needs-you.md` § NY-29 — "(a) a draft-PR-with-completed-
    review gate before any merge sitting," charted after the serotine#215
    incident (session #221): a PR whose review had run (APPROVE) but was
    never transcribed into a `**Review:**` block, and whose draft flag was
    never flipped to ready, was nonetheless treated as done by a later
    merge sitting.
  `skills/session-handoff/SKILL.md` § 2e (Draft-PR-and-
    review gate) — the close-time step that runs this check on every row
    this close's own step 3 is about to stamp DONE for the first time, and
    on every PR a merge-sitting kickoff is about to name in its binding
    list (the Model-selection heuristic's merge-sitting-kickoff predicate).
  `skills/session-handoff/references/ledger-formats.md`
    § *Per-reviewer attribution* (*Accepted heading forms*) — the heading
    grammar this check looks for.
  `skills/orchestrate/SKILL.md` § *Who merges* — "recommend
    -> open the PR (draft->ready)" — the write-back this gate verifies
    actually happened, live, rather than trusting the design assumed it did.

This module is the pure-function core: given the already-fetched `gh pr
view --json state,isDraft,body` result for each candidate row's PR (plus the
row's own item id for naming), it decides PASS/FAIL and names every
offending row. It calls `gh` nowhere and reads no file but the JSON it is
given — the caller (the close itself, at step 2e) is responsible for the
live `gh pr view` calls, the same division of labor `origin_write_rail.py`
and its siblings use for `git diff`: the mechanized check stays a pure
function so it can be exercised entirely against a fixtured response
shape, never a live call inside a test (this row's own Decision-authority
rail: "mock/fixture the `gh pr view` response shape instead").

Path vocabulary (CS4, D1): `<roadmaps>`, `<standards>`, `<decisions>` are
`harness_root`'s subkeys (`skills/_lib/harness_root.py` — env `HARNESS_ROOT`
> `config.json`'s `harness_root` > the resolver's default), resolved for this
skill by `harness_paths.py`; the bare names are `config.json`'s own keys.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

# Matches a transcribed review block heading — the shapes
# `ledger-formats.md` § *Per-reviewer attribution* (*Accepted heading
# forms*) defines, in any invariant-accepted shape:
#
#   - the bold form `**Review:**`: optional leading indentation (a
#     nested-list write-back); optional parenthetical label
#     (`(<family>-built)`, `(round 2)`, `(light batch)`, or any other); then
#     either end-of-line (optional trailing whitespace) or the first
#     bullet on the same line (`fresh-reviewer:`); or
#   - the structured rounds form `**Review:** rounds 1–2 (heads abc,
#     def)`: the same indentation and optional label, one round or a
#     numeric round range, and either a comma-separated SHA list or
#     `through` followed by one SHA; or
#   - the standalone heading form `## Review`: exactly that heading text
#     at the start of a line, with optional trailing whitespace and any
#     line ending (LF or CRLF).
#
# A passing mention of the word "review" elsewhere in the body never
# satisfies this, and neither does unstructured trailing same-line prose
# (`**Review:** looks fine`). Any other heading (`## Review notes`,
# `## Reviewers`, `### Review`) is not a transcribed block either: the
# heading form is exactly `## Review`. Case-insensitive on the `Review`
# token and the structured rounds form's fixed words.
_SHA_RE = r"(?:`[0-9a-f]{3,40}`|[0-9a-f]{3,40})"
_REVIEW_BLOCK_RE = re.compile(
    r"^[ \t]*\*\*Review(?:[ \t]*\([^)\n]+\))?:\*\*(?:[ \t]*$|[ \t]+fresh-reviewer:)"
    r"|^[ \t]*\*\*Review(?:[ \t]*\([^)\n]+\))?:\*\*[ \t]+"
    r"rounds[ \t]+[0-9]{1,3}(?:[–-][0-9]{1,3})?[ \t]+"
    rf"\(heads[ \t]+(?:through[ \t]+{_SHA_RE}|{_SHA_RE}(?:,[ \t]*{_SHA_RE})*)\)"
    r"\.?[ \t]*\r?$"
    r"|^## Review[ \t]*\r?$",
    re.MULTILINE | re.IGNORECASE,
)


_FENCE_LINE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})([^\r\n]*)$")
_LINE_ENDING_RE = re.compile(r"\r\n|\r|\n")


def _strip_fenced_code_blocks(body: str) -> str:
    """Remove Markdown fenced code blocks, including their delimiter lines."""
    outside: list[str] = []
    fence_char: str | None = None
    fence_length = 0

    # CommonMark line endings are CR, LF and CRLF only. `splitlines()` is not
    # used: it also splits on U+2028/U+2029/U+0085/VT/FF, which are not line
    # endings and must not let a fake closer end a fence.
    for line in _LINE_ENDING_RE.split(body):
        fence_match = _FENCE_LINE_RE.match(line)
        if fence_char is None:
            if fence_match:
                fence = fence_match.group(1)
                info_string = fence_match.group(2)
                if fence[0] == "`" and "`" in info_string:
                    outside.append(line)
                    continue
                fence_char = fence[0]
                fence_length = len(fence)
            else:
                outside.append(line)
        elif fence_match:
            fence = fence_match.group(1)
            if (
                fence[0] == fence_char
                and len(fence) >= fence_length
                and not fence_match.group(2).strip(" \t")
            ):
                fence_char = None
                fence_length = 0

    return "\n".join(outside)


@dataclass(frozen=True)
class PrReadinessRecord:
    """One candidate row's PR, as `gh pr view --json state,isDraft,body`
    reports it, plus the row's own item id and an optional human-readable PR
    reference for naming a violation. `pr_ref` defaults to `unknown` when
    the caller has none to hand — a missing ref only weakens the printed
    diagnostic, it never changes whether the gate passes."""

    item_id: str
    is_draft: bool
    body: str
    state: str = "OPEN"
    pr_ref: str = "unknown"


def has_review_block(body: str) -> bool:
    """True iff `body` carries a transcribed review block heading
    matching `ledger-formats.md` § *Per-reviewer attribution* (*Accepted
    heading forms*): the bold form — plain `**Review:**`, labeled
    `**Review (<label>):**` (any parenthetical, including `<family>-built`),
    optionally sharing the line with the first `fresh-reviewer:` bullet,
    optionally indented — the structured same-line rounds form
    `**Review:** rounds 1–2 (heads abc, def)`, with the same indentation
    and optional label, or the standalone heading line `## Review`
    (exactly that heading text; optional trailing whitespace, any line
    ending). Case-insensitive on fixed words. Review lines inside Markdown
    fenced code blocks never count. Never merely a passing mention of
    "review" somewhere else in the body, never a heading with unstructured
    trailing same-line prose (`**Review:** looks fine`), and never any other
    heading (`## Review notes`, `## Reviewers`, `### Review`)."""
    return bool(_REVIEW_BLOCK_RE.search(_strip_fenced_code_blocks(body)))


def check_pr_readiness(records: list[PrReadinessRecord]) -> tuple[bool, list[str]]:
    """The mechanical draft-PR-and-review gate. Returns `(passed,
    violations)`; `violations` is empty iff `passed`.

    A merged row fails only when its body carries no transcribed `**Review:**`
    block: GitHub can retain `isDraft: true` after the branch has landed.
    Otherwise, a row fails when its PR is still draft, its body carries no
    Review block, or both. Every reason that applies is named on that row's
    own violation line, never collapsed into a bare "not ready." An empty
    `records` list passes trivially: this gate has nothing to enforce against
    a close stamping no new DONE-with-a-PR rows this session (a PR-less DONE
    row, or a row already DONE from a prior session's stamp, is out of scope
    by construction — the caller never includes one; see SKILL.md § 2e's
    scope discriminator).
    """
    violations: list[str] = []
    for rec in records:
        reasons: list[str] = []
        if rec.is_draft and rec.state != "MERGED":
            reasons.append("PR is still draft (isDraft: true)")
        if not has_review_block(rec.body):
            reasons.append("PR body carries no transcribed **Review:** block")
        if reasons:
            violations.append(f"{rec.item_id} (pr: {rec.pr_ref}) — " + "; ".join(reasons))
    return (len(violations) == 0, violations)


def _records_from_json(payload: list[dict]) -> list[PrReadinessRecord]:
    """Parse the CLI's JSON input shape into `PrReadinessRecord`s. Each
    entry is the `gh pr view --json state,isDraft,body` result for one row's
    PR (`state` is optional and defaults to `OPEN`, like the record type),
    with the row's own `item_id` (mandatory — the naming key every other
    close-time check already keys on) and an optional `pr_ref` added by the
    caller (`<repo>#<number>` is the natural shape, but this module never
    parses or validates it — a free-text diagnostic label only)."""
    records: list[PrReadinessRecord] = []
    for entry in payload:
        records.append(
            PrReadinessRecord(
                item_id=entry["item_id"],
                state=entry.get("state", "OPEN"),
                is_draft=bool(entry.get("isDraft", False)),
                body=entry.get("body", "") or "",
                pr_ref=entry.get("pr_ref") or "unknown",
            )
        )
    return records


def _main(argv: list[str] | None = None) -> int:
    """CLI entry point, wired the same way as `origin_write_rail.py`'s and
    its siblings: reads a JSON array from stdin or a path argument — one
    object per candidate row, each carrying `item_id`, `isDraft`, `body`,
    `state` (optional, default `OPEN`), and optionally `pr_ref` — and runs `check_pr_readiness`, printing
    PASS/FAIL plus any violations. Exit code is 0 on pass, 1 on fail — a
    close should STOP on a nonzero exit exactly as it would on any other
    rail's, per this row's own OUTCOME.

    This entry point never calls `gh` itself: the caller (session-handoff's
    step 2e) runs the live `gh pr view --json state,isDraft,body` per candidate
    row and assembles this JSON — the same division of labor
    `origin_write_rail.py` keeps with `git diff` — so this module's own
    tests fixture the parse logic only and never make a live call.
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="draft_review_gate.py",
        description=(
            "Draft-PR-and-review gate: PASS/FAIL a set of already-fetched "
            "`gh pr view --json state,isDraft,body` results against the rule "
            "that a row may never be stamped DONE while its PR is still "
            "draft or missing its transcribed **Review:** block. See this "
            "module's docstring and SKILL.md § 2e for the normative rule."
        ),
    )
    parser.add_argument(
        "records_file",
        nargs="?",
        default="-",
        help=(
            "Path to a JSON file, or '-' (default) to read stdin — a JSON "
            "array of {item_id, state?, isDraft, body, pr_ref?} objects, one "
            "per candidate row's PR."
        ),
    )
    args = parser.parse_args(argv)

    raw = sys.stdin.read() if args.records_file == "-" else Path(args.records_file).read_text()
    payload = json.loads(raw) if raw.strip() else []
    records = _records_from_json(payload)

    passed, violations = check_pr_readiness(records)
    print("PASS" if passed else "FAIL")
    for violation in violations:
        print(f"  {violation}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(_main())
