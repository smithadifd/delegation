"""S7 — the four-skill sweep seam, chart-wave's slice (CS2 deliverable 3).

Deliberately does NOT import `triage_wave` and never touches it. This suite
is scoped to the tracked `chart-wave/defaults.json`'s own path-valued keys, the
neutral base of the effective config; it runs in a tree that ships neither the
private `config.json` nor `triage_wave.py`. The private values live in
`test_chart_wave_private_config.py`.

Same two seams as sharpen's slice: S7a redirected-root, S7b
default-equivalence. (sharpen now comes from the pinned skills upstream;
its slice of these seams is test-install-upstream.sh case (19).)
`memory_index` is REMOVED as a standalone key (now provided identically by
`harness_root.memory_index`) — proven equivalent, not just absent.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) + "/_lib")

import harness_root as hr  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_PATH = REPO_ROOT / "skills" / "chart-wave" / "defaults.json"
SKILL_DIR = REPO_ROOT / "skills" / "chart-wave"

HISTORICAL = {
    "sot_path": Path("roadmaps/wave-current.md"),
    "calibration_sot": Path("roadmaps/calibration.md"),
    "model_routing_standard": Path("standards/model-routing.md"),
    "delegation_loop_standard": Path("standards/delegation-loop.md"),
    "growth_standard": Path("roadmaps/growth.md"),
}

SUBKEY_FOR_KEY = {
    "sot_path": "roadmaps",
    "calibration_sot": "roadmaps",
    "model_routing_standard": "standards",
    "delegation_loop_standard": "standards",
    "growth_standard": "roadmaps",
}

def _load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text())


def test_memory_index_key_is_removed_in_favour_of_harness_root():
    config = _load_config()
    assert "memory_index" not in config


def test_memory_index_equivalent_resolves_under_the_running_users_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    root = tmp_path / "root"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    config = _load_config()
    paths = hr.resolve(config)
    slug = str(root).replace("/", "-")
    assert paths.memory_index == home / ".claude" / "projects" / slug / "memory" / "MEMORY.md"


def test_swept_keys_carry_bare_filenames_not_absolute_literals():
    config = _load_config()
    for key in SUBKEY_FOR_KEY:
        value = config[key]
        assert not value.startswith("~") and not value.startswith("/"), (
            f"{key} still carries an absolute literal: {value!r}"
        )


def test_shipped_defaults_name_no_design_brief_and_no_commit_by_default():
    config = _load_config()
    assert config["design_briefs"] == []
    assert config["sot_commit"] is False


def test_resolution_joins_each_key_onto_its_subkey(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    config = _load_config()
    paths = hr.resolve(config, cwd=tmp_path)
    for key, subkey in SUBKEY_FOR_KEY.items():
        resolved = hr.resolve_relative(paths, subkey, config[key])
        assert resolved == tmp_path / HISTORICAL[key], f"{key} diverged from its expected path"


def test_globs_resolve_under_the_root(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    config = _load_config()
    paths = hr.resolve(config, cwd=tmp_path)
    assert str(hr.resolve_relative(paths, "roadmaps", config["roadmaps_glob"])) == str(
        tmp_path / "roadmaps/*.md"
    )
    assert str(hr.resolve_relative(paths, "topics", config["topics_glob"])) == str(
        tmp_path / "topics/*.md"
    )


def test_redirected_root_moves_every_swept_key_off_foundry(tmp_path, monkeypatch):
    for d in ("roadmaps", "standards", "decisions", "topics"):
        (tmp_path / d).mkdir()
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))

    config = _load_config()
    paths = hr.resolve(config)
    foundry = str(Path("~/foundry").expanduser())

    for key, subkey in SUBKEY_FOR_KEY.items():
        resolved = hr.resolve_relative(paths, subkey, config[key])
        assert str(resolved).startswith(str(tmp_path)), f"{key} did not move: {resolved}"
        assert foundry not in str(resolved)

    slug = str(tmp_path).replace("/", "-")
    assert paths.memory_index == Path(
        f"~/.claude/projects/{slug}/memory/MEMORY.md"
    ).expanduser()


def test_handoff_mirror_path_follows_the_delivery_seam(tmp_path, monkeypatch):
    """A redirected root whose delivery mapping names a mirror dir resolves to
    that dir, not Desktop. report_dir stays a ~/.claude/logs path. The shipped
    defaults carry no mirror literal: the declaration supplies the fallback.
    """
    import mirror_gap

    config = _load_config()
    assert "handoff_mirror_path" not in config
    assert config["report_dir"] == "~/.claude/logs/chart-wave/"

    root = tmp_path / "root"
    mirror = root / "mirror"
    mirror.mkdir(parents=True)
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    cfg = {
        "harness_root": {
            "root": str(root),
            "delivery": {"handoff_mirror_path": str(mirror)},
        },
        "handoff_mirror_path": "~/Desktop/CLAUDE-NEXT/",
    }
    resolved = mirror_gap.resolve_handoff_mirror_path(cfg)
    assert resolved == mirror
    assert resolved != Path("~/Desktop/CLAUDE-NEXT/").expanduser()


# --- the agent-facing text names the effective config, not config.json ------

SHIPPED_TEXT = [SKILL_DIR / "SKILL.md", *sorted((SKILL_DIR / "references").glob("*.md"))]


def _lines_naming_config_json():
    for path in SHIPPED_TEXT:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "config.json" in line:
                yield path, number, line


def test_shipped_text_treats_config_json_as_optional():
    hits = list(_lines_naming_config_json())
    rows = [line for _, _, line in hits if line.startswith("| `skills/chart-wave/config.json` |")]
    assert len(rows) == 1, "the files table must still name config.json as the optional overlay"
    assert "`mirror_gap.py` does not read it" in rows[0]
    for path, number, line in hits:
        assert (
            "when present" in line
            or "when that file is present" in line
            or "optional" in line
            or "defaults.json" in line
        ), f"{path.name}:{number} reads config.json as required: {line[:120]!r}"


def test_skill_sources_paragraph_names_defaults_then_overlay_then_override():
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "Paths come from the effective config: `defaults.json`" in text
    assert "Paths come from `config.json`" not in text


def test_reference_sites_read_the_effective_config():
    expected = {
        "05-active-waves-registry.md": "the effective config's `sot_path`",
        "06-scope-and-sources.md": "Paths come from the effective config",
        "10-step-0-calibration.md": "from the effective config",
        "11-step-1-locate-sot.md": "the effective config",
    }
    for name, phrase in expected.items():
        text = (SKILL_DIR / "references" / name).read_text(encoding="utf-8")
        assert phrase in text, f"{name} no longer names the effective config"
    files = (SKILL_DIR / "references" / "93-files.md").read_text(encoding="utf-8")
    assert "| `skills/chart-wave/defaults.json` |" in files
    optional_row = [
        line for line in files.splitlines() if line.startswith("| `skills/chart-wave/config.json` |")
    ]
    assert len(optional_row) == 1 and "optional" in optional_row[0]


def test_design_brief_rows_name_the_config_key_not_brace_lists():
    for path in (SKILL_DIR / "SKILL.md", SKILL_DIR / "references" / "06-scope-and-sources.md"):
        rows = [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("| Design briefs |")
        ]
        assert len(rows) == 1, path.name
        assert "<each design_briefs entry>.md" in rows[0], path.name
        assert "{" not in rows[0], f"{path.name} still lists brief names as a brace list"


# --- the trust standards: classes from the core, grants from the instance ----

import pytest  # noqa: E402

TRUST_KEYS = ("trust_ladder_standard", "trust_grants_standard")


def _trust_paths(tmp_path, monkeypatch, *, instance=(), core=(), override=()):
    """A resolver over scratch instance and core standards folders holding the
    named files, so the ordered search runs against real directories."""
    root = tmp_path / "root"
    core_dir = tmp_path / "core"
    (root / "standards").mkdir(parents=True)
    core_dir.mkdir()
    for name in instance:
        (root / "standards" / name).write_text("# instance\n", encoding="utf-8")
    for name in core:
        (core_dir / name).write_text("# core\n", encoding="utf-8")
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    config = _load_config()
    config["harness_root"] = {
        **config["harness_root"],
        "core_standards": str(core_dir),
        "standards_override": list(override),
    }
    return hr.resolve(config, cwd=tmp_path), root, core_dir


def test_trust_keys_are_bare_filenames_named_trust_ladder_and_trust_grants():
    config = _load_config()
    for key in TRUST_KEYS:
        assert not config[key].startswith(("~", "/")), f"{key} carries an absolute literal"
    assert config["trust_ladder_standard"] == "trust-ladder.md"
    assert config["trust_grants_standard"] == "trust-grants.md"


def test_ladder_only_in_the_core_resolves_to_the_core(tmp_path, monkeypatch):
    paths, root, core_dir = _trust_paths(tmp_path, monkeypatch, core=("trust-ladder.md",))
    resolved = hr.resolve_standard(paths, _load_config()["trust_ladder_standard"])
    assert resolved == core_dir / "trust-ladder.md"
    assert root not in resolved.parents


def test_ladder_in_both_places_without_an_override_is_a_named_refusal(tmp_path, monkeypatch):
    paths, root, core_dir = _trust_paths(
        tmp_path, monkeypatch, instance=("trust-ladder.md",), core=("trust-ladder.md",)
    )
    with pytest.raises(hr.StandardAmbiguous) as excinfo:
        hr.resolve_standard(paths, _load_config()["trust_ladder_standard"])
    message = str(excinfo.value)
    assert "trust-ladder.md" in message
    assert str(root / "standards" / "trust-ladder.md") in message
    assert str(core_dir / "trust-ladder.md") in message


def test_grants_in_the_instance_resolve_to_the_instance(tmp_path, monkeypatch):
    paths, root, _core = _trust_paths(tmp_path, monkeypatch, instance=("trust-grants.md",))
    resolved = hr.resolve_standard(paths, _load_config()["trust_grants_standard"])
    assert resolved == root / "standards" / "trust-grants.md"


def test_grants_missing_everywhere_is_a_named_refusal(tmp_path, monkeypatch):
    paths, root, core_dir = _trust_paths(tmp_path, monkeypatch)
    with pytest.raises(hr.StandardAbsent) as excinfo:
        hr.resolve_standard(paths, _load_config()["trust_grants_standard"])
    message = str(excinfo.value)
    assert "trust-grants.md" in message
    assert str(root / "standards" / "trust-grants.md") in message
    assert str(core_dir / "trust-grants.md") in message


# --- per-field precedence for the core standards folder ---------------------


def test_core_standards_follow_the_environment_when_the_defaults_set_none(tmp_path, monkeypatch):
    """`defaults.json` leaves `harness_root.core_standards` unset, so the
    environment variable still decides the core folder."""
    env_core = tmp_path / "env-core"
    env_core.mkdir()
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path / "root"))
    monkeypatch.setenv("HARNESS_CORE_STANDARDS", str(env_core))
    paths = hr.resolve(_load_config(), cwd=tmp_path)
    assert paths.core_standards == env_core


def test_a_configured_core_standards_folder_beats_the_environment(tmp_path, monkeypatch):
    env_core = tmp_path / "env-core"
    cfg_core = tmp_path / "cfg-core"
    env_core.mkdir()
    cfg_core.mkdir()
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path / "root"))
    monkeypatch.setenv("HARNESS_CORE_STANDARDS", str(env_core))
    config = _load_config()
    config["harness_root"] = {**config["harness_root"], "core_standards": str(cfg_core)}
    assert hr.resolve(config, cwd=tmp_path).core_standards == cfg_core
