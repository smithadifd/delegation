"""Neutral exported fixtures and opt-in complete pytest lifecycle accounting."""
import json
import os
from pathlib import Path
import runpy
import sys
import uuid

import pytest

ROOT = Path(__file__).resolve().parent
_SESSION = uuid.uuid4().hex
# Bound at import: a test that patches os.open, os.write or os.close never
# reaches a lifecycle record write.
_OPEN, _WRITE, _CLOSE = os.open, os.write, os.close


def _event(stage, **values):
    channel = os.environ.get("LANES_TEST_EVENTS")
    if channel:
        record = dict(event=stage, session=_SESSION, kind="pytest", **values)
        data = (json.dumps(record, separators=(",", ":")) + "\n").encode()
        fd = _OPEN(channel, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            if _WRITE(fd, data) != len(data):
                raise OSError("short lifecycle write")
        finally:
            _CLOSE(fd)


def pytest_configure(config):
    runpy.run_path(str(ROOT / "scripts/lanes/tests/close_config.py"))["configure"](config)


def pytest_sessionstart(session):
    args = session.config.args
    path = Path(args[0]).resolve().relative_to(ROOT).as_posix() if len(args) == 1 else None
    _event("start", path=path)


def pytest_collection_finish(session):
    _event("collected", ids=[item.nodeid for item in session.items])


def pytest_collectreport(report):
    if report.outcome != "passed":
        _event("collection_error", id=report.nodeid, outcome=report.outcome)


def pytest_deselected(items):
    _event("deselected", ids=[item.nodeid for item in items])


def pytest_runtest_logreport(report):
    _event("report", id=report.nodeid, phase=report.when, outcome=report.outcome,
           wasxfail=bool(getattr(report, "wasxfail", False)))


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    _event("finish", returncode=int(exitstatus))


def _identity_fixtures():
    scripts_tests = ROOT / "scripts/tests"
    if str(scripts_tests) not in sys.path:
        sys.path.insert(0, str(scripts_tests))
    import test_lane_engine_identity
    return test_lane_engine_identity


@pytest.fixture
def pool_environment(tmp_path, monkeypatch):
    """Declare a scratch engine and example pool baseline, never host inputs."""
    identity = _identity_fixtures()
    xdg = tmp_path / "pool-environment-xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    identity.declare_scratch_engine(tmp_path / "engine-fixture", xdg)
    identity.install_pool_baseline(xdg)
    return xdg


@pytest.fixture
def registry_baseline(pool_environment):
    """Synthetic qualifications for every example model/work-kind pair."""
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
    baseline = pool_environment / "harness-core/model-registry-defaults.json"
    baseline.write_text(json.dumps({"version": 1, "models": records}), encoding="utf-8")
    return baseline
