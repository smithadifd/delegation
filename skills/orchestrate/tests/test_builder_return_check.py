"""CLI contract for builder_return_check.py — each case can fail."""

from __future__ import annotations

import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
CHECK = Path(
    os.environ.get(
        "BUILDER_RETURN_CHECK",
        Path(__file__).resolve().parents[1] / "builder_return_check.py",
    )
)
LANE_LAUNCH = ROOT / "scripts" / "lane-launch.sh"
ARGV_LOG_CHECKER = Path(__file__).parent / "fixtures" / "argv_log_checker.py"
OBSERVED_RED_FIXTURES = (
    Path(__file__).parent / "fixtures" / "builder_return_observed_red.json"
)
CHECKER = runpy.run_path(str(CHECK))


VALID_TABLE = """\
| observed GREEN summary | production mutation | guarded condition | observed RED summary |
| --- | --- | --- | --- |
| 2 passed in 0.10s | changed the guarded branch | `_OBSERVED_RED` matches a counted failure | 1 failed in 0.10s — AssertionError: expected observed RED |
"""


def _git_repo(tmp_path: Path) -> Path:
    worktree = tmp_path / "worktree"
    worktree.mkdir(parents=True)
    subprocess.run(
        ["git", "init", "-b", "main", str(worktree)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "config", "user.email", "fixture@example.com"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "config", "user.name", "Fixture"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    return worktree


def _commit(worktree: Path, relative: str, contents: str) -> None:
    path = worktree / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents)
    subprocess.run(
        ["git", "-C", str(worktree), "add", relative],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "commit", "-m", f"fixture: {relative}"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )


_RECORDED = object()


def _recorded_base(worktree: Path) -> str | None:
    """The base a seat records before the lane runs: HEAD's merge base with main.

    It is read through the checker's own as-written git (no replacement refs,
    graft or shallow file, or commit-graph cache), so a fixture that tampers
    with history afterwards does not move it. None when the fixture has no
    such commit; the check is then run without ``--base``.
    """
    try:
        completed = CHECKER["_run_git"](worktree, ["merge-base", "HEAD", "refs/heads/main"])
    except CHECKER["GitStateUnreadable"]:
        return None
    base = completed.stdout.strip()
    if completed.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", base):
        return None
    return base


def _run_check(
    worktree: Path,
    handback: Path | None = None,
    *,
    round_start: str | None = None,
    meta: Path | None = None,
    snapshot: Path | None = None,
    round_base: str | None = None,
    progress_base: str | None = None,
    base: str | None | object = _RECORDED,
    lane_output: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the CLI. ``base`` defaults to the recorded base; ``None`` passes no ``--base``."""
    if base is _RECORDED:
        base = _recorded_base(worktree)
    argv = [sys.executable, str(CHECK), str(worktree)]
    if base is not None:
        argv.extend(["--base", base])
    if handback is not None:
        argv.extend(["--handback", str(handback)])
    if round_start is not None:
        argv.extend(["--round-start", round_start])
    if meta is not None:
        argv.extend(["--meta", str(meta)])
    if snapshot is not None:
        argv.extend(["--snapshot", str(snapshot)])
    if round_base is not None:
        argv.extend(["--round-base", round_base])
    if progress_base is not None:
        argv.extend(["--progress-base", progress_base])
    if lane_output is not None:
        argv.extend(["--lane-output", str(lane_output)])
    return subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )


def _repo_with_branch_change(tmp_path: Path, relative: str) -> Path:
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "base\n")
    subprocess.run(
        ["git", "-C", str(worktree), "checkout", "-b", "feature"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    is_test = CHECKER["_is_test_path"]
    content = (
        "def test_fixture():\n    assert True\nchanged\n"
        if is_test(relative)
        else "changed\n"
    )
    _commit(worktree, relative, content)
    return worktree



def _handback(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "evidence.md"
    path.write_text(text, encoding="utf-8")
    return path


def _assert_accepted(completed: subprocess.CompletedProcess[str]) -> None:
    """Assert the check accepted the return; a refusal fails with its whole stderr.

    ``assert completed.returncode == 0`` makes pytest print the process's repr,
    which it cuts to a few hundred characters (``refuse_builder_return: g...``),
    so a one-off refusal on a loaded runner arrived with its reason missing.
    The message here is the exit status and the full stderr, never abbreviated.
    """
    assert completed.returncode == 0 and completed.stderr == "", (
        f"builder_return_check exited {completed.returncode}; "
        f"full stderr follows:\n{completed.stderr}"
    )


def _round_handback(tmp_path: Path, filename: str = "handback-DI16.md") -> Path:
    path = tmp_path / "handback" / "DI16-r1" / filename
    path.parent.mkdir(parents=True)
    path.write_text("builder evidence\n", encoding="utf-8")
    return path


def test_round_start_rejects_stale_handback(tmp_path: Path) -> None:
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "keep\n")
    handback = _round_handback(tmp_path)
    os.utime(handback, (100, 100))

    completed = _run_check(
        worktree, handback, round_start="1970-01-01T00:03:20Z"
    )

    assert completed.returncode == 2
    assert completed.stderr == (
        "refuse_builder_return: handback_stale "
        "(row=DI16 round=1 file_mtime=1970-01-01T00:01:40Z "
        "round_start=1970-01-01T00:03:20Z)\n"
    )


def test_meta_round_start_accepts_fresh_handback(tmp_path: Path) -> None:
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "keep\n")
    handback = _round_handback(tmp_path)
    os.utime(handback, (300, 300))
    meta = tmp_path / "DI16" / "run-r1.meta"
    meta.parent.mkdir()
    meta.write_text(
        "started=1970-01-01T00:03:20Z\n"
        "finished=1970-01-01T00:06:40Z exit=0\n",
        encoding="utf-8",
    )

    completed = _run_check(worktree, handback, meta=meta)

    assert completed.returncode == 0
    assert completed.stderr == ""


def test_equal_mtime_is_fresh(tmp_path: Path) -> None:
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "keep\n")
    handback = _round_handback(tmp_path)
    os.utime(handback, (200, 200))

    completed = _run_check(
        worktree, handback, round_start="1970-01-01T00:03:20Z"
    )

    assert completed.returncode == 0
    assert completed.stderr == ""


def test_handback_identity_requires_matching_row_id(tmp_path: Path) -> None:
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "keep\n")
    handback = _round_handback(tmp_path, filename="handback-DI99.md")
    os.utime(handback, (200, 200))

    completed = _run_check(
        worktree, handback, round_start="1970-01-01T00:03:20Z"
    )

    assert completed.returncode == 2
    assert completed.stderr == (
        f"refuse_builder_return: handback_identity_mismatch ({handback})\n"
    )


def test_meta_identity_requires_matching_round(tmp_path: Path) -> None:
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "keep\n")
    handback = _round_handback(tmp_path)
    os.utime(handback, (200, 200))
    meta = tmp_path / "DI16" / "run-r2.meta"
    meta.parent.mkdir()
    meta.write_text(
        "started=1970-01-01T00:03:20Z\n", encoding="utf-8"
    )

    completed = _run_check(worktree, handback, meta=meta)

    assert completed.returncode == 2
    assert completed.stderr == (
        "refuse_builder_return: handback_identity_mismatch "
        f"({handback}; meta={meta})\n"
    )


def test_freshness_flags_are_optional(tmp_path: Path) -> None:
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "keep\n")
    handback = _handback(tmp_path, "builder evidence\n")
    os.utime(handback, (100, 100))

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


def test_cli_clean_without_handback_warns_mutation_gate_did_not_run(
    tmp_path: Path,
) -> None:
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "keep\n")
    completed = _run_check(worktree)
    assert completed.returncode == 0
    assert (
        completed.stderr
        == "builder_return_check: warning: mutation gate did not run; --handback <path> is required to run it\n"
    )


def test_cli_clean_with_handback_exits_zero_empty_stderr(tmp_path: Path) -> None:
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "keep\n")
    handback = _handback(tmp_path, "Clean handback\n")
    completed = _run_check(worktree, handback)
    assert completed.returncode == 0
    assert completed.stderr == ""

def test_cli_tracked_handback_refuses_scratch_committed(tmp_path: Path) -> None:
    worktree = _git_repo(tmp_path)
    _commit(worktree, "handback-x.md", "scratch\n")
    completed = _run_check(worktree)
    assert completed.returncode == 2
    assert completed.stderr == "refuse_builder_return: scratch_committed (handback-x.md)\n"


def test_cli_tracked_pr_body_refuses_pr_body_committed(tmp_path: Path) -> None:
    worktree = _git_repo(tmp_path)
    _commit(worktree, "PR-BODY.md", "scratch\n")
    completed = _run_check(worktree)
    assert completed.returncode == 2
    assert completed.stderr == "refuse_builder_return: pr_body_committed (PR-BODY.md)\n"


def test_cli_non_git_dir_refuses_git_state_unreadable(tmp_path: Path) -> None:
    missing = tmp_path / "not-a-repo"
    missing.mkdir()
    completed = _run_check(missing)
    assert completed.returncode == 2
    assert completed.stderr.startswith("refuse_builder_return: git_state_unreadable (")
    assert completed.stderr.endswith(")\n")


@pytest.mark.parametrize(
    "test_path",
    (
        "package/tests/helper.py",
        "package/test_feature.py",
        "package/feature_test.py",
    ),
)
def test_each_git_derived_test_path_shape_requires_a_mutation_table(
    tmp_path: Path, test_path: str
) -> None:
    worktree = _repo_with_branch_change(tmp_path, test_path)
    handback = _handback(tmp_path, "No mutation evidence.\n")

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "refuse_builder_return: mutation_table_absent" in completed.stderr
    assert str(handback) in completed.stderr


def test_non_test_diff_does_not_infer_trigger_from_handback_prose(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "package/runtime.py")
    handback = _handback(tmp_path, "I added a new test.\n")

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


@pytest.mark.parametrize(
    ("test_path", "expected"),
    (
        ("feature-test.sh", True),
        ("foo.test.js", True),
        ("foo.spec.ts", True),
        ("foo.bats", True),
        ("test/helper.sh", True),
        ("__tests__/x.js", True),
        ("FooTest.java", True),
        ("foo.test.js.bak", False),
        ("test-feature.js.bak", False),
    ),
)
def test_non_python_test_path_classifier(test_path: str, expected: bool) -> None:
    classify = CHECKER["_is_unchecked_non_python_test_path"]

    assert classify(test_path) is expected


def test_non_python_test_change_is_reported_unchecked(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "test-feature.sh")
    handback = _handback(tmp_path, "No mutation evidence.\n")

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == (
        "builder_return_check: UNCHECKED non-Python test change "
        "(test-feature.sh)\n"
    )


@pytest.mark.parametrize(
    "text",
    (
        "Never use `git commit --no-verify`; hooks ran normally.\n",
        "No recorded `git commit ... --no-verify` invocation was found.\n",
    ),
)
def test_no_verify_policy_prose_is_accepted(tmp_path: Path, text: str) -> None:
    worktree = _repo_with_branch_change(tmp_path, "package/runtime.py")
    handback = _handback(tmp_path, text)

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


@pytest.mark.parametrize(
    "text",
    (
        "```sh\ngit commit --no-verify -F m\n```\n",
        "$ git commit --no-ver -F m\n",
        "$ git commit --no-veri -F m\n",
        "$ git commit --no-verif -F m\n",
        "$ git commit -n -F m\n",
        "+ git commit -nm subject\n",
        "$ git commit -an\n",
        "$ git commit \\\n  --no-verify -F m\n",
        "$ git -C repo commit --no-verify\n",
        "$ git --no-pager commit -n\n",
        "$ git -c user.name=x commit --no-verify\n",
        "$ git --git-dir=x commit -n\n",
        "$ env git commit --no-ver\n",
        "$ env MODE=test /usr/bin/git commit --no-verify\n",
        "$ sudo -n git commit --no-veri\n",
        "$ command git commit --no-verif\n",
        "$ nice git commit --no-verify\n",
        "$ /usr/bin/git commit --no-ver\n",
        "$ xcrun git commit --no-veri\n",
        "$ env MODE=test sudo -n /usr/bin/git commit --no-verif\n",
    ),
)
def test_recorded_no_verify_commit_is_refused(tmp_path: Path, text: str) -> None:
    worktree = _repo_with_branch_change(tmp_path, "package/runtime.py")
    handback = _handback(tmp_path, text)

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert completed.stderr == (
        "refuse_builder_return: commit_hooks_bypassed "
        f"({handback}) — recorded commit invocation bypasses hooks\n"
    )


@pytest.mark.parametrize(
    "text",
    (
        "$ git commit -uno -m x\n",
        '$ git commit -m "-n x"\n',
        "$ git commit -F msg\n",
        "$ git commit -- -n\n",
        "$ git commit --no-v -m x\n",
        "$ git commit --no-ve -m x\n",
    ),
)
def test_recorded_commit_without_hook_bypass_is_accepted(
    tmp_path: Path, text: str
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "package/runtime.py")
    handback = _handback(tmp_path, text)

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


def test_shell_comments_only_start_at_token_boundary() -> None:
    records_bypass = CHECKER["_records_no_verify_commit"]
    accepted = (
        '$ git commit -m "fix" # avoided --no-verify\n',
        "+ git commit -F msg # did not use -n\n",
        '$ git commit -m "a#b"\n',
        "$ git commit -m x#--no-verify\n",
    )
    refused = (
        '$ git commit -m "a#b" --no-verify\n',
        "$ git commit -m x#note --no-verify\n",
    )

    for command in accepted:
        assert records_bypass(command) is False, command
    for command in refused:
        assert records_bypass(command) is True, command


def test_commit_long_options_consume_separate_arguments() -> None:
    records_bypass = CHECKER["_records_no_verify_commit"]
    options = (
        "--message",
        "--file",
        "--author",
        "--template",
        "--reuse-message",
        "--reedit-message",
        "--fixup",
        "--squash",
        "--date",
        "--cleanup",
        "--trailer",
        "--pathspec-from-file",
    )

    for option in options:
        command = f"$ git commit {option} -n\n"
        assert records_bypass(command) is False, command
        command = f"$ git commit {option}=value --no-verify\n"
        assert records_bypass(command) is True, command
    assert records_bypass("$ git commit --message x --no-verify\n") is True
    assert records_bypass("$ git commit --file -n\n") is False


def test_config_env_global_option_keeps_commit_visible() -> None:
    records_bypass = CHECKER["_records_no_verify_commit"]

    assert records_bypass("$ git --config-env FOO=BAR commit -m x\n") is False
    assert (
        records_bypass("$ git --config-env FOO=BAR commit --no-verify\n") is True
    )


@pytest.mark.parametrize(
    "command",
    (
        "$ env -i git commit --no-verify\n",
        "$ env -u HOME git commit --no-verify\n",
        "$ command -p git commit --no-verify\n",
    ),
)
def test_wrapper_options_keep_no_verify_commit_visible(command: str) -> None:
    records_bypass = CHECKER["_records_no_verify_commit"]

    assert records_bypass(command) is True, (
        f"wrapper options hid a hook-bypassing commit: {command!r}"
    )


@pytest.mark.parametrize("wrapper", ("exec", "time", "xargs"))
def test_command_wrappers_keep_no_verify_commit_visible(wrapper: str) -> None:
    records_bypass = CHECKER["_records_no_verify_commit"]
    command = f"$ {wrapper} git commit --no-verify\n"

    assert records_bypass(command) is True, (
        f"{wrapper} hid a hook-bypassing commit: {command!r}"
    )


@pytest.mark.parametrize(
    "red_cell",
    (
        "exit code: 1 — assert mismatch",
        "exit status 1 — assert mismatch",
        "rc: 1 — assert mismatch",
        "returncode=1 — assert mismatch",
    ),
)
def test_named_nonzero_exit_spellings_are_observed_red(
    tmp_path: Path, red_cell: str
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    table = VALID_TABLE.replace(
        "1 failed in 0.10s — AssertionError: expected observed RED", red_cell
    )
    handback = _handback(tmp_path, table)

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0, (
        f"nonzero exit spelling was not accepted as RED evidence: {red_cell!r}; "
        f"stderr={completed.stderr!r}"
    )


def test_no_verify_scan_is_linear_for_long_line() -> None:
    records_bypass = CHECKER["_records_no_verify_commit"]
    handback = "```sh\n" + ("git commit -m x; " * 4000) + "\n```\n"

    started = time.perf_counter()
    result = records_bypass(handback)
    elapsed = time.perf_counter() - started

    assert result is False
    assert elapsed < 0.5


@pytest.mark.parametrize(
    "header",
    (
        "| RED result | GREEN result |",
        "| mutation detail | GREEN result |",
        "| mutation detail | RED result |",
    ),
)
def test_table_header_unrecognized_refuses_naming_seen_cells(
    tmp_path: Path, header: str
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        f"{header}\n| --- | --- |\n| changed branch | 1 failed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "refuse_builder_return: mutation_table_header_unrecognized" in completed.stderr
    assert "a table was found but its columns could not be identified" in completed.stderr
    for cell in [c.strip() for c in header.split("|") if c.strip()]:
        assert cell in completed.stderr

def test_table_requires_markdown_separator_row(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | RED | GREEN |\n"
        "| changed branch | 1 failed | 2 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


@pytest.mark.parametrize(
    "red_cell",
    (
        "0 failed",
        "2 passed",
        "failed without a count",
        "no FAIL: lines",
        "expected output excludes FAIL:",
        "",
    ),
)
def test_table_without_observed_red_refuses(
    tmp_path: Path, red_cell: str
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | RED | GREEN |\n"
        "| --- | --- | --- |\n"
        f"| changed branch | {red_cell} | 2 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert (
        "refuse_builder_return: mutation_table_no_observed_red"
        in completed.stderr
    )


REAL_MARKDOWN_SHAPE = """\
| # | guarded condition | file | the one line made wrong | RED summary | RED assertion message (verbatim) | GREEN summary |
|---|---|---|---|---|---|---|
| 1 | error return on missing flag | cli.py | return 2 -> return 0 | 1 failed in 0.05s | AssertionError: expected 2 got 0 | 1 passed in 0.02s |
"""

REAL_HTML_SHAPE = """\
<table>
  <thead>
    <tr>
      <th colspan="4">Mutation evidence</th>
    </tr>
    <tr>
      <th>Mutation</th>
      <th>Guarded condition</th>
      <th>Verbatim RED</th>
      <th>Verbatim GREEN</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>return 2 -> return 0</td>
      <td>missing flag returns an error</td>
      <td>1 failed in 0.03s — AssertionError: expected 2 got 0</td>
      <td>1 passed in 0.02s</td>
    </tr>
  </tbody>
</table>
"""


def test_real_markdown_table_with_made_wrong_synonym_passes(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(tmp_path, REAL_MARKDOWN_SHAPE)

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


def test_real_html_table_with_observed_red_passes(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(tmp_path, REAL_HTML_SHAPE)

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


def test_spanning_title_before_three_core_headers_reaches_condition_guard(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "<table>\n"
        '  <tr><th colspan="3">Mutation evidence</th></tr>\n'
        "  <tr><th>Mutation</th><th>RED</th><th>GREEN</th></tr>\n"
        "  <tr><td>x -> y</td><td>1 failed — AssertionError: expected x</td><td>1 passed</td></tr>\n"
        "</table>\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_guarded_condition_absent" in completed.stderr
    assert "mutation_table_header_unrecognized" not in completed.stderr


@pytest.mark.parametrize(
    "handback_content",
    (
        (
            "| # | the one line made wrong | RED summary | GREEN summary |\n"
            "|---|---|---|---|\n"
            "| 1 | return 2 -> return 0 | 0 failed in 0.02s | 2 passed in 0.01s |\n"
        ),
        (
            "<table>\n"
            "  <tr><th>Mutation</th><th>Targeted test</th><th>Verbatim RED</th><th>Verbatim GREEN</th></tr>\n"
            "  <tr><td>x -> y</td><td>test_x</td><td>0 failed in 0.02s</td><td>2 passed in 0.01s</td></tr>\n"
            "</table>\n"
        ),
    ),
)
def test_table_shapes_with_no_observed_red_still_refuses(
    tmp_path: Path, handback_content: str
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(tmp_path, handback_content)

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "refuse_builder_return: mutation_table_no_observed_red" in completed.stderr
    assert (
        "after <br>, or after a backticked result label (such as `RESULT`) "
        "followed by — or :, or ASSERTION FAILED"
    ) in " ".join(completed.stderr.split())


def test_html_table_unrecognized_header_refuses_naming_seen_cells(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "<table>\n"
        "  <tr><th>Component</th><th>Status</th><th>Notes</th></tr>\n"
        "  <tr><td>auth</td><td>active</td><td>clean</td></tr>\n"
        "</table>\n",
     )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "refuse_builder_return: mutation_table_header_unrecognized" in completed.stderr
    assert "a table was found but its columns could not be identified" in completed.stderr
    assert "'Component', 'Status', 'Notes'" in completed.stderr


def test_html_table_inside_code_fence_is_not_present_evidence(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "```html\n" + REAL_HTML_SHAPE + "```\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "refuse_builder_return: mutation_table_absent" in completed.stderr

def test_valid_reordered_mutation_table_passes(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(tmp_path, VALID_TABLE)

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


@pytest.mark.parametrize(
    "red_cell",
    (
        "FAIL: expected fixture to exist",
        "`FAIL: expected fixture to exist`",
        "setup completed<br>FAIL: expected fixture to exist",
        "`RESULT` — `FAIL: expected fixture to exist`",
        "`RESULT`: `FAIL: expected fixture to exist`",
        "`test output` — FAIL: expected fixture to exist",
    ),
)
def test_shell_failure_marker_passes(tmp_path: Path, red_cell: str) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        f"| changed shell assertion | FAIL: is observed RED | {red_cell} — AssertionError: expected fixture to exist | 2 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


@pytest.mark.parametrize(
    "red_cell",
    (
        "RESULT — PASS",
        "",
        "setup completed with FAIL: in the middle of a sentence",
        "RESULT — FAIL: expected fixture to exist",
        "RESULT: FAIL: expected fixture to exist",
        "`RESULT` - FAIL: expected fixture to exist",
        "`RESULT` – FAIL: expected fixture to exist",
        "see `x`: FAIL: was not seen",
        "`RESULT` — FAIL:",
    ),
)
def test_non_failure_red_cell_refuses(tmp_path: Path, red_cell: str) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        f"| changed shell assertion | failure is observed | {red_cell} | 2 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "refuse_builder_return: mutation_table_no_observed_red" in completed.stderr


@pytest.mark.parametrize(
    "fence_open,fence_close",
    (
        (None, None),
        ("```", "```"),
        ("```markdown", "```"),
        ("~~~", "~~~"),
        ("```", None),
    ),
)
def test_mutation_table_wholly_inside_a_fence_is_not_present_evidence(
    tmp_path: Path, fence_open: str | None, fence_close: str | None
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    text = VALID_TABLE
    if fence_open is not None:
        text = f"{fence_open}\n{text}"
    if fence_close is not None:
        text = f"{text}{fence_close}\n"
    handback = _handback(tmp_path, text)

    completed = _run_check(worktree, handback)

    if fence_open is None:
        assert completed.returncode == 0
        assert completed.stderr == ""
    else:
        assert completed.returncode == 2
        assert "mutation_table_absent" in completed.stderr
        assert "unfenced" in completed.stderr


def test_closed_fenced_template_before_real_table_passes(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "```markdown\n" + VALID_TABLE + "```\n\n" + VALID_TABLE,
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


@pytest.mark.parametrize("red_cell", ("1 failure", "2 failures"))
def test_counted_failure_noun_passes(tmp_path: Path, red_cell: str) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        f"| changed branch | counted failure noun | {red_cell} — AssertionError: counted failure | 2 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


@pytest.mark.parametrize("red_cell", ("0 failure", "0 failures"))
def test_zero_failure_noun_refuses(tmp_path: Path, red_cell: str) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | RED | GREEN |\n"
        "| --- | --- | --- |\n"
        f"| changed branch | {red_cell} | 2 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr


def test_escaped_pipe_does_not_shift_red_column(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed a\\|b branch | escaped pipe stays in mutation | 1 failed — AssertionError: red column unshifted | 2 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


def test_unpaired_backtick_does_not_cross_table_cells(tmp_path: Path) -> None:
    table = (
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed the ` handling | `cond` holds | "
        "1 failed AssertionError | 1 passed |\n"
    )
    state = CHECKER["_mutation_table_state"](table)
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    completed = _run_check(worktree, _handback(tmp_path, table))

    assert state.observed_red is True
    assert state.red_message is True
    assert state.guarded_condition is True
    assert completed.returncode == 0


def test_odd_backticks_in_header_fall_back_to_separator_column_count(
    tmp_path: Path,
) -> None:
    table = (
        "| mutation ` | guarded `condition` | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | parser keeps header columns | "
        "1 failed AssertionError | 1 passed |\n"
    )
    state = CHECKER["_mutation_table_state"](table)
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    completed = _run_check(worktree, _handback(tmp_path, table))

    assert state.observed_red is True
    assert state.red_message is True
    assert state.guarded_condition is True
    assert completed.returncode == 0


def test_single_backtick_span_ignores_inner_double_backtick_run() -> None:
    cells = CHECKER["_table_cells"]("| mutation | `a``b|c` | green |", 3)

    assert cells == ["mutation", "`a``b|c`", "green"]


@pytest.mark.parametrize(
    "case",
    json.loads(OBSERVED_RED_FIXTURES.read_text(encoding="utf-8")),
    ids=lambda case: case["name"],
)
def test_recorded_failure_formats_are_observed_red(
    tmp_path: Path, case: dict[str, str]
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        f"| {case['mutation']} | failure format is observed | "
        f"{case['red']} | 1 passed |\n",
    )

    state = CHECKER["_mutation_table_state"](handback.read_text(encoding="utf-8"))
    completed = _run_check(worktree, handback)

    assert state.observed_red is True
    assert completed.returncode == 0


@pytest.mark.parametrize(
    "red_cell",
    (
        "FAIL  sample_case",
        "shell output<br>FAIL  sample_case",
        "`test output` — FAIL  sample_case",
    ),
)
def test_shell_suite_failure_is_observed_at_result_boundary(
    tmp_path: Path, red_cell: str
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        f"| changed branch | shell failure output is observed | {red_cell} | 1 passed |\n",
    )

    state = CHECKER["_mutation_table_state"](handback.read_text(encoding="utf-8"))
    completed = _run_check(worktree, handback)

    assert state.observed_red is True
    assert state.red_message is True
    assert completed.returncode == 0


def test_shell_suite_failure_mentioned_in_prose_is_not_observed(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | prose is not output | "
        "The shell suite may print FAIL  sample_case when it fails. | 1 passed |\n",
    )

    state = CHECKER["_mutation_table_state"](handback.read_text(encoding="utf-8"))
    completed = _run_check(worktree, handback)

    assert state.observed_red is False
    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr


@pytest.mark.parametrize(
    "red_cell",
    ("0 failed: none", "expected: failed: none"),
)
def test_lowercase_failed_detail_is_not_observed_red(
    tmp_path: Path, red_cell: str
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        f"| changed failure matcher | only pytest's capitalized detail is observed | "
        f"{red_cell} | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr


def test_capitalized_failed_detail_is_observed_red(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed exception branch | pytest failure detail is observed | "
        "Failed: DID NOT RAISE | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0


@pytest.mark.parametrize("red_cell", ("exit 0", "exit=0", "rc=0"))
def test_zero_exit_is_not_observed_red(tmp_path: Path, red_cell: str) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        f"| changed exit matcher | only nonzero status is observed | "
        f"{red_cell} | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr
    assert (
        "after <br>, or after a backticked result label (such as `RESULT`) "
        "followed by — or :, or ASSERTION FAILED"
    ) in " ".join(completed.stderr.split())


def test_standalone_did_not_raise_is_observed_red(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| removed exception | missing exception is observed | "
        "DID NOT RAISE | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0


def test_assertion_failed_is_observed_red_and_assertion_message(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed shell assertion | assertion failure is observed | "
        "ASSERTION FAILED: expected fixture | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    _assert_accepted(completed)


def test_accepted_assertion_failure_message_carries_the_whole_stderr() -> None:
    """A refusal reaches the failure message in full, past pytest's repr cut."""
    reason = "git_state_unreadable (" + "x" * 600 + " end-of-reason)"
    refused = subprocess.CompletedProcess(
        ["builder_return_check.py"], 2, "", f"refuse_builder_return: {reason}\n"
    )

    with pytest.raises(AssertionError) as raised:
        _assert_accepted(refused)

    assert f"refuse_builder_return: {reason}" in str(raised.value)
    assert "exited 2" in str(raised.value)


def test_even_backslash_pipe_remains_a_delimiter(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | RED | GREEN |\n"
        "| --- | --- | --- |\n"
        "| changed a\\\\|b branch | 1 failed | 2 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr


def test_absent_refusal_names_the_expected_shape(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(tmp_path, "No mutation evidence.\n")

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr
    assert str(handback) in completed.stderr
    assert "unfenced" in completed.stderr
    assert "mutation" in completed.stderr
    assert "RED" in completed.stderr
    assert "GREEN" in completed.stderr


def test_no_observed_red_refusal_names_the_expected_shape(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | RED | GREEN |\n"
        "| --- | --- | --- |\n"
        "| changed branch | 0 failed | 2 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr
    assert str(handback) in completed.stderr
    assert "RED cell" in completed.stderr
    assert "N failed" in completed.stderr
    assert "failure" in completed.stderr
    assert "FAIL:" in completed.stderr


@pytest.mark.parametrize(
    "red_cell",
    (
        "1 failure",
        "2 failures",
    ),
)
def test_summary_only_red_refuses_mutation_red_message_absent(
    tmp_path: Path, red_cell: str
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        f"| changed branch | summary-only RED must refuse | {red_cell} | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert (
        "refuse_builder_return: mutation_red_message_absent"
        in completed.stderr
    )
    assert "mutation_table_no_observed_red" not in completed.stderr
    assert "mutation_table_absent" not in completed.stderr


def test_bare_red_cell_is_not_observed_failure(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | bare status is insufficient | RED | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr


def test_lowercase_e_spacing_is_not_an_assertion_message(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | pytest marker stays case-sensitive | "
        "1 failed in 0.1s (see the  log) | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_red_message_absent" in completed.stderr


def test_red_message_refusal_names_the_expected_shape(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | assertion message required | 1 failure | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_red_message_absent" in completed.stderr
    assert str(handback) in completed.stderr
    assert "AssertionError" in completed.stderr
    assert "assert " in completed.stderr
    assert "Error:" in completed.stderr
    assert "E  " in completed.stderr


def test_assertion_marker_without_observed_red_still_refuses(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | message matcher is not observed RED | AssertionError: no counted failure | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr
    assert "mutation_red_message_absent" not in completed.stderr


@pytest.mark.parametrize(
    "marker",
    (
        "AssertionError: expected observed RED",
        "assert False",
        "Error: expected observed RED",
        "E  boom",
    ),
)
def test_each_assertion_marker_in_red_cell_passes(
    tmp_path: Path, marker: str
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        f"| changed branch | marker {marker} | 1 failed in 0.03s — {marker} | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


def test_missing_condition_column_refuses(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | RED | GREEN |\n"
        "| --- | --- | --- |\n"
        "| changed branch | 1 failed in 0.03s — AssertionError: expected observed RED | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_guarded_condition_absent" in completed.stderr
    assert "mutation_red_message_absent" not in completed.stderr
    assert "mutation_table_absent" not in completed.stderr
    assert "mutation_table_no_observed_red" not in completed.stderr


def test_empty_condition_cell_refuses(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch |  | 1 failed in 0.03s — AssertionError: expected observed RED | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_guarded_condition_absent" in completed.stderr


def test_precondition_header_is_not_a_condition_column(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | precondition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | not the condition column | 1 failed in 0.03s — AssertionError: expected observed RED | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_guarded_condition_absent" in completed.stderr


def test_condition_header_passes(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | bare condition header | 1 failed in 0.03s — AssertionError: expected observed RED | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert completed.stderr == ""


def test_guarded_condition_refusal_names_the_expected_shape(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | RED | GREEN |\n"
        "| --- | --- | --- |\n"
        "| changed branch | 1 failed in 0.03s — AssertionError: expected observed RED | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_guarded_condition_absent" in completed.stderr
    assert str(handback) in completed.stderr
    assert "guarded condition" in completed.stderr
    assert "condition" in completed.stderr


def test_handback_directory_concatenates_every_markdown_file(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback_dir = tmp_path / "handback"
    handback_dir.mkdir()
    (handback_dir / "a.md").write_text(
        "| mutation | RED | GREEN |\n"
        "| --- | --- | --- |\n"
        "| first probe | 0 failed | 2 passed |\n",
        encoding="utf-8",
    )
    (handback_dir / "z.md").write_text(VALID_TABLE, encoding="utf-8")

    completed = _run_check(worktree, handback_dir)

    assert completed.returncode == 0
    assert completed.stderr == ""


def test_missing_handback_refuses_unreadable(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "runtime.py")
    missing = tmp_path / "missing.md"

    completed = _run_check(worktree, missing)

    assert completed.returncode == 2
    assert completed.stderr.startswith(
        "refuse_builder_return: handback_unreadable ("
    )


def test_empty_handback_directory_refuses_unreadable(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "runtime.py")
    handback_dir = tmp_path / "handback"
    handback_dir.mkdir()

    completed = _run_check(worktree, handback_dir)

    assert completed.returncode == 2
    assert completed.stderr == (
        "refuse_builder_return: handback_unreadable "
        f"({handback_dir}: no *.md files)\n"
    )


def _linked_worktree(request: pytest.FixtureRequest, *, origin_main: bool = True) -> Path:
    """Build a real linked worktree; the launcher registers only those.

    It lives beside the repo rather than under /tmp, which the launcher
    refuses, and is removed when the test finishes. ``origin_main`` points
    ``refs/remotes/origin/main`` at the first commit, as in a real clone. The
    lane branch already carries one commit past that fork point, as a row's
    worktree does after its first round, so HEAD is never the merge base.
    """
    base = tempfile.TemporaryDirectory(prefix=".test-handback-lane-", dir=ROOT)
    request.addfinalizer(base.cleanup)
    real_git = shutil.which("git")
    assert real_git is not None
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_CONFIG_SYSTEM="/dev/null",
    )
    primary = Path(base.name).resolve() / "primary"
    primary.mkdir()
    linked = Path(base.name).resolve() / "wt"
    steps = [
        ["init", "-q", "-b", "main"],
        ["commit", "-q", "--allow-empty", "-m", "init"],
        ["worktree", "add", "-q", "-b", "lane", str(linked)],
    ]
    if origin_main:
        steps.append(["update-ref", "refs/remotes/origin/main", "HEAD"])
    for args in steps:
        subprocess.run(
            [real_git, "-C", str(primary), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            env=env,
        )
    subprocess.run(
        [real_git, "-C", str(linked), "commit", "-q", "--allow-empty", "-m", "an earlier commit on the lane branch"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        env=env,
    )
    return linked


def _declare_engine(folder: Path, config_home: Path) -> None:
    """Pin the lanes engine fixture in a scratch repository and declare it.

    The launcher asks the engine for its argv, so a launch needs a declaration; this
    one sits under the test's own config home and the machine's is never read.
    """
    sys.path.insert(0, str(ROOT / "scripts" / "tests"))
    from test_lane_engine_identity import declare_scratch_engine

    declare_scratch_engine(folder, config_home, guard_home=config_home.parent)


def _launch_env(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """PATH shims for one live lane-launch.sh call using the tracked argv checker.

    The codex shim runs ``LANE_HOOK`` (when set) as the lane's own work, and
    touches ``LANE_RAN`` (when set) once the lane runs.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    codex = bin_dir / "codex"
    codex.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *lane-probe*) echo "probe_exit=1"; echo "wt_probe_exit=1"; echo "common_probe_exit=1" ;;\n'
        "  *)\n"
        "    json_mode=0\n"
        '    while [ "$#" -gt 0 ]; do\n'
        '      if [ "$1" = --mode ] && [ "${2:-}" = json ]; then\n'
        "        json_mode=1\n"
        "        break\n"
        "      fi\n"
        "      shift\n"
        "    done\n"
        '    if [ "$json_mode" -eq 1 ]; then\n'
        '      [ -z "${LANE_RAN:-}" ] || : > "$LANE_RAN"\n'
        '      [ -z "${LANE_HOOK:-}" ] || sh "$LANE_HOOK" || exit 99\n'
        '      cat "$LANE_RESULT_FIXTURE"\n'
        "    else\n"
        '      echo "builder return"\n'
        "    fi\n"
        "    exit 0\n"
        "    ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    codex.chmod(0o755)
    omp = bin_dir / "omp"
    omp.write_text(
        "#!/bin/sh\n"
        'test "$1" = "models" && test "$2" = "--json" || exit 2\n'
        """printf '%s\\n' '{"models":[{"selector":"fixture/model","contextWindow":1}]}'\n""",
        encoding="utf-8",
    )
    omp.chmod(0o755)
    argv_log = tmp_path / "checker-argv.jsonl"
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env["CHECKER_ARGV_LOG"] = str(argv_log)
    env.pop("ROLL_HOOK", None)
    env["LANE_RESULT_FIXTURE"] = str(
        ROOT / "scripts" / "tests" / "fixtures" / "lane-result-completed.jsonl"
    )
    home = tmp_path / "engine-home"
    home.mkdir()
    env["HOME"] = str(home)
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    _declare_engine(tmp_path / "engine", home / ".config")
    return env, argv_log


def _launch_build(
    tmp_path: Path, lane_dir: Path, env: dict[str, str], *extra: str, round_: str = "1"
) -> subprocess.CompletedProcess[str]:
    brief = tmp_path / "brief.md"
    brief.write_text("brief\n", encoding="utf-8")
    scratch = tmp_path / "build-scratch"
    scratch.mkdir(exist_ok=True)
    result = scratch / ("run.out" if round_ == "1" else f"run-r{round_}.out")
    return subprocess.run(
        [LANE_LAUNCH, "--scratch", scratch, "--kind", "build", "--id", "DE22",
         "--return-check", str(ARGV_LOG_CHECKER),
         "--round", round_, *extra, lane_dir, "fixture/model", "low", brief, result],
        env=env, capture_output=True, text=True,
    )


def _row_record(tmp_path: Path) -> Path:
    """The row-level dispatch record lane-launch.sh reads and writes."""
    return tmp_path / "build-scratch" / "dispatch" / "DE22.base"


def _git_out(worktree: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(worktree), *args],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True,
    ).stdout.strip()


def test_lane_launch_records_the_base_before_the_lane_moves_main_and_origin_main(
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    """The lane commits, then moves both refs/heads/main and
    refs/remotes/origin/main to its HEAD. The checker still gets the merge
    base recorded before the lane ran, never the moved refs."""
    lane_dir = _linked_worktree(request)
    recorded_before = _git_out(lane_dir, "merge-base", "HEAD", "refs/remotes/origin/main")
    assert recorded_before != _git_out(lane_dir, "rev-parse", "HEAD")
    env, argv_log = _launch_env(tmp_path)
    lane_hook = tmp_path / "lane-hook.sh"
    lane_hook.write_text(
        "set -eu\n"
        f'git -C "{lane_dir}" -c user.name=t -c user.email=t@example.invalid '
        'commit -q --allow-empty -m "lane commit"\n'
        f'git -C "{lane_dir}" update-ref refs/remotes/origin/main HEAD\n'
        f'git -C "{lane_dir}" update-ref refs/heads/main HEAD\n',
        encoding="utf-8",
    )
    env["LANE_HOOK"] = str(lane_hook)
    env["GIT_CONFIG_GLOBAL"] = os.devnull

    build = _launch_build(tmp_path, lane_dir, env)

    assert build.returncode == 0, build.stderr
    head_after = _git_out(lane_dir, "rev-parse", "HEAD")
    assert head_after != recorded_before
    assert _git_out(lane_dir, "rev-parse", "refs/remotes/origin/main") == head_after
    assert _git_out(lane_dir, "rev-parse", "refs/heads/main") == head_after
    recorded = json.loads(argv_log.read_text(encoding="utf-8"))
    assert recorded[recorded.index("--base") + 1] == recorded_before
    assert _row_record(tmp_path).read_text(encoding="utf-8") == recorded_before + "\n"


def _moving_lane_hook(tmp_path: Path, lane_dir: Path) -> Path:
    """A lane that commits, then moves refs/heads/main and refs/remotes/origin/main to HEAD."""
    hook = tmp_path / "lane-hook.sh"
    hook.write_text(
        "set -eu\n"
        f'git -C "{lane_dir}" -c user.name=t -c user.email=t@example.invalid '
        'commit -q --allow-empty -m "lane commit"\n'
        f'git -C "{lane_dir}" update-ref refs/remotes/origin/main HEAD\n'
        f'git -C "{lane_dir}" update-ref refs/heads/main HEAD\n',
        encoding="utf-8",
    )
    return hook


def test_a_second_build_launch_of_a_row_reads_the_recorded_base_not_a_moved_ref(
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    """Round 1 records the base; its lane moves main and origin/main to its
    HEAD. Round 2 of the same row reads the record and never re-resolves."""
    lane_dir = _linked_worktree(request)
    fork = _git_out(lane_dir, "merge-base", "HEAD", "refs/remotes/origin/main")
    env, argv_log = _launch_env(tmp_path)
    env["LANE_HOOK"] = str(_moving_lane_hook(tmp_path, lane_dir))
    env["GIT_CONFIG_GLOBAL"] = os.devnull

    first = _launch_build(tmp_path, lane_dir, env)
    assert first.returncode == 0, first.stderr
    assert _git_out(lane_dir, "merge-base", "HEAD", "refs/remotes/origin/main") != fork
    second = _launch_build(tmp_path, lane_dir, env, round_="2")

    assert second.returncode == 0, second.stderr
    bases = [argv[argv.index("--base") + 1]
             for argv in map(json.loads, argv_log.read_text(encoding="utf-8").splitlines())]
    assert bases == [fork, fork]
    assert _row_record(tmp_path).read_text(encoding="utf-8") == fork + "\n"


def _launch_review(
    tmp_path: Path, lane_dir: Path, env: dict[str, str], *, kind: str = "review", round_: str = "1"
) -> subprocess.CompletedProcess[str]:
    """A review (or blind) launch of the same row, DE22, under the build's scratch."""
    brief = tmp_path / "review-brief.md"
    brief.write_text("review brief\n", encoding="utf-8")
    scratch = tmp_path / "build-scratch"
    scratch.mkdir(exist_ok=True)
    result = scratch / f"{kind}-r{round_}.json"
    return subprocess.run(
        [LANE_LAUNCH, "--scratch", scratch, "--kind", kind, "--id", "DE22",
         "--round", round_, lane_dir, "fixture/model", "low", brief, result],
        env=env, capture_output=True, text=True,
    )


@pytest.mark.parametrize("kind", ["review", "blind"])
def test_a_review_or_blind_launch_never_creates_the_row_record(
    tmp_path: Path,
    request: pytest.FixtureRequest,
    kind: str,
) -> None:
    """B1 (review) and B2 (blind)."""
    lane_dir = _linked_worktree(request)
    env, _argv_log = _launch_env(tmp_path)

    review = _launch_review(tmp_path, lane_dir, env, kind=kind)

    assert review.returncode == 0, review.stderr
    assert not _row_record(tmp_path).exists()
    assert not (tmp_path / "build-scratch" / "dispatch").exists()


def test_a_review_round_never_stands_in_for_the_first_build(
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    lane_dir = _linked_worktree(request)
    env, _argv_log = _launch_env(tmp_path)
    review = _launch_review(tmp_path, lane_dir, env)
    assert review.returncode == 0, review.stderr

    build = _launch_build(tmp_path, lane_dir, env, round_="2")

    assert build.returncode == 2, build.stderr
    assert "lane_launch_base_record_missing" in build.stderr
    assert not _row_record(tmp_path).exists()


def test_the_first_build_launch_after_a_review_still_records_the_fork(
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    lane_dir = _linked_worktree(request)
    fork = _git_out(lane_dir, "merge-base", "HEAD", "refs/remotes/origin/main")
    assert fork != _git_out(lane_dir, "rev-parse", "HEAD")
    env, argv_log = _launch_env(tmp_path)
    read_only_hook = tmp_path / "read-only-hook.sh"
    read_only_hook.write_text(
        "set -eu\n"
        f'git -C "{lane_dir}" status > /dev/null\n'
        f'git -C "{lane_dir}" log -1 > /dev/null\n',
        encoding="utf-8",
    )
    env["LANE_HOOK"] = str(read_only_hook)
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    review = _launch_review(tmp_path, lane_dir, env)
    assert review.returncode == 0, review.stderr

    build = _launch_build(tmp_path, lane_dir, env)

    assert build.returncode == 0, build.stderr
    assert _row_record(tmp_path).read_text(encoding="utf-8") == fork + "\n"
    recorded = json.loads(argv_log.read_text(encoding="utf-8"))
    assert recorded[recorded.index("--base") + 1] == fork


def test_a_later_build_launch_with_no_record_and_no_base_is_refused(
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    lane_dir = _linked_worktree(request)
    env, argv_log = _launch_env(tmp_path)
    lane_ran = tmp_path / "lane-ran"
    env["LANE_RAN"] = str(lane_ran)

    build = _launch_build(tmp_path, lane_dir, env, round_="2")

    assert build.returncode == 2, build.stderr
    assert "lane_launch_base_record_missing" in build.stderr
    assert not lane_ran.exists()
    assert not argv_log.exists()
    assert not _row_record(tmp_path).exists()


def test_an_explicit_base_is_checked_and_recorded_and_must_match_the_record(
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    lane_dir = _linked_worktree(request)
    fork = _git_out(lane_dir, "merge-base", "HEAD", "refs/remotes/origin/main")
    head = _git_out(lane_dir, "rev-parse", "HEAD")
    env, argv_log = _launch_env(tmp_path)
    for value, token in (("main", "lane_launch_base_invalid"), (fork[:12], "lane_launch_base_invalid"),
                         ("1234" * 10, "lane_launch_base_not_a_commit")):
        refused = _launch_build(tmp_path, lane_dir, env, "--base", value, round_="2")
        assert refused.returncode == 2, (value, refused.stderr)
        assert token in refused.stderr, (value, refused.stderr)
        assert not _row_record(tmp_path).exists()

    taken = _launch_build(tmp_path, lane_dir, env, "--base", fork, round_="2")

    assert taken.returncode == 0, taken.stderr
    assert _row_record(tmp_path).read_text(encoding="utf-8") == fork + "\n"
    conflict = _launch_build(tmp_path, lane_dir, env, "--base", head, round_="3")
    assert conflict.returncode == 2
    assert "lane_launch_base_conflict" in conflict.stderr
    assert [argv[argv.index("--base") + 1]
            for argv in map(json.loads, argv_log.read_text(encoding="utf-8").splitlines())] == [fork]


@pytest.mark.parametrize("damage", ["short", "two_lines", "symlink", "not_an_ancestor"])
def test_a_build_launch_refuses_a_record_it_cannot_use(
    tmp_path: Path,
    request: pytest.FixtureRequest,
    damage: str,
) -> None:
    lane_dir = _linked_worktree(request)
    fork = _git_out(lane_dir, "merge-base", "HEAD", "refs/remotes/origin/main")
    env, argv_log = _launch_env(tmp_path)
    record = _row_record(tmp_path)
    record.parent.mkdir(parents=True)
    if damage == "short":
        record.write_text(fork[:12] + "\n", encoding="utf-8")
    elif damage == "two_lines":
        record.write_text(fork + "\n" + fork + "\n", encoding="utf-8")
    elif damage == "symlink":
        (tmp_path / "elsewhere.base").write_text(fork + "\n", encoding="utf-8")
        record.symlink_to(tmp_path / "elsewhere.base")
    else:
        sibling = _git_out(lane_dir, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "commit-tree", fork + "^{tree}", "-m", "an unrelated root")
        record.write_text(sibling + "\n", encoding="utf-8")
    token = "lane_launch_base_not_ancestor" if damage == "not_an_ancestor" else "lane_launch_base_record_malformed"

    build = _launch_build(tmp_path, lane_dir, env)

    assert build.returncode == 2, build.stderr
    assert token in build.stderr
    assert not argv_log.exists()


def test_lane_launch_refuses_a_build_whose_base_does_not_resolve(
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    """No refs/remotes/origin/main: the build launch is refused by name before
    the lane starts, and the checker never runs. No other ref stands in."""
    lane_dir = _linked_worktree(request, origin_main=False)
    env, argv_log = _launch_env(tmp_path)
    lane_ran = tmp_path / "lane-ran"
    env["LANE_RAN"] = str(lane_ran)

    build = _launch_build(tmp_path, lane_dir, env)

    assert build.returncode == 2, build.stderr
    assert "lane_launch_base_unresolved" in build.stderr
    assert not lane_ran.exists()
    assert not argv_log.exists()


def test_lane_launch_passes_handback_only_to_build_checker(
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    lane_dir = _linked_worktree(request)
    env, argv_log = _launch_env(tmp_path)
    brief = tmp_path / "brief.md"
    build_scratch = tmp_path / "build-scratch"

    build = _launch_build(tmp_path, lane_dir, env)
    assert build.returncode == 0, build.stderr
    recorded = json.loads(argv_log.read_text(encoding="utf-8"))
    # The round is bound to the launch: the hand-back directory's pre-launch
    # snapshot and the HEAD recorded before the lane ran, never a date. The
    # gate's base is the merge base with origin/main recorded then too.
    launch_head = _git_out(lane_dir, "rev-parse", "HEAD")
    launch_base = _git_out(lane_dir, "merge-base", "HEAD", "refs/remotes/origin/main")
    assert launch_base != launch_head
    assert recorded == [
        str(lane_dir),
        "--handback",
        str(build_scratch / "handback" / "DE22-r1"),
        "--snapshot",
        str(build_scratch / ".handback-snapshot-DE22-build-r1.json"),
        "--round-base",
        launch_head,
        "--base",
        launch_base,
        "--lane-output",
        str(build_scratch / "run.out.output.md"),
    ]

    argv_log.write_text("", encoding="utf-8")
    review_scratch = tmp_path / "review-scratch"
    review_scratch.mkdir()
    review = subprocess.run(
        [
            LANE_LAUNCH,
            "--scratch",
            review_scratch,
            "--kind",
            "review",
            "--id",
            "DE22",
            "--round",
            "1",
            lane_dir,
            "fixture/model",
            "low",
            brief,
            review_scratch / "run.out",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert review.returncode == 0, review.stderr
    assert argv_log.read_text(encoding="utf-8") == ""

def test_result_label_must_be_whole_word_and_uppercase_still_match(tmp_path: Path) -> None:
    """Pin that the result label before FAIL: must be whole word (non-word-boundary substring does not qualify as label); prove uppercase labels still match (e.g. `STATUS`)."""

    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")

    # non-whole-word label must not trigger observed red (pins the \b)
    h1 = tmp_path / "h1"
    h1.mkdir()
    hb_bad = _handback(
        h1,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed label | whole word pin | `subresults` — FAIL: expected fixture to exist | 1 passed |\n",
    )
    completed = _run_check(worktree, hb_bad)
    assert completed.returncode != 0
    assert "mutation_table_no_observed_red" in completed.stderr

    # uppercase label must trigger observed red (still matches)
    h2 = tmp_path / "h2"
    h2.mkdir()
    hb_good = _handback(
        h2,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed label | uppercase prove | `STATUS` — FAIL: expected fixture to exist | 1 passed |\n",
    )
    completed = _run_check(worktree, hb_good)
    assert completed.returncode == 0
    assert completed.stderr == ""


@pytest.mark.parametrize("with_handback", [True, False], ids=["handback", "no_handback"])
def test_a_missing_base_refuses_base_not_supplied(tmp_path: Path, with_handback: bool) -> None:
    """A caller that passes no ``--base`` is refused before any verdict, even
    though ``main`` and ``origin/main`` both name the branch's fork point: no
    ref is read in its place. With the recorded base the same return passes."""
    worktree = _repo_with_branch_change(tmp_path, "package/runtime.py")
    subprocess.run(
        ["git", "-C", str(worktree), "update-ref", "refs/remotes/origin/main", "main"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True,
    )
    handback = _handback(tmp_path, "No mutation evidence.\n") if with_handback else None
    assert _run_check(worktree, handback).returncode == 0

    completed = _run_check(worktree, handback, base=None)

    assert completed.returncode == 2
    assert completed.stderr == (
        "refuse_builder_return: git_state_unreadable (base_not_supplied)\n"
    )


def test_assertion_free_test_path_change_requires_mutation_table(tmp_path: Path) -> None:
    """Test path change without an assertion line in the diff still requires a mutation table: the brief asked for tests, so the table is required regardless of whether an assertion line was added, removed, or merely commented."""
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "base\n")
    subprocess.run(["git", "-C", str(worktree), "checkout", "-b", "feature"], stdin=subprocess.DEVNULL, capture_output=True, check=True)
    _commit(worktree, "tests/test_feature.py", "# comment only change, nothing to prove\n")
    handback = _handback(tmp_path, "No mutation evidence.\n")
    completed = _run_check(worktree, handback)
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_test_bearing_brief_handback_without_table_refuses(tmp_path: Path) -> None:
    """The row's slice: a fixture hand-back from a test-bearing brief with no mutation table exits non-zero.

    A builder hands back from a brief that names tests (a test path appears in
    the diff) but supplies no mutation table — the same shape that previously
    slipped through the assertion-free exemption. The check now refuses with
    ``mutation_table_absent`` and names the hand-back path it read.
    """
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "base\n")
    subprocess.run(
        ["git", "-C", str(worktree), "checkout", "-b", "feature"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    _commit(worktree, "tests/test_new.py", "def test_x():\n    pass  # scaffolding only, no assertion\n")
    handback = _handback(tmp_path, "Hand-back prose, no table.\n")
    completed = _run_check(worktree, handback)
    assert completed.returncode == 2
    assert "refuse_builder_return: mutation_table_absent" in completed.stderr
    assert str(handback) in completed.stderr


def test_unittest_style_assert_only_requires_mutation_table(tmp_path: Path) -> None:
    """unittest-style only (self.assertEqual etc) triggers mutation table requirement."""
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "base\n")
    subprocess.run(["git", "-C", str(worktree), "checkout", "-b", "feature"], stdin=subprocess.DEVNULL, capture_output=True, check=True)
    _commit(worktree, "tests/test_unittest.py", "class TestX:\n    def test_y(self):\n        self.assertEqual(1, 1)\n")
    handback = _handback(tmp_path, "No mutation evidence.\n")
    completed = _run_check(worktree, handback)
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_pytest_raises_only_requires_mutation_table(tmp_path: Path) -> None:
    """pytest.raises only triggers mutation table requirement."""
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "base\n")
    subprocess.run(["git", "-C", str(worktree), "checkout", "-b", "feature"], stdin=subprocess.DEVNULL, capture_output=True, check=True)
    _commit(worktree, "tests/test_pytest_raises.py", "import pytest\n\n\ndef test_z():\n    with pytest.raises(ValueError):\n        raise ValueError('x')\n")
    handback = _handback(tmp_path, "No mutation evidence.\n")
    completed = _run_check(worktree, handback)
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_prod_file_assert_plus_comment_only_test_requires_mutation_table(tmp_path: Path) -> None:
    """A test-bearing diff whose only test-path change is comment-only requires the table even when a production file changes an assert; the brief's test-bearing half still needs evidence."""
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "base\n")
    subprocess.run(["git", "-C", str(worktree), "checkout", "-b", "feature"], stdin=subprocess.DEVNULL, capture_output=True, check=True)
    _commit(worktree, "src/prod.py", "def foo():\n    assert True  # prod assert does not count\n")
    _commit(worktree, "tests/test_comment.py", "# comment only change\n")
    handback = _handback(tmp_path, "No mutation evidence.\n")
    completed = _run_check(worktree, handback)
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_deleted_assert_line_only_requires_mutation_table(tmp_path: Path) -> None:
    """a test path that loses an assertion is not exempt: the table is required."""
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "base\n")
    _commit(worktree, "tests/test_deleted.py", "def test_old():\n    assert True\n")
    subprocess.run(["git", "-C", str(worktree), "checkout", "-b", "feature"], stdin=subprocess.DEVNULL, capture_output=True, check=True)
    _commit(worktree, "tests/test_deleted.py", "def test_old():\n    pass\n")
    handback = _handback(tmp_path, "No mutation evidence.\n")
    completed = _run_check(worktree, handback)
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_test_path_with_assert_in_filename_comment_only_requires_mutation_table(tmp_path: Path) -> None:
    """A test file whose PATH contains 'assert' but whose body is comment-only still requires the table: the filename is a path, not a verification statement."""
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "base\n")
    subprocess.run(["git", "-C", str(worktree), "checkout", "-b", "feature"], stdin=subprocess.DEVNULL, capture_output=True, check=True)
    _commit(worktree, "tests/test_assert_something.py", "# comment only change for file with special name but no verification statements added\n")
    handback = _handback(tmp_path, "No mutation evidence.\n")
    completed = _run_check(worktree, handback)
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def _feature_branch(tmp_path: Path) -> Path:
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "base\n")
    subprocess.run(["git", "-C", str(worktree), "checkout", "-b", "feature"], stdin=subprocess.DEVNULL, capture_output=True, check=True)
    return worktree


def _feature_branch_with_file(
    tmp_path: Path, relative: str, contents: str
) -> Path:
    worktree = _git_repo(tmp_path)
    _commit(worktree, relative, contents)
    subprocess.run(
        ["git", "-C", str(worktree), "checkout", "-b", "feature"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    return worktree


@pytest.mark.parametrize(
    "attributes",
    ["tests/* -diff\n", "*.py binary\n"],
)
def test_gitattributes_cannot_hide_added_assertion(tmp_path: Path, attributes: str) -> None:
    """a committed .gitattributes marking tests binary does not exempt an added assertion."""
    worktree = _feature_branch(tmp_path)
    _commit(worktree, ".gitattributes", attributes)
    _commit(worktree, "tests/test_hidden.py", "def test_x():\n    assert 1 == 1\n")
    completed = _run_check(worktree, _handback(tmp_path, "No mutation evidence.\n"))
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def _check_with_fake_git(tmp_path: Path, worktree: Path, on_diff: str) -> subprocess.CompletedProcess[str]:
    """Run the check with a git wrapper that runs ``on_diff`` instead of the content diff."""
    real_git = shutil.which("git")
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    wrapper = bindir / "git"
    wrapper.write_text(
        "#!/bin/sh\n"
        'for a in "$@"; do\n'
        f'  if [ "$a" = "--unified=0" ]; then {on_diff}; fi\n'
        "done\n"
        f'exec "{real_git}" "$@"\n'
    )
    wrapper.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return subprocess.run(
        [sys.executable, str(CHECK), str(worktree), "--base", _recorded_base(worktree),
         "--handback", str(_handback(tmp_path, "No mutation evidence.\n"))],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
    )


def test_binary_marker_for_test_path_fails_closed(tmp_path: Path) -> None:
    """a 'Binary files differ' diff for a test path is unknown, so the table is required."""
    worktree = _feature_branch(tmp_path)
    _commit(worktree, "tests/test_a.py", "# comment only\n")
    completed = _check_with_fake_git(
        tmp_path,
        worktree,
        "echo 'diff --git a/tests/test_a.py b/tests/test_a.py'; "
        "echo 'Binary files a/tests/test_a.py and b/tests/test_a.py differ'; exit 0",
    )
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_unparseable_hunk_line_for_test_path_fails_closed(tmp_path: Path) -> None:
    """a hunk line that is neither added nor removed is unknown, so the table is required."""
    worktree = _feature_branch(tmp_path)
    _commit(worktree, "tests/test_a.py", "# comment only\n")
    completed = _check_with_fake_git(
        tmp_path,
        worktree,
        "echo 'diff --git a/tests/test_a.py b/tests/test_a.py'; "
        "echo '@@ -1 +1 @@'; echo '?? garbled'; exit 0",
    )
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_unreadable_diff_is_refused_naming_git_state(tmp_path: Path) -> None:
    """when git cannot produce the content diff the refusal names git_state_unreadable, never a pass."""
    worktree = _feature_branch(tmp_path)
    _commit(worktree, "tests/test_a.py", "# comment only\n")
    completed = _check_with_fake_git(tmp_path, worktree, "echo boom >&2; exit 1")
    assert completed.returncode == 2
    assert "git_state_unreadable" in completed.stderr
    assert "mutation_table_absent" not in completed.stderr


def test_expect_call_requires_mutation_table(tmp_path: Path) -> None:
    """an added expect( call counts as an assertion."""
    worktree = _feature_branch(tmp_path)
    _commit(worktree, "tests/check.test.js", "it('x', () => {\n  expect(1).toBe(1);\n});\n")
    completed = _run_check(worktree, _handback(tmp_path, "No mutation evidence.\n"))
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


@pytest.mark.parametrize(
    "line",
    [
        "    with pytest.warns(UserWarning):\n        pass\n",
        "    pytest.fail('nope')\n",
        "    self.fail('nope')\n",
    ],
)
def test_more_assertion_forms_require_mutation_table(tmp_path: Path, line: str) -> None:
    """pytest.warns, pytest.fail and self.fail( count as assertions."""
    worktree = _feature_branch(tmp_path)
    _commit(worktree, "tests/test_forms.py", "def test_f(self):\n" + line)
    completed = _run_check(worktree, _handback(tmp_path, "No mutation evidence.\n"))
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_diff_header_path_is_not_scanned_as_content(tmp_path: Path) -> None:
    """A comment-only edit to tests/assert/test_a.py still requires the table: the diff header names 'assert' in the path, but the body is comment-only, and a test-bearing brief asks for verification regardless."""
    worktree = _git_repo(tmp_path)
    _commit(worktree, "keep.txt", "base\n")
    _commit(worktree, "tests/assert/test_a.py", "# one\n")
    subprocess.run(["git", "-C", str(worktree), "checkout", "-b", "feature"], stdin=subprocess.DEVNULL, capture_output=True, check=True)
    _commit(worktree, "tests/assert/test_a.py", "# two\n")
    completed = _run_check(worktree, _handback(tmp_path, "No mutation evidence.\n"))
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_added_line_starting_with_plus_plus_is_scanned(tmp_path: Path) -> None:
    """an added line that itself begins with ++ is still content and can add an assertion."""
    worktree = _feature_branch(tmp_path)
    _commit(worktree, "tests/test_pp.py", "++assert 1\n")
    completed = _run_check(worktree, _handback(tmp_path, "No mutation evidence.\n"))
    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def _feature_branch_with_config(tmp_path: Path, *config: tuple[str, str]) -> Path:
    """Like _feature_branch but sets fixture-repo git config before branching."""
    worktree = _git_repo(tmp_path)
    for key, value in config:
        subprocess.run(
            ["git", "-C", str(worktree), "config", key, value],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
        )
    _commit(worktree, "keep.txt", "base\n")
    subprocess.run(
        ["git", "-C", str(worktree), "checkout", "-b", "feature"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    return worktree


def test_color_ui_always_cannot_hide_added_assertion(tmp_path: Path) -> None:
    """With color.ui/color.diff = always, hunk and assertion lines stay scannable."""
    worktree = _feature_branch_with_config(
        tmp_path, ("color.ui", "always"), ("color.diff", "always")
    )
    _commit(worktree, "tests/test_color.py", "def test_x():\n    assert True\n")
    handback = _handback(tmp_path, "No mutation evidence.\n")

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_rename_off_tests_path_requires_mutation_table(tmp_path: Path) -> None:
    """A renamed test file whose new name is not a test path still requires the table.

    With rename detection (git's default), ``git diff --name-only``
    collapses the pair to the new path alone, so the deleted test path
    would vanish from the scan unless --no-renames pins the branch listing
    (``_branch_paths``) as well.
    """
    worktree = _git_repo(tmp_path)
    for key, value in (("diff.renames", "true"),):
        subprocess.run(
            ["git", "-C", str(worktree), "config", key, value],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
        )
    _commit(worktree, "keep.txt", "base\n")
    _commit(worktree, "tests/test_renamed.py", "def test_x():\n    assert True\n")
    subprocess.run(
        ["git", "-C", str(worktree), "checkout", "-b", "feature"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    (worktree / "other").mkdir()
    subprocess.run(
        ["git", "-C", str(worktree), "mv", "tests/test_renamed.py", "other/o.py"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "commit", "-m", "rename out of tests"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    handback = _handback(tmp_path, "No mutation evidence.\n")

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_rename_within_tests_requires_mutation_table(tmp_path: Path) -> None:
    """A rename between two test paths still exposes the removed assertions.

    With rename detection (git's default), the content diff would show a
    100% rename pair (no hunk bodies at all), so --no-renames must pin the
    assertion diff itself, not only the branch listing.
    """
    worktree = _git_repo(tmp_path)
    for key, value in (("diff.renames", "true"),):
        subprocess.run(
            ["git", "-C", str(worktree), "config", key, value],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
        )
    _commit(worktree, "keep.txt", "base\n")
    _commit(worktree, "tests/test_renamed.py", "def test_x():\n    assert True\n")
    subprocess.run(
        ["git", "-C", str(worktree), "checkout", "-b", "feature"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    (worktree / "tests" / "renamed").mkdir(parents=True)
    subprocess.run(
        ["git", "-C", str(worktree), "mv",
         "tests/test_renamed.py", "tests/renamed/test_new.py"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "commit", "-m", "rename within tests"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    handback = _handback(tmp_path, "No mutation evidence.\n")

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_pytest_one_space_e_marker_is_an_assertion_message(tmp_path: Path) -> None:
    """pytest's collapsed failure cell `E max reached` (one space) counts."""
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | pytest one-space E cell is accepted | "
        "1 failed in 0.10s — E max reached | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert "mutation_red_message_absent" not in completed.stderr
    assert completed.stderr == ""


@pytest.mark.parametrize(
    "red_cell",
    (
        "`E   httpx.ReadTimeout: timed out` — 1 failed in 0.10s",
        "1 failed in 0.10s<br>`E   httpx.ReadTimeout: timed out`",
        "1 failed in 0.10s — `E   httpx.ReadTimeout: timed out`",
    ),
)
def test_backticked_pytest_e_marker_is_an_assertion_message(
    tmp_path: Path, red_cell: str
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        f"| changed branch | backticked pytest E line is accepted | {red_cell} | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0, completed.stderr
    assert "mutation_red_message_absent" not in completed.stderr


def test_unanchored_e_in_prose_still_refuses(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | prose tail is not pytest output | "
        "1 failed in 0.1s — SOME CASE | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_red_message_absent" in completed.stderr


def test_prose_tail_after_separator_is_not_an_assertion_message(
    tmp_path: Path,
) -> None:
    """A capital E inside prose after the — separator does not count.

    An unanchored ``E {1,2}`` would satisfy `E {1,2}` on "SOME CASE",
    which would let this table pass without a verbatim failure message.
    """
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | no bare E-in-prose tail is accepted | "
        "1 failed in 0.1s — SOME CASE | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_red_message_absent" in completed.stderr


def test_start_of_cell_and_br_anchored_e_markers_are_accepted(
    tmp_path: Path,
) -> None:
    """Anchored E markers still count at cell start and after <br>."""
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | anchored E cells are accepted | "
        "E expected 1 == 2<br>E expected 2 == 3<br>1 failed in 0.10s | "
        "1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0
    assert "mutation_red_message_absent" not in completed.stderr
    assert completed.stderr == ""


def test_cut_down_rule_in_markdown_is_refused(tmp_path: Path) -> None:
    """A Markdown rule shortened to its prefix plus U+2026 is refused."""
    worktree = _feature_branch_with_file(
        tmp_path,
        "skills/orchestrate/SKILL.md",
        "Never push without a reviewed fast-forward.\n",
    )
    _commit(
        worktree,
        "skills/orchestrate/SKILL.md",
        "Never push without\u2026\n",
    )

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert "truncated_rule_ellipsis" in completed.stderr
    assert "skills/orchestrate/SKILL.md" in completed.stderr


def test_cut_down_python_string_is_refused(tmp_path: Path) -> None:
    """A Python string shortened to its prefix plus U+2026 is refused."""
    worktree = _feature_branch_with_file(
        tmp_path,
        "package/policy.py",
        'RULES = [\n    "never push without a reviewed fast-forward",\n]\n',
    )
    _commit(
        worktree,
        "package/policy.py",
        'RULES = [\n    "never push without\u2026",\n]\n',
    )

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert "truncated_rule_ellipsis" in completed.stderr
    assert "package/policy.py" in completed.stderr


def test_cut_down_lines_in_different_hunks_are_accepted(tmp_path: Path) -> None:
    """Removed lines cannot match ellipsis additions from a later hunk."""
    worktree = _feature_branch_with_file(
        tmp_path,
        "policy.txt",
        "abcdefghLONG\nunchanged one\nunchanged two\nstatus is complete\n",
    )
    _commit(
        worktree,
        "policy.txt",
        "replacement\nunchanged one\nunchanged two\nabcdefgh\u2026\n",
    )

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


def test_seven_character_truncation_prefix_is_accepted(tmp_path: Path) -> None:
    """Seven characters do not meet the truncation prefix minimum."""
    worktree = _feature_branch_with_file(
        tmp_path, "policy.txt", "1234567LONG\n"
    )
    _commit(worktree, "policy.txt", "1234567\u2026\n")

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


def test_eight_character_truncation_prefix_is_refused(tmp_path: Path) -> None:
    """Eight characters meet the truncation prefix minimum."""
    worktree = _feature_branch_with_file(
        tmp_path, "policy.txt", "12345678LONG\n"
    )
    _commit(worktree, "policy.txt", "12345678\u2026\n")

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert "truncated_rule_ellipsis" in completed.stderr


def test_equal_length_removed_line_is_accepted(tmp_path: Path) -> None:
    """The removed line must be longer than the ellipsis prefix."""
    worktree = _feature_branch_with_file(
        tmp_path, "policy.txt", "abcdefgh\n"
    )
    _commit(worktree, "policy.txt", "abcdefgh\u2026\n")

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


def test_multibyte_prefix_uses_character_count_and_is_refused(
    tmp_path: Path,
) -> None:
    """Eight multibyte characters meet the character-count minimum."""
    prefix = "\u754c" * 8
    worktree = _feature_branch_with_file(
        tmp_path, "policy.txt", f"{prefix}LONG\n"
    )
    _commit(worktree, "policy.txt", f"{prefix}\u2026\n")

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert "truncated_rule_ellipsis" in completed.stderr


def test_crlf_truncation_is_refused(tmp_path: Path) -> None:
    """CRLF content is normalized without changing truncation matching."""
    worktree = _feature_branch_with_file(
        tmp_path, "policy.txt", "abcdefghLONG\r\n"
    )
    _commit(worktree, "policy.txt", "abcdefgh\u2026\r\n")

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert "truncated_rule_ellipsis" in completed.stderr


def test_renamed_and_cut_down_file_is_refused(tmp_path: Path) -> None:
    """Rename detection keeps removed and added lines in the same hunk."""
    original = (
        "Policy heading\n"
        "Never push without a reviewed fast-forward.\n"
        "Keep the branch current.\n"
        "Record verification evidence.\n"
        "Use a plain push.\n"
    )
    worktree = _feature_branch_with_file(tmp_path, "policy.txt", original)
    subprocess.run(
        ["git", "-C", str(worktree), "mv", "policy.txt", "renamed-policy.txt"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    _commit(
        worktree,
        "renamed-policy.txt",
        original.replace(
            "Never push without a reviewed fast-forward.",
            "Never push without\u2026",
        ),
    )

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert "truncated_rule_ellipsis" in completed.stderr
    assert "renamed-policy.txt" in completed.stderr


def test_unicode_line_separator_before_ellipsis_is_refused(
    tmp_path: Path,
) -> None:
    """U+2028 inside a physical diff line does not split that line."""
    prefix = "abcd\u2028efgh"
    worktree = _feature_branch_with_file(
        tmp_path, "policy.txt", f"{prefix}LONG\n"
    )
    _commit(worktree, "policy.txt", f"{prefix}\u2026\n")

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert "truncated_rule_ellipsis" in completed.stderr


def test_ascii_three_dots_are_accepted(tmp_path: Path) -> None:
    """ASCII dots are not the U+2026 truncation marker."""
    worktree = _feature_branch_with_file(
        tmp_path, "policy.txt", "abcdefghLONG\n"
    )
    _commit(worktree, "policy.txt", "abcdefgh...\n")

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


@pytest.mark.parametrize(
    "relative",
    ("agents/overview.md", "seat-cards/roll.md"),
)
def test_new_markdown_prose_ellipsis_is_accepted(
    tmp_path: Path, relative: str
) -> None:
    """New prose carrying U+2026 has no removed counterpart to truncate."""
    worktree = _feature_branch(tmp_path)
    _commit(worktree, relative, "Loading\u2026 please wait.\n")

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


def test_unrelated_replacement_ellipsis_is_accepted(tmp_path: Path) -> None:
    """An added U+2026 prefix unrelated to the removed line is accepted."""
    worktree = _feature_branch_with_file(
        tmp_path,
        "package/ui.py",
        'STATUS_LABEL = "Ready for the next operation"\n',
    )
    _commit(worktree, "package/ui.py", 'STATUS_LABEL = "Loading\u2026"\n')

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


def test_invalid_utf8_binary_diff_returns_verdict(tmp_path: Path) -> None:
    """A forced text diff of binary bytes must still produce a verdict."""
    worktree = _feature_branch(tmp_path)
    binary = worktree / "image.bin"
    binary.write_bytes(b"\x00\xff\xfe\n")
    subprocess.run(
        ["git", "-C", str(worktree), "add", "image.bin"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "commit", "-m", "fixture: binary"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True,
    )

    completed = _run_check(worktree, _handback(tmp_path, "No mutation evidence.\n"))

    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""


def test_magic_prefix_test_path_requires_mutation_table(tmp_path: Path) -> None:
    """A leading colon in a path must not become Git pathspec magic."""
    worktree = _feature_branch(tmp_path)
    test_path = worktree / ":" / "tests" / "test_a.py"
    test_path.parent.mkdir(parents=True)
    test_path.write_text("def test_x():\n    assert True\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(worktree), "--literal-pathspecs", "add", "-A"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "commit", "-m", "fixture: colon path"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True,
    )

    completed = _run_check(worktree, _handback(tmp_path, "No mutation evidence.\n"))

    assert completed.returncode == 2, completed.stderr
    assert "mutation_table_absent" in completed.stderr


def test_literal_newline_in_red_cell_is_accepted(tmp_path: Path) -> None:
    """A valid hand-back whose RED cell uses a literal \\n is accepted."""
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| remove normalization | literal newline line break is observed | "
        "`1 failed in 0.03s`\\nFAIL: test_feature.py::test_case | 1 passed in 0.01s |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""


def test_new_python_ellipsis_is_accepted(tmp_path: Path) -> None:
    """A new Python docstring and UI string have no removed counterpart."""
    worktree = _feature_branch(tmp_path)
    _commit(
        worktree,
        "package/ui.py",
        '"""User interface helpers for status display…"""\n\n'
        'STATUS_LABEL = "Loading\u2026"\n',
    )
    handback = _handback(tmp_path, "No mutation evidence.\n")

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


def test_handback_describing_ellipsis_rule_is_accepted(tmp_path: Path) -> None:
    """A valid hand-back may describe the U+2026 truncation rule."""
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "## Summary\n\n"
        "Replaced the truncation rule so `…` in descriptive prose is accepted.\n\n"
        "| # | mutation | targeted test | guarded condition | verbatim RED | verbatim GREEN |\n"
        "|---|---|---|---|---|---|\n"
        "| 1 | Scan hand-back prose for rule descriptions containing `…` | "
        "test_handback_describing_ellipsis_rule_is_accepted | "
        "hand-back prose is not source truncation | "
        "1 failed in 0.10s<br>AssertionError: rule text containing … was refused | "
        "1 passed in 0.10s |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


def test_red_cell_with_no_failure_line_is_refused(tmp_path: Path) -> None:
    """A RED cell with no failure line at all is refused."""
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | condition present | `1 failed in 0.03s (see log)` | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "mutation_red_message_absent" in completed.stderr


def _table_with_red(red_cell: str, green_cell: str = "1 passed in 0.02s") -> str:
    return (
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        f"| changed branch | runner form | {red_cell} | {green_cell} |\n"
    )


def _run_table(tmp_path: Path, table: str) -> subprocess.CompletedProcess[str]:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    return _run_check(worktree, _handback(tmp_path, table))


@pytest.mark.parametrize(
    "red_cell",
    (
        "1 failed in 0.05s — AssertionError: mismatch",
        "FAILED tests/test_x.py::test_a - assert 1 == 2",
    ),
)
def test_pytest_forms_unchanged_are_accepted(tmp_path: Path, red_cell: str) -> None:
    completed = _run_table(tmp_path, _table_with_red(red_cell))

    assert completed.returncode == 0, completed.stderr


def test_bun_red_with_fail_line_is_accepted(tmp_path: Path) -> None:
    red = "(fail) math.test.ts > add<br> 1 fail<br>Ran 1 tests across 1 files."
    completed = _run_table(tmp_path, _table_with_red(red, "0 fail<br>2 pass"))

    assert completed.returncode == 0, completed.stderr


def test_bun_fail_count_alone_has_no_assertion_message(tmp_path: Path) -> None:
    red = " 1 fail<br>Ran 1 tests across 1 files."
    completed = _run_table(tmp_path, _table_with_red(red))

    assert completed.returncode == 2
    assert "mutation_red_message_absent" in completed.stderr


def test_bun_fail_marker_alone_is_not_observed_red(tmp_path: Path) -> None:
    completed = _run_table(tmp_path, _table_with_red("(fail) math.test.ts > add"))

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr


def test_bun_zero_fail_is_not_observed_red(tmp_path: Path) -> None:
    completed = _run_table(tmp_path, _table_with_red(" 0 fail<br> 2 pass"))

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr


def test_vitest_red_is_accepted(tmp_path: Path) -> None:
    red = "`Tests  1 failed | 2 passed` — AssertionError: expected 1 to be 2"
    completed = _run_table(tmp_path, _table_with_red(red, "Tests  3 passed (3)"))

    assert completed.returncode == 0, completed.stderr


def test_vitest_zero_failed_is_not_observed_red(tmp_path: Path) -> None:
    completed = _run_table(
        tmp_path, _table_with_red("Tests  0 failed | 3 passed — AssertionError: x")
    )

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr


def test_shell_suite_red_is_accepted(tmp_path: Path) -> None:
    red = "AssertionError: suite mismatch<br>passed=1 failed=1"
    completed = _run_table(tmp_path, _table_with_red(red, "passed=2 failed=0"))

    assert completed.returncode == 0, completed.stderr


def test_shell_suite_zero_failed_is_not_observed_red(tmp_path: Path) -> None:
    completed = _run_table(
        tmp_path, _table_with_red("passed=2 failed=0 — AssertionError: x")
    )

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr


@pytest.mark.parametrize("red_cell", ("exit 1", "exit code 2", "rc=1", "(exit 2)"))
def test_bare_exit_cell_without_assertion_message_is_refused(
    tmp_path: Path, red_cell: str
) -> None:
    completed = _run_table(tmp_path, _table_with_red(red_cell))

    assert completed.returncode == 2
    assert "mutation_red_message_absent" in completed.stderr


_KEPT_ELLIPSIS_OLD = "Gated OMP builder form \u2026 `codex sandbox -- omp -p` old tail\n"
_KEPT_ELLIPSIS_NEW = "Gated OMP builder form \u2026 `codex sandbox -- omp -p` new tail\n"


def test_kept_ellipsis_with_changed_tail_is_accepted(tmp_path: Path) -> None:
    """The removed line already holds the same prefix and U+2026; only the tail changed."""
    worktree = _feature_branch_with_file(
        tmp_path, "card.md", _KEPT_ELLIPSIS_OLD
    )
    _commit(worktree, "card.md", _KEPT_ELLIPSIS_NEW)

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


def test_new_cut_beside_a_kept_ellipsis_is_still_refused(tmp_path: Path) -> None:
    """A kept ellipsis in the hunk does not excuse a real cut in the same hunk."""
    worktree = _feature_branch_with_file(
        tmp_path,
        "card.md",
        _KEPT_ELLIPSIS_OLD + "Never push without a reviewed fast-forward.\n",
    )
    _commit(
        worktree,
        "card.md",
        _KEPT_ELLIPSIS_NEW + "Never push without\u2026\n",
    )

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert completed.stderr.count("truncated_rule_ellipsis") == 1
    assert "Never push without\u2026" in completed.stderr
    assert "Gated OMP builder form" not in completed.stderr


def test_ellipsis_cut_of_a_longer_line_without_ellipsis_is_refused(
    tmp_path: Path,
) -> None:
    """The removed line has the prefix but no U+2026 at that position: a real cut."""
    worktree = _feature_branch_with_file(
        tmp_path, "card.md", "Gated OMP builder form is codex sandbox -- omp -p\n"
    )
    _commit(worktree, "card.md", "Gated OMP builder form\u2026\n")

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert "truncated_rule_ellipsis" in completed.stderr


_KEPT_RULE_OLD = "Never push\u2026 without a reviewed fast-forward.\n"


@pytest.mark.parametrize(
    "new_line",
    (
        "Never push\u2026\n",
        "Never push\u2026   \n",
        "Never\tpush\u2026\t\n",
    ),
)
def test_kept_ellipsis_truncating_the_removed_tail_is_refused(
    tmp_path: Path, new_line: str
) -> None:
    """The prefix and U+2026 are kept, but the added line is a strict prefix of the removed rule."""
    worktree = _feature_branch_with_file(tmp_path, "card.md", _KEPT_RULE_OLD)
    _commit(worktree, "card.md", new_line)

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert "truncated_rule_ellipsis" in completed.stderr


def test_tail_replacement_after_a_kept_ellipsis_is_accepted(
    tmp_path: Path,
) -> None:
    """Same prefix and U+2026, non-empty differing text after the ellipsis."""
    worktree = _feature_branch_with_file(tmp_path, "card.md", _KEPT_RULE_OLD)
    _commit(
        worktree, "card.md", "Never push\u2026 without a signed fast-forward.\n"
    )

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


def test_card_line_with_later_ellipses_and_changed_tail_is_accepted(
    tmp_path: Path,
) -> None:
    """The ROLL card line: text after the first U+2026 changed, ellipses kept."""
    worktree = _feature_branch_with_file(
        tmp_path,
        "card.md",
        "Gated OMP builder form: `codex sandbox \u2026 -- omp -p \u2026` old tail\n",
    )
    _commit(
        worktree,
        "card.md",
        "Gated OMP builder form: `codex sandbox \u2026 -- omp -p \u2026` new tail\n",
    )

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


def test_whitespace_only_change_to_a_kept_ellipsis_line_is_accepted(
    tmp_path: Path,
) -> None:
    """An unchanged line that only moved indentation is intact, not truncated."""
    worktree = _feature_branch_with_file(tmp_path, "card.md", _KEPT_RULE_OLD)
    _commit(worktree, "card.md", "  " + _KEPT_RULE_OLD)

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


@pytest.mark.parametrize(
    "new_line",
    (
        "Never  push…\n",
        "Never\tpush…   \n",
        "  Never push \t …  \n",
    ),
)
def test_whitespace_change_with_a_deleted_suffix_is_refused(
    tmp_path: Path, new_line: str
) -> None:
    """Changing whitespace while deleting the suffix is still a truncation."""
    worktree = _feature_branch_with_file(tmp_path, "card.md", _KEPT_RULE_OLD)
    _commit(worktree, "card.md", new_line)

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert "truncated_rule_ellipsis" in completed.stderr


@pytest.mark.parametrize(
    "new_line",
    (
        "Never push…\twithout\ta reviewed\tfast-forward.\n",
        "Never push… without a reviewed fast-forward. \n",
        "Never push…  without   a reviewed fast-forward.\n",
    ),
)
def test_whitespace_only_change_with_the_full_text_kept_is_accepted(
    tmp_path: Path, new_line: str
) -> None:
    """Tabs, runs of spaces or a trailing space alone keep the line intact."""
    worktree = _feature_branch_with_file(tmp_path, "card.md", _KEPT_RULE_OLD)
    _commit(worktree, "card.md", new_line)

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


@pytest.mark.parametrize(
    ("old_line", "new_line"),
    (
        (_KEPT_RULE_OLD, "Never  push\u2026\n"),
        (_KEPT_RULE_OLD, "Never\tpush\u2026\n"),
        (_KEPT_RULE_OLD, "  Never \t push \u2026  \n"),
        (
            "Never  push\u2026 without a reviewed fast-forward.\n",
            "Never push\u2026\n",
        ),
        (
            "Never\tpush\u2026 without a reviewed fast-forward.\n",
            "Never push\u2026\n",
        ),
    ),
)
def test_whitespace_change_in_the_prefix_with_a_deleted_suffix_is_refused(
    tmp_path: Path, old_line: str, new_line: str
) -> None:
    """Whitespace differences inside the prefix cannot hide a truncation."""
    worktree = _feature_branch_with_file(tmp_path, "card.md", old_line)
    _commit(worktree, "card.md", new_line)

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert "truncated_rule_ellipsis" in completed.stderr
    assert "Never" in completed.stderr


@pytest.mark.parametrize(
    ("old_line", "new_line"),
    (
        (_KEPT_RULE_OLD, "Never  push\u2026 without a reviewed fast-forward.\n"),
        (_KEPT_RULE_OLD, "Never\tpush\u2026 without a reviewed fast-forward.\n"),
        (_KEPT_RULE_OLD, "  Never \t push \u2026 without a reviewed fast-forward.  \n"),
        (
            "Never  push\u2026 without a reviewed fast-forward.\n",
            "Never push\u2026 without a reviewed fast-forward.\n",
        ),
    ),
)
def test_whitespace_only_change_in_the_prefix_with_the_tail_kept_is_accepted(
    tmp_path: Path, old_line: str, new_line: str
) -> None:
    """A prefix that differs only in whitespace, with the tail intact, is not a cut."""
    worktree = _feature_branch_with_file(tmp_path, "card.md", old_line)
    _commit(worktree, "card.md", new_line)

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


@pytest.mark.parametrize(
    ("old_line", "new_line"),
    (
        # Normalized prefix "abc d" (5 characters); raw prefix is 8.
        ("abc    dLONG rule\n", "abc    d\u2026 tail\n"),
        # Normalized prefix "abc def" (7 characters); raw prefix is 10.
        ("abc    defLONG rule\n", "abc    def\u2026 tail\n"),
    ),
)
def test_prefix_under_the_minimum_once_normalized_is_accepted(
    tmp_path: Path, old_line: str, new_line: str
) -> None:
    """The eight-character minimum is measured after whitespace is collapsed."""
    worktree = _feature_branch_with_file(tmp_path, "card.md", old_line)
    _commit(worktree, "card.md", new_line)

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


def test_prefix_of_exactly_the_minimum_once_normalized_is_still_checked(
    tmp_path: Path,
) -> None:
    """A prefix that normalizes to eight characters meets the minimum."""
    worktree = _feature_branch_with_file(
        tmp_path, "card.md", "abc    defgLONG rule\n"
    )
    _commit(worktree, "card.md", "abc    defg\u2026\n")

    completed = _run_check(
        worktree, _handback(tmp_path, "No mutation evidence.\n")
    )

    assert completed.returncode == 2
    assert "truncated_rule_ellipsis" in completed.stderr


@pytest.mark.parametrize(
    "relative",
    ("test-feature.sh", "scripts/tests/test-feature.sh"),
)
def test_committed_shell_test_change_passes_and_is_not_a_malformed_json_refusal(
    tmp_path: Path, relative: str
) -> None:
    """A shell test change is never refused by file type, and never exits 81.

    The check refuses with exit 2 only; exit 81 belongs to lane_result's
    malformed-JSON refusal. A top-level shell test is reported UNCHECKED; one
    under tests/ needs the mutation table like any other test.
    """
    worktree = _repo_with_branch_change(tmp_path, relative)
    handback = _handback(tmp_path, VALID_TABLE)

    completed = _run_check(worktree, handback)

    assert completed.returncode == 0, completed.stderr
    assert "refuse_builder_return" not in completed.stderr
    assert "lane_return_malformed_json" not in completed.stderr


# --- EOR14: every ellipsis of an added line is checked (rules (a) and (b)) ---

_CARD_OLD = (
    "Gated OMP builder form: dispatch through `scripts/roll-queue.sh`, whose "
    "pool-gate target is `codex sandbox \u2026 -- omp -p \u2026 < /dev/null`; "
    "never reconstruct its wrapper (see the old note)\n"
)
_CARD_HEAD = (
    "Gated OMP builder form: dispatch through `scripts/roll-queue.sh`, whose "
    "pool-gate target is `codex sandbox "
)


def _ellipsis_verdict(
    tmp_path: Path, old_line: str, new_line: str
) -> subprocess.CompletedProcess[str]:
    worktree = _feature_branch_with_file(tmp_path, "card.md", old_line)
    _commit(worktree, "card.md", new_line)
    return _run_check(worktree, _handback(tmp_path, "No mutation evidence.\n"))


def test_card_edit_dropping_trailing_text_after_kept_ellipses_is_accepted(
    tmp_path: Path,
) -> None:
    """The ellipses are the original command placeholder; only a note was dropped."""
    new_line = _CARD_OLD.replace(" (see the old note)", "")

    completed = _ellipsis_verdict(tmp_path, _CARD_OLD, new_line)

    assert completed.returncode == 0, completed.stderr
    assert "truncated_rule_ellipsis" not in completed.stderr


def test_cut_that_does_not_end_at_an_ellipsis_is_not_this_checks_concern(
    tmp_path: Path,
) -> None:
    """Ticket rule: only a cut made at an ellipsis is refused as a truncation."""
    completed = _ellipsis_verdict(
        tmp_path,
        "Never push\u2026 without a reviewed fast-forward.\n",
        "Never push\u2026 without a reviewed\n",
    )

    assert completed.returncode == 0, completed.stderr


def test_real_truncation_at_a_real_text_position_is_still_refused(
    tmp_path: Path,
) -> None:
    completed = _ellipsis_verdict(
        tmp_path,
        "Never push without a reviewed fast-forward.\n",
        "Never push without\u2026\n",
    )

    assert completed.returncode == 2
    assert "refuse_builder_return: truncated_rule_ellipsis" in completed.stderr


def test_card_line_cut_to_end_at_a_shared_ellipsis_is_refused(
    tmp_path: Path,
) -> None:
    """Rule (b): the added line ends at the shared ellipsis, the removed one goes on."""
    completed = _ellipsis_verdict(tmp_path, _CARD_OLD, _CARD_HEAD + "\u2026\n")

    assert completed.returncode == 2
    assert "refuse_builder_return: truncated_rule_ellipsis" in completed.stderr


def test_removed_line_with_a_later_ellipsis_than_the_added_line_is_refused(
    tmp_path: Path,
) -> None:
    """The added line's second ellipsis sits where the removed line has real text."""
    completed = _ellipsis_verdict(
        tmp_path,
        "Gated form: \u2026 then `codex sandbox -- omp -p \u2026 < /dev/null`\n",
        "Gated form: \u2026 then `codex sandbox -- omp\u2026\n",
    )

    assert completed.returncode == 2
    assert "refuse_builder_return: truncated_rule_ellipsis" in completed.stderr


# --- EOR26: runner summary lines in a RED cell ---


@pytest.mark.parametrize(
    "red_cell",
    (
        "1 failed in 0.55s",
        "2 failed, 1 passed in 0.55s",
        "1 passed, 1 error in 1.20s (0:00:01)",
        "`1 failed in 0.03s`",
        "===== 2 failed, 1 passed in 0.1s =====",
        "Ran 1 test<br>1 failed in 0.03s",
    ),
)
def test_pytest_summary_line_alone_is_accepted(
    tmp_path: Path, red_cell: str
) -> None:
    completed = _run_table(tmp_path, _table_with_red(red_cell))

    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize(
    "red_cell",
    (
        "1 failed in 0.1s (see the log)",
        "the run printed 1 failed in 0.1s",
        "`1 failed in 0.1s",
        "===== 1 failed in 0.1s ==",
        "1 failed in 0.1",
        "1 failed in",
        "1 failure",
    ),
)
def test_prose_wrapped_or_unpaired_summary_is_still_refused(
    tmp_path: Path, red_cell: str
) -> None:
    completed = _run_table(tmp_path, _table_with_red(red_cell))

    assert completed.returncode == 2
    assert "mutation_red_message_absent" in completed.stderr


@pytest.mark.parametrize(
    "red_cell",
    ("0 failed in 0.1s", "0 failed, 3 passed in 0.1s", "RESULT: 0 TESTS FAILED"),
)
def test_zero_count_runner_summary_is_not_observed_red(
    tmp_path: Path, red_cell: str
) -> None:
    completed = _run_table(tmp_path, _table_with_red(red_cell))

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr


def test_unittest_failed_verdict_line_is_accepted(tmp_path: Path) -> None:
    """Regression pin: the unittest verdict is accepted by the existing FAILED routes."""
    red = "Ran 2 tests in 0.004s<br>FAILED (failures=1)"
    completed = _run_table(tmp_path, _table_with_red(red))

    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize(
    "red_cell",
    (
        "RESULT: 2 TESTS FAILED",
        "RESULT: 1 TEST FAILED",
        "1 CHECK(S) FAILED",
        "2 TEST(S) FAILED",
        "3 test(s) failed",
        "12 assertions, 1 failures",
    ),
)
def test_shell_runner_summary_lines_are_accepted(
    tmp_path: Path, red_cell: str
) -> None:
    completed = _run_table(tmp_path, _table_with_red(red_cell))

    assert completed.returncode == 0, completed.stderr


def test_status_failed_with_its_own_exit_line_is_accepted(tmp_path: Path) -> None:
    red = "`harness-map PR attestation: FAILED` / `  - roll-step-3: moved` / `exit=1`"
    completed = _run_table(tmp_path, _table_with_red(red))

    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize(
    "red_cell",
    ("`check: FAILED`", "check: FAILED", "`check: FAILED` / `exit=0`"),
)
def test_status_failed_without_a_nonzero_exit_keeps_the_existing_refusal(
    tmp_path: Path, red_cell: str
) -> None:
    completed = _run_table(tmp_path, _table_with_red(red_cell))

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr


def test_status_failed_in_prose_with_an_unrelated_exit_is_refused(
    tmp_path: Path,
) -> None:
    completed = _run_table(
        tmp_path, _table_with_red("see check: FAILED.<br>exit 1")
    )

    assert completed.returncode == 2
    assert "mutation_red_message_absent" in completed.stderr


@pytest.mark.parametrize("red_cell", ("", "RED", "red"))
def test_empty_or_bare_red_cell_is_still_refused_after_eor26(
    tmp_path: Path, red_cell: str
) -> None:
    completed = _run_table(tmp_path, _table_with_red(red_cell))

    assert completed.returncode == 2
    assert "mutation_table_no_observed_red" in completed.stderr


# --- EOR26: a docs-only round needs no mutation table ---

_ROUND_START = "2026-01-02T00:00:00Z"
_BEFORE_ROUND = "2026-01-01T00:00:00+00:00"
_IN_ROUND = "2026-01-03T00:00:00+00:00"


def _commit_at(
    worktree: Path, files: dict[str, str], when: str, *, mode: str | None = None
) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_DATE": when,
    }
    for relative, contents in files.items():
        path = worktree / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if contents.startswith("symlink:"):
            if path.is_symlink() or path.exists():
                path.unlink()
            os.symlink(contents.removeprefix("symlink:"), path)
        else:
            path.write_text(contents)
        subprocess.run(
            ["git", "-C", str(worktree), "add", relative],
            stdin=subprocess.DEVNULL, capture_output=True, check=True, env=env,
        )
        if mode is not None:
            subprocess.run(
                ["git", "-C", str(worktree), "update-index", mode, relative],
                stdin=subprocess.DEVNULL, capture_output=True, check=True,
                env=env,
            )
    subprocess.run(
        ["git", "-C", str(worktree), "commit", "-m", "fixture"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True, env=env,
    )


def _mark_round_base(worktree: Path) -> None:
    """Record HEAD as the round base, as lane-launch.sh does before the lane."""
    subprocess.run(
        ["git", "-C", str(worktree), "tag", "-f", "round-base"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True,
    )


def _round_base(worktree: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "round-base^{commit}"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True,
    ).stdout.strip()


def _branch_with_earlier_round_tests(tmp_path: Path) -> Path:
    """A feature branch whose earlier round committed a test file; the next
    round's base is recorded at its HEAD."""
    worktree = _feature_branch(tmp_path)
    _commit_at(
        worktree,
        {"tests/test_a.py": "def test_a():\n    assert True\n"},
        _BEFORE_ROUND,
    )
    _mark_round_base(worktree)
    return worktree


def _round_check(
    tmp_path: Path, worktree: Path, *, with_round_base: bool = True
) -> subprocess.CompletedProcess[str]:
    handback = tmp_path / "handback" / "P7-r1" / "handback-P7.md"
    handback.parent.mkdir(parents=True)
    handback.write_text("Docs only, no mutation table.\n", encoding="utf-8")
    return _run_check(
        worktree,
        handback,
        round_start=_ROUND_START,
        round_base=_round_base(worktree) if with_round_base else None,
    )


def test_docs_only_round_after_earlier_code_rounds_needs_no_table(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""


def test_docs_only_branch_without_a_round_base_still_needs_a_table(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)

    completed = _round_check(tmp_path, worktree, with_round_base=False)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_round_with_docs_and_a_code_file_still_needs_a_table(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(
        worktree,
        {"notes/CHANGES.md": "docs\n", "tests/test_b.py": "def test_b():\n    assert True\n"},
        _IN_ROUND,
    )

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_round_code_change_without_a_table_still_refuses(tmp_path: Path) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(
        worktree,
        {"tests/test_a.py": "def test_a():\n    assert 1 == 1\n"},
        _IN_ROUND,
    )

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_round_markdown_under_a_tests_directory_is_not_docs_only(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"tests/NOTES.md": "notes\n"}, _IN_ROUND)

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_round_executable_markdown_is_not_docs_only(tmp_path: Path) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(
        worktree, {"notes/RUN.md": "#!/bin/sh\n"}, _IN_ROUND, mode="--chmod=+x"
    )

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_round_symlinked_markdown_is_not_docs_only(tmp_path: Path) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/LINK.md": "symlink:../tests/test_a.py"}, _IN_ROUND)

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_round_renaming_a_test_to_markdown_is_not_docs_only(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(
        worktree,
        {"tests/test_b.py": "def test_b():\n    assert True\n"},
        _BEFORE_ROUND,
    )
    _mark_round_base(worktree)
    subprocess.run(
        ["git", "-C", str(worktree), "mv", "tests/test_a.py", "notes.md"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True,
    )
    _commit_at(worktree, {}, _IN_ROUND)

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_docs_dir_rst_and_txt_elsewhere_both_need_a_table(tmp_path: Path) -> None:
    """BRC-TXT-DOCS1 inverts EOR26: ``docs/*.rst`` is code to the review gate."""
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"docs/guide.rst": "guide\n"}, _IN_ROUND)
    completed = _round_check(tmp_path, worktree)
    assert completed.returncode == 2, completed.stderr
    assert "mutation_table_absent" in completed.stderr

    other = tmp_path / "other"
    other.mkdir()
    worktree = _branch_with_earlier_round_tests(other)
    _commit_at(worktree, {"notes/readme.txt": "text\n"}, _IN_ROUND)

    completed = _round_check(other, worktree)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_round_with_no_new_changes_is_not_docs_only(tmp_path: Path) -> None:
    """No commit in the round: nothing was documented, the whole-branch rule applies."""
    worktree = _branch_with_earlier_round_tests(tmp_path)

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


# --- EOR26 round 3: the round base is the launch's HEAD, never a date ---


def test_backdated_test_commit_then_a_fresh_docs_commit_still_needs_a_table(
    tmp_path: Path,
) -> None:
    """A test commit dated before the round, then a current-dated docs
    commit: both are after the round base, so the round is not docs-only."""
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(
        worktree,
        {"tests/test_b.py": "def test_b():\n    assert True\n"},
        "2020-01-01T00:00:00+00:00",
    )
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_round_base_that_is_not_an_ancestor_of_head_refuses(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)
    _mark_round_base(worktree)
    subprocess.run(
        ["git", "-C", str(worktree), "reset", "-q", "--hard", "HEAD~1"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True,
    )
    _commit_at(worktree, {"notes/OTHER.md": "docs\n"}, _IN_ROUND)
    base = _round_base(worktree)

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2
    assert completed.stderr == (
        "refuse_builder_return: round_base_not_ancestor "
        f"({base}: not an ancestor of HEAD)\n"
    )


def _git_stdout(worktree: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(worktree), *args],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.mark.parametrize("plant_replace_ref", [False, True])
def test_replace_ref_on_the_round_base_does_not_make_a_test_round_docs_only(
    tmp_path: Path, plant_replace_ref: bool
) -> None:
    """A round that changes a test and then adds docs needs the table. A
    builder-written ``refs/replace/<round-base>`` naming a commit with the
    post-test tree must not make that round diff as docs-only."""
    worktree = _branch_with_earlier_round_tests(tmp_path)
    base = _round_base(worktree)
    _commit_at(
        worktree,
        {"tests/test_a.py": "def test_a():\n    assert 1 == 1\n"},
        _IN_ROUND,
    )
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)
    if plant_replace_ref:
        post_test_tree = _git_stdout(worktree, "rev-parse", "HEAD~1^{tree}")
        replacement = _git_stdout(
            worktree, "commit-tree", post_test_tree, "-p", f"{base}^",
            "-m", "replacement",
        )
        _git_stdout(worktree, "replace", base, replacement)
        # Plain git now honours the ref: the round diffs as docs-only.
        assert _git_stdout(worktree, "diff", "--name-only", base, "HEAD") == (
            "notes/CHANGES.md"
        )

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2, completed.stderr
    assert "mutation_table_absent" in completed.stderr


def _git_common_dir(worktree: Path) -> Path:
    return Path(
        _git_stdout(
            worktree, "rev-parse", "--path-format=absolute", "--git-common-dir"
        )
    )


def _round_with_a_test_change_then_docs(worktree: Path) -> None:
    _commit_at(
        worktree,
        {"tests/test_a.py": "def test_a():\n    assert 1 == 1\n"},
        _IN_ROUND,
    )
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)


def _post_test_commit(worktree: Path) -> str:
    """A parentless commit carrying the tree right after the round's test change."""
    tree = _git_stdout(worktree, "rev-parse", "HEAD~1^{tree}")
    return _git_stdout(worktree, "commit-tree", tree, "-m", "post-test")


@pytest.mark.parametrize("plant_grafts", [False, True])
def test_graft_file_does_not_move_the_merge_base_past_a_test_change(
    tmp_path: Path, plant_grafts: bool
) -> None:
    """A round that changes a test and then adds docs needs the table. A
    builder-written ``info/grafts`` that parents both the round base and
    main on a commit carrying the post-test tree must not drop the test
    change from the branch diff."""
    worktree = _branch_with_earlier_round_tests(tmp_path)
    base = _round_base(worktree)
    main = _git_stdout(worktree, "rev-parse", "main")
    _round_with_a_test_change_then_docs(worktree)
    if plant_grafts:
        post_test = _post_test_commit(worktree)
        info = _git_common_dir(worktree) / "info"
        info.mkdir(exist_ok=True)
        (info / "grafts").write_text(
            f"{base} {post_test}\n{main} {post_test}\n", encoding="utf-8"
        )
        # Plain git now honours the grafts: the merge base is the post-test
        # commit, so the branch diffs as docs-only.
        assert _git_stdout(worktree, "merge-base", "HEAD", "main") == post_test
        assert _git_stdout(
            worktree, "diff", "--name-only", post_test, "HEAD"
        ) == "notes/CHANGES.md"

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2, completed.stderr
    assert "mutation_table_absent" in completed.stderr


@pytest.mark.parametrize("plant_shallow", [False, True])
def test_shallow_file_does_not_cut_the_history_the_checker_reads(
    tmp_path: Path, plant_shallow: bool
) -> None:
    """A builder-written ``shallow`` file that cuts the round base off its
    parents must not change the history the checker walks: it still finds
    the merge base with main and asks for the round's mutation table."""
    worktree = _branch_with_earlier_round_tests(tmp_path)
    base = _round_base(worktree)
    _round_with_a_test_change_then_docs(worktree)
    if plant_shallow:
        (_git_common_dir(worktree) / "shallow").write_text(
            f"{base}\n", encoding="utf-8"
        )
        # Plain git now honours the file: HEAD no longer reaches main.
        assert subprocess.run(
            ["git", "-C", str(worktree), "merge-base", "HEAD", "main"],
            stdin=subprocess.DEVNULL, capture_output=True,
        ).returncode == 1

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2, completed.stderr
    assert "mutation_table_absent" in completed.stderr
    assert "git_state_unreadable" not in completed.stderr


def _forge_commit_graph_parent(worktree: Path, child: str, parent: str) -> None:
    """Make the commit-graph file name ``parent`` as ``child``'s only parent.

    The commit object is left as written; only the cached copy of its
    parents changes.
    """
    graph = _git_common_dir(worktree) / "objects" / "info" / "commit-graph"
    data = bytearray(graph.read_bytes())
    assert data[:4] == b"CGPH"
    hash_len = {1: 20, 2: 32}[data[5]]
    chunks = {}
    for index in range(data[6]):
        entry = 8 + 12 * index
        chunks[bytes(data[entry:entry + 4])] = int.from_bytes(
            data[entry + 4:entry + 12], "big"
        )
    fanout = chunks[b"OIDF"]
    count = int.from_bytes(data[fanout + 255 * 4:fanout + 256 * 4], "big")
    ids = [
        bytes(data[chunks[b"OIDL"] + hash_len * i:][:hash_len]).hex()
        for i in range(count)
    ]
    entry = chunks[b"CDAT"] + ids.index(child) * (hash_len + 16) + hash_len
    data[entry:entry + 4] = ids.index(parent).to_bytes(4, "big")
    data[entry + 4:entry + 8] = (0x70000000).to_bytes(4, "big")  # no second parent
    graph.chmod(0o644)
    graph.write_bytes(bytes(data))


@pytest.mark.parametrize(
    "inherited_env",
    [
        {},
        {"GIT_TEST_COMMIT_GRAPH": "1"},
        {"GIT_CONFIG_PARAMETERS": "'core.commitGraph=true'"},
    ],
    ids=["plain-env", "git-test-commit-graph-env", "inherited-config-env"],
)
@pytest.mark.parametrize("forge_graph", [False, True])
def test_forged_commit_graph_does_not_move_the_merge_base_past_a_test_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    forge_graph: bool,
    inherited_env: dict[str, str],
) -> None:
    """A builder-written commit-graph whose cached parents put the round
    base and main's parent on a post-test commit must not drop the round's
    test change from the branch diff, even when the checker inherits
    ``GIT_TEST_COMMIT_GRAPH=1`` or a ``-c core.commitGraph=true`` from its
    caller. Git reads a named commit's parents from the object, so forge
    an ancestor on each side instead."""
    worktree = _git_repo(tmp_path)
    # Git 2.56 needs the forged edges to descend in generation. With a
    # fixed committer date and an extra root, main~1 has both a higher
    # topological level and a later corrected date than parentless post_test.
    # _commit_at still sets the round commits' own dates.
    monkeypatch.setenv("GIT_COMMITTER_DATE", _BEFORE_ROUND)
    _commit(worktree, "root.txt", "root\n")
    _commit(worktree, "keep0.txt", "first\n")
    _commit(worktree, "keep.txt", "base\n")
    subprocess.run(
        ["git", "-C", str(worktree), "checkout", "-b", "feature"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True,
    )
    _commit_at(
        worktree,
        {"tests/test_a.py": "def test_a():\n    assert True\n"},
        _BEFORE_ROUND,
    )
    _mark_round_base(worktree)
    base = _round_base(worktree)
    main_parent = _git_stdout(worktree, "rev-parse", "main~1")
    _round_with_a_test_change_then_docs(worktree)
    if forge_graph:
        post_test = _post_test_commit(worktree)
        _git_stdout(worktree, "update-ref", "refs/post-test", post_test)
        _git_stdout(
            worktree, "-c", "core.commitGraph=true",
            "commit-graph", "write", "--reachable",
        )
        _git_stdout(worktree, "update-ref", "-d", "refs/post-test")
        _forge_commit_graph_parent(worktree, base, post_test)
        _forge_commit_graph_parent(worktree, main_parent, post_test)
        # Plain git now reads the cached parents: the merge base is the
        # post-test commit, so the branch diffs as docs-only.
        assert _git_stdout(
            worktree, "-c", "core.commitGraph=true", "merge-base", "HEAD", "main"
        ) == post_test
    for name, value in inherited_env.items():
        monkeypatch.setenv(name, value)

    completed = _round_check(tmp_path, worktree)

    assert completed.returncode == 2, completed.stderr
    assert "mutation_table_absent" in completed.stderr


@pytest.mark.parametrize("round_base", ["", "HEAD", "round-base"])
def test_round_base_that_is_not_a_full_commit_id_refuses(
    tmp_path: Path, round_base: str
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)
    handback = tmp_path / "handback" / "P7-r1" / "handback-P7.md"
    handback.parent.mkdir(parents=True)
    handback.write_text("Docs only, no mutation table.\n", encoding="utf-8")

    completed = _run_check(
        worktree, handback, round_start=_ROUND_START, round_base=round_base
    )

    assert completed.returncode == 2
    assert completed.stderr == (
        "refuse_builder_return: round_base_not_ancestor "
        f"({round_base or '<empty>'}: not a full commit id)\n"
    )


# --- EOR26 round 2, inverted by BRC-TXT-DOCS1: .rst/.txt are never docs ---


def _txt_only_round(tmp_path: Path, relative: str) -> subprocess.CompletedProcess[str]:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {relative: "text\n"}, _IN_ROUND)
    return _round_check(tmp_path, worktree)


def test_txt_directly_under_docs_as_the_only_round_change_needs_a_table(
    tmp_path: Path,
) -> None:
    completed = _txt_only_round(tmp_path, "docs/fixture.txt")

    assert completed.returncode == 2, completed.stderr
    assert "mutation_table_absent" in completed.stderr


def test_nested_docs_txt_as_the_only_change_still_needs_a_table(
    tmp_path: Path,
) -> None:
    completed = _txt_only_round(tmp_path, "docs/nested/fixture.txt")

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_root_txt_as_the_only_change_still_needs_a_table(tmp_path: Path) -> None:
    completed = _txt_only_round(tmp_path, "fixture.txt")

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


# --- BRC-TXT-DOCS1: docs are exactly review_receipts.DOCS_PATTERNS under pattern_match ---


@pytest.fixture(scope="module")
def docs_reader() -> object:
    """The review gate's own reader, loaded through the checker's loader."""
    return CHECKER["_docs_reader"]()


def _is_docs(path: str, reader: object) -> bool:
    return CHECKER["_is_docs_path"](path, reader)


def test_rst_and_txt_directly_under_docs_are_not_docs(docs_reader: object) -> None:
    assert not _is_docs("docs/notes.txt", docs_reader)
    assert not _is_docs("docs/guide.rst", docs_reader)


def test_markdown_and_mdx_suffixes_are_not_docs(docs_reader: object) -> None:
    assert not _is_docs("README.markdown", docs_reader)
    assert not _is_docs("site/page.mdx", docs_reader)


def test_uppercase_md_suffix_is_not_docs(docs_reader: object) -> None:
    assert not _is_docs("README.MD", docs_reader)


def test_txt_and_license_variants_are_not_docs(docs_reader: object) -> None:
    assert not _is_docs("notes.txt", docs_reader)
    assert not _is_docs("LICENSE.txt", docs_reader)
    assert not _is_docs("sub/LICENSE", docs_reader)


def test_markdown_paths_and_the_root_license_are_docs(docs_reader: object) -> None:
    for path in ("README.md", "docs/x.md", "a/b/c.md", "LICENSE.md", "LICENSE"):
        assert _is_docs(path, docs_reader), path


def test_review_gate_near_misses_are_not_docs_and_the_root_license_is(
    docs_reader: object,
) -> None:
    assert not _is_docs("README.MD", docs_reader)
    assert not _is_docs("README.markdown", docs_reader)
    assert not _is_docs("LICENSE.txt", docs_reader)
    assert _is_docs("LICENSE", docs_reader)


def test_markdown_under_a_tests_directory_is_not_docs(docs_reader: object) -> None:
    assert not _is_docs("tests/README.md", docs_reader)


def test_markdown_under_a_non_python_test_directory_is_not_docs(
    docs_reader: object,
) -> None:
    assert not _is_docs("test/notes.md", docs_reader)


def test_a_file_named_only_dot_md_is_docs(docs_reader: object) -> None:
    assert _is_docs(".md", docs_reader)
    assert _is_docs("a/.md", docs_reader)


def test_docs_txt_as_the_only_round_change_needs_a_table(tmp_path: Path) -> None:
    completed = _txt_only_round(tmp_path, "docs/notes.txt")

    assert completed.returncode == 2, completed.stderr
    assert "mutation_table_absent" in completed.stderr


def test_docs_markdown_as_the_only_round_change_passes(tmp_path: Path) -> None:
    completed = _txt_only_round(tmp_path, "docs/x.md")

    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""


def test_root_license_as_the_only_round_change_passes(tmp_path: Path) -> None:
    """An earlier round changed a test file, so only a docs-only round passes."""
    completed = _txt_only_round(tmp_path, "LICENSE")

    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""


_GOOD_READER_PREFIX = (
    'GUARD_PATTERNS = ("scripts/**",)\n\n\n'
    "def pattern_match(pattern, path):\n    return True\n\n\n"
)


def _kit_check(tmp_path: Path, reader_body: str | None, *, loader: bool = True) -> Path:
    """A scratch toolkit copy whose scripts/review_receipts.py is ``reader_body``."""
    kit = tmp_path / "kit"
    (kit / "skills" / "orchestrate").mkdir(parents=True)
    (kit / "scripts").mkdir()
    check = kit / "skills" / "orchestrate" / "builder_return_check.py"
    shutil.copy(CHECK, check)
    if loader:
        shutil.copy(
            CHECK.parent / "design_block.py",
            kit / "skills" / "orchestrate" / "design_block.py",
        )
    if reader_body is None:
        shutil.copy(ROOT / "scripts" / "review_receipts.py", kit / "scripts" / "review_receipts.py")
        shutil.copy(ROOT / "guard-paths.json", kit / "guard-paths.json")
        shutil.copytree(ROOT / "guard-paths.d", kit / "guard-paths.d")
    else:
        (kit / "scripts" / "review_receipts.py").write_text(reader_body, encoding="utf-8")
    return check


def _docs_round_with(
    tmp_path: Path, check: Path, relative: str = "docs/x.md"
) -> subprocess.CompletedProcess[str]:
    """A docs-only round (an earlier round changed a test file) run by ``check``."""
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {relative: "docs\n"}, _IN_ROUND)
    handback = tmp_path / "handback" / "P7-r1" / "handback-P7.md"
    handback.parent.mkdir(parents=True)
    handback.write_text("Docs only, no mutation table.\n", encoding="utf-8")
    argv = [
        sys.executable, str(check), str(worktree), "--handback", str(handback),
        "--round-start", _ROUND_START, "--round-base", _round_base(worktree),
    ]
    base = _recorded_base(worktree)
    if base is not None:
        argv.extend(["--base", base])
    return subprocess.run(
        argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120
    )


def test_docs_only_round_through_a_scratch_kit_with_the_real_reader_passes(
    tmp_path: Path,
) -> None:
    """Control: the scratch kit itself works, so the refusals below are the reader's."""
    completed = _docs_round_with(tmp_path, _kit_check(tmp_path, None))

    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""


@pytest.mark.parametrize("invalid", ["missing", "malformed"])
def test_guard_paths_import_refusal_becomes_builder_refusal(tmp_path: Path, invalid: str) -> None:
    check = _kit_check(tmp_path, None)
    policy = check.parents[2] / "guard-paths.json"
    if invalid == "missing":
        policy.unlink()
    else:
        policy.write_text("{", encoding="utf-8")
    completed = _docs_round_with(tmp_path, check)
    assert completed.returncode == 2, completed.stderr
    [line] = completed.stderr.splitlines()
    assert line.startswith("refuse_builder_return: guard_patterns_unreadable ("), line
    reason = "guard_paths_missing" if invalid == "missing" else "guard_paths_not_json"
    assert reason in line, line


@pytest.mark.parametrize(
    "body",
    ['raise RuntimeError("broken receipts module")\n', None],
    ids=["reader_raises", "no_loader"],
)
def test_docs_only_round_with_an_unloadable_reader_refuses(
    tmp_path: Path, body: str | None
) -> None:
    check = (
        _kit_check(tmp_path, "", loader=False)
        if body is None
        else _kit_check(tmp_path, body)
    )

    completed = _docs_round_with(tmp_path, check)

    assert completed.returncode == 2, completed.stderr
    [line] = completed.stderr.splitlines()
    assert line.startswith("refuse_builder_return: guard_patterns_unreadable ("), line


@pytest.mark.parametrize(
    "docs_line",
    [
        "DOCS_PATTERNS = ()\n",
        "",
        'DOCS_PATTERNS = ["**/*.md"]\n',
        'DOCS_PATTERNS = ("**/*.md", "")\n',
        'DOCS_PATTERNS = ("**/*.md", 3)\n',
    ],
    ids=["empty", "missing", "list", "empty_string", "not_a_string"],
)
def test_docs_only_round_with_a_misshapen_docs_patterns_refuses(
    tmp_path: Path, docs_line: str
) -> None:
    check = _kit_check(tmp_path, _GOOD_READER_PREFIX + docs_line)

    completed = _docs_round_with(tmp_path, check)

    assert completed.returncode == 2, completed.stderr
    assert completed.stderr == (
        "refuse_builder_return: guard_patterns_unreadable "
        "(DOCS_PATTERNS is not a non-empty tuple of strings)\n"
    )


def test_docs_only_round_whose_matcher_raises_refuses(tmp_path: Path) -> None:
    body = (
        'GUARD_PATTERNS = ("scripts/**",)\n'
        'DOCS_PATTERNS = ("**/*.md",)\n\n\n'
        "def pattern_match(pattern, path):\n"
        '    raise RuntimeError("matcher broke")\n'
    )

    completed = _docs_round_with(tmp_path, _kit_check(tmp_path, body))

    assert completed.returncode == 2, completed.stderr
    assert completed.stderr == (
        "refuse_builder_return: guard_patterns_unreadable "
        "(matcher broke (pattern_match))\n"
    )


# --- EOR26 round 2: --handback may be the lane directory the launcher passes ---


def _snapshot(lane_dir: Path, out: Path) -> Path:
    """Take the pre-launch snapshot with the launcher's own result helper."""
    subprocess.run(
        [
            sys.executable, "-I", str(ROOT / "scripts" / "lane_result.py"),
            "--snapshot-handback", str(lane_dir), "--out", str(out),
        ],
        stdin=subprocess.DEVNULL, capture_output=True, check=True,
    )
    return out


def _round_check_with_handback_dir(
    tmp_path: Path,
    worktree: Path,
    *,
    lane: str = "P7-r1",
    round_start: str | None = None,
) -> subprocess.CompletedProcess[str]:
    lane_dir = tmp_path / "handback" / lane
    lane_dir.mkdir(parents=True)
    snapshot = _snapshot(lane_dir, tmp_path / "snapshot.json")
    (lane_dir / "handback-P7.md").write_text(
        "Docs only, no mutation table.\n", encoding="utf-8"
    )
    return _run_check(
        worktree,
        lane_dir,
        round_start=round_start,
        snapshot=snapshot,
        round_base=_round_base(worktree),
    )


def test_handback_directory_bound_to_the_launch_accepts_a_docs_only_round(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)

    completed = _round_check_with_handback_dir(tmp_path, worktree)

    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""


def test_handback_directory_bound_to_the_launch_still_refuses_a_code_round(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(
        worktree,
        {"tests/test_a.py": "def test_a():\n    assert 1 == 1\n"},
        _IN_ROUND,
    )

    completed = _round_check_with_handback_dir(tmp_path, worktree)

    assert completed.returncode == 2
    assert "mutation_table_absent" in completed.stderr


def test_handback_directory_without_the_lane_name_is_an_identity_mismatch(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)

    completed = _round_check_with_handback_dir(tmp_path, worktree, lane="P7")

    assert completed.returncode == 2
    assert completed.stderr == (
        "refuse_builder_return: handback_identity_mismatch "
        f"({tmp_path / 'handback' / 'P7'})\n"
    )


def test_handback_directory_with_an_unreadable_round_start_refuses(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)

    completed = _round_check_with_handback_dir(
        tmp_path, worktree, round_start="yesterday"
    )

    assert completed.returncode == 2
    assert completed.stderr == (
        "refuse_builder_return: handback_unreadable "
        "(invalid UTC round start: yesterday)\n"
    )


def _stale_table_lane(tmp_path: Path) -> tuple[Path, Path]:
    """A lane directory whose earlier launch left a valid mutation table,
    then the snapshot this launch takes before its lane runs."""
    lane_dir = tmp_path / "handback" / "P7-r1"
    lane_dir.mkdir(parents=True)
    (lane_dir / "evidence.md").write_text(VALID_TABLE, encoding="utf-8")
    return lane_dir, _snapshot(lane_dir, tmp_path / "snapshot.json")


def test_stale_valid_table_beside_a_fresh_status_only_file_refuses(
    tmp_path: Path,
) -> None:
    """Named rule handback_directory_round: only files this launch added or
    changed are read, so an earlier launch's table cannot vouch for a round
    that changed a test."""
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(
        worktree,
        {"tests/test_a.py": "def test_a():\n    assert 1 == 1\n"},
        _IN_ROUND,
    )
    lane_dir, snapshot = _stale_table_lane(tmp_path)
    (lane_dir / "handback-P7.md").write_text("STATUS: DONE\n", encoding="utf-8")

    completed = _run_check(
        worktree, lane_dir, snapshot=snapshot, round_base=_round_base(worktree)
    )

    assert completed.returncode == 2
    assert "refuse_builder_return: mutation_table_absent" in completed.stderr


def test_files_this_launch_wrote_are_read_and_stale_ones_are_not(
    tmp_path: Path,
) -> None:
    """A file this launch rewrote is fresh even though the snapshot names it;
    a stale file is never read (its recorded hook bypass would refuse)."""
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(
        worktree,
        {"tests/test_a.py": "def test_a():\n    assert 1 == 1\n"},
        _IN_ROUND,
    )
    lane_dir = tmp_path / "handback" / "P7-r1"
    lane_dir.mkdir(parents=True)
    (lane_dir / "old.md").write_text(
        "```\ngit commit --no-verify -m earlier\n```\n", encoding="utf-8"
    )
    (lane_dir / "handback-P7.md").write_text("STATUS: BLOCKED\n", encoding="utf-8")
    snapshot = _snapshot(lane_dir, tmp_path / "snapshot.json")
    (lane_dir / "handback-P7.md").write_text(
        "STATUS: DONE\n\n" + VALID_TABLE, encoding="utf-8"
    )

    completed = _run_check(
        worktree, lane_dir, snapshot=snapshot, round_base=_round_base(worktree)
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""


def test_handback_directory_with_only_stale_files_refuses_not_fresh(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)
    lane_dir, snapshot = _stale_table_lane(tmp_path)
    (lane_dir / "empty.md").write_text("", encoding="utf-8")

    completed = _run_check(
        worktree, lane_dir, snapshot=snapshot, round_base=_round_base(worktree)
    )

    assert completed.returncode == 2
    assert completed.stderr == (
        "refuse_builder_return: handback_not_fresh "
        f"({lane_dir}: no top-level *.md added or changed since the "
        f"pre-launch snapshot {snapshot})\n"
    )


def test_round_bound_handback_directory_without_a_snapshot_is_unreadable(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)
    lane_dir, _ = _stale_table_lane(tmp_path)

    completed = _run_check(worktree, lane_dir, round_base=_round_base(worktree))

    assert completed.returncode == 2
    assert completed.stderr == (
        "refuse_builder_return: handback_unreadable "
        f"({lane_dir}: a round-bound hand-back directory needs --snapshot)\n"
    )


def test_snapshot_with_a_handback_file_is_unreadable(tmp_path: Path) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)
    lane_dir, snapshot = _stale_table_lane(tmp_path)
    handback = lane_dir / "handback-P7.md"
    handback.write_text("STATUS: DONE\n", encoding="utf-8")

    completed = _run_check(worktree, handback, snapshot=snapshot)

    assert completed.returncode == 2
    assert completed.stderr == (
        "refuse_builder_return: handback_unreadable "
        f"({handback}: --snapshot needs the hand-back directory)\n"
    )


@pytest.mark.parametrize("body", ["[]", '{"evidence.md": [1]}', "not json"])
def test_malformed_snapshot_is_unreadable(tmp_path: Path, body: str) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)
    lane_dir, snapshot = _stale_table_lane(tmp_path)
    snapshot.write_text(body, encoding="utf-8")

    completed = _run_check(
        worktree, lane_dir, snapshot=snapshot, round_base=_round_base(worktree)
    )

    assert completed.returncode == 2
    assert completed.stderr.startswith(
        f"refuse_builder_return: handback_unreadable ({snapshot}: "
    )


def test_handback_directory_outside_a_handback_parent_is_an_identity_mismatch(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)
    lane_dir = tmp_path / "elsewhere" / "P7-r1"
    lane_dir.mkdir(parents=True)
    (lane_dir / "handback-P7.md").write_text("done\n", encoding="utf-8")

    completed = _run_check(worktree, lane_dir, round_start=_ROUND_START)

    assert completed.returncode == 2
    assert completed.stderr == (
        f"refuse_builder_return: handback_identity_mismatch ({lane_dir})\n"
    )


def test_handback_file_not_named_for_a_row_is_an_identity_mismatch(
    tmp_path: Path,
) -> None:
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)
    stray = tmp_path / "handback" / "P7-r1" / "notes.md"
    stray.parent.mkdir(parents=True)
    stray.write_text("done\n", encoding="utf-8")

    completed = _run_check(worktree, stray, round_start=_ROUND_START)

    assert completed.returncode == 2
    assert completed.stderr == (
        f"refuse_builder_return: handback_identity_mismatch ({stray})\n"
    )


# --- RFC1: three real hand-back shapes ---

RFC1_FIXTURES = Path(__file__).parent / "fixtures"


def _rfc1_fixture(name: str) -> str:
    return (RFC1_FIXTURES / name).read_text(encoding="utf-8")


def test_rfc1_grok_red_n_failed_refuses_naming_what_to_add(tmp_path: Path) -> None:
    """Grok shape: unfenced table whose RED cell is only ``1 failed``."""
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(tmp_path, _rfc1_fixture("rfc1_grok_red_n_failed.md"))

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "refuse_builder_return: mutation_red_message_absent" in completed.stderr
    assert "add the verbatim failure line" in completed.stderr
    assert "`N failed`" in completed.stderr
    assert "mutation_table_absent" not in completed.stderr


def test_rfc1_sol_output_table_accepted_when_handback_note_missing(
    tmp_path: Path,
) -> None:
    """Sol shape: valid table in lane output.md, no fresh hand-back note."""
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    lane_dir = tmp_path / "handback" / "RFC1-r1"
    lane_dir.mkdir(parents=True)
    snapshot = _snapshot(lane_dir, tmp_path / "snapshot.json")
    lane_output = tmp_path / "run.output.md"
    lane_output.write_text(_rfc1_fixture("rfc1_sol_output.md"), encoding="utf-8")

    completed = _run_check(
        worktree, lane_dir, snapshot=snapshot, lane_output=lane_output
    )

    assert completed.returncode == 0, completed.stderr
    assert "mutation table read from lane output" in completed.stdout
    assert str(lane_output) in completed.stdout
    assert "mutation table read from lane output" in completed.stderr
    assert str(lane_output) in completed.stderr
    assert "no fresh hand-back note" in completed.stderr
    assert "handback_not_fresh" not in completed.stderr


def test_rfc1_sol_output_without_lane_output_flag_still_refuses_not_fresh(
    tmp_path: Path,
) -> None:
    """The new acceptance path is opt-in via --lane-output; default is unchanged."""
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    lane_dir = tmp_path / "handback" / "RFC1-r1"
    lane_dir.mkdir(parents=True)
    snapshot = _snapshot(lane_dir, tmp_path / "snapshot.json")

    completed = _run_check(worktree, lane_dir, snapshot=snapshot)

    assert completed.returncode == 2
    assert "refuse_builder_return: handback_not_fresh" in completed.stderr


def test_rfc1_ci9_fenced_summary_refuses_naming_what_to_add(tmp_path: Path) -> None:
    """CI9 r2 shape: mutation evidence is a fenced summary, not an unfenced table."""
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(tmp_path, _rfc1_fixture("rfc1_ci9_fenced_summary.md"))

    completed = _run_check(worktree, handback)

    assert completed.returncode == 2
    assert "refuse_builder_return: mutation_table_absent" in completed.stderr
    assert "add an unfenced" in completed.stderr
    assert "fenced summary is not enough" in completed.stderr


def test_rfc1_docs_only_round_without_handback_note_refuses_not_fresh(
    tmp_path: Path,
) -> None:
    # Docs-only round: non-empty lane output without a table is not a hand-back.
    worktree = _branch_with_earlier_round_tests(tmp_path)
    _commit_at(worktree, {"notes/CHANGES.md": "docs\n"}, _IN_ROUND)
    lane_dir = tmp_path / "handback" / "RFC1-r2"
    lane_dir.mkdir(parents=True)
    snapshot = _snapshot(lane_dir, tmp_path / "snapshot.json")
    lane_output = tmp_path / "run.output.md"
    lane_output.write_text(
        "builder finished; no mutation table here\n", encoding="utf-8"
    )

    completed = _run_check(
        worktree,
        lane_dir,
        snapshot=snapshot,
        round_base=_round_base(worktree),
        lane_output=lane_output,
    )

    assert completed.returncode == 2
    assert "refuse_builder_return: handback_not_fresh" in completed.stderr


def test_rfc1_empty_or_whitespace_lane_output_refuses_not_fresh(
    tmp_path: Path,
) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    for index, body in enumerate(("", " \n\t")):
        lane_dir = tmp_path / "handback" / "RFC1-r1"
        lane_dir.mkdir(parents=True, exist_ok=True)
        snapshot = _snapshot(lane_dir, tmp_path / f"snapshot-empty-{index}.json")
        lane_output = tmp_path / f"run-empty-{index}.output.md"
        lane_output.write_text(body, encoding="utf-8")

        completed = _run_check(
            worktree, lane_dir, snapshot=snapshot, lane_output=lane_output
        )

        assert completed.returncode == 2, (index, completed.stderr)
        assert "refuse_builder_return: handback_not_fresh" in completed.stderr


# --- the gate-check form (a non-test mutation outside the table) -----------

GATE_CHECK_SENTENCE = (
    "A mutation of a data or config file that a gate reads (never code or a "
    "test), whose gate prints no assertion-style line, goes outside the "
    "mutation table, in a section headed `## Gate check (data file, not a test)` "
    "that gives what was mutated, the guarded condition, the verbatim RED output "
    "with its exit status, the verbatim GREEN output and a rerun command; a "
    "mutation of a test stays in the table."
)
BRIEF_TEMPLATE = ROOT / "skills" / "orchestrate" / "references" / "builder-brief-template.md"
GATE_CHECK_SECTION = """\
## Gate check (data file, not a test)

Mutated: scripts/coupling-baseline.json, the skills/ai-coding-tasks row set back to 0.
Guarded condition: the coupling gauge fails a row that rose above its baseline.
RED (exit 1): `per-skill/agent diff (rows that rose):` then `  skills/ai-coding-tasks: 0 -> 3`
GREEN (exit 0): `coupling gauge: ok`
Rerun: `python3 scripts/coupling_gauge.py --check`
"""


def test_red_message_refusal_names_the_gate_check_section(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    handback = _handback(
        tmp_path,
        "| mutation | guarded condition | RED | GREEN |\n"
        "| --- | --- | --- | --- |\n"
        "| changed branch | assertion message required | 1 failure | 1 passed |\n",
    )

    completed = _run_check(worktree, handback)

    old_text = (
        "refuse_builder_return: mutation_red_message_absent "
        f"({handback}) — add the verbatim failure line to each "
        "observed-RED cell; a bare exit status is not enough "
        "(for example AssertionError, assert , Error:, E  , "
        "Failed: DID NOT RAISE, cmp/diff output, or FAIL:), "
        "not only `N failed` or a summary"
    )
    assert completed.returncode == 2
    assert completed.stderr == old_text + ". " + GATE_CHECK_SENTENCE + "\n"


def test_brief_template_names_the_same_gate_check_section() -> None:
    text = BRIEF_TEMPLATE.read_text(encoding="utf-8")
    clauses = [
        paragraph
        for paragraph in text.split("\n\n")
        if paragraph.startswith(
            "Every builder brief that adds or relies on tests carries this mutation clause"
        )
    ]
    assert len(clauses) == 1, "expected exactly one mutation clause"
    assert GATE_CHECK_SENTENCE in clauses[0]
    assert text.count(GATE_CHECK_SENTENCE) == 1


def test_gate_check_section_changes_no_decision(tmp_path: Path) -> None:
    worktree = _repo_with_branch_change(tmp_path, "tests/test_feature.py")
    with_table = _handback(tmp_path, VALID_TABLE + "\n" + GATE_CHECK_SECTION)

    _assert_accepted(_run_check(worktree, with_table))

    alone = _handback(tmp_path, GATE_CHECK_SECTION)
    completed = _run_check(worktree, alone)

    assert completed.returncode == 2
    assert "refuse_builder_return: mutation_table_absent" in completed.stderr


@pytest.mark.parametrize("success_path", ["docs-only", "no-tests", "mutation-table"])
@pytest.mark.parametrize("status", ["DONE", "BLOCKED"])
def test_progress_predicate_at_every_success_path(tmp_path, success_path, status):
    worktree = _repo_with_branch_change(
        tmp_path, "tests/test_feature.py" if success_path != "no-tests" else "code.py")
    _mark_round_base(worktree)
    before = _round_base(worktree)
    _commit(worktree, "notes/fix.md", "fix\n")
    handback = _round_handback(tmp_path)
    handback.write_text(f"STATUS: {status}\n" + (VALID_TABLE if success_path == "mutation-table" else ""))
    completed = _run_check(
        worktree, handback, progress_base=before,
        round_start=_ROUND_START if success_path == "docs-only" else None,
        round_base=before if success_path == "docs-only" else None)
    assert completed.returncode == (0 if status == "DONE" else 2), completed.stderr
    assert "round_progress " in completed.stdout
    if status == "BLOCKED":
        assert "round_handback_blocked" in completed.stderr


@pytest.mark.parametrize("old_gate", ["ellipsis", "guard"])
def test_progress_preserves_earlier_round_refusals(tmp_path, old_gate):
    worktree = _git_repo(tmp_path)
    if old_gate == "ellipsis":
        _commit(worktree, "notes.md", "Keep the complete rule and its safety condition.\n")
    else:
        _commit(worktree, "keep.txt", "base\n")
    base = subprocess.run(["git", "-C", str(worktree), "rev-parse", "HEAD"],
                          check=True, capture_output=True, text=True).stdout.strip()
    if old_gate == "ellipsis":
        _commit(worktree, "notes.md", "Keep the complete rule…\n")
    else:
        _commit(worktree, "scripts/roll-verify.sh", '#!/bin/bash\necho "round_guard_refusal" >&2\nexit 2\n')
    _mark_round_base(worktree)
    before = _round_base(worktree)
    _commit(worktree, "current.md", "docs\n")
    handback = _handback(tmp_path, "STATUS: DONE\n")
    done = _run_check(worktree, handback, base=base, progress_base=before)
    assert done.returncode == 2, done.stderr
    assert ("truncated_rule_ellipsis" if old_gate == "ellipsis" else "guard_without_mutation") in done.stderr
