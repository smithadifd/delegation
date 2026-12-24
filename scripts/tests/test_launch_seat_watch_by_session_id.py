"""A manual `watch` without --cwd finds the transcript by its session id."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import time

import pytest


ROOT = Path(__file__).resolve().parents[2]
LAUNCH = Path(os.environ.get("LAUNCH_SEAT_TEST_SCRIPT", ROOT / "scripts" / "launch-seat.sh"))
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
