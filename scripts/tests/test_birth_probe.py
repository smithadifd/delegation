"""Tests for scripts/birth_probe.sh.

The probe never reaches a real `claude`: a shim on --claude records what it was
asked and answers with a usage block derived from what the profile put on disk.
"""
from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROBE = ROOT / "scripts" / "birth_probe.sh"
PROBE_PY = ROOT / "scripts" / "birth_probe.py"

SHIM = r'''#!/usr/bin/env python3
import json, os, sys, time
argv = sys.argv[1:]
log = os.environ["SHIM_LOG"]
mode = os.environ.get("SHIM_MODE", "ok")
settings = {}
if "--settings" in argv:
    with open(argv[argv.index("--settings") + 1], encoding="utf-8") as fh:
        settings = json.load(fh)
mem_size = None
mem_head = None
memdir = settings.get("autoMemoryDirectory")
if memdir and os.path.exists(os.path.join(memdir, "MEMORY.md")):
    mem_size = os.path.getsize(os.path.join(memdir, "MEMORY.md"))
    with open(os.path.join(memdir, "MEMORY.md"), encoding="utf-8") as fh:
        mem_head = fh.read(12)
prior = 0
if os.path.exists(log):
    with open(log, encoding="utf-8") as fh:
        prior = len(fh.readlines())
cwd_settings = None
p = os.path.join(os.getcwd(), ".claude", "settings.json")
if os.path.exists(p):
    with open(p, encoding="utf-8") as fh:
        cwd_settings = json.load(fh)
with open(log, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "settings": settings,
                         "mem_size": mem_size, "mem_head": mem_head, "cwd_settings": cwd_settings}) + "\n")
if mode == "fail":
    print("boom: upstream refused", file=sys.stderr)
    sys.exit(3)
if mode == "sleep":
    time.sleep(30)
if mode == "garbage":
    print("not json at all")
    sys.exit(0)
drift = 50 * prior if mode == "drift" else 0
usage = {"input_tokens": 2, "cache_creation_input_tokens": 100 + (mem_size or 0) + drift,
         "cache_read_input_tokens": 7, "output_tokens": 4}
result = {"type": "result", "is_error": mode == "is_error", "num_turns": 1, "session_id": "sess-1",
          "usage": usage, "modelUsage": {"claude-sonnet-5-5": {}}}
print(json.dumps([{"type": "system"}, result] if mode == "list" else result))
'''


@pytest.fixture()
def env(tmp_path: Path) -> dict:
    shim = tmp_path / "claude-shim"
    shim.write_text(SHIM, encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    home = tmp_path / "home"
    (home / ".claude" / "projects").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text('{"sentinel": true}', encoding="utf-8")
    log = tmp_path / "shim.log"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "claude").write_text(SHIM, encoding="utf-8")
    (bindir / "claude").chmod(0o755)
    e = dict(os.environ)
    e.update(
        {
            "HOME": str(home),
            "SHIM_LOG": str(log),
            "SHIM_PATH": str(shim),
            "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
        }
    )
    e.pop("SHIM_MODE", None)
    return e


def probe(env: dict, *args: str, mode: str | None = None) -> subprocess.CompletedProcess:
    e = dict(env)
    if mode:
        e["SHIM_MODE"] = mode
    return subprocess.run(
        [str(PROBE), *args], env=e, capture_output=True, text=True, timeout=60, check=False
    )


def calls(env: dict) -> list[dict]:
    log = Path(env["SHIM_LOG"])
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def run(env: dict, *args: str, mode: str | None = None) -> subprocess.CompletedProcess:
    return probe(env, "run", "--claude", env["SHIM_PATH"], *args, mode=mode)


def tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def rows(stdout: str) -> dict[str, list[str]]:
    out = {}
    for line in stdout.splitlines():
        if line.startswith("| ") and not line.startswith("| profile") and not line.startswith("|---"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            out[cells[0]] = cells
    return out


def load_module():
    spec = importlib.util.spec_from_file_location("birth_probe", PROBE_PY)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["birth_probe"] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- plan / run


def test_entrypoint_is_executable() -> None:
    assert os.access(PROBE, os.X_OK)


def test_plan_runs_nothing(env: dict) -> None:
    proc = probe(env, "plan", "--claude", env["SHIM_PATH"])
    assert proc.returncode == 0, proc.stderr
    assert "default: ready" in proc.stdout
    assert "skills-restricted: NOT MEASURED" in proc.stdout
    assert calls(env) == []


def test_run_default_reports_the_cache_split(env: dict) -> None:
    proc = run(env, "--profiles", "default")
    assert proc.returncode == 0, proc.stderr
    default = rows(proc.stdout)["default"]
    # | profile | mechanism | N | input | cache_creation | cache_read | total | vs default |
    assert default[2:7] == ["1", "2", "100", "7", "109"]
    (call,) = calls(env)
    argv = call["argv"]
    assert argv[:2] == ["-p", "ping"]
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--model") + 1] == "claude-opus-5-5"


def test_run_accepts_list_shaped_output(env: dict) -> None:
    proc = run(env, "--profiles", "default", mode="list")
    assert proc.returncode == 0, proc.stderr
    assert rows(proc.stdout)["default"][6] == "109"


def test_probe_runs_do_not_persist_sessions(env: dict) -> None:
    run(env, "--profiles", "default,strict-mcp")
    for call in calls(env):
        assert "--no-session-persistence" in call["argv"]


def test_run_is_read_only_outside_scratch(env: dict, tmp_path: Path) -> None:
    home = Path(env["HOME"])
    before = tree(home)
    before_settings = (home / ".claude" / "settings.json").read_bytes()
    proc = run(env, "--profiles", "default,memory-full,memory-half,plugins-off-empty", "--synthetic-memory")
    assert proc.returncode == 0, proc.stderr
    assert tree(home) == before
    assert (home / ".claude" / "settings.json").read_bytes() == before_settings
    for call in calls(env):
        scratch_memdir = Path(call["settings"]["autoMemoryDirectory"])
        assert str(home) not in str(scratch_memdir)
        assert not str(call["cwd"]).startswith(str(home))
        assert os.path.realpath(call["cwd"]).startswith(os.path.realpath(scratch_memdir.parents[1]))
    # the private scratch tree is gone once the run is over
    assert not Path(calls(env)[0]["cwd"]).exists()


def test_memory_profiles_write_full_and_half_synthetic_files(env: dict) -> None:
    proc = run(env, "--profiles", "memory-full,memory-half", "--synthetic-memory", "--memory-bytes", "1000")
    assert proc.returncode == 0, proc.stderr
    by_size = sorted(c["mem_size"] for c in calls(env))
    assert by_size == [500, 1000]
    table = rows(proc.stdout)
    assert table["memory-full"][4] == "1,100"
    assert table["memory-half"][4] == "600"


def test_plain_profiles_leave_memory_empty(env: dict) -> None:
    run(env, "--profiles", "default")
    (call,) = calls(env)
    assert call["mem_size"] is None
    assert "autoMemoryDirectory" in call["settings"]


def test_plugins_off_profile_passes_the_scratch_settings_file(env: dict) -> None:
    run(env, "--profiles", "plugins-off-empty,plugins-off-explicit", "--plugin-ids", "a@m,b@m")
    first, second = calls(env)
    assert first["settings"]["enabledPlugins"] == {}
    assert second["settings"]["enabledPlugins"] == {"a@m": False, "b@m": False}


def test_strict_mcp_profile_adds_only_that_flag(env: dict) -> None:
    run(env, "--profiles", "default,strict-mcp", "--no-bracket")
    plain, strict = calls(env)
    extra = [a for a in strict["argv"] if a not in plain["argv"] and not a.endswith("settings.json")]
    assert extra == ["--strict-mcp-config"]
    assert strict["settings"] == plain["settings"] | {"autoMemoryDirectory": strict["settings"]["autoMemoryDirectory"]}


def test_skills_restricted_switches_off_everything_but_the_keep_list(env: dict, tmp_path: Path) -> None:
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {"type": "attachment", "attachment": {"type": "skill_listing", "names": ["orchestrate", "topic", "noisy-a", "noisy-b"]}},
                {"type": "assistant", "message": {}},
            ]
        ),
        encoding="utf-8",
    )
    proc = run(env, "--profiles", "skills-restricted", "--skills-from", str(transcript))
    assert proc.returncode == 0, proc.stderr
    (call,) = calls(env)
    assert call["cwd_settings"] == {"skillOverrides": {"noisy-a": "off", "noisy-b": "off"}}



def test_combined_applies_strict_mcp_restricted_skills_and_half_memory(env: dict, tmp_path: Path) -> None:
    transcript = tmp_path / "skills.jsonl"
    transcript.write_text(
        json.dumps(
            {"type": "attachment", "attachment": {"type": "skill_listing", "names": ["keep", "drop"]}}
        ),
        encoding="utf-8",
    )
    proc = run(
        env,
        "--profiles",
        "combined",
        "--skills-from",
        str(transcript),
        "--keep-skills",
        "keep",
        "--synthetic-memory",
        "--memory-bytes",
        "100",
    )
    assert proc.returncode == 0, proc.stderr
    (call,) = calls(env)
    assert "--strict-mcp-config" in call["argv"]
    assert call["mem_size"] == 50
    assert call["cwd_settings"] == {"skillOverrides": {"drop": "off"}}


def test_skills_flag_uses_only_flag_settings_for_overrides(env: dict, tmp_path: Path) -> None:
    transcript = tmp_path / "skills.jsonl"
    transcript.write_text(
        json.dumps(
            {"type": "attachment", "attachment": {"type": "skill_listing", "names": ["keep", "drop"]}}
        ),
        encoding="utf-8",
    )
    proc = run(
        env,
        "--profiles",
        "skills-flag",
        "--skills-from",
        str(transcript),
        "--keep-skills",
        "keep",
    )
    assert proc.returncode == 0, proc.stderr
    (call,) = calls(env)
    assert call["settings"]["skillOverrides"] == {"drop": "off"}
    assert call["cwd_settings"] is None

def test_unbuildable_profiles_are_reported_not_run(env: dict) -> None:
    proc = run(env, "--profiles", "skills-restricted,plugins-off-explicit,repo-cwd")
    assert proc.returncode == 0, proc.stderr
    table = rows(proc.stdout)
    for name in ("skills-restricted", "plugins-off-explicit", "repo-cwd"):
        assert "NOT MEASURED" in table[name][3]
    assert calls(env) == []


def test_repo_cwd_profile_runs_in_that_directory_with_memory_still_redirected(env: dict, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    proc = run(env, "--profiles", "repo-cwd", "--repo-cwd", str(repo))
    assert proc.returncode == 0, proc.stderr
    (call,) = calls(env)
    assert os.path.realpath(call["cwd"]) == os.path.realpath(repo)
    assert "autoMemoryDirectory" in call["settings"]
    assert list(repo.iterdir()) == []


@pytest.mark.parametrize("flag", ["--tools", "--disallowedTools", "--disallowed-tools", "--bare", "--safe-mode", "--restricted"])
def test_no_profile_turns_off_tool_search(env: dict, tmp_path: Path, flag: str) -> None:
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        json.dumps({"type": "attachment", "attachment": {"type": "skill_listing", "names": ["x"]}}), encoding="utf-8"
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    proc = run(
        env,
        "--profiles",
        "default,strict-mcp,plugins-off-empty,plugins-off-explicit,memory-full,memory-half,skills-restricted,no-skills,repo-cwd,minimal",
        "--skills-from",
        str(transcript),
        "--plugin-ids",
        "a@m",
        "--repo-cwd",
        str(repo),
        "--synthetic-memory",
        "--no-bracket",
        "--max-runs",
        "10",
    )
    assert proc.returncode == 0, proc.stderr
    all_calls = calls(env)
    assert len(all_calls) == 10
    for call in all_calls:
        assert flag not in call["argv"]


# ---------------------------------------------------------------- budget


def test_hard_cap_refuses_more_than_ten_invocations(env: dict) -> None:
    proc = run(env, "--profiles", "default", "--repeat", "11", "--max-runs", "11")
    assert proc.returncode != 0
    assert "--max-runs must be 1..10" in proc.stderr
    assert calls(env) == []


def test_plan_over_budget_refuses_before_any_call(env: dict) -> None:
    proc = run(env, "--profiles", "default,strict-mcp,memory-full", "--repeat", "2", "--max-runs", "5")
    assert proc.returncode != 0
    assert "exceeds --max-runs 5" in proc.stderr
    assert calls(env) == []


def test_default_budget_is_ten(env: dict) -> None:
    proc = run(env, "--profiles", "default", "--repeat", "11")
    assert proc.returncode != 0
    assert "exceeds --max-runs 10" in proc.stderr
    assert calls(env) == []


# ---------------------------------------------------------------- failures


def test_nonzero_exit_is_a_failed_row_and_exit_status(env: dict) -> None:
    proc = run(env, "--profiles", "default", mode="fail")
    assert proc.returncode == 1
    assert "FAILED: exit 3 boom: upstream refused" in proc.stdout


def test_unparseable_output_is_a_failed_row(env: dict) -> None:
    proc = run(env, "--profiles", "default", mode="garbage")
    assert proc.returncode == 1
    assert "FAILED: output is not JSON" in proc.stdout


def test_is_error_result_is_a_failed_row(env: dict) -> None:
    proc = run(env, "--profiles", "default", mode="is_error")
    assert proc.returncode == 1
    assert "FAILED: result.is_error" in proc.stdout


def test_timeout_is_a_failed_row(env: dict) -> None:
    proc = run(env, "--profiles", "default", "--timeout", "1", mode="sleep")
    assert proc.returncode == 1
    assert "FAILED: timeout 1s" in proc.stdout


def test_unknown_profile_is_refused(env: dict) -> None:
    proc = run(env, "--profiles", "nope")
    assert proc.returncode != 0
    assert "unknown profile(s): nope" in proc.stderr


# ---------------------------------------------------------------- usage parsing


def test_extract_usage_sums_all_three_input_classes() -> None:
    mod = load_module()
    out = mod.extract_usage(
        json.dumps({"usage": {"input_tokens": 3, "cache_creation_input_tokens": 20, "cache_read_input_tokens": 100}})
    )
    assert (out["input"], out["cache_creation"], out["cache_read"], out["total"]) == (3, 20, 100, 123)


def test_extract_usage_requires_a_usage_block() -> None:
    mod = load_module()
    with pytest.raises(ValueError, match="no usage block|no result object"):
        mod.extract_usage(json.dumps({"type": "result"}))


# ---------------------------------------------------------------- interactive transcripts


def write_transcript(path: Path, *, interactive: bool, usage: dict, dup: bool = False) -> None:
    recs: list[dict] = []
    recs.append({"type": "permission-mode"} if interactive else {"type": "queue-operation"})
    recs += [
        {"type": "attachment", "attachment": {"type": "skill_listing", "content": "x" * 400, "skillCount": 7, "names": ["a"]}},
        {
            "type": "attachment",
            "attachment": {
                "type": "instructions",
                "files": [
                    {"path": "/h/.claude/CLAUDE.md", "type": "User", "content": "y" * 40},
                    {"path": "/h/.claude/projects/p/memory/MEMORY.md", "type": "AutoMem", "content": "z" * 120},
                ],
            },
        },
        {"type": "attachment", "attachment": {"type": "deferred_tools_delta", "addedNames": ["t1", "t2"], "addedLines": ["t1", "t2"]}},
    ]
    msg = {"id": "m1", "model": "claude-opus-5-5", "usage": usage}
    recs.append({"type": "assistant", "message": msg})
    if dup:
        recs.append({"type": "assistant", "message": {**msg, "usage": {**usage, "output_tokens": 999}}})
    path.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")


BIG = {"input_tokens": 2, "cache_creation_input_tokens": 30000, "cache_read_input_tokens": 27925}


def test_interactive_reads_first_turn_and_sizes_attachments(env: dict, tmp_path: Path) -> None:
    d = tmp_path / "proj"
    d.mkdir()
    write_transcript(d / "aaaaaaaa-1.jsonl", interactive=True, usage=BIG, dup=True)
    proc = probe(env, "interactive", "--dir", str(d))
    assert proc.returncode == 0, proc.stderr
    assert "| aaaaaaaa | claude-opus-5-5 | 2 | 30,000 | 27,925 | 57,927 |" in proc.stdout
    assert "| skill_listing | 400 | 100 |" in proc.stdout
    assert "| instructions | 160 | 40 |" in proc.stdout
    assert "AutoMem MEMORY.md: 120 chars" in proc.stdout
    assert "deferred tool names=2" in proc.stdout


def test_interactive_excludes_headless_runs_by_default(env: dict, tmp_path: Path) -> None:
    d = tmp_path / "proj"
    d.mkdir()
    write_transcript(d / "interact.jsonl", interactive=True, usage=BIG)
    write_transcript(d / "headless.jsonl", interactive=False, usage=BIG)
    default = probe(env, "interactive", "--dir", str(d), "--json")
    assert [r["session"] for r in json.loads(default.stdout)] == ["interact"]
    both = probe(env, "interactive", "--dir", str(d), "--json", "--include-headless")
    assert sorted(r["session"] for r in json.loads(both.stdout)) == ["headless", "interact"]


def test_interactive_min_total_and_exclude_session(env: dict, tmp_path: Path) -> None:
    d = tmp_path / "proj"
    d.mkdir()
    write_transcript(d / "small.jsonl", interactive=True, usage={"input_tokens": 1, "cache_creation_input_tokens": 10, "cache_read_input_tokens": 10})
    write_transcript(d / "big.jsonl", interactive=True, usage=BIG)
    proc = probe(env, "interactive", "--dir", str(d), "--json")
    assert [r["session"] for r in json.loads(proc.stdout)] == ["big"]
    gone = probe(env, "interactive", "--dir", str(d), "--exclude-session", "big")
    assert gone.returncode == 2
    assert "no transcript" in gone.stderr


def test_interactive_never_writes(env: dict, tmp_path: Path) -> None:
    d = tmp_path / "proj"
    d.mkdir()
    write_transcript(d / "big.jsonl", interactive=True, usage=BIG)
    before = (tree(d), (d / "big.jsonl").read_bytes())
    probe(env, "interactive", "--dir", str(d))
    assert (tree(d), (d / "big.jsonl").read_bytes()) == before


def test_path_shim_is_reachable_as_claude(env: dict) -> None:
    # positive control for the next test: a bare `claude` really lands in the logging shim
    subprocess.run(["claude", "--version"], env=env, capture_output=True, text=True, timeout=30, check=False)
    assert [c["argv"] for c in calls(env)] == [["--version"]]


def test_interactive_never_launches_claude(env: dict, tmp_path: Path) -> None:
    d = tmp_path / "proj"
    d.mkdir()
    write_transcript(d / "big.jsonl", interactive=True, usage=BIG)
    proc = probe(env, "interactive", "--dir", str(d))
    assert proc.returncode == 0, proc.stderr
    assert "N=1" in proc.stdout
    assert calls(env) == []


def test_plan_never_launches_claude(env: dict) -> None:
    proc = probe(env, "plan")
    assert proc.returncode == 0, proc.stderr
    assert calls(env) == []


# ---------------------------------------------------------------- bracket, baseline spread, vs default


def call_order(env: dict) -> list[str]:
    return [Path(c["cwd"]).parent.name for c in calls(env)]


def test_default_is_bracketed_first_and_last(env: dict) -> None:
    proc = run(env, "--profiles", "strict-mcp,default,memory-full", "--synthetic-memory")
    assert proc.returncode == 0, proc.stderr
    assert call_order(env) == ["01-default", "02-strict-mcp", "03-memory-full", "04-default"]
    table = rows(proc.stdout)
    assert "default (first)" in table and "default (last)" in table


def test_no_bracket_measures_default_once(env: dict) -> None:
    proc = run(env, "--profiles", "strict-mcp,default", "--no-bracket")
    assert proc.returncode == 0, proc.stderr
    assert call_order(env) == ["01-strict-mcp", "02-default"]
    assert "default" in rows(proc.stdout)


def test_default_alone_is_not_bracketed(env: dict) -> None:
    run(env, "--profiles", "default")
    assert call_order(env) == ["01-default"]


def test_bracket_counts_toward_the_budget(env: dict) -> None:
    proc = run(env, "--profiles", "default,strict-mcp", "--max-runs", "2")
    assert proc.returncode != 0
    assert "exceeds --max-runs 2" in proc.stderr
    assert calls(env) == []


def test_baseline_spread_is_reported_and_flags_deltas_beyond_it(env: dict) -> None:
    # drift mode adds 50 cache_creation per earlier call: default first 109, strict 159,
    # memory-full 1,209, default last 259 -> baseline median 184, spread 150
    proc = run(env, "--profiles", "default,strict-mcp,memory-full", "--synthetic-memory", "--memory-bytes", "1000", mode="drift")
    assert proc.returncode == 0, proc.stderr
    table = rows(proc.stdout)
    # | profile | mechanism | N | input | cache_creation | cache_read | total | vs default | beyond baseline spread |
    assert table["default (first)"][6] == "109"
    assert table["default (last)"][6] == "259"
    assert "median total 184, spread 150 tokens" in proc.stdout
    assert table["strict-mcp"][7:9] == ["-25", "no"]
    assert table["memory-full"][7:9] == ["+1,025", "yes"]


def test_default_measured_once_reports_no_spread(env: dict) -> None:
    proc = run(env, "--profiles", "default,strict-mcp", "--no-bracket")
    assert "no spread is available" in proc.stdout
    assert rows(proc.stdout)["strict-mcp"][8] == ""


def test_vs_default_column_is_the_profile_minus_the_baseline(env: dict) -> None:
    proc = run(env, "--profiles", "default,memory-full,memory-half", "--synthetic-memory", "--memory-bytes", "1000")
    assert proc.returncode == 0, proc.stderr
    table = rows(proc.stdout)
    assert table["default (first)"][6] == "109"
    assert table["memory-full"][6:9] == ["1,109", "+1,000", "yes"]
    assert table["memory-half"][6:9] == ["609", "+500", "yes"]


# ---------------------------------------------------------------- memory source


SOURCE = "".join(f"- [note {i}](note-{i}.md) hook text {i}\n" for i in range(1, 21))


def test_half_by_lines_cuts_at_a_line_boundary_at_or_before_the_midpoint() -> None:
    mod = load_module()
    assert mod.half_by_lines(b"aaaa\nbbbb\ncccc\ndddd\n") == b"aaaa\nbbbb\n"
    assert mod.half_by_lines(b"aa\nbbbbbbbb\ncc\n") == b"aa\n"
    assert mod.half_by_lines(b"abcdefghij\nkl\n") == b"abcdefg"


def test_memory_profiles_copy_the_source_read_only(env: dict, tmp_path: Path) -> None:
    src = tmp_path / "source-MEMORY.md"
    src.write_text(SOURCE, encoding="utf-8")
    before = (src.read_bytes(), src.stat().st_mtime_ns)
    proc = run(env, "--profiles", "memory-full,memory-half", "--memory-source", str(src))
    assert proc.returncode == 0, proc.stderr
    full, half = calls(env)
    data = SOURCE.encode()
    cut = data.rfind(b"\n", 0, len(data) // 2) + 1
    assert full["mem_size"] == len(data)
    assert half["mem_size"] == cut
    assert 0 < cut <= len(data) // 2
    assert half["mem_head"] == full["mem_head"] == SOURCE[:12]
    assert full["settings"]["autoMemoryDirectory"] != str(src.parent)
    assert (src.read_bytes(), src.stat().st_mtime_ns) == before
    assert "a scratch copy of --memory-source" in rows(proc.stdout)["memory-full"][1]


def test_memory_profiles_need_a_source_or_the_synthetic_flag(env: dict) -> None:
    proc = run(env, "--profiles", "memory-full,memory-half,minimal")
    table = rows(proc.stdout)
    for name in ("memory-full", "memory-half"):
        assert "NOT MEASURED: pass --memory-source" in table[name][3]
    assert calls(env) == []


def test_unreadable_memory_source_is_not_measured(env: dict, tmp_path: Path) -> None:
    proc = run(env, "--profiles", "memory-full", "--memory-source", str(tmp_path / "absent.md"))
    assert proc.returncode == 0, proc.stderr
    assert "NOT MEASURED: cannot read --memory-source" in rows(proc.stdout)["memory-full"][3]
    assert calls(env) == []


# ---------------------------------------------------------------- plugins from settings


def test_plugins_off_explicit_reads_only_the_plugin_ids_from_user_settings(env: dict) -> None:
    home = Path(env["HOME"])
    settings = home / ".claude" / "settings.json"
    settings.write_text(
        json.dumps({"enabledPlugins": {"b@m": True, "a@m": True}, "env": {"API_TOKEN": "s3cret-value"}}), encoding="utf-8"
    )
    before = settings.read_bytes()
    proc = run(env, "--profiles", "plugins-off-explicit", "--plugin-ids-from-settings")
    assert proc.returncode == 0, proc.stderr
    (call,) = calls(env)
    assert call["settings"]["enabledPlugins"] == {"a@m": False, "b@m": False}
    assert "s3cret-value" not in json.dumps(call) + proc.stdout + proc.stderr
    assert settings.read_bytes() == before


def test_plugins_off_explicit_without_enabled_plugins_is_not_measured(env: dict) -> None:
    proc = run(env, "--profiles", "plugins-off-explicit", "--plugin-ids-from-settings")
    assert proc.returncode == 0, proc.stderr
    assert "NOT MEASURED: no enabledPlugins keys" in rows(proc.stdout)["plugins-off-explicit"][3]
    assert calls(env) == []


# ---------------------------------------------------------------- write scope and usage fields


def test_help_states_the_exact_write_scope(env: dict) -> None:
    for argv in (["--help"], ["run", "--help"]):
        proc = probe(env, *argv)
        assert proc.returncode == 0, proc.stderr
        out = " ".join(proc.stdout.split())
        assert "WRITE SCOPE (exact)" in out
        assert "runs the hooks configured there" in out
        assert "session-env/<session-id>" in out
        assert "What it never writes: memory" in out


def test_extract_usage_keeps_the_session_id() -> None:
    mod = load_module()
    out = mod.extract_usage(json.dumps({"session_id": "abc", "usage": {"input_tokens": 1}}))
    assert out["session_id"] == "abc"


# ---------------------------------------------------------------- launch (interactive, pty)

ISHIM = r'''#!/usr/bin/env python3
import json, os, signal, sys, time
argv = sys.argv[1:]
mode = os.environ.get("SHIM_MODE", "ok")
sid = argv[argv.index("--session-id") + 1]
root = os.environ["SHIM_PROJECTS"]
settings_path = argv[argv.index("--settings") + 1]
with open(settings_path, encoding="utf-8") as fh:
    settings = json.load(fh)
cwd_settings = None
project_settings = os.path.join(os.getcwd(), ".claude", "settings.json")
if os.path.exists(project_settings):
    with open(project_settings, encoding="utf-8") as fh:
        cwd_settings = json.load(fh)
with open(os.environ["SHIM_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "settings": settings,
                         "cwd_settings": cwd_settings}) + "\n")
if mode == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if mode == "dies":
    sys.exit(4)
if mode == "trust":
    print("No, exit / Yes, I trust this folder / Enter to confirm, Esc to cancel", flush=True)
if mode not in ("never", "trust"):
    d = os.path.join(root, "proj")
    os.makedirs(d, exist_ok=True)
    recs = [
        {"type": "permission-mode", "permissionMode": "default"},
        {"type": "attachment", "attachment": {"type": "skill_listing", "content": "skills!", "skillCount": 2,
                                                "names": ["keep", "drop"]}},
        {"type": "attachment", "attachment": {"type": "deferred_tools_delta", "addedNames": ["Read", "Edit"],
                                                "addedLines": ["read-line", "edit-line"]}},
        {"type": "attachment", "attachment": {"type": "mystery_block", "payload": "abc"}},
        {"type": "assistant", "message": {"id": "m1", "model": argv[argv.index("--model") + 1],
         "usage": {"input_tokens": 3, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 500}}},
        {"type": "assistant", "message": {"id": "m1", "model": "x",
         "usage": {"input_tokens": 99, "cache_creation_input_tokens": 99, "cache_read_input_tokens": 99}}},
    ]
    with open(os.path.join(d, sid + ".jsonl"), "w", encoding="utf-8") as fh:
        for r in recs:
            fh.write(json.dumps(r) + "\n")
while True:
    line = sys.stdin.readline()
    if line.strip() == "/exit" and mode not in ("stubborn", "ignore-exit"):
        sys.exit(0)
    if not line:
        time.sleep(0.05)
'''


@pytest.fixture()
def ienv(env: dict, tmp_path: Path) -> dict:
    shim = tmp_path / "iclaude"
    shim.write_text(ISHIM, encoding="utf-8")
    shim.chmod(0o755)
    projects = tmp_path / "projects"
    projects.mkdir()
    e = dict(env)
    e["SHIM_PATH"] = str(shim)
    e["SHIM_PROJECTS"] = str(projects)
    e["PROJECTS"] = str(projects)
    return e


def launch(env: dict, *args: str, mode: str | None = None) -> subprocess.CompletedProcess:
    return probe(
        env, "launch", "--claude", env["SHIM_PATH"], "--transcripts-root", env["PROJECTS"],
        "--timeout", "3", "--exit-grace", "1", *args, mode=mode,
    )


def test_launch_reads_birth_usage_from_the_transcript_and_exits_cleanly(ienv: dict) -> None:
    proc = launch(ienv, "--profiles", "default,strict-mcp", "--json")
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    # default first, strict-mcp, default last
    assert [r["profile"] for r in out] == ["default (first)", "strict-mcp", "default (last)"]
    for r in out:
        assert r["status"] == "ok" and r["exit"] == "exit"
        # first record of the message only; the duplicate message.id record is not summed in
        assert (r["usage"]["input"], r["usage"]["cache_creation"], r["usage"]["cache_read"], r["usage"]["total"]) == (3, 1000, 500, 1503)
        assert r["transcript"].endswith(r["session_id"] + ".jsonl")
    argvs = [c["argv"] for c in calls(ienv)]
    assert len(argvs) == 3
    for a in argvs:
        assert a[0] == "ping"  # positional first prompt, no -p
        assert "-p" not in a and "--print" not in a
        assert "--dangerously-skip-permissions" not in a and "--allow-dangerously-skip-permissions" not in a
        assert a[a.index("--model") + 1] == "claude-opus-5-5"
    assert "--strict-mcp-config" in argvs[1] and "--strict-mcp-config" not in argvs[0]
    assert all(c["cwd"] != str(ROOT) for c in calls(ienv))


def test_launch_terminates_a_session_that_ignores_exit(ienv: dict) -> None:
    proc = launch(ienv, "--profiles", "default", "--no-bracket", "--json", mode="ignore-exit")
    assert proc.returncode == 0, proc.stderr
    (r,) = json.loads(proc.stdout)
    assert r["status"] == "ok" and r["exit"] == "terminated"


def test_launch_kills_a_session_that_ignores_sigterm(ienv: dict) -> None:
    proc = launch(ienv, "--profiles", "default", "--no-bracket", "--json", mode="stubborn")
    (r,) = json.loads(proc.stdout)
    assert r["status"] == "ok" and r["exit"] == "killed"


def test_launch_times_out_when_no_first_turn_lands(ienv: dict) -> None:
    proc = launch(ienv, "--profiles", "default", "--no-bracket", "--json", mode="never")
    assert proc.returncode == 1
    (r,) = json.loads(proc.stdout)
    assert r["status"] == "NOT MEASURED: no first assistant usage before timeout; no transcript appeared"
    assert r["exit"] in ("exit", "terminated", "killed")
    assert r["transcript"] is None


def test_launch_marks_trust_dialog_unmeasured_without_a_usage_number(ienv: dict) -> None:
    proc = launch(ienv, "--profiles", "default", "--no-bracket", "--json", mode="trust")
    assert proc.returncode == 1
    (r,) = json.loads(proc.stdout)
    assert r["status"] == "NOT MEASURED: folder trust dialog before the first prompt; no transcript appeared"
    assert r["transcript"] is None and "usage" not in r


def test_launch_reports_a_session_that_dies_before_the_first_turn(ienv: dict) -> None:
    proc = launch(ienv, "--profiles", "default", "--no-bracket", "--json", mode="dies")
    assert proc.returncode == 1
    (r,) = json.loads(proc.stdout)
    assert r["status"] == "NOT MEASURED: process exited before first assistant usage; no transcript appeared"
    assert r["exit"] == "already-exited" and "usage" not in r


def test_launch_reports_missing_binary_as_unmeasured(ienv: dict, tmp_path: Path) -> None:
    ienv["SHIM_PATH"] = str(tmp_path / "missing-claude")
    proc = launch(ienv, "--profiles", "default", "--no-bracket", "--json")
    assert proc.returncode == 1, proc.stderr
    (r,) = json.loads(proc.stdout)
    assert r["status"] == "NOT MEASURED: could not start Claude (FileNotFoundError: No such file or directory)"
    assert r["exit"] == "not-started" and r["transcript"] is None and "usage" not in r
    assert "Traceback" not in proc.stderr


def test_launch_repeat_brackets_defaults_once_and_runs_profiles_consecutively(ienv: dict, tmp_path: Path) -> None:
    skills = tmp_path / "skills.jsonl"
    skills.write_text(
        json.dumps({"type": "attachment", "attachment": {"type": "skill_listing", "names": ["keep", "drop"]}}),
        encoding="utf-8",
    )
    proc = launch(
        ienv,
        "--profiles",
        "memory-full,combined,skills-flag",
        "--repeat",
        "2",
        "--max-launches",
        "8",
        "--synthetic-memory",
        "--skills-from",
        str(skills),
        "--keep-skills",
        "keep",
        "--json",
    )
    assert proc.returncode == 0, proc.stderr
    assert "8 interactive launches planned" in proc.stderr
    out = json.loads(proc.stdout)
    assert [r["profile"] for r in out] == [
        "default (first)",
        "memory-full (1/2)",
        "memory-full (2/2)",
        "combined (1/2)",
        "combined (2/2)",
        "skills-flag (1/2)",
        "skills-flag (2/2)",
        "default (last)",
    ]
    assert len(calls(ienv)) == 8


def test_launch_over_plan_prints_plan_and_refuses_before_launching(ienv: dict, tmp_path: Path) -> None:
    skills = tmp_path / "skills.jsonl"
    skills.write_text(
        json.dumps({"type": "attachment", "attachment": {"type": "skill_listing", "names": ["drop"]}}),
        encoding="utf-8",
    )
    proc = launch(
        ienv,
        "--profiles",
        "memory-full,combined,skills-flag",
        "--repeat",
        "2",
        "--max-launches",
        "7",
        "--synthetic-memory",
        "--skills-from",
        str(skills),
    )
    assert proc.returncode != 0
    assert (
        "8 interactive launches planned: default (first), memory-full (1/2), memory-full (2/2), "
        "combined (1/2), combined (2/2), skills-flag (1/2), skills-flag (2/2), default (last)"
    ) in proc.stderr
    assert "refusing to start" in proc.stderr
    assert calls(ienv) == []


def test_launch_and_attribute_report_listing_and_unknown_attachment_evidence(ienv: dict) -> None:
    proc = launch(ienv, "--profiles", "default", "--no-bracket", "--json")
    assert proc.returncode == 0, proc.stderr
    (row,) = json.loads(proc.stdout)
    evidence = row["usage"]
    unknown_chars = len(json.dumps({"type": "mystery_block", "payload": "abc"}))
    assert evidence["skill_count"] == 2
    assert evidence["attachment_chars"]["skill_listing"] == 7
    assert evidence["deferred_tool_count"] == 2
    assert evidence["attachment_chars"]["mystery_block"] == unknown_chars

    table = launch(ienv, "--profiles", "default", "--no-bracket")
    assert table.returncode == 0, table.stderr
    assert "| skills | skill chars | deferred tools | attachment chars |" in table.stdout
    assert "mystery_block=" + str(unknown_chars) in table.stdout

    before = len(calls(ienv))
    attributed = probe(ienv, "attribute", row["transcript"], "--json")
    assert attributed.returncode == 0, attributed.stderr
    attr = json.loads(attributed.stdout)
    assert attr["attachment_chars"]["mystery_block"] == unknown_chars
    assert (attr["input"], attr["cache_creation"], attr["cache_read"], attr["total"]) == (3, 1000, 500, 1503)
    assert len(calls(ienv)) == before


def test_help_names_launch_and_limited_writes(env: dict) -> None:
    out = " ".join(probe(env, "--help").stdout.split())
    assert "Limited-write probe" in out and "session-env" in out and "launch" in out
    assert "Read-only probe" not in out
    assert "claude-opus-5-5" == load_module().DEFAULT_MODEL
