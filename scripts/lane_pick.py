#!/usr/bin/env python3
"""lane_pick.py — the one line a lane launch prints about its model pick.

    lane_pick.py --scratch DIR --id ROW --round N --kind build|review|blind
                 --model MODEL --source work-kind|caller-pinned
                 [--work-kind KIND] [--launch TOKEN] [--pool-config FILE]
                 [--usage-file FILE] [--dry-run]

Prints exactly one line, ``LANE_PICK=...``, naming the model and how it was
chosen, the job, the quota reading of the model's pool and the pool guidance in
force. Unless ``--dry-run``, it also appends the same facts as one JSON record
to ``lane-picks.jsonl`` in the scratch directory (format and the defect rule:
``skills/_lib/lane_picks.py``).

Printing and logging never block and never change the pick. A reading or a
ledger that cannot be had is stated as UNAVAILABLE in the line and the record;
the exit status is 0 whenever a line was printed. The quota reading is the one
``scripts/lanes/meter_board.py`` assesses: the Claude plan meter is
sampled only when the Claude pool is involved, and the external quota meter only when a
pool other than Claude is. The guidance ledger path is the ledger's
``LEDGER_DB`` setting, resolved by ``guidance.resolve_db``.

Python 3 stdlib plus the toolkit modules above.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "lanes"))
for _dir in (ROOT / "skills" / "_lib",):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

import lane_picks  # noqa: E402


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lane_pick.py", description=__doc__.split("\n")[0])
    parser.add_argument("--scratch", required=True)
    parser.add_argument("--id", required=True, dest="scratch_id")
    parser.add_argument("--round", required=True, dest="round_")
    parser.add_argument("--kind", required=True, choices=("build", "review", "blind"))
    parser.add_argument("--model", required=True)
    parser.add_argument("--source", required=True, choices=lane_picks.SOURCES)
    parser.add_argument("--work-kind", default=None)
    parser.add_argument("--launch", default=None,
                        help="the launch token lane-launch.sh wrote to lane-launches.tsv")
    parser.add_argument("--pool-config", default=None)
    parser.add_argument("--usage-file", default=None,
                        help="read the Claude usage JSON from this file instead of the live reader")
    parser.add_argument("--dry-run", action="store_true")
    return parser


if __name__ == "__main__" and sys.argv[1:] == ["--help"]:
    _parser().parse_args()


import anthropic_usage  # noqa: E402
import meter_board  # noqa: E402

OMP_USAGE_TIMEOUT = 20
SOURCE_LABELS = {"work-kind": "resolved from work kind", "caller-pinned": "caller-pinned"}


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def default_anthropic_reader(usage_file: Optional[str] = None) -> "anthropic_usage.UsageReading":
    return anthropic_usage.run(timeout=anthropic_usage.DEFAULT_TIMEOUT, usage_file=usage_file)


def default_omp_usage_reader() -> "meter_board.OmpUsageSample":
    return meter_board.capture_omp_usage(timeout=OMP_USAGE_TIMEOUT)


def load_config(pool_config: Optional[str]) -> tuple[Any, Optional[str]]:
    """(config, None), or (None, why) when the pool configuration cannot load."""
    try:
        guard = meter_board.MODEL_SELECTION_PATH
        if pool_config:
            return meter_board.pool_config.load_pool_config(pool_config, model_selection_guard=guard), None
        return meter_board.pool_config.load_pool_config(model_selection_guard=guard), None
    except Exception as exc:  # noqa: BLE001 — reported in the line, never raised
        return None, _one_line(exc) or type(exc).__name__


def read_guidance(
    env: Mapping[str, str], today: Any
) -> tuple[str, Optional[str], list[Any]]:
    """(status, detail, items) for the guidance in force on ``today``."""
    try:
        guidance = meter_board._guidance_modules()
        db = guidance.resolve_db(None, env)
        if db is None:
            return lane_picks.UNAVAILABLE, "no ledger path (set LEDGER_DB)", []
        # An unreadable retired-pool rule leaves guidance UNAVAILABLE with no
        # items, never unfiltered guidance.
        retired = meter_board.retired_patterns()
        items = [
            i for i in guidance.read_in_force(db, today)
            if not meter_board.retired_pool(i.pool, retired)
        ]
        return lane_picks.READING_OK, None, items
    except Exception as exc:  # noqa: BLE001 — reported in the line, never raised
        return lane_picks.UNAVAILABLE, _one_line(exc) or type(exc).__name__, []


def sample_readings(
    pools: set[str],
    anthropic_reader: Callable[[], Any],
    omp_usage_reader: Callable[[], Any],
    windows: tuple[Any, ...] = (),
) -> dict[str, dict[str, Any]]:
    """One reading per pool in ``pools``, from the meter board's own assessment.
    ``windows`` is ``meter_board.declared_windows(config)`` of the loaded configuration."""
    claude = None
    claude_detail = "Claude meter not sampled for this pick"
    if "claude" in pools:
        try:
            claude = anthropic_reader()
        except Exception as exc:  # noqa: BLE001 — a failed sample is UNAVAILABLE
            claude_detail = _one_line(exc) or type(exc).__name__
    if claude is None:
        claude = anthropic_usage.UsageReading(
            status=anthropic_usage.UNAVAILABLE,
            checked_at=anthropic_usage.utc_now_stamp(),
            refusal="not_sampled",
            detail=claude_detail,
        )
    omp_text = None
    if pools - {"claude"}:
        try:
            omp_text = omp_usage_reader().text
        except Exception:  # noqa: BLE001 — a failed sample is UNAVAILABLE
            omp_text = None
    assessments = meter_board.assess_declared_pools(claude, omp_text, windows=windows)
    readings: dict[str, dict[str, Any]] = {}
    for pool in sorted(pools):
        windows = []
        for item in assessments:
            if item.pool_id != pool:
                continue
            read = item.status in lane_picks.READ_WINDOW_STATUSES
            windows.append({
                "label": item.label,
                "status": item.status,
                "remaining_percent": (
                    round(float(item.remaining_quota_share * 100), 1) if read else None
                ),
                "detail": None if read else item.detail,
            })
        read_windows = [w for w in windows if w["remaining_percent"] is not None]
        if read_windows:
            readings[pool] = {"status": lane_picks.READING_OK, "detail": None, "windows": windows}
            continue
        detail = next((w["detail"] for w in windows if w["detail"]), "no declared window")
        readings[pool] = {
            "status": lane_picks.UNAVAILABLE,
            "detail": _one_line(detail),
            "windows": windows,
        }
    return readings


def qualified_models(
    config: Any, work_kind: Optional[str], pool: str
) -> Optional[list[str]]:
    """Models in ``pool`` the fit table lists for ``work_kind``; None when unknown."""
    if config is None or not work_kind:
        return None
    try:
        eligible = meter_board.pool_config.resolve_eligible_models(config, work_kind)
    except Exception:  # noqa: BLE001 — an undeclared work kind has no fit entry
        return None
    return [m for m in eligible if config.models_by_id[m].pool == pool]


def guidance_text(record: dict[str, Any]) -> str:
    guidance = record["guidance"]
    if guidance["status"] != lane_picks.READING_OK:
        return f"{lane_picks.UNAVAILABLE} ({guidance['detail']})"
    if not guidance["items"]:
        return "none in force"
    parts = []
    for item in guidance["items"]:
        part = (
            f"{item['direction']} {item['pool']} "
            f"{item['starts']} to {item['expires']} ({_one_line(item['reason'])})"
        )
        if item["direction"] == "burn":
            reading = record["readings"].get(item["pool"])
            if reading is not None:
                part += f" [{item['pool']}: {lane_picks.reading_text(reading)}"
                qualified = item["qualified_models"]
                part += f"; qualified: {', '.join(qualified) if qualified else 'none'}]"
        parts.append(part)
    return " | ".join(parts)


def pick_line(record: dict[str, Any]) -> str:
    pool = record["pool"]
    if pool is not None:
        reading = lane_picks.reading_text(record["readings"][pool])
    else:
        why = record.get("note") or "model is not in the pool configuration"
        reading = f"{lane_picks.UNAVAILABLE}: {why}"
    return (
        f"LANE_PICK=model {record['model']} ({SOURCE_LABELS[record['source']]}); "
        f"job {record['kind']}, work kind {record['work_kind'] or 'none'}, "
        f"row {record['id']} round {record['round']}; "
        f"pool {pool or 'unknown'} reading {reading}; "
        f"guidance {guidance_text(record)}"
    )


def build_record(
    *,
    scratch_id: str,
    kind: str,
    round_: str,
    model: str,
    source: str,
    work_kind: Optional[str],
    launch: Optional[str] = None,
    pool_config: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    now: Optional[datetime] = None,
    anthropic_reader: Callable[[], Any] = default_anthropic_reader,
    omp_usage_reader: Callable[[], Any] = default_omp_usage_reader,
    usage_file: Optional[str] = None,
) -> dict[str, Any]:
    if usage_file is not None:
        anthropic_reader = lambda: default_anthropic_reader(usage_file)  # noqa: E731
    env = os.environ if env is None else env
    moment = now or datetime.now(timezone.utc)
    config, config_error = load_config(pool_config)
    pool = None
    if config is not None and model in config.models_by_id:
        pool = config.models_by_id[model].pool
    status, detail, items = read_guidance(env, moment.astimezone(timezone.utc).date())
    wanted = {i.pool for i in items if i.direction == "burn"}
    if pool is not None:
        wanted.add(pool)
    readings = (
        sample_readings(
            wanted, anthropic_reader, omp_usage_reader, meter_board.declared_windows(config)
        )
        if wanted else {}
    )
    pool_note = None
    if config_error is not None:
        pool_note = f"pool configuration did not load: {config_error}"
    record = {
        "schema": lane_picks.SCHEMA,
        "at": anthropic_usage.utc_now_stamp(moment),
        "id": scratch_id,
        "kind": kind,
        "round": round_,
        "work_kind": work_kind or None,
        "launch": launch or None,
        "model": model,
        "source": source,
        "pool": pool,
        "readings": readings,
        "guidance": {
            "status": status,
            "detail": detail,
            "items": [
                {
                    "item_id": i.item_id,
                    "pool": i.pool,
                    "direction": i.direction,
                    "reason": i.reason,
                    "starts": i.starts.isoformat(),
                    "expires": i.expires.isoformat(),
                    "qualified_models": (
                        qualified_models(config, work_kind, i.pool)
                        if i.direction == "burn" else None
                    ),
                }
                for i in items
            ],
        },
    }
    if pool_note is not None:
        record["note"] = pool_note
    record["line"] = pick_line(record)
    return record


def append_record(scratch: Path, record: dict[str, Any]) -> Path:
    scratch.mkdir(parents=True, exist_ok=True)
    path = scratch / lane_picks.PICKS_FILENAME
    data = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    return path


def main(argv: Optional[list[str]] = None) -> int:
    args = _parser().parse_args(argv)
    record = build_record(
        scratch_id=args.scratch_id,
        kind=args.kind,
        round_=args.round_,
        model=args.model,
        source=args.source,
        work_kind=args.work_kind,
        launch=args.launch,
        pool_config=args.pool_config,
        usage_file=args.usage_file,
    )
    line = record["line"]
    if not args.dry_run:
        try:
            append_record(Path(args.scratch), record)
        except OSError as exc:
            line += f"; pick record not written: {_one_line(exc)}"
    print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
