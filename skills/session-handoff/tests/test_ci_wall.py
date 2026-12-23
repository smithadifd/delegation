"""Behavior checks for the read-only pull-request CI wall-time report."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import ci_wall

FIXTURE = Path(__file__).parent / "fixtures" / "ci_wall_runs.json"
REPO = "example/claude-toolkit"


def recorded_runs() -> list[dict[str, object]]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def window(start: str = "2026-09-29T10:00:00Z", end: str = "2026-09-29T11:00:00Z"):
    return ci_wall.parse_timestamp(start), ci_wall.parse_timestamp(end)


def test_reports_median_p90_and_count_per_workflow_from_recorded_runs():
    since, until = window()
    report = ci_wall.format_report(
        [REPO], since, until, lambda _repo, _since, _until: recorded_runs()
    )

    assert report.splitlines() == [
        f"{REPO}\tworkflow=Security\tmedian=12.0 min\tp90=12.0 min\tn=1\tcancelled=0\tfailed=0",
        f"{REPO}\tworkflow=Skills CI\tmedian=30.0 min\tp90=50.0 min\tn=5\tcancelled=1\tfailed=1",
    ]


def test_p90_uses_nearest_rank_for_ten_distinct_durations():
    runs = [
        {
            "event": "pull_request",
            "status": "completed",
            "conclusion": "success",
            "createdAt": "2026-09-29T10:00:00Z",
            "updatedAt": f"2026-09-29T10:{minutes:02d}:00Z",
            "workflowName": "Skills CI",
        }
        for minutes in range(1, 11)
    ]
    since, until = window()

    [summary] = ci_wall.summarize_runs(REPO, runs, since, until)

    assert summary.p90_minutes == 9


def test_empty_window_prints_zero_without_crashing():
    since, until = window("2026-09-30T10:00:00Z", "2026-09-30T11:00:00Z")

    assert ci_wall.format_report(
        [REPO], since, until, lambda _repo, _since, _until: recorded_runs()
    ) == (
        f"{REPO}\tworkflow=-\tmedian=n/a\tp90=n/a"
        "\tn=0\tcancelled=0\tfailed=0"
    )


def test_non_success_runs_are_excluded():
    since, until = window()
    summaries = ci_wall.summarize_runs(REPO, recorded_runs(), since, until)
    skills = next(summary for summary in summaries if summary.workflow == "Skills CI")

    assert skills.count == 5
    assert skills.p90_minutes == 50


def test_window_uses_inclusive_since_and_exclusive_until_bounds():
    since, until = window("2026-09-29T10:00:00Z", "2026-09-29T10:01:00Z")

    assert ci_wall.format_report(
        [REPO], since, until, lambda _repo, _since, _until: recorded_runs()
    ) == (
        f"{REPO}\tworkflow=Skills CI\tmedian=10.0 min\tp90=10.0 min"
        "\tn=1\tcancelled=0\tfailed=0"
    )


def test_naive_since_bound_filters_as_utc():
    _, until = window()
    naive_since = ci_wall.parse_timestamp("2026-09-29T10:00:00")
    utc_since = ci_wall.parse_timestamp("2026-09-29T10:00:00Z")

    assert naive_since == utc_since

    naive_report = ci_wall.format_report(
        [REPO],
        naive_since,
        until,
        lambda _repo, _since, _until: recorded_runs(),
    )
    utc_report = ci_wall.format_report(
        [REPO],
        utc_since,
        until,
        lambda _repo, _since, _until: recorded_runs(),
    )

    assert naive_report == utc_report


def full_initial_runs() -> list[dict[str, object]]:
    return [recorded_runs()[0]] * 1000


def api_run(created: str = "2026-09-15T00:00:00Z") -> dict[str, object]:
    return {
        "conclusion": "success",
        "created_at": created,
        "event": "pull_request",
        "status": "completed",
        "updated_at": "2026-09-15T00:10:00Z",
        "name": "Skills CI",
    }


def test_full_initial_result_pages_back_for_requested_window(monkeypatch):
    initial_runs = full_initial_runs()
    assert len(initial_runs) == 1000
    calls = []

    def check_output(command, text):
        calls.append(command)
        if command[1:3] == ["run", "list"]:
            return json.dumps(initial_runs)
        return json.dumps({"workflow_runs": [api_run()]})

    monkeypatch.setattr(ci_wall.subprocess, "check_output", check_output)
    since, until = window("2026-09-14T00:00:00Z", "2026-09-16T00:00:00Z")

    runs = ci_wall.fetch_runs(REPO, since, until)

    assert len(runs) == 1
    assert calls[1][0:2] == ["gh", "api"]
    assert "created=2026-09-14T00:00:00Z..2026-09-16T00:00:00Z" in calls[1][2]
    assert "+" not in calls[1][2]


def test_api_failure_while_paging_reports_truncated_and_exits_nonzero(
    monkeypatch, capsys
):
    def check_output(command, text):
        if command[1:3] == ["run", "list"]:
            return json.dumps(full_initial_runs())
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(ci_wall.subprocess, "check_output", check_output)

    result = ci_wall.main(
        ["--repo", REPO, "--since", "2026-09-14T00:00:00Z",
         "--until", "2026-09-16T00:00:00Z"]
    )

    assert result == 1
    assert capsys.readouterr().out.strip() == (
        "TRUNCATED: window starts 2026-09-14T00:00:00+00:00, "
        "oldest run 2026-09-29T10:00:00+00:00"
    )


def paging_stub(monkeypatch, extra_page):
    """Serve 10 full pages, then ``extra_page`` for the page past the ceiling."""
    full_page = {"workflow_runs": [api_run("2026-09-15T00:00:00Z")] * 100}
    pages = []

    def check_output(command, text):
        if command[1:3] == ["run", "list"]:
            return json.dumps(full_initial_runs())
        pages.append(command[2])
        if len(pages) <= 10:
            return json.dumps(full_page)
        if isinstance(extra_page, Exception):
            raise extra_page
        if isinstance(extra_page, str):
            return extra_page
        return json.dumps(extra_page)

    monkeypatch.setattr(ci_wall.subprocess, "check_output", check_output)
    return pages


def run_main():
    return ci_wall.main(
        ["--repo", REPO, "--since", "2026-09-14T00:00:00Z",
         "--until", "2026-09-16T00:00:00Z"]
    )


def test_ceiling_with_another_page_reports_truncated(monkeypatch, capsys):
    paging_stub(monkeypatch, {"workflow_runs": [api_run("2026-09-14T12:00:00Z")]})

    assert run_main() == 1
    assert capsys.readouterr().out.strip() == (
        "TRUNCATED: window starts 2026-09-14T00:00:00+00:00, "
        "oldest run 2026-09-15T00:00:00+00:00"
    )


def test_exactly_one_thousand_runs_with_no_next_page_is_complete(
    monkeypatch, capsys
):
    pages = paging_stub(monkeypatch, {"workflow_runs": []})

    assert run_main() == 0
    assert len(pages) == 11
    assert pages[10].endswith("&page=11"), pages[10]
    assert pages[10].removesuffix("&page=11") == pages[9].removesuffix("&page=10")
    assert "per_page=100&" in pages[10]
    assert "n=1000" in capsys.readouterr().out


def test_ceiling_probe_failure_is_treated_as_truncated(monkeypatch, capsys):
    paging_stub(monkeypatch, subprocess.CalledProcessError(1, ["gh"]))

    assert run_main() == 1
    assert capsys.readouterr().out.startswith("TRUNCATED:")


def test_ceiling_probe_missing_gh_reports_truncated(monkeypatch, capsys):
    paging_stub(monkeypatch, FileNotFoundError("gh"))

    assert run_main() == 1
    assert capsys.readouterr().out.startswith("TRUNCATED:")


def test_ceiling_probe_invalid_json_reports_truncated(monkeypatch, capsys):
    paging_stub(monkeypatch, "not JSON")

    assert run_main() == 1
    assert capsys.readouterr().out.startswith("TRUNCATED:")


def test_main_reports_truncated_window_and_exits_nonzero(capsys):
    since, until = window("2026-09-14T00:00:00Z", "2026-09-16T00:00:00Z")

    def truncated(_repo, _since, _until):
        raise ci_wall.TruncatedWindow(
            since, ci_wall.parse_timestamp("2026-09-15T00:00:00Z")
        )

    result = ci_wall.main(
        ["--repo", REPO, "--since", since.isoformat(), "--until", until.isoformat()],
        truncated,
    )

    assert result == 1
    assert capsys.readouterr().out.strip() == (
        "TRUNCATED: window starts 2026-09-14T00:00:00+00:00, "
        "oldest run 2026-09-15T00:00:00+00:00"
    )
