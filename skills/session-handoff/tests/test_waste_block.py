"""The close's waste block (`delivery.waste_block`): a receipt that never gates.

It runs `scripts/waste-audit.py --scope seat` after the efficiency line, lands
the block beside the ledger and prints its one `waste:` line. Every failure is
one `waste: unavailable (<reason>)` line, and the close lands unchanged.
"""

from __future__ import annotations

from pathlib import Path

import delivery

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "waste-audit.py"


def _script(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "fake-waste-audit.py"
    path.write_text(body, encoding="utf-8")
    return path


def _scratch(tmp_path: Path) -> Path:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return scratch


def test_the_close_runs_the_real_audit_script():
    assert delivery.WASTE_SCRIPT == SCRIPT and SCRIPT.is_file()


def test_a_working_audit_lands_its_block_and_returns_its_first_line(tmp_path):
    report = tmp_path / "logs" / "x-waste.md"
    path, line = delivery.waste_block(_scratch(tmp_path), report, home=tmp_path / "home")
    assert path == report
    assert line.startswith("waste: W-A n/a (log absent), ")
    assert report.read_text(encoding="utf-8").splitlines()[0] == line


def test_a_missing_script_is_one_unavailable_line(tmp_path):
    path, line = delivery.waste_block(
        _scratch(tmp_path), tmp_path / "r.md", home=tmp_path, script=tmp_path / "absent.py"
    )
    assert (path, line) == (None, "waste: unavailable (waste-audit.py not found)")
    assert not (tmp_path / "r.md").exists()


def test_a_failing_audit_names_its_last_error_line(tmp_path):
    script = _script(tmp_path, "import sys\nsys.stderr.write('a\\nwaste-audit: scratch unreadable\\n')\nsys.exit(2)\n")
    path, line = delivery.waste_block(_scratch(tmp_path), tmp_path / "r.md", home=tmp_path, script=script)
    assert (path, line) == (None, "waste: unavailable (waste-audit: scratch unreadable)")


def test_a_hung_audit_times_out_into_one_line(tmp_path):
    script = _script(tmp_path, "import time\ntime.sleep(30)\n")
    path, line = delivery.waste_block(
        _scratch(tmp_path), tmp_path / "r.md", home=tmp_path, script=script, timeout=1
    )
    assert (path, line) == (None, "waste: unavailable (timed out after 1s)")


def test_output_without_a_waste_line_is_unavailable(tmp_path):
    script = _script(tmp_path, "print('hello')\n")
    path, line = delivery.waste_block(_scratch(tmp_path), tmp_path / "r.md", home=tmp_path, script=script)
    assert (path, line) == (None, "waste: unavailable (no waste line in the audit output)")


def _close_kwargs(tmp_path: Path, **extra):
    sot = tmp_path / "inputs" / "stage1.md"
    sot.parent.mkdir(parents=True, exist_ok=True)
    sot.write_text(
        "## Session #2\n\nclosed.\n\n"
        f"{delivery.STAGE2_REGION_START}\n{delivery.STAGE2_PENDING_DELIVERY}\n"
        f"{delivery.STAGE2_REGION_END}\n",
        encoding="utf-8",
    )
    return dict(
        stage1_path=sot,
        report_dir=tmp_path / "logs",
        home=tmp_path / "home",
        wakeup_body="NEEDS-YOU: nothing outstanding this handoff\n",
        config={},
        date="2026-11-01",
        env={},
        **extra,
    )


def test_a_failed_waste_block_never_blocks_the_close(tmp_path, monkeypatch, capsys):
    script = _script(tmp_path, "import sys\nsys.exit(3)\n")
    monkeypatch.setattr(delivery, "WASTE_SCRIPT", script)
    scratch = _scratch(tmp_path)
    outcome = delivery.close(**_close_kwargs(tmp_path, scratch=scratch))
    assert outcome.ledger_path.is_file()
    assert outcome.waste_path is None
    assert outcome.waste_line == "waste: unavailable (waste-audit.py exited 3)"
    assert "waste" not in outcome.stamp_line
    kwargs = _close_kwargs(tmp_path / "cli")
    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    code = delivery._main([
        "--stage1", str(kwargs["stage1_path"]), "--report-dir", str(kwargs["report_dir"]),
        "--wakeup-body", kwargs["wakeup_body"], "--config", str(config),
        "--date", "2026-11-01", "--home", str(tmp_path / "home"), "--session", "2",
        "--scratch", str(scratch),
    ])
    assert code == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("delivery: ")
    assert lines[-1] == "waste: unavailable (waste-audit.py exited 3)"
    assert sum(1 for line in lines if line.startswith("waste:")) == 1


def test_a_working_close_lands_the_waste_file_beside_the_ledger(tmp_path):
    outcome = delivery.close(**_close_kwargs(tmp_path, scratch=_scratch(tmp_path)))
    assert outcome.waste_path == (
        outcome.ledger_path.parent / "2026-11-01-wave-current-session2-waste.md"
    )
    assert outcome.waste_line.startswith("waste: ")
