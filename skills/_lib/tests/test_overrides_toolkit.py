"""The toolkit's work-kind selector reading the shared overrides loader.

This case runs scripts/work_kind_model.py, so it stays with the toolkit; the
loader's own cases are in test_overrides.py, which travels with it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
import pytest

pytestmark = pytest.mark.usefixtures("pool_environment")


LIB_DIR = Path(__file__).resolve().parents[1]
GUARD = LIB_DIR.parents[1] / "scripts" / "model-selection.sh"
WORK_KIND_MODEL_PATH = LIB_DIR.parents[1] / "scripts" / "work_kind_model.py"


def _env(home: Path, *, xdg: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    if xdg is None:
        env.pop("XDG_CONFIG_HOME", None)
    else:
        env["XDG_CONFIG_HOME"] = str(xdg)
    return env


def _run_selector(home: Path, *, xdg: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(WORK_KIND_MODEL_PATH), "--work-kind", "mechanical_build",
         "--harness", "omp"],
        capture_output=True,
        text=True,
        env=_env(home, xdg=xdg),
        timeout=30,
    )


def test_selector_labels_baseline_and_overlay_as_override(tmp_path, registry_baseline):
    home = tmp_path / "home"
    xdg = registry_baseline.parent.parent
    before = _run_selector(home, xdg=xdg)
    config_dir = xdg / "claude-toolkit"
    config_dir.mkdir(parents=True)
    (config_dir / "pool-config.json").write_text(
        json.dumps({"disabled_pools": ["xai-grok"]}), encoding="utf-8"
    )
    after = _run_selector(home, xdg=xdg)

    assert before.returncode == after.returncode == 0, before.stderr + after.stderr
    # The label reads the provenance of what was loaded: the installed pool
    # baseline alone is already an instance override, and so is an overlay.
    assert "config=override" in before.stdout, before.stdout
    assert "config=override" in after.stdout, after.stdout
    assert before.stdout != after.stdout, "the overlay disabling a pool must change the pick"
