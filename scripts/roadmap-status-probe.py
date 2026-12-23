#!/usr/bin/env python3
"""Propose DONE, DEAD or OPEN for every unmarked roadmap ticket; stamp the confirmed ones.

Probe mode (the default) reads a foundry checkout, the merged pull requests of
five repositories and the ledger, prints one table per roadmap file and writes
nothing but the proposals file it is asked for:

    roadmap-status-probe.py --foundry DIR --ledger-db DB [--since 2026-10-20]
        [--exclude wave-current.md --exclude needs-you.md] [--files roadmaps/x.md ...]
        [--repos claude-toolkit foundry skills ledger dotfiles-core]
        [--prs-file prs.json] [--out proposals.tsv]

Stamp mode writes one line under each confirmed ticket and changes no other byte of the
roadmap; it also keeps each stamped file as it was before at a
``roadmaps/.stamp-displaced-<pid>-<hex>.bak`` name it prints (see Writes below):

    roadmap-status-probe.py --stamp confirmed.tsv --foundry DIR [--date 2026-11-08]

Which files are in scope. Every ``roadmaps/*.md`` of the foundry checkout that a
commit changed since ``--since`` (``git log --since``), minus the ``--exclude``
patterns (fnmatch, matched against the file name). ``--files`` names files
(relative to the foundry root) instead and skips the git selection. Git's
path list is kept as Git gives it, not filtered through the file system: a path
is left out only when no directory entry exists at it (``lstat``; a file deleted
since), so a committed symlink, dangling or not, reaches the no-follow reader and
is refused (``file_symlink``, see Paths), never silently dropped.

Ticket grammar. The roadmap importer's (``skills/_lib/ledger_import/importer.py``),
used by import: ``scan_roadmap`` finds ``### Ticket: ID - title``,
``### Ticket: lead ID - title``, and, under ``## Tickets``, ``### ID - title`` and
``### ID: title`` headings, and ``accept_id`` decides what an id is. Fenced lines
never count. Table rows under ``## Tickets`` whose table has an ``ID`` or ``#``
column are read here (the importer leaves table cells to a caller-supplied
parser): the row's id cell is the id. A ``Ticket:`` heading without an id is
reported as SKIP, never as OPEN. Two rules are the probe's own:
  - A level-3 heading ``### <ID> — <title>`` (the id, one space, an em dash, one
    space, a title; no ``Ticket:`` word) that the importer did not take is a
    ticket wherever it stands, when ``<ID>`` has the id shape: a file that heads
    its tickets ``### EJF1 — Pointer pass ...`` outside a ``## Tickets`` section
    is read. Near misses are not tickets: a lower-case id, a hyphen or en dash
    for the em dash, two spaces, no title, level 2 or 4, a fenced line, a plain
    word, a ``RM-`` id.
  - The id shape: an id ``accept_id`` takes that carries a digit or a hyphen
    (``EJF1``, ``SL12a``, ``RECONCILE-PATH``). A ``Ticket:`` heading whose id
    token is a plain word (``### Ticket: toolkit CI — ...``, ``ALL``) is reported
    as SKIP, never probed.

Already marked, so not probed. A ticket is out of scope when any of these holds
(the count per file is printed, so nothing vanishes silently):
  1. its heading carries DONE, COMPLETE, COMPLETED or ARCHIVED (importer rule);
  2. its body has an unfenced ``>`` quote naming one of those words, or a
     ``- DONE`` bullet (importer rule); a body the importer closes by its last
     Status line is reported under 4;
  3. the file's header quote says the whole wave is done (importer rule);
  4. its body has an unfenced Status line: ``Status:``, ``- Status:``,
     ``- **Status:**``, ``**Status:**``, ``**STATUS: ...``, ``**Status 2026-10-24:**``;
  5. its body has an unfenced bullet, quote or bold-led line that starts with
     done, resolved, closed, landed, shipped, superseded, withdrawn, abandoned or
     obsolete (``- Done``, ``- **DONE 2026-10-24``, ``- resolved: ...``);
  6. (table rows) a non-empty Status cell, or a completion word anywhere in the row.

Verdicts, in this order:
  DONE  completion evidence bound to this ticket: the ledger item that binds the
        id is closed, or a merged pull request that binds (below) names the id
        in its title. ``rm-<id>`` is the roadmap's own ledger item, so when it
        exists it binds the id and a bare ``<id>`` item (another queue's record
        of the same short id) is not counted; a bare item binds only when there
        is no ``rm-<id>``. A pull request whose title opens with a filing verb
        (file, roadmap, ticket, charter) files tickets rather than finishing
        them: it is listed on an OPEN row and never counts.
  DEAD  the file's header quote or Status line says SUPERSEDED, WITHDRAWN,
        ABANDONED, OBSOLETE, DEAD or CANCELLED (capitals), or a later ticket's
        text says it supersedes or replaces this id ("later": further down the
        same file, or in a file whose dated name is later). "Its target no
        longer exists" is NOT derived: a ticket often names the file it will
        create, so a missing target cannot tell gone from not yet built.
  WEAK  a merged pull request that binds names the id in its body only: a
        mention, not completion evidence. Never written to the proposals file.
  OPEN  none of the above; a hit that does not bind is named with its reason.
  SKIP  the probe cannot attribute evidence: the id heads more than one ticket
        among the in-scope files, the ticket has no id, its id token is a plain
        word, or the file has an unclosed fence. Never written to the proposals
        file.

A pull request binds to a ticket only when every rule holds; evidence the rules
cannot decide does not bind, so it is never DONE:
  1. It merged after the ticket's heading line reached the mainline of the
     scanned history. ``git blame --first-parent --line-porcelain --contents -``
     over the bytes the probe read names the first-parent commit that
     introduced the heading line: a line a merge brought in is blamed on the
     merge commit, never on the side-branch commit that wrote it, whose
     committer time a merge keeps and which says nothing about when the line
     reached the mainline. The pull request's ``mergedAt`` (an ISO time with a
     zone) must be strictly later than that first-parent commit's committer
     time. A heading line that is not committed, a file Git cannot blame, or a
     ``mergedAt`` that is not an ISO time with a zone binds nothing.
  2. A foundry pull request binds only to a ticket whose ``Target repo`` field
     names foundry, and only when its changed files (``files``, fetched for the
     foundry repository) include a path outside ``roadmaps/``. A foundry record
     without ``files`` binds nothing; a ``files`` value that is not a list of
     ``{"path": str}`` objects is refused (``pr_record_malformed``).

DEAD candidates from a Status line. A ticket already marked by a Status line is
not probed, but when its last unfenced Status line's value starts with
``parked``, ``superseded`` or ``folded into`` (any case, after any ``*``) it is
listed as DEAD in the table, a candidate, and counted apart. It is never written
to the proposals file: it already has a Status line, so a stamp would refuse it.

An id matches a pull request only as a whole token: ``LS1`` does not match
``LS10``, ``LS1R``, ``LS1a``, ``LS1-2``, ``caféLS1`` or ``LS1é``; ``rm-LS1``
matches ``LS1``. The characters on either side of a token are neither a letter,
a digit nor ``_`` in the Unicode sense, and a combining mark right before or
right after it blocks it too (a decomposed ``café`` is the same word).

Fail closed (exit 2, ``roadmap-status-probe: refused <name>: <detail>`` on
stderr): an unreadable ledger, a failed, truncated or malformed pull request
fetch, an unreadable file, a bad confirmed row. Nothing falls back to OPEN.

Writes. Probe mode writes only ``--out`` (no-clobber: an existing path is
refused; written through a temporary file in the same directory). It opens the
ledger read-only; SQLite may add its ``-wal`` and ``-shm`` files beside the
database, the database bytes stay unchanged. Stamp mode validates every row
against every file first and writes only if all pass. Per file it moves the
file aside, compares the moved bytes with the bytes it scanned and installs the
stamped file only if they match (see the writers paragraph below). The moved
file is kept, never removed: for each stamped file the run prints one line
naming ``roadmaps/.stamp-displaced-<pid>-<hex>.bak``, which holds the file as it
was before the stamp. Delete those files once the stamped files are checked.

Paths. A roadmap is opened relative to a directory descriptor for the foundry's
``roadmaps`` directory, which is itself opened from the foundry root with
``O_NOFOLLOW``; a symlinked ``roadmaps`` directory or a symlinked file is refused
(``file_symlink``), so no read or replacement leaves the foundry checkout. The
foundry root is the trusted directory the operator names.

Failure path and writers (stamp mode). Per file there are two steps that
change the directory: moving the file aside to its ``.stamp-displaced-*.bak``
name, then linking the stamped file in at the file's name. The second is the
irreversible one: once it has run, the file is stamped. Between the two the
file's name is empty. If anything stops the run there (a refusal, an error, or
an interrupt such as Ctrl-C), the moved file is linked back to its name without
replacing anything, so the name holds the bytes it held at the move and nothing
was stamped; only
when that link back fails (something else now holds the name, or hard links
fail here) is the file left at the ``.bak`` name, and the refusal, or for an
interrupt a line on stderr, names it. An interrupt that lands while a refusal's
own link back is running is handled the same way: the rollback stays armed until
that link back has finished and its refusal is raised. A second interrupt that
lands while the rollback's own link back runs stops it; a line on stderr then names
the ``.bak`` before the first interrupt escapes. A stop between files
leaves the earlier files stamped, each with its ``.bak`` kept, and the later ones
byte-identical. The
rerun with the same confirmed file is safe: a ticket whose body already holds the
exact Status line about to be written is matched by id, before its line number
is compared (stamping moves every later heading down), and is left alone; the
remaining rows are stamped. A rerun with a different date is refused, as
``already_has_status``, or as ``stale_row`` for a ticket an earlier stamp moved
down. A file whose name is empty (left at its named ``.bak``) is refused
(``file_unreadable``) until the operator renames the ``.bak`` back; the rerun
then stamps it. Concurrent writers: stamp sessions are serialized by an
exclusive ``flock`` on the ``roadmaps`` directory descriptor, taken before any
file is read and held until the last replacement, so two sessions cannot
validate and replace over each other; a second session refuses at once
(``stamp_busy``) and is rerun. The lock is advisory and binds only stamp
sessions, so an editor or another tool can write at any moment. The install
therefore never replaces bytes the probe did not read. It renames the file to a
unique ``.stamp-displaced-*.bak`` name inside ``roadmaps/``, compares the moved
bytes with the bytes the stamp was computed from and, on a match, links the new
file into place with ``link`` (which cannot overwrite), then reads the displaced
file once more. On a mismatch it links the moved file back (again without
overwriting) and refuses ``file_changed_during_stamp``, so the newer bytes are in
place and nothing was stamped. If something new already sits at the name, or
appears there while the stamp installs, that file is left alone and the refusal
names the ``.stamp-displaced-*.bak`` file that keeps the displaced bytes. The
displaced file is never removed, so an editor that held it open across the move
and writes through that descriptor later, at any moment, writes into the kept
``.bak``, whose name the run printed; if that write lands before the second read,
the stamped file stays and ``displaced_bytes_changed`` names the ``.bak``. For the
few microseconds between the move and the install the name does not exist, and a
reader that opens it then sees a missing file. The install needs hard links
inside ``roadmaps/``; where the install link fails for any reason but a taken
name it tries the link back, and refuses ``stamp_unwritable``, saying either that
the file was put back or which ``.bak`` keeps it.

Proposals / confirmed file (TSV, UTF-8, ``\\n`` line ends). First line is the
header ``file<TAB>line<TAB>id<TAB>verdict<TAB>evidence``; each later line is
exactly five tab-separated fields: ``roadmaps/<name>.md``, the 1-based heading
line, the id, DONE|DEAD|OPEN, the one-line evidence. WEAK and SKIP rows, table
rows and the DEAD candidates of marked tickets stay in the printed table only. The confirmed file is the
proposals file with rows deleted. Near misses (other header, a blank line, four
or six fields, ``\\r``, a lower-case verdict, a path outside ``roadmaps/``, a
duplicate row, a row whose id is not at that line of that file, a table row, a
ticket that already has a Status line or other mark) each refuse by name.

Stamped line, inserted after the last non-blank line of the ticket's body:
``- Status: <verdict> (<evidence>, stamped <date>)``.
"""
from __future__ import annotations

import argparse
import datetime
import errno
import fcntl
import fnmatch
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "skills" / "_lib"

OWNER = "smithadifd"
DEFAULT_REPOS = ("claude-toolkit", "foundry", "skills", "ledger", "dotfiles-core")
DEFAULT_SINCE = "2026-10-20"
DEFAULT_EXCLUDES = ("wave-current.md", "needs-you.md")
PR_LIMIT = 10000
GH_TIMEOUT_SECONDS = 900
TSV_HEADER = ("file", "line", "id", "verdict", "evidence")
VERDICTS = ("DONE", "DEAD", "OPEN")
TALLY = ("DONE", "WEAK", "DEAD", "OPEN", "SKIP")
FOUNDRY = "foundry"
EVIDENCE_MAX = 500

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FILE_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})\.md$")
_TSV_FILE = re.compile(r"^roadmaps/[^/\t\n\r]+\.md$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_TABLE_SEP = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_STATUS_LINE = re.compile(r"^\s*(?:[-*>]\s+)?(?:\*\*)?status\b(?:\s+[\d(][^:\n]{0,40})?\*{0,2}:", re.I)
_CLOSURE_LINE = re.compile(
    r"^\s*(?:[-*>]\s*(?:\*\*)?|\*\*)"
    r"(?:done|resolved|closed|landed|shipped|superseded|withdrawn|abandoned|obsolete)\b",
    re.I,
)
_DEAD_WORD = re.compile(r"\b(SUPERSEDED|WITHDRAWN|ABANDONED|OBSOLETE|DEAD|CANCELLED)\b")
_FILING_TITLE = re.compile(
    r"^\s*(?:[A-Za-z]+(?:\([^)]*\))?!?:\s*)?(?:file|files|filed|filing|roadmap|roadmaps|"
    r"ticket|tickets|charter|chartering)(?![\w-])",
    re.I,
)
# A Status value that marks the ticket dead: its first word, after any ``*``.
_DEAD_STATUS = re.compile(r"^(?:parked|superseded|folded\s+into)\b", re.I)
_BLAME_HEADER = re.compile(rb"^([0-9a-f]{40}|[0-9a-f]{64}) [0-9]+ ([0-9]+)(?: [0-9]+)?$")


class ProbeRefusal(Exception):
    """A named refusal: the run stops with exit 2 and a line naming it."""

    def __init__(self, name: str, detail: str = ""):
        self.name = name
        self.detail = detail
        super().__init__(f"{name}: {detail}" if detail else name)


# --- the roadmap importer's grammar, by import ---------------------------------

_GRAMMAR = None


def _grammar():
    """The importer module and the table-row splitter; a missing name is a refusal."""
    global _GRAMMAR
    if _GRAMMAR is None:
        if str(LIB) not in sys.path:
            sys.path.insert(0, str(LIB))
        try:
            from ledger_import import importer
            from sot_rows import split_table_row

            for name in ("scan_roadmap", "accept_id", "_ID_PATTERN", "_DONE", "_body_done_rule",
                         "_BODY_DONE_RULES", "read_fields", "TicketCandidate"):
                getattr(importer, name)
        except (ImportError, AttributeError) as exc:
            raise ProbeRefusal("grammar_unavailable", str(exc)) from exc
        _GRAMMAR = (importer, split_table_row)
    return _GRAMMAR


_TOKEN = None


def _token_re():
    """A whole-token id finder built from the importer's own id pattern.

    ``\\w`` on a ``str`` pattern is any Unicode letter or digit, or ``_``: the token
    has none of those on either side, so ``caféLS1`` and ``LS1é`` name nothing.
    """
    global _TOKEN
    if _TOKEN is None:
        importer, _ = _grammar()
        _TOKEN = re.compile(rf"(?<!\w)(?:rm-)?(?P<id>{importer._ID_PATTERN})(?!\w)")
    return _TOKEN


def _is_mark(text: str, index: int) -> bool:
    """Whether ``text[index]`` exists and is a combining mark (Unicode category M*)."""
    return 0 <= index < len(text) and unicodedata.category(text[index]).startswith("M")


def id_tokens(text: str) -> set[str]:
    """The ids ``text`` names as whole tokens. A combining mark right before or right
    after a match (``e`` plus U+0301 before ``LS1``) makes it part of a longer word, so
    the match names nothing; ``re`` cannot test categories, so it is checked here."""
    return {match.group("id") for match in _token_re().finditer(text)
            if not (_is_mark(text, match.start() - 1) or _is_mark(text, match.end()))}


_SUPERSEDES = None


def _supersedes_re():
    """``supersedes|replaces|obsoletes`` followed at once by an id list that ends the clause."""
    global _SUPERSEDES
    if _SUPERSEDES is None:
        importer, _ = _grammar()
        one = rf"(?:rm-)?{importer._ID_PATTERN}"
        _SUPERSEDES = re.compile(
            rf"(?<![A-Za-z0-9_])(?:supersedes|superseding|replaces|replacing|obsoletes)\s+"
            rf"(?:the\s+|tickets?\s+|rows?\s+)?(?P<ids>{one}(?:\s*(?:,|and|&|\+)\s*{one})*)"
            rf"(?=\s*(?:[.;,)\]\u2014\u2013]|$)"
            rf"|\s+(?:and|&|\+)\s+(?:supersedes|superseding|replaces|replacing|obsoletes)(?![A-Za-z0-9_]))",
            re.I,
        )
    return _SUPERSEDES


# --- one roadmap file ------------------------------------------------------------


@dataclass(frozen=True)
class Ticket:
    file: str  # path relative to the foundry root, e.g. roadmaps/x.md
    line: int  # 1-based heading (or table row) line
    id: str  # "" for a heading with no accepted id
    title: str
    kind: str  # heading | table | keyless | plain (a heading whose id token is a plain word)
    marked: str  # "" when unmarked, else the form that marks it
    body: tuple  # unfenced text lines, heading line first, for the supersession scan
    target: str = ""  # the body's last Target repo field, "" when it has none


@dataclass
class FileScan:
    rel: str
    tickets: list
    header_dead: str  # the header line that marks the whole file dead, or ""
    unclosed_fence: int | None
    doc: object
    cands: list  # every heading ticket: the importer's candidates and the probe's own


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", _CONTROL.sub(" ", text)).strip()


def _plain(cell: str) -> str:
    return cell.replace("`", "").replace("*", "").strip()


def _heading_mark(importer, doc, cand) -> str:
    if doc.wave_done:
        return "the file header says the wave is done"
    if cand.heading_done:
        return "the heading carries a completion word"
    body = doc.body(cand)
    rule = importer._body_done_rule(body)
    if rule == "status":
        return "the body carries a Status line"
    if rule in importer._BODY_DONE_RULES:
        return "the body carries a DONE quote or bullet"
    for line in body:
        if line.fenced:
            continue
        if _STATUS_LINE.match(line.text):
            return "the body carries a Status line"
        if _CLOSURE_LINE.match(line.text):
            return "the body carries a closure mark"
    return ""


def _header_dead(doc) -> str:
    for index, line in enumerate(doc.lines):
        if line.heading is not None and line.heading[0] == 3 and not line.fenced:
            break
        if line.fenced:
            continue
        text = line.text.strip()
        if not (text.startswith(">") or _STATUS_LINE.match(line.text)):
            continue
        if _DEAD_WORD.search(text):
            return _clean(text)
    return ""


def _table_tickets(importer, split_table_row, doc, rel):
    found = []
    lines = doc.lines
    index = 0
    while index < len(lines):
        line = lines[index]
        if (line.in_tickets and not line.fenced and line.text.lstrip().startswith("|")
                and index + 1 < len(lines) and not lines[index + 1].fenced
                and _TABLE_SEP.match(lines[index + 1].text) and "-" in lines[index + 1].text):
            header = [cell.strip().lower() for cell in split_table_row(line.text, trim_outer=True)]
            id_col = next((i for i, cell in enumerate(header) if cell in ("id", "#")), None)
            title_col = next((i for i, cell in enumerate(header)
                              if cell in ("item", "idea", "title")), None)
            status_col = next((i for i, cell in enumerate(header) if cell == "status"), None)
            index += 2
            while (index < len(lines) and not lines[index].fenced
                   and lines[index].text.lstrip().startswith("|")):
                if id_col is not None:
                    row = [cell.strip() for cell in
                           split_table_row(lines[index].text, trim_outer=True)]
                    ident = _plain(row[id_col]) if id_col < len(row) else ""
                    if importer.accept_id(ident, prefixed=False):
                        title = _plain(row[title_col]) if title_col is not None and title_col < len(row) else ""
                        marked = ""
                        if status_col is not None and status_col < len(row) and row[status_col].strip():
                            marked = "the table row has a Status cell"
                        elif importer._DONE.search(" ".join(row)):
                            marked = "the table row carries a completion word"
                        found.append(Ticket(rel, index + 1, ident, title, "table", marked,
                                            (lines[index].text,)))
                index += 1
            continue
        index += 1
    return found


def _id_shaped(ident: str) -> bool:
    """The id shape: an id the importer accepts that carries a digit or a hyphen, so a
    plain word such as ``CI`` or ``ALL`` is not a ticket id."""
    return any(char.isdigit() or char == "-" for char in ident)


_EM_HEADING = None


def _em_heading_re():
    """``<ID> — <title>``: the id, one space, an em dash, one space, a title."""
    global _EM_HEADING
    if _EM_HEADING is None:
        importer, _ = _grammar()
        _EM_HEADING = re.compile(rf"(?P<id>{importer._ID_PATTERN}) \u2014 (?P<title>\S.*)")
    return _EM_HEADING


def _em_heading_candidates(importer, doc) -> list:
    """Level-3 ``### <ID> — <title>`` headings the importer did not take, whose id has
    the id shape, as candidates with the importer's body bound (the next unfenced
    heading of level 3 or less)."""
    taken = {cand.source_line for cand in doc.candidates}
    bounds = [i for i, line in enumerate(doc.lines) if line.heading is not None and line.heading[0] <= 3]
    found = []
    for index, line in enumerate(doc.lines):
        if line.fenced or line.heading is None or line.heading[0] != 3 or index + 1 in taken:
            continue
        match = _em_heading_re().fullmatch(line.heading[1])
        if match is None:
            continue
        ident = match.group("id")
        if not importer.accept_id(ident, prefixed=True) or not _id_shaped(ident):
            continue
        end = next((bound for bound in bounds if bound > index), len(doc.lines))
        found.append(importer.TicketCandidate(
            kind="bare", stable_id=ident, title=match.group("title"), heading_text=line.heading[1],
            source_line=index + 1, prefixed=False, heading_done=bool(importer._DONE.search(line.heading[1])),
            body_start=index + 1, body_end=end,
        ))
    return found


def scan_file(text: str, rel: str) -> FileScan:
    importer, split_table_row = _grammar()
    doc = importer.scan_roadmap(text)
    cands = sorted([*doc.candidates, *_em_heading_candidates(importer, doc)],
                   key=lambda cand: cand.source_line)
    tickets = []
    for cand in cands:
        body = tuple(line.text for line in doc.lines[cand.source_line - 1:cand.body_end]
                     if not line.fenced)
        if not cand.stable_id:
            kind = "keyless"
        elif _id_shaped(cand.stable_id):
            kind = "heading"
        else:
            kind = "plain"
        block = doc.body(cand)
        target = importer.read_fields([line.text for line in block],
                                      [line.fenced for line in block]).last("target repo") or ""
        tickets.append(Ticket(
            rel, cand.source_line, cand.stable_id, cand.title, kind,
            _heading_mark(importer, doc, cand), body, target,
        ))
    tickets += _table_tickets(importer, split_table_row, doc, rel)
    tickets.sort(key=lambda ticket: ticket.line)
    return FileScan(rel, tickets, _header_dead(doc), doc.unclosed_fence_line, doc, cands)


# --- which files ----------------------------------------------------------------


def _check_date(value: str, what: str) -> str:
    if not _DATE.match(value):
        raise ProbeRefusal("bad_date", f"{what} must be YYYY-MM-DD, got {value!r}")
    try:
        datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise ProbeRefusal("bad_date", f"{what}: {exc}") from exc
    return value


def select_files(foundry: Path, since: str, excludes) -> list[str]:
    """Every roadmaps/*.md a commit changed since ``since``, minus the excludes.

    Git's lexical list, not filtered through ``is_file()`` (which follows a symlink): a
    path stays while a directory entry exists at it, so the no-follow reader classifies
    or refuses it; only a path with no entry at all (deleted since) is left out.
    """
    _check_date(since, "--since")
    try:
        done = subprocess.run(
            ["git", "-C", str(foundry), "log", f"--since={since}", "--name-only",
             "--pretty=format:", "--", "roadmaps/*.md"],
            capture_output=True, text=True, timeout=300, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProbeRefusal("file_list_failed", str(exc)) from exc
    if done.returncode != 0:
        raise ProbeRefusal("file_list_failed", done.stderr.strip() or f"git exit {done.returncode}")
    chosen = set()
    for raw in done.stdout.splitlines():
        rel = raw.strip()
        path = Path(rel)
        if not rel or path.parent != Path("roadmaps") or path.suffix != ".md":
            continue
        if any(fnmatch.fnmatch(path.name, pattern) for pattern in excludes):
            continue
        if os.path.lexists(foundry / rel):
            chosen.add(rel)
    return sorted(chosen)


def _explicit_files(foundry: Path, names, excludes) -> list[str]:
    chosen = set()
    for name in names:
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or path.parent != Path("roadmaps"):
            raise ProbeRefusal("bad_file", f"{name}: give roadmaps/<name>.md relative to the foundry root")
        if not os.path.lexists(foundry / name):  # a symlink is the no-follow reader's to refuse
            raise ProbeRefusal("file_missing", name)
        if not any(fnmatch.fnmatch(path.name, pattern) for pattern in excludes):
            chosen.add(path.as_posix())
    return sorted(chosen)


def _leaf(rel: str) -> str:
    """The file name of ``roadmaps/<name>.md``; anything else is not a roadmap path."""
    head, _, name = rel.partition("/")
    if head != "roadmaps" or not name or "/" in name or name in (".", ".."):
        raise ProbeRefusal("bad_file", f"{rel}: want roadmaps/<name>.md")
    return name


def _open_roadmaps(foundry: Path) -> int:
    """A descriptor for ``<foundry>/roadmaps``, opened without following a symlink at it."""
    try:
        root = os.open(foundry, os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        raise ProbeRefusal("foundry_missing", f"{foundry}: {exc}") from exc
    try:
        try:
            if stat.S_ISLNK(os.stat("roadmaps", dir_fd=root, follow_symlinks=False).st_mode):
                raise ProbeRefusal("file_symlink", "roadmaps (the directory)")
            return os.open("roadmaps", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ProbeRefusal("file_symlink", "roadmaps (the directory)") from exc
            raise ProbeRefusal("file_unreadable", f"roadmaps: {exc}") from exc
    finally:
        os.close(root)


def _read_leaf(dfd: int, name: str, rel: str) -> bytes:
    """The bytes of one regular, non-symlink file inside the ``roadmaps`` descriptor."""
    try:
        if stat.S_ISLNK(os.stat(name, dir_fd=dfd, follow_symlinks=False).st_mode):
            raise ProbeRefusal("file_symlink", rel)
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ProbeRefusal("file_symlink", rel) from exc
        raise ProbeRefusal("file_unreadable", f"{rel}: {exc}") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ProbeRefusal("file_unreadable", f"{rel}: not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return handle.read()
    except OSError as exc:
        raise ProbeRefusal("file_unreadable", f"{rel}: {exc}") from exc
    finally:
        os.close(fd)


def _read_roadmap(dfd: int, rel: str) -> tuple[bytes, str]:
    raw = _read_leaf(dfd, _leaf(rel), rel)
    try:
        return raw, raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ProbeRefusal("file_unreadable", f"{rel}: {exc}") from exc


# --- when each heading line was added -----------------------------------------------


def heading_times(foundry: Path, scan: FileScan, raw: bytes) -> dict:
    """(file, line) -> when each ticket's heading line was added, as epoch seconds, or
    a string saying why that is unknown.

    ``git blame --contents -`` reads the bytes the probe scanned from stdin, so each
    line number is a line of those bytes, not of whatever the file holds by now.
    ``--first-parent`` makes blame follow first parents only, so a line a merge brought
    in is blamed on the merge commit on the mainline, not on the side-branch commit that
    wrote it: that commit keeps its own committer time through the merge, and its time
    says nothing about when the line reached the mainline. The time is the committer
    time of the first-parent commit that introduced the line. A line that differs from
    the last commit (blamed on the all-zero commit) has no time, and a file Git cannot
    blame gives every heading the same reason.
    """
    wanted = [ticket.line for ticket in scan.tickets]
    if not wanted:
        return {}
    try:
        done = subprocess.run(
            ["git", "-C", str(foundry), "blame", "--first-parent", "--line-porcelain", "--contents", "-",
             "--", scan.rel],
            input=raw, capture_output=True, timeout=300, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {(scan.rel, line): _shorten(f"git blame failed: {exc}", 160) for line in wanted}
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip().splitlines()
        reason = _shorten("git blame failed: " + (detail[0] if detail else f"exit {done.returncode}"), 160)
        return {(scan.rel, line): reason for line in wanted}
    times: dict[int, int] = {}
    uncommitted = set()
    current, zero = None, False
    for line in done.stdout.split(b"\n"):
        if line.startswith(b"\t"):
            current = None
            continue
        header = _BLAME_HEADER.match(line)
        if header is not None:
            current, zero = int(header.group(2)), not header.group(1).strip(b"0")
            if zero:
                uncommitted.add(current)
            continue
        if current is not None and not zero and line.startswith(b"committer-time "):
            value = line[len(b"committer-time "):]
            if value.isdigit():
                times[current] = int(value)
    out = {}
    for number in wanted:
        if number in times:
            out[(scan.rel, number)] = times[number]
        elif number in uncommitted:
            out[(scan.rel, number)] = "the heading line is not committed"
        else:
            out[(scan.rel, number)] = "git blame gave no commit time for the heading line"
    return out


# --- evidence sources -------------------------------------------------------------


def read_ledger(db: str | None) -> dict[str, str]:
    """item id -> status, read-only. Anything short of a clean read is a refusal."""
    if not db:
        raise ProbeRefusal("ledger_unreadable", "no ledger database given (--ledger-db or LEDGER_DB)")
    path = Path(db)
    _grammar()
    try:
        from ledger import store

        lg = store.open_ledger_readonly(path)
        try:
            rows = lg.items()
        finally:
            lg.close()
        return {str(row["item_id"]): str(row["status"]) for row in rows}
    except Exception as exc:  # noqa: BLE001 - every failure to read is the same refusal
        raise ProbeRefusal("ledger_unreadable", f"{type(exc).__name__}: {exc}") from exc


def gh_fetch(slug: str) -> list[dict]:
    """Every merged PR of one repository, paged by gh, in one call."""
    fields = "number,title,body,mergedAt" + (",files" if slug == f"{OWNER}/{FOUNDRY}" else "")
    cmd = ["gh", "pr", "list", "--repo", slug, "--state", "merged", "--limit", str(PR_LIMIT),
           "--json", fields]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=GH_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProbeRefusal("pr_fetch_failed", f"{slug}: {exc}") from exc
    if done.returncode != 0:
        raise ProbeRefusal("pr_fetch_failed", f"{slug}: gh exit {done.returncode}: {done.stderr.strip()[:200]}")
    try:
        records = json.loads(done.stdout)
    except ValueError as exc:
        raise ProbeRefusal("pr_fetch_failed", f"{slug}: gh output is not JSON: {exc}") from exc
    if not isinstance(records, list):
        raise ProbeRefusal("pr_fetch_failed", f"{slug}: gh output is not a list")
    if len(records) >= PR_LIMIT:
        raise ProbeRefusal("pr_fetch_truncated", f"{slug}: {len(records)} records reached the limit {PR_LIMIT}")
    return records


def file_fetcher(path: str):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProbeRefusal("prs_file_unreadable", f"{path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ProbeRefusal("prs_file_unreadable", f"{path}: top level must map repo to a PR list")

    def fetch(slug: str) -> list[dict]:
        if slug not in data:
            raise ProbeRefusal("prs_file_missing_repo", f"{path} has no entry for {slug}")
        records = data[slug]
        if not isinstance(records, list):
            raise ProbeRefusal("prs_file_unreadable", f"{path}: {slug} is not a list")
        return records

    return fetch


@dataclass(frozen=True)
class Hit:
    repo: str
    number: int
    title: str
    where: str  # title | body
    filing: bool
    merged: str = ""  # mergedAt as given
    merged_at: float | None = None  # mergedAt in epoch seconds; None when it is not an ISO time with a zone
    paths: tuple | None = None  # the changed files; None when the record has no ``files``


def _merged_epoch(text: str) -> float | None:
    value = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        when = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    return when.timestamp() if when.tzinfo is not None else None


def _record_paths(slug: str, record: dict) -> tuple | None:
    """The record's changed files, or None when it has no ``files``; a malformed value is refused."""
    if "files" not in record:
        return None
    files = record["files"]
    if not isinstance(files, list) or not all(
            isinstance(entry, dict) and isinstance(entry.get("path"), str) and entry["path"]
            for entry in files):
        raise ProbeRefusal("pr_record_malformed",
                           f"{slug}: files must be a list of {{'path': str}} objects: {record!r}"[:240])
    return tuple(entry["path"] for entry in files)


def build_pr_index(prs_by_repo: dict) -> dict[str, list[Hit]]:
    """id -> the merged PRs naming it, one Hit per PR, title hits before body hits."""
    index: dict[str, list[Hit]] = {}
    order = {slug: n for n, slug in enumerate(prs_by_repo)}
    for slug, records in prs_by_repo.items():
        for record in records:
            if not isinstance(record, dict):
                raise ProbeRefusal("pr_record_malformed", f"{slug}: {record!r}")
            number, title, body, merged = (record.get("number"), record.get("title"),
                                           record.get("body"), record.get("mergedAt"))
            if (isinstance(number, bool) or not isinstance(number, int)
                    or not isinstance(title, str) or not (body is None or isinstance(body, str))
                    or not isinstance(merged, str) or not merged):
                raise ProbeRefusal("pr_record_malformed",
                                   f"{slug}: need int number, str title, str|null body, merged mergedAt: {record!r}"[:240])
            paths = _record_paths(slug, record)
            in_title = id_tokens(title)
            in_body = id_tokens(body or "") - in_title
            filing = bool(_FILING_TITLE.match(title))
            when = _merged_epoch(merged)
            for ident in in_title:
                index.setdefault(ident, []).append(Hit(slug, number, title, "title", filing, merged, when, paths))
            for ident in in_body:
                index.setdefault(ident, []).append(Hit(slug, number, title, "body", filing, merged, when, paths))
    for hits in index.values():
        hits.sort(key=lambda hit: (hit.where != "title", order[hit.repo], hit.number))
    return index


# --- proposals ---------------------------------------------------------------------


@dataclass(frozen=True)
class Proposal:
    file: str
    line: int
    id: str
    title: str
    kind: str
    verdict: str  # DONE | WEAK | DEAD | OPEN | SKIP
    evidence: str
    marked: str = ""  # set on a marked ticket's DEAD candidate: listed, never written to the proposals file


def _file_date(rel: str) -> str:
    match = _FILE_DATE.search(rel)
    return match.group(1) if match else ""


def _later(other: Ticket, ticket: Ticket) -> bool:
    """Strictly later, so a ticket never supersedes itself."""
    if other.file == ticket.file:
        return other.line > ticket.line
    a, b = _file_date(other.file), _file_date(ticket.file)
    return bool(a and b and a > b)


def _supersessions(all_tickets) -> dict[str, list]:
    """id -> (the later ticket that says it supersedes or replaces that id, its line text)."""
    known = {ticket.id for ticket in all_tickets if ticket.id}
    found: dict[str, tuple] = {}
    for other in all_tickets:
        if other.kind != "heading":
            continue
        for text in other.body:
            plain = _plain(text)
            for match in _supersedes_re().finditer(plain):
                for ident in id_tokens(match.group("ids")) & known:
                    found.setdefault(ident, []).append((other, _clean(plain)))
    return found


def _ledger_binding(ledger: dict[str, str], ident: str):
    """The ledger item that binds ``ident`` to its wave, as (name, status) or None, and the
    bare item it outranks, as (name, status) or None.

    ``rm-<id>`` is the roadmap importer's item for this ticket, so it binds the id when it
    exists; a bare ``<id>`` item may be another queue's record of the same short id, so it
    binds only when there is no ``rm-<id>`` item.
    """
    rm = f"rm-{ident}"
    if rm in ledger:
        return (rm, ledger[rm]), ((ident, ledger[ident]) if ident in ledger else None)
    if ident in ledger:
        return (ident, ledger[ident]), None
    return None, None


def _names_repo(text: str, name: str) -> bool:
    """Whether a Target repo value names repository ``name`` (bare or under OWNER) as a whole word."""
    pattern = rf"(?<![\w./-])(?:{re.escape(OWNER)}/)?{re.escape(name)}(?![\w/-])"
    return re.search(pattern, text) is not None


def _iso(epoch: float) -> str:
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _unbound(hit: Hit, ticket: Ticket, added: dict) -> str:
    """Why ``hit`` cannot count for ``ticket``; "" when it binds (see the module docstring)."""
    if hit.repo == f"{OWNER}/{FOUNDRY}":
        if not _names_repo(ticket.target, FOUNDRY):
            shown = _shorten(ticket.target, 60) if ticket.target else "none given"
            return f"a foundry PR, and the ticket's target repo is not foundry ({shown})"
        if hit.paths is None:
            return "a foundry PR whose changed files are not known"
        if all(path.startswith("roadmaps/") for path in hit.paths):
            return "a foundry PR that touches only roadmaps/"
    when = added.get((ticket.file, ticket.line))
    if isinstance(when, bool) or not isinstance(when, int):
        return f"the heading's commit time is unknown ({when or 'not read'})"
    if hit.merged_at is None:
        return f"its merge time {hit.merged!r} is not an ISO time with a zone"
    if hit.merged_at <= when:
        return f"it merged {hit.merged}, before the heading line was added ({_iso(when)})"
    return ""


def _status_dead(ticket: Ticket) -> str:
    """The ticket's last unfenced Status line when its value starts with parked, superseded
    or folded into; "" otherwise."""
    last = None
    for text in ticket.body[1:]:
        match = _STATUS_LINE.match(text)
        if match is not None:
            last = (text, text[match.end():])
    if last is not None and _DEAD_STATUS.match(last[1].lstrip(" \t*_")):
        return _clean(last[0])
    return ""


def _shorten(text: str, limit: int = 70) -> str:
    text = _clean(text)
    return text if len(text) <= limit else text[:limit - 3] + "..."


def propose(scans, ledger: dict[str, str], pr_index: dict[str, list[Hit]], added: dict) -> list[Proposal]:
    """One Proposal per unmarked ticket, and one per marked ticket whose Status line reads
    dead, in file and line order. ``added`` maps (file, line) to when that heading line was
    added (``heading_times``)."""
    all_tickets = [ticket for scan in scans for ticket in scan.tickets]
    counts: dict[str, int] = {}
    for ticket in all_tickets:
        if ticket.id:
            counts[ticket.id] = counts.get(ticket.id, 0) + 1
    superseders = _supersessions(all_tickets)
    out = []
    for scan in scans:
        if scan.unclosed_fence is not None:
            out.append(Proposal(scan.rel, scan.unclosed_fence, "-", "", "file", "SKIP",
                                f"unclosed fence at line {scan.unclosed_fence}: headings after it are not read"))
            continue
        for ticket in scan.tickets:
            ident = ticket.id

            def make(verdict, evidence, marked=""):
                return Proposal(ticket.file, ticket.line, ident or "-", ticket.title, ticket.kind,
                                verdict, _clean(evidence), marked)

            if ticket.marked:
                dead = _status_dead(ticket) if ticket.kind == "heading" else ""
                if dead:
                    out.append(make("DEAD", f"a DEAD candidate by its own Status line (already marked, so not "
                                            f"written to the proposals file): {_shorten(dead, 120)}",
                                    ticket.marked))
                continue
            if ticket.kind == "keyless":
                out.append(make("SKIP", f"the heading carries no ticket id: {_shorten(ticket.title)}"))
                continue
            if ticket.kind == "plain":
                out.append(make("SKIP", f"the heading's id token {ident} is a plain word, not a ticket id "
                                        f"(an id carries a digit or a hyphen): {_shorten(ticket.title)}"))
                continue
            if counts[ident] > 1:
                others = [f"{t.file}:{t.line}" for t in all_tickets if t.id == ident]
                out.append(make("SKIP", f"ambiguous id: {ident} heads {counts[ident]} tickets ({', '.join(others[:4])})"))
                continue
            bound_item, outranked = _ledger_binding(ledger, ident)
            hits = pr_index.get(ident, [])
            bound, unbound = [], []
            for hit in hits:
                if hit.filing:
                    continue
                why = _unbound(hit, ticket, added)
                if why:
                    unbound.append((hit, why))
                else:
                    bound.append(hit)
            titles = [hit for hit in bound if hit.where == "title"]
            bodies = [hit for hit in bound if hit.where == "body"]
            if bound_item is not None and bound_item[1] == "closed":
                text = f"ledger item {bound_item[0]} is closed"
                if titles:
                    text += f"; merged PR {titles[0].repo}#{titles[0].number} also names it"
                out.append(make("DONE", text))
                continue
            if titles:
                first = titles[0]
                text = f'merged PR {first.repo}#{first.number} names it in the title: "{_shorten(first.title)}"'
                if len(bound) > 1:
                    text += f" (+{len(bound) - 1} more)"
                out.append(make("DONE", text))
                continue
            if scan.header_dead:
                out.append(make("DEAD", f"the file header marks it dead: {_shorten(scan.header_dead, 120)}"))
                continue
            later = [(other, text) for other, text in superseders.get(ident, []) if _later(other, ticket)]
            if later:
                other, text = later[0]
                out.append(make("DEAD", f"{other.id} ({other.file}:{other.line}) supersedes it: {_shorten(text, 120)}"))
                continue
            if bodies:
                first = bodies[0]
                text = (f'merged PR {first.repo}#{first.number} names it in the body only: '
                        f'"{_shorten(first.title)}"; a mention, not completion evidence')
                if len(bodies) > 1:
                    text += f" (+{len(bodies) - 1} more)"
                out.append(make("WEAK", text))
                continue
            notes = []
            if bound_item is not None:
                note = f"ledger {bound_item[0]} is {bound_item[1]}"
                if outranked is not None:
                    note += (f" (bare {outranked[0]} is {outranked[1]}, not counted: "
                             f"{bound_item[0]} binds the id to this wave)")
                notes.append(note)
            else:
                notes.append(f"no ledger item {ident} or rm-{ident}")
            filing = [hit for hit in hits if hit.filing]
            if unbound:
                hit, why = unbound[0]
                text = f"merged PR {hit.repo}#{hit.number} names it but does not count: {why}"
                if len(unbound) > 1:
                    text += f" (+{len(unbound) - 1} more set aside)"
                notes.append(text)
            if filing:
                notes.append(f"{'' if unbound else 'only '}filing PR {filing[0].repo}#{filing[0].number} names it")
            if not hits:
                notes.append("no merged PR names it")
            out.append(make("OPEN", "; ".join(notes)))
    return out


# --- output -------------------------------------------------------------------------


def _tally_line(unmarked: int, tally: dict, marked: int, candidates: int) -> str:
    text = (f"{unmarked} unmarked (" + ", ".join(f"{tally[name]} {name}" for name in TALLY)
            + f"); {marked} already marked, not probed")
    if candidates:
        text += f" ({candidates} of them a DEAD candidate by its own Status line)"
    return text


def format_tables(proposals, scans) -> str:
    lines = []
    totals = {name: 0 for name in TALLY}
    marked_total = candidates_total = 0
    for scan in scans:
        rows = [p for p in proposals if p.file == scan.rel]
        unmarked = [p for p in rows if not p.marked]
        candidates = len(rows) - len(unmarked)
        candidates_total += candidates
        marked = sum(1 for ticket in scan.tickets if ticket.marked)
        marked_total += marked
        tally = {name: sum(1 for p in unmarked if p.verdict == name) for name in totals}
        for name, value in tally.items():
            totals[name] += value
        lines.append(f"## {scan.rel}")
        lines.append("")
        lines.append(_tally_line(len(unmarked), tally, marked, candidates))
        lines.append("")
        if rows:
            lines.append("| line | id | verdict | evidence |")
            lines.append("|---:|---|---|---|")
            for p in rows:
                lines.append(f"| {p.line} | {p.id} | {p.verdict} | {p.evidence.replace('|', chr(92) + '|')} |")
            lines.append("")
    lines.append("Total: " + _tally_line(sum(totals.values()), totals, marked_total, candidates_total))
    return "\n".join(lines) + "\n"


def tsv_text(proposals) -> str:
    rows = ["\t".join(TSV_HEADER)]
    for p in proposals:
        if p.verdict in VERDICTS and p.kind == "heading" and not p.marked:
            rows.append("\t".join((p.file, str(p.line), p.id, p.verdict, _clean(p.evidence))))
    return "\n".join(rows) + "\n"


def write_new(path: Path, text: str) -> None:
    """Write ``path`` through a temp file in its directory; refuse an existing path."""
    try:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".probe-", suffix=".tmp")
    except OSError as exc:
        raise ProbeRefusal("out_unwritable", f"{path}: {exc}") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.chmod(tmp, 0o644)
        try:
            os.link(tmp, path)
        except FileExistsError as exc:
            raise ProbeRefusal("out_exists", str(path)) from exc
        except OSError as exc:
            raise ProbeRefusal("out_unwritable", f"{path}: {exc}") from exc
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


# --- stamp --------------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    file: str
    line: int
    id: str
    verdict: str
    evidence: str


def read_confirmed(path: str) -> list[Row]:
    importer, _ = _grammar()
    try:
        raw = Path(path).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProbeRefusal("confirmed_unreadable", f"{path}: {exc}") from exc
    lines = raw.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines or lines[0] != "\t".join(TSV_HEADER):
        raise ProbeRefusal("bad_header", f"first line must be {'<TAB>'.join(TSV_HEADER)}")
    rows, seen = [], set()
    for number, text in enumerate(lines[1:], start=2):
        where = f"{path}:{number}"
        cells = text.split("\t")
        if len(cells) != len(TSV_HEADER):
            raise ProbeRefusal("malformed_row", f"{where}: want {len(TSV_HEADER)} fields, got {len(cells)}")
        file, line, ident, verdict, evidence = cells
        if not _TSV_FILE.match(file) or file.startswith("roadmaps/.."):
            raise ProbeRefusal("malformed_row", f"{where}: file must be roadmaps/<name>.md, got {file!r}")
        if not re.fullmatch(r"[1-9][0-9]*", line):
            raise ProbeRefusal("malformed_row", f"{where}: line must be a positive integer, got {line!r}")
        if not importer.accept_id(ident, prefixed=True):
            raise ProbeRefusal("malformed_row", f"{where}: not a ticket id: {ident!r}")
        if verdict not in VERDICTS:
            raise ProbeRefusal("malformed_row", f"{where}: verdict must be one of {', '.join(VERDICTS)}, got {verdict!r}")
        if not evidence.strip() or _CONTROL.search(evidence) or len(evidence) > EVIDENCE_MAX:
            raise ProbeRefusal("malformed_row", f"{where}: evidence must be one non-empty line of at most {EVIDENCE_MAX} characters")
        if (file, ident) in seen:
            raise ProbeRefusal("duplicate_row", f"{where}: {file} {ident} appears twice")
        seen.add((file, ident))
        rows.append(Row(file, int(line), ident, verdict, evidence))
    if not rows:
        raise ProbeRefusal("empty_confirmed", f"{path} has a header and no rows")
    return rows


def stamp_line(row: Row, date: str) -> str:
    return f"- Status: {row.verdict} ({row.evidence}, stamped {date})"


def plan_file(dfd: int, rel: str, rows: list[Row], date: str):
    """Validate one file's rows; return (original bytes, new bytes, stamped, unchanged)."""
    importer, _ = _grammar()
    original, text = _read_roadmap(dfd, rel)
    scan = scan_file(text, rel)
    if scan.unclosed_fence is not None:
        raise ProbeRefusal("unclosed_fence", f"{rel}:{scan.unclosed_fence}")
    raw = text.split("\n")
    inserts = []
    unchanged = []
    for row in rows:
        heads = [t for t in scan.tickets if t.id == row.id and t.kind == "heading"]
        tables = [t for t in scan.tickets if t.id == row.id and t.kind == "table"]
        if len(heads) + len(tables) > 1:
            raise ProbeRefusal("ambiguous_ticket", f"{rel}: {row.id} heads {len(heads) + len(tables)} tickets")
        if not heads and not tables:
            raise ProbeRefusal("unknown_ticket", f"{rel}: no ticket {row.id}")
        if tables:
            raise ProbeRefusal("table_row_not_stampable", f"{rel}:{tables[0].line} {row.id} is a table row")
        ticket = heads[0]
        cand = next(c for c in scan.cands if c.source_line == ticket.line)
        wanted = stamp_line(row, date)
        body = scan.doc.body(cand)
        # By id and before the line number: a stamp moves every later heading down, so
        # a rerun of the same file sees them at new lines.
        if any(not line.fenced and line.text.rstrip("\r") == wanted for line in body):
            unchanged.append(row)
            continue
        if ticket.line != row.line:
            raise ProbeRefusal("stale_row", f"{rel}: {row.id} is at line {ticket.line}, the row says {row.line}")
        if any(not line.fenced and _STATUS_LINE.match(line.text) for line in body):
            raise ProbeRefusal("already_has_status", f"{rel}:{ticket.line} {row.id}")
        if ticket.marked:
            raise ProbeRefusal("already_marked", f"{rel}:{ticket.line} {row.id}: {ticket.marked}")
        last = next((i for i in range(cand.body_end - 1, cand.body_start - 1, -1)
                     if raw[i].strip()), cand.source_line - 1)
        tail = "\r" if raw[last].endswith("\r") else ""
        inserts.append((last + 1, wanted + tail))
    for position, line in sorted(inserts, reverse=True):
        raw.insert(position, line)
    return original, "\n".join(raw).encode("utf-8"), len(inserts), len(unchanged)


def _put_back(dfd: int, aside: str, name: str, rel: str, why: str) -> ProbeRefusal:
    """Link the displaced file back to ``name`` without replacing anything; return the refusal to raise."""
    kept = f"roadmaps/{aside}"
    try:
        os.link(aside, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
    except OSError as exc:
        return ProbeRefusal(
            "file_changed_during_stamp",
            f"{rel}: {why}; it could not be put back ({exc}) and nothing newer was replaced; "
            f"the displaced version is kept at {kept}")
    try:
        os.unlink(aside, dir_fd=dfd)
    except OSError:
        pass
    return ProbeRefusal("file_changed_during_stamp",
                        f"{rel}: {why}; the file was put back as it was found and nothing was stamped")


def _link_back(dfd: int, aside: str, name: str) -> bool:
    """Link the displaced file back to ``name`` without replacing anything; True once it is back."""
    try:
        os.link(aside, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
    except OSError:
        return False
    try:
        os.unlink(aside, dir_fd=dfd)
    except OSError:
        pass
    return True


def _restore_on_stop(dfd: int, aside: str, name: str, rel: str) -> None:
    """After a stop between the move aside and the install: put the file back, or name where it is."""
    if _link_back(dfd, aside, name):
        return
    try:
        held = os.stat(aside, dir_fd=dfd, follow_symlinks=False)
    except OSError:
        return  # the move never happened, or a link back finished; the file is at its name
    try:
        now = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except OSError:
        now = None
    if now is not None and (now.st_dev, now.st_ino) == (held.st_dev, held.st_ino):
        # The stop came after a link back put the file at its name and before it
        # dropped the .bak name: the file is back, so finish that link back.
        try:
            os.unlink(aside, dir_fd=dfd)
        except OSError:
            pass
        return
    print(f"roadmap-status-probe: stopped while stamping {rel}; it could not be put back, "
          f"the version the stamp read is kept at roadmaps/{aside}", file=sys.stderr, flush=True)


def replace_atomically(dfd: int, name: str, expect: bytes, data: bytes) -> str:
    """Install ``data`` as ``name`` only if ``name`` still holds ``expect``; never replace newer bytes.

    The file is moved aside (a rename inside ``roadmaps/``), the moved bytes are compared
    with ``expect``, and the stamped file is linked in (``link`` fails if the name is taken).
    The displaced file is kept; its ``roadmaps/`` path is returned. Any exception between
    the move and the install (an interrupt included, also one raised while a refusal's
    own link back runs) links the file back first, or names the ``.bak`` on stderr; a
    second interrupt during that link back also names the ``.bak``, then the first one
    is re-raised. The
    refusals raised in that window have already linked the file back or name the
    ``.bak`` themselves, so they pass through untouched.
    """
    rel = f"roadmaps/{name}"
    if _read_leaf(dfd, name, rel) != expect:
        raise ProbeRefusal("file_changed_during_stamp", rel)
    mode = stat.S_IMODE(os.stat(name, dir_fd=dfd, follow_symlinks=False).st_mode)
    tmp = f".stamp-{os.getpid()}-{uuid.uuid4().hex}.tmp"
    aside = f".stamp-displaced-{os.getpid()}-{uuid.uuid4().hex}.bak"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
    except OSError as exc:
        raise ProbeRefusal("stamp_unwritable", f"{rel}: {exc}") from exc
    kept = f"roadmaps/{aside}"
    # True while the file may exist only at ``aside``: from the move until the install, or
    # until a put back (``_put_back``, ``_link_back``) has finished and its refusal is raised.
    pending = False
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            os.fchmod(handle.fileno(), mode)
        try:
            pending = True
            os.rename(name, aside, src_dir_fd=dfd, dst_dir_fd=dfd)
        except OSError as exc:
            pending = False
            raise ProbeRefusal("file_changed_during_stamp", f"{rel}: could not be set aside: {exc}") from exc
        try:
            moved = _read_leaf(dfd, aside, rel)
        except ProbeRefusal as exc:
            raise _put_back(dfd, aside, name, rel, f"the file changed during the stamp ({exc.name})") from exc
        if moved != expect:
            raise _put_back(dfd, aside, name, rel, "the file changed during the stamp")
        try:
            os.link(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except FileExistsError as exc:
            raise ProbeRefusal(
                "file_changed_during_stamp",
                f"{rel}: a new file appeared while the stamp was installing and was not replaced; "
                f"the version the stamp read is kept at {kept}") from exc
        except OSError as exc:
            if _link_back(dfd, aside, name):
                raise ProbeRefusal(
                    "stamp_unwritable",
                    f"{rel}: {exc}; the file was put back as it was found and nothing was stamped") from exc
            raise ProbeRefusal("stamp_unwritable", f"{rel}: {exc}; the original is kept at {kept}") from exc
        pending = False
        if _read_leaf(dfd, aside, rel) != expect:
            raise ProbeRefusal(
                "displaced_bytes_changed",
                f"{rel}: stamped, but the displaced file was written after the move; "
                f"its newer bytes are kept at {kept}")
        return kept  # never removed: a writer holding it open may still write to it
    except ProbeRefusal:
        raise  # raised only once its own link back has finished, or it names the .bak
    except BaseException:
        if pending:
            try:
                _restore_on_stop(dfd, aside, name, rel)
            except BaseException:
                # A second stop (another Ctrl-C) inside the rollback: the name may still be
                # empty, so name the .bak before the first stop escapes.
                print(f"roadmap-status-probe: stopped again while putting {rel} back; if it is "
                      f"missing, the version the stamp read is kept at {kept}",
                      file=sys.stderr, flush=True)
        raise
    finally:
        try:
            os.unlink(tmp, dir_fd=dfd)
        except OSError:
            pass


def lock_roadmaps(dfd: int) -> None:
    """Take the exclusive stamp lock on the ``roadmaps`` descriptor, or refuse at once."""
    try:
        fcntl.flock(dfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
            raise ProbeRefusal("stamp_busy", "another stamp session holds roadmaps/; rerun when it ends") from exc
        raise ProbeRefusal("stamp_unlockable", str(exc)) from exc


def stamp(confirmed: str, foundry: Path, date: str) -> tuple[int, int]:
    _check_date(date, "--date")
    rows = read_confirmed(confirmed)
    by_file: dict[str, list[Row]] = {}
    for row in rows:
        by_file.setdefault(row.file, []).append(row)
    dfd = _open_roadmaps(foundry)
    try:
        lock_roadmaps(dfd)  # held (by the open descriptor) from the first read to the last replace
        plans = {rel: plan_file(dfd, rel, group, date) for rel, group in sorted(by_file.items())}
        written = unchanged = 0
        for rel, (original, new, count, same) in plans.items():
            unchanged += same
            if count:
                kept = replace_atomically(dfd, _leaf(rel), original, new)
                written += count
                print(f"{rel}: stamped {count} ticket(s); the file as it was before is kept at {kept}",
                      flush=True)
        return written, unchanged
    finally:
        os.close(dfd)


# --- command line -----------------------------------------------------------------


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="roadmap-status-probe", description=__doc__.split("\n")[0])
    parser.add_argument("--foundry", required=True, help="a foundry checkout (has roadmaps/)")
    parser.add_argument("--stamp", metavar="CONFIRMED.TSV", help="stamp the confirmed rows instead of probing")
    parser.add_argument("--date", help="stamp date, YYYY-MM-DD (default today)")
    parser.add_argument("--since", help=f"files changed since this date (default {DEFAULT_SINCE})")
    parser.add_argument("--exclude", action="append", help=f"file-name pattern to leave out (default {' '.join(DEFAULT_EXCLUDES)})")
    parser.add_argument("--files", nargs="+", metavar="roadmaps/X.md", help="probe these files instead of the git selection")
    parser.add_argument("--repos", nargs="+", metavar="NAME", help=f"repositories under {OWNER} (default {' '.join(DEFAULT_REPOS)})")
    parser.add_argument("--prs-file", help="read merged PRs from this JSON file ({'owner/repo': [PR, ...]}) instead of gh")
    parser.add_argument("--ledger-db", help="the ledger database to read (default $LEDGER_DB)")
    parser.add_argument("--out", help="write the proposals TSV here (never overwrites)")
    args = parser.parse_args(argv)
    if args.stamp is not None:
        extras = [name for name in ("since", "exclude", "files", "repos", "prs_file", "ledger_db", "out")
                  if getattr(args, name) is not None]
        if extras:
            raise ProbeRefusal("bad_arguments", "--stamp cannot be combined with " + ", ".join("--" + n.replace("_", "-") for n in extras))
    elif args.date is not None:
        raise ProbeRefusal("bad_arguments", "--date belongs to --stamp")
    return args


def run_probe(args, fetch=None) -> str:
    foundry = Path(args.foundry)
    if not foundry.is_dir():
        raise ProbeRefusal("foundry_missing", args.foundry)
    excludes = tuple(args.exclude) if args.exclude else DEFAULT_EXCLUDES
    if args.files:
        names = _explicit_files(foundry, args.files, excludes)
    else:
        names = select_files(foundry, args.since or DEFAULT_SINCE, excludes)
    repos = [f"{OWNER}/{name}" for name in (args.repos or DEFAULT_REPOS)]
    if len(set(repos)) != len(repos) or any(not re.fullmatch(r"[A-Za-z0-9._-]+", r.split("/", 1)[1]) for r in repos):
        raise ProbeRefusal("bad_arguments", "--repos names must be distinct repository names")
    scans = []
    added: dict = {}
    if names:
        dfd = _open_roadmaps(foundry)
        try:
            for rel in names:
                raw, text = _read_roadmap(dfd, rel)
                scan = scan_file(text, rel)
                scans.append(scan)
                added.update(heading_times(foundry, scan, raw))
        finally:
            os.close(dfd)
    ledger = read_ledger(args.ledger_db or os.environ.get("LEDGER_DB"))
    if fetch is None:
        fetch = file_fetcher(args.prs_file) if args.prs_file else gh_fetch
    prs = {slug: fetch(slug) for slug in repos}
    proposals = propose(scans, ledger, build_pr_index(prs), added)
    report = format_tables(proposals, scans)
    if args.out:
        write_new(Path(args.out), tsv_text(proposals))
    return report


def main(argv=None, fetch=None) -> int:
    try:
        args = parse_args(sys.argv[1:] if argv is None else argv)
        if args.stamp is not None:
            date = args.date or datetime.date.today().isoformat()
            written, unchanged = stamp(args.stamp, Path(args.foundry), date)
            print(f"stamped {written} ticket(s); {unchanged} already carried the same line")
        else:
            sys.stdout.write(run_probe(args, fetch))
    except ProbeRefusal as refusal:
        print(f"roadmap-status-probe: refused {refusal.name}: {refusal.detail}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
