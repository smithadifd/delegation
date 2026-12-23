"""Review authority is a loop-only completion bound to the PR head."""
from __future__ import annotations

import json
import sys

ITEM = "it-review"
PR = "https://example.invalid/synthetic/pull/1"


def setup_pass(env):
    env.new_item(ITEM)
    quote = env.utterance()
    env.elect_merge(ITEM, quote)
    env.work("run", ITEM, "--max-steps", "3")


def test_failing_loop_review_never_merges(env):
    env.new_item(ITEM)
    quote = env.utterance()
    env.elect_merge(ITEM, quote)
    out = env.work("run", ITEM, "--max-steps", "3", RUNNER_VERDICT="changes")
    assert out["data"]["stopped_at"] == "build"
    assert f"merge {ITEM}" not in env.runner_calls()


def test_pass_is_bound_to_the_reviewed_head(env):
    setup_pass(env)
    env.pushed()
    out = env.work("run", ITEM)
    assert out["data"]["stopped_at"] == "hold"
    assert f"merge {ITEM}" not in env.runner_calls()


def test_runner_receives_the_loop_reviewed_head(env):
    setup_pass(env)
    assert env.work("run", ITEM)["data"]["stopped_at"] == "done"
    assert (env.tmp / "runner.log.merge_head").read_text() == "1"


def test_review_pass_records_the_head_seen_before_the_pr_moves(env):
    env.new_item(ITEM)
    quote = env.utterance()
    env.elect_merge(ITEM, quote)
    out = env.work("run", ITEM, RUNNER_MOVE_HEAD_DURING_REVIEW="1")
    assert out["data"]["stopped_at"] == "hold"
    assert env.runner_calls().count(f"merge {ITEM}") == 0
    reviews = [
        event
        for event in env.events()
        if event.item_id == ITEM
        and event.kind == "loop.done"
        and event.payload.get("operation") == "review"
    ]
    assert reviews[-1].payload["head"] == "1"


def test_session_merge_uses_loop_review_not_work_review_state(env):
    env.new_item(ITEM)
    quote = env.utterance()
    env.elect_merge(ITEM, quote)
    env.work("run", ITEM, WORK_RUNNER="")
    env.pushed()
    env.work("record", ITEM, "built", "--pr", PR)
    state = json.dumps({"state": "OPEN", "mergedAt": None, "mergeCommit": None, "headRefOid": "1"})
    env.work("run", ITEM, WORK_RUNNER="", FAKE_GH_JSON=state)
    env.reviewed("pass")
    env.work("record", ITEM, "reviewed", "--verdict", "pass", "--head", "1")

    fake = env.tmp / "changes"
    fake.write_text(f"#!{sys.executable}\nimport json\nprint(json.dumps({{'verdict':'changes','head':'wrong'}}))\n")
    fake.chmod(0o755)
    out = env.work(
        "record",
        ITEM,
        "merging",
        "--pr",
        PR,
        WORK_RUNNER="",
        WORK_REVIEW_STATE=str(fake),
        FAKE_GH_JSON=state,
    )
    assert out["data"]["step"] == "merge"
