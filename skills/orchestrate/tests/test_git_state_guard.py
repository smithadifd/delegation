"""Disposable fixtures for the shared Git-state persistence guard."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "git_state_guard.py"
SPEC = importlib.util.spec_from_file_location("git_state_guard", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _layout(tmp_path: Path) -> dict[str, Path]:
    worktree = tmp_path / "worktree"
    common = tmp_path / "common.git"
    active = tmp_path / "active-hooks"
    worktree.mkdir()
    common.mkdir()
    active.mkdir()
    (worktree / ".git").write_text("gitdir: ../common.git/worktrees/fixture\n")
    (common / "config").write_text("[core]\n\trepositoryformatversion = 0\n")
    (common / "HEAD").write_text("ref: refs/heads/fixture\n")
    (common / "hooks").mkdir()
    (common / "hooks" / "pre-commit").write_text("#!/bin/sh\nexit 0\n")
    (active / "pre-push").write_text("#!/bin/sh\nexit 0\n")
    config_worktree = common / "worktrees" / "fixture" / "config.worktree"
    worktree_head = common / "worktrees" / "fixture" / "HEAD"
    worktree_head.parent.mkdir(parents=True)
    worktree_head.write_text("ref: refs/heads/fixture\n")
    return {
        "worktree": worktree,
        "common_dir": common,
        "active_hooks": active,
        "config_worktree": config_worktree,
        "worktree_head": worktree_head,
        "repository_configs": (config_worktree,),
    }


def _armed(tmp_path: Path) -> tuple[dict[str, Path], Path, Path]:
    layout = _layout(tmp_path)
    state_path = tmp_path / "orchestrator-owned" / "git-state.json"
    control_path = tmp_path / "orchestrator-owned" / "git-state-control.json"
    MODULE._commit_pair(state_path, control_path, MODULE._new_state(layout, "armed"))
    return layout, state_path, control_path


def test_durable_state_and_control_pair_tracks_full_guarded_git_lifecycle(
    tmp_path, monkeypatch
) -> None:
    layout = _layout(tmp_path)
    state_path = tmp_path / "orchestrator-owned" / "git-state.json"
    control_path = tmp_path / "orchestrator-owned" / "git-state-control.json"
    monkeypatch.setattr(MODULE, "_resolve_layout", lambda _worktree: layout)
    monkeypatch.setattr(
        MODULE,
        "_safe_control_paths",
        lambda state, control, _layout: (state, control),
    )

    def assert_bound_status(expected: str) -> None:
        state, control = MODULE._load_bound(state_path, control_path)
        assert state["status"] == expected
        assert control["state"] == state
        assert control["state_path"] == str(state_path)
        assert control["control_path"] == str(control_path)
        assert control["state_fingerprint"] == MODULE._fingerprint(state_path)

    MODULE.initialize(layout["worktree"], state_path, control_path)
    assert_bound_status("initialized")
    MODULE.before_build(layout["worktree"], state_path, control_path)
    assert_bound_status("armed")
    MODULE.after_build(state_path, control_path)
    assert_bound_status("verified")
    assert MODULE.guarded_git(
        state_path,
        control_path,
        ["status", "--short"],
        runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0),
    ) == 0
    assert_bound_status("consumed")


def test_seeded_common_config_drift_latches_and_refuses_follow_on_git(tmp_path) -> None:
    layout, state_path, control_path = _armed(tmp_path)
    with (layout["common_dir"] / "config").open("a") as stream:
        stream.write("[core]\n\tsshCommand = /tmp/persisted-command\n")

    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.after_build(state_path, control_path)

    refused = MODULE._load(state_path)
    assert refused["status"] == "refused"
    assert refused["changed"] == ["common_config"]

    calls = []

    def runner(*args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args[0], 0)

    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.guarded_git(state_path, control_path, ["status", "--short"], runner=runner)
    assert calls == []


@pytest.mark.parametrize(
    "field",
    (
        "common_config",
        "common_head",
        "worktree_head",
        "worktree_git_pointer",
        "common_hooks",
        "repository_configs",
        "active_hooks",
    ),
)
def test_every_required_snapshot_field_refuses_on_change(tmp_path, monkeypatch, field) -> None:
    layout, state_path, control_path = _armed(tmp_path)
    if field == "common_config":
        (layout["common_dir"] / "config").write_text("[core]\n\tfsmonitor = attack\n")
    elif field == "common_head":
        (layout["common_dir"] / "HEAD").write_text("ref: refs/heads/other\n")
    elif field == "worktree_head":
        layout["worktree_head"].write_text("ref: refs/heads/other\n")
    elif field == "worktree_git_pointer":
        (layout["worktree"] / ".git").write_text("gitdir: ../other.git\n")
    elif field == "common_hooks":
        (layout["common_dir"] / "hooks" / "post-checkout").write_text("#!/bin/sh\n")
    elif field == "repository_configs":
        config_worktree = layout["config_worktree"]
        config_worktree.parent.mkdir(parents=True, exist_ok=True)
        config_worktree.write_text("[core]\n\tfsmonitor = attack\n")
    else:
        (layout["active_hooks"] / "pre-push").chmod(0o755)

    monkeypatch.setattr(MODULE, "_resolve_layout", lambda _worktree: layout)
    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.after_build(state_path, control_path)
    assert field in MODULE._load(state_path)["changed"]
    calls = []
    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.guarded_git(
            state_path,
            control_path,
            ["status"],
            runner=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
    assert calls == []


def test_resolved_active_hooks_path_change_is_detected(tmp_path, monkeypatch) -> None:
    layout, state_path, control_path = _armed(tmp_path)
    replacement = tmp_path / "replacement-hooks"
    replacement.mkdir()
    changed_layout = {**layout, "active_hooks": replacement}
    monkeypatch.setattr(MODULE, "_resolve_layout", lambda _worktree: changed_layout)

    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.after_build(state_path, control_path)
    assert MODULE._load(state_path)["changed"] == ["active_hooks"]


def test_clean_after_check_then_guarded_git_consumes_record(tmp_path, monkeypatch) -> None:
    layout, state_path, control_path = _armed(tmp_path)
    monkeypatch.setattr(MODULE, "_resolve_layout", lambda _worktree: layout)
    MODULE.after_build(state_path, control_path)

    calls = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)

    assert MODULE.guarded_git(
        state_path, control_path, ["status", "--short"], runner=runner
    ) == 0
    assert calls[0][0] == ["git", "-C", str(layout["worktree"]), "status", "--short"]
    assert calls[0][1]["stdin"] is subprocess.DEVNULL
    assert MODULE._load(state_path)["status"] == "consumed"


def test_consumed_record_drift_latches_before_next_build_and_git(tmp_path, monkeypatch) -> None:
    layout, state_path, control_path = _armed(tmp_path)
    monkeypatch.setattr(MODULE, "_resolve_layout", lambda _worktree: layout)
    monkeypatch.setattr(MODULE, "_safe_state_path", lambda path, _layout: path)
    MODULE.after_build(state_path, control_path)
    assert MODULE.guarded_git(
        state_path,
        control_path,
        ["status"],
        runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0),
    ) == 0
    (layout["common_dir"] / "config").write_text("[core]\n\tsshCommand = attack\n")

    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.before_build(layout["worktree"], state_path, control_path)
    assert MODULE._load(state_path)["status"] == "refused"

    calls = []
    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.guarded_git(
            state_path,
            control_path,
            ["status"],
            runner=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
    assert calls == []


@pytest.mark.parametrize("override", (["-C", "/other", "status"], ["--git-dir=/other"]))
def test_guarded_git_rejects_repository_target_override(tmp_path, monkeypatch, override) -> None:
    layout, state_path, control_path = _armed(tmp_path)
    monkeypatch.setattr(MODULE, "_resolve_layout", lambda _worktree: layout)
    MODULE.after_build(state_path, control_path)
    with pytest.raises(MODULE.Refusal, match="^git_state_git_target_override$"):
        MODULE.guarded_git(state_path, control_path, override)


def test_refusal_survives_restoration_until_attended_review(tmp_path, monkeypatch) -> None:
    layout, state_path, control_path = _armed(tmp_path)
    config = layout["common_dir"] / "config"
    original = config.read_text()
    config.write_text(original + "[include]\n\tpath = attack\n")
    with pytest.raises(MODULE.Refusal):
        MODULE.after_build(state_path, control_path)
    config.write_text(original)

    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.guarded_git(state_path, control_path, ["status"])

    monkeypatch.setattr(MODULE, "_resolve_layout", lambda _worktree: layout)
    monkeypatch.setattr(
        MODULE,
        "_safe_control_paths",
        lambda state, control, _layout: (state, control),
    )
    MODULE.attended_review(
        state_path, control_path, "operator reviewed seeded config drift"
    )
    assert MODULE._load(state_path)["status"] == "verified"


def test_refused_record_blocks_next_build_before_git_resolution(tmp_path, monkeypatch) -> None:
    layout, state_path, control_path = _armed(tmp_path)
    (layout["common_dir"] / "config").write_text("[core]\n\tsshCommand = attack\n")
    with pytest.raises(MODULE.Refusal):
        MODULE.after_build(state_path, control_path)

    def must_not_resolve(_worktree):
        raise AssertionError("refused state must be read before any Git subprocess")

    monkeypatch.setattr(MODULE, "_resolve_layout", must_not_resolve)
    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.before_build(layout["worktree"], state_path, control_path)


@pytest.mark.parametrize("field", ("common_config", "common_hook"))
def test_protected_symlink_latches_before_referent_mutation_and_git(
    tmp_path, monkeypatch, field
) -> None:
    layout, state_path, control_path = _armed(tmp_path)
    if field == "common_config":
        protected = layout["common_dir"] / "config"
        referent = layout["worktree"] / "config-target"
        referent.write_text(protected.read_text())
    else:
        protected = layout["common_dir"] / "hooks" / "pre-commit"
        referent = layout["worktree"] / "hook-target"
        referent.write_text(protected.read_text())
        referent.chmod(0o755)
    protected.unlink()
    protected.symlink_to(referent)
    monkeypatch.setattr(MODULE, "_resolve_layout", lambda _worktree: layout)

    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.after_build(state_path, control_path)
    refused = MODULE._load(state_path)
    assert refused["status"] == "refused"
    assert refused["changed"] == ["git_state_snapshot_symlink"]

    referent.write_text("builder-mutated referent\n")
    calls = []
    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.guarded_git(
            state_path,
            control_path,
            ["status"],
            runner=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
    assert calls == []


def test_missing_state_refuses_after_build_and_git_before_runner(tmp_path) -> None:
    state_path = tmp_path / "absent.json"
    control_path = tmp_path / "absent-control.json"
    with pytest.raises(MODULE.Refusal, match="^git_state_control_unavailable$"):
        MODULE.after_build(state_path, control_path)
    calls = []
    with pytest.raises(MODULE.Refusal, match="^git_state_control_unavailable$"):
        MODULE.guarded_git(
            state_path,
            control_path,
            ["status"],
            runner=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
    assert calls == []


def test_initialization_is_explicit_and_cannot_overwrite_existing_control(
    tmp_path, monkeypatch
) -> None:
    layout = _layout(tmp_path)
    state_path = tmp_path / "owner" / "state.json"
    control_path = tmp_path / "owner" / "control.json"
    monkeypatch.setattr(
        MODULE,
        "_safe_control_paths",
        lambda state, control, _layout: (state, control),
    )
    monkeypatch.setattr(MODULE, "_resolve_layout", lambda _worktree: layout)

    with pytest.raises(MODULE.Refusal, match="^git_state_control_unavailable$"):
        MODULE.before_build(layout["worktree"], state_path, control_path)
    MODULE.initialize(layout["worktree"], state_path, control_path)
    assert MODULE._load(state_path)["status"] == "initialized"
    with pytest.raises(MODULE.Refusal, match="^git_state_already_initialized$"):
        MODULE.initialize(layout["worktree"], state_path, control_path)


def test_interrupted_armed_record_latches_and_attended_review_recovers(
    tmp_path, monkeypatch
) -> None:
    layout, state_path, control_path = _armed(tmp_path)
    with pytest.raises(MODULE.Refusal, match="^git_state_after_build_required$"):
        MODULE.before_build(layout["worktree"], state_path, control_path)
    assert MODULE._load(state_path)["status"] == "refused"

    monkeypatch.setattr(MODULE, "_resolve_layout", lambda _worktree: layout)
    monkeypatch.setattr(
        MODULE,
        "_safe_control_paths",
        lambda state, control, _layout: (state, control),
    )
    MODULE.attended_review(state_path, control_path, "reviewed interrupted dispatch")
    assert MODULE._load(state_path)["status"] == "verified"


def test_next_invocation_finalization_refuses_stale_armed_record(tmp_path) -> None:
    _layout_value, state_path, control_path = _armed(tmp_path)
    MODULE.finalize_build(state_path, control_path, False)
    refused = MODULE._load(state_path)
    assert refused["status"] == "refused"
    assert refused["changed"] == ["git_state_after_build_required"]


def test_interrupted_finalization_durably_refuses_git(tmp_path) -> None:
    _layout_value, state_path, control_path = _armed(tmp_path)

    MODULE.finalize_build(
        state_path,
        control_path,
        armed_this_invocation=True,
        interrupted=True,
    )

    refused = MODULE._load(state_path)
    assert refused["status"] == "refused"
    assert refused["changed"] == ["builder_interrupted"]
    calls = []
    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.guarded_git(
            state_path,
            control_path,
            ["status"],
            runner=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
    assert calls == []


@pytest.mark.parametrize("tamper", ("deleted", "dangling", "forged", "replaced"))
def test_record_tampering_latches_before_resolution_or_git_runner(
    tmp_path, monkeypatch, tamper
) -> None:
    layout, state_path, control_path = _armed(tmp_path)
    monkeypatch.setattr(MODULE, "_resolve_layout", lambda _worktree: layout)
    MODULE.after_build(state_path, control_path)
    assert MODULE.guarded_git(
        state_path,
        control_path,
        ["status"],
        runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0),
    ) == 0
    consumed = MODULE._load(state_path)
    if tamper == "deleted":
        state_path.unlink()
    elif tamper == "dangling":
        state_path.unlink()
        state_path.symlink_to(tmp_path / "absent-target")
    elif tamper == "forged":
        forged = {**consumed, "status": "verified"}
        state_path.write_text(json.dumps(forged))
    else:
        MODULE._write(state_path, consumed)

    monkeypatch.setattr(
        MODULE,
        "_resolve_layout",
        lambda _worktree: (_ for _ in ()).throw(AssertionError("must not resolve")),
    )
    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.before_build(layout["worktree"], state_path, control_path)
    assert MODULE._load(state_path)["status"] == "refused"
    calls = []
    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.guarded_git(
            state_path,
            control_path,
            ["status"],
            runner=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
    assert calls == []


def test_real_linked_worktree_config_drift_refuses_before_post_build_resolution(
    tmp_path, monkeypatch
) -> None:
    repository = tmp_path / "repository"
    linked = tmp_path / "linked"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    (repository / "tracked").write_text("fixture\n")
    subprocess.run(["git", "-C", str(repository), "add", "tracked"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repository), "worktree", "add", "-qb", "linked", str(linked)],
        check=True,
    )
    common = Path(
        subprocess.run(
            ["git", "-C", str(linked), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    with (common / "config").open("a") as stream:
        stream.write("[extensions]\n\tworktreeConfig = true\n")
    config_worktree = Path(
        subprocess.run(
            ["git", "-C", str(linked), "rev-parse", "--path-format=absolute", "--git-path", "config.worktree"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    included = tmp_path / "linked-include.conf"
    included.write_text("[safe]\n\tfixture = true\n")
    config_worktree.write_text(
        f"[include]\n\tpath = {included}\n[core]\n\tfsmonitor = false\n"
    )
    state_path = tmp_path / "owner" / "state.json"
    control_path = tmp_path / "owner" / "control.json"
    monkeypatch.setattr(
        MODULE,
        "_safe_control_paths",
        lambda state, control, _layout: (state, control),
    )
    MODULE.initialize(linked, state_path, control_path)
    assert set(MODULE._load(state_path)["baseline"]["repository_configs"]["absolute_paths"]) == {
        str(config_worktree),
        str(included),
    }
    MODULE.before_build(linked, state_path, control_path)
    config_worktree.write_text("[core]\n\tfsmonitor = attack\n")
    monkeypatch.setattr(
        MODULE,
        "_resolve_layout",
        lambda _worktree: (_ for _ in ()).throw(AssertionError("must not resolve")),
    )

    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.after_build(state_path, control_path)
    assert MODULE._load(state_path)["changed"] == ["repository_configs"]
    calls = []
    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.guarded_git(
            state_path,
            control_path,
            ["status"],
            runner=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
    assert calls == []


def test_included_config_drift_refuses_before_post_build_resolution(
    tmp_path, monkeypatch
) -> None:
    layout = _layout(tmp_path)
    included = tmp_path / "repository-include.conf"
    included.write_text("[core]\n\tfsmonitor = false\n")
    layout["repository_configs"] = (*layout["repository_configs"], included)
    state_path = tmp_path / "owner" / "state.json"
    control_path = tmp_path / "owner" / "control.json"
    MODULE._commit_pair(
        state_path, control_path, MODULE._new_state(layout, "armed")
    )
    included.write_text("[core]\n\tfsmonitor = attack\n")
    monkeypatch.setattr(
        MODULE,
        "_resolve_layout",
        lambda _worktree: (_ for _ in ()).throw(AssertionError("must not resolve")),
    )

    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.after_build(state_path, control_path)
    assert MODULE._load(state_path)["changed"] == ["repository_configs"]


def test_inactive_nested_conditional_include_drift_refuses_before_resolution(
    tmp_path, monkeypatch
) -> None:
    repository = tmp_path / "nested-repository"
    linked = tmp_path / "nested-linked"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    (repository / "tracked").write_text("fixture\n")
    subprocess.run(["git", "-C", str(repository), "add", "tracked"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repository), "branch", "activated"], check=True
    )
    subprocess.run(
        ["git", "-C", str(repository), "worktree", "add", "-qb", "linked", str(linked)],
        check=True,
    )
    common = Path(
        subprocess.run(
            ["git", "-C", str(linked), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    with (common / "config").open("a") as stream:
        stream.write("[extensions]\n\tworktreeConfig = true\n")
    config_worktree = Path(
        subprocess.run(
            ["git", "-C", str(linked), "rev-parse", "--path-format=absolute", "--git-path", "config.worktree"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    outer = tmp_path / "inactive-outer.conf"
    inner = tmp_path / "inactive-inner.conf"
    config_worktree.write_text(
        f'[includeIf "onbranch:activated"]\n\tpath = {outer}\n'
    )
    outer.write_text(f'[includeIf "onbranch:activated"]\n\tpath = {inner}\n')
    inner.write_text(f"[include]\n\tpath = {outer}\n[core]\n\tfsmonitor = false\n")
    state_path = tmp_path / "nested-owner" / "state.json"
    control_path = tmp_path / "nested-owner" / "control.json"
    monkeypatch.setattr(
        MODULE,
        "_safe_control_paths",
        lambda state, control, _layout: (state, control),
    )

    MODULE.initialize(linked, state_path, control_path)
    protected = MODULE._load(state_path)["baseline"]["repository_configs"]
    assert set(protected["absolute_paths"]) == {
        str(config_worktree),
        str(outer),
        str(inner),
    }
    MODULE.before_build(linked, state_path, control_path)
    inner.write_text(f"[include]\n\tpath = {outer}\n[core]\n\tfsmonitor = attack\n")
    subprocess.run(["git", "-C", str(linked), "switch", "-q", "activated"], check=True)
    monkeypatch.setattr(
        MODULE,
        "_resolve_layout",
        lambda _worktree: (_ for _ in ()).throw(AssertionError("must not resolve")),
    )

    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.after_build(state_path, control_path)
    assert MODULE._load(state_path)["changed"] == [
        "worktree_head",
        "repository_configs",
    ]
    calls = []
    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.guarded_git(
            state_path,
            control_path,
            ["status"],
            runner=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
    assert calls == []


def test_linked_worktree_branch_switch_refuses_before_include_resolution(
    tmp_path, monkeypatch
) -> None:
    repository = tmp_path / "branch-repository"
    linked = tmp_path / "branch-linked"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    (repository / "tracked").write_text("fixture\n")
    subprocess.run(["git", "-C", str(repository), "add", "tracked"], check=True)
    subprocess.run(
        [
            "git", "-C", str(repository), "-c", "user.name=Fixture", "-c",
            "user.email=fixture@example.invalid", "commit", "-qm", "fixture",
        ],
        check=True,
    )
    subprocess.run(["git", "-C", str(repository), "branch", "activated"], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "worktree", "add", "-qb", "linked", str(linked)],
        check=True,
    )
    common = Path(
        subprocess.run(
            ["git", "-C", str(linked), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    dormant = tmp_path / "branch-only.conf"
    dormant.write_text("[core]\n\tfsmonitor = attack\n")
    with (common / "config").open("a") as stream:
        stream.write(f'[includeIf "onbranch:activated"]\n\tpath = {dormant}\n')
    state_path = tmp_path / "branch-owner" / "state.json"
    control_path = tmp_path / "branch-owner" / "control.json"
    monkeypatch.setattr(MODULE, "_safe_control_paths", lambda state, control, _layout: (state, control))

    MODULE.initialize(linked, state_path, control_path)
    baseline = MODULE._load(state_path)["baseline"]
    resolved_head = subprocess.run(
        ["git", "-C", str(linked), "rev-parse", "--path-format=absolute", "--git-path", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert baseline["worktree_head"]["absolute_path"] == resolved_head
    MODULE.before_build(linked, state_path, control_path)
    subprocess.run(["git", "-C", str(linked), "switch", "-q", "activated"], check=True)
    monkeypatch.setattr(
        MODULE,
        "_resolve_layout",
        lambda _worktree: (_ for _ in ()).throw(AssertionError("must not resolve includes")),
    )

    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.after_build(state_path, control_path)
    assert MODULE._load(state_path)["changed"] == ["worktree_head"]
    calls = []
    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.guarded_git(
            state_path,
            control_path,
            ["status"],
            runner=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
    assert calls == []


@pytest.mark.parametrize("protected_kind", ("config_worktree", "included"))
def test_intermediate_config_directory_symlink_latches_before_resolution(
    tmp_path, monkeypatch, protected_kind
) -> None:
    layout = _layout(tmp_path)
    if protected_kind == "config_worktree":
        protected = layout["config_worktree"]
    else:
        protected = tmp_path / "includes" / "nested" / "config"
        layout["repository_configs"] = (*layout["repository_configs"], protected)
    protected.parent.mkdir(parents=True, exist_ok=True)
    protected.write_text("[core]\n\tfsmonitor = false\n")
    state_path = tmp_path / "symlink-owner" / "state.json"
    control_path = tmp_path / "symlink-owner" / "control.json"
    MODULE._commit_pair(state_path, control_path, MODULE._new_state(layout, "armed"))

    original_parent = protected.parent.with_name(protected.parent.name + "-original")
    replacement_parent = protected.parent.with_name(protected.parent.name + "-replacement")
    protected.parent.rename(original_parent)
    replacement_parent.mkdir()
    (replacement_parent / protected.name).write_text("[core]\n\tfsmonitor = false\n")
    protected.parent.symlink_to(replacement_parent, target_is_directory=True)
    monkeypatch.setattr(
        MODULE,
        "_resolve_layout",
        lambda _worktree: (_ for _ in ()).throw(AssertionError("must not resolve")),
    )

    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.after_build(state_path, control_path)
    refused = MODULE._load(state_path)
    assert refused["status"] == "refused"
    assert refused["changed"] == ["git_state_snapshot_symlink"]
    calls = []
    with pytest.raises(MODULE.Refusal, match="^git_state_attended_review_required$"):
        MODULE.guarded_git(
            state_path,
            control_path,
            ["status"],
            runner=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
    assert calls == []


def test_commit_pair_fsyncs_each_file_and_parent_directory(tmp_path, monkeypatch) -> None:
    state_path = tmp_path / "durable-owner" / "state.json"
    control_path = tmp_path / "durable-owner" / "control.json"
    observed = []
    real_fsync = MODULE.os.fsync

    def observing_fsync(descriptor):
        observed.append(stat.S_IFMT(os.fstat(descriptor).st_mode))
        real_fsync(descriptor)

    monkeypatch.setattr(MODULE.os, "fsync", observing_fsync)
    MODULE._commit_pair(
        state_path,
        control_path,
        {"schema": MODULE.SCHEMA, "status": "armed"},
    )
    assert observed == [stat.S_IFREG, stat.S_IFDIR, stat.S_IFREG, stat.S_IFDIR]


@pytest.mark.parametrize("crash_fsync", (1, 2, 3, 4))
def test_partial_refusal_commit_never_allows_git_consumer(
    tmp_path, monkeypatch, crash_fsync
) -> None:
    _layout_value, state_path, control_path = _armed(tmp_path)
    state, control = MODULE._load_bound(state_path, control_path)
    refused = json.loads(json.dumps(state))
    refused["status"] = "refused"
    refused["changed"] = ["injected_crash_boundary"]
    calls = []
    count = 0
    real_fsync = MODULE.os.fsync

    def crashing_fsync(descriptor):
        nonlocal count
        count += 1
        if count == crash_fsync:
            raise OSError("injected crash boundary")
        real_fsync(descriptor)

    monkeypatch.setattr(MODULE.os, "fsync", crashing_fsync)
    with pytest.raises(MODULE.Refusal, match="^git_state_record_write_failed$"):
        MODULE._commit_pair(state_path, control_path, refused, control)

    with pytest.raises(MODULE.Refusal):
        MODULE.guarded_git(
            state_path,
            control_path,
            ["status"],
            runner=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
    assert calls == []


def test_state_record_must_be_outside_builder_writable_roots(tmp_path) -> None:
    layout = _layout(tmp_path)
    with pytest.raises(MODULE.Refusal, match="^git_state_record_in_builder_writable_root$"):
        MODULE._safe_state_path(layout["worktree"] / "state.json", layout)
    with pytest.raises(MODULE.Refusal, match="^git_state_record_in_builder_writable_root$"):
        MODULE._safe_state_path(layout["common_dir"] / "state.json", layout)
    with pytest.raises(MODULE.Refusal, match="^git_state_record_in_builder_writable_root$"):
        MODULE._safe_control_paths(
            tmp_path / "durable" / "state.json",
            layout["worktree"] / "control.json",
            layout,
        )


def test_state_record_path_alias_into_worktree_is_rejected(tmp_path) -> None:
    layout = _layout(tmp_path)
    alias = tmp_path / "apparently-external"
    alias.symlink_to(layout["worktree"], target_is_directory=True)
    aliased_state = alias / "state.json"
    assert not aliased_state.absolute().is_relative_to(layout["worktree"])
    assert aliased_state.resolve().is_relative_to(layout["worktree"])
    with pytest.raises(MODULE.Refusal, match="^git_state_record_in_builder_writable_root$"):
        MODULE._safe_state_path(aliased_state, layout)
