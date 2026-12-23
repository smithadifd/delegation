"""The trust standards: classes from the core, grants from the instance.

`trust_ladder_standard` and `trust_grants_standard` are found by the ordered
standards search (instance, then core, refusing a name found in both), not by
a join onto the instance `standards` folder. Every case runs against scratch
instance and core folders; nothing reads a real harness root.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import harness_paths

SKILL_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = SKILL_DIR / "config.json"
CLI = SKILL_DIR / "harness_paths.py"
hr = harness_paths.harness_root


def _config(core_dir: Path, override=()) -> dict:
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    config["harness_root"] = {
        **config["harness_root"],
        "core_standards": str(core_dir),
        "standards_override": list(override),
    }
    return config


def _scratch(tmp_path: Path, *, instance=(), core=()):
    root = tmp_path / "root"
    core_dir = tmp_path / "core"
    (root / "standards").mkdir(parents=True)
    core_dir.mkdir()
    for name in instance:
        (root / "standards" / name).write_text("# instance\n", encoding="utf-8")
    for name in core:
        (core_dir / name).write_text("# core\n", encoding="utf-8")
    return root, core_dir


def test_config_names_both_trust_standards_as_bare_filenames():
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    assert config["trust_ladder_standard"] == "trust-ladder.md"
    assert config["trust_grants_standard"] == "trust-grants.md"


def test_ladder_only_in_the_core_resolves_to_the_core(tmp_path, monkeypatch):
    root, core_dir = _scratch(tmp_path, instance=("trust-grants.md",), core=("trust-ladder.md",))
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    resolved = harness_paths.resolve_paths(_config(core_dir), require_root=True)
    assert resolved["trust_ladder_standard"] == core_dir / "trust-ladder.md"


def test_ladder_in_both_places_without_an_override_surfaces_a_named_refusal(tmp_path, monkeypatch):
    root, core_dir = _scratch(
        tmp_path,
        instance=("trust-ladder.md", "trust-grants.md"),
        core=("trust-ladder.md",),
    )
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    config = _config(core_dir)
    with pytest.raises(hr.StandardAmbiguous) as excinfo:
        harness_paths.resolve_paths(config, strict_standards=True)
    message = str(excinfo.value)
    assert "trust-ladder.md" in message
    assert str(root / "standards" / "trust-ladder.md") in message
    assert str(core_dir / "trust-ladder.md") in message
    # The non-strict set leaves the refused key out instead of guessing a path.
    resolved, refusals = harness_paths.resolve_paths_with_refusals(config)
    assert "trust_ladder_standard" not in resolved
    assert set(refusals) == {"trust_ladder_standard"}
    assert isinstance(refusals["trust_ladder_standard"], hr.StandardAmbiguous)


def test_a_declared_override_lets_the_instance_ladder_win(tmp_path, monkeypatch):
    root, core_dir = _scratch(
        tmp_path,
        instance=("trust-ladder.md", "trust-grants.md"),
        core=("trust-ladder.md",),
    )
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    resolved = harness_paths.resolve_paths(
        _config(core_dir, override=("trust-ladder.md",)), strict_standards=True
    )
    assert resolved["trust_ladder_standard"] == root / "standards" / "trust-ladder.md"


def test_grants_in_the_instance_resolve_to_the_instance(tmp_path, monkeypatch):
    root, core_dir = _scratch(tmp_path, instance=("trust-grants.md",), core=("trust-ladder.md",))
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    resolved = harness_paths.resolve_paths(_config(core_dir), strict_standards=True)
    assert resolved["trust_grants_standard"] == root / "standards" / "trust-grants.md"


def test_grants_missing_everywhere_is_a_named_refusal(tmp_path, monkeypatch):
    root, core_dir = _scratch(tmp_path, core=("trust-ladder.md",))
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    config = _config(core_dir)
    with pytest.raises(hr.StandardAbsent) as excinfo:
        harness_paths.resolve_paths(config, strict_standards=True)
    message = str(excinfo.value)
    assert "trust-grants.md" in message
    assert str(root / "standards" / "trust-grants.md") in message
    assert str(core_dir / "trust-grants.md") in message
    resolved = harness_paths.resolve_paths(config)
    assert "trust_grants_standard" not in resolved
    assert resolved["trust_ladder_standard"] == core_dir / "trust-ladder.md"


def _run_cli(args, root: Path, core_dir: Path, tmp_path: Path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps(_config(core_dir)), encoding="utf-8")
    env = dict(os.environ, HARNESS_ROOT=str(root))
    return subprocess.run(
        [sys.executable, str(CLI), "--config", str(config), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


def test_cli_prints_the_ladder_from_the_core_and_the_grants_from_the_instance(tmp_path):
    root, core_dir = _scratch(tmp_path, instance=("trust-grants.md",), core=("trust-ladder.md",))
    ladder = _run_cli(["trust_ladder_standard"], root, core_dir, tmp_path)
    grants = _run_cli(["trust_grants_standard"], root, core_dir, tmp_path)
    assert ladder.returncode == 0, ladder.stderr
    assert ladder.stdout == f"{core_dir}/trust-ladder.md\n"
    assert grants.returncode == 0, grants.stderr
    assert grants.stdout == f"{root}/standards/trust-grants.md\n"


def test_cli_names_the_refusal_and_prints_no_path_for_a_missing_grants_file(tmp_path):
    root, core_dir = _scratch(tmp_path, core=("trust-ladder.md",))
    proc = _run_cli(["trust_grants_standard"], root, core_dir, tmp_path)
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "trust-grants.md" in proc.stderr
    # A key that is not refused still prints, so one missing standard does not hide the rest.
    other = _run_cli(["sot_path"], root, core_dir, tmp_path)
    assert other.returncode == 0, other.stderr
    # The full listing refuses rather than printing a partial set.
    listing = _run_cli([], root, core_dir, tmp_path)
    assert listing.returncode == 2
    assert listing.stdout == ""
    assert "trust-grants.md" in listing.stderr


def test_cli_names_an_ambiguous_ladder(tmp_path):
    root, core_dir = _scratch(
        tmp_path, instance=("trust-ladder.md", "trust-grants.md"), core=("trust-ladder.md",)
    )
    proc = _run_cli(["trust_ladder_standard"], root, core_dir, tmp_path)
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "trust-ladder.md" in proc.stderr
    assert "standards_override" in proc.stderr
