from __future__ import annotations

import os
import hashlib
from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[3]
COMPOSERS = Path(
    os.environ.get(
        "REVIEW_BRIEFS_DIR",
        ROOT / "skills" / "orchestrate" / "references" / "review-briefs",
    )
)
FIXTURES = Path(__file__).with_name("fixtures")
SCRIPTS = tuple(COMPOSERS / name for name in ("mk-review.sh", "mk-docs-review.sh", "delta-review.sh"))
VERDICTS = ("APPROVE", "APPROVE-WITH-FINDINGS", "REQUEST CHANGES")
ISOLATED_DELTA_SENTINEL = "ISOLATED-DELTA-SENTINEL"


@pytest.mark.parametrize("name", ("mk-review.sh", "mk-docs-review.sh", "delta-review.sh"))
def test_generated_review_fails_pinned_bug_without_linked_issue(
    name: str, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    script = Path(os.environ.get("PINNED_BUG_REVIEW_COMPOSER_DIR", COMPOSERS)) / name
    result = subprocess.run(
        _argv(script, "EXAMPLE", "example/toolkit", "503", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "a test that pins confirmed wrong behavior must link to a GitHub issue" in result.stdout
    assert "written for a human with expected and actual behavior, reproduction, and impact" in result.stdout
    assert "A pinned bug without a linked issue fails the review." in result.stdout


def _gh_stub_env(bin_root: Path) -> dict[str, str]:
    """Base env with a stubbed `gh` on PATH; no REVIEW_* overrides set."""
    bin_dir = bin_root / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    gh = bin_dir / "gh"
    log_file = bin_root / "gh.invocations"
    gh.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "{log_file}"
if [[ " $* " == *" --name-only "* ]]; then
  printf '%s\\n' "${{FIXTURE_TOUCHED:-skills/orchestrate/tests/test_review_brief_composers.py}}"
elif [ "${{1:-}}" = repo ] && [ "${{2:-}}" = view ]; then
  if [ "${{GH_VISIBILITY_FAIL:-0}}" = 1 ]; then
    exit 1
  fi
  printf '%s\\n' "${{GH_VISIBILITY:-PRIVATE}}"
elif [ "${{1:-}}" = pr ] && [ "${{2:-}}" = view ] && [[ " $* " == *" baseRefName,baseRefOid "* ]]; then
  if [ "${{GH_FAIL_BASE_LOOKUP:-0}}" = 1 ]; then
    printf '%s\\n' 'base lookup failed' >&2
    exit 1
  fi
  printf '{{"baseRefName":"%s","baseRefOid":"%s"}}\\n' "${{GH_BASE_REF_NAME:-main}}" "${{GH_BASE_REF_OID:-fixture-base-oid}}"
elif [ "${{1:-}}" = pr ] && [ "${{2:-}}" = view ]; then
  cat "$FIXTURE_PR_BODY"
elif [ "${{1:-}}" = pr ] && [ "${{2:-}}" = diff ]; then
  printf '%s\\n' 'diff --git a/example b/example' '+fixture delta line'
else
  exit 64
fi
"""
    )
    gh.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env["FIXTURE_PR_BODY"] = str(FIXTURES / "reviewer_brief_pr_body.md")
    return env


def _gh_invocations(bin_root: Path) -> list[str]:
    log_file = bin_root / "gh.invocations"
    if not log_file.exists():
        return []
    return [line for line in log_file.read_text().splitlines() if line.strip()]

@pytest.fixture
def stubbed_gh(tmp_path: Path) -> dict[str, str]:
    env = _gh_stub_env(tmp_path)
    env["REVIEW_FINDINGS_FILE"] = str(FIXTURES / "reviewer_brief_prior_findings.md")
    env["REVIEW_BASE_SHA"] = "HEAD^"
    return env


def _run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, text=True, capture_output=True
    )


def _init_scratch_repo(path: Path) -> None:
    path.mkdir()
    _run_git(["init", "-q", "-b", "trunk"], path)
    _run_git(["config", "user.email", "test@example.com"], path)
    _run_git(["config", "user.name", "Test"], path)


def _commit_file(path: Path, name: str, content: str, message: str) -> str:
    (path / name).write_text(content)
    _run_git(["add", name], path)
    _run_git(["commit", "-q", "-m", message], path)
    return _run_git(["rev-parse", "HEAD"], path).stdout.strip()


@pytest.fixture
def stacked_base_repo(tmp_path: Path) -> tuple[Path, str, str]:
    """A feature based on another branch while main has an unrelated sibling."""
    repo = tmp_path / "repo"
    _init_scratch_repo(repo)
    _commit_file(repo, "base.txt", "base\n", "base commit")
    _run_git(["checkout", "-q", "-b", "stacked-base"], repo)
    stacked_tip = _commit_file(
        repo, "stacked.txt", "STACKED-BASE-SENTINEL\n", "stacked base commit"
    )
    _run_git(["checkout", "-q", "-b", "feature"], repo)
    _commit_file(repo, "feature.txt", "FEATURE-SENTINEL\n", "feature commit")
    _run_git(["checkout", "-q", "trunk"], repo)
    main_tip = _commit_file(
        repo, "sibling.txt", "SIBLING-MAIN-SENTINEL\n", "sibling main commit"
    )
    _run_git(["update-ref", "refs/remotes/origin/main", main_tip], repo)
    _run_git(
        ["update-ref", "refs/remotes/origin/stacked-base", stacked_tip], repo
    )
    _run_git(["checkout", "-q", "feature"], repo)
    return repo, stacked_tip, main_tip


@pytest.fixture
def isolated_delta_repo(tmp_path: Path) -> Path:
    """A scratch repo whose own history contains none of the strings the
    assertions below pin.

    `delta-review.sh` inlines `git diff <base>..HEAD` of whatever checkout it
    runs in. Run at this repository's own ROOT with `REVIEW_BASE_SHA=HEAD^`,
    that diff is this very commit — the composer's implementation lines and
    this file's assertion strings included — so a substring assertion on the
    emitted brief is satisfied by the inlined diff whether or not the live
    composer still emits the line. Two commits, so `HEAD^` resolves; the
    payloads are inert and the second carries a sentinel so a test can prove
    it really ran against this repo and not ROOT."""
    repo = tmp_path / "isolated-delta-repo"
    _init_scratch_repo(repo)
    _commit_file(repo, "base.txt", "inert base payload\n", "base commit")
    _commit_file(
        repo, "delta.txt", f"{ISOLATED_DELTA_SENTINEL}\n", "delta commit"
    )
    return repo


def _composer_cwd(script: Path, isolated_delta_repo: Path) -> Path:
    """Working directory a composer can be asserted against honestly.

    Only `delta-review.sh` inlines a diff of the checkout it runs in, so only
    it needs the isolated repo. `mk-review.sh` and `mk-docs-review.sh` take
    their diff from `gh` (stubbed), and ROOT carries the workflow inventory
    they read, so they stay at ROOT."""
    return isolated_delta_repo if script.name == "delta-review.sh" else ROOT


def _argv(
    script: Path | str, *positional: str, scratch: Path
) -> list[Path | str]:
    """Code-review composers take the absolute scratch root as argv5."""
    cmd: list[Path | str] = [script, *positional]
    if Path(script).name in ("mk-review.sh", "delta-review.sh"):
        cmd.append(str(scratch))
    return cmd


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_strict_xfail_contract_omits_generic_rule(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    contract = tmp_path / "contract.txt"
    contract.write_text("OUTCOME: requires strict-xfail coverage\n")
    env = {**stubbed_gh, "REVIEW_CONTRACT_FILE": str(contract)}
    result = subprocess.run(
        _argv(script, "EX1", "example/toolkit", "503", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo), env=env,
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "Test hygiene: do not add xfail markers" not in result.stdout


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_pytest_strict_xfail_mandate_omits_generic_rule(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    contract = tmp_path / "contract.txt"
    contract.write_text(
        "OUTCOME: tests must use pytest.mark.xfail(strict=True) for the known defect\n"
    )
    result = subprocess.run(
        _argv(script, "EX1", "example/toolkit", "503", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env={**stubbed_gh, "REVIEW_CONTRACT_FILE": str(contract)},
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "Test hygiene: do not add xfail markers" not in result.stdout


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_four_argument_composer_reads_strict_xfail_contract_from_pr_body(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    body = tmp_path / "body.md"
    body.write_text("contract: v3\nOUTCOME: requires strict xfail coverage\n\n## Claims\n")
    env = {**stubbed_gh, "FIXTURE_PR_BODY": str(body)}
    env.pop("REVIEW_CONTRACT_FILE", None)
    result = subprocess.run(
        _argv(script, "EX1", "example/toolkit", "503", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo), env=env,
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "Test hygiene: do not add xfail markers" not in result.stdout


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_four_argument_composer_reads_ordinary_contract_from_pr_body(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    body = tmp_path / "body.md"
    body.write_text("contract: v3\nOUTCOME: ordinary coverage\n\n## Claims\n")
    env = {**stubbed_gh, "FIXTURE_PR_BODY": str(body)}
    env.pop("REVIEW_CONTRACT_FILE", None)
    result = subprocess.run(
        _argv(script, "EX1", "example/toolkit", "503", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo), env=env,
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "Test hygiene: do not add xfail markers" in result.stdout


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_negated_strict_xfail_contract_keeps_generic_rule(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    contract = tmp_path / "contract.txt"
    contract.write_text("OUTCOME: strict xfail is not required\n")
    result = subprocess.run(
        _argv(script, "EX1", "example/toolkit", "503", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env={**stubbed_gh, "REVIEW_CONTRACT_FILE": str(contract)},
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "Test hygiene: do not add xfail markers" in result.stdout


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_missing_contract_keeps_generic_rule(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    env = {**stubbed_gh}
    env.pop("REVIEW_CONTRACT_FILE", None)
    result = subprocess.run(
        _argv(script, "EX1", "example/toolkit", "503", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo), env=env,
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "Test hygiene: do not add xfail markers" in result.stdout


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
@pytest.mark.parametrize(
    "contract_text",
    (
        "OUTCOME: do not require strict xfail coverage\n",
        "OUTCOME: no strict xfail is required\n",
        "OUTCOME: never require strict xfail coverage\n",
    ),
)
def test_negated_mandate_keeps_generic_rule(
    script: Path, contract_text: str, stubbed_gh: dict[str, str],
    isolated_delta_repo: Path, tmp_path: Path,
) -> None:
    contract = tmp_path / "contract.txt"
    contract.write_text(contract_text)
    result = subprocess.run(
        _argv(script, "EX1", "example/toolkit", "503", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env={**stubbed_gh, "REVIEW_CONTRACT_FILE": str(contract)},
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "Test hygiene: do not add xfail markers" in result.stdout


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
@pytest.mark.parametrize("visibility", ("PUBLIC", "PRIVATE"))
def test_public_wording_only_for_public_repositories(
    script: Path, visibility: str, stubbed_gh: dict[str, str], isolated_delta_repo: Path,
    tmp_path: Path,
) -> None:
    contract = tmp_path / "contract.txt"
    contract.write_text("OUTCOME: ordinary coverage\n")
    result = subprocess.run(
        _argv(script, "EX1", "example/toolkit", "503", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env={**stubbed_gh, "GH_VISIBILITY": visibility, "REVIEW_CONTRACT_FILE": str(contract)},
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert ("Public repository wording:" in result.stdout) == (visibility == "PUBLIC")
    assert "Test hygiene: do not add xfail markers" in result.stdout


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_visibility_lookup_failure_keeps_wording_check(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    result = subprocess.run(
        _argv(script, "EX1", "example/toolkit", "503", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env={**stubbed_gh, "GH_VISIBILITY_FAIL": "1"},
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "Public repository wording:" in result.stdout


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_composer_emits_sandbox_baseline_scorer_gate(
    script: Path,
    stubbed_gh: dict[str, str],
    isolated_delta_repo: Path,
    tmp_path: Path,
) -> None:
    result = subprocess.run(
        _argv(script, "DG3", "example/toolkit", "503", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert (
        "python3 skills/orchestrate/sandbox_expected_failures.py "
        'test-launch-seat.sh --output "$CAPTURED_SUITE_OUTPUT"'
        in result.stdout
    )
    assert "Its exit status is the lane's baseline gate." in result.stdout
    assert "for any other suite, do not call the scorer" in result.stdout
    assert "explicitly report that it has no manifest entry" in result.stdout

def test_every_composer_is_valid_bash_and_carries_the_review_contract() -> None:
    for script in SCRIPTS:
        assert subprocess.run(["bash", "-n", script], cwd=ROOT).returncode == 0
        source = script.read_text()
        for verdict in VERDICTS:
            assert verdict in source
        assert not re.search(r"\b(cleared|flagged)\b", source, re.IGNORECASE)
        assert not re.search(r"head\s+-[0-9]+.*(?:claims|body)|(?:claims|body).*head\s+-[0-9]+", source)


def test_every_composer_parses_under_the_system_bash() -> None:
    # macOS ships bash 3.2 as /bin/bash. It reads a quote inside a here-document
    # in $( ... ) as opening a string, which a newer bash on PATH does not.
    scripts = sorted(COMPOSERS.glob("*.sh"))
    assert set(SCRIPTS) <= set(scripts), scripts
    for script in scripts:
        parsed = subprocess.run(["/bin/bash", "-n", script], text=True, capture_output=True)
        assert parsed.returncode == 0, parsed.stderr


# A directory recipe that leaves files out with --ignore=, as a workflow writes one.
MADE_UP_SUITE_RUN = (
    "python -m pytest skills/orchestrate/tests --ignore=skills/orchestrate/tests/test_made_up.py -q"
)


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_composer_emits_complete_claims_mutation_and_exact_ci_rules(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    workflows = isolated_delta_repo / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "suite.yml").write_text(
        f"jobs:\n  suite:\n    steps:\n      - name: suite\n        run: {MADE_UP_SUITE_RUN}\n"
    )
    result = subprocess.run(
        _argv(script, "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=isolated_delta_repo,
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert "TAIL-MARKER-PROVES-CLAIMS-ARE-NOT-TRUNCATED" in result.stdout
    assert "Mutate only in a copy of the reviewed head" in result.stdout
    assert " apply <patch>`" in result.stdout
    assert " checkout -- <file>`" in result.stdout
    assert "Independently choose and run your own mutation" in result.stdout
    assert "against the head under review" in result.stdout
    assert "for every condition or branch" in result.stdout
    assert (
        "do not merely inspect or replay the builder's mutation table"
        in result.stdout
    )
    assert "workflow's EXACT test command" in result.stdout
    assert MADE_UP_SUITE_RUN in result.stdout
    assert "</dev/null` only to a command that does not consume piped stdin" in result.stdout
    assert "ps`/`pgrep` may be unavailable" in result.stdout
    assert "grep the complete" in result.stdout
    assert "/Users/" in result.stdout
    assert "any path outside the repository" in result.stdout
    assert "explicitly report that none were found" in result.stdout
    assert "documented environment override pointed at a missing target" in result.stdout
    assert "RUNNER-PARITY:" in result.stdout


IN_PLACE_MUTATION = (
    "Mutate a real implementation line with `sed -i` or `git apply`, observe RED, "
    "restore it with `git checkout -- <file>`"
)


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_composer_puts_every_mutation_in_a_copy_of_the_reviewed_head(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    """A mutate-and-restore in the reviewed worktree erases a builder's uncommitted work."""
    result = subprocess.run(
        _argv(script, "EO11", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    brief = result.stdout
    copy = (
        "<scratch>/mutate-<n>"
        if script.name == "mk-docs-review.sh"
        else f"{tmp_path}/handback/EO11-review-sol-r2/mutate-<n>"
    )
    assert "never in the worktree under review" in brief
    assert f"Make the copy first at {copy}" in brief
    assert f"`git clone --quiet --shared --no-checkout <git-common-dir> {copy}`" in brief
    assert (
        "`<git-common-dir>` is the absolute path "
        "`git rev-parse --path-format=absolute --git-common-dir` prints"
    ) in brief
    assert f"`git -C {copy} checkout --quiet --detach <reviewed head sha>`" in brief
    assert f"`git -C {copy} apply <patch>`" in brief
    assert f"restore the line inside the copy with `git -C {copy} checkout -- <file>`" in brief
    assert "Never edit, check out or restore any file in the worktree under review." in brief
    assert IN_PLACE_MUTATION not in brief
    assert "`git checkout -- <file>`" not in brief
    assert "`sed -i`" not in brief
    assert "except for the temporary mutation and exact restore" not in brief
    assert "copy a worktree" not in brief


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_composer_emits_the_runner_parity_rule_from_its_own_text(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    """The runner-parity phrases must come from the composer, not an inlined diff."""
    result = subprocess.run(
        _argv(script, "EO11", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "RUNNER-PARITY:" in result.stdout
    assert "home-derived literals" in result.stdout


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_composer_asks_for_the_interval_record_as_the_last_line(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    # The pinned review adapter refuses a return whose last non-blank line is
    # not its INTERVAL record, so the brief's Return section ends asking for it.
    result = subprocess.run(
        _argv(script, "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    last = result.stdout.rstrip("\n").splitlines()[-1]
    assert last.startswith(
        "INTERVAL: the last non-blank line of the report, with nothing after it: "
        "`INTERVAL: none` when the verdict relies on no measured time interval;"
    )
    assert (
        "`INTERVAL: from <start event>, <start source> to <end event>, <end source> = <duration>`"
        in last
    )
    assert "the duration a number then ms, s, m, h or d" in last


def test_research_round_one_freezes_outcome_checklist(
    stubbed_gh: dict[str, str],
) -> None:
    result = subprocess.run(
        [SCRIPTS[1], "EX1", "example/toolkit", "503", "1"],
        cwd=ROOT, env={**stubbed_gh, "REVIEW_PAGE_KIND": "research"},
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "against the contract's OUTCOME" in result.stdout
    assert "numbered R1-CHECKLIST" in result.stdout
    assert "frozen when round 1 ends" in result.stdout


def _docs_script() -> str:
    return os.environ.get("REVIEW_COMPOSER_SCRIPT", str(SCRIPTS[1]))


def _docs_rules(output: str) -> str:
    return output.split("## Required checks\n", 1)[1].split(
        "1. Check every factual claim", 1
    )[0]


PAGE_RULE_MARKERS = (
    "R1-CHECKLIST",
    "R1 CHECKLIST ITEM",
    "Frozen round-1 claim checklist",
    "Round 3 is the final round",
    "page against the contract's OUTCOME",
)


def _without_page_rules(output: str) -> str:
    """The brief with the page-kind rules block cut out of Required checks."""
    head, rest = output.split("\nReview this research page", 1)
    return head + rest[rest.index("\n1. Check every factual claim"):]


@pytest.mark.parametrize("page_kind", (None, ""))
@pytest.mark.parametrize("round_number", ("1", "2", "4"))
def test_non_page_brief_carries_no_page_rules(
    round_number: str, page_kind: str | None,
    stubbed_gh: dict[str, str], tmp_path: Path,
) -> None:
    env = dict(stubbed_gh)
    if page_kind is not None:
        env["REVIEW_PAGE_KIND"] = page_kind
    args = ["EX1", "example/toolkit", "503", round_number]
    plain = subprocess.run(
        [_docs_script(), *args], cwd=ROOT, env=env, text=True, capture_output=True,
    )
    assert plain.returncode == 0, plain.stderr
    for marker in PAGE_RULE_MARKERS:
        assert marker not in plain.stdout, f"page rule leaked into non-page brief: {marker}"
    if round_number == "4":
        return
    checklist = tmp_path / "r1.md"
    checklist.write_text("1. Claim checked.\n")
    page = subprocess.run(
        [_docs_script(), *args], cwd=ROOT, text=True, capture_output=True,
        env={**env, "REVIEW_PAGE_KIND": "research",
             "REVIEW_R1_CHECKLIST_FILE": str(checklist)},
    )
    assert page.returncode == 0, page.stderr
    assert "Review this research page" in page.stdout
    assert _without_page_rules(page.stdout) == plain.stdout, (
        "non-page brief is not the page brief minus its page-kind rules"
    )


def test_empty_research_checklist_is_refused(
    stubbed_gh: dict[str, str], tmp_path: Path,
) -> None:
    checklist = tmp_path / "empty.md"
    checklist.touch()
    result = subprocess.run(
        [_docs_script(), "EX1", "example/toolkit", "503", "2"],
        cwd=ROOT, env={**stubbed_gh, "REVIEW_PAGE_KIND": "research",
                       "REVIEW_R1_CHECKLIST_FILE": str(checklist)},
        text=True, capture_output=True,
    )
    assert result.returncode == 2, "empty checklist must be refused"


@pytest.mark.parametrize("content", (" \n\t  \n", "Claims checked, with no numbered item.\n"))
def test_research_checklist_requires_numbered_item(
    content: str, stubbed_gh: dict[str, str], tmp_path: Path,
) -> None:
    checklist = tmp_path / "r1.md"
    checklist.write_text(content)
    result = subprocess.run(
        [_docs_script(), "EX1", "example/toolkit", "503", "2"],
        cwd=ROOT, env={**stubbed_gh, "REVIEW_PAGE_KIND": "research",
                       "REVIEW_R1_CHECKLIST_FILE": str(checklist)},
        text=True, capture_output=True,
    )
    assert result.returncode == 2, f"unnumbered checklist must be refused: {result.stderr}"
    assert "requires a numbered item" in result.stderr
    assert not Path(f"{checklist}.sha256").exists()


def test_research_checklist_digest_survives_next_round(
    stubbed_gh: dict[str, str], tmp_path: Path,
) -> None:
    checklist = tmp_path / "r1.md"
    checklist.write_text("1. Claim checked.\n")
    sidecar = Path(f"{checklist}.sha256")
    env = {**stubbed_gh, "REVIEW_PAGE_KIND": "research",
           "REVIEW_R1_CHECKLIST_FILE": str(checklist)}
    round_two = subprocess.run(
        [_docs_script(), "EX1", "example/toolkit", "503", "2"],
        cwd=ROOT, env=env, text=True, capture_output=True,
    )
    assert round_two.returncode == 0, round_two.stderr
    assert sidecar.read_text() == hashlib.sha256(checklist.read_bytes()).hexdigest() + "\n", "round 2 must write the checklist digest"
    round_three = subprocess.run(
        [_docs_script(), "EX1", "example/toolkit", "503", "3"],
        cwd=ROOT, env=env, text=True, capture_output=True,
    )
    assert round_three.returncode == 0, f"unchanged checklist must pass round 3: {round_three.stderr}"


def test_research_checklist_change_after_round_two_is_refused(
    stubbed_gh: dict[str, str], tmp_path: Path,
) -> None:
    checklist = tmp_path / "r1.md"
    checklist.write_text("1. Original claim.\n")
    env = {**stubbed_gh, "REVIEW_PAGE_KIND": "research",
           "REVIEW_R1_CHECKLIST_FILE": str(checklist)}
    round_two = subprocess.run(
        [_docs_script(), "EX1", "example/toolkit", "503", "2"],
        cwd=ROOT, env=env, text=True, capture_output=True,
    )
    assert round_two.returncode == 0, round_two.stderr
    checklist.write_text("1. Changed claim.\n")
    round_three = subprocess.run(
        [_docs_script(), "EX1", "example/toolkit", "503", "3"],
        cwd=ROOT, env=env, text=True, capture_output=True,
    )
    assert round_three.returncode == 2, "changed checklist must be refused in round 3"
    assert str(checklist) in round_three.stderr


def test_research_existing_digest_sidecar_is_not_overwritten(
    stubbed_gh: dict[str, str], tmp_path: Path,
) -> None:
    checklist = tmp_path / "r1.md"
    checklist.write_text("1. Claim checked.\n")
    sidecar = Path(f"{checklist}.sha256")
    original = hashlib.sha256(checklist.read_bytes()).hexdigest() + "\n\n"
    sidecar.write_text(original)
    result = subprocess.run(
        [_docs_script(), "EX1", "example/toolkit", "503", "2"],
        cwd=ROOT, env={**stubbed_gh, "REVIEW_PAGE_KIND": "research",
                       "REVIEW_R1_CHECKLIST_FILE": str(checklist)},
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert sidecar.read_text() == original, "existing digest sidecar must not be overwritten"


def test_unknown_page_kind_is_refused(stubbed_gh: dict[str, str]) -> None:
    result = subprocess.run(
        [_docs_script(), "EX1", "example/toolkit", "503", "1"],
        cwd=ROOT, env={**stubbed_gh, "REVIEW_PAGE_KIND": "other"},
        text=True, capture_output=True,
    )
    assert result.returncode == 2, "unknown page kind must be refused"


def test_research_round_one_records_missing_outcome(
    stubbed_gh: dict[str, str],
) -> None:
    result = subprocess.run(
        [_docs_script(), "EX1", "example/toolkit", "503", "1"],
        cwd=ROOT, env={**stubbed_gh, "REVIEW_PAGE_KIND": "research"},
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "Record a missing OUTCOME requirement as a finding now." in _docs_rules(result.stdout)


@pytest.mark.parametrize("round_number", ("2", "3"))
def test_research_later_round_outcome_and_final_round(
    round_number: str, stubbed_gh: dict[str, str], tmp_path: Path,
) -> None:
    checklist = tmp_path / "r1.md"
    checklist.write_text("1. Claim checked.\n")
    result = subprocess.run(
        [_docs_script(), "EX1", "example/toolkit", "503", round_number],
        cwd=ROOT, env={**stubbed_gh, "REVIEW_PAGE_KIND": "research",
                       "REVIEW_R1_CHECKLIST_FILE": str(checklist)},
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    rules = _docs_rules(result.stdout)
    assert "against the contract's OUTCOME" in rules
    if round_number == "3":
        assert "Round 3 is the final round:" in rules
        assert "there is no round 4 review" in rules
        assert "A FALSE CLAIM raised in round 3 must be corrected or removed in the landing commit without another review round." in rules
        assert "Only an unresolved R1 CHECKLIST ITEM or a newly noticed omission may be listed on the page under Known gaps; then land the page." in rules
        assert "or record it on the page under Known gaps" not in rules
    else:
        assert "Round 3 is the final round:" not in rules


@pytest.mark.parametrize("round_number", ("2", "3"))
def test_topic_later_rounds_carry_frozen_checklist_and_block_rule(
    round_number: str, stubbed_gh: dict[str, str], tmp_path: Path,
) -> None:
    checklist = tmp_path / "r1-checklist.md"
    checklist.write_text("1. Evidence supports claim A.\n2. Contract outcome B is covered.\n")
    result = subprocess.run(
        [SCRIPTS[1], "EX1", "example/toolkit", "503", round_number],
        cwd=ROOT,
        env={**stubbed_gh, "REVIEW_PAGE_KIND": "topic",
             "REVIEW_R1_CHECKLIST_FILE": str(checklist)},
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert "## Frozen round-1 claim checklist — verbatim\n1. Evidence supports claim A.\n2. Contract outcome B is covered." in result.stdout
    assert "may block only on a false claim or an item on that checklist" in result.stdout
    assert "newly noticed omission for the page's Known gaps list" in result.stdout
    assert "do not request another review round for it" in result.stdout
    if round_number == "3":
        assert "then land the page" in _docs_rules(result.stdout)


def test_research_later_round_requires_frozen_checklist(
    stubbed_gh: dict[str, str],
) -> None:
    result = subprocess.run(
        [SCRIPTS[1], "EX1", "example/toolkit", "503", "2"],
        cwd=ROOT, env={**stubbed_gh, "REVIEW_PAGE_KIND": "research"},
        text=True, capture_output=True,
    )
    assert result.returncode == 2
    assert "requires a nonempty REVIEW_R1_CHECKLIST_FILE from round 1" in result.stderr


def test_research_review_stops_after_three_rounds(
    stubbed_gh: dict[str, str],
) -> None:
    result = subprocess.run(
        [SCRIPTS[1], "EX1", "example/toolkit", "503", "4"],
        cwd=ROOT, env={**stubbed_gh, "REVIEW_PAGE_KIND": "research"},
        text=True, capture_output=True,
    )
    assert result.returncode == 2
    assert "reviews stop after round 3" in result.stderr


def _compose_code_review_brief(
    stubbed_gh: dict[str, str], scratch: Path, *, touched: str | None = None
) -> str:
    env = (
        stubbed_gh
        if touched is None
        else {**stubbed_gh, "FIXTURE_TOUCHED": touched}
    )
    result = subprocess.run(
        _argv(COMPOSERS / "mk-review.sh", "EF15", "example/toolkit", "451", "2", scratch=scratch),
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_code_review_brief_requires_the_invocation_path_check(
    stubbed_gh: dict[str, str],
    tmp_path: Path,
) -> None:
    output = _compose_code_review_brief(stubbed_gh, tmp_path)
    phrase = "does every invocation path still run?"

    assert phrase in output
    assert output.index("## Required checks") < output.index(phrase)
    assert output.index(phrase) < output.index("## CI-gating checks")


def test_code_review_brief_requires_the_pr_body_against_code_check(
    stubbed_gh: dict[str, str],
    tmp_path: Path,
) -> None:
    output = _compose_code_review_brief(stubbed_gh, tmp_path)
    phrase = "check the PR body against the code"

    assert phrase in output
    assert output.index("## Required checks") < output.index(phrase)
    assert output.index(phrase) < output.index("## CI-gating checks")


STEP_ONE_PREFIX = {
    "mk-review.sh": "1. Re-derive the behavioral seams",
    "delta-review.sh": "1. For every prior finding",
}
STEP_ONE_PHRASES = (
    "does every invocation path still run?",
    "check the PR body against the code",
)


def _compose_step_one(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, scratch: Path
) -> tuple[str, str]:
    result = subprocess.run(
        _argv(script, "EH16", "example/toolkit", "451", "2", scratch=scratch),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    step_one = next(
        line
        for line in result.stdout.splitlines()
        if line.startswith(STEP_ONE_PREFIX[script.name])
    )
    return result.stdout, step_one


@pytest.mark.parametrize(
    "script",
    (COMPOSERS / "mk-review.sh", COMPOSERS / "delta-review.sh"),
    ids=lambda script: script.name,
)
def test_new_review_steps_carry_no_classification_examples(
    script: Path,
    stubbed_gh: dict[str, str],
    isolated_delta_repo: Path,
    tmp_path: Path,
) -> None:
    _, step_one = _compose_step_one(script, stubbed_gh, isolated_delta_repo, tmp_path)

    assert (
        re.search(
            r"\b(BUG|NIT|MAJOR|MINOR|BLOCKER|APPROVE|APPROVE-WITH-FINDINGS|REQUEST CHANGES)\b",
            step_one,
        )
        is None
    )
    assert "severity" not in step_one


@pytest.mark.parametrize("phrase", STEP_ONE_PHRASES)
def test_delta_review_step_one_carries_the_step_one_checks(
    phrase: str,
    stubbed_gh: dict[str, str],
    isolated_delta_repo: Path,
    tmp_path: Path,
) -> None:
    output, step_one = _compose_step_one(
        COMPOSERS / "delta-review.sh", stubbed_gh, isolated_delta_repo, tmp_path
    )

    assert phrase in step_one, f"delta-review step 1 must carry {phrase!r}"
    assert output.count(phrase) == 1, (
        f"{phrase!r} must appear only in step 1; got {output.count(phrase)}"
    )


@pytest.mark.parametrize(
    "script",
    (COMPOSERS / "mk-review.sh", COMPOSERS / "delta-review.sh"),
    ids=lambda script: script.name,
)
@pytest.mark.parametrize(
    ("touched", "expected_steps"),
    (
        pytest.param(None, ["1", "2", "3", "4", "5", "6"], id="non-guard"),
        pytest.param(
            "dot_claude/hooks/executable_destructive-command-guard.sh",
            ["1", "2", "3", "4", "5", "6", "7"],
            id="guard",
        ),
    ),
)
def test_code_review_brief_requires_four_invariant_probes(
    script: Path,
    touched: str | None,
    expected_steps: list[str],
    stubbed_gh: dict[str, str],
    isolated_delta_repo: Path,
    tmp_path: Path,
) -> None:
    env = (
        stubbed_gh
        if touched is None
        else {**stubbed_gh, "FIXTURE_TOUCHED": touched}
    )
    result = subprocess.run(
        _argv(script, "EF45", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr

    output = result.stdout
    required_start = output.index("## Required checks")
    ci_start = output.index("## CI-gating checks")
    required_checks = output[required_start:ci_start]
    lead = (
        "Invariant probes — for every guard, bound, or persisted artifact the "
        "change adds or relies on"
    )
    phrases = (
        "every producer of a guarded resource",
        "what other signal means the same",
        "who can write",
        "crash matrix",
    )

    assert output.count(lead) == 1, (
        f"{script.name} must render the invariant-probe lead exactly once"
    )
    assert required_start < output.index(lead) < ci_start, (
        f"{script.name} must render invariant probes inside Required checks"
    )
    lead_line = required_checks[required_checks.index(lead) :].splitlines()[0]
    assert lead_line.endswith(
        "or state that the change adds none"
    ), f"{script.name} invariant-probe lead line must end 'or state that the change adds none'; got: {lead_line!r}"
    for phrase in phrases:
        assert output.count(phrase) == 1, (
            f"{script.name} must render {phrase!r} exactly once; "
            f"got {output.count(phrase)}"
        )
        assert phrase in required_checks, (
            f"{script.name} must render {phrase!r} before CI-gating checks"
        )

    block = required_checks[required_checks.index(lead) :]
    forbidden = re.search(
        r"\b(?:BUG|NIT|MAJOR|MINOR|BLOCKER|severity)\b",
        block,
        flags=re.IGNORECASE,
    )
    assert forbidden is None, (
        f"invariant-probe block must not add classification guidance; "
        f"found {forbidden.group(0)!r}"
    )

    rendered_steps = re.findall(r"(?m)^(\d+)\. ", required_checks)
    assert rendered_steps == expected_steps, (
        f"{script.name} must preserve required-check numbering; "
        f"got {rendered_steps}"
    )
    guard_step = "7. Guard-row differential matrix:"
    if touched is None:
        assert guard_step not in output
    else:
        assert output.index(guard_step) < output.index(lead), (
            f"{script.name} must render invariant probes after the guard step"
        )


def test_new_checks_appear_in_a_non_guard_brief_and_do_not_renumber_the_guard_step(
    stubbed_gh: dict[str, str],
    tmp_path: Path,
) -> None:
    invocation_check = "does every invocation path still run?"
    pr_body_check = "check the PR body against the code"
    guard_step = "7. Guard-row differential matrix:"

    non_guard_output = _compose_code_review_brief(stubbed_gh, tmp_path)
    assert invocation_check in non_guard_output
    assert pr_body_check in non_guard_output
    assert guard_step not in non_guard_output

    guard_output = _compose_code_review_brief(
        stubbed_gh,
        tmp_path,
        touched="dot_claude/hooks/executable_destructive-command-guard.sh",
    )
    assert invocation_check in guard_output
    assert pr_body_check in guard_output
    assert guard_output.count(guard_step) == 1

@pytest.mark.parametrize(
    "script",
    (COMPOSERS / "mk-review.sh", COMPOSERS / "delta-review.sh"),
    ids=lambda script: script.name,
)
def test_code_review_composer_emits_ci_gating_checks(
    script: Path,
    stubbed_gh: dict[str, str],
    isolated_delta_repo: Path,
    tmp_path: Path,
) -> None:
    result = subprocess.run(
        _argv(script, "DO12", "example/toolkit", "503", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert "Check layer dependencies" in result.stdout
    assert "python3 scripts/check-layers.py" in result.stdout
    assert "Step `if:` condition: none." in result.stdout
    assert "check_pr_attestations" not in result.stdout


@pytest.mark.parametrize(
    "script",
    (COMPOSERS / "mk-review.sh", COMPOSERS / "delta-review.sh"),
    ids=lambda script: script.name,
)
@pytest.mark.parametrize(
    "touched",
    (
        "dot_claude/hooks/executable_destructive-command-guard.sh",
        "dot_claude/hooks/executable_git-guard.sh",
        "dot_claude/hooks/destructive-command-policy.sh",
        "scripts/lib/sandbox-envelope.sh",
    ),
)
def test_guard_row_review_brief_requires_matrix_on_every_round(
    script: Path,
    touched: str,
    stubbed_gh: dict[str, str],
    isolated_delta_repo: Path,
    tmp_path: Path,
) -> None:
    env = {**stubbed_gh, "FIXTURE_TOUCHED": touched}
    result = subprocess.run(
        _argv(script, "DG3", "example/toolkit", "503", "3", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=env,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert "7. Guard-row differential matrix:" in result.stdout
    assert "even when this round changes only tests or corpus data" in result.stdout
    assert "counts by from→to and every unintended main-deny→non-deny case named" in result.stdout
    assert (
        'In the dotfiles-core repository, run `DD3_BASE_SHA="$(git rev-parse origin/main)" '
        'bash .tests/differential.test.sh`' in result.stdout
    )
    assert "`bash .tests/git-guard.test.sh`" in result.stdout
    assert "`bash .tests/exfil-guard.test.sh`" in result.stdout
    assert "`bash .tests/skill-load-guard.test.sh`" in result.stdout
    assert "no differential corpus exists yet" in result.stdout
    if touched == "scripts/lib/sandbox-envelope.sh":
        assert 'git worktree add --detach "$review_tmp/base" origin/main' in result.stdout
        assert 'git worktree add --detach "$review_tmp/head" HEAD\n' in result.stdout
    assert "suite alone is a unit suite, not a differential" in result.stdout


@pytest.mark.parametrize(
    "script",
    (COMPOSERS / "mk-review.sh", COMPOSERS / "delta-review.sh"),
    ids=lambda script: script.name,
)
def test_non_guard_review_brief_omits_matrix(
    script: Path,
    stubbed_gh: dict[str, str],
    isolated_delta_repo: Path,
    tmp_path: Path,
) -> None:
    result = subprocess.run(
        _argv(script, "DG3", "example/toolkit", "503", "3", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert "Guard-row differential matrix:" not in result.stdout


def test_delta_composer_inlines_prior_findings_and_delta(
    stubbed_gh: dict[str, str],
    isolated_delta_repo: Path,
    tmp_path: Path,
) -> None:
    result = subprocess.run(
        _argv(SCRIPTS[2], "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=isolated_delta_repo,
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert "FIX-1: The original implementation skipped the workflow command." in result.stdout
    assert "## Delta diff — complete (HEAD^..HEAD)" in result.stdout
    assert "diff --git" in result.stdout
    assert f"+{ISOLATED_DELTA_SENTINEL}" in result.stdout


def test_delta_composer_uses_pull_request_base_for_stacked_branch(
    stacked_base_repo: tuple[Path, str, str], tmp_path: Path
) -> None:
    repo, stacked_tip, _ = stacked_base_repo
    env = _gh_stub_env(tmp_path)
    env["REVIEW_FINDINGS_FILE"] = "none"
    env["GH_BASE_REF_NAME"] = "stacked-base"
    env["GH_BASE_REF_OID"] = stacked_tip
    result = subprocess.run(
        _argv(SCRIPTS[2], "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=repo,
        env=env,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert "SIBLING-MAIN-SENTINEL" not in result.stdout
    assert "STACKED-BASE-SENTINEL" not in result.stdout
    assert "FEATURE-SENTINEL" in result.stdout
    assert "source: git merge-base origin/stacked-base HEAD" in result.stdout


def test_delta_composer_base_override_wins(
    stacked_base_repo: tuple[Path, str, str], tmp_path: Path
) -> None:
    repo, _, main_tip = stacked_base_repo
    env = _gh_stub_env(tmp_path)
    env["REVIEW_FINDINGS_FILE"] = "none"
    env["REVIEW_BASE_SHA"] = main_tip
    env["GH_FAIL_BASE_LOOKUP"] = "1"
    result = subprocess.run(
        _argv(SCRIPTS[2], "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=repo,
        env=env,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert "source: REVIEW_BASE_SHA" in result.stdout
    assert "SIBLING-MAIN-SENTINEL" in result.stdout


def test_delta_composer_refuses_when_pull_request_base_lookup_fails(
    stacked_base_repo: tuple[Path, str, str], tmp_path: Path
) -> None:
    repo, _, _ = stacked_base_repo
    env = _gh_stub_env(tmp_path)
    env["REVIEW_FINDINGS_FILE"] = "none"
    env["GH_FAIL_BASE_LOOKUP"] = "1"
    result = subprocess.run(
        _argv(SCRIPTS[2], "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=repo,
        env=env,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 3, (result.returncode, result.stdout, result.stderr)
    assert "could not resolve the base for example/toolkit#451 with gh" in result.stderr
    assert "REVIEW_BASE_SHA" in result.stderr

@pytest.mark.parametrize(
    ("findings_kind", "rel_path"),
    (
        ("unset", None),
        ("empty-string", ""),
        ("missing", "nonexistent-findings.md"),
        ("empty-file", "empty-findings.md"),
    ),
)
def test_delta_composer_refuses_unset_missing_and_empty_findings_file(
    findings_kind: str,
    rel_path: str | None,
    tmp_path: Path,
    isolated_delta_repo: Path,
) -> None:
    env = _gh_stub_env(tmp_path)
    env["REVIEW_BASE_SHA"] = "HEAD^"
    expected_path: str | None = None
    if findings_kind == "unset":
        env.pop("REVIEW_FINDINGS_FILE", None)
    elif findings_kind == "empty-string":
        env["REVIEW_FINDINGS_FILE"] = ""
    elif findings_kind == "missing":
        assert rel_path is not None
        missing_file = tmp_path / rel_path
        env["REVIEW_FINDINGS_FILE"] = str(missing_file)
        expected_path = str(missing_file)
    elif findings_kind == "empty-file":
        assert rel_path is not None
        empty_file = tmp_path / rel_path
        empty_file.touch()
        env["REVIEW_FINDINGS_FILE"] = str(empty_file)
        expected_path = str(empty_file)

    result = subprocess.run(
        _argv(COMPOSERS / "delta-review.sh", "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=isolated_delta_repo,
        env=env,
        text=True,
        capture_output=True,
    )

    assert result.returncode != 0, (
        f"expected non-zero returncode for {findings_kind}, got {result.returncode}; "
        f"stdout: {result.stdout}; stderr: {result.stderr}"
    )
    assert "REVIEW_FINDINGS_FILE" in result.stderr
    if expected_path is not None:
        assert expected_path in result.stderr
    assert _gh_invocations(tmp_path) == [], (
        f"stub gh must not be invoked before refusal on {findings_kind}, "
        f"recorded invocations: {_gh_invocations(tmp_path)}"
    )


@pytest.mark.parametrize(
    "case",
    ("unset", "missing", "empty"),
)
def test_delta_composer_refusal_never_invokes_stub_gh(
    case: str,
    tmp_path: Path,
    isolated_delta_repo: Path,
) -> None:
    """The refusal check must run before any gh call."""
    env = _gh_stub_env(tmp_path)
    env["REVIEW_BASE_SHA"] = "HEAD^"
    if case == "unset":
        env.pop("REVIEW_FINDINGS_FILE", None)
    elif case == "missing":
        env["REVIEW_FINDINGS_FILE"] = str(tmp_path / "absent-findings.md")
    elif case == "empty":
        empty = tmp_path / "empty-findings.md"
        empty.touch()
        env["REVIEW_FINDINGS_FILE"] = str(empty)

    result = subprocess.run(
        _argv(COMPOSERS / "delta-review.sh", "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=isolated_delta_repo,
        env=env,
        text=True,
        capture_output=True,
    )

    assert result.returncode != 0, result.stderr
    assert _gh_invocations(tmp_path) == []


def test_delta_composer_refuses_whitespace_only_findings_file(
    tmp_path: Path,
    isolated_delta_repo: Path,
) -> None:
    """A whitespace-only findings file refuses with exit 2 and zero gh calls."""
    whitespace_file = tmp_path / "whitespace-findings.md"
    whitespace_file.write_text("   \n\n  \t\n  \n", encoding="utf-8")
    env = _gh_stub_env(tmp_path)
    env["REVIEW_BASE_SHA"] = "HEAD^"
    env["REVIEW_FINDINGS_FILE"] = str(whitespace_file)

    result = subprocess.run(
        _argv(COMPOSERS / "delta-review.sh", "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=isolated_delta_repo,
        env=env,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 2, (
        f"expected returncode 2 for whitespace-only findings file, got {result.returncode}; "
        f"stdout: {result.stdout}; stderr: {result.stderr}"
    )
    assert "REVIEW_FINDINGS_FILE" in result.stderr
    assert str(whitespace_file) in result.stderr
    assert _gh_invocations(tmp_path) == [], (
        "stub gh must not be invoked before refusal on whitespace-only findings file, "
        f"recorded invocations: {_gh_invocations(tmp_path)}"
    )


def test_delta_composer_none_findings_file_composes_without_blocking_line(
    tmp_path: Path,
    isolated_delta_repo: Path,
) -> None:
    env = _gh_stub_env(tmp_path)
    env["REVIEW_BASE_SHA"] = "HEAD^"
    env["REVIEW_FINDINGS_FILE"] = "none"

    result = subprocess.run(
        _argv(COMPOSERS / "delta-review.sh", "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=isolated_delta_repo,
        env=env,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert "No prior findings." in result.stdout
    assert "blocking brief-input finding" not in result.stdout
    prior_section = result.stdout.split("## Prior findings — verbatim and complete", 1)[1].split("## Builder claims", 1)[0]
    assert "blocking" not in prior_section.lower()


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_all_composers_carry_importing_suite_instruction(
    script: Path,
    stubbed_gh: dict[str, str],
    isolated_delta_repo: Path,
    tmp_path: Path,
) -> None:
    result = subprocess.run(
        _argv(script, "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert (
        "for every touched file, find each test that imports, sources or executes it (grep the repo), run that suite or state why not"
        in result.stdout
    )
    assert (
        "suites that only run on main (clean-account, launchd-kit portable, readme-truth checks — find them in `.github/workflows/`)"
        in result.stdout
    )
    assert (
        "do a no-argument dry run of any wrapper whose default-argument path changed"
        in result.stdout
    )

@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_composer_emits_the_verdict_first_line_requirement(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    """DC5 r2 item 5: every composer's emitted brief must tell the reviewer
    the report file's first line must be the bare `VERDICT: <TOKEN>` line —
    no heading, no bold — and must name the accepted tokens.

    `_composer_cwd` keeps `delta-review.sh` out of ROOT: the sentences
    asserted below are added by this commit, so a delta of this commit would
    satisfy every assertion on its own."""
    result = subprocess.run(
        _argv(script, "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert (
        "first line of your report file must be the bare token line"
        in result.stdout
    )
    assert "VERDICT: <TOKEN>" in result.stdout
    for token in (
        "APPROVE",
        "APPROVE_WITH_FINDINGS",
        "APPROVE-WITH-FINDINGS",
        "REQUEST_CHANGES",
        "REQUEST-CHANGES",
        "REQUEST CHANGES",
    ):
        assert token in result.stdout


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.name)
def test_composer_names_both_clean_zero_finding_sentinels(
    script: Path, stubbed_gh: dict[str, str], isolated_delta_repo: Path, tmp_path: Path
) -> None:
    """Both backends' clean sentinels must be named in the emitted brief.

    `_composer_cwd` keeps `delta-review.sh` out of ROOT so a delta of this
    commit cannot satisfy the assertions on its own.
    """
    result = subprocess.run(
        _argv(script, "DC5", "example/toolkit", "451", "2", scratch=tmp_path),
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert "### Issues" in result.stdout
    assert "## FINDINGS" in result.stdout
    assert "No bugs or security issues found." in result.stdout
    assert "containing `none`" in result.stdout
    assert "non-sentinel prose inside a findings section is a parse failure" in result.stdout


@pytest.mark.parametrize(
    "script",
    (COMPOSERS / "mk-review.sh", COMPOSERS / "delta-review.sh"),
    ids=lambda script: script.name,
)
@pytest.mark.parametrize("round_number", ("1", "2"))
def test_generated_brief_names_sol_lane_handback_path(
    script: Path,
    stubbed_gh: dict[str, str],
    isolated_delta_repo: Path,
    round_number: str,
    tmp_path: Path,
) -> None:
    """A generated review brief names the absolute lane-writable hand-back.

    Shape matches scripts/lane-launch.sh: `$scratch_abs/handback/${id}-r${round}`
    with id=<ROW>-review-sol and scratch_abs the per-row job dir. The emitted
    path is absolute; resolved from the reviewer's cwd (the worktree) it equals
    that lane-writable root.
    """
    row = "EF15"
    scratch = tmp_path / "job"
    worktree = _composer_cwd(script, isolated_delta_repo)
    result = subprocess.run(
        _argv(script, row, "example/toolkit", "451", round_number, scratch=scratch),
        cwd=worktree,
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    lane_writable = scratch / "handback" / f"{row}-review-sol-r{round_number}"
    expected = f"HANDBACK: {lane_writable}/"
    other_round = "2" if round_number == "1" else "1"
    other = f"HANDBACK: {scratch / 'handback' / f'{row}-review-sol-r{other_round}'}/"
    assert expected in result.stdout
    assert other not in result.stdout
    match = re.search(r"^HANDBACK: (.+)$", result.stdout, re.MULTILINE)
    assert match is not None
    emitted = match.group(1)
    assert emitted.startswith("/"), emitted
    resolved = (worktree / emitted).resolve()
    assert resolved == lane_writable.resolve()


@pytest.mark.parametrize(
    "script",
    (COMPOSERS / "mk-review.sh", COMPOSERS / "delta-review.sh"),
    ids=lambda script: script.name,
)
@pytest.mark.parametrize(
    "root",
    (
        pytest.param(None, id="missing"),
        pytest.param("relative-scratch", id="relative"),
        pytest.param("./relative-scratch", id="dot-relative"),
        pytest.param("", id="empty"),
    ),
)
def test_composer_refuses_missing_or_relative_scratch_root(
    script: Path,
    root: str | None,
    stubbed_gh: dict[str, str],
    isolated_delta_repo: Path,
) -> None:
    argv: list[Path | str] = [script, "EF15", "example/toolkit", "451", "1"]
    if root is not None:
        argv.append(root)
    result = subprocess.run(
        argv,
        cwd=_composer_cwd(script, isolated_delta_repo),
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 2, result.stderr
    if root is None:
        assert "usage:" in result.stderr
        assert "<scratch-root>" in result.stderr
    else:
        assert "scratch-root must be an absolute path" in result.stderr
        if root:
            assert root in result.stderr
        else:
            assert "empty" in result.stderr


# --- the invariants register: "Check these first" in mk-review.sh ------------
# The register, its grammar and selection are in skills/orchestrate/brief_invariants.py.

CHECK_FIRST_IDS = re.compile(r"^- \*\*(I[0-9]+):", re.MULTILINE)


def _check_first(output: str) -> list[str]:
    start = output.index("## Check these first\n")
    end = output.index("## Required checks", start)
    return CHECK_FIRST_IDS.findall(output[start:end])


def test_mk_review_lists_the_guard_invariants_before_the_required_checks(
    stubbed_gh: dict[str, str], tmp_path: Path
) -> None:
    output = _compose_code_review_brief(
        stubbed_gh, tmp_path, touched="scripts/merge-pr.sh\nREADME.md"
    )
    assert output.count("## Check these first\n") == 1
    assert output.index("## PR diff — complete") < output.index("## Check these first")
    assert output.index("## Check these first") < output.index("## Required checks")
    assert _check_first(output) == ["I1", "I2", "I3", "I4", "I5"]
    assert "(tags: guard, merge-path, all)" in output


def test_mk_review_lists_only_the_all_rules_for_a_non_trigger_pr(
    stubbed_gh: dict[str, str], tmp_path: Path
) -> None:
    output = _compose_code_review_brief(stubbed_gh, tmp_path, touched="README.md")
    assert _check_first(output) == ["I5"]


def test_mk_review_classifies_a_parser_file(stubbed_gh: dict[str, str], tmp_path: Path) -> None:
    output = _compose_code_review_brief(stubbed_gh, tmp_path, touched="skills/_lib/sot_rows.py")
    assert _check_first(output) == ["I2", "I5"]


def _scratch_composer(tmp_path: Path, register_text: str | None) -> Path:
    """A copy of the composers, the register parser and its loaders, laid out like the repo."""
    root = tmp_path / "tree"
    review_briefs = Path("skills/orchestrate/references/review-briefs")
    rels = [review_briefs / item.name for item in (ROOT / review_briefs).iterdir() if item.is_file()]
    rels += [
        Path("skills/orchestrate/brief_invariants.py"),
        Path("skills/orchestrate/design_block.py"),
        Path("skills/orchestrate/row_paths.py"),
        Path("scripts/review_receipts.py"),
        Path("guard-paths.json"),
    ]
    for rel in rels:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes((ROOT / rel).read_bytes())
        (root / rel).chmod((ROOT / rel).stat().st_mode)
    shutil.copytree(ROOT / "guard-paths.d", root / "guard-paths.d")
    if register_text is not None:
        (root / "skills/orchestrate/references/brief-invariants.md").write_text(register_text)
    return root / review_briefs / "mk-review.sh"


def _register_rule(n: int, cite: str = "#1217") -> str:
    return f"### I{n}: Rule {n}\n- Rule: keep it.\n- Red test: break it.\n- Cite: {cite}\n- Applies: all\n"


@pytest.mark.parametrize(
    "register_text, name",
    [
        (None, "invariants_register_unreadable"),
        ("Preamble.\n\n" + "\n".join(_register_rule(n) for n in range(1, 14)), "invariants_over_cap"),
        ("Preamble.\n\n" + "\n".join(_register_rule(n) for n in range(1, 7)), "invariants_brief_over_cap: 6"),
        ("Preamble.\n\n" + _register_rule(1, cite="none"), "invariants_cite_missing: I1"),
        ("Preamble.\n\n" + _register_rule(1) + "stray\n", "invariants_stray_text"),
    ],
    ids=["unreadable", "over-cap", "brief-over-cap", "cite", "stray"],
)
def test_mk_review_composes_no_brief_when_the_register_refuses(
    stubbed_gh: dict[str, str], tmp_path: Path, register_text: str | None, name: str
) -> None:
    script = _scratch_composer(tmp_path, register_text)
    result = subprocess.run(
        _argv(script, "EF15", "example/toolkit", "451", "1", scratch=tmp_path),
        cwd=ROOT,
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert f"brief_invariants: {name}" in result.stderr
    assert "mk-review.sh: the invariants register refused" in result.stderr


def test_mk_review_scratch_copy_with_a_good_register_composes(
    stubbed_gh: dict[str, str], tmp_path: Path
) -> None:
    script = _scratch_composer(tmp_path, "Preamble.\n\n" + _register_rule(1))
    result = subprocess.run(
        _argv(script, "EF15", "example/toolkit", "451", "1", scratch=tmp_path),
        cwd=ROOT,
        env=stubbed_gh,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert _check_first(result.stdout) == ["I1"]
