from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "skills" / "orchestrate" / "row_resume.py"
SPEC = importlib.util.spec_from_file_location("row_resume", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
row_resume = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(row_resume)


def _request(tmp_path: Path, **overrides):
    worktree = tmp_path / "row-worktree"
    handback = tmp_path / "handback" / "DI4-r3"
    worktree.mkdir(parents=True)
    handback.mkdir(parents=True)
    request = {
        "row": {
            "id": "DI4",
            "round": 3,
            "worktree": str(worktree),
            "handback": str(handback),
        },
        "driver": "omp-sol",
        "failed_pool": "gpt-primary",
        "burn_override": False,
        "pools": [
            {
                "id": "gpt-primary",
                "family": "gpt",
                "tier": "primary",
                "eligible": True,
                "low": True,
            },
            {
                "id": "claude-primary",
                "family": "claude",
                "tier": "primary",
                "eligible": True,
                "low": False,
            },
            {
                "id": "grok-small",
                "family": "grok",
                "tier": "secondary",
                "eligible": True,
                "low": False,
            },
        ],
        "lanes": [
            {
                "id": "review-r3",
                "harness": "omp",
                "provider": "xai-oauth",
                "model": "xai-oauth/grok-4.6",
            }
        ],
    }
    request.update(overrides)
    return request


def test_small_pool_cannot_cover_for_another_small_pool(tmp_path: Path) -> None:
    request = _request(tmp_path, failed_pool="gpt-small-a")
    request["pools"][0]["eligible"] = False
    request["pools"][0]["low"] = False
    request["pools"][1]["eligible"] = False
    request["pools"][2]["eligible"] = False
    request["pools"].extend(
        [
            {
                "id": "gpt-small-a",
                "family": "gpt",
                "tier": "secondary",
                "eligible": True,
                "low": True,
            },
            {
                "id": "gpt-small-b",
                "family": "gpt",
                "tier": "secondary",
                "eligible": True,
                "low": False,
            },
        ]
    )

    decision = row_resume.plan_resume(request)

    assert decision["action"] == "refuse-invalid-snapshot", (
        "secondary fallback covered for another secondary instead of refusing"
    )
    assert decision["ask_andrew"] is False
    assert "selected_pool" not in decision


def test_failed_primary_selects_eligible_other_primary(tmp_path: Path) -> None:
    decision = row_resume.plan_resume(_request(tmp_path))

    assert decision["action"] == "resume", decision
    assert decision["selected_pool"] == "claude-primary", (
        "hard GPT failure did not select the eligible Claude primary"
    )
    assert decision["driver"] == "claude-code"
    assert decision["switched_driver"] is True
    assert decision["wait_for_reset"] is False


def test_failed_claude_primary_switches_to_omp_sol(tmp_path: Path) -> None:
    request = _request(
        tmp_path,
        driver="claude-code",
        failed_pool="claude-primary",
    )
    request["pools"][0]["low"] = False
    request["pools"][1]["low"] = True

    decision = row_resume.plan_resume(request)

    assert decision["selected_pool"] == "gpt-primary"
    assert decision["driver"] == "omp-sol", (
        "hard Claude failure did not switch the driver to OMP Sol"
    )
    assert decision["switched_driver"] is True
    assert decision["wait_for_reset"] is False


def test_only_both_low_without_override_flags_andrew(tmp_path: Path) -> None:
    request = _request(tmp_path)
    request["pools"][1]["low"] = True

    decision = row_resume.plan_resume(request)

    assert decision["action"] == "flag-andrew", (
        "both low primaries without a burn override must flag Andrew"
    )
    assert decision["ask_andrew"] is True
    assert decision["reason"] == "both_primary_pools_low_no_burn_override"
    assert decision["wait_for_reset"] is False


def test_burn_override_resumes_on_low_live_primary_without_flag(tmp_path: Path) -> None:
    request = _request(tmp_path, burn_override=True)
    request["pools"][1]["low"] = True

    decision = row_resume.plan_resume(request)

    assert decision["action"] == "resume", decision
    assert decision["selected_pool"] == "claude-primary"
    assert decision["ask_andrew"] is False
    assert decision["burn_override_applied"] is True


def test_resume_reuses_exact_row_paths_and_identity(tmp_path: Path) -> None:
    request = _request(tmp_path)
    original_row = dict(request["row"])

    decision = row_resume.plan_resume(request)

    assert decision["row"] == original_row, (
        "resume changed the row id, round, worktree, or hand-back identity"
    )
    assert decision["reuse"] == {
        "worktree": original_row["worktree"],
        "handback": original_row["handback"],
    }, "resume did not reuse the existing worktree and hand-back paths"


def test_claude_driver_keeps_omp_non_claude_lanes(tmp_path: Path) -> None:
    request = _request(
        tmp_path,
        driver="claude-code",
        failed_pool="grok-small",
    )
    request["pools"][0]["low"] = False
    original_lanes = json.loads(json.dumps(request["lanes"]))

    decision = row_resume.plan_resume(request)

    assert decision["driver"] == "claude-code"
    assert decision["lanes"] == original_lanes, (
        "Claude driver rewrote an OMP lane onto the driver's provider"
    )
    assert decision["lanes"][0]["harness"] == "omp"
    assert decision["lanes"][0]["provider"] == "xai-oauth"


def test_cli_prints_plan_but_launches_nothing(tmp_path: Path) -> None:
    request = _request(tmp_path)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, str(SCRIPT), str(request_path)],
        capture_output=True,
        text=True,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""
    decision = json.loads(completed.stdout)
    assert decision["action"] == "resume"
    assert decision["row"] == request["row"]
    assert decision["selected_pool"] == "claude-primary"


def test_missing_existing_handback_is_refused(tmp_path: Path) -> None:
    request = _request(tmp_path)
    request["row"]["handback"] = str(tmp_path / "missing-handback")

    try:
        row_resume.plan_resume(request)
    except row_resume.ResumeError as error:
        assert str(error) == "row.handback must be an existing absolute path"
    else:
        raise AssertionError("missing hand-back path was accepted")


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("duplicate_primary", "pools must contain exactly one GPT and one Claude primary"),
        ("missing_primary", "pools must contain exactly one GPT and one Claude primary"),
        ("duplicate_id", "duplicate pool id: gpt-primary"),
        ("non_boolean_eligible", "pools[1].eligible must be a boolean"),
        ("non_boolean_low", "pools[1].low must be a boolean"),
        ("non_boolean_override", "burn_override must be a boolean"),
        ("invalid_driver", "driver must be omp-sol or claude-code"),
        ("absent_failed_pool", "failed_pool is absent from pools"),
        ("missing_worktree", "row.worktree must be an existing absolute directory"),
        ("missing_handback", "row.handback must be an existing absolute path"),
        ("bad_round", "row.round must be a positive integer"),
        ("non_array_lanes", "lanes must be an array"),
    ],
)
def test_snapshot_refusal_matrix(tmp_path: Path, case: str, expected: str) -> None:
    request = _request(tmp_path)
    if case == "duplicate_primary":
        request["pools"][2].update(family="gpt", tier="primary")
    elif case == "missing_primary":
        request["pools"][1]["tier"] = "secondary"
    elif case == "duplicate_id":
        request["pools"][2]["id"] = "gpt-primary"
    elif case == "non_boolean_eligible":
        request["pools"][1]["eligible"] = 1
    elif case == "non_boolean_low":
        request["pools"][1]["low"] = "false"
    elif case == "non_boolean_override":
        request["burn_override"] = 0
    elif case == "invalid_driver":
        request["driver"] = "unknown"
    elif case == "absent_failed_pool":
        request["failed_pool"] = "not-in-snapshot"
    elif case == "missing_worktree":
        request["row"]["worktree"] = str(tmp_path / "missing-worktree")
    elif case == "missing_handback":
        request["row"]["handback"] = str(tmp_path / "missing-handback")
    elif case == "bad_round":
        request["row"]["round"] = 0
    elif case == "non_array_lanes":
        request["lanes"] = {"id": "review-r3"}

    with pytest.raises(row_resume.ResumeError) as error:
        row_resume.plan_resume(request)
    assert str(error.value) == expected, f"{case} was not refused as expected"


@pytest.mark.parametrize(
    ("case", "action", "reason", "selected_pool", "driver", "ask_andrew"),
    [
        ("no_live_primary", "refuse-invalid-snapshot", "no_eligible_live_primary", None, "omp-sol", False),
        ("both_low", "flag-andrew", "both_primary_pools_low_no_burn_override", None, "omp-sol", True),
        ("both_low_override", "resume", "eligible_primary", "claude-primary", "claude-code", False),
        ("healthy_primary", "resume", "eligible_primary", "claude-primary", "claude-code", False),
    ],
)
def test_primary_decision_matrix(
    tmp_path: Path,
    case: str,
    action: str,
    reason: str,
    selected_pool: str | None,
    driver: str,
    ask_andrew: bool,
) -> None:
    request = _request(tmp_path)
    request["row"]["external_ref"] = {"source": "existing-row"}
    request["lanes"].append({"id": "build-r3", "options": {"priority": [1, 2]}})
    if case == "no_live_primary":
        request["pools"][1]["eligible"] = False
    elif case in ("both_low", "both_low_override"):
        request["pools"][1]["low"] = True
    if case == "both_low_override":
        request["burn_override"] = True
    original_row = copy.deepcopy(request["row"])
    original_lanes = copy.deepcopy(request["lanes"])

    decision = row_resume.plan_resume(request)

    assert decision["action"] == action, f"{case} chose the wrong action"
    assert decision["reason"] == reason, f"{case} gave the wrong reason"
    assert decision["ask_andrew"] is ask_andrew
    assert decision["wait_for_reset"] is False
    assert decision["driver"] == driver
    assert decision["row"] == original_row, f"{case} changed the existing row"
    assert decision["lanes"] == original_lanes, f"{case} changed the existing lanes"
    assert decision["reuse"] == {
        "worktree": original_row["worktree"],
        "handback": original_row["handback"],
    }
    if selected_pool is None:
        assert "selected_pool" not in decision
    else:
        assert decision["selected_pool"] == selected_pool
        assert decision["selected_family"] == "claude"
        assert decision["switched_driver"] is True
        assert decision["burn_override_applied"] is (case == "both_low_override")


@pytest.mark.parametrize("source", ["file", "stdin"])
def test_cli_input_matrix(tmp_path: Path, source: str) -> None:
    request = _request(tmp_path, failed_pool="not-in-snapshot")
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, str(SCRIPT), str(request_path) if source == "file" else "-"],
        input=json.dumps(request) if source == "stdin" else None,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert completed.returncode == 2, f"{source} accepted an invalid snapshot"
    assert completed.stdout == ""
    assert completed.stderr == "row_resume_refused: failed_pool is absent from pools\n"
