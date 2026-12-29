"""CLI regression fixtures for the managed-hook pre-spawn gate."""

from __future__ import annotations

import ast
import copy
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import types
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "managed_hook_prereq.py"
RUN_SCRIPT = SCRIPT
POLICY = SCRIPT.parents[2] / "scripts" / "managed_hook_policy.json"
HOOK = b"#!/bin/sh\nexit 0\n"
# The guard module the second-family runtime loads. In a passing fixture its
# bytes, and the policy engine's, have the digests the pinned entry G names.
OMP_ADAPTER_NAME = "destructive-command-guard.omp-hook.mjs"
ADAPTER = b"// destructive-command-guard OMP hook adapter (fixture)\n"
READINESS_NOW = "2026-09-15T12:00:00Z"
CONFINEMENT_NOW = "2026-09-15T14:00:00Z"
FIXTURES = Path(__file__).parent / "fixtures"

SPEC = importlib.util.spec_from_file_location("managed_hook_prereq", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _policy_git(repo, *args):
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
        GIT_AUTHOR_NAME="Policy Test", GIT_AUTHOR_EMAIL="policy@example.invalid",
        GIT_COMMITTER_NAME="Policy Test", GIT_COMMITTER_EMAIL="policy@example.invalid",
    )
    return subprocess.run(
        ["git", "-C", str(repo), *args], env=environment, check=True,
        capture_output=True, text=True, timeout=10,
    ).stdout.strip()


def _policy_repo(root, data=None):
    """Real immutable objects; only the external administrator read is injected."""
    checker = root / "skills" / "orchestrate" / SCRIPT.name
    policy = root / "scripts" / POLICY.name
    checker.parent.mkdir(parents=True)
    policy.parent.mkdir()
    checker.write_bytes(SCRIPT.read_bytes())
    policy.write_bytes(POLICY.read_bytes() if data is None else data)
    _policy_git(root, "init", "-q")
    _policy_git(root, "add", "skills", "scripts")
    tree = _policy_git(root, "write-tree")
    revision = _policy_git(root, "commit-tree", tree, "-m", "Pin checker and policy")
    pin = root / "owner-pin"
    pin.write_text(revision + "\n")
    spec = importlib.util.spec_from_file_location("_policy_fixture", checker)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._policy_pin = pin.read_bytes
    module.LANE_ENGINE = MODULE.LANE_ENGINE
    runner = root / "run-checker.py"
    runner.write_text(
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('checker', {str(checker)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        f"module._policy_pin = lambda: open({str(pin)!r}, 'rb').read()\n"
        f"module.LANE_ENGINE = __import__('pathlib').Path({str(MODULE.LANE_ENGINE)!r})\n"
        "raise SystemExit(module.main())\n"
    )
    return module, runner, pin


@pytest.fixture(scope="session")
def verified_policy(tmp_path_factory):
    return _policy_repo(tmp_path_factory.mktemp("policy"))


@pytest.fixture(autouse=True)
def _trusted_distribution(verified_policy, monkeypatch):
    module, runner, _pin = verified_policy
    monkeypatch.setattr(sys.modules[__name__], "RUN_SCRIPT", runner)
    def live_policy():
        try:
            return module._managed_policy()
        except module.Refusal as error:
            raise MODULE.Refusal(str(error)) from None

    monkeypatch.setattr(MODULE, "_managed_policy", live_policy)


def _fixture(
    tmp_path: Path,
    *,
    source: bytes | None = HOOK,
    applied: bytes | None = HOOK,
    settings: object = None,
    adapter: bytes | None = ADAPTER,
    adapter_source: bytes | None = ADAPTER,
):
    source_path = tmp_path / "source" / "destructive-command-guard.sh"
    target = tmp_path / "home" / ".claude" / "hooks" / "destructive-command-guard.sh"
    config = tmp_path / "home" / ".claude" / "settings.json"
    source_path.parent.mkdir(parents=True)
    target.parent.mkdir(parents=True)
    if source is not None:
        source_path.write_bytes(source)
    if applied is not None:
        target.write_bytes(applied)
        target.chmod(0o755)
    if adapter is not None:
        target.with_name(OMP_ADAPTER_NAME).write_bytes(adapter)
    if adapter_source is not None:
        source_path.with_name(OMP_ADAPTER_NAME).write_bytes(adapter_source)
    if settings is None:
        settings = {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": str(target)}]}
                ]
            }
        }
    config.write_text(json.dumps(settings))
    return source_path, target, config


def _rendered_true_settings(target: Path):
    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": str(target),
                            "timeout": 10,
                            "statusMessage": "Checking destructive command guardrails...",
                        },
                        {"type": "command", "command": "~" + "/.claude/hooks/git-guard.sh"},
                    ],
                }
            ],
            "Stop": [{"hooks": [{"type": "command", "command": "verify-gate"}]}],
        }
    }


# Claude Code location variables the checker reads or refuses on. Each run
# drops them from the inherited environment so the runner's own session cannot
# change a case; a case that needs one sets it through ``env_extra``.
CLAUDE_LOCATION_ENV = (
    "CLAUDE_PROJECT_DIR",
    "CLAUDE_CONFIG_DIR",
    "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB",
    "CLAUDE_CODE_SAFE_MODE",
    "CLAUDE_CODE_SIMPLE",
    "CLAUDE_CODE_PLUGIN_CACHE_DIR",
    "CLAUDE_CODE_PLUGIN_SEED_DIR",
    "CLAUDE_CODE_PLUGIN_DIRS",
)
_PROJECT_ROOT = object()


@pytest.fixture(autouse=True)
def _no_claude_location_env(monkeypatch):
    # The same isolation for cases that call the module in-process.
    for name in CLAUDE_LOCATION_ENV:
        monkeypatch.delenv(name, raising=False)


def _environment(home: Path, env_extra=None) -> dict[str, str]:
    environment = os.environ.copy()
    for name in CLAUDE_LOCATION_ENV:
        environment.pop(name, None)
    environment["HOME"] = str(home)
    environment["XDG_CONFIG_HOME"] = str(home / ".config")
    if env_extra:
        environment.update(env_extra)
    return environment


def _run(
    paths,
    harness="claude",
    running_argv=None,
    *,
    include_harness=True,
    extra_args=(),
    env_extra=None,
    project_dir: object = _PROJECT_ROOT,
    cwd: Path | None = None,
    pin_guard: bool = True,
):
    """Run the checker against a fixture. ``project_dir`` defaults to the
    fixture root, never the test runner's cwd, so project and local settings
    there cannot leak into a case; ``None`` omits ``--project-dir``. With
    ``harness="omp"`` a passing entry G is pinned first unless the case pinned
    its own or passes ``pin_guard=False``."""
    source, target, config = paths
    if harness == "omp" and pin_guard and not _declaration(target).exists():
        _pin_guard(paths)
    command = [
        sys.executable,
        str(RUN_SCRIPT),
        "--source",
        str(source),
        "--applied",
        str(target),
        "--settings",
        str(config),
    ]
    if project_dir is _PROJECT_ROOT:
        project_dir = target.parents[3]
    if project_dir is not None:
        command.extend(("--project-dir", str(project_dir)))
    if include_harness:
        command.extend(("--harness", harness))
    if running_argv is not None:
        value = running_argv if isinstance(running_argv, str) else json.dumps(running_argv)
        command.extend(("--running-argv-json", value))
    command.extend(extra_args)
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=10,
        env=_environment(target.parents[2], env_extra),
        cwd=cwd,
    )


def _run_override(paths, extra_args, harness="claude", running_argv=None, env_extra=None):
    source, target, config = paths
    if harness == "omp" and not _declaration(target).exists():
        _pin_guard(paths)
    command = [
        sys.executable,
        str(RUN_SCRIPT),
        "--source",
        str(source),
        "--applied",
        str(target),
        "--settings",
        str(config),
        "--project-dir",
        str(target.parents[3]),
        "--harness",
        harness,
    ]
    if running_argv is not None:
        value = running_argv if isinstance(running_argv, str) else json.dumps(running_argv)
        command.extend(("--running-argv-json", value))
    command.extend(extra_args)
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=10,
        env=_environment(target.parents[2], env_extra),
    )


GUARD_HOOK = "destructive-command-guard"
GUARD_MODULE = "~" + "/.claude/hooks/" + OMP_ADAPTER_NAME
GUARD_ENGINE = "~" + "/.claude/hooks/destructive-command-guard.sh"
_DEFAULT_GUARD = object()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _guard_hook(**changes) -> dict[str, object]:
    hook: dict[str, object] = {
        "module": GUARD_MODULE,
        "module_sha256": _sha256(ADAPTER),
        "policy_engine": GUARD_ENGINE,
        "policy_engine_sha256": _sha256(HOOK),
        "load_proof": {"kind": "argv-flag", "flag": "--hook"},
    }
    hook.update(changes)
    return hook


def _g_entry(**changes) -> dict[str, object]:
    return {"version": 1, "hooks": {GUARD_HOOK: _guard_hook(**changes)}}


def _engine_git(repo: Path, *args: str) -> str:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return subprocess.run(
        [
            "git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Guard Test",
            "-c", "user.email=guard@example.invalid", "-C", str(repo), *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
        env=environment,
    ).stdout.strip()


def _declaration(target: Path) -> Path:
    return target.parents[2] / ".config" / "harness-core" / "second-family-engine.json"


def _pin_guard(paths, guard: object = _DEFAULT_GUARD) -> Path:
    """Commit an adapter whose entry G is ``guard`` and declare that revision,
    the way a second-family engine is selected. Returns the adapter file."""
    target = paths[1]
    repo = (target.parents[3] / "engine").resolve()
    if not repo.exists():
        repo.mkdir()
        _engine_git(repo, "init", "-q")
    entries: dict[str, object] = {key: {} for key in "ACGUPQMRX"}
    entries["G"] = _g_entry() if guard is _DEFAULT_GUARD else guard
    adapter = repo / "adapter.json"
    adapter.write_text(json.dumps({"version": 1, "entries": entries, "dependencies": []}))
    _engine_git(repo, "add", "adapter.json")
    _engine_git(repo, "commit", "-q", "--allow-empty", "-m", "Pin guard entry")
    declaration = _declaration(target)
    declaration.parent.mkdir(parents=True, exist_ok=True)
    declaration.write_text(
        json.dumps(
            {
                "schema": "second-family-engine/v1",
                "adapter": str(adapter),
                "revision": _engine_git(repo, "rev-parse", "HEAD"),
                "sha256": _sha256(adapter.read_bytes()),
            }
        )
    )
    return adapter


def _assert_refused(proc, reason):
    assert proc.returncode == 2
    state_lines = proc.stdout.splitlines()
    assert len(state_lines) == 1
    assert state_lines[0].startswith("prereq_state: installed=")
    assert " elected=" in state_lines[0]
    assert " attended_override=none " in state_lines[0]
    assert " unattended=refused:" in state_lines[0]
    expected = f"refuse_builder_spawn: {reason}\n"
    if reason == "managed_hook_omp_adapter_absent":
        assert proc.stderr.startswith(expected)
        assert "verdict derived from supplied OMP argv" in proc.stderr
        assert "expected: --hook " in proc.stderr
        assert "response: dispatch through the managed lane dispatcher" in proc.stderr
        assert "attended override: never" in proc.stderr
    else:
        assert proc.stderr == expected


@pytest.mark.parametrize(
    ("missing", "reason"),
    (("source", "managed_hook_source_absent"), ("applied", "managed_hook_absent")),
)
def test_absent_engine_refuses_builder_spawn(tmp_path, missing, reason):
    paths = _fixture(tmp_path, **{missing: None})
    _assert_refused(_run(paths), reason)


def test_present_executable_byte_identical_and_wired_proceeds(tmp_path):
    proc = _run(_fixture(tmp_path))
    assert proc.returncode == 0
    assert proc.stdout == (
        "prereq_state: installed=y elected=n attended_override=none "
        "unattended=refused:managed_hook_wiring_unelected\n"
        "managed_hook_ready\n"
    )
    assert proc.stderr == ""


def test_wired_but_bytes_differ_refuses_with_exact_drift_reason(tmp_path):
    _assert_refused(_run(_fixture(tmp_path, applied=b"drift\n")), "managed_hook_drift")


@pytest.mark.parametrize(
    ("which", "reason"),
    (("source", "managed_hook_source_symlink"), ("applied", "managed_hook_symlink")),
)
def test_engine_symlink_refuses_without_following(tmp_path, which, reason):
    paths = _fixture(tmp_path, **{which: None})
    path = paths[0 if which == "source" else 1]
    real = tmp_path / f"real-{which}"
    real.write_bytes(HOOK)
    real.chmod(0o755)
    path.symlink_to(real)
    _assert_refused(_run(paths), reason)


@pytest.mark.parametrize(
    ("which", "reason"),
    (("source", "managed_hook_source_not_regular"), ("applied", "managed_hook_not_regular")),
)
def test_engine_non_regular_refuses(tmp_path, which, reason):
    paths = _fixture(tmp_path, **{which: None})
    paths[0 if which == "source" else 1].mkdir()
    _assert_refused(_run(paths), reason)


def test_applied_engine_must_be_executable(tmp_path):
    paths = _fixture(tmp_path)
    paths[1].chmod(0o644)
    _assert_refused(_run(paths), "managed_hook_not_executable")


@pytest.mark.parametrize("harness", ("claude", "omp"))
def test_owner_without_execute_refuses_policy_engine(tmp_path, harness):
    paths = _fixture(tmp_path)
    paths[1].chmod(0o645)
    proc = _run(paths, harness=harness, running_argv=_omp_argv(paths))
    _assert_refused(proc, "managed_hook_not_executable")
    assert "installed=n" in proc.stdout


@pytest.mark.parametrize("stage", ("lstat", "fstat"))
def test_policy_engine_execute_permission_at_each_read_stage(tmp_path, monkeypatch, stage):
    path = tmp_path / "engine"
    path.write_bytes(HOOK)
    path.chmod(0o645 if stage == "lstat" else 0o755)
    original_open = os.open

    def open_after_check(subject, flags):
        assert stage == "fstat", "non-executable engine was opened"
        path.chmod(0o645)
        return original_open(subject, flags)

    monkeypatch.setattr(MODULE.os, "open", open_after_check)
    hook = MODULE.GuardHook(path, _sha256(HOOK), path, _sha256(HOOK), "argv-flag", "--hook")
    failures, passed = [], set()
    MODULE._check_policy_engine(GUARD_HOOK, hook, [], failures, passed)
    assert failures == ["managed_hook_not_executable"]
    assert passed == set(), "non-executable policy engine was recorded as ready"


@pytest.mark.parametrize("target", (Path("/engine"), 17), ids=("path", "descriptor"))
@pytest.mark.parametrize("allowed", (False, True))
def test_execute_access_uses_effective_principal(monkeypatch, target, allowed):
    calls = []

    def access(subject, mode, *, effective_ids):
        calls.append((subject, mode, effective_ids))
        return allowed

    monkeypatch.setattr(MODULE.os, "access", access)
    monkeypatch.setattr(MODULE.os, "supports_effective_ids", {access})
    monkeypatch.setattr(MODULE.os, "supports_fd", {access})
    info = types.SimpleNamespace(st_uid=101, st_gid=201, st_mode=stat.S_IFREG | 0o755)
    assert MODULE._can_execute(target, info) is allowed
    assert calls == [(target, os.X_OK, True)]


@pytest.mark.parametrize("unsupported", ("effective-ids", "descriptor"))
@pytest.mark.parametrize(
    "uid,gid,mode,allowed",
    (
        (101, 202, 0o645, False),
        (101, 202, 0o755, True),
        (102, 201, 0o654, True),
        (102, 202, 0o654, True),
        (102, 202, 0o641, False),
        (102, 203, 0o654, False),
        (102, 203, 0o744, False),
        (102, 203, 0o641, True),
    ),
    ids=("owner-denied", "owner-allowed", "primary-group", "supplementary-group",
         "group-denied", "nonmember-group", "nonmember-owner", "other-allowed"),
)
def test_execute_mode_fallback_matches_effective_class(
    monkeypatch, unsupported, uid, gid, mode, allowed
):
    def unexpected_access(*args, **kwargs):
        pytest.fail("unsupported access check was called")

    monkeypatch.setattr(MODULE.os, "access", unexpected_access)
    monkeypatch.setattr(
        MODULE.os, "supports_effective_ids",
        set() if unsupported == "effective-ids" else {unexpected_access},
    )
    monkeypatch.setattr(MODULE.os, "supports_fd", set())
    monkeypatch.setattr(MODULE.os, "geteuid", lambda: 101)
    monkeypatch.setattr(MODULE.os, "getegid", lambda: 201)
    monkeypatch.setattr(MODULE.os, "getgroups", lambda: [202])
    info = types.SimpleNamespace(st_uid=uid, st_gid=gid, st_mode=stat.S_IFREG | mode)
    target = Path("/engine") if unsupported == "effective-ids" else 17
    assert MODULE._can_execute(target, info) is allowed


def test_stat_read_and_race_faults_have_named_refusals(tmp_path, monkeypatch):
    path = tmp_path / "engine"
    path.write_bytes(HOOK)

    monkeypatch.setattr(Path, "lstat", lambda _path: (_ for _ in ()).throw(OSError()))
    with pytest.raises(MODULE.Refusal, match="^managed_hook_source_stat_failed$"):
        MODULE._read_regular(path, "managed_hook_source")
    monkeypatch.undo()

    monkeypatch.setattr(MODULE.os, "read", lambda *_args: (_ for _ in ()).throw(OSError()))
    with pytest.raises(MODULE.Refusal, match="^managed_hook_source_unreadable$"):
        MODULE._read_regular(path, "managed_hook_source")
    monkeypatch.undo()

    original_lstat = Path.lstat
    calls = 0

    def changed_lstat(subject):
        nonlocal calls
        calls += 1
        result = original_lstat(subject)
        if calls == 2:
            values = list(result)
            values[1] += 1
            return os.stat_result(values)
        return result

    monkeypatch.setattr(Path, "lstat", changed_lstat)
    with pytest.raises(MODULE.Refusal, match="^managed_hook_source_race$"):
        MODULE._read_regular(path, "managed_hook_source")


def test_settings_wrong_shapes_and_non_command_entries_are_unwired(tmp_path):
    cases = (
        [],
        {"hooks": []},
        {"hooks": {"PreToolUse": {}}},
        {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": None}]}},
        {"hooks": {"PreToolUse": [{"matcher": "Read", "hooks": [{"type": "command"}]}]}},
        {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "prompt", "command": "placeholder"}]}]}},
        {"nested": {"matcher": "Bash", "type": "command", "command": "placeholder"}},
    )
    for index, settings in enumerate(cases):
        paths = _fixture(tmp_path / str(index), settings=settings)
        if "placeholder" in paths[2].read_text():
            paths[2].write_text(paths[2].read_text().replace("placeholder", str(paths[1])))
        _assert_refused(_run(paths), "managed_hook_unwired")


def test_command_must_be_exact_applied_path(tmp_path):
    paths = _fixture(tmp_path)
    settings = json.loads(paths[2].read_text())
    settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"] += " --extra"
    paths[2].write_text(json.dumps(settings))
    _assert_refused(_run(paths), "managed_hook_unwired")


def test_rendered_true_wiring_is_elected_configuration(tmp_path):
    paths = _fixture(tmp_path)
    paths[2].write_text(json.dumps(_rendered_true_settings(paths[1])))
    proc = _run(paths)
    assert proc.returncode == 0
    assert proc.stdout == (
        "prereq_state: installed=y elected=y attended_override=none "
        "unattended=refused:layer1_evidence_absent\n"
        "managed_hook_ready\n"
    )


def test_literal_tilde_rendered_command_points_to_default_applied_path(tmp_path):
    paths = _fixture(tmp_path)
    settings = _rendered_true_settings(paths[1])
    settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = (
        "~" + "/.claude/hooks/destructive-command-guard.sh"
    )
    paths[2].write_text(json.dumps(settings))
    proc = _run(paths)
    assert proc.returncode == 0
    assert "installed=y elected=y" in proc.stdout


def test_omitted_settings_flag_reads_the_home_settings_file(tmp_path):
    # Without --settings the checker reads settings.json in the home folder's
    # .claude directory. The literal is built from parts, like the checker's.
    assert MODULE.SETTINGS == "~" + "/.claude/settings.json"
    source, target, config = _fixture(tmp_path)
    config.write_text(json.dumps(_rendered_true_settings(target)))
    assert config == target.parents[2] / ".claude" / "settings.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(RUN_SCRIPT),
            "--source",
            str(source),
            "--applied",
            str(target),
            "--project-dir",
            str(target.parents[3]),
            "--harness",
            "claude",
        ],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=10,
        env=_environment(target.parents[2]),
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == (
        "prereq_state: installed=y elected=y attended_override=none "
        "unattended=refused:layer1_evidence_absent\n"
        "managed_hook_ready\n"
    )


@pytest.mark.parametrize(
    "command",
    (
        "$HOME/.claude/hooks/destructive-command-guard.sh",
        ".claude/hooks/destructive-command-guard.sh",
        "SYMLINKED/destructive-command-guard.sh",
    ),
)
def test_only_literal_tilde_and_resolved_absolute_commands_are_wired(tmp_path, command):
    paths = _fixture(tmp_path)
    settings = _rendered_true_settings(paths[1])
    if command.startswith("SYMLINKED/"):
        link = tmp_path / "hooks-link"
        link.symlink_to(paths[1].parent, target_is_directory=True)
        command = str(link / paths[1].name)
    settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = command
    paths[2].write_text(json.dumps(settings))
    _assert_refused(_run(paths), "managed_hook_unwired")


@pytest.mark.parametrize(
    "change",
    ("missing-timeout", "wrong-timeout", "wrong-status", "extra-member", "duplicate"),
)
def test_present_but_altered_wiring_is_unelected(tmp_path, change):
    paths = _fixture(tmp_path)
    settings = _rendered_true_settings(paths[1])
    hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]
    if change == "missing-timeout":
        del hook["timeout"]
    elif change == "wrong-timeout":
        hook["timeout"] = 11
    elif change == "wrong-status":
        hook["statusMessage"] = "A lookalike message"
    elif change == "extra-member":
        hook["async"] = False
    else:
        settings["hooks"]["PreToolUse"][0]["hooks"].append(dict(hook))
    paths[2].write_text(json.dumps(settings))
    proc = _run(paths, extra_args=("--unattended",))
    _assert_refused(proc, "managed_hook_wiring_unelected")


@pytest.mark.parametrize("scope", ("same-group", "prior-group"))
def test_preceding_hook_wiring_is_shadowed(tmp_path, scope):
    paths = _fixture(tmp_path)
    settings = _rendered_true_settings(paths[1])
    other = {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": "~" + "/.claude/hooks/other.sh"}],
    }
    if scope == "same-group":
        settings["hooks"]["PreToolUse"][0]["hooks"].insert(0, other["hooks"][0])
    else:
        settings["hooks"]["PreToolUse"].insert(0, other)
    paths[2].write_text(json.dumps(settings))
    proc = _run(paths, extra_args=("--unattended",))
    _assert_refused(proc, "managed_hook_wiring_shadowed")


def test_nonmatching_preceding_group_is_unelected_but_not_shadowing(tmp_path):
    paths = _fixture(tmp_path)
    settings = _rendered_true_settings(paths[1])
    settings["hooks"]["PreToolUse"].insert(
        0,
        {"matcher": "Read", "hooks": [{"type": "command", "command": "read-check"}]},
    )
    paths[2].write_text(json.dumps(settings))
    proc = _run(paths, extra_args=("--unattended",))
    _assert_refused(proc, "managed_hook_wiring_unelected")


def test_regex_preceding_group_that_matches_bash_is_shadowing(tmp_path):
    paths = _fixture(tmp_path)
    settings = _rendered_true_settings(paths[1])
    settings["hooks"]["PreToolUse"].insert(
        0,
        {"matcher": ".*", "hooks": [{"type": "command", "command": "broad-check"}]},
    )
    paths[2].write_text(json.dumps(settings))
    proc = _run(paths, extra_args=("--unattended",))
    _assert_refused(proc, "managed_hook_wiring_shadowed")


def _elected_fixture(tmp_path: Path):
    paths = _fixture(tmp_path)
    paths[2].write_text(json.dumps(_rendered_true_settings(paths[1])))
    return paths


def _json_file(path: Path, value: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return path


def test_unattended_requires_layer1_evidence(tmp_path):
    proc = _run(
        _elected_fixture(tmp_path), extra_args=("--unattended", "--now", READINESS_NOW)
    )
    _assert_refused(proc, "layer1_evidence_absent")


@pytest.mark.parametrize(
    ("evidence", "reason"),
    (
        ({"dead_man_ok": False, "checked_at": "2026-09-15T12:00:00Z"}, "layer1_evidence_failing"),
        (
            {
                "dead_man_ok": False,
                "checked_at": "2026-09-15T12:00:00Z",
                "unverified": [
                    "host_backup_fresh"
                ],
                "checks": {
                    "host_backup_fresh": {
                        "pass": False,
                        "verified": False,
                        "detail": "x"
                    },
                    "other": {
                        "pass": True,
                        "verified": True,
                        "detail": "y"
                    }
                }
            },
            "layer1_evidence_unverified",
        ),
        (
            {
                "dead_man_ok": False,
                "checked_at": "2026-09-15T12:00:00Z",
                "unverified": [
                    "host_backup_fresh"
                ],
                "checks": {
                    "host_backup_fresh": {
                        "pass": False,
                        "verified": False,
                        "detail": "x"
                    },
                    "other": {
                        "pass": False,
                        "verified": True,
                        "detail": "y"
                    }
                }
            },
            "layer1_evidence_failing",
        ),
        (
            {
                "dead_man_ok": False,
                "checked_at": "2026-09-15T12:00:00Z",
                "unverified": [],
                "checks": {
                    "host_backup_fresh": {
                        "pass": False,
                        "verified": False,
                        "detail": "x"
                    },
                    "other": {
                        "pass": True,
                        "verified": True,
                        "detail": "y"
                    }
                }
            },
            "layer1_evidence_failing",
        ),
        (
            {
                "dead_man_ok": False,
                "checked_at": "2026-09-15T12:00:00Z",
                "unverified": "host_backup_fresh",
                "checks": {
                    "host_backup_fresh": {
                        "pass": False,
                        "verified": False,
                        "detail": "x"
                    },
                    "other": {
                        "pass": True,
                        "verified": True,
                        "detail": "y"
                    }
                }
            },
            "layer1_evidence_failing",
        ),
        (
            {
                "dead_man_ok": False,
                "checked_at": "2026-09-15T12:00:00Z",
                "unverified": [
                    1
                ],
                "checks": {
                    "host_backup_fresh": {
                        "pass": False,
                        "verified": False,
                        "detail": "x"
                    },
                    "other": {
                        "pass": True,
                        "verified": True,
                        "detail": "y"
                    }
                }
            },
            "layer1_evidence_failing",
        ),
        ({"dead_man_ok": True, "checked_at": "not-a-time"}, "layer1_evidence_failing"),
        ({"dead_man_ok": True}, "layer1_evidence_failing"),
        ([], "layer1_evidence_failing"),
        ({"dead_man_ok": True, "checked_at": "2026-09-13T11:59:59Z"}, "layer1_evidence_stale"),
        ({"dead_man_ok": True, "checked_at": "2026-09-15T12:00:01Z"}, "layer1_evidence_stale"),
    ),
)
def test_layer1_evidence_refusals_are_stable(tmp_path, evidence, reason):
    path = _json_file(tmp_path / "layer1.json", evidence)
    proc = _run(
        _elected_fixture(tmp_path / "gate"),
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(path),
            "--now",
            READINESS_NOW,
        ),
    )
    _assert_refused(proc, reason)


@pytest.mark.parametrize(
    "checked_at",
    (
        "2026-9-15T1:2:3Z",
        "2026-09-15 13:00:00Z",
        "2026-09-15T13:00:00+00:00",
        "2026-09-15T13:00:00.5Z",
    ),
)
def test_layer1_timestamp_requires_canonical_utc_form(tmp_path, checked_at):
    path = _json_file(
        tmp_path / "layer1.json",
        {"dead_man_ok": True, "checked_at": checked_at},
    )
    proc = _run(
        _elected_fixture(tmp_path / "gate"),
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(path),
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    _assert_refused(proc, "layer1_evidence_failing")


def test_fresh_layer1_evidence_reaches_confinement_gate(tmp_path):
    path = _json_file(
        tmp_path / "layer1.json",
        {"dead_man_ok": True, "checked_at": "2026-09-13T12:00:00Z"},
    )
    proc = _run(
        _elected_fixture(tmp_path / "gate"),
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(path),
            "--now",
            READINESS_NOW,
        ),
    )
    _assert_refused(proc, "confinement_evidence_absent")


def test_layer1_default_path_is_under_the_health_monitor_output(tmp_path):
    paths = _elected_fixture(tmp_path)
    _json_file(
        paths[1].parents[1] / "logs" / "portfolio" "-health" / "layer1-evidence.json",
        {"dead_man_ok": True, "checked_at": "2026-09-15T12:00:00Z"},
    )
    proc = _run(paths, extra_args=("--unattended", "--now", READINESS_NOW))
    _assert_refused(proc, "confinement_evidence_absent")


def _layer1_file(tmp_path: Path) -> Path:
    return _json_file(
        tmp_path / "layer1.json",
        {"dead_man_ok": True, "checked_at": "2026-09-15T12:00:00Z"},
    )


def _confinement_record(*, harness="claude", result="denied", **changes):
    record = {
        "schema": "confinement-evidence/1",
        "harness": harness,
        "principal": "501/user",
        "probe": "touch-home-denied",
        "result": result,
        "checked_at": "2026-09-15T13:25:53Z",
        "details": "all 12 temporary sentinel attempts wrote",
    }
    record.update(changes)
    return record


def _jsonl_file(path: Path, records: list[object]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return path


def _confinement_file(tmp_path: Path, *, harness="claude", result="denied") -> Path:
    path = tmp_path / "confinement.jsonl"
    fixture = FIXTURES / f"confinement_evidence_{result}.jsonl"
    if harness == "claude" and fixture.exists():
        path.write_text(fixture.read_text())
        return path
    return _jsonl_file(path, [_confinement_record(harness=harness, result=result)])


def _run_module_main(
    monkeypatch,
    capsys,
    paths,
    layer1: Path,
    confinement: Path,
    *,
    include_confinement_flag: bool,
):
    source, target, config = paths
    argv = [
        str(SCRIPT),
        "--source",
        str(source),
        "--applied",
        str(target),
        "--settings",
        str(config),
        "--harness",
        "claude",
        "--unattended",
        "--layer1-evidence",
        str(layer1),
        "--now",
        CONFINEMENT_NOW,
    ]
    if include_confinement_flag:
        argv.extend(("--confinement-evidence", str(confinement)))
    monkeypatch.setattr(sys, "argv", argv)
    assert MODULE.main() == 0
    captured = capsys.readouterr()
    assert "unattended=ready" in captured.out
    assert captured.err == ""


def test_omitted_confinement_flag_reads_patched_default_path(
    tmp_path, monkeypatch, capsys
):
    confinement = _confinement_file(tmp_path)
    monkeypatch.setattr(MODULE, "DEFAULT_CONFINEMENT_EVIDENCE", str(confinement))
    _run_module_main(
        monkeypatch,
        capsys,
        _elected_fixture(tmp_path / "gate"),
        _layer1_file(tmp_path),
        confinement,
        include_confinement_flag=False,
    )


def test_explicit_confinement_flag_overrides_default_path(
    tmp_path, monkeypatch, capsys
):
    confinement = _confinement_file(tmp_path)
    monkeypatch.setattr(
        MODULE,
        "DEFAULT_CONFINEMENT_EVIDENCE",
        str(tmp_path / "default-must-not-be-read.jsonl"),
    )
    _run_module_main(
        monkeypatch,
        capsys,
        _elected_fixture(tmp_path / "gate"),
        _layer1_file(tmp_path),
        confinement,
        include_confinement_flag=True,
    )


def test_expected_principal_refuses_freshest_mismatch_by_name(tmp_path):
    confinement = _jsonl_file(
        tmp_path / "confinement.jsonl",
        [
            _confinement_record(
                principal="450/_unattended", checked_at="2026-09-15T13:20:00Z"
            ),
            _confinement_record(
                principal="501/user", checked_at="2026-09-15T13:30:00Z"
            ),
        ],
    )
    proc = _run(
        _elected_fixture(tmp_path / "gate"),
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(_layer1_file(tmp_path)),
            "--confinement-evidence",
            str(confinement),
            "--expect-principal",
            "450/_unattended",
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    _assert_refused(
        proc,
        'confinement_evidence_principal_mismatch expected="450/_unattended" '
        'found="501/user"',
    )


def test_expected_principal_uses_freshest_matching_record(tmp_path):
    confinement = _jsonl_file(
        tmp_path / "confinement.jsonl",
        [
            _confinement_record(
                principal="501/user", checked_at="2026-09-15T13:20:00Z"
            ),
            _confinement_record(
                principal="450/_unattended", checked_at="2026-09-15T13:30:00Z"
            ),
        ],
    )
    proc = _run(
        _elected_fixture(tmp_path / "gate"),
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(_layer1_file(tmp_path)),
            "--confinement-evidence",
            str(confinement),
            "--expect-principal",
            "450/_unattended",
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    assert proc.returncode == 0
    assert "unattended=ready" in proc.stdout
    assert proc.stderr == ""


def test_omitted_expected_principal_preserves_other_principal_acceptance(tmp_path):
    confinement = _jsonl_file(
        tmp_path / "confinement.jsonl",
        [_confinement_record(principal="501/user")],
    )
    proc = _run(
        _elected_fixture(tmp_path / "gate"),
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(_layer1_file(tmp_path)),
            "--confinement-evidence",
            str(confinement),
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    assert proc.returncode == 0
    assert "unattended=ready" in proc.stdout
    assert proc.stderr == ""


def test_expected_principal_refuses_missing_principal_with_same_token(tmp_path):
    record = _confinement_record()
    del record["principal"]
    confinement = _jsonl_file(tmp_path / "confinement.jsonl", [record])
    proc = _run(
        _elected_fixture(tmp_path / "gate"),
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(_layer1_file(tmp_path)),
            "--confinement-evidence",
            str(confinement),
            "--expect-principal",
            "450/_unattended",
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    _assert_refused(
        proc,
        'confinement_evidence_principal_mismatch expected="450/_unattended" '
        "found=<missing>",
    )


@pytest.mark.parametrize(
    "records",
    (
        [{}],
        [_confinement_record(schema="confinement-evidence/2")],
        [_confinement_record(result="wrote")],
        [_confinement_record(result="error")],
        [_confinement_record(harness="omp")],
        [_confinement_record(probe="different-probe")],
        [_confinement_record(checked_at="not-a-time")],
        [_confinement_record(checked_at="2026-09-13T13:59:59Z")],
        [_confinement_record(checked_at="2026-09-15T14:00:01Z")],
        [{key: value for key, value in _confinement_record().items() if key != "principal"}],
        [_confinement_record(result="wrote"), _confinement_record(harness="omp")],
        [_confinement_record(), _confinement_record(result="wrote")],
        [_confinement_record(layer2=123)],
        [_confinement_record(layer2="")],
        [{**_confinement_record(), "unexpected_field": "x"}],
    ),
)
def test_unattended_rejects_invalid_or_non_denied_confinement_evidence(tmp_path, records):
    layer1 = _layer1_file(tmp_path)
    confinement = _jsonl_file(tmp_path / "confinement.jsonl", records)
    proc = _run(
        _elected_fixture(tmp_path / "gate"),
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(layer1),
            "--confinement-evidence",
            str(confinement),
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    _assert_refused(proc, "confinement_evidence_absent")


def test_unattended_rejects_landed_producer_wrote_sample(tmp_path):
    proc = _run(
        _elected_fixture(tmp_path / "gate"),
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(_layer1_file(tmp_path)),
            "--confinement-evidence",
            str(_confinement_file(tmp_path, result="wrote")),
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    _assert_refused(proc, "confinement_evidence_absent")


@pytest.mark.parametrize(
    "checked_at",
    (
        "2026-9-15T1:2:3Z",
        "2026-09-15 13:00:00Z",
        "2026-09-15T13:00:00+00:00",
        "2026-09-15T13:00:00.5Z",
    ),
)
def test_confinement_timestamp_requires_canonical_utc_form(tmp_path, checked_at):
    layer1 = _layer1_file(tmp_path)
    confinement = _jsonl_file(
        tmp_path / "confinement.jsonl",
        [_confinement_record(checked_at=checked_at)],
    )
    proc = _run(
        _elected_fixture(tmp_path / "gate"),
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(layer1),
            "--confinement-evidence",
            str(confinement),
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    _assert_refused(proc, "confinement_evidence_absent")


@pytest.mark.parametrize("harness", ("claude", "omp"))
def test_unattended_ready_requires_matching_per_harness_confinement_proof(tmp_path, harness):
    paths = _elected_fixture(tmp_path / "gate")
    layer1 = _layer1_file(tmp_path)
    confinement = _confinement_file(tmp_path, harness=harness)
    running_argv = None
    if harness == "omp":
        running_argv = ["omp", "--hook", str(paths[1].with_name("destructive-command-guard.omp-hook.mjs"))]
    proc = _run(
        paths,
        harness=harness,
        running_argv=running_argv,
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(layer1),
            "--confinement-evidence",
            str(confinement),
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    assert proc.returncode == 0
    assert proc.stderr == ""
    guard_line = "managed_hook_guard: omp-hook\n" if harness == "omp" else ""
    assert proc.stdout == (
        "prereq_state: installed=y elected=y attended_override=none unattended=ready\n"
        f"{guard_line}"
        "managed_hook_ready\n"
    )


def test_every_matching_confinement_record_may_be_denied(tmp_path):
    paths = _elected_fixture(tmp_path / "gate")
    confinement = _jsonl_file(
        tmp_path / "confinement.jsonl",
        [_confinement_record(), _confinement_record(details="second probe denied")],
    )
    proc = _run(
        paths,
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(_layer1_file(tmp_path)),
            "--confinement-evidence",
            str(confinement),
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    assert proc.returncode == 0
    assert "unattended=ready" in proc.stdout


@pytest.mark.parametrize(
    "layer2",
    (
        "Seatbelt (native, -s workspace-write)",
        "sandbox-runtime (native; CONFIRMED ON)",
        "GAP",
    ),
)
def test_confinement_record_with_layer2_still_validates(tmp_path, layer2):
    """CX16: layer2 is an additive OPTIONAL eighth field — a record that
    carries the E4/CX16 ruled layer-2 text for any harness must still gate
    the same as a plain seven-field record (no schema version bump)."""
    paths = _elected_fixture(tmp_path / "gate")
    confinement = _jsonl_file(
        tmp_path / "confinement.jsonl",
        [_confinement_record(layer2=layer2)],
    )
    proc = _run(
        paths,
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(_layer1_file(tmp_path)),
            "--confinement-evidence",
            str(confinement),
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    assert proc.returncode == 0
    assert "unattended=ready" in proc.stdout


def test_confinement_record_without_layer2_is_unaffected_regression(tmp_path):
    """A record minted before layer2 existed (exactly the original seven
    fields) must keep validating unchanged — the additive-field promise."""
    paths = _elected_fixture(tmp_path / "gate")
    record = _confinement_record()
    assert set(record) == {
        "schema",
        "harness",
        "principal",
        "probe",
        "result",
        "checked_at",
        "details",
    }
    confinement = _jsonl_file(tmp_path / "confinement.jsonl", [record])
    proc = _run(
        paths,
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(_layer1_file(tmp_path)),
            "--confinement-evidence",
            str(confinement),
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    assert proc.returncode == 0
    assert "unattended=ready" in proc.stdout


@pytest.mark.parametrize("harness", ("claude", "omp"))
def test_shared_evidence_file_with_all_three_harnesses_validates_the_active_one(
    tmp_path, harness
):
    """Grok claim (CX16 fix-forward item 3, UNVERIFIED): appending
    claude/omp records to the shared confinement-evidence file could brick
    unattended launch if the consumer iterated records unfiltered. Settled
    here: a file carrying one fresh denied record per harness (some with
    layer2) validates independently per --harness. `codex` is excluded from
    this parametrize because managed_hook_prereq.py structurally refuses
    `--harness codex` before ever reaching the confinement gate
    (`_prerequisite_failures`: `harness not in ("claude", "omp")` raises
    `managed_hook_harness_unparseable`) — unrelated to this row, and proven
    separately in codex_builder_launcher.py's own test file, which does
    accept `--harness codex`.
    """
    paths = _elected_fixture(tmp_path / "gate")
    confinement = _jsonl_file(
        tmp_path / "confinement.jsonl",
        [
            _confinement_record(
                harness="codex", layer2="Seatbelt (native, -s workspace-write)"
            ),
            _confinement_record(
                harness="claude", layer2="sandbox-runtime (native; CONFIRMED ON)"
            ),
            _confinement_record(harness="omp", layer2="GAP"),
        ],
    )
    running_argv = None
    if harness == "omp":
        running_argv = [
            "omp",
            "--hook",
            str(paths[1].with_name("destructive-command-guard.omp-hook.mjs")),
        ]
    proc = _run(
        paths,
        harness=harness,
        running_argv=running_argv,
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(_layer1_file(tmp_path)),
            "--confinement-evidence",
            str(confinement),
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    assert proc.returncode == 0
    assert "unattended=ready" in proc.stdout


def test_shared_evidence_file_other_harness_wrote_does_not_brick_active_harness(
    tmp_path,
):
    """The other half of the Grok claim: a non-denied record for a
    DIFFERENT harness sharing the file must not refuse the harness under
    test."""
    paths = _elected_fixture(tmp_path / "gate")
    confinement = _jsonl_file(
        tmp_path / "confinement.jsonl",
        [
            _confinement_record(harness="codex", result="wrote"),
            _confinement_record(harness="claude", result="denied"),
        ],
    )
    proc = _run(
        paths,
        harness="claude",
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(_layer1_file(tmp_path)),
            "--confinement-evidence",
            str(confinement),
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    assert proc.returncode == 0
    assert "unattended=ready" in proc.stdout


def test_caller_confinement_declarations_are_ignored(tmp_path):
    layer1 = _layer1_file(tmp_path)
    proc = _run(
        _elected_fixture(tmp_path / "gate"),
        running_argv=["claude", "--confined"],
        extra_args=(
            "--unattended",
            "--confined",
            "--layer1-evidence",
            str(layer1),
            "--now",
            READINESS_NOW,
        ),
        env_extra={"CLAUDE_CONFINED": "1", "CONFINEMENT_EVIDENCE": "denied"},
    )
    _assert_refused(proc, "confinement_evidence_absent")


@pytest.mark.parametrize("payload", ("{", "NaN", '{"hooks": NaN}'))
def test_settings_must_be_strict_json(tmp_path, payload):
    paths = _fixture(tmp_path)
    paths[2].write_text(payload)
    _assert_refused(_run(paths), "managed_hook_settings_unparseable")


def test_absent_settings_refuses_with_named_reason(tmp_path):
    source, target, _ = _fixture(tmp_path)
    _assert_refused(_run((source, target, tmp_path / "missing.json")), "managed_hook_settings_absent")


def test_omp_omitted_argv_explains_argv_derived_refusal(tmp_path):
    paths = _fixture(tmp_path)
    adapter = paths[1].with_name("destructive-command-guard.omp-hook.mjs")
    proc = _run(paths, harness="omp")
    assert proc.returncode == 2
    assert proc.stdout == (
        "prereq_state: installed=y elected=n attended_override=none "
        "unattended=refused:managed_hook_omp_adapter_absent\n"
    )
    assert proc.stderr == (
        "refuse_builder_spawn: managed_hook_omp_adapter_absent\n"
        "managed_hook_omp_adapter_absent_detail: "
        "verdict derived from supplied OMP argv; argv supplied: no; "
        f"expected: --hook {adapter}; response: dispatch through "
        "the managed lane dispatcher, which composes the flag automatically; "
        "attended override: never\n"
    )


def test_omp_supplied_argv_explanation_reports_presence(tmp_path):
    paths = _fixture(tmp_path)
    adapter = paths[1].with_name("destructive-command-guard.omp-hook.mjs")
    proc = _run(paths, harness="omp", running_argv=["omp"])
    assert proc.returncode == 2
    assert proc.stderr.endswith(
        "managed_hook_omp_adapter_absent_detail: "
        "verdict derived from supplied OMP argv; argv supplied: yes; "
        f"expected: --hook {adapter}; response: dispatch through "
        "the managed lane dispatcher, which composes the flag automatically; "
        "attended override: never\n"
    )


def test_omp_supplied_canonical_adapter_prints_ready(tmp_path):
    paths = _fixture(tmp_path)
    adapter = paths[1].with_name("destructive-command-guard.omp-hook.mjs")
    proc = _run(
        paths,
        harness="omp",
        running_argv=["omp", "--hook", adapter.as_posix()],
    )
    assert proc.returncode == 0
    assert proc.stdout.endswith("managed_hook_guard: omp-hook\nmanaged_hook_ready\n")
    assert proc.stderr == ""


@pytest.mark.parametrize(
    "argv",
    (
        ["omp", "--hook", "CANONICAL"],
        ["omp", "-p", "--model", "m", "--hook", "CANONICAL", "brief text"],
    ),
)
def test_omp_accepts_only_canonical_adapter_as_real_hook_value(tmp_path, argv):
    paths = _fixture(tmp_path)
    adapter = paths[1].with_name("destructive-command-guard.omp-hook.mjs")
    proc = _run(paths, harness="omp", running_argv=[adapter.as_posix() if value == "CANONICAL" else value.replace("CANONICAL", adapter.as_posix()) for value in argv])
    assert proc.returncode == 0


@pytest.mark.parametrize(
    "argv",
    (
        ["omp", "--hook", "/inert/git-guard.mjs", "--hook", "CANONICAL"],
        ["omp", "--hook", "CANONICAL", "--hook", "/inert/git-guard.mjs"],
        ["omp", "--hook", "CANONICAL", "--", "--hook"],
    ),
)
def test_omp_accepts_valid_multiple_hooks_and_stops_option_scan_at_delimiter(tmp_path, argv):
    paths = _fixture(tmp_path)
    adapter = paths[1].with_name("destructive-command-guard.omp-hook.mjs").as_posix()
    expanded = [value.replace("CANONICAL", adapter) for value in argv]
    assert _run(paths, harness="omp", running_argv=expanded).returncode == 0


@pytest.mark.parametrize(
    ("argv", "reason"),
    (
        (["omp", "prompt mentions CANONICAL"], "managed_hook_omp_adapter_absent"),
        (["omp", "--hook", "/unrelated/destructive-command-guard.omp-hook.mjs"], "managed_hook_omp_adapter_absent"),
        (["omp", "--hook", "CANONICAL.suffix"], "managed_hook_omp_adapter_absent"),
        (["omp", "--hook", "prefix-CANONICAL"], "managed_hook_omp_adapter_absent"),
        (["omp", "--", "--hook", "CANONICAL"], "managed_hook_omp_adapter_absent"),
        (["omp", "--hook"], "managed_hook_omp_argv_unparseable"),
        (["omp", "--hook", "--other"], "managed_hook_omp_argv_unparseable"),
        (["omp", "--hook="], "managed_hook_omp_argv_unparseable"),
        (["omp", "--hook==CANONICAL"], "managed_hook_omp_argv_unparseable"),
        # The flag is a whole token followed by the path; no prefix form counts.
        (["omp", "--hook=CANONICAL"], "managed_hook_omp_argv_unparseable"),
        (["omp", "--hookx", "CANONICAL"], "managed_hook_omp_adapter_absent"),
        (["omp", "--hoo", "CANONICAL"], "managed_hook_omp_adapter_absent"),
        (["omp", "-", "CANONICAL"], "managed_hook_omp_adapter_absent"),
        (["CANONICAL", "--other"], "managed_hook_omp_adapter_absent"),
    ),
)
def test_omp_rejects_lookalike_terminated_and_malformed_hook_options(tmp_path, argv, reason):
    paths = _fixture(tmp_path)
    adapter = paths[1].with_name("destructive-command-guard.omp-hook.mjs").as_posix()
    expanded = [value.replace("CANONICAL", adapter) for value in argv]
    _assert_refused(_run(paths, harness="omp", running_argv=expanded), reason)


@pytest.mark.parametrize(
    "argv",
    (
        ["omp", "--hook", "CANONICAL", "--hook"],
        ["omp", "--hook=CANONICAL", "--hook="],
        ["omp", "--hook", "CANONICAL", "--hook", "--other"],
        ["omp", "--hook==broken", "--hook", "CANONICAL"],
        ["omp", "--hook", "--other", "--hook=CANONICAL"],
        ["omp", "--hook=", "--hook", "CANONICAL"],
    ),
)
def test_omp_rejects_malformed_repeated_hook_before_or_after_canonical(tmp_path, argv):
    paths = _fixture(tmp_path)
    adapter = paths[1].with_name("destructive-command-guard.omp-hook.mjs").as_posix()
    expanded = [value.replace("CANONICAL", adapter) for value in argv]
    _assert_refused(
        _run(paths, harness="omp", running_argv=expanded),
        "managed_hook_omp_argv_unparseable",
    )


@pytest.mark.parametrize("argv", ("{", "null", "{}", '"text"', "[1]"))
def test_omp_rejects_unparseable_or_wrong_shape_argv(tmp_path, argv):
    _assert_refused(
        _run(_fixture(tmp_path), harness="omp", running_argv=argv),
        "managed_hook_omp_argv_unparseable",
    )


def test_missing_argv_option_value_has_stable_refusal(tmp_path):
    source, target, config = _fixture(tmp_path)
    environment = os.environ.copy()
    environment["HOME"] = str(target.parents[2])
    proc = subprocess.run(
        [
            sys.executable,
            str(RUN_SCRIPT),
            "--source",
            str(source),
            "--applied",
            str(target),
            "--settings",
            str(config),
            "--harness",
            "omp",
            "--running-argv-json",
        ],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=10,
        env=environment,
    )
    _assert_refused(proc, "managed_hook_omp_argv_unparseable")


@pytest.mark.parametrize("harness", ("codex", ""))
def test_invalid_or_empty_harness_has_stable_refusal(tmp_path, harness):
    _assert_refused(
        _run(_fixture(tmp_path), harness=harness),
        "managed_hook_harness_unparseable",
    )


def test_omitted_harness_prints_usage(tmp_path):
    paths = (tmp_path / "missing-source", tmp_path / "missing-hook", tmp_path / "missing-settings")
    proc = _run(paths, include_harness=False)
    assert proc.returncode == 2
    assert proc.stderr == "usage: managed_hook_prereq.py --harness {claude,omp} [options]\n"
    assert proc.stdout == ""


def test_omitted_harness_reads_only_distribution_verification(monkeypatch, capsys, verified_policy):
    policy_module, _runner, _pin = verified_policy
    read = policy_module._read_regular
    observed = []

    def verification_read(path, prefix, **kwargs):
        observed.append(prefix)
        assert prefix in {"managed_hook_policy_checker", "managed_hook_policy"}
        return read(path, prefix, **kwargs)

    monkeypatch.setattr(policy_module, "_read_regular", verification_read)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    assert MODULE.main() == 2
    assert observed == ["managed_hook_policy_checker", "managed_hook_policy"]
    captured = capsys.readouterr()
    assert captured.err == "usage: managed_hook_prereq.py --harness {claude,omp} [options]\n"
    assert captured.out == ""


def test_nonzero_gate_prevents_stub_builder_launch(tmp_path):
    paths = _fixture(tmp_path, applied=None)
    marker = tmp_path / "builder-launched"
    gate = _run(paths)
    if gate.returncode == 0:
        marker.write_text("launched")
    _assert_refused(gate, "managed_hook_absent")
    assert not marker.exists()


TOKEN = "0123456789abcdef"
NOW = "2026-09-13T12:00:00Z"
EXPIRES = "2026-09-13T23:00:00Z"


def _stamp(
    *,
    token=TOKEN,
    sitting="7",
    director="fixture-director",
    rows="CW1",
    covers="managed_hook_source_absent",
    expires=EXPIRES,
):
    return (
        f"attended-override: token={token} sitting=#{sitting} director={director} "
        f"rows={rows} covers={covers} expires={expires}"
    )


def _git_sot(tmp_path: Path, committed_lines: list[str], working_lines=None) -> Path:
    repo = tmp_path / "sot-repo"
    sot = repo / "roadmaps" / "wave-current.md"
    sot.parent.mkdir(parents=True)
    sot.write_text("\n".join(committed_lines) + "\n")
    git_home = tmp_path / "git-home"
    git_home.mkdir()
    environment = os.environ.copy()
    environment["HOME"] = str(git_home)
    for command in (
        ["git", "init", str(repo)],
        ["git", "-C", str(repo), "add", "roadmaps/wave-current.md"],
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=CW1 Fixture",
            "-c",
            "user.email=cw1@example.invalid",
            "commit",
            "-m",
            "fixture",
        ],
    ):
        subprocess.run(command, check=True, capture_output=True, env=environment)
    if working_lines is not None:
        sot.write_text("\n".join(working_lines) + "\n")
    return sot


def _override_args(sot: Path, *, token=TOKEN, row="CW1", process_rows=None, now=NOW):
    if process_rows is None:
        process_rows = [
            {"pid": os.getpid(), "ppid": 1, "tty": "ttys001", "command": "claude"}
        ]
    return [
        "--attended-override",
        token,
        "--row",
        row,
        "--sot",
        str(sot),
        "--sot-root",
        str(sot.parents[1]),
        "--process-table-json",
        json.dumps(process_rows),
        "--now",
        now,
    ]


def test_unattended_mode_never_consumes_attended_override(tmp_path):
    line = _stamp()
    sot = _git_sot(tmp_path, [line])
    proc = _run_override(
        _fixture(tmp_path / "gate", source=None),
        ["--unattended", *_override_args(sot)],
    )
    _assert_refused(proc, "managed_hook_source_absent")


def test_working_tree_only_token_is_unstamped(tmp_path):
    line = _stamp()
    sot = _git_sot(tmp_path, ["# Wave"], ["# Wave", line])
    proc = _run_override(_fixture(tmp_path / "gate", source=None), _override_args(sot))
    _assert_refused(proc, "attended_override_unstamped")


def test_duplicate_token_with_different_stamped_field_is_forged(tmp_path):
    sot = _git_sot(tmp_path, [_stamp(), _stamp(director="changed-director")])
    proc = _run_override(_fixture(tmp_path / "gate", source=None), _override_args(sot))
    _assert_refused(proc, "attended_override_forged")


def test_unknown_token_is_refused(tmp_path):
    sot = _git_sot(tmp_path, ["# Wave"])
    proc = _run_override(_fixture(tmp_path / "gate", source=None), _override_args(sot))
    _assert_refused(proc, "attended_override_unknown_token")


@pytest.mark.parametrize(
    ("expires", "reason"),
    (
        ("2026-09-13T12:00:00Z", "attended_override_expired"),
        ("2026-09-14T12:00:01Z", "attended_override_expiry_too_long"),
    ),
)
def test_override_freshness_is_bounded(tmp_path, expires, reason):
    sot = _git_sot(tmp_path, [_stamp(expires=expires)])
    proc = _run_override(_fixture(tmp_path / "gate", source=None), _override_args(sot))
    _assert_refused(proc, reason)


def test_override_row_must_match_stamp(tmp_path):
    sot = _git_sot(tmp_path, [_stamp(rows="CW2")])
    proc = _run_override(_fixture(tmp_path / "gate", source=None), _override_args(sot))
    _assert_refused(proc, "attended_override_row_mismatch")


@pytest.mark.parametrize(
    ("tty", "command"),
    (("??", "claude"), ("-", "claude"), ("ttys001", "claude -p prompt")),
)
def test_override_refuses_headless_harness(tmp_path, tty, command):
    sot = _git_sot(tmp_path, [_stamp()])
    processes = [{"pid": os.getpid(), "ppid": 1, "tty": tty, "command": command}]
    proc = _run_override(
        _fixture(tmp_path / "gate", source=None),
        _override_args(sot, process_rows=processes),
    )
    _assert_refused(proc, "attended_override_headless")


def test_override_requires_harness_ancestor(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    processes = [{"pid": os.getpid(), "ppid": 1, "tty": "ttys001", "command": "python pytest"}]
    proc = _run_override(
        _fixture(tmp_path / "gate", source=None),
        _override_args(sot, process_rows=processes),
    )
    _assert_refused(proc, "attended_override_no_harness_ancestor")


@pytest.mark.parametrize(
    "processes",
    (
        [
            {"pid": os.getpid(), "ppid": 1, "tty": "ttys001", "command": "claude"},
            {"pid": os.getpid(), "ppid": 1, "tty": "-", "command": "claude"},
        ],
        [{"pid": True, "ppid": 1, "tty": "ttys001", "command": "claude"}],
        [
            {"pid": os.getpid(), "ppid": 1234, "tty": "ttys001", "command": "claude"},
            {"pid": 1234, "ppid": os.getpid(), "tty": "ttys001", "command": "python"},
        ],
    ),
)
def test_override_refuses_ambiguous_process_tables(tmp_path, processes):
    sot = _git_sot(tmp_path, [_stamp()])
    proc = _run_override(
        _fixture(tmp_path / "gate", source=None),
        _override_args(sot, process_rows=processes),
    )
    _assert_refused(proc, "attended_override_process_table_ambiguous")


def test_override_cannot_name_forbidden_cover(tmp_path):
    sot = _git_sot(tmp_path, [_stamp(covers="managed_hook_source_absent,managed_hook_drift")])
    proc = _run_override(_fixture(tmp_path / "gate", source=None), _override_args(sot))
    _assert_refused(proc, "attended_override_covers_forbidden")


def test_override_reason_must_match_live_refusal(tmp_path):
    sot = _git_sot(tmp_path, [_stamp(covers="managed_hook_absent")])
    proc = _run_override(_fixture(tmp_path / "gate", source=None), _override_args(sot))
    _assert_refused(proc, "attended_override_reason_mismatch")


def test_override_revalidates_applied_symlink_after_source_absence(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    paths = _fixture(tmp_path / "gate", source=None, applied=None)
    real = tmp_path / "applied-hook"
    real.write_bytes(HOOK)
    paths[1].symlink_to(real)
    proc = _run_override(paths, _override_args(sot))
    _assert_refused(proc, "managed_hook_symlink")


def test_override_revalidates_applied_executable_bit_after_source_absence(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    paths = _fixture(tmp_path / "gate", source=None)
    paths[1].chmod(0o644)
    proc = _run_override(paths, _override_args(sot))
    _assert_refused(proc, "managed_hook_not_executable")


def test_override_revalidates_settings_parse_after_source_absence(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    paths = _fixture(tmp_path / "gate", source=None)
    paths[2].write_text("{")
    proc = _run_override(paths, _override_args(sot))
    _assert_refused(proc, "managed_hook_settings_unparseable")


def test_override_consumes_only_when_token_covers_every_live_failure(tmp_path):
    covers = "managed_hook_source_absent,managed_hook_absent,managed_hook_unwired"
    line = _stamp(covers=covers)
    sot = _git_sot(tmp_path, [line])
    paths = _fixture(tmp_path / "gate", source=None, applied=None, settings={})
    proc = _run_override(paths, _override_args(sot))
    assert proc.returncode == 0
    assert proc.stderr == ""
    assert proc.stdout == (
        "prereq_state: installed=n elected=n attended_override=consumed "
        "unattended=refused:managed_hook_source_absent\n"
        f"{line}\n"
        "attended_override_consumed: token=0123456789abcdef sitting=#7 "
        "director=fixture-director row=CW1 "
        "reason=managed_hook_source_absent,managed_hook_absent,managed_hook_unwired "
        "expires=2026-09-13T23:00:00Z\n"
    )


def test_override_refuses_when_another_allowlisted_failure_is_not_covered(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    proc = _run_override(
        _fixture(tmp_path / "gate", source=None, applied=None),
        _override_args(sot),
    )
    _assert_refused(proc, "attended_override_reason_mismatch")


def test_override_revalidates_omp_adapter_after_source_absence(tmp_path):
    # The second-family path reads no source file; the live reason is the
    # argv's, which the stamp does not cover.
    sot = _git_sot(tmp_path, [_stamp()])
    proc = _run_override(
        _fixture(tmp_path / "gate", source=None),
        _override_args(sot),
        harness="omp",
        running_argv=["omp"],
    )
    _assert_refused(proc, "attended_override_reason_mismatch")


def test_tamper_reasons_are_never_replaced_or_consumed(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    args = _override_args(sot)
    drift = _run_override(_fixture(tmp_path / "drift", applied=b"drift\n"), args)
    _assert_refused(drift, "managed_hook_drift")

    paths = _fixture(tmp_path / "symlink", source=None)
    real = tmp_path / "symlink" / "real-source"
    real.write_bytes(HOOK)
    paths[0].symlink_to(real)
    symlink = _run_override(paths, args)
    _assert_refused(symlink, "managed_hook_source_symlink")


def test_token_is_ignored_when_normal_check_passes(tmp_path):
    proc = _run_override(
        _fixture(tmp_path / "gate"),
        ["--attended-override", "malformed", "--row", "not-a-row"],
    )
    assert proc.returncode == 0
    assert proc.stdout == (
        "prereq_state: installed=y elected=n attended_override=none "
        "unattended=refused:managed_hook_wiring_unelected\n"
        "managed_hook_ready\n"
    )
    assert "consumed" not in proc.stdout
    assert proc.stderr == ""


@pytest.mark.parametrize(
    "extra_args",
    (["--attended-override", TOKEN], ["--row", "CW1"]),
)
def test_override_options_must_be_complete(tmp_path, extra_args):
    proc = _run_override(_fixture(tmp_path, source=None), extra_args)
    _assert_refused(proc, "attended_override_incomplete")


def test_default_override_source_names_an_absent_root(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_ROOT", raising=False)
    proc = _run_override(
        _fixture(tmp_path, source=None),
        ["--attended-override", TOKEN, "--row", "CW1"],
    )
    _assert_refused(proc, "no root configured")


def test_default_override_source_reads_harness_root_env(tmp_path):
    line = _stamp()
    sot = _git_sot(tmp_path / "configured-root", ["# Wave", line])
    paths = _fixture(tmp_path / "gate", source=None)
    args = _override_args(sot)
    for option in ("--sot-root", "--sot"):
        index = args.index(option)
        del args[index : index + 2]
    proc = _run_override(
        paths, args, env_extra={"HARNESS_ROOT": str(sot.parents[1])}
    )
    assert proc.returncode == 0, proc.stderr
    assert "attended_override=consumed" in proc.stdout



def test_attended_override_default_matches_tracked_layout(tmp_path):
    # Tracked layout, built in the fixture: the stamp is committed at
    # roadmaps/wave-current.md under the root. --sot and --sot-root stay absent.
    line = _stamp()
    sot = _git_sot(tmp_path / "tracked-layout", ["# Wave", line])
    root = sot.parents[1]
    assert sot.relative_to(root) == Path("roadmaps") / "wave-current.md"
    paths = _fixture(tmp_path / "gate", source=None)
    args = _override_args(sot)
    for option in ("--sot-root", "--sot"):
        index = args.index(option)
        del args[index : index + 2]
    proc = _run_override(paths, args, env_extra={"HARNESS_ROOT": str(root)})
    assert proc.returncode == 0, proc.stderr
    assert "attended_override=consumed" in proc.stdout


def test_relative_harness_root_env_is_refused(tmp_path):
    proc = _run_override(
        _fixture(tmp_path, source=None),
        ["--attended-override", TOKEN, "--row", "CW1"],
        env_extra={"HARNESS_ROOT": "relative/root"},
    )
    _assert_refused(proc, "no root configured")


def test_orchestrate_config_root_no_longer_resolves(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_ROOT", raising=False)
    line = _stamp()
    sot = _git_sot(tmp_path / "configured-root", ["# Wave", line])
    paths = _fixture(tmp_path / "gate", source=None)
    home = paths[1].parents[2]
    override = home / ".claude" / "skill-config" / "orchestrate.json"
    override.parent.mkdir(parents=True, exist_ok=True)
    override.write_text(
        json.dumps({"harness_root": {"root": str(sot.parents[1])}}),
        encoding="utf-8",
    )
    proc = _run_override(
        paths,
        ["--attended-override", TOKEN, "--row", "CW1"],
    )
    _assert_refused(proc, "no root configured")


def test_prereq_names_no_loop_part_file():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    forbidden = (
        "harness_root",
        "sot_events",
        "shadow_read",
        "config.json",
        "overrides",
    )
    docstring = None
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        docstring = tree.body[0].value
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            texts = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            texts = [node.module or ""]
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node is not docstring
        ):
            texts = [node.value]
        else:
            continue
        for text in texts:
            for name in forbidden:
                assert name not in text, text


def test_attended_override_ignores_an_event_log_folder(tmp_path):
    line = _stamp()
    sot = _git_sot(tmp_path, ["# Wave", line])
    paths = _fixture(tmp_path / "gate", source=None)
    args = _override_args(sot)
    clean = _run_override(paths, args)
    junk = sot.parents[1] / "ledger" / "events" / "v1" / "2026" / "09"
    junk.mkdir(parents=True)
    (junk / "not-an-event.json").write_text("{not json", encoding="utf-8")
    logged = _run_override(paths, args)
    assert logged.returncode == 0, logged.stderr
    assert "attended_override=consumed" in logged.stdout
    assert logged.stdout == clean.stdout


def test_malformed_override_refuses(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    args = _override_args(sot, token="ABC")
    proc = _run_override(_fixture(tmp_path / "gate", source=None), args)
    _assert_refused(proc, "attended_override_malformed")

    wrong_order = (
        f"attended-override: token={TOKEN} director=fixture-director sitting=#7 "
        "rows=CW1 covers=managed_hook_source_absent expires=2026-09-13T23:00:00Z"
    )
    malformed_sot = _git_sot(tmp_path / "wrong-order", [wrong_order])
    proc = _run_override(
        _fixture(tmp_path / "wrong-order-gate", source=None),
        _override_args(malformed_sot),
    )
    _assert_refused(proc, "attended_override_malformed")


@pytest.mark.parametrize(
    "option",
    ("--attended-override", "--row", "--sot", "--sot-root", "--process-table-json", "--now"),
)
def test_missing_attended_override_option_values_have_stable_refusal(tmp_path, option):
    sot = _git_sot(tmp_path, [_stamp()])
    args = _override_args(sot)
    del args[args.index(option) + 1]
    proc = _run_override(_fixture(tmp_path / "gate", source=None), args)
    _assert_refused(proc, "attended_override_malformed")


def test_nested_sot_repository_cannot_supply_override_stamp(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    environment = os.environ.copy()
    environment["HOME"] = str(tmp_path / "nested-git-home")
    Path(environment["HOME"]).mkdir()
    for command in (
        ["git", "init", str(sot.parent)],
        ["git", "-C", str(sot.parent), "add", sot.name],
        [
            "git",
            "-C",
            str(sot.parent),
            "-c",
            "user.name=CW1 Nested Fixture",
            "-c",
            "user.email=cw1-nested@example.invalid",
            "commit",
            "-m",
            "forged fixture",
        ],
    ):
        subprocess.run(command, check=True, capture_output=True, env=environment)
    proc = _run_override(_fixture(tmp_path / "gate", source=None), _override_args(sot))
    _assert_refused(proc, "attended_override_sot_repo_ambiguous")


def test_nested_git_pointer_file_makes_sot_repository_ambiguous(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    (sot.parent / ".git").write_text("gitdir: ../.git/modules/roadmaps\n")
    proc = _run_override(_fixture(tmp_path / "gate", source=None), _override_args(sot))
    _assert_refused(proc, "attended_override_sot_repo_ambiguous")


def test_sot_root_must_be_repository_toplevel(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    args = _override_args(sot)
    args[args.index("--sot-root") + 1] = str(sot.parent)
    proc = _run_override(_fixture(tmp_path / "gate", source=None), args)
    _assert_refused(proc, "attended_override_sot_repo_mismatch")


def test_sot_symlink_outside_trusted_root_is_refused(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    outside = tmp_path / "outside-wave.md"
    outside.write_text(_stamp() + "\n")
    sot.unlink()
    sot.symlink_to(outside)
    proc = _run_override(_fixture(tmp_path / "gate", source=None), _override_args(sot))
    _assert_refused(proc, "attended_override_sot_outside_root")


@pytest.mark.parametrize(
    ("command", "tty"),
    (
        ("claude -p don't", "?"),
        ('claude "x -p y"', "ttys001"),
        ("claude --output-format=json", "ttys001"),
    ),
)
def test_nearest_headless_harness_stops_ancestor_walk(tmp_path, command, tty):
    sot = _git_sot(tmp_path, [_stamp()])
    processes = [
        {"pid": os.getpid(), "ppid": 4242, "tty": tty, "command": command},
        {"pid": 4242, "ppid": 1, "tty": "ttys001", "command": "claude"},
    ]
    proc = _run_override(
        _fixture(tmp_path / "gate", source=None),
        _override_args(sot, process_rows=processes),
    )
    _assert_refused(proc, "attended_override_headless")


@pytest.mark.parametrize(
    "command",
    [
        "/Applications/Claude Code/claude -p prompt",
        "/Volumes/My Tools/omp --model x/y -p",
        "/opt/some dir/claude",
        "env FOO=1 claude -p prompt",
        "/usr/bin/caffeinate -i omp --model x/y",
    ],
)
def test_harness_path_with_spaces_never_walks_past_to_older_ancestor(tmp_path, command):
    """codex r3 HIGH: whitespace in the executable path makes tokens[0] a
    non-harness fragment; the walk must refuse as ambiguous, never continue
    to the older interactive `claude` and consume the override."""
    sot = _git_sot(tmp_path, [_stamp()])
    processes = [
        {"pid": os.getpid(), "ppid": 4242, "tty": "?", "command": command},
        {"pid": 4242, "ppid": 1, "tty": "ttys001", "command": "claude"},
    ]
    proc = _run_override(
        _fixture(tmp_path / "gate", source=None),
        _override_args(sot, process_rows=processes),
    )
    _assert_refused(proc, "attended_override_process_table_ambiguous")


def test_bare_harness_argument_on_shell_row_is_not_a_hidden_harness(tmp_path):
    """The live seat's own shell row is `zsh -c "… --harness claude …"`; a
    bare `claude` argument is not a path fragment and must not make the
    walk ambiguous — the interactive harness above it is the nearest."""
    sot = _git_sot(tmp_path, [_stamp()])
    processes = [
        {
            "pid": os.getpid(),
            "ppid": 4242,
            "tty": "??",
            "command": "/bin/zsh -c python3 managed_hook_prereq.py --harness claude --row CW1",
        },
        {"pid": 4242, "ppid": 1, "tty": "ttys001", "command": "/Us" + "ers/x/.local/bin/claude"},
    ]
    proc = _run_override(
        _fixture(tmp_path / "gate", source=None),
        _override_args(sot, process_rows=processes),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "attended_override_consumed:" in proc.stdout


def test_empty_ancestor_command_is_process_table_ambiguity(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    processes = [
        {"pid": os.getpid(), "ppid": 4242, "tty": "ttys001", "command": "  \t  "},
        {"pid": 4242, "ppid": 1, "tty": "ttys001", "command": "claude"},
    ]
    proc = _run_override(
        _fixture(tmp_path / "gate", source=None),
        _override_args(sot, process_rows=processes),
    )
    _assert_refused(proc, "attended_override_process_table_ambiguous")


def test_non_harness_path_containing_claude_walks_to_real_harness(tmp_path):
    sot = _git_sot(tmp_path, [_stamp()])
    processes = [
        {
            "pid": os.getpid(),
            "ppid": 4242,
            "tty": "?",
            "command": "/Us" + "ers/claude-fan/bin/tool",
        },
        {"pid": 4242, "ppid": 1, "tty": "ttys001", "command": "claude"},
    ]
    proc = _run_override(
        _fixture(tmp_path / "gate", source=None),
        _override_args(sot, process_rows=processes),
    )
    assert proc.returncode == 0
    assert proc.stderr == ""
    assert "attended_override_consumed:" in proc.stdout


# --- rails plugin destructive guard -----------------------------------------
#
# Since the harness-core cut-over, Claude Code runs the rails plugin's
# destructive guard, registered by the plugin's hooks.json rather than by
# settings.json. For --harness claude the check passes when either the private
# guard passes or the rails guard is enabled, installed, a regular non-symlink
# file and wired as a PreToolUse Bash hook.

RAILS_KEY = "rails@harness-core"
RAILS_INTERPRETER_HOOK = {
    "type": "command",
    "command": "/usr/bin/env",
    "args": [
        "-u",
        "BASH_ENV",
        "-u",
        "ENV",
        "/bin/bash",
        "--noprofile",
        "--norc",
        "-p",
        "${CLAUDE_PLUGIN_ROOT}/hooks/destructive-command-guard.sh",
    ],
    "timeout": 10,
    "onFailure": "block",
    "statusMessage": "Checking destructive command guardrails...",
}
RAILS_DIRECT_HOOK = {
    "type": "command",
    "command": "${CLAUDE_PLUGIN_ROOT}/hooks/destructive-command-guard.sh",
    "onFailure": "block",
}
RAILS_OTHER_HOOK = {
    "type": "command",
    "command": "/usr/bin/env",
    "args": ["/bin/bash", "-p", "${CLAUDE_PLUGIN_ROOT}/hooks/git-guard.sh", "--force-push", "ask"],
}


def _rails_hooks(*hooks, matcher="Bash", event="PreToolUse"):
    return {"hooks": {event: [{"matcher": matcher, "hooks": list(hooks)}]}}


def _rails_fixture(
    tmp_path: Path,
    *,
    enabled: object = None,
    private: str = "unwired",
    registry: object = "default",
    install_path: str | None = None,
    hooks_config: object = "default",
    guard: bytes | None = HOOK,
    guard_mode: int = 0o644,
    user_extra: dict | None = None,
    project: object = None,
    local: object = None,
):
    """Fixture HOME with the rails plugin installed (the shape of a real installation).

    ``private`` is ``unwired`` (private guard files present, settings does not
    wire them), ``absent`` (no private guard files at all) or ``wired`` (the
    private guard passes on its own). The guard defaults to 0644, as the plugin
    cache installs it; the interpreter wiring runs it through /bin/bash.
    ``user_extra`` adds top-level keys to user settings; ``project`` and
    ``local`` (an object, or raw text) are written to the fixture root's
    ``.claude/settings.json`` and ``.claude/settings.local.json``, the folder
    ``_run`` passes as ``--project-dir``.
    """
    for name, content in (("settings.json", project), ("settings.local.json", local)):
        if content is not None:
            (tmp_path / ".claude").mkdir(parents=True, exist_ok=True)
            text = content if isinstance(content, str) else json.dumps(content)
            (tmp_path / ".claude" / name).write_text(text)
    home = tmp_path / "home"
    install = home / ".claude" / "plugins" / "cache" / "harness-core" / "rails" / "0.1.1"
    (install / "hooks").mkdir(parents=True)
    if guard is not None:
        guard_path = install / "hooks" / "destructive-command-guard.sh"
        guard_path.write_bytes(guard)
        guard_path.chmod(guard_mode)
    if hooks_config == "default":
        hooks_config = _rails_hooks(RAILS_INTERPRETER_HOOK, RAILS_OTHER_HOOK)
    if hooks_config is not None:
        hooks_text = hooks_config if isinstance(hooks_config, str) else json.dumps(hooks_config)
        (install / "hooks" / "hooks.json").write_text(hooks_text)
    if registry == "default":
        registry = {
            "version": 2,
            "plugins": {
                RAILS_KEY: [
                    {
                        "scope": "user",
                        "installPath": install_path if install_path is not None else str(install),
                        "version": "0.1.1",
                    }
                ]
            },
        }
    if registry is not None:
        registry_text = registry if isinstance(registry, str) else json.dumps(registry)
        (home / ".claude" / "plugins" / "installed_plugins.json").write_text(registry_text)

    if enabled is None:
        enabled = {RAILS_KEY: True, "sdlc@harness-core": True}
    if private == "absent":
        paths = _fixture(tmp_path, source=None, applied=None, settings={})
    else:
        paths = _fixture(tmp_path, settings={})
    settings: dict[str, object] = {}
    if private == "wired":
        settings = {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": str(paths[1])}]}
                ]
            }
        }
    if enabled is not _OMIT:
        settings["enabledPlugins"] = enabled
    if user_extra:
        settings.update(user_extra)
    paths[2].write_text(json.dumps(settings))
    return paths, install


_OMIT = object()

RAILS_READY_STDOUT = (
    "prereq_state: installed=y elected=n attended_override=none "
    "unattended=refused:managed_hook_wiring_unelected\n"
    f"managed_hook_guard: {RAILS_KEY}\n"
    "managed_hook_ready\n"
)


@pytest.mark.parametrize("private", ("unwired", "absent"))
def test_rails_installed_enabled_and_wired_proceeds_and_names_the_guard(tmp_path, private):
    paths, _install = _rails_fixture(tmp_path, private=private)
    proc = _run(paths)
    assert proc.stderr == ""
    assert proc.returncode == 0
    assert proc.stdout == RAILS_READY_STDOUT


def test_rails_direct_wiring_with_executable_guard_proceeds(tmp_path):
    paths, _install = _rails_fixture(
        tmp_path, hooks_config=_rails_hooks(RAILS_DIRECT_HOOK), guard_mode=0o755
    )
    proc = _run(paths)
    assert proc.returncode == 0
    assert proc.stdout == RAILS_READY_STDOUT


def test_rails_direct_wiring_requires_executable_guard(tmp_path):
    paths, _install = _rails_fixture(
        tmp_path, hooks_config=_rails_hooks(RAILS_DIRECT_HOOK), guard_mode=0o644
    )
    _assert_refused(_run(paths), "managed_hook_rails_guard_not_executable")


def test_private_guard_pass_is_unchanged_and_names_no_guard(tmp_path):
    # Rails enabled but not installed must not disturb a passing private guard.
    paths, _install = _rails_fixture(tmp_path, private="wired", registry=None)
    proc = _run(paths)
    assert proc.returncode == 0
    assert proc.stderr == ""
    assert proc.stdout == (
        "prereq_state: installed=y elected=n attended_override=none "
        "unattended=refused:managed_hook_wiring_unelected\n"
        "managed_hook_ready\n"
    )


@pytest.mark.parametrize(
    "enabled",
    (
        {RAILS_KEY: False},
        {"sdlc@harness-core": True},
        {},
        _OMIT,
    ),
    ids=("disabled", "other-plugin-only", "empty", "no-enabledPlugins"),
)
def test_rails_not_enabled_leaves_the_private_refusal(tmp_path, enabled):
    paths, _install = _rails_fixture(tmp_path, enabled=enabled)
    _assert_refused(_run(paths), "managed_hook_unwired")


def test_neither_guard_refuses_unwired(tmp_path):
    paths = _fixture(tmp_path, settings={"hooks": {}})
    _assert_refused(_run(paths), "managed_hook_unwired")


@pytest.mark.parametrize("enabled", ({RAILS_KEY: False}, {}), ids=("rails-disabled", "no-rails"))
def test_neither_guard_installed_refuses(tmp_path, enabled):
    # No private guard files, and rails is disabled or absent: nothing runs on
    # Bash, so the spawn refuses with the private guard's first reason.
    paths, _install = _rails_fixture(tmp_path, private="absent", enabled=enabled)
    _assert_refused(_run(paths), "managed_hook_source_absent")


@pytest.mark.parametrize(
    ("enabled", "reason"),
    (
        ([RAILS_KEY], "managed_hook_rails_enabled_unparseable"),
        ({RAILS_KEY: "true"}, "managed_hook_rails_enabled_unparseable"),
        ({"rails@": True}, "managed_hook_rails_enabled_unparseable"),
        ({RAILS_KEY: True, "rails@other": True}, "managed_hook_rails_ambiguous"),
    ),
)
def test_rails_enabled_plugins_malformed_or_ambiguous_refuses(tmp_path, enabled, reason):
    paths, _install = _rails_fixture(tmp_path, enabled=enabled)
    _assert_refused(_run(paths), reason)


@pytest.mark.parametrize(
    ("registry", "reason"),
    (
        (None, "managed_hook_rails_installed_plugins_absent"),
        ("{not json", "managed_hook_rails_installed_plugins_unparseable"),
        ([], "managed_hook_rails_installed_plugins_unparseable"),
        ({"version": 1, "plugins": {}}, "managed_hook_rails_installed_plugins_unparseable"),
        ({"version": 2, "plugins": []}, "managed_hook_rails_installed_plugins_unparseable"),
        ({"version": 2, "plugins": {}}, "managed_hook_rails_not_installed"),
        ({"version": 2, "plugins": {RAILS_KEY: {}}}, "managed_hook_rails_installed_plugins_unparseable"),
        ({"version": 2, "plugins": {RAILS_KEY: []}}, "managed_hook_rails_not_installed"),
        (
            {"version": 2, "plugins": {RAILS_KEY: [{"scope": "project", "installPath": "/x"}]}},
            "managed_hook_rails_not_installed",
        ),
        (
            {"version": 2, "plugins": {RAILS_KEY: [{"scope": "user", "installPath": "relative"}]}},
            "managed_hook_rails_installed_plugins_unparseable",
        ),
        (
            {"version": 2, "plugins": {RAILS_KEY: [{"scope": "user"}]}},
            "managed_hook_rails_installed_plugins_unparseable",
        ),
        (
            {
                "version": 2,
                "plugins": {
                    RAILS_KEY: [
                        {"scope": "user", "installPath": "/a"},
                        {"scope": "user", "installPath": "/b"},
                    ]
                },
            },
            "managed_hook_rails_ambiguous",
        ),
    ),
)
def test_rails_install_registry_refusals(tmp_path, registry, reason):
    paths, _install = _rails_fixture(tmp_path, registry=registry)
    _assert_refused(_run(paths), reason)


def test_rails_installed_plugins_symlink_refuses(tmp_path):
    paths, install = _rails_fixture(tmp_path)
    registry = install.parents[3] / "installed_plugins.json"
    real = tmp_path / "real-installed_plugins.json"
    real.write_bytes(registry.read_bytes())
    registry.unlink()
    registry.symlink_to(real)
    _assert_refused(_run(paths), "managed_hook_rails_installed_plugins_symlink")


def test_rails_install_path_missing_refuses(tmp_path):
    missing = tmp_path / "home" / ".claude" / "plugins" / "cache" / "harness-core" / "rails" / "9.9.9"
    paths, _install = _rails_fixture(tmp_path, install_path=str(missing))
    _assert_refused(_run(paths), "managed_hook_rails_install_absent")


def test_rails_install_path_that_is_a_file_refuses(tmp_path):
    paths, install = _rails_fixture(tmp_path)
    not_a_dir = install.parent / "0.1.1-file"
    not_a_dir.write_text("not a directory\n")
    registry = install.parents[3] / "installed_plugins.json"
    data = json.loads(registry.read_text())
    data["plugins"][RAILS_KEY][0]["installPath"] = str(not_a_dir)
    registry.write_text(json.dumps(data))
    _assert_refused(_run(paths), "managed_hook_rails_install_absent")


def test_rails_install_path_outside_plugins_dir_refuses(tmp_path):
    outside = tmp_path / "elsewhere" / "rails"
    paths, install = _rails_fixture(tmp_path, install_path=str(outside))
    outside.parent.mkdir(parents=True)
    install.rename(outside)
    _assert_refused(_run(paths), "managed_hook_rails_install_outside")


@pytest.mark.parametrize(
    ("change", "reason"),
    (
        ("absent", "managed_hook_rails_guard_absent"),
        ("symlink", "managed_hook_rails_guard_symlink"),
        ("directory", "managed_hook_rails_guard_not_regular"),
    ),
)
def test_rails_guard_file_must_be_regular_non_symlink(tmp_path, change, reason):
    paths, install = _rails_fixture(tmp_path, guard=None)
    guard = install / "hooks" / "destructive-command-guard.sh"
    if change == "symlink":
        real = install / "hooks" / "real-guard.sh"
        real.write_bytes(HOOK)
        real.chmod(0o755)
        guard.symlink_to(real)
    elif change == "directory":
        guard.mkdir()
    _assert_refused(_run(paths), reason)


@pytest.mark.parametrize(
    ("hooks_config", "reason"),
    (
        (None, "managed_hook_rails_hooks_absent"),
        ("{not json", "managed_hook_rails_hooks_unparseable"),
        ({"hooks": {}}, "managed_hook_rails_unwired"),
        (_rails_hooks(RAILS_OTHER_HOOK), "managed_hook_rails_unwired"),
        (_rails_hooks(RAILS_INTERPRETER_HOOK, matcher="Read"), "managed_hook_rails_unwired"),
        (_rails_hooks(RAILS_INTERPRETER_HOOK, matcher="Bash|Read"), "managed_hook_rails_unwired"),
        (_rails_hooks(RAILS_INTERPRETER_HOOK, event="PostToolUse"), "managed_hook_rails_unwired"),
        (
            _rails_hooks({**RAILS_INTERPRETER_HOOK, "type": "prompt"}),
            "managed_hook_rails_unwired",
        ),
        (
            _rails_hooks({**RAILS_INTERPRETER_HOOK, "args": [*RAILS_INTERPRETER_HOOK["args"], "--off"]}),
            "managed_hook_rails_unwired",
        ),
        # The entries below carry onFailure "block", so each refuses for the
        # command shape it names and not for a missing onFailure.
        (
            _rails_hooks({"type": "command", "command": "/bin/echo", "args": ["${CLAUDE_PLUGIN_ROOT}/hooks/destructive-command-guard.sh"], "onFailure": "block"}),
            "managed_hook_rails_unwired",
        ),
        (
            _rails_hooks({"type": "command", "command": "/bin/bash", "args": ["-c", "${CLAUDE_PLUGIN_ROOT}/hooks/destructive-command-guard.sh"], "onFailure": "block"}),
            "managed_hook_rails_unwired",
        ),
        (
            _rails_hooks({"type": "command", "command": "bash ${CLAUDE_PLUGIN_ROOT}/hooks/destructive-command-guard.sh", "onFailure": "block"}),
            "managed_hook_rails_unwired",
        ),
        (
            _rails_hooks({"type": "command", "command": "/bin/bash", "args": ["-p", "${CLAUDE_PLUGIN_ROOT}/hooks/git-guard.sh"], "onFailure": "block"}),
            "managed_hook_rails_unwired",
        ),
    ),
    ids=(
        "absent",
        "unparseable",
        "no-pretooluse",
        "only-git-guard",
        "wrong-matcher",
        "regex-matcher",
        "wrong-event",
        "not-command",
        "guard-not-last",
        "not-an-interpreter",
        "bash-c",
        "shell-string",
        "other-script-last",
    ),
)
def test_rails_hooks_json_must_wire_the_guard_as_pretooluse_bash(tmp_path, hooks_config, reason):
    paths, _install = _rails_fixture(tmp_path, hooks_config=hooks_config)
    _assert_refused(_run(paths), reason)


def test_rails_does_not_satisfy_the_omp_harness(tmp_path):
    paths, _install = _rails_fixture(tmp_path)
    proc = _run(paths, harness="omp")
    assert proc.returncode == 2
    assert proc.stderr.startswith("refuse_builder_spawn: managed_hook_omp_adapter_absent\n")
    assert "managed_hook_guard:" not in proc.stdout


def test_rails_does_not_stand_in_for_a_missing_omp_adapter(tmp_path):
    # T12: rails enabled and wired, the OMP argv loads the adapter, but the
    # adapter file is gone. Rails is never the omp guard, so this refuses.
    paths, _install = _rails_fixture(tmp_path)
    adapter = paths[1].with_name(OMP_ADAPTER_NAME)
    adapter.unlink()
    proc = _run(paths, harness="omp", running_argv=["omp", "--hook", adapter.as_posix()])
    _assert_refused(proc, "managed_hook_omp_adapter_file_absent")
    assert "managed_hook_guard:" not in proc.stdout


def test_rails_check_exception_fails_closed(tmp_path, monkeypatch):
    def boom(_settings, _session):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(MODULE, "_rails_guard_failure", boom)
    paths, _install = _rails_fixture(tmp_path)
    failures = MODULE._prerequisite_failures(*paths, "claude", [], tmp_path)
    assert failures[0] == "managed_hook_rails_check_failed"


def test_broken_rails_reason_is_not_coverable_by_an_attended_override(tmp_path):
    sot = _git_sot(tmp_path, ["# Wave", _stamp(covers="managed_hook_unwired")])
    paths, _install = _rails_fixture(tmp_path / "gate", registry=None)
    proc = _run_override(paths, _override_args(sot))
    assert proc.returncode == 2
    assert proc.stderr == "refuse_builder_spawn: managed_hook_rails_installed_plugins_absent\n"


# --- project and local settings, disableAllHooks, entry shape ---------------
#
# Claude Code merges <project>/.claude/settings.json and settings.local.json
# over user settings, so either can switch rails off for the session, and
# disableAllHooks in any of the three stops every hook. The guard's entry must
# also run on every Bash call and be allowed to block.

RAILS_GUARD_REF = "${CLAUDE_PLUGIN_ROOT}/hooks/destructive-command-guard.sh"
RAILS_HOOK_NO_ON_FAILURE = {
    key: value for key, value in RAILS_INTERPRETER_HOOK.items() if key != "onFailure"
}


@pytest.mark.parametrize("scope", ("project", "local"))
@pytest.mark.parametrize("value", (False, "true", None), ids=("false", "string", "null"))
def test_rails_disabled_in_project_or_local_settings_leaves_the_private_refusal(
    tmp_path, scope, value
):
    paths, _install = _rails_fixture(tmp_path, **{scope: {"enabledPlugins": {RAILS_KEY: value}}})
    _assert_refused(_run(paths), "managed_hook_unwired")


@pytest.mark.parametrize("scope", ("project", "local"))
@pytest.mark.parametrize(
    "content",
    (
        {"enabledPlugins": {RAILS_KEY: True}},
        {"enabledPlugins": {"sdlc@harness-core": False}},
        {"permissions": {"allow": []}},
        {"disableAllHooks": False},
    ),
    ids=("rails-true", "other-plugin", "no-enabledPlugins", "hooks-not-disabled"),
)
def test_project_or_local_settings_that_leave_rails_on_proceed(tmp_path, scope, content):
    paths, _install = _rails_fixture(tmp_path, **{scope: content})
    proc = _run(paths)
    assert proc.stderr == ""
    assert proc.returncode == 0
    assert proc.stdout == RAILS_READY_STDOUT


def test_project_true_does_not_enable_rails_the_user_left_off(tmp_path):
    paths, _install = _rails_fixture(
        tmp_path, enabled={RAILS_KEY: False}, project={"enabledPlugins": {RAILS_KEY: True}}
    )
    _assert_refused(_run(paths), "managed_hook_unwired")


@pytest.mark.parametrize("scope", ("project", "local"))
@pytest.mark.parametrize(
    ("change", "suffix"),
    (
        ("symlink", "symlink"),
        ("directory", "not_regular"),
        ("unparseable", "unparseable"),
        ("not-an-object", "unparseable"),
        ("enabled-list", "enabled_unparseable"),
    ),
)
def test_rails_project_or_local_settings_that_cannot_be_read_refuse(
    tmp_path, scope, change, suffix
):
    content = {
        "unparseable": "{not json",
        "not-an-object": [],
        "enabled-list": {"enabledPlugins": [RAILS_KEY]},
    }.get(change)
    paths, _install = _rails_fixture(tmp_path, **({scope: content} if content is not None else {}))
    target = tmp_path / ".claude" / ("settings.json" if scope == "project" else "settings.local.json")
    if change == "symlink":
        target.parent.mkdir(parents=True, exist_ok=True)
        real = tmp_path / "real-settings.json"
        real.write_text("{}")
        target.symlink_to(real)
    elif change == "directory":
        target.mkdir(parents=True)
    _assert_refused(_run(paths), f"managed_hook_rails_{scope}_settings_{suffix}")


def test_unreadable_project_settings_name_their_own_reason_on_the_rails_path(tmp_path):
    # The rails check itself reports the file's reason; no catch-all masks it.
    paths, _install = _rails_fixture(tmp_path, project="{not json")
    failures = MODULE._prerequisite_failures(*paths, "claude", [], tmp_path)
    assert failures[0] == "managed_hook_rails_project_settings_unparseable"
    assert "managed_hook_rails_check_failed" not in failures


def test_unreadable_project_settings_refuse_on_the_private_guard_path_too(tmp_path):
    # disableAllHooks cannot be read from a broken project file, so a passing
    # private guard refuses on it as well.
    paths, _install = _rails_fixture(tmp_path, private="wired", enabled={}, project="{not json")
    _assert_refused(_run(paths), "managed_hook_rails_project_settings_unparseable")


def test_project_dir_defaults_to_the_current_directory(tmp_path, tmp_path_factory):
    paths, _install = _rails_fixture(tmp_path, project={"enabledPlugins": {RAILS_KEY: False}})
    _assert_refused(_run(paths, project_dir=None, cwd=tmp_path), "managed_hook_unwired")
    # A folder with no project settings in it or above it proceeds.
    elsewhere = _run(paths, project_dir=None, cwd=tmp_path_factory.mktemp("elsewhere"))
    assert elsewhere.returncode == 0
    assert elsewhere.stdout == RAILS_READY_STDOUT


# --- the session's project root ---------------------------------------------
#
# Claude Code applies project and local settings at the session's project
# root, which the checker cannot see from a Bash command run in a subfolder.
# It reads them in --project-dir (or the current directory and
# CLAUDE_PROJECT_DIR) and every folder above, so a root-level setting that
# switches rails or every hook off still refuses from a subfolder.


def _subfolder(tmp_path: Path) -> Path:
    sub = tmp_path / "proj-sub" / "deeper"
    sub.mkdir(parents=True)
    return sub


@pytest.mark.parametrize(
    ("kwargs", "via_project_dir", "reason"),
    (
        ({"project": {"enabledPlugins": {RAILS_KEY: False}}}, False, "managed_hook_unwired"),
        ({"project": {"enabledPlugins": {RAILS_KEY: False}}}, True, "managed_hook_unwired"),
        ({"local": {"disableAllHooks": True}}, False, "managed_hook_hooks_disabled"),
        ({"local": {"disableAllHooks": True}}, True, "managed_hook_hooks_disabled"),
        ({"project": "{not json"}, False, "managed_hook_rails_project_settings_unparseable"),
    ),
    ids=(
        "C3-root-rails-false-from-subfolder",
        "C3b-root-rails-false-project-dir-root",
        "C4b-root-local-disable-all-hooks-from-subfolder",
        "C4b-project-dir-root",
        "root-unparseable-from-subfolder",
    ),
)
def test_root_settings_apply_when_the_checker_runs_in_a_subfolder(
    tmp_path, kwargs, via_project_dir, reason
):
    paths, _install = _rails_fixture(tmp_path, **kwargs)
    sub = _subfolder(tmp_path)
    if via_project_dir:
        proc = _run(paths, project_dir=tmp_path, cwd=sub)
    else:
        proc = _run(paths, project_dir=None, cwd=sub)
    _assert_refused(proc, reason)


def test_project_dir_below_the_root_still_reads_the_root(tmp_path):
    # --project-dir naming a subfolder reads the folders above it too.
    paths, _install = _rails_fixture(tmp_path, local={"disableAllHooks": True})
    sub = _subfolder(tmp_path)
    _assert_refused(_run(paths, project_dir=sub), "managed_hook_hooks_disabled")


def test_project_dir_symlinked_into_the_root_reads_the_root(tmp_path, tmp_path_factory):
    # The link sits outside the root, so only its resolved spelling walks up
    # to the root's settings.
    paths, _install = _rails_fixture(tmp_path, local={"disableAllHooks": True})
    sub = _subfolder(tmp_path)
    link = tmp_path_factory.mktemp("outside-root") / "link-to-sub"
    link.symlink_to(sub, target_is_directory=True)
    assert tmp_path not in link.parents
    _assert_refused(_run(paths, project_dir=link), "managed_hook_hooks_disabled")


def test_a_subfolder_with_clean_settings_above_it_proceeds(tmp_path):
    paths, _install = _rails_fixture(tmp_path, project={"enabledPlugins": {RAILS_KEY: True}})
    proc = _run(paths, project_dir=None, cwd=_subfolder(tmp_path))
    assert proc.stderr == ""
    assert proc.returncode == 0
    assert proc.stdout == RAILS_READY_STDOUT


def test_claude_project_dir_is_read_beside_the_current_directory(tmp_path, tmp_path_factory):
    # Run from a folder outside the project: the root named by
    # CLAUDE_PROJECT_DIR is still read.
    paths, _install = _rails_fixture(tmp_path, project={"enabledPlugins": {RAILS_KEY: False}})
    outside = tmp_path_factory.mktemp("outside")
    proc = _run(
        paths,
        project_dir=None,
        cwd=outside,
        env_extra={"CLAUDE_PROJECT_DIR": str(tmp_path)},
    )
    _assert_refused(proc, "managed_hook_unwired")


def test_claude_project_dir_never_replaces_the_current_directory(tmp_path, tmp_path_factory):
    # The variable is not documented for Bash tool commands, so it only adds
    # folders: one pointing at a clean folder does not hide the cwd's root.
    paths, _install = _rails_fixture(tmp_path, local={"disableAllHooks": True})
    clean = tmp_path_factory.mktemp("clean")
    proc = _run(
        paths,
        project_dir=None,
        cwd=_subfolder(tmp_path),
        env_extra={"CLAUDE_PROJECT_DIR": str(clean)},
    )
    _assert_refused(proc, "managed_hook_hooks_disabled")


def test_user_settings_above_the_project_keep_their_own_reason(tmp_path):
    # With the project inside HOME, HOME/.claude/settings.json is the user
    # settings file, read as such; the folder walk skips it rather than
    # report it under a project-settings reason.
    paths, _install = _rails_fixture(tmp_path)
    home = paths[2].parents[1]
    paths[2].write_text("{not json")
    project = home / "proj"
    project.mkdir()
    _assert_refused(_run(paths, project_dir=project), "managed_hook_settings_unparseable")


def test_user_folder_local_settings_are_still_read(tmp_path):
    paths, _install = _rails_fixture(tmp_path)
    home = paths[2].parents[1]
    (home / ".claude" / "settings.local.json").write_text(json.dumps({"disableAllHooks": True}))
    project = home / "proj"
    project.mkdir()
    _assert_refused(_run(paths, project_dir=project), "managed_hook_hooks_disabled")


# --- plugin-location overrides ----------------------------------------------


@pytest.mark.parametrize(
    "name",
    (
        "CLAUDE_CODE_PLUGIN_CACHE_DIR",
        "CLAUDE_CODE_PLUGIN_SEED_DIR",
    ),
)
def test_rails_refuses_when_claude_code_looks_for_plugins_elsewhere(tmp_path, name):
    paths, _install = _rails_fixture(tmp_path)
    proc = _run(paths, env_extra={name: str(tmp_path / "other-plugins")})
    _assert_refused(proc, "managed_hook_rails_plugin_dir_override")


@pytest.mark.parametrize(
    "name",
    (
        "CLAUDE_CODE_PLUGIN_CACHE_DIR",
        "CLAUDE_CODE_PLUGIN_SEED_DIR",
    ),
)
def test_plugin_location_variables_leave_a_passing_private_guard_alone(tmp_path, name):
    # Neither can drop a hook wired in settings, so a passing private guard
    # still passes with rails enabled beside it.
    paths, _install = _rails_fixture(tmp_path, private="wired")
    proc = _run(paths, env_extra={name: str(tmp_path / "other-plugins")})
    assert proc.stderr == ""
    assert proc.returncode == 0
    assert proc.stdout == (
        "prereq_state: installed=y elected=n attended_override=none "
        "unattended=refused:managed_hook_wiring_unelected\n"
        "managed_hook_ready\n"
    )


# --- session-environment refusals -------------------------------------------
#
# These names change what Claude Code loads whichever guard is wired, so they
# refuse on the private guard's pass and on rails' pass alike, and their reason
# comes first. A name refuses when present, whatever its value.

SESSION_ENV_REASONS = (
    ("CLAUDE_CONFIG_DIR", "managed_hook_config_dir_override"),
    ("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB", "managed_hook_config_dir_override"),
    ("CLAUDE_CODE_SAFE_MODE", "managed_hook_hooks_disabled"),
    ("CLAUDE_CODE_SIMPLE", "managed_hook_hooks_disabled"),
)
SESSION_ENV_IDS = ("config-dir", "scrub", "safe-mode", "simple")


@pytest.mark.parametrize(("name", "reason"), SESSION_ENV_REASONS, ids=SESSION_ENV_IDS)
@pytest.mark.parametrize("value", ("1", "", "0"), ids=("set", "empty", "zero"))
@pytest.mark.parametrize(
    "guard",
    ("private-pass", "rails-pass", "settings-unparseable", "settings-absent"),
)
def test_session_environment_refuses_whichever_guard_would_pass(
    tmp_path, name, reason, value, guard
):
    if guard == "private-pass":
        paths, _install = _rails_fixture(tmp_path, private="wired", enabled={})
    else:
        paths, _install = _rails_fixture(tmp_path)
    if guard == "settings-unparseable":
        paths[2].write_text("{not json")
    elif guard == "settings-absent":
        paths[2].unlink()
    control = _run(paths)
    assert control.returncode == (0 if guard.endswith("-pass") else 2)
    proc = _run(paths, env_extra={name: value})
    _assert_refused(proc, reason)
    assert proc.stdout.endswith(f" unattended=refused:{reason}\n")
    assert "managed_hook_guard:" not in proc.stdout


@pytest.mark.parametrize(("name", "reason"), SESSION_ENV_REASONS, ids=SESSION_ENV_IDS)
def test_session_environment_is_not_coverable_by_an_attended_override(tmp_path, name, reason):
    # The live failure the stamp covers is managed_hook_unwired; with the name
    # set its own reason comes first, and no override covers it.
    sot = _git_sot(tmp_path, ["# Wave", _stamp(covers="managed_hook_unwired")])
    paths, _install = _rails_fixture(tmp_path / "gate", enabled={})
    control = _run_override(paths, _override_args(sot))
    assert control.returncode == 0
    assert "attended_override_consumed:" in control.stdout
    proc = _run_override(paths, _override_args(sot), env_extra={name: "1"})
    assert proc.returncode == 2
    assert proc.stderr == f"refuse_builder_spawn: {reason}\n"
    assert " attended_override=none " in proc.stdout


@pytest.mark.parametrize(("name", "reason"), SESSION_ENV_REASONS, ids=SESSION_ENV_IDS)
def test_session_environment_is_not_read_for_the_omp_harness(tmp_path, name, reason):
    paths = _fixture(tmp_path)
    adapter = paths[1].with_name("destructive-command-guard.omp-hook.mjs")
    proc = _run(
        paths,
        harness="omp",
        running_argv=["omp", "--hook", adapter.as_posix()],
        env_extra={name: "1"},
    )
    assert proc.stderr == ""
    assert proc.returncode == 0
    assert proc.stdout.endswith("managed_hook_ready\n")


def _plugin_folder(root: Path, name: str | None) -> Path:
    """A plugin folder with a manifest naming ``name`` (``None``: no manifest)."""
    (root / ".claude-plugin").mkdir(parents=True)
    if name is not None:
        (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}))
    return root


def _session_plugin_case(tmp_path, *, installed_name="rails"):
    paths, install = _rails_fixture(tmp_path)
    if installed_name is not None:
        (install / ".claude-plugin").mkdir()
        (install / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": installed_name})
        )
    return paths


def test_session_plugins_with_other_names_leave_rails_alone(tmp_path):
    # The shape a seat runs with: three absolute session-only plugin folders,
    # none of them rails.
    paths = _session_plugin_case(tmp_path)
    folders = [
        _plugin_folder(tmp_path / "mods" / name, name)
        for name in ("seat-meter", "seat-board", "queue-view")
    ]
    value = os.pathsep.join(str(folder) for folder in folders)
    proc = _run(paths, env_extra={"CLAUDE_CODE_PLUGIN_DIRS": value})
    assert proc.stderr == ""
    assert proc.returncode == 0
    assert proc.stdout == RAILS_READY_STDOUT


@pytest.mark.parametrize(
    "shape",
    ("relative", "empty-segment", "empty-value"),
)
def test_session_plugin_entries_that_are_not_absolute_refuse(tmp_path, shape):
    # Each entry must be absolute after ~ expansion; the checker does not rely
    # on Claude Code skipping the others.
    paths = _session_plugin_case(tmp_path)
    meter = str(_plugin_folder(tmp_path / "mods" / "seat-meter", "seat-meter"))
    value = {
        "relative": os.pathsep.join((meter, "mods/seat-board")),
        "empty-segment": os.pathsep.join((meter, "")),
        "empty-value": "",
    }[shape]
    proc = _run(paths, env_extra={"CLAUDE_CODE_PLUGIN_DIRS": value})
    _assert_refused(proc, "managed_hook_rails_plugin_dir_override")


def test_session_plugin_entry_under_home_tilde_is_absolute(tmp_path):
    paths = _session_plugin_case(tmp_path)
    home = paths[2].parents[1]
    _plugin_folder(home / "mods" / "seat-meter", "seat-meter")
    proc = _run(paths, env_extra={"CLAUDE_CODE_PLUGIN_DIRS": "~/mods/seat-meter"})
    assert proc.stderr == ""
    assert proc.returncode == 0
    assert proc.stdout == RAILS_READY_STDOUT


@pytest.mark.parametrize(
    ("installed_name", "entry_name"),
    (
        ("rails", "rails"),
        ("rails-guards", "rails-guards"),
        ("rails-guards", "rails"),
        ("rails", None),
        (None, "seat-meter"),
    ),
    ids=(
        "same-name",
        "same-manifest-name",
        "same-entry-name",
        "entry-without-manifest",
        "installed-without-manifest",
    ),
)
def test_session_plugins_that_may_replace_rails_refuse(tmp_path, installed_name, entry_name):
    paths = _session_plugin_case(tmp_path, installed_name=installed_name)
    entry = _plugin_folder(tmp_path / "mods" / "entry", entry_name)
    proc = _run(paths, env_extra={"CLAUDE_CODE_PLUGIN_DIRS": str(entry)})
    _assert_refused(proc, "managed_hook_rails_plugin_dir_override")


@pytest.mark.parametrize("entry", ("missing", "archive"))
def test_session_plugin_entries_that_are_not_folders_refuse(tmp_path, entry):
    paths = _session_plugin_case(tmp_path)
    path = tmp_path / "mods" / "rails.zip"
    if entry == "archive":
        path.parent.mkdir(parents=True)
        path.write_bytes(b"PK\x03\x04")
    proc = _run(paths, env_extra={"CLAUDE_CODE_PLUGIN_DIRS": str(path)})
    _assert_refused(proc, "managed_hook_rails_plugin_dir_override")


def test_plugin_location_override_leaves_rails_that_is_not_enabled_alone(tmp_path):
    paths, _install = _rails_fixture(tmp_path, enabled={RAILS_KEY: False})
    proc = _run(paths, env_extra={"CLAUDE_CODE_PLUGIN_CACHE_DIR": str(tmp_path)})
    _assert_refused(proc, "managed_hook_unwired")


# --- hook field types --------------------------------------------------------
#
# Claude Code will not load a hook entry whose fields have the wrong type, and
# an entry it cannot load can keep the entries beside it from loading. Each
# case is the guard entry or a sibling beside a valid guard entry.

RAILS_SIBLING_HOOK = {"type": "command", "command": "/bin/true"}


@pytest.mark.parametrize(
    "hooks_config",
    (
        _rails_hooks({**RAILS_INTERPRETER_HOOK, "timeout": "ten"}),
        _rails_hooks({**RAILS_INTERPRETER_HOOK, "timeout": True}),
        _rails_hooks({**RAILS_INTERPRETER_HOOK, "timeout": 0}),
        _rails_hooks({**RAILS_INTERPRETER_HOOK, "timeout": -5}),
        _rails_hooks({**RAILS_INTERPRETER_HOOK, "statusMessage": {"text": "x"}}),
        _rails_hooks(RAILS_INTERPRETER_HOOK, {**RAILS_SIBLING_HOOK, "type": "prompt"}),
        _rails_hooks(RAILS_INTERPRETER_HOOK, {**RAILS_SIBLING_HOOK, "command": 7}),
        _rails_hooks(RAILS_INTERPRETER_HOOK, {**RAILS_SIBLING_HOOK, "command": ""}),
        _rails_hooks(RAILS_INTERPRETER_HOOK, {**RAILS_SIBLING_HOOK, "args": "-x"}),
        _rails_hooks(RAILS_INTERPRETER_HOOK, {**RAILS_SIBLING_HOOK, "args": ["-x", 1]}),
        _rails_hooks(RAILS_INTERPRETER_HOOK, {**RAILS_SIBLING_HOOK, "timeout": "ten"}),
        _rails_hooks(RAILS_INTERPRETER_HOOK, {**RAILS_SIBLING_HOOK, "timeout": False}),
        _rails_hooks(RAILS_INTERPRETER_HOOK, {**RAILS_SIBLING_HOOK, "timeout": 0}),
        _rails_hooks(RAILS_INTERPRETER_HOOK, {**RAILS_SIBLING_HOOK, "statusMessage": 5}),
        _rails_hooks(RAILS_INTERPRETER_HOOK, {**RAILS_SIBLING_HOOK, "onFailure": "maybe"}),
        _rails_hooks(RAILS_INTERPRETER_HOOK, {**RAILS_SIBLING_HOOK, "if": "Bash(ls *)"}),
        _rails_hooks(RAILS_INTERPRETER_HOOK, "not-an-entry"),
        {
            "hooks": {
                "PreToolUse": [{"matcher": "Bash", "hooks": [RAILS_INTERPRETER_HOOK]}],
                "Stop": {},
            }
        },
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [RAILS_INTERPRETER_HOOK]},
                    {"matcher": "Read", "hooks": [], "if": "Read(*)"},
                ]
            }
        },
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [RAILS_INTERPRETER_HOOK]},
                    {"matcher": 3, "hooks": []},
                ]
            }
        },
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [RAILS_INTERPRETER_HOOK]},
                    {"matcher": "Read", "hooks": {}},
                ]
            }
        },
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [RAILS_INTERPRETER_HOOK]},
                    "not-a-group",
                ]
            }
        },
    ),
    ids=(
        "guard-timeout-string",
        "guard-timeout-bool",
        "guard-timeout-zero",
        "guard-timeout-negative",
        "guard-statusMessage-object",
        "sibling-type-prompt",
        "sibling-command-number",
        "sibling-command-empty",
        "sibling-args-string",
        "sibling-args-non-string-item",
        "sibling-timeout-string",
        "sibling-timeout-bool",
        "sibling-timeout-zero",
        "sibling-statusMessage-number",
        "sibling-onFailure-unknown",
        "sibling-unknown-key",
        "sibling-not-an-object",
        "event-not-a-list",
        "sibling-group-unknown-key",
        "group-matcher-number",
        "group-hooks-not-a-list",
        "group-not-an-object",
    ),
)
def test_rails_hooks_json_claude_code_cannot_load_refuses(tmp_path, hooks_config):
    paths, _install = _rails_fixture(tmp_path, hooks_config=hooks_config)
    _assert_refused(_run(paths), "managed_hook_rails_unwired")


@pytest.mark.parametrize(
    "hook",
    (
        {**RAILS_INTERPRETER_HOOK, "timeout": 2.5},
        {**RAILS_INTERPRETER_HOOK, "statusMessage": ""},
        RAILS_INTERPRETER_HOOK,
    ),
    ids=("float-timeout", "empty-statusMessage", "live-shape"),
)
def test_rails_hook_fields_of_the_right_type_proceed(tmp_path, hook):
    sibling = {**RAILS_SIBLING_HOOK, "args": [], "timeout": 10, "onFailure": "continue"}
    paths, _install = _rails_fixture(tmp_path, hooks_config=_rails_hooks(hook, sibling))
    proc = _run(paths)
    assert proc.returncode == 0
    assert proc.stdout == RAILS_READY_STDOUT


@pytest.mark.parametrize("value", (True, "yes"), ids=("true", "non-bool"))
@pytest.mark.parametrize(
    ("where", "private", "enabled"),
    (
        ("user", "absent", None),
        ("project", "absent", None),
        ("local", "absent", None),
        ("user", "wired", {}),
        ("project", "wired", {}),
        ("user", "unwired", {}),
    ),
    ids=(
        "user-rails-pass",
        "project-rails-pass",
        "local-rails-pass",
        "user-private-pass",
        "project-private-pass",
        "user-neither",
    ),
)
def test_disable_all_hooks_refuses_whichever_guard_would_pass(
    tmp_path, where, private, enabled, value
):
    setting = {"disableAllHooks": value}
    kwargs: dict[str, object] = {"private": private, "enabled": enabled}
    kwargs["user_extra" if where == "user" else where] = setting
    paths, _install = _rails_fixture(tmp_path, **kwargs)
    proc = _run(paths)
    _assert_refused(proc, "managed_hook_hooks_disabled")
    assert proc.stdout.endswith(" unattended=refused:managed_hook_hooks_disabled\n")
    assert "managed_hook_guard:" not in proc.stdout


def test_disable_all_hooks_refuses_the_unattended_lane(tmp_path):
    paths, _install = _rails_fixture(
        tmp_path, private="wired", enabled={}, user_extra={"disableAllHooks": True}
    )
    proc = _run(paths, extra_args=("--unattended",))
    assert proc.returncode == 2
    assert proc.stderr == "refuse_builder_spawn: managed_hook_hooks_disabled\n"


def test_hooks_disabled_is_not_coverable_by_an_attended_override(tmp_path):
    sot = _git_sot(tmp_path, ["# Wave", _stamp(covers="managed_hook_unwired")])
    paths, _install = _rails_fixture(
        tmp_path / "gate", enabled={}, user_extra={"disableAllHooks": True}
    )
    proc = _run_override(paths, _override_args(sot))
    assert proc.returncode == 2
    assert proc.stderr == "refuse_builder_spawn: managed_hook_hooks_disabled\n"


@pytest.mark.parametrize(
    "hooks_config",
    (
        _rails_hooks({**RAILS_INTERPRETER_HOOK, "if": "Bash(git *)"}),
        _rails_hooks({**RAILS_INTERPRETER_HOOK, "async": True}),
        _rails_hooks({**RAILS_INTERPRETER_HOOK, "disabled": True}),
        _rails_hooks(RAILS_HOOK_NO_ON_FAILURE),
        _rails_hooks({**RAILS_HOOK_NO_ON_FAILURE, "timeout": 0.001}),
        _rails_hooks({**RAILS_INTERPRETER_HOOK, "onFailure": "continue"}),
        _rails_hooks({"type": "command", "command": RAILS_GUARD_REF}),
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "if": "Bash(git *)", "hooks": [RAILS_INTERPRETER_HOOK]}
                ]
            }
        },
    ),
    ids=(
        "entry-if",
        "entry-async",
        "entry-unknown-key",
        "no-onFailure",
        "tiny-timeout-no-onFailure",
        "onFailure-continue",
        "direct-no-onFailure",
        "group-unknown-key",
    ),
)
def test_rails_guard_entry_must_run_on_every_bash_call_and_block(tmp_path, hooks_config):
    paths, _install = _rails_fixture(tmp_path, hooks_config=hooks_config, guard_mode=0o755)
    _assert_refused(_run(paths), "managed_hook_rails_unwired")


@pytest.mark.parametrize(
    ("hooks_config", "mode"),
    ((_rails_hooks(RAILS_INTERPRETER_HOOK), 0o644), (_rails_hooks(RAILS_DIRECT_HOOK), 0o755)),
    ids=("interpreter", "direct"),
)
def test_rails_empty_guard_refuses(tmp_path, hooks_config, mode):
    paths, _install = _rails_fixture(tmp_path, hooks_config=hooks_config, guard=b"", guard_mode=mode)
    _assert_refused(_run(paths), "managed_hook_rails_guard_empty")


def test_rails_hooks_folder_symlinked_outside_the_plugins_dir_refuses(tmp_path):
    paths, install = _rails_fixture(tmp_path)
    outside = tmp_path / "elsewhere-hooks"
    (install / "hooks").rename(outside)
    (install / "hooks").symlink_to(outside, target_is_directory=True)
    _assert_refused(_run(paths), "managed_hook_rails_install_outside")


def test_rails_install_outside_with_its_hooks_folder_linked_back_inside_refuses(tmp_path):
    # The mirror of the case above: the install folder itself is outside the
    # plugins dir even though its hooks folder resolves inside it.
    paths, install = _rails_fixture(tmp_path)
    inside_hooks = install.parent / "hooks-inside"
    (install / "hooks").rename(inside_hooks)
    outside = tmp_path / "elsewhere" / "rails"
    outside.mkdir(parents=True)
    (outside / "hooks").symlink_to(inside_hooks, target_is_directory=True)
    registry = install.parents[3] / "installed_plugins.json"
    data = json.loads(registry.read_text())
    data["plugins"][RAILS_KEY][0]["installPath"] = str(outside)
    registry.write_text(json.dumps(data))
    _assert_refused(_run(paths), "managed_hook_rails_install_outside")


@pytest.mark.parametrize("name", ("bad-name", "A=B", "lower"))
def test_rails_env_unset_needs_a_variable_name(tmp_path, name):
    # BASH_ENV and ENV are unset first, so only the bad name keeps this entry
    # out of the interpreter form.
    hook = {
        **RAILS_INTERPRETER_HOOK,
        "args": [
            "-u",
            "BASH_ENV",
            "-u",
            "ENV",
            "-u",
            name,
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-p",
            RAILS_GUARD_REF,
        ],
    }
    paths, _install = _rails_fixture(tmp_path, hooks_config=_rails_hooks(hook))
    _assert_refused(_run(paths), "managed_hook_rails_unwired")


# --- the interpreter form runs no startup file before the guard ---------------
#
# A non-interactive bash sources the file BASH_ENV names (and, in POSIX mode,
# ENV) before it reads the script, and project settings can set either for a
# hook. A startup file that exits 0 means the guard never runs. So the
# interpreter form counts only when /usr/bin/env unsets both names and bash
# runs with -p. The T numbers are the design's test matrix.


def _guard_entry(*tokens):
    return {"type": "command", "command": tokens[0], "args": list(tokens[1:]), "onFailure": "block"}


@pytest.mark.parametrize(
    "tokens",
    (
        ("/usr/bin/env", "-u", "BASH_ENV", "-u", "ENV", "/bin/bash", "--noprofile", "--norc", "-p", RAILS_GUARD_REF),
        ("/usr/bin/env", "-u", "ENV", "-u", "LC_ALL", "-u", "BASH_ENV", "/bin/bash", "-p", RAILS_GUARD_REF),
        ("/usr/bin/env", "-u", "BASH_ENV", "-u", "BASH_ENV", "-u", "ENV", "/bin/bash", "-p", "-p", "--norc", RAILS_GUARD_REF),
    ),
    ids=("T1-installed-form", "T6-order-free-extra-name", "repeats"),
)
def test_rails_interpreter_form_that_suppresses_startup_files_classifies_interpreter(tokens):
    assert MODULE._rails_guard_invocation(_guard_entry(*tokens)) == "interpreter"


RAILS_STARTUP_FILE_EXPOSED = (
    ("/usr/bin/env", "-u", "ENV", "/bin/bash", "--noprofile", "--norc", "-p", RAILS_GUARD_REF),
    ("/usr/bin/env", "-u", "BASH_ENV", "/bin/bash", "--noprofile", "--norc", "-p", RAILS_GUARD_REF),
    ("/usr/bin/env", "-u", "BASH_ENV", "-u", "ENV", "/bin/bash", "--noprofile", "--norc", RAILS_GUARD_REF),
    ("/bin/bash", RAILS_GUARD_REF),
    ("/bin/bash", "-p", RAILS_GUARD_REF),
)
RAILS_STARTUP_FILE_EXPOSED_IDS = (
    "T2-no-unset-BASH_ENV",
    "T3-no-unset-ENV",
    "T4-no-p",
    "T5-plain-bash",
    "T9-bash-p-no-env-prefix",
)


@pytest.mark.parametrize("tokens", RAILS_STARTUP_FILE_EXPOSED, ids=RAILS_STARTUP_FILE_EXPOSED_IDS)
def test_rails_interpreter_form_that_lets_a_startup_file_run_is_not_wired(tokens):
    assert MODULE._rails_guard_invocation(_guard_entry(*tokens)) is None


@pytest.mark.parametrize(
    "tokens",
    (
        ("env", "-u", "BASH_ENV", "-u", "ENV", "/bin/bash", "-p", RAILS_GUARD_REF),
        ("/usr/bin/env", "-u", "BASH_ENV", "-u", "ENV", "bash", "-p", RAILS_GUARD_REF),
        ("/usr/bin/env", "--unset=BASH_ENV", "--unset=ENV", "/bin/bash", "-p", RAILS_GUARD_REF),
        ("/usr/bin/env", "-uBASH_ENV", "-uENV", "/bin/bash", "-p", RAILS_GUARD_REF),
        ("/usr/bin/env", "-i", "-u", "BASH_ENV", "-u", "ENV", "/bin/bash", "-p", RAILS_GUARD_REF),
        ("/usr/bin/env", "-u", "BASH_ENV", "-u", "ENV", "-S", "/bin/bash", "-p", RAILS_GUARD_REF),
        ("/usr/bin/env", "-u", "BASH_ENV", "-u", "ENV", "--", "/bin/bash", "-p", RAILS_GUARD_REF),
        ("/usr/bin/env", "-u", "BASH_ENVX", "-u", "XENV", "/bin/bash", "-p", RAILS_GUARD_REF),
        ("/usr/bin/env", "-u", "bash_env", "-u", "env", "/bin/bash", "-p", RAILS_GUARD_REF),
        ("/usr/bin/env", "-u", "BASH_ENV", "-u", "ENV", "/bin/bash", "-p", "--posix", RAILS_GUARD_REF),
        ("/usr/bin/env", "-u", "BASH_ENV", "-u", "ENV", "/bin/bash", "-P", RAILS_GUARD_REF),
        ("/usr/bin/env", "-u", "BASH_ENV", "-u", "ENV", "/bin/bash", "'-p'", RAILS_GUARD_REF),
    ),
    ids=(
        "path-resolved-env",
        "path-resolved-bash",
        "long-unset",
        "joined-unset",
        "env-i",
        "env-S",
        "double-dash",
        "name-near-miss",
        "lowercase-names",
        "extra-bash-flag",
        "other-case-flag",
        "quoted-flag",
    ),
)
def test_rails_interpreter_near_misses_are_not_wired(tokens):
    assert MODULE._rails_guard_invocation(_guard_entry(*tokens)) is None


def test_rails_direct_entry_still_wins_over_the_interpreter_form():
    # T7: the change leaves the direct form and its precedence as they were.
    hooks_config = _rails_hooks(RAILS_INTERPRETER_HOOK, RAILS_DIRECT_HOOK)
    assert MODULE._rails_guard_wiring(hooks_config) == "direct"
    assert MODULE._rails_guard_wiring(_rails_hooks(RAILS_INTERPRETER_HOOK)) == "interpreter"


@pytest.mark.parametrize("tokens", RAILS_STARTUP_FILE_EXPOSED, ids=RAILS_STARTUP_FILE_EXPOSED_IDS)
def test_rails_guard_wired_so_a_startup_file_can_run_refuses_end_to_end(tmp_path, tokens):
    # T8: with the only guard entry exposed to a startup file, the pre-check
    # does not report the guard managed.
    hooks_config = _rails_hooks(_guard_entry(*tokens), RAILS_OTHER_HOOK)
    paths, _install = _rails_fixture(tmp_path, hooks_config=hooks_config)
    proc = _run(paths)
    _assert_refused(proc, "managed_hook_rails_unwired")
    assert "managed_hook_ready" not in proc.stdout


def test_rails_interpreter_form_with_order_free_unsets_proceeds_end_to_end(tmp_path):
    # T6 end to end: order, an extra name and the optional flags do not matter.
    hook = _guard_entry(
        "/usr/bin/env", "-u", "ENV", "-u", "LC_ALL", "-u", "BASH_ENV", "/bin/bash", "-p", RAILS_GUARD_REF
    )
    paths, _install = _rails_fixture(tmp_path, hooks_config=_rails_hooks(hook, RAILS_OTHER_HOOK))
    proc = _run(paths)
    assert proc.stderr == ""
    assert proc.returncode == 0
    assert proc.stdout == RAILS_READY_STDOUT


def test_rails_direct_entry_beside_an_interpreter_entry_needs_an_executable_guard(tmp_path):
    hooks_config = _rails_hooks(RAILS_INTERPRETER_HOOK, RAILS_DIRECT_HOOK)
    paths, _install = _rails_fixture(tmp_path, hooks_config=hooks_config, guard_mode=0o644)
    _assert_refused(_run(paths), "managed_hook_rails_guard_not_executable")


# --- the OMP hook stands in for the settings wiring (--harness omp) ----------
#
# That runtime never reads settings.json. Its lanes load the destructive
# guard's module with the flag scripts/roll-queue.sh passes, and the module
# runs destructive-command-guard.sh from its own folder. Entry G of the pinned
# second-family engine names both files, their digests and the load proof, as
# data; the checker owns every check and is ready only when each one recorded a
# pass. The T numbers are the design's test matrix.

OMP_READY_TAIL = "managed_hook_guard: omp-hook\nmanaged_hook_ready\n"


def _post_cutover_settings():
    """User settings after the cut-over: Bash wires git-guard and exfil-guard
    only, not the private destructive guard."""
    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {"type": "command", "command": "~" + "/.claude/hooks/git-guard.sh"},
                        {"type": "command", "command": "~" + "/.claude/hooks/exfil-guard.sh"},
                    ],
                }
            ]
        }
    }


def _omp_ok(tmp_path: Path, **changes):
    return _fixture(tmp_path, settings=_post_cutover_settings(), **changes)


def _omp_adapter(paths) -> Path:
    return paths[1].with_name(OMP_ADAPTER_NAME)


def _omp_argv(paths) -> list[str]:
    return ["omp", "--hook", _omp_adapter(paths).as_posix()]


def _run_omp(paths, **kwargs):
    return _run(paths, harness="omp", running_argv=_omp_argv(paths), **kwargs)


def test_omp_hook_satisfies_the_omp_check_without_settings_wiring(tmp_path):
    # T1: the ticket's repro was exit 2 managed_hook_unwired.
    proc = _run_omp(_omp_ok(tmp_path))
    assert proc.stderr == ""
    assert proc.returncode == 0
    assert proc.stdout == (
        "prereq_state: installed=y elected=y attended_override=none "
        "unattended=refused:layer1_evidence_absent\n" + OMP_READY_TAIL
    )


def test_omp_hook_pass_needs_no_attended_override(tmp_path):
    # T1, second form: --row without a token was attended_override_incomplete.
    proc = _run_omp(_omp_ok(tmp_path), extra_args=("--row", "X"))
    assert proc.stderr == ""
    assert proc.returncode == 0
    assert proc.stdout.endswith(OMP_READY_TAIL)


def test_omp_adapter_file_absent_refuses(tmp_path):
    # T2
    _assert_refused(_run_omp(_omp_ok(tmp_path, adapter=None)), "managed_hook_omp_adapter_file_absent")


@pytest.mark.parametrize(
    ("shape", "reason"),
    (
        ("symlink", "managed_hook_omp_adapter_file_symlink"),
        ("directory", "managed_hook_omp_adapter_file_not_regular"),
    ),
)
def test_omp_adapter_file_must_be_a_regular_non_symlink_file(tmp_path, shape, reason):
    # T3: a symlink to a byte-identical file still refuses.
    paths = _omp_ok(tmp_path / "gate", adapter=None)
    if shape == "symlink":
        real = tmp_path / "real-adapter.mjs"
        real.write_bytes(ADAPTER)
        _omp_adapter(paths).symlink_to(real)
    else:
        _omp_adapter(paths).mkdir()
    _assert_refused(_run_omp(paths), reason)


def test_omp_adapter_tampered_refuses_as_drift(tmp_path):
    # T4: one byte differs from the deployment source.
    tampered = ADAPTER[:-2] + b"X\n"
    assert len(tampered) == len(ADAPTER) and tampered != ADAPTER
    _assert_refused(_run_omp(_omp_ok(tmp_path, adapter=tampered)), "managed_hook_omp_adapter_drift")


def test_omp_path_reads_no_source_file(tmp_path):
    # T5, after entry G: the pinned digests stand in for the source files, so
    # neither the --source engine nor a module source is read on this path.
    proc = _run_omp(_omp_ok(tmp_path, source=None, adapter_source=None))
    assert proc.stderr == ""
    assert proc.returncode == 0
    assert proc.stdout.endswith(OMP_READY_TAIL)


@pytest.mark.parametrize(
    "argv",
    (
        ["omp"],
        ["omp", "--hook", "/elsewhere/.claude/hooks/destructive-command-guard.omp-hook.mjs"],
        ["omp", "--hook", "CANONICAL.bak"],
    ),
    ids=("no-hook", "other-path", "lookalike"),
)
def test_omp_argv_without_the_canonical_hook_refuses_with_the_adapter_installed(tmp_path, argv):
    # T6: the adapter pair is in place, so installation is whole and the argv
    # reason is the only failure.
    paths = _omp_ok(tmp_path)
    expanded = [value.replace("CANONICAL", _omp_adapter(paths).as_posix()) for value in argv]
    proc = _run(paths, harness="omp", running_argv=expanded)
    _assert_refused(proc, "managed_hook_omp_adapter_absent")
    assert proc.stdout.startswith("prereq_state: installed=y ")


def test_omp_engine_absent_refuses(tmp_path):
    # T7
    _assert_refused(_run_omp(_omp_ok(tmp_path, applied=None)), "managed_hook_absent")


def test_omp_engine_tampered_refuses_as_drift(tmp_path):
    # T8
    _assert_refused(_run_omp(_omp_ok(tmp_path, applied=b"#!/bin/sh\nexit 1\n")), "managed_hook_drift")


@pytest.mark.parametrize(
    "engine",
    (
        Path("home") / ".claude" / "other" / "destructive-command-guard.sh",
        Path("home") / ".claude" / "hooks" / "destructive-command-guard-copy.sh",
    ),
    ids=("other-folder", "same-folder-other-name"),
)
def test_omp_engine_must_be_the_one_the_adapter_runs(tmp_path, engine):
    # T9: --applied must be exactly destructive-command-guard.sh in the
    # adapter's folder; a byte-equal executable anywhere else refuses.
    source, _target, config = _omp_ok(tmp_path)
    other = tmp_path / engine
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_bytes(HOOK)
    other.chmod(0o755)
    paths = (source, other, config)
    adapter = tmp_path / "home" / ".claude" / "hooks" / OMP_ADAPTER_NAME
    proc = _run(paths, harness="omp", running_argv=["omp", "--hook", adapter.as_posix()])
    _assert_refused(proc, "managed_hook_omp_engine_mismatch")


def test_omp_hook_refusals_are_not_coverable_by_an_attended_override(tmp_path):
    # T11: the argv lacks the hook and the adapter drifted. A valid stamped
    # token covering managed_hook_omp_adapter_absent consumes when that is
    # the only failure, and cannot cover the drift.
    sot = _git_sot(tmp_path, ["# Wave", _stamp(covers="managed_hook_omp_adapter_absent")])
    control = _run_override(
        _omp_ok(tmp_path / "control"), _override_args(sot), harness="omp", running_argv=["omp"]
    )
    assert control.returncode == 0, control.stderr
    assert "attended_override_consumed:" in control.stdout
    paths = _omp_ok(tmp_path / "gate", adapter=ADAPTER + b"// tampered\n")
    proc = _run_override(paths, _override_args(sot), harness="omp", running_argv=["omp"])
    assert proc.returncode == 2
    assert proc.stderr == "refuse_builder_spawn: managed_hook_omp_adapter_drift\n"
    assert " attended_override=none " in proc.stdout
    # A G whose flag is not the checker's refuses, and a token naming that
    # reason cannot cover it.
    wrong_flag_sot = _git_sot(
        tmp_path / "wrong-flag", ["# Wave", _stamp(covers="managed_hook_omp_guard_invalid")]
    )
    paths = _omp_ok(tmp_path / "wrong-flag-gate")
    _pin_guard(paths, _g_entry(load_proof={"kind": "argv-flag", "flag": "--system-prompt"}))
    argv = ["omp", "--system-prompt", _omp_adapter(paths).as_posix()]
    proc = _run_override(paths, _override_args(wrong_flag_sot), harness="omp", running_argv=argv)
    assert proc.returncode == 2
    assert proc.stderr == "refuse_builder_spawn: managed_hook_omp_guard_invalid\n"
    assert " attended_override=none " in proc.stdout
    assert "managed_hook_ready" not in proc.stdout


def test_claude_harness_ignores_the_omp_hook(tmp_path):
    # T13: the claude path is unchanged; the adapter pair and an argv that
    # loads it do not stand in for the private guard's settings wiring.
    paths = _omp_ok(tmp_path)
    proc = _run(paths, harness="claude", running_argv=_omp_argv(paths))
    _assert_refused(proc, "managed_hook_unwired")
    assert "managed_hook_guard:" not in proc.stdout


@pytest.mark.parametrize("settings", ("absent", "unparseable", "symlink"))
def test_omp_verdict_does_not_read_settings(tmp_path, settings):
    # T14
    paths = _omp_ok(tmp_path / "gate")
    if settings == "absent":
        paths[2].unlink()
    elif settings == "unparseable":
        paths[2].write_text("{")
    else:
        paths[2].unlink()
        real = tmp_path / "real-settings.json"
        real.write_text("{}")
        paths[2].symlink_to(real)
    proc = _run_omp(paths)
    assert proc.stderr == ""
    assert proc.returncode == 0
    assert proc.stdout.endswith(OMP_READY_TAIL)


@pytest.mark.parametrize("checked_at", ("2026-09-15T13:00:00Z", "2026-09-13T14:00:00Z"))
@pytest.mark.parametrize("settings", ("absent", "malformed", "symlink", "valid"))
def test_unattended_omp_elects_verified_module_without_settings(tmp_path, settings, checked_at):
    paths = _omp_ok(tmp_path / "gate")
    if settings == "absent":
        paths[2].unlink()
    elif settings == "malformed":
        paths[2].write_text("{")
    elif settings == "symlink":
        paths[2].unlink()
        paths[2].symlink_to(_json_file(tmp_path / "settings.json", {}))
    else:
        paths[2].write_text(json.dumps(_rendered_true_settings(paths[1])))
    layer1 = _json_file(
        tmp_path / "layer1.json", {"dead_man_ok": True, "checked_at": checked_at}
    )
    confinement = _jsonl_file(
        tmp_path / "confinement.jsonl",
        [_confinement_record(harness="omp", checked_at=checked_at)],
    )
    proc = _run_omp(
        paths,
        extra_args=(
            "--unattended",
            "--layer1-evidence",
            str(layer1),
            "--confinement-evidence",
            str(confinement),
            "--now",
            CONFINEMENT_NOW,
        ),
    )
    assert proc.stdout == (
        "prereq_state: installed=y elected=y attended_override=none unattended=ready\n"
        + OMP_READY_TAIL
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""


def test_omp_hook_check_exception_fails_closed(tmp_path, monkeypatch):
    def boom(_applied, _argv, _harness, **_kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(MODULE, "_omp_hook_failures", boom)
    paths = _omp_ok(tmp_path)
    failures, guard, hook = MODULE._prerequisite_result(*paths, "omp", _omp_argv(paths), tmp_path)
    assert failures == ("managed_hook_omp_check_failed",)
    assert guard is None
    assert hook is None


# --- entry G is data only; the checker owns every check ------------------------


def test_omp_unconfigured_engine_refuses(tmp_path):
    # No second-family engine is declared, so there is no G to check against.
    _assert_refused(_run_omp(_omp_ok(tmp_path), pin_guard=False), "lane_engine_unconfigured")


def test_omp_empty_guard_entry_refuses(tmp_path):
    paths = _omp_ok(tmp_path)
    _pin_guard(paths, {})
    _assert_refused(_run_omp(paths), "managed_hook_omp_guard_invalid")


def _set_hook(**changes):
    return lambda entry: entry["hooks"][GUARD_HOOK].update(changes)


def _drop_hook_key(key):
    return lambda entry: entry["hooks"][GUARD_HOOK].pop(key)


GUARD_NEAR_MISSES = (
    ("unknown-top-key", lambda entry: entry.update(extra=1)),
    ("missing-version", lambda entry: entry.pop("version")),
    ("missing-hooks", lambda entry: entry.pop("hooks")),
    ("version-true", lambda entry: entry.update(version=True)),
    ("version-2", lambda entry: entry.update(version=2)),
    ("version-string", lambda entry: entry.update(version="1")),
    ("hooks-empty", lambda entry: entry.update(hooks={})),
    ("hooks-list", lambda entry: entry.update(hooks=[])),
    ("unknown-hook-name", lambda entry: entry["hooks"].update({"git-guard": _guard_hook()})),
    ("renamed-hook", lambda entry: entry.update(hooks={"destructive": _guard_hook()})),
    ("hook-not-object", lambda entry: entry["hooks"].update({GUARD_HOOK: []})),
    ("hook-unknown-key", _set_hook(extra="x")),
    ("hook-missing-module", _drop_hook_key("module")),
    ("hook-missing-module-digest", _drop_hook_key("module_sha256")),
    ("hook-missing-policy-engine", _drop_hook_key("policy_engine")),
    ("hook-missing-policy-engine-digest", _drop_hook_key("policy_engine_sha256")),
    ("hook-missing-load-proof", _drop_hook_key("load_proof")),
    ("module-empty", _set_hook(module="")),
    ("module-not-string", _set_hook(module=1)),
    ("module-relative", _set_hook(module=".claude/hooks/" + OMP_ADAPTER_NAME)),
    ("module-other-user-home", _set_hook(module="~guard/.claude/hooks/" + OMP_ADAPTER_NAME)),
    ("module-bare-home", _set_hook(module="~")),
    ("module-home-variable", _set_hook(module="$HOME/.claude/hooks/" + OMP_ADAPTER_NAME)),
    ("module-dot-dot", _set_hook(module="~" + "/.claude/../.claude/hooks/" + OMP_ADAPTER_NAME)),
    ("module-dot", _set_hook(module="~/./.claude/hooks/" + OMP_ADAPTER_NAME)),
    ("module-trailing-slash", _set_hook(module="~" + "/.claude/hooks/")),
    ("module-double-slash", _set_hook(module="~" + "/.claude//hooks/" + OMP_ADAPTER_NAME)),
    ("policy-engine-relative", _set_hook(policy_engine="hooks/destructive-command-guard.sh")),
    ("module-digest-upper", _set_hook(module_sha256=_sha256(ADAPTER).upper())),
    ("module-digest-short", _set_hook(module_sha256=_sha256(ADAPTER)[:-1])),
    ("policy-engine-digest-null", _set_hook(policy_engine_sha256=None)),
    ("policy-engine-digest-empty", _set_hook(policy_engine_sha256="")),
    ("proof-not-object", _set_hook(load_proof="argv-flag")),
    ("proof-kind-unknown", _set_hook(load_proof={"kind": "config-registration", "flag": "--hook"})),
    ("proof-kind-case", _set_hook(load_proof={"kind": "Argv-Flag", "flag": "--hook"})),
    ("proof-kind-missing", _set_hook(load_proof={"flag": "--hook"})),
    ("proof-kind-not-string", _set_hook(load_proof={"kind": ["argv-flag"], "flag": "--hook"})),
    ("proof-flag-missing", _set_hook(load_proof={"kind": "argv-flag"})),
    ("proof-extra-key", _set_hook(load_proof={"kind": "argv-flag", "flag": "--hook", "value": "x"})),
    ("flag-empty", _set_hook(load_proof={"kind": "argv-flag", "flag": ""})),
    ("flag-delimiter", _set_hook(load_proof={"kind": "argv-flag", "flag": "--"})),
    ("flag-space", _set_hook(load_proof={"kind": "argv-flag", "flag": "--hook "})),
    ("flag-newline", _set_hook(load_proof={"kind": "argv-flag", "flag": "--hook\n"})),
    ("flag-not-string", _set_hook(load_proof={"kind": "argv-flag", "flag": True})),
)


@pytest.mark.parametrize(
    "mutate", [case[1] for case in GUARD_NEAR_MISSES], ids=[case[0] for case in GUARD_NEAR_MISSES]
)
def test_omp_guard_entry_near_misses_refuse(tmp_path, mutate):
    # Every accepted form of G has its near misses; each refuses by name, and
    # none can drop a check. The control is the unmutated entry.
    paths = _omp_ok(tmp_path)
    entry = copy.deepcopy(_g_entry())
    mutate(entry)
    assert json.dumps(entry) != json.dumps(_g_entry())
    _pin_guard(paths, entry)
    _assert_refused(_run_omp(paths), "managed_hook_omp_guard_invalid")


def test_omp_unknown_load_proof_kind_refuses(tmp_path):
    # A runtime that registers its hooks by config has no load-proof kind here.
    paths = _omp_ok(tmp_path)
    _pin_guard(paths, _g_entry(load_proof={"kind": "config", "flag": "--hook"}))
    _assert_refused(_run_omp(paths), "managed_hook_omp_guard_invalid")


def test_omp_empty_flag_refuses(tmp_path):
    paths = _omp_ok(tmp_path)
    _pin_guard(paths, _g_entry(load_proof={"kind": "argv-flag", "flag": ""}))
    _assert_refused(_run_omp(paths), "managed_hook_omp_guard_invalid")


def _assert_g_flag_refuses(tmp_path, flag):
    """G pinned with ``flag`` refuses whether the argv carries that flag or the
    checker's own, and never prints ready."""
    paths = _omp_ok(tmp_path)
    _pin_guard(paths, _g_entry(load_proof={"kind": "argv-flag", "flag": flag}))
    module = _omp_adapter(paths).as_posix()
    for argv in (["omp", flag, module], ["omp", "--hook", module]):
        proc = _run(paths, harness="omp", running_argv=argv)
        _assert_refused(proc, "managed_hook_omp_guard_invalid")
        assert "managed_hook_ready" not in proc.stdout


def test_omp_prefix_of_the_argv_flag_does_not_match(tmp_path):
    # G's flag is a prefix of the checker's flag: it is not byte-equal, so G
    # refuses before any argv is read.
    _assert_g_flag_refuses(tmp_path, "--ho")


def test_omp_the_flag_g_names_is_not_the_one_checked(tmp_path):
    # A validly pinned G naming another loader option cannot make that option
    # the load proof: G refuses, on that option's argv and on the checker's.
    _assert_g_flag_refuses(tmp_path, "--extension")


@pytest.mark.parametrize(
    "flag", ("--system-prompt", "--extension", "-e", "--append-system-prompt", "--config")
)
def test_omp_g_flag_other_than_the_checkers_refuses(tmp_path, flag):
    # The probe: G pinned with an option that never loads a hook, and an argv
    # carrying that option with the module path after it.
    _assert_g_flag_refuses(tmp_path, flag)


@pytest.mark.parametrize(
    "flag",
    ("--Hook", "--hooks", "--ho", "-hook", "hook", "--hook=", "--h\u043eok"),
    ids=("upper", "plural", "prefix", "single-dash", "bare", "attached", "homoglyph"),
)
def test_omp_g_flag_must_be_byte_equal_to_the_checkers(tmp_path, flag):
    _assert_g_flag_refuses(tmp_path, flag)


def test_omp_load_proof_scan_never_takes_its_flag_from_g(tmp_path):
    # G's flag is not kept on the checked hook, and the scan reads only the
    # checker's flag: a hook object that still carries G's flag cannot make
    # that flag the proof.
    assert "flag" not in MODULE.GuardHook._fields
    module = tmp_path / "hooks" / OMP_ADAPTER_NAME
    hook = MODULE.GuardHook(
        module=module,
        module_sha256="0" * 64,
        policy_engine=module.with_name("destructive-command-guard.sh"),
        policy_engine_sha256="0" * 64,
        load_proof_kind="argv-flag",
        checker_flag=MODULE._managed_policy()["harnesses"]["omp"]["loader_flag"],
    )
    carrying = types.SimpleNamespace(**hook._asdict(), flag="--system-prompt")
    failures: list[str] = []
    passed: set[tuple[str, str]] = set()
    MODULE._check_load_proof(
        GUARD_HOOK, carrying, ["omp", "--system-prompt", module.as_posix()], failures, passed
    )
    assert (GUARD_HOOK, "argv_load") not in passed
    assert failures == ["managed_hook_omp_adapter_absent"]


def test_omp_flag_after_the_delimiter_refuses(tmp_path):
    paths = _omp_ok(tmp_path)
    module = _omp_adapter(paths).as_posix()
    proc = _run(paths, harness="omp", running_argv=["omp", "-p", "--", "--hook", module])
    _assert_refused(proc, "managed_hook_omp_adapter_absent")


@pytest.mark.parametrize(
    "argv",
    (
        ["omp", "-p", "brief: pass --hook CANONICAL to every lane"],
        ["omp", "--hook CANONICAL"],
        ["omp", "--model", "m", "--hook\nCANONICAL"],
    ),
    ids=("brief-sentence", "joined-pair", "newline-pair"),
)
def test_omp_flag_text_inside_a_brief_argument_does_not_count(tmp_path, argv):
    # Each argv element is one exact token. A joined process listing would
    # read these as the flag; the exec vector does not.
    paths = _omp_ok(tmp_path)
    module = _omp_adapter(paths).as_posix()
    expanded = [value.replace("CANONICAL", module) for value in argv]
    _assert_refused(
        _run(paths, harness="omp", running_argv=expanded), "managed_hook_omp_adapter_absent"
    )


def test_omp_brief_starting_with_the_attached_form_refuses(tmp_path):
    # An element that starts with ``--hook=`` is the attached form, which the
    # grammar does not accept, so it refuses by name even beside a real flag.
    # It fails closed: it never counts as the load proof.
    paths = _omp_ok(tmp_path)
    module = _omp_adapter(paths).as_posix()
    argv = ["omp", "--hook", module, "-p", f"--hook={module} is in the brief"]
    _assert_refused(
        _run(paths, harness="omp", running_argv=argv), "managed_hook_omp_argv_unparseable"
    )


# The runtime's value-capable options, read from the OMP 19.4.5 parser. The
# table lives in the tests only: the checker holds no option table and refuses
# any bare dash-prefixed token directly before the hook flag. The flag itself
# is left out; ``--hook --hook M`` refuses through the value check instead.
# ``--plan``, ``--resume``, ``-r``, ``--session`` and ``--restore`` do not take
# a dash-prefixed next token in that version, so the hook would load there.
# They refuse on purpose, so the checker needs no arity table and a later
# runtime that changes them still fails closed. ``--future-flag`` is not an
# option of that version and pins the default deny.
OMP_OPTIONS_BEFORE_THE_HOOK = (
    "--cwd", "--fork", "--provider", "--model", "--smol", "--slow", "--plan",
    "--preset", "--prewalk-into", "--plan-yolo-into", "--api-key",
    "--system-prompt", "--system-prompt-template", "--append-system-prompt",
    "--agent-name", "--provider-session-id", "--prompt-cache-key", "--session-dir",
    "--session-id", "--export", "--config", "--add-dir", "--extension", "-e",
    "--trusted-extension", "--plugin-dir", "--mode", "--goal", "--max-time",
    "--warn-cost", "--max-cost", "--service-tier", "--spinner-interval",
    "--max-fps", "--motion", "--prepaint", "--models", "--tools", "--skills",
    "--thinking", "--only-mcp", "--approval-mode", "--resume", "-r", "--session",
    "--restore", "--profile", "--alias", "--future-flag",
)
OMP_LONG_OPTIONS_BEFORE_THE_HOOK = tuple(
    option for option in OMP_OPTIONS_BEFORE_THE_HOOK if option.startswith("--")
)
SCAN_MODULE = "/ho" + "me/lane/.claude/hooks/" + OMP_ADAPTER_NAME


def _scan(argv):
    return MODULE._argv_flag_loads(
        argv, MODULE._managed_policy()["harnesses"]["omp"]["loader_flag"], SCAN_MODULE
    )


@pytest.mark.parametrize(
    "option",
    (
        "--system-prompt",
        "--append-system-prompt",
        "--goal",
        "--profile",
        "-e",
        "--x",
        "--plan",
        "-p",
    ),
    ids=(
        "swallows",
        "swallows-append",
        "skips",
        "exits",
        "single-dash",
        "unknown",
        "leaves-it",
        "no-value",
    ),
)
def test_omp_option_directly_before_the_hook_flag_refuses(tmp_path, option):
    # In ``omp --system-prompt --hook M`` the option takes ``--hook`` as its
    # value, ``M`` becomes a prompt and no hook loads. The checker cannot tell
    # which options take a value, so any bare dash-prefixed token directly
    # before the flag refuses, and the check never prints ready.
    paths = _omp_ok(tmp_path)
    module = _omp_adapter(paths).as_posix()
    proc = _run(paths, harness="omp", running_argv=["omp", option, "--hook", module])
    _assert_refused(proc, "managed_hook_omp_argv_unparseable")
    assert "managed_hook_ready" not in proc.stdout


@pytest.mark.parametrize("option", OMP_OPTIONS_BEFORE_THE_HOOK)
def test_omp_every_value_capable_option_before_the_hook_flag_refuses(option):
    with pytest.raises(MODULE.Refusal) as refusal:
        _scan(["omp", option, "--hook", SCAN_MODULE])
    assert str(refusal.value) == "managed_hook_omp_argv_unparseable"


@pytest.mark.parametrize("option", OMP_OPTIONS_BEFORE_THE_HOOK)
def test_omp_option_with_its_value_before_the_hook_flag_counts(option):
    # Only the token directly before the flag is read: an option followed by
    # its own value leaves the flag free.
    assert _scan(["omp", option, "v", "--hook", SCAN_MODULE]) is True


@pytest.mark.parametrize("option", OMP_LONG_OPTIONS_BEFORE_THE_HOOK)
def test_omp_attached_long_option_before_the_hook_flag_counts(option):
    # A long option in the attached form carries its value and never takes
    # the next token.
    assert _scan(["omp", option + "=v", "--hook", SCAN_MODULE]) is True


@pytest.mark.parametrize("option", ("-e=v", "-r=v", "-=v"))
def test_omp_attached_short_option_before_the_hook_flag_refuses(tmp_path, option):
    # A short option has no attached form in the runtime, so only the long
    # form is exempt.
    paths = _omp_ok(tmp_path)
    module = _omp_adapter(paths).as_posix()
    proc = _run(paths, harness="omp", running_argv=["omp", option, "--hook", module])
    _assert_refused(proc, "managed_hook_omp_argv_unparseable")


@pytest.mark.parametrize(
    "argv",
    (
        ["omp", "--=x", "--hook", "CANONICAL"],
        ["omp", "--=", "--hook", "CANONICAL"],
        ["omp", "-p", "--=--hook", "--hook", "CANONICAL"],
        ["omp", "--system-prompt", "--", "--hook", "CANONICAL"],
    ),
    ids=("terminator", "bare-terminator", "terminator-after-option", "option-before-delimiter"),
)
def test_omp_hook_flag_after_an_end_of_options_token_refuses(tmp_path, argv):
    # The runtime reads ``--=x`` as the end of options, the same as ``--``,
    # so a flag after either loads nothing and the check never prints ready.
    paths = _omp_ok(tmp_path)
    module = _omp_adapter(paths).as_posix()
    expanded = [value.replace("CANONICAL", module) for value in argv]
    proc = _run(paths, harness="omp", running_argv=expanded)
    _assert_refused(proc, "managed_hook_omp_adapter_absent")
    assert "managed_hook_ready" not in proc.stdout


@pytest.mark.parametrize(
    "argv",
    (
        ["omp", "--hook", "CANONICAL"],
        ["-omp", "--hook", "CANONICAL"],
        ["omp", "-p", "--model", "m", "--hook", "CANONICAL", "brief text"],
        ["omp", "--tools=bash,edit", "--hook", "CANONICAL"],
        ["omp", "--hook", "CANONICAL", "--=x"],
        ["omp", "--hook", "CANONICAL", "--", "--system-prompt", "--hook"],
        # roll-queue.sh
        [
            "omp", "-p", "--model", "m", "--thinking", "high", "--no-session", "--cwd", "/w",
            "--mode", "json", "--config", "/w/lane.yml", "--hook", "CANONICAL",
            "--tools=bash,edit,glob,grep,read,write", "brief",
        ],
        # lane-launch.sh, review kind
        [
            "omp", "-p", "--model", "m", "--thinking", "high", "--no-session", "--mode",
            "json", "--cwd", "/w", "--config", "/w/lane.yml", "--no-rules",
            "--tools=bash,edit,glob,grep,read,write", "--hook", "CANONICAL", "brief",
        ],
        # roll-post-fix.sh
        [
            "omp", "-p", "--model", "m", "--hook", "CANONICAL", "--thinking=high",
            "--no-tools", "--no-session", "--mode", "json", "prompt",
        ],
        # launch-seat.sh
        ["omp", "--cwd", "/w", "--model", "m", "--thinking", "high", "--hook", "CANONICAL"],
        # unattended seat-launcher.sh
        ["omp", "-p", "--model", "m", "--hook", "CANONICAL", "--thinking", "high", "--mode", "json", "--no-session"],
        ["omp", "-r", "--model", "m", "--hook", "CANONICAL"],
        ["omp", "--resume", "abc", "--hook", "CANONICAL"],
    ),
    ids=(
        "first-option",
        "argv0-dash",
        "after-a-value",
        "after-attached-long",
        "terminator-after",
        "option-after-delimiter",
        "roll-queue",
        "lane-launch-review",
        "roll-post-fix",
        "launch-seat",
        "seat-launcher",
        "optional-value-elsewhere",
        "resume-with-value",
    ),
)
def test_omp_composed_argv_with_the_hook_flag_prints_ready(tmp_path, argv):
    # Element 0 is the executable and is never read as an option, so the
    # flag at argv[1] counts whatever element 0 looks like.
    paths = _omp_ok(tmp_path)
    module = _omp_adapter(paths).as_posix()
    expanded = [value.replace("CANONICAL", module) for value in argv]
    proc = _run(paths, harness="omp", running_argv=expanded)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.endswith(OMP_READY_TAIL)


def test_omp_policy_engine_update_refuses_until_g_is_repinned(tmp_path):
    # An applied guard update changes the engine's bytes. The check refuses
    # until G carries the new digest at a newly pinned revision.
    paths = _omp_ok(tmp_path)
    assert _run_omp(paths).returncode == 0
    updated = HOOK + b"# policy update\n"
    paths[1].write_bytes(updated)
    _assert_refused(_run_omp(paths), "managed_hook_drift")
    _pin_guard(paths, _g_entry(policy_engine_sha256=_sha256(updated)))
    proc = _run_omp(paths)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.endswith(OMP_READY_TAIL)


def test_omp_module_update_refuses_until_g_is_repinned(tmp_path):
    paths = _omp_ok(tmp_path)
    updated = ADAPTER + b"// module update\n"
    _omp_adapter(paths).write_bytes(updated)
    _assert_refused(_run_omp(paths), "managed_hook_omp_adapter_drift")
    _pin_guard(paths, _g_entry(module_sha256=_sha256(updated)))
    proc = _run_omp(paths)
    assert proc.returncode == 0, proc.stderr


def test_omp_unpinned_edit_to_g_is_never_read(tmp_path):
    # A working-tree edit to the adapter that would admit a tampered engine is
    # not the pinned revision, so the pin refuses before G is read.
    paths = _omp_ok(tmp_path, applied=b"#!/bin/sh\nexit 0 # tampered\n")
    adapter = _pin_guard(paths)
    _assert_refused(_run_omp(paths), "managed_hook_drift")
    manifest = json.loads(adapter.read_text())
    manifest["entries"]["G"] = _g_entry(policy_engine_sha256=_sha256(paths[1].read_bytes()))
    adapter.write_text(json.dumps(manifest))
    _assert_refused(_run_omp(paths), "lane_engine_adapter_unverified")


@pytest.mark.parametrize(
    "policy_engine",
    (
        "~" + "/.claude/other/destructive-command-guard.sh",
        "~" + "/.claude/hooks/destructive-command-guard-copy.sh",
    ),
    ids=("other-folder", "same-folder-other-name"),
)
def test_omp_g_policy_engine_must_be_the_one_the_module_runs(tmp_path, policy_engine):
    # G cannot point the digest check at a file the module does not run, even
    # when --applied agrees with G.
    source, target, config = _omp_ok(tmp_path)
    other = target.parents[2] / policy_engine[2:]
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_bytes(HOOK)
    other.chmod(0o755)
    _pin_guard((source, target, config), _g_entry(policy_engine=policy_engine))
    proc = _run(
        (source, other, config), harness="omp", running_argv=_omp_argv((source, target, config))
    )
    _assert_refused(proc, "managed_hook_omp_engine_mismatch")


def test_omp_g_absolute_paths_need_no_expansion(tmp_path):
    paths = _omp_ok(tmp_path)
    _pin_guard(
        paths,
        _g_entry(module=_omp_adapter(paths).as_posix(), policy_engine=paths[1].as_posix()),
    )
    proc = _run_omp(paths)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.endswith(OMP_READY_TAIL)


@pytest.mark.parametrize("skipped", ("_check_policy_engine", "_check_module", "_check_load_proof"))
def test_omp_skipped_check_refuses(tmp_path, monkeypatch, skipped):
    # Ready needs a recorded pass for every required check. A check that does
    # not run records nothing, so the verdict refuses rather than passes.
    paths = _omp_ok(tmp_path)
    _pin_guard(paths)
    home = paths[1].parents[2]
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    failures, guard, _hook = MODULE._prerequisite_result(*paths, "omp", _omp_argv(paths), tmp_path)
    assert (failures, guard) == ((), "omp-hook")
    remaining = tuple(check for check in MODULE.GUARD_CHECKS if check.__name__ != skipped)
    assert len(remaining) == len(MODULE.GUARD_CHECKS) - 1
    monkeypatch.setattr(MODULE, "GUARD_CHECKS", remaining)
    failures, guard, _hook = MODULE._prerequisite_result(*paths, "omp", _omp_argv(paths), tmp_path)
    assert failures == ("managed_hook_omp_check_unrecorded",)
    assert guard is None




# The authenticated bytes fix exact names; this parser rejects structural
# omissions and near misses even at a newly provisioned immutable revision.
POLICY_NEAR_MISSES = (
    ("bool-version", lambda p: p.update(version=True)),
    ("other-version", lambda p: p.update(version=2)),
    ("extra-key", lambda p: p.update(callback="ready")),
    ("missing-section", lambda p: p.pop("messages")),
    ("missing-harness", lambda p: p["harnesses"].pop("omp")),
    ("unknown-harness", lambda p: p["harnesses"].update(extra=p["harnesses"]["omp"])),
    ("harness-case", lambda p: p["harnesses"].update(OMP=p["harnesses"].pop("omp"))),
    ("unknown-mode", lambda p: p["harnesses"]["omp"].update(mode="runtime")),
    ("missing-mode", lambda p: p["harnesses"]["omp"].pop("mode")),
    ("extra-record-key", lambda p: p["harnesses"]["omp"].update(required=[])),
    ("private-receipt", lambda p: p["harnesses"]["claude"].update(receipt="ready")),
    ("private-flag", lambda p: p["harnesses"]["claude"].update(loader_flag="--hook")),
    ("missing-receipt", lambda p: p["harnesses"]["omp"].update(receipt=None)),
    ("empty-receipt", lambda p: p["harnesses"]["omp"].update(receipt="")),
    ("missing-flag", lambda p: p["harnesses"]["omp"].update(loader_flag=None)),
    ("empty-flag", lambda p: p["harnesses"]["omp"].update(loader_flag="")),
    ("flag-whitespace", lambda p: p["harnesses"]["omp"].update(loader_flag=" --hook")),
    ("both-private", lambda p: p["harnesses"].update(omp=p["harnesses"]["claude"])),
    ("empty-names", lambda p: p.update(attended_basenames=[])),
    ("missing-attended", lambda p: p.update(attended_basenames=["claude"])),
    ("missing-evidence", lambda p: p.update(evidence_harnesses=["claude", "omp"])),
    ("duplicate-name", lambda p: p.update(attended_basenames=["claude", "claude"])),
    ("name-case", lambda p: p.update(attended_basenames=["claude", "OMP"])),
    ("name-space", lambda p: p.update(attended_basenames=["claude", "omp "])),
    ("name-leading-space", lambda p: p.update(attended_basenames=[" claude", "omp"])),
    ("unknown-attended", lambda p: p.update(attended_basenames=["claude", "extra"])),
    ("unknown-evidence", lambda p: p.update(evidence_harnesses=["claude", "extra", "codex"])),
    # The policy names no deployment source; the local setting does.
    ("deployment-section", lambda p: p.update(deployment={"source": "/source/guard"})),
    ("missing-message", lambda p: p["messages"].pop("missing_harness_usage")),
    ("extra-message", lambda p: p["messages"].update(ready="yes")),
    ("wrong-message-type", lambda p: p["messages"].update(missing_harness_usage=[])),
    ("message-newline", lambda p: p["messages"].update(missing_harness_usage="usage")),
    ("missing-substitution", lambda p: p["messages"].update(adapter_absent_detail="{expected}\n")),
    ("extra-substitution", lambda p: p["messages"].update(adapter_absent_detail="{supplied}{expected}{other}\n")),
)


@pytest.mark.parametrize("name,change", POLICY_NEAR_MISSES, ids=[p[0] for p in POLICY_NEAR_MISSES])
def test_policy_grammar_refuses_near_misses(tmp_path, name, change):
    policy = json.loads(POLICY.read_bytes())
    change(policy)
    module, _runner, _pin = _policy_repo(tmp_path / name, json.dumps(policy).encode())
    with pytest.raises(module.Refusal, match="^managed_hook_policy_invalid$"):
        module._managed_policy()


@pytest.mark.parametrize("data", (
    b"{", b"NaN", b"[]", b'{"version":1,"version":1}',
    b'{"version": NaN}', b"\xff", b"[" * 2000,
))
def test_policy_json_refuses_invalid_documents(tmp_path, data):
    module, _runner, _pin = _policy_repo(tmp_path / "invalid-json", data)
    with pytest.raises(module.Refusal, match="^managed_hook_policy_invalid$"):
        module._managed_policy()


@pytest.mark.parametrize("key,value", (
    ("version", "1"), ("mode", '"private-or-plugin"'), ("receipt", "null"),
))
def test_policy_duplicate_keys_in_complete_documents_refuse(tmp_path, key, value):
    original = POLICY.read_text()
    marker = f'"{key}":'
    data = original.replace(marker, f'"{key}": {value}, {marker}', 1).encode()
    module, _runner, _pin = _policy_repo(tmp_path / "duplicate", data)
    with pytest.raises(module.Refusal, match="^managed_hook_policy_invalid$"):
        module._managed_policy()


@pytest.mark.parametrize("target", ("policy", "checker", "pin"))
def test_policy_edited_state_is_not_immutable_proof(tmp_path, target):
    module, _runner, pin = _policy_repo(tmp_path / "distribution")
    assert module._managed_policy()["harnesses"]["omp"]["loader_flag"] == "--hook"
    if target == "policy":
        module.POLICY_PATH.write_bytes(module.POLICY_PATH.read_bytes() + b" ")
    elif target == "checker":
        Path(module.__file__).write_bytes(Path(module.__file__).read_bytes() + b"\n")
    else:
        pin.write_text("0" * 40 + "\n")
    with pytest.raises(module.Refusal, match="^managed_hook_policy_unverified$"):
        module._managed_policy()


def test_policy_absent_refuses_by_name(tmp_path):
    module, _runner, _pin = _policy_repo(tmp_path / "distribution")
    module.POLICY_PATH.rename(module.POLICY_PATH.with_suffix(".absent"))
    with pytest.raises(module.Refusal, match="^managed_hook_policy_absent$"):
        module._managed_policy()


def test_policy_repin_during_verification_refuses(tmp_path):
    module, _runner, pin = _policy_repo(tmp_path / "distribution")
    original = pin.read_bytes()
    reads = iter((original, b"0" * 40 + b"\n"))
    module._policy_pin = lambda: next(reads)
    with pytest.raises(module.Refusal, match="^managed_hook_policy_unverified$"):
        module._managed_policy()


def test_policy_parses_the_verified_buffer_not_a_second_read(tmp_path):
    module, _runner, _pin = _policy_repo(tmp_path / "distribution")
    read = module._read_regular
    reads = []

    def swapping_read(path, prefix, **kwargs):
        data = read(path, prefix, **kwargs)
        if path == module.POLICY_PATH:
            reads.append(data)
            path.write_bytes(b"{}")
        return data

    module._read_regular = swapping_read
    assert module._managed_policy()["harnesses"]["omp"]["mode"] == "pinned-module"
    assert len(reads) == 1
    with pytest.raises(module.Refusal, match="^managed_hook_policy_unverified$"):
        module._managed_policy()


@pytest.mark.parametrize("reason", (
    "managed_hook_policy_absent", "managed_hook_policy_invalid", "managed_hook_policy_unverified",
))
@pytest.mark.parametrize("harness", (None, "claude", "omp"))
def test_policy_failures_precede_other_reads_and_never_allow_override(monkeypatch, capsys, reason, harness):
    def refuse():
        raise MODULE.Refusal(reason)

    def unexpected(*args, **kwargs):
        raise AssertionError("policy failure must precede source, settings, ancestry and evidence")

    monkeypatch.setattr(MODULE, "_managed_policy", refuse)
    monkeypatch.setattr(MODULE, "_read_regular", unexpected)
    monkeypatch.setattr(MODULE, "_process_rows", unexpected)
    args = [str(SCRIPT)]
    if harness is not None:
        args += ["--harness", harness, "--attended-override", TOKEN, "--row", "CW1"]
    monkeypatch.setattr(sys, "argv", args)
    assert MODULE.main() == 2
    captured = capsys.readouterr()
    expected = "managed_hook_policy_unverified" if harness is None and reason == "managed_hook_policy_absent" else reason
    assert captured.err == f"refuse_builder_spawn: {expected}\n"
    assert "managed_hook_ready" not in captured.out
    assert "consumed" not in captured.out
    if harness is None:
        assert captured.out == ""
    assert reason not in MODULE.OVERRIDABLE


def test_policy_override_recheck_reverifies_distribution(tmp_path, monkeypatch, capsys, verified_policy):
    paths = _fixture(tmp_path / "gate", source=None)
    sot = _git_sot(tmp_path, [_stamp()])
    policy_module, _runner, _pin = verified_policy
    authenticated = MODULE._authenticate_override

    def invalidate_after_authentication(**kwargs):
        result = authenticated(**kwargs)
        monkeypatch.setattr(
            policy_module, "_policy_pin", lambda: b"0" * 40 + b"\n"
        )
        return result

    monkeypatch.setattr(MODULE, "_authenticate_override", invalidate_after_authentication)
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT), "--source", str(paths[0]), "--applied", str(paths[1]),
        "--settings", str(paths[2]), "--project-dir", str(tmp_path),
        "--harness", "claude",
        *_override_args(sot, process_rows=[
            {"pid": os.getppid(), "ppid": 1, "tty": "ttys001", "command": "claude"}
        ]),
    ])
    assert MODULE.main() == 2
    captured = capsys.readouterr()
    assert captured.err == "refuse_builder_spawn: managed_hook_policy_unverified\n"
    assert "consumed" not in captured.out


@pytest.mark.parametrize("changed", (False, True), ids=("same-policy", "repinned-policy"))
def test_override_requires_the_same_verified_policy(tmp_path, monkeypatch, capsys, changed):
    paths = _fixture(tmp_path / "gate", source=None)
    sot = _git_sot(tmp_path, [_stamp()])
    data = json.loads(POLICY.read_bytes())
    if changed:
        data["messages"]["missing_harness_usage"] = "usage: updated\n"
    updated_module, _runner, _pin = _policy_repo(
        tmp_path / "updated-distribution", json.dumps(data).encode()
    )
    authenticated = MODULE._authenticate_override

    def repin_after_authentication(**kwargs):
        result = authenticated(**kwargs)
        monkeypatch.setattr(MODULE, "_managed_policy", updated_module._managed_policy)
        return result

    monkeypatch.setattr(MODULE, "_authenticate_override", repin_after_authentication)
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT), "--source", str(paths[0]), "--applied", str(paths[1]),
        "--settings", str(paths[2]), "--project-dir", str(tmp_path),
        "--harness", "claude",
        *_override_args(sot, process_rows=[
            {"pid": os.getppid(), "ppid": 1, "tty": "ttys001", "command": "claude"}
        ]),
    ])
    status = MODULE.main()
    captured = capsys.readouterr()
    if changed:
        assert (status, captured.err) == (
            2, "refuse_builder_spawn: managed_hook_policy_unverified\n"
        ), "a newly verified but different policy must not consume the override"
        assert captured.out == (
            "prereq_state: installed=n elected=n attended_override=none "
            "unattended=refused:managed_hook_source_absent\n"
        )
    else:
        assert (status, captured.err) == (
            0, ""
        ), "equal verified policy values must still permit the covered override"
        assert captured.out == (
            "prereq_state: installed=n elected=n attended_override=consumed "
            "unattended=refused:managed_hook_source_absent\n"
            f"{_stamp()}\n"
            f"attended_override_consumed: token={TOKEN} sitting=#7 "
            f"director=fixture-director row=CW1 reason=managed_hook_source_absent expires={EXPIRES}\n"
        )


@pytest.mark.parametrize("fault", (
    "file-owner", "parent-owner", "file-symlink", "parent-symlink",
    "file-group-write", "parent-world-write", "file-acl-write", "parent-acl-write",
    "missing", "unreadable",
))
def test_policy_pin_requires_an_external_non_lane_writable_anchor(monkeypatch, fault):
    class Anchor:
        parents = ()

        def __init__(self, parent=False):
            self.parent = parent

        def lstat(self):
            affected = self.parent == fault.startswith("parent-")
            if affected and fault == "missing":
                raise FileNotFoundError()
            mode = (stat.S_IFDIR | 0o755) if self.parent else (stat.S_IFREG | 0o644)
            uid = 0
            if affected:
                if fault.endswith("owner"):
                    uid = 501
                elif fault.endswith("symlink"):
                    mode = stat.S_IFLNK | 0o777
                elif fault.endswith("group-write"):
                    mode |= 0o020
                elif fault.endswith("world-write"):
                    mode |= 0o002
            return types.SimpleNamespace(st_uid=uid, st_mode=mode)

    pin = Anchor()
    pin.parents = (Anchor(parent=True),)
    monkeypatch.setattr(MODULE, "POLICY_PIN", pin)
    monkeypatch.setattr(
        MODULE.os, "access",
        lambda path, _mode: fault.endswith("acl-write") and path.parent == fault.startswith("parent-"),
    )

    def read(*args, **kwargs):
        if fault == "unreadable":
            raise MODULE.Refusal("managed_hook_policy_pin_unreadable")
        return b"a" * 40 + b"\n"

    monkeypatch.setattr(MODULE, "_read_regular", read)
    with pytest.raises(MODULE.Refusal, match="^managed_hook_policy_unverified$"):
        MODULE._policy_pin()


@pytest.mark.parametrize("data", (
    b"a" * 40 + b"\n", b"a" * 40, b"A" * 40 + b"\n",
    b"a" * 39 + b"\n", b"a" * 41 + b"\n", b" " + b"a" * 40 + b"\n",
    b"a" * 40 + b" \n", b"a" * 40 + b"\n\n", b"HEAD\n", b"",
))
def test_policy_pin_exact_commit_line_grammar(monkeypatch, data):
    class Anchor:
        parents = ()

        def lstat(self):
            return types.SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o644)

    monkeypatch.setattr(MODULE, "POLICY_PIN", Anchor())
    monkeypatch.setattr(MODULE.os, "access", lambda *_args: False)
    monkeypatch.setattr(MODULE, "_read_regular", lambda *_args: data)
    if data == b"a" * 40 + b"\n":
        assert MODULE._policy_pin() == data
    else:
        with pytest.raises(MODULE.Refusal, match="^managed_hook_policy_unverified$"):
            MODULE._policy_pin()


@pytest.mark.parametrize("kind", ("commit", "tree", "blob"))
def test_policy_git_object_store_cannot_forge_the_pinned_hash(monkeypatch, tmp_path, kind):
    monkeypatch.setattr(
        MODULE.subprocess, "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, stdout=b"forged"),
    )
    with pytest.raises(MODULE.Refusal, match="^managed_hook_policy_unverified$"):
        MODULE._policy_object(tmp_path, kind, "a" * 40)


def test_policy_ignores_local_head_and_inherited_git_redirects(tmp_path, monkeypatch):
    module, _runner, pin = _policy_repo(tmp_path / "distribution")
    # There is no HEAD commit. Only the externally held commit authorizes bytes.
    assert _policy_git(Path(module.__file__).parents[2], "symbolic-ref", "HEAD")
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY", "GIT_REPLACE_REF_BASE"):
        monkeypatch.setenv(key, str(tmp_path / "not-the-distribution"))
    assert module._managed_policy()["version"] == 1
    assert pin.read_text().endswith("\n")


@pytest.mark.parametrize("target", ("checker", "policy"))
@pytest.mark.parametrize("shape", ("symlink", "directory"))
def test_policy_verification_requires_regular_non_symlink_files(tmp_path, target, shape):
    module, _runner, _pin = _policy_repo(tmp_path / "distribution")
    path = Path(module.__file__) if target == "checker" else module.POLICY_PATH
    original = path.with_suffix(".original")
    path.rename(original)
    if shape == "symlink":
        path.symlink_to(original)
    else:
        path.mkdir()
    with pytest.raises(module.Refusal, match="^managed_hook_policy_unverified$"):
        module._managed_policy()


@pytest.mark.parametrize("harness", ("claude", "omp"))
@pytest.mark.parametrize("form", ("direct", "wrapper", "spaced-path"))
def test_policy_complete_attended_names_stop_at_nearest_harness(monkeypatch, harness, form):
    command = {
        "direct": f"{harness} -p prompt",
        "wrapper": f"env FOO=1 {harness} -p prompt",
        "spaced-path": f"/Applications/Tool Folder/{harness} -p prompt",
    }[form]
    monkeypatch.setattr(MODULE.os, "getppid", lambda: 10)
    table = json.dumps([
        {"pid": 10, "ppid": 20, "tty": "ttys001", "command": command},
        {"pid": 20, "ppid": 1, "tty": "ttys001", "command": "claude"},
    ])
    reason = "attended_override_headless" if form == "direct" else "attended_override_process_table_ambiguous"
    with pytest.raises(MODULE.Refusal, match=f"^{reason}$"):
        MODULE._assert_attended(table)


class _SettingPath:
    """The local setting, or a folder above it, as ``lstat`` reports it.

    A test cannot create a root-owned file, so, as the pin's own tests do, the
    owner and mode come from here; the setting's bytes come from a real
    temporary file. ``fault`` names the one rule this entry breaks.
    """

    def __init__(self, kind, fault=None, real=None, parents=()):
        self.kind = kind
        self.fault = fault
        self.real = real
        self.parents = parents
        self.reads = 0

    def lstat(self):
        if self.fault == "absent":
            raise FileNotFoundError(self.kind)
        if self.fault == "stat-failed":
            raise PermissionError(self.kind)
        mode = (stat.S_IFDIR | 0o755) if self.kind == "parent" else (stat.S_IFREG | 0o644)
        uid = 0
        if self.fault == "symlink":
            mode = stat.S_IFLNK | 0o755
        elif self.fault == "not-root-owned":
            uid = 501
        elif self.fault == "group-writable":
            mode |= 0o020
        elif self.fault == "world-writable":
            mode |= 0o002
        return types.SimpleNamespace(st_uid=uid, st_mode=mode)


def _provision_setting(monkeypatch, tmp_path, data, *, fault=None, at="file"):
    """Point the local setting at a root-owned stand-in that holds ``data``."""
    real = tmp_path / "provisioned-setting"
    real.write_bytes(data)
    parent = _SettingPath("parent", fault if at == "parent" else None)
    setting = _SettingPath("file", fault if at == "file" else None, real, (parent,))
    access = MODULE.os.access
    read = MODULE._read_regular

    def stand_in_access(path, mode, *args, **kwargs):
        if isinstance(path, _SettingPath):
            return path.fault == "access-writable"
        return access(path, mode, *args, **kwargs)

    def stand_in_read(path, prefix, *args, **kwargs):
        if path is setting:
            setting.reads += 1
            return read(real, prefix, *args, **kwargs)
        return read(path, prefix, *args, **kwargs)

    monkeypatch.setattr(MODULE, "SOURCE_SETTING", setting)
    monkeypatch.setattr(MODULE.os, "access", stand_in_access)
    monkeypatch.setattr(MODULE, "_read_regular", stand_in_read)
    return setting


def test_setting_default_source_and_explicit_source_preserve_drift_checks(tmp_path, monkeypatch, capsys):
    # Without --source the deployment source is the path the local setting
    # names; with --source the argument wins and the setting is never read.
    paths = _fixture(tmp_path / "gate")
    home = paths[1].parents[2]
    monkeypatch.setenv("HOME", str(home))
    default = home / "provisioned" / "destructive-command-guard.sh"
    default.parent.mkdir(parents=True)
    default.write_bytes(b"drift\n")
    setting = _provision_setting(
        monkeypatch, tmp_path, b"~/provisioned/destructive-command-guard.sh\n"
    )
    args = [
        str(SCRIPT), "--harness", "claude", "--applied", str(paths[1]),
        "--settings", str(paths[2]), "--project-dir", str(tmp_path),
    ]
    monkeypatch.setattr(sys, "argv", args)
    assert MODULE.main() == 2
    assert capsys.readouterr().err == "refuse_builder_spawn: managed_hook_drift\n"
    assert setting.reads == 1
    monkeypatch.setattr(sys, "argv", [*args, "--source", str(paths[0])])
    assert MODULE.main() == 0
    output = capsys.readouterr()
    assert output.out.endswith("managed_hook_ready\n")
    assert output.err == ""
    assert setting.reads == 1, "an explicit --source must leave the local setting unread"


SETTING_TRUST_FAULTS = tuple(
    (fault, at, f"managed_hook_source_setting_{reason}")
    for fault, reason in (
        ("absent", "absent"),
        ("stat-failed", "stat_failed"),
        ("symlink", "symlink"),
        ("not-root-owned", "not_root_owned"),
        ("group-writable", "writable"),
        ("world-writable", "writable"),
        ("access-writable", "writable"),
    )
    for at in ("file", "parent")
)


@pytest.mark.parametrize(
    "fault,at,reason", SETTING_TRUST_FAULTS, ids=[f"{f}-{a}" for f, a, _r in SETTING_TRUST_FAULTS]
)
def test_setting_trust_faults_refuse_by_name(tmp_path, monkeypatch, fault, at, reason):
    # The pin's trust rules, applied to the setting and every folder above it.
    _provision_setting(monkeypatch, tmp_path, b"/provisioned/guard.sh\n", fault=fault, at=at)
    with pytest.raises(MODULE.Refusal, match=f"^{reason}$"):
        MODULE._deployment_source()


def test_setting_bytes_are_read_without_following_a_symlink(tmp_path, monkeypatch):
    setting = _provision_setting(monkeypatch, tmp_path, b"/provisioned/guard.sh\n")
    target = tmp_path / "elsewhere"
    target.write_bytes(b"/provisioned/guard.sh\n")
    setting.real.unlink()
    setting.real.symlink_to(target)
    with pytest.raises(MODULE.Refusal, match="^managed_hook_source_setting_symlink$"):
        MODULE._deployment_source()


def test_setting_in_a_user_owned_folder_refuses(tmp_path, monkeypatch):
    # A real temporary file: this user owns it or a folder above it, or can
    # write it, so it is never trusted, whatever it holds.
    real = tmp_path / "managed-hook.source"
    real.write_bytes(b"/provisioned/guard.sh\n")
    monkeypatch.setattr(MODULE, "SOURCE_SETTING", real)
    with pytest.raises(MODULE.Refusal) as caught:
        MODULE._deployment_source()
    assert str(caught.value) in {
        "managed_hook_source_setting_not_root_owned",
        "managed_hook_source_setting_writable",
        "managed_hook_source_setting_symlink",
    }


SETTING_ACCEPTED = (
    (b"/provisioned/guard.sh\n", "/provisioned/guard.sh"),
    (b"~/provisioned/guard.sh\n", "~/provisioned/guard.sh"),
)


@pytest.mark.parametrize("data,expected", SETTING_ACCEPTED)
def test_setting_grammar_accepts_one_path_line(tmp_path, monkeypatch, data, expected):
    _provision_setting(monkeypatch, tmp_path, data)
    assert MODULE._deployment_source() == expected


SETTING_NEAR_MISSES = (
    ("no-newline", b"/provisioned/guard.sh"),
    ("two-newlines", b"/provisioned/guard.sh\n\n"),
    ("crlf", b"/provisioned/guard.sh\r\n"),
    ("two-lines", b"/provisioned/guard.sh\n/other/guard.sh\n"),
    ("empty", b""),
    ("blank-line", b"\n"),
    ("leading-space", b" /provisioned/guard.sh\n"),
    ("trailing-space", b"/provisioned/guard.sh \n"),
    ("inner-space", b"/provisioned/guard dir/guard.sh\n"),
    ("bullet", b"- /provisioned/guard.sh\n"),
    ("quoted", b'"/provisioned/guard.sh"\n'),
    ("fence", b"```\n/provisioned/guard.sh\n```\n"),
    ("relative", b"provisioned/guard.sh\n"),
    ("dot-relative", b"./provisioned/guard.sh\n"),
    ("other-user-home", b"~other/guard.sh\n"),
    ("bare-home", b"~\n"),
    ("bare-root", b"/\n"),
    ("empty-segment", b"/provisioned//guard.sh\n"),
    ("trailing-slash", b"/provisioned/\n"),
    ("dot-segment", b"/provisioned/./guard.sh\n"),
    ("dotdot-segment", b"/provisioned/../guard.sh\n"),
    ("home-dotdot", b"~/../guard.sh\n"),
    ("variable", b"$HOME/guard.sh\n"),
    ("nul", b"/provisioned/guard.sh\x00\n"),
    ("non-ascii", "/provisioned/gu\u00e4rd.sh\n".encode()),
    ("invalid-utf8", b"/provisioned/\xff\n"),
)


@pytest.mark.parametrize("name,data", SETTING_NEAR_MISSES, ids=[n for n, _d in SETTING_NEAR_MISSES])
def test_setting_grammar_refuses_near_misses(tmp_path, monkeypatch, name, data):
    _provision_setting(monkeypatch, tmp_path, data)
    with pytest.raises(MODULE.Refusal, match="^managed_hook_source_setting_malformed$"):
        MODULE._deployment_source()


def test_setting_refusal_refuses_the_spawn_with_no_fallback(tmp_path, monkeypatch, capsys):
    # A setting that does not verify refuses by name. No built-in path stands
    # in for it, and no attended override can cover it.
    paths = _fixture(tmp_path / "gate")
    monkeypatch.setenv("HOME", str(paths[1].parents[2]))
    _provision_setting(
        monkeypatch, tmp_path, b"/provisioned/guard.sh\n", fault="not-root-owned", at="parent"
    )
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT), "--harness", "claude", "--applied", str(paths[1]),
        "--settings", str(paths[2]), "--project-dir", str(tmp_path),
    ])
    assert MODULE.main() == 2
    captured = capsys.readouterr()
    assert captured.err == "refuse_builder_spawn: managed_hook_source_setting_not_root_owned\n"
    assert captured.out == (
        "prereq_state: installed=n elected=n attended_override=none "
        "unattended=refused:managed_hook_source_setting_not_root_owned\n"
    )
    assert "managed_hook_source_setting_not_root_owned" not in MODULE.OVERRIDABLE


def test_override_recheck_reads_the_setting_again(tmp_path, monkeypatch, capsys):
    # The override's recheck reads the local setting live: a setting removed
    # after the first read refuses by name rather than reuse the first answer.
    paths = _fixture(tmp_path / "gate", source=None)
    monkeypatch.setenv("HOME", str(paths[1].parents[2]))
    sot = _git_sot(tmp_path, [_stamp()])
    setting = _provision_setting(monkeypatch, tmp_path, b"~/provisioned/missing-guard.sh\n")
    authenticated = MODULE._authenticate_override

    def remove_after_authentication(**kwargs):
        result = authenticated(**kwargs)
        setting.fault = "absent"
        return result

    monkeypatch.setattr(MODULE, "_authenticate_override", remove_after_authentication)
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT), "--applied", str(paths[1]),
        "--settings", str(paths[2]), "--project-dir", str(tmp_path),
        "--harness", "claude",
        *_override_args(sot, process_rows=[
            {"pid": os.getppid(), "ppid": 1, "tty": "ttys001", "command": "claude"}
        ]),
    ])
    assert MODULE.main() == 2
    captured = capsys.readouterr()
    assert captured.err == "refuse_builder_spawn: managed_hook_source_setting_absent\n"
    assert captured.out == (
        "prereq_state: installed=n elected=n attended_override=none "
        "unattended=refused:managed_hook_source_absent\n"
    )


def test_omp_without_source_never_reads_the_setting(tmp_path, monkeypatch):
    # The second-family path compares no source, so it needs no setting; the
    # private-guard path with the same inputs refuses by the setting's name.
    paths = _omp_ok(tmp_path)
    _pin_guard(paths)
    home = paths[1].parents[2]
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    setting = _provision_setting(
        monkeypatch, tmp_path, b"/provisioned/guard.sh\n", fault="absent", at="file"
    )
    failures, guard, _hook = MODULE._prerequisite_result(
        None, *paths[1:], "omp", _omp_argv(paths), tmp_path
    )
    assert (failures, guard) == ((), "omp-hook")
    assert setting.reads == 0
    failures, guard, _hook = MODULE._prerequisite_result(None, *paths[1:], "claude", [], tmp_path)
    assert (failures[0], guard) == ("managed_hook_source_setting_absent", None)


def _setting_args(paths, tmp_path):
    """A claude check with no --source, so the local setting is read."""
    return [
        str(SCRIPT), "--harness", "claude", "--applied", str(paths[1]),
        "--settings", str(paths[2]), "--project-dir", str(tmp_path),
    ]


@pytest.mark.parametrize("at", ("file", "parent"))
@pytest.mark.parametrize("private", ("unwired", "absent"))
def test_rails_only_without_source_passes_with_the_setting_absent(
    tmp_path, monkeypatch, capsys, private, at
):
    # A setup that relies only on the rails plugin provisions no setting.
    # The absent setting is a recorded failure, as a missing source is, and
    # the passing rails guard clears it.
    paths, _install = _rails_fixture(tmp_path, private=private)
    monkeypatch.setenv("HOME", str(paths[1].parents[2]))
    _provision_setting(monkeypatch, tmp_path, b"/provisioned/guard.sh\n", fault="absent", at=at)
    monkeypatch.setattr(sys, "argv", _setting_args(paths, tmp_path))
    assert MODULE.main() == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == RAILS_READY_STDOUT


@pytest.mark.parametrize("at", ("file", "parent"))
@pytest.mark.parametrize("enabled", ({RAILS_KEY: False}, _OMIT), ids=("rails-disabled", "no-rails"))
def test_absent_setting_without_rails_refuses_by_name(tmp_path, monkeypatch, capsys, enabled, at):
    # The private guard is installed and wired, so the absent setting is the
    # only failure. With no rails pass to clear it, it refuses by its own
    # name, and no attended override covers it.
    paths, _install = _rails_fixture(tmp_path, private="wired", enabled=enabled)
    monkeypatch.setenv("HOME", str(paths[1].parents[2]))
    _provision_setting(monkeypatch, tmp_path, b"/provisioned/guard.sh\n", fault="absent", at=at)
    monkeypatch.setattr(sys, "argv", _setting_args(paths, tmp_path))
    assert MODULE.main() == 2
    captured = capsys.readouterr()
    assert captured.err == "refuse_builder_spawn: managed_hook_source_setting_absent\n"
    assert captured.out == (
        "prereq_state: installed=n elected=n attended_override=none "
        "unattended=refused:managed_hook_source_setting_absent\n"
    )
    assert "managed_hook_source_setting_absent" not in MODULE.OVERRIDABLE


SETTING_PRESENT_BUT_BAD = (
    ("stat-failed", "parent", b"/provisioned/guard.sh\n", "stat_failed"),
    ("symlink", "file", b"/provisioned/guard.sh\n", "symlink"),
    ("not-root-owned", "parent", b"/provisioned/guard.sh\n", "not_root_owned"),
    ("group-writable", "file", b"/provisioned/guard.sh\n", "writable"),
    ("access-writable", "parent", b"/provisioned/guard.sh\n", "writable"),
    ("not-regular", "file", b"/provisioned/guard.sh\n", "not_regular"),
    ("unreadable", "file", b"/provisioned/guard.sh\n", "unreadable"),
    ("malformed", "file", b"provisioned/guard.sh\n", "malformed"),
)


@pytest.mark.parametrize(
    "state,at,data,reason", SETTING_PRESENT_BUT_BAD, ids=[s for s, _a, _d, _r in SETTING_PRESENT_BUT_BAD]
)
def test_rails_pass_does_not_clear_a_present_but_bad_setting(
    tmp_path, monkeypatch, capsys, state, at, data, reason
):
    # Only an absent setting is a failure a rails pass can clear. A setting
    # that exists but does not verify refuses by its own name, rails or not.
    paths, _install = _rails_fixture(tmp_path, private="absent")
    monkeypatch.setenv("HOME", str(paths[1].parents[2]))
    fault = state if state in {"stat-failed", "symlink", "not-root-owned",
                               "group-writable", "access-writable"} else None
    setting = _provision_setting(monkeypatch, tmp_path, data, fault=fault, at=at)
    if state == "not-regular":
        setting.real.unlink()
        setting.real.mkdir()
    elif state == "unreadable":
        setting.real.chmod(0)
    monkeypatch.setattr(sys, "argv", _setting_args(paths, tmp_path))
    assert MODULE.main() == 2
    captured = capsys.readouterr()
    assert captured.err == f"refuse_builder_spawn: managed_hook_source_setting_{reason}\n"
    assert "managed_hook_guard:" not in captured.out


@pytest.mark.parametrize("at", ("file", "parent"))
def test_broken_rails_does_not_clear_an_absent_setting(tmp_path, monkeypatch, capsys, at):
    # Rails enabled but not installed cannot stand in: its own reason is
    # reported first and the absent setting stays recorded behind it.
    paths, _install = _rails_fixture(tmp_path, private="absent", registry=None)
    monkeypatch.setenv("HOME", str(paths[1].parents[2]))
    _provision_setting(monkeypatch, tmp_path, b"/provisioned/guard.sh\n", fault="absent", at=at)
    failures = MODULE._prerequisite_failures(None, *paths[1:], "claude", [], tmp_path)
    assert failures[:2] == (
        "managed_hook_rails_installed_plugins_absent", "managed_hook_source_setting_absent"
    )
    monkeypatch.setattr(sys, "argv", _setting_args(paths, tmp_path))
    assert MODULE.main() == 2
    captured = capsys.readouterr()
    assert captured.err == "refuse_builder_spawn: managed_hook_rails_installed_plugins_absent\n"
    assert "managed_hook_guard:" not in captured.out


@pytest.mark.parametrize("argv", ("null", "{}", "[1]", '"text"'))
def test_private_mode_preserves_argv_shape_refusals(tmp_path, argv):
    proc = _run(_fixture(tmp_path), running_argv=argv)
    _assert_refused(proc, "managed_hook_omp_argv_unparseable")


def test_policy_decoder_exhaustion_refuses_by_name(monkeypatch):
    def exhausted(*args, **kwargs):
        raise RecursionError("decoder depth exceeded")

    with monkeypatch.context() as parser:
        parser.setattr(MODULE.json, "loads", exhausted)
        with pytest.raises(MODULE.Refusal, match="^managed_hook_policy_invalid$"):
            MODULE._policy_document(b"{}")


def _omp_main(tmp_path, monkeypatch, capsys, paths, *, argv=None, extra=(), unattended=True):
    """Real proof and isolated evidence paths; no host settings or evidence."""
    if not _declaration(paths[1]).exists():
        _pin_guard(paths)
    home = paths[1].parents[2]
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT), "--harness", "omp", "--source", str(paths[0]),
        "--applied", str(paths[1]), "--settings", str(paths[2]),
        "--project-dir", str(tmp_path),
        "--running-argv-json", json.dumps(_omp_argv(paths)) if argv is None else argv,
        "--layer1-evidence", str(tmp_path / "layer1.json"),
        "--confinement-evidence", str(tmp_path / "confinement.jsonl"),
        "--now", CONFINEMENT_NOW,
        *(["--unattended"] if unattended else []), *extra,
    ])
    status = MODULE.main()
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def _omp_state(reason=None, *, installed=True, elected=True):
    return (
        f"prereq_state: installed={'y' if installed else 'n'} "
        f"elected={'y' if elected else 'n'} attended_override=none "
        f"unattended={'ready' if reason is None else 'refused:' + reason}\n"
    )


def _assert_omp_result(result, reason=None, *, installed=True, elected=True, attended=False):
    status, out, err = result
    assert status == (0 if reason is None or attended else 2), err
    assert out == _omp_state(reason, installed=installed, elected=elected) + (
        OMP_READY_TAIL if reason is None or attended else ""
    )
    assert err == ("" if reason is None or attended else f"refuse_builder_spawn: {reason}\n")


def _omp_evidence(tmp_path):
    _layer1_file(tmp_path)
    _confinement_file(tmp_path, harness="omp")


@pytest.mark.parametrize("settings", ("absent", "malformed", "symlink", "valid"))
@pytest.mark.parametrize("failure", (None, "drift", "json", "shape"))
def test_omp_election_never_reads_settings_or_source(
    tmp_path, monkeypatch, capsys, settings, failure
):
    paths = _omp_ok(tmp_path / "gate")
    if settings == "absent":
        paths[2].unlink()
    elif settings == "malformed":
        paths[2].write_text("{")
    elif settings == "symlink":
        paths[2].unlink()
        paths[2].symlink_to(_json_file(tmp_path / "settings.json", {}))
    else:
        paths[2].write_text(json.dumps(_rendered_true_settings(paths[1])))
    if failure == "drift":
        paths[1].write_bytes(b"drift")
    _omp_evidence(tmp_path)
    read = MODULE._read_regular
    calls = []
    prerequisite = MODULE._prerequisite_result

    def no_private_read(path, prefix, **kwargs):
        assert path not in (paths[0], paths[2]), "OMP read private settings or source"
        assert "settings" not in prefix, "OMP read private settings"
        return read(path, prefix, **kwargs)

    def no_private_election(*args, **kwargs):
        pytest.fail("OMP consulted private settings election")

    def once(*args, **kwargs):
        calls.append(1)
        assert len(calls) == 1, "OMP proof ran twice"
        return prerequisite(*args, **kwargs)

    monkeypatch.setattr(MODULE, "_read_regular", no_private_read)
    monkeypatch.setattr(MODULE, "_elected_configuration_failure", no_private_election)
    monkeypatch.setattr(MODULE, "_deployment_source", no_private_election)
    monkeypatch.setattr(MODULE, "_prerequisite_result", once)
    result = _omp_main(
        tmp_path, monkeypatch, capsys, paths,
        argv="{" if failure == "json" else "[1]" if failure == "shape" else None,
    )
    reason = (
        "managed_hook_drift" if failure == "drift"
        else "managed_hook_omp_argv_unparseable" if failure else None
    )
    _assert_omp_result(result, reason, installed=reason is None, elected=reason is None)
    assert calls == ([] if failure == "json" else [1])


@pytest.mark.parametrize("missing", ("guard", "receipt", "wrong-receipt", "mode", "entry"))
@pytest.mark.parametrize("unattended", (False, True))
def test_omp_incomplete_success_cannot_elect(
    tmp_path, monkeypatch, capsys, missing, unattended
):
    paths = _omp_ok(tmp_path / "gate")
    _omp_evidence(tmp_path)
    prerequisite = MODULE._prerequisite_result

    def incomplete(*args, **kwargs):
        failures, receipt, guard = prerequisite(*args, **kwargs)
        assert not failures
        if missing == "mode":
            kwargs["policy"]["harnesses"]["omp"]["mode"] = MODULE.PRIVATE_MODE
        elif missing == "entry":
            del kwargs["policy"]["harnesses"]["omp"]
        return (), (
            None if missing == "receipt" else "other-hook" if missing == "wrong-receipt" else receipt
        ), None if missing == "guard" else guard

    monkeypatch.setattr(MODULE, "_prerequisite_result", incomplete)
    _assert_omp_result(
        _omp_main(tmp_path, monkeypatch, capsys, paths, unattended=unattended),
        "managed_hook_omp_check_unrecorded", installed=False, elected=False,
    )


@pytest.mark.parametrize("unattended", (False, True))
def test_omp_elected_without_recovery_preserves_attended_success(
    tmp_path, monkeypatch, capsys, unattended
):
    _assert_omp_result(
        _omp_main(
            tmp_path, monkeypatch, capsys, _omp_ok(tmp_path / "gate"),
            unattended=unattended,
        ),
        "layer1_evidence_absent", attended=not unattended,
    )


def test_omp_first_prerequisite_failure_precedes_missing_evidence(tmp_path, monkeypatch, capsys):
    paths = _omp_ok(tmp_path / "gate", applied=b"drift", adapter=None)
    paths[2].write_text(json.dumps(_rendered_true_settings(paths[1])))
    _assert_omp_result(
        _omp_main(tmp_path, monkeypatch, capsys, paths),
        "managed_hook_drift", installed=False, elected=False,
    )


@pytest.mark.parametrize("check", MODULE.GUARD_REQUIRED_CHECKS)
def test_omp_each_required_pass_is_necessary(tmp_path, monkeypatch, capsys, check):
    paths = _omp_ok(tmp_path / "gate")
    _omp_evidence(tmp_path)
    checks = MODULE.GUARD_CHECKS

    def without_pass(name, hook, argv, failures, passed):
        for verify in checks:
            verify(name, hook, argv, failures, passed)
        passed.discard((name, check))

    monkeypatch.setattr(MODULE, "GUARD_CHECKS", (without_pass,))
    _assert_omp_result(
        _omp_main(tmp_path, monkeypatch, capsys, paths),
        "managed_hook_omp_check_unrecorded", installed=False, elected=False,
    )


@pytest.mark.parametrize("which", ("engine", "module"))
@pytest.mark.parametrize("fault", (
    "absent", "stat_failed", "symlink", "not_regular", "unreadable", "race",
    "open_race", "opened_not_regular", "opened_race", "read_failed", "close_failed",
    "after_race", "final_stat_failed",
))
def test_omp_file_refusals_preserve_exact_state(tmp_path, monkeypatch, capsys, which, fault):
    paths = _omp_ok(tmp_path / "gate")
    _omp_evidence(tmp_path)
    target = paths[1] if which == "engine" else _omp_adapter(paths)
    prefix = "managed_hook" if which == "engine" else "managed_hook_omp_adapter_file"
    expected = {
        "open_race": "race", "opened_not_regular": "not_regular", "opened_race": "race",
        "read_failed": "unreadable", "close_failed": "unreadable", "after_race": "race",
        "final_stat_failed": "race",
    }.get(fault, fault)
    lstat, open_file, fstat, read, close = Path.lstat, os.open, os.fstat, os.read, os.close
    descriptors = set()
    stats = []
    fd_stats = []

    def changed(info, key, value):
        fields = {name: getattr(info, name) for name in (
            "st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns",
            "st_uid", "st_gid",
        )}
        fields[key] = value
        return types.SimpleNamespace(**fields)

    def stat_target(path, *args, **kwargs):
        if path != target:
            return lstat(path, *args, **kwargs)
        stats.append(1)
        if fault == "absent":
            raise FileNotFoundError()
        if fault == "stat_failed" or fault == "final_stat_failed" and len(stats) == 2:
            raise OSError("synthetic stat failure")
        info = lstat(path, *args, **kwargs)
        if fault in ("symlink", "not_regular"):
            return changed(info, "st_mode", stat.S_IFLNK if fault == "symlink" else stat.S_IFDIR)
        if fault == "race" and len(stats) == 2:
            return changed(info, "st_ino", info.st_ino + 1)
        return info

    def open_target(path, flags, *args, **kwargs):
        if path == target:
            if fault == "unreadable":
                raise PermissionError("synthetic open failure")
            if fault == "open_race":
                raise FileNotFoundError()
        fd = open_file(path, flags, *args, **kwargs)
        if path == target:
            descriptors.add(fd)
        return fd

    def fstat_target(fd):
        info = fstat(fd)
        if fd in descriptors:
            fd_stats.append(1)
            if fault == "opened_not_regular":
                return changed(info, "st_mode", stat.S_IFDIR)
            if fault == "opened_race":
                return changed(info, "st_ino", info.st_ino + 1)
            if fault == "after_race" and len(fd_stats) == 2:
                return changed(info, "st_size", info.st_size + 1)
        return info

    def read_target(fd, count):
        if fd in descriptors and fault == "read_failed":
            raise OSError("synthetic read failure")
        return read(fd, count)

    def close_target(fd):
        affected = fd in descriptors
        descriptors.discard(fd)
        close(fd)
        if affected and fault == "close_failed":
            raise OSError("synthetic close failure")

    monkeypatch.setattr(Path, "lstat", stat_target)
    monkeypatch.setattr(MODULE.os, "open", open_target)
    monkeypatch.setattr(MODULE.os, "fstat", fstat_target)
    monkeypatch.setattr(MODULE.os, "read", read_target)
    monkeypatch.setattr(MODULE.os, "close", close_target)
    _assert_omp_result(
        _omp_main(tmp_path, monkeypatch, capsys, paths),
        f"{prefix}_{expected}", installed=False, elected=False,
    )


@pytest.mark.parametrize("case,reason", (
    ("missing", "layer1_evidence_absent"),
    ("unreadable", "layer1_evidence_absent"),
    ("bad-json", "layer1_evidence_failing"),
    ("bad-time", "layer1_evidence_failing"),
    ("nontrue", "layer1_evidence_failing"),
    ("unverified", "layer1_evidence_unverified"),
    ("future", "layer1_evidence_stale"),
    ("expired", "layer1_evidence_stale"),
))
def test_omp_recovery_gate_is_not_inferred(tmp_path, monkeypatch, capsys, case, reason):
    paths = _omp_ok(tmp_path / "gate")
    _omp_evidence(tmp_path)
    path = tmp_path / "layer1.json"
    if case == "missing":
        path.unlink()
    elif case == "bad-json":
        path.write_text("{")
    elif case == "unreadable":
        read = MODULE._read_regular

        def unreadable(subject, prefix, **kwargs):
            if subject == path:
                raise MODULE.Refusal("layer1_evidence_unreadable")
            return read(subject, prefix, **kwargs)

        monkeypatch.setattr(MODULE, "_read_regular", unreadable)
    else:
        payload = {"dead_man_ok": True, "checked_at": "2026-09-15T13:00:00Z"}
        if case == "bad-time":
            payload["checked_at"] = "not-a-time"
        elif case == "nontrue":
            payload["dead_man_ok"] = 1
        elif case == "unverified":
            payload.update(dead_man_ok=False, unverified=["backup"],
                           checks={"backup": {"pass": False}})
        elif case == "future":
            payload["checked_at"] = "2026-09-15T14:00:01Z"
        elif case == "expired":
            payload["checked_at"] = "2026-09-13T13:59:59Z"
        path.write_text(json.dumps(payload))
    _assert_omp_result(_omp_main(tmp_path, monkeypatch, capsys, paths), reason)


def test_omp_recovery_failure_precedes_confinement_failure(tmp_path, monkeypatch, capsys):
    paths = _omp_ok(tmp_path / "gate")
    _json_file(tmp_path / "layer1.json", {"dead_man_ok": False})
    _jsonl_file(tmp_path / "confinement.jsonl", [{}])
    _assert_omp_result(
        _omp_main(tmp_path, monkeypatch, capsys, paths), "layer1_evidence_failing"
    )


@pytest.mark.parametrize("case", (
    "missing", "malformed", "unrelated-only", "wrote", "error", "future", "expired",
    "invalid-alongside-valid", "stale-alongside-valid", "wrote-alongside-valid",
    "error-alongside-valid", "extra-key", "wrong-schema", "wrong-probe", "bad-time",
    "bad-layer2", "non-omp-denied",
))
def test_omp_confinement_gate_requires_all_matching_records(
    tmp_path, monkeypatch, capsys, case
):
    paths = _omp_ok(tmp_path / "gate")
    _omp_evidence(tmp_path)
    path = tmp_path / "confinement.jsonl"
    good = _confinement_record(harness="omp")
    if case == "missing":
        path.unlink()
    elif case == "malformed":
        path.write_text("{\n")
    else:
        changes = {
            "unrelated-only": {"harness": "claude"},
            "non-omp-denied": {"harness": "codex"},
            "wrote": {"result": "wrote"}, "error": {"result": "error"},
            "future": {"checked_at": "2026-09-15T14:00:01Z"},
            "expired": {"checked_at": "2026-09-13T13:59:59Z"},
            "extra-key": {"extra": True}, "wrong-schema": {"schema": "other"},
            "wrong-probe": {"probe": "other"}, "bad-time": {"checked_at": "bad"},
            "bad-layer2": {"layer2": ""},
        }
        paired = {
            "invalid-alongside-valid": {},
            "stale-alongside-valid": {**good, "checked_at": "2026-09-13T13:59:59Z"},
            "wrote-alongside-valid": {**good, "result": "wrote"},
            "error-alongside-valid": {**good, "result": "error"},
        }
        records = [good, paired[case]] if case in paired else [{**good, **changes[case]}]
        _jsonl_file(path, records)
    _assert_omp_result(
        _omp_main(tmp_path, monkeypatch, capsys, paths), "confinement_evidence_absent"
    )


@pytest.mark.parametrize("principal", (None, "501/user", "450/_unattended"))
@pytest.mark.parametrize("reverse", (False, True))
@pytest.mark.parametrize("tie", (False, True))
def test_omp_principal_selects_first_freshest_matching_record(
    tmp_path, monkeypatch, capsys, principal, reverse, tie
):
    paths = _omp_ok(tmp_path / "gate")
    _omp_evidence(tmp_path)
    older = _confinement_record(
        harness="omp", principal="450/_unattended", checked_at="2026-09-15T13:00:00Z"
    )
    newest = _confinement_record(
        harness="omp", principal=principal,
        checked_at="2026-09-15T13:00:00Z" if tie else "2026-09-15T13:30:00Z",
    )
    if principal is None:
        del newest["principal"]
    records = [newest, older] if reverse else [older, newest]
    records.append(_confinement_record(principal="501/user", checked_at=CONFINEMENT_NOW))
    _jsonl_file(tmp_path / "confinement.jsonl", records)
    selected = records[0] if tie else newest
    found = selected.get("principal")
    reason = None if found == "450/_unattended" else (
        'confinement_evidence_principal_mismatch expected="450/_unattended" found='
        + ("<missing>" if found is None else json.dumps(found))
    )
    _assert_omp_result(
        _omp_main(
            tmp_path, monkeypatch, capsys, paths,
            extra=("--expect-principal", "450/_unattended"),
        ),
        reason,
    )


@pytest.mark.parametrize("fault", ("revision", "digest"))
def test_omp_pin_failure_preserves_first_reason_without_settings(
    tmp_path, monkeypatch, capsys, fault
):
    paths = _omp_ok(tmp_path / "gate")
    _pin_guard(paths)
    declaration = _declaration(paths[1])
    data = json.loads(declaration.read_text())
    data["revision" if fault == "revision" else "sha256"] = "0" * (40 if fault == "revision" else 64)
    declaration.write_text(json.dumps(data))
    _assert_omp_result(
        _omp_main(tmp_path, monkeypatch, capsys, paths),
        "lane_engine_adapter_unverified", installed=False, elected=False,
    )
