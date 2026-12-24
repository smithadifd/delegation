"""Configure the person named by historical ORIGIN fixtures before collection."""

from pathlib import Path
import runpy

import pytest


_origin_env = pytest.MonkeyPatch()


def pytest_configure(config):
    _origin_env.setenv("ORIGIN_PERSON", "Andrew")
    runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts/lanes/tests/close_config.py"))["configure"](config)


def pytest_unconfigure(config):
    _origin_env.undo()
