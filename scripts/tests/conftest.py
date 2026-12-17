"""Shared setup for the scripts/tests suites.

launch-seat.sh refuses a launch when the volume under its scratch has less free
space than its floor (30 GB by default). No test here may depend on how full the
runner's disk is, so for the whole session every launch reads free space from a
df stub that reports 100 GB available, and the floor is left at its default. A
test that exercises the floor itself sets LAUNCH_SEAT_DF, LAUNCH_SEAT_DISK_FLOOR_GB
or --disk-floor explicitly, which wins over this default.

A seat exports its live cleanup registry as CLEANUP_ITEMS_REGISTRY and
CLEANUP_SEAT, and every script that registers a worktree it creates (roll-dispatch.sh)
appends to that file when both are set. A test run inside a seat must never
reach it, so both variables are removed from os.environ for the length of each
test and no subprocess inherits them. A test that wants a registry sets both
itself, to a file inside its own temp dir.

A seat shell exports LEDGER_DB, the home ledger, and has the real ledger-hooks
plugin on PATH. With LEDGER_DB set, `scripts/review` writes each receipt it
publishes to that ledger (scripts/review_records.py), and several tests pass
os.environ through to the script. So LEDGER_DB is removed from os.environ for
the length of each test too, and no subprocess inherits it; a test that
wants a ledger sets LEDGER_DB itself, to a database inside its own temp dir.
The seat's LEDGER_HARNESS, LEDGER_AGENT, LEDGER_SESSION, LEDGER_MODEL and
LEDGER_OPERATOR are removed as well: inherited identity can make a ledger
write pass locally but fail in CI, or attribute a test event to the live seat.
A test that writes to a ledger sets the identity it needs itself.
"""

from __future__ import annotations

import os
import runpy
import shutil
import tempfile
from pathlib import Path

import pytest

CLEANUP_ENV = ("CLEANUP_ITEMS_REGISTRY", "CLEANUP_SEAT")
# The home ledger and identity a seat shell names; see the module docstring.
LEDGER_ENV = (
    "LEDGER_DB",
    "LEDGER_HARNESS",
    "LEDGER_AGENT",
    "LEDGER_SESSION",
    "LEDGER_MODEL",
    "LEDGER_OPERATOR",
)

_STUB_DIR: Path | None = None

_DF_STUB = """#!/bin/sh
printf 'Filesystem 1K-blocks Used Available Capacity Mounted on\n'
printf '/dev/disk 209715200 20000000 104857600 10%% /\n'
"""


def pytest_configure(config) -> None:
    close_config = Path(__file__).resolve().parents[2] / "scripts/lanes/tests/close_config.py"
    if close_config.is_file():
        runpy.run_path(str(close_config))["configure"](config)
    global _STUB_DIR
    _STUB_DIR = Path(tempfile.mkdtemp(prefix="launch-seat-df-"))
    df = _STUB_DIR / "df"
    df.write_text(_DF_STUB, encoding="utf-8")
    df.chmod(0o755)
    os.environ["LAUNCH_SEAT_DF"] = str(df)
    os.environ.pop("LAUNCH_SEAT_DISK_FLOOR_GB", None)


def pytest_unconfigure(config) -> None:
    if _STUB_DIR is not None:
        shutil.rmtree(_STUB_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def _no_inherited_cleanup_registry(monkeypatch):
    for name in CLEANUP_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_inherited_ledger(monkeypatch):
    for name in LEDGER_ENV:
        monkeypatch.delenv(name, raising=False)
