from __future__ import annotations

import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
LAUNCH = ROOT / "scripts" / "launch-seat.sh"


def test_claude_argv_and_readiness_pattern_are_byte_exact(tmp_path: Path) -> None:
    cwd = tmp_path / "cwd"
    home = tmp_path / "home"
    brief = tmp_path / "brief.md"
    cwd.mkdir()
    home.mkdir()
    brief.write_text("fixture input\n", encoding="utf-8")
    env = os.environ.copy()
    env.update(HOME=str(home), LAUNCH_SEAT_SOT_REPOS="fixture-never-shared")

    result = subprocess.run(
        [
            str(LAUNCH),
            "launch",
            "--kind",
            "MERGE",
            "--harness",
            "claude",
            "--model",
            "claude-opus-5",
            "--effort",
            "medium",
            "--cwd",
            str(cwd),
            "--brief",
            str(brief),
            "--scratch",
            str(tmp_path / "scratch"),
            "--name",
            "claude-spec",
            "--dry-run",
            "--no-census",
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        timeout=15,
        check=True,
    )

    observed = "\n".join(
        line
        for line in result.stdout.splitlines()
        if line.startswith(("claude ", "DRY-RUN pgrep "))
    )
    expected = (
        "claude --model claude-opus-5 --name claude-spec --effort medium\n"
        r"DRY-RUN pgrep -f -- \^\(\[\^\[:space:\]\]\*/\)\?claude"
        r"\(\[\[:space:\]\]+\[\^\[:space:\]\]+\)\*"
        r"\[\[:space:\]\]+--model\[\[:space:\]\]+claude-opus-5"
        r"\(\[\[:space:\]\]+\[\^\[:space:\]\]+\)\*\$"
    )
    assert observed == expected
