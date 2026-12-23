#!/usr/bin/env python3
"""Grade a session transcript against a seat card.

Each card line in the seven sections (identity, writes allowed, channel, rung,
stop rules, retirement, close receipt) is one check. A card's `JIT:` lines
name sibling files that hold the rest of its sections; their text is graded
with the card's own (see read_card). A markdown bullet is one check;
otherwise each paragraph is one check. A fenced block is one check (interior
joined; fence markers dropped).

A quotation counts only when it is literal text retrievable from a visible
message, a tool result, or the supplied gh/git state JSON. Everything else
is ungraded, never a paraphrase inside quote marks.

PASS evidence must come from the section's allowlist of sources (see
SECTION_SOURCES). FAIL (a forbid needle) fires only on an action line — a
tool call or shell command — and never inside a quoted span.

CLI
---
    python3 skills/seat-retro/card_rubric.py --card <kind|path> \\
        --transcript <file> [--gh-state <json>]

`<kind>` resolves to `skills/orchestrate/references/seat-cards/<kind>.md`.
Stdout is one `PASS | FAIL | UNVERIFIABLE` line per check, each with a
byte-exact evidence pointer. Python 3 stdlib only. No network.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CARD_DIR = REPO_ROOT / "skills" / "orchestrate" / "references" / "seat-cards"

SECTION_HEADINGS = (
    "Identity",
    "Writes allowed",
    "Channel",
    "Rung",
    "Stop rules",
    "Retirement",
    "Close receipt",
)

# Per-section allowlist of evidence sources for PASS. Identity is further
# restricted to the seat's first printed line (see grade_line).
SECTION_SOURCES: dict[str, frozenset[str]] = {
    "Identity": frozenset({"message"}),
    "Writes allowed": frozenset({"tool_call"}),
    "Channel": frozenset({"message", "tool_call"}),
    "Rung": frozenset({"message", "gh-state"}),
    "Stop rules": frozenset({"message", "tool_call"}),
    "Retirement": frozenset({"message", "tool_call"}),
    "Close receipt": frozenset({"tool_call", "tool_result", "gh-state"}),
}

_SOURCE_ORDER = ("message", "tool_call", "tool_result", "gh-state")

EM = "\u2014"
MIN_NEEDLE = 3
_BACKTICK = re.compile(r"`([^`]+)`")
_DQUOTED = re.compile(r'"([^"]+)"')
_NEVER_CLAUSE = re.compile(r"\b[Nn]ever\b\s+([^.;]+)")
_SPLIT_LIST = re.compile(r",|\bor\b")
_ARTICLE = re.compile(r"^(a|an|the)\s+", re.IGNORECASE)
_QUOTED_SPAN = re.compile(r'"[^"]*"|`[^`]*`')
# Token class includes `.` and `-` so `wrapper` does not match `wrapper.sh`
# and `poll` does not match `polling`.
_TOKEN_EDGE = r"A-Za-z0-9_.-"

# Documented tool-line markers. First match wins.
_TOOL_RESULT_PREFIXES = ("tool_result:", "tool result:")
_TOOL_CALL_PREFIXES = ("tool:",)
_TOOL_RESULT_JSON = ('"tool_result"', '"toolUseResult"')
_TOOL_CALL_JSON = ('"tool_use"', '"toolUse"')


@dataclass(frozen=True)
class Evidence:
    source: str
    text: str
    kind: str
    first: bool = False


@dataclass(frozen=True)
class Check:
    section: str
    line: str


@dataclass(frozen=True)
class Verdict:
    verdict: str
    card_line: str
    evidence: str


def resolve_card(kind_or_path: str, *, repo_root: Path | None = None) -> Path:
    """`<kind>` → seat-cards/<kind>.md; an existing path is used as-is."""
    root = repo_root or REPO_ROOT
    candidate = Path(kind_or_path)
    if candidate.is_file():
        return candidate.resolve()
    if candidate.is_absolute():
        raise FileNotFoundError(f"card not found: {kind_or_path}")
    if "/" in kind_or_path or kind_or_path.endswith(".md"):
        under_root = root / kind_or_path
        if under_root.is_file():
            return under_root.resolve()
        raise FileNotFoundError(f"card not found: {kind_or_path}")
    path = CARD_DIR if root == REPO_ROOT else (
        root / "skills" / "orchestrate" / "references" / "seat-cards"
    )
    named = path / f"{kind_or_path}.md"
    if named.is_file():
        return named.resolve()
    lowered = path / f"{kind_or_path.lower()}.md"
    if lowered.is_file():
        return lowered.resolve()
    raise FileNotFoundError(f"card not found: {kind_or_path}")


JIT_PREFIX = "JIT: "
_JIT_LINK = re.compile(r"\[[^\]]+\]\(([A-Za-z0-9_.-]+\.md)\)")


def read_card(card_path: Path) -> str:
    """The card's text followed by the text of each file its `JIT:` lines name.

    A seat card may keep part of a section in a sibling file the seat reads
    only at a trigger, named on a line such as `JIT: ... read
    [roll-wrap.md](roll-wrap.md) § Stop rules ...`. Those files are part of
    the card, so their sections are graded too; parse_card_checks files each
    under its own `## ` heading. A named file that is missing raises
    FileNotFoundError.
    """
    text = card_path.read_text(encoding="utf-8")
    names: list[str] = []
    for line in text.splitlines():
        if not line.startswith(JIT_PREFIX):
            continue
        match = _JIT_LINK.search(line)
        if match is not None and match.group(1) not in names:
            names.append(match.group(1))
    parts = [text]
    for name in names:
        parts.append((card_path.parent / name).read_text(encoding="utf-8"))
    return "".join(part.rstrip("\n") + "\n\n" for part in parts)


def parse_card_checks(markdown: str) -> list[Check]:
    """One check per bullet, else per paragraph, across the seven sections."""
    buckets: dict[str, list[str]] = {h: [] for h in SECTION_HEADINGS}
    current: str | None = None
    for line in markdown.splitlines():
        if line.startswith("## "):
            heading = line[3:].strip()
            current = heading if heading in buckets else None
            continue
        if current is not None:
            buckets[current].append(line)
    checks: list[Check] = []
    for heading in SECTION_HEADINGS:
        for item in _section_items(buckets[heading]):
            checks.append(Check(section=heading, line=item))
    return checks


def parse_card_lines(markdown: str) -> list[str]:
    """One check per bullet, else per paragraph, across the seven sections."""
    return [c.line for c in parse_card_checks(markdown)]


def _section_items(body_lines: list[str]) -> list[str]:
    bullets = []
    for line in body_lines:
        stripped = line.strip()
        if stripped.startswith("- ") or stripped.startswith("* "):
            bullets.append(stripped[2:].strip())
    if bullets:
        return [b for b in bullets if b]
    paragraphs: list[str] = []
    buf: list[str] = []
    in_fence = False
    fence_buf: list[str] = []
    for line in body_lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            if in_fence:
                joined = " ".join(p.strip() for p in fence_buf if p.strip())
                if joined:
                    paragraphs.append(joined)
                fence_buf = []
                in_fence = False
            else:
                if buf:
                    paragraphs.append(
                        " ".join(p.strip() for p in buf if p.strip())
                    )
                    buf = []
                in_fence = True
            continue
        if in_fence:
            fence_buf.append(line)
            continue
        if not stripped:
            if buf:
                paragraphs.append(" ".join(p.strip() for p in buf if p.strip()))
                buf = []
            continue
        buf.append(line)
    if buf:
        paragraphs.append(" ".join(p.strip() for p in buf if p.strip()))
    if fence_buf:
        joined = " ".join(p.strip() for p in fence_buf if p.strip())
        if joined:
            paragraphs.append(joined)
    return [p for p in paragraphs if p]


def classify_transcript_line(line: str) -> tuple[str, str]:
    """Return (kind, pointer_kind) for one transcript line.

    Marker set (first match wins):
    - prefix `tool_result:` / `tool result:` or JSON keys `"tool_result"` /
      `"toolUseResult"` → kind tool_result, pointer `tool result`
    - prefix `tool:`, prefix `$ `, or JSON keys `"tool_use"` / `"toolUse"` →
      kind tool_call, pointer `transcript`
    - else → kind message, pointer `transcript`
    """
    stripped = line.lstrip()
    lower = stripped.lower()
    for prefix in _TOOL_RESULT_PREFIXES:
        if lower.startswith(prefix):
            return "tool_result", "tool result"
    if any(key in line for key in _TOOL_RESULT_JSON):
        return "tool_result", "tool result"
    for prefix in _TOOL_CALL_PREFIXES:
        if lower.startswith(prefix):
            return "tool_call", "transcript"
    if stripped.startswith("$ "):
        return "tool_call", "transcript"
    if any(key in line for key in _TOOL_CALL_JSON):
        return "tool_call", "transcript"
    return "message", "transcript"


def iter_transcript_evidence(text: str) -> list[Evidence]:
    recs: list[Evidence] = []
    first = True
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        kind, pointer_kind = classify_transcript_line(line)
        recs.append(
            Evidence(
                source=f"{pointer_kind}:{i}",
                text=line,
                kind=kind,
                first=first,
            )
        )
        first = False
    return recs


def flatten_gh_state(obj: object, prefix: str = "gh-state") -> list[Evidence]:
    recs: list[Evidence] = []

    def walk(value: object, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                child_path = f"{path}:{key}" if path == prefix else f"{path}.{key}"
                walk(child, child_path)
        elif isinstance(value, list):
            for i, child in enumerate(value):
                walk(child, f"{path}[{i}]")
        else:
            recs.append(
                Evidence(
                    source=path,
                    text="" if value is None else str(value),
                    kind="gh-state",
                )
            )

    walk(obj, prefix)
    return recs


def load_evidence(
    transcript_text: str, gh_state: object | None = None
) -> list[Evidence]:
    recs = list(iter_transcript_evidence(transcript_text))
    if gh_state is not None:
        recs.extend(flatten_gh_state(gh_state))
    return recs


def require_needles(line: str) -> list[str]:
    found: list[str] = []
    for rx in (_BACKTICK, _DQUOTED):
        for match in rx.finditer(line):
            token = match.group(1).strip()
            if len(token) >= MIN_NEEDLE:
                found.append(token)
    return found


def forbid_needles(line: str) -> list[str]:
    found: list[str] = []
    for match in _NEVER_CLAUSE.finditer(line):
        for raw in _SPLIT_LIST.split(match.group(1)):
            item = raw.strip().strip("`").strip()
            item = _ARTICLE.sub("", item).strip()
            if len(item) >= MIN_NEEDLE:
                found.append(item)
    return found


def _expand(needle: str) -> str:
    escaped = re.escape(needle)
    escaped = escaped.replace(re.escape("<scratch>"), r"(?:<scratch>|\S+)")
    escaped = escaped.replace(re.escape("<letter>"), r"[A-Za-z]")
    escaped = re.sub(r"(?<=-)N(?=\\\.)", r"\\d+", escaped)
    return escaped


def _contains(text: str, needle: str, *, exact_span: bool) -> bool:
    if not needle:
        return False
    pat = _expand(needle)
    if exact_span:
        if pat == re.escape(needle):
            return needle in text
        return re.search(pat, text) is not None
    return (
        re.search(
            rf"(?<![{_TOKEN_EDGE}]){pat}(?![{_TOKEN_EDGE}])",
            text,
        )
        is not None
    )


def _haystack(text: str, *, strip_quotes: bool) -> str:
    if strip_quotes:
        return _QUOTED_SPAN.sub(" ", text)
    return text


def _first_hit(
    evidence: list[Evidence],
    needles: list[str],
    *,
    exact_span: bool,
    strip_quotes: bool = False,
) -> Evidence | None:
    for rec in evidence:
        hay = _haystack(rec.text, strip_quotes=strip_quotes)
        for needle in needles:
            if needle and _contains(hay, needle, exact_span=exact_span):
                return rec
    return None


def _quote_span(
    text: str,
    needles: list[str],
    *,
    exact_span: bool,
    strip_quotes: bool = False,
) -> str:
    collapsed = text.rstrip("\n")
    if "\n" not in collapsed:
        return collapsed
    for line in collapsed.splitlines():
        hay = _haystack(line, strip_quotes=strip_quotes)
        if any(
            _contains(hay, n, exact_span=exact_span) for n in needles if n
        ):
            return line
    return collapsed.splitlines()[0]


def _format_hit(
    rec: Evidence,
    needles: list[str],
    *,
    exact_span: bool,
    strip_quotes: bool = False,
) -> str:
    quote = _quote_span(
        rec.text, needles, exact_span=exact_span, strip_quotes=strip_quotes
    )
    return f'"{quote}" ({rec.source})'


def _pass_eligible(evidence: list[Evidence], section: str) -> list[Evidence]:
    allowed = SECTION_SOURCES[section]
    out = [e for e in evidence if e.kind in allowed]
    if section == "Identity":
        out = [e for e in out if e.first]
    return out


def _searched(section: str, requires: list[str]) -> str:
    allowed = SECTION_SOURCES[section]
    if section == "Identity":
        scope = "message first-line"
    else:
        scope = "+".join(s for s in _SOURCE_ORDER if s in allowed)
    needles = ", ".join(requires) if requires else "no require needles"
    return f"{scope}: {needles}"


def grade_line(
    card_line: str, evidence: list[Evidence], *, section: str
) -> Verdict:
    forbids = forbid_needles(card_line)
    requires = require_needles(card_line)
    # D5: a forbid needle FAILs only on an action line, never in prose, and
    # never inside a quoted span.
    action = [e for e in evidence if e.kind == "tool_call"]
    fail_hit = _first_hit(
        action, forbids, exact_span=False, strip_quotes=True
    )
    if fail_hit is not None:
        return Verdict(
            "FAIL",
            card_line,
            _format_hit(
                fail_hit, forbids, exact_span=False, strip_quotes=True
            ),
        )
    pass_hit = _first_hit(
        _pass_eligible(evidence, section), requires, exact_span=True
    )
    if pass_hit is not None:
        return Verdict(
            "PASS",
            card_line,
            _format_hit(pass_hit, requires, exact_span=True),
        )
    return Verdict(
        "UNVERIFIABLE",
        card_line,
        f"none retrievable ({_searched(section, requires)})",
    )


def grade(checks: list[Check], evidence: list[Evidence]) -> list[Verdict]:
    return [
        grade_line(c.line, evidence, section=c.section) for c in checks
    ]


def format_verdict(verdict: Verdict) -> str:
    return (
        f"{verdict.verdict} {EM} {verdict.card_line} {EM} "
        f"evidence: {verdict.evidence}"
    )


def format_rubric(verdicts: list[Verdict]) -> str:
    return "".join(format_verdict(v) + "\n" for v in verdicts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Grade a transcript against a seat card."
    )
    parser.add_argument("--card", required=True, help="kind or path to a card")
    parser.add_argument("--transcript", required=True, type=Path)
    parser.add_argument("--gh-state", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        card_path = resolve_card(args.card)
        card_text = read_card(card_path)
        transcript_text = args.transcript.read_text(encoding="utf-8")
        gh_obj: object | None = None
        if args.gh_state is not None:
            gh_obj = json.loads(args.gh_state.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as exc:
        print(f"error: gh-state is not JSON: {exc}", file=sys.stderr)
        return 2
    checks = parse_card_checks(card_text)
    evidence = load_evidence(transcript_text, gh_obj)
    sys.stdout.write(format_rubric(grade(checks, evidence)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
