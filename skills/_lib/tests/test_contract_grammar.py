"""The contract-v3 grammar keeps one object identity after the move."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest

LIB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))

import contract_grammar  # noqa: E402
import sot_rows  # noqa: E402

MOVED = (
    "ROW_ID_PATTERN",
    "CONTRACT_MARKER",
    "CONTRACT_FIELDS",
    "_ROW_ID_RE",
    "_ROW_HEADING_RE",
    "ContractShapeError",
    "is_row_id",
    "row_heading_id",
    "contract_heading_id",
    "parse_contract_fields",
    "_LENIENT_KEY_RE",
    "ORIGIN_PAIR",
    "contract_key_lines",
)

_WELL_FORMED = (
    "**DU1** — title",
    "contract: v3",
    "INTENT: ship the grammar",
    "ORIGIN: AI-invented",
    "GOAL: one module owns contract v3",
    "OUTCOME: callers parse the same fields",
    "QUESTIONS: none",
    "DECISIONS: none",
)


def test_moved_names_are_the_same_objects() -> None:
    for name in MOVED:
        assert getattr(sot_rows, name) is getattr(contract_grammar, name), name


def test_well_formed_block_parses_to_the_same_fields() -> None:
    lines = list(_WELL_FORMED)
    from_sot = sot_rows.parse_contract_fields(lines, 1)
    from_grammar = contract_grammar.parse_contract_fields(lines, 1)
    assert from_sot == from_grammar
    assert from_grammar[1] == {
        "INTENT": "ship the grammar",
        "ORIGIN": "AI-invented",
        "GOAL": "one module owns contract v3",
        "OUTCOME": "callers parse the same fields",
        "QUESTIONS": "none",
        "DECISIONS": "none",
    }


def _load_readiness_gate():
    path = LIB.parent / "session-handoff" / "readiness_gate.py"
    spec = importlib.util.spec_from_file_location(
        "contract_grammar_test_readiness_gate", path
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_misspelled_field_raises_contract_shape_error_through_readiness_gate() -> None:
    gate = _load_readiness_gate()
    text = "\n".join(
        (
            "**DU1**",
            "contract: v3",
            "INTNET: ship the grammar",
            "ORIGIN: AI-invented",
            "GOAL: one module owns contract v3",
            "OUTCOME: callers parse the same fields",
            "QUESTIONS: none",
            "DECISIONS: none",
        )
    )
    with pytest.raises(gate.SotParseError) as caught:
        gate.find_contract_block(text, "DU1")
    cause = caught.value.__cause__
    assert isinstance(cause, contract_grammar.ContractShapeError)
    assert str(cause) == "expected INTENT line, found 'INTNET'"
