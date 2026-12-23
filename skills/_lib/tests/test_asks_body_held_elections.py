"""Needs-you asks keep their full entry, held entries carry no open ask, and
standing elections import as decided.

Every ledger here is a fresh database under tmp_path filled from synthetic
markdown; nothing reads a live ledger or live notes.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

# The ledger and this import live in skills/_lib, beside these tests.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger_import.asks import ask_events, changed_ask_fields, map_open_asks
from ledger.card import project_card
from ledger_import.importer import collect_asks, collect_elections, read_needs_you
from ledger.loop import manage_item
from ledger.store import open_ledger

ROOT = Path(__file__).resolve().parents[3]

FULL = """## Open asks
### NY-1 — Run the **release** check?
- kind: hands-on
- ask: Run the release check
  on your machine, then paste the summary line.
- choices: now or after the freeze
- default: Wait until Monday
- added: 2026-10-10
- key: release-check

Prose after the bullets explains why the check matters.

### NY-2 — Pick a hosting tier?
- default: Stay small
- key: hosting-tier

## Held by Andrew

## Resolved
"""

# Every byte between the NY-1 heading and the NY-2 heading, blank lines kept.
FULL_BODY = """- kind: hands-on
- ask: Run the release check
  on your machine, then paste the summary line.
- choices: now or after the freeze
- default: Wait until Monday
- added: 2026-10-10
- key: release-check

Prose after the bullets explains why the check matters.

"""

HELD = """## Open asks

## Held by Andrew
### NY-7 — Run the rollout script on the Studio (your hands)?
- kind: hands-on
- ask: Run the rollout script on the Studio and paste the result.
- default: Keep the rollout paused
- key: held-rollout

## Resolved
"""

OPEN = HELD.replace("## Held by Andrew\n", "").replace(
    "## Resolved", "## Held by Andrew\n\n## Resolved")

ELECTIONS = """# Memory — decisions (synthetic)

- [STANDING ELECTION 2026-01-02: synthetic-rule-alpha](synthetic-rule-alpha.md) — prose
- [an ordinary note](ordinary.md)
- [STANDING: synthetic-rule-beta](synthetic-rule-beta.md) trailing words
"""


def _env() -> dict:
    env = os.environ.copy()
    env.pop("LEDGER_DB", None)
    env["LEDGER_HARNESS"] = "pytest"
    env["PYTHONPATH"] = str(ROOT / "skills/_lib")
    return env


def _run_import(db: Path, mode: str, *sources: str) -> dict:
    result = subprocess.run(
        [sys.executable, "-m", "ledger_import.import_cli", "--json", "--db", str(db), "import", mode,
         *sources],
        capture_output=True, text=True, env=_env(),
    )
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)["data"]


def _set_state(db: Path, item_id: str, status: str) -> None:
    """Set a state the way a person does, through ``ledger state``."""
    result = subprocess.run(
        [sys.executable, "-m", "ledger.cli", "--db", str(db), "state", item_id,
         "--status", status],
        capture_output=True, text=True, env=_env(),
    )
    assert result.returncode == 0, result.stderr + result.stdout


def _append(lg, event, **extra) -> int:
    return lg.append(kind=event.kind, payload=event.payload, item_id=event.item_id,
                     idempotency_key=event.idempotency_key, harness="pytest",
                     channel="imported", provenance_class="imported", **extra).id


def _asks(db: Path) -> dict:
    with open_ledger(db, create=False) as lg:
        return {event.item_id: event for event in lg.events(kind="decision.asked")}


def _open_items(db: Path) -> list[str]:
    with open_ledger(db, create=False) as lg:
        return sorted(row["item_id"] for row in lg.open_decisions())


def _status(db: Path, item_id: str = "NY-7") -> str:
    with open_ledger(db, create=False) as lg:
        return next(row["status"] for row in lg.items() if row["item_id"] == item_id)


def _kinds(db: Path, item_id: str = "NY-7") -> list[str]:
    with open_ledger(db, create=False) as lg:
        return [event.kind for event in lg.events(item_id=item_id)]


# --- full ask body --------------------------------------------------------


def test_ask_keeps_raw_body_and_raw_title(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(FULL)
    _run_import(db, "--apply", "--needs-you", str(path))
    payload = _asks(db)["NY-1"].payload
    assert payload["body"] == FULL_BODY
    assert payload["title_raw"] == "Run the **release** check?"
    assert payload["question"] == "Run the release check?"
    # The lossy mapped copy is unchanged: first line only, no unmapped bullet.
    assert payload["ask"] == "Run the release check"
    assert "choices" not in payload


def test_body_is_byte_exact_with_crlf_and_unicode_separators(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    body = ("\r\n- ask: Paste the line and the next\r\n- note: a\x85b\x0cc\r\n"
            "- default: Wait\r\n- key: crlf-ask\r\n\r\n\r\n")
    text = "## Open asks\r\n### NY-3 — Spaced **title**  \r\n" + body + "## Resolved\r\n"
    path.write_bytes(text.encode("utf-8"))
    assert read_needs_you(path) == text, "the reader must not translate newlines"
    _run_import(db, "--apply", "--needs-you", str(path))
    payload = _asks(db)["NY-3"].payload
    assert payload["body"] == body
    assert payload["title_raw"] == "Spaced **title**  "
    assert payload["question"] == "Spaced title"
    assert payload["default"] == "Wait"
    assert _run_import(db, "--apply", "--needs-you", str(path))["stale_asks"] == []


def test_body_keeps_blank_lines_at_both_edges(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text("## Open asks\n### NY-4 — Edges?\n\n\n- default: Wait\n- key: edges\n\n\n")
    _run_import(db, "--apply", "--needs-you", str(path))
    assert _asks(db)["NY-4"].payload["body"] == "\n\n- default: Wait\n- key: edges\n\n\n"


def test_reimport_of_unchanged_file_adds_nothing(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(FULL)
    first = _run_import(db, "--apply", "--needs-you", str(path))
    assert first["appended"] > 0
    again = _run_import(db, "--apply", "--needs-you", str(path))
    assert again["appended"] == 0
    assert again["pending_events"] == []
    assert again["stale_asks"] == []


def test_ask_imported_before_body_is_neither_reasked_nor_stale(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(FULL)
    with open_ledger(db) as lg:
        for item, created, asked in map_open_asks(path, FULL):
            old = {name: value for name, value in asked.payload.items()
                   if name not in {"body", "title_raw"}}
            for event in (created, *item.events[1:]):
                _append(lg, event)
            lg.append(kind=asked.kind, payload=old, item_id=asked.item_id,
                      idempotency_key=asked.idempotency_key, harness="pytest")
        before = [event.id for event in lg.events()]
    planned = _run_import(db, "--plan", "--needs-you", str(path))
    assert planned["pending_events"] == [], "an older ask must not be asked again"
    assert planned["stale_asks"] == [], "a missing body alone must not make an ask stale"
    assert _run_import(db, "--apply", "--needs-you", str(path))["appended"] == 0
    with open_ledger(db, create=False) as lg:
        assert [event.id for event in lg.events()] == before


def test_body_change_on_an_ask_with_a_body_is_stale(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(FULL)
    _run_import(db, "--apply", "--needs-you", str(path))
    path.write_text(FULL.replace("explains why", "says why"))
    planned = _run_import(db, "--plan", "--needs-you", str(path))
    assert [row["changed_fields"] for row in planned["stale_asks"]] == [["body"]]
    assert planned["pending_events"] == []


def test_late_fields_are_compared_once_stored() -> None:
    mapped = {"question": "Q?", "body": "new", "title_raw": "Q?"}
    assert changed_ask_fields({"question": "Q?"}, mapped) == []
    assert changed_ask_fields({"question": "Q?", "body": "old"}, mapped) == ["body"]
    assert changed_ask_fields({"question": "Q?", "body": "new"}, {"question": "Q?"}) == ["body"]


# --- standing elections ---------------------------------------------------


def test_standing_election_imports_decided(tmp_path: Path) -> None:
    memory, db = tmp_path / "MEMORY.decisions.md", tmp_path / "ledger.db"
    memory.write_text(ELECTIONS)
    _run_import(db, "--apply", "--memory", str(memory))
    with open_ledger(db, create=False) as lg:
        status = {row["item_id"]: row["status"] for row in lg.items()}
        assert status == {"el-synthetic-rule-alpha": "closed",
                          "el-synthetic-rule-beta": "closed"}
        assert lg.ready() == []
        card = project_card(lg, "el-synthetic-rule-alpha")
        assert card.next_step == "None — item is closed."
        assert [event.payload["text"] for event in lg.events(kind="utterance.captured")] == [
            "STANDING ELECTION 2026-01-02: synthetic-rule-alpha",
            "STANDING: synthetic-rule-beta",
        ]
    again = _run_import(db, "--apply", "--memory", str(memory))
    assert again["appended"] == 0 and again["pending_events"] == []


def _old_open_elections(memory: Path, db: Path) -> None:
    """Write the shape earlier imports left: each election an open decision."""
    with open_ledger(db) as lg:
        for item in collect_elections(memory, memory.read_text()):
            created, utterance = item.events
            lg.append(kind=created.kind, payload={**created.payload, "status": "open"},
                      item_id=created.item_id, idempotency_key=created.idempotency_key,
                      harness="pytest", channel="imported", provenance_class="imported")
            _append(lg, utterance)


def test_import_repairs_elections_left_open(tmp_path: Path) -> None:
    memory, db = tmp_path / "MEMORY.decisions.md", tmp_path / "ledger.db"
    memory.write_text(ELECTIONS)
    _old_open_elections(memory, db)
    with open_ledger(db, create=False) as lg:
        assert len(lg.ready()) == 2, "fixture must hold the old open shape"
        before = len(lg.events())
    planned = _run_import(db, "--plan", "--memory", str(memory))
    assert planned["items"] == []
    assert sorted((row["item_id"], row["kind"]) for row in planned["pending_events"]) == [
        ("el-synthetic-rule-alpha", "item.state"), ("el-synthetic-rule-beta", "item.state"),
    ]
    applied = _run_import(db, "--apply", "--memory", str(memory))
    assert applied["appended"] == 2
    with open_ledger(db, create=False) as lg:
        assert lg.ready() == []
        assert {row["status"] for row in lg.items()} == {"closed"}
        assert len(lg.events()) == before + 2
    assert _run_import(db, "--plan", "--memory", str(memory))["pending_events"] == []
    assert _run_import(db, "--apply", "--memory", str(memory))["appended"] == 0


def test_election_repair_does_not_overrule_a_later_reopen(tmp_path: Path) -> None:
    memory, db = tmp_path / "MEMORY.decisions.md", tmp_path / "ledger.db"
    memory.write_text(ELECTIONS)
    _old_open_elections(memory, db)
    _run_import(db, "--apply", "--memory", str(memory))
    _set_state(db, "el-synthetic-rule-alpha", "open")
    assert _run_import(db, "--plan", "--memory", str(memory))["pending_events"] == []


# --- held entries ---------------------------------------------------------


def test_view_withdraws_an_ask_blocked_after_it(tmp_path: Path) -> None:
    with open_ledger(tmp_path / "ledger.db") as lg:
        lg.append(kind="item.created", payload={"type": "decision", "title": "Q"},
                  item_id="dec-1", idempotency_key="c", harness="pytest")
        ask = lg.append(kind="decision.asked",
                        payload={"question": "Q?", "options": [{"label": "A"}]},
                        item_id="dec-1", idempotency_key="a1", harness="pytest")
        assert [row["asked_event_id"] for row in lg.open_decisions()] == [ask.id]
        lg.append(kind="item.state", payload={"status": "blocked", "blocked_by": ["X"]},
                  item_id="dec-1", idempotency_key="s0", harness="pytest")
        assert [row["asked_event_id"] for row in lg.open_decisions()] == [ask.id], (
            "a block a person sets leaves the question open")
        lg.append(kind="item.state", payload={"status": "blocked"}, item_id="dec-1",
                  idempotency_key="needs-you:dec-1:item.state:blocked:after-3",
                  harness="pytest")
        assert lg.open_decisions() == [], "the held mapping's block withdraws it"
        later = lg.append(kind="decision.asked",
                          payload={"question": "Q2?", "options": [{"label": "A"}]},
                          item_id="dec-1", idempotency_key="a2", harness="pytest")
        assert [row["asked_event_id"] for row in lg.open_decisions()] == [later.id], (
            "an ask recorded after the block is a new open question")
        lg.append(kind="item.state", payload={"status": "open"},
                  item_id="dec-1", idempotency_key="s2", harness="pytest")
        assert [row["asked_event_id"] for row in lg.open_decisions()] == [ask.id, later.id]


def test_view_honours_the_latest_held_marker_per_ask(tmp_path: Path) -> None:
    with open_ledger(tmp_path / "ledger.db") as lg:
        lg.append(kind="item.created", payload={"type": "decision", "title": "Q"},
                  item_id="dec-1", idempotency_key="c", harness="pytest")
        first = lg.append(kind="decision.asked",
                          payload={"question": "Q?", "options": [{"label": "A"}]},
                          item_id="dec-1", idempotency_key="a1", harness="pytest")
        second = lg.append(kind="decision.asked",
                           payload={"question": "Q2?", "options": [{"label": "A"}]},
                           item_id="dec-1", idempotency_key="a2", harness="pytest")
        lg.append(kind="decision.held", payload={"asked_event_id": first.id, "status": "held"},
                  item_id="dec-1", idempotency_key="m1", harness="pytest")
        assert [row["asked_event_id"] for row in lg.open_decisions()] == [second.id]
        lg.append(kind="decision.held",
                  payload={"asked_event_id": first.id, "status": "released"},
                  item_id="dec-1", idempotency_key="m2", harness="pytest")
        assert [row["asked_event_id"] for row in lg.open_decisions()] == [first.id, second.id]
        assert [row["status"] for row in lg.items()] == ["open"], "markers change no state"


def _old_sync_held_ask(path: Path, db: Path) -> None:
    """Write what the close sync used to write for a held entry: an open ask."""
    item = next(row for row in collect_asks(path, path.read_text()) if row.item_id == "NY-7")
    created, asked = ask_events(item)
    with open_ledger(db) as lg:
        for event in (created, asked):
            lg.append(kind=event.kind, payload=event.payload, item_id=event.item_id,
                      idempotency_key=event.idempotency_key, harness="session-handoff")


def test_held_entry_imports_blocked_without_ask(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD)
    _run_import(db, "--apply", "--needs-you", str(path))
    with open_ledger(db, create=False) as lg:
        assert [(row["item_id"], row["status"]) for row in lg.items()] == [("NY-7", "blocked")]
        assert lg.events(kind="decision.asked") == []
        assert lg.open_decisions() == []


def test_import_withdraws_an_open_ask_on_a_held_entry(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD)
    _old_sync_held_ask(path, db)
    assert _open_items(db) == ["NY-7"], "fixture must hold the old open-ask shape"
    planned = _run_import(db, "--plan", "--needs-you", str(path))
    assert planned["ambiguous"] == []
    assert [(row["item_id"], row["kind"]) for row in planned["pending_events"]] == [
        ("NY-7", "item.state"),
    ]
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert applied["appended"] == 1
    assert _open_items(db) == []
    with open_ledger(db, create=False) as lg:
        assert len(lg.events(kind="decision.asked")) == 1, "the ask is kept, not rewritten"
    assert _run_import(db, "--plan", "--needs-you", str(path))["pending_events"] == []
    assert _run_import(db, "--apply", "--needs-you", str(path))["appended"] == 0


def test_manual_reopen_of_a_held_item_is_not_reblocked(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD)
    _run_import(db, "--apply", "--needs-you", str(path))
    assert _status(db) == "blocked"
    _set_state(db, "NY-7", "open")
    for _ in range(2):
        planned = _run_import(db, "--apply", "--needs-you", str(path))
        assert planned["pending_events"] == [] and planned["appended"] == 0
    assert _status(db) == "open", "a person's reopen must survive re-import"


def test_manual_reopen_keeps_its_state_and_the_held_ask_stays_withdrawn(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD)
    _old_sync_held_ask(path, db)
    _run_import(db, "--apply", "--needs-you", str(path))
    _set_state(db, "NY-7", "open")
    assert _open_items(db) == ["NY-7"]
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert [row["kind"] for row in applied["pending_events"]] == ["decision.held"]
    assert _status(db) == "open"
    assert _open_items(db) == [], "markdown holds the entry, so the ledger shows no ask"
    assert _run_import(db, "--apply", "--needs-you", str(path))["appended"] == 0
    # Back in Open asks: the marker is released and the person's state kept.
    path.write_text(OPEN)
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert [row["kind"] for row in applied["pending_events"]] == ["decision.held"]
    assert _open_items(db) == ["NY-7"] and _status(db) == "open"


@pytest.mark.parametrize("status", ["claimed", "closed"])
def test_held_ask_on_a_claimed_or_closed_item_is_withdrawn_without_state(
        tmp_path: Path, status: str) -> None:
    # Never held before, so only the closed/claimed rule keeps state unwritten.
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(OPEN)
    _run_import(db, "--apply", "--needs-you", str(path))
    _set_state(db, "NY-7", status)
    assert _open_items(db) == ["NY-7"]
    path.write_text(HELD)
    before = _kinds(db).count("item.state")
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert [row["kind"] for row in applied["pending_events"]] == ["decision.held"]
    assert _kinds(db).count("item.state") == before, "no state is written"
    assert _status(db) == status
    assert _open_items(db) == []
    assert _run_import(db, "--apply", "--needs-you", str(path))["appended"] == 0


def test_held_ask_on_a_loop_managed_item_is_withdrawn_without_state(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(OPEN)
    _run_import(db, "--apply", "--needs-you", str(path))
    with open_ledger(db, create=False) as lg:
        manage_item(lg, "NY-7", idempotency_key="pytest:manage")
    path.write_text(HELD)
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert [row["kind"] for row in applied["pending_events"]] == ["decision.held"]
    assert "item.state" not in _kinds(db), "no state is written onto a loop-managed item"
    assert _status(db) == "open"
    assert _open_items(db) == []


def test_entry_leaving_held_reopens_its_ask(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD)
    _old_sync_held_ask(path, db)
    _run_import(db, "--apply", "--needs-you", str(path))
    assert _open_items(db) == []
    path.write_text(OPEN)
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert applied["appended"] == 1
    assert _open_items(db) == ["NY-7"]
    assert _status(db) == "open"
    assert _run_import(db, "--apply", "--needs-you", str(path))["appended"] == 0


def test_entry_imported_held_then_moved_to_open_is_reopened_and_asked(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD)
    _run_import(db, "--apply", "--needs-you", str(path))
    path.write_text(OPEN)
    planned = _run_import(db, "--plan", "--needs-you", str(path))
    assert [(row["item_id"], row["kind"]) for row in planned["pending_events"]] == [
        ("NY-7", "item.state"), ("NY-7", "decision.asked"),
    ]
    _run_import(db, "--apply", "--needs-you", str(path))
    assert _open_items(db) == ["NY-7"]
    assert _status(db) == "open"


def test_keyless_held_entry_gains_a_key_when_it_moves_to_open(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD.replace("- key: held-rollout\n", ""))
    _run_import(db, "--apply", "--needs-you", str(path))
    assert _kinds(db) == ["item.created"]
    path.write_text(OPEN.replace("- key: held-rollout", "- key: new-key"))
    planned = _run_import(db, "--plan", "--needs-you", str(path))
    assert planned["ambiguous"] == [], "a keyless needs-you item may gain its key"
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert applied["items"] == [], "no duplicate item"
    assert _kinds(db) == ["item.created", "item.state", "decision.asked"]
    assert _asks(db)["NY-7"].payload["question_id"] == "new-key"
    assert _open_items(db) == ["NY-7"]
    assert _run_import(db, "--apply", "--needs-you", str(path))["appended"] == 0


def test_a_block_set_by_a_person_is_not_released(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(OPEN)
    _run_import(db, "--apply", "--needs-you", str(path))
    _set_state(db, "NY-7", "blocked")
    assert _run_import(db, "--plan", "--needs-you", str(path))["pending_events"] == []
    assert _status(db) == "blocked"


# --- ownership: the mapping releases only what it set and never writes a
# --- state over one a person set ------------------------------------------


def _states_after(db: Path, after: int) -> list[str]:
    with open_ledger(db, create=False) as lg:
        return [event.payload["status"] for event in lg.events(item_id="NY-7", kind="item.state")
                if event.id > after]


def _last_id(db: Path) -> int:
    with open_ledger(db, create=False) as lg:
        return lg.events()[-1].id


def test_reopen_after_a_marker_is_not_reblocked(tmp_path: Path) -> None:
    # SO, Pclaimed, SH, Popen, SH
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(OPEN)
    _run_import(db, "--apply", "--needs-you", str(path))
    _set_state(db, "NY-7", "claimed")
    path.write_text(HELD)
    _run_import(db, "--apply", "--needs-you", str(path))
    assert _kinds(db)[-1] == "decision.held"
    _set_state(db, "NY-7", "open")
    reopened = _last_id(db)
    for _ in range(2):
        assert _run_import(db, "--apply", "--needs-you", str(path))["appended"] == 0
    assert _states_after(db, reopened) == []
    assert _status(db) == "open" and _open_items(db) == []


def test_reopen_before_any_hold_is_reblocked_by_design(tmp_path: Path) -> None:
    # SO, Popen, SH: a person's open from before any hold is the mapping's to change.
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(OPEN)
    _run_import(db, "--apply", "--needs-you", str(path))
    _set_state(db, "NY-7", "open")
    path.write_text(HELD)
    _run_import(db, "--apply", "--needs-you", str(path))
    assert _status(db) == "blocked" and _open_items(db) == []


def test_a_person_block_is_never_overwritten_or_released(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(OPEN)
    _run_import(db, "--apply", "--needs-you", str(path))
    _set_state(db, "NY-7", "blocked")
    with open_ledger(db, create=False) as lg:
        later = lg.append(kind="decision.asked",
                          payload={"question": "Follow-up?", "options": [{"label": "A"}]},
                          item_id="NY-7", idempotency_key="pytest:later-ask",
                          harness="pytest").id
    blocked = _last_id(db)
    path.write_text(HELD)
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    # Both asks are marked: the later one is open, and the earlier one, which
    # the person's block hides, is marked so the hold is on record.
    assert [row["kind"] for row in applied["pending_events"]] == ["decision.held"] * 2
    assert _states_after(db, blocked) == [], "no state over a person's block"
    assert _open_items(db) == []
    path.write_text(OPEN)
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert [row["kind"] for row in applied["pending_events"]] == ["decision.held"] * 2
    assert _states_after(db, blocked) == [], "a person's block is never released"
    assert _status(db) == "blocked"
    with open_ledger(db, create=False) as lg:
        # Both markers are released; the person's block keeps its questions open.
        asks = [event.id for event in lg.events(kind="decision.asked")]
        assert [row["asked_event_id"] for row in lg.open_decisions()] == asks
        assert later in asks


def test_a_marker_set_by_someone_else_is_not_released(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(OPEN)
    _run_import(db, "--apply", "--needs-you", str(path))
    with open_ledger(db, create=False) as lg:
        ask = lg.events(kind="decision.asked")[0].id
        lg.append(kind="decision.held", payload={"asked_event_id": ask, "status": "held"},
                  item_id="NY-7", idempotency_key="pytest:someone-else", harness="pytest")
    planned = _run_import(db, "--plan", "--needs-you", str(path))
    assert planned["pending_events"] == []
    assert _open_items(db) == []


def test_held_entry_whose_key_changed_is_refused(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD.replace("held-rollout", "old-key"))
    _run_import(db, "--apply", "--needs-you", str(path))
    before = _kinds(db)
    path.write_text(HELD.replace("held-rollout", "new-key"))
    planned = _run_import(db, "--apply", "--needs-you", str(path))
    assert [row["reason"] for row in planned["ambiguous"]] == [
        "NY-7: existing decision carries key old-key, not new-key"]
    assert planned["skipped_existing"] == [] and planned["appended"] == 0
    assert _kinds(db) == before


def test_reopen_after_a_person_block_and_a_hold_is_never_reblocked(tmp_path: Path) -> None:
    # SO, Pblocked, SH, Popen, SH: the person's open comes after the entry
    # went Held, so it is never overwritten; the ask is hidden by a marker.
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(OPEN)
    _run_import(db, "--apply", "--needs-you", str(path))
    _set_state(db, "NY-7", "blocked")
    path.write_text(HELD)
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert [row["kind"] for row in applied["pending_events"]] == ["decision.held"], (
        "the hold is recorded even though the person's block already hides the ask")
    _set_state(db, "NY-7", "open")
    reopened = _last_id(db)
    for _ in range(2):
        assert _run_import(db, "--apply", "--needs-you", str(path))["appended"] == 0
    assert _states_after(db, reopened) == []
    assert _status(db) == "open", "not hidden by a state"
    assert _open_items(db) == [], "hidden by the marker"


TWO_ENTRIES = """## Open asks
### NY-8 — Approve the window?
- default: Wait
- key: good-window

## Held by Andrew
### NY-7 — Run the rollout script on the Studio (your hands)?
- default: Keep the rollout paused
- key: held-rollout

## Resolved
"""


def test_new_entry_with_a_key_owned_elsewhere_is_refused_whole(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(TWO_ENTRIES)
    with open_ledger(db) as lg:
        lg.append(kind="item.created", payload={"type": "decision", "title": "Other"},
                  item_id="NY-99", idempotency_key="other:created", harness="pytest")
        lg.append(kind="item.note", payload={"text": "unrelated"}, item_id="NY-99",
                  idempotency_key="import:needs-you.md:held-rollout:item.note",
                  harness="pytest")
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert [row["reason"] for row in applied["ambiguous"]] == [
        "NY-7: key import:needs-you.md:held-rollout:item.note already belongs to "
        "item.note on NY-99"]
    assert _kinds(db, "NY-7") == [], "nothing is appended for the refused entry"
    assert _kinds(db, "NY-8") == ["item.created", "item.note", "decision.asked"]


def test_every_ask_a_person_block_hides_is_marked_when_the_entry_goes_held(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(OPEN)
    _run_import(db, "--apply", "--needs-you", str(path))
    with open_ledger(db, create=False) as lg:
        lg.append(kind="decision.asked",
                  payload={"question": "Follow-up?", "options": [{"label": "A"}]},
                  item_id="NY-7", idempotency_key="pytest:second-ask", harness="pytest")
    _set_state(db, "NY-7", "blocked")
    path.write_text(HELD)
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert [row["kind"] for row in applied["pending_events"]] == ["decision.held"] * 2
    _set_state(db, "NY-7", "open")
    assert _open_items(db) == [], "a person's reopen must not show a Held entry's asks"


def _legacy_askless_item(path: Path, db: Path) -> None:
    """An older import's shape: an Open decision with its key note and no ask."""
    path.write_text(OPEN)
    item = next(row for row in collect_asks(path, OPEN) if row.item_id == "NY-7")
    with open_ledger(db) as lg:
        for event in item.events:
            _append(lg, event)
    assert _kinds(db) == ["item.created", "item.note"]


def test_askless_legacy_item_records_its_hold_and_keeps_a_later_reopen(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    _legacy_askless_item(path, db)
    _set_state(db, "NY-7", "claimed")
    path.write_text(HELD)
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert [row["kind"] for row in applied["pending_events"]] == ["decision.held"]
    with open_ledger(db, create=False) as lg:
        mark = lg.events(kind="decision.held")[-1]
    assert "asked_event_id" not in mark.payload, "an item-level marker"
    _set_state(db, "NY-7", "open")
    reopened = _last_id(db)
    for _ in range(2):
        assert _run_import(db, "--apply", "--needs-you", str(path))["appended"] == 0
    assert _states_after(db, reopened) == []
    assert _status(db) == "open"


def test_item_level_marker_hides_no_ask_and_is_released(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    _legacy_askless_item(path, db)
    _set_state(db, "NY-7", "claimed")
    path.write_text(HELD)
    _run_import(db, "--apply", "--needs-you", str(path))
    path.write_text(OPEN)
    applied = _run_import(db, "--apply", "--needs-you", str(path))
    assert [row["kind"] for row in applied["pending_events"]] == [
        "decision.held", "decision.asked"], "release the item marker, seed the ask"
    assert _open_items(db) == ["NY-7"], "the item-level marker hides nothing"
    with open_ledger(db, create=False) as lg:
        marks = [e.payload["status"] for e in lg.events(kind="decision.held")]
    assert marks == ["held", "released"]
    assert _status(db) == "claimed"


def test_view_ignores_an_item_level_marker(tmp_path: Path) -> None:
    with open_ledger(tmp_path / "ledger.db") as lg:
        lg.append(kind="item.created", payload={"type": "decision", "title": "Q"},
                  item_id="dec-1", idempotency_key="c", harness="pytest")
        ask = lg.append(kind="decision.asked",
                        payload={"question": "Q?", "options": [{"label": "A"}]},
                        item_id="dec-1", idempotency_key="a1", harness="pytest")
        lg.append(kind="decision.held", payload={"status": "held"},
                  item_id="dec-1", idempotency_key="m1", harness="pytest")
        assert [row["asked_event_id"] for row in lg.open_decisions()] == [ask.id]


def test_snapshot_open_asks_mirror_the_view(tmp_path: Path) -> None:
    from ledger_import.asks import ledger_snapshots

    with open_ledger(tmp_path / "ledger.db") as lg:
        lg.append(kind="item.created", payload={"type": "decision", "title": "Q"},
                  item_id="dec-1", idempotency_key="c", harness="pytest")
        lg.append(kind="decision.asked", payload={"question": "Q?", "options": [{"label": "A"}]},
                  item_id="dec-1", idempotency_key="a1", harness="pytest")

        def agree() -> list[int]:
            view = [row["asked_event_id"] for row in lg.open_decisions()]
            assert list(ledger_snapshots(lg, ["dec-1"])["dec-1"].open_asks) == view
            return view

        assert len(agree()) == 1
        lg.append(kind="item.state", payload={"status": "blocked"}, item_id="dec-1",
                  idempotency_key="person-block", harness="pytest")
        assert len(agree()) == 1, "a person's block leaves the ask open"
        lg.append(kind="item.state", payload={"status": "blocked"}, item_id="dec-1",
                  idempotency_key="needs-you:dec-1:item.state:blocked:after-3",
                  harness="pytest")
        assert agree() == []


def test_loop_refuses_an_item_under_the_held_mappings_own_block(tmp_path: Path) -> None:
    from ledger.schema import ValidationError

    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(HELD)
    _run_import(db, "--apply", "--needs-you", str(path))  # created blocked
    with open_ledger(db, create=False) as lg:
        with pytest.raises(ValidationError, match="held-needs-you-item:NY-7"):
            manage_item(lg, "NY-7", idempotency_key="pytest:manage-1")
    path.write_text(OPEN)
    _run_import(db, "--apply", "--needs-you", str(path))  # released
    path.write_text(HELD)
    _run_import(db, "--apply", "--needs-you", str(path))  # the mapping's block state
    with open_ledger(db, create=False) as lg:
        with pytest.raises(ValidationError, match="held-needs-you-item:NY-7"):
            manage_item(lg, "NY-7", idempotency_key="pytest:manage-2")
        assert not lg.events(kind="loop.managed")
    _set_state(db, "NY-7", "blocked")  # a person's block is the person's call
    with open_ledger(db, create=False) as lg:
        manage_item(lg, "NY-7", idempotency_key="pytest:manage-3")
        assert len(lg.events(kind="loop.managed")) == 1
