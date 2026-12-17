#!/usr/bin/env python3
"""model_registry.py — the model registry: one record per model, and the
qualification the pick reads.

The registry answers "which model may do this job" as data. Each record names a
model (`id`, `family`, `provider`, `billing`), optionally its context window and
a dated `price`, the data-use screen (`data_use`, always dated), the cards that
measured it (`cards`), and its qualification per job (`jobs`). `hints` carry
vendor cards the pick never reads. The shipped `model-registry.json` owns policy
and carries no records. The required per-person `model-registry-defaults.json`
baseline and optional `model-registry.json` overlay use the existing toolkit
override lookup in `overrides.py`.

RECORD
------
    {"id": "vendor-x/model-1", "family": "family-x",
     "provider": "vendor-x", "billing": "quota",
     "context_window": 1000000,
     "price": {"usd_per_mtok": 4.0, "as_of": "2026-10-17",
               "source": "...", "method": "catalog"},
     "data_use": {"decision": null, "source": "unscreened", "as_of": "2026-10-23"},
     "jobs": {"review": {"status": "qualified", "as_of": "2026-10-23", "card": null}},
     "cards": [{"id": "...", "job": "review", "as_of": "2026-10-12",
                "source": "...", "bug_recall": 0.08}],
     "hints": [{"source": "vendor-page", "as_of": "2026-10-17", "note": "..."}]}

Required: `id`, `family`, `provider`, `billing` (`quota` or `api`), `data_use`
(`decision` null or a string, `source`, and `as_of`, an ISO date even when the
decision is null), `jobs`, `cards`. Optional: `context_window`, `price`, `hints`.
Every other key is refused by name.

* A job id is one of the work-kind ids the pool configuration declares, never
  anything else. A status is `qualified`, `report-only`, `failed` or `untested`.
  A `jobs` entry names its card id or null; a non-null card id must be one of
  that record's `cards`, and that card's `job` must be the job it qualifies.
* A card is `id`, `job`, `as_of`, `source` plus free numbers (any other key must
  hold a number).
* A `price` is `usd_per_mtok` and `as_of` (the pool configuration's dated field),
  plus `source` and `method`: `catalog`, `catalog-zero`, `vendor-page`,
  `models-api` or `hand`.
* `gating_jobs` (top level) lists the jobs a model may do only when `qualified`.
  For any other job `report-only` also passes. The shipped file owns it; an
  overlay cannot carry it.

POOL CONSISTENCY
----------------
When the caller passes `model_pools` (model id to `(pool id, billing)`, from the
pool configuration), a record whose `billing` differs from its pool's is
refused, as is one whose `provider` differs from the provider its own id names
(the part before `/`; `anthropic` for a bare `claude-*` id) or from another
record in the same pool.

OVERLAY
-------
`load_model_registry()` reads shipped policy, the required baseline, then the
optional overlay (missing means no overlay). Each merges per record `id`: an
existing id replaces the whole record, a new id is appended. A missing,
unreadable or invalid baseline refuses by path, before the overlay is read.
An explicit defaults path skips baseline discovery; explicit `None` as the
overlay argument suppresses only the overlay. Both merge and validation
grammars remain the same.

THE PICK
--------
`qualification_filter(registry, work_kind, model_ids)` keeps a model for a work
kind only when the registry holds a record for it whose `jobs[kind].status` is
`qualified`, or `report-only` for a kind that is not gating. A model with no
record, no entry for the kind, or any other status is dropped, and the dropped
list names each with its status (`no record` when there is none).

THE NEWEST ITERATION
--------------------
A record may name its `line` (the family's model line, e.g. `claude-opus`), its
`iteration` (a list of integers, compared as a tuple) and the `surfaces` that
serve it (surface tokens such as `claude` and the engine's driving surface); the three come together. Records of one
line share a `family`. `newest_iteration()` takes the model the pick chose and
returns the newest iteration of its line that the surface serves and the
registry does not bar for the job, with the id the surface reported serving it
(`read_served_catalog()` reads that report; the id asked for is never recorded
in its place). A newer iteration inherits the qualification of the model the
pick chose: a status for the job that is missing or `untested` passes, as does
`qualified` (and `report-only` on a job that is not gating). Only an explicit
`failed`, or `report-only` on a gating job, bars it; a measured miss sets the
newest iteration `failed` and the next newest one not barred is chosen.

Python 3 stdlib only. No network, no subprocess.
"""

from __future__ import annotations

import argparse
import importlib.util
import math
import re
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple, Union

SHIPPED_REGISTRY_PATH = Path(__file__).resolve().parent / "model-registry.json"
_DISCOVER_OVERRIDE = object()

_overrides_spec = importlib.util.spec_from_file_location(
    "model_registry_overrides", Path(__file__).with_name("overrides.py")
)
if _overrides_spec is None or _overrides_spec.loader is None:
    raise RuntimeError("cannot load overrides reader")
overrides = importlib.util.module_from_spec(_overrides_spec)
_overrides_spec.loader.exec_module(overrides)

SUPPORTED_VERSION = 1

BILLINGS = ("quota", "api")
QUALIFIED = "qualified"
REPORT_ONLY = "report-only"
FAILED = "failed"
UNTESTED = "untested"
STATUSES = (QUALIFIED, REPORT_ONLY, FAILED, UNTESTED)
PRICE_METHODS = ("catalog", "catalog-zero", "vendor-page", "models-api", "hand")
NO_RECORD = "no record"
SAFE_TOKEN = re.compile(r"^[A-Za-z0-9._:/\[\]-]+$")

TOP_LEVEL_KEYS = ("version", "note", "gating_jobs", "models")
OVERLAY_TOP_LEVEL_KEYS = ("version", "note", "models")
RECORD_KEYS = (
    "id", "family", "provider", "billing", "context_window", "price",
    "data_use", "jobs", "cards", "hints", "line", "iteration", "surfaces",
)
SURFACE_TOKEN = re.compile(r"\A[a-z][a-z0-9-]*\Z")
PRICE_KEYS = ("usd_per_mtok", "as_of", "source", "method")
DATA_USE_KEYS = ("decision", "source", "as_of")
JOB_KEYS = ("status", "as_of", "card")
CARD_KEYS = ("id", "job", "as_of", "source")
HINT_KEYS = ("source", "as_of", "note")

_PREFIX = "model registry: "


class ModelRegistryError(ValueError):
    """Raised for every invalid or missing field. The message names the field
    (and the record id) that failed."""


@dataclass(frozen=True)
class JobQualification:
    status: str
    as_of: date
    card: Optional[str]


@dataclass(frozen=True)
class Record:
    id: str
    family: str
    provider: str
    billing: str
    data_use_as_of: date
    jobs: Mapping[str, JobQualification]
    line: Optional[str] = None
    iteration: Optional[Tuple[int, ...]] = None
    surfaces: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ModelRegistry:
    """A validated registry. Every invariant this module enforces already held
    when this object was constructed."""

    version: int
    gating_jobs: Tuple[str, ...]
    records: Tuple[Record, ...]

    @property
    def records_by_id(self) -> Mapping[str, Record]:
        return MappingProxyType({record.id: record for record in self.records})


# --------------------------------------------------------------------------
# reading and merging
# --------------------------------------------------------------------------


def model_registry_override_path() -> Path:
    """The optional per-person registry overlay path for the current process."""
    return overrides.model_registry_override_path()


def read_document(path: Union[str, Path]) -> Dict[str, Any]:
    try:
        data = overrides.read_json_object(path)
    except overrides.OverrideError as exc:
        raise ModelRegistryError(f"{_PREFIX}{exc}") from exc
    assert data is not None
    return data


def merge_documents(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> Dict[str, Any]:
    """Merge an overlay over the shipped seed. `models` merges by `id` (whole
    record replaced in place, new ids appended); `version` and `note` are
    replaced. `gating_jobs` belongs to the shipped file: an overlay that carries
    it is refused, so a person's file cannot widen what counts as gating."""
    unknown = sorted(key for key in overlay if key not in OVERLAY_TOP_LEVEL_KEYS)
    if unknown:
        raise ModelRegistryError(
            f"{_PREFIX}the overlay has unknown or non-overridable field(s) "
            f"{unknown} — an overlay may carry {sorted(OVERLAY_TOP_LEVEL_KEYS)}"
        )
    merged: Dict[str, Any] = dict(base)
    for key, value in overlay.items():
        if key == "models" and isinstance(merged.get(key), list) and isinstance(value, list):
            merged[key] = _merge_entries(merged[key], value)
        else:
            merged[key] = value
    return merged


def _merge_entries(base_entries: List[Any], overlay_entries: List[Any]) -> List[Any]:
    merged = list(base_entries)
    positions: Dict[str, int] = {}
    for position, entry in enumerate(merged):
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            positions.setdefault(entry["id"], position)
    for entry in overlay_entries:
        entry_id = entry.get("id") if isinstance(entry, dict) else None
        if isinstance(entry_id, str) and entry_id in positions:
            merged[positions[entry_id]] = entry
            del positions[entry_id]
        else:
            merged.append(entry)
    return merged


# --------------------------------------------------------------------------
# field-level helpers — every one of them names the field it rejects
# --------------------------------------------------------------------------


def _require_mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise ModelRegistryError(
            f"{_PREFIX}{where} must be a JSON object, got {type(value).__name__}"
        )
    return value


def _require_list(value: Any, where: str) -> List[Any]:
    if not isinstance(value, list):
        raise ModelRegistryError(
            f"{_PREFIX}{where} must be a JSON array, got {type(value).__name__}"
        )
    return value


def _require_string(mapping: Mapping[str, Any], key: str, where: str) -> str:
    if key not in mapping:
        raise ModelRegistryError(f"{_PREFIX}{where} is missing required field '{key}'")
    value = mapping[key]
    if not isinstance(value, str) or not value.strip():
        raise ModelRegistryError(
            f"{_PREFIX}{where}.{key} must be a non-empty string, got {value!r}"
        )
    return value


def _reject_unknown_keys(mapping: Mapping[str, Any], allowed: Tuple[str, ...], where: str) -> None:
    unknown = sorted(key for key in mapping if key not in allowed)
    if unknown:
        raise ModelRegistryError(
            f"{_PREFIX}{where} has unknown field(s) {unknown} — allowed fields "
            f"are {sorted(allowed)}"
        )


def _require_keys(mapping: Mapping[str, Any], keys: Tuple[str, ...], where: str, why: str) -> None:
    for key in keys:
        if key not in mapping:
            raise ModelRegistryError(
                f"{_PREFIX}{where} is missing required field '{key}' — {why}"
            )


def _parse_date(value: Any, where: str) -> date:
    if not isinstance(value, str):
        raise ModelRegistryError(f"{_PREFIX}{where} must be an ISO date, got {value!r}")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ModelRegistryError(f"{_PREFIX}{where} must be an ISO date, got {value!r}") from exc
    if parsed.isoformat() != value:
        raise ModelRegistryError(f"{_PREFIX}{where} must be an ISO date, got {value!r}")
    return parsed


def _is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True  # an int is finite; math.isfinite would overflow on 10**1000
    return isinstance(value, float) and math.isfinite(value)


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------


def validate_document(
    document: Mapping[str, Any],
    *,
    job_ids: Iterable[str],
    model_pools: Optional[Mapping[str, Tuple[str, str]]] = None,
) -> ModelRegistry:
    """Turn a merged document into a `ModelRegistry`, or raise
    `ModelRegistryError` naming the first field that fails. `job_ids` are the
    work-kind ids a job may be; `model_pools` maps a model id to its
    `(pool id, billing)` for the pool-consistency check."""
    valid_jobs = tuple(job_ids)
    _require_mapping(document, "the registry document")
    _reject_unknown_keys(document, TOP_LEVEL_KEYS, "the registry document")
    if "version" not in document:
        raise ModelRegistryError(
            f"{_PREFIX}the registry document is missing required field 'version'"
        )
    version = document["version"]
    if isinstance(version, bool) or not isinstance(version, int):
        raise ModelRegistryError(f"{_PREFIX}version must be an integer, got {version!r}")
    if version != SUPPORTED_VERSION:
        raise ModelRegistryError(
            f"{_PREFIX}version {version} is not supported — this reader "
            f"understands version {SUPPORTED_VERSION}"
        )
    if "note" in document and not isinstance(document["note"], str):
        raise ModelRegistryError(f"{_PREFIX}note must be a string")

    gating = _validate_gating_jobs(document, valid_jobs)
    if "models" not in document:
        raise ModelRegistryError(
            f"{_PREFIX}the registry document is missing required field 'models'"
        )
    entries = _require_list(document["models"], "models")
    records: List[Record] = []
    seen: Dict[str, int] = {}
    for index, raw in enumerate(entries):
        where = f"models[{index}]"
        entry = _require_mapping(raw, where)
        _reject_unknown_keys(entry, RECORD_KEYS, where)
        record_id = _require_string(entry, "id", where)
        where = f"models[{index}] ({record_id!r})"
        if record_id in seen:
            raise ModelRegistryError(
                f"{_PREFIX}{where} declares the model id {record_id!r} a second "
                f"time — it is already declared at index {seen[record_id]}"
            )
        seen[record_id] = index
        records.append(_validate_record(entry, record_id, where, valid_jobs))
    _validate_line_families(records)
    if model_pools is not None:
        _validate_pool_consistency(records, model_pools)
    return ModelRegistry(version=version, gating_jobs=gating, records=tuple(records))


def _validate_gating_jobs(document: Mapping[str, Any], valid_jobs: Tuple[str, ...]) -> Tuple[str, ...]:
    if "gating_jobs" not in document:
        raise ModelRegistryError(
            f"{_PREFIX}the registry document is missing required field 'gating_jobs'"
        )
    raw = _require_list(document["gating_jobs"], "gating_jobs")
    gating: List[str] = []
    for index, job in enumerate(raw):
        where = f"gating_jobs[{index}]"
        if not isinstance(job, str) or not job.strip():
            raise ModelRegistryError(f"{_PREFIX}{where} must be a non-empty string, got {job!r}")
        if job not in valid_jobs:
            raise ModelRegistryError(
                f"{_PREFIX}{where} names {job!r}, which is not a work kind — "
                f"work kinds are {list(valid_jobs)}"
            )
        if job in gating:
            raise ModelRegistryError(f"{_PREFIX}{where} names {job!r} a second time")
        gating.append(job)
    return tuple(gating)


def _validate_record(
    entry: Mapping[str, Any], record_id: str, where: str, valid_jobs: Tuple[str, ...]
) -> Record:
    family = _require_string(entry, "family", where)
    provider = _require_string(entry, "provider", where)
    billing = _require_string(entry, "billing", where)
    if billing not in BILLINGS:
        raise ModelRegistryError(
            f"{_PREFIX}{where}.billing must be one of {list(BILLINGS)}, got {billing!r}"
        )
    if "context_window" in entry:
        window = entry["context_window"]
        if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
            raise ModelRegistryError(
                f"{_PREFIX}{where}.context_window must be a positive integer, got {window!r}"
            )
    if "price" in entry:
        _validate_price(entry["price"], f"{where}.price")
    data_use_as_of = _validate_data_use(entry, where)
    cards = _validate_cards(entry, where, valid_jobs)
    jobs = _validate_jobs(entry, where, valid_jobs, cards)
    if "hints" in entry:
        _validate_hints(entry["hints"], f"{where}.hints")
    line, iteration, surfaces = _validate_line(entry, where)
    return Record(
        id=record_id,
        family=family,
        provider=provider,
        billing=billing,
        data_use_as_of=data_use_as_of,
        jobs=MappingProxyType(jobs),
        line=line,
        iteration=iteration,
        surfaces=surfaces,
    )


def _validate_line(
    entry: Mapping[str, Any], where: str
) -> Tuple[Optional[str], Optional[Tuple[int, ...]], Tuple[str, ...]]:
    """`line`, `iteration` and `surfaces` come together or not at all."""
    present = [key for key in ("line", "iteration", "surfaces") if key in entry]
    if not present:
        return None, None, ()
    _require_keys(
        entry, ("line", "iteration", "surfaces"), where,
        "a model line names its iteration and the surfaces that serve it",
    )
    line = _require_string(entry, "line", where)
    if not SAFE_TOKEN.fullmatch(line):
        raise ModelRegistryError(
            f"{_PREFIX}{where}.line must be a safe token that can be written as "
            f"one receipt field, got {line!r}"
        )
    raw = _require_list(entry["iteration"], f"{where}.iteration")
    if not raw or not all(
        isinstance(part, int) and not isinstance(part, bool) and part >= 0 for part in raw
    ):
        raise ModelRegistryError(
            f"{_PREFIX}{where}.iteration must be a non-empty list of non-negative "
            f"integers, got {raw!r}"
        )
    surfaces = _require_list(entry["surfaces"], f"{where}.surfaces")
    if not surfaces:
        raise ModelRegistryError(f"{_PREFIX}{where}.surfaces must name at least one surface")
    for surface in surfaces:
        if not isinstance(surface, str) or SURFACE_TOKEN.match(surface) is None:
            raise ModelRegistryError(
                f"{_PREFIX}{where}.surfaces names {surface!r}, which is not a "
                "surface token ([a-z][a-z0-9-]*)"
            )
    if len(set(surfaces)) != len(surfaces):
        raise ModelRegistryError(f"{_PREFIX}{where}.surfaces names a surface twice")
    return line, tuple(raw), tuple(surfaces)


def _validate_price(raw: Any, where: str) -> None:
    price = _require_mapping(raw, where)
    _reject_unknown_keys(price, PRICE_KEYS, where)
    _require_keys(price, PRICE_KEYS, where, "a price is a number, the date it was read, where, and how")
    amount = price["usd_per_mtok"]
    if not _is_number(amount) or amount < 0:
        raise ModelRegistryError(
            f"{_PREFIX}{where}.usd_per_mtok must be a non-negative number, got {amount!r}"
        )
    _parse_date(price["as_of"], f"{where}.as_of")
    _require_string(price, "source", where)
    method = _require_string(price, "method", where)
    if method not in PRICE_METHODS:
        raise ModelRegistryError(
            f"{_PREFIX}{where}.method must be one of {list(PRICE_METHODS)}, got {method!r}"
        )


def _validate_data_use(entry: Mapping[str, Any], where: str) -> date:
    if "data_use" not in entry:
        raise ModelRegistryError(
            f"{_PREFIX}{where} is missing required field 'data_use' — every "
            "model carries its dated data-use screen"
        )
    where = f"{where}.data_use"
    data_use = _require_mapping(entry["data_use"], where)
    _reject_unknown_keys(data_use, DATA_USE_KEYS, where)
    _require_keys(
        data_use, DATA_USE_KEYS, where,
        "the screen is a decision (null when unscreened), its source, and the "
        "date it was recorded",
    )
    decision = data_use["decision"]
    if decision is not None and (not isinstance(decision, str) or not decision.strip()):
        raise ModelRegistryError(
            f"{_PREFIX}{where}.decision must be null or a non-empty string, got {decision!r}"
        )
    _require_string(data_use, "source", where)
    return _parse_date(data_use["as_of"], f"{where}.as_of")


def _validate_cards(
    entry: Mapping[str, Any], where: str, valid_jobs: Tuple[str, ...]
) -> Dict[str, str]:
    """Return card id -> the job the card measured."""
    if "cards" not in entry:
        raise ModelRegistryError(f"{_PREFIX}{where} is missing required field 'cards'")
    raw_cards = _require_list(entry["cards"], f"{where}.cards")
    cards: Dict[str, str] = {}
    for index, raw in enumerate(raw_cards):
        card_where = f"{where}.cards[{index}]"
        card = _require_mapping(raw, card_where)
        for key, value in card.items():
            if key not in CARD_KEYS and not _is_number(value):
                raise ModelRegistryError(
                    f"{_PREFIX}{card_where} has unknown field {key!r} — a card "
                    f"is {sorted(CARD_KEYS)} plus free numbers, and {key!r} "
                    f"holds {value!r}"
                )
        card_id = _require_string(card, "id", card_where)
        job = _require_string(card, "job", card_where)
        if job not in valid_jobs:
            raise ModelRegistryError(
                f"{_PREFIX}{card_where}.job {job!r} is not a work kind — work "
                f"kinds are {list(valid_jobs)}"
            )
        _parse_date(card.get("as_of"), f"{card_where}.as_of")
        _require_string(card, "source", card_where)
        if card_id in cards:
            raise ModelRegistryError(
                f"{_PREFIX}{card_where}.id {card_id!r} is declared a second time"
            )
        cards[card_id] = job
    return cards


def _validate_jobs(
    entry: Mapping[str, Any], where: str, valid_jobs: Tuple[str, ...], cards: Mapping[str, str]
) -> Dict[str, JobQualification]:
    if "jobs" not in entry:
        raise ModelRegistryError(f"{_PREFIX}{where} is missing required field 'jobs'")
    raw_jobs = _require_mapping(entry["jobs"], f"{where}.jobs")
    jobs: Dict[str, JobQualification] = {}
    for job_id, raw in raw_jobs.items():
        job_where = f"{where}.jobs[{job_id!r}]"
        if job_id not in valid_jobs:
            raise ModelRegistryError(
                f"{_PREFIX}{job_where} names the job {job_id!r}, which is not a "
                f"work kind — work kinds are {list(valid_jobs)}"
            )
        job = _require_mapping(raw, job_where)
        _reject_unknown_keys(job, JOB_KEYS, job_where)
        _require_keys(
            job, JOB_KEYS, job_where,
            "a qualification is a status, the date it was set, and the card "
            "that set it (null when none)",
        )
        status = job["status"]
        if status not in STATUSES:
            raise ModelRegistryError(
                f"{_PREFIX}{job_where}.status must be one of {list(STATUSES)}, got {status!r}"
            )
        as_of = _parse_date(job["as_of"], f"{job_where}.as_of")
        card = job["card"]
        if card is not None:
            if not isinstance(card, str) or card not in cards:
                raise ModelRegistryError(
                    f"{_PREFIX}{job_where}.card names {card!r}, which is not one "
                    f"of this model's cards {sorted(cards)}"
                )
            if cards[card] != job_id:
                raise ModelRegistryError(
                    f"{_PREFIX}{job_where}.card {card!r} measured the job "
                    f"{cards[card]!r}, not {job_id!r}"
                )
        jobs[job_id] = JobQualification(status=status, as_of=as_of, card=card)
    return jobs


def _validate_hints(raw: Any, where: str) -> None:
    for index, hint in enumerate(_require_list(raw, where)):
        hint_where = f"{where}[{index}]"
        item = _require_mapping(hint, hint_where)
        _reject_unknown_keys(item, HINT_KEYS, hint_where)
        _require_string(item, "source", hint_where)
        _parse_date(item.get("as_of"), f"{hint_where}.as_of")
        _require_string(item, "note", hint_where)


def _validate_line_families(records: List[Record]) -> None:
    family_of_line: Dict[str, Tuple[str, str]] = {}
    for record in records:
        if record.line is None:
            continue
        known = family_of_line.setdefault(record.line, (record.family, record.id))
        if known[0] != record.family:
            raise ModelRegistryError(
                f"{_PREFIX}record {record.id!r}: line {record.line!r} is in family "
                f"{record.family!r}, but {known[1]!r} puts it in {known[0]!r}"
            )


def _id_provider(model_id: str) -> str:
    return model_id.split("/", 1)[0] if "/" in model_id else "anthropic"


def _validate_pool_consistency(
    records: List[Record], model_pools: Mapping[str, Tuple[str, str]]
) -> None:
    provider_of_pool: Dict[str, Tuple[str, str]] = {}
    for record in records:
        if record.provider != _id_provider(record.id):
            raise ModelRegistryError(
                f"{_PREFIX}record {record.id!r}: provider {record.provider!r} "
                f"contradicts its id, which names {_id_provider(record.id)!r}"
            )
        placed = model_pools.get(record.id)
        if placed is None:
            continue
        pool_id, pool_billing = placed
        if record.billing != pool_billing:
            raise ModelRegistryError(
                f"{_PREFIX}record {record.id!r}: billing {record.billing!r} "
                f"contradicts the pool {pool_id!r}, which is {pool_billing!r}"
            )
        known = provider_of_pool.get(pool_id)
        if known is not None and known[0] != record.provider:
            raise ModelRegistryError(
                f"{_PREFIX}record {record.id!r}: provider {record.provider!r} "
                f"contradicts {known[1]!r}, which names {known[0]!r} in the "
                f"same pool {pool_id!r}"
            )
        provider_of_pool.setdefault(pool_id, (record.provider, record.id))


def read_defaults_document(*, job_ids: Iterable[str]) -> Dict[str, Any]:
    """Read shipped policy and the required baseline; refuse it by path before
    an overlay can hide invalid baseline fields."""
    document = read_document(SHIPPED_REGISTRY_PATH)
    path = overrides.toolkit_override_path("model-registry-defaults.json")
    baseline = read_document(path)
    try:
        document = merge_documents(document, baseline)
        validate_document(document, job_ids=job_ids)
    except ModelRegistryError as exc:
        raise ModelRegistryError(f"{_PREFIX}{path}: {exc}") from exc
    return document


# --------------------------------------------------------------------------
# the public seam
# --------------------------------------------------------------------------


def load_model_registry(
    override_path: Optional[Union[str, Path]] | object = _DISCOVER_OVERRIDE,
    *,
    job_ids: Iterable[str],
    model_pools: Optional[Mapping[str, Tuple[str, str]]] = None,
    defaults_path: Union[str, Path] | object = _DISCOVER_OVERRIDE,
) -> ModelRegistry:
    """Load shipped policy, the required baseline and an optional overlay.

    An explicit defaults path skips the baseline. Explicit ``None`` as the
    overlay suppresses only that overlay. Present invalid inputs refuse."""
    job_ids = tuple(job_ids)
    document = (
        read_defaults_document(job_ids=job_ids)
        if defaults_path is _DISCOVER_OVERRIDE else read_document(defaults_path)
    )
    if override_path is _DISCOVER_OVERRIDE:
        try:
            overlay = overrides.read_json_object(model_registry_override_path(), missing_ok=True)
        except overrides.OverrideError as exc:
            raise ModelRegistryError(f"{_PREFIX}{exc}") from exc
        if overlay is not None:
            document = merge_documents(document, overlay)
    elif override_path is not None:
        document = merge_documents(document, read_document(override_path))
    return validate_document(document, job_ids=job_ids, model_pools=model_pools)


def qualification_filter(
    registry: ModelRegistry, work_kind: str, model_ids: Iterable[str]
) -> Tuple[Tuple[str, ...], Tuple[Tuple[str, str], ...]]:
    """Split `model_ids` (order kept) into those the registry lets do
    `work_kind` and those it does not, each dropped one with its status
    (`no record` when the registry has no record, `no entry` when the record has
    none for this kind). Pure."""
    gating = work_kind in registry.gating_jobs
    allowed = (QUALIFIED,) if gating else (QUALIFIED, REPORT_ONLY)
    records = registry.records_by_id
    kept: List[str] = []
    dropped: List[Tuple[str, str]] = []
    for model_id in model_ids:
        record = records.get(model_id)
        if record is None:
            dropped.append((model_id, NO_RECORD))
            continue
        job = record.jobs.get(work_kind)
        if job is None:
            dropped.append((model_id, "no entry"))
        elif job.status in allowed:
            kept.append(model_id)
        else:
            dropped.append((model_id, job.status))
    return tuple(kept), tuple(dropped)


def read_served_catalog(path: Union[str, Path]) -> Dict[str, Dict[str, str]]:
    """Read what each surface says it serves: `{surface: {record id: served id}}`.
    The served id is the one the surface reports, which may be a dated build of
    the id asked for. A surface the catalog omits serves nothing."""
    catalog = read_document(path)
    served: Dict[str, Dict[str, str]] = {}
    for surface, ids in catalog.items():
        where = f"served catalog {str(path)!r} {surface!r}"
        if not isinstance(surface, str) or SURFACE_TOKEN.match(surface) is None:
            raise ModelRegistryError(
                f"{_PREFIX}{where} is not a surface token ([a-z][a-z0-9-]*)"
            )
        _require_mapping(ids, where)
        for record_id, served_id in ids.items():
            if not isinstance(served_id, str) or not served_id.strip():
                raise ModelRegistryError(
                    f"{_PREFIX}{where}[{record_id!r}] must be a non-empty string, got {served_id!r}"
                )
        served[surface] = dict(ids)
    return served


def newest_iteration(
    registry: ModelRegistry,
    work_kind: str,
    base_id: str,
    surface: str,
    served: Mapping[str, str],
    accept=lambda model_id: True,
) -> Tuple[str, Optional[str]]:
    """The newest iteration in `base_id`'s line that this surface serves and the
    registry qualifies for `work_kind`, and the id the surface reports serving
    it (None when the surface did not report the chosen one). A model with no
    line stays itself. `accept` lets the caller veto a candidate. A newer
    iteration inherits the declared model's qualification: its own status for
    the kind passes when it is missing or `untested`, and only an explicit
    `failed` (or `report-only` on a gating kind) demotes it, leaving the next
    newest one chosen. Pure."""
    records = registry.records_by_id
    base = records.get(base_id)
    if base is None or base.line is None or base.iteration is None:
        return base_id, None
    in_line = [
        record.id
        for record in registry.records
        if record.line == base.line
        and surface in record.surfaces
        and record.id in served
        and accept(record.id)
    ]
    allowed = (QUALIFIED,) if work_kind in registry.gating_jobs else (QUALIFIED, REPORT_ONLY)

    def inherits(model_id: str) -> bool:
        job = records[model_id].jobs.get(work_kind)
        return job is None or job.status == UNTESTED or job.status in allowed

    best, best_iteration = base_id, base.iteration
    for model_id in filter(inherits, in_line):
        iteration = records[model_id].iteration
        if iteration is not None and iteration > best_iteration:
            best, best_iteration = model_id, iteration
    return best, served.get(best)


# --------------------------------------------------------------------------
# CLI: validate the registry against the shipped pool configuration
# --------------------------------------------------------------------------


def _load_pool_config_module():
    path = Path(__file__).with_name("pool_config.py")
    spec = importlib.util.spec_from_file_location("model_registry_pool_config", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def job_ids_and_pools(config) -> Tuple[Tuple[str, ...], Dict[str, Tuple[str, str]]]:
    """The work-kind ids and model-to-(pool, billing) map a pool configuration
    gives the validator."""
    pools = config.pools_by_id
    return (
        tuple(kind.id for kind in config.work_kinds),
        {model.id: (model.pool, pools[model.pool].billing) for model in config.models},
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="model_registry.py",
        description="Validate the model registry against the pool configuration.",
    )
    parser.add_argument("--registry", default=None, help="an overlay file to validate over the seed")
    args = parser.parse_args(argv)
    pool_config = _load_pool_config_module()
    try:
        config = pool_config.load_pool_config(
            model_selection_guard=Path(__file__).resolve().parents[2] / "scripts" / "model-selection.sh"
        )
        job_ids, model_pools = job_ids_and_pools(config)
        registry = (
            load_model_registry(job_ids=job_ids, model_pools=model_pools)
            if args.registry is None
            else load_model_registry(args.registry, job_ids=job_ids, model_pools=model_pools)
        )
    except (pool_config.PoolConfigError, ModelRegistryError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"model registry: {len(registry.records)} records valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
