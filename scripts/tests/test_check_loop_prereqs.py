"""scripts/check-loop-prereqs.py with fake tools on PATH and a temporary HOME.

No real login, configuration or pin file is read. Every tool the command can
start is a fake in the test's own folder, PATH holds nothing else, and the
fake python3 answers for this checkout's own scripts instead of running them.
It hands only the ``-c`` probes to the interpreter running this test. The tests
that do run the engine check and the path resolver give them a temporary HOME
and configuration folder.

What the command says of the ledger plugin and the database is compared with
what the review gate itself does. The gate is imported here, never by the
command.
"""
from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts" / "check-loop-prereqs.py"
ACCOUNT, REPO = "example-walker", "example-owner/example-repo"
OPTIONS = ("--github-account", ACCOUNT, "--target-repo", REPO)
CONFIG_LINE = "NOT CHECKED: launcher config files"
HOOK_ARGV = ["-I", "-B", str(ROOT / "skills/orchestrate/managed_hook_prereq.py"),
             "--harness", "claude", "--project-dir", str(ROOT)]
ENGINE_ARGV = ["-I", "-B", str(ROOT / "scripts/lane_engine.py"), "check"]
ROOT_ARGV = ["-I", "-B", str(ROOT / "skills/session-handoff/harness_paths.py"), "--json"]
ENGINE_OK = "lane_engine=ok adapter=/adapter.json revision=" + "a" * 40 + "\n"
API = ["api", "--hostname", "github.com"]
SECRET = "do-not-print-this"
OPTIONAL = {"sot_path": "the wave file", "calibration_sot": "the calibration file",
            "needs_you_path": "the needs-you file", "autonomy_adr": "the autonomy decision record",
            "model_routing_standard": "the model-routing file that seats are told to read"}
TRUST = ("trust_ladder_standard", "trust_grants_standard")
RESOLVED_FILES = (*OPTIONAL, *TRUST, "delegation_loop_standard")
ROOT_FOUND = ("skills/session-handoff/harness_paths.py resolves its paths with the environment given "
              "here, and what they name is there")
ROOT_LIMIT = (" (the memory index, the close's report folder and what the files hold are not "
              "checked)")
DATABASE = b"SQLite format 3\x00" + b"\x00" * 84

FAKE = """#!{python} -IB
import json, os, sys
base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
name, argv = os.path.basename(__file__), sys.argv[1:]
with open(os.path.join(base, "calls"), "a") as log:
    log.write(json.dumps([name, argv, os.isatty(0), sys.stdin.read()]) + "\\n")
with open(os.path.join(base, "answers", name)) as answers:
    for known, status, output in json.load(answers):
        if known == argv:
            sys.stdout.buffer.write(output.encode("utf-8"))
            sys.stdout.flush()
            sys.stderr.write("{secret}")
            sys.exit(status)
if name == "python3" and argv[:3] == ["-I", "-B", "-c"]:
    os.execv(sys.executable, [sys.executable] + argv)
sys.exit(97)
"""


def load(name="check_loop_prereqs", path=COMMAND):
    """The command, or another script, as a module, leaving no bytecode and no setting behind."""
    before = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # a dataclass looks its own module up there
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = before
    return module


prereqs = load()

loader = load("prereqs_test_review_gate_loader", ROOT / "skills/_lib/review_gate_loader.py")
rg = loader.load_review_gate()
ledger_records = rg.ledger_records
ledger_runtime = rg.ledger_runtime
store = rg.store
DatabasePaths = rg.records.DatabasePaths
Refusal = rg.refusal.Refusal

from test_lane_engine_identity import declare_scratch_engine  # noqa: E402

# The two checks that the test's own folder, a temporary one, always fails.
TEMPORARY = {"ledger", "ledger-db"}


@pytest.fixture(autouse=True)
def temporary_home(tmp_path, monkeypatch):
    """No check run inside this process looks in the real home folder."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for name in ("HARNESS_ROOT", "HARNESS_CORE_STANDARDS"):
        monkeypatch.delenv(name, raising=False)


def gate_versions():
    """The gate's accepted versions, read here without the command's own reader."""
    text = (ROOT / "skills/_lib/review_gate/ledger_runtime.py").read_text(encoding="utf-8")
    listed = re.findall(r"^SUPPORTED_VERSIONS = frozenset\(\{(.*?)\}\)", text, re.M | re.S)
    assert len(listed) == 1
    return re.findall(r'"([^"]+)"', listed[0])


def write_manifest(plugin, **values):
    (plugin / ".claude-plugin" / "plugin.json").write_text(json.dumps(values))


def write_package(plugin, version):
    (plugin / "ledger" / "__init__.py").write_text(f'__version__ = "{version}"\n')


def make_plugin(plugin):
    """A complete ledger-hooks plugin of a version the gate accepts."""
    for name in (".claude-plugin", "bin", "ledger"):
        (plugin / name).mkdir(parents=True)
    plugin.chmod(0o755)
    command = plugin / "bin" / "ledger"
    command.write_text("#!/bin/sh\nexit 97\n")
    command.chmod(0o755)
    write_manifest(plugin, name="ledger-hooks", version=gate_versions()[0])
    write_package(plugin, gate_versions()[0])


def make_store(folder):
    """A folder with a database the gate accepts."""
    folder.mkdir(parents=True)
    folder.chmod(0o755)
    (folder / "ledger.db").write_bytes(DATABASE)
    (folder / "ledger.db").chmod(0o644)


class Account:
    """A complete setup in a temporary folder; a test takes one thing away."""

    def __init__(self, base):
        self.base = base
        self.bin = base / "bin"
        self.user_folder = base / "account"
        self.plugin = base / "plugins" / "ledger-hooks"
        for folder in (self.bin, self.user_folder, base / "answers"):
            folder.mkdir(parents=True)
        self.answers = {
            "bash": [],
            "cmux": [],
            "git": [[["config", "--get", "user.name"], 0, "Example Walker\n"],
                    [["config", "--get", "user.email"], 0, "walker@example.com\n"]],
            "gh": [[API + ["user"], 0, json.dumps({"login": ACCOUNT, "bio": SECRET})],
                   [API + ["repos/" + REPO], 0, json.dumps(self.repository())]],
            "codex": [[["login", "status"], 0, SECRET]],
            "claude": [[["auth", "status"], 0, json.dumps({"loggedIn": True, "email": SECRET})]],
            "omp": [[["usage"], 0, "Usage\nOpenai Codex \u2014 1 account " + SECRET + "\n"]],
            "python3": [[HOOK_ARGV, 0, SECRET], [ENGINE_ARGV, 0, ENGINE_OK],
                        [ROOT_ARGV, 0, json.dumps(self.harness_paths())]],
        }
        for name in self.answers:
            self.tool(name)
        make_plugin(self.plugin)
        (self.bin / "ledger").symlink_to(self.plugin / "bin" / "ledger")
        (self.user_folder / "claude-toolkit").symlink_to(ROOT)
        make_store(base / "store")
        self.database = base / "store" / "ledger.db"
        self.environment = {
            "PATH": str(self.bin), "HOME": str(self.user_folder), "TMPDIR": str(base),
            "XDG_CONFIG_HOME": str(self.user_folder / "config"),
            "LEDGER_DB": str(self.database),
        }

    def harness_paths(self, **changes):
        """What the resolver prints for a root that holds all but a memory index."""
        root = self.base / "root"
        root.mkdir(exist_ok=True)
        files = {key: str(root / key) for key in RESOLVED_FILES}
        for path in files.values():
            Path(path).write_text("")
        return {"harness_root": str(root), **files,
                "memory_index": "/no-such-folder/" + SECRET, **changes}

    @staticmethod
    def repository(**changes):
        return {"full_name": REPO, "archived": False, "permissions": {"push": True}, **changes}

    def tool(self, name):
        path = self.bin / name
        path.write_text(FAKE.format(python=sys.executable, secret=SECRET), encoding="utf-8")
        path.chmod(0o755)

    def answer(self, tool, argv, status, output):
        table = [row for row in self.answers[tool] if row[0] != argv]
        self.answers[tool] = table + [[argv, status, output]]

    def run(self, *arguments):
        for name, table in self.answers.items():
            (self.base / "answers" / name).write_text(json.dumps(table))
        return subprocess.run([sys.executable, str(COMMAND), *arguments], env=self.environment,
                              cwd=self.base, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=120)

    def calls(self):
        log = self.base / "calls"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture
def account(tmp_path):
    return Account(tmp_path)


def gaps_of(done):
    """The checks with a GAP; every line of the output has its place and form."""
    lines = done.stdout.splitlines()
    assert len(lines) == 12, done.stdout + done.stderr
    assert lines[7] == CONFIG_LINE
    names = [re.fullmatch(r"(?:PASS|GAP|NOTE) ([a-z-]+): .+", line) for line in lines]
    assert [match and match[1] for match in names] == [
        "tools", "pyyaml", "github", "logins", "ledger", "ledger-db", "hook", None, "cmux",
        "loop-folder", "second-family", "harness-root"]
    assert done.stderr == ""
    return {match[1] for match in names if match and match[0].startswith("GAP ")}


# --- the whole command ----------------------------------------------------

def test_complete_setup_passes_all_but_the_two_under_a_temporary_root(account):
    done = account.run(*OPTIONS)
    assert done.stdout.splitlines() == [
        "PASS tools: bash, git, gh, claude, codex, omp and python3 are on PATH, and "
        "python3 is 3.13 or later with os.waitid",
        "PASS pyyaml: python3 -I imports PyYAML",
        "PASS github: gh is logged in as the account given, the account can write to the target "
        "repository (the token's own scope is not checked), and git has a user name and email",
        "PASS logins: codex and claude report a login, and omp shows a Codex pool",
        "GAP ledger: the ledger-hooks plugin folder overlaps a temporary root",
        "GAP ledger-db: LEDGER_DB is under a temporary root; documents folder: NOT CHECKED",
        "PASS hook: skills/orchestrate/managed_hook_prereq.py exited 0 for a Claude driver in this "
        "checkout (whether the hook fires, another project's settings and unattended runs are not "
        "checked)",
        CONFIG_LINE,
        "PASS cmux: cmux is on PATH",
        "PASS loop-folder: the loop's text names the fixed folder ~/claude-toolkit, which is a "
        "symbolic link to this checkout",
        "PASS second-family: scripts/lane_engine.py check exited 0 and printed one lane_engine=ok "
        "line (no engine was started: its version, its login, the further checks that a launch "
        "makes and whether a review works are not checked)",
        "PASS harness-root: " + ROOT_FOUND + ROOT_LIMIT,
    ]
    assert done.returncode == 1
    assert done.stderr == ""


@pytest.mark.parametrize("line, check, limit", [
    (2, "github", " the account can write to the target repository (the token's own scope is not "
                  "checked), "),
    (6, "hook", " exited 0 for a Claude driver in this checkout (whether the hook fires, another "
                "project's settings and unattended runs are not checked)"),
    (10, "second-family", " exited 0 and printed one lane_engine=ok line (no engine was started: "
                          "its version, its login, the further checks that a launch makes and "
                          "whether a review works are not checked)"),
    (11, "harness-root", ROOT_LIMIT),
])
def test_a_pass_names_what_it_does_not_show(account, line, check, limit):
    printed = account.run(*OPTIONS).stdout.splitlines()[line]
    assert printed.startswith("PASS " + check + ": ")
    assert limit in printed


def test_no_probe_output_or_input_value_is_printed(account):
    account.environment["LEDGER_DB"] = "/no-such-folder/" + SECRET
    done = account.run(*OPTIONS)
    for value in (SECRET, ACCOUNT, REPO, "Example Walker", "walker@example.com", str(account.base)):
        assert value not in done.stdout + done.stderr


def test_the_command_writes_nothing_and_asks_nothing(account):
    account.run(*OPTIONS)
    log = account.base / "calls"

    def files():
        return {str(path): path.read_bytes() for path in account.base.rglob("*")
                if path.is_file() and path != log}

    before = files()
    account.run(*OPTIONS)
    assert files() == before
    assert all(terminal is False and given == "" for _, _, terminal, given in account.calls())
    assert not [call for call in account.calls() if call[0] in ("bash", "cmux")]


def test_an_empty_account_still_gets_every_line(account):
    account.environment = {"PATH": "", "HOME": str(account.user_folder)}
    (account.user_folder / "claude-toolkit").unlink()
    done = account.run()
    assert gaps_of(done) == {"tools", "pyyaml", "github", "logins", "ledger", "ledger-db", "hook",
                             "loop-folder", "second-family", "harness-root"}
    assert done.stdout.splitlines()[8].startswith("NOTE cmux: ")
    assert done.returncode == 1


def test_a_check_that_fails_unexpectedly_is_a_gap_and_the_rest_still_run(monkeypatch, capsys):
    monkeypatch.setenv("PATH", "")

    def broken():
        raise RuntimeError(SECRET)

    monkeypatch.setattr(prereqs, "check_tools", broken)
    assert prereqs.main([]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "GAP tools: the check could not be completed"
    assert len(lines) == 12


# --- one thing missing ----------------------------------------------------

def missing_tool(name):
    return lambda account: (account.bin / name).unlink()


def answering(tool, argv, status, output):
    return lambda account: account.answer(tool, argv, status, output)


def repository(**changes):
    return answering("gh", API + ["repos/" + REPO], 0, json.dumps(Account.repository(**changes)))


def pool(text):
    return answering("omp", ["usage"], 0, text)


def engine(status, output):
    return answering("python3", ENGINE_ARGV, status, output)


def harness(status=0, **changes):
    return lambda account: account.answer(
        "python3", ROOT_ARGV, status, json.dumps(account.harness_paths(**changes)))


ONE_MISSING = {
    "bash": (missing_tool("bash"), {"tools"}),
    "git": (missing_tool("git"), {"tools", "github"}),
    "gh": (missing_tool("gh"), {"tools", "github"}),
    "claude": (missing_tool("claude"), {"tools", "logins"}),
    "codex": (missing_tool("codex"), {"tools", "logins"}),
    "omp": (missing_tool("omp"), {"tools", "logins"}),
    "python3": (missing_tool("python3"),
                {"tools", "pyyaml", "hook", "second-family", "harness-root"}),
    "old python3": (answering("python3", ["-I", "-B", "-c", prereqs.PYTHON_PROBE], 0, "old\n"),
                    {"tools"}),
    "silent python3": (answering("python3", ["-I", "-B", "-c", prereqs.PYTHON_PROBE], 0, ""),
                       {"tools"}),
    "pyyaml": (answering("python3", ["-I", "-B", "-c", prereqs.YAML_PROBE], 1, ""), {"pyyaml"}),
    "another yaml": (answering("python3", ["-I", "-B", "-c", prereqs.YAML_PROBE], 0, "other\n"),
                     {"pyyaml"}),
    "another account": (answering("gh", API + ["user"], 0, '{"login": "someone-else"}'), {"github"}),
    "no gh login": (answering("gh", API + ["user"], 1, json.dumps({"login": ACCOUNT})), {"github"}),
    "gh prints no JSON": (answering("gh", API + ["user"], 0, ACCOUNT), {"github"}),
    "read only": (repository(permissions={"push": False}), {"github"}),
    "no permissions": (repository(permissions=None), {"github"}),
    "archived": (repository(archived=True), {"github"}),
    "another repository": (repository(full_name="example-owner/other"), {"github"}),
    "no user name": (answering("git", ["config", "--get", "user.name"], 1, ""), {"github"}),
    "blank user email": (answering("git", ["config", "--get", "user.email"], 0, " \n"), {"github"}),
    "codex login": (answering("codex", ["login", "status"], 1, ""), {"logins"}),
    "claude login": (answering("claude", ["auth", "status"], 0, '{"loggedIn": false}'), {"logins"}),
    "claude says 1": (answering("claude", ["auth", "status"], 0, '{"loggedIn": 1}'), {"logins"}),
    "claude fails": (answering("claude", ["auth", "status"], 1, '{"loggedIn": true}'), {"logins"}),
    "claude list": (answering("claude", ["auth", "status"], 0, '[{"loggedIn": true}]'), {"logins"}),
    "no pool": (pool("Usage\n"), {"logins"}),
    "pool of none": (pool("Openai Codex \u2014 0 account\n"), {"logins"}),
    "indented pool": (pool("  Openai Codex \u2014 1 account\n"), {"logins"}),
    "hyphen pool": (pool("Openai Codex - 1 account\n"), {"logins"}),
    "omp fails": (answering("omp", ["usage"], 1, "Openai Codex \u2014 1 account\n"), {"logins"}),
    "hook": (answering("python3", HOOK_ARGV, 2, "managed_hook_ready\n"), {"hook"}),
    "engine check fails": (engine(2, ENGINE_OK), {"second-family"}),
    "engine check is silent": (engine(0, ""), {"second-family"}),
    "engine check says little": (engine(0, "lane_engine=ok\n"), {"second-family"}),
    "engine check says more": (engine(0, ENGINE_OK + "more\n"), {"second-family"}),
    "resolver fails": (harness(status=2), {"harness-root"}),
    "resolver prints no JSON": (answering("python3", ROOT_ARGV, 0, "/root\n"), {"harness-root"}),
    "no root": (answering("python3", ROOT_ARGV, 0, "{}"), {"harness-root"}),
    "root not there": (harness(harness_root="/no-such-folder"), {"harness-root"}),
    "root is a file": (harness(harness_root=str(COMMAND)), {"harness-root"}),
    "resolved file not there": (harness(delegation_loop_standard="/no-such-folder/x.md"),
                                {"harness-root"}),
    "resolved path relative": (harness(sot_path="etc"), {"harness-root"}),
    "resolved path no text": (harness(sot_path=None), {"harness-root"}),
}


@pytest.mark.parametrize("case", ONE_MISSING)
def test_one_missing_thing_is_a_gap_of_its_own_checks_only(account, case):
    change, expected = ONE_MISSING[case]
    change(account)
    done = account.run(*OPTIONS)
    assert gaps_of(done) == expected | TEMPORARY
    assert done.returncode == 1


def test_an_absent_wave_and_calibration_file_are_a_note(account):
    harness(sot_path="/no-such-folder/" + SECRET,
            calibration_sot="/no-such-folder/" + SECRET)(account)
    done = account.run(*OPTIONS)
    assert gaps_of(done) == TEMPORARY
    assert done.stdout.splitlines()[11] == (
        "NOTE harness-root: " + ROOT_FOUND + ", except for optional files that are not there or not "
        "set: the wave file, the calibration file" + ROOT_LIMIT)
    assert SECRET not in done.stdout


def test_an_absent_needs_you_file_alone_is_a_note(account):
    harness(needs_you_path="/no-such-folder/" + SECRET)(account)
    done = account.run(*OPTIONS)
    assert gaps_of(done) == TEMPORARY
    assert done.stdout.splitlines()[11] == (
        "NOTE harness-root: " + ROOT_FOUND + ", except for optional files that are not there or not "
        "set: the needs-you file" + ROOT_LIMIT)


def test_an_absent_model_routing_file_alone_is_a_note_that_names_it(account):
    harness(model_routing_standard="/no-such-folder/" + SECRET)(account)
    done = account.run(*OPTIONS)
    assert gaps_of(done) == TEMPORARY
    assert done.stdout.splitlines()[11] == (
        "NOTE harness-root: " + ROOT_FOUND + ", except for optional files that are not there or not "
        "set: the model-routing file that seats are told to read" + ROOT_LIMIT)


def test_a_missing_loop_folder_is_a_gap_of_its_own_check_only(account):
    (account.user_folder / "claude-toolkit").unlink()
    done = account.run(*OPTIONS)
    assert gaps_of(done) == {"loop-folder"} | TEMPORARY
    assert done.returncode == 1


def test_missing_cmux_is_a_note(account):
    (account.bin / "cmux").unlink()
    done = account.run(*OPTIONS)
    assert gaps_of(done) == TEMPORARY
    assert done.stdout.splitlines()[8] == "NOTE cmux: cmux is not on PATH; only seats need it"


@pytest.mark.parametrize("given, reason", [
    ((), "--github-account was not given; --target-repo was not given"),
    (OPTIONS[:2], "--target-repo was not given"),
    (OPTIONS[2:], "--github-account was not given"),
])
def test_an_option_left_out_is_a_gap_whoever_is_logged_in(account, given, reason):
    done = account.run(*given)
    assert done.stdout.splitlines()[2] == "GAP github: " + reason
    assert gaps_of(done) == {"github"} | TEMPORARY


def test_more_accounts_and_more_text_are_a_pool(account):
    pool("Openai Codex \u2014 12 accounts (two seats)\n")(account)
    assert gaps_of(account.run(*OPTIONS)) == TEMPORARY


@pytest.mark.parametrize("entry", ["", "bin"])
def test_a_tool_found_through_a_relative_path_entry_does_not_count(account, monkeypatch, entry):
    monkeypatch.chdir(account.bin if entry == "" else account.base)
    monkeypatch.setenv("PATH", entry + os.pathsep)
    assert prereqs.find_tool("bash") is None


def test_the_python_probe_wants_the_version_and_the_call(monkeypatch):
    def answer():
        with contextlib.redirect_stdout(io.StringIO()) as out:
            exec(prereqs.PYTHON_PROBE, {})
        return out.getvalue()

    monkeypatch.setattr(sys, "version_info", (3, 13, 0))
    monkeypatch.setattr(os, "waitid", None, raising=False)
    assert answer() == "ready\n"
    monkeypatch.setattr(sys, "version_info", (3, 12, 9))
    assert answer() == "old\n"
    monkeypatch.setattr(sys, "version_info", (3, 13, 0))
    monkeypatch.delattr(os, "waitid")
    assert answer() == "old\n"


def test_git_is_asked_outside_every_repository(account, monkeypatch):
    seen = []

    def probe(argv, environment):
        seen.append((argv[1:], environment))
        return 0, b"value\n"

    monkeypatch.setenv("PATH", str(account.bin))
    monkeypatch.setenv("GIT_DIR", str(account.base))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "0")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setattr(prereqs, "run_probe", probe)
    assert prereqs.git_setting("user.name")
    ((argv, environment),) = seen
    assert argv == ["config", "--get", "user.name"]
    assert [key for key in environment if key.startswith("GIT_")] == ["GIT_CONFIG_GLOBAL"]


def test_probes_run_at_the_filesystem_root(tmp_path):
    script = tmp_path / "where"
    script.write_text("#!/bin/sh\npwd\n")
    script.chmod(0o755)
    assert prereqs.run_probe([str(script)]) == (0, b"/\n")


@pytest.mark.parametrize("body", [
    "echo $$ > pid\nexec /bin/sleep 60",       # never answers
    "/bin/sleep 60 &\necho $! > pid\nexit 0",  # exits 0, but a child holds the output open
])
def test_a_probe_past_its_time_limit_is_stopped(tmp_path, monkeypatch, body):
    script = tmp_path / "slow"
    script.write_text("#!/bin/sh\n" + body.replace("pid", f"'{tmp_path}/pid'") + "\n")
    script.chmod(0o755)
    monkeypatch.setattr(prereqs, "PROBE_SECONDS", 1)
    started = time.monotonic()
    assert prereqs.run_probe([str(script)]) is None
    assert time.monotonic() - started < 20
    process = int((tmp_path / "pid").read_text())
    while time.monotonic() - started < 20:
        try:
            os.kill(process, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    raise AssertionError("the probe's process is still running")


def test_a_probe_with_too_much_output_is_not_recognised(tmp_path, monkeypatch):
    script = tmp_path / "loud"
    script.write_text("#!/bin/sh\necho 0123456789\n")
    script.chmod(0o755)
    monkeypatch.setattr(prereqs, "OUTPUT_LIMIT", 5)
    assert prereqs.run_probe([str(script)]) is None


# --- where the review gate lets a folder be -------------------------------

class Place:
    """A folder of its own two levels down, with the roots each reader is given."""

    def __init__(self, base, name, make):
        self.base = base
        self.folder = base / "area" / name
        make(self.folder)
        self.temporary, self.sandbox = [], []

    @property
    def roots(self):
        return [str(root) for root in self.temporary], [str(root) for root in self.sandbox]

    def move_under(self, name):
        target = self.folder.parent / name
        target.mkdir()
        self.folder = self.folder.rename(target / self.folder.name)

    def gate(self):
        """The gate's own check, given the same roots."""
        check = store.StoreCheck("", "", environ={"PYTHONPATH": str(self.folder)},
                                 gettempdir=lambda: "")
        check.temp_roots, check.sandbox_roots = lambda: self.roots[0], lambda: self.roots[1]
        return check


@pytest.fixture
def bounded(tmp_path, monkeypatch):
    """Nothing above the test's own folder is looked at, by either reader."""
    def within(lineage):
        return lambda path: [each for each in lineage(path) if each.startswith(str(tmp_path))]

    monkeypatch.setattr(prereqs, "lineage", within(prereqs.lineage))
    monkeypatch.setattr(store, "_lineage", within(store._lineage))
    yield tmp_path
    for closed in tmp_path.rglob("closed"):
        closed.chmod(0o755)  # so that pytest can remove it


@pytest.fixture
def plugin(bounded):
    return Place(bounded, "plugin", make_plugin)


@pytest.fixture
def database(bounded):
    return Place(bounded, "store", make_store)


def refusal_of(call, *arguments):
    """The name the gate refuses with, or None when it does not."""
    try:
        call(*arguments)
    except Refusal as refusal:
        return refusal.name
    return None


def use(place, monkeypatch):
    """Let the whole check see ``place`` with the roots it is given."""
    monkeypatch.setattr(prereqs, "temporary_roots", lambda: place.roots[0])
    monkeypatch.setattr(prereqs, "sandbox_roots", lambda: place.roots[1], raising=False)
    monkeypatch.setenv("PATH", str(place.folder / "bin"))
    monkeypatch.setenv("LEDGER_DB", str(place.folder / "ledger.db"))


def holding(*names):
    """A file or, with a final slash, a folder made below the folder judged."""
    def change(place):
        for name in names:
            path = place.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.mkdir() if name.endswith("/") else path.write_text("")
    return change


def beside(*names):
    def change(place):
        for name in names:
            (place.folder.parent / name).write_text("")
    return change


def registry(where, lines=None, link=False):
    """A lane root registry in the folder; ``where`` names the root it lists."""
    def change(place):
        root = place.folder.parent if where == "above" else place.folder / "lane"
        text = "path\trepo\tbranch\tcreated_at\n%s\tr\tb\tc\n" % root if lines is None else lines
        path = place.folder / "lane-roots.tsv"
        if link:
            path.symlink_to(place.base / "listed.tsv")
            path = place.base / "listed.tsv"
        path.write_text(text)
    return change


def lane_settings(where, text=None):
    def change(place):
        root = place.folder.parent if where == "above" else place.folder / "lane"
        (place.folder.parent / "one.settings.json").write_text(
            json.dumps({"sandbox": {"filesystem": {"allowWrite": ["/" + str(root)]}}})
            if text is None else text)
    return change


def linked(place):
    target = place.folder.rename(place.base / "target")
    place.folder.symlink_to(target)


def closed_below(place):
    (place.folder / "closed").mkdir()
    (place.folder / "closed").chmod(0)


def root_list(name, where):
    def change(place):
        getattr(place, name).append(
            place.folder.parent if where == "above" else place.folder / "not-there-yet")
    return change


HAND_BACK = "is, is inside or holds a hand-back folder"
OMP_FOLDER = "is, is inside or holds an .omp folder"
GIT_TREE = "is inside or holds a git tree"
GIT_FOLDER = "is inside or holds a git directory"
LANE_ROOT = "overlaps a lane root"
LANE_WRITABLE = "overlaps a folder that a lane settings file lets a lane write"
TEMP_ROOT = "overlaps a temporary root"
SANDBOX_ROOT = "overlaps a folder that the Claude sandbox lets every lane write"
NOT_PRIVATE = "is not this account's own, or others can write to it"
UNREADABLE = "could not be looked at in full"
# What is wrong with the folder, the reason given, and the gate's name for it.
FOLDER_FAULTS = {
    "in a hand back": (lambda p: p.move_under("HandBack-one"), HAND_BACK, "receipt_store_in_handback"),
    "holds a hand back": (holding("deep/handback/"), HAND_BACK, "receipt_store_in_handback"),
    "in omp": (lambda p: p.move_under(".omp"), OMP_FOLDER, "receipt_store_in_lane_root"),
    "holds omp": (holding(".omp/"), OMP_FOLDER, "receipt_store_in_lane_root"),
    "in a git tree": (beside(".git"), GIT_TREE, "receipt_store_in_lane_root"),
    "holds a git tree": (holding("deep/.git"), GIT_TREE, "receipt_store_in_lane_root"),
    "in a git directory": (beside("HEAD", "objects"), GIT_FOLDER, "receipt_store_in_lane_root"),
    "holds a git directory": (holding("deep/HEAD", "deep/objects/"), GIT_FOLDER,
                              "receipt_store_in_lane_root"),
    "in a lane root": (registry("above"), LANE_ROOT, "receipt_store_in_lane_root"),
    "holds a lane root": (registry("inside"), LANE_ROOT, "receipt_store_in_lane_root"),
    "registry header": (registry("inside", "path\n"), UNREADABLE, "receipt_store_in_lane_root"),
    "registry fields": (registry("inside", "path\trepo\tbranch\tcreated_at\n/a\tb\n"), UNREADABLE,
                        "receipt_store_in_lane_root"),
    "registry relative": (registry("inside", "path\trepo\tbranch\tcreated_at\na\tb\tc\td\n"),
                          UNREADABLE, "receipt_store_in_lane_root"),
    "registry link": (registry("inside", link=True), UNREADABLE, "receipt_store_in_lane_root"),
    "in a write root": (lane_settings("above"), LANE_WRITABLE, "receipt_store_lane_writable"),
    "holds a write root": (lane_settings("inside"), LANE_WRITABLE, "receipt_store_lane_writable"),
    "settings form": (lane_settings("inside", "{}"), UNREADABLE, "receipt_store_lane_writable"),
    "settings relative": (lane_settings(
        "inside", '{"sandbox": {"filesystem": {"allowWrite": ["a"]}}}'), UNREADABLE,
        "receipt_store_lane_writable"),
    "others can write": (lambda p: p.folder.chmod(0o775), NOT_PRIVATE, "receipt_store_permissions"),
    "link": (linked, "is a symbolic link", "receipt_store_symlink"),
    "in a temporary root": (root_list("temporary", "above"), TEMP_ROOT, "receipt_store_in_temp_root"),
    "holds a temporary root": (root_list("temporary", "inside"), TEMP_ROOT, "receipt_store_in_temp_root"),
    "in a sandbox root": (root_list("sandbox", "above"), SANDBOX_ROOT, "receipt_store_in_sandbox_root"),
    "holds a sandbox root": (root_list("sandbox", "inside"), SANDBOX_ROOT,
                             "receipt_store_in_sandbox_root"),
    "closed folder below": (closed_below, UNREADABLE, "receipt_store_unreadable"),
}


def test_a_folder_the_gate_accepts_has_no_reason_against_it(plugin, database):
    for place in (plugin, database):
        assert refusal_of(place.gate().check_root, str(place.folder)) is None
        assert prereqs.judge_folder(str(place.folder), *place.roots) == []


def test_judging_a_folder_makes_and_changes_nothing(plugin):
    def files():
        return {str(path): path.stat().st_mtime_ns for path in plugin.base.rglob("*")}

    before = files()
    assert prereqs.judge_plugin_folder(str(plugin.folder), *plugin.roots) == []
    assert files() == before


@pytest.mark.parametrize("fault", FOLDER_FAULTS)
def test_each_folder_rule_of_the_gate_has_its_own_reason(plugin, fault):
    change, reason, name = FOLDER_FAULTS[fault]
    change(plugin)
    assert refusal_of(plugin.gate().check_root, str(plugin.folder)) == name
    assert prereqs.judge_folder(str(plugin.folder), *plugin.roots) == [reason]
    assert prereqs.judge_plugin_folder(str(plugin.folder), *plugin.roots) == [
        "the ledger-hooks plugin folder " + reason]


@pytest.mark.parametrize("fault", FOLDER_FAULTS)
def test_the_ledger_check_applies_every_folder_rule(plugin, monkeypatch, fault):
    change, reason, _name = FOLDER_FAULTS[fault]
    change(plugin)
    use(plugin, monkeypatch)
    result = prereqs.check_ledger()
    assert (result.status, result.text) == ("GAP", "the ledger-hooks plugin folder " + reason)


@pytest.mark.parametrize("fault", FOLDER_FAULTS)
def test_the_database_check_applies_every_folder_rule(database, monkeypatch, fault):
    change, reason, name = FOLDER_FAULTS[fault]
    change(database)
    use(database, monkeypatch)
    assert refusal_of(database.gate().check_root, str(database.folder)) == name
    result = prereqs.check_database()
    # The judge of the path string answers first for the two rules it has.
    first = {"in a temporary root": "LEDGER_DB is under a temporary root",
             "in a git tree": "LEDGER_DB is inside a git tree"}
    assert (result.status, result.text) == (
        "GAP", first.get(fault, "the folder of LEDGER_DB " + reason))


def test_both_spellings_of_a_folder_are_judged(plugin):
    plugin.move_under("deep")
    (plugin.base / "other").mkdir()
    (plugin.base / "other" / "way").symlink_to(plugin.folder.parent)
    spelled = str(plugin.base / "other" / "way" / "plugin")
    assert prereqs.judge_folder(spelled, [], []) == []
    assert prereqs.judge_folder(spelled, [str(plugin.base / "other")], []) == [TEMP_ROOT]
    # A folder above the link's target is only above the resolved spelling.
    assert prereqs.judge_folder(spelled, [str(plugin.base / "area")], []) == [TEMP_ROOT]


@pytest.mark.parametrize("ending", ["", "/", "/.", "/./"])
def test_a_linked_folder_is_seen_behind_its_ending(plugin, ending):
    linked(plugin)
    assert prereqs.judge_folder(str(plugin.folder) + ending, [], []) == ["is a symbolic link"]


def test_a_folder_that_is_not_there_or_not_absolute_is_a_reason(plugin):
    (plugin.base / "file").write_text("")
    for name in ("absent", "file", "file/below"):
        assert prereqs.judge_folder(str(plugin.base / name), [], []) == [
            "is not a folder that can be looked at"]
    assert prereqs.judge_folder("plugin", [], []) == ["is not named by an absolute path"]


def test_a_folder_of_another_account_is_a_reason(plugin, monkeypatch):
    own = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: own + 1)
    assert prereqs.judge_folder(str(plugin.folder), [], []) == [NOT_PRIVATE]


def test_a_failed_lookup_of_a_root_is_a_reason(plugin, monkeypatch):
    real = prereqs.identity

    def denied(path):
        if path == "/a-root":
            raise PermissionError(13, "denied")
        return real(path)

    monkeypatch.setattr(prereqs, "identity", denied)
    assert prereqs.judge_folder(str(plugin.folder), ["/a-root"], []) == [UNREADABLE]


def test_the_look_below_a_folder_has_a_time_limit(plugin, monkeypatch):
    monkeypatch.setattr(prereqs, "WALK_SECONDS", -1)
    assert prereqs.judge_folder(str(plugin.folder), [], []) == [UNREADABLE]


def test_the_names_and_forms_are_the_gates():
    assert prereqs.LANE_ROOTS == store.LANE_ROOTS
    assert prereqs.LANE_ROOTS_HEADER == store.LANE_ROOTS_HEADER
    assert prereqs.LANE_SETTINGS == store.LANE_SETTINGS
    text = Path(ledger_records.__file__).read_text(encoding="utf-8")
    assert re.findall(r"if required not in (\(.*?\)):", text) == [
        json.dumps(prereqs.SECOND_FAMILIES).replace("[", "(").replace("]", ")")]


def test_the_sandbox_write_roots_are_the_gates(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    roots = prereqs.sandbox_roots()
    assert roots and roots == store.StoreCheck.shipped().sandbox_roots()
    monkeypatch.delenv("HOME")
    monkeypatch.setattr(prereqs.pwd, "getpwuid", lambda _user: type("User", (), {"pw_dir": str(tmp_path)}))
    assert prereqs.sandbox_roots() == roots


@pytest.mark.parametrize("home, listed", [
    ("/", None), ("", None), ("relative", None), (None, ""), (None, "/absolute\n"), (None, "a/../b\n"),
])
def test_sandbox_write_roots_that_cannot_be_established_are_a_gap(
        plugin, database, monkeypatch, home, listed):
    monkeypatch.setenv("HOME", str(plugin.base) if home is None else home)
    if listed is not None:
        (plugin.base / "listed").write_text(listed)
        monkeypatch.setattr(prereqs, "SANDBOX_ROOTS", str(plugin.base / "listed"))
    monkeypatch.setattr(prereqs, "temporary_roots", lambda: [])
    monkeypatch.setenv("PATH", str(plugin.folder / "bin"))
    monkeypatch.setenv("LEDGER_DB", str(database.folder / "ledger.db"))
    for result in (prereqs.check_ledger(), prereqs.check_database()):
        assert (result.status, result.text) == (
            "GAP", "the folders the Claude sandbox lets a lane write could not be read")


def test_both_checks_use_the_listed_sandbox_write_roots(plugin, database, monkeypatch):
    listed = plugin.base / ".npm" / "_logs"
    listed.mkdir(parents=True)
    for place in (plugin, database):
        place.folder = place.folder.rename(listed / place.folder.name)
    monkeypatch.setenv("HOME", str(plugin.base))
    monkeypatch.setattr(prereqs, "temporary_roots", lambda: [])
    monkeypatch.setenv("PATH", str(plugin.folder / "bin"))
    monkeypatch.setenv("LEDGER_DB", str(database.folder / "ledger.db"))
    assert prereqs.check_ledger().text == "the ledger-hooks plugin folder " + SANDBOX_ROOT
    assert prereqs.check_database().text == "the folder of LEDGER_DB " + SANDBOX_ROOT


# --- the ledger plugin ----------------------------------------------------

UNACCEPTED = "the review gate does not accept the version of the ledger-hooks plugin"
NOT_A_PLUGIN = "ledger on PATH is not from an installed ledger-hooks plugin"


def linked_package(place):
    (place.folder / "ledger").rename(place.base / "elsewhere")
    (place.folder / "ledger").symlink_to(place.base / "elsewhere")


def unaccepted_version(place):
    write_manifest(place.folder, name="ledger-hooks", version="0.0.0")
    write_package(place.folder, "0.0.0")


def imported_version(place):
    with open(place.folder / "ledger" / "__init__.py", "a") as package:
        package.write("from os import name as __version__\n")


def manifest_of(name="ledger-hooks", version=None):
    return lambda place: write_manifest(place.folder, name=name, version=version or gate_versions()[0])


# What is wrong with the plugin, the reason given, and the gate's name for it.
PLUGIN_FAULTS = {
    "no manifest": (lambda p: (p.folder / ".claude-plugin" / "plugin.json").unlink(), NOT_A_PLUGIN,
                    "ledger_plugin_missing"),
    "manifest form": (lambda p: (p.folder / ".claude-plugin" / "plugin.json").write_text("[]"),
                      NOT_A_PLUGIN, "ledger_plugin_invalid"),
    "another plugin": (manifest_of(name="other"), NOT_A_PLUGIN, "ledger_version_unsupported"),
    "unaccepted version": (unaccepted_version, UNACCEPTED, "ledger_version_unsupported"),
    "manifest version": (manifest_of(version="0.0.0"), UNACCEPTED, "ledger_version_unsupported"),
    "version prefix": (manifest_of(version=gate_versions()[0][:-1]), UNACCEPTED,
                       "ledger_version_unsupported"),
    "version list": (manifest_of(version=gate_versions()), UNACCEPTED, "ledger_version_unsupported"),
    "package version": (lambda p: write_package(p.folder, "0.0.0"), UNACCEPTED,
                        "ledger_version_unsupported"),
    "imported version": (imported_version, UNACCEPTED, "ledger_version_unsupported"),
    "no package": (lambda p: (p.folder / "ledger" / "__init__.py").unlink(),
                   "the ledger package of the plugin could not be read", "ledger_plugin_invalid"),
    "linked package": (linked_package, "the ledger package is not inside its plugin",
                       "ledger_plugin_invalid"),
    "colon in the path": (lambda p: p.move_under("a:b"),
                          "the ledger-hooks plugin folder cannot be named in PYTHONPATH",
                          "ledger_plugin_missing"),
}


def gate_load(place, monkeypatch):
    """The name the gate refuses to load the plugin with, or None; no module is left behind."""
    with monkeypatch.context() as patch:
        for name in [name for name in sys.modules if name.split(".")[0] == "ledger"]:
            patch.delitem(sys.modules, name)
        try:
            return refusal_of(ledger_runtime.load_ledger, place.gate())
        finally:
            sys.modules.pop("ledger", None)


def test_a_plugin_the_gate_loads_passes(plugin, monkeypatch):
    use(plugin, monkeypatch)
    assert gate_load(plugin, monkeypatch) is None
    assert prereqs.judge_plugin_folder(str(plugin.folder), *plugin.roots) == []
    assert prereqs.check_ledger().status == "PASS"


def test_gate_accepts_ledger_hooks_0_8_1(plugin, monkeypatch):
    use(plugin, monkeypatch)
    write_manifest(plugin.folder, name="ledger-hooks", version="0.8.1")
    write_package(plugin.folder, "0.8.1")
    assert gate_load(plugin, monkeypatch) is None


def test_gate_refuses_ledger_hooks_0_8_0(plugin, monkeypatch):
    use(plugin, monkeypatch)
    write_manifest(plugin.folder, name="ledger-hooks", version="0.8.0")
    write_package(plugin.folder, "0.8.0")
    assert gate_load(plugin, monkeypatch) == "ledger_version_unsupported"


def test_a_ledger_pass_ends_with_what_the_gate_does_beyond_it(plugin, monkeypatch, capsys):
    use(plugin, monkeypatch)
    prereqs.main([])
    line = capsys.readouterr().out.splitlines()[4]
    assert line.startswith("PASS ledger: ")
    assert line.endswith(" (version read as text; the gate also runs the package, not done here)")


@pytest.mark.parametrize("fault", PLUGIN_FAULTS)
def test_a_plugin_the_gate_would_not_load_is_a_gap(plugin, monkeypatch, fault):
    change, reason, name = PLUGIN_FAULTS[fault]
    change(plugin)
    use(plugin, monkeypatch)
    # The command is found through a link here, as in an installed setup.
    (plugin.base / "path").mkdir()
    (plugin.base / "path" / "ledger").symlink_to(plugin.folder / "bin" / "ledger")
    monkeypatch.setenv("PATH", str(plugin.base / "path"))
    result = prereqs.check_ledger()
    assert (result.status, result.text) == ("GAP", reason)
    assert gate_load(plugin, monkeypatch) == name
    assert prereqs.judge_plugin_folder(str(plugin.folder), *plugin.roots) == [reason]


def test_a_missing_ledger_or_one_outside_a_plugin_is_a_gap(plugin, monkeypatch):
    use(plugin, monkeypatch)
    monkeypatch.setenv("PATH", str(plugin.base))
    assert prereqs.check_ledger() == ("GAP", "ledger", "ledger is not on PATH")
    (plugin.base / "ledger").write_text("#!/bin/sh\n")
    (plugin.base / "ledger").chmod(0o755)
    assert prereqs.check_ledger() == ("GAP", "ledger", NOT_A_PLUGIN)


def test_every_version_of_the_gate_and_no_other_is_accepted():
    assert prereqs.accepted_versions(Path(prereqs.GATE_RUNTIME).read_bytes()) == set(gate_versions())
    assert prereqs.accepted_versions('SUPPORTED_VERSIONS = frozenset({"1.0"})') == {"1.0"}


@pytest.mark.parametrize("source", [
    "",
    'SUPPORTED_VERSIONS = {"1.0"}',
    'SUPPORTED_VERSIONS = frozenset(["1.0"])',
    'SUPPORTED_VERSIONS = set({"1.0"})',
    "SUPPORTED_VERSIONS = frozenset({1.0})",
    'SUPPORTED_VERSIONS = frozenset({"1.0"} | MORE)',
    'SUPPORTED_VERSIONS = frozenset({"1.0", MORE})',
    'SUPPORTED_VERSIONS = frozenset({"1.0"})\nSUPPORTED_VERSIONS = frozenset({"2.0"})',
    'SUPPORTED_VERSIONS = frozenset({"1.0"})\nSUPPORTED_VERSIONS -= {"1.0"}',
    'if True:\n    SUPPORTED_VERSIONS = frozenset({"1.0"})',
    'SUPPORTED_VERSIONS = frozenset({"1.0"}',
    'SUPPORTED_VERSIONS = frozenset({"1.0"})\nfrom more import OTHER as SUPPORTED_VERSIONS',
    'SUPPORTED_VERSIONS = frozenset({"1.0"})\nfrom more import *',
    'SUPPORTED_VERSIONS = frozenset({"1.0"})\ndef SUPPORTED_VERSIONS(): pass',
])
def test_a_version_list_in_another_form_is_not_recognised(source):
    assert prereqs.accepted_versions(source) is None


def test_an_unreadable_version_list_is_a_gap(plugin, monkeypatch):
    monkeypatch.setattr(prereqs, "GATE_RUNTIME", str(plugin.base / "absent.py"))
    assert prereqs.judge_plugin_folder(str(plugin.folder), *plugin.roots) == [
        "the versions the review gate accepts could not be read"]


# --- the database path ----------------------------------------------------

FREE_PATH = "/no-such-folder-for-this-test/ledger.db"


def test_a_free_path_has_no_reason_against_it_and_nothing_is_opened(monkeypatch):
    roots = prereqs.listed_roots(prereqs.TEMP_ROOTS)
    assert "/tmp" in roots and not os.path.exists(os.path.dirname(FREE_PATH))

    def opened(*_args, **_kwargs):
        raise AssertionError("a file was opened")

    monkeypatch.setattr("builtins.open", opened)
    monkeypatch.setattr(os, "open", opened)
    reasons = prereqs.judge_database_path(FREE_PATH, roots)
    monkeypatch.undo()
    assert reasons == []


def test_each_rule_has_its_own_reason(tmp_path):
    judge = prereqs.judge_database_path
    assert judge("ledger.db", []) == ["LEDGER_DB is not an absolute path"]
    assert judge("/tmp/ledger.db", ["/tmp"]) == ["LEDGER_DB is under a temporary root"]
    assert judge("/tmpfiles/ledger.db", ["/tmp"]) == []
    (tmp_path / "tree" / ".git").mkdir(parents=True)
    path = str(tmp_path / "tree" / "deep" / "ledger.db")
    assert judge(path, []) == ["LEDGER_DB is inside a git tree"]
    assert judge(path, [str(tmp_path)]) == [
        "LEDGER_DB is under a temporary root", "LEDGER_DB is inside a git tree"]


def test_a_git_file_or_dangling_link_marks_a_tree_too(tmp_path):
    (tmp_path / "worktree").mkdir()
    (tmp_path / "worktree" / ".git").write_text("gitdir: elsewhere\n")
    (tmp_path / "linked").mkdir()
    (tmp_path / "linked" / ".git").symlink_to(tmp_path / "absent")
    for name in ("worktree", "linked"):
        assert prereqs.judge_database_path(str(tmp_path / name / "ledger.db"), []) == [
            prereqs.IN_GIT_TREE]


def test_the_spelling_given_and_the_resolved_one_are_both_judged(tmp_path):
    inside, outside = tmp_path / "inside", tmp_path / "outside"
    (inside / ".git").mkdir(parents=True)
    (inside / "deep").mkdir()
    outside.mkdir()
    # Below the marked folder, so that no folder of the spelling given is it.
    (outside / "in").symlink_to(inside / "deep")
    (inside / "out").symlink_to(outside)
    both = [prereqs.IN_TEMP_ROOT, prereqs.IN_GIT_TREE]
    assert prereqs.judge_database_path(str(outside / "ledger.db"), [str(inside)]) == []
    assert prereqs.judge_database_path(str(outside / "in" / "ledger.db"), [str(inside)]) == both
    assert prereqs.judge_database_path(str(inside / "out" / "ledger.db"), [str(inside)]) == both


def test_a_temporary_root_is_known_by_identity_not_only_by_name(tmp_path, monkeypatch):
    (tmp_path / "real").mkdir()
    (tmp_path / "alias").symlink_to(tmp_path / "real")
    # Without link resolution only the device and inode tie the two names.
    monkeypatch.setattr(os.path, "realpath", lambda path: path)
    assert prereqs.judge_database_path(
        str(tmp_path / "real" / "ledger.db"), [str(tmp_path / "alias")]) == [prereqs.IN_TEMP_ROOT]


def test_a_failed_lookup_is_a_reason(monkeypatch):
    def denied(*_args, **_kwargs):
        raise PermissionError(13, "denied")

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", denied)
        reasons = prereqs.judge_database_path(FREE_PATH, [])
    assert reasons == ["whether LEDGER_DB is inside a git tree could not be read"]
    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", denied)
        reasons = prereqs.judge_database_path(FREE_PATH, [])
    assert reasons == ["whether LEDGER_DB is under a temporary root could not be read"]


def test_only_a_regular_file_with_the_header_is_a_database(tmp_path):
    for name, data, expected in (("good", DATABASE, True), ("empty", b"", False),
                                 ("short", DATABASE[:15], False), ("text", b"x" * 100, False)):
        (tmp_path / name).write_bytes(data)
        assert prereqs.is_database(str(tmp_path / name)) is expected, name
    os.mkfifo(tmp_path / "pipe")
    assert not prereqs.is_database(str(tmp_path / "pipe"))
    assert not prereqs.is_database(str(tmp_path))
    assert not prereqs.is_database(str(tmp_path / "absent"))


def test_the_temporary_roots_are_the_list_tmpdir_and_pythons_own(monkeypatch):
    monkeypatch.setenv("TMPDIR", "/from-the-variable")
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/from-python")
    listed = [line for line in Path(prereqs.TEMP_ROOTS).read_text().splitlines()
              if line.startswith("/")]
    assert prereqs.temporary_roots() == listed + ["/from-the-variable", "/from-python"]


@pytest.mark.parametrize("data", [None, b"", b"# only a comment\n", b"/tmp\nrelative\n", b"/\xff\n"])
def test_an_unreadable_list_of_temporary_roots_is_a_gap(tmp_path, monkeypatch, data):
    database, listed = tmp_path / "ledger.db", tmp_path / "roots"
    database.write_bytes(DATABASE)
    if data is not None:
        listed.write_bytes(data)
    monkeypatch.setenv("LEDGER_DB", str(database))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(prereqs, "TEMP_ROOTS", str(listed))
    result = prereqs.check_database()
    assert (result.status, result.text) == (
        "GAP", "the list of temporary roots could not be read")


def test_the_database_check_joins_the_judge_and_the_header(bounded, tmp_path, monkeypatch):
    # The only setup that can pass inside a temporary folder: no roots at all.
    monkeypatch.setattr(prereqs, "temporary_roots", lambda: [])
    monkeypatch.setattr(prereqs, "sandbox_roots", lambda: [])
    database = tmp_path / "ledger.db"
    monkeypatch.setenv("LEDGER_DB", str(database))
    absent = prereqs.check_database()
    assert (absent.status, absent.text) == (
        "GAP", "LEDGER_DB does not name an existing SQLite database")
    database.write_bytes(DATABASE)
    assert prereqs.check_database().status == "PASS"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LEDGER_DB", "ledger.db")
    assert prereqs.check_database().text == "LEDGER_DB is not an absolute path"
    for value in ("", None):
        monkeypatch.setenv("LEDGER_DB", value) if value is not None else monkeypatch.delenv("LEDGER_DB")
        assert prereqs.check_database().text == "LEDGER_DB is not set"


def with_file(name, data=DATABASE, mode=0o644):
    def change(place):
        (place.folder / name).write_bytes(data)
        (place.folder / name).chmod(mode)
    return change


def linked_file(name):
    def change(place):
        path = place.folder / name
        target = place.base / "target.db"
        path.rename(target) if path.exists() else target.write_bytes(b"")
        path.symlink_to(target)
    return change


def second_name(name):
    def change(place):
        path = place.folder / name
        path.touch()
        path.chmod(0o644)
        os.link(path, place.base / "second.db")
    return change


# What is wrong beside or with the database, the reason given, the gate's name.
DATABASE_FAULTS = {
    "link": (linked_file("ledger.db"), "LEDGER_DB is a symbolic link", "receipt_store_symlink"),
    "second name": (second_name("ledger.db"), "LEDGER_DB has a second hard link", "db_hardlinked"),
    "others can write": (with_file("ledger.db", mode=0o664), "LEDGER_DB " + NOT_PRIVATE,
                         "receipt_store_permissions"),
    "wal link": (linked_file("ledger.db-wal"), "the -wal file of LEDGER_DB is a symbolic link",
                 "receipt_store_symlink"),
    "wal others can write": (with_file("ledger.db-wal", mode=0o664),
                             "the -wal file of LEDGER_DB " + NOT_PRIVATE, "receipt_store_permissions"),
    "shm second name": (second_name("ledger.db-shm"),
                        "the -shm file of LEDGER_DB has a second hard link", "db_hardlinked"),
    "shm folder": (lambda p: (p.folder / "ledger.db-shm").mkdir(),
                   "the -shm file of LEDGER_DB is not a regular file", "receipt_store_database_missing"),
}


def test_a_database_the_gate_accepts_passes(database, monkeypatch):
    use(database, monkeypatch)
    for suffix in ("-wal", "-shm"):
        with_file("ledger.db" + suffix)(database)
    path = str(database.folder / "ledger.db")
    paths = DatabasePaths(path, str(database.folder / "documents"))
    assert refusal_of(database.gate().check, paths) is None
    assert prereqs.judge_database_files(path) == []
    assert prereqs.check_database().status == "PASS"


def test_a_database_pass_says_that_only_the_header_was_read(database, monkeypatch, capsys):
    use(database, monkeypatch)
    prereqs.main([])
    line = capsys.readouterr().out.splitlines()[5]
    assert line.startswith("PASS ledger-db: ")
    assert " (database header read only; contents not checked by this script);" in line


@pytest.mark.parametrize("case, status", [("good", "PASS"), ("unset", "GAP"), ("broken", "GAP")])
def test_every_database_line_says_the_documents_folder_is_not_checked(
        database, monkeypatch, capsys, case, status):
    def broken():
        raise RuntimeError

    use(database, monkeypatch)
    if case == "unset":
        monkeypatch.delenv("LEDGER_DB")
    if case == "broken":
        monkeypatch.setattr(prereqs, "check_database", broken)
    prereqs.main([])
    line = capsys.readouterr().out.splitlines()[5]
    assert line.startswith(status + " ledger-db: ")
    assert "documents folder: NOT CHECKED" in line


@pytest.mark.parametrize("fault", DATABASE_FAULTS)
def test_a_database_file_the_gate_refuses_is_a_gap(database, monkeypatch, fault):
    change, reason, name = DATABASE_FAULTS[fault]
    change(database)
    use(database, monkeypatch)
    path = str(database.folder / "ledger.db")
    paths = DatabasePaths(path, str(database.folder / "documents"))
    assert refusal_of(database.gate().check, paths) == name
    result = prereqs.check_database()
    assert (result.status, result.text) == ("GAP", reason)
    assert prereqs.judge_database_files(path) == [reason]


@pytest.mark.parametrize("text, accepted", [
    (None, True),
    ("{}", True),
    ('{"review_second_family": "openai"}', True),
    ('{"review_second_family": "other"}', False),
    ('{"review_second_family": null}', False),
    ("[]", False),
    ("{", False),
    ("link", False),
])
def test_the_config_beside_the_database_is_one_the_gate_reads(database, monkeypatch, text, accepted):
    path = database.folder / "config.json"
    if text == "link":
        (database.base / "real.json").write_text("{}")
        path.symlink_to(database.base / "real.json")
    elif text is not None:
        path.write_text(text)
    use(database, monkeypatch)
    records = ledger_records.LedgerRecords("unused")
    records.paths = DatabasePaths(str(database.folder / "ledger.db"), "unused")
    assert (refusal_of(records._second_family) is None) is accepted
    result = prereqs.check_database()
    assert result.status == ("PASS" if accepted else "GAP")
    assert accepted or result.text == "the config.json beside LEDGER_DB is not one the review gate accepts"


def test_a_failed_lookup_of_a_database_file_is_a_reason(monkeypatch):
    def denied(*_args, **_kwargs):
        raise PermissionError(13, "denied")

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", denied)
        reasons = prereqs.judge_file(FREE_PATH), prereqs.family_config_accepted(FREE_PATH)
    assert reasons == ([UNREADABLE], False)


# --- the folder the loop's text names -------------------------------------

LOOP_TEXT = "the loop's text names the fixed folder ~/claude-toolkit, "


@pytest.fixture
def loop_folder(temporary_home, tmp_path):
    return tmp_path / "claude-toolkit"


def loop_result():
    result = prereqs.check_loop_folder()
    assert result.check == "loop-folder" and result.text.startswith(LOOP_TEXT)
    return result.status, result.text[len(LOOP_TEXT):]


def test_a_link_to_this_checkout_passes(loop_folder, tmp_path):
    loop_folder.symlink_to(ROOT)
    assert loop_result() == ("PASS", "which is a symbolic link to this checkout")
    loop_folder.unlink()
    (tmp_path / "way").symlink_to(ROOT)
    loop_folder.symlink_to("way")
    assert loop_result() == ("PASS", "which is a symbolic link to this checkout")


def test_nothing_at_the_loop_folder_is_a_gap(loop_folder):
    assert loop_result() == ("GAP", "and nothing is there")


@pytest.mark.parametrize("case", ["folder", "this checkout", "file"])
def test_a_loop_folder_that_is_not_a_link_is_a_gap(loop_folder, monkeypatch, case):
    loop_folder.write_text("") if case == "file" else loop_folder.mkdir()
    if case == "this checkout":
        monkeypatch.setattr(prereqs, "CHECKOUT", str(loop_folder))
    assert loop_result() == ("GAP", "which is not a symbolic link")


@pytest.mark.parametrize("target", [ROOT.parent, ROOT / "scripts", COMMAND])
def test_a_link_elsewhere_is_a_gap(loop_folder, target):
    loop_folder.symlink_to(target)
    assert loop_result() == ("GAP", "which is a symbolic link to something other than this checkout")


def test_a_dangling_link_is_a_gap(loop_folder, tmp_path):
    loop_folder.symlink_to(tmp_path / "absent")
    assert loop_result() == ("GAP", "which is a symbolic link to nothing")


def test_a_loop_of_links_is_a_gap(loop_folder):
    loop_folder.symlink_to(loop_folder)
    assert loop_result() == ("GAP", "which could not be looked at, or is a loop of links")


@pytest.mark.parametrize("lookup", ["lstat", "stat"])
def test_a_failed_lookup_of_the_loop_folder_is_a_gap(loop_folder, monkeypatch, lookup):
    loop_folder.symlink_to(ROOT)
    real = getattr(os, lookup)

    def denied(path, *args, **kwargs):
        if path == str(loop_folder):
            raise PermissionError(13, "denied")
        return real(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, lookup, denied)
        result = loop_result()
    assert result == ("GAP", "which could not be looked at, or is a loop of links")


@pytest.mark.parametrize("home", [None, "", "."])
def test_a_home_that_is_unset_or_not_absolute_is_a_gap(loop_folder, tmp_path, monkeypatch, home):
    # A right link is there for whoever takes HOME from the current folder.
    loop_folder.symlink_to(ROOT)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HOME") if home is None else monkeypatch.setenv("HOME", home)
    assert loop_result() == ("GAP", "and HOME is not set to an absolute path")


# --- the engine check and the path resolver themselves ---------------------

def use_real_tools(tmp_path, monkeypatch):
    """PATH with this interpreter and git only, so that both scripts really run."""
    tools, git = tmp_path / "tools", shutil.which("git")
    tools.mkdir()
    for name, target in (("python3", sys.executable), ("git", git)):
        (tools / name).write_text(f"#!/bin/sh\nexec '{target}' \"$@\"\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tools))


def tree_of(base):
    return {str(path): (path.lstat().st_mtime_ns, path.read_bytes() if path.is_file() else None)
            for path in base.rglob("*")}


def unchanged(base, check):
    """The result of ``check``, which must leave every file under ``base`` as it is."""
    before = tree_of(base)
    result = check()
    assert tree_of(base) == before
    return result


def test_the_engine_check_decides_the_second_family_line(tmp_path, monkeypatch):
    # Declared first: the fixture needs the whole PATH for git.
    declaration = declare_scratch_engine(tmp_path / "engine", tmp_path / "config",
                                         guard_home=tmp_path)
    use_real_tools(tmp_path, monkeypatch)
    assert unchanged(tmp_path, prereqs.check_second_family).status == "PASS"
    guard = tmp_path / ".claude" / "hooks" / "destructive-command-guard.sh"
    held = guard.read_bytes()
    guard.write_bytes(held + b"# changed\n")
    assert unchanged(tmp_path, prereqs.check_second_family).status == "GAP"
    guard.write_bytes(held)
    assert prereqs.check_second_family().status == "PASS"
    declaration.rename(tmp_path / "put-away.json")
    assert unchanged(tmp_path, prereqs.check_second_family) == (
        "GAP", "second-family", "scripts/lane_engine.py check does not report a declared "
        "second-family adapter that verifies")


NO_PATHS = ("skills/session-handoff/harness_paths.py gives no paths: it needs HARNESS_ROOT or "
            "harness_root.root, both trust standards and a valid close-paths-meter.json")
NOT_THERE = ("a file or folder that skills/session-handoff/harness_paths.py resolves is not "
             "there; run it to see them")
NO_TRUST = ("skills/session-handoff/harness_paths.py leaves out a trust standard: "
            "trust_ladder_standard and trust_grants_standard must both be set")
NOT_ABSOLUTE = "skills/session-handoff/harness_paths.py gives a path that is not absolute"
NOT_LOOKED_AT = ("a file or folder that skills/session-handoff/harness_paths.py resolves could not "
                 "be looked at")


@pytest.fixture
def harness_root(tmp_path, monkeypatch):
    """A root that holds every file the resolver names, and its declaration."""
    use_real_tools(tmp_path, monkeypatch)
    root = tmp_path / "root"
    for name in ("roadmaps", "standards", "decisions", "topics"):
        (root / name).mkdir(parents=True)
    (root / "standards" / "trust-grants.md").write_text("")
    meter = tmp_path / "config" / "harness-core" / "close-paths-meter.json"
    meter.parent.mkdir(parents=True)
    shutil.copyfile(
        ROOT / "scripts/lanes/tests/fixtures/close-config/close-paths-meter.json", meter)
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    return root


def resolved_files(root):
    """The files the resolver itself names in ``root``, by key."""
    done = subprocess.run([sys.executable, *ROOT_ARGV], capture_output=True, text=True, check=True)
    paths = {key: Path(path) for key, path in json.loads(done.stdout).items()}
    return {key: path for key, path in paths.items() if root in path.parents and path.suffix}


def fill(root):
    for path in resolved_files(root).values():
        path.write_text("")


def session_config(tmp_path, **values):
    """The operator's own session-handoff.json, which the resolver reads."""
    config = tmp_path / ".claude" / "skill-config" / "session-handoff.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps(values))


def test_every_file_the_resolver_names_in_the_root_must_be_there_unless_optional(
        harness_root, tmp_path):
    assert unchanged(tmp_path, prereqs.check_harness_root) == ("GAP", "harness-root", NOT_THERE)
    fill(harness_root)
    assert unchanged(tmp_path, prereqs.check_harness_root).status == "PASS"
    files = resolved_files(harness_root)
    assert set(files) - set(OPTIONAL) == {"delegation_loop_standard", "trust_grants_standard"}
    assert set(OPTIONAL) < set(files)
    for key, path in files.items():
        path.unlink()
        result = prereqs.check_harness_root()
        assert result.status == ("NOTE" if key in OPTIONAL else "GAP"), key
        assert key not in OPTIONAL or "not set: " + OPTIONAL[key] + ROOT_LIMIT in result.text
        path.write_text("")
    assert prereqs.check_harness_root().status == "PASS"


def test_absent_optional_files_do_not_change_the_exit_code(harness_root):
    fill(harness_root)
    files = resolved_files(harness_root)
    for key in OPTIONAL:
        files[key].unlink()
    result = prereqs.check_harness_root()
    assert result.status == "NOTE"
    assert "optional files that are not there or not set: " + ", ".join(OPTIONAL.values()) in result.text
    assert prereqs.exit_code([result]) == 0


def test_an_optional_file_set_to_null_is_not_said_to_be_there(harness_root, tmp_path):
    fill(harness_root)
    session_config(tmp_path, calibration_sot=None)
    result = prereqs.check_harness_root()
    assert result.status == "NOTE" and "not set: the calibration file" + ROOT_LIMIT in result.text


@pytest.mark.parametrize("value", ["~/no-such-reports", "no-such-reports", None])
def test_a_report_folder_that_is_not_there_passes(harness_root, tmp_path, value):
    fill(harness_root)
    session_config(tmp_path, report_dir=value)
    assert unchanged(tmp_path, prereqs.check_harness_root).status == "PASS"


@pytest.mark.parametrize("key", TRUST)
def test_a_trust_standard_set_to_null_is_a_gap(harness_root, tmp_path, key):
    fill(harness_root)
    assert prereqs.check_harness_root().status == "PASS"
    session_config(tmp_path, **{key: None})
    assert prereqs.check_harness_root() == ("GAP", "harness-root", NO_TRUST)


@pytest.mark.parametrize("key", OPTIONAL)
def test_an_optional_path_that_cannot_be_looked_at_or_is_not_absolute_is_a_gap(
        harness_root, tmp_path, key):
    fill(harness_root)
    path = resolved_files(harness_root)[key]
    path.unlink()
    path.symlink_to(path)
    assert prereqs.check_harness_root() == ("GAP", "harness-root", NOT_LOOKED_AT)
    everything = {name: str(tmp_path) for name in ("harness_root", *RESOLVED_FILES)}
    assert prereqs.judge_harness_paths(everything) is None
    for value in ("etc", None, 1):
        assert prereqs.judge_harness_paths({**everything, key: value}) == NOT_ABSOLUTE


@pytest.mark.parametrize("case", ["no root", "relative root", "no meter", "bad meter",
                                  "no trust standard"])
def test_what_the_resolver_refuses_is_a_gap(harness_root, tmp_path, monkeypatch, case):
    fill(harness_root)
    assert prereqs.check_harness_root().status == "PASS"
    meter = tmp_path / "config" / "harness-core" / "close-paths-meter.json"
    if case == "no root":
        monkeypatch.delenv("HARNESS_ROOT")
    elif case == "relative root":
        monkeypatch.setenv("HARNESS_ROOT", "root")
    elif case == "no meter":
        meter.unlink()
    elif case == "bad meter":
        meter.write_text("{}")
    else:
        (harness_root / "standards" / "trust-grants.md").unlink()
    assert unchanged(tmp_path, prereqs.check_harness_root) == ("GAP", "harness-root", NO_PATHS)


def test_a_root_named_in_the_configuration_counts(harness_root, tmp_path, monkeypatch):
    fill(harness_root)
    monkeypatch.delenv("HARNESS_ROOT")
    session_config(tmp_path, harness_root={"root": str(harness_root)})
    assert prereqs.check_harness_root().status == "PASS"
    session_config(tmp_path, harness_root={"root": "root"})
    assert prereqs.check_harness_root().status == "GAP"


def test_each_fault_of_the_resolved_paths_has_its_own_reason(tmp_path):
    root, absent = str(tmp_path), str(tmp_path / "absent")
    trust = {key: root for key in TRUST}

    def judge(**paths):
        return prereqs.judge_harness_paths({**trust, **paths})

    assert judge(harness_root=root, roadmaps=root, memory_index=absent, report_dir=absent) is None
    assert judge(roadmaps=root) == NO_PATHS
    assert judge(harness_root=absent) == NOT_THERE
    assert judge(harness_root=root, roadmaps=absent) == NOT_THERE
    assert judge(harness_root=root, trust_ladder_standard=absent) == NOT_THERE
    assert judge(harness_root=str(COMMAND)) == "the harness root is not a folder"
    assert judge(harness_root=root, roadmaps="etc") == NOT_ABSOLUTE
    for key in TRUST:
        assert prereqs.judge_harness_paths({"harness_root": root, key: root}) == NO_TRUST


def test_a_failed_lookup_of_a_resolved_path_is_a_gap(tmp_path, monkeypatch):
    def denied(_path):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(prereqs, "identity", denied)
    assert prereqs.judge_harness_paths(
        {key: str(tmp_path) for key in ("harness_root", *TRUST)}) == NOT_LOOKED_AT


# --- a new root, made and filled as the README says ------------------------

# Each file the README copies into the root's standards folder, and its source.
COPIED = {"delegation-loop.md": "skills/orchestrate/references/contract-enums.md",
          "trust-grants.md": "templates/harness-root/standards/trust-grants.md"}
NO_GRANTS = """\
# Trust grants

Nothing is granted in this setup.

- Every merge class, MC-0 to MC-4, is at the ask rung, which the trust-ladder standard calls
  recommend: the loop opens a pull request and a person merges it.
- No repository is activated for any merge class.
- There is no deploy grant and no other standing grant.

A grant that another text of the loop mentions is not given here. A step that needs a grant
stops and asks the person.
"""


def follow_readme(*texts):
    """Run, in one shell, the one README shell block that holds each of ``texts``."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    blocks = re.findall(r"^```sh\n(.*?)^```$", readme, re.M | re.S)
    steps = []
    for text in texts:
        (step,) = [block for block in blocks if text in block]
        steps.append(step)
    # The test's own python3 comes first; cp is the system's.
    path = os.pathsep.join([os.environ["PATH"], "/usr/bin", "/bin"])
    return subprocess.run(["/bin/sh", "-c", "".join(steps)], cwd=ROOT, capture_output=True,
                          text=True, env={**os.environ, "PATH": path}, timeout=120)


@pytest.fixture
def new_root(harness_root, tmp_path, monkeypatch):
    """A root made by --init-root and given the two copies, named as the harness root."""
    done = follow_readme("--init-root", "templates/harness-root")
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    root = tmp_path / "harness-root"
    monkeypatch.setenv("HARNESS_ROOT", str(root))
    return root


def test_a_new_root_with_the_two_copies_is_a_note(new_root):
    result = prereqs.check_harness_root()
    assert result == ("NOTE", "harness-root", ROOT_FOUND + ", except for optional files that are not "
                      "there or not set: the calibration file, the autonomy decision record, the "
                      "model-routing file that seats are told to read" + ROOT_LIMIT)
    assert prereqs.exit_code([result]) == 0


@pytest.mark.parametrize("name, reason", [("delegation-loop.md", NOT_THERE),
                                          ("trust-grants.md", NO_PATHS)])
def test_a_new_root_without_one_of_the_copies_is_a_gap(new_root, name, reason):
    (new_root / "standards" / name).unlink()
    assert prereqs.check_harness_root() == ("GAP", "harness-root", reason)


def test_the_trust_grants_template_grants_nothing(new_root):
    # No code reads the grants: the close prints this path and a seat reads the
    # text. So the whole text is held here, and any line added to it is seen.
    done = subprocess.run([sys.executable, *ROOT_ARGV[:3], "trust_grants_standard"],
                          capture_output=True, text=True, check=True)
    path = Path(done.stdout.rstrip("\n"))
    assert path == new_root / "standards" / "trust-grants.md"
    assert path.read_text(encoding="utf-8") == NO_GRANTS


def test_the_builder_lint_accepts_the_copy_and_no_other_intent_text(new_root):
    lint = load("prereqs_test_pre_seat_lint", ROOT / "skills/orchestrate/pre_seat_lint.py")

    def enums():
        intent, tags = lint.resolve_drift_targets(None)
        assert intent == (new_root / "standards" / "delegation-loop.md").resolve()
        return lint.load_contract_enums(
            lint.CONTRACT_ENUMS_PATH, intent_drift_target=intent, tag_drift_target=tags)

    assert enums()[0].startswith("## v3 ")
    copied = new_root / "standards" / "delegation-loop.md"
    text = copied.read_text(encoding="utf-8")
    line = "### Authority separation (the root-cause rule)\n"  # in the intent section
    assert text.count(line) == 1
    copied.write_text(text.replace(line, "### Authority separation\n"), encoding="utf-8")
    with pytest.raises(lint.LintError, match="intent semantics drift detected"):
        enums()


@pytest.mark.parametrize("kind", ["file", "link to nothing"])
def test_the_copy_step_leaves_what_is_there(new_root, tmp_path, kind):
    for name in COPIED:
        path = new_root / "standards" / name
        path.unlink()
        path.write_text("mine\n") if kind == "file" else path.symlink_to(tmp_path / "absent")
    before = tree_of(new_root)
    done = follow_readme("templates/harness-root")
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert tree_of(new_root) == before
    assert not (tmp_path / "absent").exists()


@pytest.mark.parametrize("name", COPIED)
def test_the_copy_step_adds_only_what_is_absent(new_root, name):
    for each in COPIED:
        (new_root / "standards" / each).write_text("mine\n")
    (new_root / "standards" / name).unlink()
    assert follow_readme("templates/harness-root").returncode == 0
    for each in COPIED:
        expected = (ROOT / COPIED[each]).read_bytes() if each == name else b"mine\n"
        assert (new_root / "standards" / each).read_bytes() == expected


# --- exit code and arguments ----------------------------------------------

def test_exit_code_is_1_for_any_gap_and_0_without_one():
    results = [prereqs.Result("PASS", "tools", "x"), prereqs.check_config(),
               prereqs.Result("NOTE", "cmux", "x")]
    assert prereqs.exit_code(results) == 0
    assert prereqs.exit_code([*results, prereqs.Result("GAP", "hook", "x")]) == 1


@pytest.mark.parametrize("arguments", [
    ["--github-account"],
    ["--github-account", ""],
    ["--github-account", "--target-repo"],
    ["--github-account=" + ACCOUNT],
    ["--github", ACCOUNT],
    ["--github-account", ACCOUNT, "--github-account", ACCOUNT],
    ["--target-repo", "no-owner"],
    ["--target-repo", REPO + "/more"],
    ["--target-repo", REPO + "\n"],
    ["--target-repo", REPO + "?x=1"],
    ["--target-repo", "example-owner/.."],
    ["--help", *OPTIONS],
    [*OPTIONS, "--help"],
    ["-h"],
    ["extra"],
])
def test_bad_arguments_exit_2_and_run_no_probe(account, arguments):
    done = account.run(*arguments)
    assert (done.returncode, done.stdout, done.stderr) == (2, "", prereqs.USAGE + "\n")
    assert account.calls() == []


def test_help_alone_runs_no_probe(account):
    done = account.run("--help")
    assert done.returncode == 0 and "NOT CHECKED: launcher config files" in done.stdout
    assert account.calls() == []


def test_the_command_reads_as_older_python():
    source = COMMAND.read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 7))
    third_party = {node.names[0].name for node in ast.walk(ast.parse(source))
                   if isinstance(node, ast.Import)} - set(sys.stdlib_module_names)
    assert third_party == set()
    assert not [node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.ImportFrom)]
