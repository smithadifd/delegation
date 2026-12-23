"""Suite-wide isolation fixtures for session-handoff tests."""

import os
import runpy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "lanes"))


_origin_env = pytest.MonkeyPatch()


def pytest_configure(config):
    """Configure historical ORIGIN fixtures before importing gate consumers."""
    _origin_env.setenv("ORIGIN_PERSON", "Andrew")
    runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts/lanes/tests/close_config.py"))["configure"](config)


def pytest_unconfigure(config):
    _origin_env.undo()


@pytest.fixture(autouse=True)
def _no_inherited_ledger(monkeypatch):
    """Keep a developer's LEDGER_DB away from every close this suite runs.

    `delivery.py` and `row_state_writeback.py` append to the ledger that
    variable names. A test that wants a ledger passes its own temp DB.
    """
    monkeypatch.delenv("LEDGER_DB", raising=False)
