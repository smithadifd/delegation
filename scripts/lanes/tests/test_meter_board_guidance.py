"""meter_board prints the pool guidance in force beside the meters."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "skills" / "_lib"))

import anthropic_usage as au  # noqa: E402
import meter_board as mb
from ledger import guidance as guidance_lib
from ledger import open_ledger
from usage_engine_setup import _configured_usage_engine, isolated_environment, real_engine

SNAPSHOT = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)
SNAPSHOT_TEXT = "2026-10-19T12:00:00Z"


def _reading():
    return au.UsageReading(
        status="ok",
        checked_at=SNAPSHOT_TEXT,
        raw={
            "five_hour": {"utilization": 10.0, "resets_at": "2026-10-19T14:00:00Z"},
            "seven_day": {"utilization": 10.0, "resets_at": "2026-10-24T12:00:00Z"},
            "limits": [],
        },
    )


def _ledger(tmp_path, **items):
    db = tmp_path / "state" / "ledger.db"
    db.parent.mkdir(exist_ok=True)
    lg = open_ledger(db)
    for spec in items.values():
        fields = dict(starts="2026-10-19", expires="2026-10-25", reason="synthetic reason")
        fields.update(spec)
        guidance_lib.record_guidance(lg, harness="pytest", actor="tester", **fields)
    lg.close()
    return db


def _receipt(db, *, as_of=SNAPSHOT):
    return mb.build_snapshot_receipt(
        _reading(),
        omp_usage_text=None,
        pool_config=mb.pool_config.load_pool_config(None, model_selection_guard=mb.MODEL_SELECTION_PATH),
        as_of=as_of,
        guidance_db=None if db is None else str(db),
    )


def _guidance_lines(receipt):
    return [line for line in receipt.text.splitlines() if line.startswith("Pool guidance")]


def _without_guidance(receipt):
    return [line for line in receipt.text.splitlines() if not line.startswith("Pool guidance")]


def test_board_prints_a_burn_on_a_qualified_pool_beside_the_meters(tmp_path):
    db = _ledger(tmp_path, a=dict(pool="xai-grok", direction="burn", reason="reset friday"))
    receipt = _receipt(db)
    lines = _guidance_lines(receipt)
    assert lines[0] == (
        "Pool guidance: burn xai-grok (2026-10-19 to 2026-10-25) — reset friday; "
        "qualified models: xai-oauth/grok-4.7."
    )
    text = receipt.text
    assert text.index("Claude plan meter") < text.index("Pool guidance") < text.index("Posture (meter board)")


def test_board_prints_a_protect_line(tmp_path):
    db = _ledger(tmp_path, a=dict(pool="claude", direction="protect", reason="keep a reserve"))
    lines = _guidance_lines(_receipt(db))
    assert lines[0] == (
        "Pool guidance: protect claude (2026-10-19 to 2026-10-25) — keep a reserve."
    )


def test_a_burn_on_a_pool_with_no_qualified_model_changes_nothing_and_says_why(tmp_path):
    baseline = _receipt(_empty_ledger(tmp_path))
    db = _ledger(tmp_path, a=dict(pool="google-antigravity-shared", direction="burn", reason="spare pool"))
    receipt = _receipt(db)
    assert _guidance_lines(receipt)[0] == (
        "Pool guidance: burn google-antigravity-shared (2026-10-19 to 2026-10-25) — spare pool; "
        "IGNORED: no qualified model in google-antigravity-shared, so nothing changes."
    )
    assert _without_guidance(receipt) == _without_guidance(baseline), (
        "a burn with no qualified model must leave every other line unchanged"
    )
    assert receipt.warning == baseline.warning


def _empty_ledger(tmp_path):
    db = tmp_path / "empty" / "ledger.db"
    db.parent.mkdir()
    open_ledger(db).close()
    return db


def test_a_burn_on_a_qualified_pool_is_not_reported_as_ignored(tmp_path):
    db = _ledger(tmp_path, a=dict(pool="openai-codex", direction="burn"))
    [line, *_rest] = _guidance_lines(_receipt(db))
    assert "IGNORED" not in line
    assert "qualified models: openai-codex/gpt-6.1-sol" in line


def test_guidance_never_changes_the_review_assurance_line(tmp_path):
    config = mb.pool_config.load_pool_config(None, model_selection_guard=mb.MODEL_SELECTION_PATH)

    def board(db):
        return mb.build_snapshot_receipt(
            _reading(), omp_usage_text=None, pool_config=config, as_of=SNAPSHOT,
            assurance_work_kind="hard_build", assurance_builder="claude-opus-5-5",
            guidance_db=str(db),
        )

    plain = board(_empty_ledger(tmp_path))
    guided = board(_ledger(tmp_path, a=dict(pool="openai-codex", direction="protect"),
                           b=dict(pool="claude", direction="burn")))
    assurance = lambda receipt: [  # noqa: E731
        line for line in receipt.text.splitlines()
        if line.startswith(("reduced-assurance", "full-assurance"))
    ]
    assert assurance(plain) and assurance(plain) == assurance(guided)
    assert "never changes a review-family requirement" in guided.text


def test_guidance_drops_out_of_the_snapshot_after_its_date(tmp_path):
    db = _ledger(tmp_path, a=dict(pool="xai-grok", direction="burn", expires="2026-10-25"))
    on_day = _receipt(db, as_of=datetime(2026, 10, 25, 23, 0, tzinfo=timezone.utc))
    after = _receipt(db, as_of=datetime(2026, 10, 26, 0, 0, tzinfo=timezone.utc))
    assert "burn xai-grok" in on_day.text
    assert "burn xai-grok" not in after.text
    assert "Pool guidance: none in force." in after.text


def test_guidance_that_has_not_started_is_not_printed(tmp_path):
    db = _ledger(tmp_path, a=dict(pool="xai-grok", direction="burn", starts="2026-10-20"))
    assert "burn xai-grok" not in _receipt(db).text


@pytest.mark.parametrize("db, reason", [
    (None, "no ledger path"),
    ("relative/ledger.db", "must be absolute"),
])
def test_an_unusable_ledger_path_is_stated_and_non_blocking(db, reason):
    receipt = mb.build_snapshot_receipt(
        _reading(), omp_usage_text=None, as_of=SNAPSHOT, guidance_db=db,
    )
    [line] = _guidance_lines(receipt)
    assert line.startswith("Pool guidance: UNAVAILABLE")
    assert reason in line and line.endswith("non-blocking.")


def test_a_missing_ledger_file_is_stated_and_non_blocking(tmp_path):
    receipt = _receipt(tmp_path / "absent.db")
    [line] = _guidance_lines(receipt)
    assert line.startswith("Pool guidance: UNAVAILABLE")
    assert "Posture (meter board)" in receipt.text


def test_guidance_set_again_after_withdraw_is_printed(tmp_path, monkeypatch):
    from ledger.cli import main as ledger_cli

    db = _ledger(tmp_path, a={"pool": "xai-grok", "direction": "burn"})
    monkeypatch.setenv("LEDGER_HARNESS", "pytest")
    pool = ["--pool", "xai-grok", "--direction", "burn"]
    assert ledger_cli(["--db", str(db), "guidance", "withdraw", *pool]) == 0
    assert _guidance_lines(_receipt(db)) == ["Pool guidance: none in force."]
    assert ledger_cli([
        "--db", str(db), "guidance", "set", *pool,
        "--reason", "back again", "--starts", "2026-10-19", "--expires", "2026-10-25",
    ]) == 0
    [line, *_rest] = _guidance_lines(_receipt(db))
    assert line.startswith("Pool guidance: burn xai-grok (2026-10-19 to 2026-10-25) — back again"), (
        "guidance set after a withdraw must be printed on the meter board"
    )


def test_command_prints_guidance_written_from_another_folder(tmp_path, monkeypatch, capsys):
    from ledger.cli import main as ledger_cli

    db = tmp_path / "state" / "ledger.db"
    db.parent.mkdir()
    writer = tmp_path / "writer"
    reader = tmp_path / "reader"
    writer.mkdir()
    reader.mkdir()
    monkeypatch.setenv("LEDGER_HARNESS", "pytest")
    monkeypatch.chdir(writer)
    assert ledger_cli([
        "--db", str(db), "guidance", "set", "--pool", "xai-grok", "--direction", "burn",
        "--reason", "reset friday", "--starts", "2026-10-19", "--expires", "2026-10-25",
    ]) == 0
    capsys.readouterr()

    monkeypatch.chdir(reader)
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path / "root"))
    monkeypatch.setenv("LEDGER_DB", str(db))
    rc = mb._main(
        [],
        anthropic_reader=lambda **_kwargs: _reading(),
        omp_usage_reader=lambda: mb.OmpUsageSample(None, None),
        now=lambda: SNAPSHOT,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "Pool guidance: burn xai-grok (2026-10-19 to 2026-10-25) — reset friday" in out


def test_stale_guidance_for_a_retired_pool_prints_no_line_and_no_protect_instruction(tmp_path):
    db = _ledger(
        tmp_path,
        a=dict(pool="opencode-go", direction="protect", reason="keep a reserve"),
        b=dict(pool="opencode-go", direction="burn", reason="reset friday"),
    )
    receipt = _receipt(db)
    assert "opencode" not in receipt.text.lower(), (
        "persisted guidance must not keep printing the retired opencode-go pool"
    )
    assert "protect opencode-go" not in receipt.text
    assert _guidance_lines(receipt) == ["Pool guidance: none in force."]
