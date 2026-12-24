#!/usr/bin/env python3
"""Advance one ledger item using only loop-writer events as workflow authority."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "scripts" / "ledger"
LEDGER_LIB = ROOT / "skills" / "_lib"
if str(LEDGER_LIB) not in sys.path:
    sys.path.insert(0, str(LEDGER_LIB))

from ledger import lease  # noqa: E402
from ledger.loop import (  # noqa: E402
    claim_operation,
    close_item,
    finish_operation,
    manage_item,
    record_progress,
    restamp_claim,
    start_operation,
    take_item,
)
from ledger.store import LedgerError, open_ledger  # noqa: E402
from ledger.schema import PHASES, ValidationError  # noqa: E402
from ledger.verbs import CliError, compose_actor  # noqa: E402

MAX_WAIT_SECONDS = 900
DEFAULT_POLL_SECONDS = 30.0
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_PHASE = 4
ASK_KEY = "work-ask:"
MERGE_ASK_KEY = "work-merge-ask:"
MERGE_CHOSEN = "merge"
HOLD = "hold"
CARD_MD_SUFFIX = ".card.md"
SESSION_STEPS = ("build", "review", "merge")
TERMINAL_STEPS = ("done", "hold", "blocked", "refused")
# DESIGN: a running step renews the loop's claim at least this many times per
# TTL (40 minutes on the default 4-hour lease), so one missed or slow beat
# still leaves most of the lease in hand.
HEARTBEATS_PER_TTL = 6


class WorkError(Exception):
    """A refusal with a one-line message; never a stack trace."""

    def __init__(self, message: str, code: int = EXIT_REFUSED):
        super().__init__(message)
        self.code = code


class ClaimLost(WorkError):
    """The loop no longer holds the item's claim (taken over or closed)."""


def phase_error(action: str, phase: str | None, allowed: tuple[str | None, ...]) -> WorkError:
    shown = ", ".join("none" if value is None else value for value in allowed)
    return WorkError(f"record {action} is out of phase ({phase or 'none'}); allowed: {shown}", EXIT_PHASE)


def ledger(args: list[str], db: str | None) -> dict[str, Any]:
    cmd = [sys.executable, str(LEDGER), "--json"]
    if db:
        cmd += ["--db", db]
    proc = subprocess.run(cmd + args, capture_output=True, text=True, check=False)
    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise WorkError(f"ledger {args[0]} failed: {proc.stderr.strip() or proc.stdout.strip()}") from exc
    if not envelope.get("ok"):
        error = envelope.get("error") or {}
        raise WorkError(f"ledger {args[0]} refused: {error.get('message', 'unknown error')}")
    return envelope["data"]


def db_path(db: str | None) -> str:
    path = db or os.environ.get("LEDGER_DB")
    if not path:
        raise WorkError("pass --db or set LEDGER_DB")
    return path


def open_read(db: str | None):
    try:
        return open_ledger(db_path(db), create=False)
    except Exception as exc:  # noqa: BLE001
        raise WorkError(f"ledger events unreadable: {exc}") from exc


def loop_actor() -> str | None:
    """The actor the loop stamps, composed by the CLI's own rule (SL38).

    DESIGN: with LEDGER_AGENT set this is ``compose_actor`` (``<operator>/<agent>``
    when LEDGER_OPERATOR is also set, the bare agent otherwise), so the loop and
    the same seat's ``ledger`` calls name one holder. With no agent the loop
    keeps its old value (no actor; holder ``work``). A ``/`` in either part is
    refused as the CLI refuses it.
    """
    agent = os.environ.get("LEDGER_AGENT")
    try:
        composed = compose_actor(os.environ.get("LEDGER_OPERATOR"), agent)
    except CliError as exc:
        raise WorkError(str(exc)) from exc
    return composed if agent else None


def attribution() -> dict[str, str | None]:
    return {
        "actor": loop_actor(),
        "harness": os.environ.get("LEDGER_HARNESS"),
        "model": os.environ.get("LEDGER_MODEL"),
        "session": os.environ.get("LEDGER_SESSION"),
    }


def _loop_write(db: str | None, action: str, *args: Any, **kwargs: Any):
    """Single testable boundary for every loop-authority write."""
    try:
        with open_ledger(db_path(db), create=False) as store:
            metadata = attribution()
            if action == "manage":
                return manage_item(store, *args, **kwargs, **metadata)
            if action == "take":
                return take_item(store, *args, **kwargs, **metadata)
            if action == "start":
                return start_operation(store, *args, **kwargs, **metadata)
            if action == "claim-start":
                return claim_operation(store, *args, **kwargs, **metadata)
            if action == "finish":
                return finish_operation(store, *args, **kwargs, **metadata)
            if action == "close":
                return close_item(store, *args, **kwargs, **metadata)
            if action == "progress":
                return record_progress(store, *args, **kwargs, **metadata)
            if action == "restamp":
                return restamp_claim(store, *args, **kwargs)
    except lease.ClaimRefused as exc:
        if exc.code == "claim_lost":
            raise ClaimLost(str(exc)) from exc
        raise WorkError(str(exc)) from exc
    except lease.LeaseConfigError as exc:
        raise WorkError(f"claim lease config refused: {exc}", EXIT_USAGE) from exc
    except (LedgerError, ValidationError, OSError) as exc:
        raise WorkError(f"loop writer refused: {exc}") from exc
    raise AssertionError(action)


def loop_holder() -> str:
    """The name the loop claims and renews under: its actor, else ``work``."""
    return loop_actor() or "work"


def _take_item(item: str, db: str | None) -> None:
    """Take the item for the loop: the claim check, ``loop.managed`` and the claim in ONE transaction.

    ``ledger.loop.take_item`` holds the claim rules (the same
    ``lease.guard_claim`` that ``ledger claim`` applies). A refusal leaves
    nothing written. The claim is a lease stamped from the ledger's claim
    TTL, kept alive by ``ClaimHeartbeat`` while a step runs.
    """
    _loop_write(
        db,
        "take",
        item,
        loop_holder(),
        idempotency_key=f"loop:{item}:managed",
        claim_key=f"loop:{item}:projection:claimed:{uuid.uuid4().hex}",
    )


def _heartbeat_wait(stop: threading.Event, interval: float) -> bool:
    """Wait one heartbeat interval; True once the step has ended."""
    return stop.wait(interval)


class ClaimHeartbeat:
    """Keep the loop's claim alive for as long as one step runs.

    DESIGN: invariant: while the step runs, the loop's lease never lapses,
    and the heartbeat never extends a claim the loop does not hold.
    Entering renews once, synchronously: a claim already lost (taken over
    or closed) raises ``ClaimLost`` before the step starts. A daemon thread
    then renews every ``ttl / HEARTBEATS_PER_TTL`` seconds until the block
    exits; exit stops and joins the thread whether the block returned or
    raised, so no beat outlives the step. Each renewal is
    ``loop.record_progress`` with ``holder``, which writes nothing unless
    the loop still holds the claim. A lost claim stops the beats and is
    reported in ``lost``; the caller must then stop acting on the item. Any
    other failed write extends nothing, is kept in ``errors``, and the next
    interval tries again.
    """

    def __init__(self, item: str, db: str | None, step: str) -> None:
        self.item = item
        self.db = db
        self.step = step
        self.holder = loop_holder()
        try:
            self.ttl = lease.ttl_for_db(db_path(db))
        except lease.LeaseConfigError as exc:
            raise WorkError(f"claim lease config refused: {exc}", EXIT_USAGE) from exc
        self.interval = self.ttl / HEARTBEATS_PER_TTL
        self.beats = 0
        self.lost: str | None = None
        self.errors: list[str] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def renew(self) -> None:
        _loop_write(
            self.db,
            "progress",
            self.item,
            f"{self.step} running",
            idempotency_key=f"loop:{self.item}:progress:{uuid.uuid4().hex}",
            # The progress schema's phases have no "merge"; the text names the step.
            phase=self.step if self.step in PHASES else None,
            ttl_seconds=self.ttl,
            holder=self.holder,
        )
        self.beats += 1

    def _run(self) -> None:
        while not _heartbeat_wait(self._stop, self.interval):
            try:
                self.renew()
            except ClaimLost as exc:
                self.lost = str(exc)
                return
            except Exception as exc:  # noqa: BLE001 - kept, retried next interval
                self.errors.append(str(exc))

    def __enter__(self) -> ClaimHeartbeat:
        self.renew()
        self._thread = threading.Thread(
            target=self._run, name=f"work-heartbeat:{self.item}", daemon=True
        )
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()


def read_card(item: str, db: str | None) -> dict[str, Any]:
    return ledger(["card", item], db)


def check_scopes(item: str, scopes: tuple[str, ...], db: str | None) -> None:
    if not scopes:
        return
    store = open_read(db)
    try:
        others = {row["item_id"] for row in store.items()} - {item}
    finally:
        store.close()
    for scope in scopes:
        named = scope.removeprefix("merge:")
        if (scope.startswith("merge:") and named != item) or named in others:
            raise WorkError(f"--merge-scope {scope} names another item; an election here cannot borrow it")


def read_events(item: str, db: str | None, upto: int) -> list[dict[str, Any]]:
    store = open_read(db)
    try:
        rows = store.events(item_id=item)
    finally:
        store.close()
    return [
        {
            "id": event.id,
            "kind": event.kind,
            "payload": event.payload,
            "recorded_at": event.recorded_at,
            "idempotency_key": event.idempotency_key,
        }
        for event in rows
        if event.id <= upto
    ]


@dataclass
class Facts:
    asks: dict[int, dict[str, Any]] = field(default_factory=dict)
    elections: list[dict[str, Any]] = field(default_factory=list)
    loops: list[dict[str, Any]] = field(default_factory=list)


def facts_from_events(events: list[dict[str, Any]]) -> Facts:
    facts = Facts()
    for event in sorted(events, key=lambda row: row["id"]):
        payload = event["payload"]
        if event["kind"] == "decision.asked":
            facts.asks[event["id"]] = {
                "id": event["id"],
                "recorded_at": event["recorded_at"],
                "question": payload["question"],
                "default": payload.get("default"),
                "recommendation": payload.get("recommendation"),
                "question_id": payload.get("question_id"),
                "key": event.get("idempotency_key") or "",
            }
        elif event["kind"] == "decision.elected":
            facts.elections.append(
                {
                    "id": event["id"],
                    "chosen": payload["chosen"],
                    "scope": payload["scope"],
                    "question": payload["question"],
                    "asked_event_id": payload.get("asked_event_id"),
                    "question_id": payload.get("question_id"),
                }
            )
        elif event["kind"].startswith("loop."):
            facts.loops.append(event)
    return facts


def load(item: str, db: str | None) -> tuple[dict[str, Any], Facts]:
    card = read_card(item, db)
    return card, facts_from_events(read_events(item, db, int(card["revision"]["id"])))


def loop_events(facts: Facts, *, kind: str | None = None, operation: str | None = None) -> list[dict[str, Any]]:
    return [
        event
        for event in facts.loops
        if (kind is None or event["kind"] == kind)
        and (operation is None or event["payload"].get("operation") == operation)
    ]


def managed_event(facts: Facts) -> dict[str, Any] | None:
    return next((event for event in facts.loops if event["kind"] == "loop.managed"), None)


def closed_event(facts: Facts) -> dict[str, Any] | None:
    rows = loop_events(facts, kind="loop.closed")
    return rows[-1] if rows else None


def phase_event(facts: Facts) -> tuple[str | None, dict[str, Any] | None]:
    latest: tuple[str | None, dict[str, Any] | None] = (None, None)
    for event in facts.loops:
        if event["kind"] not in ("loop.intent", "loop.done"):
            continue
        operation = event["payload"].get("operation")
        if operation not in ("build", "review", "merge"):
            continue
        if event["kind"] == "loop.intent":
            phase = {"build": "building", "review": "reviewing", "merge": "merging"}[operation]
        elif operation == "review":
            phase = event["payload"].get("verdict")
        else:
            phase = {"build": "built", "merge": "merged"}[operation]
        latest = phase, event
    return latest


def phase_of(facts: Facts) -> str | None:
    return phase_event(facts)[0]


def latest_operation(facts: Facts, operation: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    relevant = loop_events(facts, operation=operation)
    if not relevant:
        return None, None
    operation_id = relevant[-1]["payload"]["operation_id"]
    same = [event for event in relevant if event["payload"]["operation_id"] == operation_id]
    intent = next((event for event in same if event["kind"] == "loop.intent"), None)
    done = next((event for event in same if event["kind"] == "loop.done"), None)
    return intent, done


def build_targets(facts: Facts) -> list[str]:
    targets: list[str] = []
    for event in loop_events(facts, kind="loop.done", operation="build"):
        target = event["payload"].get("target")
        if target and target not in targets:
            targets.append(str(target))
    return targets


def pr_target(facts: Facts) -> str | None:
    targets = build_targets(facts)
    return targets[-1] if targets else None


def settles(election: dict[str, Any], ask: dict[str, Any]) -> bool:
    if election["id"] <= ask["id"]:
        return False
    if election["asked_event_id"] == ask["id"]:
        return True
    if election["question_id"] is not None and election["question_id"] == ask["question_id"]:
        return True
    return (
        election["asked_event_id"] is None
        and election["question_id"] is None
        and election["question"] == ask["question"]
    )


def is_open(facts: Facts, ask_id: int) -> bool:
    return not any(settles(election, facts.asks[ask_id]) for election in facts.elections)


def answer_to(facts: Facts, asked_id: int) -> str | None:
    ask = facts.asks.get(asked_id)
    if ask is None:
        return None
    return next((election["chosen"] for election in facts.elections if settles(election, ask)), None)


def loop_ask_ids(facts: Facts) -> set[int]:
    return {
        int(event["payload"]["asked_event_id"])
        for event in loop_events(facts, kind="loop.intent", operation="decision")
        if event["payload"].get("asked_event_id") is not None
    }


def decision_defaults(facts: Facts) -> dict[int, str]:
    return {
        int(event["payload"]["asked_event_id"]): str(event["payload"]["outcome"])
        for event in loop_events(facts, kind="loop.done", operation="decision")
        if event["payload"].get("asked_event_id") is not None
        and event["payload"].get("outcome") is not None
    }


def is_merge_ask(ask: dict[str, Any]) -> bool:
    return ask["key"].startswith(MERGE_ASK_KEY)


def has_merge_authority(card: dict[str, Any], facts: Facts, scopes: tuple[str, ...] = ()) -> bool:
    own = f"merge:{card['item_id']}"
    accepted = {"merge", own, *(scope for scope in scopes if scope == own or not scope.startswith("merge:"))}
    in_scope = [election for election in facts.elections if election["scope"] in accepted]
    if not in_scope or in_scope[-1]["chosen"].strip().lower() != MERGE_CHOSEN:
        return False
    latest = in_scope[-1]
    defaults = decision_defaults(facts)
    merge_defaults = [
        (done["id"], ask_id)
        for done in loop_events(facts, kind="loop.done", operation="decision")
        if (ask_id := done["payload"].get("asked_event_id")) in defaults
        and ask_id in facts.asks
        and is_merge_ask(facts.asks[ask_id])
    ]
    if merge_defaults:
        default_id, ask_id = max(merge_defaults)
        if latest["id"] < default_id and not settles(latest, facts.asks[ask_id]):
            return False
    return True


def pending_asks(facts: Facts) -> list[dict[str, Any]]:
    defaults = decision_defaults(facts)
    owned = loop_ask_ids(facts)
    return [
        ask
        for ask_id, ask in sorted(facts.asks.items())
        if ask_id in owned and ask_id not in defaults and is_open(facts, ask_id)
    ]


def latest_review(facts: Facts) -> dict[str, Any] | None:
    rows = loop_events(facts, kind="loop.done", operation="review")
    return rows[-1] if rows else None


def review_passed_head(facts: Facts, current_head: Any) -> str | None:
    review = latest_review(facts)
    if review is None or review["payload"].get("verdict") != "pass":
        return None
    head = review["payload"].get("head")
    return str(head) if head and str(head) == str(current_head or "") else None


def _base_next_step(card: dict[str, Any], facts: Facts, scopes: tuple[str, ...] = ()) -> tuple[str, str]:
    if closed_event(facts):
        return "done", "item is closed by the loop"
    if managed_event(facts) is None:
        return "claim", "item is not managed by the loop"
    pending = pending_asks(facts)
    if pending:
        return "decide", f"decision {pending[0]['id']} is open"
    phase, event = phase_event(facts)
    if phase in (None, "changes"):
        return "build", "no DRAFT PR yet" if phase is None else "review asked for changes"
    if phase == "building":
        return "build", "build intent is unfinished; reconcile it without repeating the builder"
    if phase == "built":
        return "review", "DRAFT PR awaits fresh-context review"
    if phase == "reviewing":
        return "review", "review intent is unfinished; reconcile it without repeating the review"
    if phase in ("pass", "merging"):
        if has_merge_authority(card, facts, scopes):
            return "merge", "review passed under an elected merge authority"
        return "hold", "merge is held; no elected merge authority on this item"
    if phase == "merged":
        if not has_merge_authority(card, facts, scopes):
            return "hold", "merged operation has no current elected merge authority"
        return "close", "merge completed; close through the loop writer"
    return "refused", f"unknown loop phase {phase!r} at event {event['id'] if event else '-'}"


def wait_seconds() -> float:
    raw = os.environ.get("WORK_DECISION_TIMEOUT", "")
    try:
        value = float(raw) if raw else float(MAX_WAIT_SECONDS)
    except ValueError:
        value = float(MAX_WAIT_SECONDS)
    if not math.isfinite(value):
        value = 0.0 if math.isnan(value) else float(MAX_WAIT_SECONDS)
    return max(0.0, min(value, float(MAX_WAIT_SECONDS)))


def poll_seconds() -> float:
    raw = os.environ.get("WORK_DECISION_POLL", "")
    try:
        value = float(raw) if raw else DEFAULT_POLL_SECONDS
    except ValueError:
        return DEFAULT_POLL_SECONDS
    return max(0.01, value) if math.isfinite(value) else 0.01


def deadline_of(ask: dict[str, Any]) -> float:
    asked = datetime.fromisoformat(ask["recorded_at"].replace("Z", "+00:00"))
    return asked.timestamp() + wait_seconds()


def operation_key(item: str, operation: str, operation_id: str) -> str:
    return f"loop:{item}:{operation}:{operation_id}"


def operation_id_for(facts: Facts, operation: str) -> str:
    phase, event = phase_event(facts)
    if operation == "build":
        anchor = event["id"] if phase == "changes" and event else managed_event(facts)["id"]
    elif operation == "review":
        if phase != "built" or event is None:
            raise phase_error("reviewed", phase, ("built", "reviewing"))
        anchor = event["id"]
    elif operation == "merge":
        review = latest_review(facts)
        if review is None or review["payload"].get("verdict") != "pass":
            raise phase_error("merging", phase, ("pass", "merging"))
        anchor = review["id"]
    else:
        raise AssertionError(operation)
    return f"{operation}-{anchor}"


def start_step(
    item: str,
    operation: str,
    db: str | None,
    card: dict[str, Any],
    facts: Facts,
    *,
    holder: str,
    hand_off: bool,
) -> tuple[dict[str, Any], dict[str, Any] | None, bool]:
    """Write the step's intent past the loop's claim check (``check_holder``).

    ``hand_off`` (session mode) leaves the holder's claim unstamped in the
    same transaction: the session step outlives this process and its
    heartbeat.
    """
    operation_id = operation_id_for(facts, operation)
    existing_intent, existing_done = latest_operation(facts, operation)
    if existing_intent and existing_intent["payload"]["operation_id"] == operation_id:
        return existing_intent, existing_done, False
    target = pr_target(facts)
    head = None
    if operation in ("build", "review", "merge"):
        state = pr_state(item, card, facts)
        target = str(state.get("pr") or target or "-")
        head = str(state.get("head") or "-")
    claim = _loop_write(
        db,
        "claim-start",
        item,
        operation,
        operation_id,
        target=target,
        head=head,
        holder=holder,
        hand_off=hand_off,
    )
    intent = claim.event
    return {"id": intent.id, "kind": intent.kind, "payload": intent.payload}, None, claim.created


def finish_step(
    item: str,
    operation: str,
    intent: dict[str, Any],
    db: str | None,
    *,
    holder: str | None,
    **payload: Any,
):
    """Record an operation's result.

    With ``holder`` (every build, review and merge result), the write's own
    transaction checks the claim (``check_holder``): when another holder
    has it, the item is closed, or the holder's own lease ran out,
    ``ClaimLost`` is raised and nothing is written. Decision and ping
    results pass ``None``: an explicit ``work ask`` runs on an item nobody
    has claimed.
    """
    return _loop_write(
        db,
        "finish",
        item,
        operation,
        intent["payload"]["operation_id"],
        holder=holder,
        **payload,
    )


def ping_why(item: str, asked_id: int) -> str:
    return f"item {item}; elect with asked_event_id={asked_id}"


def ping(item: str, ask: dict[str, Any], db: str | None) -> int:
    """Resolve WORK_PING_CMD, then OWNER_NOTIFY_CMD; empty means unset."""
    cmd = os.environ.get("WORK_PING_CMD") or os.environ.get("OWNER_NOTIFY_CMD")
    if not cmd:
        print("work: no owner notifier configured; ping skipped", file=sys.stderr)
        return 0
    operation_id = f"ping-{ask['id']}"
    claim = _loop_write(
        db,
        "claim-start",
        item,
        "ping",
        operation_id,
        asked_event_id=ask["id"],
        target="discord",
    )
    if not claim.created:
        return 0
    intent = claim.event
    try:
        proc = subprocess.run(
            [
                cmd,
                "--why",
                ping_why(item, ask["id"]),
                "--default",
                ask["default"],
                "--source",
                "work",
                "--",
                ask["question"],
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"work: ping failed: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    if proc.returncode != 0:
        print(f"work: ping exited {proc.returncode}: {proc.stderr.strip()}", file=sys.stderr)
        return proc.returncode
    finish_step(
        item, "ping", {"payload": intent.payload}, db, holder=None, asked_event_id=ask["id"], target="discord"
    )
    return 0


def ping_unpinged(item: str, facts: Facts, asks: list[dict[str, Any]], db: str | None) -> None:
    started = {
        int(event["payload"]["asked_event_id"])
        for event in loop_events(facts, kind="loop.intent", operation="ping")
        if event["payload"].get("asked_event_id") is not None
    }
    for ask in asks:
        if ask["id"] not in started and ask["default"]:
            ping(item, ask, db)


def stable_ask_id(item: str, key_prefix: str, question: str, options: list[dict[str, str]]) -> str:
    body = json.dumps([item, key_prefix, question, options], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()[:20]


def ask(
    item: str,
    question: str,
    recommendation: str,
    default: str,
    options: list[dict[str, str]],
    db: str | None,
    sleep: Callable[[float], None] = time.sleep,
    key_prefix: str = ASK_KEY,
    operation_id: str | None = None,
) -> dict[str, Any]:
    if not options:
        labels = [recommendation] + ([default] if default != recommendation else [])
        options = [{"label": label} for label in labels]
    operation_id = operation_id or f"decision-{stable_ask_id(item, key_prefix, question, options)}"
    payload = {"question": question, "options": options, "recommendation": recommendation, "default": default}
    data = ledger(
        [
            "append",
            "--kind",
            "decision.asked",
            "--item",
            item,
            "--idempotency-key",
            f"{key_prefix}{item}:{operation_id}",
            "--payload",
            json.dumps(payload),
        ],
        db,
    )
    asked_id = int(data["event"]["id"])
    _loop_write(db, "start", item, "decision", operation_id, asked_event_id=asked_id)
    card, facts = load(item, db)
    ping_unpinged(item, facts, [facts.asks[asked_id]], db)
    return await_decisions(item, [asked_id], db, sleep)[0]


def await_decisions(
    item: str,
    ask_ids: list[int],
    db: str | None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    results: dict[int, dict[str, Any]] = {}
    waiting = list(ask_ids)
    while True:
        _card, facts = load(item, db)
        defaults = decision_defaults(facts)
        still: list[int] = []
        for ask_id in waiting:
            if not is_open(facts, ask_id):
                results[ask_id] = {"asked_event_id": ask_id, "resolved": "elected", "chosen": answer_to(facts, ask_id)}
            elif ask_id in defaults:
                results[ask_id] = {"asked_event_id": ask_id, "resolved": "default", "chosen": defaults[ask_id]}
            elif time.time() >= deadline_of(facts.asks[ask_id]):
                operation = next(
                    event
                    for event in loop_events(facts, kind="loop.intent", operation="decision")
                    if event["payload"].get("asked_event_id") == ask_id
                )
                default = facts.asks[ask_id]["default"]
                finish_step(item, "decision", operation, db, holder=None, asked_event_id=ask_id, outcome=default)
                results[ask_id] = {"asked_event_id": ask_id, "resolved": "default", "chosen": default}
            else:
                still.append(ask_id)
        if not still:
            return [results[ask_id] for ask_id in ask_ids]
        waiting = still
        remaining = min(deadline_of(facts.asks[ask_id]) for ask_id in still) - time.time()
        sleep(max(0.0, min(poll_seconds(), remaining)))


def check_card_md(path: str | None) -> None:
    if not path:
        return
    given = Path(path).expanduser()
    if not given.name.endswith(CARD_MD_SUFFIX):
        raise WorkError(f"--card-md must name a *{CARD_MD_SUFFIX} file: {path}")
    if os.path.lexists(given):
        real = given.resolve()
        if not real.name.endswith(CARD_MD_SUFFIX) or not real.is_file():
            raise WorkError(f"--card-md refuses to overwrite {real}: not a *{CARD_MD_SUFFIX} file")


def refresh_card(item: str, db: str | None, card_md: str | None) -> dict[str, Any]:
    args = ["card", item]
    if card_md:
        check_card_md(card_md)
        args += ["--md", card_md]
    return ledger(args, db)


def call_json(cmd: list[str], label: str, card: dict[str, Any]) -> dict[str, Any]:
    try:
        proc = subprocess.run(cmd, input=json.dumps(card), capture_output=True, text=True, check=False)
    except OSError as exc:
        raise WorkError(f"{label} failed: {exc}") from exc
    if proc.returncode != 0:
        raise WorkError(f"{label} exited {proc.returncode}: {proc.stderr.strip()}")
    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise WorkError(f"{label} printed no JSON: {exc}") from exc
    if type(result) is not dict:
        raise WorkError(f"{label} printed a non-object")
    return result


def call_runner(action: str, item: str, card: dict[str, Any]) -> dict[str, Any]:
    runner = os.environ.get("WORK_RUNNER")
    if not runner:
        raise WorkError("no runner")
    return call_json([runner, action, item], f"runner {action}", card)


GH_FIELDS = "url,state,mergedAt,mergeCommit,headRefOid"


def gh_pr_state(target: str | None) -> dict[str, Any]:
    if target is None:
        return {"pr": None, "merged": False, "head": None}
    cmd = ["gh", "pr", "view", target, "--json", GH_FIELDS]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkError(f"gh pr view failed: {exc}") from exc
    if proc.returncode != 0:
        raise WorkError(f"gh pr view exited {proc.returncode}: {proc.stderr.strip()}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise WorkError(f"gh pr view printed no JSON: {exc}") from exc
    merge_commit = data.get("mergeCommit") or {}
    return {
        "pr": target or data.get("url") or None,
        "merged": data.get("state") == "MERGED" and bool(data.get("mergedAt")),
        "head": data.get("headRefOid") or None,
        "merge_commit": merge_commit.get("oid") if type(merge_commit) is dict else None,
    }


def pr_state(item: str, card: dict[str, Any], facts: Facts) -> dict[str, Any]:
    cmd = os.environ.get("WORK_PR_STATE")
    if cmd:
        return call_json([cmd, item], "pr state", card)
    if os.environ.get("WORK_RUNNER"):
        return call_runner("pr", item, card)
    return gh_pr_state(pr_target(facts))


RECORD_PHASES: dict[str, tuple[str | None, ...]] = {
    "built": ("building",),
    "reviewed": ("reviewing",),
    "merging": ("pass", "merging"),
    "merged": ("merging",),
    "close": ("merged",),
}


def record(
    item: str,
    action: str,
    db: str | None,
    *,
    pr: str | None = None,
    verdict: str | None = None,
    head: str | None = None,
    outcome: str | None = None,
    scopes: tuple[str, ...] = (),
    card_md: str | None = None,
) -> dict[str, Any]:
    check_card_md(card_md)
    check_scopes(item, scopes, db)
    card, facts = load(item, db)
    phase = phase_of(facts)
    # DESIGN: every record verb names its caller as the holder, and the
    # write's own transaction checks the claim: while another holder has it,
    # the caller writes nothing.
    holder = loop_holder()
    if action == "claim":
        _take_item(item, db)
        return read_card(item, db)
    if action in RECORD_PHASES and phase not in RECORD_PHASES[action]:
        raise phase_error(action, phase, RECORD_PHASES[action])
    if action == "built":
        if not pr:
            raise WorkError("built needs --pr")
        intent, done = latest_operation(facts, "build")
        if intent is None:
            raise WorkError("built needs a loop build intent")
        if done is None:
            finish_step(item, "build", intent, db, holder=holder, target=pr)
    elif action == "reviewed":
        if verdict not in ("pass", "changes"):
            raise WorkError("reviewed needs --verdict pass|changes")
        if not head:
            raise WorkError("reviewed needs --head with the commit the reviewer saw")
        intent, done = latest_operation(facts, "review")
        if intent is None:
            raise WorkError("reviewed needs a loop review intent")
        expected_head = intent["payload"].get("head")
        if expected_head not in (None, "-") and head != expected_head:
            raise WorkError("reviewed --head differs from the head sent to the reviewer")
        if done is None:
            finish_step(
                item, "review", intent, db, holder=holder, target=pr_target(facts), head=head, verdict=verdict
            )
    elif action == "merging":
        if not has_merge_authority(card, facts, scopes):
            raise WorkError("merge refused: no elected merge authority on this item")
        state = pr_state(item, card, facts)
        if review_passed_head(facts, state.get("head")) is None:
            raise WorkError("merge refused: no loop review pass on the PR's current head")
        start_step(item, "merge", db, card, facts, holder=holder, hand_off=True)
    elif action == "merged":
        if not has_merge_authority(card, facts, scopes):
            raise WorkError("merge refused: no elected merge authority on this item")
        intent, done = latest_operation(facts, "merge")
        if intent is None:
            raise WorkError("merged needs a loop merge intent")
        state = pr_state(item, card, facts)
        if state.get("merged") is not True:
            raise WorkError("merged refused: the PR-state seam does not report the loop PR merged")
        if done is None:
            finish_step(
                item,
                "merge",
                intent,
                db,
                holder=holder,
                target=str(state.get("pr") or pr_target(facts) or pr or "-"),
                head=str(state.get("head") or intent["payload"].get("head") or "-"),
                outcome=outcome,
            )
    elif action == "close":
        if not has_merge_authority(card, facts, scopes):
            raise WorkError("close refused: no elected merge authority on this item")
        _intent, merged = latest_operation(facts, "merge")
        if merged is None:
            raise WorkError("close refused: no loop merge completion")
        if pr_state(item, card, facts).get("merged") is not True:
            raise WorkError("close refused: the PR-state seam does not report the loop PR merged")
        _loop_write(
            db,
            "close",
            item,
            merged["id"],
            holder=holder,
            idempotency_key=f"loop:{item}:closed",
            outcome=outcome or merged["payload"].get("outcome") or "closed",
        )
        return refresh_card(item, db, card_md)
    else:
        raise WorkError(f"unknown action {action}")
    return read_card(item, db)


# DESIGN (LOOP-RECONCILE-MERGED1): `reconcile-merged` closes a managed item
# whose PRs merged outside the loop. Invariant: it closes only when every PR
# named and every recorded build target has merged, the item holds an elected
# merge decision, and no other holder's claim is live; every event it writes
# goes through a loop writer with holder=None, carries the caller as actor and
# source `reconcile-merged`, and none writes item.state, a claim or a link.
# Every read and check comes before the first write; a refusal writes nothing.
# The claim holder and the item's revision (its newest event id) read for the
# live-claim check are read again right after the last `gh` read; if either
# moved (a takeover while GitHub was asked), it refuses `reconcile_claim_changed`
# before any write, and an unreadable re-read refuses too. The check inside the
# write transaction is LOOP-RECONCILE-TXN-CLAIM1 (a ledger change, not here).
# The writes are not atomic: each is keyed deterministically, and a rerun
# re-reads the events, skips what is written and finishes the rest.
RECONCILE_SOURCE = "reconcile-merged"
# Mirrors scripts/ledger-drift.py LEASELESS_FLAG_SECONDS (owner election
# 2026-11-18): a claim with no lease stamp counts as live while it is this old
# or younger. A skill cannot import from scripts/; a test pins the two equal.
LEASELESS_FLAG_SECONDS = 7 * 24 * 60 * 60
# The only accepted --pr form: a full GitHub pull request URL, nothing after
# the number (no trailing slash, fragment, query or sub-page).
PR_URL = re.compile(r"https://github\.com/[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}/pull/[1-9][0-9]{0,9}")
MERGE_SHA = re.compile(r"[0-9a-f]{40}")


def reconcile_refused(reason: str) -> WorkError:
    return WorkError(reason, EXIT_REFUSED)


def latest_claim(item: str, db: str | None) -> dict[str, Any] | None:
    """The item's latest claim-bearing ``item.state``: holder, lease end and when it was written.

    Mirrors ``ledger.loop._latest_claim`` (the claim ``check_holder`` reads):
    the holder is the event's ``owner``, else its ``claim``; a stamped
    claim's lease end is the latest of its own stamp and any later
    ``item.progress`` stamp; an unstamped claim has none.
    """
    return claim_snapshot(item, db)[0]


def claim_snapshot(
    item: str, db: str | None, upto: int | None = None
) -> tuple[dict[str, Any] | None, int]:
    """``latest_claim`` and the item's revision (its newest event id, 0 with none), from one read.

    With ``upto``, only the item's events with an id at or below it count (the
    cut ``load`` makes at the card's revision).
    """
    store = open_read(db)
    try:
        rows = store.events(item_id=item)
    finally:
        store.close()
    if upto is not None:
        rows = [event for event in rows if event.id <= upto]
    return _claim_of(rows), (rows[-1].id if rows else 0)


def _claim_of(rows: list[Any]) -> dict[str, Any] | None:
    claim = None
    holder = None
    for event in rows:
        if event.kind != "item.state":
            continue
        named = event.payload.get("owner") or event.payload.get("claim")
        if named:
            claim, holder = event, str(named)
    if claim is None:
        return None
    expires = claim.payload.get("expires_at")
    if expires is not None:
        renewals = [
            event.payload["expires_at"]
            for event in rows
            if event.kind == "item.progress" and event.id > claim.id and event.payload.get("expires_at") is not None
        ]
        expires = max([expires, *renewals])
    return {"holder": holder, "expires_at": expires, "claimed_at": claim.recorded_at}


def _stamp_time(value: Any) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def claim_is_live(claim: dict[str, Any], moment: datetime) -> bool:
    """Leased and unexpired, or lease-less and no older than LEASELESS_FLAG_SECONDS.

    An unreadable stamp is live: doubt refuses.
    """
    if claim["expires_at"] is not None:
        ends = _stamp_time(claim["expires_at"])
        return ends is None or ends > moment
    began = _stamp_time(claim["claimed_at"])
    return began is None or (moment - began).total_seconds() <= LEASELESS_FLAG_SECONDS


def recorded_build_targets(facts: Facts) -> list[str]:
    """Every PR a build intent or done recorded; ``-`` (no PR yet) is not a target."""
    targets: list[str] = []
    for event in loop_events(facts, operation="build"):
        target = event["payload"].get("target")
        if event["kind"] in ("loop.intent", "loop.done") and target not in (None, "-") and str(target) not in targets:
            targets.append(str(target))
    return targets


def open_intents(facts: Facts) -> list[dict[str, Any]]:
    """Intents with no ``loop.done`` for the same operation and operation id, in event order."""
    finished = {
        (event["payload"]["operation"], event["payload"]["operation_id"])
        for event in loop_events(facts, kind="loop.done")
    }
    return [
        event
        for event in loop_events(facts, kind="loop.intent")
        if (event["payload"]["operation"], event["payload"]["operation_id"]) not in finished
    ]


def _item_event_count(item: str, db: str | None) -> int:
    store = open_read(db)
    try:
        return len(store.events(item_id=item))
    finally:
        store.close()


def reconcile_merged(
    item: str,
    prs: list[str],
    reason: str,
    db: str | None,
    *,
    pr_state_of: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Close a managed item whose PRs merged outside the loop (see the DESIGN note above).

    ``pr_state_of`` reads one PR's state by URL (``gh_pr_state`` unless given).
    Checks, in order, each refusing by name with nothing written:
    ``reconcile_no_actor``, ``reconcile_bad_reason``, ``reconcile_not_managed``,
    ``reconcile_no_merge_election``, ``reconcile_claim_live <holder>``,
    ``reconcile_pr_bad_url <arg>``, ``reconcile_pr_not_merged <url>``,
    ``reconcile_pr_missing_target <target>``; after the last ``gh`` read,
    ``reconcile_claim_changed`` when the claim holder or the revision moved
    (or cannot be re-read). A closed item is a no-op:
    ``reconcile_already_closed``, nothing written, exit 0.
    """
    state_of = pr_state_of or gh_pr_state
    caller = loop_actor()
    if caller is None:
        raise reconcile_refused("reconcile_no_actor")
    if type(reason) is not str or not reason.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in reason):
        raise reconcile_refused("reconcile_bad_reason")
    reason = reason.strip()
    card, facts = load(item, db)
    if managed_event(facts) is None:
        raise reconcile_refused("reconcile_not_managed")
    if closed_event(facts) is not None or card.get("status") == "closed":
        return {"item": item, "result": "reconcile_already_closed", "written": 0, "step": "done"}
    if not has_merge_authority(card, facts):
        raise reconcile_refused("reconcile_no_merge_election")
    claim, revision = claim_snapshot(item, db, upto=int(card["revision"]["id"]))
    if claim is not None and claim["holder"] != caller and claim_is_live(claim, lease.now()):
        raise reconcile_refused(f"reconcile_claim_live {claim['holder']}")
    if not prs:
        raise reconcile_refused("reconcile_pr_bad_url (no --pr)")
    urls: list[str] = []
    for url in prs:
        if type(url) is not str or not PR_URL.fullmatch(url):
            raise reconcile_refused(f"reconcile_pr_bad_url {url}")
        if url not in urls:
            urls.append(url)
    merges: list[tuple[str, str]] = []
    for url in urls:
        try:
            state = state_of(url)
        except WorkError as exc:
            raise reconcile_refused(f"reconcile_pr_not_merged {url} (state unreadable: {exc})") from exc
        sha = state.get("merge_commit") if type(state) is dict else None
        if type(state) is not dict or state.get("merged") is not True:
            raise reconcile_refused(f"reconcile_pr_not_merged {url}")
        if type(sha) is not str or not MERGE_SHA.fullmatch(sha):
            raise reconcile_refused(f"reconcile_pr_not_merged {url} (no merge commit)")
        merges.append((url, sha))
    try:
        claim_now, revision_now = claim_snapshot(item, db)
    except Exception as exc:  # noqa: BLE001 - an unreadable re-read refuses
        raise reconcile_refused(f"reconcile_claim_changed (re-read unreadable: {exc})") from exc
    holder_was = claim["holder"] if claim is not None else None
    holder_now = claim_now["holder"] if claim_now is not None else None
    # The holder half is a redundant second check: a holder change always moves the revision.
    if holder_now != holder_was or revision_now != revision:
        raise reconcile_refused(
            f"reconcile_claim_changed (holder {holder_was} -> {holder_now}, revision {revision} -> {revision_now})"
        )
    for target in recorded_build_targets(facts):
        if target not in urls:
            raise reconcile_refused(f"reconcile_pr_missing_target {target}")

    before = _item_event_count(item, db)
    cited = ", ".join(f"{url}@{sha[:12]}" for url, sha in merges)
    merged_outcome = f"merged outside the loop: {cited}"
    first_url, first_sha = merges[0]
    pending = open_intents(facts)
    for intent in pending:
        operation = intent["payload"]["operation"]
        if operation == "merge":
            continue
        _loop_write(
            db,
            "finish",
            item,
            operation,
            intent["payload"]["operation_id"],
            holder=None,
            outcome=f"abandoned: merged outside the loop ({cited}); {reason}",
            source=RECONCILE_SOURCE,
        )
    open_merges = [intent for intent in pending if intent["payload"]["operation"] == "merge"]
    merge_dones = loop_events(facts, kind="loop.done", operation="merge")
    merge_done_id: int | None = None
    if open_merges:
        for intent in open_merges:
            done = _loop_write(
                db,
                "finish",
                item,
                "merge",
                intent["payload"]["operation_id"],
                holder=None,
                target=first_url,
                head=first_sha,
                outcome=merged_outcome,
                source=RECONCILE_SOURCE,
            )
            merge_done_id = done.id
    elif merge_dones:
        merge_done_id = int(merge_dones[-1]["id"])
    else:
        operation_id = f"reconcile:{first_sha}"
        _loop_write(
            db,
            "claim-start",
            item,
            "merge",
            operation_id,
            target=first_url,
            head=first_sha,
            source=RECONCILE_SOURCE,
        )
        done = _loop_write(
            db,
            "finish",
            item,
            "merge",
            operation_id,
            holder=None,
            target=first_url,
            head=first_sha,
            outcome=merged_outcome,
            source=RECONCILE_SOURCE,
        )
        merge_done_id = done.id
    closed = _loop_write(
        db,
        "close",
        item,
        merge_done_id,
        holder=None,
        idempotency_key=f"loop:{item}:closed",
        outcome=f"{merged_outcome}; {reason}",
        source=RECONCILE_SOURCE,
    )
    card, facts = load(item, db)
    step, why = next_step(card, facts)
    return {
        "item": item,
        "result": "reconciled",
        "written": _item_event_count(item, db) - before,
        "merge_done_event_id": merge_done_id,
        "closed_event_id": closed.id,
        "step": step,
        "reason": why,
    }


def run(
    item: str,
    db: str | None,
    *,
    scopes: tuple[str, ...] = (),
    card_md: str | None = None,
    max_steps: int | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    check_card_md(card_md)
    check_scopes(item, scopes, db)
    taken: list[str] = []
    holder = loop_holder()
    restamped = not os.environ.get("WORK_RUNNER")
    while True:
        card, facts = load(item, db)
        if not restamped and managed_event(facts) is not None:
            # DESIGN: the loop resumes in runner mode, so a claim a session
            # step left unstamped (or the holder's own lapsed lease) gets a
            # fresh lease; the heartbeat renews it from here. An item the
            # loop has not taken yet has no loop claim to stamp.
            _loop_write(db, "restamp", item, holder, idempotency_key=f"loop:{item}:restamp:{uuid.uuid4().hex}")
            restamped = True
        step, reason = next_step(card, facts, scopes)

        def stop(at: str, why: str) -> dict[str, Any]:
            latest = read_card(item, db)
            return {"item": item, "steps": taken, "stopped_at": at, "reason": why, "card": latest}

        def finish_held(operation: str, intent: dict[str, Any], **payload: Any) -> dict[str, Any] | None:
            """Record a step's result; a claim lost meanwhile writes nothing and stops refused."""
            try:
                finish_step(item, operation, intent, db, **payload)
            except ClaimLost as exc:
                return stop("refused", f"claim lost; the {operation} result is not recorded: {exc}")
            return None

        if step in TERMINAL_STEPS:
            return stop(step, reason)
        if max_steps is not None and len(taken) >= max_steps:
            return stop(step, "max steps")
        if step == "claim":
            record(item, "claim", db)
            taken.append("claim")
            continue
        runner_mode = bool(os.environ.get("WORK_RUNNER"))
        if step == "build":
            intent, done = latest_operation(facts, "build")
            if phase_of(facts) == "building" and intent and done is None:
                state = pr_state(item, card, facts)
                current_target = state.get("pr")
                current_head = state.get("head")
                prior_target = intent["payload"].get("target")
                prior_head = intent["payload"].get("head")
                changed = bool(current_target) and (
                    prior_target in (None, "-")
                    or str(current_target) != str(prior_target)
                    or (current_head is not None and str(current_head) != str(prior_head or "-"))
                )
                if not changed:
                    return stop(
                        "hold",
                        "unfinished build intent has no recorded PR or new head to reconcile; builder will not repeat",
                    )
                refused = finish_held(
                    "build",
                    intent,
                    holder=holder,
                    target=str(current_target),
                    head=str(current_head or "-"),
                )
                if refused is not None:
                    return refused
                taken.append("build:reconciled")
                continue
            with ClaimHeartbeat(item, db, "build") as beat:
                intent, _done, claimed = start_step(
                    item, "build", db, card, facts, holder=holder, hand_off=not runner_mode
                )
                if not claimed:
                    return stop("hold", "another run owns the build intent; builder will not repeat")
                if not runner_mode:
                    return stop("build", reason)
                key = operation_key(item, "build", intent["payload"]["operation_id"])
                result = call_runner("build", item, dict(card, operation_key=key))
            if beat.lost:
                return stop("refused", f"claim lost during build; the intent remains for its holder: {beat.lost}")
            target = result.get("pr")
            if not target:
                raise WorkError("runner build returned no PR")
            finished_head = result.get("head")
            if not finished_head:
                state = pr_state(item, card, facts)
                finished_head = state.get("head")
            refused = finish_held("build", intent, holder=holder, target=str(target), head=str(finished_head or "-"))
            if refused is not None:
                return refused
            taken.append("build")
            continue
        if step == "review":
            intent, done = latest_operation(facts, "review")
            if phase_of(facts) == "reviewing" and intent and done is None:
                if not runner_mode:
                    return stop("hold", "unfinished review intent has no recorded verdict; reviewer will not repeat")
                result = call_runner("review-state", item, card)
                expected_head = intent["payload"].get("head")
                if (
                    result.get("verdict") not in ("pass", "changes")
                    or not result.get("head")
                    or (expected_head not in (None, "-") and str(result["head"]) != str(expected_head))
                ):
                    return stop("hold", "unfinished review intent has no matching durable verdict; reviewer will not repeat")
                refused = finish_held(
                    "review",
                    intent,
                    holder=holder,
                    target=pr_target(facts),
                    head=str(result["head"]),
                    verdict=str(result["verdict"]),
                )
                if refused is not None:
                    return refused
                taken.append("review:reconciled")
                continue
            with ClaimHeartbeat(item, db, "review") as beat:
                intent, _done, claimed = start_step(
                    item, "review", db, card, facts, holder=holder, hand_off=not runner_mode
                )
                if not claimed:
                    return stop("hold", "another run owns the review intent; reviewer will not repeat")
                reviewed_head = intent["payload"].get("head")
                if reviewed_head in (None, "-"):
                    return stop("hold", "review intent has no PR head; reviewer will not run")
                if not runner_mode:
                    return stop("review", reason)
                key = operation_key(item, "review", intent["payload"]["operation_id"])
                result = call_runner(
                    "review",
                    item,
                    dict(card, operation_key=key, review_head=str(reviewed_head)),
                )
            if beat.lost:
                return stop("refused", f"claim lost during review; the intent remains for its holder: {beat.lost}")
            verdict = result.get("verdict")
            if verdict not in ("pass", "changes"):
                raise WorkError("runner review returned no pass|changes verdict")
            refused = finish_held(
                "review",
                intent,
                holder=holder,
                target=pr_target(facts),
                head=str(reviewed_head),
                verdict=str(verdict),
            )
            if refused is not None:
                return refused
            taken.append("review")
            continue
        if step == "merge":
            intent, done = latest_operation(facts, "merge")
            if phase_of(facts) == "merging" and intent and done is None:
                state = pr_state(item, card, facts)
                if state.get("merged") is not True:
                    return stop("hold", "unfinished merge intent is not yet visible as merged; merge will not repeat")
                refused = finish_held(
                    "merge",
                    intent,
                    holder=holder,
                    target=str(state.get("pr") or pr_target(facts) or "-"),
                    head=str(state.get("head") or intent["payload"].get("head") or "-"),
                )
                if refused is not None:
                    return refused
                taken.append("merge:reconciled")
                continue
            state = pr_state(item, card, facts)
            head = review_passed_head(facts, state.get("head"))
            if head is None:
                return stop("hold", "no loop review pass on the PR's current head; review again")
            with ClaimHeartbeat(item, db, "merge") as beat:
                intent, _done, claimed = start_step(
                    item, "merge", db, card, facts, holder=holder, hand_off=not runner_mode
                )
                if not claimed:
                    return stop("hold", "another run owns the merge intent; merge will not repeat")
                if str(intent["payload"].get("head")) != head:
                    return stop("hold", "the PR head moved while merge was starting; merge will not run")
                if not runner_mode:
                    return stop("merge", reason)
                key = operation_key(item, "merge", intent["payload"]["operation_id"])
                result = call_runner("merge", item, dict(card, merge_head=head, operation_key=key))
            if beat.lost:
                return stop("refused", f"claim lost during merge; the intent remains for its holder: {beat.lost}")
            if result.get("merged") is not True:
                raise WorkError("runner did not merge (merged is not true); intent remains for reconciliation")
            refused = finish_held(
                "merge",
                intent,
                holder=holder,
                target=str(result.get("pr") or pr_target(facts) or "-"),
                head=head,
                outcome=str(result["outcome"]) if result.get("outcome") else None,
            )
            if refused is not None:
                return refused
            taken.append("merge")
            continue
        if step == "ask-merge":
            review = latest_review(facts)
            assert review is not None
            target = pr_target(facts) or "the PR"
            decision = ask(
                item,
                f"Merge {target} for {item}? Review passed; no elected merge authority.",
                MERGE_CHOSEN,
                HOLD,
                [
                    {"label": MERGE_CHOSEN, "description": "merge the reviewed PR"},
                    {"label": HOLD, "description": "leave the PR unmerged"},
                ],
                db,
                sleep,
                key_prefix=MERGE_ASK_KEY,
                operation_id=f"merge-decision-{review['id']}",
            )
            taken.append(f"ask-merge:{decision['resolved']}")
            continue
        if step == "decide":
            pending = pending_asks(facts)
            if any(not ask["default"] for ask in pending):
                return stop("decide", "open loop decision has no default")
            ping_unpinged(item, facts, pending, db)
            await_decisions(item, [ask["id"] for ask in pending], db, sleep)
            taken.append("decide")
            continue
        if step == "close":
            try:
                record(item, "close", db, scopes=scopes, card_md=card_md)
            except ClaimLost as exc:
                return stop("refused", f"claim lost; the item is not closed: {exc}")
            taken.append("close")
            continue


def _next_with_merge_ask(card: dict[str, Any], facts: Facts, scopes: tuple[str, ...]) -> tuple[str, str]:
    step, reason = _base_next_step(card, facts, scopes)
    if step == "hold" and phase_of(facts) == "pass" and not has_merge_authority(card, facts, scopes):
        defaults = decision_defaults(facts)
        asks = [ask for ask_id, ask in facts.asks.items() if ask_id in loop_ask_ids(facts) and is_merge_ask(ask)]
        if not asks:
            return "ask-merge", "review passed; no elected merge authority"
        latest = asks[-1]
        if latest["id"] not in defaults and is_open(facts, latest["id"]):
            return "decide", f"decision {latest['id']} is open"
    return step, reason


def print_spec_moved(card: dict[str, Any] | None) -> None:
    """Print the card's ``spec moved: vN → vM`` line to stderr, when it has one.

    stdout stays the one JSON envelope.
    """
    moved = (card or {}).get("spec_moved")
    if moved:
        print(moved, file=sys.stderr)


def next_step(card: dict[str, Any], facts: Facts, scopes: tuple[str, ...] = ()) -> tuple[str, str]:
    """Pure projection from loop-only events plus item-local elections."""
    return _next_with_merge_ask(card, facts, scopes)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="work_loop", description=__doc__.splitlines()[0])
    parser.add_argument("--db", help="ledger database (default: LEDGER_DB)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_next = sub.add_parser("next", help="print the card and next loop step")
    p_next.add_argument("item")
    p_next.add_argument("--merge-scope", action="append", default=[])
    p_run = sub.add_parser("run", help="advance until a session step or stop")
    p_run.add_argument("item")
    p_run.add_argument("--merge-scope", action="append", default=[])
    p_run.add_argument("--card-md")
    p_run.add_argument("--max-steps", type=int)
    p_record = sub.add_parser("record", help="record one completed session step")
    p_record.add_argument("item")
    p_record.add_argument("action", choices=("claim", "built", "reviewed", "merging", "merged", "close"))
    p_record.add_argument("--pr")
    p_record.add_argument("--verdict", choices=("pass", "changes"))
    p_record.add_argument("--head")
    p_record.add_argument("--outcome")
    p_record.add_argument("--merge-scope", action="append", default=[])
    p_record.add_argument("--card-md")
    p_reconcile = sub.add_parser(
        "reconcile-merged", help="close a managed item whose PRs merged outside the loop"
    )
    p_reconcile.add_argument("item")
    p_reconcile.add_argument("--pr", action="append", required=True, help="full PR URL; repeat for each PR")
    p_reconcile.add_argument("--reason", required=True)
    p_ask = sub.add_parser("ask", help="ask, ping, and apply the bounded default")
    p_ask.add_argument("item")
    p_ask.add_argument("--question", required=True)
    p_ask.add_argument("--recommendation", required=True)
    p_ask.add_argument("--default", required=True)
    p_ask.add_argument("--option", action="append", default=[])
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_OK if exc.code == 0 else EXIT_USAGE
    db = args.db or os.environ.get("LEDGER_DB") or None
    try:
        if args.cmd == "next":
            check_scopes(args.item, tuple(args.merge_scope), db)
            card, facts = load(args.item, db)
            step, reason = next_step(card, facts, tuple(args.merge_scope))
            out = {"item": args.item, "step": step, "reason": reason, "card": card}
            print_spec_moved(card)
        elif args.cmd == "run":
            out = run(
                args.item,
                db,
                scopes=tuple(args.merge_scope),
                card_md=args.card_md,
                max_steps=args.max_steps,
            )
            print_spec_moved(out.get("card"))
        elif args.cmd == "record":
            record(
                args.item,
                args.action,
                db,
                pr=args.pr,
                verdict=args.verdict,
                head=args.head,
                outcome=args.outcome,
                scopes=tuple(args.merge_scope),
                card_md=args.card_md,
            )
            card, facts = load(args.item, db)
            step, reason = next_step(card, facts, tuple(args.merge_scope))
            out = {"item": args.item, "recorded": args.action, "step": step, "reason": reason}
            print_spec_moved(card)
        elif args.cmd == "reconcile-merged":
            out = reconcile_merged(args.item, args.pr, args.reason, db)
        else:
            options = [{"label": label} for label in args.option]
            # An explicit ask is itself a managed-loop action.
            card, facts = load(args.item, db)
            if managed_event(facts) is None:
                _loop_write(db, "manage", args.item, idempotency_key=f"loop:{args.item}:managed")
            out = ask(args.item, args.question, args.recommendation, args.default, options, db)
    except WorkError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, sort_keys=True))
        return exc.code
    print(json.dumps({"ok": True, "data": out}, sort_keys=True))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
