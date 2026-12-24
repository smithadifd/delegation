"""Stage-1 delivery replaces the retired Markdown shadow-write contract."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib"))

import delivery
from ledger.store import open_ledger
from ledger_import.importer import source_locator


def _inputs(tmp_path: Path):
    stage1 = tmp_path / "stage1.md"
    stage1.write_text(
        "## Session #2\n\nclosed from stage 1.\n\n"
        "<!-- close-stage2:start -->\n"
        "delivery: pending stage2 adapters\n"
        "<!-- close-stage2:end -->\n",
        encoding="utf-8",
    )
    return stage1


def _deliver(tmp_path: Path, stage1: Path, **kwargs):
    return delivery.close(
        stage1_path=stage1, report_dir=tmp_path / "reports",
        home=tmp_path / "home", wakeup_body="NEEDS-YOU: nothing outstanding\n",
        config={"harness_root": {"delivery": "local"}},
        date="2026-09-25", session_n=2, env={}, **kwargs,
    )


def test_delivery_no_receipt_writes_exact_finalization(tmp_path):
    stage1 = _inputs(tmp_path)
    before = stage1.read_bytes()
    outcome = _deliver(tmp_path, stage1)
    expected, _stamp = delivery.finalize_stage2_delivery(before, 2, outcome.stamp_line)
    assert outcome.ledger_path.read_bytes() == expected
    assert stage1.read_bytes() == before, "delivery modified its stage-1 input"


@pytest.mark.parametrize("present", [False, True])
def test_delivery_never_opens_or_writes_sot(tmp_path, monkeypatch, present):
    stage1 = _inputs(tmp_path)
    sot = tmp_path / "roadmaps" / "wave-current.md"
    sot.parent.mkdir()
    if present:
        sot.write_text("historical SoT; not a stamp source\n", encoding="utf-8")
    before = (sot.read_bytes(), sot.stat().st_mtime_ns) if present else None
    monkeypatch.setenv("WAVE_SOT", str(sot))
    real_open = Path.open

    def checked_open(path, *args, **kwargs):
        assert path.parent != sot.parent, f"delivery opened the SoT directory: {path}"
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", checked_open)
        outcome = _deliver(tmp_path, stage1)
    assert "closed from stage 1." in outcome.ledger_path.read_text()
    if present:
        assert (sot.read_bytes(), sot.stat().st_mtime_ns) == before
    else:
        assert not sot.exists()
    assert list(sot.parent.iterdir()) == ([sot] if present else [])


@pytest.mark.parametrize("with_kickoff", [False, True])
def test_delivery_reads_optional_kickoff_file(tmp_path, with_kickoff):
    stage1 = _inputs(tmp_path)
    (tmp_path / "home" / "Desktop").mkdir(parents=True)
    kwargs = {}
    blocks = "```sh\necho next\n```\n```\nsecond kickoff\n```\n"
    if with_kickoff:
        kickoff = tmp_path / "kickoff.md"
        kickoff.write_text("not mirrored\n" + blocks, encoding="utf-8")
        kwargs["paste_block_path"] = kickoff
    outcome = _deliver(tmp_path, stage1, delivery=["local", "desktop"], **kwargs)
    expected = "NEEDS-YOU: nothing outstanding\n"
    if with_kickoff:
        expected += "\n" + blocks
    assert outcome.mirror_path.read_text(encoding="utf-8") == expected


def test_delivery_records_close_from_final_stamp(tmp_path):
    stage1 = _inputs(tmp_path)
    db = tmp_path / "ledger.db"
    with open_ledger(db):
        pass
    outcome = _deliver(tmp_path, stage1, ledger_db=db)
    with open_ledger(db, create=False) as ledger:
        events = ledger.events(kind="session.closed")
    assert len(events) == 1
    event = events[0]
    assert event.idempotency_key == (
        f"session-handoff:{outcome.ledger_path.name}:session-2:session.closed"
    )
    assert event.payload["source"] == source_locator(outcome.ledger_path, 1)
    assert outcome.stamp_line in event.payload["outcome"]
    assert "appended=1 existing=0" in outcome.ledger_line
