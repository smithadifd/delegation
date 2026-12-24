"""The toolkit's ``scripts/ledger`` command around the shared ledger CLI.

The command adds what the ledger leaves to its caller: the plugin verbs, the
roadmap parser for ``ledger import`` and the search index's fallback root
(``HARNESS_ROOT`` or the ledger config's ``harness_root``). Every ledger and
markdown file here is synthetic and built under tmp_path.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ledger.store import open_ledger  # noqa: E402
from ledger.verbs import EXIT_NOT_FOUND, EXIT_OK  # noqa: E402

LEDGER_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "ledger"

DOCS = {
    "standards/security.md": (
        "# Security\n\nIntro text about care.\n\n"
        "## Secrets\nNever print tokens.\n\n"
        "## Backup posture\nThe ledger uses the online backup API and an hourly export.\n\n"
        "```\n## not a heading inside a fence\n```\n"
    ),
    "standards/routing.md": "# Routing\n\n## Lanes\nBuilders and reviewers take separate lanes.\n",
    "decisions/0034-state-ledger.md": (
        "# 0034 — Agent state architecture: a local SQLite ledger\n\n"
        "## Decision\nOne local SQLite file per system; markdown keeps rationale.\n\n"
        "## Consequences\nThe markdown loop keeps running.\n"
    ),
    "decisions/0005-feed-posture.md": (
        "# 0005 — Feed reader posture\n\n## Context\nThe reader subscribes to Atom feeds.\n"
    ),
    "roadmaps/plan.md": (
        "# Plan\n\n## Notes\nzephyr zephyr zephyr notes\n"
    ),
    "roadmaps/unlinked.md": "# Unlinked\n\n## Body\nnarwhal\n",
}


def _append(lg, kind: str, item_id: str | None, payload: dict, key: str):
    return lg.append(kind=kind, item_id=item_id, payload=payload,
                     idempotency_key=key, harness="fixture")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    base = tmp_path / "harness"
    for rel, text in DOCS.items():
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return base


@pytest.fixture
def db(tmp_path: Path, root: Path, monkeypatch) -> Path:
    monkeypatch.delenv("HARNESS_ROOT", raising=False)
    path = tmp_path / "state" / "home.db"
    with open_ledger(path) as lg:
        _append(lg, "item.created", "T-feed",
                {"type": "ticket", "title": "Fix feed-condenser digest"}, "k1")
        _append(lg, "item.note", "T-feed", {"text": "background in roadmaps/plan.md:3"}, "k2")
        _append(lg, "item.created", "T-zephyr",
                {"type": "ticket", "title": "Zephyr rollout"}, "k3")
        _append(lg, "item.note", "T-zephyr",
                {"text": "a longer note about the rollout schedule and its owners"}, "k4")
        _append(lg, "item.created", "T-done",
                {"type": "ticket", "title": "Unrelated chores", "status": "closed"}, "k5")
        _append(lg, "decision.asked", "T-feed", {
            "question": "Which digest cadence?",
            "options": [{"label": "daily"}, {"label": "weekly"}],
        }, "k6")
        _append(lg, "utterance.captured", None,
                {"text": "the quokka plan is approved", "origin": "person"}, "k7")
        _append(lg, "utterance.captured", None, {"text": "the wombat words"}, "k8")
    (path.parent / "config.json").write_text(
        json.dumps({"search_roots": [str(root)]}), encoding="utf-8")
    return path


def test_entrypoint_script(tmp_path: Path) -> None:
    db = tmp_path / "ledger.db"
    env = os.environ.copy()
    env["LEDGER_HARNESS"] = "pytest"
    env["LEDGER_AGENT"] = "tester"
    env.pop("LEDGER_DB", None)
    created = subprocess.run(
        [
            sys.executable,
            str(LEDGER_SCRIPT),
            "--json",
            "--db",
            str(db),
            "new",
            "--type",
            "ticket",
            "--title",
            "synthetic-entry",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert created.returncode == 0, created.stderr
    payload = json.loads(created.stdout)
    assert payload["ok"] is True
    doctor = subprocess.run(
        [sys.executable, str(LEDGER_SCRIPT), "--json", "--db", str(db), "doctor"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert doctor.returncode == 0, doctor.stderr
    assert json.loads(doctor.stdout)["data"]["schema_version"] == 10


# --- the search index's fallback root ---------------------------------------------


def _script(db: Path, env: dict, *argv: str) -> tuple[int, dict]:
    clean = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    result = subprocess.run(
        [sys.executable, str(LEDGER_SCRIPT), "--json", "--db", str(db), *argv],
        capture_output=True, text=True, check=False,
        env={**clean, "PYTHONDONTWRITEBYTECODE": "1", **env},
        cwd=db.parent,
    )
    assert "Traceback" not in result.stderr, result.stderr
    return result.returncode, json.loads(result.stdout)


def test_ledger_command_defaults_to_the_shared_root_resolver(db, root):
    (db.parent / "config.json").unlink()
    code, body = _script(db, {"HARNESS_ROOT": str(root)}, "index")
    assert code == EXIT_OK, body
    assert body["data"]["roots"] == [str(root.resolve())]
    code, body = _script(db, {"HARNESS_ROOT": str(root)}, "search", "backup posture")
    assert body["data"]["cards"][0]["id"] == "standards/security.md#backup-posture"


def test_ledger_command_with_no_root_indexes_the_ledger_only_and_says_so(db):
    (db.parent / "config.json").unlink()
    code, body = _script(db, {}, "index")
    assert code == EXIT_OK, body
    assert body["data"]["roots"] == []
    assert "HARNESS_ROOT" in body["data"]["note"]


def test_search_roots_win_over_the_fallback_root(db, root, tmp_path):
    other = tmp_path / "other"
    (other / "standards").mkdir(parents=True)
    code, body = _script(db, {"HARNESS_ROOT": str(other)}, "index")
    assert body["data"]["roots"] == [str(root.resolve())]


# --- SL42: an explicit folder override is indexed where it lives ------------------


def _harness_config(db: Path, **settings) -> None:
    (db.parent / "config.json").write_text(json.dumps({"harness_root": settings}))


def test_a_configured_standards_folder_outside_the_root_is_indexed(db, root, tmp_path):
    outside = tmp_path / "elsewhere-standards"
    outside.mkdir()
    (outside / "otters.md").write_text("# Otters\n\n## Holts\nmarmoset habitat\n")
    _harness_config(db, root=str(root), standards=str(outside))
    code, body = _script(db, {}, "index", "--rebuild")
    assert code == EXIT_OK, body
    assert body["data"]["by_type"]["standard"] == 2
    code, body = _script(db, {}, "search", "marmoset habitat")
    assert code == EXIT_OK, body
    card = body["data"]["cards"][0]
    assert card["doc_type"] == "standard"
    assert card["path"] == str((outside / "otters.md").resolve())


def test_a_configured_decisions_folder_outside_the_root_is_indexed(db, root, tmp_path):
    outside = tmp_path / "elsewhere-decisions"
    outside.mkdir()
    (outside / "0001-otters.md").write_text("# 0001 Otters\n\n## Decision\nwombat burrows\n")
    _harness_config(db, root=str(root), decisions=str(outside))
    code, body = _script(db, {}, "index", "--rebuild")
    assert code == EXIT_OK, body
    code, body = _script(db, {}, "search", "wombat burrows")
    assert code == EXIT_OK, body
    assert body["data"]["cards"][0]["doc_type"] == "adr"


def test_a_derived_folder_symlinked_outside_is_still_skipped_via_the_command(
        db, root, tmp_path):
    outside = tmp_path / "outside-standards"
    outside.mkdir()
    (outside / "elsewhere.md").write_text("# Elsewhere\n\n## Part\nplatypus\n")
    (root / "standards").rename(root / "standards-real")
    (root / "standards").symlink_to(outside, target_is_directory=True)
    _harness_config(db, root=str(root))
    code, body = _script(db, {}, "index", "--rebuild")
    assert code == EXIT_OK, body
    assert "standard" not in body["data"]["by_type"]
    code, body = _script(db, {}, "search", "platypus")
    assert code == EXIT_NOT_FOUND, body


def test_a_symlink_out_of_a_configured_folder_is_still_not_indexed(db, root, tmp_path):
    folder = tmp_path / "elsewhere-standards"
    folder.mkdir()
    secret = tmp_path / "secret.md"
    secret.write_text("# Secret\n\n## Part\naxolotl\n")
    (folder / "leak.md").symlink_to(secret)
    _harness_config(db, root=str(root), standards=str(folder))
    code, body = _script(db, {}, "index", "--rebuild")
    assert code == EXIT_OK, body
    code, body = _script(db, {}, "search", "axolotl")
    assert code == EXIT_NOT_FOUND, body
