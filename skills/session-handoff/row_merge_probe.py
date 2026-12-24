#!/usr/bin/env python3
"""Report merged queue-row PRs whose row receipt is absent or disagrees."""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Sequence

_spec = importlib.util.spec_from_file_location(
    "row_merge_probe_sot_rows",
    Path(__file__).resolve().parent.parent / "_lib" / "sot_rows.py",
)
_sot_rows = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
sys.modules[_spec.name] = _sot_rows
_spec.loader.exec_module(_sot_rows)

_URL_PR_RE = re.compile(
    r"https://github\.com/(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(?P<number>\d+)"
)
_SHORT_PR_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])(?P<repo>[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)#(?P<number>\d+)\b"
)
_TIMESTAMP = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})"
# writeback --merged form: no independent mergedAt field — the leading stamp is
# writeback's own clock, not GitHub's, so only the merge sha is comparable.
_MERGED_RECEIPT_RE = re.compile(
    r"^(?P<stamp>" + _TIMESTAMP + r") "
    r"(?P<row>[A-Za-z][A-Za-z0-9_-]*) (?P<pr>\S+) reviewed-head [0-9a-fA-F]{7,40} "
    r"MERGED (?P<commit>[0-9a-fA-F]{7,40})$"
)
# writeback --receipt form: the live grammar, e.g.
# "2026-09-24T22:47:58Z DH2 521 reviewed-head ef38bc3 RECEIPT MERGED
#  2026-09-24T22:47:39Z as 85b6f6e0c024a5dc (squash, --match-head-commit), ..."
# The leading stamp is still writeback's clock; the real merge time is the
# timestamp that follows "RECEIPT MERGED". Trailing prose after the sha is
# free-form and not matched.
_RECEIPT_FORM_RE = re.compile(
    r"^(?P<stamp>" + _TIMESTAMP + r") "
    r"(?P<row>[A-Za-z][A-Za-z0-9_-]*) (?P<pr>\S+) reviewed-head [0-9a-fA-F]{7,40} "
    r"RECEIPT MERGED (?P<merged_at>" + _TIMESTAMP + r") "
    r"as (?P<commit>[0-9a-fA-F]{7,40})(?:\s.*)?$"
)
_RECEIPT_SEPARATOR = " · "
_EXPLICIT_PR_FIELD_RE = re.compile(r"^PR:\s*`?(?P<pr>.+?)`?\s*$")
_BARE_PR_RE = re.compile(r"(?<![A-Za-z0-9_./-])#(?P<number>\d+)\b")


@dataclass(frozen=True)
class PullRequest:
    repo: str
    number: int

    @property
    def label(self) -> str:
        return f"{self.repo}#{self.number}"


@dataclass
class QueueRow:
    row_id: str
    text: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Receipt:
    # None for the writeback --merged form, which carries no independent
    # GitHub merge time — only the sha is comparable there.
    merged_at: str | None
    commit: str


@dataclass(frozen=True)
class LiveState:
    state: str
    merge_commit: str | None
    merged_at: str | None


def _pr_references(text: str) -> list[PullRequest]:
    references: list[tuple[int, PullRequest]] = []
    url_spans: list[tuple[int, int]] = []
    for match in _URL_PR_RE.finditer(text):
        references.append(
            (match.start(), PullRequest(match.group("repo"), int(match.group("number"))))
        )
        url_spans.append(match.span())
    for match in _SHORT_PR_RE.finditer(text):
        if any(start <= match.start() < end for start, end in url_spans):
            continue
        references.append(
            (match.start(), PullRequest(match.group("repo"), int(match.group("number"))))
        )
    unique: list[PullRequest] = []
    seen: set[tuple[str, int]] = set()
    for _, reference in sorted(references, key=lambda item: item[0]):
        key = (reference.repo, reference.number)
        if key not in seen:
            unique.append(reference)
            seen.add(key)
    return unique


def discover_rows(sot_text: str, queue: str) -> list[QueueRow]:
    lines = sot_text.splitlines()
    span = _sot_rows.queue_span(lines, queue, boundary="queue")
    if span is None:
        raise ValueError(f"queue_missing {queue}")
    start, end = span
    section_lines = lines[start:end]
    section_text = "\n".join(section_lines)
    rows: dict[str, QueueRow] = {}

    for body in _sot_rows.iter_queue_table_bodies(section_text):
        for line in body:
            cells = _sot_rows.split_table_row(line, trim_outer=True)
            if len(cells) != 6 or not _sot_rows.is_row_id(cells[0]):
                continue
            row = rows.setdefault(cells[0], QueueRow(cells[0]))
            row.text.extend(cells)

    for index, line in enumerate(section_lines):
        if line.strip() != _sot_rows.CONTRACT_MARKER:
            continue
        row_id = _sot_rows.contract_heading_id(section_lines, index)
        if row_id is None:
            continue
        try:
            block, fields = _sot_rows.parse_contract_fields(section_lines, index)
        except _sot_rows.ContractShapeError as exc:
            raise ValueError(f"contract_parse_error {row_id}: {exc}") from exc
        row = rows.setdefault(row_id, QueueRow(row_id))
        row.text.append(block)
        row.decisions.extend(fields["DECISIONS"].split(_RECEIPT_SEPARATOR))

    return list(rows.values())


def _owned_pr_fields(row: QueueRow) -> list[str]:
    fields: list[str] = []
    for text in row.text:
        for line in text.splitlines():
            match = _EXPLICIT_PR_FIELD_RE.fullmatch(line.strip())
            if match is not None:
                fields.append(match.group("pr"))
    for entry in row.decisions:
        match, _ = _receipt_match(entry.strip())
        if match is not None and match.group("row") == row.row_id:
            fields.append(match.group("pr"))
    return fields


def row_prs(row: QueueRow, repo: str | None) -> tuple[list[PullRequest], bool]:
    """Return PRs explicitly assigned to this record and whether any lack a repo."""
    references: list[PullRequest] = []
    unresolved = False
    for pr_field in _owned_pr_fields(row):
        field_references = _pr_references(pr_field)
        bare_references = [
            int(match.group("number")) for match in _BARE_PR_RE.finditer(pr_field)
        ]
        if len(field_references) == 1 and not bare_references:
            references.extend(field_references)
        elif not field_references and len(bare_references) == 1:
            if repo is None:
                unresolved = True
            else:
                references.append(PullRequest(repo, bare_references[0]))
        elif pr_field.isdigit():
            if repo is None:
                unresolved = True
            else:
                references.append(PullRequest(repo, int(pr_field)))
    unique: list[PullRequest] = []
    for reference in references:
        for index, current in enumerate(unique):
            if not _same_pr(current, reference):
                continue
            if "/" not in current.repo and "/" in reference.repo:
                unique[index] = reference
            break
        else:
            unique.append(reference)
    return unique, unresolved


def informational_prs(
    row: QueueRow, owned: Sequence[PullRequest]
) -> list[PullRequest]:
    """Return cited PRs that are not explicitly assigned to this record."""
    references: list[PullRequest] = []
    for text in row.text:
        references.extend(_pr_references(text))

    informational: list[PullRequest] = []
    for reference in references:
        if any(_same_pr(reference, pr) for pr in owned):
            continue
        if not any(_same_pr(reference, current) for current in informational):
            informational.append(reference)
    return informational


def _receipt_match(entry: str) -> tuple[re.Match[str] | None, bool]:
    """Match a decisions entry against either receipt grammar.

    Returns ``(match, has_merge_time)``; ``has_merge_time`` is True only for
    the ``--receipt`` form, whose ``merged_at`` group is GitHub's own merge
    time rather than writeback's stamp clock.
    """
    match = _RECEIPT_FORM_RE.fullmatch(entry)
    if match is not None:
        return match, True
    match = _MERGED_RECEIPT_RE.fullmatch(entry)
    if match is not None:
        return match, False
    return None, False


def _same_pr(left: PullRequest, right: PullRequest) -> bool:
    return left.number == right.number and (
        left.repo == right.repo or left.repo.rsplit("/", 1)[-1] == right.repo.rsplit("/", 1)[-1]
    )


def merged_receipts(row: QueueRow, pr: PullRequest) -> list[Receipt]:
    receipts: list[Receipt] = []
    for entry in row.decisions:
        match, has_merge_time = _receipt_match(entry.strip())
        if match is None or match.group("row") != row.row_id:
            continue
        pr_field = match.group("pr")
        references = _pr_references(pr_field)
        if references:
            if len(references) != 1 or not _same_pr(references[0], pr):
                continue
        elif pr_field.isdigit():
            if int(pr_field) != pr.number:
                continue
        else:
            continue
        merged_at = match.group("merged_at") if has_merge_time else None
        receipts.append(Receipt(merged_at, match.group("commit")))
    return receipts


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if parsed.tzinfo is None:
        raise ValueError("timestamp_has_no_timezone")
    return parsed.astimezone(timezone.utc)


def _commit_matches(receipt: str, live: str) -> bool:
    receipt = receipt.lower()
    live = live.lower()
    return live.startswith(receipt) or receipt.startswith(live)


def finding_for(row: QueueRow, pr: PullRequest, live: LiveState) -> str | None:
    if live.state.upper() != "MERGED":
        return None
    if live.merge_commit is None or live.merged_at is None:
        raise ValueError("merged_pr_missing_merge_fields")
    receipts = merged_receipts(row, pr)
    if not receipts:
        return (
            f"unstamped_merge {row.row_id} {pr.label} "
            f"{live.merge_commit} {live.merged_at}"
        )
    live_time = _parse_time(live.merged_at)

    def _receipt_matches(receipt: Receipt) -> bool:
        if not _commit_matches(receipt.commit, live.merge_commit):
            return False
        if receipt.merged_at is None:
            # --merged form: no GitHub merge time to compare, sha is enough.
            return True
        return _parse_time(receipt.merged_at) == live_time

    if any(_receipt_matches(receipt) for receipt in receipts):
        return None
    receipt_state = ",".join(
        f"{receipt.commit}@{receipt.merged_at}" for receipt in receipts
    )
    return (
        f"receipt_mismatch {row.row_id} {pr.label} {live.merge_commit} "
        f"{live.merged_at} receipt={receipt_state}"
    )


def read_live_state(gh: str, pr: PullRequest, timeout: float) -> LiveState:
    command = [
        gh,
        "pr",
        "view",
        str(pr.number),
        "--repo",
        pr.repo,
        "--json",
        "state,mergeCommit,mergedAt",
    ]
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"gh_failed {pr.label}: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().replace("\n", " ")
        raise ValueError(f"gh_failed {pr.label}: exit {result.returncode} {detail}".rstrip())
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError(f"gh_invalid_json {pr.label}: {exc.msg}") from exc
    state = payload.get("state")
    if not isinstance(state, str):
        raise ValueError(f"gh_invalid_state {pr.label}")
    merge_commit_value = payload.get("mergeCommit")
    if isinstance(merge_commit_value, dict):
        merge_commit = merge_commit_value.get("oid")
    else:
        merge_commit = merge_commit_value
    if merge_commit is not None and not isinstance(merge_commit, str):
        raise ValueError(f"gh_invalid_merge_commit {pr.label}")
    merged_at = payload.get("mergedAt")
    if merged_at is not None and not isinstance(merged_at, str):
        raise ValueError(f"gh_invalid_merged_at {pr.label}")
    return LiveState(state, merge_commit, merged_at)


def exit_code(findings: Sequence[str], errors: Sequence[str]) -> int:
    return 2 if errors else int(bool(findings))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sot_path", type=Path)
    parser.add_argument("--queue", required=True)
    parser.add_argument("--gh", default="gh", help="gh executable (inject a fake in tests)")
    parser.add_argument(
        "--repo",
        default=None,
        help="owner/name used to resolve a receipt's bare PR number when no row cell names a repo",
    )
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args(argv)

    findings: list[str] = []
    errors: list[str] = []
    informational: list[str] = []
    try:
        section = _sot_rows.read_queue_section(args.sot_path, args.queue, boundary="queue")
        if section is None:
            raise ValueError(f"queue_missing {args.queue}")
        rows = discover_rows(section[1], args.queue)
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"could_not_verify {exc}", file=sys.stderr)
        return 2

    for row in rows:
        prs, unresolved = row_prs(row, args.repo)
        informational.extend(
            f"informational_reference {row.row_id} {pr.label}"
            for pr in informational_prs(row, prs)
        )
        if unresolved:
            errors.append(
                f"could_not_verify {row.row_id} pr_repo_unknown "
                "owned PR is a bare number and no --repo was given"
            )
            continue
        if len(prs) > 1:
            errors.append(
                f"could_not_verify {row.row_id} multiple_prs "
                + ",".join(pr.label for pr in prs)
            )
            continue
        if not prs:
            continue
        pr = prs[0]
        try:
            live = read_live_state(args.gh, pr, args.timeout)
            finding = finding_for(row, pr, live)
        except ValueError as exc:
            errors.append(f"could_not_verify {row.row_id} {pr.label} {exc}")
            continue
        if finding is not None:
            findings.append(finding)

    for reference in informational:
        print(reference)
    for finding in findings:
        print(finding)
    for error in errors:
        print(error, file=sys.stderr)
    return exit_code(findings, errors)


if __name__ == "__main__":
    raise SystemExit(main())
