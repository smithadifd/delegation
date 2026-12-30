from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import pytest


ROOT = Path(__file__).resolve().parents[2]
LAUNCH = Path(os.environ.get("LAUNCH_SEAT_UNDER_TEST", ROOT / "scripts" / "launch-seat.sh"))
SAFE_SEND = Path(os.environ.get("SAFE_SEND_UNDER_TEST", ROOT / "scripts" / "safe-send.sh"))
WATCH_PROMPT = ROOT / "scripts" / "watch-pane-prompt.py"
WAIT_REPLY = ROOT / "scripts" / "wait-reply.py"
FIXTURES = ROOT / "scripts" / "tests" / "fixtures" / "pane-prompts"
SESSION_ID = "12345678-1234-4abc-8def-123456789abc"
WORKSPACE = "workspace:42"
PROMPT_FIXTURES = ["requires-confirmation.txt"]


@pytest.fixture
def transport(tmp_path: Path) -> dict[str, object]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "cmux-calls.jsonl"
    state = tmp_path / "typed-input"
    cmux = bin_dir / "cmux"
    cmux.write_text(
        f"""#!{sys.executable}
import json
import os
from pathlib import Path
import sys
import textwrap

with Path(os.environ["CMUX_CALLS"]).open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
state = Path(os.environ["CMUX_STATE"])
mode = os.environ.get("CMUX_CAPTURE", "clear")
if args[:1] == ["read-screen"] and mode == "late":
    if not state.exists():
        print("❯ ")
        raise SystemExit(0)
    seen_file = state.with_name(state.name + ".late-reads")
    seen = int(seen_file.read_text(encoding="utf-8")) if seen_file.exists() else 0
    seen_file.write_text(str(seen + 1), encoding="utf-8")
    if seen < int(os.environ.get("CMUX_LATE_READS", "1")):
        print("❯ " + os.environ.get("CMUX_LATE_EARLY", ""))
        raise SystemExit(0)
    then = os.environ.get("CMUX_LATE_THEN", "text")
    if then == "fail":
        print("pane unavailable", file=sys.stderr)
        raise SystemExit(1)
    if then == "prompt":
        print(Path(os.environ["CMUX_CAPTURE_FIXTURE"]).read_text(encoding="utf-8"), end="")
    elif then == "busy":
        print("Running focused checks (0m 1s · esc to interrupt)\\n\\n❯ " + state.read_text(encoding="utf-8"))
    elif then.startswith("other:"):
        print("❯ " + then[len("other:"):])
    else:
        print("❯ " + state.read_text(encoding="utf-8"))
elif args[:1] == ["read-screen"]:
    if mode == "fail" or (mode == "post-fail" and state.exists()):
        print("pane unavailable", file=sys.stderr)
        raise SystemExit(1)
    if mode == "empty" or (mode == "post-empty" and state.exists()):
        pass
    elif mode == "whitespace" or (mode == "post-whitespace" and state.exists()):
        print("   \\n\\t")
    elif mode == "fixture" or (mode == "race" and state.exists()):
        print(Path(os.environ["CMUX_CAPTURE_FIXTURE"]).read_text(encoding="utf-8"), end="")
    elif mode == "post-mismatch" and state.exists():
        print("❯ different text")
    elif mode.startswith("wrap") and state.exists():
        width = int(os.environ["CMUX_WRAP_WIDTH"])
        indent = " " * int(os.environ.get("CMUX_WRAP_INDENT", "0"))
        hard = os.environ.get("CMUX_WRAP_HARD") == "1"
        rest = state.read_text(encoding="utf-8")
        tamper = os.environ.get("CMUX_WRAP_TAMPER")
        if tamper == "replace":
            rest = rest[:-8] + "tampered"
        elif tamper == "truncate":
            rest = rest[:-30]
        if hard:
            rows, first = [], True
            while rest:
                room = width - (2 if first else len(indent))
                chunk, rest = rest[:room], rest[room:]
                rows.append(("❯ " if first else indent) + chunk)
                first = False
        else:
            wrapped = textwrap.wrap(
                rest, width=width, initial_indent="❯ ", subsequent_indent=indent,
                break_on_hyphens=False, replace_whitespace=False,
            )
            rows = wrapped
        print("\\n".join(rows))
        print("─" * width)
        print("  ? for shortcuts")
    elif state.exists():
        print("❯ " + state.read_text(encoding="utf-8"))
    else:
        print("Working on the requested change")
elif args[:2] == ["surface", "size"]:
    # The shape of `cmux surface size --json` is not documented offline; the
    # matcher accepts one positive integer under `cols` or `columns`.
    size_mode = os.environ.get("CMUX_SIZE", "ok")
    if size_mode == "fail":
        print("Terminal is not shared", file=sys.stderr)
        raise SystemExit(1)
    width = int(os.environ.get("CMUX_WRAP_WIDTH", "80"))
    if size_mode == "wrong":
        width += 7
    print(json.dumps({{"cols": width, "rows": 24}}))
elif args[:1] == ["send"]:
    marker = args.index("--")
    state.write_text(args[marker + 1], encoding="utf-8")
elif args[:1] == ["send-key"]:
    state.unlink(missing_ok=True)
""",
        encoding="utf-8",
    )
    cmux.chmod(0o755)
    notifier = bin_dir / "notify"
    notifier.write_text("#!/bin/sh\ncat >/dev/null\n", encoding="utf-8")
    notifier.chmod(0o755)
    env = os.environ.copy()
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}",
        CMUX_CALLS=str(calls),
        CMUX_STATE=str(state),
        LAUNCH_SEAT_NEEDS_ANDREW=str(notifier),
    )
    return {"bin": bin_dir, "calls": calls, "cmux": cmux, "env": env, "state": state}


def read_calls(path: Path) -> list[list[str]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def typed_calls(path: Path) -> list[list[str]]:
    return [call for call in read_calls(path) if call and call[0] in {"send", "send-key"}]


def capture_env(capture: str) -> dict[str, str]:
    if capture.startswith("wrap"):
        width, _, extra = capture[4:].partition(":")
        indent, _, hard = extra.partition(":")
        return {
            "CMUX_CAPTURE": "wrap",
            "CMUX_WRAP_WIDTH": width or "80",
            "CMUX_WRAP_INDENT": indent or "0",
            "CMUX_WRAP_HARD": hard or "0",
        }
    if capture.endswith(".txt"):
        return {"CMUX_CAPTURE": "fixture", "CMUX_CAPTURE_FIXTURE": str(FIXTURES / capture)}
    if capture == "race":
        return {
            "CMUX_CAPTURE": "race",
            "CMUX_CAPTURE_FIXTURE": str(FIXTURES / "permission-4m59.txt"),
        }
    return {"CMUX_CAPTURE": capture}


def crashing_python(tmp_path: Path, *, recheck_only: bool = False) -> Path:
    wrapper = tmp_path / "python3"
    condition = (
        'any(arg.startswith("--expect-input=") for arg in sys.argv[1:])'
        if recheck_only
        else '"--check-only" in sys.argv[1:]'
    )
    wrapper.write_text(
        f"""#!{sys.executable}
import os
import sys
if {condition}:
    raise SystemExit(9)
os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])
""",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def run_watch(
    tmp_path: Path,
    transport: dict[str, object],
    capture: str,
    *,
    tokens: int = 360000,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    shutil.copy2(WAIT_REPLY, scratch / "wait-reply.py")
    (scratch / "done.txt").write_text("DONE fixture complete\n", encoding="utf-8")
    transcript = tmp_path / "transcript" / f"{SESSION_ID}.jsonl"
    transcript.parent.mkdir()
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "usage": {
                        "input_tokens": tokens,
                        "cache_read_input_tokens": 0,
                        "cache_creation_input_tokens": 0,
                    },
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    env = dict(transport["env"])
    os.utime(transcript, (1, 1))
    env.update(CLAUDE_TRANSCRIPT_PATH=str(transcript), **capture_env(capture))
    result = subprocess.run(
        [
            str(LAUNCH),
            "watch",
            "--scratch",
            str(scratch),
            "--timeout-min",
            "1",
            "--poll-interval",
            "1",
            "--session-id",
            SESSION_ID,
            "--label",
            "guard-test",
            "--model",
            "claude-opus-5-5",
            "--harness",
            "claude",
            "--kind",
            "ROLL",
            "--cmux",
            str(transport["cmux"]),
            "--workspace",
            WORKSPACE,
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return result, scratch


def run_safe_send(
    transport: dict[str, object],
    capture: str,
    message: str = "check status",
    *,
    target: str = WORKSPACE,
    detector_crash: bool = False,
    tmp_path: Path | None = None,
    recheck_crash: bool = False,
    require_idle: bool = False,
    safe_send: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(transport["env"])
    env.update(capture_env(capture))
    if detector_crash or recheck_crash:
        assert tmp_path is not None
        wrapper = crashing_python(tmp_path, recheck_only=recheck_crash)
        env["PATH"] = f"{wrapper.parent}{os.pathsep}{env['PATH']}"
    options = ["--require-idle"] if require_idle else []
    return subprocess.run(
        [str(safe_send or SAFE_SEND), *options, target, message],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


def live_capture_provenance(fixture: str) -> str:
    provenance = (
        (FIXTURES / fixture).with_suffix(".provenance").read_text(encoding="utf-8")
    )
    assert "source: cmux read-screen of a live " in provenance, (
        "fixture provenance must identify a live capture"
    )
    assert "reconstructed" not in provenance.lower(), (
        "fixture provenance must not identify a reconstructed prompt"
    )
    assert "scrubbed:" in provenance, "fixture provenance must describe its scrubbing"
    return provenance


def test_space_safe_notice_wrap_is_file_only(
    tmp_path: Path, transport: dict[str, object]
) -> None:
    result, scratch = run_watch(tmp_path, transport, "clear", tokens=300000)

    assert result.returncode == 0, result.stderr
    assert (scratch / "WRAP").is_file(), "WRAP marker was not written"
    assert not (scratch / "STOP").exists(), "WRAP threshold unexpectedly wrote STOP"
    assert typed_calls(transport["calls"]) == [], "WRAP marker caused a pane send"


def test_space_safe_notice_stop_is_file_only(
    tmp_path: Path, transport: dict[str, object]
) -> None:
    result, scratch = run_watch(tmp_path, transport, "clear", tokens=360000)

    assert result.returncode == 0, result.stderr
    assert (scratch / "WRAP").is_file(), "STOP threshold did not preserve the WRAP marker"
    assert (scratch / "STOP").is_file(), "STOP marker was not written"
    assert typed_calls(transport["calls"]) == [], "STOP marker caused a pane send"


def test_real_file_edit_capture_refuses_safe_send(
    transport: dict[str, object],
) -> None:
    result = run_safe_send(transport, "file-edit.txt")

    assert result.returncode == 3, "real file-edit permission prompt was not refused"
    assert "safe_send_refused_prompt" in result.stderr
    assert typed_calls(transport["calls"]) == [], "safe-send typed into the real file-edit prompt"


def test_real_file_edit_capture_has_live_provenance() -> None:
    live_capture_provenance("file-edit.txt")


def test_real_bash_capture_refuses_safe_send(
    transport: dict[str, object],
) -> None:
    result = run_safe_send(transport, "bash-no-countdown.txt")

    assert result.returncode == 3, "real four-option Bash permission prompt was not refused"
    assert "safe_send_refused_prompt" in result.stderr
    assert typed_calls(transport["calls"]) == [], "safe-send typed into the real Bash prompt"


def test_real_bash_capture_has_live_provenance() -> None:
    live_capture_provenance("bash-no-countdown.txt")


@pytest.mark.parametrize("fixture", PROMPT_FIXTURES)
def test_safe_send_refuses_each_send_guard_prompt(
    transport: dict[str, object], fixture: str
) -> None:
    result = run_safe_send(transport, fixture)

    assert result.returncode == 3
    assert "safe_send_refused_prompt" in result.stderr
    assert typed_calls(transport["calls"]) == [], "safe-send typed into a visible prompt"


@pytest.mark.parametrize(
    ("capture", "returncode", "refusal"),
    [("permission-4m59.txt", 3, "safe_send_refused_prompt"), ("fail", 4, "safe_send_refused_capture")],
)
def test_safe_send_refuses_unsafe_capture(
    transport: dict[str, object], capture: str, returncode: int, refusal: str
) -> None:
    result = run_safe_send(transport, capture)

    assert result.returncode == returncode
    assert refusal in result.stderr
    assert typed_calls(transport["calls"]) == [], "safe-send typed after refusing the capture"


def test_safe_send_fails_closed_when_detector_crashes(
    tmp_path: Path, transport: dict[str, object]
) -> None:
    result = run_safe_send(transport, "clear", detector_crash=True, tmp_path=tmp_path)

    assert result.returncode == 5
    assert "safe_send_refused_check" in result.stderr
    assert typed_calls(transport["calls"]) == [], "detector crash allowed safe-send to type"


def test_safe_send_does_not_press_enter_if_prompt_appears_after_send(
    transport: dict[str, object]
) -> None:
    result = run_safe_send(transport, "race")

    assert result.returncode == 3
    assert "safe_send_refused_prompt_after_send" in result.stderr
    assert typed_calls(transport["calls"]) == [
        ["send", "--workspace", WORKSPACE, "--", "check status"]
    ]


def test_safe_send_preserves_message_as_one_argument(transport: dict[str, object]) -> None:
    message = "review this; printf '$HOME' && touch /tmp/never | cat > output"
    result = run_safe_send(transport, "clear", message)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"sent {WORKSPACE}\n"
    assert typed_calls(transport["calls"]) == [
        ["send", "--workspace", WORKSPACE, "--", message],
        ["send-key", "--workspace", WORKSPACE, "Enter"],
    ]


def test_safe_send_passes_double_dash_before_dash_message(transport: dict[str, object]) -> None:
    result = run_safe_send(transport, "clear", "--help")

    assert result.returncode == 0, result.stderr
    assert typed_calls(transport["calls"])[0] == [
        "send", "--workspace", WORKSPACE, "--", "--help"
    ]


@pytest.mark.parametrize("target", ["", "workspace:", "workspace:abc", "surface:-1", "pane:42"])
def test_safe_send_refuses_invalid_target(transport: dict[str, object], target: str) -> None:
    result = run_safe_send(transport, "clear", target=target)

    assert result.returncode == 2
    assert "safe_send_refused_target" in result.stderr
    assert read_calls(transport["calls"]) == [], "invalid target reached cmux"


def test_safe_send_accepts_surface_reference(transport: dict[str, object]) -> None:
    target = "surface:7"
    result = run_safe_send(transport, "clear", target=target)

    assert result.returncode == 0, result.stderr
    assert typed_calls(transport["calls"])[0][:4] == ["send", "--surface", target, "--"]


@pytest.mark.parametrize("capture", ["empty", "whitespace"])
def test_safe_send_refuses_empty_pre_send_capture(
    transport: dict[str, object], capture: str
) -> None:
    result = run_safe_send(transport, capture)

    assert result.returncode == 4
    assert "safe_send_refused_capture" in result.stderr
    assert typed_calls(transport["calls"]) == [], f"{capture} capture allowed text to be typed"


@pytest.mark.parametrize("capture", ["post-empty", "post-whitespace"])
def test_safe_send_refuses_empty_post_send_capture(
    transport: dict[str, object], capture: str
) -> None:
    result = run_safe_send(transport, capture)

    assert result.returncode == 4
    assert "safe_send_refused_capture_after_send" in result.stderr
    assert typed_calls(transport["calls"]) == [
        ["send", "--workspace", WORKSPACE, "--", "check status"]
    ]


def test_safe_send_scans_the_whole_capture_for_prompt_markers(
    transport: dict[str, object],
) -> None:
    result = run_safe_send(transport, "long-requires-confirmation.txt")

    assert result.returncode == 3
    assert "safe_send_refused_prompt" in result.stderr
    assert typed_calls(transport["calls"]) == []


@pytest.mark.parametrize(
    "message",
    [
        *[f"review option {digit}" for digit in "0123456789"],
        "yes, proceed",
        "Yes, proceed",
        "no, stop",
        "No, stop",
        "line one\nline two",
        "ordinary\tmessage",
        "ordinary\x7fmessage",
        "ordinary sentence ",
    ],
)
def test_safe_send_refuses_menu_choices_controls_and_trailing_space(
    transport: dict[str, object], message: str
) -> None:
    result = run_safe_send(transport, "clear", message)

    assert result.returncode == 7
    assert "safe_send_refused_message" in result.stderr
    assert read_calls(transport["calls"]) == [], "unsafe message reached cmux"


def test_safe_send_accepts_an_ordinary_sentence(transport: dict[str, object]) -> None:
    message = "Please review the current change"
    result = run_safe_send(transport, "clear", message)

    assert result.returncode == 0, result.stderr
    assert typed_calls(transport["calls"]) == [
        ["send", "--workspace", WORKSPACE, "--", message],
        ["send-key", "--workspace", WORKSPACE, "Enter"],
    ]


@pytest.mark.parametrize(
    ("capture", "returncode", "refusal"),
    [
        ("post-mismatch", 6, "safe_send_refused_input_unconfirmed"),
        ("post-fail", 4, "safe_send_refused_capture_after_send"),
    ],
)
def test_safe_send_post_send_refusals_never_press_enter(
    transport: dict[str, object], capture: str, returncode: int, refusal: str
) -> None:
    result = run_safe_send(transport, capture)

    assert result.returncode == returncode
    assert refusal in result.stderr
    assert typed_calls(transport["calls"]) == [
        ["send", "--workspace", WORKSPACE, "--", "check status"]
    ]


def test_safe_send_post_send_detector_error_never_presses_enter(
    tmp_path: Path, transport: dict[str, object]
) -> None:
    result = run_safe_send(
        transport, "clear", recheck_crash=True, tmp_path=tmp_path
    )

    assert result.returncode == 5
    assert "safe_send_refused_recheck" in result.stderr
    assert typed_calls(transport["calls"]) == [
        ["send", "--workspace", WORKSPACE, "--", "check status"]
    ]


def test_safe_send_surfaces_the_named_wrap_refusal_reason(
    transport: dict[str, object],
) -> None:
    message = "alpha beta gamma"
    result = run_safe_send(transport, "wrap17", message)

    assert result.returncode == 6
    assert (
        "safe_send_refused_input_unconfirmed: pane_input_wrap_ambiguous_space;"
        in result.stderr
    )
    assert typed_calls(transport["calls"]) == [
        ["send", "--workspace", WORKSPACE, "--", message]
    ]


LONG_MESSAGE = (
    "Please review the wrapped delivery path; it must arrive intact, with quotes "
    "\"double\" and 'single', a dollar sign $HOME, a backtick `tick`, and a "
    "backslash \\ kept exactly as written, however many rows the pane needs. "
) * 3


def test_safe_send_refuses_wrapped_natural_prose(
    transport: dict[str, object],
) -> None:
    message = LONG_MESSAGE.rstrip()
    result = run_safe_send(transport, "wrap60", message)

    assert len(message) > 60
    assert result.returncode == 6
    assert "pane_input_wrap_ambiguous_space" in result.stderr
    assert typed_calls(transport["calls"]) == [
        ["send", "--workspace", WORKSPACE, "--", message]
    ]


def unambiguous_message(word_length: int) -> str:
    return " ".join(["x" * word_length] * 70)


@pytest.mark.parametrize(
    ("capture", "word_length"),
    [("wrap60", 12), ("wrap80:2", 9), ("wrap40:0", 10), ("wrap120:4", 11)],
)
def test_safe_send_delivers_wrapped_input_before_separate_enter(
    transport: dict[str, object], capture: str, word_length: int
) -> None:
    message = unambiguous_message(word_length)
    assert len(message) > 600
    result = run_safe_send(transport, capture, message)

    assert result.returncode == 0, result.stderr
    assert typed_calls(transport["calls"]) == [
        ["send", "--workspace", WORKSPACE, "--", message],
        ["send-key", "--workspace", WORKSPACE, "Enter"],
    ]


@pytest.mark.parametrize("capture", ["wrap60", "wrap80:2"])
def test_safe_send_refuses_wrapped_input_that_differs(
    transport: dict[str, object], capture: str
) -> None:
    message = LONG_MESSAGE.rstrip()
    transport["env"]["CMUX_WRAP_TAMPER"] = "replace"  # pane shows a different tail
    result = run_safe_send(transport, capture, message)

    assert result.returncode == 6
    assert "safe_send_refused_input_unconfirmed" in result.stderr
    assert typed_calls(transport["calls"]) == [["send", "--workspace", WORKSPACE, "--", message]]


@pytest.mark.parametrize("capture", ["wrap60", "wrap80:2"])
def test_safe_send_refuses_wrapped_input_missing_its_tail(
    transport: dict[str, object], capture: str
) -> None:
    message = LONG_MESSAGE.rstrip()
    transport["env"]["CMUX_WRAP_TAMPER"] = "truncate"  # pane lost the tail
    result = run_safe_send(transport, capture, message)

    assert result.returncode == 6
    assert typed_calls(transport["calls"]) == [["send", "--workspace", WORKSPACE, "--", message]]


@pytest.mark.parametrize(
    ("capture", "size"),
    [
        ("wrap80:2", "fail"),  # the pane width cannot be read
        ("wrap80:2", "wrong"),  # the reported width is not the pane's
        ("wrap80:2:1", "ok"),  # the pane hard-wraps mid-word, which is not evidence
    ],
)
def test_safe_send_refuses_a_wrap_it_cannot_prove_against_the_pane_width(
    transport: dict[str, object], capture: str, size: str
) -> None:
    message = LONG_MESSAGE.rstrip()
    transport["env"]["CMUX_SIZE"] = size
    result = run_safe_send(transport, capture, message)

    assert result.returncode == 6
    assert "safe_send_refused_input_unconfirmed" in result.stderr
    assert typed_calls(transport["calls"]) == [["send", "--workspace", WORKSPACE, "--", message]]


def test_safe_send_asks_the_width_of_the_same_surface_it_captured(
    transport: dict[str, object],
) -> None:
    message = unambiguous_message(9)
    result = run_safe_send(transport, "wrap80:2", message, target="surface:9")

    assert result.returncode == 0, result.stderr
    assert ["surface", "size", "--surface", "surface:9", "--json"] in read_calls(transport["calls"])


def test_safe_send_keeps_shell_metacharacters_in_one_wrapped_argument(
    transport: dict[str, object],
) -> None:
    message = "quote \" and ' then $HOME and `id` and \\ " + " ".join(["x" * 15] * 70)
    result = run_safe_send(transport, "wrap80:2", message)

    assert result.returncode == 0, result.stderr
    assert typed_calls(transport["calls"])[0] == ["send", "--workspace", WORKSPACE, "--", message]
    assert typed_calls(transport["calls"])[1] == ["send-key", "--workspace", WORKSPACE, "Enter"]


@pytest.mark.parametrize("message", ["line one\nline two", "long enough\n", "tail newline\n\n"])
def test_safe_send_still_refuses_embedded_or_trailing_newlines(
    transport: dict[str, object], message: str
) -> None:
    result = run_safe_send(transport, "wrap80:2", message)

    assert result.returncode == 7
    assert "safe_send_refused_message" in result.stderr
    assert read_calls(transport["calls"]) == []


# Bounded re-read after the send. `cmux send` returns before Claude Code has
# drawn the typed text, so the first read can still show the empty input row.
# Only "typed text not visible" earns another read; reads may repeat, Enter is
# pressed at most once, and every other outcome ends at once.


def safe_send_constant(name: str, source: Path = SAFE_SEND) -> str:
    found = re.findall(rf"^{name}=(\S+)$", source.read_text(encoding="utf-8"), re.MULTILINE)
    assert len(found) == 1, f"{name} must be assigned exactly once in {source}"
    return found[0]


def post_send_reads(calls: Path) -> int:
    seen = read_calls(calls)
    sends = [index for index, call in enumerate(seen) if call[:1] == ["send"]]
    assert len(sends) == 1, f"expected one send, saw {seen}"
    return sum(call[:1] == ["read-screen"] for call in seen[sends[0] + 1:])


def run_late(
    transport: dict[str, object],
    *,
    reads: int = 1,
    early: str = "",
    then: str = "text",
    message: str = "/quit",
    require_idle: bool = False,
    safe_send: Path | None = None,
) -> tuple[subprocess.CompletedProcess[str], float]:
    transport["env"].update(
        CMUX_LATE_READS=str(reads),
        CMUX_LATE_EARLY=early,
        CMUX_LATE_THEN=then,
        CMUX_CAPTURE_FIXTURE=str(FIXTURES / "permission-4m59.txt"),
    )
    started = time.monotonic()
    result = run_safe_send(
        transport, "late", message, require_idle=require_idle, safe_send=safe_send
    )
    return result, time.monotonic() - started


def sent_only(message: str = "/quit") -> list[list[str]]:
    return [["send", "--workspace", WORKSPACE, "--", message]]


def sent_and_entered(message: str = "/quit") -> list[list[str]]:
    return [*sent_only(message), ["send-key", "--workspace", WORKSPACE, "Enter"]]


def scratch_safe_send(tmp_path: Path, **constants: str) -> Path:
    """A copy of the safe-send pair under test with some constants rewritten."""
    scripts = tmp_path / "scratch-scripts"
    scripts.mkdir()
    source = SAFE_SEND.read_text(encoding="utf-8")
    for name, value in constants.items():
        source, count = re.subn(rf"^{name}=\S+$", f"{name}={value}", source, flags=re.MULTILINE)
        assert count == 1, f"{name} is not assigned exactly once"
    copy = scripts / "safe-send.sh"
    copy.write_text(source, encoding="utf-8")
    copy.chmod(0o755)
    shutil.copy2(SAFE_SEND.parent / "watch-pane-prompt.py", scripts / "watch-pane-prompt.py")
    shutil.copy2(SAFE_SEND.parent / "cmux-calls.sh", scripts / "cmux-calls.sh")
    shutil.copy2(SAFE_SEND.parent / "cmux_calls.py", scripts / "cmux_calls.py")
    return copy


@pytest.mark.parametrize(("reads", "early"), [(1, ""), (1, "/qu"), (3, ""), (3, "/q")])
def test_safe_send_presses_enter_once_the_late_text_is_drawn(
    transport: dict[str, object], reads: int, early: str
) -> None:
    # T1 (empty first read) and T1b (a strict prefix first): red on a single read.
    result, _ = run_late(transport, reads=reads, early=early)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"sent {WORKSPACE}\n"
    assert typed_calls(transport["calls"]) == sent_and_entered()
    assert post_send_reads(transport["calls"]) == reads + 1


def test_safe_send_refuses_text_that_never_appears_within_the_bound(
    transport: dict[str, object],
) -> None:
    # T2: the window ends unconfirmed, so it refuses as before, with no Enter.
    window = int(safe_send_constant("RECHECK_WINDOW_SECONDS"))
    max_reads = int(safe_send_constant("RECHECK_MAX_READS"))
    result, elapsed = run_late(transport, reads=10_000)

    assert result.returncode == 6, result.stderr
    assert "safe_send_refused_input_unconfirmed: pane_input_not_visible;" in result.stderr
    assert typed_calls(transport["calls"]) == sent_only()
    reads = post_send_reads(transport["calls"])
    assert 2 <= reads <= max_reads, reads
    assert f"input line after {reads} reads; Enter not pressed" in result.stderr
    # The window is longer than WINDOW-1 seconds and the last read starts inside it.
    assert elapsed >= window - 1, elapsed
    assert elapsed < window + 3, elapsed


def test_safe_send_read_count_bound_holds_when_the_window_is_long(
    tmp_path: Path, transport: dict[str, object]
) -> None:
    # T2, count bound: with the clock out of the way, reads stop at the cap.
    max_reads = int(safe_send_constant("RECHECK_MAX_READS"))
    copy = scratch_safe_send(tmp_path, RECHECK_WINDOW_SECONDS="600", RECHECK_INTERVAL_SECONDS="0")
    result, _ = run_late(transport, reads=10_000, safe_send=copy)

    assert result.returncode == 6, result.stderr
    assert typed_calls(transport["calls"]) == sent_only()
    assert post_send_reads(transport["calls"]) == max_reads


def test_safe_send_window_bound_holds_when_the_read_cap_is_high(
    tmp_path: Path, transport: dict[str, object]
) -> None:
    # T2, clock bound: with the read cap out of the way, the window still ends it.
    window = int(safe_send_constant("RECHECK_WINDOW_SECONDS"))
    copy = scratch_safe_send(tmp_path, RECHECK_MAX_READS="100000")
    result, elapsed = run_late(transport, reads=10_000, safe_send=copy)

    assert result.returncode == 6, result.stderr
    assert typed_calls(transport["calls"]) == sent_only()
    assert elapsed < window + 3, elapsed
    assert post_send_reads(transport["calls"]) < 100000


@pytest.mark.parametrize(
    ("early", "settled"),
    [("", "different text"), ("/qu", "/qui"), ("", "/qui"), ("/q", "/quit now")],
)
def test_safe_send_refuses_a_pane_that_settles_on_other_text_or_a_prefix(
    transport: dict[str, object], early: str, settled: str
) -> None:
    # T3: other text, a strict prefix and a longer text never confirm.
    result, _ = run_late(transport, early=early, then=f"other:{settled}")

    assert result.returncode == 6, result.stderr
    assert "safe_send_refused_input_unconfirmed" in result.stderr
    assert typed_calls(transport["calls"]) == sent_only()


@pytest.mark.parametrize(
    ("then", "require_idle", "returncode", "refusal"),
    [
        # T4: a prompt on the late read.
        ("prompt", False, 3, "safe_send_refused_prompt_after_send"),
        # T5: an active turn on the late read under --require-idle.
        ("busy", True, 9, "safe_send_refused_busy_after_send"),
        # T6: the late capture fails.
        ("fail", False, 4, "safe_send_refused_capture_after_send"),
    ],
)
def test_safe_send_ends_at_once_on_any_late_outcome_but_text_not_visible(
    transport: dict[str, object], then: str, require_idle: bool, returncode: int, refusal: str
) -> None:
    result, _ = run_late(transport, then=then, require_idle=require_idle)

    assert result.returncode == returncode, result.stderr
    assert refusal in result.stderr
    assert typed_calls(transport["calls"]) == sent_only()
    # One read that saw no text yet, then the read that ended it: no further read.
    assert post_send_reads(transport["calls"]) == 2


def test_safe_send_window_constants_stay_inside_the_reviewed_bounds() -> None:
    window = safe_send_constant("RECHECK_WINDOW_SECONDS")
    max_reads = safe_send_constant("RECHECK_MAX_READS")
    interval = safe_send_constant("RECHECK_INTERVAL_SECONDS")
    assert re.fullmatch(r"[0-9]+", window) and 2 <= int(window) <= 5, window
    assert re.fullmatch(r"[0-9]+", max_reads) and 2 <= int(max_reads) <= 20, max_reads
    assert re.fullmatch(r"0\.[0-9]+", interval), interval
    # The read cap never ends the re-reads before two seconds of waiting.
    assert (int(max_reads) - 1) * float(interval) >= 2, (max_reads, interval)
    # No caller, flag or environment variable can lengthen the window.
    source = SAFE_SEND.read_text(encoding="utf-8")
    assert "${RECHECK_" not in source
