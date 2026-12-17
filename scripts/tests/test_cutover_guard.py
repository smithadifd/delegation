"""The guard producer, the facade's `guard` subcommand and the callers' guard calls.

Rows C1-C16, C25-C31, C40-C44, C64, C65, C69, C71 and C73 of the cutover
test matrix. Every test runs under a sandbox HOME with an absolute
XDG_CONFIG_HOME (the `isolated_environment` fixture of
test_lane_engine_identity.py); the person's own folder is never read.
"Declared" means the pinned engine fixture is declared there (`real_engine`)
or a recording fixture engine is (`recording_engine`).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import pytest

from test_lane_engine_identity import (
    CLI, FIXTURE_ENGINE, POLICY, ROOT, EngineRepo, install_pool_baseline,
    isolated_environment, load_module, real_engine,
)

sys.path.insert(0, str(ROOT / "scripts" / "lanes" / "tests"))
G = ROOT / "scripts" / "model-selection.sh"
PRO = "google-antigravity/gemini-3.1-pro"
FLASH = "google-antigravity/gemini-3.8-flash"
GROK = "xai-oauth/grok-4.7"
RETIRED_POLICY = (
    '{"version":1,"rules":[{"kind":"retired","patterns":["opencode-go","opencode-go/*"],'
    '"refusal":"pool_config_retired_pool"}]}\n'
)
GUARD_FUNCTIONS = {
    "retired_pool_check", "model_selection_check", "native_provider_route_check",
    "model_retired_pool_policy", "model_identity_family", "model_selector_drivable",
    "_model_selection_guard",
}


def guard(function, *args, script=G, env=None, timeout=30):
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-c", 'source "$1"; shift; "$@"', "guard",
         str(script), function, *args],
        capture_output=True, text=True, env=env, timeout=timeout)


def facade(*args):
    return subprocess.run([sys.executable, "-I", str(CLI), "guard", *args],
                          capture_output=True, text=True, timeout=30)


def recording(log):
    """The fixture engine with every operation appended to `log` before it answers."""
    return FIXTURE_ENGINE.replace(
        "def call(entry, operation, request):\n",
        f"def call(entry, operation, request):\n    open({str(log)!r}, 'a').write(entry + ' ' + operation + '\\n')\n", 1)


@pytest.fixture
def recording_engine(tmp_path, isolated_environment):
    log = tmp_path / "engine-ops.log"
    engine = EngineRepo(tmp_path / "recording-adapter", source=recording(log))
    engine.log = log
    return engine


def ops(engine):
    return engine.log.read_text().splitlines() if engine.log.exists() else []


def undeclare():
    (Path(os.environ["XDG_CONFIG_HOME"]) / "harness-core" / "second-family-engine.json").unlink(missing_ok=True)


# ---- C1, C2: what sourcing the guard defines -----------------------------------------

SNAPSHOT = (
    'declare -F | sort; echo ---; compgen -v | sort; echo ---; alias; echo ---; set -o; '
    'echo ---; shopt; echo ---; trap -p'
)


def test_c1_sourcing_defines_only_the_guard_functions():
    script = f'{SNAPSHOT}; echo ====; source "$1"; echo "sourced=$?"; echo ====; {SNAPSHOT}'
    result = subprocess.run(["bash", "--noprofile", "--norc", "-c", script, "x", str(G)],
                            capture_output=True, text=True, timeout=30)
    before, middle, after = result.stdout.split("====\n")
    assert middle == "sourced=0\n", "sourcing the guard prints nothing and succeeds"
    def functions(block):
        return {line.split()[-1] for line in block.split("---\n")[0].splitlines()}
    assert functions(after) - functions(before) == GUARD_FUNCTIONS
    rest = lambda block: "---\n".join(block.split("---\n")[1:])
    strip = lambda block: "\n".join(line for line in rest(block).splitlines() if not line.startswith("BASH_REMATCH"))
    assert strip(after) == strip(before), "no variable, alias, option or trap changes"


def test_c2_a_guard_without_the_identity_file_defines_nothing_and_core_refuses(tmp_path, real_engine):
    lonely = tmp_path / "lonely"
    lonely.mkdir()
    shutil.copy2(G, lonely / "model-selection.sh")
    result = subprocess.run(["bash", "--noprofile", "--norc", "-c",
                             'source "$1"; echo "rc=$?"; declare -F model_selection_check || echo undefined',
                             "x", str(lonely / "model-selection.sh")], capture_output=True, text=True)
    assert "model-identity.sh" in result.stderr and "rc=2" in result.stdout and "undefined" in result.stdout
    pool_config = load_module(ROOT / "skills/_lib/pool_config.py", "_cutover_pool_config_c2")
    with pytest.raises(pool_config.PoolConfigError) as caught:
        pool_config.load_pool_config(None, model_selection_guard=lonely / "model-selection.sh")
    assert "initialization failed (exit 125)" in str(caught.value)


# ---- C3-C15: the guard through the facade ---------------------------------------------


def test_c3_retired_policy_is_the_verified_blob_after_the_declaration(tmp_path, recording_engine):
    result = guard("model_retired_pool_policy")
    assert (result.returncode, result.stdout) == (0, RETIRED_POLICY), result.stderr
    assert ops(recording_engine) == [], "the policy read executes no adapter implementation"
    declaration = recording_engine.declaration
    declaration.write_text("{")
    result = guard("model_retired_pool_policy")
    assert result.returncode == 2 and "lane_engine_declaration_invalid" in result.stderr and result.stdout == ""
    declaration.unlink()
    result = guard("model_retired_pool_policy")
    assert result.returncode == 2 and "lane_engine_unconfigured" in result.stderr


@pytest.mark.parametrize("function", ["retired_pool_check", "native_provider_route_check"])
def test_c4_the_retired_checks_match_the_retired_rule_only(real_engine, function):
    assert guard(function, PRO).returncode == 0, "no forbidden ban here"
    for value in ("  OpenCode-Go/glm-5.3-flash ", "opencode-go"):
        result = guard(function, value)
        assert result.returncode == 2 and "pool_config_retired_pool" in result.stderr, (value, result.stderr)


def test_c5_a_retired_check_never_asks_the_engine_about_the_model(recording_engine):
    assert guard("retired_pool_check", GROK).returncode == 0
    assert ops(recording_engine) == []


@pytest.mark.parametrize("value", [PRO, " GEMINI-3-PRO ", "gemini-3.1-pro"])
def test_c6_pro_refuses_before_any_adapter_call(recording_engine, value):
    result = guard("model_selection_check", value)
    assert result.returncode == 2 and "gemini_pro_refused" in result.stderr, result.stderr
    assert ops(recording_engine) == [], "the normalized pre-match comes before M.surfaces"


def test_c7_the_retired_rule_is_case_insensitive(real_engine):
    result = guard("model_selection_check", "OpenCode-Go/Claude-Sonnet-5-5")
    assert result.returncode == 2 and "pool_config_retired_pool" in result.stderr


def test_c8_without_a_declaration_a_non_claude_id_refuses_unconfigured(isolated_environment):
    result = guard("model_selection_check", FLASH)
    assert result.returncode == 2 and result.stdout == ""
    assert "lane_engine_unconfigured" in result.stderr


@pytest.mark.parametrize("value", [FLASH, "gpt-6.1-sol"])
def test_c9_a_not_drivable_selector_is_not_a_refusal(real_engine, value):
    result = guard("model_selection_check", value)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_c10_the_response_closure_refuses_pro_and_passes_flash(tmp_path, isolated_environment):
    EngineRepo(tmp_path / "adapter")
    pro = guard("model_selection_check", "forge::gemini-3-pro")
    assert pro.returncode == 2 and "gemini_pro_refused" in pro.stderr
    assert guard("model_selection_check", "forge::gemini-3-flash").returncode == 0


@pytest.mark.parametrize("value", ["claude-opus-5-5", "claude-sonnet-5-5[1m]"])
def test_c11_an_exact_claude_id_never_reads_the_declaration(isolated_environment, tmp_path, value):
    declaration = Path(os.environ["XDG_CONFIG_HOME"]) / "harness-core" / "second-family-engine.json"
    declaration.parent.mkdir(parents=True)
    declaration.write_text("{")
    assert facade("selection-check", value).returncode == 0
    assert guard("model_selection_check", value).returncode == 0


def test_c12_the_shell_answers_an_exact_claude_id_with_no_python(tmp_path, isolated_environment):
    shim = tmp_path / "bin"
    shim.mkdir()
    log = tmp_path / "python-calls"
    (shim / "python3").write_text(f'#!/bin/sh\necho call >> {log}\nexec {sys.executable} "$@"\n')
    (shim / "python3").chmod(0o755)
    env = dict(os.environ, PATH=f"{shim}{os.pathsep}{os.environ['PATH']}")
    assert guard("model_selection_check", "claude-opus-5-5", env=env).returncode == 0
    assert not log.exists()


def test_a_blank_id_asks_the_engine_nothing_and_the_callers_refuse_it(isolated_environment):
    # An empty or blank id is not a model question; every caller refuses it by its own name.
    assert guard("model_selection_check", "").returncode == 0
    assert guard("model_selection_check", "   ").returncode == 0


def test_c13_a_padded_claude_id_is_not_the_claude_fast_path(real_engine):
    result = guard("model_selection_check", " claude-opus-5-5")
    assert result.returncode == 2 and "lane_engine_request_invalid" in result.stderr


@pytest.mark.parametrize("args", [(), ("retired-check",), ("bogus", "x"), ("retired-policy", "extra")])
def test_c14_the_guard_grammar_is_exact(args):
    result = facade(*args)
    assert result.returncode == 2 and result.stdout == ""
    assert "lane_engine_request_invalid" in result.stderr


def test_c15_a_policy_blob_that_is_not_the_anchor_refuses_every_form(tmp_path, isolated_environment):
    weak = json.loads(POLICY.read_text())
    weak["rules"][0]["patterns"] = ["opencode-go"]
    EngineRepo(tmp_path / "adapter", policy=json.dumps(weak).encode())
    for function, value in (("retired_pool_check", "x"), ("model_selection_check", " claude-x"),
                            ("model_retired_pool_policy", None)):
        result = guard(function, *([value] if value else []))
        assert result.returncode == 2 and "lane_engine_model_policy_unverified" in result.stderr, function


# ---- C16: the core contract through the real guard -------------------------------------


def test_c16_core_reads_a_family_through_the_guard(real_engine):
    pool_config = load_module(ROOT / "skills/_lib/pool_config.py", "_cutover_pool_config_c16")
    assert pool_config.model_family(GROK, model_selection_guard=G) == "xai"
    undeclare()
    with pytest.raises(pool_config.PoolConfigError) as caught:
        pool_config.model_family(GROK, model_selection_guard=G)
    assert "lane_engine_unconfigured" in str(caught.value)


def test_c64_one_python_process_answers_model_selector_drivable(real_engine, tmp_path):
    shim = tmp_path / "bin"
    shim.mkdir()
    log = tmp_path / "python-calls"
    (shim / "python3").write_text(f'#!/bin/sh\necho call >> {log}\nexec {sys.executable} "$@"\n')
    (shim / "python3").chmod(0o755)
    env = dict(os.environ, PATH=f"{shim}{os.pathsep}{os.environ['PATH']}")
    assert guard("model_selector_drivable", FLASH, env=env).returncode == 0
    assert len(log.read_text().splitlines()) == 1


# ---- C25-C31, C69, C71: pool-gate ----------------------------------------------------------


GATE = ROOT / "scripts" / "pool-gate.sh"


def gate(*args, env=None):
    return subprocess.run(["bash", str(GATE), *args], capture_output=True, text=True, env=env, timeout=60)


def test_c25_c26_without_a_declaration_a_second_family_pool_refuses_before_the_log_or_spawn(isolated_environment, tmp_path):
    result = gate("--print-pattern", "xai")
    assert result.returncode == 2 and result.stdout == "" and "lane_engine_unconfigured" in result.stderr
    log = tmp_path / "gate.log"
    log.write_text("kept\n")
    marker = tmp_path / "spawned"
    result = gate("xai", "--log", str(log), "--", "touch", str(marker))
    assert result.returncode == 2 and "lane_engine_unconfigured" in result.stderr
    assert log.read_text() == "kept\n" and not marker.exists()


def test_c27_an_unknown_pool_never_falls_back_to_claude(real_engine):
    for args in (("--print-pattern", "nosuch"), ("nosuch", "--", "true")):
        result = gate(*args)
        assert result.returncode == 2 and "lane_engine_pool_unknown" in result.stderr


def test_c28_a_retired_pool_refuses_by_name_before_the_adapter_runs(recording_engine):
    for name in ("opencode-go", "OpenCode-Go"):
        result = gate("--print-pattern", name)
        assert result.returncode == 2 and "pool_config_retired_pool" in result.stderr, result.stderr
    assert ops(recording_engine) == []


def pgrep_shim(tmp_path, body):
    bin_dir = tmp_path / "gate-bin"
    bin_dir.mkdir(exist_ok=True)
    shim = bin_dir / "pgrep"
    shim.write_text("#!/bin/sh\n" + body)
    shim.chmod(0o755)
    return dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


def repin_to_another_pattern(tmp_path):
    """The declaration text of a fixture engine whose Q.pattern answer is another pattern,
    and the shim body that swaps it in on the first pgrep call."""
    other = tmp_path / "other-config"
    EngineRepo(tmp_path / "other-adapter", config_home=other)
    swap = tmp_path / "other-declaration.json"
    shutil.copy2(other / "harness-core" / "second-family-engine.json", swap)
    live = Path(os.environ["XDG_CONFIG_HOME"]) / "harness-core" / "second-family-engine.json"
    return f'if [ ! -e {tmp_path}/swapped ]; then cp {swap} {live}; : > {tmp_path}/swapped; fi\nexit 1\n'


def test_c71_a_pattern_that_changed_after_the_last_census_refuses_before_the_spawn(real_engine, tmp_path):
    env = pgrep_shim(tmp_path, repin_to_another_pattern(tmp_path))
    marker = tmp_path / "spawned"
    result = gate("xai", "--cap", "2", "--log", str(tmp_path / "gate.log"), "--", "touch", str(marker), env=env)
    assert result.returncode == 2 and "pool_gate_pattern_changed" in result.stderr, result.stderr
    assert not marker.exists()


def test_c31_a_pattern_that_changed_between_two_census_passes_refuses_before_any_spawn(real_engine, tmp_path):
    holder = subprocess.Popen(["sleep", "60"])
    try:
        body = repin_to_another_pattern(tmp_path).replace("exit 1\n", f"echo {holder.pid}\nexit 0\n")
        env = pgrep_shim(tmp_path, body)
        env["POOL_GATE_WAIT_INTERVAL"] = "1"
        marker = tmp_path / "spawned"
        result = gate("xai", "--cap", "1", "--wait", "--wait-max", "6", "--log", str(tmp_path / "gate.log"),
                      "--", "touch", str(marker), env=env)
        assert result.returncode == 2 and "pool_gate_pattern_changed" in result.stderr, result.stderr
        assert not marker.exists()
    finally:
        holder.kill()
        holder.wait()


def test_c69_a_holder_that_is_not_valid_utf8_is_kept_and_never_sent(recording_engine, tmp_path):
    # The holder is a live process; the `ps` stand-in reports its command line with a raw 0xff
    # byte (a real `ps` may escape it), and the fixture engine logs every operation it is asked.
    holder = subprocess.Popen(["sleep", "60"])
    try:
        env = pgrep_shim(tmp_path, f"echo {holder.pid}\nexit 0\n")
        real_ps = shutil.which("ps")
        ps_shim = tmp_path / "gate-bin" / "ps"
        ps_shim.write_text(
            "#!/bin/sh\n"
            f'case " $* " in *" -p {holder.pid} -o command= "*) printf "quartz-run --pin forge::\\377-holder\\n"; exit 0 ;; esac\n'
            f'exec {real_ps} "$@"\n')
        ps_shim.chmod(0o755)
        result = gate("xai", "--cap", "1", "--log", str(tmp_path / "gate.log"), "--", "true", env=env)
        assert result.returncode == 75, result.stderr
        assert str(holder.pid) in result.stderr
        assert "Q wrapper" not in ops(recording_engine), "the holder's command line is never sent"
    finally:
        holder.kill()
        holder.wait()


# ---- C40-C44: the resolver -------------------------------------------------------------------


def work_kind(*args, env=None):
    return subprocess.run([sys.executable, str(ROOT / "scripts/work_kind_model.py"), *args],
                          capture_output=True, text=True, env=env, timeout=60)


def qualify(pairs=()):
    from test_lane_launch_work_kind import write_registry_baseline
    write_registry_baseline(Path(os.environ["XDG_CONFIG_HOME"]), pairs)


def test_c40_under_claude_a_non_claude_candidate_is_never_asked_of_the_engine(recording_engine):
    install_pool_baseline(os.environ["XDG_CONFIG_HOME"])
    qualify()
    result = work_kind("--harness", "claude", "--work-kind", "mechanical_build")
    assert result.returncode == 0 and result.stdout.startswith("claude-sonnet-5-5\t"), result.stdout + result.stderr
    assert not [op for op in ops(recording_engine) if op.startswith("M selector") or op.startswith("M surfaces")]


def test_c41_the_harness_is_checked_against_the_engine_driving_surface(real_engine):
    qualify()
    base = work_kind("--harness", "omp", "--work-kind", "review")
    assert base.returncode == 0, base.stderr
    codex = work_kind("--harness", "codex", "--work-kind", "review")
    assert codex.returncode == 2 and "lane_engine_surface_not_drivable" in codex.stderr
    assert "is not the engine's driving surface" in codex.stderr, "refused by the resolver's own check"
    bogus = work_kind("--harness", "bogus", "--work-kind", "review")
    assert bogus.returncode == 2 and "lane_engine_surface_unknown" in bogus.stderr
    assert work_kind("--harness", "claude", "--work-kind", "review").returncode == 0


def test_c42_with_no_declaration_even_a_claude_only_pick_refuses_the_pool_load(isolated_environment):
    install_pool_baseline(os.environ["XDG_CONFIG_HOME"])
    qualify()
    for harness, kind in (("omp", "review"), ("claude", "hard_build")):
        result = work_kind("--harness", harness, "--work-kind", kind)
        assert result.returncode == 3 and result.stdout == "", result.stderr
        assert "guard model_retired_pool_policy" in result.stderr and "lane_engine_unconfigured" in result.stderr


def test_c43_a_forbidden_candidate_ranked_first_is_picked_and_left_to_the_launcher(real_engine, tmp_path):
    qualify(((PRO, "review"),))
    overlay = tmp_path / "overlay.json"
    overlay.write_text(json.dumps({"version": 1,
        "models": [{"id": PRO, "pool": "google-antigravity-gemini"}],
        "work_kinds": [{"id": "review", "models": [PRO, "claude-sonnet-5-5"]}]}))
    result = work_kind("--harness", "omp", "--work-kind", "review", "--config", str(overlay))
    assert result.returncode == 0 and result.stdout.startswith(f"{PRO}\t") and "rank=1/" in result.stdout, result.stdout + result.stderr


def test_c44_a_baseline_is_labelled_override(real_engine):
    qualify()
    result = work_kind("--harness", "omp", "--work-kind", "mechanical_build")
    assert result.returncode == 0 and "config=override" in result.stdout, result.stdout + result.stderr


def test_c70_the_old_grammar_is_gone_the_engine_decides(tmp_path, isolated_environment):
    EngineRepo(tmp_path / "adapter", source=FIXTURE_ENGINE.replace(
        'if pin.startswith("forge::"):', 'if pin == "forge/anvil.9":'))
    install_pool_baseline(os.environ["XDG_CONFIG_HOME"])
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "version": 1,
        "pools": [{"id": "forge-pool", "tier": "secondary", "billing": "quota", "windows": ["unmetered"]}],
        "models": [{"id": "forge/anvil.8", "pool": "forge-pool"}, {"id": "forge/anvil.9", "pool": "forge-pool"}],
        "work_kinds": [{"id": "review", "models": ["forge/anvil.8", "forge/anvil.9", "claude-sonnet-5-5"]}]}))
    qualify((("forge/anvil.8", "review"), ("forge/anvil.9", "review"), ("claude-sonnet-5-5", "review")))
    result = work_kind("--harness", "quartz", "--work-kind", "review", "--config", str(config))
    assert result.returncode == 0 and result.stdout.startswith("forge/anvil.9\t"), result.stdout + result.stderr


# ---- C57, C58: the meter board's retired-pool rule -----------------------------------------------------


def meter_board():
    sys.path.insert(0, str(ROOT / "scripts" / "lanes"))
    import meter_board as mb
    return mb


def test_c57_the_meter_board_reads_the_retired_rule_through_the_guard(real_engine):
    mb = meter_board()
    patterns = mb.retired_patterns()
    assert set(patterns) == {"opencode-go", "opencode-go/*"}
    assert mb.retired_pool("OpenCode-Go", patterns) and mb.retired_pool(" opencode-go ", patterns)
    assert not mb.retired_pool("xai-grok", patterns)


def test_c58_an_unreadable_retired_rule_hides_no_pool_and_says_so(real_engine, tmp_path, monkeypatch):
    mb = meter_board()
    broken = tmp_path / "broken-guard.sh"
    broken.write_text("model_selection_check() { return 0; }\n")
    monkeypatch.setattr(mb, "MODEL_SELECTION_PATH", broken)
    lines = mb.render_manual_ledger(mb.ManualLedger())
    assert lines and "UNAVAILABLE" in lines[0] and "retired-pool policy unreadable" in lines[0]
