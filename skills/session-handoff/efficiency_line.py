#!/usr/bin/env python3
"""efficiency_line.py — the close prints one efficiency line per wave.

Normative source: `roadmaps/context-diet.md` T11 and Queue row EO91 — the close
reads the ledgers it already holds and prints, per merged row and by model
family, the lane launches and tokens spent, the rounds the row needed to reach
APPROVE, and the orchestrator's own context at the close. Every pool decision
in a wave used to be argued from memory; this puts the number where the next
CHART reads it. **This is a RECEIPT. It routes nothing, gates nothing, and must
never change a routing decision.** It only reads; it never writes a ledger.

Session inputs from one scratch dir (absent evidence prints `n/a`, never a
zero or estimate):

  `spawns.tsv`        one row per lane launch (`scripts/lane-launch.sh`,
                      `scripts/roll-queue.sh`, `scripts/roll-post-fix.sh`, and
                      the in-seat Agent rows `spawn_ledger.py --reconcile-
                      transcript` appends). Label, model and artifact path come
                      from here; `mix_report.classify_spawn_row` decides which
                      rows are build or review lanes.
  lane token usage    OMP lanes: the terminal `agent_end` event's `messages[]`
                      in `<result stem>.events.jsonl`, beside the artifact the
                      spawn row names (the same selector `serotine_usage.py`
                      uses). Claude Agent rows: the child transcript
                      `<claude projects>/*/<parent>/subagents/agent-<child>.jsonl`
                      the row's `parent=` / `child=` fields name, deduplicated by
                      API message id (the transcript logs one line per content
                      block). A lane whose usage cannot be read in full is
                      counted as unmetered, never as zero.
  the row ledger      `--items <json>`: the close's own per-item JSON (the same
                      `{"items": [{item_id, outcome, pr_refs}]}` shape
                      `wave_card.py` and `pr_count_autodiff.py` take). Merged
                      rows are the items whose outcome is `DONE`; their
                      `pr_refs` join a row to its review receipts. Without it
                      every row seen in `spawns.tsv` is reported and the line
                      says the merged set was not verified.
  review receipts     `<scratch>/receipts/pr-<n>-<lane>-r<round>/review-run.json`
                      (`scripts/review`): verdict `approved` / `changes_requested`
                      per lane and round.
  `context.tsv`       the orchestrator's own turns, context and peak at its last
                      recorded launch (`spawn_ledger.py`); that is the close-time
                      reading this module can see, not a fresh sample.
  `lane-picks.jsonl`  the pool meter readings `lane-launch.sh` logged at each
                      launch; the first and last reading per pool window.
  model inventory     shared pool configuration and model registry, including
                      the required registry baseline and optional overlay;
                      discovered only when a build/review lane is accepted.

Definitions the line uses:

  family     the registry's verbatim family for the exact recorded model id,
             otherwise `other`. Observed families sort alphabetically, with
             `other` last. Family tokens must match `[a-z][a-z0-9-]*`.
             Invalid configuration refuses this receipt, never the close.
  launches   spawn rows for build and review lanes of a merged row.
  wtok       input-equivalent tokens at the mix receipt's retained price ratios
             (`mix_report.TOKEN_WEIGHTS`: input 1, cache write 1.25, cache read
             0.1, output 5), NOT scaled by a per-model price. A volume figure
             comparable across families, not dollars.
  rows       the merged rows in which that family launched at least one lane;
             `/row` figures divide by it.
  rounds-to-APPROVE  per merged row, the round by which every reviewing lane had
             approved (the latest of each lane's first approved round); a row
             with no receipts, or a lane that never approved, is `unverified`.
             Grouped by the row's final builder: the family of the model that
             built its highest build round.

Stdlib only; reads only counters from a transcript, never its content.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "lanes"))

import mix_report
import spawn_ledger
from spawn_fields import split_trailing_attribution

LINE_PREFIX = "efficiency:"
ROOT = Path(__file__).resolve().parents[2]
_FAMILY_TOKEN = re.compile(r"[a-z][a-z0-9-]*")

BUILD_ROLE = "build"
REVIEW_ROLE = "review"
_ROLE_BY_CATEGORY = {
    "builder": BUILD_ROLE,
    "reviewer-empirical": REVIEW_ROLE,
    "reviewer-blind": REVIEW_ROLE,
}

_ROUND = re.compile(r"\br(\d+)\b")
_ROW_ID = re.compile(r"[A-Z]{2,}\d+[A-Za-z]*")
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_PR_REF = re.compile(r"(?:#|/pull/)(\d+)")
_RECEIPT_DIR = re.compile(r"^pr-(\d+)-(.+)-r(\d+)$")

SPAWNS_NAME = mix_report.SPAWNS_LEDGER_NAME
CONTEXT_NAME = mix_report.CONTEXT_LEDGER_NAME
RECEIPTS_DIR = "receipts"
RECEIPT_NAME = "review-run.json"
PICKS_NAME = "lane-picks.jsonl"


def _load_lib_module(name: str):
    """Load checkout-local shared code without discovering configuration."""
    module_name = f"efficiency_line_lib_{name}"
    cached = sys.modules.get(module_name)
    if cached is not None:
        return cached
    path = ROOT / "skills" / "_lib" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


pool_config = _load_lib_module("pool_config")
model_registry = _load_lib_module("model_registry")


class EfficiencyFamilyRegistryError(ValueError):
    """Configuration refused the efficiency receipt, not the close."""


def _families_by_id() -> dict[str, str]:
    try:
        config = pool_config.load_pool_config(
            model_selection_guard=ROOT / "scripts" / "model-selection.sh"
        )
        job_ids, model_pools = model_registry.job_ids_and_pools(config)
        registry = model_registry.load_model_registry(
            job_ids=job_ids, model_pools=model_pools
        )
    except (pool_config.PoolConfigError, model_registry.ModelRegistryError) as exc:
        raise EfficiencyFamilyRegistryError(
            f"efficiency_family_registry_invalid: {exc}"
        ) from exc
    families = {model: record.family for model, record in registry.records_by_id.items()}
    for family in families.values():
        if _FAMILY_TOKEN.fullmatch(family) is None:
            raise EfficiencyFamilyRegistryError(
                "efficiency_family_token_invalid: registry family must match "
                "[a-z][a-z0-9-]*"
            )
    return families


def family_of(model: str, families_by_id: dict[str, str]) -> str:
    """Exact registry identity; unknown models retain their accounting."""
    return families_by_id.get(model, "other")


def _ordered_families(families):
    return sorted(families, key=lambda family: (family == "other", family))


# ---------------------------------------------------------------------------
# Token readers — counters only, never content
# ---------------------------------------------------------------------------


def _count(value) -> int | None:
    """A reported token count as a non-negative int, or None when unusable."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    return None


def omp_events_tokens(path: Path) -> float | None:
    """Weighted tokens of one OMP lane from its terminal `agent_end` event.

    None when the stream is absent, damaged, has no terminal `agent_end`, or
    any assistant message lacks a usage object or a readable input or output
    count: a sum with a message missing is a number that looks real and is not.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    final = None
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            return None
        if (
            isinstance(event, dict)
            and event.get("type") == "agent_end"
            and event.get("isTerminal") is True
        ):
            final = event
    if final is None or not isinstance(final.get("messages"), list):
        return None
    total = 0.0
    seen = False
    for message in final["messages"]:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        usage = message.get("usage")
        if not isinstance(usage, dict):
            return None
        counts = {
            "input": _count(usage.get("input")),
            "output": _count(usage.get("output")),
            "cache_read": _count(usage.get("cacheRead")) if "cacheRead" in usage else 0,
            "cache_write": _count(usage.get("cacheWrite")) if "cacheWrite" in usage else 0,
        }
        if any(value is None for value in counts.values()):
            return None
        total += mix_report.weighted_tokens(counts)
        seen = True
    return total if seen else None


def claude_agent_tokens(projects: Path, parent: str, child: str) -> float | None:
    """Weighted tokens of one in-seat Claude Agent from its child transcript.

    One message is repeated across several transcript lines (one per content
    block), so usage snapshots merge by field maximum keyed on message id; the
    naive sum over-counts two to three times. None when the transcript is not
    found exactly once or any assistant record lacks a usage object or a
    readable input or output count.
    """
    if not (_SAFE_ID.fullmatch(parent or "") and _SAFE_ID.fullmatch(child or "")):
        return None
    try:
        matches = sorted(projects.glob(f"*/{parent}/subagents/agent-{child}.jsonl"))
    except OSError:
        return None
    if len(matches) != 1:
        return None
    try:
        lines = matches[0].read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    messages: dict[str, dict[str, int]] = {}
    for number, line in enumerate(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("type") != "assistant":
            continue
        message = record.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
            return None
        usage = message["usage"]
        key = f"message:{message.get('id')}" if message.get("id") else f"line:{number}"
        slot = messages.setdefault(key, {})
        for name, field_name in (
            ("input", "input_tokens"),
            ("output", "output_tokens"),
            ("cache_read", "cache_read_input_tokens"),
            ("cache_write", "cache_creation_input_tokens"),
        ):
            if field_name not in usage:
                continue
            value = _count(usage[field_name])
            if value is None:
                return None
            slot[name] = max(slot.get(name, 0), value)
    if not messages:
        return None
    total = 0.0
    for counts in messages.values():
        if "input" not in counts or "output" not in counts:
            return None
        total += mix_report.weighted_tokens(counts)
    return total


# ---------------------------------------------------------------------------
# Ledger readers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Lane:
    label: str
    row: str | None
    round: int
    role: str
    model: str
    family: str
    tokens: float | None


def _label_row(label: str, role_source: str) -> str | None:
    """The row id a spawn label names, or None when it names none."""
    if role_source == "agent":
        _prefix, _sep, remainder = label.partition(":")
        for token in remainder.split()[1:]:
            if _ROW_ID.fullmatch(token):
                return token
        return None
    row = mix_report._spawn_row(label)
    return row or None


def _lane_round(label: str) -> int:
    match = _ROUND.search(label)
    return int(match.group(1)) if match else 0


def _lane_tokens(
    kind_field: str, artifact: str, parent: str | None, child: str | None, projects: Path
) -> float | None:
    if kind_field.startswith("kind=agent"):
        if parent and child:
            return claude_agent_tokens(projects, parent, child)
        return None
    if not artifact.startswith("/"):
        return None
    stem = artifact[: -len(".json")] if artifact.endswith(".json") else artifact
    return omp_events_tokens(Path(stem + ".events.jsonl"))


def read_lanes(scratch: Path, projects: Path) -> tuple[list[Lane], int] | None:
    """`(build and review lanes, count of other rows)`, or None when absent.

    Rows that are not build or review lanes (lint/research/docs lanes, refused
    lanes, malformed rows, unrecognised labels) are counted, never dropped.
    """
    lines = mix_report._read_lines(scratch / SPAWNS_NAME)
    if lines is None:
        return None
    lanes: list[Lane] = []
    skipped = 0
    families_by_id = None
    for line in lines:
        raw = line.split("\t")
        fields, parents, children = split_trailing_attribution(
            raw, mix_report.SPAWNS_LEDGER_FIELDS
        )
        classified, _malformed = mix_report._spawn_row_fields(raw)
        if classified is None:
            skipped += 1
            continue
        label = classified[1].strip()
        model = classified[2].strip()
        kind_field = classified[3].strip()
        artifact = classified[4].strip()
        if label.startswith("agent:"):
            if kind_field == "kind=agent-build":
                role = BUILD_ROLE
            elif kind_field.startswith("kind=agent-review"):
                role = REVIEW_ROLE
            else:
                skipped += 1
                continue
            row = _label_row(label, "agent")
        else:
            category, _reason = mix_report.classify_spawn_row(classified)
            role = _ROLE_BY_CATEGORY.get(category or "")
            if role is None:
                skipped += 1
                continue
            row = _label_row(label, "lane")
        if families_by_id is None:
            families_by_id = _families_by_id()
        tokens = _lane_tokens(
            kind_field,
            artifact,
            parents[-1] if parents else None,
            children[-1] if children else None,
            projects,
        )
        lanes.append(
            Lane(label, row, _lane_round(label), role, model, family_of(model, families_by_id), tokens)
        )
    return lanes, skipped


def read_items(path: Path) -> dict[str, list[int]]:
    """`{merged row id: [PR numbers]}` from the close's per-item JSON.

    Raises ValueError on an unreadable or malformed file: the caller named it,
    so a wrong answer must be loud rather than an empty set.
    """
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"items file unreadable: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise ValueError("items file must be a JSON object with an items list")
    merged: dict[str, list[int]] = {}
    for entry in payload["items"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("item_id"), str):
            raise ValueError("every item needs a string item_id")
        if (entry.get("outcome") or "DONE") != "DONE":
            continue
        numbers = merged.setdefault(entry["item_id"], [])
        for ref in entry.get("pr_refs") or []:
            if isinstance(ref, int) and not isinstance(ref, bool):
                numbers.append(ref)
            elif isinstance(ref, str):
                numbers.extend(int(m) for m in _PR_REF.findall(ref))
    return merged


def read_receipts(scratch: Path) -> dict[int, list[tuple[str, int, str]]]:
    """`{pr: [(lane, round, verdict)]}` from the review runner's receipt store."""
    found: dict[int, list[tuple[str, int, str]]] = {}
    store = scratch / RECEIPTS_DIR
    try:
        paths = sorted(store.glob(f"*/{RECEIPT_NAME}"))
    except OSError:
        return found
    for path in paths:
        match = _RECEIPT_DIR.match(path.parent.name)
        if match is None or path.is_symlink():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict) or doc.get("pr") != int(match.group(1)):
            continue
        verdict = doc.get("verdict")
        if verdict not in ("approved", "changes_requested"):
            continue
        lane = doc.get("lane") if isinstance(doc.get("lane"), str) else match.group(2)
        found.setdefault(int(match.group(1)), []).append((lane, int(match.group(3)), verdict))
    return found


def rounds_to_approve(
    prs: list[int], receipts: dict[int, list[tuple[str, int, str]]]
) -> int | None:
    """The round by which every reviewing lane had approved on every PR, or None.

    First approvals are keyed by `(pr, lane)`: a lane approving one PR of a row
    never stands in for the same lane on another PR of that row.
    """
    first_approved: dict[tuple[int, str], int | None] = {}
    for pr in prs:
        for lane, number, verdict in receipts.get(pr, []):
            first_approved.setdefault((pr, lane), None)
            if verdict == "approved":
                current = first_approved[(pr, lane)]
                first_approved[(pr, lane)] = (
                    number if current is None else min(current, number)
                )
    if not prs or any(
        not any(key[0] == pr for key in first_approved) for pr in prs
    ):
        return None
    if any(value is None for value in first_approved.values()):
        return None
    return max(value for value in first_approved.values() if value is not None)


def read_context(scratch: Path) -> dict[str, int] | None:
    """The orchestrator's turns, context and peak at its last recorded launch."""
    lines = mix_report._read_lines(scratch / CONTEXT_NAME)
    if lines is None:
        return None
    last = None
    for line in lines:
        fields = line.split("\t")
        if len(fields) < 4 or fields[1] != "launch":
            continue
        values = {}
        for item in fields[3:]:
            name, _sep, value = item.partition("=")
            if name in ("turns", "context", "peak") and value.isdigit():
                values[name] = int(value)
        if "context" in values:
            last = values
    return last


def read_meters(scratch: Path) -> dict[str, tuple[float, float | None]]:
    """`{pool/window: (first, last)}` remaining percent from the lane-pick log.

    `first` is the first numeric reading. `last` is the latest observation of
    the window: None when that final sample carried no numeric reading, so an
    older value is never shown as the close-time endpoint.
    """
    lines = mix_report._read_lines(scratch / PICKS_NAME) or []
    first: dict[str, float] = {}
    last: dict[str, float | None] = {}
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        readings = record.get("readings") if isinstance(record, dict) else None
        if not isinstance(readings, dict):
            continue
        for pool, reading in readings.items():
            windows = reading.get("windows") if isinstance(reading, dict) else None
            for window in windows or []:
                if not isinstance(window, dict) or not isinstance(window.get("label"), str):
                    continue
                percent = window.get("remaining_percent")
                key = f"{pool}/{window['label']}"
                if isinstance(percent, bool) or not isinstance(percent, (int, float)):
                    last[key] = None
                    continue
                first.setdefault(key, float(percent))
                last[key] = float(percent)
    return {key: (first[key], last[key]) for key in sorted(first)}


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------


@dataclass
class FamilyTotals:
    launches: int = 0
    metered: int = 0
    tokens: float = 0.0
    rows: set[str] = field(default_factory=set)

    def add(self, lane: Lane) -> None:
        self.launches += 1
        if lane.tokens is not None:
            self.metered += 1
            self.tokens += lane.tokens


@dataclass(frozen=True)
class RowDetail:
    row: str
    builder_family: str | None
    rounds: int | None
    families: dict[str, FamilyTotals]


@dataclass(frozen=True)
class Efficiency:
    spawns_present: bool
    items_given: bool
    rows: tuple[RowDetail, ...]
    totals: dict[str, FamilyTotals]
    out_of_scope: int
    context: dict[str, int] | None
    meters: dict[str, tuple[float, float | None]]

    @property
    def line(self) -> str:
        return render_line(self)

    def as_dict(self) -> dict:
        return {
            "line": self.line,
            "items_given": self.items_given,
            "out_of_scope_lanes": self.out_of_scope,
            "context": self.context,
            "meters": {k: list(v) for k, v in self.meters.items()},
            "families": {
                f: {
                    "launches": t.launches,
                    "rows": len(t.rows),
                    "metered_lanes": t.metered,
                    "weighted_tokens": t.tokens if t.metered else None,
                }
                for f, t in self.totals.items()
            },
            "rows": [
                {
                    "row": r.row,
                    "builder_family": r.builder_family,
                    "rounds_to_approve": r.rounds,
                    "families": {
                        f: {
                            "launches": t.launches,
                            "metered_lanes": t.metered,
                            "weighted_tokens": t.tokens if t.metered else None,
                        }
                        for f, t in r.families.items()
                    },
                }
                for r in self.rows
            ],
        }


def build_report(
    scratch: Path,
    *,
    items_path: Path | None = None,
    claude_projects: Path | None = None,
) -> Efficiency:
    """Read session evidence; absent/malformed ledgers remain reportable.

    A wrong named item list raises ValueError. Invalid pool/registry inputs
    raise EfficiencyFamilyRegistryError; delivery records a skipped receipt.
    """
    scratch = Path(scratch)
    projects = Path(claude_projects) if claude_projects else spawn_ledger.CLAUDE_PROJECTS_DIR
    merged = read_items(items_path) if items_path is not None else None
    read = read_lanes(scratch, projects)
    lanes, skipped = read if read is not None else ([], 0)
    receipts = read_receipts(scratch)

    by_row: dict[str, list[Lane]] = {}
    out_of_scope = skipped
    for lane in lanes:
        if lane.row is None or (merged is not None and lane.row not in merged):
            out_of_scope += 1
            continue
        by_row.setdefault(lane.row, []).append(lane)
    row_ids = sorted(merged) if merged is not None else sorted(by_row)

    totals: dict[str, FamilyTotals] = {}
    details: list[RowDetail] = []
    for row in row_ids:
        families: dict[str, FamilyTotals] = {}
        builds = [lane for lane in by_row.get(row, []) if lane.role == BUILD_ROLE]
        builder = None
        if builds:
            builder = max(enumerate(builds), key=lambda pair: (pair[1].round, pair[0]))[1].family
        for lane in by_row.get(row, []):
            families.setdefault(lane.family, FamilyTotals()).add(lane)
            totals.setdefault(lane.family, FamilyTotals()).add(lane)
            totals[lane.family].rows.add(row)
        rounds = (
            rounds_to_approve(merged[row], receipts)
            if merged is not None and builder is not None
            else None
        )
        ordered_families = {f: families[f] for f in _ordered_families(families)}
        details.append(RowDetail(row, builder, rounds, ordered_families))
    ordered = {f: totals[f] for f in _ordered_families(totals)}
    return Efficiency(
        spawns_present=read is not None,
        items_given=merged is not None,
        rows=tuple(details),
        totals=ordered,
        out_of_scope=out_of_scope,
        context=read_context(scratch),
        meters=read_meters(scratch),
    )


def _fmt_percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}"


def _fmt_tokens(value: float) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}k"
    return f"{value:.0f}"


def _family_segment(family: str, totals: FamilyTotals, *, aggregate: bool = True) -> str:
    """One family's launches and tokens; `aggregate` adds rows and the /row mean."""
    head = f"{family} launches={totals.launches}"
    if aggregate:
        head += f" rows={len(totals.rows)}"
    if totals.metered:
        tokens = f"wtok={_fmt_tokens(totals.tokens)}"
        if aggregate:
            tokens += f" ({_fmt_tokens(totals.tokens / len(totals.rows))}/row)"
    else:
        tokens = "wtok=n/a"
    return f"{head} {tokens} metered={totals.metered}/{totals.launches}"


def _rounds_segment(report: Efficiency) -> str:
    if not report.items_given:
        return "rounds-to-APPROVE n/a (no item list)"
    values: dict[str, list[int]] = {}
    unverified = 0
    for row in report.rows:
        if row.rounds is None:
            unverified += 1
        elif row.builder_family is not None:
            values.setdefault(row.builder_family, []).append(row.rounds)
    parts = [
        f"{family}={sum(values[family]) / len(values[family]):.1f}(n={len(values[family])})"
        for family in _ordered_families(values)
    ]
    text = " ".join(parts) if parts else "n/a"
    suffix = f" unverified={unverified}" if unverified else ""
    return f"rounds-to-APPROVE by builder {text}{suffix}"


def render_line(report: Efficiency) -> str:
    """The one line the close prints."""
    if not report.spawns_present:
        return f"{LINE_PREFIX} n/a ({SPAWNS_NAME} absent)"
    kind = "merged rows" if report.items_given else "rows seen (merged set not verified)"
    parts = [f"{kind}={len(report.rows)}"]
    parts.extend(_family_segment(f, t) for f, t in report.totals.items())
    parts.append(_rounds_segment(report))
    context = report.context
    if context is None:
        parts.append("orchestrator context n/a")
    else:
        text = f"orchestrator context={context['context']}"
        for name in ("peak", "turns"):
            if name in context:
                text += f" {name}={context[name]}"
        parts.append(text)
    if report.meters:
        parts.append(
            "meters "
            + " ".join(
                f"{key} {a:.1f}->{_fmt_percent(b)}" for key, (a, b) in report.meters.items()
            )
        )
    else:
        parts.append("meters n/a")
    if report.out_of_scope:
        parts.append(f"out-of-scope lanes={report.out_of_scope}")
    return f"{LINE_PREFIX} " + " | ".join(parts)


def render_text(report: Efficiency) -> str:
    """The line, then one detail line per row (the written receipt)."""
    lines = [render_line(report)]
    if report.spawns_present and report.rows:
        lines.append("")
        lines.append("per row:")
        for row in report.rows:
            rounds = "n/a" if row.rounds is None else str(row.rounds)
            head = f"  {row.row}: builder={row.builder_family or 'n/a'} rounds-to-APPROVE={rounds}"
            parts = [head] + [
                _family_segment(f, t, aggregate=False) for f, t in row.families.items()
            ]
            lines.append(" | ".join(parts))
    return "\n".join(lines) + "\n"


def write_report(report: Efficiency, out_path: Path) -> Path:
    """Write the text rendering to `out_path` (parents created as needed)."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_text(report), encoding="utf-8")
    return out_path


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="efficiency_line.py",
        description=(
            "The close's efficiency line: lane launches and tokens per merged row "
            "by model family, rounds-to-APPROVE, orchestrator context. Routes "
            "nothing, gates nothing."
        ),
    )
    parser.add_argument("--scratch", required=True, type=Path, help="session scratch dir")
    parser.add_argument("--items", type=Path, help="the close's per-item JSON (merged = DONE)")
    parser.add_argument("--claude-projects", type=Path, help="Claude transcript projects root")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    args = parser.parse_args(argv)
    try:
        report = build_report(
            args.scratch, items_path=args.items, claude_projects=args.claude_projects
        )
    except ValueError as exc:
        sys.stderr.write(f"efficiency_line: {exc}\n")
        return 2
    if args.json:
        sys.stdout.write(json.dumps(report.as_dict(), indent=2) + "\n")
    else:
        sys.stdout.write(render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
