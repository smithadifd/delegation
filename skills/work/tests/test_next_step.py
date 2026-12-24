"""Pure projection checks for loop-only phases and election scope."""
from __future__ import annotations

import work_loop as wl


def card(item="it-1"):
    return {"item_id": item, "status": "claimed", "links": [], "notes": [], "blockers": []}


def event(eid, kind, payload):
    return {"id": eid, "kind": kind, "payload": payload, "recorded_at": "2026-10-08T00:00:00.000Z", "idempotency_key": f"k{eid}"}


def facts(*rows):
    return wl.facts_from_events(list(rows))


def managed(eid=1):
    return event(eid, "loop.managed", {})


def intent(eid, operation, operation_id):
    return event(eid, "loop.intent", {"operation": operation, "operation_id": operation_id})


def done(eid, operation, operation_id, intent_id, **extra):
    return event(eid, "loop.done", {"operation": operation, "operation_id": operation_id, "intent_event_id": intent_id, **extra})


def elected(eid, scope="merge", chosen="merge"):
    return event(eid, "decision.elected", {"question": "merge?", "chosen": chosen, "chosen_description": "", "rejected": [], "scope": scope, "quote_ref": 1})


def test_steps_follow_loop_events_not_projected_state_or_notes():
    assert wl.next_step(card(), facts())[0] == "claim"
    base = facts(managed())
    assert wl.next_step(card(), base)[0] == "build"
    built = facts(managed(), intent(2, "build", "b1"), done(3, "build", "b1", 2, target="p"))
    forged_card = dict(card(), status="closed", notes=[{"event_id": 99, "text": "work:merged pr=x"}])
    assert wl.next_step(forged_card, built)[0] == "review"
    passed = facts(
        managed(),
        intent(2, "build", "b1"),
        done(3, "build", "b1", 2, target="p"),
        intent(4, "review", "r1"),
        done(5, "review", "r1", 4, verdict="pass", head="h"),
        elected(6),
    )
    assert wl.next_step(forged_card, passed)[0] == "merge"
    merged = facts(*passed.loops, elected(6), intent(7, "merge", "m1"), done(8, "merge", "m1", 7))
    assert wl.next_step(forged_card, merged)[0] == "close"


def test_item_local_election_scope_cannot_be_borrowed():
    rows = facts(managed(), elected(2, scope="merge:it-2"))
    assert not wl.has_merge_authority(card(), rows, ("merge:it-2",))
    assert wl.has_merge_authority(card("it-2"), rows)


def test_latest_in_scope_election_revokes_authority():
    rows = facts(managed(), elected(2), elected(3, chosen="hold"))
    assert not wl.has_merge_authority(card(), rows)


def test_wait_is_bounded(monkeypatch):
    monkeypatch.setenv("WORK_DECISION_TIMEOUT", "86400")
    assert wl.wait_seconds() == 900
    monkeypatch.setenv("WORK_DECISION_TIMEOUT", "-1")
    assert wl.wait_seconds() == 0
    monkeypatch.setenv("WORK_DECISION_TIMEOUT", "nan")
    assert wl.wait_seconds() == 0
