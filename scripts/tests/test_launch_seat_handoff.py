import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading
import time

import pytest


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "lanes" / "tests"))
from usage_engine_setup import declare_scratch_engine  # noqa: E402
LAUNCH = Path(os.environ.get("LAUNCH_SEAT_TEST_SCRIPT", ROOT / "scripts/launch-seat.sh"))
SESSION = "12345678-1234-4abc-8def-123456789abc"
TARGET = "worker-5"
SUCCESSOR = "worker-6"
TARGET_WS_UUID = "00000000-0000-4000-8000-000000000501"
SUCCESSOR_WS_UUID = "00000000-0000-4000-8000-000000000502"


def row(*fields):
    return "\t".join(str(field) for field in fields) + "\n"


@pytest.fixture
def fixture(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    root = tmp_path / "scratch"
    root.mkdir()
    watch = root / f"watch-{TARGET}"
    watch.mkdir()
    transcript = tmp_path / f"{SESSION}.jsonl"
    transcript.write_text(
        json.dumps({"type": "assistant", "message": {"role": "assistant", "usage": {"input_tokens": 1000}}}) + "\n"
    )
    cmux_log = tmp_path / "cmux.log"
    cmux = tmp_path / "cmux"
    cmux.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "with Path(os.environ['CMUX_LOG']).open('a') as log: log.write(' '.join(args) + '\\n')\n"
        "if args[:2] == ['workspace', 'list']: print('workspace:501 worker-5\\nworkspace:502 worker-6')\n"
        "if args[:4] == ['--id-format', 'both', 'workspace', 'list']:\n"
        f"    print('workspace:501 {TARGET_WS_UUID} worker-5\\nworkspace:502 {SUCCESSOR_WS_UUID} worker-6')\n"
        "if args[:1] == ['close-workspace'] and os.environ.get('CMUX_FAIL_CLOSE') == '1': sys.exit(1)\n"
    )
    cmux.chmod(0o755)
    ps = tmp_path / "ps"
    ps.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0 if '7001' in sys.argv else 1)\n")
    ps.chmod(0o755)
    wait = watch / "wait-reply.py"
    wait.write_text(
        "from pathlib import Path\nimport os, time, sys\n"
        "(Path(sys.argv[1]) / 'wait-timeouts').open('a').write(os.environ['WAIT_REPLY_TIMEOUT_SECONDS'] + '\\n')\n"
        "(Path(sys.argv[1]) / 'poll-started').write_text('ready')\n"
        "for name in sys.argv[2:]:\n"
        "    if (Path(sys.argv[1]) / name).exists():\n"
        "        print(name)\n        sys.exit(0)\n"
        "time.sleep(0.15)\nsys.exit(1)\n"
    )
    env = os.environ | {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home.resolve() / ".config"),
        "CLAUDE_TRANSCRIPT_PATH": str(transcript),
        "LAUNCH_SEAT_PS": str(ps),
        "CMUX_LOG": str(cmux_log),
        "HARNESS_ROOT": "/nonexistent/foundry",
    }
    return tmp_path, cwd, root, watch, transcript, cmux, cmux_log, env


def run_watch(fixture, *, poll=60, kind="ROLL"):
    _, cwd, root, watch, _, cmux, _, env = fixture
    argv = [
        str(LAUNCH), "watch", "--scratch", str(watch),
        "--lifecycle-scratch", str(root), "--cwd", str(cwd),
        "--session-id", SESSION, "--label", TARGET, "--kind", kind,
        "--workspace", "workspace:501", "--timeout-min", "2",
        "--poll-interval", str(poll), "--cmux", str(cmux),
    ]
    if kind == "ROLL":
        argv.extend(["--wrap-tokens", "1"])
    return subprocess.run(
        argv,
        env=env,
        text=True,
        capture_output=True,
        timeout=20,
    )


def launch_rows(fixture, *, ack=False):
    _, cwd, root, watch, transcript, _, _, _ = fixture
    stamp = "2026-01-01T00:00:00Z"
    (root / "launch-ledger.tsv").write_text(
        row(stamp, "ROLL", "claude", "model/test", "high", cwd, "brief", "workspace:501", 7001, "launched", "-", "-")
        + row(stamp, "continuation", "claude", "model/test", "high", cwd, "brief", "workspace:502", 7002, "launched", "-", "-")
    )
    lifecycle = (
        row(stamp, "launch", TARGET, "claude", cwd, "workspace:501", "-", 7001, "workspace", "-", TARGET_WS_UUID, "-", "-")
        + row(stamp, "launch", SUCCESSOR, "claude", cwd, "workspace:502", "-", 7002, "workspace", "-", SUCCESSOR_WS_UUID, "-", "-")
    )
    if ack:
        lifecycle += row(stamp, "ack", TARGET, "-", "-", "-", "-", "-", "-", "-", SUCCESSOR, "-", "-")
        lifecycle += row(stamp, "watch", SUCCESSOR, "claude", cwd, "-", SESSION, 8001,
                         root / f"watch-{SUCCESSOR}", "-", "-", 1, 1)
    (root / "seat-lifecycle.tsv").write_text(lifecycle)


def test_pane_scan_runs_twice_before_next_context_poll(fixture):
    launch_rows(fixture)
    watch, cmux_log = fixture[3], fixture[6]

    def finish_after_second_scan():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if cmux_log.exists():
                captures = [
                    line
                    for line in cmux_log.read_text().splitlines()
                    if line.startswith("read-screen ")
                ]
                if len(captures) >= 4:
                    (watch / "done.txt").write_text("DONE\n")
                    return
            time.sleep(0.01)
        raise AssertionError("pane scanner did not reach its second 15-second tick")

    finisher = threading.Thread(target=finish_after_second_scan)
    finisher.start()
    result = run_watch(fixture, poll=30, kind="CLOSE")
    finisher.join()

    assert result.returncode == 0, result.stdout + result.stderr
    captures = [
        line
        for line in cmux_log.read_text().splitlines()
        if line.startswith("read-screen ")
    ]
    assert captures.count("read-screen --workspace workspace:501 --lines 200") == 2
    assert captures.count("read-screen --workspace workspace:502 --lines 200") == 2
    assert result.stdout.count("\tlaunch\t") == 1, "context was polled at the pane cadence"
    assert (watch / "wait-timeouts").read_text().splitlines() == ["15", "15"]


def test_wrapped_quiet_transcript_ends_watch(fixture):
    transcript = fixture[4]
    os.utime(transcript, (1, 1))
    result = run_watch(fixture)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "wrapped transcript quiet for 5 minutes" in result.stdout
    assert (fixture[3] / "WRAP").is_file()


def test_wrapped_growing_transcript_keeps_watch(fixture):
    watch, transcript = fixture[3:5]
    (watch / "done.txt").write_text("DONE\n")
    original_size = transcript.stat().st_size

    def grow():
        for _ in range(5):
            time.sleep(0.03)
            with transcript.open("a") as stream:
                stream.write('{"type":"progress"}\n')

    writer = threading.Thread(target=grow)
    writer.start()
    result = run_watch(fixture)
    writer.join()
    assert transcript.stat().st_size > original_size
    assert result.returncode == 4, result.stdout + result.stderr
    assert "poll window elapsed" in result.stdout


def wait_for_poll(watch):
    deadline = time.monotonic() + 10
    while not (watch / "poll-started").exists():
        assert time.monotonic() < deadline, "watcher never began its first poll"
        time.sleep(0.01)


def test_wrapped_growing_subagent_keeps_watch(fixture):
    watch, transcript = fixture[3:5]
    os.utime(transcript, (1, 1))
    subagents = transcript.parent / SESSION / "subagents"
    subagents.mkdir(parents=True)
    subagent = subagents / "agent-1.jsonl"
    subagent.write_text('{"type":"assistant"}\n')
    os.utime(subagent, (1, 1))
    original_size = subagent.stat().st_size

    def grow():
        wait_for_poll(watch)
        with subagent.open("a") as stream:
            stream.write('{"type":"progress"}\n')

    writer = threading.Thread(target=grow)
    writer.start()
    result = run_watch(fixture)
    writer.join()
    assert subagent.stat().st_size > original_size
    assert result.returncode == 4, result.stdout + result.stderr
    assert "poll window elapsed" in result.stdout


def test_wrapped_stale_mtime_size_growth_keeps_watch(fixture):
    watch, transcript = fixture[3:5]
    os.utime(transcript, (1, 1))
    original_size = transcript.stat().st_size

    def grow():
        wait_for_poll(watch)
        with transcript.open("a") as stream:
            stream.write('{"type":"progress"}\n')
        os.utime(transcript, (1, 1))

    writer = threading.Thread(target=grow)
    writer.start()
    result = run_watch(fixture)
    writer.join()
    assert transcript.stat().st_size > original_size
    assert result.returncode == 4, result.stdout + result.stderr
    assert "poll window elapsed" in result.stdout


def test_wrapped_successor_and_done_end_watch(fixture):
    launch_rows(fixture, ack=False)
    (fixture[3] / "done.txt").write_text("DONE\n")
    old = time.time() - 120
    os.utime(fixture[4], (old, old))
    result = run_watch(fixture, poll=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "wrapped successor handoff recorded" in result.stdout


def test_wrapped_successor_and_retired_receipt_end_watch(fixture):
    launch_rows(fixture, ack=True)
    (fixture[3] / f"retired-{TARGET}.txt").write_text("workspace closed\n")
    old = time.time() - 120
    os.utime(fixture[4], (old, old))
    result = run_watch(fixture, poll=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "retired: workspace closed" in result.stdout


def test_wrapped_successor_and_done_keep_growing_watch(fixture):
    launch_rows(fixture, ack=True)
    (fixture[3] / "done.txt").write_text("DONE\n")
    transcript = fixture[4]
    before = transcript.stat().st_size

    def grow():
        for _ in range(5):
            time.sleep(0.03)
            with transcript.open("a") as stream:
                stream.write('{"type":"progress"}\n')

    writer = threading.Thread(target=grow)
    writer.start()
    result = run_watch(fixture, poll=30)
    writer.join()
    assert transcript.stat().st_size > before
    assert result.returncode == 4, result.stdout + result.stderr
    assert "poll window elapsed" in result.stdout


def test_wrapped_mismatched_successor_keeps_watch(fixture):
    launch_rows(fixture, ack=False)
    lifecycle = fixture[2] / "seat-lifecycle.tsv"
    lifecycle.write_text(lifecycle.read_text().replace(f"\t{SUCCESSOR}\t", "\toutsider-6\t"))
    (fixture[3] / "done.txt").write_text("DONE\n")
    old = time.time() - 120
    os.utime(fixture[4], (old, old))
    result = run_watch(fixture, poll=30)
    assert result.returncode == 4, result.stdout + result.stderr
    assert "poll window elapsed" in result.stdout


def retirement_rows(fixture, *, existing_ack=None):
    launch_rows(fixture, ack=False)
    _, cwd, root, watch, transcript, _, _, _ = fixture
    stamp = "2026-01-01T00:00:00Z"
    stat = transcript.stat()
    with (root / "seat-lifecycle.tsv").open("a") as stream:
        stream.write(row(stamp, "watch", TARGET, "claude", cwd, "-", SESSION, 999999, watch, "-", "-", stat.st_dev, stat.st_ino))
        if existing_ack:
            stream.write(row(stamp, "ack", TARGET, "-", "-", "-", "-", "-", "-", "-", existing_ack, "-", "-"))
    gone_ps = fixture[0] / "retired-target-gone-ps"
    gone_ps.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n")
    gone_ps.chmod(0o755)
    fixture[7]["LAUNCH_SEAT_PS"] = str(gone_ps)


def run_accept(fixture):
    _, _, root, _, _, cmux, _, env = fixture
    return subprocess.run(
        [str(LAUNCH), "accept-handoff", TARGET, "--successor", SUCCESSOR,
         "--scratch", str(root), "--cmux", str(cmux)],
        env=env, text=True, capture_output=True, timeout=20,
    )


def test_accept_handoff_retires_quiet_predecessor(fixture):
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    result = run_accept(fixture)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == f"accepted {TARGET} by {SUCCESSOR}; retired {TARGET} watcher=dead pid=999999"
    assert (fixture[3] / f"retired-{TARGET}.txt").is_file()
    assert fixture[6].read_text().count("close-workspace") == 1


def test_accept_handoff_allows_fresh_transcript_after_process_exit(fixture):
    retirement_rows(fixture)
    result = run_accept(fixture)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith(
        f"retired {TARGET} watcher=dead pid=999999"
    )
    assert fixture[6].read_text().count("close-workspace") == 1


def test_accept_handoff_refuses_mismatched_ack(fixture):
    retirement_rows(fixture, existing_ack="other")
    os.utime(fixture[4], (1, 1))
    result = run_accept(fixture)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "launch_seat_retire_stale_identity" in result.stderr
    assert not fixture[6].exists() or "close-workspace" not in fixture[6].read_text()


def test_accept_handoff_reports_close_denial_once(fixture):
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    fixture[7]["CMUX_FAIL_CLOSE"] = "1"
    result = run_accept(fixture)
    assert result.returncode == 3, result.stdout + result.stderr
    assert result.stderr.startswith("DENIED at retire. Run by hand: ! ")
    assert fixture[6].read_text().count("close-workspace") == 1
    assert not (fixture[3] / f"retired-{TARGET}.txt").exists()



def two_scratch_rows(fixture, *, successor_pid=7002, ledger_pid=None,
                     successor_harness="claude",
                     write_pointer=True, write_successor=True,
                     successor_stamp=None):
    _, cwd, root, _watch, _transcript, _, _, _ = fixture
    stamp = "2026-01-01T00:00:00Z"
    later = successor_stamp or "2026-01-01T00:00:01Z"
    if ledger_pid is None:
        ledger_pid = successor_pid
    successor_scratch = root / f"watch-{SUCCESSOR}"
    successor_scratch.mkdir(exist_ok=True)
    (root / "launch-ledger.tsv").write_text(
        row(stamp, "ROLL", "claude", "model/test", "high", cwd, "brief",
            "workspace:501", 7001, "launched", "-", "-")
    )
    (root / "seat-lifecycle.tsv").write_text(
        row(stamp, "launch", TARGET, "claude", cwd, "workspace:501", "-", 7001,
            "workspace", "-", TARGET_WS_UUID, "-", "-")
    )
    if write_successor:
        (successor_scratch / "launch-ledger.tsv").write_text(
            row(later, "continuation", successor_harness, "model/test", "high", cwd,
                "brief", "workspace:502", ledger_pid, "launched", "-", "-")
        )
        (successor_scratch / "seat-lifecycle.tsv").write_text(
            row(later, "launch", SUCCESSOR, successor_harness, cwd, "workspace:502",
                "-", successor_pid, "workspace", "-", SUCCESSOR_WS_UUID, "-", "-")
        )
    else:
        (successor_scratch / "launch-ledger.tsv").write_text("")
        (successor_scratch / "seat-lifecycle.tsv").write_text("")
    if write_pointer:
        (root / f"successor-scratch-{SUCCESSOR}").write_text(
            str(successor_scratch.resolve()) + "\n"
        )
    return successor_scratch


def two_scratch_retirement(fixture, **kwargs):
    two_scratch_rows(fixture, **kwargs)
    _, cwd, root, watch, transcript, _, _, _ = fixture
    stamp = "2026-01-01T00:00:00Z"
    stat = transcript.stat()
    with (root / "seat-lifecycle.tsv").open("a") as stream:
        stream.write(row(stamp, "watch", TARGET, "claude", cwd, "-", SESSION, 999999,
                         watch, "-", "-", stat.st_dev, stat.st_ino))
    gone_ps = fixture[0] / "retired-target-gone-ps"
    gone_ps.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n")
    gone_ps.chmod(0o755)
    fixture[7]["LAUNCH_SEAT_PS"] = str(gone_ps)


def test_accept_handoff_retires_successor_launched_in_watch_scratch(fixture):
    two_scratch_retirement(fixture)
    os.utime(fixture[4], (1, 1))
    result = run_accept(fixture)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == (
        f"accepted {TARGET} by {SUCCESSOR}; retired {TARGET} watcher=dead pid=999999"
    )
    assert (fixture[3] / f"retired-{TARGET}.txt").is_file()
    assert fixture[6].read_text().count("close-workspace") == 1


def test_accept_handoff_missing_successor_names_searched_scratch(fixture):
    two_scratch_retirement(fixture, write_pointer=False, write_successor=False)
    os.utime(fixture[4], (1, 1))
    result = run_accept(fixture)
    assert result.returncode == 2, result.stdout + result.stderr
    lines = result.stderr.splitlines()
    assert lines[:1] == ["accept-handoff denied: launch_seat_retire_missing_successor"], result.stderr
    assert lines[1:] and lines[1] == f"searched {fixture[2]}", result.stderr
    assert "launch_seat_retire_successor_scratch_mismatch" not in result.stderr
    assert not fixture[6].exists() or "close-workspace" not in fixture[6].read_text()


def test_accept_handoff_followed_identity_mismatch_refuses(fixture):
    two_scratch_retirement(fixture, successor_pid=7002, ledger_pid=7999)
    os.utime(fixture[4], (1, 1))
    result = run_accept(fixture)
    assert result.returncode == 2, result.stdout + result.stderr
    lines = result.stderr.splitlines()
    assert lines[:1] == ["accept-handoff denied: launch_seat_retire_successor_scratch_mismatch"], result.stderr
    successor_scratch = fixture[2] / f"watch-{SUCCESSOR}"
    assert lines[1:] and lines[1] == (
        f"searched {fixture[2]} launched {successor_scratch.resolve()}"
    ), result.stderr
    assert not fixture[6].exists() or "close-workspace" not in fixture[6].read_text()


def test_accept_handoff_successor_scratch_mismatch_names_both_scratches(fixture):
    two_scratch_retirement(fixture, write_successor=False)
    os.utime(fixture[4], (1, 1))
    result = run_accept(fixture)
    assert result.returncode == 2, result.stdout + result.stderr
    lines = result.stderr.splitlines()
    assert lines[:1] == ["accept-handoff denied: launch_seat_retire_successor_scratch_mismatch"], result.stderr
    successor_scratch = fixture[2] / f"watch-{SUCCESSOR}"
    assert lines[1:] and lines[1] == (
        f"searched {fixture[2]} launched {successor_scratch.resolve()}"
    ), result.stderr
    assert not fixture[6].exists() or "close-workspace" not in fixture[6].read_text()


def test_accept_handoff_followed_earlier_successor_refuses(fixture):
    two_scratch_retirement(fixture, successor_stamp="2025-12-31T23:59:59Z")
    os.utime(fixture[4], (1, 1))
    result = run_accept(fixture)
    assert result.returncode == 2, result.stdout + result.stderr
    lines = result.stderr.splitlines()
    assert lines[:1] == ["accept-handoff denied: launch_seat_retire_successor_scratch_mismatch"], result.stderr
    successor_scratch = fixture[2] / f"watch-{SUCCESSOR}"
    assert lines[1:] and lines[1] == (
        f"searched {fixture[2]} launched {successor_scratch.resolve()}"
    ), result.stderr
    assert not fixture[6].exists() or "close-workspace" not in fixture[6].read_text()


def test_accept_handoff_followed_malformed_ledger_names_both_scratches(fixture):
    two_scratch_retirement(fixture)
    (fixture[2] / f"watch-{SUCCESSOR}" / "seat-lifecycle.tsv").unlink()
    os.utime(fixture[4], (1, 1))
    result = run_accept(fixture)
    assert result.returncode == 2, result.stdout + result.stderr
    lines = result.stderr.splitlines()
    assert lines[:1] == ["accept-handoff denied: launch_seat_retire_successor_scratch_mismatch"], result.stderr
    successor_scratch = fixture[2] / f"watch-{SUCCESSOR}"
    assert lines[1:] and lines[1] == (
        f"searched {fixture[2]} launched {successor_scratch.resolve()}"
    ), result.stderr
    assert "launch_seat_retire_malformed_ledger" not in result.stderr
    assert not fixture[6].exists() or "close-workspace" not in fixture[6].read_text()


def test_launch_writes_successor_scratch_pointer_and_accept_handoff_retires(fixture):
    tmp_path, cwd, root, watch, transcript, cmux, cmux_log, env = fixture
    stamp = "2026-01-01T00:00:00Z"
    (root / "launch-ledger.tsv").write_text(
        row(stamp, "ROLL", "claude", "model/test", "high", cwd, "brief",
            "workspace:501", 7001, "launched", "-", "-")
    )
    stat = transcript.stat()
    (root / "seat-lifecycle.tsv").write_text(
        row(stamp, "launch", TARGET, "claude", cwd, "workspace:501", "-", 7001,
            "workspace", "-", TARGET_WS_UUID, "-", "-")
        + row(stamp, "watch", TARGET, "claude", cwd, "-", SESSION, 999999,
              watch, "-", "-", stat.st_dev, stat.st_ino)
    )
    gone_ps = tmp_path / "retired-target-gone-ps"
    gone_ps.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n")
    gone_ps.chmod(0o755)
    env["LAUNCH_SEAT_PS"] = str(gone_ps)
    os.utime(transcript, (1, 1))

    brief = tmp_path / "brief.md"
    brief.write_text("fixture brief\n")
    pgrep = tmp_path / "pgrep"
    pgrep.write_text("#!/bin/sh\nprintf '7002\\n'\n")
    pgrep.chmod(0o755)
    cmux.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "with Path(os.environ['CMUX_LOG']).open('a') as log: log.write(' '.join(args) + '\\n')\n"
        "if args[:1] == ['new-workspace']: print('workspace:502'); sys.exit(0)\n"
        "if args[:2] == ['workspace', 'list']:\n"
        "    print('workspace:501 worker-5\\nworkspace:502 worker-6')\n"
        "if args[:4] == ['--id-format', 'both', 'workspace', 'list']:\n"
        f"    print('workspace:501 {TARGET_WS_UUID} worker-5\\nworkspace:502 {SUCCESSOR_WS_UUID} worker-6')\n"
        "if args[:1] == ['close-workspace'] and os.environ.get('CMUX_FAIL_CLOSE') == '1': sys.exit(1)\n"
    )
    cmux.chmod(0o755)

    successor_scratch = root / f"watch-{SUCCESSOR}"
    # The successor's pin is not a Claude id, so the model guard needs a declared engine.
    declare_scratch_engine(tmp_path / "engine", env["XDG_CONFIG_HOME"])
    launched = subprocess.run(
        [
            str(LAUNCH),
            "--kind", "CHART",
            "--harness", "omp",
            "--model", "openai/gpt-test",
            "--thinking", "high",
            "--cwd", str(cwd),
            "--brief", str(brief),
            "--scratch", str(successor_scratch),
            "--name", SUCCESSOR,
            "--cmux", str(cmux),
            "--pgrep", str(pgrep),
            "--ready-timeout", "0",
            "--no-census",
            "--no-watch",
        ],
        env=env, text=True, capture_output=True, timeout=30,
    )
    assert launched.returncode == 0, launched.stdout + launched.stderr
    pointer = root / f"successor-scratch-{SUCCESSOR}"
    assert pointer.is_file(), launched.stdout + launched.stderr
    assert pointer.read_text() == str(successor_scratch.resolve()) + "\n", pointer.read_text()

    result = run_accept(fixture)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == (
        f"accepted {TARGET} by {SUCCESSOR}; retired {TARGET} watcher=dead pid=999999"
    )
    assert (watch / f"retired-{TARGET}.txt").is_file()
    assert cmux_log.read_text().count("close-workspace") == 1



# --- cleanup row transfer at accept-handoff -------------------------------

REG_HEADER = "repo\tpath\tkind\tseat\trow\tcreated_at\n"


def private_registry(watch, rows=""):
    watch.mkdir(parents=True, exist_ok=True)
    watch.chmod(0o700)
    registry = watch / "cleanup-items.tsv"
    registry.write_text(REG_HEADER + rows)
    registry.chmod(0o600)
    return registry


def predecessor_rows(fixture):
    # The row's worktree lies under the predecessor's scratch, one of the
    # roots transfer carries rows from.
    base = fixture[0].resolve()
    return row(base / "repo", fixture[2].resolve() / "row-wt", "worktree", TARGET, "ROW",
               "2026-01-01T00:00:00Z")


def transfer_report(stdout):
    """The (path, state) of each cleanup_transfer_result line, and the
    cleanup_transfer summary lines, as the helper printed them."""
    lines = stdout.splitlines()
    results = [
        json.loads(line[len("cleanup_transfer_result: "):])
        for line in lines if line.startswith("cleanup_transfer_result: ")
    ]
    return (
        [(item["source"][1], item["state"]) for item in results],
        [line for line in lines if line.startswith("cleanup_transfer: ")],
    )


def accepted_line():
    return f"accepted {TARGET} by {SUCCESSOR}; retired {TARGET} watcher=dead pid=999999"


def test_accept_handoff_transfers_predecessor_cleanup_rows(fixture):
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    root = fixture[2]
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    succ = private_registry(root / f"watch-{SUCCESSOR}")
    result = run_accept(fixture)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[0] == accepted_line(), result.stdout + result.stderr
    assert transfer_report(result.stdout) == (
        [(str(root.resolve() / "row-wt"), "carried")],
        [f"cleanup_transfer: 1 rows from {TARGET} to {SUCCESSOR}"],
    ), result.stdout + result.stderr
    assert "warning: cleanup" not in result.stderr, result.stderr
    base = fixture[0].resolve()
    rows = [line.split("\t") for line in succ.read_text().splitlines()[1:]]
    assert [item[:5] for item in rows] == [
        [str(base / "repo"), str(root.resolve() / "row-wt"), "worktree", SUCCESSOR, "ROW"]
    ]
    assert pred.read_bytes() == pred_before
    assert (fixture[3] / f"retired-{TARGET}.txt").is_file()


def test_accept_handoff_transfers_into_followed_successor_scratch(fixture):
    successor_scratch = two_scratch_rows(fixture)
    two_scratch_retirement(fixture)
    os.utime(fixture[4], (1, 1))
    private_registry(fixture[3], predecessor_rows(fixture))
    # The successor launched with --scratch <root>/watch-<successor>, so its
    # own registry is the canonical watch child of that scratch.
    succ = private_registry(successor_scratch / f"watch-{SUCCESSOR}")
    result = run_accept(fixture)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"cleanup_transfer: 1 rows from {TARGET} to {SUCCESSOR}" in result.stdout.splitlines()
    rows = [line.split("\t") for line in succ.read_text().splitlines()[1:]]
    assert [item[3] for item in rows] == [SUCCESSOR]


def test_accept_handoff_reports_refused_transfer_and_still_retires(fixture):
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred.chmod(0o644)
    succ = private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    before = succ.read_bytes()
    result = run_accept(fixture)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[0] == (
        f"accepted {TARGET} by {SUCCESSOR}; retired {TARGET} watcher=dead pid=999999"
    )
    assert "cleanup_transfer:" not in result.stdout
    assert (
        f"warning: cleanup transfer from {TARGET} to {SUCCESSOR} incomplete (exit 2): "
        f"worktree-sweep: cleanup_transfer refused: predecessor registry {pred.resolve()}: "
        "mode 0644, expected 0600"
    ) in result.stderr, result.stderr
    assert succ.read_bytes() == before
    assert (fixture[3] / f"retired-{TARGET}.txt").is_file()
    assert fixture[6].read_text().count("close-workspace") == 1


def retirement_incomplete_warning(reason):
    return (
        f"warning: retirement of {TARGET} did not complete in this run ({reason}); "
        f"cleanup rows were still offered to {SUCCESSOR} under the recorded handoff"
    )


def successor_rows(succ):
    return [line.split("\t") for line in succ.read_text().splitlines()[1:]]


def assert_row_moved(fixture, result, succ, pred, pred_before, *, carried=1):
    """The predecessor's one row is the successor's, exactly once; this run
    carried CARRIED new rows; the predecessor's registry is never written."""
    base = fixture[0].resolve()
    assert f"cleanup_transfer: {carried} rows from {TARGET} to {SUCCESSOR}" in (
        result.stdout.splitlines()
    ), result.stdout + result.stderr
    assert [item[:5] for item in successor_rows(succ)] == [
        [str(base / "repo"), str(fixture[2].resolve() / "row-wt"), "worktree", SUCCESSOR, "ROW"]
    ]
    assert pred.read_bytes() == pred_before


def assert_no_retired_claim(stderr):
    assert "was retired" not in stderr, stderr
    assert "is not retired" not in stderr, stderr


def assert_no_removal_plan(stdout):
    # A denied retire prints no removal plan: the predecessor may still run.
    assert "worktree remove" not in stdout, stdout
    assert "kept " not in stdout, stdout
    assert "gone " not in stdout, stdout


def test_accept_handoff_moves_rows_when_retirement_is_denied(fixture):
    # The handoff is accepted but retire is denied (the close fails): the
    # rows still move to the successor, and retirement stays denied with its
    # own exit status, no receipt and no removal plan.
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    succ = private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    fixture[7]["CMUX_FAIL_CLOSE"] = "1"
    result = run_accept(fixture)
    assert result.returncode == 3, result.stdout + result.stderr
    assert result.stderr.startswith("DENIED at retire. Run by hand: ! "), result.stderr
    assert not (fixture[3] / f"retired-{TARGET}.txt").exists()
    assert "accepted " not in result.stdout
    assert_row_moved(fixture, result, succ, pred, pred_before)
    # The close failure prints no reason token, so the warning names retire's exit.
    assert result.stderr.splitlines()[-1] == retirement_incomplete_warning("retire exit 3"), result.stderr
    assert_no_removal_plan(result.stdout)
    assert_no_retired_claim(result.stderr)


def test_accept_handoff_moves_no_row_when_the_acceptance_is_refused(fixture):
    # The recorded acknowledgement names another successor, so this handoff
    # is never accepted: nothing is retired and no row moves.
    retirement_rows(fixture, existing_ack="other")
    os.utime(fixture[4], (1, 1))
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    succ = private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    succ_before = succ.read_bytes()
    result = run_accept(fixture)
    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stderr.startswith("accept-handoff denied: "), result.stderr
    assert "cleanup_transfer" not in result.stdout + result.stderr
    assert "cleanup rows were still offered" not in result.stderr
    assert succ.read_bytes() == succ_before
    assert pred.read_bytes() == pred_before
    assert not (fixture[3] / "inherited-roots.tsv").exists()
    assert not (fixture[2] / f"watch-{SUCCESSOR}" / "inherited-roots.tsv").exists()


def lane_scratch_rows(fixture):
    """A lane worktree the predecessor dispatched under a lane scratch that
    is not its lifecycle scratch: lane_roots.py's lane-roots.tsv in that
    scratch, the record of that scratch under the predecessor's own name
    (worktree-sweep.py record-lane-scratch, which transfer does not read)
    and the predecessor's cleanup row for the worktree, which lies outside
    every scratch the predecessor launched with."""
    base = fixture[0].resolve()
    lanes = base / "lanes"
    lanes.mkdir()
    lane_wt = base / "lane-trees" / "LANE1"
    (lanes / "lane-roots.tsv").write_text(
        "path\trepo\tbranch\tcreated_at\n"
        + row(lane_wt, base / "repo", "roll/lane1", "2026-01-01T00:00:00Z")
    )
    pred = private_registry(
        fixture[3], row(base / "repo", lane_wt, "worktree", TARGET, "LANE1", "2026-01-01T00:00:00Z")
    )
    recorded = subprocess.run(
        [sys.executable, "-I", str(ROOT / "scripts/worktree-sweep.py"), "record-lane-scratch",
         "--registry", str(pred), "--seat", TARGET, "--scratch", str(lanes)],
        env=fixture[7], text=True, capture_output=True, timeout=20,
    )
    assert recorded.returncode == 0, recorded.stdout + recorded.stderr
    assert recorded.stdout == "added\n"
    return pred, lane_wt


def test_accept_handoff_carries_a_lane_worktree_dispatched_under_another_scratch(fixture):
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    pred, lane_wt = lane_scratch_rows(fixture)
    pred_before = pred.read_bytes()
    succ = private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    result = run_accept(fixture)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[0] == accepted_line(), result.stdout + result.stderr
    assert transfer_report(result.stdout) == (
        [(str(lane_wt), "carried")],
        [f"cleanup_transfer: 1 rows from {TARGET} to {SUCCESSOR}"],
    ), result.stdout + result.stderr
    assert "warning: cleanup" not in result.stderr, result.stderr
    base = fixture[0].resolve()
    assert [item[:5] for item in successor_rows(succ)] == [
        [str(base / "repo"), str(lane_wt), "worktree", SUCCESSOR, "LANE1"]
    ]
    assert pred.read_bytes() == pred_before


def rerun_after_later_retirement(fixture, *, two_scratch):
    root = fixture[2]
    if two_scratch:
        # The successor launched into its own scratch, so the predecessor and
        # successor scratches differ.
        two_scratch_retirement(fixture)
        successor_scratch = root / f"watch-{SUCCESSOR}"
    else:
        retirement_rows(fixture)
        successor_scratch = root
    os.utime(fixture[4], (1, 1))
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    succ = private_registry(successor_scratch / f"watch-{SUCCESSOR}")
    fixture[7]["CMUX_FAIL_CLOSE"] = "1"
    failed = run_accept(fixture)
    assert failed.returncode == 3, failed.stdout + failed.stderr
    assert_row_moved(fixture, failed, succ, pred, pred_before)
    moved = succ.read_bytes()

    # The predecessor is retired later by its own retire run.
    del fixture[7]["CMUX_FAIL_CLOSE"]
    _, _, root, _, _, cmux, _, env = fixture
    retired = subprocess.run(
        [str(LAUNCH), "retire", TARGET, "--scratch", str(root), "--cmux", str(cmux)],
        env=env, text=True, capture_output=True, timeout=20,
    )
    assert retired.returncode == 0, retired.stdout + retired.stderr
    assert (fixture[3] / f"retired-{TARGET}.txt").is_file()
    assert succ.read_bytes() == moved, "retire alone must not transfer"

    # A rerun cannot retire an already-retired seat; the recorded handoff
    # still holds, so the transfer reruns and carries nothing twice.
    rerun = run_accept(fixture)
    assert rerun.returncode == 2, rerun.stdout + rerun.stderr
    assert "launch_seat_retire_stale_identity" in rerun.stderr
    assert_no_retired_claim(rerun.stderr)
    assert rerun.stderr.splitlines()[-1] == retirement_incomplete_warning(
        "launch_seat_retire_stale_identity"
    ), rerun.stderr
    assert_row_moved(fixture, rerun, succ, pred, pred_before, carried=0)
    assert succ.read_bytes() == moved, "a rerun carried a row twice"


def test_accept_handoff_rerun_after_later_retirement_carries_nothing_twice(fixture):
    rerun_after_later_retirement(fixture, two_scratch=False)


def test_accept_handoff_two_scratch_rerun_carries_nothing_twice(fixture):
    rerun_after_later_retirement(fixture, two_scratch=True)


@pytest.mark.parametrize("form", ["symlinked", "relative"])
def test_accept_handoff_denied_retire_moves_rows_through_a_noncanonical_scratch(fixture, form):
    # The sweep refuses non-canonical scratch paths, so a scratch passed
    # through a symlinked directory or as a relative path is resolved before
    # the transfer; retire refuses on a receipt already present.
    tmp_path, _, root, watch, _, cmux, _, env = fixture
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    if form == "symlinked":
        alias = tmp_path / "alias"
        alias.symlink_to(tmp_path, target_is_directory=True)
        scratch_arg = str(alias / "scratch")
        run_cwd = None
    else:
        scratch_arg = "scratch"
        run_cwd = tmp_path
    assert scratch_arg != str(root.resolve())
    # The watch row records the watch scratch in the form the caller passes.
    lifecycle = root / "seat-lifecycle.tsv"
    recorded = lifecycle.read_text()
    assert recorded.count(f"\t{watch}\t") == 1, recorded
    lifecycle.write_text(recorded.replace(f"\t{watch}\t", f"\t{scratch_arg}/watch-{TARGET}\t"))
    pred = private_registry(watch, predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    succ = private_registry(root / f"watch-{SUCCESSOR}")
    (watch / f"retired-{TARGET}.txt").write_text("retired\n")
    result = subprocess.run(
        [str(LAUNCH), "accept-handoff", TARGET, "--successor", SUCCESSOR,
         "--scratch", scratch_arg, "--cmux", str(cmux)],
        cwd=run_cwd, env=env, text=True, capture_output=True, timeout=20,
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "launch_seat_retire_stale_identity" in result.stderr
    assert_no_retired_claim(result.stderr)
    assert result.stderr.splitlines()[-1] == retirement_incomplete_warning(
        "launch_seat_retire_stale_identity"
    ), result.stderr
    assert_row_moved(fixture, result, succ, pred, pred_before)
    assert_no_removal_plan(result.stdout)


def test_accept_handoff_rerun_that_retires_carries_nothing_twice(fixture):
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    succ = private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    fixture[7]["CMUX_FAIL_CLOSE"] = "1"
    failed = run_accept(fixture)
    assert failed.returncode == 3, failed.stdout + failed.stderr
    assert_row_moved(fixture, failed, succ, pred, pred_before)
    moved = succ.read_bytes()
    del fixture[7]["CMUX_FAIL_CLOSE"]
    rerun = run_accept(fixture)
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert rerun.stdout.splitlines()[0] == accepted_line(), rerun.stdout + rerun.stderr
    # The successor already holds the row, so it is held, not carried again.
    assert transfer_report(rerun.stdout) == (
        [(str(fixture[2].resolve() / "row-wt"), "held")],
        [f"cleanup_transfer: 0 rows from {TARGET} to {SUCCESSOR}"],
    ), rerun.stdout + rerun.stderr
    assert succ.read_bytes() == moved


def denied_by_planted_receipt(fixture, plant, reason="launch_seat_retire_stale_identity"):
    """Plant a retirement receipt in the seat-writable watch scratch, which
    makes retire refuse before any close. A receipt is never a retirement:
    nothing is closed and retire stays refused, while the accepted handoff
    still carries the rows."""
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    succ = private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    plant(fixture[3] / f"retired-{TARGET}.txt")
    result = run_accept(fixture)
    assert result.returncode == 2, result.stdout + result.stderr
    assert reason in result.stderr
    assert not fixture[6].exists() or "close-workspace" not in fixture[6].read_text()
    assert result.stderr.splitlines()[-1] == retirement_incomplete_warning(reason), result.stderr
    assert_row_moved(fixture, result, succ, pred, pred_before)
    assert_no_removal_plan(result.stdout)
    assert_no_retired_claim(result.stderr)
    return result


def test_accept_handoff_forged_receipt_keeps_retire_refused(fixture):
    denied_by_planted_receipt(fixture, lambda receipt: receipt.write_text("retired\n"))


def test_accept_handoff_symlinked_receipt_keeps_retire_refused(fixture):
    def plant(receipt):
        real = fixture[0] / "elsewhere-receipt.txt"
        real.write_text("retired\n")
        receipt.symlink_to(real)

    denied_by_planted_receipt(fixture, plant)


def test_accept_handoff_stale_identity_without_receipt_is_not_called_retired(fixture):
    # A stale-identity refusal for another cause (the transcript is not the
    # one the watch row recorded) is not an earlier retirement.
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    succ = private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    replacement = fixture[0] / "replacement.jsonl"
    replacement.write_bytes(fixture[4].read_bytes())
    os.utime(replacement, (1, 1))
    fixture[7]["CLAUDE_TRANSCRIPT_PATH"] = str(replacement)
    result = run_accept(fixture)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "launch_seat_retire_stale_identity" in result.stderr
    assert not (fixture[3] / f"retired-{TARGET}.txt").exists()
    assert result.stderr.splitlines()[-1] == retirement_incomplete_warning(
        "launch_seat_retire_stale_identity"
    ), result.stderr
    assert_no_retired_claim(result.stderr)
    assert_row_moved(fixture, result, succ, pred, pred_before)


def test_accept_handoff_receipt_with_other_refusal_names_that_refusal(fixture):
    # A receipt file is not enough: when retire refuses for another reason,
    # the warning names that reason.
    def plant(receipt):
        receipt.write_text("retired\n")
        fixture[7]["CLAUDE_TRANSCRIPT_PATH"] = str(fixture[0] / "missing.jsonl")

    reason = "launch_seat_retire_missing_transcript"
    result = denied_by_planted_receipt(fixture, plant, reason=reason)
    assert "launch_seat_retire_stale_identity" not in result.stderr


# --- a transfer that is not complete is named, never read as done ---------


def test_accept_handoff_names_a_transfer_committed_with_conflicts(fixture):
    # Another seat already claims the row's path in the successor's registry:
    # the helper commits with a conflict (exit 1) and the row stays with the
    # predecessor. The caller names it on stderr and never prints the summary
    # as a completed transfer.
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    base = fixture[0].resolve()
    succ = private_registry(
        fixture[2] / f"watch-{SUCCESSOR}",
        row(base / "repo", fixture[2].resolve() / "row-wt", "worktree", "worker-9", "ROW",
            "2026-01-01T00:00:00Z"),
    )
    succ_before = succ.read_bytes()
    result = run_accept(fixture)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[0] == accepted_line(), result.stdout + result.stderr
    assert "cleanup_transfer" not in result.stdout, result.stdout
    warning = (
        f"warning: cleanup rows only partly transferred from {TARGET} to {SUCCESSOR} "
        "(exit 1, committed with conflicts): cleanup_transfer_result: "
    )
    assert warning in result.stderr, result.stderr
    assert '"state": "conflict", "reason": "owner_mismatch"' in result.stderr, result.stderr
    assert succ.read_bytes() == succ_before
    assert pred.read_bytes() == pred_before


def fake_sweep_launcher(fixture, output, status):
    """launch-seat.sh run from a toolkit folder whose worktree-sweep.py
    prints OUTPUT and exits STATUS for transfer and hands every other verb to
    the real helper. launch-seat.sh finds its helper beside itself, so the
    fake is reached only through that folder; every other file is this
    repository's own, linked."""
    toolkit = fixture[0] / "toolkit"
    scripts = toolkit / "scripts"
    scripts.mkdir(parents=True)
    for entry in (ROOT / "scripts").iterdir():
        if entry.name != "worktree-sweep.py":
            (scripts / entry.name).symlink_to(entry)
    for name in ("skills", "launchd-kit"):
        (toolkit / name).symlink_to(ROOT / name)
    canned = fixture[0] / "transfer-output.txt"
    canned.write_text(output)
    calls = fixture[0] / "transfer-argv.jsonl"
    (scripts / "worktree-sweep.py").write_text(
        "import json, subprocess, sys\n"
        "if sys.argv[1:2] == ['transfer']:\n"
        f"    open({str(calls)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"    sys.stdout.write(open({str(canned)!r}).read())\n"
        f"    raise SystemExit({status})\n"
        "raise SystemExit(subprocess.call(\n"
        f"    [sys.executable, '-I', {str(ROOT / 'scripts' / 'worktree-sweep.py')!r}, *sys.argv[1:]]))\n"
    )
    return scripts / "launch-seat.sh"


def run_accept_through(fixture, launcher):
    _, _, root, _, _, cmux, _, env = fixture
    return subprocess.run(
        [str(launcher), "accept-handoff", TARGET, "--successor", SUCCESSOR,
         "--scratch", str(root), "--cmux", str(cmux)],
        env=env, text=True, capture_output=True, timeout=20,
    )


SUMMARY = f"cleanup_transfer: 1 rows from {TARGET} to {SUCCESSOR}"
RESULT = 'cleanup_transfer_result: {"state": "carried"}'


def accept_through_fake(fixture, output, status=0):
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    private_registry(fixture[3], predecessor_rows(fixture))
    private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    result = run_accept_through(fixture, fake_sweep_launcher(fixture, output, status))
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[0] == accepted_line(), result.stdout + result.stderr
    return result


def transfer_calls(fixture):
    path = fixture[0] / "transfer-argv.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_accept_handoff_reports_a_transfer_in_the_helper_grammar(fixture):
    result = accept_through_fake(fixture, f"{RESULT}\n{SUMMARY}\n")
    assert result.stdout.splitlines()[1:3] == [RESULT, SUMMARY], result.stdout
    assert "warning: cleanup" not in result.stderr, result.stderr
    # The helper re-reads the recorded acceptance (--accepted) before it
    # opens either registry; accept-handoff never asks for carried paths.
    root = fixture[2].resolve()
    assert transfer_calls(fixture) == [[
        "transfer", "--scratch", str(root), "--successor-scratch", str(root),
        f"--from={TARGET}", f"--to={SUCCESSOR}", "--accepted",
    ]]


def test_accept_handoff_asks_the_helper_to_check_the_acceptance_on_a_denied_retire(fixture):
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    private_registry(fixture[3], predecessor_rows(fixture))
    private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    fixture[7]["CMUX_FAIL_CLOSE"] = "1"
    launcher = fake_sweep_launcher(fixture, f"{RESULT}\n{SUMMARY}\n", 0)
    result = run_accept_through(fixture, launcher)
    assert result.returncode == 3, result.stdout + result.stderr
    root = fixture[2].resolve()
    assert transfer_calls(fixture) == [[
        "transfer", "--scratch", str(root), "--successor-scratch", str(root),
        f"--from={TARGET}", f"--to={SUCCESSOR}", "--accepted",
    ]]
    assert result.stderr.splitlines()[-1] == retirement_incomplete_warning("retire exit 3"), result.stderr


@pytest.mark.parametrize(
    "output, fault",
    [
        (f"transfer_foreign_row: /x\n{SUMMARY}\n", "line 1: outside the transfer grammar"),
        (f"{RESULT}\n", "no summary line"),
        ("", "line 1: outside the transfer grammar"),
        (f"{SUMMARY}\n{SUMMARY}\n", "line 2: a second summary line"),
        (f"cleanup_transfer: 1 rows from {TARGET} to worker-7\n", "line 1: a malformed summary line"),
        (f"cleanup_transfer: 1 rows from worker-7 to {SUCCESSOR}\n", "line 1: a malformed summary line"),
        (f"{SUMMARY} \n", "line 1: a malformed summary line"),
        (f"cleanup_transfer: 01 rows from {TARGET} to {SUCCESSOR}\n", "line 1: a malformed summary line"),
        (f"cleanup_transfer: rows from {TARGET} to {SUCCESSOR}\n", "line 1: a malformed summary line"),
        (f"cleanup_transfer: 1 row from {TARGET} to {SUCCESSOR}\n", "line 1: a malformed summary line"),
        (f"{SUMMARY}\n{RESULT}\n", "line 2: a result line after the summary"),
        (f"{SUMMARY}\ncleanup_transfer_path: /x\n", "line 2: a path line not asked for"),
        (f"C{SUMMARY[1:]}\n", "line 1: outside the transfer grammar"),
        (f"- {SUMMARY}\n", "line 1: outside the transfer grammar"),
        (f"```\n{SUMMARY}\n```\n", "line 1: outside the transfer grammar"),
        (f"{RESULT}\n\n{SUMMARY}\n", "line 2: outside the transfer grammar"),
        ('cleanup_transfer_result: {"state": "carried"\n' + SUMMARY + "\n",
         "line 1: outside the transfer grammar"),
        (f"cleanup_transfer_result:{{}}\n{SUMMARY}\n", "line 1: outside the transfer grammar"),
        (f"{SUMMARY}\nwarning: x\n", "line 2: outside the transfer grammar"),
    ],
    ids=[
        "unknown-line", "no-summary", "empty", "second-summary", "other-successor",
        "other-predecessor", "trailing-space", "padded-count", "no-count", "singular-rows",
        "result-after-summary", "path-not-asked", "other-case", "bullet", "fenced",
        "blank-line", "torn-result", "result-without-space", "stderr-line",
    ],
)
def test_accept_handoff_never_reads_output_outside_the_grammar_as_done(fixture, output, fault):
    result = accept_through_fake(fixture, output)
    assert (
        f"warning: cleanup transfer from {TARGET} to {SUCCESSOR} not confirmed "
        f"(exit 0, output outside the transfer grammar: {fault}): "
    ) in result.stderr, result.stderr
    assert SUMMARY not in result.stdout.splitlines(), result.stdout


@pytest.mark.parametrize(
    "status, named",
    [
        (1, f"cleanup rows only partly transferred from {TARGET} to {SUCCESSOR} "
            "(exit 1, committed with conflicts)"),
        (2, f"cleanup transfer from {TARGET} to {SUCCESSOR} incomplete (exit 2)"),
        (3, f"cleanup transfer from {TARGET} to {SUCCESSOR} failed (exit 3)"),
        (124, f"cleanup transfer from {TARGET} to {SUCCESSOR} failed (exit 124)"),
    ],
)
def test_accept_handoff_names_every_nonzero_transfer_exit(fixture, status, named):
    # The output is in the grammar; the exit status alone decides.
    result = accept_through_fake(fixture, f"{RESULT}\n{SUMMARY}\n", status)
    assert f"warning: {named}: {RESULT}" in result.stderr, result.stderr
    assert SUMMARY not in result.stdout.splitlines(), result.stdout


def retire_through_fake(fixture, output, status=0):
    """Retire the acknowledged predecessor with the successor as the caller,
    so retire asks the helper for the carried paths (--report-paths)."""
    retirement_rows(fixture, existing_ack=SUCCESSOR)
    os.utime(fixture[4], (1, 1))
    private_registry(fixture[3])
    succ = private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    launcher = fake_sweep_launcher(fixture, output, status)
    _, _, root, _, _, cmux, _, env = fixture
    env = env | {"CLEANUP_SEAT": SUCCESSOR, "CLEANUP_ITEMS_REGISTRY": str(succ.resolve())}
    result = subprocess.run(
        [str(launcher), "retire", TARGET, "--scratch", str(root), "--cmux", str(cmux)],
        env=env, text=True, capture_output=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def test_retire_reads_carried_paths_only_after_the_summary(fixture):
    path = fixture[2].resolve() / "row-wt"
    result = retire_through_fake(
        fixture, f"{RESULT}\n{SUMMARY}\ncleanup_transfer_path: {path}\n"
    )
    assert SUMMARY in result.stdout.splitlines(), result.stdout + result.stderr
    assert "cleanup_transfer_path" not in result.stdout, result.stdout
    assert "warning: cleanup" not in result.stderr, result.stderr
    # A plain retire asks for carried paths and never claims an acceptance.
    [call] = transfer_calls(fixture)
    assert "--report-paths" in call and "--accepted" not in call, call


@pytest.mark.parametrize(
    "status, body, named",
    [
        (0, "cleanup_transfer_path: /x\n" + SUMMARY + "\n",
         f"cleanup transfer from {TARGET} to the caller not confirmed: exit 0, output outside "
         "the transfer grammar: line 1: a path line before the summary"),
        (1, f"{RESULT}\n{SUMMARY}\n",
         f"cleanup rows only partly transferred from {TARGET} to the caller: exit 1, "
         "committed with conflicts"),
        (2, "worktree-sweep: cleanup_transfer refused: x\n",
         f"cleanup transfer from {TARGET} to the caller incomplete: exit 2"),
    ],
    ids=["path-before-summary", "conflicts", "incomplete"],
)
def test_retire_falls_back_when_the_transfer_is_not_complete(fixture, status, body, named):
    result = retire_through_fake(fixture, body, status)
    assert f"warning: {named}: " in result.stderr, result.stderr
    assert "plan lines that follow were checked for the retired seat" in result.stderr
    assert SUMMARY not in result.stdout.splitlines(), result.stdout


# --- one holder: a retire by a seat other than the recorded successor -----

THIRD = "worker-7"
ACK_HEAD = ["2026-01-01T00:00:00Z", "ack", TARGET] + ["-"] * 7


def ack_line(fields):
    return "\t".join(fields) + "\n"


# The ack row retirement_rows(existing_ack=SUCCESSOR) writes, in the form
# acknowledge writes it.
RECORDED_ACK = ack_line(ACK_HEAD + [SUCCESSOR, "-", "-"])


def run_retire_as(fixture, seat, registry):
    """Retire the predecessor under SEAT's pinned cleanup identity, so retire
    offers the predecessor's rows to that seat."""
    _, _, root, _, _, cmux, _, env = fixture
    env = env | {"CLEANUP_SEAT": seat, "CLEANUP_ITEMS_REGISTRY": str(registry.resolve())}
    return subprocess.run(
        [str(LAUNCH), "retire", TARGET, "--scratch", str(root), "--cmux", str(cmux)],
        env=env, text=True, capture_output=True, timeout=20,
    )


def handed_to_another(caller):
    return (f"the recorded handoff names {SUCCESSOR} as the successor of {TARGET}, "
            f"not the caller {caller}")


def assert_rows_kept(result, registry, before, reason):
    """The caller's registry is unchanged, no transfer ran, and stderr names
    why the rows stayed where they are."""
    assert registry.read_bytes() == before, "the caller took rows it was not handed"
    assert "cleanup_transfer" not in result.stdout, result.stdout
    warning = (
        f"warning: cleanup rows not transferred from {TARGET} to the caller: {reason}; "
        "plan lines that follow were checked for the retired seat and will not pass "
        "the guard when the caller runs them"
    )
    assert warning in result.stderr.splitlines(), result.stderr


def act_at_close(fixture, action):
    """The fixture's cmux also runs ACTION, Python lines with `lifecycle`
    bound to the predecessor's seat-lifecycle.tsv, when retire closes the
    workspace: a writer that changes the lifecycle after retire's own checks
    and before retire offers the rows."""
    cmux, root = fixture[5], fixture[2]
    cmux.write_text(
        cmux.read_text()
        + "if args[:1] == ['close-workspace']:\n"
        + f"    lifecycle = Path({str(root / 'seat-lifecycle.tsv')!r})\n"
        + "".join(f"    {line}\n" for line in action)
    )


def test_retire_by_a_third_seat_leaves_rows_with_the_accepted_successor(fixture):
    # The successor accepted the handoff and took the rows, but the close
    # failed. A later retire of the predecessor run by a third seat retires
    # it and hands that seat nothing, so the rows keep one holder.
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    succ = private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    third = private_registry(fixture[2] / f"watch-{THIRD}")
    third_before = third.read_bytes()
    fixture[7]["CMUX_FAIL_CLOSE"] = "1"
    accepted = run_accept(fixture)
    assert accepted.returncode == 3, accepted.stdout + accepted.stderr
    assert_row_moved(fixture, accepted, succ, pred, pred_before)
    moved = succ.read_bytes()
    del fixture[7]["CMUX_FAIL_CLOSE"]

    retired = run_retire_as(fixture, THIRD, third)
    assert retired.returncode == 0, retired.stdout + retired.stderr
    assert (fixture[3] / f"retired-{TARGET}.txt").is_file()
    assert_rows_kept(retired, third, third_before, handed_to_another(THIRD))
    assert succ.read_bytes() == moved
    assert pred.read_bytes() == pred_before


def test_retire_of_a_never_armed_seat_by_a_third_seat_leaves_its_rows(fixture):
    # The never-armed route offers the rows from its own call site.
    launch_rows(fixture, ack=True)
    tmp_path, _, root, watch, _, cmux, _, env = fixture
    gone_ps = tmp_path / "never-armed-gone-ps"
    gone_ps.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n")
    gone_ps.chmod(0o755)
    env["LAUNCH_SEAT_PS"] = str(gone_ps)
    # The workspace list no longer names the predecessor's workspace.
    listing = cmux.read_text()
    assert listing.count("workspace:501 worker-5\\n") == 1, listing
    cmux.write_text(listing.replace("workspace:501 worker-5\\n", ""))
    pred = private_registry(watch, predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    third = private_registry(root / f"watch-{THIRD}")
    third_before = third.read_bytes()
    retired = run_retire_as(fixture, THIRD, third)
    assert retired.returncode == 0, retired.stdout + retired.stderr
    assert retired.stdout.splitlines()[0] == f"retired {TARGET} watcher=never-armed", retired.stdout
    assert_rows_kept(retired, third, third_before, handed_to_another(THIRD))
    assert pred.read_bytes() == pred_before


def test_retire_by_the_recorded_successor_still_takes_the_rows(fixture):
    retirement_rows(fixture, existing_ack=SUCCESSOR)
    os.utime(fixture[4], (1, 1))
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    succ = private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    retired = run_retire_as(fixture, SUCCESSOR, succ)
    assert retired.returncode == 0, retired.stdout + retired.stderr
    assert_row_moved(fixture, retired, succ, pred, pred_before)
    assert "warning: cleanup rows not transferred" not in retired.stderr, retired.stderr


def no_ack_retirement(fixture):
    """A predecessor with no recorded handoff, retired on its done.txt (a
    later launch row follows it)."""
    retirement_rows(fixture)
    os.utime(fixture[4], (1, 1))
    (fixture[3] / "done.txt").write_text("DONE\n")


def test_retire_with_no_recorded_handoff_still_hands_the_caller_the_rows(fixture):
    no_ack_retirement(fixture)
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    third = private_registry(fixture[2] / f"watch-{THIRD}")
    retired = run_retire_as(fixture, THIRD, third)
    assert retired.returncode == 0, retired.stdout + retired.stderr
    assert f"cleanup_transfer: 1 rows from {TARGET} to {THIRD}" in retired.stdout.splitlines(), (
        retired.stdout + retired.stderr
    )
    assert [item[3] for item in successor_rows(third)] == [THIRD]
    assert pred.read_bytes() == pred_before


def test_retire_reads_a_handoff_recorded_while_it_runs(fixture):
    # No ack row when retire starts; the successor's acknowledgement lands
    # while the workspace closes. The rows are offered against the lifecycle
    # as it stands then, so the third seat takes nothing.
    no_ack_retirement(fixture)
    private_registry(fixture[3], predecessor_rows(fixture))
    third = private_registry(fixture[2] / f"watch-{THIRD}")
    third_before = third.read_bytes()
    act_at_close(fixture, [f"lifecycle.open('a').write({RECORDED_ACK!r})"])
    retired = run_retire_as(fixture, THIRD, third)
    assert retired.returncode == 0, retired.stdout + retired.stderr
    assert (fixture[3] / f"retired-{TARGET}.txt").is_file()
    assert_rows_kept(retired, third, third_before, handed_to_another(THIRD))


def replace_recorded_ack(new):
    return [
        "text = lifecycle.read_text()",
        f"assert text.count({RECORDED_ACK!r}) == 1, text",
        f"lifecycle.write_text(text.replace({RECORDED_ACK!r}, {new!r}))",
    ]


SYMLINK_LIFECYCLE = [
    "copy = lifecycle.with_name('lifecycle-copy.tsv')",
    "copy.write_text(lifecycle.read_text())",
    "lifecycle.unlink()",
    "lifecycle.symlink_to(copy)",
]


def outside_form(root):
    return (f"an acknowledgement for {TARGET} in {root}/seat-lifecycle.tsv is outside "
            "the form acknowledge writes")


@pytest.mark.parametrize(
    "action, reason",
    [
        ([f"lifecycle.open('a').write({RECORDED_ACK!r})"],
         lambda root: f"more than one acknowledgement is recorded for {TARGET} in "
                      f"{root}/seat-lifecycle.tsv"),
        (replace_recorded_ack(ack_line(ACK_HEAD + [SUCCESSOR, "-", "-", "-"])), outside_form),
        (replace_recorded_ack(ack_line(ACK_HEAD + [SUCCESSOR, "-"])), outside_form),
        (replace_recorded_ack(ack_line(["2026-01-01 00:00:00", "ack", TARGET] + ["-"] * 7
                                       + [SUCCESSOR, "-", "-"])), outside_form),
        (replace_recorded_ack(ack_line(ACK_HEAD[:3] + ["x"] + ["-"] * 6
                                       + [SUCCESSOR, "-", "-"])), outside_form),
        (replace_recorded_ack(ack_line(ACK_HEAD + [SUCCESSOR, "1", "-"])), outside_form),
        (replace_recorded_ack(ack_line(ACK_HEAD + [SUCCESSOR, "-", "1"])), outside_form),
        (replace_recorded_ack(ack_line(ACK_HEAD + ["-", "-", "-"])), outside_form),
        (SYMLINK_LIFECYCLE,
         lambda root: f"the handoff record {root}/seat-lifecycle.tsv could not be read"),
    ],
    ids=["second-ack", "extra-field", "missing-field", "stamp", "field-4-not-dash",
         "field-12-not-dash", "field-13-not-dash", "no-successor", "symlinked-lifecycle"],
)
def test_retire_keeps_the_rows_when_the_handoff_record_is_not_clear(fixture, action, reason):
    # The caller is the recorded successor, which would take the rows; a
    # lifecycle that turns ambiguous, unexpected or unreadable by the time
    # the rows are offered keeps them where they are, and retirement stands.
    retirement_rows(fixture, existing_ack=SUCCESSOR)
    os.utime(fixture[4], (1, 1))
    pred = private_registry(fixture[3], predecessor_rows(fixture))
    pred_before = pred.read_bytes()
    succ = private_registry(fixture[2] / f"watch-{SUCCESSOR}")
    succ_before = succ.read_bytes()
    act_at_close(fixture, action)
    retired = run_retire_as(fixture, SUCCESSOR, succ)
    assert retired.returncode == 0, retired.stdout + retired.stderr
    assert (fixture[3] / f"retired-{TARGET}.txt").is_file()
    assert_rows_kept(retired, succ, succ_before, reason(fixture[2]))
    assert pred.read_bytes() == pred_before
