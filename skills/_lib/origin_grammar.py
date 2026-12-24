"""Shared ORIGIN provenance grammar and GOAL classes.

Malformed instruments raise OriginMalformed; consumers share this parser rather
than spelling a second grammar. The structured-election record is read from
election_record.py, so there is one grammar.
"""
from __future__ import annotations

import importlib.util
import re
from typing import Any
from pathlib import Path
import sys


def _load_election_record():
    """The one structured-election grammar, loaded beside this file.

    An unloadable module is an import error, never a skipped check.
    """
    name = "election_record"
    path = Path(__file__).resolve().parent / "election_record.py"
    loaded = sys.modules.get(name)
    if loaded is not None and Path(getattr(loaded, "__file__", "")).resolve() == path:
        return loaded
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module



_origin_person = sys.modules.get("origin_person")
if _origin_person is None:
    _person_spec = importlib.util.spec_from_file_location(
        "origin_person", Path(__file__).resolve().parent / "origin_person.py"
    )
    _origin_person = importlib.util.module_from_spec(_person_spec)
    sys.modules[_person_spec.name] = _origin_person
    _person_spec.loader.exec_module(_origin_person)
_ORIGIN_PERSON, _ORIGIN_PERSON_REFUSAL = _origin_person.read_origin_person()


#: A row GOAL opens with one of the four goal classes. CAPABILITY is the
#: legacy spelling, normalized to GROWTH below; it stays accepted here so
#: already-charted rows keep importing. Module-level so other validators
#: (e.g. the session-handoff origin write rail) reuse this exact grammar
#: instead of re-spelling it.
GOAL_CLASS_RE = re.compile(r"(GROWTH|RELIABILITY|OBLIGATION|PERSONAL|CAPABILITY)\b")


_election_record = _load_election_record()
OriginMalformed = _election_record.OriginMalformed
_read_record = _election_record._read_record
_parse_election = _election_record._parse_election


class OriginPersonRefused(OriginMalformed):
    """The person configuration or the verbatim person token was refused.

    Importers must propagate this refusal, never substitute legacy provenance.
    """


_QUOTE_RE = re.compile(r'"([^"]+)"|\u201c([^\u201d]+)\u201d')


def _balanced_group(text: str) -> str | None:
    start = text.find("(")
    if start < 0:
        return None
    depth = 0
    for index in range(start, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                return text[start + 1 : index].strip() or None
    return None


_SHARPEN_HEAD_RE = re.compile(r"sharpen-transcript(?![\w-])")
_VERBATIM_HEAD_RE = re.compile(rf"verbatim-{re.escape(_ORIGIN_PERSON)}(?![\w-])") if _ORIGIN_PERSON else None
# Only the importer retains this historical spelling; strict consumers still
# reject it as a malformed instrument, not a different configured person.
_LEGACY_VERBATIM_HEAD_RE = re.compile(
    rf"verbatim-{re.escape(_ORIGIN_PERSON)}(?P<suffix>-[\w-]+)(?![\w-])"
) if _ORIGIN_PERSON else None
_LEADING_SEPARATOR_RE = re.compile(r"\s*[,:\u2014\u2013-]")
_GAP_TIME = r"~?\d{2}:[\dx]{2}Z?"
_GAP_SEGMENT_RE = re.compile(
    rf"(?:\d{{4}}-\d{{2}}-\d{{2}}(?:\s+{_GAP_TIME})?|{_GAP_TIME}|attended)"
    r"(?=\s*(?:,|\Z))"
)
_GAP_REPLY_RE = re.compile(r"in reply to\s+(?P<text>.+)\Z", re.DOTALL)
_GAP_QUOTE_CHARS = '"\u201c\u201d'
_GAP_PROSE_RE = re.compile(
    r"\b(?:AI|wrote|paraphras\w*|invent\w*|infer\w*|summar\w*)\b",
    re.IGNORECASE,
)
_OTHER_ORIGIN_RE = re.compile(
    r"(?<![\w-])(?:AI[\s_-]*(?:inferred|invented)|sharpen[\s_-]*transcript)(?![\w-])",
    re.IGNORECASE,
)
# The only reply clause accepted in an attribution gap: a short pointer at a
# numbered artifact, e.g. "the retro's D4 finding", "D4 note", "the D4 observation".
# Anything else is prose.
_GAP_REPLY_CLAUSE_RE = re.compile(
    r"(?:the\s+)?(?:(?:[A-Za-z]+)(?:['\u2019]s)?\s+)?[A-Z]{1,3}\d{1,4}\s+"
    r"(?:finding|question|ask|proposal|option|item|note|observation|ticket)\b"
)


def _balanced_end(text: str) -> int | None:
    """Index just past the first balanced parenthesis group, if any."""
    start = text.find("(")
    if start < 0:
        return None
    depth = 0
    for index in range(start, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def _gap_is_attribution(gap: str) -> bool:
    """True when the text between the token and the quote is only a separator
    plus attribution metadata (dates, times, `attended`, `in reply to ...`)."""
    text = gap.strip()
    if not text:
        return True
    text = text.rstrip(":* \t")
    separator = _LEADING_SEPARATOR_RE.match(text)
    if separator is None:
        return False
    text = text[separator.end() :].strip()
    while text:
        segment = _GAP_SEGMENT_RE.match(text)
        if segment is not None:
            text = text[segment.end() :].strip()
            if text:
                text = text[1:].strip()
                if not text:
                    return False
            continue
        reply = _GAP_REPLY_RE.match(text)
        if reply is None:
            return False
        clause = reply.group("text").strip()
        return not (
            any(char in clause for char in _GAP_QUOTE_CHARS)
            or _GAP_PROSE_RE.search(clause)
        ) and _GAP_REPLY_CLAUSE_RE.fullmatch(clause) is not None
    return True


def _parse_verbatim(origin: str) -> dict[str, Any]:
    head = _VERBATIM_HEAD_RE.match(origin)
    if head is None:
        if _LEGACY_VERBATIM_HEAD_RE.match(origin) is not None:
            raise OriginMalformed("verbatim for the configured person has a legacy hyphen suffix")
        raise OriginPersonRefused("verbatim token does not name the configured person as a whole word")
    quoted = _QUOTE_RE.search(origin, head.end())
    if quoted is None:
        raise OriginMalformed("verbatim for the configured person carries no quoted span")
    gap = origin[head.end() : quoted.start()]
    if not _gap_is_attribution(gap):
        raise OriginMalformed("verbatim for the configured person has prose before its quote")
    quote = (quoted.group(1) or quoted.group(2)).strip()
    rest = origin[quoted.end() :]
    end = _balanced_end(rest)
    if not quote or end is None:
        raise OriginMalformed("verbatim for the configured person needs a quote and a (ref)")
    if _OTHER_ORIGIN_RE.search(rest) is not None:
        raise OriginMalformed("verbatim for the configured person is followed by another ORIGIN spelling")
    reference = _balanced_group(rest)
    if reference is None:
        raise OriginMalformed("verbatim for the configured person needs a quote and a (ref)")
    return {"type": "andrew_quote", "quote": quote, "reference": reference}


def _parse_sharpen(origin: str, head: "re.Match[str]") -> dict[str, Any]:
    # The record has the same five fields as an election; the validator's
    # sharpen_transcript shape keeps the configured person's words as the quote and takes
    # its reference from the import source, so the label and rejected list
    # do not survive as their own fields.
    label, description, question, date, _ = _read_record(
        origin[head.end() :], "sharpen-transcript"
    )
    return {
        "type": "sharpen_transcript",
        "quote": label,
        "elected_description": description,
        "question": question,
        "date": date,
    }


def parse_origin(origin: str) -> dict[str, Any]:
    """Return the provenance fields an ORIGIN line supports, or raise OriginMalformed."""
    text = origin.strip()
    if text.startswith("verbatim-"):
        if _ORIGIN_PERSON_REFUSAL:
            raise OriginPersonRefused(_ORIGIN_PERSON_REFUSAL)
        return _parse_verbatim(text)
    sharpen = _SHARPEN_HEAD_RE.match(text)
    if sharpen is not None:
        return _parse_sharpen(text, sharpen)
    if text.startswith("structured-election("):
        return _parse_election(text)
    raise OriginMalformed("ORIGIN is not verbatim for the configured person, structured-election or sharpen-transcript")


def parse_import_origin(origin: str) -> dict[str, Any]:
    """Import the legacy hyphen suffix without widening strict consumers.

    The suffix never supplies authority: the configured person must match and
    the remaining quote, attribution gap and reference must parse normally.
    """
    text = origin.strip()
    legacy = _LEGACY_VERBATIM_HEAD_RE.match(text) if _LEGACY_VERBATIM_HEAD_RE else None
    if legacy is not None:
        text = text[:legacy.start("suffix")] + text[legacy.end():]
    return parse_origin(text)
