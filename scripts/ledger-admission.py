#!/usr/bin/env python3
"""Read-only review-gate admission for LEDGER_DB and PYTHONPATH.

No arguments. stdout is exactly PASS plus LF on success (exit 0); otherwise
stderr is review-gate's named refusal plus LF (exit 1). No receipt is written.
The library's StoreCheck injection boundary is available to Python callers,
never through a command-line, environment or cwd policy override.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "_lib"))

from review_gate_loader import ReviewGateRefusal, load_review_gate


def run(database, *, check=None, out=sys.stdout, err=sys.stderr):
    try:
        gate = load_review_gate()
    except ReviewGateRefusal as exc:
        print(f"{exc.name}: {exc.detail}", file=err)
        return 1
    try:
        check = gate.store.StoreCheck.shipped() if check is None else check
        records = gate.ledger_records.LedgerRecords(database, plugin_check=check)
        paths = records.database_paths()
        check.check(paths)
    except gate.refusal.Refusal as exc:
        print(exc.line(), file=err)
        return 1
    except Exception as exc:
        # The command boundary refuses an unreadable/unclassifiable runtime.
        print(f"receipt_reader_failed: {type(exc).__name__}", file=err)
        return 1
    print("PASS", file=out)
    return 0


def main():
    if len(sys.argv) != 1:
        print("usage: ledger-admission.py (reads LEDGER_DB and PYTHONPATH)", file=sys.stderr)
        return 2
    return run(os.environ.get("LEDGER_DB"))


if __name__ == "__main__":
    raise SystemExit(main())
