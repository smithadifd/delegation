"""Import the flat `triage_wave` module without packaging the skill tree.

Same shape as `skills/triage-ticket/tests/conftest.py`: the skill directory
goes on `sys.path` so `import triage_wave` works. The historical ORIGIN
fixtures configure their person before collection; production has no default.
The suite's own fixtures build real files in `tmp_path` and inject real sibling
modules (`readiness_gate`, `triage_taxonomy`), so a test crosses exactly the
seams a caller crosses.
"""

import runpy
import sys
from pathlib import Path

import pytest

SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_DIR))


_origin_env = pytest.MonkeyPatch()


def pytest_configure(config):
    """Configure historical ORIGIN fixtures before importing gate consumers."""
    _origin_env.setenv("ORIGIN_PERSON", "Andrew")
    runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts/lanes/tests/close_config.py"))["configure"](config)


def pytest_unconfigure(config):
    _origin_env.undo()
