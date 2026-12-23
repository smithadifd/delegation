#!/usr/bin/env python3
"""Record session.closed from the finalized stamp in an existing ledger.

The stamp's line-one locator is the source; its filename and session key the
event. No item is minted and row state belongs to row-item.sh. The operation
runs in a child with CLOSE_LEDGER_DEADLINE_SECONDS (default 3), is idempotent,
and reports failures without changing delivery's exit code.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

_LIB = str(Path(__file__).resolve().parents[1] / "_lib")
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)

HARNESS = "session-handoff"
SYNCED = 0
NOT_CONFIGURED = 2
REFUSED = 3
SKIP_LINE = "ledger not configured; close dual-write skipped"
REFUSED_PREFIX = "ledger close dual-write refused: "
DEADLINE_ENV = "CLOSE_LEDGER_DEADLINE_SECONDS"
DEFAULT_DEADLINE_SECONDS = 3.0

# The leading word of a writeback outcome (`MERGED <sha>`, `RECEIPT <text>`),
# case-folded and stripped of punctuation, and the ledger status it records.
# `LANDED` is the receipt a session-owned row (no PR) gets when its commit is
# on main. `DRAFT`, `OPEN` and any other word are not closes.
ROW_STATUSES = {
    "MERGED": "closed",
    "DONE": "closed",
    "LANDED": "closed",
    "PARKED": "blocked",
    "BLOCKED": "blocked",
    "HELD": "blocked",
    "HOLD": "blocked",
}
_LEADING_WORD = re.compile(r"[^A-Za-z]*([A-Za-z]+)")


@dataclass(frozen=True)
class LedgerReport:
    status: int
    line: str


def resolve_db(explicit: str | Path | None, env: Mapping[str, str] | None) -> str | None:
    """`--db` first, then `LEDGER_DB`; `None` when neither is set."""
    if explicit:
        return str(explicit)
    value = (env or {}).get("LEDGER_DB") or ""
    return value or None


def deadline_seconds(env: Mapping[str, str] | None) -> float:
    try:
        value = float((env or {}).get(DEADLINE_ENV) or DEFAULT_DEADLINE_SECONDS)
    except ValueError:
        return DEFAULT_DEADLINE_SECONDS
    return value if value > 0 else DEFAULT_DEADLINE_SECONDS


def row_status(*, merged: str | None, draft: bool, receipt: str | None) -> str | None:
    """Map a writeback outcome to a ledger status, or `None` if it is not a close."""
    if merged:
        return ROW_STATUSES["MERGED"]
    if draft or not receipt:
        return None
    match = _LEADING_WORD.match(receipt)
    return ROW_STATUSES.get(match.group(1).upper()) if match else None


def session_closed_key(rel: str, session_n: int) -> str:
    return f"session-handoff:{rel}:session-{session_n}:session.closed"


def _one_line(exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    return " ".join(text.split())


def _refused(reason: str) -> LedgerReport:
    return LedgerReport(REFUSED, REFUSED_PREFIX + reason)


class _Refusal(ValueError):
    """A close input that cannot be safely recorded."""


def _pending(lg, *, kind: str, item_id: str | None, key: str, payload: dict,
             precondition=None, **labels) -> dict | None:
    """The append arguments for `key`, or `None` when it is already recorded.

    Checking the key first (rather than relying on the store's retry match)
    lets a re-run skip an event whose source locator has since moved.
    """
    prior = lg.event_by_key(key)
    if prior is not None:
        if prior.kind != kind or prior.item_id != item_id:
            raise _Refusal(f"idempotency key already belongs to another event: {key}")
        return None
    return dict(kind=kind, payload=payload, item_id=item_id, idempotency_key=key,
                harness=HARNESS, precondition=precondition, **labels)


def _session_closed(db: str, stamp_path: str, session_n: int, outcome: str) -> LedgerReport:
    from ledger_import.importer import source_identity, source_locator
    from ledger.store import open_ledger

    path = Path(stamp_path)
    identity = source_identity(path)
    source = source_locator(path, 1, identity=identity)
    key = session_closed_key(identity[0], session_n)
    with open_ledger(db, create=False) as lg:
        spec = _pending(lg, kind="session.closed", item_id=None, key=key,
                        payload={"outcome": outcome, "source": source})
        if spec is not None:
            lg.append(**spec)
        appended = int(spec is not None)
    return LedgerReport(
        SYNCED,
        f"ledger close dual-write: session.closed appended={appended} existing={1 - appended}",
    )


_OPERATIONS = {"session_closed": _session_closed}


def _bounded(operation: str, arguments: dict[str, Any], env: Mapping[str, str] | None) -> LedgerReport:
    """Run one ledger operation in a child process, killed at the deadline."""
    deadline = deadline_seconds(env if env is not None else os.environ)
    request = json.dumps({"operation": operation, "arguments": arguments})
    try:
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve())],
            input=request, capture_output=True, text=True, timeout=deadline,
        )
    except subprocess.TimeoutExpired:
        return _refused(f"timed out after {deadline:g}s (ledger busy?); "
                        "re-run the close to record it")
    except Exception as exc:  # noqa: BLE001 — reported, never raised
        return _refused(_one_line(exc))
    lines = proc.stdout.strip().splitlines()
    if proc.returncode in (SYNCED, REFUSED) and len(lines) == 1:
        return LedgerReport(proc.returncode, lines[0])
    detail = (proc.stderr.strip().splitlines() or [f"exit {proc.returncode}"])[-1]
    return _refused(" ".join(detail.split()))


def record_session_closed(
    db: str | None, *, stamp_path: Path, session_n: int, outcome: str,
    env: Mapping[str, str] | None = None,
) -> LedgerReport:
    """Append one session.closed, keyed on the stamp filename and session."""
    if not db:
        return LedgerReport(NOT_CONFIGURED, SKIP_LINE)
    return _bounded("session_closed", {
        "db": str(db), "stamp_path": str(stamp_path), "session_n": session_n, "outcome": outcome,
    }, env)


def _child() -> int:
    try:
        request = json.loads(sys.stdin.read())
        report = _OPERATIONS[request["operation"]](**request["arguments"])
    except Exception as exc:  # noqa: BLE001 — reported, never raised
        report = _refused(_one_line(exc))
    sys.stdout.write(report.line + "\n")
    return report.status


if __name__ == "__main__":
    raise SystemExit(_child())
