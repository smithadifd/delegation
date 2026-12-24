"""CLI tests for review_split.py — the PR-comment shared/unique split.

Seam: the script is the Interface. Tests invoke it as a subprocess against
redacted #295-shaped verdict fixtures (never the live scratch files) and
assert on stdout, stderr, and exit codes.

Four required paths:
  1. #295-shaped pair: both reviewers raised the exec-sleep gap (one with
     backticks, one without) → the bullet lands under `shared:`.
  2. Completely disjoint findings → `shared: none`, all under unique.
  3. 0-byte file → exit 2.
  4. Missing FINDINGS header → exit 2.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "skills" / "orchestrate" / "review_split.py"
FIXTURES = REPO / "tests" / "fixtures" / "review_split"


def _run(*paths: Path | str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *[str(p) for p in paths]],
        capture_output=True,
        text=True,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )


def _section(stdout: str, title: str) -> str:
    """Body under `title` up to the next `unique to` / `shared:` heading."""
    lines = stdout.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line == title:
            start = i + 1
            break
    assert start is not None, f"{title!r} missing in:\n{stdout}"
    body = []
    for line in lines[start:]:
        if line == "shared:" or line.startswith("unique to "):
            break
        body.append(line)
    return "\n".join(body)


def test_295_exec_sleep_gap_is_shared():
    """#295: both reviewers raised exec-sleep (backticks vs none) → shared."""
    sonnet = FIXTURES / "295-sonnet.txt"
    codex = FIXTURES / "295-codex.txt"
    proc = _run(sonnet, codex)
    assert proc.returncode == 0, proc.stderr
    shared = _section(proc.stdout, "shared:")
    unique_a = _section(proc.stdout, f"unique to {sonnet.name}:")
    unique_b = _section(proc.stdout, f"unique to {codex.name}:")
    assert "exec-sleep" in shared
    assert unique_a == "none"
    assert unique_b == "none"
    # Verbatim is file A's wording (the backticked headless-Sonnet bullet).
    assert "`test-pool-gate.sh`" in shared
    assert proc.stdout.startswith("shared:\n- ")


def test_disjoint_findings_are_all_unique():
    a = FIXTURES / "disjoint-a.txt"
    b = FIXTURES / "disjoint-b.txt"
    proc = _run(a, b)
    assert proc.returncode == 0, proc.stderr
    assert _section(proc.stdout, "shared:") == "none"
    unique_a = _section(proc.stdout, f"unique to {a.name}:")
    unique_b = _section(proc.stdout, f"unique to {b.name}:")
    assert "double-counted" in unique_a
    assert "prompt-content-sensitive" in unique_a
    assert "pgrep" in unique_b
    assert "double-counted" not in unique_b
    assert "pgrep" not in unique_a


def test_zero_byte_file_exits_2(tmp_path):
    empty = FIXTURES / "empty.txt"
    assert empty.stat().st_size == 0
    partner = FIXTURES / "295-sonnet.txt"
    proc = _run(empty, partner)
    assert proc.returncode == 2
    assert "empty file" in proc.stderr
    # Either argument being 0 bytes is enough.
    proc = _run(partner, empty)
    assert proc.returncode == 2
    assert "empty file" in proc.stderr
    # A tmp 0-byte file (not the fixture) hits the same path.
    scratch = tmp_path / "zero.txt"
    scratch.write_bytes(b"")
    proc = _run(scratch, partner)
    assert proc.returncode == 2


def test_undecodable_verdict_uses_cannot_read_refusal(tmp_path):
    bad = tmp_path / "bad.txt"
    bad.write_bytes(b"FINDINGS:\n- \xff\n")
    partner = FIXTURES / "295-sonnet.txt"
    for paths in ((bad, partner), (partner, bad)):
        proc = _run(*paths)
        assert proc.returncode == 2, proc.stderr
        assert proc.stderr.startswith(f"review_split: cannot read {bad}: ")
        assert "UnicodeDecodeError" not in proc.stderr
        assert proc.stdout == ""


def test_missing_findings_header_exits_2():
    missing = FIXTURES / "missing-findings.txt"
    partner = FIXTURES / "295-sonnet.txt"
    proc = _run(missing, partner)
    assert proc.returncode == 2
    assert "no FINDINGS section" in proc.stderr
    proc = _run(partner, missing)
    assert proc.returncode == 2
    assert "no FINDINGS section" in proc.stderr


def test_clean_reviews_with_none_sentinel_produce_empty_split(tmp_path):
    f1 = tmp_path / "rev1.txt"
    f2 = tmp_path / "rev2.txt"
    f1.write_text("FINDINGS:\n- none\n\nVERDICT: APPROVE\n")
    f2.write_text("FINDINGS:\n- none\n\nVERDICT: APPROVE\n")
    proc = _run(f1, f2)
    assert proc.returncode == 0
    assert "shared:\nnone" in proc.stdout
    assert "unique to rev1.txt:\nnone" in proc.stdout
    assert "unique to rev2.txt:\nnone" in proc.stdout


def test_mixed_findings_with_none_sentinel_preserves_real_findings(tmp_path):
    f1 = tmp_path / "rev1.txt"
    f2 = tmp_path / "rev2.txt"
    f1.write_text("FINDINGS:\n- real bug in code\n- none\n\nVERDICT: APPROVE_WITH_FINDINGS\n")
    f2.write_text("FINDINGS:\n- none\n\nVERDICT: APPROVE\n")
    proc = _run(f1, f2)
    assert proc.returncode == 0
    assert "real bug in code" in proc.stdout
