"""A close run from a linked checkout writes that checkout's SoT; the
primary clone's `roadmaps/` tree stays clean.

One observable: with no `HARNESS_ROOT` and no config root, `resolve()`
from a linked worktree of the pinned repository returns that worktree (not
the primary); the post-stamp rail then sees empty porcelain on the primary,
and names the stray path when it is not empty.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent
LIB_DIR = SKILL_DIR.parent / "_lib"
RAIL = SKILL_DIR / "primary_clean_rail.py"

sys.path.insert(0, str(LIB_DIR))
import harness_root as hr  # noqa: E402


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=check,
        capture_output=True,
        text=True,
    )


PIN = "github.com/example/config-repo"


def _init_primary(path: Path, origin: str = "git@github.com:example/config-repo.git") -> Path:
    path.mkdir(parents=True)
    (path / hr.ROOT_MARKER).touch()
    (path / "roadmaps").mkdir()
    (path / "roadmaps" / "wave-current.md").write_text("# SoT\n", encoding="utf-8")
    _git(path, "init", "-q")
    _git(path, "config", "user.name", "test")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "commit.gpgsign", "false")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "init")
    _git(path, "remote", "add", "origin", origin)
    return path


def _run_rail(root: Path, primary: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            str(RAIL),
            "--root",
            str(root),
            "--primary",
            str(primary),
        ],
        capture_output=True,
        text=True,
        env=env,
    )


def _run_rail_default_primary(root: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(RAIL), "--root", str(root)],
        capture_output=True,
        text=True,
        env=env,
    )


def test_close_from_a_worktree_leaves_the_primary_roadmaps_clean(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("HARNESS_ROOT", raising=False)

    primary = _init_primary(tmp_path / "primary")
    worktree = tmp_path / "worktree"
    _git(primary, "worktree", "add", "--detach", str(worktree))

    independent_toplevel = _git(worktree, "rev-parse", "--show-toplevel").stdout.strip()
    assert independent_toplevel == str(worktree)

    monkeypatch.chdir(worktree)
    paths = hr.resolve({"harness_root": {"git_guard": PIN}})
    assert paths.root == Path(independent_toplevel)
    assert paths.root != primary.resolve()

    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    env["HOME"] = str(home)

    clean = _run_rail(Path(independent_toplevel), primary, env)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert f"primary_clean: {primary}" in clean.stdout

    (primary / "roadmaps" / "wave-current.md").write_text("# SoT\nstray\n", encoding="utf-8")
    dirty = _run_rail(Path(independent_toplevel), primary, env)
    assert dirty.returncode != 0
    named = dirty.stdout + dirty.stderr
    assert "roadmaps/wave-current.md" in named


def test_rail_na_when_root_is_the_primary(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("HARNESS_ROOT", raising=False)
    primary = _init_primary(tmp_path / "primary")
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    env["HOME"] = str(home)
    named = _run_rail(primary, primary, env)
    assert named.returncode == 0, named.stdout + named.stderr
    assert "primary_clean: n/a — root is the primary" in named.stdout
    defaulted = _run_rail_default_primary(primary, env)
    assert defaulted.returncode == 0, defaulted.stdout + defaulted.stderr
    assert "primary_clean: n/a — root is the primary" in defaulted.stdout


def test_rail_defaults_primary_to_the_main_worktree_of_root(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("HARNESS_ROOT", raising=False)
    primary = _init_primary(tmp_path / "primary")
    worktree = tmp_path / "worktree"
    _git(primary, "worktree", "add", "--detach", str(worktree))
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    env["HOME"] = str(home)
    clean = _run_rail_default_primary(worktree, env)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert f"primary_clean: {primary}" in clean.stdout

    (primary / "roadmaps" / "wave-current.md").write_text("# SoT\nstray\n", encoding="utf-8")
    dirty = _run_rail_default_primary(worktree, env)
    assert dirty.returncode == 1, dirty.stdout + dirty.stderr
    assert "roadmaps/wave-current.md" in dirty.stdout


def test_rail_never_falls_back_to_a_home_directory_clone(tmp_path, monkeypatch):
    """A clone under HOME is no reference: the default primary comes from the
    root's own repository, so a foreign root is reported n/a, never checked
    against a path the rail guessed."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("HARNESS_ROOT", raising=False)
    home_clone = _init_primary(home / "config-clone")
    foreign = _init_primary(
        tmp_path / "other", origin="git@github.com:example/other-repo.git"
    )
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    env["HOME"] = str(home)
    result = _run_rail_default_primary(foreign, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "primary_clean: n/a — root is the primary" in result.stdout
    assert str(home_clone) not in result.stdout
