#!/usr/bin/env python3
"""Write decision receipts and row state through row-item.sh, never markdown.

Decision returns use the receipt-bound decisions verb. Derive-only reads only
the return. Row-state outcomes are one bounded, fail-open verb call; the parser
below remains importable for the read-only row-state lint.
"""
from __future__ import annotations

import argparse
import importlib.util
import hashlib
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

KEYS = ("INTENT", "ORIGIN", "GOAL", "OUTCOME", "QUESTIONS")
SEPARATOR = " · "
KEY = re.compile(r"^([A-Z][A-Z_-]*)(?: \([^)]*\))?: ")

ROW_ITEM = Path(__file__).resolve().parents[2] / "scripts" / "row-item.sh"
# The longest DECISIONS value, in UTF-8 bytes, `row-item.sh decisions` accepts
# (scripts/row_item.py DECISIONS_MAX_BYTES; a test pins the two equal). A longer
# value is owed by name before the verb runs, never refused after a merge.
DECISIONS_MAX_BYTES = 100_000
# One verb call: row_item.py bounds each ledger call at 120 s and makes a few.
ROW_ITEM_TIMEOUT = 600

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



def _fence_marker(line):
    text = line.lstrip()
    prefix = ""
    while match := re.match(r"(?:[-*+]|[0-9]+[.)]|>)[ \t]*", text):
        prefix += match[0]
        text = text[match.end():].lstrip()
    marker = re.match(r"^(`{3,}|~{3,})(.*)$", text)
    return (prefix, marker[1], marker[2]) if marker else None


def decision_value(path, pointer):
    """Read the builder's explicit return; an absent return owes a decision."""
    if path is None or not path.is_file():
        return None
    source = path.read_text(encoding="utf-8")
    records = []
    attested_empty = False
    in_decisions = False
    fence = None
    fence_doubt = False
    for line in source.splitlines():
        marker = _fence_marker(line)
        if fence is not None:
            if (marker and marker[1][0] == fence[1][0]
                    and len(marker[1]) >= len(fence[1]) and not marker[2].strip()):
                if marker[0] == fence[0]:
                    fence = None
                else:
                    fence_doubt = True
            continue
        if marker:
            fence = marker[:2]
            continue
        if re.match(r"^ {0,3}#{1,6}(?:\s|$)", line):
            in_decisions = False
        heading = re.match(r"^\s*(?:#{1,6}\s+|\([a-z]\)\s*)?(?:Decisions|Decision records)(?=\s|:|$)\s*:?(.*)$", line, re.IGNORECASE)
        if heading:
            in_decisions = True
            line = heading[1].strip()
        if not in_decisions:
            continue
        line = re.sub(r"^\s*\([a-z]\)\s*", "", line)
        line = re.sub(r"^\s*(?:- |\* )", "", line)
        match = re.match(r"^(D[0-9]+: .+?)\s+because\s+.+?(\s+—\s+.+)$", line)
        if match:
            records.append(match[1] + match[2])
        elif re.fullmatch(r"D[0-9]+: .+ — .+", line):
            records.append(line)
        elif line.strip() in ("none — no material decision this build",
                                   "DECISIONS: none — no material decision this build"):
            attested_empty = True
    if fence is not None or fence_doubt:
        return None
    if records and not attested_empty and len({r.split(':', 1)[0] for r in records}) == len(records):
        return SEPARATOR.join(records) + " — " + pointer
    if attested_empty and not records:
        return "none — no material decision this build (builder-attested, transcribed " + datetime.now(timezone.utc).strftime("%Y-%m-%d") + ")"
    return None



def _owe(args):
    """The owed path: one stderr line, the packet line once, exit 0, no store written."""
    args.decisions_owed = True
    owed = f"DECISIONS owed: {args.row}"
    print(owed, file=sys.stderr)
    if args.packet is not None and not args.dry_run:
        previous = args.packet.read_text(encoding="utf-8") if args.packet.exists() else ""
        if owed not in previous.splitlines():
            with args.packet.open("a", encoding="utf-8") as packet:
                packet.write(owed + "\n")
    return 0


def _ledger_decisions(args, value):
    """Record ``value`` as the row's ledger DECISIONS receipt (``--check`` on a dry run).

    Any non-zero exit, a timeout or a launch failure refuses
    ``row_state_decisions_ledger_refused``; the verb's own stderr lines are
    printed first, as they came.
    """
    argv = ["bash", str(ROW_ITEM), "decisions", args.row, "--value=" + value,
            "--pr=" + args.pr, "--receipts=" + str(args.receipts), "--head=" + args.head]
    if args.dry_run:
        argv.append("--check")
    if args.db:
        argv.append("--db=" + str(args.db))
    if args.harness is not None:
        argv.append("--harness=" + args.harness)
    if args.agent is not None:
        argv.append("--agent=" + args.agent)
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=ROW_ITEM_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"row_state_decisions_ledger_refused {args.row} "
                         + type(exc).__name__) from None
    for line in proc.stderr.splitlines():
        _emit(line)
    if proc.returncode != 0:
        raise ValueError(f"row_state_decisions_ledger_refused {args.row} exit={proc.returncode}")
    status = proc.stdout.splitlines()[0] if proc.stdout else ""
    _emit("row_state_writeback: decisions receipt: " + status)


def display_safe(text):
    """NFC text with every refused display code point replaced by ASCII."""
    from ledger.schema import display_text_problem

    text = unicodedata.normalize("NFC", text)
    while (problem := display_text_problem(text)) is not None:
        number = int(problem[1][2:], 16)
        escape = f"\\u{number:04x}" if number <= 0xffff else f"\\U{number:08x}"
        text = text.replace(chr(number), escape)
    return text


def receipt_reason(text):
    safe = display_safe("RECEIPT " + text)
    if len(safe) <= 2000:
        return safe
    tail = (f" [truncated: receipt-{hashlib.sha256(text.encode()).hexdigest()[:12]}"
            f" {len(text.encode())} bytes]")
    return safe[:2000 - len(tail)] + tail


def _ledger_row_state(args):
    """Exactly one bounded verb call; a refused state never gates the close."""
    import close_ledger

    db = close_ledger.resolve_db(args.db, os.environ)
    if not db:
        _emit(close_ledger.SKIP_LINE)
        return
    owner_repo, number = args.pr.split("#")
    url = f"https://github.com/{owner_repo}/pull/{number}"
    status = close_ledger.row_status(merged=args.merged, draft=args.draft, receipt=args.receipt)
    if status == "closed":
        why = display_safe("MERGED " + args.merged[:7]) if args.merged else receipt_reason(args.receipt)
        command = ["close", args.row, "--pr", url, "--why", why]
    elif status == "blocked":
        label = "receipt-" + hashlib.sha256(args.receipt.encode()).hexdigest()[:12]
        command = ["block", args.row, "--by", label, "--why", receipt_reason(args.receipt)]
    else:
        command = ["link-pr", args.row, url]
    argv = ["bash", str(ROW_ITEM), *command, "--db", str(db),
            "--harness", args.harness, "--agent", args.agent]
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=close_ledger.deadline_seconds(os.environ),
                              check=False)
        detail = " ".join(proc.stderr.split())
        if proc.returncode:
            _emit("ledger close dual-write refused: " + (detail or f"exit {proc.returncode}"))
        else:
            _emit("ledger close dual-write: " + (detail or proc.stdout.splitlines()[0]
                                                if proc.stdout or detail else "no-op"))
    except (OSError, subprocess.SubprocessError) as exc:
        _emit("ledger close dual-write refused: " + " ".join(str(exc).split()))




def _emit(line):
    """One stderr line; a closed or broken stderr never changes the exit code."""
    stream = sys.stderr
    if stream is None:
        return
    try:
        stream.write(line + "\n")
        stream.flush()
    except (OSError, ValueError):
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--row", required=True)
    parser.add_argument("--pr", required=True)
    parser.add_argument("--head")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--merged")
    mode.add_argument("--draft", action="store_true")
    mode.add_argument("--receipt")
    parser.add_argument("--stamp")
    parser.add_argument("--decision-return", type=Path)
    parser.add_argument("--receipts", type=Path)
    parser.add_argument("--derive-only", action="store_true")
    parser.add_argument("--packet", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--db", help="existing ledger database (or LEDGER_DB)")
    parser.add_argument("--harness", help="required ledger harness label outside --derive-only")
    parser.add_argument("--agent", help="required ledger agent label outside --derive-only")
    args = parser.parse_args(argv)
    if args.derive_only:
        value = decision_value(args.decision_return, args.pr)
        if value is None or len(value.encode("utf-8")) > DECISIONS_MAX_BYTES:
            print(f"DECISIONS owed: {args.row}", file=sys.stderr)
            return 3
        print(value)
        return 0
    if args.head is None or not (args.merged or args.draft or args.receipt):
        parser.error("--head and one of --merged/--draft/--receipt are required")
    if not args.harness or not args.agent:
        parser.error("--harness and --agent are required")
    args.decisions_owed = False
    try:
        decision = None
        if args.decision_return is not None:
            if args.merged is None:
                raise ValueError("row_state_decision_requires_merge")
            decision = decision_value(args.decision_return, args.pr)
            if decision is not None:
                size = len(decision.encode("utf-8"))
                if size > DECISIONS_MAX_BYTES:
                    print(f"row_state_decisions_over_cap {args.row} bytes={size} "
                          f"max={DECISIONS_MAX_BYTES}", file=sys.stderr)
                    decision = None
            if decision is not None:
                if args.receipts is None:
                    raise ValueError(f"row_state_receipts_required {args.row}")
                if not re.fullmatch(r"[0-9a-f]{40}", args.head):
                    raise ValueError("row_state_head_not_full")
        for sha in (args.head, args.merged):
            if sha is not None and not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
                raise ValueError("row_state_sha_invalid")
        if args.receipt is not None and any(c in args.receipt for c in "\r\n"):
            raise ValueError("row_state_receipt_multiline")
        if any(field is not None and SEPARATOR in field for field in (args.pr, args.receipt)):
            raise ValueError("row_state_separator_in_field")
        if args.stamp is not None:
            datetime.strptime(args.stamp, "%Y-%m-%dT%H:%M:%SZ")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,9}", args.pr):
            raise ValueError("row_state_pr_invalid")
        if args.decision_return is not None:
            if decision is None:
                return _owe(args)
            _ledger_decisions(args, decision)
        if not args.dry_run:
            _ledger_row_state(args)
        return 0
    except (OSError, UnicodeError, ValueError) as exc:
        print(str(exc).replace("\n", " ").replace("\r", " "), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
