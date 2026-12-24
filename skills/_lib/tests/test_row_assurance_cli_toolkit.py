"""`scripts/row_assurance.py`, run as a command.

The label logic is in `skills/_lib/pool_config.py` and is tested in
test_pool_config_assurance_toolkit.py. These cases run the real command, which
is not lanes code, against the same configuration fixtures.
"""

import subprocess
import sys
from pathlib import Path
import pytest

pytestmark = pytest.mark.usefixtures("pool_environment")

LIB_DIR = Path(__file__).resolve().parents[1]
GUARD = LIB_DIR.parents[1] / "scripts" / "model-selection.sh"
ROOT = LIB_DIR.parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pool_config_toolkit"
CLI = ROOT / "scripts" / "row_assurance.py"
BUILDER = "claude-opus-5-5"


def test_claude_only_config_label_never_produces_a_refusal_exit():
    cli = subprocess.run(
        [sys.executable, str(CLI), "--work-kind", "hard_build", "--builder", BUILDER,
         "--config", str(FIXTURES / "claude-only.json")],
        capture_output=True, text=True,
    )
    assert cli.returncode == 0, "the label must never produce a refusal exit"
    assert cli.stdout.startswith("reduced-assurance: ")
    assert cli.stdout.count("\n") == 1, "the reason is one line"


def test_two_family_config_prints_full_assurance():
    cli = subprocess.run(
        [sys.executable, str(CLI), "--work-kind", "hard_build", "--builder", BUILDER],
        capture_output=True, text=True,
    )
    assert cli.returncode == 0 and cli.stdout.strip() == "full-assurance"
