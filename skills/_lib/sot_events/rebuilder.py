"""Crash-safe, non-authoritative SQLite index for validated shadow events.

The index has five small tables: ``metadata`` records the event-log identity,
segment-content digest, and build versions; ``events`` stores searchable
envelope fields and canonical payload JSON; ``event_segments`` stores exact
render bytes; ``supersedes`` stores correction edges; and
``current_effective`` caches the terminal event at the build time.  Index
schema version 1 extends ADR 0031's minimum metadata with ``event_count``, a
digest of every segment row in render order, and a ``complete`` marker.  The
marker and digest are inserted last in the build transaction.

Reader refusal codes are stable: ``index-missing``, ``index-partial``,
``index-schema-version``, ``index-stale``, and
``event-log-invalid:<validator-reason>``.  A mismatched event schema, index
schema, or generator version uses ``index-schema-version``.  Invalid,
incomplete, or content-altered SQLite data uses ``index-partial``.

For crash testing only, ``SOT_REBUILDER_PAUSE_FILE`` names a readiness marker.
After the temporary database is committed and fsynced, the rebuilder creates
that marker and pauses before ``os.replace``.  Killing the process then cannot
modify the published index.  Temporary files have the exact sibling name
``.<index-name>.tmp.<32 lowercase hex digits>`` and readers never inspect them.
"""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any, Sequence
from urllib.parse import quote
from uuid import uuid4

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sot_events.validator import (  # noqa: E402
    TIMESTAMP_RE,
    EventInvalid,
    validate_history,
)

EVENT_SCHEMA_VERSION = 1
INDEX_SCHEMA_VERSION = 1
GENERATOR_VERSION = "1"
PAUSE_FILE_ENV = "SOT_REBUILDER_PAUSE_FILE"


class IndexRefused(RuntimeError):
    """An index cannot be admitted under one stable refusal code."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class EventSet:
    events: tuple[dict[str, Any], ...]
    paths: tuple[str, ...]
    content_hashes: tuple[str, ...]
    manifest_sha256: str


@dataclass(frozen=True)
class RebuildResult:
    events: int
    index_bytes: int
    manifest_sha256: str


def _reject_duplicate(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise EventInvalid("unknown-key")
        value[key] = item
    return value


def _canonical_json(value: Any) -> bytes:
    # Event v1 admits only strings, integers, booleans, null, arrays, and
    # objects, for which this is the RFC 8785 representation.
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def load_event_set(event_root: Path, *, validate: bool = True) -> EventSet:
    """Load v1 events, optionally validate history, and compute the manifest."""
    files = sorted(
        event_root.rglob("*.json"),
        key=lambda path: os.fsencode(path.relative_to(event_root).as_posix()),
    )
    events: list[dict[str, Any]] = []
    paths: list[str] = []
    content_hashes: list[str] = []
    manifest_lines: list[bytes] = []
    for path in files:
        relative = path.relative_to(event_root).as_posix()
        data = path.read_bytes()
        try:
            event = json.loads(data, object_pairs_hook=_reject_duplicate)
        except EventInvalid:
            raise
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise EventInvalid("invalid-json") from exc
        if type(event) is not dict:
            raise EventInvalid("bad-type")
        recorded_at = event.get("recorded_at")
        if type(recorded_at) is not str:
            raise EventInvalid("bad-type")
        expected = (
            f"{recorded_at[:4]}/"
            f"{recorded_at[5:7]}/"
            f"{event.get('event_id', '')}.json"
        )
        if relative != expected:
            raise EventInvalid("invalid-path")
        canonical = _canonical_json(event)
        content_hash = hashlib.sha256(canonical).hexdigest()
        repo_path = f"ledger/events/v1/{relative}"
        events.append(event)
        paths.append(repo_path)
        content_hashes.append(content_hash)
        manifest_lines.append(
            repo_path.encode("utf-8")
            + b"\0"
            + content_hash.encode("ascii")
            + b"\n"
        )
    if validate:
        validate_history(events)
    return EventSet(
        tuple(events),
        tuple(paths),
        tuple(content_hashes),
        hashlib.sha256(b"".join(manifest_lines)).hexdigest(),
    )


def _timestamp_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _activation(event: dict[str, Any]) -> str:
    effective_at = event["effective_at"] or event["recorded_at"]
    return max(event["recorded_at"], effective_at)


def _effective(
    events: Sequence[dict[str, Any]], evaluated_at: str
) -> tuple[dict[str, dict[str, Any]], str | None]:
    active = {
        event["event_id"]: event
        for event in events
        if event["recorded_at"] <= evaluated_at
        and _activation(event) <= evaluated_at
    }
    superseded = {
        target
        for event in active.values()
        for target in event["supersedes"]
        if target in active
    }
    current: dict[str, dict[str, Any]] = {}
    for event_id, event in active.items():
        if event_id in superseded:
            continue
        if not event["payload"]["tombstone"]:
            current[event["subject"]["identity_key"]] = event
    future = sorted(
        {
            _activation(event)
            for event in events
            if _activation(event) > evaluated_at
        }
    )
    return current, future[0] if future else None


_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE metadata (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  event_manifest_sha256 TEXT NOT NULL,
  event_count INTEGER NOT NULL,
  segment_content_sha256 TEXT NOT NULL,
  event_schema_version INTEGER NOT NULL,
  index_schema_version INTEGER NOT NULL,
  generator_version TEXT NOT NULL,
  evaluated_at TEXT NOT NULL,
  next_activation_at TEXT,
  complete INTEGER NOT NULL CHECK (complete = 1)
);
CREATE TABLE events (
  event_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  schema_version INTEGER NOT NULL,
  recorded_at TEXT NOT NULL,
  effective_at TEXT,
  identity_key TEXT NOT NULL,
  document_key TEXT NOT NULL,
  render_owner_identity TEXT,
  path TEXT NOT NULL UNIQUE,
  content_sha256 TEXT NOT NULL,
  tombstone INTEGER NOT NULL,
  extracted_ok INTEGER NOT NULL,
  payload_json TEXT NOT NULL
);
CREATE TABLE event_segments (
  event_id TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  segment_key TEXT NOT NULL,
  position_num TEXT NOT NULL,
  position_den TEXT NOT NULL,
  role TEXT NOT NULL,
  utf8_base64 TEXT NOT NULL,
  PRIMARY KEY (event_id, ordinal)
);
CREATE TABLE supersedes (
  event_id TEXT NOT NULL,
  target_id TEXT NOT NULL,
  PRIMARY KEY (event_id, target_id)
);
CREATE TABLE current_effective (
  identity_key TEXT PRIMARY KEY,
  event_id TEXT NOT NULL,
  kind TEXT NOT NULL
);
"""


def _segment_rows(connection: sqlite3.Connection) -> list[tuple[Any, ...]]:
    rows = connection.execute(
        "SELECT event_id, ordinal, segment_key, position_num, position_den, "
        "role, utf8_base64 FROM event_segments"
    ).fetchall()
    rows.sort(
        key=lambda row: (
            Fraction(int(row[3]), int(row[4])),
            str(row[0]),
            int(row[1]),
        )
    )
    return rows


def _segment_content_sha256(connection: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for row in _segment_rows(connection):
        digest.update(_canonical_json(row))
        digest.update(b"\n")
    return digest.hexdigest()



def _create_database(path: Path, event_set: EventSet, evaluated_at: str) -> None:
    current, next_activation = _effective(event_set.events, evaluated_at)
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA synchronous=FULL")
        connection.executescript(_SCHEMA)
        for event, source_path, content_hash in zip(
            event_set.events, event_set.paths, event_set.content_hashes
        ):
            payload = event["payload"]
            connection.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event["event_id"],
                    event["kind"],
                    event["schema_version"],
                    event["recorded_at"],
                    event["effective_at"],
                    event["subject"]["identity_key"],
                    event["subject"]["document_key"],
                    payload["render_owner_identity"],
                    source_path,
                    content_hash,
                    int(payload["tombstone"]),
                    int(payload["extracted_ok"]),
                    _canonical_json(payload).decode("utf-8"),
                ),
            )
            for ordinal, segment in enumerate(payload["render_segments"]):
                position = Fraction(
                    *map(
                        int,
                        segment["position_key"]
                        .removeprefix("pos:")
                        .split("/"),
                    )
                )
                connection.execute(
                    "INSERT INTO event_segments VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        event["event_id"],
                        ordinal,
                        segment["segment_key"],
                        str(position.numerator),
                        str(position.denominator),
                        segment["role"],
                        segment["utf8_base64"],
                    ),
                )
            connection.executemany(
                "INSERT INTO supersedes VALUES (?, ?)",
                ((event["event_id"], target) for target in event["supersedes"]),
            )
        connection.executemany(
            "INSERT INTO current_effective VALUES (?, ?, ?)",
            (
                (identity, event["event_id"], event["kind"])
                for identity, event in sorted(current.items())
            ),
        )
        # The digest and completion marker are deliberately the final write in
        # the same transaction as every indexed row.
        connection.execute(
            "INSERT INTO metadata VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (
                event_set.manifest_sha256,
                len(event_set.events),
                _segment_content_sha256(connection),
                EVENT_SCHEMA_VERSION,
                INDEX_SCHEMA_VERSION,
                GENERATOR_VERSION,
                evaluated_at,
                next_activation,
            ),
        )
        connection.commit()
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise IndexRefused("index-partial")
        indexed = connection.execute("SELECT count(*) FROM events").fetchone()[0]
        if indexed != len(event_set.events):
            raise IndexRefused("index-partial")
    finally:
        connection.close()


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        # Some supported filesystems do not expose directory fsync.
        pass
    finally:
        os.close(descriptor)


def _pause_before_replace() -> None:
    marker = os.environ.get(PAUSE_FILE_ENV)
    if not marker:
        return
    Path(marker).touch()
    while True:
        time.sleep(60)


def rebuild_index(
    event_root: Path, index_path: Path, *, evaluated_at: str | None = None
) -> RebuildResult:
    """Build, verify, fsync, and atomically publish a disposable index."""
    evaluated_at = evaluated_at or _timestamp_now()
    if TIMESTAMP_RE.fullmatch(evaluated_at) is None:
        raise ValueError("evaluated_at must be an RFC 3339 millisecond timestamp")
    event_set = load_event_set(event_root)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = index_path.with_name(f".{index_path.name}.tmp.{uuid4().hex}")
    descriptor = os.open(temp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    published = False
    try:
        _create_database(temp_path, event_set, evaluated_at)
        current_manifest = load_event_set(
            event_root, validate=False
        ).manifest_sha256
        if current_manifest != event_set.manifest_sha256:
            raise IndexRefused("index-stale")
        wal = temp_path.with_name(temp_path.name + "-wal")
        shm = temp_path.with_name(temp_path.name + "-shm")
        if wal.exists() or shm.exists():
            raise IndexRefused("index-partial")
        descriptor = os.open(temp_path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        _pause_before_replace()
        os.replace(temp_path, index_path)
        published = True
        _fsync_directory(index_path.parent)
    finally:
        if not published:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass
    return RebuildResult(
        len(event_set.events), index_path.stat().st_size, event_set.manifest_sha256
    )


def _readonly_connection(index_path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(index_path.resolve()), safe='/')}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def open_fresh_index(event_root: Path, index_path: Path) -> sqlite3.Connection:
    """Open a complete matching index read-only or raise ``IndexRefused``."""
    if not index_path.is_file():
        raise IndexRefused("index-missing")
    try:
        first = load_event_set(event_root)
    except EventInvalid as exc:
        raise IndexRefused(f"event-log-invalid:{exc.reason}") from exc
    try:
        connection = _readonly_connection(index_path)
        integrity = connection.execute("PRAGMA integrity_check").fetchall()
        rows = connection.execute(
            "SELECT event_manifest_sha256, event_count, "
            "segment_content_sha256, event_schema_version, "
            "index_schema_version, generator_version, complete FROM metadata"
        ).fetchall()
    except sqlite3.Error as exc:
        try:
            connection.close()
        except UnboundLocalError:
            pass
        raise IndexRefused("index-partial") from exc
    if integrity != [("ok",)] or len(rows) != 1 or rows[0][6] != 1:
        connection.close()
        raise IndexRefused("index-partial")
    manifest, count, segment_digest, event_version, index_version, generator, _ = (
        rows[0]
    )
    if (
        event_version != EVENT_SCHEMA_VERSION
        or index_version != INDEX_SCHEMA_VERSION
        or generator != GENERATOR_VERSION
    ):
        connection.close()
        raise IndexRefused("index-schema-version")
    try:
        indexed_segment_digest = _segment_content_sha256(connection)
    except (sqlite3.Error, TypeError, ValueError, ZeroDivisionError) as exc:
        connection.close()
        raise IndexRefused("index-partial") from exc
    if segment_digest != indexed_segment_digest:
        connection.close()
        raise IndexRefused("index-partial")
    if manifest != first.manifest_sha256 or count != len(first.events):
        connection.close()
        raise IndexRefused("index-stale")
    try:
        second = load_event_set(event_root, validate=False)
    except EventInvalid as exc:
        connection.close()
        raise IndexRefused(f"event-log-invalid:{exc.reason}") from exc
    if second.manifest_sha256 != first.manifest_sha256:
        connection.close()
        raise IndexRefused("index-stale")
    return connection


def render_bytes(connection: sqlite3.Connection) -> bytes:
    """Re-render exact source bytes from an already admitted index."""
    return b"".join(
        base64.b64decode(row[6], validate=True)
        for row in _segment_rows(connection)
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sot_events.rebuilder")
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--evaluated-at")
    parser.add_argument("--check-roundtrip-source", type=Path)
    args = parser.parse_args(argv)
    try:
        result = rebuild_index(
            args.events, args.index, evaluated_at=args.evaluated_at
        )
        summary = f"events={result.events} index_bytes={result.index_bytes}"
        if args.check_roundtrip_source is not None:
            connection = open_fresh_index(args.events, args.index)
            try:
                if render_bytes(connection) != args.check_roundtrip_source.read_bytes():
                    raise IndexRefused("roundtrip-mismatch")
            finally:
                connection.close()
            summary += " roundtrip=ok"
        print(summary)
        return 0
    except (EventInvalid, IndexRefused, OSError, sqlite3.Error) as exc:
        reason = getattr(exc, "reason", "rebuild-failed")
        print(f"REFUSED: {reason}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
