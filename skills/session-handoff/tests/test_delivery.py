"""Delivery adapters record their outcomes and never gate a close.

Seams (declared before implementation):

  S1  adapter selection     `delivery.selected_adapters(value, config)`:
                            `None` → `local` plus extras implied by existing
                            config keys; an explicit `"local"` / `["local"]`
                            / `["local", "desktop"]` selects exactly those
                            names (`local` always included).

  S2  absent-target skip    When a selected target is missing (`~/Desktop`,
                            `<herald checkout>`, `DISCORD_TOKEN`) the close SKIPS
                            it, writes `delivery: … skipped (no …)` on the
                            landed stamp, and still lands the ledger. Every
                            selected adapter prints exactly one clause:
                            `sent`, `skipped (<reason>)`, or (herald, when
                            the checkout exists and nothing was written)
                            `present (no-op)`. An adapter error is the
                            same: a line, never a raised close.

  S3  close-path CLI        `delivery._main([...])` is the production
                            invocation SKILL.md names. A fixture root with
                            HOME pointed at a dir that has no Desktop and
                            no herald prints the skip lines on stdout and
                            on the landed stamp.

  S4  herald label truth    A presence-only herald check prints
                            `herald present (no-op)`, never `herald sent`.
                            `herald sent` is reserved for a write. Discord
                            keeps its own labels (`discord sent` /
                            `discord skipped (no ~/herald)` /
                            `discord skipped (no webhook)`).

Expected skip words are the spec's own literals, not derived from the
module under test. The fixture HOME is a temp dir; nothing here writes
the real Desktop folder or herald checkout.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from test_close_surfaces_from_harness_root import _throwaway_root

import delivery
import headless_close

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent
CONFIG_PATH = SKILL_DIR / "config.json"

STAMP_BODY = "closed."
WAKEUP_BODY = "NEEDS-YOU: nothing outstanding this handoff\n"
SKIP_MIRROR = "mirror skipped (no ~/Desktop)"
SKIP_HERALD = "herald skipped (no ~/herald)"
SKIP_DISCORD_CHECKOUT = "discord skipped (no ~/herald)"
SKIP_DISCORD_TOKEN = "discord skipped (no webhook)"
HERALD_PRESENT_NOOP = "herald present (no-op)"
SESSION_DATE = "2026-09-16"
PASTE_BLOCK = "```\nNEXT-SESSION: roll the queue\n```\n"
MIRROR_PIN = (
    "NEEDS-YOU: nothing outstanding this handoff\n"
    "\n"
    "```\n"
    "NEXT-SESSION: roll the queue\n"
    "```\n"
)


def _config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _declared_question_adapter(tmp_path, monkeypatch):
    config = tmp_path / "declared-config" / "claude-toolkit"
    config.mkdir(parents=True)
    (config / "question-socket.json").write_text(json.dumps({
        "adapter": str(ROOT / "tests/fixtures/question_adapter.py")}))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))


def _real_listing(path: Path) -> set[str] | None:
    if not path.is_dir():
        return None
    return {p.name for p in path.iterdir()}


#: `~/Desktop` is one of macOS's TCC-protected special folders (Desktop,
#: Documents, Downloads, …). Enumerating it (`Path.iterdir()`, not merely
#: `is_dir()`) from a process/responsible-app identity TCC has never seen
#: before makes `tccd` either prompt or silently gate the syscall — and with
#: no interactive session to answer a prompt, the call BLOCKS FOREVER rather
#: than raising. Confirmed hung exactly here (`_real_listing(real_home /
#: "Desktop")`, this test file, under a self-hosted runner's
#: background service — a faulthandler dump on the PR's
#: diagnostic run, 2026-09-27, pinned the stack to this line) even though
#: the identical call finishes instantly run interactively (Terminal.app's
#: TCC grant already covers that path; the runner service's does not, and
#: nothing can click "Allow" for it). The herald checkout is an ordinary directory
#: under $HOME, not one of the special folders, and is not affected — only
#: the Desktop side of this file's before/after checks is gated here.
#:
#: Real-Desktop verification is opt-in and OFF by default (including in
#: CI) for exactly that reason. Run attended, once, after granting Terminal
#: (or whatever launched this) folder access when TCC prompts, to prove the
#: stronger real-machine guarantee before merging a change to delivery.py's
#: desktop adapter; every other assertion in each affected test — the actual
#: behaviour under test, always against the fixture `home` — still runs
#: unconditionally either way.
REAL_DESKTOP_CHECK = bool(os.environ.get("SESSION_HANDOFF_REAL_DESKTOP_CHECK"))


def _real_desktop_listing(real_home: Path) -> set[str] | None:
    if not REAL_DESKTOP_CHECK:
        return None
    return _real_listing(real_home / "Desktop")


def _stage_path(sot: Path, session_n: int) -> Path:
    return sot.parent / f"session{session_n}-stage1.md"


def _seal_delivery_target(sot: Path, session_n: int, body: str = STAMP_BODY) -> None:
    target = _stage_path(sot, session_n)
    if target.is_file():
        return
    stamp = (
        f"## Session #{session_n}\n\n{body}\n\n"
        f"{delivery.STAGE2_REGION_START}\n"
        f"{delivery.STAGE2_PENDING_DELIVERY}\n"
        f"{delivery.STAGE2_REGION_END}\n"
    )
    sot.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(stamp, encoding="utf-8")


def _close(root: Path, home: Path, report_dir: Path, env=None, **extra):
    sot = root / "roadmaps" / "wave-current.md"
    session_n = extra.get("session_n", 2)
    _seal_delivery_target(sot, session_n)
    return delivery.close(
        stage1_path=_stage_path(sot, session_n),
        report_dir=report_dir,
        home=home,
        wakeup_body=WAKEUP_BODY,
        config=_config(),
        date=SESSION_DATE,
        env=env if env is not None else {},
        **extra,
    )


def test_headless_envelope_close_stamps_plan_lines_and_writes_report_to_scratch(
    tmp_path, monkeypatch, capsys
):
    root = _throwaway_root(tmp_path)
    sot = root / "roadmaps" / "wave-current.md"
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    configured_reports = tmp_path / "configured-reports"
    env = {"CLAUDE_SEAT_UNATTENDED": "1", "SEAT_SCRATCH": str(scratch)}
    plan = headless_close.envelope_close_plan(env, SESSION_DATE, "wave-current", 2)
    assert plan is not None
    _seal_delivery_target(sot, 2, "\n".join(plan.stamp_lines))
    config = tmp_path / "delivery.json"
    config.write_text(json.dumps({"harness_root": {"delivery": ["local", "desktop"]}}))
    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    for key in list(os.environ):
        if key.startswith("CMUX_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("CLAUDE_SEAT_UNATTENDED", "1")
    monkeypatch.setenv("SEAT_SCRATCH", str(scratch))

    assert delivery._main([
        "--stage1", str(_stage_path(sot, 2)), "--report-dir", str(configured_reports),
        "--wakeup-body", WAKEUP_BODY, "--config", str(config),
        "--date", SESSION_DATE, "--home", str(home), "--session", "2",
    ]) == 0
    assert capsys.readouterr().out == "delivery: local sent · mirror skipped (envelope)\n"
    stamp = (scratch / f"{SESSION_DATE}-wave-current-session2-stamp.md").read_text(encoding="utf-8")
    for line in plan.stamp_lines:
        assert stamp.splitlines().count(line) == 1, line
    assert plan.report_path.read_text() == WAKEUP_BODY
    assert (scratch / f"{SESSION_DATE}-wave-current-session2-stamp.md").is_file()
    assert not configured_reports.exists()
    assert list((home / "Desktop").iterdir()) == []


def test_attended_close_keeps_its_stamp_bytes_and_destinations(tmp_path):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    report_dir = tmp_path / "reports"
    env = {
        "TERM_PROGRAM": "Terminal.app", "CLAUDE_SEAT_UNATTENDED": "1",
        "SEAT_SCRATCH": str(tmp_path / "scratch"),
    }
    outcome = _close(root, home, report_dir, env=env, delivery=["local", "desktop"])
    expected = (
        "## Session #2\n\nclosed.\n\n"
        "<!-- close-stage2:start -->\n"
        "delivery: local sent · mirror sent\n"
        "<!-- close-stage2:end -->\n"
    ).encode()
    assert outcome.ledger_path.read_bytes() == expected
    assert outcome.wakeup_path.parent == report_dir
    assert outcome.mirror_path is not None and outcome.mirror_path.is_file()
    assert not (tmp_path / "scratch").exists()


def test_declared_interactive_close_keeps_attended_destinations(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    marker = tmp_path / "config/claude-toolkit/terminal-markers.json"
    marker.parent.mkdir(parents=True)
    marker.touch(mode=0o600)
    marker.write_text('{"prefixes":["PANE_"]}', encoding="utf-8")
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    report_dir = tmp_path / "reports"
    scratch = tmp_path / "scratch"
    outcome = _close(
        root, home, report_dir,
        env={"PANE_ID": "", "CLAUDE_SEAT_UNATTENDED": "1", "SEAT_SCRATCH": str(scratch)},
        delivery=["local", "desktop"],
    )
    assert outcome.wakeup_path.parent == report_dir
    assert outcome.mirror_path is not None and outcome.mirror_path.is_file()
    assert "NO-OP (envelope)" not in outcome.ledger_path.read_text()
    assert not scratch.exists()


def test_delivery_refuses_terminal_declaration_before_writing(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    marker = tmp_path / "config/claude-toolkit/terminal-markers.json"
    marker.parent.mkdir(parents=True)
    marker.touch(mode=0o600)
    marker.write_text('{"prefixes":["pane_"]}', encoding="utf-8")
    root = _throwaway_root(tmp_path)
    sot = root / "roadmaps" / "wave-current.md"
    _seal_delivery_target(sot, 2)
    before = sot.read_bytes()
    reports = tmp_path / "reports"
    with pytest.raises(headless_close.terminal_markers.TerminalMarkersError, match="prefix must match") as exc:
        _close(root, tmp_path / "home", reports, env={}, delivery=["local"])
    assert str(marker) in str(exc.value)
    assert sot.read_bytes() == before
    assert not reports.exists()


@pytest.mark.parametrize("record_index, duplicate", [
    (0, False),
    (1, False),
    (2, False),
    (3, False),
    (0, True),
])
def test_envelope_close_requires_all_plan_lines_before_delivery(
    tmp_path, record_index, duplicate
):
    root = _throwaway_root(tmp_path)
    sot = root / "roadmaps" / _config()["sot_path"]
    home = tmp_path / "home"
    home.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    configured_reports = tmp_path / "configured-reports"
    env = {"CLAUDE_SEAT_UNATTENDED": "1", "SEAT_SCRATCH": str(scratch)}
    plan = headless_close.envelope_close_plan(env, SESSION_DATE, sot.stem, 2)
    assert plan is not None
    lines = list(plan.stamp_lines)
    if duplicate:
        lines.append(lines[record_index])
    else:
        lines.pop(record_index)
    _seal_delivery_target(sot, 2, "\n".join(lines))
    before = sot.read_bytes()
    with pytest.raises(ValueError) as exc:
        _close(root, home, configured_reports, env=env, delivery="local")
    assert str(exc.value) == (
        f"missing envelope close stamp line: {plan.stamp_lines[record_index]}"
    )
    assert sot.read_bytes() == before
    assert not list(scratch.iterdir())
    assert not configured_reports.exists()


@pytest.mark.parametrize("invalid", ["missing record", "relative scratch"])
def test_envelope_delivery_cli_reports_invalid_plan_on_one_stderr_line(
    tmp_path, invalid
):
    root = _throwaway_root(tmp_path)
    sot = root / "roadmaps" / _config()["sot_path"]
    home = tmp_path / "home"
    home.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    configured_reports = tmp_path / "configured-reports"
    env = {"CLAUDE_SEAT_UNATTENDED": "1", "SEAT_SCRATCH": str(scratch)}
    plan = headless_close.envelope_close_plan(env, SESSION_DATE, sot.stem, 2)
    assert plan is not None
    _seal_delivery_target(sot, 2, "\n".join(plan.stamp_lines[1:]))
    before = sot.read_bytes()
    child_env = {
        key: value for key, value in os.environ.items()
        if key != "TERM_PROGRAM" and not key.startswith("CMUX_")
    }
    child_env["CLAUDE_SEAT_UNATTENDED"] = "1"
    child_env["SEAT_SCRATCH"] = (
        "relative-scratch" if invalid == "relative scratch" else str(scratch)
    )

    completed = subprocess.run([
        sys.executable, str(SKILL_DIR / "delivery.py"),
        "--stage1", str(_stage_path(sot, 2)), "--report-dir", str(configured_reports),
        "--wakeup-body", WAKEUP_BODY, "--date", SESSION_DATE,
        "--home", str(home), "--session", "2",
    ], env=child_env, capture_output=True, text=True, check=False)
    assert completed.returncode == 2
    expected = (
        "SEAT_SCRATCH must be absolute" if invalid == "relative scratch"
        else f"missing envelope close stamp line: {plan.stamp_lines[0]}"
    )
    assert completed.stderr == f"delivery: {expected}\n"
    assert completed.stdout == ""
    assert sot.read_bytes() == before
    assert not list(scratch.iterdir())
    assert not configured_reports.exists()


@pytest.mark.parametrize("env", [
    {"SEAT_SCRATCH": "/tmp/unused"},
    {"CLAUDE_SEAT_UNATTENDED": "1"},
])
def test_headless_without_envelope_keeps_configured_report_dir(tmp_path, env):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    report_dir = tmp_path / "reports"
    try:
        outcome = _close(root, home, report_dir, env=env, delivery="local")
    except Exception as exc:
        raise AssertionError(f"ordinary headless close failed: {exc}") from exc
    assert outcome.stamp_line == "delivery: local sent"
    assert outcome.wakeup_path.parent == report_dir
    assert "NO-OP (envelope)" not in outcome.ledger_path.read_text()


def test_absent_delivery_selects_local_plus_config_extras():
    assert delivery.selected_adapters(None, _config()) == (
        "local",
        "desktop",
        "question",
    )


def test_explicit_local_string_selects_only_local():
    assert delivery.selected_adapters("local", _config()) == ("local",)


def test_explicit_local_list_selects_only_local():
    assert delivery.selected_adapters(["local"], _config()) == ("local",)


def test_explicit_local_desktop_selects_exactly_those():
    assert delivery.selected_adapters(["local", "desktop"], _config()) == (
        "local",
        "desktop",
    )




def test_explicit_local_does_not_attempt_desktop_or_herald(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    report_dir = tmp_path / "reports"
    monkeypatch.setenv("HOME", str(home))

    outcome = _close(root, home, report_dir, delivery="local")
    assert outcome.stamp_line == "delivery: local sent"
    assert SKIP_MIRROR not in outcome.stamp_line
    assert SKIP_HERALD not in outcome.stamp_line
    assert outcome.mirror_path is None


def test_close_preserves_report_and_writes_idempotent_stamp(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    monkeypatch.setenv("HOME", str(home))
    sot = root / "roadmaps" / "wave-current.md"
    _seal_delivery_target(sot, 2)
    report_path = report_dir / f"{SESSION_DATE}-wave-current-session2.md"
    report_bytes = b"# Full close report\n\nHuman-facing details.\n"
    report_path.write_bytes(report_bytes)

    first = delivery.close(
        stage1_path=_stage_path(sot, 2),
        report_dir=report_dir,
        home=home,
        wakeup_body=WAKEUP_BODY,
        config={"harness_root": {"delivery": "local"}},
        date=SESSION_DATE,
        session_n=2,
        env={},
    )
    expected_stamp = _stage_path(sot, 2).read_bytes().replace(
        b"delivery: pending stage2 adapters", b"delivery: local sent")

    assert report_path.read_bytes() == report_bytes
    assert first.ledger_path.name == f"{SESSION_DATE}-wave-current-session2-stamp.md"
    assert first.ledger_path.read_bytes() == expected_stamp

    second = delivery.close(
        stage1_path=_stage_path(sot, 2),
        report_dir=report_dir,
        home=home,
        wakeup_body=WAKEUP_BODY,
        config={"harness_root": {"delivery": "local"}},
        date=SESSION_DATE,
        session_n=2,
        env={},
    )
    assert second.ledger_path.read_bytes() == expected_stamp
    assert report_path.read_bytes() == report_bytes

    second.ledger_path.write_text("different stamp\n", encoding="utf-8")
    with pytest.raises(FileExistsError, match="refusing to replace existing stamp"):
        delivery.close(
            stage1_path=_stage_path(sot, 2),
            report_dir=report_dir,
            home=home,
            wakeup_body=WAKEUP_BODY,
            config={"harness_root": {"delivery": "local"}},
            date=SESSION_DATE,
            session_n=2,
            env={},
        )
    assert second.ledger_path.read_text(encoding="utf-8") == "different stamp\n"
    assert report_path.read_bytes() == report_bytes


def test_conflicting_retry_refuses_before_changing_sot_or_stamp(
    tmp_path, monkeypatch
):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    report_dir = tmp_path / "reports"
    monkeypatch.setenv("HOME", str(home))
    sot = root / "roadmaps" / "wave-current.md"
    _seal_delivery_target(sot, 2)

    first = _close(root, home, report_dir, delivery="local")
    sot_bytes = sot.read_bytes()
    stamp_bytes = first.ledger_path.read_bytes()

    with pytest.raises(FileExistsError, match="refusing to replace existing stamp"):
        _close(root, home, report_dir, delivery=["local", "herald"])

    assert sot.read_bytes() == sot_bytes
    assert first.ledger_path.read_bytes() == stamp_bytes


def test_two_closes_on_one_day_both_survive(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    report_dir = tmp_path / "reports"
    monkeypatch.setenv("HOME", str(home))
    sot = root / "roadmaps" / "wave-current.md"

    _seal_delivery_target(sot, 2, "first close.")
    first = delivery.close(
        stage1_path=_stage_path(sot, 2),
        report_dir=report_dir,
        home=home,
        wakeup_body="wakeup-one\n",
        config=_config(),
        date=SESSION_DATE,
        session_n=2,
        env={},
    )
    _seal_delivery_target(sot, 3, "second close.")
    second = delivery.close(
        stage1_path=_stage_path(sot, 3),
        report_dir=report_dir,
        home=home,
        wakeup_body="wakeup-two\n",
        config=_config(),
        date=SESSION_DATE,
        session_n=3,
        env={},
    )

    assert first.ledger_path != second.ledger_path
    assert first.wakeup_path != second.wakeup_path
    assert first.ledger_path.is_file()
    assert second.ledger_path.is_file()
    assert first.wakeup_path.is_file()
    assert second.wakeup_path.is_file()
    assert "first close." in first.ledger_path.read_text(encoding="utf-8")
    assert "second close." in second.ledger_path.read_text(encoding="utf-8")
    assert first.wakeup_path.read_text(encoding="utf-8") == "wakeup-one\n"
    assert second.wakeup_path.read_text(encoding="utf-8") == "wakeup-two\n"


def test_mirror_paste_block_is_extracted_from_kickoff(tmp_path, monkeypatch):
    real_home = Path(os.path.expanduser("~"))
    real_desktop_before = _real_desktop_listing(real_home)

    root = _throwaway_root(tmp_path)
    sot = root / "roadmaps" / "wave-current.md"
    kickoff = tmp_path / "kickoff.md"
    kickoff.write_text(PASTE_BLOCK, encoding="utf-8")
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    report_dir = tmp_path / "reports"
    monkeypatch.setenv("HOME", str(home))

    outcome = _close(root, home, report_dir, delivery=["local", "desktop"], paste_block_path=kickoff)
    assert outcome.mirror_path is not None
    assert outcome.mirror_path.read_text(encoding="utf-8") == MIRROR_PIN

    assert _real_desktop_listing(real_home) == real_desktop_before


def _append_session(sot: Path, session_n: int, suffix: str = " — Close record") -> None:
    with sot.open("a", encoding="utf-8") as handle:
        handle.write(
            f"\n## Session #{session_n}{suffix}\n\nAdditional session record.\n"
        )




def test_delivery_mirrors_only_this_session(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    mirror_dir = home / "Desktop" / "CLAUDE-NEXT"
    mirror_dir.mkdir(parents=True)
    older = mirror_dir / f"{SESSION_DATE}-wave-current-session1.md"
    older.write_text("older close\n")
    monkeypatch.setenv("HOME", str(home))
    outcome = _close(root, home, tmp_path / "reports", delivery=["local", "desktop"])
    assert older.read_text() == "older close\n"
    assert outcome.mirror_path == mirror_dir / f"{SESSION_DATE}-wave-current-session2.md"
    assert outcome.mirror_path.read_text() == WAKEUP_BODY


def test_sessions_before_delivered_session_get_no_new_mirror(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))

    outcome = _close(
        root,
        home,
        tmp_path / "reports",
        delivery=["local", "desktop"],
        session_n=2,
    )

    mirror_dir = home / "Desktop" / "CLAUDE-NEXT"
    assert [path.name for path in mirror_dir.glob("*.md")] == [
        f"{SESSION_DATE}-wave-current-session2.md"
    ]
    assert outcome.mirror_path is not None


def test_redelivering_older_session_writes_only_its_own_mirror(
    tmp_path, monkeypatch
):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    sot = root / "roadmaps" / "wave-current.md"
    _seal_delivery_target(sot, 2)
    _append_session(sot, 3, " — CLOSE of ROLL")
    _append_session(sot, 4, " — SWEEP (ride-along)")
    _append_session(sot, 5)

    outcome = delivery.close(
        stage1_path=_stage_path(sot, 2),
        report_dir=tmp_path / "reports",
        home=home,
        wakeup_body=WAKEUP_BODY,
        config=_config(),
        delivery=["local", "desktop"],
        date=SESSION_DATE,
        session_n=2,
        env={},
    )

    mirror_dir = home / "Desktop" / "CLAUDE-NEXT"
    assert {path.name for path in mirror_dir.glob("*.md")} == {
        f"{SESSION_DATE}-wave-current-session2.md"
    }
    assert outcome.mirror_path == mirror_dir / (
        f"{SESSION_DATE}-wave-current-session2.md"
    )


def test_mirror_rerun_leaves_identical_files_untouched(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    report_dir = tmp_path / "reports"
    sot = root / "roadmaps" / "wave-current.md"
    _seal_delivery_target(sot, 2)
    baseline = sot.read_bytes()
    _append_session(sot, 3, " — SWEEP (ride-along, follow-up reconciliation)")

    first = delivery.close(
        stage1_path=_stage_path(sot, 2),
        report_dir=report_dir,
        home=home,
        wakeup_body=WAKEUP_BODY,
        config=_config(),
        delivery=["local", "desktop"],
        date=SESSION_DATE,
        session_n=2,
        env={},
    )
    mirror_dir = home / "Desktop" / "CLAUDE-NEXT"
    mirrors = tuple(mirror_dir.glob("*.md"))
    for path in mirrors:
        path.chmod(0o444)

    second = delivery.close(
        stage1_path=_stage_path(sot, 2),
        report_dir=report_dir,
        home=home,
        wakeup_body=WAKEUP_BODY,
        config=_config(),
        delivery=["local", "desktop"],
        date=SESSION_DATE,
        session_n=2,
        env={},
    )

    assert second.mirror_path == first.mirror_path
    assert second.skipped == ()
    assert {path.read_bytes() for path in mirrors} == {WAKEUP_BODY.encode("utf-8")}


def test_mirror_rerun_overwrites_delivered_session_only(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    report_dir = tmp_path / "reports"
    sot = root / "roadmaps" / "wave-current.md"
    _seal_delivery_target(sot, 2)

    first = delivery.close(
        stage1_path=_stage_path(sot, 2),
        report_dir=report_dir,
        home=home,
        wakeup_body="first body\n",
        config=_config(),
        delivery=["local", "desktop"],
        date=SESSION_DATE,
        session_n=2,
        env={},
    )
    second = delivery.close(
        stage1_path=_stage_path(sot, 2),
        report_dir=report_dir,
        home=home,
        wakeup_body="replacement body\n",
        config=_config(),
        delivery=["local", "desktop"],
        date=SESSION_DATE,
        session_n=2,
        env={},
    )

    assert second.skipped == ()
    assert second.mirror_path == first.mirror_path
    assert second.mirror_path.read_text(encoding="utf-8") == "replacement body\n"


def test_follower_conflict_leaves_primary_mirror_written(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    report_dir = tmp_path / "reports"
    sot = root / "roadmaps" / "wave-current.md"
    _seal_delivery_target(sot, 2)
    baseline = sot.read_bytes()
    _append_session(sot, 3, " — SWEEP (ride-along, follow-up reconciliation)")
    mirror_dir = home / "Desktop" / "CLAUDE-NEXT"
    mirror_dir.mkdir()
    conflicting = mirror_dir / f"{SESSION_DATE}-wave-current-session3.md"
    conflicting.write_text("older content\n", encoding="utf-8")

    outcome = delivery.close(
        stage1_path=_stage_path(sot, 2),
        report_dir=report_dir,
        home=home,
        wakeup_body=WAKEUP_BODY,
        config=_config(),
        delivery=["local", "desktop"],
        date=SESSION_DATE,
        session_n=2,
        env={},
    )

    primary = mirror_dir / f"{SESSION_DATE}-wave-current-session2.md"
    assert outcome.mirror_path == primary
    assert primary.read_text(encoding="utf-8") == WAKEUP_BODY
    assert "FileExistsError" not in outcome.stamp_line
    assert conflicting.read_text(encoding="utf-8") == "older content\n"







def test_stamp_chapter_uses_delivery_region_constants():
    chapter = (
        SKILL_DIR / "references" / "18-step-03-stamp-ledger.md"
    ).read_text(encoding="utf-8")
    fenced = re.search(r"```text\n(.*?)\n```", chapter, re.DOTALL)
    assert fenced is not None
    block = fenced.group(1)
    assert delivery.STAGE2_REGION_START in block
    assert delivery.STAGE2_PENDING_DELIVERY in block
    assert delivery.STAGE2_REGION_END in block


def test_close_refuses_two_bounded_delivery_regions_in_one_stamp():
    stamp = (
        "## Session #2\n\n"
        f"{delivery.STAGE2_REGION_START}\n"
        f"{delivery.STAGE2_PENDING_DELIVERY}\n"
        f"{delivery.STAGE2_REGION_END}\n"
        f"{delivery.STAGE2_REGION_START}\n"
        f"{delivery.STAGE2_PENDING_DELIVERY}\n"
        f"{delivery.STAGE2_REGION_END}\n"
    )
    with pytest.raises(delivery.RelayRefusal, match="exactly one bounded"):
        delivery._stage2_region_match(stamp, 2)


def _assert_region_invalid(stamp):
    with pytest.raises(delivery.RelayRefusal) as excinfo:
        delivery._stage2_region_match(stamp, 2)
    assert excinfo.value.code == "stage2_region_invalid", excinfo.value


def test_close_refuses_nested_region_start_marker():
    _assert_region_invalid(
        "## Session #2\n\n"
        f"{delivery.STAGE2_REGION_START}\n"
        f"{delivery.STAGE2_REGION_START}\n"
        f"{delivery.STAGE2_PENDING_DELIVERY}\n"
        f"{delivery.STAGE2_REGION_END}\n"
    )


def test_close_refuses_stray_inline_region_end_marker():
    _assert_region_invalid(
        "## Session #2\n\n"
        f"{delivery.STAGE2_REGION_START}\n"
        f"{delivery.STAGE2_PENDING_DELIVERY}\n"
        f"{delivery.STAGE2_REGION_END}\n"
        f"stray {delivery.STAGE2_REGION_END} inline\n"
    )


def test_close_refuses_malformed_second_region_with_two_line_body():
    _assert_region_invalid(
        "## Session #2\n\n"
        f"{delivery.STAGE2_REGION_START}\n"
        f"{delivery.STAGE2_PENDING_DELIVERY}\n"
        f"{delivery.STAGE2_REGION_END}\n"
        f"{delivery.STAGE2_REGION_START}\n"
        "first line\n"
        "second line\n"
        f"{delivery.STAGE2_REGION_END}\n"
    )


def test_default_close_launch_is_dry_run_safe_with_fake_tools(tmp_path):
    skill_text = (ROOT / "skills/session-handoff/SKILL.md").read_text(encoding="utf-8")
    documented_kind = re.search(
        r"scripts/launch-seat\.sh launch --kind ([A-Za-z]+)", skill_text
    )
    assert documented_kind is not None
    close_kind = documented_kind.group(1)
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    brief = tmp_path / "handoff-close.txt"
    brief.write_text("/session-handoff --write\n", encoding="utf-8")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    called = tmp_path / "called"
    for name in ("cmux", "claude", "pgrep"):
        executable = fake_bin / name
        executable.write_text(
            f"#!/bin/sh\nprintf '%s\\n' {name} >>'{called}'\nexit 97\n",
            encoding="utf-8",
        )
        executable.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        [
            str(ROOT / "scripts/launch-seat.sh"),
            "launch",
            "--kind",
            close_kind,
            "--harness",
            "claude",
            "--model",
            "claude-opus-5-5",
            "--effort",
            "high",
            "--cwd",
            str(worktree),
            "--brief",
            str(brief),
            "--scratch",
            str(tmp_path / "scratch"),
            "--name",
            "close-default",
            "--cmux",
            "cmux",
            "--pgrep",
            "pgrep",
            "--dry-run",
            "--no-census",
            "--no-watch",
        ],
        text=True,
        capture_output=True,
        check=False,
        env=env,
    )

    assert result.returncode == 0, result.stderr
    assert close_kind == "CLOSE"
    start_lines = [
        line for line in result.stdout.splitlines() if line.startswith("claude ")
    ]
    assert len(start_lines) == 1, (
        f"expected exactly one Claude start line; stdout={result.stdout!r}"
    )
    assert shlex.split(start_lines[0]) == [
        "claude",
        "--model",
        "claude-opus-5-5",
        "--name",
        "close-default",
        "--effort",
        "high",
    ], "default CLOSE launch must render its exact Claude argv"
    assert "you are the CLOSE seat" in result.stdout.replace("\\ ", " ")
    assert "director.md" in result.stdout
    assert not called.exists(), "dry-run must not invoke cmux, claude, or pgrep"


def test_close_refuses_missing_reserved_region_before_adapters(tmp_path):
    root = _throwaway_root(tmp_path)
    report_dir = tmp_path / "reports"
    home = tmp_path / "home"
    home.mkdir()
    sot = root / "roadmaps" / "wave-current.md"
    stage1 = _stage_path(sot, 2)
    stage1.write_text("## Session #2\n\nreconciled facts\n", encoding="utf-8")

    with pytest.raises(delivery.RelayRefusal, match="bounded stage2 delivery region"):
        delivery.close(
            stage1_path=stage1,
            report_dir=report_dir,
            home=home,
            wakeup_body=WAKEUP_BODY,
            config={"harness_root": {"delivery": "local"}},
            date=SESSION_DATE,
            session_n=2,
            env={},
        )

    assert not report_dir.exists()


def test_cli_without_args_exits_2():
    with pytest.raises(SystemExit) as exc:
        delivery._main([])
    assert exc.value.code == 2


def test_toolkit_has_no_obsolete_close_module_mentions():
    root = Path(__file__).resolve().parents[3]
    needle = "close" + "_relay"
    offenders = [
        path
        for base in (root / "skills", root / "scripts")
        for path in base.rglob("*")
        if path.is_file()
        and path.suffix in {".py", ".md", ".json", ".sh"}
        and needle in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert offenders == []

def test_no_adapter_keeps_local_close_and_names_one_skip(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    outcome = _close(root, home, tmp_path / "reports", delivery=["question"])
    assert outcome.stamp_line == (
        "delivery: local sent · question transport skipped (no_transport_declared)")
    assert outcome.wakeup_path.read_text() == WAKEUP_BODY
    assert outcome.skipped == ("question",)


def test_close_orders_and_deduplicates_declared_fixture_channels(tmp_path):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    outcome = _close(root, home, tmp_path / "reports",
                     delivery=["discord", "herald", "discord"])
    assert outcome.stamp_line == "delivery: local sent · fixture discord · fixture herald"
    assert outcome.skipped == ()


