"""A ticket's Depends-on field becomes a ledger ``blocks`` link (SK9).

The gate item carries one ``item.linked`` ``rel: blocks`` event naming the
gated ticket, so ``ledger ready`` hides the ticket until the gate closes.
Gate and gated ids are synthetic (DG1, DT1, ...); every ledger lives in a tmp
dir.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

# The ledger and this import live in skills/_lib, beside these tests.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger.store import open_ledger
from ledger_import.importer import (
    _is_depends_link,
    apply_plan,
    build_plan,
    depends_ids,
    row_created_event,
)
from roadmap_import_helpers import PARSER, _import_main

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = Path(__file__).parent / "fixtures" / "ledger_import" / "depends_roadmaps"
ACTOR = {"actor": "tester", "harness": "pytest", "model": None, "session": None}


def _ledger(db: Path, *args: str, json_mode: bool = True):
    env = os.environ.copy()
    env.update(LEDGER_HARNESS="pytest", LEDGER_AGENT="tester")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/ledger"), "--db", str(db),
         *(["--json"] if json_mode else []), *args],
        cwd=ROOT, env=env, text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)["data"] if json_mode else result.stdout


def _import(db: Path, source: Path, mode: str, *extra: str, json_mode: bool = True):
    return _ledger(db, "import", "--roadmaps", str(source), mode, *extra, json_mode=json_mode)


def _new(db: Path, item_id: str, item_type: str = "ticket") -> None:
    _ledger(db, "new", "--type", item_type, "--id", item_id, "--title", f"Hand-made {item_id}")


def _fixture(tmp_path: Path) -> Path:
    target = tmp_path / "roadmaps"
    shutil.copytree(FIXTURE, target)
    return target


def _ticket(row_id: str, *bullets: str) -> str:
    lines = [f"### Ticket: {row_id} — Fixture ticket {row_id}", "- Target repo: foundry",
             "- AI-able: yes", *(f"- {bullet}" for bullet in bullets),
             f"- Prompt: Fixture work for {row_id}.", "", ""]
    return "\n".join(lines)


def _file(tmp_path: Path, *tickets: str, name: str = "f.md") -> Path:
    target = tmp_path / "roadmaps"
    target.mkdir(exist_ok=True)
    (target / name).write_text("# Synthetic roadmap\n\n" + "".join(tickets), encoding="utf-8")
    return target


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    path.write_text(text.replace(old, new), encoding="utf-8")


def _events(db: Path, item_id: str | None = None, kind: str | None = None):
    lg = open_ledger(db, create=False)
    try:
        return lg.events(item_id=item_id, kind=kind)
    finally:
        lg.close()


def _links(db: Path, gate: str | None = None):
    return [e for e in _events(db, gate, "item.linked") if e.payload.get("rel") == "blocks"]


def _notes(db: Path, item_id: str):
    return [e for e in _events(db, item_id, "item.note") if "Depends-on" in e.payload["text"]]


def _ready(db: Path) -> set[str]:
    return {row["item_id"] for row in _ledger(db, "ready")["items"]}


def _close(db: Path, item_id: str) -> None:
    lg = open_ledger(db, create=False)
    try:
        lg.append(kind="item.state", payload={"status": "closed"}, item_id=item_id,
                  idempotency_key=f"test:close:{item_id}", actor="tester", harness="pytest")
    finally:
        lg.close()


def _rows(plan: dict, gated: str) -> list[tuple[str, str]]:
    return [(row["action"], row["gate"]) for row in plan["depends"] if row["item_id"] == gated]


def _key(gate: str, gated: str) -> str:
    return f"import:depends:{gate}:blocks:{gated}"


def _depends_section(text: str) -> list[str]:
    return text.split("# depends\n", 1)[1].splitlines()


# --- 1-2: the ticket's own test, and the link's direction --------------------

def test_gated_row_is_absent_from_ready_until_its_gate_closes(tmp_path):
    source = _fixture(tmp_path)
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    assert _ready(db) == {"DG1"}, "the gated row was ready while its gate was open"
    _close(db, "DG1")
    assert _ready(db) == {"DT1"}, "the gated row stayed hidden after its gate closed"


def test_the_link_lives_on_the_gate_and_names_the_gated_row(tmp_path):
    source = _fixture(tmp_path)
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    [link] = _links(db)
    assert link.item_id == "DG1"
    assert link.payload == {"rel": "blocks", "target": "DT1", "source": "deps.md#DT1"}
    assert link.idempotency_key == _key("DG1", "DT1")
    assert _links(db, "DT1") == [], "the gated row was written as a gate"


# --- 3-6: resolution -----------------------------------------------------------

def test_gate_already_in_the_ledger_resolves(tmp_path):
    source = _file(tmp_path, _ticket("DT2", "Depends on: DG2"))
    db = tmp_path / "ledger.db"
    _new(db, "DG2")
    plan = _import(db, source, "--plan")
    assert plan["depends"] == [
        {"item_id": "DT2", "action": "link", "gate": "DG2", "key": _key("DG2", "DT2")}]
    _import(db, source, "--apply")
    [link] = _links(db, "DG2")
    assert link.payload["target"] == "DT2"
    assert "DT2" not in _ready(db)


def test_rm_gate_wins_over_the_bare_item(tmp_path):
    source = _file(tmp_path, _ticket("DT3", "Depends on: DG3"))
    db = tmp_path / "ledger.db"
    _new(db, "rm-DG3")
    _new(db, "DG3")
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT3") == [("link", "rm-DG3")], "the plan tried the bare id first"
    _import(db, source, "--apply")
    assert [e.payload["target"] for e in _links(db, "rm-DG3")] == ["DT3"], (
        "apply tried the bare id first")
    assert _links(db, "DG3") == []


def test_literal_rm_prefix_is_the_same_token(tmp_path):
    source = _file(tmp_path, _ticket("DT4", "Depends on: rm-DG3"))
    db = tmp_path / "ledger.db"
    _new(db, "rm-DG3")
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT4") == [("link", "rm-DG3")], plan["depends"]


def test_bare_gate_without_an_rm_item_resolves(tmp_path):
    source = _file(tmp_path, _ticket("DT5", "Depends on: DG5"))
    db = tmp_path / "ledger.db"
    _new(db, "DG5")
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT5") == [("link", "DG5")], plan["depends"]
    _import(db, source, "--apply")
    assert [e.payload["target"] for e in _links(db, "DG5")] == ["DT5"]


# --- 7-12, 30, 34: the token grammar -------------------------------------------

def test_prose_yields_no_row_and_no_note(tmp_path):
    source = _file(
        tmp_path,
        _ticket("DT6", "Depends on: nothing"),
        _ticket("DT6b", "Depends on: none yet; the CI fix first"),
    )
    db = tmp_path / "ledger.db"
    plan = _import(db, source, "--plan")
    assert plan["depends"] == [], plan["depends"]
    _import(db, source, "--apply")
    assert _notes(db, "DT6") == [] and _notes(db, "DT6b") == []
    assert _links(db) == []


def test_mixed_prose_path_pr_number_and_classes_name_only_the_id(tmp_path):
    source = _file(
        tmp_path,
        _ticket("DG1"),
        _ticket("DT7", "Depends on: DG1 (roadmaps/x-2026.md, in review as claude-toolkit "
                "#1336); MC-2; RM-9"),
    )
    plan = _import(tmp_path / "ledger.db", source, "--plan")
    assert _rows(plan, "DT7") == [("link", "DG1")], plan["depends"]


def test_path_fragment_is_not_a_token(tmp_path):
    source = _file(tmp_path, _ticket("DG1"),
                   _ticket("DT8", "Depends on: skills/_lib/X1 and tests/X2.py land"))
    plan = _import(tmp_path / "ledger.db", source, "--plan")
    assert _rows(plan, "DT8") == [], plan["depends"]


def test_anchor_form_names_the_id(tmp_path):
    source = _file(tmp_path, _ticket("DG1"), _ticket("DT9", "Depends on: roadmaps/a.md#DG1"))
    plan = _import(tmp_path / "ledger.db", source, "--plan")
    assert _rows(plan, "DT9") == [("link", "DG1")], plan["depends"]


def test_field_name_variants_are_read(tmp_path):
    source = _file(
        tmp_path,
        _ticket("DG1"),
        "### Ticket: DT10 — Bold hyphenated name\n- Target repo: foundry\n- AI-able: yes\n"
        "- **Depends-on:** DG1\n- Prompt: p10\n\n",
        _ticket("DT11", "Depends on: DG1"),
    )
    plan = _import(tmp_path / "ledger.db", source, "--plan")
    assert _rows(plan, "DT10") == [("link", "DG1")], plan["depends"]
    assert _rows(plan, "DT11") == [("link", "DG1")], plan["depends"]


def test_two_depends_bullets_are_a_union(tmp_path):
    source = _file(tmp_path, _ticket("DG1"), _ticket("DG2"),
                   _ticket("DT12", "Depends on: DG1", "Depends on: DG2"))
    plan = _import(tmp_path / "ledger.db", source, "--plan")
    assert _rows(plan, "DT12") == [("link", "DG1"), ("link", "DG2")], plan["depends"]


def test_path_component_is_not_a_token(tmp_path):
    source = _file(
        tmp_path, _ticket("DG1"),
        _ticket("DT19", "Depends on: DG1/spec.md lands"),
        _ticket("DT20", "Depends on: docs/DG1/x.md"),
    )
    db = tmp_path / "ledger.db"
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT19") == [] and _rows(plan, "DT20") == [], plan["depends"]
    _import(db, source, "--apply")
    assert _links(db, "DG1") == []


def test_backslash_path_is_not_a_token(tmp_path):
    source = _file(tmp_path, _ticket("DG1"),
                   _ticket("DT23", "Depends on: docs\\DG1 and C:\\road\\DG1"))
    plan = _import(tmp_path / "ledger.db", source, "--plan")
    assert _rows(plan, "DT23") == [], plan["depends"]


@pytest.mark.parametrize(
    ("text", "ids"),
    [
        ("DG1", ("DG1",)),
        # A hyphen joining letter runs (IMP-C) is an id; a bare word (LS) is prose.
        ("`DG1`, then (LS7a) and IMP-C.", ("DG1", "LS7a", "IMP-C")),
        ("IMP-A, TRAIN-F and LS", ("IMP-A", "TRAIN-F")),
        ("none yet; the CI fix first", ()),
        ("CI", ()),
        ("CI14a", ("CI14a",)),
        ("IMP-B-N5 and IMP-C", ("IMP-B-N5", "IMP-C")),
        ("rm-LS7a and LS7a", ("LS7a",)),
        ("NY-266", ("NY-266",)),
        ("see roadmaps/x.md#SK9", ("SK9",)),
        ("dg1", ()),
        ("Dg1", ()),
        ("MC-2 and MC-2.5", ()),
        ("RM-9 and RM-LS7a", ()),
        ("AI-able: yes", ()),
        ("a/DG1 b\\DG1 DG1/x DG1.md DG1-x", ()),
        ("DG1xy", ()),
    ],
)
def test_token_grammar_accepts_ids_and_refuses_near_misses(text, ids):
    assert depends_ids(text) == ids


@pytest.mark.parametrize(
    ("text", "ids"),
    [
        ("caf\u00e9DG1", ()),  # a non-ASCII letter before the id
        ("DG1\u00e9", ()),  # a non-ASCII letter after the id
        ("DG1-\u00e91", ()),  # a hyphen, then a non-ASCII letter
        ("DG1.\u00e91", ()),  # a dot, then a non-ASCII letter
        ("\u0661DG1", ()),  # an Arabic-Indic digit before the id
        ("DG1\u0661", ()),  # an Arabic-Indic digit after the id
        ("DG1-\u0661", ()),  # a hyphen, then a non-ASCII digit
        ("DG1.\u0661", ()),  # a dot, then a non-ASCII digit
        ("cafe\u0301DG1", ()),  # a decomposed word (e plus a combining mark) before the id
        ("DG1\u0301", ()),  # a combining mark right after the id
        ("DG1-\u0301", ()),  # a hyphen, then a combining mark
        ("DG1.\u0301", ()),  # a dot, then a combining mark
        ("rm-\u0301DG1", ()),  # a combining mark between rm- and the id
        ("cafe\u0301DG1 DG2", ("DG2",)),  # the scan goes on past a refused token
        ("DG1\u0301 DG2", ("DG2",)),
        ("DG1-\u0301 and (DG2)", ("DG2",)),
        ("x DG1", ("DG1",)),
        ("DG1", ("DG1",)),
        ("DG1, DG2", ("DG1", "DG2")),
        ("(DG1)", ("DG1",)),
        ("DG1 \u2014 caf\u00e9", ("DG1",)),
        ("caf\u00e9 DG1", ("DG1",)),  # a space still separates a word from an id
        # An id at index 0 of a value that ends in a combining mark: the mark
        # check before the id must not wrap round to the value's last character.
        ("DG1 cafe\u0301", ("DG1",)),
    ],
)
def test_token_grammar_is_unicode_aware(text, ids):
    assert depends_ids(text) == ids


def test_non_ascii_letter_next_to_a_gate_id_writes_no_link(tmp_path):
    source = _file(
        tmp_path, _ticket("DG1"),
        _ticket("DT40", "Depends on: caf\u00e9DG1"),
        _ticket("DT41", "Depends on: DG1"),
        _ticket("DT42", "Depends on: cafe\u0301DG1"),
    )
    db = tmp_path / "ledger.db"
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT40") == [] and _rows(plan, "DT42") == [], plan["depends"]
    assert _rows(plan, "DT41") == [("link", "DG1")], plan["depends"]
    _import(db, source, "--apply")
    assert [e.idempotency_key for e in _links(db, "DG1")] == [_key("DG1", "DT41")]
    assert "DT41" not in _ready(db), "the real gate did not hide its gated row"
    assert {"DT40", "DT42"} <= _ready(db), "a non-token hid a ticket"


# --- 13-15: unresolved ids ---------------------------------------------------

def test_unresolved_id_is_listed_in_the_plan_and_one_note(tmp_path):
    source = _file(tmp_path, _ticket("DG1"), _ticket("DT13", "Depends on: ZZ9 and DG1"))
    db = tmp_path / "ledger.db"
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT13") == [("unresolved", "ZZ9"), ("link", "DG1")], plan["depends"]
    text = _import(db, source, "--plan", json_mode=False)
    assert "DT13\tunresolved\tZZ9" in _depends_section(text)
    _import(db, source, "--apply")
    [note] = _notes(db, "DT13")
    assert note.payload["text"] == "Depends-on ids not in the ledger: ZZ9 (from f.md#DT13)"
    # One note per distinct unresolved set, whatever the file or line.
    assert note.idempotency_key == (
        f"import:depends-unresolved:DT13:{hashlib.sha256(b'ZZ9').hexdigest()[:12]}")
    assert [e.payload["target"] for e in _links(db, "DG1")] == ["DT13"]
    assert "DT13" not in _ready(db)


def test_unresolved_reimport_after_the_ticket_moved_writes_nothing(tmp_path):
    source = _file(tmp_path, _ticket("DG1"), _ticket("DT13", "Depends on: ZZ9 and DG1"))
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    count = len(_events(db))
    _edit(source / "f.md", "### Ticket: DT13", "A note above.\n\nAnother line.\n\n### Ticket: DT13")
    again = _import(db, source, "--apply")
    assert again["wrote"] is False and again["depends_written"] == 0, again
    assert len(_events(db)) == count, "a moved ticket wrote a second link or note"
    assert len(_notes(db, "DT13")) == 1


def test_unresolved_id_that_later_resolves_links_on_the_next_import(tmp_path):
    source = _file(tmp_path, _ticket("DG1"), _ticket("DT13", "Depends on: ZZ9 and DG1"))
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    _new(db, "ZZ9")
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT13") == [("link", "ZZ9"), ("exists", "DG1")], plan["depends"]
    applied = _import(db, source, "--apply")
    assert applied["depends_written"] == 1, applied
    assert len(_notes(db, "DT13")) == 1, "the resolved set wrote a second note"
    _close(db, "DG1")
    assert "DT13" not in _ready(db), "ZZ9 is still open"
    _close(db, "ZZ9")
    assert "DT13" in _ready(db)


# --- 16-20: same-plan gates, idempotency, self, stale ------------------------------

def test_gate_minted_by_the_same_plan_links_in_one_import(tmp_path):
    source = _fixture(tmp_path)
    db = tmp_path / "ledger.db"
    applied = _import(db, source, "--apply")
    assert applied["depends_written"] == 1 and applied["depends_skipped"] == [], applied
    assert [e.payload["target"] for e in _links(db, "DG1")] == ["DT1"]


def test_link_is_idempotent_across_reimports_and_stale_plans(tmp_path):
    source = _fixture(tmp_path)
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    _import(db, source, "--apply")
    _import(db, source, "--apply")
    assert len(_links(db)) == 1
    # Two plans from the same state, applied one after the other (a second writer).
    other = tmp_path / "other.db"
    plans = [build_plan(roadmaps=source, roadmap_parser_path=PARSER) for _ in range(2)]
    lg = open_ledger(other)
    try:
        for plan in plans:
            apply_plan(lg, plan, ACTOR)
    finally:
        lg.close()
    assert len(_links(other)) == 1


def test_moved_ticket_keeps_one_link_and_the_plan_says_exists(tmp_path):
    source = _fixture(tmp_path)
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    _edit(source / "deps.md", "### Ticket: DT1", "\n" * 20 + "### Ticket: DT1")
    plan = _import(db, source, "--plan")
    assert plan["depends"] == [
        {"item_id": "DT1", "action": "exists", "gate": "DG1", "key": _key("DG1", "DT1")}]
    _import(db, source, "--apply")
    assert len(_links(db)) == 1


def test_self_reference_writes_no_link(tmp_path):
    source = _file(tmp_path, _ticket("DG1"), _ticket("DT14", "Depends on: DT14, DG1"))
    db = tmp_path / "ledger.db"
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT14") == [("self", "DT14"), ("link", "DG1")], plan["depends"]
    _import(db, source, "--apply")
    assert _links(db, "DT14") == []
    _close(db, "DG1")
    assert "DT14" in _ready(db), "a self-link hid the ticket for good"


def test_dropped_id_leaves_its_link_and_the_plan_says_stale(tmp_path):
    source = _fixture(tmp_path)
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    _edit(source / "deps.md", "- Depends on: DG1", "- Depends on: nothing")
    plan = _import(db, source, "--plan")
    assert plan["depends"] == [
        {"item_id": "DT1", "action": "stale", "gate": "DG1", "key": _key("DG1", "DT1")}]
    text = _import(db, source, "--plan", json_mode=False)
    assert f"DT1\tstale\tDG1\t{_key('DG1', 'DT1')}" in _depends_section(text)
    count = len(_events(db))
    applied = _import(db, source, "--apply")
    assert applied["wrote"] is False and len(_events(db)) == count
    assert "DT1" not in _ready(db), "the link was retracted"


# --- 21-24: who is gated, and what a changed ledger does ----------------------------

def test_item_that_is_not_this_ticket_is_never_gated(tmp_path):
    source = _file(tmp_path, _ticket("DG1"), _ticket("DT15", "Depends on: DG1"))
    db = tmp_path / "ledger.db"
    _new(db, "DT15", item_type="topic")
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT15") == [], plan["depends"]
    assert any("existing item is not this ticket" in row["reason"] for row in plan["ambiguous"])
    _import(db, source, "--apply")
    assert [e for e in _links(db) if e.payload["target"] == "DT15"] == [], (
        "a link gated an item that is not the ticket")
    assert "DT15" in _ready(db)


def test_only_that_drops_the_gate_reports_it_unresolved(tmp_path):
    source = _fixture(tmp_path)
    db = tmp_path / "ledger.db"
    plan = _import(db, source, "--plan", "--only", "DT1")
    assert plan["depends"] == [
        {"item_id": "DT1", "action": "unresolved", "gate": "DG1", "key": None}]
    applied = _import(db, source, "--apply", "--only", "DT1")
    assert _links(db) == [] and applied["depends_skipped"] == []
    assert _events(db, "DG1") == []
    assert "DT1" in _ready(db)


def test_gate_gone_between_plan_and_apply_links_nothing(tmp_path):
    source = _fixture(tmp_path)
    db = tmp_path / "ledger.db"
    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER)
    lg = open_ledger(db)
    try:
        # Another writer holds DG1's mint key under another id: DG1's create is
        # refused and no DG1 or rm-DG1 item exists.
        mint = row_created_event(row_id="DG1", title="Elsewhere")
        lg.append(kind=mint.kind, payload=mint.payload, item_id="OTHER",
                  idempotency_key=mint.idempotency_key, actor="tester", harness="pytest")
        result = apply_plan(lg, plan, ACTOR)
        ready = {row["item_id"] for row in lg.ready()}
    finally:
        lg.close()
    assert result.depends_skipped == [
        {"item_id": "DT1", "gate": "DG1", "reason": "gate not in the ledger at apply"}]
    assert _links(db) == [], "a link was written onto a missing gate"
    assert "DT1" in ready
    assert any("DG1" in row["reason"] for row in plan.ambiguous)


def _preload(db: Path, key: str, kind: str, payload: dict, item_id: str | None,
             actor: str = "other") -> None:
    lg = open_ledger(db)
    try:
        lg.append(kind=kind, payload=payload, item_id=item_id, idempotency_key=key,
                  actor=actor, harness="elsewhere")
    finally:
        lg.close()


def _refused_import(db: Path, source: Path):
    env = os.environ.copy()
    env.update(LEDGER_HARNESS="pytest", LEDGER_AGENT="tester")
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/ledger"), "--db", str(db),
         "import", "--roadmaps", str(source), "--apply"],
        cwd=ROOT, env=env, text=True, capture_output=True,
    )


# Each foreign event holds DT2's link key but is not the gate's blocks link.
_FOREIGN_UNDER_LINK_KEY = [
    pytest.param("session.opened", {"purpose": "squat"}, None, id="other-kind-no-item"),
    pytest.param("item.note", {"text": "squat"}, "DG2", id="other-kind-on-the-gate"),
    pytest.param("item.linked", {"rel": "item", "target": "DT2"}, "DG2", id="wrong-rel"),
    pytest.param("item.linked", {"rel": "blocks", "target": "OTHER"}, "DG2", id="wrong-target"),
    pytest.param("item.linked", {"rel": "blocks", "target": "DT2"}, "OTHER", id="wrong-gate-item"),
]


@pytest.mark.parametrize(("kind", "payload", "item_id"), _FOREIGN_UNDER_LINK_KEY)
def test_foreign_event_under_the_link_key_refuses_and_rolls_back(tmp_path, kind, payload, item_id):
    source = _file(tmp_path, _ticket("DT2", "Depends on: DG2"))
    db = tmp_path / "ledger.db"
    _new(db, "DG2")
    _new(db, "OTHER")
    _preload(db, _key("DG2", "DT2"), kind, payload, item_id)
    stored = len(_events(db))
    result = _refused_import(db, source)
    assert result.returncode != 0, "a foreign event under the link key was counted as the link"
    assert "different event" in result.stderr + result.stdout, result.stderr + result.stdout
    lg = open_ledger(db, create=False)
    try:
        assert lg.item("DT2") is None, "the gated ticket was minted without its link"
        assert len(lg.events()) == stored, "the refused apply left events behind"
    finally:
        lg.close()
    assert "DT2" not in _ready(db)


def test_foreign_event_under_the_link_key_refuses_for_an_already_minted_ticket(tmp_path):
    db = tmp_path / "ledger.db"
    source = _file(tmp_path, _ticket("DT2"))
    _new(db, "DG2")
    _import(db, source, "--apply")
    # The ticket gains its Depends-on line after it was minted.
    _file(tmp_path, _ticket("DT2", "Depends on: DG2"))
    _preload(db, _key("DG2", "DT2"), "item.note", {"text": "squat"}, "DG2")
    stored = len(_events(db))
    result = _refused_import(db, source)
    assert result.returncode != 0, "a foreign event under the link key was counted as the link"
    assert "different event" in result.stderr + result.stdout, result.stderr + result.stdout
    assert len(_events(db)) == stored, "the refused apply left events behind"
    assert _links(db, "DG2") == []


def test_link_check_names_kind_gate_rel_and_target(tmp_path):
    source = _file(tmp_path, _ticket("DT2", "Depends on: DG2"))
    db = tmp_path / "ledger.db"
    _new(db, "DG2")
    _import(db, source, "--apply")
    [link] = _links(db, "DG2")
    assert _is_depends_link(link, "DG2", "DT2")
    # No other event kind carries a rel and a target today; the check must
    # still refuse one that did.
    assert not _is_depends_link(dataclasses.replace(link, kind="item.note"), "DG2", "DT2")


def test_expected_link_held_by_another_actor_is_not_a_conflict(tmp_path):
    source = _file(tmp_path, _ticket("DT2", "Depends on: DG2"))
    db = tmp_path / "ledger.db"
    _new(db, "DG2")
    # The exact blocks link, written by another actor from another locator.
    _preload(db, _key("DG2", "DT2"), "item.linked",
             {"rel": "blocks", "target": "DT2", "source": "elsewhere.md#DT2"}, "DG2")
    result = _import(db, source, "--apply")
    assert result["depends_written"] == 0
    assert [e.idempotency_key for e in _links(db, "DG2")] == [_key("DG2", "DT2")]


def test_table_row_names_no_gate(tmp_path):
    source = _file(
        tmp_path, _ticket("DG1"),
        "## Table tickets\n\n| ID | Item | Target repo | Size | AI-able |\n| --- | --- | --- | --- | --- |\n"
        "| DT16 | Table ticket, Depends on DG1 | foundry | S | yes |\n",
    )
    plan = _import(tmp_path / "ledger.db", source, "--plan")
    assert any(item["item_id"] == "DT16" for item in plan["items"])
    assert _rows(plan, "DT16") == [], plan["depends"]


# --- 25-26: the plan print ---------------------------------------------------------

def test_plan_text_and_json_hold_the_same_rows(tmp_path):
    source = _file(
        tmp_path, _ticket("DG1"), _ticket("DG2"),
        _ticket("DT1", "Depends on: DG1"),
        _ticket("DT2", "Depends on: DT2, DG2, ZZ9"),
    )
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    _edit(source / "f.md", "- Depends on: DG1", "- Depends on: nothing")
    plan = _import(db, source, "--plan")
    text = _import(db, source, "--plan", json_mode=False)
    from_json = {
        tuple([row["item_id"], row["action"], row["gate"]]
              + ([row["key"]] if row["key"] else []))
        for row in plan["depends"]
    }
    from_text = {tuple(line.split("\t")) for line in _depends_section(text)}
    assert from_text == from_json
    assert {row[1] for row in from_text} == {"stale", "self", "exists", "unresolved"}


def test_plan_writes_nothing(tmp_path):
    source = _fixture(tmp_path)
    db = tmp_path / "ledger.db"
    _import(db, source, "--plan")
    assert not db.exists(), "--plan created a ledger DB"
    _import(db, source, "--apply")
    count = len(_events(db))
    plan = _import(db, source, "--plan")
    assert plan["wrote"] is False and len(_events(db)) == count
    _edit(source / "deps.md", "- Depends on: DG1", "- Depends on: DG1, ZZ9")
    _import(db, source, "--plan")
    assert len(_events(db)) == count


# --- other gate types and mid-bullet text -------------------------------------------

def test_ask_gate_hides_the_ticket_until_the_ask_closes(tmp_path):
    source = _file(tmp_path, _ticket("DT17", "Depends on: NY-900"))
    db = tmp_path / "ledger.db"
    _new(db, "NY-900", item_type="decision")
    _import(db, source, "--apply")
    assert "DT17" not in _ready(db)
    _close(db, "NY-900")
    assert "DT17" in _ready(db)


def test_mid_bullet_depends_part_is_not_a_field(tmp_path):
    source = _file(
        tmp_path, _ticket("DG1"),
        "### Ticket: DT18 — Joined bullet\n- Target repo: foundry\n"
        "- Size: S · Depends on: DG1 · AI-able: yes\n- Prompt: p18\n\n",
    )
    db = tmp_path / "ledger.db"
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT18") == [], plan["depends"]
    _import(db, source, "--apply")
    [spec] = _events(db, "DT18", "item.spec")
    assert "size" not in spec.payload, "the joined part changed the spec's size reading"


# --- 31-35: a gated ticket is never ready in between ---------------------------------

class _Watched:
    """A ledger handle that, after each transaction commits, records what a
    second connection sees in ``ready`` and the newest event id."""

    def __init__(self, lg, db: Path) -> None:
        self._lg = lg
        self._db = db
        self.ready_seen: list[set[str]] = []
        self.commits: list[int] = []

    @contextmanager
    def transaction(self):
        with self._lg.transaction():
            yield
        reader = open_ledger(self._db, create=False)
        try:
            self.ready_seen.append({row["item_id"] for row in reader.ready()})
            self.commits.append(max(event.id for event in reader.events()))
        finally:
            reader.close()

    def __getattr__(self, name):
        return getattr(self._lg, name)


def _watched_apply(db: Path, source: Path):
    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER)
    lg = open_ledger(db)
    try:
        watched = _Watched(lg, db)
        result = apply_plan(watched, plan, ACTOR)
    finally:
        lg.close()
    return plan, result, watched


def _commit_of(watched: _Watched, event_id: int) -> int:
    return next(index for index, last in enumerate(watched.commits) if last >= event_id)


def test_gated_ticket_is_never_ready_between_mint_and_link(tmp_path):
    # The gated ticket comes first in the file; its gate second.
    source = _file(tmp_path, _ticket("DT1", "Depends on: DG1"), _ticket("DG1"))
    db = tmp_path / "ledger.db"
    _plan, _result, watched = _watched_apply(db, source)
    assert watched.ready_seen, "no transaction was observed"
    assert all("DT1" not in seen for seen in watched.ready_seen), watched.ready_seen
    assert any("DG1" in seen for seen in watched.ready_seen)


def test_gate_is_minted_before_the_ticket_it_gates_in_one_commit(tmp_path):
    source = _file(tmp_path, _ticket("DT1", "Depends on: DG1"), _ticket("DG1"))
    db = tmp_path / "ledger.db"
    _plan, _result, watched = _watched_apply(db, source)
    [gate_created] = _events(db, "DG1", "item.created")
    [gated_created] = _events(db, "DT1", "item.created")
    [link] = _links(db, "DG1")
    assert gate_created.id < gated_created.id, "the ticket was minted before its gate"
    assert _commit_of(watched, link.id) == _commit_of(watched, gated_created.id), (
        "the link did not commit with the ticket's mint")


def test_cycle_members_are_minted_and_linked_together(tmp_path):
    source = _file(tmp_path, _ticket("DT21", "Depends on: DT22"),
                   _ticket("DT22", "Depends on: DT21"))
    db = tmp_path / "ledger.db"
    plan, _result, watched = _watched_apply(db, source)
    assert all(not seen & {"DT21", "DT22"} for seen in watched.ready_seen), watched.ready_seen
    ids = [e.id for item in ("DT21", "DT22") for e in _events(db, item, "item.created")]
    links = _links(db)
    assert len(ids) == 2 and len(links) == 2
    assert len({_commit_of(watched, event_id) for event_id in ids + [l.id for l in links]}) == 1, (
        "a cycle's members were not minted in one transaction")
    assert [item.item_id for item in plan.items] == ["DT21", "DT22"]
    assert plan.ambiguous == []


def test_cycle_rolls_back_whole_when_a_late_member_is_refused(tmp_path):
    source = _file(tmp_path, _ticket("DT21", "Depends on: DT22"),
                   _ticket("DT22", "Depends on: DT21"))
    db = tmp_path / "ledger.db"
    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER)
    lg = open_ledger(db)
    try:
        # Another writer minted DT22 with a different payload after the plan.
        other = row_created_event(row_id="DT22", title="Another writer's DT22")
        lg.append(kind=other.kind, payload=other.payload, item_id="DT22",
                  idempotency_key=other.idempotency_key, actor="other", harness="elsewhere")
        stored = len(lg.events())
        result = apply_plan(lg, plan, ACTOR)
        assert lg.item("DT21") is None, "a rolled-back member was left in the ledger"
        grown = len(lg.events()) - stored
    finally:
        lg.close()
    assert [e for e in _events(db) if e.item_id == "DT21"] == []
    # Every counted event is in the ledger (a spec version is the one uncounted writer).
    assert result.appended == grown - sum(1 for row in result.specs if row["written"]), (
        result.appended, grown)
    assert all(event.item_id != "DT21" for event in result.events), (
        "the result names an event that is not in the ledger")
    assert [item.item_id for item in plan.skipped_existing] == ["DT22"], "DT22 did not converge"
    assert any("DT21" in row["reason"] and "rolled back" in row["reason"]
               for row in plan.ambiguous), plan.ambiguous
    assert plan.items == []


def _race_preflight(monkeypatch, key: str, item_id: str) -> None:
    """Another writer plants other text under ``key`` (on ``item_id``) just
    after apply's also-at preflight read the ledger: the window the preflight
    cannot see, since apply spans several transactions. The per-item rollback
    and the withheld map are the backstop there."""
    from ledger_import import importer

    preflight = importer._also_at_conflicts

    def preflight_then_plant(lg, plan):
        found = preflight(lg, plan)
        lg.append(kind="item.note", payload={"text": "something else"}, item_id=item_id,
                  idempotency_key=key, actor="other", harness="elsewhere")
        return found

    monkeypatch.setattr(importer, "_also_at_conflicts", preflight_then_plant)


def test_cycle_rolls_back_whole_when_a_members_also_at_key_conflicts(tmp_path, monkeypatch):
    from ledger_import.importer import also_at_key

    source = _file(tmp_path, _ticket("DT21", "Depends on: DT22"),
                   _ticket("DT22", "Depends on: DT21"))
    db = tmp_path / "ledger.db"
    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER)
    key = also_at_key("DT22", "f.md#DT22")
    _new(db, "OTHER")
    # DT22's locator-note key gets other text just after the preflight: DT22
    # is minted with DT21 in one transaction, so neither lands.
    _race_preflight(monkeypatch, key, "OTHER")
    lg = open_ledger(db)
    try:
        stored = len(lg.events())
        result = apply_plan(lg, plan, ACTOR)
        # One new event: the racing writer's note.
        assert len(lg.events()) == stored + 1, "a rolled-back member was left in the ledger"
    finally:
        lg.close()
    message = f"also-at note conflict on DT22: {key}"
    assert result.errors == [message], result.errors
    assert result.events == [] and result.appended == 0 and result.specs == []
    assert plan.items == [] and plan.skipped_existing == []
    assert [row["reason"] for row in plan.ambiguous] == [
        f"mint of DT21 rolled back with DT22: {message}"], plan.ambiguous


def _apply_json(db: Path, source: Path, *extra: str):
    """``import --apply`` in JSON mode that may exit nonzero: the process and its data."""
    env = os.environ.copy()
    env.update(LEDGER_HARNESS="pytest", LEDGER_AGENT="tester")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/ledger"), "--db", str(db), "--json",
         "import", "--roadmaps", str(source), "--apply", *extra],
        cwd=ROOT, env=env, text=True, capture_output=True,
    )
    return result, json.loads(result.stdout)["data"]


def _apply_main(monkeypatch, db: Path, source: Path):
    """``import --apply`` in JSON mode in this process (so a test can race the
    preflight): the exit code and the data."""
    code, out, _err = _import_main(
        monkeypatch,
        ["--json", "--db", str(db), "import", "--roadmaps", str(source), "--apply"])
    return code, json.loads(out)["data"]


def _depends_notes(db: Path):
    return [e for e in _events(db, kind="item.note") if "Depends-on" in e.payload["text"]]


def test_a_ticket_behind_a_rolled_back_gate_is_held_not_minted_ungated(tmp_path, monkeypatch):
    from ledger_import.importer import also_at_key

    source = _file(tmp_path, _ticket("DG40"), _ticket("DT40", "Depends on: DG40"),
                   _ticket("DT41", "Depends on: DT40"), _ticket("DT42"))
    db = tmp_path / "ledger.db"
    _new(db, "OTHER")
    key = also_at_key("DG40", "f.md#DG40")
    conflict = f"also-at note conflict on DG40: {key}"

    def observed():
        lg = open_ledger(db, create=False)
        try:
            minted = sorted(i for i in ("DG40", "DT40", "DT41", "DT42") if lg.item(i) is not None)
        finally:
            lg.close()
        ready = _ready(db)
        return {
            "minted": minted,
            "ready": sorted(ready & {"DG40", "DT40", "DT41", "DT42"}),
            "depends_notes": [(e.item_id, e.payload["text"]) for e in _depends_notes(db)],
        }

    # DG40's locator-note key gets other text just after the preflight, so
    # its mint rolls back (the backstop).
    _race_preflight(monkeypatch, key, "OTHER")
    code, data = _apply_main(monkeypatch, db, source)
    assert code == 6, (code, data)
    # One assertion, so a failure shows every part of the ledger state.
    state = observed()
    assert state == {"minted": ["DT42"], "ready": ["DT42"], "depends_notes": []}, (
        f"a ticket behind the rolled-back gate was minted ungated: {state}")
    assert data["errors"] == [
        conflict,
        f"mint of DT40 held: its Depends-on gate DG40 was not minted this run ({conflict})",
        f"mint of DT41 held: its Depends-on gate DT40 was not minted this run ({conflict})",
    ], data["errors"]
    # A re-run's preflight sees the key: it refuses the whole apply and the
    # held tickets stay unminted.
    result, data = _apply_json(db, source)
    assert result.returncode == 6, (result.returncode, result.stdout, result.stderr)
    assert data["errors"] == [conflict], data["errors"]
    state = observed()
    assert state == {"minted": ["DT42"], "ready": ["DT42"], "depends_notes": []}, (
        f"a ticket behind the rolled-back gate was minted ungated: {state}")


def test_a_held_ticket_is_minted_with_its_link_once_the_conflict_clears(tmp_path):
    from ledger_import.importer import also_at_key

    source = _file(tmp_path, _ticket("DG43"), _ticket("DT43", "Depends on: DG43"))
    db = tmp_path / "ledger.db"
    _new(db, "OTHER")
    _preload(db, also_at_key("DG43", "f.md#DG43"), "item.note", {"text": "something else"},
             "OTHER")
    result, _data = _apply_json(db, source)
    assert result.returncode == 6, (result.returncode, result.stdout, result.stderr)
    # The conflict clears: the rows move to g.md, whose locator-note keys are
    # free (the ledger is append-only, so the f.md key itself stays held).
    (source / "f.md").rename(source / "g.md")
    result, data = _apply_json(db, source)
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert data["errors"] == [], data["errors"]
    assert [e.payload["target"] for e in _links(db, "DG43")] == ["DT43"], (
        "the held ticket was not gated once its gate minted")
    ready = _ready(db)
    assert "DG43" in ready and "DT43" not in ready, ready
    assert _depends_notes(db) == [], "a note calls a roadmap gate missing from the ledger"


def test_an_existing_ticket_gets_no_missing_gate_note_for_a_rolled_back_gate(
        tmp_path, monkeypatch):
    from ledger_import.importer import also_at_key

    source = _file(tmp_path, _ticket("DT44"))
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    # DT44 now names a new gate, DG44, whose locator-note key gets other text
    # just after the preflight (the backstop).
    _file(tmp_path, _ticket("DG44"), _ticket("DT44", "Depends on: DG44"))
    _new(db, "OTHER")
    key = also_at_key("DG44", "f.md#DG44")
    _race_preflight(monkeypatch, key, "OTHER")
    code, data = _apply_main(monkeypatch, db, source)
    assert code == 6, (code, data)
    assert data["errors"] == [f"also-at note conflict on DG44: {key}"], data["errors"]
    assert _depends_notes(db) == [], "a note calls a roadmap gate missing from the ledger"


# --- IMP-B-N6 preflight: an also-at conflict refuses the whole apply ---------

def _state(db: Path) -> dict:
    """What a refused apply leaves unchanged: the event count, ``ledger
    ready``, the blocks links and the spec events."""
    events = _events(db)
    return {
        "events": len(events),
        "ready": sorted(_ready(db)),
        "links": sorted((e.item_id, e.payload["target"]) for e in events
                        if e.kind == "item.linked" and e.payload.get("rel") == "blocks"),
        "specs": sorted((e.item_id, e.id) for e in events if e.kind == "item.spec"),
    }


def _plant(db: Path, row_id: str, on: str) -> str:
    """Other text under ``row_id``'s f.md locator-note key, on item ``on``;
    returns the conflict error apply reports for it."""
    from ledger_import.importer import also_at_key

    key = also_at_key(row_id, f"f.md#{row_id}")
    _preload(db, key, "item.note", {"text": "something else"}, on)
    return f"also-at note conflict on {row_id}: {key}"


def _refused(db: Path, source: Path, conflicts: list[str]):
    """Apply over a plan holding also-at conflicts: nothing changes, exit 6,
    and ``errors`` names every conflict. Returns the state and the data."""
    before = _state(db)
    result, data = _apply_json(db, source)
    after = _state(db)
    assert after == before, f"a refused apply changed the ledger: {before} -> {after}"
    assert result.returncode == 6, (result.returncode, result.stdout, result.stderr)
    assert data["errors"] == conflicts, data["errors"]
    assert (data["appended"], data["specs_written"], data["depends_written"]) == (0, 0, 0), (
        data)
    return after, data


def test_preflight_refuses_a_new_gate_conflict_and_mints_no_new_dependent(tmp_path):
    # (a) A new gate whose key holds other text, a new ticket behind it, and
    # an unrelated new ticket: nothing is minted, not even the unrelated one.
    source = _file(tmp_path, _ticket("DG60"), _ticket("DT60", "Depends on: DG60"),
                   _ticket("DX60"))
    db = tmp_path / "ledger.db"
    _new(db, "OTHER")
    conflict = _plant(db, "DG60", "OTHER")
    for _run in range(2):  # a re-run is refused the same way
        _state_after, data = _refused(db, source, [conflict])
        assert data["items"] == [] and data["stubs"] == [], data
    # Without a conflict (the rows move to g.md, whose keys are free) every
    # planned link row lands.
    (source / "f.md").rename(source / "g.md")
    planned = [row["key"] for row in _import(db, source, "--plan")["depends"]
               if row["action"] == "link"]
    assert planned == [_key("DG60", "DT60")], planned
    result, data = _apply_json(db, source)
    assert result.returncode == 0 and data["errors"] == [], (result.returncode, data)
    assert [e.idempotency_key for e in _links(db)] == planned, "a planned link row did not land"
    assert "DT60" not in _ready(db)


def test_preflight_refuses_a_new_gate_conflict_for_an_existing_dependent(tmp_path):
    # (b) DT61 is in the ledger; the roadmap now gives it a new gate, DG61,
    # whose key holds other text, beside an unrelated new ticket.
    source = _file(tmp_path, _ticket("DT61"))
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    _file(tmp_path, _ticket("DG61"), _ticket("DT61", "Depends on: DG61"), _ticket("DX61"))
    _new(db, "OTHER")
    conflict = _plant(db, "DG61", "OTHER")
    state, _data = _refused(db, source, [conflict])
    # The unchanged pre-import state: DT61 is still ready, behind a loud exit 6.
    assert "DT61" in state["ready"], state


def test_preflight_refuses_an_existing_ticket_that_gains_a_depends_on(tmp_path):
    # (c) DT62 is in the ledger (made outside the import) and its own key holds
    # other text; the roadmap gives it a Depends-on on a new gate, DG62.
    source = _file(tmp_path, _ticket("DG62"), _ticket("DT62", "Depends on: DG62"))
    db = tmp_path / "ledger.db"
    _ledger(db, "new", "--type", "ticket", "--id", "DT62", "--title", "t",
            "--source", "row:DT62")
    conflict = _plant(db, "DT62", "DT62")
    state, _data = _refused(db, source, [conflict])
    assert "DT62" in state["ready"] and "DG62" not in state["ready"], state


def test_preflight_names_every_conflict_in_one_plan(tmp_path):
    # (d) Two conflicts, a new gate's and an existing ticket's, and an
    # unrelated new ticket.
    source = _file(tmp_path, _ticket("DG63"), _ticket("DT63", "Depends on: DG63"),
                   _ticket("DX63"))
    db = tmp_path / "ledger.db"
    _ledger(db, "new", "--type", "ticket", "--id", "DT63", "--title", "t",
            "--source", "row:DT63")
    _new(db, "OTHER")
    first = _plant(db, "DG63", "OTHER")
    second = _plant(db, "DT63", "DT63")
    _refused(db, source, [first, second])


def test_only_leaving_out_the_conflicted_ticket_applies_the_rest(tmp_path):
    # (e) --only routes around a conflicted ticket.
    source = _file(tmp_path, _ticket("DG64"), _ticket("DT64", "Depends on: DG64"),
                   _ticket("DX64"))
    db = tmp_path / "ledger.db"
    _new(db, "OTHER")
    _plant(db, "DG64", "OTHER")
    result, data = _apply_json(db, source, "--only", "DX64")
    assert result.returncode == 0 and data["errors"] == [], (result.returncode, data)
    lg = open_ledger(db, create=False)
    try:
        minted = [i for i in ("DG64", "DT64", "DX64") if lg.item(i) is not None]
        specs = [e.item_id for e in lg.events(kind="item.spec")]
    finally:
        lg.close()
    assert (minted, specs) == (["DX64"], ["DX64"]), (minted, specs)


def test_preflight_skips_a_ticket_the_plan_holds_as_another_items(tmp_path):
    # DH65 is a decision made outside the import: the plan holds the ticket as
    # another item's and apply writes no locator note for it, so other text
    # under its key is no conflict.
    source = _file(tmp_path, _ticket("DH65"), _ticket("DX65"))
    db = tmp_path / "ledger.db"
    _new(db, "DH65", "decision")
    _plant(db, "DH65", "DH65")
    result, data = _apply_json(db, source)
    assert result.returncode == 0 and data["errors"] == [], (result.returncode, data)
    assert [e.item_id for e in _events(db, kind="item.spec")] == ["DX65"]


def test_a_refused_plan_applied_again_is_refused_again(tmp_path):
    # apply_plan runs twice on the SAME Plan object. The refusal leaves the
    # plan as planned, so the second run's preflight finds the conflict again
    # instead of applying what the first run left in the plan.
    source = _file(tmp_path, _ticket("DG66"), _ticket("DT66", "Depends on: DG66"),
                   _ticket("DX66"))
    db = tmp_path / "ledger.db"
    _new(db, "OTHER")
    conflict = _plant(db, "DG66", "OTHER")
    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER)
    lg = open_ledger(db)
    try:
        stored = len(lg.events())
        results = [apply_plan(lg, plan, ACTOR) for _run in range(2)]
        grown = len(lg.events()) - stored
    finally:
        lg.close()
    for run, result in enumerate(results, 1):
        assert result.errors == [conflict], (run, result.errors)
        assert (result.items, result.events, result.appended, result.specs) == (
            [], [], 0, []), (run, result)
    assert grown == 0, "a refused plan applied again appended events"
    assert [item.item_id for item in plan.items] == ["DG66", "DT66", "DX66"]


def test_a_refused_plan_with_an_existing_ticket_conflict_applied_again_is_refused_again(
        tmp_path, monkeypatch):
    # The conflict is an existing ticket's key (DT67, in plan.skipped_existing).
    # The refusal must not mark it held, or the second run's preflight would
    # skip it and mint DG67 and DX67 beside the conflict. Through the CLI, so
    # the plan is built against the ledger; apply_plan runs twice on the Plan.
    from ledger_import import import_cli

    source = _file(tmp_path, _ticket("DG67"), _ticket("DT67", "Depends on: DG67"),
                   _ticket("DX67"))
    db = tmp_path / "ledger.db"
    _ledger(db, "new", "--type", "ticket", "--id", "DT67", "--title", "t",
            "--source", "row:DT67")
    conflict = _plant(db, "DT67", "DT67")
    real = import_cli.apply_plan
    seen = []

    def twice(lg, plan, actor):
        for _run in range(2):
            stored = len(lg.events())
            result = real(lg, plan, actor)
            seen.append((result.errors, len(lg.events()) - stored))
        return result

    monkeypatch.setattr(import_cli, "apply_plan", twice)
    code, _data = _apply_main(monkeypatch, db, source)
    assert code == 6, code
    assert seen == [([conflict], 0), ([conflict], 0)], seen


def test_apply_stopped_after_the_mint_reruns_to_the_same_state(tmp_path):
    source = _fixture(tmp_path)
    db = tmp_path / "ledger.db"

    class _Stopped(Exception):
        pass

    class _StopAfter(_Watched):
        seen = 0

        @contextmanager
        def transaction(self):
            with self._lg.transaction():
                yield
            self.seen += 1
            if self.seen == 2:
                raise _Stopped

    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER)
    lg = open_ledger(db)
    try:
        with pytest.raises(_Stopped):
            apply_plan(_StopAfter(lg, db), plan, ACTOR)
    finally:
        lg.close()
    assert len(_links(db)) == 1, "the stop came after the ticket and its link committed"
    _import(db, source, "--apply")
    assert len(_links(db)) == 1
    assert len(_events(db, "DT1", "item.created")) == 1
    assert _ready(db) == {"DG1"}


# --- IMP-DEPENDS-PROSE-WORD1: an all-letter word is prose, never a gate ----------

@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("none yet; the CI fix first", ("CI",)),
        ("`DG1`, then IMP-C and the LS work.", ("LS",)),
        ("ADR 0036; It lands after ORIGIN", ("ADR", "It", "ORIGIN")),
        ("DG2 and CI14a", ()),
        ("MC-2 and RM-X", ()),
    ],
)
def test_all_letter_tokens_are_prose_words(text, words):
    from ledger_import.importer import depends_prose

    assert depends_prose(text) == words


def test_prose_word_naming_an_item_is_no_gate_and_the_note_names_it(tmp_path):
    source = _file(tmp_path, _ticket("DT6b", "Depends on: none yet; the CI fix first"))
    db = tmp_path / "ledger.db"
    _new(db, "CI")
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT6b") == [("prose", "CI")], plan["depends"]
    text = _import(db, source, "--plan", json_mode=False)
    assert "DT6b\tprose\tCI" in _depends_section(text)
    _import(db, source, "--apply")
    assert _links(db) == [], "a prose word became a gate link"
    [note] = _notes(db, "DT6b")
    assert note.payload["text"] == (
        "Depends-on words read as prose, not as gates: CI (from f.md#DT6b)")
    assert note.idempotency_key == (
        f"import:depends-unresolved:DT6b:{hashlib.sha256(b';prose:CI').hexdigest()[:12]}")
    assert "DT6b" in _ready(db), "a prose word hid the ticket"
    again = _import(db, source, "--apply")
    assert again["wrote"] is False, again


def test_id_shaped_tokens_still_gate_beside_a_prose_word(tmp_path):
    source = _file(
        tmp_path,
        _ticket("DT30", "Depends on: DG2"),
        _ticket("DT31", "Depends on: CI14a"),
        _ticket("DT32", "Depends on: CI14a once the CI fix lands"),
    )
    db = tmp_path / "ledger.db"
    for item_id in ("DG2", "CI14a", "CI"):
        _new(db, item_id)
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT30") == [("link", "DG2")], plan["depends"]
    assert _rows(plan, "DT31") == [("link", "CI14a")], plan["depends"]
    assert _rows(plan, "DT32") == [("link", "CI14a"), ("prose", "CI")], plan["depends"]
    _import(db, source, "--apply")
    assert [e.payload["target"] for e in _links(db, "DG2")] == ["DT30"]
    assert sorted(e.payload["target"] for e in _links(db, "CI14a")) == ["DT31", "DT32"]
    assert _links(db, "CI") == [], "a prose word became a gate link"
    assert not {"DT30", "DT31", "DT32"} & _ready(db), "an id-shaped gate stopped gating"


def test_hyphenated_ids_without_a_digit_still_gate(tmp_path):
    source = _file(
        tmp_path,
        _ticket("DT34", "Depends on: IMP-A"),
        _ticket("DT35", "Depends on: TRAIN-F"),
    )
    db = tmp_path / "ledger.db"
    for item_id in ("IMP-A", "TRAIN-F"):
        _new(db, item_id)
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT34") == [("link", "IMP-A")], plan["depends"]
    assert _rows(plan, "DT35") == [("link", "TRAIN-F")], plan["depends"]
    _import(db, source, "--apply")
    assert [e.payload["target"] for e in _links(db, "IMP-A")] == ["DT34"], (
        "a hyphenated ticket id stopped being a gate")
    assert [e.payload["target"] for e in _links(db, "TRAIN-F")] == ["DT35"], (
        "a hyphenated ticket id stopped being a gate")
    assert not {"DT34", "DT35"} & _ready(db)


def test_unresolved_id_and_prose_word_share_one_note(tmp_path):
    source = _file(tmp_path, _ticket("DT33", "Depends on: ZZ9 and the CI fix"))
    db = tmp_path / "ledger.db"
    _new(db, "CI")
    plan = _import(db, source, "--plan")
    assert _rows(plan, "DT33") == [("unresolved", "ZZ9"), ("prose", "CI")], plan["depends"]
    _import(db, source, "--apply")
    [note] = _notes(db, "DT33")
    assert note.payload["text"] == (
        "Depends-on ids not in the ledger: ZZ9; "
        "Depends-on words read as prose, not as gates: CI (from f.md#DT33)")
    assert note.idempotency_key == (
        f"import:depends-unresolved:DT33:{hashlib.sha256(b'ZZ9;prose:CI').hexdigest()[:12]}")
    assert _links(db) == []
