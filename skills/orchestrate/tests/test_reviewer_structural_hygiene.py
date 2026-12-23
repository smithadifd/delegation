"""Tests for the reviewer structural hygiene requirement across review forms."""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
ORCHESTRATE_SKILL = REPO_ROOT / "skills" / "orchestrate" / "SKILL.md"
GROK_REVIEW_FORM = (
    REPO_ROOT / "skills" / "orchestrate" / "references" / "grok-review-form.md"
)

# The review forms this repository carries. The reviewer agent is no longer
# one of them: it installs from the pinned skills upstream
# (skills-upstream.pin), so this suite, which runs with no upstream tree,
# cannot read it. test-install-upstream.sh checks the pinned upstream's
# agents/reviewer.md for STRUCTURAL_HYGIENE_LINE (read from this file) instead.
TARGET_FILES = (
    ORCHESTRATE_SKILL,
    GROK_REVIEW_FORM,
)

STRUCTURAL_HYGIENE_LINE = (
    "You own no process, worktree, or stash you did not create. "
    "`pgrep -fl` to look, never `pkill`/`kill` a pid you did not spawn. "
    "Never `cp -R` a worktree. Never bare `git stash` (the stack is shared across worktrees)."
)


def test_structural_hygiene_line_present_in_all_review_forms() -> None:
    for target_path in TARGET_FILES:
        assert target_path.is_file(), f"Target file missing: {target_path}"
        content = target_path.read_text(encoding="utf-8")
        assert STRUCTURAL_HYGIENE_LINE in content, (
            f"Missing structural hygiene line in {target_path}"
        )
        assert content.count(STRUCTURAL_HYGIENE_LINE) == 1, (
            f"Expected structural hygiene line exactly once in {target_path}"
        )


def test_grok_form_return_shape_ends_with_the_interval_record() -> None:
    # The grok-notools adapter refuses a return whose last non-blank line is
    # not its INTERVAL record, so the shape the form inlines ends with one and
    # the form asks for it as the last line.
    content = GROK_REVIEW_FORM.read_text(encoding="utf-8")
    shape = content.split("2. The required return shape", 1)[1].split("3. A one-line PR header", 1)[0]
    block = shape.split("```\n", 2)[1]
    lines = [line.strip() for line in block.splitlines() if line.strip()]
    assert lines[-1] == "INTERVAL: none"
    assert lines[-3:-1] == ["## VERDICT", "<cleared|flagged> — <one sentence>"]
    assert (
        "The last non-blank line of the return is its INTERVAL record, with nothing after it"
        in shape
    )
    assert (
        "`INTERVAL: from <start event>, <start source> to <end event>, <end source> = <duration>`"
        in shape
    )
