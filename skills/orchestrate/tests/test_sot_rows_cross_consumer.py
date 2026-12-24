"""DG7 regression: all three SoT consumers use the same row grammar."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

DE19_FIXTURE = """| # | Item | Who | Size | Source | Constraints / gate |
|---|---|---|---|---|---|
| DE19 | Parser agreement | codex | M | ADR 0030 | **full** (MC-2) |

**DE19** — DC7's successor (chartered by ROLL DE seat 3, 2026-09-19, on the director's instruction after Andrew's election; #447 CLOSED UNMERGED)
contract: v3
INTENT: CONFIRMED
ORIGIN: not-a-valid-origin
GOAL: RELIABILITY — parser rails must agree
OUTCOME: `parser-probe` returns the same six fields through every consumer
QUESTIONS: none
DECISIONS: none yet
"""


def load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_live_de19_heading_shape_parses_identically_through_all_three_consumers(tmp_path):
    readiness = load(
        "dg7_test_readiness", "skills/session-handoff/readiness_gate.py"
    )
    records = load("dg7_test_records", "launchd-kit/records.py")
    lint = load("dg7_test_lint", "skills/orchestrate/pre_seat_lint.py")

    readiness_block = readiness.find_contract_block(DE19_FIXTURE, "DE19")
    lint_block = lint.spec_candidate(DE19_FIXTURE, "DE19").contract

    from ledger import open_ledger
    from ledger.verbs.spec import set_spec

    db = tmp_path / "items.db"
    with open_ledger(db) as lg:
        lg.append(kind="item.created", item_id="DE19",
                  payload={"title": "Parser agreement", "type": "ticket"},
                  idempotency_key="fixture:DE19")
        set_spec(lg, "DE19", {"title": "Parser agreement", "body_md": DE19_FIXTURE})

    assert records._probe_row(db, "DE19") is None
    assert readiness_block == lint_block


def test_a_titled_row_becoming_visible_does_not_make_it_ready():
    readiness = load(
        "dg7_policy_readiness", "skills/session-handoff/readiness_gate.py"
    )

    assert readiness.find_contract_block(DE19_FIXTURE, "DE19")["INTENT"] == "CONFIRMED"
    verdict = readiness.check(DE19_FIXTURE, "DE19")

    assert verdict.ready is False
    assert any("condition 1" in reason for reason in verdict.reasons)
    assert not any("could not parse" in reason for reason in verdict.reasons)


def test_this_file_is_assigned_to_the_seats_part():
    # This test loads a module from the seats part.
    # Without its own entry this file falls back to loop, and those loads
    # count as upward references again.
    parts = json.loads((ROOT / "layers.json").read_text(encoding="utf-8"))["parts"]
    here = Path(__file__).resolve().relative_to(ROOT).as_posix()
    assert parts.get(here) == "seats", f"layers.json must assign {here} to the seats part"
