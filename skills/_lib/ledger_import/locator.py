"""The ``also at`` locator: one grammar, written by the roadmap importer and
checked by ``row-item.sh ensure --source``, plus the one other form ensure takes.

An ``also at <locator>`` note on a row item names the roadmap file and the row
id it came from. The importer treats a row-source item as a roadmap ticket
only while it has no such note or one of them equals that ticket's locator, so
the text row-item writes must be exactly a text the importer can produce.

Grammar: ``<rel>#<ID>``, cut at the LAST ``#`` (an ID never holds one).

- ``<rel>`` is any text the importer's formatter can emit for a roadmap file.
  The importer keeps the file's path relative to the git top level verbatim, so
  interior whitespace, a backslash and a ``#`` inside ``<rel>`` are accepted.
  It must be a relative POSIX path that ends in ``.md``: no empty segment (so
  no leading ``/``), no ``.`` or ``..`` segment, and no colon (the importer
  cuts a source at its first colon, so it never writes one). It may not begin
  with whitespace or hold a control character, meaning a code point below 32
  or DEL (127): exactly the export reader's rule (``also_at_note_locator`` in
  ``skills/_lib/ledger/export.py``), which refuses an ``also at`` note whose
  locator is not equal to its stripped form or holds one, so the note could be
  written but never read back. C1 controls (U+0080 to U+009F) are accepted,
  because the reader accepts them. The rule is repeated here because this
  module stays standard-library only; a test pins the two rules together.
- ``<ID>`` matches ``LABEL_RE`` (row-item's label grammar) and does not start
  with ``rm-`` in any case, because ``rm-`` is a storage prefix, never a row id.

Ensure's ``--source`` takes exactly one of two forms (``parse_ensure_source``):
the locator above, or ``row:<ID>``: the literal text ``row``, one colon, then
the ID, nothing before or after. ``row:<ID>`` is the form ``scripts/launch-seat.sh``
passes (its two ``ensure`` calls write ``--source "row:$id"``), and the form
``ledger new --source`` records for a row item. The ID follows the same rules
as in the locator, and in both forms the caller compares it with ensure's
positional id. The prefix is exact: ``ROW:X``, ``row: X`` and ``row:X `` are not
the form.

This module imports only the standard library, so ``scripts/row_item.py`` can
load it without the ledger.
"""

from __future__ import annotations

import re

LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}")
LEGACY_PREFIX = "rm-"
ROW_SOURCE_PREFIX = "row:"


def also_at_locator_text(rel: str, row_id: str) -> str:
    """The locator text for a roadmap file ``rel`` and a bare row id."""
    return f"{rel}#{row_id}"


def parse_also_at_locator(text: str) -> tuple[str, str] | None:
    """``(rel, row_id)`` when ``text`` is a locator in the grammar above, else
    None. Nothing is normalized: a near miss is refused.

    The text is cut at its last ``#``, so a ``#`` in the file name stays in
    ``rel``. No ``#`` at all leaves a ``rel`` that does not end in ``.md``. A
    leading ``/`` is an empty first segment.
    """
    if not isinstance(text, str):
        return None
    rel, _, row_id = text.rpartition("#")
    if not rel.endswith(".md"):
        return None
    if ":" in rel:
        return None
    if rel[:1].isspace():
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in rel):
        return None
    if any(seg in ("", ".", "..") for seg in rel.split("/")):
        return None
    if not LABEL_RE.fullmatch(row_id) or row_id[: len(LEGACY_PREFIX)].lower() == LEGACY_PREFIX:
        return None
    return rel, row_id


def parse_ensure_source(text: str) -> tuple[str | None, str] | None:
    """``(rel, row_id)`` for a ``<rel>#<ID>`` locator, ``(None, row_id)`` for
    the ``row:<ID>`` form, else None. The two forms never overlap: a locator's
    ``rel`` holds no colon, and an ID holds no ``#``. Nothing is normalized.
    """
    if not isinstance(text, str):
        return None
    if text.startswith(ROW_SOURCE_PREFIX):
        row_id = text[len(ROW_SOURCE_PREFIX):]
        if not LABEL_RE.fullmatch(row_id) or row_id[: len(LEGACY_PREFIX)].lower() == LEGACY_PREFIX:
            return None
        return None, row_id
    return parse_also_at_locator(text)
