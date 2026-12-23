#!/usr/bin/env python3
"""Registry-row write-rail check — the third mechanized rail beside
`origin_write_rail.py`'s ORIGIN check and the header-preservation grep
(BO10, 2026-08-29; BN9 re-entry, ELECTED "(A) Confirm as MECHANICAL now"
2026-08-28).

Normative sources:
  `<roadmaps>/wave-current.md` `## 0` `### Active waves` registry —
    one row per wave-SoT stem, columns `stem | status | opened | last stamp
    | merge target`. Rule 7(a): on a **primary** close, this close's own
    `wave-current` row is updated inside the SAME scoped edit as the ledger
    stamp — `last stamp` advances to today, paired with `(#<session>)`,
    every close, including a quiet one. Rule 7(b): on a **side/project**
    close the registry is untouched — a delta is reported, never written.
  This SKILL.md § Write-rail verification — the mechanized checks that run
    on every `--write` close, BEFORE the SoT lands.

Three live registry-miss instances (§ Session #218 recon; this row's own
ORIGIN) showed a close's own prose claiming the registry advance while the
diff never actually carried it — the same "a close states a durable write
and the durable write does not happen" gap `origin_write_rail.py`'s ORIGIN
check closes for `ORIGIN:`, now closed here for the registry row.

This module is the pure-function core of that check: given a unified diff
of the wave-SoT, whether this is a primary close, and the close's own
`today`/session-number, it decides pass/violate. It calls git nowhere and
reads no file itself — the caller supplies the diff text (e.g. `git diff
HEAD -- <sot-file>`), the same object the close already has in hand at this
point in the flow, and its own already-known `today`/session values (never
read from `datetime.today()` inside this module, so a test can assert
behaviour against an arbitrary date without patching the clock).

Row matching: the `wave-current` row is identified by its own first table
cell (`| wave-current | ...`), never by a `**ROW-ID**` marker — the
Active-waves registry is a different table from the Queue rows
`origin_write_rail.py` matches, and its row's own stem name is already the
unambiguous, paraphrase-proof key (no other row is ever named
`wave-current`). Only a `+`/`-` line that opens exactly this row is a hit;
another stem's row (a side/merging episode) never satisfies the primary
row's own requirement.

D1 (2026-08-29, this row's own build): more than one ADDED `wave-current`
row hit in a single diff is treated as a violation (ambiguous double-stamp)
rather than resolved by taking the last one — the contract's own wording is
"exactly one", and silently picking a hit would mask a duplicate or
malformed edit instead of surfacing it. Reversible: a pure one-line
conditional inside `check_registry_write_rail`, easy to relax if a real
close shape ever needs more than one hit.

Path vocabulary (CS4, D1): `<roadmaps>`, `<standards>`, `<decisions>` are
`harness_root`'s subkeys (`skills/_lib/harness_root.py` — env `HARNESS_ROOT`
> `config.json`'s `harness_root` > the resolver's default), resolved for this
skill by `harness_paths.py`; the bare names are `config.json`'s own keys.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

_ROW_LINE_RE = re.compile(r"^([+-])\|\s*wave-current\s*\|(.*)$")
_LAST_STAMP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*\(#(\d+)\)\s*$")


@dataclass(frozen=True)
class RegistryRowHit:
    """One `+`/`-` line in a diff that opens the Active-waves registry's
    `wave-current` row, with its pipe-delimited cells trimmed (index 0 is
    always the literal `wave-current` stem; index 3 is the `last stamp`
    cell) and the line's content (sign stripped) for diagnostics."""

    sign: str  # "+" or "-"
    cells: tuple[str, ...]
    content: str


def find_wave_current_row_hits(diff_text: str) -> list[RegistryRowHit]:
    """Scan a unified diff for `+`/`-` lines that open the Active-waves
    registry's `wave-current` row (`| wave-current | ... |`). Cells are
    split on `|` after stripping the diff sign and the row's own leading and
    trailing pipes, then trimmed — the same shape every registry row in
    `roadmaps/wave-current.md` §0 already takes."""
    hits: list[RegistryRowHit] = []
    for line in diff_text.splitlines():
        match = _ROW_LINE_RE.match(line)
        if not match:
            continue
        sign = match.group(1)
        content = line[1:].strip()
        cells = tuple(cell.strip() for cell in content.strip("|").split("|"))
        hits.append(RegistryRowHit(sign=sign, cells=cells, content=content))
    return hits


def check_registry_write_rail(
    diff_text: str,
    *,
    is_primary_close: bool,
    today: str,
    session_number: int | str,
) -> tuple[bool, list[str]]:
    """The mechanical registry-row write-rail check. Returns `(passed,
    violations)`; `violations` is empty iff `passed`.

    - A side/project close (`is_primary_close=False`) is exempt
      unconditionally (rule 7b) — this rail never fires on one, regardless
      of what the diff contains; the registry is not that close's write
      surface at all, delta-reporting is.
    - A primary close's diff must contain EXACTLY ONE ADDED (`+`) line that
      opens the `wave-current` row. Zero is a violation (the registry
      advance the close claims did not happen); more than one is a
      violation too (D1 — ambiguous, not resolved by picking one).
    - That one hit's `last stamp` cell (its 4th pipe-delimited field) must
      match the `YYYY-MM-DD (#N)` shape with `YYYY-MM-DD` equal to `today`
      and `N` equal to `session_number` — a malformed cell, a stale date, or
      a wrong session number are each their own violation.
    """
    if not is_primary_close:
        return (True, [])

    hits = find_wave_current_row_hits(diff_text)
    additions = [hit for hit in hits if hit.sign == "+"]

    if len(additions) == 0:
        return (
            False,
            [
                "no added wave-current registry row: this primary close's SoT "
                "diff must stamp the Active-waves registry row (rule 7a) — "
                "none found"
            ],
        )
    if len(additions) > 1:
        return (
            False,
            [
                f"{len(additions)} added wave-current registry rows found in "
                "this diff — exactly one is required (ambiguous double-stamp, D1)"
            ],
        )

    hit = additions[0]
    cell = hit.cells[3] if len(hit.cells) > 3 else ""
    stamp_match = _LAST_STAMP_RE.match(cell)
    expected_session = str(session_number)

    if not stamp_match:
        return (
            False,
            [
                f"wave-current registry row's last-stamp cell {cell!r} does not "
                "match the `YYYY-MM-DD (#N)` shape"
            ],
        )
    if stamp_match.group(1) != today:
        return (
            False,
            [
                f"wave-current registry row's last-stamp cell carries "
                f"{stamp_match.group(1)!r}, not today's date {today!r}"
            ],
        )
    if stamp_match.group(2) != expected_session:
        return (
            False,
            [
                f"wave-current registry row's last-stamp cell carries session "
                f"#{stamp_match.group(2)}, not this close's own session "
                f"#{expected_session}"
            ],
        )
    return (True, [])


def _main(argv: list[str] | None = None) -> int:
    """CLI entry point, wired the same way as `origin_write_rail.py`'s —
    invoked by the session-handoff close flow alongside the ORIGIN rail.
    Reads a unified diff from stdin or a path argument, runs
    `check_registry_write_rail`, and prints PASS/FAIL plus any violation.
    Exit code is 0 on pass, 1 on fail — a close should STOP on a nonzero
    exit exactly as it would on the ORIGIN rail's.
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="registry_write_rail.py",
        description=(
            "Registry-row write-rail check: pass/violate a wave-SoT diff "
            "against the primary-close-only rule that the Active-waves "
            "registry's `wave-current` row is re-stamped with today's date "
            "and this session's number in the same write. See this module's "
            "docstring and SKILL.md's 'Write-rail verification' section for "
            "the normative rule."
        ),
    )
    parser.add_argument(
        "diff_file",
        nargs="?",
        default="-",
        help=(
            "Path to a unified diff file, or '-' (default) to read stdin — "
            "the same text `git diff HEAD -- <sot-file>` produces."
        ),
    )
    parser.add_argument(
        "--primary-close",
        action="store_true",
        help=(
            "This is a primary close (rule 7a): the wave-current registry "
            "row must be re-stamped in this diff. Omit on a side/project "
            "close (rule 7b) — the check then passes unconditionally."
        ),
    )
    parser.add_argument(
        "--today",
        default=None,
        metavar="YYYY-MM-DD",
        help="Today's date, as this close already knows it. Required with --primary-close.",
    )
    parser.add_argument(
        "--session",
        default=None,
        metavar="N",
        help="This close's own session-ledger number. Required with --primary-close.",
    )
    args = parser.parse_args(argv)

    if args.primary_close and (args.today is None or args.session is None):
        parser.error("--today and --session are required with --primary-close")

    diff_text = sys.stdin.read() if args.diff_file == "-" else Path(args.diff_file).read_text()

    passed, violations = check_registry_write_rail(
        diff_text,
        is_primary_close=args.primary_close,
        today=args.today or "",
        session_number=args.session or "",
    )
    print("PASS" if passed else "FAIL")
    for violation in violations:
        print(f"  {violation}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(_main())
