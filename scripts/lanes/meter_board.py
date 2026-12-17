#!/usr/bin/env python3
"""Print one live Claude/OMP pool snapshot and assess binding-window runway.

The command samples the Anthropic plan meter and ``omp usage`` exactly once.
Every quota window declared in the loaded pool configuration is assessed
from that frozen snapshot.  A pool's binding window is the available window
with the lowest ratio of remaining quota share to remaining time share.

This is deliberately not a burn forecast.  The notification condition compares
only two current facts:

    remaining quota share < remaining window share

Window durations come from the declared labels: numeric ``h``/``d`` labels,
``weekly`` (seven days), and ``monthly`` (thirty days).  An unknown label has
no guessed duration; that window renders UNAVAILABLE and remains non-blocking.

An optional hand-entered ``pool-manual.json`` (banked resets, per-model
dollar pools) is read when its path is supplied; an entry whose ``as_of`` is
more than seven days before the snapshot renders STALE.

``build_snapshot_receipt`` accepts an optional notifier.  It is called once
when at least one pool's binding window is tight.  Notifier failure is recorded
as non-blocking.  The CLI wires no external notifier and always exits zero
after printing the receipt.

Pool guidance (a dated burn or protect note from the local ledger) is printed
beside the meters when a ledger path is supplied.  It is shown, never acted on:
it changes no model order and no review requirement.  A burn on a pool with no
qualified model is reported as ignored, with the reason.

Root selection uses HARNESS_ROOT or the external user override at
``skill-config/session-handoff.json`` in the home folder's ``.claude``.
Packaged skill config is ignored. Supplying both pool paths bypasses root and
override discovery.
"""

from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import json
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Collection, Optional

MANUAL_FILENAME = "pool-manual.json"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="meter_board.py",
        description="Print one Claude + secondary usage snapshot with tight-runway status.",
    )
    parser.add_argument("--token-command", default=None)
    parser.add_argument(
        "--usage-file",
        default=None,
        help="read the Claude usage JSON from this file instead of the live reader",
    )
    parser.add_argument("--timeout", type=int, default=None)
    parser.add_argument("--cache-file", default=None)
    parser.add_argument(
        "--secondary-usage-file",
        default=None,
        help="path to a file holding this run's captured secondary usage text",
    )
    parser.add_argument(
        "--secondary-usage-stdin",
        action="store_true",
        help="read the captured secondary usage text from stdin instead of sampling it",
    )
    parser.add_argument(
        "--secondary-usage-as-of",
        default=None,
        help=(
            "the time a supplied secondary usage paste was captured; live sampling "
            "records its own UTC timestamp"
        ),
    )
    parser.add_argument(
        "--pool-config",
        default=None,
        help="optional pool_config override merged over the pool baseline",
    )
    parser.add_argument("--work-kind", help="work kind for the optional assurance status line")
    parser.add_argument("--builder", help="builder model for the optional assurance status line")
    parser.add_argument("--unavailable-pool", action="append", default=[],
                        help="pool unable to run the review; repeat for each unavailable pool")
    parser.add_argument(
        "--pool-manual",
        default=None,
        help=f"hand-entered ledger; default <harness root>/{MANUAL_FILENAME} when present",
    )
    parser.add_argument(
        "--ledger-db",
        default=None,
        help="absolute path of the local ledger holding pool guidance; default $LEDGER_DB",
    )
    return parser


# Direct help must not depend on the external meter declaration. Imports keep
# their ordinary declaration validation; every other argv takes the old path.
if __name__ == "__main__" and sys.argv[1:] == ["--help"]:
    _parser().parse_args()


ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import anthropic_usage  # noqa: E402  (see HERE/sys.path shim above)

if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
import lane_engine_identity  # noqa: E402

UNAVAILABLE = anthropic_usage.UNAVAILABLE
MODEL_SELECTION_PATH = ROOT / "scripts" / "model-selection.sh"


def _load_lib_module(name: str):
    """Load a ``skills/_lib`` module by explicit path, registered in
    ``sys.modules`` under a prefixed name (its dataclasses need that)."""
    module_name = f"meter_board_lib_{name}"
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
harness_root = _load_lib_module("harness_root")
overrides = _load_lib_module("overrides")

MANUAL_STALE_AFTER = timedelta(days=7)


@dataclass(frozen=True)
class PrimaryPoolSpec:
    """A meter block and the fixed duration of its quota window."""

    label: str
    payload_key: str
    window_seconds: int


DEFAULT_PRIMARY_POOLS: tuple[PrimaryPoolSpec, ...] = (
    PrimaryPoolSpec("5h", "five_hour", 5 * 60 * 60),
    PrimaryPoolSpec("7d", "seven_day", 7 * 24 * 60 * 60),
)


@dataclass(frozen=True)
class PoolAssessment:
    label: str
    status: str  # "tight", "healthy", or UNAVAILABLE
    remaining_quota_share: Optional[Decimal] = None
    remaining_window_share: Optional[Decimal] = None
    resets_at: Optional[str] = None
    detail: Optional[str] = None
    pool_id: str = "claude"
    pool_label: str = "Claude"


@dataclass(frozen=True)
class SnapshotReceipt:
    text: str
    warning: Optional[str]
    notification_error: Optional[str] = None
    runway_warning: Optional[str] = None

    @property
    def tight(self) -> bool:
        return self.warning is not None


@dataclass(frozen=True)
class OmpUsageSample:
    text: Optional[str]
    checked_at: Optional[str]

@dataclass(frozen=True)
class PoolWindowSpec:
    pool_id: str
    pool_label: str
    label: str
    window_seconds: Optional[int]


POOL_LABELS = {
    "claude": "Claude",
    "openai-codex": "OpenAI Codex",
    "xai-grok": "Grok",
    "google-antigravity-gemini": "Google Antigravity Gemini",
    "google-antigravity-shared": "Google Antigravity Shared",
}


def _window_seconds(label: str) -> Optional[int]:
    """Return the duration declared by a canonical window label."""
    match = re.fullmatch(r"(\d+)([hd])", label)
    if match:
        amount = int(match.group(1))
        unit_seconds = 60 * 60 if match.group(2) == "h" else 24 * 60 * 60
        return amount * unit_seconds
    if label.endswith("weekly"):
        return 7 * 24 * 60 * 60
    if label == "monthly":
        return 30 * 24 * 60 * 60
    return None


def declared_windows(config: Any) -> tuple[PoolWindowSpec, ...]:
    """The quota windows of the loaded pool configuration (seed, baseline and
    overlay). No configuration gives no windows, never a default set."""
    if config is None:
        return ()
    return tuple(
        PoolWindowSpec(
            pool_id=pool.id,
            pool_label=POOL_LABELS.get(pool.id, pool.id),
            label=window,
            window_seconds=_window_seconds(window),
        )
        for pool in config.pools
        for window in pool.windows  # an api pool declares none
    )


def retired_patterns() -> tuple[str, ...]:
    """The retired-pool rule, read through the guard (the declared engine)."""
    return pool_config.read_retired_pool_policy(MODEL_SELECTION_PATH)


def retired_pool(pool_id: Any, patterns: Collection[str]) -> bool:
    """Whether the trimmed, lower-cased id matches a retired pattern."""
    normalized = str(pool_id).strip().lower()
    return any(fnmatch.fnmatchcase(normalized, pattern) for pattern in patterns)


def _baseline_config() -> Any:
    """The effective baseline as the assurance reference; None only when the
    exact `pool_config_unconfigured` refusal says there is no baseline."""
    try:
        return pool_config.load_pool_config(None, model_selection_guard=MODEL_SELECTION_PATH)
    except pool_config.PoolConfigError as exc:
        if (
            type(exc) is pool_config.PoolConfigError
            and exc.args == (pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE,)
        ):
            return None
        raise


def _parse_timestamp(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _unavailable_assessment(
    label: str,
    detail: str,
    *,
    pool_id: str = "claude",
    pool_label: str = "Claude",
) -> PoolAssessment:
    return PoolAssessment(
        label=label,
        status=UNAVAILABLE,
        detail=detail,
        pool_id=pool_id,
        pool_label=pool_label,
    )


def _assess_values(
    spec: PoolWindowSpec,
    utilization: Any,
    remaining_seconds: Decimal,
    resets_at: str,
) -> PoolAssessment:
    if spec.window_seconds is None:
        return _unavailable_assessment(
            spec.label,
            "window duration cannot be established from its declared label",
            pool_id=spec.pool_id,
            pool_label=spec.pool_label,
        )
    if isinstance(utilization, bool) or not isinstance(utilization, (int, float, str)):
        return _unavailable_assessment(
            spec.label,
            "utilization is missing or invalid",
            pool_id=spec.pool_id,
            pool_label=spec.pool_label,
        )
    try:
        used_share = Decimal(str(utilization)) / Decimal(100)
    except (InvalidOperation, ValueError):
        return _unavailable_assessment(
            spec.label,
            "utilization is missing or invalid",
            pool_id=spec.pool_id,
            pool_label=spec.pool_label,
        )
    if not used_share.is_finite() or used_share < 0 or used_share > 1:
        return _unavailable_assessment(
            spec.label,
            "utilization is outside 0%..100%",
            pool_id=spec.pool_id,
            pool_label=spec.pool_label,
        )
    if remaining_seconds < 0 or remaining_seconds > spec.window_seconds:
        return _unavailable_assessment(
            spec.label,
            "reset is outside the pool's current window",
            pool_id=spec.pool_id,
            pool_label=spec.pool_label,
        )

    remaining_quota_share = Decimal(1) - used_share
    remaining_window_share = remaining_seconds / Decimal(spec.window_seconds)
    status = "tight" if remaining_quota_share < remaining_window_share else "healthy"
    return PoolAssessment(
        label=spec.label,
        status=status,
        remaining_quota_share=remaining_quota_share,
        remaining_window_share=remaining_window_share,
        resets_at=resets_at,
        pool_id=spec.pool_id,
        pool_label=spec.pool_label,
    )


def assess_primary_pools(
    reading: "anthropic_usage.UsageReading",
    primary_pools: tuple[PrimaryPoolSpec, ...] = DEFAULT_PRIMARY_POOLS,
) -> list[PoolAssessment]:
    """Classify Claude's scalar windows from one frozen reading."""
    if not reading.ok:
        detail = f"{reading.refusal}: {reading.detail}"
        return [_unavailable_assessment("plan meter", detail)]

    checked_at = _parse_timestamp(reading.checked_at)
    if checked_at is None:
        return [
            _unavailable_assessment(spec.label, "sample checked_at is missing or invalid")
            for spec in primary_pools
        ]

    payload = reading.raw if isinstance(reading.raw, dict) else {}
    assessments: list[PoolAssessment] = []
    for primary in primary_pools:
        block = payload.get(primary.payload_key)
        if not isinstance(block, dict):
            assessments.append(_unavailable_assessment(primary.label, "meter block is missing"))
            continue
        reset_value = block.get("resets_at")
        resets_at = _parse_timestamp(reset_value)
        if resets_at is None:
            assessments.append(
                _unavailable_assessment(primary.label, "resets_at is missing or invalid")
            )
            continue
        spec = PoolWindowSpec("claude", "Claude", primary.label, primary.window_seconds)
        assessments.append(
            _assess_values(
                spec,
                block.get("utilization"),
                Decimal(str((resets_at - checked_at).total_seconds())),
                str(reset_value),
            )
        )
    return assessments


def _binding_score(assessment: PoolAssessment) -> Decimal:
    if not assessment.remaining_window_share:
        return Decimal("Infinity")
    return assessment.remaining_quota_share / assessment.remaining_window_share


def _parse_omp_assessments(
    omp_usage_text: Optional[str], windows: tuple[PoolWindowSpec, ...]
) -> dict[tuple[str, str], PoolAssessment]:
    candidates: dict[tuple[str, str], list[PoolAssessment]] = defaultdict(list)
    malformed: dict[tuple[str, str], str] = {}
    if not omp_usage_text:
        return {}
    try:
        readings = lane_engine_identity.engine_call(
            "U", "decode", {"text": omp_usage_text}
        )["readings"]
    except ValueError:
        return {}
    specs = {(spec.pool_id, spec.label): spec for spec in windows}
    for item in readings:
        key = (item["pool"], item["window"])
        if key not in specs:
            continue
        if item["status"] == "unparseable":
            malformed[key] = "usage line is unparseable"
            continue
        remaining = Decimal(item["reset_seconds"])
        candidates[key].append(
            _assess_values(specs[key], item["used_percent"], remaining, f"in {remaining}s")
        )

    parsed: dict[tuple[str, str], PoolAssessment] = {}
    for key, values in candidates.items():
        parsed[key] = min(values, key=_binding_score)
    for key, detail in malformed.items():
        spec = specs[key]
        parsed[key] = _unavailable_assessment(
            spec.label,
            detail,
            pool_id=spec.pool_id,
            pool_label=spec.pool_label,
        )
    return parsed


def _label_in_family(display_name: Any, family: str) -> bool:
    """True when a usage-limit label names ``family`` as an ordered prefix.

    The bare name ("Fable") and a versioned name ("Fable 5.2", "Fable-5-2")
    belong to the family; a longer word that merely starts with the same
    letters ("Fableton") and any other family stay unmatched, so an unknown
    label never borrows another family's runway.
    """
    if not isinstance(display_name, str):
        return False
    name = display_name.strip().lower()
    if not name.startswith(family):
        return False
    rest = name[len(family):]
    return rest == "" or not rest[0].isalpha()


def _assess_fable_window(
    reading: "anthropic_usage.UsageReading",
    spec: PoolWindowSpec,
) -> PoolAssessment:
    checked_at = _parse_timestamp(reading.checked_at)
    payload = reading.raw if isinstance(reading.raw, dict) else {}
    limits = payload.get("limits")
    if checked_at is None or not isinstance(limits, list):
        return _unavailable_assessment(
            spec.label,
            "Fable weekly limit is unavailable",
            pool_id=spec.pool_id,
            pool_label=spec.pool_label,
        )
    candidates: list[PoolAssessment] = []
    for limit in limits:
        if not isinstance(limit, dict) or not limit.get("is_active"):
            continue
        scope = limit.get("scope")
        model = scope.get("model") if isinstance(scope, dict) else None
        display_name = model.get("display_name") if isinstance(model, dict) else None
        if not _label_in_family(display_name, "fable"):
            continue
        reset_value = limit.get("resets_at")
        resets_at = _parse_timestamp(reset_value)
        if resets_at is None:
            continue
        assessment = _assess_values(
            spec,
            limit.get("percent"),
            Decimal(str((resets_at - checked_at).total_seconds())),
            str(reset_value),
        )
        candidates.append(assessment)
    if candidates:
        # More than one active Fable entry (a versioned and a bare label):
        # the tighter runway is the one a seat paces by. An entry that cannot
        # be assessed scores as unbounded, so a valid entry always wins and a
        # lone bad entry keeps its own stated reason.
        return min(candidates, key=_binding_score)
    return _unavailable_assessment(
        spec.label,
        "Fable weekly limit is unavailable",
        pool_id=spec.pool_id,
        pool_label=spec.pool_label,
    )


def assess_declared_pools(
    reading: "anthropic_usage.UsageReading",
    omp_usage_text: Optional[str],
    primary_pools: tuple[PrimaryPoolSpec, ...] = DEFAULT_PRIMARY_POOLS,
    enabled_pools: Optional[Collection[str]] = None,
    *,
    omp_assessments: Optional[dict[tuple[str, str], PoolAssessment]] = None,
    windows: tuple[PoolWindowSpec, ...],
) -> list[PoolAssessment]:
    """Assess every window of ``windows`` (``declared_windows(config)``). With
    ``enabled_pools``, only the windows of those pools are assessed, so a pool
    the person does not have prints no line."""
    if omp_assessments is None:
        omp_assessments = (
            _parse_omp_assessments(omp_usage_text, windows)
            if enabled_pools is None or set(enabled_pools) - {"claude"}
            else {}
        )
    primary = {assessment.label: assessment for assessment in assess_primary_pools(reading, primary_pools)}
    assessments: list[PoolAssessment] = []

    for spec in windows:
        if enabled_pools is not None and spec.pool_id not in enabled_pools:
            continue
        if spec.pool_id == "claude" and not reading.ok:
            assessments.append(
                _unavailable_assessment(
                    spec.label,
                    f"{reading.refusal}: {reading.detail}",
                    pool_id=spec.pool_id,
                    pool_label=spec.pool_label,
                )
            )
            continue
        if spec.pool_id == "claude" and spec.label in primary:
            assessments.append(primary[spec.label])
            continue
        if spec.pool_id == "claude" and spec.label == "fable-weekly":
            assessments.append(_assess_fable_window(reading, spec))
            continue
        assessment = omp_assessments.get((spec.pool_id, spec.label))
        if assessment is None:
            detail = (
                "window duration cannot be established from its declared label"
                if spec.window_seconds is None
                else "window is absent from the secondary usage sample"
            )
            assessment = _unavailable_assessment(
                spec.label,
                detail,
                pool_id=spec.pool_id,
                pool_label=spec.pool_label,
            )
        assessments.append(assessment)
    return assessments


def _percent(share: Decimal) -> str:
    return f"{share * 100:.1f}%"


def render_runway_assessment(
    assessments: list[PoolAssessment],
) -> tuple[list[str], Optional[str]]:
    by_pool: dict[str, list[PoolAssessment]] = defaultdict(list)
    for assessment in assessments:
        by_pool[assessment.pool_id].append(assessment)

    bindings: list[PoolAssessment] = []
    lines: list[str] = []
    for pool_assessments in by_pool.values():
        available = [item for item in pool_assessments if item.status != UNAVAILABLE]
        unavailable = [item for item in pool_assessments if item.status == UNAVAILABLE]
        if available:
            binding = min(available, key=_binding_score)
            bindings.append(binding)
            for item in unavailable:
                lines.append(
                    f"Runway: {item.pool_label} {item.label} {UNAVAILABLE} — "
                    f"{item.detail}; non-blocking."
                )
        else:
            labels = ", ".join(item.label for item in unavailable)
            details = "; ".join(f"{item.label}: {item.detail}" for item in unavailable)
            first = unavailable[0]
            lines.append(
                f"Runway: {first.pool_label} {labels} {UNAVAILABLE} — "
                f"binding window unavailable; {details}; non-blocking."
            )

    tight = [assessment for assessment in bindings if assessment.status == "tight"]
    warning = None
    if tight:
        comparisons = "; ".join(
            (
                f"{assessment.pool_label} {assessment.label} "
                f"{_percent(assessment.remaining_quota_share)} quota remaining < "
                f"{_percent(assessment.remaining_window_share)} window remaining"
            )
            for assessment in tight
        )
        warning = f"TIGHT-RUNWAY HEADS-UP: {comparisons}. Notification only; work continues."
        lines.insert(0, warning)

    for assessment in bindings:
        if assessment.status == "healthy":
            lines.append(
                f"Runway: {assessment.pool_label} {assessment.label} healthy — "
                f"{_percent(assessment.remaining_quota_share)} quota remaining >= "
                f"{_percent(assessment.remaining_window_share)} window remaining; non-blocking."
            )
    return lines, warning


def render_posture_assessment(assessments: list[PoolAssessment]) -> str:
    """Map the primary Claude pool's binding window to the session posture.

    Every declared primary window must be present and numerically valid before
    a posture can be selected. A partial or malformed meter therefore fails
    closed to UNAVAILABLE rather than treating the remaining windows as proof
    of NORMAL runway.
    """
    expected = {spec.label for spec in DEFAULT_PRIMARY_POOLS}
    primary = {
        item.label: item
        for item in assessments
        if item.pool_id == "claude" and item.label in expected
    }
    if set(primary) != expected:
        return (
            f"Posture (meter board): {UNAVAILABLE} — primary Claude pool "
            "binding window unavailable: expected 5h and 7d meter data."
        )

    for label in sorted(expected):
        item = primary[label]
        quota_share = item.remaining_quota_share
        window_share = item.remaining_window_share
        if (
            item.status not in {"tight", "healthy"}
            or not isinstance(quota_share, Decimal)
            or not isinstance(window_share, Decimal)
            or not quota_share.is_finite()
            or not window_share.is_finite()
        ):
            detail = item.detail or "meter data is missing or malformed"
            return (
                f"Posture (meter board): {UNAVAILABLE} — primary Claude pool "
                f"{label} unavailable: {detail}."
            )

    binding = min(primary.values(), key=_binding_score)
    lean = binding.remaining_quota_share < binding.remaining_window_share
    comparison = "<" if lean else ">="
    posture = "LEAN" if lean else "NORMAL"
    return (
        f"Posture (meter board): {posture} — Claude {binding.label} binding "
        f"window has {_percent(binding.remaining_quota_share)} quota share remaining "
        f"{comparison} {_percent(binding.remaining_window_share)} window share remaining."
    )


@dataclass(frozen=True)
class ManualEntry:
    kind: str  # "banked_reset" or "model_pool"
    pool_id: str
    as_of: Optional[datetime]
    stale: bool
    detail: str
    model: Optional[str] = None
    window: Optional[str] = None
    remaining_percent: Any = None
    resets_at: Optional[datetime] = None
    problem: Optional[str] = None


@dataclass(frozen=True)
class ManualLedger:
    entries: tuple[ManualEntry, ...] = ()
    error: Optional[str] = None


def _entry_timestamp(value: Any) -> Optional[datetime]:
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        value = value.strip() + "T00:00:00Z"
    return _parse_timestamp(value)


def load_pool_manual(path: Optional[Path], snapshot: datetime) -> ManualLedger:
    """Read the optional hand-entered ledger. Never raises: a missing file is
    an empty ledger and an unreadable one is a stated, non-blocking error."""
    if path is None or not path.exists():
        return ManualLedger()
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return ManualLedger(error=f"{path.name} is unreadable ({type(exc).__name__})")
    if not isinstance(document, dict):
        return ManualLedger(error=f"{path.name} is not a JSON object")
    entries: list[ManualEntry] = []
    for kind, key in (("banked_reset", "banked_reset"), ("model_pool", "model_pools")):
        raw_entries = document.get(key, [])
        if not isinstance(raw_entries, list):
            return ManualLedger(error=f"{path.name} {key} is not a list")
        for raw in raw_entries:
            entries.append(_manual_entry(kind, raw, snapshot))
    return ManualLedger(entries=tuple(entries))


def _manual_entry(kind: str, raw: Any, snapshot: datetime) -> ManualEntry:
    pool_id = raw.get("pool") if isinstance(raw, dict) else None
    label = pool_id if isinstance(pool_id, str) else "unknown"

    def bad(reason: str) -> ManualEntry:
        return ManualEntry(kind, label, None, False, "", problem=reason)

    if not isinstance(raw, dict) or not isinstance(pool_id, str):
        return bad("entry has no pool")
    as_of = _entry_timestamp(raw.get("as_of"))
    if as_of is None:
        return bad("as_of is missing or invalid")
    if as_of > snapshot:
        return bad("as_of is in the future")
    stale = snapshot - as_of > MANUAL_STALE_AFTER
    if kind == "banked_reset":
        return ManualEntry(kind, pool_id, as_of, stale, "banked_reset: available")
    model = raw.get("model")
    window = raw.get("window")
    resets_at = _entry_timestamp(raw.get("resets_at"))
    percent = raw.get("remaining_percent")
    if not isinstance(model, str) or not isinstance(window, str):
        return bad("model pool needs model and window")
    if resets_at is None:
        return bad("model pool needs resets_at")
    if percent is None:
        remaining = raw.get("remaining_usd")
        limit = raw.get("limit_usd")
        if (isinstance(remaining, bool) or isinstance(limit, bool)
                or not isinstance(remaining, (int, float))
                or not isinstance(limit, (int, float))):
            return bad("model pool needs remaining_percent or remaining_usd and limit_usd")
        remaining, limit = Decimal(str(remaining)), Decimal(str(limit))
        if not remaining.is_finite() or not limit.is_finite() or limit <= 0 or not 0 <= remaining <= limit:
            return bad("model pool dollar balance must be between zero and a positive limit")
        percent = remaining / limit * 100
        detail = f"${remaining} remaining of ${limit} {window}"
    else:
        if isinstance(percent, bool) or not isinstance(percent, (int, float)):
            return bad("model pool needs remaining_percent and resets_at")
        detail = f"{percent}% remaining of {window}"
    return ManualEntry(
        kind,
        pool_id,
        as_of,
        stale,
        detail,
        model=model,
        window=window,
        remaining_percent=percent,
        resets_at=resets_at,
    )


def render_manual_ledger(ledger: ManualLedger) -> list[str]:
    lines = []
    if ledger.error:
        lines.append(f"Manual ledger: {UNAVAILABLE} — {ledger.error}; non-blocking.")
    try:
        retired = retired_patterns()
    except pool_config.PoolConfigError as exc:
        # No pool is hidden when the retired rule cannot be read.
        retired = ()
        lines.append(
            f"Manual ledger: {UNAVAILABLE} — retired-pool policy unreadable: "
            f"{' '.join(str(exc).split())}; non-blocking."
        )
    for entry in ledger.entries:
        if retired_pool(entry.pool_id, retired):
            continue
        who = f"{entry.pool_id} {entry.model}" if entry.model else entry.pool_id
        if entry.problem:
            lines.append(f"Manual ledger: {who} ignored — {entry.problem}; non-blocking.")
            continue
        stamp = entry.as_of.strftime("%Y-%m-%d")
        if entry.stale:
            lines.append(
                f"Manual ledger: {who} {entry.detail} (as of {stamp}) STALE — "
                "older than 7 days, ignored for verdicts."
            )
        else:
            lines.append(f"Manual ledger: {who} {entry.detail} (as of {stamp}).")
    return lines


def render_anthropic_section(reading: "anthropic_usage.UsageReading") -> str:
    """The Anthropic half of the board, from an already-fetched
    `anthropic_usage.UsageReading` (never fetched here)."""
    if reading.ok:
        return anthropic_usage.format_board(reading.raw, reading.checked_at)
    return (
        f"Claude plan meter: {UNAVAILABLE} (last cached reading: "
        f"{reading.last_reading_age}) — {reading.refusal}: {reading.detail}"
    )


def render_omp_section(
    omp_pools: Optional[list[dict[str, Any]]] = None,
    omp_usage_text: Optional[str] = None,
    omp_usage_as_of: Optional[str] = None,
) -> str:
    """The `omp usage` half of the board. `omp_pools`, when given, is a list
    of already-parsed pool dicts (`label`, `percent`, `resets_at` — the
    minimal shape a future structured reader would supply); each renders as
    one line. `omp_usage_text`, when given instead, is embedded verbatim,
    indented, under its own header, which always names an as-of marker —
    `omp_usage_as_of` when the caller supplies one (the time the paste was
    captured; freeform, e.g. an ISO stamp or "fetched 10s ago"), else the
    literal `as-of unknown` — so a stale paste can never render
    byte-for-byte like a fresh one. Neither `omp_pools` nor `omp_usage_text`
    supplied is a stated fact, not a defect — the caller had no `omp usage`
    sample for this print."""
    if omp_pools:
        lines = ["secondary usage pools:"]
        for pool in omp_pools:
            label = pool.get("label", "unknown")
            percent = pool.get("percent", UNAVAILABLE)
            resets_at = pool.get("resets_at", "unknown")
            lines.append(f"  {label}: {percent}% (resets {resets_at})")
        return "\n".join(lines)
    if omp_usage_text and omp_usage_text.strip():
        as_of_clause = (
            f"as of {omp_usage_as_of.strip()}" if omp_usage_as_of and omp_usage_as_of.strip() else "as-of unknown"
        )
        indented = "\n".join(f"  {line}" for line in omp_usage_text.strip().splitlines())
        return f"secondary usage pools (pasted verbatim, {as_of_clause}):\n" + indented
    return "secondary usage pools: not sampled for this print"


def render_meter_board(
    anthropic_reading: "anthropic_usage.UsageReading",
    omp_pools: Optional[list[dict[str, Any]]] = None,
    omp_usage_text: Optional[str] = None,
    omp_usage_as_of: Optional[str] = None,
    *,
    config: Any = None,
    assurance_work_kind: Optional[str] = None,
    assurance_builder: Optional[str] = None,
    assurance_unavailable_pools: tuple[str, ...] = (),
) -> str:
    """The ONE combined board: the Anthropic section, then the omp usage
    section. Both sides degrade to a stated UNAVAILABLE/not-sampled line
    rather than being silently omitted — a caller printing this board never
    has to remember to separately disclose a missing meter. With a config,
    work kind and builder, the board also prints that item's assurance status."""
    lines = [
        render_anthropic_section(anthropic_reading),
        render_omp_section(
            omp_pools=omp_pools, omp_usage_text=omp_usage_text, omp_usage_as_of=omp_usage_as_of
        ),
    ]
    if config is not None and assurance_work_kind and assurance_builder:
        try:
            result = pool_config.row_assurance(
                config, _baseline_config(), assurance_work_kind,
                assurance_builder, assurance_unavailable_pools,
                model_selection_guard=MODEL_SELECTION_PATH,
            )
        except pool_config.PoolConfigError:
            pass
        else:
            lines.append(
                f"reduced-assurance: {result.reason}" if result.reduced else "full-assurance"
            )
    return "\n".join(lines)


def _guidance_modules():
    """The ledger guidance module, imported on first use (``skills/_lib`` on the path)."""
    lib = str(ROOT / "skills" / "_lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    from ledger import guidance

    return guidance


def _qualified_models(config: Any, pool_id: str) -> list[str]:
    """Enabled models in ``pool_id`` that some work kind actually names."""
    named = {model_id for kind in config.work_kinds for model_id in kind.models}
    return [
        model.id
        for model in config.models
        if model.pool == pool_id and model.id in named and config.is_enabled(model.id)
    ]


def render_pool_guidance(
    guidance_db: Optional[str],
    config: Any,
    snapshot: Optional[datetime],
) -> list[str]:
    """One line per guidance item in force on the snapshot's UTC date.

    Never raises and never blocks: a missing, relative or unreadable ledger is
    a stated, non-blocking line.  Guidance is only shown.
    """
    if not guidance_db:
        return [f"Pool guidance: {UNAVAILABLE} — no ledger path (set LEDGER_DB); non-blocking."]
    if snapshot is None:
        return [f"Pool guidance: {UNAVAILABLE} — snapshot time is unknown; non-blocking."]
    try:
        guidance = _guidance_modules()
        db = guidance.resolve_db(guidance_db, {})
        today: date = snapshot.astimezone(timezone.utc).date()
        items = guidance.read_in_force(db, today)
    except Exception as exc:  # noqa: BLE001 — reported, never raised
        reason = " ".join(str(exc).split()) or type(exc).__name__
        return [f"Pool guidance: {UNAVAILABLE} — {reason}; non-blocking."]
    prefix_lines: list[str] = []
    try:
        retired = retired_patterns()
    except pool_config.PoolConfigError as exc:
        # No pool is hidden when the retired rule cannot be read.
        retired = ()
        prefix_lines.append(
            f"Pool guidance: {UNAVAILABLE} — retired-pool policy unreadable: "
            f"{' '.join(str(exc).split())}; non-blocking."
        )
    items = [item for item in items if not retired_pool(item.pool, retired)]
    if not items:
        return [*prefix_lines, "Pool guidance: none in force."]
    if config is None:
        try:
            config = pool_config.load_pool_config(None, model_selection_guard=MODEL_SELECTION_PATH)
        except pool_config.PoolConfigError as exc:
            reason = " ".join(str(exc).split()) or type(exc).__name__
            return [*prefix_lines, f"Pool guidance: {UNAVAILABLE} — {reason}; non-blocking."]
    lines = list(prefix_lines)
    for item in items:
        window = f"{item.starts.isoformat()} to {item.expires.isoformat()}"
        head = f"Pool guidance: {item.direction} {item.pool} ({window}) — {item.reason}"
        qualified = _qualified_models(config, item.pool)
        if item.direction == "burn" and not qualified:
            lines.append(
                f"{head}; IGNORED: no qualified model in {item.pool}, so nothing changes."
            )
        elif item.direction == "burn":
            lines.append(f"{head}; qualified models: {', '.join(qualified)}.")
        else:
            lines.append(f"{head}.")
    lines.append(
        "Pool guidance is honoured inside the standard: it never changes a "
        "review-family requirement."
    )
    return lines


def build_snapshot_receipt(
    anthropic_reading: "anthropic_usage.UsageReading",
    *,
    omp_pools: Optional[list[dict[str, Any]]] = None,
    omp_usage_text: Optional[str] = None,
    omp_usage_as_of: Optional[str] = None,
    primary_pools: tuple[PrimaryPoolSpec, ...] = DEFAULT_PRIMARY_POOLS,
    notifier: Optional[Callable[[str], None]] = None,
    pool_config: Any = None,
    manual_path: Optional[Path] = None,
    as_of: Optional[datetime] = None,
    assurance_work_kind: Optional[str] = None,
    assurance_builder: Optional[str] = None,
    assurance_unavailable_pools: tuple[str, ...] = (),
    guidance_db: Optional[str] = None,
) -> SnapshotReceipt:
    """Build one receipt and optionally deliver its non-blocking heads-up.

    The notifier is an injected one-argument callable. Usage text is decoded
    once through the verified adapter; a refusal leaves its windows unavailable.

    ``as_of`` is the snapshot time and defaults to the reading's ``checked_at``.
    ``manual_path`` names the optional hand-entered ledger.
    ``guidance_db`` is the absolute path of the local ledger that holds pool guidance.
    """
    board = render_meter_board(
        anthropic_reading,
        omp_pools=omp_pools,
        omp_usage_text=omp_usage_text,
        omp_usage_as_of=omp_usage_as_of,
        config=pool_config,
        assurance_work_kind=assurance_work_kind,
        assurance_builder=assurance_builder,
        assurance_unavailable_pools=assurance_unavailable_pools,
    )
    enabled_pools = (
        None
        if pool_config is None
        else {pool.id for pool in pool_config.pools if pool.id not in pool_config.disabled_pools}
    )
    windows = declared_windows(pool_config)
    omp_assessments = (
        _parse_omp_assessments(omp_usage_text, windows)
        if enabled_pools is None or enabled_pools - {"claude"}
        else {}
    )
    posture_line = render_posture_assessment(
        assess_declared_pools(
            anthropic_reading, None, primary_pools, {"claude"}, omp_assessments={},
            windows=windows,
        )
    )
    runway_lines, warning = render_runway_assessment(
        assess_declared_pools(
            anthropic_reading, None, primary_pools, enabled_pools,
            omp_assessments=omp_assessments, windows=windows,
        )
    )
    snapshot = as_of or _parse_timestamp(anthropic_reading.checked_at)
    if snapshot is not None and snapshot.tzinfo is None:
        snapshot = snapshot.replace(tzinfo=timezone.utc)
    ledger = load_pool_manual(manual_path, snapshot) if snapshot is not None else ManualLedger()
    runway_warning = warning
    runway_lines = [*runway_lines, *render_manual_ledger(ledger)]
    guidance_lines = render_pool_guidance(guidance_db, pool_config, snapshot)
    notification_error = None
    if runway_warning is not None and notifier is not None:
        try:
            notifier(runway_warning)
        except Exception:
            notification_error = "notifier raised"
            runway_lines.append(
                f"Tight-runway notification: {UNAVAILABLE} — notifier raised; non-blocking."
            )
    return SnapshotReceipt(
        text="\n".join([board, *guidance_lines, posture_line, *runway_lines]),
        warning=warning,
        notification_error=notification_error,
        runway_warning=runway_warning,
    )


def capture_omp_usage(timeout: int = 30) -> OmpUsageSample:
    """Capture once through the adapter; failure leaves this optional side unsampled."""
    try:
        sample = lane_engine_identity.engine_call("U", "sample", {"timeout": timeout})
    except ValueError:
        return OmpUsageSample(text=None, checked_at=None)
    if sample["status"] != "ok":
        return OmpUsageSample(text=None, checked_at=None)
    return OmpUsageSample(text=sample["text"], checked_at=sample["checked_at"])


def _main(
    argv: Optional[list[str]] = None,
    *,
    anthropic_reader: Callable[..., "anthropic_usage.UsageReading"] = anthropic_usage.run,
    omp_usage_reader: Callable[[], OmpUsageSample] = capture_omp_usage,
    notifier: Optional[Callable[[str], None]] = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> int:
    """Sample each source once, print one receipt, and never gate on quota."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.timeout is None:
        args.timeout = anthropic_usage.DEFAULT_TIMEOUT
    if bool(args.work_kind) != bool(args.builder):
        parser.error("--work-kind and --builder must be supplied together")

    config = None
    manual_path = Path(args.pool_manual).expanduser() if args.pool_manual else None
    root = None
    if args.pool_config is None or manual_path is None:
        root_config = overrides.load_skill_overrides("session-handoff", {})
        try:
            root = harness_root.resolve(root_config).root
        except harness_root.HarnessRootAbsent as exc:
            if args.pool_config is None:
                print(
                    "meter_board: pool config was not loaded because no root "
                    f"is configured: {exc}",
                    file=sys.stderr,
                )
                return 2
    config_path = args.pool_config
    auto_config = config_path is None and root is not None
    if auto_config:
        candidate = root / "pool-config.json"
        config_path = candidate if candidate.exists() else None
    config_warning = None
    try:
        config = pool_config.load_pool_config(config_path, model_selection_guard=MODEL_SELECTION_PATH)
    except pool_config.PoolConfigError as exc:
        if auto_config:
            config_warning = f"Pool config {UNAVAILABLE} — {exc}; using the baseline."
            try:
                config = pool_config.load_pool_config(None, model_selection_guard=MODEL_SELECTION_PATH)
            except pool_config.PoolConfigError as baseline_exc:
                config = None
                config_warning = f"Pool config {UNAVAILABLE} — {baseline_exc}; non-blocking."
        else:
            config_warning = f"Pool config {UNAVAILABLE} — {exc}; non-blocking."
    if manual_path is None and root is not None:
        manual_path = root / MANUAL_FILENAME
    cache_path = Path(args.cache_file).expanduser() if args.cache_file else None
    reading = anthropic_reader(
        token_command=args.token_command,
        timeout=args.timeout,
        cache_path=cache_path,
        usage_file=args.usage_file,
    )

    omp_usage_text = None
    omp_usage_as_of = args.secondary_usage_as_of
    if args.secondary_usage_stdin or args.secondary_usage_file:
        try:
            omp_usage_text = (
                sys.stdin.read() if args.secondary_usage_stdin
                else Path(args.secondary_usage_file).expanduser().read_text(encoding="utf-8")
            )
        except (OSError, UnicodeError):
            omp_usage_text = None
    elif config is None or any(
        pool.id != "claude" and pool.id not in config.disabled_pools for pool in config.pools
    ):
        omp_sample = omp_usage_reader()
        omp_usage_text = omp_sample.text
        omp_usage_as_of = omp_sample.checked_at


    receipt = build_snapshot_receipt(
        reading,
        omp_usage_text=omp_usage_text,
        omp_usage_as_of=omp_usage_as_of,
        notifier=notifier,
        pool_config=config,
        manual_path=manual_path,
        as_of=now(),
        assurance_work_kind=args.work_kind,
        assurance_builder=args.builder,
        assurance_unavailable_pools=tuple(args.unavailable_pool),
        guidance_db=args.ledger_db or os.environ.get("LEDGER_DB"),
    )
    print(receipt.text)
    if config_warning:
        print(config_warning)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
