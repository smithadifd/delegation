"""Configure the person named by historical ORIGIN fixtures before collection.

Those fixtures and their tests are outside the lanes package, so the name they
use is read from `origin_person.txt` beside this file, which the package does
not carry. A tree without that file sets nothing.
"""

import json
import runpy
import sys
from pathlib import Path

import pytest


_origin_env = pytest.MonkeyPatch()


def pytest_configure(config):
    person = Path(__file__).with_name("origin_person.txt")
    if person.is_file():
        _origin_env.setenv("ORIGIN_PERSON", person.read_text(encoding="utf-8").strip())
    runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts/lanes/tests/close_config.py"))["configure"](config)


def pytest_unconfigure(config):
    _origin_env.undo()


def _identity_fixtures():
    scripts_tests = Path(__file__).resolve().parents[3] / "scripts" / "tests"
    if str(scripts_tests) not in sys.path:
        sys.path.insert(0, str(scripts_tests))
    import test_lane_engine_identity

    return test_lane_engine_identity


@pytest.fixture
def pool_environment(tmp_path, monkeypatch):
    """A sandbox config home holding the example pool baseline and a declared
    scratch engine, as `XDG_CONFIG_HOME`.

    Every configured pool load reads the retired-pool rule through the engine,
    so a test that loads a pool configuration needs both. The person's own
    config folder is never read.
    """
    identity = _identity_fixtures()
    xdg = tmp_path / "pool-environment-xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    identity.declare_scratch_engine(tmp_path / "engine-fixture", xdg)
    identity.install_pool_baseline(xdg)
    return xdg


@pytest.fixture
def registry_baseline(pool_environment):
    """Synthetic qualifications for pool-selection tests, never a host file."""
    pools = json.loads(_identity_fixtures().POOL_BASELINE_EXAMPLE.read_text())
    records = []
    for model in pools["models"]:
        model_id = model["id"]
        provider = model_id.split("/", 1)[0] if "/" in model_id else "anthropic"
        records.append({
            "id": model_id, "family": provider, "provider": provider, "billing": "quota",
            "data_use": {"decision": None, "source": "test", "as_of": "2026-10-23"},
            "jobs": {
                kind["id"]: {"status": "qualified", "as_of": "2026-10-23", "card": None}
                for kind in pools["work_kinds"] if model_id in kind["models"]
            },
            "cards": [],
        })
    baseline = pool_environment / "harness-core" / "model-registry-defaults.json"
    baseline.write_text(json.dumps({"version": 1, "models": records}), encoding="utf-8")
    return baseline
