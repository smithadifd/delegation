"""`work_loop.py reconcile-merged`: close a managed item whose PRs merged outside the loop.

Every case runs on a temporary ledger. PR state comes through the verb's
per-URL ``pr_state_of`` seam (in process) or a per-URL fake ``gh`` first on
PATH (the CLI cases); nothing reaches GitHub. "Nothing written" means the
item's event count is unchanged.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest

from conftest import HELPER, ROOT
import work_loop as wl
from ledger import lease
from ledger.store import open_ledger

ITEM = "it-rec"
OTHER = "it-rec-other"
OLD = "old-seat"
CALLER = "director-seat"
REASON = "both PRs merged by hand on 2026-10-29"
A = "https://github.com/acme/tool/pull/1155"
B = "https://github.com/acme/dots/pull/134"
C = "https://github.com/acme/dots/pull/136"
SHA = {A: "1155" * 10, B: "0134" * 10, C: "0136" * 10}
DAY = 24 * 60 * 60


def sha12(url: str) -> str:
    return SHA[url][:12]


def cited(*urls: str) -> str:
    return ", ".join(f"{url}@{sha12(url)}" for url in urls)


class PrStates:
    """Per-URL PR state: merged with a merge commit unless named otherwise."""

    def __init__(self, unmerged: tuple[str, ...] = (), no_commit: tuple[str, ...] = ()):
        self.unmerged = unmerged
        self.no_commit = no_commit
        self.calls: list[str] = []

    def __call__(self, url: str) -> dict:
        self.calls.append(url)
        if url not in SHA:
            raise wl.WorkError(f"gh pr view exited 1: no pull request found for {url}")
        if url in self.unmerged:
            # A merge commit is present, so only the merged flag can refuse it.
            return {"pr": url, "merged": False, "head": "e" * 40, "merge_commit": SHA[url]}
        if url in self.no_commit:
            return {"pr": url, "merged": True, "head": "e" * 40, "merge_commit": None}
        return {"pr": url, "merged": True, "head": "e" * 40, "merge_commit": SHA[url]}


def as_agent(env, monkeypatch, agent: str | None, operator: str | None = None) -> None:
    for key, value in env.env.items():
        monkeypatch.setenv(key, value)
    if agent is None:
        monkeypatch.delenv("LEDGER_AGENT", raising=False)
    else:
        monkeypatch.setenv("LEDGER_AGENT", agent)
    if operator is None:
        monkeypatch.delenv("LEDGER_OPERATOR", raising=False)
    else:
        monkeypatch.setenv("LEDGER_OPERATOR", operator)


def item_events(env, item: str = ITEM):
    return [event for event in env.events() if event.item_id == item]


def append_state(env, payload: dict, *, age_seconds: float, key: str) -> None:
    recorded = lease.stamp(lease.now() - timedelta(seconds=age_seconds))
    with open_ledger(env.db, create=False) as lg:
        lg.append(kind="item.state", item_id=ITEM, idempotency_key=key, harness="fixture",
                  payload=payload, recorded_at=recorded)


def claim(env, holder: str, *, age_seconds: float, expires_in: float | None = None, key: str = "claim",
          prior: str | None = None) -> None:
    """A claim-bearing item.state written ``age_seconds`` ago; ``expires_in`` stamps a lease (from now)."""
    payload: dict = {"status": "claimed", "claim": holder}
    if expires_in is not None:
        payload["expires_at"] = lease.stamp(lease.now() + timedelta(seconds=expires_in))
    if prior is not None:
        payload["prior_holder"] = prior
    append_state(env, payload, age_seconds=age_seconds, key=key)


def managed(env, monkeypatch, *, election: bool = True) -> int:
    """A loop-managed item handed to OLD, with an item-scoped merge election; returns the managed id."""
    env.new_item(ITEM)
    as_agent(env, monkeypatch, OLD)
    event = wl._loop_write(env.db, "manage", ITEM, idempotency_key=f"loop:{ITEM}:managed")
    if election:
        env.elect_merge(ITEM, env.utterance())
    return event.id


def stale_claim(env) -> None:
    """OLD's leased claim, written ten days ago, whose lease ran out nine days ago."""
    claim(env, OLD, age_seconds=10 * DAY, expires_in=-9 * DAY)


def write_op(env, monkeypatch, operation: str, operation_id: str, *, done: bool, **fields) -> None:
    """An intent (and its done) as OLD's loop wrote it."""
    as_agent(env, monkeypatch, OLD)
    intent_fields = {key: value for key, value in fields.items() if key in ("target", "head")}
    wl._loop_write(env.db, "claim-start", ITEM, operation, operation_id, **intent_fields)
    if done:
        wl._loop_write(env.db, "finish", ITEM, operation, operation_id, holder=None, **fields)


def sl33(env, monkeypatch) -> int:
    """SL33 shape: an open build intent with no PR recorded, no merge, a stale claim by OLD."""
    managed_id = managed(env, monkeypatch)
    stale_claim(env)
    write_op(env, monkeypatch, "build", f"build-{managed_id}", done=False, target="-", head="-")
    return managed_id


def sl35(env, monkeypatch) -> int:
    """SL35 shape: build done on A, review pass, merge done, OLD's lease-less claim 21 days old."""
    managed_id = managed(env, monkeypatch)
    claim(env, OLD, age_seconds=21 * DAY)
    write_op(env, monkeypatch, "build", f"build-{managed_id}", done=True, target=A, head="e" * 40)
    write_op(env, monkeypatch, "review", "review-1", done=True, target=A, head="e" * 40, verdict="pass")
    write_op(env, monkeypatch, "merge", "merge-1", done=True, target=A, head="e" * 40,
             outcome="merged by the old seat")
    return managed_id


def reconcile(env, monkeypatch, prs, *, agent: str | None = CALLER, states: PrStates | None = None,
              reason: str = REASON, operator: str | None = None):
    as_agent(env, monkeypatch, agent, operator)
    return wl.reconcile_merged(ITEM, list(prs), reason, env.db, pr_state_of=states or PrStates())


def refused(env, monkeypatch, prs, **kwargs) -> str:
    before = len(item_events(env))
    with pytest.raises(wl.WorkError) as exc:
        reconcile(env, monkeypatch, prs, **kwargs)
    assert exc.value.code == wl.EXIT_REFUSED
    assert len(item_events(env)) == before, "a refusal wrote events"
    return str(exc.value)


def loop_rows(env, kind: str, operation: str | None = None):
    return [event for event in item_events(env)
            if event.kind == kind and (operation is None or event.payload.get("operation") == operation)]


def status(env) -> str:
    return env.ledger("card", ITEM)["status"]


# Bar 1: every --pr merged, by name, before any write.
def test_one_unmerged_pr_among_several_is_refused_by_name_with_nothing_written(env, monkeypatch):
    sl33(env, monkeypatch)
    states = PrStates(unmerged=(B,))
    message = refused(env, monkeypatch, [A, B, C], states=states)
    assert message == f"reconcile_pr_not_merged {B}"
    assert status(env) != "closed"


def test_a_merged_pr_with_no_merge_commit_is_refused(env, monkeypatch):
    sl33(env, monkeypatch)
    message = refused(env, monkeypatch, [A], states=PrStates(no_commit=(A,)))
    assert message.startswith(f"reconcile_pr_not_merged {A}")


def test_an_unreadable_pr_state_is_refused_as_not_merged(env, monkeypatch):
    sl33(env, monkeypatch)
    url = "https://github.com/acme/tool/pull/999"
    message = refused(env, monkeypatch, [A, url])
    assert message.startswith(f"reconcile_pr_not_merged {url} (state unreadable:")


@pytest.mark.parametrize(
    "arg",
    [
        "#1155",
        "1155",
        "http://github.com/acme/tool/pull/1155",
        "https://github.com/acme/tool/pull/1155/",
        "https://github.com/acme/tool/pull/1155/files",
        "https://github.com/acme/tool/pulls/1155",
        "https://GitHub.com/acme/tool/pull/1155",
        "https://www.github.com/acme/tool/pull/1155",
        " https://github.com/acme/tool/pull/1155",
        "https://github.com/acme/tool/pull/1155 ",
        "https://github.com/acme/tool/pull/01155",
        "https://github.com/acme/tool/pull/1155#issuecomment-1",
        "https://github.com/acme/tool/pull/1155?x=1",
        "https://github.com/acme/pull/1155",
        "",
    ],
)
def test_a_pr_that_is_not_a_full_pr_url_is_refused_before_any_state_read(env, monkeypatch, arg):
    sl33(env, monkeypatch)
    states = PrStates()
    message = refused(env, monkeypatch, [A, arg], states=states)
    assert message == f"reconcile_pr_bad_url {arg}"
    assert states.calls == []


# Bar 2: the item's own elected merge decision, through has_merge_authority unchanged.
@pytest.mark.parametrize("shape", ["none", "latest-not-merge", "other-item"])
def test_no_item_scoped_merge_election_is_refused(env, monkeypatch, shape):
    managed(env, monkeypatch, election=False)
    stale_claim(env)
    if shape == "latest-not-merge":
        quote = env.utterance()
        env.elect_merge(ITEM, quote)
        env.elect_merge(ITEM, quote, chosen="hold")
    elif shape == "other-item":
        env.new_item(OTHER)
        env.elect_merge(ITEM, env.utterance(), scope=f"merge:{OTHER}")
    message = refused(env, monkeypatch, [A])
    assert message == "reconcile_no_merge_election"


# Bar 3: another holder's live claim.
def test_a_fresh_takeover_with_an_unexpired_lease_is_refused(env, monkeypatch):
    sl33(env, monkeypatch)
    claim(env, "new-seat", age_seconds=60, expires_in=4 * 3600, key="takeover", prior=OLD)
    message = refused(env, monkeypatch, [A])
    assert message == "reconcile_claim_live new-seat"


def test_a_lease_renewed_by_progress_is_still_live(env, monkeypatch):
    sl33(env, monkeypatch)
    claim(env, "new-seat", age_seconds=5 * 3600, expires_in=-3600, key="takeover")
    as_agent(env, monkeypatch, "new-seat")
    wl._loop_write(env.db, "progress", ITEM, "build running", idempotency_key="beat-1",
                   ttl_seconds=4 * 3600, holder="new-seat")
    message = refused(env, monkeypatch, [A])
    assert message == "reconcile_claim_live new-seat"


def test_a_lease_less_claim_six_days_old_is_refused(env, monkeypatch):
    managed(env, monkeypatch)
    claim(env, OLD, age_seconds=6 * DAY)
    message = refused(env, monkeypatch, [A])
    assert message == f"reconcile_claim_live {OLD}"


def test_a_lease_less_claim_eight_days_old_does_not_block(env, monkeypatch):
    managed(env, monkeypatch)
    claim(env, OLD, age_seconds=8 * DAY)
    out = reconcile(env, monkeypatch, [A])
    assert out["result"] == "reconciled" and out["step"] == "done"
    assert status(env) == "closed"


def test_the_callers_own_live_claim_does_not_block(env, monkeypatch):
    managed(env, monkeypatch)
    claim(env, CALLER, age_seconds=60, expires_in=4 * 3600)
    out = reconcile(env, monkeypatch, [A])
    assert out["result"] == "reconciled" and status(env) == "closed"


def test_the_lease_less_window_mirrors_the_drift_check(monkeypatch):
    path = ROOT / "scripts" / "ledger-drift.py"
    spec = importlib.util.spec_from_file_location("ledger_drift_for_reconcile", path)
    drift = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, drift)
    spec.loader.exec_module(drift)
    assert wl.LEASELESS_FLAG_SECONDS == drift.LEASELESS_FLAG_SECONDS == 7 * DAY


# Bar 4: the caller is the actor; an unset LEDGER_AGENT is refused.
@pytest.mark.parametrize("operator", [None, "alice"])
def test_no_ledger_agent_is_refused_even_with_an_operator(env, monkeypatch, operator):
    sl33(env, monkeypatch)
    message = refused(env, monkeypatch, [A], agent=None, operator=operator)
    assert message == "reconcile_no_actor"


@pytest.mark.parametrize("reason", ["", "   ", "line one\nline two", "tab\there"])
def test_a_blank_or_multi_line_reason_is_refused(env, monkeypatch, reason):
    sl33(env, monkeypatch)
    message = refused(env, monkeypatch, [A], reason=reason)
    assert message == "reconcile_bad_reason"


def test_an_item_the_loop_does_not_manage_is_refused(env, monkeypatch):
    env.new_item(ITEM)
    env.elect_merge(ITEM, env.utterance())
    message = refused(env, monkeypatch, [A])
    assert message == "reconcile_not_managed"


@pytest.mark.parametrize("recorded", ["intent", "done"])
def test_a_recorded_build_target_missing_from_the_prs_is_refused(env, monkeypatch, recorded):
    managed_id = managed(env, monkeypatch)
    stale_claim(env)
    write_op(env, monkeypatch, "build", f"build-{managed_id}", done=recorded == "done", target=A, head="e" * 40)
    message = refused(env, monkeypatch, [B])
    assert message == f"reconcile_pr_missing_target {A}"


# Bar 5: the SL33 and SL35 shapes end closed with next = done.
def test_sl33_shape_closes_through_a_synthetic_merge_done(env, monkeypatch):
    managed_id = sl33(env, monkeypatch)
    before = item_events(env)
    out = reconcile(env, monkeypatch, [A])
    written = item_events(env)[len(before):]
    assert out["result"] == "reconciled" and out["step"] == "done" and out["written"] == len(written) == 4

    build_done, merge_intent, merge_done, closed = written
    assert (build_done.kind, build_done.payload["operation"]) == ("loop.done", "build")
    assert build_done.payload["operation_id"] == f"build-{managed_id}"
    assert build_done.payload["outcome"] == f"abandoned: merged outside the loop ({cited(A)}); {REASON}"
    operation_id = f"reconcile:{SHA[A]}"
    for event, kind in ((merge_intent, "loop.intent"), (merge_done, "loop.done")):
        assert event.kind == kind and event.payload["operation"] == "merge"
        assert event.payload["operation_id"] == operation_id
        assert event.payload["target"] == A and event.payload["head"] == SHA[A]
    assert merge_done.payload["outcome"] == f"merged outside the loop: {cited(A)}"
    assert closed.kind == "loop.closed"
    assert closed.payload["merge_done_event_id"] == merge_done.id == out["merge_done_event_id"]
    assert closed.payload["outcome"] == f"merged outside the loop: {cited(A)}; {REASON}"

    for event in written:
        assert event.actor == CALLER, (event.kind, event.actor)
        assert event.payload["source"] == "reconcile-merged"
        assert event.kind != "item.state"
    assert status(env) == "closed"
    assert env.work("next", ITEM)["data"]["step"] == "done"

    count = len(item_events(env))
    again = reconcile(env, monkeypatch, [A])
    assert again == {"item": ITEM, "result": "reconcile_already_closed", "written": 0, "step": "done"}
    assert len(item_events(env)) == count


def test_sl35_shape_reuses_the_existing_merge_done(env, monkeypatch):
    sl35(env, monkeypatch)
    existing = loop_rows(env, "loop.done", "merge")
    before = len(item_events(env))
    out = reconcile(env, monkeypatch, [A, B, C])
    written = item_events(env)[before:]
    assert [event.kind for event in written] == ["loop.closed"]
    assert loop_rows(env, "loop.done", "merge") == existing
    assert len(loop_rows(env, "loop.intent", "merge")) == 1
    closed = written[0]
    assert closed.payload["merge_done_event_id"] == existing[0].id
    assert closed.payload["outcome"] == f"merged outside the loop: {cited(A, B, C)}; {REASON}"
    assert closed.actor == CALLER and closed.payload["source"] == "reconcile-merged"
    assert out["step"] == "done" and status(env) == "closed"
    assert env.work("next", ITEM)["data"]["step"] == "done"
    count = len(item_events(env))
    assert reconcile(env, monkeypatch, [A, B, C])["written"] == 0
    assert len(item_events(env)) == count


def test_an_open_merge_intent_is_finished_as_the_merge_never_abandoned(env, monkeypatch):
    managed_id = managed(env, monkeypatch)
    stale_claim(env)
    write_op(env, monkeypatch, "build", f"build-{managed_id}", done=True, target=A, head="e" * 40)
    write_op(env, monkeypatch, "review", "review-1", done=True, target=A, head="e" * 40, verdict="pass")
    write_op(env, monkeypatch, "merge", "merge-7", done=False, target=A, head="e" * 40)
    reconcile(env, monkeypatch, [A])
    intents = loop_rows(env, "loop.intent", "merge")
    dones = loop_rows(env, "loop.done", "merge")
    assert [event.payload["operation_id"] for event in intents] == ["merge-7"]
    assert len(dones) == 1
    done = dones[0]
    assert done.payload["operation_id"] == "merge-7"
    assert done.payload["outcome"] == f"merged outside the loop: {cited(A)}"
    assert not done.payload["outcome"].startswith("abandoned")
    assert done.payload["target"] == A and done.payload["head"] == SHA[A]
    closed = loop_rows(env, "loop.closed")
    assert len(closed) == 1 and closed[0].payload["merge_done_event_id"] == done.id
    assert env.work("next", ITEM)["data"]["step"] == "done"


# Bar 6: a stop after any write is finished by a rerun with no duplicate events.
def _once_failing(monkeypatch, when):
    real = wl._loop_write
    state = {"failed": False}

    def failing(db, action, *args, **kwargs):
        if not state["failed"] and when(action, args):
            state["failed"] = True
            raise RuntimeError("injected stop")
        return real(db, action, *args, **kwargs)

    monkeypatch.setattr(wl, "_loop_write", failing)
    return real


def _keys(env) -> list[tuple]:
    return [(event.kind, event.payload.get("operation"), event.payload.get("operation_id"))
            for event in item_events(env) if event.kind.startswith("loop.")]


@pytest.mark.parametrize(
    "stop",
    ["before-close", "before-merge-done", "before-merge-intent"],
)
def test_a_rerun_after_a_stop_completes_with_no_duplicate_events(env, monkeypatch, stop):
    sl33(env, monkeypatch)
    when = {
        "before-close": lambda action, args: action == "close",
        "before-merge-done": lambda action, args: action == "finish" and args[1] == "merge",
        "before-merge-intent": lambda action, args: action == "claim-start" and args[1] == "merge",
    }[stop]
    real = _once_failing(monkeypatch, when)
    with pytest.raises(RuntimeError, match="injected stop"):
        reconcile(env, monkeypatch, [A])
    assert loop_rows(env, "loop.closed") == []
    monkeypatch.setattr(wl, "_loop_write", real)
    out = reconcile(env, monkeypatch, [A])
    assert out["step"] == "done" and status(env) == "closed"
    keys = _keys(env)
    assert len(keys) == len(set(keys)), keys
    assert len(loop_rows(env, "loop.intent", "merge")) == 1
    assert len(loop_rows(env, "loop.done", "merge")) == 1
    assert len(loop_rows(env, "loop.closed")) == 1


def test_two_racing_runs_write_one_merge_and_one_close(env, monkeypatch):
    sl33(env, monkeypatch)
    as_agent(env, monkeypatch, CALLER)
    barrier = threading.Barrier(2)
    # Neither run writes until both have passed the claim re-check that follows the
    # PR lookups; otherwise the faster run's first write moves the revision and
    # the slower run is (correctly) refused as reconcile_claim_changed.
    before_writes = threading.Barrier(2)
    seen = threading.local()
    real = wl._loop_write

    def synchronized(db, action, *args, **kwargs):
        if not getattr(seen, "wrote", False):
            seen.wrote = True
            before_writes.wait(timeout=10)
        if action == "claim-start" and args[1] == "merge":
            barrier.wait(timeout=10)
        return real(db, action, *args, **kwargs)

    monkeypatch.setattr(wl, "_loop_write", synchronized)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(wl.reconcile_merged, ITEM, [A], REASON, env.db, pr_state_of=PrStates())
                   for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]
    assert all(result["step"] == "done" for result in results)
    assert len(loop_rows(env, "loop.intent", "merge")) == 1
    assert len(loop_rows(env, "loop.done", "merge")) == 1
    assert len(loop_rows(env, "loop.done", "build")) == 1
    assert len(loop_rows(env, "loop.closed")) == 1


# Bar 7: the claim holder and revision checked before the gh reads are read again after the last one.
class DuringLookup(PrStates):
    """PR states that run ``act`` once, inside the lookup of ``url`` (the ledger moves while GitHub is asked)."""

    def __init__(self, env, act, url: str = B):
        super().__init__()
        self.env = env
        self.act = act
        self.url = url
        self.fired = False
        self.count_after_act: int | None = None

    def __call__(self, url: str) -> dict:
        state = super().__call__(url)
        if url == self.url and not self.fired:
            self.fired = True
            self.act()
            self.count_after_act = len(item_events(self.env))
        return state


def refused_during_lookup(env, monkeypatch, states: DuringLookup) -> str:
    with pytest.raises(wl.WorkError) as exc:
        reconcile(env, monkeypatch, [A, B], states=states)
    assert exc.value.code == wl.EXIT_REFUSED
    assert states.fired and states.count_after_act is not None
    assert len(item_events(env)) == states.count_after_act, "a refusal wrote events"
    assert loop_rows(env, "loop.closed") == [] and status(env) != "closed"
    return str(exc.value)


def test_a_takeover_during_the_pr_lookups_is_refused_with_nothing_written(env, monkeypatch):
    sl33(env, monkeypatch)
    states = DuringLookup(env, lambda: claim(env, "new-seat", age_seconds=60, expires_in=4 * 3600,
                                             key="takeover", prior=OLD))
    message = refused_during_lookup(env, monkeypatch, states)
    assert message.startswith(f"reconcile_claim_changed (holder {OLD} -> new-seat, revision ")
    assert states.calls == [A, B]


def test_a_new_event_by_the_same_holder_during_the_lookups_is_refused_by_revision(env, monkeypatch):
    sl33(env, monkeypatch)
    states = DuringLookup(env, lambda: claim(env, OLD, age_seconds=10 * DAY, expires_in=-9 * DAY, key="again"))
    message = refused_during_lookup(env, monkeypatch, states)
    assert message.startswith(f"reconcile_claim_changed (holder {OLD} -> {OLD}, revision ")


def test_an_unreadable_re_read_after_the_lookups_is_refused(env, monkeypatch):
    sl33(env, monkeypatch)
    real_open = wl.open_read
    broken = {"on": False}

    def flaky(db):
        if broken["on"]:
            raise wl.WorkError("ledger events unreadable: injected")
        return real_open(db)

    monkeypatch.setattr(wl, "open_read", flaky)
    states = DuringLookup(env, lambda: broken.update(on=True))
    try:
        message = refused_during_lookup(env, monkeypatch, states)
    finally:
        monkeypatch.setattr(wl, "open_read", real_open)
    assert message.startswith("reconcile_claim_changed (re-read unreadable: ")


def test_an_unchanged_claim_and_revision_across_the_lookups_still_closes(env, monkeypatch):
    sl33(env, monkeypatch)
    states = DuringLookup(env, lambda: None)
    out = reconcile(env, monkeypatch, [A, B], states=states)
    assert states.fired and out["result"] == "reconciled" and out["step"] == "done"


# The first snapshot is cut at the card's revision, where `load` cut the facts.
def _after_load(monkeypatch, act) -> None:
    """Run ``act`` once, right after reconcile's ``load`` returns and before its first claim snapshot."""
    real = wl.load
    fired = {"done": False}

    def loaded(item, db):
        out = real(item, db)
        if not fired["done"]:
            fired["done"] = True
            act()
        return out

    monkeypatch.setattr(wl, "load", loaded)


def test_an_item_event_between_the_card_read_and_the_first_snapshot_is_refused(env, monkeypatch):
    managed_id = sl33(env, monkeypatch)
    seen: dict = {}

    def late_build_intent():
        # A build intent on C, which is not among the --pr values; the facts load cut never sees it.
        write_op(env, monkeypatch, "build", f"build-{managed_id}-late", done=False, target=C, head="e" * 40)
        as_agent(env, monkeypatch, CALLER)
        seen["count"] = len(item_events(env))

    _after_load(monkeypatch, late_build_intent)
    with pytest.raises(wl.WorkError) as exc:
        reconcile(env, monkeypatch, [A, B])
    assert exc.value.code == wl.EXIT_REFUSED
    assert str(exc.value).startswith(f"reconcile_claim_changed (holder {OLD} -> {OLD}, revision ")
    assert "count" in seen and len(item_events(env)) == seen["count"], "a refusal wrote events"
    assert loop_rows(env, "loop.closed") == [] and status(env) != "closed"
    late = [event for event in loop_rows(env, "loop.intent", "build") if event.payload.get("target") == C]
    assert len(late) == 1
    assert [event for event in loop_rows(env, "loop.done", "build")
            if event.payload["operation_id"] == late[0].payload["operation_id"]] == []


@pytest.mark.parametrize("moment", ["before-load", "after-load", "during-lookups"])
def test_another_items_event_never_refuses(env, monkeypatch, moment):
    sl33(env, monkeypatch)
    other = f"{OTHER}-{moment}"
    states: PrStates = PrStates()
    if moment == "before-load":
        env.new_item(other)
    elif moment == "after-load":
        _after_load(monkeypatch, lambda: env.new_item(other))
    else:
        states = DuringLookup(env, lambda: env.new_item(other))
    out = reconcile(env, monkeypatch, [A, B], states=states)
    assert out["result"] == "reconciled" and out["step"] == "done"
    assert status(env) == "closed"
    assert item_events(env, other), "the other item's event was not written"
    if moment == "during-lookups":
        assert states.fired


# The CLI wiring: the verb reads each PR through `gh pr view <url>` (here a per-URL fake gh).
FAKE_GH = '''#!{python}
import json, os, sys
url = sys.argv[3]
states = json.load(open(os.environ["FAKE_GH_STATES"]))
with open(os.environ["FAKE_GH_LOG"], "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
if url not in states:
    sys.stderr.write("no pull request found\\n")
    sys.exit(1)
print(json.dumps(states[url]))
'''


def _cli(env, *args: str, **extra: str) -> subprocess.CompletedProcess:
    run_env = dict(env.env, LEDGER_AGENT=CALLER, **extra)
    return subprocess.run([sys.executable, str(HELPER), *args], env=run_env, capture_output=True,
                          text=True, check=False)


def test_the_cli_closes_once_and_a_rerun_prints_the_no_op_line(env, monkeypatch):
    sl33(env, monkeypatch)
    gh = Path(env.tmp) / "bin" / "gh"
    gh.write_text(FAKE_GH.format(python=sys.executable))
    states = Path(env.tmp) / "gh-states.json"
    merged = {"url": A, "state": "MERGED", "mergedAt": "2026-10-29T12:00:00Z",
              "mergeCommit": {"oid": SHA[A]}, "headRefOid": "e" * 40}
    states.write_text(json.dumps({A: merged, B: dict(merged, url=B, state="OPEN", mergedAt=None,
                                                     mergeCommit=None)}))
    extra = {"FAKE_GH_STATES": str(states)}

    proc = _cli(env, "reconcile-merged", ITEM, "--pr", A, "--pr", B, "--reason", REASON, **extra)
    assert proc.returncode == wl.EXIT_REFUSED, proc
    assert json.loads(proc.stdout) == {"ok": False, "error": f"reconcile_pr_not_merged {B}"}
    assert loop_rows(env, "loop.closed") == []

    proc = _cli(env, "reconcile-merged", ITEM, "--pr", A, "--reason", REASON, **extra)
    assert proc.returncode == 0, proc
    body = json.loads(proc.stdout)
    assert body["ok"] and body["data"]["result"] == "reconciled" and body["data"]["step"] == "done"
    assert [call[:3] for call in env.gh_calls()][-1] == ["pr", "view", A]
    count = len(item_events(env))

    proc = _cli(env, "reconcile-merged", ITEM, "--pr", A, "--reason", REASON, **extra)
    assert proc.returncode == 0, proc
    assert len(proc.stdout.splitlines()) == 1
    assert json.loads(proc.stdout)["data"] == {
        "item": ITEM, "result": "reconcile_already_closed", "written": 0, "step": "done"
    }
    assert len(item_events(env)) == count
