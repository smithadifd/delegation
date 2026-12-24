"""Synthetic end-to-end loop over the real ledger and stubbed external seams."""
from __future__ import annotations

import json

ITEM = "it-synth"
PR = "https://example.invalid/synthetic/pull/1"


def setup_item(env, *, authority: bool = True) -> int:
    env.new_item(ITEM)
    quote = env.utterance()
    if authority:
        env.elect_merge(ITEM, quote)
    return quote


def test_fresh_process_runs_picked_up_built_and_closed_through_the_ledger(env):
    setup_item(env)
    before = {event.id for event in env.events()}

    first = env.work("run", ITEM, "--max-steps", "2")
    assert first["data"]["steps"] == ["claim", "build"]
    assert first["data"]["stopped_at"] == "review"

    resumed = env.work("next", ITEM)
    assert resumed["data"]["step"] == "review"
    assert resumed["data"]["card"]["status"] == "claimed"
    assert resumed["data"]["card"]["links"] == [
        {"event_id": resumed["data"]["card"]["links"][0]["event_id"], "rel": "pr", "target": PR}
    ]

    card_md = env.tmp / "cards" / f"{ITEM}.card.md"
    second = env.work("run", ITEM, "--card-md", str(card_md))
    assert second["data"]["steps"] == ["review", "merge", "close"]
    assert second["data"]["stopped_at"] == "done"
    assert second["data"]["card"]["status"] == "closed"
    assert env.runner_calls() == [f"build {ITEM}", f"review {ITEM}", f"merge {ITEM}"]
    assert env.ping_calls() == []

    events = [event for event in env.events() if event.item_id == ITEM and event.id not in before]
    # Each runner step opens with one heartbeat renewal of the loop's claim.
    assert [event.kind for event in events] == [
        "loop.managed",
        "item.state",
        "item.progress",
        "loop.intent",
        "loop.done",
        "item.progress",
        "loop.intent",
        "loop.done",
        "item.progress",
        "loop.intent",
        "loop.done",
        "loop.closed",
    ]
    operations = [event.payload.get("operation") for event in events if event.kind.startswith("loop.")]
    assert operations == [None, "build", "build", "review", "review", "merge", "merge", None]
    assert not any(event.kind == "item.note" for event in events)
    assert card_md.is_file()
    assert "status: closed" in card_md.read_text()


def test_session_mode_records_each_side_effect_against_a_prior_intent(env):
    setup_item(env)
    out = env.work("run", ITEM, WORK_RUNNER="")
    assert out["data"]["steps"] == ["claim"]
    assert out["data"]["stopped_at"] == "build"

    env.pushed()
    assert env.work("record", ITEM, "built", "--pr", PR)["data"]["step"] == "review"
    state = json.dumps(
        {"url": PR, "state": "OPEN", "mergedAt": None, "mergeCommit": None, "headRefOid": "1"}
    )
    assert env.work("run", ITEM, WORK_RUNNER="", FAKE_GH_JSON=state)["data"]["stopped_at"] == "review"
    env.reviewed("pass")
    assert env.work("record", ITEM, "reviewed", "--verdict", "pass", "--head", "1")["data"]["step"] == "merge"
    assert env.work("run", ITEM, WORK_RUNNER="", FAKE_GH_JSON=state)["data"]["stopped_at"] == "merge"


def start_session_merge(env) -> str:
    setup_item(env)
    assert env.work("run", ITEM, WORK_RUNNER="")["data"]["stopped_at"] == "build"
    env.pushed()
    env.work("record", ITEM, "built", "--pr", PR)
    state = json.dumps(
        {"url": PR, "state": "OPEN", "mergedAt": None, "mergeCommit": None, "headRefOid": "1"}
    )
    assert env.work("run", ITEM, WORK_RUNNER="", FAKE_GH_JSON=state)["data"]["stopped_at"] == "review"
    env.work("record", ITEM, "reviewed", "--verdict", "pass", "--head", "1")
    assert env.work("run", ITEM, WORK_RUNNER="", FAKE_GH_JSON=state)["data"]["stopped_at"] == "merge"
    return state




def test_session_resume_reconciles_merged_pr_without_second_merge(env):
    start_session_merge(env)
    merged = json.dumps(
        {
            "url": PR,
            "state": "MERGED",
            "mergedAt": "2026-10-08T00:00:00Z",
            "mergeCommit": {"oid": "merge-1"},
            "headRefOid": "1",
        }
    )
    resumed = env.work("run", ITEM, WORK_RUNNER="", FAKE_GH_JSON=merged)
    assert resumed["data"]["steps"] == ["merge:reconciled", "close"]
    assert resumed["data"]["stopped_at"] == "done"
    assert env.runner_calls().count(f"merge {ITEM}") == 0


def test_session_resume_holds_unmerged_merge_intent(env):
    state = start_session_merge(env)
    resumed = env.work("run", ITEM, WORK_RUNNER="", FAKE_GH_JSON=state)
    assert resumed["data"]["steps"] == []
    assert resumed["data"]["stopped_at"] == "hold"
    assert env.runner_calls().count(f"merge {ITEM}") == 0


def test_review_changes_creates_a_new_deterministic_build_operation(env):
    setup_item(env)
    first = env.work("run", ITEM, "--max-steps", "3", RUNNER_VERDICT="changes")
    assert first["data"]["steps"] == ["claim", "build", "review"]
    assert first["data"]["stopped_at"] == "build"
    second = env.work("run", ITEM, "--max-steps", "1")
    assert second["data"]["steps"] == ["build"]
    build_intents = [
        event.payload["operation_id"]
        for event in env.events()
        if event.item_id == ITEM and event.kind == "loop.intent" and event.payload["operation"] == "build"
    ]
    assert len(build_intents) == len(set(build_intents)) == 2
