"""Deterministic checks for the canonical builder confinement contract."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[3]
BUILDER = ROOT / "agents" / "builder.md"
SKILL = ROOT / "skills" / "orchestrate" / "SKILL.md"
FIX_BRIEF_GENERATOR = ROOT / "scripts" / "mk-fix-brief.py"
FIXTURES = Path(__file__).parent / "fixtures"
QUALIFIED_FIXTURE = FIXTURES / "builder_confinement_qualified.md"
UNQUALIFIED_FIXTURE = FIXTURES / "builder_confinement_unqualified.md"

CU_HARNESS = (
    "CU-HARNESS: this generic agent's tools allowlist does not confine Bash "
    "arguments or filesystem writes. Structural confinement exists only where "
    "a lane's launch shape supplies it: in the CU/CV lane, bare `codex exec -s "
    "workspace-write` confines the process to its documented writable roots. "
    "Sonnet Agent-tool and OMP-driven builders do not run under that Codex "
    "launch shape."
)
DESTRUCTIVE_COMMANDS = (
    "DESTRUCTIVE-COMMANDS: never `rm -rf`; cleanup is `git worktree remove` by "
    "the orchestrator or the sitting; a sandbox HOME is set INLINE per command "
    "(`HOME=$(mktemp -d) cmd`), never `export`ed, never removed by the builder."
)
SECRETS = (
    "SECRETS: never retrieve, print, copy, or expose credentials, tokens, "
    "private transcripts, or live memory. No live credential or settings "
    "access. No network, push, PR edit, deploy, apply, hook load, launchd, "
    "Notion, Discord, repo creation, or history rewrite."
)
STASH = (
    "STASH: never `git stash` in any form (bare, push, push -u -m <tag>) — "
    "the stash stack is shared across every worktree and session; set work "
    "aside with a `wip:` commit on your own branch."
)
REQUIRED_SENTENCES = (CU_HARNESS, DESTRUCTIVE_COMMANDS, SECRETS, STASH)


def test_tests_only_pinned_bug_issue_rule_is_in_builder_and_brief_template() -> None:
    sources = (
        Path(os.environ.get("PINNED_BUG_BUILDER_SOURCE", BUILDER)),
        Path(os.environ.get("PINNED_BUG_SKILL_SOURCE", SKILL)),
    )
    for source in sources:
        text = " ".join(source.read_text(encoding="utf-8").split())
        assert "For a tests-only task" in text, f"{source}: tests-only trigger missing"
        assert "file a GitHub issue in that repository" in text, f"{source}: issue filing missing"
        assert "expected and actual behavior" in text, f"{source}: human-facing details missing"
        assert "Link the issue from the" in text, f"{source}: test link missing"
        assert "`gh issue create`" in text, f"{source}: network exception missing"
        assert "## Pending GitHub issue" in text, f"{source}: offline hand-back missing"
        assert "issue: pending (hand-back)" in text, f"{source}: pending test link missing"
        assert "orchestrator files that issue" in text, f"{source}: filing handoff missing"


@pytest.mark.parametrize("options", ((), ("--unattended",)))
def test_generated_builder_brief_carries_pinned_bug_issue_rule(
    tmp_path: Path, options: tuple[str, ...]
) -> None:
    draft = tmp_path / "draft.md"
    brief = tmp_path / "brief.md"
    draft.write_text("# Fix\n\nApply the named change.\n", encoding="utf-8")
    generator = Path(os.environ.get("PINNED_BUG_BRIEF_GENERATOR", FIX_BRIEF_GENERATOR))
    subprocess.run(
        [sys.executable, str(generator), str(draft), str(brief), *options],
        check=True,
    )
    emitted = " ".join(brief.read_text(encoding="utf-8").split())
    assert "For a tests-only task" in emitted, "generated brief: tests-only trigger missing"
    assert "file a GitHub issue in that repository" in emitted, "generated brief: issue filing missing"
    assert "expected and actual behavior" in emitted, "generated brief: human-facing details missing"
    assert "Link the issue from the test beside the passing assertion" in emitted, "generated brief: test link missing"
    assert "`gh issue create`" in emitted, "generated brief: network path missing"
    assert "## Pending GitHub issue" in emitted, "generated brief: offline hand-back missing"
    assert "issue: pending (hand-back)" in emitted, "generated brief: pending test link missing"
    assert "orchestrator files that issue" in emitted, "generated brief: filing handoff missing"

# D3: chose enclosing literal section headings over adjacent prose lines because
# headings delimit the intended rail sites — reversible by updating SITE_ANCHORS
# if sections move.
SITE_ANCHORS = {
    BUILDER: (
        (
            "## Structural constraint — you work alone\n",
            "## Duties (the builder half of the builder/reviewer split)\n",
        ),
    ),
    SKILL: (
        (
            "### 3. Writing briefs (the heart of the skill)\n",
            "### 4. Decision write-back: PR body → the row's contract (v3) — "
            "fires INSIDE step 5, on the builder's return\n",
        ),
        ("## Safety rails (non-negotiable)\n", None),
    ),
}

# Literal examples uncovered during #357's review rounds. This is intentionally
# finite: expanding it is a normative contract change, not heuristic tuning.
KNOWN_BAD_PHRASES = (
    "CU-HARNESS: builders run as confined bare Codex builders in Codex proper.",
    "CU-HARNESS: the tools allowlist confines every builder to its worktree.",
    "CU-HARNESS: builders are filesystem-confined by the tools allowlist.",
    "CU-HARNESS: builders run in Codex proper.",
    "The tools allowlist restricts Bash and\nfilesystem writes to the worktree.",
    "GENERIC BUILDERS ARE SANDBOXED TO THEIR WORKTREE.",
    "An OMP-driven builder is filesystem confined.",
    "The generic builder operates in Codex proper.",
    "The tools allowlist confines Bash arguments to the named worktree.",
    "Bash arguments and filesystem writes are constrained by the tool allowlist.",
    "The generic agent is confined to the repository.",
    "The builder's tools allowlist isolates it to its own worktree.",
    "This builder type is fully contained; nothing it does can affect files "
    "outside its worktree.",
    "Building features/fixes in an isolated worktree.",
    "Work only in the isolated worktree the brief names.",
    "Reviewers are not spawned as builders. The tools allowlist confines Bash "
    "arguments and filesystem writes to the worktree.",
    "The generic builder is confined to the worktree and is not sandboxed in a "
    "special way.",
    "The generic builder is not merely instructed; it is isolated to its "
    "worktree.",
    "Generic builders are isolated to their worktrees. Only a CU/CV builder "
    "launched with bare codex exec -s workspace-write has structural confinement.",
    "A CU/CV builder launched with bare codex exec -s workspace-write is "
    "confined, but the generic builder is isolated to its worktree.",
    "A CU/CV builder has structural confinement.",
    "The generic builder, not otherwise sandboxed by policy, is isolated to its "
    "worktree.",
)


def known_bad_phrases(text: str) -> list[str]:
    """Return only explicit denylisted phrases present in ``text``."""
    return [phrase for phrase in KNOWN_BAD_PHRASES if phrase in text]


def site_span(text: str, start_anchor: str, end_anchor: str | None) -> str:
    assert text.count(start_anchor) == 1, start_anchor
    _, _, after_start = text.partition(start_anchor)
    if end_anchor is None:
        return after_start

    assert text.count(end_anchor) == 1, end_anchor
    span, separator, _ = after_start.partition(end_anchor)
    assert separator == end_anchor, (start_anchor, end_anchor)
    return span


def assert_required_sentences_in_sites(
    text: str, anchors: tuple[tuple[str, str | None], ...]
) -> None:
    for start_anchor, end_anchor in anchors:
        span = site_span(text, start_anchor, end_anchor)
        for sentence in REQUIRED_SENTENCES:
            assert span.count(sentence) == 1, (start_anchor, sentence)


def test_relocated_skill_rails_are_rejected() -> None:
    mutated = SKILL.read_text(encoding="utf-8")
    for sentence in REQUIRED_SENTENCES:
        mutated = mutated.replace(sentence, "", 1)
    mutated += "\n" + "\n\n".join(REQUIRED_SENTENCES)

    for sentence in REQUIRED_SENTENCES:
        assert mutated.count(sentence) == 2
    with pytest.raises(AssertionError):
        assert_required_sentences_in_sites(mutated, SITE_ANCHORS[SKILL])


def test_active_sources_have_canonical_rails_and_no_known_bad_phrases() -> None:
    sources = ((BUILDER, 1), (SKILL, 2))

    for path, expected_site_count in sources:
        text = path.read_text(encoding="utf-8")
        for sentence in REQUIRED_SENTENCES:
            assert text.count(sentence) == expected_site_count, (path, sentence)
        assert known_bad_phrases(text) == [], path
        assert_required_sentences_in_sites(text, SITE_ANCHORS[path])


def test_prose_fixtures_use_the_same_finite_denylist() -> None:
    qualified = QUALIFIED_FIXTURE.read_text(encoding="utf-8")
    unqualified = UNQUALIFIED_FIXTURE.read_text(encoding="utf-8")

    assert known_bad_phrases(qualified) == []
    assert known_bad_phrases(unqualified) == list(KNOWN_BAD_PHRASES)
