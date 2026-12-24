"""Map live needs-you entries to decision items and asked events.

The entry's ``key:`` is permanent across moves and wording edits, so it owns
the ``decision.asked`` idempotency key. For an ordinary ask, the single offered
option has the full ``default:`` text as its label; an option pick instead
offers its lettered choices with their descriptions. The ask also keeps the
heading as written (``title_raw``) and the entry's raw markdown (``body``), so a
reader can show everything the entry said, not only the mapped fields.

Sections map to item state the same way for every writer: an ``## Open asks``
entry is an open decision with an open ask, and a ``## Held by Andrew`` entry
is a blocked decision with no open ask. Ledgers written before that rule may
hold an open ask on a held entry; ``hold_events`` repairs that by appending a
blocked ``item.state`` after the ask, which ``v_open_decisions`` honours. Where
the mapping must not write state (a claimed or loop-managed item, or a state a
person set after an earlier hold), it withdraws the ask with a
``decision.held`` marker instead, so the ledger and markdown agree on which
asks are open without overriding anyone's state.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from ledger_import.importer import (
    PlannedEvent,
    PlannedItem,
    _ny_entries,
    _section_span,
    collect_asks,
    needs_you_lines,
)

_KEY = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
_PICK_LABEL = re.compile(r"^([A-Z])\s+[—–-]\s+\S")


class AskMappingError(ValueError):
    """A live entry cannot safely become a ledger ask."""


# Ask fields added after asks were first written. A stored ask that predates
# one of them is not stale for lacking it: events are append-only, so that ask
# can never gain the field, and flagging it would mark every older ask changed.
# Once a stored ask carries the field, a later difference is reported as usual.
LATE_ASK_FIELDS = frozenset({"body", "title_raw"})


def changed_ask_fields(stored: dict, mapped: dict) -> list[str]:
    """Name fields whose stored and current ask payloads differ."""
    return sorted(name for name in stored.keys() | mapped.keys()
                  if name != "source"
                  and not (name in LATE_ASK_FIELDS and name not in stored)
                  and (name not in stored or name not in mapped
                       or stored[name] != mapped[name]))


def ask_events(item: PlannedItem) -> tuple[PlannedEvent, PlannedEvent]:
    """Return the import-compatible creation and key-based ask for an entry."""
    key = item.fields.get("key", "")
    if not _KEY.fullmatch(key):
        raise AskMappingError(f"{item.item_id}: missing or invalid key")
    default = next((item.fields[name] for name in (
        "default", "default (revised)", "default if unanswered"
    ) if item.fields.get(name)), "")
    if not default:
        raise AskMappingError(f"{item.item_id}: missing default")
    declared = item.fields.get("kind") or item.fields.get("type") or ""
    if declared == "option-pick":
        labels = [label for label, _ in item.options]
        if item.malformed_option or len(labels) < 2 or len(set(labels)) != len(labels):
            raise AskMappingError(f"{item.item_id}: malformed option pick")
        for name, value in (("recommendation", item.fields.get("recommendation", "")),
                            ("default", default)):
            match = _PICK_LABEL.match(value)
            if match is None or match.group(1) not in labels:
                raise AskMappingError(f"{item.item_id}: invalid {name} for option pick")
        options = [
            {"label": label, "description": description}
            for label, description in item.options
        ]
    else:
        options = [{"label": default}]
    payload: dict = {
        "question": item.title,
        "options": options,
        "default": default,
        "source": item.source,
        "question_id": key,
    }
    if item.fields.get("recommendation"):
        payload["recommendation"] = item.fields["recommendation"]
    if item.title_raw:
        payload["title_raw"] = item.title_raw
    if item.body:
        payload["body"] = item.body
    for target, names in (
        ("ask", ("ask",)),
        ("effort", ("effort", "effort to decide")),
        ("added", ("added",)),
        ("ask_kind", ("kind", "type")),
        ("unblocks", ("unblocks",)),
    ):
        value = next((item.fields[name] for name in names if item.fields.get(name)), "")
        if value:
            payload[target] = value
    return item.events[0], PlannedEvent(
        kind="decision.asked",
        payload=payload,
        item_id=item.item_id,
        idempotency_key=f"needs-you:{key}:decision.asked",
    )


def map_open_asks(
    path: Path, text: str, *, election_key: str | None = None,
    on_error: Callable[[PlannedItem, AskMappingError], None] | None = None,
) -> list[tuple[PlannedItem, PlannedEvent, PlannedEvent]]:
    """Map open asks, plus a just-resolved ask when this close elected it.

    Held entries never map to an ask (see ``map_held_entries``). An importer
    can report individual refusals while the close path remains strict and
    refuses the entire sync.
    """
    lines = needs_you_lines(text)
    owners: dict[str, str] = {}
    conflicts: dict[str, str] = {}
    id_counts: dict[str, int] = {}
    for heading in ("## Open asks", "## Held by Andrew", "## Resolved"):
        span = _section_span(lines, heading)
        if span is None:
            continue
        for item_id, _, key, *_ in _ny_entries(lines, *span):
            id_counts[item_id] = id_counts.get(item_id, 0) + 1
            if not key:
                continue
            if key in owners:
                reason = f"key {key} belongs to both {owners[key]} and {item_id}"
                if on_error is None:
                    raise AskMappingError(reason)
                conflicts[owners[key]] = reason
                conflicts[item_id] = reason
            owners[key] = item_id
    mapped: list[tuple[PlannedItem, PlannedEvent, PlannedEvent]] = []
    for item in collect_asks(path, text, include_resolved=election_key is not None):
        if not re.fullmatch(r"NY-\d+", item.item_id):
            continue  # Held pointer bullets are not NY decision entries.
        if item.origin == "needs_you_held":
            continue  # Held = blocked with no open ask, for every writer.
        if item.origin == "needs_you_resolved" and item.fields.get("key") != election_key:
            continue
        if id_counts.get(item.item_id, 0) > 1:
            exc = AskMappingError(f"duplicate needs-you id: {item.item_id}")
            if on_error is None:
                raise exc
            on_error(item, exc)
            continue
        if item.item_id in conflicts:
            on_error(item, AskMappingError(conflicts[item.item_id]))
            continue
        try:
            created, asked = ask_events(item)
        except AskMappingError as exc:
            if on_error is None:
                raise
            on_error(item, exc)
            continue
        key = item.fields["key"]
        if key in owners and owners[key] != item.item_id:
            raise AskMappingError(f"key {key} belongs to both {owners[key]} and {item.item_id}")
        owners[key] = item.item_id
        mapped.append((item, created, asked))
    return mapped


def map_held_entries(path: Path, text: str) -> list[PlannedItem]:
    """Return the ``### NY-`` entries under ``## Held by Andrew``.

    A held entry becomes a blocked decision with no ask, so it needs no
    ``default:``. Duplicate ids are refused here; key conflicts are refused by
    ``map_open_asks``, which scans every section.
    """
    lines = needs_you_lines(text)
    id_counts: dict[str, int] = {}
    for heading in ("## Open asks", "## Held by Andrew", "## Resolved"):
        span = _section_span(lines, heading)
        if span is None:
            continue
        for item_id, *_ in _ny_entries(lines, *span):
            id_counts[item_id] = id_counts.get(item_id, 0) + 1
    held = []
    for item in collect_asks(path, text):
        if item.origin != "needs_you_held" or not re.fullmatch(r"NY-\d+", item.item_id):
            continue
        if id_counts.get(item.item_id, 0) > 1:
            raise AskMappingError(f"duplicate needs-you id: {item.item_id}")
        held.append(item)
    return held


@dataclass(frozen=True)
class AskMark:
    """The latest ``decision.held`` marker on one ask, or on the item itself."""

    event_id: int
    status: str
    key: str


@dataclass(frozen=True)
class ItemSnapshot:
    """Current state of one item, derived from its events as ``v_items`` does."""

    item_id: str
    type: str
    status: str
    created_event_id: int
    created_key: str
    state_event_id: int | None
    state_key: str
    managed: bool
    unelected_asks: tuple[int, ...]
    held_before: bool = False
    marks: Mapping[int, AskMark] = field(default_factory=dict)
    keys: frozenset[str] = frozenset()
    asks: tuple[int, ...] = ()
    # The latest item-level marker: a hold recorded on an item with no ask.
    item_mark: AskMark | None = None

    def _visible(self, hold_state_id: int | None, marked: Iterable[int]) -> tuple[int, ...]:
        hidden = set(marked)
        asks = [ask for ask in self.unelected_asks if ask not in hidden]
        if hold_state_id is not None:
            asks = [ask for ask in asks if ask > hold_state_id]
        return tuple(asks)

    @property
    def hold_state_id(self) -> int | None:
        """The current state's event id when it is the held mapping's own block.

        Only that block withdraws asks in the view; a block a person sets
        leaves the question open, to answer once its blockers clear.
        """
        if (self.status == "blocked" and self.state_event_id is not None
                and self.state_key.startswith(f"needs-you:{self.item_id}:item.state:blocked:")):
            return self.state_event_id
        return None

    @property
    def open_asks(self) -> tuple[int, ...]:
        """Asks ``v_open_decisions`` lists, mirroring the view.

        An ask is open unless an election closes it, the held mapping's own
        block was recorded after it, or its latest ``decision.held`` marker
        holds it. An ask recorded after that block is a new question.
        """
        held = [ask for ask, mark in self.marks.items() if mark.status == "held"]
        return self._visible(self.hold_state_id, held)

    def open_after_release(self) -> tuple[int, ...]:
        """Asks that would be open once ``release_events`` are appended.

        On a loop-managed item no state is released, but the mapping's own
        markers still are, exactly as ``release_events`` does.
        """
        if self.type != "decision":
            return self.open_asks
        released_state = not self.managed and held_by_needs_you(self)
        hold_state_id = None if released_state else self.hold_state_id
        held = [ask for ask, mark in self.marks.items()
                if mark.status == "held" and not _ours(mark.key, self.item_id)]
        return self._visible(hold_state_id, held)

    @property
    def state_is_ours(self) -> bool:
        """True when the current state came from the needs-you mapping.

        That is a state event this mapping appended, or no state event at all
        on an item an import or sync created.
        """
        if self.state_event_id is None:
            return self.created_key.startswith("import:")
        return self.state_key.startswith(f"needs-you:{self.item_id}:item.state:")


def _ours(key: str, item_id: str) -> bool:
    return key.startswith(f"needs-you:{item_id}:")


def _closes(elected: Mapping[str, Any], ask: Mapping[str, Any]) -> bool:
    """Mirror ``v_open_decisions``: does this election close this ask?"""
    payload = elected["payload"]
    if elected["id"] <= ask["id"]:
        return False
    if payload.get("asked_event_id") == ask["id"]:
        return True
    return (payload.get("asked_event_id") is None
            and payload.get("question_id") is not None
            and payload.get("question_id") == ask["payload"].get("question_id"))


def item_snapshots(events: Iterable[Mapping[str, Any]]) -> dict[str, ItemSnapshot]:
    """Derive item state from events carrying ``id``, ``kind``, ``item_id``,
    ``idempotency_key`` and ``payload``.

    Loop-managed items are marked so callers never write state onto them:
    their status follows the loop's own close rules.
    """
    by_item: dict[str, list[Mapping[str, Any]]] = {}
    for event in sorted(events, key=lambda row: row["id"]):
        if event.get("item_id"):
            by_item.setdefault(event["item_id"], []).append(event)
    snapshots: dict[str, ItemSnapshot] = {}
    for item_id, rows in by_item.items():
        created = next((row for row in rows if row["kind"] == "item.created"), None)
        if created is None:
            continue
        states = [row for row in rows if row["kind"] == "item.state"]
        latest = states[-1] if states else None
        status = (latest["payload"].get("status") if latest is not None
                  else created["payload"].get("status")) or "open"
        asks = [row for row in rows if row["kind"] == "decision.asked"]
        elections = [row for row in rows if row["kind"] == "decision.elected"]
        marks: dict[int, AskMark] = {}
        item_mark: AskMark | None = None
        for row in rows:
            if row["kind"] == "decision.held":
                mark = AskMark(row["id"], row["payload"]["status"],
                               row.get("idempotency_key") or "")
                if "asked_event_id" in row["payload"]:
                    marks[row["payload"]["asked_event_id"]] = mark
                else:
                    item_mark = mark
        hold_prefix = f"needs-you:{item_id}:item.state:blocked:"
        created_key = created.get("idempotency_key") or ""
        mark_prefix = f"needs-you:{item_id}:decision.held:held:"
        # Held before: a hold state or a held marker this mapping appended, or
        # a creation as blocked by a needs-you import or sync (a held entry's
        # first mapping). Markers count: a state a person sets after the
        # mapping withdrew an ask by marker is never overwritten.
        held_before = (
            any((row.get("idempotency_key") or "").startswith(hold_prefix) for row in states)
            or any(row["kind"] == "decision.held"
                   and (row.get("idempotency_key") or "").startswith(mark_prefix)
                   for row in rows)
            or (created["payload"].get("status") == "blocked"
                and created_key.startswith("import:"))
        )
        snapshots[item_id] = ItemSnapshot(
            item_id=item_id,
            type=created["payload"].get("type") or "",
            status=status,
            created_event_id=created["id"],
            created_key=created.get("idempotency_key") or "",
            state_event_id=latest["id"] if latest is not None else None,
            state_key=(latest.get("idempotency_key") or "") if latest is not None else "",
            managed=any(row["kind"] in ("loop.managed", "loop.closed") for row in rows),
            unelected_asks=tuple(
                ask["id"] for ask in asks
                if not any(_closes(elected, ask) for elected in elections)
            ),
            held_before=held_before,
            marks=marks,
            keys=frozenset(_carried_keys(rows)),
            asks=tuple(ask["id"] for ask in asks),
            item_mark=item_mark,
        )
    return snapshots


def _carried_keys(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    """Needs-you keys an item's events carry: ask question ids and key notes."""
    keys: set[str] = set()
    for row in rows:
        payload = row["payload"]
        value = None
        if row["kind"] == "decision.asked":
            value = payload.get("question_id")
        elif row["kind"] == "item.note":
            text = payload.get("text")
            if isinstance(text, str) and text.startswith("key: "):
                value = text[len("key: "):]
        if isinstance(value, str) and value:
            keys.add(value)
    return keys


def ledger_snapshots(lg, item_ids: Iterable[str]) -> dict[str, ItemSnapshot]:
    """Snapshot the named items from an open ledger handle."""
    rows = []
    for item_id in dict.fromkeys(item_ids):
        rows.extend(
            {"id": event.id, "kind": event.kind, "item_id": event.item_id,
             "idempotency_key": event.idempotency_key, "payload": event.payload}
            for event in lg.events(item_id=item_id)
        )
    return item_snapshots(rows)


def _state_event(item_id: str, status: str, prior: int, source: str) -> PlannedEvent:
    payload: dict[str, Any] = {"status": status}
    if source:
        payload["source"] = source
    return PlannedEvent(
        kind="item.state",
        payload=payload,
        item_id=item_id,
        idempotency_key=f"needs-you:{item_id}:item.state:{status}:after-{prior}",
    )


def _mark_event(
    snapshot: ItemSnapshot, ask_id: int | None, status: str, source: str,
) -> PlannedEvent:
    """A ``decision.held`` marker on one ask, or on the item when ``ask_id`` is None.

    An item-level marker hides nothing in the view (there is no ask); it only
    records that the mapping held, or released, the item.
    """
    prior = snapshot.item_mark if ask_id is None else snapshot.marks.get(ask_id)
    payload: dict[str, Any] = {"status": status}
    if ask_id is not None:
        payload["asked_event_id"] = ask_id
    if source:
        payload["source"] = source
    target = "item" if ask_id is None else ask_id
    return PlannedEvent(
        kind="decision.held",
        payload=payload,
        item_id=snapshot.item_id,
        idempotency_key=(f"needs-you:{snapshot.item_id}:decision.held:{status}:"
                         f"{target}:after-{prior.event_id if prior else 0}"),
    )


def may_hold_state(snapshot: ItemSnapshot) -> bool:
    """May the held mapping write a blocked state onto this item?

    Never onto a loop-managed, closed or claimed item, and never over a block a
    person set: the mapping could later release only its own block, so a
    person's block must stay theirs. Otherwise only when the current state is
    the mapping's own, or when the mapping has never held the item (by state
    or by marker), so a state a person set after a hold, such as a manual
    reopen, is never overridden. A person's open from before any hold is
    re-blocked when the entry moves to Held: that is the mapping's job.
    """
    if snapshot.managed or snapshot.status in ("closed", "claimed"):
        return False
    if snapshot.status == "blocked" and not snapshot.state_is_ours:
        return False
    return snapshot.state_is_ours or not snapshot.held_before


def hold_events(snapshot: ItemSnapshot | None, source: str) -> list[PlannedEvent]:
    """Map an existing decision whose entry is held: blocked, with no open ask.

    The item is blocked when ``may_hold_state`` allows it; a block after its
    asks withdraws them. Where the mapping may not write state, each unelected
    ask is withdrawn with a ``decision.held`` marker instead, which changes no
    item state. That includes an ask a person's block already hides: the
    marker records that the entry went Held, so a state the person sets later
    (say, reopening) is recognised as after the hold and never overwritten,
    and the ask stays withdrawn. An ask whose latest marker already holds it
    is left alone. When every ask is elected and the mapping has never held
    the item, the latest ask still gets a marker, which changes nothing in
    the view but records the hold; an item with no ask to mark (for example
    one an older import created with only its key note) gets an item-level
    marker for the same reason. Keys name the event they follow, so a retry
    adds nothing and a later hold is a new event.
    """
    if snapshot is None or snapshot.type != "decision":
        return []
    if may_hold_state(snapshot):
        if snapshot.status == "blocked" and not snapshot.open_asks:
            return []
        prior = snapshot.state_event_id or snapshot.created_event_id
        return [_state_event(snapshot.item_id, "blocked", prior, source)]

    def unmarked(ask: int) -> bool:
        return not (ask in snapshot.marks and snapshot.marks[ask].status == "held")

    to_mark: list[int | None] = [ask for ask in snapshot.unelected_asks if unmarked(ask)]
    if not to_mark and not snapshot.held_before:
        to_mark = [ask for ask in snapshot.asks if unmarked(ask)][-1:] or [None]
    return [_mark_event(snapshot, ask, "held", source) for ask in to_mark]


def held_by_needs_you(snapshot: ItemSnapshot) -> bool:
    """True when the item's block came from the held mapping, not from a person."""
    if snapshot.status != "blocked":
        return False
    if snapshot.state_event_id is not None:
        return snapshot.state_key.startswith(f"needs-you:{snapshot.item_id}:item.state:blocked:")
    return (snapshot.created_key.startswith("import:")
            and snapshot.created_key.endswith(":item.created"))


def release_events(snapshot: ItemSnapshot | None, source: str) -> list[PlannedEvent]:
    """Map an existing decision whose entry is open again.

    The item is reopened only from a block the held mapping set; a block set
    any other way (for example by ``ledger state``) is kept. Asks the mapping
    withdrew with a marker are released, as is its item-level marker.
    """
    if snapshot is None or snapshot.type != "decision":
        return []
    events: list[PlannedEvent] = []
    if not snapshot.managed and held_by_needs_you(snapshot):
        prior = snapshot.state_event_id or snapshot.created_event_id
        events.append(_state_event(snapshot.item_id, "open", prior, source))
    events.extend(
        _mark_event(snapshot, ask, "released", source)
        for ask, mark in sorted(snapshot.marks.items())
        if mark.status == "held" and _ours(mark.key, snapshot.item_id)
        and ask in snapshot.unelected_asks
    )
    mark = snapshot.item_mark
    if mark is not None and mark.status == "held" and _ours(mark.key, snapshot.item_id):
        events.append(_mark_event(snapshot, None, "released", source))
    return events
