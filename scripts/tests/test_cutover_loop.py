"""Private loop consumers of the cutover guard and pool configuration."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from test_lane_engine_identity import (
    FIXTURE_ENGINE, ROOT, EngineRepo, install_pool_baseline,
    isolated_environment, real_engine,
)
from test_cutover_guard import FLASH, G, PRO, work_kind
from test_cutover_rows import EX, baseline_path, config_home, pool_module, write_json, write_registry


def row_assurance(*args):
    return subprocess.run([sys.executable, str(ROOT / "scripts/row_assurance.py"), *args],
                          capture_output=True, text=True, timeout=120)


def test_c17_a_pro_first_review_order_is_skipped_as_not_runnable(real_engine, tmp_path):
    overlay = tmp_path / "overlay.json"
    overlay.write_text(json.dumps({"version": 1,
        "models": [{"id": PRO, "pool": "google-antigravity-gemini"}],
        "work_kinds": [{"id": "review", "models": [PRO, "openai-codex/gpt-6.1-sol"]}]}))
    result = subprocess.run([sys.executable, str(ROOT / "scripts/row_assurance.py"), "--work-kind", "hard_build",
                             "--builder", "claude-opus-5-5", "--config", str(overlay)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0 and result.stdout.strip() == "full-assurance", result.stdout + result.stderr


def test_c18_an_unknown_builder_family_is_never_full_assurance(real_engine):
    result = subprocess.run([sys.executable, str(ROOT / "scripts/row_assurance.py"), "--work-kind", "hard_build",
                             "--builder", "mystery/model-z"], capture_output=True, text=True, timeout=60)
    assert result.stdout.startswith("reduced-assurance:") and "mystery/model-z" in result.stdout
    assert "unknown" in result.stdout


# ---- C62: a guard without its identity file fails closed in the dispatchers ----------------------


def test_c62_the_dispatchers_refuse_when_the_identity_file_is_missing(tmp_path, real_engine):
    # Declared, so a guard that lost only its identity file would pass a non-Claude id: the
    # dispatchers (set -uo pipefail, no -e) refuse because the guard function is undefined.
    tree = tmp_path / "tree"
    shutil.copytree(ROOT / "scripts", tree / "scripts", ignore=shutil.ignore_patterns("tests", "__pycache__"))
    (tree / "scripts" / "model-identity.sh").unlink()
    marker = tmp_path / "marker"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("git", "omp", "codex", "gh"):
        (bin_dir / name).write_text(f'#!/bin/sh\necho "$0" >> {marker}\nexit 91\n')
        (bin_dir / name).chmod(0o755)
    job = tmp_path / "scratch" / "R"
    job.mkdir(parents=True)
    (job / "worktree").symlink_to(ROOT, target_is_directory=True)
    for name, text in (("brief-1.md", "brief"), ("pr-number.txt", "1\n"), ("findings-r1.md", "finding\n")):
        (job / name).write_text(text)
    env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", ROLL_MODEL=FLASH, ROLL_HOOK=str(job / "brief-1.md"))
    scratch = str(tmp_path / "scratch")
    for script, args in (("roll-queue.sh", ["--scratch", scratch, "R", "1"]),
                         ("roll-post-fix.sh", ["--scratch", scratch, "--repo", "example/repo", "R", "1"])):
        result = subprocess.run(["bash", str(tree / "scripts" / script), *args], capture_output=True, text=True, env=env)
        assert result.returncode == 2, (script, result.stderr)
        assert "model-identity.sh" in result.stderr, result.stderr
        # status 127 from the undefined guard function, then `|| exit 2`; not a refusal by the engine
        assert "model_selection_check" in result.stderr and "not found" in result.stderr, result.stderr
        assert not marker.exists(), "no gate, git or omp call before the refusal"


def test_p5_row_assurance_with_no_inventory_never_prints_full_assurance(real_engine):
    baseline_path().unlink()
    result = row_assurance("--work-kind", "docs", "--builder", "claude-opus-5-5")
    assert result.returncode == 3 and "full-assurance" not in result.stdout
    assert "pool_config_unconfigured: no inventory is configured" in result.stderr


def promoted_overlay(tmp_path):
    return write_json(tmp_path / "o.json", {"version": 1, "work_kinds": [
        {"id": "review", "models": ["xai-oauth/grok-4.7", "openai-codex/gpt-6.1-sol", "claude-sonnet-5-5"]}]})


def test_p17_promotion_over_the_baseline_order_labels_the_row(real_engine, tmp_path):
    write_registry()
    result = row_assurance("--work-kind", "review", "--builder", "claude-opus-5-5", "--config", str(promoted_overlay(tmp_path)))
    assert result.returncode == 0 and result.stdout.startswith("reduced-assurance:"), result.stdout + result.stderr
    assert "ranked above" in result.stdout, result.stdout


def test_p18_a_complete_overlay_with_no_baseline_completes_reduced(real_engine, tmp_path):
    baseline_path().unlink()
    complete = write_json(tmp_path / "complete.json", EX)
    result = row_assurance("--work-kind", "review", "--builder", "claude-opus-5-5", "--config", str(complete))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "promotion assurance unavailable without a configured baseline" in result.stdout, result.stdout


def test_p19_a_baseline_error_that_only_mentions_the_text_still_propagates(real_engine, tmp_path):
    broken = json.loads(json.dumps(EX))
    broken["models"].append({"id": "x/pool_config_unconfigured", "pool": "nosuch-pool_config_unconfigured"})
    write_json(baseline_path(), broken)
    # The overlay declares the pool the baseline's model names, so the first load succeeds and
    # only the baseline-alone reference load meets the dangling pool.
    repaired = json.loads(json.dumps(EX))
    repaired["pools"].append({"id": "nosuch-pool_config_unconfigured", "tier": "secondary", "billing": "quota", "windows": ["7d"]})
    complete = write_json(tmp_path / "complete.json", repaired)
    result = row_assurance("--work-kind", "review", "--builder", "claude-opus-5-5", "--config", str(complete))
    assert result.returncode == 3, result.stdout + result.stderr
    assert "nosuch-pool_config_unconfigured" in result.stderr and result.stdout == ""


def test_p20_a_baseline_reorder_is_not_a_promotion(real_engine):
    reordered = json.loads(json.dumps(EX))
    review = next(kind for kind in reordered["work_kinds"] if kind["id"] == "review")
    review["models"] = list(reversed(review["models"]))
    write_json(baseline_path(), reordered)
    write_registry()
    result = row_assurance("--work-kind", "review", "--builder", "claude-opus-5-5")
    assert result.stdout.strip() == "full-assurance", result.stdout + result.stderr


def test_p21_an_unreadable_baseline_refuses_naming_it_from_every_caller(real_engine):
    baseline_path().write_text("{", encoding="utf-8")
    write_registry()
    for result in (work_kind("--harness", "omp", "--work-kind", "docs"),
                   row_assurance("--work-kind", "docs", "--builder", "claude-opus-5-5")):
        assert result.returncode == 3, result.stderr
        assert "pool-defaults.json" in result.stderr and "unconfigured" not in result.stderr, result.stderr
    module = pool_module()
    with pytest.raises(module.PoolConfigError) as caught:
        module.load_pool_config(None, model_selection_guard=G)
    assert "pool-defaults.json" in str(caught.value) and "unconfigured" not in str(caught.value)


def test_c19_the_outside_reviewer_is_found_by_family_not_by_provider(tmp_path, isolated_environment):
    source = FIXTURE_ENGINE.replace(
        'return {"family": "mineral", "provider": "forge"}',
        'return {"family": "slate" if request["model"].startswith("forge::s") else "mineral", "provider": "forge"}')
    EngineRepo(tmp_path / "adapter", source=source)
    install_pool_baseline(config_home())
    write_json(tmp_path / "o.json", {"version": 1,
        "pools": [{"id": "forge-pool", "tier": "secondary", "billing": "quota", "windows": ["unmetered"]}],
        "models": [{"id": m, "pool": "forge-pool"} for m in ("forge::a1", "forge::a2", "forge::s1")],
        "work_kinds": [{"id": "review", "models": ["forge::s1", "forge::a2", "claude-sonnet-5-5"]},
                       {"id": "second_review", "models": ["forge::s1", "forge::a2", "claude-sonnet-5-5"]}]})
    outside = row_assurance("--work-kind", "docs", "--builder", "forge::a1", "--config", str(tmp_path / "o.json"))
    assert outside.stdout.strip() == "full-assurance", outside.stdout + outside.stderr
    write_json(tmp_path / "same.json", {"version": 1,
        "pools": [{"id": "forge-pool", "tier": "secondary", "billing": "quota", "windows": ["unmetered"]}],
        "models": [{"id": m, "pool": "forge-pool"} for m in ("forge::a1", "forge::a2", "forge::s1")],
        "work_kinds": [{"id": "review", "models": ["forge::a2", "claude-sonnet-5-5"]},
                       {"id": "second_review", "models": ["forge::a2", "claude-sonnet-5-5"]}]})
    same = row_assurance("--work-kind", "docs", "--builder", "forge::a1", "--config", str(tmp_path / "same.json"))
    assert same.stdout.startswith("reduced-assurance:"), same.stdout + same.stderr


