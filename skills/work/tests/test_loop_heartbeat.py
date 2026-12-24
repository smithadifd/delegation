"""The work loop renews its claim while a step runs (SL47).

The loop's take stamps a lease like ``ledger claim``; ``ClaimHeartbeat``
renews it through ``loop.record_progress`` at ``ttl / HEARTBEATS_PER_TTL``
for as long as a build, review or merge step runs. Nothing here sleeps for a
lease: ``lease.now`` is a test clock, and the heartbeat's wait is a ticker
the fake step releases one beat at a time.
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
import uuid
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path

import pytest

import work_loop
from ledger import lease
from ledger import loop as ledger_loop
from ledger.store import open_ledger

ITEM = "it-1"
TTL = lease.DEFAULT_TTL_SECONDS
INTERVAL = TTL / work_loop.HEARTBEATS_PER_TTL
TICK_TIMEOUT = 2.0
PR = "https://example.invalid/synthetic/pull/1"


class Clock:
    """``lease.now`` for the test: real time plus an offset the test moves."""

    def __init__(self) -> None:
        self.base = lease.now()
        self.offset = 0.0

    def __call__(self):
        return self.base + timedelta(seconds=self.offset)

    def advance(self, seconds: float) -> None:
        self.offset += seconds


class Ticker:
    """The heartbeat's wait: one beat per ``tick``, released by the fake step."""

    def __init__(self) -> None:
        self.go = threading.Semaphore(0)
        self.idle = threading.Semaphore(0)
        self.intervals: list[float] = []

    def wait(self, stop: threading.Event, interval: float) -> bool:
        self.intervals.append(interval)
        self.idle.release()
        while True:
            if self.go.acquire(timeout=0.005):
                return False
            if stop.is_set():
                return True

    def tick(self, *, settle: bool = True) -> bool:
        """Release one beat; with ``settle``, return once it has been written."""
        if not self.idle.acquire(timeout=TICK_TIMEOUT):
            return False
        self.go.release()
        if not settle:
            return True
        if not self.idle.acquire(timeout=TICK_TIMEOUT):
            return False
        self.idle.release()
        return True


@pytest.fixture
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "ledger.db")
    with open_ledger(path) as lg:
        lg.append(kind="item.created", item_id=ITEM, idempotency_key="c1", harness="fixture",
                  payload={"type": "ticket", "title": "synthetic"})
    return path


@pytest.fixture
def clock(monkeypatch) -> Clock:
    moving = Clock()
    monkeypatch.setattr(lease, "now", moving)
    return moving


@pytest.fixture
def ticker(monkeypatch) -> Ticker:
    fake = Ticker()
    monkeypatch.setattr(work_loop, "_heartbeat_wait", fake.wait)
    return fake


@pytest.fixture
def alice(monkeypatch) -> None:
    monkeypatch.setenv("LEDGER_AGENT", "alice")
    monkeypatch.setenv("LEDGER_HARNESS", "pytest")


def _events(db: str, kind: str) -> list:
    with open_ledger(db, create=False) as lg:
        return [e for e in lg.events(item_id=ITEM) if e.kind == kind]


def _lease(db: str) -> dict | None:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM v_leases WHERE item_id = ?", (ITEM,)).fetchone()
        return None if row is None else dict(row)
    finally:
        conn.close()


def _ready_now(db: str, clock: Clock) -> list[str]:
    """v_ready read at the test clock's moment (the views read SQL 'now')."""
    moment = lease.stamp(clock())

    def strftime(fmt, when):
        assert when == "now", when
        return moment

    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        conn.create_function("strftime", 2, strftime)
        return [r[0] for r in conn.execute("SELECT item_id FROM v_ready")]
    finally:
        conn.close()


def _take_as(db: str, holder: str):
    """Another loop's take at the test clock: the claim event, or ClaimRefused."""
    with open_ledger(db) as lg:
        return ledger_loop.take_item(
            lg, ITEM, holder,
            idempotency_key=f"loop:{ITEM}:managed",
            claim_key=f"loop:{ITEM}:projection:claimed:{uuid.uuid4().hex}",
        )


def _try_take_as(db: str, holder: str) -> str:
    try:
        event = _take_as(db, holder)
    except lease.ClaimRefused as exc:
        return f"refused: {exc}"
    return f"taken: prior_holder={event.payload.get('prior_holder')}"


def _fake_runner(monkeypatch, step):
    """Run the loop in this process: ``step(action)`` is the runner's work."""
    monkeypatch.setenv("WORK_RUNNER", "in-process")
    head = {"value": None}

    def pr_state(item, card, facts):
        pr = "https://example.invalid/synthetic/pull/1" if head["value"] else None
        return {"pr": pr, "merged": False, "head": head["value"]}

    def call_runner(action, item, card):
        out = step(action)
        if action == "build":
            head["value"] = "1"
            return {"pr": "https://example.invalid/synthetic/pull/1", "head": "1"}
        return out

    monkeypatch.setattr(work_loop, "pr_state", pr_state)
    monkeypatch.setattr(work_loop, "call_runner", call_runner)


def _heartbeat_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("work-heartbeat:")]


def test_the_loop_take_stamps_a_lease_like_ledger_claim(db, clock, alice) -> None:
    work_loop._take_item(ITEM, db)
    claim = _events(db, "item.state")[-1].payload
    assert claim["claim"] == "alice"
    assert claim["expires_at"] == lease.expires_at(TTL, at=clock())


def test_heartbeat_interval_is_well_inside_the_ttl(db, tmp_path, alice) -> None:
    assert work_loop.ClaimHeartbeat(ITEM, db, "build").interval <= TTL / 4
    (tmp_path / "config.json").write_text('{"claim_ttl_seconds": 600}')
    beat = work_loop.ClaimHeartbeat(ITEM, db, "build")
    assert beat.ttl == 600 and beat.interval <= 150


def test_a_loop_step_renews_the_lease(db, clock, ticker, alice, monkeypatch) -> None:
    """claim, then build: the build records progress that pushes the lease past the take's stamp."""
    def build(action):
        clock.advance(INTERVAL)
        assert ticker.tick()
        return {}

    _fake_runner(monkeypatch, build)
    out = work_loop.run(ITEM, db, max_steps=2)
    assert out["steps"] == ["claim", "build"]
    taken = _events(db, "item.state")[-1].payload["expires_at"]
    beats = _events(db, "item.progress")
    assert beats and beats[0].payload["phase"] == "build"
    assert _lease(db)["expires_at"] > taken
    assert ticker.intervals and set(ticker.intervals) == {INTERVAL}


def test_a_live_step_longer_than_the_ttl_keeps_its_claim(db, clock, ticker, alice, monkeypatch) -> None:
    """A build that runs twice the TTL: the heartbeat keeps alice's claim, bob is refused mid-step."""
    seen: dict[str, object] = {}

    def long_build(action):
        beats = 0
        while clock.offset < 2 * TTL:
            clock.advance(INTERVAL)
            beats += ticker.tick()
        seen["beats"] = beats
        seen["ready"] = _ready_now(db, clock)
        seen["bob"] = _try_take_as(db, "bob")
        return {}

    _fake_runner(monkeypatch, long_build)
    out = work_loop.run(ITEM, db, max_steps=2)
    assert out["steps"] == ["claim", "build"], out
    assert out.get("stopped_at") != "refused", out
    assert len(_done(db, "build")) == 1  # the result is recorded: the renewals counted toward the lease
    assert seen["bob"] == "refused: item already claimed by alice", seen
    assert seen["ready"] == []
    assert seen["beats"] == 2 * work_loop.HEARTBEATS_PER_TTL
    assert _events(db, "item.state")[-1].payload["claim"] == "alice"
    assert not _heartbeat_threads()


def test_a_renewal_counts_toward_the_lease_the_result_is_checked_against(db, clock, alice) -> None:
    """Take, a renewal at 0.75 TTL, the result at 1.25 TTL: past the take's own lease, inside the renewed one."""
    _alice_building(db)
    clock.advance(0.75 * TTL)
    with open_ledger(db) as lg:
        ledger_loop.record_progress(lg, ITEM, "beat", idempotency_key="p1", holder="alice")
    clock.advance(0.5 * TTL)
    with open_ledger(db) as lg:
        ledger_loop.finish_operation(lg, ITEM, "build", "build-1", target=PR, holder="alice")
    assert len(_done(db, "build")) == 1


def test_a_loop_that_stops_renewing_is_taken_over_after_the_ttl(db, clock, alice) -> None:
    work_loop._take_item(ITEM, db)
    clock.advance(3600)
    with work_loop.ClaimHeartbeat(ITEM, db, "build"):
        pass  # one renewal at the step's start, then the loop dies
    renewed_until = clock.offset + TTL
    clock.advance(TTL - 60)
    assert _try_take_as(db, "bob") == "refused: item already claimed by alice"
    assert _ready_now(db, clock) == []
    clock.offset = renewed_until + 1
    assert _ready_now(db, clock) == [ITEM]
    assert _try_take_as(db, "bob") == "taken: prior_holder=alice"
    latest = _events(db, "item.state")[-1].payload
    assert latest["claim"] == "bob" and latest["prior_holder"] == "alice"
    assert latest["expires_at"] == lease.expires_at(TTL, at=clock())


def test_the_heartbeat_never_renews_a_claim_the_loop_lost(db, clock, ticker, alice, monkeypatch) -> None:
    """Alice's build stalls past the TTL, bob takes over, alice's next beat writes nothing."""
    seen: dict[str, object] = {}

    def stalled_build(action):
        clock.advance(TTL + 1)
        seen["bob"] = _try_take_as(db, "bob")
        seen["bob_lease"] = _lease(db)["expires_at"]
        seen["progress"] = len(_events(db, "item.progress"))
        seen["beat"] = ticker.tick(settle=False)
        return {}

    _fake_runner(monkeypatch, stalled_build)
    out = work_loop.run(ITEM, db, max_steps=2)
    assert seen["bob"] == "taken: prior_holder=alice"
    assert seen["beat"] is True
    assert out["stopped_at"] == "refused"
    assert "claim lost during build" in out["reason"] and "claimed by bob" in out["reason"]
    assert len(_events(db, "item.progress")) == seen["progress"]
    assert _lease(db)["expires_at"] == seen["bob_lease"]
    assert _lease(db)["holder"] == "bob"
    done = [e for e in _events(db, "loop.done") if e.payload["operation"] == "build"]
    assert done == []  # the build intent stays for the holder to reconcile
    assert not _heartbeat_threads()


def test_a_lost_claim_refuses_the_next_step_before_it_starts(db, clock, alice) -> None:
    work_loop._take_item(ITEM, db)
    clock.advance(TTL + 1)
    assert _try_take_as(db, "bob") == "taken: prior_holder=alice"
    intents = len(_events(db, "loop.intent"))
    # The heartbeat's entry renewal refuses first ("claim not renewed"); the
    # intent's own claim check ("build intent not written") is the second guard.
    with pytest.raises(work_loop.ClaimLost, match="claimed by bob, not alice; claim not renewed"):
        work_loop.run(ITEM, db)
    assert len(_events(db, "loop.intent")) == intents
    assert _events(db, "item.progress") == []


def test_progress_with_a_holder_refuses_another_holders_claim(db, clock) -> None:
    with open_ledger(db) as lg:
        ledger_loop.take_item(lg, ITEM, "bob", idempotency_key="m", claim_key="k1")
        before = _lease(db)["expires_at"]
        clock.advance(3600)
        with pytest.raises(lease.ClaimRefused, match="claimed by bob, not alice") as refused:
            ledger_loop.record_progress(lg, ITEM, "beat", idempotency_key="p1", holder="alice")
        assert refused.value.code == "claim_lost"
        assert _lease(db)["expires_at"] == before
        ledger_loop.record_progress(lg, ITEM, "beat", idempotency_key="p2", holder="bob")
    assert _lease(db)["expires_at"] > before


def test_a_claim_naming_no_holder_does_not_stop_the_heartbeat(db, clock) -> None:
    """A bare `ledger state --status claimed` names nobody: no other holder's lease, so the beat lands."""
    with open_ledger(db) as lg:
        ledger_loop.take_item(lg, ITEM, "alice", idempotency_key="m", claim_key="k1")
        lg.append(kind="item.state", item_id=ITEM, idempotency_key="s1", harness="fixture",
                  payload={"status": "claimed"})
        ledger_loop.record_progress(lg, ITEM, "beat", idempotency_key="p1", holder="alice")
    assert len(_events(db, "item.progress")) == 1
    assert _lease(db)["expires_at"] is None  # the bare claim carries no lease to extend


def test_progress_with_a_holder_refuses_a_closed_item(db, clock) -> None:
    with open_ledger(db) as lg:
        lg.append(kind="item.state", item_id=ITEM, idempotency_key="s1", harness="fixture",
                  payload={"status": "closed"})
        with pytest.raises(lease.ClaimRefused, match="is closed"):
            ledger_loop.record_progress(lg, ITEM, "beat", idempotency_key="p1", holder="alice")
    assert _events(db, "item.progress") == []


def test_a_failed_renewal_extends_nothing_and_the_next_beat_retries(db, clock, ticker, alice, monkeypatch) -> None:
    work_loop._take_item(ITEM, db)
    real = work_loop.record_progress
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(work_loop, "record_progress", flaky)
    with work_loop.ClaimHeartbeat(ITEM, db, "review") as beat:
        clock.advance(INTERVAL)
        assert ticker.tick()
        after_failure = _lease(db)["expires_at"]
        clock.advance(INTERVAL)
        assert ticker.tick()
    assert beat.lost is None
    assert len(beat.errors) == 1 and "disk full" in beat.errors[0]
    assert beat.beats == 2  # entry, then the retry; the failed beat wrote nothing
    assert after_failure == lease.expires_at(TTL, at=clock.base)
    assert _lease(db)["expires_at"] == lease.expires_at(TTL, at=clock())


def test_the_heartbeat_thread_ends_when_the_step_raises(db, clock, alice) -> None:
    work_loop._take_item(ITEM, db)
    with pytest.raises(RuntimeError, match="step failed"):
        with work_loop.ClaimHeartbeat(ITEM, db, "merge") as beat:
            assert beat._thread.is_alive()
            raise RuntimeError("step failed")
    assert not beat._thread.is_alive()
    assert not _heartbeat_threads()


def test_bad_lease_config_refuses_the_heartbeat(db, tmp_path, alice) -> None:
    (tmp_path / "config.json").write_text('{"claim_ttl_seconds": 0}')
    with pytest.raises(work_loop.WorkError, match="claim lease config refused") as refused:
        work_loop.ClaimHeartbeat(ITEM, db, "build")
    assert refused.value.code == work_loop.EXIT_USAGE


# Round 2: every write that records a step's result checks the claim in its
# own transaction, and a session-mode step holds an unstamped claim.


def _done(db: str, operation: str) -> list:
    return [e for e in _events(db, "loop.done") if e.payload["operation"] == operation]


def _ledger_claim(db: str, monkeypatch, agent: str) -> tuple[int, dict]:
    """`ledger claim` in this process, so it reads the test clock."""
    from ledger.cli import main

    monkeypatch.setenv("LEDGER_AGENT", agent)
    out = io.StringIO()
    try:
        with redirect_stdout(out):
            code = main(["--json", "--db", db, "claim", ITEM])
    finally:
        monkeypatch.setenv("LEDGER_AGENT", "alice")
    return code, json.loads(out.getvalue())


def _elect_merge(db: str) -> None:
    with open_ledger(db) as lg:
        quote = lg.append(kind="utterance.captured", idempotency_key="u1", harness="fixture",
                          payload={"text": "merge it"})
        lg.append(kind="decision.elected", item_id=ITEM, idempotency_key="e1", harness="fixture",
                  payload={"question": f"May {ITEM} merge on a passing review?", "chosen": "merge",
                           "chosen_description": "", "rejected": [], "scope": "merge",
                           "quote_ref": quote.id})


def test_a_restarted_loop_does_not_reconcile_onto_the_new_holders_claim(db, clock, alice, monkeypatch) -> None:
    """Alice's runner dies mid-build, her lease runs out and bob takes over. Alice restarts and
    sees the PR her build left: reconciling it would record her build on bob's claim."""
    def dies(action):
        raise work_loop.WorkError("runner died")

    _fake_runner(monkeypatch, dies)
    with pytest.raises(work_loop.WorkError, match="runner died"):
        work_loop.run(ITEM, db)
    clock.advance(TTL + 1)
    assert _try_take_as(db, "bob") == "taken: prior_holder=alice"
    before = [(e.kind, e.payload) for e in _events(db, "item.state")]
    monkeypatch.delenv("WORK_RUNNER")
    monkeypatch.setattr(work_loop, "pr_state",
                        lambda item, card, facts: {"pr": PR, "merged": False, "head": "1"})
    out = work_loop.run(ITEM, db, max_steps=1)
    assert out["stopped_at"] == "refused", out
    assert "build result is not recorded" in out["reason"] and "claimed by bob, not alice" in out["reason"]
    assert _done(db, "build") == []
    assert [(e.kind, e.payload) for e in _events(db, "item.state")] == before
    assert _lease(db)["holder"] == "bob"


def test_a_result_needs_a_claim_that_has_not_run_out(db, clock) -> None:
    """Nobody took alice's expired lease over, but it ran out: her result is not recorded."""
    with open_ledger(db) as lg:
        ledger_loop.take_item(lg, ITEM, "alice", idempotency_key="m", claim_key="k1")
        ledger_loop.start_operation(lg, ITEM, "build", "build-1", target="-", head="-")
        clock.advance(TTL + 1)
        with pytest.raises(lease.ClaimRefused, match="alice's claim on item it-1 expired") as refused:
            ledger_loop.finish_operation(lg, ITEM, "build", "build-1", target=PR, holder="alice")
        assert refused.value.code == "claim_lost"
    assert _done(db, "build") == []


def test_a_session_step_keeps_its_claim_until_it_is_recorded(db, clock, alice, monkeypatch) -> None:
    """Session mode: run stops at build and the session works on. Past the TTL the claim still
    holds (not in v_ready, bob's `ledger claim` refused); `work record built` stamps a fresh lease."""
    monkeypatch.delenv("WORK_RUNNER", raising=False)
    out = work_loop.run(ITEM, db)
    assert out["steps"] == ["claim"] and out["stopped_at"] == "build", out
    clock.advance(5 * 60 * 60)
    assert _ready_now(db, clock) == []
    code, refused = _ledger_claim(db, monkeypatch, "bob")
    assert code != 0, refused
    assert "already claimed by alice" in refused["error"]["message"]
    assert _events(db, "item.state")[-1].payload == {"status": "claimed", "claim": "alice"}
    work_loop.record(ITEM, "built", db, pr=PR)
    assert len(_done(db, "build")) == 1
    assert _events(db, "item.state")[-1].payload == {
        "status": "claimed", "claim": "alice", "expires_at": lease.expires_at(TTL, at=clock()),
    }
    clock.advance(TTL + 1)
    assert _ready_now(db, clock) == [ITEM]


def test_runner_mode_resume_stamps_a_handed_off_claim(db, clock, alice, monkeypatch) -> None:
    monkeypatch.delenv("WORK_RUNNER", raising=False)
    assert work_loop.run(ITEM, db)["stopped_at"] == "build"
    assert "expires_at" not in _events(db, "item.state")[-1].payload
    clock.advance(5 * 60 * 60)
    _fake_runner(monkeypatch, lambda action: {})
    monkeypatch.setattr(work_loop, "pr_state", lambda item, card, facts: {"pr": None, "merged": False, "head": None})
    out = work_loop.run(ITEM, db)
    assert out["stopped_at"] == "hold", out  # the unfinished build has no PR to reconcile
    restamped = _events(db, "item.state")[-1].payload
    assert restamped == {"status": "claimed", "claim": "alice", "expires_at": lease.expires_at(TTL, at=clock())}


def test_runner_mode_resume_stamps_the_holders_own_lapsed_lease(db, clock, alice, monkeypatch) -> None:
    """Alice's loop died, her lease ran out and nobody took the item: her next runner-mode run
    stamps a fresh lease before it acts, so it can record what her last run left unfinished."""
    work_loop._take_item(ITEM, db)
    clock.advance(TTL + 1)
    _fake_runner(monkeypatch, lambda action: {})
    monkeypatch.setattr(work_loop, "pr_state", lambda item, card, facts: {"pr": None, "merged": False, "head": None})
    work_loop.run(ITEM, db, max_steps=0)
    restamped = _events(db, "item.state")[-1].payload
    assert restamped == {"status": "claimed", "claim": "alice", "expires_at": lease.expires_at(TTL, at=clock())}


def test_work_record_by_a_non_holder_writes_nothing(db, clock, alice, monkeypatch) -> None:
    monkeypatch.delenv("WORK_RUNNER", raising=False)
    assert work_loop.run(ITEM, db)["stopped_at"] == "build"
    with open_ledger(db, create=False) as lg:
        before = [e.id for e in lg.events()]
    env = {k: v for k, v in os.environ.items() if k != "WORK_RUNNER"}
    env.update(LEDGER_AGENT="bob", LEDGER_HARNESS="pytest")
    proc = subprocess.run(
        [sys.executable, str(work_loop.__file__), "--db", db, "record", ITEM, "built", "--pr", PR],
        capture_output=True, text=True, env=env, check=False,
    )
    assert proc.returncode == work_loop.EXIT_REFUSED, (proc.stdout, proc.stderr)
    error = json.loads(proc.stdout)["error"]
    assert "claimed by alice, not bob" in error and "build result not recorded" in error, error
    with open_ledger(db, create=False) as lg:
        assert [e.id for e in lg.events()] == before


def test_a_claim_lost_during_review_records_no_review(db, clock, ticker, alice, monkeypatch) -> None:
    seen: dict[str, object] = {}

    def step(action):
        if action == "review":
            clock.advance(TTL + 1)
            seen["bob"] = _try_take_as(db, "bob")
            seen["beat"] = ticker.tick(settle=False)
        return {"verdict": "pass"}

    _fake_runner(monkeypatch, step)
    out = work_loop.run(ITEM, db, max_steps=3)
    assert seen == {"bob": "taken: prior_holder=alice", "beat": True}
    assert out["steps"] == ["claim", "build"] and out["stopped_at"] == "refused", out
    assert "claim lost during review" in out["reason"] and "claimed by bob" in out["reason"]
    assert _done(db, "review") == []
    assert _lease(db)["holder"] == "bob"
    assert not _heartbeat_threads()


def test_a_claim_lost_during_merge_records_no_merge(db, clock, ticker, alice, monkeypatch) -> None:
    _elect_merge(db)
    seen: dict[str, object] = {}

    def step(action):
        if action == "merge":
            clock.advance(TTL + 1)
            seen["bob"] = _try_take_as(db, "bob")
            seen["beat"] = ticker.tick(settle=False)
            return {"merged": True}
        return {"verdict": "pass"}

    _fake_runner(monkeypatch, step)
    out = work_loop.run(ITEM, db, max_steps=4)
    assert seen == {"bob": "taken: prior_holder=alice", "beat": True}
    assert out["steps"] == ["claim", "build", "review"] and out["stopped_at"] == "refused", out
    assert "claim lost during merge" in out["reason"] and "claimed by bob" in out["reason"]
    assert _done(db, "merge") == []
    assert "loop.closed" not in [e.kind for e in _events(db, "loop.closed")]
    assert _lease(db)["holder"] == "bob"
    assert not _heartbeat_threads()


# Round 3: loop authority is read from the item's latest claim-bearing event
# (an item.state naming a holder), never from the item's current status.


def _generic_state(db: str, status: str) -> None:
    """A generic `ledger state` in this process: it names no holder.

    The ledger CLI refuses a write without LEDGER_HARNESS; callers take the
    ``alice`` fixture, which sets it."""
    from ledger.cli import main

    out = io.StringIO()
    with redirect_stdout(out):
        code = main(["--json", "--db", db, "state", ITEM, "--status", status])
    assert code == 0, out.getvalue()


def _alice_building(db: str) -> None:
    with open_ledger(db) as lg:
        ledger_loop.take_item(lg, ITEM, "alice", idempotency_key=f"loop:{ITEM}:managed", claim_key="k1")
        ledger_loop.start_operation(lg, ITEM, "build", "build-1", target="-", head="-")


def test_a_generic_open_does_not_give_a_lost_claim_back(db, clock, alice, monkeypatch) -> None:
    """Bob claims after a generic open, then another generic open: the item's status is open, but
    the latest claim names bob, so stale alice's result is refused."""
    _alice_building(db)
    _generic_state(db, "open")
    code, claimed = _ledger_claim(db, monkeypatch, "bob")
    assert code == 0, claimed
    _generic_state(db, "open")
    with open_ledger(db) as lg:
        with pytest.raises(lease.ClaimRefused, match="claimed by bob, not alice; build result not recorded") as refused:
            ledger_loop.finish_operation(lg, ITEM, "build", "build-1", target=PR, holder="alice")
    assert refused.value.code == "claim_lost"
    assert _done(db, "build") == []


def test_a_generic_open_does_not_revive_an_expired_claim(db, clock, alice) -> None:
    """Alice's lease ran out and a generic open followed: the open names nobody, so her
    expired claim is still the item's claim and her result is refused."""
    _alice_building(db)
    clock.advance(TTL + 1)
    _generic_state(db, "open")
    with open_ledger(db) as lg:
        with pytest.raises(lease.ClaimRefused, match="alice's claim on item it-1 expired") as refused:
            ledger_loop.finish_operation(lg, ITEM, "build", "build-1", target=PR, holder="alice")
    assert refused.value.code == "claim_lost"
    assert _done(db, "build") == []


def test_a_generic_open_leaves_the_holder_its_claim(db, clock, alice) -> None:
    """The other direction: alice's lease is live and nobody claimed after the generic open, so
    the open changes nothing and her result is recorded."""
    _alice_building(db)
    _generic_state(db, "open")
    with open_ledger(db) as lg:
        ledger_loop.finish_operation(lg, ITEM, "build", "build-1", target=PR, holder="alice")
    assert len(_done(db, "build")) == 1


def test_a_loop_write_needs_a_claim_naming_its_holder(db, clock) -> None:
    """A loop-managed item that no claim has ever named (only a bare `--status claimed`):
    a missing claim is not ownership, so alice's intent, result and renewal are refused."""
    with open_ledger(db) as lg:
        ledger_loop.manage_item(lg, ITEM, idempotency_key=f"loop:{ITEM}:managed")
        lg.append(kind="item.state", item_id=ITEM, idempotency_key="s1", harness="fixture",
                  payload={"status": "claimed"})
        with pytest.raises(lease.ClaimRefused, match="has no claim naming alice; build intent not written") as refused:
            ledger_loop.claim_operation(lg, ITEM, "build", "build-1", target="-", head="-", holder="alice")
        assert refused.value.code == "claim_lost"
        assert _events(db, "loop.intent") == []
        ledger_loop.start_operation(lg, ITEM, "build", "build-1", target="-", head="-")
        with pytest.raises(lease.ClaimRefused, match="has no claim naming alice; build result not recorded"):
            ledger_loop.finish_operation(lg, ITEM, "build", "build-1", target=PR, holder="alice")
        with pytest.raises(lease.ClaimRefused, match="has no claim naming alice; claim not renewed"):
            ledger_loop.record_progress(lg, ITEM, "beat", idempotency_key="p1", holder="alice")
    assert _done(db, "build") == []
    assert _events(db, "item.progress") == []


def test_record_merging_after_a_takeover_writes_no_merge_intent(db, clock, alice, monkeypatch) -> None:
    """`work record merging` runs under no heartbeat: its intent's own claim check is its only guard."""
    _elect_merge(db)
    _fake_runner(monkeypatch, lambda action: {"verdict": "pass"})
    out = work_loop.run(ITEM, db, max_steps=3)
    assert out["steps"] == ["claim", "build", "review"] and out["stopped_at"] == "merge", out
    clock.advance(TTL + 1)
    assert _try_take_as(db, "bob") == "taken: prior_holder=alice"
    with pytest.raises(work_loop.ClaimLost, match="claimed by bob, not alice; merge intent not written"):
        work_loop.record(ITEM, "merging", db)
    assert [e for e in _events(db, "loop.intent") if e.payload["operation"] == "merge"] == []
    assert _lease(db)["holder"] == "bob"


def _merged_then_taken_over(db: str, clock: Clock, monkeypatch) -> None:
    """Alice's loop records the merge and stops before the close; her lease runs out and bob takes over."""
    _elect_merge(db)
    _fake_runner(monkeypatch, lambda action: {"merged": True} if action == "merge" else {"verdict": "pass"})
    out = work_loop.run(ITEM, db, max_steps=4)
    assert out["steps"] == ["claim", "build", "review", "merge"] and out["stopped_at"] == "close", out
    clock.advance(TTL + 1)
    assert _try_take_as(db, "bob") == "taken: prior_holder=alice"
    monkeypatch.setattr(work_loop, "pr_state", lambda item, card, facts: {"pr": PR, "merged": True, "head": "1"})


def test_record_close_after_a_takeover_writes_no_close(db, clock, alice, monkeypatch) -> None:
    _merged_then_taken_over(db, clock, monkeypatch)
    with pytest.raises(work_loop.ClaimLost, match="claimed by bob, not alice; item not closed"):
        work_loop.record(ITEM, "close", db)
    assert _events(db, "loop.closed") == []
    assert _lease(db)["holder"] == "bob"


def test_the_runs_close_after_a_takeover_writes_no_close(db, clock, alice, monkeypatch) -> None:
    _merged_then_taken_over(db, clock, monkeypatch)
    out = work_loop.run(ITEM, db)
    assert out["stopped_at"] == "refused", out
    assert "the item is not closed" in out["reason"] and "claimed by bob, not alice" in out["reason"], out
    assert _events(db, "loop.closed") == []
    assert _lease(db)["holder"] == "bob"
