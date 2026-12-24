"""Durability checks for SoT-write claims and the headless push gate.

Every claim fixture uses a real work repository and local bare remote. No live
checkout, user configuration, or network remote participates in these tests.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import headless_close as hc
import sot_claim_rail as scr

SESSION = "DD7-test"
ROOT_IDENTITIES = ("github.com/example/throwaway",)
COVERING_PIN = ROOT_IDENTITIES[0]
GUARD_WITH_BX10 = 'GIT_GUARD_ALLOW_PUSH_REPOS="foundry"'
RATIFIED_ADR = "**STATUS: RATIFIED 2026-09-02**"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "SoT Rail Test",
    "GIT_AUTHOR_EMAIL": "sot-rail@example.invalid",
    "GIT_COMMITTER_NAME": "SoT Rail Test",
    "GIT_COMMITTER_EMAIL": "sot-rail@example.invalid",
}


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update(GIT_ENV)
    return subprocess.run(
        ["git", "-c", "init.defaultBranch=main", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.fixture
def sot_repo(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "origin.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "init", str(work))

    roadmaps = work / "roadmaps"
    roadmaps.mkdir()
    (roadmaps / "wave-current.md").write_text("# Wave\n", encoding="utf-8")
    _git(work, "add", "roadmaps/wave-current.md")
    _git(work, "commit", "-m", "seed SoT")
    _git(work, "remote", "add", "origin", str(remote))
    _git(work, "push", "origin", f"HEAD:{scr.checkpoint_ref(SESSION)}")
    return work, remote


def _run_cli(repo: Path, session: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    rc = scr._main(["--sot-repo", str(repo), "--session", session])
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


@pytest.mark.parametrize(
    "case",
    ["match", "ahead", "missing", "dirty_roadmaps", "dirty_outside", "cli_refusal"],
)
def test_claim_matrix(sot_repo, tmp_path, capsys, case):
    work, remote = sot_repo
    _git(work, "push", "origin", "main")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", str(remote), str(clone))
    session = "claim-matrix"
    checkpoint_ref = scr.checkpoint_ref(session)
    main_before = _git(tmp_path, "--git-dir", str(remote), "show-ref", "--hash", "refs/heads/main").stdout

    if case != "missing":
        checkpoint = subprocess.run(
            [
                sys.executable,
                str(Path(scr.__file__).resolve().parent.parent / "orchestrate" / "sot_checkpoint.py"),
                "--sot-repo", str(clone), "--session", session,
            ],
            capture_output=True,
            text=True,
        )
        assert checkpoint.returncode == 0, checkpoint.stdout
        assert checkpoint.stdout == (
            f"sot-checkpoint: pushed {_git(clone, 'rev-parse', 'HEAD').stdout.strip()} "
            f"-> origin/wip/roll-{session}\n"
        )
        assert _git(tmp_path, "--git-dir", str(remote), "rev-parse", checkpoint_ref).stdout.strip() == (
            _git(clone, "rev-parse", "HEAD").stdout.strip()
        )

    if case == "ahead":
        (clone / "roadmaps" / "wave-current.md").write_text("# Advanced\n", encoding="utf-8")
        _git(clone, "add", "roadmaps/wave-current.md")
        _git(clone, "commit", "-m", "advance SoT")
    elif case == "dirty_roadmaps":
        (clone / "roadmaps" / "wave-current.md").write_text("# Dirty\n", encoding="utf-8")
    elif case == "dirty_outside":
        (clone / "notes.txt").write_text("outside\n", encoding="utf-8")

    cli_session = "bad/session" if case == "cli_refusal" else session
    rc, stdout, stderr = _run_cli(clone, cli_session, capsys)
    assert stdout == ""
    if case in {"match", "dirty_outside"}:
        assert rc == 0
        assert stderr == ""
    elif case == "ahead":
        assert rc == 2
        assert stderr == (
            "refuse_handoff_claim: handoff_claim_uncommitted "
            f"(checkpoint origin/wip/roll-{session} is stale: remote "
            f"{_git(tmp_path, '--git-dir', str(remote), 'rev-parse', checkpoint_ref).stdout.strip()}, "
            f"HEAD {_git(clone, 'rev-parse', 'HEAD').stdout.strip()})\n"
        )
    elif case == "missing":
        assert rc == 2
        assert stderr == (
            "refuse_handoff_claim: handoff_claim_uncommitted "
            f"(checkpoint origin/wip/roll-{session} was never pushed)\n"
        )
    elif case == "dirty_roadmaps":
        assert rc == 2
        assert stderr == (
            "refuse_handoff_claim: handoff_claim_uncommitted "
            "(dirty roadmaps: roadmaps/wave-current.md)\n"
        )
    else:
        assert rc == 2
        assert stderr == (
            "refuse_handoff_claim: handoff_claim_unverifiable "
            "(--session must match '^[A-Za-z0-9._-]+$', got 'bad/session')\n"
        )
    assert _git(tmp_path, "--git-dir", str(remote), "show-ref", "--hash", "refs/heads/main").stdout == main_before


def test_clean_tree_with_current_checkpoint_allows_claim(sot_repo, capsys):
    work, _ = sot_repo
    rc, stdout, stderr = _run_cli(work, SESSION, capsys)
    assert rc == 0
    assert stdout == ""
    assert stderr == ""


def test_dirty_roadmap_refuses_with_exact_stderr(sot_repo, capsys):
    work, _ = sot_repo
    (work / "roadmaps" / "wave-current.md").write_text(
        "# Wave\nuncommitted\n", encoding="utf-8"
    )

    rc, stdout, stderr = _run_cli(work, SESSION, capsys)

    assert rc == 2
    assert stdout == ""
    assert stderr == (
        "refuse_handoff_claim: handoff_claim_uncommitted "
        "(dirty roadmaps: roadmaps/wave-current.md)\n"
    )


def test_absent_checkpoint_says_it_was_never_pushed(sot_repo, capsys):
    work, _ = sot_repo
    rc, stdout, stderr = _run_cli(work, "never-checkpointed", capsys)
    assert rc == 2
    assert stdout == ""
    assert stderr == (
        "refuse_handoff_claim: handoff_claim_uncommitted "
        "(checkpoint origin/wip/roll-never-checkpointed was never pushed)\n"
    )


def test_older_checkpoint_says_it_is_stale(sot_repo, capsys):
    work, _ = sot_repo
    (work / "roadmaps" / "wave-current.md").write_text("# Wave\ncommitted\n", encoding="utf-8")
    _git(work, "add", "roadmaps/wave-current.md")
    _git(work, "commit", "-m", "advance SoT")

    rc, stdout, stderr = _run_cli(work, SESSION, capsys)

    assert rc == 2
    assert stdout == ""
    assert stderr.startswith(
        "refuse_handoff_claim: handoff_claim_uncommitted "
        "(checkpoint origin/wip/roll-DD7-test is stale: remote "
    )
    assert ", HEAD " in stderr
    assert stderr.endswith(")\n")


def test_non_git_repo_is_unverifiable_and_never_allowed(tmp_path, capsys):
    not_a_repo = tmp_path / "not-a-repo"
    not_a_repo.mkdir()
    rc, stdout, stderr = _run_cli(not_a_repo, SESSION, capsys)
    assert rc == 2
    assert stdout == ""
    assert stderr.startswith(
        "refuse_handoff_claim: handoff_claim_unverifiable (git status failed:"
    )
    assert stderr.endswith(")\n")


def test_malformed_session_fails_before_checkpoint_lookup(sot_repo, capsys):
    work, _ = sot_repo
    rc, stdout, stderr = _run_cli(work, "bad/session", capsys)
    assert rc == 2
    assert stdout == ""
    assert stderr == (
        "refuse_handoff_claim: handoff_claim_unverifiable "
        "(--session must match '^[A-Za-z0-9._-]+$', got 'bad/session')\n"
    )


def test_push_gate_cli_refuses_with_the_rail_stderr(
    sot_repo, capsys, monkeypatch
):
    work, _ = sot_repo
    (work / "roadmaps" / "wave-current.md").write_text(
        "# Wave\nnot committed\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        hc, "_root_remote_identities", lambda *, require_root: ROOT_IDENTITIES
    )

    rc = hc._main(
        [
            "push-gate",
            "--env-json",
            "{}",
            "--guard-source-text",
            GUARD_WITH_BX10,
            "--adr-source-text",
            RATIFIED_ADR,
            "--pin-scope",
            COVERING_PIN,
            "--sot-repo",
            str(work),
            "--session",
            SESSION,
        ]
    )
    captured = capsys.readouterr()

    assert rc == 2
    assert captured.out == ""
    assert captured.err == (
        "refuse_handoff_claim: handoff_claim_uncommitted "
        "(dirty roadmaps: roadmaps/wave-current.md)\n"
    )


@pytest.mark.parametrize(
    ("guard_source", "adr_source", "expected_action"),
    [
        (GUARD_WITH_BX10, RATIFIED_ADR, hc.PUSH_PUSH),
        ("", "STATUS: PROPOSED", hc.PUSH_STOP_AND_REPORT),
    ],
)
def test_passing_claim_check_does_not_move_existing_push_gate_outcomes(
    sot_repo, guard_source, adr_source, expected_action
):
    work, _ = sot_repo
    existing = hc.push_gate(
        context=hc.CONTEXT_HEADLESS,
        guard_source=guard_source,
        adr_source=adr_source,
        pin_scope=COVERING_PIN,
        root_identities=ROOT_IDENTITIES,
    )
    checked = hc.push_gate(
        context=hc.CONTEXT_HEADLESS,
        guard_source=guard_source,
        adr_source=adr_source,
        pin_scope=COVERING_PIN,
        root_identities=ROOT_IDENTITIES,
        sot_repo=work,
        session=SESSION,
    )
    assert existing.action == expected_action
    assert checked == existing
