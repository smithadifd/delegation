"""Selective importer: source shapes, plan writes nothing, idempotent apply."""
from __future__ import annotations

import hashlib
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

# The ledger and this import live in skills/_lib, beside these tests.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger_import.import_cli import main
from ledger_import.importer import (
    PROVENANCE_CLASS,
    apply_plan,
    build_plan,
    pointer_stub,
    source_locator,
    valid_source,
)
from ledger.store import open_ledger
from ledger.verbs import EXIT_USAGE, discover_verbs
from roadmap_import_helpers import PARSER

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ledger_import" / "importer"


def invoke(monkeypatch, argv, *, env=None):
    merged = {
        "LEDGER_OPERATOR": None,
        "LEDGER_HARNESS": "pytest",
        "LEDGER_AGENT": "tester",
        "LEDGER_MODEL": "test-model",
        "LEDGER_SESSION": "sess-1",
    }
    if env:
        merged.update(env)
    for key, value in merged.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


def _copy_fixtures(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "src"
    shutil.copytree(FIXTURES, root)
    return {
        "needs_you": root / "asks.md",
        "memory": root / "memory.md",
        "topics": root / "topics",
        "root": root,
    }


def _plan_argv(db: Path, paths: dict[str, Path], *extra: str) -> list[str]:
    return [
        "--db",
        str(db),
        "import",
        *extra,
        "--needs-you",
        str(paths["needs_you"]),
        "--memory",
        str(paths["memory"]),
        "--topics",
        str(paths["topics"]),
    ]


def _fingerprint(root: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            found[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def test_import_verb_is_added_by_the_import_entry_point_only() -> None:
    from ledger_import.import_cli import VERB

    assert "import" not in discover_verbs()
    assert VERB.name == "import"


def test_plan_covers_each_source_shape(tmp_path: Path, monkeypatch) -> None:
    paths = _copy_fixtures(tmp_path)
    db = tmp_path / "absent.db"
    code, out, err = invoke(monkeypatch, _plan_argv(db, paths, "--plan"))
    assert code == 0, err
    payload_code, payload_out, payload_err = invoke(
        monkeypatch, ["--json", *_plan_argv(db, paths, "--plan")]
    )
    assert payload_code == 0, payload_err
    data = json.loads(payload_out)["data"]
    assert data["wrote"] is False
    assert data["counts"] == {
        "needs_you_held": 2,
        "needs_you_open": 1,
        "standing_election": 2,
        "topic": 1,
    }
    ids = {item["item_id"]: item for item in data["items"]}
    assert "AA1" not in ids
    assert "ZZ1" not in ids
    assert ids["NY-1"]["type"] == "decision"
    assert ids["NY-1"]["origin"] == "needs_you_open"
    assert ids["NY-1"]["extra"] == "key:synthetic-ask-alpha"
    assert ids["ny-synthetic-held-alpha"]["origin"] == "needs_you_held"
    assert ids["NY-2"]["origin"] == "needs_you_held"
    assert "NY-9" not in ids
    assert "ny-synthetic-carried" not in ids
    assert ids["el-synthetic-rule-alpha"]["origin"] == "standing_election"
    assert ids["el-synthetic-rule-beta"]["origin"] == "standing_election"
    assert ids["top-alpha"]["type"] == "topic"
    assert "top-closed" not in ids
    assert "top-TEMPLATE" not in ids
    assert "top-README" not in ids
    for item in data["items"]:
        assert valid_source(item["source"]), item["source"]
    assert "archived-row-must-not-import" not in out
    assert "synthetic-resolved" not in out
    assert "synthetic-carried" not in out


def test_plan_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    paths = _copy_fixtures(tmp_path)
    db = tmp_path / "ledger.db"
    before = _fingerprint(paths["root"])
    mtimes = {p: p.stat().st_mtime_ns for p in paths["root"].rglob("*") if p.is_file()}
    code, _out, err = invoke(monkeypatch, _plan_argv(db, paths, "--plan"))
    assert code == 0, err
    assert not db.exists()
    assert not db.with_suffix(".db-wal").exists()
    assert not db.with_suffix(".db-shm").exists()
    assert list(tmp_path.glob("*.db*")) == []
    assert _fingerprint(paths["root"]) == before
    after = {p: p.stat().st_mtime_ns for p in paths["root"].rglob("*") if p.is_file()}
    assert after == mtimes


def test_apply_provenance_stubs_and_keys(tmp_path: Path, monkeypatch) -> None:
    paths = _copy_fixtures(tmp_path)
    db = tmp_path / "ledger.db"
    code, out, err = invoke(monkeypatch, _plan_argv(db, paths, "--apply"))
    assert code == 0, err
    assert db.exists()
    lg = open_ledger(db, create=False)
    try:
        events = lg.events()
        items = {row["item_id"]: row for row in lg.items()}
    finally:
        lg.close()
    assert events
    for event in events:
        assert event.provenance_class == PROVENANCE_CLASS
        assert event.channel == "imported"
        assert "source" in event.payload
        assert valid_source(event.payload["source"]), event.payload["source"]
        if event.kind == "utterance.captured":
            assert event.provenance_class != "submitted-prompt"
    assert "AA1" not in items
    assert items["NY-1"]["type"] == "decision"
    notes = [e for e in events if e.kind == "item.note"]
    texts = {e.payload["text"] for e in notes}
    assert "key: synthetic-ask-alpha" in texts
    assert "key: synthetic-held-alpha" in texts
    assert "key: synthetic-held-heading" in texts
    assert pointer_stub("NY-1") in out
    assert pointer_stub("top-alpha") in out


def test_apply_is_idempotent(tmp_path: Path, monkeypatch) -> None:
    paths = _copy_fixtures(tmp_path)
    db = tmp_path / "ledger.db"
    first = invoke(monkeypatch, ["--json", *_plan_argv(db, paths, "--apply")])
    assert first[0] == 0, first[2]
    data1 = json.loads(first[1])["data"]
    assert data1["appended"] > 0
    assert data1["existing"] == 0
    assert data1["skipped_existing"] == []
    n1 = len(data1["event_ids"])
    second = invoke(monkeypatch, ["--json", *_plan_argv(db, paths, "--apply")])
    assert second[0] == 0, second[2]
    data2 = json.loads(second[1])["data"]
    # Items already in the ledger are now skipped at plan time, so the
    # second run appends nothing and records each item as skipped-existing.
    assert data2["appended"] == 0
    assert data2["existing"] == 0
    assert data2["event_ids"] == []
    assert len(data2["skipped_existing"]) == len(data1["items"])
    assert {item["item_id"] for item in data2["skipped_existing"]} == {
        item["item_id"] for item in data1["items"]
    }
    lg = open_ledger(db, create=False)
    try:
        assert len(lg.events()) == n1
    finally:
        lg.close()


def test_plan_and_apply_are_mutually_exclusive(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "ledger.db"
    code, _out, err = invoke(monkeypatch, ["--db", str(db), "import"])
    assert code == EXIT_USAGE
    assert "plan" in err.lower() or "apply" in err.lower()
    code, _out, err = invoke(
        monkeypatch, ["--db", str(db), "import", "--plan", "--apply"]
    )
    assert code == EXIT_USAGE


def test_library_apply_skips_history(tmp_path: Path) -> None:
    paths = _copy_fixtures(tmp_path)
    plan = build_plan(
        needs_you=paths["needs_you"],
        memory=paths["memory"],
        topics=paths["topics"],
    )
    origins = {item.origin for item in plan.items}
    assert origins == {
        "needs_you_open",
        "needs_you_held",
        "standing_election",
        "topic",
    }
    assert all(valid_source(item.source) for item in plan.items)
    db = tmp_path / "lib.db"
    lg = open_ledger(db)
    try:
        result = apply_plan(
            lg,
            plan,
            {"actor": "tester", "harness": "pytest", "model": None, "session": None},
        )
        assert result.appended == sum(len(item.events) for item in plan.items)
        again = apply_plan(
            lg,
            plan,
            {"actor": "tester", "harness": "pytest", "model": None, "session": None},
        )
        assert again.appended == 0
        assert again.existing == result.appended
    finally:
        lg.close()


def test_plan_runs_without_ledger_harness(tmp_path: Path, monkeypatch) -> None:
    paths = _copy_fixtures(tmp_path)
    db = tmp_path / "absent.db"
    code, out, err = invoke(
        monkeypatch,
        _plan_argv(db, paths, "--plan"),
        env={"LEDGER_HARNESS": None},
    )
    assert code == 0, err
    assert "NY-1" in out
    assert "import plan" in out
    assert not db.exists()


def test_apply_requires_ledger_harness(tmp_path: Path, monkeypatch) -> None:
    paths = _copy_fixtures(tmp_path)
    db = tmp_path / "absent.db"
    code, _out, err = invoke(
        monkeypatch,
        _plan_argv(db, paths, "--apply"),
        env={"LEDGER_HARNESS": None},
    )
    assert code == 3
    assert "LEDGER_HARNESS is required for writes" in err
    assert not db.exists()


def test_source_locator_is_exact_for_each_source_shape(
    tmp_path: Path, monkeypatch
) -> None:
    paths = _copy_fixtures(tmp_path)
    db = tmp_path / "absent.db"
    code, out, err = invoke(monkeypatch, _plan_argv(db, paths, "--plan"))
    assert code == 0, err
    import re
    locator_re = re.compile(r"^[^\t:]+:[1-9][0-9]*@[0-9a-fA-F]+(?:\+dirty)?$")
    rows = [line for line in out.splitlines() if line.count("\t") >= 4 and "@" in line]
    parsed: dict[str, tuple[str, str, str]] = {}
    for line in rows:
        parts = line.split("\t")
        # format: origin \t item_id \t item_type \t title \t source [ \t extra ]
        assert len(parts) >= 5, line
        item_id, source_field = parts[1], parts[4]
        assert locator_re.match(source_field), f"locator does not parse: {source_field!r}"
        parsed[item_id] = _split_locator(source_field)
    expected = {
        "NY-1": ("asks.md", "13"),
        "NY-2": ("asks.md", "24"),
        "ny-synthetic-held-alpha": ("asks.md", "23"),
        "el-synthetic-rule-alpha": ("memory.md", "3"),
        "el-synthetic-rule-beta": ("memory.md", "5"),
        "top-alpha": ("alpha.md", "1"),
    }
    for item_id, (rel, lineno) in expected.items():
        assert item_id in parsed, f"{item_id!r} missing from plan"
        got_rel, got_line, got_sha = parsed[item_id]
        assert got_rel == rel, (item_id, got_rel, rel)
        assert got_line == lineno, (item_id, got_line, lineno)
        assert got_sha, (item_id, got_sha)
        assert "+dirty" not in got_sha, (item_id, got_sha)


def test_dirty_file_locator_is_marked_dirty(tmp_path: Path) -> None:
    # Init a real git repo so the importer uses git sha and dirty detection.
    repo = tmp_path / "repo"
    repo.mkdir()
    fixtures = Path(__file__).resolve().parent.joinpath("fixtures", "ledger_import", "importer")
    (repo / "asks.md").write_text((fixtures / "asks.md").read_text())
    (repo / "memory.md").write_text((fixtures / "memory.md").read_text())
    (repo / "topics").mkdir()
    for name in ("alpha.md", "closed.md", "README.md", "TEMPLATE.md"):
        (repo / "topics" / name).write_text((fixtures / "topics" / name).read_text())
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "init"],
        check=True,
    )
    plan = build_plan(
        needs_you=repo / "asks.md",
        memory=repo / "memory.md",
        topics=repo / "topics",
    )
    clean = {item.item_id: item.source for item in plan.items}
    assert all("+dirty" not in v for v in clean.values()), clean
    # Now dirty the working tree by prepending one line.
    target = repo / "asks.md"
    target.write_text("dirty-edit-line\n" + target.read_text())
    plan_dirty = build_plan(
        needs_you=repo / "asks.md",
        memory=repo / "memory.md",
        topics=repo / "topics",
    )
    # The committed ask still re-anchors to its original line.
    ask = next(item for item in plan_dirty.items if item.item_id == "NY-1")
    rel, lineno, sha = _split_locator(ask.source)
    assert rel == "asks.md"
    assert lineno == "13"
    assert not sha.endswith("+dirty"), ask.source
    # A new held entry has no counterpart in the committed blob.
    extra = "\n- **New held** — Uncommitted ask · key: synthetic-new-held\n"
    target.write_text(target.read_text().replace("## Carried, informational", extra + "\n## Carried, informational"))
    plan3 = build_plan(
        needs_you=repo / "asks.md",
        memory=repo / "memory.md",
        topics=repo / "topics",
    )
    uncommitted = next(item for item in plan3.items if item.item_id == "ny-synthetic-new-held")
    assert uncommitted.source.endswith("+dirty"), uncommitted.source
    assert valid_source(uncommitted.source), uncommitted.source
    ask_after = next(item for item in plan3.items if item.item_id == "NY-1")
    rel, lineno, sha = _split_locator(ask_after.source)
    assert rel == "asks.md"
    assert lineno == "13"
    assert not sha.endswith("+dirty"), ask_after.source


def _split_locator(source: str) -> tuple[str, str, str]:
    rel, _, after = source.partition(":")
    lineno, _, sha = after.partition("@")
    return rel, lineno, sha


def test_provenance_class_is_imported_literal(tmp_path: Path, monkeypatch) -> None:
    paths = _copy_fixtures(tmp_path)
    db = tmp_path / "ledger.db"
    code, _out, err = invoke(monkeypatch, _plan_argv(db, paths, "--apply"))
    assert code == 0, err
    lg = open_ledger(db, create=False)
    try:
        events = lg.events()
        assert events, "no events written"
        classes = {event.provenance_class for event in events}
        assert classes == {"imported"}, classes
        # Every imported event is NOT submitted-prompt
        assert "submitted-prompt" not in classes
        for event in events:
            assert event.provenance_class != "submitted-prompt"
    finally:
        lg.close()


def test_pointer_stub_emits_exact_text(tmp_path: Path, monkeypatch) -> None:
    paths = _copy_fixtures(tmp_path)
    db = tmp_path / "ledger.db"
    code, out, err = invoke(monkeypatch, _plan_argv(db, paths, "--apply"))
    assert code == 0, err
    expected_stubs = [
        "moved to ledger: NY-1",
        "moved to ledger: NY-2",
        "moved to ledger: ny-synthetic-held-alpha",
        "moved to ledger: el-synthetic-rule-alpha",
        "moved to ledger: el-synthetic-rule-beta",
        "moved to ledger: top-alpha",
    ]
    for stub in expected_stubs:
        assert stub in out, f"missing stub {stub!r} in {out!r}"


def test_untracked_file_locator_is_marked_untracked(tmp_path: Path) -> None:
    # An untracked file inside a git repo cannot be resolved at HEAD: the
    # importer must mark the locator explicitly rather than naming a commit
    # where the file does not exist.
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    fixtures = Path(__file__).resolve().parent.joinpath("fixtures", "ledger_import", "importer")
    (repo / "asks.md").write_text((fixtures / "asks.md").read_text())
    subprocess.run(["git", "-C", str(repo), "add", "asks.md"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        check=True,
    )
    head_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    # Copy the committed file as an untracked sibling.
    shutil.copy(repo / "asks.md", repo / "asks2.md")
    subprocess.run(
        ["git", "-C", str(repo), "ls-files", "--error-unmatch", "asks2.md"],
        capture_output=True,
        check=False,
    )
    loc = source_locator(repo / "asks2.md", 15)
    assert loc.endswith("@untracked"), loc
    assert valid_source(loc), loc
    # The HEAD sha would name a commit where asks2.md does not exist.
    head_path = subprocess.run(
        ["git", "-C", str(repo), "show", f"{head_sha}:asks2.md"],
        capture_output=True,
        text=True,
    )
    assert head_path.returncode != 0, head_path.stdout
    # Full plan coverage: every item from the untracked file is marked.
    plan = build_plan(needs_you=repo / "asks2.md")
    assert plan.items, "no items collected from untracked file"
    for item in plan.items:
        assert item.source.endswith("@untracked"), (item.item_id, item.source)
        assert valid_source(item.source), item.source


def test_duplicate_line_reanchor_marks_dirty(tmp_path: Path) -> None:
    # When re-anchoring a dirty file's line to the committed blob, a line
    # whose text occurs more than once in the blob must NOT silently pick
    # the first match. The importer must mark the locator as +dirty.
    repo = tmp_path / "repo"
    repo.mkdir()
    committed = (
        "header\n"
        "A\n"
        "B\n"
        "| AA1 | **synthetic-ticket-alpha** (fixture row only). | build | S | src | full |\n"
        "C\n"
        "D\n"
        "E\n"
        "| AA1 | **synthetic-ticket-alpha** (fixture row only). | build | S | src | full |\n"
        "F\n"
    )
    (repo / "queue.md").write_text(committed)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "queue.md"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        check=True,
    )
    # Prepend one line; the second AA1 row now sits at working-tree line 9.
    (repo / "queue.md").write_text("X\n" + committed)
    # Working-tree line 9 carries text that occurs at TWO committed lines
    # (4 and 8). The old code silently picks matches[0]; the fix marks
    # the locator +dirty and leaves the working-tree line number intact.
    loc = source_locator(repo / "queue.md", 9)
    assert loc.endswith("+dirty"), loc
    rel, lineno, sha = _split_locator(loc)
    assert rel == "queue.md"
    assert lineno == "9"
    assert sha.endswith("+dirty"), loc
    assert valid_source(loc), loc


def test_apply_skips_existing_item_ids(tmp_path: Path, monkeypatch) -> None:
    # After `ledger new --id top-alpha`, a follow-up import --apply must NOT
    # create a second item.created for it. The skipped item is reported
    # in both text and JSON output.
    paths = _copy_fixtures(tmp_path)
    db = tmp_path / "ledger.db"
    # Seed the ledger with an item whose id collides with the imported row.
    code, _out, err = invoke(
        monkeypatch,
        [
            "--db",
            str(db),
            "new",
            "--type",
            "topic",
            "--title",
            "manual",
            "--id",
            "top-alpha",
        ],
    )
    assert code == 0, err
    # Apply the plan.
    code, out, err = invoke(monkeypatch, _plan_argv(db, paths, "--apply"))
    assert code == 0, err
    # Text output lists colliding item under # skipped-existing.
    skipped_section = out.split("# skipped-existing", 1)[1].split("# stubs", 1)[0]
    assert "top-alpha" in skipped_section, out
    assert "moved to ledger: top-alpha" not in out, out
    # JSON output mirrors it.
    payload_code, payload_out, payload_err = invoke(
        monkeypatch, ["--json", *_plan_argv(db, paths, "--apply")]
    )
    assert payload_code == 0, payload_err
    data = json.loads(payload_out)["data"]
    skipped_ids = {item["item_id"] for item in data["skipped_existing"]}
    assert "top-alpha" in skipped_ids, data["skipped_existing"]
    assert "top-alpha" not in {item["item_id"] for item in data["items"]}
    # Exactly one item.created for it, from the manual `new`.
    lg = open_ledger(db, create=False)
    try:
        created = [
            e for e in lg.events() if e.item_id == "top-alpha" and e.kind == "item.created"
        ]
        assert len(created) == 1, [e.id for e in created]
        assert created[0].payload.get("title") == "manual"
    finally:
        lg.close()


def test_plan_shows_skipped_existing_when_db_exists(
    tmp_path: Path, monkeypatch
) -> None:
    # When --db points at an existing ledger, --plan lists colliding ids
    # under # skipped-existing and omits them from # counts.
    paths = _copy_fixtures(tmp_path)
    db = tmp_path / "ledger.db"
    code, _out, err = invoke(
        monkeypatch,
        [
            "--db",
            str(db),
            "new",
            "--type",
            "topic",
            "--title",
            "manual",
            "--id",
            "top-alpha",
        ],
    )
    assert code == 0, err
    code, out, err = invoke(monkeypatch, _plan_argv(db, paths, "--plan"))
    assert code == 0, err
    items_section = out.split("# counts", 1)[0]
    counts_section = out.split("# counts", 1)[1].split("# skipped-existing", 1)[0]
    skipped_section = out.split("# skipped-existing", 1)[1]
    # Colliding item must NOT appear in the items section or in # counts.
    assert "top-alpha" not in items_section, items_section
    assert "topic\t" not in counts_section, counts_section
    # Colliding item must appear under # skipped-existing.
    assert any("top-alpha" in line for line in skipped_section.splitlines()[:5]), out
    # JSON plan also reports skipped_existing.
    code, payload_out, err = invoke(
        monkeypatch, ["--json", *_plan_argv(db, paths, "--plan")]
    )
    assert code == 0, err
    data = json.loads(payload_out)["data"]
    skipped_ids = {item["item_id"] for item in data["skipped_existing"]}
    assert "top-alpha" in skipped_ids
    assert "top-alpha" not in {item["item_id"] for item in data["items"]}
    assert "topic" not in data["counts"]


def test_apply_records_actor_fields(tmp_path: Path, monkeypatch) -> None:
    # Every applied event must carry the actor/harness/model/session
    # fields from the environment. Dropping **actor from apply_plan's
    # append call must make this test RED.
    paths = _copy_fixtures(tmp_path)
    db = tmp_path / "ledger.db"
    code, _out, err = invoke(
        monkeypatch,
        _plan_argv(db, paths, "--apply"),
        env={
            "LEDGER_HARNESS": "harness-x",
            "LEDGER_AGENT": "agent-y",
            "LEDGER_MODEL": "model-z",
            "LEDGER_SESSION": "sess-w",
        },
    )
    assert code == 0, err
    lg = open_ledger(db, create=False)
    try:
        events = lg.events()
        assert events
        for event in events:
            assert event.actor == "agent-y", (event.id, event.actor)
            assert event.harness == "harness-x", (event.id, event.harness)
            assert event.model == "model-z", (event.id, event.model)
            assert event.session == "sess-w", (event.id, event.session)
            assert event.channel == "imported"
            assert event.provenance_class == "imported"
    finally:
        lg.close()


def _registered_import(root: Path, db: Path, *args: str) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if not key.startswith("LEDGER_")}
    env.update(HOME=str(db.parent), LEDGER_HARNESS="pytest", LEDGER_AGENT="tester")
    return subprocess.run(
        [sys.executable, str(root / "scripts/ledger"), "--db", str(db), *args],
        cwd=root, env=env, text=True, capture_output=True,
    )


@pytest.mark.parametrize("option", ["--sot", "--retire-queue-rows"])
@pytest.mark.parametrize("populated", [False, True], ids=["absent-db", "populated-db"])
@pytest.mark.parametrize("retained", [False, True], ids=["alone", "with-retained-source"])
def test_retired_options_refuse_before_access(tmp_path, option, populated, retained):
    root = Path(__file__).resolve().parents[3]
    db = tmp_path / "ledger.db"
    if populated:
        with open_ledger(db) as lg:
            lg.append(
                kind="item.created", item_id="AA1",
                idempotency_key="import:old.md:AA1:item.created",
                payload={"type": "ticket", "title": "Old imported row", "status": "open"},
                channel="imported", provenance_class="imported",
            )
    old = tmp_path / "old.md"
    old.write_text('### INITIATIVE — "Synthetic initiative"\n\n'
                   '| # | Gate | State |\n| --- | --- | --- |\n| G1 | Store | open |\n')
    needs = tmp_path / "needs-you.md"
    needs.write_bytes((FIXTURES / "asks.md").read_bytes())
    argv = ["--db", str(db), "import"]
    if option == "--sot":
        argv += ["--plan", option, str(old)]
    else:
        argv += [option]
    if retained:
        argv += ["--needs-you", str(needs)]
    before = _fingerprint(tmp_path)
    # Observe actual file/SQLite access in the registered launcher, not just
    # the parser's result. The eligible imported row catches a revived migration.
    probe = (
        "import os, runpy, sys\n"
        "launcher, old, db, *argv = sys.argv[1:]\n"
        "def audit(event, args):\n"
        "    if event == 'open' and args[0] in (old, db):\n"
        "        print('RETIRED_SOURCE_ACCESS', file=sys.stderr)\n"
        "    if event == 'sqlite3.connect':\n"
        "        print('DATABASE_ACCESS', file=sys.stderr)\n"
        "sys.addaudithook(audit)\n"
        "sys.argv = [launcher, *argv]\n"
        "runpy.run_path(launcher, run_name='__main__')\n"
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith("LEDGER_")}
    env.update(HOME=str(tmp_path), LEDGER_HARNESS="pytest", LEDGER_AGENT="tester")
    result = subprocess.run(
        [sys.executable, "-c", probe, str(root / "scripts/ledger"), str(old), str(db), *argv],
        cwd=root, env=env, capture_output=True, text=True,
    )
    assert result.returncode == EXIT_USAGE, (result.stdout, result.stderr)
    assert f"unrecognized arguments: {option}" in result.stderr, result.stderr
    assert "RETIRED_SOURCE_ACCESS" not in result.stderr, result.stderr
    assert "DATABASE_ACCESS" not in result.stderr, result.stderr
    assert _fingerprint(tmp_path) == before


def test_registered_roadmap_plan_apply_preserves_spec_and_dependency(tmp_path):
    root = Path(__file__).resolve().parents[3]
    source = tmp_path / "roadmaps"
    source.mkdir()
    path = source / "synthetic.md"
    path.write_text(
        "### Ticket: SG1 — Gate\n- AI-able: yes\n- Prompt: Build gate\n\n"
        "### Ticket: ST1 — Exact retained title\n- AI-able: yes\n- Size: M\n- Merge class: MC-2\n"
        "- Prompt: Preserve this exact prompt.\n- Test: Run the synthetic proof.\n"
        "- Depends on: SG1\n"
    )
    db = tmp_path / "ledger.db"
    before = _fingerprint(tmp_path)
    planned = _registered_import(root, db, "--json", "import", "--plan", "--roadmaps", str(source))
    assert planned.returncode == 0, planned.stderr
    data = json.loads(planned.stdout)["data"]
    assert {item["item_id"]: item["title"] for item in data["items"]} == {
        "SG1": "Gate", "ST1": "Exact retained title",
    }
    spec = next(row for row in data["specs"] if row["item_id"] == "ST1")
    assert spec["action"] == "write"
    assert data["depends"] == [{
        "item_id": "ST1", "gate": "SG1", "action": "link",
        "key": "import:depends:SG1:blocks:ST1",
    }]
    assert _fingerprint(tmp_path) == before, "--plan changed source files or created a database"
    for _ in range(2):
        applied = _registered_import(root, db, "import", "--apply", "--roadmaps", str(source))
        assert applied.returncode == 0, applied.stderr
    with open_ledger(db, create=False) as lg:
        specs = lg.events(item_id="ST1", kind="item.spec")
        assert len(specs) == 1
        assert {key: specs[0].payload[key] for key in (
            "title", "body_md", "acceptance", "size", "merge_class",
        )} == {
            "title": "Exact retained title", "body_md": "Preserve this exact prompt.",
            "acceptance": "Run the synthetic proof.", "size": "M", "merge_class": "MC-2",
        }
        links = lg.events(item_id="SG1", kind="item.linked")
        assert [event.payload for event in links] == [{
            "rel": "blocks", "target": "ST1", "source": "synthetic.md#ST1",
        }]


def test_close_election_formatted_question_matches_once(tmp_path):
    root = Path(__file__).resolve().parents[3]
    helpers = runpy.run_path(str(
        root / "skills/session-handoff/tests/test_needs_you_ledger_dual_write.py"
    ))
    path, db = tmp_path / "needs-you.md", tmp_path / "ledger.db"
    path.write_text("## Open asks\n" + helpers["PICK"] + "## Resolved\n")
    with open_ledger(db) as lg:
        quote = lg.append(kind="utterance.captured", payload={"text": "Choose B"},
                          idempotency_key="synthetic-quote")
    election = json.loads(helpers["election"](quote.id))
    election["question"] = " **Pick**  a hosting tier? "
    first = helpers["run_sync"](path, db, "--election", json.dumps(election))
    assert first.returncode == 0, first.stderr
    recorded = helpers["events"](db)
    ask = next(event for event in recorded if event.kind == "decision.asked")
    answers = [event for event in recorded if event.kind == "decision.elected"]
    assert len(answers) == 1
    assert answers[0].payload["asked_event_id"] == ask.id
    retry = helpers["run_sync"](path, db, "--election", json.dumps(election))
    assert retry.returncode == 0, retry.stderr
    assert [event.id for event in helpers["events"](db)] == [event.id for event in recorded]


def test_retained_import_and_consumers_without_sot_rows(tmp_path):
    root = Path(__file__).resolve().parents[3]
    scratch = tmp_path / "toolkit"
    shutil.copytree(
        root, scratch,
        ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", "sot_rows.py"),
    )
    assert not (scratch / "skills/_lib/sot_rows.py").exists()
    source = tmp_path / "needs-you.md"
    source.write_bytes((FIXTURES / "asks.md").read_bytes())
    db = tmp_path / "ledger.db"
    result = _registered_import(
        scratch, db, "--json", "import", "--plan", "--needs-you", str(source),
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)["data"]
    assert {item["item_id"] for item in data["items"]} == {
        "NY-1", "NY-2", "ny-synthetic-held-alpha",
    }
    assert not db.exists()
    env = os.environ.copy()
    env.update(HOME=str(tmp_path), PYTHONPATH=str(scratch / "skills/_lib"))
    checked = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "scripts.ci.pytest_timeout_cap", "-q",
         "--timeout=60",
         "skills/_lib/tests/test_importer.py::test_close_election_formatted_question_matches_once",
         "skills/_lib/tests/test_import_source_locator.py"],
        cwd=scratch, env=env, text=True, capture_output=True, timeout=90,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


# --- IMPORT-DONE-STATUS1: a ticket whose last Status line says DONE ---------------


def _status_roadmap(tmp_path: Path, status_lines: str) -> Path:
    """A roadmap dir with one open-shaped ticket block, ``ST1``, whose body
    carries ``status_lines`` after the usual fields."""
    root = tmp_path / "status-roadmaps"
    root.mkdir()
    (root / "status.md").write_text(
        "# Status roadmap\n\n"
        "### Ticket: [x] ST1 \u2014 Status line ticket\n"
        "- Target repo: claude-toolkit\n"
        "- Size: S\n"
        "- AI-able: yes\n"
        "- Prompt: Do the thing.\n"
        f"{status_lines}"
    )
    return root


def _planned_ids(tmp_path: Path, status_lines: str) -> set[str]:
    root = _status_roadmap(tmp_path, status_lines)
    plan = build_plan(roadmaps=root, roadmap_parser_path=PARSER)
    return {item.item_id for item in plan.items}


@pytest.mark.parametrize(
    "status_lines",
    [
        "- Status: DONE (claude-toolkit #1)\n",
        "- **Status:** DONE (claude-toolkit #1)\n",
        "- **Status 2026-10-24:** DONE (claude-toolkit #1)\n",
        "- **Status 2026-10-24 14:05Z:** COMPLETED (claude-toolkit #1)\n",
        "* Status: COMPLETE\n",
        "- Status: **DONE** in claude-toolkit\n",
    ],
)
def test_status_line_done_ticket_is_not_imported_open(
    tmp_path: Path, status_lines: str
) -> None:
    assert _planned_ids(tmp_path, status_lines) == set()


def test_ticket_without_a_status_line_still_imports_open(tmp_path: Path) -> None:
    assert _planned_ids(tmp_path, "") == {"ST1"}


def test_a_later_open_status_line_wins_over_an_earlier_done_one(
    tmp_path: Path
) -> None:
    lines = "- Status: DONE (first attempt)\n- Status: OPEN (reopened)\n"
    assert _planned_ids(tmp_path, lines) == {"ST1"}


def test_a_later_done_status_line_wins_over_an_earlier_open_one(
    tmp_path: Path
) -> None:
    lines = "- Status: OPEN\n- **Status 2026-10-24:** DONE (shipped)\n"
    assert _planned_ids(tmp_path, lines) == set()


def test_a_fenced_done_status_line_does_not_close_the_ticket(
    tmp_path: Path
) -> None:
    lines = "```\n- Status: DONE\n```\n"
    assert _planned_ids(tmp_path, lines) == {"ST1"}


@pytest.mark.parametrize(
    "status_lines",
    [
        "Status: DONE\n",
        "  - Status: DONE\n",
        "- status: DONE\n",
        "- Status: done\n",
        "- Status: Done\n",
        "- Status note: DONE\n",
        "- **Status (2026-10-24):** DONE\n",
        "- Status 2026-10-24: DONE\n",
        "- **Status 2026-10-24 later:** DONE\n",
        "- Status: NOT DONE\n",
        "- Status: DONEISH\n",
        "- Status:\n",
        "- Status: OPEN\n",
    ],
)
def test_a_line_outside_the_status_grammar_does_not_close_the_ticket(
    tmp_path: Path, status_lines: str
) -> None:
    assert _planned_ids(tmp_path, status_lines) == {"ST1"}


# --- IMPORT-DONE-STATUS2: zones, partly done, one completion word list -------------


@pytest.mark.parametrize(
    "status_lines",
    [
        pytest.param("- **Status 2026-10-24 11:53 EDT:** **DONE.**\n", id="EDT"),
        pytest.param("- **Status 2026-01-10 09:15 EST:** DONE (claude-toolkit #1)\n", id="EST"),
        pytest.param("- **Status 2026-10-24 11:53 ET:** DONE\n", id="ET"),
        pytest.param("- **Status 2026-10-24 10:53 CDT:** DONE\n", id="CDT"),
        pytest.param("- **Status 2026-01-10 10:53 CST:** DONE\n", id="CST"),
        pytest.param("- **Status 2026-10-24 10:53 CT:** DONE\n", id="CT"),
        pytest.param("- **Status 2026-10-24 08:53 PDT:** DONE\n", id="PDT"),
        pytest.param("- **Status 2026-01-10 08:53 PST:** DONE\n", id="PST"),
        pytest.param("- **Status 2026-10-24 08:53 PT:** DONE\n", id="PT"),
        pytest.param("- **Status 2026-10-24 11:53EDT:** DONE\n", id="EDT-no-space"),
        pytest.param("- **Status 2026-10-24 11:53:07 EDT:** DONE\n", id="EDT-seconds"),
        pytest.param("- **Status 11:53 EDT:** DONE\n", id="time-only-EDT"),
        pytest.param("- **Status 2026-10-24 11:53 -04:00:** DONE\n", id="offset-colon"),
        pytest.param("- **Status 2026-10-24 11:53-0400:** DONE\n", id="offset-no-space"),
        pytest.param("- **Status 2026-10-24T15:53+05:30:** DONE\n", id="offset-T"),
        pytest.param("- **Status 2026-10-24 11:53 +0530:** DONE\n", id="offset-hhmm"),
        pytest.param("- **Status 2026-10-24 11:53 +14:00:** DONE\n", id="offset-max-hours"),
        pytest.param("- **Status 2026-10-24 11:53 -0959:** DONE\n", id="offset-max-minutes"),
        pytest.param("- **Status 2026-10-24 11:53 +05:30:** DONE\n", id="offset-half-hour"),
    ],
)
def test_a_dated_status_line_with_a_local_zone_or_offset_closes_the_ticket(
    tmp_path: Path, status_lines: str
) -> None:
    assert _planned_ids(tmp_path, status_lines) == set()


@pytest.mark.parametrize(
    "status_lines",
    [
        pytest.param("- **Status 2026-10-24 11:53 edt:** DONE\n", id="lowercase-zone"),
        pytest.param("- **Status 2026-10-24 11:53 EDTX:** DONE\n", id="longer-zone"),
        pytest.param("- **Status 2026-10-24 11:53 GMT:** DONE\n", id="zone-not-in-the-list"),
        pytest.param("- **Status 2026-10-24 11:53  EDT:** DONE\n", id="two-spaces"),
        pytest.param("- **Status 2026-10-24 EDT:** DONE\n", id="zone-without-time"),
        pytest.param("- **Status 2026-10-24 11:53 EDT (SK1a):** DONE\n", id="zone-then-words"),
        pytest.param("- **Status 2026-10-24 11:53 +5:00:** DONE\n", id="one-digit-hour"),
        pytest.param("- **Status 2026-10-24 11:53 +05:0:** DONE\n", id="short-minutes"),
        pytest.param("- **Status 2026-10-24 11:53 +053:** DONE\n", id="three-digits"),
        pytest.param("- **Status 2026-10-24 11:53 05:00:** DONE\n", id="unsigned-offset"),
        pytest.param("- **Status 2026-10-24 11:53 EDT +05:00:** DONE\n", id="two-zones"),
        pytest.param("- **Status 2026-10-24 11:53\tEDT:** DONE\n", id="tab-before-zone"),
        pytest.param("- **Status 2026-10-24 11:53 +99:99:** DONE\n", id="offset-hours-99"),
        pytest.param("- **Status 2026-10-24 11:53 +1500:** DONE\n", id="offset-hours-15"),
        pytest.param("- **Status 2026-10-24 11:53 -05:60:** DONE\n", id="offset-minutes-60"),
    ],
)
def test_a_near_miss_of_the_zone_grammar_does_not_close_the_ticket(
    tmp_path: Path, status_lines: str
) -> None:
    assert _planned_ids(tmp_path, status_lines) == {"ST1"}


@pytest.mark.parametrize(
    "status_lines",
    [
        pytest.param("- Status: DONE (part 1); part 2 still open\n", id="still-open"),
        pytest.param("- Status: DONE; remaining: the docs pass\n", id="remaining"),
        pytest.param("- Status: COMPLETE (part 1 of 2), part 2 open\n", id="part-N-open"),
        pytest.param("- **Status 2026-10-24:** DONE, review PENDING\n", id="pending-caps"),
        pytest.param("- Status: **DONE** \u2014 Still Open: the CI half\n", id="mixed-case"),
        pytest.param("- Status: DONE (part 1)\n- Status: DONE (part 1); part 2 remains open\n",
                     id="last-line-partly"),
    ],
)
def test_a_partly_done_status_line_imports_open_and_is_listed_ambiguous(
    tmp_path: Path, status_lines: str
) -> None:
    root = _status_roadmap(tmp_path, status_lines)
    plan = build_plan(roadmaps=root, roadmap_parser_path=PARSER)
    assert {item.item_id for item in plan.items} == {"ST1"}
    partly = [entry for entry in plan.ambiguous
              if entry["reason"].startswith("partly done Status line")]
    assert len(partly) == 1, plan.ambiguous
    assert "ST1" in partly[0]["title"]
    assert "status.md" in partly[0]["source"]


@pytest.mark.parametrize(
    "status_lines",
    [
        pytest.param("- Status: DONE (part 1); part 2 still open\n- Status: DONE (part 2)\n",
                     id="later-done-line-wins"),
        pytest.param("- Status: DONE (claude-toolkit #1); nothing open\n", id="open-not-partly"),
        pytest.param("- Status: pending; DONE later\n", id="partly-word-before-done"),
    ],
)
def test_a_partly_done_word_counts_only_after_the_done_word_of_the_last_line(
    tmp_path: Path, status_lines: str
) -> None:
    root = _status_roadmap(tmp_path, status_lines)
    plan = build_plan(roadmaps=root, roadmap_parser_path=PARSER)
    assert not [entry for entry in plan.ambiguous
                if entry["reason"].startswith("partly done Status line")], plan.ambiguous
    closed = status_lines.endswith("(part 2)\n") or "nothing open" in status_lines
    assert {item.item_id for item in plan.items} == (set() if closed else {"ST1"})


@pytest.mark.parametrize("word", ["DONE", "COMPLETE", "COMPLETED", "ARCHIVED"])
def test_every_completion_word_closes_a_status_line(tmp_path: Path, word: str) -> None:
    assert _planned_ids(tmp_path, f"- Status: {word}\n") == set()


def test_an_archived_dated_status_line_closes_the_ticket(tmp_path: Path) -> None:
    lines = "- **Status 2026-10-24 11:53 EDT:** ARCHIVED (superseded by ST2)\n"
    assert _planned_ids(tmp_path, lines) == set()
