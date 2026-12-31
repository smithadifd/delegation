"""A manual `watch` without --cwd finds the transcript by its session id.

Also here: the same watch delivering context-growth warnings, and the seat's
wait for them (`wait-reply.py --growth-warn`).
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest


ROOT = Path(__file__).resolve().parents[2]
LAUNCH = Path(os.environ.get("LAUNCH_SEAT_TEST_SCRIPT", ROOT / "scripts" / "launch-seat.sh"))
WAIT = ROOT / "scripts" / "wait-reply.py"
SESSION_ID = "12345678-1234-4abc-8def-123456789abc"
USAGE_LINE = json.dumps(
    {"type": "assistant", "message": {"role": "assistant", "usage": {"input_tokens": 1000}}}
) + "\n"


@pytest.fixture
def watch_world(tmp_path: Path):
    home = tmp_path / "home"
    elsewhere = tmp_path / "elsewhere"
    scratch = tmp_path / "watch"
    for path in (home, elsewhere, scratch):
        path.mkdir()
    shutil.copy2(ROOT / "scripts" / "wait-reply.py", scratch / "wait-reply.py")
    # The watcher exits as soon as it has found the transcript and read the receipt.
    (scratch / "done.txt").write_text("DONE complete\n", encoding="utf-8")
    env = os.environ.copy()
    for key in ("CLAUDE_TRANSCRIPT_PATH", "CLAUDE_SESSION_ID"):
        env.pop(key, None)
    env["HOME"] = str(home)

    def transcript_in(project: str) -> Path:
        target = home / ".claude" / "projects" / project / f"{SESSION_ID}.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(USAGE_LINE, encoding="utf-8")
        return target

    def run():
        started = time.monotonic()
        # A bound far above the assertion below: only a refusal or a hit may return.
        result = subprocess.run(
            [
                str(LAUNCH), "watch", "--scratch", str(scratch), "--timeout-min", "1",
                "--poll-interval", "1", "--session-id", SESSION_ID,
                "--label", "manual-watch", "--harness", "claude",
                "--model", "claude-opus-5-5",
            ],
            cwd=elsewhere, env={**env, "LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS": "60"},
            text=True, capture_output=True, timeout=40, check=False,
        )
        return result, time.monotonic() - started

    return {"transcript_in": transcript_in, "run": run}


def test_watch_without_cwd_finds_transcript_under_another_project_dir(watch_world):
    watch_world["transcript_in"]("-some-other-project")

    result, elapsed = watch_world["run"]()

    assert result.returncode == 0, result.stderr
    assert "done.txt: DONE complete" in result.stdout
    assert "transcript unavailable" not in result.stderr
    assert elapsed < 15, f"watch polled a wrong directory for {elapsed:.1f}s"


def test_watch_without_cwd_and_without_transcript_refuses_at_once_naming_cwd(watch_world):
    result, elapsed = watch_world["run"]()

    assert result.returncode == 2
    assert result.stderr.splitlines()[-1] == "launch_seat_watch_cwd_required", result.stderr
    assert "--cwd" in result.stderr
    assert elapsed < 15, f"refusal took {elapsed:.1f}s"


def test_watch_without_cwd_and_two_matching_transcripts_refuses_naming_cwd(watch_world):
    watch_world["transcript_in"]("-first-project")
    watch_world["transcript_in"]("-second-project")

    result, elapsed = watch_world["run"]()

    assert result.returncode == 2
    assert result.stderr.splitlines()[-1] == "launch_seat_watch_cwd_required", result.stderr
    assert "--cwd" in result.stderr
    assert elapsed < 15


# --- context-growth warnings -------------------------------------------------

OWN = f"{SESSION_ID}.jsonl"


def growth_row(clock: str, trigger: str, session: str = OWN) -> str:
    """A row as another spawn_ledger call (the seat's own) would have left it."""
    return (
        f"2026-12-30T{clock}Z\tGROWTH-WARN\t-\ttrigger={trigger}\tpeak=232072\t"
        f"session={session}\t{trigger} warning text\n"
    )


def delivered(clock: str, trigger: str) -> str:
    return f"2026-12-30T{clock}Z {trigger} warning text\n"


@pytest.fixture
def growth_world(tmp_path: Path):
    home = tmp_path / "home"
    cwd = tmp_path / "cwd"
    scratch = tmp_path / "watch"
    lifecycle = tmp_path / "lifecycle"
    for path in (home, cwd, scratch, lifecycle):
        path.mkdir()
    packet = lifecycle / "handoff-fill-seat.txt"
    shutil.copy2(WAIT, scratch / "wait-reply.py")
    project = home / ".claude" / "projects" / str(cwd.resolve()).replace("/", "-")
    project.mkdir(parents=True)
    (project / OWN).write_text(USAGE_LINE, encoding="utf-8")
    env = os.environ.copy()
    for key in ("CLAUDE_TRANSCRIPT_PATH", "CLAUDE_SESSION_ID", "WAIT_REPLY_TIMEOUT_SECONDS"):
        env.pop(key, None)
    env["HOME"] = str(home)
    # No case here may send a real notification.
    env["LAUNCH_SEAT_NEEDS_ANDREW"] = "/usr/bin/true"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    started: list[subprocess.Popen] = []

    def spawn(argv, **kwargs):
        process = subprocess.Popen(
            argv, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs
        )
        started.append(process)
        return process

    def watch_argv(*extra):
        return [
            str(LAUNCH), "watch", "--scratch", str(scratch), "--timeout-min", "1",
            "--poll-interval", "1", "--session-id", SESSION_ID, "--label", "fill-seat",
            "--cwd", str(cwd), "--model", "claude-opus-5-5", *extra,
        ]

    def wait_argv(*extra):
        return [sys.executable, str(scratch / "wait-reply.py"), str(scratch), *extra]

    def arm():
        """The wait as the watch pointer gives it: this seat's own packet."""
        return wait_argv("--growth-warn", str(packet))

    def watcher_is_running():
        """A live process of this test's own, recorded as the watcher."""
        process = spawn(["sleep", "60"])
        (scratch / "watcher.pid").write_text(f"{process.pid}\n", encoding="ascii")
        return process

    yield {
        "scratch": scratch, "env": env, "spawn": spawn, "watch_argv": watch_argv,
        "wait_argv": wait_argv, "watcher_is_running": watcher_is_running,
        "arm": arm, "packet": packet, "transcript": project / OWN,
    }
    for process in started:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)


def append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(text)


def one_watch(world, *extra) -> str:
    """One poll: the receipt is already there, so the watch then ends."""
    (world["scratch"] / "done.txt").write_text("DONE complete\n", encoding="utf-8")
    process = world["spawn"](world["watch_argv"](*extra))
    out, err = process.communicate(timeout=40)
    assert process.returncode == 0, err
    return out


def until_running(world) -> None:
    deadline = time.monotonic() + 10
    while subprocess.run(world["wait_argv"]("--growth-wait-status"), timeout=10).returncode != 0:
        assert time.monotonic() < deadline, "the wait never showed as running"
        time.sleep(0.05)


def test_watcher_delivers_rows_it_did_not_write_and_a_second_one_too(growth_world):
    scratch = growth_world["scratch"]
    ledger = scratch / "context.tsv"
    append(ledger, growth_row("17:00:00", "rise"))
    append(ledger, growth_row("17:00:00", "young", session="other-seat.jsonl"))

    one_watch(growth_world)
    assert (scratch / "GROWTH-WARN").read_text() == delivered("17:00:00", "rise")

    append(ledger, growth_row("17:05:00", "young"))
    one_watch(growth_world)
    assert (scratch / "GROWTH-WARN").read_text() == (
        delivered("17:00:00", "rise") + delivered("17:05:00", "young")
    )


def test_watcher_writes_no_warning_file_without_a_row(growth_world):
    target = growth_world["scratch"] / "GROWTH-WARN"
    one_watch(growth_world)
    assert not target.exists()

    # Nor does it blank a file when the rows there are another session's.
    target.write_text("earlier\n")
    append(
        growth_world["scratch"] / "context.tsv",
        growth_row("17:00:00", "rise", session="other-seat.jsonl"),
    )
    one_watch(growth_world)
    assert target.read_text() == "earlier\n"


def test_design_watch_delivers_no_warning(growth_world):
    scratch = growth_world["scratch"]
    append(scratch / "context.tsv", growth_row("17:00:00", "rise"))

    out = one_watch(
        growth_world, "--kind", "ROLL", "--design",
        "--workspace", "workspace:7", "--cmux", "/usr/bin/false",
    )

    assert not (scratch / "GROWTH-WARN").exists()
    assert "growth-warning wait" not in out


def test_watcher_output_shows_a_seat_without_the_wait_and_one_with_it(growth_world):
    out = one_watch(growth_world)
    assert out.count("launch-seat watch: growth-warning wait not running for fill-seat\n") == 1

    scratch = growth_world["scratch"]
    (scratch / "done.txt").unlink()
    growth_world["watcher_is_running"]()
    growth_world["spawn"](growth_world["arm"]())
    until_running(growth_world)

    out = one_watch(growth_world)
    assert "launch-seat watch: growth-warning wait running for fill-seat\n" in out
    assert "wait not running" not in out


def test_wait_wakes_once_for_each_new_warning(growth_world):
    scratch = growth_world["scratch"]
    growth_world["watcher_is_running"]()

    first = growth_world["spawn"](growth_world["arm"]())
    until_running(growth_world)
    (scratch / "GROWTH-WARN").write_text(delivered("17:00:00", "rise"))
    out, _ = first.communicate(timeout=20)
    assert first.returncode == 0
    assert out == (
        delivered("17:00:00", "rise")
        + "Run the same command again in the background to hear the next warning.\n"
    )

    second = growth_world["spawn"](growth_world["arm"]())
    until_running(growth_world)
    time.sleep(1.5)
    assert second.poll() is None, "an already delivered warning woke the seat again"
    append(scratch / "GROWTH-WARN", delivered("17:05:00", "young"))
    out, _ = second.communicate(timeout=20)
    assert second.returncode == 0
    assert out.startswith(delivered("17:05:00", "young") + "Run the same command")


def test_wait_does_not_expire_after_thirty_minutes(growth_world, tmp_path):
    """Each sleep moves a fake clock one hour on; the warning comes after three."""
    scratch = growth_world["scratch"]
    growth_world["watcher_is_running"]()
    driver = tmp_path / "fake-clock.py"
    driver.write_text(
        "import pathlib, runpy, sys, time\n"
        "clock = [1000.0]\n"
        "slept = []\n"
        "def sleep(seconds):\n"
        "    clock[0] += 3600\n"
        "    slept.append(seconds)\n"
        "    if len(slept) == 3:\n"
        f"        pathlib.Path({str(scratch / 'GROWTH-WARN')!r}).write_text('late\\n')\n"
        "    assert len(slept) < 20\n"
        "time.sleep = sleep\n"
        "time.monotonic = time.time = lambda: clock[0]\n"
        "sys.argv = sys.argv[1:]\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n",
        encoding="utf-8",
    )
    argv = growth_world["arm"]()
    growth_world["env"]["WAIT_REPLY_TIMEOUT_SECONDS"] = "1"
    process = growth_world["spawn"]([argv[0], str(driver), *argv[1:]])

    out, err = process.communicate(timeout=20)

    assert process.returncode == 0, out + err
    assert out.startswith("late\n")


@pytest.mark.parametrize(
    "ending", ["no-watcher", "zero-pid", "dead-watcher", "STOP", "done.txt"]
)
def test_wait_ends_on_its_own(growth_world, ending):
    scratch = growth_world["scratch"]
    waiting = None
    if ending == "zero-pid":
        # Signal 0 to pid 0 reaches the caller's own group, which is not a watcher.
        (scratch / "watcher.pid").write_text("0\n", encoding="ascii")
    elif ending != "no-watcher":
        watcher = growth_world["watcher_is_running"]()
        waiting = growth_world["spawn"](growth_world["arm"]())
        until_running(growth_world)
        if ending == "dead-watcher":
            watcher.kill()
            watcher.wait(timeout=10)
        else:
            (scratch / ending).write_text("x\n")
    if waiting is None:
        waiting = growth_world["spawn"](growth_world["arm"]())

    out, _ = waiting.communicate(timeout=20)

    assert waiting.returncode == 1
    assert out == "growth-warning wait over: the watcher is gone or the seat is stopped\n"


def test_wait_prints_a_pending_warning_even_when_it_is_over(growth_world):
    (growth_world["scratch"] / "GROWTH-WARN").write_text("pending\n")
    process = growth_world["spawn"](growth_world["arm"]())

    out, _ = process.communicate(timeout=20)

    assert (process.returncode, out) == (0, "pending\n")


OVER = (
    "the handoff packet exists: growth warnings are over for this seat; "
    "do not arm this wait again\n"
)


def test_wait_ends_on_its_own_seats_packet(growth_world):
    growth_world["watcher_is_running"]()
    waiting = growth_world["spawn"](growth_world["arm"]())
    until_running(growth_world)

    growth_world["packet"].write_text("packet\n")
    out, _ = waiting.communicate(timeout=20)

    assert (waiting.returncode, out) == (1, OVER)


@pytest.mark.parametrize("case", ["another-seats", "empty", "missing", "directory", "symlink"])
def test_wait_goes_on_without_its_own_packet(growth_world, case):
    packet = growth_world["packet"]
    growth_world["watcher_is_running"]()
    waiting = growth_world["spawn"](growth_world["arm"]())
    until_running(growth_world)

    if case == "another-seats":
        packet.with_name("handoff-other-seat.txt").write_text("packet\n")
    elif case == "empty":
        packet.write_text("")
    elif case == "directory":
        packet.mkdir()
    elif case == "symlink":
        real = packet.with_name("elsewhere.txt")
        real.write_text("packet\n")
        packet.symlink_to(real)
    time.sleep(2.5)

    assert waiting.poll() is None, "the wait ended without this seat's packet"
    # It is still listening: a warning reaches it.
    (growth_world["scratch"] / "GROWTH-WARN").write_text("after\n")
    out, _ = waiting.communicate(timeout=20)
    assert waiting.returncode == 0
    assert out.startswith("after\n")


def test_wait_armed_after_the_packet_ends_at_once_with_the_same_line(growth_world):
    packet = growth_world["packet"]
    packet.write_text("packet\n")
    os.utime(packet, (1, 1))
    (growth_world["scratch"] / "GROWTH-WARN").write_text("pending\n")
    growth_world["watcher_is_running"]()

    for _ in range(2):
        waiting = growth_world["spawn"](growth_world["arm"]())
        out, _err = waiting.communicate(timeout=20)
        assert (waiting.returncode, out) == (1, OVER)


def test_wait_without_a_packet_path_is_refused(growth_world):
    process = growth_world["spawn"](growth_world["wait_argv"]("--growth-warn"))

    _, err = process.communicate(timeout=20)

    assert process.returncode == 1
    assert err == "usage: wait-reply.py <dir> --growth-warn <handoff-packet>\n"


def test_wait_never_writes_the_seen_file_through_a_symlink(growth_world, tmp_path):
    scratch = growth_world["scratch"]
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched\n")
    (scratch / "GROWTH-WARN.seen").symlink_to(outside)
    (scratch / "GROWTH-WARN").write_text("pending\n")
    growth_world["watcher_is_running"]()

    waiting = growth_world["spawn"](growth_world["arm"]())
    out, _ = waiting.communicate(timeout=20)

    assert outside.read_text() == "untouched\n"
    assert out.startswith("pending\n")
    assert waiting.returncode != 0


def test_wrap_and_stop_rails_go_on_with_the_packet_written(growth_world):
    scratch = growth_world["scratch"]
    packet = growth_world["packet"]
    packet.write_text("packet\n")
    transcript = growth_world["transcript"]
    transcript.write_text(USAGE_LINE.replace("1000", "950000"), encoding="utf-8")
    # Long quiet, so the wrapped watch ends on its second poll.
    os.utime(transcript, (1, 1))

    one_watch(
        growth_world, "--kind", "ROLL", "--workspace", "workspace:7",
        "--cmux", "/usr/bin/false", "--lifecycle-scratch", str(packet.parent),
    )

    assert (scratch / "WRAP").read_text().startswith("WRAP\n")
    assert (scratch / "STOP").read_text().startswith("STOP\n")


def test_watch_of_a_seat_with_no_stop_line_still_warns(growth_world):
    scratch = growth_world["scratch"]
    growth_world["transcript"].write_text(
        USAGE_LINE.replace("1000", "240000"), encoding="utf-8"
    )

    one_watch(growth_world, "--kind", "CHART")

    assert "context reached 240,000 tokens" in (scratch / "GROWTH-WARN").read_text()
    assert not (scratch / "WRAP").exists()
    assert not (scratch / "STOP").exists()


def test_only_one_wait_runs_and_the_status_ends_with_it(growth_world):
    def status():
        return subprocess.run(
            growth_world["wait_argv"]("--growth-wait-status"), timeout=10
        ).returncode

    assert status() == 1
    growth_world["watcher_is_running"]()
    first = growth_world["spawn"](growth_world["arm"]())
    until_running(growth_world)

    second = growth_world["spawn"](growth_world["arm"]())
    out, _ = second.communicate(timeout=20)
    assert second.returncode == 1
    assert "already running" in out

    first.kill()
    first.wait(timeout=10)
    assert status() == 1
