#!/usr/bin/env python3
"""Claim-shaped SHA detection for the claimed-commit guard."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "scripts" / "lib" / "claimed-commit-check.sh"

REAL_CLAIM_SHAPES = (
    pytest.param(
        "## Commit\n\n- `{sha} feat(component): change`\n",
        id="bullet-sha-and-subject-code-span",
    ),
    pytest.param(
        "## Commit\n\n`{sha}` — `fix(component): change`\n",
        id="sha-and-separate-subject-code-spans",
    ),
    pytest.param(
        "## Commits\n\n"
        "- Merge: `{before} chore: merge base`\n"
        "- Fix: `{sha} fix(component): change`\n",
        id="multi-line-merge-and-fix",
    ),
    pytest.param(
        "## Commit (sha + subject)\n\n{sha} fix(component): change\n",
        id="commit-sha-subject-heading",
    ),
    pytest.param(
        "## 1. Commit Hash\n- **Exact commit hash**: `{sha}`\n",
        id="numbered-exact-hash-field",
    ),
    pytest.param(
        "## 1. Commit Hash\n`{sha}`\n",
        id="numbered-commit-hash",
    ),
    pytest.param(
        "## 1. Exact Commit Hash\n`{sha}`\n",
        id="numbered-exact-commit-hash",
    ),
    pytest.param(
        "## Exact Commit Hash\n`{sha}`\n",
        id="exact-commit-hash",
    ),
    pytest.param(
        "## Commit\n\n`{sha}`\n",
        id="bare-sha",
    ),
    pytest.param(
        "## Commit\n\n`{sha}` (`fix(component): change`)\n",
        id="parenthesized-subject",
    ),
    pytest.param(
        "## Commit\n\n- SHA: `{sha}`\n",
        id="sha-field",
    ),
    pytest.param(
        "## Result\n\n- Final HEAD: `{sha}`\n",
        id="same-line-final-head",
    ),
)

CITATION_LINES = (
    "Base: `{sha}`",
    "Comparison: `{sha}`",
    "Detached origin/main worktree at `{sha}`",
    "Reproduces at `{sha}`",
    "Compared against `{sha}`",
    "Main at `{sha}`",
    "PR: `{sha}`",
    "Run: `{sha}`",
    "CI: `{sha}`",
    "Review base: `{sha}`",
    "Merge-base: `{sha}`",
    "Before-HEAD: `{sha}`",
)

DIRECT_CITATION_LINES = (
    pytest.param("Detached origin/main worktree at {sha}", id="detached-worktree-at"),
    pytest.param("compared against main {sha}", id="compared-against-main"),
    pytest.param("review base {sha}", id="review-base"),
    pytest.param("merge-base {sha}", id="merge-base"),
    pytest.param("merge base {sha}", id="merge-base-spaced"),
    pytest.param("main at {sha}", id="main-at"),
    pytest.param("base: {sha}", id="base"),
    pytest.param("At base `{sha}`", id="at-base"),
    pytest.param("against the base {sha}", id="against-the-base"),
    pytest.param("- Comparison base: {sha}", id="comparison-base"),
    pytest.param("REVIEW_BASE_SHA={sha}", id="review-base-sha-env"),
    pytest.param("| Base | {sha} |", id="table-row-base"),
    pytest.param("PR #123 at {sha}", id="pr-number"),
    pytest.param("CI run 456 at {sha}", id="ci-run-number"),
)


@pytest.fixture
def commit_repo(tmp_path: Path) -> dict[str, object]:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_CONFIG_SYSTEM="/dev/null",
        LC_ALL="C",
        LANG="C",
    )

    def git(*args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        return result.stdout.strip()

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "base")
    ancestor = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "main head")
    before = git("rev-parse", "HEAD")
    git("checkout", "-q", "-b", "sibling", ancestor)
    git("commit", "-q", "--allow-empty", "-m", "foreign one")
    foreign_one = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "foreign two")
    foreign_two = git("rev-parse", "HEAD")
    git("checkout", "-q", "main")
    git("commit", "-q", "--allow-empty", "-m", "moved head")
    moved_head = git("rev-parse", "HEAD")

    return {
        "path": repo,
        "env": env,
        "ancestor": ancestor,
        "before": before,
        "moved_head": moved_head,
        "foreign_one": foreign_one,
        "foreign_two": foreign_two,
    }


def run_check(
    commit_repo: dict[str, object],
    tmp_path: Path,
    text: str,
    *,
    after: str | None = None,
) -> subprocess.CompletedProcess[str]:
    handback = tmp_path / "handback"
    handback.mkdir()
    (handback / "handback.md").write_text(text, encoding="utf-8")
    before = str(commit_repo["before"])
    return subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; check_claimed_commit_vs_head "$2" "$3" "$4" "$5"',
            "claimed-commit-test",
            str(HELPER),
            str(commit_repo["path"]),
            str(handback),
            before,
            after or before,
        ],
        check=False,
        capture_output=True,
        text=True,
        env=commit_repo["env"],
    )


def test_foreign_sha_detached_worktree_comparison_is_not_claim(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    short_sha = str(commit_repo["foreign_one"])[:8]
    result = run_check(
        commit_repo,
        tmp_path,
        f"Detached `origin/main` worktree at `{short_sha}`, exit 1:\n",
    )
    assert result.returncode == 0, result.stderr


def test_foreign_sha_comparison_contexts_are_not_claims(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = commit_repo["foreign_one"]
    result = run_check(
        commit_repo,
        tmp_path,
        f"compared against main {foreign}\nreproduces on main {foreign}\n",
    )
    assert result.returncode == 0, result.stderr


def test_foreign_sha_citations_inside_commit_section_are_not_claims(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = str(commit_repo["foreign_one"])
    citations = "\n".join(line.format(sha=foreign) for line in CITATION_LINES)
    result = run_check(commit_repo, tmp_path, f"## Commit\n\n{citations}\n")
    assert result.returncode == 0, (
        "citation lines inside a commit section should not be claims; "
        f"got {result.returncode}; stderr={result.stderr!r}"
    )


@pytest.mark.parametrize("line", DIRECT_CITATION_LINES)
def test_foreign_sha_direct_citation_inside_commit_section_is_not_claim(
    commit_repo: dict[str, object], tmp_path: Path, line: str
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(
        commit_repo,
        tmp_path,
        f"## Commit\n\n{line.format(sha=foreign)}\n",
    )
    assert result.returncode == 0, (
        "a citation phrase directly labeling the SHA should not be a claim; "
        f"line={line!r}; got {result.returncode}; stderr={result.stderr!r}"
    )


def test_foreign_sha_fix_with_parenthesized_ci_is_claim(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(
        commit_repo,
        tmp_path,
        f"## Commit\n\n- Fix (CI): {foreign}\n",
    )
    assert result.returncode == 87, (
        "Fix (CI) is a claim label, not a citation labeling the SHA; "
        f"got {result.returncode}; stderr={result.stderr!r}"
    )


def test_foreign_sha_incidental_ci_in_prefix_is_claim(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(
        commit_repo,
        tmp_path,
        f"## Commit\n\n- Build result (CI): {foreign}\n",
    )
    assert result.returncode == 87, (
        "a citation word elsewhere in the prefix does not label the SHA; "
        f"got {result.returncode}; stderr={result.stderr!r}"
    )


def test_foreign_sha_commit_for_pr_is_claim(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(
        commit_repo,
        tmp_path,
        f"## Commit\n\n- Commit for PR: {foreign}\n",
    )
    assert result.returncode == 87, (
        "Commit for PR is a claim label, not a PR citation labeling the SHA; "
        f"got {result.returncode}; stderr={result.stderr!r}"
    )


def test_foreign_sha_plain_fix_is_claim(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(commit_repo, tmp_path, f"## Commit\n\n- Fix: {foreign}\n")
    assert result.returncode == 87, (
        "Fix is a claim label; "
        f"got {result.returncode}; stderr={result.stderr!r}"
    )


CLAIM_SHAPES_WITH_CITATION_WORDS = (
    pytest.param("- New head, see PR: {sha}", id="new-head-see-pr-colon"),
    pytest.param("**Commit**: base {sha}", id="bold-commit-colon-base"),
    pytest.param("- Commit for PR {sha}", id="commit-for-pr-no-separator"),
    pytest.param("Landed on main at {sha}", id="landed-on-main-at-no-separator"),
    pytest.param("Committed in PR {sha}", id="committed-in-pr-no-separator"),
    pytest.param("- Fix for PR {sha}", id="fix-for-pr-no-separator"),
    pytest.param("- Commit for PR: {sha}", id="commit-for-pr-colon"),
    pytest.param("- Landed on main at: {sha}", id="landed-on-main-at-colon"),
    pytest.param("- Landed from the review: {sha}", id="comparative-word-without-citation"),
)


@pytest.mark.parametrize("line", CLAIM_SHAPES_WITH_CITATION_WORDS)
def test_foreign_sha_claim_label_with_citation_word_is_claim(
    commit_repo: dict[str, object], tmp_path: Path, line: str
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(
        commit_repo,
        tmp_path,
        f"## Commit\n\n{line.format(sha=foreign)}\n",
    )
    assert result.returncode == 87, (
        "a claim-word label stays a claim even when a citation word follows it; "
        f"line={line!r}; got {result.returncode}; stderr={result.stderr!r}"
    )


EXPLICIT_CLAIM_LINES = (
    "- Note: Commit for PR {sha}",
    "- Pushed to main at {sha}",
    "- HEAD now: PR {sha}",
    "- Commit from PR: {sha}",
    "- Commit count from base `{sha}`: `1`",
    "- Exactly one commit from the brief base `{sha}`",
    "- Final commit: {sha}",
    "- Final commit SHA: {sha}",
    "Commit made: `{sha}` (`chore: x`)",
    "HEAD: {sha}",
    "HEAD_OID: `{sha}`",
    "- Commit hash: `{sha}`",
    "- Committed as `{sha}`",
    "- Commit created: {sha}",
    "| Commit | `{sha}` |",
    "This is the first build round; head `{sha}`; reviews pending.",
    "- Latest commit SHA: {sha}",
    "- Final commit sha - {sha}",
    "Branch tip: {sha}",
    "Rev: {sha}",
    "Main: {sha}",
)


@pytest.mark.parametrize("heading", ("", "## Commit\n\n"), ids=("no-heading", "commit-heading"))
@pytest.mark.parametrize("line", EXPLICIT_CLAIM_LINES)
def test_foreign_sha_explicit_claim_lines_return_87_with_or_without_heading(
    commit_repo: dict[str, object], tmp_path: Path, line: str, heading: str
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(commit_repo, tmp_path, f"{heading}{line.format(sha=foreign)}\n")
    assert result.returncode == 87, (
        "a line that is not a bare citation is a claim, whatever words surround it; "
        f"line={line!r}; got {result.returncode}; stderr={result.stderr!r}"
    )


UNLISTED_CLAIM_WORD_LINES = (
    "Tip of PR: {sha}",
    "- Branch tip of PR: {sha}",
    "Revision: PR {sha}",
    "- Work product, PR: {sha}",
    "- Implementation is in PR: {sha}",
    "- Delivered on top of {sha}",
    "- Changes since {sha}",
    "- Ship ref against {sha}",
    "- Done at PR #5 at {sha}",
)


@pytest.mark.parametrize("heading", ("", "## Commit\n\n"), ids=("no-heading", "commit-heading"))
@pytest.mark.parametrize("line", UNLISTED_CLAIM_WORD_LINES)
def test_foreign_sha_unlisted_words_before_a_citation_tail_are_a_claim(
    commit_repo: dict[str, object], tmp_path: Path, line: str, heading: str
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(commit_repo, tmp_path, f"{heading}{line.format(sha=foreign)}\n")
    assert result.returncode == 87, (
        "only a prefix that is wholly a citation phrase exempts a SHA; "
        f"line={line!r}; got {result.returncode}; stderr={result.stderr!r}"
    )


RANGE_CITATION_LINES = (
    pytest.param(
        "Delta: git diff {a}..{b} = one line, README.md:69 (step 2 now "
        "\"From the clone (`cd ~/claude-toolkit`), run `./install.sh --loop`\").",
        id="delta-git-diff-range",
    ),
    pytest.param("`{a}..{b}`", id="range-alone"),
    pytest.param("{a}...{b}", id="three-dot-range-alone"),
    pytest.param("- git log {a}..{b}", id="git-log-range"),
    pytest.param("index {a}..{b} 100644", id="patch-index-line"),
)


@pytest.mark.parametrize("line", RANGE_CITATION_LINES)
def test_foreign_sha_range_endpoints_are_comparison_citations(
    commit_repo: dict[str, object], tmp_path: Path, line: str
) -> None:
    a = str(commit_repo["foreign_one"])[:8]
    b = str(commit_repo["foreign_two"])[:8]
    result = run_check(commit_repo, tmp_path, line.format(a=a, b=b) + "\n")
    assert result.returncode == 0, (
        "both endpoints of a range expression cite a comparison; "
        f"line={line!r}; got {result.returncode}; stderr={result.stderr!r}"
    )


@pytest.mark.parametrize(
    "line",
    (
        "Commit: {a}..{b}",
        "- Final commit: git diff {a}..{b}",
        "Tip of PR: {a}...{b}",
        "Landed {a}..{b}",
    ),
)
def test_foreign_sha_range_after_a_claim_prefix_is_a_claim(
    commit_repo: dict[str, object], tmp_path: Path, line: str
) -> None:
    a = str(commit_repo["foreign_one"])[:8]
    b = str(commit_repo["foreign_two"])[:8]
    result = run_check(commit_repo, tmp_path, line.format(a=a, b=b) + "\n")
    assert result.returncode == 87, (
        "a range does not exempt a claim prefix; "
        f"line={line!r}; got {result.returncode}; stderr={result.stderr!r}"
    )


def test_foreign_sha_bare_sha_outside_a_commit_heading_is_a_claim(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(
        commit_repo, tmp_path, f"## Commit\n\n## Verification\n\n`{foreign}`\n"
    )
    assert result.returncode == 87, (
        "an unlabeled SHA is a claim by default, wherever it sits; "
        f"got {result.returncode}; stderr={result.stderr!r}"
    )


def test_foreign_sha_fenced_comment_does_not_close_commit_section(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(
        commit_repo,
        tmp_path,
        f"## Commit\n\n```\n# comment\n```\n{foreign}\n",
    )
    assert result.returncode == 87, (
        "a heading-shaped line in a fence must not close commit claim scope; "
        f"got {result.returncode}; stderr={result.stderr!r}"
    )


def test_foreign_sha_commit_section_includes_nested_heading(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(
        commit_repo,
        tmp_path,
        f"## Commit\n\n### Details\n\n`{foreign}` fix(component): change\n",
    )
    assert result.returncode == 87, (
        "a nested heading should remain in commit claim scope; "
        f"got {result.returncode}; stderr={result.stderr!r}"
    )


@pytest.mark.parametrize("shape", REAL_CLAIM_SHAPES)
def test_foreign_sha_real_claim_shapes_return_87(
    commit_repo: dict[str, object], tmp_path: Path, shape: str
) -> None:
    foreign = str(commit_repo["foreign_one"])
    text = shape.format(sha=foreign, before=commit_repo["before"])
    result = run_check(commit_repo, tmp_path, text)
    assert result.returncode == 87, (
        "real commit-claim shape should return 87 for a foreign SHA; "
        f"got {result.returncode}; stderr={result.stderr!r}"
    )


@pytest.mark.parametrize("shape", REAL_CLAIM_SHAPES)
def test_foreign_sha_real_claim_shapes_accept_moved_head(
    commit_repo: dict[str, object], tmp_path: Path, shape: str
) -> None:
    moved_head = str(commit_repo["moved_head"])
    text = shape.format(sha=moved_head, before=moved_head)
    result = run_check(commit_repo, tmp_path, text, after=moved_head)
    assert result.returncode == 0, (
        "real commit-claim shape should pass when HEAD moved to its SHA; "
        f"got {result.returncode}; stderr={result.stderr!r}"
    )


def test_foreign_sha_explicit_commit_claim_returns_87(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(commit_repo, tmp_path, f"Commit: {foreign}\n")
    assert result.returncode == 87, (
        f"explicit Commit claim should return 87, got {result.returncode}; "
        f"stderr={result.stderr!r}"
    )
    assert foreign in result.stderr
    assert "HEAD did not move" in result.stderr


def test_foreign_sha_landed_claim_returns_87(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = str(commit_repo["foreign_one"])
    result = run_check(commit_repo, tmp_path, f"landed {foreign}\n")
    assert result.returncode == 87, (
        "landed claim should return 87 for a foreign SHA; "
        f"got {result.returncode}; stderr={result.stderr!r}"
    )


def test_foreign_sha_before_head_claim_is_ignored(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    result = run_check(commit_repo, tmp_path, f"Commit: {commit_repo['before']}\n")
    assert result.returncode == 0, result.stderr


def test_foreign_sha_ancestor_claim_is_ignored(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    result = run_check(commit_repo, tmp_path, f"Commit: {commit_repo['ancestor']}\n")
    assert result.returncode == 0, (
        f"ancestor claim should be ignored, got {result.returncode}; stderr={result.stderr!r}"
    )


def test_foreign_sha_mixed_file_names_only_explicit_claim(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    comparison = str(commit_repo["foreign_one"])
    claimed = str(commit_repo["foreign_two"])
    result = run_check(
        commit_repo,
        tmp_path,
        f"compared against main {comparison}\n**Commit:** `{claimed}` foreign two\n",
    )
    assert result.returncode == 87, (
        f"later explicit claim should return 87, got {result.returncode}; "
        f"stderr={result.stderr!r}"
    )
    assert claimed in result.stderr
    assert comparison not in result.stderr


def _run_claim_check(
    commit_repo: dict[str, object], handback: Path, *flags: str
) -> subprocess.CompletedProcess[str]:
    before = str(commit_repo["before"])
    return subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; shift; check_claimed_commit_vs_head "$@"',
            "claimed-commit-test",
            str(HELPER),
            str(commit_repo["path"]),
            str(handback),
            before,
            before,
            "test",
            *flags,
        ],
        check=False,
        capture_output=True,
        text=True,
        env=commit_repo["env"],
    )


def test_evidence_only_flag_accepts_a_round_with_no_new_commit(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = str(commit_repo["foreign_one"])
    handback = tmp_path / "handback"
    handback.mkdir()
    (handback / "handback.md").write_text(f"landed {foreign}\n", encoding="utf-8")

    result = _run_claim_check(commit_repo, handback, "--evidence-only")

    assert result.returncode == 0, (
        f"evidence-only should accept unchanged HEAD, got {result.returncode}; "
        f"stderr={result.stderr!r}"
    )


def test_without_evidence_only_a_no_commit_claim_is_refused(
    commit_repo: dict[str, object], tmp_path: Path
) -> None:
    foreign = str(commit_repo["foreign_one"])
    handback = tmp_path / "handback"
    handback.mkdir()
    (handback / "handback.md").write_text(f"landed {foreign}\n", encoding="utf-8")

    result = _run_claim_check(commit_repo, handback)

    assert result.returncode == 87, result.stderr
    assert "HEAD did not move" in result.stderr
