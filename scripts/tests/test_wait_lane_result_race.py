from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WAIT = ROOT / "scripts" / "wait-lane"


def run(
    *args: object, env: dict[str, str] | None = None, timeout: float = 30
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(arg) for arg in args],
        text=True,
        capture_output=True,
        env=env,
        timeout=timeout,
    )


def dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait(timeout=5)
    return process.pid


def envelope(completion_state: str = "completed", exit_status: object = 0) -> dict:
    return {
        "schema": "lane-result/v1",
        "requested_model": "requested-model",
        "served_model": "served-model",
        "completion_state": completion_state,
        "exit_status": exit_status,
        "output_path": "/tmp/output.md",
        "handback_path": "/tmp/handback",
        "raw_output_path": "/tmp/raw.jsonl",
    }


def write_envelope(path: Path, value: object) -> None:
    path.write_text(json.dumps(value) + "\n", encoding="utf-8")


def wait_for_lane(
    tmp_path: Path,
    pid: int,
    *,
    env: dict[str, str] | None = None,
    result_ref: str | None = "A:r1",
    lane_ref: str = "A:r1",
) -> subprocess.CompletedProcess[str]:
    args: list[object] = [
        WAIT,
        "--scratch",
        tmp_path,
        "--deadline",
        "1",
        "--pid",
        f"{lane_ref}={pid}",
    ]
    if result_ref is not None:
        args.extend(("--result", f"{result_ref}={tmp_path / 'result.json'}"))
    args.append(lane_ref)
    return run(*args, env=env)


def test_dead_pid_with_completed_result_is_done(tmp_path: Path) -> None:
    write_envelope(tmp_path / "result.json", envelope())

    completed = wait_for_lane(tmp_path, dead_pid())

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == (
        f"A r1 done exit=0 handback={tmp_path}/handback/A-r1 lines=0\n"
    )
    assert "lost" not in completed.stdout


def test_dead_pid_with_failed_result_is_failure(tmp_path: Path) -> None:
    write_envelope(tmp_path / "result.json", envelope("failed", 4))

    completed = wait_for_lane(tmp_path, dead_pid())

    assert completed.returncode == 1, completed.stderr
    assert completed.stdout == (
        f"A r1 done exit=4 handback={tmp_path}/handback/A-r1 lines=0\n"
    )


def test_terminal_handback_result_is_done(tmp_path: Path) -> None:
    write_envelope(tmp_path / "result.json", envelope("terminal_handback"))

    completed = wait_for_lane(tmp_path, dead_pid())

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == (
        f"A r1 done exit=0 handback={tmp_path}/handback/A-r1 lines=0\n"
    )


@pytest.mark.parametrize(
    "result_ref",
    [
        pytest.param("A:build:r1", id="kind-qualified"),
        pytest.param("A:r1", id="kindless-fallback"),
    ],
)
def test_kind_qualified_and_kindless_result_refs_resolve(
    tmp_path: Path, result_ref: str
) -> None:
    write_envelope(tmp_path / "result.json", envelope())

    completed = wait_for_lane(
        tmp_path,
        dead_pid(),
        result_ref=result_ref,
        lane_ref="A:build:r1",
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == (
        f"A:build r1 done exit=0 handback={tmp_path}/handback/A-r1 lines=0\n"
    )


@pytest.mark.parametrize(
    "case",
    [
        "absent",
        "empty",
        "non_json",
        "wrong_schema",
        "missing_exit_status",
        "string_exit_status",
        "boolean_exit_status",
        "unknown_completion_state",
        "directory",
        "non_object",
    ],
)
def test_malformed_or_absent_result_stays_lost(tmp_path: Path, case: str) -> None:
    result = tmp_path / "result.json"
    value = envelope()
    if case == "empty":
        result.write_text("", encoding="utf-8")
    elif case == "non_json":
        result.write_text("not json\n", encoding="utf-8")
    elif case == "wrong_schema":
        value["schema"] = "lane-result/v2"
        write_envelope(result, value)
    elif case == "missing_exit_status":
        value.pop("exit_status")
        write_envelope(result, value)
    elif case == "string_exit_status":
        value["exit_status"] = "0"
        write_envelope(result, value)
    elif case == "boolean_exit_status":
        value["exit_status"] = False
        write_envelope(result, value)
    elif case == "unknown_completion_state":
        value["completion_state"] = "waiting"
        write_envelope(result, value)
    elif case == "directory":
        result.mkdir()
    elif case == "non_object":
        write_envelope(result, [value])

    completed = wait_for_lane(tmp_path, dead_pid())

    assert completed.returncode == 3, completed.stderr
    assert completed.stdout == (
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0\n"
    )


@pytest.mark.parametrize(
    "case",
    [
        "utf8-bom",
        "utf16le-no-bom",
        "utf16le-bom",
        "utf32",
        "invalid-utf8",
    ],
)
@pytest.mark.parametrize(
    "locale_env",
    [
        pytest.param(None, id="default-locale"),
        pytest.param(
            {**os.environ, "LC_ALL": "C", "LANG": "C"},
            id="c-locale",
        ),
    ],
)
def test_non_strict_utf8_result_stays_lost(
    tmp_path: Path,
    case: str,
    locale_env: dict[str, str] | None,
) -> None:
    text = json.dumps(envelope()) + "\n"
    if case == "utf8-bom":
        data = b"\xef\xbb\xbf" + text.encode("utf-8")
    elif case == "utf16le-no-bom":
        data = text.encode("utf-16-le")
    elif case == "utf16le-bom":
        data = b"\xff\xfe" + text.encode("utf-16-le")
    elif case == "utf32":
        data = text.encode("utf-32")
    else:
        data = text.encode("utf-8") + b"\xff"
    (tmp_path / "result.json").write_bytes(data)
    completed = wait_for_lane(tmp_path, dead_pid(), env=locale_env)

    assert completed.returncode == 3, (
        f"{case} envelope unexpectedly accepted:\n{completed.stdout}{completed.stderr}"
    )
    assert completed.stdout == (
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0\n"
    )


def test_done_file_wins_over_contradictory_result(tmp_path: Path) -> None:
    (tmp_path / "A-r1.done").write_text("0\n", encoding="utf-8")
    write_envelope(tmp_path / "result.json", envelope("failed", 4))

    completed = wait_for_lane(tmp_path, dead_pid())

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == (
        f"A r1 done exit=0 handback={tmp_path}/handback/A-r1 lines=0\n"
    )


def test_dead_pid_without_result_stays_lost(tmp_path: Path) -> None:
    completed = wait_for_lane(tmp_path, dead_pid(), result_ref=None)

    assert completed.returncode == 3, completed.stderr
    assert completed.stdout == (
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0\n"
    )


def test_rescued_and_lost_lanes_preserve_lost_precedence(tmp_path: Path) -> None:
    write_envelope(tmp_path / "result.json", envelope())
    a_pid = dead_pid()
    b_pid = dead_pid()

    completed = run(
        WAIT,
        "--scratch",
        tmp_path,
        "--deadline",
        "1",
        "--pid",
        f"A:r1={a_pid}",
        "--pid",
        f"B:r1={b_pid}",
        "--result",
        f"A:r1={tmp_path / 'result.json'}",
        "A:r1",
        "B:r1",
    )

    assert completed.returncode == 3, completed.stderr
    assert completed.stdout.splitlines() == [
        f"A r1 done exit=0 handback={tmp_path}/handback/A-r1 lines=0",
        f"B r1 lost exit=- handback={tmp_path}/handback/B-r1 lines=0",
    ]


def test_unqualified_lane_uses_single_kind_qualified_result(tmp_path: Path) -> None:
    write_envelope(tmp_path / "result.json", envelope())

    completed = wait_for_lane(
        tmp_path,
        dead_pid(),
        result_ref="A:build:r1",
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == (
        f"A r1 done exit=0 handback={tmp_path}/handback/A-r1 lines=0\n"
    )


def test_unqualified_lane_rejects_ambiguous_kind_qualified_results(
    tmp_path: Path,
) -> None:
    write_envelope(tmp_path / "build-result.json", envelope())
    write_envelope(tmp_path / "review-result.json", envelope())
    pid = dead_pid()

    completed = run(
        WAIT,
        "--scratch",
        tmp_path,
        "--deadline",
        "1",
        "--pid",
        f"A:r1={pid}",
        "--result",
        f"A:build:r1={tmp_path / 'build-result.json'}",
        "--result",
        f"A:review:r1={tmp_path / 'review-result.json'}",
        "A:r1",
    )

    assert completed.returncode == 3, completed.stderr
    assert completed.stdout == (
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0\n"
    )


@pytest.mark.parametrize(
    "result_ref",
    [
        pytest.param("B:build:r1", id="different-row"),
        pytest.param("A:build:r2", id="different-round"),
    ],
)
def test_unqualified_lane_ignores_unrelated_kind_qualified_result(
    tmp_path: Path, result_ref: str
) -> None:
    write_envelope(tmp_path / "result.json", envelope())

    completed = wait_for_lane(tmp_path, dead_pid(), result_ref=result_ref)

    assert completed.returncode == 3, completed.stderr
    assert completed.stdout == (
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0\n"
    )


def test_symlink_result_stays_lost(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    write_envelope(target, envelope())
    (tmp_path / "result.json").symlink_to(target)

    completed = wait_for_lane(tmp_path, dead_pid())

    assert completed.returncode == 3, completed.stderr
    assert completed.stdout == (
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0\n"
    )


def test_fifo_result_does_not_block_deadline(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "result.json")
    pid = dead_pid()

    completed = run(
        WAIT,
        "--scratch",
        tmp_path,
        "--deadline",
        "0.2",
        "--poll",
        "0.01",
        "--pid",
        f"A:r1={pid}",
        "--result",
        f"A:r1={tmp_path / 'result.json'}",
        "A:r1",
        timeout=2,
    )

    assert completed.returncode == 3, completed.stderr
    assert completed.stdout == (
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0\n"
    )


def test_oversized_result_stays_lost(tmp_path: Path) -> None:
    value = envelope()
    value["output_path"] = "x" * (1 << 20)
    write_envelope(tmp_path / "result.json", value)

    completed = wait_for_lane(tmp_path, dead_pid())

    assert completed.returncode == 3, completed.stderr
    assert completed.stdout == (
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0\n"
    )


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        pytest.param("output_path", None, id="missing-output-path"),
        pytest.param("handback_path", None, id="missing-handback-path"),
        pytest.param("raw_output_path", None, id="missing-raw-output-path"),
        pytest.param("output_path", "", id="empty-output-path"),
        pytest.param("handback_path", "", id="empty-handback-path"),
        pytest.param("raw_output_path", "", id="empty-raw-output-path"),
    ],
)
def test_incomplete_path_fields_stay_lost(
    tmp_path: Path, field: str, replacement: str | None
) -> None:
    value = envelope()
    if replacement is None:
        value.pop(field)
    else:
        value[field] = replacement
    write_envelope(tmp_path / "result.json", value)

    completed = wait_for_lane(tmp_path, dead_pid())

    assert completed.returncode == 3, completed.stderr
    assert completed.stdout == (
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0\n"
    )


@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(5, id="number"),
        pytest.param(["/tmp/output.md"], id="list"),
        pytest.param(None, id="null"),
    ],
)
def test_non_string_path_field_stays_lost(
    tmp_path: Path, replacement: object
) -> None:
    value = envelope()
    value["output_path"] = replacement
    write_envelope(tmp_path / "result.json", value)

    completed = wait_for_lane(tmp_path, dead_pid())

    assert completed.returncode == 3, completed.stderr
    assert completed.stdout == (
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0\n"
    )


@pytest.mark.parametrize("exit_status", [-1, 256])
def test_out_of_range_exit_status_stays_lost(
    tmp_path: Path, exit_status: int
) -> None:
    write_envelope(tmp_path / "result.json", envelope(exit_status=exit_status))

    completed = wait_for_lane(tmp_path, dead_pid())

    assert completed.returncode == 3, completed.stderr
    assert completed.stdout == (
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0\n"
    )


@pytest.mark.parametrize(
    "case",
    ["list-completion-state", "huge-exit-status", "deeply-nested-state"],
)
def test_malformed_result_does_not_hide_other_lane_status(
    tmp_path: Path, case: str
) -> None:
    malformed = tmp_path / "malformed.json"
    value = envelope()
    if case == "list-completion-state":
        value["completion_state"] = ["completed"]
        write_envelope(malformed, value)
    else:
        field = "exit_status" if case == "huge-exit-status" else "completion_state"
        marker = "__MALFORMED_VALUE__"
        value[field] = marker
        raw = json.dumps(value).replace(
            json.dumps(marker),
            "9" * 5000
            if case == "huge-exit-status"
            else "[" * 500_000 + "]" * 500_000,
            1,
        )
        malformed.write_text(raw + "\n", encoding="utf-8")
    valid = tmp_path / "valid.json"
    write_envelope(valid, envelope())
    a_pid = dead_pid()
    b_pid = dead_pid()

    completed = run(
        WAIT,
        "--scratch",
        tmp_path,
        "--deadline",
        "1",
        "--pid",
        f"A:r1={a_pid}",
        "--pid",
        f"B:r1={b_pid}",
        "--result",
        f"A:r1={malformed}",
        "--result",
        f"B:r1={valid}",
        "A:r1",
        "B:r1",
        env={**os.environ, "LC_ALL": "C", "LANG": "C"},
    )

    assert completed.returncode == 3, completed.stderr
    assert completed.stderr == ""
    assert completed.stdout.splitlines() == [
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0",
        f"B r1 done exit=0 handback={tmp_path}/handback/B-r1 lines=0",
    ]


def test_failed_result_with_zero_exit_stays_lost(tmp_path: Path) -> None:
    write_envelope(tmp_path / "result.json", envelope("failed", 0))

    completed = wait_for_lane(tmp_path, dead_pid())

    assert completed.returncode == 3, completed.stderr
    assert completed.stdout == (
        f"A r1 lost exit=- handback={tmp_path}/handback/A-r1 lines=0\n"
    )


def test_live_pid_with_valid_result_stays_waiting(tmp_path: Path) -> None:
    live_result = tmp_path / "live.json"
    completed_result = tmp_path / "completed.json"
    write_envelope(live_result, envelope())
    write_envelope(completed_result, envelope())
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
    dead = dead_pid()
    try:
        completed = run(
            WAIT,
            "--scratch",
            tmp_path,
            "--deadline",
            "1",
            "--pid",
            f"A:r1={process.pid}",
            "--pid",
            f"B:r1={dead}",
            "--result",
            f"A:r1={live_result}",
            "--result",
            f"B:r1={completed_result}",
            "A:r1",
            "B:r1",
        )
    finally:
        process.terminate()
        process.wait(timeout=5)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [
        f"A r1 waiting exit=- handback={tmp_path}/handback/A-r1 lines=0",
        f"B r1 done exit=0 handback={tmp_path}/handback/B-r1 lines=0",
    ]


def test_done_file_appearing_after_result_read_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_envelope(tmp_path / "result.json", envelope())
    module_name = "_wait_lane_done_race"
    loader = importlib.machinery.SourceFileLoader(module_name, str(WAIT))
    spec = importlib.util.spec_from_loader(module_name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        loader.exec_module(module)
        original = module._read_result_exit

        def publish_done_after_read(path: Path) -> int | None:
            result_exit = original(path)
            (tmp_path / "A-build-r1.done").write_text(
                "79\nlane_return_nonterminal\n", encoding="utf-8"
            )
            return result_exit

        monkeypatch.setattr(module, "_read_result_exit", publish_done_after_read)
        result = module.main(
            [
                "--scratch",
                str(tmp_path),
                "--deadline",
                "1",
                "--pid",
                f"A:build:r1={dead_pid()}",
                "--result",
                f"A:build:r1={tmp_path / 'result.json'}",
                "A:build:r1",
            ]
        )
    finally:
        sys.modules.pop(module_name, None)

    captured = capsys.readouterr()
    assert result == 1, captured.err
    assert captured.out == (
        f"A:build r1 done exit=79 result=lane_return_nonterminal "
        f"handback={tmp_path}/handback/A-r1 lines=0\n"
    )
