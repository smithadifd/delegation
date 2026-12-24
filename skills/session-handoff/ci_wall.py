#!/usr/bin/env python3
"""Report successful pull-request CI wall times for a bounded interval."""

from __future__ import annotations

import argparse
import json
import math
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import median

_FIELDS = "conclusion,createdAt,event,status,updatedAt,workflowName"
_RUN_LIMIT = 1000
_PAGE_SIZE = 100
_API_RESULT_CEILING = 1000


@dataclass(frozen=True)
class WorkflowSummary:
    repo: str
    workflow: str
    median_minutes: float
    p90_minutes: float
    count: int
    cancelled: int
    failed: int


def parse_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 timestamp, treating a missing offset as UTC."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


class TruncatedWindow(RuntimeError):
    """Raised when GitHub's results do not cover the requested interval."""

    def __init__(self, since: datetime, oldest: datetime):
        self.since = since
        self.oldest = oldest
        super().__init__(
            f"TRUNCATED: window starts {since.isoformat()}, oldest run {oldest.isoformat()}"
        )


def _api_run(run: dict[str, object]) -> dict[str, object]:
    """Normalize an Actions API run to the fields returned by ``gh run list``."""
    return {
        "conclusion": run.get("conclusion"),
        "createdAt": run.get("created_at"),
        "event": run.get("event"),
        "status": run.get("status"),
        "updatedAt": run.get("updated_at"),
        "workflowName": run.get("name"),
    }


def _api_time(value: datetime) -> str:
    """Format a timestamp as UTC with a Z suffix, safe to place in a query string."""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _next_page_exists(
    repo: str, since: datetime, until: datetime, page: int
) -> bool:
    """Return True unless the page past the result ceiling is verifiably empty."""
    try:
        payload = json.loads(
            subprocess.check_output(
                ["gh", "api", _endpoint(repo, since, until, page)], text=True
            )
        )
    except (subprocess.CalledProcessError, FileNotFoundError, json.JSONDecodeError):
        return True
    return bool(payload.get("workflow_runs"))


def _endpoint(repo: str, since: datetime, until: datetime, page: int) -> str:
    return (
        f"repos/{repo}/actions/runs"
        f"?created={_api_time(since)}..{_api_time(until)}"
        f"&event=pull_request&status=completed&per_page={_PAGE_SIZE}&page={page}"
    )


def fetch_runs(
    repo: str, since: datetime, until: datetime
) -> list[dict[str, object]]:
    """Fetch completed pull-request runs, paging when the initial list is full."""
    command = [
        "gh", "run", "list", "--repo", repo, "--event", "pull_request",
        "--status", "completed", "--limit", str(_RUN_LIMIT), "--json", _FIELDS,
    ]
    runs = json.loads(subprocess.check_output(command, text=True))
    if len(runs) < _RUN_LIMIT:
        return runs

    oldest = min(parse_timestamp(str(run["createdAt"])) for run in runs)
    if oldest <= since:
        return runs

    page = 1
    paged_runs: list[dict[str, object]] = []
    while True:
        endpoint = _endpoint(repo, since, until, page)
        try:
            payload = json.loads(
                subprocess.check_output(["gh", "api", endpoint], text=True)
            )
        except subprocess.CalledProcessError as error:
            covered = paged_runs or runs
            paged_oldest = min(
                parse_timestamp(str(run["createdAt"])) for run in covered
            )
            raise TruncatedWindow(since, paged_oldest) from error
        api_runs = payload.get("workflow_runs", [])
        paged_runs.extend(_api_run(run) for run in api_runs)
        if len(api_runs) < _PAGE_SIZE:
            break
        if len(paged_runs) >= _API_RESULT_CEILING:
            # GitHub serves at most 1000 results per query. Report truncation
            # only if another page actually exists past the ceiling.
            if not _next_page_exists(repo, since, until, page + 1):
                break
            oldest_paged = min(
                parse_timestamp(str(run["createdAt"])) for run in paged_runs
            )
            raise TruncatedWindow(since, oldest_paged)
        page += 1

    return paged_runs


def summarize_runs(
    repo: str,
    runs: Sequence[dict[str, object]],
    since: datetime,
    until: datetime,
) -> list[WorkflowSummary]:
    """Group completed runs by workflow within the half-open creation window."""
    by_workflow: dict[str, dict[str, object]] = {}
    for run in runs:
        if run.get("event") != "pull_request" or run.get("status") != "completed":
            continue
        created = parse_timestamp(str(run["createdAt"]))
        if not since <= created < until:
            continue
        workflow = str(run["workflowName"])
        values = by_workflow.setdefault(
            workflow, {"durations": [], "cancelled": 0, "failed": 0}
        )
        conclusion = run.get("conclusion")
        if conclusion == "cancelled":
            values["cancelled"] = int(values["cancelled"]) + 1
        elif conclusion == "failure":
            values["failed"] = int(values["failed"]) + 1
        elif conclusion == "success":
            updated = parse_timestamp(str(run["updatedAt"]))
            durations = values["durations"]
            assert isinstance(durations, list)
            durations.append((updated - created).total_seconds() / 60)

    summaries = []
    for workflow, values in sorted(by_workflow.items()):
        ordered = sorted(values["durations"])
        if ordered:
            p90 = ordered[math.ceil(0.9 * len(ordered)) - 1]
            median_minutes = median(ordered)
        else:
            p90 = math.nan
            median_minutes = math.nan
        summaries.append(
            WorkflowSummary(
                repo,
                workflow,
                median_minutes,
                p90,
                len(ordered),
                int(values["cancelled"]),
                int(values["failed"]),
            )
        )
    return summaries


def format_report(
    repos: Sequence[str],
    since: datetime,
    until: datetime,
    fetch: Callable[
        [str, datetime, datetime], Sequence[dict[str, object]]
    ] = fetch_runs,
) -> str:
    lines = []
    for repo in repos:
        summaries = summarize_runs(repo, fetch(repo, since, until), since, until)
        if not summaries:
            lines.append(
                f"{repo}\tworkflow=-\tmedian=n/a\tp90=n/a"
                "\tn=0\tcancelled=0\tfailed=0"
            )
            continue
        for summary in summaries:
            median_text = (
                "n/a" if math.isnan(summary.median_minutes)
                else f"{summary.median_minutes:.1f} min"
            )
            p90_text = (
                "n/a" if math.isnan(summary.p90_minutes)
                else f"{summary.p90_minutes:.1f} min"
            )
            lines.append(
                f"{summary.repo}\tworkflow={summary.workflow}"
                f"\tmedian={median_text}\tp90={p90_text}\tn={summary.count}"
                f"\tcancelled={summary.cancelled}\tfailed={summary.failed}"
            )
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", action="append", required=True, help="owner/name (repeatable)")
    parser.add_argument("--since", required=True, type=parse_timestamp, help="inclusive ISO timestamp")
    parser.add_argument("--until", required=True, type=parse_timestamp, help="exclusive ISO timestamp")
    return parser


def main(
    argv: Sequence[str] | None = None,
    fetch: Callable[
        [str, datetime, datetime], Sequence[dict[str, object]]
    ] = fetch_runs,
) -> int:
    args = _parser().parse_args(argv)
    if args.since >= args.until:
        _parser().error("--since must be earlier than --until")
    try:
        print(format_report(args.repo, args.since, args.until, fetch))
    except TruncatedWindow as error:
        print(error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
