"""CS4 — session-handoff's literal sweep through `harness_root` (D1).

Seams under test (declared before implementation; the CS4 build brief's
seam contract):

  S1  key-resolution seam — `harness_paths.resolve_paths(config)` →
      `{key: Path}` for every root-scoped key `session-handoff/config.json`
      carries. Two adapters: `HARNESS_ROOT` unset (S1a — the resolver refuses,
      there is no default root) and `HARNESS_ROOT` set to a throwaway dir
      (S1b — each key resolves to `<throwaway>/<subkey>/<the literal
      filename>` and no resolved path contains `/foundry`).
  S2  negative-space seam — the keys D1 does not govern stay verbatim in
      `config.json` and are ABSENT from `resolve_paths()`'s output:
      `handoff_mirror_path` / `handoff_mirror_index_path` (Q1: a Desktop
      path, not a root path), `report_dir` (`~/.claude/logs/`).
      Question transport paths are adapter-owned, not skill config.
      `harness_root.memory_index` is derived from the resolved root.
  S3  seat-print seam — the CLI (`python3 harness_paths.py [KEY ...]
      [--json]`) prints the resolved set the seat executes from; under a
      redirect no printed path carries `/foundry`; an unknown key exits 1.
      The CLI alone adds `report_dir`, last: the flag, else the merged
      settings; an unusable one is left out and named on stderr.
  S4  rail default-path seam — `headless_close.py push-gate` with
      `--adr-source` omitted reads ADR 0020 at `resolve_paths()["autonomy_adr"]`
      (a `decisions` path): a stub ADR inside the redirect drives the verdict,
      and an explicit `--adr-source` / `--adr-source-text` still wins.
  S5  prose seam (docs-only, no runtime) — SKILL.md, `references/*.md` and the
      rails' docstrings name the config key / resolver instead of the literal;
      verified by the coupling gauge's before/after table in the PR body, not
      by a test here (no test at an undeclared runtime seam).
  S6  config-consumer / entrypoint seam — every rail invoked by path at its
      REAL entrypoint (subprocess + an `open` audit hook) opens nothing under
      the historical primary checkout and never reads `config.json` at the default root; the one
      rail that reads a root path (`push-gate`) opens exactly the literal ADR
      path at the default root and the redirected one under a redirect. The
      consumer census sits above the S6 tests.

Every expected path below is a LITERAL string (expanded with
`os.path.expanduser`, never derived by calling the resolver) — a test that
computed its expectation through the module under test would be tautological.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import delivery
import harness_paths
import headless_close as hc

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent
CONFIG_PATH = SKILL_DIR / "config.json"
CLI = SKILL_DIR / "harness_paths.py"
#: The shipped core file the ladder's classes live in; the ordered search lands here.
CORE_TRUST_LADDER = SKILL_DIR.parent / "_lib" / "standards" / "trust-ladder.md"

HOME = os.path.expanduser("~")

# S1b — where each key lands under a redirected root (subkey + literal name).
REDIRECT_SUFFIX = {
    "sot_path": "roadmaps/wave-current.md",
    "calibration_sot": "roadmaps/calibration.md",
    "needs_you_path": "roadmaps/needs-you.md",
    "model_routing_standard": "standards/model-routing.md",
    "delegation_loop_standard": "standards/delegation-loop.md",
    "trust_grants_standard": "standards/trust-grants.md",
    "autonomy_adr": "decisions/0020-session-autonomy-recalibration.md",
}

OUT_OF_SCOPE_KEYS = ("handoff_mirror_path", "handoff_mirror_index_path", "report_dir")


def _load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def _throwaway_root(tmp_path: Path) -> Path:
    """A redirect target shaped like a root: the four subkey dirs, a stub SoT,
    and a git `origin` whose push url the guard would accept — the push
    gate's third bar derives the pin it checks from that remote."""
    root = tmp_path / "harness"
    for d in ("roadmaps", "standards", "decisions", "topics"):
        (root / d).mkdir(parents=True)
    (root / "roadmaps" / "wave-current.md").write_text("# stub SoT\n", encoding="utf-8")
    (root / "standards" / "trust-grants.md").write_text("# grants\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(root), "remote", "add", "origin", "git@github.com:example/throwaway.git"],
        check=True,
        capture_output=True,
    )
    return root


# ---------------------------------------------------------------------------
# S1 — key-resolution seam
# ---------------------------------------------------------------------------


def test_s1_config_keys_carry_bare_filenames_not_absolute_literals():
    config = _load_config()
    for key in REDIRECT_SUFFIX:
        assert key in config, f"{key} missing from config.json"
        value = config[key]
        assert isinstance(value, str) and value, f"{key} must be a non-empty string"
        assert not value.startswith("~") and not value.startswith("/"), (
            f"{key} still carries an absolute literal: {value!r}"
        )


def test_s1a_unset_root_refuses_instead_of_resolving_a_default(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_ROOT", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(harness_paths.harness_root.HarnessRootAbsent) as excinfo:
        harness_paths.resolve_paths(CONFIG_PATH)
    assert "HARNESS_ROOT=" in str(excinfo.value)


def test_per_skill_override_supplies_the_root(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    home = tmp_path / "home"
    override = home / ".claude" / "skill-config" / "session-handoff.json"
    override.parent.mkdir(parents=True)
    override.write_text(
        json.dumps({"harness_root": {"root": str(root)}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("HARNESS_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)

    resolved = harness_paths.resolve_paths()
    assert resolved["harness_root"] == root
    assert resolved["sot_path"] == root / "roadmaps" / "wave-current.md"


def test_s1b_redirected_root_moves_every_key_inside_the_redirect(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    resolved = harness_paths.resolve_paths(CONFIG_PATH)
    for key, suffix in REDIRECT_SUFFIX.items():
        assert str(resolved[key]) == f"{root}/{suffix}", f"{key} did not move: {resolved[key]}"
    slug = str(root).replace("/", "-")
    assert str(resolved["memory_index"]) == str(
        Path(f"~/.claude/projects/{slug}/memory/MEMORY.md").expanduser()
    )


def test_s1b_no_resolved_path_carries_foundry_under_a_redirect(tmp_path, monkeypatch):
    """The brief's own clause: grep the resolved-path set for `/foundry` and
    find none outside `delivery` (which session-handoff leaves `None`)."""
    root = _throwaway_root(tmp_path)
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    resolved = harness_paths.resolve_paths(CONFIG_PATH)
    offenders = {k: str(v) for k, v in resolved.items() if "/foundry" in str(v)}
    assert offenders == {}, f"resolved paths still under foundry: {offenders}"


def test_s1b_subkey_directories_and_root_are_printed_under_the_redirect(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    resolved = harness_paths.resolve_paths(CONFIG_PATH)
    assert str(resolved["harness_root"]) == str(root)
    assert str(resolved["roadmaps"]) == f"{root}/roadmaps"
    assert str(resolved["standards"]) == f"{root}/standards"
    assert str(resolved["decisions"]) == f"{root}/decisions"
    assert str(resolved["topics"]) == f"{root}/topics"


def test_s1_an_unset_optional_key_is_omitted_not_guessed(tmp_path, monkeypatch):
    """`calibration_sot` may be unset to run the gauge off (config `_notes`);
    the resolver must omit it rather than invent a path."""
    root = _throwaway_root(tmp_path)
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    config = _load_config()
    config["calibration_sot"] = None
    resolved = harness_paths.resolve_paths(config)
    assert "calibration_sot" not in resolved
    assert str(resolved["sot_path"]) == f"{root}/roadmaps/wave-current.md"


# ---------------------------------------------------------------------------
# S2 — negative-space seam
# ---------------------------------------------------------------------------


def test_s2_out_of_scope_keys_stay_verbatim_in_config():
    config = _load_config()
    assert config["handoff_mirror_path"] == "~/Desktop/CLAUDE-NEXT/"
    assert config["handoff_mirror_index_path"] == "~/Desktop/CLAUDE-NEXT.md"
    assert config["report_dir"] == "~/.claude/logs/session-handoff/"


def test_s2_out_of_scope_keys_are_absent_from_the_resolved_set(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    resolved = harness_paths.resolve_paths(CONFIG_PATH)
    for key in OUT_OF_SCOPE_KEYS:
        assert key not in resolved, f"{key} is not a harness_root path and must not be resolved as one"


def test_s2_standalone_memory_index_key_is_removed_in_favour_of_harness_root(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    config = _load_config()
    assert "memory_index" not in config
    resolved = harness_paths.resolve_paths(config)
    slug = str(root).replace("/", "-")
    assert str(resolved["memory_index"]) == f"{tmp_path}/home/.claude/projects/{slug}/memory/MEMORY.md"


# ---------------------------------------------------------------------------
# S3 — seat-print seam (the CLI)
# ---------------------------------------------------------------------------


def _run_cli(args: list[str], env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(HERE),
    )


def test_s3_cli_refuses_when_no_root_is_named():
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    proc = _run_cli([], env)
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "HARNESS_ROOT=" in proc.stderr
    assert "harness_root.root" in proc.stderr


def test_s3_cli_under_a_redirect_prints_no_path_carrying_foundry(tmp_path):
    root = _throwaway_root(tmp_path)
    env = dict(os.environ, HARNESS_ROOT=str(root))
    proc = _run_cli([], env)
    assert proc.returncode == 0, proc.stderr
    assert "/foundry" not in proc.stdout
    lines = dict(line.split("\t", 1) for line in proc.stdout.splitlines() if line)
    assert lines["sot_path"] == f"{root}/roadmaps/wave-current.md"
    assert lines["needs_you_path"] == f"{root}/roadmaps/needs-you.md"


def test_s3_cli_single_key_prints_the_bare_path_for_shell_substitution(tmp_path):
    root = _throwaway_root(tmp_path)
    env = dict(os.environ, HARNESS_ROOT=str(root))
    proc = _run_cli(["sot_path"], env)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == f"{root}/roadmaps/wave-current.md\n"


def test_s3_cli_json_mode_emits_the_same_set(tmp_path):
    root = _throwaway_root(tmp_path)
    env = dict(os.environ, HARNESS_ROOT=str(root))
    proc = _run_cli(["--json"], env)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["calibration_sot"] == f"{root}/roadmaps/calibration.md"
    assert payload["trust_ladder_standard"] == str(CORE_TRUST_LADDER)
    assert payload["trust_grants_standard"] == f"{root}/standards/trust-grants.md"
    assert "/foundry" not in proc.stdout


def test_s3_cli_unknown_key_exits_1_and_names_it(tmp_path):
    root = _throwaway_root(tmp_path)
    proc = _run_cli(["no_such_key"], dict(os.environ, HARNESS_ROOT=str(root)))
    assert proc.returncode == 1
    assert "no_such_key" in proc.stderr


# --- S3, the report folder: printed by the CLI, never by `resolve_paths()` ---

UNUSABLE = "harness_paths_report_dir_unusable: "


def _account(tmp_path: Path, **settings) -> tuple[Path, dict]:
    """A throwaway HOME whose session-handoff override holds `settings`."""
    home = tmp_path / "home"
    override = home / ".claude" / "skill-config" / "session-handoff.json"
    override.parent.mkdir(parents=True)
    override.write_text(json.dumps(settings), encoding="utf-8")
    return home, dict(os.environ, HOME=str(home), HARNESS_ROOT=str(_throwaway_root(tmp_path)))


def test_s3_report_dir_alone_prints_the_users_override(tmp_path):
    home, env = _account(tmp_path, report_dir="~/my-reports")
    proc = _run_cli(["report_dir"], env)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, f"{home}/my-reports\n", "")
    assert not (home / "my-reports").exists(), "a print creates nothing"


@pytest.mark.parametrize("settings, args, expected", [
    ({"report_dir": "~/my-reports"}, [], "{home}/my-reports"),
    ({}, [], "{home}/.claude/logs/session-handoff"),
    ({"report_dir": "~/my-reports"}, ["--report-dir", "~/flagged"], "{home}/flagged"),
    ({"report_dir": None}, ["--report-dir", "~/flagged"], "{home}/flagged"),
])
def test_s3_report_dir_is_the_last_key_of_both_full_prints(tmp_path, settings, args, expected):
    home, env = _account(tmp_path, **settings)
    expected = expected.format(home=home)
    lines = _run_cli(args, env)
    assert (lines.returncode, lines.stderr) == (0, "")
    assert lines.stdout.splitlines()[-1] == f"report_dir\t{expected}"
    payload = _run_cli(["--json", *args], env)
    assert (payload.returncode, payload.stderr) == (0, "")
    assert list(json.loads(payload.stdout).items())[-1] == ("report_dir", expected)
    assert not Path(expected).exists(), "a print creates nothing"


def test_s3_write_creates_the_users_override_and_prints_it(tmp_path):
    home, env = _account(tmp_path, report_dir="~/new/reports")
    proc = _run_cli(["--write"], env)
    assert (proc.returncode, proc.stderr) == (0, "")
    assert proc.stdout.splitlines()[-1] == f"report_dir\t{home}/new/reports"
    assert (home / "new" / "reports").is_dir()


@pytest.mark.parametrize("value, shown", [
    (None, "(unset)"),
    ("", "(unset)"),
    ("  ", "  "),
    ("~/file", "~/file"),
    ("~/file/reports", "~/file/reports"),
    ("~/dangling", "~/dangling"),
    ("~/locked/reports", "~/locked/reports"),
    ("~no-such-user-here/reports", "~no-such-user-here/reports"),
    ("~/nul\0", "~/nul\0"),
])
def test_s3_an_unusable_report_dir_is_left_out_and_its_reason_is_shown(tmp_path, value, shown):
    home, env = _account(tmp_path, report_dir=value)
    (home / "file").write_text("", encoding="utf-8")
    (home / "file").chmod(0o755)  # writable and executable, yet no folder
    (home / "dangling").symlink_to(home / "absent")
    (home / "locked").mkdir(mode=0o500)
    reason = f"{UNUSABLE}{shown}\n"

    lines = _run_cli([], env)
    assert lines.stderr == reason
    assert lines.returncode == 0
    assert "\nsot_path\t" in lines.stdout and "\nreport_dir\t" not in lines.stdout
    payload = _run_cli(["--json"], env)
    assert (payload.returncode, payload.stderr) == (0, reason)
    assert "sot_path" in payload.stdout and "report_dir" not in json.loads(payload.stdout)
    for args in (["report_dir"], ["sot_path", "report_dir"], ["--write"]):
        proc = _run_cli(args, env)
        assert (proc.returncode, proc.stdout, proc.stderr) == (3, "", reason), args


def test_s3_a_report_dir_that_is_no_string_is_left_out(tmp_path):
    _home, env = _account(tmp_path, report_dir=["reports"])
    proc = _run_cli(["report_dir"], env)
    assert (proc.returncode, proc.stdout, proc.stderr) == (3, "", f"{UNUSABLE}['reports']\n")


def test_s3_a_key_other_than_report_dir_does_not_report_on_it(tmp_path):
    _home, env = _account(tmp_path, report_dir=None)
    proc = _run_cli(["sot_path"], env)
    assert (proc.returncode, proc.stderr) == (0, "")
    assert proc.stdout.endswith("/roadmaps/wave-current.md\n")


def _deliver(tmp_path: Path, monkeypatch, report_dir: str) -> tuple[int, Path]:
    home = tmp_path / "home"
    home.mkdir()
    stage1 = tmp_path / "stage1.md"
    stage1.write_text(
        f"## Session #2\n\nclosed.\n\n{delivery.STAGE2_REGION_START}\n"
        f"{delivery.STAGE2_PENDING_DELIVERY}\n{delivery.STAGE2_REGION_END}\n",
        encoding="utf-8",
    )
    config = tmp_path / "delivery.json"
    config.write_text(json.dumps({"harness_root": {"delivery": "local"}}), encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_SEAT_UNATTENDED", raising=False)
    monkeypatch.delenv("SEAT_SCRATCH", raising=False)
    monkeypatch.chdir(tmp_path)
    return delivery._main([
        "--stage1", str(stage1), "--report-dir", report_dir, "--config", str(config),
        "--wakeup-body", "nothing outstanding", "--date", "2026-09-16", "--session", "2",
    ]), home


def test_delivery_expands_a_leading_tilde_of_its_report_dir(tmp_path, monkeypatch):
    status, home = _deliver(tmp_path, monkeypatch, "~/my-reports")
    assert status == 0
    assert (home / "my-reports" / "2026-09-16-wave-current-session2-stamp.md").is_file()
    assert not (tmp_path / "~").exists()


def test_delivery_refuses_a_tilde_that_names_no_user(tmp_path, monkeypatch, capsys):
    status, _home = _deliver(tmp_path, monkeypatch, "~no-such-user-here/reports")
    assert status == 2
    assert capsys.readouterr().err.startswith("delivery: --report-dir ~no-such-user-here/reports: ")
    assert not (tmp_path / "~no-such-user-here").exists()


# ---------------------------------------------------------------------------
# S4 — rail default-path seam (headless_close.py push-gate)
# ---------------------------------------------------------------------------

HEADLESS_ENV: dict = {}
#: Headless, with the push scope re-pointed at `_throwaway_root`'s remote —
#: the literal identity the guard derives from `git@github.com:example/
#: throwaway.git`, so the gate's third bar clears for the redirect.
HEADLESS_ENV_PINNED: dict = {"GIT_GUARD_ALLOW_PUSH_REPOS": "github.com/example/throwaway"}
GUARD_WITH_BX10 = "GIT_GUARD_ALLOW_PUSH_REPOS=foundry\n"


def _write_stub_adr(root: Path, status: str) -> Path:
    adr = root / "decisions" / "0020-session-autonomy-recalibration.md"
    adr.write_text(f"# ADR 0020\n\nSTATUS: {status}\n", encoding="utf-8")
    return adr


def test_s4_default_adr_path_is_the_literal_decisions_file_under_the_root(tmp_path, monkeypatch):
    root = _throwaway_root(tmp_path)
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    assert (
        str(harness_paths.resolve_paths(CONFIG_PATH)["autonomy_adr"])
        == f"{root}/decisions/0020-session-autonomy-recalibration.md"
    )


def test_s4_push_gate_reads_the_adr_inside_the_redirect_when_adr_source_is_omitted(
    tmp_path, monkeypatch, capsys
):
    root = _throwaway_root(tmp_path)
    _write_stub_adr(root, "RATIFIED")
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    rc = hc._main(
        [
            "push-gate",
            "--env-json",
            json.dumps(HEADLESS_ENV_PINNED),
            "--guard-source-text",
            GUARD_WITH_BX10,
            "--diff-path",
            "/fixture/close.diff",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "push: push" in out


def test_s4_push_gate_stops_on_the_redirected_stubs_status(tmp_path, monkeypatch, capsys):
    root = _throwaway_root(tmp_path)
    _write_stub_adr(root, "PROPOSED")
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    rc = hc._main(
        [
            "push-gate",
            "--env-json",
            json.dumps(HEADLESS_ENV),
            "--guard-source-text",
            GUARD_WITH_BX10,
        ]
    )
    out = capsys.readouterr().out
    assert rc == 2
    assert "STATUS: PROPOSED" in out


def test_s4_push_gate_fails_closed_when_the_redirect_lacks_the_adr(tmp_path, monkeypatch, capsys):
    """A1's degraded-state contract is R3's; here an absent file under the
    redirect stays UNREADABLE → STOP, exactly today's fail-closed shape."""
    root = _throwaway_root(tmp_path)
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    rc = hc._main(
        [
            "push-gate",
            "--env-json",
            json.dumps(HEADLESS_ENV),
            "--guard-source-text",
            GUARD_WITH_BX10,
        ]
    )
    out = capsys.readouterr().out
    assert rc == 2
    assert "STATUS: UNREADABLE" in out


def test_s4_explicit_adr_source_still_wins_over_the_resolved_default(tmp_path, monkeypatch, capsys):
    root = _throwaway_root(tmp_path)
    _write_stub_adr(root, "RATIFIED")
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_text("STATUS: PROPOSED\n", encoding="utf-8")
    rc = hc._main(
        [
            "push-gate",
            "--env-json",
            json.dumps(HEADLESS_ENV),
            "--guard-source-text",
            GUARD_WITH_BX10,
            "--adr-source",
            str(elsewhere),
        ]
    )
    out = capsys.readouterr().out
    assert rc == 2
    assert "STATUS: PROPOSED" in out


def test_s4_explicit_adr_source_text_still_wins_over_the_resolved_default(tmp_path, monkeypatch, capsys):
    root = _throwaway_root(tmp_path)
    _write_stub_adr(root, "PROPOSED")
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    rc = hc._main(
        [
            "push-gate",
            "--env-json",
            json.dumps(HEADLESS_ENV_PINNED),
            "--guard-source-text",
            GUARD_WITH_BX10,
            "--adr-source-text",
            "STATUS: RATIFIED",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "push: push" in out


# ---------------------------------------------------------------------------
# S6 — config-consumer / entrypoint seam
#
# The CS2 review's blocker class: a config value made subkey-relative while a
# LIVE consumer of that key never called the resolver. Consumer census for
# session-handoff's swept keys (grepped repo-wide, `skills/` + `launchd-kit/`;
# the list is the seam's own record):
#   * `sot_path` · `calibration_sot` · `needs_you_path` ·
#     `model_routing_standard` · `delegation_loop_standard` ·
#     `trust_ladder_standard` · `memory_index` — read by the SEAT from
#     SKILL.md prose only (§ Sources / step 1 / § Files), now via
#     `harness_paths.py`'s print; NO script reads them.
#   * `autonomy_adr` — the seat (prose) AND `headless_close.py push-gate`
#     (code, through `harness_paths.py`) — the ONE rail that reads a root path.
#   * the 13 `*rail*/check/gate.py` scripts read the DIFF / JSON the seat
#     pipes (`git -C <sot-repo> diff HEAD -- <sot-file> | python3 <rail>`);
#     none opens `config.json` or any root path — proven below at the real
#     entrypoints with an `open` audit hook.
#   * `meter_board.py` reads the live usage adapters and its own shipped pool
#     inventory — never this config.
#   * `docs/harness-map/render.py` reads only `STAGES` configs (chart-wave,
#     orchestrate) — session-handoff is not a mapped stage.
# ---------------------------------------------------------------------------

AUDIT_WRAPPER = r"""
import json, runpy, sys
opens = []
def _hook(event, args):
    if event == "open":
        opens.append(str(args[0]))
sys.addaudithook(_hook)
target = sys.argv[1]
sys.argv = sys.argv[1:]
rc = 0
try:
    runpy.run_path(target, run_name="__main__")
except SystemExit as exc:
    code = exc.code
    rc = code if isinstance(code, int) else (0 if code is None else 1)
sys.stderr.write("\n__AUDIT__" + json.dumps({"rc": rc, "opens": opens}) + "\n")
"""

FOUNDRY_PREFIX = f"{HOME}/foundry/"


def _audit(script: str, args: list[str], stdin: str, env: dict) -> tuple[int, list[str], str]:
    proc = subprocess.run(
        [sys.executable, "-c", AUDIT_WRAPPER, str(SKILL_DIR / script), *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(SKILL_DIR),
    )
    marker = "__AUDIT__"
    assert marker in proc.stderr, f"{script}: audit record missing\n{proc.stderr}"
    payload = json.loads(proc.stderr.rsplit(marker, 1)[1].strip())
    stderr_head = proc.stderr.rsplit(marker, 1)[0]
    assert "Traceback" not in stderr_head, f"{script} crashed:\n{stderr_head}"
    return payload["rc"], payload["opens"], proc.stdout


def _rail_invocations(tmp_path: Path) -> list[tuple[str, list[str], str]]:
    """The retained close checks at their real entrypoints on benign inputs."""
    stamp = tmp_path / "stamp.txt"
    stamp.write_text("## Session #1\n", encoding="utf-8")
    return [
        ("registry_write_rail.py", ["--today", "2026-09-11", "--session", "999"], ""),
        ("calibration_line_rail.py", [], ""),
        ("inseat_build_rail.py", ["--no-candidates-expected"], ""),
        ("stamp_first_rail.py", [], ""),
        ("pr_count_autodiff.py", [], '{"prose": "", "items": []}'),
        ("pr_head_sha_check.py", [], '{"drafted": {}, "live": {}}'),
        ("draft_review_gate.py", [], "[]"),
        ("close_records_rail.py", [str(stamp), "--scratch", str(tmp_path)], ""),
        ("readiness_gate.py", ["check", "--item", "X1", "--db", str(tmp_path / "absent.db")], ""),
    ]


def test_s6_every_rail_at_its_real_entrypoint_opens_nothing_under_foundry_at_the_default_root(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    for script, args, stdin in _rail_invocations(tmp_path):
        rc, opens, _out = _audit(script, args, stdin, env)
        assert rc in (0, 1, 2), f"{script} exited {rc}"
        foundry_opens = [p for p in opens if p.startswith(FOUNDRY_PREFIX)]
        assert foundry_opens == [], f"{script} opened a foundry path: {foundry_opens}"
        assert not any(p.endswith("session-handoff/config.json") for p in opens), (
            f"{script} read session-handoff/config.json — it is not a config consumer"
        )


def test_s6_push_gate_opens_no_default_adr_when_no_root_is_named():
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    rc, opens, out = _audit(
        "headless_close.py",
        ["push-gate", "--env-json", "{}", "--guard-source-text", GUARD_WITH_BX10],
        "",
        env,
    )
    assert rc in (0, 2), out
    foundry_opens = [p for p in opens if p.startswith(FOUNDRY_PREFIX)]
    assert foundry_opens == [], foundry_opens


def test_s6_push_gate_under_a_redirect_opens_the_redirected_adr_and_nothing_under_foundry(tmp_path):
    root = _throwaway_root(tmp_path)
    _write_stub_adr(root, "RATIFIED")
    env = dict(os.environ, HARNESS_ROOT=str(root))
    rc, opens, out = _audit(
        "headless_close.py",
        ["push-gate", "--env-json", json.dumps(HEADLESS_ENV_PINNED), "--guard-source-text", GUARD_WITH_BX10],
        "",
        env,
    )
    assert rc == 0, out
    assert f"{root}/decisions/0020-session-autonomy-recalibration.md" in opens
    assert [p for p in opens if p.startswith(FOUNDRY_PREFIX)] == []


def test_s6_harness_paths_cli_opens_only_its_own_config_and_the_resolver(tmp_path):
    root = _throwaway_root(tmp_path)
    env = dict(os.environ, HARNESS_ROOT=str(root))
    rc, opens, _out = _audit("harness_paths.py", [], "", env)
    assert rc == 0
    assert [p for p in opens if p.startswith(FOUNDRY_PREFIX)] == []
    assert any(p.endswith("session-handoff/config.json") for p in opens)
