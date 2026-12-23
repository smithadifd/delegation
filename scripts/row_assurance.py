#!/usr/bin/env python3
"""row_assurance.py — print the reduced-assurance label for one row.

    row_assurance.py --work-kind KIND --builder MODEL [--config FILE]
                     [--unavailable-pool POOL ...]

Prints `reduced-assurance: <one-line reason>` when the row's cross-family
review cannot run or the user's configuration ranks a model above the shipped
order for the work kind; prints `full-assurance` otherwise. Both exit 0: the
label never blocks, parks or refuses a row. Exit 3 means the configuration
could not be loaded, 4 that the work kind is undeclared.

The label belongs in the continuation packet, the work record's status and the
close's per-item outcome. Pull-request bodies and code comments do not carry it.

Python 3 stdlib only. No network, no subprocess, no clock.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from typing import List, Optional

POOL_CONFIG_PATH = (
    Path(__file__).resolve().parent.parent / "skills" / "_lib" / "pool_config.py"
)


MODEL_SELECTION_PATH = Path(__file__).resolve().parent / "model-selection.sh"


def _load_pool_config_module():
    spec = importlib.util.spec_from_file_location("pool_config", POOL_CONFIG_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {POOL_CONFIG_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _baseline_or_none(pool_config):
    """The effective baseline, or None when the exact `pool_config_unconfigured`
    refusal says none is configured. Any other error propagates."""
    try:
        return pool_config.load_pool_config(None, model_selection_guard=MODEL_SELECTION_PATH)
    except pool_config.PoolConfigError as exc:
        if (
            type(exc) is pool_config.PoolConfigError
            and exc.args == (pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE,)
        ):
            return None
        raise


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="row_assurance.py")
    parser.add_argument("--work-kind", required=True)
    parser.add_argument("--builder", required=True)
    parser.add_argument("--config", default=None)
    parser.add_argument("--unavailable-pool", action="append", default=[])
    args = parser.parse_args(argv)
    pool_config = _load_pool_config_module()
    try:
        config = (
            pool_config.load_pool_config(model_selection_guard=MODEL_SELECTION_PATH)
            if args.config is None
            else pool_config.load_pool_config(
                args.config, model_selection_guard=MODEL_SELECTION_PATH
            )
        )
        shipped = _baseline_or_none(pool_config)
        result = pool_config.row_assurance(
            config, shipped, args.work_kind, args.builder, tuple(args.unavailable_pool),
            model_selection_guard=MODEL_SELECTION_PATH,
        )
    except pool_config.WorkKindUndeclaredError as exc:
        print(str(exc), file=sys.stderr)
        return 4
    except pool_config.PoolConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    if result.reduced:
        print(f"reduced-assurance: {result.reason}")
    else:
        print("full-assurance")
    return 0


if __name__ == "__main__":
    sys.exit(main())
