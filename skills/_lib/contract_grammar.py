"""The contract-v3 grammar: row ids, the contract marker, and field parsing.

Owns the accepted contract-v3 shape. Callers keep policy: which block is
required, and every check after parsing.
"""
from __future__ import annotations

import re
from typing import Sequence

ROW_ID_PATTERN = r"[A-Za-z][A-Za-z0-9_-]*"
CONTRACT_MARKER = "contract: v3"
CONTRACT_FIELDS = (
    "INTENT",
    "ORIGIN",
    "GOAL",
    "OUTCOME",
    "QUESTIONS",
    "DECISIONS",
)

_ROW_ID_RE = re.compile(rf"^{ROW_ID_PATTERN}$")
_ROW_HEADING_RE = re.compile(
    rf"^\*\*({ROW_ID_PATTERN})\*\*(?:\s+(?:[—–-].*|\(.*\)))?$"
)


class ContractShapeError(ValueError):
    """The required contract fields or optional origin pair have invalid shape."""


def is_row_id(value: str) -> bool:
    return _ROW_ID_RE.fullmatch(value) is not None


def row_heading_id(line: str) -> str | None:
    """Return the id from ``**ID**`` with an optional dash/parenthesized title."""
    match = _ROW_HEADING_RE.fullmatch(line.strip())
    return match.group(1) if match else None


def contract_heading_id(
    lines: Sequence[str], marker_index: int, *, allow_blank_line: bool = True
) -> str | None:
    """Return the row heading bound to a ``contract: v3`` marker."""
    if marker_index > 0:
        row_id = row_heading_id(lines[marker_index - 1])
        if row_id is not None:
            return row_id
    if (
        allow_blank_line
        and marker_index > 1
        and not lines[marker_index - 1].strip()
    ):
        return row_heading_id(lines[marker_index - 2])
    return None


def parse_contract_fields(
    lines: Sequence[str], marker_index: int
) -> tuple[str, dict[str, str]]:
    """Read the required fields and optional structured origin pair."""
    # Contract parsing is identical for LF, CRLF and unterminated lines.
    if (
        marker_index >= len(lines)
        or lines[marker_index].rstrip() != CONTRACT_MARKER
    ):
        raise ContractShapeError("expected contract: v3 marker")
    values: dict[str, str] = {}

    def consume(expected: str, cursor: int) -> int:
        if cursor >= len(lines):
            raise ContractShapeError("incomplete contract: v3 block")
        line = lines[cursor].rstrip("\r\n")
        prefix = f"{expected}: "
        if not line.startswith(prefix):
            found = line.split(":", 1)[0]
            raise ContractShapeError(
                f"expected {expected} line, found {found or line!r}"
            )
        # Trailing whitespace on a contract line is not part of its value.
        values[expected] = line[len(prefix) :].rstrip()
        return cursor + 1

    cursor = marker_index + 1
    for expected in CONTRACT_FIELDS[:2]:
        cursor = consume(expected, cursor)
    for optional in ("adr", "follow_up"):
        if (
            cursor < len(lines)
            and lines[cursor].rstrip("\r\n").startswith(f"{optional}:")
        ):
            cursor = consume(optional, cursor)
    for expected in CONTRACT_FIELDS[2:]:
        cursor = consume(expected, cursor)
    # Re-emit the caller's own endings. A bare line gains one LF, matching
    # the historical unterminated-line block.
    block = "".join(
        line if line.endswith("\n") else f"{line}\n"
        for line in lines[marker_index:cursor]
    )
    return block, values


def select_contract(text: str, row_id: str) -> tuple[str, dict[str, str]]:
    """Exactly one marker, bound to the requested row; no alternate source."""
    lines = text.splitlines()
    markers = [i for i, line in enumerate(lines) if line.strip() == CONTRACT_MARKER]
    if len(markers) != 1:
        raise ContractShapeError(f"expected one contract: v3 block, found {len(markers)}")
    index = markers[0]
    if contract_heading_id(lines, index) != row_id:
        raise ContractShapeError(f"contract heading does not bind row {row_id}")
    return parse_contract_fields(lines, index)


_LENIENT_KEY_RE = re.compile(r"^([A-Z][A-Z_-]*)(?: \([^)]*\))?: ")
ORIGIN_PAIR = ("adr", "follow_up")


def contract_key_lines(lines: Sequence[str], marker_index: int) -> dict[str, int]:
    """Map each key line after a ``contract: v3`` marker to its first index.

    The lenient companion of ``parse_contract_fields`` for writers that must
    tolerate extra uppercase key lines (an ``EVIDENCE (...)`` line) and need the
    line index of a key. It accepts the same optional ``adr`` / ``follow_up``
    pair, only directly after ORIGIN, and ignores trailing whitespace.
    """
    keys: dict[str, int] = {}
    previous = None
    cursor = marker_index + 1
    while cursor < len(lines):
        line = lines[cursor].rstrip("\r\n")
        match = _LENIENT_KEY_RE.match(line)
        if match is not None:
            name = match[1]
        else:
            name = next(
                (key for key in ORIGIN_PAIR if line.startswith(f"{key}:")), None
            )
            after = {"adr": ("ORIGIN",), "follow_up": ("adr",)}.get(name or "")
            if name is None or previous not in after:
                break
        keys.setdefault(name, cursor)
        previous = name
        cursor += 1
    return keys
