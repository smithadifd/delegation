"""launch_rows.py: the ROWS and ITEMS grammars, the checked brief read and the bounded runner.

The launcher-level cases (claims, refusals before and after creation, the seat
stop) are in launch-rows-cases.sh beside this file, run by test-launch-seat.sh.
"""
from __future__ import annotations

import ast
import importlib.util
import os
import re
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
HELPER = HERE.parent / "launch_rows.py"
LAUNCHER = HERE.parents[2] / "scripts" / "launch-seat.sh"


def load_by_path(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # a dataclass reads its module from sys.modules
    spec.loader.exec_module(module)
    return module


launch_rows = load_by_path("launch_rows", HELPER)


def brief(tmp_path: Path, text: str | bytes, name: str = "brief.md") -> Path:
    path = tmp_path / name
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return path


def cli(*args: str, timeout: float = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(HELPER), *args],
        capture_output=True, text=True, timeout=timeout, check=False,
    )


# --- grammar: accepted forms ------------------------------------------------


@pytest.mark.parametrize(
    "line, ids",
    [
        ("ROWS: AA1", ["AA1"]),
        ("ROWS: AA1, BB2", ["AA1", "BB2"]),
        ("ROWS: CV3S2, LP5, x.y_z-9", ["CV3S2", "LP5", "x.y_z-9"]),
        ("ROWS: " + "A" * 200, ["A" * 200]),
    ],
)
def test_an_opened_line_yields_its_ids(tmp_path, line, ids):
    assert launch_rows.parse(str(brief(tmp_path, f"# Brief\n\n{line}\n\nprose\n")), None) == ids


@pytest.mark.parametrize(
    "line",
    ["Rows: X", "rows: X", "  ROWS: X", "\tROWS: X", "> ROWS: X", "-ROWS: X",
     "-  ROWS: X", "ROWS : X", "** ROWS: X", "1. ROWS: X", "xROWS: X",
     "- ROWS: X", "* ROWS: X, Y", "+ ROWS: X", "- ROWS:   ", "- ROWS:x"],
)
def test_any_other_spelling_is_prose(tmp_path, line):
    assert launch_rows.parse(str(brief(tmp_path, f"{line}\n")), None) == []


def test_a_bulleted_line_beside_an_opened_line_is_prose(tmp_path):
    # scripts/ledger-drift.py reads the same brief and takes no bullet; a
    # bulleted line is neither a second source nor a duplicate.
    proc = cli("parse", str(brief(tmp_path, "- ROWS: BB2\nROWS: AA1\n* ROWS: CC3\n")))
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "AA1\n", "")


def test_a_brief_with_no_line_and_no_flag_has_no_ids(tmp_path):
    proc = cli("parse", str(brief(tmp_path, "seat brief\n")))
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")


def test_the_cli_prints_one_id_per_line(tmp_path):
    proc = cli("parse", str(brief(tmp_path, "ROWS: AA1, BB2\n")))
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "AA1\nBB2\n", "")


def test_the_flag_is_the_body_of_a_line(tmp_path):
    proc = cli("parse", str(brief(tmp_path, "seat brief\n")), "--rows", "CV3S2, LP5")
    assert (proc.returncode, proc.stdout) == (0, "CV3S2\nLP5\n")


def test_the_lines_grammar_option_is_accepted(tmp_path):
    proc = cli("parse", str(brief(tmp_path, "ROWS: AA1\n")), "--grammar", "rows")
    assert (proc.returncode, proc.stdout) == (0, "AA1\n")


# --- grammar: near misses, each refused by name ------------------------------


NEAR_MISSES = [
    ("ROWS:", "launch_seat_rows_line_empty"),
    ("ROWS: ", "launch_seat_rows_line_empty"),
    ("ROWS:   ", "launch_seat_rows_line_empty"),
    ("ROWS:AA1", "launch_seat_rows_line_spacing"),
    ("ROWS:  AA1", "launch_seat_rows_line_spacing"),
    ("ROWS:\tAA1", "launch_seat_rows_line_spacing"),
    ("ROWS: AA1,BB2", "launch_seat_rows_line_spacing"),
    ("ROWS: AA1,  BB2", "launch_seat_rows_line_spacing"),
    ("ROWS: AA1 ,BB2", "launch_seat_rows_line_spacing"),
    ("ROWS: AA1 BB2", "launch_seat_rows_line_spacing"),
    ("ROWS: AA1 ", "launch_seat_rows_line_spacing"),
    ("ROWS: AA1\r", "launch_seat_rows_line_spacing"),
    ("ROWS: AA1 (open)", "launch_seat_rows_line_status"),
    ("ROWS: AA1, BB2)", "launch_seat_rows_line_status"),
    ("ROWS: AA1,", "launch_seat_rows_line_empty_slot"),
    ("ROWS: AA1, ", "launch_seat_rows_line_empty_slot"),
    ("ROWS: AA1,, BB2", "launch_seat_rows_line_empty_slot"),
    ("ROWS: , AA1", "launch_seat_rows_line_empty_slot"),
    ("ROWS: AA1/x", "launch_seat_rows_line_malformed"),
    ("ROWS: -AA1", "launch_seat_rows_line_malformed"),
    ("ROWS: .AA1", "launch_seat_rows_line_malformed"),
    ("ROWS: `AA1`", "launch_seat_rows_line_malformed"),
    ("ROWS: rm-AA1", "launch_seat_rows_id_invalid"),
    ("ROWS: RM-AA1", "launch_seat_rows_id_invalid"),
    ("ROWS: LS5a-r2fix", "launch_seat_rows_id_invalid"),
    ("ROWS: LS5a-R3ReviewFix", "launch_seat_rows_id_invalid"),
    ("ROWS: LS5a-r1cifix", "launch_seat_rows_id_invalid"),
    ("ROWS: LS5a-fix-r2", "launch_seat_rows_id_invalid"),
    ("ROWS: LS5a-fix-r2-tail", "launch_seat_rows_id_invalid"),
    ("ROWS: " + "A" * 201, "launch_seat_rows_id_invalid"),
    ("ROWS: AA1, BB2, AA1", "launch_seat_rows_id_repeated"),
]


@pytest.mark.parametrize("line, name", NEAR_MISSES)
def test_a_near_miss_refuses_by_name(tmp_path, line, name):
    proc = cli("parse", str(brief(tmp_path, f"prose\n{line}\nprose\n")))
    assert (proc.returncode, proc.stdout, proc.stderr) == (2, "", name + "\n")


FLAG_NEAR_MISSES = [(line[len("ROWS: "):], name) for line, name in NEAR_MISSES
                    if line.startswith("ROWS: ")]


@pytest.mark.parametrize("value, name", FLAG_NEAR_MISSES)
def test_the_flag_takes_the_same_grammar(tmp_path, value, name):
    proc = cli("parse", str(brief(tmp_path, "prose\n")), "--rows", value)
    assert (proc.returncode, proc.stderr) == (2, name + "\n")


def test_the_flag_and_a_line_conflict(tmp_path):
    proc = cli("parse", str(brief(tmp_path, "ROWS: AA1\n")), "--rows", "AA1")
    assert (proc.returncode, proc.stderr) == (2, "launch_seat_rows_conflict\n")


def test_the_flag_and_a_malformed_line_still_conflict(tmp_path):
    proc = cli("parse", str(brief(tmp_path, "ROWS:x\n")), "--rows", "AA1")
    assert (proc.returncode, proc.stderr) == (2, "launch_seat_rows_conflict\n")


def test_two_opened_lines_refuse(tmp_path):
    proc = cli("parse", str(brief(tmp_path, "ROWS: AA1\nprose\nROWS: BB2\n")))
    assert (proc.returncode, proc.stderr) == (2, "launch_seat_rows_line_duplicate\n")


def test_an_empty_flag_refuses(tmp_path):
    proc = cli("parse", str(brief(tmp_path, "prose\n")), "--rows", "")
    assert (proc.returncode, proc.stderr) == (2, "launch_seat_rows_line_empty\n")


# --- decoding: bytes, never a decode error ----------------------------------


def test_non_utf8_prose_does_not_stop_the_parse(tmp_path):
    data = b"\xff\xfe caf\xe9\n\x80\x81\nROWS: AA1\n\xc3\x28\n"
    proc = cli("parse", str(brief(tmp_path, data)))
    assert (proc.returncode, proc.stdout) == (0, "AA1\n")


def test_non_ascii_in_an_opened_line_is_malformed(tmp_path):
    proc = cli("parse", str(brief(tmp_path, "ROWS: AAé1\n")))
    assert (proc.returncode, proc.stderr) == (2, "launch_seat_rows_line_malformed\n")


def test_undecodable_bytes_in_an_opened_line_are_malformed(tmp_path):
    proc = cli("parse", str(brief(tmp_path, b"ROWS: AA\xff1\n")))
    assert (proc.returncode, proc.stderr) == (2, "launch_seat_rows_line_malformed\n")


def test_a_non_ascii_flag_is_malformed(tmp_path):
    proc = cli("parse", str(brief(tmp_path, "prose\n")), "--rows", "AAé1")
    assert (proc.returncode, proc.stderr) == (2, "launch_seat_rows_line_malformed\n")


# --- S1: the brief through one checked descriptor (T13) ----------------------


def test_a_symlinked_brief_is_unsafe(tmp_path):
    real = brief(tmp_path, "ROWS: AA1\n", "real.md")
    link = tmp_path / "link.md"
    link.symlink_to(real)
    proc = cli("parse", str(link))
    assert (proc.returncode, proc.stdout, proc.stderr) == (3, "", "launch_seat_rows_brief_unsafe\n")


def test_a_brief_through_a_symlinked_directory_is_read(tmp_path):
    (tmp_path / "real").mkdir()
    brief(tmp_path / "real", "ROWS: AA1\n")
    (tmp_path / "alias").symlink_to(tmp_path / "real", target_is_directory=True)
    proc = cli("parse", str(tmp_path / "alias" / "brief.md"))
    assert (proc.returncode, proc.stdout) == (0, "AA1\n")


def test_a_fifo_brief_with_no_writer_is_unsafe_inside_the_bound(tmp_path):
    fifo = tmp_path / "brief.fifo"
    os.mkfifo(fifo)
    started = time.monotonic()
    try:
        proc = cli("parse", str(fifo), timeout=5)
    except subprocess.TimeoutExpired:
        pytest.fail("the parse blocked on a FIFO with no writer")
    assert time.monotonic() - started < 5
    assert (proc.returncode, proc.stderr) == (3, "launch_seat_rows_brief_unsafe\n")


def test_a_directory_brief_is_unsafe(tmp_path):
    (tmp_path / "dir.md").mkdir()
    proc = cli("parse", str(tmp_path / "dir.md"))
    assert (proc.returncode, proc.stderr) == (3, "launch_seat_rows_brief_unsafe\n")


def test_a_character_device_brief_is_unsafe():
    proc = cli("parse", os.devnull)
    assert (proc.returncode, proc.stderr) == (3, "launch_seat_rows_brief_unsafe\n")


def test_a_missing_brief_is_unsafe(tmp_path):
    proc = cli("parse", str(tmp_path / "absent.md"))
    assert (proc.returncode, proc.stderr) == (3, "launch_seat_rows_brief_unsafe\n")


def test_an_unopenable_brief_is_unsafe(tmp_path):
    path = brief(tmp_path, "ROWS: AA1\n")
    path.chmod(0)
    try:
        proc = cli("parse", str(path))
    finally:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    assert (proc.returncode, proc.stderr) == (3, "launch_seat_rows_brief_unsafe\n")


def test_a_swap_after_the_open_does_not_change_what_is_read(tmp_path, monkeypatch):
    path = brief(tmp_path, "ROWS: AA1\n")
    other = brief(tmp_path, "ROWS: EVIL9\n", "other.md")
    real_open = os.open
    swapped = []

    def open_then_swap(name, flags, *rest):
        fd = real_open(name, flags, *rest)
        if os.fspath(name) == str(path) and not swapped:
            os.replace(other, path)
            swapped.append(True)
        return fd

    monkeypatch.setattr(launch_rows.os, "open", open_then_swap)
    assert launch_rows.parse(str(path), None) == ["AA1"]
    assert swapped and path.read_text(encoding="utf-8") == "ROWS: EVIL9\n"


# --- the success rule and the token table (T9 iii) --------------------------


TOKENS = [
    "row_item_loop_held", "row_item_loop_managed", "row_item_not_found",
    "row_item_usage", "row_item_bad_label", "row_item_round_not_a_row",
    "row_item_read_failed", "row_item_ledger_failed", "row_item_test_hook_failed",
    "row_item_held", "row_item_not_holder", "row_item_not_claimable", "row_item_closed",
    "row_item_key_conflict", "row_item_parent_missing", "row_item_source_taken",
    "row_item_stale_revision", "row_item_internal",
]


@pytest.mark.parametrize("token", TOKENS)
def test_a_token_with_rc_0_and_a_good_status_line_is_a_failure(token):
    ok, value = launch_rows.classify(
        "claim", "AA1", False, 0, "row-item claim AA1: no-op revision=7\nfooter\n",
        f"{token} AA1 -- message\n", None,
    )
    assert (ok, value) == (False, token)


@pytest.mark.parametrize("token", TOKENS)
def test_a_token_under_check_is_a_failure(token):
    ok, value = launch_rows.classify(
        "claim", "AA1", True, 0, "row-item claim AA1: check no-op\n", f"{token} AA1\n", None,
    )
    assert (ok, value) == (False, token)


@pytest.mark.parametrize(
    "verb, check, line",
    [
        ("claim", False, "row-item claim AA1: written=2 revision=19"),
        ("claim", False, "row-item claim rm-AA1: no-op revision=4"),
        ("ensure", False, "row-item ensure AA1: written=2 revision=2"),
        ("link-session", False, "row-item link-session AA1: written=1 revision=9"),
        ("claim", True, "row-item claim AA1: check would-write=1"),
        ("ensure", True, "row-item ensure AA1: check would-write=2"),
        ("claim", True, "row-item claim rm-AA1: check no-op"),
    ],
)
def test_the_status_line_forms_succeed(verb, check, line):
    ok, value = launch_rows.classify(verb, "AA1", check, 0, line + "\nfooter\n", "", None)
    assert ok and value in ("AA1", "rm-AA1")


@pytest.mark.parametrize(
    "verb, check, rc, stdout, stderr, token",
    [
        ("claim", False, 0, "row-item claim AA1: finding row_item_loop_held\nf\n", "", "row_item_loop_held"),
        ("claim", False, 0, "row-item claim AA1: check no-op\n", "", "unparsed"),
        ("claim", True, 0, "row-item claim AA1: no-op revision=3\n", "", "unparsed"),
        ("claim", False, 0, "row-item ensure AA1: written=1 revision=3\n", "", "unparsed"),
        ("claim", False, 0, "row-item claim AA2: written=1 revision=3\n", "", "unparsed"),
        ("claim", False, 0, "row-item claim xrm-AA1: written=1 revision=3\n", "", "unparsed"),
        ("claim", False, 0, " row-item claim AA1: written=1 revision=3\n", "", "unparsed"),
        ("claim", False, 0, "row-item claim AA1: written=1 revision=3 extra\n", "", "unparsed"),
        ("claim", False, 0, "", "", "unparsed"),
        ("claim", False, 1, "row-item claim AA1: written=1 revision=3\n", "", "unparsed"),
        ("claim", False, 2, "", "Traceback (most recent call last):\n", "unparsed"),
        ("claim", False, 2, "", "warning\nrow_item_read_failed AA1 -- db_symlink\n", "row_item_read_failed"),
    ],
)
def test_anything_else_is_a_failure(verb, check, rc, stdout, stderr, token):
    assert launch_rows.classify(verb, "AA1", check, rc, stdout, stderr, None) == (False, token)


def test_a_note_mentioning_a_token_mid_line_does_not_fail_a_good_call():
    ok, _ = launch_rows.classify(
        "claim", "AA1", False, 0, "row-item claim AA1: written=1 revision=3\n",
        "note: row_item_held later\n", None,
    )
    assert ok


def test_a_timeout_is_reported_after_any_stderr_token():
    assert launch_rows.classify("claim", "AA1", False, None, "", "", "timeout") == (False, "timeout")
    assert launch_rows.classify(
        "claim", "AA1", False, None, "", "row_item_held AA1\n", "timeout",
    ) == (False, "row_item_held")


# --- the bounded runner -----------------------------------------------------


def stub(tmp_path: Path, body: str, name: str = "row-item-stub") -> Path:
    path = tmp_path / name
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def run_cli(helper: Path, *argv: str, timeout: str = "15", bound: float = 30):
    return cli("run", "--timeout", timeout, "--helper", str(helper), "--", *argv, timeout=bound)


def test_the_runner_reports_ok_with_the_item(tmp_path):
    helper = stub(tmp_path, 'printf "row-item claim rm-AA1: written=2 revision=5\\nfooter\\n"\n')
    proc = run_cli(helper, "claim", "AA1", "--seat", "S")
    assert (proc.returncode, proc.stdout) == (0, "ok 0 rm-AA1\n")


def test_the_runner_reads_a_finding_with_rc_0_as_a_failure(tmp_path):
    helper = stub(
        tmp_path,
        'printf "row_item_loop_held AA1\\n" >&2\n'
        'printf "row-item claim AA1: finding row_item_loop_held\\nfooter\\n"\n',
    )
    proc = run_cli(helper, "claim", "AA1", "--seat", "S")
    assert (proc.returncode, proc.stdout) == (0, "fail 0 row_item_loop_held\n")


def test_the_runner_reports_rc_and_token_on_not_found(tmp_path):
    helper = stub(tmp_path, 'printf "row_item_not_found AA1\\n" >&2\nexit 1\n')
    proc = run_cli(helper, "claim", "AA1", "--seat", "S", "--check")
    assert proc.stdout == "fail 1 row_item_not_found\n"


def test_the_runner_passes_the_arguments_through_and_closes_stdin(tmp_path):
    log = tmp_path / "argv.log"
    helper = stub(
        tmp_path,
        f'printf "%s\\n" "$@" >"{log}"\n'
        'if read -r line; then echo "stdin was open" >&2; exit 9; fi\n'
        'printf "row-item claim AA1: check no-op\\n"\n',
    )
    proc = run_cli(helper, "claim", "AA1", "--seat", "S", "--ttl", "43200", "--check")
    assert proc.stdout == "ok 0 AA1\n"
    assert log.read_text().split("\n")[:-1] == ["claim", "AA1", "--seat", "S", "--ttl", "43200", "--check"]


def test_a_helper_that_cannot_start_is_unparsed(tmp_path):
    proc = run_cli(tmp_path / "absent", "claim", "AA1")
    assert (proc.returncode, proc.stdout) == (0, "fail - unparsed\n")


def test_the_timeout_kills_the_whole_process_group(tmp_path):
    marker = tmp_path / "late-write"
    pidfile = tmp_path / "grandchild.pid"
    # A grandchild in the same group (double-forked, no new session) writes
    # at 4 s while the helper itself sleeps; the bound is 2 s.
    helper = stub(
        tmp_path,
        f'( ( sleep 4; echo late >"{marker}" ) & echo $! >"{pidfile}" ) &\n'
        'sleep 60\n',
    )
    started = time.monotonic()
    proc = run_cli(helper, "claim", "AA1", "--check", timeout="2")
    elapsed = time.monotonic() - started
    assert proc.stdout == "fail - timeout\n"
    assert elapsed < 12
    time.sleep(max(0.0, 6 - elapsed))
    assert not marker.exists(), "a process of the helper's group outlived the timeout"


def test_a_group_still_present_after_the_bound_is_unreaped(tmp_path, monkeypatch):
    helper = stub(tmp_path, "sleep 60\n")
    monkeypatch.setattr(launch_rows, "group_gone", lambda pgid: False)
    monkeypatch.setattr(launch_rows, "TERM_GRACE", 0.2)
    monkeypatch.setattr(launch_rows, "REAP_BOUND", 0.5)
    assert launch_rows.run(1, str(helper), ["claim", "AA1"]) == (False, "-", "timeout_unreaped")


@pytest.mark.parametrize("ends_gone, expected", [(True, "timeout"), (False, "timeout_unreaped")])
@pytest.mark.parametrize("refused", [signal.SIGTERM, signal.SIGKILL])
def test_a_permission_error_from_either_signal_is_passed_over(monkeypatch, refused, ends_gone, expected):
    # macOS answers EPERM for a group whose only members have ended and are not
    # yet reaped. The calls and the clock are stand-ins, so no signal is sent
    # and no time passes.
    pgid = 4242
    now = [0.0]
    sent = []

    def killpg(group, signum):
        assert group == pgid
        if signum == 0:
            if ends_gone and refused in sent:
                raise ProcessLookupError
            raise PermissionError
        sent.append(signum)
        if signum == refused:
            raise PermissionError

    def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(launch_rows, "os", SimpleNamespace(killpg=killpg))
    monkeypatch.setattr(launch_rows, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
    proc = SimpleNamespace(poll=lambda: -15, wait=lambda timeout: -15)
    assert launch_rows.stop_group(proc, pgid) == expected
    assert sent == [signal.SIGTERM, signal.SIGKILL]


@pytest.mark.parametrize("value", ["0", "-1", "abc", "3601", "1.5", ""])
def test_a_bad_timeout_is_a_usage_error(tmp_path, value):
    helper = stub(tmp_path, 'printf "row-item claim AA1: check no-op\\n"\n')
    proc = run_cli(helper, "claim", "AA1", "--check", timeout=value)
    assert (proc.returncode, proc.stdout) == (64, "")


@pytest.mark.parametrize("args", [[], ["parse"], ["run"], ["other"], ["parse", "x", "--bogus"]])
def test_usage_errors_exit_64(args):
    assert cli(*args).returncode == 64


# --- S4 and S5: isolated mode and stdlib-only imports (T15) ------------------


def test_every_launcher_invocation_runs_isolated():
    lines = LAUNCHER.read_text(encoding="utf-8").splitlines()
    runs = [line for line in lines if re.search(r'python3\b[^\n]*"\$launch_rows_helper"', line)]
    # The ROWS parse, the ITEMS parse of a continuation, and the runner.
    assert len(runs) == 3, runs
    for line in runs:
        assert 'python3 -I "$launch_rows_helper"' in line, line
    for line in lines:
        if "launch_rows_helper" in line and "python3" not in line:
            assert re.search(r'launch_rows_helper=|\[ -f "\$launch_rows_helper" \]', line), line


def test_the_helper_imports_only_the_standard_library():
    tree = ast.parse(HELPER.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "a relative import"
            names.add(node.module.split(".")[0])
    foreign = sorted(name for name in names
                     if name != "__future__" and name not in sys.stdlib_module_names)
    assert foreign == [], foreign


# --- the ITEMS grammar (a continuation packet's ids) ---------------------------


LEDGER_DRIFT = load_by_path("ledger_drift_pin", HERE.parents[2] / "scripts" / "ledger-drift.py")
PACKET_WRITER = load_by_path("packet_writer_pin", HERE.parents[1] / "orchestrate" / "packet_writer.py")

# Valid lines, statuses holding commas, prose, and a near miss of each reason.
ITEMS_PIN_LINES = [
    "ITEMS: X1",
    "ITEMS: X1, X2",
    "ITEMS: X1 (in review), X2",
    "ITEMS: A (waiting, blocked), B",
    "ITEMS: A (waiting, blocked, again), B (done)",
    "ITEMS: x.y_z-9 (s), Q",
    "ITEMS: X1 (a), X2 (b), X3",
    "prose about items",
    "Items in flight are listed below",
    "ROWS: X1",
    "",
    "Items: X1",
    "ITEMS : X1",
    "  ITEMS: X1",
    "- ITEMS: X1",
    "> ITEMS: X1",
    "ITEMS:",
    "ITEMS:X1",
    "ITEMS:  X1",
    "ITEMS: X1,",
    "ITEMS: X1,, X2",
    "ITEMS: X1 ,X2",
    "ITEMS: X1,  X2",
    "ITEMS: X1 (open",
    "ITEMS: X1 ((a)), X2",
    "ITEMS: X1 (), X2",
    "ITEMS: X1,X2",
    "ITEMS: X1 X2",
    "ITEMS: X1(a)",
    "ITEMS: -X1",
    "ITEMS: X1 (a) (b)",
]


def drift_parse(line: str):
    try:
        return ("ids", LEDGER_DRIFT.parse_items_line(line))
    except ValueError as refusal:
        return ("refused", str(refusal))


def rows_parse(line: str):
    try:
        return ("ids", launch_rows.parse_items_line(line))
    except launch_rows.GrammarError as refusal:
        return ("refused", str(refusal))


def writer_parse(line: str):
    reasons = PACKET_WRITER.items_line_reasons(line)
    if reasons:
        return ("refused", reasons[0])
    return ("ids", launch_rows.parse_items_line(line))


@pytest.mark.parametrize("line", ITEMS_PIN_LINES)
def test_the_three_items_grammars_agree_line_by_line(line):
    # E2: ledger-drift's parser, launch_rows --grammar items and packet_writer's
    # lint give the same ids and the same refusal reason for every line.
    expected = drift_parse(line)
    assert rows_parse(line) == expected, line
    assert writer_parse(line) == expected, line


def test_the_pin_covers_every_refusal_reason():
    reasons = {drift_parse(line)[1] for line in ITEMS_PIN_LINES if drift_parse(line)[0] == "refused"}
    assert reasons == {"items_line_indent", "items_line_bullet", "items_line_prefix", "items_line_empty",
                       "items_line_spacing", "items_line_empty_slot", "items_line_parens",
                       "items_line_malformed"}


@pytest.mark.parametrize("line", [line for line in ITEMS_PIN_LINES if drift_parse(line)[0] == "refused"])
def test_the_items_cli_refuses_a_near_miss_by_its_name(tmp_path, line):
    proc = cli("parse", str(brief(tmp_path, f"# Packet\n\n{line}\n")), "--grammar", "items")
    assert (proc.returncode, proc.stdout) == (2, "")
    assert proc.stderr == f"launch_seat_{drift_parse(line)[1]}\n"


def test_the_items_cli_prints_the_ids_of_every_line_once_in_order(tmp_path):
    text = ("# Packet\n\nITEMS: X1 (in review, waiting), X2\nprose\nITEMS: X3, X1 (done)\n"
            "ROWS: R1\n")
    proc = cli("parse", str(brief(tmp_path, text)), "--grammar", "items")
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "X1\nX2\nX3\n", "")


def test_the_items_cli_with_no_line_prints_nothing(tmp_path):
    proc = cli("parse", str(brief(tmp_path, "# Packet\nROWS: R1\n")), "--grammar", "items")
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")


def test_the_items_cli_reads_a_packet_that_is_not_utf8(tmp_path):
    proc = cli("parse", str(brief(tmp_path, b"\xff\xfe prose\nITEMS: X1\n")), "--grammar", "items")
    assert (proc.returncode, proc.stdout) == (0, "X1\n")


def test_the_items_cli_reads_through_the_checked_descriptor(tmp_path):
    target = brief(tmp_path, "ITEMS: X1\n", name="real.txt")
    (tmp_path / "link.txt").symlink_to(target)
    proc = cli("parse", str(tmp_path / "link.txt"), "--grammar", "items")
    assert (proc.returncode, proc.stderr) == (3, "launch_seat_rows_brief_unsafe\n")


@pytest.mark.parametrize("args", [["--grammar", "items", "--rows", "X1"],
                                  ["--rows", "X1", "--grammar", "items"],
                                  ["--grammar", "items", "--grammar", "items"],
                                  ["--grammar", "other"]])
def test_the_items_grammar_takes_no_rows_flag(tmp_path, args):
    assert cli("parse", str(brief(tmp_path, "ITEMS: X1\n")), *args).returncode == 64


# --- run --detail: who holds a held item ----------------------------------------


@pytest.mark.parametrize(
    ("stderr_line", "holder"),
    [("row_item_held s2@22222222-2222-4222-8222-2222222222a2",
      "s2@22222222-2222-4222-8222-2222222222a2"),
     ("row_item_held seat-b", "seat-b"),
     ("row_item_held", "-"),
     ("row_item_held bad;holder", "-")],
)
def test_detail_names_the_holder_of_a_held_item(tmp_path, stderr_line, holder):
    helper = stub(tmp_path, f'printf "%s\\n" "{stderr_line}" >&2\nexit 3\n')
    proc = cli("run", "--detail", "--timeout", "15", "--helper", str(helper), "--", "claim", "AA1", "--seat", "me")
    assert proc.stdout == f"fail 3 row_item_held {holder}\n"


def test_without_detail_a_held_item_is_the_three_field_line(tmp_path):
    helper = stub(tmp_path, 'printf "row_item_held s2\\n" >&2\nexit 3\n')
    assert run_cli(helper, "claim", "AA1", "--seat", "me").stdout == "fail 3 row_item_held\n"


def test_detail_leaves_every_other_line_unchanged(tmp_path):
    helper = stub(tmp_path, 'printf "row_item_not_claimable closed\\n" >&2\nexit 3\n')
    proc = cli("run", "--detail", "--timeout", "15", "--helper", str(helper), "--", "claim", "AA1", "--seat", "me")
    assert proc.stdout == "fail 3 row_item_not_claimable\n"
