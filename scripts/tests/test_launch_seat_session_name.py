from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "lanes" / "tests"))
from usage_engine_setup import declare_scratch_engine  # noqa: E402
LAUNCH = Path(os.environ.get("LAUNCH_SEAT_UNDER_TEST", ROOT / "scripts" / "launch-seat.sh"))
CLAUDE_KINDS = (
    "ROLL",
    "CHART",
    "MERGE",
    "SWEEP",
    "RETRO",
    "continuation",
    "CLOSE",
    "DIRECTOR",
)


def seed_roll_predecessor(scratch: Path, cwd: Path, harness: str) -> Path:
    """Record a ROLL seat's launch in the scratch, as the launcher writes it,
    and return its packet: the brief a continuation of it is launched with."""
    scratch.mkdir(exist_ok=True)
    lifecycle = ["2026-11-02T00:00:00Z", "launch", "roll-seed", harness, str(cwd),
                 "workspace:7001", "-", "7001", "workspace", "-", "-", "-", "-"]
    ledger = ["2026-11-02T00:00:00Z", "ROLL", harness, "model/test", "high", str(cwd),
              str(scratch / "brief.md"), "workspace:7001", "7001", "launched", "-", "-"]
    (scratch / "seat-lifecycle.tsv").write_text("\t".join(lifecycle) + "\n", encoding="utf-8")
    (scratch / "launch-ledger.tsv").write_text("\t".join(ledger) + "\n", encoding="utf-8")
    return scratch / "handoff-roll-seed.txt"


def launch_args(tmp_path: Path, kind: str, *, name: str, provider: str = "claude") -> list[str]:
    cwd = tmp_path / "cwd"
    cwd.mkdir(exist_ok=True)
    if kind == "continuation":
        brief = seed_roll_predecessor(
            tmp_path / "scratch", cwd, "claude" if provider == "claude" else "omp"
        )
    else:
        brief = tmp_path / "brief.md"
    brief.write_text("fixture input\n", encoding="utf-8")
    if provider == "claude":
        provider_args = ["--harness", "claude", "--model", "claude-opus-5-5"]
    else:
        provider_args = [
            "--harness",
            "omp",
            "--model",
            "openai/gpt-test",
            "--thinking",
            "high",
        ]
    args = [
        "launch",
        "--kind",
        kind,
        *provider_args,
        "--cwd",
        str(cwd),
        "--brief",
        str(brief),
        "--scratch",
        str(tmp_path / "scratch"),
        "--name",
        name,
        "--dry-run",
        "--no-census",
        "--no-watch",
    ]
    if kind == "DIRECTOR":
        args.extend(["--mode", "attended"])
    return args


def run_launch(
    tmp_path: Path,
    kind: str,
    *,
    name: str,
    provider: str = "claude",
    split_on_dot: bool = False,
) -> subprocess.CompletedProcess[str]:
    args = launch_args(tmp_path, kind, name=name, provider=provider)
    command = [str(LAUNCH), *args]
    if split_on_dot:
        command = [
            "bash",
            "-c",
            'IFS=.; script=$1; shift; source "$script" "$@"',
            "launch-seat-test",
            str(LAUNCH),
            *args,
        ]
    config_home = tmp_path.resolve() / "home" / ".config"
    env = os.environ.copy()
    env.update(HOME=str(tmp_path / "home"), XDG_CONFIG_HOME=str(config_home),
               LAUNCH_SEAT_SOT_REPOS="fixture-never-shared")
    (tmp_path / "home").mkdir(exist_ok=True)
    if provider != "claude":
        # Only a non-Claude pin reaches the engine; Claude launches stay undeclared.
        declare_scratch_engine(tmp_path / "engine", config_home)
    return subprocess.run(
        command,
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )


def built_command(result: subprocess.CompletedProcess[str]) -> list[str]:
    assert result.returncode == 0, result.stderr
    line = next(
        line for line in result.stdout.splitlines() if line.startswith(("claude ", "omp "))
    )
    return shlex.split(line)


@pytest.mark.parametrize("kind", CLAUDE_KINDS)
def test_each_claude_kind_is_named_after_its_label(tmp_path: Path, kind: str) -> None:
    label = f"seat-{kind.lower()}"

    command = built_command(run_launch(tmp_path, kind, name=label))

    name_index = command.index("--name")
    assert command[name_index + 1] == label
    assert command.count("--name") == 1


def test_widest_valid_label_remains_one_argument(tmp_path: Path) -> None:
    label = "a." + "b" * 62

    command = built_command(
        run_launch(tmp_path, "MERGE", name=label, split_on_dot=True)
    )

    name_index = command.index("--name")
    assert command[name_index + 1 : name_index + 2] == [label]


def test_label_with_spaces_and_shell_metacharacters_is_still_refused(tmp_path: Path) -> None:
    result = run_launch(tmp_path, "MERGE", name="seat a;$(x)")

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_name_invalid"
    assert not any(line.startswith("claude ") for line in result.stdout.splitlines())


def test_omp_command_has_no_claude_session_name_flag(tmp_path: Path) -> None:
    command = built_command(
        run_launch(tmp_path, "MERGE", name="seat-omp", provider="omp")
    )

    assert "--name" not in command
