"""Private dispatcher consumers of the locked spawn-ledger append."""
from pathlib import Path
import fcntl
import os
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "lanes" / "spawn_ledger.py"


@pytest.fixture(autouse=True)
def _no_ambient_session_id(monkeypatch):
    """The parent-session field reads these; keep the runner's own out of it."""
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


@pytest.mark.parametrize("script_name", ["roll-queue.sh", "roll-post-fix.sh"])
def test_shell_spawn_append_waits_for_rewrite_lock(tmp_path, script_name):
    script_root = Path(os.environ.get("SPAWN_LEDGER_TEST_SCRIPT_ROOT", ROOT))
    source = (script_root / "scripts" / script_name).read_text(encoding="utf-8")
    commands = [
        line.strip() for line in source.splitlines()
        if 'python3 -I "$SPAWN_LEDGER" --scratch' in line
        and '--spawn-line "$spawn_line"' in line
    ]
    assert len(commands) == 1, f"{script_name} must use the locked spawn append"
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    ledger = scratch / "spawns.tsv"
    ledger.write_text("old\n", encoding="utf-8")
    row = "2026-09-29T10:00:00Z\tnew\tm\tkind=x\t-"
    env = os.environ.copy()
    env.update(SPAWN_LEDGER=str(SCRIPT), SCRATCH=str(scratch), scratch=str(scratch), spawn_line=row)

    with ledger.open("r+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        process = subprocess.Popen(
            ["bash", "-c", commands[0]], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=0.3)
            handle.seek(0)
            handle.truncate()
            handle.write(b"rewritten\n")
            handle.flush()
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
        _, stderr = process.communicate(timeout=3)
    assert process.returncode == 0, stderr
    assert ledger.read_text(encoding="utf-8") == f"rewritten\n{row}\tparent=unknown\n", (
        "the append must survive the rewrite on the same ledger inode"
    )
