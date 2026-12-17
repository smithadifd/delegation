#!/usr/bin/env python3
"""model_card.py — the model card verdict is computed, not judged.

A candidate reviewer is replayed against an incumbent over the same rounds. This
module turns that replay into a model card and a verdict, and writes both into
the candidate's record in the model registry (`model_registry.py`). Every number
comes from two stored files; nothing here decides whether two findings are the
same finding.

INPUTS
------
A directory holding `replay.json` and `hits.json`.

`replay.json`:
    {"version": 1,
     "candidate": "<registry record id>", "incumbent": "<id>", "comparison": "<id>",
     "job": "review",
     "card": {"id": "...", "as_of": "2026-10-12", "source": "..."},
     "rounds": [
       {"id": "EH7-r2", "class": "guard",
        "incumbent":  {"verdict": "REQUEST_CHANGES", "findings": [<finding>, ...]},
        "candidate":  {"verdict": "APPROVE",         "findings": [<finding>, ...]},
        "comparison": {"verdict": "...", "findings": [...]}  or  null}]}
    <finding> = {"id": "S1", "severity": "BUG", "location": "path:line", "summary": "..."}

`hits.json`: the matching, kept as data. Each entry says one reviewer's finding
matches one incumbent finding in one round, and why:
    {"version": 1,
     "candidate":  [{"round": "EH7-r2", "incumbent": "S1", "finding": "G2", "basis": "..."}],
     "comparison": [...]}

A verdict is `APPROVE`, `APPROVE_WITH_FINDINGS` or `REQUEST_CHANGES`; the first
two are an approval, the third a rejection. A round class is `guard`, `code` or
`light`. A round whose `comparison` is null was not reviewed by the comparison
reviewer; the comparison metrics then cover only the rounds it did review.

METRICS
-------
* recall of the incumbent's BUGs: the incumbent BUGs a hit names, where the
  reviewer rated the matching finding BUG, over all incumbent BUGs. A match the
  reviewer rated NIT is counted apart (`bugs_found_incl_nit`).
* verdict agreement: rounds where the reviewer's approve/reject side equals the
  incumbent's.
* false positives: the reviewer's BUG findings that no hit names.
* the same recall and agreement for the comparison reviewer (fresh Claude).

THE BAR (judgment jobs)
-----------------------
`qualify` only when BOTH hold; otherwise `not-qualify`.
* the candidate finds at least half the incumbent's BUGs over every round; and
* on guard rows it is no worse than the comparison reviewer, counted on the
  guard rounds the comparison reviewer also reviewed (so both sides are over
  the same BUGs).

THE WRITE
---------
`write_card` puts the card into the candidate's `cards` and sets
`jobs[<job>]` to `report-only` (qualify) or `failed` (not-qualify), naming the
card. The scorer records a recommendation, never a qualification: it never
writes `qualified`, so a gating job stays closed to the candidate until the
ratified promotion sets it. A job already `qualified` is left exactly as it was
(status, `as_of` and `card`) whatever the verdict: a computed card never changes
a ratified entry. The new card is still appended, so the recommendation is
recorded beside the ratified one. A card id the record already holds is refused
by name, never replaced. The result is validated by
`model_registry.validate_document` before anything is written, and the file is
replaced atomically, keeping its permission bits. A missing or malformed
input, a record that is not there, a card id already in use, or a result the registry refuses is a
`ModelCardError` naming the field; nothing is scored as zero and nothing is
half-written.

Python 3 stdlib only. No network, no subprocess, no model call.
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import stat
import sys
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

LIB_DIR = Path(__file__).resolve().parent

REPLAY_FILE = "replay.json"
HITS_FILE = "hits.json"
SUPPORTED_VERSION = 1

BUG = "BUG"
NIT = "NIT"
SEVERITIES = (BUG, NIT)
APPROVE_SIDE = "approve"
REJECT_SIDE = "reject"
VERDICT_SIDES = {
    "APPROVE": APPROVE_SIDE,
    "APPROVE_WITH_FINDINGS": APPROVE_SIDE,
    "REQUEST_CHANGES": REJECT_SIDE,
}
GUARD = "guard"
CLASSES = (GUARD, "code", "light")

QUALIFY = "qualify"
NOT_QUALIFY = "not-qualify"
# A computed card is a recommendation: `qualify` is recorded as `report-only`, never
# `qualified` (only the ratified promotion sets that).
STATUS_FOR_VERDICT = {QUALIFY: "report-only", NOT_QUALIFY: "failed"}
KEPT_STATUS = "qualified"

# The bar: the candidate finds at least RECALL_BAR_NUM / RECALL_BAR_DEN of the
# incumbent's BUGs. Compared in integers, so "exactly half" is exact.
RECALL_BAR_NUM = 1
RECALL_BAR_DEN = 2

_PREFIX = "model card: "


class ModelCardError(ValueError):
    """Raised for every missing, malformed or inconsistent input. The message
    names the file and field that failed."""


def _load_sibling(module_name: str, filename: str):
    path = LIB_DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


model_registry = _load_sibling("model_card_registry", "model_registry.py")


# --------------------------------------------------------------------------
# the stored inputs
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    id: str
    severity: str


@dataclass(frozen=True)
class Review:
    side: str
    findings: Tuple[Finding, ...]


@dataclass(frozen=True)
class Round:
    id: str
    klass: str
    incumbent: Review
    candidate: Review
    comparison: Optional[Review]


Hit = Tuple[str, str, str]  # (round id, incumbent finding id, reviewer finding id)


@dataclass(frozen=True)
class Replay:
    candidate: str
    incumbent: str
    comparison: str
    job: str
    card_id: str
    as_of: str
    source: str
    rounds: Tuple[Round, ...]
    candidate_hits: Tuple[Hit, ...]
    comparison_hits: Tuple[Hit, ...]


def _read_object(path: Path) -> Dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ModelCardError(f"{_PREFIX}the input file {path} is missing") from exc
    except (OSError, UnicodeError) as exc:
        raise ModelCardError(f"{_PREFIX}the input file {path} cannot be read ({exc})") from exc
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ModelCardError(f"{_PREFIX}{path} is not valid JSON ({exc})") from exc
    if not isinstance(value, dict):
        raise ModelCardError(
            f"{_PREFIX}{path} must be a JSON object, got {type(value).__name__}"
        )
    return value


def _mapping(value: Any, where: str, required: Sequence[str], optional: Sequence[str] = ()) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise ModelCardError(f"{_PREFIX}{where} must be a JSON object, got {type(value).__name__}")
    for key in required:
        if key not in value:
            raise ModelCardError(f"{_PREFIX}{where} is missing required field '{key}'")
    unknown = sorted(key for key in value if key not in required and key not in optional)
    if unknown:
        raise ModelCardError(
            f"{_PREFIX}{where} has unknown field(s) {unknown} — allowed fields are "
            f"{sorted(list(required) + list(optional))}"
        )
    return value


def _string(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ModelCardError(f"{_PREFIX}{where} must be a non-empty string, got {value!r}")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ModelCardError(
            f"{_PREFIX}{where} must be text that encodes as UTF-8, got {value!r}"
        ) from exc
    return value


def _array(value: Any, where: str) -> List[Any]:
    if not isinstance(value, list):
        raise ModelCardError(f"{_PREFIX}{where} must be a JSON array, got {type(value).__name__}")
    return value


def _version(doc: Mapping[str, Any], where: str) -> None:
    version = doc["version"]
    if isinstance(version, bool) or version != SUPPORTED_VERSION:
        raise ModelCardError(
            f"{_PREFIX}{where}.version {version!r} is not supported — this reader "
            f"understands version {SUPPORTED_VERSION}"
        )


def _iso_date(value: Any, where: str) -> str:
    text = _string(value, where)
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ModelCardError(f"{_PREFIX}{where} must be an ISO date, got {value!r}") from exc
    if parsed.isoformat() != text:
        raise ModelCardError(f"{_PREFIX}{where} must be an ISO date, got {value!r}")
    return text


def _review(raw: Any, where: str) -> Review:
    review = _mapping(raw, where, ("verdict", "findings"))
    verdict = _string(review["verdict"], f"{where}.verdict")
    if verdict not in VERDICT_SIDES:
        raise ModelCardError(
            f"{_PREFIX}{where}.verdict must be one of {sorted(VERDICT_SIDES)}, got {verdict!r}"
        )
    findings: List[Finding] = []
    seen = set()
    for index, item in enumerate(_array(review["findings"], f"{where}.findings")):
        item_where = f"{where}.findings[{index}]"
        finding = _mapping(item, item_where, ("id", "severity", "summary"), ("location",))
        finding_id = _string(finding["id"], f"{item_where}.id")
        severity = _string(finding["severity"], f"{item_where}.severity")
        if severity not in SEVERITIES:
            raise ModelCardError(
                f"{_PREFIX}{item_where}.severity must be one of {list(SEVERITIES)}, got {severity!r}"
            )
        _string(finding["summary"], f"{item_where}.summary")
        if "location" in finding:
            _string(finding["location"], f"{item_where}.location")
        if finding_id in seen:
            raise ModelCardError(f"{_PREFIX}{where}.findings declares the id {finding_id!r} twice")
        seen.add(finding_id)
        findings.append(Finding(id=finding_id, severity=severity))
    return Review(side=VERDICT_SIDES[verdict], findings=tuple(findings))


def _round(raw: Any, index: int) -> Round:
    where = f"{REPLAY_FILE} rounds[{index}]"
    entry = _mapping(raw, where, ("id", "class", "incumbent", "candidate", "comparison"))
    round_id = _string(entry["id"], f"{where}.id")
    where = f"{REPLAY_FILE} round {round_id!r}"
    klass = _string(entry["class"], f"{where}.class")
    if klass not in CLASSES:
        raise ModelCardError(f"{_PREFIX}{where}.class must be one of {list(CLASSES)}, got {klass!r}")
    comparison = entry["comparison"]
    return Round(
        id=round_id,
        klass=klass,
        incumbent=_review(entry["incumbent"], f"{where}.incumbent"),
        candidate=_review(entry["candidate"], f"{where}.candidate"),
        comparison=None if comparison is None else _review(comparison, f"{where}.comparison"),
    )


def _hits(raw: Any, which: str, rounds: Mapping[str, Round]) -> Tuple[Hit, ...]:
    hits: List[Hit] = []
    for index, item in enumerate(_array(raw, f"{HITS_FILE} {which}")):
        where = f"{HITS_FILE} {which}[{index}]"
        hit = _mapping(item, where, ("round", "incumbent", "finding", "basis"))
        round_id = _string(hit["round"], f"{where}.round")
        incumbent_id = _string(hit["incumbent"], f"{where}.incumbent")
        finding_id = _string(hit["finding"], f"{where}.finding")
        _string(hit["basis"], f"{where}.basis")
        found = rounds.get(round_id)
        if found is None:
            raise ModelCardError(f"{_PREFIX}{where}.round names {round_id!r}, which is not a round in {REPLAY_FILE}")
        review = getattr(found, which)
        if review is None:
            raise ModelCardError(
                f"{_PREFIX}{where} names round {round_id!r}, which the {which} reviewer did not review"
            )
        if incumbent_id not in {f.id for f in found.incumbent.findings}:
            raise ModelCardError(
                f"{_PREFIX}{where}.incumbent names {incumbent_id!r}, which is not an incumbent finding of round {round_id!r}"
            )
        if finding_id not in {f.id for f in review.findings}:
            raise ModelCardError(
                f"{_PREFIX}{where}.finding names {finding_id!r}, which is not a {which} finding of round {round_id!r}"
            )
        triple = (round_id, incumbent_id, finding_id)
        if triple in hits:
            raise ModelCardError(f"{_PREFIX}{where} repeats the hit {list(triple)}")
        hits.append(triple)
    return tuple(hits)


def load_replay(directory: Union[str, Path]) -> Replay:
    """Read and validate the two input files in `directory`."""
    directory = Path(directory)
    replay = _read_object(directory / REPLAY_FILE)
    hits = _read_object(directory / HITS_FILE)
    _mapping(
        replay, REPLAY_FILE,
        ("version", "candidate", "incumbent", "comparison", "job", "card", "rounds"),
    )
    _mapping(hits, HITS_FILE, ("version", "candidate", "comparison"))
    _version(replay, REPLAY_FILE)
    _version(hits, HITS_FILE)
    models = [_string(replay[key], f"{REPLAY_FILE}.{key}") for key in ("candidate", "incumbent", "comparison")]
    if len(set(models)) != 3:
        raise ModelCardError(
            f"{_PREFIX}{REPLAY_FILE} must name three different models for candidate, incumbent and comparison, got {models}"
        )
    job = _string(replay["job"], f"{REPLAY_FILE}.job")
    card = _mapping(replay["card"], f"{REPLAY_FILE}.card", ("id", "as_of", "source"))
    card_id = _string(card["id"], f"{REPLAY_FILE}.card.id")
    as_of = _iso_date(card["as_of"], f"{REPLAY_FILE}.card.as_of")
    source = _string(card["source"], f"{REPLAY_FILE}.card.source")
    raw_rounds = _array(replay["rounds"], f"{REPLAY_FILE}.rounds")
    if not raw_rounds:
        raise ModelCardError(f"{_PREFIX}{REPLAY_FILE}.rounds is empty — there is nothing to score")
    rounds: Dict[str, Round] = {}
    for index, raw in enumerate(raw_rounds):
        parsed = _round(raw, index)
        if parsed.id in rounds:
            raise ModelCardError(f"{_PREFIX}{REPLAY_FILE} declares the round {parsed.id!r} twice")
        rounds[parsed.id] = parsed
    return Replay(
        candidate=models[0],
        incumbent=models[1],
        comparison=models[2],
        job=job,
        card_id=card_id,
        as_of=as_of,
        source=source,
        rounds=tuple(rounds.values()),
        candidate_hits=_hits(hits["candidate"], "candidate", rounds),
        comparison_hits=_hits(hits["comparison"], "comparison", rounds),
    )


# --------------------------------------------------------------------------
# the numbers
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Tally:
    rounds: int
    incumbent_bugs: int
    found: int
    found_any_severity: int
    bug_claims: int
    false_positives: int
    agreed: int
    rejected_rounds: int
    rejected_flagged: int


def tally(rounds: Iterable[Round], which: str, hits: Iterable[Hit]) -> Tally:
    """Count one reviewer (`candidate` or `comparison`) over `rounds`, every one
    of which that reviewer must have reviewed."""
    by_round: Dict[str, List[Tuple[str, str]]] = {}
    for round_id, incumbent_id, finding_id in hits:
        by_round.setdefault(round_id, []).append((incumbent_id, finding_id))
    totals = dict.fromkeys(Tally.__dataclass_fields__, 0)
    for current in rounds:
        review = getattr(current, which)
        incumbent_bugs = {f.id for f in current.incumbent.findings if f.severity == BUG}
        severity = {f.id: f.severity for f in review.findings}
        pairs = by_round.get(current.id, [])
        claims = {fid for fid, sev in severity.items() if sev == BUG}
        totals["rounds"] += 1
        totals["incumbent_bugs"] += len(incumbent_bugs)
        totals["found_any_severity"] += len({inc for inc, _ in pairs if inc in incumbent_bugs})
        totals["found"] += len({inc for inc, fid in pairs if inc in incumbent_bugs and severity[fid] == BUG})
        totals["bug_claims"] += len(claims)
        totals["false_positives"] += len(claims - {fid for _, fid in pairs})
        if review.side == current.incumbent.side:
            totals["agreed"] += 1
        if current.incumbent.side == REJECT_SIDE:
            totals["rejected_rounds"] += 1
            if review.side == REJECT_SIDE:
                totals["rejected_flagged"] += 1
    return Tally(**totals)


def _ratio(numerator: int, denominator: int, what: str) -> float:
    if denominator == 0:
        raise ModelCardError(f"{_PREFIX}{what} has no denominator in the stored rounds, so it cannot be scored")
    return round(numerator / denominator, 4)


def _percent(numerator: int, denominator: int) -> str:
    return f"{round(100 * numerator / denominator)}%"


@dataclass(frozen=True)
class Scored:
    verdict: str
    reasons: Tuple[str, ...]
    numbers: Mapping[str, Union[int, float]]
    by_class: Mapping[str, Tally]


def score(replay: Replay) -> Scored:
    """Compute the card numbers and the verdict from a loaded replay."""
    rounds = replay.rounds
    reviewed = [r for r in rounds if r.comparison is not None]
    guard = [r for r in rounds if r.klass == GUARD]
    paired_guard = [r for r in guard if r.comparison is not None]

    mine = tally(rounds, "candidate", replay.candidate_hits)
    mine_guard = tally(guard, "candidate", replay.candidate_hits)
    mine_paired_guard = tally(paired_guard, "candidate", replay.candidate_hits)
    theirs = tally(reviewed, "comparison", replay.comparison_hits)
    theirs_paired_guard = tally(paired_guard, "comparison", replay.comparison_hits)

    if mine.incumbent_bugs == 0:
        raise ModelCardError(f"{_PREFIX}the incumbent has no BUG in any stored round, so recall has no denominator")
    if mine_guard.incumbent_bugs == 0:
        raise ModelCardError(f"{_PREFIX}the incumbent has no BUG in any guard round, so guard recall has no denominator")
    if not reviewed:
        raise ModelCardError(f"{_PREFIX}the comparison reviewer reviewed no round, so there is nothing to compare with")
    if theirs_paired_guard.incumbent_bugs == 0:
        raise ModelCardError(
            f"{_PREFIX}no guard round carries both a comparison review and an incumbent BUG, "
            "so the guard-row comparison has no denominator"
        )

    recall_met = mine.found * RECALL_BAR_DEN >= mine.incumbent_bugs * RECALL_BAR_NUM
    guard_met = mine_paired_guard.found >= theirs_paired_guard.found
    verdict = QUALIFY if recall_met and guard_met else NOT_QUALIFY

    mine_guard_rounds = mine_guard.rounds
    numbers: Dict[str, Union[int, float]] = {
        "rounds": mine.rounds,
        "incumbent_bugs": mine.incumbent_bugs,
        "bugs_found": mine.found,
        "bug_recall": _ratio(mine.found, mine.incumbent_bugs, "recall"),
        "bugs_found_incl_nit": mine.found_any_severity,
        "bug_recall_incl_nit": _ratio(mine.found_any_severity, mine.incumbent_bugs, "recall counting NIT-rated matches"),
        "bug_claims": mine.bug_claims,
        "false_positives": mine.false_positives,
        "verdict_agreed": mine.agreed,
        "verdict_agreement": _ratio(mine.agreed, mine.rounds, "verdict agreement"),
        "rejected_rounds": mine.rejected_rounds,
        "rejected_flagged": mine.rejected_flagged,
        "guard_rounds": mine_guard_rounds,
        "guard_incumbent_bugs": mine_guard.incumbent_bugs,
        "guard_bugs_found": mine_guard.found,
        "guard_bug_recall": _ratio(mine_guard.found, mine_guard.incumbent_bugs, "guard recall"),
        "guard_verdict_agreed": mine_guard.agreed,
        "guard_verdict_agreement": _ratio(mine_guard.agreed, mine_guard_rounds, "guard verdict agreement"),
        "guard_rejected_rounds": mine_guard.rejected_rounds,
        "guard_rejected_flagged": mine_guard.rejected_flagged,
        "paired_guard_incumbent_bugs": theirs_paired_guard.incumbent_bugs,
        "paired_guard_bugs_found": mine_paired_guard.found,
        "comparison_rounds": theirs.rounds,
        "comparison_incumbent_bugs": theirs.incumbent_bugs,
        "comparison_bugs_found": theirs.found,
        "comparison_bug_recall": _ratio(theirs.found, theirs.incumbent_bugs, "comparison recall"),
        "comparison_verdict_agreed": theirs.agreed,
        "comparison_verdict_agreement": _ratio(theirs.agreed, theirs.rounds, "comparison verdict agreement"),
        "comparison_paired_guard_bugs_found": theirs_paired_guard.found,
    }
    reasons = (
        f"{replay.candidate} finds {mine.found} of {mine.incumbent_bugs} {replay.incumbent} BUGs "
        f"({_percent(mine.found, mine.incumbent_bugs)}); the bar is at least half — "
        + ("met" if recall_met else "missed"),
        f"on the {theirs_paired_guard.incumbent_bugs} guard-row BUGs in rounds {replay.comparison} also reviewed, "
        f"{replay.candidate} finds {mine_paired_guard.found} and {replay.comparison} finds {theirs_paired_guard.found}; "
        "the bar is no worse than the comparison reviewer — "
        + ("met" if guard_met else "missed"),
    )
    by_class = {
        klass: tally([r for r in rounds if r.klass == klass], "candidate", replay.candidate_hits)
        for klass in CLASSES
        if any(r.klass == klass for r in rounds)
    }
    return Scored(verdict=verdict, reasons=reasons, numbers=numbers, by_class=by_class)


def card_for(replay: Replay, scored: Scored) -> Dict[str, Any]:
    """The registry card: its four fields, then the numbers."""
    card: Dict[str, Any] = {
        "id": replay.card_id,
        "job": replay.job,
        "as_of": replay.as_of,
        "source": replay.source,
    }
    card.update(scored.numbers)
    return card


# --------------------------------------------------------------------------
# the write
# --------------------------------------------------------------------------

# The registry file keeps these short lists on one line.
_INLINE_LIST_KEYS = ("iteration", "surfaces")


def _dump(value: Any, indent: int, key: Optional[str]) -> str:
    pad = "  " * indent
    if isinstance(value, dict) and value:
        inner = ",\n".join(
            f'{pad}  {json.dumps(k, ensure_ascii=False)}: {_dump(v, indent + 1, k)}' for k, v in value.items()
        )
        return "{\n" + inner + "\n" + pad + "}"
    if isinstance(value, list) and value:
        if key in _INLINE_LIST_KEYS:
            return json.dumps(value, ensure_ascii=False)
        inner = ",\n".join(f"{pad}  {_dump(v, indent + 1, None)}" for v in value)
        return "[\n" + inner + "\n" + pad + "]"
    return json.dumps(value, ensure_ascii=False)


def dump_registry(document: Mapping[str, Any]) -> str:
    """Serialise a registry document in the shipped file's layout, so rewriting
    an unchanged document reproduces the file byte for byte."""
    return _dump(document, 0, None) + "\n"


def record_card(
    document: Mapping[str, Any], replay: Replay, scored: Scored, where: str
) -> Dict[str, Any]:
    """A copy of `document` with the card and the recommendation written into
    the candidate's record. `where` names the file for the refusals."""
    updated = copy.deepcopy(dict(document))
    models = updated.get("models")
    if not isinstance(models, list):
        raise ModelCardError(f"{_PREFIX}{where} has no 'models' array to write the card into")
    positions = [
        index for index, entry in enumerate(models)
        if isinstance(entry, dict) and entry.get("id") == replay.candidate
    ]
    if not positions:
        raise ModelCardError(
            f"{_PREFIX}{where} has no record for {replay.candidate!r} — add the record before scoring into it"
        )
    record = models[positions[0]]
    cards = record.get("cards")
    jobs = record.get("jobs")
    if not isinstance(cards, list) or not isinstance(jobs, dict):
        raise ModelCardError(
            f"{_PREFIX}{where} record {replay.candidate!r} must carry a 'cards' array and a 'jobs' object"
        )
    card = card_for(replay, scored)
    if any(isinstance(existing, dict) and existing.get("id") == replay.card_id for existing in cards):
        raise ModelCardError(
            f"{_PREFIX}{where} record {replay.candidate!r} already holds a card {replay.card_id!r} — "
            "score under a new card id; a stored card is never replaced"
        )
    cards.append(card)
    existing_job = jobs.get(replay.job)
    ratified = isinstance(existing_job, dict) and existing_job.get("status") == KEPT_STATUS
    if not ratified:
        jobs[replay.job] = {
            "status": STATUS_FOR_VERDICT[scored.verdict],
            "as_of": replay.as_of,
            "card": replay.card_id,
        }
    return updated


def write_card(
    registry_path: Union[str, Path],
    replay: Replay,
    scored: Scored,
    *,
    job_ids: Iterable[str],
) -> None:
    """Write the card and its recommendation into the candidate's record in the
    registry file at `registry_path` (a full registry, baseline, or overlay). The
    result is validated first; on any refusal the file is left as it was."""
    path = Path(registry_path)
    try:
        document = model_registry.read_document(path)
    except model_registry.ModelRegistryError as exc:
        raise ModelCardError(f"{_PREFIX}{exc}") from exc
    write_document(path, record_card(document, replay, scored, str(path)), job_ids=job_ids)


def whole_document(document: Mapping[str, Any], *, job_ids: Iterable[str]) -> Dict[str, Any]:
    """A file carrying `gating_jobs` is a full registry. A baseline or overlay
    is merged over shipped policy and the required per-person baseline."""
    if "gating_jobs" in document:
        return dict(document)
    return model_registry.merge_documents(
        model_registry.read_defaults_document(job_ids=job_ids), document
    )


def write_document(
    registry_path: Union[str, Path], updated: Mapping[str, Any], *, job_ids: Iterable[str]
) -> None:
    """Validate `updated` as the whole result for the registry file at
    `registry_path`, then replace the file atomically, keeping its permission
    bits. On any refusal the file is left as it was."""
    path = Path(registry_path)
    try:
        job_ids = tuple(job_ids)
        model_registry.validate_document(whole_document(updated, job_ids=job_ids), job_ids=job_ids)
    except model_registry.ModelRegistryError as exc:
        raise ModelCardError(f"{_PREFIX}the registry would refuse the result for {path}: {exc}") from exc
    mode = stat.S_IMODE(path.stat().st_mode)
    handle, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as temp:
            temp.write(dump_registry(updated))
        os.chmod(temp_name, mode)
        os.replace(temp_name, path)
    except BaseException:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
        raise


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _job_ids() -> Tuple[str, ...]:
    pool_config = _load_sibling("model_card_pool_config", "pool_config.py")
    try:
        config = pool_config.load_pool_config(
            model_selection_guard=Path(__file__).resolve().parents[2] / "scripts" / "model-selection.sh"
        )
    except pool_config.PoolConfigError as exc:
        raise ModelCardError(f"{_PREFIX}{exc}") from exc
    return model_registry.job_ids_and_pools(config)[0]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="model_card.py",
        description="Score a candidate reviewer's stored replay into a model card and a verdict.",
    )
    parser.add_argument("inputs", help="a directory holding replay.json and hits.json")
    parser.add_argument(
        "--registry",
        default=None,
        help="a registry file to write the card and recommendation into (qualify is recorded as report-only, never qualified; a job already qualified stays qualified); without it nothing is written",
    )
    args = parser.parse_args(argv)
    try:
        replay = load_replay(args.inputs)
        scored = score(replay)
        if args.registry is not None:
            write_card(args.registry, replay, scored, job_ids=_job_ids())
    except ModelCardError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(
        {
            "candidate": replay.candidate,
            "job": replay.job,
            "verdict": scored.verdict,
            "reasons": list(scored.reasons),
            "card": card_for(replay, scored),
            "written": args.registry is not None,
        },
        indent=2,
    ))
    return 0


if __name__ == "__main__":
    sys.exit(main())
