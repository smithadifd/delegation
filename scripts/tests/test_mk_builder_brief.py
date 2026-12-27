"""Tests for scripts/mk-builder-brief.py."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "mk-builder-brief.py"
MUT_COPY = ROOT / "scripts" / "mut-copy.sh"
TEMPLATE = ROOT / "skills" / "orchestrate" / "references" / "builder-brief-template.md"

CI_CLAUSE = (
    "Before hand-back, run every command in the repository's CI workflows that covers a file "
    "you touched (find them in .github/workflows/*.yml), verbatim, and paste each summary line "
    "in the hand-back."
)
FIX_SCOPE = "FIX-ROUND SCOPE: Change nothing beyond what this brief names."
HISTORY = "History: make a new commit; never amend and never force-push."
PINNED = "For a tests-only task, if a test pins behavior confirmed to be wrong"


@pytest.fixture(autouse=True)
def config_home(tmp_path: Path, monkeypatch) -> Path:
    """A temporary toolkit override folder holding the fixture override.

    Every render here reads only this folder, never the machine's own.
    Returns the override file's path.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    path = tmp_path / "config-home" / "harness-core" / "builder-brief-methods.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(FIXTURE_OVERRIDE)
    return path


def brief_args(
    tmp_path: Path,
    *,
    round_n: str = "1",
    row: str = "L8",
    handback: str | None = None,
    harness: str | None = "claude",
    wt: str = "/path/to/wt",
):
    row_lines = tmp_path / "row_lines.txt"
    if not row_lines.exists():
        row_lines.write_text("Row-specific instructions here.\nSecond line.\n", encoding="utf-8")
    if handback is None:
        handback = str(tmp_path / "handback" / f"{row}-r{round_n}" / f"handback-{row}.md")
    return [
        "--row", row,
        "--round", round_n,
        "--repo", "owner/repo",
        "--wt", wt,
        "--branch", "feature-branch",
        "--handback", handback,
        "--scratch", str(tmp_path),
        "--row-lines", str(row_lines),
    ] + ([] if harness is None else ["--harness", harness])


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True)


def render(tmp_path: Path, *extra: str, name: str = "brief.md", **kw) -> tuple[subprocess.CompletedProcess[str], Path]:
    out = tmp_path / name
    return run(*brief_args(tmp_path, **kw), *extra, "--out", str(out)), out


def test_placeholders_all_filled(tmp_path: Path):
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    lines_size = (tmp_path / "row_lines.txt").stat().st_size
    assert res.stdout == f"brief: {out} ({len(content.encode())} B; row lines {lines_size} B)\n"
    assert not re.search(r"\{\{[^{}]+\}\}", content)
    assert "# L8 r1" in content
    assert "Repo: owner/repo. WT: /path/to/wt (branch feature-branch, from origin/main)." in content
    assert f"HANDBACK: {tmp_path / 'handback' / 'L8-r1' / 'handback-L8.md'}" in content
    assert "Row-specific instructions here.\nSecond line." in content
    assert CI_CLAUSE in content


def test_no_sot_render(tmp_path: Path):
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    assert "(no SoT row; see the row lines)" in out.read_text(encoding="utf-8")


def test_rendered_brief_distinguishes_advisory_report_from_required_findings(tmp_path):
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert "informational hardening report" in content
    assert "neither expands this row's scope nor overrides do-not-touch/read-only paths" in content
    assert "not additional required work" in content
    assert "Findings to fix" in content and "remain required" in content


@pytest.mark.parametrize("flags", [("--sot", "x", "--queue", "L"), ("--sot", "x"), ("--queue", "L")])
def test_markdown_queue_options_are_usage_errors(tmp_path: Path, flags: tuple[str, ...]):
    res, out = render(tmp_path, *flags)
    assert res.returncode == 2
    assert "error: unrecognized arguments: " + " ".join(flags) in res.stderr
    assert res.stdout == ""
    assert not out.exists()


def test_fix_adds_both_fix_lines_unattended(tmp_path: Path):
    res, out = render(tmp_path, "--fix", "--unattended", round_n="2")
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert FIX_SCOPE in content
    assert HISTORY in content
    assert PINNED in content
    assert "STATUS: DONE" in content and "STATUS: BLOCKED" in content
    assert "round_no_new_commit" in content


def test_fix_attended_has_scope_without_history(tmp_path: Path):
    res, out = render(tmp_path, "--fix", "--attended", round_n="2")
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert FIX_SCOPE in content
    assert HISTORY not in content
    assert PINNED in content


def test_non_fix_carries_pinned_bug_rule_once(tmp_path: Path):
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert content.count(PINNED) == 1
    assert "Fix-round return contract:" not in content


def test_fix_carries_pinned_bug_rule_exactly_once(tmp_path: Path):
    res, out = render(tmp_path, "--fix", "--unattended", round_n="2")
    assert res.returncode == 0, res.stderr
    assert out.read_text(encoding="utf-8").count(PINNED) == 1


def test_non_fix_has_no_fix_lines(tmp_path: Path):
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert FIX_SCOPE not in content
    assert HISTORY not in content


@pytest.mark.parametrize(
    "bad",
    [
        "handback/L8-r2/handback-L8.md",
        "handback/OTHER-r1/handback-L8.md",
        "/scratch/other/L8-r1/handback-L8.md",
        "/scratch/handback/L8-r1/",
        "handback-L8.md",
        "{tmp}/handback/L8-r2/handback-L8.md",
        "{tmp}/handback/L8-r1/",
        "{tmp}/handback/L8-r1/../L8-r2/handback-L8.md",
        "handback/L8-r1/handback-L8.md",
        "nested/handback/L8-r1/report.md",
        "/ungranted/root/handback/L8-r1/report.md",
    ],
)
def test_handback_path_rule_refusal(tmp_path: Path, bad: str):
    res, out = render(tmp_path, handback=bad.replace("{tmp}", str(tmp_path)))
    assert res.returncode == 2
    assert "handback path outside granted directory" in res.stderr
    assert not out.exists()


@pytest.mark.parametrize("bad_row", ["/tmp/x", "a/b", "..", ".", "", "a b"])
def test_invalid_row_refused(tmp_path: Path, bad_row: str):
    res, out = render(tmp_path, row=bad_row, handback=str(tmp_path / "handback" / "x" / "h.md"))
    assert res.returncode == 2
    assert "invalid row id" in res.stderr
    assert bad_row in res.stderr
    assert not out.exists()


def test_absolute_row_with_ungranted_handback_refused(tmp_path: Path):
    """Sol's probe: an absolute row used to drop the scratch root from the granted path."""
    other = tmp_path / "ungranted"
    res, out = render(tmp_path, row=str(other), round_n="1", handback=str(other / "r1" / "h.md"))
    assert res.returncode != 0
    assert "invalid row id" in res.stderr
    assert not out.exists()


@pytest.mark.parametrize("bad_round", ["abc", "0", "-1", "1.5", "r", "rr1", "1/2"])
def test_invalid_round_refused(tmp_path: Path, bad_round: str):
    res, out = render(tmp_path, round_n=bad_round, handback=str(tmp_path / "handback" / "L8-r1" / "h.md"))
    assert res.returncode == 2
    assert "invalid round" in res.stderr
    assert not out.exists()


def test_check_handback_refuses_relative_scratch_directly():
    """check_handback guards on its own; main()'s parser check is not the only line of defence."""
    spec = importlib.util.spec_from_file_location("mk_builder_brief", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(module.BriefError, match="scratch must be an absolute path: rel/scratch"):
        module.check_handback("/abs/handback/L8-r1/h.md", "rel/scratch", "L8", "1")


def test_handback_must_sit_under_scratch(tmp_path: Path):
    handback = tmp_path / "other" / "handback" / "L8-r1" / "handback-L8.md"
    res, out = render(tmp_path, handback=str(handback))
    assert res.returncode == 2
    assert "handback path outside granted directory" in res.stderr
    assert not out.exists()


def test_relative_handback_refused_even_when_it_resolves_into_scratch(tmp_path: Path):
    out = tmp_path / "brief.md"
    args = brief_args(tmp_path, handback="handback/L8-r1/handback-L8.md")
    res = subprocess.run(
        [sys.executable, str(SCRIPT), *args, "--out", str(out)],
        capture_output=True, text=True, cwd=tmp_path,
    )
    assert res.returncode == 2
    assert "handback path outside granted directory" in res.stderr
    assert not out.exists()


def test_handback_scratch_must_be_absolute(tmp_path: Path):
    out = tmp_path / "brief.md"
    args = brief_args(tmp_path)
    args[args.index("--scratch") + 1] = "relative/scratch"
    res = run(*args, "--out", str(out))
    assert res.returncode != 0
    assert "--scratch must be an absolute path" in res.stderr
    assert not out.exists()


def test_row_history_passed_through_unattended(tmp_path: Path):
    res, out = render(tmp_path, "--fix", "--unattended", "--row-history", "History: squash onto main.", round_n="2")
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert "History: squash onto main." in content
    assert HISTORY not in content


def test_row_history_without_fix_refused(tmp_path: Path):
    res, out = render(tmp_path, "--row-history", "History: x.")
    assert res.returncode != 0
    assert "--row-history requires --fix" in res.stderr
    assert not out.exists()


def test_row_history_attended_refused(tmp_path: Path):
    res, out = render(tmp_path, "--fix", "--attended", "--row-history", "History: x.", round_n="2")
    assert res.returncode == 2
    assert "requires --unattended" in res.stderr
    assert not out.exists()


def test_existing_out_refusal(tmp_path: Path):
    out = tmp_path / "brief.md"
    out.write_text("pre-existing content", encoding="utf-8")
    res, _ = render(tmp_path)
    assert res.returncode == 2
    assert "output file already exists" in res.stderr
    assert out.read_text(encoding="utf-8") == "pre-existing content"


def test_row_lines_quoting_template_braces_render_verbatim(tmp_path: Path):
    """DISPATCH-BRIEF-ROWTEXT1 (a): a value is filled once and never read as a
    placeholder, so row text quoting a GitHub Actions expression renders."""
    text = (
        "Grammar: a workflow job whose `if:` is `${{ false }}` never runs.\n"
        "Literal {{UNKNOWN_FOO}} and {{ROW}} stay as written.\n"
    )
    (tmp_path / "row_lines.txt").write_text(text, encoding="utf-8")
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert text in content
    assert content.startswith("# L8 r1\n")


def test_a_template_holding_an_unknown_placeholder_still_refuses(tmp_path: Path):
    """Only a placeholder the template itself leaves unfilled refuses, with
    today's text."""
    script = _scratch_builder(tmp_path, "Preamble.\n\n" + _scratch_rule(1))
    template = script.parents[1] / "skills/orchestrate/references/builder-brief-template.md"
    original = template.read_text(encoding="utf-8")
    template.write_text(original.replace("HANDBACK: {{HANDBACK}}", "HANDBACK: {{HANDBACK}} {{UNKNOWN_FOO}}"),
                        encoding="utf-8")
    proc, out = _run_scratch(script, tmp_path)
    assert proc.returncode == 2
    assert proc.stderr == "mk-builder-brief: unknown placeholder left in output: {{UNKNOWN_FOO}}\n"
    assert proc.stdout == ""
    assert not out.exists()


def test_template_mutation_clause_asks_for_the_runner_native_red_summary():
    template = TEMPLATE.read_text(encoding="utf-8")
    assert (
        "record the verbatim runner-native RED summary (pytest, Bun, Vitest, or a "
        "shell suite's summary line) including the failing assertion message"
        in template
    )
    assert "verbatim pytest RED summary" not in template


GUARD_NAME_CLAUSE = (
    "must appear as that exact token in the guarded-condition cell of a row whose RED cell "
    "is observed RED, or be exempted with a line `MUTATION-EXEMPT: <name> — <reason>` outside "
    "any fence; carry the table and every exempt line into PR-BODY.md too."
)


def test_rendered_brief_asks_for_each_added_refusal_name_in_a_condition_cell(tmp_path: Path):
    """The mutation clause names the condition-cell rule and the exact exempt-line form."""
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert content.count(GUARD_NAME_CLAUSE) == 1
    clause = next(p for p in content.split("\n\n") if p.startswith("Every builder brief that adds"))
    assert GUARD_NAME_CLAUSE in clause
    assert clause.index("with the guarded condition that row claims to exercise.") < clause.index(
        "A refusal name the diff adds to a guard file"
    )


def test_template_rails_match_skill_md():
    """DESTRUCTIVE-COMMANDS, SECRETS and STASH are byte-equal to SKILL.md, beside each other."""
    skill = (ROOT / "skills" / "orchestrate" / "SKILL.md").read_text(encoding="utf-8").splitlines()
    rails = []
    for name in ("DESTRUCTIVE-COMMANDS:", "SECRETS:", "STASH:"):
        found = [l.strip() for l in skill if l.strip().startswith(name)]
        assert found, f"SKILL.md has no {name} rail"
        assert len(set(found)) == 1, f"SKILL.md carries differing {name} rails"
        rails.append(found[0])
    template = TEMPLATE.read_text(encoding="utf-8")
    assert "\n\n".join(rails) in template, "template rails differ from SKILL.md"


def test_a_rendered_brief_names_no_harness_map_attestation_command(tmp_path: Path):
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    for command in ("check_pr_attestations", "verify.py --attest", "HARNESS-MAP:"):
        assert command not in content, f"the rendered brief still names {command!r}"


def test_template_has_ci_clause_and_all_placeholders():
    template = TEMPLATE.read_text(encoding="utf-8")
    assert CI_CLAUSE in template
    found = set(re.findall(r"\{\{([^{}]+)\}\}", template))
    assert found == {
        "ROW", "ROUND", "REPO", "WT", "BRANCH", "HANDBACK", "CONTRACT", "ROW_LINES",
        "FILE_EDIT_RULE", "CLASSIFIER_REFUSAL_RULE",
        "COMMIT_RULE", "MUTATION_COMMIT_RULE", "MUT_COPY", "PATCH_HEAD_RULE",
    }


HANDBACK_SHAPE_PROSE = (
    "The return check wants this exact hand-back shape: an unfenced mutation table"
)
HANDBACK_SHAPE_EXAMPLE_RED = (
    "`1 failed in 0.03s` — AssertionError: expected observed RED"
)


def test_rendered_build_brief_contains_handback_shape_example(tmp_path: Path):
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert HANDBACK_SHAPE_PROSE in content
    assert "never inside a fence" in content
    assert "verbatim failure line" in content
    assert HANDBACK_SHAPE_EXAMPLE_RED in content
    assert content.count(HANDBACK_SHAPE_PROSE) == 1


def test_rendered_fix_brief_from_template_contains_handback_shape_example_once(tmp_path: Path):
    res, out = render(tmp_path, "--fix", "--unattended", round_n="2")
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert HANDBACK_SHAPE_PROSE in content
    assert HANDBACK_SHAPE_EXAMPLE_RED in content
    assert content.count(HANDBACK_SHAPE_PROSE) == 1


# --- mutation copies: inside the worktree, removed by their builder ----------


def test_brief_places_mutation_copies_inside_the_worktree(tmp_path: Path):
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    assert (
        "make every repository or directory copy used for a mutation under `<WT>/.mut/<name>/`, "
        "never in `<HANDBACK-DIR>`"
    ) in out.read_text(encoding="utf-8")


def test_brief_permits_removing_only_own_mutation_copies(tmp_path: Path):
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert (
        "Never delete files or folders, except your own mutation copies under `<WT>/.mut/` as "
        "MUTATION COPIES says; leave every other scratch item in place and list it in the hand-back."
    ) in content
    assert "`rm -r .mut/<name>`" in content
    assert "Remove nothing you did not create under `.mut/`" in content
    assert "including your own scratch and mutation copies" not in content


def test_brief_does_not_retry_a_refused_removal(tmp_path: Path):
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    assert "do not retry it in any shape: leave the copy" in out.read_text(encoding="utf-8")


def test_brief_has_the_copy_folder_ignore_itself(tmp_path: Path):
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    assert (
        "writes `<WT>/.mut/.gitignore` holding the single line `*`, so the folder ignores itself, "
    ) in out.read_text(encoding="utf-8")


def test_brief_copies_the_committed_change_with_the_helper_and_records_the_head_match(tmp_path: Path):
    res, out = render(tmp_path)
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert "Commit the round's change, the one commit this envelope allows, before making a copy." in content
    assert (
        "Never any copy but the helper's: no `git clone`, no `git worktree add`, and no file or folder copy of `<WT>`."
    ) in content
    assert (
        "record for each copy the helper's `mut-copy: ok` line, whose `head=` equals the head "
        "the hand-back reports for the PR."
    ) in content
    assert (
        "On a refusal or a mismatch write no mutation table: stop the round and say why in the hand-back."
    ) in content
    assert "copy only the folders the mutation needs" not in content


def test_evidence_only_brief_copies_the_unchanged_launch_head(tmp_path: Path):
    res, out = render(tmp_path, "--fix", "--unattended", "--round-kind", "evidence-only", round_n="2")
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert "Copy the unchanged launch HEAD for this evidence-only round; no manufactured commit." in content
    assert "Clone the unchanged launch HEAD" not in content


# The rule's four parts: the helper, the ceiling, no git in a copy, and the hand-back line
# for a mutation that needs a git checkout. A bare clone of the worktree cannot work in a
# Claude build lane, whose sandbox refuses every write under a folder named .git.
HELPER_COMMAND = shlex.quote(str(MUT_COPY))
MUTATION_HELPER_LINE = f"and make it only with `{HELPER_COMMAND} <WT> <name>`"
MUTATION_CEILING_LINE = (
    f"Run every command in a copy through `{HELPER_COMMAND} run <WT> <name> -- <command...>`, which sets "
    "`GIT_CEILING_DIRECTORIES=<WT>` itself and refuses a different value already set. "
    "The ceiling stops Git from searching upward from the copy for the worktree's `.git`. "
    "It does not block explicit access: never use `git -C <WT>` or change directory to `<WT>` from the copy."
)
MUTATION_NO_GIT_LINE = (
    "Never run a git command inside a copy except through `mut-copy.sh run`: a copy sits inside the worktree, "
    "so a plain `git` there finds the worktree's own `.git`."
)
MUTATION_CHECKOUT_LINE = (
    "A mutation whose gate needs a git checkout (it runs `git ls-files`, `git diff` or similar against the "
    "repository) cannot run in a copy: list it in the hand-back under \"needs a git checkout\" with its exact "
    "mutation and gate command, for the seat to run."
)


@pytest.mark.parametrize("extra", [(), ("--fix", "--unattended")], ids=["build", "fix"])
def test_brief_requires_the_helper_the_ceiling_and_no_git_in_a_copy(tmp_path: Path, extra):
    res, out = render(tmp_path, *extra, round_n="2" if extra else "1")
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert "{{MUT_COPY}}" not in content
    for line in (MUTATION_HELPER_LINE, MUTATION_CEILING_LINE, MUTATION_NO_GIT_LINE, MUTATION_CHECKOUT_LINE):
        assert content.count(line) == 1, line
    assert "git clone <WT> .mut/<name>" not in content
    assert "Every copy is a clone" not in content
    assert "git -C <WT>/.mut/<name>" not in content


def _copy_as_the_brief_says(tmp_path: Path):
    """Run the rendered command from another repository, with no toolkit scripts of its own."""
    wt = Path(os.path.realpath(tmp_path)) / "scratch-wt"
    wt.mkdir()
    env = {"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(wt), *args], check=True, capture_output=True, env=env)

    git("init", "-q")
    (wt / "first.txt").write_text("old first\n", encoding="utf-8")
    (wt / "second.txt").write_text("old second\n", encoding="utf-8")
    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "head")
    res, out = render(tmp_path, wt=str(wt))
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert "{{MUT_COPY}}" not in content
    (command,) = re.findall(r"and make it only with `([^`]+)`", content)
    argv = shlex.split(command)
    assert argv == [str(MUT_COPY), "<WT>", "<name>"]
    made = subprocess.run([argv[0], str(wt), "copy"], cwd=wt, capture_output=True, text=True, env=env)
    assert made.returncode == 0, made.stderr
    return content, wt, env


def test_rendered_helper_creates_a_copy_in_another_repository(tmp_path: Path):
    _, wt, _ = _copy_as_the_brief_says(tmp_path)
    assert (wt / ".mut/copy/first.txt").read_bytes() == b"old first\n"


def _apply_reviewed_patch_as_the_brief_says(tmp_path: Path, patch_text: str):
    content, wt, env = _copy_as_the_brief_says(tmp_path)
    (command,) = re.findall(r"apply it in the copy with `([^`]+)`", content)

    patch = tmp_path / "reviewed.patch"
    patch.write_text(patch_text, encoding="utf-8")
    values = {"<WT>": str(wt), "<name>": "copy", "<patch>": str(patch)}
    argv = [values.get(arg, arg) for arg in shlex.split(command)]
    applied = subprocess.run(argv, cwd=wt, capture_output=True, text=True, env=env)
    return content, applied, wt / ".mut" / "copy"


def _one_line_patch(name: str, old: str, new: str) -> str:
    return f"--- a/{name}\n+++ b/{name}\n@@ -1 +1 @@\n-{old}\n+{new}\n"


def test_brief_applies_the_reviewed_patch_in_the_copy_and_records_it(tmp_path: Path):
    content, applied, copy = _apply_reviewed_patch_as_the_brief_says(
        tmp_path, _one_line_patch("first.txt", "old first", "new first")
    )
    assert applied.returncode == 0, applied.stderr
    assert (copy / "first.txt").read_text(encoding="utf-8") == "new first\n"
    assert (
        "When the round carries a reviewed patch, after the HEAD check apply it in the copy with "
        f"`{HELPER_COMMAND} run <WT> <name> -- git apply <patch>` before any mutation, and record in the "
        "hand-back the patch file's name and sha256;"
    ) in content
    assert content.index("`head=` equals the head") < content.index("When the round carries")


def test_brief_writes_no_mutation_table_when_the_reviewed_patch_does_not_apply(tmp_path: Path):
    # The first hunk fits and the second does not: the copy must not end up half patched.
    content, applied, copy = _apply_reviewed_patch_as_the_brief_says(
        tmp_path,
        _one_line_patch("first.txt", "old first", "new first")
        + _one_line_patch("second.txt", "not the second", "new second"),
    )
    assert applied.returncode != 0
    assert (copy / "first.txt").read_text(encoding="utf-8") == "old first\n"
    assert (copy / "second.txt").read_text(encoding="utf-8") == "old second\n"
    assert (
        "a patch that does not apply means no mutation table: stop the round and say why."
    ) in content


def test_copy_site_invariant_defers_to_the_brief_for_the_copy_location(tmp_path: Path):
    # Review briefs render the same register and define no builder-only term.
    register = Path(__file__).resolve().parents[2] / "skills/orchestrate/references/brief-invariants.md"
    (rule,) = [
        line
        for line in register.read_text(encoding="utf-8").splitlines()
        if line.startswith("- Rule: Every path that rebuilds")
    ]
    assert rule.endswith("mutation copies go where the brief says.")
    assert "<WT>" not in rule
    assert "MUTATION COPIES" not in rule


# --- DESIGN: block rule (skills/orchestrate/design_block.py) ---------------

DESIGN_BLOCK = (
    "DESIGN:\n"
    "- Invariant: a merge never lands without both receipts on the head.\n"
    "- Observable inputs: the two receipt files and the head sha.\n"
    "- Grammar: a 40-hex head sha and one receipt per family.\n"
    "- Fail-closed default: a missing or stale receipt refuses the merge.\n"
)
MERGE_ROW = "Collision group: scripts/merge-pr.sh and its tests.\n\n"


def _row_lines(tmp_path: Path, text: str) -> None:
    (tmp_path / "row_lines.txt").write_text(text, encoding="utf-8")


def test_merge_pr_row_without_design_is_refused(tmp_path: Path):
    _row_lines(tmp_path, MERGE_ROW + "Tests: the usual.\n")
    proc, out = render(tmp_path)
    assert proc.returncode == 2
    assert "mk-builder-brief: design_block_missing: L8" in proc.stderr
    assert not out.exists()


def test_merge_pr_row_with_all_four_parts_renders(tmp_path: Path):
    _row_lines(tmp_path, MERGE_ROW + DESIGN_BLOCK)
    proc, out = render(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "- Fail-closed default: a missing or stale receipt refuses the merge." in out.read_text(encoding="utf-8")


def test_merge_pr_row_without_fail_closed_default_is_refused(tmp_path: Path):
    block = "".join(
        line + "\n" for line in DESIGN_BLOCK.splitlines() if not line.startswith("- Fail-closed default:")
    )
    _row_lines(tmp_path, MERGE_ROW + block)
    proc, out = render(tmp_path)
    assert proc.returncode == 2
    assert "mk-builder-brief: design_block_incomplete: fail-closed default (absent)" in proc.stderr
    assert not out.exists()


def test_merge_pr_row_with_empty_part_is_refused(tmp_path: Path):
    _row_lines(tmp_path, MERGE_ROW + DESIGN_BLOCK.replace("- Grammar: a 40-hex head sha and one receipt per family.", "- Grammar:"))
    proc, _ = render(tmp_path)
    assert proc.returncode == 2
    assert "design_block_incomplete: grammar (empty value)" in proc.stderr


def test_fix_round_is_checked_too(tmp_path: Path):
    _row_lines(tmp_path, MERGE_ROW)
    proc, _ = render(tmp_path, "--fix")
    assert proc.returncode == 2
    assert "design_block_missing: L8" in proc.stderr


def test_non_trigger_row_renders_without_a_block(tmp_path: Path):
    _row_lines(tmp_path, "Collision group: docs/notes.md, scripts/tests/test_mk_builder_brief.py.\n")
    proc, _ = render(tmp_path)
    assert proc.returncode == 0, proc.stderr


def test_located_path_in_row_lines_needs_the_block(tmp_path: Path):
    _row_lines(tmp_path, "Collision group: scripts/merge-pr.sh:42, docs/notes.md.\n")
    proc, out = render(tmp_path)
    assert proc.returncode == 2
    # Read as the trigger file itself, not as a near miss.
    assert proc.stderr.strip().splitlines()[-1] == "mk-builder-brief: design_block_missing: L8"
    assert not out.exists()
    _row_lines(tmp_path, "Collision group: scripts/merge-pr.sh:42, docs/notes.md.\n\n" + DESIGN_BLOCK)
    proc, out = render(tmp_path)
    assert proc.returncode == 0, proc.stderr


def test_near_miss_path_in_row_lines_refuses(tmp_path: Path):
    _row_lines(tmp_path, "Collision group: scripts/merge-pr.sh#pin.\n\n" + DESIGN_BLOCK)
    proc, out = render(tmp_path)
    assert proc.returncode == 2
    assert "design_path_unparsed: L8 (token 'scripts/merge-pr.sh#pin': character '#' outside" in proc.stderr
    assert not out.exists()


@pytest.mark.parametrize("path", ["skills/orchestrate/pre_seat_lint.py", "scripts/mk-builder-brief.py"])
def test_checker_file_row_needs_the_block(tmp_path: Path, path: str):
    _row_lines(tmp_path, f"Collision group: {path}.\n")
    proc, out = render(tmp_path)
    assert proc.returncode == 2
    assert "mk-builder-brief: design_block_missing: L8" in proc.stderr
    assert not out.exists()


@pytest.mark.parametrize("path", ["skills/chart-wave/chart_brief_lint.py", "skills/_lib/fixture_rule_lint.py"])
def test_rule_lint_file_row_needs_the_block(tmp_path: Path, path: str):
    _row_lines(tmp_path, f"Collision group: {path}.\n")
    proc, out = render(tmp_path)
    assert proc.returncode == 2
    assert proc.stderr.strip().splitlines()[-1] == "mk-builder-brief: design_block_missing: L8"
    assert not out.exists()
    _row_lines(tmp_path, f"Collision group: {path}.\n\n" + DESIGN_BLOCK)
    proc, out = render(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert out.exists()


def test_curly_quoted_path_row_renders_with_a_block(tmp_path: Path):
    _row_lines(tmp_path, "Collision group: “scripts/merge-pr.sh” and scripts/merge-pr.sh’s tests.\n")
    proc, out = render(tmp_path)
    assert proc.returncode == 2
    assert proc.stderr.strip().splitlines()[-1] == "mk-builder-brief: design_block_missing: L8"
    _row_lines(
        tmp_path,
        "Collision group: “scripts/merge-pr.sh” and scripts/merge-pr.sh’s tests.\n\n" + DESIGN_BLOCK,
    )
    proc, out = render(tmp_path)
    assert proc.returncode == 0, proc.stderr


# --- round 5: `.` and `..` segments ---------------------------------------------


@pytest.mark.parametrize("path", ["skills/tests/../chart-wave/chart_brief_lint.py", "skills/tests/../_lib/fixture_rule_lint.py"])
def test_dot_segment_lint_path_refuses_even_with_a_block(tmp_path: Path, path: str):
    expected = f"design_path_unparsed: L8 (token '{path}': `.` or `..` segment"
    for text in (f"Collision group: {path}.\n", f"Collision group: {path}.\n\n" + DESIGN_BLOCK):
        _row_lines(tmp_path, text)
        proc, out = render(tmp_path)
        assert proc.returncode == 2
        assert expected in proc.stderr
        assert not out.exists()


# --- the invariants register: `## Invariants` before the envelope ------------
# The register, its grammar and selection are in skills/orchestrate/brief_invariants.py.

INVARIANT_IDS = re.compile(r"^- \*\*(I[0-9]+):", re.MULTILINE)


def _invariants(content: str) -> list[str]:
    start = content.index("## Invariants\n")
    end = content.index("## Builder envelope", start)
    return INVARIANT_IDS.findall(content[start:end])


def test_guard_row_brief_carries_its_invariants_before_the_envelope(tmp_path: Path):
    _row_lines(tmp_path, MERGE_ROW + DESIGN_BLOCK)
    proc, out = render(tmp_path)
    assert proc.returncode == 0, proc.stderr
    content = out.read_text(encoding="utf-8")
    assert content.count("## Invariants\n") == 1
    assert content.index("## Invariants") < content.index("## Builder envelope")
    assert content.index(DESIGN_BLOCK.splitlines()[-1]) < content.index("## Invariants")
    assert _invariants(content) == ["I1", "I2", "I3", "I4", "I5"]
    assert "(row tags: guard, merge-path, all)" in content


def test_non_trigger_row_brief_carries_only_the_all_rules(tmp_path: Path):
    proc, out = render(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert _invariants(out.read_text(encoding="utf-8")) == ["I5"]


def test_fix_render_carries_the_invariants_too(tmp_path: Path):
    _row_lines(tmp_path, MERGE_ROW + DESIGN_BLOCK)
    proc, out = render(tmp_path, "--fix", "--unattended", round_n="2")
    assert proc.returncode == 0, proc.stderr
    content = out.read_text(encoding="utf-8")
    assert _invariants(content) == ["I1", "I2", "I3", "I4", "I5"]
    assert content.index("## Invariants") < content.index(FIX_SCOPE)


def test_applies_row_line_selects_more_rules(tmp_path: Path):
    _row_lines(tmp_path, "Docs row.\nApplies: concurrent\n")
    proc, out = render(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert _invariants(out.read_text(encoding="utf-8")) == ["I3", "I5"]


def test_unknown_applies_tag_renders_no_brief(tmp_path: Path):
    _row_lines(tmp_path, "Docs row.\nApplies: concurrent, sideways\n")
    proc, out = render(tmp_path)
    assert proc.returncode == 2
    assert "mk-builder-brief: invariants_tag_unknown: sideways" in proc.stderr
    assert not out.exists()


def test_repeated_applies_row_line_renders_no_brief(tmp_path: Path):
    _row_lines(tmp_path, "Applies: parser\nApplies: launch\n")
    proc, out = render(tmp_path)
    assert proc.returncode == 2
    assert "mk-builder-brief: invariants_applies_repeated" in proc.stderr
    assert not out.exists()


@pytest.mark.parametrize(
    "line",
    [
        "- Applies: concurrent",
        "* Applies: concurrent",
        "applies: concurrent",
        "APPLIES: concurrent",
        "**Applies:** concurrent",
        "Applies : concurrent",
    ],
    ids=["dash-bullet", "star-bullet", "lower", "upper", "bold", "space-before-colon"],
)
def test_applies_row_line_near_miss_renders_no_brief(tmp_path: Path, line: str):
    _row_lines(tmp_path, f"Docs row.\n{line}\n")
    proc, out = render(tmp_path)
    assert proc.returncode == 2
    assert f"mk-builder-brief: invariants_applies_malformed: {line}" in proc.stderr
    assert proc.stdout == ""
    assert not out.exists()


def _scratch_builder(tmp_path: Path, register_text: str | None) -> Path:
    """A copy of the renderer and every file it loads, laid out like the repo."""
    root = tmp_path / "tree"
    for rel in (
        "scripts/mk-builder-brief.py",
        "scripts/mk-fix-brief.py",
        "scripts/mut-copy.sh",
        "scripts/mut_copy.py",
        "scripts/review_receipts.py",
        "guard-paths.json",
        "skills/orchestrate/brief_invariants.py",
        "skills/orchestrate/design_block.py",
        "skills/orchestrate/row_paths.py",
        "skills/orchestrate/references/builder-brief-template.md",
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, root / rel)
    shutil.copytree(ROOT / "guard-paths.d", root / "guard-paths.d")
    if register_text is not None:
        (root / "skills/orchestrate/references/brief-invariants.md").write_text(register_text, encoding="utf-8")
    return root / "scripts" / "mk-builder-brief.py"


def _scratch_rule(n: int, applies: str = "all", cite: str = "#1217") -> str:
    return (
        f"### I{n}: Rule {n}\n- Rule: keep it.\n- Red test: break it.\n"
        f"- Cite: {cite}\n- Applies: {applies}\n"
    )


def _run_scratch(script: Path, tmp_path: Path, name: str = "brief.md") -> tuple[subprocess.CompletedProcess[str], Path]:
    out = tmp_path / name
    proc = subprocess.run(
        [sys.executable, str(script), *brief_args(tmp_path), "--out", str(out)],
        capture_output=True, text=True,
    )
    return proc, out


@pytest.mark.parametrize(
    "register_text, name",
    [
        (None, "invariants_register_unreadable"),
        ("Preamble.\n\n" + "\n".join(_scratch_rule(n) for n in range(1, 14)), "invariants_over_cap"),
        ("Preamble.\n\n" + "\n".join(_scratch_rule(n) for n in range(1, 7)), "invariants_brief_over_cap: 6"),
        ("Preamble.\n\n" + _scratch_rule(1, cite="the stopgap"), "invariants_cite_missing: I1"),
        ("Preamble.\n\n" + _scratch_rule(1, applies="sideways"), "invariants_tag_unknown: sideways"),
        ("Preamble.\n\n" + _scratch_rule(1) + "stray\n", "invariants_stray_text"),
        ("Preamble.\n\n" + _scratch_rule(2) + _scratch_rule(1), "invariants_rule_id"),
        ("Preamble.\n\n### I1: Rule\n- Rule: keep it.\n", "invariants_rule_malformed: I1"),
    ],
    ids=["unreadable", "over-cap", "brief-over-cap", "cite", "tag", "stray", "id", "malformed"],
)
def test_a_register_that_does_not_parse_renders_no_brief(tmp_path: Path, register_text: str | None, name: str):
    script = _scratch_builder(tmp_path, register_text)
    proc, out = _run_scratch(script, tmp_path)
    assert proc.returncode == 2
    assert proc.stderr.startswith(f"mk-builder-brief: {name}")
    assert proc.stdout == ""
    assert not out.exists()


def test_scratch_copy_with_a_good_register_renders(tmp_path: Path):
    script = _scratch_builder(tmp_path, "Preamble.\n\n" + _scratch_rule(1))
    proc, out = _run_scratch(script, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert _invariants(out.read_text(encoding="utf-8")) == ["I1"]


@pytest.mark.parametrize("missing", ["mut-copy.sh", "mut_copy.py"])
def test_missing_mutation_helper_refuses_before_writing_a_brief(tmp_path: Path, missing: str):
    script = _scratch_builder(tmp_path, "Preamble.\n\n" + _scratch_rule(1))
    helper = script.with_name(missing)
    helper.rename(helper.with_suffix(".absent"))
    proc, out = _run_scratch(script, tmp_path)
    assert proc.returncode == 2, "renderer accepted a missing mutation helper"
    assert proc.stderr == f"mk-builder-brief: mutation_helper_unavailable: {helper.resolve()}\n"
    assert not out.exists()


def test_non_executable_mutation_helper_refuses_before_writing_a_brief(tmp_path: Path):
    script = _scratch_builder(tmp_path, "Preamble.\n\n" + _scratch_rule(1))
    helper = script.with_name("mut-copy.sh")
    helper.chmod(0o644)
    proc, out = _run_scratch(script, tmp_path)
    assert proc.returncode == 2, "renderer accepted a non-executable mutation helper"
    assert proc.stderr == f"mk-builder-brief: mutation_helper_unavailable: {helper.resolve()}\n"
    assert not out.exists()


def test_template_without_the_envelope_heading_renders_no_brief(tmp_path: Path):
    script = _scratch_builder(tmp_path, "Preamble.\n\n" + _scratch_rule(1))
    template = script.parents[1] / "skills/orchestrate/references/builder-brief-template.md"
    template.write_text(template.read_text(encoding="utf-8").replace("## Builder envelope", "## Envelope"), encoding="utf-8")
    proc, out = _run_scratch(script, tmp_path)
    assert proc.returncode == 2
    assert "mk-builder-brief: invariants_anchor_missing" in proc.stderr
    assert not out.exists()


# --- `Applies:` row line near misses at the colon, generated -----------------
# The exact row line is `Applies: <tag>[, <tag>]...`: one space after the
# colon, tags separated by a comma and one space. Each spacing near miss at
# the colon or between tags renders no brief.


def _applies_spacing_near_misses(tags: tuple[str, ...]) -> list[tuple[str, str]]:
    joined = ", ".join(tags)
    return [
        ("no-space", f"Applies:{joined}"),
        ("two-spaces", f"Applies:  {joined}"),
        ("tab", f"Applies:\t{joined}"),
        ("no-text", "Applies:"),
        ("tag-no-space", "Applies: " + ",".join(tags)),
        ("tag-two-spaces", "Applies: " + ",  ".join(tags)),
    ]


APPLIES_SPACING = _applies_spacing_near_misses(("concurrent", "parser"))


def test_exact_applies_row_line_with_two_tags_renders(tmp_path: Path):
    _row_lines(tmp_path, "Docs row.\nApplies: concurrent, parser\n")
    proc, out = render(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert _invariants(out.read_text(encoding="utf-8")) == ["I2", "I3", "I5"]


@pytest.mark.parametrize("name, line", APPLIES_SPACING, ids=[name for name, _line in APPLIES_SPACING])
def test_applies_row_line_spacing_near_miss_renders_no_brief(tmp_path: Path, name: str, line: str):
    _row_lines(tmp_path, f"Docs row.\n{line}\n")
    proc, out = render(tmp_path)
    assert proc.returncode == 2
    assert f"mk-builder-brief: invariants_applies_malformed: {line}" in proc.stderr
    assert proc.stdout == ""
    assert not out.exists()


# --- DESIGN-BLOCK-UNKNOWN-PART1 at render --------------------------------------

ALPHA_BLOCK = DESIGN_BLOCK.replace(
    "- Fail-closed default:", "- Precedence: the owner's exception line wins.\n- Fail-closed default:"
)



def test_the_alpha_shape_refuses_the_unknown_part_at_render(tmp_path: Path):
    _row_lines(tmp_path, MERGE_ROW + ALPHA_BLOCK)
    proc, out = render(tmp_path)
    assert proc.returncode == 2
    assert proc.stderr.startswith("mk-builder-brief: design_block_unknown_part: precedence ("), proc.stderr
    assert not out.exists()


def test_a_complete_block_then_a_blank_line_then_a_bullet_label_renders(tmp_path: Path):
    _row_lines(tmp_path, MERGE_ROW + DESIGN_BLOCK + "\n- Precedence: the owner's exception line wins.\n")
    proc, out = render(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "- Precedence: the owner's exception line wins." in out.read_text(encoding="utf-8")


# --- the file-edit method per harness (--harness) ------------------------------
# The renderer takes the harness the dispatch chose and fills the envelope's one
# file-edit method from it: a claude brief keeps the shipped script-only method
# byte for byte; any other harness takes the pair the override declares for it,
# here OMP's native edit and write method.

KEPT_SENTENCE = "Never work around the refused work itself (no alternative script, tool or rewording)."
CLAUDE_FILE_EDIT = (
    "FILE-EDIT RULE (BINDING): never call the Edit or Write tools on any file inside `<WT>` — "
    "each such call raises a permission prompt that stalls an unattended seat. Use the Write "
    "tool only for files inside `<HANDBACK-DIR>`. To change or create a worktree file, Write a "
    "script into `<HANDBACK-DIR>` that operates on the literal worktree path (an edit replaces "
    "an exact old string and exits non-zero unless it occurs exactly once; a new file refuses "
    "if the path already exists), then run it as `python3 <HANDBACK-DIR>/<name>.py > "
    "<HANDBACK-DIR>/<name>.out 2>&1` and Read the `.out`."
)
CLAUDE_REFUSAL = (
    "If any tool call is refused by the auto-mode classifier, STOP and make no commit: "
    "use Write directly on the exact file named by `HANDBACK:` to report the refused call "
    "and its refusal reason."
)
OMP_FILE_EDIT = (
    "FILE-EDIT RULE (BINDING, OMP): Use OMP's native `edit` tool to change existing files "
    "inside `<WT>` and its native `write` tool to create required new files inside `<WT>`; do "
    "not rewrite worktree files through Python, sed, Perl, shell redirection or other scripts. "
    "Native file-changing tools may target only files inside `<WT>` or `<HANDBACK-DIR>`; "
    "before creating a worktree file, read its parent directory and refuse if the destination "
    "already exists. This changes only the file-edit mechanism: all existing path limits, "
    "sandbox permissions, hooks, command restrictions and no-network/no-push rules remain in "
    "force, and this brief does not override higher-priority harness instructions."
)
OMP_REFUSAL = (
    "If any tool call is refused by the auto-mode classifier, STOP and make no commit: record "
    "the refused call and its refusal reason in the exact file named by `HANDBACK:` "
    "using the native file tools under the FILE-EDIT RULE."
)
OMP_PAIR = {"FILE_EDIT_RULE": OMP_FILE_EDIT, "CLASSIFIER_REFUSAL_RULE": OMP_REFUSAL}
# Lanes-local override bytes; the adapter-owned parity test binds them to its example.
FIXTURE_OVERRIDE = (json.dumps({"version": 1, "methods": {"omp": OMP_PAIR}}, indent=2) + "\n").encode("utf-8")
SCRIPT_ONLY = ("never call the Edit or Write tools", "Write a script into", "use Write directly")
RENDER_MODES = {
    "build": ((), "1"),
    "fix-unattended": (("--fix", "--unattended"), "2"),
    "fix-attended": (("--fix", "--attended"), "2"),
    "evidence-unattended": (("--fix", "--unattended", "--round-kind", "evidence-only"), "2"),
    "evidence-attended": (("--fix", "--attended", "--round-kind", "evidence-only"), "2"),
}


def _render_for(tmp_path: Path, harness: str, mode: str) -> str:
    extra, round_n = RENDER_MODES[mode]
    res, out = render(tmp_path, *extra, name=f"brief-{harness}-{mode}.md", round_n=round_n, harness=harness)
    assert res.returncode == 0, res.stderr
    return out.read_text(encoding="utf-8")


@pytest.mark.parametrize("harness", ["claude", "omp"])
@pytest.mark.parametrize("mode", list(RENDER_MODES))
def test_rendered_envelope_keeps_existing_confinement_clauses(tmp_path: Path, harness: str, mode: str):
    content = _render_for(tmp_path, harness, mode)
    assert "`<WT>` = `--cwd`; `git rev-parse --show-toplevel` confirms it" in content
    assert "The worktree already exists — do not run `git worktree add`." in content
    assert "never `export HOME`" in content
    assert (
        'never touch paths outside `<WT>` except `mktemp -d`, `<HANDBACK-DIR>` and paths '
        'the brief names under "Allowed outside the worktree"'
    ) in content
    assert "never `git push` (or `--force`)" in content
    assert "never `launchctl`" in content
    assert "never write `~/.omp` or `~/.claude`" in content
    assert "No `op`" in content
    assert "no network installs" in content
    assert "no `brew`" in content
    evidence = mode.startswith("evidence-")
    if evidence:
        assert "Keep the clean launch HEAD; do not manufacture a commit" in content
    else:
        assert "Exactly one commit via `git commit -F <message-file>`." in content
    assert "Do not push or open a PR." in content
    assert "Authority text the brief names: a script writes its unified diff" in content
    assert "(`a/` `b/` paths from the `<WT>` root)" in content
    assert "to `<HANDBACK-DIR>/<name>.patch`, never into `<WT>`" in content
    when = "against the checked HEAD" if evidence else "after the commit"
    assert f"{when}, run `scripts/check-patched-tree.sh <patch> <WT> --scratch <HANDBACK-DIR>/gate`" in content
    assert "paste its `check-patched-tree: ok ...` line into the hand-back." in content
    assert "put such logic in a script file in `<HANDBACK-DIR>`" in content
    assert "Never delete files or folders, except your own mutation copies" in content
    assert CI_CLAUSE in content
    assert "For discretionary Python tests use `PYTHONDONTWRITEBYTECODE=1`; for pytest also use `-p no:cacheprovider`" in content
    assert "Keep required CI commands verbatim; do not delete caches." in content
    exception = "except for untracked regular test-cache files allowed by `builder_return_check.py`"
    assert (exception in content) == evidence


@pytest.mark.parametrize("harness", ["claude", "omp"])
@pytest.mark.parametrize("mode", list(RENDER_MODES))
def test_stops_use_only_the_named_handback(tmp_path, harness, mode):
    content = _render_for(tmp_path, harness, mode)
    refusal = CLAUDE_REFUSAL if harness == "claude" else OMP_REFUSAL
    assert refusal in content, "classifier refusal must target HANDBACK"
    assert (
        "If the brief is impossible as written, STOP and make no commit: "
        "report the impossible requirement in the exact file named by `HANDBACK:`."
    ) in content, "impossible brief must target HANDBACK"
    if mode != "build":
        assert (
            FIX_SCOPE + " If you conclude a further change is required, STOP and make no commit: "
            "report the change and why in the exact file named by `HANDBACK:` instead of making it."
        ) in content, "out-of-scope fix must target HANDBACK"
    assert "First line exactly `# BLOCKED`, then exactly one unfenced column-zero `STATUS: BLOCKED`" in content
    assert "Replace any earlier status declaration" in content
    assert "report the stop in your response as unverified" in content
    assert "Never switch destinations or retry through another tool" in content
    assert "BLOCKED.md" not in content
    assert "instead (still no commit)" not in content


@pytest.mark.parametrize("mode", list(RENDER_MODES))
def test_the_omp_render_carries_the_native_method_and_no_script_only_sentence(tmp_path: Path, mode: str):
    content = _render_for(tmp_path, "omp", mode)
    assert content.count(OMP_FILE_EDIT) == 1
    assert content.count(OMP_REFUSAL) == 1
    for sentence in SCRIPT_ONLY:
        assert sentence not in content, sentence
    assert CLAUDE_FILE_EDIT not in content
    assert CLAUDE_REFUSAL not in content
    assert content.count(KEPT_SENTENCE) == 1


@pytest.mark.parametrize("mode", list(RENDER_MODES))
def test_the_claude_render_carries_the_script_only_method_and_no_native_method(tmp_path: Path, mode: str):
    content = _render_for(tmp_path, "claude", mode)
    assert content.count(CLAUDE_FILE_EDIT) == 1
    assert content.count(CLAUDE_REFUSAL) == 1
    assert content.count(KEPT_SENTENCE) == 1
    assert OMP_FILE_EDIT not in content
    assert OMP_REFUSAL not in content
    assert "(BINDING, OMP)" not in content
    assert "native `edit`" not in content


@pytest.mark.parametrize("mode", list(RENDER_MODES))
def test_the_two_renders_differ_only_in_the_method(tmp_path: Path, mode: str):
    claude = _render_for(tmp_path, "claude", mode)
    omp = _render_for(tmp_path, "omp", mode)
    assert omp != claude
    assert omp.replace(OMP_FILE_EDIT, CLAUDE_FILE_EDIT).replace(OMP_REFUSAL, CLAUDE_REFUSAL) == claude


@pytest.mark.parametrize("mode", list(RENDER_MODES))
def test_a_missing_harness_refuses_and_writes_nothing(tmp_path: Path, mode: str):
    extra, round_n = RENDER_MODES[mode]
    res, out = render(tmp_path, *extra, round_n=round_n, harness=None)
    assert res.returncode == 2
    assert res.stderr == (
        "mk-builder-brief: harness_missing (--harness is required: claude or a name "
        "builder-brief-methods.json declares, the harness the dispatch chose; the renderer never infers one)\n"
    )
    assert res.stdout == ""
    assert not out.exists()


HARNESS_NEAR_MISSES = {
    "capitalised": "Claude",
    "upper": "OMP",
    "leading-space": " omp",
    "trailing-space": "omp ",
    "empty": "",
    "other-harness": "codex",
    "both": "claude,omp",
    "model-id": "openai-codex/gpt-6.1-sol",
}


@pytest.mark.parametrize("value", list(HARNESS_NEAR_MISSES.values()), ids=list(HARNESS_NEAR_MISSES))
def test_an_unknown_harness_refuses_and_writes_nothing(tmp_path: Path, config_home: Path, value: str):
    res, out = render(tmp_path, harness=value)
    assert res.returncode == 2
    assert res.stderr == (
        f"mk-builder-brief: harness_unknown (--harness must be exactly claude or a name {config_home} "
        f"declares: {value!r})\n"
    )
    assert res.stdout == ""
    assert not out.exists()


@pytest.mark.parametrize("second", ["claude", "omp"])
def test_a_repeated_harness_refuses_and_writes_nothing(tmp_path: Path, second: str):
    res, out = render(tmp_path, "--harness", second, harness="claude")
    assert res.returncode == 2
    assert res.stderr == (
        f"mk-builder-brief: harness_repeated (--harness given 2 times: 'claude', {second!r}; give it once)\n"
    )
    assert res.stdout == ""
    assert not out.exists()


def test_an_abbreviated_harness_flag_refuses_and_writes_nothing(tmp_path: Path):
    res, out = render(tmp_path, "--harn", "omp", harness=None)
    assert res.returncode != 0
    assert "unrecognized arguments" in res.stderr
    assert "--harn" in res.stderr
    assert res.stdout == ""
    assert not out.exists()


def test_the_full_harness_flag_still_renders_omp(tmp_path: Path):
    res, out = render(tmp_path, harness="omp")
    assert res.returncode == 0, res.stderr
    assert out.exists()


@pytest.mark.parametrize("count", [0, 2])
@pytest.mark.parametrize("slot", ["FILE_EDIT_RULE", "CLASSIFIER_REFUSAL_RULE"])
def test_a_template_without_exactly_one_method_slot_renders_no_brief(tmp_path: Path, slot: str, count: int):
    script = _scratch_builder(tmp_path, "Preamble.\n\n" + _scratch_rule(1))
    template = script.parents[1] / "skills/orchestrate/references/builder-brief-template.md"
    placeholder = "{{" + slot + "}}"
    original = template.read_text(encoding="utf-8")
    assert original.count(placeholder) == 1
    template.write_text(original.replace(placeholder, " ".join([placeholder] * count)), encoding="utf-8")
    proc, out = _run_scratch(script, tmp_path)
    assert proc.returncode == 2
    assert proc.stderr == (
        f"mk-builder-brief: file_edit_slot_count (the template holds {count} '{placeholder}' placeholders; "
        "it needs one)\n"
    )
    assert proc.stdout == ""
    assert not out.exists()


# --- the override: builder-brief-methods.json ---------------------------------




def _override(**methods) -> bytes:
    return json.dumps({"version": 1, "methods": methods}).encode("utf-8")


@pytest.mark.parametrize("mode", list(RENDER_MODES))
def test_the_claude_brief_never_depends_on_the_override(tmp_path: Path, config_home: Path, mode: str):
    """Byte for byte the same brief with the fixture, with no override, with one
    that cannot be parsed and with one that tries to declare claude."""
    extra, round_n = RENDER_MODES[mode]
    briefs = []
    other = {"FILE_EDIT_RULE": "other edit rule", "CLASSIFIER_REFUSAL_RULE": "other refusal rule"}
    for index, content in enumerate((FIXTURE_OVERRIDE, None, b"not json", _override(claude=other))):
        if content is None:
            config_home.unlink()
        else:
            config_home.write_bytes(content)
        res, out = render(tmp_path, *extra, name=f"brief-{index}.md", round_n=round_n, harness="claude")
        assert res.returncode == 0, res.stderr
        briefs.append(out.read_bytes())
    assert briefs[0].count(CLAUDE_FILE_EDIT.encode()) == 1
    assert briefs[1:] == [briefs[0]] * 3


def test_a_harness_the_override_declares_renders_its_own_pair(tmp_path: Path, config_home: Path):
    pair = {"FILE_EDIT_RULE": "QUARTZ EDIT RULE.", "CLASSIFIER_REFUSAL_RULE": "QUARTZ REFUSAL RULE."}
    config_home.write_bytes(_override(**{"quartz-2": pair}))
    res, out = render(tmp_path, harness="quartz-2")
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert content.count("QUARTZ EDIT RULE.") == 1
    assert content.count("QUARTZ REFUSAL RULE.") == 1
    assert CLAUDE_FILE_EDIT not in content


def test_extra_top_level_keys_are_ignored(tmp_path: Path, config_home: Path):
    res, plain = render(tmp_path, name="plain.md", harness="omp")
    assert res.returncode == 0, res.stderr
    document = {"version": 1, "methods": {"omp": OMP_PAIR}, "note": "x", "$schema": {"id": 2}}
    config_home.write_bytes(json.dumps(document).encode("utf-8"))
    res, out = render(tmp_path, harness="omp")
    assert res.returncode == 0, res.stderr
    assert out.read_bytes() == plain.read_bytes()


@pytest.mark.parametrize("name", ["Quartz", "Quartz Two.v_3"], ids=["capitalised", "spaced-and-dotted"])
def test_a_declared_name_of_any_shape_renders_its_pair(tmp_path: Path, config_home: Path, name: str):
    pair = {"FILE_EDIT_RULE": "QUARTZ EDIT RULE.", "CLASSIFIER_REFUSAL_RULE": "QUARTZ REFUSAL RULE."}
    config_home.write_bytes(_override(**{"omp": OMP_PAIR, name: pair}))
    res, out = render(tmp_path, harness=name)
    assert res.returncode == 0, res.stderr
    content = out.read_text(encoding="utf-8")
    assert content.count("QUARTZ EDIT RULE.") == 1
    assert content.count("QUARTZ REFUSAL RULE.") == 1
    assert OMP_FILE_EDIT not in content


def test_a_multiline_value_renders_verbatim(tmp_path: Path, config_home: Path):
    pair = {
        "FILE_EDIT_RULE": "QUARTZ first line.\n## Heading\r\n  indented {{ROW}} last line.",
        "CLASSIFIER_REFUSAL_RULE": "QUARTZ one.\n\nQUARTZ two.\n",
    }
    config_home.write_bytes(_override(quartz=pair))
    res, out = render(tmp_path, harness="quartz")
    assert res.returncode == 0, res.stderr
    content = out.read_bytes()
    for value in pair.values():
        assert content.count(value.encode("utf-8")) == 1, value


def _assert_override_refused(tmp_path: Path, start: str) -> str:
    res, out = render(tmp_path, harness="omp")
    assert res.returncode == 2, res.stdout
    assert res.stderr.startswith(f"mk-builder-brief: {start}"), res.stderr
    assert res.stderr.count("\n") == 1, res.stderr
    assert res.stdout == ""
    assert not out.exists()
    return res.stderr


def test_an_absent_override_refuses_by_name(tmp_path: Path, config_home: Path):
    config_home.unlink()
    stderr = _assert_override_refused(tmp_path, "brief_methods_absent (")
    assert stderr == (
        f"mk-builder-brief: brief_methods_absent (--harness 'omp' needs {config_home}, which does not exist)\n"
    )


@pytest.mark.parametrize("kind", ["directory", "dangling-link", "not-utf-8"])
def test_an_unreadable_override_refuses_by_name(tmp_path: Path, config_home: Path, kind: str):
    config_home.unlink()
    if kind == "directory":
        config_home.mkdir()
    elif kind == "dangling-link":
        config_home.symlink_to(tmp_path / "nowhere.json")
    else:
        config_home.write_bytes(b"\xff\xfe")
    _assert_override_refused(tmp_path, f"brief_methods_unreadable ({config_home}: ")


@pytest.mark.parametrize(
    "version", ["2", "0", '"1"', "1.0", "true", "null", None],
    ids=["two", "zero", "string", "float", "bool", "null", "missing"],
)
def test_a_wrong_override_version_refuses_by_name(tmp_path: Path, config_home: Path, version: str | None):
    head = "" if version is None else f'"version": {version}, '
    config_home.write_text("{" + head + '"methods": ' + json.dumps({"omp": OMP_PAIR}) + "}", encoding="utf-8")
    _assert_override_refused(tmp_path, f"brief_methods_version ({config_home}: version must be 1: ")


def _without(key: str) -> dict:
    return {name: value for name, value in OMP_PAIR.items() if name != key}


MALFORMED_OVERRIDES = {
    "not-json": b"not json",
    "deeply-nested": b"[" * 100_000,
    "not-an-object": b"[1]",
    "repeated-top-key": b'{"version": 1, "version": 1, "methods": {}}',
    "repeated-harness": b'{"version": 1, "methods": {"omp": {}, "omp": ' + json.dumps(OMP_PAIR).encode() + b"}}",
    "no-methods": b'{"version": 1}',
    "methods-not-an-object": b'{"version": 1, "methods": ["omp"]}',
    "method-not-an-object": _override(omp="text"),
    "no-file-edit-key": _override(omp=_without("FILE_EDIT_RULE")),
    "no-refusal-key": _override(omp=_without("CLASSIFIER_REFUSAL_RULE")),
    "extra-method-key": _override(omp=dict(OMP_PAIR, NOTE="x")),
    "blank-value": _override(omp=dict(OMP_PAIR, FILE_EDIT_RULE="  ")),
    "non-string-value": _override(omp=dict(OMP_PAIR, CLASSIFIER_REFUSAL_RULE=1)),
    "declares-claude": _override(omp=OMP_PAIR, claude=OMP_PAIR),
    "empty-name": _override(**{"omp": OMP_PAIR, "": OMP_PAIR}),
    "blank-name": _override(**{"omp": OMP_PAIR, " \t": OMP_PAIR}),
    "another-harness-broken": _override(omp=OMP_PAIR, quartz={}),
    # A lone surrogate escape parses as JSON but cannot be written as UTF-8.
    "unencodable-file-edit": _override(omp=dict(OMP_PAIR, FILE_EDIT_RULE="a \ud800")),
    "unencodable-refusal": _override(omp=dict(OMP_PAIR, CLASSIFIER_REFUSAL_RULE="\udfff b")),
    "unencodable-other-harness": _override(omp=OMP_PAIR, quartz=dict(OMP_PAIR, FILE_EDIT_RULE="\ud800")),
}


@pytest.mark.parametrize("content", list(MALFORMED_OVERRIDES.values()), ids=list(MALFORMED_OVERRIDES))
def test_a_malformed_override_refuses_by_name(tmp_path: Path, config_home: Path, content: bytes):
    config_home.write_bytes(content)
    _assert_override_refused(tmp_path, f"brief_methods_malformed ({config_home}: ")


def test_without_the_override_loader_claude_renders_and_others_refuse(tmp_path: Path):
    """The loader is loaded only for a harness that needs the override."""
    script = _scratch_builder(tmp_path, "Preamble.\n\n" + _scratch_rule(1))
    assert not (script.parents[1] / "skills/_lib/overrides.py").exists()
    proc, out = _run_scratch(script, tmp_path)
    assert proc.returncode == 0, proc.stderr
    refused = tmp_path / "refused.md"
    proc = subprocess.run(
        [sys.executable, str(script), *brief_args(tmp_path, harness="omp"), "--out", str(refused)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 2
    assert proc.stderr.startswith("mk-builder-brief: brief_methods_unreadable (cannot load "), proc.stderr
    assert proc.stdout == ""
    assert not refused.exists()


@pytest.mark.parametrize("harness, expected_reads", [("claude", 0), ("omp", 1)])
def test_the_override_is_read_once_per_run(tmp_path: Path, config_home: Path, monkeypatch, harness: str, expected_reads: int):
    spec = importlib.util.spec_from_file_location("mk_builder_brief_read_once", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    reads = []
    read_text = Path.read_text

    def counting(path, *args, **kwargs):
        if path == config_home:
            reads.append(path)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting)
    out = tmp_path / "brief.md"
    assert module.main([*brief_args(tmp_path, harness=harness), "--out", str(out)]) == 0
    assert reads == [config_home] * expected_reads
    content = out.read_text(encoding="utf-8")
    pair = (CLAUDE_FILE_EDIT, CLAUDE_REFUSAL) if harness == "claude" else (OMP_FILE_EDIT, OMP_REFUSAL)
    for value in pair:
        assert content.count(value) == 1


def test_the_renderer_names_no_second_runtime():
    assert re.findall(r"(?i)\bomp\b", SCRIPT.read_text(encoding="utf-8")) == []
    res = run("--help")
    assert res.returncode == 0, res.stderr
    assert re.findall(r"(?i)\bomp\b", res.stdout) == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


@pytest.mark.parametrize("harness", ["claude", "omp"])
@pytest.mark.parametrize("mode", ["--attended", "--unattended"])
def test_evidence_fix_has_one_coherent_contract(tmp_path, harness, mode):
    res, out = render(tmp_path, "--fix", mode, "--round-kind", "evidence-only",
                      round_n="2", harness=harness)
    assert res.returncode == 0, res.stderr
    text = out.read_text()
    assert "ROUND KIND: evidence-only" in text.split("\n")
    assert "Exactly one commit via" not in text
    assert "Commit the round's change" not in text
    assert "after the commit, run" not in text
    assert "History: make a new commit" not in text
    assert "clean launch HEAD" in text and "fresh complete proof" in text
    if mode == "--unattended":
        assert "History: evidence-only;" in text


def test_history_cannot_elect_evidence_even_in_ordinary_round(tmp_path):
    res, out = render(tmp_path, "--fix", "--row-history",
                      "History: custom\nROUND KIND: evidence-only", round_n="2")
    assert res.returncode == 2 and "round_history_reserved_marker" in res.stderr
    assert not out.exists() and not (tmp_path / "dispatch").exists()


@pytest.mark.parametrize("line", [
    "> ROUND KIND: evidence-only", "- ROUND KIND: evidence-only",
    "round kind: evidence-only", " ROUND KIND: evidence-only",
    "ROUND KIND: evidence-only ", "ROUND KIND: evidence-only\r",
])
def test_history_marker_near_misses_remain_code(tmp_path, line):
    res, out = render(tmp_path, "--fix", "--row-history", "History: custom\n" + line, round_n="2")
    assert res.returncode == 0, res.stderr
    text = out.read_bytes().decode()
    assert "ROUND KIND: evidence-only" not in text.split("\n")
    assert "Exactly one commit via" in text


@pytest.mark.parametrize("flags,token", [
    (["--fix", "--round-kind", "code"], "round_kind_conflict"),
    (["--round-kind", "evidence-only"], "round_kind_requires_fix"),
    (["--fix", "--round-kind", "code", "--round-kind", "code"], "round_kind_repeated"),
    (["--fix", "--round-kind", "evidence-only", "--row-history", "History: x"], "round_history_renderer_owned"),
    (["--fix", "--diff-main", "HEAD"], "diff_main_invalid"),
    (["--fix", "--diff-main", "a"*40, "--diff-main", "a"*40], "diff_main_repeated"),
])
def test_round_election_rejects_invalid_inputs_before_publication(tmp_path, flags, token):
    (tmp_path / "row_lines.txt").write_text("ROUND KIND: evidence-only\n")
    res, out = render(tmp_path, *flags, round_n="2")
    assert res.returncode == 2 and token in res.stderr
    assert not out.exists()


def test_row_lines_election_duplicates_are_idempotent(tmp_path):
    (tmp_path / "row_lines.txt").write_text("ROUND KIND: evidence-only\nROUND KIND: evidence-only\n")
    res, out = render(tmp_path, "--fix", round_n="2")
    assert res.returncode == 0, res.stderr
    assert "History: evidence-only;" in out.read_text()


def _round_renderer():
    spec = importlib.util.spec_from_file_location("round_renderer", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_kind_resolver_refuses_unknown_api_kind():
    module = _round_renderer()
    with pytest.raises(module.BriefError, match="round_kind_invalid"):
        module.selected_round_kind("", "unknown", fix=True, round_n="2", row_history=None)


def test_missing_mode_slot_refuses_instead_of_rendering_conflicting_contract(tmp_path, monkeypatch):
    module = _round_renderer()
    template = tmp_path / "template.md"
    template.write_text(TEMPLATE.read_text().replace("{{COMMIT_RULE}}", "Exactly one commit."))
    rows = tmp_path / "rows"
    rows.write_text("Evidence only.\n")
    monkeypatch.setattr(module, "TEMPLATE", template)
    with pytest.raises(module.BriefError, match="round_contract_template_invalid"):
        module.render(
            row="L8", round_n="2", repo="acme/widgets", wt="/worktree", branch="work",
            handback=str(tmp_path / "handback/L8-r2/handback-L8.md"), scratch=str(tmp_path),
            row_lines=rows, fix=True, unattended=True, row_history=None, methods={},
            round_kind="evidence-only",
        )


def test_raw_crlf_row_marker_never_elects(tmp_path):
    (tmp_path / "row_lines.txt").write_bytes(b"ROUND KIND: evidence-only\r\n")
    res, out = render(tmp_path, "--fix", round_n="2")
    assert res.returncode == 0, res.stderr
    text = out.read_bytes().decode()
    assert "History: make a new commit" in text
    assert "ROUND KIND: evidence-only" not in text.split("\n")


def test_unreadable_row_text_refuses_before_output(tmp_path):
    (tmp_path / "row_lines.txt").write_bytes(b"\xff")
    res, out = render(tmp_path, "--fix", round_n="2")
    assert res.returncode == 2
    assert not out.exists()


def test_resolver_explicit_code_never_becomes_evidence():
    module = _round_renderer()
    with pytest.raises(module.BriefError, match="round_kind_conflict"):
        module.selected_round_kind("ROUND KIND: evidence-only\n", "code",
                                   fix=True, round_n="2", row_history=None)


def test_final_render_rejects_non_authoritative_marker_insertion(tmp_path):
    module = _round_renderer()
    rows = tmp_path / "rows"
    rows.write_text("Ordinary code round.\n")
    with pytest.raises(module.BriefError, match="round_kind_conflict"):
        module.render(
            row="L8", round_n="2", repo="acme/widgets", wt="/worktree", branch="work",
            handback=str(tmp_path / "handback/L8-r2/handback-L8.md"), scratch=str(tmp_path),
            row_lines=rows, fix=True, unattended=True, row_history=None,
            methods={"FILE_EDIT_RULE": "\nROUND KIND: evidence-only\n",
                     "CLASSIFIER_REFUSAL_RULE": "Stop on refusal."},
            round_kind="code",
        )
