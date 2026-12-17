"""lean_claude suite (EOR54).

Three seams:

  S1  argv       `lean_argv` -> the exact lean argv, pinned element by element,
                  with and without the one extra (`effort`); bad inputs refused.
  S2  spawn      the argv run against a stub `claude` on PATH: every lean flag,
                  including the two empty-string values, reaches the binary
                  intact and `--bare` never does. No real `claude` is called.
  S3  reply      `lean_result` -> the JSON `result` text; an error reply, a
                  missing `result` and non-JSON stdout each raise
                  `LeanReplyError`.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lean_claude import LeanReplyError, lean_argv, lean_result  # noqa: E402

MODEL = "claude-haiku-5-5"
SYSTEM = "Answer keep or drop."

LEAN = [
    "--setting-sources", "",
    "--strict-mcp-config",
    "--tools", "",
    "--system-prompt", SYSTEM,
    "--no-session-persistence",
    "--output-format", "json",
]


def _has_pair(argv, flag, value):
    return any(argv[i] == flag and argv[i + 1] == value for i in range(len(argv) - 1))


def assert_lean(argv):
    """Every one of the six lean flags present (with its value), and no --bare."""
    assert argv[:2] == ["claude", "-p"], argv
    assert _has_pair(argv, "--model", MODEL), argv
    assert _has_pair(argv, "--setting-sources", ""), argv
    assert "--strict-mcp-config" in argv, argv
    assert _has_pair(argv, "--tools", ""), argv
    assert _has_pair(argv, "--system-prompt", SYSTEM), argv
    assert "--no-session-persistence" in argv, argv
    assert _has_pair(argv, "--output-format", "json"), argv
    assert not any(a == "--bare" or a.startswith("--bare=") for a in argv), argv


# --- S1 argv -----------------------------------------------------------------


def test_argv_is_pinned_exactly():
    assert lean_argv(MODEL, SYSTEM) == ["claude", "-p", "--model", MODEL, *LEAN]


def test_effort_goes_after_the_model_and_keeps_every_lean_flag():
    argv = lean_argv(MODEL, SYSTEM, effort="low")
    assert argv == ["claude", "-p", "--model", MODEL, "--effort", "low", *LEAN]
    assert_lean(argv)


@pytest.mark.parametrize("effort", [None, "low", "high"])
def test_lean_and_never_bare(effort):
    assert_lean(lean_argv(MODEL, SYSTEM, effort=effort))


@pytest.mark.parametrize(
    "model, system, effort",
    [
        ("", SYSTEM, None),
        ("  ", SYSTEM, None),
        ("--bare", SYSTEM, None),
        (MODEL, "", None),
        (MODEL, "  ", None),
        (MODEL, SYSTEM, ""),
        (MODEL, SYSTEM, "--bare"),
    ],
)
def test_bad_inputs_are_refused(model, system, effort):
    with pytest.raises(ValueError):
        lean_argv(model, system, effort=effort)


# --- S2 spawn ----------------------------------------------------------------

STUB = """#!{python}
import json, sys
with open({record!r}, "w") as fh:
    json.dump({{"argv": sys.argv[1:], "stdin": sys.stdin.read()}}, fh)
print(json.dumps({{"type": "result", "is_error": False, "result": "keep"}}))
"""


def test_spawn_delivers_every_lean_flag_to_the_binary(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    record = tmp_path / "record.json"
    stub = bindir / "claude"
    stub.write_text(STUB.format(python=sys.executable, record=str(record)))
    stub.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")

    argv = lean_argv(MODEL, SYSTEM)
    proc = subprocess.run(argv, input="item: a title", capture_output=True,
                          text=True, env=env, check=True, timeout=30)

    seen = json.loads(record.read_text())
    assert_lean(["claude", *seen["argv"]])
    assert seen["argv"] == argv[1:]
    assert seen["stdin"] == "item: a title"
    assert lean_result(proc.stdout) == "keep"


# --- S3 reply ----------------------------------------------------------------


def test_result_field_is_the_reply_text():
    stdout = json.dumps({"type": "result", "subtype": "success", "is_error": False,
                         "result": "drop", "usage": {"input_tokens": 630}})
    assert lean_result(stdout) == "drop"


@pytest.mark.parametrize(
    "stdout",
    [
        json.dumps({"type": "result", "is_error": True, "subtype": "error_during_execution",
                    "result": "keep"}),
        json.dumps({"type": "result", "is_error": False}),
        json.dumps({"type": "result", "is_error": False, "result": None}),
        json.dumps(["keep"]),
        "keep",
        "",
        None,
        42,
    ],
    ids=["is_error", "no_result", "null_result", "not_object", "raw_text", "empty",
         "none", "int"],
)
def test_unusable_reply_raises(stdout):
    with pytest.raises(LeanReplyError):
        lean_result(stdout)


def test_error_reply_keeps_the_result_text():
    stdout = json.dumps({"type": "result", "is_error": True, "subtype": "success",
                         "result": "Invalid API key"})
    with pytest.raises(LeanReplyError, match="Invalid API key"):
        lean_result(stdout)
