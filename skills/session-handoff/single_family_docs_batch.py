#!/usr/bin/env python3
"""Bind record-only-docs batch approval to lane-result/v1 evidence.

``scripts/merge-pr.sh`` owns the required-set log. Before each one-family
merge it appends one intent line, and nothing ever removes one::

    merge-pr: single_family_docs https://github.com/OWNER/REPO/pull/N \
head=FULL_40_HEX_SHA

A logged head may not have merged; the batch still covers it. The stdout
digest ``merge-pr: merged ... squash single_family_docs`` is not a log line.

``write`` takes that log, one ``lane-result/v1`` envelope from an independent
lane, and a new receipt path. The output's first non-blank line must be exactly
``VERDICT: APPROVE`` or ``VERDICT: CHANGES``; any later verdict-shaped line or
``[BUG]`` finding line refuses. It requires the output to list every logged
``OWNER/REPO#N@FULL_40_HEX_SHA`` token, then sha-binds the envelope and output.

``check`` re-reads the merge-pr-owned log and every receipt's envelope and
output, rehashes both, revalidates completed/zero-exit/GPT-family and the
verdict grammar, requires APPROVE and every exact entry token, then requires
exact (repo, PR, head) coverage. A missing log means no logged attempts; any
other read error refuses.

The fixed sibling close-evidence declaration supplies the exact served-model
families and reviewing role in one validated import-time snapshot.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import stat as _stat
import sys
import unicodedata
from pathlib import Path
from typing import NamedTuple, Sequence


SCHEMA = "claude-toolkit.single-family-docs-batch.v2"
LANE_SCHEMA = "lane-result/v1"
_COMPONENT = r"[A-Za-z0-9_.-]+"
_REPO_RE = re.compile(rf"^{_COMPONENT}/{_COMPONENT}$")
_HEAD_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DIGEST_RE = re.compile(
    rf"^merge-pr: single_family_docs https://github\.com/(?P<repo>{_COMPONENT}/{_COMPONENT})/"
    r"pull/(?P<pr>[1-9][0-9]*) head=(?P<head>[0-9a-f]{40})$"
)
# The output's first non-blank line, whole.
_VERDICT_RE = re.compile(r"VERDICT: (APPROVE|CHANGES)\s*")
# Closed grammar over every later line: no second verdict, no BUG finding.
_VERDICT_SHAPE_RE = re.compile(r"(?i)^\s*(#+\s*)?verdict:")
_BUG_LINE_RE = re.compile(r"^\s*[-*]\s*\[BUG\]")
# A `.` on either side glues the token to a longer identifier, so it does not
# count. One exception: a single sentence-ending `.` after the head, followed by
# zero or more closing characters, then whitespace or the end of the output. The
# closing characters are every Unicode closing bracket (category Pe) or final
# quote (category Pf), the backtick, and `)]"'*_`; the class is built once at
# import from `unicodedata`.
_TOKEN_CHARS = r"A-Za-z0-9_.@/#-"
_CLOSERS = re.escape(
    "".join(
        chr(code_point)
        for code_point in range(sys.maxunicode + 1)
        if unicodedata.category(chr(code_point)) in ("Pe", "Pf")
    )
    + "`)]\"'*_"
)
_ENTRY_TOKEN_RE = re.compile(
    rf"(?<![{_TOKEN_CHARS}])(?P<token>{_COMPONENT}/{_COMPONENT}#[1-9][0-9]*@[0-9a-f]{{40}})"
    rf"(?:(?![{_TOKEN_CHARS}])|(?=\.[{_CLOSERS}]*(?:\s|\Z)))"
)
_overrides_spec = importlib.util.spec_from_file_location(
    "docs_batch_overrides", Path(__file__).resolve().parent.parent / "_lib" / "overrides.py"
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
    spec = importlib.util.spec_from_file_location("_batch_close_evidence", path)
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
    MODEL_FAMILIES = dict(_declaration[0])
    _REVIEWING_FAMILY = _declaration[1]

_RECEIPT_FIELDS = frozenset({
    "schema",
    "verdict",
    "envelope_path",
    "envelope_sha256",
    "output_path",
    "output_sha256",
    "entries",
})
_ENTRY_FIELDS = frozenset({"repo", "pr", "head"})


class MergeEntry(NamedTuple):
    repo: str
    pr: int
    head: str

    def token(self) -> str:
        return f"{self.repo}#{self.pr}@{self.head}"

    def label(self) -> str:
        return self.token()


class BatchReceipt(NamedTuple):
    verdict: str
    envelope_path: Path
    envelope_sha256: str
    output_path: Path
    output_sha256: str
    entries: frozenset[MergeEntry]


class CheckResult(NamedTuple):
    passed: bool
    reasons: tuple[str, ...]


class Refusal(ValueError):
    pass


def parse_merge_digests(text: str) -> frozenset[MergeEntry]:
    """Return the exact logged merge set, refusing malformed marked lines."""
    entries: set[MergeEntry] = set()
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line:
            continue
        match = _DIGEST_RE.fullmatch(line)
        if match is None:
            raise Refusal(f"single_family_docs_digest_malformed: line {line_number}")
        entries.add(MergeEntry(
            match.group("repo"),
            int(match.group("pr")),
            match.group("head"),
        ))
    return frozenset(entries)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_bytes(path: Path, kind: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise Refusal(f"single_family_docs_batch_{kind}_unreadable: {path}: {exc}") from exc


def _json_object(data: bytes, kind: str) -> dict:
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise Refusal(f"single_family_docs_batch_{kind}_bad_json") from None
    if not isinstance(document, dict):
        raise Refusal(f"single_family_docs_batch_{kind}_invalid: expected object")
    return document


def _lane_evidence(data: bytes) -> tuple[str, str]:
    document = _json_object(data, "envelope")
    if document.get("schema") != LANE_SCHEMA:
        raise Refusal("single_family_docs_batch_envelope_wrong_schema")
    if document.get("completion_state") != "completed":
        raise Refusal("single_family_docs_batch_completion_state_not_completed")
    exit_status = document.get("exit_status")
    if isinstance(exit_status, bool) or exit_status != 0:
        raise Refusal("single_family_docs_batch_exit_status_not_zero")
    served_model = document.get("served_model")
    if not isinstance(served_model, str) or served_model not in MODEL_FAMILIES:
        raise Refusal(f"single_family_docs_batch_model_unknown: {served_model!r}")
    output_path = document.get("output_path")
    if not isinstance(output_path, str) or not output_path:
        raise Refusal("single_family_docs_batch_envelope_output_path_invalid")
    return MODEL_FAMILIES[served_model], output_path


def _output_text(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refusal("single_family_docs_batch_output_not_utf8") from None


def _output_verdict(text: str) -> str:
    """The verdict is the first non-blank line; no later line may be a verdict or a BUG."""
    lines = text.splitlines()
    first = next((index for index, line in enumerate(lines) if line.strip()), None)
    match = None if first is None else _VERDICT_RE.fullmatch(lines[first])
    if match is None:
        raise Refusal("single_family_docs_batch_output_verdict_not_first")
    for line_number, line in enumerate(lines[first + 1:], start=first + 2):
        if _VERDICT_SHAPE_RE.match(line):
            raise Refusal(f"single_family_docs_batch_output_verdict_conflict: line {line_number}")
        if _BUG_LINE_RE.match(line):
            raise Refusal(f"single_family_docs_batch_output_bug_line: line {line_number}")
    return match.group(1)


def _require_output_entries(text: str, entries: frozenset[MergeEntry]) -> None:
    tokens = {match.group("token") for match in _ENTRY_TOKEN_RE.finditer(text)}
    for entry in sorted(entries):
        if entry.token() not in tokens:
            raise Refusal(f"single_family_docs_batch_output_missing_entry: {entry.token()}")


def _receipt(document: object) -> BatchReceipt:
    if not isinstance(document, dict) or frozenset(document) != _RECEIPT_FIELDS:
        expected = ", ".join(sorted(_RECEIPT_FIELDS))
        raise Refusal(f"single_family_docs_batch_receipt_fields_invalid: expected {expected}")
    if document["schema"] != SCHEMA:
        raise Refusal(f"single_family_docs_batch_receipt_wrong_schema: {document['schema']}")
    verdict = document["verdict"]
    if verdict not in ("APPROVE", "CHANGES"):
        raise Refusal(f"single_family_docs_batch_receipt_verdict_invalid: {verdict}")
    for field in ("envelope_path", "output_path"):
        if not isinstance(document[field], str) or not document[field]:
            raise Refusal(f"single_family_docs_batch_receipt_{field}_invalid")
    for field in ("envelope_sha256", "output_sha256"):
        value = document[field]
        if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
            raise Refusal(f"single_family_docs_batch_receipt_{field}_invalid")
    raw_entries = document["entries"]
    if not isinstance(raw_entries, list):
        raise Refusal("single_family_docs_batch_receipt_entries_invalid: expected list")
    entries: list[MergeEntry] = []
    for index, raw in enumerate(raw_entries, start=1):
        if not isinstance(raw, dict) or frozenset(raw) != _ENTRY_FIELDS:
            raise Refusal(f"single_family_docs_batch_receipt_entry_fields_invalid: entry {index}")
        repo, pr, head = raw["repo"], raw["pr"], raw["head"]
        if not isinstance(repo, str) or _REPO_RE.fullmatch(repo) is None:
            raise Refusal(f"single_family_docs_batch_receipt_entry_repo_invalid: entry {index}")
        if isinstance(pr, bool) or not isinstance(pr, int) or pr < 1:
            raise Refusal(f"single_family_docs_batch_receipt_entry_pr_invalid: entry {index}")
        if not isinstance(head, str) or _HEAD_RE.fullmatch(head) is None:
            raise Refusal(f"single_family_docs_batch_receipt_entry_head_invalid: entry {index}")
        entries.append(MergeEntry(repo, pr, head))
    unique = frozenset(entries)
    if len(unique) != len(entries):
        raise Refusal("single_family_docs_batch_receipt_duplicate_entry")
    return BatchReceipt(
        verdict,
        Path(document["envelope_path"]),
        document["envelope_sha256"],
        Path(document["output_path"]),
        document["output_sha256"],
        unique,
    )


def parse_receipt(text: str) -> BatchReceipt:
    try:
        document = json.loads(text)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise Refusal("single_family_docs_batch_receipt_bad_json") from None
    return _receipt(document)


def _verify_evidence(receipt: BatchReceipt) -> None:
    envelope_data = _read_bytes(receipt.envelope_path, "envelope")
    if _sha256(envelope_data) != receipt.envelope_sha256:
        raise Refusal("single_family_docs_batch_envelope_sha256_mismatch")
    family, output_path = _lane_evidence(envelope_data)
    if family != _REVIEWING_FAMILY:
        raise Refusal("single_family_docs_batch_reviewing_family_not_gpt")
    if output_path != str(receipt.output_path):
        raise Refusal("single_family_docs_batch_output_path_mismatch")
    output_data = _read_bytes(receipt.output_path, "output")
    if _sha256(output_data) != receipt.output_sha256:
        raise Refusal("single_family_docs_batch_output_sha256_mismatch")
    output_text = _output_text(output_data)
    if _output_verdict(output_text) != receipt.verdict:
        raise Refusal("single_family_docs_batch_verdict_mismatch")
    _require_output_entries(output_text, receipt.entries)
    if receipt.verdict != "APPROVE":
        raise Refusal(f"single_family_docs_batch_receipt_verdict_not_approve: {receipt.verdict}")


def check_close(merge_log_text: str, receipt_texts: Sequence[str]) -> CheckResult:
    """Check the owned log and sha-bound receipt evidence without subprocesses."""
    try:
        merges = parse_merge_digests(merge_log_text)
    except Refusal as exc:
        return CheckResult(False, (str(exc),))
    if not receipt_texts:
        if merges:
            return CheckResult(False, ("single_family_docs_batch_receipt_missing",))
        return CheckResult(True, ())

    reviewed: set[MergeEntry] = set()
    try:
        for text in receipt_texts:
            receipt = parse_receipt(text)
            _verify_evidence(receipt)
            overlap = reviewed.intersection(receipt.entries)
            if overlap:
                raise Refusal(
                    "single_family_docs_batch_receipt_duplicate_coverage: "
                    + sorted(overlap)[0].label()
                )
            reviewed.update(receipt.entries)
    except Refusal as exc:
        return CheckResult(False, (str(exc),))

    reviewed_set = frozenset(reviewed)
    reasons = tuple(
        [
            f"single_family_docs_batch_receipt_missing_merge: {entry.label()}"
            for entry in sorted(merges - reviewed_set)
        ]
        + [
            f"single_family_docs_batch_receipt_unexpected_entry: {entry.label()}"
            for entry in sorted(reviewed_set - merges)
        ]
    )
    return CheckResult(not reasons, reasons)


def write_receipt(merge_log_text: str, envelope_path: Path, output: Path) -> None:
    merges = parse_merge_digests(merge_log_text)
    envelope_data = _read_bytes(envelope_path, "envelope")
    family, output_name = _lane_evidence(envelope_data)
    if family != _REVIEWING_FAMILY:
        raise Refusal("single_family_docs_batch_reviewing_family_not_gpt")
    if not merges:
        raise Refusal("single_family_docs_batch_no_logged_merges")
    output_path = Path(output_name)
    output_data = _read_bytes(output_path, "output")
    output_text = _output_text(output_data)
    verdict = _output_verdict(output_text)
    _require_output_entries(output_text, merges)
    document = {
        "schema": SCHEMA,
        "verdict": verdict,
        "envelope_path": str(envelope_path),
        "envelope_sha256": _sha256(envelope_data),
        "output_path": str(output_path),
        "output_sha256": _sha256(output_data),
        "entries": [
            {
                "repo": entry.repo,
                "pr": entry.pr,
                "head": entry.head,
            }
            for entry in sorted(merges)
        ],
    }
    _receipt(document)
    try:
        with output.open("x", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2, sort_keys=True)
            handle.write("\n")
    except OSError as exc:
        raise Refusal(f"single_family_docs_batch_receipt_write_refused: {output}: {exc}") from exc


def _read_merge_log(path: Path) -> str:
    if not os.path.lexists(path):
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise Refusal(f"single_family_docs_merge_log_unreadable: {path}: {exc}") from exc


def _read_optional_receipts(paths: Sequence[Path]) -> list[str]:
    texts = []
    for path in paths:
        if not os.path.lexists(path):
            continue
        try:
            texts.append(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError) as exc:
            raise Refusal(f"single_family_docs_batch_receipt_unreadable: {path}: {exc}") from exc
    return texts


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Write or check sha-bound single-family docs batch evidence."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    writer = commands.add_parser("write", help="Bind one GPT batch lane result to logged merges.")
    writer.add_argument("merge_log", type=Path, help="merge-pr-owned required-set log.")
    writer.add_argument("envelope", type=Path, help="Completed lane-result/v1 envelope.")
    writer.add_argument("receipt", type=Path, help="New receipt path; must not exist.")
    checker = commands.add_parser("check", help="Run the session-close check.")
    checker.add_argument("merge_log", type=Path, help="merge-pr-owned required-set log; may be absent.")
    checker.add_argument("receipts", type=Path, nargs="+", help="Receipt path(s); absent paths are ignored.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if _declaration_error is not None:
        print(f"REFUSE: single_family_docs_batch_declaration_invalid: {_declaration_error}")
        return 1
    try:
        merge_log_text = _read_merge_log(args.merge_log)
        if args.command == "write":
            write_receipt(merge_log_text, args.envelope, args.receipt)
            count = len(parse_receipt(args.receipt.read_text(encoding="utf-8")).entries)
            print(f"WROTE: single-family docs batch receipt for {count} merge(s)")
            return 0
        receipt_texts = _read_optional_receipts(args.receipts)
        result = check_close(merge_log_text, receipt_texts)
    except Refusal as exc:
        print(f"REFUSE: {exc}")
        return 1

    if result.passed:
        count = len(parse_merge_digests(merge_log_text))
        print(f"PASS: single-family docs batch receipt covers {count} merge(s)")
        return 0
    for reason in result.reasons:
        print(f"REFUSE: {reason}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
