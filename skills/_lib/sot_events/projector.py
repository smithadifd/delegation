"""Exact-byte Markdown sidecar projector and freshness verifier (shadow only).

``project(event_set, T)`` emits one header line, a LF, then the body: the
render segments of ``effective(*, T)`` (minus ``authority.cutover``) ordered by
exact rational position, base64-decoded and concatenated with no normalization
of any kind.  The header is::

    <!-- sot-projection: event_schema=1 manifest_sha256=<64hex>
    generator=<name>@<version> evaluated_at=<ts> next_activation_at=<ts|none>
    body_sha256=<64hex> -->

(all on one line, separated by single spaces).

``verify_projection`` raises ``ProjectionRefused`` with one stable reason:
``missing-header``, ``malformed-header``, ``unsupported-event-schema``,
``unsupported-generator``, ``event-log-invalid:<validator-reason>``,
``manifest-stale``, ``body-mismatch``, ``next-activation-mismatch``,
``not-yet-effective`` and ``freshness-expired``.  The artifact is a sidecar with
no authority; nothing is ever served from an older projection.
"""
from __future__ import annotations

import argparse
import base64
from fractions import Fraction
import hashlib
import os
from pathlib import Path
import re
import sys
from typing import Any, Sequence
from uuid import uuid4

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sot_events.rebuilder import (  # noqa: E402
    EVENT_SCHEMA_VERSION,
    GENERATOR_VERSION,
    EventSet,
    _effective,
    _fsync_directory,
    _timestamp_now,
    load_event_set,
)
from sot_events.validator import (  # noqa: E402
    POSITION_RE,
    TIMESTAMP_RE,
    EventInvalid,
)

GENERATOR_NAME = "sot_events.projector"
GENERATOR = f"{GENERATOR_NAME}@{GENERATOR_VERSION}"
_HEADER_RE = re.compile(
    rb"<!-- sot-projection: event_schema=(?P<schema>[0-9]+)"
    rb" manifest_sha256=(?P<manifest>[0-9a-f]{64})"
    rb" generator=(?P<generator>[A-Za-z0-9_.\-]+@[A-Za-z0-9_.\-]+)"
    rb" evaluated_at=(?P<evaluated>[^ ]+)"
    rb" next_activation_at=(?P<next>[^ ]+)"
    rb" body_sha256=(?P<body>[0-9a-f]{64}) -->"
)


class ProjectionRefused(RuntimeError):
    """A projection cannot be produced or admitted under one stable reason."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def _position(segment: dict[str, Any]) -> Fraction:
    match = POSITION_RE.fullmatch(segment["position_key"])
    if match is None:
        raise ProjectionRefused("invalid-position")
    return Fraction(int(match.group(1)), int(match.group(2)))


def _body(event_set: EventSet, evaluated_at: str) -> tuple[bytes, str | None]:
    current, next_activation = _effective(event_set.events, evaluated_at)
    segments: list[tuple[Fraction, str, bytes]] = []
    for event in current.values():
        if event["kind"] == "authority.cutover":
            continue
        for segment in event["payload"]["render_segments"]:
            data = base64.b64decode(segment["utf8_base64"], validate=True)
            try:
                data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ProjectionRefused("invalid-utf8") from exc
            segments.append((_position(segment), segment["segment_key"], data))
    if len({key for _, key, _ in segments}) != len(segments):
        raise ProjectionRefused("duplicate-segment-key")
    if len({position for position, _, _ in segments}) != len(segments):
        raise ProjectionRefused("duplicate-position")
    segments.sort(key=lambda item: item[0])
    return b"".join(data for _, _, data in segments), next_activation


def _check_timestamp(value: str) -> None:
    if TIMESTAMP_RE.fullmatch(value) is None:
        raise ValueError("timestamp must be an RFC 3339 millisecond timestamp")


def project(event_set: EventSet, evaluated_at: str) -> bytes:
    """Return header + LF + exact body for ``event_set`` at ``evaluated_at``."""
    _check_timestamp(evaluated_at)
    body, next_activation = _body(event_set, evaluated_at)
    header = (
        f"<!-- sot-projection: event_schema={EVENT_SCHEMA_VERSION}"
        f" manifest_sha256={event_set.manifest_sha256}"
        f" generator={GENERATOR}"
        f" evaluated_at={evaluated_at}"
        f" next_activation_at={next_activation or 'none'}"
        f" body_sha256={hashlib.sha256(body).hexdigest()} -->\n"
    )
    return header.encode("ascii") + body


def verify_projection(data: bytes, event_root: Path, now: str) -> None:
    """Return None if ``data`` is fresh and intact at ``now``, else raise."""
    if TIMESTAMP_RE.fullmatch(now) is None:
        raise ProjectionRefused("malformed-freshness")
    header_line, newline, body = data.partition(b"\n")
    if not newline or not header_line.startswith(b"<!-- sot-projection:"):
        raise ProjectionRefused("missing-header")
    match = _HEADER_RE.fullmatch(header_line)
    if match is None:
        raise ProjectionRefused("malformed-header")
    if int(match["schema"]) != EVENT_SCHEMA_VERSION:
        raise ProjectionRefused("unsupported-event-schema")
    if match["generator"].decode("ascii") != GENERATOR:
        raise ProjectionRefused("unsupported-generator")
    try:
        evaluated_at = match["evaluated"].decode("ascii")
        next_token = match["next"].decode("ascii")
    except UnicodeDecodeError as exc:
        raise ProjectionRefused("malformed-freshness") from exc
    if TIMESTAMP_RE.fullmatch(evaluated_at) is None or (
        next_token != "none" and TIMESTAMP_RE.fullmatch(next_token) is None
    ):
        raise ProjectionRefused("malformed-freshness")
    try:
        event_set = load_event_set(event_root)
    except EventInvalid as exc:
        raise ProjectionRefused(f"event-log-invalid:{exc.reason}") from exc
    if match["manifest"].decode("ascii") != event_set.manifest_sha256:
        raise ProjectionRefused("manifest-stale")
    if hashlib.sha256(body).hexdigest() != match["body"].decode("ascii"):
        raise ProjectionRefused("body-mismatch")
    expected_body, recomputed = _body(event_set, evaluated_at)
    if body != expected_body:
        raise ProjectionRefused("body-mismatch")
    if (recomputed or "none") != next_token:
        raise ProjectionRefused("next-activation-mismatch")
    if evaluated_at > now:
        raise ProjectionRefused("not-yet-effective")
    if next_token != "none" and not now < next_token:
        raise ProjectionRefused("freshness-expired")


def write_projection(data: bytes, out: Path) -> None:
    """Write ``data`` to ``out`` via same-directory temp file, fsync, rename."""
    out.parent.mkdir(parents=True, exist_ok=True)
    temp = out.with_name(f".{out.name}.tmp.{uuid4().hex}")
    descriptor = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    published = False
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, out)
        published = True
        _fsync_directory(out.parent)
    finally:
        if not published:
            try:
                temp.unlink()
            except FileNotFoundError:
                pass


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sot_events.projector")
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--evaluated-at")
    parser.add_argument("--verify", type=Path)
    parser.add_argument("--now")
    args = parser.parse_args(argv)  # argparse exits 2 on usage errors
    verifying = args.verify is not None
    if verifying == (args.out is not None):
        parser.error("exactly one of --out or --verify is required")
    if verifying and args.evaluated_at is not None:
        parser.error("--evaluated-at applies only with --out")
    if not verifying and args.now is not None:
        parser.error("--now applies only with --verify")
    supplied = args.now if verifying else args.evaluated_at
    if supplied is not None and TIMESTAMP_RE.fullmatch(supplied) is None:
        parser.error("timestamp must be an RFC 3339 millisecond timestamp")
    try:
        if verifying:
            verify_projection(
                args.verify.read_bytes(), args.events, supplied or _timestamp_now()
            )
            print("OK")
            return 0
        event_set = load_event_set(args.events)
        data = project(event_set, supplied or _timestamp_now())
        write_projection(data, args.out)
        print(f"bytes={len(data)} manifest_sha256={event_set.manifest_sha256}")
        return 0
    except (EventInvalid, ProjectionRefused, OSError) as exc:
        print(f"REFUSED: {getattr(exc, 'reason', 'projection-failed')}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
