"""The reduced-assurance label of `skills/_lib/pool_config.py` judged
through the toolkit's `scripts/model-selection.sh` and `scripts/work_kind_model.py`.

These cases pass the toolkit's model-selection guard to `row_assurance` (it
decides whether a review model can run) or run the toolkit's lanes CLI, so they
stay with the toolkit; the label cases that need only pool_config.py are in
test_pool_config_assurance.py, which travels with it. The cases that run
`scripts/row_assurance.py` itself are in test_row_assurance_cli_toolkit.py,
because that script is not lanes code.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("pool_environment")

LIB_DIR = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pool_config_assurance", LIB_DIR / "pool_config.py")
pool_config = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pool_config
spec.loader.exec_module(pool_config)

ROOT = LIB_DIR.parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pool_config_toolkit"
WORK_KIND_MODEL = ROOT / "scripts" / "work_kind_model.py"
GUARD = ROOT / "scripts" / "model-selection.sh"
BUILDER = "claude-opus-5-5"


def _label(fixture, work_kind="hard_build", builder=BUILDER, unavailable=()):
    config = pool_config.load_pool_config(FIXTURES / fixture if fixture else None, model_selection_guard=GUARD)
    shipped = pool_config.load_pool_config(None, model_selection_guard=GUARD)
    return pool_config.row_assurance(config, shipped, work_kind, builder, tuple(unavailable), model_selection_guard=GUARD)


def test_claude_only_config_labels_the_row():
    result = _label("claude-only.json")
    assert result.reduced, "a Claude-only configuration left no cross-family review, but the row was not labelled"
    assert "anthropic" in result.reason


def test_claude_only_config_still_proceeds(registry_baseline):
    config = pool_config.load_pool_config(FIXTURES / "claude-only.json", model_selection_guard=GUARD)
    assert pool_config.resolve_eligible_models(config, "hard_build") == (BUILDER,), (
        "the labelled row must still resolve a builder"
    )
    run = subprocess.run(
        [sys.executable, str(WORK_KIND_MODEL), "--work-kind", "hard_build", "--harness", "claude",
         "--config", str(FIXTURES / "claude-only.json")],
        capture_output=True, text=True,
    )
    assert run.returncode == 0 and run.stdout.startswith(BUILDER), run.stderr


def test_two_family_config_does_not_label():
    for fixture in (None, "override.json"):
        result = _label(fixture)
        assert not result.reduced, f"{fixture or 'shipped defaults'} has a second family but was labelled: {result.reason}"


def test_exhausted_second_family_labels_the_row():
    result = _label(None, unavailable=("openai-codex", "xai-grok"))
    assert result.reduced, "every outside-family pool was unavailable, but the row was not labelled"


def test_unknown_builder_labels_the_row_with_its_name():
    result = _label(None, builder="mystery-model")
    assert result.reduced, "an unknown builder family was treated as having an outside reviewer"
    assert "mystery-model" in result.reason and "unknown" in result.reason


def test_unknown_builder_control_character_refuses_by_name_on_one_line():
    # The family comes from the engine, which takes no model id with a control
    # character: the row refuses by name rather than printing a split label.
    with pytest.raises(pool_config.PoolConfigError) as caught:
        _label(None, builder="mystery-\nbuilder")
    message = str(caught.value)
    assert "lane_engine_request_invalid" in message, message
    assert len(message.splitlines()) == 1, f"the refusal split across lines: {message!r}"


def test_promoting_grok_labels_only_the_promoted_work_kind():
    promoted = _label("promote-grok.json", "hard_build")
    assert promoted.reduced and "xai-oauth/grok-4.6" in promoted.reason, (
        "ranking grok above the shipped hard_build order must label hard_build"
    )
    for kind in ("orchestration", "mechanical_build", "docs", "review", "second_review", "lint", "research"):
        other = _label("promote-grok.json", kind)
        assert not other.reduced, f"{kind} was labelled by an override that only names hard_build: {other.reason}"


def test_promoted_model_id_keeps_the_reason_on_one_line(tmp_path):
    model_id = "xai-oauth/grok-\n4.6"
    config = _config_with(tmp_path, {
        "version": 1,
        "models": [{"id": model_id, "pool": "xai-grok"}],
        "work_kinds": [{"id": "hard_build", "models": [model_id, BUILDER]}],
    })
    result = pool_config.row_assurance(config, pool_config.load_pool_config(None, model_selection_guard=GUARD), "hard_build", BUILDER, model_selection_guard=GUARD)
    assert result.reduced
    assert len(result.reason.splitlines()) == 1, f"promoted model id split the reason: {result.reason!r}"
    assert "grok- 4.6" in result.reason


def test_demoting_or_disabling_is_not_a_promotion():
    assert not _label("override.json", "hard_build").reduced
    assert _label("override.json", "docs").reduced


def test_single_remaining_model_above_shipped_head_is_promoted(tmp_path):
    config = _config_with(tmp_path, {
        "version": 1,
        "work_kinds": [{"id": "hard_build", "models": ["openai-codex/gpt-5.6-sol"]}],
    })
    result = pool_config.row_assurance(config, pool_config.load_pool_config(None, model_selection_guard=GUARD), "hard_build", BUILDER, model_selection_guard=GUARD)
    assert result.reduced and "openai-codex/gpt-5.6-sol ranked above" in result.reason, (
        f"dropping the shipped head failed to label the promoted model: {result!r}"
    )


def test_omitting_middle_shipped_model_promotes_later_model(tmp_path):
    config = _config_with(tmp_path, {
        "version": 1,
        "work_kinds": [{"id": "mechanical_build", "models": [
            "xai-oauth/grok-4.7", "claude-sonnet-5-5",
        ]}],
    })
    result = pool_config.row_assurance(config, pool_config.load_pool_config(None, model_selection_guard=GUARD), "mechanical_build", BUILDER, model_selection_guard=GUARD)
    assert result.reduced and "claude-sonnet-5-5 ranked above" in result.reason, (
        f"omitting the middle shipped model failed to label the promoted model: {result!r}"
    )


def test_new_model_appended_after_all_shipped_models_is_not_promoted(tmp_path):
    config = _config_with(tmp_path, {
        "version": 1,
        "models": [{"id": "openai-codex/gpt-5.6-extra", "pool": "openai-codex"}],
        "work_kinds": [{"id": "hard_build", "models": [
            "claude-opus-5-5", "openai-codex/gpt-6.1-sol", "openai-codex/gpt-5.6-extra",
        ]}],
    })
    result = pool_config.row_assurance(config, pool_config.load_pool_config(None, model_selection_guard=GUARD), "hard_build", BUILDER, model_selection_guard=GUARD)
    assert not result.reduced, f"an appended model was treated as promoted: {result!r}"


def test_disjoint_user_order_is_promoted(tmp_path):
    config = _config_with(tmp_path, {
        "version": 1,
        "pools": [{"id": "x", "tier": "primary", "billing": "quota", "windows": ["unmetered"]}],
        "models": [{"id": "x/foo", "pool": "x"}, {"id": "x/bar", "pool": "x"}],
        "work_kinds": [{"id": "hard_build", "models": ["x/foo", "x/bar"]}],
    })
    result = pool_config.row_assurance(config, pool_config.load_pool_config(None, model_selection_guard=GUARD), "hard_build", BUILDER, model_selection_guard=GUARD)
    assert result.reduced and "x/foo" in result.reason, (
        f"a user order with no shipped models failed to label its new head: {result!r}"
    )


def test_bare_gpt_id_is_the_same_family_as_its_prefixed_form():
    config = pool_config.load_pool_config(FIXTURES / "codex-only.json", model_selection_guard=GUARD)
    shipped = pool_config.load_pool_config(None, model_selection_guard=GUARD)
    for builder in ("gpt-5.6-sol", "openai-codex/gpt-5.6-sol"):
        result = pool_config.row_assurance(config, shipped, "review", builder, model_selection_guard=GUARD)
        assert any("outside" in reason for reason in result.reasons), (
            f"{builder} builds, and only an openai reviewer remains, but the row was not labelled"
        )


@pytest.mark.parametrize(
    "builder",
    [
        "Claude-Opus-5-5",
        "anthropic.claude-opus-5-5",
        "bedrock/anthropic.claude-opus-5-5",
        "us.anthropic.claude-opus-5-5",
        "mystery-model",
    ],
)
def test_builder_name_does_not_get_false_full_assurance(builder):
    result = _label("claude-only.json", builder=builder)
    assert result.reduced, f"{builder} received full assurance from Claude-only review"


def _config_with(tmp_path, document):
    path = tmp_path / "user.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return pool_config.load_pool_config(path, model_selection_guard=GUARD)


def _review_only(models):
    return [
        {"id": "review", "models": models},
        {"id": "second_review", "models": models},
    ]


def test_unselected_or_undrivable_outside_reviewer_does_not_count(tmp_path):
    config = _config_with(tmp_path, {
        "version": 1,
        "models": [{"id": "gpt-5.6-sol", "pool": "openai-codex"}],
        "work_kinds": _review_only(["claude-sonnet-5-5", "gpt-5.6-sol", "openai-codex/gpt-5.6-sol"]),
    })
    result = pool_config.row_assurance(config, pool_config.load_pool_config(None, model_selection_guard=GUARD), "review", BUILDER, model_selection_guard=GUARD)
    assert result.reduced and "no review model outside" in result.reason, (
        f"an unselected outside reviewer was counted: {result!r}"
    )


def test_undrivable_outside_reviewer_does_not_count(tmp_path):
    config = _config_with(tmp_path, {
        "version": 1,
        "models": [{"id": "gpt-5.6-sol", "pool": "openai-codex"}],
        "work_kinds": _review_only(["gpt-5.6-sol", "claude-sonnet-5-5"]),
    })
    result = pool_config.row_assurance(config, pool_config.load_pool_config(None, model_selection_guard=GUARD), "review", BUILDER, model_selection_guard=GUARD)
    assert result.reduced and "no review model outside" in result.reason, (
        f"an undrivable outside reviewer was counted: {result!r}"
    )


def test_dispatch_refused_gemini_pro_does_not_count(tmp_path):
    pro = "google-antigravity/gemini-3.1-pro"
    config = _config_with(tmp_path, {
        "version": 1,
        "models": [{"id": pro, "pool": "google-antigravity-gemini"}],
        "work_kinds": _review_only([pro, "claude-sonnet-5-5"]),
        "disabled_pools": ["openai-codex", "xai-grok", "google-antigravity-shared"],
    })
    result = pool_config.row_assurance(config, pool_config.load_pool_config(None, model_selection_guard=GUARD), "review", BUILDER, model_selection_guard=GUARD)
    assert result.reduced and "no review model outside" in result.reason, (
        f"a dispatch-refused Gemini Pro reviewer was counted: {result!r}"
    )


@pytest.mark.parametrize("served,pool", [
    ("google-antigravity/claude-opus-5-5", "google-antigravity-gemini"),
])
def test_hosted_claude_is_not_an_outside_reviewer(tmp_path, served, pool):
    config = _config_with(tmp_path, {
        "version": 1,
        "models": [{"id": served, "pool": pool}],
        "work_kinds": _review_only([served, "claude-sonnet-5-5"]),
        "disabled_pools": ["openai-codex", "xai-grok", "google-antigravity-shared"],
    })
    shipped = pool_config.load_pool_config(None, model_selection_guard=GUARD)
    result = pool_config.row_assurance(config, shipped, "review", BUILDER, model_selection_guard=GUARD)
    assert any("outside" in reason for reason in result.reasons), (
        "Claude served through another provider was counted as an outside family"
    )


def test_glm_is_its_own_family_not_the_gateways(tmp_path):
    glm = "gateway/glm-5.3-flash"
    config = _config_with(tmp_path, {
        "version": 1,
        "pools": [{"id": "gateway", "tier": "secondary", "billing": "quota", "windows": ["7d"]}],
        "models": [{"id": glm, "pool": "gateway"}],
        "work_kinds": _review_only([glm, "claude-sonnet-5-5"]),
        "disabled_pools": ["openai-codex", "xai-grok", "google-antigravity-gemini", "google-antigravity-shared"],
    })
    shipped = pool_config.load_pool_config(None, model_selection_guard=GUARD)
    result = pool_config.row_assurance(config, shipped, "review", BUILDER, model_selection_guard=GUARD)
    assert not any("outside" in reason for reason in result.reasons), (
        "a glm reviewer is outside an anthropic builder's family, but was not counted"
    )


def test_unknown_model_name_never_counts_as_an_outside_family(tmp_path):
    config = _config_with(tmp_path, {
        "version": 1,
        "pools": [{"id": "local-ollama", "tier": "secondary", "billing": "quota", "windows": ["unmetered"]}],
        "models": [{"id": "qwen3.5:32b", "pool": "local-ollama"}],
        "work_kinds": _review_only(["qwen3.5:32b", "claude-sonnet-5-5"]),
        "disabled_pools": ["openai-codex", "xai-grok", "google-antigravity-gemini", "google-antigravity-shared"],
    })
    shipped = pool_config.load_pool_config(None, model_selection_guard=GUARD)
    result = pool_config.row_assurance(config, shipped, "review", BUILDER, model_selection_guard=GUARD)
    assert any("outside" in reason for reason in result.reasons), (
        "an unrecognised model name was counted as an outside family"
    )


def test_runnable_unknown_family_reviewer_alone_does_not_count(tmp_path):
    unknown = "local/omega-1"
    config = _config_with(tmp_path, {
        "version": 1,
        "pools": [{"id": "local", "tier": "primary", "billing": "quota", "windows": ["unmetered"]}],
        "models": [{"id": unknown, "pool": "local"}],
        "work_kinds": _review_only([unknown]),
        "disabled_pools": ["openai-codex", "xai-grok", "google-antigravity-gemini", "google-antigravity-shared"],
    })
    result = pool_config.row_assurance(config, pool_config.load_pool_config(None, model_selection_guard=GUARD), "review", BUILDER, model_selection_guard=GUARD)
    assert result.reduced and "no review model outside" in result.reason, (
        f"a runnable unknown-family reviewer was counted: {result!r}"
    )
