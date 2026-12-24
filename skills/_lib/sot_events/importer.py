"""Import one committed Markdown ledger snapshot into validated shadow events.

Each render segment contains one exact UTF-8 source byte range as
``segment_key``, ``position_key``, ``role``, and ``utf8_base64``. Terminal
render owners order those records by ``position_key``; together they tile the
source snapshot without gaps or overlaps.
"""
from __future__ import annotations

import argparse
import base64
import binascii
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
from fractions import Fraction
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Sequence
from urllib.parse import unquote
from uuid import NAMESPACE_URL, uuid5
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from sot_events.validator import (
    EventInvalid,
    ROW_RE,
    VALUE_FORBIDDEN_RES,
    validate_history,
)
from sot_rows import (
    CONTRACT_MARKER,
    contract_heading_id,
    is_row_id,
    iter_queue_table_bodies,
    iter_session_headers,
    parse_contract_fields,
    queue_heading_id,
    session_header_date,
    split_table_row,
)

# Reuse one module identity under package, CLI and file-location loading.
if "origin_grammar" not in sys.modules:
    _origin_spec = importlib.util.spec_from_file_location(
        "origin_grammar", Path(__file__).resolve().parents[1] / "origin_grammar.py"
    )
    _origin_grammar = importlib.util.module_from_spec(_origin_spec)
    sys.modules[_origin_spec.name] = _origin_grammar
    _origin_spec.loader.exec_module(_origin_grammar)
else:
    _origin_grammar = sys.modules["origin_grammar"]

parse_origin = _origin_grammar.parse_origin
OriginMalformed = _origin_grammar.OriginMalformed
GOAL_CLASS_RE = _origin_grammar.GOAL_CLASS_RE

SOURCE_PATH = "roadmaps/wave-current.md"
IMPORT_NAMESPACE = uuid5(NAMESPACE_URL, "https://foundry.local/sot-event-store/v1")
PRODUCER_VERSION = "1"


class ImportRefused(RuntimeError):
    """A named refusal that is safe to print without source data."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class ImportResult:
    total: int
    written: int
    segments: int


@dataclass(frozen=True)
class SourceSpan:
    start: int
    end: int
    role: str

HEADING_RE = re.compile(br"(?m)^#{1,6}[ \t]+[^\r\n]*(?:\r\n|\n|$)")


def _split_heading_and_body(
    source: bytes, start: int, end: int
) -> list[SourceSpan]:
    """Split one uncovered range into Markdown headings and body ranges."""
    spans: list[SourceSpan] = []
    cursor = start
    for match in HEADING_RE.finditer(source, start, end):
        if match.start() < start or match.end() > end:
            continue
        if cursor < match.start():
            spans.append(SourceSpan(cursor, match.start(), "prose"))
        spans.append(SourceSpan(match.start(), match.end(), "primary"))
        cursor = match.end()
    if cursor < end:
        spans.append(SourceSpan(cursor, end, "prose"))
    return spans


def _coverage_spans(source: bytes, occupied: Sequence[SourceSpan]) -> list[SourceSpan]:
    """Return heading/body spans covering every byte not owned by an event."""
    spans: list[SourceSpan] = []
    cursor = 0
    for span in sorted(set(occupied), key=lambda item: (item.start, item.end)):
        if span.start < cursor or span.end > len(source) or span.start >= span.end:
            raise ImportRefused("source-span-overlap")
        if cursor < span.start:
            spans.extend(_split_heading_and_body(source, cursor, span.start))
        cursor = span.end
    if cursor < len(source):
        spans.extend(_split_heading_and_body(source, cursor, len(source)))
    return spans



@dataclass(frozen=True)
class RowSource:
    queue: str
    row_id: str
    title: str
    cells: tuple[str, ...] | None
    contract: dict[str, str]
    spans: tuple[SourceSpan, ...]
    placement: str


def _git(repo: Path, *args: str, refusal: str) -> bytes:
    completed = subprocess.run(
        ["git", "-C", os.fspath(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    if completed.returncode:
        raise ImportRefused(refusal)
    return completed.stdout


def _resolve_source(repo: Path, revision: str) -> tuple[str, bytes, int]:
    resolved = _git(
        repo,
        "rev-parse",
        "--verify",
        f"{revision}^{{commit}}",
        refusal="unresolvable-sha",
    ).decode("ascii").strip()
    source = _git(
        repo,
        "show",
        f"{resolved}:{SOURCE_PATH}",
        refusal="source-unavailable",
    )
    timestamp = int(
        _git(repo, "show", "-s", "--format=%ct", resolved, refusal="source-unavailable")
    )
    try:
        source.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ImportRefused("source-not-utf8") from exc
    return resolved, source, timestamp


def _inside_live_checkout(out: Path) -> bool:
    resolved = out.resolve(strict=False)
    existing = resolved
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    for candidate in (existing, *existing.parents):
        marker = candidate / ".git"
        if not (marker.is_dir() or marker.is_file()):
            continue
        check = subprocess.run(
            ["git", "-C", os.fspath(candidate), "cat-file", "-e", f"HEAD:{SOURCE_PATH}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if check.returncode == 0:
            return True
    return False


def _line_offsets(data: bytes) -> list[int]:
    offsets = [0]
    for match in re.finditer(b"\n", data):
        offsets.append(match.end())
    return offsets


def _source_ref(sha: str, start: int, end: int, line_offsets: list[int]) -> dict[str, Any]:
    start_line = bisect_right(line_offsets, start)
    end_line = bisect_right(line_offsets, max(start, end - 1))
    return {
        "git_sha": sha,
        "path": SOURCE_PATH,
        "start_line": start_line,
        "end_line": end_line,
        "start_byte": start,
        "end_byte": end,
        "pr": None,
    }


def _ulid(timestamp_ms: int, entropy: bytes) -> str:
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    value = (timestamp_ms << 80) | int.from_bytes(entropy[:10], "big")
    chars = ["0"] * 26
    for index in range(25, -1, -1):
        chars[index] = alphabet[value & 31]
        value >>= 5
    return "".join(chars)


def _timestamp(timestamp_ms: int) -> str:
    stamp = datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc)
    return stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _uuid(kind: str, sha: str, start: int, end: int) -> str:
    name = f"{kind}\n{sha}\n{SOURCE_PATH}\n{start}\n{end}"
    return str(uuid5(IMPORT_NAMESPACE, name))


def _clean_cell(value: str) -> str:
    value = value.strip()
    if value.startswith("**") and value.endswith("**") and len(value) > 4:
        return value[2:-2].strip()
    return value


def _queue_at(lines: list[str], index: int) -> str | None:
    for cursor in range(index, -1, -1):
        if queue := queue_heading_id(lines[cursor].rstrip("\r\n")):
            return queue
    return None


def _table_rows(text: str, lines: list[str], offsets: list[int]) -> dict[tuple[str, str], tuple[tuple[str, ...], SourceSpan]]:
    rows: dict[tuple[str, str], tuple[tuple[str, ...], SourceSpan]] = {}
    cursor = 0
    for body in iter_queue_table_bodies(text):
        if not body:
            continue
        while cursor < len(lines) and lines[cursor].rstrip("\r\n") != body[0]:
            cursor += 1
        for raw in body:
            if cursor >= len(lines) or lines[cursor].rstrip("\r\n") != raw:
                raise ImportRefused("parser-disagreement")
            cells = tuple(split_table_row(raw, trim_outer=True))
            queue = _queue_at(lines, cursor)
            if len(cells) == 6 and queue is not None:
                row_id = _clean_cell(cells[0])
                if is_row_id(row_id):
                    rows[(queue, row_id)] = (
                        cells,
                        SourceSpan(offsets[cursor], offsets[cursor + 1], "queue_table_row"),
                    )
            cursor += 1
    return rows


def _row_sources(text: str, data: bytes) -> list[RowSource]:
    lines = text.splitlines(keepends=True)
    char_offsets = [0]
    for line in lines:
        char_offsets.append(char_offsets[-1] + len(line))
    byte_offsets = [len(text[:offset].encode("utf-8")) for offset in char_offsets]
    tables = _table_rows(text, lines, byte_offsets)
    rows: list[RowSource] = []
    for marker_index, line in enumerate(lines):
        if line.rstrip("\r\n") != CONTRACT_MARKER:
            continue
        row_id = contract_heading_id([item.rstrip("\r\n") for item in lines], marker_index)
        if row_id is None or ROW_RE.fullmatch(row_id) is None:
            continue
        try:
            block_text, fields = parse_contract_fields(
                [item.rstrip("\r\n") for item in lines], marker_index
            )
        except ValueError as exc:
            raise ImportRefused(f"contract-shape-invalid:{row_id}") from exc
        heading_index = marker_index - 1
        if heading_index >= 0 and not lines[heading_index].strip():
            heading_index -= 1
        queue = _queue_at(lines, heading_index)
        if queue is None:
            raise ImportRefused("contract-without-queue")
        table = tables.pop((queue, row_id), None)
        contract_end = marker_index + len(block_text.splitlines())
        contract_span = SourceSpan(
            byte_offsets[heading_index], byte_offsets[contract_end], "contract"
        )
        heading = lines[heading_index].rstrip("\r\n")
        title = heading[len(f"**{row_id}**") :].lstrip(" —–-")
        if table is None:
            cells = None
            spans = (contract_span,)
            placement = "session_stamp"
        else:
            cells, table_span = table
            title = _clean_cell(cells[1]) or title
            spans = (table_span, contract_span)
            placement = "queue"
        rows.append(
            RowSource(queue, row_id, title or row_id, cells, fields, spans, placement)
        )
    return rows


_REDACTED = "[redacted]"
_TRAILING_RE = re.compile(r"[)\]}>,;.'\"]+\Z")


def _redact(match: re.Match[str]) -> str:
    text = match.group(0)
    lead = text[0] if text[0] in " \t\n\"'=" else ""
    tail = _TRAILING_RE.search(text[len(lead):])
    return lead + _REDACTED + (tail.group(0) if tail else "")


def scrub_origin(value: str) -> str:
    """Blank spans the event validator refuses so the ORIGIN text can be stored."""
    for _ in range(32):
        scrubbed = value
        for pattern in VALUE_FORBIDDEN_RES:
            scrubbed = pattern.sub(_redact, scrubbed)
        if scrubbed == value:
            break
        value = scrubbed
    decoded = unquote(value)
    if any(p.search(candidate) for candidate in (value, decoded) for p in VALUE_FORBIDDEN_RES):
        return _REDACTED
    return value


def _provenance(
    sha: str, *, confirmed: bool = False, origin_raw: str = ""
) -> dict[str, Any]:
    provenance = {
        "type": "git_import",
        "quote": None,
        "reference": f"{sha}:{SOURCE_PATH}",
        "instrument": None,
        "elected_label": None,
        "elected_description": None,
        "question": None,
        "date": None,
        "rejected_labels": [],
        "source_event_ids": [],
    }
    if confirmed:
        try:
            parsed = _origin_grammar.parse_import_origin(origin_raw)
        except _origin_grammar.OriginPersonRefused as error:
            raise ImportRefused(f"origin-person-refused: {error}") from error
        except OriginMalformed as error:
            raise ImportRefused(f"confirmed-origin-invalid: {error}") from error
        provenance.update(
            {"quote": None, "reference": None, "rejected_labels": []}
        )
        provenance.update(parsed)
        if provenance["type"] == "sharpen_transcript":
            provenance["reference"] = f"{sha}:{SOURCE_PATH}"
    return provenance


def _render_chunks(source: bytes, span: SourceSpan) -> list[tuple[int, int]]:
    """Split sensitive-looking prose without changing its source bytes."""
    text = source[span.start : span.end].decode("utf-8")

    def lexical_chunks(start: int, end: int) -> list[tuple[int, int]]:
        chunks: list[tuple[int, int]] = []
        word_start: int | None = None
        for index in range(start, end):
            if text[index].isalnum():
                if word_start is None:
                    word_start = index
                continue
            if word_start is not None:
                chunks.append((word_start, index))
                word_start = None
            chunks.append((index, index + 1))
        if word_start is not None:
            chunks.append((word_start, end))
        return chunks

    pending = [(0, len(text))]
    char_chunks: list[tuple[int, int]] = []
    while pending:
        start, end = pending.pop()
        piece = text[start:end]
        percent = piece.find("%")
        if percent >= 0 and piece != "%":
            split_at = start + percent
            parts = [
                (start, split_at),
                (split_at, split_at + 1),
                (split_at + 1, end),
            ]
            pending.extend(reversed([part for part in parts if part[0] < part[1]]))
            continue
        matches = [
            match
            for pattern in VALUE_FORBIDDEN_RES
            if (match := pattern.search(piece)) is not None
        ]
        if not matches:
            char_chunks.append((start, end))
            continue
        match = min(matches, key=lambda item: (item.start(), item.end()))
        match_start = start + match.start()
        match_end = start + match.end()
        replacement = lexical_chunks(match_start, match_end)
        if replacement == [(match_start, match_end)]:
            replacement = [(match_start, match_start + 1), (match_start + 1, match_end)]
        parts = []
        if start < match_start:
            parts.append((start, match_start))
        parts.extend(replacement)
        if match_end < end:
            parts.append((match_end, end))
        pending.extend(reversed(parts))

    byte_offsets = [0]
    for character in text:
        byte_offsets.append(byte_offsets[-1] + len(character.encode("utf-8")))
    return [
        (span.start + byte_offsets[start], span.start + byte_offsets[end])
        for start, end in char_chunks
    ]


def _base_event(
    *,
    kind: str,
    identity: str,
    fields: dict[str, Any],
    spans: Sequence[SourceSpan],
    sha: str,
    source: bytes,
    line_offsets: list[int],
    timestamp_ms: int,
    ordinal: int,
    segment_ordinals: dict[tuple[int, int], int],
    render_owner: str | None = None,
    extracted_ok: bool = True,
) -> dict[str, Any]:
    confirmed = (
        kind == "row.chartered" and fields.get("intent") == "CONFIRMED"
    )
    start = min(span.start for span in spans)
    end = max(span.end for span in spans)
    digest = hashlib.sha256(
        f"{sha}\0{kind}\0{start}\0{end}".encode("ascii")
    ).digest()
    event_id = _ulid(timestamp_ms + ordinal, digest)
    render_segments = []
    if render_owner is None:
        for span in spans:
            segment_ordinal = segment_ordinals[(span.start, span.end)]
            chunks = (
                _render_chunks(source, span)
                if kind in {"row.chartered", "sot.prose_span"}
                else [(span.start, span.end)]
            )
            for chunk_ordinal, (chunk_start, chunk_end) in enumerate(chunks, 1):
                position = Fraction(segment_ordinal * 10) + Fraction(
                    chunk_ordinal, len(chunks) + 1
                )
                render_segments.append(
                    {
                        "segment_key": (
                            f"seg:wave-current:{segment_ordinal:06d}:{chunk_ordinal:06d}"
                            if len(chunks) > 1
                            else f"seg:wave-current:{segment_ordinal:06d}"
                        ),
                        "position_key": f"pos:{position.numerator}/{position.denominator}",
                        "role": span.role,
                        "utf8_base64": base64.b64encode(
                            source[chunk_start:chunk_end]
                        ).decode("ascii"),
                    }
                )
    return {
        "schema_version": 1,
        "event_id": event_id,
        "kind": kind,
        "recorded_at": _timestamp(timestamp_ms + ordinal),
        "effective_at": None,
        "producer": {"tool": "sot-events-importer", "version": PRODUCER_VERSION},
        "actor": {
            "authority": "andrew" if confirmed else "tool",
            "session_n": None,
            "label": "source-contract" if confirmed else "sot-events-importer",
        },
        "source_refs": [
            _source_ref(sha, span.start, span.end, line_offsets) for span in spans
        ],
        "subject": {"identity_key": identity, "document_key": "wave-current"},
        "payload": {
            "fields": fields,
            "render_segments": render_segments,
            "render_owner_identity": render_owner,
            "extracted_ok": extracted_ok,
            "provenance": _provenance(
                sha,
                confirmed=confirmed,
                origin_raw=fields.get("origin_raw", "") if confirmed else "",
            ),
            "backdated_reason": None,
            "future_effective_reason": None,
            "correction_reason": None,
            "tombstone": False,
            "reason": None,
        },
        "supersedes": [],
        "caused_by": [],
    }


def _events(sha: str, source: bytes, commit_seconds: int) -> list[dict[str, Any]]:
    text = source.decode("utf-8")
    lines = text.splitlines(keepends=True)
    char_offsets = [0]
    for line in lines:
        char_offsets.append(char_offsets[-1] + len(line))
    byte_offsets = [len(text[:offset].encode("utf-8")) for offset in char_offsets]
    line_offsets = _line_offsets(source)
    records: list[tuple[int, str, str, dict[str, Any], tuple[SourceSpan, ...], bool]] = []

    opened_queues: set[str] = set()
    for index, line in enumerate(lines):
        raw = line.rstrip("\r\n")
        queue = queue_heading_id(raw)
        if queue is None:
            continue
        if queue in opened_queues:
            continue
        opened_queues.add(queue)
        opened = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", raw)
        span = SourceSpan(byte_offsets[index], byte_offsets[index + 1], "primary")
        records.append(
            (span.start, "queue.opened", f"queue:{queue}", {
                "queue": queue,
                "heading_raw": raw,
                "opened_on": opened.group(1) if opened else None,
            }, (span,), True)
        )

    for row in _row_sources(text, source):
        parsed_intent = row.contract["INTENT"].split(None, 1)[0].rstrip(".")
        intent = (
            parsed_intent
            if parsed_intent
            in {"CONFIRMED", "MECHANICAL", "BOUNDED_EXPERIMENT", "UNRESOLVED"}
            else None
        )
        goal_match = GOAL_CLASS_RE.match(
            row.contract["GOAL"],
        )
        goal_raw = goal_match.group(1) if goal_match else None
        goal_class = "GROWTH" if goal_raw == "CAPABILITY" else goal_raw
        extracted = intent is not None and goal_class is not None
        cells = row.cells
        fields = {
            "queue": row.queue,
            "row_id": row.row_id,
            "title": row.row_id,
            "intent_raw": intent or "not-extracted",
            "intent": intent,
            "origin_raw": scrub_origin(row.contract.get("ORIGIN", "")),
            "goal_raw": goal_raw or "not-extracted",
            "goal_class": goal_class,
            "outcome_raw": "not-extracted",
            "questions_raw": "not-extracted",
            "decisions_raw": "not-extracted",
            "placement": row.placement,
            "who": None,
            "size": cells[3] or None if cells else None,
            "source": None,
            "constraints_raw": None,
            "ceremony": None,
            "merge_class": None,
            "tag": None,
            "tag_why": None,
            "carried_from": None,
        }
        identity = f"charter:{row.queue}:{row.row_id}:{row.placement}"
        records.append(
            (row.spans[0].start, "row.chartered", identity, fields, row.spans, extracted)
        )

    for header in iter_session_headers(text, levels={2}):
        start = len(text[: header.start].encode("utf-8"))
        line_end_char = text.find("\n", header.start)
        line_end_char = len(text) if line_end_char < 0 else line_end_char + 1
        end = len(text[:line_end_char].encode("utf-8"))
        raw = text[header.start:line_end_char].rstrip("\r\n")
        kind_match = re.search(r"\b(ROLL|CHART|SWEEP|MERGE|CUTS|SEAT)\b", raw)
        queue_match = re.search(r"\bQueue ([A-Z]+)\b", raw)
        key = f"session:n:{header.number}"
        records.append(
            (start, "session.opened", f"session-open:{key}", {
                "session_key": key,
                "session_n": header.number,
                "heading_raw": raw,
                "date": session_header_date(header),
                "session_kind": kind_match.group(1) if kind_match else "UNKNOWN",
                "queue": queue_match.group(1) if queue_match else None,
            }, (SourceSpan(start, end, "session"),), True)
        )

    occupied = [span for _, _, _, _, spans, _ in records for span in spans]
    coverage = tuple(_coverage_spans(source, occupied))
    if coverage:
        coverage_uuid = _uuid(
            "sot.prose_span", sha, coverage[0].start, coverage[-1].end
        )
        records.append(
            (
                coverage[0].start,
                "sot.prose_span",
                f"prose:{coverage_uuid}",
                {"span_id": coverage_uuid, "role": "other"},
                coverage,
                True,
            )
        )

    source_spans = sorted(
        {span for _, _, _, _, spans, _ in records for span in spans},
        key=lambda span: (span.start, span.end),
    )
    segment_ordinals = {
        (span.start, span.end): index for index, span in enumerate(source_spans, 1)
    }
    records.sort(key=lambda item: (item[0], item[1], item[2]))
    events: list[dict[str, Any]] = []
    base_ms = commit_seconds * 1000
    for ordinal, (_, kind, identity, fields, spans, extracted) in enumerate(records):
        if kind == "row.chartered" and not extracted:
            prose_uuid = _uuid("sot.prose_span", sha, min(s.start for s in spans), max(s.end for s in spans))
            prose_identity = f"prose:{prose_uuid}"
            prose = _base_event(
                kind="sot.prose_span",
                identity=prose_identity,
                fields={"span_id": prose_uuid, "role": "other"},
                spans=spans,
                sha=sha,
                source=source,
                line_offsets=line_offsets,
                timestamp_ms=base_ms,
                ordinal=len(events),
                segment_ordinals=segment_ordinals,
            )
            events.append(prose)
            event = _base_event(
                kind=kind,
                identity=identity,
                fields=fields,
                spans=spans,
                sha=sha,
                source=source,
                line_offsets=line_offsets,
                timestamp_ms=base_ms,
                ordinal=len(events),
                segment_ordinals=segment_ordinals,
                render_owner=prose_identity,
                extracted_ok=False,
            )
        else:
            event = _base_event(
                kind=kind,
                identity=identity,
                fields=fields,
                spans=spans,
                sha=sha,
                source=source,
                line_offsets=line_offsets,
                timestamp_ms=base_ms,
                ordinal=len(events),
                segment_ordinals=segment_ordinals,
            )
        events.append(event)
    return events


def check_roundtrip(source: bytes, events: Sequence[dict[str, Any]]) -> int:
    """Rebuild source bytes from ordered render segments or name the first mismatch."""
    segments = [
        segment
        for event in events
        if event["payload"]["render_owner_identity"] is None
        for segment in event["payload"]["render_segments"]
    ]
    segments.sort(
        key=lambda segment: Fraction(
            *map(int, segment["position_key"].removeprefix("pos:").split("/"))
        )
    )
    decoded: list[bytes] = []
    for segment in segments:
        value = segment["utf8_base64"]
        try:
            data = base64.b64decode(value, validate=True)
        except (TypeError, ValueError, binascii.Error) as exc:
            raise ImportRefused("invalid-base64") from exc
        if base64.b64encode(data).decode("ascii") != value:
            raise ImportRefused("noncanonical-base64")
        decoded.append(data)
    rebuilt = b"".join(decoded)
    if rebuilt != source:
        offset = next(
            (
                index
                for index, (actual, expected) in enumerate(zip(rebuilt, source))
                if actual != expected
            ),
            min(len(rebuilt), len(source)),
        )
        raise ImportRefused(f"roundtrip-mismatch-at-byte:{offset}")
    return len(segments)


def _event_bytes(event: dict[str, Any]) -> bytes:
    return (json.dumps(event, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _relative_path(event: dict[str, Any]) -> Path:
    recorded = event["recorded_at"]
    return Path("ledger/events/v1") / recorded[:4] / recorded[5:7] / f"{event['event_id']}.json"


def import_snapshot(repo: Path, revision: str, out: Path) -> ImportResult:
    """Validate and publish events for one committed source snapshot."""
    if _inside_live_checkout(out):
        raise ImportRefused("output-inside-live-checkout")
    sha, source, commit_seconds = _resolve_source(repo, revision)
    events = _events(sha, source, commit_seconds)
    segment_count = check_roundtrip(source, events)
    try:
        validate_history(events)
    except EventInvalid as exc:
        raise ImportRefused(f"validator-failure:{exc.reason}") from exc
    serialized = [(_relative_path(event), _event_bytes(event)) for event in events]
    event_root = out / "ledger" / "events" / "v1"
    if event_root.exists():
        expected = {relative: data for relative, data in serialized}
        actual = {
            path.relative_to(out): path.read_bytes()
            for path in event_root.rglob("*.json")
        }
        if actual == expected:
            return ImportResult(total=len(events), written=0, segments=segment_count)
        raise ImportRefused("existing-output-conflict")

    out_parent = out.parent.resolve(strict=False)
    out_parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".sot-import-", dir=out_parent))
    try:
        for relative, data in serialized:
            destination = stage / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        out.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(stage / "ledger", out / "ledger")
        except OSError as exc:
            if exc.errno not in {errno.EEXIST, errno.ENOTEMPTY}:
                raise
            raise ImportRefused("existing-output-conflict") from exc
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return ImportResult(
        total=len(events), written=len(events), segments=segment_count
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sot_events.importer")
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--check-roundtrip", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = import_snapshot(args.repo, args.sha, args.out)
    except ImportRefused as exc:
        print(f"REFUSED: {exc.reason}", file=sys.stderr)
        return 1
    summary = f"events={result.total} written={result.written}"
    if args.check_roundtrip:
        summary += f" segments={result.segments} roundtrip=ok"
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
