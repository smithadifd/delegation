"""The one-plan floor: a person with a single provider plan gets a working pick
for every work kind, a label instead of a block, and no pacing output for pools
they do not have.

Every pick runs with stdin closed and a synthetic baseline under a temporary
configuration directory; api rows additionally read the fixture overlay.
No test reads or writes a real configuration directory.
"""

import io
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import importlib.util
import pytest

pytestmark = pytest.mark.usefixtures("registry_baseline")

LIB_DIR = Path(__file__).resolve().parents[1]
ROOT = LIB_DIR.parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pool_config_toolkit"
CLAUDE_ONLY = FIXTURES / "claude-only.json"
CODEX_ONLY = FIXTURES / "codex-only.json"
API_ONE = FIXTURES / "one-api-pool.json"
API_OVERLAY = FIXTURES / "one-api-pool-overlay.json"

REGISTRY_PY = LIB_DIR / "model_registry.py"
POOL_CONFIG_PY = LIB_DIR / "pool_config.py"
WORK_KIND_MODEL_PY = ROOT / "scripts" / "work_kind_model.py"
ROW_ASSURANCE_PY = ROOT / "scripts" / "row_assurance.py"
GUARD = ROOT / "scripts" / "model-selection.sh"

sys.path.insert(0, str(ROOT / "scripts" / "lanes"))
for _dir in (ROOT / "scripts", LIB_DIR):
    if str(_dir) not in sys.path:
        sys.path.append(str(_dir))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pool_config = load("pool_config_for_one_plan_floor", POOL_CONFIG_PY)
registry_module = load("model_registry_for_one_plan_floor", REGISTRY_PY)
work_kind_model = load("work_kind_model_for_one_plan_floor", WORK_KIND_MODEL_PY)

import anthropic_usage as au  # noqa: E402
import lane_pick  # noqa: E402
from ledger import open_ledger  # noqa: E402

OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"
SOL = "openai-codex/gpt-6.1-sol"

KINDS = (
    "orchestration", "hard_build", "mechanical_build", "docs",
    "review", "second_review", "lint", "research",
)
OPUS_KINDS = ("orchestration", "hard_build")
OTHER_POOLS = ("openai-codex", "xai-grok", "google-antigravity")


# ---- the pick -----------------------------------------------------------------------


def pick(monkeypatch, capsys, tmp_path, config, work_kind, harness, overlay=None):
    """work_kind_model.main against a pool configuration file and a registry
    overlay path, with stdin closed. Without an overlay only the temporary
    baseline runs. Returns (exit code, stdout, stderr)."""
    registry = load("model_registry_for_one_plan_pick", REGISTRY_PY)
    overlay_path = overlay if overlay is not None else tmp_path / "absent" / "model-registry.json"
    monkeypatch.setattr(registry, "model_registry_override_path", lambda: overlay_path)
    monkeypatch.setattr(work_kind_model, "_load_registry_module", lambda: registry)
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stdin", closed)
    code = work_kind_model.main(
        ["--config", str(config), "--work-kind", work_kind, "--harness", harness]
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def quota_line(model_id, work_kind, harness):
    return (
        f"{model_id}\tpool-config work_kind={work_kind} rank=1/1 harness={harness} "
        "config=override skipped=- policy=pace\n"
    )


def api_line(model_id, work_kind, rank, skipped, price, ceiling=20):
    return (
        f"{model_id}\tpool-config work_kind={work_kind} rank={rank} harness=claude "
        f"config=override skipped={skipped} policy=none billing=api price={price} "
        f"ceiling={ceiling}\n"
    )


def api_variant(tmp_path, edit):
    """A copy of the api fixture with `edit(document)` applied."""
    document = json.loads(API_ONE.read_text(encoding="utf-8"))
    edit(document)
    path = tmp_path / "api-variant.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def set_ceiling(value):
    def edit(document):
        document["pools"][0]["ceiling"] = value
    return edit


def price_tie(document):
    for model in document["models"]:
        model["price"]["usd_per_mtok"] = 6
    hard_build = next(kind for kind in document["work_kinds"] if kind["id"] == "hard_build")
    hard_build["models"] = [SONNET, OPUS]


# ---- A. the one-plan pick: every single-pool shape x every work kind -----------------


@pytest.mark.parametrize("kind", KINDS)
def test_claude_only_picks_every_work_kind(monkeypatch, capsys, tmp_path, kind):
    code, out, err = pick(monkeypatch, capsys, tmp_path, CLAUDE_ONLY, kind, "claude")
    expected = OPUS if kind in OPUS_KINDS else SONNET
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out == quota_line(expected, kind, "claude"), out
    assert err == "", err


@pytest.mark.parametrize("kind", KINDS)
def test_codex_only_picks_every_work_kind(monkeypatch, capsys, tmp_path, kind):
    code, out, err = pick(monkeypatch, capsys, tmp_path, CODEX_ONLY, kind, "omp")
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out == quota_line(SOL, kind, "omp"), out
    assert err == "", err


@pytest.mark.parametrize("kind", KINDS)
def test_one_api_pool_picks_every_work_kind(monkeypatch, capsys, tmp_path, kind):
    code, out, err = pick(
        monkeypatch, capsys, tmp_path, API_ONE, kind, "claude", overlay=API_OVERLAY
    )
    if kind == "hard_build":
        expected = api_line(SONNET, kind, "2/2", OPUS, 6)
    elif kind == "orchestration":
        expected = api_line(OPUS, kind, "1/1", "-", 15)
    else:
        expected = api_line(SONNET, kind, "1/1", "-", 6)
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out == expected, out
    assert err == "", err


def test_cheapest_qualified_model_wins_in_the_api_pool(monkeypatch, capsys, tmp_path):
    code, out, err = pick(
        monkeypatch, capsys, tmp_path, API_ONE, "hard_build", "claude", overlay=API_OVERLAY
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out == api_line(SONNET, "hard_build", "2/2", OPUS, 6), (
        f"opus is declared first at 15 and sonnet second at 6, both qualified: {out!r}"
    )


@pytest.mark.parametrize(
    "config, model, harness, named",
    [
        (CLAUDE_ONLY, "review", "omp", "claude-sonnet-5-5"),
        (CODEX_ONLY, "docs", "claude", "openai-codex/gpt-6.1-sol"),
    ],
    ids=["claude-only-on-omp", "codex-only-on-claude"],
)
def test_a_harness_that_cannot_drive_the_one_pool_refuses_by_name_without_a_prompt(
    monkeypatch, capsys, tmp_path, config, model, harness, named
):
    code, out, err = pick(monkeypatch, capsys, tmp_path, config, model, harness)
    assert code == work_kind_model.EXIT_NO_DRIVABLE_MODEL, f"{code} {out!r} {err!r}"
    assert out == "", "nothing may be chosen"
    assert err.count("\n") == 1, f"one stderr line, no second: {err!r}"
    assert f"{harness} harness can drive" in err and named in err, err


def test_success_writes_nothing_to_stderr(monkeypatch, capsys, tmp_path):
    code, out, err = pick(monkeypatch, capsys, tmp_path, CLAUDE_ONLY, "lint", "claude")
    assert code == 0, f"{code} {out!r} {err!r}"
    assert err == "", f"a lone eligible model is the plan, not a fallback to announce: {err!r}"
    assert out.count("\n") == 1 and out.endswith("\n"), out


def test_the_one_pool_config_loads_under_rules_3_and_4():
    cases = [
        (CLAUDE_ONLY, "claude", 4),
        (CODEX_ONLY, "openai-codex", 4),
        (API_ONE, "work-api", 5),
    ]
    for fixture, pool_id, disabled in cases:
        config = pool_config.load_pool_config(fixture, model_selection_guard=GUARD)
        assert len(config.disabled_pools) == disabled, (fixture.name, config.disabled_pools)
        assert pool_id not in config.disabled_pools, fixture.name
        for kind in config.work_kinds:
            eligible = pool_config.resolve_eligible_models(config, kind.id)
            assert eligible, f"{fixture.name} {kind.id} resolves to nothing"
            pools = {config.models_by_id[model_id].pool for model_id in eligible}
            assert pools == {pool_id}, f"{fixture.name} {kind.id} reaches {sorted(pools)}"


# ---- A5-A6. no pacing output for a pool the person does not have ---------------------

NOW = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)


def claude_reading():
    return au.UsageReading(status="ok", checked_at="2026-10-19T12:00:00Z", raw={
        "five_hour": {"utilization": 10.0, "resets_at": "2026-10-19T14:00:00Z"},
        "seven_day": {"utilization": 10.0, "resets_at": "2026-10-24T12:00:00Z"},
        "limits": [],
    })


CODEX_USAGE = (
    "Usage · fetched 2s ago\n"
    "Openai Codex — 1 account\n"
    "  7 days  20.0% used · resets in 3d\n"
)


class Readers:
    """The two meter readers, counting the calls the pick makes to each."""

    def __init__(self, omp_text=None, claude=None):
        self.omp_text = omp_text
        self.claude = claude
        self.claude_calls = 0
        self.omp_calls = 0

    def read_claude(self):
        self.claude_calls += 1
        if self.claude is None:
            raise RuntimeError("keychain unavailable")
        return self.claude

    def read_omp(self):
        self.omp_calls += 1
        return lane_pick.meter_board.OmpUsageSample(text=self.omp_text, checked_at=None)


def empty_ledger_env(tmp_path):
    db = tmp_path / "state" / "ledger.db"
    db.parent.mkdir()
    open_ledger(db).close()
    return {"LEDGER_DB": str(db)}


def lane_record(tmp_path, readers, config, *, kind, model, work_kind):
    return lane_pick.build_record(
        scratch_id="EO41", kind=kind, round_="1", model=model, source="work-kind",
        work_kind=work_kind, pool_config=str(config), env=empty_ledger_env(tmp_path),
        now=NOW, anthropic_reader=readers.read_claude, omp_usage_reader=readers.read_omp,
    )


def claude_only_record(tmp_path):
    readers = Readers(claude=claude_reading())
    record = lane_record(
        tmp_path, readers, CLAUDE_ONLY, kind="review", model=SONNET, work_kind="review"
    )
    return record, readers


def test_claude_only_pick_line_samples_the_claude_meter_only(tmp_path):
    record, readers = claude_only_record(tmp_path)
    assert record["pool"] == "claude"
    assert set(record["readings"]) == {"claude"}, record["readings"]
    assert readers.omp_calls == 0, "omp usage was run for an install with no omp pool"
    assert readers.claude_calls == 1
    assert "pool claude reading" in record["line"] and "guidance none in force" in record["line"]
    for other in OTHER_POOLS:
        assert other not in record["line"], record["line"]


def test_codex_only_pick_line_never_samples_the_claude_meter(tmp_path):
    readers = Readers(omp_text=CODEX_USAGE)
    record = lane_record(
        tmp_path, readers, CODEX_ONLY, kind="build", model=SOL, work_kind="hard_build"
    )
    assert record["pool"] == "openai-codex"
    assert set(record["readings"]) == {"openai-codex"}, record["readings"]
    assert "claude" not in record["readings"]
    assert readers.claude_calls == 0, "the Claude meter was read for an install with no Claude pool"
    assert readers.omp_calls == 1


def test_guidance_none_in_force_is_said_so(tmp_path):
    record, _readers = claude_only_record(tmp_path)
    assert record["guidance"] == {"status": "ok", "detail": None, "items": []}
    assert lane_pick.guidance_text(record) == "none in force"


def test_pick_line_is_one_line_naming_the_one_pool(tmp_path):
    record, _readers = claude_only_record(tmp_path)
    line = lane_pick.pick_line(record)
    assert line.startswith(f"LANE_PICK=model {SONNET} (resolved from work kind)"), line
    assert "\n" not in line
    assert "pool claude reading" in line
    for other in OTHER_POOLS:
        assert other not in line, line


# ---- B. the single-family label on the merge-bound review ----------------------------


def assurance(config_path, work_kind, builder):
    config = pool_config.load_pool_config(config_path, model_selection_guard=GUARD)
    shipped = pool_config.load_pool_config(None, model_selection_guard=GUARD)
    return pool_config.row_assurance(
        config, shipped, work_kind, builder, model_selection_guard=GUARD
    )


def test_claude_only_review_is_labelled_reduced_naming_the_family():
    reason = "no review model outside the anthropic family can run"
    for work_kind, builder in (("review", SONNET), ("hard_build", OPUS)):
        result = assurance(CLAUDE_ONLY, work_kind, builder)
        assert result.reduced is True, f"{work_kind}: {result!r}"
        assert result.reasons == (reason,), f"{work_kind}: {result!r}"
        assert result.reason == reason


def test_codex_only_review_is_labelled_reduced_naming_openai():
    result = assurance(CODEX_ONLY, "review", SOL)
    assert result.reduced is True, result
    assert result.reasons == ("no review model outside the openai family can run",), result


def test_one_api_pool_review_is_labelled_reduced():
    result = assurance(API_ONE, "review", OPUS)
    assert result.reduced is True, result
    assert result.reasons == ("no review model outside the anthropic family can run",), (
        f"the api fixture restates the shipped review order minus the other pools, "
        f"which is not a promotion: {result!r}"
    )


def test_two_families_are_full_assurance():
    config = pool_config.load_pool_config(None, model_selection_guard=GUARD)
    result = pool_config.row_assurance(
        config, config, "hard_build", OPUS, model_selection_guard=GUARD
    )
    assert result.reduced is False, result
    assert result.reasons == (), result


def test_label_cli_exits_zero_on_one_family():
    run = subprocess.run(
        [sys.executable, str(ROW_ASSURANCE_PY), "--work-kind", "review", "--builder", SONNET,
         "--config", str(CLAUDE_ONLY)],
        capture_output=True, text=True, stdin=subprocess.DEVNULL,
    )
    assert run.returncode == 0, f"the label must never block: {run.returncode} {run.stderr!r}"
    assert run.stdout == (
        "reduced-assurance: no review model outside the anthropic family can run\n"
    ), run.stdout


# ---- C. the api shape of one plan: the override pair ---------------------------------


def test_one_api_pool_without_the_registry_overlay_refuses_naming_billing(
    monkeypatch, capsys, tmp_path
):
    code, out, err = pick(monkeypatch, capsys, tmp_path, API_ONE, "review", "claude")
    assert code == work_kind_model.EXIT_CONFIG_INVALID, f"{code} {out!r} {err!r}"
    assert out == ""
    assert err == (
        "model registry: record 'claude-opus-5-5': billing 'quota' contradicts "
        "the pool 'work-api', which is 'api'\n"
    ), err


def test_a_price_tie_keeps_the_declared_order(monkeypatch, capsys, tmp_path):
    config = api_variant(tmp_path, price_tie)
    code, out, err = pick(
        monkeypatch, capsys, tmp_path, config, "hard_build", "claude", overlay=API_OVERLAY
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out == api_line(SONNET, "hard_build", "1/2", "-", 6), (
        f"both cost 6 and sonnet is declared first: {out!r}"
    )


def test_the_cheapest_model_wins_over_a_dearer_one_declared_first(
    monkeypatch, capsys, tmp_path
):
    code, out, err = pick(
        monkeypatch, capsys, tmp_path, API_ONE, "hard_build", "claude", overlay=API_OVERLAY
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out == api_line(SONNET, "hard_build", "2/2", OPUS, 6), out
    config = pool_config.load_pool_config(API_ONE, model_selection_guard=GUARD)
    ranked = pool_config.cheapest_within_ceiling(config, "work-api", (OPUS, SONNET))
    assert ranked == (SONNET, OPUS), f"cheapest first, whatever the declared order: {ranked}"


def test_a_model_over_the_ceiling_is_passed_over_and_the_pool_refused_by_name(
    monkeypatch, capsys, tmp_path
):
    config = api_variant(tmp_path, set_ceiling(10))
    code, out, err = pick(
        monkeypatch, capsys, tmp_path, config, "orchestration", "claude", overlay=API_OVERLAY
    )
    assert code == work_kind_model.EXIT_NO_DRIVABLE_MODEL, f"{code} {out!r} {err!r}"
    assert out == "", "nothing is chosen over the ceiling"
    assert "work-api" in err and "ceiling 10" in err, err


def test_a_price_equal_to_the_ceiling_qualifies(monkeypatch, capsys, tmp_path):
    config = api_variant(tmp_path, set_ceiling(15))
    code, out, err = pick(
        monkeypatch, capsys, tmp_path, config, "orchestration", "claude", overlay=API_OVERLAY
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out == api_line(OPUS, "orchestration", "1/1", "-", 15, ceiling=15), out


def test_api_shape_reports_policy_none(monkeypatch, capsys, tmp_path):
    code, out, err = pick(
        monkeypatch, capsys, tmp_path, API_ONE, "review", "claude", overlay=API_OVERLAY
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert " policy=none " in out, out
    assert "windows" not in out + err, "an api pool has no quota window to report"


def test_the_api_fixture_pair_loads_and_validates_together():
    config = pool_config.load_pool_config(API_ONE, model_selection_guard=GUARD)
    job_ids, model_pools = registry_module.job_ids_and_pools(config)
    merged = registry_module.load_model_registry(
        API_OVERLAY, job_ids=job_ids, model_pools=model_pools
    )
    assert merged.records_by_id[OPUS].billing == "api"
    assert merged.records_by_id[SONNET].billing == "api"
    assert merged.records_by_id[SONNET].jobs["hard_build"].status == "qualified"

    shipped_config = pool_config.load_pool_config(None, model_selection_guard=GUARD)
    shipped_jobs, shipped_pools = registry_module.job_ids_and_pools(shipped_config)
    shipped = registry_module.load_model_registry(
        None, job_ids=shipped_jobs, model_pools=shipped_pools
    )
    assert len(merged.records) == len(shipped.records), "an overlay record replaces, never adds"
    others = [record.id for record in shipped.records if record.id not in (OPUS, SONNET)]
    assert len(others) == len(shipped.records) - 2
    for model_id in others:
        assert merged.records_by_id[model_id] == shipped.records_by_id[model_id], model_id


