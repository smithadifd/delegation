"""The named cmux calls of scripts/cmux-calls.sh and scripts/cmux_calls.py.

What these tests check:

- Each named call builds the argument list written out here, and each function
  of the two files has a case here. The call named in both files has the same
  case in both tables.
- With its calls file, each of launch-seat.sh, safe-send.sh and
  watch-pane-prompt.py makes the calls listed here on a fake cmux. When a calls
  file a caller needs is missing, is a directory, has no read permission, is
  cut short between two functions or returns an error at its last line, the
  caller stops with a named refusal before any cmux call. launch-seat.sh also
  refuses a calls file that is not a regular file.
- The same holds for one missing or broken function in an otherwise whole file:
  for launch-seat.sh each function of the shell file, for safe-send.sh the two
  it uses, for the watcher each function of the Python file. A send or send-key
  function of the shell file, or the watcher's read-screen function, that
  breaks only for the values of the real call is refused where that call is
  built.
- In launch-seat.sh and safe-send.sh, each cmux_call_ name that follows white
  space comes after cmux_build, the list of the load loop aside, and the names
  so used are the ones listed here.
- The README names the cmux version that the two calls files name.

They say nothing about a cmux call made outside the two calls files."""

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


def run_caller(
    root: Path, caller: str, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    program, script, *rest = CALLERS[caller]
    tail = ["workspace:7", "hello"] if caller == "safe-send.sh" else []
    return subprocess.run(
        [program, str(root / "scripts" / script), *rest, str(root / "cmux"), *tail],
        capture_output=True, text=True, check=False, cwd=root, input=stdin,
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


@pytest.mark.parametrize(
    "damage",
    ["missing", "unreadable", "no-read-permission", "cut-short", "fails-at-its-end"],
)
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
    elif damage == "no-read-permission":
        # A regular file, so of the checks before the load only the read check
        # can stop it.
        path.write_text(text, encoding="utf-8")
        path.chmod(0)
    elif damage == "cut-short":
        last = "# Keep this last" if calls_file.endswith(".sh") else "def cmux_call_surface_size"
        assert text.count(last) == 1
        path.write_text(text[: text.index(last)], encoding="utf-8")
    elif damage == "fails-at-its-end":
        # The whole file and then a last line that ends the load with a failure:
        # every function is loaded, so only the status of the load can stop it.
        end = "return 1\n" if calls_file.endswith(".sh") else "raise OSError('the last line fails')\n"
        path.write_text(text + end, encoding="utf-8")

    try:
        # Root reads a file that has no read permission; the case would then
        # prove nothing, so it fails rather than pass.
        assert damage != "no-read-permission" or not os.access(path, os.R_OK), (
            "a file without read permission can be read by this user (root?); "
            "run this case as a user that read permission binds"
        )
        result = run_caller(seats, caller)
    finally:
        if damage == "no-read-permission":
            path.chmod(0o644)  # so that the clean-up of the test folder works

    assert result.stderr.startswith(f"{token}: "), result.stderr
    assert result.returncode == status
    assert result.stdout == ""
    assert calls(seats) == []


# The launcher's calls file is a link to its standard input, which holds the
# whole file: it can be read and would load whole, so only the launcher's check
# that the calls file is a regular file stops it.
def test_the_launcher_refuses_a_calls_file_that_is_not_a_regular_file(seats: Path) -> None:
    path = seats / "scripts" / "cmux-calls.sh"
    text = path.read_text(encoding="utf-8")
    path.unlink()
    path.symlink_to("/dev/stdin")

    result = run_caller(seats, "launch-seat.sh", stdin=text)

    assert result.stderr.startswith("launch_seat_cmux_calls_unreadable: "), result.stderr
    assert result.returncode == 2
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


def test_the_readme_names_the_cmux_version_the_calls_files_are_written_for() -> None:
    versions = {
        re.search(r"The cmux (\d+\.\d+) calls", path.read_text(encoding="utf-8"))[1]
        for path in (SHELL_CALLS, PYTHON_CALLS)
    }
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert set(re.findall(r"cmux (\d+\.\d+)", readme)) == versions
    assert len(versions) == 1
