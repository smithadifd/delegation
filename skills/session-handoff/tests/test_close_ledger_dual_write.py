"""A close dual-writes its session and closed rows to an existing state ledger.

The markdown writes stay exactly as they were; the ledger half runs after
them, fails open, and reports in one stderr line. Every fixture here is
synthetic and every ledger is a temp DB.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "skills" / "_lib"))

from ledger.cli import main as ledger_main  # noqa: E402
from ledger_import.importer import valid_source  # noqa: E402
from ledger.store import open_ledger  # noqa: E402

import close_ledger  # noqa: E402
import delivery  # noqa: E402
import row_state_writeback as writer  # noqa: E402

STAMP = "2026-10-10T12:00:00Z"
HEAD = "0123456789abcdef0123456789abcdef01234567"
MERGE = "abcdef0123456789abcdef0123456789abcdef01"
SESSION = 7


def _block(row: str) -> str:
    return (
        f"**{row}**\ncontract: v3\nINTENT: MECHANICAL\nORIGIN: requested\n"
        f"GOAL: synthetic goal\nOUTCOME: synthetic outcome\nQUESTIONS: none\n"
        f"DECISIONS: none yet\n\n"
    )


SOT_TEXT = (
    "# Synthetic wave\n\n## Queue ZZ\n\n"
    "| # | Item | Who | Size | Source | Constraints / gate |\n"
    "|---|------|-----|------|--------|--------------------|\n"
    "| ZZ1 | **Synthetic** first row | builder | S | fixture | TAG: BAU |\n"
    "| ZZ2 | Synthetic second row | builder | S | fixture | TAG: BAU |\n"
    "| ZZ3 | Synthetic third row | builder | S | fixture | TAG: BAU |\n\n"
    + _block("ZZ1") + _block("ZZ2") + _block("ZZ3")
    + f"## Session #{SESSION}\n\nclosed.\n\n"
    f"{delivery.STAGE2_REGION_START}\n"
    f"{delivery.STAGE2_PENDING_DELIVERY}\n"
    f"{delivery.STAGE2_REGION_END}\n"
)

ROWS = (
    ("ZZ1", "acme/repo#11", ("--merged", MERGE)),
    ("ZZ2", "acme/repo#12", ("--receipt", "PARKED waiting on a synthetic gate")),
    ("ZZ3", "acme/repo#13", ("--draft",)),
)


def _fixture(tmp_path: Path, name: str = "close") -> Path:
    base = tmp_path / name
    (base / "roadmaps").mkdir(parents=True)
    sot = base / "roadmaps" / "wave-current.md"
    sot.write_text(SOT_TEXT, encoding="utf-8")
    (base / "stage1.md").write_text(SOT_TEXT[SOT_TEXT.index(f"## Session #{SESSION}"):], encoding="utf-8")
    return sot


def _new_db(tmp_path: Path, *, seed=True) -> Path:
    db = tmp_path / "ledger.db"
    with open_ledger(db) as lg:
        if seed:
            for ident in ("ZZ1", "ZZ2", "ZZ3"):
                if lg.item(ident) is None:
                    lg.append(kind="item.created", item_id=ident,
                              payload={"type": "ticket", "title": ident, "status": "open"},
                              idempotency_key="seed:" + ident, harness="fixture")
    return db


def _writeback(sot: Path, row: str, pr: str, mode, db: Path | None) -> int:
    argv = ["--row", row, "--pr", pr, "--head", HEAD, *mode, "--stamp", STAMP,
            "--harness", "session-handoff", "--agent", "close-test"]
    if db is not None:
        argv += ["--db", str(db)]
    return writer.main(argv)


def _deliver(sot: Path, db: Path | None):
    return delivery.close(
        stage1_path=sot.parent.parent / "stage1.md",
        report_dir=sot.parent.parent / "reports",
        home=sot.parent.parent / "home",
        wakeup_body="NEEDS-YOU: nothing outstanding\n",
        config={"harness_root": {"delivery": "local"}},
        date="2026-10-10",
        session_n=SESSION,
        ledger_db=db,
    )


def _close(sot: Path, db: Path | None):
    for row, pr, mode in ROWS:
        assert _writeback(sot, row, pr, mode, db) == 0
    return _deliver(sot, db)


def _events(db: Path):
    with open_ledger(db, create=False) as lg:
        return lg.events()


def _ledger_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if line.startswith("ledger ")]


def test_one_close_appends_one_session_closed_and_its_row_events(tmp_path, capsys):
    sot, db = _fixture(tmp_path), _new_db(tmp_path)
    outcome = _close(sot, db)

    recorded = _events(db)
    assert [(e.kind, e.item_id) for e in recorded] == [
        ("item.created", "ZZ1"), ("item.created", "ZZ2"), ("item.created", "ZZ3"),
        ("item.note", "ZZ1"), ("item.state", "ZZ1"),
        ("item.state", "ZZ2"), ("item.note", "ZZ2"), ("item.linked", "ZZ3"),
        ("session.closed", None),
    ]
    states = {e.item_id: e.payload["status"] for e in recorded if e.kind == "item.state"}
    assert states == {"ZZ1": "closed", "ZZ2": "blocked"}
    assert not any(e.kind == "item.linked" and e.item_id == "ZZ1" for e in recorded)
    closed = recorded[-1]
    assert valid_source(closed.payload["source"])
    assert closed.payload["source"].startswith(outcome.ledger_path.name + ":1@")
    assert closed.idempotency_key == f"session-handoff:{outcome.ledger_path.name}:session-{SESSION}:session.closed"
    assert closed.payload["outcome"] == f"Session #{SESSION} closed; delivery: local sent"
    assert outcome.ledger_line == "ledger close dual-write: session.closed appended=1 existing=0"

    lines = _ledger_lines(capsys.readouterr().err)
    assert len(lines) == 3
    assert all(line.startswith("ledger close dual-write:") for line in lines)
    assert sot.read_text(encoding="utf-8") == SOT_TEXT


def test_a_rerun_of_the_close_adds_nothing(tmp_path, capsys):
    sot, db = _fixture(tmp_path), _new_db(tmp_path)
    _close(sot, db)
    first = [(e.id, e.hash) for e in _events(db)]
    markdown = sot.read_bytes()
    capsys.readouterr()

    outcome = _close(sot, db)

    assert [(e.id, e.hash) for e in _events(db)] == first
    assert sot.read_bytes() == markdown
    assert outcome.ledger_line == "ledger close dual-write: session.closed appended=0 existing=1"
    assert len(_ledger_lines(capsys.readouterr().err)) == 3


def test_a_rerun_after_the_sot_moves_still_adds_nothing(tmp_path):
    """The source locator changes when the file changes; the keys do not."""
    sot, db = _fixture(tmp_path), _new_db(tmp_path)
    _close(sot, db)
    first = [e.id for e in _events(db)]
    sot.write_text("Preamble moved every line.\n\n" + sot.read_text(encoding="utf-8"),
                   encoding="utf-8")
    assert _writeback(sot, "ZZ1", "acme/repo#11", ("--merged", MERGE), db) == 0
    assert [e.id for e in _events(db)] == first


def test_a_row_already_in_the_ledger_gets_only_item_state(tmp_path, capsys):
    sot, db = _fixture(tmp_path), _new_db(tmp_path)
    before = len(_events(db))

    assert _writeback(sot, "ZZ1", "acme/repo#11", ("--merged", MERGE), db) == 0

    added = _events(db)[before:]
    assert [(e.kind, e.item_id) for e in added] == [
        ("item.note", "ZZ1"), ("item.state", "ZZ1")
    ]
    assert added[-1].payload == {"status": "closed"}
    assert len(_ledger_lines(capsys.readouterr().err)) == 1


def test_no_ledger_configured_leaves_markdown_unchanged_with_one_skip_line(tmp_path, capsys):
    plain = _fixture(tmp_path, "plain")
    _close(plain, None)
    lines = _ledger_lines(capsys.readouterr().err)
    assert lines == [close_ledger.SKIP_LINE] * len(ROWS)

    with_ledger = _fixture(tmp_path, "ledgered")
    _close(with_ledger, _new_db(tmp_path))
    assert plain.read_bytes() == with_ledger.read_bytes()

    outcome = _deliver(_fixture(tmp_path, "again"), None)
    assert outcome.ledger_line == close_ledger.SKIP_LINE


def test_delivery_cli_prints_exactly_one_skip_line_without_a_ledger(tmp_path, capsys):
    sot = _fixture(tmp_path)
    assert delivery._main([
        "--stage1", str(sot.parent.parent / "stage1.md"), "--report-dir", str(tmp_path / "reports"),
        "--wakeup-body", "NEEDS-YOU: nothing outstanding\n",
        "--config", str(tmp_path / "absent.json"), "--date", "2026-10-10",
        "--home", str(tmp_path / "home"), "--session", str(SESSION),
    ]) == 0
    output = capsys.readouterr()
    assert output.out == "delivery: local sent\n"
    assert output.err == close_ledger.SKIP_LINE + "\n"


def test_ledger_db_from_the_environment_is_used(tmp_path, monkeypatch, capsys):
    sot, db = _fixture(tmp_path), _new_db(tmp_path)
    monkeypatch.setenv("LEDGER_DB", str(db))
    assert _writeback(sot, "ZZ1", "acme/repo#11", ("--merged", MERGE), None) == 0
    assert [e.kind for e in _events(db)][-2:] == ["item.note", "item.state"]


@pytest.mark.parametrize("broken", ["missing", "corrupt"])
def test_a_ledger_error_keeps_the_markdown_write_and_is_reported(tmp_path, capsys, broken):
    sot = _fixture(tmp_path)
    reference = _fixture(tmp_path, "reference")
    _close(reference, None)
    db = tmp_path / "ledger.db"
    if broken == "corrupt":
        db.write_bytes(b"this is not a sqlite database" * 100)
    capsys.readouterr()

    outcome = _close(sot, db)

    assert sot.read_bytes() == reference.read_bytes()
    lines = _ledger_lines(capsys.readouterr().err)
    assert len(lines) == len(ROWS)
    assert lines[0].startswith("ledger close dual-write refused: ")
    assert lines[1].startswith("ledger close dual-write refused: ")
    assert outcome.ledger_line.startswith("ledger close dual-write refused: ")
    if broken == "missing":
        assert "does not exist" in outcome.ledger_line
        assert not db.exists()


@pytest.mark.parametrize("mode", [("--merged", MERGE), ("--receipt", "PARKED by the loop")])
def test_a_loop_managed_row_gets_no_state_and_one_skip_line(tmp_path, capsys, mode):
    """The item loop owns a managed item's state; the close sets none of it."""
    sot, db = _fixture(tmp_path), _new_db(tmp_path)
    _mark_loop_managed(db, "ZZ1")
    before = [e.id for e in _events(db)]

    assert _writeback(sot, "ZZ1", "acme/repo#11", mode, db) == 0
    added = [e for e in _events(db) if e.id not in before]
    assert [e.kind for e in added] == ["item.note"]
    assert "row_item_loop_managed ZZ1 loop-" in capsys.readouterr().err
    assert sot.read_text() == SOT_TEXT


def _mark_loop_managed(db: Path, item_id: str) -> None:
    from ledger import loop

    with open_ledger(db, create=False) as lg:
        lg._append_loop_event(
            loop._LOOP_WRITER_CAPABILITY, kind="loop.managed", payload={},
            item_id=item_id, idempotency_key=f"loop:{item_id}:managed",
            harness="fixture",
        )


def test_dry_run_writes_no_ledger_event(tmp_path, capsys):
    sot, db = _fixture(tmp_path), _new_db(tmp_path)
    before = _events(db)
    argv = ["--row", "ZZ1", "--pr", "acme/repo#11", "--head", HEAD,
            "--merged", MERGE, "--db", str(db), "--dry-run",
            "--harness", "test", "--agent", "test"]
    assert writer.main(argv) == 0
    assert _events(db) == before
    assert _ledger_lines(capsys.readouterr().err) == []


def test_ledger_verify_passes_after_a_close_and_a_rerun(tmp_path, capsys):
    sot, db = _fixture(tmp_path), _new_db(tmp_path)
    _close(sot, db)
    _close(sot, db)
    capsys.readouterr()
    assert ledger_main(["--db", str(db), "verify"]) == 0
    assert capsys.readouterr().out == "ok events=9\n"


@pytest.mark.parametrize(("merged", "draft", "receipt", "status"), [
    (MERGE, False, None, "closed"),
    (None, False, "MERGED 2026-10-10T11:59:00Z as abcdef0 (squash)", "closed"),
    (None, False, "MERGED(squash) as abcdef0", "closed"),
    (None, False, "merged lower-case", "closed"),
    (None, False, "DONE report only", "closed"),
    (None, False, "LANDED a15aab8 (roadmaps/archive.md)", "closed"),
    (None, False, "landed on main 71a5e06 (session-owned, no PR)", "closed"),
    (None, False, "PARKED needs a decision", "blocked"),
    (None, False, "PARKED: needs a decision", "blocked"),
    (None, False, "BLOCKED on a gate", "blocked"),
    (None, False, "HELD by owner", "blocked"),
    (None, False, "HOLD, re-review pending", "blocked"),
    (None, True, None, None),
    (None, False, "OPEN, head approved; merge waits on a job", None),
    (None, False, "PRESENT: already reported", None),
    (None, False, "seen in review", None),
    (None, False, "--", None),
])
def test_row_outcome_maps_to_a_schema_status(merged, draft, receipt, status):
    assert close_ledger.row_status(merged=merged, draft=draft, receipt=receipt) == status


def test_a_merge_with_decisions_owed_records_nothing(tmp_path, capsys):
    """The markdown row is unchanged, so the ledger must not call it closed."""
    sot, db = _fixture(tmp_path), _new_db(tmp_path, seed=False)
    before = sot.read_bytes()
    argv = ["--row", "ZZ1", "--pr", "acme/repo#11", "--head", HEAD,
            "--merged", MERGE, "--decision-return", str(tmp_path / "missing.md"),
            "--db", str(db), "--harness", "test", "--agent", "test"]
    assert writer.main(argv) == 0
    assert sot.read_bytes() == before
    assert _events(db) == []
    err = capsys.readouterr().err
    assert "DECISIONS owed: ZZ1" in err
    assert "decisions receipt" not in err, "an owed decision runs no ledger verb"
    assert _ledger_lines(err) == []


def _reader(tmp_path, monkeypatch):
    """A scratch reviewed-head reader and receipt store the writer's row-item verb runs against.

    Returns the --receipts directory. The reader serves the merged head REVIEWED for acme/repo#11.
    """
    import shutil
    sys.path.insert(0, str(ROOT / "scripts" / "tests"))
    from test_reviewed_head import LogRig, rec, msg, N1
    (tmp_path / "reader").mkdir()
    rig = LogRig(tmp_path / "reader")
    rig.seed(rec(N1, repo="acme/repo", pr=11))
    rig.serve(message=msg(N1))
    for name in ("row-item.sh", "row_item.py", "row_close_key.py", "ledger"):
        shutil.copy2(ROOT / "scripts" / name, rig.scripts / name)
    (rig.tmp / "skills").mkdir()
    (rig.tmp / "skills" / "_lib").symlink_to(ROOT / "skills" / "_lib", target_is_directory=True)
    for name, value in rig.environ().items():
        if name in ("HOME", "PATH", "GH_STATE", "TMPDIR", "TEMP", "TMP", "CLAUDE_CODE_TMPDIR"):
            monkeypatch.setenv(name, str(value))
    monkeypatch.setattr(writer, "ROW_ITEM", rig.scripts / "row-item.sh")
    return rig.scratch / "receipts"


REVIEWED = "1" * 40  # the head test_reviewed_head's reader serves as merged


def _propose(db, value):
    """The reviewed proposal at REVIEWED, as the director's decisions-propose leaves it."""
    with open_ledger(db, create=False) as lg:
        lg.append(kind="item.note", item_id="ZZ1", payload={"text": "DECISIONS: " + value},
                  idempotency_key="row-item:decisions-proposed:ZZ1:" + REVIEWED, harness="fixture")


def test_a_recorded_decision_return_closes_the_row(tmp_path, monkeypatch):
    sot, db = _fixture(tmp_path), _new_db(tmp_path, seed=False)
    receipts = _reader(tmp_path, monkeypatch)
    # The row's item exists (the launch's ensure made it): the DECISIONS receipt needs it.
    with open_ledger(db, create=False) as lg:
        lg.append(kind="item.created", item_id="ZZ1",
                  payload={"type": "ticket", "title": "Seeded earlier", "status": "open"},
                  idempotency_key="seed:ZZ1", harness="fixture")
    value = "D1: chose a synthetic record — reversible — acme/repo#11"
    _propose(db, value)
    returned = tmp_path / "return.md"
    returned.write_text("## Decisions\nD1: chose a synthetic record — reversible\n")
    before = sot.read_bytes()
    argv = ["--row", "ZZ1", "--pr", "acme/repo#11", "--head", REVIEWED,
            "--merged", "123456789abcdef0", "--decision-return", str(returned), "--db", str(db),
            "--harness", "test", "--agent", "seat-a", "--receipts", str(receipts)]
    assert writer.main(argv) == 0
    # The markdown row is no longer written; the ledger alone holds the decision.
    assert sot.read_bytes() == before
    # The proposal lands first, then the copied receipt, then the close dual-write's state.
    assert [(e.kind, e.payload.get("status")) for e in _events(db)] == [
        ("item.created", "open"), ("item.note", None), ("item.note", None),
        ("item.note", None), ("item.state", "closed")
    ]
    note = _events(db)[2]
    assert (note.item_id, note.idempotency_key, note.payload) == (
        "ZZ1", "row-item:decisions:ZZ1", {"text": "DECISIONS: " + value}
    )
    # A rerun repeats neither the receipt nor the state.
    assert writer.main(argv) == 0
    assert len(_events(db)) == 5


def test_a_decision_return_with_no_ledger_item_writes_neither_store(tmp_path, capsys, monkeypatch):
    sot, db = _fixture(tmp_path), _new_db(tmp_path, seed=False)
    receipts = _reader(tmp_path, monkeypatch)
    returned = tmp_path / "return.md"
    returned.write_text("## Decisions\nD1: chose a synthetic record — reversible\n")
    before = sot.read_bytes()
    argv = ["--row", "ZZ1", "--pr", "acme/repo#11", "--head", HEAD,
            "--merged", MERGE, "--decision-return", str(returned), "--db", str(db),
            "--harness", "test", "--agent", "seat-a", "--receipts", str(receipts)]
    assert writer.main(argv) == 2
    assert sot.read_bytes() == before
    assert _events(db) == []
    err = capsys.readouterr().err
    assert "row_item_not_found ZZ1" in err
    assert "row_state_decisions_ledger_refused ZZ1 exit=1" in err
    assert _ledger_lines(err) == [], "a refused writeback runs no close dual-write"


def test_each_distinct_receipt_records_once(tmp_path, capsys):
    """Two receipts that map to one status are two events; a repeat is none."""
    sot, db = _fixture(tmp_path), _new_db(tmp_path)
    for receipt in ("PARKED waiting for owner", "BLOCKED by gate", "PARKED waiting for owner"):
        assert _writeback(sot, "ZZ2", "acme/repo#12", ("--receipt", receipt), db) == 0
    assert sot.read_text() == SOT_TEXT
    notes = [e.payload["text"] for e in _events(db) if e.kind == "item.note"]
    assert notes == ["RECEIPT PARKED waiting for owner", "RECEIPT BLOCKED by gate"]
    states = [e for e in _events(db) if e.kind == "item.state"]
    assert [e.payload["status"] for e in states] == ["blocked", "blocked"]
    assert "no-op" in _ledger_lines(capsys.readouterr().err)[-1]


def test_a_busy_ledger_is_reported_within_the_deadline(tmp_path, monkeypatch, capsys):
    """A writer holding the ledger lock cannot stall the merge or the close."""
    sot, db = _fixture(tmp_path), _new_db(tmp_path)
    monkeypatch.setenv(close_ledger.DEADLINE_ENV, "0.5")
    # The deadline is subprocess.run's `timeout`, a real wall-clock; a loaded runner
    # can spend 0.5 s just starting the child (and the rerun below sits under the
    # same 0.5 s). So the test owns the clock: the first child's deadline fires at
    # once (TimeoutExpired, as a held lock would cause), every later child runs
    # unclocked. Production must hand its 0.5 s deadline to subprocess.run each time.
    seen = []
    real_run = subprocess.run

    def clocked_run(argv, **kwargs):
        seen.append(kwargs.get("timeout"))
        if len(seen) == 1:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return real_run(argv, **{**kwargs, "timeout": None})

    monkeypatch.setattr(close_ledger.subprocess, "run", clocked_run)
    assert _writeback(sot, "ZZ1", "acme/repo#11", ("--merged", MERGE), db) == 0
    assert seen == [0.5], seen
    assert sot.read_text() == SOT_TEXT
    assert "ledger close dual-write refused:" in capsys.readouterr().err
    assert not any(e.kind == "item.state" for e in _events(db))
    assert _writeback(sot, "ZZ1", "acme/repo#11", ("--merged", MERGE), db) == 0
    assert seen == [0.5, 0.5], seen
    assert [e.kind for e in _events(db)][-2:] == ["item.note", "item.state"]


def _without_stderr():
    os.close(2)


@pytest.mark.parametrize("script", ["delivery", "writeback"])
def test_a_closed_stderr_keeps_the_exit_code(tmp_path, script):
    sot, db = _fixture(tmp_path), _new_db(tmp_path)
    here = ROOT / "skills" / "session-handoff"
    if script == "delivery":
        argv = [sys.executable, str(here / "delivery.py"), "--stage1", str(sot.parent.parent / "stage1.md"),
                "--report-dir", str(tmp_path / "reports"), "--wakeup-body", "body\n",
                "--config", str(tmp_path / "absent.json"), "--date", "2026-10-10",
                "--home", str(tmp_path / "home"), "--session", str(SESSION), "--db", str(db)]
    else:
        argv = [sys.executable, str(here / "row_state_writeback.py"), "--row", "ZZ1",
                "--pr", "acme/repo#11", "--head", HEAD, "--merged", MERGE,
                "--stamp", STAMP, "--db", str(db), "--harness", "test", "--agent", "test"]
    env = {k: v for k, v in os.environ.items() if k != "LEDGER_DB"}
    result = subprocess.run(argv, stdout=subprocess.PIPE, env=env,
                            preexec_fn=_without_stderr)
    assert result.returncode == 0
    assert len(_events(db)) >= 1


