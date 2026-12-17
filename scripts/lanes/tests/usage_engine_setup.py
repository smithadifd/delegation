"""Pinned scratch adapter fixtures imported by lanes usage consumers.

`declare_scratch_engine(folder, config_home)` is the one shared declaration
fixture for launcher tests (OMP launch, re-arm, retire and the shell suites);
it is defined beside the identity fixtures and re-exported here, with its
sibling `install_pool_baseline(config_home)`. Shell suites run this file:
`python3 usage_engine_setup.py <folder> <config-home>` declares the engine, and
`python3 usage_engine_setup.py baseline <config-home>` installs the example
pool baseline.
"""

import runpy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))

from test_lane_engine_identity import (  # noqa: F401
    declare_scratch_engine, install_pool_baseline, isolated_environment, real_engine, pin_scratch_guard,
)


@pytest.fixture(autouse=True)
def _configured_usage_engine(real_engine):
    """Every importing test uses a pinned scratch adapter and an empty scratch root."""
    (Path.home() / ".omp/agent/sessions").mkdir(parents=True, exist_ok=True)
    return real_engine


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "pin-guard":
        pin_scratch_guard(sys.argv[2], sys.argv[3])
        sys.exit(0)
    if len(sys.argv) in (3, 4):
        close_config = Path(__file__).resolve().parent / "close_config.py"
        if close_config.is_file():
            runpy.run_path(str(close_config))["install"](sys.argv[2])
    if len(sys.argv) == 3 and sys.argv[1] == "baseline":
        install_pool_baseline(sys.argv[2])
    elif len(sys.argv) in (3, 4):
        declare_scratch_engine(sys.argv[1], sys.argv[2], guard_home=sys.argv[3] if len(sys.argv) == 4 else None)
    else:
        sys.exit("usage: usage_engine_setup.py <folder> <config-home> [guard-home] | baseline <config-home> | pin-guard <folder> <home>")
