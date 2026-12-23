#!/usr/bin/env python3
"""Triage the open ticket items in the ledger before they become the queue. Read-only.

    ledger-triage.py --ledger-db DB [--initiative ID ...] [--seed N]
        [--repos NAME ...] [--prs-file prs.json] [--out FILE.tsv]

Puts every ticket item whose status is not ``closed`` (open, claimed or blocked) in
exactly one class, with the evidence for it, and prints the count per class, every row
of class 5 and a seeded sample of twenty from each other class. It has no write mode and
no apply flag. It writes nothing but the ``--out`` path it is given, and never the ledger.

Classes and precedence. The first rule that holds wins: 1, then 4, then the ambiguity
rules (class 5), then 2, then 3.
  1 done-not-closed         a MERGED pull request names the item's id in its title (below)
  2 live                    the item sits under one of the live initiatives
  3 backlog                 a real ticket outside those initiatives
  4 superseded-or-duplicate a ``duplicate-of`` link, a supersession note, or the same id
                            under a second item, names what replaced it
  5 cannot-tell             an ambiguity rule fired (below), or the rules cannot place it

Class 1 reuses ``scripts/roadmap-status-probe.py`` by import, not a second matcher: its PR
fetch (``gh``) and ``--prs-file`` fixture input, its whole-token id matching
(``id_tokens``, with the Unicode and combining-mark boundary of RF1-PROBE-HARDEN1: ``QX1``
never matches ``QX15``, ``QX1a``, ``QX1-2`` or ``caféQX1``; ``rm-QX1`` is ``QX1``), its
filing-verb rule (a PR whose title opens with file, roadmap, ticket or charter files
tickets and never counts) and its foundry rule (a foundry PR counts only for an item whose
target repo names foundry, and only when its changed files include a path outside
``roadmaps/``). An item's id is its ledger id without a leading ``rm-``; an id that is not
a roadmap id shape (``it-1a2b3c4d5e6f``, a digitless word) cannot be named by a PR title,
so class 1 never holds for it, and the evidence says so. Only the title counts; a PR that
names the id in its body only is a mention, listed in the evidence and never class 1.
A pull request record counts only when it is MERGED: a record whose ``state`` is present
and is not ``MERGED``, or whose ``mergedAt`` is null or empty, is set aside, counted in
the header and never evidence (``gh pr list --state merged`` carries neither field, so
the live fetch is unaffected). Not applied here: the probe's rule that the PR merged after
the ticket's roadmap heading reached the mainline, which needs a roadmap heading time this
report does not have.

The item's target repo is the ``item.created`` payload's ``target_repo`` when it has one,
else the importer's note ``AI-able: <yes|no>; target repo: <text>; size: <text>; ...``
(the first such note, ``<text>`` up to its ``; size:``).

Class 4, in this order, the first that resolves. Each names the item that replaced it:
  - an ``item.linked`` event with ``rel`` ``duplicate-of`` on the item (the latest names
    the item kept);
  - a note line that starts, after whitespace, bullet marks, ``>`` ``*`` ``_`` and an
    optional ``Status:`` label, with ``superseded by``, ``duplicate of``, ``replaced by``
    or ``folded into`` (any case), one space or tab and a target token
    ``[A-Za-z0-9][A-Za-z0-9._-]*`` (trailing ``.,;:`` dropped);
  - the item's id has no ``rm-`` prefix and an item ``rm-<id>`` exists (the roadmap's own
    record binds the id, as in the probe).
A target resolves when it is a ledger item (``<target>``, else ``rm-<target>``) other than
the item itself.

Class 5 rules, each named in the evidence. unknown_status runs first, before class 1; the rest apply after class 1 and class 4:
  unknown_status             the item's status is not open, claimed, blocked or closed
  note_near_miss             a note line mentions superseded, duplicate of, replaced by or
                             folded into but not in the form above
  supersession_target_unknown  a duplicate-of link or a supersession note names a target
                             that is no ledger item, or the item itself
  merge_time_unreadable      a PR names the id in its title and its ``mergedAt`` is not an
                             ISO time with a zone
  foundry_pr_unclear         a foundry PR names the id in its title and the item names no
                             target repo, or the PR record has no ``files``
  anchor_chain_broken        the item's ``child-of`` chain names a missing item or loops,
                             and no live initiative was found before it broke

Live set. By default every ledger item of type ``initiative`` whose status is not closed;
``--initiative ID`` (repeatable, an exact ledger id) replaces that set with the ids given.
The report prints which set was used. An item is under an initiative when the item or an
item above it in its ``child-of`` chain (the ledger's anchor, ``parent_id``) has an
``item.linked`` event with ``rel`` ``item`` naming the initiative, or when an item above it
in that chain is the initiative. A given id that is no initiative item is refused
(``initiative_not_found``); an empty ledger set is refused (``live_set_empty``), because
live and backlog cannot be told apart without one: pass ``--initiative``.

Output. Stdout: the PR source and counts, the initiative set, the count per class, every
class 5 row, then a deterministic sample of twenty (all of them when a class has fewer) from
classes 1 to 4. The sample is the twenty ids whose sha256 of ``<seed>NUL<class>NUL<id>`` sorts
first, listed in id order; ``--seed N`` (an integer, default 0) changes it, and a fixed seed
gives the same bytes on every run. Rows read ``- <id> [<status>] <title> :: <evidence>``.
``--out FILE`` also writes a TSV of every item, UTF-8, ``\\n`` line ends, no clobber (an
existing path is refused), through a temporary file in its directory. First line
``item_id<TAB>status<TAB>class<TAB>class_name<TAB>title<TAB>evidence``; each later line is
exactly six tab-separated fields in item id order: the ledger id, its status, the class
digit 1 to 5, its name, the title and the one-line evidence (tabs, newlines and other
control characters in a title or evidence become a space).

Fail closed (exit 2, one line ``ledger-triage: refused <name>: <detail>`` on stderr, and
nothing else on stdout or at ``--out``): an unreadable ledger (``ledger_unreadable``) or PR
source (the probe's ``pr_fetch_failed``, ``pr_fetch_truncated``, ``prs_file_unreadable``,
``prs_file_missing_repo``, ``pr_record_malformed``), a bad argument (``bad_arguments``), the
initiative refusals above, an ``--out`` that exists or cannot be written. A report is built
whole before anything is printed or written, so a partial classification is never shown as
complete. A fetch failure never falls back to a class: nothing is class 1 without a merged
PR whose id match is boundary-exact.

Writes and writers. The ledger is opened read-only through the vendored
``open_ledger_readonly`` (``mode=ro``; SQLite may add its own ``-wal`` and ``-shm`` files
beside the database, the database bytes and mtime stay unchanged) and only its ``items``
and ``events`` reads are used; the writer paths of the vendored ledger are never imported.
The report is not a snapshot: the ledger is read in a few statements and seats append to it
at any time, and the PR list is read once per repository, so the TSV is a proposal the
owner's apply must re-check, never a record. A stop at any point leaves nothing behind
except a temporary file the ``--out`` write removes; a rerun reads everything again.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

SCRIPT = Path(__file__).resolve()
PROBE_PATH = SCRIPT.with_name("roadmap-status-probe.py")

SAMPLE_SIZE = 20
OPEN_STATUSES = ("open", "claimed", "blocked")
KNOWN_STATUSES = (*OPEN_STATUSES, "closed")
CLASS_NAMES = {
    1: "done-not-closed",
    2: "live",
    3: "backlog",
    4: "superseded-or-duplicate",
    5: "cannot-tell",
}
TSV_HEADER = ("item_id", "status", "class", "class_name", "title", "evidence")
EVIDENCE_MAX = 500

_NOTE_LEAD = re.compile(r"[\s>*_-]*(?:status[ \t]*:[\s*_]*)?", re.I)
_NOTE_STRICT = re.compile(
    r"(?:superseded by|duplicate of|replaced by|folded into)[ \t]+"
    r"(?P<target>[A-Za-z0-9][A-Za-z0-9._-]*)",
    re.I,
)
_NOTE_MENTION = re.compile(r"superseded|duplicate[ -]of|replaced by|folded into", re.I)
_NOTE_TARGET_REPO = re.compile(r"^AI-able:[^;\n]*;\s*target repo:\s*(?P<repo>[^;\n]*?)\s*;\s*size:", re.I | re.M)


class TriageRefusal(Exception):
    """A named refusal: the run stops with exit 2 and one line naming it."""

    def __init__(self, name: str, detail: str = ""):
        self.name = name
        self.detail = detail
        super().__init__(f"{name}: {detail}" if detail else name)


# --- the roadmap status probe, by import ----------------------------------------------


def _load_probe():
    """The probe module, loaded from its file (its name has a hyphen); one instance per process."""
    name = "roadmap_status_probe"
    existing = sys.modules.get(name)
    if existing is not None and getattr(existing, "__file__", None) == str(PROBE_PATH):
        return existing
    spec = importlib.util.spec_from_file_location(name, PROBE_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {PROBE_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


probe = _load_probe()


def _clean(text: str) -> str:
    return probe._clean(str(text))


def _shorten(text: str, limit: int = 70) -> str:
    return probe._shorten(str(text), limit)


# --- the ledger, read-only --------------------------------------------------------------


@dataclass
class LedgerData:
    items: dict  # item_id -> v_items row
    links: dict  # item_id -> [(rel, target, event id)] for rel item and duplicate-of
    notes: dict  # item_id -> [note text]
    created: dict  # item_id -> the first item.created payload


def read_ledger(db: str | None) -> LedgerData:
    """Items, links, notes and created payloads, read-only. Anything short of a clean read is a refusal."""
    if not db:
        raise TriageRefusal("ledger_unreadable", "no ledger database given (--ledger-db or LEDGER_DB)")
    probe._grammar()  # puts skills/_lib on sys.path
    try:
        from ledger.store import open_ledger_readonly

        lg = open_ledger_readonly(Path(db))
        try:
            items = {str(row["item_id"]): row for row in lg.items()}
            links: dict = {}
            for event in lg.events(kind="item.linked"):
                rel = event.payload.get("rel")
                if rel in ("item", "duplicate-of") and event.item_id:
                    links.setdefault(event.item_id, []).append((rel, str(event.payload.get("target")), event.id))
            notes: dict = {}
            for event in lg.events(kind="item.note"):
                if event.item_id and isinstance(event.payload.get("text"), str):
                    notes.setdefault(event.item_id, []).append(event.payload["text"])
            created: dict = {}
            for event in lg.events(kind="item.created"):
                if event.item_id:
                    created.setdefault(event.item_id, event.payload)
        finally:
            lg.close()
    except Exception as exc:  # noqa: BLE001 - every failure to read is the same refusal
        raise TriageRefusal("ledger_unreadable", _clean(f"{type(exc).__name__}: {exc}")) from exc
    return LedgerData(items, links, notes, created)


def live_set(data: LedgerData, explicit) -> tuple[str, list]:
    """(source, initiative ids). ``explicit`` replaces the ledger's open initiatives."""
    initiatives = {iid: row for iid, row in data.items.items() if row.get("type") == "initiative"}
    if explicit:
        ids = list(dict.fromkeys(explicit))
        missing = [iid for iid in ids if iid not in initiatives]
        if missing:
            raise TriageRefusal("initiative_not_found",
                                f"no initiative item in the ledger: {', '.join(missing)}")
        return "explicit --initiative", ids
    ids = sorted(iid for iid, row in initiatives.items() if row.get("status") != "closed")
    if not ids:
        raise TriageRefusal("live_set_empty",
                            "the ledger has no open initiative item; pass --initiative ID")
    return "ledger open initiatives", ids


# --- the pull requests ------------------------------------------------------------------


def _is_merged(record: dict) -> bool:
    """Whether a record may be evidence: a present ``state`` must be MERGED, ``mergedAt`` set."""
    if "state" in record and record["state"] != "MERGED":
        return False
    return record.get("mergedAt") not in (None, "")


def load_prs(args, fetch):
    """(index, repos, kept, set aside): the probe's merged-PR index over the repos."""
    repos = [f"{probe.OWNER}/{name}" for name in (args.repos or probe.DEFAULT_REPOS)]
    if len(set(repos)) != len(repos) or any(
            not re.fullmatch(r"[A-Za-z0-9._-]+", slug.split("/", 1)[1]) for slug in repos):
        raise TriageRefusal("bad_arguments", "--repos names must be distinct repository names")
    if fetch is None:
        fetch = probe.file_fetcher(args.prs_file) if args.prs_file else probe.gh_fetch
    kept: dict = {}
    aside = 0
    for slug in repos:
        records = []
        for record in fetch(slug):
            if isinstance(record, dict) and not _is_merged(record):
                aside += 1
                continue
            records.append(record)
        kept[slug] = records
    return probe.build_pr_index(kept), repos, sum(len(records) for records in kept.values()), aside


def pr_key(item_id: str):
    """The id a PR title can name for this item, or None when it has no roadmap id shape."""
    key = item_id[3:] if item_id.startswith("rm-") else item_id
    importer, _ = probe._grammar()
    if not importer.accept_id(key, prefixed=True) or not probe._id_shaped(key):
        return None
    return key


def _unbound(hit, target: str):
    """(why the hit cannot count, why it cannot be told); ("", "") when it binds."""
    if hit.repo == f"{probe.OWNER}/{probe.FOUNDRY}":
        if not target:
            return "", "a foundry PR names it and the item names no target repo"
        if not probe._names_repo(target, probe.FOUNDRY):
            return f"a foundry PR, and the item's target repo is {_shorten(target, 40)}", ""
        if hit.paths is None:
            return "", "a foundry PR whose changed files are not known"
        if all(path.startswith("roadmaps/") for path in hit.paths):
            return "a foundry PR that touches only roadmaps/", ""
    if hit.merged_at is None:
        return "", f"its merge time {hit.merged!r} is not an ISO time with a zone"
    return "", ""


@dataclass
class PrEvidence:
    titles: list
    bodies: list
    aside: list  # (hit, why it does not count)
    filing: list
    unclear: list  # (hit, why it cannot be told)


def pr_evidence(key, target: str, index) -> PrEvidence:
    found = PrEvidence([], [], [], [], [])
    if key is None:
        return found
    for hit in index.get(key, ()):
        if hit.filing:
            found.filing.append(hit)
            continue
        why, unclear = _unbound(hit, target)
        if unclear and hit.where == "title":
            found.unclear.append((hit, unclear))
        elif why or unclear:
            found.aside.append((hit, why or unclear))
        elif hit.where == "title":
            found.titles.append(hit)
        else:
            found.bodies.append(hit)
    return found


def _label(hit) -> str:
    return f"{hit.repo}#{hit.number}"


# --- classification ---------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    item_id: str
    status: str
    title: str
    cls: int
    evidence: str


class Context:
    def __init__(self, data: LedgerData, index, live: list):
        self.data = data
        self.index = index
        self.live = set(live)

    def target_repo(self, item_id: str) -> str:
        declared = self.data.created.get(item_id, {}).get("target_repo")
        if isinstance(declared, str) and declared.strip():
            return declared.strip()
        for text in self.data.notes.get(item_id, ()):
            match = _NOTE_TARGET_REPO.search(text)
            if match is not None:
                return match.group("repo").strip()
        return ""

    def resolve(self, target: str):
        """The ledger item a named target is: ``target``, else ``rm-target``; None when neither exists."""
        for name in (target, f"rm-{target}"):
            if name in self.data.items:
                return name
        return None

    def describe(self, item_id: str) -> str:
        row = self.data.items[item_id]
        return f"{item_id} ({row.get('type')}, {row.get('status')})"


def _note_findings(texts):
    """(targets named in the strict form, near-miss lines) over a list of notes."""
    targets, near = [], []
    for text in texts:
        for line in text.splitlines():
            rest = line[_NOTE_LEAD.match(line).end():]
            strict = _NOTE_STRICT.match(rest)
            if strict is not None:
                targets.append(strict.group("target").rstrip(".,;:"))
            elif _NOTE_MENTION.search(line):
                near.append(_shorten(line, 80))
    return targets, near


def _annotations(found: PrEvidence) -> str:
    parts = []
    if found.bodies:
        first = found.bodies[0]
        text = f'merged PR {_label(first)} names it in the body only, a mention: "{_shorten(first.title)}"'
        if len(found.bodies) > 1:
            text += f" (+{len(found.bodies) - 1} more)"
        parts.append(text)
    if found.aside:
        hit, why = found.aside[0]
        text = f"merged PR {_label(hit)} names it but does not count: {why}"
        if len(found.aside) > 1:
            text += f" (+{len(found.aside) - 1} more set aside)"
        parts.append(text)
    if found.filing:
        parts.append(f"filing PR {_label(found.filing[0])} names it and does not count")
    return "".join(f"; {part}" for part in parts)


def classify(item_id: str, ctx: Context) -> tuple:
    """(class, evidence) for one non-closed ticket item."""
    data = ctx.data
    row = data.items[item_id]
    status = row.get("status")
    if status not in KNOWN_STATUSES:
        return 5, f"unknown_status: status is {status!r}"
    key = pr_key(item_id)
    found = pr_evidence(key, ctx.target_repo(item_id), ctx.index)
    # 1: a merged PR names the id in its title.
    if found.titles:
        first = found.titles[0]
        text = f'merged PR {_label(first)} names it in the title: "{_shorten(first.title)}"'
        if len(found.titles) > 1:
            text += f" (+{len(found.titles) - 1} more)"
        return 1, text
    ambiguous: list = []
    # 4: replaced by, or a duplicate of, another item.
    replaced = None
    dup_links = [link for link in data.links.get(item_id, ()) if link[0] == "duplicate-of"]
    if dup_links:
        _, target, event = max(dup_links, key=lambda link: link[2])
        kept = target if target in data.items and target != item_id else None
        if kept is not None:
            replaced = f"a duplicate-of link (event {event}) names {ctx.describe(kept)} as the item kept"
        else:
            ambiguous.append(("supersession_target_unknown",
                              f"its duplicate-of link (event {event}) names {target!r}, "
                              f"which is no other ledger item"))
    targets, near = _note_findings(data.notes.get(item_id, ()))
    for target in targets:
        kept = ctx.resolve(target)
        if kept is not None and kept != item_id:
            if replaced is None:
                replaced = f"a note says it is replaced by {ctx.describe(kept)}"
        else:
            ambiguous.append(("supersession_target_unknown",
                              f"a note names {_shorten(target, 40)!r}, which is no other ledger item"))
    if replaced is None and not item_id.startswith("rm-") and f"rm-{item_id}" in data.items:
        replaced = (f"the same id is the roadmap's own item {ctx.describe(f'rm-{item_id}')}, "
                    f"which binds the id")
    if replaced is not None:
        return 4, replaced + _annotations(found)
    for line in near:
        ambiguous.append(("note_near_miss", f"a note line mentions a replacement but names none: {line}"))
    for hit, why in found.unclear:
        name = "merge_time_unreadable" if "merge time" in why else "foundry_pr_unclear"
        ambiguous.append((name, f"merged PR {_label(hit)} names it in the title, but {why}"))
    # 2 and 3: under a live initiative or not.
    chain, flaw = [item_id], None
    seen, node = {item_id}, item_id
    while True:
        parent = data.items[node].get("parent_id")
        if not parent:
            break
        if parent in seen:
            flaw = f"the child-of chain loops at {parent}"
            break
        if parent not in data.items:
            flaw = f"the child-of chain names {parent}, which is no ledger item"
            break
        chain.append(parent)
        seen.add(parent)
        node = parent
    live_hits, other = [], []
    for position, member in enumerate(chain):
        if position and data.items[member].get("type") == "initiative":
            (live_hits if member in ctx.live else other).append(
                f"child-of {' > '.join(chain[:position + 1])}" + ("" if member in ctx.live else " (not live)"))
        for rel, target, _ in data.links.get(member, ()):
            if rel != "item" or data.items.get(target, {}).get("type") != "initiative":
                continue
            where = "link --rel item" if member == item_id else f"{member} (above it) link --rel item"
            (live_hits if target in ctx.live else other).append(
                f"{where} {target}" + ("" if target in ctx.live else " (not live)"))
    if not live_hits and flaw is not None:
        ambiguous.append(("anchor_chain_broken", flaw))
    if ambiguous:
        return 5, "; ".join(f"{name}: {detail}" for name, detail in ambiguous) + _annotations(found)
    note = ""
    if key is None:
        note = f"; its id {item_id} has no roadmap id shape, so no PR title can name it"
    if live_hits:
        return 2, f"under live initiative: {live_hits[0]}" + (f" (+{len(live_hits) - 1} more)" if len(live_hits) > 1 else "") + note + _annotations(found)
    text = "no merged PR names it in a title, and it is under no live initiative"
    if other:
        text += f" (under non-live: {'; '.join(other[:3])})"
    return 3, text + note + _annotations(found)


def classify_all(data: LedgerData, index, live: list) -> list:
    ctx = Context(data, index, live)
    rows = []
    for item_id in sorted(data.items):
        item = data.items[item_id]
        if item.get("type") != "ticket" or item.get("status") == "closed":
            continue
        cls, evidence = classify(item_id, ctx)
        rows.append(Row(item_id, str(item.get("status")), _clean(item.get("title") or ""), cls,
                        _clean(evidence)[:EVIDENCE_MAX]))
    return rows


# --- output -----------------------------------------------------------------------------


def sample(rows: list, seed: int, cls: int, size: int = SAMPLE_SIZE) -> list:
    """The ``size`` rows of ``cls`` whose sha256 of ``seed NUL cls NUL id`` sorts first, in id order."""
    pool = [row for row in rows if row.cls == cls]
    ranked = sorted(pool, key=lambda row: (
        hashlib.sha256(f"{seed}\0{cls}\0{row.item_id}".encode("utf-8")).hexdigest(), row.item_id))
    return sorted(ranked[:size], key=lambda row: row.item_id)


def _line(row: Row) -> str:
    return f"- {row.item_id} [{row.status}] {_shorten(row.title, 100)} :: {row.evidence}"


def format_report(rows, header_lines, seed: int) -> str:
    counts = {cls: sum(1 for row in rows if row.cls == cls) for cls in CLASS_NAMES}
    out = list(header_lines)
    out.append("")
    out.append("class  name                     count")
    for cls, name in CLASS_NAMES.items():
        out.append(f"{cls:<6} {name:<24} {counts[cls]}")
    out.append(f"total  {'':<24} {len(rows)}")
    out.append("")
    out.append(f"## class 5 cannot-tell: all {counts[5]}")
    out.extend(_line(row) for row in rows if row.cls == 5)
    if not counts[5]:
        out.append("(none)")
    for cls in (1, 2, 3, 4):
        picked = sample(rows, seed, cls)
        out.append("")
        out.append(f"## class {cls} {CLASS_NAMES[cls]}: sample of {len(picked)} of {counts[cls]} (seed {seed})")
        out.extend(_line(row) for row in picked)
        if not picked:
            out.append("(none)")
    return "\n".join(out) + "\n"


def tsv_text(rows) -> str:
    lines = ["\t".join(TSV_HEADER)]
    for row in rows:
        lines.append("\t".join((row.item_id, row.status, str(row.cls), CLASS_NAMES[row.cls],
                                row.title, row.evidence)))
    return "\n".join(lines) + "\n"


# --- command line -----------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # a usage error is one named refusal, not a usage dump
        raise TriageRefusal("bad_arguments", _clean(message))


def parse_args(argv):
    parser = _Parser(prog="ledger-triage", description=__doc__.split("\n")[0], allow_abbrev=False)
    parser.add_argument("--ledger-db", help="the ledger database to read (default $LEDGER_DB)")
    parser.add_argument("--initiative", action="append", metavar="ID",
                        help="a live initiative item id; repeat for more; replaces the ledger's open initiatives")
    parser.add_argument("--seed", type=int, default=0, help="seed of the per-class sample (default 0)")
    parser.add_argument("--repos", nargs="+", metavar="NAME",
                        help=f"repositories under {probe.OWNER} (default {' '.join(probe.DEFAULT_REPOS)})")
    parser.add_argument("--prs-file", help="read merged PRs from this JSON file ({'owner/repo': [PR, ...]}) instead of gh")
    parser.add_argument("--out", help="write the TSV of every item here (never overwrites)")
    return parser.parse_args(argv)


def run(args, fetch=None):
    """(report text, TSV text); nothing is printed or written here."""
    data = read_ledger(args.ledger_db or os.environ.get("LEDGER_DB"))
    source, live = live_set(data, args.initiative)
    index, repos, kept, aside = load_prs(args, fetch)
    rows = classify_all(data, index, live)
    statuses = {name: sum(1 for row in rows if row.status == name) for name in OPEN_STATUSES}
    pr_source = f"prs-file {args.prs_file}" if args.prs_file else "gh pr list --state merged"
    header = [
        f"ledger-triage: {len(rows)} non-closed ticket items "
        f"({', '.join(f'{n} {name}' for name, n in statuses.items())})",
        f"PR source: {pr_source}; repos {', '.join(repos)}; {kept} merged records used, "
        f"{aside} set aside as not merged",
        f"initiative set used: {source}, {len(live)}: {', '.join(live)}",
    ]
    return format_report(rows, header, args.seed), tsv_text(rows)


def main(argv=None, fetch=None) -> int:
    try:
        args = parse_args(sys.argv[1:] if argv is None else argv)
        report, tsv = run(args, fetch)
        if args.out:
            probe.write_new(Path(args.out), tsv)
        sys.stdout.write(report)
    except (TriageRefusal, probe.ProbeRefusal) as refusal:
        print(f"ledger-triage: refused {refusal.name}: {_clean(refusal.detail)}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
