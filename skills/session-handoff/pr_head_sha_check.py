#!/usr/bin/env python3
"""PR-head SHA check — session-handoff's close-time rail that a drafted
stamp's per-PR head SHA still matches live `headRefOid` at write time
(CC5; session #279 addendum 2 item 3; session #280 retro finding 2).

Normative sources:
  Session #280 retro finding 2 — three live SHA defects in one stamp:
    hoard#376 typo `760603f` vs live `7d0603f`; toolkit#275 stale
    `2d4adf6` vs live `dd1f938`; toolkit#273 nonexistent `1b6ce50` vs
    live `207110e`. A drafted stamp with a wrong head SHA must fail the
    write.
  This SKILL.md § 6 — immediately before its first SoT edit, the close
    re-reads every PR-table head SHA via `gh pr view --json headRefOid`
    (the caller's job) and feeds the drafted shorts plus the live OIDs
    into this module. A mismatch STOPs the write.
  `pr_count_autodiff.py` / `draft_review_gate.py` — the sibling shape:
    pure-function core, caller assembles already-fetched JSON, CLI
    stdin/file, PASS/FAIL exit 0/1, no live `gh` inside the module.

Match rule: a stamped SHA is a case-insensitive hex prefix of a full,
40-character live `headRefOid`. Stamps conventionally use 7-char shorts;
GitHub's `headRefOid` is the full 40-char object id. Empty `drafted` is a
pass (no PR table, nothing to contradict). A drafted PR with no live
counterpart FAILs (the re-read could not run). Extra live-only PRs are
ignored. Conflicting live heads for a drafted PR fail; repeated reads of
the same SHA are allowed. A malformed stamped SHA (not 7–40 hex) or a
live OID that is not full-length hex fails closed.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$", re.IGNORECASE)


@dataclass(frozen=True)
class DraftedPrHead:
    """One PR-table row the close is about to stamp, carrying the SHA it
    drafted. `pr_ref` is the `<repo>#<number>` join key the live list
    uses; `stamped_sha` is the short (or full) SHA on that row."""

    pr_ref: str
    stamped_sha: str


@dataclass(frozen=True)
class LivePrHead:
    """One already-fetched `gh pr view --json headRefOid` result, keyed
    to the same `pr_ref` the drafted row uses. This module never makes
    that call."""

    pr_ref: str
    head_ref_oid: str


@dataclass(frozen=True)
class ShaCheckResult:
    """The check's verdict. `message` is None iff `passed`; on a failure
    it names every offending PR, both SHAs, and the failure class."""

    passed: bool
    message: str | None = None


def normalize_sha(value: str) -> str | None:
    """Lowercased hex SHA of length 7–40, or None when the token is not
    a SHA this rail will compare. None is fail-closed input, never a
    match."""
    token = (value or "").strip().lower()
    if not _SHA_RE.fullmatch(token):
        return None
    return token


def sha_matches(stamped: str, live: str) -> bool:
    """True iff `stamped` is a valid 7–40-hex SHA and `live` is a full
    40-hex GitHub OID that starts with it."""
    stamped_norm = normalize_sha(stamped)
    live_norm = normalize_sha(live)
    return (
        stamped_norm is not None
        and live_norm is not None
        and len(live_norm) == 40
        and live_norm.startswith(stamped_norm)
    )


def check_pr_head_sha(
    drafted: list[DraftedPrHead],
    live: list[LivePrHead],
) -> ShaCheckResult:
    """Compare every drafted PR-table SHA against the live `headRefOid`
    the caller re-read for step 6's final pre-write guard.

    Empty `drafted` is a pass — a PR-less stamp has no head SHA to
    contradict, the same no-claim pass `pr_count_autodiff` keeps.

    A drafted row whose `pr_ref` has no live counterpart FAILs: the guard
    could not re-read that PR, so writing the drafted SHA would be
    un-checked. Live-only extras are ignored.

    Conflicting live OIDs for a drafted ref fail even if one matches the
    stamp. Malformed stamped SHA or a live OID that is not a full 40-hex
    value fails closed rather than silently matching. A well-formed pair
    that is not a stamped-prefix-of-live match FAILs and names both values.
    """
    if not drafted:
        return ShaCheckResult(True)

    live_by_ref: dict[str, LivePrHead] = {}
    conflicts: dict[str, tuple[str, str]] = {}
    for row in live:
        ref = row.pr_ref.strip()
        previous = live_by_ref.get(ref)
        if previous is None:
            live_by_ref[ref] = row
        elif previous.head_ref_oid.strip().lower() != row.head_ref_oid.strip().lower():
            conflicts.setdefault(ref, (previous.head_ref_oid, row.head_ref_oid))
    violations: list[str] = []

    for row in drafted:
        ref = (row.pr_ref or "").strip()
        stamped = row.stamped_sha
        if not ref:
            violations.append(
                "PR-head SHA check: a drafted row is missing pr_ref — "
                "failing closed rather than matching an unnamed PR"
            )
            continue

        stamped_norm = normalize_sha(stamped)
        if stamped_norm is None:
            violations.append(
                f"PR-head SHA mismatch: {ref} stamped SHA {stamped!r} is "
                "not a 7–40 hex SHA — failing closed"
            )
            continue

        live_row = live_by_ref.get(ref)
        if live_row is None:
            violations.append(
                f"PR-head SHA mismatch: {ref} stamped {stamped_norm} but "
                "step 6's final guard has no live headRefOid (re-read missing) "
                "— failing the write"
            )
            continue

        if ref in conflicts:
            first, second = conflicts[ref]
            violations.append(
                f"PR-head SHA mismatch: {ref} has conflicting live headRefOid "
                f"values {first!r} and {second!r} — failing the write"
            )
            continue

        live_norm = normalize_sha(live_row.head_ref_oid)
        if live_norm is None or len(live_norm) != 40:
            violations.append(
                f"PR-head SHA mismatch: {ref} live headRefOid "
                f"{live_row.head_ref_oid!r} is not a full 40-hex SHA — "
                "failing closed"
            )
            continue

        if not sha_matches(stamped_norm, live_norm):
            violations.append(
                f"PR-head SHA mismatch: {ref} stamped {stamped_norm}; "
                f"live headRefOid is {live_norm} — failing the write"
            )

    if not violations:
        return ShaCheckResult(True)
    return ShaCheckResult(False, "\n  ".join(violations))


def _drafted_from_json(payload: list[dict]) -> list[DraftedPrHead]:
    rows: list[DraftedPrHead] = []
    for entry in payload:
        rows.append(
            DraftedPrHead(
                pr_ref=entry.get("pr_ref") or "",
                stamped_sha=entry.get("stamped_sha") or "",
            )
        )
    return rows


def _live_from_json(payload: list[dict]) -> list[LivePrHead]:
    rows: list[LivePrHead] = []
    for entry in payload:
        rows.append(
            LivePrHead(
                pr_ref=entry.get("pr_ref") or "",
                head_ref_oid=entry.get("headRefOid") or entry.get("head_ref_oid") or "",
            )
        )
    return rows


def _main(argv: list[str] | None = None) -> int:
    """CLI entry point, wired the same way as `pr_count_autodiff.py`:
    reads a JSON object from stdin or a path argument —

        {"drafted": [{"pr_ref", "stamped_sha"}, ...],
         "live": [{"pr_ref", "headRefOid"}, ...]}

    — and runs `check_pr_head_sha`, printing PASS/FAIL. Exit 0 on pass,
    1 on fail. Never calls `gh`; step 6's final pre-write re-read is the
    caller's job.
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="pr_head_sha_check.py",
        description=(
            "PR-head SHA check: PASS/FAIL a drafted stamp's per-PR head "
            "SHA against live gh pr view --json headRefOid. See this "
            "module's docstring and SKILL.md § 6."
        ),
    )
    parser.add_argument(
        "input_file",
        nargs="?",
        default="-",
        help=(
            "Path to a JSON file, or '-' (default) to read stdin — a JSON "
            "object {drafted: [{pr_ref, stamped_sha}], live: [{pr_ref, "
            "headRefOid}]}."
        ),
    )
    args = parser.parse_args(argv)

    raw = sys.stdin.read() if args.input_file == "-" else Path(args.input_file).read_text()
    payload = json.loads(raw) if raw.strip() else {}
    drafted = _drafted_from_json(payload.get("drafted") or [])
    live = _live_from_json(payload.get("live") or [])

    result = check_pr_head_sha(drafted, live)
    print("PASS" if result.passed else "FAIL")
    if result.message:
        print(f"  {result.message}")
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(_main())
