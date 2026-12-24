"""The roadmap importer reads one fence-aware document model.

Each file is scanned once (``scan_roadmap``); ticket headings, section spans,
body bounds, completion and fields all read that model. A new ticket is minted
as the bare row id (``ledger new --source row:<ID>``), an existing ``rm-<ID>``
is reused, and retirement never closes a roadmap ticket. Rows are named after
the importer design's test matrix: G (id grammar and heading forms), F
(fences), B (body bounds), P (fields), D (completion), O (plan output), I
(identity), R (retirement), C (convergence with the row-item helper), and H
(the four ledger-import hardening lines).
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

# The ledger and this import live in skills/_lib, beside these tests.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger.export import ticket_section
from ledger.store import open_ledger
from ledger.verbs.spec import content_hash
from ledger_import.importer import (
    also_at_locator, apply_plan, build_plan, scan_roadmap, spec_plan,
)
from ledger_import.locator import also_at_locator_text, parse_also_at_locator
from roadmap_import_helpers import PARSER, seed_legacy_ticket

ROOT = Path(__file__).resolve().parents[3]
ACTOR = {"actor": "tester", "harness": "pytest", "model": None, "session": None}


def _dir(tmp_path: Path, **files: str) -> Path:
    """A roadmaps directory; ``name_md`` keyword -> ``name.md``."""
    target = tmp_path / "roadmaps"
    target.mkdir(exist_ok=True)
    for name, text in files.items():
        (target / (name.replace("_md", ".md"))).write_text(text, encoding="utf-8")
    return target


def _plan(tmp_path: Path, text: str, **kwargs):
    return build_plan(
        roadmaps=_dir(tmp_path, f_md=text), roadmap_parser_path=PARSER, **kwargs)


def _ids(plan) -> list[str]:
    return [item.item_id for item in plan.items]


def _reasons(plan) -> list[str]:
    return [row["reason"] for row in plan.ambiguous]


def _ticket(ident: str, title: str = "t", extra: str = "") -> str:
    return f"### Ticket: {ident} — {title}\n- AI-able: yes\n- Prompt: p\n{extra}"


def _bare(ident: str, title: str = "t", extra: str = "") -> str:
    return f"### {ident} — {title}\n- AI-able: yes\n- Prompt: p\n{extra}"


# --- G: the id grammar and the heading forms --------------------------------

@pytest.mark.parametrize("ident", [
    "LP5", "RS16-3", "DISK-6", "CV3S2", "CSF3-9-H1", "DESIGN-PASS-WAIVER1",
    "SL12a", "TL6b", "LC4J",
])
def test_id_grammar_accepts_director_era_ids(tmp_path, ident):
    plan = _plan(tmp_path, _ticket(ident))
    assert _ids(plan) == [ident], plan.ambiguous


def test_bare_id_needs_a_digit_prefixed_does_not(tmp_path):
    plan = _plan(tmp_path, "## Tickets\n" + _bare("SL-CUT"))
    assert _ids(plan) == []
    assert _reasons(plan) == ["bare_id_needs_digit"]
    plan = _plan(tmp_path, _ticket("RECONCILE-OUTSIDE-PATH"))
    assert _ids(plan) == ["RECONCILE-OUTSIDE-PATH"]


def test_lowercase_suffix_ids_still_resolve_to_existing_items(tmp_path):
    text = _ticket("SL9a")
    # The spec content does not depend on the id: take it from a plain id.
    [reference] = _plan(tmp_path, _ticket("SL9")).items
    existing = {"rm-SL9a": {"type": "ticket", "created_key": "import:f.md:rm-SL9a:item.created"}}
    plan = _plan(tmp_path, text, existing_items=existing)
    assert [i.item_id for i in plan.skipped_existing] == ["rm-SL9a"]
    assert plan.items == [] and plan.ambiguous == []
    [row] = spec_plan(plan)
    assert (row["item_id"], row["action"]) == ("rm-SL9a", "write")
    # ``set_spec`` compares the source too, so a stored spec is unchanged only
    # with the stable source; the same content under no source plans a write.
    [item] = plan.skipped_existing
    stored = {"version": 1, "content_hash": content_hash(reference.spec)}
    sourceless = _plan(tmp_path, text, existing_items=existing, existing_specs={"rm-SL9a": stored})
    [row] = spec_plan(sourceless)
    assert row["action"] == "write"
    unchanged = _plan(tmp_path, text, existing_items=existing, existing_specs={
        "rm-SL9a": {**stored, "source": also_at_locator(item)}})
    [row] = spec_plan(unchanged)
    assert row["action"] == "unchanged"


@pytest.mark.parametrize(("text", "title"), [
    ("### Ticket: LP5 — Title\n", "Title"),
    ("### Ticket: LP5 – Title\n", "Title"),
    ("### Ticket: LP5 - Title\n", "Title"),
    ("### Ticket: LP5: Title\n", "Title"),
    ("### Ticket: LP5\n", "LP5"),
    ("### Ticket: [tag] LP5 — Title\n", "Title"),
    ("### Ticket: slug-word LP5 — Title\n", "Title"),
    ("## Tickets\n### LP5 — Title\n", "Title"),
    ("## Tickets\n### LP5 – Title\n", "Title"),
    ("## Tickets\n### LP5 - Title\n", "Title"),
    ("## Tickets\n### LP5: Title\n", "Title"),
    ("## Tickets\n### LP5\n", "LP5"),
])
def test_accepted_heading_forms(tmp_path, text, title):
    plan = _plan(tmp_path, text + "- AI-able: yes\n- Prompt: p\n")
    assert [(i.item_id, i.title) for i in plan.items] == [("LP5", title)], plan.ambiguous


def test_bare_heading_near_misses_refuse_by_name(tmp_path):
    text = (
        "## Tickets\n"
        "### phase-two DISK-6 — t\n- AI-able: yes\n"
        "### Disk-6 — t\n- AI-able: yes\n"
        "### DISK-6 t\n- AI-able: yes\n"
        "### [tag] DISK-6 — t\n- AI-able: yes\n"
    )
    doc = scan_roadmap(text)
    assert [(r.source_line, r.reason) for r in doc.refusals] == [
        (2, "bare_heading_has_prefix"), (4, "id_not_uppercase"),
        (6, "missing_separator"), (8, "bare_heading_has_prefix"),
    ]
    plan = _plan(tmp_path, text)
    assert _ids(plan) == [] and plan.ambiguous == []


def test_h4_and_h2_ids_are_not_tickets(tmp_path):
    text = (
        "## Tickets\n"
        "### DISK-6 — real\n- AI-able: yes\n- Prompt: p\n"
        "#### RS16-3\n- sub row text\n"
        "## LP5\n- AI-able: yes\n- Prompt: q\n"
    )
    plan = _plan(tmp_path, text)
    assert _ids(plan) == ["DISK-6"] and plan.ambiguous == []
    doc = scan_roadmap(text)
    [candidate] = doc.candidates
    assert "#### RS16-3" in doc.body_text(candidate)


def test_bare_rm_prefixed_id_is_never_a_roadmap_id(tmp_path):
    plan = _plan(tmp_path, "## Tickets\n" + _bare("RM-1"))
    assert _ids(plan) == []
    assert [r.reason for r in scan_roadmap("## Tickets\n" + _bare("RM-1")).refusals] == [
        "reserved_rm_prefix"]
    plan = _plan(tmp_path, _ticket("RM-1"))
    assert _ids(plan) == [] and _reasons(plan) == ["no stable id"]


# --- F: fences ---------------------------------------------------------------

def test_fenced_tickets_h2_does_not_open_a_section(tmp_path):
    plan = _plan(tmp_path, "```\n## Tickets\n```\n" + _bare("DISK-7"))
    assert _ids(plan) == [] and plan.ambiguous == []


def test_fenced_notes_h2_does_not_close_a_section(tmp_path):
    plan = _plan(tmp_path, "## Tickets\n```\n## Notes\n```\n" + _bare("DISK-6"))
    assert _ids(plan) == ["DISK-6"]


def test_fenced_prefixed_and_bare_headings_are_not_tickets(tmp_path):
    text = (
        "## Tickets\n```\n"
        "### Ticket: RECONCILE-OUTSIDE-PATH — t\n- AI-able: yes\n"
        "### DISK-9 — t\n- AI-able: yes\n"
        "```\n"
    )
    plan = _plan(tmp_path, text)
    assert _ids(plan) == [] and plan.ambiguous == []


def test_fenced_h3_does_not_end_a_body(tmp_path):
    live_done = "### Ticket: A — t\n- AI-able: yes\n```\n### Example\n```\n- DONE 2026-11-01\n"
    plan = _plan(tmp_path, live_done)
    assert _ids(plan) == [], "a live DONE after a fenced heading was missed"
    late = ("### Ticket: A — t\n- AI-able: yes\n```\n### Example\n```\n"
            "- Prompt: late\n")
    plan = _plan(tmp_path, late)
    assert [i.spec["body_md"] for i in plan.items] == ["late"]


def test_fenced_example_ahead_of_a_real_tickets_fields(tmp_path):
    text = (
        "### Ticket: A — t\n"
        "```\n### Ticket: B — t\n- AI-able: yes\n```\n"
        "- AI-able: yes\n- Prompt: real\n"
    )
    plan = _plan(tmp_path, text)
    assert [(i.item_id, i.spec["body_md"]) for i in plan.items] == [("A", "real")]
    assert plan.ambiguous == []


def test_fenced_table_row_is_dropped(tmp_path):
    table = "| ID | Item | Who |\n| --- | --- | --- |\n| TT7 | Example | AI-able |\n"
    plan = _plan(tmp_path, "```\n" + table + "```\n")
    assert _ids(plan) == [] and plan.ambiguous == []
    plan = _plan(tmp_path, table)
    assert _ids(plan) == ["TT7"], "an unfenced table row stopped importing"


def _view_body(text: str, line: int) -> str:
    return ticket_section(text, line).split("\n", 1)[1].rstrip("\n")


@pytest.mark.parametrize(("name", "text"), [
    ("tilde", "### Ticket: A — t\n- AI-able: yes\n~~~\n### Ticket: B — t\n~~~\n- Prompt: after\n"
              "### Ticket: C — t\n"),
    ("longer closer", "### Ticket: A — t\n- AI-able: yes\n```\n### Ticket: B — t\n````\n"
                      "- Prompt: after\n### Ticket: C — t\n"),
    ("closer with text", "### Ticket: A — t\n- AI-able: yes\n```\n``` not-a-closer\n"
                         "### Ticket: B — t\n```\n- Prompt: after\n### Ticket: C — t\n"),
    ("four-space indent", "### Ticket: A — t\n- AI-able: yes\n    ```\n### Ticket: B — t\n"
                          "- Prompt: after\n"),
])
def test_fence_close_rules_match_the_ticket_view(name, text):
    doc = scan_roadmap(text)
    first = doc.candidates[0]
    assert "\n".join(doc.body_text(first)).rstrip("\n") == _view_body(text, first.source_line), name


def test_unclosed_fence_swallows_the_tail_and_is_reported(tmp_path):
    text = "## Tickets\n```\n" + _bare("DISK-6")
    plan = _plan(tmp_path, text)
    assert _ids(plan) == []
    assert _reasons(plan) == ["unclosed fence at line 2"]
    assert scan_roadmap(text).unclosed_fence_line == 2


# --- B: body bounds ----------------------------------------------------------

def test_last_bare_ticket_body_stops_at_next_h2(tmp_path):
    plan = _plan(tmp_path, "## Tickets\n" + _bare("TL1") + "## Archive\n> Old wave DONE\n")
    assert _ids(plan) == ["TL1"]


def test_later_section_done_bullet_does_not_close_ticket(tmp_path):
    plan = _plan(tmp_path, "## Tickets\n" + _bare("TL1") + "## Notes\n- DONE: XY9 landed\n")
    assert _ids(plan) == ["TL1"]


def test_later_section_fields_never_join_the_spec(tmp_path):
    text = (
        "## Tickets\n### TL1 — t\n- AI-able: yes\n- Prompt: own\n- Test: own test\n"
        "## Notes\n- Prompt: late\n- Test: late test\n- Size: L\n- Merge class: MC-3\n"
    )
    [item] = _plan(tmp_path, text).items
    assert item.spec == {
        "title": "t", "body_md": "own", "acceptance": "own test", "size": None,
        "merge_class": None,
    }


def test_h1_ends_a_body(tmp_path):
    plan = _plan(tmp_path, _ticket("TL1") + "# Archive\n- DONE 2026-11-01\n")
    assert _ids(plan) == ["TL1"]


def test_prefixed_ticket_body_matches_the_ticket_view():
    text = (
        "### Ticket: A — t\n- AI-able: yes\n#### sub\ntext\n```\n## not a heading\n```\nmore\n"
        "## Later\n- Prompt: later\n"
    )
    doc = scan_roadmap(text)
    [candidate] = doc.candidates
    assert "\n".join(doc.body_text(candidate)).rstrip("\n") == _view_body(text, 1)
    assert "## Later" not in doc.body_text(candidate)


# --- P: fields ----------------------------------------------------------------

def test_bare_ticket_reads_its_fields(tmp_path):
    text = (
        "## Tickets\n### DISK-6 — Title\n- Target repo: foundry\n- Size: M\n"
        "- AI-able: yes\n- Prompt: do it\n- Test: check it\n- Merge class: MC-2\n"
    )
    plan = _plan(tmp_path, text)
    assert _ids(plan) == ["DISK-6"], plan.ambiguous
    [item] = plan.items
    assert item.extra == (
        "AI-able: yes; target repo: foundry; size: M; roadmap section: Tickets")
    assert item.spec == {
        "title": "Title", "body_md": "do it", "acceptance": "check it", "size": "M",
        "merge_class": "MC-2",
    }


def test_bare_ticket_without_ai_able_is_ambiguous(tmp_path):
    plan = _plan(tmp_path, "## Tickets\n### DISK-6 — t\n- Prompt: p\n")
    [row] = plan.ambiguous
    assert row["reason"] == "no AI-able field" and ":2@" in row["source"], row
    plan = _plan(tmp_path, "## Tickets\n### DISK-6 — t\n- AI-able: maybe\n")
    [row] = plan.ambiguous
    assert row["reason"].startswith("ambiguous AI-able value"), row
    assert plan.items == []


def test_fenced_prompt_lines_are_kept_verbatim(tmp_path):
    text = (
        "## Tickets\n### DISK-6 — t\n- AI-able: yes\n- Prompt: Run this:\n"
        "  ```bash\n  make a\n\n  make test-all\n  ```\n"
    )
    [item] = _plan(tmp_path, text).items
    assert item.spec["body_md"].split("\n") == [
        "Run this:", "  ```bash", "  make a", "", "  make test-all", "  ```"]


def test_fenced_test_field_keeps_its_code(tmp_path):
    text = ("## Tickets\n### DISK-6 — t\n- AI-able: yes\n- Prompt: p\n- Test: run\n"
            "  ```\n  code\n  ```\nafter\n")
    [item] = _plan(tmp_path, text).items
    assert item.spec["acceptance"] == "run\n  ```\n  code\n  ``` after"


def test_relaxed_fields_still_flagged(tmp_path):
    plain = _plan(tmp_path, _ticket("A1")).items[0]
    bold = _plan(tmp_path, "### Ticket: A1 — t\n- AI-able: yes\n- **Prompt:** x\n").items[0]
    joined = _plan(
        tmp_path, "### Ticket: A1 — t\n- AI-able: yes\n- Size: S · Prompt: y\n").items[0]
    assert (plain.relaxed_fields, bold.relaxed_fields, joined.relaxed_fields) == (
        False, True, True)


# --- D: completion -------------------------------------------------------------

def test_uppercase_done_in_heading_skips_lowercase_does_not(tmp_path):
    text = (
        "## Tickets\n"
        "### TL1: Complete migration setup\n- AI-able: yes\n- Prompt: p\n"
        "### TL2 — t — DONE\n- AI-able: yes\n- Prompt: p\n"
        "### Ticket: X — complete the thing\n- AI-able: yes\n- Prompt: p\n"
    )
    plan = _plan(tmp_path, text)
    assert [(i.item_id, i.title) for i in plan.items] == [
        ("TL1", "Complete migration setup"), ("X", "complete the thing")]


def test_bare_done_bullet_skips(tmp_path):
    plan = _plan(tmp_path, "## Tickets\n" + _bare("DISK-6", extra="- DONE 2026-11-01\n"))
    assert _ids(plan) == []


def test_bare_done_blockquote_skips(tmp_path):
    plan = _plan(tmp_path, "## Tickets\n" + _bare("DISK-6", extra="> DONE\n"))
    assert _ids(plan) == []


def test_bare_ticket_in_completed_wave_skips(tmp_path):
    text = "> **Wave 1 COMPLETE**\n## Tickets\n" + _bare("DISK-6") + _ticket("A1")
    assert _ids(_plan(tmp_path, text)) == []
    assert _ids(_plan(tmp_path, "> **Wave 1 in progress**\n## Tickets\n" + _bare("DISK-6"))) == [
        "DISK-6"]


def test_fenced_done_example_is_not_live(tmp_path):
    text = "## Tickets\n" + _bare("DISK-6", extra="```\n- DONE example\n> DONE example\n```\n")
    assert _ids(_plan(tmp_path, text)) == ["DISK-6"]


def test_title_is_only_stripped_on_an_uppercase_marker(tmp_path):
    plan = _plan(tmp_path, _ticket("TL1", "Phase - Complete migration setup").replace(
        "TL1 —", "TL1:"))
    assert [i.title for i in plan.items] == ["Phase - Complete migration setup"]


def test_wave_done_header_ends_at_first_unfenced_h3(tmp_path):
    text = ("```\n### x\n```\n> ALL TICKETS DONE\n## Tickets\n"
            + _bare("DISK-6") + _ticket("A1"))
    assert _ids(_plan(tmp_path, text)) == []


# --- O: plan output -----------------------------------------------------------

def test_cli_plan_writes_nothing(tmp_path):
    source = _dir(tmp_path, f_md="## Tickets\n" + _bare("DISK-6") + _ticket("A1"))
    db = tmp_path / "ledger.db"
    lg = open_ledger(db, create=True)
    lg.close()
    before_names = {p.name for p in tmp_path.iterdir()}
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    env = os.environ.copy()
    env.update(LEDGER_HARNESS="pytest", LEDGER_AGENT="tester")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/ledger"), "--db", str(db), "--json", "import",
         "--roadmaps", str(source), "--plan"],
        cwd=ROOT, env=env, text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)["data"]
    assert sorted(i["item_id"] for i in data["items"]) == ["A1", "DISK-6"]
    assert {p.name for p in tmp_path.iterdir()} == before_names, "--plan changed the directory"
    after = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    assert after == before, "--plan changed the ledger bytes"


# --- H: the ledger-import hardening lines --------------------------------------

def _ledger(db: Path, *args: str) -> dict:
    env = os.environ.copy()
    env.update(LEDGER_HARNESS="pytest", LEDGER_AGENT="tester")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/ledger"), "--db", str(db), "--json", *args],
        cwd=ROOT, env=env, text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)["data"]


def test_lc4_h1_id_held_by_another_item_is_reported_ambiguous(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("C1"))
    db = tmp_path / "ledger.db"
    _ledger(db, "new", "--type", "decision", "--id", "C1", "--title", "Unrelated")
    reason = "existing item is not this ticket: type decision (C1)"
    planned = _ledger(db, "import", "--roadmaps", str(source), "--plan")
    assert [row["reason"] for row in planned["ambiguous"]] == [reason]
    applied = _ledger(db, "import", "--roadmaps", str(source), "--apply")
    assert [row["reason"] for row in applied["ambiguous"]] == [reason]
    lg = open_ledger(db, create=False)
    try:
        assert lg.events(item_id="C1", kind="item.spec") == []
    finally:
        lg.close()


def test_lc4_h1_apply_reports_what_the_plan_could_not_see(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("C1"))
    db = tmp_path / "ledger.db"
    _ledger(db, "new", "--type", "decision", "--id", "C1", "--title", "Unrelated")
    plan = build_plan(roadmaps=source, existing_ids={"C1"}, roadmap_parser_path=PARSER)
    assert plan.ambiguous == []
    lg = open_ledger(db, create=False)
    try:
        apply_plan(lg, plan, ACTOR)
        assert lg.events(item_id="C1", kind="item.spec") == []
    finally:
        lg.close()
    assert _reasons(plan) == ["existing item is not this ticket: type decision (C1)"]


def test_lc4_h2_only_picks_an_existing_id_held_by_the_other_source(tmp_path):
    source = _dir(tmp_path, a_md=_ticket("C1", extra="- Test: from a\n"),
                  b_md=_ticket("C1").replace("Prompt: p", "Prompt: other"))
    db = tmp_path / "ledger.db"
    # `rm-C1` came from file a (the earlier importer); b names the same id.
    seed_legacy_ticket(db, source, "a.md", "C1", "t")
    _ledger(db, "import", "--roadmaps", str(source), "--apply", "--only", "rm-C1@a.md")
    planned = _ledger(db, "import", "--roadmaps", str(source), "--plan", "--only", "rm-C1@b.md")
    [row] = [r for r in planned["specs"] if r["item_id"] == "rm-C1"]
    assert row["action"] == "none", row
    assert row["reason"].startswith("existing item is not this ticket: created as import:"), row
    applied = _ledger(db, "import", "--roadmaps", str(source), "--apply", "--only", "rm-C1@b.md")
    [applied_row] = [r for r in applied["specs"] if r["item_id"] == "rm-C1"]
    assert applied_row["action"] == "none", applied_row
    lg = open_ledger(db, create=False)
    try:
        assert [e.payload["version"] for e in lg.events(item_id="rm-C1", kind="item.spec")] == [1]
    finally:
        lg.close()


def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
        env=env, text=True, capture_output=True, check=True,
    )
    return result.stdout.strip()


def test_lc4_h3_clean_crlf_roadmap_gets_a_source_rev(tmp_path):
    repo = tmp_path / "repo"
    (repo / "roadmaps").mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "roadmaps" / "f.md").write_bytes(
        _ticket("C1").replace("\n", "\r\n").encode("utf-8"))
    _git(repo, "add", "roadmaps/f.md")
    _git(repo, "commit", "-q", "-m", "roadmap")
    head = _git(repo, "rev-parse", "HEAD")
    plan = build_plan(roadmaps=repo / "roadmaps", roadmap_parser_path=PARSER)
    [item] = plan.items
    assert item.spec_source_rev == item.source, "a clean CRLF roadmap lost its source_rev"
    assert item.spec_source_rev.endswith("@" + head), item.spec_source_rev
    (repo / "roadmaps" / "f.md").write_bytes(b"### Ticket: C1 \xe2\x80\x94 t\r\n- AI-able: yes\r\n"
                                             b"- Prompt: edited\r\n")
    [dirty] = build_plan(roadmaps=repo / "roadmaps", roadmap_parser_path=PARSER).items
    assert head not in dirty.spec_source_rev, "a dirty roadmap's source_rev named HEAD"
    assert dirty.spec_source_rev.startswith("roadmaps/f.md:1@sha256:"), dirty.spec_source_rev


@pytest.mark.parametrize(("text", "expected"), [
    ("Merge class: MC-2.5", None),
    ("Merge class: MC-2", "MC-2"),
    ("Merge class: MC-2.", "MC-2"),
    ("Merge class: MC-12.5", None),
])
def test_lc4_h4_inexact_merge_class_is_not_recorded(tmp_path, text, expected):
    [item] = _plan(tmp_path, _ticket("C1", extra=f"- {text}\n")).items
    assert item.spec["merge_class"] == expected


# --- R2: review round 1 findings -------------------------------------------------

def test_f1_tab_indented_backticks_are_not_a_fence(tmp_path):
    # F1 allows spaces of indent only; a tab-indented run is body text.
    plan = _plan(tmp_path, "\t```\n" + _ticket("T1"))
    assert _ids(plan) == ["T1"], "a tab-indented backtick line opened a fence"
    plan = _plan(tmp_path, "   ```\n" + _ticket("T1") + "```\n")
    assert _ids(plan) == [], "a three-space fence stopped being a fence"


def test_inline_triple_backtick_line_is_not_a_fence(tmp_path):
    # A backtick fence's info string holds no backtick: this line is prose.
    text = (_ticket("A1") + "```npm test``` runs the suite\n\n" + _ticket("A2")
            + _ticket("A3"))
    plan = _plan(tmp_path, text)
    assert _ids(plan) == ["A1", "A2", "A3"], "an inline ``` line opened a fence"
    assert plan.ambiguous == []
    plan = _plan(tmp_path, _ticket("A1") + "```js title\n" + _ticket("A2") + "```\n")
    assert _ids(plan) == ["A1"], "a real info-string fence stopped being a fence"


def test_merge_class_in_a_nested_bullet_is_read_and_conflicts_are_seen(tmp_path):
    # A nested bullet is its own segment, so a class named only there counts
    # and a second, different class there is a conflict (never a guess).
    only = _ticket("M1", extra="- Size: S\n  - also, merge class: MC-3\n")
    [item] = _plan(tmp_path, only).items
    assert item.spec["merge_class"] == "MC-3", "a class named only in a nested bullet was dropped"
    both = _ticket("M1", extra="- Merge class: MC-1\n  - also, merge class: MC-3\n")
    [item] = _plan(tmp_path, both).items
    assert item.spec["merge_class"] is None, "a nested bullet's conflicting class was not seen"


def test_clean_crlf_roadmap_with_a_repeated_line_gets_a_clean_locator(tmp_path):
    repo = tmp_path / "repo"
    (repo / "roadmaps").mkdir(parents=True)
    _git(repo, "init", "-q")
    heading = "### Ticket: C1 \u2014 t\n"
    text = "```\n" + heading + "```\n" + _ticket("C1")
    (repo / "roadmaps" / "f.md").write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    _git(repo, "add", "roadmaps/f.md")
    _git(repo, "commit", "-q", "-m", "roadmap")
    head = _git(repo, "rev-parse", "HEAD")
    [item] = build_plan(roadmaps=repo / "roadmaps", roadmap_parser_path=PARSER).items
    assert "+dirty" not in item.source, item.source
    assert item.spec_source_rev == item.source, "a clean CRLF roadmap lost its source_rev"
    assert item.spec_source_rev.endswith("@" + head), item.spec_source_rev


@pytest.mark.parametrize("text", [
    "| ID | Item | Who |\n| --- | --- | --- |\n| C1 | Row | AI-able |\n",
    "### Ticket: C1 \u2014 t\n- AI-able: yes\n",
], ids=["table row", "heading without a Prompt"])
def test_id_held_by_another_item_is_reported_for_a_ticket_without_a_spec(tmp_path, text):
    source = _dir(tmp_path, f_md=text)
    db = tmp_path / "ledger.db"
    _ledger(db, "new", "--type", "decision", "--id", "C1", "--title", "Unrelated")
    plan = build_plan(roadmaps=source, existing_ids={"C1"}, roadmap_parser_path=PARSER)
    lg = open_ledger(db, create=False)
    try:
        apply_plan(lg, plan, ACTOR)
        assert lg.events(item_id="C1", kind="item.spec") == []
    finally:
        lg.close()
    assert _reasons(plan) == ["existing item is not this ticket: type decision (C1)"]


QUEUE_ROW = "| ID | Item | Who |\n| --- | --- | --- |\n| Q1 | Row | AI-able |\n"


def test_fenced_heading_does_not_close_the_queue_section_for_a_table(tmp_path):
    plan = _plan(tmp_path, "## Queue\n\n```\n## Other\n```\n\n" + QUEUE_ROW)
    assert _ids(plan) == [] and plan.ambiguous == [], "a fenced heading closed ## Queue"


def test_fenced_queue_heading_does_not_make_a_table_a_queue_table(tmp_path):
    plan = _plan(tmp_path, "## Work\n\n```\n## Queue\n```\n\n" + QUEUE_ROW)
    assert _ids(plan) == ["Q1"], "a fenced ## Queue hid a live table"


# --- I, R, C: identity, retirement and convergence with the row-item helper ----

def _import(db: Path, source: Path, mode: str, *extra: str) -> dict:
    return _ledger(db, "import", "--roadmaps", str(source), mode, *extra)


def _item_events(db: Path, item_id: str, kind: str | None = None):
    lg = open_ledger(db, create=False)
    try:
        return lg.events(item_id=item_id, kind=kind)
    finally:
        lg.close()


def _append_raw(db: Path, item_id: str, *, key: str, channel: str | None,
                title: str = "t", item_type: str = "ticket") -> None:
    """A created event written the way a past writer wrote it."""
    lg = open_ledger(db)
    try:
        lg.append(kind="item.created", item_id=item_id, idempotency_key=key,
                  payload={"type": item_type, "title": title, "status": "open"},
                  channel=channel, provenance_class="imported",
                  actor="tester", harness="pytest")
    finally:
        lg.close()


def _specs_for(data: dict, item_id: str) -> dict:
    [row] = [r for r in data["specs"] if r["item_id"] == item_id]
    return row


def test_new_ticket_mints_bare_id_on_channel_roadmap(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("NT1", title="A new ticket"))
    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER)
    [item] = plan.items
    created, note = item.events
    assert item.item_id == "NT1" and plan.skipped_existing == []
    assert created.idempotency_key == "item.created:row:NT1"
    assert created.payload == {"type": "ticket", "title": "A new ticket", "source": "row:NT1"}
    assert note.idempotency_key == "import:f.md:NT1:item.note"
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    [event] = _item_events(db, "NT1", "item.created")
    assert event.channel == "roadmap"
    assert event.idempotency_key == "item.created:row:NT1"
    assert _item_events(db, "rm-NT1") == [], "the importer minted an rm- item"


def test_existing_rm_item_is_reused_never_reminted(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("RU1", extra="- Test: first\n"))
    db = tmp_path / "ledger.db"
    seed_legacy_ticket(db, source, "f.md", "RU1", "t")
    plan = _import(db, source, "--plan")
    assert [i["item_id"] for i in plan["skipped_existing"]] == ["rm-RU1"]
    assert plan["items"] == []
    assert _specs_for(plan, "rm-RU1")["action"] == "write"
    _import(db, source, "--apply")
    (source / "f.md").write_text(_ticket("RU1", extra="- Test: second\n"), encoding="utf-8")
    replan = _import(db, source, "--plan")
    row = _specs_for(replan, "rm-RU1")
    assert (row["action"], row["version"], row["current"]) == ("write", 2, 1), row
    _import(db, source, "--apply")
    assert [e.payload["version"] for e in _item_events(db, "rm-RU1", "item.spec")] == [1, 2]
    assert _item_events(db, "RU1") == [], "a bare item was minted beside rm-RU1"


def test_rm_item_from_another_file_or_hand_gets_no_spec(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("OF1") + _ticket("OF2") + _ticket("OF9"))
    db = tmp_path / "ledger.db"
    seed_legacy_ticket(db, source, "f.md", "OF1", "t")
    _append_raw(db, "rm-OF2", key="import:other.md:rm-OF2:item.created", channel="roadmap")
    _ledger(db, "new", "--type", "ticket", "--id", "rm-OF9", "--title", "by hand")
    plan = _import(db, source, "--plan")
    assert _specs_for(plan, "rm-OF1")["action"] == "write", "its own file's legacy item"
    row = _specs_for(plan, "rm-OF2")
    assert row["action"] == "none"
    assert row["reason"] == ("existing item is not this ticket: "
                             "created as import:other.md:rm-OF2:item.created"), row
    assert _specs_for(plan, "rm-OF9")["reason"] == (
        "existing item is not this ticket: created outside the import")
    _import(db, source, "--apply")
    for item_id in ("rm-OF2", "rm-OF9"):
        kinds = {e.kind for e in _item_events(db, item_id)}
        assert kinds == {"item.created"}, (item_id, kinds)


def test_bare_id_taken_by_a_queue_row_is_skipped_with_reason(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("QR1"))
    db = tmp_path / "ledger.db"
    key = "import:roadmaps/wave-current.md:QR1:item.created"
    _append_raw(db, "QR1", key=key, channel="imported")
    plan = _import(db, source, "--plan")
    assert [i["item_id"] for i in plan["skipped_existing"]] == ["QR1"]
    assert plan["items"] == []
    row = _specs_for(plan, "QR1")
    assert (row["action"], row["reason"]) == (
        "none", f"existing item is not this ticket: created as {key}"), row
    _import(db, source, "--apply")
    assert [e.kind for e in _item_events(db, "QR1")] == ["item.created"], (
        "a queue row got a spec or a note")
    assert _item_events(db, "rm-QR1") == []


def test_both_rm_and_bare_exist_resolves_to_rm(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("EL1"))
    db = tmp_path / "ledger.db"
    seed_legacy_ticket(db, source, "f.md", "EL1", "t")
    _append_raw(db, "EL1", key="import:roadmaps/wave-current.md:EL1:item.created",
                channel="imported")
    plan = _import(db, source, "--plan")
    assert [i["item_id"] for i in plan["skipped_existing"]] == ["rm-EL1"]
    _import(db, source, "--apply")
    assert [e.kind for e in _item_events(db, "EL1")] == ["item.created"], "the queue row changed"
    assert "item.spec" in {e.kind for e in _item_events(db, "rm-EL1")}


def test_bare_id_taken_by_a_topic_is_skipped_with_type_reason(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("TP1"))
    db = tmp_path / "ledger.db"
    _ledger(db, "new", "--type", "topic", "--id", "TP1", "--title", "a topic")
    plan = _import(db, source, "--plan")
    assert _specs_for(plan, "TP1")["reason"] == "existing item is not this ticket: type topic"
    _import(db, source, "--apply")
    assert [e.kind for e in _item_events(db, "TP1")] == ["item.created"]


def test_ensure_created_row_is_this_ticket(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("EN1", title="Ensured"))
    db = tmp_path / "ledger.db"
    _ledger(db, "new", "--type", "ticket", "--id", "EN1", "--title", "Ensured",
            "--source", "row:EN1")
    plan = _import(db, source, "--plan")
    assert [i["item_id"] for i in plan["skipped_existing"]] == ["EN1"]
    assert _specs_for(plan, "EN1")["action"] == "write"
    _import(db, source, "--apply")
    assert {"item.spec", "item.note"} <= {e.kind for e in _item_events(db, "EN1")}


def test_plan_prints_the_skip_reason_and_bare_ids(tmp_path):
    from ledger_import.importer import format_plan

    source = _dir(tmp_path, f_md=_ticket("PN1") + _ticket("PN2"))
    key = "import:roadmaps/wave-current.md:PN2:item.created"
    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER, existing_items={
        "PN2": {"type": "ticket", "created_key": key}})
    text = format_plan(plan)
    assert "roadmap\tPN1\tticket\tt\t" in text
    assert "# skipped-existing\nroadmap\tPN2\t" in text
    assert f"PN2\tnone (existing item is not this ticket: created as {key})\tcurrent -" in text


def test_mint_converges_with_ledger_new_row_source(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("CV1", title="Same title"))
    db = tmp_path / "ledger.db"
    _ledger(db, "new", "--type", "ticket", "--id", "CV1", "--title", "Same title",
            "--source", "row:CV1")
    plan = _import(db, source, "--plan")
    assert plan["items"] == [] and [i["item_id"] for i in plan["skipped_existing"]] == ["CV1"]
    _import(db, source, "--apply")
    events = _item_events(db, "CV1")
    assert [e.kind for e in events].count("item.created") == 1, "a second create event"
    assert len(_item_events(db, "CV1", "item.spec")) == 1
    assert [e.payload["text"].startswith("also at ") for e in events
            if e.kind == "item.note"] == [True]
    assert _item_events(db, "rm-CV1") == []
    # A different title under the same row source is the same item, reported
    # as already there, never a second mint.
    other = tmp_path / "other"
    other.mkdir()
    (other / "g.md").write_text(_ticket("CV2", title="Roadmap title"), encoding="utf-8")
    _ledger(db, "new", "--type", "ticket", "--id", "CV2", "--title", "Other title",
            "--source", "row:CV2")
    again = _import(db, other, "--apply")
    assert again["items"] == [] and [i["item_id"] for i in again["skipped_existing"]] == ["CV2"]
    assert [e.kind for e in _item_events(db, "CV2")].count("item.created") == 1
    # The other direction: the importer mints first, then `ledger new` for the
    # same row source and title is that item's no-op, not a second item.
    (other / "g.md").write_text(_ticket("CV3", title="Minted first"), encoding="utf-8")
    _import(db, other, "--apply")
    _ledger(db, "new", "--type", "ticket", "--id", "CV3", "--title", "Minted first",
            "--source", "row:CV3")
    assert [e.kind for e in _item_events(db, "CV3")].count("item.created") == 1
    assert _item_events(db, "rm-CV3") == []


def test_importer_mint_is_byte_identical_to_ledger_new(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("BI1", title="Byte for byte"))
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    [mine] = _item_events(db, "BI1", "item.created")
    ref = tmp_path / "ref.db"
    _ledger(ref, "new", "--type", "ticket", "--id", "BI1", "--title", "Byte for byte",
            "--source", "row:BI1")
    [real] = _item_events(ref, "BI1", "item.created")
    assert (mine.payload, mine.idempotency_key) == (real.payload, real.idempotency_key)
    # And the verb treats the importer's mint as its own earlier result.
    again = _ledger(db, "new", "--type", "ticket", "--id", "BI1", "--title", "Byte for byte",
                    "--source", "row:BI1")
    assert again["event"]["id"] == mine.id
    assert [e.kind for e in _item_events(db, "BI1")].count("item.created") == 1


def test_create_conflict_converges_on_the_item_found(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("CF1", title="Roadmap title"))
    db = tmp_path / "ledger.db"
    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER)
    assert [i.item_id for i in plan.items] == ["CF1"]
    # Another writer mints the row between the plan and the apply, with a title
    # the importer's create cannot match.
    _ledger(db, "new", "--type", "ticket", "--id", "CF1", "--title", "Their title",
            "--source", "row:CF1")
    lg = open_ledger(db)
    try:
        result = apply_plan(lg, plan, ACTOR)
        creates = lg.events(item_id="CF1", kind="item.created")
    finally:
        lg.close()
    assert len(creates) == 1 and creates[0].payload["title"] == "Their title"
    assert plan.items == [] and [i.item_id for i in plan.skipped_existing] == ["CF1"]
    assert result.errors == []
    assert [e.payload["text"].startswith("also at ") for e in result.events] == [True]


def test_create_conflict_names_no_item_when_none_is_found(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("CF2"))
    db = tmp_path / "ledger.db"
    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER)
    # The row source was taken by an item with another id.
    _ledger(db, "new", "--type", "ticket", "--id", "it-other", "--title", "t",
            "--source", "row:CF2")
    lg = open_ledger(db)
    try:
        apply_plan(lg, plan, ACTOR)
        assert lg.item("CF2") is None and lg.item("rm-CF2") is None
    finally:
        lg.close()
    assert plan.items == [] and plan.skipped_existing == []
    assert any("create of CF2 refused (conflict)" in reason for reason in _reasons(plan))


def test_also_at_note_key_is_ke_encoded_and_attribution_blind(tmp_path):
    import hashlib
    from dataclasses import replace

    from ledger_import.importer import _write_also_at, also_at_key

    digest = hashlib.sha256("a/b.md#A:B".encode("utf-8")).hexdigest()[:12]
    assert also_at_key("A:B", "a/b.md#A:B") == f"row-item:also-at:A%3AB:{digest}"
    assert also_at_key("É%x", "l") == "row-item:also-at:%C3%89%25x:" + hashlib.sha256(
        b"l").hexdigest()[:12]
    db = tmp_path / "ledger.db"
    source = _dir(tmp_path, f_md=_ticket("KE1"))
    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER)
    item = replace(plan.items[0], item_id="A:B", source="a/b.md:3@abc1234")
    lg = open_ledger(db)
    try:
        lg.append(kind="item.created", item_id="A:B", idempotency_key="mk",
                  payload={"type": "ticket", "title": "t"})
        # The same key and text already written under another actor and harness.
        lg.append(kind="item.note", item_id="A:B",
                  idempotency_key=also_at_key("A:B", "a/b.md#A:B"),
                  payload={"text": "also at a/b.md#A:B"},
                  actor="someone", harness="elsewhere", channel="helper")
        assert _write_also_at(lg, item, ACTOR) is None
        assert len(lg.events(item_id="A:B", kind="item.note")) == 1
    finally:
        lg.close()
    # Applied twice through the CLI: one also-at note.
    db2 = tmp_path / "second.db"
    _import(db2, source, "--apply")
    _import(db2, source, "--apply")
    notes = [e for e in _item_events(db2, "KE1", "item.note")
             if e.payload["text"].startswith("also at ")]
    assert len(notes) == 1 and notes[0].idempotency_key.startswith("row-item:also-at:KE1:")


def test_a_second_also_at_conflict_is_a_reported_error(tmp_path):
    from ledger_import.importer import also_at_key, format_apply

    source = _dir(tmp_path, f_md=_ticket("CE1"))
    db = tmp_path / "ledger.db"
    locator = "f.md#CE1"
    _ledger(db, "new", "--type", "ticket", "--id", "CE1", "--title", "t", "--source", "row:CE1")
    lg = open_ledger(db)
    try:
        # The key holds different text: neither the first nor the re-read matches.
        lg.append(kind="item.note", item_id="CE1", idempotency_key=also_at_key("CE1", locator),
                  payload={"text": "something else"}, actor="someone", harness="elsewhere")
        plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER,
                          existing_items={"CE1": {"type": "ticket",
                                                  "created_key": "item.created:row:CE1"}})
        result = apply_plan(lg, plan, ACTOR)
    finally:
        lg.close()
    assert len(result.errors) == 1 and "CE1" in result.errors[0], result.errors
    assert "# errors\nalso-at note conflict on CE1" in format_apply(plan, result)


def test_importer_never_claims_states_or_links_a_row_item(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("NV1") + _ticket("NV2") + _ticket("NV3"))
    db = tmp_path / "ledger.db"
    _ledger(db, "new", "--type", "ticket", "--id", "NV2", "--title", "t", "--source", "row:NV2")
    seed_legacy_ticket(db, source, "f.md", "NV3", "t")
    _import(db, source, "--apply")
    _import(db, source, "--apply")
    allowed = {"item.created", "item.note", "item.spec"}
    for item_id in ("NV1", "NV2", "rm-NV3"):
        kinds = {e.kind for e in _item_events(db, item_id)}
        assert kinds <= allowed, (item_id, kinds)


def test_also_at_note_is_stable_when_the_ticket_moves(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("MV1"))
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    # Lines inserted above the ticket move it and change the file's hash.
    (source / "f.md").write_text("# preface\n\nmore\n" + _ticket("MV1"), encoding="utf-8")
    _import(db, source, "--apply")
    notes = [e.payload["text"] for e in _item_events(db, "MV1", "item.note")
             if e.payload["text"].startswith("also at ")]
    assert notes == ["also at f.md#MV1"], notes


def test_ensure_minted_item_without_also_at_gets_the_spec(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("EM1", title="Ensured first"))
    db = tmp_path / "ledger.db"
    # `row-item.sh ensure` / `ledger new --source row:X` mint, no note yet.
    _ledger(db, "new", "--type", "ticket", "--id", "EM1", "--title", "Ensured first",
            "--source", "row:EM1")
    assert _item_events(db, "EM1", "item.note") == []
    plan = _import(db, source, "--plan")
    assert _specs_for(plan, "EM1")["action"] == "write", plan["specs"]
    assert plan["ambiguous"] == []
    applied = _import(db, source, "--apply")
    assert applied["specs_written"] == 1 and applied["errors"] == [], applied
    assert len(_item_events(db, "EM1", "item.spec")) == 1
    also_at = [e.payload["text"] for e in _item_events(db, "EM1", "item.note")
               if e.payload["text"].startswith("also at ")]
    assert also_at == ["also at f.md#EM1"], also_at
    # Its own file again: still this ticket, nothing new.
    again = _import(db, source, "--apply")
    assert again["appended"] == 0 and again["ambiguous"] == [], again


def test_stale_plan_from_another_file_writes_nothing_on_a_minted_row(tmp_path):
    a = tmp_path / "a"
    a.mkdir()
    (a / "f.md").write_text(_ticket("SP9", title="Same title"), encoding="utf-8")
    b = tmp_path / "b"
    b.mkdir()
    (b / "g.md").write_text(_ticket("SP9", title="Same title"), encoding="utf-8")
    # Both plans are built before either applies, so both plan to mint SP9 and
    # b's create is a's identical earlier event once a has applied.
    plan_a = build_plan(roadmaps=a, roadmap_parser_path=PARSER)
    plan_b = build_plan(roadmaps=b, roadmap_parser_path=PARSER)
    db = tmp_path / "ledger.db"
    lg = open_ledger(db)
    try:
        apply_plan(lg, plan_a, ACTOR)
        before = len(lg.events())
        second = apply_plan(lg, plan_b, ACTOR)
        assert len(lg.events()) == before, [e.kind for e in lg.events()][before:]
        notes = [e.payload["text"] for e in lg.events(item_id="SP9", kind="item.note")]
    finally:
        lg.close()
    assert second.events == [] and second.appended == 0
    assert not any("g.md" in text for text in notes), notes
    assert [i.item_id for i in plan_b.skipped_existing] == ["SP9"] and plan_b.items == []
    assert "existing item is not this ticket: also at f.md#SP9 (SP9)" in _reasons(plan_b)


def test_rm_item_created_after_planning_is_not_shadowed_by_a_bare_mint(tmp_path):
    source = _dir(tmp_path, f_md=_ticket("RACE1", title="Raced"))
    db = tmp_path / "ledger.db"
    plan = build_plan(roadmaps=source, roadmap_parser_path=PARSER)
    assert [i.item_id for i in plan.items] == ["RACE1"]
    # A legacy importer creates rm-RACE1 between the plan and the apply.
    _append_raw(db, "rm-RACE1", key="import:f.md:rm-RACE1:item.created", channel="roadmap")
    lg = open_ledger(db)
    try:
        apply_plan(lg, plan, ACTOR)
        assert lg.item("RACE1") is None, "a bare mint shadowed rm-RACE1"
        assert lg.item("rm-RACE1") is not None
    finally:
        lg.close()
    assert plan.items == []
    assert [(r["reason"], r["source"]) for r in plan.ambiguous] == [
        ("rm-RACE1 appeared after planning: rm-RACE1", plan.ambiguous[0]["source"])]
    assert _item_events(db, "RACE1") == []


# --- the claim is atomic with the identity decision ----------------------------

def _two_files(tmp_path: Path, ident: str) -> tuple[Path, Path]:
    """Roadmaps ``a/f.md`` and ``b/g.md`` reusing ``ident``, with different prompts."""
    roots = []
    for directory, name in (("a", "f.md"), ("b", "g.md")):
        root = tmp_path / directory
        root.mkdir()
        (root / name).write_text(
            f"### Ticket: {ident} — Shared row\n- AI-able: yes\n- Prompt: from {name}\n",
            encoding="utf-8")
        roots.append(root)
    return roots[0], roots[1]


def _also_at(db: Path, item_id: str) -> list[str]:
    return [e.payload["text"] for e in _item_events(db, item_id, "item.note")
            if e.payload["text"].startswith("also at ")]


def test_concurrent_applies_from_two_files_claim_an_unclaimed_row_once(tmp_path, monkeypatch):
    import threading

    from ledger_import import importer

    a, b = _two_files(tmp_path, "CC1")
    db = tmp_path / "ledger.db"
    # An unclaimed row item: minted by `ledger new --source row:CC1`, no note.
    _ledger(db, "new", "--type", "ticket", "--id", "CC1", "--title", "Shared row",
            "--source", "row:CC1")
    unclaimed = {"CC1": {"type": "ticket", "created_key": "item.created:row:CC1",
                         "also_at": []}}
    plan_a = build_plan(roadmaps=a, roadmap_parser_path=PARSER, existing_items=unclaimed)
    plan_b = build_plan(roadmaps=b, roadmap_parser_path=PARSER, existing_items=unclaimed)
    assert [i.item_id for i in plan_a.skipped_existing] == ["CC1"]
    assert [i.item_id for i in plan_b.skipped_existing] == ["CC1"]

    # a pauses after its identity check, before its claim; b's whole apply is
    # started inside that window. b's check must not run before a commits.
    real = importer._write_also_at
    a_checked = threading.Event()
    b_done = threading.Event()
    a_thread = threading.get_ident()

    def paused(lg, item, actor):
        if threading.get_ident() == a_thread and not a_checked.is_set():
            a_checked.set()
            b_done.wait(timeout=2)
        return real(lg, item, actor)

    monkeypatch.setattr(importer, "_write_also_at", paused)
    outcome: dict = {}

    def apply_b() -> None:
        lg_b = open_ledger(db, create=False)
        try:
            assert a_checked.wait(timeout=30)
            outcome["b"] = apply_plan(lg_b, plan_b, ACTOR)
        except BaseException as exc:  # reported below, never swallowed
            outcome["b_error"] = exc
        finally:
            lg_b.close()
            b_done.set()

    lg_a = open_ledger(db, create=False)
    worker = threading.Thread(target=apply_b)
    try:
        worker.start()
        result_a = apply_plan(lg_a, plan_a, ACTOR)
    finally:
        lg_a.close()
        worker.join(timeout=60)
    assert "b_error" not in outcome, outcome.get("b_error")
    assert result_a.errors == [] and outcome["b"].errors == []
    specs = _item_events(db, "CC1", "item.spec")
    assert [s.payload["source"] for s in specs] == ["f.md#CC1"], specs
    assert _also_at(db, "CC1") == ["also at f.md#CC1"]
    assert "existing item is not this ticket: also at f.md#CC1 (CC1)" in _reasons(plan_b)
    assert outcome["b"].specs == [] and outcome["b"].events == []


def test_interrupted_mint_keeps_its_locator(tmp_path, monkeypatch):
    from ledger_import import importer

    a, b = _two_files(tmp_path, "PF1")
    db = tmp_path / "ledger.db"

    class Interrupted(Exception):
        pass

    def interrupted(*args, **kwargs):
        raise Interrupted

    # The apply stops right after the mint transaction commits (at the spec).
    monkeypatch.setattr(importer, "set_spec", interrupted)
    lg = open_ledger(db)
    try:
        with pytest.raises(Interrupted):
            apply_plan(lg, build_plan(roadmaps=a, roadmap_parser_path=PARSER), ACTOR)
    finally:
        lg.close()
    monkeypatch.undo()
    assert [e.idempotency_key for e in _item_events(db, "PF1", "item.created")] == [
        "item.created:row:PF1"]
    assert _also_at(db, "PF1") == ["also at f.md#PF1"]
    # Another file reusing the id is not this ticket: no spec, no claim.
    other = _import(db, b, "--apply")
    assert other["specs_written"] == 0 and other["appended"] == 0, other
    assert "existing item is not this ticket: also at f.md#PF1 (PF1)" in [
        row["reason"] for row in other["ambiguous"]]
    assert _item_events(db, "PF1", "item.spec") == []
    # Re-running the interrupted file finishes it.
    again = _import(db, a, "--apply")
    assert again["specs_written"] == 1 and again["ambiguous"] == [], again
    specs = _item_events(db, "PF1", "item.spec")
    assert [s.payload["source"] for s in specs] == ["f.md#PF1"], specs
    assert _also_at(db, "PF1") == ["also at f.md#PF1"]


def test_also_at_text_under_a_foreign_key_does_not_grant_identity(tmp_path):
    a, b = _two_files(tmp_path, "FK1")
    db = tmp_path / "ledger.db"
    _import(db, a, "--apply")
    assert _also_at(db, "FK1") == ["also at f.md#FK1"]
    # A plain note that reads like a claim, outside the row-item:also-at: keys.
    lg = open_ledger(db)
    try:
        lg.append(kind="item.note", item_id="FK1", idempotency_key="hand:FK1:1",
                  payload={"text": "also at g.md#FK1"}, actor="someone", harness="elsewhere")
    finally:
        lg.close()
    reason = "existing item is not this ticket: also at f.md#FK1 (FK1)"
    plan = _import(db, b, "--plan")
    assert _specs_for(plan, "FK1")["action"] == "none", plan["specs"]
    assert reason in [row["reason"] for row in plan["ambiguous"]]
    applied = _import(db, b, "--apply")
    assert applied["specs_written"] == 0 and applied["appended"] == 0, applied
    assert reason in [row["reason"] for row in applied["ambiguous"]]
    specs = _item_events(db, "FK1", "item.spec")
    assert [s.payload["source"] for s in specs] == ["f.md#FK1"], specs


# --- the shared also-at locator grammar (row-item.sh ensure --source uses it too) ---


@pytest.mark.parametrize("name", ["f.md", "with space.md", "a#b.md", "back\\slash.md"])
def test_also_at_locator_round_trips_through_the_shared_parser(tmp_path, name):
    repo = tmp_path / "repo"
    (repo / "roadmaps").mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "roadmaps" / name).write_text(_ticket("SL9a"), encoding="utf-8")
    existing = {"rm-SL9a": {"type": "ticket", "created_key": f"import:roadmaps/{name}:rm-SL9a:item.created"}}
    plain = build_plan(roadmaps=repo / "roadmaps", roadmap_parser_path=PARSER)
    legacy = build_plan(roadmaps=repo / "roadmaps", roadmap_parser_path=PARSER, existing_items=existing)
    [fresh] = plain.items
    [stored] = legacy.skipped_existing
    for item in (fresh, stored):  # the bare id and the legacy rm- item both give the bare id
        text = also_at_locator(item)
        assert text == f"roadmaps/{name}#SL9a"
        parsed = parse_also_at_locator(text)
        assert parsed == (f"roadmaps/{name}", "SL9a")
        assert also_at_locator_text(*parsed) == text


@pytest.mark.parametrize("text", [
    "f.md#X", "roadmaps/f.md#X", "a/b/c.md#LS5a", "roadmaps/f.md#A:B", "roadmaps/f.md#x.y_z",
    "roadmaps/rm.md#X", "roadmaps/f.md#" + "A" * 200,
    "roadmaps/with space.md#SP1", "roadmaps/a#b.md#LS5a", "a\\f.md#X",
    "a.md#b.md#X", "a#b#c.md#X", "roadmaps/a\x80b.md#X", "roadmaps/a\x9fb.md#X",
])
def test_parse_also_at_locator_accepts(text):
    rel, row_id = parse_also_at_locator(text)
    assert also_at_locator_text(rel, row_id) == text


@pytest.mark.parametrize("text", [
    "", "#", "f.md", "#X", "f.md#", "f.md#X#Z", "f.md##X", "/f.md#X", "/roadmaps/f.md#X",
    "../f.md#X", "a/../f.md#X", "./f.md#X", "a/./f.md#X", "a//f.md#X", "a/f.md/#X", "f.txt#X",
    "f.MD#X", "f#X", "a:b.md#X", "f.md:12@abc#X", "a b.txt#X", "f.md#X ",
    "a.md#b#X", "a#b#c.md", "a b.md#", "a b.md",
    " f.md#X", "\tf.md#X", " roadmaps/f.md#X", "a\tb.md#X", "a\x01b.md#X", "a\x7fb.md#X",
    "f.md#X\n", "f.md#rm-X", "f.md#RM-X", "f.md#Rm-X", "f.md#-X", "f.md#X Y",
    "f.md#" + "A" * 201, "f.md#X/Y", "roadmaps/f.md:12@abc1234",
])
def test_parse_also_at_locator_refuses(text):
    assert parse_also_at_locator(text) is None


ACCEPTED_RELS = [
    "f.md", "roadmaps/f.md", "roadmaps/with space.md", "roadmaps/a#b.md", "roadmaps/back\\slash.md",
    "roadmaps/sub dir/two  spaces.md", "a.md#b.md", "a#b#c.md", "roadmaps/a\x80b.md",
]


@pytest.mark.parametrize("rel", ACCEPTED_RELS)
def test_every_accepted_path_is_one_the_export_reader_reads_back(rel):
    """Writer and reader agree: a locator the parser accepts is a valid ``also at`` note for the
    export reader (``ledger export-item --ticket``), which refuses unstripped or control text."""
    from ledger.export import also_at_note_locator

    text = also_at_locator_text(rel, "LS5a")
    assert parse_also_at_locator(text) == (rel, "LS5a")
    assert also_at_note_locator(f"also at {text}") == text


def test_parser_and_export_reader_agree_on_every_control_code_point():
    """For every control code point (C0, DEL, C1) and the space, placed inside the path, the parser
    accepts exactly when the export reader's note check does: below 32 and DEL are refused, C1
    controls are read."""
    from ledger.export import also_at_note_locator

    for code in (*range(0x21), *range(0x7F, 0xA0)):
        text = f"roadmaps/a{chr(code)}b.md#LS5a"
        parsed = parse_also_at_locator(text) is not None
        read = also_at_note_locator(f"also at {text}") is not None
        assert parsed == read, (hex(code), parsed, read)
        assert parsed == (code >= 32 and code != 127), hex(code)


def test_parse_also_at_locator_refuses_non_text():
    assert parse_also_at_locator(None) is None  # type: ignore[arg-type]


# --- the shared parser's optional settings --------------------------------------


def _parser_with(tmp_path: Path, settings: str | None):
    """The shared parser loaded from a folder holding only it and ``settings``."""
    folder = tmp_path / "parser"
    folder.mkdir()
    (folder / PARSER.name).write_bytes(PARSER.read_bytes())
    if settings is not None:
        (folder / "roadmap-parser.json").write_text(settings, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("roadmap_parser_copy", folder / PARSER.name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_parser_without_settings_knows_no_home_and_no_repository(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", "/srv/reader")
    parser = _parser_with(tmp_path, None)
    assert parser.infer_repo("work in ~/group/project/ today") == "~/group/project"
    assert parser.infer_repo("work in /srv/work/project on sample-app") == "unspecified"
    table = "| Item | Who |\n| --- | --- |\n| Fix ~/project | AI-able |\n"
    [ticket], ambiguous = parser.parse_table_tickets(table, "a.md")
    assert (ticket["target_repo"], ambiguous) == ("/srv/reader/project", [])


def test_the_parser_reads_its_home_and_repository_names_in_order(tmp_path):
    parser = _parser_with(tmp_path, json.dumps(
        {"home": "/srv/work", "known_repos": ["sample-app", "sample"]}))
    assert parser.infer_repo("work in /srv/work/group/project now") == "/srv/work/group/project"
    assert parser.infer_repo("work in ~/project now") == "/srv/work/project"
    assert parser.infer_repo("the Sample and the Sample-App") == "sample-app"
    assert parser.infer_repo("the samples") == "unspecified"


@pytest.mark.parametrize("settings, reason", [
    ("{", "are not JSON"),
    ('{"home": "/srv/work"}', "need exactly home and known_repos"),
    ('{"home": "work", "known_repos": []}', "home is not an absolute folder"),
    ('{"home": "/srv/work", "known_repos": "sample"}', "known_repos is not a list of names"),
], ids=["not-json", "missing-key", "relative-home", "names-not-a-list"])
def test_the_parser_refuses_settings_it_cannot_read(tmp_path, settings, reason):
    with pytest.raises(ValueError, match=reason):
        _parser_with(tmp_path, settings)
