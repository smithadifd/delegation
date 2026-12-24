#!/usr/bin/env python3
"""Time-boxed burn override: persist, resolve, snapshot, and echo.

Canonical files live under a configurable directory. The default is the
relative path ``roadmaps/directives`` — never an absolute path. Override
with ``--dir`` or ``LAUNCH_SEAT_DIRECTIVES_DIR``. This module does not
route traffic or spend quota; it only validates, resolves, snapshots,
and echoes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence


DEFAULT_DIRECTIVES_DIR = "roadmaps/directives"
NONE_TOKEN = "none"
NONE_ECHO = b"none\n"
HASH_PREFIX = "sha256:"
REASON_TYPES = frozenset({"quota_window", "human_instruction", "calibration"})
REQUIRED_KEYS = frozenset(
    {"author", "reason", "issued", "ttl_seconds", "pool_priority"}
)
EXIT_OK = 0
EXIT_REFUSED = 2
META_NAME = "burn-directive.meta"
BYTES_NAME = "burn-directive"


class DirectiveRefusal(Exception):
    """Named refusal. ``token`` is the stable public name."""

    def __init__(self, token: str) -> None:
        super().__init__(token)
        self.token = token


@dataclass(frozen=True)
class Resolution:
    """One resolved override, or the explicit none token.

    ``status`` is never an empty string. ``echo_bytes`` for none is
    ``NONE_ECHO``, never ``b""``.
    """

    status: str
    echo_bytes: bytes
    author: str | None = None
    reason: str | None = None
    expiry: datetime | None = None
    pool_priority: str | None = None
    content_hash: str | None = None
    source_path: str | None = None

    def meta(self) -> dict[str, str]:
        if self.status == NONE_TOKEN:
            return {"status": NONE_TOKEN}
        if (
            self.author is None
            or self.reason is None
            or self.expiry is None
            or self.pool_priority is None
            or self.content_hash is None
            or self.source_path is None
        ):
            raise DirectiveRefusal("burn_directive_invalid")
        return {
            "status": "active",
            "author": self.author,
            "reason": self.reason,
            "expiry": _format_utc(self.expiry),
            "pool_priority": self.pool_priority,
            "content_hash": self.content_hash,
            "source_path": self.source_path,
        }


def configured_directives_dir(
    explicit: str | None = None, env: Mapping[str, str] | None = None
) -> str:
    """Resolve the directives directory path string.

    Unset or empty override → the relative default. Never an absolute
    default.
    """
    if explicit is not None and explicit != "":
        return explicit
    environ = os.environ if env is None else env
    value = environ.get("LAUNCH_SEAT_DIRECTIVES_DIR", "")
    if value:
        return value
    return DEFAULT_DIRECTIVES_DIR


def content_hash(data: bytes) -> str:
    return HASH_PREFIX + hashlib.sha256(data).hexdigest()


def hashes_match(expected: str, actual: str) -> bool:
    """Content-hash equality. A mismatch is a named refusal at the caller."""
    return expected == actual


def expiry_has_lapsed(now: datetime, expiry: datetime) -> bool:
    """True when ``now`` is at or after ``expiry``.

    Equal instants are expired: expiry returns allocation to defaults
    at the boundary, not one tick later.
    """
    return now >= expiry


def none_resolution() -> Resolution:
    """Explicit none — never an empty string, never empty bytes."""
    return Resolution(status=NONE_TOKEN, echo_bytes=NONE_ECHO)


def _format_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_utc(value: str) -> datetime:
    text = value.strip()
    if not text:
        raise DirectiveRefusal("burn_directive_invalid")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise DirectiveRefusal("burn_directive_invalid") from exc
    if parsed.tzinfo is None:
        raise DirectiveRefusal("burn_directive_invalid")
    return parsed.astimezone(timezone.utc)


def _require_token(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DirectiveRefusal("burn_directive_invalid")
    if "\n" in value or "\r" in value:
        raise DirectiveRefusal("burn_directive_invalid")
    return value


def _load_candidate(path: Path, now: datetime) -> Resolution | None:
    """Active resolution, or None if this file's derived expiry has lapsed."""
    if path.is_symlink() or not path.is_file():
        raise DirectiveRefusal("burn_directive_invalid")
    raw = path.read_bytes()
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DirectiveRefusal("burn_directive_invalid") from exc
    if not isinstance(payload, dict) or set(payload) != REQUIRED_KEYS:
        raise DirectiveRefusal("burn_directive_invalid")
    author = _require_token(payload["author"])
    reason = _require_token(payload["reason"])
    if reason not in REASON_TYPES:
        raise DirectiveRefusal("burn_directive_invalid")
    pool_priority = _require_token(payload["pool_priority"])
    ttl = payload["ttl_seconds"]
    if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl < 1:
        raise DirectiveRefusal("burn_directive_invalid")
    issued = parse_utc(_require_token(payload["issued"]))
    try:
        expiry = issued + timedelta(seconds=ttl)
    except OverflowError as exc:
        raise DirectiveRefusal("burn_directive_invalid") from exc
    if expiry_has_lapsed(now, expiry):
        return None
    return Resolution(
        status="active",
        echo_bytes=raw,
        author=author,
        reason=reason,
        expiry=expiry,
        pool_priority=pool_priority,
        content_hash=content_hash(raw),
        source_path=path.name,
    )


def list_directive_files(directory: Path) -> list[Path]:
    if not directory.exists():
        return []
    if directory.is_symlink() or not directory.is_dir():
        raise DirectiveRefusal("burn_directive_invalid")
    files = [
        path
        for path in directory.iterdir()
        if path.suffix == ".json" and not path.name.startswith(".")
    ]
    return sorted(files, key=lambda p: p.name)


def resolve_directives(directory: Path, now: datetime) -> Resolution:
    """Return the one active directive, or explicit none.

    Two concurrently-active files are a named refusal, not a silent pick.
    """
    active: list[Resolution] = []
    for path in list_directive_files(directory):
        loaded = _load_candidate(path, now)
        if loaded is not None:
            active.append(loaded)
    if len(active) > 1:
        raise DirectiveRefusal("burn_directive_concurrent")
    if not active:
        return none_resolution()
    return active[0]


def verify_echo(echo_bytes: bytes, expected_hash: str) -> None:
    actual = content_hash(echo_bytes)
    if not hashes_match(expected_hash, actual):
        raise DirectiveRefusal("burn_directive_hash_mismatch")


def assert_byte_identical(left: Resolution, right: Resolution) -> None:
    """Two resolutions of the same source must share bytes and hash."""
    if left.status == NONE_TOKEN and right.status == NONE_TOKEN:
        if left.echo_bytes != NONE_ECHO or right.echo_bytes != NONE_ECHO:
            raise DirectiveRefusal("burn_directive_invalid")
        return
    if left.status != right.status or left.echo_bytes != right.echo_bytes:
        raise DirectiveRefusal("burn_directive_hash_mismatch")
    if left.content_hash is None or right.content_hash is None:
        raise DirectiveRefusal("burn_directive_hash_mismatch")
    if not hashes_match(left.content_hash, right.content_hash):
        raise DirectiveRefusal("burn_directive_hash_mismatch")
    verify_echo(left.echo_bytes, left.content_hash)


def snapshot(directory: Path, receipt_dir: Path, now: datetime) -> Resolution:
    resolved = resolve_directives(directory, now)
    receipt_dir.mkdir(parents=True, exist_ok=True)
    bytes_path = receipt_dir / BYTES_NAME
    meta_path = receipt_dir / META_NAME
    if bytes_path.is_symlink() or meta_path.is_symlink():
        raise DirectiveRefusal("burn_directive_invalid")
    bytes_path.write_bytes(resolved.echo_bytes)
    meta_path.write_text(
        json.dumps(resolved.meta(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if resolved.status == "active" and resolved.content_hash is not None:
        verify_echo(resolved.echo_bytes, resolved.content_hash)
    return resolved


def echo_from_receipt(receipt_dir: Path) -> bytes:
    bytes_path = receipt_dir / BYTES_NAME
    meta_path = receipt_dir / META_NAME
    if bytes_path.is_symlink() or meta_path.is_symlink():
        raise DirectiveRefusal("burn_directive_invalid")
    if not bytes_path.is_file() or not meta_path.is_file():
        raise DirectiveRefusal("burn_directive_invalid")
    echo = bytes_path.read_bytes()
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DirectiveRefusal("burn_directive_invalid") from exc
    if not isinstance(meta, dict):
        raise DirectiveRefusal("burn_directive_invalid")
    status = meta.get("status")
    if status == NONE_TOKEN:
        if echo != NONE_ECHO:
            raise DirectiveRefusal("burn_directive_invalid")
        return echo
    if status != "active":
        raise DirectiveRefusal("burn_directive_invalid")
    claimed = meta.get("content_hash")
    if not isinstance(claimed, str):
        raise DirectiveRefusal("burn_directive_invalid")
    verify_echo(echo, claimed)
    return echo


def _parse_now(value: str | None) -> datetime:
    if value:
        return parse_utc(value)
    return datetime.now(timezone.utc)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Resolve, snapshot, and echo a time-boxed burn override."
    )
    parser.add_argument(
        "command",
        choices=("resolve", "echo", "snapshot", "verify"),
    )
    parser.add_argument(
        "--dir",
        default=None,
        help="Directives directory (default: roadmaps/directives)",
    )
    parser.add_argument(
        "--now",
        default=None,
        help="UTC instant for expiry (ISO-8601). Default: wall clock.",
    )
    parser.add_argument(
        "--receipt",
        default=None,
        help="Directory to write burn-directive receipts into.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    directory = Path(configured_directives_dir(args.dir)).expanduser()
    now = _parse_now(args.now)
    try:
        if args.command == "verify":
            if not args.receipt:
                raise DirectiveRefusal("burn_directive_invalid")
            echo = echo_from_receipt(Path(args.receipt).expanduser())
            sys.stdout.buffer.write(echo)
            return EXIT_OK
        if args.command == "snapshot":
            if not args.receipt:
                raise DirectiveRefusal("burn_directive_invalid")
            resolved = snapshot(
                directory, Path(args.receipt).expanduser(), now
            )
            sys.stdout.buffer.write(resolved.echo_bytes)
            return EXIT_OK
        resolved = resolve_directives(directory, now)
        if args.command == "echo":
            sys.stdout.buffer.write(resolved.echo_bytes)
            return EXIT_OK
        sys.stdout.write(json.dumps(resolved.meta(), indent=2, sort_keys=True) + "\n")
        return EXIT_OK
    except DirectiveRefusal as exc:
        print(exc.token, file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
