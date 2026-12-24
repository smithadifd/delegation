"""CS5: the default claude pre-seat classifier uses the lean `claude -p` argv."""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "pre_seat_lint.py"
SPEC = importlib.util.spec_from_file_location("pre_seat_lint_cs5", SCRIPT)
assert SPEC and SPEC.loader
LINT = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = LINT
SPEC.loader.exec_module(LINT)


def _args() -> argparse.Namespace:
    return argparse.Namespace(
        harness="claude",
        model="claude-haiku-5-5",
        confirm_model="claude-sonnet-5-5",
        linter_command=None,
        confirm_command=None,
        timeout=5,
    )


def test_default_claude_argv_is_lean_and_keeps_model() -> None:
    command, on_stdin = LINT.command_for(_args(), confirm=False)
    assert on_stdin is True
    assert command[:4] == ["claude", "-p", "--model", "claude-haiku-5-5"]
    for flag in (
        "--setting-sources",
        "--strict-mcp-config",
        "--tools",
        "--system-prompt",
        "--no-session-persistence",
    ):
        assert flag in command
    assert command[command.index("--output-format") + 1] == "json"
    confirm, _ = LINT.command_for(_args(), confirm=True)
    assert confirm[3] == "claude-sonnet-5-5"


VALID = (
    "INTENT: CONFIRMED\n"
    "INTENT reasoning: stated intent matches the row.\n"
    "TAG: GROWTH\n"
    "TAG reasoning: adds capability."
)


def test_invoke_sends_prompt_on_stdin_and_unwraps_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def fake_run(command, **kwargs):  # noqa: ANN001
        seen["command"] = command
        seen["input"] = kwargs.get("input")
        reply = json.dumps({"result": VALID, "is_error": False})
        return subprocess.CompletedProcess(command, 0, stdout=reply, stderr="")

    monkeypatch.setattr(LINT.subprocess, "run", fake_run)
    derivation = LINT.invoke_classifier("PROMPT", _args())
    assert derivation.intent == "CONFIRMED"
    assert derivation.tag == "GROWTH"
    assert "--tools" in seen["command"]
    assert seen["input"] == "PROMPT"


def test_unusable_json_reply_is_a_classifier_output_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(command, **kwargs):  # noqa: ANN001
        return subprocess.CompletedProcess(command, 0, stdout=VALID, stderr="")

    monkeypatch.setattr(LINT.subprocess, "run", fake_run)
    with pytest.raises(LINT.LintError, match="unusable"):
        LINT.invoke_classifier("PROMPT", _args())


@pytest.mark.parametrize("bad", ["", "  ", "--evil"])
def test_invalid_model_is_a_lint_error(bad: str) -> None:
    args = _args()
    args.model = bad
    with pytest.raises(LINT.LintError, match="invalid classifier model"):
        LINT.command_for(args, confirm=False)


@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("harness", ["omp", "codex", "Claude", "claude ", "", None])
def test_command_for_refuses_every_other_harness(
    harness: str | None, confirm: bool
) -> None:
    args = _args()
    args.harness = harness
    with pytest.raises(LINT.LintError, match="unsupported classifier harness"):
        LINT.command_for(args, confirm=confirm)


@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("case", ["relative", "missing", "directory", "not-executable"])
def test_supplied_command_must_be_an_existing_absolute_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, confirm: bool
) -> None:
    adapter = tmp_path / "adapter"
    adapter.write_text("#!/bin/sh\n", encoding="utf-8")
    adapter.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    args = _args()
    args.linter_command = args.confirm_command = str(adapter)
    assert LINT.command_for(args, confirm=confirm) == ([str(adapter)], True)

    supplied = str(adapter)
    if case == "relative":
        supplied = "./adapter"
    elif case == "missing":
        supplied = str(tmp_path / "absent")
    elif case == "directory":
        supplied = str(tmp_path)
    else:
        adapter.chmod(0o644)
    args.linter_command = args.confirm_command = supplied
    with pytest.raises(LINT.LintError, match="existing absolute executable"):
        LINT.command_for(args, confirm=confirm)


def test_error_reply_is_refused_even_when_result_parses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # parse_derivation can read a derivation out of raw JSON, so only the
    # lean_result unwrap can reject an is_error reply that carries one.
    def fake_run(command, **kwargs):  # noqa: ANN001
        reply = json.dumps({"result": VALID, "is_error": True})
        return subprocess.CompletedProcess(command, 0, stdout=reply, stderr="")

    monkeypatch.setattr(LINT.subprocess, "run", fake_run)
    with pytest.raises(LINT.LintError, match="unusable"):
        LINT.invoke_classifier("PROMPT", _args())
