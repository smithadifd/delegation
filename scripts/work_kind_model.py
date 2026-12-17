#!/usr/bin/env python3
"""work_kind_model.py — pick the model a launcher drives for one work kind.

The seat and lane launchers call this when they are given a work kind. The
eligible order itself comes only from `skills/_lib/pool_config.py`
(`load_pool_config` then `resolve_eligible_models`); this file never reorders
it. The one thing added here is launcher knowledge the pool configuration
deliberately does not carry: which model ids a given harness can actually
drive. The first eligible entry the harness can drive is chosen. When that
entry belongs to an `api` pool (`billing: api`), the choice is the cheapest
model the work kind lists in that pool, among those the harness can drive and
whose dated price is at or under the pool's ceiling (a tie goes to the declared
order). A `quota` pool is picked exactly as before.

    work_kind_model.py --work-kind KIND --harness SURFACE [--config FILE] [--as-of YYYY-MM-DD] [--served-catalog FILE]
    work_kind_model.py --work-kind KIND --harness SURFACE [--config FILE] --check-model MODEL

Use `--engine-harness` instead of `--harness SURFACE` to read the engine's
declared driving surface after configuration and eligibility checks. No fallback
is permitted; a malformed or reserved `claude` answer refuses with exit 2.

On success prints one line, `<model id>\\t<reason>`, and exits 0. The reason
is a single space-separated line:

    pool-config work_kind=<kind> rank=<n>/<eligible> harness=<harness> config=<shipped-defaults|override> skipped=<ids|-> policy=<policy>

A pick in an `api` pool ends `policy=none billing=api price=<usd_per_mtok> ceiling=<n|->`
instead; a `quota` pick keeps the line above unchanged. `skipped` lists every
eligible model ranked ahead of the chosen one.

Exit codes (each is a refusal; nothing is chosen, and nothing falls back):

    3  the pool configuration could not be loaded or failed validation, or
       the eligible list resolved for the work kind is empty or not a list of
       non-empty model ids
    4  the work kind is not declared in the configuration (the reader's
       `WorkKindUndeclaredError`; any other reader error is exit 3)
    5  no eligible model for the work kind is one this harness can drive, or
       every one it can drive sits in an `api` pool whose ceiling is below its
       price (the message names the pool and the ceiling)
    6  internal: the resolved values cannot be written as one receipt line
    7  the model registry (`skills/_lib/model_registry.py`) qualifies none of
       the eligible models for the work kind: a model is kept only when its
       record says `qualified` for the kind (or `report-only`, for a kind that
       is not gating); the message names each dropped model and its status, or
       `no record`. A registry that fails validation is exit 3.
    8  check mode only: the model registry holds no record of MODEL

CHECK MODE
----------
`--check-model MODEL` checks a model the caller pinned instead of picking one.
The pool configuration, the work kind and the registry are read and refused
exactly as above (exits 3 and 4), then the pick's own qualification filter is
applied to MODEL alone: a record that says `qualified` for the kind (or
`report-only`, for a kind that is not gating) exits 0 and prints nothing; any
other status, or no entry for the kind, is exit 7; no record at all is exit 8.
The harness, the eligible order and the pools play no part: a pin is not
required to be eligible, only qualified. `--served-catalog` is refused with it
(exit 2).

With `--served-catalog FILE` (what each surface reports serving, read by
`model_registry.read_served_catalog`), the pick then takes the newest iteration
of the chosen model's line that the surface serves, the registry does not bar
for the kind (a newer iteration inherits the chosen model's qualification: only
`failed`, or `report-only` on a gating kind, bars it) and the pool configuration
declares in the same pool. The reason gains
` line=<line> served=<id the surface reported|unread>` and, when the pick moved
up from the declared model, ` declared=<id>`; rank and skipped stay the declared
model's. A catalog that cannot be read is exit 3. Without the flag the output is
unchanged. In an `api` pool the newest iteration under the ceiling wins over the
cheapest.

The field-naming message from the configuration reader is printed to stderr.

WHICH IDS EACH HARNESS CAN DRIVE
--------------------------------
* `claude`: a `claude-*` id in the grammar the seat launcher accepts for
  `--model` (`claude-<lowercase alphanumerics, dots, hyphens>`, optionally
  with the exact `[1m]` suffix). The launcher still applies its own per-kind
  rule afterwards, so an id this accepts can still be refused by name there.
  Under this harness a non-Claude id is not drivable, and the engine is not
  asked about it.
* Any other harness must be the engine's driving surface (`M.surfaces`), or
  the run refuses `lane_engine_surface_unknown` or
  `lane_engine_surface_not_drivable` (exit 2). A bare `claude-*` id is never
  drivable there. Any other id is drivable when the engine's `M.selector`
  says so. A model-policy refusal of a candidate counts as drivable, so the
  launcher's own dispatch refusal names it instead of the pick skipping it
  quietly. Any other engine refusal exits 2 with its token on stderr.

Python 3 stdlib only. No network. The engine facade runs in process.
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import sys
from datetime import date
from pathlib import Path
from typing import List, Optional

POOL_CONFIG_PATH = (
    Path(__file__).resolve().parent.parent / "skills" / "_lib" / "pool_config.py"
)

REGISTRY_PATH = (
    Path(__file__).resolve().parent.parent / "skills" / "_lib" / "model_registry.py"
)

EXIT_CONFIG_INVALID = 3
EXIT_WORK_KIND_UNDECLARED = 4
EXIT_NO_DRIVABLE_MODEL = 5
EXIT_UNREPRESENTABLE = 6
EXIT_NOT_QUALIFIED = 7
EXIT_ENGINE_REFUSED = 2
EXIT_PINNED_UNRECORDED = 8

CLAUDE_ID = re.compile(r"^claude-[a-z0-9][a-z0-9.-]*(\[1m\])?$")
HARNESS_TOKEN = re.compile(r"\A[a-z][a-z0-9-]*\Z")
MODEL_SELECTION_GUARD = Path(__file__).resolve().parent / "model-selection.sh"
FACADE_PATH = Path(__file__).resolve().parent / "lane_engine_identity.py"
FACADE_MODULE_NAME = "work_kind_model_identity"
# A policy refusal of a candidate does not make it undrivable: the launcher's
# own dispatch check refuses it by name, so the pick and its receipt stay the
# same as before the engine answered.
POLICY_REFUSAL_TOKENS = frozenset({"pool_config_retired_pool", "gemini_pro_refused"})
SAFE_TOKEN = re.compile(r"\A[A-Za-z0-9._:/\[\]-]+\Z")


def _load_pool_config_module():
    spec = importlib.util.spec_from_file_location("pool_config", POOL_CONFIG_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {POOL_CONFIG_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_registry_module():
    spec = importlib.util.spec_from_file_location("model_registry", REGISTRY_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {REGISTRY_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class EngineRefused(Exception):
    """An engine or contract refusal: the run ends with exit 2 and its token."""

    def __init__(self, token: str, detail: str):
        self.token, self.detail = token, detail
        super().__init__(f"{token}: {detail}")


_FACADE = None
_DRIVABLE: dict = {}


def _facade():
    global _FACADE
    if _FACADE is None:
        spec = importlib.util.spec_from_file_location(FACADE_MODULE_NAME, FACADE_PATH)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {FACADE_PATH}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _FACADE = module
    return _FACADE


def _engine(entry: str, operation: str, request: dict) -> dict:
    facade = _facade()
    try:
        return facade.engine_call(entry, operation, request)
    except facade.Refusal as exc:
        raise EngineRefused(exc.token, str(exc.detail)) from exc


def check_harness(harness: str) -> None:
    """`claude` is local. Any other harness must be the engine's driving surface."""
    if harness == "claude":
        return
    facts = _engine("M", "surfaces", {})
    if harness == facts["driving_surface"]:
        return
    token = (
        "lane_engine_surface_not_drivable"
        if harness in facts["surfaces"]
        else "lane_engine_surface_unknown"
    )
    raise EngineRefused(token, f"harness {harness} is not the engine's driving surface")


def harness_can_drive(harness: str, model_id: str) -> bool:
    is_claude = CLAUDE_ID.match(model_id) is not None
    if harness == "claude":
        return is_claude
    if is_claude:
        return False
    if SAFE_TOKEN.fullmatch(model_id) is None:
        # An id that cannot be one receipt field is never asked of the engine.
        # It counts as drivable so the receipt check refuses it by name, rather
        # than the pick skipping past it quietly.
        return True
    key = (harness, model_id)
    if key not in _DRIVABLE:
        try:
            facts = _engine("M", "selector", {"surface": harness, "selector": model_id})
            _DRIVABLE[key] = facts["drivable"] is True
        except EngineRefused as exc:
            if exc.token not in POLICY_REFUSAL_TOKENS:
                raise
            _DRIVABLE[key] = True
    return _DRIVABLE[key]


def pick_model(pool_config, config, eligible, harness):
    """Return (model_id or None, over_ceiling). `over_ceiling` lists the
    (pool id, ceiling) of every api pool whose drivable models were all priced
    above its ceiling.

    Walk the eligible order. The first model the harness can drive decides the
    pool. A quota pool takes that model, as it always has. An api pool takes
    the cheapest drivable model the work kind lists in that pool at or under
    its ceiling; a pool with none is passed over and the walk goes on."""
    over_ceiling = []
    passed_over = set()
    for model_id in eligible:
        if not harness_can_drive(harness, model_id):
            continue
        pool_id = config.models_by_id[model_id].pool
        if not config.pools_by_id[pool_id].is_api:
            return model_id, over_ceiling
        if pool_id in passed_over:
            continue
        in_pool = tuple(
            m
            for m in eligible
            if config.models_by_id[m].pool == pool_id and harness_can_drive(harness, m)
        )
        ranked = pool_config.cheapest_within_ceiling(config, pool_id, in_pool)
        if ranked:
            return ranked[0], over_ceiling
        passed_over.add(pool_id)
        over_ceiling.append((pool_id, config.pools_by_id[pool_id].ceiling))
    return None, over_ceiling


def _harness_token(value: str) -> str:
    if HARNESS_TOKEN.match(value) is None:
        raise argparse.ArgumentTypeError(f"{value!r} is not a harness token")
    return value


def check_pinned_model(registry_module, registry, work_kind: str, model_id: str) -> int:
    """Check mode: whether the registry lets a pinned model do the work kind,
    through the same filter the pick applies to the eligible list."""
    kept, dropped = registry_module.qualification_filter(registry, work_kind, (model_id,))
    if kept == (model_id,):
        return 0
    status = dropped[0][1] if len(dropped) == 1 else registry_module.NO_RECORD
    if status == registry_module.NO_RECORD:
        print(
            f"work kind {work_kind!r}: the model registry holds no record of the "
            f"pinned model {model_id!r}; a pinned model must be recorded and "
            "qualified; nothing is launched",
            file=sys.stderr,
        )
        return EXIT_PINNED_UNRECORDED
    gating = work_kind in registry.gating_jobs
    print(
        f"work kind {work_kind!r}: the model registry does not qualify the pinned "
        f"model {model_id!r} for {'a gating job' if gating else 'this job'} "
        f"({status}); nothing is launched",
        file=sys.stderr,
    )
    return EXIT_NOT_QUALIFIED


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="work_kind_model.py",
        description="Print the first eligible model a harness can drive for one work kind.",
    )
    parser.add_argument("--work-kind", required=True)
    surface = parser.add_mutually_exclusive_group(required=True)
    surface.add_argument("--harness", type=_harness_token)
    surface.add_argument("--engine-harness", action="store_true")
    parser.add_argument("--config", default=None)
    parser.add_argument("--as-of", default=None, help="ISO date for policy resolution")
    parser.add_argument(
        "--served-catalog",
        default=None,
        help="what each surface reports serving ({surface: {record id: served id}}); "
        "with it, the pick takes the newest qualified iteration of the chosen model's line",
    )
    parser.add_argument(
        "--check-model",
        default=None,
        help="check this pinned model's registry qualification for the work kind "
        "instead of picking one",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.check_model is not None and args.served_catalog is not None:
        parser.error("--check-model takes no --served-catalog")
    pool_config = _load_pool_config_module()

    try:
        as_of = date.fromisoformat(args.as_of) if args.as_of is not None else date.today()
        if args.as_of is not None and as_of.isoformat() != args.as_of:
            raise ValueError(args.as_of)
    except ValueError:
        print(f"pool config: as_of must be an ISO date, got {args.as_of!r}", file=sys.stderr)
        return EXIT_CONFIG_INVALID

    try:
        if args.config is None:
            config = pool_config.load_pool_config(model_selection_guard=MODEL_SELECTION_GUARD)
        else:
            config = pool_config.load_pool_config(
                args.config, model_selection_guard=MODEL_SELECTION_GUARD
            )
    except pool_config.PoolConfigError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_CONFIG_INVALID

    try:
        eligible = pool_config.resolve_eligible_models(config, args.work_kind)
    except pool_config.WorkKindUndeclaredError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_WORK_KIND_UNDECLARED
    except pool_config.PoolConfigError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_CONFIG_INVALID
    if not isinstance(eligible, tuple) or not eligible or not all(
        isinstance(model_id, str) and model_id for model_id in eligible
    ):
        print(
            f"pool config: work kind {args.work_kind!r} resolved to the eligible "
            f"list {eligible!r}; it must be a non-empty list of model ids",
            file=sys.stderr,
        )
        return EXIT_CONFIG_INVALID

    try:
        if args.engine_harness:
            facade = _facade()
            try:
                args.harness = facade.driving_surface()
            except facade.Refusal as exc:
                raise EngineRefused(exc.token, str(exc.detail)) from exc
            if (not isinstance(args.harness, str)
                    or HARNESS_TOKEN.fullmatch(args.harness) is None
                    or args.harness == "claude"):
                raise EngineRefused(
                    "lane_engine_response_invalid",
                    "driving surface must be a non-local lowercase harness token",
                )
        else:
            check_harness(args.harness)
    except EngineRefused as exc:
        print(f"lane_engine: {exc.token}: {exc.detail}", file=sys.stderr)
        return EXIT_ENGINE_REFUSED

    registry_module = _load_registry_module()
    try:
        job_ids, model_pools = registry_module.job_ids_and_pools(config)
        registry = registry_module.load_model_registry(job_ids=job_ids, model_pools=model_pools)
    except registry_module.ModelRegistryError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_CONFIG_INVALID
    if args.check_model is not None:
        return check_pinned_model(registry_module, registry, args.work_kind, args.check_model)
    served_by_surface = None
    if args.served_catalog is not None:
        try:
            served_by_surface = registry_module.read_served_catalog(args.served_catalog)
        except registry_module.ModelRegistryError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_CONFIG_INVALID

    eligible, dropped = registry_module.qualification_filter(registry, args.work_kind, eligible)
    if not eligible:
        gating = args.work_kind in registry.gating_jobs
        print(
            f"work kind {args.work_kind!r}: the model registry qualifies none of "
            f"the eligible models for {'a gating job' if gating else 'this job'}; "
            f"dropped {', '.join(f'{m} ({status})' for m, status in dropped)}; "
            "nothing is chosen",
            file=sys.stderr,
        )
        return EXIT_NOT_QUALIFIED

    try:
        model_id, over_ceiling = pick_model(pool_config, config, eligible, args.harness)
    except pool_config.PoolConfigError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_CONFIG_INVALID
    except EngineRefused as exc:
        print(f"lane_engine: {exc.token}: {exc.detail}", file=sys.stderr)
        return EXIT_ENGINE_REFUSED
    newest_note = ""
    declared_id = model_id
    if model_id is not None and served_by_surface is not None:
        base_id = declared_id
        base_pool = config.models_by_id[base_id].pool
        pool = config.pools_by_id[base_pool]

        def accept(candidate: str) -> bool:
            declared = config.models_by_id.get(candidate)
            return (
                declared is not None
                and declared.pool == base_pool
                and harness_can_drive(args.harness, candidate)
                and bool(SAFE_TOKEN.match(candidate))
                and (
                    not pool.is_api
                    or bool(
                        pool_config.cheapest_within_ceiling(
                            config, base_pool, (candidate,)
                        )
                    )
                )
            )

        try:
            model_id, served_id = registry_module.newest_iteration(
                registry, args.work_kind, base_id, args.harness,
                served_by_surface.get(args.harness, {}), accept,
            )
        except EngineRefused as exc:
            print(f"lane_engine: {exc.token}: {exc.detail}", file=sys.stderr)
            return EXIT_ENGINE_REFUSED
        line = registry.records_by_id[base_id].line
        if line is not None:
            if not SAFE_TOKEN.fullmatch(line):
                print(
                    f"work kind {args.work_kind!r}: the model line {line!r} "
                    "cannot be written as one receipt field",
                    file=sys.stderr,
                )
                return EXIT_UNREPRESENTABLE
            served_token = served_id if served_id is not None else "unread"
            if not SAFE_TOKEN.match(served_token):
                print(
                    f"work kind {args.work_kind!r}: the served id {served_token!r} "
                    "cannot be written as one receipt field",
                    file=sys.stderr,
                )
                return EXIT_UNREPRESENTABLE
            newest_note = f" line={line} served={served_token}"
            if model_id != base_id:
                newest_note += f" declared={base_id}"
    if model_id is not None:
        # The label reads the provenance of what was loaded: an instance
        # baseline or overlay, or an explicit --config, is an override.
        using_override = args.config is not None or any(
            source.layer in ("baseline", "overlay") and source.sha256 is not None
            for source in config.read_sources
        )
        rank = eligible.index(declared_id) + 1
        skipped = list(eligible[: rank - 1])
        for token in (args.work_kind, model_id, declared_id, *skipped):
            if not SAFE_TOKEN.match(token):
                print(
                    f"work kind {args.work_kind!r}: {token!r} cannot be written "
                    "as one receipt field",
                    file=sys.stderr,
                )
                return EXIT_UNREPRESENTABLE
        reason = (
            f"pool-config work_kind={args.work_kind} rank={rank}/{len(eligible)} "
            f"harness={args.harness} "
            f"config={'override' if using_override else 'shipped-defaults'} "
            f"skipped={','.join(skipped) if skipped else '-'}"
        )
        pool_id = config.models_by_id[model_id].pool
        policy = pool_config.effective_policy(config, pool_id, as_of)
        reason += f" policy={policy.policy}"
        pool = config.pools_by_id[pool_id]
        if pool.is_api:
            ceiling = "-" if pool.ceiling is None else f"{pool.ceiling:g}"
            price = config.models_by_id[model_id].price.usd_per_mtok
            reason += f" billing=api price={price:g} ceiling={ceiling}"
        reason += newest_note
        print(f"{model_id}\t{reason}")
        return 0

    if over_ceiling:
        pools = ", ".join(
            f"{pool_id!r} (ceiling {ceiling:g})" for pool_id, ceiling in over_ceiling
        )
        print(
            f"work kind {args.work_kind!r}: every eligible model the "
            f"{args.harness} harness can drive is priced above the ceiling of "
            f"the api pool {pools}; nothing is chosen over the ceiling",
            file=sys.stderr,
        )
        return EXIT_NO_DRIVABLE_MODEL
    print(
        f"work kind {args.work_kind!r}: none of the eligible models {list(eligible)} "
        f"is one the {args.harness} harness can drive",
        file=sys.stderr,
    )
    return EXIT_NO_DRIVABLE_MODEL


if __name__ == "__main__":
    sys.exit(main())
