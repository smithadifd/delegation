"""Degraded-state contract for the session-handoff path CLI.

No named root → refuse with the one-line fix and write nothing.
`--init-root` builds a minimal empty root only when asked.
`--write` against a root with no SoT refuses by default; the printout
behaviour is opt-in via `--report-only-if-sot-absent`.
A headless close against a root with no SoT refuses by default; its explicit
report-only mode preserves the printout.
A headless close against a live root (SoT present) refuses: exit 3,
stderr names the SoT, nothing is written.

Seams (declared before implementation): S1 refuse, S2 init-root,
S3 printout (opt-in), S4 live-root refuse.
Expected paths and headers are literals from the contract, not values
read back from the module under test.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent
CLI = SKILL_DIR / "harness_paths.py"
HEADLESS_CLI = SKILL_DIR / "headless_close.py"
SOT_ROWS = SKILL_DIR.parent / "_lib" / "sot_rows.py"

SUBKEY_DIRS = ("roadmaps", "standards", "decisions", "topics")
NEEDS_YOU_HEADERS = (
    "## Open asks",
    "## Held by Andrew",
    "## Carried, informational",
    "## Resolved",
)


def _run(args: list[str], env: dict, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd or SKILL_DIR),
    )


def _run_headless(args: list[str], env: dict, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HEADLESS_CLI), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd or SKILL_DIR),
    )


def _env_without_root(home: Path, **extra: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    env["HOME"] = str(home)
    env.update(extra)
    return env


def test_without_a_root_the_cli_refuses_and_writes_nothing(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    report_dir = tmp_path / "reports"
    proc = _run(
        ["--write", "--report-dir", str(report_dir)],
        _env_without_root(home),
        cwd=tmp_path,
    )
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "HARNESS_ROOT=" in proc.stderr
    assert "harness_root.root" in proc.stderr
    assert not report_dir.exists()
    assert list(tmp_path.iterdir()) == [home]


def test_init_root_creates_a_minimal_empty_root_only_when_asked(tmp_path):
    target = tmp_path / "empty-root"
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "already-here").write_text("no", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    env = _env_without_root(home)

    created = _run(["--init-root", str(target)], env, cwd=tmp_path)
    assert created.returncode == 0, created.stderr
    for name in SUBKEY_DIRS:
        assert (target / name).is_dir(), name
    sot = target / "roadmaps" / "wave-current.md"
    needs = target / "roadmaps" / "needs-you.md"
    assert sot.is_file()
    sot_text = sot.read_text(encoding="utf-8")
    assert "## 0" in sot_text
    assert "### Active waves" in sot_text
    needs_text = needs.read_text(encoding="utf-8")
    for header in NEEDS_YOU_HEADERS:
        assert header in needs_text, header

    refused = _run(["--init-root", str(occupied)], env, cwd=tmp_path)
    assert refused.returncode != 0
    assert occupied.joinpath("already-here").read_text(encoding="utf-8") == "no"
    assert not (occupied / "roadmaps").exists()


def test_the_close_can_page_the_state_notes_of_a_new_root(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = _env_without_root(home)
    created = _run(["--init-root", str(tmp_path / "root")], env, cwd=tmp_path)
    assert created.returncode == 0, created.stderr
    # The first of the reads that step 1 of the close makes of the wave file.
    paged = subprocess.run(
        [sys.executable, str(SOT_ROWS), "section",
         str(tmp_path / "root" / "roadmaps" / "wave-current.md"),
         "--heading", "## 0. State notes"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
    )
    assert (paged.returncode, paged.stderr) == (0, "")
    assert "### Active waves\n" in paged.stdout
    assert "| stem | status | opened | last stamp | merge target |\n" in paged.stdout


def test_write_without_a_sot_prepares_reports_and_never_creates_sot(tmp_path):
    root = tmp_path / "root"
    for name in SUBKEY_DIRS:
        (root / name).mkdir(parents=True)
    (root / "standards" / "trust-grants.md").write_text("# grants\n", encoding="utf-8")
    report_dir = tmp_path / "reports"
    home = tmp_path / "home"
    home.mkdir()
    env = _env_without_root(home, HARNESS_ROOT=str(root))

    proc = _run(
        ["--write", "--report-dir", str(report_dir)],
        env,
        cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    sot = root / "roadmaps" / "wave-current.md"
    assert f"sot_path\t{sot}" in proc.stdout
    assert proc.stderr == ""
    assert report_dir.is_dir() and not any(report_dir.iterdir())
    assert not sot.exists()
    desktop = home / "Desktop"
    assert not desktop.exists() or not any(desktop.rglob("*"))
    continuations = home / ".claude" / "continuations"
    assert not continuations.exists() or not any(continuations.rglob("*"))


def test_report_only_flag_is_ignored_without_sot(tmp_path):
    root = tmp_path / "root"
    for name in SUBKEY_DIRS:
        (root / name).mkdir(parents=True)
    (root / "standards" / "trust-grants.md").write_text("# grants\n", encoding="utf-8")
    report_dir = tmp_path / "reports"
    home = tmp_path / "home"
    home.mkdir()
    env = _env_without_root(home, HARNESS_ROOT=str(root))

    proc = _run(
        [
            "--write",
            "--report-only-if-sot-absent",
            "--report-dir",
            str(report_dir),
        ],
        env,
        cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == "harness_paths: --report-only-if-sot-absent is ignored (SOT-RETIRE1b)\n"
    assert "printout" not in proc.stdout.lower()
    assert report_dir.is_dir() and not any(report_dir.iterdir())
    assert not (root / "roadmaps" / "wave-current.md").exists()
    desktop = home / "Desktop"
    assert not desktop.exists() or not any(desktop.rglob("*"))
    continuations = home / ".claude" / "continuations"
    assert not continuations.exists() or not any(continuations.rglob("*"))


def test_report_only_flag_without_root_still_refuses_root(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    report_dir = tmp_path / "reports"
    proc = _run(
        ["--report-only-if-sot-absent", "--report-dir", str(report_dir)],
        _env_without_root(home),
        cwd=tmp_path,
    )
    assert proc.returncode == 2, proc.stderr
    assert "harness_root_absent" in proc.stderr or "HARNESS_ROOT=" in proc.stderr
    assert proc.stdout == ""
    assert not report_dir.exists()


def test_write_with_report_only_flag_and_present_sot_is_a_real_close(tmp_path):
    root = tmp_path / "root"
    for name in SUBKEY_DIRS:
        (root / name).mkdir(parents=True)
    sot = root / "roadmaps" / "wave-current.md"
    sot.write_text("LIVE ROOT MARKER\n", encoding="utf-8")
    (root / "standards" / "trust-grants.md").write_text("# grants\n", encoding="utf-8")
    report_dir = tmp_path / "reports"
    home = tmp_path / "home"
    home.mkdir()
    env = _env_without_root(home, HARNESS_ROOT=str(root))

    with_flag = _run(
        ["--write", "--report-only-if-sot-absent", "--report-dir", str(report_dir)],
        env,
        cwd=tmp_path,
    )
    without_flag = _run(
        ["--write", "--report-dir", str(report_dir)],
        env,
        cwd=tmp_path,
    )
    assert with_flag.returncode == 0, with_flag.stderr
    assert without_flag.returncode == 0, without_flag.stderr
    assert with_flag.stdout == without_flag.stdout
    assert with_flag.stderr == "harness_paths: --report-only-if-sot-absent is ignored (SOT-RETIRE1b)\n"
    assert f"sot_path\t{sot}" in with_flag.stdout
    assert not report_dir.exists() or not any(report_dir.iterdir())
    assert sot.read_text(encoding="utf-8") == "LIVE ROOT MARKER\n"


def test_write_without_sot_key_still_prepares_report_directory(tmp_path):
    root = tmp_path / "root"
    for name in SUBKEY_DIRS:
        (root / name).mkdir(parents=True)
    report_dir = tmp_path / "reports"
    home = tmp_path / "home"
    home.mkdir()
    config = tmp_path / "no-sot.json"
    config.write_text(
        json.dumps({"harness_root": {"root": str(root)}}),
        encoding="utf-8",
    )
    env = _env_without_root(home)

    proc = _run(
        ["--write", "--config", str(config), "--report-dir", str(report_dir)],
        env,
        cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    assert report_dir.is_dir() and not any(report_dir.iterdir())




def test_headless_close_report_only_without_a_sot_is_a_printout_not_a_close(tmp_path):
    root = tmp_path / "root"
    for name in SUBKEY_DIRS:
        (root / name).mkdir(parents=True)
    report_dir = tmp_path / "reports"
    home = tmp_path / "home"
    home.mkdir()
    env = _env_without_root(home, HARNESS_ROOT=str(root))

    proc = _run_headless(
        [
            "close",
            "--report-only-if-sot-absent",
            "--report-dir",
            str(report_dir),
        ],
        env,
        cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert "printout: no SoT at " in proc.stdout
    assert "report written, not a close" in proc.stdout
    reports = list(report_dir.glob("*.md"))
    assert reports, "printout must write a report under report_dir"
    assert "printout" in reports[0].read_text(encoding="utf-8").lower()
    assert not (root / "roadmaps" / "wave-current.md").exists()
    assert list(home.rglob("*")) == []
    desktop = home / "Desktop"
    assert not desktop.exists() or not any(desktop.rglob("*"))
    continuations = home / ".claude" / "continuations"
    assert not continuations.exists() or not any(continuations.rglob("*"))


def test_headless_close_with_a_sot_refuses_and_does_not_printout(tmp_path):
    root = tmp_path / "root"
    for name in SUBKEY_DIRS:
        (root / name).mkdir(parents=True)
    sot = root / "roadmaps" / "wave-current.md"
    sot_body = "LIVE ROOT MARKER — do not stamp\n"
    sot.write_text(sot_body, encoding="utf-8")
    report_dir = tmp_path / "reports"
    home = tmp_path / "home"
    home.mkdir()
    env = _env_without_root(home, HARNESS_ROOT=str(root))

    proc = _run_headless(
        ["close", "--report-dir", str(report_dir)],
        env,
        cwd=tmp_path,
    )
    assert proc.returncode == 3
    assert (
        f"not a printout: SoT present at {sot} — "
        "the close runs through session-handoff --write"
    ) in proc.stderr
    assert proc.stdout == ""
    assert not report_dir.exists() or not list(report_dir.iterdir())
    assert sot.read_text(encoding="utf-8") == sot_body
    assert list(home.rglob("*")) == []


def test_headless_close_help_names_absent_sot_refusal_and_degraded_printout():
    proc = subprocess.run(
        [sys.executable, str(HEADLESS_CLI), "close", "--help"],
        capture_output=True,
        text=True,
        cwd=str(SKILL_DIR),
    )
    assert proc.returncode == 0, proc.stderr
    assert "refuse when the live root has no SoT" in proc.stdout
    assert "--report-only-if-sot-absent" in proc.stdout


def test_init_root_places_files_through_the_resolved_subkey(tmp_path):
    target = tmp_path / "empty-root"
    plans = target / "plans"
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "harness_root": {"root": str(target), "roadmaps": str(plans)},
                "sot_path": "wave-current.md",
                "needs_you_path": "needs-you.md",
            }
        ),
        encoding="utf-8",
    )
    home = tmp_path / "home"
    home.mkdir()
    env = _env_without_root(home)

    created = _run(
        ["--init-root", str(target), "--config", str(config)],
        env,
        cwd=tmp_path,
    )
    assert created.returncode == 0, created.stderr
    sot = plans / "wave-current.md"
    needs = plans / "needs-you.md"
    assert sot.is_file()
    assert needs.is_file()
    assert "## 0" in sot.read_text(encoding="utf-8")
    assert "### Active waves" in sot.read_text(encoding="utf-8")
    needs_text = needs.read_text(encoding="utf-8")
    for header in NEEDS_YOU_HEADERS:
        assert header in needs_text, header
    assert not (target / "roadmaps" / "wave-current.md").exists()
    assert not (target / "roadmaps" / "needs-you.md").exists()

    env_read = _env_without_root(home, HARNESS_ROOT=str(target))
    printed = _run(["--config", str(config), "sot_path"], env_read, cwd=tmp_path)
    assert printed.returncode == 0, printed.stderr
    assert printed.stdout.strip() == str(sot)


def test_push_gate_names_the_root_fix_when_no_root_is_named(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = _env_without_root(home)
    proc = _run_headless(
        [
            "push-gate",
            "--env-json",
            "{}",
            "--guard-source-text",
            "GIT_GUARD_ALLOW_PUSH_REPOS=foundry\n",
        ],
        env,
        cwd=tmp_path,
    )
    assert proc.returncode == 2
    assert (
        "no harness root named: set HARNESS_ROOT=<path> or config harness_root.root"
        in proc.stdout
    )
