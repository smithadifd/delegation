"""Targeted regressions for every inherited authority and crash finding."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import sys
import threading
from pathlib import Path

from conftest import HELPER
import work_loop as wl

ITEM = "it-inv"
OTHER = "it-other"
PR = "https://example.invalid/synthetic/pull/1"


def new_with_quote(env, *, authority: bool = False, scope: str = "merge") -> int:
    env.new_item(ITEM)
    quote = env.utterance()
    if authority:
        env.elect_merge(ITEM, quote, scope=scope)
    return quote


def crash_run(env, **extra) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [sys.executable, str(HELPER), "run", ITEM],
        env=dict(env.env, **extra),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0, (proc.stdout, proc.stderr)
    return proc


def loop_events(env, operation: str | None = None):
    rows = [event for event in env.events() if event.item_id == ITEM and event.kind.startswith("loop.")]
    return [event for event in rows if operation is None or event.payload.get("operation") == operation]


def concurrent_runs_at_claim(env, monkeypatch, operation: str, count: int = 3):
    for key, value in env.env.items():
        monkeypatch.setenv(key, value)
    barrier = threading.Barrier(count)
    loop_write = wl._loop_write

    def synchronized_loop_write(db, action, *args, **kwargs):
        if action in ("start", "claim-start") and len(args) > 1 and args[1] == operation:
            barrier.wait(timeout=10)
        return loop_write(db, action, *args, **kwargs)

    monkeypatch.setattr(wl, "_loop_write", synchronized_loop_write)
    with ThreadPoolExecutor(max_workers=count) as pool:
        futures = [pool.submit(wl.run, ITEM, env.db, max_steps=1) for _ in range(count)]
        return [future.result(timeout=15) for future in futures]

# Round-2 (a): forged work:merged.
def test_forged_merged_note_cannot_manufacture_close_authority(env):
    new_with_quote(env)
    env.work("run", ITEM, "--max-steps", "1")
    code, body = env.ledger_result("note", ITEM, "--text", f"work:merged pr={PR}")
    assert code == 3 and body["error"]["message"] == "reserved-note-prefix"
    assert env.work("next", ITEM)["data"]["step"] == "build"
    assert not any(event.kind == "loop.closed" for event in loop_events(env))


# Round-2 (b): caller scope merge:<other-item>.
def test_merge_scope_for_another_item_never_borrows_its_election(env):
    quote = new_with_quote(env)
    env.new_item(OTHER)
    env.elect_merge(ITEM, quote, scope=f"merge:{OTHER}")
    env.work("run", ITEM, "--max-steps", "3")
    assert env.work("next", ITEM)["data"]["step"] == "ask-merge"
    for scope in (f"merge:{OTHER}", OTHER, "merge:not-created"):
        out = env.work("next", ITEM, "--merge-scope", scope, expect=3)
        assert "names another item" in out["error"]
    assert f"merge {ITEM}" not in env.runner_calls()


# Round-2 (c): crash after PR creation and before built completion.
def test_crash_after_builder_side_effect_reconciles_without_second_builder(env):
    new_with_quote(env, authority=True)
    crash_run(env, RUNNER_CRASH_AFTER_BUILD="1")
    assert [event.kind for event in loop_events(env, "build")] == ["loop.intent"]
    out = env.work("run", ITEM)
    assert out["data"]["steps"][0] == "build:reconciled"
    assert out["data"]["stopped_at"] == "done"
    assert env.runner_calls().count(f"build {ITEM}") == 1


# Round-2 (d): crash after notifier delivery and before completion.
def test_crash_after_ping_delivery_never_delivers_twice(env):
    new_with_quote(env)
    crash_run(env, PING_CRASH="1")
    ping_events = loop_events(env, "ping")
    assert [event.kind for event in ping_events] == ["loop.intent"]
    out = env.work("run", ITEM)
    assert out["data"]["stopped_at"] == "hold"
    assert len(env.ping_calls()) == 1, json.dumps(env.ping_calls())


# Round-3 (1): foreign item.state closed.
def test_foreign_state_cannot_close_a_loop_managed_item(env):
    new_with_quote(env)
    env.work("run", ITEM, "--max-steps", "1")
    code, body = env.ledger_result("state", ITEM, "--status", "closed")
    assert code == 3 and "reserved-transition:loop-close" in body["error"]["message"]
    assert env.work("next", ITEM)["data"]["step"] == "build"


# Round-3 (2): forged sole PR link naming an unrelated merged PR.
def test_forged_pr_link_and_merged_note_cannot_substitute_another_pr(env):
    new_with_quote(env, authority=True)
    env.work("run", ITEM, "--max-steps", "1")
    # A well-formed pull request of another repository: link --rel pr checks the
    # target's shape first, so only a well-formed one reaches the loop guard.
    code, link = env.ledger_result("link", ITEM, "--rel", "pr", "--target", "https://github.com/other/repo/pull/9")
    assert code == 3 and "reserved-transition:loop-pr" in link["error"]["message"]
    code, note = env.ledger_result("note", ITEM, "--text", "work:merged pr=https://example.invalid/other/9")
    assert code == 3 and note["error"]["message"] == "reserved-note-prefix"
    assert env.work("next", ITEM)["data"]["step"] == "build"
    assert not any(event.kind == "loop.closed" for event in loop_events(env))


# Round-3 (3): arbitrary WORK_REVIEW_STATE plus forged notes.
def test_session_review_command_and_forged_notes_cannot_reach_merge(env):
    new_with_quote(env, authority=True)
    env.work("run", ITEM, "--max-steps", "2")
    fake = env.tmp / "always-pass"
    fake.write_text(f"#!{sys.executable}\nimport json\nprint(json.dumps({{'verdict':'pass','head':'1'}}))\n")
    fake.chmod(0o755)
    code, _body = env.ledger_result("note", ITEM, "--text", "work:review verdict=pass")
    assert code == 3
    out = env.work("run", ITEM, WORK_REVIEW_STATE=str(fake))
    assert out["data"]["stopped_at"] == "done"
    assert env.runner_calls().count(f"review {ITEM}") == 1
    assert env.runner_calls().count(f"merge {ITEM}") == 1


# Round-3 (4): forged built/pass markers skip review.
def test_forged_built_and_pass_notes_never_skip_the_reviewer(env):
    new_with_quote(env, authority=True)
    env.work("run", ITEM, "--max-steps", "1")
    for text in (f"work:built pr={PR}", "work:review verdict=pass"):
        code, body = env.ledger_result("note", ITEM, "--text", text)
        assert code == 3 and body["error"]["message"] == "reserved-note-prefix"
    out = env.work("run", ITEM)
    assert out["data"]["stopped_at"] == "done"
    assert env.runner_calls().count(f"review {ITEM}") == 1


# Round-3 (5): an unchanged pre-existing head cannot prove which builder ran.
def test_unchanged_head_after_builder_crash_holds_without_second_builder(env):
    new_with_quote(env, authority=True)
    env.pushed()
    crash_run(env, RUNNER_KEEP_HEAD="1", RUNNER_CRASH_AFTER_BUILD="1")
    out = env.work("run", ITEM)
    assert out["data"]["stopped_at"] == "hold"
    assert env.runner_calls().count(f"build {ITEM}") == 1


# Round-3 (6): one stale not-merged read after the merge side effect.
def test_stale_merge_read_never_reissues_merge(env):
    new_with_quote(env, authority=True)
    env.work("run", ITEM, "--max-steps", "3")
    crash_run(env, RUNNER_CRASH_AFTER_MERGE="1")
    stale = env.work("run", ITEM, RUNNER_STALE_PR_ONCE="1")
    assert stale["data"]["stopped_at"] == "hold"
    assert env.runner_calls().count(f"merge {ITEM}") == 1
    resumed = env.work("run", ITEM, RUNNER_STALE_PR_ONCE="1")
    assert resumed["data"]["stopped_at"] == "done"
    assert env.runner_calls().count(f"merge {ITEM}") == 1


def test_cwd_pr_is_never_adopted_without_an_item_pr(env):
    new_with_quote(env, authority=True)
    unrelated = json.dumps(
        {
            "url": "https://example.invalid/unrelated/pull/77",
            "state": "OPEN",
            "mergedAt": None,
            "mergeCommit": None,
            "headRefOid": "aaa",
        }
    )
    moved = json.dumps(
        {
            "url": "https://example.invalid/unrelated/pull/77",
            "state": "OPEN",
            "mergedAt": None,
            "mergeCommit": None,
            "headRefOid": "bbb",
        }
    )
    started = env.work("run", ITEM, WORK_RUNNER="", FAKE_GH_JSON=unrelated)
    assert started["data"]["stopped_at"] == "build"

    resumed = env.work("run", ITEM, WORK_RUNNER="", FAKE_GH_JSON=moved)
    assert resumed["data"]["stopped_at"] == "hold"
    assert "no recorded PR" in resumed["data"]["reason"]
    assert env.gh_calls() == []
    assert env.runner_calls().count(f"review {ITEM}") == 0
    assert env.runner_calls().count(f"merge {ITEM}") == 0


def test_concurrent_runs_issue_each_external_operation_once(env):
    new_with_quote(env, authority=True)
    run_env = dict(
        env.env,
        RUNNER_DELAY_ACTION="build",
        RUNNER_DELAY_SECONDS="0.5",
    )
    processes = [
        subprocess.Popen(
            [sys.executable, str(HELPER), "run", ITEM],
            env=run_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    results = [process.communicate(timeout=15) for process in processes]
    calls = env.runner_calls()
    assert calls.count(f"build {ITEM}") == 1
    assert calls.count(f"review {ITEM}") == 1
    assert calls.count(f"merge {ITEM}") == 1
    assert [process.returncode for process in processes] == [0, 0], results


def test_concurrent_runs_deliver_one_ping(env, monkeypatch):
    env.new_item(ITEM)
    env.work("run", ITEM, "--max-steps", "1")
    asked_id = env.ask_by_hand(ITEM, key=f"work-ask:{ITEM}:concurrent", default="hold")
    wl._loop_write(
        env.db,
        "start",
        ITEM,
        "decision",
        f"decision-{asked_id}",
        asked_event_id=asked_id,
    )

    concurrent_runs_at_claim(env, monkeypatch, "ping")

    assert len(env.ping_calls()) == 1, env.ping_calls()


def test_review_owner_guard_allows_one_reviewer(env, monkeypatch):
    new_with_quote(env, authority=True)
    env.work("run", ITEM, "--max-steps", "2")

    concurrent_runs_at_claim(env, monkeypatch, "review")

    assert env.runner_calls().count(f"review {ITEM}") == 1, env.runner_calls()


def test_merge_owner_guard_allows_one_merge(env, monkeypatch):
    new_with_quote(env, authority=True)
    env.work("run", ITEM, "--max-steps", "3")

    concurrent_runs_at_claim(env, monkeypatch, "merge")

    assert env.runner_calls().count(f"merge {ITEM}") == 1, env.runner_calls()
