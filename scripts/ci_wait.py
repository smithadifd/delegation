#!/usr/bin/env python3
"""One calm-poll CI wait, shared by `wait-pr --ci` and `review run`.

Invariant: a CI wait reports terminal only when every run on the PR's current
head SHA is completed and no new run on that head appeared across two calm
polls. Each caller reads `gh run list --commit <head>` (databaseId, status,
conclusion, createdAt, and `review run` also attempt), groups the runs by
workflow, and hands every poll to observe_calm_runs() with the time it was
taken. A rerun keeps its run's databaseId and raises its attempt, so the run
set is the (databaseId, attempt) pairs seen:

(a) any run on the head queued or in progress: keep waiting;
(b) every run completed, and the same run set seen again on a poll at least
    `calm_interval` seconds after the first poll that saw it: terminal, judged
    on the newest non-cancelled run per workflow;
(c) a different head: the observation restarts on the new head;
(d) a failed read: the caller skips that poll and keeps waiting until its
    deadline, then exits non-zero naming the failure.

Nothing here sleeps or reads a clock. The callers own the poll loop, so the
interval, the clock and the sleep stay at their boundary.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

RunSignature = tuple[tuple[str, tuple[tuple[int, int], ...]], ...]


class CalmPollState:
    """The completed run set last seen on one head, and when it was first seen.

    A plain class rather than a dataclass: both callers load this file by path
    without registering it in sys.modules, which dataclasses need.
    """

    def __init__(self) -> None:
        self.head: str | None = None
        self.signature: RunSignature | None = None
        self.completed_since: float | None = None
        self.confirmed = False

    def reset(self, head: str | None = None) -> None:
        self.head = head
        self._restart()

    def _restart(self) -> None:
        self.signature = None
        self.completed_since = None
        self.confirmed = False


def run_attempt(run: Mapping[str, Any]) -> int:
    """The run's attempt number, or 0 when the caller did not request it.

    GitHub reuses a run's databaseId for every rerun attempt, so the attempt
    is what tells a rerun from the attempt it replaced.
    """
    attempt = run.get("attempt")
    if isinstance(attempt, int) and not isinstance(attempt, bool):
        return attempt
    return 0


def judged_run(runs: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The newest non-cancelled run of one workflow, or None if every run was cancelled.

    A cancelled run superseded by a newer run of the same workflow on the head
    is never judged.
    """
    candidates = [run for run in runs if str(run.get("conclusion", "")).lower() != "cancelled"]
    if not candidates:
        return None
    return max(candidates, key=lambda run: (str(run.get("createdAt", "")), int(run["databaseId"])))


def observe_calm_runs(
    state: CalmPollState,
    head: str,
    runs_by_workflow: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    now: float,
    calm_interval: float,
    required_workflows: Sequence[str] | None = None,
    ready: bool = True,
) -> dict[str, Mapping[str, Any]] | None:
    """Return the judged run per workflow once the head's run set is calm, else None.

    `runs_by_workflow` is one successful poll of every run on `head`.
    `required_workflows`, when given, names workflows that must each have a
    run; otherwise every workflow in the poll is judged. `ready` is False while
    a caller-specific floor is unmet (wait-pr's --expect-checks), which keeps
    waiting. The first all-completed poll records the set of (run id, attempt)
    pairs; a later poll at least `calm_interval` seconds after it, with the same
    set, returns it. A head change, a changed run set (a rerun attempt of the
    same run included), a queued or in-progress run, a workflow with no run, or
    one whose every run was cancelled restarts the observation.
    """
    if state.head != head:
        state.reset(head)

    workflows = (
        list(required_workflows) if required_workflows is not None else sorted(runs_by_workflow)
    )
    if not ready or not workflows or any(not runs_by_workflow.get(name) for name in workflows):
        state._restart()
        return None

    signature_rows: list[tuple[str, tuple[int, ...]]] = []
    selected: dict[str, Mapping[str, Any]] = {}
    for workflow in workflows:
        runs = runs_by_workflow[workflow]
        if any(str(run.get("status", "")).lower() != "completed" for run in runs):
            state._restart()
            return None
        judged = judged_run(runs)
        if judged is None:
            state._restart()
            return None
        signature_rows.append(
            (
                workflow,
                tuple(sorted((int(run["databaseId"]), run_attempt(run)) for run in runs)),
            )
        )
        selected[workflow] = judged

    signature = tuple(signature_rows)
    if signature != state.signature:
        state.signature = signature
        state.completed_since = now
        state.confirmed = False
        return None
    if state.completed_since is None or now - state.completed_since < calm_interval:
        return None
    state.confirmed = True
    return selected


def seconds_to_confirmation(state: CalmPollState, now: float, calm_interval: float) -> float | None:
    """Seconds until the confirming calm poll is due, or None when none is awaited.

    A caller polling slower than `calm_interval` may shorten its next sleep to
    this, so the confirming poll is not a whole poll interval late. None means
    no completed run set is awaiting confirmation, or it was already confirmed.
    """
    if state.completed_since is None or state.confirmed:
        return None
    return max(0.0, calm_interval - (now - state.completed_since))
