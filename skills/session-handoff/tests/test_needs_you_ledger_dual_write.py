"""Close-side needs-you writes and their ledger events."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "skills" / "_lib"))

from ledger.store import Ledger, open_ledger
from ledger_import.importer import collect_asks
from ledger_import.asks import map_open_asks
sys.path.insert(0, str(ROOT / "skills" / "session-handoff"))
from needs_you_ledger_sync import main

SYNC = ROOT / "skills" / "session-handoff" / "needs_you_ledger_sync.py"

PLAIN = """## Open asks
### NY-1 — Approve the release window?
- effort: 2 minutes
- unblocks: scheduling
- default: Wait until next week
- added: 2026-10-10
- source: synthetic roadmap
- key: release-window

## Resolved
"""
PICK = """### NY-2 — Pick a hosting tier?
- effort: 2 minutes
- unblocks: hosting
- kind: option-pick
- options:
  - A: Small instance
  - B: Large instance
- recommendation: B — room to grow
- default: A — use small if unanswered
- added: 2026-10-10
- source: synthetic roadmap
- key: hosting-tier

"""


def run_sync(path: Path, db: Path | None, *extra: str):
    env = os.environ.copy()
    env.pop("LEDGER_DB", None)
    cmd = [sys.executable, str(SYNC), "--needs-you", str(path)]
    if db is not None:
        cmd += ["--db", str(db)]
    return subprocess.run(cmd + list(extra), capture_output=True, text=True, env=env)


def events(db: Path):
    with open_ledger(db, create=False) as lg:
        return lg.events()


def test_synthetic_close_writes_asks_once_and_preserves_markdown(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN.replace("## Resolved", PICK + "## Resolved"))
    before = path.read_bytes()
    with open_ledger(db):
        pass

    first = run_sync(path, db)
    assert first.returncode == 0, first.stderr
    assert "appended=4" in first.stdout
    assert path.read_bytes() == before
    recorded = events(db)
    assert [e.kind for e in recorded] == [
        "item.created", "decision.asked", "item.created", "decision.asked"
    ]
    assert {e.item_id for e in recorded if e.kind == "decision.asked"} == {"NY-1", "NY-2"}

    retry = run_sync(path, db)
    assert retry.returncode == 0, retry.stderr
    assert "appended=0" in retry.stdout
    assert [e.id for e in events(db)] == [e.id for e in recorded]
    assert path.read_bytes() == before


def test_key_based_retry_survives_heading_and_line_changes(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN)
    with open_ledger(db):
        pass
    assert run_sync(path, db).returncode == 0
    before = events(db)
    path.write_text(PLAIN.replace("## Open asks", "# New introduction\n\n## Open asks").replace(
        "Approve the release window?", "Approve the revised release window?"
    ))
    retry = run_sync(path, db)
    assert retry.returncode == 0, retry.stderr
    assert "appended=0" in retry.stdout
    assert [e.id for e in events(db)] == [e.id for e in before]
    assert next(e for e in before if e.kind == "decision.asked").idempotency_key == (
        "needs-you:release-window:decision.asked"
    )


def test_sync_reports_stale_ask_without_appending(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN)
    with open_ledger(db):
        pass
    assert run_sync(path, db).returncode == 0
    before = [event.id for event in events(db)]
    path.write_text(PLAIN.replace("2 minutes", "9 minutes"))
    result = run_sync(path, db)
    assert result.returncode == 0, result.stderr
    assert "appended=0 existing=1 stale=1" in result.stdout
    # The raw body holds the effort line too, so it changes with it.
    assert "stale ask NY-1: body, effort" in result.stdout, result.stdout
    assert [event.id for event in events(db)] == before


def test_sync_reports_fields_missing_from_earlier_ask(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN)
    _, created, asked = map_open_asks(path, PLAIN)[0]
    earlier = {name: value for name, value in asked.payload.items()
               if name not in {"effort", "unblocks", "added"}}
    with open_ledger(db) as lg:
        lg.append(kind=created.kind, payload=created.payload, item_id=created.item_id,
                  idempotency_key=created.idempotency_key, harness="pytest")
        lg.append(kind=asked.kind, payload=earlier, item_id=asked.item_id,
                  idempotency_key=asked.idempotency_key, harness="pytest")
    before = [event.id for event in events(db)]
    result = run_sync(path, db)
    assert result.returncode == 0, result.stderr
    assert "appended=0 existing=1 stale=1" in result.stdout
    assert "stale ask NY-1: added, effort, unblocks" in result.stdout, result.stdout
    assert [event.id for event in events(db)] == before


def test_sync_refuses_duplicate_open_ny_id(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text("""## Open asks
### NY-1 — First ask?
- default: First
- key: first-ask

### NY-1 — Second ask?
- default: Second
- key: second-ask

## Resolved
""")
    with open_ledger(db):
        pass
    result = run_sync(path, db)
    assert result.returncode == 3
    assert "duplicate needs-you id: NY-1" in result.stderr, result.stderr
    assert events(db) == []


def test_option_pick_maps_lettered_choices_and_plain_default(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN.replace("## Resolved", PICK + "## Resolved"))
    with open_ledger(db):
        pass
    assert run_sync(path, db).returncode == 0
    asks = {e.item_id: e.payload for e in events(db) if e.kind == "decision.asked"}
    assert asks["NY-1"]["options"] == [{"label": "Wait until next week"}]
    assert asks["NY-2"]["options"] == [
        {"label": "A", "description": "Small instance"},
        {"label": "B", "description": "Large instance"},
    ]
    assert asks["NY-2"]["recommendation"] == "B — room to grow"
    assert asks["NY-2"]["default"] == "A — use small if unanswered"
    assert asks["NY-2"]["question_id"] == "hosting-tier"


def test_held_entry_is_synced_with_importer_item_identity(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text("""## Open asks

## Held by Andrew
### NY-7 — Approve the held rollout?
- default: Keep rollout paused
- key: held-rollout

## Resolved
""")
    planned = collect_asks(path, path.read_text())
    assert [(item.item_id, item.events[0].idempotency_key) for item in planned] == [
        ("NY-7", "import:needs-you.md:held-rollout:item.created")
    ]
    with open_ledger(db) as lg:
        # The importer's own shape: the blocked item and its key note.
        for event in planned[0].events:
            lg.append(
                kind=event.kind, payload=event.payload,
                item_id=event.item_id, idempotency_key=event.idempotency_key,
            )
    response = run_sync(path, db)
    assert response.returncode == 0, response.stderr
    # Held = blocked with no open ask: the importer's item is recognized and
    # the sync adds no ask to it.
    assert [e.kind for e in events(db)] == ["item.created", "item.note"]
    with open_ledger(db, create=False) as lg:
        assert [row["status"] for row in lg.items()] == ["blocked"]
        assert lg.open_decisions() == []


def test_duplicate_key_across_open_and_held_refuses_without_events(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN.replace("## Resolved", """## Held by Andrew
### NY-3 — Approve the held rollout?
- default: Keep rollout paused
- key: release-window

## Resolved"""))
    with open_ledger(db):
        pass
    response = run_sync(path, db)
    assert response.returncode == 3, response.stderr
    assert "NY-1" in response.stderr and "NY-3" in response.stderr
    assert len(response.stderr.splitlines()) == 1
    assert events(db) == []


def test_duplicate_key_across_open_and_resolved_refuses_without_events(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN + """### NY-3 — Approve the previous rollout?
- default: Keep rollout paused
- key: release-window
- resolved: 2026-10-10 — answered
""")
    with open_ledger(db):
        pass
    response = run_sync(path, db)
    assert response.returncode == 3, response.stderr
    assert "NY-1" in response.stderr and "NY-3" in response.stderr
    assert len(response.stderr.splitlines()) == 1
    assert events(db) == []


def election(quote_ref: int | None):
    record = {
        "ask_key": "hosting-tier",
        "question": "Pick a hosting tier?",
        "chosen": "B",
        "chosen_description": "Large instance",
        "rejected": ["A"],
        "scope": "hosting for this release",
        "quotes": ["Choose B"],
    }
    if quote_ref is not None:
        record["quote_ref"] = quote_ref
    return json.dumps(record)


def test_election_from_just_resolved_entry_links_to_ask_once(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text("## Open asks\n\n## Resolved\n" + PICK + "- resolved: 2026-10-11 — answered\n")
    before = path.read_bytes()
    with open_ledger(db) as lg:
        utterance = lg.append(
            kind="utterance.captured", payload={"text": "Choose B for this release."},
            idempotency_key="synthetic-utterance",
        )
    answer = election(utterance.id)
    first = run_sync(path, db, "--election", answer)
    assert first.returncode == 0, first.stderr
    recorded = events(db)
    asked = next(e for e in recorded if e.kind == "decision.asked")
    elected = [e for e in recorded if e.kind == "decision.elected"]
    assert len(elected) == 1
    assert elected[0].payload["asked_event_id"] == asked.id
    assert elected[0].payload["question_id"] == "hosting-tier"
    assert elected[0].payload["quotes"] == ["Choose B"]
    assert path.read_bytes() == before
    retry = run_sync(path, db, "--election", answer)
    assert retry.returncode == 0, retry.stderr
    assert "appended=0" in retry.stdout
    assert [e.id for e in events(db)] == [e.id for e in recorded]


def test_election_question_whitespace_matches_once(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text("## Open asks\n" + PICK + "## Resolved\n")
    with open_ledger(db) as lg:
        utterance = lg.append(
            kind="utterance.captured", payload={"text": "Choose B"},
            idempotency_key="synthetic-utterance",
        )
    answer = json.loads(election(utterance.id))
    answer["question"] = "Pick  a hosting tier?  "
    first = run_sync(path, db, "--election", json.dumps(answer))
    assert first.returncode == 0, first.stderr
    recorded = events(db)
    assert [e.kind for e in recorded].count("decision.elected") == 1
    elected = next(e for e in recorded if e.kind == "decision.elected")
    assert elected.payload["question"] == "Pick a hosting tier?"
    retry = run_sync(path, db, "--election", json.dumps(answer))
    assert retry.returncode == 0, retry.stderr
    assert [e.id for e in events(db)] == [e.id for e in recorded]


@pytest.mark.parametrize("old,new,reason", [
    # The question is also the item's title, which the ledger's item-text rule
    # (display_control_character) checks first.
    ("Pick a hosting tier?", "Pick a \x1b[31mhosting tier?",
     "display_control_character:item.created.title"),
    ("Pick a hosting tier?", "Pick a hosting\u200btier?", "ask_control_character:question"),
    ("A: Small instance", "A: Small \x1binstance",
     "ask_control_character:options[0].description"),
])
def test_one_bad_ask_in_a_batch_refuses_the_whole_sync_with_nothing_written(
        tmp_path, old, new, reason):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN.replace("## Resolved", PICK.replace(old, new) + "## Resolved"))
    with open_ledger(db):
        pass
    result = run_sync(path, db)
    assert result.returncode == 3, result.stdout
    assert result.stderr.splitlines() == [f"ledger sync refused: NY-2: {reason}"]
    assert events(db) == []


def test_a_control_character_in_the_chosen_text_refuses_before_any_append(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text("## Open asks\n" + PICK + "## Resolved\n")
    with open_ledger(db) as lg:
        utterance = lg.append(
            kind="utterance.captured", payload={"text": "Choose B"},
            idempotency_key="synthetic-utterance",
        )
    answer = json.loads(election(utterance.id))
    answer["chosen"] = "B\x1b"
    response = run_sync(path, db, "--election", json.dumps(answer))
    assert response.returncode == 3, response.stderr
    assert response.stderr.splitlines() == [
        "ledger sync refused: election hosting-tier: ask_control_character:chosen"]
    assert [e.kind for e in events(db)] == ["utterance.captured"]


def test_a_clean_batch_writes_every_event_with_its_whitespace_normalised(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN.replace(
        "## Resolved", PICK.replace("A: Small instance", "A: Small\tinstance") + "## Resolved"))
    with open_ledger(db):
        pass
    result = run_sync(path, db)
    assert result.returncode == 0, result.stderr
    assert "appended=4" in result.stdout
    recorded = events(db)
    assert [(e.kind, e.item_id) for e in recorded] == [
        ("item.created", "NY-1"), ("decision.asked", "NY-1"),
        ("item.created", "NY-2"), ("decision.asked", "NY-2")]
    asked = recorded[-1].payload
    assert asked["question"] == "Pick a hosting tier?"
    assert asked["options"][0] == {"label": "A", "description": "Small instance"}


@pytest.mark.parametrize("question", [
    "Pick a different hosting tier?",
    "pick a hosting tier?",
])
def test_election_question_wording_or_case_difference_refuses_without_append(tmp_path, question):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text("## Open asks\n" + PICK + "## Resolved\n")
    with open_ledger(db) as lg:
        utterance = lg.append(
            kind="utterance.captured", payload={"text": "Choose B"},
            idempotency_key="synthetic-utterance",
        )
    answer = json.loads(election(utterance.id))
    answer["question"] = question
    response = run_sync(path, db, "--election", json.dumps(answer))
    assert response.returncode == 3, response.stderr
    assert "election question does not match ask NY-2" in response.stderr
    assert [e.kind for e in events(db)] == ["utterance.captured"]


@pytest.mark.parametrize("bad_ref,reason", [
    (None, "quote_ref"),
    (999, "quote_ref not found"),
    (0, "quote_ref"),
])
def test_missing_quote_ref_refuses_before_any_append(tmp_path, bad_ref, reason):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text("## Open asks\n" + PICK + "## Resolved\n")
    with open_ledger(db):
        pass
    response = run_sync(path, db, "--election", election(bad_ref))
    assert response.returncode == 3
    assert reason in response.stderr
    assert events(db) == []


def test_mismatched_quote_refuses_before_any_append(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text("## Open asks\n" + PICK + "## Resolved\n")
    with open_ledger(db) as lg:
        utterance = lg.append(
            kind="utterance.captured", payload={"text": "Choose A instead."},
            idempotency_key="synthetic-utterance",
        )
    response = run_sync(path, db, "--election", election(utterance.id))
    assert response.returncode == 3
    assert "quote is not a verbatim substring" in response.stderr
    assert [e.kind for e in events(db)] == ["utterance.captured"]


def test_already_elected_ask_refuses_before_new_ask_append(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text("## Open asks\n" + PICK + "## Resolved\n")
    with open_ledger(db) as lg:
        utterance = lg.append(
            kind="utterance.captured", payload={"text": "Choose B"},
            idempotency_key="synthetic-utterance",
        )
    answer = election(utterance.id)
    assert run_sync(path, db).returncode == 0
    with open_ledger(db) as lg:
        asked = next(e for e in lg.events() if e.kind == "decision.asked")
        lg.append(
            kind="decision.elected", item_id="NY-2",
            payload={
                "question": "Pick a hosting tier?", "chosen": "A",
                "chosen_description": "Small instance", "rejected": ["B"],
                "scope": "hosting for this release", "quote_ref": utterance.id,
                "quotes": ["Choose B"], "asked_event_id": asked.id,
                "question_id": "hosting-tier",
            },
            idempotency_key="other-election",
        )
    path.write_text("## Open asks\n" + PICK + PLAIN.replace("## Open asks\n", ""))
    before = [e.id for e in events(db)]
    response = run_sync(path, db, "--election", answer)
    assert response.returncode == 3, response.stderr
    assert "not an open decision.asked" in response.stderr
    assert [e.id for e in events(db)] == before


def test_wrong_ask_key_question_refuses_before_any_append(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN.replace("## Resolved", PICK + "## Resolved"))
    with open_ledger(db) as lg:
        utterance = lg.append(
            kind="utterance.captured", payload={"text": "Choose B"},
            idempotency_key="synthetic-utterance",
        )
    answer = json.loads(election(utterance.id))
    answer["ask_key"] = "release-window"
    response = run_sync(path, db, "--election", json.dumps(answer))
    assert response.returncode == 3, response.stderr
    assert "election question does not match ask NY-1" in response.stderr
    assert [e.kind for e in events(db)] == ["utterance.captured"]


def test_mid_run_append_failure_reports_landed_event_count(tmp_path, monkeypatch, capsys):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN)
    with open_ledger(db):
        pass
    append = Ledger.append
    calls = 0

    def fail_second(self, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise sqlite3.OperationalError("synthetic write failure")
        return append(self, **kwargs)

    monkeypatch.setattr(Ledger, "append", fail_second)
    assert main(["--needs-you", str(path), "--db", str(db)]) == 3
    stderr = capsys.readouterr().err
    assert "synthetic write failure; 1 event appended before failure" in stderr
    assert len(stderr.splitlines()) == 1
    assert [e.kind for e in events(db)] == ["item.created"]


def test_failed_append_is_reported(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN)
    db.write_bytes(b"not a SQLite database")
    response = run_sync(path, db)
    assert response.returncode == 3
    assert response.stderr.startswith("ledger sync refused: ")
    assert "database" in response.stderr.lower()
    assert len(response.stderr.splitlines()) == 1


def test_plan_writes_nothing(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN)
    before = path.read_bytes()
    with open_ledger(db):
        pass
    db_before = db.read_bytes()
    response = run_sync(path, db, "--plan")
    assert response.returncode == 0, response.stderr
    assert events(db) == []
    assert db.read_bytes() == db_before
    assert path.read_bytes() == before
    assert "needs-you:release-window:decision.asked" in response.stdout


def test_unconfigured_ledger_is_explicit(tmp_path):
    path = tmp_path / "needs-you.md"
    path.write_text(PLAIN)
    response = run_sync(path, None)
    assert response.returncode == 2
    assert response.stderr.strip() == "ledger not configured; dual-write skipped"


def test_missing_db_path_is_refused_without_creating_it(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "absent.db"
    path.write_text(PLAIN)
    response = run_sync(path, db)
    assert response.returncode == 3, response.stderr
    assert "database does not exist" in response.stderr
    assert not db.exists()


HELD_PICK = "## Open asks\n\n## Held by Andrew\n" + PICK + "## Resolved\n"


def _old_sync_held_ask(path: Path, db: Path) -> None:
    """Write what this sync used to write for a held entry: an open ask."""
    from ledger_import.asks import ask_events

    item = next(row for row in collect_asks(path, path.read_text()) if row.item_id == "NY-2")
    with open_ledger(db) as lg:
        for event in ask_events(item):
            lg.append(kind=event.kind, payload=event.payload, item_id=event.item_id,
                      idempotency_key=event.idempotency_key, harness="session-handoff")


def _status_and_open(db: Path):
    with open_ledger(db, create=False) as lg:
        return ({row["item_id"]: row["status"] for row in lg.items()},
                [row["item_id"] for row in lg.open_decisions()])


def test_held_entry_syncs_as_blocked_item_without_ask(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD_PICK)
    with open_ledger(db):
        pass
    first = run_sync(path, db)
    assert first.returncode == 0, first.stderr
    assert "appended=2" in first.stdout
    assert [e.kind for e in events(db)] == ["item.created", "item.note"]
    assert _status_and_open(db) == ({"NY-2": "blocked"}, [])
    retry = run_sync(path, db)
    assert "appended=0" in retry.stdout, retry.stdout
    # The importer recognizes the synced held item and adds nothing.
    from ledger_import.importer import build_plan

    stored = {e.idempotency_key: {"id": e.id, "kind": e.kind, "item_id": e.item_id,
                                  "payload": e.payload} for e in events(db)}
    plan = build_plan(needs_you=path, existing_items={
        "NY-2": {"type": "decision"}}, existing_events=stored)
    assert plan.items == [] and plan.pending_events == [] and plan.ambiguous == []


def test_sync_withdraws_an_open_ask_left_on_a_held_entry(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD_PICK)
    _old_sync_held_ask(path, db)
    assert _status_and_open(db) == ({"NY-2": "blocked"}, ["NY-2"]), "old shape fixture"
    asks_before = [e.id for e in events(db) if e.kind == "decision.asked"]
    first = run_sync(path, db)
    assert first.returncode == 0, first.stderr
    assert "appended=1" in first.stdout, first.stdout
    assert events(db)[-1].kind == "item.state"
    assert _status_and_open(db) == ({"NY-2": "blocked"}, [])
    assert [e.id for e in events(db) if e.kind == "decision.asked"] == asks_before
    retry = run_sync(path, db)
    assert "appended=0" in retry.stdout, retry.stdout


def test_sync_reopens_an_entry_that_left_held(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD_PICK)
    _old_sync_held_ask(path, db)
    assert run_sync(path, db).returncode == 0
    path.write_text("## Open asks\n" + PICK + "## Held by Andrew\n\n## Resolved\n")
    moved = run_sync(path, db)
    assert moved.returncode == 0, moved.stderr
    assert "appended=1" in moved.stdout, moved.stdout
    assert _status_and_open(db) == ({"NY-2": "open"}, ["NY-2"])


def test_election_answers_a_held_ask_the_sync_withdrew(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD_PICK)
    _old_sync_held_ask(path, db)
    assert run_sync(path, db).returncode == 0
    with open_ledger(db) as lg:
        utterance = lg.append(
            kind="utterance.captured", payload={"text": "Choose B for this release."},
            idempotency_key="synthetic-utterance",
        )
    path.write_text("## Open asks\n\n## Held by Andrew\n\n## Resolved\n" + PICK
                    + "- resolved: 2026-10-11 — answered\n")
    answer = election(utterance.id)
    result = run_sync(path, db, "--election", answer)
    assert result.returncode == 0, result.stderr
    asked = next(e for e in events(db) if e.kind == "decision.asked")
    elected = [e for e in events(db) if e.kind == "decision.elected"]
    assert [e.payload["asked_event_id"] for e in elected] == [asked.id]
    assert _status_and_open(db)[1] == []
    assert "appended=0" in run_sync(path, db, "--election", answer).stdout


def _set_state(db: Path, item_id: str, status: str) -> None:
    """Set a state the way a person does, through ``ledger state``."""
    env = os.environ.copy()
    env.pop("LEDGER_DB", None)
    env["LEDGER_HARNESS"] = "pytest"
    env["PYTHONPATH"] = str(ROOT / "skills" / "_lib")
    result = subprocess.run(
        [sys.executable, "-m", "ledger.cli", "--db", str(db), "state", item_id,
         "--status", status],
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr + result.stdout


OPEN_PICK = "## Open asks\n" + PICK + "## Held by Andrew\n\n## Resolved\n"


def test_sync_does_not_reblock_a_manual_reopen(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD_PICK)
    with open_ledger(db):
        pass
    assert run_sync(path, db).returncode == 0
    _set_state(db, "NY-2", "open")
    for _ in range(2):
        retry = run_sync(path, db)
        assert retry.returncode == 0, retry.stderr
        assert "appended=0" in retry.stdout, retry.stdout
    assert _status_and_open(db) == ({"NY-2": "open"}, [])


def test_sync_keeps_a_manual_reopen_and_withdraws_the_held_ask(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD_PICK)
    _old_sync_held_ask(path, db)
    assert run_sync(path, db).returncode == 0
    _set_state(db, "NY-2", "open")
    first = run_sync(path, db)
    assert "appended=1" in first.stdout, first.stdout
    assert events(db)[-1].kind == "decision.held"
    assert _status_and_open(db) == ({"NY-2": "open"}, [])
    assert "appended=0" in run_sync(path, db).stdout


def test_sync_withdraws_a_held_ask_on_a_claimed_item_without_state(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD_PICK)
    _old_sync_held_ask(path, db)
    _set_state(db, "NY-2", "claimed")
    states = [e.id for e in events(db) if e.kind == "item.state"]
    result = run_sync(path, db)
    assert result.returncode == 0, result.stderr
    assert [e.id for e in events(db) if e.kind == "item.state"] == states
    assert _status_and_open(db) == ({"NY-2": "claimed"}, [])
    path.write_text(OPEN_PICK)
    assert run_sync(path, db).returncode == 0
    assert _status_and_open(db) == ({"NY-2": "claimed"}, ["NY-2"])


def test_keyless_held_entry_gaining_a_key_matches_the_importer(tmp_path):
    from ledger_import.importer import apply_plan, build_plan

    keyless = HELD_PICK.replace("- key: hosting-tier\n", "")
    shapes = {}
    for writer in ("sync", "import"):
        path, db = tmp_path / writer / "needs-you.md", tmp_path / writer / "ledger.db"
        path.parent.mkdir()
        path.write_text(keyless)
        with open_ledger(db) as lg:
            if writer == "import":
                apply_plan(lg, build_plan(needs_you=path), {})
        if writer == "sync":
            assert run_sync(path, db).returncode == 0
        path.write_text(OPEN_PICK)
        if writer == "sync":
            result = run_sync(path, db)
            assert result.returncode == 0, result.stderr
        else:
            stored = {e.idempotency_key: {"id": e.id, "kind": e.kind, "item_id": e.item_id,
                                          "payload": e.payload} for e in events(db)}
            plan = build_plan(needs_you=path, existing_items={"NY-2": {"type": "decision"}},
                              existing_events=stored)
            assert plan.ambiguous == [] and plan.items == []
            with open_ledger(db, create=False) as lg:
                apply_plan(lg, plan, {})
        shapes[writer] = [(e.kind, e.idempotency_key) for e in events(db)]
        assert _status_and_open(db) == ({"NY-2": "open"}, ["NY-2"])
    assert shapes["sync"] == shapes["import"]


def test_sync_refuses_an_existing_decision_carrying_another_key(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN)
    with open_ledger(db) as lg:
        lg.append(kind="item.created", payload={"type": "decision", "title": "Other"},
                  item_id="NY-1", idempotency_key="other:created")
        lg.append(kind="item.note", payload={"text": "key: other-key"},
                  item_id="NY-1", idempotency_key="other:key")
    result = run_sync(path, db)
    assert result.returncode == 3
    assert "carries key other-key, not release-window" in result.stderr, result.stderr
    assert len(events(db)) == 2


def _states_after(db: Path, after: int):
    return [e.payload["status"] for e in events(db) if e.kind == "item.state" and e.id > after]


def test_sync_model_check_claim_hold_reopen_hold_does_not_reblock(tmp_path):
    # SO, Pclaimed, SH, Popen, SH
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    with open_ledger(db):
        pass
    path.write_text(OPEN_PICK)
    assert run_sync(path, db).returncode == 0
    _set_state(db, "NY-2", "claimed")
    path.write_text(HELD_PICK)
    assert run_sync(path, db).returncode == 0
    assert events(db)[-1].kind == "decision.held"
    _set_state(db, "NY-2", "open")
    reopened = events(db)[-1].id
    for _ in range(2):
        result = run_sync(path, db)
        assert result.returncode == 0, result.stderr
        assert "appended=0" in result.stdout, result.stdout
    assert _states_after(db, reopened) == []
    assert _status_and_open(db) == ({"NY-2": "open"}, [])


def test_sync_never_overwrites_or_releases_a_person_block(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    with open_ledger(db):
        pass
    path.write_text(OPEN_PICK)
    assert run_sync(path, db).returncode == 0
    _set_state(db, "NY-2", "blocked")
    with open_ledger(db, create=False) as lg:
        later = lg.append(kind="decision.asked",
                          payload={"question": "Follow-up?", "options": [{"label": "A"}]},
                          item_id="NY-2", idempotency_key="pytest:later-ask").id
    blocked = events(db)[-1].id
    path.write_text(HELD_PICK)
    assert run_sync(path, db).returncode == 0
    assert _states_after(db, blocked) == []
    assert _status_and_open(db) == ({"NY-2": "blocked"}, [])
    path.write_text(OPEN_PICK)
    assert run_sync(path, db).returncode == 0
    assert _states_after(db, blocked) == [], "the person's block stays"
    with open_ledger(db, create=False) as lg:
        # The person's block keeps its questions open once the markers lift.
        asks = [event.id for event in lg.events(kind="decision.asked")]
        assert [row["asked_event_id"] for row in lg.open_decisions()] == asks
        assert later in asks
        assert [row["status"] for row in lg.items()] == ["blocked"]


def test_sync_refuses_a_held_entry_whose_key_changed(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    with open_ledger(db):
        pass
    path.write_text(HELD_PICK.replace("hosting-tier", "old-key"))
    assert run_sync(path, db).returncode == 0
    before = [e.id for e in events(db)]
    path.write_text(HELD_PICK.replace("hosting-tier", "new-key"))
    result = run_sync(path, db)
    assert result.returncode == 3
    assert "NY-2: existing decision carries key old-key, not new-key" in result.stderr
    assert [e.id for e in events(db)] == before


def test_sync_refuses_one_bad_entry_and_appends_the_rest(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN.replace("## Resolved", PICK + "## Resolved"))
    with open_ledger(db) as lg:
        lg.append(kind="item.created", payload={"type": "decision", "title": "Other"},
                  item_id="NY-1", idempotency_key="other:created")
        lg.append(kind="item.note", payload={"text": "key: other-key"},
                  item_id="NY-1", idempotency_key="other:key")
    result = run_sync(path, db)
    assert result.returncode == 3
    assert "appended=2" in result.stdout and "refused=1" in result.stdout, result.stdout
    assert result.stderr.splitlines() == [
        "ledger sync refused: NY-1: existing decision carries key other-key, not release-window"]
    assert [(e.kind, e.item_id) for e in events(db)][2:] == [
        ("item.created", "NY-2"), ("decision.asked", "NY-2")]


def test_sync_never_reblocks_a_reopen_after_a_person_block_and_a_hold(tmp_path):
    # SO, Pblocked, SH, Popen, SH
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    with open_ledger(db):
        pass
    path.write_text(OPEN_PICK)
    assert run_sync(path, db).returncode == 0
    _set_state(db, "NY-2", "blocked")
    path.write_text(HELD_PICK)
    assert run_sync(path, db).returncode == 0
    assert events(db)[-1].kind == "decision.held", "the hold is recorded by a marker"
    _set_state(db, "NY-2", "open")
    reopened = events(db)[-1].id
    for _ in range(2):
        result = run_sync(path, db)
        assert result.returncode == 0, result.stderr
        assert "appended=0" in result.stdout, result.stdout
    assert _states_after(db, reopened) == []
    assert _status_and_open(db) == ({"NY-2": "open"}, [])


def test_sync_refuses_a_new_entry_whose_key_another_item_owns(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN.replace("## Resolved", "## Held by Andrew\n" + PICK + "## Resolved"))
    with open_ledger(db) as lg:
        lg.append(kind="item.created", payload={"type": "decision", "title": "Other"},
                  item_id="NY-99", idempotency_key="other:created")
        lg.append(kind="item.note", payload={"text": "unrelated"}, item_id="NY-99",
                  idempotency_key="import:needs-you.md:hosting-tier:item.note")
    result = run_sync(path, db)
    assert result.returncode == 3
    assert result.stderr.splitlines() == [
        "ledger sync refused: NY-2: key import:needs-you.md:hosting-tier:item.note "
        "already belongs to item.note on NY-99"]
    assert [e.kind for e in events(db) if e.item_id == "NY-2"] == []
    assert [e.kind for e in events(db) if e.item_id == "NY-1"] == [
        "item.created", "decision.asked"]


def test_sync_records_a_hold_on_an_elected_ask_and_never_reblocks_a_later_reopen(tmp_path):
    # E, SH, Popen, SH: every ask is elected, so the hold is recorded on the
    # latest ask; the person's later open is then left alone.
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text("## Open asks\n\n## Resolved\n" + PICK + "- resolved: 2026-10-11 — answered\n")
    with open_ledger(db) as lg:
        utterance = lg.append(
            kind="utterance.captured", payload={"text": "Choose B for this release."},
            idempotency_key="synthetic-utterance",
        )
    assert run_sync(path, db, "--election", election(utterance.id)).returncode == 0
    path.write_text(HELD_PICK)
    assert run_sync(path, db).returncode == 0
    assert events(db)[-1].kind == "decision.held"
    _set_state(db, "NY-2", "open")
    reopened = events(db)[-1].id
    result = run_sync(path, db)
    assert result.returncode == 0, result.stderr
    assert "appended=0" in result.stdout, result.stdout
    assert _states_after(db, reopened) == []
    assert _status_and_open(db) == ({"NY-2": "open"}, [])


def test_sync_refuses_an_open_entry_whose_key_another_item_owns(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(PLAIN.replace("## Resolved", PICK + "## Resolved"))
    with open_ledger(db) as lg:
        lg.append(kind="item.created", payload={"type": "decision", "title": "Other"},
                  item_id="NY-99", idempotency_key="other:created")
        lg.append(kind="item.note", payload={"text": "unrelated"}, item_id="NY-99",
                  idempotency_key="import:needs-you.md:hosting-tier:item.created")
    result = run_sync(path, db)
    assert result.returncode == 3
    assert result.stderr.splitlines() == [
        "ledger sync refused: NY-2: key import:needs-you.md:hosting-tier:item.created "
        "already belongs to item.note on NY-99"]
    assert [e.kind for e in events(db) if e.item_id == "NY-2"] == []
    assert [e.kind for e in events(db) if e.item_id == "NY-1"] == [
        "item.created", "decision.asked"]


def test_sync_records_a_hold_on_an_askless_legacy_item_and_keeps_a_later_reopen(tmp_path):
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(OPEN_PICK)
    item = next(row for row in collect_asks(path, OPEN_PICK) if row.item_id == "NY-2")
    with open_ledger(db) as lg:
        # An older import's shape: an Open decision with its key note, no ask.
        for event in item.events:
            lg.append(kind=event.kind, payload=event.payload, item_id=event.item_id,
                      idempotency_key=event.idempotency_key)
    _set_state(db, "NY-2", "claimed")
    path.write_text(HELD_PICK)
    first = run_sync(path, db)
    assert first.returncode == 0, first.stderr
    assert events(db)[-1].kind == "decision.held"
    assert "asked_event_id" not in events(db)[-1].payload
    _set_state(db, "NY-2", "open")
    reopened = events(db)[-1].id
    for _ in range(2):
        result = run_sync(path, db)
        assert result.returncode == 0, result.stderr
        assert "appended=0" in result.stdout, result.stdout
    assert _states_after(db, reopened) == []
    assert _status_and_open(db) == ({"NY-2": "open"}, [])


def test_sync_elects_a_managed_items_ask_after_releasing_its_marker(tmp_path):
    from ledger.loop import manage_item

    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    with open_ledger(db) as lg:
        utterance = lg.append(
            kind="utterance.captured", payload={"text": "Choose B for this release."},
            idempotency_key="synthetic-utterance",
        )
    path.write_text(OPEN_PICK)
    assert run_sync(path, db).returncode == 0
    with open_ledger(db, create=False) as lg:
        manage_item(lg, "NY-2", idempotency_key="pytest:manage")
    managed = events(db)[-1].id
    path.write_text(HELD_PICK)
    assert run_sync(path, db).returncode == 0
    assert events(db)[-1].kind == "decision.held", "a managed item is withdrawn by marker"
    path.write_text("## Open asks\n\n## Held by Andrew\n\n## Resolved\n" + PICK
                    + "- resolved: 2026-10-11 — answered\n")
    result = run_sync(path, db, "--election", election(utterance.id))
    assert result.returncode == 0, result.stderr
    assert [e.kind for e in events(db) if e.id > managed] == [
        "decision.held", "decision.held", "decision.elected"], "release, then elect"
    assert not [e for e in events(db) if e.kind == "item.state" and e.id > managed]
