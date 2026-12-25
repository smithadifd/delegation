#!/usr/bin/env python3
r"""Read-only row state lint with its own pre-seat-compatible parser.

Blocks are read inside one `## Queue <letters>` section (the last, or --queue);
merged evidence and candidate registrations are scanned across the whole file.

A candidate registration is the FIRST heading beginning with an ID (optionally
'Candidate:'), a table row whose first cell is exactly an ID (optional
Markdown emphasis/backticks), or an explicit 'Registered as [candidate] ID'
declaration. IDs are [A-Z]+-c\d+. Later headings on the same id are the wave's
follow-ups (HELD, EXTENDED, BUILT ...) and do not count; ordinary prose mentions
and table labels such as 'DE-c21 BUILD' do not either. The source's collision —
a #### `DE-c19` heading for one item and, hundreds of lines later, a separate
**Registered as `DE-c19`.** declaration for another — is reported; a declaration
within 10 lines of the id's heading announces that heading and is not counted;
a heading plus its own table row still counts twice, because two registration
forms for one id is worth a look.

Merged evidence for a row is a line, outside any table, where the row id is
followed within a few words by "merged" and then within 40 characters by a sha
("DE2 MERGED 16:43Z — `f9a1624…`", "#465 DE4 relay — merged 248ac3b"); a line
that merely mentions the row somewhere and a different merge elsewhere is not.

The DECISIONS ledger is required (`--db`, else `LEDGER_DB`); without one the
lint refuses with exit 2, `decisions_ledger_not_configured`. Merged evidence
without a receipt is `merged_without_receipt`, regardless of the markdown
placeholder. A malformed receipt is `decisions_receipt_malformed`, and an
unreadable ledger is `decisions_ledger_unreadable`. These findings block close.
A row-local `decisions-waiver` note disposes of an absent receipt with one
stderr line, `row_state_lint: decisions_waived <row> <note>`, not a finding.
No comparison reads the markdown DECISIONS value.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import importlib.util
import os
from pathlib import Path
import re
import sys
import warnings

KEYS = ("INTENT", "ORIGIN", "GOAL", "OUTCOME", "QUESTIONS")
CANDIDATE = r"[A-Z]+-c\d+"
HEADING = re.compile(rf"^#{{1,6}}\s+(?:Candidate:\s*)?[`*]*({CANDIDATE})\b")
ADJACENT = 10  # lines: a "Registered as" this close to the id's heading is that heading's own announcement
REGISTERED = re.compile(rf"\b[Rr]egistered as\s+(?:candidate\s+)?[`*]*({CANDIDATE})\b")
ROW_ITEM_PATH = Path(__file__).resolve().parents[2] / "scripts" / "row_item.py"
DECISIONS_PREFIX = "DECISIONS: "
_ROW_ITEM = []

_spec = importlib.util.spec_from_file_location(
    "row_state_sot_rows",
    Path(__file__).resolve().parent.parent / "_lib" / "sot_rows.py",
)
_sot_rows = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _sot_rows
_spec.loader.exec_module(_sot_rows)


def queue_span(lines, queue=None):
    """Return the selected Queue span, to the next Queue heading."""
    span = _sot_rows.queue_span(lines, queue, boundary="queue")
    if span is None:
        raise ValueError("row_state_queue_missing")
    return span


def _h2_section(line):
    text = line.rstrip("\r\n")
    if not text.startswith("## "):
        return None
    if _sot_rows.queue_heading_id(text) is not None:
        return "queue"
    if text.startswith("## Session"):
        return "session"
    return "ledger"


def parse_source(text, queue=None):
    lines = text.splitlines(keepends=True)
    start, end = queue_span(lines, queue)
    rows, blocks = set(), {}
    section = "queue"
    for index in range(start, end):
        line = lines[index].rstrip("\r\n")
        heading = _h2_section(line)
        if heading is not None:
            section = heading
            continue
        if line.startswith("|"):
            if section != "queue":
                continue
            cells = _sot_rows.split_table_row(line, trim_outer=True)
            if len(cells) == 6 and _sot_rows.is_row_id(cells[0]):
                rows.add(cells[0])
            continue
        if line.strip() != _sot_rows.CONTRACT_MARKER:
            continue
        if section == "session":
            continue
        row = _sot_rows.contract_heading_id(lines, index, allow_blank_line=False)
        if row is None:
            if section != "queue":
                continue
            raise ValueError(f"orphan contract at line {index + 1}")
        if row in blocks:
            if section != "queue":
                continue
            raise ValueError("duplicate contract: " + row)
        keys = _sot_rows.contract_key_lines(lines, index)
        missing = [key for key in KEYS if key not in keys]
        if missing:
            raise ValueError(f"malformed contract: {row} (missing {', '.join(missing)})")
        blocks[row] = keys.get("DECISIONS")
    return lines, rows, blocks


def findings(text, selected=None, queue=None):
    lines, rows, blocks = parse_source(text, queue)
    registered = registrations(lines)
    if not rows and not blocks:
        # Candidate-only slices are valid as well.
        if not registered:
            raise ValueError("no rows, contracts or candidate registrations")
    if any(index is None for index in blocks.values()):
        raise ValueError("contract missing DECISIONS")
    result = []
    if selected is not None:
        visible = rows | set(blocks) | set(registered)
        for row in sorted(selected):
            if row not in visible:
                result.append(f"row_missing {row}")
    for candidate, numbers in sorted(registered.items()):
        if len(numbers) > 1 and (selected is None or candidate in selected):
            result.append(f"duplicate_candidate_id {candidate} registrations at lines " + ",".join(map(str, numbers)))
    return result


def _row_item():
    """scripts/row_item.py, loaded once: the receipt key and the DECISIONS value grammar."""
    if not _ROW_ITEM:
        spec = importlib.util.spec_from_file_location("row_state_lint_row_item", ROW_ITEM_PATH)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # dataclasses resolve annotations through it
        spec.loader.exec_module(module)
        _ROW_ITEM.append(module)
    return _ROW_ITEM[0]


def ledger_receipts(db, rows):
    """Read row-local receipts and waiver notes through the ledger's read-only open."""
    row_item = _row_item()
    from ledger.store import open_ledger_readonly

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        lg = open_ledger_readonly(db)
    found = {}
    waivers = {}
    try:
        for row in rows:
            item = next((c for c in (f"rm-{row}", row) if lg.item(c) is not None), None)
            if item is None:
                continue
            waiver = lg.event_by_key(row_item.key("note", row_item.enc(item), "decisions-waiver"))
            if waiver is not None and waiver.item_id == item and waiver.kind == "item.note":
                note = waiver.payload.get("text")
                if isinstance(note, str):
                    waivers[row] = note
            event = lg.event_by_key(row_item.decisions_key(item))
            if event is None:
                continue
            text = event.payload.get("text") if event.kind == "item.note" and event.item_id == item else None
            value = text[len(DECISIONS_PREFIX):] if isinstance(text, str) and text.startswith(DECISIONS_PREFIX) else None
            found[row] = (item, value)
    finally:
        lg.close()
    return found, waivers


def decisions_findings(text, selected=None, queue=None, db=None):
    """Receipt validity and merged evidence; never a markdown decision-value read."""
    lines, _rows, blocks = parse_source(text, queue)
    rows = [row for row in sorted(blocks)
            if blocks[row] is not None and (selected is None or row in selected)]
    if not rows:
        return []
    try:
        receipts, waivers = ledger_receipts(db, rows)
        row_item = _row_item()
    except Exception as exc:  # noqa: BLE001 — an unreadable ledger is a finding, never a pass
        return ["decisions_ledger_unreadable " + (" ".join(str(exc).split()) or type(exc).__name__)]
    result = []
    for row in rows:
        if row in receipts:
            item, stored = receipts[row]
            if row_item.decisions_form(stored) is None:
                result.append(f"decisions_receipt_malformed {row} invalid receipt on {item}")
            continue
        if row in waivers:
            print(f"row_state_lint: decisions_waived {row} {waivers[row]}", file=sys.stderr)
            continue
        evidence = re.compile(rf"\b{re.escape(row)}\b\W{{0,4}}(?:\w+\W{{0,4}}){{0,3}}merged\b.{{0,40}}?\b[0-9a-fA-F]{{7,40}}\b", re.I)
        for number, line in enumerate(lines):
            if number != blocks[row] and not line.startswith("|") and evidence.search(line):
                result.append(f"merged_without_receipt {row} merged evidence at line {number + 1}")
                break
    return result


def registrations(lines):
    """Lines that REGISTER a candidate id: its first (NEW) heading, its table row,
    or an explicit "Registered as" declaration. Later headings that carry the
    same id are the wave's follow-ups on that candidate (HELD, EXTENDED, BUILT,
    r2 ...), not registrations, so only the first heading counts; a
    "Registered as" line counts even when a heading exists, because that is the
    collision shape seen in the source (two items under one id)."""
    found = defaultdict(list)
    headed = {}
    declared = defaultdict(list)
    for number, line in enumerate(lines, 1):
        heading = HEADING.match(line)
        if heading and heading[1] not in headed:
            headed[heading[1]] = number
            found[heading[1]].append(number)
        if line.startswith("|"):
            cell = line.split("|", 2)[1].strip().strip("`*")
            if re.fullmatch(CANDIDATE, cell):
                found[cell].append(number)
        for match in REGISTERED.finditer(line):
            declared[match[1]].append(number)
    for candidate, numbers in declared.items():
        for number in numbers:
            # A declaration beside the id's own heading announces that heading, not a second item.
            if candidate not in headed or abs(headed[candidate] - number) > ADJACENT:
                found[candidate].append(number)
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sot_path", type=Path)
    parser.add_argument("--rows")
    parser.add_argument("--queue", help="the `## Queue <letters>` section whose blocks are checked; default: the last one")
    parser.add_argument("--db", help="state ledger DB whose decision receipts are required (or LEDGER_DB)")
    args = parser.parse_args(argv)
    db = args.db or os.environ.get("LEDGER_DB") or None
    try:
        selected = {row.strip() for row in args.rows.split(",")} if args.rows is not None else None
        text = args.sot_path.read_bytes().decode("utf-8")
        result = findings(text, selected, args.queue)
        if db is not None:
            result += decisions_findings(text, selected, args.queue, db)
    except (OSError, UnicodeError, ValueError) as exc:
        print("row_state_lint: parse_error " + str(exc).replace("\n", " "), file=sys.stderr)
        return 2
    if db is None:
        print("row_state_lint: decisions_ledger_not_configured: pass --db or set LEDGER_DB", file=sys.stderr)
        return 2
    for finding in result:
        print("row_state_lint: " + finding)
    return int(bool(result))


if __name__ == "__main__":
    sys.exit(main())
