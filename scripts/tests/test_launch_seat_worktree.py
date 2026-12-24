from __future__ import annotations

import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "lanes" / "tests"))
from usage_engine_setup import declare_scratch_engine  # noqa: E402

LAUNCH = ROOT / "scripts" / "launch-seat.sh"


def run_git(path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


@pytest.fixture
def launch_env(tmp_path: Path) -> dict[str, Path | dict[str, str]]:
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    source = tmp_path / "source"
    brief = tmp_path / "input.md"
    cmux_log = tmp_path / "cmux.log"
    home.mkdir()
    bin_dir.mkdir()
    source.mkdir()
    brief.write_text("fixture input\n", encoding="utf-8")

    run_git(source, "init", "-q", "-b", "main")
    (source / "tracked.txt").write_text("base\n", encoding="utf-8")
    run_git(source, "add", "tracked.txt")
    run_git(
        source,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-q",
        "-m",
        "base",
    )
    run_git(source, "update-ref", "refs/remotes/origin/main", "HEAD")

    cmux = bin_dir / "cmux"
    cmux.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >>"$FAKE_CMUX_LOG"\n'
        'if [ "${1-}" = new-workspace ] && [ "${FAKE_CMUX_FAIL_NEW_WORKSPACE_ONCE:-0}" = 1 ] '
        '&& [ ! -e "$FAKE_CMUX_FAIL_MARKER" ]; then : >"$FAKE_CMUX_FAIL_MARKER"; exit 1; fi\n'
        'if [ "${1-}" = new-workspace ] && [ "${FAKE_CMUX_FAIL_NEW_WORKSPACE:-0}" = 1 ]; then exit 1; fi\n'
        'if [ "${1-}" = new-workspace ]; then printf "%s\\n" workspace:42; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    cmux.chmod(0o755)
    pgrep = bin_dir / "pgrep"
    pgrep.write_text(
        "#!/bin/sh\n"
        'if [ "${FAKE_PGREP_EMPTY_ONCE:-0}" = 1 ] && [ ! -e "$FAKE_PGREP_MARKER" ]; then '
        ': >"$FAKE_PGREP_MARKER"; exit 1; fi\n'
        "printf '%s\\n' 4242\n",
        encoding="utf-8",
    )
    pgrep.chmod(0o755)

    # The launched pin is not a Claude id, so the launcher's model guard needs a
    # declared engine. XDG_CONFIG_HOME keeps it inside this test's home.
    config_home = home.resolve() / ".config"
    declare_scratch_engine(tmp_path / "engine", config_home)

    env = os.environ.copy()
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(config_home),
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}",
        FAKE_CMUX_LOG=str(cmux_log),
        LAUNCH_SEAT_SOT_REPOS="fixture-never-shared",
    )
    return {
        "root": tmp_path,
        "source": source,
        "brief": brief,
        "cmux": cmux,
        "pgrep": pgrep,
        "cmux_log": cmux_log,
        "env": env,
    }


def invoke(
    case: dict[str, Path | dict[str, str]],
    destination: Path,
    *,
    scratch: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    root = case["root"]
    source = case["source"]
    brief = case["brief"]
    cmux = case["cmux"]
    pgrep = case["pgrep"]
    assert isinstance(root, Path)
    assert isinstance(source, Path)
    assert isinstance(brief, Path)
    assert isinstance(cmux, Path)
    assert isinstance(pgrep, Path)
    return subprocess.run(
        [
            str(LAUNCH),
            "launch",
            "--kind",
            "CLOSE",
            "--harness",
            "omp",
            "--model",
            "openai/gpt-test",
            "--thinking",
            "high",
            "--worktree",
            f"{source}:{destination}",
            "--brief",
            str(brief),
            "--scratch",
            str(scratch or root / f"scratch-{destination.name}"),
            "--name",
            f"test-{destination.name}",
            "--cmux",
            str(cmux),
            "--pgrep",
            str(pgrep),
            "--ready-timeout",
            "0",
            "--no-census",
            "--no-watch",
        ],
        cwd=root,
        env=case["env"],
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )


def add_worktree(case: dict[str, Path | dict[str, str]], name: str = "expected") -> Path:
    source = case["source"]
    root = case["root"]
    assert isinstance(source, Path)
    assert isinstance(root, Path)
    destination = root / name
    run_git(source, "worktree", "add", "-q", "-b", name, str(destination), "origin/main")
    return destination


def assert_refused(
    result: subprocess.CompletedProcess[str],
    case: dict[str, Path | dict[str, str]],
    condition: str,
) -> None:
    cmux_log = case["cmux_log"]
    assert isinstance(cmux_log, Path)
    assert result.returncode == 2, "ineligible existing path must be refused"
    assert "launch_seat_worktree_exists" in result.stderr, "refusal token must be named"
    assert condition in result.stderr, f"refusal must name condition: {condition}"
    assert not cmux_log.exists(), "refusal must happen before any process launch"


def test_clean_existing_worktree_is_adopted(launch_env):
    destination = add_worktree(launch_env)
    sha = run_git(destination, "rev-parse", "HEAD")

    result = invoke(launch_env, destination)

    assert result.returncode == 0, "eligible existing worktree must launch"
    assert (
        f"ADOPTED existing worktree {destination} branch=expected sha={sha}"
        in result.stdout
    ), "eligible existing worktree must report adoption"
    assert "worktree add" not in result.stdout, "adoption must skip worktree creation"
    registry = launch_env["root"] / "scratch-expected" / "watch-test-expected" / "cleanup-items.tsv"
    assert registry.read_text(encoding="utf-8").splitlines() == [
        "repo\tpath\tkind\tseat\trow\tcreated_at"
    ], "an adopted worktree must not become owned by the new seat"


def test_existing_non_worktree_is_refused(launch_env):
    destination = launch_env["root"] / "expected"
    destination.mkdir()

    assert_refused(invoke(launch_env, destination), launch_env, "not a worktree")


def test_existing_worktree_from_another_repository_is_refused(launch_env):
    root = launch_env["root"]
    other = root / "other"
    destination = root / "expected"
    other.mkdir()
    run_git(other, "init", "-q", "-b", "main")
    (other / "tracked.txt").write_text("other\n", encoding="utf-8")
    run_git(other, "add", "tracked.txt")
    run_git(
        other,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-q",
        "-m",
        "other",
    )
    run_git(other, "worktree", "add", "-q", "-b", "expected", str(destination))

    assert_refused(invoke(launch_env, destination), launch_env, "different repository")


def test_dirty_existing_worktree_is_refused(launch_env):
    destination = add_worktree(launch_env)
    (destination / "untracked.txt").write_text("dirty\n", encoding="utf-8")

    assert_refused(invoke(launch_env, destination), launch_env, "dirty")


def test_existing_worktree_on_wrong_branch_is_refused(launch_env):
    destination = add_worktree(launch_env, "expected")
    run_git(destination, "checkout", "-q", "-b", "unexpected")

    assert_refused(invoke(launch_env, destination), launch_env, "wrong branch")


def test_existing_worktree_ahead_of_origin_main_is_refused(launch_env):
    destination = add_worktree(launch_env)
    (destination / "tracked.txt").write_text("ahead\n", encoding="utf-8")
    run_git(destination, "add", "tracked.txt")
    run_git(
        destination,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-q",
        "-m",
        "ahead",
    )

    assert_refused(invoke(launch_env, destination), launch_env, "not reachable from origin/main")


def test_source_repo_as_scratch_is_refused_before_worktree_registration(launch_env):
    root = launch_env["root"]
    source = launch_env["source"]
    assert isinstance(root, Path)
    assert isinstance(source, Path)
    destination = root / "unsafe-scratch"

    result = invoke(launch_env, destination, scratch=source)

    assert result.returncode == 2
    assert "launch_seat_scratch_unsafe" in result.stderr
    assert not destination.exists(), "scratch validation must precede worktree creation"
    assert list(source.glob("watch-*")) == [], (
        "an unsafe scratch must not receive a watcher directory or cleanup registry"
    )


def test_absent_worktree_is_created(launch_env):
    destination = launch_env["root"] / "expected"

    result = invoke(launch_env, destination)

    assert result.returncode == 0, "absent destination must be created successfully"
    assert destination.is_dir(), "absent destination must become a worktree"
    assert run_git(destination, "branch", "--show-current") == "expected"
    assert run_git(destination, "rev-parse", "HEAD") == run_git(
        launch_env["source"], "rev-parse", "origin/main"
    )
    assert "ADOPTED existing worktree" not in result.stdout
    registry = launch_env["root"] / "scratch-expected" / "watch-test-expected" / "cleanup-items.tsv"
    rows = registry.read_text(encoding="utf-8").splitlines()
    assert rows[0] == "repo\tpath\tkind\tseat\trow\tcreated_at"
    assert rows[1].split("\t")[:5] == [
        str(launch_env["source"].resolve()),
        str(destination.resolve()),
        "worktree",
        "test-expected",
        "test-expected",
    ]
    assert stat.S_IMODE(registry.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(registry.stat().st_mode) == 0o600
    cmux_log = launch_env["cmux_log"]
    assert isinstance(cmux_log, Path)
    workspace_call = next(
        line for line in cmux_log.read_text(encoding="utf-8").splitlines()
        if line.startswith("new-workspace ")
    )
    workspace_args = shlex.split(workspace_call)
    env_values = [
        workspace_args[index + 1]
        for index, value in enumerate(workspace_args)
        if value == "--env"
    ]
    assert env_values == [
        f"CLEANUP_ITEMS_REGISTRY={registry}",
        "CLEANUP_SEAT=test-expected",
    ]



def test_failed_workspace_retry_adopts_tree_without_duplicate_registry_row(launch_env):
    root = launch_env["root"]
    env = launch_env["env"]
    assert isinstance(root, Path)
    assert isinstance(env, dict)
    destination = root / "expected"
    env["FAKE_CMUX_FAIL_NEW_WORKSPACE_ONCE"] = "1"
    env["FAKE_CMUX_FAIL_MARKER"] = str(root / "cmux-failed-once")

    first = invoke(launch_env, destination)

    assert first.returncode == 3, "the first workspace creation must fail"
    registry = root / "scratch-expected" / "watch-test-expected" / "cleanup-items.tsv"
    first_rows = registry.read_text(encoding="utf-8").splitlines()
    assert len(first_rows) == 2, "the failed first launch must retain one ownership row"

    second = invoke(launch_env, destination)

    assert second.returncode == 0, "a retry must adopt the worktree left by the failed launch"
    assert f"ADOPTED existing worktree {destination}" in second.stdout
    assert registry.read_text(encoding="utf-8").splitlines() == first_rows, (
        "the retry must preserve exactly one ownership row"
    )


def test_not_ready_retry_adopts_tree_without_duplicate_registry_row(launch_env):
    root = launch_env["root"]
    env = launch_env["env"]
    assert isinstance(root, Path)
    assert isinstance(env, dict)
    destination = root / "not-ready"
    env["FAKE_PGREP_EMPTY_ONCE"] = "1"
    env["FAKE_PGREP_MARKER"] = str(root / "pgrep-empty-once")

    first = invoke(launch_env, destination)

    assert first.returncode == 2
    assert "launch_seat_not_ready" in first.stderr
    registry = root / "scratch-not-ready" / "watch-test-not-ready" / "cleanup-items.tsv"
    first_rows = registry.read_text(encoding="utf-8").splitlines()
    assert len(first_rows) == 2
    watch_scratch = registry.parent
    assert (watch_scratch / "wait-reply.py").is_file()

    unexpected = watch_scratch / "unexpected"
    unexpected.write_text("foreign\n", encoding="utf-8")
    blocked = invoke(launch_env, destination)
    assert blocked.returncode == 2
    assert "launch_seat_watch_unarmed" in blocked.stderr
    unexpected.unlink()

    second = invoke(launch_env, destination)

    assert second.returncode == 0
    assert f"ADOPTED existing worktree {destination}" in second.stdout
    assert registry.read_text(encoding="utf-8").splitlines() == first_rows, (
        "the retry must preserve exactly one ownership row"
    )


def test_not_ready_retry_rejects_modified_wait_reply_without_duplicate_registry_row(
    launch_env,
):
    root = launch_env["root"]
    env = launch_env["env"]
    assert isinstance(root, Path)
    assert isinstance(env, dict)
    destination = root / "modified-wait-reply"
    env["FAKE_PGREP_EMPTY_ONCE"] = "1"
    env["FAKE_PGREP_MARKER"] = str(root / "pgrep-empty-once")

    first = invoke(launch_env, destination)

    assert first.returncode == 2
    assert "launch_seat_not_ready" in first.stderr
    registry = (
        root
        / "scratch-modified-wait-reply"
        / "watch-test-modified-wait-reply"
        / "cleanup-items.tsv"
    )
    first_rows = registry.read_text(encoding="utf-8").splitlines()
    assert len(first_rows) == 2
    wait_reply = registry.parent / "wait-reply.py"
    with wait_reply.open("ab") as stream:
        stream.write(b"x")

    blocked = invoke(launch_env, destination)

    assert blocked.returncode == 2, "a modified retry helper must refuse the retry"
    assert "launch_seat_watch_unarmed" in blocked.stderr
    assert registry.read_text(encoding="utf-8").splitlines() == first_rows, (
        "the refused retry must preserve exactly one ownership row"
    )


def test_failed_workspace_creation_preserves_created_worktree_registry_row(launch_env):
    root = launch_env["root"]
    env = launch_env["env"]
    source = launch_env["source"]
    assert isinstance(root, Path)
    assert isinstance(env, dict)
    assert isinstance(source, Path)
    destination = root / "failed-workspace"
    env["FAKE_CMUX_FAIL_NEW_WORKSPACE"] = "1"

    result = invoke(launch_env, destination)

    assert result.returncode == 3, "workspace creation failure must return the denied exit"
    registry = root / "scratch-failed-workspace" / "watch-test-failed-workspace" / "cleanup-items.tsv"
    rows = registry.read_text(encoding="utf-8").splitlines()
    assert rows[1].split("\t")[:5] == [
        str(source.resolve()),
        str(destination.resolve()),
        "worktree",
        "test-failed-workspace",
        "test-failed-workspace",
    ], "failed workspace cleanup must preserve the created worktree ownership row"


def test_missing_cmux_after_worktree_creation_leaves_registry_row(launch_env):
    root = launch_env["root"]
    source = launch_env["source"]
    assert isinstance(root, Path)
    assert isinstance(source, Path)
    destination = root / "missing-cmux"
    launch_env["cmux"] = root / "bin" / "cmux-does-not-exist"

    result = invoke(launch_env, destination)

    assert result.returncode == 3, "missing cmux must return the denied exit"
    assert destination.is_dir(), "the preflight failure must occur after worktree creation"
    registry = root / "scratch-missing-cmux" / "watch-test-missing-cmux" / "cleanup-items.tsv"
    rows = registry.read_text(encoding="utf-8").splitlines()
    assert rows[1].split("\t")[:5] == [
        str(source.resolve()),
        str(destination.resolve()),
        "worktree",
        "test-missing-cmux",
        "test-missing-cmux",
    ], "the worktree must be registered before the cmux preflight"


def test_disk_floor_refusal_leaves_no_worktree_branch_or_cleanup_row(launch_env):
    root = launch_env["root"]
    source = launch_env["source"]
    cmux_log = launch_env["cmux_log"]
    assert isinstance(root, Path)
    assert isinstance(source, Path)
    assert isinstance(cmux_log, Path)
    df = root / "df-low"
    df.write_text(
        "#!/bin/sh\n"
        "# Low free space on $FAKE_DF_LOW_PATH (every path when unset), ample elsewhere.\n"
        'avail=104857600\n'
        'if [ -z "${FAKE_DF_LOW_PATH-}" ] || [ "$2" = "$FAKE_DF_LOW_PATH" ]; then avail=1048576; fi\n'
        "printf 'Filesystem 1K-blocks Used Available Capacity Mounted on\\n'\n"
        "printf '/dev/disk 209715200 0 %s 10%% /\\n' \"$avail\"\n",
        encoding="utf-8",
    )
    df.chmod(0o755)
    worktree_volume = root / "wtvol"
    scratch_volume = root / "scratchvol"
    worktree_volume.mkdir()
    scratch_volume.mkdir()
    worktrees_before = run_git(source, "worktree", "list", "--porcelain")
    # First every volume is short; then only the one the worktree goes on.
    for low_path in (None, str(worktree_volume.resolve())):
        env = dict(launch_env["env"])
        env.update(LAUNCH_SEAT_DF=str(df), LAUNCH_SEAT_DISK_FLOOR_GB="30")
        if low_path is not None:
            env["FAKE_DF_LOW_PATH"] = low_path
        case = {**launch_env, "env": env}
        destination = worktree_volume / "fresh"
        scratch = scratch_volume / "scratch"

        result = invoke(case, destination, scratch=scratch)

        assert result.returncode == 2, result.stderr
        assert "launch_seat_disk_floor" in result.stderr.splitlines(), result.stderr
        expected_ancestor = scratch_volume if low_path is None else worktree_volume
        assert f"(ancestor={expected_ancestor.resolve()})" in result.stderr
        assert not destination.exists(), "a refused launch must not create the worktree"
        assert run_git(source, "branch", "--list", "fresh") == "", "no branch may be created"
        assert run_git(source, "worktree", "list", "--porcelain") == worktrees_before
        assert not scratch.exists(), "no scratch, receipt or cleanup row may be written"
        assert not cmux_log.exists(), "no workspace may be opened"
