"""The structured-election record grammar.

Accepted, after stripping, when the text starts with ``structured-election(``:
the instrument is the ``([^)]+)`` group, and the remainder is the five-field
record ``elected · description · question · date · rejected``. A near miss
raises OriginMalformed and names the missing part. Text that does not start
with ``structured-election(`` is not an election.

OriginMalformed is one class however this module is loaded. The first load
publishes it; a later load under any module name reuses that class.
"""
from __future__ import annotations

from datetime import date
import re
import sys
import types
from typing import Any

# A private holder, not a package. Loaders use different module names; the
# class object lives here so every consumer shares it.
_SHARED_CLASS = "election_record.OriginMalformed"
_holder = sys.modules.get(_SHARED_CLASS)
if _holder is not None:
    OriginMalformed = _holder.OriginMalformed
else:
    class OriginMalformed(ValueError):
        """The ORIGIN line of a CONFIRMED charter carries no parsable instrument."""

    _holder = types.ModuleType(_SHARED_CLASS)
    _holder.OriginMalformed = OriginMalformed
    sys.modules[_SHARED_CLASS] = _holder


_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:T[0-9:.]+Z)?")


def _unwrap(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "`\"":
        value = value[1:-1]
    return value.replace('\\"', '"').strip()


def _read_labels(text: str) -> list[str]:
    labels: list[str] = []
    rest = text.strip()
    while rest:
        if rest.startswith('"'):
            match = re.match(r'"((?:[^"\\]|\\.)*)"', rest)
            if match is None:
                break
            label, rest = match.group(1).replace('\\"', '"'), rest[match.end() :]
        else:
            stop = min(
                (i for i in (rest.find(", "), rest.find(" (")) if i >= 0),
                default=len(rest),
            )
            label, rest = rest[:stop].strip(), rest[stop:]
        if label:
            labels.append(label)
        if not rest.startswith(", "):
            break
        rest = rest[2:].lstrip()
    return labels


def _is_real_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _read_record(body: str, kind: str) -> tuple[str, str, str, str, list[str]]:
    """Read the five-field `elected · description · question · date · rejected` record."""
    body = body.lstrip(" \u2014\u2013-")
    body = body.split(" \u00b7 structured-election(", 1)[0]
    segments = [item.strip() for item in body.split(" \u00b7 ")]
    dates = [i for i, item in enumerate(segments) if _DATE_RE.fullmatch(item)]
    if not segments[0].startswith("elected ") or not dates:
        raise OriginMalformed(f"{kind} needs elected label and a date")
    at = dates[0]
    if not _is_real_date(segments[at][:10]):
        raise OriginMalformed(f"{kind} date is not a real calendar date")
    if at < 3 or at + 1 >= len(segments) or not segments[at + 1].startswith("rejected:"):
        raise OriginMalformed(f"{kind} needs description, question, date, rejected")
    label = _unwrap(segments[0][len("elected ") :])
    question = segments[at - 1]
    if question.startswith("question "):
        question = question[len("question ") :]
    description = " \u00b7 ".join(segments[1 : at - 1])
    rejected = _read_labels(segments[at + 1][len("rejected:") :])
    values = (label, _unwrap(description), _unwrap(question), segments[at][:10])
    if not rejected or not all(values):
        raise OriginMalformed(f"{kind} has an empty field")
    return (*values, rejected)


def _parse_election(origin: str) -> dict[str, Any]:
    head = re.match(r"structured-election\(([^)]+)\)", origin)
    if head is None:
        raise OriginMalformed("structured-election has no (instrument)")
    label, description, question, date, rejected = _read_record(
        origin[head.end() :], "structured-election"
    )
    return {
        "type": "structured_election",
        "instrument": head.group(1).strip(),
        "elected_label": label,
        "elected_description": description,
        "question": question,
        "date": date,
        "rejected_labels": rejected,
    }


def parse_structured_election(origin: str) -> dict[str, Any] | None:
    """Return the structured-election fields, or None when this is not one.

    A structured-election that is not well formed raises OriginMalformed.
    """
    text = origin.strip()
    if not text.startswith("structured-election("):
        return None
    return _parse_election(text)


