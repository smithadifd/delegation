"""Check the assurance result and the instructions that carry it into records."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
for _sub in ("scripts/lanes/tests", "scripts/tests"):
    sys.path.insert(0, str(REPO_ROOT / _sub))
# Every configured pool load reads the retired rule through a declared engine, and
# the example pool baseline is installed beside the declaration (autouse).
from usage_engine_setup import (  # noqa: E402,F401
    _configured_usage_engine,
    isolated_environment,
    real_engine,
)

LIB_DIR = REPO_ROOT / "skills" / "_lib"
GUARD = REPO_ROOT / "scripts" / "model-selection.sh"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "reduced_assurance"
CLI = REPO_ROOT / "scripts" / "row_assurance.py"
ASSURANCE_GUIDANCE = REPO_ROOT / "skills" / "orchestrate" / "references" / "reduced-assurance.md"
ORCHESTRATE_SKILL = REPO_ROOT / "skills" / "orchestrate" / "SKILL.md"
LEDGER_FORMATS = REPO_ROOT / "skills" / "session-handoff" / "references" / "ledger-formats.md"
STAMP_STEP = REPO_ROOT / "skills" / "session-handoff" / "references" / "18-step-03-stamp-ledger.md"
METER_BOARD = REPO_ROOT / "scripts" / "lanes" / "meter_board.py"
BUILDER_MODEL = "claude-opus-5-5"
LABEL = "reduced-assurance: no review model outside the anthropic family can run"

spec = importlib.util.spec_from_file_location("pool_config", LIB_DIR / "pool_config.py")
pool_config = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pool_config
spec.loader.exec_module(pool_config)


def _status(*args: str) -> str:
    cli = subprocess.run(
        [sys.executable, str(CLI), "--work-kind", "hard_build", "--builder", BUILDER_MODEL, *args],
        capture_output=True,
        text=True,
    )
    assert cli.returncode == 0, f"label script must exit 0; stderr={cli.stderr}"
    return cli.stdout.strip()


def _assert_packet_guidance(text: str) -> None:
    assert "the continuation packet, on the row's line, as `reduced-assurance: <reason>`" in text, (
        "continuation packet must carry the reduced-assurance reason on the item's line"
    )
    assert "Carry the one-line reason, verbatim, in three places:" in text


def _assert_close_guidance(text: str) -> None:
    assert "`reduced-assurance: <reason>`" in text, (
        "close record must carry the reduced-assurance reason"
    )
    assert "from the row's status in its record, beside the outcome and merge class" in text


def test_single_family_review_resolves_no_cross_family_model():
    config = pool_config.load_pool_config(FIXTURES_DIR / "pool-config.json", model_selection_guard=GUARD)
    builder_family = pool_config.model_family(BUILDER_MODEL, model_selection_guard=GUARD)
    assert builder_family == "anthropic"
    for review_kind in ("review", "second_review"):
        eligible = pool_config.resolve_eligible_models(config, review_kind)
        assert eligible, f"expected eligible models for {review_kind}"
        assert all(pool_config.model_family(model, model_selection_guard=GUARD) == builder_family for model in eligible), (
            f"{review_kind} selected an outside-family model: {eligible}"
        )


def test_status_output_produces_reduced_assurance_label():
    assert _status("--config", str(FIXTURES_DIR / "pool-config.json")) == LABEL


def test_packet_instructions_carry_status_reason():
    guidance = ASSURANCE_GUIDANCE.read_text(encoding="utf-8")
    _assert_packet_guidance(guidance)
    assert "references/reduced-assurance.md" in ORCHESTRATE_SKILL.read_text(encoding="utf-8"), (
        "orchestration must invoke the assurance guidance"
    )


def test_close_instructions_carry_status_reason():
    _assert_close_guidance(LEDGER_FORMATS.read_text(encoding="utf-8"))
    assert "references/ledger-formats.md" in STAMP_STEP.read_text(encoding="utf-8"), (
        "close step must read ledger formats before stamping"
    )


def _board_output(config_path, capsys, tmp_path, *extra_args):
    spec = importlib.util.spec_from_file_location("meter_board_assurance", METER_BOARD)
    meter_board = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = meter_board
    spec.loader.exec_module(meter_board)
    reading = meter_board.anthropic_usage.UsageReading(
        status=meter_board.UNAVAILABLE,
        checked_at="2026-10-02T12:00:00Z",
        refusal="fixture",
        detail="not sampled",
        last_reading_age="unknown",
    )
    result = meter_board._main(
        ["--pool-config", str(config_path),
         "--pool-manual", str(tmp_path / "absent.json"),
         "--work-kind", "hard_build", "--builder", BUILDER_MODEL, *extra_args],
        anthropic_reader=lambda **_kwargs: reading,
        omp_usage_reader=lambda: meter_board.OmpUsageSample(None, None),
    )
    board = capsys.readouterr().out
    assert result == 0
    return board


def test_meter_board_shows_computed_status(capsys, tmp_path):
    board = _board_output(FIXTURES_DIR / "pool-config.json", capsys, tmp_path)
    assert LABEL in board.splitlines(), "meter board must show the computed reduced-assurance status"


def test_meter_board_uses_unavailable_pool_with_fixture_config(capsys, tmp_path):
    fixture = json.loads((FIXTURES_DIR / "pool-config.json").read_text(encoding="utf-8"))
    fixture["disabled_pools"].remove("openai-codex")
    config_path = tmp_path / "pool-config.json"
    config_path.write_text(json.dumps(fixture), encoding="utf-8")
    assert _status("--config", str(config_path)) == "full-assurance"
    board = _board_output(config_path, capsys, tmp_path,
                          "--unavailable-pool", "openai-codex")
    assert LABEL in board.splitlines(), "meter board must reduce assurance when the review pool is unavailable"
