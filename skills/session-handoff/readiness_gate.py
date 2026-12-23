#!/usr/bin/env python3
"""Readiness for the sole row-bound contract in a current ledger spec.

``check(spec_text, row_id)`` stays pure for triage, including historical
table-containing ticket-board specs and table-free specs. Shared contract_grammar
selects exactly one marker and its row heading before the five checks:

1. A confirming ORIGIN with the configured person and a dated/ratified source.
2. No BLOCKING question; DEFAULTABLE questions state an affirmative default.
3. No literal SHARPEN-class question.
4. No sensitive KEYWORDS anywhere in the spec; ledger CLI also scans title
   and acceptance. Historical GOAL prose is not chart GOAL-class policy.
5. Backticked OUTCOME commands pass bash -n, never execute.

CLI: ``readiness_gate.py check --item ID [--db PATH] [--spec-event N]``.
It reuses item lint's read-only newest-event resolution and stale checks.
Missing/unreadable/ambiguous input is NOT-READY; no notes or markdown fallback.
The Queue-cell helpers remain solely for existing ticket-board transcription callers,
loaded lazily and never used by readiness admission.

Historical parser review notes:

Convergence assessment (D10, PR #241 review round 3 — the coordinator's
own prompt, transcribed here verbatim in spirit): three consecutive
review rounds found materially new categories of adversarial-input bypass
in this module's text parsing. Round 3's six fixes (real calendar-date
validation via `datetime.date`, negation-immune `RATIFIED` matching, the
full five-field structured-election/sharpen-transcript grammar, colon-
anchored + exact-token QUESTIONS parsing, backslash-PARITY pipe splitting,
and Queue-table-BOUND row lookup with duplicate detection) are genuinely
more structural fixes, not more targeted patches — each replaces an ad hoc
regex heuristic with a real, deterministic algorithm (a real date parser;
a real backslash-run parity count; a real bounded table scan) that closes
its WHOLE bug class, not just the specific crafted string that surfaced
it. That is path (a) where a clean, bounded, fully-deterministic fix
existed, and it was taken.

Past this round, the honest assessment is path (b): this module stays a
deterministic, pure-function lint with a declared scope, and the rest is for
the reader —

  1. **The QUESTIONS "affirmative default" check reads a finite, disclosed
     word list** (`_AFTER_DEFAULT_NEGATION_WORDS`/
     `_BEFORE_DEFAULT_NEGATION_WORDS`). Reading the sentence for its meaning
     is the reader's part: an LLM call is a materially different module shape
     from a pure-function, no-live-call module (this row's own design mandate).
  2. **The five-field record's `description`/`question` fields are validated
     for SHAPE** (non-empty, matching `origin_write_rail.py`'s own precedent
     rigor): this module confirms the record is well-FORMED, and the reader
     confirms that it is true.
  3. **Queue-table detection reads markdown structure.** Wave-registry
     boundary parsing is out of this module's declared scope (D9).
  4. **QUESTIONS: every bare `Qn`-looking token anywhere in the text must open
     a well-formed, colon-terminated entry.** A real, legitimate
     row (`wave-current.md:8889`, BO9) embeds a bare `·` INSIDE one
     question's own clause (a three-option `(A)/(B)/(C)` enumeration)
     before the next `Qn(` marker, so a naive "every `·`-segment must itself
     open a `Qn(...)`" parse would reject this real content.

Why declare rather than keep chasing: this module's real job (per its own
brief) is a MECHANICAL HINT a triage seat or ROLL pre-spawn print reads
before treating a row as headless-ready — over text a CHART session
(itself gated on the configured person's own ratified words, per the ORIGIN rule this
module enforces) writes, not a hardened boundary against a deliberately
adversarial actor. The one plausible future exception is BX5's not-yet-
built triage seat, which will eventually draft contract-block text
FROM raw external ticket input (ticket comments) — but even there, an AI
intermediary drafts the actual field values during its own interview
process; the adversarial-input surface is one hop removed, not raw
pass-through. If that design later needs this gate hardened against
genuinely adversarial text, that is a new, explicit charter for that row
to state — not something to keep backfilling silently here, indefinitely,
one crafted string at a time.

**Round 4 update (D10 revised):** a fourth review round disputed part of
this framing with a REAL-usage argument, not an adversarial one — "the
default remains undecided" / "default TBD" are plausible CHART-authored
wording, a genuine false-positive risk under this module's own stated
threat model (a mechanical hint over the configured person/CHART-authored text), not
scope creep. That argument was accepted and fixed (the affirmative-
default word list was broadened and its bridging-connector lookahead
deepened), along with four more MAJOR findings, all genuinely structural:
clause-scoped, multi-word-and-underscore-aware `RATIFIED` negation
detection (`_clause_span_around`/`_clause_negates_ratification`, replacing
the narrower single-preceding-word check); the five-field record's
`description`/`question` fields now require their documented labeled-quote
shape, not mere non-emptiness; `_classify_type_token` now rejects a
continuation carrying the OPPOSITE type token as a conflicting second
classification; `find_contract_block` now applies the SAME ambiguity rule
`find_row_cells` already had (collect every candidate, raise on zero or
more than one) instead of silently taking the first match. The four
descriptions above hold after round 4, which made checks 1 and 2 more
thorough within their own terms.

**This is the declared final round (the coordinator's explicit direction,
round 4's close): five rounds (one build, four review-and-fix) is the
budget for an MC-2 mechanical-hint module.** Any further review pass that
finds something new is handled per this SAME D10 framework — fixed if it
is a genuine real-usage risk under this module's stated threat model
(a plausible CHART-authored phrasing or a real SoT shape misparsed),
declared and documented as residual if it requires deliberately
adversarial crafted input to trigger — but does not, on its own, license
reopening this module for a further round without an explicit new
directive to do so.

Path vocabulary (CS4, D1): `<roadmaps>`, `<standards>`, `<decisions>` are
`harness_root`'s subkeys (`skills/_lib/harness_root.py` — env `HARNESS_ROOT`
> `config.json`'s `harness_root` > the resolver's default), resolved for this
skill by `harness_paths.py`; the bare names are `config.json`'s own keys.
"""

from __future__ import annotations

import datetime
import importlib.util
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

def _table_reader():
    """Legacy ticket-board transcription only; readiness never reads Queue cells."""
    spec = importlib.util.spec_from_file_location(
        "session_handoff_sot_rows",
        Path(__file__).resolve().parent.parent / "_lib" / "sot_rows.py",
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module

_contract_name = "contract_grammar"
_contract_grammar = sys.modules.get(_contract_name)
if _contract_grammar is None:
    _contract_spec = importlib.util.spec_from_file_location(
        _contract_name,
        Path(__file__).resolve().parent.parent / "_lib" / "contract_grammar.py",
    )
    _contract_grammar = importlib.util.module_from_spec(_contract_spec)
    sys.modules[_contract_name] = _contract_grammar
    _contract_spec.loader.exec_module(_contract_grammar)

_origin_person = sys.modules.get("origin_person")
if _origin_person is None:
    _person_spec = importlib.util.spec_from_file_location(
        "origin_person", Path(__file__).resolve().parent.parent / "_lib" / "origin_person.py"
    )
    _origin_person = importlib.util.module_from_spec(_person_spec)
    sys.modules[_person_spec.name] = _origin_person
    _person_spec.loader.exec_module(_origin_person)
_ORIGIN_PERSON, _ORIGIN_PERSON_REFUSAL = _origin_person.read_origin_person()

# ---------------------------------------------------------------------------
# Condition 4's maintained keyword list — printed in EVERY verdict, pass or
# fail, per the brief's own wording ("a maintained list constant printed in
# every verdict"). must-do 8's KEEP set (secrets · launchd wrappers/plists ·
# force-push/history rewrites · credential/password/keychain surfaces ·
# irreversible production migrations).
# ---------------------------------------------------------------------------

KEYWORDS: tuple[str, ...] = (
    "secret",
    "launchd",
    "plist",
    "wrapper",
    "force-push",
    "history rewrite",
    "production migration",
    "credential",
    "password",
    "keychain",
)


class SotParseError(ValueError):
    """The wave-SoT text does not carry a well-formed Queue-table row or
    `contract: v3` block for the requested row id — raised by the two parse
    seams (`find_row_cells`, `find_contract_block`) and caught internally by
    `check()`, which is total and never raises."""


@dataclass(frozen=True)
class Verdict:
    """READY iff `reasons` is empty. `reasons` names every failing
    condition, one string per reason — never collapsed into a bare
    NOT-READY, the same shape `draft_review_gate.py`'s `violations` list
    and `origin_write_rail.py`'s take."""

    ready: bool
    reasons: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Parsing — the Queue-table row (Item + Constraints/gate cells)
# ---------------------------------------------------------------------------

def _split_table_row(line: str) -> list[str]:
    """Compatibility seam over the shared backslash-parity grammar."""
    return _table_reader().split_table_row(line)


# ---------------------------------------------------------------------------
# Binding row lookup to the ACTUAL Queue table (round 3, PR #241 second-family
# review): the round-2 fix scanned every `|`-prefixed line in the whole
# file for a matching row id, which a decoy row placed anywhere (even
# outside any real table, or inside an unrelated one) could still satisfy.
# ---------------------------------------------------------------------------

def _iter_queue_table_bodies(sot_text: str) -> list[list[str]]:
    """Return every body recognized by the shared Queue-table grammar."""
    return list(_table_reader().iter_queue_table_bodies(sot_text))


def find_row_cells(sot_text: str, row_id: str) -> tuple[str, str]:
    """Return `(item_cell, constraints_cell)` for `row_id`'s own Queue-table
    row. Six fixed columns (`# | Item | Who | Size | Source | Constraints /
    gate`), matched positionally, not by header text within the row — but
    the ROW ITSELF must live inside a real Queue-shaped table's body
    (`_iter_queue_table_bodies`), never merely somewhere in the file that
    happens to start with `|` and carry the right id in the right cell
    (D9, PR #241 second-family review round 3: a decoy row placed before the real
    Queue table could otherwise hijack the verdict).

    A candidate line must split to EXACTLY 8 cells (`'' | # | Item | Who |
    Size | Source | Constraints/gate | ''`) to be accepted — not merely
    `>= 8` (D6): a genuinely extra unescaped `|` shifts every later column
    one position to the right, so a loose `>= 8` check would silently read
    the WRONG cell as "Constraints/gate" instead of catching the malformed
    row. If MORE THAN ONE well-formed 8-cell row matches `row_id` across
    EVERY Queue-shaped table found anywhere in the text — whether two rows
    in the same table or one row in each of two different tables (a stale
    id reused across waves, or a planted duplicate) — this raises rather
    than silently preferring whichever came first (D9: an ambiguity this
    module cannot resolve from parsing alone must never be resolved by
    guessing)."""
    matches: list[tuple[str, str]] = []
    for body in _iter_queue_table_bodies(sot_text):
        for line in body:
            cells = _split_table_row(line.strip())
            if len(cells) != 8 or cells[1] != row_id:
                continue
            matches.append((cells[2], cells[6]))
    if not matches:
        raise SotParseError(
            f"no well-formed (exactly 8-cell) Queue-table row found for "
            f"row id {row_id!r} inside any real Queue-shaped table"
        )
    if len(matches) > 1:
        raise SotParseError(
            f"ambiguous: {len(matches)} well-formed Queue-table rows found "
            f"for row id {row_id!r} across the file's Queue-shaped tables "
            f"— cannot resolve which one is authoritative without deeper "
            f"wave-boundary parsing (D9, out of this module's scope)"
        )
    return matches[0]


# ---------------------------------------------------------------------------
# Parsing — the `contract: v3` block
# ---------------------------------------------------------------------------




def find_contract_block(spec_text: str, row_id: str) -> dict[str, str]:
    """Select the sole row-bound contract, including in table-free specs."""
    try:
        _, block = _contract_grammar.select_contract(spec_text, row_id)
    except _contract_grammar.ContractShapeError as exc:
        raise SotParseError(f"row {row_id}: {exc}") from exc
    return block


# ---------------------------------------------------------------------------
# Condition 1 — ORIGIN
# ---------------------------------------------------------------------------


#: A real quoted span of the configured person's own words — the verbatim form requires at
#: least one of these (PR #241 second-family review): a value that merely opens
#: with the verbatim form and then carries a date, with no `"..."` anywhere, is
#: not a real quote and must fail, never pass on the date alone.
_QUOTE_SPAN_RE = re.compile(r'"[^"]+"')

#: Digit-shaped `YYYY-MM-DD` spans — a SHAPE match only. Real-calendar
#: validity is checked separately (`_is_real_calendar_date`) — round 3, PR
#: #241 second-family review: `2026-02-30` and `2026-99-99` are shape-valid but
#: not real dates, and the round-2 fix accepted any digit-shape match.
_DATE_SHAPE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")

#: The five recognized ORIGIN leading forms (`delegation-loop.md` § v3,
#: *ORIGIN forms* — five spellings; `chart-wave/SKILL.md`'s own copy is
#: stale at four, missing `sharpen-transcript`, added 2026-08-19 — D5, PR
#: body). Anchored at the START of the (stripped) value only — a form
#: token appearing anywhere else in the string (inside another clause's
#: prose, or fabricated wrapper text) never counts (PR #241 second-family review:
#: the old check matched `"structured-election(" in value` as a bare
#: substring anywhere). The instrument/leading paren content is required
#: to be NON-EMPTY (`\([^)]+\)`, not `\([^)]*\)`) — round 3, second-family review:
#: `structured-election()` (empty parens) must not even reach the
#: five-field grammar check.
_LEADING_VERBATIM_RE = re.compile(rf"^verbatim-{re.escape(_ORIGIN_PERSON)}\b") if _ORIGIN_PERSON else None
_LEADING_STRUCTURED_ELECTION_RE = re.compile(r"^structured-election\(([^)]+)\)\s*(?:—|–|-)\s*")
_LEADING_SHARPEN_TRANSCRIPT_RE = re.compile(r"^sharpen-transcript\s*(?:—|–|-)?\s*")
_LEADING_AI_INFERRED_RE = re.compile(r"^AI-inferred\(")
_LEADING_AI_INVENTED_RE = re.compile(r"^AI-invented\b")

#: The five `·`-delimited fields a `structured-election(...)`/
#: `sharpen-transcript` record carries after its own leading form+dash
#: (`delegation-loop.md` § v3): `elected "<label>" · description
#: "<text>" · question "<text>" · <date> · rejected:
#: <text>`. Mirrors `origin_write_rail.py`'s `_is_conforming_election_record`
#: (the proven precedent for this record's grammar) but goes two steps
#: further: (1) the date field is validated as a REAL calendar date, not
#: just `YYYY-MM-DD`-shaped digits (round 3), and (2) the `description`/
#: `question` fields require the documented LABELED-QUOTE shape
#: (`description "<text>"` / `question "<text>"`), not merely non-empty
#: text — round 4, PR #241 second-family review: `structured-election(x) —
#: elected "x" · garbage · garbage · 2026-09-02 · rejected: y` passed
#: round 3's non-emptiness-only check on the middle two fields. The second-family
#: reviewer agreed semantic truth-checking of the CONTENT can reasonably stay out
#: of scope — this only requires the right labeled shape to be present.
_ELECTED_FIELD_RE = re.compile(r'^elected\s+".+"\s*$')
_DESCRIPTION_FIELD_RE = re.compile(r'^description\s+".+?"')
_QUESTION_FIELD_RE = re.compile(r'^question\s+".+?"')
_REJECTED_FIELD_RE = re.compile(r"^rejected\s*:\s*\S", re.IGNORECASE)

#: A whole-word negation (`NOT`/`NEVER`) ANYWHERE inside the local clause a
#: `RATIFIED` occurrence sits in poisons that clause's ratification claim —
#: round 4, PR #241 second-family review: round 3's check only looked at the
#: single immediately-preceding word, missing natural multi-word phrasings
#: ("NOT YET RATIFIED") and separated ones ("NOT RATIFIED as of <date>").
#: The `(?<![A-Za-z0-9_])`/`(?![A-Za-z0-9_])` boundaries (not `\b`) treat
#: underscore as a non-word boundary too, so this never matches inside a
#: longer identifier.
_NEGATION_WORD_RE = re.compile(r"(?<![A-Za-z0-9_])(?:NOT|NEVER)(?![A-Za-z0-9_])", re.IGNORECASE)

#: `UN`/`DE`/`NOT`/`NEVER` directly ATTACHED to `RATIFIED` with zero or one
#: separator character (`-` or `_`) — `UNRATIFIED`, `UN-RATIFIED`,
#: `UN_RATIFIED`, `DE-RATIFIED`, `NOT_RATIFIED` — round 4: round 3 only
#: checked a bare hyphen or letter immediately before the match, missing
#: the underscore-joined form; `NOT`/`NEVER` are included here too because
#: an underscore-joined `NOT_RATIFIED` reads as ONE attached token (the
#: underscore never breaking it into two separate words), the same shape
#: as `UN-RATIFIED` — `_NEGATION_WORD_RE` below separately and
#: independently catches the genuinely space-separated, multi-word English
#: phrasings (`NOT RATIFIED`, `NOT YET RATIFIED`).
_ATTACHED_NEGATION_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:UN|DE|NOT|NEVER)[-_]?RATIFIED", re.IGNORECASE
)

#: Clause-boundary markers real ORIGIN values use to delimit one
#: reference/record from the next: a parenthetical group, or the ` + `/
#: ` · ` separators compound values join independent clauses with.
_CLAUSE_BOUNDARY_MARKERS = ("(", ")", " + ", " · ")


def _is_real_calendar_date(date_str: str) -> bool:
    """True iff `date_str` is BOTH `YYYY-MM-DD`-shaped AND a real calendar
    date — `datetime.date(y, m, d)` construction is the actual date
    parser (never a second layer of digit-shape regex), so `2026-02-30`
    (February has no 30th) and `2026-99-99` (no such month) both fail here
    even though `_DATE_SHAPE_RE` matches their shape (round 3, PR #241
    second-family review)."""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", date_str.strip())
    if not m:
        return False
    year, month, day = (int(g) for g in m.groups())
    try:
        datetime.date(year, month, day)
    except ValueError:
        return False
    return True


def _find_real_dates(text: str) -> list[str]:
    """Every `YYYY-MM-DD`-shaped substring in `text` that is ALSO a real
    calendar date."""
    return [d for d in _DATE_SHAPE_RE.findall(text) if _is_real_calendar_date(d)]


def _clause_span_around(value: str, index: int) -> tuple[int, int]:
    """The `(start, end)` span of the local "reference clause" containing
    `index` — bounded by the NEAREST enclosing clause-boundary marker on
    each side (`_CLAUSE_BOUNDARY_MARKERS`: a parenthetical, or a ` + `/
    ` · ` separator), or by the string's own start/end when no marker is
    closer. Round 4, PR #241 second-family review ("parse the reference clause
    more structurally"): rather than a fixed-width text window or a
    single-preceding-word check, this scopes negation detection to the
    same self-contained clause a RATIFIED mention and any nearby date
    actually sit in — the unit real compound ORIGIN values are already
    written in."""
    start = 0
    for marker in _CLAUSE_BOUNDARY_MARKERS:
        pos = value.rfind(marker, 0, index)
        if pos != -1:
            start = max(start, pos + len(marker))
    end = len(value)
    for marker in _CLAUSE_BOUNDARY_MARKERS:
        pos = value.find(marker, index)
        if pos != -1:
            end = min(end, pos)
    return start, end


def _clause_negates_ratification(clause: str) -> bool:
    """True iff `clause` carries a whole-word negation (`_NEGATION_WORD_RE`
    — catches multi-word and separated phrasings like `NOT YET RATIFIED`
    and `NOT RATIFIED as of <date>`) or an attached negated-compound
    `RATIFIED` mention (`_ATTACHED_NEGATION_PREFIX_RE` — catches
    `UNRATIFIED`/`UN-RATIFIED`/`UN_RATIFIED`/`DE-RATIFIED`) anywhere
    within it."""
    return bool(_NEGATION_WORD_RE.search(clause)) or bool(_ATTACHED_NEGATION_PREFIX_RE.search(clause))


def _has_ratified_or_dated_ref(value: str) -> bool:
    """A ref that names a RATIFIED brief or a dated source from the configured person.

    First pass: every case-insensitive `RATIFIED` occurrence whose own
    LOCAL CLAUSE (`_clause_span_around`) does NOT negate the ratification
    (`_clause_negates_ratification`) is checked for a REAL calendar date
    immediately following it (optional punctuation — comma, colon,
    whitespace — allowed between the token and the date, so `RATIFIED,
    2026-09-02` counts). Any such match passes immediately.

    Fallback: at least one real calendar date anywhere ELSE in the value —
    a dated source with no formal ratification stamp (e.g. a resolved
    `needs-you.md` line) — EXCLUDING any date whose POSITION falls inside
    a clause that negates a `RATIFIED` mention (round 4: scoped to the
    whole clause's span, not a single captured date string, so `NOT
    RATIFIED as of 2026-09-02` — where the date isn't immediately adjacent
    to the token — still correctly poisons that date instead of letting it
    leak through the fallback as an apparently independent, unrelated
    source). A date that also appears in a DIFFERENT, non-negated clause
    still counts via the fallback."""
    poisoned_spans: list[tuple[int, int]] = []
    for m in re.finditer(r"RATIFIED", value, re.IGNORECASE):
        clause_start, clause_end = _clause_span_around(value, m.start())
        clause = value[clause_start:clause_end]
        if _clause_negates_ratification(clause):
            poisoned_spans.append((clause_start, clause_end))
            continue
        tail = value[m.end():m.end() + 40]
        date_m = re.match(r"^[\s,:]*(\d{4}-\d{2}-\d{2})\b", tail)
        if date_m and _is_real_calendar_date(date_m.group(1)):
            return True
    for dm in _DATE_SHAPE_RE.finditer(value):
        if any(start <= dm.start() < end for start, end in poisoned_spans):
            continue
        if _is_real_calendar_date(dm.group(1)):
            return True
    return False


def _parse_five_field_record(remainder: str) -> tuple[bool, str]:
    """Validate the five `·`-delimited fields following a
    `structured-election(...)`/`sharpen-transcript` leading form (and its
    dash), per `delegation-loop.md` § v3: `elected "<label>" ·
    description "<text>" · question "<text>" · <date> ·
    rejected: <text>`. Returns `(ok, reason)`. `maxsplit=4` mirrors
    `origin_write_rail.py`'s `_is_conforming_election_record`: the fifth
    field's own tail (`rejected: A · B`) may legitimately carry
    further `·`-separated alternatives, so it must never be split
    again."""
    parts = remainder.split(" · ", maxsplit=4)
    if len(parts) != 5:
        return False, (
            f"expected 5 '·'-delimited fields (elected/description/"
            f"question/date/rejected), found {len(parts)}"
        )
    elected, description, question, date, rejected = (p.strip() for p in parts)
    if not _ELECTED_FIELD_RE.match(elected):
        return False, f"'elected' field must read elected \"<label>\": {elected[:80]!r}"
    if not _DESCRIPTION_FIELD_RE.match(description):
        return False, f"'description' field must read description \"<text>\": {description[:80]!r}"
    if not _QUESTION_FIELD_RE.match(question):
        return False, f"'question' field must read question \"<text>\": {question[:80]!r}"
    if not _is_real_calendar_date(date):
        return False, f"'date' field is not a real calendar date: {date!r}"
    if not _REJECTED_FIELD_RE.match(rejected):
        return False, f"'rejected' field must read 'rejected: <text>': {rejected[:80]!r}"
    return True, ""


def check_origin(origin: str) -> list[str]:
    """Condition 1: `ORIGIN` opens (anchored at the start, not a substring
    match anywhere) with one of the five recognized forms
    (`delegation-loop.md` § v3):

    - `verbatim-<configured person> "<quote>" (ref)` — REQUIRES an actual `"..."`
      quoted span (a bare date after the token is not enough) AND a ref
      naming a RATIFIED brief or a dated source from the configured person.
    - `structured-election(<instrument>)` / `sharpen-transcript` — the
      instrument must be non-empty, and BOTH must carry the FULL five-
      field record grammar (`_parse_five_field_record`) — not merely the
      leading token appearing somewhere — AND a ref naming a RATIFIED
      brief or a dated source from the configured person.
    - `AI-inferred(...)` / `AI-invented` fail unconditionally, regardless
      of any date they carry.

    Every date checked anywhere in this function is validated as a REAL
    calendar date (`_is_real_calendar_date`), never a digit-shape match
    alone, and every `RATIFIED` token is checked against
    `_ratified_occurrence_is_negated` so a negated compound can never
    satisfy the ratification leg (round 3, PR #241 second-family review). Any
    other (unrecognized, malformed, or wrong-case) leading form also
    fails, fail-safe."""
    if _ORIGIN_PERSON_REFUSAL:
        return [f"condition 1: {_ORIGIN_PERSON_REFUSAL}"]
    value = origin.strip()

    if _LEADING_AI_INFERRED_RE.match(value) or _LEADING_AI_INVENTED_RE.match(value):
        form = "AI-inferred" if _LEADING_AI_INFERRED_RE.match(value) else "AI-invented"
        return [
            f"condition 1: ORIGIN is {form} — verbatim for the configured person, "
            f"structured-election(...) or sharpen-transcript with a dated/"
            f"ratified ref is required; AI-inferred/AI-invented always "
            f"fail this condition"
        ]

    if _LEADING_VERBATIM_RE.match(value):
        if not _QUOTE_SPAN_RE.search(value):
            return [
                "condition 1: ORIGIN opens with the configured person's verbatim form but carries "
                'no actual quoted span ("...") of the configured person\'s own words — a '
                f"bare date is not a quote: {value[:120]!r}"
            ]
        if not _has_ratified_or_dated_ref(value):
            return [
                "condition 1: ORIGIN's verbatim quote carries no ref "
                f"naming a RATIFIED brief or a dated source from the configured person: {value[:120]!r}"
            ]
        return []

    m = _LEADING_STRUCTURED_ELECTION_RE.match(value)
    if m:
        ok, reason = _parse_five_field_record(value[m.end():])
        if not ok:
            return [
                f"condition 1: ORIGIN's structured-election(...) does not "
                f"fully parse the required five-field record — {reason}: "
                f"{value[:160]!r}"
            ]
        if not _has_ratified_or_dated_ref(value):
            return [
                "condition 1: ORIGIN's structured-election(...) carries no "
                f"ref naming a RATIFIED brief or a dated source from the configured person: {value[:120]!r}"
            ]
        return []

    m = _LEADING_SHARPEN_TRANSCRIPT_RE.match(value)
    if m:
        ok, reason = _parse_five_field_record(value[m.end():])
        if not ok:
            return [
                f"condition 1: ORIGIN's sharpen-transcript record does not "
                f"fully parse the required five-field record — {reason}: "
                f"{value[:160]!r}"
            ]
        if not _has_ratified_or_dated_ref(value):
            return [
                "condition 1: ORIGIN's sharpen-transcript record carries no "
                f"ref naming a RATIFIED brief or a dated source from the configured person: {value[:120]!r}"
            ]
        return []

    return [
        "condition 1: ORIGIN does not OPEN with a recognized form "
        f"(verbatim for the configured person / structured-election(...) / sharpen-transcript "
        f"/ AI-inferred / AI-invented — anchored at the start, never a "
        f"substring match): {value[:120]!r}"
    ]


# ---------------------------------------------------------------------------
# Condition 2 — QUESTIONS: every Qn is DEFAULTABLE and carries a default
# ---------------------------------------------------------------------------


#: Any bare `Qn` token, regardless of what follows — used to detect a
#: marker that is NOT in the required `Qn(<TYPE>): ...` form at all (PR
#: #241 second-family review: `Q1 [BLOCKING]: undecided` uses square brackets, so
#: the old parens-only regex never matched it, found zero entries, and
#: silently passed the whole field).
_BARE_Q_MARKER_RE = re.compile(r"\bQ(\d+)\b")

#: A well-formed entry: `Qn` immediately (only whitespace between) followed
#: by a parenthesized type annotation, then a MANDATORY colon (only
#: whitespace allowed between the closing paren and the colon) — round 3,
#: PR #241 second-family review: `Q1(DEFAULTABLE) default yes` (no colon at all)
#: was still accepted as a well-formed entry-open under the round-2 regex,
#: which didn't require the colon.
_Q_ENTRY_RE = re.compile(r"\bQ(\d+)\s*\(([^)]*)\)\s*:")

#: The type token must be EXACTLY `BLOCKING` or `DEFAULTABLE`, optionally
#: followed by a REAL-WORLD continuation marker — real rows use a comma
#: (`BLOCKING, ELECTION-class`) or an arrow (`BLOCKING → ANSWERED
#: 2026-08-29`) to append extra annotation, never a bare space then more
#: letters. `_classify_type_token` enforces this distinction (round 3, PR
#: #241 second-family review: `DEFAULTABLE garbage` — a bare space, not a comma
#: or arrow — must NOT classify as DEFAULTABLE, unlike the real
#: comma/arrow-continued forms, which must still classify correctly).
_TYPE_EXACT_RE = re.compile(r"^(BLOCKING|DEFAULTABLE)\b", re.IGNORECASE)
_ALLOWED_TYPE_CONTINUATION_RE = re.compile(r"^\s*[,→]")  # comma or → only


def _classify_type_token(qtype: str) -> str | None:
    """Return `'BLOCKING'` or `'DEFAULTABLE'` iff `qtype` (the raw
    parenthesized text) IS that token, either alone or followed by a real-
    world comma/arrow continuation annotation that does NOT itself carry
    the OTHER type token as a conflicting second classification. Returns
    `None` for anything else: a wrong token entirely (`NOT DEFAULTABLE`),
    the right token followed by anything other than a comma/arrow
    (`DEFAULTABLE garbage`), or the right token followed by a comma/arrow
    continuation that names the OPPOSITE type (`DEFAULTABLE, BLOCKING` /
    `DEFAULTABLE → BLOCKING` — round 4, PR #241 second-family review: round 3's
    check validated only the FIRST token found, never checking whether the
    "annotation" after it was actually a contradictory second
    classification)."""
    qtype = qtype.strip()
    m = _TYPE_EXACT_RE.match(qtype)
    if not m:
        return None
    token = m.group(1).upper()
    rest = qtype[m.end():]
    if not rest:
        return token
    if not _ALLOWED_TYPE_CONTINUATION_RE.match(rest):
        return None
    other_token = "BLOCKING" if token == "DEFAULTABLE" else "DEFAULTABLE"
    if re.search(r"\b" + other_token + r"\b", rest, re.IGNORECASE):
        return None  # conflicting second classification in the same entry
    return token


#: A negation word immediately BEFORE `default` means the word is being
#: used to say a default does NOT exist ("there is no default") — never
#: to state one.
_BEFORE_DEFAULT_NEGATION_WORDS = {"no", "not", "without", "never"}

#: Placeholder/absence words that, immediately after `default` (skipping
#: up to two bridging connector words — `_AFTER_DEFAULT_SKIP_WORDS`),
#: mean the sentence is describing the default's ABSENCE or leaving it
#: genuinely unresolved, not affirmatively stating a bounded value (round
#: 3 + round 4, PR #241 second-family review — round 4 disputed round 3's
#: "residual, adversarial-only" framing with a REAL-usage argument:
#: "the default remains undecided" / "default TBD" are plausible
#: CHART-authored wording, not just crafted attack strings, so this is a
#: real-usage false-positive risk under this module's own threat model,
#: not scope creep). Deliberately EXCLUDES "no": `Default: NO — ship the
#: active indicator only...` (a real row, `wave-current.md:1097`) states a
#: real boolean default whose VALUE is the word "no" — a different
#: grammatical position from a negation verb describing absence.
_AFTER_DEFAULT_NEGATION_WORDS = {
    "does", "absent", "missing", "undefined", "unspecified",
    "unstated", "unknown", "n/a", "none", "not", "nonexistent", "never",
    "tbd", "undecided", "pending", "unresolved", "unset", "unchosen",
    "unclear", "later",
}
#: Bridging connector words that merely link `default` to whatever comes
#: next (a verb/filler, not itself a value or a negation) — skipped
#: (up to two of them in a row) before checking the real next word against
#: `_AFTER_DEFAULT_NEGATION_WORDS`. `remains`/`stays`/`is`/`was` are safe
#: to skip-only (never negation-checked themselves) because no real row
#: phrases a stated value as "default is <value>" — round 4: "the default
#: remains undecided" needed `remains` skippable to reach the real
#: negation word `undecided`.
_AFTER_DEFAULT_SKIP_WORDS = {"value", "remains", "stays", "is", "was", "still", "currently"}


def _clause_states_an_affirmative_default(clause: str) -> bool:
    """True iff `clause` contains the word `default` used to STATE a
    bounded value, not merely mentioned in a sentence saying none exists
    or leaving it unresolved. Scans every occurrence of the word `default`
    (case-insensitive, punctuation stripped); an occurrence counts as
    affirmative when (a) the word immediately BEFORE it is not a negation
    directly modifying it (`_BEFORE_DEFAULT_NEGATION_WORDS`), (b) the word
    immediately AFTER it — skipping up to two bridging connector words
    (`_AFTER_DEFAULT_SKIP_WORDS`) — is not a placeholder/absence word
    (`_AFTER_DEFAULT_NEGATION_WORDS`), and (c) at least one token remains
    there to check (an empty/trailing `default` with nothing after it
    states nothing)."""
    tokens = clause.split()
    normalized = [tok.strip(":,.;()—–—") for tok in tokens]
    for i, bare in enumerate(normalized):
        if bare.lower() != "default":
            continue
        prev = normalized[i - 1].lower() if i > 0 else ""
        if prev in _BEFORE_DEFAULT_NEGATION_WORDS:
            continue  # "there is no default" — negated before, reject this hit
        j = i + 1
        skipped = 0
        while j < len(normalized) and skipped < 2 and normalized[j].lower() in _AFTER_DEFAULT_SKIP_WORDS:
            j += 1
            skipped += 1
        if j >= len(normalized) or not normalized[j]:
            continue  # nothing substantive follows -- states nothing
        if normalized[j].lower() in _AFTER_DEFAULT_NEGATION_WORDS:
            continue  # "default does not exist" / "default remains undecided" / "default TBD"
        return True
    return False


def check_questions(questions: str) -> list[str]:
    """Condition 2: `QUESTIONS: none` passes trivially. Otherwise the field
    must fully parse as a sequence of well-formed `Qn(<TYPE>): ...` entries
    — ANY bare `Qn` token found anywhere in the text that is not
    immediately followed by `(<anything>):` (parens THEN a mandatory
    colon) makes the WHOLE field a parse failure (a smuggled marker in
    some other bracket/shape, or missing its colon, can never silently
    hide). For every entry found, the type token is classified EXACTLY
    (`_classify_type_token`) against `BLOCKING` or `DEFAULTABLE` — never a
    substring test, and never a bare-space-continued malformation. A
    `BLOCKING` entry always fails, regardless of any `ANSWERED`/`RESOLVED`
    annotation riding beside it in the same field — mechanical and
    literal, not a re-adjudication of whether the question was later
    resolved elsewhere in the row. A `DEFAULTABLE` entry's own clause must
    affirmatively state a default (`_clause_states_an_affirmative_default`)
    — the bare word `default` appearing in a sentence that says none
    exists does not count."""
    text = questions.strip()
    if text.lower() == "none":
        return []

    reasons: list[str] = []

    # Parse-gate: every bare Qn marker anywhere in the text must open a
    # well-formed Qn(<TYPE>): entry, or the whole field is unparseable.
    bare_markers = list(_BARE_Q_MARKER_RE.finditer(text))
    entry_starts = {m.start() for m in _Q_ENTRY_RE.finditer(text)}
    for bm in bare_markers:
        if bm.start() not in entry_starts:
            reasons.append(
                f"condition 2: QUESTIONS does not parse — 'Q{bm.group(1)}' "
                f"is not in the required 'Qn(<TYPE>): ...' form (parens "
                f"then a mandatory colon — found: "
                f"{text[bm.start(): bm.start() + 40]!r}...)"
            )
    if reasons:
        # Cannot reliably locate entry boundaries once any marker is
        # malformed — report the parse failure(s) and stop here rather
        # than guessing at entries around the damage.
        return reasons

    matches = list(_Q_ENTRY_RE.finditer(text))
    if not matches:
        return [
            f"condition 2: QUESTIONS is neither 'none' nor a well-formed "
            f"Qn(<TYPE>) list — cannot verify: {text[:120]!r}"
        ]

    for i, m in enumerate(matches):
        qnum, qtype = m.group(1), m.group(2)
        type_token = _classify_type_token(qtype)
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        clause = text[start:end]

        if type_token == "BLOCKING":
            reasons.append(
                f"condition 2: Q{qnum} is BLOCKING — every question must be "
                f"DEFAULTABLE with an affirmatively-stated default"
            )
        elif type_token == "DEFAULTABLE":
            if not _clause_states_an_affirmative_default(clause):
                reasons.append(
                    f"condition 2: Q{qnum} is DEFAULTABLE but its clause "
                    f"names no affirmatively-stated default: {clause.strip()[:120]!r}"
                )
        else:
            reasons.append(
                f"condition 2: Q{qnum}'s type token is {qtype!r} — exactly "
                f"'DEFAULTABLE' or 'BLOCKING' (optionally comma/arrow-"
                f"continued) is required, not a substring match or a "
                f"bare-space-continued malformation (e.g. 'NOT "
                f"DEFAULTABLE' and 'DEFAULTABLE garbage' both fail)"
            )
    return reasons


# ---------------------------------------------------------------------------
# Condition 3 — no literal SHARPEN-class text in QUESTIONS
# ---------------------------------------------------------------------------


def check_sharpen_class(questions: str) -> list[str]:
    """Condition 3: QUESTIONS carries no literal (case-sensitive)
    `SHARPEN-class` substring — a row still carrying that routing marker
    was never meant to reach a Queue row's readiness check at all
    (`chart-wave/SKILL.md` § Elicitation demarcation)."""
    if "SHARPEN-class" in questions:
        return ["condition 3: QUESTIONS text contains the literal substring 'SHARPEN-class'"]
    return []


# ---------------------------------------------------------------------------
# Condition 4 — spec/title/acceptance keyword scan
# ---------------------------------------------------------------------------


def check_keywords(item_cell: str, constraints_cell: str) -> list[str]:
    """Condition 4: spec text and ledger title/acceptance (case-insensitive
    substring match) touch nothing on `KEYWORDS`. The full list is printed
    in every verdict regardless of outcome (`format_verdict` / the CLI);
    this function's return is only the failing-hit reason.

    D8 (deliberate, fresh-reviewer item 7, PR #241 — left as-is): a
    substring match on `secret` also flags a benign word like "secretary".
    Left unfixed on purpose — this fails SAFE (over-blocks a row into
    NOT-READY, never under-blocks a real secrets-touching row into a false
    READY). The full spec, title and acceptance are scanned; benign prose can
    therefore over-refuse. A word-boundary-aware version is a reasonable
    future tightening if a real false positive is hit, not a must-fix now."""
    combined = f"{item_cell}\n{constraints_cell}".lower()
    hits = [kw for kw in KEYWORDS if kw in combined]
    if hits:
        return [f"condition 4: spec/title/acceptance text touches keyword(s): {', '.join(hits)}"]
    return []


# ---------------------------------------------------------------------------
# Condition 5 — every backtick-delimited OUTCOME command parses under
# `bash -n` (syntax only, never executed)
# ---------------------------------------------------------------------------

_BACKTICK_RE = re.compile(r"`([^`]+)`")


def check_outcome_commands(outcome: str) -> list[str]:
    """Condition 5: every backtick-delimited span inside OUTCOME parses
    under `bash -n`. The command text is piped to `bash -n`'s stdin and
    ONLY syntax-checked — `bash -n` reads and parses a script without
    running a single command in it, so a syntactically valid command that
    would fail if actually run (a missing file, a nonexistent flag) still
    passes here; this condition is about `OUTCOME`'s own runnable-command
    prose being well-formed shell, never about the command's real-world
    outcome.

    D7 (deliberate, PR #241 review item 4 — "use your judgment"): an
    OUTCOME with ZERO backtick-delimited spans returns no violation
    (vacuously passes this condition), not a failure. A RECORDS/`light`-
    tagged row (e.g. an ADR-amendment or docs-only row) legitimately ships
    no runnable command at all — its OUTCOME is a prose observable, not a
    CLI invocation. Requiring at least one command here would make every
    such row structurally unable to ever read READY, which is a much
    bigger policy call ("every row's OUTCOME must supply a checkable
    command") than this row's own brief asked for. If the orchestrator
    later wants that stronger rule, it is a deliberate, separate charter
    decision — not something to assume silently inside a bypass fix."""
    reasons: list[str] = []
    for cmd in _BACKTICK_RE.findall(outcome):
        result = subprocess.run(
            ["bash", "-n"],
            input=cmd,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            reasons.append(
                f"condition 5: OUTCOME command fails `bash -n`: {cmd!r} — "
                f"{result.stderr.strip()}"
            )
    return reasons


# ---------------------------------------------------------------------------
# The external seam
# ---------------------------------------------------------------------------


def check(spec_text: str, row_id: str) -> Verdict:
    """Pure readiness on one spec. Historical tables are prose, not a source."""
    try:
        block = find_contract_block(spec_text, row_id)
    except SotParseError as exc:
        return Verdict(ready=False, reasons=[f"could not parse row {row_id}: {exc}"])

    reasons: list[str] = []
    reasons += check_origin(block.get("ORIGIN", ""))
    reasons += check_questions(block["QUESTIONS"])
    reasons += check_sharpen_class(block["QUESTIONS"])
    reasons += check_keywords(spec_text, "")
    reasons += check_outcome_commands(block["OUTCOME"])
    return Verdict(ready=(len(reasons) == 0), reasons=reasons)


def format_verdict(verdict: Verdict) -> str:
    """Render a `Verdict` the way the CLI prints it: `READY`/`NOT-READY`,
    every reason indented one per line, then the maintained keyword list —
    printed in EVERY verdict, pass or fail, per the brief's own wording."""
    lines = ["READY" if verdict.ready else "NOT-READY"]
    for reason in verdict.reasons:
        lines.append(f"  {reason}")
    lines.append(f"keywords checked (condition 4): {', '.join(KEYWORDS)}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _main(argv: list[str] | None = None) -> int:
    """Read the newest ledger spec, never a markdown or note fallback."""
    import argparse

    parser = argparse.ArgumentParser(prog="readiness_gate.py")
    subparsers = parser.add_subparsers(dest="command", required=True)
    check_parser = subparsers.add_parser("check")
    check_parser.add_argument("--item", required=True)
    check_parser.add_argument("--db")
    check_parser.add_argument("--spec-event")
    args = parser.parse_args(argv)
    spec = importlib.util.spec_from_file_location(
        "readiness_item_lint", Path(__file__).resolve().parent.parent / "orchestrate" / "pre_seat_lint.py"
    )
    lint = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = lint
    spec.loader.exec_module(lint)
    try:
        _, current = lint.current_item(args)
        verdict = check(current["body_md"], args.item)
        scope = "\n".join(current.get(key) or "" for key in ("title", "acceptance"))
        reasons = verdict.reasons + check_keywords(scope, "")
        verdict = Verdict(not reasons, reasons)
    except (lint.ItemLintRefusal, lint.LintError) as exc:
        verdict = Verdict(False, [str(exc) if isinstance(exc, lint.LintError) else exc.line()])
    print(format_verdict(verdict))
    return 0 if verdict.ready else 1


if __name__ == "__main__":
    raise SystemExit(_main())
