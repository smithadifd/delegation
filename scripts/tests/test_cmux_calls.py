"""The named cmux calls: each argument list, written out, what the callers do
when the file that builds them cannot be loaded, and that no other script of the
part calls cmux itself."""

from __future__ import annotations

import ast
import importlib.util
import inspect
import json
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


# --- No direct cmux call outside the two calls files --------------------------
#
# The files read are the ones .loop-seats-manifest lists: the member list of the
# loop and the seats, the part that ships the seat scripts. All of them are read,
# and one that cannot be read fails the test. The two calls files and the part's
# own tests and fixtures may hold direct calls; the rest must be UTF-8, and its
# shell and Python scripts are searched for the forms below. Messages and other
# prose, a call assembled from pieces, and one handed to `eval` or `sh -c` as
# text are not matched.
#
# Shell comments are not matched. One that follows code on its line is dropped
# only when the quotes on both sides of it pair and no quoted text before it runs
# a command; otherwise the whole line is searched. Quoted text that printf or echo
# prints is not matched either, unless it is piped on, by the command itself or by
# a group, loop or condition that closes on the same line. Text piped into a shell
# is searched as shell code.
#
# Accepted limits, not matched:
#   - a next word that is no known subcommand (WORDS), such as rename-workspace,
#     unless the cmux program starts the shell command or the Python list
#   - a launch through xargs, sudo or nice, when no known subcommand follows cmux
#   - a string or f-string command handed to a shell from Python, when no known
#     subcommand follows cmux
#   - printed text that reaches an interpreter another way: through a group that
#     closes on a later line, a substitution such as <(printf ...), or a file
#
# A cmux program is the word cmux, a path that ends in /cmux (in quotes when it
# holds a space or a variable), or a variable whose name holds "cmux" or whose
# default is cmux. A subcommand may stand in quotes. Shell forms:
#   S1  a cmux program where a command starts, with an argument after it
#   S2  a cmux program, wherever it stands, with a cmux subcommand after it
#   S3  any variable with an unmistakable cmux subcommand after it
# Python forms, in a .py file by its syntax tree:
#   P1  a list that starts with a cmux program
#   P2  a list or tuple that holds an unmistakable cmux subcommand
#   P3  a list, a tuple or a call's arguments that hold, at any position, a cmux
#       program with a cmux subcommand after it
#   P4  a string that holds a cmux program with a cmux subcommand after it, given to
#       a function that runs a command line, or split into words
# P1 and P3 are also searched for in a shell file, by its text.

MANIFEST = ".loop-seats-manifest"
CALLS_FILES = {"scripts/cmux-calls.sh", "scripts/cmux_calls.py"}
SINGLE = ("new-workspace", "close-workspace", "close-surface", "list-pane-surfaces",
          "list-workspaces", "read-screen", "send-key")
PAIRS = (("workspace", "list"), ("surface", "size"))
WORDS = (*SINGLE, "send", "workspace", "surface", "--id-format")

_VARIABLE = (r"\$(?:(?!cmux_call\b)\w*cmux\w*|\{(?!cmux_call\b)\w*cmux\w*(?::?[-=?+][^}]*)?\}"
             r"|\{\w+:?[-=](?:[^}]*/)?cmux\})")
_LITERAL = r"(?:[\w.~/-]*/)?cmux"
_QUOTED = r"""(?:"{0}"|'{0}'|{0})"""
_VARIABLE_WORD = _QUOTED.replace("{0}", _VARIABLE)
_LITERAL_WORD = rf"""(?:"(?:[^"]*/)?cmux"|'(?:[^']*/)?cmux'|{_LITERAL})"""
_Q = r"[\"']?"
_SUBCOMMAND = rf"\s+{_Q}(?:" + "|".join(WORDS) + r")(?=[\s\"')]|$)"
_UNMISTAKABLE = (
    rf"\s+(?:{_Q}--id-format{_Q}\s+\S+\s+)?{_Q}(?:(?:" + "|".join(SINGLE) + r")(?=[\s\"')]|$)"
    rf"|send{_Q}\s+{_Q}--|" + "|".join(rf"{one}{_Q}\s+{_Q}{two}\b" for one, two in PAIRS) + ")"
)
_START = (
    r"(?:^|[;|&({!`]|\b(?:if|elif|while|until|then|else|do|exec|command|env|nohup|time)\s"
    r"|\btimeout\s+\S+\s)\s*(?:\w+=\S*\s+)*(?:timeout\s+\S+\s+)?"
)
SHELL_FORMS = tuple(re.compile(form, re.IGNORECASE) for form in (
    rf"{_START}{_VARIABLE_WORD}\s+[^\s)=]",
    rf"{_VARIABLE_WORD}{_SUBCOMMAND}",
    r"\$\{?\w+(?:\[[^\]]*\])?\}?[\"']?" + _UNMISTAKABLE,
))
# The word cmux inside a longer quoted text is a message, not a program, so these
# two forms are searched for with such texts taken out. A quoted path to cmux stays.
SHELL_WORDS = tuple(re.compile(form, re.IGNORECASE) for form in (
    rf"{_START}{_LITERAL_WORD}\s+[^\s)=]",
    rf"(?:^|[\s(]){_LITERAL_WORD}{_SUBCOMMAND}",
))
MESSAGE = re.compile(
    r"""(?<![^\s=(])(?!'[^']*/cmux'|"[^"]*/cmux")"""
    r"""(?:'[^']*\s[^']*'|"(?:(?!\$\()[^"`])*\s(?:(?!\$\()[^"`])*\")"""
)
_ITEM = r"""\s*(?:["'](?:[^"'\n]*/)?cmux["']|\w*cmux\w*)\s*,\s*"""
SHELL_PYTHON = re.compile(
    rf"""\[{_ITEM}[^\s\]]|[\[(,]{_ITEM}["'](?:{"|".join(WORDS)})["']""", re.IGNORECASE
)
# Quoted text that runs no command of its own.
_TEXT = r"""(?:'[^']*'|"(?:[^"\\$`]|\\[\s\S]|\$(?!\())*")"""
COMMENT = re.compile(
    rf"""((?:[^\s'"\\]|\\.|{_TEXT}|\s(?!\#))*)\s\#(?:[^'"]|'[^']*'|"[^"]*")*"""
)
_PRINT = (
    r"(?:^|[;&|{(]|\b(?:then|else|do)\s)[ \t]*(?:printf|echo)\s"
    rf"""(?:[^'"`\\\n|;&()]|\\[\s\S]|>&\d|{_TEXT})*"""
)
PRINTED = re.compile(
    _PRINT + r"(?=\|\||(?<!>)&|[;)\n]|\Z)"
    r"(?!(?:[^\n]|\\\n)*(?:[)}]|\b(?:done|fi|esac)\b)(?:[^|\n]|\\\n)*\|(?!\|))",
    re.MULTILINE,
)
PRINTED_TO_SHELL = re.compile(
    _PRINT + r"(?=(?:[^\n]|\\\n)*(?<!\|)\|&?(?:\s|\\\n)*"
    r"(?:env\s+)?(?:\S*/)?(?:ba|da|k|z)?sh(?:[\s;)]|\Z))",
    re.MULTILINE,
)
CHECKED_BUILD = re.compile(r"\bcmux_build\s+cmux_call_\w+\s+\"\$\w+\"")
PROGRAM_TEXT = re.compile(r"(?:.*/)?cmux")
RUNNERS = {"run", "Popen", "call", "check_call", "check_output", "system", "popen", "getoutput",
           "getstatusoutput", "create_subprocess_shell", "split"}
COMMAND_LINE = re.compile(rf"(?:^|[\s;|&(]){_LITERAL_WORD}{_SUBCOMMAND}")


def shell_code(text: str) -> str:
    """The shell text without its comments and printed texts, line for line."""

    def uncommented(line: str) -> str:
        if line.lstrip().startswith("#"):
            return ""
        comment = COMMENT.fullmatch(line)
        return comment[1] if comment else line

    def unprinted(command: re.Match[str]) -> str:
        return re.sub(_TEXT, lambda quoted: "''" + "\n" * quoted[0].count("\n"), command[0])

    def as_code(command: re.Match[str]) -> str:
        return re.sub(
            _TEXT, lambda quoted: f";{quoted[0][1:-1]};".replace("\\n", ";"), command[0]
        )

    text = "\n".join(map(uncommented, text.split("\n")))
    return PRINTED.sub(unprinted, PRINTED_TO_SHELL.sub(as_code, text))


def shell_direct_calls(text: str) -> list[int]:
    """The line numbers of the shell text's direct cmux calls."""
    text = shell_code(text)
    found = {text.count("\n", 0, match.start()) + 1 for match in SHELL_PYTHON.finditer(text)}
    line, first = "", 1
    for number, part in enumerate(text.split("\n"), 1):
        line, first = (line + part, first) if line else (part, number)
        if line.endswith("\\"):
            line = line[:-1] + " "
            continue
        code = CHECKED_BUILD.sub("cmux_build", line)
        spoken = MESSAGE.sub("''", code)
        if any(form.search(code) for form in SHELL_FORMS) or any(
            form.search(spoken) for form in SHELL_WORDS
        ):
            found.add(first)
        line = ""
    return sorted(found)


def python_direct_calls(text: str) -> list[int]:
    """The line numbers of the Python text's direct cmux calls."""

    def word(node: ast.AST | None) -> str:
        return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""

    def program(node: ast.AST) -> bool:
        while isinstance(node, ast.Call) and node.args:  # str(cmux)
            node = node.args[0]
        name = getattr(node, "id", getattr(node, "attr", ""))
        return "cmux" in name.lower() or bool(PROGRAM_TEXT.fullmatch(word(node)))

    def direct(node: ast.AST) -> bool:
        listed = isinstance(node, (ast.List, ast.Tuple))
        items = node.elts if listed else node.args if isinstance(node, ast.Call) else []
        words = [word(item) for item in items]
        if listed and (set(words) & set(SINGLE) or set(zip(words, words[1:])) & set(PAIRS)):
            return True
        if isinstance(node, ast.List) and items and program(items[0]):
            return True
        if any(program(item) and after in WORDS for item, after in zip(items, words[1:])):
            return True
        if not isinstance(node, ast.Call):
            return False
        name = getattr(node.func, "id", getattr(node.func, "attr", ""))
        lines = [*node.args[:1], getattr(node.func, "value", None)]  # run(line), line.split()
        return name in RUNNERS and any(command_line(line) for line in lines)

    def command_line(node: ast.AST | None) -> bool:
        text = word(node)
        if isinstance(node, ast.JoinedStr):
            text = "".join(
                word(part) or ("cmux" if program(part.value) else "x") for part in node.values
            )
        return bool(COMMAND_LINE.search(text))

    return sorted({node.lineno for node in ast.walk(ast.parse(text)) if direct(node)})


def script_language(path: str, text: str) -> str | None:
    """shell, python, None for a file that is no script, or the interpreter line."""
    first = text.split("\n", 1)[0]
    if path.endswith(".py") or re.match(r"#!.*\bpython[\d.]*\b", first):
        return "python"
    if path.endswith(".sh") or re.match(r"#!.*\b(?:ba|da|z)?sh\b", first):
        return "shell"
    return first if first.startswith("#!") else None


def is_test(path: str) -> bool:
    parts = path.split("/")
    return "tests" in parts or parts[-1].startswith(("test-", "test_"))


def direct_calls_of_the_part(root: Path) -> tuple[set[str], list[str]]:
    """The scripts searched, and what is wrong in the files the manifest lists."""
    searched, wrong = set(), []
    for path in (root / MANIFEST).read_text(encoding="utf-8").splitlines():
        try:
            data = (root / path).read_bytes()
            if path in CALLS_FILES or is_test(path):
                continue
            text = data.decode("utf-8")
        except (OSError, UnicodeError) as exc:
            wrong.append(f"{path}: listed and cannot be read ({type(exc).__name__})")
            continue
        language = script_language(path, text)
        if language is None:
            continue
        searched.add(path)
        if language not in ("shell", "python"):
            wrong.append(f"{path}: script in a language this test cannot search ({language})")
            continue
        try:
            lines = (shell_direct_calls if language == "shell" else python_direct_calls)(text)
        except (SyntaxError, ValueError) as exc:
            wrong.append(f"{path}: listed and cannot be parsed ({type(exc).__name__})")
            continue
        wrong.extend(f"{path}:{line}: direct cmux call outside the calls files" for line in lines)
    return searched, wrong


def test_the_part_makes_no_direct_cmux_call_outside_the_calls_files() -> None:
    listed = set((ROOT / MANIFEST).read_text(encoding="utf-8").splitlines())
    assert CALLS_FILES <= listed
    searched, wrong = direct_calls_of_the_part(ROOT)
    assert {f"scripts/{caller}" for caller in CALLERS} <= searched
    assert wrong == []


@pytest.mark.parametrize("line", [
    'cmux workspace list',
    '  if ! "$cmux_bin" send-key --surface "$surface" enter; then',
    'out=$("$cmux_bin" "$@" 2>&1) || rc=$?',
    '"${CMUX_BIN:-cmux}" send --workspace "$ws" -- "$text"',
    '"${bin:-/opt/bin/cmux}" ping',
    'A=1 timeout 5 /opt/bin/cmux ping',
    'retire_run "$cmux_bin" --id-format both workspace list',
    'retire_run "$cmux_bin" surface focus "$surface"',
    'retire_run cmux send --workspace "$ws" -- hello',
    'args=("$cmux_bin" close-workspace --workspace "$ws")',
    'set -- "$cmd_bin" close-surface --surface "$uuid"',
    '"$program" send --workspace "$ws" -- "$text"',
    '"$program" workspace list',
    'retire_run "$cmux_bin" \\\n  close-workspace --workspace "$ws"',
    'subprocess.run([cmux, "ping"])',
    "}' | cmux ping 'a word'",
    'retire_run "$cmux_bin" "workspace" "list"',
    'retire_run "$cmux_bin" "surface" focus "$surface"',
    "retire_run cmux 'surface' focus",
    '"$program" "read-screen" --surface "$surface"',
    '"$program" "send" "--workspace" "$ws"',
    "\"$program\" 'workspace' 'list'",
    '"$program" "--id-format" both "list-workspaces"',
    '"/Applications/a directory/cmux" ping',
    "retire_run '/Applications/a directory/cmux' surface focus",
    'subprocess.run(["timeout", "10", cmux, "send", "--workspace", ws])',
    'subprocess.run(["/Applications/a directory/cmux", "ping"])',
    "printf 'run([\"cmux\", \"ping\"])' | python3",
    "printf '%s' 'a' >&2; cmux ping",
    'printf \'%s\' "$(cmux ping)"',
    "echo ' # '; cmux ping",
    "of the text # last'; cmux send --workspace \"$ws\"",
    'x="$(f "a # b")"; cmux ping "c"',
    "printf 'run([\"cmux\", \"ping\"])' 2>&1 | python3",
    'printf \'%s\' "`cmux ping`"',
    """{ printf 'run(["cmux", "ping"])'; } | python3""",
    """(echo 'run(["cmux", "ping"])') 2>&1 | python3""",
    """if true; then printf 'run(["cmux", "ping"])'; fi | python3""",
    "printf 'cmux ping' | sh",
    "printf 'true\\ncmux ping\\n' 2>&1 | bash",
    "printf 'cmux ping' |& sh",
    "printf 'cmux ping' |\n  sh",
    "printf 'cmux ping' | env bash",
    "printf 'cmux ping' | /bin/sh",
    "{ printf 'cmux ping'; } \\\n  | sh",
    "printf 'cmux ping' | \\\n  sh",
    """{ printf 'run(["cmux", "ping"])'; } \\\n  | python3""",
    """{ printf 'run(["cmux", "ping"])'; } 2>&1 \\\n  | python3""",
    """{ printf 'run(["cmux", "ping"])'; \\\n  } | python3""",
])
def test_a_direct_shell_call_is_found(line: str) -> None:
    assert shell_direct_calls(f"first=1\n{line}\nlast=1\n") == [2]


@pytest.mark.parametrize("line", [
    'cmux_build cmux_call_send_key "$cmux_bin" surface "$surface" enter',
    '"${cmux_call[@]}" || return 1',
    'close_cmd=$(shell_line "${cmux_call[@]}")',
    '# cmux send --workspace "$ws" types the text',
    "printf 'cmux send to %s failed\\n' \"$target\" >&2",
    'refuse "cmux send to $target failed"',
    "  printf 'unknown; if cmux refuses the close, run it again\\n' >&2",
    'python3 "$watcher" --cmux "$cmux_bin" --workspace "$ws"',
    'cmux_bin=cmux',
    '[ -n "$cmux_bin" ] || exit 2',
    '# subprocess.run(["cmux", "ping"])',
    'shift  # subprocess.run(["cmux", "ping"])',
    'shift  # then cmux send types the text',
    'printf "subprocess.run([cmux, 1])\\n"',
    """echo 'run(["cmux", "ping"])' >&2""",
    """[ -n "$1" ] || { printf 'run(["cmux", "ping"])\\n' || exit 2; }""",
    """printf 'first\nrun(["cmux", "ping"])\n'""",
    """if true; then printf 'run(["cmux", "ping"])'; fi""",
    """printf '%s' \\\n  'run(["cmux", "ping"])'""",
    r'printf "a \"b\" run([cmux, 1])"',
    r'f \"  # then cmux send types the text',
    'refuse "unknown; if cmux refuses the close, run it again"',
    """{ printf 'run(["cmux", "ping"])'; } || exit 2""",
    "printf 'cmux ping' || sh cleanup",
    "printf 'cmux ping' | sh-quote",
])
def test_a_shell_line_that_makes_no_direct_call_is_left_alone(line: str) -> None:
    assert shell_direct_calls(line + "\n") == []


def test_printed_lines_still_count_in_the_line_number() -> None:
    assert shell_direct_calls("printf 'a\nb'\ncmux ping\n") == [3]


@pytest.mark.parametrize("line", [
    'run(["cmux", "ping"])',
    'run([args.cmux, *rest])',
    'run([str(cmux), "ping"])',
    'run(["/opt/bin/cmux"] + rest)',
    'run([program, "read-screen", "--surface", surface])',
    'run((program, "--id-format", "both", "workspace", "list"))',
    'run((cmux, "send", "--workspace", ws))',
    'spawn(cmux, "send", "--workspace", ws)',
    'os.system("cmux send --workspace workspace:7 hello")',
    'os.system(f"{cmux} send --workspace {ws} hello")',
    'run("cmux workspace list".split())',
    'run(["timeout", "10", cmux, "send", "--workspace", ws, "--", "x"])',
    'run([*prefix, cmux_bin, "send", "--workspace", ws])',
    'run(("timeout", "10", "cmux", "send", "--workspace", ws))',
    'spawn("timeout", "10", cmux, "send", "--workspace", ws)',
    'run(["/Applications/a directory/cmux", "ping"])',
    'os.system("timeout 10 cmux send --workspace workspace:7 hello")',
    'os.system("\'/Applications/a directory/cmux\' \'send\' hello")',
])
def test_a_direct_python_call_is_found(line: str) -> None:
    assert python_direct_calls(f"first = 1\n{line}\n") == [2]


@pytest.mark.parametrize("line", [
    'run(cmux_call_read_screen(cmux, option, target, 200))',
    'build("cmux", *placeholders)',
    'parser.add_argument("--cmux", default="cmux")',
    'run([sys.executable, "watch-pane-prompt.py", "--cmux", cmux])',
    'print("the cmux send failed")',
    'fail("cmux workspace list")',
    'fail(f"cmux workspace list: {error}")',
    '# run(["cmux", "ping"])',
])
def test_a_python_line_that_makes_no_direct_call_is_left_alone(line: str) -> None:
    assert python_direct_calls(line + "\n") == []


@pytest.mark.parametrize(("name", "content", "wrong"), [
    ("scripts/gone.sh", None, "listed and cannot be read (FileNotFoundError)"),
    ("scripts/bytes.md", b"\xff\n", "listed and cannot be read (UnicodeDecodeError)"),
    ("scripts/tests/gone.py", None, "listed and cannot be read (FileNotFoundError)"),
    ("scripts/broken.py", b"def (\n", "listed and cannot be parsed (SyntaxError)"),
    ("scripts/other", b"#!/usr/bin/env ruby\n",
     "script in a language this test cannot search (#!/usr/bin/env ruby)"),
    ("scripts/called", b"#!/usr/bin/env bash\ncmux ping\n", None),
])
def test_a_listed_file_that_cannot_be_searched_fails(
    tmp_path: Path, name: str, content: bytes | None, wrong: str | None
) -> None:
    (tmp_path / MANIFEST).write_text(f"{name}\n", encoding="utf-8")
    (tmp_path / name).parent.mkdir(parents=True)
    if content is not None:
        (tmp_path / name).write_bytes(content)
    expected = f"{name}: {wrong}" if wrong else f"{name}:2: direct cmux call outside the calls files"
    assert direct_calls_of_the_part(tmp_path)[1] == [expected]


def test_the_readme_names_the_cmux_version_the_calls_files_are_written_for() -> None:
    versions = {
        re.search(r"The cmux (\d+\.\d+) calls", path.read_text(encoding="utf-8"))[1]
        for path in (SHELL_CALLS, PYTHON_CALLS)
    }
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert set(re.findall(r"cmux (\d+\.\d+)", readme)) == versions
    assert len(versions) == 1
