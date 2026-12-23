#!/usr/bin/env python3
"""Reject incomplete live-initiative blocks before CHART or close writes.

The required fields come from `standards/delegation-loop.md` § Initiative
standing: Andrew's definition of done, the four-column gate table, current gate
states and owners, the progress count, CHART's charter/left split and FINISH
PLAN, or close's cleared/left update.  Callers pass each Queue row known to map
to an initiative with ``--mapped-row`` so omission of the entire block cannot
look like the legitimate no-initiative case.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Literal

Mode = Literal["chart", "close"]

_INITIATIVE_HEADING_RE = re.compile(
    r'^###\s+INITIATIVE\s+[—-]\s+"?(?P<name>[^"\n]+?)"?\s*$', re.MULTILINE
)
_PROGRESS_RE = re.compile(r"\bGates cleared\s+\**\d+\s+of\s+\d+\**", re.IGNORECASE)
_STATE_RE = re.compile(r"\b(open|built|cleared|live)\b", re.IGNORECASE)
_DEFINITION_RE = re.compile(
    r"^Andrew(?:'s|’s)\s+.*(?:definition of done|condition).*",
    re.IGNORECASE | re.MULTILINE,
)
_FINISH_PLAN_RE = re.compile(r"\bFINISH PLAN\b")
_CHARTER_RE = re.compile(r"\bchartered\b", re.IGNORECASE)
_LEFT_RE = re.compile(r"\bleft\s*:", re.IGNORECASE)
_CLOSE_CLEARED_RE = re.compile(
    r"\bthis\s+(?:wave|session|sitting)\s+clear(?:s|ed)?\s*:", re.IGNORECASE
)


@dataclass(frozen=True)
class InitiativeBlock:
    name: str
    body: str


def extract_initiative_blocks(text: str) -> list[InitiativeBlock]:
    """Return initiative sections, bounded by the next Markdown heading."""
    matches = list(_INITIATIVE_HEADING_RE.finditer(text))
    blocks: list[InitiativeBlock] = []
    for match in matches:
        following_heading = re.search(r"^#{1,3}\s+", text[match.end() :], re.MULTILINE)
        end = match.end() + following_heading.start() if following_heading else len(text)
        blocks.append(InitiativeBlock(match.group("name").strip(), text[match.end() : end]))
    return blocks


def _table_rows(body: str) -> tuple[list[str] | None, list[list[str]]]:
    lines = body.splitlines()
    for index, line in enumerate(lines):
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if [cell.lower() for cell in cells[:3]] != ["#", "gate", "state"]:
            continue
        if index + 1 >= len(lines) or not re.match(r"^\s*\|?\s*:?-{3,}", lines[index + 1]):
            return cells, []
        rows: list[list[str]] = []
        for candidate in lines[index + 2 :]:
            if not candidate.lstrip().startswith("|"):
                break
            row = [cell.strip() for cell in candidate.strip().strip("|").split("|")]
            if len(row) == len(cells):
                rows.append(row)
        return cells, rows
    return None, []


def validate_initiative_block(block: InitiativeBlock, mode: Mode) -> list[str]:
    """Return every missing/invalid required gate field in one block."""
    reasons: list[str] = []
    prefix = f'initiative "{block.name}":'

    if not _DEFINITION_RE.search(block.body):
        reasons.append(f"{prefix} missing Andrew definition-of-done field")

    headers, rows = _table_rows(block.body)
    expected_headers = ["#", "gate", "state", "owner · expected wave"]
    if headers is None:
        reasons.append(f"{prefix} missing gate table field")
    elif [header.lower() for header in headers] != expected_headers:
        reasons.append(
            f"{prefix} gate table headers must be '# | Gate | State | Owner · expected wave'"
        )
    elif not rows:
        reasons.append(f"{prefix} gate table has no gate rows")
    else:
        for row in rows:
            gate_id, _gate, state, owner = row
            if not gate_id:
                reasons.append(f"{prefix} gate row missing gate id field")
            if not _STATE_RE.search(state):
                reasons.append(f"{prefix} gate {gate_id or '<unknown>'} missing State field")
            if not owner:
                reasons.append(
                    f"{prefix} gate {gate_id or '<unknown>'} missing Owner · expected wave field"
                )

    if not _PROGRESS_RE.search(block.body):
        reasons.append(f"{prefix} missing 'Gates cleared n of m' field")
    if not _LEFT_RE.search(block.body):
        reasons.append(f"{prefix} missing gates-left field with owners")

    if mode == "chart":
        if not _CHARTER_RE.search(block.body):
            reasons.append(f"{prefix} missing this-wave chartered-gates field")
        if not _FINISH_PLAN_RE.search(block.body):
            reasons.append(f"{prefix} missing FINISH PLAN field")
    elif not _CLOSE_CLEARED_RE.search(block.body):
        reasons.append(f"{prefix} missing this-wave cleared-gates field")

    return reasons


def check_initiative_gate_rail(
    text: str, *, mode: Mode, mapped_rows: Iterable[str] = ()
) -> tuple[bool, list[str]]:
    """Validate all initiative blocks and fail closed on known mappings."""
    rows = tuple(row.strip() for row in mapped_rows if row.strip())
    blocks = extract_initiative_blocks(text)
    if not blocks:
        if rows:
            joined = ", ".join(rows)
            return False, [f"mapped Queue row(s) {joined} have no INITIATIVE block"]
        return True, []

    reasons: list[str] = []
    for block in blocks:
        reasons.extend(validate_initiative_block(block, mode))

    combined = "\n".join(block.body for block in blocks)
    for row in rows:
        if not re.search(rf"(?<![A-Za-z0-9_-]){re.escape(row)}(?![A-Za-z0-9_-])", combined):
            reasons.append(f"mapped Queue row {row} is absent from every INITIATIVE block")
    return not reasons, reasons


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reject incomplete initiative-standing output before CHART/close write-back."
    )
    parser.add_argument("--mode", choices=("chart", "close"), required=True)
    parser.add_argument("--mapped-row", action="append", default=[])
    parser.add_argument("output_file", nargs="?", default="-")
    args = parser.parse_args(argv)

    text = sys.stdin.read() if args.output_file == "-" else Path(args.output_file).read_text()
    passed, reasons = check_initiative_gate_rail(
        text, mode=args.mode, mapped_rows=args.mapped_row
    )
    print("PASS: initiative gate rail clean" if passed else "FAIL: initiative gate rail")
    for reason in reasons:
        print(f"  {reason}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(_main())
