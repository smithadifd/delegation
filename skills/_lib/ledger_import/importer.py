"""Selective import of live markdown items into ledger events.

``--plan`` prints the mapping and writes nothing. ``--apply`` appends events
with ``provenance_class=imported`` and a ``source`` locator, and emits one
pointer stub per item. Markdown files are never edited. Closed topics and
resolved asks are skipped.

A roadmap ticket also gets its spec: apply writes the row's title, Prompt,
Test, Size and Merge class through ``set_spec`` (the one writer of
``item.spec``) once the item exists, so a re-import of an unchanged row writes
nothing and a changed row appends the next version. ``--plan`` reports what
apply would write per ticket: the spec action, and each ``also at`` locator
note apply would add.

A roadmap ticket ``X`` is item ``rm-X`` when that exists (the earlier importer
made them), else item ``X``, else it is minted as ``X`` exactly as
``ledger new --type ticket --id X --source row:X`` would (creation key
``item.created:row:X``). The item that is this ticket also gets an
``also at <locator>`` note (its locator note); the importer never runs
``ledger claim`` on a row item, never changes its state and never links a pull
request to it.

A ticket's ``Depends on`` / ``Depends-on`` field is read for ids (SK9): each id
that resolves to a ledger item (``rm-X``, else ``X``, or an item minted by the
same plan) becomes one ``item.linked`` ``rel: blocks`` event on that gate item
naming the ticket, so ``ledger ready`` hides the ticket until the gate closes.
An id has the ticket-id shape (a digit, or a hyphen joining letter runs:
``DG2``, ``CI14a``, ``IMP-A``); a bare all-letter word (``CI``) is prose and
never a gate. Ids that
resolve to nothing, and prose words that name a ledger item, are listed in the
plan and in one ``item.note`` on the ticket; prose gives no link. Links are
only ever appended: an id dropped from the line leaves its link, and the plan
prints it as ``stale``.
"""
from __future__ import annotations

import fnmatch
import hashlib
import importlib.util
import re
import subprocess
import unicodedata
from bisect import bisect_right
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from functools import lru_cache
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from ledger.export import valid_source_locator
from ledger.schema import SCHEMAS, SPEC_KIND, SPEC_MERGE_CLASSES, SPEC_SIZES
from ledger.store import Event, IdempotencyConflict, Ledger
from ledger.verbs.spec import content_hash, set_spec
from ledger_import.locator import also_at_locator_text

PROVENANCE_CLASS = "imported"
CHANNEL = "imported"
ROADMAP_CHANNEL = "roadmap"
POINTER_STUB = "moved to ledger: {item_id}"
_NY_HEADING = re.compile(r"^### (NY-\d+)\s+[—–-]\s+(.*)$")
_KEY_LINE = re.compile(r"^-\s*key:\s*([A-Za-z0-9][A-Za-z0-9_-]*)\s*$")
_ASK_FIELD = re.compile(r"^- ([a-z][a-z ()-]*):\s*(.*)$")
_ASK_OPTION = re.compile(r"^  - ([A-Z]):\s*(\S.*)$")
_HELD_BULLET = re.compile(
    r"^\s*-\s+\*\*(.+?)\*\*\s+[—–-]\s+(.+?)(?:·\s*)?key:\s*([A-Za-z0-9][A-Za-z0-9_-]*)\s*$"
)
_STANDING_WORD = re.compile(r"\bstanding\b", re.IGNORECASE)
_MD_LINK = re.compile(r"^\s*-\s+\[([^\]]+)\]\(([^)]+)\)")
_STATUS_LINE = re.compile(r"^\*\*Status:\*\*\s*([A-Za-z]+)")
_H1 = re.compile(r"^#\s+(.+?)\s*$")
_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_SLUG = re.compile(r"[^A-Za-z0-9._-]+")
_SKIP_TOPIC_NAMES = frozenset({"readme.md", "template.md"})


@dataclass(frozen=True)
class PlannedEvent:
    kind: str
    payload: dict[str, Any]
    item_id: str | None
    idempotency_key: str


@dataclass(frozen=True)
class PlannedItem:
    origin: str
    item_id: str
    item_type: str
    title: str
    line: int
    source: str
    extra: str
    events: tuple[PlannedEvent, ...]
    fields: dict[str, str] = field(default_factory=dict)
    options: tuple[tuple[str, str], ...] = ()
    malformed_option: bool = False
    title_raw: str = ""
    body: str = ""
    relaxed_fields: bool = False
    # Roadmap tickets only: the spec content apply writes with ``set_spec``
    # (None when the row has no Prompt), the row locator written as the
    # spec's ``source_rev`` (the full ``<rel>:<line>@<marker>``, or the
    # compact ``:<line>@<marker>`` when the full form passes the ledger's
    # bound; the spec ``source`` is the stable ``<rel>#<ID>``), and why no
    # spec is written.
    spec: Mapping[str, Any] | None = None
    spec_source_rev: str | None = None
    spec_skip: str = ""
    # Roadmap tickets only: the row ids the ticket's Depends-on field names
    # (``rm-`` stripped, deduplicated, in text order), and whether the identity
    # check found the item under the ticket's id is another item (no link is
    # ever written onto it).
    depends: tuple[str, ...] = ()
    held: bool = False
    # Roadmap tickets only: the bare all-letter words the Depends-on field
    # holds (``CI``, ``ADR``), in text order. Prose, never a gate: apply names one
    # in the ticket's unresolved-ids note when it names a ledger item.
    depends_prose: tuple[str, ...] = ()


@dataclass
class Plan:
    items: list[PlannedItem] = field(default_factory=list)
    skipped_existing: list[PlannedItem] = field(default_factory=list)
    pending_events: list[PlannedEvent] = field(default_factory=list)
    stale_asks: list[dict[str, Any]] = field(default_factory=list)
    ambiguous: list[dict[str, str]] = field(default_factory=list)
    collision_items: dict[str, list[PlannedItem]] = field(default_factory=dict)
    # item_id -> {"version", "content_hash"} of the item's current spec.
    existing_specs: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Every ledger item id the plan was built against, and the import-made
    # ``blocks`` links: gated item id -> {gate item id: idempotency key}.
    existing_ids: frozenset[str] = frozenset()
    existing_depends: dict[str, dict[str, str]] = field(default_factory=dict)
    # Each item's notes under the ``row-item:also-at:`` key namespace, from
    # the item identities the plan was built against: item id -> {key: text}.
    existing_locator_notes: dict[str, dict[str, str]] = field(default_factory=dict)

    def counts(self) -> dict[str, int]:
        tallies: dict[str, int] = {}
        for item in self.items:
            tallies[item.origin] = tallies.get(item.origin, 0) + 1
        return tallies


@dataclass
class ApplyResult:
    items: list[PlannedItem]
    events: list[Event]
    appended: int
    existing: int
    stubs: list[str]
    # One row per roadmap ticket set_spec ran for: item_id, version, written
    # (False when the content was unchanged) and event_id.
    specs: list[dict[str, Any]] = field(default_factory=list)
    # Failures apply reports instead of retrying: an ``also at`` note whose
    # key holds other text. The preflight finds those before any write and
    # refuses the whole apply, which then writes nothing; a key planted
    # after the preflight rolls back that item's transaction (no item is
    # minted for it and no spec is written).
    errors: list[str] = field(default_factory=list)
    # Depends-on events apply appended, and the gates the plan resolved that
    # apply did not find (nothing is linked to a missing item).
    depends_written: int = 0
    depends_skipped: list[dict[str, str]] = field(default_factory=list)
    # The existing tickets as apply reports them, when that differs from
    # ``plan.skipped_existing``: a refused apply leaves the plan as planned
    # and reports a conflicted ticket here without its spec. None: the plan's.
    skipped_existing: list[PlannedItem] | None = None


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _digest_of(path: Path, data: bytes | None) -> str:
    """sha256 hex of ``data`` when the caller already holds the file's bytes,
    else of a fresh read of ``path``. A caller that read the file once passes
    its bytes so the digest never comes from a second read."""
    return hashlib.sha256(data).hexdigest() if data is not None else file_digest(path)


def _text_of(data: bytes) -> str:
    """``data`` decoded as ``Path.read_text(encoding="utf-8")`` reads it,
    universal newlines included."""
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


# The ledger's bound on a spec's ``source_rev``, read from the vendored schema
# so the importer follows the ledger instead of keeping a copy of the number.
SPEC_SOURCE_REV_MAX: int = int(SCHEMAS[(SPEC_KIND, 1)]["optional"]["source_rev"]["max_len"])


def _git_toplevel(path: Path) -> Path | None:
    cur = path.parent
    while True:
        if (cur / ".git").exists():
            return cur
        parent = cur.parent
        if parent == cur:
            return None
        cur = parent


def _git_head(repo: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    sha = proc.stdout.strip()
    if proc.returncode != 0 or not sha:
        return None
    return sha


def source_identity(path: Path, *, data: bytes | None = None) -> tuple[str, str]:
    """Return ``(relative_or_basename, sha)`` for a locator. ``data`` is the
    file's bytes when the caller has read them, so a digest comes from them."""
    resolved = path.resolve()
    repo = _git_toplevel(resolved)
    if repo is not None:
        try:
            rel = str(resolved.relative_to(repo))
        except ValueError:
            rel = resolved.name
        sha = _git_head(repo) or _digest_of(resolved, data)
        return rel, sha
    return resolved.name, _digest_of(resolved, data)


def source_locator(
    path: Path, line: int, *, identity: tuple[str, str] | None = None,
    data: bytes | None = None,
) -> str:
    """``<rel>:<line>@<sha>`` for a row. ``data`` is the file's bytes when the
    caller has read them: the cleanliness comparison and the re-anchoring then
    use those bytes and the file is not read again."""
    rel, sha = identity if identity is not None else source_identity(path, data=data)
    if line < 1:
        line = 1
    resolved = path.resolve()
    repo = _git_toplevel(resolved)
    if repo is not None:
        try:
            _rel = str(resolved.relative_to(repo))
        except ValueError:
            _rel = resolved.name
        committed_text = _committed_blob(repo, _rel)
        committed_bytes = _committed_blob_bytes(repo, _rel)
        if committed_text is None:
            # The file does not exist in HEAD (untracked, or added since
            # the last commit). Naming it at the repo's HEAD sha would
            # point at a commit where the file does not exist. Mark explicitly
            # so consumers know the locator is not exact.
            sha = "untracked"
        else:
            # Cleanliness is a byte comparison (a clean CRLF file is clean);
            # only a file that differs in bytes is re-anchored by content.
            committed_digest = hashlib.sha256(committed_bytes or b"").hexdigest()
            working_digest = _digest_of(resolved, data)
            if committed_digest != working_digest:
                # Working tree differs from HEAD: never emit ``<line>@<sha>``
                # where ``<line>`` indexes the dirty working tree. Re-anchor
                # the line to the committed blob by content-match, and mark
                # the sha as dirty when the match is not unique (a duplicate
                # working-tree line would point at the wrong blob line) or
                # when no match survives (e.g. a new line in the working tree).
                working_lines = (
                    _text_of(data) if data is not None
                    else resolved.read_text(encoding="utf-8")
                ).splitlines()
                target = working_lines[line - 1] if 0 < line <= len(working_lines) else None
                if target is not None:
                    blob_lines = committed_text.splitlines()
                    matches = [i for i, ln in enumerate(blob_lines) if ln == target]
                    if len(matches) == 1:
                        line = matches[0] + 1
                    else:
                        sha = f"{sha}+dirty"
                else:
                    sha = f"{sha}+dirty"
    return f"{rel}:{line}@{sha}"


def _committed_blob(repo: Path, rel: str) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "show", f"HEAD:{rel}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def _committed_blob_bytes(repo: Path, rel: str) -> bytes | None:
    """HEAD's blob for ``rel`` as raw bytes (no newline translation)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "show", f"HEAD:{rel}"],
            capture_output=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def valid_source(value: str) -> bool:
    return valid_source_locator(value)


def pointer_stub(item_id: str) -> str:
    return POINTER_STUB.format(item_id=item_id)


def clean_title(text: str) -> str:
    """The title an import records for a markdown cell or heading."""
    text = _BOLD.sub(r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def _slug(value: str, *, limit: int = 80) -> str:
    slug = _SLUG.sub("-", value).strip("-._")
    slug = re.sub(r"-{2,}", "-", slug)
    return (slug or "item")[:limit]


def _idempotency(rel: str, anchor: str, kind: str) -> str:
    return f"import:{rel}:{anchor}:{kind}"


def _created(
    *,
    item_id: str,
    item_type: str,
    title: str,
    status: str,
    source: str,
    rel: str,
    anchor: str,
) -> PlannedEvent:
    return PlannedEvent(
        kind="item.created",
        payload={
            "type": item_type,
            "title": title,
            "status": status,
            "source": source,
        },
        item_id=item_id,
        idempotency_key=_idempotency(rel, anchor, "item.created"),
    )


def item_created_event(
    *, item_id: str, item_type: str, title: str, source: str, rel: str, anchor: str
) -> PlannedEvent:
    """The open ``item.created`` an import of ``rel``'s ``anchor`` would append.

    Same key, payload and locator form as the importer, so another writer that
    creates an item from markdown converges with a later import of it.
    """
    return _created(item_id=item_id, item_type=item_type, title=title, status="open",
                    source=source, rel=rel, anchor=anchor)


def row_created_event(*, row_id: str, title: str) -> PlannedEvent:
    """The ``item.created`` that ``ledger new --type ticket --id <row_id>
    --title <title> --source row:<row_id>`` writes for a director-era row.

    Key ``item.created:row:<row_id>`` and payload ``{type, title, source}``
    with no ``status``, exactly what ``ledger/verbs/new.py`` builds for those
    arguments (the verb has no reusable payload builder, so this mirrors it;
    a test compares the two byte for byte). The row item is the one atomic
    point where this importer and ``row-item.sh ensure`` meet.
    """
    source = f"row:{row_id}"
    return PlannedEvent(
        kind="item.created",
        payload={"type": "ticket", "title": title, "source": source},
        item_id=row_id,
        idempotency_key=f"item.created:{source}",
    )


_KE_SAFE = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._@+-")


def key_encode(value: str) -> str:
    """Rule KE: every UTF-8 byte outside letters, digits and ``._@+-`` as
    ``%XX`` (upper-case hex), so an encoded component never holds a colon."""
    return "".join(
        char if char in _KE_SAFE else "".join(f"%{byte:02X}" for byte in char.encode("utf-8"))
        for char in value
    )


ALSO_AT_KEY_PREFIX = "row-item:also-at:"
ALSO_AT_TEXT_PREFIX = "also at "


def also_at_key(item_id: str, locator: str) -> str:
    """The idempotency key of the ``also at <locator>`` note on a row item."""
    digest = hashlib.sha256(locator.encode("utf-8")).hexdigest()[:12]
    return f"{ALSO_AT_KEY_PREFIX}{key_encode(item_id)}:{digest}"


def also_at_locators(notes: Iterable[tuple[str, str]]) -> list[str]:
    """The locators of an item's ``also at`` notes, from its ``(key, text)``
    note pairs: a note under the ``row-item:also-at:`` key namespace (the one
    this importer and ``row-item.sh ensure`` both write) whose text is
    ``also at <locator>``. Matched by text, never by attribution, so a note
    the helper wrote counts the same as one this importer wrote."""
    return [
        text[len(ALSO_AT_TEXT_PREFIX):]
        for key, text in notes
        if (key or "").startswith(ALSO_AT_KEY_PREFIX)
        and (text or "").startswith(ALSO_AT_TEXT_PREFIX)
    ]


def _note(*, item_id: str, text: str, source: str, rel: str, anchor: str) -> PlannedEvent:
    return PlannedEvent(
        kind="item.note",
        payload={"text": text, "source": source},
        item_id=item_id,
        idempotency_key=_idempotency(rel, anchor, "item.note"),
    )


def _linked(
    *, item_id: str, target: str, source: str, rel: str, anchor: str
) -> PlannedEvent:
    return PlannedEvent(
        kind="item.linked",
        payload={"rel": "item", "target": target, "source": source},
        item_id=item_id,
        idempotency_key=_idempotency(rel, anchor, "item.linked"),
    )


def _utterance(*, item_id: str, text: str, source: str, rel: str, anchor: str) -> PlannedEvent:
    return PlannedEvent(
        kind="utterance.captured",
        payload={"text": text, "source": source},
        item_id=item_id,
        idempotency_key=_idempotency(rel, anchor, "utterance.captured"),
    )




def _section_span(lines: Sequence[str], heading: str) -> tuple[int, int] | None:
    exact = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == heading]
    starts = exact or [i for i, line in enumerate(lines) if line.startswith(heading)]
    if not starts:
        return None
    start = starts[-1]
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")),
        len(lines),
    )
    return start, end


def needs_you_lines(text: str) -> list[str]:
    """Split needs-you text on ``\n`` only.

    Other characters ``str.splitlines`` treats as breaks (``\r``, U+2028,
    U+0085, form feeds) stay inside their line, so an entry body rebuilt from
    these lines is byte-exact. A text ending in ``\n`` yields a final empty
    line, which keeps that last newline in the body.
    """
    return text.split("\n")


def read_needs_you(path: Path) -> str:
    """Read needs-you text without newline translation (CRLF is kept)."""
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def _entry_body(lines: Sequence[str], start: int, end: int) -> str:
    """Return the exact text between an entry's heading and the next heading.

    ``lines`` come from ``needs_you_lines``. Blank lines at either edge are
    kept: the body is every byte of those lines, terminators included.
    """
    body = "\n".join(lines[start:end])
    if end < len(lines):
        body += "\n"
    return body


def _heading_text(line: str) -> str:
    """A heading line without its line terminator, and nothing else removed."""
    line = line[:-1] if line.endswith("\n") else line
    return line[:-1] if line.endswith("\r") else line


def _ny_entries(
    lines: Sequence[str], start: int, end: int
) -> Iterator[tuple[str, str, str, int, dict[str, str], tuple[tuple[str, str], ...], bool,
                    str, str]]:
    """Yield each ``### NY-`` entry in a section.

    The tuple ends with the heading title as written (``title_raw``, not
    stripped) and the entry's raw markdown body: the exact text between its
    heading and the next heading, so prose, nested lines and unmapped bullets
    survive. Pass lines from ``needs_you_lines`` for a byte-exact body.
    """
    i = start + 1
    while i < end:
        match = _NY_HEADING.match(lines[i].rstrip("\r\n"))
        if match is None:
            i += 1
            continue
        ny_id, title = match.group(1), clean_title(match.group(2))
        raw_match = _NY_HEADING.match(_heading_text(lines[i]))
        title_raw = raw_match.group(2) if raw_match is not None else match.group(2)
        key = ""
        fields: dict[str, str] = {}
        options: list[tuple[str, str]] = []
        in_options = False
        malformed_option = False
        block_end = next(
            (
                j
                for j in range(i + 1, end)
                if lines[j].startswith("### ") or lines[j].startswith("## ")
            ),
            end,
        )
        for j in range(i + 1, block_end):
            km = _KEY_LINE.match(lines[j].strip())
            if km:
                key = km.group(1)
            field_match = _ASK_FIELD.match(lines[j])
            if field_match:
                name, value = field_match.groups()
                fields[name] = value.strip()
                in_options = name == "options"
            elif in_options:
                option_match = _ASK_OPTION.match(lines[j])
                if option_match:
                    options.append((option_match.group(1), option_match.group(2).strip()))
                elif lines[j].lstrip().startswith("-"):
                    malformed_option = True
                elif lines[j].strip():
                    in_options = False
        yield (ny_id, title, key, i + 1, fields, tuple(options), malformed_option,
               title_raw, _entry_body(lines, i + 1, block_end))
        i = block_end


def collect_asks(path: Path, text: str, *, include_resolved: bool = False) -> list[PlannedItem]:
    lines = needs_you_lines(text)
    identity = source_identity(path)
    rel = identity[0]
    items: list[PlannedItem] = []

    def add(
        *,
        origin: str,
        item_id: str,
        title: str,
        status: str,
        line: int,
        key: str,
        anchor: str,
        fields: dict[str, str] | None = None,
        options: tuple[tuple[str, str], ...] = (),
        malformed_option: bool = False,
        title_raw: str = "",
        body: str = "",
    ) -> None:
        source = source_locator(path, line, identity=identity)
        events = [
            _created(
                item_id=item_id,
                item_type="decision",
                title=title,
                status=status,
                source=source,
                rel=rel,
                anchor=anchor,
            )
        ]
        extra = ""
        if key:
            extra = f"key:{key}"
            events.append(
                _note(
                    item_id=item_id,
                    text=f"key: {key}",
                    source=source,
                    rel=rel,
                    anchor=anchor,
                )
            )
        items.append(PlannedItem(
            origin=origin,
            item_id=item_id,
            item_type="decision",
            title=title,
            line=line,
            source=source,
            extra=extra,
            events=tuple(events),
            fields=fields or {},
            options=options,
            malformed_option=malformed_option,
            title_raw=title_raw,
            body=body,
        ))

    open_span = _section_span(lines, "## Open asks")
    if open_span is not None:
        for (ny_id, title, key, line, fields, options, malformed_option,
             title_raw, body) in _ny_entries(
            lines, open_span[0], open_span[1]
        ):
            if not title:
                continue
            anchor = key or ny_id
            add(
                origin="needs_you_open",
                item_id=ny_id,
                title=title,
                status="open",
                line=line,
                key=key,
                anchor=anchor,
                fields=fields,
                options=options,
                malformed_option=malformed_option,
                title_raw=title_raw,
                body=body,
            )

    held_span = _section_span(lines, "## Held by Andrew")
    if held_span is not None:
        start, end = held_span
        for (ny_id, title, key, line, fields, options, malformed_option,
             title_raw, body) in _ny_entries(
            lines, start, end
        ):
            if not title:
                continue
            anchor = key or ny_id
            add(
                origin="needs_you_held",
                item_id=ny_id,
                title=title,
                status="blocked",
                line=line,
                key=key,
                anchor=anchor,
                fields=fields,
                options=options,
                malformed_option=malformed_option,
                title_raw=title_raw,
                body=body,
            )
        for i in range(start + 1, end):
            match = _HELD_BULLET.match(lines[i].rstrip("\r\n"))
            if match is None:
                continue
            label, title, key = match.group(1), clean_title(match.group(2)), match.group(3)
            title = title.split("·")[0].strip() or clean_title(label)
            if not title or not key or any(item.extra == f"key:{key}" for item in items):
                continue
            add(
                origin="needs_you_held",
                item_id=f"ny-{_slug(key)}",
                title=title,
                status="blocked",
                line=i + 1,
                key=key,
                anchor=key,
            )
    if include_resolved:
        resolved_span = _section_span(lines, "## Resolved")
        if resolved_span is not None:
            for (ny_id, title, key, line, fields, options, malformed_option,
             title_raw, body) in _ny_entries(
                lines, resolved_span[0], resolved_span[1]
            ):
                if title:
                    add(
                        origin="needs_you_resolved",
                        item_id=ny_id,
                        title=title,
                        status="closed",
                        line=line,
                        key=key,
                        anchor=key or ny_id,
                        fields=fields,
                        options=options,
                        malformed_option=malformed_option,
                        title_raw=title_raw,
                        body=body,
                    )
    return items


def collect_elections(path: Path, text: str) -> list[PlannedItem]:
    lines = text.splitlines()
    identity = source_identity(path)
    rel = identity[0]
    items: list[PlannedItem] = []
    seen: set[str] = set()
    for i, line in enumerate(lines):
        match = _MD_LINK.match(line.rstrip("\r\n"))
        if match is None:
            continue
        title, target = match.group(1), match.group(2)
        if _STANDING_WORD.search(title) is None:
            continue
        stem = Path(target).stem
        anchor = _slug(stem or title)
        if not anchor or anchor in seen:
            continue
        seen.add(anchor)
        item_id = f"el-{anchor}"
        source = source_locator(path, i + 1, identity=identity)
        clean = clean_title(title)
        items.append(
            PlannedItem(
                origin="standing_election",
                item_id=item_id,
                item_type="decision",
                title=clean,
                line=i + 1,
                source=source,
                extra="",
                events=(
                    _created(
                        item_id=item_id,
                        item_type="decision",
                        title=clean,
                        status="closed",
                        source=source,
                        rel=rel,
                        anchor=anchor,
                    ),
                    _utterance(
                        item_id=item_id,
                        text=clean,
                        source=source,
                        rel=rel,
                        anchor=anchor,
                    ),
                ),
            )
        )
    return items


def _topic_status(text: str) -> str:
    for line in text.splitlines()[:40]:
        match = _STATUS_LINE.match(line.strip())
        if match:
            return match.group(1).lower()
    return "open"


def _topic_title(text: str, fallback: str) -> str:
    for line in text.splitlines()[:20]:
        match = _H1.match(line.rstrip("\r\n"))
        if match:
            return clean_title(match.group(1))
    return fallback


def collect_topics(directory: Path) -> list[PlannedItem]:
    items: list[PlannedItem] = []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".md":
            continue
        if path.name.lower() in _SKIP_TOPIC_NAMES:
            continue
        text = path.read_text(encoding="utf-8")
        if _topic_status(text) == "closed":
            continue
        identity = source_identity(path)
        rel = identity[0]
        title = _topic_title(text, path.stem)
        if not title:
            continue
        line = 1
        for i, raw in enumerate(text.splitlines()):
            if _H1.match(raw.rstrip("\r\n")) or _STATUS_LINE.match(raw.strip()):
                line = i + 1
                break
        anchor = _slug(path.stem)
        item_id = f"top-{anchor}"
        source = source_locator(path, line, identity=identity)
        items.append(
            PlannedItem(
                origin="topic",
                item_id=item_id,
                item_type="topic",
                title=title,
                line=line,
                source=source,
                extra="",
                events=(
                    _created(
                        item_id=item_id,
                        item_type="topic",
                        title=title,
                        status="open",
                        source=source,
                        rel=rel,
                        anchor=anchor,
                    ),
                ),
            )
        )
    return items


class RoadmapParserUnsetError(RuntimeError):
    """The caller did not supply the roadmap parser path."""


@lru_cache(maxsize=None)
def _load_roadmap_parser(path: Path):
    spec = importlib.util.spec_from_file_location("roadmap_to_notion_parser", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load roadmap parser: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _roadmap_parser(path: Path | str | None):
    """Load the caller-supplied ticket-board parser without importing its network paths."""
    if path is None:
        raise RoadmapParserUnsetError("roadmap parser path not supplied by the caller")
    return _load_roadmap_parser(Path(path))


DEFAULT_ROADMAP_EXCLUDES = ("wave-current.md", "last-stretch.md", "needs-you.md")


# --- the roadmap document model ---------------------------------------------
#
# ``scan_roadmap`` reads one roadmap file once and returns a ``RoadmapDoc``.
# Every fence, heading, section, body bound, completion and field decision
# below reads that model; nothing re-scans the raw text. The ticket-board parser is
# no longer asked for ticket blocks.

# G1: uppercase-led segments joined by single hyphens, each segment optionally
# ending in one lowercase letter (``SL12a``, ``CSF3-9-H1``, ``RECONCILE-OUTSIDE-PATH``).
_ID_PATTERN = r"[A-Z][A-Z0-9]*[a-z]?(?:-[A-Z0-9]+[a-z]?)*"
_ROADMAP_ID = re.compile(rf"^{_ID_PATTERN}$")
_ID_SEPARATOR = r"(?::\s+|\s+[—–-]\s+)"
_LEAD_WORD = r"(?:\[[^\]]+\]|[a-z]+(?:-[a-z]+)*)\s+"
# ``ID``, ``ID: title`` or ``ID - title`` (em dash, en dash or hyphen).
_BARE_FORM = re.compile(rf"^(?P<id>{_ID_PATTERN})(?:{_ID_SEPARATOR}(?P<title>\S.*))?$")
# The same with one lead word (``[tag]`` or a lowercase slug) before the id.
_LEAD_FORM = re.compile(
    rf"^(?P<lead>{_LEAD_WORD})?(?P<id>{_ID_PATTERN})(?:{_ID_SEPARATOR}(?P<title>\S.*))?$"
)
_LOOSE_ID_FORM = re.compile(
    rf"^(?P<token>[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*){_ID_SEPARATOR}\S"
)
_ID_THEN_WORD = re.compile(rf"^{_ID_PATTERN}\s+\S")
_TICKET_PREFIX = re.compile(r"^ticket:(?P<tail>.*)$", re.IGNORECASE)
# F1/F2: the ``ledger ticket`` view's fence line (export.py ``_FENCE``).
# F1 allows spaces of indent only: a tab-indented run is not a fence.
_FENCE_LINE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_ATX_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
# Case-sensitive on purpose: house style marks completion in capitals. One
# list governs every completion rule: ``_DONE`` and the Status-line value.
_DONE_WORDS = ("DONE", "COMPLETE", "COMPLETED", "ARCHIVED")
_DONE = re.compile(rf"\b({'|'.join(_DONE_WORDS)})\b")
_WAVE_DONE_WORDS = re.compile(r"\b(WAVE|ALL TICKETS|ALL)\b.*\b(DONE|COMPLETE)", re.IGNORECASE)
_COMPLETE_WORD = re.compile(r"COMPLETE\b", re.IGNORECASE)
_DONE_BULLET = re.compile(r"^\s*[-*]\s+(?:\*\*)?DONE\b")
# A ticket block's Status line: a column-0 ``-`` or ``*`` bullet whose label is
# ``Status:``, ``**Status:**`` or ``**Status <date>[ <time>[<zone>]]:**`` (or a
# time alone). ``<zone>`` follows the time directly or after exactly one space
# (U+0020; never a tab or two spaces) and is ``Z``, ``UTC``, an uppercase US
# zone abbreviation, or a numeric offset ``+HH:MM`` / ``+HHMM`` (either sign)
# with HH 00 to 14 and MM 00 to 59. Any other label (a parenthesised date,
# ``Status note:``, a lowercase ``status:`` or zone, a zone with no time, a tab
# before the zone, an out-of-range offset) is not a Status line.
_TICKET_STATUS_ZONE = (
    r"(?: ?(?:Z|UTC|ET|EST|EDT|CT|CST|CDT|MT|MST|MDT|PT|PST|PDT"
    r"|[+-](?:0\d|1[0-4]):?[0-5]\d))"
)
_TICKET_STATUS_TIME = rf"\d{{1,2}}:\d{{2}}(?::\d{{2}})?{_TICKET_STATUS_ZONE}?"
_TICKET_STATUS_STAMP = (
    rf"(?:\d{{4}}-\d{{2}}-\d{{2}}(?:[ T]{_TICKET_STATUS_TIME})?|{_TICKET_STATUS_TIME})"
)
_TICKET_STATUS_LINE = re.compile(
    rf"^[-*] +(?:Status:|\*\*Status:\*\*|\*\*Status {_TICKET_STATUS_STAMP}:\*\*)(?P<value>.*)$"
)
# The value of a done Status line: it starts with a ``_DONE_WORDS`` word,
# case-sensitive like ``_DONE``.
_TICKET_STATUS_DONE_VALUE = re.compile(rf"^\s*(?:\*\*)?(?:{'|'.join(_DONE_WORDS)})\b")
# A done value that goes on to say part of the work is still open (any case,
# after the completion word): the ticket imports open and the plan lists it as
# ambiguous, so it is never dropped without a trace.
_TICKET_STATUS_PARTLY_OPEN = re.compile(
    r"\b(?:still\s+open|remains?\s+open|remaining|pending"
    r"|part\s+\d+\s+(?:is\s+|still\s+)?open)\b",
    re.IGNORECASE,
)
# What ``_body_done_rule`` returns: the B4 rules that close a block, and the
# partly-done Status value that leaves it open.
_BODY_DONE_RULES = frozenset({"quote", "bullet", "status"})
_STATUS_PARTLY_DONE = "partly-done"


def accept_id(value: str, *, prefixed: bool) -> bool:
    """G1-G4: whether ``value`` is a roadmap ticket id.

    A ``Ticket:`` heading accepts a digitless id; a bare heading or a table ID
    cell needs at least one digit. ``RM-`` is reserved (G4): such an id is
    accepted by the grammar but never read as a roadmap id.
    """
    if _ROADMAP_ID.fullmatch(value) is None or value.startswith("RM-"):
        return False
    return prefixed or any(char.isdigit() for char in value)


# SK9: the field names a ticket's gates. A token is an id (``_ID_PATTERN``)
# that stands alone: no letter, digit, ``_``, ``.``, ``/``, ``\\`` or ``-`` before
# it and no letter, digit, ``_``, ``/``, ``\\``, ``-<alnum>`` or ``.<alnum>``
# after it, so a path or file name never yields a token (a durable link is
# never retracted). "Letter" and "digit" mean any Unicode letter or digit, not
# only ASCII: ``caféDG1``, ``DG1é``, ``DG1-é1`` and ``DG1.é1`` name nothing
# (``\w`` is Unicode-aware for a ``str`` pattern; ``[^\W_]`` is a letter or
# digit without the underscore). A combining mark (any Unicode category ``M*``)
# touching the id also blocks it, because a decomposed ``café`` (``e`` plus
# U+0301) is the same word as the precomposed one: a mark right before the id,
# right after it, or after the ``-`` or ``.`` that follows it. ``re`` cannot
# match categories, so ``depends_ids`` checks those neighbours with
# ``unicodedata`` after the match and drops the match; the scan goes on, so a
# later valid token on the same line is still found. A leading ``rm-`` is
# consumed: ``rm-X`` and ``X`` are one token. ``RM-`` ids (G4) and merge
# classes (``MC-2``) are never gates.
#
# IMP-DEPENDS-PROSE-WORD1: a token is a gate id only in the ticket-id shape
# ``_DEPENDS_ID``: letters, then letters, digits or hyphens holding a digit or
# a hyphen that joins two runs (``DG2``, ``CI14a``, ``NY-266``, ``IMP-A``,
# ``TRAIN-F``). A bare all-letter token (``CI``, ``LS``, ``ADR``, ``It``) is
# a prose word (``none yet; the CI fix first``) and never a gate, because a
# link is never retracted; apply names it in the ticket's unresolved-ids note
# when it names a ledger item. The grammar has no explicit id-list form, so
# the shape is the whole rule.
_DEPENDS_FIELDS = ("depends on", "depends-on")
_DEPENDS_TOKEN = re.compile(
    rf"(?<![\w./\\-])(?:rm-)?(?P<id>{_ID_PATTERN})"
    r"(?![\w/\\]|-[^\W_]|\.[^\W_])"
)
_DEPENDS_ID = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[0-9]|-[A-Za-z0-9])[A-Za-z0-9-]*")
_MERGE_CLASS_ID = re.compile(r"MC-[0-9]+")


def _is_mark(text: str, index: int) -> bool:
    """Whether ``text[index]`` exists and is a combining mark (category M*)."""
    return 0 <= index < len(text) and unicodedata.category(text[index]).startswith("M")


def _mark_touches(text: str, match: re.Match[str]) -> bool:
    """A combining mark right before the match, right after it, or after the
    ``-`` or ``.`` that follows it (fail closed: it is part of a longer word)."""
    start, end = match.span()
    if _is_mark(text, start - 1) or _is_mark(text, end):
        return True
    return text[end:end + 1] in ("-", ".") and _is_mark(text, end + 1)


def _depends_tokens(text: str) -> list[str]:
    """Every token a Depends-on field's text holds: ``rm-`` stripped,
    deduplicated, in text order; ``RM-`` ids, merge classes and a token a
    combining mark touches are dropped."""
    found: list[str] = []
    for match in _DEPENDS_TOKEN.finditer(text):
        token = match.group("id")
        if token.startswith("RM-") or _MERGE_CLASS_ID.fullmatch(token):
            continue
        if _mark_touches(text, match):
            continue
        if token not in found:
            found.append(token)
    return found


def depends_ids(text: str) -> tuple[str, ...]:
    """The row ids a Depends-on field's text names: the tokens in the
    ticket-id shape (``_DEPENDS_ID``), ``rm-`` stripped, deduplicated, in text
    order. Prose names none: a bare all-letter word is never an id."""
    return tuple(token for token in _depends_tokens(text) if _DEPENDS_ID.fullmatch(token))


def depends_prose(text: str) -> tuple[str, ...]:
    """The bare all-letter tokens of a Depends-on field's text (``CI``,
    ``ADR``), in text order: prose words, never gates."""
    return tuple(
        token for token in _depends_tokens(text) if not _DEPENDS_ID.fullmatch(token))


@dataclass(frozen=True)
class DocLine:
    """One line of the model (§ 1.1)."""

    text: str
    fenced: bool
    heading: tuple[int, str] | None
    in_tickets: bool


@dataclass(frozen=True)
class TicketCandidate:
    """A heading that may mint a ticket (B1)."""

    kind: str  # prefixed | prefixed_lead | prefixed_no_id | bare
    stable_id: str  # "" when the heading carries no accepted id
    title: str
    heading_text: str  # the text after ``Ticket:``, or the bare heading text
    source_line: int  # 1-based
    prefixed: bool
    heading_done: bool
    body_start: int  # 0-based index of the first body line
    body_end: int  # exclusive


@dataclass(frozen=True)
class Refusal:
    """A heading shape the model refuses by name (H5)."""

    source_line: int
    reason: str
    text: str
    reported: bool = False  # True: the plan prints it as an ambiguous line


@dataclass
class RoadmapDoc:
    lines: list[DocLine]
    candidates: list[TicketCandidate]
    refusals: list[Refusal]
    unclosed_fence_line: int | None  # 1-based line of the unclosed opener
    wave_done: bool
    section_above: list[str]  # per line: nearest unfenced heading of level <= 2 above it

    def body(self, candidate: TicketCandidate) -> list[DocLine]:
        return self.lines[candidate.body_start:candidate.body_end]

    def body_text(self, candidate: TicketCandidate) -> list[str]:
        return [line.text for line in self.body(candidate)]

    def unfenced_text(self) -> str:
        """The file with every fenced line blanked, line numbers kept: what a
        raw-text parser may read, so a fenced heading or row never reaches it."""
        return "\n".join("" if line.fenced else line.text for line in self.lines)

    def is_fenced(self, source_line: int) -> bool:
        """Whether 1-based ``source_line`` is a fence delimiter or inside a fence."""
        return 0 < source_line <= len(self.lines) and self.lines[source_line - 1].fenced


def _classify_heading(rest: str, *, in_tickets: bool) -> tuple[str, str, str, str, Refusal | None]:
    """Decide a level-3 heading's kind from its text (H1-H5).

    Returns ``(kind, stable_id, title, heading_text, refusal)``. ``kind`` is
    ``""`` when the heading is not a ticket; ``refusal`` names why a heading
    shaped like a ticket was refused (its ``source_line`` is filled by the
    caller).
    """
    prefix = _TICKET_PREFIX.match(rest)
    if prefix is not None:
        tail = prefix.group("tail").strip()
        match = _LEAD_FORM.fullmatch(tail)
        if match is not None and accept_id(match.group("id"), prefixed=True):
            kind = "prefixed_lead" if match.group("lead") else "prefixed"
            return kind, match.group("id"), match.group("title") or match.group("id"), tail, None
        return "prefixed_no_id", "", tail, tail, None
    bare = _BARE_FORM.fullmatch(rest)
    if bare is not None:
        ident = bare.group("id")
        if not in_tickets:
            if accept_id(ident, prefixed=False):
                return "", "", "", rest, Refusal(0, "bare_heading_outside_tickets", rest)
            return "", "", "", rest, None
        if ident.startswith("RM-"):
            return "", "", "", rest, Refusal(0, "reserved_rm_prefix", rest)
        if not accept_id(ident, prefixed=False):
            return "", "", "", rest, Refusal(0, "bare_id_needs_digit", rest, reported=True)
        return "bare", ident, bare.group("title") or ident, rest, None
    if not in_tickets:
        return "", "", "", rest, None
    lead = _LEAD_FORM.fullmatch(rest)
    if lead is not None and lead.group("lead"):
        return "", "", "", rest, Refusal(0, "bare_heading_has_prefix", rest)
    loose = _LOOSE_ID_FORM.match(rest)
    if loose is not None and _ROADMAP_ID.fullmatch(loose.group("token").upper()):
        return "", "", "", rest, Refusal(0, "id_not_uppercase", rest)
    if _ID_THEN_WORD.match(rest):
        return "", "", "", rest, Refusal(0, "missing_separator", rest)
    return "", "", "", rest, Refusal(0, "not_a_ticket_heading", rest)


def scan_roadmap(text: str) -> RoadmapDoc:
    """Build the document model of one roadmap file (§ 1).

    Lines split on the newline only (the parser's own line model), so later
    tickets keep their ``source_line`` past U+2028 and similar separators.
    """
    raw = text.split("\n")
    fenced = [False] * len(raw)
    open_run: str | None = None
    open_index = -1
    for index, line in enumerate(raw):
        match = _FENCE_LINE.match(line.rstrip("\r"))
        if match is not None and match.group(1)[0] == "`" and "`" in match.group(2):
            match = None  # F2: a backtick fence's info string holds no backtick
        if match is not None:
            run, rest = match.group(1), match.group(2)
            if open_run is None:
                open_run, open_index = run, index
            elif run[0] == open_run[0] and len(run) >= len(open_run) and not rest.strip():
                open_run = None
            fenced[index] = True
        else:
            fenced[index] = open_run is not None
    unclosed = open_index + 1 if open_run is not None else None

    headings: list[tuple[int, str] | None] = []
    in_tickets: list[bool] = []
    section_above: list[str] = []
    inside = False
    section = ""
    for index, line in enumerate(raw):
        heading = None
        if not fenced[index]:
            match = _ATX_HEADING.match(line.rstrip("\r"))
            if match is not None:
                heading = (len(match.group(1)), match.group(2).strip())
        headings.append(heading)
        section_above.append(section)
        if heading is not None and heading[0] <= 2:
            inside = heading[0] == 2 and heading[1] == "Tickets"
            section = heading[1]
        in_tickets.append(inside)
    lines = [
        DocLine(raw[i], fenced[i], headings[i], in_tickets[i]) for i in range(len(raw))
    ]

    # S3: the header region ends at the first unfenced level-3 heading.
    header_end = next(
        (i for i, heading in enumerate(headings) if heading is not None and heading[0] == 3),
        len(raw),
    )
    wave_done = False
    for index in range(header_end):
        line = raw[index]
        if fenced[index] or not line.lstrip().startswith(">") or not _DONE.search(line):
            continue
        if _WAVE_DONE_WORDS.search(line) or _COMPLETE_WORD.search(line):
            wave_done = True
            break

    # B2: a body ends at the next unfenced heading of level <= 3.
    bounds = [
        i for i, heading in enumerate(headings) if heading is not None and heading[0] <= 3
    ]
    candidates: list[TicketCandidate] = []
    refusals: list[Refusal] = []
    for index, heading in enumerate(headings):
        if heading is None or heading[0] != 3:
            continue
        kind, stable_id, title, heading_text, refusal = _classify_heading(
            heading[1], in_tickets=in_tickets[index])
        if refusal is not None:
            refusals.append(replace(refusal, source_line=index + 1))
        if not kind:
            continue
        after = bisect_right(bounds, index)
        end = bounds[after] if after < len(bounds) else len(raw)
        candidates.append(TicketCandidate(
            kind=kind, stable_id=stable_id, title=title, heading_text=heading_text,
            source_line=index + 1, prefixed=kind != "bare",
            heading_done=bool(_DONE.search(heading[1])),
            body_start=index + 1, body_end=end,
        ))
    return RoadmapDoc(
        lines=lines, candidates=candidates, refusals=refusals,
        unclosed_fence_line=unclosed, wave_done=wave_done, section_above=section_above,
    )


def _body_done(body: Sequence[DocLine]) -> bool:
    """B4: a ``>`` quote naming a completion word, a ``- DONE`` bullet, or a
    last Status line whose value starts with a ``_DONE_WORDS`` word and does
    not go on to say part of the work is still open, on an unfenced line of
    the body. ``_body_done_rule`` names which rule matched."""
    return _body_done_rule(body) in _BODY_DONE_RULES


def _status_value_rule(value: str) -> str:
    """``status`` for a done Status value, ``partly-done`` for a done value
    whose text after the completion word says part of the work is still open
    (``_TICKET_STATUS_PARTLY_OPEN``), else ``""``."""
    done = _TICKET_STATUS_DONE_VALUE.match(value)
    if done is None:
        return ""
    if _TICKET_STATUS_PARTLY_OPEN.search(value[done.end():]):
        return _STATUS_PARTLY_DONE
    return "status"


def _body_done_rule(body: Sequence[DocLine]) -> str:
    """Which B4 rule closes the block: ``quote``, ``bullet`` or ``status``
    (all in ``_BODY_DONE_RULES``); ``partly-done`` when the last Status line's
    value is done but says part of the work is still open (the block stays
    open); ``""`` when nothing closes it.

    The Status rule reads the last unfenced Status line only (``_TICKET_STATUS_LINE``
    gives the grammar), so a later non-done Status line wins over an earlier
    DONE one. A block with no Status line is judged by the other two rules
    alone.
    """
    status_rule = ""
    for line in body:
        if line.fenced:
            continue
        if line.text.lstrip().startswith(">") and _DONE.search(line.text):
            return "quote"
        if _DONE_BULLET.match(line.text):
            return "bullet"
        status = _TICKET_STATUS_LINE.match(line.text)
        if status is not None:
            status_rule = _status_value_rule(status.group("value"))
    return status_rule


# Field names that end a joined (`` · ``) value.
_SPEC_FIELD_NAMES = frozenset({"ai-able", "target repo", "size", "prompt", "test", "merge class"})
# A nested bullet whose first part names one of these opens that field, as a
# bullet at any indent did before IMP-F3 (``  - Test: ...`` under a Prompt).
_NESTED_FIELD_NAMES = _SPEC_FIELD_NAMES | frozenset(_DEPENDS_FIELDS)
_SPEC_JOIN = " · "
_SPEC_BULLET = re.compile(r"^\s*[-*]\s+(?P<rest>.*)$")
_SPEC_FIELD = re.compile(
    r"^(?:\*\*(?P<bold>[A-Za-z][A-Za-z /-]+?):\*\*|\*\*(?P<outer>[A-Za-z][A-Za-z /-]+?)\*\*:"
    r"|(?P<plain>[A-Za-z][A-Za-z /-]+?):)\s*(?P<value>.*)$"
)
# Inside another field's value (or a bullet that names no field), a Merge
# class label opens the text or follows the end of a sentence
# (``AI-able: yes. Merge class: MC-2``).
_MERGE_CLASS_LABEL = re.compile(
    r"(?:^|\s·\s|[.;,]\s+)"
    r"(?:\*\*merge class:\*\*|\*\*merge class\*\*:|merge class:)\s*(?P<text>.*)$",
    re.IGNORECASE,
)
# A numeric continuation (``MC-2.5``) is not the class ``MC-2``.
_MERGE_CLASS_NAME = re.compile(r"\bMC-([0-9]+)\b(?!\.[0-9])")


@dataclass
class Fields:
    """The one field reader's result (P1-P4).

    ``segments`` holds each segment's whole value. ``pieces`` holds the same
    segments cut where a nested bullet starts: the segment's own text first,
    then one piece per bullet nested under it (with the lines that continue
    it), so a Merge class label that opens a nested bullet is still seen.
    """

    segments: list[tuple[str | None, str]]
    relaxed: bool
    pieces: list[tuple[str | None, tuple[str, ...]]] = field(default_factory=list)

    def last(self, name: str) -> str | None:
        """The value of the last ``name`` segment; None when absent or empty."""
        value = ""
        for field_name, text in self.segments:
            if field_name == name:
                value = text
        return value or None

    def joined(self, *names: str) -> str:
        """Every ``names`` segment's value, in order, space-joined (a repeated
        field is a union, not last-wins)."""
        return " ".join(text for field_name, text in self.segments
                        if field_name in names and text)


def _spec_field_name(text: str) -> str | None:
    match = _SPEC_FIELD.match(text)
    if match is None:
        return None
    return (match.group("bold") or match.group("outer") or match.group("plain")).strip().lower()


def _indent(line: str) -> int:
    """The width of ``line``'s leading whitespace (a tab counts as one)."""
    return len(line) - len(line.lstrip())


def read_fields(body: Sequence[str], fenced: Sequence[bool] | None = None) -> Fields:
    """The body's bullets as ``(field name, value)`` segments, in order (P1-P4).

    One pass reads each bullet once. Its first part names its field (None when
    it names none). A joined (`` · ``) part starts the next segment only when
    it names a field in ``_SPEC_FIELD_NAMES``; any other part stays in the
    current value. Wrapped lines continue the current field up to a blank
    line, a bullet that is not nested under it, a heading or a ``>`` quote. A
    fenced line continues the current field verbatim and never resets it
    (P2); a fence that opens when no field is current is prose.

    IMP-F3: a field bullet opens a field, and a bullet belongs to that field
    while its indent is greater than the indent of the field bullet that
    opened it (compared with that bullet's indent, not "has leading
    whitespace"). Such a nested bullet is that field's text (its marker
    dropped), never a segment of its own, and the lines after a nested
    sub-list still continue the field. Two exceptions keep the earlier
    reading: a nested bullet whose first part names a known field
    (``_NESTED_FIELD_NAMES``: ``  - Test: ...`` or ``  - Merge class: ...``
    under a Prompt) opens that field, and a bullet under a bullet that names no
    field is its own segment. A bullet at the field bullet's indent or
    shallower starts the next segment.
    """
    # Each segment is [name, pieces]: pieces[0] is the bullet's own text,
    # each later piece one nested bullet's.
    segments: list[list[Any]] = []
    current: list[Any] | None = None
    # The indent of the field bullet that opened ``current``; None when no
    # field is current (none open, or a bullet that names no field).
    field_indent: int | None = None
    relaxed = False
    for index, raw in enumerate(body):
        line = raw.rstrip("\r")
        if fenced is not None and fenced[index]:
            if current is not None:
                current[1][-1] = f"{current[1][-1]}\n{line}"
            continue
        bullet = _SPEC_BULLET.match(line)
        if bullet is None:
            if not line.strip() or line.lstrip().startswith(("#", ">")):
                current = None
                field_indent = None
            elif current is not None:
                current[1][-1] = f"{current[1][-1]} {line.strip()}"
            continue
        if (current is not None and field_indent is not None
                and _indent(line) > field_indent
                and _spec_field_name(bullet.group("rest").split(_SPEC_JOIN)[0])
                not in _NESTED_FIELD_NAMES):
            current[1].append(bullet.group("rest"))
            continue
        parts = bullet.group("rest").split(_SPEC_JOIN)
        first = _SPEC_FIELD.match(parts[0])
        if first is not None:
            current = [_spec_field_name(parts[0]), [first.group("value")]]
            field_indent = _indent(line)
            if first.group("bold") or first.group("outer"):
                relaxed = True
        else:
            current = [None, [parts[0]]]
            field_indent = None
        segments.append(current)
        for part in parts[1:]:
            part = part.strip()
            name = _spec_field_name(part)
            if name in _SPEC_FIELD_NAMES:
                current = [name, [_SPEC_FIELD.match(part).group("value")]]
                field_indent = _indent(line)
                segments.append(current)
                if first is not None:
                    relaxed = True
            else:
                current[1][-1] = f"{current[1][-1]}{_SPEC_JOIN}{part}"
    pieces = [(name, tuple(piece.strip() for piece in texts)) for name, texts in segments]
    return Fields(
        [(name, " ".join(piece for piece in texts if piece)) for name, texts in pieces],
        relaxed,
        pieces,
    )


def _fields_size(fields: Fields) -> str | None:
    size = fields.last("size")
    return size if size in SPEC_SIZES else None


def _fields_merge_class(fields: Fields) -> str | None:
    """The merge class the Merge class text names: exactly one distinct
    ``MC-N`` with N in 0..4, else None (never a guess).

    The text is each Merge class segment's value with the bullets nested
    under it, plus a Merge class label inside another segment's text or one
    of the bullets nested under it. Prompt and Test values, and the unlabeled
    bullets nested under them, are prose, never Merge class text (IMP-F3); a
    nested bullet that opens with ``Merge class:`` is its own Merge class
    field (``read_fields``).
    """
    named: set[str] = set()
    for name, pieces in fields.pieces:
        if name in {"prompt", "test"}:
            continue
        for text in pieces:
            if name != "merge class":
                match = _MERGE_CLASS_LABEL.search(text)
                if match is None:
                    continue
                text = match.group("text")
            named.update(f"MC-{number}" for number in _MERGE_CLASS_NAME.findall(text))
    if len(named) != 1:
        return None
    (name,) = named
    return name if name in SPEC_MERGE_CLASSES else None


def _block_test(body: Sequence[str]) -> str | None:
    """The Test field of unfenced ``body`` lines; the last Test wins."""
    return read_fields(body).last("test")


def _block_size(body: Sequence[str]) -> str | None:
    """The Size when it is exactly S, M or L, else None; read from the same
    one parse as Test, so ``Size: S · Test: ...`` is size S."""
    return _fields_size(read_fields(body))


def _block_merge_class(body: Sequence[str]) -> str | None:
    return _fields_merge_class(read_fields(body))


def _roadmap_spec(
    fields: Fields | None, title: str,
) -> tuple[dict[str, Any] | None, str]:
    """A roadmap ticket's spec content from its own fields, or why it has none.

    ``body_md`` is the Prompt, ``acceptance`` the Test, ``size`` the Size when
    it is exactly S, M or L, ``merge_class`` the MC-N its Merge class text
    names; all come from the one ``read_fields`` result over the ticket's own
    body. A table row has no fields (``None``: its item text is its title) and
    a block with an empty Prompt has only a title: a title alone is not a spec.
    """
    if fields is None:
        return None, "no prompt field"
    prompt = fields.last("prompt") or ""
    if not prompt:
        return None, "empty prompt"
    return {
        "title": title,
        "body_md": prompt,
        "acceptance": fields.last("test"),
        "size": _fields_size(fields),
        "merge_class": _fields_merge_class(fields),
    }, ""


def _clean_commit(path: Path, digest: str) -> str | None:
    """HEAD's commit when ``path`` is tracked and the bytes the importer read
    from it (``digest``, their sha256) equal the committed blob, so the spec
    read from them is the content at that commit; None outside git, untracked,
    or dirty. Bytes are compared as bytes, so a clean CRLF file still matches.
    The file is not read again: ``digest`` comes from the one read."""
    resolved = path.resolve()
    repo = _git_toplevel(resolved)
    if repo is None:
        return None
    commit = _git_head(repo)
    if commit is None:
        return None
    try:
        rel = str(resolved.relative_to(repo))
    except ValueError:
        return None
    blob = _committed_blob_bytes(repo, rel)
    if blob is None:
        return None
    if hashlib.sha256(blob).hexdigest() != digest:
        return None
    return commit


def _spec_source_rev(locator: str, commit: str | None, line: int, digest: str) -> str | None:
    """The spec ``source_rev`` for a row locator, or None when no form fits the
    ledger's bound (the caller refuses the row by name).

    Full form ``<rel>:<line>@<marker>``: the locator itself when it names the
    clean HEAD commit (``commit``), ``untracked`` or the bare digest of a file
    outside git; for a dirty tracked file the commit is replaced by
    ``sha256:<hex of the working bytes>`` and the line is ``line``, the row's
    line in the working file (the locator's line was re-anchored to HEAD's
    copy), so the line and the digest describe the same bytes. ``digest`` is
    the sha256 of the bytes the spec was read from, never of a second read.

    When the full form is longer than ``SPEC_SOURCE_REV_MAX`` the compact form
    ``:<line>@<marker>`` is returned instead: the same line and marker with the
    path dropped, which the spec's ``source`` (``<rel>#<ID>``) already carries.
    A reader tells the two apart by the empty path before the first colon, and
    ``expand_spec_source_rev`` restores the full form."""
    head, _, tail = locator.rpartition("@")
    if commit is not None or tail == "untracked" or tail == digest:
        full = locator
    else:
        rel = head.rpartition(":")[0]
        full = f"{rel}:{max(line, 1)}@sha256:{digest}"
    if len(full) <= SPEC_SOURCE_REV_MAX:
        return full
    full_head, _, marker = full.rpartition("@")
    compact = f":{full_head.rpartition(':')[2]}@{marker}"
    return compact if len(compact) <= SPEC_SOURCE_REV_MAX else None


def expand_spec_source_rev(source_rev: str, source: str) -> str:
    """The full ``<rel>:<line>@<marker>`` form of a spec's ``source_rev``: the
    value itself when it is already full, else the compact ``:<line>@<marker>``
    with the path restored from the spec's ``source`` (``<rel>#<ID>``)."""
    if not source_rev.startswith(":"):
        return source_rev
    return source.rpartition("#")[0] + source_rev


def _row_id(item_id: str) -> str:
    """The bare row id of a roadmap item id (``rm-X`` and ``X`` both give ``X``)."""
    return item_id[3:] if item_id.startswith("rm-") else item_id


def _roadmap_events(
    *, item_id: str, title: str, source: str, rel: str, note_text: str,
) -> tuple[PlannedEvent, PlannedEvent]:
    """The created and field-note events of a roadmap ticket anchored on
    ``item_id``: the row-source mint for a bare id (``item.created:row:X``),
    the legacy import key for ``rm-X`` (what the earlier importer wrote for
    that file). The note keeps its ``import:<rel>:<item id>:item.note`` key."""
    if item_id.startswith("rm-"):
        created = _created(item_id=item_id, item_type="ticket", title=title,
                           status="open", source=source, rel=rel, anchor=item_id)
    else:
        created = row_created_event(row_id=item_id, title=title)
    return created, _note(item_id=item_id, text=note_text, source=source,
                          rel=rel, anchor=item_id)


def _anchor_roadmap_item(item: PlannedItem, item_id: str) -> PlannedItem:
    """``item`` rebuilt on the ledger item ``item_id`` (``rm-X`` or ``X``):
    its created and field-note events, and each planned ``item.linked``
    ``rel: item`` event (an ``--initiative`` link) re-anchored on ``item_id``,
    so an R-CONVERGE rebuild drops no planned link (IMP-B-N4)."""
    rel = source_rel(item.source)
    created, note = _roadmap_events(
        item_id=item_id, title=item.title, source=item.source,
        rel=rel, note_text=item.extra)
    links = tuple(
        _linked(item_id=item_id, target=event.payload["target"], source=item.source,
                rel=rel, anchor=item_id)
        for event in item.events
        if event.kind == "item.linked" and event.payload.get("rel") == "item"
    )
    return replace(item, item_id=item_id, events=(created, note, *links))


def _resolve_roadmap_item(item: PlannedItem, existing: set[str]) -> PlannedItem:
    """I2: a roadmap ticket is item ``rm-X`` when that exists, else ``X``
    (existing, or minted), resolved before anything is planned."""
    row_id = _row_id(item.item_id)
    for candidate in (f"rm-{row_id}", row_id):
        if candidate in existing:
            return item if candidate == item.item_id else _anchor_roadmap_item(item, candidate)
    return item if item.item_id == row_id else _anchor_roadmap_item(item, row_id)


def _ticket_mismatch(
    item: PlannedItem, stored_type: str, stored_key: str, also_at: Iterable[str] = (),
) -> str | None:
    """Why the stored item that holds a roadmap ticket's id is not that
    ticket, or None when it is.

    R-IDENTITY: it is the ticket only when its type is ``ticket`` and its
    stored ``item.created`` key is either ``import:<this file>:rm-<X>:
    item.created`` (the legacy import of this same file) or
    ``item.created:row:<X>`` (a row-source mint: this importer's, or
    ``row-item.sh ensure``'s, one item by construction). R-IDENTITY-FILE: a
    row-source mint is this ticket only while it carries no ``also at`` note
    yet (``also_at``, its notes' locators) or one of them is this file's
    ``<rel>#<X>``. Any other item, and an item the same id created from
    another roadmap file (legacy key or ``also at`` another file), gets no
    spec and no note.

    A renamed or moved roadmap file has a new ``<rel>``, so its row item's
    old ``also at <old rel>#<X>`` note no longer matches: the item is
    reported as not this ticket and its spec stops updating. To recover, add
    the new locator to the item with ``scripts/row-item.sh ensure <X>
    --title <title> --source <new rel>#<X> --harness <h> --agent <a>``. It
    accepts only a ``<rel>#<X>`` in the importer's own form (``<rel>`` a
    relative ``.md`` path as this importer writes it, ``<X>`` the same id as
    the positional one) or ``row:<X>`` (the form ``launch-seat.sh`` passes),
    and refuses any other ``--source``. It
    writes ``also at <new rel>#<X>`` under the same ``row-item:also-at:`` key
    this importer uses, so the next import finds the item is this ticket.
    The old note stays, so the old path still counts as well. A legacy
    ``rm-<X>`` item is matched by its created key, not by ``also at``, so
    this recovery does not apply to it.
    """
    row_id = _row_id(item.item_id)
    if stored_type != item.item_type:
        return f"existing item is not this ticket: type {stored_type or '-'}"
    row_key = f"item.created:row:{row_id}"
    accepted = (
        row_key,
        _idempotency(source_rel(item.source), f"rm-{row_id}", "item.created"),
    )
    if stored_key not in accepted:
        if stored_key.startswith("import:"):
            return f"existing item is not this ticket: created as {stored_key}"
        return "existing item is not this ticket: created outside the import"
    locators = sorted(set(also_at))
    if stored_key == row_key and locators and also_at_locator(item) not in locators:
        return f"existing item is not this ticket: also at {', '.join(locators)}"
    return None


def _without_spec(item: PlannedItem, reason: str) -> PlannedItem:
    return replace(item, spec=None, spec_source_rev=None, spec_skip=reason, held=True)


def _held_by_another(plan: Plan, item: PlannedItem, reason: str) -> PlannedItem:
    """``item`` without its spec, with the mismatch also reported in
    ``plan.ambiguous`` so a caller that reads only the outward classification
    sees an id held by another item (plan and apply alike)."""
    plan.ambiguous.append({
        "title": item.title,
        "reason": f"{reason} ({item.item_id})",
        "source": item.source,
    })
    return _without_spec(item, reason)


def _report_once(plan: Plan, item: PlannedItem, reason: str) -> None:
    """Add ``item``'s ambiguity to the plan unless the plan stage already did."""
    entry = {"title": item.title, "reason": reason, "source": item.source}
    if entry not in plan.ambiguous:
        plan.ambiguous.append(entry)


def _checked_ticket(lg: Ledger, item: PlannedItem) -> tuple[PlannedItem, str | None]:
    """``item`` unchanged, or without its spec and with the reason, when the
    live ledger's item under its id is not this ticket (its first
    ``item.created``, the one the plan's existing-item read keeps)."""
    if item.origin != "roadmap":
        return item, None
    created = lg.events(item_id=item.item_id, kind="item.created", limit=1)
    stored_type = str(created[0].payload.get("type") or "") if created else ""
    stored_key = (created[0].idempotency_key or "") if created else ""
    also_at = also_at_locators(
        (note.idempotency_key or "", str(note.payload.get("text") or ""))
        for note in lg.events(item_id=item.item_id, kind="item.note"))
    reason = _ticket_mismatch(item, stored_type, stored_key, also_at)
    return (item, None) if reason is None else (_without_spec(item, reason), reason)


def collect_roadmaps(
    directory: Path, *, excludes: Sequence[str] = DEFAULT_ROADMAP_EXCLUDES,
    parser_path: Path | str | None = None,
) -> tuple[list[PlannedItem], list[dict[str, str]]]:
    """Import every open, clearly shaped ticket, including AI-able: no.

    Each file is read once into a ``RoadmapDoc``; ticket headings, bodies,
    completion and fields all come from that model. Table rows still come
    from the caller-supplied ticket-board parser, and a row whose line is fenced is
    dropped. The event schema has no AI, repo or size fields, so preserve
    those as a sourced note. Missing or unclear AI signals and duplicate IDs
    require review in the plan. A ticket is planned as the bare row id; the
    plan builder resolves ``rm-<id>`` then ``<id>`` against the ledger before
    anything else. Heading and table ID-column IDs survive title and line edits.
    Open tickets without one are reported as ambiguous and never imported.
    """
    parser = _roadmap_parser(parser_path)
    items: list[PlannedItem] = []
    ambiguous: list[dict[str, str]] = []
    for path in sorted(directory.glob("*.md")):
        if not path.is_file() or any(fnmatch.fnmatch(path.name, pattern) for pattern in excludes):
            continue
        # One read of the file's bytes: the spec text, the working digest and
        # the clean-commit check all come from them, for every row.
        try:
            data = _read_bytes(path)
            text = _text_of(data)
        except (OSError, UnicodeDecodeError) as err:
            ambiguous.append({
                "title": path.name,
                "reason": f"unreadable roadmap file: {type(err).__name__}",
                "source": path.name,
            })
            continue
        digest = hashlib.sha256(data).hexdigest()
        identity = source_identity(path, data=data)
        rel = identity[0]
        commit = _clean_commit(path, digest)
        doc = scan_roadmap(text)
        # Table section state (the Queue section, the section name) comes from
        # the one document model: the parser reads the file with fenced lines
        # blanked, so a fenced heading never opens or closes a section.
        tables, table_ambiguous = parser.parse_table_tickets(
            doc.unfenced_text(), rel, ledger=True)
        if doc.unclosed_fence_line is not None:
            line = doc.unclosed_fence_line
            ambiguous.append({
                "title": doc.lines[line - 1].text.strip(),
                "reason": f"unclosed fence at line {line}",
                "source": source_locator(path, line, identity=identity, data=data),
            })
        for refusal in doc.refusals:
            if refusal.reported:
                ambiguous.append({
                    "title": refusal.text, "reason": refusal.reason,
                    "source": source_locator(path, refusal.source_line, identity=identity, data=data),
                })
        for problem in table_ambiguous:
            line = problem.get("source_line", 1)
            ambiguous.append({
                "title": problem["title"], "reason": problem["reason"],
                "source": source_locator(path, line, identity=identity, data=data),
            })
        sourced: list[tuple[dict[str, Any], Fields | None]] = []
        for cand in doc.candidates:
            body = doc.body(cand)
            if cand.heading_done or doc.wave_done:
                continue
            body_rule = _body_done_rule(body)
            if body_rule in _BODY_DONE_RULES:
                continue
            source = source_locator(path, cand.source_line, identity=identity, data=data)
            if body_rule == _STATUS_PARTLY_DONE:
                # Read as open (imported below when its fields pass); listed
                # here so the half-done close is seen.
                ambiguous.append({
                    "title": cand.heading_text,
                    "reason": ("partly done Status line: the value after the completion "
                               "word says work is still open; read as open"),
                    "source": source,
                })
            fields = read_fields([line.text for line in body], [line.fenced for line in body])
            ai_able_raw = fields.last("ai-able") or ""
            if not ai_able_raw:
                ambiguous.append({
                    "title": cand.heading_text, "reason": "no AI-able field", "source": source,
                })
                continue
            if not ai_able_raw.strip().lower().startswith(("yes", "no")):
                ambiguous.append({
                    "title": cand.heading_text,
                    "reason": f"ambiguous AI-able value: {ai_able_raw!r}", "source": source,
                })
                continue
            prompt = (fields.last("prompt") or "").strip()
            sourced.append(({
                "title": cand.title,
                "stable_id": cand.stable_id,
                "source_line": cand.source_line,
                "source_section": doc.section_above[cand.source_line - 1],
                "target_repo": (fields.last("target repo") or "").strip()
                or parser.infer_repo(prompt + " " + cand.heading_text),
                "size": (fields.last("size") or "").strip() or "unspecified",
                "ai_able": ai_able_raw.strip().lower().startswith("yes"),
                "relaxed_fields": fields.relaxed,
            }, fields))
        sourced += [(candidate, None) for candidate in tables]
        for candidate, fields in sourced:
            title = candidate["title"]
            stable_id = candidate.get("stable_id", "")
            line = candidate["source_line"]
            source = source_locator(path, line, identity=identity, data=data)
            if not accept_id(stable_id, prefixed=fields is not None):
                ambiguous.append({"title": title, "reason": "no stable id", "source": source})
                continue
            item_id = stable_id
            section = candidate["source_section"]
            note_text = (f"AI-able: {'yes' if candidate['ai_able'] else 'no'}; "
                         f"target repo: {candidate['target_repo']}; size: {candidate['size']}; "
                         f"roadmap section: {section}")
            spec, spec_skip = _roadmap_spec(fields, title)
            spec_source_rev = (
                _spec_source_rev(source, commit, line, digest) if spec is not None else None)
            if spec is not None and spec_source_rev is None:
                # No form fits the ledger's bound: refuse the row here, before
                # any event for it exists, so apply never fails mid-ticket.
                ambiguous.append({
                    "title": title,
                    "reason": ("source_rev too long: no form of this row's source_rev fits "
                               f"the ledger's {SPEC_SOURCE_REV_MAX}-character bound"),
                    "source": source,
                })
                continue
            items.append(PlannedItem(
                origin="roadmap", item_id=item_id, item_type="ticket", title=title,
                line=line, source=source, extra=note_text,
                events=_roadmap_events(item_id=item_id, title=title, source=source,
                                       rel=rel, note_text=note_text),
                relaxed_fields=bool(candidate.get("relaxed_fields")),
                spec=spec,
                spec_source_rev=spec_source_rev,
                spec_skip=spec_skip,
                depends=depends_ids(fields.joined(*_DEPENDS_FIELDS)) if fields is not None else (),
                depends_prose=(depends_prose(fields.joined(*_DEPENDS_FIELDS))
                               if fields is not None else ()),
            ))
    return items, ambiguous


def _read_bytes(path: Path) -> bytes:
    return path.read_bytes()


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def resolve_memory_path(path: Path) -> Path:
    if path.is_dir():
        candidate = path / "MEMORY.decisions.md"
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"no MEMORY.decisions.md in {path}")
    return path


_KEY_NOTE_PREFIX = "key: "


def _carried_ask_keys(
    existing_events: Mapping[str, Mapping[str, Any]],
) -> dict[str, set[str]]:
    """Map item ids to the needs-you keys their stored events already carry.

    A key is carried by a stored ``decision.asked`` (its ``question_id``) or by
    the key note an earlier import wrote before asks were imported.
    """
    carried: dict[str, set[str]] = {}
    for stored in existing_events.values():
        item_id = stored.get("item_id")
        payload = stored.get("payload")
        if not item_id or not isinstance(payload, Mapping):
            continue
        key = None
        if stored.get("kind") == "decision.asked":
            key = payload.get("question_id")
        elif stored.get("kind") == "item.note":
            text = payload.get("text")
            if isinstance(text, str) and text.startswith(_KEY_NOTE_PREFIX):
                key = text[len(_KEY_NOTE_PREFIX):]
        if isinstance(key, str) and key:
            carried.setdefault(item_id, set()).add(key)
    return carried


def _keyless_needs_you_item(item_id: str, created_key: str) -> bool:
    """True for an item a needs-you import created from an entry with no key.

    Such an entry is anchored on its NY id, so its creation key ends with that
    id. When the entry later gains a ``key:``, the item is still its decision.
    """
    return (re.fullmatch(r"NY-\d+", item_id) is not None
            and created_key.startswith("import:")
            and created_key.endswith(f":{item_id}:item.created"))


def _ask_identity_mismatch(
    item: PlannedItem, identity: Mapping[str, str], carried: set[str],
    created_key: str = "",
) -> str | None:
    """Explain why an existing item is not this entry's needs-you decision.

    The importer and the close-time sync share this check.
    """
    stored_type = identity.get("type") or ""
    if stored_type != "decision":
        return (f"{item.item_id}: existing item has type {stored_type or '(none)'}, "
                f"not a needs-you decision")
    key = item.fields.get("key", "")
    if key in carried:
        return None
    if carried:
        return (f"{item.item_id}: existing decision carries key "
                f"{', '.join(sorted(carried))}, not {key}")
    if _keyless_needs_you_item(item.item_id, created_key):
        return None
    return f"{item.item_id}: existing decision carries no key, expected {key}"


def _existing_snapshots(
    existing_events: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Derive current item state from stored events, when their ids are known."""
    if not existing_events:
        return {}
    rows = []
    for key, stored in existing_events.items():
        if "id" not in stored:
            return {}
        rows.append({**stored, "idempotency_key": key})
    from ledger_import.asks import item_snapshots

    return item_snapshots(rows)


def _election_repair(
    item: PlannedItem, snapshot: Any, existing_events: Mapping[str, Any] | None,
) -> PlannedEvent | None:
    """Close a standing election an earlier import left open.

    Earlier imports created standing elections as open decisions. The repair
    appends one ``item.state`` closed under an import key; it is skipped once
    that key exists, so a person who later reopens the item is not overruled.
    """
    if snapshot is None or existing_events is None or snapshot.managed:
        return None
    if snapshot.type != "decision" or snapshot.status != "open":
        return None
    created_key = item.events[0].idempotency_key
    key = created_key[: -len("item.created")] + "item.state"
    if key in existing_events:
        return None
    return PlannedEvent(
        kind="item.state",
        payload={"status": "closed", "source": item.source},
        item_id=item.item_id,
        idempotency_key=key,
    )


def foreign_key_reason(
    item_id: str, events: Iterable[PlannedEvent],
    lookup: Callable[[str], Mapping[str, Any] | None],
) -> str | None:
    """Name the first planned key already held by another item or kind.

    Appends are idempotent by key, so an event whose key another item already
    owns would be silently skipped while the entry's other events landed. An
    entry with such a key must be refused whole, before any of its events is
    appended. The importer and the close-time sync share this check.
    """
    for event in events:
        stored = lookup(event.idempotency_key)
        if stored is not None and (stored["item_id"] != item_id or stored["kind"] != event.kind):
            return (f"{item_id}: key {event.idempotency_key} already belongs to "
                    f"{stored['kind']} on {stored['item_id'] or '(no item)'}")
    return None


def held_identity_mismatch(
    item: PlannedItem, identity: Mapping[str, str], carried: set[str], created_key: str,
) -> str | None:
    """The identity check for a held entry, shared with the close-time sync.

    A held entry with a key must match the key its item carries, exactly as
    an open entry must; one without a key only needs a decision item.
    """
    key = item.fields.get("key", "") or (item.extra[len("key:"):]
                                         if item.extra.startswith("key:") else "")
    if key:
        return _ask_identity_mismatch(
            replace(item, fields={**item.fields, "key": key}), identity, carried,
            created_key)
    if identity.get("type") != "decision":
        return (f"{item.item_id}: existing item has type "
                f"{identity.get('type') or '(none)'}, not a needs-you decision")
    return None


def _plan_hold(
    plan: Plan, item: PlannedItem, snapshot: Any,
    identity: Mapping[str, str], carried: set[str],
    existing_events: Mapping[str, Mapping[str, Any]],
) -> None:
    """Check an existing held decision, then block it and withdraw its open asks.

    The identity check runs for every held entry, whether or not anything
    would be appended, so an edited key is reported, never silently accepted.
    """
    from ledger_import.asks import hold_events

    reason = held_identity_mismatch(
        item, identity, carried, snapshot.created_key if snapshot is not None else "")
    if reason is not None:
        plan.ambiguous.append({"title": item.title, "reason": reason, "source": item.source})
        return
    holds = hold_events(snapshot, item.source)
    reason = foreign_key_reason(item.item_id, holds, existing_events.get)
    if reason is not None:
        plan.ambiguous.append({"title": item.title, "reason": reason, "source": item.source})
        return
    plan.skipped_existing.append(item)
    plan.pending_events.extend(holds)


def source_rel(source: str) -> str:
    """The path component of a ``rel:line@sha`` locator."""
    return source.split(":", 1)[0]


def source_basename(source: str) -> str:
    """Filename of a locator's path component."""
    return Path(source_rel(source)).name


def disambiguated_id(item: PlannedItem) -> str:
    """Cross-file collision selector: ``{item_id}@{basename}``."""
    return f"{item.item_id}@{source_basename(item.source)}"


def collision_selector(item: PlannedItem, group: Sequence[PlannedItem]) -> str:
    """Unique selector for one collision occurrence.

    Basename when it is unique in ``group``; otherwise the full ``source_rel``.
    """
    rel = source_rel(item.source)
    base = source_basename(item.source)
    if sum(1 for other in group if source_basename(other.source) == base) == 1:
        return f"{item.item_id}@{base}"
    return f"{item.item_id}@{rel}"


def parse_only_ids(values: Sequence[str]) -> list[str]:
    """Split comma-separated and repeated ``--only`` values, first-seen order."""
    ids: list[str] = []
    seen: set[str] = set()
    for value in values:
        for part in value.split(","):
            item_id = part.strip()
            if item_id and item_id not in seen:
                seen.add(item_id)
                ids.append(item_id)
    return ids


class ImportSelectionError(ValueError):
    """``--only`` named an id the plan does not uniquely contain."""


def select_only(
    plan: Plan,
    ids: Sequence[str],
    *,
    existing_ids: Iterable[str] | None = None,
    existing_events: Mapping[str, Mapping[str, Any]] | None = None,
) -> None:
    """Keep exactly ``ids`` from the plan; refuse unknown or colliding bare ids.

    Cross-file roadmap collisions offer ``{item_id}@{basename}`` as a
    selector (and ``{item_id}@{source_rel}`` when that differs). The imported
    item keeps its original ledger id. Same-file duplicates offer neither.
    Two colliding sources that share a basename refuse the basename form.
    Disambiguated picks go through the same existing-item and foreign-key
    checks ``build_plan`` applies to non-collision items.
    """
    offered: dict[str, PlannedItem] = {}
    for item in plan.items:
        offered[item.item_id] = item
    skipped = {item.item_id: item for item in plan.skipped_existing}
    basename_conflicts: dict[str, list[str]] = {}
    for item_id, group in plan.collision_items.items():
        rels = [source_rel(item.source) for item in group]
        if len(set(rels)) == len(group):
            by_base: dict[str, list[PlannedItem]] = {}
            for item in group:
                rel = source_rel(item.source)
                offered[f"{item.item_id}@{rel}"] = item
                by_base.setdefault(source_basename(item.source), []).append(item)
            for base, items in by_base.items():
                key = f"{item_id}@{base}"
                if len(items) == 1:
                    offered[key] = items[0]
                else:
                    paths = sorted({source_rel(item.source) for item in items})
                    if len(paths) > 1:
                        basename_conflicts[key] = paths
    unknown: list[str] = []
    colliding: list[str] = []
    basename_ambiguous: list[str] = []
    selected: list[PlannedItem] = []
    selected_skipped: list[PlannedItem] = []
    seen: set[str] = set()
    existing = set(existing_ids or ())
    for req in ids:
        if req in basename_conflicts:
            basename_ambiguous.append(req)
            continue
        if req in plan.collision_items and req not in offered:
            colliding.append(req)
            continue
        if req in skipped:
            item = skipped[req]
            if item.item_id not in seen:
                seen.add(item.item_id)
                selected_skipped.append(item)
            continue
        item = offered.get(req)
        if item is None:
            unknown.append(req)
            continue
        if item.item_id in seen:
            raise ImportSelectionError(f"duplicate import id: {item.item_id}")
        if item.item_id in existing or item.item_id in skipped:
            seen.add(item.item_id)
            picked = skipped.get(item.item_id)
            if picked is None:
                # A disambiguated pick never went through build_plan's
                # identity check: apply it here, so the plan names no spec
                # write that apply would refuse (the existing item came from
                # the other source).
                picked = item
                identity = (existing_ids.get(item.item_id)
                            if isinstance(existing_ids, Mapping) else None)
                if item.origin == "roadmap" and identity is not None:
                    reason = _ticket_mismatch(
                        item, identity.get("type") or "", identity.get("created_key") or "",
                        identity.get("also_at") or ())
                    if reason is not None:
                        picked = _held_by_another(plan, item, reason)
            selected_skipped.append(picked)
            continue
        if item.item_id in plan.collision_items:
            reason = (
                foreign_key_reason(item.item_id, item.events, existing_events.get)
                if existing_events else None
            )
            if reason is not None:
                plan.ambiguous.append({
                    "title": item.title, "reason": reason, "source": item.source,
                })
                seen.add(item.item_id)
                continue
        seen.add(item.item_id)
        selected.append(item)
    if unknown:
        raise ImportSelectionError("unknown import id: " + ", ".join(unknown))
    if colliding:
        parts = []
        for item_id in colliding:
            paths = sorted({source_rel(item.source) for item in plan.collision_items[item_id]})
            parts.append(f"{item_id} ({', '.join(paths)})")
        raise ImportSelectionError("duplicate roadmap id: " + "; ".join(parts))
    if basename_ambiguous:
        parts = []
        for req in basename_ambiguous:
            parts.append(f"{req} ({', '.join(basename_conflicts[req])})")
        raise ImportSelectionError("duplicate roadmap id: " + "; ".join(parts))
    selected_ids = {item.item_id for item in selected} | {
        item.item_id for item in selected_skipped}
    plan.items = selected
    plan.skipped_existing = selected_skipped
    plan.pending_events = [
        event for event in plan.pending_events if event.item_id in selected_ids]
    plan.stale_asks = [
        ask for ask in plan.stale_asks if ask.get("item_id") in selected_ids]


def attach_initiative_links(plan: Plan, initiative: str) -> None:
    """Append ``item.linked`` (rel=item) to each planned item."""
    linked_items: list[PlannedItem] = []
    for item in plan.items:
        rel = source_rel(item.source)
        event = _linked(
            item_id=item.item_id,
            target=initiative,
            source=item.source,
            rel=rel,
            anchor=item.item_id,
        )
        linked_items.append(replace(item, events=item.events + (event,)))
    plan.items = linked_items


def build_plan(
    *,
    needs_you: Path | None = None,
    memory: Path | None = None,
    topics: Path | None = None,
    roadmaps: Path | None = None,
    existing_ids: Iterable[str] | None = None,
    existing_items: Mapping[str, Mapping[str, Any]] | None = None,
    existing_events: Mapping[str, Mapping[str, Any]] | None = None,
    roadmaps_exclude: Sequence[str] = DEFAULT_ROADMAP_EXCLUDES,
    roadmap_parser_path: Path | str | None = None,
    existing_specs: Mapping[str, Mapping[str, Any]] | None = None,
    existing_depends: Mapping[str, Mapping[str, str]] | None = None,
) -> Plan:
    plan = Plan()
    plan.existing_specs = {
        item_id: dict(current) for item_id, current in (existing_specs or {}).items()
    }
    plan.existing_depends = {
        gated: dict(gates) for gated, gates in (existing_depends or {}).items()
    }
    plan.existing_locator_notes = {
        item_id: dict(identity.get("locator_notes") or {})
        for item_id, identity in (existing_items or {}).items()
    }
    raw_items: list[PlannedItem] = []
    if needs_you is not None:
        from ledger_import.asks import changed_ask_fields, map_open_asks

        text = read_needs_you(needs_you)
        all_asks = collect_asks(needs_you, text, include_resolved=True)
        ask_counts: dict[str, int] = {}
        for ask in all_asks:
            if re.fullmatch(r"NY-\d+", ask.item_id):
                ask_counts[ask.item_id] = ask_counts.get(ask.item_id, 0) + 1
        duplicate_asks = {item_id for item_id, count in ask_counts.items() if count > 1}
        for ask in all_asks:
            if ask.item_id in duplicate_asks:
                plan.ambiguous.append({
                    "title": ask.title,
                    "reason": f"duplicate needs-you id: {ask.item_id}",
                    "source": ask.source,
                })

        def report_ask_error(item: PlannedItem, exc: ValueError) -> None:
            if item.item_id in duplicate_asks:
                return
            plan.ambiguous.append({
                "title": item.title, "reason": str(exc), "source": item.source,
            })

        mapped = {
            item.item_id: (created, asked)
            for item, created, asked in map_open_asks(
                needs_you, text, on_error=report_ask_error,
            )
        }
        for item in collect_asks(needs_you, text):
            if item.item_id in duplicate_asks:
                continue
            if item.origin != "needs_you_open":
                raw_items.append(item)
                continue
            if item.item_id not in mapped:
                continue
            created, asked = mapped[item.item_id]
            stored_ask = (existing_events or {}).get(asked.idempotency_key)
            if stored_ask is not None and (stored_ask["kind"] != asked.kind
                                           or stored_ask["item_id"] != item.item_id):
                plan.ambiguous.append({
                    "title": item.title,
                    "reason": (f"ask key {asked.idempotency_key} already belongs to "
                               f"{stored_ask['kind']} on {stored_ask['item_id']}"),
                    "source": item.source,
                })
                continue
            raw_items.append(PlannedItem(
                origin=item.origin, item_id=item.item_id, item_type=item.item_type,
                title=item.title, line=item.line, source=item.source, extra=item.extra,
                events=(created, *item.events[1:], asked), fields=item.fields,
                options=item.options, malformed_option=item.malformed_option,
                title_raw=item.title_raw, body=item.body,
            ))
    if memory is not None:
        shard = resolve_memory_path(memory)
        raw_items.extend(collect_elections(shard, _read_text(shard)))
    if topics is not None:
        raw_items.extend(collect_topics(topics))
    if roadmaps is not None:
        roadmap_items, roadmap_ambiguous = collect_roadmaps(
            roadmaps, excludes=roadmaps_exclude, parser_path=roadmap_parser_path)
        plan.ambiguous.extend(roadmap_ambiguous)
        raw_items.extend(roadmap_items)
    existing = set(existing_ids) if existing_ids is not None else set(existing_items or {})
    plan.existing_ids = frozenset(existing)
    # I2: each roadmap ticket is rebuilt on the item it resolves to (``rm-X``,
    # else ``X``, else a mint of ``X``) before duplicates, collisions or
    # identity are judged, so no later step rewrites a key.
    raw_items = [
        _resolve_roadmap_item(item, existing) if item.origin == "roadmap" else item
        for item in raw_items
    ]
    by_id: dict[str, list[PlannedItem]] = {}
    for item in raw_items:
        by_id.setdefault(item.item_id, []).append(item)
    roadmap_duplicates: set[str] = set()
    for item_id, group in by_id.items():
        occurrences = [item for item in group if item.origin == "roadmap"]
        if len(occurrences) > 1:
            roadmap_duplicates.add(item_id)
            plan.collision_items[item_id] = occurrences
            paths = sorted({source_rel(item.source) for item in occurrences})
            reason = f"duplicate roadmap id: {item_id} ({', '.join(paths)})"
            rels = [source_rel(item.source) for item in occurrences]
            if len(set(rels)) == len(occurrences):
                selectors = ", ".join(sorted(
                    collision_selector(item, occurrences) for item in occurrences))
                reason = f"{reason}; disambiguated: {selectors}"
            for item in occurrences:
                plan.ambiguous.append({"title": item.title,
                                       "reason": reason,
                                       "source": item.source})
    collisions = {
        item_id for item_id, group in by_id.items()
        if len({item.origin for item in group}) > 1
    }
    for item_id in sorted(collisions):
        origins = ", ".join(sorted({item.origin for item in by_id[item_id]}))
        for item in by_id[item_id]:
            plan.ambiguous.append({"title": item.title,
                                   "reason": f"cross-collector id collision: {item_id} ({origins})",
                                   "source": item.source})
    carried_keys = _carried_ask_keys(existing_events or {})
    snapshots = _existing_snapshots(existing_events)
    seen: set[tuple[str, str]] = set()
    for item in raw_items:
        if item.item_id in collisions or item.item_id in roadmap_duplicates or (item.origin, item.item_id) in seen:
            continue
        seen.add((item.origin, item.item_id))
        if item.item_id in existing:
            if item.origin == "standing_election":
                repair = _election_repair(item, snapshots.get(item.item_id), existing_events)
                reason = (foreign_key_reason(item.item_id, [repair], existing_events.get)
                          if repair is not None and existing_events else None)
                if reason is not None:
                    plan.ambiguous.append({
                        "title": item.title, "reason": reason, "source": item.source,
                    })
                    continue
                plan.skipped_existing.append(item)
                if repair is not None:
                    plan.pending_events.append(repair)
                continue
            if item.origin == "needs_you_held":
                if existing_events is None:
                    plan.skipped_existing.append(item)
                    continue
                _plan_hold(plan, item, snapshots.get(item.item_id),
                           (existing_items or {}).get(item.item_id, {}),
                           carried_keys.get(item.item_id, set()), existing_events)
                continue
            if item.origin == "needs_you_open" and existing_events is not None:
                snapshot = snapshots.get(item.item_id)
                reason = _ask_identity_mismatch(
                    item, (existing_items or {}).get(item.item_id, {}),
                    carried_keys.get(item.item_id, set()),
                    snapshot.created_key if snapshot is not None else "",
                )
                if reason is not None:
                    plan.ambiguous.append({
                        "title": item.title, "reason": reason, "source": item.source,
                    })
                    continue
            if item.origin == "needs_you_open" and existing_events is not None:
                from ledger_import.asks import release_events

                # An entry that left Held reopens, but only from a block the
                # held mapping set, and asks it withdrew are released; these
                # precede any missing ask.
                pending = [
                    event for event in release_events(snapshots.get(item.item_id), item.source)
                    if event.idempotency_key not in existing_events
                ]
                stale = []
                # The item already carries this entry's key (checked above), so
                # only a missing ask is seeded; a key note would be redundant.
                for event in item.events[1:]:
                    if event.kind != "decision.asked":
                        continue
                    stored = existing_events.get(event.idempotency_key)
                    if stored is None:
                        pending.append(event)
                    elif (event.kind == "decision.asked" and stored["kind"] == event.kind
                          and stored["item_id"] == item.item_id):
                        changed = changed_ask_fields(stored["payload"], event.payload)
                        if changed:
                            stale.append({"item_id": item.item_id,
                                          "idempotency_key": event.idempotency_key,
                                          "changed_fields": changed})
                reason = foreign_key_reason(item.item_id, pending, existing_events.get)
                if reason is not None:
                    plan.ambiguous.append({
                        "title": item.title, "reason": reason, "source": item.source,
                    })
                    continue
                plan.skipped_existing.append(item)
                plan.pending_events.extend(pending)
                plan.stale_asks.extend(stale)
                continue
            identity = (existing_items or {}).get(item.item_id)
            if item.origin == "roadmap" and identity is not None:
                # The id is taken: a spec goes only onto the item this
                # ticket's own import created, and the plan says so when not.
                reason = _ticket_mismatch(
                    item, identity.get("type") or "", identity.get("created_key") or "",
                    identity.get("also_at") or ())
                if reason is not None:
                    item = _held_by_another(plan, item, reason)
            plan.skipped_existing.append(item)
        else:
            # A new item's keys must be free: an event whose key another item
            # owns would be skipped while the rest of the item landed.
            reason = (foreign_key_reason(item.item_id, item.events, existing_events.get)
                      if existing_events else None)
            if reason is not None:
                plan.ambiguous.append({
                    "title": item.title, "reason": reason, "source": item.source,
                })
                continue
            plan.items.append(item)
    return plan


def spec_plan(plan: Plan) -> list[dict[str, Any]]:
    """Per roadmap ticket, what apply's ``set_spec`` would do; writes nothing.

    ``action`` is ``write`` (``version`` 1, or the current version + 1),
    ``unchanged`` (the content hash and the stable ``source`` both match the
    current spec's, the two compares ``set_spec`` makes; a stored spec with a
    different or no ``source`` is a write, so the first import after the
    locator moved to the stable ``source`` plans the version apply writes) or ``none``
    (``reason`` says why: a row without a Prompt, or an existing item that is
    not this ticket, gets no spec). ``current`` is
    the item's current spec version, or None.
    """
    rows: list[dict[str, Any]] = []
    for item in (*plan.items, *plan.skipped_existing):
        if item.origin != "roadmap":
            continue
        current = plan.existing_specs.get(item.item_id)
        current_version = int(current["version"]) if current is not None else None
        row: dict[str, Any] = {
            "item_id": item.item_id, "action": "none", "version": None,
            "current": current_version, "reason": None,
        }
        if item.spec is None:
            row["reason"] = item.spec_skip
        elif (
            current is not None
            and current.get("content_hash") == content_hash(item.spec)
            # ``set_spec`` also writes on a source-only change; a stored spec
            # whose source is missing or unreadable never compares equal.
            and current.get("source") == also_at_locator(item)
        ):
            row["action"] = "unchanged"
        else:
            row["action"] = "write"
            row["version"] = (current_version or 0) + 1
        rows.append(row)
    return rows


def _spec_plan_line(row: Mapping[str, Any]) -> str:
    current = f"v{row['current']}" if row["current"] is not None else "-"
    if row["action"] == "write":
        action = f"write v{row['version']}"
    elif row["action"] == "unchanged":
        action = "unchanged"
    else:
        action = f"none ({row['reason']})"
    return f"{row['item_id']}\t{action}\tcurrent {current}"


def locator_note_plan(plan: Plan) -> list[dict[str, Any]]:
    """Per roadmap ticket, the ``also at <locator>`` locator note apply would
    write; writes nothing.

    Apply writes the note (``_write_also_at``) on each ticket it mints and on
    each existing item its identity check finds is this ticket, unless the
    note's key already holds that text on that item. A row is listed for every
    ticket the plan does not hold as another item's (``held``) whose item does
    not carry that note in the identities the plan was built against; a plan
    built without identities lists every such ticket, so a note apply writes
    is never missing from the plan. ``kind`` is ``item.note``;
    ``idempotency_key`` and ``text`` are the note's.
    """
    rows: list[dict[str, Any]] = []
    for item in (*plan.items, *plan.skipped_existing):
        if item.origin != "roadmap" or item.held:
            continue
        locator = also_at_locator(item)
        key = also_at_key(item.item_id, locator)
        text = f"{ALSO_AT_TEXT_PREFIX}{locator}"
        if plan.existing_locator_notes.get(item.item_id, {}).get(key) == text:
            continue
        rows.append({
            "item_id": item.item_id, "kind": "item.note",
            "idempotency_key": key, "text": text,
        })
    return rows


def _locator_note_plan_line(row: Mapping[str, Any]) -> str:
    return f"{row['item_id']}\twrite\t{row['text']}\t{row['idempotency_key']}"


def depends_key(gate: str, gated: str) -> str:
    """The idempotency key of one gate -> gated ``blocks`` link: it names
    neither a file nor a line, so moving or editing a ticket never writes a
    second link."""
    return f"import:depends:{gate}:blocks:{gated}"


def depends_plan(plan: Plan) -> list[dict[str, Any]]:
    """Per roadmap ticket and Depends-on id, what apply does; writes nothing.

    ``action`` is ``link`` (apply appends the ``blocks`` link), ``exists``
    (the ledger already holds it), ``unresolved`` (an id that names no
    ``rm-X`` or ``X`` item, listed in apply's note), ``prose`` (an all-letter
    word that names an item: prose, never a gate; listed in apply's note,
    nothing linked), ``self`` (the ticket names itself; nothing is written)
    or ``stale`` (the ledger holds an import-made link whose id the line no
    longer names; it stays, the ledger has no unlink). A ticket whose id
    another item holds (it gets no spec either) has no rows. ``gate`` is the
    gate item id (the bare word or id for ``unresolved``, ``prose`` and
    ``self``); ``key`` is the link's idempotency key, or None.
    """
    gated_items = [
        item for item in (*plan.items, *plan.skipped_existing)
        if item.origin == "roadmap" and not item.held
    ]
    known = set(plan.existing_ids)
    known.update(item.item_id for item in (*plan.items, *plan.skipped_existing))
    rows: list[dict[str, Any]] = []
    for item in sorted(gated_items, key=lambda candidate: candidate.item_id):
        stored = plan.existing_depends.get(item.item_id, {})
        named: set[str] = set()

        def add(action: str, gate: str, key: str | None = None) -> None:
            rows.append({"item_id": item.item_id, "action": action, "gate": gate, "key": key})

        for token in item.depends:
            if token == _row_id(item.item_id):
                add("self", token)
                continue
            gate = next((c for c in (f"rm-{token}", token) if c in known), None)
            if gate is None:
                add("unresolved", token)
                continue
            named.add(gate)
            add("exists" if gate in stored else "link", gate, depends_key(gate, item.item_id))
        for word in item.depends_prose:
            if word != _row_id(item.item_id) and any(
                    candidate in known for candidate in (f"rm-{word}", word)):
                add("prose", word)
        for gate in sorted(set(stored) - named):
            add("stale", gate, stored[gate])
    return rows


def _depends_plan_line(row: Mapping[str, Any]) -> str:
    fields = [row["item_id"], row["action"], row["gate"]]
    if row["key"] is not None:
        fields.append(row["key"])
    return "\t".join(fields)


def format_plan(plan: Plan) -> str:
    lines = ["# import plan"]
    for item in plan.items:
        extra = f"\t{item.extra}" if item.extra else ""
        title = item.title if len(item.title) <= 60 else item.title[:57] + "..."
        lines.append(
            f"{item.origin}\t{item.item_id}\t{item.item_type}\t{title}\t{item.source}{extra}"
        )
    lines.append("# counts")
    counts = plan.counts()
    if not counts:
        lines.append("(none)")
    else:
        for origin in sorted(counts):
            lines.append(f"{origin}\t{counts[origin]}")
    lines.append("# skipped-existing")
    if not plan.skipped_existing:
        lines.append("(none)")
    else:
        for item in plan.skipped_existing:
            lines.append(f"{item.origin}\t{item.item_id}\t{item.source}")
    lines.append("# pending-events")
    if not plan.pending_events:
        lines.append("(none)")
    else:
        for event in plan.pending_events:
            lines.append(f"{event.item_id}\t{event.kind}\t{event.idempotency_key}")
    lines.append("# ambiguous")
    if not plan.ambiguous:
        lines.append("(none)")
    else:
        for problem in plan.ambiguous:
            lines.append(f"{problem['title']}\t{problem['reason']}\t{problem['source']}")
    lines.append("# collisions")
    if not plan.collision_items:
        lines.append("(none)")
    else:
        for item_id, group in plan.collision_items.items():
            paths = ", ".join(sorted({source_rel(item.source) for item in group}))
            lines.append(f"{item_id}\t{paths}")
    lines.append("# stale-asks")
    if not plan.stale_asks:
        lines.append("(none)")
    else:
        for ask in plan.stale_asks:
            lines.append(f"{ask['item_id']}\t{', '.join(ask['changed_fields'])}")
    notes = locator_note_plan(plan)
    lines.append("# locator-notes")
    if not notes:
        lines.append("(none)")
    else:
        lines.extend(_locator_note_plan_line(row) for row in notes)
    specs = spec_plan(plan)
    lines.append("# specs")
    if not specs:
        lines.append("(none)")
    else:
        lines.extend(_spec_plan_line(row) for row in specs)
    relaxed = [item for item in (*plan.items, *plan.skipped_existing) if item.relaxed_fields]
    lines.append("# relaxed-fields")
    if not relaxed:
        lines.append("(none)")
    else:
        lines.append(str(len(relaxed)))
        for item in relaxed:
            title = item.title if len(item.title) <= 60 else item.title[:57] + "..."
            lines.append(f"{item.origin}\t{item.item_id}\t{title}\t{item.source}")
    depends = depends_plan(plan)
    lines.append("# depends")
    if not depends:
        lines.append("(none)")
    else:
        lines.extend(_depends_plan_line(row) for row in depends)
    return "\n".join(lines) + "\n"


def plan_data(plan: Plan) -> dict[str, Any]:
    return {
        "mode": "plan",
        "wrote": False,
        "counts": plan.counts(),
        "items": [
            {
                "origin": item.origin,
                "item_id": item.item_id,
                "type": item.item_type,
                "title": item.title,
                "line": item.line,
                "source": item.source,
                "extra": item.extra,
            }
            for item in plan.items
        ],
        "skipped_existing": [
            {
                "origin": item.origin,
                "item_id": item.item_id,
                "source": item.source,
            }
            for item in plan.skipped_existing
        ],
        "pending_events": [
            {"item_id": event.item_id, "kind": event.kind,
             "idempotency_key": event.idempotency_key}
            for event in plan.pending_events
        ],
        "ambiguous": plan.ambiguous,
        "collisions": [
            {
                "item_id": item_id,
                "sources": [item.source for item in group],
                "paths": sorted({source_rel(item.source) for item in group}),
                "disambiguated": (
                    sorted(collision_selector(item, group) for item in group)
                    if len({source_rel(item.source) for item in group}) == len(group)
                    else []
                ),
            }
            for item_id, group in plan.collision_items.items()
        ],
        "stale_asks": plan.stale_asks,
        "relaxed_fields": [
            {
                "origin": item.origin,
                "item_id": item.item_id,
                "title": item.title,
                "source": item.source,
            }
            for item in (*plan.items, *plan.skipped_existing)
            if item.relaxed_fields
        ],
        "locator_notes": locator_note_plan(plan),
        "specs": spec_plan(plan),
        "depends": depends_plan(plan),
    }


def apply_plan(lg: Ledger, plan: Plan, actor: Mapping[str, str | None]) -> ApplyResult:
    # IMP-B-N6 preflight, the first step: read the LIVE ledger under every
    # selected roadmap ticket's ``also at`` locator-note key before anything
    # is written. If any key holds anything but that ticket's own note,
    # apply refuses the whole plan: zero events, and ``errors`` names every
    # conflict (exit 6). Applying the rest would commit a strict subset of
    # the plan, such as a ticket left ungated in ``ready`` because its
    # gate's mint rolled back. ``--only`` can leave a conflicted ticket out.
    # The per-item rollback and the withheld map below stay as the backstop
    # for a writer that plants a key after this read: apply spans several
    # transactions.
    conflicts = _also_at_conflicts(lg, plan)
    if conflicts:
        return _refused_apply(plan, conflicts)
    before = {event.idempotency_key: event.id for event in lg.events()}
    events: list[Event] = []
    appended = 0
    existing = 0
    kept: list[PlannedItem] = []
    converged: list[PlannedItem] = []
    errors: list[str] = []
    # Items whose ``also at`` locator note the mint transaction already wrote.
    noted: set[str] = set()
    # Depends-on bookkeeping (SK9): events appended, gates the plan resolved
    # that apply did not find, the link/note keys the mint transactions
    # already counted, and the gates the plan said each ticket resolves to
    # (read before apply changes the plan).
    depends_written = 0
    depends_skipped: list[dict[str, str]] = []
    depends_counted: set[str] = set()
    planned_gates: dict[str, set[str]] = {}
    for row in depends_plan(plan):
        if row["action"] in ("link", "exists"):
            planned_gates.setdefault(row["item_id"], set()).add(row["gate"])
    # IMP-B-N6: the planned items an ``also at`` conflict rolled back in this
    # run, and the tickets held behind them, each with that conflict's error.
    # A ticket whose Depends-on names one is not minted this run: it would be
    # minted ungated (and ready) with a note calling its gate missing. A re-run
    # mints it, with its link, once its gate is minted.
    withheld: dict[str, str] = {}
    planned_ids = {item.item_id for item in plan.items}

    def withheld_gate(item: PlannedItem) -> str | None:
        """The planned gate ``item``'s Depends-on names that this run did not
        mint, resolved as ``_mint_groups`` resolves it (``rm-X``, then ``X``)."""
        for token in item.depends:
            for candidate in (f"rm-{token}", token):
                if candidate in planned_ids:
                    if candidate != item.item_id and candidate in withheld:
                        return candidate
                    break
        return None

    def count(outcome: Event | str | None) -> bool:
        """Tally one outcome; True when it appended a new event."""
        nonlocal appended, existing
        if isinstance(outcome, str):
            if outcome not in errors:
                errors.append(outcome)
        elif outcome is None or before.get(outcome.idempotency_key) == outcome.id:
            existing += 1
        else:
            appended += 1
            before[outcome.idempotency_key] = outcome.id
            events.append(outcome)
            return True
        return False

    def mint_group(group: list[PlannedItem]) -> None:
        """Mint one group in ONE transaction (a lone ticket, or the members of
        a Depends-on cycle). Its results are held in ``stage`` and merged only
        after the commit, so a rollback leaves no result naming an event or
        item that is not in the ledger."""
        nonlocal appended, existing, depends_written
        holding = next(
            ((item, gate) for item in group if (gate := withheld_gate(item)) is not None),
            None,
        )
        if holding is not None:
            # IMP-B-N6: a gate this group names was rolled back by an ``also
            # at`` conflict (or held behind one). Mint nothing of the group,
            # so no ticket lands ungated in ``ready`` and no note calls a
            # roadmap gate missing; each member is one error.
            first, first_gate = holding
            cause = withheld[first_gate]
            for item in group:
                gate = withheld_gate(item)
                member = "" if gate is not None else f" with {first.item_id}"
                message = (f"mint of {item.item_id} held{member}: its Depends-on gate "
                           f"{gate or first_gate} was not minted this run ({cause})")
                if message not in errors:
                    errors.append(message)
            for item in group:
                withheld[item.item_id] = cause
            return
        stage = _Stage(before)
        handled: set[str] = set()
        try:
            with lg.transaction():
                for item in group:
                    created = next(
                        (event for event in item.events if event.kind == "item.created"),
                        None,
                    )
                    if (
                        lg.item(item.item_id) is not None
                        and created is not None
                        and lg.event_by_key(created.idempotency_key) is None
                    ):
                        plan.ambiguous.append({
                            "title": item.title,
                            "reason": f"item already exists: {item.item_id}",
                            "source": item.source,
                        })
                        handled.add(item.item_id)
                        continue
                    if (
                        item.origin == "roadmap"
                        and created is not None
                        and not item.item_id.startswith("rm-")
                        and lg.item(f"rm-{item.item_id}") is not None
                    ):
                        # R-RESOLVE under the write lock: a legacy importer made
                        # ``rm-X`` after this plan resolved ``X``. Mint nothing;
                        # a re-run reuses ``rm-X``.
                        plan.ambiguous.append({
                            "title": item.title,
                            "reason": (f"rm-{item.item_id} appeared after planning: "
                                       f"rm-{item.item_id}"),
                            "source": item.source,
                        })
                        handled.add(item.item_id)
                        continue
                    if (
                        item.origin == "roadmap"
                        and lg.item(item.item_id) is not None
                        and _checked_ticket(lg, item)[1] is not None
                    ):
                        # The row key is file-independent, so a stale plan's
                        # create can be another file's identical earlier mint:
                        # append nothing; the identity check below reports it.
                        converged.append(item)
                        handled.add(item.item_id)
                        continue
                    stage.kept.append(item)
                    for planned in item.events:
                        try:
                            event = lg.append(
                                kind=planned.kind,
                                payload=planned.payload,
                                item_id=planned.item_id,
                                idempotency_key=planned.idempotency_key,
                                channel=ROADMAP_CHANNEL if item.origin == "roadmap" else CHANNEL,
                                provenance_class=PROVENANCE_CLASS,
                                **actor,
                            )
                        except IdempotencyConflict:
                            if item.origin == "roadmap" and planned is created:
                                raise _MintRefused(item) from None
                            raise
                        stage.events.append(event)
                        if stage.known(planned.idempotency_key) == event.id:
                            stage.existing += 1
                        else:
                            stage.appended += 1
                            stage.before[planned.idempotency_key] = event.id
                    if item.origin == "roadmap":
                        # The locator note lands with the mint: no committed
                        # state holds a minted row item without its ``also at``
                        # locator.
                        stage.count(_write_also_at(lg, item, actor))
                        stage.noted.add(item.item_id)
                # D10: each ticket's gate links commit with the ticket, after
                # every member's events (a cycle's members see each other), so
                # no reader of ``ready`` sees a minted ticket whose resolvable
                # gate is open.
                for item in stage.kept:
                    if item.origin != "roadmap":
                        continue
                    written, skipped = _write_depends(
                        lg, item, actor, planned_gates.get(item.item_id, set()), withheld)
                    for key, outcome in written:
                        if stage.count(outcome):
                            stage.depends_written += 1
                        stage.depends_counted.add(key)
                    stage.depends_skipped.extend(skipped)
        except _MintRefused as refusal:
            # R-CONVERGE: another writer minted this row with a different
            # payload (or under another id). The transaction rolled back, so
            # nothing of this group landed: re-read ``rm-X`` then ``X`` for
            # each member and report the item found. Never a second item,
            # never the message. A member found in neither form is reported
            # and minted by a re-run.
            for item in group:
                if item.item_id in handled:
                    continue
                row_id = _row_id(item.item_id)
                found = next(
                    (candidate for candidate in (f"rm-{row_id}", row_id)
                     if lg.item(candidate) is not None),
                    None,
                )
                if found is not None:
                    converged.append(_anchor_roadmap_item(item, found))
                    continue
                reason = f"create of {item.item_id} refused (conflict) and no rm-{row_id} or {row_id} item found"
                if item is not refusal.item:
                    reason = f"mint of {item.item_id} rolled back with {refusal.item.item_id}: {reason}"
                plan.ambiguous.append({
                    "title": item.title, "reason": reason, "source": item.source,
                })
            return
        except _AlsoAtConflict as conflict:
            # IMP-B-N6: a member's ``also at`` key holds other text. The
            # transaction rolled back, so nothing of this group landed: no
            # item and no spec for that member. Its error is reported here,
            # after the rollback; another member of the group is listed and
            # minted by a re-run.
            if conflict.message not in errors:
                errors.append(conflict.message)
            for item in group:
                if item.item_id not in handled:
                    withheld[item.item_id] = conflict.message
            for item in group:
                if item.item_id in handled or item is conflict.item:
                    continue
                plan.ambiguous.append({
                    "title": item.title,
                    "reason": (f"mint of {item.item_id} rolled back with "
                               f"{conflict.item.item_id}: {conflict.message}"),
                    "source": item.source,
                })
            return
        kept.extend(stage.kept)
        events.extend(stage.events)
        appended += stage.appended
        existing += stage.existing
        before.update(stage.before)
        noted.update(stage.noted)
        depends_written += stage.depends_written
        depends_counted.update(stage.depends_counted)
        depends_skipped.extend(stage.depends_skipped)
        for message in stage.errors:
            if message not in errors:
                errors.append(message)

    # D10: a gate is minted before the tickets it gates; the members of a
    # Depends-on cycle are minted together.
    planned_order = list(plan.items)
    for group in _mint_groups(planned_order):
        mint_group(group)
    kept_ids = {id(item) for item in kept}
    plan.items = [item for item in planned_order if id(item) in kept_ids]
    plan.skipped_existing = [*plan.skipped_existing, *converged]
    for planned in plan.pending_events:
        event = lg.append(
            kind=planned.kind, payload=planned.payload, item_id=planned.item_id,
            idempotency_key=planned.idempotency_key, channel=CHANNEL,
            provenance_class=PROVENANCE_CLASS, **actor,
        )
        events.append(event)
        if before.get(planned.idempotency_key) == event.id:
            existing += 1
        else:
            appended += 1
            before[planned.idempotency_key] = event.id
    # Per roadmap item, ONE write transaction holds, in this order: the
    # identity re-check against the live ledger, the ``also at`` locator note
    # (R-ALSO-AT) and the spec (set_spec, the one writer of item.spec; an
    # unchanged content hash writes nothing). The check and the locator note
    # share the write lock, so of two applies from different files racing for
    # a row item with no locator note yet only the first writes one; the
    # other's check then sees that note and writes nothing. A mismatch
    # writes nothing for the item. The plan already dropped the spec of an
    # existing item it could see is not this ticket; this re-check also
    # covers a plan built without item identities, and an R-CONVERGE item.
    # A locator-note key that holds other text rolls the item's transaction
    # back (IMP-B-N6): no note, no spec and no link for it, and one error,
    # reported after the rollback. The locator note is the first write in
    # the transaction, so nothing is tallied before that rollback.
    specs: list[dict[str, Any]] = []
    converged_ids = {id(item) for item in converged}

    def note_and_spec(item: PlannedItem) -> PlannedItem:
        nonlocal depends_written
        if item.origin != "roadmap":
            return item
        converging = id(item) in converged_ids
        try:
            with lg.transaction():
                item, reason = _checked_ticket(lg, item)
                if reason is not None:
                    _report_once(plan, item, f"{reason} ({item.item_id})")
                    return item
                outcome = _write_also_at(lg, item, actor)
                if not (outcome is None and item.item_id in noted):
                    count(outcome)
                if converging:
                    # IMP-B-N4: an R-CONVERGE item keeps its planned
                    # ``item.linked`` events (an ``--initiative`` link),
                    # written only after the identity check found the item
                    # is this ticket.
                    for link in _write_planned_links(lg, item, actor):
                        count(link)
                if item.spec is not None:
                    event, written = set_spec(
                        _InOpenTransaction(lg), item.item_id, item.spec,
                        source=also_at_locator(item), source_rev=item.spec_source_rev, **actor,
                    )
                    specs.append({
                        "item_id": item.item_id, "version": event.payload["version"],
                        "written": written, "event_id": event.id,
                    })
                # D6: only after the identity check above; a held item is never gated.
                links, skipped = _write_depends(
                    lg, item, actor, planned_gates.get(item.item_id, set()), withheld)
                for key, outcome in links:
                    if key in depends_counted:
                        continue
                    if count(outcome):
                        depends_written += 1
                depends_skipped.extend(row for row in skipped if row not in depends_skipped)
        except _AlsoAtConflict as conflict:
            if conflict.message not in errors:
                errors.append(conflict.message)
            return _without_spec(item, conflict.message)
        return item

    plan.items = [note_and_spec(item) for item in plan.items]
    plan.skipped_existing = [note_and_spec(item) for item in plan.skipped_existing]
    stubs = [pointer_stub(item.item_id) for item in plan.items]
    return ApplyResult(
        items=plan.items,
        events=events,
        appended=appended,
        existing=existing,
        stubs=stubs,
        specs=specs,
        errors=errors,
        depends_written=depends_written,
        depends_skipped=depends_skipped,
    )


class _MintRefused(Exception):
    """The store refused a roadmap ticket's creation as a conflict."""

    def __init__(self, item: PlannedItem) -> None:
        super().__init__(item.item_id)
        self.item = item


class _Stage:
    """The results of one mint transaction, held apart until it commits.
    ``base`` is the apply's event-key -> id map; this stage's own appends go
    to ``before`` and merge into it only on commit."""

    def __init__(self, base: Mapping[str, int]) -> None:
        self.base = base
        self.before: dict[str, int] = {}
        self.events: list[Event] = []
        self.appended = 0
        self.existing = 0
        self.errors: list[str] = []
        self.kept: list[PlannedItem] = []
        self.noted: set[str] = set()
        self.depends_written = 0
        self.depends_counted: set[str] = set()
        self.depends_skipped: list[dict[str, str]] = []

    def known(self, key: str | None) -> int | None:
        return self.before.get(key, self.base.get(key))

    def count(self, outcome: Event | str | None) -> bool:
        if isinstance(outcome, str):
            if outcome not in self.errors:
                self.errors.append(outcome)
        elif outcome is None or self.known(outcome.idempotency_key) == outcome.id:
            self.existing += 1
        else:
            self.appended += 1
            self.before[outcome.idempotency_key] = outcome.id
            self.events.append(outcome)
            return True
        return False


def _mint_groups(items: Sequence[PlannedItem]) -> list[list[PlannedItem]]:
    """``items`` as mint groups, gates first (D10).

    A ticket that names a gate minted by the same plan comes after it. The
    members of a strongly connected component (a Depends-on cycle) form one
    group, minted in one transaction, at the component's place. Items with no
    same-plan edge keep text order, and a group lists its members in text order.
    """
    position = {item.item_id: n for n, item in enumerate(items)}
    edges: list[list[int]] = []
    for n, item in enumerate(items):
        gates: list[int] = []
        for token in item.depends:
            for candidate in (f"rm-{token}", token):
                if candidate in position:
                    if position[candidate] != n:
                        gates.append(position[candidate])
                    break
        edges.append(gates)
    index: dict[int, int] = {}
    low: dict[int, int] = {}
    stack: list[int] = []
    on_stack: set[int] = set()
    components: list[list[int]] = []

    def visit(node: int) -> None:
        index[node] = low[node] = len(index)
        stack.append(node)
        on_stack.add(node)
        for gate in edges[node]:
            if gate not in index:
                visit(gate)
                low[node] = min(low[node], low[gate])
            elif gate in on_stack:
                low[node] = min(low[node], index[gate])
        if low[node] == index[node]:
            members: list[int] = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                members.append(member)
                if member == node:
                    break
            components.append(sorted(members))

    for node in range(len(items)):
        if node not in index:
            visit(node)
    owner = {member: n for n, members in enumerate(components) for member in members}
    waiting = {
        n: {owner[gate] for member in members for gate in edges[member]} - {n}
        for n, members in enumerate(components)
    }
    groups: list[list[PlannedItem]] = []
    done: set[int] = set()
    while waiting:
        ready = [n for n, gates in waiting.items() if gates <= done]
        chosen = min(ready, key=lambda n: components[n][0])
        del waiting[chosen]
        done.add(chosen)
        groups.append([items[member] for member in components[chosen]])
    return groups


class _InOpenTransaction:
    """``lg`` as ``set_spec`` sees it while apply holds ``lg.transaction()``.

    ``Ledger.transaction()`` refuses to nest, and ``set_spec`` opens one of
    its own. This view's ``transaction()`` joins the transaction already open
    on ``lg`` instead; every other attribute is ``lg``'s. Inside an open
    transaction ``append`` does not commit, so the spec's read, version and
    append run under apply's write lock and commit or roll back with the
    rest of the item. Refuses when no transaction is open.
    """

    def __init__(self, lg: Ledger) -> None:
        self._lg = lg

    @contextmanager
    def transaction(self) -> Iterator[None]:
        if not getattr(self._lg, "_in_batch", False):
            raise RuntimeError("set_spec joined no open ledger transaction")
        yield

    def __getattr__(self, name: str) -> Any:
        return getattr(self._lg, name)


def also_at_locator(item: PlannedItem) -> str:
    """The stable LS1R locator ``<rel>#<ID>``: the roadmap file as the importer
    writes it, and the bare row id. Unlike the spec ``source`` it carries no
    line or file hash, so editing or moving a roadmap writes no new note. The
    text comes from ``ledger_import.locator``, the one grammar that
    ``row-item.sh ensure --source`` also checks against."""
    return also_at_locator_text(source_rel(item.source), _row_id(item.item_id))


class _AlsoAtConflict(Exception):
    """A roadmap item's ``also at`` locator-note key holds another event or
    other text (IMP-B-N6). Raised inside the caller's transaction so it rolls
    back: nothing for the item commits and no spec is written. ``message`` is
    the error apply reports after the rollback."""

    def __init__(self, item: PlannedItem, message: str) -> None:
        super().__init__(message)
        self.item = item
        self.message = message


def _write_also_at(
    lg: Ledger, item: PlannedItem, actor: Mapping[str, str | None],
) -> Event | None:
    """Write ``also at <locator>`` on ``item`` inside the caller's open
    transaction; the event, or ``None`` when the item already holds that key
    with that text (whatever its attribution, so no replay conflict is ever
    provoked).

    A key held by any other event or text (``_also_at_conflict``) raises
    ``_AlsoAtConflict`` (``also-at note conflict on <ID>: <key>``), which
    rolls back the caller's transaction. Both callers (the mint transaction
    and the per-item note and spec transaction) hold the write lock (``BEGIN
    IMMEDIATE``), so the key read here cannot change before the append:
    there is no re-read. apply's preflight refuses a plan with a conflict
    before either runs, so this raise is the backstop for a key planted
    after the preflight.
    """
    conflict = _also_at_conflict(lg, item)
    if conflict is not None:
        raise _AlsoAtConflict(item, conflict)
    locator = also_at_locator(item)
    key = also_at_key(item.item_id, locator)
    if lg.event_by_key(key) is not None:
        return None
    return lg.append(
        kind="item.note", payload={"text": f"also at {locator}"}, item_id=item.item_id,
        idempotency_key=key, channel=ROADMAP_CHANNEL,
        provenance_class=PROVENANCE_CLASS, **actor,
    )


def _also_at_conflict(lg: Ledger, item: PlannedItem) -> str | None:
    """The error ``also-at note conflict on <ID>: <key>`` when ``item``'s
    ``also at`` locator-note key, read from the live ledger, holds anything
    but this item's own note with this text; None when the key is free or
    holds that note (whatever its attribution). The one predicate for apply's
    preflight and ``_write_also_at``."""
    locator = also_at_locator(item)
    key = also_at_key(item.item_id, locator)
    held = lg.event_by_key(key)
    if held is None or (held.kind == "item.note" and held.item_id == item.item_id
                        and held.payload.get("text") == f"also at {locator}"):
        return None
    return f"also-at note conflict on {item.item_id}: {key}"


def _also_at_conflicts(lg: Ledger, plan: Plan) -> list[tuple[PlannedItem, str]]:
    """apply's preflight (IMP-B-N6): each selected roadmap ticket whose
    ``also at`` locator-note key holds anything but its own note, with its
    error, in plan order; writes nothing.

    It reads the live ledger by key (``event_by_key``) for every roadmap
    ticket in ``plan.items`` and ``plan.skipped_existing`` that the plan
    does not hold as another item's (``held``): the tickets apply would
    write a locator note on. ``plan.existing_locator_notes`` is not read: it
    is keyed by item id, so it misses a key that another item holds.
    """
    conflicts: list[tuple[PlannedItem, str]] = []
    for item in (*plan.items, *plan.skipped_existing):
        if item.origin != "roadmap" or item.held:
            continue
        message = _also_at_conflict(lg, item)
        if message is not None:
            conflicts.append((item, message))
    return conflicts


def _refused_apply(plan: Plan, conflicts: Sequence[tuple[PlannedItem, str]]) -> ApplyResult:
    """The result of an apply its preflight refused: nothing was written.

    ``errors`` names every conflict once, and the result's ``items`` (the
    items apply minted) is empty. The Plan is left untouched: its items and
    existing tickets stay as planned and none is marked ``held``, so the
    same Plan applied again runs the preflight over every selected ticket
    and is refused again. The result's ``skipped_existing`` reports an
    existing ticket whose key conflicts with the conflict as the reason it
    got no spec, as the per-item rollback reports it.
    """
    reasons = {id(item): message for item, message in conflicts}
    reported = [
        _without_spec(item, reasons[id(item)]) if id(item) in reasons else item
        for item in plan.skipped_existing
    ]
    errors: list[str] = []
    for _item, message in conflicts:
        if message not in errors:
            errors.append(message)
    return ApplyResult(items=[], events=[], appended=0, existing=0, stubs=[], errors=errors,
                       skipped_existing=reported)


def _write_planned_links(
    lg: Ledger, item: PlannedItem, actor: Mapping[str, str | None],
) -> list[Event | None]:
    """Append ``item``'s planned ``item.linked`` events (an
    ``--initiative`` link) inside the caller's open transaction; per event,
    the new event, or None when its key already holds the same link (kind,
    item, rel and target; attribution and ``source`` are not compared, so
    another actor's equal link is found). A key held by any other event
    raises ``IdempotencyConflict``, which rolls back the caller's
    transaction (fail closed: a foreign event is never counted as the link).
    """
    outcomes: list[Event | None] = []
    for planned in item.events:
        if planned.kind != "item.linked":
            continue
        held = lg.event_by_key(planned.idempotency_key)
        if held is not None:
            if not (held.kind == planned.kind and held.item_id == planned.item_id
                    and held.payload.get("rel") == planned.payload.get("rel")
                    and held.payload.get("target") == planned.payload.get("target")):
                raise IdempotencyConflict(
                    f"idempotency_key {planned.idempotency_key!r} already recorded as a "
                    f"different event: {held.kind} on {held.item_id!r}, not the planned "
                    f"{planned.payload.get('rel')} link from {planned.item_id} to "
                    f"{planned.payload.get('target')}")
            outcomes.append(None)
            continue
        outcomes.append(lg.append(
            kind=planned.kind, payload=planned.payload, item_id=planned.item_id,
            idempotency_key=planned.idempotency_key,
            channel=ROADMAP_CHANNEL if item.origin == "roadmap" else CHANNEL,
            provenance_class=PROVENANCE_CLASS, **actor,
        ))
    return outcomes


def _live_gate(lg: Ledger, token: str) -> str | None:
    """The ledger item a Depends-on id names: ``rm-X`` when that exists, else
    ``X`` (the order ``_resolve_roadmap_item`` uses), read from the ledger now."""
    for candidate in (f"rm-{token}", token):
        if lg.item(candidate) is not None:
            return candidate
    return None


def _is_depends_link(event: Event, gate: str, gated: str) -> bool:
    """True when ``event`` is the ``blocks`` link ``depends_key(gate, gated)``
    names: an ``item.linked`` on the gate, ``rel: blocks``, ``target`` the gated
    item. Its ``source`` locator and attribution are not compared, so a moved
    ticket or another actor's re-import still finds its link."""
    return (
        event.kind == "item.linked"
        and event.item_id == gate
        and event.payload.get("rel") == "blocks"
        and event.payload.get("target") == gated
    )


def _write_depends(
    lg: Ledger, item: PlannedItem, actor: Mapping[str, str | None], planned: Iterable[str],
    withheld: Mapping[str, str],
) -> tuple[list[tuple[str, Event | None]], list[dict[str, str]]]:
    """Append ``item``'s Depends-on links and its one unresolved-ids note.

    Run inside the caller's open transaction, so every gate is re-resolved
    under the write lock: a link goes onto a gate item that exists now,
    never onto a missing one. Returns ``(key, event-or-None)`` per write
    attempted (None: the key already holds the expected link) and the gates the
    plan resolved (``planned``) that are gone now. A ticket naming its own id
    writes nothing. A link key held by any other event raises
    ``IdempotencyConflict``, which rolls back the caller's transaction.

    The note names every id that resolves to nothing, and every prose word
    (``depends_prose``) that names a live item: such a word is never a gate,
    and the note shows the author it was read as prose. An id naming a
    ``withheld`` item (a roadmap gate an ``also at`` conflict rolled back this
    run, or a ticket held behind one) is in the roadmap, so the note never
    names it; it gets no link either, and a re-run links it once it is minted.
    """
    locator = also_at_locator(item)
    gated = item.item_id
    written: list[tuple[str, Event | None]] = []
    resolved: set[str] = set()
    unresolved: list[str] = []
    for token in item.depends:
        if token == _row_id(gated):
            continue
        gate = _live_gate(lg, token)
        if gate is None:
            if not any(candidate in withheld for candidate in (f"rm-{token}", token)):
                unresolved.append(token)
            continue
        resolved.add(gate)
        key = depends_key(gate, gated)
        held = lg.event_by_key(key)
        if held is not None:
            if not _is_depends_link(held, gate, gated):
                # Fail closed: a foreign event under the key is not this link,
                # and counting it as written would leave the gated ticket ready.
                raise IdempotencyConflict(
                    f"idempotency_key {key!r} already recorded as a different event: "
                    f"{held.kind} on {held.item_id!r}, not an item.linked blocks link "
                    f"from {gate} to {gated}")
            written.append((key, None))
            continue
        written.append((key, lg.append(
            kind="item.linked",
            payload={"rel": "blocks", "target": gated, "source": locator},
            item_id=gate, idempotency_key=key, channel=ROADMAP_CHANNEL,
            provenance_class=PROVENANCE_CLASS, **actor,
        )))
    prose = sorted({
        word for word in item.depends_prose
        if word != _row_id(gated) and _live_gate(lg, word) is not None
    })
    if unresolved or prose:
        ids = sorted(unresolved)
        # The key material is the id list alone when no prose word is named,
        # so a note an earlier import wrote keeps its key.
        material = ",".join(ids) + (f";prose:{','.join(prose)}" if prose else "")
        key = (f"import:depends-unresolved:{gated}:"
               f"{hashlib.sha256(material.encode('utf-8')).hexdigest()[:12]}")
        parts = []
        if ids:
            parts.append(f"Depends-on ids not in the ledger: {', '.join(ids)}")
        if prose:
            parts.append(f"Depends-on words read as prose, not as gates: {', '.join(prose)}")
        if lg.event_by_key(key) is not None:
            written.append((key, None))
        else:
            written.append((key, lg.append(
                kind="item.note",
                payload={"text": f"{'; '.join(parts)} (from {locator})",
                         "source": locator},
                item_id=gated, idempotency_key=key, channel=ROADMAP_CHANNEL,
                provenance_class=PROVENANCE_CLASS, **actor,
            )))
    skipped = [
        {"item_id": gated, "gate": gate, "reason": "gate not in the ledger at apply"}
        for gate in sorted(set(planned) - resolved)
    ]
    return written, skipped


def _as_applied(plan: Plan, result: ApplyResult) -> Plan:
    """``plan`` as apply reports it: its items are the items apply minted
    (``result.items``), and its existing tickets are ``result.skipped_existing``
    when the result carries them. A refused apply mints none, reports its
    existing tickets there and leaves the Plan as planned."""
    skipped = plan.skipped_existing if result.skipped_existing is None else result.skipped_existing
    return replace(plan, items=result.items, skipped_existing=skipped)


def format_apply(plan: Plan, result: ApplyResult) -> str:
    lines = [format_plan(_as_applied(plan, result)).rstrip("\n"), "# stubs"]
    if result.stubs:
        lines.extend(result.stubs)
    else:
        lines.append("(none)")
    lines.append(f"# appended\t{result.appended}")
    lines.append(f"# existing\t{result.existing}")
    lines.append(f"# specs-written\t{sum(1 for row in result.specs if row['written'])}")
    lines.append(f"# depends-written\t{result.depends_written}")
    lines.append("# depends-skipped")
    if result.depends_skipped:
        lines.extend(f"{row['item_id']}\t{row['gate']}\t{row['reason']}"
                     for row in result.depends_skipped)
    else:
        lines.append("(none)")
    lines.append("# errors")
    lines.extend(result.errors or ["(none)"])
    return "\n".join(lines) + "\n"


def apply_data(plan: Plan, result: ApplyResult) -> dict[str, Any]:
    payload = plan_data(_as_applied(plan, result))
    written = [row for row in result.specs if row["written"]]
    payload["mode"] = "apply"
    payload["wrote"] = result.appended > 0 or bool(written)
    payload["appended"] = result.appended
    payload["existing"] = result.existing
    payload["stubs"] = result.stubs
    payload["event_ids"] = [event.id for event in result.events]
    payload["specs_written"] = len(written)
    payload["spec_event_ids"] = [row["event_id"] for row in written]
    payload["depends_written"] = result.depends_written
    payload["depends_skipped"] = result.depends_skipped
    payload["errors"] = result.errors
    return payload




__all__ = [
    "CHANNEL",
    "PROVENANCE_CLASS",
    "ApplyResult",
    "Plan",
    "PlannedItem",
    "apply_data",
    "apply_plan",
    "build_plan",
    "clean_title",
    "depends_ids",
    "depends_key",
    "depends_prose",
    "depends_plan",
    "format_apply",
    "format_plan",
    "item_created_event",
    "row_created_event",
    "also_at_key",
    "also_at_locator",
    "also_at_locators",
    "key_encode",
    "locator_note_plan",
    "plan_data",
    "parse_only_ids",
    "pointer_stub",
    "select_only",
    "spec_plan",
    "attach_initiative_links",
    "ImportSelectionError",
    "source_rel",
    "disambiguated_id",
    "source_identity",
    "source_locator",
    "expand_spec_source_rev",
    "valid_source",
]
