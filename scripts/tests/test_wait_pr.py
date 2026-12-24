#!/usr/bin/env python3
"""Tests for scripts/wait-pr."""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WAIT_PR = ROOT / "scripts" / "wait-pr"
CI_WAIT = ROOT / "scripts" / "ci_wait.py"


def _load_ci_wait():
    """The shared calm-poll wait, loaded by path as both of its callers load it."""
    spec = importlib.util.spec_from_file_location("ci_wait_under_test", CI_WAIT)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def _setup_fake_gh(bin_dir: Path, responses_file: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    gh_script = bin_dir / "gh"
    body = f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path

resp_path = Path({repr(str(responses_file))})
last_path = Path(str(resp_path) + ".last")
if not resp_path.exists():
    sys.stderr.write("No responses configured\\n")
    sys.exit(1)

with Path(str(resp_path) + ".calls").open("a", encoding="utf-8") as calls:
    calls.write(("api" if sys.argv[1] == "api" else " ".join(sys.argv[1:3])) + "\\n")

if sys.argv[1:2] == ["api"]:
    # mergeable_state reads: <responses>.mergeable holds [{{"state": s}} | {{"rc": n}}, ...];
    # absent means a clean PR. The last entry repeats.
    merge_path = Path(str(resp_path) + ".mergeable")
    if not merge_path.exists():
        print("clean")
        sys.exit(0)
    merge_items = json.loads(merge_path.read_text(encoding="utf-8"))
    merge_current = merge_items.pop(0) if len(merge_items) > 1 else merge_items[0]
    merge_path.write_text(json.dumps(merge_items), encoding="utf-8")
    if merge_current.get("rc", 0) != 0:
        sys.stderr.write("api error\\n")
        sys.exit(merge_current["rc"])
    print(merge_current["state"])
    sys.exit(0)

if sys.argv[1:3] == ["run", "list"]:
    if not last_path.exists():
        sys.stderr.write("run list before PR view\\n")
        sys.exit(1)
    current = json.loads(last_path.read_text(encoding="utf-8"))
    if current.get("run_rc", 0) != 0:
        sys.stderr.write(current.get("run_stderr", "run list error") + "\\n")
        sys.exit(current["run_rc"])
    data = current.get("data", {{}})
    runs = data.get("workflowRuns")
    if runs is None:
        grouped = {{}}
        for check in data.get("statusCheckRollup", []):
            grouped.setdefault(check.get("workflowName") or "ci", []).append(check)
        runs = []
        for index, (workflow, checks) in enumerate(sorted(grouped.items())):
            complete = all(str(check.get("status", "")).upper() == "COMPLETED" for check in checks)
            bad = any(str(check.get("conclusion", "")).upper() not in {{"SUCCESS", "SKIPPED", "NEUTRAL"}} for check in checks)
            runs.append({{
                "databaseId": 1000 + index,
                "workflowName": workflow,
                "status": "completed" if complete else "in_progress",
                "conclusion": ("failure" if bad else "success") if complete else "",
                "createdAt": f"2026-10-30T00:00:{{index:02d}}Z",
            }})
    if "--json" in sys.argv:
        # Like gh, return only the fields the caller asked for.
        fields = sys.argv[sys.argv.index("--json") + 1].split(",")
        runs = [{{k: v for k, v in run.items() if k in fields}} for run in runs]
    print(json.dumps(runs))
    sys.exit(0)

try:
    with resp_path.open("r+", encoding="utf-8") as f:
        items = json.load(f)
        if not items:
            sys.stderr.write("No more responses\\n")
            sys.exit(1)
        current = items.pop(0) if len(items) > 1 else items[0]
        f.seek(0)
        f.truncate()
        json.dump(items, f)
    last_path.write_text(json.dumps(current), encoding="utf-8")
    # "write": [[path, text], ...] files this response writes as it is served.
    for target, content in current.get("write", []):
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_text(content, encoding="utf-8")
except Exception as err:
    sys.stderr.write(f"fake gh error: {{err}}\\n")
    sys.exit(1)

rc = current.get("rc", 0)
if rc != 0:
    err_msg = current.get("stderr", "error")
    sys.stderr.write(err_msg + "\\n")
    sys.exit(rc)

print(json.dumps(current.get("data", {{}})))
"""
    gh_script.write_text(body, encoding="utf-8")
    gh_script.chmod(0o755)


def _run_wait_pr(args: list[str], bin_dir: Path) -> subprocess.CompletedProcess[str]:
    if "--ci" in args and "--calm-interval" not in args:
        args = [*args, "--calm-interval", "0.01"]
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    cmd = [sys.executable, str(WAIT_PR), *args]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )


def _run_wait_pr_then_write(
    args: list[str], bin_dir: Path, path: Path, content: dict, delay: float = 0.6
) -> subprocess.CompletedProcess[str]:
    """Start wait-pr, write a JSON file after `delay` seconds, return the result."""
    if "--ci" in args and "--calm-interval" not in args:
        args = [*args, "--calm-interval", "0.01"]
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    proc = subprocess.Popen(
        [sys.executable, str(WAIT_PR), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    time.sleep(delay)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content), encoding="utf-8")
    out, err = proc.communicate(timeout=15)
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


def _workflow_run(
    run_id: int,
    status: str = "completed",
    conclusion: str = "success",
    workflow: str = "ci",
    created_at: str = "2026-10-30T00:00:00Z",
) -> dict:
    return {
        "databaseId": run_id,
        "workflowName": workflow,
        "status": status,
        "conclusion": conclusion,
        "createdAt": created_at,
    }


def test_ci_terminal_wake_with_skipped_job_named(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"

    ci_data = {
        "headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784",
        "statusCheckRollup": [
            {
                "workflowName": "skills-ci",
                "name": "lint",
                "status": "COMPLETED",
                "conclusion": "SKIPPED",
            },
            {
                "workflowName": "skills-ci",
                "name": "test",
                "status": "COMPLETED",
                "conclusion": "SUCCESS",
            },
        ],
    }
    resp_file.write_text(json.dumps([{"data": ci_data}]), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--ci",
            "--expect-checks", "2",
            "--state", str(state_file),
            "--poll-gh", "0.05",
            "--poll-file", "0.05",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    expected = "#1020 53374ab1 CI terminal: skills-ci=1000 success"
    assert proc.stdout.strip() == expected
    assert state_file.read_text(encoding="utf-8").strip() == expected


def test_not_yet_terminal_keeps_waiting(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"

    in_progress = {
        "headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784",
        "statusCheckRollup": [
            {
                "workflowName": "ci",
                "name": "build",
                "status": "IN_PROGRESS",
                "conclusion": None,
            }
        ],
    }
    completed = {
        "headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784",
        "statusCheckRollup": [
            {
                "workflowName": "ci",
                "name": "build",
                "status": "COMPLETED",
                "conclusion": "SUCCESS",
            }
        ],
    }
    resp_file.write_text(
        json.dumps([{"data": in_progress}, {"data": completed}]),
        encoding="utf-8",
    )
    _setup_fake_gh(bin_dir, resp_file)

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--ci",
            "--expect-checks", "1",
            "--state", str(state_file),
            "--poll-gh", "0.05",
            "--poll-file", "0.05",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    expected = "#1020 53374ab1 CI terminal: ci=1000 success"
    assert proc.stdout.strip() == expected


def _receipt_args(tmp_path: Path, state_file: Path, *extra: str) -> list[str]:
    return [
        "--repo", "smithadifd/claude-toolkit",
        "--pr", "1020",
        "--receipt-dir", str(tmp_path / "receipts"),
        "--state", str(state_file),
        "--poll-gh", "0.05",
        "--poll-file", "0.05",
        *extra,
    ]


def _receipt(head: str, round_n: int = 1) -> dict:
    return {
        "lane": "claude-empirical",
        "verdict": "approved",
        "open_bugs": 0,
        "reviewed_head": head,
        "round": round_n,
    }


def _head_only_gh(tmp_path: Path, head: str = "53374ab1e4f488258380dbfbfb7b3ee42f9b1784") -> Path:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    resp_file.write_text(json.dumps([{"data": {"headRefOid": head}}]), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)
    return bin_dir


def test_receipt_wake(tmp_path: Path) -> None:
    state_file = tmp_path / "state.txt"
    bin_dir = _head_only_gh(tmp_path)
    receipt_file = tmp_path / "receipts" / "claude-r1" / "review-run.json"

    proc = _run_wait_pr_then_write(
        _receipt_args(tmp_path, state_file, "--round", "1"),
        bin_dir,
        receipt_file,
        _receipt("53374ab1e4f488258380dbfbfb7b3ee42f9b1784", 1),
    )
    assert proc.returncode == 0
    expected = f"receipt landed: lane=claude-empirical verdict=approved open_bugs=0 path={receipt_file}"[:200]
    assert proc.stdout.strip() == expected
    assert state_file.read_text(encoding="utf-8").strip() == expected


def test_receipt_from_earlier_head_never_wakes(tmp_path: Path) -> None:
    state_file = tmp_path / "state.txt"
    bin_dir = _head_only_gh(tmp_path)
    receipt_file = tmp_path / "receipts" / "claude-r1" / "review-run.json"

    # A receipt for an earlier head lands after start; only the deadline wakes.
    proc = _run_wait_pr_then_write(
        _receipt_args(tmp_path, state_file, "--deadline", "0.02"),
        bin_dir,
        receipt_file,
        _receipt("0000000000000000000000000000000000000000", 1),
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "deadline: still waiting on receipt"


def test_receipt_wrong_round_never_wakes(tmp_path: Path) -> None:
    state_file = tmp_path / "state.txt"
    bin_dir = _head_only_gh(tmp_path)
    receipt_file = tmp_path / "receipts" / "claude-r1" / "review-run.json"

    proc = _run_wait_pr_then_write(
        _receipt_args(tmp_path, state_file, "--round", "2", "--deadline", "0.02"),
        bin_dir,
        receipt_file,
        _receipt("53374ab1e4f488258380dbfbfb7b3ee42f9b1784", 1),
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "deadline: still waiting on receipt"


def test_receipt_present_at_start_never_wakes(tmp_path: Path) -> None:
    state_file = tmp_path / "state.txt"
    bin_dir = _head_only_gh(tmp_path)
    receipt_file = tmp_path / "receipts" / "claude-r1" / "review-run.json"
    receipt_file.parent.mkdir(parents=True)
    # Matches the current head and round, but was already there at start.
    receipt_file.write_text(json.dumps(_receipt("53374ab1e4f488258380dbfbfb7b3ee42f9b1784", 1)), encoding="utf-8")

    proc = _run_wait_pr(
        _receipt_args(tmp_path, state_file, "--round", "1", "--deadline", "0.02"),
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "deadline: still waiting on receipt"


def test_handback_wake(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    handback_file = tmp_path / "handback.md"

    resp_file.write_text(json.dumps([{"data": {"headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784"}}]), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)

    handback_file.write_text("DONE 2c81f2a72511c3f5bb5ecc975e62368acf77ec32\nSummary of changes", encoding="utf-8")

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--handback", str(handback_file),
            "--state", str(state_file),
            "--poll-gh", "0.05",
            "--poll-file", "0.05",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    expected = f"handback landed: {handback_file} (DONE 2c81f2a72511c3f5bb5ecc975e62368acf77ec32)"
    assert proc.stdout.strip() == expected
    assert state_file.read_text(encoding="utf-8").strip() == expected


def test_ci_head_change_restarts_calm_wait(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    head1 = "53374ab1e4f488258380dbfbfb7b3ee42f9b1784"
    head2 = "64485bc2e4f488258380dbfbfb7b3ee42f9b1784"
    check = [{"workflowName": "ci", "name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"}]
    responses = [
        {"data": {"headRefOid": head1, "statusCheckRollup": check, "workflowRuns": [_workflow_run(2001)]}},
        {"data": {"headRefOid": head2, "statusCheckRollup": check, "workflowRuns": [_workflow_run(2002, "queued", "")] }},
        {"data": {"headRefOid": head2, "statusCheckRollup": check, "workflowRuns": [_workflow_run(2002)]}},
        {"data": {"headRefOid": head2, "statusCheckRollup": check, "workflowRuns": [_workflow_run(2002)]}},
    ]
    resp_file.write_text(json.dumps(responses), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit", "--pr", "1020", "--ci",
            "--expect-checks", "1", "--state", str(state_file),
            "--poll-gh", "0.02", "--poll-file", "0.02",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    expected = "#1020 64485bc2 CI terminal: ci=2002 success"
    assert proc.stdout.strip() == expected
    assert state_file.read_text(encoding="utf-8").strip() == expected


def test_deadline_wake(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"

    pending = {
        "headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784",
        "statusCheckRollup": [{"name": "test", "status": "IN_PROGRESS"}],
    }
    resp_file.write_text(json.dumps([{"data": pending}]), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)

    # 0.002 minutes is 0.12 seconds
    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--ci",
            "--expect-checks", "1",
            "--deadline", "0.002",
            "--state", str(state_file),
            "--poll-gh", "0.05",
            "--poll-file", "0.05",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    expected = "deadline: still waiting on CI"
    assert proc.stdout.strip() == expected
    assert state_file.read_text(encoding="utf-8").strip() == expected


def test_dedupe_via_state(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    head1 = "53374ab1e4f488258380dbfbfb7b3ee42f9b1784"
    head2 = "64485bc2e4f488258380dbfbfb7b3ee42f9b1784"
    already_seen = "#1020 53374ab1 CI terminal: ci=1000 success"
    state_file.write_text(already_seen + "\n", encoding="utf-8")
    check = [{"workflowName": "ci", "name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"}]
    responses = [
        {"data": {"headRefOid": head1, "statusCheckRollup": check}},
        {"data": {"headRefOid": head1, "statusCheckRollup": check}},
        {"data": {"headRefOid": head2, "statusCheckRollup": check, "workflowRuns": [_workflow_run(2000)]}},
        {"data": {"headRefOid": head2, "statusCheckRollup": check, "workflowRuns": [_workflow_run(2000)]}},
    ]
    resp_file.write_text(json.dumps(responses), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit", "--pr", "1020", "--ci",
            "--expect-checks", "1", "--state", str(state_file),
            "--poll-gh", "0.02", "--poll-file", "0.02",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    expected = "#1020 64485bc2 CI terminal: ci=2000 success"
    assert proc.stdout.strip() == expected
    assert state_file.read_text(encoding="utf-8").strip() == expected


def test_line_cap(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"

    long_checks = [
        {
            "workflowName": "ci",
            "name": f"very-long-job-step-name-number-{i}",
            "status": "COMPLETED",
            "conclusion": "SKIPPED",
        }
        for i in range(25)
    ]
    ci_data = {
        "headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784",
        "statusCheckRollup": long_checks,
    }
    resp_file.write_text(json.dumps([{"data": ci_data}]), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--ci",
            "--expect-checks", "25",
            "--state", str(state_file),
            "--poll-gh", "0.05",
            "--poll-file", "0.05",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    out = proc.stdout.strip()
    assert len(out) <= 200
    assert "\n" not in out
    assert out == "#1020 53374ab1 CI terminal: ci=1000 success"


def test_gh_unavailable_retry_and_wake(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"

    failures = [{"rc": 1, "stderr": "API rate limit exceeded"} for _ in range(5)]
    resp_file.write_text(json.dumps(failures), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--ci",
            "--expect-checks", "1",
            "--deadline", "0.003",
            "--state", str(state_file),
            "--poll-gh", "0.02",
            "--poll-file", "0.02",
        ],
        bin_dir,
    )
    assert proc.returncode == 1
    expected = "gh failure at deadline: API rate limit exceeded"
    assert proc.stdout.strip() == expected


def test_run_list_failure_retries_until_deadline_then_exits_nonzero(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    data = {
        "headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784",
        "statusCheckRollup": [_completed("a")],
    }
    resp_file.write_text(
        json.dumps([{"data": data, "run_rc": 1, "run_stderr": "run list failed"}]),
        encoding="utf-8",
    )
    _setup_fake_gh(bin_dir, resp_file)
    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit", "--pr", "1020", "--ci",
            "--expect-checks", "1", "--deadline", "0.003",
            "--state", str(state_file), "--poll-gh", "0.02", "--poll-file", "0.02",
        ],
        bin_dir,
    )
    assert proc.returncode == 1
    assert proc.stdout.strip() == "gh failure at deadline: run list failed"


def test_deadline_always_exits_with_stored_deadline_line(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    stored = "deadline: still waiting on CI"
    # A restart with the same state file: the stored line must not suppress the wake.
    state_file.write_text(stored + "\n", encoding="utf-8")

    pending = {
        "headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784",
        "statusCheckRollup": [{"name": "test", "status": "IN_PROGRESS"}],
    }
    resp_file.write_text(json.dumps([{"data": pending}]), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)

    # _run_wait_pr has a 15 s timeout: a hang raises TimeoutExpired and fails the test.
    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--ci",
            "--expect-checks", "1",
            "--deadline", "0.002",
            "--state", str(state_file),
            "--poll-gh", "0.05",
            "--poll-file", "0.05",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == stored


def test_gh_unavailable_prints_even_with_stored_line(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    stored = "gh unavailable: API rate limit exceeded"
    state_file.write_text(stored + "\n", encoding="utf-8")

    failures = [{"rc": 1, "stderr": "API rate limit exceeded"} for _ in range(5)]
    resp_file.write_text(json.dumps(failures), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--ci",
            "--expect-checks", "1",
            "--deadline", "0.003",
            "--state", str(state_file),
            "--poll-gh", "0.02",
            "--poll-file", "0.02",
        ],
        bin_dir,
    )
    assert proc.returncode == 1
    assert proc.stdout.strip() == "gh failure at deadline: API rate limit exceeded"


def _completed(name: str) -> dict:
    return {"workflowName": "ci", "name": name, "status": "COMPLETED", "conclusion": "SUCCESS"}


def test_ci_waits_for_expected_checks_after_identical_snapshots(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"

    partial = {"headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784", "statusCheckRollup": [_completed("a")]}
    full = {"headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784", "statusCheckRollup": [_completed("a"), _completed("b")]}
    # Two identical one-job snapshots, then the second job registers.
    resp_file.write_text(
        json.dumps([{"data": partial}, {"data": partial}, {"data": full}]), encoding="utf-8"
    )
    _setup_fake_gh(bin_dir, resp_file)

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--ci",
            "--expect-checks", "2",
            "--state", str(state_file),
            "--poll-gh", "0.05",
            "--poll-file", "0.05",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "#1020 53374ab1 CI terminal: ci=1000 success"


def test_late_run_between_calm_polls_delays_terminal(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    head = "53374ab1e4f488258380dbfbfb7b3ee42f9b1784"
    checks = [_completed("a"), _completed("b")]
    older = _workflow_run(3001)
    newer = _workflow_run(3002, created_at="2026-10-30T00:01:00Z")
    responses = [
        {"data": {"headRefOid": head, "statusCheckRollup": checks, "workflowRuns": [older]}},
        {"data": {"headRefOid": head, "statusCheckRollup": checks, "workflowRuns": [newer, older]}},
        {"data": {"headRefOid": head, "statusCheckRollup": checks, "workflowRuns": [newer, older]}},
    ]
    resp_file.write_text(json.dumps(responses), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)
    proc = _run_wait_pr(
        ["--repo", "smithadifd/claude-toolkit", "--pr", "1020", "--ci",
         "--expect-checks", "2", "--state", str(state_file),
         "--poll-gh", "0.02", "--poll-file", "0.02"],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "#1020 53374ab1 CI terminal: ci=3002 success"


def test_cancelled_run_superseded_by_green_is_not_judged(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    head = "53374ab1e4f488258380dbfbfb7b3ee42f9b1784"
    checks = [_completed("a")]
    cancelled = _workflow_run(4001, conclusion="cancelled")
    green = _workflow_run(4002, created_at="2026-10-30T00:01:00Z")
    data = {"headRefOid": head, "statusCheckRollup": checks, "workflowRuns": [green, cancelled]}
    resp_file.write_text(json.dumps([{"data": data}]), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)
    proc = _run_wait_pr(
        ["--repo", "smithadifd/claude-toolkit", "--pr", "1020", "--ci",
         "--expect-checks", "1", "--state", str(state_file),
         "--poll-gh", "0.02", "--poll-file", "0.02"],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "#1020 53374ab1 CI terminal: ci=4002 success"


def test_ci_requires_expect_checks(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    full = {"headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784", "statusCheckRollup": [_completed("a")]}
    resp_file.write_text(json.dumps([{"data": full}]), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--ci",
            "--state", str(state_file),
            "--poll-gh", "0.05",
            "--poll-file", "0.05",
        ],
        bin_dir,
    )
    assert proc.returncode == 2
    assert "--expect-checks" in proc.stderr
    assert proc.stdout == ""


def test_receipt_for_old_head_after_pr_moved_emits_head_moved(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    head_a = "53374ab1e4f488258380dbfbfb7b3ee42f9b1784"
    head_b = "64485bc2e4f488258380dbfbfb7b3ee42f9b1784"
    # The first query sees head A; the PR moves to B before the next query. The
    # long gh poll means only the on-candidate re-read can see B.
    resp_file.write_text(
        json.dumps([{"data": {"headRefOid": head_a}}, {"data": {"headRefOid": head_b}}]),
        encoding="utf-8",
    )
    _setup_fake_gh(bin_dir, resp_file)
    receipt_file = tmp_path / "receipts" / "claude-r1" / "review-run.json"

    proc = _run_wait_pr_then_write(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--receipt-dir", str(tmp_path / "receipts"),
            "--state", str(state_file),
            "--poll-gh", "30",
            "--poll-file", "0.05",
        ],
        bin_dir,
        receipt_file,
        _receipt(head_a, 1),
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "head moved 53374ab1→64485bc2"


def test_expect_checks_holds_back_partial_rollup(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"

    partial = {"headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784", "statusCheckRollup": [_completed("a")]}
    resp_file.write_text(json.dumps([{"data": partial}]), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)

    # One settled check run, but two are expected: only the deadline wakes.
    # The deadline (6 s) leaves room for several calm polls, so a floor that
    # stopped holding the wait would wake CI terminal first.
    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--ci",
            "--expect-checks", "2",
            "--deadline", "0.1",
            "--state", str(state_file),
            "--poll-gh", "0.05",
            "--poll-file", "0.05",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "deadline: still waiting on CI"


def test_expect_checks_wakes_when_present(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"

    full = {"headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784", "statusCheckRollup": [_completed("a"), _completed("b")]}
    resp_file.write_text(json.dumps([{"data": full}]), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--ci",
            "--expect-checks", "2",
            "--state", str(state_file),
            "--poll-gh", "0.05",
            "--poll-file", "0.05",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "#1020 53374ab1 CI terminal: ci=1000 success"


def test_help_names_new_flags() -> None:
    proc = subprocess.run(
        [sys.executable, str(WAIT_PR), "--help"], capture_output=True, text=True, timeout=15
    )
    assert proc.returncode == 0
    assert "--expect-checks" in proc.stdout
    assert "--round" in proc.stdout
    assert "requires --expect-checks" in " ".join(proc.stdout.split())


def test_help_example_parses_and_runs(tmp_path: Path) -> None:
    help_proc = subprocess.run(
        [sys.executable, str(WAIT_PR), "--help"], capture_output=True, text=True, timeout=15
    )
    assert help_proc.returncode == 0
    examples = [line.strip() for line in help_proc.stdout.splitlines() if "scripts/wait-pr --repo" in line]
    assert len(examples) == 1, f"expected one invocation example in --help, got {examples!r}"
    argv = shlex.split(examples[0])
    if argv[-1] == "&":
        argv = argv[:-1]
    assert argv[:2] == ["python3", "scripts/wait-pr"]
    # Keep the example's arguments; only the interpreter and the state path are local.
    argv[0] = sys.executable
    argv[argv.index("--state") + 1] = str(tmp_path / "state.txt")
    argv.extend(["--poll-gh", "0.02", "--calm-interval", "0.01"])
    expect = int(argv[argv.index("--expect-checks") + 1]) if "--expect-checks" in argv else 1

    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    data = {
        "headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784",
        "statusCheckRollup": [_completed(f"job{i}") for i in range(expect)],
    }
    resp_file.write_text(json.dumps([{"data": data}]), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    proc = subprocess.run(argv, capture_output=True, text=True, env=env, cwd=ROOT, timeout=15)
    assert proc.returncode == 0, f"--help example failed to run: {proc.stderr.strip()}"
    assert proc.stdout.strip() == "#1020 53374ab1 CI terminal: ci=1000 success"


def _ok_then_failing_gh(tmp_path: Path, head: str) -> Path:
    """One successful head read, then every later gh call fails."""
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    resp_file.write_text(
        json.dumps([{"data": {"headRefOid": head}}, {"rc": 1, "stderr": "API rate limit exceeded"}]),
        encoding="utf-8",
    )
    _setup_fake_gh(bin_dir, resp_file)
    return bin_dir


def test_receipt_candidate_gh_failures_wake_gh_unavailable(tmp_path: Path) -> None:
    head = "53374ab1e4f488258380dbfbfb7b3ee42f9b1784"
    state_file = tmp_path / "state.txt"
    bin_dir = _ok_then_failing_gh(tmp_path, head)
    receipt_file = tmp_path / "receipts" / "claude-r1" / "review-run.json"

    # The long gh poll leaves only the receipt's confirmation reads to fail.
    proc = _run_wait_pr_then_write(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--receipt-dir", str(tmp_path / "receipts"),
            "--state", str(state_file),
            "--deadline", "0.1",
            "--poll-gh", "30",
            "--poll-file", "0.02",
        ],
        bin_dir,
        receipt_file,
        _receipt(head, 1),
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "gh unavailable: API rate limit exceeded"


def test_handback_candidate_gh_failures_wake_gh_unavailable(tmp_path: Path) -> None:
    head = "53374ab1e4f488258380dbfbfb7b3ee42f9b1784"
    state_file = tmp_path / "state.txt"
    bin_dir = _ok_then_failing_gh(tmp_path, head)
    handback_file = tmp_path / "handback.md"
    handback_file.write_text("DONE 2c81f2a7\n", encoding="utf-8")

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--handback", str(handback_file),
            "--state", str(state_file),
            "--deadline", "0.1",
            "--poll-gh", "30",
            "--poll-file", "0.02",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "gh unavailable: API rate limit exceeded"


def test_gh_failure_count_resets_on_success(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    pending = {
        "headRefOid": "53374ab1e4f488258380dbfbfb7b3ee42f9b1784",
        "statusCheckRollup": [{"name": "test", "status": "IN_PROGRESS"}],
    }
    fail = {"rc": 1, "stderr": "API rate limit exceeded"}
    # Eight failures in all, but never MAX_GH_FAILURES in a row.
    resp_file.write_text(
        json.dumps([fail] * 4 + [{"data": pending}] + [fail] * 4 + [{"data": pending}]),
        encoding="utf-8",
    )
    _setup_fake_gh(bin_dir, resp_file)

    proc = _run_wait_pr(
        [
            "--repo", "smithadifd/claude-toolkit",
            "--pr", "1020",
            "--ci",
            "--expect-checks", "1",
            "--deadline", "0.05",
            "--state", str(state_file),
            "--poll-gh", "0.02",
            "--poll-file", "0.02",
        ],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "deadline: still waiting on CI"


# The shared calm-poll function itself, driven with an injected clock: each
# call is one poll, and `now` is the time it was taken.
HEAD_A = "53374ab1e4f488258380dbfbfb7b3ee42f9b1784"
HEAD_B = "64485bc2e4f488258380dbfbfb7b3ee42f9b1784"


def test_calm_wait_is_terminal_only_on_a_second_poll_a_calm_interval_later() -> None:
    ci_wait = _load_ci_wait()
    state = ci_wait.CalmPollState()
    runs = {"CI": [_workflow_run(10)]}
    observe = ci_wait.observe_calm_runs
    assert observe(state, HEAD_A, runs, now=0.0, calm_interval=60.0) is None
    assert ci_wait.seconds_to_confirmation(state, 20.0, 60.0) == 40.0
    assert observe(state, HEAD_A, runs, now=59.0, calm_interval=60.0) is None
    selected = observe(state, HEAD_A, runs, now=60.0, calm_interval=60.0)
    assert selected is not None and selected["CI"]["databaseId"] == 10
    assert ci_wait.seconds_to_confirmation(state, 61.0, 60.0) is None


def test_calm_wait_run_appearing_between_polls_restarts_the_interval() -> None:
    ci_wait = _load_ci_wait()
    state = ci_wait.CalmPollState()
    older = _workflow_run(20)
    newer = _workflow_run(21, created_at="2026-10-30T00:01:00Z")
    observe = ci_wait.observe_calm_runs
    assert observe(state, HEAD_A, {"CI": [older]}, now=0.0, calm_interval=60.0) is None
    assert observe(state, HEAD_A, {"CI": [newer, older]}, now=60.0, calm_interval=60.0) is None
    assert observe(state, HEAD_A, {"CI": [newer, older]}, now=119.0, calm_interval=60.0) is None
    selected = observe(state, HEAD_A, {"CI": [newer, older]}, now=120.0, calm_interval=60.0)
    assert selected is not None and selected["CI"]["databaseId"] == 21


def test_calm_wait_queued_run_blocks_terminal_and_restarts() -> None:
    ci_wait = _load_ci_wait()
    state = ci_wait.CalmPollState()
    green = _workflow_run(30)
    queued = _workflow_run(31, "queued", "", created_at="2026-10-30T00:01:00Z")
    observe = ci_wait.observe_calm_runs
    assert observe(state, HEAD_A, {"CI": [green]}, now=0.0, calm_interval=60.0) is None
    assert observe(state, HEAD_A, {"CI": [queued, green]}, now=60.0, calm_interval=60.0) is None
    assert observe(state, HEAD_A, {"CI": [queued, green]}, now=600.0, calm_interval=60.0) is None
    assert state.completed_since is None


def test_calm_wait_head_change_restarts_on_the_new_head() -> None:
    ci_wait = _load_ci_wait()
    state = ci_wait.CalmPollState()
    runs = {"CI": [_workflow_run(40)]}
    observe = ci_wait.observe_calm_runs
    assert observe(state, HEAD_A, runs, now=0.0, calm_interval=60.0) is None
    assert observe(state, HEAD_B, runs, now=60.0, calm_interval=60.0) is None
    assert state.head == HEAD_B
    assert observe(state, HEAD_B, runs, now=119.0, calm_interval=60.0) is None
    assert observe(state, HEAD_B, runs, now=120.0, calm_interval=60.0) is not None


def test_calm_wait_judges_newest_non_cancelled_run_and_never_an_all_cancelled_set() -> None:
    ci_wait = _load_ci_wait()
    cancelled = _workflow_run(50, conclusion="cancelled", created_at="2026-10-30T00:02:00Z")
    green = _workflow_run(51, created_at="2026-10-30T00:01:00Z")
    red = _workflow_run(49, conclusion="failure")
    assert ci_wait.judged_run([cancelled, green, red])["databaseId"] == 51
    assert ci_wait.judged_run([cancelled]) is None
    state = ci_wait.CalmPollState()
    observe = ci_wait.observe_calm_runs
    assert observe(state, HEAD_A, {"CI": [cancelled]}, now=0.0, calm_interval=0.0) is None
    assert observe(state, HEAD_A, {"CI": [cancelled]}, now=1.0, calm_interval=0.0) is None


def test_calm_wait_required_workflow_without_a_run_keeps_waiting() -> None:
    ci_wait = _load_ci_wait()
    state = ci_wait.CalmPollState()
    runs = {"CI": [_workflow_run(60)], "Skills CI": []}
    observe = ci_wait.observe_calm_runs
    for now in (0.0, 60.0, 120.0):
        assert observe(
            state, HEAD_A, runs, now=now, calm_interval=60.0,
            required_workflows=["CI", "Skills CI"],
        ) is None
    assert observe(state, HEAD_A, {}, now=180.0, calm_interval=0.0) is None
    assert observe(state, HEAD_A, {}, now=181.0, calm_interval=0.0) is None


def test_calm_wait_unmet_floor_keeps_waiting() -> None:
    ci_wait = _load_ci_wait()
    state = ci_wait.CalmPollState()
    runs = {"CI": [_workflow_run(70)]}
    observe = ci_wait.observe_calm_runs
    for now in (0.0, 60.0, 120.0):
        assert observe(state, HEAD_A, runs, now=now, calm_interval=60.0, ready=False) is None


def test_ci_queued_run_on_the_head_blocks_terminal_until_it_completes(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    head = HEAD_A
    checks = [_completed("a")]
    green = _workflow_run(8001)
    queued = _workflow_run(8002, "queued", "", created_at="2026-10-30T00:01:00Z")
    done = _workflow_run(8002, "completed", "failure", created_at="2026-10-30T00:01:00Z")
    responses = (
        [{"data": {"headRefOid": head, "statusCheckRollup": checks, "workflowRuns": [queued, green]}}] * 3
        + [{"data": {"headRefOid": head, "statusCheckRollup": checks, "workflowRuns": [done, green]}}] * 2
    )
    resp_file.write_text(json.dumps(responses), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)
    proc = _run_wait_pr(
        ["--repo", "smithadifd/claude-toolkit", "--pr", "1020", "--ci",
         "--expect-checks", "1", "--state", str(state_file),
         "--poll-gh", "0.02", "--poll-file", "0.02"],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "#1020 53374ab1 CI terminal: ci=8002 failure"


def test_calm_wait_rerun_attempt_of_the_same_run_restarts_the_interval() -> None:
    """GitHub reuses a run's id for a rerun: a new attempt is a changed run set."""
    ci_wait = _load_ci_wait()
    state = ci_wait.CalmPollState()
    first = {**_workflow_run(80), "attempt": 1}
    rerun = {**_workflow_run(80, conclusion="failure"), "attempt": 2}
    observe = ci_wait.observe_calm_runs
    assert observe(state, HEAD_A, {"CI": [first]}, now=0.0, calm_interval=60.0) is None
    assert observe(state, HEAD_A, {"CI": [rerun]}, now=60.0, calm_interval=60.0) is None
    assert observe(state, HEAD_A, {"CI": [rerun]}, now=119.0, calm_interval=60.0) is None
    selected = observe(state, HEAD_A, {"CI": [rerun]}, now=120.0, calm_interval=60.0)
    assert selected is not None and selected["CI"]["conclusion"] == "failure"


def _moving_head_responses(first_runs: list[dict], moved_runs: list[dict], **first_extra) -> list[dict]:
    """Head A on the first PR read, head B on every read after it."""
    checks = [_completed("a")]
    return [
        {"data": {"headRefOid": HEAD_A, "statusCheckRollup": checks, "workflowRuns": first_runs}, **first_extra},
        {"data": {"headRefOid": HEAD_B, "statusCheckRollup": checks, "workflowRuns": moved_runs}},
    ]


def test_ci_receipt_candidate_on_a_moved_head_restarts_the_ci_wait(tmp_path: Path) -> None:
    """With --ci, the receipt candidate's head re-read that sees a new head
    restarts the CI wait on it instead of waking `head moved`."""
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    receipt_file = tmp_path / "receipts" / "claude-r1" / "review-run.json"
    # The first PR read lands a receipt for head A; the candidate's re-read sees B.
    responses = _moving_head_responses(
        [_workflow_run(3001)], [_workflow_run(3002)],
        write=[[str(receipt_file), json.dumps(_receipt(HEAD_A, 1))]],
    )
    resp_file.write_text(json.dumps(responses), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)
    proc = _run_wait_pr(
        ["--repo", "smithadifd/claude-toolkit", "--pr", "1020", "--ci",
         "--expect-checks", "1", "--receipt-dir", str(tmp_path / "receipts"),
         "--round", "1", "--state", str(state_file),
         "--poll-gh", "0.02", "--poll-file", "0.02"],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "#1020 64485bc2 CI terminal: ci=3002 success"


def test_ci_handback_candidate_on_a_moved_head_restarts_the_ci_wait(tmp_path: Path, tmp_path_factory) -> None:
    """With --ci, the hand-back candidate's head re-read that sees a new head
    restarts the CI wait on it, and the hand-back still wakes."""
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    # A short folder: the printed line, cut at 200 characters, names this file.
    handback_file = tmp_path_factory.mktemp("h") / "handback.md"
    handback_file.write_text("DONE 2c81f2a72511c3f5bb5ecc975e62368acf77ec32\nSummary of changes", encoding="utf-8")
    responses = _moving_head_responses([_workflow_run(3101)], [_workflow_run(3102)])
    resp_file.write_text(json.dumps(responses), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)
    proc = _run_wait_pr(
        ["--repo", "smithadifd/claude-toolkit", "--pr", "1020", "--ci",
         "--expect-checks", "1", "--handback", str(handback_file),
         "--state", str(state_file), "--poll-gh", "0.02", "--poll-file", "0.02"],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == (
        f"handback landed: {handback_file} (DONE 2c81f2a72511c3f5bb5ecc975e62368acf77ec32)"
    )


def _gh_calls(resp_file: Path) -> list[str]:
    return (Path(str(resp_file) + ".calls")).read_text(encoding="utf-8").split("\n")[:-1]


def _mergeable_run(tmp_path: Path, merge_states: list[dict] | None, runs_per_poll: list[list[dict]]):
    """Run `wait-pr --ci` against a fake gh serving mergeable_state reads and run lists."""
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    checks = [_completed("a")]
    responses = [
        {"data": {"headRefOid": HEAD_A, "statusCheckRollup": checks, "workflowRuns": runs}}
        for runs in runs_per_poll
    ]
    resp_file.write_text(json.dumps(responses), encoding="utf-8")
    if merge_states is not None:
        Path(str(resp_file) + ".mergeable").write_text(json.dumps(merge_states), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)
    proc = _run_wait_pr(
        ["--repo", "smithadifd/claude-toolkit", "--pr", "1020", "--ci",
         "--expect-checks", "1", "--state", str(state_file),
         "--poll-gh", "0.02", "--poll-file", "0.02"],
        bin_dir,
    )
    return proc, resp_file, state_file


CONFLICT_LINE = (
    "#1020 CI cannot start: PR has a merge conflict (mergeable_state dirty); resolve it first"
)


def test_dirty_pr_wakes_once_with_the_conflict_line_before_any_ci_read(tmp_path: Path) -> None:
    proc, resp_file, state_file = _mergeable_run(
        tmp_path, [{"state": "dirty"}], [[_workflow_run(9001)]]
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == CONFLICT_LINE
    assert proc.stdout.count("\n") == 1
    assert state_file.read_text(encoding="utf-8").strip() == CONFLICT_LINE
    assert _gh_calls(resp_file) == ["api"]


def test_clean_pr_waits_for_ci_as_before(tmp_path: Path) -> None:
    proc, resp_file, _ = _mergeable_run(tmp_path, [{"state": "clean"}], [[_workflow_run(9002)]])
    assert proc.returncode == 0
    assert proc.stdout.strip() == "#1020 53374ab1 CI terminal: ci=9002 success"
    assert _gh_calls(resp_file).count("api") == 1


def test_unknown_then_dirty_refuses_after_the_re_read(tmp_path: Path) -> None:
    proc, resp_file, _ = _mergeable_run(
        tmp_path, [{"state": "unknown"}, {"state": "dirty"}], [[_workflow_run(9003)]]
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == CONFLICT_LINE
    assert _gh_calls(resp_file) == ["api", "api"]


def test_state_that_stays_unknown_is_read_a_bounded_number_of_times_then_waits(tmp_path: Path) -> None:
    proc, resp_file, _ = _mergeable_run(tmp_path, [{"state": "unknown"}], [[_workflow_run(9004)]])
    assert proc.returncode == 0
    assert proc.stdout.strip() == "#1020 53374ab1 CI terminal: ci=9004 success"
    assert _gh_calls(resp_file).count("api") == 4


def test_deadline_clock_starts_after_the_mergeability_preflight(tmp_path: Path) -> None:
    """The preflight's unknown re-reads sleep 6s in all; that must not eat --deadline."""
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    responses = [
        {"data": {"headRefOid": HEAD_A, "statusCheckRollup": [_completed("a")],
                  "workflowRuns": [_workflow_run(9006)]}}
    ]
    resp_file.write_text(json.dumps(responses), encoding="utf-8")
    Path(str(resp_file) + ".mergeable").write_text(
        json.dumps([{"state": "unknown"}]), encoding="utf-8"
    )
    _setup_fake_gh(bin_dir, resp_file)
    proc = _run_wait_pr(
        ["--repo", "smithadifd/claude-toolkit", "--pr", "1020", "--ci",
         "--expect-checks", "1", "--state", str(state_file),
         "--poll-gh", "0.02", "--poll-file", "0.02", "--calm-interval", "0",
         "--deadline", "0.05"],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "#1020 53374ab1 CI terminal: ci=9006 success"
    assert _gh_calls(resp_file).count("api") == 4


def test_failed_mergeable_state_read_keeps_waiting(tmp_path: Path) -> None:
    proc, resp_file, _ = _mergeable_run(tmp_path, [{"rc": 1}], [[_workflow_run(9005)]])
    assert proc.returncode == 0
    assert proc.stdout.strip() == "#1020 53374ab1 CI terminal: ci=9005 success"
    assert _gh_calls(resp_file).count("api") == 1


def test_rerun_attempt_rising_between_polls_restarts_the_calm_interval(tmp_path: Path) -> None:
    """The run list must ask for `attempt`: a rerun keeps its run id and status."""
    first = {**_workflow_run(9100, conclusion="failure"), "attempt": 1}
    rerun = {**_workflow_run(9100), "attempt": 2}
    bin_dir = tmp_path / "bin"
    resp_file = tmp_path / "gh_responses.json"
    state_file = tmp_path / "state.txt"
    checks = [_completed("a")]
    responses = [
        {"data": {"headRefOid": HEAD_A, "statusCheckRollup": checks, "workflowRuns": [run]}}
        for run in (first, rerun)
    ]
    resp_file.write_text(json.dumps(responses), encoding="utf-8")
    _setup_fake_gh(bin_dir, resp_file)
    proc = _run_wait_pr(
        ["--repo", "smithadifd/claude-toolkit", "--pr", "1020", "--ci",
         "--expect-checks", "1", "--state", str(state_file),
         "--poll-gh", "0.02", "--poll-file", "0.02", "--calm-interval", "0"],
        bin_dir,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "#1020 53374ab1 CI terminal: ci=9100 success"
    # Poll 1 sees attempt 1, poll 2 sees attempt 2 (set changed, interval restarts),
    # poll 3 confirms it. Without `attempt` poll 2 would confirm: only two run lists.
    assert _gh_calls(resp_file).count("run list") == 3
