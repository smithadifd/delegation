#!/usr/bin/env python3
"""mix_report.py — model × category receipt for one session's launch ledgers.

Normative source: a per-session breakdown of which
models were used for which category. Today that breakdown is
assembled by hand from three ledgers that already carry the model per unit.
**This is a RECEIPT. It routes nothing, gates nothing, and must never change
a routing decision.** It only reads; it never writes a ledger.

The three ledgers, all in one session's scratch dir:

  1. `<scratch>/launch-ledger.tsv` — written by `scripts/launch-seat.sh`
     (`ledger()`). Twelve tab-separated columns: `ts, kind, harness, model,
     thinking, cwd, brief, workspace, pid, status, shared_clone_reason,
     wrap_override` (column five is the OMP `--thinking` level or, for a
     Claude seat, its `--effort` level; `-` when neither was passed).
     A Claude seat now always records an effort level there (launch-seat
     defaults it to medium), so `-` appears only on older rows.
     The model PER SEAT KIND. `kind` is one of the eight values
     `launch-seat.sh` itself accepts (`CHART|ROLL|RETRO|CLOSE|MERGE|SWEEP|
     DIRECTOR|continuation` — anything else is refused before the ledger line is ever
     written, so a `kind` value outside that set here means the file was
     hand-edited or came from an older writer, and this module reports it as
     `unattributed` rather than assume).
  2. `<scratch>/spawns.tsv` — appended by `scripts/roll-queue.sh`
     (`build:<row> r<n>`), `scripts/roll-post-fix.sh`
     (`review:<row> r<n> delta (...)`), and `scripts/lane-launch.sh`
     (`build:<row> r<n>` / `review-empirical:<row> r<n>` / `reviewer-blind:<row> r<n>`).
     Five tab-separated columns: `ts, label, model, kind=<...>,
     artifact-path`, plus an optional sixth `exit=<rc>` from
     `lane-launch.sh`. The model PER LANE.
  3. `<scratch>/context.tsv` — written by `spawn_ledger.py` at every
     launch: the LAUNCHING seat's own turn count and context size (the
     Claude token side). Its rows carry no `model` field at all (see its
     own docstring's record shape), so they can never populate a cell of a
     model × category table; this module reads it only to report
     presence/absence and a line count. An ABSENT `context.tsv` is not a
     failure (`close_records_rail.py`'s own docstring states this
     explicitly, § Queue CO row CO3) — an absent `spawns.tsv` is a
     different matter (see `spawns_tsv_status` below).

Category derivation (Q1, DEFAULTABLE, elected default — no new field added
to either ledger):

  `launch-ledger.tsv` `kind`:
    CHART, RETRO, CLOSE, DIRECTOR,
    continuation          → director   (self-contained coordination work)
    MERGE, SWEEP          → driver     (a seat dedicated to landing/auditing
                                         the queue, not doing or reviewing a
                                         row's own work)
    ROLL                 → look at the `brief` column's basename (ROLL is
                            the generic "do a row's work" kind and is used
                            for every row shape):
      `brief-build-*`    → builder            (observed convention: this
                                                 row's own brief is named
                                                 exactly this way)
      `brief-review-*`   → reviewer-empirical (observed convention; this is
                                                 the ledger-tracked,
                                                 full-tool-access fresh
                                                 reviewer described in
                                                 `skills/orchestrate/SKILL.md`
                                                 as probing "empirically" —
                                                 distinct from the no-tools
                                                 pass below)
      `brief-lint-*`     → lint      (same naming family as the two above;
      `brief-research-*` → research   no current producer was found in this
      `brief-docs-*`     → docs       repo for these three — see the
                            hand-back for exactly this caveat.) A brief
                            basename matching none of the five prefixes is
                            `unattributed`, naming the literal basename.

  `spawns.tsv` label, matched on the prefix up to and including the first
  `:`:
    `build:`    → builder          (`roll-queue.sh`'s own launch: full
                                     tool access, `kind=build(...)`)
    `review:`   → reviewer-blind   (`roll-post-fix.sh`'s own launch:
                                     `--no-tools`, `kind=review(...)` — the
                                     independent second-harness pass that
                                     cannot execute anything, only reason
                                     over the diff text; SKILL.md's
                                     "concurrent, blind dispatch")
    `reviewer-blind:` → reviewer-blind   (`lane-launch.sh --kind blind`:
                                     confined OMP, --no-tools blind pass)
    `review-empirical:` → reviewer-empirical (`lane-launch.sh --kind review`:
                                     confined OMP, full tool access — the
                                     mandatory empirical reviewer)
    `lint:`, `research:`, `docs:` → lint / research / docs (same
                                     forward-compatible extension as above;
                                     no current producer)
    anything else → `unattributed`, naming the literal prefix.

**Mandatory vs. discretionary reviewer spend.** `reviewer-empirical` is
MANDATORY: it is literally "the fresh-review lane every merge requires"
(`skills/orchestrate/SKILL.md`: "adversarial review by a FRESH-context
agent that probes empirically before merging" — every row that reaches
review gets one). `reviewer-blind` is the independent second-harness pass
(Codex, or Grok when the Codex meter is over STOP) that runs ALONGSIDE it;
this module counts it DISCRETIONARY because the split is read directly off
the category itself — no new heuristic, no guess at row-by-row intent.

A row whose category cannot be derived is never dropped: it is counted in
`unattributed`, grouped by (source ledger, reason), with the count and the
models seen. A malformed line (wrong column count) is treated the same
way, never silently skipped, never crashing the report. Classified
`spawns.tsv` review lanes also produce a non-gating warning when their model
matches a build lane for the same row.
"""

from __future__ import annotations

import importlib.util
import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "lanes"))

import spawn_ledger
from spawn_fields import split_trailing_attribution

TOKEN_WEIGHTS = {
    "input": 1.0,
    "cache_write": 1.25,
    "cache_read": 0.1,
    "output": 5.0,
}
MODEL_WEIGHTS = {
    "claude-opus-5": 2.57,
    "claude-opus-5-5": 2.06,
    "claude-sonnet-5": 1.0,
    "claude-sonnet-5-5": 1.0,
    "claude-fable-5": 5.0,
    "claude-fable-5-1": 5.0,
    # Lists at $8 / $40, 0.8x claude-fable-5-1, so 0.8x its weight (the same
    # list-price scaling as claude-opus-5-5). Its cache reads list at $0.20 per
    # MTok (0.025x its input price), not 0.8x claude-fable-5-1's $1.00, so
    # MODEL_TOKEN_WEIGHTS below overrides the cache_read class for this model.
    "claude-fable-5-2": 4.0,
    "claude-haiku-4-5-20251001": 0.5,
    "claude-opus-4-8": 2.57,
    "claude-sonnet-4-6": 1.0,
}
# Per-model, per-class replacements for TOKEN_WEIGHTS, applied before that
# model's MODEL_WEIGHTS scalar. A class a model does not name keeps the
# TOKEN_WEIGHTS value, and a model with no row here (or an id with no exact row)
# keeps TOKEN_WEIGHTS unchanged. Each value is the weight that, times the model
# scalar, makes that class's cost proportional to the model's list price on the
# table's basis (the same scale the scalar uses): claude-fable-5-2 cache reads
# list at $0.20 per MTok against claude-fable-5-1's $1.00, a 0.2 ratio, so
# 0.2 * (5.0 * 0.1) / 4.0 = 0.025.
MODEL_TOKEN_WEIGHTS = {
    "claude-fable-5-2": {"cache_read": 0.025},
}
TOKEN_CLASSES = ("input", "cache_write", "cache_read", "output")


def resolve_model_weight(model, table, default=1.0):
    """Weight for ``model`` by the ordered-prefix rule ``usage_guard.py`` uses.

    A key matches an id that equals it or continues it after a hyphen (a
    version or a date suffix, so ``claude-fable-5-2-20261101`` weighs as
    ``claude-fable-5``). Keys are tried longest first, so a specific key
    (``claude-opus-5-5``) is never shadowed by a shorter one it starts with
    (``claude-opus-5``) whatever the table's order. An id that matches no key
    keeps ``default``; it is never folded into another family.
    """
    if not isinstance(model, str):
        return default
    for key in sorted(table, key=len, reverse=True):
        if model == key or model.startswith(key + "-"):
            return table[key]
    return default


def weighted_tokens(counts, weights=TOKEN_WEIGHTS, model_weight=1.0,
                    token_overrides=None):
    """Collapse token classes using the mix receipt's retained price ratios.

    token_overrides maps a class to a weight that replaces weights[class] for
    this model; the model_weight scalar still multiplies the whole sum.
    """
    overrides = token_overrides or {}
    total = 0.0
    for token_class in TOKEN_CLASSES:
        weight = overrides.get(token_class, weights.get(token_class, 0))
        total += float(counts.get(token_class, 0) or 0) * float(weight or 0)
    return total * float(model_weight)


def _omp_model_id(record):
    """Resolve OMP model-change and message model shapes to one stable id."""
    raw_model = record.get("model")
    provider = record.get("provider") or record.get("providerId") or record.get("providerID")
    if isinstance(raw_model, dict):
        provider = (
            raw_model.get("provider")
            or raw_model.get("providerId")
            or raw_model.get("providerID")
            or provider
        )
        raw_model = (
            raw_model.get("id")
            or raw_model.get("model")
            or raw_model.get("modelId")
            or raw_model.get("modelID")
        )
    if not isinstance(raw_model, str) or not raw_model.strip():
        raw_model = record.get("modelId") or record.get("modelID")
    if not isinstance(raw_model, str) or not raw_model.strip():
        return None
    model = raw_model.strip()
    if "/" in model or not isinstance(provider, str) or not provider.strip():
        return model
    return f"{provider.strip()}/{model}"


def _omp_timestamp(record, message=None):
    value = record.get("timestamp")
    if value is None and isinstance(message, dict):
        value = message.get("timestamp")
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = value / 1000.0 if value > 10_000_000_000 else value
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat().replace(
                "+00:00", "Z"
            )
        except (OSError, OverflowError, ValueError):
            return None
    return None

CATEGORIES: tuple[str, ...] = (
    "driver",
    "director",
    "builder",
    "reviewer-empirical",
    "reviewer-blind",
    "lint",
    "research",
    "docs",
)

MANDATORY_CATEGORIES: frozenset[str] = frozenset({"reviewer-empirical"})
DISCRETIONARY_CATEGORIES: frozenset[str] = frozenset({"reviewer-blind"})

LAUNCH_LEDGER_NAME = "launch-ledger.tsv"
SPAWNS_LEDGER_NAME = "spawns.tsv"
CONTEXT_LEDGER_NAME = "context.tsv"
LIFECYCLE_LEDGER_NAME = "seat-lifecycle.tsv"
_TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)")
_PACKET_DATE = re.compile(r"\d{4}-\d\d-\d\d")
_PACKET_TIME = re.compile(r"^(\d\d:\d\dZ)(?:\s|$)")

LAUNCH_LEDGER_FIELDS = (11, 12)
SPAWNS_LEDGER_FIELDS = 5

_UNKNOWN_MODEL = "(unknown)"

# kind → category for kinds that need no further disambiguation.
_KIND_CATEGORY: dict[str, str] = {
    "CHART": "director",
    "RETRO": "director",
    "CLOSE": "director",
    "DIRECTOR": "director",
    "continuation": "director",
    "MERGE": "driver",
    "SWEEP": "driver",
}

# ROLL rows: brief basename prefix → category. Anchored on the trailing
# delimiter so a basename that merely shares a leading run of characters
# (e.g. `brief-builder-report.txt` against `brief-build`) falls to
# `unattributed` instead of silently matching the wrong category.
_ROLL_BRIEF_PREFIX_CATEGORY: tuple[tuple[str, str], ...] = (
    ("brief-build-", "builder"),
    ("brief-review-", "reviewer-empirical"),
    ("brief-lint-", "lint"),
    ("brief-research-", "research"),
    ("brief-docs-", "docs"),
)

# spawns.tsv label prefix (through the first colon, inclusive) → category.
_SPAWN_LABEL_PREFIX_CATEGORY: dict[str, str] = {
    "build:": "builder",
    "review:": "reviewer-blind",
    "reviewer-blind:": "reviewer-blind",
    "review-empirical:": "reviewer-empirical",
    "lint:": "lint",
    "research:": "research",
    "docs:": "docs",
}


@dataclass(frozen=True)
class UnattributedGroup:
    """One printable unattributed line: a (source, reason) group."""

    source: str
    reason: str
    count: int
    models: tuple[str, ...]

    def as_dict(self) -> dict:
        return {
            "source": self.source,
            "reason": self.reason,
            "count": self.count,
            "models": list(self.models),
        }


@dataclass(frozen=True)
class LedgerSource:
    """Presence/shape facts about one of the three ledger files."""

    name: str
    present: bool
    rows: int
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "present": self.present,
            "rows": self.rows,
            "note": self.note,
        }


@dataclass(frozen=True)
class PostFinal:
    label: str
    final_at: str | None
    turns: int | None
    input_tokens: int | None
    cache_read_tokens: int | None
    cache_creation_tokens: int | None
    output_tokens: int | None
    weighted_cost: float | None

    def as_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass(frozen=True)
class MixReport:
    """The built report: everything `render_text`/`render_json` need."""

    matrix: dict[str, dict[str, int]]
    unattributed: tuple[UnattributedGroup, ...]
    warnings: tuple[str, ...]
    sources: tuple[LedgerSource, ...]
    post_final: tuple[PostFinal, ...] = ()

    @property
    def mandatory_total(self) -> int:
        return sum(
            counts.get(cat, 0)
            for counts in self.matrix.values()
            for cat in MANDATORY_CATEGORIES
        )

    @property
    def discretionary_total(self) -> int:
        return sum(
            counts.get(cat, 0)
            for counts in self.matrix.values()
            for cat in DISCRETIONARY_CATEGORIES
        )

    def as_dict(self) -> dict:
        return {
            "categories": list(CATEGORIES),
            "matrix": {m: dict(c) for m, c in self.matrix.items()},
            "unattributed": [u.as_dict() for u in self.unattributed],
            "warnings": list(self.warnings),
            "sources": [s.as_dict() for s in self.sources],
            "post_final": [p.as_dict() for p in self.post_final],
            "mandatory_total": self.mandatory_total,
            "discretionary_total": self.discretionary_total,
            "mandatory_categories": sorted(MANDATORY_CATEGORIES),
            "discretionary_categories": sorted(DISCRETIONARY_CATEGORIES),
        }


class _Accumulator:
    """Mutable working state while a ledger is read; frozen into the report
    at the end of `build_report`."""

    def __init__(self) -> None:
        self.matrix: dict[str, dict[str, int]] = {}
        # (source, reason) -> {"count": n, "models": set()}
        self._unattributed: dict[tuple[str, str], dict] = {}
        self._spawn_lanes: list[tuple[str, str, str]] = []

    def add(self, model: str, category: str) -> None:
        row = self.matrix.setdefault(model, {})
        row[category] = row.get(category, 0) + 1

    def add_spawn_lane(self, label: str, model: str, category: str) -> None:
        self._spawn_lanes.append((label, model, category))

    def add_unattributed(self, source: str, reason: str, model: str) -> None:
        key = (source, reason)
        slot = self._unattributed.setdefault(key, {"count": 0, "models": set()})
        slot["count"] += 1
        slot["models"].add(model)

    def unattributed_groups(self) -> tuple[UnattributedGroup, ...]:
        groups = [
            UnattributedGroup(
                source=source,
                reason=reason,
                count=slot["count"],
                models=tuple(sorted(slot["models"])),
            )
            for (source, reason), slot in self._unattributed.items()
        ]
        groups.sort(key=lambda g: (g.source, g.reason))
        return tuple(groups)

    def same_model_warnings(self) -> tuple[str, ...]:
        build_models: dict[str, set[str]] = {}
        for label, model, category in self._spawn_lanes:
            if category != "builder" or model == _UNKNOWN_MODEL:
                continue
            row = _spawn_row(label)
            if row:
                build_models.setdefault(row, set()).add(model)

        warnings: list[str] = []
        review_categories = {"reviewer-blind", "reviewer-empirical"}
        for label, model, category in self._spawn_lanes:
            if category not in review_categories or model == _UNKNOWN_MODEL:
                continue
            row = _spawn_row(label)
            if row not in build_models:
                base_row, separator, _provider = row.rpartition("-")
                if separator and base_row in build_models:
                    row = base_row
            if model in build_models.get(row, set()):
                warnings.append(
                    f"WARN same-model review: {row} build={model} "
                    f"review={model} ({label})"
                )
        return tuple(warnings)


def _split_line(line: str) -> list[str]:
    return line.split("\t")


def _spawn_row(label: str) -> str:
    """The row token after a spawn label's prefix and before its round."""
    _prefix, separator, remainder = label.partition(":")
    if not separator:
        return ""
    tokens = remainder.strip().split(maxsplit=1)
    return tokens[0] if tokens else ""


def classify_launch_row(fields: list[str]) -> tuple[str | None, str]:
    """`(category, reason)` for one `launch-ledger.tsv` row's fields.

    `category` is `None` when it cannot be derived; `reason` is then a
    short, specific explanation. `reason` is `""` when `category` is set.
    """
    kind = fields[1].strip()
    if kind in _KIND_CATEGORY:
        return _KIND_CATEGORY[kind], ""
    if kind == "ROLL":
        brief = fields[6].strip()
        basename = Path(brief).name if brief else ""
        for prefix, category in _ROLL_BRIEF_PREFIX_CATEGORY:
            if basename.startswith(prefix):
                return category, ""
        return None, f"ROLL kind, unrecognized brief basename {basename!r}"
    return None, f"unrecognized kind {kind!r}"


def classify_spawn_row(fields: list[str]) -> tuple[str | None, str]:
    """`(category, reason)` for one `spawns.tsv` row's fields.

    When a sixth `exit=<rc>` field is present it is inspected before the
    label-prefix mapping: an integer value — zero or nonzero — falls
    through to the mapping unchanged; a non-integer lane-result refusal token
    (for example `lane_return_malformed_json`) is its own outcome with no
    category, so a refused lane is never summarised as a success and distinct
    tokens stay distinct unattributed groups.
    """
    if len(fields) > SPAWNS_LEDGER_FIELDS:
        token = fields[SPAWNS_LEDGER_FIELDS].strip()
        if token.startswith("exit="):
            token = token[len("exit="):]
        try:
            int(token)
        except ValueError:
            return None, f"non-integer exit outcome {token!r}"
    label = fields[1].strip()
    colon = label.find(":")
    prefix = label[: colon + 1] if colon != -1 else label
    category = _SPAWN_LABEL_PREFIX_CATEGORY.get(prefix)
    if category is not None:
        return category, ""
    return None, f"unrecognized label prefix {prefix!r}"


def _spawn_row_fields(fields: list[str]) -> tuple[list[str] | None, str]:
    """The fields of one spawns.tsv row, or a malformed reason.

    A 6th field `exit=<rc>` is the lane-launch.sh extension and is
    preserved for `classify_spawn_row`, which classifies it: integer
    values (zero or nonzero) by label prefix, a non-integer token as its
    own named outcome. Optional trailing `parent=<uuid>` / `child=<id>` fields
    are ignored. Any other column count (or a 6th field that is
    not `exit=…`) is malformed.
    """
    # Rows written before attribution fields existed have no suffix.
    fields, _, _ = split_trailing_attribution(fields, SPAWNS_LEDGER_FIELDS)
    n = len(fields)
    if n == SPAWNS_LEDGER_FIELDS:
        return fields, ""
    if n == SPAWNS_LEDGER_FIELDS + 1:
        sixth = fields[5]
        if sixth.startswith("exit="):
            return fields, ""
        return None, (
            "malformed line (6th field is not exit=<rc>, "
            f"got {sixth!r})"
        )
    return None, (
        f"malformed line (expected {SPAWNS_LEDGER_FIELDS} "
        f"tab-separated fields, got {n})"
    )



def _read_lines(path: Path) -> list[str] | None:
    """Non-blank lines of `path`, or `None` when it is not a regular file
    (absent, a directory, a symlink to nowhere, ...)."""
    try:
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return [line for line in text.splitlines() if line.strip()]


def _process_launch_ledger(path: Path, acc: _Accumulator) -> LedgerSource:
    lines = _read_lines(path)
    if lines is None:
        return LedgerSource(LAUNCH_LEDGER_NAME, present=False, rows=0)
    for line in lines:
        fields = _split_line(line)
        if len(fields) not in LAUNCH_LEDGER_FIELDS:
            expected = " or ".join(str(count) for count in LAUNCH_LEDGER_FIELDS)
            acc.add_unattributed(
                LAUNCH_LEDGER_NAME,
                f"malformed line (expected {expected} "
                f"tab-separated fields, got {len(fields)})",
                _UNKNOWN_MODEL,
            )
            continue
        if len(fields) == 11:
            fields.append("-")
        model = fields[3].strip() or _UNKNOWN_MODEL
        category, reason = classify_launch_row(fields)
        if category is None:
            acc.add_unattributed(LAUNCH_LEDGER_NAME, reason, model)
        else:
            acc.add(model, category)
    return LedgerSource(LAUNCH_LEDGER_NAME, present=True, rows=len(lines))


def _process_spawns(path: Path, acc: _Accumulator) -> LedgerSource:
    lines = _read_lines(path)
    if lines is None:
        return LedgerSource(
            SPAWNS_LEDGER_NAME,
            present=False,
            rows=0,
            note=(
                "builder/reviewer-blind counts normally sourced from this "
                "file are UNVERIFIED, not zero (mirrors "
                "close_records_rail.check_spawn_ledger, which treats a "
                "missing spawns.tsv as unverifiable rather than an empty "
                "ledger)"
            ),
        )
    for line in lines:
        fields = _split_line(line)
        classified, malformed = _spawn_row_fields(fields)
        if classified is None:
            acc.add_unattributed(
                SPAWNS_LEDGER_NAME,
                malformed,
                _UNKNOWN_MODEL,
            )
            continue
        model = classified[2].strip() or _UNKNOWN_MODEL
        category, reason = classify_spawn_row(classified)
        if category is None:
            acc.add_unattributed(SPAWNS_LEDGER_NAME, reason, model)
        else:
            acc.add(model, category)
            acc.add_spawn_lane(classified[1].strip(), model, category)
    return LedgerSource(SPAWNS_LEDGER_NAME, present=True, rows=len(lines))


def _process_context(path: Path) -> LedgerSource:
    lines = _read_lines(path)
    if lines is None:
        return LedgerSource(
            CONTEXT_LEDGER_NAME,
            present=False,
            rows=0,
            note="not a failure — close_records_rail.py, § Queue CO row CO3",
        )
    return LedgerSource(
        CONTEXT_LEDGER_NAME,
        present=True,
        rows=len(lines),
        note="the Claude token side; carries no model field, contributes no matrix cell",
    )


def _instant(value: str) -> datetime | None:
    match = _TIMESTAMP.search(value)
    if not match:
        return None
    try:
        return datetime.fromisoformat(match.group().replace("Z", "+00:00"))
    except ValueError:
        return None


def _packet_final(path: Path) -> datetime | None:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    packet_date = None
    final = None
    for line in lines:
        dated = _PACKET_DATE.search(line)
        if dated:
            packet_date = dated.group()
        if "packet final" not in line:
            continue
        stamp = _TIMESTAMP.match(line)
        if stamp:
            final = _instant(stamp.group())
        else:
            clock = _PACKET_TIME.match(line)
            if clock and packet_date:
                final = _instant(f"{packet_date}T{clock.group(1)[:5]}:00Z")
    return final

def _usage_facade():
    """The verified usage facade. Never the adapter module."""
    name = "_mix_report_usage"
    module = sys.modules.get(name)
    if module is not None:
        return module
    path = Path(__file__).resolve().parents[2] / "scripts" / "lane_engine_identity.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _apply_usage_message(messages, sent_finals, record, packet_path):
    """Merge one adapter message record. Absent counts stay absent."""
    stamp = record.get("time")
    when = _instant(stamp) if isinstance(stamp, str) else None
    if when is None:
        return
    for text in record.get("sent_texts") or []:
        if text == f"packet final: {packet_path}":
            sent_finals.append(when)
    key = record.get("id")
    if not isinstance(key, str) or not key:
        return
    model = record.get("model") if isinstance(record.get("model"), str) else ""
    item = messages.setdefault(key, {"model": model, "first": when, "counts": {}})
    item["first"] = min(item["first"], when)
    for name in ("input", "cache_read", "cache_write", "output"):
        if name not in record:
            continue
        value = record[name]
        if isinstance(value, int) and value >= 0:
            item["counts"][name] = max(item["counts"].get(name, 0), value)


def _second_family_messages(paths, packet_path, messages, sent_finals) -> bool:
    """Fill messages from ``U.records``. True when any expected log is unavailable.

    The adapter returns the whole log. Cut-off, cross-file de-duplication and
    token arithmetic stay here. An unavailable log is not an empty message list.
    ``utf8_clean`` false is the adapter's replacement decode. Those records are
    the figures, the same as the previous replacement read, and are not
    unavailable.
    """
    saw_file = False
    facade = _usage_facade()
    for path in paths:
        if not path.is_file():
            continue
        saw_file = True
        request_path = str(path if path.is_absolute() else path.resolve())
        try:
            response = facade.engine_call("U", "records", {"path": request_path})
        except facade.Refusal:
            return True
        if response.get("status") != "ok":
            return True
        # utf8_clean false stays on this path: replacement records, not unavailable.
        for record in response["messages"]:
            _apply_usage_message(messages, sent_finals, record, packet_path)
    return not saw_file



def _post_final(scratch: Path, claude_projects: Path, omp_sessions: Path,
                packet_paths: tuple[Path, ...]) -> tuple[PostFinal, ...]:
    rows = _read_lines(scratch / LIFECYCLE_LEDGER_NAME) or []
    launches: dict[str, tuple[str, str]] = {}
    sessions: dict[str, str] = {}
    finals: dict[str, datetime] = {}
    for row in rows:
        fields = row.split("\t")
        if len(fields) != 13:
            continue
        stamp, event, label = fields[:3]
        if event == "launch":
            launches[label] = (fields[3], fields[4])
        elif event == "watch" and fields[6] != "-":
            sessions[label] = fields[6]
        elif event in ("ack", "acknowledge", "retire"):
            instant = _instant(stamp)
            if instant is not None:
                finals[label] = min(finals.get(label, instant), instant)

    weights = TOKEN_WEIGHTS
    model_weights = MODEL_WEIGHTS
    model_token_weights = MODEL_TOKEN_WEIGHTS
    results = []
    for label, (harness, cwd) in sorted(launches.items()):
        final = finals.get(label)
        for packet_path in packet_paths:
            if packet_path.name == f"handoff-{label}.txt":
                packet_final = _packet_final(packet_path)
                if packet_final is not None:
                    final = min(final, packet_final) if final is not None else packet_final
                break
        session_id = sessions.get(label)
        paths: list[Path] = []
        if session_id and harness == "claude":
            slug = spawn_ledger._claude_project_slug(Path(cwd))
            paths = [claude_projects / slug / f"{session_id}.jsonl"]
        elif session_id and harness == "omp":
            paths = sorted(omp_sessions.glob(f"*/*_{session_id}.jsonl"))
        if final is None and not paths:
            results.append(PostFinal(label, None, None, None, None, None, None, None))
            continue
        # A transcript that cannot be located does not prove zero subsequent turns.
        if not paths or not any(path.is_file() for path in paths):
            results.append(PostFinal(label, final.isoformat() if final else None,
                                     None, None, None, None, None, None))
            continue

        # Claude may repeat a streamed response on several lines. Merge usage
        # snapshots by field maximum, keyed by message.id across files.
        # The second-family branch does not parse the log: U returns the whole
        # session, and the cut-off (including a packet-final send in that
        # session) is applied below.
        messages: dict[str, dict] = {}
        packet_path = str(scratch / f"handoff-{label}.txt")
        sent_finals: list[datetime] = []
        if harness == "omp":
            if _second_family_messages(paths, packet_path, messages, sent_finals):
                results.append(PostFinal(label, final.isoformat() if final else None,
                                         None, None, None, None, None, None))
                continue
        else:
            for path in paths:
                try:
                    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                for line_number, line in enumerate(lines):
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(record, dict):
                        continue
                    message = record.get("message")
                    if not isinstance(message, dict) or record.get("type") not in ("assistant", "message"):
                        continue
                    if record.get("type") == "message" and message.get("role") != "assistant":
                        continue
                    if record.get("isSidechain") is True:
                        continue
                    stamp = record.get("timestamp")
                    when = _instant(stamp) if isinstance(stamp, str) else None
                    if when is None:
                        continue
                    for block in message.get("content") or []:
                        if not isinstance(block, dict):
                            continue
                        if block.get("name") != "SendMessage" or block.get("type") not in ("tool_use", "toolCall"):
                            continue
                        arguments = block.get("input")
                        if isinstance(arguments, dict) and arguments.get("message") == f"packet final: {packet_path}":
                            sent_finals.append(when)
                    usage = message.get("usage")
                    if not isinstance(usage, dict):
                        usage = {}
                    msg_id = message.get("id")
                    key = (f"message:{msg_id}" if msg_id else
                           f"{path}:{record.get('id') or f'line:{line_number}'}")
                    model = message.get("model") or ""
                    item = messages.setdefault(key, {"model": model,
                                                     "first": when, "counts": {}})
                    item["first"] = min(item["first"], when)
                    names = (
                        ("input", "input_tokens"),
                        ("cache_read", "cache_read_input_tokens"),
                        ("cache_write", "cache_creation_input_tokens"),
                        ("output", "output_tokens"),
                    )
                    for name, field in names:
                        value = usage.get(field)
                        if isinstance(value, int) and value >= 0:
                            item["counts"][name] = max(item["counts"].get(name, 0), value)
        if sent_finals:
            sent_final = min(sent_finals)
            final = min(final, sent_final) if final is not None else sent_final
        if final is None:
            results.append(PostFinal(label, None, None, None, None, None, None, None))
            continue
        later = [item for item in messages.values() if item["first"] > final]
        if any(len(item["counts"]) != 4 for item in later):
            results.append(PostFinal(label, final.isoformat(), len(later), None,
                                     None, None, None, None))
            continue
        totals = {name: sum(item["counts"].get(name, 0) for item in later)
                  for name in ("input", "cache_read", "cache_write", "output")}
        cost = sum(weighted_tokens(item["counts"], weights,
                    resolve_model_weight(item["model"], model_weights),
                    resolve_model_weight(item["model"], model_token_weights,
                                         None)) for item in later)
        results.append(PostFinal(label, final.isoformat(), len(later), totals["input"],
                                 totals["cache_read"], totals["cache_write"],
                                 totals["output"], round(cost, 2)))
    return tuple(results)


def build_report(scratch: Path, *, claude_projects: Path | None = None,
                 omp_sessions: Path | None = None,
                 packet_paths: tuple[Path, ...] = ()) -> MixReport:
    """Read the ledgers and matching transcripts, then build the report.

    Never raises for an absent or unreadable ledger, an absent `scratch`
    itself, or a malformed line — those all become sources/unattributed
    facts on the returned report. This is a receipt: it only reads."""
    scratch = Path(scratch)
    acc = _Accumulator()
    launch_source = _process_launch_ledger(scratch / LAUNCH_LEDGER_NAME, acc)
    spawns_source = _process_spawns(scratch / SPAWNS_LEDGER_NAME, acc)
    context_source = _process_context(scratch / CONTEXT_LEDGER_NAME)
    return MixReport(
        matrix=acc.matrix,
        unattributed=acc.unattributed_groups(),
        warnings=acc.same_model_warnings(),
        sources=(launch_source, spawns_source, context_source),
        post_final=_post_final(scratch, claude_projects or spawn_ledger.CLAUDE_PROJECTS_DIR,
                               omp_sessions or spawn_ledger.SESSIONS_DIR, packet_paths),
    )


def render_text(report: MixReport) -> str:
    """The model × category table, plus the reviewer split, the
    unattributed lines (always present, even when empty), and the source
    facts — plain text, stdlib only."""
    models = sorted(report.matrix.keys())
    lines: list[str] = []

    header = ["model"] + list(CATEGORIES) + ["total"]
    widths = [max(len(header[i]), 5) for i in range(len(header))]
    widths[0] = max(widths[0], *(len(m) for m in models)) if models else widths[0]

    def fmt_row(cells: list[str]) -> str:
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(cells))

    lines.append(fmt_row(header))
    if not models:
        lines.append("(no launches recorded)")
    for model in models:
        counts = report.matrix[model]
        row_total = sum(counts.get(c, 0) for c in CATEGORIES)
        cells = [model] + [str(counts.get(c, 0)) for c in CATEGORIES] + [str(row_total)]
        lines.append(fmt_row(cells))
    if models:
        col_totals = [
            sum(report.matrix[m].get(c, 0) for m in models) for c in CATEGORIES
        ]
        grand_total = sum(col_totals)
        totals_row = ["TOTAL"] + [str(n) for n in col_totals] + [str(grand_total)]
        lines.append(fmt_row(totals_row))

    lines.append("")
    lines.append(
        f"reviewer split: mandatory (reviewer-empirical) = "
        f"{report.mandatory_total} · discretionary (reviewer-blind) = "
        f"{report.discretionary_total}"
    )

    lines.extend(report.warnings)

    lines.append("")
    lines.append(f"unattributed: {sum(g.count for g in report.unattributed)}")
    if not report.unattributed:
        lines.append("  (none — every row classified)")
    for g in report.unattributed:
        model_list = ", ".join(g.models)
        lines.append(f"  - {g.source}: {g.count} — {g.reason} (models: {model_list})")

    lines.append("")
    for s in report.sources:
        state = f"present ({s.rows} rows)" if s.present else "absent"
        note = f" — {s.note}" if s.note else ""
        lines.append(f"source: {s.name} = {state}{note}")

    lines.append("")
    lines.append("post-final turns and weighted cost (input-equivalent tokens):")
    if not report.post_final:
        lines.append("  (no launches recorded)")
    for item in report.post_final:
        if item.final_at is None:
            lines.append(f"  {item.label}: no-final")
        elif item.turns is None:
            lines.append(f"  {item.label}: final={item.final_at} transcript unavailable")
        elif item.weighted_cost is None:
            lines.append(f"  {item.label}: final={item.final_at} turns={item.turns} usage unavailable")
        else:
            lines.append(
                f"  {item.label}: final={item.final_at} turns={item.turns} "
                f"input={item.input_tokens} cache-read={item.cache_read_tokens} "
                f"cache-creation={item.cache_creation_tokens} output={item.output_tokens} "
                f"weighted-cost={item.weighted_cost:.2f}"
            )

    return "\n".join(lines) + "\n"


def render_json(report: MixReport) -> str:
    return json.dumps(report.as_dict(), indent=2, sort_keys=True) + "\n"


def _report_packet_paths(scratch: Path, explicit: tuple[Path, ...] = ()) -> tuple[Path, ...]:
    return tuple(explicit) + tuple(sorted(Path(scratch).glob("handoff-*.txt")))


def write_report(scratch: Path, out_path: Path) -> Path:
    """Build the report for `scratch` and write its text rendering to
    `out_path` (parents created as needed). Returns `out_path`.

    This is the single call `delivery.close()` makes to land the report
    beside the close's own stamp file — see that module's `scratch` kwarg.
    """
    report = build_report(scratch, packet_paths=_report_packet_paths(scratch))
    text = render_text(report)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    return out_path


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mix_report.py",
        description=(
            "Model x category receipt joining launch-ledger.tsv, "
            "spawns.tsv, context.tsv and seat-lifecycle.tsv for one session's scratch dir. "
            "Routes nothing, gates nothing."
        ),
    )
    parser.add_argument("--scratch", required=True, type=Path, help="session scratch dir")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of the text table")
    parser.add_argument("--claude-projects", type=Path, help="Claude transcript projects root")
    parser.add_argument("--omp-sessions", type=Path, help="OMP transcript sessions root")
    parser.add_argument("--packet", action="append", type=Path, default=[],
                        help="handoff-<label>.txt packet path; repeat for multiple labels")
    args = parser.parse_args(argv)

    report = build_report(args.scratch, claude_projects=args.claude_projects,
                          omp_sessions=args.omp_sessions,
                          packet_paths=_report_packet_paths(args.scratch, tuple(args.packet)))
    sys.stdout.write(render_json(report) if args.json else render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
