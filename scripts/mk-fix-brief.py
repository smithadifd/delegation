#!/usr/bin/env python3
"""Render a fix brief from a draft, with the requested history instruction."""

import argparse
from pathlib import Path


DEFAULT_HISTORY = "History: make a new commit; never amend and never force-push. The orchestrator lands it with a plain push."
HANDBACK_SHAPE = (
    "The return check wants this exact hand-back shape: an unfenced mutation "
    "table (never inside a fence) whose RED cells carry the verbatim failure "
    "line, not only `N failed`. Worked example:\n"
    "\n"
    "| # | mutation | targeted test | guarded condition | verbatim RED | verbatim GREEN |\n"
    "|---|---|---|---|---|---|\n"
    "| M1 | `...` → `...` | `test_...` | the branch the test claims to guard | "
    "`1 failed in 0.03s` — AssertionError: expected observed RED | "
    "`1 passed in 0.02s` |"
)
PINNED_BUG_RULE = (
    "For a tests-only task, if a test pins behavior confirmed to be wrong, "
    "file a GitHub issue in that repository before finishing. Write it for a "
    "human, with expected and actual behavior, a concise reproduction, and "
    "impact; omit internal tooling and task-tracking wording. Link the issue "
    "from the test beside the passing assertion. Network-capable builders may "
    "use `gh issue create` for this purpose. If the sandbox has no network, "
    "write the issue title and body under `## Pending GitHub issue` in the "
    "hand-back and mark the assertion comment `issue: pending (hand-back)`. "
    "The orchestrator files that issue and replaces the pending comment with "
    "its link before review. If filing fails, report the failure and do not "
    "present the pinned bug as resolved."
)


def _with_handback_shape(draft: str, *, from_template: bool = False) -> str:
    if from_template or HANDBACK_SHAPE in draft:
        return draft
    return f"{HANDBACK_SHAPE}\n\n{draft}"


def render(
    draft: str,
    *,
    unattended: bool,
    row_history: str | None,
    from_template: bool = False,
) -> str:
    if not unattended and row_history is not None:
        raise ValueError("a row history override requires --unattended")
    body = _with_handback_shape(draft, from_template=from_template)
    if not unattended:
        return f"{PINNED_BUG_RULE}\n\n{body}"
    history = row_history if row_history is not None else DEFAULT_HISTORY
    if not history.strip():
        raise ValueError("row history override must not be empty")
    return f"{history}\n\n{PINNED_BUG_RULE}\n\n{body}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("draft", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--unattended", action="store_true")
    parser.add_argument("--row-history", help="explicit instruction from the row")
    args = parser.parse_args()
    try:
        brief = render(
            args.draft.read_text(encoding="utf-8"),
            unattended=args.unattended,
            row_history=args.row_history,
        )
    except ValueError as exc:
        parser.error(str(exc))
    args.output.write_text(brief, encoding="utf-8")


if __name__ == "__main__":
    main()
