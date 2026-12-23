"""Validate a supplied close-evidence document before publishing any values.

The configuration folder is the trust root. The final leaf must be regular
and is checked and read through one descriptor, without following a leaf link.
Callers resolve a supplied path; ``None`` only represents an unsupplied direct
validator invocation, since the overrides helper always returns a path.
"""
from __future__ import annotations

import errno
import os
import json
from pathlib import Path
import re
import stat

_Declaration = tuple[
    tuple[tuple[str, str], ...], str, str, re.Pattern[str],
    tuple[tuple[str, str], ...], tuple[str, str, str], tuple[str, str], str,
]


class _DeclarationError(OSError):
    def __init__(self, reason: str, path: Path | None = None):
        super().__init__(f"invalid close-evidence declaration ({reason}): {path}")
        self.reason = reason
        self.path = path


def _object(value: object, fields: tuple[str, ...]) -> dict:
    if not isinstance(value, dict) or value.keys() != set(fields):
        raise _DeclarationError("schema")
    return value


def _string(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise _DeclarationError("schema")
    return value


def _pairs(value: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, dict) or not value:
        raise _DeclarationError("schema")
    return tuple((_string(key), _string(item)) for key, item in value.items())


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DeclarationError("json")
        result[key] = value
    return result


def _absolute(value: object) -> str:
    text = _string(value)
    if (not text.startswith("/") or any(char in text for char in "\x00\\~$")
            or any(part in (".", "..") for part in text.split("/"))):
        raise _DeclarationError("schema")
    return text


def _load(source: Path | None) -> _Declaration:
    if source is None:
        raise _DeclarationError("unsupplied", source)
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise _DeclarationError("provenance", source)
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read()
        finally:
            os.close(fd)
    except _DeclarationError:
        raise
    except FileNotFoundError:
        raise _DeclarationError("missing", source) from None
    except OSError as exc:
        reason = "provenance" if exc.errno == errno.ELOOP else "unreadable"
        raise _DeclarationError(reason, source) from exc
    try:
        return _decode(raw)
    except _DeclarationError as exc:
        raise _DeclarationError(exc.reason, source) from exc


def _decode(raw: bytes) -> _Declaration:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _DeclarationError("encoding") from None
    try:
        document = json.loads(text, object_pairs_hook=_unique)
    except json.JSONDecodeError:
        raise _DeclarationError("json") from None
    document = _object(document, (
        "model_families", "reviewing_family", "owed_lane", "owed_receipt_pattern",
        "transcript_roles", "context_window_roles", "scratch_defaults", "spawn_exemption_literal",
    ))
    models = _pairs(document["model_families"])
    reviewing = _string(document["reviewing_family"])
    if reviewing not in {family for _, family in models}:
        raise _DeclarationError("schema")
    lane = _string(document["owed_lane"])
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", lane) is None:
        raise _DeclarationError("schema")
    pattern_text = _string(document["owed_receipt_pattern"])
    try:
        pattern = re.compile(pattern_text)
    except re.error:
        raise _DeclarationError("schema") from None
    if set(pattern.groupindex) != {"row", "round"} or pattern.groups != 2:
        raise _DeclarationError("schema")
    transcripts = _pairs(document["transcript_roles"])
    if len(transcripts) != 2 or {role for _, role in transcripts} != {"primary_session", "secondary_session"}:
        raise _DeclarationError("schema")
    context = _object(document["context_window_roles"], ("table_harness", "table_role", "otherwise_role"))
    table_harness = _string(context["table_harness"])
    if context["table_role"] != "primary_table" or context["otherwise_role"] != "delegated":
        raise _DeclarationError("schema")
    scratch = _object(document["scratch_defaults"], ("preferred", "fallback"))
    preferred, fallback = _absolute(scratch["preferred"]), _absolute(scratch["fallback"])
    exemption = _string(document["spawn_exemption_literal"])
    if "\x00" in exemption or len(exemption.splitlines()) != 1 or exemption.splitlines()[0] != exemption:
        raise _DeclarationError("schema")
    return (models, reviewing, lane, pattern, transcripts,
            (table_harness, context["table_role"], context["otherwise_role"]),
            (preferred, fallback), exemption)
