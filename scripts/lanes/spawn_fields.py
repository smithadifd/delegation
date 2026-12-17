"""Shared parsing for optional attribution fields in spawn ledger rows."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def split_trailing_attribution(
    fields: list[str], minimum_fields: int
) -> tuple[list[str], list[str], list[str]]:
    """Return core fields and non-empty parent/child values from a row suffix."""
    core = list(fields)
    parents: list[str] = []
    children: list[str] = []
    while len(core) > minimum_fields:
        field = core[-1].rstrip("\r\n")
        if field.startswith("parent="):
            value = field.removeprefix("parent=")
            if value:
                parents.append(value)
        elif field.startswith("child="):
            value = field.removeprefix("child=")
            if value:
                children.append(value)
        elif field in ("model_source=call", "note=deferred-expired") or field.startswith("retry="):
            pass
        else:
            break
        core.pop()
    parents.reverse()
    children.reverse()
    return core, parents, children
