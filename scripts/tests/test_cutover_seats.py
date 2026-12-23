"""Private seat consumers of the cutover guard and pool configuration."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess

from test_lane_engine_identity import (
    FIXTURE_ENGINE, ROOT, EngineRepo, install_pool_baseline,
    isolated_environment, real_engine,
)
from test_cutover_guard import PRO
from test_cutover_rows import baseline_path, config_home


def seat(*args, extra=()):
    base = Path(os.environ["HOME"])
    (base / "cwd").mkdir(parents=True, exist_ok=True)
    (base / "brief.md").write_text("brief\n")
    return subprocess.run(
        [str(ROOT / "scripts/launch-seat.sh"), "--kind", "CHART", "--harness", "omp", *args, "--thinking", "high",
         "--cwd", str(base / "cwd"), "--brief", str(base / "brief.md"), "--scratch", str(base / "scr"),
         "--name", "D1", "--dry-run", "--no-watch", "--no-census", "--ready-timeout", "0", *extra],
        capture_output=True, text=True, timeout=120)


def test_p4_a_seat_launch_with_no_inventory_refuses_before_any_spawn(real_engine):
    baseline_path().unlink()
    result = seat("--work-kind", "docs")
    assert result.returncode == 2 and "launch_seat_pool_config_invalid" in result.stderr, result.stderr
    assert "DRY-RUN" not in result.stdout


def test_c37_a_pro_seat_launch_refuses_before_any_plan_line(real_engine):
    result = seat("--model", PRO)
    assert result.returncode == 2 and "gemini_pro_refused" in result.stderr, result.stderr
    assert "DRY-RUN" not in result.stdout, "no launch plan may print for a refused model"


def test_c63_the_seat_launcher_maps_them_the_same_way(real_engine, tmp_path):
    (config_home() / "harness-core" / "second-family-engine.json").unlink()
    undeclared = seat("--work-kind", "review")
    assert undeclared.returncode == 2 and "launch_seat_pool_config_invalid" in undeclared.stderr, undeclared.stderr
    EngineRepo(tmp_path / "failing", source=FIXTURE_ENGINE.replace(
        'return {"surfaces": ["quartz"], "driving_surface": "quartz"}', 'raise ValueError("surfaces down")'))
    install_pool_baseline(config_home())
    failing = seat("--work-kind", "review")
    assert failing.returncode == 2 and "launch_seat_work_kind_unresolved" in failing.stderr, failing.stderr


