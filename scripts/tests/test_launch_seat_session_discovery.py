"""launch-seat.sh session discovery under concurrent launches.

Two seats launched at nearly the same moment must each arm their watcher on
their own session transcript. When discovery cannot tell two candidate
sessions apart, the launch refuses with `launch_seat_session_ambiguous`
instead of picking one.

Nothing here starts a real seat. A fake cmux stands in for the terminal: a
start line sent to a workspace "spawns" a fake seat process (a registry file
holding its command line, shaped the way cmux's Claude wrapper decorates
argv) and writes that seat's transcript. Fake pgrep and ps read the same
registry, and a fake detacher stands in for the detached watcher. The
registry records which session each workspace's seat really owns, so every
assertion compares against that ground truth rather than against anything
the launcher reports about itself.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "lanes" / "tests"))
from usage_engine_setup import declare_scratch_engine  # noqa: E402

LAUNCH = Path(os.environ.get("LAUNCH_SEAT_TEST_SCRIPT", ROOT / "scripts" / "launch-seat.sh"))
OMP_CATALOG = ROOT / "tests" / "fixtures" / "spawn_ledger" / "omp_models_extended.json"
CLAUDE_MODEL = "claude-opus-5-5"
OMP_MODEL = "openai-codex/gpt-5.6-sol"


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


FAKE_CMUX = r'''#!{python}
"""Fake cmux: workspaces, and seats spawned by the start line."""
import json
import os
from pathlib import Path
import shlex
import sys
import time
import uuid

state = Path(os.environ["FAKE_STATE"])
args = sys.argv[1:]
with (state / "cmux.log").open("a", encoding="utf-8") as handle:
    handle.write("\t".join(args) + "\n")


def wait_for(directory, count):
    deadline = time.monotonic() + 15
    while len(list(directory.iterdir())) < count:
        if time.monotonic() > deadline:
            raise SystemExit(7)
        time.sleep(0.02)


def claude_transcript(session_id):
    slug = str(Path(os.environ["FAKE_CWD"]).resolve()).replace("/", "-")
    path = Path(os.environ["HOME"]) / ".claude" / "projects" / slug / f"{session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "type": "assistant",
        "message": {"role": "assistant", "usage": {
            "input_tokens": 1000, "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0}},
    }) + "\n", encoding="utf-8")


def omp_transcript(session_id, marker):
    path = (Path(os.environ["HOME"]) / ".omp" / "agent" / "sessions" / "-fixture"
            / f"2026-10-12T00-00-00-000Z_{session_id}.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    events = [
        {"type": "session", "version": 3, "id": session_id,
         "timestamp": "2026-10-12T00:00:00Z", "cwd": os.environ["FAKE_CWD"],
         "title": "fixture"},
        {"type": "message", "id": "u1", "timestamp": "2026-10-12T00:00:01Z",
         "message": {"role": "user", "content": marker}},
        {"type": "message", "id": "a1", "timestamp": "2026-10-12T00:00:02Z",
         "message": {"role": "assistant", "content": [],
                     "contextSnapshot": {"promptTokens": 1000},
                     "usage": {"input": 1000, "output": 1, "cacheRead": 0,
                               "cacheWrite": 0, "totalTokens": 1001}}},
    ]
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")


def claude_kickoff_transcripts(marker):
    slug = str(Path(os.environ["FAKE_CWD"]).resolve()).replace("/", "-")
    directory = Path(os.environ["HOME"]) / ".claude" / "projects" / slug
    for path in directory.glob("*.jsonl"):
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "type": "user",
                "message": {"role": "user", "content": marker},
            }) + "\n")


def kickoff_input(target_args):
    """The kickoff text pending in one workspace's input box.

    Every cmux call names its workspace (or that workspace's surface, which
    carries the same number), so each launch reads and removes only its own
    kickoff text, however the launches interleave.
    """
    for token in target_args:
        kind, _, number = token.partition(":")
        if kind in ("workspace", "surface") and number.isdigit():
            return state / "kickoff" / number
    raise SystemExit(9)


def submit_kickoff(target_args):
    input_path = kickoff_input(target_args)
    if not input_path.is_file():
        return
    barrier = int(os.environ.get("FAKE_KICKOFF_BARRIER", "0"))
    if barrier:
        # Hold every launch here, input read but not yet cleared, until all of
        # them are at the same point, so the submits are forced to interleave.
        (state / "barrier" / input_path.name).touch()
        wait_for(state / "barrier", barrier)
    session_id = os.environ.get("FAKE_KICKOFF_SESSION_ID")
    if session_id is not None:
        omp_transcript(session_id, input_path.read_text(encoding="utf-8"))
    if os.environ.get("FAKE_CLAUDE_MARKER_ON_SUBMIT") == "1":
        claude_kickoff_transcripts(input_path.read_text(encoding="utf-8"))
    input_path.unlink()


def spawn(pid, command_line, workspace, session_id):
    (state / "seats" / str(pid)).write_text(command_line, encoding="utf-8")
    with (state / "ground-truth.tsv").open("a", encoding="utf-8") as handle:
        handle.write(f"{workspace}\t{pid}\t{session_id}\n")


if args[:1] == ["new-workspace"]:
    number = 41
    while True:
        try:
            (state / "workspaces" / str(number)).mkdir()
            break
        except FileExistsError:
            number += 1
    print(f"OK workspace:{number}")
elif args[:1] == ["send"] and len(args) == 5:
    workspace, text = args[2], args[4]
    number = int(workspace.split(":", 1)[1])
    mode = os.environ.get("FAKE_SEAT_MODE", "normal")
    concurrent = int(os.environ.get("FAKE_CONCURRENT", "1"))
    if text.startswith("claude "):
        # Hold every launcher here until all have sent their start line, so
        # each one took its pre-launch process snapshot before any seat exists.
        (state / "arrived" / workspace).touch()
        wait_for(state / "arrived", concurrent)
        argv = shlex.split(text)[1:]
        given = [argv[i + 1] for i, token in enumerate(argv[:-1]) if token == "--session-id"]
        injected = str(uuid.uuid4())
        if given and mode != "conflict":
            # cmux's wrapper does not inject its own id when one is given.
            session_ids = given
            command_line = "claude --settings {\"hooks\":{}} " + " ".join(argv)
        else:
            session_ids = [injected, *given]
            command_line = ("claude --session-id " + injected
                            + " --settings {\"hooks\":{}} " + " ".join(argv))
        for session_id in session_ids:
            claude_transcript(session_id)
        spawn(5000 + number, command_line, workspace, session_ids[0])
        if mode in ("twin", "twin-unreadable", "twin-blank"):
            spawn(6000 + number, command_line, workspace, session_ids[0])
        if mode == "twin-unreadable":
            # ps fails for the second claimant (as for a process it cannot see).
            (state / "unreadable" / str(6000 + number)).touch()
        if mode == "twin-blank":
            # ps succeeds for the second claimant but prints no command line.
            (state / "blank" / str(6000 + number)).touch()
        if mode in ("swap", "swap-conflict"):
            # After its first command-line read the process names another
            # session (instead of, or after, its own), whose transcript
            # exists, so adopting it would arm.
            other = str(uuid.uuid4())
            claude_transcript(other)
            later = (command_line.replace(session_ids[0], other) if mode == "swap"
                     else command_line + " --session-id " + other)
            (state / "later" / str(5000 + number)).write_text(later, encoding="utf-8")
        (state / "spawned" / workspace).touch()
        wait_for(state / "spawned", concurrent)
    elif text.startswith("omp "):
        spawn(5000 + number, text, workspace, "-")
    elif text.startswith("Read "):
        kickoff_input([workspace]).write_text(text, encoding="utf-8")
        if os.environ.get("FAKE_CLAUDE_MARKER_ON_SEND") == "1":
            claude_kickoff_transcripts(text)
        if mode == "omp-twin":
            for _ in range(2):
                omp_transcript(str(uuid.uuid4()), text)
elif args[:1] == ["read-screen"]:
    input_path = kickoff_input(args)
    screen = os.environ.get("FAKE_READ_SCREEN")
    if screen == "fail":
        sys.exit(1)
    elif screen == "prompt":
        print("Do you want to proceed?")
    elif input_path.is_file():
        print("❯ " + input_path.read_text(encoding="utf-8"))
    else:
        print("Working on the requested change")
elif args[:1] == ["list-pane-surfaces"]:
    print("surface:" + args[2].split(":", 1)[1])
elif args[:1] == ["send-key"]:
    mode = os.environ.get("FAKE_KICKOFF_MODE", "normal")
    if "--surface" in args:
        surface_keys = sum(
            1 for line in (state / "cmux.log").read_text(encoding="utf-8").splitlines()
            if line.startswith("send-key\t--surface")
        )
        # "second": the first resend is dropped too; only the next one lands.
        if mode == "second" and surface_keys < 2:
            pass
        elif mode != "never":
            submit_kickoff(args)
    elif mode not in ("retry", "second", "never"):
        submit_kickoff(args)
elif args[:2] == ["workspace", "list"]:
    print(" ".join(f"workspace:{p.name}" for p in (state / "workspaces").iterdir()))
elif args[:1] == ["close-workspace"]:
    (state / "closed.log").open("a", encoding="utf-8").write(args[-1] + "\n")
'''

FAKE_PGREP = r'''#!/usr/bin/env bash
if [ "$#" -eq 4 ] && [ "$1" = -f ] && [ "$2" = -x ] && [ "$3" = -- ]; then
  pattern="^$4\$"
elif [ "$#" -eq 3 ] && [ "$1" = -f ] && [ "$2" = -- ]; then
  pattern=$3
else
  exit 2
fi
found=1
for seat in $(ls "$FAKE_STATE/seats" | sort -n); do
  line=$(cat "$FAKE_STATE/seats/$seat")
  if [[ "$line" =~ $pattern ]]; then
    printf '%s\n' "$seat"
    found=0
  fi
done
exit "$found"
'''

FAKE_PS = r'''#!/usr/bin/env bash
# Seats and fake watchers live in the registry; nothing else is running.
pid=""
command_wanted=0
ppid_wanted=0
for arg in "$@"; do
  case "$arg" in
    [0-9]*) pid=$arg ;;
    command=) command_wanted=1 ;;
    ppid=) ppid_wanted=1 ;;
  esac
done
[ -n "$pid" ] && [ ! -e "$FAKE_STATE/unreadable/$pid" ] || exit 1
if [ "$ppid_wanted" -eq 1 ]; then
  [ -f "$FAKE_STATE/ppid/$pid" ] || exit 1
  cat "$FAKE_STATE/ppid/$pid"
  exit 0
fi
for kind in seats watchers; do
  if [ -n "$pid" ] && [ -f "$FAKE_STATE/$kind/$pid" ]; then
    if [ "$command_wanted" -eq 1 ] && [ -e "$FAKE_STATE/blank/$pid" ]; then
      exit 0
    elif [ "$command_wanted" -eq 1 ]; then
      if [ -f "$FAKE_STATE/later/$pid" ] && [ -e "$FAKE_STATE/queried/$pid" ]; then
        cat "$FAKE_STATE/later/$pid"
      else
        : >"$FAKE_STATE/queried/$pid"
        cat "$FAKE_STATE/$kind/$pid"
      fi
    fi
    exit 0
  fi
done
exit 1
'''

FAKE_DETACH = r'''#!{python}
"""Stand-in for the detached watcher: arms only on an existing transcript."""
import os
from pathlib import Path
import sys

pid_file, _output = Path(sys.argv[1]), sys.argv[2]
args = sys.argv[3:]


def option(name):
    return args[args.index(name) + 1]


state = Path(os.environ["FAKE_STATE"])
harness, session_id = option("--harness"), option("--session-id")
if harness == "claude":
    slug = str(Path(option("--cwd")).resolve()).replace("/", "-")
    transcript = Path(os.environ["HOME"]) / ".claude" / "projects" / slug / f"{session_id}.jsonl"
else:
    matches = list((Path(os.environ["HOME"]) / ".omp" / "agent" / "sessions").glob(
        f"*/*_{session_id}.jsonl"))
    if len(matches) != 1:
        raise SystemExit(1)
    transcript = matches[0]
if not transcript.is_file():
    raise SystemExit(1)
number = len(list((state / "watchers").iterdir())) + 1
watcher_pid = 7000 + number
(state / "watchers" / str(watcher_pid)).write_text(
    f"{os.environ['LAUNCH']} watch --session-id {session_id}", encoding="utf-8")
pid_file.write_text(f"{watcher_pid}\n", encoding="ascii")
Path(str(pid_file) + ".inode").write_text(f"{pid_file.stat().st_ino}\n", encoding="ascii")
metadata = transcript.stat()
Path(option("--ready-file")).write_text("\t".join((
    str(watcher_pid), session_id, option("--scratch"),
    str(metadata.st_dev), str(metadata.st_ino))) + "\n", encoding="utf-8")
'''


@pytest.fixture
def world(tmp_path: Path):
    home = tmp_path / "home"
    cwd = tmp_path / "cwd"
    state = tmp_path / "state"
    bin_dir = tmp_path / "bin"
    for path in (home, cwd, bin_dir, state):
        path.mkdir()
    for sub in ("seats", "watchers", "workspaces", "arrived", "spawned", "later", "queried",
                "unreadable", "blank", "ppid", "kickoff", "barrier"):
        (state / sub).mkdir()
    (state / "ground-truth.tsv").write_text("", encoding="utf-8")
    (home / ".claude.json").write_text(json.dumps({"projects": {
        str(cwd.resolve()): {"hasTrustDialogAccepted": True}}}), encoding="utf-8")
    brief = tmp_path / "brief.md"
    brief.write_text("fixture brief\n", encoding="utf-8")
    # OMP launches list sessions through the pinned adapter; the sessions
    # folder itself is left for each seat to create.
    declare_scratch_engine(tmp_path / "engine", home / ".config")

    cmux, pgrep = bin_dir / "cmux", bin_dir / "pgrep"
    ps, detach = bin_dir / "ps", bin_dir / "detach"
    _write_executable(cmux, FAKE_CMUX.replace("{python}", sys.executable))
    _write_executable(pgrep, FAKE_PGREP)
    _write_executable(ps, FAKE_PS)
    _write_executable(detach, FAKE_DETACH.replace("{python}", sys.executable))

    env = os.environ.copy()
    for key in ("CLAUDE_TRANSCRIPT_PATH", "CLAUDE_SESSION_ID"):
        env.pop(key, None)
    env.update({
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
        "FAKE_STATE": str(state),
        "FAKE_CWD": str(cwd),
        "LAUNCH": str(LAUNCH),
        "LAUNCH_SEAT_PS": "ps",
        "LAUNCH_SEAT_DETACH_WATCHER": "detach",
        "LAUNCH_SEAT_OMP_CATALOG": str(OMP_CATALOG),
        "LAUNCH_SEAT_BIRTH_GRACE_SECONDS": "1",
        "LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS": "1",
        "LAUNCH_SEAT_SOT_REPOS": "fixture-never-matches",
    })

    def start(name: str, harness: str = "claude", effort: str | None = None,
              **extra_env: str):
        run_env = {**env, **extra_env}
        model = ["--model", CLAUDE_MODEL]
        if harness == "omp":
            model = ["--model", OMP_MODEL, "--thinking", "high"]
        elif effort is not None:
            model.extend(["--effort", effort])
        argv = [
            str(LAUNCH), "--kind", "CHART", "--harness", harness, *model,
            "--cwd", str(cwd), "--brief", str(brief),
            "--scratch", str(tmp_path / f"scratch-{name}"), "--name", name,
            "--cmux", "cmux", "--pgrep", "pgrep",
            "--no-census", "--ready-timeout", "2",
        ]
        return subprocess.Popen(argv, env=run_env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def finish(process):
        stdout, stderr = process.communicate(timeout=60)
        return process.returncode, stdout, stderr

    def ground_truth():
        rows = (state / "ground-truth.tsv").read_text(encoding="utf-8").splitlines()
        return [tuple(row.split("\t")) for row in rows]

    def watch_rows(name: str):
        lifecycle = tmp_path / f"scratch-{name}" / "seat-lifecycle.tsv"
        if not lifecycle.exists():
            return []
        return [row.split("\t") for row in lifecycle.read_text(encoding="utf-8").splitlines()
                if row.split("\t")[1:3] == ["watch", name]]

    return {"start": start, "finish": finish, "ground_truth": ground_truth,
            "watch_rows": watch_rows, "state": state, "env": env, "ps": ps}


def _workspace(stdout: str) -> str:
    for line in stdout.splitlines():
        if line.startswith("LAUNCHED "):
            return line.split()[1]
    raise AssertionError(f"no LAUNCHED receipt in {stdout!r}")


def _start_and_receipt(stdout: str) -> tuple[list[str], str]:
    lines = stdout.splitlines()
    return shlex.split(lines[0]), next(line for line in lines if line.startswith("LAUNCHED "))


def test_claude_launch_defaults_effort_to_medium(world):
    rc, stdout, stderr = world["finish"](world["start"]("default-effort"))

    assert rc == 0, stderr
    start, receipt = _start_and_receipt(stdout)
    assert start[start.index("--effort") + 1] == "medium", start
    assert receipt.endswith(f" model={CLAUDE_MODEL} effort=medium"), receipt


def test_explicit_claude_effort_wins(world):
    rc, stdout, stderr = world["finish"](
        world["start"]("explicit-effort", effort="high")
    )

    assert rc == 0, stderr
    start, receipt = _start_and_receipt(stdout)
    assert start[start.index("--effort") + 1] == "high", start
    assert receipt.endswith(f" model={CLAUDE_MODEL} effort=high"), receipt


def test_omp_launch_receipt_reports_thinking_without_effort(world):
    rc, stdout, stderr = world["finish"](
        world["start"]("omp-receipt", harness="omp", FAKE_KICKOFF_SESSION_ID="12345678-1234-4abc-8def-000000000099")
    )

    assert rc == 0, stderr
    start, receipt = _start_and_receipt(stdout)
    assert "--effort" not in start, start
    assert receipt.endswith(f" model={OMP_MODEL} thinking=high"), receipt


def test_omp_launch_arms_before_any_session_folder_exists(world):
    # T2: a declaration, and OMP has never written a session on this machine.
    session_id = "12345678-1234-4abc-8def-000000000098"
    sessions = Path(world["env"]["HOME"]) / ".omp" / "agent" / "sessions"
    assert not os.path.lexists(sessions), (
        "the fixture created the sessions folder, so the absent-folder path is not exercised")
    rc, stdout, stderr = world["finish"](
        world["start"]("omp-first", harness="omp", FAKE_KICKOFF_SESSION_ID=session_id))

    assert rc == 0, stderr
    assert "LAUNCHED " in stdout, stdout
    rows = world["watch_rows"]("omp-first")
    assert [row[6] for row in rows] == [session_id], f"the watcher must arm on the seat's session: {rows}"


def test_omp_launch_with_unreadable_sessions_folder_names_the_reason(world):
    # T3: a sessions folder that is present but cannot be listed refuses, and the
    # launcher prints the listing's reason before its refusal.
    assert os.geteuid() != 0, (
        "mode 000 does not deny the superuser, so this case cannot run as root; "
        "run the suite as an ordinary user")
    sessions = Path(world["env"]["HOME"]) / ".omp" / "agent" / "sessions"
    sessions.mkdir(parents=True)
    sessions.chmod(0)
    try:
        rc, stdout, stderr = world["finish"](world["start"]("omp-denied", harness="omp"))
    finally:
        sessions.chmod(0o700)

    assert rc == 2, f"stdout={stdout!r} stderr={stderr!r}"
    assert "LAUNCHED" not in stdout
    lines = stderr.splitlines()
    assert "launch_seat_watch_unarmed" in lines, stderr
    reason = f"secondary session listing unavailable: {sessions}: "
    reasons = [index for index, line in enumerate(lines) if line.startswith(reason)]
    assert len(reasons) == 1, f"the listing's reason must be on stderr once: {stderr!r}"
    assert reasons[0] < lines.index("launch_seat_watch_unarmed"), stderr
    assert "Traceback" not in stderr, stderr


def test_concurrent_claude_launches_each_arm_on_their_own_session(world):
    seats = {name: world["start"](name, FAKE_CONCURRENT="2") for name in ("lane-t", "h-7")}
    results = {name: world["finish"](process) for name, process in seats.items()}

    owner = {workspace: session for workspace, _pid, session in world["ground_truth"]()}
    assert len(owner) == 2 and len(set(owner.values())) == 2, owner
    armed = {}
    for name, (rc, stdout, stderr) in results.items():
        assert rc == 0, f"{name} failed to launch: {stderr}"
        rows = world["watch_rows"](name)
        assert len(rows) == 1, f"{name} must record exactly one watch row: {rows}"
        armed[name] = rows[0][6]
        assert armed[name] == owner[_workspace(stdout)], (
            f"{name} armed its watcher on session {armed[name]}, but the seat in "
            f"its own workspace {_workspace(stdout)} owns {owner[_workspace(stdout)]}"
        )
    assert armed["lane-t"] != armed["h-7"], "two concurrent seats were bound to one session"


def test_concurrent_launches_keep_kickoff_input_apart_when_submits_interleave(world):
    # Both launches have written their kickoff and read it back before either
    # clears its own; a kickoff shared between them would be cleared twice.
    seats = {name: world["start"](name, FAKE_CONCURRENT="2", FAKE_KICKOFF_BARRIER="2")
             for name in ("lane-t", "h-7")}
    results = {name: world["finish"](process) for name, process in seats.items()}

    for name, (rc, stdout, stderr) in results.items():
        assert rc == 0, f"{name} failed to launch: {stderr}"
        assert len(world["watch_rows"](name)) == 1, f"{name} must arm exactly one watcher"
    assert len(list((world["state"] / "barrier").iterdir())) == 2, (
        "the submits never reached the barrier together, so nothing interleaved")
    assert not any((world["state"] / "kickoff").iterdir()), (
        "each launch must clear its own kickoff input")


def test_concurrent_claude_launches_with_indistinguishable_sessions_refuse(world):
    # Each seat process carries two session ids (its wrapper injected one
    # beside the launcher's), so no launch can tell which transcript is its own.
    seats = {name: world["start"](name, FAKE_CONCURRENT="2", FAKE_SEAT_MODE="conflict")
             for name in ("lane-t", "h-7")}
    for name, process in seats.items():
        rc, stdout, stderr = world["finish"](process)
        assert rc == 2, f"{name} must refuse, got rc={rc} stdout={stdout!r} stderr={stderr!r}"
        assert "launch_seat_session_ambiguous" in stderr.splitlines(), (
            f"{name} must name the ambiguity refusal; stderr={stderr!r}")
        assert "LAUNCHED" not in stdout
        assert world["watch_rows"](name) == [], f"{name} must not arm a watcher"


def test_two_seat_processes_claiming_one_launch_refuse(world):
    rc, stdout, stderr = world["finish"](world["start"]("twin", FAKE_SEAT_MODE="twin"))

    assert rc == 2, f"two candidate processes must refuse; stdout={stdout!r} stderr={stderr!r}"
    assert "launch_seat_session_ambiguous" in stderr.splitlines(), stderr
    assert "LAUNCHED" not in stdout
    assert world["watch_rows"]("twin") == []


@pytest.mark.parametrize("mode", ["swap", "swap-conflict"])
def test_seat_naming_another_session_after_readiness_is_not_adopted(world, mode):
    rc, stdout, stderr = world["finish"](world["start"](mode, FAKE_SEAT_MODE=mode))

    assert rc == 2, f"a seat that changed session must not arm; stdout={stdout!r} stderr={stderr!r}"
    assert "LAUNCHED" not in stdout
    assert world["watch_rows"](mode) == [], "no watcher may arm on the other session"


def test_omp_launch_with_two_marked_transcripts_refuses(world):
    rc, stdout, stderr = world["finish"](
        world["start"]("omp-twin", harness="omp", FAKE_SEAT_MODE="omp-twin"))

    assert rc == 2, f"two marked transcripts must refuse; stdout={stdout!r} stderr={stderr!r}"
    assert "launch_seat_session_ambiguous" in stderr.splitlines(), stderr
    assert "LAUNCHED" not in stdout
    assert world["watch_rows"]("omp-twin") == []


def _surface_returns(world) -> list[list[str]]:
    rows = (world["state"] / "cmux.log").read_text(encoding="utf-8").splitlines()
    return [
        row.split("\t")
        for row in rows
        if row.split("\t")[:2] == ["send-key", "--surface"]
    ]


def _kickoff_launch(world, name: str, mode: str):
    session_id = f"12345678-1234-4abc-8def-{int(name[-1]):012d}"
    return world["finish"](
        world["start"](
            name,
            harness="omp",
            FAKE_KICKOFF_MODE=mode,
            FAKE_KICKOFF_SESSION_ID=session_id,
        )
    )


def test_kickoff_confirmed_on_first_read_arms_without_resend(world):
    rc, stdout, stderr = _kickoff_launch(world, "kickoff-1", "first")

    assert rc == 0, stderr
    assert "LAUNCHED " in stdout
    assert len(world["watch_rows"]("kickoff-1")) == 1
    assert _surface_returns(world) == []


def test_kickoff_confirmed_after_one_surface_return_arms(world):
    rc, stdout, stderr = _kickoff_launch(world, "kickoff-2", "retry")

    assert rc == 0, stderr
    assert "LAUNCHED " in stdout
    assert len(world["watch_rows"]("kickoff-2")) == 1
    assert _surface_returns(world) == [
        ["send-key", "--surface", "surface:41", "return"]
    ]


def test_kickoff_survives_a_dropped_first_resend(world):
    # The first Enter and the first resend are both dropped: a single resend
    # would refuse here, a second one lands.
    rc, stdout, stderr = _kickoff_launch(world, "kickoff-4", "second")

    assert rc == 0, stderr
    assert "launch_seat_kickoff_unsubmitted" not in stderr.splitlines()
    assert "LAUNCHED " in stdout
    assert len(world["watch_rows"]("kickoff-4")) == 1
    assert _surface_returns(world) == [
        ["send-key", "--surface", "surface:41", "return"]
    ] * 2


def test_unsubmitted_kickoff_refuses_after_bounded_surface_returns(world):
    rc, stdout, stderr = _kickoff_launch(world, "kickoff-3", "never")

    assert rc != 0
    assert "launch_seat_kickoff_unsubmitted" in stderr.splitlines()
    assert "LAUNCHED " not in stdout
    assert world["watch_rows"]("kickoff-3") == []
    assert _surface_returns(world) == [
        ["send-key", "--surface", "surface:41", "return"]
    ] * 2


def _claude_kickoff_launch(world, name: str, mode: str, **extra_env: str):
    return world["finish"](
        world["start"](name, harness="claude", FAKE_KICKOFF_MODE=mode, **extra_env)
    )


def test_claude_kickoff_in_input_box_refuses_despite_existing_transcript(world):
    rc, stdout, stderr = _claude_kickoff_launch(world, "claude-kickoff-1", "never")

    assert rc != 0
    assert "launch_seat_kickoff_unsubmitted" in stderr.splitlines()
    assert "LAUNCHED " not in stdout
    assert world["watch_rows"]("claude-kickoff-1") == []


def test_claude_kickoff_still_in_input_box_refuses_even_when_transcript_has_it(world):
    rc, stdout, stderr = _claude_kickoff_launch(
        world, "claude-kickoff-2", "never", FAKE_CLAUDE_MARKER_ON_SEND="1"
    )

    assert rc != 0
    assert "launch_seat_kickoff_unsubmitted" in stderr.splitlines()
    assert "LAUNCHED " not in stdout
    assert world["watch_rows"]("claude-kickoff-2") == []


def test_claude_kickoff_in_transcript_arms_when_the_pane_cannot_be_read(world):
    rc, stdout, stderr = _claude_kickoff_launch(
        world,
        "claude-kickoff-3",
        "first",
        FAKE_READ_SCREEN="fail",
        FAKE_CLAUDE_MARKER_ON_SUBMIT="1",
    )

    assert rc == 0, stderr
    assert "LAUNCHED " in stdout
    assert len(world["watch_rows"]("claude-kickoff-3")) == 1


def test_claude_transcript_without_the_kickoff_does_not_confirm_submission(world):
    rc, stdout, stderr = _claude_kickoff_launch(
        world, "claude-kickoff-5", "first", FAKE_READ_SCREEN="fail"
    )

    assert rc != 0
    assert "launch_seat_kickoff_unsubmitted" in stderr.splitlines()
    assert "LAUNCHED " not in stdout
    assert world["watch_rows"]("claude-kickoff-5") == []


def test_kickoff_behind_a_prompt_refuses_without_a_retry_enter(world):
    rc, stdout, stderr = _claude_kickoff_launch(
        world, "claude-kickoff-4", "never", FAKE_READ_SCREEN="prompt"
    )

    assert rc != 0
    assert "launch_seat_kickoff_blocked_by_prompt" in stderr.splitlines()
    assert "LAUNCHED " not in stdout
    assert world["watch_rows"]("claude-kickoff-4") == []
    sent_keys = [
        row
        for row in (world["state"] / "cmux.log").read_text(encoding="utf-8").splitlines()
        if row.split("\t")[0] == "send-key"
    ]
    # Only the Enters that submit the start line and the kickoff line; no retry.
    assert sent_keys == ["send-key\t--workspace\tworkspace:41\tenter"] * 2


def test_claude_start_line_carries_the_launch_session_id(world):
    rc, stdout, stderr = world["finish"](world["start"]("solo"))

    assert rc == 0, stderr
    start_line = shlex.split(stdout.splitlines()[0])
    assert start_line[:7] == [
        "claude", "--model", CLAUDE_MODEL, "--name", "solo", "--effort", "medium"
    ]
    assert start_line[7] == "--session-id" and len(start_line) == 9, start_line
    rows = world["watch_rows"]("solo")
    assert [row[6] for row in rows] == [start_line[8]], (
        "the watcher must arm on the session id the launcher passed to its own seat")


@pytest.mark.parametrize("mode", ["twin-unreadable", "twin-blank"])
def test_unreadable_candidate_refuses_instead_of_being_skipped(world, mode):
    # Two new processes; ps reads the launch's id on 5041 and cannot read
    # 6041 at all (or reads nothing). 6041 might be a second claimant, so the
    # launch cannot establish which process is its seat.
    rc, stdout, stderr = world["finish"](world["start"](mode, FAKE_SEAT_MODE=mode))

    assert rc == 2, f"an unreadable candidate must refuse; stdout={stdout!r} stderr={stderr!r}"
    assert "launch_seat_session_ambiguous" in stderr.splitlines(), stderr
    assert any(line.startswith("SESSION-AMBIGUOUS ") and line.endswith(" unresolved=6041")
               for line in stderr.splitlines()), (
        f"the refusal must name the unresolved pid; stderr={stderr!r}")
    assert "LAUNCHED" not in stdout
    assert world["watch_rows"](mode) == [], "no watcher may arm"
    assert not any((world["state"] / "watchers").iterdir()), "no watcher may be detached"


# Sandbox readiness: a sandboxed seat runs as `codex sandbox ... -- claude ...`,
# and both the codex wrapper and its claude child carry the launch's id. These
# cases call the launcher's own selection function over a fake process table.

BINDING = "0b5e8f9a-3c1d-4e2f-9a7b-6c5d4e3f2a1b"
CHILD_LINE = f"claude --model {CLAUDE_MODEL} --name sbx --session-id {BINDING}"
WRAPPER_LINE = f"codex sandbox macos --full-auto -- {CHILD_LINE}"


def _select_launch_pid(world, candidates):
    source = LAUNCH.read_text(encoding="utf-8")
    match = re.search(r"^select_launch_pid\(\) \{\n.*?^\}\n", source, re.S | re.M)
    assert match, "select_launch_pid not found in launch-seat.sh"
    script = match.group(0) + 'prior_pids=""\nselect_launch_pid "$1" "$2"\n'
    result = subprocess.run(
        ["bash", "-c", script, "select", BINDING, "\n".join(candidates)],
        env={**world["env"], "LAUNCH_SEAT_PS": str(world["ps"])},
        text=True, capture_output=True, timeout=30)
    return result.returncode, result.stdout.strip()


def _process(world, pid, line=None, ppid=None):
    if line is not None:
        (world["state"] / "seats" / str(pid)).write_text(line, encoding="utf-8")
    if ppid is not None:
        (world["state"] / "ppid" / str(pid)).write_text(f"{ppid:>5}\n", encoding="utf-8")


def test_unreadable_candidate_selection_names_the_pid(world):
    _process(world, 5001, CHILD_LINE)
    _process(world, 6001, CHILD_LINE)
    (world["state"] / "unreadable" / "6001").touch()

    assert _select_launch_pid(world, ["5001", "6001"]) == (3, "6001")


def test_two_sandbox_wrappers_refuse_even_with_a_claude_child(world):
    _process(world, 5001, CHILD_LINE, ppid=6001)
    _process(world, 6001, WRAPPER_LINE, ppid=1)
    _process(world, 6002, WRAPPER_LINE, ppid=1)

    assert _select_launch_pid(world, ["5001", "6001", "6002"]) == (3, "")


def test_one_sandbox_wrapper_picks_its_own_claude_child(world):
    # The child descends from the wrapper through an intermediate process.
    _process(world, 6001, WRAPPER_LINE, ppid=1)
    _process(world, 5500, ppid=6001)
    _process(world, 5001, CHILD_LINE, ppid=5500)

    assert _select_launch_pid(world, ["5001", "6001"]) == (0, "5001")


@pytest.mark.parametrize("ancestry", ["foreign", "unreadable"])
def test_claude_process_not_owned_by_the_wrapper_refuses(world, ancestry):
    _process(world, 6001, WRAPPER_LINE, ppid=1)
    if ancestry == "foreign":
        # Its parent chain reaches init without passing through the wrapper.
        _process(world, 5500, ppid=1)
        _process(world, 5001, CHILD_LINE, ppid=5500)
    else:
        # Its parent pid cannot be read.
        _process(world, 5001, CHILD_LINE)

    assert _select_launch_pid(world, ["5001", "6001"]) == (3, "")
