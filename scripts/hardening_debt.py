#!/usr/bin/env python3
"""hardening_debt.py: report the open `-H` hardening tickets in the roadmaps.

Read-only. It reads `roadmaps/*.md` under the harness root and prints; it
writes no roadmap, ticket, ledger or gate file, and its exit code never
blocks a dispatch (a missing root is one stated warning line, exit 0).

Two verbs

  scope --row-lines FILE [--repo-path DIR] [--roadmaps DIR] [--out FILE]
      Prints `## Informational hardening report`: the open `-H` tickets of the
      dispatched repository whose text names a writable file of the row's
      collision group, plus every `unparsed:` line. The collision group is read from FILE (see
      "Collision group" below); the repository is the one DIR's
      `git remote get-url origin` names (see "repository" below).
  debt --roadmaps DIR [--as-of YYYY-MM-DD]
      Prints the one-line `H-debt: open <n>, oldest <d> days, by file ...`
      and the alarm line when the debt crosses a threshold.

Ticket grammar (anything else is not read as a ticket, or is `unparsed`)

  heading   `### Ticket: <ID>-H<n>` at the start of a line, where <ID> is
            [A-Za-z0-9][A-Za-z0-9._-]* and n is one or more digits, then
            optionally ` (alias <text>)`, then optionally either ` — <title>`
            (an em dash between spaces) or, with no title, a bare
            ` (DONE)` / ` (DONE in #<n>)`. Nothing else may follow the id. A
            `### Ticket:` heading whose text before the first ` — ` holds an
            `-H<n>` token but does not fit this form (for example a space
            inside the id, or `ID-H1: title`) is `unparsed: <file>:<line>`;
            it is never dropped and never counted done.
  body      the lines after the heading up to the next `##` or `###` heading.
            A fence (CommonMark): a line of three or more backticks or tildes
            opens it (a backtick opener may not hold a backtick later on the
            line); it closes only on a line of the same character, at least
            as long as the opener, with nothing after it. Headings inside a
            fence do not end the body, are not tickets, and a DONE or
            `Target repo:` line inside a fence is not read. A fence still open
            at the end of the file hides its headings: each `### Ticket:`
            heading naming an `-H<n>` id inside it is `unparsed: <file>:<line>`.
  DONE      exactly one of: the heading ends with `(DONE)` or `(DONE in #<n>)`;
            a body line `- **DONE ...` (optionally `*` for the bullet); a body
            line `- AI-able: yes — DONE:`. A heading that contains the word
            DONE in any other form, or a body line that begins with DONE or
            **DONE in any other form, is `unparsed:`. Every other ticket is
            open.
  duplicates each heading is judged alone: a DONE heading never hides an open
            heading of the same id in another place.
  named     a group entry is named when a whole path token of the heading or
            body equals it. A token is a run of [A-Za-z0-9_./-] not touching
            another such character, with leading `./` and trailing dots
            removed; `scripts/review` is not named by `scripts/review_receipts.py`.
            A group entry ending in `/` is a directory: it is named by any
            token that starts with it (`scripts/` names `scripts/a.py`, not
            `myscripts/a.py`). Ticket-side tokens are not filtered; only the
            group side is (see "Collision group").
  repository the ticket's `Target repo:` line (body, outside fences; an
            optional `-`/`*` bullet, optional `**` bold, the key
            case-insensitive) whose value starts, after optional spaces and
            an optional backtick, with either an `owner/repo` token:
            [A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+ not followed by
            [A-Za-z0-9._/-], or a bare repository name: [A-Za-z0-9_.-]+
            followed by an optional closing backtick and then the end of the
            line or one parenthesized annotation (trailing dots and a `.git`
            suffix dropped). Prose after the name, in either form, is
            `unparsed:`. Case is ignored. An `owner/repo` token must equal the
            origin's owner/repo; a bare name must equal the origin's
            repository name, the owner being implied. Several `Target repo:`
            lines must agree. The dispatched
            repository is the last two components of the clone's
            `git remote get-url origin` (a local path, `file:` URL or other
            host-less origin reads as unknown; a trailing `/` and `.git` dropped; URL
            and scp forms both split on `/` and `:`), also case-folded. A
            ticket that names a file of the group is listed only when the two
            equal. A ticket with no `Target repo:` line, or one that does not
            start with either form (`/absolute/clone`, `a/b/c`),
            is `unparsed: <file>:<line>`, never matched silently. A repository
            that cannot be read (no origin) matches nothing and warns once.
  age       days from the roadmap file's date (the `-YYYY-MM-DD.md` suffix of
            its name) to the as-of date. A name with no valid date suffix, or
            a date after the as-of date, has an unknown age, reported as
            unknown and never as zero or negative.

Collision group: in the row-lines file, the line whose text (after an optional
bullet and bold markers) starts `Collision group:`, and its continuation lines
up to a blank line or the next `Key:` line. A token there is a group entry when
it (a) holds a `/`, or (b) ends in a dotted extension (`a.py`), or (c) is one of
the root file names Dockerfile, Makefile, Procfile, Gemfile, Rakefile, Justfile,
Brewfile, Vagrantfile, LICENSE, CODEOWNERS, or (d) is the only thing between a
pair of backticks (`NOTICE`). Other plain words are skipped. No such line
means an empty group: the print says so and names no ticket.
The first case-insensitive `Out of scope:` marker (optionally bold, with `**`
before or after the colon) ends the group, including on a continuation line.
Only paths before that marker are read.
Read-only exclusions affect this report only, not the shared collision group.
Case-insensitive `Read-only:`, `Read only paths:`, `Read-only files:`,
`Do NOT touch:` and `Out of scope:` labels accept the same optional bullet and
bold markers, with paths after the colon and on continuation lines until a
blank line or another `Key:` line. Inline labels exclude the suffix of that
line too. A path immediately followed by `(read-only)` or `(read only)` is
excluded individually. Exclusions use the same path-token grammar; an excluded
path and all its slash-separated descendants are removed before matching,
even under a broad writable parent. Other prose is not a read-only declaration.
Mixed tickets still match through their remaining writable tokens. Repository
diagnostics use unfiltered collision matches; diagnostics for unparsed tickets
and unreadable sources are unchanged.

Counts: the debt line counts by roadmap file, not by repository; a roadmap
holds tickets for several repositories and the line is one harness-wide figure.

An unreadable roadmaps directory or file never prints a zero: `debt` prints
`H-debt: n/a (...)` and `scope` prints `(not read: ...)` with one stderr warning.

Alarm: `debt` flags the week when the oldest known age is 7 days or more, or
20 or more tickets are open.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCHESTRATE_CONFIG = ROOT / "skills" / "orchestrate" / "config.json"
HARNESS_ROOT_LIB = ROOT / "skills" / "_lib" / "harness_root.py"

AGE_ALARM_DAYS = 7
COUNT_ALARM = 20

HEADING_PREFIX = "### Ticket:"
ID_H = r"[A-Za-z0-9][A-Za-z0-9._-]*-H[0-9]+"
STRICT_HEAD = re.compile(
    r"^(?P<id>" + ID_H + r")(?![A-Za-z0-9._-])(?P<alias> \(alias [^()]+\))?"
    r"(?:(?: — (?P<title>.*))|(?P<bare> \(DONE(?: in #[0-9]+)?\)))?$"
)
H_TOKEN = re.compile(r"(?<![A-Za-z0-9._-])[A-Za-z0-9._-]*-H[0-9]+(?![A-Za-z0-9._-])")
HEADING_DONE = re.compile(r"\(DONE(?: in #[0-9]+)?\)\s*$")
BODY_DONE_BOLD = re.compile(r"^\s*[-*] \*\*DONE\b")
BODY_DONE_AIABLE = re.compile(r"^\s*- AI-able: yes — DONE:")
BODY_DONE_LOOSE = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?DONE\b")
FENCE_OPEN = re.compile(r"^\s*(?P<run>`{3,}|~{3,})(?P<info>.*)$")
FENCE_CLOSE = re.compile(r"^\s*(?P<run>`{3,}|~{3,})\s*$")
TARGET_LINE = re.compile(
    r"^\s*(?:[-*]\s+)?(?:\*\*)?Target repo(?:\*\*)?:(?:\*\*)?[ \t]*(?P<value>.*)$", re.IGNORECASE)
REPO_TAIL = r"`?\s*(?:\([^()]*\))?\s*$"
REPO_VALUE = re.compile(r"^`?(?P<repo>[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+)(?![A-Za-z0-9._/-])" + REPO_TAIL)
REPO_BARE = re.compile(r"^`?(?P<repo>[A-Za-z0-9_.-]+)" + REPO_TAIL)
REPO_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+$")
ROOT_FILES = frozenset((
    "Dockerfile", "Makefile", "Procfile", "Gemfile", "Rakefile", "Justfile",
    "Brewfile", "Vagrantfile", "LICENSE", "CODEOWNERS"))
SECTION = re.compile(r"^#{2,3} ")
TOKEN = re.compile(r"(?<![A-Za-z0-9_./-])[A-Za-z0-9_./-]+")
FILE_DATE = re.compile(r"-([0-9]{4}-[0-9]{2}-[0-9]{2})\.md$")
KEY_LINE = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?[A-Za-z][A-Za-z0-9 _/-]*(?:\*\*)?:")
GROUP_LINE = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?Collision group(?:\*\*)?:(?:\*\*)?(.*)$", re.IGNORECASE)
OUT_OF_SCOPE = re.compile(r"(?:\*\*)?\bOut of scope(?:\*\*)?:(?:\*\*)?", re.IGNORECASE)
READ_ONLY = re.compile(
    r"(?:\*\*)?\b(?:Read[- ]only(?: (?:paths|files))?|Do not touch|Out of scope)"
    r"(?:\*\*)?:(?:\*\*)?", re.IGNORECASE)
READ_ONLY_ANNOTATION = re.compile(
    r"(?P<path>`?[A-Za-z0-9_./-]+`?)\s*\(read[- ]only\)", re.IGNORECASE)
REPORT_HEADER = (
    "## Informational hardening report\n\n"
    "Informational only, not additional required work: this report neither expands "
    "this row's scope nor overrides do-not-touch/read-only paths.\n\n"
)


@dataclass
class Ticket:
    id: str
    path: Path
    line: int
    title: str
    status: str  # "open" | "done" | "unparsed"
    tokens: frozenset
    age_date: dt.date | None
    repo: str | None = None  # the `Target repo:` owner/repo, case-folded, when it parses
    repo_state: str = "missing"  # "ok" | "missing" | "unparsed"


class Fence:
    """CommonMark fenced-code state over successive lines."""

    def __init__(self) -> None:
        self.char = ""
        self.size = 0

    @property
    def is_open(self) -> bool:
        return bool(self.char)

    def feed(self, line: str) -> str:
        """`text` (outside a fence), `open` (an opener), `inside` or `close`."""
        if self.char:
            m = FENCE_CLOSE.match(line)
            if m and m.group("run")[0] == self.char and len(m.group("run")) >= self.size:
                self.char, self.size = "", 0
                return "close"
            return "inside"
        m = FENCE_OPEN.match(line)
        if m and not (m.group("run")[0] == "`" and "`" in m.group("info")):
            self.char, self.size = m.group("run")[0], len(m.group("run"))
            return "open"
        return "text"


def is_path_like(token: str) -> bool:
    """A group entry is a path: a `/`, a dotted file name, or a named root file."""
    return ("/" in token or token in ROOT_FILES
            or re.search(r"[A-Za-z0-9_-]\.[A-Za-z0-9]+$", token) is not None)


def path_tokens(text: str) -> set:
    found = set()
    for match in TOKEN.finditer(text):
        token = match.group(0)
        while token.startswith("./"):
            token = token[2:]
        token = token.rstrip(".")
        if token:
            found.add(token)
    return found


def path_entries(text: str) -> set:
    """The group entries in `text`: path-like tokens plus a lone backticked token."""
    entries = {t for t in path_tokens(text) if is_path_like(t)}
    for match in re.finditer(r"`([^`\n]+)`", text):
        inner = match.group(1).strip()
        found = path_tokens(inner)
        if len(found) == 1 and TOKEN.fullmatch(inner):
            entries |= found
    return entries


def clean_repo(slug: str) -> str:
    slug = slug.rstrip(".")
    if slug.endswith(".git"):
        slug = slug[:-4]
    return slug.lower()


def repo_from_url(url: str) -> str | None:
    """`owner/repo` (case-folded) from a remote URL or scp-style address, else None."""
    text = url.strip().rstrip("/")
    if text.startswith(("/", ".", "~", "file:")):
        return None  # a local path has no host; its last two parts are not owner/repo
    if text.endswith(".git"):
        text = text[:-4]
    parts = re.split(r"[/:]", text)
    if len(parts) < 2:
        return None
    slug = parts[-2] + "/" + parts[-1]
    return slug.lower() if REPO_SLUG.match(slug) else None


def origin_repo(repo_path: str) -> str | None:
    """The dispatched repository: `owner/repo` of the clone's origin remote."""
    try:
        done = subprocess.run(["git", "-C", repo_path, "remote", "get-url", "origin"],
                              capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return repo_from_url(done.stdout)


def target_repo(live_lines: list) -> tuple:
    """(repo, state) from the `Target repo:` lines outside fences."""
    repos, seen, bad = set(), False, False
    for line in live_lines:
        m = TARGET_LINE.match(line)
        if not m:
            continue
        seen = True
        value = m.group("value").strip()
        v = REPO_VALUE.match(value) or REPO_BARE.match(value)
        if v:
            repos.add(clean_repo(v.group("repo")))
        else:
            bad = True
    if not seen:
        return None, "missing"
    if bad or len(repos) != 1:
        return None, "unparsed"
    return next(iter(repos)), "ok"


def file_age_date(path: Path) -> dt.date | None:
    dm = FILE_DATE.search(path.name)
    if not dm:
        return None
    try:
        return dt.date.fromisoformat(dm.group(1))
    except ValueError:
        return None


def parse_text(text: str, path: Path) -> list:
    """Every `### Ticket:` heading naming an `-H<n>` id, as a Ticket."""
    lines = text.splitlines()
    out = []
    fence = Fence()
    starts = []
    hidden = []
    for i, line in enumerate(lines):
        kind = fence.feed(line)
        if kind == "open":
            hidden = []
        elif kind == "text" and line.startswith(HEADING_PREFIX):
            starts.append(i)
        elif kind == "inside" and line.startswith(HEADING_PREFIX):
            hidden.append(i)
    age_date = file_age_date(path)
    for start in starts:
        heading = lines[start]
        rest = heading[len(HEADING_PREFIX):].strip()
        before_title = rest.split(" — ", 1)[0]
        if not H_TOKEN.search(before_title):
            continue  # not an -H ticket
        body = []
        live = []
        body_fence = Fence()
        for line in lines[start + 1:]:
            kind = body_fence.feed(line)
            if kind == "text" and SECTION.match(line):
                break
            body.append(line)
            if kind == "text":
                live.append(line)
        strict = STRICT_HEAD.match(rest)
        ticket_id = strict.group("id") if strict else rest.split(" ", 1)[0]
        title = (strict.group("title") or "") if strict else rest
        status = "open"
        if not strict:
            status = "unparsed"
        else:
            head_done = HEADING_DONE.search(rest)
            if head_done:
                status = "done"
            elif re.search(r"\bDONE\b", rest):
                status = "unparsed"
            for line in live:
                if BODY_DONE_BOLD.match(line) or BODY_DONE_AIABLE.match(line):
                    if status == "open":
                        status = "done"
                elif BODY_DONE_LOOSE.match(line):
                    status = "unparsed"
        tokens = frozenset(path_tokens(heading + "\n" + "\n".join(body)))
        repo, repo_state = target_repo(live)
        out.append(Ticket(ticket_id, path, start + 1, title, status, tokens, age_date, repo, repo_state))
    if fence.is_open:
        for index in hidden:
            rest = lines[index][len(HEADING_PREFIX):].strip()
            if H_TOKEN.search(rest.split(" — ", 1)[0]):
                out.append(Ticket(rest.split(" ", 1)[0], path, index + 1, rest, "unparsed",
                                  frozenset(), age_date))
    return out


def load_roadmaps(directory: Path):
    """(tickets, unreadable file names) over `directory/*.md`.

    A directory that cannot be listed raises OSError: callers report that as
    not read, never as an empty roadmap set."""
    tickets, unreadable = [], []
    for path in sorted(directory.iterdir()):
        if path.suffix != ".md" or path.name.startswith("."):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            unreadable.append(path.name)
            continue
        tickets += parse_text(text, path)
    return tickets, unreadable


def collision_group(row_lines_text: str) -> set:
    group = set()
    active = False
    for line in row_lines_text.splitlines():
        m = GROUP_LINE.match(line)
        if m:
            active = True
            line = m.group(1)
        elif not active:
            continue
        elif not line.strip() or KEY_LINE.match(line):
            active = False
            continue
        # Exclusions must not attach tickets for files the builder cannot touch.
        marker = OUT_OF_SCOPE.search(line)
        group |= path_entries(line[:marker.start()] if marker else line)
        if marker:
            break
    return group


def read_only_entries(row_lines_text: str) -> set:
    """Report-only exclusions; never change the collision group's shared meaning."""
    excluded = set()
    active = False
    for line in row_lines_text.splitlines():
        for annotation in READ_ONLY_ANNOTATION.finditer(line):
            excluded |= path_entries(annotation.group("path"))
        marker = READ_ONLY.search(line)
        if marker:
            active = True
            line = line[marker.end():]
        elif not line.strip() or KEY_LINE.match(line):
            active = False
        if active:
            excluded |= path_entries(line)
    return excluded


def named_entries(tokens: frozenset, group: set, excluded: set = frozenset()) -> set:
    """Writable group matches, after excluding ticket tokens on component boundaries."""
    tokens = {t for t in tokens if not any(
        t == e.rstrip("/") or t.startswith(e.rstrip("/") + "/") for e in excluded)}
    hit = set()
    for entry in group:
        if entry.endswith("/"):
            if any(t.startswith(entry) for t in tokens):
                hit.add(entry)
        elif entry in tokens:
            hit.add(entry)
    return hit


def repo_matches(ticket_repo: str, origin: str) -> bool:
    """An `owner/repo` ticket repo equals the origin's; a bare name equals its repository name."""
    if "/" in ticket_repo:
        return ticket_repo == origin
    return ticket_repo == origin.split("/", 1)[1]


def in_scope(tickets: list, group: set, repo: str | None, excluded: set = frozenset()) -> tuple:
    """(listed tickets, open path-matching tickets whose Target repo cannot be read)."""
    listed, repo_unparsed = [], []
    for t in tickets:
        if t.status != "open" or not named_entries(t.tokens, group):
            continue
        if t.repo_state != "ok":
            repo_unparsed.append(t)
        elif (repo is not None and repo_matches(t.repo, repo)
              and named_entries(t.tokens, group, excluded)):
            listed.append(t)
    return listed, repo_unparsed


def render_scope(tickets: list, unreadable: list, group: set, repo: str | None,
                 excluded: set = frozenset()) -> str:
    lines = [REPORT_HEADER.rstrip(), ""]
    if not group:
        lines.append("No `Collision group:` line in the row lines; no ticket is matched.")
    if repo is None:
        lines.append("unreadable: the dispatched repository is unknown (no readable origin remote); no ticket is matched.")
    hits, repo_unparsed = in_scope(tickets, group, repo, excluded)
    for t in hits:
        named = ", ".join(sorted(named_entries(t.tokens, group, excluded)))
        lines.append("- %s (%s:%d)%s: names %s" % (
            t.id, t.path.name, t.line, " — " + t.title if t.title else "", named))
    if group and repo is not None and not hits:
        lines.append("(none)")
    for t in tickets:
        if t.status == "unparsed":
            lines.append("unparsed: %s:%d" % (t.path.name, t.line))
    for t in repo_unparsed:
        lines.append("unparsed: %s:%d" % (t.path.name, t.line))
    for name in unreadable:
        lines.append("unreadable: %s" % name)
    return "\n".join(lines) + "\n"


def resolve_roadmaps(explicit: str | None):
    """(directory or None, warning or None)."""
    if explicit:
        directory = Path(explicit).expanduser()
        if directory.is_dir():
            return directory, None
        return None, "hardening-debt: roadmaps directory not found: %s" % directory
    spec = importlib.util.spec_from_file_location("hardening_debt_harness_root", HARNESS_ROOT_LIB)
    if spec is None or spec.loader is None:
        return None, "hardening-debt: cannot load the harness-root resolver"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        paths = module.resolve(ORCHESTRATE_CONFIG)
    except LookupError:
        return None, "hardening-debt: no harness root set (HARNESS_ROOT); no roadmaps read"
    except Exception as exc:  # noqa: BLE001 - any resolver failure is one warning, never a traceback
        return None, "hardening-debt: cannot resolve the harness root: %s" % exc
    directory = Path(paths.roadmaps)
    if not directory.is_dir():
        return None, "hardening-debt: no roadmaps directory at %s" % directory
    return directory, None


def debt_summary(tickets: list, as_of: dt.date):
    """(line, alarm line or None) for the open tickets."""
    open_tickets = [t for t in tickets if t.status == "open"]
    unparsed = sum(1 for t in tickets if t.status == "unparsed")
    # A roadmap dated after the as-of day has an unknown age, never a negative one.
    dated = [(as_of - t.age_date).days if t.age_date else -1 for t in open_tickets]
    ages = [d for d in dated if d >= 0]
    unknown = sum(1 for d in dated if d < 0)
    by_file: dict = {}
    for t in open_tickets:
        by_file[t.path.name] = by_file.get(t.path.name, 0) + 1
    oldest = "%d days" % max(ages) if ages else "unknown"
    if ages and unknown:
        oldest += " (%d unknown age)" % unknown
    files = ", ".join("%s=%d" % (name, by_file[name]) for name in sorted(by_file)) or "none"
    line = "H-debt: open %d, oldest %s, by file %s" % (len(open_tickets), oldest, files)
    if unparsed:
        line += "; unparsed %d" % unparsed
    reasons = []
    if ages and max(ages) >= AGE_ALARM_DAYS:
        reasons.append("oldest %d days >= %d" % (max(ages), AGE_ALARM_DAYS))
    if len(open_tickets) >= COUNT_ALARM:
        reasons.append("open %d >= %d" % (len(open_tickets), COUNT_ALARM))
    alarm = "H-debt ALARM: %s" % "; ".join(reasons) if reasons else None
    return line, alarm


def debt_lines(directory: Path | None, warning: str | None, as_of: dt.date) -> list:
    if directory is None:
        return ["H-debt: n/a (%s)" % (warning or "no roadmaps")]
    try:
        tickets, unreadable = load_roadmaps(directory)
    except OSError as exc:
        return ["H-debt: n/a (hardening-debt: cannot read roadmaps directory %s: %s)" % (
            directory, exc.strerror or exc)]
    line, alarm = debt_summary(tickets, as_of)
    out = [line]
    if unreadable:
        # A count over the files that could be read is not the debt: say so first.
        out = ["H-debt: n/a (unreadable: %s)" % ", ".join(unreadable),
               "H-debt (readable files only):" + line[len("H-debt:"):]]
    if alarm:
        out.append(alarm)
    return out


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hardening_debt.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="verb", required=True)
    scope = sub.add_parser("scope")
    scope.add_argument("--row-lines", required=True)
    scope.add_argument("--repo-path", help="the dispatched clone; its origin remote names the repository")
    scope.add_argument("--roadmaps")
    scope.add_argument("--out")
    debt = sub.add_parser("debt")
    debt.add_argument("--roadmaps")
    debt.add_argument("--as-of")
    args = parser.parse_args(argv)
    directory, warning = resolve_roadmaps(args.roadmaps)
    if warning:
        print(warning, file=sys.stderr)
    if args.verb == "debt":
        as_of = dt.date.fromisoformat(args.as_of) if args.as_of else dt.date.today()
        sys.stdout.write("\n".join(debt_lines(directory, warning, as_of)) + "\n")
        return 0
    try:
        row_text = Path(args.row_lines).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        row_text = ""
    repo = origin_repo(args.repo_path) if args.repo_path else None
    if args.repo_path and repo is None:
        print("hardening-debt: no readable origin remote in %s; no ticket is matched" % args.repo_path,
              file=sys.stderr)
    text = None
    if directory is not None:
        try:
            tickets, unreadable = load_roadmaps(directory)
        except OSError as exc:
            warning = "hardening-debt: cannot read roadmaps directory %s: %s" % (directory, exc.strerror or exc)
            print(warning, file=sys.stderr)
        else:
            text = render_scope(tickets, unreadable, collision_group(row_text), repo,
                                read_only_entries(row_text))
    if text is None:
        text = REPORT_HEADER + "(not read: %s)\n" % (warning or "no roadmaps")
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
