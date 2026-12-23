#!/usr/bin/env python3
"""Packet writer and open-PR diff helper for handoff packets.

Ensures that before `packet final` is sent, every open
branch PR from `gh` across target repos is listed in the packet's
§ 3, so a held PR cannot fall out of the handoff packets.

Any open PR missing from § 3 is added with its identifier (inferred from its
head branch or title) or flagged `UNOWNED`.

With `--scratch DIR` it also reads the lane picks log in DIR and flags every
pick made against pool guidance as a DEFECT (the rule and the log format are in
`skills/_lib/lane_picks.py`).

`--check` also lints the packet's `ITEMS:` lines, the ids a continuation
launch moves to its successor (`scripts/launch-seat.sh`), against the one
grammar `skills/launch-seat/launch_rows.py` holds (ported from
`scripts/ledger-drift.py`): each near miss is one line
`error: ITEMS line: <reason>` and exit 1.
"""

from __future__ import annotations

import argparse
from collections import Counter
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

PR_LIMIT = 1000
ROW_BRANCH_RE = re.compile(
    r"roll-(?:queue-)?(?:[a-zA-Z]{1,3}/)?([a-zA-Z]{1,3})[-/]?(\d{1,3}|fyi)\b",
    re.IGNORECASE,
)
ROW_TITLE_RE = re.compile(
    r"\b([A-Z]{1,3}(?:-\d{1,3}|-FYI|\d{1,3}))\b",
    re.IGNORECASE,
)
SECTION_3_RE = re.compile(
    r"^## § 3(?:\s[^\n]*)?\n(.*?)(?=^## |\Z)",
    re.MULTILINE | re.DOTALL,
)
SECTION_3_LEDGER_FIELDS = (
    "PR and head",
    "round per family",
    "last verdict per family",
    "open BUG ids",
    "hand-back and result paths",
    "grants and waivers",
    "next step",
    "title",
)
SECTION_3_FILL = "<fill>"
SECTION_3_ROW_RE = re.compile(r"^(?:[-*+]|\d+\.)[ \t]+(\S+)")
# Every character `str.splitlines` treats as a line boundary. § 3 is split
# on LF only, and `--write` turns all of these in a PR title into a space,
# so title text can never start a row or a field.
LINE_SEPARATORS_RE = re.compile(r"[\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]+")
# Head line: `- <row>: <owner/repo>#<n> [<STATUS WORDS>]` or the PR URL in
# place of `<owner/repo>#<n>`. No title, no parentheses and no labels here.
SECTION_3_HEAD_RE = re.compile(
    r"^(?:[-*+]|\d+\.)[ \t]+(?P<row>[^\s:]+):[ \t]+"
    r"(?P<ref>[\w.-]+/[\w.-]+#\d+|https?://[^\s\[\]()]+/pull/\d+)[ \t]+"
    r"\[(?P<status>[^\s\[\]()][^\[\]()\n]*)\][ \t]*$"
)
# One `<label>: <value>` per continuation line, label anchored at the line
# start. `title` is a label like the others; its value runs to end of line
# and is never inspected for structure.
SECTION_3_LABEL_RE = re.compile(
    r"^[ \t]*(?P<label>"
    + "|".join(re.escape(field) for field in SECTION_3_LEDGER_FIELDS)
    + r"):(?P<value>.*)$"
)


def extract_section_3(packet_text: str) -> str:
    """Extract the body text of § 3 from the packet."""
    match = SECTION_3_RE.search(packet_text)
    return match.group(1) if match else ""


def extract_row_id(head_ref: str, title: str = "") -> str | None:
    """Extract an item identifier from branch name or PR title."""
    if head_ref:
        m = ROW_BRANCH_RE.search(head_ref)
        if m:
            prefix = m.group(1).upper()
            suffix = m.group(2).upper()
            return f"{prefix}-{suffix}" if suffix == "FYI" else f"{prefix}{suffix}"
    if title:
        m = ROW_TITLE_RE.search(title)
        if m:
            return m.group(1).upper()
    return None


def pr_repo(pr: dict[str, Any]) -> str | None:
    """Get the repository slug from the record or its PR URL."""
    repository = pr.get("repository") or {}
    if isinstance(repository, dict):
        repository = repository.get("nameWithOwner")
    if pr.get("repo") or repository:
        return pr.get("repo") or repository
    path = urlparse(pr.get("url", "")).path
    match = re.fullmatch(r"/([^/]+)/([^/]+)/pull/\d+/?", path)
    return f"{match.group(1)}/{match.group(2)}" if match else None


def pr_matches_section_3(
    pr: dict[str, Any], section_3_text: str, *, branch_is_unique: bool = False
) -> bool:
    """Check if an open PR is already referenced in § 3."""
    if not section_3_text.strip():
        return False

    number = str(pr.get("number", ""))
    repo = pr_repo(pr)
    if repo and number and re.search(
        rf"(?<![\w/]){re.escape(repo)}#{re.escape(number)}(?!\d)", section_3_text
    ):
        return True

    url = pr.get("url")
    if url and re.search(rf"{re.escape(url)}(?!\d)", section_3_text):
        return True

    head_ref = pr.get("headRefName")
    if head_ref and repo:
        branch_pattern = rf"(?<![\w/-]){re.escape(head_ref)}(?![\w/-])"
        repo_pattern = rf"(?<![\w/]){re.escape(repo)}(?![\w/-])"
        for line in section_3_text.split("\n"):
            if not re.search(branch_pattern, line) or not re.search(repo_pattern, line):
                continue
            if re.search(r"[\w.-]+/[\w.-]+#\d+|/pull/\d+", line):
                continue
            mentioned_numbers = re.findall(r"(?<!\w)#(\d+)(?!\d)", line)
            if number in mentioned_numbers or (not mentioned_numbers and branch_is_unique):
                return True

    return False


def format_lane_entry(
    pr: dict[str, Any],
    row_id: str | None = None,
    status: str = "UNVERIFIED",
) -> str:
    """Format a § 3 row: the head line, then one ledger label per line.

    The ledger values are `<fill>` placeholders the seat replaces before
    `--check`; the PR title goes last, on its own `title:` line.
    """
    tag = row_id if (row_id and row_id != "UNOWNED") else "UNOWNED"
    number = pr.get("number", "")
    title = LINE_SEPARATORS_RE.sub(" ", pr.get("title", "") or "").strip()
    url = (pr.get("url", "") or "").strip()
    repo = pr_repo(pr)

    if repo:
        pr_ref = f"{repo}#{number}"
    elif url:
        pr_ref = url
    else:
        pr_ref = f"#{number}"
    head = f"- {tag}: {pr_ref}"
    if status:
        head += f" [{status}]"
    lines = [head]
    for field in SECTION_3_LEDGER_FIELDS:
        if field == "title":
            continue
        lines.append(f"  {field}: {SECTION_3_FILL}")
    lines.append(f"  title: {title or SECTION_3_FILL}")
    return "\n".join(lines)


def diff_open_prs_against_section_3(
    packet_text: str,
    open_prs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Identify open roll-* PRs missing from packet § 3.

    Returns a list of dicts for missing PRs:
        {
            "pr": pr_dict,
            "row_id": "IDENTIFIER" | "UNOWNED",
            "flagged": "UNOWNED" | None,
            "formatted_line": "- ...",
        }
    """
    sec3 = section_3_row_refs(extract_section_3(packet_text))
    missing: list[dict[str, Any]] = []
    branch_counts = Counter(
        (pr_repo(pr), pr.get("headRefName")) for pr in open_prs
    )

    for pr in open_prs:
        branch_key = (pr_repo(pr), pr.get("headRefName"))
        if pr_matches_section_3(pr, sec3, branch_is_unique=branch_counts[branch_key] == 1):
            continue
        row_id = extract_row_id(
            pr.get("headRefName", ""),
            pr.get("title", ""),
        )
        flagged = "UNOWNED" if row_id is None else None
        tag = row_id if row_id is not None else "UNOWNED"
        formatted_line = format_lane_entry(pr, row_id=tag)
        missing.append({
            "pr": pr,
            "row_id": tag,
            "flagged": flagged,
            "formatted_line": formatted_line,
        })

    return missing


def reconcile_packet_section_3(
    packet_text: str,
    open_prs: list[dict[str, Any]],
    default_status: str = "UNVERIFIED",
) -> tuple[str, list[dict[str, Any]]]:
    """Diff open PRs against § 3 and update packet_text with missing entries."""
    missing = diff_open_prs_against_section_3(packet_text, open_prs)
    if not missing:
        return packet_text, []

    new_lines = [item["formatted_line"] for item in missing]
    addition_block = "\n".join(new_lines) + "\n"

    match = SECTION_3_RE.search(packet_text)
    if match:
        end_pos = match.end(1)
        body = match.group(1)
        sep = "" if body.endswith("\n") or not body else "\n"
        updated = packet_text[:end_pos] + sep + addition_block + packet_text[end_pos:]
        return updated, missing

    # § 3 not present; insert before § 4 or append
    sec4_match = re.search(r"^## § 4\b", packet_text, re.MULTILINE)
    insert_block = f"## § 3 Lanes\n{addition_block}\n"
    if sec4_match:
        pos = sec4_match.start()
        updated = packet_text[:pos] + insert_block + packet_text[pos:]
    else:
        sep = "\n\n" if not packet_text.endswith("\n") else "\n"
        updated = packet_text + sep + insert_block
    return updated, missing


def list_open_roll_prs(repos: list[str] | None = None) -> list[dict[str, Any]]:
    """Query GitHub via `gh pr list --state open --search 'head:roll-'`."""
    env = dict(os.environ, NO_COLOR="1")
    target_repos = repos if repos else [None]
    all_prs: list[dict[str, Any]] = []

    for repo in target_repos:
        cmd = [
            "gh",
            "pr",
            "list",
            "--state",
            "open",
            "--search",
            "head:roll-",
            "--limit",
            str(PR_LIMIT),
            "--json",
            "number,title,headRefName,url,isDraft",
        ]
        if repo:
            cmd.extend(["--repo", repo])
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=True,
                env=env,
            )
            data = json.loads(res.stdout)
            if not isinstance(data, list) or len(data) >= PR_LIMIT:
                raise ValueError(f"PR query returned an invalid or saturated result for {repo or 'current repo'}")
            for item in data:
                if repo and "repo" not in item:
                    item["repo"] = repo
                all_prs.append(item)
        except (subprocess.CalledProcessError, FileNotFoundError, json.JSONDecodeError) as err:
            raise RuntimeError(f"gh pr list failed for {repo or 'current repo'}: {err}") from err

    return all_prs


def _load_lane_picks():
    """The lane picks module, loaded by path so any caller's sys.path works."""
    cached = sys.modules.get("lane_picks")
    if cached is not None:
        return cached
    path = Path(__file__).resolve().parents[1] / "_lib" / "lane_picks.py"
    spec = importlib.util.spec_from_file_location("lane_picks", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["lane_picks"] = module
    spec.loader.exec_module(module)
    return module


def _load_launch_rows():
    """The ITEMS grammar's module, skills/launch-seat/launch_rows.py, loaded by path."""
    cached = sys.modules.get("launch_rows")
    if cached is not None:
        return cached
    path = Path(__file__).resolve().parents[1] / "launch-seat" / "launch_rows.py"
    spec = importlib.util.spec_from_file_location("launch_rows", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["launch_rows"] = module
    spec.loader.exec_module(module)
    return module


def items_line_reasons(packet_text: str) -> list[str]:
    """The refusal reason of every ITEMS line near miss in the packet, in order."""
    grammar = _load_launch_rows()
    reasons = []
    for line in packet_text.splitlines():
        try:
            grammar.parse_items_line(line)
        except grammar.GrammarError as refusal:
            reasons.append(str(refusal))
    return reasons


def check_items_lines(packet_text: str) -> int:
    """Refuse a packet whose ITEMS line misses the grammar (exit 1)."""
    reasons = items_line_reasons(packet_text)
    for reason in reasons:
        print(f"error: ITEMS line: {reason}", file=sys.stderr)
    return 1 if reasons else 0


def check_lane_picks(scratches: list[Path], check: bool) -> int:
    """Report defects in each scratch's picks log; 2 on a log that cannot be read.

    A defect makes the result 1 only with `check`, as a missing PR does. A log
    that cannot be read is an error whatever the mode: it is never read as clean.
    """
    try:
        picks = _load_lane_picks()
    except (ImportError, OSError, SyntaxError) as err:
        print(f"error: lane picks: {err}", file=sys.stderr)
        return 2
    result = 0
    for scratch in scratches:
        if not scratch.is_dir():
            print(f"error: lane picks: scratch directory not found: {scratch}", file=sys.stderr)
            result = 2
            continue
        try:
            defects, count, present = picks.check_scratch(scratch)
        except picks.PickLogError as err:
            print(f"error: lane picks: {err}", file=sys.stderr)
            result = 2
            continue
        if not present:
            print(f"Lane picks: no picks log in {scratch} (nothing to check; not a defect)")
        elif not defects:
            print(f"OK: {count} lane pick(s) in {scratch}, none against pool guidance")
        else:
            print(f"Found {len(defects)} lane pick defect(s) in {scratch}:")
            for defect in defects:
                print(f"  - {defect.describe()}")
            if check and result == 0:
                result = 1
    return result


def parse_section_3_row(
    row_text: str,
) -> tuple[dict[str, str] | None, dict[str, str], list[str]]:
    """Parse one § 3 row into (head, fields, errors).

    head is the head line's `row`, `ref` and `status`, or None when the head
    line does not parse. fields maps each ledger label found on a
    continuation line to its stripped value (possibly empty). errors names
    every refusal: an unparseable head line, a repeated label, a
    continuation line with no ledger label, and any line after `title:`.
    """
    errors: list[str] = []
    first, _nl, rest = row_text.partition("\n")
    head_match = SECTION_3_HEAD_RE.match(first)
    head = head_match.groupdict() if head_match else None
    if head is None:
        errors.append(f"head line does not parse: {first.strip()!r}")
    fields: dict[str, str] = {}
    for line in rest.split("\n"):
        if not line.strip():
            continue
        if "title" in fields:
            errors.append(f"line after title: {line.strip()!r}")
        match = SECTION_3_LABEL_RE.match(line)
        if match is None:
            errors.append(f"unlabelled line: {line.strip()!r}")
            continue
        label = match.group("label")
        if label in fields:
            errors.append(f"repeated ledger label: {label}")
            continue
        fields[label] = match.group("value").strip()
    return head, fields, errors


def group_section_3(
    section_3_text: str,
) -> tuple[list[tuple[str, str]], list[tuple[int, str]]]:
    """Split § 3 into rows and stray lines.

    A row starts at a column-0 `-`, `*`, `+` or `N.` marker; its indented
    continuation lines stay with it. A blank line or unindented text ends
    the row. Every nonblank line that is neither a row head nor an indented
    continuation is returned as (1-based § 3 line number, line). The text is
    split on LF only.
    """
    rows: list[tuple[str, str]] = []
    strays: list[tuple[int, str]] = []
    current_id: str | None = None
    current_lines: list[str] = []

    def flush() -> None:
        nonlocal current_id, current_lines
        if current_id is not None:
            rows.append((current_id, "\n".join(current_lines)))
        current_id = None
        current_lines = []

    for number, line in enumerate(section_3_text.split("\n"), start=1):
        match = SECTION_3_ROW_RE.match(line)
        if match:
            flush()
            current_id = match.group(1).rstrip(":")
            current_lines = [line]
        elif current_id is not None and line[:1] in (" ", "\t"):
            current_lines.append(line)
        else:
            flush()
            if line.strip():
                strays.append((number, line))
    flush()
    return rows, strays


def iter_section_3_rows(section_3_text: str) -> list[tuple[str, str]]:
    """Return (row_id, row_text) for each § 3 row (see `group_section_3`)."""
    return group_section_3(section_3_text)[0]


def section_3_row_refs(section_3_text: str) -> str:
    """The parsed PR ref of each § 3 row head, one per line.

    Open PRs are matched against these alone: the `ref` group of
    `SECTION_3_HEAD_RE` (`owner/repo#n` or the PR URL). A PR named in a row
    id, a status, a title, a ledger value or a stray line does not count as
    listed, and a head line that does not parse lists no PR.
    """
    rows, _strays = group_section_3(section_3_text)
    refs = []
    for _row_id, row_text in rows:
        match = SECTION_3_HEAD_RE.match(row_text.split("\n", 1)[0])
        if match:
            refs.append(match.group("ref"))
    return "\n".join(refs)


def check_section_3_ledger(packet_text: str) -> int:
    """Refuse a § 3 that holds a stray line, or a row that does not parse
    or lacks a round-ledger field."""
    if SECTION_3_RE.search(packet_text) is None:
        print("error: packet missing § 3", file=sys.stderr)
        return 1
    result = 0
    rows, strays = group_section_3(extract_section_3(packet_text))
    for number, line in strays:
        print(
            f"error: § 3 line {number} is not a row or its indented "
            f"continuation: {line.strip()!r}",
            file=sys.stderr,
        )
        result = 1
    for row_id, row_text in rows:
        _head, fields, errors = parse_section_3_row(row_text)
        for error in errors:
            print(f"error: {row_id} {error}", file=sys.stderr)
            result = 1
        for field in SECTION_3_LEDGER_FIELDS:
            value = fields.get(field, "")
            if not value or SECTION_3_FILL in value:
                print(
                    f"error: {row_id} missing ledger field: {field}",
                    file=sys.stderr,
                )
                result = 1
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Diff open roll-* PRs against packet § 3 before packet final."
    )
    parser.add_argument(
        "--packet",
        type=Path,
        required=True,
        help="Path to handoff packet file (e.g. handoff.txt)",
    )
    parser.add_argument(
        "--repo",
        action="append",
        dest="repos",
        default=[],
        help="Repository slug(s) to query (e.g. smithadifd/claude-toolkit). Repeatable.",
    )
    parser.add_argument(
        "--prs-json",
        type=Path,
        help="Path to JSON file containing PR records (offline / test fixture)",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Write missing PR entries directly to the packet file under § 3",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if any open roll-* PR is missing from § 3, "
        "any lane pick in --scratch is a defect, "
        "or any § 3 in-flight row is missing a round-ledger field",
    )
    parser.add_argument(
        "--scratch",
        action="append",
        dest="scratches",
        type=Path,
        default=[],
        help="Lane scratch directory whose lane-picks.jsonl is checked for picks "
        "made against pool guidance. Repeatable.",
    )

    args = parser.parse_args(argv)

    if not args.packet.is_file():
        print(f"error: packet file not found: {args.packet}", file=sys.stderr)
        return 2

    packet_text = args.packet.read_text(encoding="utf-8")

    pr_result = check_open_prs(args, packet_text)
    if pr_result == 2:
        return 2
    ledger_result = 0
    if args.check:
        ledger_result = check_section_3_ledger(packet_text)
        ledger_result = check_items_lines(packet_text) or ledger_result
    if not args.scratches:
        return pr_result or ledger_result
    picks_result = check_lane_picks(args.scratches, args.check)
    if 2 in (pr_result, picks_result):
        return 2
    return pr_result or ledger_result or picks_result


def check_open_prs(args: argparse.Namespace, packet_text: str) -> int:
    """Diff open roll-* PRs against § 3 (and `--write` the missing ones)."""
    if args.prs_json:
        open_prs = json.loads(args.prs_json.read_text(encoding="utf-8"))
    else:
        try:
            open_prs = list_open_roll_prs(args.repos)
        except (RuntimeError, ValueError) as err:
            print(f"error: {err}", file=sys.stderr)
            return 2

    missing = diff_open_prs_against_section_3(packet_text, open_prs)

    if not missing:
        print(f"OK: all {len(open_prs)} open roll-* PR(s) present in § 3")
        return 0

    print(f"Found {len(missing)} open roll-* PR(s) missing from § 3:")
    for item in missing:
        pr = item["pr"]
        num = pr.get("number")
        title = pr.get("title", "")
        flag = f" [{item['flagged']}]" if item["flagged"] else f" [row: {item['row_id']}]"
        print(f"  - #{num}{flag}: {title}")

    if args.write:
        updated_text, _ = reconcile_packet_section_3(packet_text, open_prs)
        args.packet.write_text(updated_text, encoding="utf-8")
        print(f"Updated {args.packet} (§ 3 reconciled with {len(missing)} missing PR(s))")

    if args.check and missing:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
