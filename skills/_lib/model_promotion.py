#!/usr/bin/env python3
"""model_promotion.py — a clear card grants a job; a measured miss takes it back.

`model_card.py` scores a replay and records a RECOMMENDATION: a qualifying card
sets the job `report-only` naming the card, a failing one `failed`. It never
writes `qualified`. This module is the promotion that does, and the demotion
that undoes it. Three paths, one rule each:

PROMOTE (`promote`)
    A card is CLEAR when the candidate's record holds it and `jobs[<its job>]`
    is `report-only` naming that card (a measured-miss card is never clear).
    * Not clear: refused by name, nothing written.
    * Clear, job not in `gating_jobs`: `jobs[<job>]` becomes `qualified`
      naming the card, as of today. No ask.
    * Clear, job in `gating_jobs`: nothing is written. The result is ONE banner
      item for the close: the recommendation, the card's numbers, and the five
      fields of an election (elected label, description in full, question text,
      date, rejected alternatives) for each of the two options, `Ratify` and
      `Hold`, in the `structured-election(AskUserQuestion)` form.
      `--banner-out` writes that item to a file. The session-handoff close
      renders its NEEDS-YOU banner from a markdown file it keeps; it has no
      reader for a structured item, so this module does not write there. The
      JSON item is the item.

RATIFY (`ratify`)
    The recorded answer is the five-field record the item carried, parsed by
    the structured-election grammar (the same reader an ORIGIN line's
    structured-election goes through). The job becomes
    `qualified` naming the card, as of the answer's date, only when the record
    is well formed, answers the item's question for THIS candidate, job and card,
    and elects `Ratify`, and the card is still clear. `Hold` changes nothing. A
    job that is not gating has no item to answer: it is refused (use `promote`).

DEMOTE (`demote`)
    A measured miss steps the job one down, no ask, whatever the job kind:
    `qualified` to `report-only`, `report-only` to `failed`. A job already
    `failed` (or `untested`, or absent) is refused by name: there is no step
    left. The demotion appends a card `miss-<row>` whose `source` names the row
    and the reason, carries the number `measured_miss: 1`, and points the job's
    `card` at it. A `miss-<row>` id the record already holds is refused. The
    number is what keeps a demotion card from ever being a clear card for a
    later `promote`.

A promote and a ratify first validate the whole registry as `write_document`
would (a schema-invalid registry, or a card missing a required field, is
refused by name before a banner item or a `Hold` answer is derived from it; a
demotion always writes, so `write_document` is its validation). A candidate, job or card id holding the
record delimiter `·` or a line break cannot be carried in an election record:
a gating promote and a ratify refuse it by name. A file that cannot be written
(the registry, or `--banner-out`) is a named refusal, never a traceback.

Every write is `model_card.write_document`: the whole result is validated with
`model_registry.validate_document` (an overlay merged over the shipped seed) and
the file is replaced atomically keeping its mode. A refusal leaves the file
as it was.

Python 3 stdlib only. No network, no subprocess, no model call.
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

LIB_DIR = Path(__file__).resolve().parent

_PREFIX = "model promotion: "

RATIFY = "Ratify"
HOLD = "Hold"
INSTRUMENT = "AskUserQuestion"
MISS_NUMBER = "measured_miss"
MISS_PREFIX = "miss-"
SAFE_ROW = re.compile(r"^[A-Za-z0-9._:-]+$")
DELIMITER = "·"
# The delimiter and every character `str.splitlines()` treats as a line boundary.
UNRECORDABLE = re.compile("[\u00b7\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")


class PromotionError(ValueError):
    """Raised for every refusal. The message names what failed."""


def _load_sibling(module_name: str, filename: str):
    path = LIB_DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _load_election_record():
    """The structured-election grammar beside this file, not a higher part."""
    path = (LIB_DIR / "election_record.py").resolve()
    loaded = sys.modules.get("election_record")
    recorded = getattr(loaded, "__file__", None) if loaded is not None else None
    if (
        recorded
        and Path(recorded).resolve() == path
        and hasattr(loaded, "parse_structured_election")
        and hasattr(loaded, "OriginMalformed")
    ):
        return loaded
    return _load_sibling("model_promotion_election_record", "election_record.py")



model_card = _load_sibling("model_promotion_card", "model_card.py")
model_registry = model_card.model_registry
_election_record = _load_election_record()

QUALIFIED = model_registry.QUALIFIED
REPORT_ONLY = model_registry.REPORT_ONLY
FAILED = model_registry.FAILED
CARD_KEYS = model_registry.CARD_KEYS


# --------------------------------------------------------------------------
# reading
# --------------------------------------------------------------------------


def _day(value: Any, where: str) -> str:
    if isinstance(value, str):
        try:
            if date.fromisoformat(value).isoformat() == value:
                return value
        except ValueError:
            pass
    raise PromotionError(f"{_PREFIX}{where} must be an ISO date (YYYY-MM-DD), got {value!r}")


def _read(path: Path) -> Dict[str, Any]:
    try:
        return model_registry.read_document(path)
    except model_registry.ModelRegistryError as exc:
        raise PromotionError(f"{_PREFIX}{exc}") from exc


def _record(document: Mapping[str, Any], candidate: str, where: str) -> Dict[str, Any]:
    models = document.get("models")
    if not isinstance(models, list):
        raise PromotionError(f"{_PREFIX}{where} has no 'models' array")
    for entry in models:
        if isinstance(entry, dict) and entry.get("id") == candidate:
            if not isinstance(entry.get("cards"), list) or not isinstance(entry.get("jobs"), dict):
                raise PromotionError(
                    f"{_PREFIX}{where} record {candidate!r} must carry a 'cards' array and a 'jobs' object"
                )
            return entry
    raise PromotionError(f"{_PREFIX}{where} has no record for {candidate!r}")


def _gating_jobs(document: Mapping[str, Any], where: str, job_ids: Iterable[str]) -> Tuple[str, ...]:
    try:
        whole = model_card.whole_document(document, job_ids=job_ids)
    except model_registry.ModelRegistryError as exc:
        raise PromotionError(f"{_PREFIX}{where}: {exc}") from exc
    jobs = whole.get("gating_jobs")
    if not isinstance(jobs, list):
        raise PromotionError(f"{_PREFIX}{where} has no 'gating_jobs' to decide which jobs need an ask")
    return tuple(jobs)


def _validate(path: Path, document: Mapping[str, Any], job_ids: Iterable[str]) -> None:
    """Refuse, naming the field, a registry `write_document` would refuse."""
    try:
        job_ids = tuple(job_ids)
        model_registry.validate_document(model_card.whole_document(document, job_ids=job_ids), job_ids=job_ids)
    except model_registry.ModelRegistryError as exc:
        raise PromotionError(f"{_PREFIX}the registry would refuse {path}: {exc}") from exc


def _recordable(candidate: str, job: str, card_id: str) -> None:
    """An election record is `·`-delimited text; an id that holds the delimiter
    or a line break would be read back truncated, so it is refused, not escaped."""
    for what, value in (("candidate", candidate), ("job", job), ("card", card_id)):
        if not isinstance(value, str) or UNRECORDABLE.search(value):
            raise PromotionError(
                f"{_PREFIX}the {what} id {value!r} holds the record delimiter {DELIMITER!r} or a line break, "
                "so no election record can carry it"
            )


def _clear_card(record: Mapping[str, Any], candidate: str, card_id: str) -> Tuple[Dict[str, Any], str]:
    """The card and its job, when the card is clear; otherwise a refusal."""
    card = next(
        (c for c in record["cards"] if isinstance(c, dict) and c.get("id") == card_id), None
    )
    if card is None:
        raise PromotionError(f"{_PREFIX}record {candidate!r} holds no card {card_id!r}")
    if MISS_NUMBER in card:
        raise PromotionError(
            f"{_PREFIX}card {card_id!r} of {candidate!r} is a measured miss, never a clear card"
        )
    job = card.get("job")
    entry = record["jobs"].get(job)
    status = entry.get("status") if isinstance(entry, dict) else None
    named = entry.get("card") if isinstance(entry, dict) else None
    if status != REPORT_ONLY or named != card_id:
        raise PromotionError(
            f"{_PREFIX}card {card_id!r} is not clear for {candidate!r}: jobs[{job!r}] is "
            f"{status!r} naming {named!r}; a clear card is one the job is report-only on"
        )
    return card, job


# --------------------------------------------------------------------------
# the banner item
# --------------------------------------------------------------------------


def _question(candidate: str, job: str, card_id: str) -> str:
    return f"Qualify {candidate} for the gating job {job} on card {card_id}?"


def _description(label: str, candidate: str, job: str, card_id: str) -> str:
    if label == RATIFY:
        return (
            f"Set {job} to qualified for {candidate}, naming card {card_id} as the source; "
            f"the pick may then choose it for {job}."
        )
    return (
        f"Leave {job} report-only for {candidate}; the registry does not change and the pick "
        f"still drops it for {job}."
    )


def election_record(label: str, candidate: str, job: str, card_id: str, day: str) -> str:
    """The five-field record that records `label` as the answer."""
    other = HOLD if label == RATIFY else RATIFY
    return (
        f'structured-election({INSTRUMENT}) — elected "{label}" · '
        f"{_description(label, candidate, job, card_id)} · {_question(candidate, job, card_id)} "
        f'· {day} · rejected: "{other}"'
    )


def banner_item(card: Mapping[str, Any], candidate: str, job: str, day: str) -> Dict[str, Any]:
    card_id = card["id"]
    question = _question(candidate, job, card_id)
    elections: Dict[str, Any] = {}
    for label in (RATIFY, HOLD):
        elections[label] = {
            "elected_label": label,
            "description": _description(label, candidate, job, card_id),
            "question": question,
            "date": day,
            "rejected": [HOLD if label == RATIFY else RATIFY],
            "record": election_record(label, candidate, job, card_id, day),
        }
    return {
        "kind": "gating-promotion",
        "candidate": candidate,
        "job": job,
        "card": card_id,
        "recommendation": "qualify",
        "source": card["source"],
        "numbers": {k: v for k, v in card.items() if k not in CARD_KEYS},
        "ask": question,
        "effort_minutes": 1,
        "unblocks": f"the pick may choose {candidate} for {job}",
        "default_if_unanswered": HOLD,
        "question": question,
        "options": [
            {"label": label, "description": elections[label]["description"]} for label in (RATIFY, HOLD)
        ],
        "recommended": RATIFY,
        "date": day,
        "elections": elections,
    }


# --------------------------------------------------------------------------
# the three paths
# --------------------------------------------------------------------------


def promote(
    registry_path: Any,
    candidate: str,
    card_id: str,
    *,
    job_ids: Iterable[str],
    today: Optional[str] = None,
) -> Dict[str, Any]:
    path = Path(registry_path)
    job_ids = tuple(job_ids)
    day = _day(today if today is not None else date.today().isoformat(), "the date")
    document = _read(path)
    _validate(path, document, job_ids)
    updated = copy.deepcopy(document)
    record = _record(updated, candidate, str(path))
    card, job = _clear_card(record, candidate, card_id)
    if job in _gating_jobs(updated, str(path), job_ids):
        _recordable(candidate, job, card_id)
        return {
            "result": "banner",
            "written": False,
            "candidate": candidate,
            "job": job,
            "card": card_id,
            "item": banner_item(card, candidate, job, day),
        }
    record["jobs"][job] = {"status": QUALIFIED, "as_of": day, "card": card_id}
    _write(path, updated, job_ids)
    return {
        "result": "qualified",
        "written": True,
        "candidate": candidate,
        "job": job,
        "card": card_id,
        "as_of": day,
    }


def ratify(
    registry_path: Any,
    candidate: str,
    card_id: str,
    answer: str,
    *,
    job_ids: Iterable[str],
) -> Dict[str, Any]:
    path = Path(registry_path)
    job_ids = tuple(job_ids)
    if not isinstance(answer, str):
        raise PromotionError(f"{_PREFIX}the recorded answer must be text")
    text = answer.strip()
    if text.startswith("ORIGIN:"):
        text = text[len("ORIGIN:"):].strip()
    try:
        parsed = _election_record.parse_structured_election(text)
    except _election_record.OriginMalformed as exc:
        raise PromotionError(f"{_PREFIX}the recorded answer is malformed: {exc}") from exc
    if (
        parsed is None
        or parsed.get("type") != "structured_election"
        or parsed.get("instrument") != INSTRUMENT
    ):
        raise PromotionError(
            f"{_PREFIX}the recorded answer must be a structured-election({INSTRUMENT}) record"
        )
    document = _read(path)
    _validate(path, document, job_ids)
    updated = copy.deepcopy(document)
    record = _record(updated, candidate, str(path))
    _, job = _clear_card(record, candidate, card_id)
    if job not in _gating_jobs(updated, str(path), job_ids):
        raise PromotionError(
            f"{_PREFIX}{job!r} is not a gating job, so there is no item to answer — promote it"
        )
    _recordable(candidate, job, card_id)
    expected = _question(candidate, job, card_id)
    if parsed["question"] != expected:
        raise PromotionError(
            f"{_PREFIX}the recorded answer is for the question {parsed['question']!r}, not {expected!r}"
        )
    label = parsed["elected_label"]
    if label == HOLD:
        return {
            "result": "held",
            "written": False,
            "candidate": candidate,
            "job": job,
            "card": card_id,
        }
    if label != RATIFY:
        raise PromotionError(f"{_PREFIX}the recorded answer elects {label!r}, not {RATIFY!r} or {HOLD!r}")
    record["jobs"][job] = {"status": QUALIFIED, "as_of": parsed["date"], "card": card_id}
    _write(path, updated, job_ids)
    return {
        "result": "qualified",
        "written": True,
        "candidate": candidate,
        "job": job,
        "card": card_id,
        "as_of": parsed["date"],
    }


STEP_DOWN = {QUALIFIED: REPORT_ONLY, REPORT_ONLY: FAILED}


def demote(
    registry_path: Any,
    candidate: str,
    job: str,
    row: str,
    day: str,
    reason: str,
    *,
    job_ids: Iterable[str],
) -> Dict[str, Any]:
    path = Path(registry_path)
    job_ids = tuple(job_ids)
    day = _day(day, "the date")
    if not isinstance(row, str) or not SAFE_ROW.fullmatch(row):
        raise PromotionError(f"{_PREFIX}the row id must be a plain token (letters, digits, . _ : -), got {row!r}")
    if not isinstance(reason, str) or not reason.strip():
        raise PromotionError(f"{_PREFIX}a demotion needs a reason")
    document = _read(path)
    updated = copy.deepcopy(document)
    record = _record(updated, candidate, str(path))
    entry = record["jobs"].get(job)
    status = entry.get("status") if isinstance(entry, dict) else None
    if status not in STEP_DOWN:
        raise PromotionError(
            f"{_PREFIX}{candidate!r} has nothing to demote for {job!r}: its status is {status!r}, "
            f"and only {sorted(STEP_DOWN)} step down"
        )
    card_id = f"{MISS_PREFIX}{row}"
    if any(isinstance(c, dict) and c.get("id") == card_id for c in record["cards"]):
        raise PromotionError(
            f"{_PREFIX}record {candidate!r} already holds a card {card_id!r} — "
            "a miss is recorded once per row; a stored card is never replaced"
        )
    record["cards"].append(
        {
            "id": card_id,
            "job": job,
            "as_of": day,
            "source": f"measured miss on {row}: {reason.strip()}",
            MISS_NUMBER: 1,
        }
    )
    record["jobs"][job] = {"status": STEP_DOWN[status], "as_of": day, "card": card_id}
    _write(path, updated, job_ids)
    return {
        "result": "demoted",
        "written": True,
        "candidate": candidate,
        "job": job,
        "row": row,
        "from": status,
        "to": STEP_DOWN[status],
        "card": card_id,
        "as_of": day,
    }


def _write(path: Path, updated: Mapping[str, Any], job_ids: Iterable[str]) -> None:
    try:
        model_card.write_document(path, updated, job_ids=job_ids)
    except model_card.ModelCardError as exc:
        raise PromotionError(f"{_PREFIX}{exc}") from exc
    except OSError as exc:
        raise PromotionError(f"{_PREFIX}the registry {path} cannot be written ({exc}); it is unchanged") from exc


def _write_banner(path: str, item: Mapping[str, Any]) -> None:
    try:
        Path(path).write_text(json.dumps(item, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        raise PromotionError(f"{_PREFIX}the banner file {path} cannot be written ({exc})") from exc


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="model_promotion.py",
        description="Promote a clear card to qualified, ratify a gating promotion, or demote a measured miss.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--registry", required=True, help="the registry file (the baseline or an overlay)")
        p.add_argument("--candidate", required=True, help="the candidate's registry record id")

    p_promote = sub.add_parser("promote", help="flip a clear non-gating card, or print the banner item for a gating one")
    common(p_promote)
    p_promote.add_argument("--card", required=True)
    p_promote.add_argument("--date", default=None, help="the date to record (default: today)")
    p_promote.add_argument("--banner-out", default=None, help="write the banner item to this file when there is one")

    p_ratify = sub.add_parser("ratify", help="flip a gating job on the recorded answer")
    common(p_ratify)
    p_ratify.add_argument("--card", required=True)
    answer = p_ratify.add_mutually_exclusive_group(required=True)
    answer.add_argument("--record", help="the five-field election record")
    answer.add_argument("--record-file", help="a file holding the five-field election record")

    p_demote = sub.add_parser("demote", help="step a job one down on a measured miss")
    common(p_demote)
    p_demote.add_argument("--job", required=True)
    p_demote.add_argument("--row", required=True)
    p_demote.add_argument("--date", required=True)
    p_demote.add_argument("--reason", required=True)

    args = parser.parse_args(argv)
    try:
        job_ids = model_card._job_ids()
        if args.command == "promote":
            result = promote(args.registry, args.candidate, args.card, job_ids=job_ids, today=args.date)
            if result["result"] == "banner" and args.banner_out is not None:
                _write_banner(args.banner_out, result["item"])
        elif args.command == "ratify":
            if args.record is not None:
                text = args.record
            else:
                try:
                    text = Path(args.record_file).read_text(encoding="utf-8")
                except (OSError, UnicodeError) as exc:
                    raise PromotionError(f"{_PREFIX}the record file {args.record_file} cannot be read ({exc})") from exc
            result = ratify(args.registry, args.candidate, args.card, text, job_ids=job_ids)
        else:
            result = demote(
                args.registry, args.candidate, args.job, args.row, args.date, args.reason, job_ids=job_ids
            )
    except (PromotionError, model_card.ModelCardError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
