"""K10: the head resolver answers like the base resolver, scenario by scenario.

`fixtures/work_kind_parity/base-table.json` is what `parity_record_base.py` printed
for the base commit it names (a tree that still carried the shipped inventory and
read no engine). The head runs the same scenarios with the example pool baseline and
a declared scratch engine. Every exit code and every stdout line must be equal once
the `config=` field is masked on both sides (the label now reads the provenance of
what was loaded; test_cutover_guard.py owns it); stderr is compared by token only.
Rerun the recorder at the base with:
    python3 scripts/tests/parity_record_base.py --tree <worktree at the source commit>
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys

import pytest

from test_lane_engine_identity import (  # noqa: F401
    POOL_BASELINE_EXAMPLE, ROOT, isolated_environment, real_engine,
)

import parity_record_base as recorder

TABLE = json.loads((Path(__file__).parent / "fixtures" / "work_kind_parity" / "base-table.json").read_text())
MASK = re.compile(r" config=\S+")


def mask(text):
    return MASK.sub(" config=<masked>", text)


def test_the_table_names_its_source_and_covers_every_scenario():
    assert re.fullmatch(r"[0-9a-f]{40}", TABLE["source_commit"])
    assert sorted(TABLE["scenarios"]) == sorted(name for name, *_ in recorder.scenarios())


@pytest.mark.parametrize("name, harness, kind, overlay", list(recorder.scenarios()), ids=lambda value: str(value))
def test_c51_the_head_resolver_matches_the_base_table(real_engine, tmp_path, name, harness, kind, overlay):
    config_home = Path(os.environ["XDG_CONFIG_HOME"])
    inventory = json.loads(POOL_BASELINE_EXAMPLE.read_text())
    recorder.write_registry(config_home, inventory, extra_models=((recorder.PRO, "review"),))
    answer = recorder.run_scenario(ROOT, config_home, harness, kind, overlay, tmp_path)
    recorded = TABLE["scenarios"][name]
    assert answer["rc"] == recorded["rc"], (name, answer)
    assert mask(answer["stdout"]) == mask(recorded["stdout"])
    assert answer["stderr_tokens"] == recorded["stderr_tokens"]
