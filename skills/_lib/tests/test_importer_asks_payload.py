"""Needs-you import carries open ask data and shares close-sync identities."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

# The ledger and this import live in skills/_lib, beside these tests.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger_import.asks import map_open_asks
from ledger_import.importer import build_plan, collect_asks
from ledger.store import open_ledger

ROOT = Path(__file__).resolve().parents[3]
SYNC = ROOT / "skills/session-handoff/needs_you_ledger_sync.py"

ASKS = """## Open asks
### NY-1 — Run the release check?
- kind: hands-on
- ask: Run the release check on your machine
- effort to decide: 3 minutes
- unblocks: release
- default (revised): Wait until Monday
- added: 2026-10-10
- key: release-check

### NY-2 — Pick a hosting tier?
- kind: option-pick
- options:
  - A: Small instance
  - B: Large instance
- recommendation: B — room to grow
- default: A — use small if unanswered
- effort: 2 minutes
- added: 2026-10-11
- key: hosting-tier

### NY-3 — Fix the invalid pick?
- kind: option-pick
- options:
  - A: Only choice
- default: A — stay put
- key: broken-pick

### NY-4 — Inline key cannot be mapped?
- default: Wait
- added: 2026-10-12 · key: inline-key

## Held by Andrew
### NY-5 — Hold the rollout?
- default: Keep paused
- key: held-rollout

## Resolved
### NY-6 — Old resolved ask?
- default: Already answered
- key: old-answer
"""


def _run_import(path: Path, db: Path, mode: str) -> dict:
    env = os.environ.copy()
    env["LEDGER_HARNESS"] = "pytest"
    env["PYTHONPATH"] = str(ROOT / "skills/_lib")
    result = subprocess.run(
        [sys.executable, "-m", "ledger_import.import_cli",
         "--json", "--db", str(db), "import", mode, "--needs-you", str(path)],
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)["data"]


def _events(db: Path):
    with open_ledger(db, create=False) as lg:
        return lg.events()


def test_open_asks_payload_and_refusals(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(ASKS)
    plan = build_plan(needs_you=path)
    assert [item.item_id for item in plan.items] == ["NY-1", "NY-2", "NY-5"]
    assert [problem["reason"] for problem in plan.ambiguous] == [
        "NY-3: malformed option pick", "NY-4: missing or invalid key",
    ]
    assert all(problem["source"].startswith("needs-you.md:") for problem in plan.ambiguous)
    applied = _run_import(path, db, "--apply")
    assert applied["appended"] == 8
    asks = {event.item_id: event for event in _events(db) if event.kind == "decision.asked"}
    assert set(asks) == {"NY-1", "NY-2"}
    assert asks["NY-1"].payload == {
        "question": "Run the release check?",
        "options": [{"label": "Wait until Monday"}],
        "default": "Wait until Monday",
        "source": asks["NY-1"].payload["source"],
        "question_id": "release-check",
        "ask": "Run the release check on your machine",
        "effort": "3 minutes",
        "unblocks": "release",
        "added": "2026-10-10",
        "ask_kind": "hands-on",
        "title_raw": "Run the release check?",
        # Byte-exact: every line up to the next heading, blank lines included.
        "body": ASKS.split("### NY-1 — Run the release check?\n")[1].split("### NY-2")[0],
    }
    assert asks["NY-2"].payload["options"] == [
        {"label": "A", "description": "Small instance"},
        {"label": "B", "description": "Large instance"},
    ]
    assert asks["NY-2"].payload["recommendation"] == "B — room to grow"
    assert asks["NY-2"].payload["default"] == "A — use small if unanswered"
    assert asks["NY-2"].payload["ask_kind"] == "option-pick"
    assert asks["NY-2"].idempotency_key == "needs-you:hosting-tier:decision.asked"
    assert "NY-5" not in asks
    assert "NY-6" not in {event.item_id for event in _events(db)}
    before = [event.id for event in _events(db)]
    retry = _run_import(path, db, "--apply")
    assert retry["appended"] == 0
    assert {item["item_id"] for item in retry["skipped_existing"]} == {
        "NY-1", "NY-2", "NY-5",
    }
    assert [event.id for event in _events(db)] == before


def test_plan_writes_nothing_with_absent_and_existing_db(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(ASKS)
    assert _run_import(path, db, "--plan")["wrote"] is False
    assert not db.exists()
    _run_import(path, db, "--apply")
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    path.write_text(ASKS.replace("## Held by Andrew", """### NY-7 — New ask?
- default: Wait for review
- key: new-ask

## Held by Andrew"""))
    assert _run_import(path, db, "--plan")["wrote"] is False
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_key_reused_in_resolved_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "needs-you.md"
    path.write_text(ASKS.replace("- key: old-answer", "- key: release-check"))
    plan = build_plan(needs_you=path)
    assert "NY-1" not in {item.item_id for item in plan.items}
    assert any("key release-check belongs to both NY-1 and NY-6" == problem["reason"]
               for problem in plan.ambiguous)
    assert "NY-2" in {item.item_id for item in plan.items}


def test_two_open_entries_reusing_key_are_both_reported(tmp_path: Path) -> None:
    path = tmp_path / "needs-you.md"
    path.write_text(ASKS.replace("- key: hosting-tier", "- key: release-check"))
    plan = build_plan(needs_you=path)
    assert {item.item_id for item in plan.items} == {"NY-5"}
    reasons = [problem["reason"] for problem in plan.ambiguous]
    assert reasons.count("key release-check belongs to both NY-1 and NY-2") == 2


def test_import_and_close_sync_share_ask_keys_both_orders(tmp_path: Path) -> None:
    path = tmp_path / "needs-you.md"
    path.write_text(ASKS.split("### NY-3")[0] + "## Resolved\n")
    for first in ("import", "sync"):
        db = tmp_path / f"{first}.db"
        if first == "sync":
            with open_ledger(db):
                pass
        def sync() -> None:
            result = subprocess.run(
                [sys.executable, str(SYNC), "--needs-you", str(path), "--db", str(db)],
                capture_output=True, text=True,
            )
            assert result.returncode == 0, result.stderr
        if first == "import":
            _run_import(path, db, "--apply")
        else:
            sync()
        before = [(event.id, event.kind, event.idempotency_key) for event in _events(db)
                  if event.kind in {"item.created", "decision.asked"}]
        if first == "import":
            sync()
        else:
            _run_import(path, db, "--apply")
        after = [(event.id, event.kind, event.idempotency_key) for event in _events(db)
                 if event.kind in {"item.created", "decision.asked"}]
        assert after == before
        assert [kind for _, kind, _ in after].count("decision.asked") == 2
        assert [kind for _, kind, _ in after].count("item.created") == 2


def test_upgrade_seeds_only_missing_asks_on_existing_items(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(ASKS.split("### NY-3")[0] + "## Resolved\n")
    with open_ledger(db) as lg:
        for item in collect_asks(path, path.read_text()):
            for event in item.events:
                lg.append(kind=event.kind, payload=event.payload, item_id=event.item_id,
                          idempotency_key=event.idempotency_key, harness="pytest",
                          channel="imported", provenance_class="imported")
    before = len(_events(db))
    planned = _run_import(path, db, "--plan")
    assert {row["item_id"] for row in planned["skipped_existing"]} == {"NY-1", "NY-2"}
    assert {(row["item_id"], row["kind"]) for row in planned["pending_events"]} == {
        ("NY-1", "decision.asked"), ("NY-2", "decision.asked"),
    }
    assert planned["stale_asks"] == []
    first = _run_import(path, db, "--apply")
    assert first["appended"] == 2, "upgraded items must gain one missing ask each"
    assert len(_events(db)) == before + 2
    assert {event.item_id for event in _events(db) if event.kind == "decision.asked"} == {
        "NY-1", "NY-2",
    }
    assert _run_import(path, db, "--plan")["pending_events"] == []
    assert _run_import(path, db, "--apply")["appended"] == 0


def test_only_ny1_upgrade_writes_events_only_on_ny1(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    from ledger_import.import_cli import main

    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(ASKS.split("### NY-3")[0] + "## Resolved\n")
    with open_ledger(db) as lg:
        for item in collect_asks(path, path.read_text()):
            for event in item.events:
                lg.append(kind=event.kind, payload=event.payload, item_id=event.item_id,
                          idempotency_key=event.idempotency_key, harness="pytest",
                          channel="imported", provenance_class="imported")
    monkeypatch.setenv("LEDGER_HARNESS", "pytest")
    monkeypatch.setenv("LEDGER_AGENT", "tester")
    code = main(
        ["--json", "--db", str(db), "import", "--apply",
         "--needs-you", str(path), "--only", "NY-1"],
    )
    captured = capsys.readouterr()
    assert code == 0, captured.out + captured.err
    payload = json.loads(captured.out)["data"]
    pending_ids = {row["item_id"] for row in payload["pending_events"]}
    assert "NY-2" not in pending_ids, pending_ids
    assert pending_ids == {"NY-1"}
    asked = {event.item_id for event in _events(db) if event.kind == "decision.asked"}
    assert asked == {"NY-1"}


def test_only_ny1_stale_asks_contain_only_ny1(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    from ledger_import.import_cli import main

    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(ASKS.split("### NY-3")[0] + "## Resolved\n")
    _run_import(path, db, "--apply")
    path.write_text(
        path.read_text().replace("3 minutes", "8 minutes").replace("2 minutes", "9 minutes")
    )
    monkeypatch.setenv("LEDGER_HARNESS", "pytest")
    monkeypatch.setenv("LEDGER_AGENT", "tester")
    code = main(
        ["--json", "--db", str(db), "import", "--plan",
         "--needs-you", str(path), "--only", "NY-1"],
    )
    captured = capsys.readouterr()
    assert code == 0, captured.out + captured.err
    payload = json.loads(captured.out)["data"]
    stale_ids = {row["item_id"] for row in payload["stale_asks"]}
    assert stale_ids == {"NY-1"}, payload["stale_asks"]
    assert "NY-2" not in stale_ids


def test_sync_then_import_on_one_db_adds_nothing(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(ASKS.split("### NY-3")[0] + "## Resolved\n")
    with open_ledger(db):
        pass
    result = subprocess.run(
        [sys.executable, str(SYNC), "--needs-you", str(path), "--db", str(db)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    before = [event.id for event in _events(db)]
    assert len(before) == 4, "close sync writes one item and one ask per open entry"
    planned = _run_import(path, db, "--plan")
    assert planned["ambiguous"] == [], "items created by the close sync must be recognized"
    assert planned["pending_events"] == [], "a synced item already carries its key and ask"
    assert {row["item_id"] for row in planned["skipped_existing"]} == {"NY-1", "NY-2"}
    applied = _run_import(path, db, "--apply")
    assert applied["ambiguous"] == []
    assert applied["appended"] == 0
    assert [event.id for event in _events(db)] == before


def test_existing_decision_without_key_is_refused(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(ASKS.split("### NY-2")[0] + "## Resolved\n")
    created = collect_asks(path, path.read_text())[0].events[0]
    with open_ledger(db) as lg:
        lg.append(kind=created.kind, payload=created.payload, item_id=created.item_id,
                  idempotency_key=created.idempotency_key, harness="pytest",
                  channel="imported", provenance_class="imported")
    planned = _run_import(path, db, "--plan")
    assert planned["pending_events"] == [], "a decision without this key must not gain an ask"
    assert [row["reason"] for row in planned["ambiguous"]] == [
        "NY-1: existing decision carries no key, expected release-check",
    ]
    assert _run_import(path, db, "--apply")["appended"] == 0
    assert [event.kind for event in _events(db)] == ["item.created"]


@pytest.mark.parametrize("carrier", ["item.note", "decision.asked"])
def test_existing_decision_with_other_key_is_refused(tmp_path: Path, carrier: str) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(ASKS.split("### NY-2")[0] + "## Resolved\n")
    created = collect_asks(path, path.read_text())[0].events[0]
    payload = ({"text": "key: other-key"} if carrier == "item.note" else {
        "question": "Other question?", "options": [{"label": "Wait"}],
        "default": "Wait", "source": "other.md:1@untracked", "question_id": "other-key",
    })
    with open_ledger(db) as lg:
        lg.append(kind=created.kind, payload=created.payload, item_id="NY-1",
                  idempotency_key="other:created", harness="pytest",
                  channel="imported", provenance_class="imported")
        lg.append(kind=carrier, payload=payload, item_id="NY-1",
                  idempotency_key="other:key", harness="pytest",
                  channel="imported", provenance_class="imported")
    planned = _run_import(path, db, "--plan")
    assert planned["pending_events"] == [], f"{carrier} with another key must not seed an ask"
    assert planned["skipped_existing"] == []
    assert [row["reason"] for row in planned["ambiguous"]] == [
        "NY-1: existing decision carries key other-key, not release-check",
    ]
    assert _run_import(path, db, "--apply")["appended"] == 0
    assert len(_events(db)) == 2


def test_import_plan_reports_changed_existing_ask_payload(tmp_path: Path) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(ASKS.split("### NY-2")[0] + "## Resolved\n")
    _run_import(path, db, "--apply")
    before = [event.id for event in _events(db)]
    path.write_text("Unrelated preface\n" + path.read_text())
    moved = _run_import(path, db, "--plan")
    assert moved["stale_asks"] == [], "a changed locator alone must not make an ask stale"
    path.write_text(path.read_text().replace("3 minutes", "8 minutes"))
    planned = _run_import(path, db, "--plan")
    assert planned["stale_asks"] == [{
        "item_id": "NY-1", "idempotency_key": "needs-you:release-check:decision.asked",
        # The raw body holds the effort line too, so it changes with it.
        "changed_fields": ["body", "effort"],
    }], "existing same-key ask must report changed payload fields"
    applied = _run_import(path, db, "--apply")
    assert applied["appended"] == 0
    assert applied["stale_asks"] == planned["stale_asks"]
    assert [event.id for event in _events(db)] == before


def test_duplicate_open_ny_id_refuses_every_occurrence(tmp_path: Path) -> None:
    path = tmp_path / "needs-you.md"
    path.write_text("""## Open asks
### NY-1 — First ask?
- default: First
- key: first-ask

### NY-1 — Second ask?
- default: Second
- key: second-ask

## Resolved
""")
    plan = build_plan(needs_you=path)
    assert plan.items == [], "duplicate NY ids must not attach an ask to either entry"
    assert [problem["reason"] for problem in plan.ambiguous] == [
        "duplicate needs-you id: NY-1", "duplicate needs-you id: NY-1",
    ]


@pytest.mark.parametrize("with_key_note", [False, True])
def test_upgrade_rejects_foreign_ticket(tmp_path: Path, with_key_note: bool) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(ASKS.split("### NY-2")[0] + "## Resolved\n")
    created = collect_asks(path, path.read_text())[0].events[0]
    payload = dict(created.payload)
    payload["type"] = "ticket"
    with open_ledger(db) as lg:
        lg.append(kind=created.kind, payload=payload, item_id=created.item_id,
                  idempotency_key="other:ticket", harness="pytest",
                  channel="imported", provenance_class="imported")
        if with_key_note:
            lg.append(kind="item.note", payload={"text": "key: release-check"},
                      item_id=created.item_id, idempotency_key="other:note",
                      harness="pytest")
    planned = _run_import(path, db, "--plan")
    assert planned["pending_events"] == [], "a non-decision item must never gain an ask"
    assert planned["skipped_existing"] == []
    assert [row["reason"] for row in planned["ambiguous"]] == [
        "NY-1: existing item has type ticket, not a needs-you decision",
    ]
    assert _run_import(path, db, "--apply")["appended"] == 0
    assert len(_events(db)) == (2 if with_key_note else 1)


@pytest.mark.parametrize("owner_kind, owner_item", [
    ("item.note", "NY-1"),
    ("decision.asked", "NY-9"),
])
def test_import_rejects_ask_key_owned_by_another_event(
    tmp_path: Path, owner_kind: str, owner_item: str,
) -> None:
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text(ASKS.split("### NY-2")[0] + "## Resolved\n")
    key = "needs-you:release-check:decision.asked"
    payload = ({"text": "Other note"} if owner_kind == "item.note" else {
        "question": "Other question?", "options": [{"label": "Wait"}],
        "default": "Wait", "source": "other.md:1@untracked", "question_id": "other",
    })
    with open_ledger(db) as lg:
        lg.append(kind=owner_kind, payload=payload, item_id=owner_item,
                  idempotency_key=key, harness="pytest")
    planned = _run_import(path, db, "--plan")
    assert planned["items"] == [], "an owned ask key must exclude the entire entry"
    assert planned["pending_events"] == []
    assert [row["reason"] for row in planned["ambiguous"]] == [
        f"ask key {key} already belongs to {owner_kind} on {owner_item}",
    ]
    assert _run_import(path, db, "--apply")["appended"] == 0
    assert len(_events(db)) == 1


@pytest.mark.parametrize("other_section", ["Held by Andrew", "Resolved"])
def test_duplicate_ny_id_across_sections_refuses_every_occurrence(
    tmp_path: Path, other_section: str,
) -> None:
    path = tmp_path / "needs-you.md"
    path.write_text(f"""## Open asks
### NY-1 — First ask?
- default: First
- key: first-ask

## Held by Andrew
{'''### NY-1 — Second ask?
- default: Second
- key: second-ask''' if other_section == 'Held by Andrew' else ''}

## Resolved
{'''### NY-1 — Second ask?
- default: Second
- key: second-ask''' if other_section == 'Resolved' else ''}
""")
    plan = build_plan(needs_you=path)
    assert plan.items == [], "duplicate NY ids across sections must import neither copy"
    assert [row["reason"] for row in plan.ambiguous] == [
        "duplicate needs-you id: NY-1", "duplicate needs-you id: NY-1",
    ]


def _pick(declaration: str, default_line: str) -> str:
    return f"""## Open asks
### NY-1 — Pick a size?
- {declaration}
- options:
  - A: Small
  - B: Large
- recommendation: A — Small
- {default_line}
- key: size-pick

## Resolved
"""


def _map(path: Path) -> tuple[list, list[str]]:
    errors: list[str] = []
    mapped = map_open_asks(path, path.read_text(),
                           on_error=lambda item, exc: errors.append(str(exc)))
    return [asked for _, _, asked in mapped], errors


@pytest.mark.parametrize("variant", ["default (revised)", "default if unanswered"])
def test_option_pick_uses_selected_default_variant(tmp_path: Path, variant: str) -> None:
    path = tmp_path / "needs-you.md"
    path.write_text(_pick("kind: option-pick", f"{variant}: B — Large"))
    asks, errors = _map(path)
    assert errors == [], f"a valid {variant} must not refuse the pick"
    assert [ask.payload["default"] for ask in asks] == ["B — Large"]
    assert asks[0].payload["options"] == [
        {"label": "A", "description": "Small"}, {"label": "B", "description": "Large"},
    ]


@pytest.mark.parametrize("declaration", ["kind: option-pick", "type: option-pick"])
@pytest.mark.parametrize("variant", ["default", "default (revised)", "default if unanswered"])
def test_option_pick_default_naming_no_choice_is_refused(
    tmp_path: Path, declaration: str, variant: str,
) -> None:
    path = tmp_path / "needs-you.md"
    path.write_text(_pick(declaration, f"{variant}: C — Medium"))
    asks, errors = _map(path)
    assert asks == [], "a default naming no listed choice must not map"
    assert errors == ["NY-1: invalid default for option pick"]


def test_type_declared_option_pick_carries_lettered_choices(tmp_path: Path) -> None:
    path = tmp_path / "needs-you.md"
    path.write_text(_pick("type: option-pick", "default: B — Large"))
    asks, errors = _map(path)
    assert errors == []
    assert asks[0].payload["ask_kind"] == "option-pick"
    assert asks[0].payload["options"] == [
        {"label": "A", "description": "Small"}, {"label": "B", "description": "Large"},
    ], "a type-declared pick must carry the same lettered choices as a kind-declared one"
