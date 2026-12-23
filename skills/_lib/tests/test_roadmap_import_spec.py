"""A roadmap import writes each ticket's spec as item.spec versions."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# The ledger and this import live in skills/_lib, beside these tests.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger.store import open_ledger
from ledger.verbs.spec import set_spec
# The established roadmap parser path, reused from the layer-allowlisted import test.
from test_roadmap_import import PARSER, seed_legacy_ticket
from ledger_import.importer import (
    _block_merge_class,
    _block_size,
    _block_test,
    apply_plan,
    build_plan,
    spec_plan,
)

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = Path(__file__).parent / "fixtures" / "ledger_import" / "spec_roadmaps"
TOPICS = Path(__file__).parent / "fixtures" / "ledger_import" / "importer" / "topics"


def _roadmaps(tmp_path: Path) -> Path:
    target = tmp_path / "roadmaps"
    shutil.copytree(FIXTURE, target)
    return target


def _ledger(db: Path, *args: str, json_mode: bool = True, cwd: Path = ROOT):
    env = os.environ.copy()
    env.update(LEDGER_HARNESS="pytest", LEDGER_AGENT="tester")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/ledger"), "--db", str(db),
         *(["--json"] if json_mode else []), *args],
        cwd=cwd, env=env, text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)["data"] if json_mode else result.stdout


def _import(db: Path, source: Path, mode: str, *, json_mode: bool = True):
    return _ledger(db, "import", "--roadmaps", str(source), mode, json_mode=json_mode)


def _events(db: Path, item_id: str, kind: str):
    lg = open_ledger(db, create=False)
    try:
        return lg.events(item_id=item_id, kind=kind)
    finally:
        lg.close()


def _spec_section(text: str) -> list[str]:
    return text.split("# specs\n", 1)[1].split("# relaxed-fields\n", 1)[0].splitlines()


def _plan_row(plan: dict, item_id: str) -> dict:
    rows = [row for row in plan["specs"] if row["item_id"] == item_id]
    assert len(rows) == 1, plan["specs"]
    return rows[0]


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    path.write_text(text.replace(old, new), encoding="utf-8")


@pytest.mark.parametrize("form", ["fenced", "unsupported-folded", "unsupported-omitted"])
def test_import_contract_prompt_representation(tmp_path, monkeypatch, form):
    for name in ("LEDGER_OPERATOR", "LEDGER_AGENT", "LEDGER_HARNESS",
                 "LEDGER_MODEL", "LEDGER_SESSION", "LEDGER_DB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ORIGIN_PERSON", "Morgan2")
    contract = (
        "**SP9**\n"
        "contract: v3\n"
        "INTENT: MECHANICAL\n"
        'ORIGIN: verbatim-Morgan2 "Stack the empty boxes upstairs" (2026-09-02)\n'
        "GOAL: RELIABILITY — preserve admission grammar\n"
        "OUTCOME: Existing behavior remains unchanged\n"
        "QUESTIONS: none\n"
        "DECISIONS: none yet\n"
    )
    source = tmp_path / "roadmaps"
    source.mkdir()
    (source / "contract.md").write_text(
        "## Tickets\n### Ticket: SP9 — Retain the filed contract\n"
        "- AI-able: yes\n- Size: M\n- Merge class: MC-3\n"
        "- Prompt: Preserve existing admission behavior.\n"
        + (("```text\n" + contract + "```\n") if form == "fenced"
           else ("\n" if form == "unsupported-omitted" else "") + contract)
        + "- Test: The current spec retains its contract.\n",
        encoding="utf-8",
    )
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    [spec] = _events(db, "SP9", "item.spec")
    body = spec.payload["body_md"]
    if form == "fenced":
        assert contract.rstrip("\n") in body, "fenced Prompt lost contract lines"
        from contract_grammar import parse_contract_fields
        lines = body.splitlines()
        marker = lines.index("contract: v3")
        block, values = parse_contract_fields(lines, marker)
        assert values["ORIGIN"].startswith("verbatim-Morgan2")
        assert block == contract.split("\n", 1)[1]
    elif form == "unsupported-folded":
        # Unfenced continuations are prose, not supported contract authoring.
        assert body == "Preserve existing admission behavior. " + " ".join(contract.splitlines())
    else:
        # A blank line ends Prompt; following prose is not imported as its body.
        assert body == "Preserve existing admission behavior."


def test_import_twice_unchanged_writes_one_spec(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    plan = _import(db, source, "--plan")
    assert _plan_row(plan, "SP1") == {
        "item_id": "SP1", "action": "write", "version": 1, "current": None, "reason": None,
    }
    first = _import(db, source, "--apply")
    assert first["specs_written"] == 2, first
    [spec] = _events(db, "SP1", "item.spec")
    [created] = _events(db, "SP1", "item.created")
    assert spec.payload["version"] == 1
    assert spec.payload["title"] == "Versioned spec row"
    assert spec.payload["body_md"] == "Write the spec from the row's own fields."
    assert spec.payload["acceptance"] == "a fixture row imported twice gives one spec."
    assert spec.payload["size"] == "S"
    assert spec.payload["merge_class"] == "MC-2"
    assert created.payload["source"] == "row:SP1"
    [also_at] = [e for e in _events(db, "SP1", "item.note") if e.payload["text"].startswith("also at ")]
    assert also_at.payload["text"] == "also at specs.md#SP1"
    assert spec.payload["source"] == "specs.md#SP1", "the spec source is the stable locator"
    assert spec.payload["source_rev"].startswith("specs.md:3@"), spec.payload
    replan = _import(db, source, "--plan")
    assert _plan_row(replan, "SP1") == {
        "item_id": "SP1", "action": "unchanged", "version": None, "current": 1, "reason": None,
    }
    second = _import(db, source, "--apply")
    assert second["specs_written"] == 0, "an unchanged re-import wrote a spec version"
    assert second["spec_event_ids"] == []
    assert second["wrote"] is False, "an unchanged re-import wrote events"
    assert len(_events(db, "SP1", "item.spec")) == 1


def test_moved_row_keeps_a_stable_spec_source(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    [before] = _events(db, "SP3", "item.spec")
    assert before.payload["source"] == "specs.md#SP3"
    # Insert lines above SP3: its line and the file's digest both change.
    _edit(source / "specs.md", "### Ticket: SP2",
          "A note above.\n\nAnother line.\n\n### Ticket: SP2")
    applied = _import(db, source, "--apply")
    assert applied["specs_written"] == 0, applied
    [after] = _events(db, "SP3", "item.spec")
    assert after.id == before.id
    assert after.payload["source"] == "specs.md#SP3"
    assert [e.payload["version"] for e in _events(db, "SP1", "item.spec")] == [1]


def test_changed_row_writes_n_plus_one_with_the_locator_in_source_rev(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    [v1] = _events(db, "SP3", "item.spec")
    _edit(source / "specs.md", "A prompt whose size", "An edited prompt whose size")
    _edit(source / "specs.md", "### Ticket: SP2", "A note above.\n\n### Ticket: SP2")
    _import(db, source, "--apply")
    first, v2 = _events(db, "SP3", "item.spec")
    assert v2.payload["version"] == 2
    assert v2.payload["source"] == "specs.md#SP3"
    rev = v2.payload["source_rev"]
    assert rev.startswith("specs.md:") and "@" in rev, rev
    assert rev != v1.payload["source_rev"], "the new locator was not recorded"


def test_legacy_rm_item_gets_the_bare_row_id_as_its_spec_source(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    seed_legacy_ticket(db, source, "specs.md", "SP1", "Versioned spec row", line=3)
    _import(db, source, "--apply")
    [spec] = _events(db, "rm-SP1", "item.spec")
    assert spec.payload["source"] == "specs.md#SP1", spec.payload["source"]


def test_spec_is_never_a_planned_event(tmp_path):
    plan = build_plan(roadmaps=_roadmaps(tmp_path), roadmap_parser_path=PARSER)
    kinds = {event.kind for item in plan.items for event in item.events}
    assert "item.spec" not in kinds, kinds
    assert {item.item_id for item in plan.items if item.spec is not None} == {"SP1", "SP3"}


@pytest.mark.parametrize(
    ("old", "new", "field"),
    [
        ("- Prompt: Write the spec from the row's own fields.",
         "- Prompt: Write the spec from the row's edited fields.", "body_md"),
        ("- Test: a fixture row imported twice gives one spec.",
         "- Test: an edited acceptance line.", "acceptance"),
        ("- Size: S · AI-able", "- Size: M · AI-able", "size"),
        ("Merge class: MC-2 (fixture)", "Merge class: MC-3 (fixture)", "merge_class"),
    ],
    ids=["prompt", "test", "size", "merge-class"],
)
def test_edited_row_appends_v2_and_diff_names_the_field(tmp_path, old, new, field):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    [sp3_before] = _events(db, "SP3", "item.spec")
    _edit(source / "specs.md", old, new)
    plan = _import(db, source, "--plan")
    assert _plan_row(plan, "SP1") == {
        "item_id": "SP1", "action": "write", "version": 2, "current": 1, "reason": None,
    }
    assert _plan_row(plan, "SP3")["action"] == "unchanged"
    applied = _import(db, source, "--apply")
    assert applied["specs_written"] == 1, applied
    assert applied["wrote"] is True, "an apply that wrote only a spec reported wrote: false"
    assert [event.payload["version"] for event in _events(db, "SP1", "item.spec")] == [1, 2]
    [sp3_after] = _events(db, "SP3", "item.spec")
    assert sp3_after.payload["source"] == sp3_before.payload["source"] == "specs.md#SP3", (
        "an edit elsewhere in the file changed an unchanged row's spec source")
    diff = _ledger(db, "spec", "diff", "SP1")
    assert (diff["from"], diff["to"]) == (1, 2)
    assert diff["changed"] == [field], diff


def test_empty_prompt_writes_no_spec_and_the_plan_says_so(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    plan = _import(db, source, "--plan")
    assert _plan_row(plan, "SP2") == {
        "item_id": "SP2", "action": "none", "version": None, "current": None,
        "reason": "empty prompt",
    }
    _import(db, source, "--apply")
    assert len(_events(db, "SP2", "item.created")) == 1, "the ticket itself is imported"
    assert _events(db, "SP2", "item.spec") == [], "a title alone was written as a spec"
    text = _import(db, source, "--plan", json_mode=False)
    assert "SP2\tnone (empty prompt)\tcurrent -" in _spec_section(text)


def test_table_row_has_no_prompt_field_and_gets_no_spec(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    plan = _import(db, source, "--plan")
    assert _plan_row(plan, "SPT1")["reason"] == "no prompt field"
    _import(db, source, "--apply")
    assert len(_events(db, "SPT1", "item.created")) == 1
    assert _events(db, "SPT1", "item.spec") == []


def test_plan_text_lists_each_ticket_and_writes_nothing(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    text = _import(db, source, "--plan", json_mode=False)
    assert not db.exists(), "--plan created a ledger DB"
    assert _spec_section(text) == [
        "SP1\twrite v1\tcurrent -",
        "SP2\tnone (empty prompt)\tcurrent -",
        "SP3\twrite v1\tcurrent -",
        "SPT1\tnone (no prompt field)\tcurrent -",
    ], text


def test_inexact_size_and_two_merge_classes_are_absent(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    [spec] = _events(db, "SP3", "item.spec")
    assert spec.payload["body_md"] == "A prompt whose size and merge class are not exact."
    assert "size" not in spec.payload, "Size S/M is not exactly S, M or L"
    assert "merge_class" not in spec.payload, "MC-1 or MC-3 names no single class"
    assert "acceptance" not in spec.payload, "a row without a Test has no acceptance"


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (["- **Merge class:** MC-1 (read-only verb)."], "MC-1"),
        (["- **Merge class**: MC-0."], "MC-0"),
        (["- Size: S · AI-able: yes. Merge class: MC-4, ask-then-merge."], "MC-4"),
        (["- Size: S · Merge class: MC-3"], "MC-3"),
        (["- **Merge class:** guard. Both review families."], None),
        (["- Merge class: MC-5"], None),
        (["- Merge class: MC-02"], None),
        (["- Merge class: MC-2 or MC-3"], None),
        (["- Merge class: the code PR is", "  MC-3 at this rung."], "MC-3"),
        (["- Prompt: prose naming MC-3 is not a merge class field."], None),
        (["- Prompt: do it; merge class: MC-3 in prose.", "- Merge class: MC-1"], "MC-1"),
    ],
)
def test_merge_class_is_the_one_class_the_text_names(lines, expected):
    assert _block_merge_class(lines) == expected


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (["- Test: one line."], "one line."),
        (["- **Test:** bold name."], "bold name."),
        (["- **Test**: outer colon."], "outer colon."),
        (["- Test: wraps", "  onto a second line."], "wraps onto a second line."),
        (["- Test: joined · Size: S"], "joined"),
        (["- Test: keeps · a middle dot"], "keeps · a middle dot"),
        (["- Test: first", "- Test: last"], "last"),
        (["- Prompt: no test here."], None),
        (["- Test:"], None),
    ],
)
def test_test_field_reads_like_the_prompt(lines, expected):
    assert _block_test(lines) == expected


def _seed_spec(db: Path, source: Path, item_id: str, row_id: str, spec_source: str | None) -> None:
    """The stored state of an item imported before the stable spec ``source``:
    the legacy ticket plus one v1 spec of the row's current content, written
    by the vendored ``set_spec`` under ``spec_source``."""
    line = next(n for n, text in enumerate((source / "specs.md").read_text().splitlines(), 1)
                if text.startswith(f"### Ticket: {row_id} "))
    assert seed_legacy_ticket(db, source, "specs.md", row_id, "Seeded", line=line) == item_id
    content = next(item.spec for item in build_plan(
        roadmaps=source, roadmap_parser_path=PARSER).items if item.item_id == row_id)
    lg = open_ledger(db, create=False)
    try:
        _event, created = set_spec(
            lg, item_id, content, source=spec_source, source_rev="specs.md:1@old",
            actor="tester", harness="pytest")
        assert created
    finally:
        lg.close()


def test_plan_writes_a_source_only_version_as_apply_does(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    # rm-SP1 still carries the old row locator as its spec source; rm-SP3 the stable one.
    _seed_spec(db, source, "rm-SP1", "SP1", f"specs.md:3@{'a' * 40}")
    _seed_spec(db, source, "rm-SP3", "SP3", "specs.md#SP3")
    [v1] = _events(db, "rm-SP1", "item.spec")
    plan = _import(db, source, "--plan")
    assert _plan_row(plan, "rm-SP1") == {
        "item_id": "rm-SP1", "action": "write", "version": 2, "current": 1, "reason": None,
    }, "the plan reported a source-only change as unchanged"
    assert _plan_row(plan, "rm-SP3") == {
        "item_id": "rm-SP3", "action": "unchanged", "version": None, "current": 1, "reason": None,
    }
    text = _import(db, source, "--plan", json_mode=False)
    assert "rm-SP1\twrite v2\tcurrent v1" in _spec_section(text)
    applied = _import(db, source, "--apply")
    assert applied["specs_written"] == 1, applied
    first, v2 = _events(db, "rm-SP1", "item.spec")
    assert first.id == v1.id
    assert v2.payload["version"] == 2
    assert v2.payload["source"] == "specs.md#SP1"
    assert v2.payload["content_hash"] == v1.payload["content_hash"], "a source-only version"
    assert len(_events(db, "rm-SP3", "item.spec")) == 1
    replan = _import(db, source, "--plan")
    assert _plan_row(replan, "rm-SP1") == {
        "item_id": "rm-SP1", "action": "unchanged", "version": None, "current": 2, "reason": None,
    }
    assert _import(db, source, "--apply")["specs_written"] == 0
    assert len(_events(db, "rm-SP1", "item.spec")) == 2


def test_plan_writes_when_the_stored_spec_has_no_source(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    _seed_spec(db, source, "rm-SP1", "SP1", None)
    [v1] = _events(db, "rm-SP1", "item.spec")
    assert "source" not in v1.payload
    plan = _import(db, source, "--plan")
    assert _plan_row(plan, "rm-SP1") == {
        "item_id": "rm-SP1", "action": "write", "version": 2, "current": 1, "reason": None,
    }
    assert _import(db, source, "--apply")["specs_written"] == 2
    assert [e.payload["version"] for e in _events(db, "rm-SP1", "item.spec")] == [1, 2]
    assert _plan_row(_import(db, source, "--plan"), "rm-SP1")["action"] == "unchanged"


def test_plan_after_a_second_version_reads_the_current_one(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    _edit(source / "specs.md", "row's own fields", "row's second fields")
    _import(db, source, "--apply")
    assert [event.payload["version"] for event in _events(db, "SP1", "item.spec")] == [1, 2]
    plan = _import(db, source, "--plan")
    assert _plan_row(plan, "SP1") == {
        "item_id": "SP1", "action": "unchanged", "version": None, "current": 2, "reason": None,
    }
    _edit(source / "specs.md", "row's second fields", "row's third fields")
    plan = _import(db, source, "--plan")
    assert _plan_row(plan, "SP1") == {
        "item_id": "SP1", "action": "write", "version": 3, "current": 2, "reason": None,
    }


@pytest.mark.parametrize(
    ("item_type", "why"),
    [
        ("decision", "type decision"),
        ("initiative", "type initiative"),
        ("ticket", "created outside the import"),
    ],
)
def test_existing_item_that_is_not_this_ticket_gets_no_spec(tmp_path, item_type, why):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    _ledger(db, "new", "--type", item_type, "--id", "SP1", "--title", "Unrelated item")
    reason = f"existing item is not this ticket: {why}"
    plan = _import(db, source, "--plan")
    assert _plan_row(plan, "SP1") == {
        "item_id": "SP1", "action": "none", "version": None, "current": None,
        "reason": reason,
    }
    assert "SP1" in {row["item_id"] for row in plan["skipped_existing"]}
    text = _import(db, source, "--plan", json_mode=False)
    assert f"SP1\tnone ({reason})\tcurrent -" in _spec_section(text)
    applied = _import(db, source, "--apply")
    assert _plan_row(applied, "SP1")["reason"] == reason
    assert _events(db, "SP1", "item.spec") == [], "a ticket's spec was appended to another item"
    assert len(_events(db, "SP3", "item.spec")) == 1, "the other tickets lost their spec"


def test_reused_id_from_an_archived_file_gets_no_spec(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    # specs.md mints SP1 (a row-source item carrying `also at specs.md#SP1`).
    _import(db, source, "--apply")
    [spec] = _events(db, "SP1", "item.spec")
    assert spec.payload["version"] == 1
    # The old file moves out of the roadmaps root and a new file reuses SP1.
    (source / "specs.md").rename(tmp_path / "specs.md")
    (source / "reuse.md").write_text(
        "### Ticket: SP1 — A new ticket reusing the id\n"
        "- Target repo: foundry\n"
        "- AI-able: yes\n"
        "- Prompt: Unrelated new work.\n",
        encoding="utf-8",
    )
    reason = "existing item is not this ticket: also at specs.md#SP1"
    plan = _import(db, source, "--plan")
    assert _plan_row(plan, "SP1") == {
        "item_id": "SP1", "action": "none", "version": None, "current": 1, "reason": reason,
    }
    assert f"{reason} (SP1)" in [row["reason"] for row in plan["ambiguous"]], plan["ambiguous"]
    applied = _import(db, source, "--apply")
    assert applied["appended"] == 0 and applied["specs_written"] == 0, applied
    [spec] = _events(db, "SP1", "item.spec")
    assert spec.payload["body_md"] == "Write the spec from the row's own fields."
    also_at = [event.payload["text"] for event in _events(db, "SP1", "item.note")
               if event.payload["text"].startswith("also at ")]
    assert also_at == ["also at specs.md#SP1"], also_at


def test_reused_id_from_an_archived_file_gets_no_spec_on_a_legacy_rm_item(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    # SP1 was imported by the earlier importer from specs.md (an `rm-` item).
    seed_legacy_ticket(db, source, "specs.md", "SP1", "Versioned spec row", line=3)
    _import(db, source, "--apply")
    assert len(_events(db, "rm-SP1", "item.spec")) == 1
    # The old file is archived (a default exclude) and a new file reuses SP1.
    (source / "specs.md").rename(source / "wave-current.md")
    (source / "reuse.md").write_text(
        "### Ticket: SP1 — A new ticket reusing the id\n"
        "- Target repo: foundry\n"
        "- AI-able: yes\n"
        "- Prompt: Unrelated new work.\n",
        encoding="utf-8",
    )
    plan = _import(db, source, "--plan")
    row = _plan_row(plan, "rm-SP1")
    assert (row["action"], row["version"], row["current"]) == ("none", None, 1), row
    assert row["reason"].startswith("existing item is not this ticket: created as import:"), row
    assert row["reason"].endswith("specs.md:rm-SP1:item.created"), row
    _import(db, source, "--apply")
    [spec] = _events(db, "rm-SP1", "item.spec")
    assert spec.payload["body_md"] == "Write the spec from the row's own fields."


def test_apply_checks_the_stored_item_when_the_plan_could_not(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    _ledger(db, "new", "--type", "decision", "--id", "SP1", "--title", "Unrelated decision")
    # Ids only: the plan cannot see the stored item's type or created key.
    plan = build_plan(roadmaps=source, existing_ids={"SP1"}, roadmap_parser_path=PARSER)
    assert next(item for item in plan.skipped_existing if item.item_id == "SP1").spec
    lg = open_ledger(db, create=False)
    try:
        apply_plan(lg, plan, {"actor": "tester", "harness": "pytest",
                              "model": None, "session": None})
        assert lg.events(item_id="SP1", kind="item.spec") == []
        assert len(lg.events(item_id="SP3", kind="item.spec")) == 1
    finally:
        lg.close()
    [row] = [row for row in spec_plan(plan) if row["item_id"] == "SP1"]
    assert row["reason"] == "existing item is not this ticket: type decision", row


def _plan_specs(tmp_path: Path, text: str) -> dict[str, dict]:
    source = tmp_path / "roadmaps"
    source.mkdir()
    (source / "tickets.md").write_text(text, encoding="utf-8")
    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER)
    return {item.item_id: dict(item.spec) for item in plan.items if item.spec is not None}


def test_a_line_separator_in_an_earlier_prompt_keeps_the_later_tickets_fields(tmp_path):
    specs = _plan_specs(tmp_path, (
        "### Ticket: PA1 — First\n"
        "- Target repo: foundry\n"
        "- AI-able: yes\n"
        "- Prompt: one two three four.\n"
        "- Test: A test.\n"
        "- Merge class: MC-0\n"
        "\n"
        "### Ticket: PB1 — Second\n"
        "- Target repo: foundry\n"
        "- AI-able: yes\n"
        "- Prompt: Do B.\n"
        "- Test: B test.\n"
        "- Merge class: MC-3\n"
    ))
    assert (specs["PB1"]["acceptance"], specs["PB1"]["merge_class"]) == (
        "B test.", "MC-3"), specs["PB1"]
    assert (specs["PA1"]["acceptance"], specs["PA1"]["merge_class"]) == (
        "A test.", "MC-0"), specs["PA1"]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("- Size: S · Test: acceptance", ("S", "acceptance", None)),
        ("- Merge class: MC-2 · Test: exercise MC-3", (None, "exercise MC-3", "MC-2")),
        ("- Size: S · Merge class: MC-2 · Test: exercise MC-3", ("S", "exercise MC-3", "MC-2")),
    ],
)
def test_joined_fields_parse_once_in_order(line, expected):
    assert (_block_size([line]), _block_test([line]), _block_merge_class([line])) == expected


def test_joined_size_test_and_merge_class_reach_the_spec(tmp_path):
    specs = _plan_specs(tmp_path, (
        "### Ticket: SJ1 — Size then Test\n"
        "- Target repo: foundry\n"
        "- AI-able: yes\n"
        "- Prompt: Joined size and test.\n"
        "- Size: S · Test: acceptance\n"
        "\n"
        "### Ticket: SJ2 — Merge class then Test\n"
        "- Target repo: foundry\n"
        "- AI-able: yes\n"
        "- Prompt: Joined merge class and test.\n"
        "- Size: S\n"
        "- Merge class: MC-2 · Test: exercise MC-3\n"
    ))
    picked = {item_id: (spec["size"], spec["acceptance"], spec["merge_class"])
              for item_id, spec in specs.items()}
    assert picked == {
        "SJ1": ("S", "acceptance", None),
        "SJ2": ("S", "exercise MC-3", "MC-2"),
    }


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True, text=True, capture_output=True,
    ).stdout.strip()


def test_spec_source_rev_names_head_only_for_a_clean_file(tmp_path):
    repo = tmp_path / "repo"
    source = repo / "roadmaps"
    shutil.copytree(FIXTURE, source)
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    head = _git(repo, "rev-parse", "HEAD")
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    [spec] = _events(db, "SP1", "item.spec")
    assert spec.payload["source"] == "roadmaps/specs.md#SP1"
    assert spec.payload["source_rev"].startswith("roadmaps/specs.md:3@")
    assert spec.payload["source_rev"].endswith("@" + head)
    _edit(source / "specs.md", "row's own fields", "row's dirty fields")
    _import(db, source, "--apply")
    first, second = _events(db, "SP1", "item.spec")
    assert second.payload["version"] == 2
    assert second.payload["source"] == "roadmaps/specs.md#SP1"
    rev = second.payload["source_rev"]
    assert rev.startswith("roadmaps/specs.md:3@"), second.payload
    assert head not in rev, f"content read from a dirty file named HEAD: {rev}"
    digest = hashlib.sha256((source / "specs.md").read_bytes()).hexdigest()
    assert rev == f"roadmaps/specs.md:3@sha256:{digest}", rev


def test_spec_source_rev_of_a_dirty_file_carries_the_working_line(tmp_path):
    repo = tmp_path / "repo"
    source = repo / "roadmaps"
    shutil.copytree(FIXTURE, source)
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    head = _git(repo, "rev-parse", "HEAD")
    _edit(source / "specs.md", "### Ticket: SP1", "inserted one\ninserted two\n### Ticket: SP1")
    working = (source / "specs.md").read_text(encoding="utf-8").splitlines()
    line = next(i for i, text in enumerate(working, 1) if text.startswith("### Ticket: SP1"))
    assert line == 5
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    [spec] = _events(db, "SP1", "item.spec")
    digest = hashlib.sha256((source / "specs.md").read_bytes()).hexdigest()
    rev = spec.payload["source_rev"]
    assert rev == f"roadmaps/specs.md:{line}@sha256:{digest}", rev
    assert head not in rev


def test_spec_source_rev_of_an_untracked_file_ends_in_the_untracked_marker(tmp_path):
    repo = tmp_path / "repo"
    source = repo / "roadmaps"
    shutil.copytree(FIXTURE, source)
    (repo / "README").write_text("x\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "README")
    _git(repo, "commit", "-q", "-m", "init")
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    [spec] = _events(db, "SP1", "item.spec")
    assert spec.payload["source_rev"] == "roadmaps/specs.md:3@untracked", spec.payload


def test_spec_source_rev_of_a_file_outside_git_keeps_its_bare_digest(tmp_path):
    source = _roadmaps(tmp_path)
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    [spec] = _events(db, "SP1", "item.spec")
    digest = hashlib.sha256((source / "specs.md").read_bytes()).hexdigest()
    assert spec.payload["source_rev"] == f"specs.md:3@{digest}", spec.payload


def test_non_roadmap_items_get_no_spec(tmp_path):
    db = tmp_path / "ledger.db"
    plan = _ledger(db, "import", "--topics", str(TOPICS), "--plan")
    assert plan["items"], "the topics fixture planned nothing"
    assert plan["specs"] == []
    applied = _ledger(db, "import", "--topics", str(TOPICS), "--apply")
    assert applied["specs_written"] == 0
    lg = open_ledger(db, create=False)
    try:
        assert [event for event in lg.events() if event.kind == "item.spec"] == []
    finally:
        lg.close()
