"""Throwaway-root mirror-gap scan reads the root's own mirror dir."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import mirror_gap

REAL_DESKTOP_MIRROR = str(Path("~/Desktop/CLAUDE-NEXT").expanduser())


def test_throwaway_root_scan_reports_gap_from_root_mirror_not_desktop(
    tmp_path, monkeypatch
):
    root = tmp_path / "root"
    mirror = root / "mirror"
    mirror.mkdir(parents=True)
    (mirror / "2026-09-16-wave-current-session381.md").write_text("381\n")
    (mirror / "2026-09-16-wave-current-session383.md").write_text("383\n")

    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    monkeypatch.setenv("HOME", str(empty_home))
    monkeypatch.setenv("HARNESS_ROOT", str(root))

    listed: list[str] = []
    orig_iterdir = Path.iterdir

    def tracking_iterdir(self):
        listed.append(str(self))
        return orig_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", tracking_iterdir)

    orig_scandir = os.scandir

    def tracking_scandir(path):
        listed.append(str(path))
        return orig_scandir(path)

    monkeypatch.setattr(os, "scandir", tracking_scandir)

    cfg = {
        "harness_root": {
            "root": str(root),
            "delivery": {"handoff_mirror_path": str(mirror)},
        },
        "handoff_mirror_path": "~/Desktop/CLAUDE-NEXT/",
        "sot_path": "wave-current.md",
    }
    result = mirror_gap.scan(cfg)

    assert result.mirror_dir == mirror
    assert result.gaps == (382,)
    assert result.checked == (381, 383)
    assert not any(
        p == REAL_DESKTOP_MIRROR or p.startswith(REAL_DESKTOP_MIRROR + os.sep)
        for p in listed
    )
    assert any(str(mirror) == p or p.startswith(str(mirror) + os.sep) for p in listed)


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = "skills/chart-wave/mirror_gap.py"


def _sandbox_env(tmp_path: Path, root: Path) -> dict[str, str]:
    home = tmp_path / "empty-home"
    home.mkdir(exist_ok=True)
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["HARNESS_ROOT"] = str(root)
    return env


def _write_config(tmp_path: Path, root: Path, delivery: str) -> Path:
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps(
            {
                "harness_root": {
                    "root": str(root),
                    "delivery": {"handoff_mirror_path": delivery},
                },
                "handoff_mirror_path": "~/Desktop/CLAUDE-NEXT/",
                "sot_path": "wave-current.md",
            }
        ),
        encoding="utf-8",
    )
    return cfg


def _run_cli(tmp_path: Path, root: Path, delivery: str, argv: list[str]):
    cfg = _write_config(tmp_path, root, delivery)
    return subprocess.run(
        [sys.executable, SCRIPT, "--config", str(cfg), *argv],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        env=_sandbox_env(tmp_path, root),
    )


def test_relative_delivery_path_joins_onto_the_resolved_root(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    cfg = {
        "harness_root": {
            "root": str(root),
            "delivery": {"handoff_mirror_path": "relmirror"},
        },
        "handoff_mirror_path": "~/Desktop/CLAUDE-NEXT/",
    }
    assert mirror_gap.resolve_handoff_mirror_path(cfg) == root / "relmirror"


def test_cli_dir_prints_the_root_mirror_under_harness_root(tmp_path):
    root = tmp_path / "root"
    mirror = root / "relmirror"
    mirror.mkdir(parents=True)
    proc = _run_cli(tmp_path, root, "relmirror", ["--dir"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(mirror)


def test_cli_scan_exits_2_when_gaps_are_found(tmp_path):
    root = tmp_path / "root"
    mirror = root / "relmirror"
    mirror.mkdir(parents=True)
    (mirror / "2026-09-16-wave-current-session381.md").write_text("381\n")
    (mirror / "2026-09-16-wave-current-session383.md").write_text("383\n")
    proc = _run_cli(tmp_path, root, "relmirror", [])
    assert proc.returncode == 2, proc.stderr
    assert "#382" in proc.stdout


def test_cli_scan_exits_0_when_the_sequence_is_clean(tmp_path):
    root = tmp_path / "root"
    mirror = root / "relmirror"
    mirror.mkdir(parents=True)
    (mirror / "2026-09-16-wave-current-session381.md").write_text("381\n")
    (mirror / "2026-09-16-wave-current-session382.md").write_text("382\n")
    proc = _run_cli(tmp_path, root, "relmirror", [])
    assert proc.returncode == 0, proc.stderr
    assert "0 gaps" in proc.stdout


def test_cli_scan_exits_3_absent_when_the_mirror_dir_is_missing(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    proc = _run_cli(tmp_path, root, "relmirror", [])
    assert proc.returncode == 3, proc.stderr
    assert "absent" in proc.stdout.split()


def test_cli_scan_exits_3_inapplicable_when_no_primary_stem_files(tmp_path):
    root = tmp_path / "root"
    mirror = root / "relmirror"
    mirror.mkdir(parents=True)
    (mirror / "notes.txt").write_text("not a session file\n")
    proc = _run_cli(tmp_path, root, "relmirror", [])
    assert proc.returncode == 3, proc.stderr
    assert "inapplicable" in proc.stdout.split()
    assert "absent" not in proc.stdout.split()


def test_cli_without_a_root_prints_the_fix_without_a_traceback(tmp_path):
    home = tmp_path / "empty-home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    env["HOME"] = str(home)
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / SCRIPT), "--dir"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 2
    assert "export HARNESS_ROOT=" in proc.stderr
    assert "Traceback" not in proc.stderr
    assert proc.stdout == ""


# --- a tree that ships `defaults.json` but not the private `config.json` ------

SKILLS_DIR = REPO_ROOT / "skills"


def _scratch_chart_wave(tmp_path: Path, *, defaults="copy") -> Path:
    """A scratch skills tree holding a COPY of `mirror_gap.py` and its tracked
    defaults, with the shared libraries linked in. It carries no `config.json`,
    the shape of the public loop tree. `defaults` is "copy", None (no file) or
    the exact text to write."""
    skills = tmp_path / "scratch" / "skills"
    chart = skills / "chart-wave"
    chart.mkdir(parents=True)
    shutil.copyfile(SKILLS_DIR / "chart-wave" / "mirror_gap.py", chart / "mirror_gap.py")
    if defaults == "copy":
        shutil.copyfile(SKILLS_DIR / "chart-wave" / "defaults.json", chart / "defaults.json")
    elif defaults is not None:
        (chart / "defaults.json").write_text(defaults, encoding="utf-8")
    (skills / "_lib").symlink_to(SKILLS_DIR / "_lib")
    (skills / "session-handoff").symlink_to(SKILLS_DIR / "session-handoff")
    return chart.resolve()


def _scratch_env(tmp_path: Path, *, root: Path | None) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    env["HOME"] = str(home)
    if root is not None:
        env["HARNESS_ROOT"] = str(root)
    return env


def _override_path(tmp_path: Path) -> Path:
    """The per-user override under the scratch home, its folder created."""
    override = tmp_path / "home" / ".claude" / "skill-config" / "chart-wave.json"
    override.parent.mkdir(parents=True)
    return override


def _run_scratch(chart: Path, tmp_path: Path, argv: list[str], *, root: Path | None):
    return subprocess.run(
        [sys.executable, str(chart / "mirror_gap.py"), *argv],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        env=_scratch_env(tmp_path, root=root),
    )


def test_cli_dir_without_a_private_config_falls_back_to_the_declaration(tmp_path):
    chart = _scratch_chart_wave(tmp_path)
    assert not (chart / "config.json").exists()
    root = tmp_path / "root"
    root.mkdir()
    proc = _run_scratch(chart, tmp_path, ["--dir"], root=root)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(tmp_path / "home" / "example-mirror")


def test_cli_dir_uses_sparse_chart_wave_override_root(tmp_path):
    chart = _scratch_chart_wave(tmp_path)
    home = tmp_path / "home"
    root = tmp_path / "root"
    _override_path(tmp_path).write_text(
        json.dumps({"harness_root": {"root": str(root)}}),
        encoding="utf-8",
    )
    proc = _run_scratch(chart, tmp_path, ["--dir"], root=None)
    assert proc.returncode == 0, proc.stderr
    # With no private config the declaration's mirror directory is the fallback.
    assert proc.stdout.strip() == str(home / "example-mirror")


def test_cli_dir_override_wins_over_the_shipped_defaults(tmp_path):
    defaults = json.loads((SKILLS_DIR / "chart-wave" / "defaults.json").read_text())
    defaults["handoff_mirror_path"] = str(tmp_path / "defaults-mirror")
    chart = _scratch_chart_wave(tmp_path, defaults=json.dumps(defaults))
    _override_path(tmp_path).write_text(
        json.dumps({"handoff_mirror_path": str(tmp_path / "override-mirror")}),
        encoding="utf-8",
    )
    root = tmp_path / "root"
    root.mkdir()
    proc = _run_scratch(chart, tmp_path, ["--dir"], root=root)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(tmp_path / "override-mirror")


def test_cli_dir_ignores_a_config_json_beside_the_script(tmp_path):
    chart = _scratch_chart_wave(tmp_path)
    (chart / "config.json").write_text(
        json.dumps({"handoff_mirror_path": str(tmp_path / "config-mirror")}),
        encoding="utf-8",
    )
    root = tmp_path / "root"
    root.mkdir()
    proc = _run_scratch(chart, tmp_path, ["--dir"], root=root)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(tmp_path / "home" / "example-mirror")


def test_cli_without_a_root_in_a_tree_with_no_private_config_prints_the_fix(tmp_path):
    chart = _scratch_chart_wave(tmp_path)
    proc = _run_scratch(chart, tmp_path, ["--dir"], root=None)
    assert proc.returncode == 2
    assert "export HARNESS_ROOT=" in proc.stderr
    assert "Traceback" not in proc.stderr
    assert proc.stdout == ""


def test_cli_malformed_override_exits_2_and_names_the_path(tmp_path):
    chart = _scratch_chart_wave(tmp_path)
    override = _override_path(tmp_path)
    override.write_text("{not json", encoding="utf-8")
    root = tmp_path / "root"
    root.mkdir()
    proc = _run_scratch(chart, tmp_path, ["--dir"], root=root)
    assert proc.returncode == 2
    assert str(override) in proc.stderr
    assert "Traceback" not in proc.stderr
    assert proc.stdout == ""


def test_cli_override_that_is_not_an_object_exits_2_and_names_the_path(tmp_path):
    chart = _scratch_chart_wave(tmp_path)
    override = _override_path(tmp_path)
    override.write_text("[]", encoding="utf-8")
    root = tmp_path / "root"
    root.mkdir()
    proc = _run_scratch(chart, tmp_path, ["--dir"], root=root)
    assert proc.returncode == 2
    assert str(override) in proc.stderr
    assert "Traceback" not in proc.stderr
    assert proc.stdout == ""


def test_cli_dangling_symlink_for_the_override_exits_2_and_names_the_path(tmp_path):
    chart = _scratch_chart_wave(tmp_path)
    override = _override_path(tmp_path)
    override.symlink_to(tmp_path / "nowhere.json")
    root = tmp_path / "root"
    root.mkdir()
    proc = _run_scratch(chart, tmp_path, ["--dir"], root=root)
    assert proc.returncode == 2
    assert str(override) in proc.stderr
    assert "Traceback" not in proc.stderr
    assert proc.stdout == ""


def test_cli_missing_defaults_exits_2_with_the_named_refusal(tmp_path):
    chart = _scratch_chart_wave(tmp_path, defaults=None)
    root = tmp_path / "root"
    root.mkdir()
    proc = _run_scratch(chart, tmp_path, ["--dir"], root=root)
    assert proc.returncode == 2
    assert f"chart_wave_defaults_unreadable: {chart / 'defaults.json'}" in proc.stderr
    assert "Traceback" not in proc.stderr
    assert proc.stdout == ""


def test_cli_defaults_that_are_not_an_object_exit_2_with_the_named_refusal(tmp_path):
    chart = _scratch_chart_wave(tmp_path, defaults="[]")
    root = tmp_path / "root"
    root.mkdir()
    proc = _run_scratch(chart, tmp_path, ["--dir"], root=root)
    assert proc.returncode == 2
    assert f"chart_wave_defaults_unreadable: {chart / 'defaults.json'}" in proc.stderr
    assert proc.stdout == ""


def test_cli_malformed_defaults_exit_2_with_the_named_refusal(tmp_path):
    chart = _scratch_chart_wave(tmp_path, defaults="{not json")
    root = tmp_path / "root"
    root.mkdir()
    proc = _run_scratch(chart, tmp_path, ["--dir"], root=root)
    assert proc.returncode == 2
    assert "chart_wave_defaults_unreadable:" in proc.stderr
    assert proc.stdout == ""


def test_explicit_config_does_not_merge_the_shipped_defaults(tmp_path):
    # The scratch defaults name `x.md` as the SoT. An explicit config that
    # sets no `sot_path` must keep the in-code fallback (`wave-current`), so a
    # mirror holding only wave-current sessions is scanned for those.
    defaults = json.loads((SKILLS_DIR / "chart-wave" / "defaults.json").read_text())
    defaults["sot_path"] = "x.md"
    chart = _scratch_chart_wave(tmp_path, defaults=json.dumps(defaults))
    root = tmp_path / "root"
    mirror = root / "relmirror"
    mirror.mkdir(parents=True)
    (mirror / "2026-09-16-wave-current-session381.md").write_text("381\n")
    (mirror / "2026-09-16-wave-current-session383.md").write_text("383\n")
    cfg = tmp_path / "explicit.json"
    cfg.write_text(
        json.dumps(
            {"harness_root": {"root": str(root), "delivery": {"handoff_mirror_path": "relmirror"}}}
        ),
        encoding="utf-8",
    )
    proc = _run_scratch(chart, tmp_path, ["--config", str(cfg)], root=root)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "gaps: #382" in proc.stdout


def test_cli_missing_close_paths_meter_declaration_exits_2_naming_it(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    empty_config_home = tmp_path / "empty-config-home"
    empty_config_home.mkdir()
    env = _sandbox_env(tmp_path, root)
    env["XDG_CONFIG_HOME"] = str(empty_config_home)
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / SCRIPT), "--dir"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 2
    assert proc.stderr.startswith(
        "mirror_gap: invalid close-paths-meter declaration (missing): "
    ), proc.stderr
    assert "close-paths-meter.json" in proc.stderr
    assert "Traceback" not in proc.stderr
    assert proc.stdout == ""



def test_cli_malformed_config_exits_2_and_names_the_path(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    cfg = tmp_path / "bad.json"
    cfg.write_text("{not json", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, SCRIPT, "--config", str(cfg), "--dir"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        env=_sandbox_env(tmp_path, root),
    )
    assert proc.returncode == 2
    assert str(cfg) in proc.stderr
    desktop = str((tmp_path / "empty-home" / "Desktop" / "CLAUDE-NEXT").resolve())
    assert desktop not in proc.stdout
    assert "Desktop" not in proc.stdout


def test_cli_missing_config_exits_2_and_names_the_path(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    cfg = tmp_path / "missing.json"
    proc = subprocess.run(
        [sys.executable, SCRIPT, "--config", str(cfg), "--dir"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        env=_sandbox_env(tmp_path, root),
    )
    assert proc.returncode == 2
    assert str(cfg) in proc.stderr
    assert "Desktop" not in proc.stdout
