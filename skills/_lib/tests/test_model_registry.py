"""The model registry: its validator, its per-person overlay, and the pick that
reads qualification from it (scripts/work_kind_model.py).

Every test reads scratch files only. The per-person overlay path is patched with
`monkeypatch` so no test reads or writes a real configuration directory.
"""

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("registry_baseline")

LIB_DIR = Path(__file__).resolve().parents[1]
GUARD = LIB_DIR.parents[1] / "scripts" / "model-selection.sh"
ROOT = LIB_DIR.parents[1]
REGISTRY_PY = LIB_DIR / "model_registry.py"
POOL_CONFIG_PY = LIB_DIR / "pool_config.py"
SEED = LIB_DIR / "model-registry.json"
WORK_KIND_MODEL_PY = ROOT / "scripts" / "work_kind_model.py"

SOL = "openai-codex/gpt-5.6-sol"
SEED_DATE = "2026-10-23"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


registry_module = load("model_registry_under_test", REGISTRY_PY)
pool_config = load("pool_config_for_registry_tests", POOL_CONFIG_PY)
work_kind_model = load("work_kind_model_under_test", WORK_KIND_MODEL_PY)

JOB_IDS = ("docs", "review", "second_review", "lint", "orchestration", "hard_build")
GATING = ["orchestration", "hard_build", "review", "second_review", "lint"]
POOLS = {"m/a": ("pool-a", "quota"), "m/b": ("pool-a", "quota"), "n/c": ("pool-c", "api")}


def record(model_id="m/a", **overrides):
    value = {
        "id": model_id,
        "family": "fam",
        "provider": model_id.split("/", 1)[0],
        "billing": "quota",
        "data_use": {"decision": None, "source": "unscreened", "as_of": SEED_DATE},
        "jobs": {"docs": {"status": "qualified", "as_of": SEED_DATE, "card": None}},
        "cards": [],
    }
    value.update(overrides)
    return value


def document(*records, gating=None):
    return {
        "version": 1,
        "gating_jobs": list(GATING if gating is None else gating),
        "models": list(records),
    }


def validate(doc, model_pools=None):
    return registry_module.validate_document(doc, job_ids=JOB_IDS, model_pools=model_pools)


def refuses(doc, *names, model_pools=None):
    with pytest.raises(registry_module.ModelRegistryError) as caught:
        validate(doc, model_pools=model_pools)
    message = str(caught.value)
    for name in names:
        assert name in message, f"the refusal must name {name!r}: {message}"


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


# ---- the validator ---------------------------------------------------------------


def test_a_well_formed_record_validates():
    registry = validate(document(record()))
    assert registry.records_by_id["m/a"].jobs["docs"].status == "qualified"


def test_validator_refuses_a_record_with_no_screen_date():
    entry = record()
    del entry["data_use"]["as_of"]
    refuses(document(entry), "m/a", "data_use", "as_of")


def test_validator_refuses_a_record_with_no_data_use_at_all():
    entry = record()
    del entry["data_use"]
    refuses(document(entry), "m/a", "data_use")


def test_validator_refuses_a_screen_date_that_is_not_an_iso_date():
    refuses(
        document(record(data_use={"decision": None, "source": "x", "as_of": "last week"})),
        "data_use.as_of", "ISO date",
    )


def test_unknown_job_id_is_refused_by_name():
    entry = record(jobs={"karaoke": {"status": "qualified", "as_of": SEED_DATE, "card": None}})
    refuses(document(entry), "m/a", "karaoke", "not a work kind")


def test_unknown_status_is_refused_by_name():
    entry = record(jobs={"docs": {"status": "great", "as_of": SEED_DATE, "card": None}})
    refuses(document(entry), "m/a", "status", "'great'")


def test_dangling_card_id_is_refused_by_name():
    entry = record(jobs={"docs": {"status": "failed", "as_of": SEED_DATE, "card": "nope"}})
    refuses(document(entry), "m/a", "card", "'nope'")


def test_card_that_measured_another_job_is_refused():
    cards = [{"id": "c1", "job": "review", "as_of": SEED_DATE, "source": "s"}]
    entry = record(
        cards=cards, jobs={"docs": {"status": "failed", "as_of": SEED_DATE, "card": "c1"}}
    )
    refuses(document(entry), "m/a", "c1", "review")


def test_a_job_naming_an_existing_card_validates():
    cards = [{"id": "c1", "job": "docs", "as_of": SEED_DATE, "source": "s", "recall": 0.5}]
    entry = record(
        cards=cards, jobs={"docs": {"status": "failed", "as_of": SEED_DATE, "card": "c1"}}
    )
    assert validate(document(entry)).records_by_id["m/a"].jobs["docs"].card == "c1"


@pytest.mark.parametrize(
    "where, mutate",
    [
        ("record", lambda doc: doc["models"][0].update(surprise=1)),
        ("document", lambda doc: doc.update(surprise=1)),
        ("job", lambda doc: doc["models"][0]["jobs"]["docs"].update(surprise=1)),
        ("data_use", lambda doc: doc["models"][0]["data_use"].update(surprise=1)),
    ],
)
def test_unknown_key_is_refused_by_name(where, mutate):
    doc = document(record())
    mutate(doc)
    refuses(doc, "surprise")


def test_card_with_a_non_number_free_field_is_refused():
    cards = [{"id": "c1", "job": "docs", "as_of": SEED_DATE, "source": "s", "verdict": "bad"}]
    refuses(document(record(cards=cards)), "verdict")


HUGE = 10**1000  # a valid JSON integer too large for a float


def test_a_huge_integer_in_a_numeric_field_validates_without_overflow():
    cards = [{"id": "c1", "job": "docs", "as_of": SEED_DATE, "source": "s", "score": HUGE}]
    price = {"usd_per_mtok": HUGE, "as_of": SEED_DATE, "source": "s", "method": "catalog"}
    validate(document(record(cards=cards, price=price, context_window=HUGE)))


def test_a_huge_integer_never_crashes_the_pick(monkeypatch, tmp_path, capsys):
    entry = sol_record(docs="qualified")
    entry["cards"] = [
        {"id": "c1", "job": "docs", "as_of": SEED_DATE, "source": "s", "score": HUGE}
    ]
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [entry], [{"id": "docs", "models": [SOL]}], (),
        "--work-kind", "docs", "--harness", "omp",
    )
    assert code in (0, work_kind_model.EXIT_CONFIG_INVALID), f"{code} {out!r} {err!r}"
    assert "Traceback" not in err, err


def test_gating_job_that_is_not_a_work_kind_is_refused():
    refuses(document(record(), gating=["review", "karaoke"]), "gating_jobs", "karaoke")


def test_duplicate_record_id_is_refused():
    refuses(document(record(), record()), "m/a", "second time")


def test_price_needs_a_known_method():
    price = {"usd_per_mtok": 1.0, "as_of": SEED_DATE, "source": "s", "method": "vibes"}
    refuses(document(record(price=price)), "price", "method", "vibes")


def test_price_with_all_four_fields_validates():
    price = {"usd_per_mtok": 1.0, "as_of": SEED_DATE, "source": "s", "method": "catalog"}
    validate(document(record(price=price)))


def test_pool_billing_contradiction_is_refused():
    refuses(
        document(record("n/c", billing="quota")),
        "n/c", "billing", "pool-c", model_pools=POOLS,
    )


def test_provider_that_contradicts_the_id_is_refused():
    refuses(
        document(record("m/a", provider="other")),
        "m/a", "provider", model_pools=POOLS,
    )


def test_provider_that_differs_within_one_pool_is_refused():
    pools = {"m/a": ("pool-a", "quota"), "q/b": ("pool-a", "quota")}
    # both providers match their own ids, so the same-pool rule is what refuses
    refuses(
        document(record("m/a"), record("q/b")),
        "q/b", "same pool", model_pools=pools,
    )


# ---- the overlay -------------------------------------------------------------------


@pytest.fixture
def overlay_path(tmp_path, monkeypatch):
    path = tmp_path / "config" / "claude-toolkit" / "model-registry.json"
    monkeypatch.setattr(registry_module, "model_registry_override_path", lambda: path)
    return path


def seed_document(tmp_path):
    return write_json(tmp_path / "seed.json", document(record("m/a"), record("m/b")))


def test_a_missing_overlay_is_fine(tmp_path, overlay_path):
    assert not overlay_path.exists()
    registry = registry_module.load_model_registry(
        job_ids=JOB_IDS, defaults_path=seed_document(tmp_path)
    )
    assert [r.id for r in registry.records] == ["m/a", "m/b"]


def test_overlay_merges_per_id_and_appends_new_ids(tmp_path, overlay_path):
    changed = record(
        "m/b", jobs={"docs": {"status": "failed", "as_of": SEED_DATE, "card": None}}
    )
    write_json(overlay_path, {"version": 1, "models": [changed, record("m/new")]})
    registry = registry_module.load_model_registry(
        job_ids=JOB_IDS, defaults_path=seed_document(tmp_path)
    )
    assert [r.id for r in registry.records] == ["m/a", "m/b", "m/new"]
    assert registry.records_by_id["m/a"].jobs["docs"].status == "qualified"
    assert registry.records_by_id["m/b"].jobs["docs"].status == "failed"


def test_overlay_cannot_carry_gating_jobs(tmp_path, overlay_path):
    write_json(overlay_path, {"version": 1, "gating_jobs": [], "models": []})
    with pytest.raises(registry_module.ModelRegistryError) as caught:
        registry_module.load_model_registry(job_ids=JOB_IDS, defaults_path=seed_document(tmp_path))
    assert "gating_jobs" in str(caught.value)


def test_malformed_overlay_raises_rather_than_falling_back(tmp_path, overlay_path):
    overlay_path.parent.mkdir(parents=True)
    overlay_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(registry_module.ModelRegistryError) as caught:
        registry_module.load_model_registry(job_ids=JOB_IDS, defaults_path=seed_document(tmp_path))
    assert str(overlay_path) in str(caught.value)


def test_an_overlay_record_that_breaks_a_rule_is_refused_after_the_merge(tmp_path, overlay_path):
    broken = record("m/b")
    del broken["data_use"]["as_of"]
    write_json(overlay_path, {"version": 1, "models": [broken]})
    with pytest.raises(registry_module.ModelRegistryError) as caught:
        registry_module.load_model_registry(job_ids=JOB_IDS, defaults_path=seed_document(tmp_path))
    assert "m/b" in str(caught.value) and "as_of" in str(caught.value)


def baseline_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    baseline = tmp_path / "xdg" / "harness-core" / "model-registry-defaults.json"
    seed = write_json(tmp_path / "policy.json", document())
    monkeypatch.setattr(registry_module, "SHIPPED_REGISTRY_PATH", seed)
    return baseline, baseline.with_name("model-registry.json"), seed


@pytest.mark.parametrize("overlay", [False, True])
def test_missing_baseline_refuses_by_path_even_with_an_overlay(tmp_path, monkeypatch, overlay):
    baseline, overlay_path, _ = baseline_paths(tmp_path, monkeypatch)
    if overlay:
        write_json(overlay_path, {"version": 1, "models": [record()]})
    with pytest.raises(registry_module.ModelRegistryError) as caught:
        registry_module.load_model_registry(job_ids=JOB_IDS)
    assert str(baseline) in str(caught.value), "missing baseline must name its lookup path"


def test_baseline_then_overlay_replace_whole_records_in_order(tmp_path, monkeypatch):
    baseline, overlay, _ = baseline_paths(tmp_path, monkeypatch)
    write_json(baseline, {"version": 1, "note": "baseline", "models": [record(), record("m/b")]})
    write_json(overlay, {"version": 1, "models": [
        record(jobs={"docs": {"status": "failed", "as_of": SEED_DATE, "card": None}}),
        record("m/c"),
    ]})
    base = registry_module.load_model_registry(None, job_ids=JOB_IDS)
    assert [r.id for r in base.records] == ["m/a", "m/b"], "baseline records must be loaded"
    assert base.records_by_id["m/a"].jobs["docs"].status == "qualified"
    merged = registry_module.load_model_registry(job_ids=JOB_IDS)
    assert [r.id for r in merged.records] == ["m/a", "m/b", "m/c"]
    assert merged.records_by_id["m/a"].jobs["docs"].status == "failed"
    assert merged.gating_jobs == tuple(GATING)


@pytest.mark.parametrize("bad", ["json", "utf8", "directory", "dangling", "schema", "policy"])
def test_invalid_baseline_refuses_by_path_before_overlay_can_hide_it(tmp_path, monkeypatch, bad):
    baseline, overlay, _ = baseline_paths(tmp_path, monkeypatch)
    baseline.parent.mkdir(parents=True)
    if bad == "json":
        baseline.write_text("{")
    elif bad == "utf8":
        baseline.write_bytes(b"\xff")
    elif bad == "directory":
        baseline.mkdir()
    elif bad == "dangling":
        baseline.symlink_to(baseline.with_name("absent.json"))
    elif bad == "schema":
        broken = record()
        del broken["data_use"]["as_of"]
        write_json(baseline, {"version": 1, "models": [broken]})
    else:
        write_json(baseline, {"version": 1, "gating_jobs": [], "models": []})
    write_json(overlay, {"version": 1, "models": [record()]})
    with pytest.raises(registry_module.ModelRegistryError) as caught:
        registry_module.load_model_registry(job_ids=JOB_IDS)
    assert str(baseline) in str(caught.value), "invalid baseline must refuse by its own path"


@pytest.mark.parametrize("state", ["absent", "valid", "invalid"])
def test_explicit_defaults_skip_baseline(tmp_path, monkeypatch, state):
    baseline, _, seed = baseline_paths(tmp_path, monkeypatch)
    if state != "absent":
        write_json(baseline, {"version": 999 if state == "invalid" else 1, "models": [record("m/hidden")]})
    registry = registry_module.load_model_registry(None, defaults_path=seed, job_ids=JOB_IDS)
    assert registry.records == (), "explicit defaults must not pull in the baseline"


def test_shipped_registry_contains_policy_but_no_records():
    shipped = json.loads(SEED.read_text(encoding="utf-8"))
    assert shipped["models"] == [], "shipped policy must not regain a model record"
    assert set(shipped) == {"version", "note", "gating_jobs", "models"}
    assert shipped["gating_jobs"] == GATING


# ---- the shipped seed -------------------------------------------------------------


def shipped_defaults(tmp_path):
    return pool_config.load_pool_config(
        str(write_json(tmp_path / "shipped-only.json", {"version": 1})), model_selection_guard=GUARD
    )


def test_baseline_loads_against_the_shipped_pool_configuration(tmp_path, overlay_path, registry_baseline):
    config = shipped_defaults(tmp_path)
    job_ids, model_pools = registry_module.job_ids_and_pools(config)
    registry = registry_module.load_model_registry(job_ids=job_ids, model_pools=model_pools)
    baseline = json.loads(registry_baseline.read_text())
    expected = registry_module.validate_document(
        registry_module.merge_documents(json.loads(SEED.read_text()), baseline),
        job_ids=job_ids, model_pools=model_pools,
    )
    assert registry == expected
    assert {r.id for r in registry.records} == {m["id"] for m in baseline["models"]}
    assert set(registry.gating_jobs) == set(GATING)


# ---- the pick -----------------------------------------------------------------------


def pick_with(
    monkeypatch, tmp_path, capsys, overlay_records, work_kinds, extra_models=(),
    *args, extra_pools=(),
):
    """Run work_kind_model.main against a scratch pool configuration and a
    scratch registry overlay; return (exit code, stdout, stderr)."""
    overlay = tmp_path / "overlay" / "model-registry.json"
    module = load("model_registry_for_pick", REGISTRY_PY)
    monkeypatch.setattr(module, "model_registry_override_path", lambda: overlay)
    monkeypatch.setattr(work_kind_model, "_load_registry_module", lambda: module)
    write_json(overlay, {"version": 1, "models": overlay_records})
    config = write_json(
        tmp_path / "pool.json",
        {
            "version": 1,
            "pools": list(extra_pools),
            "models": list(extra_models),
            "work_kinds": work_kinds,
        },
    )
    code = work_kind_model.main(["--config", str(config), *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def sol_record(**jobs):
    return record(
        SOL, family="openai", provider="openai-codex",
        line="gpt-sol", iteration=[5, 6], surfaces=["omp", "codex"],
        jobs={
            kind: {"status": status, "as_of": SEED_DATE, "card": None}
            for kind, status in jobs.items()
        },
    )


def test_the_pick_refuses_an_unqualified_model_for_a_gating_job(monkeypatch, tmp_path, capsys):
    kinds = [{"id": "review", "models": [SOL]}, {"id": "docs", "models": [SOL]}]
    entry = sol_record(review="report-only", docs="report-only")
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [entry], kinds, (),
        "--work-kind", "review", "--harness", "omp",
    )
    assert code == work_kind_model.EXIT_NOT_QUALIFIED, f"{code} {out!r} {err!r}"
    assert out == "", "nothing may be chosen"
    assert "review" in err and SOL in err and "report-only" in err, err


def test_the_same_report_only_model_is_picked_for_a_non_gating_job(monkeypatch, tmp_path, capsys):
    kinds = [{"id": "review", "models": [SOL]}, {"id": "docs", "models": [SOL]}]
    entry = sol_record(review="report-only", docs="report-only")
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [entry], kinds, (),
        "--work-kind", "docs", "--harness", "omp",
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out.startswith(f"{SOL}\t"), out


@pytest.mark.parametrize("status", ["failed", "untested"])
@pytest.mark.parametrize("kind", ["docs", "review"])
def test_failed_and_untested_are_never_picked(monkeypatch, tmp_path, capsys, status, kind):
    kinds = [{"id": "review", "models": [SOL]}, {"id": "docs", "models": [SOL]}]
    entry = sol_record(review=status, docs=status)
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [entry], kinds, (),
        "--work-kind", kind, "--harness", "omp",
    )
    assert code == work_kind_model.EXIT_NOT_QUALIFIED, f"{code} {out!r} {err!r}"
    assert out == "" and status in err and SOL in err, err


def test_a_model_with_no_record_is_never_picked(monkeypatch, tmp_path, capsys):
    ghost = "openai-codex/ghost-1"
    extra = [{"id": ghost, "pool": "openai-codex"}]
    kinds = [{"id": "docs", "models": [ghost]}]
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [], kinds, extra,
        "--work-kind", "docs", "--harness", "omp",
    )
    assert code == work_kind_model.EXIT_NOT_QUALIFIED, f"{code} {out!r} {err!r}"
    assert out == "" and ghost in err and "no record" in err, err


def test_a_model_with_a_record_but_no_entry_for_the_job_is_never_picked(
    monkeypatch, tmp_path, capsys
):
    kinds = [{"id": "docs", "models": [SOL]}]
    entry = sol_record(review="qualified")
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [entry], kinds, (),
        "--work-kind", "docs", "--harness", "omp",
    )
    assert code == work_kind_model.EXIT_NOT_QUALIFIED, f"{code} {out!r} {err!r}"
    assert out == "" and "no entry" in err, err


def test_a_dropped_model_never_falls_back_to_the_unfiltered_order(monkeypatch, tmp_path, capsys):
    other = "xai-oauth/grok-4.6"
    kinds = [{"id": "review", "models": [SOL, other]}]
    sol = sol_record(review="failed")
    grok = record(
        other, family="xai", provider="xai-oauth",
        jobs={"review": {"status": "qualified", "as_of": SEED_DATE, "card": None}},
    )
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [sol, grok], kinds, (),
        "--work-kind", "review", "--harness", "omp",
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out.startswith(f"{other}\t"), (
        f"the qualified model is picked, not the failed one ahead of it: {out!r}"
    )
    assert "skipped=-" in out, "a dropped model is not a model the pick skipped over"


def test_a_registry_record_that_contradicts_its_pool_refuses_the_pick(
    monkeypatch, tmp_path, capsys
):
    wrong = sol_record(docs="qualified")
    wrong["billing"] = "api"
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [wrong], [{"id": "docs", "models": [SOL]}], (),
        "--work-kind", "docs", "--harness", "omp",
    )
    assert code == work_kind_model.EXIT_CONFIG_INVALID, f"{code} {out!r} {err!r}"
    assert out == "" and SOL in err and "billing" in err, err


def test_a_malformed_registry_refuses_the_pick_as_invalid_configuration(
    monkeypatch, tmp_path, capsys
):
    broken = sol_record(docs="qualified")
    del broken["data_use"]["as_of"]
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [broken], [{"id": "docs", "models": [SOL]}], (),
        "--work-kind", "docs", "--harness", "omp",
    )
    assert code == work_kind_model.EXIT_CONFIG_INVALID, f"{code} {out!r} {err!r}"
    assert out == "" and SOL in err and "as_of" in err, err


# ---- parity with pool-defaults.json alone ----------------------------------------


@pytest.mark.parametrize("harness", ["claude", "omp"])
def test_the_seed_returns_the_model_pool_defaults_alone_returns(
    monkeypatch, tmp_path, capsys, harness
):
    overlay = tmp_path / "absent" / "model-registry.json"
    module = load("model_registry_for_parity", REGISTRY_PY)
    monkeypatch.setattr(module, "model_registry_override_path", lambda: overlay)
    monkeypatch.setattr(work_kind_model, "_load_registry_module", lambda: module)
    config_path = write_json(tmp_path / "empty.json", {"version": 1})
    config = pool_config.load_pool_config(str(config_path), model_selection_guard=GUARD)
    checked = 0
    for kind in config.work_kinds:
        eligible = pool_config.resolve_eligible_models(config, kind.id)
        expected, _ = work_kind_model.pick_model(pool_config, config, eligible, harness)
        code = work_kind_model.main(
            ["--work-kind", kind.id, "--harness", harness, "--config", str(config_path)]
        )
        out = capsys.readouterr().out
        if expected is None:
            assert code != 0, f"{kind.id}/{harness}: main on the seed chose {out!r}, main alone none"
        else:
            assert code == 0 and out.split("\t", 1)[0] == expected, (
                f"{kind.id}/{harness}: the seed chose {out!r}, pool-defaults alone chooses {expected}"
            )
        checked += 1
    assert checked == len(config.work_kinds) >= 8


# ---- the newest iteration ---------------------------------------------------------

NEWER = "openai-codex/gpt-5.10-sol"
NEWER_SERVED = "gpt-5.10-sol-2026-10-20"
OLDER_SERVED = "gpt-5.6-sol-2026-10-01"


def line_record(model_id, iteration, status="qualified", surfaces=("omp",), kind="review"):
    entry = sol_record(**{kind: status})
    entry["id"] = model_id
    entry["line"] = "gpt-sol"
    entry["iteration"] = list(iteration)
    entry["surfaces"] = list(surfaces)
    return entry


def newest_pick(monkeypatch, tmp_path, capsys, newer, catalog, declared=None):
    kinds = [{"id": "review", "models": [SOL]}]
    older = line_record(SOL, [5, 6])
    args = ["--work-kind", "review", "--harness", "omp"]
    if catalog is not None:
        args += ["--served-catalog", str(write_json(tmp_path / "served.json", catalog))]
    if declared is None:
        declared = [{"id": newer["id"], "pool": "openai-codex"}]
    return pick_with(
        monkeypatch, tmp_path, capsys, [older, newer], kinds, declared, *args,
    )


def test_the_pick_takes_the_newer_iteration_and_logs_the_served_id(monkeypatch, tmp_path, capsys):
    catalog = {"omp": {SOL: OLDER_SERVED, NEWER: NEWER_SERVED}}
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(NEWER, [5, 10]), catalog
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out.startswith(f"{NEWER}\t"), f"[5, 10] is newer than [5, 6]: {out!r}"
    assert f"served={NEWER_SERVED}" in out, f"the id the surface reported, not the one asked for: {out!r}"
    assert f"declared={SOL}" in out and "rank=1/1" in out and "skipped=-" in out, out


def test_an_unchanged_pick_still_logs_the_served_id(monkeypatch, tmp_path, capsys):
    catalog = {"omp": {SOL: OLDER_SERVED}}
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(NEWER, [5, 10]), catalog
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out.startswith(f"{SOL}\t"), f"the surface does not serve the newer one: {out!r}"
    assert f"served={OLDER_SERVED}" in out and "declared=" not in out, out


def test_a_surface_that_reports_nothing_is_logged_unread(monkeypatch, tmp_path, capsys):
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(NEWER, [5, 10]), {"claude": {}}
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out.startswith(f"{SOL}\t") and "served=unread" in out, out


def test_a_measured_miss_demotes_the_newer_iteration(monkeypatch, tmp_path, capsys):
    catalog = {"omp": {SOL: OLDER_SERVED, NEWER: NEWER_SERVED}}
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(NEWER, [5, 10], status="failed"), catalog
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out.startswith(f"{SOL}\t"), f"a failed newer iteration is never picked: {out!r}"
    assert f"served={OLDER_SERVED}" in out, out


def test_a_newer_iteration_with_no_entry_for_the_job_inherits_the_qualification(
    monkeypatch, tmp_path, capsys
):
    catalog = {"omp": {SOL: OLDER_SERVED, NEWER: NEWER_SERVED}}
    newer = line_record(NEWER, [5, 10])
    newer["jobs"] = {}
    code, out, err = newest_pick(monkeypatch, tmp_path, capsys, newer, catalog)
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out.startswith(f"{NEWER}\t"), f"a newer iteration with no status inherits: {out!r}"
    assert f"declared={SOL}" in out, out


def test_an_untested_newer_iteration_inherits_the_qualification(monkeypatch, tmp_path, capsys):
    catalog = {"omp": {SOL: OLDER_SERVED, NEWER: NEWER_SERVED}}
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(NEWER, [5, 10], status="untested"), catalog
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out.startswith(f"{NEWER}\t"), f"an untested newer iteration inherits: {out!r}"
    assert f"declared={SOL}" in out, out


def test_a_failed_newer_iteration_falls_to_the_next_newest_that_is_not_barred(
    monkeypatch, tmp_path, capsys
):
    middle = "openai-codex/gpt-5.8-sol"
    middle_served = "gpt-5.8-sol-2026-10-10"
    catalog = {"omp": {SOL: OLDER_SERVED, middle: middle_served, NEWER: NEWER_SERVED}}
    kinds = [{"id": "review", "models": [SOL]}]
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys,
        [
            line_record(SOL, [5, 6]),
            line_record(middle, [5, 8], status="untested"),
            line_record(NEWER, [5, 10], status="failed"),
        ],
        kinds,
        [{"id": middle, "pool": "openai-codex"}, {"id": NEWER, "pool": "openai-codex"}],
        "--work-kind", "review", "--harness", "omp",
        "--served-catalog", str(write_json(tmp_path / "served.json", catalog)),
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out.startswith(f"{middle}\t"), f"the failed newest is skipped for the next: {out!r}"
    assert f"served={middle_served}" in out and f"declared={SOL}" in out, out


def test_a_report_only_newer_iteration_is_not_taken_for_a_gating_job(monkeypatch, tmp_path, capsys):
    catalog = {"omp": {SOL: OLDER_SERVED, NEWER: NEWER_SERVED}}
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(NEWER, [5, 10], status="report-only"), catalog
    )
    assert code == 0 and out.startswith(f"{SOL}\t"), f"{code} {out!r} {err!r}"


def test_an_iteration_the_surface_does_not_serve_is_not_taken(monkeypatch, tmp_path, capsys):
    catalog = {"omp": {SOL: OLDER_SERVED, NEWER: NEWER_SERVED}}
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(NEWER, [5, 10], surfaces=("codex",)), catalog
    )
    assert code == 0 and out.startswith(f"{SOL}\t"), f"{code} {out!r} {err!r}"


def test_a_newer_iteration_the_pool_configuration_does_not_declare_is_not_taken(
    monkeypatch, tmp_path, capsys
):
    catalog = {"omp": {SOL: OLDER_SERVED, NEWER: NEWER_SERVED}}
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(NEWER, [5, 10]), catalog, declared=[]
    )
    assert code == 0 and out.startswith(f"{SOL}\t"), f"{code} {out!r} {err!r}"


def test_a_newer_iteration_in_another_pool_is_not_taken(monkeypatch, tmp_path, capsys):
    other = "xai-oauth/gpt-5.10-sol"
    newer = line_record(other, [5, 10])
    newer["provider"] = "xai-oauth"
    catalog = {"omp": {SOL: OLDER_SERVED, other: NEWER_SERVED}}
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, newer, catalog, declared=[{"id": other, "pool": "xai-grok"}]
    )
    assert code == 0 and out.startswith(f"{SOL}\t"), f"{code} {out!r} {err!r}"


def test_a_newer_iteration_above_the_api_pool_ceiling_is_not_taken(
    monkeypatch, tmp_path, capsys
):
    older = line_record(SOL, [5, 6])
    newer = line_record(NEWER, [5, 10])
    older["billing"] = "api"
    newer["billing"] = "api"
    catalog = {"omp": {SOL: OLDER_SERVED, NEWER: NEWER_SERVED}}
    kinds = [{"id": "review", "models": [SOL]}]
    models = [
        {
            "id": SOL,
            "pool": "test-api",
            "price": {"usd_per_mtok": 5, "as_of": SEED_DATE},
        },
        {
            "id": NEWER,
            "pool": "test-api",
            "price": {"usd_per_mtok": 20, "as_of": SEED_DATE},
        },
    ]
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [older, newer], kinds, models,
        "--work-kind", "review", "--harness", "omp",
        "--served-catalog", str(write_json(tmp_path / "served.json", catalog)),
        extra_pools=[
            {"id": "test-api", "tier": "primary", "billing": "api", "ceiling": 10}
        ],
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out.startswith(f"{SOL}\t"), (
        f"a newer iteration priced above the api pool ceiling is never picked: {out!r}"
    )
    assert "price=5" in out and "ceiling=10" in out and "declared=" not in out, out


def test_an_older_iteration_never_replaces_the_declared_one(monkeypatch, tmp_path, capsys):
    catalog = {"omp": {SOL: OLDER_SERVED, NEWER: NEWER_SERVED}}
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(NEWER, [5, 2]), catalog
    )
    assert code == 0 and out.startswith(f"{SOL}\t"), f"{code} {out!r} {err!r}"
    assert "declared=" not in out, out


def test_without_a_served_catalog_the_pick_is_unchanged(monkeypatch, tmp_path, capsys):
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(NEWER, [5, 10]), None
    )
    assert code == 0 and out.startswith(f"{SOL}\t"), f"{code} {out!r} {err!r}"
    assert "served=" not in out and "line=" not in out, out


def test_an_unreadable_served_catalog_refuses_before_no_drivable_model(
    monkeypatch, tmp_path, capsys
):
    missing = tmp_path / "missing-served.json"
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [sol_record(review="qualified")],
        [{"id": "review", "models": [SOL]}], (),
        "--work-kind", "review", "--harness", "claude",
        "--served-catalog", str(missing),
    )
    assert code == work_kind_model.EXIT_CONFIG_INVALID, (
        f"an unreadable served catalog must exit 3 before no-drivable exit 5: "
        f"{code} {out!r} {err!r}"
    )
    assert out == "" and str(missing) in err, err


def test_a_malformed_served_catalog_refuses_the_pick(monkeypatch, tmp_path, capsys):
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(NEWER, [5, 10]), {"omp": {SOL: ""}}
    )
    assert code == work_kind_model.EXIT_CONFIG_INVALID, f"{code} {out!r} {err!r}"
    assert out == "" and "served catalog" in err and SOL in err, err


def test_a_served_id_ending_in_a_newline_cannot_split_the_receipt(
    monkeypatch, tmp_path, capsys
):
    catalog = {"omp": {SOL: OLDER_SERVED, NEWER: NEWER_SERVED + "\n"}}
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(NEWER, [5, 10]), catalog
    )
    assert code == work_kind_model.EXIT_UNREPRESENTABLE, f"{code} {out!r} {err!r}"
    assert out == "" and "served id" in err, err


def test_a_catalog_naming_a_surface_that_is_not_a_token_is_refused(tmp_path):
    path = write_json(tmp_path / "served.json", {"Bad Token": {SOL: "x"}})
    with pytest.raises(registry_module.ModelRegistryError) as caught:
        registry_module.read_served_catalog(path)
    assert "Bad Token" in str(caught.value)


def test_a_catalog_naming_any_surface_token_is_accepted_structurally(tmp_path):
    # The surface is validated where it is used (the resolver asks the engine).
    path = write_json(tmp_path / "served.json", {"quartz": {SOL: "x"}})
    assert registry_module.read_served_catalog(path) == {"quartz": {SOL: "x"}}


@pytest.mark.parametrize("unsafe_line", ["gpt sol", "gpt-sol\n"])
def test_an_unsafe_line_is_refused_before_it_can_split_the_receipt(
    monkeypatch, tmp_path, capsys, unsafe_line
):
    older = line_record(SOL, [5, 6])
    newer = line_record(NEWER, [5, 10])
    older["line"] = unsafe_line
    newer["line"] = unsafe_line
    catalog = {"omp": {SOL: OLDER_SERVED, NEWER: NEWER_SERVED}}
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [older, newer],
        [{"id": "review", "models": [SOL]}],
        [{"id": NEWER, "pool": "openai-codex"}],
        "--work-kind", "review", "--harness", "omp",
        "--served-catalog", str(write_json(tmp_path / "served.json", catalog)),
    )
    assert code == work_kind_model.EXIT_CONFIG_INVALID, (
        f"a model line that is not a safe receipt token must be refused: "
        f"{code} {out!r} {err!r}"
    )
    assert out == "", f"an unsafe line must never produce a receipt: {out!r}"
    assert ".line" in err and "safe token" in err, err


def test_a_line_needs_its_iteration_and_surfaces():
    entry = record()
    entry["line"] = "fam-line"
    refuses(document(entry), "m/a", "iteration")


@pytest.mark.parametrize("iteration", [[], [-1], ["5"], [True], "5.5"])
def test_a_bad_iteration_is_refused(iteration):
    entry = record(line="fam-line", iteration=iteration, surfaces=["omp"])
    refuses(document(entry), "m/a", "iteration")


@pytest.mark.parametrize("surfaces", [["Bad Token"], [], ["omp", "omp"]])
def test_a_surface_list_that_is_not_structural_is_refused(surfaces):
    entry = record(line="fam-line", iteration=[1], surfaces=surfaces)
    refuses(document(entry), "m/a", "surfaces")


def test_a_surface_token_the_engine_names_is_accepted():
    entry = record(line="fam-line", iteration=[1], surfaces=["quartz"])
    validate(document(entry))


def test_one_line_cannot_span_two_families():
    first = record("m/a", line="fam-line", iteration=[1], surfaces=["omp"])
    second = record("m/b", family="other", line="fam-line", iteration=[2], surfaces=["omp"])
    refuses(document(first, second), "m/b", "fam-line", "family")


CLAUDE_NEWER = "anthropic/claude-sonnet-5-6"


def test_a_newer_iteration_the_harness_cannot_drive_is_not_taken(monkeypatch, tmp_path, capsys):
    declared = "claude-sonnet-5-5"
    older = record(
        declared, family="anthropic", provider="anthropic",
        jobs={"review": {"status": "qualified", "as_of": SEED_DATE, "card": None}},
        line="claude-sonnet", iteration=[5, 5], surfaces=["claude"],
    )
    newer = record(
        CLAUDE_NEWER, family="anthropic", provider="anthropic",
        jobs={"review": {"status": "qualified", "as_of": SEED_DATE, "card": None}},
        line="claude-sonnet", iteration=[5, 6], surfaces=["claude"],
    )
    catalog = {"claude": {declared: "claude-sonnet-5-5", CLAUDE_NEWER: "claude-sonnet-5-6"}}
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [older, newer],
        [{"id": "review", "models": [declared]}],
        [{"id": CLAUDE_NEWER, "pool": "claude"}],
        "--work-kind", "review", "--harness", "claude",
        "--served-catalog", str(write_json(tmp_path / "served.json", catalog)),
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out.startswith(f"{declared}\t"), (
        f"the claude harness cannot run an omp-style id: {out!r}"
    )
    assert "declared=" not in out, out


@pytest.mark.parametrize("unsafe_id", [NEWER + "\n", "openai-codex/gpt-5.10 sol"])
def test_a_newer_iteration_whose_id_is_not_a_safe_token_is_not_taken(
    monkeypatch, tmp_path, capsys, unsafe_id
):
    catalog = {"omp": {SOL: OLDER_SERVED, unsafe_id: NEWER_SERVED}}
    code, out, err = newest_pick(
        monkeypatch, tmp_path, capsys, line_record(unsafe_id, [5, 10]), catalog
    )
    assert code == 0, f"{code} {out!r} {err!r}"
    assert out.startswith(f"{SOL}\t") and "\n" not in out.rstrip("\n"), (
        f"an unsafe candidate id falls back to the declared model: {out!r}"
    )
    assert "declared=" not in out, out


def test_a_declared_id_ending_in_a_newline_cannot_split_an_upgraded_receipt(
    monkeypatch, tmp_path, capsys
):
    # The pool configuration only needs a model id to be a non-blank string, and
    # the harness grammar is `$`-anchored, so a trailing newline reaches the pick.
    unsafe_declared = SOL + "\n"
    older = line_record(unsafe_declared, [5, 6])
    newer = line_record(NEWER, [5, 10])
    catalog = {"omp": {unsafe_declared: OLDER_SERVED, NEWER: NEWER_SERVED}}
    code, out, err = pick_with(
        monkeypatch, tmp_path, capsys, [older, newer],
        [{"id": "review", "models": [unsafe_declared]}],
        [
            {"id": unsafe_declared, "pool": "openai-codex"},
            {"id": NEWER, "pool": "openai-codex"},
        ],
        "--work-kind", "review", "--harness", "omp",
        "--served-catalog", str(write_json(tmp_path / "served.json", catalog)),
    )
    assert code == work_kind_model.EXIT_UNREPRESENTABLE, f"{code} {out!r} {err!r}"
    assert out == "", f"a declared id that splits the receipt must print no receipt: {out!r}"
    assert repr(unsafe_declared) in err, err
