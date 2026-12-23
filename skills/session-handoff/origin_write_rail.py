#!/usr/bin/env python3
"""Pure chart contract-value policy. No diff admission or writer authority.

Shape belongs to contract_grammar; provenance and GOAL to origin_grammar.
Historical ticket-board readiness deliberately does not apply chart GOAL policy.
"""

from __future__ import annotations

import importlib.util

import re
import sys
from pathlib import Path
_origin_grammar_spec = importlib.util.spec_from_file_location(
    "origin_write_grammar",
    Path(__file__).resolve().parent.parent / "_lib" / "origin_grammar.py",
)
_origin_grammar = importlib.util.module_from_spec(_origin_grammar_spec)
sys.modules[_origin_grammar_spec.name] = _origin_grammar
_origin_grammar_spec.loader.exec_module(_origin_grammar)

_origin_person = sys.modules.get("origin_person")
if _origin_person is None:
    _person_spec = importlib.util.spec_from_file_location(
        "origin_person", Path(__file__).resolve().parent.parent / "_lib" / "origin_person.py"
    )
    _origin_person = importlib.util.module_from_spec(_person_spec)
    sys.modules[_person_spec.name] = _origin_person
    _person_spec.loader.exec_module(_origin_person)
_ORIGIN_PERSON, _ORIGIN_PERSON_REFUSAL = _origin_person.read_origin_person()
_VERBATIM_RE = re.compile(rf"^verbatim-{re.escape(_ORIGIN_PERSON)}\b") if _ORIGIN_PERSON else None

#: CAPABILITY is the legacy goal spelling, accepted alongside GROWTH.
_GOAL_CLASS_RE = _origin_grammar.GOAL_CLASS_RE


#: The ORIGIN forms a contract block's ORIGIN may USE (checked per
#: ` + `/`;`-joined clause). chart-wave SKILL.md § *ORIGIN forms* names
#: five spellings, including `sharpen-transcript` with its five-field record
#: and recorded plus shape-settling requirements. Sloppy `AI-inferred` spellings
#: (`AI-inferred (from X)`, `AI-inferred, note`) still count as USING the
#: AI-inferred form here — CONFIRMED rows using them are CF14's
#: refusal, not this one's. Anything else — a freeform token like
#: `person-in-seat(...)`, a TAG used as provenance — uses none of the
#: forms.
_ORIGIN_FORM_PREFIXES = (
    "structured-election(",
    "sharpen-transcript",
    "AI-inferred",
    "AI-invented",
)


def _split_provenance_clauses(body: str) -> list[str]:
    """Split an ORIGIN body on top-level provenance joiners only.

    Two joiner shapes, both recognized only at paren-depth 0 and outside
    double-quoted strings — inside either, nothing splits:

    * ` + ` — one whitespace, `+`, then optional whitespace (`\\s\\+\\s*`).
      The canonical clause joiner used throughout this module and the
      wave-SoT's own trailing-clause convention (BQ6, CA11).
    * `;` — a bare semicolon, then optional whitespace. Not itself a
      recognized ORIGIN grammar joiner, but treated as a clause boundary
      defensively (CM5 #301 fix-forward): a confirming-instrument clause
      followed by `; AI-inferred(...)` is exactly the bypass shape a
      single-joiner splitter let through — the whole value was one clause,
      so the `startswith` exemption below swallowed the AI-inferred half
      too. Splitting on `;` as well closes that without touching the
      ` + `-joined grammar the rest of the module already validates.

    A literal ` + ` or `;` inside the configured person's verbatim quote or a
    structured-election field is not a clause boundary either way.
    """
    clauses: list[str] = []
    buf: list[str] = []
    in_quote = False
    paren_depth = 0
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if in_quote:
            buf.append(ch)
            if ch == '"':
                in_quote = False
            i += 1
            continue
        if ch == '"':
            in_quote = True
            buf.append(ch)
            i += 1
            continue
        if ch == "(":
            paren_depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            if paren_depth:
                paren_depth -= 1
            buf.append(ch)
            i += 1
            continue
        if paren_depth == 0 and ch.isspace() and i + 1 < n and body[i + 1] == "+":
            k = i + 2
            while k < n and body[k].isspace():
                k += 1
            clauses.append("".join(buf))
            buf = []
            i = k
            continue
        if paren_depth == 0 and ch == ";":
            k = i + 1
            while k < n and body[k].isspace():
                k += 1
            clauses.append("".join(buf))
            buf = []
            i = k
            continue
        buf.append(ch)
        i += 1
    clauses.append("".join(buf))
    return clauses


def is_ai_inferred_origin(text: str) -> bool:
    """True iff the ORIGIN value is itself an AI-inferred origin, not a
    mention of those words inside a confirming-instrument clause.

    A confirming-instrument prefix (verbatim for the configured person / structured-election(
    / sharpen-transcript) exempts only that leading clause. Trailing
    ` + `- or `;`-joined clauses are scanned independently, so a value like
    `verbatim-<configured person> "Ship it" (ref) + AI-inferred(...)` or
    `verbatim-<configured person> "Ship it" (ref); AI-inferred(...)` is still
    AI-inferred. A quoted span that merely mentions the words
    AI-inferred still returns False — including when the quote (or a
    structured-election field, or a parenthetical ref) itself contains
    a literal ` + ` or `;`.

    Within a non-exempt clause, the token may appear anywhere, not only at
    the clause's own first character (CM5 #301 fix-forward): a clause like
    `reasoned: AI-inferred(from ticket 42)` — no confirming instrument at
    all — or `note: AI-inferred(...)` — a genuine second clause with one
    leading filler word — is still AI-inferred. An anchored check let both
    through, because the token was not the very first thing in the clause.
    """
    if _ORIGIN_PERSON_REFUSAL:
        return True
    line = text.strip()
    if not line.startswith("ORIGIN:"):
        return False
    body = line[len("ORIGIN:") :].strip()
    # Split on top-level ` + ` / `;` joiners only, so a confirming-instrument
    # prefix cannot launder a later clause, and a ` + ` or `;` inside quotes
    # or parentheses cannot invent one.
    for clause in _split_provenance_clauses(body):
        clause = clause.strip()
        if not clause:
            continue
        if _VERBATIM_RE.match(clause) or clause.startswith(
            ("structured-election(", "sharpen-transcript")
        ):
            continue
        if re.search(r"\bAI-inferred\b", clause, re.IGNORECASE):
            return True
    return False

def _origin_value_violations(row_id: str | None, content: str) -> list[str]:
    """The ORIGIN-value half of the contract-grammar check, on one ORIGIN
    line (sign stripped, `ORIGIN: ` prefix included — the same text an
    `OriginHit.content` or an added-block window line carries).

    Two refusals:

    * the value uses none of the valid ORIGIN forms
      (`_ORIGIN_FORM_PREFIXES`, checked per ` + `/`;`-joined clause), or
    * a `structured-election(...)` clause is one the shared
      `origin_grammar.parse_origin` rejects. No second grammar is spelled here.
    """
    if _ORIGIN_PERSON_REFUSAL:
        return [f"row {row_id or '<unknown>'}: {_ORIGIN_PERSON_REFUSAL}"]
    row = row_id or "<unknown>"
    line = content.strip()
    if not line.startswith("ORIGIN:"):
        return []
    body = line[len("ORIGIN:") :].strip()
    clauses = [c.strip() for c in _split_provenance_clauses(body)]
    clauses = [c for c in clauses if c]
    violations: list[str] = []
    if not any(
        _VERBATIM_RE.match(clause) or clause.startswith(_ORIGIN_FORM_PREFIXES) for clause in clauses
    ):
        violations.append(
            f"row {row}: ORIGIN uses none of the valid ORIGIN forms "
            "(verbatim for the configured person / structured-election / sharpen-transcript / "
            "AI-inferred / AI-invented)"
        )
    for clause in clauses:
        if clause.startswith("verbatim-") and not _VERBATIM_RE.match(clause):
            violations.append(f"row {row}: ORIGIN does not name the configured person")
        if not clause.startswith("structured-election("):
            continue
        try:
            _origin_grammar.parse_origin(clause)
        except _origin_grammar.OriginMalformed as error:
            violations.append(
                f"row {row}: ORIGIN structured-election record is malformed: {error}"
            )
    return violations


def check_values(row_id: str, contract: dict[str, str]) -> list[str]:
    """Validate chart values after shared shape admission, without I/O."""
    origin = "ORIGIN: " + contract.get("ORIGIN", "")
    violations = _origin_value_violations(row_id, origin)
    if contract["INTENT"] == "CONFIRMED" and is_ai_inferred_origin(origin):
        violations.append(f"row {row_id}: AI-inferred is forbidden inside a CONFIRMED row's ORIGIN")
    if not _GOAL_CLASS_RE.match(contract["GOAL"]):
        violations.append(
            f"row {row_id}: GOAL does not start with one of the goal "
            "classes (GROWTH / RELIABILITY / OBLIGATION / PERSONAL)"
        )
    return violations


if __name__ == "__main__":
    raise SystemExit("origin_write_rail: diff CLI retired; use pre_seat_lint --item ID --at-chart")
