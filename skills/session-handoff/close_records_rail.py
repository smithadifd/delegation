#!/usr/bin/env python3
"""Close-records write-rail check (CF3, 2026-09-07 — INPUTs (aa) (bb) + (u)).

Normative sources:
  `<roadmaps>/wave-current.md` § Queue CF row CF3 — one rail reading
    close ledgers from disk, each FAIL naming the row:
      (1) spawn ledger — stamp `spawn ledger:` total equals the line count
          of `<scratch>/spawns.tsv` (one line per recorded launch).
          Block absent → FAIL.
      (2) review rounds — every `review-<row>-<reviewer>-r<n>.txt` on disk
          appears in the stamp's `review rounds:` block as
          `<row> · <reviewer> · r<n> · <verdict> · <file>`; a REQUEST_CHANGES
          file with no stamp line → FAIL; a `review-<row>-<reviewer>.txt`
          without `-r<n>` → FAIL (the overwrite shape).
      (3) CI cell — every candidate-table row carries a non-empty CI cell;
          `none (path filter)` and `none (docs repo)` are allowed filled
          empties; a blank or missing CI cell fails.
  `<roadmaps>/wave-current.md` § Queue CO row CO3 (the CM8 re-entry,
    2026-09-10) adds a fourth ledger:
      (4) context hand-off — `<scratch>/context.tsv`, written by
          `spawn_ledger.py` at every launch, records the launching session's
          own turn count and context size. Launch metadata is read beside that
          file, then from the parent directory, unless `--launch-scratch`
          selects it explicitly. The ledger is bound to its launch only
          through the measured session id: context.tsv `session=` → the
          `seat-lifecycle.tsv` `watch` row recording that session, which must
          name this scratch → the last `launch` row for that row's label
          written before it → the `launched` `launch-ledger.tsv` row with the
          same harness, cwd, workspace and pid. A worktree basename or a
          context label never binds, and every step that does not bind FAILs
          by name. A `watcher.ready` beside the ledger, when present, must
          name the same session and this scratch; when absent it is a note.
          The limit comes from the bound launch record's model via the shared
          model-window table, converted to a hand-off limit by the
          launcher's own rule. The rule branches on the harness name twice:
          `_context_limit` reads the model-window table for the declared
          table harness and resolves the window through the model catalog
          for any other harness, then `spawn_ledger.default_stop_tokens`
          converts the window (one harness hands off at the window capped at
          300,000; every other harness at 300,000 for a window of at least
          1,000,000, otherwise 200,000). A close that cannot resolve the window FAILs,
          naming the model, harness and cause: the binding step that failed,
          a launch record with no model, a model absent from the table, or a
          resolver refusal. No default window is assumed. CLOSE, RETRO,
          CHART and DIRECTOR do not
          require a `STOP-AND-HAND-OFF` record because they are self-contained;
          the kind is read from the bound record, so the binding comes first.
          An ABSENT `context.tsv` records no crossing and does not fail —
          unlike `spawns.tsv`, whose absence makes an existing stamp claim
          unverifiable. A ledger that EXISTS is a different fact from one that
          was never written: a shape `spawn_ledger.append_ledger` would have
          refused to write (a symlink, a directory, a fifo), or one that is
          empty, malformed, counter-free, truncated, or carrying a launch
          record the helper could not bind to the seat's own session
          (`bound=unverified`), all FAIL, each naming the defect.
          Certifying those would leave the rail open to being emptied,
          garbled, truncated past the crossing counter, or fed a reading taken
          from somebody else's transcript.
          The final context timestamp is also compared with the transcript's
          final assistant usage timestamp after deduplication by `message.id`;
          a gap over 30 minutes fails, and unavailable transcript evidence is
          reported as unavailable rather than certified.
  § Session #294 addendum findings (2) (3) (4) + INPUTs (aa) (bb) — the
    stamp that omitted REQUEST_CHANGES rounds, disagreed on spawn count,
    and carried no CI cell.
  § Session #295 — spawn ledger present and true; every row a CI cell.

This module is the pure-function core and CLI entry point for that check.
`check_close_records_rail` takes already-assembled stamp (or diff) text plus
a scratch directory and never calls `git` or `gh`. The close supplies
`git diff HEAD -- <sot>` (or the stamp file) and `--scratch`.

Path vocabulary (CS4, D1): `<roadmaps>`, `<standards>`, `<decisions>` are
`harness_root`'s subkeys (`skills/_lib/harness_root.py` — env `HARNESS_ROOT`
> `config.json`'s `harness_root` > the resolver's default), resolved for this
skill by `harness_paths.py`; the bare names are `config.json`'s own keys.

The supplied close-evidence declaration supplies transcript/context roles,
scratch defaults and the exact seat exemption in one validated snapshot. The
existing spawn_ledger module remains the runtime resolver and monkeypatch seam.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import importlib.util
import json
import os
import re
import stat as _stat
import sys
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "lanes"))

import spawn_ledger

_sot_rows_spec = importlib.util.spec_from_file_location(
    "close_records_sot_rows",
    Path(__file__).resolve().parent.parent / "_lib" / "sot_rows.py",
)
_sot_rows = importlib.util.module_from_spec(_sot_rows_spec)
sys.modules[_sot_rows_spec.name] = _sot_rows
_sot_rows_spec.loader.exec_module(_sot_rows)

_overrides_spec = importlib.util.spec_from_file_location(
    "close_records_overrides", Path(__file__).resolve().parent.parent / "_lib" / "overrides.py"
)
overrides = importlib.util.module_from_spec(_overrides_spec)
sys.modules[_overrides_spec.name] = overrides
_overrides_spec.loader.exec_module(overrides)


class _DeclarationError(OSError):
    def __init__(self, reason: str):
        super().__init__("invalid close-evidence declaration")
        self.reason = reason


def _load_declaration():
    global _DeclarationError
    anchor = Path(__file__).resolve().parent
    path = anchor / "close_evidence_contract.py"
    try:
        if not _stat.S_ISDIR(anchor.lstat().st_mode) or anchor.resolve() != anchor:
            raise _DeclarationError("provenance")
        if not _stat.S_ISREG(path.lstat().st_mode):
            raise _DeclarationError("provenance")
        source = path.read_bytes()
    except _DeclarationError:
        raise
    except FileNotFoundError:
        raise _DeclarationError("missing") from None
    except OSError:
        raise _DeclarationError("unreadable") from None
    spec = importlib.util.spec_from_file_location("_records_close_evidence", path)
    if spec is None or spec.loader is None:
        raise _DeclarationError("loader")
    module = importlib.util.module_from_spec(spec)
    exec(compile(source, str(path), "exec"), module.__dict__)
    _DeclarationError = module._DeclarationError
    return module._load(overrides.toolkit_override_path("close-evidence.json"))


_declaration_error = None
try:
    _declaration = _load_declaration()
except _DeclarationError as exc:
    if __name__ != "__main__":
        raise
    _declaration_error = exc
else:
    _TRANSCRIPT_ROLES = dict(_declaration[4])
    _CONTEXT_WINDOW_ROLES = _declaration[5]
    _PREFERRED_SCRATCH, _FALLBACK_SCRATCH = map(Path, _declaration[6])
    _CLAUDE_SEAT_EXEMPT_LITERAL = _declaration[7]

_FILE_HEADER_RE = re.compile(r"^diff --git ")
_HUNK_HEADER_RE = re.compile(r"^@@ ")

_SPAWN_HEADING_RE = re.compile(
    r"spawn ledger\s*(?:\([^)]*\))?\s*:", re.I
)
# The declared seat exemption is an exact match, never a prefix exemption;
# near misses still require the ordinary ledger-total comparison below.
_TOTAL_SPAWNS_RE = re.compile(
    r"total(?:\s+spawns)?\s*:\s*(\d+)", re.I
)
_LANE_COUNT_RE = re.compile(r":\s*(\d+)\b")

_REVIEW_HEADING_RE = re.compile(
    r"review rounds\s*(?:\([^)]*\))?\s*:", re.I
)
_ROUND_LINE_RE = re.compile(
    r"(?P<row>[A-Za-z0-9][A-Za-z0-9_-]*)\s*·\s*"
    r"(?P<reviewer>[A-Za-z0-9][A-Za-z0-9_-]*)\s*·\s*"
    r"(?P<round>r\d+)\s*·\s*"
    r"(?P<verdict>\S+)\s*·\s*"
    r"(?P<file>\S+)",
)
_ROUND_FILE_RE = re.compile(
    r"^review-(?P<body>.+)-(?P<round>r\d+)\.txt$", re.I
)
_REVIEW_TXT_RE = re.compile(r"^review-.+\.txt$", re.I)

_HEADING_BREAK_RE = re.compile(
    r"^(?:\*\*|#{1,6}\s+)?(?:STEP\s+\S+\s+[—-]\s+)?[A-Za-z].{0,80}:"
)
_TOTAL_LINE_RE = re.compile(r"(?i)^(?:[-*]\s+)?total(?:\s+spawns)?\s*:")

_BLANK_CI = frozenset({"", "-", "—", "–", "*"})

_ALLOWED_VERDICTS = frozenset(
    {"APPROVE", "APPROVE_WITH_FINDINGS", "REQUEST_CHANGES"}
)
_VERDICT_PREFIX_RE = re.compile(r"^\s*VERDICT:\s*")
_VERDICT_LINE_RE = re.compile(
    r"^\s*VERDICT:\s*([A-Za-z0-9_-]+)\s*$",
)

# (4) context hand-off ledger — written by `spawn_ledger.py` at every launch.
LAUNCH_LEDGER_NAME = "launch-ledger.tsv"
LIFECYCLE_NAME = "seat-lifecycle.tsv"
WATCHER_READY_NAME = "watcher.ready"
CONTEXT_LEDGER_NAME = "context.tsv"
# The launcher writes 13-field lifecycle rows and 12-field launch-ledger rows
# (11 before the wrap-override column), and 5-field `watcher.ready` files.
_LIFECYCLE_ROW_FIELDS = 13
_LAUNCH_LEDGER_ROW_FIELDS = frozenset({11, 12})
_WATCHER_READY_FIELDS = 5
_UNBOUND_CAUSE = "no successful launch record is bound to this context ledger"
HANDOFF_TOKEN = "STOP-AND-HAND-OFF"
DIET_WARN_TOKEN = "DIET-WARN"
GROWTH_WARN_TOKEN = "GROWTH-WARN"
CONTEXT_GAP_LIMIT_MINUTES = 30
# `bound=` on a launch record: how `spawn_ledger.py` tied the reading to the
# caller. Only these two say the numbers came from the seat's own transcript.
_BOUND_OK = frozenset({"self", "match"})

_PASS = "PASS: close records rail clean"
_DENIALS_NAME = "permission-denials.json"


def default_scratch_dir() -> Path:
    """Select the declared preferred directory iff present, otherwise fallback."""
    if _PREFERRED_SCRATCH.is_dir():
        return _PREFERRED_SCRATCH
    return _FALLBACK_SCRATCH


def _added_lines_from_diff(diff_text: str) -> str:
    """Collect added-line bodies from a unified diff, tracking hunk state
    the same way `inseat_build_rail._added_lines_from_diff` does so a
    `+++` file header is never mistaken for content."""
    lines = diff_text.splitlines()
    has_hunk_headers = any(_HUNK_HEADER_RE.match(line) for line in lines)
    in_hunk = not has_hunk_headers
    added: list[str] = []
    for line in lines:
        if _FILE_HEADER_RE.match(line):
            if has_hunk_headers:
                in_hunk = False
            continue
        if _HUNK_HEADER_RE.match(line):
            in_hunk = True
            continue
        if not in_hunk or not line.startswith("+"):
            continue
        added.append(line[1:])
    return "\n".join(added)


def extract_stamp_body(
    stamp_text: str, session_number: int | None = None
) -> str:
    """Reduce a raw stamp or a SoT unified diff to one close's stamp.

    A unified diff contributes only added hunk lines. When ``session_number``
    is known, its exact level-two section wins even if another session was
    appended later. Otherwise the last level-two session remains the
    compatibility fallback for bare stamp files.
    """
    text = stamp_text
    if _FILE_HEADER_RE.search(text) or _HUNK_HEADER_RE.search(text):
        extracted = _added_lines_from_diff(text)
        if extracted.strip():
            text = extracted
    headings = list(_sot_rows.iter_session_headers(text, levels=(2,)))
    if not headings:
        return text
    selected = headings[-1]
    if session_number is not None:
        matches = [
            heading for heading in headings if heading.number == session_number
        ]
        if not matches:
            return ""
        selected = matches[-1]
    following = next(
        (heading.start for heading in headings if heading.start > selected.start),
        len(text),
    )
    return text[selected.start:following]


def _is_section_break(stripped: str) -> bool:
    """True iff `stripped` starts a new stamp section, not a ledger item."""
    if not stripped:
        return False
    if re.match(r"^[-*•]\s+", stripped):
        return False
    if _TOTAL_LINE_RE.match(stripped):
        return False
    if stripped.startswith("#"):
        return True
    return bool(_HEADING_BREAK_RE.match(stripped))


def extract_labeled_block(body: str, heading_re: re.Pattern[str]) -> str | None:
    """Return the text of a `label:` block, or None if the heading is absent.

    Content after the heading's colon on the same line is kept. Subsequent
    lines accumulate until a new section heading.
    """
    lines = body.splitlines()
    start: int | None = None
    heading_rest = ""
    for i, line in enumerate(lines):
        if heading_re.search(line):
            start = i
            if ":" in line:
                heading_rest = line.split(":", 1)[1].strip()
                heading_rest = heading_rest.strip("*").strip()
            break
    if start is None:
        return None
    collected: list[str] = []
    if heading_rest:
        collected.append(heading_rest)
    for line in lines[start + 1 :]:
        stripped = line.strip()
        if not stripped:
            continue
        if _is_section_break(stripped):
            break
        collected.append(line)
    return "\n".join(collected)


def parse_spawn_total(block: str) -> int | None:
    """Best total from a `spawn ledger:` block: requires an explicit total
    (`Total spawns: N` or `Total: N`).
    Does NOT infer total by summing individual lanes when explicit total is missing."""
    bare = block.strip()
    if re.fullmatch(r"\d+", bare):
        return int(bare)
    for line in block.splitlines():
        m = _TOTAL_SPAWNS_RE.search(line)
        if m and _TOTAL_LINE_RE.match(line.strip()):
            return int(m.group(1))
    return None


def count_spawns_tsv(scratch: Path) -> int:
    """Non-empty line count of `<scratch>/spawns.tsv`. Missing file → 0."""
    path = scratch / "spawns.tsv"
    if not path.is_file():
        return 0
    text = path.read_text(encoding="utf-8", errors="replace")
    return sum(1 for line in text.splitlines() if line.strip())


def check_spawn_ledger(body: str, scratch: Path) -> list[str]:
    """(1) stamp total must equal `spawns.tsv` line count.

    An absent `spawns.tsv` is unverifiable, not an empty ledger (F2,
    foundry#305 close-records review): a missing file FAILs even when the
    stamp claims a total of zero.

    Exemption (CX6, E1 option A, 2026-09-15): a `--harness claude` seat is
    session-bound and `spawn_ledger.py` does not apply to it — the
    primary context rail is that seat's own hand-off. If the block's
    first line (the heading's own line content — trailing unrelated stamp
    text such as a candidate table is not part of this line and is ignored)
    is exactly `_CLAUDE_SEAT_EXEMPT_LITERAL`, PASS with no `spawns.tsv` file
    required (present or absent, and regardless of its contents — the
    exemption is a property of the declared stamp literal, not of the
    scratch dir). Any other block content, including a near-miss of the
    literal, is unaffected and still requires a matching `spawns.tsv`.
    """
    block = extract_labeled_block(body, _SPAWN_HEADING_RE)
    if block:
        first_line = block.splitlines()[0].strip()
        if first_line == _CLAUDE_SEAT_EXEMPT_LITERAL:
            return []
    if not (scratch / "spawns.tsv").is_file():
        return [
            f"FAIL: spawn ledger: spawns.tsv absent in {scratch} "
            f"(unverifiable — a missing ledger file is not a zero-spawn ledger)"
        ]
    disk_count = count_spawns_tsv(scratch)
    if block is None:
        return [
            f"FAIL: spawn ledger: block absent "
            f"(spawns.tsv has {disk_count} lines)"
        ]
    total = parse_spawn_total(block)
    if total is None:
        return [
            f"FAIL: spawn ledger: no parseable total in block "
            f"(spawns.tsv has {disk_count} lines)"
        ]
    if total != disk_count:
        return [
            f"FAIL: spawn ledger: stamp total {total} != "
            f"spawns.tsv line count {disk_count}"
        ]
    return []


def parse_review_round_line(line: str) -> dict[str, str] | None:
    """Parse `<row> · <reviewer> · r<n> · <verdict> · <file>`."""
    m = _ROUND_LINE_RE.search(line)
    if not m:
        return None
    parsed = m.groupdict()
    parsed["file"] = Path(parsed["file"].strip("`'\"")).name
    parsed["row"] = parsed["row"]
    parsed["reviewer"] = parsed["reviewer"]
    parsed["round"] = parsed["round"].lower()
    return parsed


def extract_review_round_entries(body: str) -> list[dict[str, str]]:
    """Stamp `review rounds:` entries. Absent block → empty list."""
    block = extract_labeled_block(body, _REVIEW_HEADING_RE)
    if block is None:
        return []
    entries: list[dict[str, str]] = []
    for line in block.splitlines():
        parsed = parse_review_round_line(line)
        if parsed:
            entries.append(parsed)
    return entries


def _split_row_reviewer(body: str) -> tuple[str, str | None]:
    """Split a row/reviewer stem on the last hyphen."""
    if "-" not in body:
        return body, None
    row, reviewer = body.rsplit("-", 1)
    return row, reviewer or None


def list_scratch_review_files(scratch: Path) -> list[Path]:
    """Top-level `review-*.txt` files in `<scratch>/` (not recursive)."""
    if not scratch.is_dir():
        return []
    return sorted(
        p
        for p in scratch.iterdir()
        if p.is_file() and _REVIEW_TXT_RE.match(p.name)
    )


def _entry_matches_file(
    entry: dict[str, str], name: str, row: str, reviewer: str | None, round_id: str
) -> bool:
    if reviewer is None:
        return False
    file_matches = entry["file"].lower() == name.lower()
    tuple_matches = (
        entry["row"].lower() == row.lower()
        and entry["reviewer"].lower() == reviewer.lower()
        and entry["round"].lower() == round_id.lower()
    )
    return file_matches and tuple_matches


def _canonical_verdict(token: str) -> str | None:
    """Return an allowed verdict, or None for malformed/unsupported tokens.

    Comparison is exact against the three-token contract (APPROVE,
    APPROVE_WITH_FINDINGS, REQUEST_CHANGES). Case folding and hyphen-to-
    underscore rewriting are not applied.
    """
    token = token.strip()
    if token in _ALLOWED_VERDICTS:
        return token
    return None


def extract_file_verdict(path: Path) -> str | None:
    """Extract the last anchored VERDICT line from a review file.

    The last `VERDICT:` line wins. It must be the whole line and the token
    must be exactly APPROVE, APPROVE_WITH_FINDINGS, or REQUEST_CHANGES.
    Prefixes, suffixes (`APPROVE!!!`), lowercase (`approve`), hyphenated
    (`request-changes`), and unknown tokens fail closed. The `VERDICT:`
    label itself is case-sensitive.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    for line in reversed(text.splitlines()):
        if not _VERDICT_PREFIX_RE.match(line):
            continue
        m = _VERDICT_LINE_RE.match(line)
        if not m:
            return None
        return _canonical_verdict(m.group(1))
    return None


def check_review_rounds(body: str, scratch: Path) -> list[str]:
    """(2) bidirectional: every per-round review file on disk is named in
    the stamp, AND every round the stamp names corresponds to a file that
    exists on disk (F1, foundry#305 close-records review). A stamp can no
    longer fabricate a review round — including a REQUEST_CHANGES — for a
    file that was never written."""
    entries = extract_review_round_entries(body)
    reasons: list[str] = []
    for entry in entries:
        candidate = scratch / entry["file"]
        if not candidate.is_file():
            reasons.append(
                f"FAIL: review rounds: stamp names "
                f"{entry['row']} · {entry['reviewer']} · {entry['round']} · "
                f"{entry['verdict']} · {entry['file']} but that file does "
                f"not exist on disk"
            )
    for path in list_scratch_review_files(scratch):
        name = path.name
        round_match = _ROUND_FILE_RE.match(name)
        if round_match is None:
            row, reviewer = _split_row_reviewer(name[len("review-") : -len(".txt")])
            named = row
            extra = f" · {reviewer}" if reviewer else ""
            reasons.append(
                f"FAIL: review rounds: file {name} ({named}{extra}) is the "
                f"overwrite shape (missing -r<n>)"
            )
            continue
        body_part = round_match.group("body")
        round_id = round_match.group("round").lower()
        row, reviewer = _split_row_reviewer(body_part)
        if reviewer is None:
            reasons.append(
                f"FAIL: review rounds: file {name} ({row}) is missing required reviewer component"
            )
            continue
        matching_entries = [
            entry
            for entry in entries
            if _entry_matches_file(entry, name, row, reviewer, round_id)
        ]
        who = f"{row} · {reviewer}"
        if not matching_entries:
            reasons.append(
                f"FAIL: review rounds: file {name} ({who} · {round_id}) "
                f"missing from stamp"
            )
            continue
        if len(matching_entries) > 1:
            reasons.append(
                f"FAIL: review rounds: file {name} ({who} · {round_id}) "
                f"has duplicate entries in stamp"
            )
            continue
        stamped_verdict = _canonical_verdict(matching_entries[0]["verdict"])
        if stamped_verdict is None:
            reasons.append(
                f"FAIL: review rounds: file {name} ({who} · {round_id}) "
                f"stamp verdict {matching_entries[0]['verdict']!r} is not "
                f"APPROVE, APPROVE_WITH_FINDINGS, or REQUEST_CHANGES"
            )
            continue
        file_verdict = extract_file_verdict(path)
        if file_verdict is None:
            reasons.append(
                f"FAIL: review rounds: file {name} ({who} · {round_id}) "
                f"has no parseable VERDICT: line"
            )
            continue
        if stamped_verdict != file_verdict:
            reasons.append(
                f"FAIL: review rounds: file {name} ({who} · {round_id}) "
                f"verdict mismatch: file has {file_verdict}, stamp claims {stamped_verdict}"
            )
    return reasons

def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [c.strip() for c in stripped.split("|")]


def _is_separator_row(cells: list[str]) -> bool:
    if not cells:
        return False
    return all(re.fullmatch(r":?-{3,}:?", c.replace(" ", "") or "-") for c in cells)


def _norm_header(cell: str) -> str:
    return cell.strip().strip("*`").strip().lower()


def _clean_cell(cell: str) -> str:
    return cell.strip().strip("*`").strip()


def _header_index(headers: list[str], *names: str) -> int | None:
    for i, h in enumerate(headers):
        if h in names:
            return i
    return None


def _iter_tables(body: str) -> list[list[str]]:
    tables: list[list[str]] = []
    current: list[str] = []
    for line in body.splitlines():
        if line.strip().startswith("|"):
            current.append(line)
        elif current:
            tables.append(current)
            current = []
    if current:
        tables.append(current)
    return tables


def _cell_is_blank(value: str) -> bool:
    return _clean_cell(value) in _BLANK_CI


def extract_candidate_ci_rows(body: str) -> list[dict[str, str | None]]:
    """Candidate-table rows with their CI cell (None if the column is absent)."""
    rows: list[dict[str, str | None]] = []
    for table in _iter_tables(body):
        if len(table) < 2:
            continue
        raw_cells = [_split_table_row(line) for line in table]
        header_idx = 0
        if raw_cells and _is_separator_row(raw_cells[0]):
            continue
        headers = [_norm_header(c) for c in raw_cells[header_idx]]
        pr_i = _header_index(headers, "pr")
        row_i = _header_index(headers, "row", "row(s)", "rows")
        if pr_i is None or row_i is None:
            continue
        ci_i = _header_index(headers, "ci")
        data_start = 1
        if data_start < len(raw_cells) and _is_separator_row(raw_cells[data_start]):
            data_start += 1
        for cells in raw_cells[data_start:]:
            if _is_separator_row(cells):
                continue
            pr = cells[pr_i] if pr_i < len(cells) else ""
            row_id = cells[row_i] if row_i < len(cells) else ""
            ci: str | None
            if ci_i is None or ci_i >= len(cells):
                ci = None
            else:
                ci = cells[ci_i]
            rows.append(
                {
                    "row": _clean_cell(row_id) or "<unknown>",
                    "pr": _clean_cell(pr),
                    "ci": ci,
                }
            )
    return rows


def check_ci_cells(body: str) -> list[str]:
    """(3) every candidate-table row has a non-blank CI cell.

    An entirely absent candidate table (no markdown table at all in the
    stamp body) is unverifiable and FAILs rather than reading as a clean
    zero-candidates pass (F3, foundry#305 close-records review). A row's
    PR cell being blank no longer exempts it from the CI check — every
    row of a recognized candidate table (PR + Row headers present) is a
    candidate.
    """
    if not _iter_tables(body):
        return ["FAIL: CI cell: no candidate table found in stamp"]
    reasons: list[str] = []
    for item in extract_candidate_ci_rows(body):
        row_id = item["row"] or "<unknown>"
        pr = item["pr"] or ""
        named = f"{row_id} ({pr})" if pr else row_id
        ci = item["ci"]
        if ci is None:
            reasons.append(f"FAIL: CI cell: {named} is missing")
            continue
        if _cell_is_blank(ci):
            reasons.append(f"FAIL: CI cell: {named} is blank")
    return reasons


class ContextLedger(NamedTuple):
    """What `<scratch>/context.tsv` says, and what is wrong with it."""

    present: bool
    peak: int | None
    handoff: bool
    labels: tuple[str, ...]
    sessions: tuple[str, ...]
    last_timestamp: str | None
    defects: list[str]


def _record_field(fields: list[str], name: str) -> str | None:
    """Read `name=<value>` out of a record's fields from index 3 on."""
    prefix = name + "="
    for field in fields[3:]:
        field = field.strip()
        if field.startswith(prefix):
            return field[len(prefix):]
    return None


def _record_counter(fields: list[str], name: str) -> int | None:
    """Read `name=<digits>` out of a record's COUNTER fields (index 3 on).

    Counters are read positionally, never by scanning the whole line: field 2
    is a caller-supplied label, so a scan would let `--label peak=999999` write
    the rail's input.
    """
    prefix = name + "="
    for field in fields[3:]:
        field = field.strip()
        if field.startswith(prefix):
            rest = field[len(prefix):]
            if rest.isdigit():
                return int(rest)
            return None
    return None


def read_context_ledger(scratch: Path) -> ContextLedger:
    """Parse `<scratch>/context.tsv` — see `spawn_ledger.py` for the schema.

    An ABSENT ledger records nothing and carries no defect (D2: every close
    that predates the helper wrote none). A ledger that EXISTS is a different
    fact: it must be the shape `append_ledger` would have written — a regular
    file, not a symlink, a directory or a fifo — and it must parse, or the
    close cannot be certified from it. Empty, whitespace-only, garbage,
    counter-free, truncated and unknown-kind records are all defects, each
    named — otherwise a seat could dodge the rail by
    emptying the file or cutting the crossing counter off the end.

    A launch record must also carry `bound=self` or `bound=match`: anything
    else means `spawn_ledger.py` could not show the numbers came from the
    caller's OWN transcript, and a ledger that cannot say which session it
    measured is not evidence that no crossing happened.

    A hand-off record is one whose RECORD-KIND field (the second tab-separated
    field, `launch` on a launch record) is exactly `STOP-AND-HAND-OFF`.
    Matching the token anywhere on the line instead would let a seat buy
    certification with `spawn_ledger.py --label STOP-AND-HAND-OFF`.
    """
    path = scratch / CONTEXT_LEDGER_NAME
    try:
        st = path.lstat()
    except OSError:
        # Nothing at that path: the absent branch (D2).
        return ContextLedger(
            present=False,
            peak=None,
            handoff=False,
            labels=(),
            sessions=(),
            last_timestamp=None,
            defects=[],
        )
    # Mirror the write side exactly. `append_ledger` refuses a symlink or any
    # non-regular file at this path; a reader gated on `is_file()` alone read a
    # DIRECTORY (and a fifo) as "never written" and certified it, and followed
    # a symlink the writer would not have written through.
    if _stat.S_ISLNK(st.st_mode):
        return ContextLedger(
            present=True,
            peak=None,
            handoff=False,
            labels=(),
            sessions=(),
            last_timestamp=None,
            defects=[f"{CONTEXT_LEDGER_NAME} is a symlink, not the ledger itself"],
        )
    if not _stat.S_ISREG(st.st_mode):
        return ContextLedger(
            present=True,
            peak=None,
            handoff=False,
            labels=(),
            sessions=(),
            last_timestamp=None,
            defects=[f"{CONTEXT_LEDGER_NAME} exists but is not a regular file"],
        )
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return ContextLedger(
            present=True,
            peak=None,
            handoff=False,
            labels=(),
            sessions=(),
            last_timestamp=None,
            defects=[f"{CONTEXT_LEDGER_NAME} could not be read: {exc.strerror}"],
        )

    defects: list[str] = []
    peak: int | None = None
    handoff = False
    labels: list[str] = []
    sessions: list[str] = []
    last_timestamp: str | None = None

    if text and not text.endswith("\n"):
        defects.append("last record is truncated (no terminating newline)")

    records = 0
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        records += 1
        fields = line.split("\t")
        last_timestamp = fields[0].strip() if fields else None
        if len(fields) < 4:
            defects.append(f"line {number} is not a ledger record")
            continue
        kind = fields[1].strip()
        if kind == "launch":
            turns = _record_counter(fields, "turns")
            context = _record_counter(fields, "context")
            recorded_peak = _record_counter(fields, "peak")
            if turns is None or context is None or recorded_peak is None:
                defects.append(
                    f"line {number} is a launch record with no readable "
                    f"turns=/context=/peak= counter"
                )
                continue
            bound = _record_field(fields, "bound")
            if bound is None:
                defects.append(
                    f"line {number} is a launch record with no bound= field "
                    f"(cannot tell which session was measured)"
                )
                continue
            if bound not in _BOUND_OK:
                defects.append(
                    f"line {number} records bound={bound} — the helper could "
                    f"not show these numbers came from the seat's own session"
                )
                continue
            label = fields[2].strip()
            if label and label != "-" and label not in labels:
                labels.append(label)
            session = _record_field(fields, "session")
            if session and session != "-" and session not in sessions:
                sessions.append(session)
            highest = max(context, recorded_peak)
            peak = highest if peak is None else max(peak, highest)
        elif kind == HANDOFF_TOKEN:
            value = _record_counter(fields, "peak")
            if value is None:
                defects.append(
                    f"line {number} is a {HANDOFF_TOKEN} record with no "
                    f"readable peak= counter"
                )
                continue
            handoff = True
            peak = value if peak is None else max(peak, value)
        elif kind in (DIET_WARN_TOKEN, GROWTH_WARN_TOKEN):
            value = _record_counter(fields, "peak")
            if value is None:
                defects.append(
                    f"line {number} is a {kind} record with no "
                    f"readable peak= counter"
                )
                continue
            peak = value if peak is None else max(peak, value)
        else:
            defects.append(f"line {number} has an unknown record kind {kind!r}")

    if records == 0:
        defects.append("present but records no launch")
    return ContextLedger(
        present=True,
        peak=peak,
        handoff=handoff,
        labels=tuple(labels),
        sessions=tuple(sessions),
        last_timestamp=last_timestamp,
        defects=defects,
    )


def _session_name_matches(session_name: str, session_id: str) -> bool:
    return (
        session_name == f"{session_id}.jsonl"
        or session_name.endswith(f"_{session_id}.jsonl")
    )


def _session_id_of(session_name: str) -> str:
    """The session id a `<id>.jsonl` or `<prefix>_<id>.jsonl` name carries."""
    stem = session_name
    if stem.endswith(".jsonl"):
        stem = stem[: -len(".jsonl")]
    return stem.rsplit("_", 1)[-1]


class LaunchBinding(NamedTuple):
    """The launch a context ledger is bound to through its measured session."""

    label: str
    kind: str | None
    harness: str
    model: str | None
    workspace: str
    pid: str
    session_id: str
    cwd: str
    watch_scratch: str


def _window_failure(model: str | None, harness: str, cause: str) -> str:
    return (
        f"FAIL: context hand-off: cannot resolve the context window "
        f"for model {model!r} on harness {harness!r} "
        f"({cause}), so the hand-off limit is unknown"
    )


def _unbound(step: str, harness: str = "claude") -> str:
    """The FAIL line for a binding step that did not bind."""
    return _window_failure(None, harness, f"{_UNBOUND_CAUSE}: {step}")


def _unreadable(name: str, why: str) -> str:
    return f"FAIL: context hand-off: {name} is unreadable ({why})"


def _same_path(recorded: str, scratch: Path) -> bool:
    try:
        return Path(recorded).resolve() == scratch.resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def _read_launch_rows(path: Path) -> list[tuple[int, list[str]]] | str | None:
    """Rows of a launch-metadata file, None when absent, or the FAIL line.

    The file must be what the launcher writes: a regular file, never followed
    through a symlink, and readable.
    """
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        return _unreadable(path.name, exc.strerror or str(exc))
    if not _stat.S_ISREG(st.st_mode):
        return _unreadable(path.name, "not a regular file")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return _unreadable(path.name, exc.strerror or str(exc))
    except UnicodeError as exc:
        return _unreadable(path.name, str(exc))
    return [
        (number, [field.strip() for field in line.split("\t")])
        for number, line in enumerate(text.splitlines(), start=1)
        if line.strip()
    ]


def _bind_launch(
    scratch: Path, launch_scratch: Path, ledger: ContextLedger
) -> LaunchBinding | str:
    """Bind the measured session to its own launch, or name the step that fails.

    context.tsv `session=` → the lifecycle `watch` row recording it → that
    row's label → the last lifecycle `launch` row for the label before the
    watch row → its (harness, cwd, workspace, pid) → the last `launched`
    launch-ledger row with the same four fields. Returns the FAIL line when a
    step does not bind.
    """
    if not ledger.sessions:
        return _unbound(f"{CONTEXT_LEDGER_NAME} records no session")
    if len(ledger.sessions) > 1:
        names = sorted(Path(session).name for session in ledger.sessions)
        shown = names[:3] + (
            [f"+{len(names) - 3} more"] if len(names) > 3 else []
        )
        return _unbound(
            f"{CONTEXT_LEDGER_NAME} records more than one session "
            f"({', '.join(shown)})"
        )
    # The field may hold an absolute transcript path.
    session_name = Path(ledger.sessions[0]).name

    lifecycle = _read_launch_rows(launch_scratch / LIFECYCLE_NAME)
    if isinstance(lifecycle, str):
        return lifecycle
    launches = _read_launch_rows(launch_scratch / LAUNCH_LEDGER_NAME)
    if isinstance(launches, str):
        return launches
    lifecycle = lifecycle or []
    for number, fields in lifecycle:
        if (
            fields[1:2] in (["watch"], ["launch"])
            and len(fields) < _LIFECYCLE_ROW_FIELDS
        ):
            return (
                f"FAIL: context hand-off: {LIFECYCLE_NAME} line {number} is "
                f"malformed ({len(fields)} fields)"
            )
    for number, fields in launches or []:
        if len(fields) not in _LAUNCH_LEDGER_ROW_FIELDS:
            return (
                f"FAIL: context hand-off: {LAUNCH_LEDGER_NAME} line {number} is "
                f"malformed ({len(fields)} fields)"
            )

    watch_rows = [
        (index, fields)
        for index, (_, fields) in enumerate(lifecycle)
        if fields[1:2] == ["watch"]
        and _session_name_matches(session_name, fields[6])
    ]
    if not watch_rows:
        return _unbound(
            f"no seat-lifecycle watch row records session "
            f"{_session_id_of(session_name)}"
        )
    watch_index, watch = watch_rows[-1]
    harness = watch[3] or "claude"
    session_id = watch[6]
    labels = list(dict.fromkeys(fields[2] for _, fields in watch_rows))
    if len(labels) > 1:
        count = "two" if len(labels) == 2 else str(len(labels))
        return _unbound(
            f"watch rows for session {session_id} name {count} labels "
            f"({', '.join(labels)})",
            harness,
        )
    label = labels[0]
    if not _same_path(watch[8], scratch):
        return (
            f"FAIL: context hand-off: the watch row for session {session_id} "
            f"names scratch {watch[8]}, not this scratch"
        )

    prior = [
        fields
        for _, fields in lifecycle[:watch_index]
        if fields[1:2] == ["launch"] and fields[2] == label
    ]
    if not prior:
        return _unbound(f"no launch row for {label} precedes its watch row", harness)
    launch = prior[-1]
    identity = (launch[3], launch[4], launch[5], launch[7])

    if launches is None:
        return _unbound(f"{LAUNCH_LEDGER_NAME} is unreadable", harness)
    bound = [
        fields
        for _, fields in launches
        if fields[9] == "launched"
        and (fields[2], fields[5], fields[7], fields[8]) == identity
    ]
    if not bound:
        return _unbound(
            f"no launched launch-ledger row has identity {identity!r}", harness
        )
    row = bound[-1]
    model = row[3]
    return LaunchBinding(
        label=label,
        kind=row[1] or None,
        harness=row[2] or "claude",
        model=None if model in {"", "-"} else model,
        workspace=row[7],
        pid=row[8],
        session_id=session_id,
        cwd=watch[4],
        watch_scratch=watch[8],
    )


def _check_watcher_ready(
    scratch: Path, session_name: str, binding: LaunchBinding
) -> tuple[str | None, str | None]:
    """Corroborate the binding with `<scratch>/watcher.ready`: (FAIL, note)."""
    path = scratch / WATCHER_READY_NAME
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None, (
            f"{WATCHER_READY_NAME} absent; bound through {LIFECYCLE_NAME} alone"
        )
    except OSError as exc:
        return _unreadable(WATCHER_READY_NAME, exc.strerror or str(exc)), None
    if not _stat.S_ISREG(st.st_mode):
        return _unreadable(WATCHER_READY_NAME, "not a regular file"), None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return _unreadable(WATCHER_READY_NAME, exc.strerror or str(exc)), None
    except UnicodeError as exc:
        return _unreadable(WATCHER_READY_NAME, str(exc)), None
    lines = text.splitlines()
    fields = [field.strip() for field in (lines[0] if lines else "").split("\t")]
    if len(fields) < _WATCHER_READY_FIELDS:
        return _unreadable(WATCHER_READY_NAME, f"{len(fields)} fields"), None
    if not _session_name_matches(session_name, fields[1]) or not _same_path(
        fields[2], scratch
    ):
        return (
            f"FAIL: context hand-off: {WATCHER_READY_NAME} names session "
            f"{fields[1]} / scratch {fields[2]}, not the measured session "
            f"{binding.session_id} / this scratch"
        ), None
    return None, None


def _select_launch_scratch(
    scratch: Path, launch_scratch: Path | None
) -> Path:
    """Choose the directory containing both launch metadata ledgers."""
    if launch_scratch is not None:
        return launch_scratch
    names = ("seat-lifecycle.tsv", LAUNCH_LEDGER_NAME)
    if all((scratch / name).is_file() for name in names):
        return scratch
    parent = scratch.parent
    if all((parent / name).is_file() for name in names):
        return parent
    return scratch


def _resolve_transcript_path(
    scratch: Path,
    ledger: ContextLedger,
    explicit: Path | None,
    binding: LaunchBinding | None,
) -> Path | None:
    if explicit is not None:
        return explicit if explicit.is_file() else None
    for session_name in reversed(ledger.sessions):
        candidate = Path(session_name)
        if candidate.is_absolute() and candidate.is_file():
            return candidate
        candidate = scratch / candidate
        if candidate.is_file():
            return candidate
    if binding is None:
        return None
    role = _TRANSCRIPT_ROLES.get(binding.harness)
    if role == "secondary_session":
        return spawn_ledger.resolve_omp_transcript(binding.session_id)
    if role == "primary_session":
        transcript = spawn_ledger.resolve_claude_transcript(
            session_id=binding.session_id, cwd=Path(binding.cwd)
        )
        if transcript is not None:
            path = transcript.path
            transcript.close()
            return path
    return None


def _parse_timestamp(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else None


def _last_transcript_usage_timestamp(path: Path) -> datetime | None:
    """Return the latest deduplicated assistant usage timestamp."""
    records: dict[str, datetime] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line_number, line in enumerate(lines, start=1):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict) or event.get("type") not in {
            "assistant",
            "message",
        }:
            continue
        message = event.get("message")
        if (
            not isinstance(message, dict)
            or message.get("role") != "assistant"
            or not isinstance(message.get("usage"), dict)
        ):
            continue
        timestamp = _parse_timestamp(event.get("timestamp"))
        if timestamp is None:
            continue
        message_id = message.get("id")
        key = (
            message_id
            if isinstance(message_id, str) and message_id
            else f"line:{line_number}"
        )
        records[key] = timestamp
    return max(records.values()) if records else None


def check_context_coverage(
    scratch: Path,
    ledger: ContextLedger,
    transcript: Path | None,
    binding: LaunchBinding | None = None,
) -> tuple[list[str], list[str]]:
    """Compare the final context record with the transcript's final usage."""
    path = _resolve_transcript_path(scratch, ledger, transcript, binding)
    if path is None:
        return (
            [
                "FAIL: context coverage: UNAVAILABLE — transcript path could "
                "not be resolved"
            ],
            [],
        )
    context_timestamp = _parse_timestamp(ledger.last_timestamp)
    usage_timestamp = _last_transcript_usage_timestamp(path)
    if context_timestamp is None:
        return (
            ["FAIL: context coverage: context.tsv last-row timestamp is unreadable"],
            [],
        )
    if usage_timestamp is None:
        return (
            [
                f"FAIL: context coverage: UNAVAILABLE — no assistant usage "
                f"timestamp in {path}"
            ],
            [],
        )
    gap_minutes = max(
        0, int((usage_timestamp - context_timestamp).total_seconds() // 60)
    )
    note = (
        f"context coverage: {path} ends {gap_minutes} minutes after "
        f"{scratch / CONTEXT_LEDGER_NAME}"
    )
    if gap_minutes > CONTEXT_GAP_LIMIT_MINUTES:
        return (
            [
                f"FAIL: context coverage: {gap_minutes}-minute unwatched gap "
                f"(limit {CONTEXT_GAP_LIMIT_MINUTES} minutes)"
            ],
            [note],
        )
    return [], [note]


class _WindowUnresolved(Exception):
    """The launched model's context window could not be resolved."""

    def __init__(self, model: str | None, harness: str, cause: str) -> None:
        super().__init__(model, harness, cause)
        self.model = model
        self.harness = harness
        self.cause = cause


def _context_limit(model: str | None, harness: str) -> int:
    """Resolve the default hand-off limit, ignoring process-local overrides."""
    if model is None:
        raise _WindowUnresolved(
            model, harness, "the launch record carries no model"
        )
    try:
        role = (_CONTEXT_WINDOW_ROLES[1] if harness == _CONTEXT_WINDOW_ROLES[0]
                else _CONTEXT_WINDOW_ROLES[2])
        if role == "primary_table":
            window = spawn_ledger.lookup_claude_table_window(model)
            if window is None:
                raise _WindowUnresolved(
                    model,
                    harness,
                    "the model is absent from the model-window table",
                )
        else:
            window = spawn_ledger.resolve_context_window(model, harness)
    except SystemExit as exc:
        raise _WindowUnresolved(
            model, harness, "the window resolver refused the model"
        ) from exc
    return spawn_ledger.default_stop_tokens(window, harness)


def check_context_handoff(
    scratch: Path,
    launch_scratch: Path,
    transcript: Path | None = None,
) -> tuple[list[str], list[str]]:
    """Require a hand-off record and timely final context measurement."""
    ledger = read_context_ledger(scratch)
    if not ledger.present:
        return [], []
    if ledger.defects:
        return [
            f"FAIL: context hand-off: {CONTEXT_LEDGER_NAME} is unusable — "
            + "; ".join(ledger.defects)
        ], []
    binding = _bind_launch(scratch, launch_scratch, ledger)
    reasons, notes = check_context_coverage(
        scratch,
        ledger,
        transcript,
        binding if isinstance(binding, LaunchBinding) else None,
    )
    if isinstance(binding, str):
        reasons.append(binding)
        return reasons, notes
    ready_reason, ready_note = _check_watcher_ready(
        scratch, Path(ledger.sessions[0]).name, binding
    )
    if ready_reason is not None:
        reasons.append(ready_reason)
        return reasons, notes
    if ready_note is not None:
        notes.append(ready_note)
    notes.append(
        f"context hand-off: bound to {binding.label} "
        f"({binding.kind or '-'}, {binding.harness}, {binding.model or '-'}; "
        f"{binding.workspace}, pid {binding.pid}) "
        f"via session {binding.session_id}"
    )
    # A blank model FAILs for every kind, self-contained ones included.
    if binding.model is None:
        reasons.append(
            _window_failure(
                None, binding.harness, "the launch record carries no model"
            )
        )
        return reasons, notes
    if binding.kind not in spawn_ledger.SELF_CONTAINED_KINDS:
        try:
            limit = _context_limit(binding.model, binding.harness)
        except _WindowUnresolved as exc:
            reasons.append(_window_failure(exc.model, exc.harness, exc.cause))
            return reasons, notes
        if ledger.peak is not None and ledger.peak > limit and not ledger.handoff:
            reasons.append(
                f"FAIL: context hand-off: {CONTEXT_LEDGER_NAME} records a peak of "
                f"{ledger.peak} tokens (over {limit}) with no {HANDOFF_TOKEN} line"
            )
    return reasons, notes


_DENIAL_RESULT_RE = re.compile(
    r"\b(?:permission\s+(?:to\s+use\s+.*?\s+)?denied|"
    r"access\s+denied|denied\s+by\s+(?:a\s+)?hook|"
    r"hook\s+(?:denied|blocked|rejected)|hook\s+error:[^\n]*\bdenied|"
    r"tool\s+use\s+was\s+rejected|user\s+(?:denied|rejected))\b",
    re.I | re.S,
)


def _transcript_denials(path: Path) -> tuple[list[dict], list[str]]:
    """Read explicit failed permission/hook tool results from a live JSONL."""
    if path.is_symlink() or not path.is_file():
        return [], [f"FAIL: permission denials: transcript {path} is not a regular file"]
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        return [], [f"FAIL: permission denials: cannot read transcript {path}: {exc}"]
    denials: list[dict] = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError as exc:
            return [], [f"FAIL: permission denials: transcript line {number}: {exc}"]
        if not isinstance(event, dict):
            return [], [f"FAIL: permission denials: transcript line {number} is not an object"]
        message = event.get("message")
        if event.get("type") != "user" or not isinstance(message, dict):
            continue
        blocks = message.get("content")
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            content = block.get("content", "")
            if isinstance(content, list):
                content = " ".join(
                    part.get("text", "") for part in content
                    if isinstance(part, dict) and isinstance(part.get("text"), str)
                )
            if (block.get("is_error") is True and isinstance(content, str)
                    and _DENIAL_RESULT_RE.search(content)):
                denials.append({"tool_use_id": block.get("tool_use_id")})
    return denials, []


def check_permission_denials(
    body: str, scratch: Path, transcript: Path | None = None, *, headless: bool = False
) -> list[str]:
    """Account for live transcript denials and any post-exit record."""
    path = scratch / _DENIALS_NAME
    denials: list[dict] = []
    if transcript is not None:
        live, defects = _transcript_denials(transcript)
        if defects:
            return defects
        denials.extend(live)
    present = path.exists() or path.is_symlink()
    if present:
        if path.is_symlink() or not path.is_file():
            return [f"FAIL: permission denials: {path} is not a regular file"]
        try:
            recorded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            return [f"FAIL: permission denials: cannot read {path}: {exc}"]
        if not isinstance(recorded, list):
            return [f"FAIL: permission denials: {path} must contain a JSON array"]
        denials.extend(recorded)
    if headless and transcript is None and not present:
        return ["FAIL: permission denials: no readable transcript or denial record"]
    stated_ids = {
        entry.get("tool_use_id") for entry in denials
        if isinstance(entry, dict) and isinstance(entry.get("tool_use_id"), str)
        and isinstance(entry.get("reason"), str) and entry["reason"].strip()
    }
    reasons = []
    for index, denial in enumerate(denials, 1):
        if (
            not isinstance(denial, dict)
            or not isinstance(denial.get("tool_use_id"), str)
            or not denial["tool_use_id"].strip()
        ):
            reasons.append(f"FAIL: permission denials: entry {index} has no tool_use_id")
            continue
        tool_id = denial["tool_use_id"]
        named = re.search(
            rf"(?<![A-Za-z0-9_]){re.escape(tool_id)}(?![A-Za-z0-9_])", body
        )
        if not named and tool_id not in stated_ids:
            reasons.append(
                f"FAIL: permission denials: entry {index} {tool_id} is absent "
                "from the session stamp and has no stated reason"
            )
    return reasons


def check_close_records_rail(
    stamp_text: str,
    scratch: str | Path,
    *,
    launch_scratch: str | Path | None = None,
    session_number: int | None = None,
    transcript: str | Path | None = None,
    headless: bool = False,
) -> tuple[bool, list[str]]:
    """Run the disk-backed records checks, including a final denial re-read."""
    body = extract_stamp_body(stamp_text, session_number)
    scratch_path = Path(scratch)
    if not scratch_path.is_dir():
        return False, [
            f"FAIL: scratch dir {scratch_path} does not exist or is not a directory"
        ]
    launch_path = _select_launch_scratch(
        scratch_path, Path(launch_scratch) if launch_scratch is not None else None
    )
    reasons: list[str] = []
    transcript_path = Path(transcript) if transcript is not None else None
    reasons.extend(check_permission_denials(body, scratch_path, transcript_path, headless=headless))
    reasons.extend(check_spawn_ledger(body, scratch_path))
    reasons.extend(check_review_rounds(body, scratch_path))
    reasons.extend(check_ci_cells(body))
    context_reasons, context_notes = check_context_handoff(
        scratch_path,
        launch_path,
        Path(transcript) if transcript is not None else None,
    )
    reasons.extend(context_reasons)
    notes = [f"launch metadata: {launch_path}", *context_notes]
    for reason in check_permission_denials(body, scratch_path, transcript_path, headless=headless):
        if reason not in reasons:
            reasons.append(reason)
    if reasons:
        return False, [*reasons, *notes]
    return True, [_PASS, *notes]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="close_records_rail.py",
        description=(
            "Write rail check: refuse a close stamp whose spawn ledger, "
            "review rounds or CI cells disagree with the scratch dir on disk, "
            "or whose context ledger crosses its model-specific limit with no "
            f"{HANDOFF_TOKEN} line, or whose permission denials lack stamp "
            "coverage or a stated reason."
        ),
    )
    parser.add_argument(
        "stamp_file",
        help="Stamp text or unified diff path; pass - to read stdin",
    )
    parser.add_argument(
        "--scratch",
        type=Path,
        default=None,
        help=(
            "Sitting scratch dir containing spawns.tsv, context.tsv and "
            "review-<row>-<reviewer>-r<n>.txt "
            + (f"(default: {_PREFERRED_SCRATCH}, or {_FALLBACK_SCRATCH} if that dir is absent)"
               if _declaration_error is None
               else f"(default unavailable: {_declaration_error})")
        ),
    )
    parser.add_argument(
        "--launch-scratch",
        type=Path,
        default=None,
        help=(
            "Directory containing seat-lifecycle.tsv and launch-ledger.tsv; "
            "overrides lookup beside --scratch and in its parent"
        ),
    )
    parser.add_argument(
        "--session-number",
        type=int,
        default=None,
        help=(
            "Exact Session #N section to check "
            "(otherwise derive from close-N filename)"
        ),
    )
    parser.add_argument(
        "--transcript",
        type=Path,
        default=None,
        help="Session transcript JSONL used for the final context coverage check",
    )
    parser.add_argument("--headless", action="store_true", help="require a denial source")
    args = parser.parse_args(argv)

    if _declaration_error is not None:
        print(f"ERROR: {_declaration_error}", file=sys.stderr)
        return 2

    if args.stamp_file != "-":
        try:
            stamp_text = Path(args.stamp_file).read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError as e:
            print(
                f"ERROR: could not read stamp file {args.stamp_file}: {e}",
                file=sys.stderr,
            )
            return 2
    else:
        stamp_text = sys.stdin.read()

    scratch = args.scratch if args.scratch is not None else default_scratch_dir()
    session_number = args.session_number
    if session_number is None and args.stamp_file != "-":
        match = re.search(r"(?:^|/)close-(\d+)(?:\.[^/]*)?$", args.stamp_file)
        if match:
            session_number = int(match.group(1))
    passed, messages = check_close_records_rail(
        stamp_text,
        scratch,
        launch_scratch=args.launch_scratch,
        session_number=session_number,
        transcript=args.transcript,
        headless=args.headless or os.environ.get("CLAUDE_SEAT_UNATTENDED") == "1",
    )
    for msg in messages:
        print(msg)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
