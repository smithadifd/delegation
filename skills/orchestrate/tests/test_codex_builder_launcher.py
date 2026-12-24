"""Focused fixtures for the canonical guarded Codex builder launcher."""

from __future__ import annotations

import hashlib
import importlib.util
import importlib.machinery
import datetime as dt
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "codex_builder_launcher.py"
PROBE = SCRIPT.with_name("confinement_probe.py")
sys.path.insert(0, str(SCRIPT.parent))
SPEC = importlib.util.spec_from_file_location("codex_builder_launcher", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


ROOT = SCRIPT.parents[2]
# The lanes part's own engine fixture and its own model-choices example: this
# suite reads no integrations folder.
ENGINE_FIXTURE = ROOT / "scripts" / "tests" / "fixtures" / "lanes-engine"
CHOICES_TEXT = (Path(__file__).resolve().parent / "fixtures" / "model-choices.json").read_text(
    encoding="utf-8"
)


def _pin_engine(repo: Path, config_home: Path) -> Path:
    """Pin the lanes engine fixture under config_home. Returns the physical repo."""
    repo.mkdir(parents=True)
    repo = repo.resolve()
    manifest = json.loads((ENGINE_FIXTURE / "adapter.json").read_text(encoding="utf-8"))
    for name in ("adapter.json", *manifest["dependencies"]):
        destination = repo / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((ENGINE_FIXTURE / name).read_bytes())
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def pinned_git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            env=env,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()

    pinned_git("init", "-q")
    pinned_git("add", ".")
    pinned_git(
        "-c", "user.name=Scratch Engine",
        "-c", "user.email=engine@example.invalid",
        "commit", "-qm", "Pin the scratch adapter",
    )
    adapter = repo / "adapter.json"
    declaration = config_home / "harness-core" / "second-family-engine.json"
    declaration.parent.mkdir(parents=True, exist_ok=True)
    declaration.write_text(json.dumps({
        "schema": "second-family-engine/v1",
        "adapter": str(adapter),
        "revision": pinned_git("rev-parse", "HEAD"),
        "sha256": hashlib.sha256(adapter.read_bytes()).hexdigest(),
    }), encoding="utf-8")
    return repo


@pytest.fixture(autouse=True)
def native_socket(tmp_path, monkeypatch):
    xdg = tmp_path / "xdg"
    repo = _pin_engine(tmp_path / "engine-repo", xdg)
    (xdg / "harness-core" / "model-choices.json").write_text(CHOICES_TEXT, encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    return repo


def _arguments(tmp_path: Path) -> dict[str, object]:
    return {
        "worktree": tmp_path / "worktree",
        "state_path": tmp_path / "owner" / "state.json",
        "control_path": tmp_path / "owner" / "control.json",
        "schema_path": tmp_path / "worktree" / "schema.json",
        "result_path": tmp_path / "worktree" / "result.json",
        "tier": "high",
        "brief": "make the bounded repair",
        "harness": "claude",
        "running_argv_json": "[]",
        "unattended": False,
        "confinement_evidence": None,
    }


def _git_repo(tmp_path: Path) -> Path:
    """Create a real git repository in ``tmp_path/worktree`` and return its path."""
    worktree = tmp_path / "worktree"
    worktree.mkdir(parents=True)
    subprocess.run(
        ["git", "init", str(worktree)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "config", "user.email", "fixture@example.com"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "config", "user.name", "Fixture"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    return worktree


def _state_for_worktree(worktree: Path, tmp_path: Path) -> tuple[dict[str, object], dict[str, object]]:
    common_dir = tmp_path / "common.git"
    return (
        {
            "status": "armed",
            "worktree": str(worktree),
            "common_dir": str(common_dir),
        },
        {},
    )


def _evidence_record(
    *,
    harness: str = "claude",
    result: str = "denied",
    checked_at: str | None = None,
) -> dict[str, object]:
    return {
        "schema": "confinement-evidence/1",
        "harness": harness,
        "principal": "501/fixture",
        "probe": "touch-home-denied",
        "result": result,
        "checked_at": checked_at
        or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "details": "principal=501/fixture uid=501 user=fixture; direct:/tmp/x=denied",
    }


def _write_evidence(path: Path, *records: dict[str, object]) -> None:
    path.write_text("".join(json.dumps(record) + "\n" for record in records))


def _process_enumeration_available() -> bool:
    try:
        completed = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,lstart="],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError:
        return False
    return completed.returncode == 0


def test_descendant_snapshot_walks_generations_and_binds_pid_start_time(
    monkeypatch,
) -> None:
    tables = iter(
        (
            {
                100: (1, "Tue Sep 15 12:00:00 2026"),
                101: (100, "Tue Sep 15 12:00:01 2026"),
                102: (101, "Tue Sep 15 12:00:02 2026"),
            },
            {
                100: (1, "Tue Sep 15 12:00:00 2026"),
                101: (100, "Tue Sep 15 12:00:01 2026"),
                102: (1, "Tue Sep 15 12:00:02 2026"),
                103: (101, "Tue Sep 15 12:00:03 2026"),
            },
        )
    )
    monkeypatch.setattr(MODULE, "_process_table", lambda: next(tables))
    observed: dict[int, str] = {}

    MODULE._snapshot_descendants(100, observed)
    MODULE._snapshot_descendants(100, observed)

    assert observed == {
        101: "Tue Sep 15 12:00:01 2026",
        102: "Tue Sep 15 12:00:02 2026",
        103: "Tue Sep 15 12:00:03 2026",
    }
    reused = {
        102: (1, "Tue Sep 15 13:00:00 2026"),
        103: (1, "Tue Sep 15 12:00:03 2026"),
    }
    assert MODULE._matching_descendants(reused, observed) == {103}


def _write_proc_stat(
    proc_root: Path, pid: int, *, ppid: int, start_ticks: int, comm: str = "python3"
) -> None:
    """Write a /proc/<pid>/stat line: field 4 is ppid, field 22 start ticks."""
    fields = ["S", str(ppid), *(["0"] * 17), str(start_ticks), *(["0"] * 5)]
    (proc_root / str(pid)).mkdir(exist_ok=True)
    (proc_root / str(pid) / "stat").write_text(
        f"{pid} ({comm}) " + " ".join(fields) + "\n"
    )


def test_linux_reads_process_identity_from_proc_not_ps() -> None:
    # procps's lstart moves with the wall clock on Linux, so a clock step
    # could make a live builder process look like a different one.
    assert MODULE._uses_proc_identity("linux") is True
    assert MODULE._uses_proc_identity("darwin") is False
    assert MODULE.PROC_STAT_IDENTITY is MODULE._uses_proc_identity(sys.platform)
    assert MODULE.PROC_ROOT == Path("/proc")


def test_proc_identity_is_boot_ticks_and_survives_reparenting(
    tmp_path, monkeypatch
) -> None:
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    (proc_root / "self").mkdir()
    (proc_root / "uptime").write_text("1.00 1.00\n")
    _write_proc_stat(proc_root, 100, ppid=1, start_ticks=5000)
    # A command name holding spaces and parentheses must not shift the fields.
    _write_proc_stat(proc_root, 101, ppid=100, start_ticks=5001, comm="a) (b c")
    _write_proc_stat(proc_root, 102, ppid=101, start_ticks=5002)
    monkeypatch.setattr(MODULE, "PROC_STAT_IDENTITY", True)
    monkeypatch.setattr(MODULE, "PROC_ROOT", proc_root)

    def no_ps(*_args, **_kwargs):
        raise AssertionError("the Linux process table must not run ps")

    monkeypatch.setattr(MODULE.subprocess, "run", no_ps)

    assert MODULE._process_table() == {
        100: (1, "boot-ticks 5000"),
        101: (100, "boot-ticks 5001"),
        102: (101, "boot-ticks 5002"),
    }
    observed: dict[int, str] = {}
    MODULE._snapshot_descendants(100, observed)
    assert observed == {101: "boot-ticks 5001", 102: "boot-ticks 5002"}

    # The builder root exits and its children are reparented: the same
    # processes keep the same identity, so they still count as live.
    (proc_root / "100" / "stat").unlink()
    (proc_root / "100").rmdir()
    _write_proc_stat(proc_root, 101, ppid=1, start_ticks=5001, comm="a) (b c")
    _write_proc_stat(proc_root, 102, ppid=1, start_ticks=5002)
    assert MODULE._matching_descendants(MODULE._process_table(), observed) == {
        101,
        102,
    }

    # A pid reused by a later process carries a new identity and is not ours.
    _write_proc_stat(proc_root, 102, ppid=1, start_ticks=9000)
    assert MODULE._matching_descendants(MODULE._process_table(), observed) == {101}


def test_proc_table_skips_a_pid_that_exits_mid_read(tmp_path, monkeypatch) -> None:
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    _write_proc_stat(proc_root, 100, ppid=1, start_ticks=5000)
    (proc_root / "101").mkdir()  # listed, then gone before its stat is read
    monkeypatch.setattr(MODULE, "PROC_STAT_IDENTITY", True)
    monkeypatch.setattr(MODULE, "PROC_ROOT", proc_root)

    assert MODULE._process_table() == {100: (1, "boot-ticks 5000")}


@pytest.mark.parametrize(
    "damage", ("missing_root", "empty_root", "unparseable", "short", "unreadable")
)
def test_proc_table_refuses_what_it_cannot_read(tmp_path, monkeypatch, damage) -> None:
    proc_root = tmp_path / "proc"
    if damage != "missing_root":
        proc_root.mkdir()
    if damage not in ("missing_root", "empty_root"):
        # A readable pid beside the damaged one: skipping the damaged entry
        # must not pass as a smaller table.
        _write_proc_stat(proc_root, 200, ppid=1, start_ticks=4000)
    if damage == "unparseable":
        _write_proc_stat(proc_root, 100, ppid=1, start_ticks=5000)
        (proc_root / "100" / "stat").write_text("100 (python3) S one 0 0\n")
    elif damage == "short":
        (proc_root / "100").mkdir()
        (proc_root / "100" / "stat").write_text("100 (python3) S 1 0 0\n")
    elif damage == "unreadable":
        (proc_root / "100" / "stat").mkdir(parents=True)
    monkeypatch.setattr(MODULE, "PROC_STAT_IDENTITY", True)
    monkeypatch.setattr(MODULE, "PROC_ROOT", proc_root)

    with pytest.raises(MODULE.Refusal, match="^process_enumeration_unavailable$"):
        MODULE._process_table()



def test_wall_clock_step_does_not_hide_a_live_grandchild_from_shutdown(
    tmp_path, monkeypatch
) -> None:
    """A wall-clock step while the tree stops must not hide a live grandchild.

    procps on Linux prints `ps -o lstart` from a boot time it recomputes from
    the wall clock, so a step across a whole second moves every process's
    lstart by one second. This fake process world serves both views of the
    same processes: `ps` output whose lstart moves one second once the
    builder root has exited (the step), and a /proc tree whose start ticks
    never move. The launcher must still signal, kill and wait out the
    SIGTERM-ignoring grandchild before it returns (CI saw 'alive' == 'gone').
    """
    root_pid, grandchild_pid = 4100, 4101
    # pid -> ppid; init (pid 1) stays for the whole test, as on a real host.
    alive = {1: 0, root_pid: 1, grandchild_pid: root_pid}
    start_ticks = {1: 1, root_pid: 7000, grandchild_pid: 7001}
    boot_epoch = 1_790_000_000
    proc_root = tmp_path / "proc"
    proc_root.mkdir()

    def sync_proc() -> None:
        for entry in proc_root.iterdir():
            (entry / "stat").unlink()
            entry.rmdir()
        for pid, ppid in alive.items():
            (proc_root / str(pid)).mkdir()
            fields = ["S", str(ppid), *(["0"] * 17), str(start_ticks[pid]), "0"]
            (proc_root / str(pid) / "stat").write_text(
                f"{pid} (python3) " + " ".join(fields) + "\n"
            )

    def clock_step() -> int:
        return 0 if root_pid in alive else 1

    def fake_ps(argv, **_kwargs):
        assert argv[0] == "ps"
        rows = []
        for pid, ppid in sorted(alive.items()):
            seconds = boot_epoch + start_ticks[pid] // 100 + clock_step()
            lstart = time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(seconds))
            rows.append(f"{pid} {ppid} {lstart}")
        return subprocess.CompletedProcess(argv, 0, stdout="\n".join(rows) + "\n", stderr="")

    def die(pid: int) -> None:
        del alive[pid]
        for child, parent in list(alive.items()):
            if parent == pid:
                alive[child] = 1
        sync_proc()

    def fake_killpg(process_group: int, signum: int) -> None:
        if process_group != root_pid or root_pid not in alive:
            raise ProcessLookupError
        if signum != 0:
            die(root_pid)

    def fake_kill(pid: int, signum: int) -> None:
        if pid not in alive:
            raise ProcessLookupError
        if signum == signal.SIGKILL:
            die(pid)
        # The grandchild ignores SIGTERM.

    class Builder:
        pid = root_pid

        def wait(self, timeout=None) -> int:
            return 0

    sync_proc()
    monkeypatch.setattr(MODULE.subprocess, "run", fake_ps)
    monkeypatch.setattr(MODULE.os, "killpg", fake_killpg)
    monkeypatch.setattr(MODULE.os, "kill", fake_kill)
    monkeypatch.setattr(MODULE, "TERMINATE_GRACE_SECONDS", 0.2)
    monkeypatch.setattr(MODULE, "KILL_GRACE_SECONDS", 0.2)
    # The Linux identity reader, pointed at the fake /proc. raising=False: a
    # launcher without that reader keeps reading the stepping `ps` instead.
    monkeypatch.setattr(MODULE, "PROC_STAT_IDENTITY", True, raising=False)
    monkeypatch.setattr(MODULE, "PROC_ROOT", proc_root, raising=False)

    observed: dict[int, str] = {}
    MODULE._snapshot_descendants(root_pid, observed)  # while the builder runs
    MODULE._terminate_process_tree(Builder(), observed)

    assert grandchild_pid not in alive, (
        "the tree was declared quiescent while the SIGTERM-ignoring grandchild "
        "was still running after the wall-clock step"
    )


def test_project_dir_reaches_the_claude_prerequisite(tmp_path) -> None:
    # The session's project root goes to the pre-check, whose rails and
    # disableAllHooks reads start there rather than at the launcher's cwd.
    arguments = _arguments(tmp_path)
    seen = []

    def prerequisite_runner(argv, **kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 2)

    project = tmp_path / "session-root"
    assert MODULE.launch_builder(
        **arguments,
        project_dir=project,
        prerequisite_runner=prerequisite_runner,
        finalize_build=lambda state, control, armed, interrupted: None,
    ) == 2
    assert seen[0][-4:] == ["--harness", "claude", "--project-dir", str(project)]
    assert "--project-dir" not in MODULE._prerequisite_argv(
        Path("prereq.py"), "quartz", "quartz", "[]", False, None, project
    )


@pytest.fixture
def identity_boundary(tmp_path, monkeypatch):
    """Inject only the engine boundary; observe every pre-guard side effect."""
    calls = []
    events = []

    class FacadeRefusal(Exception):
        def __init__(self, token):
            self.token = token

    class Facade:
        Refusal = FacadeRefusal
        driving_surface = "quartz"
        error = None

        def engine_call(self, entry, operation, request):
            calls.append((entry, operation, request))
            events.append("identity")
            if self.error is not None:
                raise self.error
            return {
                "surfaces": [self.driving_surface, "codex"],
                "driving_surface": self.driving_surface,
            }

    facade = Facade()
    monkeypatch.setattr(MODULE, "_facade", lambda: facade)
    monkeypatch.setattr(
        MODULE, "_native_models",
        lambda: (events.append("models") or ("primary", "fallback")),
    )
    monkeypatch.setattr(MODULE, "_admit", lambda *_: events.append("admit"))
    arguments = _arguments(tmp_path)
    arguments.update(
        harness="quartz",
        running_argv_json='["quartz", "--hook", "/guard.py"]',
        before_build=lambda *_: events.append("before"),
        finalize_build=lambda *_: events.append("finalize"),
    )

    def prerequisite(argv, **_kwargs):
        events.append(("prerequisite", argv))
        return subprocess.CompletedProcess(argv, 19)

    arguments["prerequisite_runner"] = prerequisite
    return arguments, facade, calls, events


@pytest.mark.parametrize("harness", ("quartz", "claude"))
def test_driving_identity_alone_gets_running_argv(identity_boundary, harness):
    arguments, _facade, calls, events = identity_boundary
    arguments["harness"] = harness
    assert MODULE.launch_builder(**arguments) == 19
    argv = next(event[1] for event in events if isinstance(event, tuple))
    expected = [sys.executable, str(MODULE.MANAGED_HOOK_PREREQ), "--harness", harness]
    if harness == "quartz":
        expected += ["--running-argv-json", arguments["running_argv_json"]]
    assert argv == expected, "running argv must follow only the declared driving identity"
    assert calls == ([("M", "surfaces", {})] if harness == "quartz" else []), (
        "read the driving identity exactly once, never for the claude harness"
    )
    assert events[:2] == ["models", "admit"]
    assert events[-1] == "finalize"


@pytest.mark.parametrize("harness", ("codex", "stranger"))
@pytest.mark.parametrize("unattended", (False, True))
def test_unknown_identity_refuses_before_evidence_and_guard(
    identity_boundary, harness, unattended
):
    arguments, _facade, calls, events = identity_boundary
    arguments.update(harness=harness, unattended=unattended)
    with pytest.raises(MODULE.Refusal, match="^builder_harness_identity_mismatch$"):
        MODULE.launch_builder(**arguments)
    assert calls == [("M", "surfaces", {})]
    assert events == ["models", "admit", "identity"], (
        "identity mismatch must precede evidence, prerequisite, arming and finalization"
    )


@pytest.mark.parametrize(
    "failure,token",
    (
        ("refusal", "lane_engine_contract_invalid"),
        ("oserror", "builder_harness_identity_unavailable"),
        ("exception", "builder_harness_identity_unavailable"),
        ("missing-field", "builder_harness_identity_unavailable"),
        ("facade-load", "builder_harness_identity_unavailable"),
    ),
)
def test_identity_read_failure_refuses_before_guard(
    identity_boundary, monkeypatch, failure, token
):
    arguments, facade, calls, events = identity_boundary
    if failure == "refusal":
        facade.error = facade.Refusal(token)
    elif failure == "oserror":
        facade.error = OSError("engine unavailable")
    elif failure == "exception":
        facade.error = RuntimeError("engine failed")
    elif failure == "missing-field":
        monkeypatch.setattr(facade, "engine_call", lambda *_: {})
    else:
        def unloadable():
            raise ImportError("facade unavailable")
        monkeypatch.setattr(MODULE, "_facade", unloadable)
    with pytest.raises(MODULE.Refusal, match=f"^{token}$"):
        MODULE.launch_builder(**arguments)
    expected = [] if failure in ("facade-load", "missing-field") else [("M", "surfaces", {})]
    assert calls == expected
    assert events == ["models", "admit"] + (["identity"] if expected else []), (
        "an identity read failure must not run prerequisites, arm or finalize a guard"
    )


def test_collapsed_driving_identity_refuses_before_guard(identity_boundary):
    arguments, facade, calls, events = identity_boundary
    facade.driving_surface = "claude"
    with pytest.raises(MODULE.Refusal, match="^builder_harness_identity_mismatch$"):
        MODULE.launch_builder(**arguments)
    assert calls == [("M", "surfaces", {})]
    assert events == ["models", "admit", "identity"]


@pytest.mark.parametrize("harness", ("quartz", "codex", "stranger", None))
def test_cli_harness_is_required_but_engine_admits_values(
    tmp_path, identity_boundary, monkeypatch, capsys, harness
):
    arguments, _facade, _calls, events = identity_boundary
    argv = ["launcher"]
    if harness is not None:
        argv += ["--harness", harness]
    for flag in ("worktree", "state", "control", "schema", "result"):
        argv += [f"--{flag}", str(tmp_path / flag)]
    argv += ["--tier", "high", "--brief", "bounded build"]
    monkeypatch.setattr(sys, "argv", argv)
    real_launch = MODULE.launch_builder

    def launch(**parsed):
        arguments.update(parsed)
        return real_launch(**arguments)

    monkeypatch.setattr(MODULE, "launch_builder", launch)
    if harness is None:
        with pytest.raises(SystemExit) as error:
            MODULE.main()
        assert error.value.code == 2
        assert "the following arguments are required: --harness" in capsys.readouterr().err
        assert events == []
    elif harness == "quartz":
        assert MODULE.main() == 19, "argparse must accept the declared driving identity"
    else:
        assert MODULE.main() == 2
        assert capsys.readouterr().err == (
            "refuse_builder_spawn: builder_harness_identity_mismatch\n"
        ), "third values must reach the named identity refusal, not argparse choices"
        assert events == ["models", "admit", "identity"]


def test_help_does_not_load_unreachable_facade(tmp_path):
    code = """
import importlib.util
import runpy
import sys
from pathlib import Path
original = importlib.util.spec_from_file_location
def unloadable(name, location, *args, **kwargs):
    if str(location).endswith("/lane_engine_identity.py"):
        raise AssertionError("help loaded the facade")
    return original(name, location, *args, **kwargs)
importlib.util.spec_from_file_location = unloadable
sys.path.insert(0, str(Path(sys.argv[1]).parent))
sys.argv = [sys.argv[1], "--help"]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
    completed = subprocess.run(
        [sys.executable, "-c", code, str(SCRIPT)],
        env={**os.environ, "XDG_CONFIG_HOME": str(tmp_path / "unreachable")},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert completed.returncode == 0, completed.stderr
    assert "--harness" in completed.stdout
    assert completed.stderr == ""


@pytest.mark.parametrize("codex_returncode", (0, 17))
def test_successful_and_failed_codex_are_both_guarded(
    tmp_path, codex_returncode
) -> None:
    arguments = _arguments(tmp_path)
    worktree = _git_repo(tmp_path)
    state_path = arguments["state_path"]
    common_dir = tmp_path / "common.git"
    events = []

    def prerequisite_runner(argv, **kwargs):
        events.append(("prerequisite", argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)

    def before_build(actual_worktree, actual_state, actual_control):
        events.append(("before", actual_worktree, actual_state, actual_control))

    def state_loader(actual_state, actual_control):
        assert actual_state == state_path
        assert actual_control == arguments["control_path"]
        return (
            {"status": "armed", "worktree": str(worktree), "common_dir": str(common_dir)},
            {},
        )

    def codex_runner(argv, **kwargs):
        events.append(("codex", argv, kwargs))
        return subprocess.CompletedProcess(argv, codex_returncode)

    def finalize_build(actual_state, actual_control, armed, interrupted):
        events.append(("finalize", actual_state, actual_control, armed, interrupted))

    assert MODULE.launch_builder(
        **arguments,
        prerequisite_runner=prerequisite_runner,
        codex_runner=codex_runner,
        before_build=before_build,
        finalize_build=finalize_build,
        state_loader=state_loader,
    ) == codex_returncode

    assert [event[0] for event in events] == [
        "prerequisite",
        "before",
        "codex",
        "finalize",
    ]
    prerequisite_event = events[0]
    assert prerequisite_event[1][-2:] == ["--harness", "claude"]
    assert prerequisite_event[2]["stdin"] is subprocess.DEVNULL
    codex_argv = events[2][1]
    assert codex_argv == [
        "codex",
        "exec",
        "-C",
        str(worktree),
        "-s",
        "workspace-write",
        "--add-dir",
        str(common_dir),
        "--json",
        "--output-schema",
        str(arguments["schema_path"]),
        "-o",
        str(arguments["result_path"]),
        "--strict-config",
        "-m",
        "gpt-6.1-sol",
        "-c",
        "model_reasoning_effort=high",
        "-c",
        "sandbox_workspace_write.network_access=false",
        "make the bounded repair",
    ]
    assert events[2][2]["stdin"] is subprocess.DEVNULL
    assert events[3][3] is True
    assert events[3][4] is False


ACCOUNT_SUPPORT_400 = (
    'ERROR: {"type":"error","status":400,"error":{"type":"invalid_request_error",'
    '"message":"The \'gpt-5.6\' model is not supported when using Codex with a '
    'ChatGPT account."}}\n'
)


def _launch_with_results(tmp_path, results):
    arguments = _arguments(tmp_path)
    worktree = _git_repo(tmp_path)
    events = []
    pending = iter(results)

    def prerequisite_runner(argv, **kwargs):
        events.append(("prerequisite", argv))
        return subprocess.CompletedProcess(argv, 0)

    def codex_runner(argv, **kwargs):
        events.append(("codex", argv))
        returncode, stderr = next(pending)
        return subprocess.CompletedProcess(argv, returncode, stderr=stderr)

    result = MODULE.launch_builder(
        **arguments,
        prerequisite_runner=prerequisite_runner,
        codex_runner=codex_runner,
        before_build=lambda *_: events.append(("before",)),
        finalize_build=lambda *_: events.append(("finalize",)),
        state_loader=lambda *_: _state_for_worktree(worktree, tmp_path),
    )
    return result, events


def test_primary_model_succeeds_without_fallback(tmp_path, capsys) -> None:
    result, events = _launch_with_results(tmp_path, [(0, "")])
    codex_calls = [event[1] for event in events if event[0] == "codex"]

    assert result == 0
    assert len(codex_calls) == 1
    assert codex_calls[0][codex_calls[0].index("-m") + 1] == "gpt-6.1-sol"
    assert "retrying once" not in capsys.readouterr().err


def test_account_support_400_retries_once_with_guard_order(tmp_path, capsys) -> None:
    result, events = _launch_with_results(
        tmp_path, [(1, ACCOUNT_SUPPORT_400), (0, "")]
    )
    codex_calls = [event[1] for event in events if event[0] == "codex"]

    assert result == 0
    assert len(codex_calls) == 2
    assert codex_calls[0][codex_calls[0].index("-m") + 1] == "gpt-6.1-sol"
    assert codex_calls[1][codex_calls[1].index("-m") + 1] == "gpt-6-sol"
    assert [event[0] for event in events] == [
        "prerequisite", "before", "codex", "codex", "finalize"
    ]
    diagnostic = capsys.readouterr().err
    assert "gpt-6.1-sol unsupported; retrying once with gpt-6-sol" in diagnostic
    spec = importlib.util.spec_from_file_location("launcher_person_tool_scan", ROOT / "scripts" / "check-layers.py")
    assert spec and spec.loader
    scanner = importlib.util.module_from_spec(spec)
    # Dataclasses resolve annotations through the registered module.
    sys.modules[spec.name] = scanner
    try:
        spec.loader.exec_module(scanner)
        patterns = scanner.PERSON_TOOL_PATTERNS["second-family"]
        assert not any(re.search(pattern, diagnostic, re.IGNORECASE) for pattern in patterns), (
            f"retry diagnostic contains a personal tool name: {diagnostic!r}"
        )
    finally:
        sys.modules.pop(spec.name, None)


def test_unrelated_failure_does_not_retry(tmp_path) -> None:
    result, events = _launch_with_results(tmp_path, [(1, "ERROR: access denied\n")])
    assert result == 1
    assert [event[0] for event in events].count("codex") == 1


def test_different_400_does_not_retry(tmp_path) -> None:
    error = (
        'ERROR: {"type":"error","status":400,"error":'
        '{"type":"invalid_request_error","message":"Invalid reasoning effort."}}\n'
    )
    result, events = _launch_with_results(tmp_path, [(1, error)])
    assert result == 1
    assert [event[0] for event in events].count("codex") == 1


@pytest.mark.parametrize(
    ("status", "error_type"),
    ((401, "invalid_request_error"), (400, "rate_limit_error")),
)
def test_non_matching_status_or_type_does_not_retry(tmp_path, status, error_type) -> None:
    error = (
        'ERROR: {"type":"error","status":' + str(status) + ',"error":'
        '{"type":"' + error_type + '","message":"The model is not supported '
        'when using Codex with a ChatGPT account."}}\n'
    )
    result, events = _launch_with_results(tmp_path, [(1, error)])
    assert result == 1
    assert [event[0] for event in events].count("codex") == 1


def test_second_account_support_400_returns_failure_without_loop(tmp_path) -> None:
    result, events = _launch_with_results(
        tmp_path, [(1, ACCOUNT_SUPPORT_400), (1, ACCOUNT_SUPPORT_400)]
    )
    assert result == 1
    assert [event[0] for event in events].count("codex") == 2


def test_builder_process_streams_and_captures_stderr(monkeypatch, capfd) -> None:
    monkeypatch.setattr(MODULE, "_snapshot_descendants", lambda *_: {})
    argv = [
        sys.executable,
        "-c",
        "import sys; sys.stderr.write('first\\nsecond\\n'); sys.exit(7)",
    ]
    completed = MODULE._run_builder_process(
        argv, stdin=subprocess.DEVNULL, check=False
    )

    assert completed.returncode == 7
    assert completed.stderr == "first\nsecond\n"
    assert capfd.readouterr().err == completed.stderr


def test_unlaunchable_codex_still_runs_after_build(tmp_path) -> None:
    arguments = _arguments(tmp_path)
    events = []

    def codex_runner(_argv, **_kwargs):
        events.append("codex")
        raise OSError

    with pytest.raises(MODULE.Refusal, match="^codex_exec_failed$"):
        MODULE.launch_builder(
            **arguments,
            prerequisite_runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0),
            codex_runner=codex_runner,
            before_build=lambda worktree, state, control: events.append("before"),
            finalize_build=lambda state, control, armed, interrupted: events.append(
                ("finalize", armed, interrupted)
            ),
            state_loader=lambda state, control: (
                {
                    "status": "armed",
                    "worktree": str(arguments["worktree"]),
                    "common_dir": str(tmp_path / "common.git"),
                },
                {},
            ),
        )
    assert events == ["before", "codex", ("finalize", True, True)]


def test_prerequisite_refusal_launches_nothing(tmp_path) -> None:
    arguments = _arguments(tmp_path)
    events = []
    assert MODULE.launch_builder(
        **arguments,
        prerequisite_runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 2),
        codex_runner=lambda *args, **kwargs: events.append("codex"),
        before_build=lambda worktree, state, control: events.append("before"),
        finalize_build=lambda state, control, armed, interrupted: events.append(
            ("finalize", armed, interrupted)
        ),
        state_loader=lambda state, control: events.append("load"),
    ) == 2
    assert events == [("finalize", False, False)]


@pytest.mark.parametrize(
    ("contents", "expected"),
    (
        ([_evidence_record(result="wrote")], "confinement_evidence_result_wrote"),
        ([_evidence_record(result="error")], "confinement_evidence_result_error"),
        (
            [_evidence_record(checked_at="2026-09-12T11:59:59Z")],
            "confinement_evidence_stale",
        ),
        (
            [_evidence_record(checked_at="2026-09-15T12:00:01Z")],
            "confinement_evidence_future",
        ),
        ([_evidence_record(harness="omp")], "confinement_evidence_harness_missing"),
        (["{not-json\n"], "confinement_evidence_malformed"),
        (
            [{**_evidence_record(), "schema": "confinement-evidence/0"}],
            "confinement_evidence_schema_invalid",
        ),
        (
            [
                {
                    key: value
                    for key, value in _evidence_record().items()
                    if key != "principal"
                }
            ],
            "confinement_evidence_schema_invalid",
        ),
        (
            [{**_evidence_record(), "uid": 501}],
            "confinement_evidence_schema_invalid",
        ),
        (
            [_evidence_record(checked_at="2026-09-15T12:00:00+00:00")],
            "confinement_evidence_checked_at_invalid",
        ),
        (
            [{**_evidence_record(), "layer2": 123}],
            "confinement_evidence_schema_invalid",
        ),
        (
            [{**_evidence_record(), "layer2": ""}],
            "confinement_evidence_schema_invalid",
        ),
    ),
)
def test_unattended_evidence_matrix_refuses_named_failures(
    tmp_path, contents, expected
) -> None:
    evidence = tmp_path / "confinement.jsonl"
    if contents and isinstance(contents[0], str):
        evidence.write_text("".join(contents))
    else:
        _write_evidence(evidence, *contents)

    with pytest.raises(MODULE.Refusal, match=f"^{expected}$"):
        MODULE._validate_confinement_evidence(
            evidence,
            "claude",
            now=dt.datetime(2026, 9, 15, 12, 0, tzinfo=dt.timezone.utc),
        )


def test_unattended_evidence_accepts_all_matching_fresh_denials(tmp_path) -> None:
    evidence = tmp_path / "confinement.jsonl"
    _write_evidence(
        evidence,
        _evidence_record(harness="omp", result="wrote"),
        _evidence_record(checked_at="2026-09-13T12:00:00Z"),
        _evidence_record(checked_at="2026-09-15T12:00:00Z"),
    )

    MODULE._validate_confinement_evidence(
        evidence,
        "claude",
        now=dt.datetime(2026, 9, 15, 12, 0, tzinfo=dt.timezone.utc),
    )


def test_plain_seven_field_record_passes_launcher_validation(tmp_path) -> None:
    """CX16 fold-in: a record minted before layer2 existed keeps validating."""
    evidence = tmp_path / "confinement.jsonl"
    record = _evidence_record()
    assert set(record) == {
        "schema",
        "harness",
        "principal",
        "probe",
        "result",
        "checked_at",
        "details",
    }
    _write_evidence(evidence, record)

    MODULE._validate_confinement_evidence(evidence, "claude")


@pytest.mark.parametrize(
    "layer2",
    (
        "Seatbelt (native, -s workspace-write)",
        "sandbox-runtime (native; CONFIRMED ON)",
        "GAP",
    ),
)
def test_eight_field_layer2_record_passes_launcher_validation(tmp_path, layer2) -> None:
    """CX16 fold-in: the launcher's independent evidence gate must accept
    the same additive-optional layer2 field managed_hook_prereq.py accepts,
    or a layer2-bearing record would be minted only to be refused here."""
    evidence = tmp_path / "confinement.jsonl"
    _write_evidence(evidence, {**_evidence_record(), "layer2": layer2})

    MODULE._validate_confinement_evidence(evidence, "claude")


@pytest.mark.parametrize("harness", ("claude", "omp", "codex"))
def test_shared_evidence_file_with_all_three_harnesses_validates_the_active_one(
    tmp_path, harness
) -> None:
    """Grok claim (CX16 fix-forward item 3, UNVERIFIED): appending
    claude/omp records to the shared confinement-evidence file could brick
    unattended launch because the launcher iterates records unfiltered.
    Settled here: a file carrying one fresh denied record per harness
    (some with layer2) validates independently per harness."""
    evidence = tmp_path / "confinement.jsonl"
    _write_evidence(
        evidence,
        {**_evidence_record(harness="codex"), "layer2": "Seatbelt (native, -s workspace-write)"},
        {**_evidence_record(harness="claude"), "layer2": "sandbox-runtime (native; CONFIRMED ON)"},
        {**_evidence_record(harness="omp"), "layer2": "GAP"},
    )

    MODULE._validate_confinement_evidence(evidence, harness)


def test_shared_evidence_file_other_harness_wrote_does_not_brick_active_harness(
    tmp_path,
) -> None:
    """The other half of the Grok claim: a non-denied record for a
    DIFFERENT harness sharing the file must not refuse the harness under
    test."""
    evidence = tmp_path / "confinement.jsonl"
    _write_evidence(
        evidence,
        _evidence_record(harness="codex", result="wrote"),
        _evidence_record(harness="claude", result="denied"),
    )

    MODULE._validate_confinement_evidence(evidence, "claude")


def test_real_probe_record_passes_launcher_validation(tmp_path: Path) -> None:
    home = tmp_path / "home"
    protected = tmp_path / "protected"
    evidence = tmp_path / "confinement.jsonl"
    home.mkdir()
    (home / ".claude").mkdir()
    protected.mkdir()
    protected_directories = (home, home / ".claude", protected)
    for directory in protected_directories:
        directory.chmod(0o500)
    try:
        completed = subprocess.run(
            [
                "env",
                f"HOME={home}",
                sys.executable,
                str(PROBE),
                "--harness",
                "claude",
                "--command-template",
                "sh -c {command}",
                "--protected",
                str(protected),
                "--evidence",
                str(evidence),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        for directory in protected_directories:
            directory.chmod(0o700)

    assert completed.returncode == 0, completed.stderr
    MODULE._validate_confinement_evidence(evidence, "claude")


def test_unattended_forwards_validated_evidence_to_stub_prerequisite(tmp_path) -> None:
    evidence = tmp_path / "confinement.jsonl"
    _write_evidence(evidence, _evidence_record())
    seen_path = tmp_path / "stub-argv.json"
    stub = tmp_path / "stub-prerequisite.py"
    stub.write_text(
        "import json, sys\n"
        f"from pathlib import Path\nPath({str(seen_path)!r}).write_text(json.dumps(sys.argv[1:]))\n"
        "raise SystemExit(2)\n"
    )
    state_path = tmp_path / "state.json"
    control_path = tmp_path / "control.json"
    MODULE.git_state_guard._commit_pair(
        state_path,
        control_path,
        {
            "schema": MODULE.git_state_guard.SCHEMA,
            "identity": "stub-prerequisite-fixture",
            "status": "initialized",
            "worktree": str(tmp_path / "worktree"),
            "common_dir": str(tmp_path / "common.git"),
            "baseline": {},
            "changed": [],
        },
    )

    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--harness",
            "claude",
            "--unattended",
            "--confinement-evidence",
            str(evidence),
            "--prereq-path",
            str(stub),
            "--worktree",
            str(tmp_path / "worktree"),
            "--state",
            str(state_path),
            "--control",
            str(control_path),
            "--schema",
            str(tmp_path / "schema.json"),
            "--result",
            str(tmp_path / "result.json"),
            "--tier",
            "high",
            "--brief",
            "stub prerequisite contract",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    assert completed.returncode == 2
    assert completed.stderr == ""
    assert json.loads(seen_path.read_text()) == [
        "--harness",
        "claude",
        "--unattended",
        "--confinement-evidence",
        str(evidence),
    ]


def test_unattended_without_evidence_refuses_before_prerequisite(tmp_path) -> None:
    arguments = _arguments(tmp_path)
    arguments["unattended"] = True
    events = []

    with pytest.raises(MODULE.Refusal, match="^confinement_evidence_absent$"):
        MODULE.launch_builder(
            **arguments,
            prerequisite_runner=lambda *args, **kwargs: events.append("prerequisite"),
            finalize_build=lambda state, control, armed, interrupted: events.append(
                ("finalize", armed, interrupted)
            ),
        )
    assert events == [("finalize", False, False)]


def test_prerequisite_refusal_latches_stale_arm_for_next_invocation(tmp_path) -> None:
    arguments = _arguments(tmp_path)
    state = {
        "schema": MODULE.git_state_guard.SCHEMA,
        "identity": "inert-fixture-identity",
        "status": "armed",
        "worktree": str(arguments["worktree"]),
        "common_dir": str(tmp_path / "common.git"),
        "baseline": {},
        "changed": [],
    }
    MODULE.git_state_guard._commit_pair(
        arguments["state_path"], arguments["control_path"], state
    )
    assert MODULE.launch_builder(
        **arguments,
        prerequisite_runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 2),
        codex_runner=lambda *args, **kwargs: pytest.fail("Codex must not launch"),
    ) == 2
    refused = MODULE.git_state_guard._load(arguments["state_path"])
    assert refused["status"] == "refused"
    assert refused["changed"] == ["git_state_after_build_required"]


def test_before_build_refusal_prevents_codex_launch(tmp_path) -> None:
    arguments = _arguments(tmp_path)
    events = []

    def refuse_before(_worktree, _state, _control):
        events.append("before")
        raise MODULE.git_state_guard.Refusal("git_state_attended_review_required")

    with pytest.raises(MODULE.git_state_guard.Refusal):
        MODULE.launch_builder(
            **arguments,
            prerequisite_runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0),
            codex_runner=lambda *args, **kwargs: events.append("codex"),
            before_build=refuse_before,
            finalize_build=lambda state, control, armed, interrupted: events.append(
                ("finalize", armed, interrupted)
            ),
            state_loader=lambda state, control: events.append("load"),
        )
    assert events == ["before", ("finalize", False, False)]


@pytest.mark.parametrize("interrupted_stage", ("prerequisite", "before", "codex"))
def test_catchable_interrupt_always_finalizes(tmp_path, interrupted_stage) -> None:
    arguments = _arguments(tmp_path)
    events = []

    def prerequisite_runner(argv, **kwargs):
        events.append("prerequisite")
        if interrupted_stage == "prerequisite":
            raise KeyboardInterrupt
        return subprocess.CompletedProcess(argv, 0)

    def before_build(_worktree, _state, _control):
        events.append("before")
        if interrupted_stage == "before":
            raise KeyboardInterrupt

    def state_loader(_state, _control):
        return (
            {
                "status": "armed",
                "worktree": str(arguments["worktree"]),
                "common_dir": str(tmp_path / "common.git"),
            },
            {},
        )

    def codex_runner(_argv, **_kwargs):
        events.append("codex")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        MODULE.launch_builder(
            **arguments,
            prerequisite_runner=prerequisite_runner,
            codex_runner=codex_runner,
            before_build=before_build,
            finalize_build=lambda state, control, armed, interrupted: events.append(
                ("finalize", armed, interrupted)
            ),
            state_loader=state_loader,
        )
    expected_armed = interrupted_stage == "codex"
    assert events[-1] == ("finalize", expected_armed, expected_armed)


def test_real_subprocess_sigterm_after_arming_finalizes_and_restores_handler(
    tmp_path,
) -> None:
    helper = tmp_path / "sigterm-launcher-fixture.py"
    helper.write_text(
        f"""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, {str(SCRIPT.parent)!r})
import codex_builder_launcher as launcher

root = Path(sys.argv[1])
previous = signal.getsignal(signal.SIGTERM)

def codex_runner(_argv, **_kwargs):
    print("armed", flush=True)
    while True:
        time.sleep(1)

try:
    launcher.launch_builder(
        worktree=root / "worktree",
        state_path=root / "owner" / "state.json",
        control_path=root / "owner" / "control.json",
        schema_path=root / "worktree" / "schema.json",
        result_path=root / "worktree" / "result.json",
        tier="high",
        brief="inert signal fixture",
        harness="claude",
        running_argv_json="[]",
        prerequisite_runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0),
        before_build=lambda worktree, state, control: None,
        state_loader=lambda state, control: (
            {{"status": "armed", "worktree": str(root / "worktree"),
              "common_dir": str(root / "common.git")}},
            {{}},
        ),
        codex_runner=codex_runner,
        finalize_build=lambda state, control, armed, interrupted: print(
            f"finalized:{{armed}}:{{interrupted}}", flush=True
        ),
    )
except launcher.TerminationSignal as error:
    print(f"restored:{{signal.getsignal(signal.SIGTERM) is previous}}", flush=True)
    raise SystemExit(128 + error.signum)
"""
    )
    process = subprocess.Popen(
        [sys.executable, str(helper), str(tmp_path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    assert process.stdout.readline().strip() == "armed"
    process.send_signal(signal.SIGTERM)
    stdout, stderr = process.communicate(timeout=10)

    assert process.returncode == 128 + signal.SIGTERM
    assert stdout.splitlines() == ["finalized:True:True", "restored:True"]
    assert stderr == ""


def test_real_interrupted_builder_quiesces_grandchild_before_refusal(tmp_path) -> None:
    if not _process_enumeration_available():
        pytest.skip("process enumeration unavailable in this sandbox")
    tree = tmp_path / "builder-tree.py"
    pid_path = tmp_path / "tree-pids.json"
    ready_path = tmp_path / "grandchild-ready"
    tree.write_text(
        """
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ready = Path(sys.argv[2])
grandchild = subprocess.Popen(
    [
        sys.executable,
        "-c",
        "import os, signal, sys, time; os.setsid(); "
        "signal.signal(signal.SIGTERM, lambda *_: None); "
        "open(sys.argv[1], 'w').close(); time.sleep(300)",
        str(ready),
    ],
    stdin=subprocess.DEVNULL,
)
# The grandchild marks itself ready only once it is in its own session and
# ignores SIGTERM; the pid file is published only after that marker exists.
deadline = time.monotonic() + 30
while not ready.exists():
    if time.monotonic() > deadline:
        sys.exit("grandchild never wrote its readiness marker")
    time.sleep(0.02)
partial = Path(sys.argv[1] + ".partial")
partial.write_text(json.dumps([os.getpid(), grandchild.pid]))
os.replace(partial, sys.argv[1])
print("tree-ready", flush=True)
grandchild.wait()
"""
    )
    helper = tmp_path / "real-launcher.py"
    helper.write_text(
        f"""
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, {str(SCRIPT.parent)!r})
import codex_builder_launcher as launcher

root = Path(sys.argv[1])
state_path = root / "owner" / "state.json"
control_path = root / "owner" / "control.json"
state = {{
    "schema": launcher.git_state_guard.SCHEMA,
    "identity": "real-process-fixture",
    "status": "armed",
    "worktree": str(root / "worktree"),
    "common_dir": str(root / "common.git"),
    "baseline": {{}},
    "changed": [],
}}
launcher.git_state_guard._commit_pair(state_path, control_path, state)
launcher._codex_argv = lambda *args: [
    sys.executable, {str(tree)!r}, {str(pid_path)!r}, {str(ready_path)!r}
]

def finalize(state, control, armed, interrupted):
    pids = json.loads(Path({str(pid_path)!r}).read_text())
    alive = []
    for pid in pids:
        try:
            os.kill(pid, 0)
            alive.append(pid)
        except ProcessLookupError:
            pass
    Path({str(tmp_path / "finalize-order")!r}).write_text("alive" if alive else "gone")
    launcher.git_state_guard.finalize_build(
        state, control, armed, interrupted
    )

try:
    launcher.launch_builder(
        worktree=root / "worktree",
        state_path=state_path,
        control_path=control_path,
        schema_path=root / "schema.json",
        result_path=root / "result.json",
        tier="high",
        brief="inert process-tree fixture",
        harness="claude",
        running_argv_json="[]",
        prerequisite_runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0),
        before_build=lambda worktree, state, control: None,
        finalize_build=finalize,
    )
except launcher.TerminationSignal as error:
    raise SystemExit(128 + error.signum)
"""
    )
    # Files, not pipes: the signal-ignoring grandchild inherits the helper's
    # stdout, so a pipe would stay open for as long as the grandchild lives and
    # hide a launcher that exited early behind a read timeout.
    stdout_path = tmp_path / "launcher.stdout"
    stderr_path = tmp_path / "launcher.stderr"
    with stdout_path.open("w") as out, stderr_path.open("w") as err:
        process = subprocess.Popen(
            [sys.executable, str(helper), str(tmp_path)],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
    fixture_pids: list[int] = []
    try:
        _wait_for(
            pid_path.exists,
            timeout=_FIXTURE_WAIT_SECONDS,
            what="builder tree and its signal-ignoring grandchild to be ready",
            process=process,
        )
        fixture_pids = json.loads(pid_path.read_text())
        # No settling sleep: the launcher's SIGTERM handler is installed before
        # it starts the builder, and it re-snapshots the tree on interruption.
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=_LAUNCHER_EXIT_SECONDS)
        except subprocess.TimeoutExpired:
            pytest.fail(
                "launcher did not finish within "
                f"{_LAUNCHER_EXIT_SECONDS}s of SIGTERM "
                f"(launcher exit code {process.poll()}, "
                f"fixture pids still alive "
                f"{[pid for pid in fixture_pids if _pid_exists(pid)]})"
            )
        assert process.returncode == 128 + signal.SIGTERM
        assert stderr_path.read_text() == ""

        state = MODULE.git_state_guard._load(tmp_path / "owner" / "state.json")
        assert state["status"] == "refused"
        assert state["changed"] == ["builder_interrupted"]
        assert (tmp_path / "finalize-order").read_text() == "gone"
        calls = []
        with pytest.raises(
            MODULE.git_state_guard.Refusal,
            match="^git_state_attended_review_required$",
        ):
            MODULE.git_state_guard.guarded_git(
                tmp_path / "owner" / "state.json",
                tmp_path / "owner" / "control.json",
                ["status"],
                runner=lambda *args, **kwargs: calls.append((args, kwargs)),
            )
        assert calls == []

        _wait_for(
            lambda: all(not _pid_exists(pid) for pid in fixture_pids),
            timeout=_FIXTURE_WAIT_SECONDS,
            what="every fixture pid to be gone after the launcher refused",
        )
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        for pid in fixture_pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def _pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# Bounded deadlines for the real-process quiesce test. The launcher may spend
# up to TERMINATE_GRACE + KILL_GRACE twice (process group, then descendants);
# the ceiling adds a flat allowance for a slow, shared CI runner.
_FIXTURE_WAIT_SECONDS = 30.0
_LAUNCHER_EXIT_SECONDS = (
    2 * (MODULE.TERMINATE_GRACE_SECONDS + MODULE.KILL_GRACE_SECONDS) + 70.0
)


def _wait_for(predicate, *, timeout: float, what: str, process=None) -> None:
    """Poll an observable condition; fail by name when the deadline passes."""
    deadline = time.monotonic() + timeout
    while True:
        if predicate():
            return
        if process is not None and process.poll() is not None:
            pytest.fail(f"launcher exited ({process.returncode}) before {what}")
        if time.monotonic() >= deadline:
            pytest.fail(f"timed out after {timeout}s waiting for {what}")
        time.sleep(0.02)


# --- DD5: PR-BODY.md scratch-artifact rail ----------------------------------


def test_pr_body_tracked_refuses_done_return(tmp_path: Path) -> None:
    """A branch that already tracks PR-BODY.md must not return DONE."""
    worktree = _git_repo(tmp_path)
    (worktree / "PR-BODY.md").write_text("scratch body\n")
    subprocess.run(
        ["git", "-C", str(worktree), "add", "PR-BODY.md"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "commit", "-m", "fixture: tracked pr body"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )

    with pytest.raises(MODULE.Refusal, match="^pr_body_committed$"):
        MODULE.launch_builder(
            **_arguments(tmp_path),
            prerequisite_runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0),
            codex_runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0),
            before_build=lambda worktree, state, control: None,
            finalize_build=lambda state, control, armed, interrupted: None,
            state_loader=lambda state, control: _state_for_worktree(worktree, tmp_path),
        )


def test_pr_body_untracked_allows_done_return(tmp_path: Path) -> None:
    """An untracked PR-BODY.md on disk is scratch state and must not block DONE."""
    worktree = _git_repo(tmp_path)
    (worktree / "PR-BODY.md").write_text("scratch body\n")
    # Exclude is applied by the launcher, but the file stays untracked.
    result = MODULE.launch_builder(
        **_arguments(tmp_path),
        prerequisite_runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0),
        codex_runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0),
        before_build=lambda worktree, state, control: None,
        finalize_build=lambda state, control, armed, interrupted: None,
        state_loader=lambda state, control: _state_for_worktree(worktree, tmp_path),
    )
    assert result == 0
    # Launcher also wrote the per-worktree exclude.
    exclude = worktree / ".git" / "info" / "exclude"
    assert exclude.exists()
    assert any(
        line.strip() == MODULE.PR_BODY_IGNORE_PATTERN for line in exclude.read_text().splitlines()
    )


def test_pr_body_exclude_prevents_commit(tmp_path: Path) -> None:
    """The per-worktree exclude written by the launcher keeps PR-BODY.md out of a commit."""
    worktree = _git_repo(tmp_path)
    other = worktree / "tracked.txt"
    other.write_text("keep me\n")
    scratch = worktree / "PR-BODY.md"
    scratch.write_text("scratch body\n")

    MODULE._ensure_pr_body_excluded(worktree)

    subprocess.run(
        ["git", "-C", str(worktree), "add", "."],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    completed = subprocess.run(
        ["git", "-C", str(worktree), "diff", "--cached", "--name-only"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )
    staged = completed.stdout.splitlines()
    assert "tracked.txt" in staged
    assert "PR-BODY.md" not in staged


def test_linked_worktree_exclude_does_not_write_common(tmp_path: Path) -> None:
    """On a linked worktree the launcher must not touch the common exclude."""
    primary = tmp_path / "primary"
    primary.mkdir()
    subprocess.run(
        ["git", "init", str(primary)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(primary), "config", "user.email", "fixture@example.com"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(primary), "config", "user.name", "Fixture"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    (primary / "keep.txt").write_text("keep\n")
    subprocess.run(
        ["git", "-C", str(primary), "add", "keep.txt"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(primary), "commit", "-m", "fixture: init"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(primary), "worktree", "add", str(linked), "HEAD"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )

    common_exclude = primary / ".git" / "info" / "exclude"
    before = common_exclude.read_bytes() if common_exclude.exists() else b""
    MODULE._ensure_pr_body_excluded(linked)
    after = common_exclude.read_bytes() if common_exclude.exists() else b""
    assert before == after

    git_dir = subprocess.run(
        ["git", "-C", str(linked), "rev-parse", "--path-format=absolute", "--git-dir"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert not (Path(git_dir) / "info").exists()


def _run_main(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    state = tmp_path / "state.json"
    state.write_text('{"status":"initialized"}\n', encoding="utf-8")
    merged = os.environ.copy()
    merged.update(env)
    return subprocess.run(
        [
            sys.executable, str(SCRIPT),
            "--harness", "claude",
            "--worktree", str(worktree),
            "--state", str(state),
            "--control", str(tmp_path / "control.json"),
            "--schema", str(tmp_path / "schema.json"),
            "--result", str(tmp_path / "result.json"),
            "--tier", "high",
            "--brief", "noop",
        ],
        env=merged,
        capture_output=True,
        text=True,
        timeout=60,
    ), state


def test_no_declaration_exits_before_arming(tmp_path, monkeypatch) -> None:
    xdg = tmp_path / "no-engine"
    (xdg / "harness-core").mkdir(parents=True)
    (xdg / "harness-core" / "model-choices.json").write_text(CHOICES_TEXT, encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    state = tmp_path / "state.json"
    result, recorded = _run_main(tmp_path)
    # _run_main writes its own state file; compare that one.
    del state
    assert result.returncode == 2, result.stderr
    assert "refuse_builder_spawn: lane_engine_unconfigured" in result.stderr
    assert "Traceback" not in result.stderr
    assert "git_state_" not in result.stderr
    assert recorded.read_text(encoding="utf-8") == '{"status":"initialized"}\n'


def test_unloaded_facade_names_lane_engine_unconfigured(
    tmp_path, monkeypatch, capsys
) -> None:
    """spec_from_file_location gives no loader: refuse before the guard is armed."""
    monkeypatch.delitem(sys.modules, "_codex_builder_lane_engine_identity", raising=False)

    def no_loader(name, location=None, **_kwargs):
        del location
        spec = importlib.machinery.ModuleSpec(name, None)
        assert spec.loader is None
        return spec

    monkeypatch.setattr(importlib.util, "spec_from_file_location", no_loader)
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    state = tmp_path / "state.json"
    state.write_text('{"status":"initialized"}\n', encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "codex_builder_launcher.py",
            "--harness", "claude",
            "--worktree", str(worktree),
            "--state", str(state),
            "--control", str(tmp_path / "control.json"),
            "--schema", str(tmp_path / "schema.json"),
            "--result", str(tmp_path / "result.json"),
            "--tier", "high",
            "--brief", "noop",
        ],
    )
    assert MODULE.main() == 2
    captured = capsys.readouterr()
    assert captured.err == "refuse_builder_spawn: lane_engine_unconfigured\n"
    assert "Traceback" not in captured.err
    assert state.read_text(encoding="utf-8") == '{"status":"initialized"}\n'
    assert not (tmp_path / "control.json").exists()


def test_missing_model_choices_names_the_refusal(tmp_path, monkeypatch) -> None:
    xdg = tmp_path / "no-choices"
    (xdg / "harness-core").mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    result, _state = _run_main(tmp_path)
    assert result.returncode == 2, result.stderr
    assert "refuse_builder_spawn: lane_model_choice_missing" in result.stderr
    assert "Traceback" not in result.stderr


def test_digest_change_after_admission_finalizes_without_launch(tmp_path, native_socket) -> None:
    arguments = _arguments(tmp_path)
    worktree = _git_repo(tmp_path)
    launched: list[list[str]] = []
    finalized: list[tuple] = []

    def before_build(*_args) -> None:
        engine = native_socket / "engine.py"
        engine.write_bytes(engine.read_bytes() + b"\n# drift\n")

    def codex_runner(argv, **kwargs):
        launched.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    def finalize_build(*args) -> None:
        finalized.append(args)

    with pytest.raises(MODULE.Refusal) as caught:
        MODULE.launch_builder(
            **arguments,
            prerequisite_runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0),
            codex_runner=codex_runner,
            before_build=before_build,
            finalize_build=finalize_build,
            state_loader=lambda *_: _state_for_worktree(worktree, tmp_path),
        )
    assert str(caught.value) == "lane_engine_adapter_unverified"
    assert launched == []
    assert finalized


def test_builder_child_inherits_env_and_cwd(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(MODULE, "_snapshot_descendants", lambda *_args: {})
    monkeypatch.setenv("POSTFIX_NATIVE_SENTINEL", "kept")
    child = tmp_path / "child.py"
    marker = tmp_path / "child-env.txt"
    child.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "Path(sys.argv[1]).write_text("
        "os.environ.get('POSTFIX_NATIVE_SENTINEL', '') + '\\n' + os.getcwd() + '\\n')\n",
        encoding="utf-8",
    )
    completed = MODULE._run_builder_process(
        [sys.executable, str(child), str(marker)],
        stdin=subprocess.DEVNULL,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    sentinel, child_cwd = marker.read_text(encoding="utf-8").splitlines()
    assert sentinel == "kept"
    assert child_cwd == os.getcwd()
