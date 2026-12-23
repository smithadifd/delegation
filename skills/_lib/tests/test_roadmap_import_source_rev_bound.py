"""A roadmap import writes a spec ``source_rev`` that fits the ledger's bound.

IMP-C-H2: the full row locator ``<rel>:<line>@<marker>`` grows with the
roadmap's path, and the ledger bounds a spec's ``source_rev`` at 300
characters. A locator that fits is written exactly as before. One that does
not is written in the compact form ``:<line>@<marker>`` (the path dropped; the
spec's ``source`` ``<rel>#<ID>`` carries it) and a form that cannot fit is
refused by name at plan time, before any event for the row is written.

IMP-C-N1: a roadmap file is read once. The spec text, the working digest and
the clean-commit check all come from those bytes.
"""
from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

import pytest

# The ledger and this import live in skills/_lib, beside these tests.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger.store import open_ledger
from ledger_import import importer
from ledger_import.importer import (
    SPEC_SOURCE_REV_MAX,
    _spec_source_rev,
    apply_plan,
    build_plan,
    expand_spec_source_rev,
)
from roadmap_import_helpers import PARSER
from test_roadmap_import_spec import FIXTURE, _edit, _events, _git, _import

ACTOR = {"actor": "tester", "harness": "pytest", "model": None, "session": None}
TICKET = "### Ticket: C1 — t\n- AI-able: yes\n- Prompt: p\n"


def _deep(tmp_path: Path, rel_len: int) -> tuple[Path, Path, str]:
    """``(repo, roadmaps dir, rel)`` where ``rel`` is the repo-relative path of
    ``specs.md`` and exactly ``rel_len`` characters long."""
    repo = tmp_path / "repo"
    # Directory names stay under the filesystem's 255-character component limit.
    budget = rel_len - len("/specs.md")
    parts: list[str] = []
    while budget > 200:
        parts.append("a" * 100)
        budget -= 101
    assert budget > 0
    parts.append("b" * budget)
    source = repo.joinpath(*parts)
    shutil.copytree(FIXTURE, source)
    rel = "/".join((*parts, "specs.md"))
    assert len(rel) == rel_len
    return repo, source, rel


def _commit_all(repo: Path) -> str:
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return _git(repo, "rev-parse", "HEAD")


def _spec(db: Path, item_id: str = "SP1"):
    [spec] = _events(db, item_id, "item.spec")
    return spec.payload


# --- (a) a path long enough to pass the bound imports, in the compact form ---------

def test_clean_file_at_a_400_character_path_imports_with_the_compact_source_rev(tmp_path):
    repo, source, rel = _deep(tmp_path, 400)
    head = _commit_all(repo)
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    payload = _spec(db)
    assert payload["source"] == f"{rel}#SP1"
    assert payload["source_rev"] == f":3@{head}", payload["source_rev"]
    assert len(payload["source_rev"]) <= SPEC_SOURCE_REV_MAX
    assert len(f"{rel}:3@{head}") > SPEC_SOURCE_REV_MAX, "the full locator fit: not a long-path case"
    # Reversible: the path comes back from the spec's source.
    assert expand_spec_source_rev(payload["source_rev"], payload["source"]) == f"{rel}:3@{head}"


def test_dirty_tracked_file_at_a_400_character_path_imports_with_the_compact_source_rev(tmp_path):
    repo, source, rel = _deep(tmp_path, 400)
    head = _commit_all(repo)
    _edit(source / "specs.md", "row's own fields", "row's dirty fields")
    digest = hashlib.sha256((source / "specs.md").read_bytes()).hexdigest()
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    payload = _spec(db)
    assert payload["source_rev"] == f":3@sha256:{digest}", payload["source_rev"]
    assert head not in payload["source_rev"]
    assert len(payload["source_rev"]) <= SPEC_SOURCE_REV_MAX
    assert expand_spec_source_rev(
        payload["source_rev"], payload["source"]) == f"{rel}:3@sha256:{digest}"


def test_plan_and_apply_agree_on_a_long_path_row(tmp_path):
    repo, source, _rel = _deep(tmp_path, 400)
    _commit_all(repo)
    db = tmp_path / "ledger.db"
    planned = _import(db, source, "--plan")
    assert [row["action"] for row in planned["specs"] if row["item_id"] == "SP1"] == ["write"]
    assert planned["ambiguous"] == []
    applied = _import(db, source, "--apply")
    assert applied["specs_written"] == 2, applied
    assert applied["ambiguous"] == []


# --- (b) a path that fits keeps today's exact source_rev ----------------------------

def test_short_path_keeps_the_full_source_rev_for_clean_dirty_untracked_and_outside_git(tmp_path):
    # Clean tracked.
    repo = tmp_path / "clean"
    source = repo / "roadmaps"
    shutil.copytree(FIXTURE, source)
    head = _commit_all(repo)
    db = tmp_path / "clean.db"
    _import(db, source, "--apply")
    assert _spec(db)["source_rev"] == f"roadmaps/specs.md:3@{head}"
    # Dirty tracked.
    _edit(source / "specs.md", "row's own fields", "row's dirty fields")
    digest = hashlib.sha256((source / "specs.md").read_bytes()).hexdigest()
    db = tmp_path / "dirty.db"
    _import(db, source, "--apply")
    assert _spec(db)["source_rev"] == f"roadmaps/specs.md:3@sha256:{digest}"
    # Untracked inside a repository.
    repo = tmp_path / "untracked"
    source = repo / "roadmaps"
    shutil.copytree(FIXTURE, source)
    (repo / "README").write_text("x\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "README")
    _git(repo, "commit", "-q", "-m", "init")
    db = tmp_path / "untracked.db"
    _import(db, source, "--apply")
    assert _spec(db)["source_rev"] == "roadmaps/specs.md:3@untracked"
    # Outside git.
    source = tmp_path / "outside"
    shutil.copytree(FIXTURE, source)
    digest = hashlib.sha256((source / "specs.md").read_bytes()).hexdigest()
    db = tmp_path / "outside.db"
    _import(db, source, "--apply")
    assert _spec(db)["source_rev"] == f"specs.md:3@{digest}"


@pytest.mark.parametrize(("extra", "compact"), [(0, False), (1, True)])
def test_full_form_is_kept_up_to_exactly_the_bound(tmp_path, extra, compact):
    suffix = ":3@untracked"
    repo, source, rel = _deep(tmp_path, SPEC_SOURCE_REV_MAX - len(suffix) + extra)
    # Untracked: the repository has a commit that does not hold the roadmap.
    (repo / "README").write_text("x\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "README")
    _git(repo, "commit", "-q", "-m", "init")
    assert len(f"{rel}{suffix}") == SPEC_SOURCE_REV_MAX + extra
    db = tmp_path / "ledger.db"
    _import(db, source, "--apply")
    expected = ":3@untracked" if compact else f"{rel}:3@untracked"
    assert _spec(db)["source_rev"] == expected


# --- (c) the digest names the bytes the spec text was read from ---------------------

def _swap_after_read(monkeypatch, name: str, replacement: bytes) -> None:
    """Make the importer's one read of ``name`` return the real bytes, and
    change the file on disk straight after, as another writer would."""
    real = importer._read_bytes

    def read(path: Path) -> bytes:
        data = real(path)
        if path.name == name:
            path.write_bytes(replacement)
        return data

    monkeypatch.setattr(importer, "_read_bytes", read)


def _only_item(roadmaps: Path):
    plan = build_plan(roadmaps=roadmaps, roadmap_parser_path=PARSER)
    [item] = plan.items
    return item


def test_source_rev_of_a_file_outside_git_names_the_bytes_the_spec_came_from(tmp_path, monkeypatch):
    roadmaps = tmp_path / "roadmaps"
    roadmaps.mkdir()
    original = TICKET.encode("utf-8")
    (roadmaps / "f.md").write_bytes(original)
    _swap_after_read(monkeypatch, "f.md", TICKET.replace("Prompt: p", "Prompt: other").encode("utf-8"))
    item = _only_item(roadmaps)
    assert item.spec["body_md"] == "p"
    assert item.spec_source_rev == f"f.md:1@{hashlib.sha256(original).hexdigest()}", item.spec_source_rev


def test_source_rev_of_a_dirty_file_names_the_bytes_the_spec_came_from(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "roadmaps").mkdir(parents=True)
    (repo / "roadmaps" / "f.md").write_bytes(TICKET.encode("utf-8"))
    head = _commit_all(repo)
    dirty = TICKET.replace("Prompt: p", "Prompt: edited").encode("utf-8")
    (repo / "roadmaps" / "f.md").write_bytes(dirty)
    _swap_after_read(monkeypatch, "f.md", TICKET.replace("Prompt: p", "Prompt: later").encode("utf-8"))
    item = _only_item(repo / "roadmaps")
    assert item.spec["body_md"] == "edited"
    assert item.spec_source_rev == f"roadmaps/f.md:1@sha256:{hashlib.sha256(dirty).hexdigest()}"
    assert head not in item.spec_source_rev


def test_clean_claim_comes_from_the_bytes_read_not_a_second_read(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "roadmaps").mkdir(parents=True)
    (repo / "roadmaps" / "f.md").write_bytes(TICKET.encode("utf-8"))
    head = _commit_all(repo)
    # The bytes read equal the commit's; the file then changes on disk, its
    # heading included, so a second look at it would find it dirty and
    # unmatched in HEAD (``+dirty``).
    _swap_after_read(monkeypatch, "f.md", TICKET.replace("\u2014 t\n", "\u2014 renamed\n").encode("utf-8"))
    item = _only_item(repo / "roadmaps")
    assert item.spec["body_md"] == "p"
    assert item.spec_source_rev == f"roadmaps/f.md:1@{head}", item.spec_source_rev
    assert item.source == f"roadmaps/f.md:1@{head}", item.source


def test_each_roadmap_file_is_read_once(tmp_path, monkeypatch):
    # A dirty tracked, an untracked and a clean tracked file: every branch that
    # once looked at the bytes again (digest, clean check, re-anchoring).
    repo = tmp_path / "repo"
    roadmaps = repo / "roadmaps"
    roadmaps.mkdir(parents=True)
    for letter in "AC":
        (roadmaps / f"{letter.lower()}.md").write_text(
            TICKET.replace("C1", f"{letter}1"), encoding="utf-8")
    _commit_all(repo)
    _edit(roadmaps / "a.md", "Prompt: p", "Prompt: edited")
    (roadmaps / "b.md").write_text(TICKET.replace("C1", "B1"), encoding="utf-8")
    reads: dict[str, int] = {}
    real_bytes, real_text = Path.read_bytes, Path.read_text

    def count(path: Path) -> None:
        if path.suffix == ".md":
            reads[path.name] = reads.get(path.name, 0) + 1

    def read_bytes(self, *args, **kwargs):
        count(self)
        return real_bytes(self, *args, **kwargs)

    def read_text(self, *args, **kwargs):
        count(self)
        return real_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(Path, "read_text", read_text)
    plan = build_plan(roadmaps=roadmaps, roadmap_parser_path=PARSER)
    assert sorted(i.item_id for i in plan.items) == ["A1", "B1", "C1"]
    assert reads == {"a.md": 1, "b.md": 1, "c.md": 1}, reads


# --- (d) the named refusal: before any write, plan and apply agree -------------------

def test_no_form_of_a_gigantic_line_number_fits_and_none_is_returned():
    # A real file cannot reach this: the compact form is the line's digits plus
    # about 80 characters, so only a line number of over 200 digits (a file
    # of 10**200 lines) overflows the bound. The guard is pure, so it is
    # exercised directly rather than through a file.
    line = 10 ** 300
    assert _spec_source_rev(f"{'a' * 400}:{line}@untracked", None, line, "0" * 64) is None
    assert _spec_source_rev("a.md:3@untracked", None, 3, "0" * 64) == "a.md:3@untracked"


def test_a_row_whose_source_rev_cannot_fit_is_refused_before_any_event(tmp_path, monkeypatch):
    roadmaps = tmp_path / "roadmaps"
    roadmaps.mkdir()
    (roadmaps / "f.md").write_text(TICKET, encoding="utf-8")
    db = tmp_path / "ledger.db"
    # A bound smaller than any compact form (``:1@<64 hex>`` is 67 characters).
    monkeypatch.setattr(importer, "SPEC_SOURCE_REV_MAX", 20)
    planned = build_plan(roadmaps=roadmaps, roadmap_parser_path=PARSER)
    assert planned.items == [] and planned.skipped_existing == []
    [row] = planned.ambiguous
    assert row["reason"].startswith("source_rev too long: "), row
    assert row["title"] == "t"
    # Apply builds the same plan and writes nothing for the row.
    lg = open_ledger(db)
    try:
        applied = build_plan(roadmaps=roadmaps, roadmap_parser_path=PARSER)
        assert applied.ambiguous == planned.ambiguous
        apply_plan(lg, applied, ACTOR)
        assert list(lg.events()) == [], "a refused row left events behind"
    finally:
        lg.close()


def test_a_refused_row_does_not_stop_the_rest_of_the_file(tmp_path, monkeypatch):
    roadmaps = tmp_path / "roadmaps"
    roadmaps.mkdir()
    # C1 carries a Prompt (a spec); C2 has none (no spec, no source_rev).
    (roadmaps / "f.md").write_text(
        TICKET + "\n### Ticket: C2 — u\n- AI-able: yes\n- Prompt:\n", encoding="utf-8")
    monkeypatch.setattr(importer, "SPEC_SOURCE_REV_MAX", 20)
    plan = build_plan(roadmaps=roadmaps, roadmap_parser_path=PARSER)
    assert [i.item_id for i in plan.items] == ["C2"]
    assert [r["title"] for r in plan.ambiguous] == ["t"]


def test_an_unreadable_roadmap_file_is_refused_by_name_and_others_import(tmp_path):
    roadmaps = tmp_path / "roadmaps"
    roadmaps.mkdir()
    (roadmaps / "bad.md").write_bytes(b"### Ticket: B1 \xff t\n")
    (roadmaps / "good.md").write_text(TICKET, encoding="utf-8")
    plan = build_plan(roadmaps=roadmaps, roadmap_parser_path=PARSER)
    assert [i.item_id for i in plan.items] == ["C1"]
    assert plan.ambiguous == [{
        "title": "bad.md", "reason": "unreadable roadmap file: UnicodeDecodeError",
        "source": "bad.md",
    }]


# --- the compact form and the expander -----------------------------------------------

def test_expand_spec_source_rev_restores_only_the_compact_form():
    source = "docs/roadmaps/x.md#AB-1"
    assert expand_spec_source_rev(":7@abc1234", source) == "docs/roadmaps/x.md:7@abc1234"
    assert expand_spec_source_rev(":7@sha256:" + "a" * 64, source) == (
        "docs/roadmaps/x.md:7@sha256:" + "a" * 64)
    full = "docs/roadmaps/x.md:7@abc1234"
    assert expand_spec_source_rev(full, source) == full


def test_the_bound_is_the_ledgers_own():
    assert SPEC_SOURCE_REV_MAX == 300
