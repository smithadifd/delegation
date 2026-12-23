"""Unit tests for mix_report.py (DE9 — model x category receipt).

Seams under test:

  build_report(scratch)           reads the three ledgers, never raises
  render_text(report)             the printed table + unattributed +
                                   source lines
  render_json(report)             the same facts as JSON
  write_report(scratch, out_path) the single call `delivery.close()` makes
  delivery.close(..., scratch=…)  the wiring: one call, one file, beside
                                   the stamp

Fixtures (redacted shapes under tests/fixtures/mix_report/, never live
scratch or transcript files):

  scratch_clean          every row in both ledgers classifies
  scratch_unattributed    some rows classify, some do not (unrecognized
                          brief basename, unrecognized kind, unrecognized
                          spawn label, and one malformed line in each
                          ledger) — proves the good rows survive and the
                          bad ones are counted, never dropped
  scratch_no_context      context.tsv absent — not a failure
  scratch_no_spawns       spawns.tsv absent — handled explicitly, reported
                          as unverified rather than zero
  scratch_exit_outcomes   six same-prefix build: rows spanning the exit=
                          contract: a legacy five-field row, exit=0,
                          exit=17, and two distinct non-integer refusal
                          tokens — proves integer rows classify exactly
                          like legacy rows and refused lanes are named,
                          counted, and never summarised as successes
  scratch_review_models   one same-model pair with a provider suffix, one
                          cross-model pair, and one review-only row — proves
                          the warning is selective and build-correlated
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import pytest

import delivery
import mix_report as mr
import spawn_ledger
from spawn_fields import split_trailing_attribution

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "mix_report"
SCRATCH_CLEAN = FIXTURES / "scratch_clean"
SCRATCH_UNATTRIBUTED = FIXTURES / "scratch_unattributed"
SCRATCH_NO_CONTEXT = FIXTURES / "scratch_no_context"
SCRATCH_NO_SPAWNS = FIXTURES / "scratch_no_spawns"
SCRATCH_REVIEW_MODELS = FIXTURES / "scratch_review_models"

def _write_usage_pin(config_home: Path) -> None:
    os.environ["XDG_CONFIG_HOME"] = str(config_home)
    root = Path(__file__).resolve().parents[3]
    path = root / "scripts" / "tests" / "test_lane_engine_identity.py"
    spec = importlib.util.spec_from_file_location("usage_pin_source", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.EngineRepo(
        config_home / "adapter",
        source=(module.ENGINE_FIXTURE / "engine.py").read_text(encoding="utf-8"),
        manifest=json.loads((module.ENGINE_FIXTURE / "adapter.json").read_text(encoding="utf-8")),
    )


@pytest.fixture(scope="module", autouse=True)
def _pin_usage_adapter(tmp_path_factory):
    config = tmp_path_factory.mktemp("usage-pin")
    previous = os.environ.get("XDG_CONFIG_HOME")
    _write_usage_pin(config)
    os.environ["XDG_CONFIG_HOME"] = str(config)
    yield
    if previous is None:
        os.environ.pop("XDG_CONFIG_HOME", None)
    else:
        os.environ["XDG_CONFIG_HOME"] = previous


def test_deferred_expired_and_upgraded_rows_keep_parseable_parent_attribution(
    tmp_path, monkeypatch
):
    parent_id = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
    session = tmp_path / "projects" / f"{parent_id}.jsonl"
    session.parent.mkdir()
    session.write_text(json.dumps({
        "type": "assistant",
        "timestamp": "2026-09-29T10:00:00Z",
        "message": {
            "id": "m1",
            "content": [{
                "type": "tool_use",
                "id": "toolu_bg",
                "name": "Agent",
                "input": {
                    "subagent_type": "general-purpose",
                    "description": "inspect",
                    "model": "sonnet",
                    "run_in_background": True,
                },
            }],
        },
    }) + "\n")
    when = spawn_ledger._parse_iso("2026-09-29T16:00:00Z")
    monkeypatch.setattr(spawn_ledger, "_now", lambda: when)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    spawn_ledger.reconcile_spawns(scratch, session)

    def assert_parsed():
        row = (scratch / "spawns.tsv").read_text().splitlines()[0].split("\t")
        parsed, reason = mr._spawn_row_fields(row)
        assert parsed is not None, f"mix_report must parse the spawn row: {reason}"
        assert len(parsed) == 5
        _core, parents, children = split_trailing_attribution(row, 5)
        return parents, children

    parents, children = assert_parsed()
    assert parents == [parent_id], (
        "the deferred row must retain its parent attribution"
    )
    assert children == []
    agent_id = "a00b5e9d66f7be800"
    subagents = session.with_suffix("") / "subagents"
    subagents.mkdir(parents=True)
    (subagents / f"agent-{agent_id}.jsonl").write_text(
        json.dumps({
            "type": "user", "sessionId": parent_id, "agentId": agent_id,
            "message": {"content": "inspect"},
        }) + "\n" + json.dumps({
            "type": "assistant", "message": {"model": "claude-sonnet-5-5", "content": []},
        }) + "\n"
    )
    (subagents / f"agent-{agent_id}.meta.json").write_text(
        json.dumps({"toolUseId": "toolu_bg"})
    )
    spawn_ledger.reconcile_spawns(scratch, session)
    parents, children = assert_parsed()
    assert parents == [parent_id], (
        "the upgraded row must retain its parent attribution"
    )
    assert children == [agent_id], (
        "the upgraded row must retain its child attribution"
    )


def test_model_weights_match_the_retained_literal_values():
    assert mr.MODEL_WEIGHTS == {
        "claude-opus-5": 2.57,
        "claude-opus-5-5": 2.06,
        "claude-sonnet-5": 1.0,
        "claude-sonnet-5-5": 1.0,
        "claude-fable-5": 5.0,
        "claude-fable-5-1": 5.0,
        "claude-fable-5-2": 4.0,
        "claude-haiku-4-5-20251001": 0.5,
        "claude-opus-4-8": 2.57,
        "claude-sonnet-4-6": 1.0,
    }


def test_claude_fable_5_2_weight_is_0_8x_the_fable_5_1_weight():
    # Fable 5.2 lists at $8 / $40, 0.8x Fable 5.1's $10 / $50, so it carries
    # 0.8x the Fable 5.1 weight (the same list-price scaling claude-opus-5-5 uses).
    assert mr.MODEL_WEIGHTS["claude-fable-5-2"] == 4.0
    assert mr.MODEL_WEIGHTS["claude-fable-5-2"] == pytest.approx(
        0.8 * mr.MODEL_WEIGHTS["claude-fable-5-1"])


def _model_weighted(counts, model):
    """Weigh counts the way post_final does: scalar plus any per-class override."""
    return mr.weighted_tokens(
        counts, mr.TOKEN_WEIGHTS, mr.MODEL_WEIGHTS.get(model, 1.0),
        mr.MODEL_TOKEN_WEIGHTS.get(model))


_FABLE_52 = "claude-fable-5-2"
_FABLE_51 = "claude-fable-5-1"
_MIXED_SAMPLE = {"input": 2000, "cache_write": 400, "cache_read": 10000, "output": 300}


def test_fable_5_2_cache_read_weighted_ratio_to_fable_5_1_is_the_price_ratio():
    # $0.20 vs $1.00 per MTok cache reads: 0.2, not the 0.8 the scalar alone gives.
    sample = {"cache_read": 1_000_000}
    assert _model_weighted(sample, _FABLE_52) / _model_weighted(
        sample, _FABLE_51) == pytest.approx(0.2)


@pytest.mark.parametrize("token_class", ["input", "cache_write", "output"])
def test_fable_5_2_other_classes_keep_the_0_8_ratio_to_fable_5_1(token_class):
    sample = {token_class: 1_000_000}
    assert _model_weighted(sample, _FABLE_52) / _model_weighted(
        sample, _FABLE_51) == pytest.approx(0.8)


def test_only_fable_5_2_carries_a_per_class_override_and_it_names_cache_read_only():
    assert set(mr.MODEL_TOKEN_WEIGHTS) == {_FABLE_52}
    assert set(mr.MODEL_TOKEN_WEIGHTS[_FABLE_52]) == {"cache_read"}


@pytest.mark.parametrize("model, expected", [
    # (2000*1 + 400*1.25 + 10000*0.1 + 300*5) * scalar = 5000 * scalar
    ("claude-opus-5-5", 5000 * 2.06),
    ("claude-sonnet-5-5", 5000.0),
    ("claude-fable-5-1", 25000.0),
    ("claude-fable-5", 25000.0),
    ("not-a-known-model", 5000.0),
])
def test_other_models_weighted_tokens_for_a_fixed_mixed_sample_are_unchanged(
        model, expected):
    assert _model_weighted(_MIXED_SAMPLE, model) == pytest.approx(expected)


def test_post_final_weighted_cost_for_a_mixed_fable_5_2_session(tmp_path):
    usage = {"input": 2, "cacheRead": 10, "cacheWrite": 4, "output": 3}
    events = [
        {"type": "model_change", "model": _FABLE_52},
        {"type": "message", "timestamp": "2026-10-02T12:05:01Z",
         "message": {"role": "assistant", "id": "fable52", "usage": usage}},
    ]
    item, _ = _omp_post_final_with_events(tmp_path, events)
    # (2*1 + 4*1.25 + 10*0.025 + 3*5) * 4.0 = 22.25 * 4.0 = 89.0
    # (the cache-read term at the scalar-only 0.1 weight would give 92.0)
    assert item.weighted_cost == 89.0


# ---------------------------------------------------------------------------
# (1) scratch_clean — every row classifies
# ---------------------------------------------------------------------------


def test_1_clean_scratch_classifies_every_row_into_expected_cells():
    report = mr.build_report(SCRATCH_CLEAN)
    assert report.unattributed == ()
    assert report.matrix["openai-codex/gpt-test"]["director"] == 1
    assert report.matrix["claude-sonnet-5-5"]["builder"] == 1
    assert report.matrix["claude-sonnet-5-5"]["reviewer-empirical"] == 1
    assert report.matrix["claude-sonnet-5-5"]["driver"] == 1
    assert report.matrix["xai-oauth/grok-4.6"]["builder"] == 1
    assert report.matrix["xai-oauth/grok-4.6"]["reviewer-blind"] == 1
    assert report.mandatory_total == 1
    assert report.discretionary_total == 1
    sources = {s.name: s for s in report.sources}
    assert sources["launch-ledger.tsv"].present and sources["launch-ledger.tsv"].rows == 4
    assert sources["spawns.tsv"].present and sources["spawns.tsv"].rows == 2
    assert sources["context.tsv"].present and sources["context.tsv"].rows == 1


def test_legacy_launch_rows_keep_the_same_attribution(tmp_path):
    current = (SCRATCH_CLEAN / mr.LAUNCH_LEDGER_NAME).read_text(
        encoding="utf-8"
    )
    legacy_rows = []
    for line in current.splitlines():
        fields = line.split("\t")
        assert len(fields) == 12
        legacy_rows.append("\t".join(fields[:11]))

    current_scratch = tmp_path / "current"
    legacy_scratch = tmp_path / "legacy"
    current_scratch.mkdir()
    legacy_scratch.mkdir()
    (current_scratch / mr.LAUNCH_LEDGER_NAME).write_text(
        current, encoding="utf-8"
    )
    (legacy_scratch / mr.LAUNCH_LEDGER_NAME).write_text(
        "\n".join(legacy_rows) + "\n", encoding="utf-8"
    )

    current_report = mr.build_report(current_scratch)
    legacy_report = mr.build_report(legacy_scratch)
    assert legacy_report.matrix == current_report.matrix
    assert legacy_report.unattributed == ()


def test_2_clean_scratch_render_text_prints_all_eight_categories_and_zero_unattributed():
    text = mr.render_text(mr.build_report(SCRATCH_CLEAN))
    for category in mr.CATEGORIES:
        assert category in text
    assert "unattributed: 0" in text
    assert "(none — every row classified)" in text
    assert "mandatory (reviewer-empirical) = 1" in text
    assert "discretionary (reviewer-blind) = 1" in text


# ---------------------------------------------------------------------------
# (2) scratch_unattributed — bad rows counted, good rows survive
# ---------------------------------------------------------------------------


def test_3_unattributed_rows_are_counted_not_dropped_and_good_rows_survive():
    report = mr.build_report(SCRATCH_UNATTRIBUTED)
    # the one clean builder + one clean reviewer-blind row still land
    assert report.matrix["p/m"]["builder"] == 1
    assert report.matrix["xai-oauth/grok-4.6"]["reviewer-blind"] == 1

    reasons = {(g.source, g.reason) for g in report.unattributed}
    assert (
        "launch-ledger.tsv",
        "ROLL kind, unrecognized brief basename 'brief-mystery-de1.md'",
    ) in reasons
    assert ("launch-ledger.tsv", "unrecognized kind 'ODDKIND'") in reasons
    assert any(
        g.source == "launch-ledger.tsv" and g.reason.startswith("malformed line")
        for g in report.unattributed
    )
    assert ("spawns.tsv", "unrecognized label prefix 'ad-hoc probe'") in reasons
    assert any(
        g.source == "spawns.tsv" and g.reason.startswith("malformed line")
        for g in report.unattributed
    )
    # total unattributed count = 3 launch-ledger rows (mystery, oddkind,
    # malformed) + 2 spawns rows (ad-hoc, malformed) = 5
    assert sum(g.count for g in report.unattributed) == 5


def test_4_unattributed_line_prints_count_and_reason_and_never_vanishes():
    text = mr.render_text(mr.build_report(SCRATCH_UNATTRIBUTED))
    assert "unattributed: 5" in text
    assert "unrecognized brief basename 'brief-mystery-de1.md'" in text
    assert "unrecognized kind 'ODDKIND'" in text
    assert "unrecognized label prefix 'ad-hoc probe'" in text
    assert "malformed line" in text


# ---------------------------------------------------------------------------
# (3) missing context.tsv — not a failure
# ---------------------------------------------------------------------------


def test_5_missing_context_tsv_is_not_a_failure():
    report = mr.build_report(SCRATCH_NO_CONTEXT)
    context_source = next(s for s in report.sources if s.name == "context.tsv")
    assert context_source.present is False
    assert "not a failure" in context_source.note
    # the other two ledgers still classify normally
    assert report.matrix["p/m"]["director"] == 1
    assert report.matrix["p/m"]["builder"] == 1
    assert report.unattributed == ()


# ---------------------------------------------------------------------------
# (4) missing spawns.tsv — handled explicitly, not silently zero
# ---------------------------------------------------------------------------


def test_6_missing_spawns_tsv_is_reported_as_unverified_not_zero():
    report = mr.build_report(SCRATCH_NO_SPAWNS)
    spawns_source = next(s for s in report.sources if s.name == "spawns.tsv")
    assert spawns_source.present is False
    assert "UNVERIFIED" in spawns_source.note
    assert "close_records_rail" in spawns_source.note
    # launch-ledger.tsv (SWEEP -> driver) still classifies
    assert report.matrix["claude-sonnet-5-5"]["driver"] == 1
    text = mr.render_text(report)
    assert "source: spawns.tsv = absent" in text
    assert "UNVERIFIED" in text


# ---------------------------------------------------------------------------
# (5) render_json carries the same facts
# ---------------------------------------------------------------------------


def test_7_render_json_round_trips_the_same_counts_as_render_text():
    report = mr.build_report(SCRATCH_CLEAN)
    payload = json.loads(mr.render_json(report))
    assert payload["categories"] == list(mr.CATEGORIES)
    assert payload["matrix"]["claude-sonnet-5-5"]["builder"] == 1
    assert payload["mandatory_total"] == 1
    assert payload["discretionary_total"] == 1
    assert payload["unattributed"] == []


# ---------------------------------------------------------------------------
# (6) an absent scratch dir never raises
# ---------------------------------------------------------------------------


def test_8_absent_scratch_dir_never_raises_and_reports_all_three_absent():
    report = mr.build_report(FIXTURES / "does-not-exist")
    assert report.matrix == {}
    assert all(not s.present for s in report.sources)
    # render still produces text, not an exception
    text = mr.render_text(report)
    assert "(no launches recorded)" in text


def test_8b_scratch_pointing_at_a_file_also_degrades_to_all_absent(tmp_path):
    not_a_dir = tmp_path / "scratch-is-a-file"
    not_a_dir.write_text("nope", encoding="utf-8")
    report = mr.build_report(not_a_dir)
    assert report.matrix == {}
    assert all(not s.present for s in report.sources)


# ---------------------------------------------------------------------------
# (7) write_report — the single call delivery.close() makes
# ---------------------------------------------------------------------------


def test_9_write_report_writes_the_rendered_text_to_out_path(tmp_path):
    out_path = tmp_path / "2026-09-20-wave-current-session2-mix.md"
    returned = mr.write_report(SCRATCH_CLEAN, out_path)
    assert returned == out_path
    assert out_path.is_file()
    assert "unattributed: 0" in out_path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# (8) delivery.close(..., scratch=…) lands the mix report beside the stamp
# ---------------------------------------------------------------------------


def _close_kwargs(tmp_path, **extra):
    sot = tmp_path / "inputs" / "stage1.md"
    sot.parent.mkdir(parents=True, exist_ok=True)
    if not sot.exists():
        sot.write_text(
            "## Session #2\n\nclosed.\n\n"
            f"{delivery.STAGE2_REGION_START}\n"
            f"{delivery.STAGE2_PENDING_DELIVERY}\n"
            f"{delivery.STAGE2_REGION_END}\n",
            encoding="utf-8",
        )
    return dict(
        stage1_path=sot,
        report_dir=tmp_path / "logs",
        home=tmp_path / "home",
        wakeup_body="NEEDS-YOU: nothing outstanding this handoff\n",
        config={},
        date="2026-09-20",
        env={},
        **extra,
    )


def test_10_close_with_scratch_lands_one_mix_report_file_beside_the_stamp(tmp_path):
    outcome = delivery.close(**_close_kwargs(tmp_path, scratch=SCRATCH_CLEAN))
    assert outcome.mix_report_path is not None
    assert outcome.mix_report_path.is_file()
    assert outcome.mix_report_path.parent == outcome.ledger_path.parent
    assert outcome.mix_report_path.name == "2026-09-20-wave-current-session2-mix.md"
    text = outcome.mix_report_path.read_text(encoding="utf-8")
    assert "unattributed: 0" in text


def test_11_close_without_scratch_writes_no_mix_report_and_is_unchanged(tmp_path):
    outcome = delivery.close(**_close_kwargs(tmp_path))
    assert outcome.mix_report_path is None
    assert not (outcome.ledger_path.parent / "2026-09-20-wave-current-session2-mix.md").is_file()


def test_12_close_with_unwritable_mix_target_never_gates_the_close(tmp_path):
    # Pre-create the mix report's own target path AS A DIRECTORY, so the
    # write inside write_report() raises (IsADirectoryError) — the close
    # must still land the ledger and degrade to mix_report_path=None,
    # exactly like the other delivery adapters above it.
    report_dir = tmp_path / "logs"
    report_dir.mkdir(parents=True)
    (report_dir / "2026-09-20-wave-current-session2-mix.md").mkdir()
    outcome = delivery.close(**_close_kwargs(tmp_path, scratch=SCRATCH_CLEAN))
    assert outcome.ledger_path.is_file()
    assert outcome.mix_report_path is None


def test_12b_failed_mix_report_leaves_a_trace_on_the_stamp_line_and_ledger(
    tmp_path,
):
    # Same failure as test_12 (target pre-created as a directory), but
    # this asserts the visible-trace half of the fix: the failure must
    # not be indistinguishable from a close that never attempted it.
    report_dir = tmp_path / "logs"
    report_dir.mkdir(parents=True)
    (report_dir / "2026-09-20-wave-current-session2-mix.md").mkdir()
    outcome = delivery.close(**_close_kwargs(tmp_path, scratch=SCRATCH_CLEAN))
    assert outcome.mix_report_path is None
    assert "mix report skipped (" in outcome.stamp_line
    assert delivery.ADAPTER_MIX in outcome.skipped
    assert "mix report skipped (" in outcome.ledger_path.read_text(encoding="utf-8")


def test_12c_successful_mix_report_adds_no_clause(tmp_path):
    outcome = delivery.close(**_close_kwargs(tmp_path, scratch=SCRATCH_CLEAN))
    assert outcome.mix_report_path is not None
    assert "mix report" not in outcome.stamp_line
    assert delivery.ADAPTER_MIX not in outcome.skipped


# ---------------------------------------------------------------------------
# (9) CLI seam
# ---------------------------------------------------------------------------


def test_13_cli_json_flag_emits_parseable_json(capsys):
    exit_code = mr._main(["--scratch", str(SCRATCH_CLEAN), "--json"])
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mandatory_total"] == 1


def test_14_cli_text_mode_prints_the_table(capsys):
    exit_code = mr._main(["--scratch", str(SCRATCH_CLEAN)])
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "reviewer split" in out


# ---------------------------------------------------------------------------
# (10) anchored prefix match — a shared leading run is not a prefix match
# ---------------------------------------------------------------------------


def _launch_fields(kind: str, brief: str) -> list[str]:
    return [
        "2026-09-20T10:00:00Z",
        kind,
        "claude",
        "claude-sonnet-5-5",
        "-",
        "/work/roll-de/de9-wt",
        brief,
        "ws1",
        "222",
        "done",
        "-",
        "-",
    ]

@pytest.mark.parametrize("kind", ["RETRO", "CLOSE", "DIRECTOR"])
def test_new_coordination_kinds_classify_as_director(kind):
    category, reason = mr.classify_launch_row(_launch_fields(kind, "/brief.md"))
    assert (category, reason) == ("director", "")



def test_15_unanchored_builder_report_basename_falls_to_unattributed():
    category, reason = mr.classify_launch_row(
        _launch_fields("ROLL", "/work/roll-de/brief-builder-report.txt")
    )
    assert category is None
    assert reason == "ROLL kind, unrecognized brief basename 'brief-builder-report.txt'"


def test_16_unanchored_reviewer_notes_basename_falls_to_unattributed():
    category, reason = mr.classify_launch_row(
        _launch_fields("ROLL", "/work/roll-de/brief-reviewer-notes.txt")
    )
    assert category is None
    assert reason == "ROLL kind, unrecognized brief basename 'brief-reviewer-notes.txt'"


def test_17_conforming_brief_build_prefix_still_classifies_as_builder():
    category, reason = mr.classify_launch_row(
        _launch_fields("ROLL", "/work/roll-de/brief-build-de9.md")
    )
    assert category == "builder"
    assert reason == ""


def test_18_conforming_brief_review_prefix_still_classifies_as_reviewer_empirical():
    category, reason = mr.classify_launch_row(
        _launch_fields("ROLL", "/work/roll-de/brief-review-de9.md")
    )
    assert category == "reviewer-empirical"
    assert reason == ""


def test_19_two_synthetic_rows_from_the_reproduction_both_land_unattributed(
    tmp_path,
):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "launch-ledger.tsv").write_text(
        "\t".join(
            _launch_fields("ROLL", "/work/roll-de/brief-builder-report.txt")
        )
        + "\n"
        + "\t".join(
            [
                "2026-09-20T10:05:00Z",
                "ROLL",
                "claude",
                "xai-oauth/grok-4.6",
                "-",
                "/work/roll-de/de9-review-wt",
                "/work/roll-de/brief-reviewer-notes.txt",
                "ws2",
                "333",
                "done",
                "-",
                "-",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    report = mr.build_report(scratch)
    assert report.matrix == {}
    assert report.mandatory_total == 0
    assert report.discretionary_total == 0
    reasons = {(g.source, g.reason) for g in report.unattributed}
    assert (
        "launch-ledger.tsv",
        "ROLL kind, unrecognized brief basename 'brief-builder-report.txt'",
    ) in reasons
    assert (
        "launch-ledger.tsv",
        "ROLL kind, unrecognized brief basename 'brief-reviewer-notes.txt'",
    ) in reasons
    assert sum(g.count for g in report.unattributed) == 2


def test_20_spawns_label_path_was_already_anchored_by_construction():
    """`classify_spawn_row` takes the substring through the first colon
    (inclusive) and looks it up by exact dict equality — not `startswith`
    — so a label that merely shares a leading run with a real prefix
    (e.g. `builder:` vs. `build:`) cannot match it. Confirmed here rather
    than taken on report."""
    category, reason = mr.classify_spawn_row(
        ["ts", "builder:de9 r1", "claude-sonnet-5-5", "kind=x", "de9/x.json"]
    )
    assert category is None
    assert reason == "unrecognized label prefix 'builder:'"


def test_21_six_field_spawn_row_with_exit_classifies_as_builder(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text(
        "2026-09-21T12:00:00Z\tbuild:rl3 r1\txai-oauth/grok-4.6\t"
        "kind=build(omp -p --thinking high)\t/tmp/out\texit=0\n",
        encoding="utf-8",
    )
    report = mr.build_report(scratch)
    assert report.unattributed == ()
    assert report.matrix["xai-oauth/grok-4.6"]["builder"] == 1
    sources = {s.name: s for s in report.sources}
    assert sources["spawns.tsv"].present and sources["spawns.tsv"].rows == 1


def test_22_six_field_spawn_row_with_review_empirical_prefix(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text(
        "2026-09-21T12:00:00Z\treview-empirical:rl3 r1\txai-oauth/grok-4.6\t"
        "kind=review(omp -p --thinking high)\t/tmp/out\texit=0\n",
        encoding="utf-8",
    )
    report = mr.build_report(scratch)
    assert report.unattributed == ()
    assert report.matrix["xai-oauth/grok-4.6"]["reviewer-empirical"] == 1
    assert report.matrix["xai-oauth/grok-4.6"].get("reviewer-blind", 0) == 0
    sources = {s.name: s for s in report.sources}
    assert sources["spawns.tsv"].present and sources["spawns.tsv"].rows == 1


# ---------------------------------------------------------------------------
# (11) exit= outcomes — a refused lane is not summarised as a success
# ---------------------------------------------------------------------------

SCRATCH_EXIT_OUTCOMES = FIXTURES / "scratch_exit_outcomes"

_REFUSED_EMPTY = "non-integer exit outcome 'lane_return_empty'"
_REFUSED_SINGLETONS = tuple(
    f"non-integer exit outcome {token!r}"
    for token in (
        "lane_return_malformed_json",
        "lane_return_waiting_only",
        "lane_return_nonterminal",
        "lane_return_model_unattributed",
    )
)


def test_23_legacy_and_integer_exit_rows_share_the_builder_outcome():
    # One legacy five-field row, exit=0 and exit=17 — all the same build:
    # prefix, all the same model: integer exit values (zero or nonzero)
    # must classify EXACTLY like the legacy row.
    report = mr.build_report(SCRATCH_EXIT_OUTCOMES)
    assert report.matrix["claude-sonnet-5-5"] == {"builder": 3}
    sources = {s.name: s for s in report.sources}
    assert sources["spawns.tsv"].present and sources["spawns.tsv"].rows == 9


def test_24_non_integer_exit_tokens_are_named_groups_never_successes():
    report = mr.build_report(SCRATCH_EXIT_OUTCOMES)
    # Builder holds only the three integer/legacy rows (test_23). Every named
    # false-success refusal is counted here, not in the success matrix.
    assert sum(g.count for g in report.unattributed) == 6
    groups = {(g.source, g.reason): g for g in report.unattributed}
    empty = groups[("spawns.tsv", _REFUSED_EMPTY)]
    assert empty.count == 2
    assert empty.models == ("claude-sonnet-5-5",)
    for reason in _REFUSED_SINGLETONS:
        assert groups[("spawns.tsv", reason)].count == 1
    # Distinct tokens stay distinct groups — never coerced to 0 and never
    # collapsed into one generic refusal.
    assert len(report.unattributed) == 5


def test_25_render_text_names_the_refused_outcome_and_its_count():
    text = mr.render_text(mr.build_report(SCRATCH_EXIT_OUTCOMES))
    assert "unattributed: 6" in text
    assert f"spawns.tsv: 2 — {_REFUSED_EMPTY}" in text
    for reason in _REFUSED_SINGLETONS:
        assert f"spawns.tsv: 1 — {reason}" in text


def test_26_render_json_carries_the_same_groups_and_counts():
    payload = json.loads(mr.render_json(mr.build_report(SCRATCH_EXIT_OUTCOMES)))
    assert payload["matrix"]["claude-sonnet-5-5"]["builder"] == 3
    groups = {(g["source"], g["reason"]): g for g in payload["unattributed"]}
    assert groups[("spawns.tsv", _REFUSED_EMPTY)]["count"] == 2
    for reason in _REFUSED_SINGLETONS:
        assert groups[("spawns.tsv", reason)]["count"] == 1
    assert len(payload["unattributed"]) == 5


# ---------------------------------------------------------------------------
# (12) same-model review warning — advisory, row-correlated, suffix-aware
# ---------------------------------------------------------------------------

_SAME_MODEL_WARN = (
    "WARN same-model review: DH9 build=openai-codex/gpt-5.6-sol "
    "review=openai-codex/gpt-5.6-sol (review-empirical:DH9-GEM r1)"
)


def test_27_same_model_review_warns_once_and_cross_model_review_does_not():
    report = mr.build_report(SCRATCH_REVIEW_MODELS)
    assert report.warnings == (_SAME_MODEL_WARN,)


def test_28_same_model_warning_is_identical_in_text_and_json():
    report = mr.build_report(SCRATCH_REVIEW_MODELS)
    text = mr.render_text(report)
    assert text.count(_SAME_MODEL_WARN) == 1
    payload = json.loads(mr.render_json(report))
    assert payload["warnings"] == [_SAME_MODEL_WARN]


def test_23_parent_and_child_fields_are_ignored_and_old_rows_still_parse(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    parent = "parent=0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
    (scratch / "spawns.tsv").write_text(
        # old six-column lane row, new lane row with parent
        "2026-09-21T12:00:00Z\tbuild:a r1\tm1\tkind=build(omp -p)\t/tmp/o\texit=0\n"
        f"2026-09-21T12:00:01Z\tbuild:b r1\tm1\tkind=build(omp -p)\t/tmp/o\texit=0\t{parent}\n"
        # old and new agent rows (five columns; six with parent; seven with child)
        "2026-09-21T12:00:02Z\tbuilder:x\tm2\tkind=agent-build\tagent=t1\n"
        f"2026-09-21T12:00:03Z\tbuilder:y\tm2\tkind=agent-build\tagent=t2\t{parent}\tchild=abc\n"
        # a refused lane with parent is still its own outcome, not a success
        f"2026-09-21T12:00:04Z\tbuild:c r1\tm1\tkind=build(omp -p)\t/tmp/o\texit=lane_return_empty\t{parent}\n",
        encoding="utf-8",
    )
    report = mr.build_report(scratch)
    assert report.matrix["m1"]["builder"] == 2
    reasons = [(g.source, g.reason) for g in report.unattributed]
    assert ("spawns.tsv", "non-integer exit outcome 'lane_return_empty'") in reasons
    assert not any(reason.startswith("malformed line") for _, reason in reasons)
    sources = {s.name: s for s in report.sources}
    assert sources["spawns.tsv"].rows == 5


def test_24_a_trailing_parent_field_is_not_counted_as_a_column(tmp_path):
    fields, malformed = mr._spawn_row_fields(
        ["ts", "l", "m", "kind=x", "agent=t", "parent=0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"]
    )
    assert malformed == "" and len(fields) == 5


def test_25_crlf_child_and_empty_child_are_both_optional_attribution_fields():
    base = ["ts", "l", "m", "kind=x", "agent=t", "parent=parent-id"]

    crlf_fields, crlf_error = mr._spawn_row_fields(base + ["child=child-id\r"])
    empty_fields, empty_error = mr._spawn_row_fields(base + ["child="])

    assert crlf_error == "" and crlf_fields == base[:5]
    assert empty_error == "" and empty_fields == base[:5]


def test_29_a_trailing_retry_field_is_not_counted_as_a_column():
    fields, malformed = mr._spawn_row_fields(
        ["ts", "build:a r1", "m", "kind=build", "/tmp/out", "exit=0", "retry=1", "parent=0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"]
    )
    assert malformed == "" and len(fields) == 6


def _post_final_fixture(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    projects = tmp_path / "projects"
    cwd = tmp_path / "project"
    cwd.mkdir()
    slug = spawn_ledger._claude_project_slug(cwd)
    transcript_dir = projects / slug
    transcript_dir.mkdir(parents=True)
    rows = []
    for label in ("after", "quiet", "missing", "packet"):
        sid = f"session-{label}"
        rows.append(["2026-10-02T12:00:00Z", "launch", label, "claude", str(cwd),
                     "workspace", "-", "1", "workspace", "-", "-", "-", "-"])
        rows.append(["2026-10-02T12:00:01Z", "watch", label, "claude", str(cwd),
                     "-", sid, "1", "scratch", "-", "-", "-", "-"])
        if label in ("after", "quiet"):
            rows.append(["2026-10-02T12:05:00Z", "ack", label,
                         "-", "-", "-", "-", "-", "-", "-", "next", "-", "-"])
    (scratch / "seat-lifecycle.tsv").write_text(
        "\n".join("\t".join(row) for row in rows) + "\n", encoding="utf-8")
    (scratch / "handoff-packet.txt").write_text(
        'Wait until you receive "packet final" over SendMessage.\n', encoding="utf-8")

    def event(stamp, ident, input_count, read, creation, output):
        return {"type": "assistant", "timestamp": stamp,
                "message": {"id": ident, "model": "claude-sonnet-5-5",
                            "usage": {"input_tokens": input_count,
                                      "cache_read_input_tokens": read,
                                      "cache_creation_input_tokens": creation,
                                      "output_tokens": output}}}

    records = [event("2026-10-02T12:04:59Z", "before", 90, 900, 90, 90),
               event("2026-10-02T12:05:01Z", "before", 90, 900, 90, 95),
               event("2026-10-02T12:05:00Z", "boundary", 80, 800, 80, 80),
               event("2026-10-02T12:05:01Z", "one", 10, 100, 20, 2),
               event("2026-10-02T12:05:02Z", "one", 10, 100, 20, 5),
               event("2026-10-02T12:05:03Z", "two", 3, 40, 4, 1)]
    (transcript_dir / "session-after.jsonl").write_text(
        "\n".join(json.dumps(item) for item in records) + "\n", encoding="utf-8")
    (transcript_dir / "session-quiet.jsonl").write_text(
        json.dumps(event("2026-10-02T12:04:00Z", "early", 8, 8, 8, 8)) + "\n",
        encoding="utf-8")
    signal = event("2026-10-02T12:06:00Z", "signal", 0, 0, 0, 0)
    signal["message"]["content"] = [
        {"type": "tool_use", "name": "SendMessage",
         "input": {"message": f"packet final: {scratch / 'handoff-packet.txt'}"}}
    ]
    (transcript_dir / "session-packet.jsonl").write_text(
        json.dumps(signal)
        + "\n" + json.dumps(event("2026-10-02T12:06:01Z", "later", 1, 2, 3, 4)) + "\n",
        encoding="utf-8")
    return scratch, projects


def test_post_final_counts_only_later_deduplicated_turns_and_weighted_cost(tmp_path):
    scratch, projects = _post_final_fixture(tmp_path)
    report = mr.build_report(scratch, claude_projects=projects)
    by_label = {item.label: item for item in report.post_final}
    after = by_label["after"]
    assert (after.turns, after.input_tokens, after.cache_read_tokens,
            after.cache_creation_tokens, after.output_tokens) == (2, 13, 140, 24, 6)
    assert after.weighted_cost == 87.0
    assert "after: final=2026-10-02T12:05:00+00:00 turns=2" in mr.render_text(report)
    assert json.loads(mr.render_json(report))["post_final"][0]["turns"] == 2


def test_post_final_zero_later_turns_and_missing_final_are_distinct(tmp_path):
    scratch, projects = _post_final_fixture(tmp_path)
    report = mr.build_report(scratch, claude_projects=projects)
    by_label = {item.label: item for item in report.post_final}
    assert by_label["quiet"].turns == 0
    assert by_label["quiet"].weighted_cost == 0
    assert by_label["missing"].turns is None
    assert by_label["missing"].final_at is None
    assert "missing: no-final" in mr.render_text(report)


def test_post_final_uses_recorded_send_message_when_ack_absent(tmp_path):
    scratch, projects = _post_final_fixture(tmp_path)
    packet = next(item for item in mr.build_report(scratch, claude_projects=projects).post_final
                  if item.label == "packet")
    assert packet.final_at == "2026-10-02T12:06:00+00:00"
    assert packet.turns == 1


def test_post_final_uses_earliest_packet_or_signal_before_acknowledgement(tmp_path):
    scratch, projects = _post_final_fixture(tmp_path)
    ledger = scratch / "seat-lifecycle.tsv"
    ledger.write_text(ledger.read_text().replace(
        "2026-10-02T12:05:00Z\tack\tafter", "2026-10-02T12:05:04Z\tack\tafter"),
        encoding="utf-8")
    packet_path = scratch / "handoff-after.txt"
    packet_path.write_text("2026-10-02T12:05:00Z packet final: complete\n",
                           encoding="utf-8")
    transcript = next(projects.glob("*/session-after.jsonl"))
    events = [json.loads(line) for line in transcript.read_text().splitlines()]
    events[3]["message"]["content"] = [
        {"type": "tool_use", "name": "SendMessage",
         "input": {"message": f"packet final: {scratch / 'handoff-after.txt'}"}}
    ]
    transcript.write_text("\n".join(json.dumps(event) for event in events) + "\n",
                          encoding="utf-8")
    after = next(item for item in mr.build_report(
        scratch, claude_projects=projects, packet_paths=(packet_path,)).post_final
                 if item.label == "after")
    assert after.final_at == "2026-10-02T12:05:00+00:00"
    assert (after.turns, after.weighted_cost) == (2, 87.0)


def test_post_final_packet_quote_alone_does_not_establish_final(tmp_path):
    scratch, projects = _post_final_fixture(tmp_path)
    transcript = next(projects.glob("*/session-packet.jsonl"))
    transcript.write_text(transcript.read_text().splitlines()[-1] + "\n", encoding="utf-8")
    packet = next(item for item in mr.build_report(scratch, claude_projects=projects).post_final
                  if item.label == "packet")
    assert packet.final_at is None
    assert packet.turns is None


@pytest.mark.parametrize("stamp", ["12:06Z", "2026-10-02T12:06:00Z"])
def test_post_final_reads_last_stamped_packet_line_when_ledger_has_no_final(
        tmp_path, stamp, capsys):
    scratch, projects = _post_final_fixture(tmp_path)
    packet_path = scratch / "handoff-packet.txt"
    packet_path.write_text(
        "2026-10-02 handoff\n"
        "12:04Z packet final: first draft\n"
        f"{stamp} packet final: complete\n", encoding="utf-8")
    transcript = next(projects.glob("*/session-packet.jsonl"))
    transcript.write_text(transcript.read_text().splitlines()[-1] + "\n", encoding="utf-8")
    packet = next(item for item in mr.build_report(
        scratch, claude_projects=projects, packet_paths=[packet_path]).post_final
        if item.label == "packet")
    assert packet.final_at == "2026-10-02T12:06:00+00:00"
    assert (packet.turns, packet.weighted_cost) == (1, 24.95)
    assert mr._main(["--scratch", str(scratch), "--claude-projects", str(projects),
                     "--packet", str(packet_path)]) == 0
    assert "packet: final=2026-10-02T12:06:00+00:00 turns=1" in capsys.readouterr().out


def test_post_final_ignores_unstamped_packet_rule_after_stamped_final(tmp_path):
    scratch, projects = _post_final_fixture(tmp_path)
    packet_path = scratch / "handoff-packet.txt"
    packet_path.write_text(
        "2026-10-02 handoff\n"
        "12:06Z packet final: complete\n"
        'The lanes belong to this session until you receive "packet final" over SendMessage.\n',
        encoding="utf-8")
    transcript = next(projects.glob("*/session-packet.jsonl"))
    transcript.write_text(transcript.read_text().splitlines()[-1] + "\n", encoding="utf-8")

    packet = next(item for item in mr.build_report(
        scratch, claude_projects=projects, packet_paths=[packet_path]).post_final
        if item.label == "packet")
    assert packet.final_at == "2026-10-02T12:06:00+00:00"
    assert (packet.turns, packet.weighted_cost) == (1, 24.95)


def _stamped_packet_fixture(tmp_path):
    scratch, projects = _post_final_fixture(tmp_path)
    (scratch / "handoff-packet.txt").write_text(
        "2026-10-02 handoff\n"
        "12:06Z packet final: complete\n", encoding="utf-8")
    transcript = next(projects.glob("*/session-packet.jsonl"))
    transcript.write_text(transcript.read_text().splitlines()[-1] + "\n", encoding="utf-8")
    return scratch, projects


def test_post_final_write_report_discovers_scratch_packet(tmp_path, monkeypatch):
    scratch, projects = _stamped_packet_fixture(tmp_path)
    monkeypatch.setattr(spawn_ledger, "CLAUDE_PROJECTS_DIR", projects)

    out_path = tmp_path / "mix.md"
    mr.write_report(scratch, out_path)
    assert "packet: final=2026-10-02T12:06:00+00:00 turns=1" in out_path.read_text()


def test_post_final_cli_discovers_scratch_packet(tmp_path, capsys):
    scratch, projects = _stamped_packet_fixture(tmp_path)
    assert mr._main(["--scratch", str(scratch), "--claude-projects", str(projects)]) == 0
    assert "packet: final=2026-10-02T12:06:00+00:00 turns=1" in capsys.readouterr().out


def test_post_final_claude_turn_without_usage_is_unavailable(tmp_path):
    scratch, projects = _post_final_fixture(tmp_path)
    transcript = next(projects.glob("*/session-after.jsonl"))
    events = [json.loads(line) for line in transcript.read_text().splitlines()]
    events.append({"type": "assistant", "timestamp": "2026-10-02T12:05:04Z",
                   "message": {"id": "no-usage", "model": "claude-sonnet-5-5"}})
    transcript.write_text("\n".join(json.dumps(event) for event in events) + "\n",
                          encoding="utf-8")
    report = mr.build_report(scratch, claude_projects=projects)
    after = next(item for item in report.post_final if item.label == "after")
    assert after.turns == 3
    assert after.weighted_cost is None
    assert "after: final=2026-10-02T12:05:00+00:00 turns=3 usage unavailable" in mr.render_text(report)


def test_post_final_reads_omp_usage_and_distinguishes_unavailable_transcript(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    sessions = tmp_path / "sessions" / "2026-10-02"
    sessions.mkdir(parents=True)
    rows = []
    for label in ("omp", "unavailable"):
        rows.extend([
            ["2026-10-02T12:00:00Z", "launch", label, "omp", str(tmp_path),
             "workspace", "-", "1", "workspace", "-", "-", "-", "-"],
            ["2026-10-02T12:00:01Z", "watch", label, "omp", str(tmp_path),
             "-", f"session-{label}", "1", "scratch", "-", "-", "-", "-"],
            ["2026-10-02T12:05:00Z", "ack", label,
             "-", "-", "-", "-", "-", "-", "-", "next", "-", "-"],
        ])
    (scratch / "seat-lifecycle.tsv").write_text(
        "\n".join("\t".join(row) for row in rows) + "\n", encoding="utf-8")
    event = {"type": "message", "id": "outer", "timestamp": "2026-10-02T12:05:01Z",
             "message": {"role": "assistant", "model": "other-model",
                         "usage": {"input": 2, "cacheRead": 10, "cacheWrite": 4,
                                   "output": 3}}}
    (sessions / "2026-10-02T12-00-00Z_session-omp.jsonl").write_text(
        json.dumps(event) + "\n", encoding="utf-8")
    by_label = {item.label: item for item in mr.build_report(
        scratch, omp_sessions=sessions.parent).post_final}
    assert by_label["omp"].turns == 1
    assert by_label["omp"].cache_read_tokens == 10
    assert by_label["omp"].cache_creation_tokens == 4
    assert by_label["omp"].weighted_cost == 23.0
    assert by_label["unavailable"].turns is None
    assert "transcript unavailable" in mr.render_text(mr.build_report(
        scratch, omp_sessions=sessions.parent))


def _omp_post_final_with_events(tmp_path, events):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    sessions = tmp_path / "sessions" / "2026-10-02"
    sessions.mkdir(parents=True)
    rows = [
        ["2026-10-02T12:00:00Z", "launch", "omp", "omp", str(tmp_path),
         "workspace", "-", "1", "workspace", "-", "-", "-", "-"],
        ["2026-10-02T12:00:01Z", "watch", "omp", "omp", str(tmp_path),
         "-", "session-omp", "1", "scratch", "-", "-", "-", "-"],
        ["2026-10-02T12:05:00Z", "ack", "omp", "-", "-", "-", "-",
         "-", "-", "-", "next", "-", "-"],
    ]
    (scratch / "seat-lifecycle.tsv").write_text(
        "\n".join("\t".join(row) for row in rows) + "\n", encoding="utf-8")
    (sessions / "2026-10-02T12-00-00Z_session-omp.jsonl").write_text(
        "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")
    report = mr.build_report(scratch, omp_sessions=sessions.parent)
    return report.post_final[0], mr.render_text(report)


def test_post_final_omp_deduplicates_message_id_across_transcript_files(tmp_path):
    usage = {"input": 2, "cacheRead": 10, "cacheWrite": 4, "output": 3}
    shared = {"type": "message", "timestamp": "2026-10-02T12:05:01Z",
              "message": {"role": "assistant", "id": "shared", "usage": usage}}
    _omp_post_final_with_events(tmp_path, [shared])
    second_dir = tmp_path / "sessions" / "2026-10-03"
    second_dir.mkdir()
    updated = {**usage, "output": 6}
    second_dir.joinpath("2026-10-03T12-00-00Z_session-omp.jsonl").write_text(
        "\n".join(json.dumps(event) for event in [
            {"type": "message", "timestamp": "2026-10-02T12:05:02Z",
             "message": {"role": "assistant", "id": "shared", "usage": updated}},
            {"type": "message", "timestamp": "2026-10-02T12:05:03Z",
             "message": {"role": "assistant", "id": "unique", "usage": usage}},
        ]) + "\n", encoding="utf-8")
    item = mr.build_report(tmp_path / "scratch", omp_sessions=tmp_path / "sessions").post_final[0]
    assert (item.turns, item.input_tokens, item.cache_read_tokens,
            item.cache_creation_tokens, item.output_tokens, item.weighted_cost) == (
                2, 4, 20, 8, 9, 61.0)


def test_post_final_omp_numeric_and_nested_timestamps(tmp_path):
    usage = {"input": 2, "cacheRead": 10, "cacheWrite": 4, "output": 3}
    events = [
        {"type": "message", "timestamp": 1790942699,
         "message": {"role": "assistant", "id": "before", "usage": usage}},
        {"type": "message", "timestamp": 1790942701000,
         "message": {"role": "assistant", "id": "numeric", "usage": usage}},
        {"type": "message", "message": {"role": "assistant", "id": "nested",
                                    "timestamp": "2026-10-02T12:05:02Z", "usage": usage}},
    ]
    item, _ = _omp_post_final_with_events(tmp_path, events)
    assert (item.turns, item.input_tokens, item.cache_read_tokens,
            item.cache_creation_tokens, item.output_tokens, item.weighted_cost) == (
                2, 4, 20, 8, 6, 46.0)


def test_post_final_omp_incomplete_usage_is_unavailable(tmp_path):
    events = [{"type": "message", "timestamp": "2026-10-02T12:05:01Z",
               "message": {"role": "assistant", "id": "incomplete",
                           "usage": {"input": 2, "cacheRead": 10, "output": 3}}}]
    item, rendered = _omp_post_final_with_events(tmp_path, events)
    assert item.turns == 1
    assert item.weighted_cost is None
    assert item.cache_creation_tokens is None
    assert "omp: final=2026-10-02T12:05:00+00:00 turns=1 usage unavailable" in rendered


def test_post_final_omp_model_changes_weight_each_turn(tmp_path, monkeypatch):
    model_weights = {"openai-codex/gpt-5.6-sol": 2.0,
                     "xai-oauth/grok-4.6": 3.0}
    monkeypatch.setattr(mr, "MODEL_WEIGHTS", model_weights)
    usage = {"input": 2, "cacheRead": 10, "cacheWrite": 4, "output": 3}
    events = [
        {"type": "model_change", "model": "gpt-5.6-sol", "provider": "openai-codex"},
        {"type": "message", "timestamp": "2026-10-02T12:05:01Z",
         "message": {"role": "assistant", "id": "one", "usage": usage}},
        {"type": "model_change",
         "model": {"providerId": "xai-oauth", "modelId": "grok-4.6"}},
        {"type": "message", "timestamp": "2026-10-02T12:05:02Z",
         "message": {"role": "assistant", "id": "two", "usage": usage}},
    ]
    item, _ = _omp_post_final_with_events(tmp_path, events)
    assert (item.turns, item.weighted_cost) == (2, 115.0)


def test_post_final_uses_mix_report_token_weights(tmp_path):
    usage = {"input": 2, "cacheRead": 10, "cacheWrite": 4, "output": 3}
    events = [
        {"type": "message", "timestamp": "2026-10-02T12:05:01Z",
         "message": {"role": "assistant", "id": "weighted", "usage": usage}},
    ]

    item, _ = _omp_post_final_with_events(tmp_path, events)

    assert item.weighted_cost == 23.0, (
        "mix_report must retain its established input/cache/output weight values"
    )

def test_post_final_printed_lines_for_claude_and_second_family(tmp_path):
    scratch, projects = _post_final_fixture(tmp_path)
    claude = mr.render_text(mr.build_report(scratch, claude_projects=projects))
    assert (
        "after: final=2026-10-02T12:05:00+00:00 turns=2 "
        "input=13 cache-read=140 cache-creation=24 output=6 weighted-cost=87.00"
    ) in claude
    assert (
        "packet: final=2026-10-02T12:06:00+00:00 turns=1 "
        "input=1 cache-read=2 cache-creation=3 output=4 weighted-cost=24.95"
    ) in claude
    usage = {"input": 2, "cacheRead": 10, "cacheWrite": 4, "output": 3}
    omp_root = tmp_path / "second-family"
    omp_root.mkdir()
    _, rendered = _omp_post_final_with_events(omp_root, [{
        "type": "message", "timestamp": "2026-10-02T12:05:01Z",
        "message": {"role": "assistant", "id": "one", "usage": usage},
    }])
    assert (
        "omp: final=2026-10-02T12:05:00+00:00 turns=1 "
        "input=2 cache-read=10 cache-creation=4 output=3 weighted-cost=23.00"
    ) in rendered


def test_post_final_omp_packet_send_is_the_cutoff(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    sessions = tmp_path / "sessions" / "day"
    sessions.mkdir(parents=True)
    rows = [
        ["2026-10-02T12:00:00Z", "launch", "omp", "omp", str(tmp_path),
         "workspace", "-", "1", "workspace", "-", "-", "-", "-"],
        ["2026-10-02T12:00:01Z", "watch", "omp", "omp", str(tmp_path),
         "-", "session-omp", "1", "scratch", "-", "-", "-", "-"],
    ]
    (scratch / "seat-lifecycle.tsv").write_text(
        "\n".join("\t".join(row) for row in rows) + "\n", encoding="utf-8")
    packet = scratch / "handoff-omp.txt"
    usage = {"input": 2, "cacheRead": 10, "cacheWrite": 4, "output": 3}
    events = [
        {"type": "message", "timestamp": "2026-10-02T12:05:00Z",
         "message": {"role": "assistant", "id": "before", "usage": usage}},
        {"type": "message", "timestamp": "2026-10-02T12:06:00Z",
         "message": {"role": "assistant", "id": "send", "usage": usage, "content": [{
             "type": "toolCall", "name": "SendMessage",
             "arguments": {"message": f"packet final: {packet}"},
         }]}},
        {"type": "message", "timestamp": "2026-10-02T12:06:01Z",
         "message": {"role": "assistant", "id": "later", "usage": usage}},
    ]
    (sessions / "2026-10-02T12-00-00Z_session-omp.jsonl").write_text(
        "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")
    report = mr.build_report(scratch, omp_sessions=sessions.parent)
    item = report.post_final[0]
    assert item.final_at == "2026-10-02T12:06:00+00:00"
    assert (item.turns, item.input_tokens, item.output_tokens, item.weighted_cost) == (1, 2, 3, 23.0)
    assert (
        "omp: final=2026-10-02T12:06:00+00:00 turns=1 "
        "input=2 cache-read=10 cache-creation=4 output=3 weighted-cost=23.00"
    ) in mr.render_text(report)


def test_post_final_omp_utf8_clean_false_keeps_replacement_figures(tmp_path):
    usage = {"input": 2, "cacheRead": 10, "cacheWrite": 4, "output": 3}
    event = {"type": "message", "timestamp": "2026-10-02T12:05:01Z",
             "message": {"role": "assistant", "id": "kept", "usage": usage}}
    clean_root = tmp_path / "clean"
    clean_root.mkdir()
    clean, _ = _omp_post_final_with_events(clean_root, [event])
    dirty_root = tmp_path / "dirty"
    dirty_root.mkdir()
    _omp_post_final_with_events(dirty_root, [event])
    log = dirty_root / "sessions" / "2026-10-02" / "2026-10-02T12-00-00Z_session-omp.jsonl"
    log.write_bytes(bytes([0xFF, 0x0A]) + log.read_bytes())
    report = mr.build_report(dirty_root / "scratch", omp_sessions=dirty_root / "sessions")
    item = report.post_final[0]
    assert (item.turns, item.input_tokens, item.cache_read_tokens,
            item.cache_creation_tokens, item.output_tokens, item.weighted_cost) == (
                clean.turns, clean.input_tokens, clean.cache_read_tokens,
                clean.cache_creation_tokens, clean.output_tokens, clean.weighted_cost)
    assert item.turns == 1
    rendered = mr.render_text(report)
    assert (
        "omp: final=2026-10-02T12:05:00+00:00 turns=1 "
        "input=2 cache-read=10 cache-creation=4 output=3 weighted-cost=23.00"
    ) in rendered
    assert "transcript unavailable" not in rendered
    assert "turns=0" not in rendered


def test_post_final_omp_unconfigured_adapter_is_unavailable_not_zero(tmp_path, monkeypatch):
    usage = {"input": 2, "cacheRead": 10, "cacheWrite": 4, "output": 3}
    event = {"type": "message", "timestamp": "2026-10-02T12:05:01Z",
             "message": {"role": "assistant", "id": "counted", "usage": usage}}
    root = tmp_path / "seat"
    root.mkdir()
    configured, _ = _omp_post_final_with_events(root, [event])
    assert configured.turns == 1
    empty = tmp_path / "empty-config"
    empty.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(empty))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    report = mr.build_report(root / "scratch", omp_sessions=root / "sessions")
    item = report.post_final[0]
    assert item.turns is None
    assert item.weighted_cost is None
    rendered = mr.render_text(report)
    assert "omp: final=2026-10-02T12:05:00+00:00 transcript unavailable" in rendered
    assert "turns=0" not in rendered
    assert "turns=1" not in rendered


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read mode-000 files")
def test_post_final_omp_unreadable_log_is_unavailable_not_zero(tmp_path):
    usage = {"input": 2, "cacheRead": 10, "cacheWrite": 4, "output": 3}
    event = {"type": "message", "timestamp": "2026-10-02T12:05:01Z",
             "message": {"role": "assistant", "id": "counted", "usage": usage}}
    configured, _ = _omp_post_final_with_events(tmp_path, [event])
    assert configured.turns == 1
    log = tmp_path / "sessions" / "2026-10-02" / "2026-10-02T12-00-00Z_session-omp.jsonl"
    mode = log.stat().st_mode
    try:
        log.chmod(0)
        report = mr.build_report(tmp_path / "scratch", omp_sessions=tmp_path / "sessions")
        rendered = mr.render_text(report)
    finally:
        log.chmod(mode)
    item = report.post_final[0]
    assert item.label == "omp"
    assert item.turns is None
    assert item.weighted_cost is None
    assert "omp: final=2026-10-02T12:05:00+00:00 transcript unavailable" in rendered
    assert "turns=0" not in rendered


# ---------------------------------------------------------------------------
# Model weights resolve by the ordered-prefix rule (MIX-REPORT-DATED-MODEL-IDS1)
# ---------------------------------------------------------------------------


def _omp_weighted_cost(tmp_path, model):
    usage = {"input": 2, "cacheRead": 10, "cacheWrite": 4, "output": 3}
    events = [
        {"type": "model_change", "model": model},
        {"type": "message", "timestamp": "2026-10-02T12:05:01Z",
         "message": {"role": "assistant", "id": "turn", "usage": usage}},
    ]
    item, _ = _omp_post_final_with_events(tmp_path, events)
    return item.weighted_cost


@pytest.mark.parametrize("model", [
    "claude-fable-5",
    "claude-fable-5-2",
    "claude-fable-5-2-20261101",
    "claude-fable-5-1-20261101",
])
def test_dated_fable_id_weighs_the_same_as_its_bare_id(tmp_path, model):
    # 23.0 weighted tokens per turn at weight 1.0 (see the token-weights test).
    # claude-fable-5-2 (bare or dated) weighs as its own table key: 4.0, with the
    # 0.025 cache_read override, so the turn is 89.0 (2 + 10*0.025 + 4*1.25 + 3*5, times 4.0).
    expected = 89.0 if model.startswith("claude-fable-5-2") else 23.0 * 5.0
    assert _omp_weighted_cost(tmp_path, model) == expected, (
        f"{model} must weigh as its own family key ({expected}), not fall back to 1.0"
    )


def test_dated_id_resolves_to_the_longest_matching_prefix_not_the_first_table_entry(tmp_path):
    # "claude-opus-5" (2.57) precedes "claude-opus-5-5" (2.06) in the table; the
    # longer, more specific family must win whatever the table order.
    assert _omp_weighted_cost(tmp_path, "claude-opus-5-5-20261101") == pytest.approx(23.0 * 2.06), (
        "a dated claude-opus-5-5 id must weigh 2.06, not the shorter claude-opus-5 entry's 2.57"
    )
    assert mr.resolve_model_weight("claude-opus-5-5", mr.MODEL_WEIGHTS) == 2.06, (
        "the bare claude-opus-5-5 id must keep its own weight"
    )


@pytest.mark.parametrize(
    "model", ["claude-fable-50", "claude-fableish-5", "claude-mystery-5-20261101", "gpt-5"]
)
def test_unmatched_model_id_keeps_the_unknown_weight_and_is_not_folded(tmp_path, model):
    assert _omp_weighted_cost(tmp_path, model) == 23.0, (
        f"{model!r} matches no family and must weigh as unknown (1.0), never as another family"
    )


def test_resolve_model_weight_is_independent_of_table_order():
    forward = {"claude-opus-5": 2.57, "claude-opus-5-5": 2.06}
    reverse = dict(reversed(list(forward.items())))
    for table in (forward, reverse):
        assert mr.resolve_model_weight("claude-opus-5-5-20261101", table) == 2.06, (
            "the longest matching prefix must win in either table order"
        )
        assert mr.resolve_model_weight("claude-opus-5-1", table) == 2.57, (
            "an id with no longer key must resolve to the shorter family"
        )


def test_post_final_override_table_resolves_dated_ids_by_prefix(tmp_path, monkeypatch):
    monkeypatch.setattr(mr, "MODEL_WEIGHTS", {"openai-codex/gpt-5.6-sol": 2.0})
    assert _omp_weighted_cost(tmp_path, "openai-codex/gpt-5.6-sol-20261101") == 46.0, (
        "a dated id must resolve through an overridden MODEL_WEIGHTS table by prefix"
    )


def test_post_final_claude_transcript_dated_id_weighs_as_its_family(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    projects = tmp_path / "projects"
    slug = spawn_ledger._claude_project_slug(cwd)
    (projects / slug).mkdir(parents=True)
    rows = [
        ["2026-10-02T12:00:00Z", "launch", "seat", "claude", str(cwd),
         "workspace", "-", "1", "workspace", "-", "-", "-", "-"],
        ["2026-10-02T12:00:01Z", "watch", "seat", "claude", str(cwd),
         "-", "session-seat", "1", "scratch", "-", "-", "-", "-"],
        ["2026-10-02T12:05:00Z", "ack", "seat", "-", "-", "-", "-",
         "-", "-", "-", "next", "-", "-"],
    ]
    (scratch / "seat-lifecycle.tsv").write_text(
        "\n".join("\t".join(row) for row in rows) + "\n", encoding="utf-8")
    record = {"type": "assistant", "timestamp": "2026-10-02T12:05:01Z",
              "message": {"id": "turn", "model": "claude-fable-5-2-20261101",
                          "usage": {"input_tokens": 2, "cache_read_input_tokens": 10,
                                    "cache_creation_input_tokens": 4, "output_tokens": 3}}}
    (projects / slug / "session-seat.jsonl").write_text(
        json.dumps(record) + "\n", encoding="utf-8")

    item = mr.build_report(scratch, claude_projects=projects).post_final[0]

    assert item.weighted_cost == 89.0, (
        "a dated Claude transcript model id must weigh as its family"
    )
