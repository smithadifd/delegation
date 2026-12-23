"""S7 — the four-skill sweep seam, seat-retro's slice (CS2 deliverable 3).

seat-retro had NO config.json before this row (brief deliverable 2); this
suite proves the new file resolves the same two seams as the other three
skills: S7a redirected-root, S7b default-equivalence. (sharpen now comes
from the pinned skills upstream; its slice of these seams is
test-install-upstream.sh case (19).)
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) + "/_lib")

import harness_root as hr  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_PATH = REPO_ROOT / "skills" / "seat-retro" / "config.json"

SOT_RELATIVE = Path("roadmaps/wave-current.md")


def _load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text())


def test_config_json_now_exists():
    assert CONFIG_PATH.is_file()


def test_config_carries_harness_root_and_sot_path():
    config = _load_config()
    assert "harness_root" in config
    assert config["sot_path"] == "wave-current.md"


def test_sot_path_joins_onto_the_roadmaps_subkey(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    config = _load_config()
    paths = hr.resolve(config, cwd=tmp_path)
    resolved = hr.resolve_relative(paths, "roadmaps", config["sot_path"])
    assert resolved == tmp_path / SOT_RELATIVE


def test_memory_note_parent_dir_is_under_the_running_users_home(monkeypatch, tmp_path):
    root = tmp_path / "root"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    config = _load_config()
    paths = hr.resolve(config)
    slug = str(root).replace("/", "-")
    assert paths.memory_index.parent == tmp_path / "home" / ".claude" / "projects" / slug / "memory"


def test_redirected_root_moves_sot_path_off_foundry(tmp_path, monkeypatch):
    (tmp_path / "roadmaps").mkdir()
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    config = _load_config()
    paths = hr.resolve(config)
    resolved = hr.resolve_relative(paths, "roadmaps", config["sot_path"])
    assert str(resolved).startswith(str(tmp_path))
    assert str(Path("~/foundry").expanduser()) not in str(resolved)

    slug = str(tmp_path).replace("/", "-")
    assert paths.memory_index.parent == Path(
        f"~/.claude/projects/{slug}/memory"
    ).expanduser()
