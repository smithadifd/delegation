#!/usr/bin/env python3
"""Append close-written needs-you asks and elections to an existing ledger.

Open entries become open decisions with an ask; held entries become blocked
decisions with no open ask, the same mapping and identity check the importer
uses. A held entry whose ask an earlier sync left open is blocked after that
ask, or, where its state must not be written, has the ask withdrawn with a
marker; an entry that leaves Held is reopened only from the mapping's own block.

Exit 0 means synced (or planned), 2 means no ledger is configured, and 3
means an entry, append, or election was refused. An entry the ledger refuses
is reported and skipped while every other entry is still appended; a refused
election, or a malformed file (duplicate ids or keys, a missing key or
default), refuses before anything is appended. No database is created here;
the markdown write remains in place for the close to report on any failure.

Ask and election text a picker displays is normalised before the batch is
checked: whitespace runs collapse to one space, the ends are trimmed and the
text is NFC. Any other code point the ledger's display rule refuses refuses
the whole sync before the first append, naming the entry and the field
(``ask_control_character:<field>``), so the sync writes every event of a
batch or none of them.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import unicodedata
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_lib"))

from ledger_import.asks import (
    AskMappingError,
    changed_ask_fields,
    hold_events,
    ledger_snapshots,
    map_held_entries,
    map_open_asks,
    release_events,
)
from ledger_import.importer import (
    _ask_identity_mismatch,
    clean_title,
    foreign_key_reason,
    held_identity_mismatch,
    read_needs_you,
)
from ledger import schema as ledger_schema
from ledger.store import LedgerError, SyncPathError, ValidationError, open_ledger
from ledger.verbs import CliError
from ledger.verbs.elect import (
    record_election,
    validate_election_fields,
    validate_quote_provenance,
)


class SyncError(ValueError):
    """A close input cannot be safely synced."""


# Unicode White_Space: str.isspace() less U+001C-U+001F, which are control
# characters the display rule refuses rather than whitespace to collapse.
_WHITESPACE = re.compile(r"[^\S\x1c-\x1f]+")
# The text a picker displays, per kind (options and rejected labels below).
_DISPLAYED = {
    "decision.asked": ("question", "question_id", "scope"),
    "decision.elected": ("question", "question_id", "scope", "chosen", "chosen_description"),
}
_ELECTION_TEXT = ("question", "chosen", "chosen_description", "scope")


def _display_text(value: str) -> str:
    """Whitespace runs to one space, the ends trimmed, then NFC."""
    return unicodedata.normalize("NFC", _WHITESPACE.sub(" ", value).strip(" "))


def _displayed_fields(kind: str, payload) -> list[tuple[str, object]]:
    fields = [(name, payload.get(name)) for name in _DISPLAYED.get(kind, ())]
    if kind == "decision.asked":
        options = payload.get("options")
        for index, option in enumerate(options if isinstance(options, list) else []):
            if isinstance(option, dict):
                fields += [(f"options[{index}].{name}", option.get(name))
                           for name in ("label", "description")]
    elif kind == "decision.elected":
        rejected = payload.get("rejected")
        fields += [(f"rejected[{index}]", value)
                   for index, value in enumerate(rejected if isinstance(rejected, list) else [])]
    return fields


def _display_problem(kind: str, payload) -> str | None:
    """Why this event's displayed text must not be written, else None.

    The vendored ledger's own write-time rule runs first when it has one, so
    this check refuses everything the ledger would. This caller's check runs
    after it, for a ledger whose rule is narrower (one that refuses only
    control characters) or absent: text normalisation would change, or a
    control, format, surrogate, private-use or unassigned code point. A check
    that raises refuses: it never lets the batch through.
    """
    try:
        rule = getattr(ledger_schema, "refuse_display_control_characters", None)
        if rule is not None:
            rule(kind, payload)
        for name, value in _displayed_fields(kind, payload):
            if isinstance(value, str) and (
                _display_text(value) != value
                or any(unicodedata.category(char).startswith("C") for char in value)
            ):
                return f"ask_control_character:{name}"
        return None
    except ValidationError as exc:
        return str(exc)
    except Exception as exc:  # fail closed: an unexpected check failure refuses
        return f"ask text check failed: {type(exc).__name__}: {exc}"


def _normalised_ask(event):
    """The ask event with its displayed question and option text normalised."""
    payload = dict(event.payload)
    if isinstance(payload.get("question"), str):
        payload["question"] = _display_text(payload["question"])
    if isinstance(payload.get("options"), list):
        payload["options"] = [
            {name: _display_text(value) if name in ("label", "description")
             and isinstance(value, str) else value for name, value in option.items()}
            if isinstance(option, dict) else option
            for option in payload["options"]
        ]
    return replace(event, payload=payload)


def _normalised_election(record: dict) -> dict:
    """``record`` with its displayed election text normalised."""
    record = dict(record)
    for name in _ELECTION_TEXT:
        if isinstance(record.get(name), str):
            record[name] = _display_text(record[name])
    if isinstance(record.get("rejected"), list):
        record["rejected"] = [
            _display_text(value) if isinstance(value, str) else value
            for value in record["rejected"]
        ]
    return record


def _election(value: str | None) -> dict | None:
    if value is None:
        return None
    try:
        record = json.loads(value)
    except json.JSONDecodeError as exc:
        raise SyncError(f"invalid election JSON: {exc.msg}") from exc
    if type(record) is not dict:
        raise SyncError("election must be a JSON object")
    for name in ("ask_key", "question", "chosen", "chosen_description", "scope"):
        if type(record.get(name)) is not str or not record[name].strip():
            raise SyncError(f"election missing field: {name}")
    for name in ("rejected", "quotes"):
        if type(record.get(name)) is not list or any(type(v) is not str for v in record[name]):
            raise SyncError(f"election {name} must be a string array")
    # Quotes stay verbatim: each must be a substring of the quoted utterance.
    record = _normalised_election(record)
    validate_election_fields(
        record["question"], record["chosen"], record["chosen_description"],
        record["rejected"], record["scope"],
    )
    return record


def _existing(lg, key: str):
    return lg._conn.execute(
        "SELECT id, kind, item_id, payload FROM events WHERE idempotency_key = ?", (key,)
    ).fetchone()


def _append_once(lg, event) -> int:
    """Append a planned event unless its key exists; return the count added."""
    if _existing(lg, event.idempotency_key) is not None:
        return 0
    lg.append(
        kind=event.kind, payload=event.payload, item_id=event.item_id,
        idempotency_key=event.idempotency_key, harness="session-handoff",
    )
    return 1


def _sync(
    lg, mapped, election: dict | None, held=(),
) -> tuple[int, int, list[tuple[str, list[str]]], list[str]]:
    """Append every entry that maps cleanly; return the reasons for the rest.

    An entry the ledger refuses (its item is another decision, or any key it
    would write already belongs to another item or kind) is skipped whole and
    reported, as the importer does, so one edited key does not hold back the
    rest of the close. Every key an entry would write is checked before any of
    its events is appended. The election stays all-or-nothing: any problem
    with it refuses before any append.
    """
    appended = 0
    existing = 0
    stale = []
    refused: list[str] = []
    election_target = None
    election_prior = None
    mapped = [(item, created, _normalised_ask(asked)) for item, created, asked in mapped]
    batch = list(mapped), list(held)
    snapshots = ledger_snapshots(
        lg, [row[0].item_id for row in mapped] + [item.item_id for item in held]
    )
    election_item = None
    if election is not None:
        election_item = next(
            (row[0].item_id for row in mapped if row[0].fields["key"] == election["ask_key"]),
            None,
        )

    def lookup(key: str):
        row = _existing(lg, key)
        return None if row is None else {"kind": row["kind"], "item_id": row["item_id"]}

    def open_problem(item, created, asked) -> str | None:
        snapshot = snapshots.get(item.item_id)
        if snapshot is not None:
            problem = _ask_identity_mismatch(
                item, {"type": snapshot.type}, set(snapshot.keys), snapshot.created_key,
            )
            if problem is not None:
                return problem
        planned = ([created] if snapshot is None else releases[item.item_id]) + [asked]
        return foreign_key_reason(item.item_id, planned, lookup)

    accepted = []
    releases = {}
    for item, created, asked in mapped:
        releases[item.item_id] = release_events(snapshots.get(item.item_id), item.source)
        problem = open_problem(item, created, asked)
        if problem is not None:
            if item.item_id == election_item:
                raise SyncError(problem)
            refused.append(problem)
            continue
        accepted.append((item, created, asked))
    mapped = accepted
    holds = {}
    held_accepted = []
    for item in held:
        snapshot = snapshots.get(item.item_id)
        if snapshot is not None:
            problem = held_identity_mismatch(
                item, {"type": snapshot.type}, set(snapshot.keys), snapshot.created_key,
            )
            if problem is not None:
                refused.append(problem)
                continue
        holds[item.item_id] = hold_events(snapshot, item.source)
        planned = list(item.events) if snapshot is None else holds[item.item_id]
        problem = foreign_key_reason(item.item_id, planned, lookup)
        if problem is not None:
            refused.append(problem)
            continue
        held_accepted.append(item)
    held = held_accepted
    if election is not None:
        election_target = next(
            (row for row in mapped if row[0].fields["key"] == election["ask_key"]), None
        )
        if election_target is None:
            raise SyncError(f"election ask key not found: {election['ask_key']}")
        item, _, asked = election_target
        asked_row = _existing(lg, asked.idempotency_key)
        if asked_row is not None and (
            asked_row["kind"] != asked.kind or asked_row["item_id"] != item.item_id
        ):
            raise SyncError(f"ask key already belongs to another event: {asked.idempotency_key}")
        question = (
            json.loads(asked_row["payload"])["question"]
            if asked_row is not None else asked.payload["question"]
        )
        if clean_title(election["question"]) != question:
            raise SyncError(f"election question does not match ask {item.item_id}")
        validate_quote_provenance(lg, election.get("quote_ref"), election["quotes"])
        key = f"needs-you:{election['ask_key']}:decision.elected"
        election_prior = _existing(lg, key)
        if election_prior is not None:
            expected = {
                name: election[name] for name in (
                    "question", "chosen", "chosen_description", "rejected", "scope",
                    "quote_ref", "quotes",
                )
            }
            if asked_row is None:
                raise SyncError(f"ask append missing: {asked.idempotency_key}")
            expected["asked_event_id"] = asked_row["id"]
            expected["question_id"] = election["ask_key"]
            prior = json.loads(election_prior["payload"])
            if (election_prior["kind"] != "decision.elected"
                    or election_prior["item_id"] != item.item_id
                    or type(prior) is not dict
                    or _normalised_election(prior) != expected):
                raise SyncError(f"election key already belongs to another event: {key}")
        elif asked_row is not None and lg._conn.execute(
            "SELECT 1 FROM v_open_decisions WHERE item_id = ? AND asked_event_id = ?",
            (item.item_id, asked_row["id"]),
        ).fetchone() is None and not (
            # Withdrawn only by the held mapping, which the release below
            # lifts before the election is recorded.
            item.item_id in snapshots
            and asked_row["id"] in snapshots[item.item_id].open_after_release()
        ):
            raise SyncError(f"ask is not an open decision.asked on item {item.item_id}: {asked_row['id']}")

    # The batch pre-check: every event this sync could append, and the
    # election, must pass the display rule before the first append, so one bad
    # ask refuses the whole sync with nothing written.
    all_mapped, all_held = batch
    planned = [(item.item_id, event) for item, *events in all_mapped for event in events]
    planned += [(item_id, event) for item_id, events in releases.items() for event in events]
    planned += [(item.item_id, event) for item in all_held for event in item.events]
    planned += [(item_id, event) for item_id, events in holds.items() for event in events]
    for item_id, event in planned:
        problem = _display_problem(event.kind, event.payload)
        if problem is not None:
            raise SyncError(f"{item_id}: {problem}")
    if election is not None:
        payload = {name: election[name] for name in (*_ELECTION_TEXT, "rejected")}
        payload["question_id"] = election["ask_key"]
        problem = _display_problem("decision.elected", payload)
        if problem is not None:
            raise SyncError(f"election {election['ask_key']}: {problem}")

    try:
        for item, created, asked in mapped:
            item_exists = lg._conn.execute(
                "SELECT 1 FROM v_items WHERE item_id = ?", (item.item_id,)
            ).fetchone()
            if item_exists is None:
                lg.append(
                    kind=created.kind, payload=created.payload,
                    item_id=created.item_id, idempotency_key=created.idempotency_key,
                    harness="session-handoff",
                )
                appended += 1
            else:
                for release in releases[item.item_id]:
                    appended += _append_once(lg, release)
            row = _existing(lg, asked.idempotency_key)
            if row is None:
                lg.append(
                    kind=asked.kind, payload=asked.payload,
                    item_id=asked.item_id, idempotency_key=asked.idempotency_key,
                    harness="session-handoff",
                )
                appended += 1
            elif row["kind"] != asked.kind or row["item_id"] != item.item_id:
                raise SyncError(f"ask key already belongs to another event: {asked.idempotency_key}")
            else:
                existing += 1
                changed = changed_ask_fields(json.loads(row["payload"]), asked.payload)
                if changed:
                    stale.append((item.item_id, changed))

        for item in held:
            item_exists = lg._conn.execute(
                "SELECT 1 FROM v_items WHERE item_id = ?", (item.item_id,)
            ).fetchone()
            if item_exists is None:
                # The importer's own events: a blocked decision and its key note.
                for event in item.events:
                    appended += _append_once(lg, event)
                continue
            for hold in holds[item.item_id]:
                appended += _append_once(lg, hold)

        if election_target is not None:
            item, _, asked = election_target
            asked_row = _existing(lg, asked.idempotency_key)
            if asked_row is None:
                raise SyncError(f"ask append missing: {asked.idempotency_key}")
            if election_prior is not None:
                existing += 1
            else:
                record_election(
                    lg,
                    item_id=item.item_id,
                    question=election["question"],
                    chosen=election["chosen"],
                    chosen_description=election["chosen_description"],
                    rejected=election["rejected"],
                    scope=election["scope"],
                    quote_ref=election.get("quote_ref"),
                    quotes=election["quotes"],
                    asked_event_id=asked_row["id"],
                    idempotency_key=key,
                    harness="session-handoff",
                )
                appended += 1
    except (OSError, sqlite3.Error, LedgerError, ValidationError, SyncError, CliError) as exc:
        if appended:
            unit = "event" if appended == 1 else "events"
            raise SyncError(f"{exc}; {appended} {unit} appended before failure") from exc
        raise
    return appended, existing, stale, refused


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--needs-you", required=True, type=Path)
    parser.add_argument("--db", help="existing ledger DB (or LEDGER_DB)")
    parser.add_argument("--election", help="JSON answer with ask_key and ledger elect fields")
    parser.add_argument("--plan", action="store_true", help="show mapping without opening a DB")
    args = parser.parse_args(argv)
    db = args.db or os.environ.get("LEDGER_DB")
    if not db:
        print("ledger not configured; dual-write skipped", file=sys.stderr)
        return 2
    try:
        election = _election(args.election)
        text = read_needs_you(args.needs_you)
        mapped = map_open_asks(
            args.needs_you, text,
            election_key=election["ask_key"] if election else None,
        )
        held = map_held_entries(args.needs_you, text)
        if args.plan:
            for item, created, asked in mapped:
                print(f"plan\t{item.item_id}\t{created.idempotency_key}\t{asked.idempotency_key}")
            for item in held:
                print(f"plan\t{item.item_id}\t{item.events[0].idempotency_key}\theld")
            if election:
                print(f"plan\tdecision.elected\tneeds-you:{election['ask_key']}:decision.elected")
            return 0
        with open_ledger(db, create=False) as lg:
            appended, existing, stale, refused = _sync(lg, mapped, election, held)
        print(f"ledger synced: appended={appended} existing={existing} stale={len(stale)}"
              f" refused={len(refused)}")
        for item_id, changed in stale:
            print(f"stale ask {item_id}: {', '.join(changed)}")
        for reason in refused:
            print(f"ledger sync refused: {' '.join(reason.splitlines())}", file=sys.stderr)
        return 3 if refused else 0
    except (
        OSError, UnicodeError, sqlite3.Error, LedgerError, SyncPathError,
        ValidationError, AskMappingError, SyncError, CliError,
    ) as exc:
        print(f"ledger sync refused: {str(exc).replace(chr(10), ' ')}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
