#!/usr/bin/env python3
"""Plan a failed-pool row continuation without launching a seat.

USAGE:
    python3 row_resume.py <request.json>
    python3 row_resume.py -

The input is a snapshot supplied by the pool inventory/fit-table owner. This
module neither measures pools nor starts a process. It selects an eligible GPT
or Claude primary, keeps the row's existing worktree/hand-back/round identity,
and prints one JSON decision.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_USAGE = 2

PRIMARY_FAMILIES = ("gpt", "claude")
DRIVER_FOR_FAMILY = {"gpt": "omp-sol", "claude": "claude-code"}
FAMILY_FOR_DRIVER = {driver: family for family, driver in DRIVER_FOR_FAMILY.items()}


class ResumeError(ValueError):
    """The supplied continuation snapshot cannot be trusted."""


def _mapping(value: object, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ResumeError(f"{field} must be an object")
    return value


def _string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ResumeError(f"{field} must be a non-empty string")
    return value


def _boolean(value: object, field: str) -> bool:
    if type(value) is not bool:
        raise ResumeError(f"{field} must be a boolean")
    return value


def _existing_row(row_value: object) -> dict[str, Any]:
    row = dict(_mapping(row_value, "row"))
    _string(row.get("id"), "row.id")
    round_id = row.get("round")
    if type(round_id) is not int or round_id < 1:
        raise ResumeError("row.round must be a positive integer")

    worktree = _string(row.get("worktree"), "row.worktree")
    handback = _string(row.get("handback"), "row.handback")
    if not os.path.isabs(worktree) or not os.path.isdir(worktree):
        raise ResumeError("row.worktree must be an existing absolute directory")
    if not os.path.isabs(handback) or not os.path.exists(handback):
        raise ResumeError("row.handback must be an existing absolute path")
    return row


def _pool_snapshot(pool_values: object) -> list[dict[str, Any]]:
    if not isinstance(pool_values, list) or not pool_values:
        raise ResumeError("pools must be a non-empty array")

    pools: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    primary_families: list[str] = []
    for index, raw in enumerate(pool_values):
        pool = dict(_mapping(raw, f"pools[{index}]"))
        pool_id = _string(pool.get("id"), f"pools[{index}].id")
        if pool_id in seen_ids:
            raise ResumeError(f"duplicate pool id: {pool_id}")
        seen_ids.add(pool_id)
        family = _string(pool.get("family"), f"pools[{index}].family")
        tier = _string(pool.get("tier"), f"pools[{index}].tier")
        if tier not in ("primary", "secondary"):
            raise ResumeError(f"pools[{index}].tier must be primary or secondary")
        _boolean(pool.get("eligible"), f"pools[{index}].eligible")
        _boolean(pool.get("low"), f"pools[{index}].low")
        if tier == "primary":
            if family not in PRIMARY_FAMILIES:
                raise ResumeError(f"unsupported primary family: {family}")
            primary_families.append(family)
        pools.append(pool)

    if sorted(primary_families) != sorted(PRIMARY_FAMILIES):
        raise ResumeError("pools must contain exactly one GPT and one Claude primary")
    return pools


def _resume_result(
    *,
    row: dict[str, Any],
    lanes: list[Any],
    selected: Mapping[str, Any],
    current_driver: str,
    burn_override: bool,
) -> dict[str, Any]:
    next_driver = DRIVER_FOR_FAMILY[selected["family"]]
    return {
        "action": "resume",
        "ask_andrew": False,
        "wait_for_reset": False,
        "reason": "eligible_primary",
        "row": row,
        "reuse": {
            "worktree": row["worktree"],
            "handback": row["handback"],
        },
        "selected_pool": selected["id"],
        "selected_family": selected["family"],
        "driver": next_driver,
        "switched_driver": next_driver != current_driver,
        "burn_override_applied": bool(selected["low"] and burn_override),
        "lanes": lanes,
    }


def plan_resume(request_value: object) -> dict[str, Any]:
    """Return a deterministic continuation decision for one failed row.

    `lanes` is carried through untouched. Driver choice follows the selected
    primary family, not the lane providers, so a Claude Code driver can retain
    external-engine lanes on non-Claude providers.
    """
    request = _mapping(request_value, "request")
    row = _existing_row(request.get("row"))
    pools = _pool_snapshot(request.get("pools"))
    current_driver = _string(request.get("driver"), "driver")
    if current_driver not in FAMILY_FOR_DRIVER:
        raise ResumeError("driver must be omp-sol or claude-code")
    failed_pool = _string(request.get("failed_pool"), "failed_pool")
    if failed_pool not in {pool["id"] for pool in pools}:
        raise ResumeError("failed_pool is absent from pools")
    burn_override = _boolean(request.get("burn_override"), "burn_override")
    lanes_value = request.get("lanes", [])
    if not isinstance(lanes_value, list):
        raise ResumeError("lanes must be an array")
    lanes = list(lanes_value)

    primaries = [pool for pool in pools if pool["tier"] == "primary"]
    both_primaries_low = all(
        bool(pool["low"]) or pool["id"] == failed_pool for pool in primaries
    )
    if both_primaries_low and not burn_override:
        return {
            "action": "flag-andrew",
            "ask_andrew": True,
            "wait_for_reset": False,
            "reason": "both_primary_pools_low_no_burn_override",
            "row": row,
            "reuse": {
                "worktree": row["worktree"],
                "handback": row["handback"],
            },
            "driver": current_driver,
            "lanes": lanes,
        }

    candidates = [
        pool
        for pool in primaries
        if pool["id"] != failed_pool
        and pool["eligible"]
        and (not pool["low"] or burn_override)
    ]
    if not candidates:
        return {
            "action": "refuse-invalid-snapshot",
            "ask_andrew": False,
            "wait_for_reset": False,
            "reason": "no_eligible_live_primary",
            "row": row,
            "reuse": {
                "worktree": row["worktree"],
                "handback": row["handback"],
            },
            "driver": current_driver,
            "lanes": lanes,
        }

    current_family = FAMILY_FOR_DRIVER[current_driver]
    candidates.sort(
        key=lambda pool: (
            bool(pool["low"]),
            pool["family"] != current_family,
            PRIMARY_FAMILIES.index(pool["family"]),
            pool["id"],
        )
    )
    return _resume_result(
        row=row,
        lanes=lanes,
        selected=candidates[0],
        current_driver=current_driver,
        burn_override=burn_override,
    )


def _load_request(path: str) -> object:
    try:
        if path == "-":
            return json.load(sys.stdin)
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ResumeError(f"request unreadable: {error}") from None


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        sys.stderr.write("usage: row_resume.py <request.json|->\n")
        return EXIT_USAGE
    try:
        decision = plan_resume(_load_request(args[0]))
    except ResumeError as error:
        sys.stderr.write(f"row_resume_refused: {error}\n")
        return EXIT_USAGE
    sys.stdout.write(json.dumps(decision, sort_keys=True, separators=(",", ":")) + "\n")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
