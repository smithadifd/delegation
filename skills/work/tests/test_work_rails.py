"""Decision timing, phase order, and card write-target rails."""
from __future__ import annotations

import time

import pytest

import work_loop as wl

ITEM = "it-rail"
PR = "https://example.invalid/synthetic/pull/1"


def test_record_requires_a_prior_loop_intent(env):
    env.new_item(ITEM)
    env.work("record", ITEM, "claim")
    out = env.work("record", ITEM, "built", "--pr", PR, expect=4)
    assert "out of phase" in out["error"]
    assert not any(event.kind == "loop.done" for event in env.events())


def test_explicit_ask_defaults_without_blocking_and_is_loop_owned(env):
    env.new_item(ITEM)
    started = time.monotonic()
    out = env.work(
        "ask",
        ITEM,
        "--question",
        "Split?",
        "--recommendation",
        "split",
        "--default",
        "single",
        WORK_DECISION_TIMEOUT="0.1",
        timeout=10,
    )
    # Hosted CI observed 2.55 s; 10 s is the new bounded ceiling.
    assert time.monotonic() - started < 10
    assert out["data"]["resolved"] == "default"
    assert out["data"]["chosen"] == "single"
    operations = [
        event.payload.get("operation")
        for event in env.events()
        if event.item_id == ITEM and event.kind.startswith("loop.")
    ]
    assert operations == [None, "decision", "ping", "ping", "decision"]
    assert len(env.ping_calls()) == 1


def test_foreign_decision_ask_is_not_loop_authority_and_is_not_pinged(env):
    env.new_item(ITEM)
    env.work("run", ITEM, "--max-steps", "1")
    env.ask_by_hand(ITEM, key="work-ask:forged")
    out = env.work("next", ITEM)
    assert out["data"]["step"] == "build"
    assert env.ping_calls() == []


def test_merge_ask_defaults_once_and_resume_stays_held(env):
    env.new_item(ITEM)
    env.utterance()
    out = env.work("run", ITEM)
    assert out["data"]["stopped_at"] == "hold"
    asks = [event for event in env.events() if event.item_id == ITEM and event.kind == "decision.asked"]
    assert len(asks) == 1 and len(env.ping_calls()) == 1
    resumed = env.work("run", ITEM)
    assert resumed["data"]["stopped_at"] == "hold"
    assert len([event for event in env.events() if event.item_id == ITEM and event.kind == "decision.asked"]) == 1
    assert len(env.ping_calls()) == 1


@pytest.mark.parametrize("name", ["wave-current.md", "needs-you.md", "item.md", "notes.txt"])
def test_card_md_refuses_non_card_destinations_before_writing(env, name):
    env.new_item(ITEM)
    out = env.work("run", ITEM, "--card-md", str(env.tmp / name), expect=3)
    assert "must name a *.card.md" in out["error"]
    assert [event.kind for event in env.events() if event.item_id == ITEM] == ["item.created"]


def test_card_md_refuses_symlink_to_non_card_file(env):
    env.new_item(ITEM)
    target = env.tmp / "target.txt"
    target.write_text("keep")
    link = env.tmp / "allowed.card.md"
    link.symlink_to(target)
    out = env.work("run", ITEM, "--card-md", str(link), expect=3)
    assert "refuses to overwrite" in out["error"]
    assert target.read_text() == "keep"


def test_claim_refuses_a_held_needs_you_decision(env):
    # A Held needs-you entry is a blocked decision under the held mapping's own
    # block; the loop must not take it, or that block could never be released.
    needs_you = env.tmp / "needs-you.md"
    held = ("## Open asks\n\n## Held by Andrew\n### NY-7 — Approve the rollout?\n"
            "- default: Keep it paused\n- key: held-rollout\n\n## Resolved\n")
    needs_you.write_text(held)
    env.ledger("import", "--apply", "--needs-you", str(needs_you))
    refused = env.work("record", "NY-7", "claim", expect=3)
    assert refused["ok"] is False
    assert "held-needs-you-item:NY-7" in refused["error"], refused
    assert "loop.managed" not in env.kinds("NY-7")
    # Back in Open asks the block is released and the loop may take it.
    needs_you.write_text(held.replace("## Held by Andrew\n", "").replace(
        "## Resolved", "## Held by Andrew\n\n## Resolved"))
    env.ledger("import", "--apply", "--needs-you", str(needs_you))
    claimed = env.work("record", "NY-7", "claim")
    assert claimed["ok"] is True
    assert "loop.managed" in env.kinds("NY-7")


def _ping_ask(env, monkeypatch):
    for name in ("WORK_PING_CMD", "OWNER_NOTIFY_CMD"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.env.items():
        if name != "WORK_PING_CMD":
            monkeypatch.setenv(name, value)
    env.new_item(ITEM)
    env.work("record", ITEM, "claim")
    asked_id = env.ask_by_hand(ITEM, question="Split?", default="single")
    return {"id": asked_id, "question": "Split?", "default": "single"}


@pytest.mark.parametrize("configured", [None, ""])
def test_unconfigured_ping_writes_no_ledger_event(env, monkeypatch, capsys, configured):
    ask = _ping_ask(env, monkeypatch)
    if configured is not None:
        for name in ("WORK_PING_CMD", "OWNER_NOTIFY_CMD"):
            monkeypatch.setenv(name, configured)
    before = env.events()

    def unexpected_send(*args, **kwargs):
        raise AssertionError("an unconfigured ping must not send")

    with monkeypatch.context() as isolated:
        isolated.setattr(wl.subprocess, "run", unexpected_send)
        assert wl.ping(ITEM, ask, env.db) == 0
    assert env.events() == before, "an unconfigured ping must write no ledger event"
    assert capsys.readouterr().err == "work: no owner notifier configured; ping skipped\n"
    assert env.ping_calls() == []

    monkeypatch.setenv("OWNER_NOTIFY_CMD", env.env["WORK_PING_CMD"])
    assert wl.ping(ITEM, ask, env.db) == 0
    assert wl.ping(ITEM, ask, env.db) == 0
    assert len(env.ping_calls()) == 1
    assert [event.kind for event in env.events()[len(before):]] == ["loop.intent", "loop.done"]


@pytest.mark.parametrize("selection", ["shared", "own", "empty"])
def test_ping_resolves_command_and_finishes_once(env, monkeypatch, selection):
    ask = _ping_ask(env, monkeypatch)
    monkeypatch.setenv("OWNER_NOTIFY_CMD", env.env["WORK_PING_CMD"])
    if selection == "own":
        monkeypatch.setenv("WORK_PING_CMD", env.env["WORK_PING_CMD"])
        monkeypatch.setenv("OWNER_NOTIFY_CMD", str(env.tmp / "must-not-run"))
    elif selection == "empty":
        monkeypatch.setenv("WORK_PING_CMD", "")
    before = env.events()
    assert wl.ping(ITEM, ask, env.db) == 0, "the selected notifier must run successfully"
    assert wl.ping(ITEM, ask, env.db) == 0
    assert env.ping_calls() == [[
        "--why", f"item {ITEM}; elect with asked_event_id={ask['id']}",
        "--default", "single", "--source", "work", "--", "Split?",
    ]]
    written = env.events()[len(before):]
    assert [event.kind for event in written] == ["loop.intent", "loop.done"]
    assert all(event.payload["asked_event_id"] == ask["id"] for event in written)
    assert all(event.payload["target"] == "discord" for event in written)
