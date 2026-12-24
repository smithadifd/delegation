from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WAIT = ROOT / "scripts" / "wait-lane"
VERIFY = ROOT / "scripts" / "verify"
SUMMARIZE = ROOT / "scripts" / "summarize-handback"
LANE_SUITE = ROOT / "scripts" / "tests" / "test-lane-launch.sh"


def run(
    *args: object, env: dict[str, str] | None = None, timeout: float = 30
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(arg) for arg in args],
        text=True,
        capture_output=True,
        env=env,
        timeout=timeout,
    )


# One live stub launch through the lane-launch suite's own PATH shims and
# fixtures. Sourced, the suite sets those up and returns before its own tests
# (scripts/tests/test-lane-return-pairing.sh relies on the same), so this probe
# keeps the two done-file checks without running that vendored suite, whose
# tests run in the lanes repository's CI.
LANE_PROBE = r"""set -euo pipefail
source "$1"
: > "$SHIM_LOG"
rc=0
live_out=$(CLEANUP_ITEMS_REGISTRY="$TMP/watch-seat/cleanup-items.tsv" CLEANUP_SEAT=seat \
  LANE_TEST_WRITE_HANDBACK="$HANDBACK_DIR/handback.md" \
  LANE_TEST_HANDBACK_TEXT='builder hand-back' \
  launch --scratch "$SCRATCH" --kind build --id "$JOB" --round "$ROUND" \
  "$ROOT" "$MODEL" "$THINKING" "$BRIEF" "$OUT" 2>"$TMP/live.err") || rc=$?
printf 'PROBE_RC=%s\n' "$rc"
printf 'PROBE_DONE=%s\n' "$DONE"
printf '%s\n' "$live_out"
if [ -f "$DONE" ]; then
  printf 'PROBE_DONE_TEXT=%s\n' "$(cat "$DONE")"
else
  printf 'PROBE_DONE_MISSING\n'
fi
cat "$TMP/live.err" >&2
"""


def test_lane_launcher_publishes_done_receipt_and_exit_code(tmp_path: Path) -> None:
    probe = tmp_path / "lane-done-probe.sh"
    probe.write_text(LANE_PROBE, encoding="utf-8")
    # A hang guard, not a budget: the fixtures and one stub launch take seconds.
    completed = run("bash", probe, LANE_SUITE, timeout=300)
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    lines = completed.stdout.splitlines()
    assert "PROBE_RC=0" in lines, output
    done = next(line.split("=", 1)[1] for line in lines if line.startswith("PROBE_DONE="))
    # The stub run prints the done-file path as one whole line. Split on newlines
    # only: splitlines() would also end a line at a form feed in a suffix.
    assert f"LANE_DONE_PATH={done}" in completed.stdout.split("\n"), output
    # The stub run writes its exit code to the done file.
    assert "PROBE_DONE_TEXT=0" in lines, output


def test_wait_lane_returns_when_any_lane_finishes(tmp_path: Path) -> None:
    for row in ("A", "B"):
        handback = tmp_path / "handback" / f"{row}-r1"
        handback.mkdir(parents=True)
        (handback / f"handback-{row}.md").write_text("one\ntwo\n", encoding="utf-8")
    nested = tmp_path / "results"
    nested.mkdir()
    (nested / "A-r1.done").write_text("0\n", encoding="utf-8")

    completed = run(WAIT, "--scratch", tmp_path, "--deadline", "1", "A", "B")

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [
        f"A r1 done exit=0 handback={tmp_path}/handback/A-r1/handback-A.md lines=2",
        f"B r1 waiting exit=- handback={tmp_path}/handback/B-r1/handback-B.md lines=2",
    ]


def test_wait_lane_done_file_overrides_dead_pid(tmp_path: Path) -> None:
    (tmp_path / "handback" / "A-r1").mkdir(parents=True)
    (tmp_path / "A-r1.done").write_text("0\n", encoding="utf-8")
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait(timeout=5)

    completed = run(
        WAIT,
        "--scratch",
        tmp_path,
        "--deadline",
        "1",
        "--pid",
        f"A:r1={process.pid}",
        "A:r1",
    )

    assert completed.returncode == 0
    assert completed.stdout == (
        f"A r1 done exit=0 handback={tmp_path}/handback/A-r1 lines=0\n"
    )


def test_wait_lane_recognizes_done_file_published_during_liveness_check(
    tmp_path: Path, capsys
) -> None:
    (tmp_path / "handback" / "A-r1").mkdir(parents=True)
    namespace = runpy.run_path(str(WAIT))
    main = namespace["main"]

    def publish_done_then_report_dead(pid: int) -> bool:
        assert pid == 123
        (tmp_path / "A-r1.done").write_text("0\n", encoding="utf-8")
        return False

    main.__globals__["_alive"] = publish_done_then_report_dead

    rc = main(
        [
            "--scratch",
            str(tmp_path),
            "--deadline",
            "1",
            "--pid",
            "A:r1=123",
            "A:r1",
        ]
    )

    assert rc == 0
    assert capsys.readouterr().out == (
        f"A r1 done exit=0 handback={tmp_path}/handback/A-r1 lines=0\n"
    )


def test_wait_lane_two_done_files_override_dead_pids(tmp_path: Path) -> None:
    args: list[object] = [WAIT, "--scratch", tmp_path, "--deadline", "1"]
    for row in ("A", "B"):
        (tmp_path / "handback" / f"{row}-r1").mkdir(parents=True)
        (tmp_path / f"{row}-r1.done").write_text("0\n", encoding="utf-8")
        process = subprocess.Popen([sys.executable, "-c", "pass"])
        process.wait(timeout=5)
        args.extend(("--pid", f"{row}:r1={process.pid}"))
    args.extend(("A:r1", "B:r1"))

    completed = run(*args)

    assert completed.returncode == 0
    assert completed.stdout.splitlines() == [
        f"A r1 done exit=0 handback={tmp_path}/handback/A-r1 lines=0",
        f"B r1 done exit=0 handback={tmp_path}/handback/B-r1 lines=0",
    ]


def test_wait_lane_reports_dead_pid_when_another_lane_finishes(
    tmp_path: Path,
) -> None:
    for row in ("A", "B"):
        (tmp_path / "handback" / f"{row}-r1").mkdir(parents=True)
    (tmp_path / "A-r1.done").write_text("0\n", encoding="utf-8")
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait(timeout=5)

    completed = run(
        WAIT,
        "--scratch",
        tmp_path,
        "--deadline",
        "1",
        "--pid",
        f"B:r1={process.pid}",
        "A:r1",
        "B:r1",
    )

    assert completed.returncode == 3
    assert completed.stdout.splitlines() == [
        f"A r1 done exit=0 handback={tmp_path}/handback/A-r1 lines=0",
        f"B r1 lost exit=- handback={tmp_path}/handback/B-r1 lines=0",
    ]


def test_wait_lane_propagates_nonzero_done_exit(tmp_path: Path) -> None:
    (tmp_path / "handback" / "N-r3").mkdir(parents=True)
    (tmp_path / "N-r3.done").write_text("17\n", encoding="utf-8")

    completed = run(WAIT, "--scratch", tmp_path, "--deadline", "1", "N:r3")

    assert completed.returncode == 1
    assert completed.stdout == (
        f"N r3 done exit=17 handback={tmp_path}/handback/N-r3 lines=0\n"
    )


def test_wait_lane_rejects_invalid_done_file(tmp_path: Path) -> None:
    (tmp_path / "handback" / "I-r2").mkdir(parents=True)
    (tmp_path / "I-r2.done").write_text("still running\n", encoding="utf-8")

    completed = run(WAIT, "--scratch", tmp_path, "--deadline", "1", "I:r2")

    assert completed.returncode == 2
    assert completed.stdout == (
        f"I r2 invalid exit=- handback={tmp_path}/handback/I-r2 lines=0\n"
    )


def test_wait_lane_invalid_done_precedes_lane_failure_in_every_order(
    tmp_path: Path,
) -> None:
    for row, exit_text in (("failed", "17\n"), ("invalid", "not an exit\n")):
        (tmp_path / "handback" / f"{row}-r1").mkdir(parents=True)
        (tmp_path / f"{row}-r1.done").write_text(exit_text, encoding="utf-8")

    returncodes = [
        run(WAIT, "--scratch", tmp_path, "--deadline", "1", *order).returncode
        for order in (("failed:r1", "invalid:r1"), ("invalid:r1", "failed:r1"))
    ]

    assert returncodes == [2, 2]


def test_wait_lane_unqualified_id_selects_newest_numeric_round(tmp_path: Path) -> None:
    for round_n in (2, 10):
        (tmp_path / "handback" / f"U-r{round_n}").mkdir(parents=True)
        (tmp_path / f"U-r{round_n}.done").write_text(f"{round_n}\n", encoding="utf-8")

    completed = run(WAIT, "--scratch", tmp_path, "--deadline", "1", "U")

    assert completed.returncode == 1
    assert completed.stdout == (
        f"U r10 done exit=10 handback={tmp_path}/handback/U-r10 lines=0\n"
    )


def test_wait_lane_deadline_is_distinct_and_named(tmp_path: Path) -> None:
    (tmp_path / "handback" / "C-r4").mkdir(parents=True)

    completed = run(
        WAIT,
        "--scratch",
        tmp_path,
        "--deadline",
        "0.02",
        "--poll",
        "0.005",
        "C",
    )

    assert completed.returncode == 124
    assert completed.stdout == (
        f"C r4 deadline exit=- handback={tmp_path}/handback/C-r4 lines=0\n"
    )

def test_wait_lane_rejects_nonfinite_and_nonpositive_timing(
    tmp_path: Path,
) -> None:
    (tmp_path / "handback" / "T-r1").mkdir(parents=True)
    cases = (
        ("--deadline", "nan", "--deadline must be finite"),
        ("--deadline", "inf", "--deadline must be finite"),
        ("--deadline", "0", "--deadline must be positive"),
        ("--poll", "nan", "--poll must be finite"),
        ("--poll", "inf", "--poll must be finite"),
        ("--poll", "0", "--poll must be positive"),
    )

    for option, value, reason in cases:
        command = [str(WAIT), "--scratch", str(tmp_path), option, value, "T:r1"]
        try:
            completed = subprocess.run(
                command, text=True, capture_output=True, timeout=0.5
            )
        except subprocess.TimeoutExpired as error:
            raise AssertionError(
                f"{option} {value} did not fail promptly"
            ) from error

        assert completed.returncode == 2, (option, value, completed.stderr)
        assert reason in completed.stderr, (option, value, completed.stderr)
        assert "Traceback" not in completed.stderr


def test_wait_lane_uses_explicit_result_directory_only(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    (scratch / "handback" / "R-r2").mkdir(parents=True)
    stale = scratch / "old"
    stale.mkdir()
    (stale / "R-r2.done").write_text("19\n", encoding="utf-8")
    result_dir = tmp_path / "outside" / "current"
    result_dir.mkdir(parents=True)
    result = result_dir / "run-r2.json"
    (result_dir / "R-r2.done").write_text("0\n", encoding="utf-8")

    completed = run(
        WAIT,
        "--scratch",
        scratch,
        "--result",
        f"R:r2={result}",
        "--deadline",
        "1",
        "R:r2",
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == (
        f"R r2 done exit=0 handback={scratch}/handback/R-r2 lines=0\n"
    )


def test_command_help_preserves_paragraph_breaks() -> None:
    wait_help = run(WAIT, "--help")
    verify_help = run(VERIFY, "--help")
    summarize_help = run(SUMMARIZE, "--help")

    assert "\n\nExit status precedence" in wait_help.stdout
    assert "\n\nAll command output" in verify_help.stdout
    assert "\n\nPlain-text reports" in summarize_help.stdout
    assert "lost (3), invalid done file (2),\nlane failure (1), then success (0)" in wait_help.stdout




def test_wait_lane_detects_a_finished_supplied_pid(tmp_path: Path) -> None:
    (tmp_path / "handback" / "P-r2").mkdir(parents=True)
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait(timeout=5)

    completed = run(
        WAIT,
        "--scratch",
        tmp_path,
        "--deadline",
        "1",
        "--pid",
        f"P:r2={process.pid}",
        "P:r2",
    )

    assert completed.returncode == 3
    assert completed.stdout == (
        f"P r2 lost exit=- handback={tmp_path}/handback/P-r2 lines=0\n"
    )


def test_wait_lane_rejects_pid_above_platform_range(tmp_path: Path) -> None:
    (tmp_path / "handback" / "P-r1").mkdir(parents=True)

    completed = run(
        WAIT,
        "--scratch",
        tmp_path,
        "--deadline",
        "1",
        "--pid",
        "P:r1=99999999999999999999",
        "P:r1",
    )

    assert completed.returncode == 2
    assert "invalid --pid value: PID exceeds 2147483647" in completed.stderr
    assert "Traceback" not in completed.stderr


def test_wait_lane_source_avoids_process_command_matching() -> None:
    source = WAIT.read_text(encoding="utf-8")
    forbidden = "pgrep" + " -f"
    assert forbidden not in source


def test_summarize_handback_prints_only_index_fields(tmp_path: Path) -> None:
    report = tmp_path / "review-X-reviewer-r2.txt"
    report.write_text(
        "VERDICT: REQUEST CHANGES\n\n"
        "## Findings\n"
        "- first private detail\n"
        "- second private detail\n\n"
        "## Verification\n"
        "full logs that must not appear\n",
        encoding="utf-8",
    )

    completed = run(SUMMARIZE, report)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == (
        f"{report.name} verdict=REQUEST_CHANGES findings=2 "
        "headings=Findings | Verification\n"
    )
    assert "private detail" not in completed.stdout
    assert "full logs" not in completed.stdout


_VERIFY_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _verify_git(worktree: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(worktree), *args], check=True, capture_output=True, text=True,
        env={**os.environ, **_VERIFY_GIT_ENV},
    ).stdout.strip()


def _verify_environment(
    tmp_path: Path, checks: str, checks_rc: int = 0, checker_rc: int = 0
) -> tuple[Path, dict[str, str]]:
    # A clone whose work branch was cut from origin/main, which has moved on.
    # The row's dispatch record holds the fork point, and VERIFY_HANDBACK names
    # a hand-back of that row, so a run with no --base reads the record.
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    _verify_git(worktree, "init", "-q", "-b", "main")
    _verify_git(worktree, "commit", "-q", "--allow-empty", "-m", "fork point")
    _verify_git(worktree, "checkout", "-q", "-b", "work")
    _verify_git(worktree, "commit", "-q", "--allow-empty", "-m", "work")
    _verify_git(worktree, "checkout", "-q", "main")
    _verify_git(worktree, "commit", "-q", "--allow-empty", "-m", "later on main")
    _verify_git(worktree, "update-ref", "refs/remotes/origin/main", "main")
    _verify_git(worktree, "checkout", "-q", "work")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        "[ \"$*\" = 'pr checks --json name,state,bucket' ] || exit 97\n"
        f"printf '%s\\n' '{checks}'\n"
        f"exit {checks_rc}\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    checker = tmp_path / "checker.py"
    checker.write_text(
        "import json, sys\n"
        f"open({str(tmp_path / 'checker-argv.json')!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        f"raise SystemExit({checker_rc})\n",
        encoding="utf-8",
    )
    fork = _verify_git(worktree, "merge-base", "HEAD", "origin/main")
    handback = tmp_path / "scratch" / "handback" / "ROW-r1" / "handback-ROW.md"
    handback.parent.mkdir(parents=True)
    handback.write_text("DONE\n", encoding="utf-8")
    (tmp_path / "scratch" / "dispatch").mkdir()
    (tmp_path / "scratch" / "dispatch" / "ROW.base").write_text(fork + "\n", encoding="utf-8")
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["BUILDER_RETURN_CHECK"] = str(checker)
    env["VERIFY_HANDBACK"] = str(handback)
    return worktree, env


_ONE_PASSING_CHECK = '[{"name":"test","state":"SUCCESS","bucket":"pass"}]'


def _checker_base(tmp_path: Path) -> str:
    argv = json.loads((tmp_path / "checker-argv.json").read_text(encoding="utf-8"))
    return argv[argv.index("--base") + 1]


def test_verify_reads_the_rows_dispatch_record_for_the_checker(tmp_path: Path) -> None:
    worktree, env = _verify_environment(tmp_path, _ONE_PASSING_CHECK)
    fork = _verify_git(worktree, "merge-base", "HEAD", "origin/main")
    assert fork != _verify_git(worktree, "rev-parse", "origin/main")

    completed = run(VERIFY, "--suite", "true", worktree, env=env)

    assert completed.returncode == 0, completed.stdout
    assert _checker_base(tmp_path) == fork


def test_verify_a_lane_that_moves_origin_main_cannot_move_its_base(tmp_path: Path) -> None:
    worktree, env = _verify_environment(tmp_path, _ONE_PASSING_CHECK)
    fork = _verify_git(worktree, "merge-base", "HEAD", "origin/main")
    _verify_git(worktree, "update-ref", "refs/remotes/origin/main", "HEAD")
    _verify_git(worktree, "update-ref", "refs/heads/main", "HEAD")

    completed = run(VERIFY, "--suite", "true", worktree, env=env)

    assert completed.returncode == 0, completed.stdout
    assert _checker_base(tmp_path) == fork


def test_verify_takes_an_explicit_full_commit_id(tmp_path: Path) -> None:
    worktree, env = _verify_environment(tmp_path, _ONE_PASSING_CHECK)
    del env["VERIFY_HANDBACK"]
    fork = _verify_git(worktree, "merge-base", "HEAD", "origin/main")

    completed = run(VERIFY, "--base", fork, "--suite", "true", worktree, env=env)

    assert completed.returncode == 0, completed.stdout
    assert _checker_base(tmp_path) == fork


@pytest.mark.parametrize("ref", ["origin/main", "main", "HEAD", "no-such-ref", "short"])
def test_verify_refuses_a_ref_name_and_never_runs_the_checker(tmp_path: Path, ref: str) -> None:
    worktree, env = _verify_environment(tmp_path, _ONE_PASSING_CHECK)
    if ref == "short":
        ref = _verify_git(worktree, "rev-parse", "--short", "HEAD")

    completed = run(VERIFY, "--base", ref, "--suite", "true", worktree, env=env)

    assert completed.returncode == 1
    assert completed.stdout.startswith("verify FAIL suites=1/1 builder=fail ")
    assert not (tmp_path / "checker-argv.json").exists()
    log = Path(completed.stdout.strip().split()[-1].removeprefix("log="))
    assert "verify_base_not_a_commit_id" in log.read_text(encoding="utf-8")


@pytest.mark.parametrize("damage", ["missing", "malformed", "not_a_commit", "not_an_ancestor"])
def test_verify_refuses_a_missing_or_unusable_record_and_never_runs_the_checker(
    tmp_path: Path, damage: str
) -> None:
    worktree, env = _verify_environment(tmp_path, _ONE_PASSING_CHECK)
    record = tmp_path / "scratch" / "dispatch" / "ROW.base"
    token = {
        "missing": "verify_base_missing",
        "malformed": "verify_base_record_malformed",
        "not_a_commit": "verify_base_not_a_commit",
        "not_an_ancestor": "verify_base_not_ancestor",
    }[damage]
    if damage == "missing":
        record.unlink()
    elif damage == "malformed":
        record.write_text("origin/main\n", encoding="utf-8")
    elif damage == "not_a_commit":
        record.write_text("1234" * 10 + "\n", encoding="utf-8")
    else:
        record.write_text(_verify_git(worktree, "rev-parse", "origin/main") + "\n", encoding="utf-8")

    completed = run(VERIFY, "--suite", "true", worktree, env=env)

    assert completed.returncode == 1
    assert completed.stdout.startswith("verify FAIL suites=1/1 builder=fail ")
    assert not (tmp_path / "checker-argv.json").exists()
    log = Path(completed.stdout.strip().split()[-1].removeprefix("log="))
    assert token in log.read_text(encoding="utf-8")


def test_verify_runs_suites_checker_and_github_checks(tmp_path: Path) -> None:
    worktree, env = _verify_environment(
        tmp_path,
        '[{"name":"test","state":"SUCCESS","bucket":"pass"}]',
    )

    completed = run(VERIFY, "--suite", "printf suite-ok", worktree, env=env)

    assert completed.returncode == 0, completed.stdout
    fields = completed.stdout.strip().split()
    assert fields[:6] == [
        "verify",
        "PASS",
        "suites=1/1",
        "builder=pass",
        "checks=1/1",
        "skipped=0",
    ]
    log = Path(fields[6].removeprefix("log="))
    text = log.read_text(encoding="utf-8")
    assert "suite-ok" in text
    assert "builder return check" in text
    assert "gh pr checks --json name,state,bucket" in text


def test_verify_suite_does_not_load_login_profile(tmp_path: Path) -> None:
    worktree, env = _verify_environment(
        tmp_path,
        '[{"name":"test","state":"SUCCESS","bucket":"pass"}]',
    )
    home = tmp_path / "home"
    home.mkdir()
    (home / ".bash_profile").write_text(
        "export LOGIN_ONLY_PROFILE_VALUE=leaked\n", encoding="utf-8"
    )
    env["HOME"] = str(home)

    completed = run(
        VERIFY,
        "--suite",
        'test -z "$LOGIN_ONLY_PROFILE_VALUE"',
        worktree,
        env=env,
    )

    assert completed.returncode == 0, completed.stdout
    assert completed.stdout.startswith(
        "verify PASS suites=1/1 builder=pass checks=1/1 skipped=0 log="
    )


def test_verify_fails_on_nonpassing_github_check(tmp_path: Path) -> None:
    worktree, env = _verify_environment(
        tmp_path,
        '[{"name":"test","state":"FAILURE","bucket":"fail"}]',
    )

    completed = run(VERIFY, "--suite", "true", worktree, env=env)

    assert completed.returncode == 1
    assert completed.stdout.startswith(
        "verify FAIL suites=1/1 builder=pass checks=0/1 skipped=0 log="
    )


def test_verify_parses_github_json_when_checks_command_fails(tmp_path: Path) -> None:
    worktree, env = _verify_environment(
        tmp_path,
        '[{"name":"ok","state":"SUCCESS","bucket":"pass"},'
        '{"name":"pending","state":"PENDING","bucket":"pending"}]',
        checks_rc=1,
    )

    completed = run(VERIFY, "--suite", "true", worktree, env=env)

    assert completed.returncode == 1
    assert completed.stdout.startswith(
        "verify FAIL suites=1/1 builder=pass checks=1/2 skipped=0 log="
    )


def test_verify_fails_with_named_reason_when_github_has_no_checks(
    tmp_path: Path,
) -> None:
    worktree, env = _verify_environment(tmp_path, "[]")

    completed = run(VERIFY, "--suite", "true", worktree, env=env)

    assert completed.returncode == 1
    assert completed.stdout.startswith(
        "verify FAIL suites=1/1 builder=pass checks=0/0 skipped=0 "
        "reason=no-github-checks log="
    )
    log = Path(completed.stdout.strip().split()[-1].removeprefix("log="))
    assert "GitHub reported no checks that ran" in log.read_text(encoding="utf-8")


def test_verify_fails_when_suite_fails(tmp_path: Path) -> None:
    worktree, env = _verify_environment(
        tmp_path,
        '[{"name":"test","state":"SUCCESS","bucket":"pass"}]',
    )

    completed = run(VERIFY, "--suite", "exit 23", worktree, env=env)

    assert completed.returncode == 1
    assert completed.stdout.startswith(
        "verify FAIL suites=0/1 builder=pass checks=1/1 skipped=0 log="
    )


def test_verify_fails_when_builder_check_fails(tmp_path: Path) -> None:
    worktree, env = _verify_environment(
        tmp_path,
        '[{"name":"test","state":"SUCCESS","bucket":"pass"}]',
        checker_rc=17,
    )

    completed = run(VERIFY, "--suite", "true", worktree, env=env)

    assert completed.returncode == 1
    assert completed.stdout.startswith(
        "verify FAIL suites=1/1 builder=fail checks=1/1 skipped=0 log="
    )


def test_verify_ignores_skipped_checks_but_reports_them(tmp_path: Path) -> None:
    worktree, env = _verify_environment(
        tmp_path,
        '[{"name":"one","state":"SUCCESS","bucket":"pass"},'
        '{"name":"two","state":"SUCCESS","bucket":"pass"},'
        '{"name":"three","state":"SKIPPED","bucket":"skipping"},'
        '{"name":"four","state":"SKIPPED","bucket":"skipping"},'
        '{"name":"five","state":"SKIPPED","bucket":"skipping"}]',
    )

    completed = run(VERIFY, "--suite", "true", worktree, env=env)

    assert completed.returncode == 0, completed.stdout
    assert completed.stdout.startswith(
        "verify PASS suites=1/1 builder=pass checks=2/2 skipped=3 log="
    )


def test_verify_fails_when_all_checks_are_skipped(tmp_path: Path) -> None:
    worktree, env = _verify_environment(
        tmp_path,
        '[{"name":"test","state":"SKIPPED","bucket":"skipping"}]',
    )

    completed = run(VERIFY, "--suite", "true", worktree, env=env)

    assert completed.returncode == 1
    assert completed.stdout.startswith(
        "verify FAIL suites=1/1 builder=pass checks=0/0 skipped=1 "
        "reason=no-github-checks log="
    )


def test_wait_lane_kind_form_matches_only_its_own_done_file(tmp_path: Path) -> None:
    (tmp_path / "handback" / "K-r1").mkdir(parents=True)
    (tmp_path / "K-review-r1.done").write_text("0\n", encoding="utf-8")

    build = run(WAIT, "--scratch", tmp_path, "--deadline", "0.05", "--poll", "0.01", "K:build:r1")
    review = run(WAIT, "--scratch", tmp_path, "--deadline", "1", "K:review:r1")

    assert build.returncode == 124
    assert build.stdout.startswith("K:build r1 deadline")
    assert review.returncode == 0, review.stderr
    assert review.stdout == f"K:review r1 done exit=0 handback={tmp_path}/handback/K-r1 lines=0\n"


def test_wait_lane_kind_form_ignores_a_legacy_done_file(tmp_path: Path) -> None:
    (tmp_path / "handback" / "L-r1").mkdir(parents=True)
    (tmp_path / "L-r1.done").write_text("0\n", encoding="utf-8")

    completed = run(WAIT, "--scratch", tmp_path, "--deadline", "0.05", "--poll", "0.01", "L:build:r1")

    assert completed.returncode == 124


def test_wait_lane_old_form_falls_back_to_a_legacy_done_file(tmp_path: Path) -> None:
    (tmp_path / "handback" / "G-r1").mkdir(parents=True)
    (tmp_path / "G-r1.done").write_text("5\n", encoding="utf-8")

    completed = run(WAIT, "--scratch", tmp_path, "--deadline", "1", "G:r1")

    assert completed.returncode == 1
    assert completed.stdout == f"G r1 done exit=5 handback={tmp_path}/handback/G-r1 lines=0\n"


def test_wait_lane_old_form_prefers_a_kind_qualified_done_file(tmp_path: Path) -> None:
    (tmp_path / "handback" / "H-r1").mkdir(parents=True)
    (tmp_path / "H-r1.done").write_text("5\n", encoding="utf-8")
    (tmp_path / "H-build-r1.done").write_text("0\n", encoding="utf-8")

    completed = run(WAIT, "--scratch", tmp_path, "--deadline", "1", "H:r1")

    assert completed.returncode == 0
    assert completed.stdout.startswith("H r1 done exit=0")


def test_wait_lane_unqualified_id_sees_kind_qualified_rounds(tmp_path: Path) -> None:
    (tmp_path / "handback" / "M-r3").mkdir(parents=True)
    (tmp_path / "M-review-r3.done").write_text("0\n", encoding="utf-8")
    (tmp_path / "M-r2.done").write_text("0\n", encoding="utf-8")

    completed = run(WAIT, "--scratch", tmp_path, "--deadline", "1", "M")

    assert completed.stdout.startswith("M r3 done exit=0")


def test_wait_lane_kind_form_honours_result_directory(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    (scratch / "handback" / "R-r2").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "R-build-r2.done").write_text("0\n", encoding="utf-8")

    completed = run(
        WAIT, "--scratch", scratch, "--result", f"R:build:r2={outside / 'run.json'}",
        "--deadline", "1", "R:build:r2",
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.startswith("R:build r2 done exit=0")


def test_wait_lane_old_form_picks_the_newest_kind_qualified_done_file(tmp_path: Path) -> None:
    (tmp_path / "handback" / "N-r1").mkdir(parents=True)
    build_done = tmp_path / "N-build-r1.done"
    review_done = tmp_path / "N-review-r1.done"
    build_done.write_text("0\n", encoding="utf-8")
    review_done.write_text("7\n", encoding="utf-8")
    os.utime(review_done, (1_000_000, 1_000_000))
    os.utime(build_done, (2_000_000, 2_000_000))

    completed = run(WAIT, "--scratch", tmp_path, "--deadline", "1", "N:r1")

    assert completed.returncode == 0
    assert completed.stdout.startswith("N r1 done exit=0")


def test_wait_lane_old_form_consults_a_kind_qualified_result_mapping(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    (scratch / "handback" / "R-r2").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "R-build-r2.done").write_text("0\n", encoding="utf-8")

    completed = run(
        WAIT, "--scratch", scratch, "--result", f"R:build:r2={outside / 'run.json'}",
        "--deadline", "1", "R:r2",
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.startswith("R r2 done exit=0")


def test_wait_lane_old_form_takes_the_newest_among_several_result_mappings(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    (scratch / "handback" / "S-r1").mkdir(parents=True)
    dirs = {}
    for kind, code, stamp in (("build", 0, 2_000_000), ("review", 9, 1_000_000)):
        directory = tmp_path / kind
        directory.mkdir()
        done = directory / f"S-{kind}-r1.done"
        done.write_text(f"{code}\n", encoding="utf-8")
        os.utime(done, (stamp, stamp))
        dirs[kind] = directory

    completed = run(
        WAIT, "--scratch", scratch,
        "--result", f"S:build:r1={dirs['build'] / 'run.json'}",
        "--result", f"S:review:r1={dirs['review'] / 'run.json'}",
        "--deadline", "1", "S:r1",
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.startswith("S r1 done exit=0")


def test_wait_lane_old_form_ignores_result_mappings_of_other_rounds(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    (scratch / "handback" / "T-r2").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "T-build-r1.done").write_text("0\n", encoding="utf-8")

    completed = run(
        WAIT, "--scratch", scratch, "--result", f"T:build:r1={outside / 'run.json'}",
        "--deadline", "0.05", "--poll", "0.01", "T:r2",
    )

    assert completed.returncode == 124


def test_wait_lane_kind_without_round_uses_only_done_files_of_that_kind(tmp_path: Path) -> None:
    (tmp_path / "handback" / "X-r2").mkdir(parents=True)
    (tmp_path / "X-build-r1.done").write_text("0\n", encoding="utf-8")
    (tmp_path / "X-review-r2.done").write_text("0\n", encoding="utf-8")

    completed = run(WAIT, "--scratch", tmp_path, "--deadline", "1", "X:build")

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.startswith("X:build r1 done exit=0")


def test_wait_lane_pid_lookup_is_by_kind(tmp_path: Path) -> None:
    (tmp_path / "handback" / "Q-r1").mkdir(parents=True)
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait(timeout=5)

    matching = run(
        WAIT, "--scratch", tmp_path, "--deadline", "1",
        "--pid", f"Q:build:r1={process.pid}", "Q:build:r1",
    )
    other_kind = run(
        WAIT, "--scratch", tmp_path, "--deadline", "0.05", "--poll", "0.01",
        "--pid", f"Q:build:r1={process.pid}", "Q:review:r1",
    )

    assert matching.returncode == 3
    assert matching.stdout.startswith("Q:build r1 lost")
    assert other_kind.returncode == 124
    assert other_kind.stdout.startswith("Q:review r1 deadline")
