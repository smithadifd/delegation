"""CLI tests for sot_checkpoint.py against real local git repos.

Seams (the module shells out to real `git`; there is no adapter to fake --
the Interface under test IS the git push behaviour, so these tests exercise
it against a real bare repo standing in for the disposable remote, exactly
as the brief's fixture describes):

1. Two worked-row checkpoints land on the disposable wip/roll-<session>
   branch in order, and the remote's main branch never moves.
2. A push that cannot land (remote path does not exist) prints the FAILED
   line, exits non-zero, and never prints "pushed".
3. --dry-run reports the sha/destination without invoking a push at all
   (the remote gains no new ref).
4. A named `origin` remote invoked from a cwd outside the SoT repo behaves
   identically to a path remote invoked from inside it -- every git call
   the helper makes must run under `-C <sot-repo>`, not the caller's cwd.
5. The lease survives a disposable branch that already exists on the
   remote from an out-of-band write the SoT repo never fetched (round-2
   D2 pin: a bare `--force-with-lease` with no tracking ref would reject
   this with "stale info").
6. `--session` values that would corrupt the destination ref (`../main`,
   an embedded space, empty) are refused before any git call runs.

Required paths: success (repeated, both remote-addressing forms), failure,
dry-run, out-of-band-preexisting branch, and refused session ids. Every
case is checked for the exact one-line-output contract and for main (or
the remote's whole ref list) staying byte-identical.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "sot_checkpoint.py",
)

# A realistic generic session id, not an internal row/queue id.
SESSION = "session-20260101-abcd"


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )


def _init_sot_repo(path: Path) -> None:
    path.mkdir(parents=True)
    _git(["init", "-q", "-b", "main"], path)
    _git(["config", "user.email", "test@example.com"], path)
    _git(["config", "user.name", "Test"], path)
    (path / "wave-current.md").write_text("# wave\n", encoding="utf-8")
    _git(["add", "wave-current.md"], path)
    _git(["commit", "-q", "-m", "seed"], path)


def _init_bare_remote(path: Path) -> None:
    path.mkdir(parents=True)
    _git(["init", "-q", "--bare", "-b", "main"], path)


def _run_checkpoint(
    args: list[str], cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, SCRIPT, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
    )


def _remote_rev(remote: Path, ref: str) -> str | None:
    proc = subprocess.run(
        ["git", "--git-dir", str(remote), "rev-parse", ref],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _remote_ref_list(remote: Path) -> str:
    proc = subprocess.run(
        ["git", "ls-remote", str(remote)],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


def _main_ref_bytes(remote: Path) -> bytes:
    return subprocess.run(
        ["git", "--git-dir", str(remote), "show-ref", "--hash", "refs/heads/main"],
        capture_output=True,
        check=True,
    ).stdout


def test_checkpoint_matrix(tmp_path):
    remote = tmp_path / "remote.git"
    seed = tmp_path / "seed"
    clone = tmp_path / "clone"
    _init_bare_remote(remote)
    _init_sot_repo(seed)
    _git(["push", "-q", str(remote), "main"], seed)
    _git(["clone", "-q", str(remote), str(clone)], tmp_path)
    _git(["config", "user.email", "test@example.com"], clone)
    _git(["config", "user.name", "Test"], clone)
    main_before = _main_ref_bytes(remote)
    checkpoint_ref = f"refs/heads/wip/roll-{SESSION}"
    args = ["--sot-repo", str(clone), "--session", SESSION]

    (clone / "wave-current.md").write_text("# wave\nfirst\n", encoding="utf-8")
    _git(["commit", "-aq", "-m", "first checkpoint"], clone)
    first = _git(["rev-parse", "HEAD"], clone).stdout.strip()
    fresh = _run_checkpoint(args)
    assert fresh.returncode == 0, fresh.stdout
    assert fresh.stdout == f"sot-checkpoint: pushed {first} -> origin/wip/roll-{SESSION}\n"
    assert _remote_rev(remote, checkpoint_ref) == first
    assert _main_ref_bytes(remote) == main_before

    repeated = _run_checkpoint(args)
    assert repeated.returncode == 0, repeated.stdout
    assert repeated.stdout == fresh.stdout
    assert _remote_rev(remote, checkpoint_ref) == first
    assert _main_ref_bytes(remote) == main_before

    # A sibling commit requires the disposable ref to move sideways.
    _git(["switch", "-q", "-c", "alternate", "main"], clone)
    (clone / "other.md").write_text("other\n", encoding="utf-8")
    _git(["add", "other.md"], clone)
    _git(["commit", "-q", "-m", "alternate"], clone)
    second = _git(["rev-parse", "HEAD"], clone).stdout.strip()
    assert second != first
    updated = _run_checkpoint(args)
    assert updated.returncode == 0, updated.stdout
    assert updated.stdout == f"sot-checkpoint: pushed {second} -> origin/wip/roll-{SESSION}\n"
    assert _remote_rev(remote, checkpoint_ref) == second
    assert _main_ref_bytes(remote) == main_before

    refs_before_failure = _remote_ref_list(remote)
    invalid = _run_checkpoint(["--sot-repo", str(clone), "--session", "bad/session"])
    assert invalid.returncode == 2
    assert invalid.stdout.startswith("sot-checkpoint: FAILED (")
    assert invalid.stdout.endswith(") -- NOT durable\n")
    assert _remote_ref_list(remote) == refs_before_failure
    assert _main_ref_bytes(remote) == main_before

    unreachable = _run_checkpoint([*args, "--remote", str(tmp_path / "missing.git")])
    assert unreachable.returncode != 0
    assert unreachable.stdout.startswith("sot-checkpoint: FAILED (")
    assert unreachable.stdout.endswith(") -- NOT durable\n")
    assert _remote_ref_list(remote) == refs_before_failure
    assert _main_ref_bytes(remote) == main_before


def test_two_checkpoints_land_on_disposable_branch_main_untouched(tmp_path):
    sot = tmp_path / "sot"
    remote = tmp_path / "remote.git"
    _init_sot_repo(sot)
    _init_bare_remote(remote)
    # main exists on the remote too, from an out-of-band push -- the
    # checkpoint helper must never move it.
    _git(["push", str(remote), "main"], sot)
    main_before = _remote_rev(remote, "refs/heads/main")

    sha1 = _git(["rev-parse", "HEAD"], sot).stdout.strip()
    proc1 = _run_checkpoint(
        ["--sot-repo", str(sot), "--session", SESSION, "--remote", str(remote)]
    )
    assert proc1.returncode == 0, proc1.stderr
    assert proc1.stdout.strip() == (
        f"sot-checkpoint: pushed {sha1} -> {remote}/wip/roll-{SESSION}"
    )
    assert _remote_rev(remote, f"refs/heads/wip/roll-{SESSION}") == sha1
    assert _remote_rev(remote, "refs/heads/main") == main_before

    # A second worked row's write-back commit, checkpointed again.
    (sot / "wave-current.md").write_text("# wave\nrow 2\n", encoding="utf-8")
    _git(["commit", "-aq", "-m", "row 2 write-back"], sot)
    sha2 = _git(["rev-parse", "HEAD"], sot).stdout.strip()
    assert sha2 != sha1

    proc2 = _run_checkpoint(
        ["--sot-repo", str(sot), "--session", SESSION, "--remote", str(remote)]
    )
    assert proc2.returncode == 0, proc2.stderr
    assert proc2.stdout.strip() == (
        f"sot-checkpoint: pushed {sha2} -> {remote}/wip/roll-{SESSION}"
    )
    assert _remote_rev(remote, f"refs/heads/wip/roll-{SESSION}") == sha2
    assert _remote_rev(remote, "refs/heads/main") == main_before


def test_push_failure_prints_failed_line_and_never_pushed(tmp_path):
    sot = tmp_path / "sot"
    _init_sot_repo(sot)
    missing_remote = tmp_path / "does-not-exist.git"

    proc = _run_checkpoint(
        [
            "--sot-repo",
            str(sot),
            "--session",
            SESSION,
            "--remote",
            str(missing_remote),
        ]
    )
    assert proc.returncode != 0
    line = proc.stdout.strip()
    assert line.startswith("sot-checkpoint: FAILED (")
    assert line.endswith(") -- NOT durable")
    assert "pushed" not in proc.stdout
    assert "pushed" not in proc.stderr


def test_dry_run_reports_without_pushing(tmp_path):
    sot = tmp_path / "sot"
    remote = tmp_path / "remote.git"
    _init_sot_repo(sot)
    _init_bare_remote(remote)

    sha = _git(["rev-parse", "HEAD"], sot).stdout.strip()
    proc = _run_checkpoint(
        [
            "--sot-repo",
            str(sot),
            "--session",
            SESSION,
            "--remote",
            str(remote),
            "--dry-run",
        ]
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        f"sot-checkpoint: DRY-RUN would push {sha} -> {remote}/wip/roll-{SESSION}"
    )
    assert "pushed" not in proc.stdout
    assert _remote_rev(remote, f"refs/heads/wip/roll-{SESSION}") is None


def test_named_origin_remote_from_outside_sot_cwd(tmp_path):
    # Round-2 finding 1: a bug where `ls-remote` ran under the caller's cwd
    # instead of `-C <sot-repo>`. With a *named* remote (the documented
    # default, `origin`) and a cwd that is not the SoT worktree, that
    # resolves the wrong remote (or none at all) -- reproduce exactly that
    # shape: `--remote origin`, invoked from a cwd outside the SoT repo.
    sot = tmp_path / "sot"
    remote = tmp_path / "remote.git"
    outside = tmp_path / "outside"
    outside.mkdir()
    _init_sot_repo(sot)
    _init_bare_remote(remote)
    _git(["remote", "add", "origin", str(remote)], sot)
    _git(["push", "-q", "origin", "main"], sot)
    main_before = _remote_rev(remote, "refs/heads/main")

    sha1 = _git(["rev-parse", "HEAD"], sot).stdout.strip()
    proc1 = _run_checkpoint(
        ["--sot-repo", str(sot), "--session", SESSION, "--remote", "origin"],
        cwd=outside,
    )
    assert proc1.returncode == 0, proc1.stderr
    assert proc1.stdout.strip() == (
        f"sot-checkpoint: pushed {sha1} -> origin/wip/roll-{SESSION}"
    )
    assert _remote_rev(remote, f"refs/heads/wip/roll-{SESSION}") == sha1
    assert _remote_rev(remote, "refs/heads/main") == main_before

    # A second worked row's write-back commit, checkpointed again -- still
    # from outside the SoT repo, still by the named remote.
    (sot / "wave-current.md").write_text("# wave\nrow 2\n", encoding="utf-8")
    _git(["commit", "-aq", "-m", "row 2 write-back"], sot)
    sha2 = _git(["rev-parse", "HEAD"], sot).stdout.strip()
    assert sha2 != sha1

    proc2 = _run_checkpoint(
        ["--sot-repo", str(sot), "--session", SESSION, "--remote", "origin"],
        cwd=outside,
    )
    assert proc2.returncode == 0, proc2.stderr
    assert proc2.stdout.strip() == (
        f"sot-checkpoint: pushed {sha2} -> origin/wip/roll-{SESSION}"
    )
    assert _remote_rev(remote, f"refs/heads/wip/roll-{SESSION}") == sha2
    assert _remote_rev(remote, "refs/heads/main") == main_before


def test_lease_succeeds_when_disposable_branch_preexists_out_of_band(tmp_path):
    # Round-2 finding 3, D2 pin: an out-of-band writer (a second clone) has
    # already pushed to wip/roll-<session> before this checkpoint ever
    # runs, so the SoT repo under test has never fetched that branch and
    # holds no local remote-tracking ref for it. A bare `--force-with-lease`
    # would read that as "stale info" and refuse; reading the expected
    # value with `ls-remote` first must let this succeed.
    sot = tmp_path / "sot"
    remote = tmp_path / "remote.git"
    other_clone = tmp_path / "other-clone"
    _init_sot_repo(sot)
    _init_bare_remote(remote)

    _git(["clone", "-q", str(remote), str(other_clone)], tmp_path)
    _git(["config", "user.email", "other@example.com"], other_clone)
    _git(["config", "user.name", "Other"], other_clone)
    (other_clone / "other.md").write_text("other\n", encoding="utf-8")
    _git(["add", "other.md"], other_clone)
    _git(["commit", "-q", "-m", "out of band"], other_clone)
    out_of_band_sha = _git(["rev-parse", "HEAD"], other_clone).stdout.strip()
    _git(
        ["push", "-q", "origin", f"HEAD:refs/heads/wip/roll-{SESSION}"],
        other_clone,
    )
    assert _remote_rev(remote, f"refs/heads/wip/roll-{SESSION}") == out_of_band_sha

    sha = _git(["rev-parse", "HEAD"], sot).stdout.strip()
    assert sha != out_of_band_sha

    proc = _run_checkpoint(
        ["--sot-repo", str(sot), "--session", SESSION, "--remote", str(remote)]
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == (
        f"sot-checkpoint: pushed {sha} -> {remote}/wip/roll-{SESSION}"
    )
    assert _remote_rev(remote, f"refs/heads/wip/roll-{SESSION}") == sha


@pytest.mark.parametrize("bad_session", ["../main", "x y", ""])
def test_invalid_session_id_refused_without_touching_remote(tmp_path, bad_session):
    # Round-2 finding 3, D1 pin: session ids that would corrupt the
    # destination refspec are refused before any git call, so the remote's
    # ref list is untouched either way.
    sot = tmp_path / "sot"
    remote = tmp_path / "remote.git"
    _init_sot_repo(sot)
    _init_bare_remote(remote)
    before = _remote_ref_list(remote)

    proc = _run_checkpoint(
        ["--sot-repo", str(sot), "--session", bad_session, "--remote", str(remote)]
    )
    assert proc.returncode != 0
    line = proc.stdout.strip()
    assert line.startswith("sot-checkpoint: FAILED (")
    assert "pushed" not in proc.stdout
    assert _remote_ref_list(remote) == before
