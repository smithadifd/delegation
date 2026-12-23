"""The loop stamps and holds as the composed actor, as the CLI does (SL38).

With LEDGER_OPERATOR and LEDGER_AGENT both set, ``ledger`` writes as
``<operator>/<agent>``; the loop must take, hold and stamp under that same
name, or the seat's own ``ledger claim`` is refused as another holder.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

import work_loop
from ledger.store import open_ledger

ITEM = "it-1"


@pytest.fixture
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "ledger.db")
    with open_ledger(path) as lg:
        lg.append(kind="item.created", item_id=ITEM, idempotency_key="c1", harness="fixture",
                  payload={"type": "ticket", "title": "synthetic"})
    return path


def _env(operator: str | None, agent: str | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("LEDGER_OPERATOR", "LEDGER_AGENT")}
    env["LEDGER_HARNESS"] = "pytest"
    if operator is not None:
        env["LEDGER_OPERATOR"] = operator
    if agent is not None:
        env["LEDGER_AGENT"] = agent
    return env


def _run(env: dict[str, str], *argv: str) -> tuple[int, dict]:
    proc = subprocess.run([sys.executable, *argv], capture_output=True, text=True, env=env)
    return proc.returncode, (json.loads(proc.stdout) if proc.stdout.strip() else {"stderr": proc.stderr})


def _work(db: str, env: dict[str, str], *argv: str) -> tuple[int, dict]:
    return _run(env, str(work_loop.__file__), "--db", db, *argv)


def _ledger(db: str, env: dict[str, str], *argv: str) -> tuple[int, dict]:
    return _run(env, str(work_loop.LEDGER), "--json", "--db", db, *argv)


def _states(db: str) -> list[dict]:
    with open_ledger(db, create=False) as lg:
        return [e.payload for e in lg.events(item_id=ITEM) if e.kind == "item.state"]


def _loop_rows(db: str) -> list[dict]:
    """The loop's own events (``loop.*``) for the item, as v_events reads them."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(
            "SELECT kind, actor, operator FROM v_events WHERE item_id = ? AND kind LIKE 'loop.%'"
            " ORDER BY id", (ITEM,))]
    finally:
        conn.close()


def test_loop_holds_as_the_composed_actor_and_the_same_seats_ledger_claim_restamps(db) -> None:
    env = _env("alice", "seat-1")
    code, out = _work(db, env, "record", ITEM, "claim")
    assert code == 0, out
    assert _states(db)[-1]["claim"] == "alice/seat-1"
    code, out = _ledger(db, env, "claim", ITEM)
    assert code == 0, out
    latest = _states(db)[-1]
    assert latest["owner"] == "alice/seat-1" and latest["claim"] == "alice/seat-1"


def test_loop_events_read_the_operator_in_v_events(db) -> None:
    code, out = _work(db, _env("alice", "seat-1"), "record", ITEM, "claim")
    assert code == 0, out
    rows = _loop_rows(db)
    assert rows, rows
    assert all(r["actor"] == "alice/seat-1" and r["operator"] == "alice" for r in rows), rows


def test_no_operator_keeps_the_bare_agent_as_holder_and_actor(db) -> None:
    env = _env(None, "seat-1")
    code, out = _work(db, env, "record", ITEM, "claim")
    assert code == 0, out
    assert _states(db)[-1]["claim"] == "seat-1"
    rows = _loop_rows(db)
    assert rows and all(r["actor"] == "seat-1" and r["operator"] == "" for r in rows), rows
    code, out = _ledger(db, env, "claim", ITEM)
    assert code == 0, out


@pytest.mark.parametrize("operator, agent", [("a/b", "seat-1"), ("alice", "seat/1")])
def test_a_slash_in_either_part_is_refused_and_the_loop_writes_nothing(db, operator, agent) -> None:
    code, out = _work(db, _env(operator, agent), "record", ITEM, "claim")
    assert code == 3, out
    assert "must not contain '/'" in out["error"], out
    assert _loop_rows(db) == []


@pytest.mark.parametrize("operator, agent, part", [
    ("a/b", "seat-1", "LEDGER_OPERATOR"),
    ("alice", "seat/1", "LEDGER_AGENT"),
])
def test_the_loops_own_guard_refuses_a_slash_in_either_part(monkeypatch, operator, agent, part) -> None:
    # The end-to-end test above is answered by the ``ledger card`` subprocess,
    # which refuses the same environment before the loop composes its actor.
    # Calling the loop's own functions here proves its refusal on its own.
    monkeypatch.setenv("LEDGER_OPERATOR", operator)
    monkeypatch.setenv("LEDGER_AGENT", agent)
    for call in (work_loop.loop_actor, work_loop.attribution):
        with pytest.raises(work_loop.WorkError) as caught:
            call()
        assert f"{part} must not contain '/'" in str(caught.value), (call.__name__, str(caught.value))
        assert caught.value.code == work_loop.EXIT_REFUSED, call.__name__
