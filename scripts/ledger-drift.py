#!/usr/bin/env python3
"""scripts/ledger-drift.py — director-tick drift check (rules D1–D6).

Read-only. Never writes the ledger or any other file. Prints findings to
stdout and exits 0 on every path, including an unreadable ledger, a missing
scratch or a scratch that is not a directory, a failing ``gh``, a timed-out
``gh`` or ledger, or a usage error. A source this run could not read is a
finding, never a silent gap: when the ledger item query fails, the
``ledger unreadable`` finding is kept and D3 (a row with no item) is skipped,
since item absence is then unknown.
PR links come from the ``events`` listing (``item.linked`` and ``loop.done``), paged
by time within a 60-second budget. When not every page was read, a finding says so,
and D1 and D6 see only the links that were read. The claim times of D2 come from
one more such listing (``item.state`` and ``loop.managed``).

PR states are read with ``gh api graphql`` queries, several links to a call; a link
that is not a github.com PR URL gets its own ``gh pr view``.

The run ends by itself: every ledger and ``gh`` call is cut to what is left of a
90-second run budget, and all ``gh`` calls share 30 seconds of it. Whatever was not
read is a finding, with its count where one is known. Each finding is printed and
flushed as it is found, so a run cut from outside has shown what it had.

Observable inputs: the ledger CLI read verbs (``query``, ``events``);
``launch-ledger.tsv`` and ``seat-lifecycle.tsv`` under ``--scratch`` and each seat
scratch those rows name; pid liveness via ``os.kill(pid, 0)`` (never a recorded
alive flag); ``gh pr list`` / ``gh api graphql`` / ``gh pr view`` JSON resolved
from PATH.

It never runs ``ledger doctor``: since ledger v0.5.0 doctor refreshes the search
index (``search.db`` beside the database, built from the harness root's markdown)
on every call, a write this check must not make. An expired lease is read off the
``query`` row instead: such a claim reads ``status: open`` there and keeps
``recorded_status: claimed`` and its ``expires_at`` stamp.

Grammar of lines a seat writes (I2). A checker parses only these forms;
every near miss is a finding named below, never silently accepted.

ROWS line, the whole line, no indent::

    ROWS: <id>(, <id>)*

ITEMS line, the whole line, no indent::

    ITEMS: <item>(, <item>)*
    <item> = <id>
           | <id> (<status>)

``<id>`` is ``[A-Za-z0-9][A-Za-z0-9._-]*``. ``<status>`` is one run of
characters other than parentheses; it may itself hold ``, ``, so a comma inside
the parentheses never starts a new item. Exactly one space after the colon and
after each comma between items. No trailing comma, no empty slot, no status on
ROWS.

Grammar of a ledger holder (the claim, else owner, field), compared with a seat's
launch label in D2, D4 and D5::

    <holder> = <label>@<session-uuid> | <anything else>

The holder splits only at its last ``@``, and only when the text after it is a
lower-case UUID in full (``[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}``)
and the label before it is not empty; the label is then compared with the launch
label. Every near miss (another suffix, upper case, a short or long UUID, an empty
label, no ``@``) is compared whole, exactly as before.

The session part is joined to the session of the seat's ``watch`` row in
``seat-lifecycle.tsv`` (the latest ``watch`` row of the same label, harness and cwd
since that label's latest ``launch`` row). Where both sides carry a session they
must be equal: a live launch of the same name with another session is not the
holder (D2 reason ``session mismatch``). Where one side has no session (a bare-label
holder, or a launch with no watch row) the name alone decides, and a D4 finding that
rests on that name-only match says so.

A launch brief accepts both grammars (a continuation's brief is the
predecessor's ``ITEMS:`` packet). A packet is scanned as ``ITEMS:``.

Grammar of a D2 finding (a claimed item with no live seat; LOOP-CLAIM-LEASE1)::

    D2 <item> claimed by <holder>; no live seat (<reason>); claim age <age>
    <age> = <N>d | <N>h | unknown

``<age>`` is the time since the claim event that put the current holder on the item,
read from the ``events`` listing (a read verb, never a write): the earliest of the
unbroken run of ``item.state`` ``claimed`` events, ending at the item's newest state
event, that name the same holder. ``<N>d`` is whole days; under one day it is whole
hours (``0h`` included). ``unknown`` is printed, with no release suggestion, when the
listing was not wholly read (for every claim, since an unread event could end any
claim's run) or the events do not name a claim time.

A claim with no lease stamp (its newest state event carries no ``expires_at``) older than
7 days (``LEASELESS_FLAG_SECONDS``, strictly) is flagged, never released by this
script. Its fix line is exactly one of, by the item's kind::

    row-item.sh release <id> --from <holder> --to '<seat>' --harness '<harness>' --agent '<agent>'
    none: <why a row-item release is refused>; <what to use instead>
    loop-managed ... LOOP-RECONCILE-MERGED1

The command is printed only where ``row-item.sh release`` accepts it for that item
(the id is its bare form, never a legacy ``rm-`` one; the holder is a row-item label) and
only where row-item's resolution of the printed id lands on the reported item. row-item
resolves ``<id>`` as ``rm-<id>`` when that item exists, else ``<id>``: for a reported
``rm-X`` the printed ``X`` always lands on it; for a reported ``X`` it does so only when
the ledger read shows no ``rm-X`` (and the read was not cut short), else a ``none:``
sentence says the id would resolve to the other item. When ``--db`` was given the command
ends with ``--db <path>`` (absolute, shell-quoted), so a ``LEDGER_DB`` naming another
ledger cannot redirect it; with no ``--db`` it names none. A loop-managed item (a
``loop.managed`` event) refuses it (``row_item_loop_held``), so its fix line names
LOOP-RECONCILE-MERGED1 instead. Every other D2 fix line is unchanged.

Near-miss reasons (printed as ``ledger-drift: <path>: <reason>``):

* ``rows_line_prefix`` / ``items_line_prefix`` — wrong case, extra space
  before the colon, or a lookalike prefix
* ``rows_line_indent`` / ``items_line_indent`` — leading whitespace
* ``rows_line_bullet`` / ``items_line_bullet`` — a leading ``-``, ``*``,
  or ``>``
* ``rows_line_spacing`` / ``items_line_spacing`` — missing or extra space
  after the colon or comma
* ``rows_line_empty`` / ``items_line_empty`` — no ids
* ``rows_line_empty_slot`` / ``items_line_empty_slot`` — trailing comma
  or ``,,``
* ``rows_line_status`` — parenthesised status on a ROWS line
* ``items_line_parens`` — unbalanced or nested parentheses
* ``rows_line_malformed`` / ``items_line_malformed`` — any other miss
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from urllib.parse import urlparse
from pathlib import Path
from typing import AbstractSet, Any, Callable, Iterable


LEDGER = Path(__file__).resolve().parent / "ledger"
QUERY_LIMIT = "10000"
# The whole run. The caller's shell call is cut at 120 seconds.
RUN_BUDGET_SEC = 90
# One `gh pr list` or `gh pr view`.
GH_TIMEOUT_SEC = 3
# One `gh api graphql` call, which reads up to GH_BATCH_SIZE links.
GH_BATCH_TIMEOUT_SEC = 15
GH_BATCH_SIZE = 50
# All `gh` calls together, so a slow GitHub leaves time for the claim listing.
GH_BUDGET_SEC = 30
# `gh pr list` stops at 30 rows unless told otherwise, and says nothing when it does.
OPEN_PR_LIMIT = 100
# `events` returns at most this many rows and has no cursor, so it is paged by time.
EVENT_PAGE_LIMIT = 1000
# Pages asked for at once. A split page leaves two parts that do not depend on each other.
EVENT_READERS = 2
# All link pages together. One page has the full query's limit, cut to what is left.
LINK_BUDGET_SEC = 60
# `recorded_at` carries at most six fraction digits, so no time falls between two steps.
EVENT_TIME_STEP = timedelta(microseconds=1)
# The one full `query` reads every item, so its run time grows with the ledger.
LEDGER_QUERY_TIMEOUT_SEC = 30
# An owner or repository name, and a PR number, as they may go into a GraphQL query.
GH_NAME = re.compile(r"[A-Za-z0-9._-]+")
GH_NUMBER = re.compile(r"[1-9][0-9]{0,8}")
ROUND_ID = re.compile(r"(?:-r[0-9]+(?:fix|reviewfix|cifix)|-fix-r[0-9]+)$")
ID_CHARS = r"A-Za-z0-9._-"
ID_TOKEN = rf"[A-Za-z0-9][{ID_CHARS}]*"
ROWS_LINE = re.compile(rf"^ROWS: ({ID_TOKEN}(?:, {ID_TOKEN})*)$")
ITEMS_ITEM = rf"{ID_TOKEN}(?: \([^()]+\))?"
ITEMS_LINE = re.compile(rf"^ITEMS: ({ITEMS_ITEM}(?:, {ITEMS_ITEM})*)$")
ITEMS_ITEM_ID = re.compile(rf"({ID_TOKEN})(?: \([^()]+\))?")
CANDIDATE_ROWS = re.compile(r"(?i)^(?:[-*>]\s*)?rows\s*:")
CANDIDATE_ITEMS = re.compile(r"(?i)^(?:[-*>]\s*)?items\s*:")
# A holder written by a ROWS claim is `<label>@<session-uuid>`: the suffix is a lower-case
# UUID (8-4-4-4-12 hex), matched in full.
SESSION_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# A claim with no lease stamp is flagged once it is older than this (owner election
# 2026-11-18: lease-less claims older than 7 days are flagged, never auto-written).
LEASELESS_FLAG_SECONDS = 7 * 24 * 60 * 60
# row-item's label grammar (skills/_lib/ledger_import/locator.py LABEL_RE); a test pins
# the two equal. A holder or an id outside it is refused by `row-item.sh release`.
ROW_ITEM_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}")
# row-item refuses a round id as a row id (row_item_round_not_a_row); a test pins these two
# equal to row_item's ROUND_END_RE and ROUND_FIX_RE.
ROW_ITEM_ROUND_END = re.compile(r"-r[0-9]+(fix|reviewfix|cifix)\Z", re.IGNORECASE)
ROW_ITEM_ROUND_FIX = re.compile(r"-fix-r[0-9]+", re.IGNORECASE)
RECORDED_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
D2_DEFAULT_FIX = "re-claim for the seat that holds it, or state --status open"


class UsageError(Exception):
    pass


class GhError(Exception):
    pass


@dataclass(frozen=True)
class Finding:
    line: str
    fix: str | None = None


@dataclass
class Seat:
    label: str
    pid: int | None
    brief: Path | None
    scratch: Path | None
    packet: Path | None
    has_launch_row: bool
    # The session of this launch's `watch` row (a lower-case UUID), else None.
    session: str | None = None


def _pid_alive(pid: int | None) -> bool:
    """Live process table, not a recorded flag (I1)."""
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _int_pid(raw: str) -> int | None:
    if not raw or raw == "-":
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def parse_rows_line(line: str) -> list[str]:
    """Accepted ROWS grammar → ids. Raises ValueError(reason) on a near miss.

    A line that is not a ROWS candidate returns an empty list without error
    (other prose in a brief is ignored).
    """
    raw = line.rstrip("\n")
    match = ROWS_LINE.fullmatch(raw)
    if match:
        return [part.strip() for part in match.group(1).split(", ")]
    reason = _rows_near_miss(raw)
    if reason is None:
        return []
    raise ValueError(reason)


def parse_items_line(line: str) -> list[str]:
    """Accepted ITEMS grammar → ids (status is not authority)."""
    raw = line.rstrip("\n")
    match = ITEMS_LINE.fullmatch(raw)
    if match:
        return _item_ids_in_body(match.group(1))
    reason = _items_near_miss(raw)
    if reason is None:
        return []
    raise ValueError(reason)


def _item_ids_in_body(body: str) -> list[str]:
    """Ids of a body ``ITEMS_LINE`` accepted, one per item.

    A status may hold ``, `` (``A (waiting, blocked)``), so the body is never split
    on ``, ``. Each item is read whole, id and status together, so a comma inside the
    parentheses never starts a new item.
    """
    return [item.group(1) for item in ITEMS_ITEM_ID.finditer(body)]


def _rows_near_miss(raw: str) -> str | None:
    stripped = raw.strip()
    if not CANDIDATE_ROWS.match(stripped):
        return None
    if raw != stripped and raw[:1] in " \t":
        return "rows_line_indent"
    if re.match(r"^[-*>]", stripped):
        return "rows_line_bullet"
    if not stripped.startswith("ROWS:"):
        return "rows_line_prefix"
    rest = stripped[len("ROWS:") :]
    if rest == "":
        return "rows_line_empty"
    if not rest.startswith(" ") or rest.startswith("  "):
        return "rows_line_spacing"
    body = rest[1:]
    if body.endswith(",") or ",," in body or body.startswith(","):
        return "rows_line_empty_slot"
    if ",  " in body or " ," in body:
        return "rows_line_spacing"
    if "(" in body or ")" in body:
        return "rows_line_status"
    return "rows_line_malformed"


def _items_near_miss(raw: str) -> str | None:
    stripped = raw.strip()
    if not CANDIDATE_ITEMS.match(stripped):
        return None
    if raw != stripped and raw[:1] in " \t":
        return "items_line_indent"
    if re.match(r"^[-*>]", stripped):
        return "items_line_bullet"
    if not stripped.startswith("ITEMS:"):
        return "items_line_prefix"
    rest = stripped[len("ITEMS:") :]
    if rest == "":
        return "items_line_empty"
    if not rest.startswith(" ") or rest.startswith("  "):
        return "items_line_spacing"
    body = rest[1:]
    if body.endswith(",") or ",," in body or body.startswith(","):
        return "items_line_empty_slot"
    if ",  " in body or " ," in body:
        return "items_line_spacing"
    if body.count("(") != body.count(")") or ")" in body.split("(")[0]:
        return "items_line_parens"
    if "((" in body or "()" in body:
        return "items_line_parens"
    return "items_line_malformed"


def _read_tsv(path: Path) -> tuple[list[list[str]] | None, str | None]:
    if not path.exists():
        return [], None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, f"{path}: unreadable ({exc})"
    except UnicodeDecodeError:
        return None, f"{path}: unreadable (not utf-8)"
    rows = []
    for line in text.splitlines():
        if not line:
            continue
        rows.append(line.split("\t"))
    return rows, None


def _discover_seats(root: Path) -> tuple[list[Seat], list[Finding]]:
    findings: list[Finding] = []
    ledger_rows, err = _read_tsv(root / "launch-ledger.tsv")
    if err:
        findings.append(Finding(f"ledger-drift: {err}"))
        ledger_rows = []
    life_rows, err = _read_tsv(root / "seat-lifecycle.tsv")
    if err:
        findings.append(Finding(f"ledger-drift: {err}"))
        life_rows = []
    by_key: dict[tuple[str, str, str, str], list[str]] = {}
    for row in ledger_rows or []:
        if len(row) < 11:
            findings.append(Finding(f"ledger-drift: {root / 'launch-ledger.tsv'}: truncated row"))
            continue
        key = (row[2], row[5], row[7], row[8])
        by_key[key] = row
    launches: dict[str, Seat] = {}
    launch_keys: dict[str, tuple[str, str, str]] = {}
    # The session a launch's `watch` row records, by (label, harness, cwd). A new
    # `launch` row for the same key forgets it: that launch has no session until its
    # own `watch` row, so a stale one is never attributed to it.
    watch_session: dict[tuple[str, str, str], str | None] = {}
    for row in life_rows or []:
        if len(row) < 8:
            findings.append(Finding(f"ledger-drift: {root / 'seat-lifecycle.tsv'}: truncated row"))
            continue
        session_key = (row[2], row[3], row[4])
        if row[1] == "watch":
            watch_session[session_key] = row[6] if SESSION_UUID.fullmatch(row[6]) else None
            continue
        if row[1] != "launch":
            continue
        watch_session.pop(session_key, None)
        launch_keys[row[2]] = session_key
        label = row[2]
        pid = _int_pid(row[7])
        key = (row[3], row[4], row[5], row[7])
        ledger = by_key.get(key)
        brief = Path(ledger[6]) if ledger and ledger[6] not in ("", "-") else None
        cwd = Path(row[4]) if row[4] not in ("", "-") else None
        scratch = None
        if brief is not None:
            scratch = brief.parent
        elif cwd is not None and (cwd / "launch-ledger.tsv").is_file():
            scratch = cwd
        packet = None
        if scratch is not None:
            candidate = scratch / f"handoff-{label}.txt"
            if candidate.is_file():
                packet = candidate
            if brief is None:
                fallback = scratch / "brief.md"
                if fallback.is_file():
                    brief = fallback
        launches[label] = Seat(
            label=label,
            pid=pid,
            brief=brief if brief is not None and brief.is_file() else brief,
            scratch=scratch,
            packet=packet,
            has_launch_row=True,
        )
    for label, seat in launches.items():
        seat.session = watch_session.get(launch_keys[label])
    return list(launches.values()), findings


def _scan_line_file(path: Path, kind: str) -> tuple[list[str], list[Finding]]:
    ids: list[str] = []
    findings: list[Finding] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [], [Finding(f"ledger-drift: {path}: unreadable ({exc})")]
    except UnicodeDecodeError:
        return [], [Finding(f"ledger-drift: {path}: unreadable (not utf-8)")]
    parsers = []
    if kind in ("rows", "both"):
        parsers.append(parse_rows_line)
    if kind in ("items", "both"):
        parsers.append(parse_items_line)
    for line in text.splitlines():
        for parser in parsers:
            try:
                found = parser(line)
            except ValueError as exc:
                findings.append(Finding(f"ledger-drift: {path}: {exc}"))
                break
            if found:
                ids.extend(found)
                break
    return ids, findings


def _row_files(scratch: Path | None) -> list[str]:
    if scratch is None:
        return []
    folder = scratch / "rows"
    if not folder.is_dir():
        return []
    ids = []
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    for name in names:
        if not name.endswith(".row.md"):
            continue
        stem = name[: -len(".row.md")]
        if ROUND_ID.search(stem):
            continue
        ids.append(stem)
    return ids


def _captured(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("timed out") from exc


def _ledger_json(
    db: str | None, argv: list[str], timeout: float
) -> tuple[dict[str, Any] | None, str | None]:
    cmd = [str(LEDGER), "--json"]
    if db:
        cmd += ["--db", db]
    cmd += argv
    try:
        proc = _captured(cmd, timeout)
    except TimeoutError:
        return None, "ledger unreadable: timed out"
    except OSError as exc:
        return None, f"ledger unreadable: {exc}"
    stdout = proc.stdout.strip()
    if not stdout:
        err = (proc.stderr or "").strip() or f"ledger exit {proc.returncode}"
        return None, f"ledger unreadable: {err}"
    try:
        envelope = json.loads(stdout.splitlines()[0])
    except json.JSONDecodeError:
        return None, "ledger unreadable: non-json output"
    if not envelope.get("ok"):
        error = envelope.get("error") or {}
        code = error.get("code") or ""
        message = error.get("message") or "ledger error"
        if code == "empty":
            return {"items": [], "truncated": False}, None
        return None, f"ledger unreadable: {message}"
    data = envelope.get("data")
    if not isinstance(data, dict):
        return None, "ledger unreadable: missing data"
    return data, None


def _item_ids(items: Iterable[dict[str, Any]]) -> set[str]:
    found = set()
    for item in items:
        item_id = item.get("item_id")
        if item_id:
            found.add(str(item_id))
    return found


def _has_item(ids: set[str], row_id: str) -> bool:
    return row_id in ids or f"rm-{row_id}" in ids


@dataclass(frozen=True)
class ClaimFacts:
    """What a D2 finding reads off one item's events."""

    claimed_at: datetime
    leased: bool
    loop_managed: bool


def _payload_holder(payload: dict[str, Any]) -> str | None:
    # row-item's holder_of: owner first, then claim.
    return payload.get("owner") or payload.get("claim") or None


def _parse_recorded_at(value: Any) -> datetime | None:
    if type(value) is not str or not RECORDED_AT.fullmatch(value):
        return None
    fmt = "%Y-%m-%dT%H:%M:%S.%fZ" if "." in value else "%Y-%m-%dT%H:%M:%SZ"
    try:
        return datetime.strptime(value, fmt).replace(tzinfo=UTC)
    except ValueError:
        return None


def _claim_facts(events: Any, state_event_id: Any) -> ClaimFacts | None:
    """The claim time, lease stamp and loop flag of an item, or None when not readable.

    The claim time is the ``recorded_at`` of the earliest ``item.state`` ``claimed``
    event in the unbroken run (by event id, among the item's state events) that ends at
    the item's newest state event and names its holder. A release or any other state
    in between breaks the run. None (never a guess) for a malformed event, a newest
    state event that is not a claim by a holder, or an unparseable time.
    """
    if type(events) is not list or type(state_event_id) is not int:
        return None
    states: list[dict[str, Any]] = []
    loop_managed = False
    for event in events:
        if type(event) is not dict:
            return None
        kind, event_id = event.get("kind"), event.get("id")
        if type(kind) is not str or type(event_id) is not int:
            return None
        if kind == "loop.managed":
            loop_managed = True
        if kind == "item.state":
            if type(event.get("payload")) is not dict:
                return None
            states.append(event)
    states.sort(key=lambda event: event["id"])
    newest = next((i for i, event in enumerate(states) if event["id"] == state_event_id), None)
    if newest is None:
        return None
    current = states[newest]["payload"]
    holder = _payload_holder(current)
    if current.get("status") != "claimed" or holder is None:
        return None
    first = newest
    while first > 0:
        earlier = states[first - 1]["payload"]
        if earlier.get("status") != "claimed" or _payload_holder(earlier) != holder:
            break
        first -= 1
    claimed_at = _parse_recorded_at(states[first].get("recorded_at"))
    if claimed_at is None:
        return None
    return ClaimFacts(claimed_at, "expires_at" in current, loop_managed)


def _age_text(age_seconds: float | None) -> str:
    if age_seconds is None:
        return "unknown"
    days = int(age_seconds // 86400)
    if days >= 1:
        return f"{days}d"
    return f"{int(age_seconds // 3600)}h"


def _release_hint(
    item_id: str,
    holder: str | None,
    ids: AbstractSet[str] | None = None,
    db: str | None = None,
) -> str:
    """One `row-item.sh release` command that releases exactly this item, else a sentence
    saying why none is printed. Never both.

    ``ids`` is every item id the ledger read returned (None when that read is unknown or
    was cut short); ``db`` is the ``--db`` this run read, named in the command."""
    if item_id[:3].lower() == "rm-" and item_id[:3] != "rm-":
        return (
            f"none: {item_id} is not addressable by row-item "
            "(its rm- prefix is not lower case); release it with the ledger CLI"
        )
    legacy = item_id.startswith("rm-")
    row = item_id[3:] if legacy else item_id
    if not ROW_ITEM_LABEL.fullmatch(row):
        return f"none: {item_id} is not a row-item label; release it with the ledger CLI"
    if (
        row[:3].lower() == "rm-"
        or ROW_ITEM_ROUND_END.search(row)
        or ROW_ITEM_ROUND_FIX.search(row)
    ):
        return (
            f"none: row-item refuses {row} as a row id (an rm- prefix or a round id); "
            f"release {item_id} with the ledger CLI"
        )
    if holder is None or not ROW_ITEM_LABEL.fullmatch(holder):
        return (
            f"none: the holder of {item_id} is not a row-item label; "
            "release it with the ledger CLI"
        )
    # row-item resolves <row> as rm-<row> when that item exists, else <row>. For a reported
    # rm-<row> the printed id lands on it. For a reported <row> it does only when no
    # rm-<row> exists; any doubt (an unknown or truncated read) prints no command.
    if not legacy:
        if ids is None:
            return (
                f"none: whether row-item would resolve {row} to {item_id} is unknown "
                "(the ledger read was cut short); release it with the ledger CLI"
            )
        if f"rm-{row}" in ids:
            return (
                f"none: row-item resolves {row} to rm-{row}, not {item_id}; "
                f"release {item_id} with the ledger CLI"
            )
    # A run given --db read that database; the command names it, so a LEDGER_DB naming
    # another ledger cannot redirect it. No --db given: it names none.
    where = f" --db {shlex.quote(os.path.abspath(os.path.expanduser(db)))}" if db else ""
    return (
        f"row-item.sh release {row} --from {shlex.quote(holder)} --to '<seat>' "
        f"{_ROW_ITEM_WHO}{where}"
    )


def _d2_fix(
    item_id: str,
    holder: str | None,
    facts: ClaimFacts | None,
    age_seconds: float | None,
    ids: AbstractSet[str] | None = None,
    db: str | None = None,
) -> str:
    """The D2 fix line: the standing one, unless the claim is lease-less and over 7 days."""
    if facts is None or age_seconds is None or facts.leased:
        return D2_DEFAULT_FIX
    if age_seconds <= LEASELESS_FLAG_SECONDS:
        return D2_DEFAULT_FIX
    if facts.loop_managed:
        return (
            f"loop-managed claim of {item_id} with no lease stamp, older than 7 days: "
            "row-item release is refused for it (row_item_loop_held), so no release command "
            "is printed; see LOOP-RECONCILE-MERGED1"
        )
    return _release_hint(item_id, holder, ids, db)


# Every row-item command printed as a fix is a complete invocation: each verb's
# required arguments are named, and a value this checker cannot know is a quoted
# angle-bracket placeholder (it parses, and row-item refuses it until it is
# replaced by hand).
_ROW_ITEM_WHO = "--harness '<harness>' --agent '<agent>'"


def _close_hint(item_id: str, url: str) -> str:
    # row-item never takes the legacy rm- storage prefix; it adds it itself, and only in
    # lower case. An id that starts with rm- in another case (RM-X) is not addressable: the
    # bare X would resolve to a different item, so no command is printed for it.
    if item_id[:3].lower() == "rm-" and item_id[:3] != "rm-":
        return (
            f"none: {item_id} is not addressable by row-item "
            "(its rm- prefix is not lower case); close it with the ledger CLI"
        )
    row = item_id[3:] if item_id.startswith("rm-") and item_id[3:] else item_id
    cmd = f"row-item.sh close {row}"
    identity = _pr_identity(url)
    if identity and int(identity[2]) > 0:
        owner, repo, number = identity
        cmd += f" --pr https://github.com/{owner}/{repo}/pull/{int(number)}"
    return f"{cmd} --why '<reason>' {_ROW_ITEM_WHO}"


def _ensure_claim_hint(row_id: str) -> str:
    return (
        f"row-item.sh ensure {row_id} --title '<title>' --source '<source>' {_ROW_ITEM_WHO}"
        f" && row-item.sh claim {row_id} --seat '<seat>' {_ROW_ITEM_WHO}"
    )


def _is_claimed(item: dict[str, Any]) -> bool:
    """True when a query row is a claim, its lease live or expired.

    ``query`` reports a live claim as ``status: claimed``. A claim whose lease has
    expired reads ``status: open``, and the row keeps the recorded status in
    ``recorded_status`` (the ledger's read side, ``read_item``; the agent contract
    names the field), so either one saying ``claimed`` is a claim.
    """
    return item.get("status") == "claimed" or item.get("recorded_status") == "claimed"


def _lease_expired(item: dict[str, Any]) -> bool:
    """True when a query row is a claim whose lease has expired.

    ``query`` shows that claim as ``status: open`` with ``recorded_status: claimed``
    and the lease's ``expires_at``; a live claim, or one with no lease stamp, reads
    ``claimed``. This is the list ``doctor`` reports as expired claims, read without
    doctor's search-index refresh.
    """
    return item.get("recorded_status") == "claimed" and item.get("status") == "open"


def _holder(item: dict[str, Any]) -> str:
    return str(item.get("claim") or item.get("owner") or "-")


def _split_holder(holder: str) -> tuple[str, str | None]:
    """Return (launch label, session id) for a holder string.

    Splits only at the last ``@``, and only when the text after it is a lower-case
    UUID in full and the label before it is not empty. Every other holder (no ``@``,
    another suffix, an empty label) is returned whole with no session, so it compares
    exactly as it did before the split existed.
    """
    label, sep, tail = holder.rpartition("@")
    if sep and label and SESSION_UUID.fullmatch(tail):
        return label, tail
    return holder, None


def _join_session(holder_session: str | None, seat: Seat) -> str:
    """How a holder's session meets a launch's watch session.

    ``session``: both carry one and they are equal. ``mismatch``: both carry one and
    they differ, so the launch is another session of the same name. ``name``: one side
    has none, so the name alone decides.
    """
    if holder_session is None or seat.session is None:
        return "name"
    return "session" if holder_session == seat.session else "mismatch"


def _name_only_note(holder_session: str | None, seat: Seat) -> str:
    """A note for a name-only match where exactly one side carries a session."""
    if holder_session is not None and seat.session is None:
        return " (matched by name only: the launch records no session)"
    if holder_session is None and seat.session is not None:
        return " (matched by name only: the holder carries no session)"
    return ""


def _read_events(
    db: str | None, kinds: tuple[str, ...], deadline: float, spent: str
) -> tuple[list[dict[str, Any]], str | None]:
    """Every event of ``kinds``, and why not all of them, if not.

    ``events`` returns the newest rows by id, so a window of time that does not fit
    in one page is split at the oldest time it returned, and both parts are asked
    for. The newer part is needed too: a writer stamps ``recorded_at`` before it takes
    the write lock, and may pass its own, so an event left off the page can carry a
    later time than the oldest one on it. No page is started after ``deadline``
    (``spent`` is then the reason), and none runs past it.
    """
    found: dict[int, dict[str, Any]] = {}
    problem: str | None = None

    def read(window: tuple[datetime | None, datetime | None]):
        remaining = deadline - monotonic()
        if remaining <= 0:
            return None, spent
        argv = ["events"]
        for kind in kinds:
            argv += ["--kind", kind]
        argv += ["--limit", str(EVENT_PAGE_LIMIT)]
        for flag, moment in zip(("--since", "--until"), window):
            if moment is not None:
                argv += [flag, moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")]
        return _ledger_json(db, argv, min(LEDGER_QUERY_TIMEOUT_SEC, remaining))

    windows: list[tuple[datetime | None, datetime | None]] = [(None, None)]
    failed = False
    with ThreadPoolExecutor(max_workers=EVENT_READERS) as pool:
        while windows and not failed:
            asked = [windows.pop() for _ in range(min(EVENT_READERS, len(windows)))]
            for (since, until), (data, err) in zip(asked, list(pool.map(read, asked))):
                if err:
                    problem = err
                    failed = True
                    continue
                page = data.get("events") or []
                found.update((event["id"], event) for event in page)
                if not data.get("truncated"):
                    continue
                times = [_parse_recorded_at(event.get("recorded_at")) for event in page]
                if not times or None in times:
                    problem = "a page has no readable time to page from"
                elif since is not None and since == until:
                    problem = (
                        f"more than {EVENT_PAGE_LIMIT} events share one time, "
                        "so paging cannot advance"
                    )
                elif min(times) == until:
                    # The whole page is at the upper bound: that one time, then all before it.
                    windows += [(until, until), (since, until - EVENT_TIME_STEP)]
                else:
                    # Last in, first out: the older part, which holds the unseen events, first.
                    windows += [(min(times) + EVENT_TIME_STEP, until), (since, min(times))]
    return list(found.values()), problem


def _pr_links_by_item(events: list[dict[str, Any]]) -> dict[str, list[str]]:
    """The PR links a card lists for each item, from its link events.

    The rule is ``_projected_links`` in ``ledger/card.py``: each ``item.linked`` with
    rel ``pr``, then the target of each ``loop.done`` of a build that is not already
    among them. Neither kind decays, and no event takes a link back.
    """
    links: dict[str, list[str]] = {}
    built: list[tuple[str, str]] = []
    for event in sorted(events, key=lambda event: event["id"]):
        payload = event.get("payload") or {}
        target = payload.get("target")
        if not target:
            continue
        if event.get("kind") == "item.linked" and payload.get("rel") == "pr":
            links.setdefault(str(event.get("item_id")), []).append(str(target))
        elif event.get("kind") == "loop.done" and payload.get("operation") == "build":
            built.append((str(event.get("item_id")), str(target)))
    for item_id, target in built:
        urls = links.setdefault(item_id, [])
        if target not in urls:
            urls.append(target)
    return links


def _which_gh() -> str:
    path = shutil.which("gh")
    if not path:
        raise GhError("gh not found on PATH")
    return path


def _gh_run(args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    gh = _which_gh()
    try:
        return _captured([gh, *args], timeout)
    except TimeoutError as exc:
        raise GhError("timed out") from exc


def _gh_failure(proc: subprocess.CompletedProcess[str]) -> str:
    # One line: a notice carries this text, and its count must stay on the same line.
    return " ".join((proc.stderr or proc.stdout or "").split()) or f"gh exit {proc.returncode}"


def _gh_json(args: list[str], timeout: float) -> Any:
    proc = _gh_run(args, timeout)
    if proc.returncode != 0:
        raise GhError(_gh_failure(proc))
    try:
        return json.loads(proc.stdout) if proc.stdout.strip() else None
    except json.JSONDecodeError as exc:
        raise GhError(f"non-json output: {exc}") from exc


def _batch_identity(url: str) -> tuple[str, str, str] | None:
    """The PR a link names, when it can go into a GraphQL query, else None."""
    ident = _pr_identity(url)
    if ident is None:
        return None
    owner, repo, number = ident
    if not (GH_NAME.fullmatch(owner) and GH_NAME.fullmatch(repo) and GH_NUMBER.fullmatch(number)):
        return None
    return ident


def _gh_pr_states(urls: list[str], timeout: float) -> tuple[dict[str, dict[str, Any]], str | None]:
    """``state`` and ``mergedAt`` of each URL (each with a ``_batch_identity``) in one call.

    Returns what was read and why not all of it, if not. ``gh`` exits non-zero when
    any one PR cannot be resolved, but still prints the ones that can.
    """
    parts = []
    for alias, url in enumerate(urls):
        owner, repo, number = _batch_identity(url)
        parts.append(
            f"p{alias}: repository(owner: {json.dumps(owner)}, name: {json.dumps(repo)}) "
            f"{{ pullRequest(number: {number}) {{ state mergedAt }} }}"
        )
    proc = _gh_run(
        ["api", "graphql", "--hostname", "github.com", "-f", "query=query { " + " ".join(parts) + " }"],
        timeout,
    )
    try:
        body = json.loads(proc.stdout)
    except json.JSONDecodeError:
        body = None
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        raise GhError(_gh_failure(proc))
    states: dict[str, dict[str, Any]] = {}
    for alias, url in enumerate(urls):
        repository = data.get(f"p{alias}")
        node = repository.get("pullRequest") if isinstance(repository, dict) else None
        if isinstance(node, dict) and isinstance(node.get("state"), str):
            states[url] = node
    if len(states) == len(urls):
        return states, None
    errors = body.get("errors")
    if errors and isinstance(errors, list) and isinstance(errors[0], dict):
        return states, str(errors[0].get("message") or "gh error")
    return states, "gh returned no state for a PR"


def _id_in_text(row_id: str, text: str) -> bool:
    # `.` continues an id only when an id character follows (ITEM1.5).
    # Trailing `.`, `,`, `;`, `:`, `)`, `!`, `?` still match.
    return (
        re.search(
            rf"(?<![{ID_CHARS}]){re.escape(row_id)}(?![A-Za-z0-9_-]|\.[{ID_CHARS}])",
            text,
        )
        is not None
    )


def _pr_identity(url: str) -> tuple[str, str, str] | None:
    """Scheme http(s), host github.com or www.github.com, owner, repo, PR number."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    host = (parsed.hostname or "").lower()
    if host not in {"github.com", "www.github.com"}:
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 4:
        return None
    owner, repo, kind, number = parts[0], parts[1], parts[2], parts[3]
    if kind.lower() != "pull":
        return None
    if not number.isdigit():
        return None
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return None
    return owner.lower(), repo.lower(), number


def _repo_from_url(url: str) -> tuple[str, str] | None:
    ident = _pr_identity(url)
    if ident is None:
        return None
    owner, repo, number = ident
    return f"{owner}/{repo}", number


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise UsageError(message)


def _build_parser() -> Parser:
    parser = Parser(prog="ledger-drift.py", add_help=True)
    parser.add_argument("--scratch", required=True, help="director scratch directory")
    parser.add_argument(
        "--repo",
        action="append",
        default=[],
        dest="repos",
        help="owner/name to list open PRs from (repeatable)",
    )
    parser.add_argument("--db", default=None, help="ledger database path")
    return parser


def check(
    argv: list[str] | None = None, emit: Callable[[Finding], None] | None = None
) -> list[Finding]:
    """Run every rule. ``emit`` is called with each finding as it is found."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    run_deadline = monotonic() + RUN_BUDGET_SEC
    run_spent = f"the {RUN_BUDGET_SEC}s run budget ran out"
    findings: list[Finding] = []

    def add(finding: Finding) -> None:
        findings.append(finding)
        if emit:
            emit(finding)

    scratch = Path(args.scratch)
    if not scratch.exists():
        add(Finding(f"ledger-drift: scratch missing: {scratch}"))
        seats: list[Seat] = []
    elif not scratch.is_dir():
        add(Finding(f"ledger-drift: scratch not a directory: {scratch}"))
        seats = []
    else:
        seats, seat_findings = _discover_seats(scratch)
        for finding in seat_findings:
            add(finding)

    items_data, err = _ledger_json(
        args.db,
        ["query", "--limit", QUERY_LIMIT],
        min(LEDGER_QUERY_TIMEOUT_SEC, run_deadline - monotonic()),
    )
    items_known = err is None
    # Whether the ids read are every id in the ledger: a release hint rests on it.
    ids_complete = False
    if err:
        add(Finding(f"ledger-drift: {err}"))
        add(
            Finding("ledger-drift: D3 skipped: the ledger query failed, so item absence is unknown")
        )
        items: list[dict[str, Any]] = []
    else:
        items = list(items_data.get("items") or [])
        if items_data.get("truncated"):
            add(Finding("ledger-drift: query truncated"))
            ids_complete = False
        else:
            ids_complete = True

    # Expired leases come off the query rows, never `ledger doctor`, which refreshes the
    # search index beside the database on every call (see the module docstring).
    expired = [item for item in items if _lease_expired(item)]

    pr_links: dict[str, list[str]] = {}
    if items_known:
        link_deadline = monotonic() + LINK_BUDGET_SEC
        link_spent = f"the {LINK_BUDGET_SEC}s budget ran out"
        if run_deadline < link_deadline:
            link_deadline, link_spent = run_deadline, run_spent
        link_events, problem = _read_events(
            args.db, ("item.linked", "loop.done"), link_deadline, link_spent
        )
        pr_links = _pr_links_by_item(link_events)
        if problem:
            add(
                Finding(
                    f"ledger-drift: PR links not all read: {problem}; "
                    f"{len(link_events)} link events read, the number not read is unknown, "
                    "so D1 and D6 may miss items"
                )
            )

    known_ids: set[str] = set()
    seat_rows: dict[str, set[str]] = {}
    seat_from_rows_line: dict[str, set[str]] = {}
    live_by_label: dict[str, Seat] = {}
    for seat in seats:
        live_by_label[seat.label] = seat
        from_line: set[str] = set()
        from_file: set[str] = set()
        if seat.brief is not None and seat.brief.is_file():
            ids, extra = _scan_line_file(seat.brief, "both")
            for finding in extra:
                add(finding)
            from_line.update(ids)
        if seat.packet is not None and seat.packet.is_file():
            ids, extra = _scan_line_file(seat.packet, "items")
            for finding in extra:
                add(finding)
            from_line.update(ids)
        from_file.update(_row_files(seat.scratch))
        mentioned = from_line | from_file
        seat_rows[seat.label] = mentioned
        seat_from_rows_line[seat.label] = from_line
        known_ids.update(mentioned)

    ledger_ids = _item_ids(items)
    for item_id in ledger_ids:
        known_ids.add(item_id)
        if item_id.startswith("rm-") and item_id[3:]:
            known_ids.add(item_id[3:])
    expired_by_id = {str(row["item_id"]): row for row in expired if row.get("item_id")}

    gh_deadline = monotonic() + GH_BUDGET_SEC
    gh_spent = f"the {GH_BUDGET_SEC}s GitHub budget ran out"
    if run_deadline < gh_deadline:
        gh_deadline, gh_spent = run_deadline, run_spent
    gh_failed: list[str] = []

    def gh_error(message: str) -> None:
        if not gh_failed:
            add(Finding(f"ledger-drift: gh failed: {message}"))
            gh_failed.append(message)

    def gh(read: Callable[[float], Any], limit: float) -> tuple[Any, str | None]:
        """One ``gh`` call cut to what is left: (its result, why there is none)."""
        remaining = gh_deadline - monotonic()
        if remaining <= 0:
            return None, gh_spent
        try:
            return read(min(limit, remaining)), None
        except GhError as exc:
            gh_error(str(exc))
            return None, str(exc)

    open_prs: list[dict[str, Any]] = []
    unlisted: list[str] = []
    for repo in args.repos:
        listed, problem = gh(
            lambda timeout: _gh_json(
                ["pr", "list", "--repo", repo, "--state", "open", "--limit", str(OPEN_PR_LIMIT),
                 "--json", "number,headRefName,url,title"],
                timeout,
            ),
            GH_TIMEOUT_SEC,
        )
        if not isinstance(listed, list):
            unlisted.append(problem or "gh returned no list")
            continue
        for pr in listed:
            row = dict(pr)
            row["_repo"] = repo
            open_prs.append(row)
        if len(listed) >= OPEN_PR_LIMIT:
            add(
                Finding(
                    f"ledger-drift: open PRs of {repo} not all listed: the list stopped at "
                    f"{OPEN_PR_LIMIT}, the number not listed is unknown, so D3 and D6 may miss items"
                )
            )
    if unlisted:
        add(
            Finding(
                f"ledger-drift: open PRs not listed for {len(unlisted)} of {len(args.repos)} "
                f"repos: {unlisted[0]}; D3 and D6 may miss items"
            )
        )

    open_by_pr: dict[tuple[str, str, str], dict[str, Any]] = {}
    for pr in open_prs:
        ident = _pr_identity(str(pr.get("url") or ""))
        if ident:
            open_by_pr[ident] = pr

    pairs = [
        (str(item["item_id"]), url)
        for item in items
        if item.get("status") in {"open", "claimed"}
        for url in pr_links.get(str(item["item_id"]), ())
    ]
    # One entry per URL asked for: its state, or None when it was not read.
    views: dict[str, dict[str, Any] | None] = {}
    unread: list[str] = []
    for start in range(0, len(pairs), GH_BATCH_SIZE):
        chunk = pairs[start : start + GH_BATCH_SIZE]
        wanted = [url for url in dict.fromkeys(url for _, url in chunk) if url not in views]
        batch = [url for url in wanted if _batch_identity(url)]
        reason = None
        if batch:
            read, reason = gh(lambda timeout: _gh_pr_states(batch, timeout), GH_BATCH_TIMEOUT_SEC)
            if read is not None:
                states, reason = read
                views.update(states)
                if reason:
                    gh_error(reason)
        for url in wanted:
            if url in batch:
                views.setdefault(url, None)
                continue
            viewed, problem = gh(
                lambda timeout: _gh_json(["pr", "view", url, "--json", "state,mergedAt"], timeout),
                GH_TIMEOUT_SEC,
            )
            views[url] = viewed if isinstance(viewed, dict) else None
            reason = reason or problem
        for item_id, url in chunk:
            viewed = views[url]
            if viewed is None:
                unread.append(reason or "gh returned no state for a PR")
                continue
            if viewed.get("state") != "MERGED":
                continue
            when = viewed.get("mergedAt") or "-"
            add(
                Finding(
                    f"D1 {item_id} open; {url} MERGED {when}",
                    fix=_close_hint(item_id, url),
                )
            )
    if unread:
        add(
            Finding(
                f"ledger-drift: PR states not all read: {unread[0]}; "
                f"{len(unread)} of {len(pairs)} PR links not read, so D1 may miss items"
            )
        )

    now = datetime.now(UTC)
    # A claim with a D4 finding, or with no live seat (then its D2 reason, not yet a finding).
    claim_findings: list[tuple[dict[str, Any], Finding | None, str]] = []
    for item in items:
        if not _is_claimed(item):
            continue
        item_id = str(item["item_id"])
        label = _holder(item)
        holder_label, holder_session = _split_holder(label)
        seat = live_by_label.get(holder_label)
        joined = _join_session(holder_session, seat) if seat else None
        alive = bool(seat and _pid_alive(seat.pid)) and joined != "mismatch"
        lease = expired_by_id.get(item_id)
        if alive and lease:
            when = lease.get("expires_at") or "-"
            note = _name_only_note(holder_session, seat) if seat else ""
            found = Finding(
                f"D4 {item_id} lease expired {when}; holder {label} alive{note}",
                fix="nudge the seat to check in with --items",
            )
            claim_findings.append((item, found, ""))
            continue
        if alive:
            continue
        if seat is None:
            reason = "no launch row"
        elif not _pid_alive(seat.pid):
            reason = f"pid {seat.pid} gone"
        elif joined == "mismatch":
            reason = (
                f"session mismatch: holder session {holder_session}, "
                f"live launch session {seat.session}"
            )
        elif lease:
            reason = f"lease expired {lease.get('expires_at') or '-'}"
        else:
            reason = "no launch row"
        claim_findings.append((item, None, reason))

    # The claim time and the loop flag of every D2 item, from one listing. A listing
    # not wholly read gives no age at all: an unread event could end any claim's run.
    events_by_item: dict[str, list[dict[str, Any]]] = {}
    orphans = sum(1 for _, found, _ in claim_findings if found is None)
    if orphans:
        claim_events, problem = _read_events(
            args.db, ("item.state", "loop.managed"), run_deadline, run_spent
        )
        if problem:
            add(
                Finding(
                    f"ledger-drift: claim events not all read: {problem}; "
                    f"claim age unknown for {orphans} claims"
                )
            )
        else:
            for event in claim_events:
                events_by_item.setdefault(str(event.get("item_id")), []).append(event)

    for item, found, reason in claim_findings:
        if found is not None:
            add(found)
            continue
        item_id = str(item["item_id"])
        facts = _claim_facts(events_by_item.get(item_id, []), item.get("state_event_id"))
        age_seconds = (
            None if facts is None else max(0.0, (now - facts.claimed_at).total_seconds())
        )
        add(
            Finding(
                f"D2 {item_id} claimed by {_holder(item)}; no live seat ({reason}); "
                f"claim age {_age_text(age_seconds)}",
                fix=_d2_fix(
                    item_id,
                    item.get("owner") or item.get("claim") or None,
                    facts,
                    age_seconds,
                    ledger_ids if ids_complete else None,
                    args.db,
                ),
            )
        )

    d3_seen: set[str] = set()
    # D3 reads "no item". When the query failed, item absence is unknown, so neither
    # D3 check runs.
    for seat in seats if items_known else ():
        if not _pid_alive(seat.pid):
            continue
        for row_id in seat_rows.get(seat.label) or ():
            if row_id in d3_seen or _has_item(ledger_ids, row_id):
                continue
            if row_id in (seat_from_rows_line.get(seat.label) or set()):
                source = f"{seat.label}'s ROWS/ITEMS line"
            else:
                source = f"rows/{row_id}.row.md"
            d3_seen.add(row_id)
            add(
                Finding(
                    f"D3 {row_id} in {source}; no item",
                    fix=_ensure_claim_hint(row_id),
                )
            )

    for pr in open_prs if items_known else ():
        title = str(pr.get("title") or "")
        branch = str(pr.get("headRefName") or "")
        url = str(pr.get("url") or "")
        repo = str(pr.get("_repo") or "")
        number = pr.get("number")
        for row_id in sorted(known_ids):
            if row_id in d3_seen or _has_item(ledger_ids, row_id):
                continue
            if not (_id_in_text(row_id, title) or _id_in_text(row_id, branch)):
                continue
            parsed = _repo_from_url(url)
            repo_n = f"{parsed[0]}#{parsed[1]}" if parsed else f"{repo}#{number}"
            d3_seen.add(row_id)
            add(
                Finding(
                    f"D3 {row_id} in branch {branch} on {repo_n}; no item",
                    fix=_ensure_claim_hint(row_id),
                )
            )

    for item in items:
        if not _is_claimed(item):
            continue
        item_id = str(item["item_id"])
        holder = _holder(item)
        holder_label, holder_session = _split_holder(holder)
        for label, mentioned in seat_rows.items():
            seat = live_by_label.get(label)
            if seat is None or not _pid_alive(seat.pid):
                continue
            # The holder's own launch is not a second claimant; another session of the
            # same name is.
            other_session = label == holder_label and _join_session(holder_session, seat) == "mismatch"
            if label == holder_label and not other_session:
                continue
            names_it = item_id in mentioned or any(
                item_id == f"rm-{row}" for row in mentioned
            )
            if not names_it:
                continue
            who = f"{label} (session {seat.session})" if other_session else label
            add(
                Finding(
                    f"D5 {item_id} claimed by {holder} in ledger; {who}'s ROWS line names it",
                    fix="the director decides; claim by the right one",
                )
            )
            break

    for item in items:
        if item.get("status") != "closed":
            continue
        item_id = str(item["item_id"])
        for url in pr_links.get(item_id, ()):
            ident = _pr_identity(url)
            pr = open_by_pr.get(ident) if ident else None
            if pr is None:
                continue
            add(
                Finding(
                    f"D6 {item_id} closed; {url} still OPEN",
                    fix="reopen or close the PR",
                )
            )

    return findings


def main(argv: list[str] | None = None) -> int:
    printed: list[Finding] = []

    def emit(finding: Finding) -> None:
        # One flushed write per finding, so a run cut from outside has shown it.
        printed.append(finding)
        fix = f"\nfix: {finding.fix}" if finding.fix else ""
        print(f"{finding.line}{fix}", flush=True)

    try:
        check(sys.argv[1:] if argv is None else argv, emit)
    except UsageError as exc:
        emit(Finding(f"ledger-drift: usage: {exc}"))
    except Exception as exc:
        emit(Finding(f"ledger-drift: {type(exc).__name__}: {exc}"))
    print(f"ledger-drift: {len(printed)} findings")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
