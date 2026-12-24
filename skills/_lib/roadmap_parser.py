"""Read tickets out of roadmap markdown: ``### Ticket:`` blocks and pipe tables.

One parser for every reader. ``scripts/ledger`` hands this file's path to the
ledger importer, and a board sync imports it; neither reaches the other. It is
stdlib only and does no network or file work beyond its own optional settings.

``infer_repo`` guesses a ticket's target repository from its text. What it
knows about one machine comes from ``roadmap-parser.json`` beside this file::

    {"home": "/absolute/home", "known_repos": ["one-repo", "another-repo"]}

``home`` is a home folder whose repositories are written out in full in the
text; ``known_repos`` are repository names to look for in prose, in order.
With no settings file only a ``~/`` path is recognised. A settings file that
is present but not of that shape raises ``ValueError`` when the parser loads.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

SETTINGS = Path(__file__).resolve().with_name("roadmap-parser.json")


def _load_settings(path):
    """``(home, known_repos)`` from ``path``; ``("", ())`` when there is no such file."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "", ()
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"roadmap parser settings are not JSON: {path.name}: {exc}") from exc
    if not isinstance(data, dict) or set(data) != {"home", "known_repos"}:
        raise ValueError(f"roadmap parser settings need exactly home and known_repos: {path.name}")
    home, known = data["home"], data["known_repos"]
    if not isinstance(home, str) or not home.startswith("/") or home.endswith("/"):
        raise ValueError(f"roadmap parser settings: home is not an absolute folder: {path.name}")
    if not isinstance(known, list) or not all(isinstance(name, str) and name for name in known):
        raise ValueError(f"roadmap parser settings: known_repos is not a list of names: {path.name}")
    return home, tuple(known)


HOME, KNOWN_REPOS = _load_settings(SETTINGS)

# Case-sensitive on purpose: house style marks completion as uppercase **DONE** /
# **COMPLETE**; lowercase prose ("a complete scheduled job") must not count.
DONE_RE = re.compile(r"\b(DONE|COMPLETE|COMPLETED|ARCHIVED)\b")


def infer_repo(text):
    """Best-effort target-repo inference from free text.

    Prefer an explicit local path (``~/<repo>``, or one under the settings'
    home folder); else look for a known repo name mentioned in the text.
    Returns "unspecified" when nothing is confident.
    """
    roots = "|".join(re.escape(root) for root in (HOME, "~") if root)
    m = re.search(r"(?:" + roots + r")/([A-Za-z0-9._/-]+)", text)
    if m:
        # take the leaf project dir, keep nested paths like group/project
        path = m.group(1).rstrip("/")
        if not HOME:
            return "~/" + path
        return HOME + "/" + path if not path.startswith("Users") else "/" + path
    # named-repo fallback: a small set of repos that appear in prose
    lowered = text.lower()
    for name in KNOWN_REPOS:
        if re.search(r"\b" + re.escape(name.lower()) + r"\b", lowered):
            return name
    return "unspecified"


def file_wave_done(text):
    """A retrofit file often declares the whole wave finished in a `>` blockquote
    near the top (e.g. `> **Wave 1 COMPLETE ...`, `> STATUS: **ALL TICKETS
    DONE.**`) while leaving the individual ticket headings unmarked. Treat that
    as file-level done so we never re-queue a finished wave. Only the header
    region (before the first ### Ticket) is inspected."""
    head = re.split(r"(?m)^###\s+", text, maxsplit=1)[0]
    for line in head.splitlines():
        if line.lstrip().startswith(">") and DONE_RE.search(line):
            if re.search(r"\b(WAVE|ALL TICKETS|ALL)\b.*\b(DONE|COMPLETE)", line,
                         re.IGNORECASE) or re.search(r"COMPLETE\b", line, re.IGNORECASE):
                return True
    return False


def section_done_blockquote(body):
    """A per-ticket `>` blockquote inside the block declaring it complete."""
    for line in body.splitlines():
        if line.lstrip().startswith(">") and DONE_RE.search(line):
            return True
    return False


def section_done_bullet(body):
    """Recognize a DONE receipt at the start of a ticket body bullet."""
    return any(re.match(r"^\s*[-*]\s+(?:\*\*)?DONE\b", line)
               for line in body.splitlines())


def parse_block_tickets(text, rel_path, *, ledger=False):
    """Parse `### Ticket:` blocks. Returns (candidates, ambiguous)."""
    candidates, ambiguous = [], []
    wave_done = file_wave_done(text)
    # Split on ### headings, keeping the heading with its body.
    starts = list(re.finditer(r"(?m)^###\s+", text))
    for index, start in enumerate(starts):
        part = text[start.end():starts[index + 1].start() if index + 1 < len(starts) else len(text)]
        source_line = text.count("\n", 0, start.start()) + 1
        lines = part.splitlines()
        heading = lines[0].strip()
        body = "\n".join(lines[1:])
        if not heading.lower().startswith("ticket:"):
            continue
        title = heading[len("ticket:"):].strip()
        # DONE if the heading itself is marked, the file wave is complete, or a
        # blockquote inside the block says so.
        heading_done = bool(DONE_RE.search(heading)) or wave_done or \
            section_done_blockquote(body)
        if ledger:
            heading_done = heading_done or section_done_bullet(body)
        if ledger and heading_done:
            continue

        fields, relaxed_names = _parse_field_bullets(body)
        ai_able_raw = fields.get("ai-able", "")
        target = fields.get("target repo", "").strip()
        size = fields.get("size", "").strip()
        prompt = fields.get("prompt", "").strip()

        # AI-able: block form is explicit ("yes"/"no").
        if not ai_able_raw:
            ambiguous.append(_amb(title, rel_path, heading, "no AI-able field",
                                  source_line if ledger else None))
            continue
        if ai_able_raw.strip().lower().startswith("no") and not ledger:
            continue  # explicitly not AI-able; skip silently
        if not ai_able_raw.strip().lower().startswith(("yes", "no")):
            ambiguous.append(_amb(title, rel_path, heading,
                                  f"ambiguous AI-able value: {ai_able_raw!r}",
                                  source_line if ledger else None))
            continue

        done = heading_done
        title_clean = _strip_done_suffix(title)

        if not prompt and not ledger:
            ambiguous.append(_amb(title_clean, rel_path, heading,
                                  "AI-able but no Prompt field"))
            continue

        candidate = {
            "title": title_clean,
            "source_file": rel_path,
            "source_section": heading,
            "target_repo": target or infer_repo(prompt + " " + title),
            "size": size or "unspecified",
            "prompt": prompt,
            "done": done,
            "relaxed_fields": bool(relaxed_names),
        }
        if ledger:
            candidate.update(source_line=source_line,
                             ai_able=ai_able_raw.strip().lower().startswith("yes"))
        candidates.append(candidate)
    return candidates, ambiguous


_JOIN_SEP = " \u00b7 "  # space, MIDDLE DOT, space
# Field names the parser consumes; only these split a joined bullet.
_FIELD_NAMES = frozenset({"ai-able", "target repo", "size", "prompt"})


_BULLET_PREFIX = re.compile(r"^\s*[-*]\s+(.*)$")
_PLAIN_FIELD = re.compile(r"^([A-Za-z][A-Za-z /-]+?):\s*(.*)$")
_BOLD_FIELD = re.compile(
    r"^(?:\*\*([A-Za-z][A-Za-z /-]+?):\*\*|\*\*([A-Za-z][A-Za-z /-]+?)\*\*:)\s*(.*)$"
)


def _match_field_text(text):
    """Match `Field: value`, `**Field:** value`, or `**Field**: value`."""
    m = _BOLD_FIELD.match(text)
    if m:
        return (m.group(1) or m.group(2)).strip().lower(), m.group(3).strip(), True
    m = _PLAIN_FIELD.match(text)
    if m:
        return m.group(1).strip().lower(), m.group(2).strip(), False
    return None


def _match_bullet_field(line):
    """Match a bullet-prefixed field. The bullet is required on this part."""
    m = _BULLET_PREFIX.match(line)
    if not m:
        return None
    return _match_field_text(m.group(1))


def _parse_field_bullets(body):
    """Parse field bullets under a ticket block.

    Accepts `- Field: value`, `- **Field:** value`, and `- **Field**: value`.
    A bullet may join several fields with ` · `; only the first part carries
    the bullet marker, and a later part counts as a field only when its name
    is one the parser consumes (otherwise it stays in the current value). A field's value may continue onto indented continuation
    lines (esp. Prompt).

    Returns ``(fields, relaxed_names)`` where ``relaxed_names`` lists fields
    parsed through a bold name or a joined bullet that really split into
    fields (a value that merely contains ` · ` is not relaxed).
    """
    fields = {}
    relaxed = []
    current = None
    join_sep = _JOIN_SEP
    for raw in body.splitlines():
        line = raw.rstrip()
        if not line.strip():
            current = None
            continue
        parts = line.split(join_sep)
        first = _match_bullet_field(parts[0])
        if first is None:
            if current and not line.lstrip().startswith(("- ", "* ", "#", ">")):
                fields[current] = (fields[current] + " " + line.strip()).strip()
            continue
        line_names = []
        line_relaxed = False
        for index, part in enumerate(parts):
            parsed = first if index == 0 else _match_field_text(part.strip())
            if index > 0 and (parsed is None or parsed[0] not in _FIELD_NAMES):
                # Prose that happens to contain " · ": keep it in the value.
                if current:
                    fields[current] = (
                        fields[current] + join_sep + part.strip()
                    ).strip()
                continue
            name, value, bold = parsed
            fields[name] = value
            current = name
            line_names.append(name)
            if bold or index > 0:
                line_relaxed = True
        if line_relaxed:
            for name in line_names:
                if name not in relaxed:
                    relaxed.append(name)
    return fields, relaxed


def _strip_done_suffix(title):
    """Remove a trailing ' — DONE ...' / ' - COMPLETE ...' marker from a title."""
    return re.split(r"\s+[—-]\s+(?:DONE|COMPLETE|ARCHIVED)\b", title, maxsplit=1,
                    flags=re.IGNORECASE)[0].strip()


def _amb(title, rel_path, section, reason, source_line=None):
    result = {"title": title, "source_file": rel_path,
              "source_section": section, "reason": reason}
    if source_line is not None:
        result["source_line"] = source_line
    return result


def parse_table_tickets(text, rel_path, *, ledger=False):
    """Parse markdown pipe tables. Returns (candidates, ambiguous).

    Handles varying column sets by matching header names case-insensitively.
    """
    candidates, ambiguous = [], []
    current_section = ""
    in_queue = False
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        hm = re.match(r"^(#{1,4})\s+(.*)$", line)
        if hm:
            current_section = hm.group(2).strip()
            if ledger and len(hm.group(1)) <= 2:
                in_queue = len(hm.group(1)) == 2 and bool(
                    re.match(r"^Queue(?:\s|$)", current_section, re.IGNORECASE))
            i += 1
            continue
        # A table header row: a pipe line followed by a separator row.
        if line.lstrip().startswith("|") and i + 1 < len(lines) and \
                re.match(r"^\s*\|?[\s:|-]+\|?\s*$", lines[i + 1]) and "-" in lines[i + 1]:
            header = _split_row(line)
            i += 2
            rows = []
            row_lines = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                rows.append(_split_row(lines[i]))
                row_lines.append(i + 1)
                i += 1
            if not (ledger and in_queue):
                _consume_table(header, rows, current_section, rel_path,
                               candidates, ambiguous, ledger=ledger, row_lines=row_lines)
            continue
        i += 1
    return candidates, ambiguous


def _split_row(line):
    cells = line.strip().strip("|").split("|")
    return [c.strip() for c in cells]


def _find_col(header, *names):
    for idx, h in enumerate(header):
        hl = h.strip().lower()
        for name in names:
            if hl == name.lower():
                return idx
    return None


def _consume_table(header, rows, section, rel_path, candidates, ambiguous,
                   *, ledger=False, row_lines=None):
    item_i = _find_col(header, "item", "idea")
    who_i = _find_col(header, "who")
    status_i = _find_col(header, "status")
    size_i = _find_col(header, "size", "effort")
    aiable_i = _find_col(header, "ai-able", "ai able")
    repo_i = _find_col(header, "target repo", "repo")
    id_i = _find_col(header, "#", "id") if ledger else None

    if item_i is None:
        return  # not a ticket table (e.g. inventory/reference tables)

    for row_index, row in enumerate(rows):
        source_line = row_lines[row_index] if ledger else None
        if len(row) <= item_i:
            continue
        item = row[item_i].strip()
        if not item:
            continue
        who = row[who_i].strip() if who_i is not None and who_i < len(row) else ""
        status = row[status_i].strip() if status_i is not None and status_i < len(row) else ""
        size = row[size_i].strip() if size_i is not None and size_i < len(row) else ""
        aiable_cell = row[aiable_i].strip() if aiable_i is not None and aiable_i < len(row) else ""
        repo_cell = row[repo_i].strip() if repo_i is not None and repo_i < len(row) else ""

        row_text = " ".join(row)
        done = bool(DONE_RE.search(status)) or bool(DONE_RE.search(who)) or \
            bool(DONE_RE.search(row_text))
        if ledger and done:
            continue

        # AI-able detection: explicit AI-able column, or "Who" cell says AI-able.
        ai_able = False
        if aiable_cell:
            ai_able = aiable_cell.lower().startswith("yes")
            if not ai_able and not aiable_cell.lower().startswith("no"):
                # unusual value — only worth flagging if the row isn't done
                if not DONE_RE.search(row_text):
                    ambiguous.append(_amb(_plain(item), rel_path, section,
                                          f"unclear AI-able cell: {aiable_cell!r}",
                                          source_line))
                continue
        elif who_i is not None:
            ai_able = "ai-able" in who.lower()
        else:
            # no AI-able signal at all in this table — skip unless section is
            # clearly a ticket wave (leave to block parser / other tables)
            if ledger:
                ambiguous.append(_amb(_plain(item), rel_path, section,
                                      "no AI-able column or Who cell", source_line))
            continue

        if not ai_able and not ledger:
            continue

        title = _plain(item)
        prompt = _plain(item)  # table items ARE the prompt (terse ticket text)
        target = repo_cell or infer_repo(row_text)
        if target and target.startswith("~"):
            target = os.path.expanduser(target)

        candidate = {
            "title": _truncate_title(title),
            "source_file": rel_path,
            "source_section": section,
            "target_repo": target or "unspecified",
            "size": _plain(size) or "unspecified",
            "prompt": prompt,
            "done": done,
        }
        if ledger:
            candidate.update(source_line=source_line, ai_able=ai_able,
                             stable_id=row[id_i].strip() if id_i is not None and id_i < len(row) else "")
        candidates.append(candidate)


def _plain(cell):
    """Strip markdown emphasis/links/code from a table cell for a clean title."""
    s = cell
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)  # links -> text
    s = s.replace("**", "").replace("`", "")
    s = re.sub(r"(?<!\*)\*(?!\*)", "", s)  # stray italics
    return s.strip()


def _truncate_title(title, limit=120):
    """Table item text can be a whole paragraph; keep a readable title from the
    lead clause, but never lose info — the full text still rides in the prompt."""
    lead = re.split(r"[:—]| - | – ", title, maxsplit=1)[0].strip()
    if len(lead) >= 12 and len(lead) <= limit:
        return lead
    if len(title) <= limit:
        return title
    return title[:limit].rsplit(" ", 1)[0] + "…"
