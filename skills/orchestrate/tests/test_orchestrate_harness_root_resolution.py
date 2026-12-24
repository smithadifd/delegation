"""S1/S2 — orchestrate's own literal sweep through the shared resolver (CS3,
`harness-reconstruction.md` § 1 orchestrate + § 2 D1).

Same two seams CS2 already proved at the resolver call sites in chart-wave/
sharpen (see `skills/chart-wave/tests/test_chart_wave_harness_root_resolution.py`
for the fuller seam narrative this mirrors): S1 default-equivalence — at the
resolver's default root, every swept key in `orchestrate/config.json` still
resolves to the exact literal it carried before this sweep; S2 redirected-root
— with `HARNESS_ROOT` pointed at a throwaway dir, every swept key resolves
inside that dir and never under `~/foundry`. `memory_index` is REMOVED as a
standalone key here too (now provided identically by
`harness_root.memory_index`) — proven equivalent, not just absent, the same
class of assertion CS2's own suite makes for chart-wave/sharpen.

Deliberately does NOT touch `seam_vocabulary`, `mid_wave_ask_script`,
`close_escalation_reviewer_agent`, `meter_board.py` or `herald_repo` — none
is a `harness_root` path (they are `~/claude-toolkit`/herald checkout paths,
a different subsystem), and this suite asserts their SHAPE is unchanged as
the negative-space half of the sweep.

S-config-consumer (mid-build steer, after CS2's fresh review caught
`triage_wave.py` reading `chart-wave/config.json`'s swept `sot_path` as a
raw literal instead of through the resolver — a real entrypoint silently
breaking at the DEFAULT root even though the resolver-call-site tests above
all passed). Static check: `test_no_orchestrate_py_file_reads_a_swept_config_key_as_a_raw_literal`
greps every `.py` file in `skills/orchestrate/` (this suite excluded) for a
direct `config["<swept-key>"]` / `config.get("<swept-key>")` read — none
exists today (`mid_wave_ask.py`, `pr_body_edit.py`, `review_split.py`,
`review_summary.py` are all pure-CLI-args tools that never open
`config.json` at all), and this test trips the moment one is added without
routing through `harness_root.resolve()`/`resolve_relative()` first. Dynamic
check: `test_mid_wave_ask_dry_run_never_touches_harness_root_paths` runs the
ONE real runnable entrypoint under `skills/orchestrate/` (`mid_wave_ask.py
mint --dry-run`) as a subprocess with `HOME` redirected to an EMPTY tmp dir
(no `foundry/` inside it at all) and proves it still succeeds — if the
script secretly depended on any swept key's default-resolved path, this
would fail with ENOENT instead. The one real AUTOMATED consumer of the
swept keys, `docs/harness-map/render.py` (a different skill's map
generator, mapping `orchestrate`'s `config.json` `sot_path` at the `ROLL`
stage), is a cross-row, already-flagged concern (CS2's PR body; the CS3
build brief's own harness-map clause) — reported in the PR body's own
`--check` run, never patched here.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(
    0,
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    + "/_lib",
)

import harness_root as hr  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_PATH = REPO_ROOT / "skills" / "orchestrate" / "config.json"

HISTORICAL = {
    "sot_path": Path("roadmaps/wave-current.md"),
    "delegation_loop_standard": Path("standards/delegation-loop.md"),
    "model_routing_standard": Path("standards/model-routing.md"),
    "cross_model_consult_roadmap": Path("roadmaps/cross-model-consult.md"),
    "needs_you_path": Path("roadmaps/needs-you.md"),
    "loop_chaining_brief": Path("roadmaps/sharpen-loop-chaining-2026-08-20.md"),
}

SUBKEY_FOR_KEY = {
    "sot_path": "roadmaps",
    "delegation_loop_standard": "standards",
    "model_routing_standard": "standards",
    "cross_model_consult_roadmap": "roadmaps",
    "needs_you_path": "roadmaps",
    "loop_chaining_brief": "roadmaps",
}

# The three toolkit checkout paths D1 does not cover remain absolute;
# transport selection belongs to the question socket declaration.
OUT_OF_SCOPE_ABSOLUTE_KEYS = {
    "seam_vocabulary": "~/claude-toolkit/skills/orchestrate/references/codebase-design.md",
    "mid_wave_ask_script": "~/claude-toolkit/skills/orchestrate/mid_wave_ask.py",
    "close_escalation_reviewer_agent": "~/claude-toolkit/agents/close-escalation-reviewer.md",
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


def test_resolution_joins_each_key_onto_its_subkey(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    config = _load_config()
    paths = hr.resolve(config, cwd=tmp_path)
    for key, subkey in SUBKEY_FOR_KEY.items():
        resolved = hr.resolve_relative(paths, subkey, config[key])
        assert resolved == tmp_path / HISTORICAL[key], f"{key} diverged from its expected path"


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


def test_out_of_scope_checkout_paths_stay_absolute_and_unchanged():
    """Negative-space assertion: toolkit checkout paths are
    NOT harness_root paths and this sweep must not touch them.
    """
    config = _load_config()
    for key, expected in OUT_OF_SCOPE_ABSOLUTE_KEYS.items():
        assert config[key] == expected, f"{key} changed shape unexpectedly: {config[key]!r}"


# --- S-config-consumer (mid-build steer) ------------------------------------

ORCHESTRATE_DIR = REPO_ROOT / "skills" / "orchestrate"
SWEPT_KEYS = tuple(SUBKEY_FOR_KEY) + ("memory_index",)


def test_no_orchestrate_py_file_reads_a_swept_config_key_as_a_raw_literal():
    """The CS2-class bug: a real script reading `config["sot_path"]` (or
    `.get("sot_path")`) directly, never through `harness_root.resolve()` /
    `resolve_relative()`, silently opens the WRONG (relative, cwd-anchored)
    path at the default root once the key is swept to a bare filename. Grep
    every non-test `.py` file under `skills/orchestrate/` for a direct read
    of any of the 7 swept keys — none exists today; this trips the day one
    does, forcing a resolver call site rather than a silent literal read.
    """
    key_pattern = re.compile(
        r'config(?:\.get)?\[?\(?["\']('
        + "|".join(re.escape(k) for k in SWEPT_KEYS)
        + r')["\']'
    )
    offenders = []
    for path in sorted(ORCHESTRATE_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if key_pattern.search(text):
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == [], (
        f"found a raw config-key read outside the resolver in: {offenders} "
        "— route it through harness_root.resolve()/resolve_relative() instead"
    )


def test_mid_wave_ask_dry_run_never_touches_harness_root_paths(tmp_path):
    """The one real runnable entrypoint under `skills/orchestrate/`
    (`mid_wave_ask.py mint --dry-run`) proven independent of `harness_root`
    at the REAL entrypoint, not just at the resolver call sites: run it as a
    subprocess with `HOME` redirected to a fresh, EMPTY tmp dir (no
    `foundry/` inside it, so any of the 7 swept keys' default-resolved path
    would ENOENT if the script actually opened it) and confirm it still
    succeeds. `pr_body_edit.py`/`review_split.py`/`review_summary.py` take
    no config-shaped input at all (argparse-only, `gh`/verdict-file args) so
    this one script is the representative live surface.
    """
    script = ORCHESTRATE_DIR / "mid_wave_ask.py"
    env = dict(os.environ)
    env["HOME"] = str(tmp_path)
    result = subprocess.run(
        [
            sys.executable, str(script), "mint",
            "--row-key", "cs3-config-consumer-seam",
            "--question", "does this entrypoint touch harness_root at all",
            "--option", "a|Prove it never opens a foundry path",
            "--option", "b|Prove it always does",
            "--recommend", "a",
            "--row-default", "park it",
            "--repo", "claude-toolkit",
            "--cwd", str(tmp_path),
            "--session-id", "cs3-test-session",
            "--model", "claude-sonnet-5-5",
            "--verb", "read",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, (
        f"mid_wave_ask.py --dry-run failed with HOME redirected to an empty "
        f"dir — it touched something under harness_root's default root:\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert "DRY RUN" in result.stdout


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
