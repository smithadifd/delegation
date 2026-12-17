"""`skills/_lib/pool_config.py` read through the toolkit's
`scripts/work_kind_model.py` and `skills/_lib/model-registry.json`.

These cases run or read toolkit files outside the vendored core, so they
stay with the toolkit; the pool-config cases that need only the module are in
test_pool_config.py, which travels with it.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
import pytest

pytestmark = pytest.mark.usefixtures("pool_environment")


LIB_DIR = Path(__file__).resolve().parents[1]
GUARD = LIB_DIR.parents[1] / "scripts" / "model-selection.sh"
MODULE_PATH = LIB_DIR / "pool_config.py"


def _load_module():
    """Load by explicit path, the same shape the other modules in this
    directory are loaded with — `skills/_lib/` is never on `sys.path`."""
    spec = importlib.util.spec_from_file_location("pool_config_under_test", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


pool_config = _load_module()


def write_json(path, document):
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_work_kind_model_prints_dated_policy(tmp_path, registry_baseline):
    override = write_json(tmp_path / "policy.json", {
        "overrides": [{"pool": "openai-codex", "policy": "protect",
                       "until": "2026-10-02", "source": "quota review"}],
    })
    script = LIB_DIR.parents[1] / "scripts" / "work_kind_model.py"
    command = [sys.executable, "-I", str(script), "--work-kind", "hard_build",
               "--harness", "omp", "--config", str(override), "--as-of"]
    active = subprocess.run(command + ["2026-10-02"], capture_output=True, text=True)
    expired = subprocess.run(command + ["2026-10-03"], capture_output=True, text=True)
    assert active.returncode == 0 and "policy=protect" in active.stdout, (
        f"active override policy must be printed: {active.stdout} {active.stderr}"
    )
    assert expired.returncode == 0 and "policy=pace" in expired.stdout, (
        f"expired override must print base policy: {expired.stdout} {expired.stderr}"
    )


def test_work_kind_model_rejects_noncanonical_as_of():
    script = LIB_DIR.parents[1] / "scripts" / "work_kind_model.py"
    result = subprocess.run(
        [sys.executable, "-I", str(script), "--work-kind", "hard_build",
         "--harness", "omp", "--as-of", "20261002"],
        capture_output=True, text=True,
    )
    assert result.returncode == 3, f"non-canonical --as-of must fail: {result.stdout} {result.stderr}"
    assert "as_of must be an ISO date" in result.stderr, result.stderr


def test_the_shipped_files_name_no_retired_pool_id():
    for name in ("pool-defaults.json", "model-registry.json"):
        text = (LIB_DIR / name).read_text(encoding="utf-8")
        assert "opencode" not in text.lower(), (
            f"{name} still names a retired opencode-go pool, pool placement or model"
        )
    pool_config.load_pool_config(None, model_selection_guard=GUARD)
