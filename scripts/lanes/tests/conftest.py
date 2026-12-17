"""Suite-wide import setup and ledger isolation for lanes tests."""

import runpy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def pytest_configure(config):
    close_config = Path(__file__).resolve().parent / "close_config.py"
    if close_config.is_file():
        runpy.run_path(str(close_config))["configure"](config)


@pytest.fixture(autouse=True)
def _no_inherited_ledger(monkeypatch):
    """Keep the developer's ledger out of offline lanes tests."""
    monkeypatch.delenv("LEDGER_DB", raising=False)
