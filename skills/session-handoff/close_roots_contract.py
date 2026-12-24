"""Validate a supplied close-roots document as one complete snapshot.

The configuration folder is the trust root; linked parents are supported.
The regular leaf is checked and read through one no-follow descriptor.
Callers resolve a supplied path; ``None`` only represents an unsupplied direct
validator invocation, since the overrides helper always returns a path.
"""
from __future__ import annotations

import errno
import os
import json
from pathlib import Path
import stat

_Declaration = tuple[tuple[str, ...], tuple[str, ...]]


class _DeclarationError(OSError):
    def __init__(self, reason: str, path: Path | None = None):
        super().__init__(f"invalid session-root declaration ({reason}): {path}")
        self.reason = reason
        self.path = path


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DeclarationError("json")
        result[key] = value
    return result


def _load(source: Path | None) -> _Declaration:
    if source is None:
        raise _DeclarationError("unsupplied", source)
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise _DeclarationError("provenance", source)
            with os.fdopen(fd, "rb", closefd=False) as stream:
                snapshot = stream.read()
        finally:
            os.close(fd)
    except _DeclarationError:
        raise
    except FileNotFoundError as exc:
        raise _DeclarationError("missing", source) from exc
    except OSError as exc:
        reason = "provenance" if exc.errno == errno.ELOOP else "unreadable"
        raise _DeclarationError(reason, source) from exc
    try:
        return _decode(snapshot)
    except _DeclarationError as exc:
        raise _DeclarationError(exc.reason, source) from exc


def _decode(snapshot: bytes) -> _Declaration:
    try:
        text = snapshot.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _DeclarationError("encoding") from exc
    try:
        data = json.loads(text, object_pairs_hook=_object)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise _DeclarationError("json") from exc
    if not isinstance(data, dict) or data.keys() != {"primary_session", "secondary_session"}:
        raise _DeclarationError("schema")
    roots = []
    for role in ("primary_session", "secondary_session"):
        parts = data[role]
        if not isinstance(parts, list) or not parts:
            raise _DeclarationError("schema")
        for part in parts:
            if (not isinstance(part, str) or not part or part in (".", "..")
                    or any(char in part for char in "/\\~$\0")):
                raise _DeclarationError("schema")
        roots.append(tuple(parts))
    return roots[0], roots[1]


def _home_root(parts: tuple[str, ...]) -> Path:
    """Construct a declared root using the caller's current home, no source I/O."""
    return Path.home().joinpath(*parts)
