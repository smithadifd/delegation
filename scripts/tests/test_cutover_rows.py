"""Cutover matrix rows that need their own test: C29, C30, C32-C34, C45, C52, C63, C68 and
the pool-half rows P3, P6, P8-P11, P15-P16, P23 (rows C22, C23, C46-C50, C53-C56, C66, C67 and C73 are
pinned by existing suites; their mutations are in the hand-back table). Every test runs under the
sandbox HOME and XDG_CONFIG_HOME of `isolated_environment`.
"""
from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from test_lane_engine_identity import (
    FIXTURE_ENGINE, POOL_BASELINE_EXAMPLE, ROOT, EngineRepo, install_pool_baseline,
    isolated_environment, load_module, only_git_read_forms, real_engine, write_git_read_shim,
)
from test_cutover_guard import (  # noqa: F401
    FLASH, G, GROK, PRO, gate, guard, ops, pgrep_shim, recording_engine, recording, work_kind,
)

EX = json.loads(POOL_BASELINE_EXAMPLE.read_text())
_COUNTER = itertools.count()


def config_home():
    return Path(os.environ["XDG_CONFIG_HOME"])


def baseline_path():
    return config_home() / "harness-core" / "pool-defaults.json"


def write_registry(statuses=None):
    """The per-person registry baseline: every Example model qualified for the kinds that list it,
    except the (model, kind) statuses given."""
    statuses = statuses or {}
    records = {}
    for model in EX["models"]:
        for kind in EX["work_kinds"]:
            if model["id"] in kind["models"]:
                records.setdefault(model["id"], {})[kind["id"]] = statuses.get((model["id"], kind["id"]), "qualified")
    out = []
    for model_id, jobs in records.items():
        provider = model_id.split("/", 1)[0] if "/" in model_id else "anthropic"
        out.append({"id": model_id, "family": provider, "provider": provider, "billing": "quota",
                    "data_use": {"decision": None, "source": "test", "as_of": "2026-10-23"},
                    "jobs": {k: {"status": s, "as_of": "2026-10-23", "card": None} for k, s in jobs.items()},
                    "cards": []})
    target = config_home() / "claude-toolkit" / "model-registry-defaults.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"version": 1, "models": out}), encoding="utf-8")


def pool_module():
    return load_module(ROOT / "skills/_lib/pool_config.py", f"_rows_pool_config_{next(_COUNTER)}")


def load(overlay=None):
    module = pool_module()
    return module, module.load_pool_config(overlay, model_selection_guard=G)


def write_json(path, document):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(document), encoding="utf-8")
    return Path(path)


# ---- P3-P6: no inventory configured --------------------------------------------------------------------


def test_p3_no_baseline_and_no_overlay_refuses_the_exact_message(real_engine):
    baseline_path().unlink()
    result = work_kind("--harness", "omp", "--work-kind", "docs")
    assert result.returncode == 3 and result.stdout == "", result.stdout
    assert "pool config: pool_config_unconfigured: no inventory is configured" in result.stderr


def test_p6_a_board_with_no_inventory_prints_the_refusal_and_is_never_healthy(real_engine, tmp_path, monkeypatch, capsys):
    sys.path.insert(0, str(ROOT / "scripts" / "lanes"))
    sys.path.insert(0, str(ROOT / "scripts" / "lanes" / "tests"))
    import meter_board as mb
    from test_meter_board import SNAPSHOT, _grok_underused, _spend_down_reading
    baseline_path().unlink()
    monkeypatch.setenv("HARNESS_ROOT", str(tmp_path))
    mb._main([], anthropic_reader=lambda **_k: _spend_down_reading(),
             omp_usage_reader=lambda: mb.OmpUsageSample(_grok_underused(), "fixture"), now=lambda: SNAPSHOT)
    output = capsys.readouterr().out
    assert "Pool config UNAVAILABLE" in output and "pool_config_unconfigured: no inventory is configured" in output
    assert "healthy" not in output and "Posture (meter board): UNAVAILABLE" in output


# ---- P8-P11: the effective inventory -------------------------------------------------------------------


def test_p8_the_overlay_wins_over_the_baseline(real_engine, tmp_path):
    overlay = write_json(tmp_path / "o.json", {"version": 1, "work_kinds": [
        {"id": "mechanical_build", "models": ["claude-sonnet-5-5", "openai-codex/gpt-6.1-sol"]}]})
    module, config = load(overlay)
    assert module.resolve_eligible_models(config, "mechanical_build") == ("claude-sonnet-5-5", "openai-codex/gpt-6.1-sol")


P9_WINDOWS = {("claude", "5h"), ("claude", "7d"), ("claude", "fable-weekly"), ("openai-codex", "7d"), ("xai-grok", "7d"),
              ("google-antigravity-gemini", "5h"), ("google-antigravity-gemini", "7d"),
              ("google-antigravity-shared", "5h"), ("google-antigravity-shared", "7d")}


def test_p9_the_board_windows_are_the_base_set(real_engine):
    sys.path.insert(0, str(ROOT / "scripts" / "lanes"))
    import meter_board as mb
    config = mb.pool_config.load_pool_config(None, model_selection_guard=mb.MODEL_SELECTION_PATH)
    assert {(s.pool_id, s.label) for s in mb.declared_windows(config)} == P9_WINDOWS


def test_p10_guidance_reads_the_baseline_through_the_board(real_engine, tmp_path):
    sys.path.insert(0, str(ROOT / "scripts" / "lanes"))
    sys.path.insert(0, str(ROOT / "skills" / "_lib"))
    from datetime import datetime, timezone
    from ledger import guidance as guidance_lib, open_ledger
    import meter_board as mb
    db = tmp_path / "ledger.db"
    ledger = open_ledger(db)
    guidance_lib.record_guidance(ledger, harness="pytest", actor="tester", pool="xai-grok", direction="burn",
                                 reason="reset", starts="2026-10-19", expires="2026-10-30")
    ledger.close()
    lines = mb.render_pool_guidance(str(db), None, datetime(2026, 10, 20, 12, tzinfo=timezone.utc))
    assert any("qualified models: xai-oauth/grok-4.7" in line for line in lines), lines
    config = mb.pool_config.load_pool_config(None, model_selection_guard=mb.MODEL_SELECTION_PATH)
    policies = {pool.id: mb.pool_config.effective_policy(config, pool.id, datetime(2026, 10, 20).date()).policy
                for pool in config.pools}
    assert policies == P10_POLICIES, policies


P10_POLICIES = {  # recorded from the base shipped inventory (73404087) on 2026-10-20
    "claude": "pace", "openai-codex": "pace", "xai-grok": "spend-down",
    "google-antigravity-gemini": "spend-down", "google-antigravity-shared": "spend-down"}


def test_p11_the_pick_helper_passes_the_guard(real_engine):
    sys.path.insert(0, str(ROOT / "scripts"))
    import lane_pick
    config, error = lane_pick.load_config(None)
    assert error is None and config is not None


# ---- P15-P21, P23: the layers and the retired rule -----------------------------------------------------


def test_p15_an_overlay_naming_a_retired_pool_refuses_by_name(real_engine, tmp_path):
    overlay = write_json(tmp_path / "o.json", {"version": 1, "pools": [
        {"id": "opencode-go", "tier": "secondary", "billing": "quota", "windows": ["7d"]}]})
    module = pool_module()
    with pytest.raises(module.PoolConfigError) as caught:
        module.load_pool_config(overlay, model_selection_guard=G)
    assert "pool_config_retired_pool" in str(caught.value)


def test_p16_a_retired_model_id_in_a_work_kind_refuses_by_name(real_engine, tmp_path):
    overlay = write_json(tmp_path / "o.json", {"version": 1, "work_kinds": [
        {"id": "docs", "models": ["opencode-go/x", "claude-sonnet-5-5"]}]})
    module = pool_module()
    with pytest.raises(module.PoolConfigError) as caught:
        module.load_pool_config(overlay, model_selection_guard=G)
    assert "pool_config_retired_pool" in str(caught.value)


def test_p23_the_loaded_files_are_the_sandbox_files(real_engine, tmp_path):
    module, config = load()
    assert config.read_sources, "the load records its sources"
    for source in config.read_sources:
        if source.layer in ("baseline", "overlay") and source.sha256 is not None:
            assert Path(source.path).resolve().is_relative_to(tmp_path.resolve()), source




# ---- C rows ---------------------------------------------------------------------------------------------------


PATTERNS = {"claude": "claude -p", "antigravity": "omp -p .*google-antigravity/", "gemini": "omp -p .*google-antigravity/",
            "codex": "codex exec", "grok": "grok -p", "xai": "omp -p .*--model xai-oauth/",
            "openai-codex": "omp -p .*--model openai-codex/"}


@pytest.mark.parametrize("pool", sorted(PATTERNS))
def test_c29_the_gate_patterns_are_the_base_table(real_engine, pool):
    result = gate("--print-pattern", pool)
    assert (result.returncode, result.stdout.strip()) == (0, PATTERNS[pool]), result.stderr


def test_c30_a_pattern_the_engine_cannot_give_refuses_before_the_log_and_the_spawn(tmp_path, isolated_environment):
    for variant, source in (("raises", FIXTURE_ENGINE.replace(
            'return {"pool": request["pool"], "pattern": "quartz-run --pin forge::"}', 'raise ValueError("no pattern")')),
            ("empty", FIXTURE_ENGINE.replace('"pattern": "quartz-run --pin forge::"', '"pattern": ""'))):
        EngineRepo(tmp_path / f"adapter-{variant}", source=source)
        log = tmp_path / f"{variant}.log"
        log.write_text("kept\n")
        marker = tmp_path / f"{variant}-spawned"
        result = gate("xai", "--log", str(log), "--", "touch", str(marker))
        assert result.returncode == 2, (variant, result.stderr)
        assert log.read_text() == "kept\n" and not marker.exists(), variant


def holders(count):
    return [subprocess.Popen(["sleep", "60"]) for _ in range(count)]


def test_c32_pgrep_status_one_is_no_candidate_and_status_two_is_an_enumeration_failure(real_engine, tmp_path):
    one = gate("xai", "--cap", "2", "--log", str(tmp_path / "a.log"), "--", "true", env=pgrep_shim(tmp_path, "exit 1\n"))
    assert one.returncode == 0, one.stderr
    two = gate("xai", "--cap", "2", "--log", str(tmp_path / "b.log"), "--", "true", env=pgrep_shim(tmp_path, "exit 2\n"))
    assert two.returncode == 1 and "pgrep exited 2" in two.stderr, two.stderr


def test_c33_the_cap_counts_holders_and_cap_zero_admits_nothing(real_engine, tmp_path):
    procs = holders(2)
    try:
        env = pgrep_shim(tmp_path, "echo %d\necho %d\nexit 0\n" % (procs[0].pid, procs[1].pid))
        for args in (("--cap", "0"), ()):
            result = gate("xai", *args, "--log", str(tmp_path / "g.log"), "--", "true", env=env)
            assert result.returncode == 75, (args, result.stderr)
        result = gate("xai", "--cap", "3", "--log", str(tmp_path / "g.log"), "--", "true", env=env)
        assert result.returncode == 0, result.stderr
    finally:
        for proc in procs:
            proc.kill()
            proc.wait()


@pytest.mark.parametrize("deadline, code", [("299", 2), ("300", 0), ("7200", 0), ("7201", 2), ("00000800", 0)])
def test_c34_the_deadline_range_and_leading_zeros(real_engine, tmp_path, deadline, code):
    result = gate("xai", "--deadline", deadline, "--log", str(tmp_path / "d.log"), "--", "true",
                  env=pgrep_shim(tmp_path, "exit 1\n"))
    assert result.returncode == code, result.stderr


TIMEOUT_REFUSAL = "error: timeout not found (expected /opt/homebrew/bin/timeout or timeout on PATH)\n"


def resolve_timeout(tmp_path, path_entries, cwd=None):
    """Run the gate's own resolve_timeout, and the usage_error it refuses through, cut from a
    scratch copy whose two absolute probes point into tmp_path, where nothing exists: a host
    with neither file, whatever this machine has. PATH is exactly path_entries; the function
    runs only builtins, so it needs nothing else on PATH."""
    text = (ROOT / "scripts/pool-gate.sh").read_text()
    body = ""
    for name in ("usage_error", "resolve_timeout"):
        start = text.index(f"\n{name}() {{\n") + 1
        body += text[start:text.index("\n}\n", start) + 3]
    for index, absolute in enumerate(("/opt/homebrew/bin/timeout", "/usr/local/bin/timeout")):
        absent = str(tmp_path / f"absent-{index}" / "timeout")
        for form in (f"[ -x {absolute} ]", f"printf '%s\\n' {absolute}\n"):
            assert body.count(form) == 1, form
            body = body.replace(form, form.replace(absolute, absent))
    script = tmp_path / "resolve-timeout.sh"
    script.write_text("set -euo pipefail\n" + body + "resolve_timeout\n")
    return subprocess.run([shutil.which("bash"), str(script)], capture_output=True, text=True, timeout=30,
                          cwd=cwd, env={"PATH": os.pathsep.join(str(entry) for entry in path_entries)})


def stub(directory, name, body="#!/bin/sh\nexit 0\n", mode=0o755):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(body)
    path.chmod(mode)
    return path


def test_gate_timeout_gtimeout_alone_on_path_is_the_timeout(tmp_path):
    only = stub(tmp_path / "gnu", "gtimeout")
    result = resolve_timeout(tmp_path, [tmp_path / "gnu"])
    assert (result.returncode, result.stdout, result.stderr) == (0, f"{only}\n", ""), result.stderr


def test_gate_timeout_no_timeout_of_any_name_keeps_the_refusal(tmp_path):
    (tmp_path / "empty").mkdir()
    result = resolve_timeout(tmp_path, [tmp_path / "empty"])
    assert result.returncode == 2 and result.stdout == "" and result.stderr.startswith(TIMEOUT_REFUSAL), result.stderr


def test_gate_timeout_timeout_on_path_still_wins_over_gtimeout(tmp_path):
    stub(tmp_path / "gnu", "gtimeout")
    plain = stub(tmp_path / "plain", "timeout")
    result = resolve_timeout(tmp_path, [tmp_path / "gnu", tmp_path / "plain"])
    assert (result.returncode, result.stdout) == (0, f"{plain}\n"), result.stderr


def test_gate_timeout_a_relative_path_entry_never_supplies_gtimeout(tmp_path):
    stub(tmp_path / "rel", "gtimeout")
    result = resolve_timeout(tmp_path, ["rel"], cwd=tmp_path)
    assert result.returncode == 2 and result.stdout == "" and result.stderr.startswith(TIMEOUT_REFUSAL), result.stderr


@pytest.mark.parametrize("shape", ["directory", "not-executable", "executable-fifo"])
def test_gate_timeout_a_gtimeout_that_is_not_an_executable_file_refuses(tmp_path, shape):
    if shape == "directory":
        (tmp_path / "gnu" / "gtimeout").mkdir(parents=True)
    elif shape == "executable-fifo":
        # type -P skips a directory on its own, but returns an executable FIFO; only the
        # gate's regular-file check refuses this shape.
        (tmp_path / "gnu").mkdir()
        os.mkfifo(tmp_path / "gnu" / "gtimeout")
        (tmp_path / "gnu" / "gtimeout").chmod(0o755)
    else:
        stub(tmp_path / "gnu", "gtimeout", mode=0o644)
    result = resolve_timeout(tmp_path, [tmp_path / "gnu"])
    assert result.returncode == 2 and result.stdout == "" and result.stderr.startswith(TIMEOUT_REFUSAL), result.stderr


def test_c45_the_git_stand_in_forwards_exactly_the_three_read_forms(tmp_path):
    real_git = shutil.which("git")
    repo = tmp_path / "repo"
    subprocess.run([real_git, "init", "-q", str(repo)], check=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_git_read_shim(bin_dir / "git", real_git)
    marker = tmp_path / "marker"
    env = dict(os.environ, CALL_MARKER=str(marker))
    shim = str(bin_dir / "git")
    top = subprocess.run([shim, "-C", str(repo), "rev-parse", "--show-toplevel"], env=env, capture_output=True, text=True)
    assert top.returncode == 0 and top.stdout.strip() == str(repo.resolve())
    push = subprocess.run([shim, "-C", str(repo), "push"], env=env, capture_output=True, text=True)
    assert push.returncode == 91
    assert not only_git_read_forms(marker.read_text()), "the logged push fails the read-forms-only clause"


def test_c52_neither_the_guard_nor_the_resolver_asks_for_a_catalog(recording_engine):
    install_pool_baseline(config_home())
    write_registry()
    guard("model_selection_check", FLASH)
    work_kind("--harness", "quartz", "--work-kind", "review")
    work_kind("--harness", "claude", "--work-kind", "review")
    assert not [op for op in ops(recording_engine) if "catalog" in op], ops(recording_engine)
    assert "M selector" in " ".join(ops(recording_engine)) or "M surfaces" in " ".join(ops(recording_engine))


def lane_fixture(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts" / "tests"))
    from test_lane_launch_work_kind import LaneFixture
    root = tmp_path / "lane"
    root.mkdir()
    return LaneFixture(root)


def test_c63_the_launchers_map_a_failed_pool_load_and_a_failed_pick_differently(tmp_path, isolated_environment):
    lane = lane_fixture(tmp_path)
    declaration = lane.user_home / ".config" / "harness-core" / "second-family-engine.json"
    saved = declaration.read_text()
    declaration.unlink()
    undeclared = lane.run("--work-kind", "review")
    assert undeclared.returncode == 2 and "lane_launch_pool_config_invalid" in undeclared.stderr, undeclared.stderr
    assert "lane_engine_unconfigured" in undeclared.stderr
    declaration.write_text(saved)
    EngineRepo(tmp_path / "failing", config_home=lane.user_home / ".config",
               source=FIXTURE_ENGINE.replace('return {"surfaces": ["quartz"], "driving_surface": "quartz"}',
                                             'raise ValueError("surfaces down")'))
    failing = lane.run("--work-kind", "review")
    assert failing.returncode == 2 and "lane_launch_work_kind_unresolved" in failing.stderr, failing.stderr
    assert "lane_engine_operation_failed" in failing.stderr


def test_c68_a_holder_command_line_reaches_the_engine_unaltered(recording_engine, tmp_path):
    tricky = 'quartz-run --pin forge::"q" back\\slash $(touch %s) ; x' % (tmp_path / "evaluated")
    holder = subprocess.Popen(["sleep", "60"])
    try:
        env = pgrep_shim(tmp_path, f"echo {holder.pid}\nexit 0\n")
        ps_shim = tmp_path / "gate-bin" / "ps"
        ps_shim.write_text(
            "#!/bin/sh\n"
            f'case " $* " in *" -p {holder.pid} -o command= "*) cat {tmp_path}/command.txt; exit 0 ;; esac\n'
            f'exec {shutil.which("ps")} "$@"\n')
        ps_shim.chmod(0o755)
        (tmp_path / "command.txt").write_text(tricky + "\n")
        log = recording_engine.log
        recording_engine.log = log
        source = FIXTURE_ENGINE.replace(
            'return {"is_wrapper": request["command"].startswith("quartz-wrap -- ")}',
            f'open({str(tmp_path / "seen")!r}, "w").write(request["command"])\n        return {{"is_wrapper": False}}')
        EngineRepo(tmp_path / "echo-adapter", source=source)
        result = gate("xai", "--cap", "1", "--log", str(tmp_path / "g.log"), "--", "true", env=env)
        assert result.returncode == 75, result.stderr
        assert (tmp_path / "seen").read_text() == tricky
        assert not (tmp_path / "evaluated").exists(), "the command line is data, never shell text"
    finally:
        holder.kill()
        holder.wait()


def test_c54_an_undeclared_work_kind_with_an_explicit_pin_still_refuses(real_engine, tmp_path):
    lane = lane_fixture(tmp_path)
    result = lane.run("--work-kind", "nosuch_kind", positionals=[
        str(ROOT), "xai-oauth/grok-4.6", "high", str(lane.brief), str(lane.root / "pinned.json")])
    assert result.returncode == 2 and "lane_launch_work_kind_undeclared" in result.stderr, result.stderr
    assert "DRY-RUN" not in result.stdout
