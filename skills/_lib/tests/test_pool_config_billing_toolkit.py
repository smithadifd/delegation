"""The API-shape pick in `scripts/work_kind_model.py` over the provider
billing shape of `skills/_lib/pool_config.py`.

These cases load the toolkit's work_kind_model.py, so they stay with the
toolkit; the billing-shape cases that need only pool_config.py are in
test_pool_config_billing.py, which travels with it.

Every document here is a scratch copy written under `tmp_path`; nothing
reads a per-user override file. Stdlib + pytest only. Offline by
construction.
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("pool_environment")


LIB_DIR = Path(__file__).resolve().parents[1]
GUARD = LIB_DIR.parents[1] / "scripts" / "model-selection.sh"
ROOT = LIB_DIR.parents[1]
WORK_KIND_MODEL = ROOT / "scripts" / "work_kind_model.py"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


wkm = _load("work_kind_model_billing_under_test", WORK_KIND_MODEL)
# work_kind_model runs against its own load of pool_config; its pick takes that
# module, so the pick tests build their configs with it.
wkm_pool_config = wkm._load_pool_config_module()


def price(amount, as_of="2026-10-21"):
    return {"usd_per_mtok": amount, "as_of": as_of}


def api_document():
    """One quota pool and one api pool (ceiling 10). Declared prices in the
    api pool: pricey 8, mid 5, cheap 3 — the declared order is NOT the price
    order, so a pick that takes the first model is distinguishable."""
    return {
        "version": 1,
        "pools": [
            {"id": "home", "tier": "primary", "billing": "quota", "windows": ["7d"]},
            {"id": "work-api", "tier": "primary", "billing": "api", "ceiling": 10},
        ],
        "models": [
            {"id": "claude-home", "pool": "home"},
            {"id": "claude-pricey", "pool": "work-api", "price": price(8)},
            {"id": "claude-mid", "pool": "work-api", "price": price(5)},
            {"id": "claude-cheap", "pool": "work-api", "price": price(3)},
        ],
        "work_kinds": [
            {"id": "api_job", "models": ["claude-pricey", "claude-mid", "claude-cheap"]},
            {"id": "quota_job", "models": ["claude-home", "claude-cheap"]},
            {"id": "mixed_job", "models": ["claude-pricey", "claude-home", "claude-cheap"]},
        ],
    }


def write_json(path, document):
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def pick(tmp_path, document, work_kind, harness="claude"):
    defaults = write_json(tmp_path / "defaults.json", document)
    config = wkm_pool_config.load_pool_config(None, defaults_path=defaults, model_selection_guard=GUARD)
    eligible = wkm_pool_config.resolve_eligible_models(config, work_kind)
    return wkm.pick_model(wkm_pool_config, config, eligible, harness)


def run_cli(*args, env=None):
    return subprocess.run(
        [sys.executable, "-I", str(WORK_KIND_MODEL), *args],
        capture_output=True,
        text=True,
        env=env,
    )


def test_integer_price_past_2_53_cannot_tie_a_ceiling_at_2_53(tmp_path):
    # 2**53 + 1 and 2**53 are the same float, so a price one over the ceiling
    # would qualify. The config refuses the price by name instead of rounding.
    document = api_document()
    document["pools"][1]["ceiling"] = 2**53
    document["work_kinds"][0]["models"] = ["claude-pricey"]
    document["models"][1]["price"] = price(2**53 + 1)
    # The pick loads its own copy of pool_config, so its error class is that copy's.
    try:
        picked = pick(tmp_path, document, "api_job")
    except wkm_pool_config.PoolConfigError as exc:
        message = str(exc)
    else:
        raise AssertionError(
            f"a price of 2**53 + 1 over a ceiling of 2**53 was accepted and the pick returned {picked!r}"
        )
    assert "price.usd_per_mtok must be a non-negative number no larger than" in message, (
        f"a price of 2**53 + 1 over a ceiling of 2**53 must be refused by name, got {message!r}"
    )
    assert "'claude-pricey'" in message, message


def test_integer_price_and_ceiling_at_2_53_are_accepted_exactly(tmp_path):
    document = api_document()
    document["pools"][1]["ceiling"] = 2**53
    document["work_kinds"][0]["models"] = ["claude-pricey"]
    document["models"][1]["price"] = price(2**53)
    model, over = pick(tmp_path, document, "api_job")
    assert (model, over) == ("claude-pricey", []), "2**53 is exactly representable"


def test_api_pick_chooses_the_cheapest_qualified_model(tmp_path):
    model, over = pick(tmp_path, api_document(), "api_job")
    assert model == "claude-cheap", (
        f"the pick took {model!r}, not the cheapest qualified model (declared "
        "order is pricey, mid, cheap)"
    )
    assert over == []


def test_api_pick_ignores_a_cheaper_model_the_work_kind_does_not_list(tmp_path):
    document = api_document()
    document["work_kinds"][0]["models"] = ["claude-pricey", "claude-mid"]
    model, _ = pick(tmp_path, document, "api_job")
    assert model == "claude-mid", "a model the work kind does not list is never qualified"


def test_api_pick_ignores_a_cheaper_model_the_harness_cannot_drive(tmp_path):
    document = api_document()
    document["models"][3] = {"id": "work/cheap-omp-only", "pool": "work-api", "price": price(1)}
    document["work_kinds"][0]["models"] = ["claude-pricey", "claude-mid", "work/cheap-omp-only"]
    document["work_kinds"][1]["models"] = ["claude-home", "work/cheap-omp-only"]
    document["work_kinds"][2]["models"] = ["claude-pricey", "claude-home", "work/cheap-omp-only"]
    model, _ = pick(tmp_path, document, "api_job", harness="claude")
    assert model == "claude-mid", "the cheapest model must be one the harness can drive"
    model, _ = pick(tmp_path, document, "api_job", harness="omp")
    assert model == "work/cheap-omp-only"


def test_api_pick_tie_goes_to_the_declared_order(tmp_path):
    document = api_document()
    document["models"][1]["price"] = price(3)
    document["models"][2]["price"] = price(3)
    document["work_kinds"][0]["models"] = ["claude-mid", "claude-pricey", "claude-cheap"]
    model, _ = pick(tmp_path, document, "api_job")
    assert model == "claude-mid", "equal prices must keep the work kind's declared order"
    document["work_kinds"][0]["models"] = ["claude-cheap", "claude-pricey", "claude-mid"]
    model, _ = pick(tmp_path, document, "api_job")
    assert model == "claude-cheap"


def test_api_pick_without_a_ceiling_has_no_limit(tmp_path):
    document = api_document()
    del document["pools"][1]["ceiling"]
    for entry in document["models"][1:]:
        entry["price"] = price(1000 + len(entry["id"]))
    model, over = pick(tmp_path, document, "api_job")
    assert model is not None and over == []


def test_api_pick_accepts_a_price_exactly_at_the_ceiling(tmp_path):
    document = api_document()
    document["work_kinds"][0]["models"] = ["claude-pricey"]
    document["models"][1]["price"] = price(10)
    model, over = pick(tmp_path, document, "api_job")
    assert (model, over) == ("claude-pricey", []), "a price at the ceiling is under it"


def test_api_pick_refuses_a_price_just_over_the_ceiling(tmp_path):
    document = api_document()
    document["work_kinds"][0]["models"] = ["claude-pricey"]
    document["models"][1]["price"] = price(10.01)
    model, over = pick(tmp_path, document, "api_job")
    assert model is None and over == [("work-api", 10.0)]


def test_api_pick_refuses_when_every_model_is_over_the_ceiling(tmp_path):
    document = api_document()
    document["pools"][1]["ceiling"] = 2
    model, over = pick(tmp_path, document, "api_job")
    assert model is None, f"the pick chose {model!r} over a ceiling of 2"
    assert over == [("work-api", 2.0)]


def test_api_pick_drops_only_the_models_over_the_ceiling(tmp_path):
    document = api_document()
    document["pools"][1]["ceiling"] = 6
    document["work_kinds"][0]["models"] = ["claude-pricey", "claude-mid"]
    model, _ = pick(tmp_path, document, "api_job")
    assert model == "claude-mid", "pricey (8) is over the ceiling of 6, mid (5) is not"


def test_quota_model_listed_first_is_picked_as_before(tmp_path):
    model, over = pick(tmp_path, api_document(), "quota_job")
    assert (model, over) == ("claude-home", []), (
        "a quota model ahead of an api model keeps today's first-drivable pick"
    )


def test_api_pool_is_picked_by_price_when_it_leads_a_mixed_work_kind(tmp_path):
    model, _ = pick(tmp_path, api_document(), "mixed_job")
    assert model == "claude-cheap", "the first drivable model is in the api pool: cheapest of that pool"


def test_an_api_pool_over_its_ceiling_is_passed_over_for_a_later_quota_model(tmp_path):
    document = api_document()
    document["pools"][1]["ceiling"] = 1
    model, over = pick(tmp_path, document, "mixed_job")
    assert model == "claude-home"
    assert over == [("work-api", 1.0)]


def _api_override(tmp_path, ceiling):
    pool = {"id": "work-api", "tier": "primary", "billing": "api"}
    if ceiling is not None:
        pool["ceiling"] = ceiling
    return write_json(
        tmp_path / "work.json",
        {
            "pools": [pool],
            "models": [
                {"id": "work-llm/frontier-large", "pool": "work-api", "price": price(15)},
                {"id": "work-llm/mid", "pool": "work-api", "price": price(4)},
                {"id": "work-llm/small", "pool": "work-api", "price": price(2.5)},
            ],
            "work_kinds": [
                {
                    "id": "api_job",
                    "models": ["work-llm/frontier-large", "work-llm/mid", "work-llm/small"],
                }
            ],
        },
    )


def _api_registry_env(tmp_path):
    """An environment whose per-person registry overlay qualifies the three api
    models for `api_job`, so the pick has a registry record to read."""
    records = [
        {
            "id": model_id,
            "family": "work-llm",
            "provider": "work-llm",
            "billing": "api",
            "data_use": {"decision": None, "source": "unscreened", "as_of": "2026-10-23"},
            "jobs": {"api_job": {"status": "qualified", "as_of": "2026-10-23", "card": None}},
            "cards": [],
        }
        for model_id in ("work-llm/frontier-large", "work-llm/mid", "work-llm/small")
    ]
    # The sandbox config home of the `pool_environment` fixture already holds the
    # example pool baseline and a declared scratch engine.
    xdg = Path(os.environ["XDG_CONFIG_HOME"])
    (xdg / "claude-toolkit").mkdir(parents=True)
    write_json(
        xdg / "claude-toolkit" / "model-registry-defaults.json",
        {"version": 1, "models": records},
    )
    return dict(os.environ, XDG_CONFIG_HOME=str(xdg))


def test_cli_prints_the_cheapest_api_model_with_its_billing_receipt(tmp_path):
    override = _api_override(tmp_path, 20)
    result = run_cli(
        "--work-kind", "api_job", "--harness", "omp", "--config", str(override),
        env=_api_registry_env(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "work-llm/small\tpool-config work_kind=api_job rank=3/3 harness=omp "
        "config=override skipped=work-llm/frontier-large,work-llm/mid "
        "policy=none billing=api price=2.5 ceiling=20\n"
    )


def test_cli_refuses_by_name_when_no_api_model_is_under_the_ceiling(tmp_path):
    override = _api_override(tmp_path, 1)
    result = run_cli(
        "--work-kind", "api_job", "--harness", "omp", "--config", str(override),
        env=_api_registry_env(tmp_path),
    )
    assert result.returncode == 5, f"{result.returncode} {result.stdout} {result.stderr}"
    assert result.stdout == "", "nothing may be chosen over the ceiling"
    assert "api_job" in result.stderr and "'work-api'" in result.stderr
    assert "ceiling 1" in result.stderr and "omp" in result.stderr, result.stderr


def test_cli_refuses_an_api_pool_override_with_windows(tmp_path):
    override = write_json(
        tmp_path / "bad.json",
        {"pools": [{"id": "work-api", "tier": "primary", "billing": "api", "windows": ["7d"]}]},
    )
    result = run_cli("--work-kind", "docs", "--harness", "omp", "--config", str(override))
    assert result.returncode == 3, f"{result.returncode} {result.stdout} {result.stderr}"
    assert "pools[5] ('work-api').windows" in result.stderr, result.stderr


def test_cli_quota_pick_and_receipt_are_unchanged(tmp_path, registry_baseline):
    override = write_json(tmp_path / "empty.json", {"version": 1})
    omp = run_cli("--work-kind", "mechanical_build", "--harness", "omp", "--config", str(override))
    assert omp.returncode == 0, omp.stderr
    assert omp.stdout == (
        "xai-oauth/grok-4.7\tpool-config work_kind=mechanical_build rank=1/3 "
        "harness=omp config=override skipped=- policy=spend-down\n"
    )
    claude = run_cli("--work-kind", "mechanical_build", "--harness", "claude", "--config", str(override))
    assert claude.returncode == 0, claude.stderr
    assert claude.stdout == (
        "claude-sonnet-5-5\tpool-config work_kind=mechanical_build rank=3/3 "
        "harness=claude config=override skipped=xai-oauth/grok-4.7,openai-codex/gpt-6.1-sol "
        "policy=pace\n"
    )


@pytest.mark.parametrize("harness", ["claude", "omp"])
def test_shipped_quota_pools_pick_the_first_drivable_model_for_every_work_kind(harness):
    config = wkm_pool_config.load_pool_config(None, model_selection_guard=GUARD)
    for kind in config.work_kinds:
        eligible = wkm_pool_config.resolve_eligible_models(config, kind.id)
        expected = next(
            (m for m in eligible if wkm.harness_can_drive(harness, m)), None
        )
        model, over = wkm.pick_model(wkm_pool_config, config, eligible, harness)
        assert (model, over) == (expected, []), (
            f"quota pick for {kind.id!r} on {harness} moved: {model!r} != {expected!r}"
        )
