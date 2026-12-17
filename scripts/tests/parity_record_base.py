#!/usr/bin/env python3
"""Record the base resolver's answers for the K10 parity scenarios.

    parity_record_base.py --tree <worktree at the base> [--inventory <file>]

Runs `scripts/work_kind_model.py` of the given tree once per scenario and prints
the table `{scenario: {"rc", "stdout", "stderr_tokens"}}` as JSON. The base tree is
one that still carries the shipped inventory (`skills/_lib/pool-defaults.json`) and
runs with no engine; `test_work_kind_parity.py` compares the head resolver against
the table this prints, which is checked in with the base commit it was recorded at.
The scenarios live here so the recorder and the test share one list. Read-only on
the tree; every run uses a throwaway HOME and config folder.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

PRO = "google-antigravity/gemini-3.1-pro"
KINDS = ("orchestration", "hard_build", "mechanical_build", "docs", "review", "second_review", "lint", "research")
TOKENS = ("pool_config_retired_pool", "gemini_pro_refused", "lane_engine_unconfigured", "WorkKindUndeclared",
          "is not declared in work_kinds", "qualifies none", "can drive")
OVERLAYS = {
    "pro-first": {
        "version": 1,
        "models": [{"id": PRO, "pool": "google-antigravity-gemini"}],
        "work_kinds": [{"id": "review", "models": [PRO, "claude-sonnet-5-5"]}],
    },
    "retired-pool": {
        "version": 1,
        "pools": [{"id": "opencode-go", "tier": "secondary", "billing": "quota", "windows": ["7d"]}],
    },
}


def scenarios():
    for harness in ("claude", "omp"):
        for kind in KINDS:
            yield f"{harness}/{kind}", harness, kind, None
    yield "omp/pro-first", "omp", "review", "pro-first"
    yield "claude/pro-first", "claude", "review", "pro-first"
    yield "omp/undeclared-kind", "omp", "nosuch_kind", None
    yield "omp/retired-pool", "omp", "review", "retired-pool"


def write_registry(config_home: Path, inventory: dict, extra_models=()) -> None:
    """Qualify every model for every work kind that lists it, plus the extra ids."""
    records = {}
    for model in inventory["models"]:
        for kind in inventory["work_kinds"]:
            if model["id"] in kind["models"]:
                records.setdefault(model["id"], set()).add(kind["id"])
    for model_id, kind in extra_models:
        records.setdefault(model_id, set()).add(kind)
    out = []
    for model_id, kinds in records.items():
        provider = model_id.split("/", 1)[0] if "/" in model_id else "anthropic"
        out.append({"id": model_id, "family": provider, "provider": provider, "billing": "quota",
                    "data_use": {"decision": None, "source": "test", "as_of": "2026-10-23"},
                    "jobs": {kind: {"status": "qualified", "as_of": "2026-10-23", "card": None} for kind in sorted(kinds)},
                    "cards": []})
    target = config_home / "claude-toolkit" / "model-registry-defaults.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"version": 1, "models": out}), encoding="utf-8")


def run_scenario(tree: Path, config_home: Path, harness: str, kind: str, overlay: str | None, scratch: Path):
    env = dict(os.environ, HOME=str(config_home.parent), XDG_CONFIG_HOME=str(config_home))
    argv = [sys.executable, str(tree / "scripts" / "work_kind_model.py"), "--harness", harness, "--work-kind", kind]
    if overlay is not None:
        path = scratch / f"{overlay}.json"
        path.write_text(json.dumps(OVERLAYS[overlay]), encoding="utf-8")
        argv += ["--config", str(path)]
    result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
    return {"rc": result.returncode, "stdout": result.stdout,
            "stderr_tokens": [token for token in TOKENS if token in result.stderr]}


def record(tree: Path, inventory: dict, setup=None) -> dict:
    table = {}
    with tempfile.TemporaryDirectory(prefix="parity-record-") as temp:
        root = Path(temp).resolve()
        config_home = root / "home" / ".config"
        config_home.mkdir(parents=True)
        write_registry(config_home, inventory, extra_models=((PRO, "review"),))
        if setup is not None:
            setup(config_home)
        for name, harness, kind, overlay in scenarios():
            table[name] = run_scenario(tree, config_home, harness, kind, overlay, root)
    return table


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--inventory", default=None, help="default: <tree>/skills/_lib/pool-defaults.json")
    args = parser.parse_args(argv)
    tree = Path(args.tree).resolve()
    inventory = json.loads(Path(args.inventory or tree / "skills" / "_lib" / "pool-defaults.json").read_text())
    print(json.dumps(record(tree, inventory), indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
