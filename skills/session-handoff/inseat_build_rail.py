#!/usr/bin/env python3
"""In-seat-build write-rail check (CE3, 2026-09-06 — retro INPUT (d)).

Normative sources:
  `<roadmaps>/wave-current.md` § Session #290 addendum INPUT (d) —
    "In-seat-build rail, broken again in two prior sessions: mechanize at
    close — any commit on a candidate branch authored between spawns with
    no builder job id/log = FAIL."
  Queue CE row CE3 — every non-merge commit on a candidate branch dated
    after the ROLL's close stamp (or during fix-forwards after kickoff)
    must appear in the stamp's `fix-forward ledger:` block as
    `<sha> · <builder> · <job id or log path>`; an unlisted commit FAILs
    naming the SHA and branch. No candidates, or an empty ledger with no
    post-stamp commits, PASSes.
  This SKILL.md § Write-rail verification — the mechanized checks run on
    every `--write` close before the SoT lands.

This module is the pure-function core and CLI entry point for that check:
`check_inseat_build_rail` takes already-assembled stamp text plus
candidate-PR commit lists and never calls `git` or `gh`. The close supplies
`gh pr view --json commits` (plus `parents`, which the GraphQL payload
omits — the caller attaches them).

CF6 / INPUT (hh) (session #295 finding (5)): a CLI run with no `--candidates`
exits 2 rather than PASSing on an implicit empty list. The documented
zero-candidates PASS survives only behind `--no-candidates-expected`.
`candidates_from_stamp.py` is the close's builder for the JSON this CLI
consumes.

Path vocabulary (CS4, D1): `<roadmaps>`, `<standards>`, `<decisions>` are
`harness_root`'s subkeys (`skills/_lib/harness_root.py` — env `HARNESS_ROOT`
> `config.json`'s `harness_root` > the resolver's default), resolved for this
skill by `harness_paths.py`; the bare names are `config.json`'s own keys.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

_sot_rows_spec = importlib.util.spec_from_file_location(
    "inseat_build_sot_rows",
    Path(__file__).resolve().parent.parent / "_lib" / "sot_rows.py",
)
_sot_rows = importlib.util.module_from_spec(_sot_rows_spec)
sys.modules[_sot_rows_spec.name] = _sot_rows
_sot_rows_spec.loader.exec_module(_sot_rows)

_ET = ZoneInfo("America/New_York")

_FILE_HEADER_RE = re.compile(r"^diff --git ")
_HUNK_HEADER_RE = re.compile(r"^@@ ")
_STAMP_DT_RE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(?::(\d{2}))?"
)
_OFFSET_RE = re.compile(r"^(Z|[+-]\d{2}:?\d{2})")
_LEDGER_HEADING_RE = re.compile(r"fix-forward ledger\s*:", re.I)
_LEDGER_SHA_RE = re.compile(
    r"^\s*(?:[-*]|\d+[.)])?\s*[`\"']?([0-9a-fA-F]{7,40})[`\"']?(?:\s*·|\s|`|\"|'|$)"
)
_SHA_TOKEN_RE = re.compile(r"^[0-9a-f]{7,40}$", re.IGNORECASE)
_PASS = "PASS: in-seat build rail clean"


def _added_lines_from_diff(diff_text: str) -> str:
    """Collect added-line bodies from a unified diff, tracking hunk state
    so a `+++` file header is never mistaken for content."""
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


def extract_stamp_body(stamp_text: str) -> str:
    """Reduce a raw stamp or a SoT unified diff to this close's stamp.

    A unified diff contributes only added hunk lines, then narrows to the
    first added `## Session #N` heading up to (not including) the next so
    a close that also appends a later SWEEP stamp still scores the ROLL.
    That first-heading slice applies only when added hunk lines were
    actually extracted. A full SoT (or a stamp that quotes prior sessions)
    is narrowed to the last `## Session #N` heading onward — this close's
    append.
    """
    text = stamp_text
    has_added_lines = False
    if _FILE_HEADER_RE.search(text) or _HUNK_HEADER_RE.search(text):
        extracted = _added_lines_from_diff(text)
        if extracted.strip():
            text = extracted
            has_added_lines = True
    headings = list(_sot_rows.iter_session_headers(text, levels=(2,)))
    if not headings:
        return text
    if has_added_lines:
        start = headings[0].start
        end = headings[1].start if len(headings) > 1 else len(text)
        return text[start:end]
    return text[headings[-1].start :]


def _parse_stamp_datetime(date_s: str, hm: str, sec: str, suffix: str) -> datetime | None:
    try:
        naive = datetime.fromisoformat(f"{date_s}T{hm}:{sec}")
    except ValueError:
        return None
    offset = _OFFSET_RE.match(suffix.lstrip())
    if offset:
        token = offset.group(1)
        if token == "Z":
            return naive.replace(tzinfo=timezone.utc)
        if len(token) == 5:
            token = token[:3] + ":" + token[3:]
        try:
            signed = datetime.fromisoformat(f"{date_s}T{hm}:{sec}{token}")
        except ValueError:
            return None
        return signed.astimezone(timezone.utc)
    return naive.replace(tzinfo=_ET).astimezone(timezone.utc)


def extract_stamp_cutoff(stamp_text: str) -> datetime | None:
    """Earliest clock time on this close's stamp.

    Session stamps write `YYYY-MM-DD HH:MM` in America/New_York unless the
    token carries `Z` or a numeric offset. The earliest such time is the
    ROLL-close / kickoff / sitting-open cutoff: every later non-merge
    candidate commit must be ledger-listed. A heading date with no time
    falls back to midnight that day, ET.
    """
    body = extract_stamp_body(stamp_text)
    found: list[datetime] = []
    for m in _STAMP_DT_RE.finditer(body):
        dt = _parse_stamp_datetime(
            m.group(1), m.group(2), m.group(3) or "00", body[m.end() : m.end() + 12]
        )
        if dt is not None:
            found.append(dt)
    if found:
        return min(found)
    for heading in _sot_rows.iter_session_headers(body, levels=(2,)):
        date = _sot_rows.session_header_date(heading)
        if date is None:
            continue
        try:
            return (
                datetime.fromisoformat(date)
                .replace(tzinfo=_ET)
                .astimezone(timezone.utc)
            )
        except ValueError:
            return None
    return None


def extract_fix_forward_shas(stamp_text: str) -> set[str]:
    """SHAs listed under `fix-forward ledger:` (7–40 hex, lowercased)."""
    body = extract_stamp_body(stamp_text)
    shas: set[str] = set()
    in_block = False
    for line in body.splitlines():
        if _LEDGER_HEADING_RE.search(line):
            in_block = True
            # A SHA may sit on the heading line itself.
            after = line.split(":", 1)[1]
            m = _LEDGER_SHA_RE.match(after.strip()) if after.strip() else None
            if m:
                shas.add(m.group(1).lower())
            continue
        if not in_block:
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#") or (
            re.match(r"^(?:\*\*)?[a-zA-Z0-9_-]+(?:\s+[a-zA-Z0-9_-]+)*\s*:\s*(?:\*\*)?$", stripped)
            and not stripped.startswith("-")
            and not stripped.startswith("*")
        ):
            break
        m = _LEDGER_SHA_RE.search(stripped)
        if m:
            shas.add(m.group(1).lower())
            continue
    return shas


def parse_commit_datetime(value: str | None) -> datetime | None:
    """Parse a GitHub `committedDate` (ISO-8601) to UTC, or None."""
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


_MERGE_HEADLINE_RE = re.compile(
    r"^Merge (?:(?:remote-tracking )?branch '[^']+'|pull request #\d+|tag '[^']+')(?:$|\s)",
    re.IGNORECASE,
)

def is_merge_commit(commit: dict) -> bool:
    """True iff `parents` names more than one parent (a merge commit)
    or headline matches an unambiguous generated merge message."""
    parents = commit.get("parents")
    if isinstance(parents, int):
        return parents > 1
    if isinstance(parents, list):
        return len(parents) > 1
    headline = (commit.get("messageHeadline") or commit.get("message") or "").strip()
    if _MERGE_HEADLINE_RE.match(headline):
        return True
    return False
def sha_listed(oid: str, ledger_shas: set[str]) -> bool:
    """True iff `oid` is a 7–40 hex token listed in the ledger, by prefix."""
    token = (oid or "").strip().lower()
    if not _SHA_TOKEN_RE.fullmatch(token):
        return False
    for listed in ledger_shas:
        if token.startswith(listed) or listed.startswith(token):
            return True
    return False


def _is_post_cutoff(commit: dict, cutoff: datetime | None) -> bool:
    """Fail-closed: an unparseable commit date is treated as post-cutoff."""
    if cutoff is None:
        return True
    committed = parse_commit_datetime(commit.get("committedDate"))
    if committed is None:
        return True
    return committed >= cutoff


def check_inseat_build_rail(
    stamp_text: str, candidate_prs: list[dict] | None = None
) -> tuple[bool, list[str]]:
    """Check candidate-PR non-merge commits against the fix-forward ledger.

    Returns `(passed, reasons)`. `candidate_prs` entries are:
      `{"pr": int, "branch"|"headRefName": str, "commits": [{"oid",
        "committedDate", "messageHeadline", "parents"}, ...]}`
      (`headRefName` is what `gh pr view --json commits,headRefName` and
      `candidates_from_stamp.py` emit; `branch` is the older caller shape.)
    """
    if not candidate_prs:
        return True, [_PASS]

    cutoff = extract_stamp_cutoff(stamp_text)
    ledger = extract_fix_forward_shas(stamp_text)
    reasons: list[str] = []

    for pr in candidate_prs:
        branch = (
            (pr.get("branch") or pr.get("headRefName") or "").strip()
            or "<unknown>"
        )
        for commit in pr.get("commits") or []:
            if is_merge_commit(commit):
                continue
            if not _is_post_cutoff(commit, cutoff):
                continue
            oid = (commit.get("oid") or "").strip()
            if sha_listed(oid, ledger):
                continue
            headline = (commit.get("messageHeadline") or "").strip()
            named = oid or "<missing-oid>"
            suffix = f": {headline}" if headline else ""
            reasons.append(
                f"FAIL: unlisted post-stamp commit {named} on branch {branch}{suffix}"
            )

    if reasons:
        return False, reasons
    return True, [_PASS]


def _candidates_from_json(payload: object) -> list[dict]:
    if payload is None:
        return []
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("candidates", "prs", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
        if "commits" in payload:
            return [payload]
    raise ValueError(
        "candidates JSON must be a list of PR dicts, or an object with "
        "a candidates/prs/items list"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="inseat_build_rail.py",
        description=(
            "Write rail check: refuse a close stamp whose candidate PR "
            "branches carry a post-stamp non-merge commit absent from "
            "fix-forward ledger:."
        ),
    )
    parser.add_argument(
        "stamp_file",
        nargs="?",
        default="-",
        help="Stamp text or unified diff; omit or pass - to read stdin",
    )
    parser.add_argument(
        "--candidates",
        type=Path,
        default=None,
        help=(
            "JSON file of candidate PRs (list of "
            "{pr, branch|headRefName, commits: [{oid, committedDate, messageHeadline, parents}]})"
        ),
    )
    parser.add_argument(
        "--no-candidates-expected",
        action="store_true",
        help=(
            "Allow a zero-candidates run (the documented empty-list PASS). "
            "Required when --candidates is omitted; without this flag a "
            "missing --candidates exits 2 rather than PASSing on nothing."
        ),
    )
    args = parser.parse_args(argv)

    # CF6: refuse the #295 vacuous path (no --candidates, implicit []).
    # Check this before reading the stamp so the observable is the missing
    # candidates, not a missing file.
    if args.candidates is None and not args.no_candidates_expected:
        print(
            "no candidates supplied — pass --candidates <json> or --no-candidates-expected",
            file=sys.stderr,
        )
        return 2

    if args.stamp_file != "-":
        try:
            stamp_text = Path(args.stamp_file).read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError as e:
            print(f"ERROR: could not read stamp file {args.stamp_file}: {e}", file=sys.stderr)
            return 2
    else:
        stamp_text = sys.stdin.read()

    candidate_prs: list[dict] = []
    if args.candidates is not None:
        try:
            raw = args.candidates.read_text(encoding="utf-8")
            candidate_prs = _candidates_from_json(json.loads(raw))
        except (OSError, json.JSONDecodeError, ValueError) as e:
            print(f"ERROR: could not read candidates {args.candidates}: {e}", file=sys.stderr)
            return 2

    if not candidate_prs and not args.no_candidates_expected:
        print(
            "no candidates supplied — pass --candidates <json> or --no-candidates-expected",
            file=sys.stderr,
        )
        return 2

    passed, reasons = check_inseat_build_rail(stamp_text, candidate_prs)
    for msg in reasons:
        print(msg)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
