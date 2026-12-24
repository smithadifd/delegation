"""The markdown import refuses a ledger written by a newer schema.

``ledger import`` reads an existing ledger with its own read-only
connections, not through ``open_ledger``, so it checks the recorded schema
versions itself: it refuses any version the ledger does not package before it
plans or writes anything, and each read keeps the snapshot its version check
passed on. Every database here is built by the ledger's own writer under
tmp_path and closed.
"""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ledger import open_ledger  # noqa: E402
from ledger.store import LedgerError, load_migrations  # noqa: E402
from ledger.verbs import EXIT_REFUSED, Context  # noqa: E402
from ledger_import import import_cli as import_verb  # noqa: E402

HIGHEST = max(m.version for m in load_migrations())
NEWER = HIGHEST + 1
IMPORT_ASKS = Path(__file__).resolve().parent / "fixtures" / "ledger_import" / "importer" / "asks.md"


def _versions(db: Path) -> list[tuple[int, str]]:
    conn = sqlite3.connect(db)
    try:
        return list(conn.execute("SELECT version, name FROM schema_version ORDER BY version"))
    finally:
        conn.close()


def _add_version(db: Path, version: int) -> None:
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "INSERT INTO schema_version (version, name) VALUES (?, ?)",
            (version, f"{version:04d}_from_a_newer_checkout.sql"),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def current(tmp_path: Path) -> Path:
    """A closed, fully migrated database with one event and no side files."""
    db = tmp_path / "ledger" / "home.db"
    lg = open_ledger(db)
    lg.append(kind="item.created", item_id="T1", payload={"type": "ticket", "title": "one"},
              idempotency_key="k-T1", harness="fixture")
    lg.close()
    return db


@pytest.fixture
def newer(current: Path) -> Path:
    """The same database after a newer checkout recorded version HIGHEST + 1."""
    _add_version(current, NEWER)
    return current


def _assert_names_both(message: str, unknown: int, highest: int) -> None:
    assert f"{unknown:04d}" in message
    assert f"highest packaged version is {highest:04d}" in message
    assert "update the checkout" in message


def _sha256(db: Path) -> str:
    return hashlib.sha256(db.read_bytes()).hexdigest()


def _journal_header(db: Path) -> bytes:
    """File-format header bytes 18-19: 1,1 for a rollback journal, 2,2 for WAL."""
    return db.read_bytes()[18:20]


def _spec(n: int) -> dict:
    return {"kind": "item.created", "item_id": f"T{n}",
            "payload": {"type": "ticket", "title": f"item {n}"},
            "idempotency_key": f"k-T{n}", "harness": "fixture"}


def _event_count(db: Path) -> int:
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    finally:
        conn.close()


def _cli(monkeypatch, argv: list[str]) -> tuple[int, str, str]:
    for key, value in {"LEDGER_HARNESS": "pytest", "LEDGER_AGENT": "tester",
                       "LEDGER_MODEL": "test-model", "LEDGER_SESSION": "sess-1"}.items():
        monkeypatch.setenv(key, value)
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = import_verb.main(argv)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("mode", ["--plan", "--apply"])
def test_import_refuses_a_newer_schema_before_it_writes(
    newer: Path, monkeypatch, mode: str
) -> None:
    before_sha = _sha256(newer)
    before_events = _event_count(newer)

    code, out, err = _cli(
        monkeypatch, ["--json", "--db", str(newer), "import", mode, "--needs-you", str(IMPORT_ASKS)],
    )
    assert code == EXIT_REFUSED, (out, err)
    _assert_names_both(json.loads(out)["error"]["message"], NEWER, HIGHEST)

    assert _sha256(newer) == before_sha
    assert _event_count(newer) == before_events
    assert [v for v, _ in _versions(newer)][-1] == NEWER


@pytest.mark.parametrize("read", ["_existing_items", "_existing_events"])
def test_each_import_plan_read_refuses_a_newer_schema(newer: Path, read: str) -> None:
    ctx = Context(db=str(newer), json_mode=True, actor=None, harness=None,
                  model=None, session=None)
    with pytest.raises(LedgerError) as exc:
        getattr(import_verb, read)(ctx)
    _assert_names_both(str(exc.value), NEWER, HIGHEST)


def test_import_into_only_known_versions_still_applies(current: Path, monkeypatch) -> None:
    before_events = _event_count(current)
    code, out, err = _cli(
        monkeypatch, ["--db", str(current), "import", "--apply", "--needs-you", str(IMPORT_ASKS)],
    )
    assert code == 0, (out, err)
    assert _event_count(current) > before_events


# A newer migration committed between the version check and the read it
# guards. The seam is the verb module's own ``_recorded_versions`` name,
# wrapped here so a second connection commits right after the check returns.
# The ledger is in WAL mode, as the store leaves it, so a reader holding a
# transaction keeps its snapshot while the writer commits.


def _commit_after_version_check(monkeypatch, module, commit) -> list[int]:
    real = module._recorded_versions
    calls: list[int] = []

    def racing(conn: sqlite3.Connection) -> set[int]:
        versions = real(conn)
        calls.append(1)
        if len(calls) == 1:
            commit()
        return versions

    monkeypatch.setattr(module, "_recorded_versions", racing)
    return calls


@pytest.mark.parametrize("read, expected", [
    ("_existing_items", ["T1"]),
    ("_existing_events", ["k-T1"]),
], ids=["_existing_items", "_existing_events"])
def test_each_import_plan_read_keeps_the_snapshot_its_version_check_passed_on(
    current: Path, monkeypatch, read: str, expected: list[str]
) -> None:
    assert _journal_header(current) == b"\x02\x02"
    # The writer holds the database open, so the WAL sidecars exist and the
    # helper opens it mode=ro, not immutable, and could see later commits.
    writer = open_ledger(current)
    try:
        files = {p.name for p in current.parent.iterdir()}
        assert {f"{current.name}-wal", f"{current.name}-shm"} <= files

        def commit() -> None:
            writer.append(**_spec(2))
            _add_version(current, NEWER)

        calls = _commit_after_version_check(monkeypatch, import_verb, commit)
        ctx = Context(db=str(current), json_mode=True, actor=None, harness=None,
                      model=None, session=None)
        seen = getattr(import_verb, read)(ctx)
    finally:
        writer.close()
    assert calls == [1]
    assert sorted(seen) == expected
    assert _event_count(current) == 2
    assert [v for v, _ in _versions(current)][-1] == NEWER
