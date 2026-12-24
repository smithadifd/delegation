#!/usr/bin/env python3
"""Compact one-line summaries of review verdict files.

The orchestrator's context diet:
never `cat` or `read` a verdict file, a build log, or a `gh pr diff` into
context. This script is the verdict half of that rule — one line per file,
<= 10 lines total:

    <row> · <reviewer> · r<n> · <VERDICT> · <findings count> findings · <first bullet>

Two live verdict shapes are recognized (CV8):
  - JSON review object: `{"verdict": "...", "findings": [{"severity": ...,
    "issue"/"claim"/"message"/"description": ..., ...}], ...}`.
  - Sonnet plain text: a `VERDICT:` line plus a `FINDINGS` section of
    top-level `-`/`*`/`+`/`N.` bullets (CF8's original shape).
An input matching neither shape prints a loud `UNPARSED` line instead of a
silent `UNKNOWN`/`0 findings`, and the process exits 3 — never a silent zero.
For plain-text `APPROVE`, a populated findings section or an evidence line
(`Evidence: <text>` or non-placeholder content below an Evidence heading)
shows the review's work. If both are absent, the line starts `NOT-COUNTED: <file>` and
the process exits 5.

Findings headings arrive decorated in several ways — `FINDINGS:`,
`## FINDINGS`, `## Findings`, `**Findings**` — so the decoration is
stripped before the heading is matched. Only top-level bullets are
findings: a bullet indented deeper than the first bullet of the block is
a sub-point of that finding, not another finding. Recognized category
labels (such as `Correctness:`) group findings rather than count as one.
Each input is a single report; multi-report anthologies are not supported.

A verdict that asserts findings exist (`APPROVE_WITH_FINDINGS`,
`REQUEST_CHANGES`) paired with a parsed count of zero contradicts itself.
That line prints `FINDINGS-UNCOUNTED` in place of the count and exits 4,
so a reader of the summary line alone can never mistake it for a clean
review. An unclosed code fence also makes the count untrustworthy and
takes the same FINDINGS-UNCOUNTED / exit 4 path, even for APPROVE.

CLI:
    python3 review_summary.py <verdict-file>...

Filename shape (CF3): `review-<row>-<reviewer>-r<n>.txt`, with fallback
`review-<row>-<reviewer>.txt` (round defaults to 1).

Exit 0 on success. Exit 2 on a 0-byte file or any file error. Exit 3 if
any input's verdict shape could not be recognized as either a JSON review object or
Sonnet plain text (its line still prints, marked `UNPARSED`). Exit 4 if
every verdict shape was recognized but at least one file's verdict
asserts findings while zero were parsed, or has an unclosed code fence
(its line still prints, marked `FINDINGS-UNCOUNTED`). Exit 5 if every
verdict shape and count is trustworthy but a plain-text `APPROVE` has
neither a findings heading nor an evidence line (its line starts
`NOT-COUNTED: <file>`). Precedence is 3, then 4, then 5. A 0-byte file is
reported as 0 bytes; LOST vs still-running is the orchestrator's call
(INPUT (dd)).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

MAX_OUTPUT_LINES = 10
FIRST_BULLET_MAX = 120

_ROUND_NAME_RE = re.compile(
    r"^review-(.+)-([A-Za-z0-9]+)-r(\d+)\.[A-Za-z0-9]+$",
    re.IGNORECASE,
)
_FALLBACK_NAME_RE = re.compile(
    r"^review-(.+)-([A-Za-z0-9]+)\.[A-Za-z0-9]+$",
    re.IGNORECASE,
)

# Longest tokens first so APPROVE_WITH_FINDINGS never collapses to APPROVE.
_VERDICT_TOKENS = (
    "APPROVE_WITH_FINDINGS",
    "APPROVE-WITH-FINDINGS",
    "REQUEST_CHANGES",
    "REQUEST-CHANGES",
    "REQUEST CHANGES",
    "APPROVE",
)
_VERDICT_TOKEN_RE = re.compile(
    r"^\s*(?:\*\*)?("
    + "|".join(re.escape(t) for t in _VERDICT_TOKENS)
    + r")(?:\*\*)?\s*$",
    re.IGNORECASE,
)
_VERDICT_LABEL_RE = re.compile(
    r"^\s*(?:\*\*)?VERDICT\s*:\s*(?:\*\*)?\s*(.+?)\s*(?:\*\*)?\s*$",
    re.IGNORECASE,
)
# Template leftover from a brief: `VERDICT: <APPROVE | APPROVE_WITH_FINDINGS | …>`
_TEMPLATE_VERDICT_RE = re.compile(r"[<|]")

# Section headings are decorated inconsistently in the wild: an ATX
# heading (`## Findings`), a bold line with no heading marker at all
# (`**Findings**`), or a bare label (`FINDINGS:`), in any case. Matching
# the raw line against one fixed shape made an unlisted decoration read
# as "no findings section", i.e. a silent zero. Strip the decoration
# first, then match the bare text.
_HEADING_MARK_RE = re.compile(r"^#{1,6}\s*")
# `(?=\S)` keeps a list marker off this path: `* Notes` is a bullet, not
# emphasized text, because real emphasis never opens onto whitespace.
_EMPHASIS_OPEN_RE = re.compile(r"^(?:\*\*|__|\*|_)(?=\S)")
_EMPHASIS_CLOSE_RE = re.compile(r"(?<=\S)(?:\*\*|__|\*|_)$")


def _undecorate_heading(line: str) -> str:
    """Strip markdown heading / emphasis decoration from `line`."""
    text = _HEADING_MARK_RE.sub("", line.strip()).strip()
    text = _EMPHASIS_OPEN_RE.sub("", text)
    text = _EMPHASIS_CLOSE_RE.sub("", text)
    return text.strip()


# Both matched against the UNDECORATED text, never the raw line. A
# trailing count (`Findings (6)`) belongs to the heading.
_FINDINGS_HEADING_RE = re.compile(
    r"^FINDINGS\s*(?:\(\s*\d+\s*\))?\s*:?$",
    re.IGNORECASE,
)
_NEXT_SECTION_RE = re.compile(
    r"^(ANALYSIS|VERDICT|SUMMARY|NOTES|ISSUES|RECOMMENDATION)\s*:?$",
    re.IGNORECASE,
)
_EVIDENCE_HEADING_RE = re.compile(r"^Evidence\s*:?\s*$", re.IGNORECASE)
_EVIDENCE_INLINE_RE = re.compile(r"^Evidence\s*:\s*(\S.*)$", re.IGNORECASE)
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(\S.*?)\s*$")
# Explicit labels avoid promoting ordinary evidence lists under a finding
# whose prose happens to end in a colon.
_CATEGORY_RE = re.compile(
    r"^(Correctness|Security|Performance|Maintainability|Testing):$", re.IGNORECASE
)
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
# List items can open evidence fences at any depth, including multiple
# list markers on one line. Closing fences still need to stand alone.
_FENCE_OPEN_RE = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)])\s+)*(`{3,}|~{3,})(.*)$")


class UnclosedCodeFence(ValueError):
    """A fence still open at EOF prevents a trustworthy findings count."""


def _without_fenced_code(text: str) -> list[str]:
    """Mask code examples before heading lookup; raise on an unclosed fence."""
    lines: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        match = (_FENCE_RE if fence is not None else _FENCE_OPEN_RE).match(line)
        if fence is not None:
            if (match and match.group(1)[0] == fence[0]
                    and len(match.group(1)) >= len(fence)
                    and not match.group(2).strip()):
                fence = None
            lines.append("")
        elif match and not (match.group(1)[0] == "`" and "`" in match.group(2)):
            fence = match.group(1)
            lines.append("")
        else:
            lines.append(line)
    if fence is not None:
        raise UnclosedCodeFence("unclosed code fence")
    return lines


_NONE_BULLET_RE = re.compile(r"^`?none`?\.?$", re.IGNORECASE)
_TEMPLATE_BULLET_RE = re.compile(r"^\s*<.*>\s*$")
_SUPPORT_PLACEHOLDERS = frozenset({"none", "n/a", "na", "tbd", "-"})


def parse_filename(path: Path) -> tuple[str, str, int]:
    """Return (row, reviewer, round) from a CF3-shaped verdict filename."""
    name = path.name
    match = _ROUND_NAME_RE.match(name)
    if match:
        return match.group(1), match.group(2), int(match.group(3))
    match = _FALLBACK_NAME_RE.match(name)
    if match:
        return match.group(1), match.group(2), 1
    return path.stem, "unknown", 1


def _normalize_verdict(raw: str) -> str | None:
    text = raw.strip().strip("*").strip()
    if not text or _TEMPLATE_VERDICT_RE.search(text):
        return None
    token = _VERDICT_TOKEN_RE.match(text)
    if not token:
        return None
    return token.group(1).upper().replace(" ", "_").replace("-", "_")


def _find_verdict_token(text: str) -> str | None:
    """Return the last real VERDICT token in plain-text `text`, or None."""
    found: str | None = None
    for line in text.splitlines():
        labelled = _VERDICT_LABEL_RE.match(line)
        if labelled:
            verdict = _normalize_verdict(labelled.group(1))
            if verdict:
                found = verdict
            continue
        verdict = _normalize_verdict(line)
        if verdict:
            found = verdict
    return found


def _is_support_placeholder(text: str) -> bool:
    """Return whether `text` is an empty-value marker, not review support."""
    value = text.strip()
    bullet = _BULLET_RE.match(value)
    if bullet:
        value = bullet.group(1).strip()
    norm = value.strip("`.").strip()
    return (
        not value
        or norm.casefold() in _SUPPORT_PLACEHOLDERS
        or bool(_TEMPLATE_BULLET_RE.fullmatch(value))
    )


def _is_none_marker(line: str) -> bool:
    """Return whether `line` only says the findings list is empty.

    A `none` (optionally bulleted, backticked, or ending in a period) or an
    unfilled `<...>` template line states an absence; it is not work shown.
    """
    value = line.strip()
    bullet = _BULLET_RE.match(value)
    if bullet:
        value = bullet.group(1).strip()
    return bool(_NONE_BULLET_RE.match(value) or _TEMPLATE_BULLET_RE.match(value))


def _review_support(text: str) -> tuple[bool, bool]:
    """Return whether plain text has a populated findings section and evidence.

    Findings requires non-blank content below its heading before the next
    heading, other than a bare `none` marker (which asserts absence and so
    needs an evidence line to count). Evidence is non-placeholder text on an `Evidence: ...` line or
    below an `Evidence` heading. Fenced examples do not count toward either
    signal.
    """
    has_findings = False
    under_findings_heading = False
    under_evidence_heading = False
    for line in _without_fenced_code(text):
        undecorated = _undecorate_heading(line)
        is_markdown_heading = bool(_HEADING_MARK_RE.match(line.strip()))
        if _FINDINGS_HEADING_RE.match(undecorated):
            under_findings_heading = True
            under_evidence_heading = False
            continue

        inline = _EVIDENCE_INLINE_RE.match(undecorated)
        if inline and not _is_support_placeholder(inline.group(1)):
            return has_findings, True
        if inline:
            # A placeholder evidence line ends the findings block; it is
            # neither a finding nor evidence.
            under_findings_heading = False
            under_evidence_heading = False
            continue
        if _EVIDENCE_HEADING_RE.match(undecorated):
            under_findings_heading = False
            under_evidence_heading = True
            continue
        if (
            is_markdown_heading
            or _NEXT_SECTION_RE.match(undecorated)
            or _VERDICT_LABEL_RE.match(line)
        ):
            under_findings_heading = False
            under_evidence_heading = False
            continue
        if under_findings_heading and undecorated and not _is_none_marker(line):
            has_findings = True
        if under_evidence_heading and not _is_support_placeholder(undecorated):
            return has_findings, True
    return has_findings, False


def _indent_width(line: str) -> int:
    """Column of `line`'s first non-space character, tabs expanded to 4."""
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip())


def parse_findings(text: str) -> tuple[int, str]:
    """Count FINDINGS bullets and return (count, first bullet <= 120 chars).

    Only top-level bullets are findings. A bullet indented deeper than the
    first counted bullet of the block is a sub-point OF that finding — its
    evidence, its remedy — and counting those inflates the total above what
    the report actually says. An inflated count is the same defect as a
    silent zero pointed the other way. Explicit category labels introduce
    a new finding level; they are not themselves findings.
    """
    lines = _without_fenced_code(text)
    heading_indices = [
        index for index, line in enumerate(lines)
        if _FINDINGS_HEADING_RE.match(_undecorate_heading(line))
    ]
    if not heading_indices:
        return 0, "none"

    for heading_at in reversed(heading_indices):
        bullets: list[str] = []
        base_indent: int | None = None
        in_bullet = False
        category_indent: int | None = None
        for line in lines[heading_at + 1 :]:
            line_s = line.strip()
            if not line_s:
                continue
            if (
                line_s.startswith("#")
                or _NEXT_SECTION_RE.match(_undecorate_heading(line))
                or _VERDICT_LABEL_RE.match(line)
            ):
                break
            match = _BULLET_RE.match(line)
            if match:
                indent = _indent_width(line)
                body = " ".join(match.group(1).split())
                if (_CATEGORY_RE.match(_undecorate_heading(body))
                        and (base_indent is None or indent <= base_indent)):
                    category_indent = indent
                    base_indent = None
                    in_bullet = False
                    continue
                if category_indent is not None and indent <= category_indent:
                    category_indent = None
                    base_indent = None
                if base_indent is not None and indent > base_indent:
                    in_bullet = True
                    continue
                if not (_NONE_BULLET_RE.match(body) or _TEMPLATE_BULLET_RE.match(body)):
                    bullets.append(body)
                    if base_indent is None:
                        base_indent = indent
                in_bullet = True
            else:
                if in_bullet and (line.startswith("  ") or line.startswith("\t")):
                    continue
                break
        if bullets:
            first = bullets[0][:FIRST_BULLET_MAX]
            return len(bullets), first
    return 0, "none"


# JSON review findings use "issue"; "claim" is the generic name the
# schema is described by elsewhere. Try both, plus common synonyms, before
# falling back to the static "no recognized text field" placeholder below.
_JSON_FINDING_TEXT_KEYS = ("claim", "issue", "message", "description", "summary", "remedy")

# Sentinel: `text` did not parse as JSON at all (as opposed to parsing to
# `None`, which is itself a valid — if useless — JSON value).
_NOT_JSON = object()


def _parse_json_value(text: str) -> object:
    """Return the parsed JSON value for `text`, or `_NOT_JSON`.

    Any text that parses as JSON at all is terminal: it never falls
    through to the plain-text scanner on its own raw text, which could
    match a "VERDICT: ..."-shaped substring inside an unrelated field
    (or array element) like "summary" (F1, and its r2/r3 residuals). A
    top-level JSON object commits to the JSON review adapter; any other
    successfully-parsed JSON (array, string, number, bool, null) is not
    a JSON review object and goes straight to UNPARSED — it is not plain text.
    """
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return _NOT_JSON


def _json_finding_bullet(finding: object) -> str:
    if not isinstance(finding, dict):
        return " ".join(str(finding).split())
    body = ""
    for key in _JSON_FINDING_TEXT_KEYS:
        value = finding.get(key)
        if value is None:
            continue
        collapsed = " ".join(str(value).split())
        if collapsed:
            body = collapsed
            break
    if not body:
        return "(finding has no recognized text field)"
    severity = finding.get("severity")
    if severity:
        collapsed_severity = " ".join(str(severity).split())
        if collapsed_severity:
            return f"[{collapsed_severity}] {body}"
    return body


def _json_findings(data: dict) -> tuple[int, str]:
    """Count JSON review findings and return (count, first bullet <= 120 chars)."""
    findings = data.get("findings")
    if not isinstance(findings, list) or not findings:
        return 0, "none"
    first = _json_finding_bullet(findings[0])[:FIRST_BULLET_MAX]
    return len(findings), first


# Verdicts that assert findings exist. One of these paired with a parsed
# count of zero is self-contradictory on its face: either the report has a
# findings section in a shape this parser cannot see, or the reviewer
# mislabelled a clean review. Either way the number is not trustworthy, so
# no number is printed — the alternative is a summary line that reads
# exactly like a clean review.
_FINDINGS_ASSERTING_VERDICTS = frozenset(
    {"APPROVE_WITH_FINDINGS", "REQUEST_CHANGES"}
)
UNCOUNTED_MARKER = "FINDINGS-UNCOUNTED"
NOT_COUNTED_MARKER = "NOT-COUNTED"


def _verdict_line(
    row: str, reviewer: str, round_n: int, verdict: str, count: int, first: str
) -> tuple[str, bool]:
    """Return (summary line, whether verdict and count contradict)."""
    head = f"{row} · {reviewer} · r{round_n} · {verdict} · "
    if count == 0 and verdict in _FINDINGS_ASSERTING_VERDICTS:
        return (
            head + f"{UNCOUNTED_MARKER} · verdict asserts findings, none "
            "parsed — read the file, this is not a clean review",
            True,
        )
    return head + f"{count} findings · {first}", False


def summarize_file(path: Path, text: str) -> tuple[str, bool, bool, bool]:
    """Return summary line plus recognized, untrustworthy, and blind flags.

    `blind` is True only for a recognized plain-text APPROVE with neither a
    findings heading nor an evidence line.
    """
    row, reviewer, round_n = parse_filename(path)

    parsed = _parse_json_value(text)
    if parsed is not _NOT_JSON:
        # Once the input parses as JSON at all — object, array, or scalar
        # — it is terminal: never fall through to the plain-text scanner
        # on the raw JSON text (F1 and its r2/r3 residuals).
        if isinstance(parsed, dict):
            json_data = parsed
            verdict = _normalize_verdict(str(json_data.get("verdict", "")))
            if verdict is not None:
                count, first = _json_findings(json_data)
                line, contradicts = _verdict_line(
                    row, reviewer, round_n, verdict, count, first
                )
                return line, True, contradicts, False
            return (
                f"{row} · {reviewer} · r{round_n} · UNPARSED · "
                "unrecognized verdict shape (JSON object with no "
                "recognizable \"verdict\" value)",
                False,
                False,
                False,
            )
        return (
            f"{row} · {reviewer} · r{round_n} · UNPARSED · "
            "unrecognized verdict shape (JSON, but not a top-level object "
            "— a JSON review object is required)",
            False,
            False,
            False,
        )

    verdict = _find_verdict_token(text)
    if verdict is not None:
        try:
            count, first = parse_findings(text)
        except UnclosedCodeFence:
            return (
                f"{row} · {reviewer} · r{round_n} · {verdict} · "
                f"{UNCOUNTED_MARKER} · unclosed code fence — read the file, "
                "the count is not trustworthy",
                True,
                True,
                False,
            )
        line, contradicts = _verdict_line(
            row, reviewer, round_n, verdict, count, first
        )
        if verdict == "APPROVE":
            has_findings, has_evidence = _review_support(text)
            if not has_findings and not has_evidence:
                return (
                    f"{NOT_COUNTED_MARKER}: {path} · blind APPROVE has no "
                    "populated Findings section and no evidence line; evidence "
                    "must be non-placeholder `Evidence: ...` or content below "
                    "an Evidence heading",
                    True,
                    False,
                    True,
                )
        return line, True, contradicts, False

    return (
        f"{row} · {reviewer} · r{round_n} · UNPARSED · "
        "unrecognized verdict shape (neither JSON review object nor VERDICT: text)",
        False,
        False,
        False,
    )


def _fail(message: str) -> None:
    sys.stderr.write(message if message.endswith("\n") else message + "\n")
    raise SystemExit(2)


def read_verdict_file(path: Path) -> str:
    """Read one verdict file, or exit 2 on 0-byte / IO error."""
    try:
        if not path.exists():
            _fail(f"review_summary: {path}: No such file or directory")
        if not path.is_file():
            _fail(f"review_summary: {path} is not a file")
        size = path.stat().st_size
    except OSError as exc:
        _fail(f"review_summary: {path}: {exc}")
    if size == 0:
        _fail(
            f"review_summary: {path} is 0 bytes "
            "(LOST review vs still running is the orchestrator's call)"
        )
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as extra:
        _fail(f"review_summary: {path}: {extra}")
    raise AssertionError("unreachable")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="review_summary.py",
        description=(
            "Print a compact one-line summary of each review verdict file "
            "(<= 10 lines total). Exit 2 on a 0-byte file or file error; "
            "exit 3 if any file's verdict shape is unrecognized (UNPARSED); "
            "exit 4 if any file's verdict asserts findings but none were "
            "parsed, or a code fence is unclosed (FINDINGS-UNCOUNTED); exit "
            "5 for a plain-text APPROVE with neither a populated Findings "
            "section nor an evidence line (NOT-COUNTED)."
        ),
    )
    parser.add_argument(
        "verdict_files",
        nargs="+",
        metavar="verdict-file",
        help="Path to a review-<row>-<reviewer>-r<n>.txt verdict file.",
    )
    args = parser.parse_args(argv)

    lines: list[str] = []
    any_unparsed = False
    any_uncounted = False
    any_not_counted = False
    for raw in args.verdict_files:
        path = Path(raw)
        text = read_verdict_file(path)
        line, recognized, contradicts, blind = summarize_file(path, text)
        if not recognized:
            any_unparsed = True
            sys.stderr.write(
                f"review_summary: WARNING: {path}: unrecognized verdict "
                "shape\n"
            )
        elif contradicts:
            any_uncounted = True
            sys.stderr.write(
                f"review_summary: WARNING: {path}: {UNCOUNTED_MARKER} — "
                "the count is not trustworthy\n"
            )
        elif blind:
            any_not_counted = True
            sys.stderr.write(
                f"review_summary: WARNING: {path}: {NOT_COUNTED_MARKER} — "
                "blind APPROVE has neither populated Findings nor evidence\n"
            )
        lines.append(line)

    for line in lines[:MAX_OUTPUT_LINES]:
        sys.stdout.write(line + "\n")
    if any_unparsed:
        return 3
    if any_uncounted:
        return 4
    if any_not_counted:
        return 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
