from __future__ import annotations

import fcntl
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import ModuleType

import pytest


ROOT = Path(__file__).resolve().parents[2]
HELPER = Path(os.environ.get("WATCH_PANE_PROMPT_UNDER_TEST", ROOT / "scripts" / "watch-pane-prompt.py"))
FIXTURES = Path(__file__).parent / "fixtures" / "pane-prompts"


def make_tools(tmp_path: Path) -> tuple[Path, Path, Path]:
    cmux = tmp_path / "cmux"
    cmux.write_text(
        "#!/usr/bin/env bash\n"
        "printf '%s\\n' \"$*\" >>\"$CMUX_CALLS\"\n"
        "if [ \"${CAPTURE_FAIL:-0}\" = 1 ]; then echo 'pane unavailable' >&2; exit 1; fi\n"
        "if [ \"${1-} ${2-}\" = 'workspace list' ]; then\n"
        "  [ -z \"${WORKSPACE_LIST:-}\" ] || cat \"$WORKSPACE_LIST\"\n"
        "  exit 0\n"
        "fi\n"
        "workspace=''\n"
        "while [ \"$#\" -gt 0 ]; do\n"
        "  if [ \"$1\" = --workspace ]; then workspace=\"$2\"; break; fi\n"
        "  shift\n"
        "done\n"
        "if [ -n \"${PANE_CAPTURE_DIR:-}\" ]; then\n"
        "  cat \"$PANE_CAPTURE_DIR/${workspace#workspace:}.txt\"\n"
        "else\n"
        "  cat \"$PANE_CAPTURE\"\n"
        "fi\n",
        encoding="utf-8",
    )
    notifier = tmp_path / "notify"
    notifier.write_text(
        "#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >>\"$NOTIFY_CALLS\"\ncat >/dev/null\n",
        encoding="utf-8",
    )
    cmux.chmod(0o755)
    notifier.chmod(0o755)
    return cmux, notifier, tmp_path / "scratch"


def run_tick(
    tmp_path: Path, fixture: str, *, fail: bool = False, status: Path | None = None
) -> subprocess.CompletedProcess[str]:
    cmux, notifier, scratch = make_tools(tmp_path) if not (tmp_path / "cmux").exists() else (
        tmp_path / "cmux",
        tmp_path / "notify",
        tmp_path / "scratch",
    )
    env = os.environ.copy()
    env.update(
        CMUX_CALLS=str(tmp_path / "cmux-calls"),
        NOTIFY_CALLS=str(tmp_path / "notify-calls"),
        PANE_CAPTURE=str(FIXTURES / fixture),
        CAPTURE_FAIL="1" if fail else "0",
        WATCH_PANE_HOST_STATE_DIR=str(tmp_path / "host-state"),
    )
    argv = [
        "python3",
        str(HELPER),
        "--cmux",
        str(cmux),
        "--workspace",
        "workspace:42",
        "--scratch",
        str(scratch),
        "--label",
        "worker-a",
        "--notifier",
        str(notifier),
    ]
    if status is not None:
        argv.extend(["--status-file", str(status)])
    return subprocess.run(
        argv,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def ask_files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "scratch").glob("ask-*.md"))


def notification_count(tmp_path: Path) -> int:
    path = tmp_path / "notify-calls"
    return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0


def add_launch(
    lifecycle_root: Path,
    *,
    label: str,
    kind: str,
    workspace: str,
    pid: int | str,
    brief: str,
    ledger_fields: int = 12,
    status: str = "launched",
    lifecycle: bool = True,
    ledger: bool = True,
    uuid: str = "-",
) -> None:
    """Record one launch: its lifecycle row, its ledger row, or both, as the launcher writes them."""
    lifecycle_root.mkdir(exist_ok=True)
    stamp = "2026-10-08T12:00:00Z"
    if lifecycle:
        with (lifecycle_root / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
            stream.write(
                "\t".join(
                    [
                        stamp,
                        "launch",
                        label,
                        "claude",
                        "/tmp/lineage-worktree",
                        workspace,
                        "-",
                        str(pid),
                        "workspace",
                        "-",
                        uuid,
                        "-",
                        "-",
                    ]
                )
                + "\n"
            )
    if ledger:
        fields = [
            stamp,
            kind,
            "claude",
            "claude-opus-5-5",
            "medium",
            "/tmp/lineage-worktree",
            brief,
            workspace,
            str(pid),
            status,
            "-",
            "-",
        ]
        with (lifecycle_root / "launch-ledger.tsv").open("a", encoding="utf-8") as stream:
            stream.write("\t".join(fields[:ledger_fields]) + "\n")


def add_ack(lifecycle_root: Path, predecessor: str, successor: str) -> None:
    """A 13-field lifecycle `ack` row: `predecessor` handed off to `successor`."""
    fields = ["2026-10-08T12:00:00Z", "ack", predecessor, *["-"] * 7, successor, "-", "-"]
    with (lifecycle_root / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
        stream.write("\t".join(fields) + "\n")


def add_quit_sent(lifecycle_root: Path, label: str) -> None:
    """A 13-field lifecycle `quit-sent` row: the retire path typed /quit into `label`."""
    fields = ["2026-10-08T12:00:00Z", "quit-sent", label, *["-"] * 10]
    with (lifecycle_root / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
        stream.write("\t".join(fields) + "\n")


def run_scan(
    tmp_path: Path,
    lifecycle_root: Path | None,
    *,
    workspace_list: str = "",
    workspace: str = "workspace:42",
    label: str = "roll-ed-1",
    status: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    cmux, notifier, scratch = make_tools(tmp_path) if not (tmp_path / "cmux").exists() else (
        tmp_path / "cmux",
        tmp_path / "notify",
        tmp_path / "scratch",
    )
    workspace_list_path = tmp_path / "workspace-list"
    workspace_list_path.write_text(workspace_list, encoding="utf-8")
    env = os.environ.copy()
    env.update(
        CMUX_CALLS=str(tmp_path / "cmux-calls"),
        NOTIFY_CALLS=str(tmp_path / "notify-calls"),
        PANE_CAPTURE_DIR=str(tmp_path / "captures"),
        WORKSPACE_LIST=str(workspace_list_path),
        CAPTURE_FAIL="0",
        WATCH_PANE_HOST_STATE_DIR=str(tmp_path / "host-state"),
    )
    argv = [
        "python3",
        str(HELPER),
        "--cmux",
        str(cmux),
        "--workspace",
        workspace,
        "--scratch",
        str(scratch),
    ]
    if lifecycle_root is not None:
        argv.extend(["--lifecycle-scratch", str(lifecycle_root)])
    argv.extend(
        [
            "--label",
            label,
            "--notifier",
            str(notifier),
        ]
    )
    if status is not None:
        argv.extend(["--status-file", str(status)])
    return subprocess.run(
        argv,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def set_capture(tmp_path: Path, workspace: str, fixture: str) -> None:
    captures = tmp_path / "captures"
    captures.mkdir(exist_ok=True)
    (captures / f"{workspace.removeprefix('workspace:')}.txt").write_text(
        (FIXTURES / fixture).read_text(encoding="utf-8"),
        encoding="utf-8",
    )


def load_helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location("watch_pane_prompt", HELPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_input_line_requires_the_exact_typed_text() -> None:
    helper = load_helper()

    assert helper.input_line_shows("Working\n❯ exact text", "exact text")
    assert not helper.input_line_shows("Working\n❯ different text", "exact text")
def test_settled_quit_live_capture_with_the_menu_row_above_the_input() -> None:
    # Pin: in the live frame after /quit is typed, the slash menu's cursor row
    # also matches the input shape but draws above the real input row, so the
    # bottom-up scan reads the typed text.
    header, separator, capture = (
        (FIXTURES / "quit-typed-slash-menu.txt").read_text(encoding="utf-8").partition("\n---\n")
    )
    assert separator, "fixture has no provenance header"
    assert "source: cmux read-screen of a live Claude Code pane" in header
    assert "scrubbed:" in header
    assert "reconstructed" not in header.lower()
    helper = load_helper()
    cleaned = helper.clean_capture(capture)
    lines = cleaned.splitlines()
    inputs = [index for index, line in enumerate(lines) if helper.INPUT_LINE.fullmatch(line)]
    menu = [index for index in inputs if "/exit (quit)" in lines[index]]
    assert len(menu) == 1 and menu[0] < inputs[-1], inputs
    assert helper.input_line_shows(cleaned, "/quit")
    assert not helper.input_line_shows(cleaned, "/qui")
    assert not helper.detect_send_guard_prompt(cleaned)
    assert helper.idle_top_level_input_status(cleaned) == (False, "pane_top_level_input_not_empty")


@pytest.mark.parametrize(
    ("capture", "expected", "reason"),
    [
        ("Completed\n\n❯", True, None),
        (
            "Running focused checks (2m 18s · press esc to interrupt)\n\n❯",
            False,
            "pane_target_busy",
        ),
        ("Completed\n\n❯ queued", False, "pane_top_level_input_not_empty"),
        ("Completed without an input", False, "pane_top_level_input_missing"),
    ],
)
def test_idle_top_level_input_requires_empty_prompt_without_busy_status(
    capture: str, expected: bool, reason: str | None
) -> None:
    assert load_helper().idle_top_level_input_status(capture) == (expected, reason)


def test_check_capture_idle_mode_refuses_busy_capture(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stub = capture_stub(
        tmp_path,
        "Running focused checks (2m 18s · press esc to interrupt)\n\n❯",
        "",
        1,
    )

    assert load_helper().check_capture(
        str(stub), "workspace:1", require_idle=True
    ) == 8
    assert capsys.readouterr().err.strip() == "pane_target_busy"



def rule(width: int) -> str:
    return "─" * width


# Real wraps: every non-final row reaches `width` with terminal padding, and
# every message space stays more than five cells from the wrap edge.
CONFIRMED_WRAPS = [
    (
        "❯ aaaa bbbbbbb" + " " * 6 + "\n  cccccccccc\n" + rule(20),
        "aaaa bbbbbbb cccccccccc",
        20,
    ),
    (
        "❯ aaaa bbbbbbb"
        + " " * 6
        + "\n  cccccccccc\n"
        + rule(20)
        + "\n  ? for shortcuts",
        "aaaa bbbbbbb cccccccccc",
        20,
    ),
    (
        "❯ aaaa bbbbbbb" + " " * 6 + "\n    cccccccccc\n" + rule(20),
        "aaaa bbbbbbb cccccccccc",
        20,
    ),
    (
        "❯ aaaa bbbbbbb"
        + " " * 6
        + "\n  cccccccccc"
        + " " * 8
        + "\n  dddddddddd\n"
        + rule(20),
        "aaaa bbbbbbb cccccccccc dddddddddd",
        20,
    ),
]


@pytest.mark.parametrize(("capture", "expected", "width"), CONFIRMED_WRAPS)
def test_input_line_confirms_a_real_soft_wrap(capture: str, expected: str, width: int) -> None:
    assert load_helper().input_line_shows(capture, expected, width)


@pytest.mark.parametrize("expected", ["alpha beta gamma", "alpha beta   gamma"])
def test_input_line_refuses_the_padded_wrap_reproduction(expected: str) -> None:
    capture = "❯ alpha beta  \n  gamma\n" + rule(17)

    assert not load_helper().input_line_shows(
        capture, expected, 17
    ), "a padded wrapped capture must not confirm either spacing"


def test_input_line_refuses_a_space_within_five_cells_of_a_wrap_edge() -> None:
    capture = "❯ alpha beta\n  gamma\n" + rule(17)

    assert not load_helper().input_line_shows(
        capture, "alpha beta gamma", 17
    ), "a message space five cells from the wrap edge is ambiguous"


def test_input_line_refuses_trailing_padding_on_a_short_captured_row() -> None:
    capture = "❯ aaaa bbbbbbb  \n  cccccccccc\n" + rule(20)

    assert not load_helper().input_line_shows(
        capture, "aaaa bbbbbbb cccccccccc", 20
    ), "trailing blanks on a short wrapped row are ambiguous"


def test_input_line_confirms_unambiguous_single_and_wrapped_rows() -> None:
    helper = load_helper()
    capture, expected, width = CONFIRMED_WRAPS[0]

    assert helper.input_line_shows(
        "Working\n❯ exact text", "exact text"
    ), "an exact single-row input must still confirm"
    assert helper.input_line_shows(
        capture, expected, width
    ), "a full-width wrap with spaces away from the edge must still confirm"


def test_input_line_confirms_a_genuine_600_character_wrap() -> None:
    word = "wordsmith"  # 9 cells
    words = [word] * 60
    expected = " ".join(words)
    width = 80
    per_row = (width - 2 + 1) // (len(word) + 1)  # 7 words fit in the 78 usable cells
    rows = [" ".join(words[i : i + per_row]) for i in range(0, len(words), per_row)]
    capture = "\n".join(
        [("❯ " if number == 0 else "  ") + row for number, row in enumerate(rows)]
        + [rule(width), "  ? for shortcuts"]
    )

    assert len(expected) == 599 and len(rows) == 9
    assert load_helper().input_line_shows(capture, expected, width)
    assert not load_helper().input_line_shows(capture, expected + "x", width)
    assert not load_helper().input_line_shows(capture, expected[:-1], width)


# Findings from review round 2, each a refusal.
REFUSED_WRAPS = [
    # r2 1: the row is not the pane's width, so nothing shows it wrapped
    ("❯ abcdef\n  ghij\n" + rule(20), "abcdefghij", 20),
    # r2 1: with no rule row there is no end of the input box
    ("❯ abcdef\n  ghij", "abcdefghij", 8),
    # r2 2: an extra row inside the input box
    ("❯ alpha beta\n  gamma\n  EXTRA\n" + rule(12), "alpha beta gamma", 12),
    ("❯ alpha beta\n  gamma\n  EXTRA", "alpha beta gamma", 12),
    # r2 3: a trailing border character is text, not a border
    ("❯ alpha beta\n  gamma│\n" + rule(12), "alpha beta gamma", 12),
    ("│ ❯ abcd │\n│   efgh │\n╰" + "─" * 8 + "╯", "abcdefgh", 10),
    # r2 4: a space deleted at a full-row break
    (
        "❯ ffffeehaffde dghdbdda\n  bbdaedacf aa\n" + rule(23),
        "ffffeehaffde dghdbddabbdaedacf aa",
        23,
    ),
    ("❯ aaaa bbbb\n  cccc\n" + rule(11), "aaaa bbbbcccc", 11),
    # r2 5: a stray narrower rule row does not set the width
    ("❯ alpha beta\n  gamma\n" + rule(12) + "\n" + "x" * 100, "alpha beta gamma", 100),
    # no rule row closes the input box, so there is no end to the input region
    ("❯ alpha beta\n  gamma", "alpha beta gamma", 12),
    # a screen hint is not the rest of the message
    ("❯ hello\n  ? for shortcuts\n" + rule(10), "hello ? for shortcuts", 10),
    ("❯ hellooo\n  ? for shortcuts\n" + rule(10), "hellooo ? for shortcuts", 10),
    # an empty prompt cannot be completed by a following row
    ("❯\ny\n" + rule(5), "y", 5),
    ("❯ \nyes\n" + rule(5), "yes", 5),
    # a blank row between parts is not a wrap
    ("❯ hello\n\n  world\n" + rule(11), "hello world", 11),
    # text left over after the message
    ("❯ alpha beta\n  gammaXX\n" + rule(12), "alpha beta gamma", 12),
    # text that differs
    ("❯ alpha beta\n  gammx\n" + rule(12), "alpha beta gamma", 12),
    # a word that is not at the break
    ("❯ abc\nbca\n" + rule(5), "abcabc", 5),
    # a word longer than a row is split mid-word, which looks like a dropped space
    ("❯ aaaaaaaaaa\n  aa\n" + rule(12), "aaaaaaaaaaaa", 12),
    ("❯ abcdef\n  ghi\n" + rule(8), "abcdefghi", 8),
    # a double space at a break collapses when a pane wraps; it is not a plain space
    ("❯ aaaa\n  bbbb\n" + rule(8), "aaaa  bbbb", 8),
    # a wide character cannot be placed in a column count
    ("❯ 日本語 日本語\n  語\n" + rule(10), "日本語 日本語 語", 10),
]


@pytest.mark.parametrize(("capture", "expected", "width"), REFUSED_WRAPS)
def test_input_line_refuses_what_is_not_a_real_soft_wrap(
    capture: str, expected: str, width: int
) -> None:
    assert not load_helper().input_line_shows(capture, expected, width)


def test_input_line_confirms_an_unambiguous_single_space_control() -> None:
    assert load_helper().input_line_shows(
        "❯ a b\n  cccccccc\n" + rule(12), "a b cccccccc", 12
    )


@pytest.mark.parametrize("width", [None, 0, -5, True, "80", 80.0])
def test_input_line_refuses_any_multi_row_match_without_a_usable_width(width: object) -> None:
    capture, expected, valid_width = CONFIRMED_WRAPS[0]

    assert load_helper().input_line_shows(capture, expected, valid_width)
    assert not load_helper().input_line_shows(capture, expected, width)


@pytest.mark.parametrize("width", [21, 19, 23, 100])
def test_input_line_refuses_when_the_width_is_not_the_rule_rows(width: int) -> None:
    capture, expected, _ = CONFIRMED_WRAPS[0]

    assert not load_helper().input_line_shows(capture, expected, width)


@pytest.mark.parametrize("width", [12, 13, 14, 15, 16, 17])
def test_input_line_refuses_a_space_within_five_cells_of_the_wrap_edge(width: int) -> None:
    # The dropped space follows column 12, from zero through five cells before the edge.
    assert not load_helper().input_line_shows(
        "❯ alpha beta\n  gamma\n" + rule(width), "alpha beta gamma", width
    )


@pytest.mark.parametrize("width", [18, 19, 20])
def test_input_line_refuses_a_row_short_of_the_width_when_the_next_word_would_fit(
    width: int,
) -> None:
    assert not load_helper().input_line_shows(
        "❯ alpha beta\n  gamma\n" + rule(width), "alpha beta gamma", width
    )



def test_input_line_still_confirms_a_single_row_without_a_width() -> None:
    helper = load_helper()

    assert helper.input_line_shows("Working\n❯ exact text", "exact text")
    assert helper.input_line_shows("│ ❯ exact text │", "exact text")
    assert not helper.input_line_shows("Working\n❯ different text", "exact text")


def test_input_line_matches_the_fuzzed_word_wraps_and_nothing_else() -> None:
    import random
    import textwrap

    helper = load_helper()
    rng = random.Random(7)

    def words(count: int) -> str:
        return " ".join(
            "".join(rng.choice("abcdefgh") for _ in range(rng.randint(1, 12)))
            for _ in range(count)
        )

    policy_mismatches = false_confirms = 0
    cases = 4000
    for _ in range(cases):
        width = rng.randint(14, 60)
        message = words(rng.randint(2, 25))
        rows = textwrap.wrap(message, width - 2)
        lines = (["─" * width] if rng.random() < 0.5 else []) + [
            ("❯ " if number == 0 else "  ") + row for number, row in enumerate(rows)
        ]
        capture = "\n".join(lines + ["─" * width, "  ? for shortcuts"])
        ambiguous = any(
            any(
                width - (2 + index) <= 5
                for index, character in enumerate(row)
                if character == " "
            )
            or width - (2 + len(row)) <= 5
            for row in rows[:-1]
        )
        if helper.input_line_shows(capture, message, width) == ambiguous:
            policy_mismatches += 1
        position = rng.randrange(len(message))
        kind = rng.choice("dis")
        if kind == "d":
            altered = message[:position] + message[position + 1 :]
        elif kind == "i":
            altered = message[:position] + "Z" + message[position:]
        else:
            altered = message[:position] + message[position + 1 :] if message[position] == " " else message
        if (
            altered != message
            and altered == altered.strip()
            and "  " not in altered
            and helper.input_line_shows(capture, altered, width)
        ):
            false_confirms += 1
    assert (policy_mismatches, false_confirms) == (0, 0)


def size_stub(tmp_path: Path, stdout: str, returncode: int = 0) -> Path:
    stub = tmp_path / "size-cmux"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "Path(os.environ['SIZE_CALLS']).open('a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"sys.stdout.write({stdout!r})\n"
        f"raise SystemExit({returncode})\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        ('{"cols": 80, "rows": 24}', 80),
        ('{"columns": 132}', 132),
        ('{"size": {"cols": 80, "rows": 24}}', 80),
        ('{"cols": 80, "size": {"cols": 80}}', 80),
        # not a positive integer
        ('{"cols": 0}', None),
        ('{"cols": -80}', None),
        ('{"cols": true}', None),
        ('{"cols": "80"}', None),
        ('{"cols": 80.5}', None),
        ('{"cols": null}', None),
        # absent or contradictory
        ('{"rows": 24}', None),
        ('{"cols": 80, "size": {"cols": 81}}', None),
        ('{"cols": 80, "columns": "wide"}', None),
        ('{"a": {"b": {"c": {"cols": 80}}}}', None),
        ("[80]", None),
        ("not json", None),
        ("", None),
    ],
)
def test_pane_width_reads_one_positive_integer_column_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: str, expected: int | None
) -> None:
    calls = tmp_path / "size-calls.jsonl"
    monkeypatch.setenv("SIZE_CALLS", str(calls))
    stub = size_stub(tmp_path, stdout)

    assert load_helper().pane_width(str(stub), "surface:7", "--surface") == expected
    assert json.loads(calls.read_text(encoding="utf-8")) == [
        "surface", "size", "--surface", "surface:7", "--json"
    ]


def test_pane_width_is_none_when_the_query_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SIZE_CALLS", str(tmp_path / "size-calls.jsonl"))
    helper = load_helper()

    assert helper.pane_width(str(size_stub(tmp_path, '{"cols": 80}', 1)), "workspace:1") is None
    assert helper.pane_width(str(tmp_path / "missing-cmux"), "workspace:1") is None


def capture_stub(tmp_path: Path, capture: str, size_stdout: str, size_rc: int = 0) -> Path:
    stub = tmp_path / "capture-cmux"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "if sys.argv[1:2] == ['read-screen']:\n"
        f"    sys.stdout.write({capture!r})\n"
        "elif sys.argv[1:3] == ['surface', 'size']:\n"
        f"    sys.stdout.write({size_stdout!r})\n"
        f"    raise SystemExit({size_rc})\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub


@pytest.mark.parametrize(
    ("capture", "expected", "width", "reason"),
    [
        (
            "❯ alpha beta  \n  gamma\n" + rule(17),
            "alpha beta gamma",
            17,
            "pane_input_wrap_ambiguous_padding",
        ),
        (
            "❯ alpha beta  \n  gamma\n" + rule(17),
            "alpha beta   gamma",
            17,
            "pane_input_wrap_ambiguous_padding",
        ),
        (
            "❯ alpha beta\n  gamma\n" + rule(17),
            "alpha beta gamma",
            17,
            "pane_input_wrap_ambiguous_space",
        ),
    ],
)
def test_check_capture_names_ambiguous_wrapped_input(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    capture: str,
    expected: str,
    width: int,
    reason: str,
) -> None:
    stub = capture_stub(tmp_path, capture, f'{{"cols": {width}}}')

    assert load_helper().check_capture(str(stub), "workspace:1", expected) == 6
    assert capsys.readouterr().err.strip() == reason


def test_check_capture_names_padding_at_width_minus_one_boundary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    width = 20
    first_row = "❯ aaaa bbbbbbb" + " " * 5
    assert len(first_row) == width - 1 and first_row.endswith(" ")
    capture = first_row + "\n  cccccccccc\n" + rule(width)
    stub = capture_stub(tmp_path, capture, f'{{"cols": {width}}}')

    assert (
        load_helper().check_capture(
            str(stub), "workspace:1", "aaaa bbbbbbb cccccccccc"
        )
        == 6
    )
    assert capsys.readouterr().err.strip() == "pane_input_wrap_ambiguous_padding"


@pytest.mark.parametrize(
    ("size_stdout", "size_rc", "exit_code"),
    [
        ('{"cols": 20}', 0, 0),
        ("", 1, 6),
        ("not json", 0, 6),
        ('{"cols": 21}', 0, 6),
        ('{"cols": 0}', 0, 6),
    ],
)
def test_check_capture_confirms_a_wrap_only_against_the_reported_width(
    tmp_path: Path, size_stdout: str, size_rc: int, exit_code: int
) -> None:
    capture, expected, _ = CONFIRMED_WRAPS[0]
    stub = capture_stub(tmp_path, capture, size_stdout, size_rc)

    assert load_helper().check_capture(str(stub), "workspace:1", expected) == exit_code


def test_check_capture_does_not_ask_the_width_for_a_single_row(tmp_path: Path) -> None:
    stub = capture_stub(tmp_path, "❯ exact text", "", 1)

    assert load_helper().check_capture(str(stub), "workspace:1", "exact text") == 0


def test_production_code_has_no_test_only_seam() -> None:
    for path in (ROOT / "scripts" / "watch-pane-prompt.py", ROOT / "scripts" / "launch-seat.sh"):
        assert "WATCH_PANE_PROMPT_UNDER_TEST" not in path.read_text(encoding="utf-8")


def test_successor_appearing_after_start_fires_one_episode(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-1",
        kind="ROLL",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/brief.md",
    )
    set_capture(tmp_path, "workspace:42", "busy.txt")
    assert run_scan(tmp_path, lifecycle_root).returncode == 0

    add_launch(
        lifecycle_root,
        label="roll-ed-2",
        kind="continuation",
        workspace="workspace:43",
        pid=4300,
        brief="/tmp/handoff-roll-ed-1.txt",
    )
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")
    assert run_scan(tmp_path, lifecycle_root).returncode == 0
    assert run_scan(tmp_path, lifecycle_root).returncode == 0

    assert len(ask_files(tmp_path)) == 1, "successor prompt did not produce exactly one ask"
    assert notification_count(tmp_path) == 1, "successor prompt did not produce exactly one ping"


def test_recorded_lineage_excludes_predecessor_and_keeps_successor_and_close(
    tmp_path: Path,
) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-2",
        kind="continuation",
        workspace="workspace:41",
        pid=4100,
        brief="/tmp/handoff-roll-ed-1.txt",
    )
    add_launch(
        lifecycle_root,
        label="roll-ed-3",
        kind="continuation",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/handoff-roll-ed-2.txt",
    )
    add_launch(
        lifecycle_root,
        label="roll-ed-4",
        kind="continuation",
        workspace="workspace:43",
        pid=4300,
        brief="/tmp/handoff-roll-ed-3.txt",
    )
    add_launch(
        lifecycle_root,
        label="close-ed",
        kind="CLOSE",
        workspace="workspace:44",
        pid=4400,
        brief="/tmp/handoff-roll-ed-3.txt",
    )
    set_capture(tmp_path, "workspace:41", "permission-4m59.txt")
    for workspace in ("workspace:42", "workspace:43", "workspace:44"):
        set_capture(tmp_path, workspace, "busy.txt")

    assert run_scan(tmp_path, lifecycle_root, label="roll-ed-3").returncode == 0
    assert ask_files(tmp_path) == [], "predecessor prompt produced an ask"
    assert notification_count(tmp_path) == 0, "predecessor prompt produced a ping"

    set_capture(tmp_path, "workspace:41", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")
    assert run_scan(tmp_path, lifecycle_root, label="roll-ed-3").returncode == 0
    assert len(ask_files(tmp_path)) == 1, "successor prompt did not produce one ask"
    assert notification_count(tmp_path) == 1, "successor prompt did not produce one ping"

    set_capture(tmp_path, "workspace:43", "busy.txt")
    set_capture(tmp_path, "workspace:44", "permission-4m59.txt")
    assert run_scan(tmp_path, lifecycle_root, label="roll-ed-3").returncode == 0
    assert len(ask_files(tmp_path)) == 2, "CLOSE prompt was not discovered"
    assert notification_count(tmp_path) == 2, "CLOSE prompt did not produce one ping"


# A watcher armed by the workspace UUID (LAUNCH-SEAT-POINTER-UNSENT1): a launch
# whose pointer send failed targets the UUID, never the short ref a concurrent
# retire can reassign.
SEAT_UUID = "00000000-0000-4000-8000-000000000042"


def read_screen_targets(tmp_path: Path) -> list[str]:
    calls = (tmp_path / "cmux-calls").read_text(encoding="utf-8").splitlines()
    return [call.split()[2] for call in calls if call.startswith("read-screen --workspace ")]


def uuid_lineage(tmp_path: Path, *, recorded_uuid: str = SEAT_UUID) -> Path:
    """The seat roll-ed-1 on workspace:42 (its UUID recorded) and its successor on workspace:43."""
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-1",
        kind="ROLL",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/brief.md",
        uuid=recorded_uuid,
    )
    add_launch(
        lifecycle_root,
        label="roll-ed-2",
        kind="continuation",
        workspace="workspace:43",
        pid=4300,
        brief="/tmp/handoff-roll-ed-1.txt",
    )
    return lifecycle_root


@pytest.mark.parametrize("recorded_uuid", [SEAT_UUID, "-"])
def test_uuid_armed_scan_reads_the_uuid_and_the_successor_never_the_short_ref(
    tmp_path: Path, recorded_uuid: str
) -> None:
    # The lifecycle names workspace:42 for the seat while its watcher targets
    # the UUID: the short ref is never read (a concurrent retire may have handed
    # it to another seat, whose prompt sits there), and the successor on
    # workspace:43 is still scanned.
    lifecycle_root = uuid_lineage(tmp_path, recorded_uuid=recorded_uuid)
    set_capture(tmp_path, SEAT_UUID, "busy.txt")
    set_capture(tmp_path, "workspace:42", "permission-4m59.txt")
    set_capture(tmp_path, "workspace:43", "busy.txt")

    assert run_scan(tmp_path, lifecycle_root, workspace=SEAT_UUID, label="roll-ed-1").returncode == 0
    assert read_screen_targets(tmp_path) == [SEAT_UUID, "workspace:43"]
    assert ask_files(tmp_path) == [], "the reassignable short ref was scanned"
    assert notification_count(tmp_path) == 0

    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")
    assert run_scan(tmp_path, lifecycle_root, workspace=SEAT_UUID, label="roll-ed-1").returncode == 0
    assert len(ask_files(tmp_path)) == 1, "the successor's prompt was not surfaced"
    assert notification_count(tmp_path) == 1


def test_uuid_armed_scan_keeps_another_launch_on_the_alias_titled_differently(tmp_path: Path) -> None:
    # Only the original launch's alias is replaced: a CLOSE seat of the lineage
    # on its own short ref is scanned by that ref.
    lifecycle_root = uuid_lineage(tmp_path)
    add_launch(
        lifecycle_root,
        label="close-ed",
        kind="CLOSE",
        workspace="workspace:44",
        pid=4400,
        brief="/tmp/handoff-roll-ed-1.txt",
    )
    for workspace in (SEAT_UUID, "workspace:42", "workspace:43", "workspace:44"):
        set_capture(tmp_path, workspace, "busy.txt")

    assert run_scan(tmp_path, lifecycle_root, workspace=SEAT_UUID, label="roll-ed-1").returncode == 0
    assert read_screen_targets(tmp_path) == [SEAT_UUID, "workspace:43", "workspace:44"]


@pytest.mark.parametrize("recorded_uuid", [SEAT_UUID, "-"])
def test_uuid_armed_scan_keeps_a_continuation_handed_the_original_short_ref(
    tmp_path: Path, recorded_uuid: str
) -> None:
    # A retire handed the UUID-owned seat's short ref (workspace:42) to its
    # continuation. The original launch is left out by its launch identity, not
    # by the ref, so the continuation, another launch on the same ref, is
    # still scanned and its prompt surfaced.
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-1",
        kind="ROLL",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/brief.md",
        uuid=recorded_uuid,
    )
    add_launch(
        lifecycle_root,
        label="roll-ed-2",
        kind="continuation",
        workspace="workspace:42",
        pid=4300,
        brief="/tmp/handoff-roll-ed-1.txt",
    )
    helper = load_helper()
    assert helper.recorded_lineage(lifecycle_root, "roll-ed-1", SEAT_UUID) == (["workspace:42"], "")

    set_capture(tmp_path, SEAT_UUID, "busy.txt")
    set_capture(tmp_path, "workspace:42", "permission-4m59.txt")
    assert run_scan(tmp_path, lifecycle_root, workspace=SEAT_UUID, label="roll-ed-1").returncode == 0
    assert read_screen_targets(tmp_path) == [SEAT_UUID, "workspace:42"]
    assert len(ask_files(tmp_path)) == 1, "the continuation's prompt was not surfaced"
    assert notification_count(tmp_path) == 1


def test_short_ref_armed_scan_is_unchanged(tmp_path: Path) -> None:
    lifecycle_root = uuid_lineage(tmp_path)
    for workspace in ("workspace:42", "workspace:43"):
        set_capture(tmp_path, workspace, "busy.txt")

    assert run_scan(tmp_path, lifecycle_root, workspace="workspace:42", label="roll-ed-1").returncode == 0
    assert read_screen_targets(tmp_path) == ["workspace:42", "workspace:43"]


def test_uuid_armed_title_scan_skips_the_label_titled_short_ref(tmp_path: Path) -> None:
    set_capture(tmp_path, SEAT_UUID, "busy.txt")
    set_capture(tmp_path, "workspace:42", "permission-4m59.txt")
    set_capture(tmp_path, "workspace:43", "busy.txt")

    result = run_scan(
        tmp_path,
        None,
        workspace=SEAT_UUID,
        label="roll-ed-1",
        workspace_list="workspace:42 roll-ed-1\nworkspace:43 roll-ed-2\n",
    )
    assert result.returncode == 0
    assert read_screen_targets(tmp_path) == [SEAT_UUID, "workspace:43"]
    assert ask_files(tmp_path) == []


def test_uuid_state_key_keeps_one_open_prompt_across_scans(tmp_path: Path) -> None:
    # The UUID is the pane's state key: an open prompt is asked and pinged once,
    # however many scans see it, and its episode is recorded once.
    lifecycle_root = uuid_lineage(tmp_path)
    set_capture(tmp_path, SEAT_UUID, "permission-4m59.txt")
    set_capture(tmp_path, "workspace:43", "busy.txt")

    for _ in range(3):
        assert run_scan(tmp_path, lifecycle_root, workspace=SEAT_UUID, label="roll-ed-1").returncode == 0

    assert len(ask_files(tmp_path)) == 1
    assert notification_count(tmp_path) == 1
    state = (tmp_path / "scratch" / ".pane-prompt-hashes").read_text(encoding="utf-8")
    assert state.startswith(f"{SEAT_UUID}\t")
    opened = [
        line
        for line in (tmp_path / "scratch" / "pane-episodes.log").read_text(encoding="utf-8").splitlines()
        if "\tpane_blocked\t" in line
    ]
    assert len(opened) == 1 and opened[0].split("\t")[2].startswith(f"{SEAT_UUID} ")


def test_pane_record_grammar_takes_a_uuid_key() -> None:
    helper = load_helper()
    line = f"2026-11-14T00:00:00Z\tpane_blocked\t{SEAT_UUID} permission 0123456789abcdef detail"
    kind, match = helper.owed_line_kind(line.encode("utf-8"))
    assert kind == "pane_record" and match is not None
    assert match.group("workspace") == SEAT_UUID
    for near_miss in (SEAT_UUID[:-1], f"{SEAT_UUID}0", f"workspace:{SEAT_UUID}"):
        line = f"2026-11-14T00:00:00Z\tpane_blocked\t{near_miss} permission 0123456789abcdef detail"
        assert helper.owed_line_kind(line.encode("utf-8"))[0] == "other", near_miss


def test_predecessor_close_is_excluded_from_recorded_lineage(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-2",
        kind="continuation",
        workspace="workspace:41",
        pid=4100,
        brief="/tmp/handoff-roll-ed-1.txt",
    )
    add_launch(
        lifecycle_root,
        label="roll-ed-3",
        kind="continuation",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/handoff-roll-ed-2.txt",
    )
    add_launch(
        lifecycle_root,
        label="close-ed",
        kind="CLOSE",
        workspace="workspace:44",
        pid=4400,
        brief="/tmp/handoff-roll-ed-2.txt",
    )
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:44", "permission-4m59.txt")

    assert run_scan(tmp_path, lifecycle_root, label="roll-ed-3").returncode == 0

    assert ask_files(tmp_path) == [], "a predecessor's CLOSE prompt produced an ask"
    assert notification_count(tmp_path) == 0, "a predecessor's CLOSE prompt produced a ping"


def test_name_based_successor_uses_numeric_suffix_order(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-9",
        kind="ROLL",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/brief.md",
    )
    add_launch(
        lifecycle_root,
        label="roll-ed-10",
        kind="continuation",
        workspace="workspace:43",
        pid=4300,
        brief="/tmp/brief.md",
    )
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")

    assert run_scan(tmp_path, lifecycle_root, label="roll-ed-9").returncode == 0

    assert len(ask_files(tmp_path)) == 1, "roll-ed-10 was not treated as roll-ed-9's successor"
    assert notification_count(tmp_path) == 1


def test_name_based_successor_is_discovered_without_handoff_parent(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-1",
        kind="ROLL",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/brief.md",
    )
    add_launch(
        lifecycle_root,
        label="roll-ed-2",
        kind="continuation",
        workspace="workspace:43",
        pid=4300,
        brief="/tmp/brief.md",
    )
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")

    assert run_scan(tmp_path, lifecycle_root).returncode == 0

    assert len(ask_files(tmp_path)) == 1, "name-based successor was not scanned"
    assert notification_count(tmp_path) == 1


def test_name_based_close_is_discovered_without_handoff_parent(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-1",
        kind="ROLL",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/brief.md",
    )
    add_launch(
        lifecycle_root,
        label="close-ed",
        kind="CLOSE",
        workspace="workspace:44",
        pid=4400,
        brief="/tmp/brief.md",
    )
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:44", "permission-4m59.txt")

    assert run_scan(tmp_path, lifecycle_root).returncode == 0

    assert len(ask_files(tmp_path)) == 1, "name-based CLOSE was not scanned"
    assert notification_count(tmp_path) == 1




def test_same_prompt_in_two_workspaces_fires_two_episodes(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-1",
        kind="ROLL",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/brief.md",
    )
    add_launch(
        lifecycle_root,
        label="roll-ed-2",
        kind="continuation",
        workspace="workspace:43",
        pid=4300,
        brief="/tmp/handoff-roll-ed-1.txt",
    )
    set_capture(tmp_path, "workspace:42", "permission-4m59.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")

    assert run_scan(tmp_path, lifecycle_root).returncode == 0
    assert run_scan(tmp_path, lifecycle_root).returncode == 0

    assert len(ask_files(tmp_path)) == 2, "same prompt was not keyed per workspace"
    assert notification_count(tmp_path) == 2, "same prompt did not ping once per workspace"


def test_close_workspace_is_discovered_from_launch_records(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-1",
        kind="ROLL",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/brief.md",
    )
    add_launch(
        lifecycle_root,
        label="close-ed",
        kind="CLOSE",
        workspace="workspace:44",
        pid=4400,
        brief="/tmp/handoff-roll-ed-1.txt",
    )
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:44", "permission-4m59.txt")

    assert run_scan(tmp_path, lifecycle_root).returncode == 0

    assert len(ask_files(tmp_path)) == 1, "CLOSE prompt was not surfaced"
    assert notification_count(tmp_path) == 1
    assert "read-screen --workspace workspace:44" in (
        tmp_path / "cmux-calls"
    ).read_text(encoding="utf-8")


def test_title_fallback_matches_only_exact_lineage_titles(tmp_path: Path) -> None:
    lifecycle_root = None
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")
    set_capture(tmp_path, "workspace:44", "permission-4m59.txt")
    set_capture(tmp_path, "workspace:45", "permission-4m59.txt")
    workspace_list = (
        "workspace:42 roll-ed-1\n"
        "workspace:43 roll-ed-2\n"
        "workspace:44 close-ed\n"
        "workspace:45 roll-ed-review-2\n"
    )

    assert run_scan(tmp_path, lifecycle_root, workspace_list=workspace_list).returncode == 0

    assert len(ask_files(tmp_path)) == 2
    calls = (tmp_path / "cmux-calls").read_text(encoding="utf-8")
    assert "read-screen --workspace workspace:43" in calls
    assert "read-screen --workspace workspace:44" in calls
    assert "read-screen --workspace workspace:45" not in calls


def test_restart_keeps_recorded_workspace_episode(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-1",
        kind="ROLL",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/brief.md",
    )
    set_capture(tmp_path, "workspace:42", "permission-4m59.txt")

    assert run_scan(tmp_path, lifecycle_root).returncode == 0
    assert run_scan(tmp_path, lifecycle_root).returncode == 0

    assert len(ask_files(tmp_path)) == 1, "watcher restart repeated an open prompt"
    assert notification_count(tmp_path) == 1, "watcher restart repeated an open-prompt ping"


def test_legacy_digest_state_migrates_without_repeating_open_prompt(tmp_path: Path) -> None:
    helper = load_helper()
    capture = (FIXTURES / "permission-4m59.txt").read_text(encoding="utf-8")
    detected = helper.detect_prompt(helper.clean_capture(capture))
    assert detected is not None
    digest = hashlib.sha256(helper.normalized_prompt(detected[2]).encode()).hexdigest()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / ".pane-prompt-hashes").write_text(f"{digest}\n", encoding="utf-8")

    assert run_tick(tmp_path, "permission-4m59.txt").returncode == 0
    assert ask_files(tmp_path) == [], "legacy state repeated an unchanged open prompt"
    assert notification_count(tmp_path) == 0, "legacy state repeated an unchanged prompt ping"
    assert (scratch / ".pane-prompt-hashes").read_text(encoding="utf-8") == (
        f"workspace:42\t{digest}\n"
    )

    assert run_tick(tmp_path, "ask-user-question.txt").returncode == 0
    assert len(ask_files(tmp_path)) == 1, "different prompt did not produce one ask"
    assert notification_count(tmp_path) == 1, "different prompt did not produce one ping"


def test_legacy_digest_is_assigned_to_launch_workspace(tmp_path: Path) -> None:
    helper = load_helper()
    capture = (FIXTURES / "permission-4m59.txt").read_text(encoding="utf-8")
    detected = helper.detect_prompt(helper.clean_capture(capture))
    assert detected is not None
    digest = hashlib.sha256(helper.normalized_prompt(detected[2]).encode()).hexdigest()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / ".pane-prompt-hashes").write_text(f"{digest}\n", encoding="utf-8")
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-1",
        kind="ROLL",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/brief.md",
    )
    add_launch(
        lifecycle_root,
        label="roll-ed-2",
        kind="continuation",
        workspace="workspace:43",
        pid=4300,
        brief="/tmp/handoff-roll-ed-1.txt",
    )
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")

    assert run_scan(tmp_path, lifecycle_root).returncode == 0

    assert len(ask_files(tmp_path)) == 1, "legacy digest was assigned to the successor workspace"
    assert notification_count(tmp_path) == 1
    assert (scratch / ".pane-prompt-hashes").read_text(encoding="utf-8") == (
        f"workspace:42\t{digest}\nworkspace:43\t{digest}\n"
    )


def test_undecodable_prompt_state_is_repaired_without_repeating_prompt(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    state_path = scratch / ".pane-prompt-hashes"
    state_path.write_bytes(b"\xff\xfe\x00\x01garbage\n")

    first = run_tick(tmp_path, "permission-4m59.txt")

    assert first.returncode == 0, first.stderr
    assert first.stderr.splitlines() == [
        f"launch-seat watch: prompt state is not valid UTF-8: {state_path}"
    ]
    assert len(ask_files(tmp_path)) == 1
    assert notification_count(tmp_path) == 1
    assert state_path.read_text(encoding="utf-8").startswith("workspace:42\t")

    second = run_tick(tmp_path, "permission-4m59.txt")

    assert second.returncode == 0, second.stderr
    assert second.stderr == ""
    assert len(ask_files(tmp_path)) == 1, "repaired state repeated an unchanged prompt"
    assert notification_count(tmp_path) == 1, "repaired state repeated an unchanged prompt ping"


@pytest.mark.parametrize("ledger_name", ["seat-lifecycle.tsv", "launch-ledger.tsv"])
def test_undecodable_ledger_keeps_launch_workspace_scannable(
    tmp_path: Path, ledger_name: str
) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-1",
        kind="ROLL",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/brief.md",
    )
    (lifecycle_root / ledger_name).write_bytes(b"\xff\xfe\x00\x01garbage\n")
    set_capture(tmp_path, "workspace:42", "permission-4m59.txt")

    result = run_scan(tmp_path, lifecycle_root)

    assert result.returncode == 0, f"{ledger_name} decode error stopped the scan: {result.stderr}"
    assert len(ask_files(tmp_path)) == 1, f"{ledger_name} hid the launch-workspace prompt"
    assert notification_count(tmp_path) == 1, f"{ledger_name} suppressed the prompt ping"


def test_countdown_is_written_and_deduped_as_time_changes(tmp_path: Path) -> None:
    for fixture in ("permission-4m59.txt", "permission-4m59.txt", "permission-3m41.txt"):
        assert run_tick(tmp_path, fixture).returncode == 0

    assert len(ask_files(tmp_path)) == 1
    assert notification_count(tmp_path) == 1
    contents = ask_files(tmp_path)[0].read_text(encoding="utf-8")
    assert "Prompt class: permission_auto_deny" in contents
    assert "Countdown: 4:59" in contents


def test_unrelated_changing_output_does_not_repeat_prompt(tmp_path: Path) -> None:
    for fixture in (
        "permission-changing-output-1.txt",
        "permission-changing-output-2.txt",
        "permission-changing-output-3.txt",
    ):
        assert run_tick(tmp_path, fixture).returncode == 0

    assert len(ask_files(tmp_path)) == 1, "changing output repeated the same prompt ask"
    assert notification_count(tmp_path) == 1, "changing output repeated the same notification"


def test_prompt_rearms_after_a_tick_without_it(tmp_path: Path) -> None:
    for fixture in ("permission-3m41.txt", "busy.txt", "permission-3m41.txt"):
        assert run_tick(tmp_path, fixture).returncode == 0

    assert len(ask_files(tmp_path)) == 2, "cleared prompt did not re-arm"
    assert notification_count(tmp_path) == 2, "re-armed prompt did not notify"


def test_time_like_prompt_content_remains_distinct(tmp_path: Path) -> None:
    assert run_tick(tmp_path, "selection-time-1m30.txt").returncode == 0
    assert run_tick(tmp_path, "selection-time-2m45.txt").returncode == 0

    assert len(ask_files(tmp_path)) == 2, "distinct time-like option text was normalized"
    assert notification_count(tmp_path) == 2


def test_ask_user_question_is_written_once(tmp_path: Path) -> None:
    assert run_tick(tmp_path, "ask-user-question.txt").returncode == 0
    assert run_tick(tmp_path, "ask-user-question.txt").returncode == 0

    assert len(ask_files(tmp_path)) == 1
    assert notification_count(tmp_path) == 1
    assert "Prompt class: ask_user_question" in ask_files(tmp_path)[0].read_text(encoding="utf-8")


def test_different_prompt_fires_and_uses_the_next_number(tmp_path: Path) -> None:
    assert run_tick(tmp_path, "permission-4m59.txt").returncode == 0
    assert run_tick(tmp_path, "ask-user-question.txt").returncode == 0

    assert [path.name for path in ask_files(tmp_path)] == ["ask-1.md", "ask-2.md"]
    assert notification_count(tmp_path) == 2


def test_newest_visible_prompt_wins(tmp_path: Path) -> None:
    assert run_tick(tmp_path, "permission-4m59.txt").returncode == 0
    assert run_tick(tmp_path, "permission-followed-by-question.txt").returncode == 0

    asks = ask_files(tmp_path)
    assert [path.name for path in asks] == ["ask-1.md", "ask-2.md"], "newer prompt was masked"
    assert notification_count(tmp_path) == 2
    assert "Prompt class: ask_user_question" in asks[1].read_text(encoding="utf-8")


def test_busy_capture_does_nothing(tmp_path: Path) -> None:
    assert run_tick(tmp_path, "busy.txt").returncode == 0
    assert ask_files(tmp_path) == []
    assert notification_count(tmp_path) == 0


def test_numbered_output_with_navigation_text_is_not_a_prompt(tmp_path: Path) -> None:
    assert run_tick(tmp_path, "ordinary-numbered-output.txt").returncode == 0

    assert ask_files(tmp_path) == [], "ordinary numbered output was classified as a selection prompt"
    assert notification_count(tmp_path) == 0


def test_quoted_auto_deny_text_is_not_a_prompt(tmp_path: Path) -> None:
    assert run_tick(tmp_path, "quoted-auto-deny.txt").returncode == 0

    assert ask_files(tmp_path) == [], "quoted countdown text was classified as a permission prompt"
    assert notification_count(tmp_path) == 0


def test_auto_deny_text_with_a_log_prefix_is_not_a_prompt(tmp_path: Path) -> None:
    assert run_tick(tmp_path, "prefixed-auto-deny.txt").returncode == 0

    assert ask_files(tmp_path) == [], "prefixed countdown text was classified as a permission prompt"
    assert notification_count(tmp_path) == 0


def test_permission_capture_starts_five_lines_before_question() -> None:
    helper = load_helper()
    capture = (FIXTURES / "permission-context-window.txt").read_text(encoding="utf-8")

    detected = helper.detect_prompt(capture)

    assert detected is not None
    assert detected[2].splitlines()[0] == "context line five"
    assert "context line six" not in detected[2]


def test_selection_detection_skips_non_footer_lines() -> None:
    helper = load_helper()
    capture = (FIXTURES / "selection-with-status-after-footer.txt").read_text(encoding="utf-8")

    detected = helper.detect_prompt(capture)

    assert detected is not None
    assert detected[2].splitlines()[-1] == "Enter to select · ↑/↓ to navigate · Esc to cancel"


def test_write_ask_does_not_overwrite_an_existing_path(tmp_path: Path) -> None:
    helper = load_helper()
    existing = tmp_path / "ask-7.md"
    existing.write_text("original ask\n", encoding="utf-8")

    with pytest.raises(FileExistsError):
        helper.write_ask(existing, "worker-a", "ask_user_question", "new prompt", None)

    assert existing.read_text(encoding="utf-8") == "original ask\n"


def test_ask_capture_keeps_exactly_the_last_40_lines(tmp_path: Path) -> None:
    assert run_tick(tmp_path, "permission-tail-boundary.txt").returncode == 0

    contents = ask_files(tmp_path)[0].read_text(encoding="utf-8")
    capture = contents.split("```text\n", 1)[1].rsplit("\n```", 1)[0]
    assert len(capture.splitlines()) == 40, "ask capture tail window changed from 40 lines"
    assert "Bash command just outside the capture window" not in capture
    assert capture.splitlines()[0].strip() == "sleep 5"


def test_capture_failure_is_nonfatal_and_each_tick_can_continue(tmp_path: Path) -> None:
    failed = run_tick(tmp_path, "busy.txt", fail=True)
    assert failed.returncode == 0
    assert failed.stderr.count("pane capture failed") == 1

    following = run_tick(tmp_path, "busy.txt")
    assert following.returncode == 0
    calls = (tmp_path / "cmux-calls").read_text(encoding="utf-8").splitlines()
    assert sum(call.startswith("read-screen ") for call in calls) == 2
    assert ask_files(tmp_path) == []


# --- pane status and pane-episodes.log episodes -----------------------------

OWED_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
PANE_LINE = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\t(pane_blocked|pane_unknown|pane_clear)\t(workspace:\d+ [^\t]*)"
)


class SimulatedCrash(BaseException):
    pass


def episodes_path(tmp_path: Path) -> Path:
    return tmp_path / "scratch" / "pane-episodes.log"


def owed_log(tmp_path: Path) -> Path:
    return tmp_path / "scratch" / "owed.log"


def pane_records(tmp_path: Path) -> list[tuple[str, str]]:
    """(event, third field) of every complete pane record, read independently of the helper."""
    path = episodes_path(tmp_path)
    if not path.exists():
        return []
    records = []
    for raw in path.read_bytes().split(b"\n")[:-1]:
        match = PANE_LINE.fullmatch(raw.decode("utf-8", errors="replace"))
        if match is not None:
            records.append((match.group(1), match.group(2)))
    return records


def pane_events(tmp_path: Path) -> list[str]:
    return [event for event, _ in pane_records(tmp_path)]


def notifications(tmp_path: Path) -> list[str]:
    path = tmp_path / "notify-calls"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


# The helper reads its clock from WATCH_PANE_NOW, so a test moves time forward
# between polls instead of waiting or rewriting the helper's state files.
CLOCK_START = int(time.time())


@pytest.fixture(autouse=True)
def watch_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WATCH_PANE_NOW", str(CLOCK_START))


def clock_now() -> int:
    return int(os.environ["WATCH_PANE_NOW"])


def advance_clock(seconds: int = 180) -> None:
    """Move the helper's clock forward, as a real wait between polls would."""
    os.environ["WATCH_PANE_NOW"] = str(clock_now() + seconds)


def prompt_key(fixture: str) -> str:
    helper = load_helper()
    capture = (FIXTURES / fixture).read_text(encoding="utf-8")
    detected = helper.detect_prompt(helper.clean_capture(capture))
    assert detected is not None
    return hashlib.sha256(helper.normalized_prompt(detected[2]).encode()).hexdigest()[:16]


def stub_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fixture: str) -> None:
    monkeypatch.setenv("CMUX_CALLS", str(tmp_path / "cmux-calls"))
    monkeypatch.setenv("NOTIFY_CALLS", str(tmp_path / "notify-calls"))
    monkeypatch.setenv("PANE_CAPTURE", str(FIXTURES / fixture))
    monkeypatch.setenv("CAPTURE_FAIL", "0")


def in_process_tick(helper: ModuleType, tmp_path: Path) -> tuple[str, str]:
    return helper.tick(
        str(tmp_path / "cmux"),
        "workspace:42",
        tmp_path / "scratch",
        "worker-a",
        str(tmp_path / "notify"),
        "workspace:42",
    )


def crash_after_pane_write(patch: pytest.MonkeyPatch) -> None:
    real_write = os.write

    def write(descriptor: int, data: bytes) -> int:
        written = real_write(descriptor, data)
        if b"\tpane_" in data:
            raise SimulatedCrash
        return written

    patch.setattr(os, "write", write)


def short_pane_write(patch: pytest.MonkeyPatch, cut: int | None = None) -> None:
    real_write = os.write

    def write(descriptor: int, data: bytes) -> int:
        if b"\tpane_" in data:
            return real_write(descriptor, data[: len(data) // 2 if cut is None else cut])
        return real_write(descriptor, data)

    patch.setattr(os, "write", write)


def test_trust_dialog_is_reported_in_one_tick(tmp_path: Path) -> None:
    assert run_tick(tmp_path, "trust-dialog.txt").returncode == 0

    asks = ask_files(tmp_path)
    assert len(asks) == 1, "the trust dialog produced no ask"
    assert "Prompt class: trust_dialog" in asks[0].read_text(encoding="utf-8")
    assert notification_count(tmp_path) == 1
    records = pane_records(tmp_path)
    assert [event for event, _ in records] == ["pane_blocked"]
    assert records[0][1].startswith("workspace:42 trust_dialog ")


def test_live_trust_dialog_is_reported_in_one_tick(tmp_path: Path) -> None:
    status = tmp_path / "status"
    assert run_tick(tmp_path, "trust-dialog-live.txt", status=status).returncode == 0

    assert status.read_text(encoding="utf-8") == "blocked\ttrust_dialog\tworkspace:42\n", (
        "the live trust dialog was not reported as a trust prompt"
    )
    asks = ask_files(tmp_path)
    assert len(asks) == 1, "the live trust dialog produced no ask"
    assert "Prompt class: trust_dialog" in asks[0].read_text(encoding="utf-8")
    assert notification_count(tmp_path) == 1


def live_trust_lines() -> list[str]:
    return (FIXTURES / "trust-dialog-live.txt").read_text(encoding="utf-8").splitlines()


def test_live_trust_dialog_options_in_either_order_are_reported() -> None:
    helper = load_helper()
    lines = live_trust_lines()
    no_index = lines.index(" ❯ No, exit")
    lines[no_index : no_index + 2] = [" ❯ Yes, I trust this folder", "   No, exit"]

    detected = helper.detect_prompt(helper.clean_capture("\n".join(lines)))

    assert detected is not None and detected[0] == "trust_dialog", "swapped trust options read as no dialog"


@pytest.mark.parametrize(
    "options",
    [
        pytest.param(["   No, exit", "   Yes, I trust this folder"], id="no-cursor"),
        pytest.param([" ❯ No, exit", " ❯ Yes, I trust this folder"], id="two-cursors"),
        pytest.param([" ❯ No, exit", "   Yes, I trust this repo"], id="other-option"),
        pytest.param([" ❯ No, exit", "   Yes, I trust this folder", "   No, exit"], id="third-row"),
        pytest.param([" ❯ No, exit", "   No, exit"], id="duplicate-option"),
    ],
)
def test_an_unnumbered_trust_pair_that_does_not_parse_is_not_a_trust_dialog(options: list[str]) -> None:
    helper = load_helper()
    lines = live_trust_lines()
    no_index = lines.index(" ❯ No, exit")
    lines[no_index : no_index + 2] = options
    text = helper.clean_capture("\n".join(lines))

    assert helper.detect_prompt(text) is None
    assert helper.classify_capture(text)[:2] == ("unknown", "dialog_unparsed")


@pytest.mark.parametrize("fixture", ["git-guard-force-push.txt", "git-guard-push-main.txt"])
def test_git_guard_ask_is_reported_in_one_poll(tmp_path: Path, fixture: str) -> None:
    status = tmp_path / "status"
    assert run_tick(tmp_path, fixture, status=status).returncode == 0

    assert status.read_text(encoding="utf-8") == "blocked\tpermission_dialog\tworkspace:42\n", (
        f"the git-guard ask in {fixture} was not reported as a permission dialog"
    )
    asks = ask_files(tmp_path)
    assert len(asks) == 1, "a git-guard ask produced no ask"
    assert "Prompt class: permission_dialog" in asks[0].read_text(encoding="utf-8")
    assert notification_count(tmp_path) == 1
    records = pane_records(tmp_path)
    assert len(records) == 1
    assert re.fullmatch(
        r"workspace:42 permission_dialog [0-9a-f]{16} Do you want to proceed\?", records[0][1]
    ), records


@pytest.mark.parametrize(
    ("fixture", "question"),
    [
        ("bash-no-countdown.txt", "Do you want to proceed?"),
        ("file-edit.txt", "Do you want to make this edit to AGENTS.md?"),
    ],
)
def test_permission_dialog_without_countdown_is_reported(
    tmp_path: Path, fixture: str, question: str
) -> None:
    assert run_tick(tmp_path, fixture).returncode == 0

    asks = ask_files(tmp_path)
    assert len(asks) == 1, "a permission dialog without a countdown produced no ask"
    assert "Prompt class: permission_dialog" in asks[0].read_text(encoding="utf-8")
    assert notification_count(tmp_path) == 1
    records = pane_records(tmp_path)
    assert len(records) == 1
    assert re.fullmatch(
        rf"workspace:42 permission_dialog [0-9a-f]{{16}} {re.escape(question)}", records[0][1]
    ), records


def test_wrapped_permission_question_and_option_are_reported(tmp_path: Path) -> None:
    assert run_tick(tmp_path, "permission-wrapped.txt").returncode == 0

    asks = ask_files(tmp_path)
    assert len(asks) == 1, "a wrapped permission dialog produced no ask"
    assert "Prompt class: permission_dialog" in asks[0].read_text(encoding="utf-8")
    records = pane_records(tmp_path)
    assert records[0][1].endswith(
        " Do you want to make this edit to skills/orchestrate/references/director-notes.md?"
    ), records


@pytest.mark.parametrize(
    "fixture",
    [
        "quoted-dialog-no-cursor.txt",
        "quoted-dialog-one-option.txt",
        "quoted-question-and-footer.txt",
    ],
)
def test_incomplete_dialog_quote_is_clear(tmp_path: Path, fixture: str) -> None:
    assert run_tick(tmp_path, fixture).returncode == 0

    assert ask_files(tmp_path) == [], "an incomplete dialog quote produced an ask"
    assert notification_count(tmp_path) == 0
    assert pane_records(tmp_path) == []


@pytest.mark.parametrize(
    "fixture",
    ["requires-confirmation.txt", "long-requires-confirmation.txt", "quoted-question-line.txt"],
)
def test_prompt_words_without_a_dialog_are_clear(tmp_path: Path, fixture: str) -> None:
    assert run_tick(tmp_path, fixture).returncode == 0

    assert ask_files(tmp_path) == [], "quoted prompt words produced an ask"
    assert notification_count(tmp_path) == 0
    assert not episodes_path(tmp_path).exists()


def test_scrolled_back_complete_dialog_is_reported(tmp_path: Path) -> None:
    # Accepted false positive: a complete dialog shape is reported wherever it
    # sits in the capture, even after the seat moved on.
    assert run_tick(tmp_path, "scrolled-back-dialog.txt").returncode == 0

    asks = ask_files(tmp_path)
    assert len(asks) == 1, "a complete scrolled-back dialog produced no ask"
    assert "Prompt class: permission_dialog" in asks[0].read_text(encoding="utf-8")


@pytest.mark.parametrize("fixture", ["footer-without-options.txt", "two-cursors-at-bottom.txt"])
def test_bottom_footer_without_a_parsable_dialog_is_unknown(tmp_path: Path, fixture: str) -> None:
    assert run_tick(tmp_path, fixture).returncode == 0

    assert ask_files(tmp_path) == []
    records = pane_records(tmp_path)
    assert [event for event, _ in records] == ["pane_unknown"], "an unparsed bottom dialog was not recorded"
    assert records[0][1].startswith("workspace:42 dialog_unparsed - ")

    status = tmp_path / "status"
    assert run_tick(tmp_path, fixture, status=status).returncode == 0
    assert status.read_text(encoding="utf-8") == "unknown\tdialog_unparsed\tworkspace:42\n"


BACKGROUND_AGENTS_HINT = "ctrl+x ctrl+k twice to stop background agents"
PERMISSION_FOOTER_TEXT = "Esc to cancel · Tab to amend"


def background_agents_lines(layout: str) -> list[str]:
    """The hook-ask dialog drawn while a background agent runs, in one layout.

    `boxed` is the capture as drawn; `boxed-footer-edges` also puts the footer
    inside the box edges; `unboxed` drops the box so the footer is the last line.
    """
    lines = (FIXTURES / "hook-ask-bg-agents.txt").read_text(encoding="utf-8").splitlines()
    if layout == "boxed-footer-edges":
        index = permission_footer_index(lines)
        lines[index] = f"│{lines[index]}   │"
    elif layout == "unboxed":
        lines = [
            re.sub(r"^│ ?|\s*│\s*$", "", line)
            for line in lines
            if not re.fullmatch(r"\s*[╭╰].*", line)
        ]
    return lines


def permission_footer_index(lines: list[str]) -> int:
    return next(index for index, line in enumerate(lines) if PERMISSION_FOOTER_TEXT in line)


def with_permission_footer(lines: list[str], footer: str) -> str:
    lines = list(lines)
    index = permission_footer_index(lines)
    edge = lines[index].endswith("│")
    lines[index] = f"│{footer}   │" if edge else footer
    return "\n".join(lines)


LAYOUTS = ["boxed", "boxed-footer-edges", "unboxed"]


def test_hook_ask_with_the_background_agents_footer_is_reported_in_one_tick(tmp_path: Path) -> None:
    status = tmp_path / "status"
    assert run_tick(tmp_path, "hook-ask-bg-agents.txt", status=status).returncode == 0

    assert status.read_text(encoding="utf-8") == "blocked\tpermission_dialog\tworkspace:42\n", (
        "a permission dialog with the background-agents footer hint was not reported"
    )
    assert len(ask_files(tmp_path)) == 1
    records = pane_records(tmp_path)
    assert [event for event, _ in records] == ["pane_blocked"]
    assert re.fullmatch(
        r"workspace:42 permission_dialog [0-9a-f]{16} Do you want to proceed\?", records[0][1]
    ), records


@pytest.mark.parametrize("layout", LAYOUTS)
def test_background_agents_footer_reads_as_a_permission_dialog(layout: str) -> None:
    helper = load_helper()
    lines = background_agents_lines(layout)
    footer = lines[permission_footer_index(lines)]
    assert footer.rstrip(" │").endswith(f"{PERMISSION_FOOTER_TEXT} · {BACKGROUND_AGENTS_HINT}")

    state = helper.classify_capture(helper.clean_capture("\n".join(lines)))

    assert state[:2] == ("blocked", "permission_dialog"), f"{layout}: {state[:2]}"


@pytest.mark.parametrize("layout", LAYOUTS)
def test_plain_permission_footer_still_reads_as_a_permission_dialog(layout: str) -> None:
    helper = load_helper()
    text = with_permission_footer(background_agents_lines(layout), f" {PERMISSION_FOOTER_TEXT}")

    assert helper.classify_capture(helper.clean_capture(text))[:2] == ("blocked", "permission_dialog")


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize(
    "hints",
    [
        pytest.param(" · some new hint", id="unknown-hint"),
        pytest.param(f" · {BACKGROUND_AGENTS_HINT} · some new hint", id="two-hints"),
        pytest.param("·some new hint", id="tight-separator"),
    ],
)
def test_an_unknown_footer_hint_still_reads_as_a_permission_dialog(layout: str, hints: str) -> None:
    helper = load_helper()
    text = with_permission_footer(background_agents_lines(layout), f" {PERMISSION_FOOTER_TEXT}{hints}")

    assert helper.classify_capture(helper.clean_capture(text))[:2] == ("blocked", "permission_dialog")


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize(
    "line",
    [
        pytest.param(f" Note: {PERMISSION_FOOTER_TEXT} · {BACKGROUND_AGENTS_HINT}", id="text-before"),
        pytest.param(f" the user pressed {PERMISSION_FOOTER_TEXT} · then left", id="mid-sentence"),
        pytest.param(f" {PERMISSION_FOOTER_TEXT} and then some more words", id="text-after"),
    ],
)
def test_footer_words_inside_ordinary_output_are_not_a_dialog(layout: str, line: str) -> None:
    helper = load_helper()
    text = helper.clean_capture(with_permission_footer(background_agents_lines(layout), line))

    assert helper.detect_prompt(text) is None
    assert helper.classify_capture(text)[:2] == ("clear", "-")


@pytest.mark.parametrize(
    "footer",
    [
        pytest.param(f" {PERMISSION_FOOTER_TEXT} · {BACKGROUND_AGENTS_HINT}", id="permission"),
        pytest.param(" Enter to confirm · Esc to cancel · some new hint", id="trust"),
        pytest.param("Enter to select · ↑/↓ to navigate · Esc to cancel · some new hint", id="selection"),
    ],
)
def test_bottom_footer_with_a_hint_and_no_parsable_dialog_is_unknown(footer: str) -> None:
    helper = load_helper()
    lines = (FIXTURES / "footer-without-options.txt").read_text(encoding="utf-8").splitlines()
    lines[-1] = footer

    assert helper.classify_capture(helper.clean_capture("\n".join(lines)))[:2] == (
        "unknown",
        "dialog_unparsed",
    )


@pytest.mark.parametrize(
    ("fixture", "prompt_class"),
    [
        ("trust-dialog.txt", "trust_dialog"),
        ("trust-dialog-live.txt", "trust_dialog"),
        ("ask-user-question.txt", "ask_user_question"),
    ],
)
def test_trust_and_selection_footers_with_a_hint_are_reported(fixture: str, prompt_class: str) -> None:
    helper = load_helper()
    lines = (FIXTURES / fixture).read_text(encoding="utf-8").splitlines()
    lines[-1] = f"{lines[-1]} · some new hint"

    assert helper.classify_capture(helper.clean_capture("\n".join(lines)))[:2] == ("blocked", prompt_class)


@pytest.mark.parametrize("source", ["fail", "undecodable"])
def test_unreadable_capture_is_unknown_and_reported(tmp_path: Path, source: str) -> None:
    fixture = "busy.txt" if source == "fail" else "undecodable.bin"
    fail = source == "fail"

    first = run_tick(tmp_path, fixture, fail=fail)
    assert first.returncode == 0
    assert first.stderr.count("pane capture failed") == 1
    records = pane_records(tmp_path)
    assert [event for event, _ in records] == ["pane_unknown"], "an unreadable capture was not recorded"
    assert records[0][1].startswith("workspace:42 capture_failed - ")
    assert notification_count(tmp_path) == 0, "one unreadable scan already pinged"
    advance_clock()

    assert run_tick(tmp_path, fixture, fail=fail).returncode == 0
    assert pane_events(tmp_path) == ["pane_unknown"]
    pings = [line for line in notifications(tmp_path) if "pane cannot be read" in line]
    assert len(pings) == 1, "an unreadable pane was not pinged on its second scan"
    assert "(capture_failed) on workspace:42" in pings[0]

    status = tmp_path / "status"
    assert run_tick(tmp_path, fixture, fail=fail, status=status).returncode == 0
    assert status.read_text(encoding="utf-8") == "unknown\tcapture_failed\tworkspace:42\n"
    assert len([line for line in notifications(tmp_path) if "pane cannot be read" in line]) == 1
    # A cmux that cannot read the pane cannot list workspaces either, so the
    # lineage is an unknown episode of its own, pinged once.
    assert notification_count(tmp_path) == (2 if fail else 1)


def test_empty_capture_keeps_the_open_prompt(tmp_path: Path) -> None:
    for fixture in ("permission-3m41.txt", "blank.txt", "permission-3m41.txt"):
        assert run_tick(tmp_path, fixture).returncode == 0

    assert len(ask_files(tmp_path)) == 1, "an empty capture re-armed the open prompt"
    assert notification_count(tmp_path) == 1
    records = pane_records(tmp_path)
    assert [event for event, _ in records] == ["pane_blocked", "pane_unknown", "pane_blocked"]
    assert records[1][1] == "workspace:42 capture_empty -"


def test_pane_episodes_log_records_open_and_clear_once(tmp_path: Path) -> None:
    for fixture in ("permission-3m41.txt", "permission-3m41.txt", "busy.txt", "busy.txt"):
        assert run_tick(tmp_path, fixture).returncode == 0

    lines = (
        episodes_path(tmp_path).read_text(encoding="utf-8").splitlines()
        if episodes_path(tmp_path).exists()
        else []
    )
    fields = [line.split("\t") for line in lines]
    assert [row[1] for row in fields if len(row) == 3] == ["pane_blocked", "pane_clear"], (
        f"pane-episodes.log does not hold one open and one clear record: {lines}"
    )
    assert len(lines) == 2
    assert all(OWED_STAMP.fullmatch(row[0]) for row in fields)
    assert re.fullmatch(
        r"workspace:42 permission_auto_deny [0-9a-f]{16} Do you want to proceed\?", fields[0][2]
    )
    assert fields[1][2] == "workspace:42 permission_auto_deny -"
    assert all(len(row[2].encode("utf-8")) <= 200 for row in fields)


def test_owed_write_failure_leaves_the_pane_unknown_and_retries(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    episodes_path(tmp_path).write_bytes(b"")
    episodes_path(tmp_path).chmod(0o400)
    status = tmp_path / "status"

    failed = run_tick(tmp_path, "permission-3m41.txt", status=status)
    assert failed.returncode == 0
    assert status.read_text(encoding="utf-8") == "unknown\towed_write_failed\tworkspace:42\n"
    assert "owed log append failed for worker-a" in failed.stderr
    assert len(ask_files(tmp_path)) == 1
    assert notification_count(tmp_path) == 1

    episodes_path(tmp_path).chmod(0o600)
    assert run_tick(tmp_path, "permission-3m41.txt", status=status).returncode == 0
    assert status.read_text(encoding="utf-8") == "blocked\tpermission_auto_deny\tworkspace:42\n"
    assert pane_events(tmp_path) == ["pane_blocked"], "the failed append was not retried once"
    assert notification_count(tmp_path) == 1


DENIAL = b"2026-10-23T03:00:00Z\tpolicy\tgit push origin main\n"


@pytest.mark.parametrize("denials", ["absent", "one-denial"])
def test_blocked_scan_writes_pane_episodes_log_and_leaves_owed_log_alone(
    tmp_path: Path, denials: str
) -> None:
    (tmp_path / "scratch").mkdir()
    if denials == "one-denial":
        owed_log(tmp_path).write_bytes(DENIAL)

    assert run_tick(tmp_path, "permission-3m41.txt").returncode == 0

    assert pane_events(tmp_path) == ["pane_blocked"], "the blocked scan wrote no record to pane-episodes.log"
    if denials == "absent":
        assert not owed_log(tmp_path).exists(), "the blocked scan created owed.log"
    else:
        assert owed_log(tmp_path).read_bytes() == DENIAL, "the blocked scan changed owed.log"


@pytest.mark.parametrize("denials", ["absent", "one-denial"])
def test_owed_flush_neither_counts_nor_rotates_pane_episodes(tmp_path: Path, denials: str) -> None:
    (tmp_path / "scratch").mkdir()
    if denials == "one-denial":
        owed_log(tmp_path).write_bytes(DENIAL)
    assert run_tick(tmp_path, "permission-3m41.txt").returncode == 0

    flush_calls = tmp_path / "flush-notifier.argv"
    flush_notifier = tmp_path / "flush-notifier"
    flush_notifier.write_text(
        "#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" >>\"$FLUSH_CALLS\"\ncat >/dev/null\n",
        encoding="utf-8",
    )
    flush_notifier.chmod(0o755)
    env = os.environ.copy()
    env.update(OWED_FLUSH_NOTIFIER=str(flush_notifier), FLUSH_CALLS=str(flush_calls))
    flushed = subprocess.run(
        [str(ROOT / "launchd-kit" / "owed-flush.sh"), str(tmp_path / "scratch")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert flushed.returncode == 0, flushed.stderr

    calls = flush_calls.read_text(encoding="utf-8").splitlines() if flush_calls.exists() else []
    if denials == "absent":
        assert calls == [], f"the denial flusher counted pane records as denials: {calls}"
    else:
        assert calls[:1] == ["1 actions denied while unattended"], (
            f"the denial flusher did not count only the real denial: {calls}"
        )
    assert pane_events(tmp_path) == ["pane_blocked"], "the denial flusher moved the pane episode away"

    assert run_tick(tmp_path, "permission-3m41.txt").returncode == 0
    assert pane_events(tmp_path) == ["pane_blocked"], "the poll after the flush wrote a second pane_blocked"
    assert not owed_log(tmp_path).exists() or b"\tpane_" not in owed_log(tmp_path).read_bytes(), (
        "the poll after the flush wrote a second pane_blocked to owed.log"
    )
    assert len(ask_files(tmp_path)) == 1
    assert notification_count(tmp_path) == 1


def lineage(tmp_path: Path, *, ledger_fields: int = 12) -> Path:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-1",
        kind="ROLL",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/brief.md",
        ledger_fields=ledger_fields,
    )
    add_launch(
        lifecycle_root,
        label="roll-ed-2",
        kind="continuation",
        workspace="workspace:43",
        pid=4300,
        brief="/tmp/handoff-roll-ed-1.txt",
        ledger_fields=ledger_fields,
    )
    return lifecycle_root


@pytest.mark.parametrize("ledger_name", ["seat-lifecycle.tsv", "launch-ledger.tsv"])
def test_missing_lineage_ledger_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ledger_name: str,
) -> None:
    helper = load_helper()
    sleeps = []
    monkeypatch.setattr(helper.time, "sleep", sleeps.append)
    assert helper._read_lineage_tsv(tmp_path / ledger_name, minimum_fields=11) is None
    assert sleeps == []


@pytest.mark.parametrize("ledger_name", ["seat-lifecycle.tsv", "launch-ledger.tsv"])
@pytest.mark.parametrize("recover_after", [1, 4, None])
def test_torn_lineage_read_retries_before_reporting_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ledger_name: str, recover_after: int | None,
) -> None:
    lifecycle_root = lineage(tmp_path)
    ledger = lifecycle_root / ledger_name
    whole = ledger.read_bytes()
    ledger.write_bytes(whole.rstrip(b"\n"))
    helper = load_helper()
    monkeypatch.setattr(helper, "LINEAGE_READ_RETRY_DELAY", 0, raising=False)
    sleeps = []
    monkeypatch.setattr(helper.time, "sleep", sleeps.append)
    read_bytes = Path.read_bytes
    attempts = 0

    def read_then_complete(path: Path) -> bytes:
        nonlocal attempts
        data = read_bytes(path)
        if path == ledger:
            attempts += 1
            if attempts == recover_after:
                ledger.write_bytes(whole)
        return data

    monkeypatch.setattr(Path, "read_bytes", read_then_complete)
    cmux, notifier, scratch = make_tools(tmp_path)
    for workspace in ("workspace:42", "workspace:43"):
        set_capture(tmp_path, workspace, "busy.txt")
    monkeypatch.setenv("CMUX_CALLS", str(tmp_path / "cmux-calls"))
    monkeypatch.setenv("NOTIFY_CALLS", str(tmp_path / "notify-calls"))
    monkeypatch.setenv("PANE_CAPTURE_DIR", str(tmp_path / "captures"))
    # retire_started also reads lifecycle; isolate the lineage read sequence.
    monkeypatch.setattr(helper, "retire_started", lambda *_: False)
    status = helper.scan(
        str(cmux), "workspace:42", scratch, lifecycle_root, "roll-ed-1", str(notifier),
    )
    if recover_after is not None:
        assert status == ("clear", "-", "workspace:42"), "transient torn read reached scan status"
        assert all(record[0] != "pane_unknown" for record in episode_log(tmp_path).values())
        assert attempts == recover_after + 1
        assert sleeps == [0] * recover_after
    else:
        assert status == ("unknown", "lineage_unreadable", "workspace:42"), (
            "persistently torn read did not fail closed"
        )
        assert attempts == 5, "unreadable ledger did not exhaust exactly five attempts"
        assert sleeps == [0] * 4
        assert episode_log(tmp_path)["lineage"] == (
            "pane_unknown", "lineage_unreadable", "-", f"{ledger_name} unreadable",
        )


def test_lineage_blocked_pane_sets_the_scan_status(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-3m41.txt")
    status = tmp_path / "status"

    assert run_scan(tmp_path, lifecycle_root, status=status).returncode == 0

    assert status.read_text(encoding="utf-8") == "blocked\tpermission_auto_deny\tworkspace:43\n"
    records = pane_records(tmp_path)
    assert [event for event, _ in records] == ["pane_blocked"]
    assert records[0][1].startswith("workspace:43 permission_auto_deny ")


def test_lineage_unreadable_pane_sets_the_scan_status(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    set_capture(tmp_path, "workspace:42", "busy.txt")
    status = tmp_path / "status"

    assert run_scan(tmp_path, lifecycle_root, status=status).returncode == 0
    advance_clock()
    assert run_scan(tmp_path, lifecycle_root, status=status).returncode == 0

    assert status.read_text(encoding="utf-8") == "unknown\tcapture_failed\tworkspace:43\n"
    records = pane_records(tmp_path)
    assert [event for event, _ in records] == ["pane_unknown"]
    assert records[0][1].startswith("workspace:43 capture_failed - ")
    pings = [line for line in notifications(tmp_path) if "pane cannot be read" in line]
    assert len(pings) == 1, "an unreadable lineage pane was not pinged on its second scan"
    assert "on workspace:43" in pings[0]


@pytest.mark.parametrize("damage", ["missing", "unreadable", "undecodable", "truncated"])
@pytest.mark.parametrize("ledger_name", ["seat-lifecycle.tsv", "launch-ledger.tsv"])
def test_unread_lineage_ledger_makes_a_clear_scan_unknown(
    tmp_path: Path, ledger_name: str, damage: str
) -> None:
    lifecycle_root = lineage(tmp_path)
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-3m41.txt")
    ledger = lifecycle_root / ledger_name
    data = ledger.read_bytes()
    if damage == "missing":
        ledger.unlink()
    elif damage == "unreadable":
        ledger.chmod(0)
    elif damage == "undecodable":
        ledger.write_bytes(data + b"\xff\xfe\x00\x01garbage\n")
    else:
        ledger.write_bytes(data[: data.rfind(b"workspace:43")])
    status = tmp_path / "status"

    try:
        result = run_scan(tmp_path, lifecycle_root, status=status)
    finally:
        if ledger.exists():
            ledger.chmod(0o644)

    assert result.returncode == 0, result.stderr
    assert status.read_text(encoding="utf-8") == "unknown\tlineage_unreadable\tworkspace:42\n", (
        "a clear predecessor read as clear while its successor went unscanned"
    )
    assert ask_files(tmp_path) == [], "a workspace from an unread ledger was scanned"


def drop_launch_row(ledger: Path, workspace: str) -> None:
    """Remove the launch's whole row, as a read between the two ledger writes sees it."""
    lines = ledger.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if f"\t{workspace}\t" not in line]
    assert len(kept) == len(lines) - 1
    ledger.write_text("".join(kept), encoding="utf-8")


@pytest.mark.parametrize(
    "missing_from",
    [
        pytest.param("launch-ledger.tsv", id="lifecycle-only"),
        pytest.param("seat-lifecycle.tsv", id="ledger-only"),
    ],
)
def test_half_recorded_successor_launch_fails_discovery(tmp_path: Path, missing_from: str) -> None:
    lifecycle_root = lineage(tmp_path)
    drop_launch_row(lifecycle_root / missing_from, "workspace:43")

    assert load_helper().recorded_workspaces(lifecycle_root, "roll-ed-1") is None, (
        "a successor launch recorded in only one ledger was dropped from the lineage"
    )


def add_other_lineage(lifecycle_root: Path) -> None:
    add_launch(
        lifecycle_root,
        label="roll-zz-1",
        kind="ROLL",
        workspace="workspace:50",
        pid=5000,
        brief="/tmp/brief.md",
    )
    add_launch(
        lifecycle_root,
        label="roll-zz-2",
        kind="continuation",
        workspace="workspace:51",
        pid=5100,
        brief="/tmp/handoff-roll-zz-1.txt",
    )
    add_launch(
        lifecycle_root,
        label="roll-zz-3",
        kind="continuation",
        workspace="workspace:52",
        pid=5200,
        brief="/tmp/handoff-roll-zz-2.txt",
    )


def test_ledger_only_launch_outside_the_lineage_keeps_the_result(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    add_other_lineage(lifecycle_root)
    drop_launch_row(lifecycle_root / "seat-lifecycle.tsv", "workspace:52")

    assert load_helper().recorded_workspaces(lifecycle_root, "roll-ed-1") == [
        "workspace:42",
        "workspace:43",
    ], "another lineage's ledger-only launch changed this lineage's discovery"


def test_lifecycle_only_launch_titled_in_another_lineage_fails_discovery(tmp_path: Path) -> None:
    # A title does not place a launch: a continuation may carry any label.
    lifecycle_root = lineage(tmp_path)
    add_other_lineage(lifecycle_root)
    drop_launch_row(lifecycle_root / "launch-ledger.tsv", "workspace:51")

    assert load_helper().recorded_workspaces(lifecycle_root, "roll-ed-1") is None, (
        "a lifecycle-only launch was placed outside the lineage by its title"
    )


@pytest.mark.parametrize(
    "brief",
    [
        pytest.param("/tmp/director-handoff.md", id="director-handoff"),
        pytest.param("/tmp/handoff-roll-ed-2.md", id="unparseable-basename"),
    ],
)
def test_ledger_only_launch_with_an_unreadable_parent_fails_discovery(
    tmp_path: Path, brief: str
) -> None:
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root,
        label="roll-ed-3",
        kind="continuation",
        workspace="workspace:44",
        pid=4400,
        brief=brief,
    )
    drop_launch_row(lifecycle_root / "seat-lifecycle.tsv", "workspace:44")
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "busy.txt")
    status = tmp_path / "status"

    result = run_scan(tmp_path, lifecycle_root, status=status)

    assert result.returncode == 0, result.stderr
    assert status.read_text(encoding="utf-8") == "unknown\tlineage_unreadable\tworkspace:42\n", (
        "a ledger-only launch whose parent cannot be read was skipped and the scan read clear"
    )


def test_ledger_only_launch_with_a_parent_outside_the_lineage_lets_the_scan_clear(
    tmp_path: Path,
) -> None:
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root,
        label="roll-zz-2",
        kind="continuation",
        workspace="workspace:50",
        pid=5000,
        brief="/tmp/handoff-roll-zz-1.txt",
    )
    drop_launch_row(lifecycle_root / "seat-lifecycle.tsv", "workspace:50")
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "busy.txt")
    status = tmp_path / "status"

    result = run_scan(tmp_path, lifecycle_root, status=status)

    assert result.returncode == 0, result.stderr
    assert status.read_text(encoding="utf-8") == "clear\t-\tworkspace:42\n", (
        "a ledger-only launch from another lineage stopped this lineage's scan clearing"
    )


# --- the lineage grammar: every launch is placed, or the lineage is unknown ---

BASE_LINEAGE = ["workspace:42", "workspace:43"]
LINEAGE_UNREADABLE = "unknown\tlineage_unreadable\tworkspace:42\n"
SCAN_CLEAR = "clear\t-\tworkspace:42\n"
EPISODE_LINE = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\t(pane_blocked|pane_unknown|pane_clear)\t"
    r"(\S+) (\S+) (\S+)(?: ([^\t]*))?"
)
LINEAGE_PING = "lineage scan is incomplete"
WATCHER_PING = "watcher cannot read its own pane status"


def recorded(lifecycle_root: Path) -> list[str] | None:
    return load_helper().recorded_workspaces(lifecycle_root, "roll-ed-1")


def scan_status(tmp_path: Path, lifecycle_root: Path) -> str:
    """One scan from workspace:42 with clear panes unless set otherwise; its status line."""
    for number in ("42", "43"):
        if not (tmp_path / "captures" / f"{number}.txt").exists():
            set_capture(tmp_path, f"workspace:{number}", "busy.txt")
    status = tmp_path / "status"
    result = run_scan(tmp_path, lifecycle_root, status=status)
    assert result.returncode == 0, result.stderr
    return status.read_text(encoding="utf-8")


def episode_log(tmp_path: Path) -> dict[str, tuple[str, str, str, str]]:
    """The last (event, reason, prompt key, detail) per key, read independently of the helper."""
    path = episodes_path(tmp_path)
    last: dict[str, tuple[str, str, str, str]] = {}
    if not path.exists():
        return last
    for raw in path.read_bytes().split(b"\n")[:-1]:
        match = EPISODE_LINE.fullmatch(raw.decode("utf-8", errors="replace"))
        if match is not None:
            last[match.group(2)] = (match.group(1), match.group(3), match.group(4), match.group(5) or "")
    return last


def episode_lines(tmp_path: Path, key: str) -> list[str]:
    path = episodes_path(tmp_path)
    if not path.exists():
        return []
    return [
        line
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.split("\t")[2:3] and line.split("\t")[2].startswith(f"{key} ")
    ]


@pytest.mark.parametrize("fields", [11, 12])
def test_a_launch_ledger_the_launcher_accepts_is_read_in_full(tmp_path: Path, fields: int) -> None:
    assert recorded(lineage(tmp_path, ledger_fields=fields)) == BASE_LINEAGE, (
        f"a valid {fields}-field launch ledger was not read"
    )


@pytest.mark.parametrize(
    ("ledger_name", "fields"),
    [
        pytest.param("launch-ledger.tsv", 10, id="ledger-10-fields"),
        pytest.param("seat-lifecycle.tsv", 12, id="lifecycle-12-fields"),
    ],
)
def test_a_row_below_the_ledger_floor_fails_discovery(
    tmp_path: Path, ledger_name: str, fields: int
) -> None:
    lifecycle_root = lineage(tmp_path)
    path = lifecycle_root / ledger_name
    rows = path.read_text(encoding="utf-8").splitlines()
    rows[1] = "\t".join(rows[1].split("\t")[:fields])
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    assert recorded(lifecycle_root) is None, f"a {fields}-field row in {ledger_name} was read as complete"


@pytest.mark.parametrize("ledger_name", ["launch-ledger.tsv", "seat-lifecycle.tsv"])
def test_a_ledger_whose_last_line_is_unterminated_fails_discovery(
    tmp_path: Path, ledger_name: str
) -> None:
    lifecycle_root = lineage(tmp_path)
    path = lifecycle_root / ledger_name
    path.write_bytes(path.read_bytes().rstrip(b"\n"))

    assert recorded(lifecycle_root) is None, f"{ledger_name} without its last newline was read as complete"
    assert scan_status(tmp_path, lifecycle_root) == LINEAGE_UNREADABLE


def test_empty_ledgers_are_a_complete_empty_lineage(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    lifecycle_root.mkdir()
    for name in ("seat-lifecycle.tsv", "launch-ledger.tsv"):
        (lifecycle_root / name).write_bytes(b"")

    assert recorded(lifecycle_root) == []
    assert scan_status(tmp_path, lifecycle_root) == SCAN_CLEAR


def test_blank_lines_in_a_ledger_are_not_rows(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    path = lifecycle_root / "launch-ledger.tsv"
    path.write_text(path.read_text(encoding="utf-8").replace("\n", "\n\n", 1), encoding="utf-8")

    assert recorded(lifecycle_root) == BASE_LINEAGE


def test_the_handoff_successor_is_in_the_lineage(tmp_path: Path) -> None:
    assert recorded(lineage(tmp_path)) == BASE_LINEAGE


@pytest.mark.parametrize(("label", "kind"), [("roll-ed-3", "continuation"), ("close-ed", "CLOSE")])
def test_a_lifecycle_only_launch_named_in_the_lineage_fails_discovery(
    tmp_path: Path, label: str, kind: str
) -> None:
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root, label=label, kind=kind, workspace="workspace:44", pid=4400,
        brief="/tmp/x.md", ledger=False,
    )

    assert recorded(lifecycle_root) is None, f"lifecycle-only {label} was dropped from the lineage"


def add_half_custom_launch(lifecycle_root: Path) -> None:
    add_launch(
        lifecycle_root, label="eo-night-b", kind="continuation", workspace="workspace:44",
        pid=4400, brief="/tmp/x.md", ledger=False,
    )


def test_a_lifecycle_only_launch_acknowledged_by_a_member_fails_discovery(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    add_half_custom_launch(lifecycle_root)
    add_ack(lifecycle_root, "roll-ed-2", "eo-night-b")

    assert recorded(lifecycle_root) is None, "an acknowledged successor in one ledger was dropped"
    assert scan_status(tmp_path, lifecycle_root) == LINEAGE_UNREADABLE


def test_a_lifecycle_only_custom_continuation_of_a_member_reads_unknown(tmp_path: Path) -> None:
    # eo-night-b continues roll-ed-2; its ledger row, the only record of that, is missing.
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root, label="eo-night-b", kind="continuation", workspace="workspace:44",
        pid=4400, brief="/tmp/handoff-roll-ed-2.txt",
    )
    drop_launch_row(lifecycle_root / "launch-ledger.tsv", "workspace:44")

    assert recorded(lifecycle_root) is None, "a lifecycle-only custom continuation was dropped"
    assert scan_status(tmp_path, lifecycle_root) == LINEAGE_UNREADABLE, (
        "a lineage missing a custom continuation's ledger row read clear"
    )


def test_a_lifecycle_only_launch_acknowledged_from_outside_fails_discovery(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root, label="roll-zz-1", kind="ROLL", workspace="workspace:50", pid=5000,
        brief="/tmp/brief.md",
    )
    add_half_custom_launch(lifecycle_root)
    add_ack(lifecycle_root, "roll-zz-1", "eo-night-b")

    assert recorded(lifecycle_root) is None, "another lineage's ack placed a lifecycle-only launch"


def test_a_lifecycle_only_predecessor_of_a_member_fails_discovery(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    add_half_custom_launch(lifecycle_root)
    add_ack(lifecycle_root, "eo-night-b", "roll-ed-2")

    assert recorded(lifecycle_root) is None, "an ack to a member placed a lifecycle-only launch"


@pytest.mark.parametrize("terminal", ["launch_refused", "transcript_missing", "watch_unarmed"])
def test_a_dead_successor_launch_is_not_scanned(tmp_path: Path, terminal: str) -> None:
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root, label="roll-ed-3", kind="continuation", workspace="workspace:44",
        pid=4400, brief="/tmp/handoff-roll-ed-2.txt",
    )
    add_launch(
        lifecycle_root, label="roll-ed-3", kind="continuation", workspace="workspace:44",
        pid=4400, brief="/tmp/handoff-roll-ed-2.txt", status=terminal, lifecycle=False,
    )

    assert recorded(lifecycle_root) == BASE_LINEAGE, f"a {terminal} launch was kept in the lineage"
    # workspace:44 has no capture: scanning it would make the scan unknown.
    assert scan_status(tmp_path, lifecycle_root) == SCAN_CLEAR


def test_a_live_but_unwatched_successor_stays_in_the_lineage(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root, label="roll-ed-2", kind="continuation", workspace="workspace:43",
        pid=4300, brief="/tmp/handoff-roll-ed-1.txt", status="watch_unarmed_unverified",
        lifecycle=False,
    )

    assert recorded(lifecycle_root) == BASE_LINEAGE, "a live seat left the lineage when its watch failed"


def test_the_last_ledger_status_of_a_launch_decides(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root, label="roll-ed-2", kind="continuation", workspace="workspace:43",
        pid=4300, brief="/tmp/handoff-roll-ed-1.txt", status="launch_refused", lifecycle=False,
    )

    assert recorded(lifecycle_root) == ["workspace:42"], "an earlier ledger status outranked the last"


@pytest.mark.parametrize(
    "parent",
    [
        pytest.param("roll-ed-2", id="parent-a-member"),
        pytest.param("roll-ed-5", id="parent-named-in-the-lineage"),
    ],
)
def test_a_ledger_only_launch_whose_parent_may_be_in_the_lineage_fails_discovery(
    tmp_path: Path, parent: str
) -> None:
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root, label="roll-ed-3", kind="continuation", workspace="workspace:44",
        pid=4400, brief=f"/tmp/handoff-{parent}.txt", lifecycle=False,
    )

    assert recorded(lifecycle_root) is None, f"a ledger-only launch with parent {parent} was dropped"


def add_custom_successor(lifecycle_root: Path) -> None:
    add_launch(
        lifecycle_root, label="eo-night-b", kind="continuation", workspace="workspace:44",
        pid=4400, brief="/tmp/x.md",
    )
    add_ack(lifecycle_root, "roll-ed-2", "eo-night-b")


def test_a_ledger_only_launch_whose_parent_joined_by_ack_fails_discovery(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    add_custom_successor(lifecycle_root)
    add_launch(
        lifecycle_root, label="eo-night-c", kind="continuation", workspace="workspace:45",
        pid=4500, brief="/tmp/handoff-eo-night-b.txt", lifecycle=False,
    )
    set_capture(tmp_path, "workspace:44", "busy.txt")

    assert recorded(lifecycle_root) is None, "a ledger-only successor of an acked member was dropped"
    assert scan_status(tmp_path, lifecycle_root) == LINEAGE_UNREADABLE


@pytest.mark.parametrize(
    ("kind", "brief"), [("ROLL", "/tmp/brief.md"), ("CHART", "/tmp/director-handoff.md")]
)
def test_a_ledger_only_launch_of_a_kind_the_lineage_never_admits_is_placed(
    tmp_path: Path, kind: str, brief: str
) -> None:
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root, label="roll-zz-1", kind=kind, workspace="workspace:50", pid=5000,
        brief=brief, lifecycle=False,
    )

    assert recorded(lifecycle_root) == BASE_LINEAGE, f"a ledger-only {kind} launch held the lineage"
    assert scan_status(tmp_path, lifecycle_root) == SCAN_CLEAR


def test_a_ledger_only_close_launch_without_a_parent_fails_discovery(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root, label="close-ed", kind="CLOSE", workspace="workspace:44", pid=4400,
        brief="/tmp/brief.md", lifecycle=False,
    )

    assert recorded(lifecycle_root) is None, "a ledger-only CLOSE with no parent was dropped"


def test_a_dead_ledger_only_launch_is_placed(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    for status in ("launched", "launch_refused"):
        add_launch(
            lifecycle_root, label="roll-ed-3", kind="continuation", workspace="workspace:44",
            pid=4400, brief="/tmp/handoff-roll-ed-1.txt", status=status, lifecycle=False,
        )

    assert recorded(lifecycle_root) == BASE_LINEAGE, "a refused ledger-only launch held the lineage"


@pytest.mark.parametrize(
    ("workspace", "pid", "brief", "status"),
    [
        pytest.param("workspace:60", "-", "/tmp/director-handoff.md", "not_ready", id="not-ready"),
        pytest.param(
            "-", "-", "/tmp/handoff-roll-ed-1.txt", "new_workspace_failed", id="new-workspace-failed"
        ),
        pytest.param(
            "-", "4600", "/tmp/handoff-roll-ed-1.txt", "new_workspace_failed", id="no-workspace-with-pid"
        ),
        pytest.param(
            "workspace:60", "-", "/tmp/handoff-roll-ed-1.txt", "launched", id="launched-without-pid"
        ),
    ],
)
def test_a_pre_launch_ledger_row_is_never_a_launch(
    tmp_path: Path, workspace: str, pid: str, brief: str, status: str
) -> None:
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root, label="roll-ed-3", kind="continuation", workspace=workspace, pid=pid,
        brief=brief, status=status, lifecycle=False,
    )

    assert recorded(lifecycle_root) == BASE_LINEAGE, f"a pre-launch {status} row held the lineage"
    assert scan_status(tmp_path, lifecycle_root) == SCAN_CLEAR


def test_an_acknowledged_successor_with_a_custom_label_is_in_the_lineage(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    add_custom_successor(lifecycle_root)

    assert recorded(lifecycle_root) == [*BASE_LINEAGE, "workspace:44"]


def test_a_successor_of_a_custom_label_member_is_in_the_lineage(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    add_custom_successor(lifecycle_root)
    add_launch(
        lifecycle_root, label="eo-night-c", kind="continuation", workspace="workspace:45",
        pid=4500, brief="/tmp/handoff-eo-night-b.txt",
    )

    assert recorded(lifecycle_root) == [*BASE_LINEAGE, "workspace:44", "workspace:45"]


def test_the_lineage_is_found_when_the_watched_label_has_no_launch_row(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root, label="roll-ed-2", kind="continuation", workspace="workspace:43",
        pid=4300, brief="/tmp/handoff-roll-ed-1.txt",
    )
    set_capture(tmp_path, "workspace:43", "permission-3m41.txt")

    assert recorded(lifecycle_root) == ["workspace:43"], "a hand-launched seat's successor was not found"
    assert scan_status(tmp_path, lifecycle_root) == "blocked\tpermission_auto_deny\tworkspace:43\n"
    assert len(ask_files(tmp_path)) == 1
    assert notification_count(tmp_path) == 1


def test_an_unrelated_root_is_an_empty_lineage_for_a_label_with_no_launch_row(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root, label="roll-zz-1", kind="ROLL", workspace="workspace:50", pid=5000,
        brief="/tmp/brief.md",
    )

    assert recorded(lifecycle_root) == []
    assert scan_status(tmp_path, lifecycle_root) == SCAN_CLEAR


def test_an_acknowledged_predecessor_is_not_in_the_lineage(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    add_launch(
        lifecycle_root, label="roll-ed-0", kind="ROLL", workspace="workspace:41", pid=4100,
        brief="/tmp/brief.md",
    )
    add_ack(lifecycle_root, "roll-ed-0", "roll-ed-1")

    assert recorded(lifecycle_root) == BASE_LINEAGE, "the watched seat's predecessor was scanned"


def test_an_ack_without_a_successor_admits_nothing(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    # A forged launch labelled `-` would be admitted only if `-` named a successor.
    add_launch(
        lifecycle_root, label="-", kind="continuation", workspace="workspace:44", pid=4400,
        brief="/tmp/x.md",
    )
    add_ack(lifecycle_root, "roll-ed-2", "-")

    assert recorded(lifecycle_root) == BASE_LINEAGE, "an ack with no successor admitted a launch"


def test_the_lineage_keeps_lifecycle_order(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root, label="roll-ed-2", kind="continuation", workspace="workspace:43",
        pid=4300, brief="/tmp/handoff-roll-ed-1.txt",
    )
    add_launch(
        lifecycle_root, label="roll-ed-1", kind="ROLL", workspace="workspace:42", pid=4200,
        brief="/tmp/brief.md",
    )

    assert recorded(lifecycle_root) == ["workspace:43", "workspace:42"]


# --- the title path: a workspace list that cannot be read is not an empty one ---


def title_scan(
    tmp_path: Path, listing: bytes, *, list_exit: int = 0, cmux: str | None = None
) -> subprocess.CompletedProcess[str]:
    """A scan with no lifecycle root, against a cmux whose `workspace list` prints `listing`."""
    _, notifier, scratch = make_tools(tmp_path)
    if cmux is None:
        stub = tmp_path / "cmux-title"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            "printf '%s\\n' \"$*\" >>\"$CMUX_CALLS\"\n"
            "if [ \"${1-} ${2-}\" = 'workspace list' ]; then cat \"$WORKSPACE_LIST\"; exit \"$LIST_EXIT\"; fi\n"
            "workspace=''\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = --workspace ]; then workspace=\"$2\"; break; fi\n"
            "  shift\n"
            "done\n"
            "cat \"$PANE_CAPTURE_DIR/${workspace#workspace:}.txt\"\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        cmux = str(stub)
    (tmp_path / "workspace-list").write_bytes(listing)
    env = os.environ.copy()
    env.update(
        CMUX_CALLS=str(tmp_path / "cmux-calls"),
        NOTIFY_CALLS=str(tmp_path / "notify-calls"),
        PANE_CAPTURE_DIR=str(tmp_path / "captures"),
        WORKSPACE_LIST=str(tmp_path / "workspace-list"),
        LIST_EXIT=str(list_exit),
        WATCH_PANE_HOST_STATE_DIR=str(tmp_path / "host-state"),
    )
    return subprocess.run(
        [
            "python3", str(HELPER), "--cmux", cmux, "--workspace", "workspace:42",
            "--scratch", str(scratch), "--label", "roll-ed-1", "--notifier", str(notifier),
            "--status-file", str(tmp_path / "status"),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def cmux_calls(tmp_path: Path) -> str:
    path = tmp_path / "cmux-calls"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_a_failed_workspace_list_is_not_an_empty_lineage(tmp_path: Path) -> None:
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-3m41.txt")

    result = title_scan(
        tmp_path, b"workspace:42 roll-ed-1\nworkspace:43 roll-ed-2\n", list_exit=1
    )

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "status").read_text(encoding="utf-8") == (
        "unknown\tworkspace_list_failed\tworkspace:42\n"
    ), "a failed workspace list read as a complete lineage"
    assert "read-screen --workspace workspace:43" not in cmux_calls(tmp_path)


def test_a_cmux_that_cannot_run_records_the_lineage_unknown(tmp_path: Path) -> None:
    result = title_scan(tmp_path, b"", cmux=str(tmp_path / "nonexistent"))

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "status").read_text(encoding="utf-8").split("\t")[0] == "unknown"
    assert episode_log(tmp_path)["lineage"][:3] == ("pane_unknown", "workspace_list_failed", "-")


def test_an_undecodable_workspace_list_is_unknown(tmp_path: Path) -> None:
    set_capture(tmp_path, "workspace:42", "busy.txt")

    result = title_scan(tmp_path, b"workspace:42 roll-ed-1\nworkspace:43 \xff\xfe\n")

    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr
    assert (tmp_path / "status").read_text(encoding="utf-8") == (
        "unknown\tworkspace_list_failed\tworkspace:42\n"
    )


@pytest.mark.parametrize(
    "row",
    [
        b"workspace:43",
        b"workspace-43 roll-ed-2",
        b"roll-ed-2 workspace:43",
        # A marker-only row is not blank, so it must parse, and it cannot.
        b"*",
        b"* ",
        b"**",
        b"  *  ",
        # A marked id with no title.
        b"* workspace:43",
    ],
)
def test_a_malformed_workspace_list_row_is_unknown(tmp_path: Path, row: bytes) -> None:
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-3m41.txt")

    result = title_scan(tmp_path, b"workspace:42 roll-ed-1\n" + row + b"\n\n")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "status").read_text(encoding="utf-8") == (
        "unknown\tworkspace_list_failed\tworkspace:42\n"
    ), "a listing with a row that cannot be parsed read as a complete lineage"
    assert episode_log(tmp_path)["lineage"][:3] == ("pane_unknown", "workspace_list_failed", "-")
    assert "read-screen --workspace workspace:43" not in cmux_calls(tmp_path)


def test_the_title_path_scans_only_lineage_titles(tmp_path: Path) -> None:
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-3m41.txt")
    set_capture(tmp_path, "workspace:50", "busy.txt")

    result = title_scan(
        tmp_path,
        b"workspace:42 roll-ed-1\nworkspace:43 roll-ed-2\nworkspace:50 roll-zz-1\n",
    )

    assert result.returncode == 0, result.stderr
    assert len(ask_files(tmp_path)) == 1
    assert (tmp_path / "status").read_text(encoding="utf-8") == (
        "blocked\tpermission_auto_deny\tworkspace:43\n"
    )
    assert "read-screen --workspace workspace:50" not in cmux_calls(tmp_path), "another lineage was scanned"


def test_a_listing_without_lineage_titles_is_a_complete_empty_lineage(tmp_path: Path) -> None:
    set_capture(tmp_path, "workspace:42", "busy.txt")

    result = title_scan(tmp_path, b"workspace:50 roll-zz-1\n")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "status").read_text(encoding="utf-8") == SCAN_CLEAR
    assert "lineage" not in episode_log(tmp_path)


UNKNOWN_LIST = "unknown\tworkspace_list_failed\tworkspace:42\n"


def assert_title_scan_finds_43(tmp_path: Path, listing: bytes) -> None:
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-3m41.txt")

    result = title_scan(tmp_path, listing)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "status").read_text(encoding="utf-8") == (
        "blocked\tpermission_auto_deny\tworkspace:43\n"
    ), "a listing row naming a lineage workspace was not scanned"
    assert len(ask_files(tmp_path)) == 1
    assert "read-screen --workspace workspace:43" in cmux_calls(tmp_path)


def test_a_marked_workspace_list_row_is_scanned(tmp_path: Path) -> None:
    assert_title_scan_finds_43(tmp_path, b"workspace:42 roll-ed-1\n* workspace:43 roll-ed-2\n")


def test_a_row_with_an_attached_marker_is_scanned(tmp_path: Path) -> None:
    assert_title_scan_finds_43(tmp_path, b"workspace:42 roll-ed-1\n*workspace:43 roll-ed-2\n")


@pytest.mark.parametrize(
    "listing",
    [
        b"* workspace:42  roll-ed-1  [selected]\n"
        b"  workspace:43  roll-ed-2\n"
        b"  workspace:50  [1000050040] Claude Code\n",
        # The active row is a lineage peer, so its title is not the last field.
        b"  workspace:42  roll-ed-1\n"
        b"* workspace:43  roll-ed-2  [selected]\n"
        b"  workspace:50  [1000050040] Claude Code\n",
    ],
)
def test_the_live_workspace_list_shape_is_read_in_full(tmp_path: Path, listing: bytes) -> None:
    set_capture(tmp_path, "workspace:50", "busy.txt")

    assert_title_scan_finds_43(tmp_path, listing)
    assert "read-screen --workspace workspace:50" not in cmux_calls(tmp_path), "another lineage was scanned"


def test_blank_workspace_list_rows_are_ignored(tmp_path: Path) -> None:
    assert_title_scan_finds_43(
        tmp_path, b"workspace:42 roll-ed-1\n\n   \n\t\nworkspace:43 roll-ed-2\n\n"
    )


def test_a_marked_row_with_its_fields_swapped_is_unknown(tmp_path: Path) -> None:
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-3m41.txt")

    result = title_scan(tmp_path, b"workspace:42 roll-ed-1\n* roll-ed-2 workspace:43\n")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "status").read_text(encoding="utf-8") == UNKNOWN_LIST, (
        "a row whose id is not its first field read as a complete lineage"
    )
    assert episode_log(tmp_path)["lineage"][:3] == ("pane_unknown", "workspace_list_failed", "-")
    assert "read-screen --workspace workspace:43" not in cmux_calls(tmp_path)


@pytest.mark.parametrize("listing", [b"", b"\n\n"])
def test_an_empty_workspace_list_is_a_complete_empty_lineage(tmp_path: Path, listing: bytes) -> None:
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-3m41.txt")

    result = title_scan(tmp_path, listing)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "status").read_text(encoding="utf-8") == SCAN_CLEAR, (
        "a listing with no rows read as unknown"
    )
    assert "lineage" not in episode_log(tmp_path)


def test_a_marker_only_row_is_pinged_once_on_its_second_scan(tmp_path: Path) -> None:
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-3m41.txt")
    listing = b"workspace:42 roll-ed-1\n*\n"

    assert title_scan(tmp_path, listing).returncode == 0
    assert lineage_pings(tmp_path) == [], "one incomplete scan already pinged"
    advance_clock()
    assert title_scan(tmp_path, listing).returncode == 0
    assert len(lineage_pings(tmp_path)) == 1, "an incomplete listing was not pinged on its second scan"
    assert notification_count(tmp_path) == 1
    assert len(episode_lines(tmp_path, "lineage")) == 1


# --- the lineage key: an unread lineage is an episode of its own ------------


def unread_lineage(tmp_path: Path) -> Path:
    lifecycle_root = lineage(tmp_path)
    (lifecycle_root / "launch-ledger.tsv").unlink()
    return lifecycle_root


def lineage_pings(tmp_path: Path) -> list[str]:
    return [line for line in notifications(tmp_path) if LINEAGE_PING in line]


def test_an_unread_lineage_is_recorded_under_its_own_key(tmp_path: Path) -> None:
    lifecycle_root = unread_lineage(tmp_path)

    assert scan_status(tmp_path, lifecycle_root) == LINEAGE_UNREADABLE
    record = episode_log(tmp_path).get("lineage")
    assert record is not None and record[:3] == ("pane_unknown", "lineage_unreadable", "-"), (
        "an unread lineage left no record in pane-episodes.log"
    )
    assert "launch-ledger.tsv" in record[3], "the record does not name the unread ledger"
    assert notification_count(tmp_path) == 0, "one unread scan already pinged"


def test_an_unread_lineage_is_pinged_once_on_its_second_scan(tmp_path: Path) -> None:
    lifecycle_root = unread_lineage(tmp_path)

    scan_status(tmp_path, lifecycle_root)
    advance_clock()
    scan_status(tmp_path, lifecycle_root)
    assert len(lineage_pings(tmp_path)) == 1, "an unread lineage was not pinged on its second scan"
    assert notification_count(tmp_path) == 1
    scan_status(tmp_path, lifecycle_root)
    assert notification_count(tmp_path) == 1, "an unread lineage was pinged again"
    assert len(episode_lines(tmp_path, "lineage")) == 1


def test_a_lineage_read_again_records_its_clear(tmp_path: Path) -> None:
    lifecycle_root = lineage(tmp_path)
    ledger = lifecycle_root / "launch-ledger.tsv"
    saved = ledger.read_bytes()
    ledger.unlink()
    for _ in range(3):
        scan_status(tmp_path, lifecycle_root)
    ledger.write_bytes(saved)

    assert scan_status(tmp_path, lifecycle_root) == SCAN_CLEAR
    assert episode_log(tmp_path)["lineage"][:3] == ("pane_clear", "lineage_unreadable", "-"), (
        "the lineage episode was never closed"
    )


def test_a_blocked_pane_and_an_unread_lineage_are_both_recorded(tmp_path: Path) -> None:
    lifecycle_root = unread_lineage(tmp_path)
    set_capture(tmp_path, "workspace:42", "permission-3m41.txt")

    assert scan_status(tmp_path, lifecycle_root) == "blocked\tpermission_auto_deny\tworkspace:42\n"
    log = episode_log(tmp_path)
    assert log.get("lineage", ("",))[0] == "pane_unknown", "a blocked pane hid the unread lineage"
    assert log["workspace:42"][0] == "pane_blocked"


def test_the_lineage_episode_leaves_the_watched_pane_record_alone(tmp_path: Path) -> None:
    lifecycle_root = unread_lineage(tmp_path)
    for _ in range(3):
        scan_status(tmp_path, lifecycle_root)

    assert "workspace:42" not in episode_log(tmp_path), "the lineage episode was keyed by the watched pane"


def test_a_pane_and_the_lineage_are_pinged_once_each(tmp_path: Path) -> None:
    lifecycle_root = unread_lineage(tmp_path)
    (tmp_path / "captures").mkdir()  # workspace:42 has no capture: capture_failed
    status = tmp_path / "status"

    for _ in range(2):
        advance_clock()
        assert run_scan(tmp_path, lifecycle_root, status=status).returncode == 0
    assert status.read_text(encoding="utf-8") == "unknown\tcapture_failed\tworkspace:42\n"
    assert notification_count(tmp_path) == 2, "the pane and the lineage were not pinged once each"
    assert len(lineage_pings(tmp_path)) == 1
    assert run_scan(tmp_path, lifecycle_root, status=status).returncode == 0
    assert notification_count(tmp_path) == 2


def lane_ask_root(tmp_path: Path, *, ledgers: bool) -> Path:
    """A launch root with one lane-scratch ask and no launches; its ledgers empty or absent."""
    lifecycle_root = tmp_path / "launch"
    (lifecycle_root / "lanes-r").mkdir(parents=True)
    (lifecycle_root / "lanes-r" / "ask-1.md").write_text("need a decision\n", encoding="utf-8")
    if ledgers:
        for name in ("seat-lifecycle.tsv", "launch-ledger.tsv"):
            (lifecycle_root / name).write_bytes(b"")
    return lifecycle_root


def lane_ask_pings(tmp_path: Path) -> list[str]:
    return [line for line in notifications(tmp_path) if "is waiting on lanes-r/ask-1.md" in line]


def test_a_lane_ask_in_a_readable_root_is_its_only_ping(tmp_path: Path) -> None:
    lifecycle_root = lane_ask_root(tmp_path, ledgers=True)

    for _ in range(3):
        assert scan_status(tmp_path, lifecycle_root) == SCAN_CLEAR
    assert len(lane_ask_pings(tmp_path)) == 1, "a lane ask was not pinged exactly once"
    assert notifications(tmp_path) == lane_ask_pings(tmp_path), (
        "a root with readable ledgers pinged more than its lane ask"
    )
    assert episode_lines(tmp_path, "lineage") == []


def test_a_lane_ask_and_a_missing_ledger_are_pinged_once_each(tmp_path: Path) -> None:
    # A root without its launch ledgers cannot place the lineage, so the scan
    # holds and pings that once; the lane ask is still pinged once, apart.
    lifecycle_root = lane_ask_root(tmp_path, ledgers=False)

    for _ in range(3):
        advance_clock()
        assert scan_status(tmp_path, lifecycle_root) == LINEAGE_UNREADABLE
    assert len(lane_ask_pings(tmp_path)) == 1, "a lane ask was not pinged exactly once"
    assert len(lineage_pings(tmp_path)) == 1, "the missing ledgers were not pinged once"
    assert len(notifications(tmp_path)) == 2, notifications(tmp_path)


@pytest.mark.parametrize("fixture", ["busy.txt", "permission-3m41.txt"])
def test_a_torn_log_is_repaired_before_the_lineage_is_recorded(tmp_path: Path, fixture: str) -> None:
    lifecycle_root = unread_lineage(tmp_path)
    set_capture(tmp_path, "workspace:42", fixture)
    episodes_path(tmp_path).parent.mkdir()
    fragment = b"2026-10-22T00:00:00Z\tpane_bl"
    episodes_path(tmp_path).write_bytes(fragment)

    assert scan_status(tmp_path, lifecycle_root) == "unknown\towed_torn_line\tworkspace:42\n"
    lines = episodes_path(tmp_path).read_bytes().split(b"\n")[:-1]
    assert lines[0] == fragment + b"\ttorn_line"
    assert b"\tpane_unknown\tlineage lineage_unreadable - " in lines[-1], (
        "the lineage record was not appended after the repair"
    )


@pytest.mark.parametrize("key", ["lineage", "watcher"])
def test_the_episode_reader_parses_lineage_and_watcher_records(tmp_path: Path, key: str) -> None:
    path = tmp_path / "pane-episodes.log"
    path.write_bytes(
        f"2026-10-23T00:00:00Z\tpane_unknown\t{key} lineage_unreadable - launch-ledger.tsv\n".encode()
    )

    owed = load_helper()._read_owed(path)

    assert owed is not None
    assert owed[0][key][:3] == ("pane_unknown", "lineage_unreadable", "-"), f"a {key} record was not read"


def test_the_episode_reader_ignores_an_unknown_workspace_field(tmp_path: Path) -> None:
    path = tmp_path / "pane-episodes.log"
    path.write_bytes(b"2026-10-23T00:00:00Z\tpane_unknown\tbogus lineage_unreadable - x\n")

    assert load_helper()._read_owed(path) == ({}, False)


def test_an_unwritable_episode_log_leaves_the_lineage_unknown_and_unpinged(tmp_path: Path) -> None:
    lifecycle_root = unread_lineage(tmp_path)
    episodes_path(tmp_path).parent.mkdir()
    episodes_path(tmp_path).write_bytes(b"")
    episodes_path(tmp_path).chmod(0o400)
    try:
        status = scan_status(tmp_path, lifecycle_root)
    finally:
        episodes_path(tmp_path).chmod(0o600)

    assert status == "unknown\towed_write_failed\tworkspace:42\n", "a lost lineage record read as recorded"
    assert notification_count(tmp_path) == 0


# --- record mode: the launcher's own holds under the key `watcher` ----------


def run_record(
    tmp_path: Path, *args: str, scratch: bool = True
) -> subprocess.CompletedProcess[str]:
    _, notifier, scratch_path = make_tools(tmp_path)
    argv = ["python3", str(HELPER), "--record-hold", *args]
    if scratch:
        argv.extend(["--scratch", str(scratch_path)])
    argv.extend(["--label", "roll-ed-1", "--notifier", str(notifier), "--workspace", "workspace:42"])
    env = os.environ.copy()
    env.update(NOTIFY_CALLS=str(tmp_path / "notify-calls"))
    return subprocess.run(argv, env=env, capture_output=True, text=True, check=False)


def test_record_mode_records_a_hold_once_and_pings_it_once(tmp_path: Path) -> None:
    assert run_record(tmp_path, "helper_failed").returncode == 0
    assert episode_log(tmp_path)["watcher"] == ("pane_unknown", "helper_failed", "-", "workspace:42")
    assert notification_count(tmp_path) == 0

    advance_clock()
    assert run_record(tmp_path, "helper_failed").returncode == 0
    assert len(episode_lines(tmp_path, "watcher")) == 1, "a repeated hold was recorded twice"
    assert [WATCHER_PING in line for line in notifications(tmp_path)] == [True], (
        "a held watcher was not pinged once on its second poll"
    )


def test_record_mode_waits_for_the_prompt_state_lock(tmp_path: Path) -> None:
    _, notifier, scratch = make_tools(tmp_path)
    scratch.mkdir()
    env = os.environ.copy()
    env.update(NOTIFY_CALLS=str(tmp_path / "notify-calls"))
    with (scratch / ".pane-prompt-hashes.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        process = subprocess.Popen(
            [
                "python3", str(HELPER), "--record-hold", "helper_failed", "--scratch", str(scratch),
                "--label", "roll-ed-1", "--notifier", str(notifier), "--workspace", "workspace:42",
            ],
            env=env,
        )
        try:
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=1.5)
            assert not episodes_path(tmp_path).exists(), "record mode wrote while a tick held the lock"
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    assert process.wait(timeout=30) == 0
    assert "watcher" in episode_log(tmp_path)


def test_record_mode_closes_a_hold_once(tmp_path: Path) -> None:
    assert run_record(tmp_path, "status_stale").returncode == 0
    assert run_record(tmp_path, "clear").returncode == 0
    assert run_record(tmp_path, "clear").returncode == 0

    assert [line.split("\t")[1] for line in episode_lines(tmp_path, "watcher")] == [
        "pane_unknown",
        "pane_clear",
    ]
    assert episode_log(tmp_path)["watcher"][:2] == ("pane_clear", "status_stale")


def test_record_mode_refuses_an_unknown_reason(tmp_path: Path) -> None:
    result = run_record(tmp_path, "bogus")

    assert result.returncode == 2
    assert "bogus" in result.stderr
    assert not episodes_path(tmp_path).exists()


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(["--check-only"], id="check-only"),
        pytest.param(["--check-message", "x"], id="check-message"),
        pytest.param(["--cmux", "c"], id="cmux"),
        pytest.param(["--lifecycle-scratch", "r"], id="lifecycle-scratch"),
    ],
)
def test_record_mode_refuses_scan_and_check_options(tmp_path: Path, extra: list[str]) -> None:
    result = run_record(tmp_path, "helper_failed", *extra)

    assert result.returncode == 2, result.stderr
    assert "--record-hold cannot be combined" in result.stderr
    assert not episodes_path(tmp_path).exists()


def test_record_mode_requires_a_scratch(tmp_path: Path) -> None:
    result = run_record(tmp_path, "helper_failed", scratch=False)

    assert result.returncode == 2
    assert "--scratch" in result.stderr


def test_record_mode_reports_a_record_it_could_not_write(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / ".pane-prompt-hashes.lock").write_bytes(b"")
    scratch.chmod(0o500)
    try:
        result = run_record(tmp_path, "helper_failed")
    finally:
        scratch.chmod(0o700)

    assert result.returncode == 1, "a hold that was not recorded was reported recorded"
    assert str(episodes_path(tmp_path)) in result.stderr


@pytest.mark.parametrize("shape", ["directory", "symlink"])
def test_unreadable_pane_episodes_log_leaves_the_pane_unknown(tmp_path: Path, shape: str) -> None:
    if shape == "directory":
        episodes_path(tmp_path).mkdir(parents=True)
    else:
        episodes_path(tmp_path).parent.mkdir()
        (tmp_path / "elsewhere.log").write_bytes(b"")
        episodes_path(tmp_path).symlink_to(tmp_path / "elsewhere.log")
    status = tmp_path / "status"

    result = run_tick(tmp_path, "busy.txt", status=status)

    assert result.returncode == 0
    assert status.read_text(encoding="utf-8") == "unknown\towed_read_failed\tworkspace:42\n"
    assert "owed log unreadable for worker-a" in result.stderr


def test_crash_after_the_open_append_does_not_repeat_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = load_helper()
    make_tools(tmp_path)
    stub_env(monkeypatch, tmp_path, "permission-3m41.txt")
    with monkeypatch.context() as patch:
        crash_after_pane_write(patch)
        with pytest.raises(SimulatedCrash):
            in_process_tick(helper, tmp_path)

    assert in_process_tick(helper, tmp_path) == ("blocked", "permission_auto_deny")
    assert pane_events(tmp_path) == ["pane_blocked"], "a crash after the open append repeated it"
    assert len(ask_files(tmp_path)) == 1
    assert notification_count(tmp_path) == 1


def test_crash_after_the_clear_append_does_not_repeat_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = load_helper()
    assert run_tick(tmp_path, "permission-3m41.txt").returncode == 0
    stub_env(monkeypatch, tmp_path, "busy.txt")
    with monkeypatch.context() as patch:
        crash_after_pane_write(patch)
        with pytest.raises(SimulatedCrash):
            in_process_tick(helper, tmp_path)

    assert in_process_tick(helper, tmp_path) == ("clear", "-")
    assert pane_events(tmp_path) == ["pane_blocked", "pane_clear"], (
        "a crash after the clear append repeated it"
    )


@pytest.mark.parametrize("event", ["pane_clear", "pane_blocked"])
def test_torn_last_line_is_skipped_by_name(tmp_path: Path, event: str) -> None:
    status = tmp_path / "status"
    if event == "pane_clear":
        assert run_tick(tmp_path, "permission-3m41.txt").returncode == 0
        fixture = "busy.txt"
        fragment = b"2026-10-22T00:00:00Z\tpane_clear\tworkspace:42 permission_auto_deny -"
        expected = ["pane_blocked", "pane_clear"]
        settled = "clear\t-\tworkspace:42\n"
    else:
        fixture = "permission-3m41.txt"
        key = prompt_key(fixture)
        fragment = (
            b"2026-10-22T00:00:00Z\tpane_blocked\tworkspace:42 permission_auto_deny "
            + key.encode()
            + b" Do you want to proceed?"
        )
        expected = ["pane_blocked"]
        settled = "blocked\tpermission_auto_deny\tworkspace:42\n"
    episodes_path(tmp_path).parent.mkdir(exist_ok=True)
    with episodes_path(tmp_path).open("ab") as handle:
        handle.write(fragment)

    result = run_tick(tmp_path, fixture, status=status)

    data = episodes_path(tmp_path).read_bytes()
    assert data.endswith(b"\n"), "the torn line was left unterminated"
    assert fragment + b"\ttorn_line" in data.split(b"\n"), "the torn line was not skipped by name"
    assert pane_events(tmp_path) == expected, "the torn line was read as a record"
    assert status.read_text(encoding="utf-8") == "unknown\towed_torn_line\tworkspace:42\n"
    assert "owed log ended in a torn line; it is marked torn_line and skipped" in result.stderr

    assert run_tick(tmp_path, fixture, status=status).returncode == 0
    assert status.read_text(encoding="utf-8") == settled
    assert pane_events(tmp_path) == expected


@pytest.mark.parametrize("history", ["orphan", "after-clear"])
def test_torn_tail_with_a_clear_capture_is_unknown_and_repaired(tmp_path: Path, history: str) -> None:
    status = tmp_path / "status"
    if history == "after-clear":
        assert run_tick(tmp_path, "permission-3m41.txt").returncode == 0
        assert run_tick(tmp_path, "busy.txt").returncode == 0
        assert pane_events(tmp_path) == ["pane_blocked", "pane_clear"]
    episodes_path(tmp_path).parent.mkdir(exist_ok=True)
    before = episodes_path(tmp_path).read_bytes() if episodes_path(tmp_path).exists() else b""
    fragment = b"2026-10-22T00:00:00Z\tpane_bl"
    episodes_path(tmp_path).write_bytes(before + fragment)

    result = run_tick(tmp_path, "busy.txt", status=status)

    assert status.read_text(encoding="utf-8") == "unknown\towed_torn_line\tworkspace:42\n", (
        "a torn pane-episodes.log tail was read as clear"
    )
    assert episodes_path(tmp_path).read_bytes() == before + fragment + b"\ttorn_line\n", (
        "the torn tail was not repaired"
    )
    assert "marked torn_line and skipped" in result.stderr

    assert run_tick(tmp_path, "busy.txt", status=status).returncode == 0
    assert status.read_text(encoding="utf-8") == "clear\t-\tworkspace:42\n"
    assert episodes_path(tmp_path).read_bytes() == before + fragment + b"\ttorn_line\n"


def short_write_cut(position: str) -> int:
    record = b"2026-10-22T00:00:00Z\tpane_clear\tworkspace:42 permission_auto_deny -\n"
    first_tab = record.index(b"\t")
    second_tab = record.index(b"\t", first_tab + 1)
    return {
        "before-first-tab": first_tab - 3,
        "between-the-tabs": first_tab + 5,
        "inside-field-three": second_tab + 8,
    }[position]


@pytest.mark.parametrize("position", ["before-first-tab", "between-the-tabs", "inside-field-three"])
def test_short_write_fragment_is_skipped_by_name_wherever_it_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], position: str
) -> None:
    helper = load_helper()
    assert run_tick(tmp_path, "permission-3m41.txt").returncode == 0
    stub_env(monkeypatch, tmp_path, "busy.txt")
    with monkeypatch.context() as patch:
        short_pane_write(patch, short_write_cut(position))
        assert in_process_tick(helper, tmp_path) == ("unknown", "owed_write_failed")
    assert in_process_tick(helper, tmp_path) == ("unknown", "owed_torn_line"), (
        "a torn fragment was read as clear"
    )

    lines = episodes_path(tmp_path).read_bytes().split(b"\n")[:-1]
    closed = [line for line in lines if line.endswith(b"\ttorn_line")]
    assert len(closed) == 1 and len(closed[0].split(b"\t")) < 5
    assert helper.owed_line_kind(closed[0])[0] == "torn_line", (
        f"a fragment cut {position} was not skipped by name"
    )
    assert pane_events(tmp_path) == ["pane_blocked", "pane_clear"]
    assert in_process_tick(helper, tmp_path) == ("clear", "-")
    assert pane_events(tmp_path) == ["pane_blocked", "pane_clear"]
    assert "short write" in capsys.readouterr().err


def test_short_owed_write_is_unknown_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    helper = load_helper()
    make_tools(tmp_path)
    stub_env(monkeypatch, tmp_path, "permission-3m41.txt")
    with monkeypatch.context() as patch:
        short_pane_write(patch)
        assert in_process_tick(helper, tmp_path) == ("unknown", "owed_write_failed"), (
            "a short pane-episodes.log write was not unknown"
        )
    assert "short write" in capsys.readouterr().err

    assert in_process_tick(helper, tmp_path) == ("unknown", "owed_torn_line")
    first = episodes_path(tmp_path).read_bytes().split(b"\n")[0]
    assert first.endswith(b"\ttorn_line")
    assert pane_events(tmp_path) == ["pane_blocked"]
    assert in_process_tick(helper, tmp_path) == ("blocked", "permission_auto_deny")
    assert pane_events(tmp_path) == ["pane_blocked"]
    assert len(ask_files(tmp_path)) == 1


# --- host outage and per-seat debounce (FLAP1) -------------------------------

REFUSED = "Error: Failed to connect to socket at /srv/state/cmux/cmux.sock (Connection refused, errno 61)"
TIMED_OUT = "Error: timeout: cmux did not respond within 10 seconds, so the command was not run. Retry in a moment."
OUTAGE_ERRORS = [
    REFUSED,
    TIMED_OUT,
    "Error: Command timed out",
    "Error: socket not found at /srv/state/cmux/cmux.sock",
]
SEATS = [f"seat-{number}" for number in range(1, 8)]
HOST_MARKER = "cmux-outage.marker"


def seat_poll(
    tmp_path: Path,
    seat: str,
    *,
    error: str | None = None,
    list_error: str | None = None,
    fixture: str = "busy.txt",
    notify_exit: int = 0,
) -> subprocess.CompletedProcess[str]:
    """One poll of one seat's watcher: own scratch, shared notifier log and host state directory."""
    number = int(seat.rsplit("-", 1)[1])
    cmux = tmp_path / "cmux-seat"
    cmux.write_text(
        "#!/usr/bin/env bash\n"
        "if [ \"${1-} ${2-}\" = 'workspace list' ]; then\n"
        "  if [ -n \"${LIST_ERROR:-}\" ]; then printf '%s\\n' \"$LIST_ERROR\" >&2; exit 1; fi\n"
        "  exit 0\n"
        "fi\n"
        "if [ -n \"${CAPTURE_ERROR:-}\" ]; then printf '%s\\n' \"$CAPTURE_ERROR\" >&2; exit 1; fi\n"
        "cat \"$PANE_CAPTURE\"\n",
        encoding="utf-8",
    )
    cmux.chmod(0o755)
    notifier = tmp_path / "notify"
    notifier.write_text(
        "#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >>\"$NOTIFY_CALLS\"\ncat >/dev/null\nexit \"${NOTIFY_EXIT:-0}\"\n",
        encoding="utf-8",
    )
    notifier.chmod(0o755)
    env = os.environ.copy()
    env.update(
        NOTIFY_CALLS=str(tmp_path / "notify-calls"),
        NOTIFY_EXIT=str(notify_exit),
        PANE_CAPTURE=str(FIXTURES / fixture),
        CAPTURE_ERROR=error or "",
        LIST_ERROR=list_error or "",
        WATCH_PANE_HOST_STATE_DIR=str(tmp_path / "host-state"),
    )
    return subprocess.run(
        [
            "python3", str(HELPER), "--cmux", str(cmux), "--workspace", f"workspace:{number}",
            "--scratch", str(tmp_path / seat / "scratch"), "--label", seat, "--notifier", str(notifier),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def seat_pings(tmp_path: Path) -> list[str]:
    return notifications(tmp_path)


def pane_pings(tmp_path: Path) -> list[str]:
    return [line for line in notifications(tmp_path) if "pane cannot be read" in line]


def lineage_scan_pings(tmp_path: Path) -> list[str]:
    return [line for line in notifications(tmp_path) if "lineage scan is incomplete" in line]


def plant_marker(
    tmp_path: Path, first_ago: int, last_ago: int, polls: int = 5, pinged: int = 1
) -> None:
    """Write a host outage marker whose times are relative to the test clock."""
    now = clock_now()
    directory = tmp_path / "host-state"
    directory.mkdir(exist_ok=True)
    (directory / HOST_MARKER).write_text(
        f"v2\t{now - first_ago}\t{now - last_ago}\t{polls}\t{pinged}\n", encoding="utf-8"
    )


def plant_episode(tmp_path: Path, seat: str, first: int, last: int, polls: int, pinged: int) -> None:
    scratch = tmp_path / seat / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    number = int(seat.rsplit("-", 1)[1])
    (scratch / ".pane-unknown-episodes").write_text(
        f"workspace:{number}\t{first}\t{last}\t{polls}\t{pinged}\n", encoding="utf-8"
    )


def sweep(tmp_path: Path, error: str | None, rounds: int = 3, aged: int = 180) -> None:
    for _ in range(rounds):
        advance_clock(aged)
        for seat in SEATS:
            assert seat_poll(tmp_path, seat, error=error).returncode == 0


@pytest.mark.parametrize("error", OUTAGE_ERRORS)
def test_one_host_outage_pings_once_across_all_watchers(tmp_path: Path, error: str) -> None:
    sweep(tmp_path, error)

    pings = seat_pings(tmp_path)
    assert len(pings) == 1, f"a host outage pinged {len(pings)} times across {len(SEATS)} watchers: {pings}"
    assert "cmux is not responding on this machine" in pings[0]
    # Every watcher still records the event; only the ping is shared.
    for seat in SEATS:
        assert (tmp_path / seat / "scratch" / "pane-episodes.log").read_text(encoding="utf-8").count(
            "capture_failed"
        ) == 1
    # Recovery sends nothing further.
    for seat in SEATS:
        assert seat_poll(tmp_path, seat).returncode == 0
    assert len(seat_pings(tmp_path)) == 1, "a recovery sent an extra line"


def test_a_host_outage_longer_than_ten_minutes_still_pings_exactly_once(tmp_path: Path) -> None:
    for _ in range(15):
        advance_clock(60)
        for seat in SEATS[:3]:
            assert seat_poll(tmp_path, seat, error=TIMED_OUT).returncode == 0

    assert len(seat_pings(tmp_path)) == 1, seat_pings(tmp_path)


def test_a_one_poll_stall_that_clears_sends_nothing(tmp_path: Path) -> None:
    for seat in SEATS[:3]:
        assert seat_poll(tmp_path, seat, error=TIMED_OUT).returncode == 0
    advance_clock(90)
    for seat in SEATS[:3]:
        assert seat_poll(tmp_path, seat).returncode == 0
    advance_clock(900)
    for seat in SEATS[:3]:
        assert seat_poll(tmp_path, seat).returncode == 0

    assert seat_pings(tmp_path) == [], "a stall that cleared within two minutes pinged"


def test_a_stall_seen_by_many_watchers_in_one_instant_is_still_one_poll_window(tmp_path: Path) -> None:
    for seat in SEATS:
        assert seat_poll(tmp_path, seat, error=TIMED_OUT).returncode == 0
    advance_clock(119)
    assert seat_poll(tmp_path, SEATS[0], error=TIMED_OUT).returncode == 0
    assert seat_pings(tmp_path) == [], "an outage seen over 119 seconds pinged"

    advance_clock(1)
    assert seat_poll(tmp_path, SEATS[1], error=TIMED_OUT).returncode == 0
    assert len(seat_pings(tmp_path)) == 1, "an outage seen over two minutes was not pinged"


def test_a_flapping_socket_inside_the_window_is_one_outage_with_one_ping(tmp_path: Path) -> None:
    assert seat_poll(tmp_path, "seat-1", error=TIMED_OUT).returncode == 0
    advance_clock(60)
    assert seat_poll(tmp_path, "seat-1").returncode == 0
    advance_clock(70)
    assert seat_poll(tmp_path, "seat-2", error=TIMED_OUT).returncode == 0
    assert len(seat_pings(tmp_path)) == 1, "a flapping socket was not pinged once its second sighting spanned two minutes"

    for _ in range(3):
        advance_clock(200)
        assert seat_poll(tmp_path, "seat-3").returncode == 0
        advance_clock(200)
        assert seat_poll(tmp_path, "seat-3", error=TIMED_OUT).returncode == 0
    assert len(seat_pings(tmp_path)) == 1, "a flapping socket pinged again inside its freshness window"


def test_a_stale_host_marker_does_not_suppress_the_next_outage(tmp_path: Path) -> None:
    plant_marker(tmp_path, first_ago=7200, last_ago=3600)

    assert seat_poll(tmp_path, "seat-1", error=REFUSED).returncode == 0
    assert seat_pings(tmp_path) == [], "a new outage pinged on its first sighting"
    advance_clock(130)
    assert seat_poll(tmp_path, "seat-2", error=REFUSED).returncode == 0
    assert len(seat_pings(tmp_path)) == 1, "a marker from a past outage swallowed a new outage's ping"


def test_a_future_dated_host_marker_does_not_suppress_a_ping(tmp_path: Path) -> None:
    plant_marker(tmp_path, first_ago=-86400, last_ago=-86400)

    assert seat_poll(tmp_path, "seat-1", error=REFUSED).returncode == 0
    advance_clock(130)
    assert seat_poll(tmp_path, "seat-2", error=REFUSED).returncode == 0
    assert len(seat_pings(tmp_path)) == 1, "an edited marker dated in the future swallowed the ping"


def test_an_unparsable_host_marker_still_pings(tmp_path: Path) -> None:
    (tmp_path / "host-state").mkdir()
    (tmp_path / "host-state" / HOST_MARKER).write_text("pinged\n", encoding="utf-8")

    assert seat_poll(tmp_path, "seat-1", error=REFUSED).returncode == 0
    advance_clock(130)
    assert seat_poll(tmp_path, "seat-1", error=REFUSED).returncode == 0
    assert len(seat_pings(tmp_path)) == 1, "an unparsable marker was read as a ping already sent"


def test_an_unreadable_host_marker_pings_for_each_seat(tmp_path: Path) -> None:
    (tmp_path / "host-state" / HOST_MARKER).mkdir(parents=True)

    for _ in range(2):
        for seat in SEATS[:2]:
            assert seat_poll(tmp_path, seat, error=REFUSED).returncode == 0
        advance_clock(130)
    pings = seat_pings(tmp_path)
    assert len(pings) == 2, f"an unreadable marker silenced a ping: {pings}"
    assert all("pane cannot be read (capture_failed)" in line for line in pings)


def test_an_unwritable_host_state_directory_pings_for_each_seat(tmp_path: Path) -> None:
    (tmp_path / "host-state").write_text("a file where the directory should be\n", encoding="utf-8")

    for _ in range(2):
        for seat in SEATS[:2]:
            assert seat_poll(tmp_path, seat, error=REFUSED).returncode == 0
        advance_clock(130)
    assert len(seat_pings(tmp_path)) == 2, "an unusable host state directory silenced a ping"


def test_an_unusable_host_state_directory_pings_a_seat_once_not_on_every_poll(tmp_path: Path) -> None:
    (tmp_path / "host-state").write_text("a file where the directory should be\n", encoding="utf-8")

    for _ in range(10):
        assert seat_poll(tmp_path, "seat-1", error=REFUSED).returncode == 0
        advance_clock(30)

    assert len(pane_pings(tmp_path)) == 1, f"an unusable host state pinged per poll: {seat_pings(tmp_path)}"
    assert len(lineage_scan_pings(tmp_path)) <= 1, lineage_scan_pings(tmp_path)


def test_a_failed_owed_ping_is_retried_on_the_next_poll_then_settles_with_an_unusable_host_state(
    tmp_path: Path,
) -> None:
    (tmp_path / "host-state").write_text("a file where the directory should be\n", encoding="utf-8")

    assert seat_poll(tmp_path, "seat-1", error=REFUSED).returncode == 0
    advance_clock(130)
    assert seat_poll(tmp_path, "seat-1", error=REFUSED, notify_exit=1).returncode == 0
    assert len(pane_pings(tmp_path)) == 1, "the owed ping was not attempted on the second poll"
    advance_clock(30)
    assert seat_poll(tmp_path, "seat-1", error=REFUSED).returncode == 0
    assert len(pane_pings(tmp_path)) == 2, "a failed owed ping was marked sent and never retried"
    for _ in range(3):
        advance_clock(30)
        assert seat_poll(tmp_path, "seat-1", error=REFUSED).returncode == 0
    assert len(pane_pings(tmp_path)) == 2, "a delivered ping was sent again"


def test_a_failed_owed_ping_is_retried_for_an_ordinary_capture_failure(tmp_path: Path) -> None:
    other = "Error: pane surface:9 is gone"

    assert seat_poll(tmp_path, "seat-1", error=other).returncode == 0
    advance_clock(130)
    assert seat_poll(tmp_path, "seat-1", error=other, notify_exit=1).returncode == 0
    assert len(pane_pings(tmp_path)) == 1, "the owed ping was not attempted on the second poll"
    advance_clock(30)
    assert seat_poll(tmp_path, "seat-1", error=other).returncode == 0
    assert len(pane_pings(tmp_path)) == 2, "a failed owed ping was marked sent and never retried"
    for _ in range(3):
        advance_clock(30)
        assert seat_poll(tmp_path, "seat-1", error=other).returncode == 0
    assert len(pane_pings(tmp_path)) == 2, "a delivered ping was sent again"


def test_a_repaired_host_marker_pings_the_outage_once_not_per_seat_and_again(tmp_path: Path) -> None:
    (tmp_path / "host-state").mkdir()
    (tmp_path / "host-state" / HOST_MARKER).write_text("pinged\n", encoding="utf-8")

    assert seat_poll(tmp_path, "seat-1", error=REFUSED).returncode == 0
    assert seat_pings(tmp_path) == [], "the repair pinged on the first sighting"
    assert not (tmp_path / "seat-1" / "scratch" / ".pane-unknown-episodes").exists(), (
        "a successfully repaired marker was reported as an error, so the seat fell back to its own episode"
    )
    advance_clock(65)
    assert seat_poll(tmp_path, "seat-2", error=REFUSED).returncode == 0
    advance_clock(65)
    assert seat_poll(tmp_path, "seat-1", error=REFUSED).returncode == 0
    advance_clock(65)
    assert seat_poll(tmp_path, "seat-2", error=REFUSED).returncode == 0

    pings = seat_pings(tmp_path)
    assert len(pings) == 1, f"a repaired marker pinged {len(pings)} times for one outage: {pings}"
    assert "cmux is not responding on this machine" in pings[0]


def test_a_failed_host_ping_leaves_the_outage_owed_for_the_next_watcher(tmp_path: Path) -> None:
    assert seat_poll(tmp_path, "seat-1", error=TIMED_OUT).returncode == 0
    advance_clock(130)
    assert seat_poll(tmp_path, "seat-2", error=TIMED_OUT, notify_exit=1).returncode == 0
    assert len(seat_pings(tmp_path)) == 1, "the failing notifier was not tried"

    advance_clock(30)
    assert seat_poll(tmp_path, "seat-3", error=TIMED_OUT).returncode == 0
    assert len(seat_pings(tmp_path)) == 2, "a failed ping silenced every later watcher"

    advance_clock(30)
    assert seat_poll(tmp_path, "seat-4", error=TIMED_OUT).returncode == 0
    assert len(seat_pings(tmp_path)) == 2, "a delivered ping was sent again"


@pytest.mark.parametrize(
    "error", ["Error: Workspace ref not found: workspace:1000080033", "Error: not_found: Workspace not found", "unexpected"]
)
def test_a_capture_failure_that_is_not_a_host_outage_stays_per_seat(tmp_path: Path, error: str) -> None:
    sweep(tmp_path, error)

    pings = seat_pings(tmp_path)
    own = [line for line in pings if "pane cannot be read (capture_failed)" in line]
    assert len(own) == len(SEATS), f"a seat's own capture failure was merged with another's: {pings}"
    assert not (tmp_path / "host-state" / HOST_MARKER).exists()


def test_a_fresh_host_marker_does_not_silence_an_unrelated_listing_failure(tmp_path: Path) -> None:
    plant_marker(tmp_path, first_ago=60, last_ago=0)

    assert seat_poll(tmp_path, "seat-1", list_error="Error: unrecognized option").returncode == 0
    assert lineage_scan_pings(tmp_path) == [], "an unrelated listing failure pinged on its first poll"
    advance_clock(130)
    assert seat_poll(tmp_path, "seat-1", list_error="Error: unrecognized option").returncode == 0
    assert len(lineage_scan_pings(tmp_path)) == 1, "a fresh host marker silenced an unrelated listing failure"


def test_a_listing_failure_that_names_the_socket_joins_the_host_outage(tmp_path: Path) -> None:
    assert seat_poll(tmp_path, "seat-1", list_error=TIMED_OUT).returncode == 0
    advance_clock(130)
    assert seat_poll(tmp_path, "seat-2", list_error=TIMED_OUT).returncode == 0

    assert lineage_scan_pings(tmp_path) == [], "a socket-timeout listing failure was pinged as the seat's own"
    assert len(seat_pings(tmp_path)) == 1, seat_pings(tmp_path)


def test_one_failed_poll_followed_by_a_clear_sends_nothing(tmp_path: Path) -> None:
    assert seat_poll(tmp_path, "seat-1", error="pane unavailable").returncode == 0
    assert seat_poll(tmp_path, "seat-1").returncode == 0
    advance_clock(600)
    assert seat_poll(tmp_path, "seat-1").returncode == 0

    assert seat_pings(tmp_path) == [], "one failed poll followed by a clear pinged"
    log = (tmp_path / "seat-1" / "scratch" / "pane-episodes.log").read_text(encoding="utf-8")
    assert "\tpane_unknown\t" in log and "\tpane_clear\t" in log, "the failed poll was not logged"


def test_an_unreadable_pane_pings_only_after_two_polls_spanning_two_minutes(tmp_path: Path) -> None:
    for _ in range(3):
        assert seat_poll(tmp_path, "seat-1", error="pane unavailable").returncode == 0
    assert pane_pings(tmp_path) == [], "polls seconds apart pinged"

    advance_clock(100)
    assert seat_poll(tmp_path, "seat-1", error="pane unavailable").returncode == 0
    assert pane_pings(tmp_path) == [], "an episode short of two minutes pinged"

    advance_clock(40)
    assert seat_poll(tmp_path, "seat-1", error="pane unavailable").returncode == 0
    assert len(pane_pings(tmp_path)) == 1, "an episode past two minutes was not pinged"
    assert seat_poll(tmp_path, "seat-1", error="pane unavailable").returncode == 0
    assert len(pane_pings(tmp_path)) == 1, "one episode pinged twice"


def test_a_gap_over_ten_minutes_between_unknown_polls_starts_a_new_episode(tmp_path: Path) -> None:
    assert seat_poll(tmp_path, "seat-1", error="pane unavailable").returncode == 0
    advance_clock(700)
    assert seat_poll(tmp_path, "seat-1", error="pane unavailable").returncode == 0
    assert pane_pings(tmp_path) == [], "a poll after a long gap continued the old episode"

    advance_clock(130)
    assert seat_poll(tmp_path, "seat-1", error="pane unavailable").returncode == 0
    assert len(pane_pings(tmp_path)) == 1, "the new episode was not pinged once it persisted"


def test_an_episode_dated_in_the_future_is_reset(tmp_path: Path) -> None:
    now = clock_now()
    plant_episode(tmp_path, "seat-1", first=now - 130, last=now + 3600, polls=1, pinged=0)

    assert seat_poll(tmp_path, "seat-1", error="pane unavailable").returncode == 0
    assert pane_pings(tmp_path) == [], "a future-dated episode was trusted"

    advance_clock(130)
    assert seat_poll(tmp_path, "seat-1", error="pane unavailable").returncode == 0
    assert len(pane_pings(tmp_path)) == 1, "the reset episode was not pinged once it persisted"


def test_dialog_and_capture_failures_in_turn_are_one_episode_with_one_ping(tmp_path: Path) -> None:
    for index in range(4):
        advance_clock(180)
        if index % 2 == 0:
            result = seat_poll(tmp_path, "seat-1", fixture="footer-without-options.txt")
        else:
            result = seat_poll(tmp_path, "seat-1", error="pane unavailable")
        assert result.returncode == 0

    pings = seat_pings(tmp_path)
    assert len(pings) == 1, f"interleaved dialog_unparsed and capture_failed polls pinged {len(pings)} times: {pings}"
    log = (tmp_path / "seat-1" / "scratch" / "pane-episodes.log").read_text(encoding="utf-8")
    seat_unknown = [line for line in log.splitlines() if "\tpane_unknown\tworkspace:1 " in line]
    assert len(seat_unknown) == 4, "the log did not keep every event"


def test_a_blocked_dialog_pings_on_its_first_poll_without_waiting(tmp_path: Path) -> None:
    assert seat_poll(tmp_path, "seat-1", fixture="permission-3m41.txt").returncode == 0
    assert len(seat_pings(tmp_path)) == 1, "a blocked dialog waited for the debounce"

    assert seat_poll(tmp_path, "seat-2", error="pane unavailable").returncode == 0
    assert len(seat_pings(tmp_path)) == 1
    assert seat_poll(tmp_path, "seat-2", fixture="permission-3m41.txt").returncode == 0
    pings = seat_pings(tmp_path)
    assert len(pings) == 2, "a blocked dialog after an unreadable poll waited for the debounce"
    assert "permission_auto_deny prompt" in pings[1]


@pytest.mark.parametrize(
    ("fixture", "expected"), [("busy.txt", ("clear", "-")), ("permission-3m41.txt", ("blocked", "permission_auto_deny"))]
)
def test_a_failed_episode_reset_keeps_the_scan_unknown_until_it_lands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixture: str, expected: tuple[str, str]
) -> None:
    helper = load_helper()
    make_tools(tmp_path)
    stub_env(monkeypatch, tmp_path, fixture)
    monkeypatch.setenv("CAPTURE_FAIL", "1")
    in_process_tick(helper, tmp_path)
    advance_clock(130)
    in_process_tick(helper, tmp_path)
    assert len(pane_pings(tmp_path)) == 1, "the first episode was not pinged"

    monkeypatch.setenv("CAPTURE_FAIL", "0")

    def refuse(path: Path, episodes: dict) -> None:
        raise OSError("scratch is full")

    with monkeypatch.context() as patch:
        patch.setattr(helper, "_write_unknown_episodes", refuse)
        assert in_process_tick(helper, tmp_path) == ("unknown", "episode_state_failed"), (
            "a reset that did not land was reported as the pane's own state"
        )
    assert in_process_tick(helper, tmp_path) == expected, "the reset was not retried"

    monkeypatch.setenv("CAPTURE_FAIL", "1")
    in_process_tick(helper, tmp_path)
    advance_clock(130)
    in_process_tick(helper, tmp_path)
    assert len(pane_pings(tmp_path)) == 2, "a stale pinged episode swallowed the next episode's ping"


def test_an_undecodable_episode_state_file_is_reported_not_pinged_per_poll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = load_helper()
    make_tools(tmp_path)
    stub_env(monkeypatch, tmp_path, "busy.txt")
    monkeypatch.setenv("CAPTURE_FAIL", "1")
    scratch = tmp_path / "scratch"
    scratch.mkdir(parents=True)
    (scratch / ".pane-unknown-episodes").write_bytes(b"workspace:1\t\xff\xfe\x00\n")

    for _ in range(3):
        advance_clock(180)
        assert in_process_tick(helper, tmp_path) == ("unknown", "episode_state_failed"), (
            "an episode state file that is not UTF-8 was read as empty state"
        )
    assert len(pane_pings(tmp_path)) == 0, (
        "the helper pinged per unknown poll instead of leaving the single ping to the launcher"
    )


def test_a_settle_after_a_reclaimed_claim_leaves_the_newer_claim_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = load_helper()
    monkeypatch.setenv("WATCH_PANE_HOST_STATE_DIR", str(tmp_path / "host-state"))
    plant_marker(tmp_path, first_ago=200, last_ago=0, polls=5, pinged=0)
    sent: list[str] = []
    results: dict[str, str] = {}
    b_started = threading.Event()
    b_release = threading.Event()

    def b_send() -> bool:
        sent.append("seat-b")
        b_started.set()
        b_release.wait(30)
        return True

    def run_b() -> None:
        results["b"] = helper.claim_host_outage("seat-b", b_send)

    b_thread = threading.Thread(target=run_b)

    def a_send() -> bool:
        # While A is sending, its claim goes stale; B reclaims and is still
        # sending (its newer claim is in the marker) when A's send fails.
        advance_clock(200)
        b_thread.start()
        assert b_started.wait(10), "the stale claim was not reclaimed"
        return False

    results["a"] = helper.claim_host_outage("seat-a", a_send)
    assert results["a"] == "retry", results
    marker = (tmp_path / "host-state" / HOST_MARKER).read_text(encoding="utf-8").split("\t")
    assert marker[4] == "2", f"A's failed settle overwrote B's claim in the marker: {marker!r}"

    results["c"] = helper.claim_host_outage("seat-c", lambda: sent.append("seat-c") or True)
    b_release.set()
    b_thread.join(10)

    assert sent == ["seat-b"], f"A's failed settle released B's claim, so a third watcher pinged: {sent}"
    assert results["c"] == "waiting" and results["b"] == "pinged", results


def _run_claims(helper: ModuleType, sends: dict[str, object], first: str) -> tuple[dict[str, str], list[str], list[str]]:
    """Run one claim per watcher: `first` starts first and holds its notifier until the others return.

    Returns each watcher's outcome, the watchers whose claim was still blocked
    after five seconds, and the order the notifiers were called in.
    """
    release = threading.Event()
    started = threading.Event()
    calls: list[str] = []
    results: dict[str, str] = {}

    def slow() -> bool:
        calls.append(first)
        started.set()
        release.wait(30)
        return True

    def quick(name: str):
        def send() -> bool:
            calls.append(name)
            return True

        return send

    def run(name: str, send) -> None:
        results[name] = helper.claim_host_outage(name, send)

    leader = threading.Thread(target=run, args=(first, slow))
    leader.start()
    assert started.wait(10), "the owed outage was not claimed"
    others = [threading.Thread(target=run, args=(name, quick(name))) for name in sends if name != first]
    for thread in others:
        thread.start()
    for thread in others:
        thread.join(5)
    blocked = [name for name, thread in zip([n for n in sends if n != first], others) if thread.is_alive()]
    release.set()
    leader.join(10)
    for thread in others:
        thread.join(10)
    return results, blocked, calls


def test_a_slow_notifier_is_not_run_under_the_host_lock_and_is_called_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = load_helper()
    monkeypatch.setenv("WATCH_PANE_HOST_STATE_DIR", str(tmp_path / "host-state"))
    plant_marker(tmp_path, first_ago=200, last_ago=0, polls=5, pinged=0)

    results, blocked, calls = _run_claims(helper, {"seat-1": None, "seat-2": None, "seat-3": None}, "seat-1")

    assert blocked == [], f"watchers waited on another watcher's notifier: {blocked}"
    assert calls == ["seat-1"], f"the owed outage was notified {len(calls)} times: {calls}"
    assert results == {"seat-1": "pinged", "seat-2": "waiting", "seat-3": "waiting"}, results
    marker = (tmp_path / "host-state" / HOST_MARKER).read_text(encoding="utf-8")
    assert marker.split("\t")[4].strip() == "1", f"the settled claim was not marked pinged: {marker!r}"


def test_a_claim_older_than_the_notifier_timeout_is_owed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = load_helper()
    monkeypatch.setenv("WATCH_PANE_HOST_STATE_DIR", str(tmp_path / "host-state"))
    now = clock_now()
    directory = tmp_path / "host-state"
    directory.mkdir()
    # A claimant that died mid-send: claimed 200 seconds ago, never settled.
    (directory / HOST_MARKER).write_text(f"v2\t{now - 400}\t{now - 5}\t6\t2\t{now - 200}\t999999\n", encoding="utf-8")
    sent: list[str] = []

    outcome = helper.claim_host_outage("seat-2", lambda: sent.append("seat-2") or True)

    assert outcome == "pinged" and sent == ["seat-2"], "a claim whose claimant died silenced the outage"


# Polls the hung-notifier test allows before it reports the owed ping as never attempted.
OWED_PING_POLL_LIMIT = 40


def test_a_hung_unknown_ping_notifier_counts_as_failed_and_is_retried_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = load_helper()
    cmux = tmp_path / "cmux-hang"
    cmux.write_text("#!/usr/bin/env bash\necho 'Error: pane surface:9 is gone' >&2\nexit 1\n", encoding="utf-8")
    cmux.chmod(0o755)
    notifier = tmp_path / "notify-hang"
    # The first call on record is the one that hangs. The watcher's 0.5 s timeout
    # also covers the notifier's own start, so under load it can kill a call
    # before that call wrote its line; that call left no record, and the next
    # call is then the first one again. Whether a call hangs is therefore read
    # from the record its own line goes to, never from a second file the kill
    # could land between. The hang outlasts any pause of the watcher itself (it
    # is ended by the watcher's kill, never by its own 60 s), so a watcher that
    # is not scheduled for a few seconds cannot see the call exit as delivered.
    notifier.write_text(
        "#!/usr/bin/env bash\n"
        "cat >/dev/null\n"
        "if [ ! -s \"$NOTIFY_CALLS\" ]; then printf '%s\\n' \"$*\" >>\"$NOTIFY_CALLS\"; exec sleep 60; fi\n"
        "printf '%s\\n' \"$*\" >>\"$NOTIFY_CALLS\"\n",
        encoding="utf-8",
    )
    notifier.chmod(0o755)
    monkeypatch.setenv("NOTIFY_CALLS", str(tmp_path / "notify-calls"))
    monkeypatch.setenv("WATCH_PANE_HOST_STATE_DIR", str(tmp_path / "host-state"))
    monkeypatch.setattr(helper, "UNKNOWN_NOTIFY_TIMEOUT_SECONDS", 0.5)

    def poll() -> int:
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "watch-pane-prompt.py", "--cmux", str(cmux), "--workspace", "workspace:9",
                "--scratch", str(tmp_path / "scratch"), "--label", "seat-9", "--notifier", str(notifier),
            ],
        )
        return helper.main()

    assert poll() == 0
    # The ping is owed from the next poll. Poll until the hanging call is on
    # record: a call killed before it wrote its line is a failed send that is
    # owed again, so it is polled again rather than counted as missing.
    polls = 0
    advance_clock(130)
    while polls < OWED_PING_POLL_LIMIT:
        assert poll() == 0
        polls += 1
        if pane_pings(tmp_path):
            break
        advance_clock(30)
    assert len(pane_pings(tmp_path)) == 1, (
        f"the owed ping was not attempted in {polls} polls: pane pings {pane_pings(tmp_path)!r}"
    )
    # The retried call has no hang to kill, so the timeout under test is lifted for it:
    # it finishes on its own and is not at risk of the load-dependent kill above.
    monkeypatch.setattr(helper, "UNKNOWN_NOTIFY_TIMEOUT_SECONDS", 30)
    advance_clock(30)
    assert poll() == 0
    assert len(pane_pings(tmp_path)) == 2, "a hung send was settled as delivered and never retried"
    for _ in range(3):
        advance_clock(30)
        assert poll() == 0
    assert len(pane_pings(tmp_path)) == 2, "the retried ping was sent again"


def test_unknown_ping_notifier_timeout_exceeds_notify_owner_deadline() -> None:
    script = ROOT / "launchd-kit" / "notify-owner.sh"
    found = re.search(r"^NOTIFY_OWNER_DEADLINE_SECS=([0-9]+)\s*$", script.read_text(encoding="utf-8"), re.MULTILINE)
    assert found, "could not find the NOTIFY_OWNER_DEADLINE_SECS default assignment in notify-owner.sh"
    deadline = int(found.group(1))
    helper = load_helper()

    assert helper.UNKNOWN_NOTIFY_TIMEOUT_SECONDS > deadline, (
        "the unknown-ping notifier timeout must exceed notify-owner's own deadline, or the watcher "
        "kills a send that was about to finish and retries it"
    )


# --- exit dialog, retire stand-down, notifier group kill (FLAP1B) -------------

EXIT_DIALOG = "exit-background-work.txt"
EXIT_DIALOG_PARTIAL = "exit-background-work-partial.txt"


def exit_dialog_lines() -> list[str]:
    return (FIXTURES / EXIT_DIALOG).read_text(encoding="utf-8").splitlines()


def classify_lines(lines: list[str]) -> tuple[str, str]:
    helper = load_helper()
    state, reason, _ = helper.classify_capture(helper.clean_capture("\n".join(lines)))
    return state, reason


def test_the_exit_dialog_is_a_named_blocked_state() -> None:
    helper = load_helper()
    text = helper.clean_capture((FIXTURES / EXIT_DIALOG).read_text(encoding="utf-8"))

    state, reason, detected = helper.classify_capture(text)

    assert (state, reason) == ("blocked", "exit_background_work")
    assert detected is not None and detected[2].startswith("   Background work is running")
    assert helper.detect_send_guard_prompt(text), "a send into the exit dialog would not be refused"


def test_the_exit_dialog_without_its_choices_stays_unparsed() -> None:
    helper = load_helper()
    text = helper.clean_capture((FIXTURES / EXIT_DIALOG_PARTIAL).read_text(encoding="utf-8"))

    assert helper.classify_capture(text)[:2] == ("unknown", "dialog_unparsed")


@pytest.mark.parametrize(
    "drop",
    [
        "Background work is running",
        "1. Exit and stop tasks",
        "2. Move to background and exit",
        "3. Stay",
    ],
)
def test_the_exit_dialog_needs_its_header_and_all_three_choices(drop: str) -> None:
    lines = [line for line in exit_dialog_lines() if drop not in line]

    assert classify_lines(lines) == ("unknown", "dialog_unparsed")


def test_the_exit_dialog_choices_must_come_in_order() -> None:
    lines = exit_dialog_lines()
    one, two = (next(i for i, line in enumerate(lines) if f"{n}. " in line) for n in (1, 2))
    lines[one] = lines[one].replace("1. Exit and stop tasks", "1. Move to background and exit")
    lines[two] = lines[two].replace("2. Move to background and exit", "2. Exit and stop tasks")

    assert classify_lines(lines) == ("unknown", "dialog_unparsed")


def test_the_exit_dialog_is_pinged_once_on_its_first_poll(tmp_path: Path) -> None:
    for _ in range(3):
        assert run_tick(tmp_path, EXIT_DIALOG).returncode == 0

    assert len(ask_files(tmp_path)) == 1
    calls = (tmp_path / "notify-calls").read_text(encoding="utf-8").splitlines()
    assert len(calls) == 1 and "worker-a is waiting on a exit_background_work prompt" in calls[0], calls


def test_the_exit_dialog_and_capture_failures_in_turn_send_one_ping(tmp_path: Path) -> None:
    for index in range(4):
        advance_clock(180)
        if index % 2 == 0:
            result = seat_poll(tmp_path, "seat-1", fixture=EXIT_DIALOG)
        else:
            result = seat_poll(tmp_path, "seat-1", error="pane unavailable")
        assert result.returncode == 0

    pings = seat_pings(tmp_path)
    assert len(pings) == 1, f"the exit dialog flapping with capture_failed pinged {len(pings)} times: {pings}"
    assert "exit_background_work prompt" in pings[0]


def lifecycle_with_launch(tmp_path: Path, label: str) -> Path:
    root = tmp_path / "lifecycle"
    add_launch(root, label=label, kind="ROLL", workspace="workspace:42", pid=4242, brief="/tmp/brief.md")
    # The successor accept-handoff found before it recorded the ack.
    add_launch(
        root,
        label="roll-ed-2",
        kind="continuation",
        workspace="workspace:43",
        pid=4300,
        brief=f"/tmp/handoff-{label}.txt",
    )
    return root


def scan_the_exit_dialog(tmp_path: Path, lifecycle_root: Path) -> tuple[subprocess.CompletedProcess[str], Path]:
    set_capture(tmp_path, "workspace:42", EXIT_DIALOG)
    status = tmp_path / "status"
    return run_scan(tmp_path, lifecycle_root, label="roll-ed-1", status=status), status


def test_a_seat_sent_quit_sends_no_ping_and_reports_retired(tmp_path: Path) -> None:
    root = lifecycle_with_launch(tmp_path, "roll-ed-1")
    add_ack(root, "roll-ed-1", "roll-ed-2")
    add_quit_sent(root, "roll-ed-1")

    result, status = scan_the_exit_dialog(tmp_path, root)

    assert result.returncode == 0, result.stderr
    assert notification_count(tmp_path) == 0, "a seat that was sent /quit still pinged the owner"
    assert ask_files(tmp_path) == []
    assert status.read_text(encoding="utf-8") == "retired\t-\tworkspace:42\n"


def test_a_quit_sent_row_alone_mutes_the_watcher_without_a_recorded_successor(tmp_path: Path) -> None:
    # A direct `retire` writes no ack row; the quit-sent row alone is the cue.
    root = tmp_path / "lifecycle"
    add_launch(root, label="roll-ed-1", kind="ROLL", workspace="workspace:42", pid=4242, brief="/tmp/brief.md")
    add_quit_sent(root, "roll-ed-1")

    result, status = scan_the_exit_dialog(tmp_path, root)

    assert result.returncode == 0, result.stderr
    assert notification_count(tmp_path) == 0
    assert status.read_text(encoding="utf-8") == "retired\t-\tworkspace:42\n"


def test_an_ack_row_alone_keeps_the_owner_pings_on(tmp_path: Path) -> None:
    # Retire can still refuse after the ack row (idle wait, a visible prompt,
    # an unproven process), so the ack row must not silence the watcher.
    root = lifecycle_with_launch(tmp_path, "roll-ed-1")
    add_ack(root, "roll-ed-1", "roll-ed-2")
    set_capture(tmp_path, "workspace:42", "permission-3m41.txt")
    status = tmp_path / "status"

    result = run_scan(tmp_path, root, label="roll-ed-1", status=status)

    assert result.returncode == 0, result.stderr
    assert notification_count(tmp_path) == 1, "an ack row alone silenced a permission prompt"
    assert not status.read_text(encoding="utf-8").startswith("retired")


def test_a_quit_sent_row_for_another_label_does_not_stand_the_watcher_down(tmp_path: Path) -> None:
    root = lifecycle_with_launch(tmp_path, "roll-ed-1")
    add_quit_sent(root, "roll-ed-9")

    result, status = scan_the_exit_dialog(tmp_path, root)

    assert result.returncode == 0, result.stderr
    assert notification_count(tmp_path) == 1
    assert not status.read_text(encoding="utf-8").startswith("retired")


@pytest.mark.parametrize("damage", ["unterminated", "short_row", "undecodable"])
def test_an_unreadable_lifecycle_ledger_does_not_stand_the_watcher_down(tmp_path: Path, damage: str) -> None:
    root = lifecycle_with_launch(tmp_path, "roll-ed-1")
    add_quit_sent(root, "roll-ed-1")
    ledger = root / "seat-lifecycle.tsv"
    with ledger.open("ab") as stream:
        stream.write(
            {
                "unterminated": b"cut short with no newline",
                "short_row": b"2026-10-08T12:00:00Z\tquit-sent\troll-ed-1\n",
                "undecodable": b"\xff\xfe\n",
            }[damage]
        )

    result, status = scan_the_exit_dialog(tmp_path, root)

    assert result.returncode == 0, result.stderr
    assert notification_count(tmp_path) >= 1, "an unreadable lifecycle ledger silenced the watcher"
    assert not status.read_text(encoding="utf-8").startswith("retired")


def test_a_missing_lifecycle_ledger_does_not_stand_the_watcher_down(tmp_path: Path) -> None:
    result, status = scan_the_exit_dialog(tmp_path, tmp_path / "no-such-root")

    assert result.returncode == 0, result.stderr
    assert notification_count(tmp_path) >= 1
    assert not status.read_text(encoding="utf-8").startswith("retired")


# A notifier that backgrounds the real sender and then hangs: killing only the
# notifier would leave the sender running, so a ping could arrive after the
# watcher counted it failed.
SENDER_DELAY_SECONDS = 1.5


def write_forking_notifier(tmp_path: Path) -> tuple[Path, Path]:
    sent = tmp_path / "sent"
    notifier = tmp_path / "notify-forking"
    notifier.write_text(
        "#!/usr/bin/env bash\n"
        "cat >/dev/null\n"
        f"( sleep {SENDER_DELAY_SECONDS}; : >\"$SENT_FILE\" ) &\n"
        "exec sleep 30\n",
        encoding="utf-8",
    )
    notifier.chmod(0o755)
    return notifier, sent


def test_a_timed_out_unknown_ping_stops_the_sender_the_notifier_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = load_helper()
    notifier, sent = write_forking_notifier(tmp_path)
    monkeypatch.setenv("SENT_FILE", str(sent))
    monkeypatch.setattr(helper, "UNKNOWN_NOTIFY_TIMEOUT_SECONDS", 0.3)

    assert helper.notify_unknown(str(notifier), "seat-1", "capture_failed", "workspace:1") is False

    time.sleep(SENDER_DELAY_SECONDS + 1)
    assert not sent.exists(), "a ping was sent after the watcher counted it failed"


def test_a_timed_out_host_ping_stops_the_sender_the_notifier_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = load_helper()
    notifier, sent = write_forking_notifier(tmp_path)
    monkeypatch.setenv("SENT_FILE", str(sent))
    monkeypatch.setattr(helper, "HOST_NOTIFY_TIMEOUT_SECONDS", 0.3)

    assert helper.notify_host_outage(str(notifier), "seat-1", "socket_refused") is False

    time.sleep(SENDER_DELAY_SECONDS + 1)
    assert not sent.exists(), "a host-outage ping was sent after the watcher counted it failed"


def test_a_notifier_that_finishes_in_time_reports_its_exit_status(tmp_path: Path) -> None:
    helper = load_helper()
    ok = tmp_path / "ok"
    ok.write_text("#!/usr/bin/env bash\ncat >/dev/null\nexit 0\n", encoding="utf-8")
    bad = tmp_path / "bad"
    bad.write_text("#!/usr/bin/env bash\ncat >/dev/null\nexit 3\n", encoding="utf-8")
    ok.chmod(0o755)
    bad.chmod(0o755)

    assert helper.notify_unknown(str(ok), "seat-1", "capture_failed", "workspace:1") is True
    assert helper.notify_unknown(str(bad), "seat-1", "capture_failed", "workspace:1") is False


# --- quit-refused lifts the mute; guard lines of the muted path (FLAP1B r6) ----


def add_quit_refused(
    lifecycle_root: Path, label: str, *, token: str = "launch_seat_retire_stop_timeout", tail: list[str] | None = None
) -> None:
    """A 13-field lifecycle `quit-refused` row: retire refused after it typed /quit into `label`."""
    fields = ["2026-10-08T12:00:05Z", "quit-refused", label, token, *(tail if tail is not None else ["-"] * 9)]
    with (lifecycle_root / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
        stream.write("\t".join(fields) + "\n")


def scan_a_permission_dialog(tmp_path: Path, lifecycle_root: Path) -> tuple[subprocess.CompletedProcess[str], Path]:
    set_capture(tmp_path, "workspace:42", "permission-3m41.txt")
    status = tmp_path / "status"
    return run_scan(tmp_path, lifecycle_root, label="roll-ed-1", status=status), status


def test_a_quit_refused_row_after_quit_sent_gives_the_pings_back_once(tmp_path: Path) -> None:
    # guarded condition: quit_refused_lifts_mute
    root = lifecycle_with_launch(tmp_path, "roll-ed-1")
    add_quit_sent(root, "roll-ed-1")
    add_quit_refused(root, "roll-ed-1")

    result, status = scan_a_permission_dialog(tmp_path, root)
    assert result.returncode == 0, result.stderr
    assert notification_count(tmp_path) == 1, "a quit-refused row did not restore the owner ping"
    assert not status.read_text(encoding="utf-8").startswith("retired")
    for _ in range(2):
        assert run_scan(tmp_path, root, label="roll-ed-1", status=status).returncode == 0
    assert notification_count(tmp_path) == 1, "the open prompt was pinged again"


def test_a_quit_refused_row_for_another_label_does_not_lift_this_labels_mute(tmp_path: Path) -> None:
    root = lifecycle_with_launch(tmp_path, "roll-ed-1")
    add_quit_sent(root, "roll-ed-1")
    add_quit_refused(root, "roll-ed-9")

    result, status = scan_a_permission_dialog(tmp_path, root)

    assert result.returncode == 0, result.stderr
    assert notification_count(tmp_path) == 0
    assert status.read_text(encoding="utf-8") == "retired\t-\tworkspace:42\n"


def test_the_latest_quit_row_of_a_label_decides(tmp_path: Path) -> None:
    root = lifecycle_with_launch(tmp_path, "roll-ed-1")
    add_quit_refused(root, "roll-ed-1")
    add_quit_sent(root, "roll-ed-1")

    result, status = scan_a_permission_dialog(tmp_path, root)

    assert result.returncode == 0, result.stderr
    assert notification_count(tmp_path) == 0, "a quit-refused row before the quit-sent row lifted the mute"
    assert status.read_text(encoding="utf-8") == "retired\t-\tworkspace:42\n"


@pytest.mark.parametrize(
    "shape",
    [
        {"token": "-"},
        {"token": "stop_timeout"},
        {"token": "launch_seat_Retire"},
        {"tail": ["-"] * 5 + ["somebody"] + ["-"] * 3},
        {"tail": ["-"] * 8 + ["7"]},
    ],
)
def test_a_quit_refused_row_of_another_shape_lifts_nothing(tmp_path: Path, shape: dict) -> None:
    root = lifecycle_with_launch(tmp_path, "roll-ed-1")
    add_quit_sent(root, "roll-ed-1")
    add_quit_refused(root, "roll-ed-1", **shape)

    result, status = scan_a_permission_dialog(tmp_path, root)

    assert result.returncode == 0, result.stderr
    assert notification_count(tmp_path) == 0, f"a malformed quit-refused row lifted the mute: {shape}"
    assert status.read_text(encoding="utf-8") == "retired\t-\tworkspace:42\n"


def test_a_prompt_open_while_muted_is_pinged_once_when_the_mute_lifts(tmp_path: Path) -> None:
    root = lifecycle_with_launch(tmp_path, "roll-ed-1")
    add_quit_sent(root, "roll-ed-1")
    scan_a_permission_dialog(tmp_path, root)
    assert notification_count(tmp_path) == 0 and ask_files(tmp_path) == []

    add_quit_refused(root, "roll-ed-1")
    for _ in range(2):
        assert run_scan(tmp_path, root, label="roll-ed-1").returncode == 0

    assert notification_count(tmp_path) == 1, "the prompt that opened during the mute was never pinged"
    assert len(ask_files(tmp_path)) == 1


def test_a_muted_seat_whose_pane_cannot_be_read_sends_no_ping_and_writes_no_ask(tmp_path: Path) -> None:
    # guarded condition: muted_unreadable_pane_no_ping
    root = lifecycle_with_launch(tmp_path, "roll-ed-1")
    add_quit_sent(root, "roll-ed-1")
    (tmp_path / "captures").mkdir()  # workspace:42 has no capture: capture_failed
    status = tmp_path / "status"

    for _ in range(6):
        advance_clock()
        result = run_scan(tmp_path, root, label="roll-ed-1", status=status)
        assert result.returncode == 0, result.stderr
        assert "Traceback" not in result.stderr, result.stderr

    assert notification_count(tmp_path) == 0, notifications(tmp_path)
    assert ask_files(tmp_path) == []
    assert status.read_text(encoding="utf-8") == "retired\t-\tworkspace:42\n"


def test_a_muted_seat_leaves_the_shared_lane_ask_state_alone(tmp_path: Path) -> None:
    # guarded condition: muted_lane_ask_untouched
    root = lane_ask_root(tmp_path, ledgers=True)
    add_quit_sent(root, "roll-ed-1")
    set_capture(tmp_path, "workspace:42", "busy.txt")
    state = root / ".lane-scratch-asks.json"
    state.write_text(json.dumps({"version": 1, "asks": {}}), encoding="utf-8")
    before = state.read_bytes()

    result = run_scan(tmp_path, root, label="roll-ed-1")

    assert result.returncode == 0, result.stderr
    assert state.read_bytes() == before, "a muted seat marked a lane ask seen for its successor"
    assert lane_ask_pings(tmp_path) == []
    assert notification_count(tmp_path) == 0
    assert "Traceback" not in result.stderr, result.stderr


def test_the_exit_dialog_alert_is_retried_until_a_notifier_succeeds(tmp_path: Path) -> None:
    # guarded condition: exit_dialog_alert_retries
    outcomes = [1, 0, 0, 0]
    for exit_status in outcomes:
        advance_clock(180)
        assert seat_poll(tmp_path, "seat-1", fixture=EXIT_DIALOG, notify_exit=exit_status).returncode == 0

    calls = [line for line in seat_pings(tmp_path) if "exit_background_work prompt" in line]
    assert len(calls) == 2, f"a failed send was not retried, or a delivered one was repeated: {calls}"
    assert len(list((tmp_path / "seat-1" / "scratch").glob("ask-*.md"))) == 1, "a retry wrote a second ask"


def test_the_exit_dialog_alert_is_delivered_once_when_the_notifier_succeeds(tmp_path: Path) -> None:
    for _ in range(2):
        advance_clock(180)
        assert seat_poll(tmp_path, "seat-1", fixture=EXIT_DIALOG).returncode == 0

    calls = [line for line in seat_pings(tmp_path) if "exit_background_work prompt" in line]
    assert len(calls) == 1, calls


def test_a_notifier_that_cannot_start_leaves_the_prompt_owed(tmp_path: Path) -> None:
    helper = load_helper()

    assert helper.notify(str(tmp_path / "no-such-notifier"), "seat-1", "permission_auto_deny", "text") is False
    assert helper.notify(None, "seat-1", "permission_auto_deny", "text") is False
