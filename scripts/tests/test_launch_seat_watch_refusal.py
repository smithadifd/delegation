import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading

import pytest


ROOT = Path(__file__).resolve().parents[2]
LAUNCH = Path(os.environ.get("LAUNCH_SEAT_TEST_SCRIPT", ROOT / "scripts" / "launch-seat.sh"))
SESSION_ID = "12345678-1234-4abc-8def-123456789abc"
MODEL = "claude-opus-5-5"
WORKSPACE = "workspace:42"
PREDECESSOR = "previous-launch"
PREDECESSOR_SESSION_ID = "87654321-4321-4abc-8def-cba987654321"
PREDECESSOR_WORKSPACE = "workspace:41"


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def launcher_fixture(tmp_path: Path):
    home = tmp_path / "home"
    cwd = tmp_path / "cwd"
    scratch = tmp_path / "scratch"
    bin_dir = tmp_path / "bin"
    state = tmp_path / "cmux-state"
    cmux_log = tmp_path / "cmux.log"
    pgrep_state = tmp_path / "pgrep-state"
    for path in (home, cwd, bin_dir):
        path.mkdir()
    (home / ".claude.json").write_text(json.dumps({"projects": {
        str(cwd.resolve()): {"hasTrustDialogAccepted": True}}}), encoding="utf-8")
    brief = tmp_path / "brief.md"
    brief.write_text("fixture brief\n", encoding="utf-8")

    slug = str(cwd.resolve()).replace("/", "-")
    transcript = home / ".claude" / "projects" / slug / f"{SESSION_ID}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {"usage": {"input_tokens": 1000}},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    os.utime(transcript, (1, 1))

    cmux = bin_dir / "cmux"
    _write_executable(
        cmux,
        f"""#!{sys.executable}
import json
import os
from pathlib import Path
import sys

state = Path(os.environ["FAKE_CMUX_STATE"])
log = Path(os.environ["FAKE_CMUX_LOG"])
with log.open("a", encoding="utf-8") as handle:
    handle.write("\\t".join(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
if args[:1] == ["new-workspace"]:
    if os.environ.get("FAKE_CMUX_FAIL_BEFORE_CREATE") == "1":
        raise SystemExit(1)
    # FAKE_CMUX_CREATE_SEQ: one outcome per new-workspace attempt, in order
    # (transient = the real cmux refused-socket line, errno 61;
    # transient-ws = the same, but a workspace was created and reported first;
    # other = a different error; ok = succeed).
    sequence = os.environ.get("FAKE_CMUX_CREATE_SEQ")
    if sequence:
        attempt = sum(1 for line in log.read_text(encoding="utf-8").splitlines()
                      if line.startswith("new-workspace"))
        outcome = sequence.split(",")[attempt - 1]
        if outcome != "ok":
            if outcome == "transient-ws":
                with state.open("a", encoding="utf-8") as handle:
                    handle.write("{WORKSPACE}\\n")
                print("created {WORKSPACE}")
            if outcome.startswith("transient"):
                print("Error: Failed to connect to socket at /tmp/cmux.sock (Connection refused, errno 61)", file=sys.stderr)
            else:
                print("Error: new_workspace_failed (errno 22)", file=sys.stderr)
            raise SystemExit(1)
    with state.open("a", encoding="utf-8") as handle:
        handle.write("{WORKSPACE}\\n")
    if os.environ.get("FAKE_CMUX_NO_OUTPUT") != "1":
        print("created " + ("unknown" if os.environ.get("FAKE_CMUX_UNPARSED") == "1" else "{WORKSPACE}"))
elif args[:1] == ["send"]:
    text = args[-1]
    # FAKE_CMUX_SEND_ERRORS: what each send in turn answers on stderr before it
    # exits 1, as a JSON list; a send past the end of the list, or whose entry
    # is null, succeeds. Only a successful send is typed (<log>.typed).
    send_errors = json.loads(os.environ.get("FAKE_CMUX_SEND_ERRORS", "[]"))
    send_number = sum(1 for line in log.read_text(encoding="utf-8").splitlines()
                      if line.startswith("send\\t"))
    if send_number <= len(send_errors) and send_errors[send_number - 1] is not None:
        print(send_errors[send_number - 1], file=sys.stderr)
        raise SystemExit(1)
    with Path(str(log) + ".typed").open("a", encoding="utf-8") as handle:
        handle.write(text + "\\n")
    if text.startswith("claude ") and " --session-id " in text:
        # The seat takes the session id the launcher put on its start line and
        # writes its transcript under that id (here: the fixture transcript,
        # hard-linked so every write to it shows under the seat's own name).
        session_id = text.split(" --session-id ", 1)[1].split()[0]
        Path(os.environ["FAKE_SESSION_FILE"]).write_text(session_id, encoding="utf-8")
        seat_transcript = Path(os.environ["FAKE_SEAT_TRANSCRIPT"])
        target = seat_transcript.with_name(session_id + ".jsonl")
        if not target.exists():
            os.link(seat_transcript, target)
    if os.environ.get("FAKE_CMUX_WRITE_ON_SEND") == "1":
        with Path(os.environ["FAKE_TRANSCRIPT"]).open("a", encoding="utf-8") as handle:
            handle.write("started\\n")
elif args[:1] == ["read-screen"]:
    print("Working on the requested change")
elif args[:2] == ["workspace", "list"]:
    if state.exists():
        print(state.read_text(encoding="utf-8").strip() + " refused-seat")
elif args[:4] == ["--id-format", "both", "workspace", "list"]:
    # Each recorded ref, followed by the UUID this fake gives it.
    if state.exists():
        for ref in state.read_text(encoding="utf-8").split():
            number = int(ref.partition(":")[2])
            print(f"{{ref}} 00000000-0000-4000-8000-{{number:012d}} refused-seat")
elif args[:1] == ["close-workspace"]:
    if os.environ.get("FAKE_CMUX_FAIL_CLOSE") == "1":
        raise SystemExit(1)
    if len(args) != 3 or args[1] != "--workspace":
        raise SystemExit(9)
    closing = args[2]
    if closing.startswith("00000000-0000-4000-8000-"):
        closing = "workspace:" + str(int(closing.rsplit("-", 1)[1]))
    remaining = [
        line for line in state.read_text(encoding="utf-8").splitlines()
        if line != closing
    ]
    if remaining:
        state.write_text("\\n".join(remaining) + "\\n", encoding="utf-8")
    else:
        state.unlink(missing_ok=True)
if os.environ.get("FAKE_CMUX_FAIL_CALL") == str(len(log.read_text(encoding="utf-8").splitlines())):
    if os.environ.get("FAKE_CMUX_FAIL_MESSAGE"):
        print(os.environ["FAKE_CMUX_FAIL_MESSAGE"], file=sys.stderr)
    raise SystemExit(1)
""",
    )

    pgrep = bin_dir / "pgrep"
    _write_executable(
        pgrep,
        f"""#!{sys.executable}
from pathlib import Path
import os

state = Path(os.environ["FAKE_PGREP_STATE"])
count = int(state.read_text() if state.exists() else "0") + 1
state.write_text(str(count))
if count >= 2:
    print("4242")
""",
    )

    ps = bin_dir / "ps"
    _write_executable(
        ps,
        f"""#!{sys.executable}
import os
from pathlib import Path
import sys

if "4242" in sys.argv and ("-ww" in sys.argv or os.environ.get("FAKE_PS_LIVE") == "1"):
    session_file = Path(os.environ["FAKE_SESSION_FILE"])
    queries = Path(str(session_file) + ".queries")
    if "-ww" in sys.argv:
        count = int(queries.read_text() if queries.exists() else "0") + 1
        queries.write_text(str(count))
    else:
        count = 0
    session_arg = ""
    if session_file.exists():
        session_arg = " --session-id " + session_file.read_text(encoding="utf-8")
    # FAKE_PS_NO_SESSION: the seat is found at readiness (first command-line
    # query) but its session id can no longer be read afterwards.
    if os.environ.get("FAKE_PS_NO_SESSION") == "1" and count > 1:
        session_arg = ""
    # FAKE_PS_GROW: the seat writes to its transcript during each liveness
    # query. The launcher makes that query just before it compares the
    # transcript with the recorded baseline.
    if "-ww" not in sys.argv and os.environ.get("FAKE_PS_GROW") == "1":
        with Path(os.environ["FAKE_TRANSCRIPT"]).open("a", encoding="utf-8") as handle:
            handle.write("growing\\n")
    print("claude --model {MODEL}" + session_arg)
else:
    raise SystemExit(1)
""",
    )

    detach = bin_dir / "detach-watcher"
    _write_executable(
        detach,
        f"""#!{sys.executable}
import os
from pathlib import Path
import sys

if os.environ.get("FAKE_DETACH_FAIL") == "1":
    raise SystemExit(1)
pid_file = Path(sys.argv[1])
args = sys.argv[3:]
def option(name):
    return args[args.index(name) + 1]
scratch = Path(option("--scratch"))
ready = Path(option("--ready-file"))
transcript = Path(os.environ["FAKE_TRANSCRIPT"])
metadata = transcript.stat()
pid_file.write_text("999999\\n", encoding="ascii")
ready.write_text(
    "\\t".join(("999999", option("--session-id"), str(scratch),
                 str(metadata.st_dev), str(metadata.st_ino))) + "\\n",
    encoding="utf-8",
)
""",
    )

    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "FAKE_CMUX_STATE": str(state),
            "FAKE_CMUX_LOG": str(cmux_log),
            "FAKE_PGREP_STATE": str(pgrep_state),
            "FAKE_TRANSCRIPT": str(transcript),
            "FAKE_SEAT_TRANSCRIPT": str(transcript),
            "FAKE_SESSION_FILE": str(tmp_path / "seat-session-id"),
            "LAUNCH_SEAT_PS": str(ps),
            "LAUNCH_SEAT_DETACH_WATCHER": str(detach),
            "LAUNCH_SEAT_BIRTH_GRACE_SECONDS": "1",
            "LAUNCH_SEAT_SOT_REPOS": "fixture-never-matches",
        }
    )
    argv = [
        str(LAUNCH),
        "--kind",
        "CHART",
        "--harness",
        "claude",
        "--model",
        MODEL,
        "--cwd",
        str(cwd),
        "--brief",
        str(brief),
        "--scratch",
        str(scratch),
        "--name",
        "refused-seat",
        "--cmux",
        str(cmux),
        "--pgrep",
        str(pgrep),
        "--no-census",
        "--ready-timeout",
        "0",
    ]

    def run(*extra: str, env_update=None):
        run_env = env.copy()
        if env_update:
            run_env.update(env_update)
        return subprocess.run(
            [*argv, *extra],
            text=True,
            capture_output=True,
            env=run_env,
            timeout=20,
            check=False,
        )

    return {
        "run": run,
        "env": env,
        "cmux": cmux,
        "state": state,
        "log": cmux_log,
        "scratch": scratch,
        "watch_scratch": scratch / "watch-refused-seat",
        "cwd": cwd,
        "brief": brief,
    }


def _lines(path: Path):
    return [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()]


REFUSAL_SITES = [
    pytest.param({"FAKE_PS_NO_SESSION": "1"}, True, id="no-session-id"),
    pytest.param({"FAKE_DETACH_FAIL": "1"}, True, id="detach-failed"),
    pytest.param({}, True, id="detached-watcher-mismatch"),
]


def _close_calls(launcher_fixture):
    return [
        line
        for line in launcher_fixture["log"].read_text(encoding="utf-8").splitlines()
        if line.startswith("close-workspace\t")
    ]


def _assert_launch_identity(launcher_fixture):
    lifecycle = _lines(launcher_fixture["scratch"] / "seat-lifecycle.tsv")
    rows = [
        row
        for row in lifecycle
        if row[2] == "refused-seat" and row[1] == "launch"
    ]
    assert len(rows) == 1, "refused watcher arm must retain one launch identity"
    assert rows[0][5:10] == [WORKSPACE, "-", "4242", "workspace", "-"]
    ledger = _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")
    launched = [
        row for row in ledger
        if row[7:10] == [WORKSPACE, "4242", "launched"]
    ]
    assert len(launched) == 1, "refused watcher arm must remain successor evidence"


@pytest.mark.parametrize("site_env,creates_watch_scratch", REFUSAL_SITES)
def test_refusal_closes_exact_workspace_and_prints_outcome(
    launcher_fixture, site_env, creates_watch_scratch
):
    result = launcher_fixture["run"](env_update=site_env)

    assert result.returncode == 2
    # The whole stdout must be exactly one start line: no stray output
    # before or after it, and nothing else on the line.
    stdout_lines = result.stdout.splitlines()
    assert len(stdout_lines) == 1 and result.stdout == stdout_lines[0] + "\n", (
        f"stdout must be exactly one Claude start line; stdout={result.stdout!r}"
    )
    session_id = Path(launcher_fixture["env"]["FAKE_SESSION_FILE"]).read_text(encoding="utf-8")
    assert shlex.split(stdout_lines[0]) == [
        "claude",
        "--model",
        MODEL,
        "--name",
        "refused-seat",
        "--effort",
        "medium",
        "--session-id",
        session_id,
    ], "refused watcher start line must exactly preserve model, seat name and launch session id"
    assert result.stderr == (
        f"WATCH-UNARMED workspace-closed workspace={WORKSPACE}\n"
        "launch_seat_watch_unarmed\n"
    )
    assert not launcher_fixture["state"].exists()
    assert not launcher_fixture["watch_scratch"].exists()
    assert _close_calls(launcher_fixture) == [
        f"close-workspace\t--workspace\t{WORKSPACE}"
    ]
    _assert_launch_identity(launcher_fixture)


def test_live_process_with_growing_transcript_keeps_workspace(launcher_fixture):
    transcript = Path(launcher_fixture["env"]["FAKE_TRANSCRIPT"])
    stopped = threading.Event()
    def write_growth():
        while not stopped.wait(0.1):
            with transcript.open("a", encoding="utf-8") as handle:
                handle.write("growing\n")
    writer = threading.Thread(target=write_growth)
    writer.start()
    try:
        result = launcher_fixture["run"](env_update={"FAKE_PS_NO_SESSION": "1", "FAKE_PS_LIVE": "1"})
    finally:
        stopped.set()
        writer.join()

    assert result.returncode == 2
    assert launcher_fixture["state"].exists(), "a live process must retain its workspace"
    assert launcher_fixture["state"].read_text(encoding="utf-8") == f"{WORKSPACE}\n", "a live process must retain its workspace"
    assert _close_calls(launcher_fixture) == [], "a live process must not trigger workspace closure"
    assert f"pid=4242 workspace={WORKSPACE}" in result.stderr
    assert "watch_unarmed_unverified" in (launcher_fixture["scratch"] / "launch-ledger.tsv").read_text(encoding="utf-8")


def test_known_live_session_prints_watch_command(launcher_fixture):
    result = launcher_fixture["run"](env_update={
        "FAKE_DETACH_FAIL": "1", "FAKE_PS_LIVE": "1", "FAKE_PS_GROW": "1"
    })

    assert result.returncode == 2
    assert launcher_fixture["state"].exists(), "a live process must retain its workspace"
    assert _close_calls(launcher_fixture) == []
    assert f"launch-seat.sh watch --harness claude --model {MODEL}" in result.stderr
    session_id = Path(launcher_fixture["env"]["FAKE_SESSION_FILE"]).read_text(encoding="utf-8")
    assert f"--session-id {session_id}" in result.stderr
    assert f"--workspace {WORKSPACE}" in result.stderr
    assert "watch_unarmed_seat_live" in (launcher_fixture["scratch"] / "launch-ledger.tsv").read_text(encoding="utf-8")


def test_known_live_session_with_static_transcript_is_unverified(launcher_fixture):
    result = launcher_fixture["run"](env_update={"FAKE_DETACH_FAIL": "1", "FAKE_PS_LIVE": "1"})

    assert result.returncode == 2
    assert launcher_fixture["state"].read_text(encoding="utf-8") == f"{WORKSPACE}\n"
    assert _close_calls(launcher_fixture) == []
    ledger = _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")
    assert ledger[-1][9] == "watch_unarmed_unverified"


@pytest.mark.parametrize("failure", ["unparsed", "send-start", "enter-start", "send-pointer", "enter-pointer"])
def test_incomplete_launch_closes_workspace_and_records_refusal(launcher_fixture, failure):
    settings = {"FAKE_CMUX_UNPARSED": "1"} if failure == "unparsed" else {
        # Call 4 is the UUID listing: a launch records its rows as soon as the
        # pid is known, before the pointer is sent.
        "FAKE_CMUX_FAIL_CALL": str({"send-start": 2, "enter-start": 3, "send-pointer": 5, "enter-pointer": 6}[failure])
    }
    result = launcher_fixture["run"]("--no-watch", env_update=settings)

    assert result.returncode != 0
    assert "launch_seat_launch_incomplete" in result.stderr, "every incomplete launch must print a refusal"
    ledger = _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")
    # A pid known before the failure means its launched row was written first;
    # the refusal is still the last status, which hides the launch row.
    expected = ["launched", "launch_refused"] if failure in ("send-pointer", "enter-pointer") else ["launch_refused"]
    assert [row[9] for row in ledger] == expected, "every incomplete launch must record a refusal"
    if failure == "unparsed":
        assert launcher_fixture["state"].exists(), "an unreported workspace cannot be safely closed"
    else:
        assert not launcher_fixture["state"].exists(), "an incomplete launch must close its workspace"


def test_failed_create_with_workspace_response_is_recorded_and_closed(launcher_fixture):
    result = launcher_fixture["run"]("--no-watch", env_update={"FAKE_CMUX_FAIL_CALL": "1"})

    assert result.returncode == 3
    assert "launch_seat_new_workspace_failed" in result.stderr, "failed creation must print a refusal"
    ledger = _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")
    assert [row[9] for row in ledger] == ["new_workspace_failed"], "failed creation must record a refusal"
    assert not launcher_fixture["state"].exists(), "a partial workspace must be closed"


def test_failed_create_without_workspace_response_leaves_unknown_workspace(launcher_fixture):
    result = launcher_fixture["run"]("--no-watch", env_update={
        "FAKE_CMUX_FAIL_CALL": "1", "FAKE_CMUX_NO_OUTPUT": "1"
    })

    assert result.returncode == 3
    assert "launch_seat_new_workspace_failed" in result.stderr
    ledger = _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")
    assert ledger[0][7:10] == ["-", "-", "new_workspace_failed"]
    assert launcher_fixture["state"].exists(), "an unreported partial workspace cannot be attributed"
    assert _close_calls(launcher_fixture) == []


def test_failed_create_does_not_close_preexisting_named_workspace(launcher_fixture):
    launcher_fixture["state"].write_text(f"{WORKSPACE}\n", encoding="utf-8")
    result = launcher_fixture["run"]("--no-watch", env_update={
        "FAKE_CMUX_FAIL_BEFORE_CREATE": "1", "FAKE_CMUX_NO_OUTPUT": "1"
    })

    assert result.returncode == 3
    assert launcher_fixture["state"].exists(), "a preexisting workspace must survive failed creation"
    assert launcher_fixture["state"].read_text(encoding="utf-8") == f"{WORKSPACE}\n", "a preexisting workspace must survive failed creation"
    assert _close_calls(launcher_fixture) == [], "failed creation must not close a workspace it did not create"
    assert _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")[0][7:10] == ["-", "-", "new_workspace_failed"]


def _retry_env(tmp_path: Path, sequence: str):
    """A recording `sleep` first on PATH keeps the retry wait out of wall time."""
    stub_dir = tmp_path / "sleep-bin"
    stub_dir.mkdir()
    sleep_log = tmp_path / "sleep.log"
    _write_executable(
        stub_dir / "sleep",
        f"#!/bin/sh\nprintf '%s\\n' \"$*\" >>'{sleep_log}'\n",
    )
    return sleep_log, {
        "FAKE_CMUX_CREATE_SEQ": sequence,
        "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}",
    }


def _new_workspace_calls(launcher_fixture):
    return [line for line in launcher_fixture["log"].read_text(encoding="utf-8").splitlines()
            if line.startswith("new-workspace")]


def test_transient_create_failure_retries_once_and_launches(launcher_fixture, tmp_path):
    sleep_log, env_update = _retry_env(tmp_path, "transient,ok")
    result = launcher_fixture["run"]("--no-watch", env_update=env_update)

    assert result.returncode == 0, result.stderr
    assert len(_new_workspace_calls(launcher_fixture)) == 2, "one transient failure must be retried exactly once"
    statuses = [row[9] for row in _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")]
    assert statuses == ["new_workspace_failed", "launched"], "both attempts must be in the ledger"
    assert "launch_seat_new_workspace_failed" not in result.stderr
    assert sleep_log.read_text(encoding="utf-8").splitlines()[0] == "1", "the retry waits a short fixed 1 s"


def test_two_transient_create_failures_refuse_after_one_retry(launcher_fixture, tmp_path):
    _, env_update = _retry_env(tmp_path, "transient,transient,ok")
    result = launcher_fixture["run"]("--no-watch", env_update=env_update)

    assert result.returncode == 3
    assert "launch_seat_new_workspace_failed" in result.stderr
    assert len(_new_workspace_calls(launcher_fixture)) == 2, "the retry happens once and never twice"
    statuses = [row[9] for row in _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")]
    assert statuses == ["new_workspace_failed", "new_workspace_failed"], "both attempts must be in the ledger"


def test_transient_failure_with_closed_workspace_retries_once(launcher_fixture, tmp_path):
    _, env_update = _retry_env(tmp_path, "transient-ws,ok")
    result = launcher_fixture["run"]("--no-watch", env_update=env_update)

    assert result.returncode == 0, result.stderr
    assert len(_new_workspace_calls(launcher_fixture)) == 2, "a cleanly closed failed workspace is retried once"
    assert _close_calls(launcher_fixture) == [f"close-workspace\t--workspace\t{WORKSPACE}"], "the failed workspace is closed before the retry"


def test_transient_failure_with_unclosable_workspace_is_not_retried(launcher_fixture, tmp_path):
    sleep_log, env_update = _retry_env(tmp_path, "transient-ws,ok")
    env_update["FAKE_CMUX_FAIL_CLOSE"] = "1"
    result = launcher_fixture["run"]("--no-watch", env_update=env_update)

    assert result.returncode == 3
    assert "launch_seat_new_workspace_failed" in result.stderr
    assert f"LAUNCH-REFUSED workspace-leftover workspace={WORKSPACE}" in result.stderr
    assert len(_new_workspace_calls(launcher_fixture)) == 1, "no second create while the first workspace is left behind"
    assert not sleep_log.exists(), "no wait without a retry"
    statuses = [row[9] for row in _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")]
    assert statuses == ["new_workspace_failed"]


def test_other_create_failure_is_not_retried(launcher_fixture, tmp_path):
    sleep_log, env_update = _retry_env(tmp_path, "other,ok")
    result = launcher_fixture["run"]("--no-watch", env_update=env_update)

    assert result.returncode == 3
    assert "launch_seat_new_workspace_failed" in result.stderr
    assert len(_new_workspace_calls(launcher_fixture)) == 1, "only the transient error is retried"
    statuses = [row[9] for row in _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")]
    assert statuses == ["new_workspace_failed"]
    assert not sleep_log.exists(), "no wait without a retry"


NOT_FOUND = f"Error: Workspace ref not found: {WORKSPACE}"


def _start_send_env(tmp_path: Path, errors):
    """The create-retry stubs, a fixed load and a fixed process table."""
    sleep_log, env_update = _retry_env(tmp_path, "ok")
    _write_executable(
        tmp_path / "sleep-bin" / "uptime",
        "#!/bin/sh\necho '10:00  up 3 days, 2 users, load averages: 9.50 8.25 7.00'\n",
    )
    table_ps = tmp_path / "table-ps"
    _write_executable(
        table_ps,
        "#!/bin/sh\n"
        "[ \"$1\" != -A ] || { printf '1\\n22\\n333\\n'; exit 0; }\n"
        f"exec '{tmp_path / 'bin' / 'ps'}' \"$@\"\n",
    )
    env_update.update(FAKE_CMUX_SEND_ERRORS=json.dumps(errors), LAUNCH_SEAT_PS=str(table_ps))
    return sleep_log, env_update


def _calls(launcher_fixture, verb: str):
    return [line.split("\t") for line in launcher_fixture["log"].read_text(encoding="utf-8").splitlines()
            if line.split("\t")[0] == verb]


def _typed(launcher_fixture):
    typed = Path(str(launcher_fixture["log"]) + ".typed")
    return typed.read_text(encoding="utf-8").splitlines() if typed.exists() else []


def _statuses(launcher_fixture):
    return [row[9] for row in _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")]


def test_start_send_not_found_once_is_sent_again_to_the_same_workspace(launcher_fixture, tmp_path):
    sleep_log, env_update = _start_send_env(tmp_path, [NOT_FOUND])
    result = launcher_fixture["run"]("--no-watch", env_update=env_update)

    assert result.returncode == 0, f"one not-found answer must not end the launch: {result.stderr}"
    assert len(_new_workspace_calls(launcher_fixture)) == 1, "a retried send never creates a second workspace"
    start_line = result.stdout.splitlines()[0]
    typed = _typed(launcher_fixture)
    assert typed.count(start_line) == 1, "the start line is typed exactly once"
    assert len(typed) == 2, "only the start line and the pointer are typed"
    assert [call[1:3] for call in _calls(launcher_fixture, "send")] == [["--workspace", WORKSPACE]] * 3
    assert len(_calls(launcher_fixture, "send-key")) == 2, "one Enter each for the start line and the pointer"
    assert _statuses(launcher_fixture) == ["start_send_not_found", "launched"], "the failed attempt is in the ledger"
    assert sleep_log.read_text(encoding="utf-8").splitlines()[0] == "1", "the retry waits one second"
    assert _close_calls(launcher_fixture) == []


def test_start_send_not_found_on_the_fifth_send_is_refused_by_name(launcher_fixture, tmp_path):
    sleep_log, env_update = _start_send_env(tmp_path, [NOT_FOUND] * 9)
    result = launcher_fixture["run"]("--no-watch", env_update=env_update)

    sends = _calls(launcher_fixture, "send")
    assert len(sends) == 5, "the start line is sent at most five times"
    assert all(call == sends[0] for call in sends), "every send is the start line to the same workspace"
    assert result.returncode == 2
    assert "launch_seat_start_send_not_found" in result.stderr.splitlines()
    assert "DENIED" not in result.stderr, "no guard refused this launch"
    assert (
        f"START-SEND-NOT-FOUND workspace={WORKSPACE} sends=5 load=9.50 8.25 7.00 processes=3"
        in result.stderr.splitlines()
    ), result.stderr
    assert _typed(launcher_fixture) == [] and _calls(launcher_fixture, "send-key") == [], "nothing is typed"
    assert sleep_log.read_text(encoding="utf-8").splitlines() == ["1"] * 4, "one second between two sends"
    assert len(_new_workspace_calls(launcher_fixture)) == 1
    assert _statuses(launcher_fixture) == ["start_send_not_found"] * 5 + ["launch_refused"]
    assert _close_calls(launcher_fixture) == [f"close-workspace\t--workspace\t{WORKSPACE}"], "the workspace is closed"


def test_start_send_refusal_says_when_the_load_cannot_be_read(launcher_fixture, tmp_path):
    _, env_update = _start_send_env(tmp_path, [NOT_FOUND] * 5)
    _write_executable(tmp_path / "sleep-bin" / "uptime", "#!/bin/sh\nexit 1\n")
    # The plain fake ps has no process table to list.
    env_update["LAUNCH_SEAT_PS"] = launcher_fixture["env"]["LAUNCH_SEAT_PS"]
    result = launcher_fixture["run"]("--no-watch", env_update=env_update)

    assert result.returncode == 2
    assert "sends=5 load=unknown processes=unknown" in result.stderr, result.stderr
    assert "launch_seat_start_send_not_found" in result.stderr.splitlines()


@pytest.mark.parametrize("error", [
    pytest.param("Error: Socket closed before reply", id="may-have-typed"),
    pytest.param("Error: Workspace ref not found: workspace:421", id="another-ref"),
    pytest.param(f"{NOT_FOUND}\nError: Socket closed before reply", id="second-error-line"),
    pytest.param(f"error: workspace ref not found: {WORKSPACE}", id="other-case"),
    pytest.param("", id="no-message"),
])
def test_other_start_send_errors_are_not_retried(launcher_fixture, tmp_path, error):
    sleep_log, env_update = _start_send_env(tmp_path, [error])
    result = launcher_fixture["run"]("--no-watch", env_update=env_update)

    assert len(_calls(launcher_fixture, "send")) == 1, "only the exact not-found answer is retried"
    assert result.returncode == 3
    assert "DENIED at send-start." in result.stderr
    assert "launch_seat_start_send_not_found" not in result.stderr
    assert not sleep_log.exists(), "no wait without a retry"
    assert _statuses(launcher_fixture) == ["launch_refused"]
    assert len(_close_calls(launcher_fixture)) == 1


@pytest.mark.parametrize("call,step,sends,enters", [("3", "enter-start", 1, 1), ("5", "send-pointer", 2, 1)])
def test_not_found_is_retried_for_the_start_text_only(launcher_fixture, tmp_path, call, step, sends, enters):
    sleep_log, env_update = _start_send_env(tmp_path, [])
    env_update.update(FAKE_CMUX_FAIL_CALL=call, FAKE_CMUX_FAIL_MESSAGE=NOT_FOUND)
    result = launcher_fixture["run"]("--no-watch", env_update=env_update)

    assert len(_calls(launcher_fixture, "send")) == sends, f"{step} must not send any text again"
    assert len(_calls(launcher_fixture, "send-key")) == enters, f"{step} must not press Enter again"
    assert result.returncode == 3
    assert f"DENIED at {step}." in result.stderr
    assert not sleep_log.exists()


def test_not_found_is_not_retried_for_a_relay(launcher_fixture, tmp_path):
    sleep_log, env_update = _start_send_env(tmp_path, [NOT_FOUND])
    result = subprocess.run(
        [str(LAUNCH), "relay", "--workspace", WORKSPACE, "--line", "fixture line",
         "--cmux", str(launcher_fixture["cmux"])],
        text=True, capture_output=True, env={**launcher_fixture["env"], **env_update},
        timeout=20, check=False,
    )

    assert len(_calls(launcher_fixture, "send")) == 1, "a relay send is never repeated"
    assert result.returncode == 3
    assert "DENIED at send-relay." in result.stderr
    assert not sleep_log.exists()


def test_failed_start_send_keeps_process_started_before_error(launcher_fixture):
    result = launcher_fixture["run"]("--no-watch", env_update={
        "FAKE_CMUX_FAIL_CALL": "2", "FAKE_CMUX_WRITE_ON_SEND": "1", "FAKE_PS_LIVE": "1"
    })

    assert result.returncode == 3
    assert launcher_fixture["state"].exists(), "a process started before send failed must retain its workspace"
    assert _close_calls(launcher_fixture) == []
    assert "pid=4242 workspace=workspace:42" in result.stderr
    ledger = _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")
    assert ledger[0][7:10] == [WORKSPACE, "4242", "watch_unarmed_unverified"]


def test_paused_live_process_keeps_workspace_after_lookup_timeout(launcher_fixture):
    result = launcher_fixture["run"](env_update={
        "FAKE_PS_NO_SESSION": "1", "FAKE_CMUX_WRITE_ON_SEND": "1", "FAKE_PS_LIVE": "1"
    })

    assert result.returncode == 2
    assert launcher_fixture["state"].exists(), "a live process paused after writing must retain its workspace"
    assert _close_calls(launcher_fixture) == []
    assert "pid=4242 workspace=workspace:42" in result.stderr
    ledger = _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")
    assert ledger[-1][9] == "watch_unarmed_unverified"


def test_unrelated_transcript_growth_does_not_prove_live_session(launcher_fixture):
    original = Path(launcher_fixture["env"]["FAKE_TRANSCRIPT"])
    unrelated = original.with_name("unrelated-session.jsonl")
    unrelated.write_text("other process\n", encoding="utf-8")
    result = launcher_fixture["run"](env_update={
        "FAKE_PS_NO_SESSION": "1", "FAKE_PS_LIVE": "1",
        "FAKE_CMUX_WRITE_ON_SEND": "1", "FAKE_TRANSCRIPT": str(unrelated),
    })

    assert result.returncode == 2
    assert launcher_fixture["state"].read_text(encoding="utf-8") == f"{WORKSPACE}\n"
    assert _close_calls(launcher_fixture) == []
    assert "pid=4242 workspace=workspace:42" in result.stderr
    statuses = [row[9] for row in _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")]
    assert statuses[-1] == "watch_unarmed_unverified", "unrelated transcript growth must not prove this session is live"
    assert "watch_unarmed_seat_live" not in statuses


def test_failed_send_keeps_growing_process(launcher_fixture):
    transcript = Path(launcher_fixture["env"]["FAKE_TRANSCRIPT"])
    stopped = threading.Event()
    def write_growth():
        while not stopped.wait(0.1):
            with transcript.open("a", encoding="utf-8") as handle:
                handle.write("growing\n")
    writer = threading.Thread(target=write_growth)
    writer.start()
    try:
        result = launcher_fixture["run"]("--no-watch", env_update={"FAKE_CMUX_FAIL_CALL": "5", "FAKE_PS_LIVE": "1"})
    finally:
        stopped.set()
        writer.join()

    assert result.returncode == 3
    assert launcher_fixture["state"].exists(), "a growing process must retain its workspace"
    assert _close_calls(launcher_fixture) == []
    assert "launch_seat_launch_incomplete" in result.stderr
    # A live seat whose pointer was not delivered records pointer_unsent, which
    # keeps its launch row effective (LAUNCH-SEAT-POINTER-UNSENT1).
    statuses = [row[9] for row in _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")]
    assert statuses == ["launched", "pointer_unsent"]


@pytest.mark.parametrize("site_env,creates_watch_scratch", REFUSAL_SITES)
def test_refusal_leaves_named_workspace_when_close_fails(
    launcher_fixture, site_env, creates_watch_scratch
):
    result = launcher_fixture["run"](
        env_update={**site_env, "FAKE_CMUX_FAIL_CLOSE": "1"}
    )

    assert result.returncode == 2
    assert result.stderr == (
        f"WATCH-UNARMED workspace-leftover workspace={WORKSPACE}\n"
        f"MANUAL CLOSE: {launcher_fixture['cmux']} close-workspace --workspace {WORKSPACE}\n"
        "launch_seat_watch_unarmed_workspace_leftover\n"
    )
    assert launcher_fixture["state"].read_text(encoding="utf-8") == f"{WORKSPACE}\n"
    assert launcher_fixture["watch_scratch"].is_dir() is creates_watch_scratch
    assert _close_calls(launcher_fixture) == [
        f"close-workspace\t--workspace\t{WORKSPACE}"
    ]
    _assert_launch_identity(launcher_fixture)


def test_refusal_never_closes_workspace_recorded_as_launched(launcher_fixture):
    scratch = launcher_fixture["scratch"]
    scratch.mkdir()
    (scratch / "gh-state").mkdir()
    (scratch / "launch-ledger.tsv").write_text(
        "2026-09-25T00:00:00Z\tCHART\tclaude\tclaude-opus-5-5\t-\t"
        f"{launcher_fixture['cwd']}\t{launcher_fixture['brief']}\t{WORKSPACE}\t4141\tlaunched\t-\t-\n",
        encoding="utf-8",
    )

    result = launcher_fixture["run"]()

    assert result.returncode == 2
    assert result.stderr == (
        f"WATCH-UNARMED workspace-leftover workspace={WORKSPACE}\n"
        f"MANUAL CLOSE: {launcher_fixture['cmux']} close-workspace --workspace {WORKSPACE}\n"
        "launch_seat_watch_unarmed_workspace_leftover\n"
    )
    assert launcher_fixture["watch_scratch"].is_dir()
    assert _close_calls(launcher_fixture) == (
        []
    ), "workspace already recorded as launched was closed"
    _assert_launch_identity(launcher_fixture)
    launched = [
        row
        for row in _lines(launcher_fixture["scratch"] / "launch-ledger.tsv")
        if row[7:10] == [WORKSPACE, "4242", "launched"]
    ]
    assert len(launched) == 1


def test_refused_launch_allows_predecessor_retirement(launcher_fixture):
    scratch = launcher_fixture["scratch"]
    watch_scratch = scratch / f"watch-{PREDECESSOR}"
    watch_scratch.mkdir(parents=True)
    (watch_scratch / "done.txt").write_text("DONE complete\n", encoding="utf-8")
    transcript = (
        Path(launcher_fixture["env"]["HOME"])
        / ".claude"
        / "projects"
        / str(launcher_fixture["cwd"].resolve()).replace("/", "-")
        / f"{PREDECESSOR_SESSION_ID}.jsonl"
    )
    transcript.write_text(
        json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 1000}}})
        + "\n",
        encoding="utf-8",
    )
    os.utime(transcript, (1, 1))
    metadata = transcript.stat()
    (scratch / "launch-ledger.tsv").write_text(
        "2026-09-25T00:00:00Z\tCHART\tclaude\tclaude-opus-5-5\t-\t"
        f"{launcher_fixture['cwd']}\t{launcher_fixture['brief']}\t"
        f"{PREDECESSOR_WORKSPACE}\t4141\tlaunched\t-\t-\n",
        encoding="utf-8",
    )
    (scratch / "seat-lifecycle.tsv").write_text(
        "2026-09-25T00:00:00Z\tlaunch\t"
        f"{PREDECESSOR}\tclaude\t{launcher_fixture['cwd']}\t"
        f"{PREDECESSOR_WORKSPACE}\t-\t4141\tworkspace\t-\t"
        "00000000-0000-4000-8000-000000000041\t-\t-\n"
        "2026-09-25T00:00:01Z\twatch\t"
        f"{PREDECESSOR}\tclaude\t{launcher_fixture['cwd']}\t-\t"
        f"{PREDECESSOR_SESSION_ID}\t888888\t{watch_scratch}\t-\t-\t"
        f"{metadata.st_dev}\t{metadata.st_ino}\n",
        encoding="utf-8",
    )
    launcher_fixture["state"].write_text(
        f"{PREDECESSOR_WORKSPACE}\n", encoding="utf-8"
    )

    refused = launcher_fixture["run"](env_update={"FAKE_PS_NO_SESSION": "1"})
    retired = subprocess.run(
        [
            str(LAUNCH),
            "retire",
            PREDECESSOR,
            "--scratch",
            str(scratch),
            "--cmux",
            str(launcher_fixture["cmux"]),
        ],
        text=True,
        capture_output=True,
        env=launcher_fixture["env"],
        timeout=20,
        check=False,
    )

    assert refused.returncode == 2
    _assert_launch_identity(launcher_fixture)
    assert retired.returncode == 0, retired.stderr
    assert retired.stdout.endswith(f"retired {PREDECESSOR} watcher=dead pid=888888\n")
    assert not launcher_fixture["state"].exists()
