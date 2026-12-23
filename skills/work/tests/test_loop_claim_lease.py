"""The loop's claim is a lease like the one ``ledger claim`` writes (SL37, SL47).

The heartbeat that renews it while a step runs is tested in test_loop_heartbeat.py.
"""
from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

import work_loop
from ledger import lease
from ledger.store import open_ledger

HOUR = 3600
ITEM = "it-1"


@pytest.fixture
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "ledger.db")
    with open_ledger(path) as lg:
        lg.append(kind="item.created", item_id=ITEM, idempotency_key="c1", harness="fixture",
                  payload={"type": "ticket", "title": "synthetic"})
    return path


def _states(db: str) -> list[dict]:
    with open_ledger(db, create=False) as lg:
        return [e.payload for e in lg.events(item_id=ITEM) if e.kind == "item.state"]


def _ready(db: str) -> list[str]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return [r[0] for r in conn.execute("SELECT item_id FROM v_ready")]
    finally:
        conn.close()


def _claim_at(db, monkeypatch, agent, seconds):
    real = lease.now
    monkeypatch.setenv("LEDGER_AGENT", agent)
    monkeypatch.setattr(lease, "now", lambda: real() + timedelta(seconds=seconds))
    try:
        work_loop._take_item(ITEM, db)
    finally:
        monkeypatch.setattr(lease, "now", real)


def _ledger_claim_expired(db, holder):
    """A `ledger claim` lease that ran out an hour ago."""
    with open_ledger(db) as lg:
        lg.append(kind="item.state", item_id=ITEM, idempotency_key="lc", harness="fixture",
                  payload={"status": "claimed", "owner": holder, "claim": holder,
                           "expires_at": lease.stamp(lease.now() - timedelta(hours=1))})


def test_loop_takeover_of_expired_ledger_claim_records_prior_holder(db, monkeypatch) -> None:
    _ledger_claim_expired(db, "alice")
    assert _ready(db) == [ITEM]
    _claim_at(db, monkeypatch, "bob", 0)
    latest = _states(db)[-1]
    assert latest["claim"] == "bob" and latest["prior_holder"] == "alice"
    assert "expires_at" in latest
    assert _ready(db) == []


def test_unrenewed_loop_claim_expires_once_its_lease_runs_out(db, monkeypatch) -> None:
    _claim_at(db, monkeypatch, "alice", -5 * HOUR)
    assert "expires_at" in _states(db)[-1]
    assert _ready(db) == [ITEM]
    _claim_at(db, monkeypatch, "bob", 0)
    latest = _states(db)[-1]
    assert latest["claim"] == "bob" and latest["prior_holder"] == "alice"


def test_bad_config_refuses_a_loop_claim_and_writes_nothing(db, monkeypatch, tmp_path) -> None:
    (tmp_path / "config.json").write_text("{not json")
    with pytest.raises(work_loop.WorkError, match="claim lease config refused") as refused:
        _claim_at(db, monkeypatch, "alice", 0)
    assert refused.value.code == work_loop.EXIT_USAGE
    (tmp_path / "config.json").write_text('{"claim_ttl_seconds": 0}')
    with pytest.raises(work_loop.WorkError, match="claim lease config refused"):
        _claim_at(db, monkeypatch, "alice", 0)
    assert _states(db) == []
    assert "loop.managed" not in _kinds(db)
    (tmp_path / "config.json").write_text('{"claim_ttl_seconds": 600}')
    _claim_at(db, monkeypatch, "alice", 0)
    assert lease.parse_stamp(_states(db)[-1]["expires_at"]) - lease.now() <= timedelta(seconds=600)


def test_live_claim_by_the_same_holder_is_rewritten_with_a_fresh_lease(db, monkeypatch) -> None:
    _claim_at(db, monkeypatch, "alice", 0)
    _claim_at(db, monkeypatch, "alice", HOUR)
    first, second = _states(db)
    assert second["claim"] == "alice" and "prior_holder" not in second
    assert second["expires_at"] > first["expires_at"]


def test_same_holder_expired_ledger_claim_is_rewritten_with_a_fresh_lease(db, monkeypatch) -> None:
    _ledger_claim_expired(db, "alice")
    _claim_at(db, monkeypatch, "alice", 0)
    assert len(_states(db)) == 2 and "expires_at" in _states(db)[-1]
    assert _ready(db) == []


def test_second_holder_cannot_replace_a_live_loop_claim(db, monkeypatch) -> None:
    _claim_at(db, monkeypatch, "alice", 0)
    with pytest.raises(work_loop.WorkError, match="already claimed by alice"):
        _claim_at(db, monkeypatch, "bob", 0)
    assert len(_states(db)) == 1


def test_public_record_claim_refuses_a_second_holder(db, monkeypatch) -> None:
    import json, subprocess, sys, os
    env = {**os.environ, "LEDGER_AGENT": "alice", "LEDGER_HARNESS": "pytest"}
    def rec(agent):
        return subprocess.run([sys.executable, str(work_loop.__file__), "--db", db, "record", ITEM, "claim"],
                              capture_output=True, text=True, env={**env, "LEDGER_AGENT": agent})
    assert rec("alice").returncode == 0
    refused = rec("bob")
    assert refused.returncode == 3, refused.stdout
    assert "already claimed by alice" in json.loads(refused.stdout)["error"]
    assert len(_states(db)) == 1


# The one-transaction take: the claim check, the claim and loop.managed commit
# together, and a same-holder `ledger claim` lease is rewritten with a fresh stamp.

def _cli(db: str, agent: str, *argv: str) -> tuple[int, dict]:
    import json, os, subprocess, sys
    env = {**os.environ, "LEDGER_AGENT": agent, "LEDGER_HARNESS": "pytest"}
    proc = subprocess.run([sys.executable, *argv], capture_output=True, text=True, env=env)
    return proc.returncode, (json.loads(proc.stdout) if proc.stdout.strip() else {})


def _ledger(db: str, agent: str, *argv: str) -> tuple[int, dict]:
    return _cli(db, agent, str(work_loop.LEDGER), "--json", "--db", db, *argv)


def _work(db: str, agent: str, *argv: str) -> tuple[int, dict]:
    return _cli(db, agent, str(work_loop.__file__), "--db", db, *argv)


def _kinds(db: str) -> list[str]:
    with open_ledger(db, create=False) as lg:
        return [e.kind for e in lg.events(item_id=ITEM)]


def _ready_at(db: str, seconds_from_now: int) -> list[str]:
    """v_ready as the database would read it ``seconds_from_now`` from now.

    The views read the clock through SQL ``strftime(..., 'now')``; this
    connection overrides that one call, so no test sleeps.
    """
    moment = lease.stamp(lease.now() + timedelta(seconds=seconds_from_now))

    def strftime(fmt, when):
        assert when == "now", when
        return moment

    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        conn.create_function("strftime", 2, strftime)
        return [r[0] for r in conn.execute("SELECT item_id FROM v_ready")]
    finally:
        conn.close()


def test_refused_loop_take_writes_nothing_and_the_holder_can_still_close(db) -> None:
    """F1: bob's loop take of alice's live `ledger claim` leaves the item exactly as it was."""
    code, _ = _ledger(db, "alice", "claim", ITEM)
    assert code == 0
    before = _kinds(db)
    code, refused = _work(db, "bob", "record", ITEM, "claim")
    assert code == 3, refused
    assert "already claimed by alice" in refused["error"]
    assert _kinds(db) == before
    assert "loop.managed" not in _kinds(db)
    code, nxt = _work(db, "bob", "next", ITEM)
    assert code == 0, nxt
    assert nxt["data"]["step"] != "build"
    code, closed = _ledger(db, "alice", "state", ITEM, "--status", "closed")
    assert code == 0, closed
    assert _states(db)[-1]["status"] == "closed"


def test_same_holder_lease_is_rewritten_with_the_loop_lease_by_the_loop_take(db) -> None:
    """G: alice's one-hour `ledger claim`, then alice's loop take: the loop's full lease replaces it."""
    code, _ = _ledger(db, "alice", "claim", ITEM, "--ttl", str(HOUR))
    assert code == 0
    assert "expires_at" in _states(db)[-1]
    assert _ready_at(db, 2 * HOUR) == [ITEM]  # the fixture's clock does move the views
    code, taken = _work(db, "alice", "record", ITEM, "claim")
    assert code == 0, taken
    latest = _states(db)[-1]
    assert latest["claim"] == "alice" and "expires_at" in latest
    assert _kinds(db).count("loop.managed") == 1
    assert _ready_at(db, 2 * HOUR) == []
    assert _ready_at(db, lease.DEFAULT_TTL_SECONDS + HOUR) == [ITEM]


def _ledger_in_process(db: str, monkeypatch, agent: str, seconds_from_now: int, *argv: str) -> tuple[int, dict]:
    """Run the ledger CLI in this process with ``lease.now`` moved, so a claim sees a later clock."""
    import io, json
    from contextlib import redirect_stdout
    from ledger.cli import main

    real = lease.now
    monkeypatch.setenv("LEDGER_AGENT", agent)
    monkeypatch.setenv("LEDGER_HARNESS", "pytest")
    monkeypatch.setattr(lease, "now", lambda: real() + timedelta(seconds=seconds_from_now))
    out = io.StringIO()
    try:
        with redirect_stdout(out):
            code = main(["--json", "--db", db, *argv])
    finally:
        monkeypatch.setattr(lease, "now", real)
    return code, json.loads(out.getvalue())


def test_holder_ledger_claim_after_the_loop_take_is_an_ordinary_lease(db, monkeypatch) -> None:
    """Loop take, then the same holder's `ledger claim --ttl 1`: the claim is that lease, and runs out."""
    code, taken = _work(db, "alice", "record", ITEM, "claim")
    assert code == 0, taken
    code, again = _ledger(db, "alice", "claim", ITEM, "--ttl", "1")
    assert code == 0, again
    latest = _states(db)[-1]
    assert latest["claim"] == "alice" and "expires_at" in latest
    assert _ready_at(db, 2 * HOUR) == [ITEM]
    code, took = _ledger_in_process(db, monkeypatch, "bob", 2 * HOUR, "claim", ITEM)
    assert code == 0, took
    latest = _states(db)[-1]
    assert latest["claim"] == "bob" and latest["prior_holder"] == "alice"


# A loop-managed item the loop released: a later `ledger claim` is an ordinary
# lease, renewed with its stamp and taken over once it runs out.

def _released_then_claimed(db: str, holder: str) -> None:
    code, taken = _work(db, "alice", "record", ITEM, "claim")
    assert code == 0, taken
    code, released = _ledger(db, "alice", "state", ITEM, "--status", "open")
    assert code == 0, released
    code, claimed = _ledger(db, holder, "claim", ITEM, "--ttl", "1")
    assert code == 0, claimed
    assert _states(db)[-1]["claim"] == holder and "expires_at" in _states(db)[-1]


def test_renewed_claim_on_a_released_loop_item_keeps_its_lease(db, monkeypatch) -> None:
    """Released loop item, carol's `ledger claim --ttl 1`, renewed: it still expires and bob takes over."""
    _released_then_claimed(db, "carol")
    code, renewed = _ledger(db, "carol", "claim", ITEM, "--ttl", "1")
    assert code == 0, renewed
    latest = _states(db)[-1]
    assert latest["claim"] == "carol" and "expires_at" in latest
    assert _ready_at(db, 2 * HOUR) == [ITEM]
    code, took = _ledger_in_process(db, monkeypatch, "bob", 2 * HOUR, "claim", ITEM)
    assert code == 0, took
    latest = _states(db)[-1]
    assert latest["claim"] == "bob" and latest["prior_holder"] == "carol"


def test_other_holder_takeover_of_a_released_loop_item_keeps_its_lease(db, monkeypatch) -> None:
    """Bob takes over carol's expired lease on a once-loop-managed item: bob's claim is a lease too."""
    _released_then_claimed(db, "carol")
    code, took = _ledger_in_process(db, monkeypatch, "bob", 2 * HOUR, "claim", ITEM, "--ttl", "60")
    assert code == 0, took
    latest = _states(db)[-1]
    assert latest["claim"] == "bob" and latest["prior_holder"] == "carol"
    assert "expires_at" in latest
    assert _ready_at(db, 3 * HOUR) == [ITEM]


def test_claim_of_a_holderless_loop_claim_is_stamped(db) -> None:
    """An unstamped claim with no holder on a loop item: bob's `ledger claim` is a lease, not the loop's."""
    code, taken = _work(db, "alice", "record", ITEM, "claim")
    assert code == 0, taken
    code, bare = _ledger(db, "alice", "state", ITEM, "--status", "claimed")
    assert code == 0, bare
    assert "claim" not in _states(db)[-1] and "owner" not in _states(db)[-1]
    code, claimed = _ledger(db, "bob", "claim", ITEM, "--ttl", "60")
    assert code == 0, claimed
    latest = _states(db)[-1]
    assert latest["claim"] == "bob" and "expires_at" in latest
    assert _ready_at(db, 2 * HOUR) == [ITEM]
