#!/usr/bin/env python3
"""Produce and validate revision-bound pre-seat contract-lint artifacts.

The current ledger item.spec is the only filed contract source. ``--item ID``
does deterministic design/provenance lint (legacy contract-free specs print n/a);
``--at-chart`` additionally requires the sole row-bound contract. Body-file mode
checks that same shape before filing. None of these deterministic passes certify.
``--item ID --classify --scratch DIR`` runs the fresh closed-input classifier
and existing confirm policy, producing exclusive item/spec/semantics-bound proofs.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, NamedTuple, Sequence


SCHEMA_VERSION = 1
INTENTS = {"CONFIRMED", "MECHANICAL", "BOUNDED_EXPERIMENT", "UNRESOLVED"}
TAGS = {"GROWTH", "BAU", "RECORDS"}
CLASSIFIER_OUTPUT_MAX_BYTES = 16 * 1024

# DESIGN: this constant is the lint's closed vocabulary. A persistence or
# user-visible verb it does not name is not detected; the fix for a missed
# word is to extend this constant (and add a regression case).
# Stems matched case-insensitively at a word start (any inflection follows).
PERSISTENCE_OR_USER_VISIBLE_STEMS: tuple[str, ...] = (
    "writ",
    "stor",
    "persist",
    "record",
    "ledger",
    "file",
    "sav",
    "notif",
    "print",
    "show",
    "display",
    "post",
    "send",
    "sent",
    "email",
    "mail",
    "message",
    "creat",
    "publish",
    "render",
    "alert",
    "upload",
    "append",
)
# Matched as whole words only, so "db" inside another word does not match.
PERSISTENCE_OR_USER_VISIBLE_WHOLE_WORDS: tuple[str, ...] = ("db", "database")
PERSISTENCE_OR_USER_VISIBLE_RE = re.compile(
    r"\b(?:(?:"
    + "|".join(re.escape(k) for k in PERSISTENCE_OR_USER_VISIBLE_STEMS)
    + r")\w*|(?:"
    + "|".join(re.escape(k) for k in PERSISTENCE_OR_USER_VISIBLE_WHOLE_WORDS)
    + r"))\b",
    re.IGNORECASE,
)

# Tokens that must never reach the classifier prompt outside the redacted keys.
_REDACTED_TOKENS = INTENTS | TAGS | {"INTENT", "TAG"}
# Enum values are redacted case-insensitively whenever they appear inside a
# word token ([A-Za-z0-9_]+). The key names INTENT and TAG keep the previous
# case-sensitive whole-token rule. Over-redaction of ordinary English such as
# "growth" or "records" is accepted because it biases re-derivation toward
# disagreement, the falsifiable direction.
_REDACTED_ENUMS = INTENTS | TAGS
_REDACTED_RE = re.compile(
    r"(?i:(?<![A-Za-z0-9_])[A-Za-z0-9_]*(?:"
    + "|".join(re.escape(t) for t in sorted(_REDACTED_ENUMS, key=len, reverse=True))
    + r")[A-Za-z0-9_]*(?![A-Za-z0-9_]))"
    r"|(?<![A-Za-z0-9_])(?:INTENT|TAG)(?![A-Za-z0-9_])"
)

# standards/delegation-loop.md, "Pre-spawn-lint certification rule":
# Only these directional mismatches certify, subject to the budget predicate.
CERTIFYING_PAIRS = frozenset({
    ("CONFIRMED", "MECHANICAL"),
    ("CONFIRMED", "BOUNDED_EXPERIMENT"),
})


def has_declared_budget(contract: Mapping[str, str]) -> bool:
    # The six required keys have no BUDGET key: require "budget" followed
    # by an optional ":" or "=", then a numeric quantity (optionally currency)
    # in OUTCOME, QUESTIONS, or DECISIONS, case-insensitively.
    return any(
        re.search(r"\bbudget\s*[:=]?\s*[$£€]?\d+(?:\.\d+)?\b",
                  contract.get(key, ""), re.IGNORECASE)
        for key in ("OUTCOME", "QUESTIONS", "DECISIONS")
    )


def certifying_pair(stated: str, derived: str, contract: Mapping[str, str]) -> bool:
    return (stated, derived) in CERTIFYING_PAIRS and (
        derived != "BOUNDED_EXPERIMENT" or has_declared_budget(contract)
    )


def certifying_pair_reason(stated: str, derived: str) -> str:
    return (
        f"certifying pair: stated {stated}, derived {derived} "
        "(delegation-loop certification rule)"
    )


# Strict output shape with one optional separator between the two pairs.
OUTPUT_RE = re.compile(
    r"\AINTENT:[ \t]*(CONFIRMED|MECHANICAL|BOUNDED_EXPERIMENT|UNRESOLVED)[ \t]*\r?\n"
    r"INTENT reasoning:[ \t]*([^\r\n]+?)[ \t]*\r?\n"
    r"(?:[ \t]*\r?\n)?"
    r"TAG:[ \t]*(GROWTH|BAU|RECORDS)[ \t]*\r?\n"
    r"TAG reasoning:[ \t]*([^\r\n]+?)[ \t]*\Z",
    re.MULTILINE,
)
FENCE_LINE_RE = re.compile(
    r"\A[ \t]*(?P<fence>`{3,}|~{3,})"
    r"(?:[ \t]*(?P<info>[A-Za-z0-9_.+-]+))?[ \t]*\Z"
)
# Capture run IDs are opaque tokens, not paths: slashes and whitespace fail closed.
CAPTURE_ENVELOPE_RE = re.compile(
    r"\A=== run [A-Za-z0-9][A-Za-z0-9_.:+-]* stdout ==="
    r"\s*=== exit 0 ===\Z"
)
# Ratification or scheduling token trigger:
# (?i)\b(sounds good|lgtm|ratif(?:y|ying|ied)|(?:wanna|want to) update)\b
RATIFICATION_RE = re.compile(
    r"(?i)\b(sounds good|lgtm|ratif(?:y|ying|ied)|(?:wanna|want to) update)\b"
)
# Straight double-quoted spans inside ORIGIN. Must-do text is double-quoted;
# an apostrophe never opens a span here.
ORIGIN_DOUBLE_QUOTE_RE = re.compile(r"\"([^\"]*)\"")
# Any token that names a markdown file, whatever its shape, so a second path
# or a path that escapes the repository is counted and refused, never skipped.
MD_PATH_TOKEN_RE = re.compile(r"[^\s`\"'()\[\]{}<>,;]+\.md(?![\w/-])")
ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
# A cited brief is read two ways (brief_stamp_refusal). Structure is read on
# the raw brief R, as a renderer reads it: where lines break, which lines are
# blank or fenced, which open HTML comments, blocks and elements, and where
# the first `## ` heading sits. Words are read as a reader sees them: on N,
# each raw line normalized on its own (_normalized_brief: NFKC, then format
# characters, category Cf, zero-width characters and the BOM among them,
# dropped and HTML entities decoded, repeated until the line is stable); on B,
# each N line with markup removed (_without_markup); and on J, the header
# block of N joined with markup removed. A refusing word scan fires on any
# reading; the signer must hold on the raw payload and on it with markup
# removed. The one stamp line must be the same text in R and N, so the
# grammar and every payload rule read one text. A false refusal costs one
# confirm pass, never a false certification.
BRIEF_INVISIBLE = frozenset("\u200b\u200c\u200d\u2060\ufeff")
# The only control characters (category Cc) a brief may hold. Any other
# control character, any unassigned code point (Cn) and any line or paragraph
# separator (Zl, Zp), on a raw line read with its line end or on an N line,
# refuses by line. Before that, an N line holding a line break (any break
# str.splitlines cuts on) refuses: normalization moved the brief's lines.
BRIEF_CONTROLS = frozenset("\t\n\r")
# A status token, anywhere in a line, with no letter or digit before it:
# upper-case `STATUS` then, after any run of non-alphanumerics, a colon;
# `status` in any case then, after such a run, a colon (so `Status:`,
# `**Status:**`, `status :` all count); or `status` in any case then, after
# such a run, a whole upper-case word of three or more letters. It is read on
# each N line and again on its B, so `**S**TATUS:`, `[ST](#)ATUS:` and
# `ST<b></b>ATUS:` count. The stamp is an allow-list: exactly one line,
# fenced or not, may hold a token, and that line must be the stamp: in the
# header block, after a blank line or at the start of the brief, outside any
# fence, HTML block or HTML element, the same raw and normalized, its raw text
# passing ratification_stamp_refusal. Every other token line refuses. A
# mid-line `status:` in prose is a token too; that false refusal costs one
# confirm pass.
STATUS_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:STATUS[^A-Za-z0-9]*:"
    r"|[Ss][Tt][Aa][Tt][Uu][Ss][^A-Za-z0-9]*:"
    r"|[Ss][Tt][Aa][Tt][Uu][Ss][^A-Za-z0-9]*[A-Z]{3,}(?![A-Za-z0-9]))"
)
# The closed list of stems that mark a ratification void, common misspellings
# included. The void scan reads every token line and the header block: the
# raw lines through the first one that starts with `## ` at column zero and is
# neither fenced, nor inside an HTML block, nor an HTML element line
# (_html_state: inside an element a renderer may still hold open, such as a
# collapsed `<details>`, or holding a tag), nor at or below the first fence
# outside code, or the whole brief when none does. No other heading shape ends
# it, so a void word below a `> ## `, an indented `## `, a setext or an HTML
# heading still refuses: that over-refusal is accepted. Each stem is
# matched as a case-insensitive substring of each of those N lines and of its
# B, and once over J, so a stem split by an entity, a format character, a
# line break, a tag, a link or inline code is found. Fenced header lines are
# text for this scan. No word boundary is tested, so `avoid` and `devoid`
# refuse too: that false refusal is accepted, and the refusal names the line
# and the stem so the brief can be reworded. Body prose below that `## ` line
# is not void-scanned, an accepted residual: a void word there refuses only when
# its line holds a status token, by the count.
VOID_STATUS_STEMS = (
    "revok", "revoc", "rescind", "rescis", "supersed", "supersess", "withdr",
    "void", "retract", "cancel", "annul", "nullif", "superced", "recind", "anull",
)
VOID_STATUS_RE = re.compile(r"(?i)(?:" + "|".join(VOID_STATUS_STEMS) + r")")
# Emphasis markers dropped from the stamp payload before its void scan.
EMPHASIS_MARKERS = str.maketrans("", "", "_*")
# Emphasis, link brackets and backticks, dropped by _without_markup.
VOID_SCAN_MARKERS = str.maketrans("", "", "_*[]`")
# A Markdown link target after its text, read narrowly and not parsed: `](`,
# a destination with no whitespace, parenthesis, angle bracket, quote or
# backslash, then `)`; or `][`, a label with no bracket or backslash, then `]`.
# GFM also reads balanced parentheses, titles, pointy destinations and escapes;
# the lint does not, and a link opener (MARKDOWN_LINK_OPENER_RE) left once these
# targets are removed refuses (_unread_link).
MARKDOWN_LINK_TARGET_RE = re.compile(r"\]\([^\s()<>\"'\\]*\)|\]\[[^\[\]\\]*\]")
MARKDOWN_LINK_OPENER_RE = re.compile(r"\]\(|\]\[")
# HTML that hides what it holds: a comment, a CDATA section, a processing
# instruction and a declaration (`<!` then a letter). Any opener on a raw line
# outside the fences a renderer surely reads as code (_code_numbers) refuses
# the brief outright. No closer is read: a browser ends
# a comment only at a literal `-->`, which an entity, a format character or a
# compatibility form can disguise from a normalized reading.
HTML_HIDDEN_OPENER_RE = re.compile(r"<!--|<!\[CDATA\[|<\?|<![A-Za-z]")
# The same spans, opener to closer, which _without_markup deletes.
HTML_HIDDEN_SPAN_RE = re.compile(
    r"<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|<![A-Za-z].*?>", re.DOTALL
)
# One HTML open or closing tag (CommonMark's raw-HTML tag grammar).
HTML_TAG_RE = re.compile(
    r"<(?P<close>/)?(?P<name>[A-Za-z][A-Za-z0-9-]*)"
    r"(?(close)\s*|(?:\s+[A-Za-z_:][A-Za-z0-9_.:-]*"
    r"(?:\s*=\s*(?:[^\s\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*\s*(?P<self>/)?)>"
)
# A tag left open at the end of its line, whose `>` may sit on a later one.
HTML_OPEN_TAG_TAIL_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?\Z")
# Elements with no closing tag.
HTML_VOID_ELEMENTS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
})
# A CommonMark HTML block start (types 1, 6 and 7, read loosely): up to three
# spaces, then an open or closing tag name followed by a space, a tab, `>`,
# `/>` or the end of the line. CommonMark opens a block there whether or not
# the tag is well formed; when HTML_TAG_RE cannot parse it, the lint cannot
# tell what the block hides, and the brief refuses.
HTML_BLOCK_START_RE = re.compile(r" {0,3}(</?([A-Za-z][A-Za-z0-9-]*))(?=[ \t>]|/>|$)")
# A block opened by one of these runs to the line holding its closer, across
# blank lines; any other block runs to the next blank line.
HTML_RAW_TEXT_ELEMENTS = frozenset({"pre", "script", "style", "textarea"})
HTML_RAW_TEXT_CLOSER_RE = re.compile(r"(?i)</(?:pre|script|style|textarea)")
# CommonMark's own end of such a block: the literal closing tag. _code_numbers
# reads it, so a block it cannot see closed keeps a fence after it uncertain.
HTML_BLOCK_END_RE = re.compile(r"(?i)</(?:pre|script|style|textarea)>")
# The start of a tag as a browser reads one: `<` or `</`, then a letter.
# Inside an HTML block, a tag start HTML_TAG_RE cannot parse refuses.
HTML_TAG_START_RE = re.compile(r"</?[A-Za-z]")
# A closing tag on a line, or below a run of non-blank lines, that holds one
# of these may not render as a tag: a backslash escape, a code span, image alt
# text or a link reference, math, a table cell or a fence's info string can
# hold it as text (_sure_closing_tag).
HTML_CLOSE_DOUBT_CHARS = frozenset("\\`[$|~")
# A line that may be a level-2 heading, read wide and not parsed: `##`, then
# a space, a tab or the end of the line, behind any run of spaces, tabs,
# blockquote `>` and list-item markers (`-`, `+`, `*`, `1.` or `1)` with the
# space or tab after it). Any indent counts, so a heading in a list item's
# continuation content counts, and so does an indented code line that reads
# like one, which only over-refuses. Read by _heading_boundary.
LEVEL_TWO_HEADING_RE = re.compile(r"(?:[ \t>]|(?:[-+*]|[0-9]{1,9}[.)])[ \t])*##(?=[ \t]|$)")
# A line that may be a setext underline, read wide and not parsed: a run of
# `-` or `=` behind any run of spaces, tabs and blockquote `>`, with only
# spaces and tabs after it. Below a text line it ends the header at the
# first line of the run. Read by _heading_boundary.
SETEXT_UNDERLINE_RE = re.compile(r"[ \t>]*(?:-+|=+)[ \t]*")
# A raw HTML level-2 heading, read wide and not parsed: `<h2` in any case,
# anywhere in the line. A line holding one ends the header like a `##` line.
# Read by _heading_boundaries.
HTML_LEVEL_TWO_HEADING_RE = re.compile(r"(?i)<h2")
# A Markdown backslash escape: a backslash before ASCII punctuation, which
# renders as the punctuation alone.
MARKDOWN_ESCAPE_RE = re.compile(r"\\([!-/:-@\[-`{-~])")
# The one ratification stamp line every ratified-brief check reads, through
# ratification_stamp_refusal: `**STATUS: <status> <YYYY-MM-DD>** — <payload>`,
# with the status and the date inside the bold, single spaces, and an em dash
# before a non-empty payload. Any other spelling, `**STATUS:** RATIFIED <date>`
# included, is not a stamp.
RATIFICATION_STAMP_RE = re.compile(
    r"\*\*STATUS: (?P<status>[A-Z]+) (?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2})\*\*"
    r" — (?P<payload>\S.*)"
)
# The closed set of stamp statuses that carry ratification authority.
RATIFICATION_STAMP_STATUSES = frozenset({"RATIFIED"})
# The payload names the person who ratified the brief.
# Compiled once below, after reading the configured person.
# GFM markup the payload may not hold, read anywhere in the raw payload and
# not parsed: a footnote reference or an image shows a reader no signer, and
# strikethrough shows the payload struck out. GFM strikes text between single
# tildes too, so any `~` refuses, escaped or in a code span included.
PAYLOAD_REFUSED_MARKUP = (
    ("[^", "a footnote reference"),
    ("![", "an image"),
    ("~", "strikethrough"),
)
# The payload is allow-listed by character class: printable ASCII and tab,
# and outside ASCII only punctuation, symbols and spaces (categories P*, S*
# and Zs). A letter or mark outside ASCII, a control, format or unassigned
# character, a line or paragraph separator, and anything else refuses.
PAYLOAD_ASCII = frozenset(map(chr, range(0x20, 0x7F))) | {"\t"}
# A template slot left in the payload: an angle-bracket or double-brace slot,
# or a TBD/TODO marker. An empty or elided quote is checked beside it.
TEMPLATE_PLACEHOLDER_RE = re.compile(r"<[^<>]*>|\{\{|\}\}|(?i:\bTBD\b|\bTODO\b)")
CURLY_QUOTE_RE = re.compile(r"\u201c([^\u201d]*)\u201d")
# A quoted span shorter than this is read as an acceptance, not as must-do
# content; the bare-quote rule below uses the same six-word ceiling.
MUST_DO_MIN_WORDS = 7

TAG_RE = re.compile(r"(?:^|\s)TAG:\s*(GROWTH|BAU|RECORDS)\s*[—-]\s*(.+?)\s*$")
ADR_ID_RE = re.compile(r"\d{4}")
FOLLOW_UP_ID_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
ADR_STATUS_RE = re.compile(r"(?i)^\*\*Status:\*\*\s*(?P<status>[^\r\n]+)")
ADR_ROADMAP_H1_RE = re.compile(r"^#\s+.+\(ADR (?P<adr>\d{4})\)\s*$")
# A fence line as CommonMark reads it: up to three spaces (a tab is not a
# space), then three or more backticks or tildes; a backtick fence's info
# string holds no backtick. A closing fence is followed only by spaces and
# tabs, so U+00A0 or any other character after it leaves the fence open.
MARKDOWN_FENCE_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}(?=[^`]*$)|~{3,})(?P<tail>.*)$")
TICKET_HEADING_RE = re.compile(
    r"^#{1,6}\s+Ticket:\s+"
    r"(?:(?:[a-z]+(?:-[a-z]+)*)\s+)?"
    r"(?P<item>[A-Z]+(?:-[A-Z]+)?[0-9]+[a-z]?(?:-[A-Z][0-9]+)?)"
    r"(?:\s+—.*|\s*)$"
)

LINT_SOURCE_PATH = Path(__file__).resolve()
HERE = LINT_SOURCE_PATH.parent
REPO_ROOT = HERE.parent.parent
CONFIG_PATH = HERE / "config.json"
AGENT_PATH = REPO_ROOT / "agents" / "contract-lint.md"
CHART_TAGS_PATH = (
    REPO_ROOT / "skills" / "chart-wave" / "references" / "03-calibration-binding.md"
)
CONTRACT_ENUMS_PATH = HERE / "references" / "contract-enums.md"
# The recorded rule on citing a ratified brief. The confirm pass reads it from
# this file at run time; this module never restates it.
RATIFIED_BRIEF_RULE_PATH = (
    REPO_ROOT / "skills" / "chart-wave" / "references" / "02-elicitation-demarcation.md"
)
RATIFIED_BRIEF_RULE_LEAD = "- **A ratified brief mints no new `ORIGIN` form either.**"

_contract_grammar = sys.modules.get("contract_grammar")
if _contract_grammar is None:
    _spec = importlib.util.spec_from_file_location(
        "contract_grammar", HERE.parent / "_lib" / "contract_grammar.py"
    )
    _contract_grammar = importlib.util.module_from_spec(_spec)
    sys.modules[_spec.name] = _contract_grammar
    _spec.loader.exec_module(_contract_grammar)

_value_spec = importlib.util.spec_from_file_location(
    "chart_contract_values", HERE.parent / "session-handoff" / "origin_write_rail.py"
)
_contract_values = importlib.util.module_from_spec(_value_spec)
sys.modules[_value_spec.name] = _contract_values
_value_spec.loader.exec_module(_contract_values)

_origin_person = sys.modules.get("origin_person")
if _origin_person is None:
    _person_spec = importlib.util.spec_from_file_location(
        "origin_person", HERE.parent / "_lib" / "origin_person.py"
    )
    _origin_person = importlib.util.module_from_spec(_person_spec)
    sys.modules[_person_spec.name] = _origin_person
    _person_spec.loader.exec_module(_origin_person)
_ORIGIN_PERSON, _ORIGIN_PERSON_REFUSAL = _origin_person.read_origin_person()
RATIFICATION_SIGNER_RE = re.compile(rf"\b{re.escape(_ORIGIN_PERSON)}\b") if _ORIGIN_PERSON else None

# The canonical ORIGIN validator (condition 1 of the readiness gate).
_readiness_spec = importlib.util.spec_from_file_location(
    "orchestrate_readiness_gate",
    HERE.parent / "session-handoff" / "readiness_gate.py",
)
_readiness_gate = importlib.util.module_from_spec(_readiness_spec)
sys.modules[_readiness_spec.name] = _readiness_gate
_readiness_spec.loader.exec_module(_readiness_gate)


class LintError(RuntimeError):
    """A fail-closed input, invocation, or artifact error."""


class _ClassifierOutputError(LintError):
    """A classifier response that could not be parsed."""

    def __init__(self, message: str, output: str) -> None:
        super().__init__(message)
        self.output = output

@dataclass(frozen=True)
class Candidate:
    row: str
    index: int
    contract_text: str
    contract: Mapping[str, str]
    stated_tag: str | None
    stated_tag_reason: str | None

    @property
    def contract_sha256(self) -> str:
        return _sha256_text(self.contract_text)


@dataclass(frozen=True)
class Derivation:
    intent: str
    intent_reasoning: str
    tag: str
    tag_reasoning: str
    raw: str


@dataclass(frozen=True)
class AdrOriginEvidence:
    state: str
    reason: str
    digest: str
    adr: str | None = None
    follow_up: str | None = None
    resolved_follow_ups: tuple[str, ...] = ()

    @property
    def certified(self) -> bool:
        return self.state == "CERTIFIED"


def _load_harness_root() -> Any:
    path = HERE.parent / "_lib" / "harness_root.py"
    spec = importlib.util.spec_from_file_location("pre_seat_lint_harness_root", path)
    if spec is None or spec.loader is None:
        raise LintError(f"cannot load harness-root resolver: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LintError(f"cannot read {path}: {exc}") from exc


def _has_unclosed_fence(text: str) -> bool:
    """True when a fence opened in text is never closed (_outside_fenced_lines' rule)."""
    fence_char: str | None = None
    fence_length = 0
    for line in text.splitlines():
        match = MARKDOWN_FENCE_RE.fullmatch(line)
        if match is None:
            continue
        marker = match.group("fence")
        if fence_char is None:
            fence_char = marker[0]
            fence_length = len(marker)
        elif (
            marker[0] == fence_char
            and len(marker) >= fence_length
            and not match.group("tail").strip(" \t")
        ):
            fence_char = None
            fence_length = 0
    return fence_char is not None


def _outside_fenced_lines(text: str) -> Iterable[str]:
    """Yield Markdown lines that are not fence markers or fenced content."""
    fence_char: str | None = None
    fence_length = 0
    for line in text.splitlines():
        match = MARKDOWN_FENCE_RE.fullmatch(line)
        if fence_char is None:
            if match:
                marker = match.group("fence")
                fence_char = marker[0]
                fence_length = len(marker)
                continue
            yield line
            continue
        if match:
            marker = match.group("fence")
            if (
                marker[0] == fence_char
                and len(marker) >= fence_length
                and not match.group("tail").strip(" \t")
            ):
                fence_char = None
                fence_length = 0


def _fenced_numbers(raw_lines: Sequence[str]) -> set[int]:
    """The line numbers of raw_lines that are fence markers or fenced content
    (_outside_fenced_lines' rule, by line number)."""
    fenced: set[int] = set()
    fence_char: str | None = None
    fence_length = 0
    for number, line in enumerate(raw_lines, 1):
        match = MARKDOWN_FENCE_RE.fullmatch(line)
        if fence_char is None:
            if match:
                marker = match.group("fence")
                fence_char = marker[0]
                fence_length = len(marker)
                fenced.add(number)
            continue
        fenced.add(number)
        if match:
            marker = match.group("fence")
            if (
                marker[0] == fence_char
                and len(marker) >= fence_length
                and not match.group("tail").strip(" \t")
            ):
                fence_char = None
                fence_length = 0
    return fenced


def _code_numbers(raw_lines: Sequence[str]) -> set[int]:
    """The fenced line numbers a renderer surely reads as code, the only lines
    brief_stamp_refusal skips when it reads HTML.

    A fence counts only while the lint can be sure a renderer fences it the
    same way: its opener starts at column zero (so no list item or other
    container can hold it) and sits outside any HTML block (HTML_BLOCK_START_RE,
    a raw-text block running to HTML_BLOCK_END_RE and any other to the next
    blank line). From the first fence opener that fails either test, no line
    counts: a renderer may pair the fences after it differently.
    """
    code: set[int] = set()
    block: str | None = None  # "raw" ends at HTML_BLOCK_END_RE, "blank" at a blank line
    fence_char: str | None = None
    fence_length = 0
    for number, line in enumerate(raw_lines, 1):
        match = MARKDOWN_FENCE_RE.fullmatch(line)
        if fence_char is not None:
            code.add(number)
            if (
                match
                and match.group("fence")[0] == fence_char
                and len(match.group("fence")) >= fence_length
                and not match.group("tail").strip(" \t")
            ):
                fence_char = None
                fence_length = 0
            continue
        in_block = block is not None
        if block == "raw" and HTML_BLOCK_END_RE.search(line):
            block = None
        elif block == "blank" and _blank_line(line):
            block = None
        if match:
            if in_block or not line.startswith(("`", "~")):
                return code
            fence_char = match.group("fence")[0]
            fence_length = len(match.group("fence"))
            code.add(number)
            continue
        start = HTML_BLOCK_START_RE.match(line)
        if start is not None and block is None:
            if start.group(2).lower() not in HTML_RAW_TEXT_ELEMENTS:
                block = "blank"
            elif not HTML_BLOCK_END_RE.search(line, start.end()):
                block = "raw"
    return code


def _heading_section(text: str, heading: str) -> str:
    match = re.search(rf"(?m)^{re.escape(heading)}\s*$", text)
    if not match:
        raise LintError(f"normative section missing: {heading}")
    level = len(heading) - len(heading.lstrip("#"))
    tail = text[match.start() :]
    next_heading = re.search(rf"(?m)^#{{1,{level}}}\s+", tail[len(match.group(0)) :])
    if next_heading:
        return tail[: len(match.group(0)) + next_heading.start()]
    return tail


def _section_body(section: str) -> str:
    """Return section text after the heading line that opened it."""
    _heading, sep, rest = section.partition("\n")
    return rest if sep else ""


def _normalize_for_drift(text: str) -> str:
    """Normalize whitespace for drift comparison while preserving structure."""
    return "\n".join(line.rstrip() for line in text.strip().splitlines()) + "\n"


def load_contract_enums(
    reference_path: Path,
    *,
    intent_drift_target: Path | None = None,
    tag_drift_target: Path | None = None,
) -> tuple[str, str]:
    """Load canonical intent/tag semantics from the in-repo reference.

    Drift targets, when provided, are compared against the reference. Any
    failure to load or compare resolves fail-closed: the spawn is refused.
    """
    intent_heading = "## v3 — the intent half (2026-07-21)"
    tag_heading = "### Row tags — `GROWTH` | `BAU` | `RECORDS`"
    try:
        reference_text = _read_text(reference_path)
    except LintError as exc:
        raise LintError(
            "refuse_builder_spawn: contract_enums_unavailable"
        ) from exc
    try:
        intent_semantics = _heading_section(reference_text, intent_heading)
        tag_semantics = _heading_section(reference_text, tag_heading)
    except LintError as exc:
        raise LintError(
            f"refuse_builder_spawn: contract_enums_unavailable ({exc})"
        ) from exc
    if not _section_body(intent_semantics).strip():
        raise LintError(
            "refuse_builder_spawn: contract_enums_unavailable "
            f"(normative section empty: {intent_heading})"
        )
    if not _section_body(tag_semantics).strip():
        raise LintError(
            "refuse_builder_spawn: contract_enums_unavailable "
            f"(normative section empty: {tag_heading})"
        )

    if intent_drift_target is not None:
        try:
            intent_live = _heading_section(
                _read_text(intent_drift_target),
                intent_heading,
            )
        except (OSError, LintError) as exc:
            raise LintError(
                "refuse_builder_spawn: contract_enums_unavailable "
                f"(intent drift check failed: {exc})"
            ) from exc
        if _normalize_for_drift(intent_live) != _normalize_for_drift(intent_semantics):
            raise LintError(
                "refuse_builder_spawn: contract_enums_unavailable "
                f"(intent semantics drift detected: {reference_path} vs {intent_drift_target})"
            )

    if tag_drift_target is not None:
        try:
            tag_live = _heading_section(
                _read_text(tag_drift_target),
                tag_heading,
            )
        except (OSError, LintError) as exc:
            raise LintError(
                "refuse_builder_spawn: contract_enums_unavailable "
                f"(tag drift check failed: {exc})"
            ) from exc
        if _normalize_for_drift(tag_live) != _normalize_for_drift(tag_semantics):
            raise LintError(
                "refuse_builder_spawn: contract_enums_unavailable "
                f"(tag semantics drift detected: {reference_path} vs {tag_drift_target})"
            )

    return intent_semantics, tag_semantics


def resolve_drift_targets(explicit: str | None) -> tuple[Path, Path]:
    """Resolve intent/tag drift targets from an explicit path or config.

    The tag target is always this repo's chart-wave tag reference. The intent
    target is an explicit path or the path resolved from config. Any branch
    that cannot produce a readable intent target raises LintError.
    """
    tag_target = CHART_TAGS_PATH
    if explicit:
        return Path(explicit).expanduser().resolve(), tag_target

    try:
        cfg_raw = json.loads(_read_text(CONFIG_PATH))
    except (OSError, LintError, json.JSONDecodeError) as exc:
        raise LintError(
            "refuse_builder_spawn: contract_enums_unavailable "
            f"(config unreadable: {exc})"
        ) from exc

    if not isinstance(cfg_raw, Mapping):
        raise LintError(
            "refuse_builder_spawn: contract_enums_unavailable "
            "(config must be a mapping)"
        )

    loop_file = cfg_raw.get("delegation_loop_standard")
    if not isinstance(loop_file, str) or not loop_file:
        raise LintError(
            "refuse_builder_spawn: contract_enums_unavailable "
            "(delegation_loop_standard must be a non-empty string)"
        )

    harness_root = cfg_raw.get("harness_root")
    if harness_root is not None and not isinstance(harness_root, Mapping):
        raise LintError(
            "refuse_builder_spawn: contract_enums_unavailable "
            "(harness_root must be a mapping)"
        )
    if isinstance(harness_root, Mapping):
        path_keys = (
            "root",
            "roadmaps",
            "standards",
            "decisions",
            "topics",
            "memory_index",
        )
        invalid_key = next(
            (
                key
                for key in path_keys
                if harness_root.get(key) is not None
                and not isinstance(harness_root.get(key), str)
            ),
            None,
        )
        if invalid_key is not None:
            raise LintError(
                "refuse_builder_spawn: contract_enums_unavailable "
                f"(harness_root.{invalid_key} must be a string or null)"
            )

    try:
        resolver = _load_harness_root()
        paths = resolver.resolve(cfg_raw)
        intent_target = resolver.resolve_relative(
            paths, "standards", loop_file
        ).resolve()
    except (OSError, LintError, KeyError, LookupError, TypeError, ValueError) as exc:
        raise LintError(
            "refuse_builder_spawn: contract_enums_unavailable "
            f"(resolver failure: {exc})"
        ) from exc

    if not intent_target.is_file():
        raise LintError(
            "refuse_builder_spawn: contract_enums_unavailable "
            f"(resolved path is not a file: {intent_target})"
        )
    return intent_target, tag_target


def spec_candidate(text: str, row_id: str) -> Candidate:
    """Classifier and chart lint share the same unique filed contract."""
    try:
        block, values = _contract_grammar.select_contract(text, row_id)
    except _contract_grammar.ContractShapeError as exc:
        raise LintError(f"contract_block_malformed {row_id}: {exc}") from exc
    tags = [match for line in text.splitlines() if (match := TAG_RE.search(line))]
    if len(tags) > 1:
        raise LintError(f"{row_id}: ambiguous TAG")
    tag = tags[0] if tags else None
    return Candidate(row_id, 0, block, values, tag.group(1) if tag else None,
                     tag.group(2) if tag else None)


def _normalize_for_leak_check(text: str) -> str:
    """Drop control/formatting/combining characters, then casefold."""
    normalized = unicodedata.normalize("NFKC", text)
    return "".join(
        ch for ch in normalized if unicodedata.category(ch)[0] not in ("C", "M")
    ).casefold()


def _raise_if_redaction_leak(text: str) -> None:
    # ASCII-only redactor: any non-ASCII letter is an unverifiable token.
    for ch in text:
        if unicodedata.category(ch).startswith("L") and ord(ch) > 127:
            raise LintError(f"refused spawn: redaction leak ({ch})")
    normalized = _normalize_for_leak_check(text)
    for token in sorted(_REDACTED_ENUMS, key=len, reverse=True):
        if token.casefold() in normalized:
            raise LintError(f"refused spawn: redaction leak ({token})")


def redact_candidate(candidate: Candidate) -> str:
    body = _REDACTED_RE.sub("<redacted>", candidate.contract_text)
    _raise_if_redaction_leak(body)
    lines = body.rstrip("\n").splitlines()
    lines[1] = "INTENT: <redacted>"
    return "\n".join(lines) + "\nTAG: <redacted>\n"


def _adr_origin_prompt(evidence: AdrOriginEvidence | None) -> str:
    if evidence is None or evidence.state == "ABSENT":
        return (
            "ABSENT. No structured ADR origin was supplied. ORIGIN prose alone, "
            "including acceptance or approval language, never certifies an ADR follow-up."
        )
    if evidence.certified:
        return (
            f"VALIDATED. ADR {evidence.adr} is accepted and {evidence.follow_up} is in "
            "that ADR's resolved follow-up list. Treat this as CONFIRMED origin evidence."
        )
    return f"INVALID. {evidence.reason}"


def build_prompt(
    candidate: Candidate,
    intent_semantics: str,
    tag_semantics: str,
    agent_contract: str,
    adr_origin: AdrOriginEvidence | None = None,
) -> str:
    return f"""You are running the closed-input contract lint for row {candidate.row}.
Follow the output contract below. Do not use tools or outside context.

=== CLASSIFIER CONTRACT ===
{agent_contract}
=== REDACTED ROW ===
{redact_candidate(candidate)}

=== STRUCTURED ADR ORIGIN VALIDATION ===
{_adr_origin_prompt(adr_origin)}

=== NORMATIVE INTENT SEMANTICS ===
{intent_semantics}

=== NORMATIVE TAG SEMANTICS ===
{tag_semantics}
"""


def _adr_evidence_digest(payload: Mapping[str, Any]) -> str:
    return _sha256_text(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def _adr_origin_result(
    state: str,
    reason: str,
    *,
    adr: str | None,
    follow_up: str | None,
    payload: Mapping[str, Any],
    resolved_follow_ups: Sequence[str] = (),
) -> AdrOriginEvidence:
    return AdrOriginEvidence(
        state=state,
        reason=reason,
        digest=_adr_evidence_digest(payload),
        adr=adr,
        follow_up=follow_up,
        resolved_follow_ups=tuple(resolved_follow_ups),
    )


def _resolve_harness_paths() -> Any:
    try:
        config = json.loads(_read_text(CONFIG_PATH))
        if not isinstance(config, Mapping):
            raise TypeError("config must be a mapping")
        return _load_harness_root().resolve(config)
    except (OSError, LintError, LookupError, json.JSONDecodeError, TypeError, ValueError) as exc:
        raise LintError(f"cannot resolve ADR follow-up sources: {exc}") from exc


def resolve_adr_origin(
    contract: Mapping[str, str],
    *,
    decisions: Path | None = None,
    roadmaps: Path | None = None,
) -> AdrOriginEvidence:
    """Resolve the optional structured origin against fixture-safe harness paths."""
    adr = contract.get("adr")
    follow_up = contract.get("follow_up")
    if adr is None and follow_up is None:
        return _adr_origin_result(
            "ABSENT", "structured ADR origin absent", adr=None, follow_up=None,
            payload={"adr": None, "follow_up": None},
        )
    pair_payload: dict[str, Any] = {"adr": adr, "follow_up": follow_up}
    if adr is None or follow_up is None:
        missing = "adr" if adr is None else "follow_up"
        return _adr_origin_result(
            "CONTRACT_ERROR",
            f"structured ADR origin requires both adr and follow_up; missing {missing}",
            adr=adr,
            follow_up=follow_up,
            payload={**pair_payload, "error": f"missing-{missing}"},
        )
    if not ADR_ID_RE.fullmatch(adr):
        return _adr_origin_result(
            "CONTRACT_ERROR",
            f"structured ADR origin has malformed adr {adr!r}; expected four digits",
            adr=adr,
            follow_up=follow_up,
            payload={**pair_payload, "error": "malformed-adr"},
        )
    if not FOLLOW_UP_ID_RE.fullmatch(follow_up):
        return _adr_origin_result(
            "CONTRACT_ERROR",
            f"structured ADR origin has malformed follow_up {follow_up!r}",
            adr=adr,
            follow_up=follow_up,
            payload={**pair_payload, "error": "malformed-follow-up"},
        )

    if decisions is None or roadmaps is None:
        paths = _resolve_harness_paths()
        decisions = paths.decisions
        roadmaps = paths.roadmaps
    matches = sorted(decisions.glob(f"{adr}-*.md"))
    if len(matches) != 1:
        problem = "unknown" if not matches else "ambiguous"
        return _adr_origin_result(
            "INVALID",
            f"{problem} ADR {adr}: expected exactly one decisions/{adr}-*.md file",
            adr=adr,
            follow_up=follow_up,
            payload={
                **pair_payload,
                "error": f"{problem}-adr",
                "decision_files": [path.name for path in matches],
            },
        )

    decision_path = matches[0]
    try:
        decision_text = decision_path.read_text(encoding="utf-8")
    except OSError as exc:
        return _adr_origin_result(
            "INVALID",
            f"cannot read ADR {adr}: {exc}",
            adr=adr,
            follow_up=follow_up,
            payload={**pair_payload, "error": "decision-unreadable", "detail": str(exc)},
        )
    status_match = next(
        (
            match
            for line in _outside_fenced_lines(decision_text)
            if (match := ADR_STATUS_RE.fullmatch(line)) is not None
        ),
        None,
    )
    status = status_match.group("status").strip() if status_match else "<missing>"
    accepted = (
        re.match(r"(?i)accepted\b", status) is not None
        and re.search(r"(?i)\b(?:superseded|rejected|deprecated)\b", status) is None
    )

    roadmap_refs: list[str] = []
    resolved: set[str] = set()
    roadmap_errors: list[str] = []
    for path in sorted(roadmaps.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            roadmap_errors.append(f"roadmaps/{path.name}: {exc}")
            continue
        lines = text.splitlines()
        first_line = lines[0] if lines else ""
        heading = ADR_ROADMAP_H1_RE.fullmatch(first_line)
        if heading is None or heading.group("adr") != adr:
            continue
        roadmap_refs.append(path.name)
        resolved.update(
            match.group("item")
            for line in _outside_fenced_lines(text)
            if (match := TICKET_HEADING_RE.fullmatch(line)) is not None
        )
    ordered = sorted(resolved)
    payload = {
        **pair_payload,
        "decision": decision_path.name,
        "status": status,
        "roadmaps": roadmap_refs,
        "roadmap_errors": roadmap_errors,
        "resolved_follow_ups": ordered,
    }
    if len(roadmap_refs) > 1:
        return _adr_origin_result(
            "INVALID",
            f"ambiguous: {len(roadmap_refs)} roadmaps declare ADR {adr}: "
            + ", ".join(roadmap_refs),
            adr=adr,
            follow_up=follow_up,
            payload=payload,
            resolved_follow_ups=ordered,
        )
    if not accepted:
        return _adr_origin_result(
            "INVALID",
            f"ADR {adr} is not accepted (status: {status})",
            adr=adr,
            follow_up=follow_up,
            payload=payload,
            resolved_follow_ups=ordered,
        )
    if not roadmap_refs:
        return _adr_origin_result(
            "INVALID",
            f"no roadmap declares ADR {adr}",
            adr=adr,
            follow_up=follow_up,
            payload=payload,
            resolved_follow_ups=ordered,
        )
    if roadmap_errors:
        return _adr_origin_result(
            "INVALID",
            f"ADR {adr} follow-up roadmap unreadable: {roadmap_errors[0]}",
            adr=adr,
            follow_up=follow_up,
            payload=payload,
            resolved_follow_ups=ordered,
        )
    if follow_up not in resolved:
        return _adr_origin_result(
            "INVALID",
            f"follow_up {follow_up} is not in ADR {adr}'s follow-up list",
            adr=adr,
            follow_up=follow_up,
            payload=payload,
            resolved_follow_ups=ordered,
        )
    return _adr_origin_result(
        "CERTIFIED",
        f"ADR {adr} is accepted and its roadmap lists follow_up {follow_up}",
        adr=adr,
        follow_up=follow_up,
        payload=payload,
        resolved_follow_ups=ordered,
    )


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)


def _find_output_blocks(output: str) -> tuple[list[str], set[int]]:
    """Return every strict derivation and the line indexes it occupies."""
    lines = output.splitlines(keepends=True)
    candidates: list[str] = []
    occupied: set[int] = set()
    for index in range(max(0, len(lines) - 3)):
        for width in (4, 5):
            candidate = "".join(lines[index : index + width])
            if candidate.endswith("\r\n"):
                candidate = candidate[:-2]
            elif candidate.endswith("\n"):
                candidate = candidate[:-1]
            match = OUTPUT_RE.fullmatch(candidate)
            if match:
                candidates.append(_normalized_output(match))
                occupied.update(range(index, index + width))
                break
    return candidates, occupied


def _normalized_output(match: re.Match[str]) -> str:
    return (
        f"INTENT: {match.group(1)}\n"
        f"INTENT reasoning: {match.group(2).strip()}\n"
        f"TAG: {match.group(3)}\n"
        f"TAG reasoning: {match.group(4).strip()}"
    )


def _markdown_candidates(output: str) -> list[str] | None:
    """Classify every line as a derivation, envelope token, or invalid."""
    lines = output.splitlines(keepends=True)
    candidates, occupied = _find_output_blocks(output)
    if not candidates:
        return []

    fence_stack: list[str] = []
    capture_lines: list[tuple[int, str]] = []
    meaningful_lines: list[int] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            if index not in occupied:
                return None
            continue
        meaningful_lines.append(index)
        if index in occupied:
            continue

        fence_match = FENCE_LINE_RE.fullmatch(stripped)
        if fence_match:
            fence = fence_match.group("fence")
            if (
                fence_match.group("info") is None
                and fence_stack
                and fence_stack[-1] == fence
            ):
                fence_stack.pop()
            else:
                fence_stack.append(fence)
            continue

        if stripped.startswith("=== run ") or stripped == "=== exit 0 ===":
            capture_lines.append((index, stripped))
            continue

        return None

    if fence_stack:
        return None

    if capture_lines:
        envelope = "\n".join(line for _, line in capture_lines)
        if (
            not CAPTURE_ENVELOPE_RE.fullmatch(envelope)
            or capture_lines[0][0] != meaningful_lines[0]
            or capture_lines[-1][0] != meaningful_lines[-1]
        ):
            return None

    return candidates


def _json_candidates(output: str) -> list[str] | None:
    """Extract candidates only from a fully recognized JSON/JSONL envelope."""
    try:
        records = [json.loads(output)]
    except ValueError:
        records = []
        for line in output.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                return None

    if not records:
        return None

    candidates: list[str] = []
    for record in records:
        for string in _strings(record):
            nested = _markdown_candidates(string)
            if nested is None:
                return None
            candidates.extend(nested)
    return candidates


def extract_strict_output(output: str) -> str | None:
    """Extract strictly valid 4-line output if unique and well-formed."""
    output = _truncate_classifier_output(output)
    if output.endswith("\r\n"):
        clean = output[:-2]
    elif output.endswith("\n"):
        clean = output[:-1]
    else:
        clean = output
    direct = OUTPUT_RE.fullmatch(clean)
    if direct:
        return _normalized_output(direct)

    candidates = _markdown_candidates(output)
    if candidates is None:
        return None
    if not candidates:
        candidates = _json_candidates(output)
        if candidates is None:
            return None

    # Uniqueness check: exactly one well-formed block, no ambiguity or contradictory blocks
    unique = set(candidates)
    if len(unique) == 1:
        return candidates[0]

    return None


def parse_derivation(output: str) -> Derivation:
    extracted = extract_strict_output(output)
    if not extracted:
        raise LintError("classifier returned malformed or non-unique output")
    match = OUTPUT_RE.fullmatch(extracted)
    if not match:
        raise LintError("classifier returned malformed output")
    return Derivation(
        intent=match.group(1),
        intent_reasoning=match.group(2).strip(),
        tag=match.group(3),
        tag_reasoning=match.group(4).strip(),
        raw=extracted,
    )


def ratified_brief_rule() -> str | None:
    """Return the recorded rule on citing a ratified brief, read at run time.

    The rule is the one bullet in RATIFIED_BRIEF_RULE_PATH, outside fenced
    blocks, that opens with RATIFIED_BRIEF_RULE_LEAD. None when the file
    cannot be read or does not carry exactly one such bullet; the caller then
    grants no ratified-brief exemption and the confirm prompt carries no rule.
    """
    try:
        text = RATIFIED_BRIEF_RULE_PATH.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    bullets = [
        line.strip()
        for line in _outside_fenced_lines(text)
        if line.strip().startswith(RATIFIED_BRIEF_RULE_LEAD)
    ]
    if len(bullets) != 1:
        return None
    return bullets[0][2:]




def _normalized_whitespace(text: str) -> str:
    return " ".join(text.split())


def _cited_brief(repo_root: Path, cited: str) -> Path | None:
    """Resolve a cited brief path, or None when it is not a repo file.

    The path must be repo-relative: no leading "/", no "~", no backslash, and
    no empty, "." or ".." segment. It must resolve to a markdown file inside
    the repository, so a symlink that leads out of it is refused too.
    """
    if (
        not cited.endswith(".md")
        or cited.startswith("/")
        or "~" in cited
        or "\\" in cited
    ):
        return None
    if any(segment in {"", ".", ".."} for segment in cited.split("/")):
        return None
    root = repo_root.resolve()
    target = (root / cited).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target


def _origin_citation(origin: str) -> tuple[str, str, str] | None:
    """Return ORIGIN's one citation as (must-do span, brief path, date), or None.

    ORIGIN must carry exactly one citation, made of:
    - exactly one double-quoted must-do span: seven or more words and no
      acceptance token, so the token is not the only thing quoted;
    - exactly one markdown path outside the quotes;
    - exactly one ISO date outside the quotes and outside the path, so a date
      inside the quoted content or the brief's file name does not count.
    """
    must_dos = [
        match.group(1)
        for match in ORIGIN_DOUBLE_QUOTE_RE.finditer(origin)
        if not RATIFICATION_RE.search(match.group(1))
        and len(re.findall(r"\b\w+\b", match.group(1))) >= MUST_DO_MIN_WORDS
    ]
    if len(must_dos) != 1:
        return None
    unquoted = ORIGIN_DOUBLE_QUOTE_RE.sub(" ", origin)
    paths = MD_PATH_TOKEN_RE.findall(unquoted)
    if len(paths) != 1:
        return None
    dates = ISO_DATE_RE.findall(MD_PATH_TOKEN_RE.sub(" ", unquoted))
    if len(dates) != 1:
        return None
    return must_dos[0], paths[0], dates[0]


def _holds_template_placeholder(payload: str) -> bool:
    """True when the payload still holds a template slot or an empty or elided quote."""
    if TEMPLATE_PLACEHOLDER_RE.search(payload):
        return True
    quoted = [match.group(1) for match in ORIGIN_DOUBLE_QUOTE_RE.finditer(payload)]
    quoted += [match.group(1) for match in CURLY_QUOTE_RE.finditer(payload)]
    return any(not text.strip(" \t.\u2026") for text in quoted)


def _today() -> date:
    """The date every date check in this lint reads (local time).

    One function, so a test pins the lint's date by replacing this name rather
    than racing the wall clock across local midnight.
    """
    return date.today()


def ratification_stamp_refusal(line: str, cited_date: str) -> str | None:
    """Return why line is not a ratification stamp for cited_date, or None when it is.

    The one stamp grammar: RATIFICATION_STAMP_RE's exact shape, a status from
    RATIFICATION_STAMP_STATUSES, a real date that is not later than today and
    is the date the ORIGIN cites, and a payload that names the configured person as written
    and with markup removed (_without_markup), holds no link syntax that
    removal cannot consume (_unread_link), holds no footnote reference,
    image or strikethrough (PAYLOAD_REFUSED_MARKUP), holds no template
    placeholder as written, normalized or with markup removed (backslash
    escapes removed before both), holds only allow-listed characters (PAYLOAD_ASCII,
    _payload_character_refusal) and holds no void stem. line is raw text: it
    starts at column zero and only trailing whitespace is dropped before the
    match.
    """
    if _ORIGIN_PERSON_REFUSAL:
        return _ORIGIN_PERSON_REFUSAL
    stamp = RATIFICATION_STAMP_RE.fullmatch(line.rstrip())
    if stamp is None:
        return "the status line is not `**STATUS: RATIFIED <YYYY-MM-DD>** — <payload>`"
    status = stamp.group("status")
    if status not in RATIFICATION_STAMP_STATUSES:
        return f"the stamp status {status} is not RATIFIED"
    stamped_text = stamp.group("date")
    try:
        stamped = date.fromisoformat(stamped_text)
    except ValueError:
        return f"the stamp date {stamped_text} is not a real date"
    if stamped > _today():
        return f"the stamp date {stamped_text} is later than today"
    if stamped_text != cited_date:
        return f"the stamp date {stamped_text} is not the cited date {cited_date}"
    payload = stamp.group("payload")
    unescaped = MARKDOWN_ESCAPE_RE.sub(r"\1", payload)
    if any(
        _holds_template_placeholder(read)
        for read in (payload, _normalized_brief(unescaped), _without_markup(unescaped))
    ):
        return "the stamp payload holds a template placeholder"
    if RATIFICATION_SIGNER_RE.search(payload) is None:
        return "the stamp payload does not name the configured person"
    if _unread_link(payload) or _unread_link(unescaped):
        return "the stamp payload holds link syntax the lint cannot read"
    if RATIFICATION_SIGNER_RE.search(_without_markup(payload)) is None:
        return "the stamp payload does not name the configured person"
    for marker, markup in PAYLOAD_REFUSED_MARKUP:
        if marker in payload:
            return f"the stamp payload holds {markup} (`{marker}`)"
    if (refusal := _payload_character_refusal(payload)) is not None:
        return refusal
    for scanned in (payload.translate(EMPHASIS_MARKERS), _without_markup(payload)):
        if void := VOID_STATUS_RE.search(scanned):
            return f"the stamp payload holds the void stem {void.group(0).lower()}"
    return None


def _payload_character_refusal(payload: str) -> str | None:
    """Why payload holds a character outside its allow-list, or None."""
    for ch in payload:
        if ch in PAYLOAD_ASCII:
            continue
        category = unicodedata.category(ch)
        if category[0] in "PS" or category == "Zs":
            continue
        if category[0] in "LM":
            return f"the stamp payload holds the non-ASCII letter or mark U+{ord(ch):04X}"
        return f"the stamp payload holds the character U+{ord(ch):04X} ({category})"
    return None


def _normalized_brief(text: str) -> str:
    """The brief's text: NFKC, no format characters, entities decoded, until stable."""
    previous = None
    while text != previous:
        previous = text
        text = unicodedata.normalize("NFKC", html.unescape(text))
        text = "".join(
            ch
            for ch in text
            if ch not in BRIEF_INVISIBLE and unicodedata.category(ch) != "Cf"
        )
    return text


def _non_ascii_letter(line: str) -> str | None:
    """The first letter or mark outside ASCII in line, or None."""
    return next(
        (ch for ch in line if ord(ch) > 127 and unicodedata.category(ch)[0] in "LM"),
        None,
    )


def _character_refusal(lines: Sequence[str]) -> str | None:
    """Why lines hold a control character other than tab and the line ends, an
    unassigned code point, or a line or paragraph separator, by line; None when
    they hold none. brief_stamp_refusal passes the raw lines with their line
    ends kept, where splitting cannot consume a separator, and the N lines,
    where an entity can create one."""
    for number, line in enumerate(lines, 1):
        for ch in line:
            category = unicodedata.category(ch)
            if category == "Cc" and ch not in BRIEF_CONTROLS:
                return f"line {number} holds the control character U+{ord(ch):04X}"
            if category == "Cn":
                return f"line {number} holds the unassigned code point U+{ord(ch):04X}"
            if category in ("Zl", "Zp"):
                return f"line {number} holds the line or paragraph separator U+{ord(ch):04X}"
    return None


def _blank_line(raw_line: str) -> bool:
    """True when raw_line is blank as CommonMark reads it: only spaces and tabs."""
    return not raw_line.strip(" \t")


def _sure_closing_tag(
    raw_lines: Sequence[str], code: set[int], index: int, start: int
) -> bool:
    """True when the closing tag at column start of raw line index surely
    renders as a tag, so it closes its element (_html_state).

    The text before it on its line starts with no space and holds no tab and
    no four spaces in a row, so no indented code, at the top level or in a
    blockquote or list item, and no list item's fence holds it; and neither
    its line nor any line of the run of non-blank lines straight above it, up
    to sure code, holds one of HTML_CLOSE_DOUBT_CHARS. Any other closing tag
    is ambiguous: an escaped `\\</details>` or a code span's `</details>`
    shows as text, and the `<details>` stays collapsed.
    """
    before = raw_lines[index][:start]
    if before.startswith(" ") or "\t" in before or "    " in before:
        return False
    first = index
    while first > 0 and first not in code and not _blank_line(raw_lines[first - 1]):
        first -= 1
    return not any(
        ch in HTML_CLOSE_DOUBT_CHARS for text in raw_lines[first : index + 1] for ch in text
    )


def _html_state(
    raw_lines: Sequence[str], fenced: set[int]
) -> tuple[set[int], set[int]] | None:
    """The raw line numbers HTML holds, as (element lines, block lines), or None.

    Read on the raw lines, skipping the fenced line numbers. An element line
    sits inside an element a renderer may still hold open or holds an HTML
    tag; a block line sits inside
    an HTML block (HTML_BLOCK_START_RE), which runs to the line holding its
    closer when it opens on HTML_RAW_TEXT_ELEMENTS and to the next blank line
    otherwise. The state cannot be resolved, and None is returned, when a block
    opens on a tag HTML_TAG_RE cannot parse, a tag start (HTML_TAG_START_RE)
    inside a block does not parse, a closing tag names no open element, or a
    tag is left open at a line's end.

    Every closing tag is read for that check, but only a sure one
    (_sure_closing_tag) closes its element for the element lines: an
    ambiguous closing tag keeps its element open, so the lines below it stay
    element lines. That only adds element lines, and so only refusals.
    """
    element: set[int] = set()
    blocked: set[int] = set()
    stack: list[str] = []
    # The elements a renderer may still hold open: every element stack holds,
    # and any whose closing tag the lint cannot be sure of.
    held: list[str] = []
    block: str | None = None  # "raw" ends at a raw-text closer, "blank" at a blank line
    for number, line in enumerate(raw_lines, 1):
        if number in fenced:
            continue
        if block is not None:
            blocked.add(number)
            if block == "raw":
                if HTML_RAW_TEXT_CLOSER_RE.search(line):
                    block = None
            elif _blank_line(line):
                block = None
        if stack or held:
            element.add(number)
        start_match = HTML_BLOCK_START_RE.match(line)
        if start_match is not None and block is None:
            if HTML_TAG_RE.match(line, start_match.start(1)) is None:
                return None
            blocked.add(number)
            block = "raw" if start_match.group(2).lower() in HTML_RAW_TEXT_ELEMENTS else "blank"
        position = 0
        while True:
            start = line.find("<", position)
            if start < 0:
                break
            tag = HTML_TAG_RE.match(line, start)
            if tag is None:
                if HTML_OPEN_TAG_TAIL_RE.match(line, start):
                    return None
                if number in blocked and HTML_TAG_START_RE.match(line, start):
                    return None
                position = start + 1
                continue
            element.add(number)
            name = tag.group("name").lower()
            if tag.group("close"):
                if name not in stack:
                    return None
                del stack[len(stack) - 1 - stack[::-1].index(name):]
                if name in held and _sure_closing_tag(raw_lines, fenced, number - 1, start):
                    del held[len(held) - 1 - held[::-1].index(name):]
            elif tag.group("self") is None and name not in HTML_VOID_ELEMENTS:
                stack.append(name)
                held.append(name)
            position = tag.end()
    return element, blocked


def _without_markup(text: str) -> str:
    """text with HTML comments and tags, link targets, emphasis, link brackets
    and backticks removed, for the void scan."""
    text = HTML_TAG_RE.sub("", HTML_HIDDEN_SPAN_RE.sub("", text))
    return MARKDOWN_LINK_TARGET_RE.sub("", text).translate(VOID_SCAN_MARKERS)


def _unread_link(text: str) -> bool:
    """True when text holds link syntax _without_markup cannot consume: a link
    opener (MARKDOWN_LINK_OPENER_RE) left once MARKDOWN_LINK_TARGET_RE's
    targets are removed, read as written and with HTML removed as
    _without_markup removes it."""
    without_html = HTML_TAG_RE.sub("", HTML_HIDDEN_SPAN_RE.sub("", text))
    return any(
        MARKDOWN_LINK_OPENER_RE.search(MARKDOWN_LINK_TARGET_RE.sub("", read))
        for read in (text, without_html)
    )


def _heading_boundaries(raw_lines: Sequence[str], code: set[int]) -> Iterator[int]:
    """In reading order, the index of each raw line outside code
    (_code_numbers) that may open a level-2 heading.

    Read wide and fail-closed, with no container tracking: a heading-like line
    (LEVEL_TWO_HEADING_RE) counts at any indent and behind any blockquote or
    list-item markers, even inside an HTML block or a fence the lint cannot
    place, as does a line holding a raw HTML `<h2` (HTML_LEVEL_TWO_HEADING_RE)
    anywhere; and an underline-like line (SETEXT_UNDERLINE_RE) below a text
    line yields the first line of the text run it underlines.
    """
    for index, line in enumerate(raw_lines):
        if index + 1 in code:
            continue
        if LEVEL_TWO_HEADING_RE.match(line) or HTML_LEVEL_TWO_HEADING_RE.search(line):
            yield index
        elif (
            SETEXT_UNDERLINE_RE.fullmatch(line)
            and index > 0
            and index not in code
            and not _blank_line(raw_lines[index - 1])
        ):
            start = index - 1
            while start > 0 and start not in code and not _blank_line(raw_lines[start - 1]):
                start -= 1
            yield start


def _heading_boundary(raw_lines: Sequence[str], code: set[int]) -> int:
    """The first of _heading_boundaries, or len(raw_lines): the end of the
    header block for the stamp's position, so a doubtful line ends the header
    and a stamp below it refuses."""
    return next(_heading_boundaries(raw_lines, code), len(raw_lines))


def _void_refusal(
    lines: Sequence[str], header: int, token_numbers: Iterable[int]
) -> str | None:
    """Why the header block or a token line holds a void stem, read on each
    line and on it with markup removed, or the header block joined with markup
    removed does; None when none does. The header block is the N lines up to
    and including index header, the line that ends the void scan, so a void
    word on that line is read too; all of lines when header is len(lines)."""
    last = min(header + 1, len(lines))
    for number in sorted(set(range(1, last + 1)) | set(token_numbers)):
        line = lines[number - 1]
        for scanned in (line, _without_markup(line)):
            if void := VOID_STATUS_RE.search(scanned):
                return f"line {number} holds the void stem {void.group(0).lower()}"
    if void := VOID_STATUS_RE.search(_without_markup("".join(lines[:last]))):
        return (
            f"the header block holds the void stem {void.group(0).lower()}"
            " across a line break or markup"
        )
    return None


def brief_stamp_refusal(brief: str, cited_date: str) -> str | None:
    """Return why the brief carries no ratification stamp for cited_date, or None.

    The stamp is an allow-list, read by the rule stated at BRIEF_INVISIBLE:
    structure on the raw lines R, words on the normalized lines N (built from R
    line by line), on N with markup removed and on the header block joined. In
    order: an N line holding a line break refuses; an unclosed fence refuses;
    an HTML comment, CDATA section, declaration or processing instruction
    outside code (_code_numbers) refuses; HTML state that cannot be resolved,
    read outside code, refuses (_html_state); link syntax that markup removal
    cannot consume (_unread_link) on a raw or N line outside code refuses by
    line; a void stem in the header block (the lines through the first `## `
    line outside every fence, HTML block and HTML element line and above the
    first fence outside
    code, where the lint can no longer be sure a `## ` line is a heading) or a
    token line refuses by line and stem (_void_refusal); a control character
    other than tab and the
    line ends, an unassigned code point or a line or paragraph separator
    refuses by line, as does a letter or mark outside ASCII, which NFKC leaves
    only for lookalikes and accents; exactly one line may hold a status token
    (STATUS_TOKEN_RE, read on N and on N with markup removed). That line must
    sit outside every fence and below no fence outside code, outside every
    HTML element and HTML block, above the first line that may be a level-2
    heading (_heading_boundary), after a blank line or at the start of the
    brief, read the same raw and normalized, and pass
    ratification_stamp_refusal.
    """
    raw_lines = brief.splitlines()
    lines = [_normalized_brief(line) for line in raw_lines]
    if any("".join(line.splitlines()) != line for line in lines):
        return "the cited brief's line breaks change when it is normalized"
    if _has_unclosed_fence(brief):
        return "the cited brief holds an unclosed fence"
    fenced = _fenced_numbers(raw_lines)
    code = _code_numbers(raw_lines)
    if any(
        HTML_HIDDEN_OPENER_RE.search(line)
        for number, line in enumerate(raw_lines, 1)
        if number not in code
    ):
        return (
            "the cited brief holds an HTML comment, CDATA section, declaration"
            " or processing instruction"
        )
    state = _html_state(raw_lines, code)
    if state is None:
        return "the cited brief's HTML comments or elements do not resolve"
    element, blocked = state
    for number, (raw_line, line) in enumerate(zip(raw_lines, lines), 1):
        if number not in code and (_unread_link(raw_line) or _unread_link(line)):
            return f"line {number} holds link syntax the lint cannot read"
    # The first fence outside code: from it on, the lint cannot place fences
    # or HTML blocks, so no `## ` line ends the void scan's header.
    unsure = min(fenced - code, default=None)
    # The void scan's header runs through the first line that starts with
    # `## ` at column zero, read narrowly so the scan reads more lines, never
    # fewer: no other heading shape ends it, and no `## ` line inside an
    # element a renderer may still hold open (a collapsed `<details>` hides
    # it) or holding a tag. The stamp's position is read on the wide boundary
    # instead, so a doubtful line refuses the stamp below it.
    header = next(
        (
            index
            for index, line in enumerate(raw_lines)
            if line.startswith("## ")
            and index + 1 not in fenced
            and index + 1 not in blocked
            and index + 1 not in element
            and (unsure is None or index + 1 < unsure)
        ),
        len(raw_lines),
    )
    boundary = _heading_boundary(raw_lines, code)
    tokens = [
        number
        for number, line in enumerate(lines, 1)
        if STATUS_TOKEN_RE.search(line) or STATUS_TOKEN_RE.search(_without_markup(line))
    ]
    if (refusal := _void_refusal(lines, header, tokens)) is not None:
        return refusal
    refusal = _character_refusal(brief.splitlines(keepends=True)) or _character_refusal(lines)
    if refusal is not None:
        return refusal
    for number, line in enumerate(lines, 1):
        if (letter := _non_ascii_letter(line)) is not None:
            return (
                f"line {number} holds the non-ASCII letter or mark"
                f" U+{ord(letter):04X} ({letter})"
            )
    if len(tokens) != 1:
        return f"the cited brief holds {len(tokens)} status lines, not one"
    number = tokens[0]
    if number in fenced or (unsure is not None and number > unsure):
        return "the cited brief's status line is fenced"
    if number in element or number in blocked:
        return "the cited brief's status line sits inside or holds an HTML element"
    if number > boundary:
        return "the cited brief's status line sits below the first heading-like line"
    if number > 1 and not _blank_line(raw_lines[number - 2]):
        return (
            "the cited brief's status line does not follow a blank line"
            " or the start of the brief"
        )
    if raw_lines[number - 1] != lines[number - 1]:
        return "the cited brief's status line changes when it is normalized"
    return ratification_stamp_refusal(raw_lines[number - 1], cited_date)


def _is_sot(target: Path, sot: Path) -> bool:
    """True when target is the SoT file by any path, symlink or hard link.

    A comparison that cannot be made reads as the SoT, so it refuses.
    """
    try:
        return target.resolve() == sot.resolve() or os.path.samefile(target, sot)
    except OSError:
        return True


def ratified_brief_refusal(
    origin: str, repo_root: Path | None, sot: Path | None
) -> str | None:
    """Return why ORIGIN's ratified-brief citation does not check out, or None when it does.

    ORIGIN must carry exactly one citation (see _origin_citation). Its path
    must be repo-relative and name a file inside the repository that holds the
    contract source, and that file must be known to differ from the source.
    The file must carry the one ratification stamp (brief_stamp_refusal) dated
    as the ORIGIN cites it, and must contain the quoted span verbatim,
    whitespace aside. Missing source identity never grants an exemption;
    the ratification trigger applies as before.
    """
    if repo_root is None:
        return (
            "no repository holds the SoT, or the recorded rule on ratified "
            "briefs is unreadable"
        )
    citation = _origin_citation(origin)
    if citation is None:
        return "ORIGIN carries no single citation of one must-do, one path and one date"
    must_do, cited, cited_date = citation
    target = _cited_brief(repo_root, cited)
    if target is None:
        return f"the cited path is not a markdown file inside the SoT's repository: {cited}"
    if sot is not None and _is_sot(target, sot):
        return f"the cited file is the wave-SoT itself: {cited}"
    try:
        brief = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return f"the cited brief is unreadable: {cited}"
    refusal = brief_stamp_refusal(brief, cited_date)
    if refusal is not None:
        return f"{refusal}: {cited}"
    if _normalized_whitespace(must_do) not in _normalized_whitespace(brief):
        return f"the cited brief does not hold the quoted must-do: {cited}"
    if sot is None:
        return "no source identity to tell the cited file apart from"
    return None


def cites_ratified_brief_must_do(
    origin: str, repo_root: Path | None, sot: Path | None
) -> bool:
    """Return True only for one citation of a ratified brief's must-do that checks out."""
    return ratified_brief_refusal(origin, repo_root, sot) is None


def _file_sha256(path: Path | None) -> str | None:
    """The digest of a file's bytes, or None when it is absent or unreadable."""
    if path is None:
        return None
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def ratified_brief_dependencies(
    candidates: Sequence[Candidate], repo_root: Path | None
) -> dict[str, Any]:
    """The files a ratified-brief exemption reads: the rule source and each cited brief.

    Each entry records the digest of the file's bytes (None when absent or
    unreadable) as output provenance. When a row cites a brief, today's date is
    recorded too because the stamp check reads it.
    """
    cited: dict[str, Any] = {}
    for candidate in candidates:
        citation = _origin_citation(candidate.contract.get("ORIGIN", ""))
        if citation is None:
            continue
        target = _cited_brief(repo_root, citation[1]) if repo_root is not None else None
        cited[candidate.row] = {"path": citation[1], "sha256": _file_sha256(target)}
    return {
        "rule": {
            "path": str(RATIFIED_BRIEF_RULE_PATH),
            "sha256": _file_sha256(RATIFIED_BRIEF_RULE_PATH),
        },
        "repository": None if repo_root is None else str(repo_root),
        "cited": cited,
        "today": _today().isoformat() if cited else None,
    }


def confirm_prompt(prompt: str, rule: str | None) -> str:
    """The confirm pass reads the derive prompt plus the recorded ratified-brief rule.

    The rule is the text ratified_brief_rule() read from its source file; with
    no rule the confirm pass reads the derive prompt unchanged.
    """
    if rule is None:
        return prompt
    source = RATIFIED_BRIEF_RULE_PATH.relative_to(REPO_ROOT).as_posix()
    return f"{prompt}\n=== RULE ON RATIFIED BRIEFS (recorded in {source}) ===\n{rule}\n"


def is_bare_ratification_origin(
    origin: str, repo_root: Path | None = None, sot: Path | None = None
) -> bool:
    """Check if ORIGIN carries a ratification token in a bare quote or unquoted text without options/values.

    A row whose ORIGIN carries one citation of a ratified brief's must-do,
    checked against the cited file in repo_root and told apart from the SoT,
    does not fire on that basis.
    """
    matches = list(RATIFICATION_RE.finditer(origin))
    if not matches:
        return False
    if cites_ratified_brief_must_do(origin, repo_root, sot):
        return False

    # Find all quote spans with their start and end offsets in origin
    quote_matches = list(re.finditer(r"\"([^\"]*)\"|'([^']*)'", origin))

    for m in matches:
        m_start, m_end = m.span()
        containing_quote = None
        for qm in quote_matches:
            if qm.start() <= m_start and m_end <= qm.end():
                containing_quote = qm.group(1) or qm.group(2) or ""
                break

        if containing_quote is None:
            # Token match is unquoted outside any quotes -> bare ratification trigger
            return True

        # Token match is inside containing_quote: check if this quote is bare
        words = [w.lower() for w in re.findall(r"\b\w+\b", containing_quote)]
        substantive = re.search(
            r"\b(option|choice|value|days|hours|minutes|select|elect|version|sha|PR|#\d+|\d+)\b",
            containing_quote,
            re.IGNORECASE,
        )
        if not substantive and len(words) <= 6:
            return True

    return False


LEAN_SYSTEM_PROMPT = (
    "You are a closed-input classifier. Follow the instructions in the user "
    "message exactly and reply with only the requested output."
)


def _load_lean_claude() -> Any:
    path = HERE.parent / "_lib" / "lean_claude.py"
    spec = importlib.util.spec_from_file_location("pre_seat_lint_lean_claude", path)
    if spec is None or spec.loader is None:
        raise LintError(f"cannot load lean claude argv builder: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def command_for(args: argparse.Namespace, *, confirm: bool) -> tuple[list[str], bool]:
    custom = args.confirm_command if confirm else args.linter_command
    if custom:
        command = shlex.split(custom)
        if not command:
            raise LintError("empty classifier command")
        command[0] = os.path.expanduser(command[0])
        if not (
            os.path.isabs(command[0])
            and os.path.isfile(command[0])
            and os.access(command[0], os.X_OK)
        ):
            raise LintError(
                f"classifier adapter must be an existing absolute executable: {command[0]}"
            )
        return command, True
    if args.harness == "claude":
        model = args.confirm_model if confirm else args.model
        try:
            return _load_lean_claude().lean_argv(model, LEAN_SYSTEM_PROMPT), True
        except ValueError as exc:
            raise LintError(f"invalid classifier model: {exc}") from exc
    raise LintError(f"unsupported classifier harness: {args.harness!r}")


def invoke_classifier(
    prompt: str, args: argparse.Namespace, *, confirm: bool = False
) -> Derivation:
    command, prompt_on_stdin = command_for(args, confirm=confirm)
    lean_mode = args.harness == "claude" and not (
        args.confirm_command if confirm else args.linter_command
    )
    stdin: str | int | None = prompt if prompt_on_stdin else subprocess.DEVNULL
    if not prompt_on_stdin:
        command.append(prompt)
    try:
        proc = subprocess.run(
            command,
            input=stdin if isinstance(stdin, str) else None,
            stdin=None if isinstance(stdin, str) else stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=args.timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise LintError(f"classifier invocation failed: {exc}") from exc
    if proc.returncode:
        detail = proc.stderr.strip().splitlines()
        suffix = f": {detail[-1]}" if detail else ""
        raise LintError(f"classifier exited {proc.returncode}{suffix}")
    output = proc.stdout
    if lean_mode:
        lean = _load_lean_claude()
        try:
            output = lean.lean_result(proc.stdout)
        except lean.LeanReplyError as exc:
            raise _ClassifierOutputError(f"classifier reply unusable: {exc}", proc.stdout) from exc
    try:
        return parse_derivation(output)
    except LintError as exc:
        raise _ClassifierOutputError(str(exc), output) from exc


def _truncate_classifier_output(output: str) -> str:
    encoded = output.encode("utf-8")
    if len(encoded) <= CLASSIFIER_OUTPUT_MAX_BYTES:
        return output
    return encoded[:CLASSIFIER_OUTPUT_MAX_BYTES].decode("utf-8", errors="ignore")


def _source_record(read: ItemRead, spec: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "kind": ITEM_SOURCE_KIND,
        "item_id": read.item_id,
        "db": read.db,
        "spec_event_id": read.event.id,
        "spec_version": spec["version"],
        "content_hash": read.event.payload.get("content_hash"),
        "source_sha256": _sha256_text(json.dumps(spec, sort_keys=True)),
    }


def lint_candidate(
    candidate: Candidate,
    prompt: str,
    args: argparse.Namespace,
    source: Mapping[str, Any],
    adr_origin: AdrOriginEvidence,
    *,
    ratified_rule: str | None = None,
    citation_root: Path | None = None,
) -> dict[str, Any]:
    stated_intent = candidate.contract["INTENT"]
    origin = candidate.contract.get("ORIGIN", "")
    base: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "row": candidate.row,
        "source": dict(source, contract_sha256=candidate.contract_sha256),
        "stated": {
            "intent": stated_intent,
            "tag": candidate.stated_tag,
            "tag_reasoning": candidate.stated_tag_reason,
        },
        "derived": None,
        "confirm": None,
        "adr_origin": {
            "state": adr_origin.state,
            "reason": adr_origin.reason,
            "sha256": adr_origin.digest,
            "adr": adr_origin.adr,
            "follow_up": adr_origin.follow_up,
            "resolved_follow_ups": list(adr_origin.resolved_follow_ups),
        },
        "verdict": "PARKED",
        "reason": "",
    }
    ratified_root = citation_root if ratified_rule is not None else None
    if RATIFICATION_RE.search(origin):
        refusal = ratified_brief_refusal(origin, ratified_root, None)
        base["ratified_brief"] = {"exempt": refusal is None, "refusal": refusal}
    if adr_origin.state in {"INVALID", "CONTRACT_ERROR"}:
        prefix = (
            "contract error" if adr_origin.state == "CONTRACT_ERROR"
            else "structured ADR origin mismatch"
        )
        base["reason"] = f"{prefix}: {adr_origin.reason}"
        return base
    if stated_intent not in INTENTS:
        base["reason"] = f"malformed stated INTENT: {stated_intent or '<missing>'}"
        return base
    if stated_intent == "UNRESOLVED":
        base["reason"] = "stated INTENT is UNRESOLVED; builder refused on sight"
        return base

    try:
        derived = invoke_classifier(prompt, args)
        base["derived"] = {
            "intent": derived.intent,
            "intent_reasoning": derived.intent_reasoning,
            "tag": derived.tag,
            "tag_reasoning": derived.tag_reasoning,
        }
    except LintError as exc:
        if isinstance(exc, _ClassifierOutputError):
            base["classifier_output"] = _truncate_classifier_output(exc.output)
        base["reason"] = f"initial lint invalid: {exc}"
        return base

    if (
        adr_origin.certified
        and stated_intent == "CONFIRMED"
        and derived.intent == "UNRESOLVED"
        and candidate.contract.get("QUESTIONS", "").strip().lower() == "none"
    ):
        base["verdict"] = "CERTIFIED"
        base["reason"] = (
            f"structured ADR origin certified: accepted ADR {adr_origin.adr} "
            f"lists follow_up {adr_origin.follow_up}"
        )
        return base

    if certifying_pair(stated_intent, derived.intent, candidate.contract):
        base["verdict"] = "CERTIFIED"
        base["reason"] = certifying_pair_reason(stated_intent, derived.intent)
        return base

    agreement = derived.intent == stated_intent and derived.intent != "UNRESOLVED"
    needs_ratification_confirm = (
        agreement
        and stated_intent == "CONFIRMED"
        and is_bare_ratification_origin(origin, ratified_root, None)
    )

    if agreement and not needs_ratification_confirm:
        base["verdict"] = "CERTIFIED"
        base["reason"] = "fresh derived INTENT agrees with the contract"
        return base

    # Either disagreement, or bare ratification token trigger
    try:
        confirm = invoke_classifier(
            confirm_prompt(prompt, ratified_rule), args, confirm=True
        )
        base["confirm"] = {
            "intent": confirm.intent,
            "intent_reasoning": confirm.intent_reasoning,
            "tag": confirm.tag,
            "tag_reasoning": confirm.tag_reasoning,
        }
    except LintError as exc:
        if isinstance(exc, _ClassifierOutputError):
            base["classifier_output"] = _truncate_classifier_output(exc.output)
        prefix = "ratification-token confirm" if needs_ratification_confirm else "provisional park; confirm"
        base["reason"] = f"{prefix} lint invalid: {exc}"
        return base

    if confirm.intent == stated_intent and confirm.intent != "UNRESOLVED":
        base["verdict"] = "CERTIFIED"
        if needs_ratification_confirm:
            base["reason"] = (
                "ratification-token trigger: stronger confirm pass verified stated CONFIRMED"
            )
        else:
            base["reason"] = (
                "stronger fresh confirm INTENT agrees with the contract after initial dispute"
            )
    elif certifying_pair(stated_intent, confirm.intent, candidate.contract):
        base["verdict"] = "CERTIFIED"
        base["reason"] = certifying_pair_reason(stated_intent, confirm.intent)
    elif (
        stated_intent == "CONFIRMED"
        and confirm.intent == "BOUNDED_EXPERIMENT"
        and not has_declared_budget(candidate.contract)
    ):
        base["reason"] = (
            "stated CONFIRMED, derived BOUNDED_EXPERIMENT without a declared budget; "
            "parks under the default rule"
        )
    elif confirm.intent == "UNRESOLVED":
        base["reason"] = "confirm derived UNRESOLVED; builder refused"
    else:
        base["reason"] = (
            f"fresh INTENT disputed: contract {stated_intent}, "
            f"linter {derived.intent}, confirm {confirm.intent}"
        )
    return base


def _scratch_dir(raw: str) -> Path:
    """Resolve and create an artifact directory. Symlinks are followed."""
    scratch = Path(raw).expanduser().resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    return scratch


def _exclusive_json(
    scratch: Path, prefix: str, payload: Mapping[str, Any]
) -> Path:
    encoded = json.dumps(payload, indent=2, sort_keys=False) + "\n"
    try:
        fd, name = tempfile.mkstemp(prefix=prefix, suffix=".json", dir=scratch)
        artifact = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        raise LintError(f"cannot write lint artifact in {scratch}: {exc}") from exc
    return artifact


def run(args: argparse.Namespace) -> int:
    read, spec = current_item(args)
    try:
        scratch = _scratch_dir(args.scratch)
    except OSError as exc:
        raise LintError(f"cannot create scratch directory {args.scratch}: {exc}") from exc
    text = spec["body_md"]
    candidate = spec_candidate(text, args.item)
    if args.at_chart:
        refusal = lint_contract_body(args.item, text)
        if refusal is not None:
            raise LintError(refusal)
    candidates = [candidate]
    rows = [args.item]
    structured = any(
        "adr" in candidate.contract or "follow_up" in candidate.contract
        for candidate in candidates
    )
    decisions: Path | None = None
    roadmaps: Path | None = None
    if structured:
        paths = _resolve_harness_paths()
        decisions = paths.decisions
        roadmaps = paths.roadmaps
    adr_origins = {
        candidate.row: resolve_adr_origin(
            candidate.contract, decisions=decisions, roadmaps=roadmaps
        )
        for candidate in candidates
    }
    source = _source_record(read, spec)

    reference_path = Path(args.enum_reference).expanduser().resolve()
    intent_drift_target, tag_drift_target = resolve_drift_targets(args.standard)
    intent_semantics, tag_semantics = load_contract_enums(
        reference_path,
        intent_drift_target=intent_drift_target,
        tag_drift_target=tag_drift_target,
    )
    agent_contract = _read_text(AGENT_PATH)
    try:
        citation_root = _load_harness_root().resolve(CONFIG_PATH).root
    except (LookupError, ValueError):
        citation_root = None  # No configured citation root grants no brief exemption.
    ratified_dependencies = ratified_brief_dependencies(candidates, citation_root)
    semantic_sources = {
        "intent": {"path": str(reference_path), "sha256": _sha256_text(intent_semantics)},
        "tag": {"path": str(reference_path), "sha256": _sha256_text(tag_semantics)},
        "classifier": {"path": str(AGENT_PATH), "sha256": _sha256_text(agent_contract)},
        "grammar": {
            path.name: _file_sha256(path) for path in (
                HERE.parent / "_lib" / "contract_grammar.py",
                HERE.parent / "_lib" / "origin_grammar.py",
                HERE.parent / "_lib" / "election_record.py",
                HERE.parent / "session-handoff" / "origin_write_rail.py",
                HERE.parent / "session-handoff" / "readiness_gate.py",
            )
        },
        "adr_origins": {
            "sha256": _adr_evidence_digest(
                {row: evidence.digest for row, evidence in adr_origins.items()}
            )
        },
        "ratified_briefs": {
            "sha256": _sha256_text(json.dumps(ratified_dependencies, sort_keys=True)),
            "files": ratified_dependencies,
        },
        "lint_source": {
            "path": str(LINT_SOURCE_PATH),
            "sha256": _file_sha256(LINT_SOURCE_PATH),
        },
        "drift": {
            "intent_target": str(intent_drift_target),
            "tag_target": str(tag_drift_target),
        },
    }

    ratified_rule = ratified_brief_rule()
    artifacts: list[dict[str, Any]] = []
    for candidate in candidates:
        adr_origin = adr_origins[candidate.row]
        prompt = build_prompt(
            candidate, intent_semantics, tag_semantics, agent_contract, adr_origin
        )
        artifact = lint_candidate(
            candidate, prompt, args, source, adr_origin,
            ratified_rule=ratified_rule, citation_root=citation_root,
        )
        if _source_record(*current_item(args)) != source:
            raise ItemLintRefusal("lint_item_spec_stale", "spec changed during classification")
        artifact["semantic_sources"] = semantic_sources
        _exclusive_json(scratch, f"lint-{candidate.row}.", artifact)
        artifacts.append(artifact)

    summary = {
        "schema_version": SCHEMA_VERSION,
        "source": source,
        "semantic_sources": semantic_sources,
        "ordered_candidates": rows,
        "rows": artifacts,
        "all_certified": all(item["verdict"] == "CERTIFIED" for item in artifacts),
    }
    summary_path = _exclusive_json(scratch, "lint-summary.", summary)
    print(summary_path)
    return 0


def outcome_has_persistence_or_user_visible(outcome: str) -> str | None:
    match = PERSISTENCE_OR_USER_VISIBLE_RE.search(outcome)
    return match.group(0) if match else None


def origin_has_verbatim_andrew_quote(origin: str) -> bool:
    """True when the canonical validator ``readiness_gate.check_origin``
    accepts the ORIGIN (verbatim for the configured person, structured-election or
    sharpen-transcript with their required fields and ref); AI-inferred and
    AI-invented origins never confirm."""
    return not _readiness_gate.check_origin(origin)


def check_chart_candidate(candidate: Candidate) -> str | None:
    """Return refusal reason if candidate fails chart-time contract lint, else None."""
    intent = candidate.contract.get("INTENT", "").strip().upper()
    if intent not in ("MECHANICAL", "CONFIRMED"):
        return None
    outcome = candidate.contract.get("OUTCOME", "")
    keyword = outcome_has_persistence_or_user_visible(outcome)
    if not keyword:
        return None
    origin = candidate.contract.get("ORIGIN", "")
    if origin_has_verbatim_andrew_quote(origin):
        return None
    return (
        f"{intent} row with persistence/user-visible outcome ({keyword!r}) requires "
        "a verbatim quote attributed to the configured person in ORIGIN; "
        "re-stamp BOUNDED_EXPERIMENT or UNRESOLVED, or add quote"
    )


def lint_contract_body(row_id: str, body_text: str) -> str | None:
    """Chart shape and value policy; absence is never a chart pass."""
    try:
        candidate = spec_candidate(body_text, row_id)
    except LintError as exc:
        return str(exc)
    violations = _contract_values.check_values(row_id, candidate.contract)
    if violations:
        return "; ".join(violations)
    return check_chart_candidate(candidate)


def run_body_file(args: argparse.Namespace) -> int:
    try:
        text = Path(args.body_file).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        print(f"lint_body_unreadable {args.row}: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2
    if not any(line.strip() == "contract: v3" for line in text.splitlines()):
        print(f"{args.row}: refused: contract_block_missing {args.row}", file=sys.stderr)
        return 1
    result = lint_item_text(args.row, text)
    print(result.tier_line)
    if result.refusal is not None:
        print(f"{args.row}: refused: {result.refusal}", file=sys.stderr)
        return 1
    print(f"chart contract lint: OK ({args.row})")
    return 0


_DESIGN_BLOCK: Any = None


def _design_block_module() -> Any:
    """design_block.py, the DESIGN: block rule; loaded on first use by --at-chart."""
    global _DESIGN_BLOCK
    if _DESIGN_BLOCK is None:
        path = HERE / "design_block.py"
        try:
            spec = importlib.util.spec_from_file_location("orchestrate_design_block", path)
            if spec is None or spec.loader is None:
                raise LintError(f"cannot load {path}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
        except LintError:
            raise
        except Exception as exc:
            raise LintError(f"cannot load {path}: {exc}") from exc
        _DESIGN_BLOCK = module
    return _DESIGN_BLOCK


_DESIGN_TIER: Any = None


def _design_tier_module() -> Any:
    """design_tier.py, the design tier rule; loaded on first use by --at-chart."""
    global _DESIGN_TIER
    if _DESIGN_TIER is None:
        path = HERE / "design_tier.py"
        try:
            spec = importlib.util.spec_from_file_location("orchestrate_design_tier", path)
            if spec is None or spec.loader is None:
                raise LintError(f"cannot load {path}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
        except LintError:
            raise
        except Exception as exc:
            raise LintError(f"cannot load {path}: {exc}") from exc
        _DESIGN_TIER = module
    return _DESIGN_TIER




# --- --item: lint a ledger item's current spec --------------------------------
#
# A ledger item may carry a chart contract. Check its provenance before the
# design checks; legacy specs without a contract keep their no-contract pass.
# Neither item nor body-file mode runs the classifier.
#
# Grammar:
#   pre_seat_lint.py --item ID [--db PATH] [--spec-event N] [--scratch DIR]
# --at-chart requires a contract; --classify runs fresh certification instead of
# deterministic lint. ID must fullmatch ITEM_ID_RE before any lookup or artifact
# path is built. The ledger is opened read-only; one explicit
# BEGIN/ROLLBACK snapshot resolves rm-<ID> then <ID> and reads item.spec events.
# A fresh read must resolve the same item and newest event.
#
# Scratch is a human record, not authority. The shared scratch helper follows
# symlinks and creates parents. tempfile.mkstemp exclusively creates one
# lint-item-<ID>.e<event>.<random>.json; item mode never reads, replaces, renames
# or removes any entry. Any creation/write OSError is lint_item_artifact_unwritable.

ITEM_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SPEC_EVENT_RE = re.compile(r"[1-9][0-9]{0,17}")
ITEM_ARTIFACT_PREFIX = "lint-item-"
ITEM_SOURCE_KIND = "ledger-item"
ITEM_CONTRACT_LINE = "contract: n/a (ledger spec)"
SPEC_KIND = "item.spec"
ITEM_FLAGS = frozenset({"item", "db", "spec_event", "scratch"})  # parser dests --item takes


class ItemLintRefusal(Exception):
    """A fail-closed `--item` input: one named stderr line, exit 2."""

    def __init__(self, name: str, detail: str, field_name: str | None = None) -> None:
        self.name = name
        self.detail = " ".join(str(detail).split())
        self.field_name = field_name
        super().__init__(name)

    def line(self) -> str:
        head = self.name if self.field_name is None else f"{self.name} {self.field_name}"
        return f"{head}: {self.detail}"


_ROW_ITEM: Any = None


def _row_item_module() -> Any:
    """scripts/row_item.py, loaded by path: its `current_spec` and
    `render_row_lines` are the ones dispatch renders with. Loading it puts the
    repository's skills/_lib first on sys.path, where `ledger` is imported."""
    global _ROW_ITEM
    if _ROW_ITEM is None:
        path = REPO_ROOT / "scripts" / "row_item.py"
        try:
            spec = importlib.util.spec_from_file_location("pre_seat_lint_row_item", path)
            if spec is None or spec.loader is None:
                raise LintError(f"cannot load {path}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
        except LintError:
            raise
        except Exception as exc:
            raise LintError(f"cannot load {path}: {exc}") from exc
        _ROW_ITEM = module
    return _ROW_ITEM


@dataclass(frozen=True)
class ItemSnapshot:
    """What one read transaction saw: the resolved item and its spec events."""

    item_id: str | None
    specs: tuple[Any, ...]


def _snapshot_item(lg: Any, row_id: str) -> ItemSnapshot:
    """Inside the caller's read transaction: `rm-<ID>`, then `<ID>`, and the
    found item's `item.spec` events, oldest first."""
    for candidate in (f"rm-{row_id}", row_id):
        if lg.item(candidate) is not None:
            return ItemSnapshot(candidate, tuple(lg.events(item_id=candidate, kind=SPEC_KIND)))
    return ItemSnapshot(None, ())


def _read_snapshot(lg: Any, row_id: str) -> ItemSnapshot:
    """`_snapshot_item` inside one explicit read transaction. The connection is
    autocommit, so BEGIN/ROLLBACK pins the id resolution and the spec events to
    one snapshot."""
    conn = lg._conn  # the store exposes no read-transaction API
    conn.execute("BEGIN")
    try:
        return _snapshot_item(lg, row_id)
    finally:
        conn.execute("ROLLBACK")


def _fresh_read(lg: Any, row_id: str) -> ItemSnapshot:
    """The second, unpinned read after the linted snapshot is rolled back: the
    id resolved again (`rm-<ID>`, then `<ID>`) with its spec events."""
    return _read_snapshot(lg, row_id)


def _newest_event_id(snapshot: ItemSnapshot) -> int | None:
    return max(event.id for event in snapshot.specs) if snapshot.specs else None


@dataclass(frozen=True)
class ItemRead:
    item_id: str
    db: str
    event: Any  # the newest item.spec event of the snapshot
    fresh_item_id: str | None  # what the fresh read resolved the id to
    fresh_event_id: int | None  # that item's newest item.spec event id


def _read_item(row_id: str, db: str) -> ItemRead:
    """One read-only snapshot, then the fresh read; never a writable open."""
    _row_item_module()  # puts the repository's ledger package on sys.path
    import warnings

    try:
        from ledger.store import open_ledger_readonly

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            lg_cm = open_ledger_readonly(db)
        with lg_cm as lg:
            snapshot = _read_snapshot(lg, row_id)
            fresh = (
                _fresh_read(lg, row_id)
                if snapshot.item_id is not None and snapshot.specs
                else None
            )
            resolved = str(lg.path)
    except Exception as exc:  # missing, unmigrated, locked or unsafe path
        raise ItemLintRefusal(
            "lint_item_ledger_unreadable", f"{db}: {type(exc).__name__}: {exc}"
        ) from None
    if snapshot.item_id is None:
        raise ItemLintRefusal("lint_item_absent", f"no item rm-{row_id} or {row_id} in {resolved}")
    if not snapshot.specs:
        raise ItemLintRefusal("lint_item_no_spec", f"{snapshot.item_id} has no {SPEC_KIND} event")
    newest = max(snapshot.specs, key=lambda event: event.id)
    if fresh is None:  # unreachable: the fresh read runs whenever specs exist
        raise LintError(f"{snapshot.item_id}: no fresh read")
    return ItemRead(
        snapshot.item_id, resolved, newest, fresh.item_id, _newest_event_id(fresh)
    )


def _item_spec(item_id: str, event: Any) -> dict[str, Any]:
    """row_item's `current_spec` on the one event linted, its refusals renamed."""
    row_item = _row_item_module()
    projection = argparse.Namespace(
        item=item_id,
        events=[{"id": event.id, "kind": event.kind, "payload": event.payload}],
    )
    try:
        return row_item.current_spec(projection)
    except row_item.Refusal as refusal:
        if refusal.name == "row_item_no_spec":
            raise ItemLintRefusal("lint_item_no_spec", f"{item_id} has no {SPEC_KIND} event") from None
        if refusal.name == "row_item_spec_unreadable":
            field_name = refusal.args_[-1] if refusal.args_ else "-"
            raise ItemLintRefusal(
                "lint_item_spec_unreadable",
                f"{item_id} spec event {event.id}",
                field_name=field_name,
            ) from None
        raise LintError(refusal.line()) from None


class ItemLintResult(NamedTuple):
    tier_line: str
    refusal: str | None


def lint_item_text(row_id: str, text: str) -> ItemLintResult:
    """The DESIGN-block and DESIGN-TIER checks on rendered row lines, in the
    order dispatch's rules apply: `design_refusal`, then `unknown_part_refusal`
    (every row, trigger or not), then `design_tier.assess`. The first refusal
    is the verdict; the tier line is reported either way."""
    block = _design_block_module()
    tier_module = _design_tier_module()
    try:
        refusal = (
            lint_contract_body(row_id, text)
            if any(line.strip() == "contract: v3" for line in text.splitlines())
            else None
        )
        if refusal is None:
            refusal = block.design_refusal(row_id, text=text)
        if refusal is None:
            refusal = block.unknown_part_refusal(text)
    except block.DesignBlockError as exc:
        raise LintError(str(exc)) from exc
    try:
        tier_line = tier_module.assess(row_id, text=text).line()
    except tier_module.Refused as tier_refusal:
        tier_line = f"design tier {row_id}: refused"
        if refusal is None:
            refusal = str(tier_refusal)
    except tier_module.DesignTierError as exc:
        raise LintError(str(exc)) from exc
    return ItemLintResult(tier_line, refusal)


def _write_item_artifact(
    raw_scratch: str, row_id: str, event_id: int, payload: Mapping[str, Any]
) -> Path:
    """Create one exclusive human-readable record; never consult existing entries."""
    try:
        scratch = _scratch_dir(raw_scratch)
        encoded = json.dumps(payload, indent=2, sort_keys=False) + "\n"
        fd, name = tempfile.mkstemp(
            prefix=f"{ITEM_ARTIFACT_PREFIX}{row_id}.e{event_id}.",
            suffix=".json",
            dir=scratch,
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        return Path(name)
    except OSError as exc:
        raise ItemLintRefusal(
            "lint_item_artifact_unwritable",
            f"{raw_scratch}: {type(exc).__name__}: {exc}",
        ) from None


def current_item(args: argparse.Namespace) -> tuple[ItemRead, dict[str, Any]]:
    row_id = args.item
    if ITEM_ID_RE.fullmatch(row_id) is None:
        raise ItemLintRefusal(
            "lint_item_bad_id", f"{row_id!r} is not [A-Za-z0-9][A-Za-z0-9._-]*"
        )
    db = args.db if args.db is not None else os.environ.get("LEDGER_DB", "")
    if not db:
        raise ItemLintRefusal("lint_item_ledger_unconfigured", "no --db and no LEDGER_DB")
    if args.spec_event is not None and SPEC_EVENT_RE.fullmatch(args.spec_event) is None:
        raise ItemLintRefusal("lint_item_spec_stale", "--spec-event takes a positive event id")
    read = _read_item(row_id, db)
    event_id = read.event.id
    if args.spec_event is not None and int(args.spec_event) != event_id:
        raise ItemLintRefusal(
            "lint_item_spec_stale",
            f"{read.item_id}: --spec-event {args.spec_event} is not the newest "
            f"{SPEC_KIND} event ({event_id})",
        )
    if read.fresh_item_id != read.item_id:
        raise ItemLintRefusal(
            "lint_item_spec_stale",
            f"{read.item_id}: linted {SPEC_KIND} event {event_id}, {row_id} now resolves "
            f"to {read.fresh_item_id} ({SPEC_KIND} event {read.fresh_event_id})",
        )
    if read.fresh_event_id != event_id:
        raise ItemLintRefusal(
            "lint_item_spec_stale",
            f"{read.item_id}: linted {SPEC_KIND} event {event_id}, the ledger now holds "
            f"{read.fresh_event_id}",
        )
    spec = _item_spec(read.item_id, read.event)
    return read, spec


def run_item(args: argparse.Namespace) -> int:
    row_id = args.item
    read, spec = current_item(args)
    event_id = read.event.id
    if args.at_chart:
        refusal = lint_contract_body(row_id, spec["body_md"])
        if refusal is not None:
            print(f"{row_id}: refused: {refusal}", file=sys.stderr)
            return 1
    rendered = _row_item_module().render_row_lines(read.item_id, spec)
    result = lint_item_text(row_id, rendered)
    contract_line = "contract: v3 (ledger spec)" if args.at_chart else ITEM_CONTRACT_LINE
    if args.scratch is not None:
        content_hash = read.event.payload.get("content_hash")
        _write_item_artifact(
            args.scratch,
            row_id,
            event_id,
            {
                "schema_version": SCHEMA_VERSION,
                "source": {
                    "kind": ITEM_SOURCE_KIND,
                    "item_id": read.item_id,
                    "db": read.db,
                    "spec_version": spec["version"],
                    "spec_event_id": event_id,
                    "content_hash": content_hash if isinstance(content_hash, str) else None,
                },
                "row": row_id,
                "contract": contract_line,
                "verdict": "refused" if result.refusal is not None else "pass",
                "refusal": result.refusal,
                "tier_line": result.tier_line,
            },
        )
    print(result.tier_line)
    print(contract_line)
    if result.refusal is not None:
        print(f"{row_id}: refused: {result.refusal}", file=sys.stderr)
        return 1
    print(
        f"item lint: OK ({read.item_id} spec version {spec['version']}, "
        f"{SPEC_KIND} event {event_id})"
    )
    return 0


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--classify", action="store_true", help="fresh classifier certification of --item")
    result.add_argument("--scratch", help="artifact directory")
    result.add_argument("--body-file", metavar="PATH", help="lint a chart body before filing")
    result.add_argument("--row", metavar="ID", help="row id for --body-file")
    result.add_argument(
        "--item",
        metavar="ID",
        help="lint a ledger item's current contract and design checks",
    )
    result.add_argument(
        "--db",
        metavar="PATH",
        help="ledger database for --item (default: $LEDGER_DB); opened read-only",
    )
    result.add_argument(
        "--spec-event",
        metavar="N",
        help="--item only: refuse unless N is the item's newest item.spec event id",
    )
    result.add_argument("--at-chart", action="store_true", help="require a contract in --item mode")
    result.add_argument("--standard", help="delegation-loop standard path (drift-check target only)")
    result.add_argument(
        "--enum-reference",
        default=str(CONTRACT_ENUMS_PATH),
        help="path to the canonical contract enums reference",
    )
    result.add_argument("--harness", choices=("claude",), default="claude")
    result.add_argument("--model", default="haiku", help="initial lint model")
    result.add_argument("--confirm-model", default="claude-sonnet-5-5")
    result.add_argument(
        "--linter-command",
        help="closed-input command receiving the prompt on stdin (fixture/adapter seam)",
    )
    result.add_argument(
        "--confirm-command",
        help=(
            "confirm command receiving the prompt on stdin, followed by the "
            "recorded rule on ratified briefs when its source can be read"
        ),
    )
    result.add_argument("--timeout", type=int, default=600)
    result.add_argument(
        "--fresh",
        action="store_true",
        help="accepted for compatibility; every run lints again",
    )
    return result


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = parser()
    args = p.parse_args(argv)
    if args.body_file is not None:
        if args.row is None or ITEM_ID_RE.fullmatch(args.row) is None:
            p.error("--body-file requires --row ID")
        given = parser()
        for action in given._actions:
            action.default = argparse.SUPPRESS
        explicit = vars(given.parse_args(argv))
        clash = [action.option_strings[0] for action in given._actions
                 if action.dest in explicit and action.dest not in {"body_file", "row"}]
        if clash:
            p.error(f"--body-file is exclusive with {', '.join(clash)}")
        return args
    if args.row is not None:
        p.error("--row requires --body-file")
    if args.item is not None:
        given = parser()
        for action in given._actions:
            action.default = argparse.SUPPRESS
        explicit = vars(given.parse_args(argv))
        clash = [
            action.option_strings[0]
            for action in given._actions
            if action.dest in explicit and action.dest not in (
                ITEM_FLAGS | {"at_chart", "classify"} |
                ({"standard", "enum_reference", "harness", "model", "confirm_model",
                  "linter_command", "confirm_command", "timeout", "fresh"} if args.classify else set())
            )
        ]
        if clash:
            p.error(f"--item is exclusive with {', '.join(clash)}")
        if args.spec_event is not None and SPEC_EVENT_RE.fullmatch(args.spec_event) is None:
            p.error("--spec-event takes a positive event id")
        return args
    p.error("--item ID or --body-file PATH is required; SoT/Queue sources are retired")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.body_file is not None:
        return run_body_file(args)
    if args.item is not None and not args.classify:
        try:
            return run_item(args)
        except ItemLintRefusal as refusal:
            print(refusal.line(), file=sys.stderr)
            return 2
    if args.classify and args.scratch is None:
        raise LintError("--classify requires --scratch")
    if args.timeout <= 0:
        raise LintError("timeout must be positive")
    if args.confirm_command is None and args.linter_command is not None:
        args.confirm_command = args.linter_command
    try:
        return run(args)
    except ItemLintRefusal as refusal:
        print(refusal.line(), file=sys.stderr)
        return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except LintError as exc:
        print(f"pre_seat_lint: {exc}", file=sys.stderr)
        raise SystemExit(2)
