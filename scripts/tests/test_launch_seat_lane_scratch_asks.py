from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import pytest


ROOT = Path(__file__).resolve().parents[2]
LAUNCH = Path(os.environ.get("LAUNCH_SEAT_TEST_SCRIPT", ROOT / "scripts" / "launch-seat.sh"))
SESSION_ID = "12345678-1234-4abc-8def-123456789abc"


@pytest.fixture
def watcher(tmp_path: Path):
    wave = tmp_path / "wave"
    watch = wave / "watch-worker"
    lane = wave / "lanes-r"
    cwd = tmp_path / "cwd"
    watch.mkdir(parents=True)
    lane.mkdir()
    cwd.mkdir()
    # The watcher reads the root's two launch ledgers; empty ones are a
    # complete lineage with no launches. Without them it cannot place the
    # lineage, so it holds its idle check and pings that once, apart from the
    # lane-ask pings these tests count.
    for name in ("seat-lifecycle.tsv", "launch-ledger.tsv"):
        (wave / name).write_text("", encoding="utf-8")
    shutil.copy2(ROOT / "scripts" / "wait-reply.py", watch / "wait-reply.py")

    transcript = tmp_path / f"{SESSION_ID}.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "usage": {"input_tokens": 1000},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    cmux = tmp_path / "cmux"
    cmux.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "if sys.argv[1:3] == ['workspace', 'list']:\n"
        "    print('workspace:42 worker')\n"
        "else:\n"
        "    print('Working')\n",
        encoding="utf-8",
    )
    cmux.chmod(0o755)

    notifications = tmp_path / "notifications"
    notifier = tmp_path / "notify"
    notifier.write_text(
        f"#!{sys.executable}\n"
        "import hashlib, json, os, sys, time\n"
        "from pathlib import Path\n"
        "text = sys.stdin.read()\n"
        "time.sleep(0.2)\n"
        "state_path = Path(os.environ['LANE_ASK_STATE'])\n"
        "claimed = False\n"
        "if state_path.exists():\n"
        "    state = json.loads(state_path.read_text(encoding='utf-8'))\n"
        "    digest = hashlib.sha256(text.encode()).hexdigest()\n"
        "    claimed = any(digest in entry['sha256'] for entry in state['asks'].values())\n"
        "with Path(os.environ['NOTIFICATION_LOG']).open('a', encoding='utf-8') as stream:\n"
        "    stream.write(sys.argv[1] + '\\t' + str(claimed) + '\\n')\n",
        encoding="utf-8",
    )
    notifier.chmod(0o755)

    env = os.environ.copy()
    env.update(
        {
            "CLAUDE_TRANSCRIPT_PATH": str(transcript),
            "LAUNCH_SEAT_NEEDS_ANDREW": str(notifier),
            "NOTIFICATION_LOG": str(notifications),
            "LANE_ASK_STATE": str(wave / ".lane-scratch-asks.json"),
            "NOTIFY_OWNER_DRY_RUN": "1",
            "DISCORD_NOTIFY_DRY_RUN": "1",
            "HARNESS_ROOT": "/nonexistent/foundry",
        }
    )

    def run(
        *,
        ready: bool = False,
        watch_scratch: Path = watch,
        label: str = "worker",
        workspace: str = "workspace:42",
        wait_for_stdout: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        watch_scratch.mkdir(parents=True, exist_ok=True)
        helper = watch_scratch / "wait-reply.py"
        if not helper.exists():
            shutil.copy2(ROOT / "scripts" / "wait-reply.py", helper)
        ready_path = watch_scratch / "watcher.ready"
        argv = [
            str(LAUNCH),
            "watch",
            "--scratch",
            str(watch_scratch),
            "--lifecycle-scratch",
            str(wave),
            "--cwd",
            str(cwd),
            "--session-id",
            SESSION_ID,
            "--label",
            label,
            "--workspace",
            workspace,
            "--timeout-min",
            "1",
            "--poll-interval",
            "1",
            "--cmux",
            str(cmux),
        ]
        done_writer = None
        if ready:
            argv.extend(["--ready-file", str(ready_path)])

            stdout_path = watch_scratch / "watcher.test.stdout"
            stderr_path = watch_scratch / "watcher.test.stderr"
            stdout_path.write_text("", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")

            def write_done_after_ready() -> None:
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and not ready_path.exists():
                    time.sleep(0.01)
                while time.monotonic() < deadline:
                    output = stdout_path.read_text(encoding="utf-8")
                    if wait_for_stdout is None or wait_for_stdout in output:
                        break
                    time.sleep(0.01)
                (watch_scratch / "done.txt").write_text(
                    "DONE fixture complete\n", encoding="utf-8"
                )

            done_writer = threading.Thread(target=write_done_after_ready)
            done_writer.start()
            with (
                stdout_path.open("w", encoding="utf-8") as stdout,
                stderr_path.open("w", encoding="utf-8") as stderr,
            ):
                completed = subprocess.run(
                    argv,
                    env=env,
                    text=True,
                    stdout=stdout,
                    stderr=stderr,
                    timeout=25,
                    check=False,
                )
            result = subprocess.CompletedProcess(
                completed.args,
                completed.returncode,
                stdout_path.read_text(encoding="utf-8"),
                stderr_path.read_text(encoding="utf-8"),
            )
        else:
            (watch_scratch / "done.txt").write_text(
                "DONE fixture complete\n", encoding="utf-8"
            )
            result = subprocess.run(
                argv,
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
        if done_writer is not None:
            done_writer.join(timeout=10)
        (watch_scratch / "done.txt").unlink(missing_ok=True)
        return result

    def notification_count() -> int:
        if not notifications.exists():
            return 0
        return len(notifications.read_text(encoding="utf-8").splitlines())

    def notification_claims() -> list[str]:
        if not notifications.exists():
            return []
        return [
            line.rsplit("\t", 1)[-1]
            for line in notifications.read_text(encoding="utf-8").splitlines()
        ]

    return wave, watch, lane, run, notification_count, notification_claims


def test_lane_ask_is_surfaced_once(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    (lane / "ask-1.md").write_text("need a decision\n", encoding="utf-8")

    result = run()

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("lanes-r/ask-1.md: need a decision") == 1, (
        "lane ask was not surfaced exactly once"
    )
    assert notification_count() == 1, "lane ask did not produce exactly one ping"


def test_wave_root_ask_is_surfaced(watcher) -> None:
    wave, _, _, run, notification_count, _ = watcher
    (wave / "ask-1.md").write_text("root question\n", encoding="utf-8")

    result = run()

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("ask-1.md: root question") == 1, (
        "wave-root ask was not surfaced exactly once"
    )
    assert notification_count() == 1, "wave-root ask did not produce exactly one ping"


def test_lane_reply_is_read_beside_ask(watcher) -> None:
    _, watch, lane, run, _, _ = watcher
    (lane / "ask-1.md").write_text("choose one\n", encoding="utf-8")
    first = run()
    (lane / "reply-1.md").write_text("lane answer\n", encoding="utf-8")
    (watch / "reply-1.md").write_text("wrong answer\n", encoding="utf-8")

    result = run()
    restarted = run()

    assert first.returncode == result.returncode == restarted.returncode == 0
    assert "lanes-r/reply-1.md: lane answer" in result.stdout, (
        "watcher did not read the sibling lane reply"
    )
    assert "lanes-r/reply-1.md: lane answer" not in restarted.stdout, (
        "a watcher restart resurfaced the persisted reply identity"
    )
    assert "wrong answer" not in result.stdout, "watcher read the seat watcher reply instead"


def test_reply_present_at_first_scan_surfaces(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    ask_notice = "lanes-r/ask-1.md: ready question"
    reply_notice = "lanes-r/reply-1.md: ready answer"
    (lane / "ask-1.md").write_text("ready question\n", encoding="utf-8")
    (lane / "reply-1.md").write_text("ready answer\n", encoding="utf-8")

    first = run()
    restarted = run()

    assert first.returncode == restarted.returncode == 0
    assert first.stdout.count(ask_notice) == 1, "first-seen ask was not surfaced exactly once"
    assert first.stdout.count(reply_notice) == 1, (
        "reply beside a first-seen ask was not surfaced exactly once"
    )
    assert first.stdout.index(ask_notice) < first.stdout.index(reply_notice), (
        "reply was surfaced before its first-seen ask"
    )
    assert ask_notice not in restarted.stdout
    assert reply_notice not in restarted.stdout
    assert notification_count() == 1, "first-seen ask did not produce exactly one ping"


def test_symlinked_reply_is_ignored(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    target = lane / "answer.md"
    target.write_text("linked answer\n", encoding="utf-8")
    (lane / "ask-1.md").write_text("safe question\n", encoding="utf-8")
    (lane / "reply-1.md").symlink_to(target)

    result = run()

    assert result.returncode == 0, result.stderr
    assert "lanes-r/ask-1.md: safe question" in result.stdout
    assert "linked answer" not in result.stdout, "a symlinked reply was read"
    assert notification_count() == 1, "the regular ask did not produce exactly one ping"


def test_repeated_scan_and_rewrite_do_not_reping(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    ask = lane / "ask-1.md"
    ask.write_text("same question\n", encoding="utf-8")
    first = run()
    ask.write_text("same question\n", encoding="utf-8")

    second = run()

    assert first.returncode == second.returncode == 0
    assert notification_count() == 1, "repeat scans or a rewrite re-pinged the same ask path"
    assert "same question" not in second.stdout, "a rewritten ask was surfaced again"


def test_changed_content_at_same_path_is_a_distinct_ask(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    ask = lane / "ask-1.md"
    ask.write_text("first version\n", encoding="utf-8")
    first = run()
    ask.write_text("second version\n", encoding="utf-8")

    second = run()

    assert first.returncode == second.returncode == 0
    assert "lanes-r/ask-1.md: second version" in second.stdout, (
        "new content identity at the same path was not surfaced"
    )
    assert notification_count() == 2, "distinct content identity did not produce one new ping"


def test_distinct_second_lane_ask_pings_once(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    (lane / "ask-1.md").write_text("first question\n", encoding="utf-8")
    first = run()
    (lane / "ask-2.md").write_text("second question\n", encoding="utf-8")

    second = run()

    assert first.returncode == second.returncode == 0
    assert second.stdout.count("lanes-r/ask-2.md: second question") == 1, (
        "distinct second ask was not surfaced once"
    )
    assert notification_count() == 2, "distinct second ask did not produce one additional ping"


def test_watch_directory_ask_is_not_double_surfaced(watcher) -> None:
    _, watch, _, run, notification_count, _ = watcher
    (watch / "ask-1.md").write_text("seat-owned question\n", encoding="utf-8")

    result = run(ready=True, wait_for_stdout="ask-1.md: seat-owned question")

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("ask-1.md: seat-owned question") == 1, (
        "watch-* ask was double-surfaced by the lane scan"
    )
    assert notification_count() == 0, "lane scan pinged an ask owned by a watch-* directory"


def test_nested_lane_ask_is_ignored(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    nested = lane / "nested"
    nested.mkdir()
    (nested / "ask-1.md").write_text("too deep\n", encoding="utf-8")

    result = run()

    assert result.returncode == 0, result.stderr
    assert "too deep" not in result.stdout, "nested ask escaped the one-directory scan bound"
    assert notification_count() == 0, "nested ask produced a ping"


def test_two_watchers_ping_each_lane_ask_once(watcher) -> None:
    wave, watch, lane, run, notification_count, notification_claims = watcher
    other_watch = wave / "watch-other"
    (lane / "ask-1.md").write_text("sequential question\n", encoding="utf-8")

    sequential = [
        run(),
        run(
            watch_scratch=other_watch,
            label="other",
            workspace="workspace:43",
        ),
    ]
    (lane / "ask-2.md").write_text("concurrent question\n", encoding="utf-8")
    (lane / "ask-3.md").write_text("second concurrent question\n", encoding="utf-8")
    (lane / "ask-4.md").write_text("third concurrent question\n", encoding="utf-8")
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(run)
        second = executor.submit(
            run,
            watch_scratch=other_watch,
            label="other",
            workspace="workspace:43",
        )
        concurrent = [first.result(), second.result()]

    results = [*sequential, *concurrent]
    output = "".join(result.stdout for result in results)
    assert all(result.returncode == 0 for result in results)
    assert output.count("lanes-r/ask-1.md: sequential question") == 1, (
        "sequential watchers surfaced one ask more than once"
    )
    assert output.count("lanes-r/ask-2.md: concurrent question") == 1, (
        "concurrent watchers surfaced one ask more than once"
    )
    assert output.count("lanes-r/ask-3.md: second concurrent question") == 1, (
        "concurrent watchers surfaced a second ask more than once"
    )
    assert output.count("lanes-r/ask-4.md: third concurrent question") == 1, (
        "concurrent watchers surfaced a third ask more than once"
    )
    assert notification_count() == 4, "two watchers pinged a distinct lane ask more than once"
    assert notification_claims() == ["True", "True", "True", "True"], (
        "a lane ask notification ran before its identity was durably claimed"
    )
    assert (wave / ".lane-scratch-asks.json").is_file(), (
        "lane ask ledger was not written at the wave root"
    )
    assert not (watch / ".lane-scratch-asks.json").exists()
    assert not (other_watch / ".lane-scratch-asks.json").exists()


def test_changed_ask_does_not_reuse_stale_reply(watcher) -> None:
    _, _, lane, run, _, _ = watcher
    ask = lane / "ask-1.md"
    reply = lane / "reply-1.md"
    ask.write_text("first question\n", encoding="utf-8")
    first = run()
    reply.write_text("old answer\n", encoding="utf-8")
    old_reply = run()
    ask.write_text("replacement question\n", encoding="utf-8")

    changed_ask = run()
    reply.write_text("new answer\n", encoding="utf-8")
    new_reply = run()

    assert first.returncode == old_reply.returncode == changed_ask.returncode == 0
    assert new_reply.returncode == 0
    assert "lanes-r/reply-1.md: old answer" in old_reply.stdout
    assert "lanes-r/ask-1.md: replacement question" in changed_ask.stdout
    assert "lanes-r/reply-1.md: old answer" not in changed_ask.stdout, (
        "an unchanged reply was reused for a new ask identity"
    )
    assert "lanes-r/reply-1.md: new answer" in new_reply.stdout, (
        "a reply changed after the new ask was not surfaced"
    )


def test_returning_to_seen_content_does_not_reping(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    ask = lane / "ask-1.md"
    ask.write_text("first identity\n", encoding="utf-8")
    first = run()
    ask.write_text("second identity\n", encoding="utf-8")
    second = run()
    ask.write_text("first identity\n", encoding="utf-8")

    repeated = run()

    assert first.returncode == second.returncode == repeated.returncode == 0
    assert "first identity" not in repeated.stdout, "a previously seen identity was surfaced again"
    assert notification_count() == 2, "a previously seen identity produced another ping"


def test_symlinked_lane_directory_is_ignored(watcher) -> None:
    wave, _, _, run, notification_count, _ = watcher
    target = wave.parent / "linked-lane"
    target.mkdir()
    (target / "ask-1.md").write_text("linked directory ask\n", encoding="utf-8")
    (wave / "linked").symlink_to(target, target_is_directory=True)

    result = run()

    assert result.returncode == 0, result.stderr
    assert "linked directory ask" not in result.stdout, "a symlinked directory was scanned"
    assert notification_count() == 0, "a symlinked directory ask produced a ping"


def test_symlinked_ask_is_ignored(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    target = lane / "question.md"
    target.write_text("linked ask\n", encoding="utf-8")
    (lane / "ask-1.md").symlink_to(target)

    result = run()

    assert result.returncode == 0, result.stderr
    assert "linked ask" not in result.stdout, "a symlinked ask was surfaced"
    assert notification_count() == 0, "a symlinked ask produced a ping"


def test_fifo_ask_is_ignored(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    fifo = lane / "ask-1.md"
    os.mkfifo(fifo)

    def write_fifo() -> None:
        try:
            with fifo.open("wb", buffering=0) as stream:
                stream.write(b"fifo ask\n")
        except BrokenPipeError:
            pass

    writer = threading.Thread(target=write_fifo, daemon=True)
    writer.start()
    result = run()
    if writer.is_alive():
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        writer.join(timeout=2)
        os.close(reader)

    assert not writer.is_alive(), "FIFO writer did not exit"
    assert result.returncode == 0, result.stderr
    assert "fifo ask" not in result.stdout, "a FIFO was treated as a regular ask file"
    assert notification_count() == 0, "a FIFO ask produced a ping"


def test_non_numeric_ask_name_is_ignored(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    (lane / "ask-x.md").write_text("non-numeric ask\n", encoding="utf-8")

    result = run()

    assert result.returncode == 0, result.stderr
    assert "non-numeric ask" not in result.stdout, "ask-x.md was accepted"
    assert notification_count() == 0, "ask-x.md produced a ping"


def test_zero_ask_number_is_ignored(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    (lane / "ask-0.md").write_text("zero ask\n", encoding="utf-8")

    result = run()

    assert result.returncode == 0, result.stderr
    assert "zero ask" not in result.stdout, "ask-0.md was accepted"
    assert notification_count() == 0, "ask-0.md produced a ping"


def test_leading_zero_ask_number_is_ignored(watcher) -> None:
    _, _, lane, run, notification_count, _ = watcher
    (lane / "ask-01.md").write_text("leading-zero ask\n", encoding="utf-8")

    result = run()

    assert result.returncode == 0, result.stderr
    assert "leading-zero ask" not in result.stdout, "ask-01.md was accepted"
    assert notification_count() == 0, "ask-01.md produced a ping"


def test_ask_in_another_watch_directory_is_ignored(watcher) -> None:
    wave, _, _, run, notification_count, _ = watcher
    other_watch = wave / "watch-other"
    other_watch.mkdir()
    (other_watch / "ask-1.md").write_text("other watcher ask\n", encoding="utf-8")

    result = run()

    assert result.returncode == 0, result.stderr
    assert "other watcher ask" not in result.stdout, "another watch-* directory was scanned"
    assert notification_count() == 0, "another watch-* directory ask produced a lane ping"
