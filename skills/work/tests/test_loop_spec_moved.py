"""The work loop names a spec that moved past its claim (LC3).

The loop's take stamps the item's current spec version on its claim; when a
newer spec lands, each of ``work_loop next``, ``run`` and ``record`` prints
``spec moved: vN → vM`` on stderr, and stdout stays the JSON envelope. One
test per command checks the exact line after the spec moved, and its
absence before.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import work_loop
from ledger.store import open_ledger
from ledger.verbs.spec import set_spec

ITEM = "it-1"


@pytest.fixture
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "ledger.db")
    with open_ledger(path) as lg:
        lg.append(kind="item.created", item_id=ITEM, idempotency_key="c1", harness="fixture",
                  payload={"type": "ticket", "title": "synthetic"})
    return path


def _work(db: str, *argv: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("LEDGER_OPERATOR", "LEDGER_AGENT", "WORK_RUNNER")}
    env["LEDGER_HARNESS"] = "pytest"
    return subprocess.run(
        [sys.executable, str(work_loop.__file__), "--db", db, *argv],
        capture_output=True, text=True, env=env,
    )


def _spec(db: str, body: str) -> None:
    with open_ledger(db) as lg:
        set_spec(lg, ITEM, {"title": "Spec", "body_md": body}, harness="fixture")


def test_loop_take_stamps_the_spec_and_next_prints_the_moved_line(db) -> None:
    _spec(db, "first body")
    proc = _work(db, "record", ITEM, "claim")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "spec moved" not in proc.stderr
    with open_ledger(db, create=False) as lg:
        claim = lg.events(item_id=ITEM, kind="item.state")[-1]
    assert claim.payload["spec_version"] == 1

    proc = _work(db, "next", ITEM)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "spec moved" not in proc.stderr

    _spec(db, "second body")
    proc = _work(db, "next", ITEM)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stderr.splitlines() == ["spec moved: v1 → v2"]
    out = json.loads(proc.stdout)
    assert out["data"]["card"]["spec_moved"] == "spec moved: v1 → v2"


def test_run_prints_the_moved_line(db) -> None:
    _spec(db, "first body")
    proc = _work(db, "record", ITEM, "claim")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    proc = _work(db, "run", ITEM, "--max-steps", "0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "spec moved" not in proc.stderr

    _spec(db, "second body")
    proc = _work(db, "run", ITEM, "--max-steps", "0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stderr.splitlines() == ["spec moved: v1 → v2"]
    out = json.loads(proc.stdout)
    assert out["data"]["stopped_at"] != "refused", out
    assert out["data"]["card"]["spec_moved"] == "spec moved: v1 → v2"


def test_record_prints_the_moved_line(db) -> None:
    _spec(db, "first body")
    proc = _work(db, "record", ITEM, "claim")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # A session-mode run opens the build intent and stops for the session's
    # build; recording that build is a record that keeps the v1 claim.
    proc = _work(db, "run", ITEM)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout)["data"]["stopped_at"] == "build"

    _spec(db, "second body")
    proc = _work(db, "record", ITEM, "built", "--pr", "org/repo#1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stderr.splitlines() == ["spec moved: v1 → v2"]
    out = json.loads(proc.stdout)
    assert out["data"]["recorded"] == "built"
