"""The work skill merges only through scripts/merge-pr.sh.

merge-pr.sh pins the reviewed head and merges only through the review gate.
A skill that teaches a direct `gh pr merge` call bypasses both, so the skill
text may not contain one anywhere.
"""

from __future__ import annotations

import re
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "SKILL.md"

MERGE_PR_FORM = re.compile(
    r"scripts/merge-pr\.sh <url> <reviewed-commit> --items <ids>"
)


def _text() -> str:
    return SKILL.read_text(encoding="utf-8")


def test_no_bare_gh_pr_merge() -> None:
    hits = [
        (n, line.strip())
        for n, line in enumerate(_text().splitlines(), 1)
        if re.search(r"gh\s+pr\s+merge", line)
    ]
    assert hits == [], f"skills/work/SKILL.md teaches a bare merge: {hits}"


def test_merge_step_names_merge_pr_sh_with_its_full_form() -> None:
    text = _text()
    assert "scripts/merge-pr.sh" in text, "the merge step must name scripts/merge-pr.sh"
    assert MERGE_PR_FORM.search(text), (
        "the merge step must give merge-pr.sh's exact form: "
        "<url> <full sha> --items <ids>"
    )


def test_runner_mode_merges_through_the_same_script() -> None:
    text = _text()
    para = next(
        (p for p in re.split(r"\n\s*\n", text) if p.startswith("In runner mode")),
        "",
    )
    assert "scripts/merge-pr.sh" in para, "runner mode must merge through scripts/merge-pr.sh"
    assert "`merge_head`" in para, "runner mode must pass merge_head as the sha"
