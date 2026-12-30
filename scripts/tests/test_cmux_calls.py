"""The named cmux calls: each argument list, written out, what the callers do
when the file that builds them cannot be loaded, and two narrow checks on where
cmux is called from.

The first check: launch-seat.sh, safe-send.sh and watch-pane-prompt.py hold no
plain cmux call. Plain means, on a line that is not a comment: in shell,
"$cmux_bin" or "$cmd_bin" followed by a subcommand the calls files make, or the
word cmux and such a subcommand first on the line; in Python, a list that opens
with "cmux" in double quotes, cmux or args.cmux. Python written inside a shell
file is read too. It does not see any other file, or any call not written in the
plain form. Each line is matched alone and literally, so a call split over lines
is not seen, and in Python neither is one written in single quotes.

The second check compares file names: the scripts in the seats' own folders that
hold the word cmux are the ones listed here. It says nothing about what they do.
It does not see a call added to a file already on the list, a script outside
those folders or inside a tests folder, a script with another ending, or a script
that never writes the word by itself (only cmux_bin, for one)."""

from __future__ import annotations

import importlib.util
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
SHELL_CALLS = SCRIPTS / "cmux-calls.sh"
PYTHON_CALLS = SCRIPTS / "cmux_calls.py"

CMUX = "/opt/a path/cmux"
TEXT = "-- it's \"two\" $lines\nof  text"

# function: (values after the cmux program, the argument list cmux receives)
SHELL_CASES = {
    "cmux_call_workspace_list": ([], ["workspace", "list"]),
    "cmux_call_workspace_list_with_ids": ([], ["--id-format", "both", "workspace", "list"]),
    "cmux_call_surface_list": (
        ["workspace:7"],
        ["list-pane-surfaces", "--workspace", "workspace:7"],
    ),
    "cmux_call_surface_list_with_ids": (
        ["workspace:7"],
        ["--id-format", "both", "list-pane-surfaces", "--workspace", "workspace:7"],
    ),
    "cmux_call_new_workspace": (
        ["a name", "/a dir", "A=1 2", "B="],
        ["new-workspace", "--name", "a name", "--cwd", "/a dir", "--focus", "false",
         "--env", "A=1 2", "--env", "B="],
    ),
    "cmux_call_send_text": (
        ["workspace", "workspace:7", TEXT],
        ["send", "--workspace", "workspace:7", "--", TEXT],
    ),
    "cmux_call_send_key": (
        ["surface", "surface:7", "Enter"],
        ["send-key", "--surface", "surface:7", "Enter"],
    ),
    "cmux_call_close_workspace": (
        ["workspace:7"],
        ["close-workspace", "--workspace", "workspace:7"],
    ),
    "cmux_call_close_workspace_force": (
        ["workspace:7"],
        ["close-workspace", "--workspace", "workspace:7", "--force"],
    ),
    "cmux_call_close_surface": (["surface:7"], ["close-surface", "--surface", "surface:7"]),
    "cmux_call_close_surface_force": (
        ["surface:7"],
        ["close-surface", "--surface", "surface:7", "--force"],
    ),
}
PYTHON_CASES = {
    "cmux_call_workspace_list": ([], ["workspace", "list"]),
    "cmux_call_read_screen": (
        ["--surface", "surface:7", 200],
        ["read-screen", "--surface", "surface:7", "--lines", "200"],
    ),
    "cmux_call_surface_size": (
        ["--workspace", "workspace:7"],
        ["surface", "size", "--workspace", "workspace:7", "--json"],
    ),
}


def bash(script: str, *args: str) -> str:
    result = subprocess.run(
        ["bash", "-c", script, "bash", *args], capture_output=True, text=True, check=False
    )
    assert (result.returncode, result.stderr) == (0, "")
    return result.stdout


def python_calls():
    spec = importlib.util.spec_from_file_location("cmux_calls_under_test", PYTHON_CALLS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", SHELL_CASES)
def test_shell_call_builds_its_exact_argument_list(name: str) -> None:
    values, expected = SHELL_CASES[name]
    out = bash(
        'set -euo pipefail; source "$1"; shift; "$@"; printf "%s\\0" "${cmux_call[@]}"',
        str(SHELL_CALLS), name, CMUX, *values,
    )
    assert out.split("\0")[:-1] == [CMUX, *expected]


@pytest.mark.parametrize("name", PYTHON_CASES)
def test_python_call_builds_its_exact_argument_list(name: str) -> None:
    values, expected = PYTHON_CASES[name]
    assert getattr(python_calls(), name)(CMUX, *values) == [CMUX, *expected]


def test_every_named_call_has_a_case_here() -> None:
    shell = bash('source "$1"; declare -F', str(SHELL_CALLS)).split()
    assert {name for name in shell if name.startswith("cmux_call_")} == set(SHELL_CASES)
    functions = dict(inspect.getmembers(python_calls(), inspect.isfunction))
    assert set(functions) == set(PYTHON_CASES)


def test_a_call_named_in_both_files_has_one_argument_list() -> None:
    shared = set(SHELL_CASES) & set(PYTHON_CASES)
    assert shared == {"cmux_call_workspace_list"}
    for name in shared:
        assert SHELL_CASES[name] == PYTHON_CASES[name]


# --- A calls file that cannot be loaded -------------------------------------


@pytest.fixture
def seats(tmp_path: Path) -> Path:
    """A copy of the three callers and the files they load, and a fake cmux."""
    scripts = tmp_path / "scripts"
    (scripts / "lib").mkdir(parents=True)
    for name in (
        "launch-seat.sh", "safe-send.sh", "watch-pane-prompt.py", "cmux-calls.sh",
        "cmux_calls.py", "model-selection.sh", "model-identity.sh", "lib/sandbox-envelope.sh",
    ):
        shutil.copy2(SCRIPTS / name, scripts / name)
    fake = tmp_path / "cmux"
    fake.write_text(
        f"""#!{sys.executable}
import json, sys
from pathlib import Path
here = Path(__file__).parent
args = sys.argv[1:]
with (here / "calls.jsonl").open("a") as log:
    log.write(json.dumps(args) + "\\n")
if args[0] == "send":
    (here / "typed").write_text(args[-1])
elif args[0] == "read-screen":
    typed = here / "typed"
    print("\\u276f " + typed.read_text() if typed.exists() else "Working on the change")
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return tmp_path


def calls(root: Path) -> list[list[str]]:
    log = root / "calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


CALLERS = {
    "launch-seat.sh": ["bash", "launch-seat.sh", "relay", "--workspace", "workspace:7",
                       "--line", "hello", "--cmux"],
    "safe-send.sh": ["bash", "safe-send.sh", "--cmux"],
    "watch-pane-prompt.py": [sys.executable, "watch-pane-prompt.py", "--check-only",
                             "--workspace", "workspace:7", "--cmux"],
}


def run_caller(root: Path, caller: str) -> subprocess.CompletedProcess[str]:
    program, script, *rest = CALLERS[caller]
    tail = ["workspace:7", "hello"] if caller == "safe-send.sh" else []
    return subprocess.run(
        [program, str(root / "scripts" / script), *rest, str(root / "cmux"), *tail],
        capture_output=True, text=True, check=False, cwd=root,
    )


READ = ["read-screen", "--workspace", "workspace:7", "--lines", "200"]
SEND = ["send", "--workspace", "workspace:7", "--", "hello"]


@pytest.mark.parametrize(
    ("caller", "expected"),
    [
        ("launch-seat.sh", [SEND, ["send-key", "--workspace", "workspace:7", "enter"]]),
        ("safe-send.sh", [READ, SEND, READ, ["send-key", "--workspace", "workspace:7", "Enter"]]),
        ("watch-pane-prompt.py", [READ]),
    ],
)
def test_a_caller_with_its_calls_file_reaches_cmux(
    seats: Path, caller: str, expected: list[list[str]]
) -> None:
    result = run_caller(seats, caller)
    assert result.returncode == 0, result.stderr
    assert calls(seats) == expected


@pytest.mark.parametrize("damage", ["missing", "unreadable", "cut-short"])
@pytest.mark.parametrize(
    ("caller", "calls_file", "status", "token"),
    [
        ("launch-seat.sh", "cmux-calls.sh", 2, "launch_seat_cmux_calls_unreadable"),
        ("safe-send.sh", "cmux-calls.sh", 12, "safe_send_refused_calls_file"),
        ("watch-pane-prompt.py", "cmux_calls.py", 5, "watch_pane_prompt_refused_calls_file"),
        # safe-send asks the watcher first, and the watcher cannot load its file.
        ("safe-send.sh", "cmux_calls.py", 7, "watch_pane_prompt_refused_calls_file"),
    ],
)
def test_a_caller_without_its_whole_calls_file_refuses_before_any_cmux_call(
    seats: Path, caller: str, calls_file: str, status: int, token: str, damage: str
) -> None:
    path = seats / "scripts" / calls_file
    text = path.read_text(encoding="utf-8")
    path.unlink()
    if damage == "unreadable":
        path.mkdir()  # no read succeeds on it, whichever user runs the test
    elif damage == "cut-short":
        last = "# Keep this last" if calls_file.endswith(".sh") else "def cmux_call_surface_size"
        assert text.count(last) == 1
        path.write_text(text[: text.index(last)], encoding="utf-8")

    result = run_caller(seats, caller)

    assert result.stderr.startswith(f"{token}: "), result.stderr
    assert result.returncode == status
    assert result.stdout == ""
    assert calls(seats) == []


# --- One broken function in an otherwise whole calls file --------------------

SHELL_USES = {
    "launch-seat.sh": (sorted(SHELL_CASES), 2, "launch_seat_cmux_calls_unreadable"),
    "safe-send.sh": (
        ["cmux_call_send_key", "cmux_call_send_text"], 12, "safe_send_refused_calls_file"
    ),
}
SHELL_DAMAGE = {
    "missing": "",
    "fails": '{name}() {{\n  cmux_call=("$1" send)\n  return 1\n}}\n',
    "sets nothing": "{name}() {{ :; }}\n",
    "sets only the program": '{name}() {{ cmux_call=("$1"); }}\n',
    "sets another program": '{name}() {{ cmux_call=(other "$@"); }}\n',
}
PYTHON_DAMAGE = {
    "missing": "",
    "fails": "def {name}(*values):\n    raise OSError('broken')\n",
    "returns nothing": "def {name}(*values):\n    return None\n",
    "returns only the program": "def {name}(cmux, *values):\n    return [cmux]\n",
    "returns another program": "def {name}(*values):\n    return ['other', *values]\n",
}


def replace_function(path: Path, name: str, replacement: str) -> None:
    """Swap one whole function; the rest of the file, its end included, stays."""
    pattern = (
        rf"^{name}\(\) \{{.*?^\}}\n" if path.suffix == ".sh"
        else rf"^def {name}\(.*?(?=^def |\Z)"
    )
    text, count = re.subn(
        pattern, lambda _match: replacement, path.read_text(encoding="utf-8"),
        flags=re.MULTILINE | re.DOTALL,
    )
    assert count == 1
    path.write_text(text, encoding="utf-8")


def assert_refused(root: Path, caller: str, status: int, token: str) -> None:
    result = run_caller(root, caller)
    assert calls(root) == []
    assert result.stderr.startswith(f"{token}: "), result.stderr
    assert len(result.stderr.splitlines()) == 1, result.stderr
    assert (result.returncode, result.stdout) == (status, "")


@pytest.mark.parametrize("damage", SHELL_DAMAGE)
@pytest.mark.parametrize(
    ("caller", "name"), [(caller, name) for caller in SHELL_USES for name in SHELL_USES[caller][0]]
)
def test_a_shell_caller_refuses_one_broken_function_before_any_cmux_call(
    seats: Path, caller: str, name: str, damage: str
) -> None:
    replace_function(
        seats / "scripts" / "cmux-calls.sh", name, SHELL_DAMAGE[damage].format(name=name)
    )
    assert_refused(seats, caller, *SHELL_USES[caller][1:])


@pytest.mark.parametrize("damage", PYTHON_DAMAGE)
@pytest.mark.parametrize("name", PYTHON_CASES)
def test_the_watcher_refuses_one_broken_function_before_any_cmux_call(
    seats: Path, name: str, damage: str
) -> None:
    replace_function(
        seats / "scripts" / "cmux_calls.py", name, PYTHON_DAMAGE[damage].format(name=name)
    )
    assert_refused(seats, "watch-pane-prompt.py", 5, "watch_pane_prompt_refused_calls_file")


# A function that works for placeholder values and breaks for the real ones is
# caught where the call is built, and no earlier list is run in its place.
@pytest.mark.parametrize("name", ["cmux_call_send_text", "cmux_call_send_key"])
@pytest.mark.parametrize("caller", SHELL_USES)
def test_a_shell_function_that_breaks_at_its_call_site_is_refused_there(
    seats: Path, caller: str, name: str
) -> None:
    path = seats / "scripts" / "cmux-calls.sh"
    text = path.read_text(encoding="utf-8")
    head = f"{name}() {{"
    assert text.count(head) == 1
    line = next(line for line in text.splitlines() if line.startswith(head))
    path.write_text(
        text.replace(line, f'{line}\n  [ "$2" != workspace ] || return 0'), encoding="utf-8"
    )
    assert_refused(seats, caller, *SHELL_USES[caller][1:])


def test_a_watcher_function_that_breaks_at_its_call_site_is_refused_there(seats: Path) -> None:
    name = "cmux_call_read_screen"
    replace_function(
        seats / "scripts" / "cmux_calls.py", name,
        f"def {name}(cmux, option, target, lines):\n"
        "    if target == 'workspace:7':\n"
        "        raise OSError('broken')\n"
        "    return [cmux, 'read-screen', option, target]\n\n\n",
    )
    assert_refused(seats, "watch-pane-prompt.py", 5, "watch_pane_prompt_refused_calls_file")


@pytest.mark.parametrize("caller", SHELL_USES)
def test_every_shell_call_site_builds_through_the_check(caller: str) -> None:
    text = (SCRIPTS / caller).read_text(encoding="utf-8")
    before_loop, loop, rest = text.partition("\nfor cmux_function in ")
    if loop:
        names, _done, rest = rest.partition("; do\n")
        assert sorted(re.findall(r"cmux_call_\w+", names)) == SHELL_USES[caller][0]
    sites = re.findall(r"(\S*)\s+(cmux_call_\w+)", before_loop + "\n" + rest)
    assert {before for before, _name in sites} == {"cmux_build"}
    assert sorted({name for _before, name in sites}) == SHELL_USES[caller][0]


# --- Where cmux is called from ------------------------------------------------
#
# Two narrow checks, whose limits the module's docstring states. Neither reads a
# manifest or parses a file.

NAMED_CALLERS = ("scripts/launch-seat.sh", "scripts/safe-send.sh", "scripts/watch-pane-prompt.py")

# A subcommand the two calls files make, or the option that stands before some.
SUBCOMMAND = (
    r"(?:workspace[ \t]+list|surface[ \t]+size|list-pane-surfaces|new-workspace|send|send-key"
    r"|close-workspace|close-surface|read-screen|--id-format)(?![\w-])"
)
SHELL_CALL = re.compile(rf'(?:"\$(?:cmux_bin|cmd_bin)"|^[ \t]*cmux)[ \t]+{SUBCOMMAND}')
PYTHON_CALL = re.compile(r'\[(?:"cmux"|(?:cmux|args\.cmux)(?!\w))')


def plain_call_lines(path: Path) -> list[int]:
    """The numbers of the lines of one file that hold a plain cmux call.

    Each line is matched alone and literally, and a comment line is skipped.
    """
    forms = (PYTHON_CALL,) if path.suffix == ".py" else (SHELL_CALL, PYTHON_CALL)
    lines = path.read_text(encoding="utf-8").splitlines()
    return [
        number for number, line in enumerate(lines, 1)
        if not line.lstrip().startswith("#") and any(form.search(line) for form in forms)
    ]


@pytest.mark.parametrize("caller", NAMED_CALLERS)
def test_a_named_caller_holds_no_plain_cmux_call(caller: str) -> None:
    assert plain_call_lines(ROOT / caller) == []


@pytest.mark.parametrize(
    "arguments", [expected for _values, expected in [*SHELL_CASES.values(), *PYTHON_CASES.values()]]
)
def test_each_named_call_typed_out_in_a_caller_is_plain(
    tmp_path: Path, arguments: list[str]
) -> None:
    path = tmp_path / "caller.sh"
    path.write_text(" ".join(['out=$("$cmux_bin"', *arguments[:2]]) + ")\n", encoding="utf-8")
    assert plain_call_lines(path) == [1]


@pytest.mark.parametrize(("name", "line", "found"), [
    ("a.sh", '"$cmd_bin" close-surface --surface "$uuid"', [2]),
    ("a.sh", 'cmux send "$text"', [2]),
    ("a.sh", "  cmux send-key enter", [2]),
    ("a.sh", '  # "$cmux_bin" send "$text"', []),
    ("a.sh", '"$cmux_bin" workspace "$ws"', []),
    ("a.sh", '"${cmux_bin}" send "$text"', []),
    ("a.sh", '"$cmux_bin" send-keys', []),
    ("a.sh", 'refuse "cmux send failed"', []),
    ("a.sh", 'subprocess.run(["cmux", "ping"])', [2]),
    ("a.py", '[cmux, "surface", "size"]', [2]),
    ("a.py", 'run(["cmux", "send", text])', [2]),
    ("a.py", 'run([args.cmux, "send"])', [2]),
    ("a.py", "['cmux', \"send\", text]", []),
    ("a.py", '[cmux_bin, "send"]', []),
    ("a.py", '    # run(["cmux", "send"])', []),
    ("a.py", 'run([\n    cmux, "send"])', []),
])
def test_the_plain_call_form(tmp_path: Path, name: str, line: str, found: list[int]) -> None:
    path = tmp_path / name
    path.write_text(f"first\n{line}\nlast\n", encoding="utf-8")
    assert plain_call_lines(path) == found


SEAT_FOLDERS = ("scripts", "launchd-kit", "skills/launch-seat", "skills/seat-retro")
NAMES_CMUX = {  # each script of those folders that holds the word, and why
    "scripts/launch-seat.sh": "named caller",
    "scripts/safe-send.sh": "named caller",
    "scripts/watch-pane-prompt.py": "named caller",
    "scripts/cmux-calls.sh": "calls file",
    "scripts/cmux_calls.py": "calls file",
    "scripts/check-loop-prereqs.py": "looks for cmux on PATH, makes no call",
    "scripts/notify-sink": (
        "makes its own cmux notify call; belongs to the adapters part, not to seats, "
        "and does not use the calls files"
    ),
}
WORD = re.compile(rb"(?<![A-Za-z0-9_])cmux(?![A-Za-z0-9_])", re.IGNORECASE)


def stop(error: OSError) -> None:
    raise error


def scripts_that_name_cmux(root: Path) -> set[str]:
    """The scripts in the seats' own folders whose text holds the word cmux.

    A script is told by its name: it ends in .sh or .py, or has no ending. A
    folder named tests and a name that starts with a dot are left out. A folder
    or script that cannot be read raises.
    """
    found = set()
    for folder in SEAT_FOLDERS:
        for here, folders, names in os.walk(root / folder, onerror=stop):
            folders[:] = [n for n in folders if n != "tests" and not n.startswith(".")]
            for name in names:
                path = Path(here, name)
                if name.startswith(".") or path.suffix not in ("", ".sh", ".py"):
                    continue
                if WORD.search(path.read_bytes()):
                    found.add(path.relative_to(root).as_posix())
    return found


def test_the_scripts_that_name_cmux_are_the_listed_ones() -> None:
    assert scripts_that_name_cmux(ROOT) == set(NAMES_CMUX)


@pytest.fixture
def seat_folders(tmp_path: Path) -> Path:
    for folder in SEAT_FOLDERS:
        (tmp_path / folder).mkdir(parents=True)
    return tmp_path


@pytest.mark.parametrize(("name", "content", "counts"), [
    ("scripts/new.sh", "cmux ping\n", True),
    ("scripts/lib/new.py", "# CMUX\n", True),
    ("launchd-kit/new", "source ./cmux-calls.sh\n", True),
    ("skills/launch-seat/new.sh", "cmux\n", True),
    ("skills/seat-retro/new.py", "cmux\n", True),
    ("scripts/tests/new.sh", "cmux\n", False),
    ("scripts/.new.sh", "cmux\n", False),
    ("scripts/.cache/new.sh", "cmux\n", False),
    ("scripts/new.md", "cmux\n", False),
    ("scripts/new.json", "cmux\n", False),
    ("scripts/new.sh", '"$cmux_bin" send\n', False),
    ("scripts/new.sh", "mycmux cmux2\n", False),
    ("skills/other/new.sh", "cmux\n", False),
])
def test_which_scripts_count(seat_folders: Path, name: str, content: str, counts: bool) -> None:
    path = seat_folders / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    assert scripts_that_name_cmux(seat_folders) == ({name} if counts else set())


@pytest.mark.parametrize("gone", ["named caller", "script", "folder"])
def test_what_cannot_be_read_fails(seat_folders: Path, gone: str) -> None:
    if gone == "script":
        (seat_folders / "scripts" / "gone.sh").symlink_to(seat_folders / "nowhere")
    elif gone == "folder":
        (seat_folders / "launchd-kit").rmdir()
    with pytest.raises(FileNotFoundError):
        if gone == "named caller":
            plain_call_lines(seat_folders / "scripts" / "gone.sh")
        else:
            scripts_that_name_cmux(seat_folders)


def test_the_readme_names_the_cmux_version_the_calls_files_are_written_for() -> None:
    versions = {
        re.search(r"The cmux (\d+\.\d+) calls", path.read_text(encoding="utf-8"))[1]
        for path in (SHELL_CALLS, PYTHON_CALLS)
    }
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert set(re.findall(r"cmux (\d+\.\d+)", readme)) == versions
    assert len(versions) == 1
