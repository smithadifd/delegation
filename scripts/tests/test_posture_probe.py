"""Read-only posture probe against fixture settings trees."""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(
    os.environ.get("POSTURE_PROBE_SCRIPT", ROOT / "scripts" / "posture-probe.py")
)
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "posture-probe"
HOME_LIKE = FIXTURES / "home-like"
WORK_LIKE = FIXTURES / "work-like"
ABSENT_MANAGED = FIXTURES / "absent-managed-settings.json"
FIVE_ROOTS = (
    "envelope.writable_roots: the worktree, the git common dir, "
    "the per-cwd transcript dir, the per-session env dir and the scratch"
)

RAILS = (
    "destructive-command-guard.sh",
    "exfil-guard.sh",
    "git-guard.sh",
    "ledger-capture.sh",
    "notify-owner.sh",
    "review-gate.sh",
    "skill-load-guard.sh",
    "verify-gate.sh",
)


def run_probe(
    *args: str,
    script: Path = SCRIPT,
    managed: Path | None = ABSENT_MANAGED,
    envelope: Path | None = None,
) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(script), *args]
    if managed is not None:
        cmd.extend(["--managed", str(managed)])
    if envelope is not None:
        cmd.extend(["--envelope", str(envelope)])
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=False,
    )


def tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix().encode()
        digest.update(rel)
        if path.is_file() and not path.is_symlink():
            digest.update(path.read_bytes())
            digest.update(stat.S_IMODE(path.stat().st_mode).to_bytes(2, "little"))
    return digest.hexdigest()


def test_home_like_prints_sandbox_off_and_wired_rails():
    home = HOME_LIKE / "home"
    project = HOME_LIKE / "project"
    result = run_probe("--home", str(home), "--project", str(project))
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "role: main-thread" in out
    assert "role: downstream-lane" in out
    assert "role: omp-driver" in out
    assert "sandbox.user.enabled: false" in out
    assert "sandbox.enabled.winner: user false" in out
    for name in RAILS:
        assert name in out, name
    assert "rails: " + ", ".join(RAILS) in out
    assert "defaultMode.user: acceptEdits" in out
    assert "omp.rules: not-rendered" in out
    assert "lane.allowUnsandboxedCommands: false" in out
    assert "envelope.mode: workspace-write" in out
    assert FIVE_ROOTS in out


def test_work_like_names_user_as_winning_scope():
    home = WORK_LIKE / "home"
    project = WORK_LIKE / "project"
    result = run_probe("--home", str(home), "--project", str(project))
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "sandbox.user.enabled: false" in out
    assert "sandbox.project.enabled: true" in out
    assert "sandbox.local.enabled: false" in out
    assert "sandbox.enabled.winner: user false" in out
    assert "sandbox.project.allowUnsandboxedCommands: false" in out
    assert "omp.rules: rendered" in out
    assert "harness.md" in out
    assert "harness-work.md" in out
    assert "destructive-command-guard.omp-hook.mjs" in out
    assert "git-guard.omp-hook.mjs" in out


def test_missing_and_unreadable_files(tmp_path: Path):
    missing_home = tmp_path / "missing-home"
    missing_project = tmp_path / "missing-project"
    missing_home.mkdir()
    missing_project.mkdir()
    user_path = missing_home / ".claude" / "settings.json"
    project_path = missing_project / ".claude" / "settings.json"
    local_path = missing_project / ".claude" / "settings.local.json"
    result = run_probe("--home", str(missing_home), "--project", str(missing_project))
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert f"scope user: absent {user_path}" in out
    assert f"scope project: absent {project_path}" in out
    assert f"scope local: absent {local_path}" in out
    assert "sandbox.enabled.winner: (no key)" in out

    blocked_home = tmp_path / "blocked-home"
    blocked_project = tmp_path / "blocked-project"
    user_dir = blocked_home / ".claude"
    user_dir.mkdir(parents=True)
    blocked_file = user_dir / "settings.json"
    blocked_file.write_text('{"sandbox": {"enabled": true}}\n', encoding="utf-8")
    blocked_file.chmod(0)
    try:
        result = run_probe(
            "--home", str(blocked_home), "--project", str(blocked_project)
        )
        assert result.returncode == 0, result.stderr
        assert f"scope user: unreadable {blocked_file}" in result.stdout
        assert "sandbox.user.enabled: true" not in result.stdout
    finally:
        blocked_file.chmod(0o644)


def test_probe_does_not_write():
    before = tree_digest(FIXTURES)
    home = HOME_LIKE / "home"
    project = HOME_LIKE / "project"
    result = run_probe("--home", str(home), "--project", str(project))
    assert result.returncode == 0, result.stderr
    work = run_probe(
        "--home", str(WORK_LIKE / "home"), "--project", str(WORK_LIKE / "project")
    )
    assert work.returncode == 0, work.stderr
    after = tree_digest(FIXTURES)
    assert after == before


def test_managed_true_wins_over_user_false(tmp_path: Path):
    managed = tmp_path / "managed-settings.json"
    managed.write_text('{"sandbox": {"enabled": true}}\n', encoding="utf-8")
    result = run_probe(
        "--home",
        str(WORK_LIKE / "home"),
        "--project",
        str(WORK_LIKE / "project"),
        managed=managed,
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "sandbox.user.enabled: false" in out
    assert "sandbox.managed.enabled: true" in out
    assert "sandbox.enabled.winner: managed true" in out
    assert "sandbox.enabled.winner: user false" not in out


def test_unreadable_higher_scope_fails_closed(tmp_path: Path):
    home = tmp_path / "home"
    project = tmp_path / "project"
    user = home / ".claude" / "settings.json"
    user.parent.mkdir(parents=True)
    user.write_text(
        '{"sandbox": {"enabled": true}, "permissions": {"defaultMode": "acceptEdits"}}\n',
        encoding="utf-8",
    )
    managed = tmp_path / "managed-settings.json"
    managed.write_text("{not json\n", encoding="utf-8")
    result = run_probe(
        "--home", str(home), "--project", str(project), managed=managed
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert f"scope managed: unreadable {managed}" in out
    assert f"sandbox.enabled.winner: unknown (unreadable {managed})" in out
    assert f"defaultMode.winner: unknown (unreadable {managed})" in out
    assert "sandbox.enabled.winner: user true" not in out
    assert "defaultMode.winner: user acceptEdits" not in out


def test_unreadable_managed_hides_lower_scope_rails(tmp_path: Path):
    managed = tmp_path / "managed-settings.json"
    managed.write_text("{not json\n", encoding="utf-8")
    result = run_probe(
        "--home",
        str(HOME_LIKE / "home"),
        "--project",
        str(HOME_LIKE / "project"),
        managed=managed,
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout
    unknown = f"rails: unknown (unreadable {managed})"
    assert "rails: " + ", ".join(RAILS) not in out
    for role in ("main-thread", "downstream-lane", "omp-driver"):
        marker = f"role: {role}"
        assert marker in out
        block = out.split(marker, 1)[1]
        rails_line = next(
            line for line in block.splitlines() if line.startswith("rails: ")
        )
        assert rails_line == unknown


def test_malformed_json_is_unreadable(tmp_path: Path):
    home = tmp_path / "home"
    project = tmp_path / "project"
    user = home / ".claude" / "settings.json"
    user.parent.mkdir(parents=True)
    user.write_text("{not json\n", encoding="utf-8")
    result = run_probe("--home", str(home), "--project", str(project))
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert f"scope user: unreadable {user}" in out
    assert "sandbox.user.enabled" not in out

    array_home = tmp_path / "array-home"
    array_user = array_home / ".claude" / "settings.json"
    array_user.parent.mkdir(parents=True)
    array_user.write_text("[]\n", encoding="utf-8")
    array_result = run_probe(
        "--home", str(array_home), "--project", str(project)
    )
    assert array_result.returncode == 0, array_result.stderr
    assert f"scope user: unreadable {array_user}" in array_result.stdout
    assert "sandbox.user.enabled" not in array_result.stdout


def test_invalid_utf8_is_unreadable(tmp_path: Path):
    home = tmp_path / "home"
    project = tmp_path / "project"
    user = home / ".claude" / "settings.json"
    user.parent.mkdir(parents=True)
    user.write_bytes(b"\xff\xfe not utf-8")
    result = run_probe("--home", str(home), "--project", str(project))
    assert result.returncode == 0, result.stderr
    assert f"scope user: unreadable {user}" in result.stdout
    assert "sandbox.user.enabled" not in result.stdout


def test_envelope_uses_active_sandbox_roots_assignment(tmp_path: Path):
    src = SCRIPT.parent / "lib" / "sandbox-envelope.sh"
    dst = tmp_path / "sandbox-envelope.sh"
    dst.write_bytes(src.read_bytes())
    result = run_probe(
        "--home",
        str(HOME_LIKE / "home"),
        "--project",
        str(HOME_LIKE / "project"),
        envelope=dst,
    )
    assert result.returncode == 0, result.stderr
    assert FIVE_ROOTS in result.stdout
