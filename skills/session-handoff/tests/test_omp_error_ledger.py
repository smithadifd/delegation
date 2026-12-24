"""omp_error_ledger.py (CF7 / INPUT (jj)).

Runs the CLI against the redacted six-exit fixture:

  tests/fixtures/omp_error_ledger/sample_session.jsonl

which carries six real non-zero bash tool exits plus the #295 phantom — a
`ls -d … || echo` command whose tool exit was 0. The stamp's error count
must equal the transcript's: six lines, footer 6, phantom not counted.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "skills" / "session-handoff" / "omp_error_ledger.py"
FIXTURE = ROOT / "tests" / "fixtures" / "omp_error_ledger" / "sample_session.jsonl"

SEP = " · "
# The refusal names the adapter sessions root the facade supplies, so the
# fixed part is only this prefix; each test appends its own fixture root.
REFUSAL_PREFIX = "refusing path not under the adapter sessions root"
OBSOLETE_REFUSAL_PHRASE = "~/.omp/agent/sessions/"


def _refusal_line(root: Path, path: Path) -> str:
    return f"omp_error_ledger.py: {REFUSAL_PREFIX} {root}/: {path}\n"


def _fake_home_sessions(tmp_path: Path) -> tuple[dict, Path]:
    """A scratch HOME and the sessions root the adapter derives from it."""
    fake_home = tmp_path / "fake-home"
    sessions = fake_home / ".omp" / "agent" / "sessions"
    sessions.mkdir(parents=True)
    return {**os.environ, "HOME": str(fake_home)}, sessions


ADAPTER_ROOT_LINE = '    return Path.home() / ".omp" / "agent" / "sessions"\n'


def _write_usage_pin(config_home: Path, *, supplied_root: Path | None = None) -> None:
    """Pin the usage adapter; ``supplied_root`` makes it return that root.

    The default adapter derives its root from the process home. Passing a
    root rewrites only that one line, so a test can prove the refusal names
    what the facade supplied rather than anything derived from HOME.
    """
    os.environ["XDG_CONFIG_HOME"] = str(config_home)
    path = ROOT / "scripts" / "tests" / "test_lane_engine_identity.py"
    spec = importlib.util.spec_from_file_location("usage_pin_source", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source = (module.ENGINE_FIXTURE / "engine.py").read_text(encoding="utf-8")
    if supplied_root is not None:
        assert source.count(ADAPTER_ROOT_LINE) == 1
        source = source.replace(ADAPTER_ROOT_LINE, f"    return Path({str(supplied_root)!r})\n")
    module.EngineRepo(
        config_home / "adapter",
        source=source,
        manifest=json.loads((module.ENGINE_FIXTURE / "adapter.json").read_text(encoding="utf-8")),
    )


_PIN_CONFIG: Path | None = None


@pytest.fixture(scope="module", autouse=True)
def _pin_usage_adapter(tmp_path_factory):
    global _PIN_CONFIG
    config = tmp_path_factory.mktemp("usage-pin")
    previous = os.environ.get("XDG_CONFIG_HOME")
    _write_usage_pin(config)
    _PIN_CONFIG = config
    os.environ["XDG_CONFIG_HOME"] = str(config)
    yield
    _PIN_CONFIG = None
    if previous is None:
        os.environ.pop("XDG_CONFIG_HOME", None)
    else:
        os.environ["XDG_CONFIG_HOME"] = previous


def _run(
    fixture: Path = FIXTURE, *, allow_path: bool = True, env: dict | None = None,
    pin: bool = True,
) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, str(SCRIPT)]
    if allow_path:
        cmd.append("--allow-path")
    cmd.append(str(fixture))
    child = os.environ.copy() if env is None else dict(env)
    if pin:
        child["XDG_CONFIG_HOME"] = str(_PIN_CONFIG)
    return subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        env=child,
    )


def _write_jsonl(path: Path, events: list[dict]) -> Path:
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    return path


def _call(call_id: str, command: str) -> dict:
    return {
        "type": "message",
        "message": {"role": "assistant", "content": [{
            "type": "toolCall", "id": call_id, "name": "bash",
            "arguments": {"command": command},
        }]},
    }


def _result(call_id: str, code: int, *, tool: str = "bash", text: str | None = None) -> dict:
    return {
        "type": "message", "timestamp": "2026-01-02T03:04:05Z",
        "message": {
            "role": "toolResult", "toolCallId": call_id, "toolName": tool,
            "content": [{"type": "text", "text": text if text is not None else
                         f"output\nCommand exited with code {code}"}],
            "details": {"exitCode": code}, "isError": code != 0,
        },
    }


def test_footer_matrix(tmp_path):
    events = []
    for code in (0, 1, 2, 127):
        call_id = f"code-{code}"
        events.extend((_call(call_id, f"run-code-{code}"), _result(call_id, code)))
    events.extend((
        _call("middle", "run-middle"),
        _result("middle", 2, text="Command exited with code 2\ntrailing diagnostic"),
        {"type": "message", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "Command exited with code 127"}]}},
        _call("read", "read-file"),
        _result("read", 127, tool="read"),
    ))
    result = _run(_write_jsonl(tmp_path / "footer.jsonl", events))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "2026-01-02T03:04:05Z · 1 · run-code-1",
        "2026-01-02T03:04:05Z · 2 · run-code-2",
        "2026-01-02T03:04:05Z · 127 · run-code-127",
        "2026-01-02T03:04:05Z · 2 · run-middle",
        "Total non-zero tool exits: 4",
    ]


def test_malformed_jsonl_matrix(tmp_path):
    truncated = tmp_path / "truncated.jsonl"
    truncated.write_text(json.dumps(_result("one", 1)) + "\n{\"type\":", encoding="utf-8")
    result = _run(truncated)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "2026-01-02T03:04:05Z · 1 · \nTotal non-zero tool exits: 1\n"
    assert result.stderr == ""

    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    result = _run(empty)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Total non-zero tool exits: 0\n"
    assert result.stderr == ""


@pytest.mark.xfail(strict=True, reason="non-object JSONL currently raises AttributeError")
def test_non_object_jsonl_reports_input_error(tmp_path):
    non_object = tmp_path / "non-object.jsonl"
    non_object.write_text("[]\n", encoding="utf-8")
    result = _run(non_object)
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr == f"omp_error_ledger.py: invalid session JSONL: {non_object}: expected object\n"


def test_cli_exit_codes(tmp_path):
    env, sessions = _fake_home_sessions(tmp_path)

    def invoke(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            check=False, capture_output=True, text=True, env=env,
        )

    usage = "usage: omp_error_ledger.py [--allow-path] <session.jsonl>\n"
    for args in (("-h",), ("--allow-path", "-h")):
        result = invoke(*args)
        assert (result.returncode, result.stdout, result.stderr) == (0, "", usage)
    for args in ((), ("first.jsonl", "second.jsonl")):
        result = invoke(*args)
        assert (result.returncode, result.stdout, result.stderr) == (2, "", usage)

    missing = tmp_path / "missing.jsonl"
    result = invoke("--allow-path", str(missing))
    assert (result.returncode, result.stdout, result.stderr) == (
        1, "", f"omp_error_ledger.py: no such file: {missing}\n")

    directory = tmp_path / "directory"
    directory.mkdir()
    result = invoke("--allow-path", str(directory))
    assert (result.returncode, result.stdout, result.stderr) == (
        1, "", f"omp_error_ledger.py: no such file: {directory}\n")

    outsider = _write_jsonl(tmp_path / "outside.jsonl", [])
    result = invoke(str(outsider))
    assert (result.returncode, result.stdout, result.stderr) == (
        2, "", _refusal_line(sessions, outsider))

    result = invoke("--allow-path", str(outsider))
    assert (result.returncode, result.stdout, result.stderr) == (
        0, "Total non-zero tool exits: 0\n", "")


def test_fixture_prints_exactly_six_error_lines_and_footer():
    result = _run()
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines, "expected ledger output"
    assert lines[-1] == "Total non-zero tool exits: 6"
    error_lines = lines[:-1]
    assert len(error_lines) == 6
    for line in error_lines:
        parts = line.split(SEP)
        assert len(parts) == 3, line
        ts, code, head = parts
        assert ts, line
        assert code.isdigit() and int(code) != 0, line
        assert head, line
        assert len(head) <= 80, line


def test_exit_zero_or_echo_phantom_is_not_counted():
    result = _run()
    assert result.returncode == 0, result.stderr
    body = "\n".join(result.stdout.splitlines()[:-1])
    assert "|| echo" not in body
    assert "Does not exist" not in body
    # The phantom's command is in the fixture; it must not become a ledger line.
    fixture_text = FIXTURE.read_text(encoding="utf-8")
    assert "|| echo" in fixture_text
    assert "Command exited with code 0" in fixture_text


def test_refuses_path_outside_sessions_dir_without_allow_path(tmp_path):
    """CLI seam: a path not under the adapter sessions root is exit 2.

    SWEEP #325 counted 0 of 5 exits because a stdout event stream was
    passed instead of the session file. The helper must refuse that
    class of input, naming the offending path.
    """
    env, sessions = _fake_home_sessions(tmp_path)
    outsider = tmp_path / "stdout-event-stream.jsonl"
    outsider.write_text("{}\n", encoding="utf-8")
    result = _run(outsider, allow_path=False, env=env)
    assert result.returncode == 2
    assert result.stdout == ""
    # The refusal names the root the adapter supplied (this fixture's own
    # root) and the path, in that order. Not an absence-of-folder-name
    # check: the current adapter root itself contains that folder name.
    assert result.stderr == _refusal_line(sessions, outsider), result.stderr
    assert result.stderr.startswith(f"omp_error_ledger.py: {REFUSAL_PREFIX} {sessions}/: ")
    assert OBSOLETE_REFUSAL_PHRASE not in result.stderr, result.stderr


def test_refusal_names_the_root_the_facade_supplies_not_one_derived_from_home(
        tmp_path, monkeypatch):
    """The adapter returns a root HOME does not point at; the refusal must name it."""
    supplied = tmp_path / "supplied-store" / "transcripts"
    config = tmp_path / "supplied-config"
    config.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    _write_usage_pin(config, supplied_root=supplied)
    env, home_root = _fake_home_sessions(tmp_path)
    env["XDG_CONFIG_HOME"] = str(config)
    outsider = tmp_path / "outside.jsonl"
    outsider.write_text("{}\n", encoding="utf-8")
    result = _run(outsider, allow_path=False, env=env, pin=False)
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert result.stderr == _refusal_line(supplied, outsider), result.stderr
    assert str(home_root) not in result.stderr


def test_module_has_no_builtin_sessions_dir_constant():
    """The reader holds no built-in sessions folder; the adapter supplies it."""
    spec = importlib.util.spec_from_file_location("_omp_error_ledger_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert not hasattr(module, "SESSIONS_DIR")


def test_allow_path_accepts_outside_sessions_dir(tmp_path):
    """CLI seam: --allow-path is the explicit escape for a temp-dir fixture."""
    outsider = tmp_path / "stdout-event-stream.jsonl"
    outsider.write_text("{}\n", encoding="utf-8")
    result = _run(outsider, allow_path=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("Total non-zero tool exits: 0\n")


def test_accepts_path_under_configured_sessions_dir(tmp_path):
    """CLI seam: a path under HOME/.omp/agent/sessions/ is not refused.

    Hermetic (F1): HOME is patched via the child's env to a scratch
    directory under tmp_path — never the real account home, and never
    `Path.home()` in this test process. The fixture file is written by
    this test, not a real session transcript. Covers the accept branch
    for a genuinely-missing file (exit 1, not 2) and for a real file we
    control (exit 0).
    """
    env, sessions = _fake_home_sessions(tmp_path)

    missing = sessions / "missing.jsonl"
    result = _run(missing, allow_path=False, env=env)
    assert result.returncode == 1, result.stderr
    assert "no such file" in result.stderr

    present = sessions / "empty.jsonl"
    present.write_text("", encoding="utf-8")
    result = _run(present, allow_path=False, env=env)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Total non-zero tool exits: 0\n"


def test_accepts_symlink_to_log_inside_configured_sessions_dir(tmp_path):
    env, sessions = _fake_home_sessions(tmp_path)
    target = _write_jsonl(sessions / "target.jsonl", [
        _call("one", "failing-command"), _result("one", 7),
    ])
    link = sessions / "link.jsonl"
    link.symlink_to(target)
    result = _run(link, allow_path=False, env=env)
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "2026-01-02T03:04:05Z · 7 · failing-command\nTotal non-zero tool exits: 1\n",
        "",
    )


def test_refuses_symlink_under_sessions_dir_whose_target_is_outside(tmp_path):
    """F4: symlink containment must be enforced, not just top-level path shape.

    A symlink that *lives* under the (fake) sessions dir but *resolves*
    outside it must still be refused — replacing `resolve()` with
    `absolute()` in the guard would let this through. Hermetic: fake HOME
    under tmp_path, never the real sessions dir.
    """
    env, sessions = _fake_home_sessions(tmp_path)

    outside_target = tmp_path / "elsewhere" / "outside.jsonl"
    outside_target.parent.mkdir(parents=True)
    outside_target.write_text("{}\n", encoding="utf-8")

    link = sessions / "escape.jsonl"
    link.symlink_to(outside_target)

    result = _run(link, allow_path=False, env=env)
    assert result.returncode == 2, result.stderr
    assert result.stderr == _refusal_line(sessions, link), result.stderr


FIXTURE_LINES = """\
2026-09-07T01:45:19.374Z · 129 · git diff REDACTED REDACTED -- roadmaps/harness-self-experiments.md
2026-09-07T01:45:21.662Z · 129 · git diff REDACTED..REDACTED -- roadmaps/harness-self-experiments.md
2026-09-07T01:46:04.616Z · 1 · git -C /tmp/redacted/worktree merge origin/main
2026-09-07T02:07:21.721Z · 2 · python3 docs/harness-map/render.py --check
2026-09-07T02:08:05.923Z · 2 · python3 /tmp/redacted/ce12/docs/harness-map/render.py --check
2026-09-07T02:20:11.267Z · 1 · echo "=== origin_write_rail ===" && python3 skills/session-handoff/origin_write_
Total non-zero tool exits: 6
"""


def test_fixture_printed_lines_match_todays_ledger():
    result = _run()
    assert result.returncode == 0, result.stderr
    assert result.stdout == FIXTURE_LINES


def test_invalid_utf8_prints_one_error_and_no_report(tmp_path):
    """utf8_clean false keeps the strict-decode failure: one stderr line, exit 1."""
    dirty_failure = tmp_path / "dirty-failure.jsonl"
    line = json.dumps(_result("one", 7)).encode("utf-8")
    dirty_failure.write_bytes(bytes([0xFF, 0x0A]) + line + bytes([0x0A]))
    garbage = tmp_path / "garbage.jsonl"
    garbage.write_bytes(bytes([0xFF, 0x0A]))
    for path in (dirty_failure, garbage):
        result = _run(path, allow_path=True)
        assert result.returncode == 1, result.stderr
        assert result.stdout == ""
        assert result.stderr == "omp_error_ledger.py: not valid UTF-8: " + str(path) + chr(10)
        assert result.stderr.count(chr(10)) == 1
        assert "Total non-zero tool exits" not in result.stdout
        assert "Total non-zero tool exits" not in result.stderr

def test_path_refusal_precedes_records(tmp_path):
    outsider = tmp_path / "outside.jsonl"
    outsider.write_bytes(b"\xff\n")
    env, sessions = _fake_home_sessions(tmp_path)
    result = _run(outsider, allow_path=False, env=env)
    assert result.returncode == 2, result.stderr
    assert result.stderr == _refusal_line(sessions, outsider), result.stderr
    assert result.stdout == ""
    assert "unavailable" not in result.stderr


def test_unconfigured_adapter_does_not_parse_the_log(tmp_path):
    events = [
        _call("one", "failing-command"),
        _result("one", 7),
    ]
    log = _write_jsonl(tmp_path / "counted.jsonl", events)
    empty = tmp_path / "empty-config"
    empty.mkdir()
    result = _run(log, allow_path=True, env={"XDG_CONFIG_HOME": str(empty), "HOME": str(tmp_path)}, pin=False)
    assert result.returncode == 2, result.stderr
    assert result.stdout == "session records unavailable\n"
    assert "failing-command" not in result.stdout
    assert "Total non-zero tool exits" not in result.stdout


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read mode-000 files")
def test_unreadable_log_reports_records_unavailable(tmp_path):
    env, sessions = _fake_home_sessions(tmp_path)
    log = _write_jsonl(sessions / "unreadable.jsonl", [
        _call("one", "failing-command"), _result("one", 7),
    ])
    mode = log.stat().st_mode
    try:
        log.chmod(0)
        result = _run(log, allow_path=False, env=env)
    finally:
        log.chmod(mode)
    assert (result.returncode, result.stdout, result.stderr) == (
        2,
        "session records unavailable\n",
        "omp_error_ledger.py: session records unavailable\n",
    )
