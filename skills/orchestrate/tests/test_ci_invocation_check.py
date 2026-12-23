"""CLI contract for ci_invocation_check.py."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "ci_invocation_check.py"
COMMAND = "python3 -m pytest pkg/tests -q"
WORKFLOW = f"""\
name: Fixture CI
on:
  push:
    paths:
      - 'pkg/**'
  pull_request:
    paths:
      - 'pkg/**'
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - name: package tests
        run: {COMMAND}
"""

WORKFLOW_PREFIX = """\
name: Fixture
on:
  pull_request:
    paths:
      - 'pkg/**'
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - name: package tests
"""


def _workflow(run: str) -> str:
    return f"{WORKFLOW_PREFIX}        run: {run}\n"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )


def _repo_with_change(
    tmp_path: Path,
    changed_path: str,
    workflows: dict[str, str] | None = None,
) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "fixture@example.com")
    _git(repo, "config", "user.name", "Fixture")

    workflow_dir = repo / ".github" / "workflows"
    workflow_dir.mkdir(parents=True)
    for name, source in (workflows or {"ci.yml": WORKFLOW}).items():
        (workflow_dir / name).write_text(source, encoding="utf-8")
    tests = repo / "pkg" / "tests"
    tests.mkdir(parents=True)
    (tests / "test_package.py").write_text(
        "def test_package():\n    assert True\n", encoding="utf-8"
    )
    other_tests = repo / "other" / "tests"
    other_tests.mkdir(parents=True)
    (other_tests / "test_other.py").write_text(
        "def test_other():\n    assert True\n", encoding="utf-8"
    )
    (repo / "pkg" / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "fixture: baseline")
    _git(repo, "checkout", "-b", "feature")

    changed = repo / changed_path
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.write_text("changed\n", encoding="utf-8")
    _git(repo, "add", changed_path)
    _git(repo, "commit", "-m", "fixture: change")
    return repo


def _run(repo: Path, handback_text: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    handback = tmp_path / "handback.md"
    handback.write_text(handback_text, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(CHECK), str(repo), "--handback", str(handback)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )


def test_omitted_covering_command_is_refused(tmp_path: Path) -> None:
    result = _run(_repo_with_change(tmp_path, "pkg/module.py"), "All tests passed.\n", tmp_path)

    assert result.returncode == 1, "an omitted covering command must be refused"
    assert "REFUSED (covering_command_not_quoted_verbatim)" in result.stdout
    assert f"expected from ci.yml: {COMMAND}" in result.stdout


def test_paraphrased_covering_command_is_refused(tmp_path: Path) -> None:
    result = _run(
        _repo_with_change(tmp_path, "pkg/module.py"),
        "Ran python -m pytest pkg/tests -q successfully.\n",
        tmp_path,
    )

    assert result.returncode == 1, "a paraphrased covering command must be refused"
    assert "REFUSED (covering_command_not_quoted_verbatim)" in result.stdout


def test_verbatim_covering_command_passes(tmp_path: Path) -> None:
    result = _run(
        _repo_with_change(tmp_path, "pkg/module.py"),
        f"Targeted test: `{COMMAND}` — 1 passed.\n",
        tmp_path,
    )

    assert result.returncode == 0, "a verbatim covering command must pass"
    assert "ci-invocation-check: OK (1 touched path(s)" in result.stdout


def test_diff_no_workflow_covers_passes_with_reason(tmp_path: Path) -> None:
    result = _run(
        _repo_with_change(tmp_path, "docs/readme.md"),
        "No workflow covers this docs-only diff.\n",
        tmp_path,
    )

    assert result.returncode == 0, "an uncovered diff must pass"
    assert "no workflow covers the touched files — nothing to verify" in result.stdout


def test_invalid_workflow_yaml_is_refused_before_coverage(tmp_path: Path) -> None:
    invalid = (
        "name: 'unterminated\n"
        + WORKFLOW_PREFIX.split("\n", 1)[1]
        + f"        run: {COMMAND}\n"
    )
    result = _run(
        _repo_with_change(
            tmp_path, "pkg/module.py", workflows={"ci.yml": invalid}
        ),
        f"`{COMMAND}`\n",
        tmp_path,
    )

    assert result.returncode == 2, "invalid workflow YAML must refuse verification"
    assert "REFUSED (workflow_invalid_yaml)" in result.stderr
    assert "ci.yml" in result.stderr


def test_valid_schedule_trigger_is_accepted(tmp_path: Path) -> None:
    scheduled = (
        "name: Scheduled CI\n"
        "on:\n"
        "  schedule:\n"
        "    - cron: '0 0 * * *'\n"
        "  pull_request:\n"
        "    paths:\n"
        "      - 'pkg/**'\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - run: {COMMAND}\n"
    )
    result = _run(
        _repo_with_change(
            tmp_path, "pkg/module.py", workflows={"scheduled.yml": scheduled}
        ),
        f"`{COMMAND}`\n",
        tmp_path,
    )

    assert result.returncode == 0, "a valid schedule trigger must be accepted"
    assert "ci-invocation-check: OK (1 touched path(s)" in result.stdout, (
        "a valid schedule with the exact command must produce the verified result"
    )


def test_schedule_trigger_covers_paths_outside_filtered_events(tmp_path: Path) -> None:
    command = "make test"
    scheduled = (
        "name: Scheduled CI\n"
        "on:\n"
        "  schedule:\n"
        "    - cron: '0 0 * * *'\n"
        "  pull_request:\n"
        "    paths:\n"
        "      - 'pkg/**'\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - run: {command}\n"
    )
    result = _run(
        _repo_with_change(
            tmp_path, "docs/readme.md", workflows={"scheduled.yml": scheduled}
        ),
        f"`{command}`\n",
        tmp_path,
    )

    assert result.returncode == 0, "an unfiltered schedule must cover every path"
    assert "ci-invocation-check: OK (1 touched path(s)" in result.stdout, (
        "schedule coverage must not fall through to the uncovered-diff result"
    )


def test_malformed_schedule_trigger_is_refused_by_name(tmp_path: Path) -> None:
    malformed = (
        "name: Scheduled CI\n"
        "on:\n"
        "  schedule:\n"
        "    - timezone: UTC\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - run: {COMMAND}\n"
    )
    result = _run(
        _repo_with_change(
            tmp_path, "pkg/module.py", workflows={"scheduled.yml": malformed}
        ),
        f"`{COMMAND}`\n",
        tmp_path,
    )

    assert result.returncode == 2, "a schedule entry without cron must be refused"
    assert "REFUSED (workflow_schema_invalid)" in result.stderr
    assert "scheduled.yml" in result.stderr
    assert "`on.schedule[0]` must be a mapping with a string `cron`" in result.stderr, (
        "a missing cron must be reported as a type error, not a grammar error"
    )


def _scheduled(cron: str, extra: str = "") -> str:
    # A YAML double-quoted scalar keeps newlines and other whitespace exactly;
    # a single-quoted scalar would fold a newline into a space.
    return (
        "name: Scheduled CI\n"
        "on:\n"
        "  schedule:\n"
        f"    - cron: {json.dumps(cron)}\n"
        f"{extra}"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - run: {COMMAND}\n"
    )


def _cron_results(
    tmp_path: Path, crons: list[str]
) -> list[tuple[str, subprocess.CompletedProcess[str]]]:
    """Run the check once per cron against one scratch repo.

    Workflows are read from the worktree and the touched path from committed
    history, so rewriting the workflow file between runs leaves the diff alone.
    """
    import yaml

    repo = _repo_with_change(
        tmp_path, "pkg/module.py", workflows={"scheduled.yml": _scheduled("0 0 * * *")}
    )
    workflow = repo / ".github" / "workflows" / "scheduled.yml"
    results = []
    for cron in crons:
        assert yaml.safe_load(json.dumps(cron)) == cron, f"fixture must keep {cron!r}"
        workflow.write_text(_scheduled(cron), encoding="utf-8")
        results.append((cron, _run(repo, f"`{COMMAND}`\n", tmp_path)))
    return results


def _refusal_mismatches(
    tmp_path: Path, vectors: list[tuple[str, int, str, str]]
) -> list[tuple[str, int, str]]:
    """Return every vector not refused with its field and problem named."""
    results = _cron_results(tmp_path, [cron for cron, *_ in vectors])
    mismatches = []
    for (cron, field, unit, problem), (_, result) in zip(vectors, results):
        prefix = (
            "REFUSED (workflow_schema_invalid) scheduled.yml: "
            f"`on.schedule[0].cron` field {field} ({unit})"
        )
        if (
            result.returncode != 2
            or prefix not in result.stderr
            or problem not in result.stderr
        ):
            mismatches.append((cron[:40], result.returncode, result.stderr[:300]))
    return mismatches


def test_cron_that_is_not_five_valid_fields_is_refused_by_name(tmp_path: Path) -> None:
    for cron, result in _cron_results(
        tmp_path, ["", "* * * *", "* * * * * *", "@daily"]
    ):
        assert result.returncode == 2, f"cron {cron!r} must be refused"
        assert "REFUSED (workflow_schema_invalid)" in result.stderr, (
            f"cron {cron!r} must be refused as a schema error"
        )
        assert "must have five fields" in result.stderr, (
            f"cron {cron!r} must be refused for its field count"
        )


def test_cron_letters_outside_month_and_weekday_names_are_refused_by_name(
    tmp_path: Path,
) -> None:
    month = "is not a month name (JAN-DEC)"
    weekday = "is not a day of week name (SUN-SAT)"
    vectors = [
        ("0 0 * FOO MON", 4, "month", f"'FOO' {month}"),
        ("0 0 * JAN NOPE", 5, "day of week", f"'NOPE' {weekday}"),
        ("MON 0 * * *", 1, "minute", "letters are not allowed in the minute field"),
        ("0 JAN * * *", 2, "hour", "letters are not allowed in the hour field"),
        ("0 0 SUN * *", 3, "day of month", "letters are not allowed in the day of month field"),
        ("0 0 L * *", 3, "day of month", "letters are not allowed in the day of month field"),
        ("H 0 * * *", 1, "minute", "letters are not allowed in the minute field"),
        ("0 0 * MON *", 4, "month", f"'MON' {month}"),
        ("0 0 * * JAN", 5, "day of week", f"'JAN' {weekday}"),
        ("0 0 * JAN-FOO *", 4, "month", f"'FOO' {month}"),
        ("0 0 * * FOO-FRI", 5, "day of week", f"'FOO' {weekday}"),
        ("0 0 * * MON,NOPE", 5, "day of week", f"'NOPE' {weekday}"),
        ("0 0 * * FOO/2", 5, "day of week", f"'FOO' {weekday}"),
        ("0 0 * JANUARY *", 4, "month", f"'JANUARY' {month}"),
        ("0 0 * * MONDAY", 5, "day of week", f"'MONDAY' {weekday}"),
        ("0 0 * * L", 5, "day of week", f"'L' {weekday}"),
        # 'frı'.upper() == 'FRI' in Python; names are ASCII only.
        ("0 0 * * frı", 5, "day of week", "is not a number or a day of week name"),
    ]

    mismatches = _refusal_mismatches(tmp_path, vectors)

    assert not mismatches, mismatches


def test_cron_value_outside_its_field_range_is_refused_by_name(tmp_path: Path) -> None:
    long_run = "1" * 5000  # longer than int()'s default 4300-digit limit
    vectors = [
        ("60 * * * *", 1, "minute", "'60' is outside 0-59"),
        ("* 24 * * *", 2, "hour", "'24' is outside 0-23"),
        ("* * 0 * *", 3, "day of month", "'0' is outside 1-31"),
        ("* * 32 * *", 3, "day of month", "'32' is outside 1-31"),
        ("* * * 0 *", 4, "month", "'0' is outside 1-12"),
        ("* * * 13 *", 4, "month", "'13' is outside 1-12"),
        ("* * * * 7", 5, "day of week", "'7' is outside 0-6"),
        ("0000000000060 * * * *", 1, "minute", "'0000000000060' is outside 0-59"),
        ("* * * * 00007", 5, "day of week", "'00007' is outside 0-6"),
        (f"{long_run} * * * *", 1, "minute", "is outside 0-59"),
    ]

    mismatches = _refusal_mismatches(tmp_path, vectors)

    assert not mismatches, mismatches


def test_cron_range_running_backwards_is_refused_by_name(tmp_path: Path) -> None:
    vectors = [
        ("* 5-1 * * *", 2, "hour", "range '5-1' runs backwards"),
        ("0 0 * * SAT-SUN", 5, "day of week", "range 'SAT-SUN' runs backwards"),
        ("0 0 * DEC-JAN *", 4, "month", "range 'DEC-JAN' runs backwards"),
    ]

    mismatches = _refusal_mismatches(tmp_path, vectors)

    assert not mismatches, mismatches


def test_cron_step_that_is_not_a_positive_number_is_refused_by_name(
    tmp_path: Path,
) -> None:
    vectors = [
        ("*/0 * * * *", 1, "minute", "step '0' must be a positive number"),
        ("*/00 * * * *", 1, "minute", "step '00' must be a positive number"),
        ("*/ * * * *", 1, "minute", "step '' must be a positive number"),
        ("1/2/3 * * * *", 1, "minute", "step '2/3' must be a positive number"),
        ("0 0 * * */MON", 5, "day of week", "step 'MON' must be a positive number"),
        ("*/-1 * * * *", 1, "minute", "step '-1' must be a positive number"),
        ("*/٣ * * * *", 1, "minute", "must be a positive number"),
    ]

    mismatches = _refusal_mismatches(tmp_path, vectors)

    assert not mismatches, mismatches


def test_cron_token_outside_the_grammar_is_refused_by_name(tmp_path: Path) -> None:
    vectors = [
        ("-1 * * * *", 1, "minute", "has an empty value"),
        ("1- * * * *", 1, "minute", "has an empty value"),
        ("1-2-3 * * * *", 1, "minute", "'2-3' is not a number"),
        ("** * * * *", 1, "minute", "'**' is not a number"),
        ("0 0 ? * *", 3, "day of month", "'?' is not a number"),
        ("0 0 * * 1#2", 5, "day of week", "'1#2' is not a number or a day of week name"),
        ("0 0 15W * *", 3, "day of month", "'15W' is not a number"),
        ("٣ * * * *", 1, "minute", "is not a number"),
        ("0 0 * * +1", 5, "day of week", "'+1' is not a number or a day of week name"),
    ]

    mismatches = _refusal_mismatches(tmp_path, vectors)

    assert not mismatches, mismatches


def test_cron_empty_list_item_is_refused_by_name(tmp_path: Path) -> None:
    vectors = [
        ("1,,2 * * * *", 1, "minute", "has an empty list item"),
        ("1, * * * *", 1, "minute", "has an empty list item"),
        (",1 * * * *", 1, "minute", "has an empty list item"),
    ]

    mismatches = _refusal_mismatches(tmp_path, vectors)

    assert not mismatches, mismatches


def test_cron_separator_other_than_space_or_tab_is_refused_by_name(
    tmp_path: Path,
) -> None:
    vectors = [
        ("0 0 * * *\n", 5, "day of week", "is not a number or a day of week name"),
        ("0 0 * * *　", 5, "day of week", "is not a number or a day of week name"),
        ("0\xa00 * * * *", 1, "minute", "is not a number"),
        ("0\n0 * * * *", 1, "minute", "is not a number"),
    ]

    mismatches = _refusal_mismatches(tmp_path, vectors)

    assert not mismatches, mismatches


def test_five_field_cron_expressions_stay_valid(tmp_path: Path) -> None:
    accepted = [
        "0 0 * * *",
        "*/15 1-5 * JAN MON",
        # GitHub's documented examples.
        "15 * * * *",
        "2,10 4,5 * * *",
        "30 4-6 * * *",
        "20/15 * * * *",
        "0 9 * * MON-FRI",
        "0 0 1 JAN,JUL *",
        "0 0 * jan mon",
        "0 0 * Jan Mon",
        "0-30/10 * * * *",
        "59 23 31 12 6",
        "0 0 1 1 0",
        "0 0 * DEC SAT",
        "0  0\t* * *",
        " 0 0 * * * ",
        "05 * * * *",
        "0 0 * * MON/2",
        "0 0 * * SUN-6",
        "0 0 * 1-DEC *",
        # GitHub documents value bounds and positive steps, not number width or
        # a step maximum: leading zeros and any positive step stay valid.
        "005 * * * *",
        "001-005 * * * *",
        "000000000000000000000059 * * * *",
        "0 0 * * 000006",
        "*/60 * * * *",
        "*/61 * * * *",
        "0 */25 * * *",
        "0 0 * * */7",
        "0 0 * * */8",
        "*/0001 * * * *",
        "*/" + "9" * 5000 + " * * * *",  # never converted to int
    ]

    rejected = [
        (cron[:40], result.returncode, result.stderr[:300])
        for cron, result in _cron_results(tmp_path, accepted)
        if result.returncode != 0
    ]

    assert not rejected, rejected


def test_schedule_entry_timezone_is_left_unvalidated(tmp_path: Path) -> None:
    result = _run(
        _repo_with_change(
            tmp_path,
            "pkg/module.py",
            workflows={
                "scheduled.yml": _scheduled("0 0 * * *", "      timezone: Not/AZone\n")
            },
        ),
        f"`{COMMAND}`\n",
        tmp_path,
    )

    assert result.returncode == 0, (
        "a schedule entry's timezone is not part of the cron grammar"
    )


def test_each_workflow_and_every_multicommand_line_are_required(
    tmp_path: Path,
) -> None:
    unit = "python3 -m pytest pkg/tests/unit -q"
    integration = "python3 -m pytest pkg/tests/integration -q"
    two_workflows = _repo_with_change(
        tmp_path / "two-workflows",
        "pkg/module.py",
        workflows={
            "unit.yml": _workflow(unit),
            "integration.yml": _workflow(integration),
        },
    )
    tied = _run(two_workflows, f"`{unit}`\n", tmp_path / "two-workflows")

    assert tied.returncode == 1, "every covering workflow must be an obligation"
    assert f"expected from integration.yml: {integration}" in tied.stdout

    block = (
        WORKFLOW_PREFIX
        + "        run: |\n"
        + f"          {unit}\n"
        + f"          {integration}\n"
    )
    multicommand = _repo_with_change(
        tmp_path / "multicommand",
        "pkg/module.py",
        workflows={"ci.yml": block},
    )
    partial = _run(multicommand, f"`{unit}`\n", tmp_path / "multicommand")

    assert partial.returncode == 1, "a partial multicommand quote must be refused"
    assert integration in partial.stdout

    complete = _run(
        multicommand,
        f"```\n{unit}\n{integration}\n```\n",
        tmp_path / "multicommand",
    )
    assert complete.returncode == 0, "an exact fenced multicommand scalar must pass"


def test_each_covering_workflow_requires_a_command_quote(tmp_path: Path) -> None:
    other = "python3 -m pytest other/tests -q"
    repo = _repo_with_change(
        tmp_path,
        "pkg/module.py",
        workflows={
            "pkg.yml": _workflow(COMMAND),
            "other.yml": _workflow(other),
        },
    )

    partial = _run(repo, f"`{COMMAND}`\n", tmp_path)
    assert partial.returncode == 1, "every covering workflow must supply an obligation"
    assert f"expected from other.yml: {other}" in partial.stdout

    complete = _run(repo, f"`{COMMAND}`\n`{other}`\n", tmp_path)
    assert complete.returncode == 0, "quoting both covering commands must pass"


def test_whitespace_changed_inside_quoted_command_is_refused(tmp_path: Path) -> None:
    exact = "python3  -m pytest pkg/tests -q"
    result = _run(
        _repo_with_change(
            tmp_path, "pkg/module.py", workflows={"ci.yml": _workflow(exact)}
        ),
        f"`{COMMAND}`\n",
        tmp_path,
    )

    assert result.returncode == 1, "whitespace changes are not verbatim quotes"
    assert f"expected from ci.yml: {exact}" in result.stdout


def test_covering_workflow_with_only_uses_steps_is_refused(tmp_path: Path) -> None:
    workflow = (
        WORKFLOW_PREFIX.split("jobs:\n", 1)[0]
        + "jobs:\n"
        + "  test:\n"
        + "    runs-on: ubuntu-latest\n"
        + "    steps:\n"
        + "      - uses: actions/checkout@v4\n"
        + "      - uses: actions/setup-python@v5\n"
    )
    repo = _repo_with_change(tmp_path, "pkg/module.py", workflows={"ci.yml": workflow})

    result = _run(repo, "All tests passed.\n", tmp_path)

    assert result.returncode == 2, "a covering workflow with no run command is unverifiable"
    assert (
        "REFUSED (covering_workflow_without_run) ci.yml: "
        "filters match but workflow has no run command"
    ) in result.stderr


def test_workflow_scope_command_is_required(tmp_path: Path) -> None:
    result = _run(
        _repo_with_change(
            tmp_path,
            "pkg/module.py",
            workflows={"ci.yml": _workflow("make test")},
        ),
        "No command quoted.\n",
        tmp_path,
    )

    assert result.returncode == 1, "an unscoped command covers its matching workflow"
    assert "expected from ci.yml: make test" in result.stdout


def _checker_module():
    """Import the checker under test from its file, as the CLI tests run it."""
    import importlib.util

    name = "ci_invocation_check_under_test"
    spec = importlib.util.spec_from_file_location(name, CHECK)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_duplicate_workflow_key_is_refused_as_invalid_yaml(tmp_path: Path) -> None:
    duplicate_run = (
        WORKFLOW_PREFIX
        + "        run: make first\n"
        + "        run: make second\n"
    )
    duplicate_on = (
        "name: Fixture\n"
        "on:\n"
        "  pull_request:\n"
        "    paths:\n"
        "      - 'other/**'\n"
        "on:\n"
        "  pull_request:\n"
        "    paths:\n"
        "      - 'pkg/**'\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: make second\n"
    )
    for name, source, key in (
        ("step", duplicate_run, "run"),
        ("top", duplicate_on, "on"),
    ):
        result = _run(
            _repo_with_change(
                tmp_path / name, "pkg/module.py", workflows={"ci.yml": source}
            ),
            "`make second`\n",
            tmp_path / name,
        )

        assert result.returncode == 2, f"a duplicate {key!r} key must refuse verification"
        assert "REFUSED (workflow_invalid_yaml) ci.yml" in result.stderr
        assert f"duplicate key: {key!r}" in result.stderr


def test_on_key_is_read_as_the_trigger_and_true_stays_boolean(tmp_path: Path) -> None:
    import yaml

    loader = _checker_module()._StrictUniqueKeyLoader
    # GitHub reads workflows as YAML 1.2: `on`, `off`, `yes` and `no` are
    # strings, and only `true` and `false` are booleans.
    assert yaml.load("on: push\n", Loader=loader) == {"on": "push"}
    assert yaml.load("off: no\n", Loader=loader) == {"off": "no"}
    assert yaml.load("a: yes\nb: true\nc: FALSE\n", Loader=loader) == {
        "a": "yes",
        "b": True,
        "c": False,
    }

    result = _run(_repo_with_change(tmp_path, "pkg/module.py"), "No quote.\n", tmp_path)

    assert result.returncode == 1, "`on:` must be read as the workflow's triggers"
    assert "REFUSED (covering_command_not_quoted_verbatim)" in result.stdout


# GitHub's filter-pattern cheat sheet examples, as (patterns, path, matches).
# The patterns are checked in order and the last matching pattern decides.
_DOCUMENTED_FILTERS = [
    (["*"], "README.md", True),
    (["*"], "server.rb", True),
    (["*"], "docs/README.md", False),
    (["*.jsx?"], "page.js", True),
    (["*.jsx?"], "page.jsx", True),
    (["*.jsx?"], "page.jsxx", False),
    (["**"], "all/the/files.md", True),
    (["*.js"], "app.js", True),
    (["*.js"], "js/index.js", False),
    (["**.js"], "index.js", True),
    (["**.js"], "js/index.js", True),
    (["**.js"], "src/js/app.js", True),
    (["docs/*"], "docs/README.md", True),
    (["docs/*"], "docs/a/b.md", False),
    (["docs/**"], "docs/a/b.md", True),
    (["docs/**"], "docs/mona/octocat.txt", True),
    (["docs/**/*.md"], "docs/README.md", True),
    (["docs/**/*.md"], "docs/a/markdown/guide.md", True),
    (["**/docs/**"], "docs/hello.md", True),
    (["**/docs/**"], "space/docs/plan/space.doc", True),
    (["**/README.md"], "README.md", True),
    (["**/README.md"], "js/README.md", True),
    (["**/*src/**"], "a/src/app.js", True),
    (["**/*src/**"], "my-src/code/js/app.js", True),
    (["**/*src/**"], "a/source/app.js", False),
    (["**/*-post.md"], "my-post.md", True),
    (["**/*-post.md"], "path/their-post.md", True),
    (["**/migrate-*.sql"], "db/sept/migrate-v1.sql", True),
    (["v[12].[0-9]+.[0-9]+"], "v1.10.1", True),
    (["v[12].[0-9]+.[0-9]+"], "v2.0.0", True),
    (["v[12].[0-9]+.[0-9]+"], "v3.0.0", False),
    (["v[12].[0-9]+.[0-9]+"], "v1..1", False),
    (["[CB]at"], "Cat", True),
    (["[CB]at"], "Hat", False),
    (["[1-2]00"], "200", True),
    (["src/a+.py"], "src/a.py", True),
    (["src/a+.py"], "src/aaa.py", True),
    (["src/a+.py"], "src/.py", False),
    (["docs/!draft.md"], "docs/!draft.md", True),
    (["*.md", "!README.md"], "hello.md", True),
    (["*.md", "!README.md"], "README.md", False),
    (["*.md", "!README.md"], "docs/hello.md", False),
    (["*.md", "!README.md", "README*"], "README.md", True),
    (["*.md", "!README.md", "README*"], "README.doc", True),
]


def test_path_filters_follow_github_filter_pattern_examples() -> None:
    path_matches = _checker_module()._path_matches
    mismatches = []
    for patterns, path, expected in _DOCUMENTED_FILTERS:
        try:
            actual = path_matches(path, patterns)
        except Exception as error:  # report every vector, not the first raise
            actual = f"{type(error).__name__}: {error}"
        if actual is not expected:
            mismatches.append((patterns, path, expected, actual))

    assert not mismatches, mismatches


def test_optional_character_filter_covers_both_documented_paths(
    tmp_path: Path,
) -> None:
    workflow = WORKFLOW_PREFIX.replace("'pkg/**'", "'*.jsx?'") + "        run: make test\n"
    for changed in ("page.js", "page.jsx"):
        repo = _repo_with_change(
            tmp_path / changed, changed, workflows={"ci.yml": workflow}
        )
        result = _run(repo, "No quote.\n", tmp_path / changed)

        assert result.returncode == 1, f"'*.jsx?' must cover {changed}"
        assert f"touched path: {changed}" in result.stdout


def test_single_star_stays_in_its_directory_and_double_star_crosses(
    tmp_path: Path,
) -> None:
    for pattern, rc in (("docs/*", 0), ("docs/**", 1)):
        workflow = (
            WORKFLOW_PREFIX.replace("'pkg/**'", f"'{pattern}'") + "        run: make docs\n"
        )
        name = "double" if pattern.endswith("**") else "single"
        repo = _repo_with_change(
            tmp_path / name, "docs/a/b.md", workflows={"ci.yml": workflow}
        )
        result = _run(repo, "No quote.\n", tmp_path / name)

        assert result.returncode == rc, f"{pattern!r} against docs/a/b.md"


def _filtered(pattern: str, field: str) -> str:
    return (
        "name: Filtered CI\n"
        "on:\n"
        "  pull_request:\n"
        f"    {field}:\n"
        f"      - {json.dumps(pattern)}\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - run: {COMMAND}\n"
    )


def test_path_filter_syntax_github_does_not_document_is_refused_by_name(
    tmp_path: Path,
) -> None:
    import yaml

    follow = "must follow a character or a [] class"
    listing = "must list letters and digits or a-z, A-Z or 0-9 ranges"
    undocumented = "has no documented meaning in GitHub path filters"
    vectors = [
        ("?abc", "paths", f"'?' at offset 0 {follow}"),
        ("*.js*?", "paths", f"'?' at offset 5 {follow}"),
        ("**+", "paths", f"'+' at offset 2 {follow}"),
        ("a??", "paths", f"'?' at offset 2 {follow}"),
        ("[!a]b", "paths", f"'[!a]' {listing}"),
        ("[a-]", "paths", f"'[a-]' {listing}"),
        ("[._]x", "paths", f"'[._]' {listing}"),
        ("[]x", "paths", f"'[]' {listing}"),
        ("[A-z]", "paths", "range 'A-z' must stay within a-z, A-Z or 0-9"),
        ("[z-a]", "paths", "range 'z-a' runs backwards"),
        ("[9-0]", "paths", "range '9-0' runs backwards"),
        ("src/[ab", "paths", "'[' at offset 4 is never closed"),
        ("src/{a,b}.py", "paths", f"'{{' {undocumented}"),
        ("src/\\*.py", "paths", f"'\\\\' {undocumented}"),
        ("@(a|b)", "paths", f"'(' {undocumented}"),
        ("a]b", "paths", f"']' {undocumented}"),
        ("!{a}", "paths", f"'{{' {undocumented}"),
        ("src/{a,b}.py", "paths-ignore", f"'{{' {undocumented}"),
    ]
    repo = _repo_with_change(
        tmp_path, "pkg/module.py", workflows={"filtered.yml": _filtered("**", "paths")}
    )
    workflow = repo / ".github" / "workflows" / "filtered.yml"
    mismatches = []
    for pattern, field, problem in vectors:
        assert yaml.safe_load(json.dumps(pattern)) == pattern, pattern
        workflow.write_text(_filtered(pattern, field), encoding="utf-8")
        result = _run(repo, f"`{COMMAND}`\n", tmp_path)
        expected = (
            "REFUSED (workflow_schema_invalid) filtered.yml: "
            f"`on.pull_request.{field}` pattern {pattern!r}: {problem}"
        )
        if result.returncode != 2 or expected not in result.stderr:
            mismatches.append((pattern, field, result.returncode, result.stderr[:300]))

    assert not mismatches, mismatches


def _calling(uses: str, inline: str = "") -> str:
    return (
        WORKFLOW_PREFIX.split("jobs:\n", 1)[0]
        + "jobs:\n"
        + inline
        + "  shared:\n"
        + f"    uses: {uses}\n"
    )


_INLINE_LINT_JOB = (
    "  lint:\n"
    "    runs-on: ubuntu-latest\n"
    "    steps:\n"
    "      - run: make lint\n"
)


def _reusable(run: str, uses: str = "") -> str:
    called = f"  nested:\n    uses: {uses}\n" if uses else ""
    return (
        "name: Reusable\n"
        "on:\n"
        "  workflow_call:\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - run: {run}\n"
        f"{called}"
    )


def test_remote_reusable_workflow_in_a_covering_workflow_is_refused(
    tmp_path: Path,
) -> None:
    remote = "octo-org/ci/.github/workflows/test.yml@v1"
    workflows = {"ci.yml": _calling(remote, _INLINE_LINT_JOB)}
    covered = _run(
        _repo_with_change(tmp_path / "covered", "pkg/module.py", workflows=workflows),
        "`make lint`\n",
        tmp_path / "covered",
    )

    assert covered.returncode == 2, "a remote reusable workflow cannot be verified"
    assert (
        "REFUSED (reusable_workflow_unverifiable) ci.yml: "
        f"`jobs.shared.uses` calls {remote!r}, which is not a local "
        "./.github/workflows/ file the check can inspect"
    ) in covered.stderr

    uncovered = _run(
        _repo_with_change(tmp_path / "uncovered", "docs/readme.md", workflows=workflows),
        "Docs only.\n",
        tmp_path / "uncovered",
    )

    assert uncovered.returncode == 0, "only a covering workflow's calls are refused"
    assert "nothing to verify" in uncovered.stdout


def test_local_reusable_workflow_that_cannot_be_inspected_is_refused(
    tmp_path: Path,
) -> None:
    present = {"reusable.yml": _reusable("make reusable-test")}
    vectors = [
        (
            "with-ref",
            "./.github/workflows/reusable.yml@main",
            present,
            "is not a local ./.github/workflows/ file the check can inspect",
        ),
        (
            "subdirectory",
            "./.github/workflows/sub/reusable.yml",
            present,
            "is not a local ./.github/workflows/ file the check can inspect",
        ),
        (
            "missing",
            "./.github/workflows/missing.yml",
            present,
            "which does not exist in the worktree",
        ),
        (
            "cycle",
            "./.github/workflows/ci.yml",
            {},
            "which is already in the call chain ci.yml",
        ),
    ]
    mismatches = []
    for name, uses, others, problem in vectors:
        repo = _repo_with_change(
            tmp_path / name,
            "pkg/module.py",
            workflows={"ci.yml": _calling(uses, _INLINE_LINT_JOB), **others},
        )
        result = _run(repo, "`make lint`\n`make reusable-test`\n", tmp_path / name)
        expected = (
            "REFUSED (reusable_workflow_unverifiable) ci.yml: "
            f"`jobs.shared.uses` calls {uses!r}"
        )
        if (
            result.returncode != 2
            or expected not in result.stderr
            or problem not in result.stderr
        ):
            mismatches.append((name, result.returncode, result.stderr[:300]))

    assert not mismatches, mismatches


def test_local_reusable_workflow_commands_join_the_caller(tmp_path: Path) -> None:
    repo = _repo_with_change(
        tmp_path,
        "pkg/module.py",
        workflows={
            "ci.yml": _calling("./.github/workflows/reusable.yml"),
            "reusable.yml": _reusable(
                "make reusable-test", "./.github/workflows/nested.yml"
            ),
            "nested.yml": _reusable("make nested-test"),
        },
    )

    partial = _run(repo, "`make reusable-test`\n", tmp_path)

    assert partial.returncode == 1, "a nested local call's command is an obligation"
    assert "expected from ci.yml: make nested-test" in partial.stdout, (
        "a called workflow's commands are obligations of the caller"
    )

    complete = _run(repo, "`make reusable-test`\n`make nested-test`\n", tmp_path)

    assert complete.returncode == 0, "quoting every called command must pass"
    assert "ci-invocation-check: OK (1 touched path(s)" in complete.stdout


def _filtered_list(field: str, patterns: list[str]) -> str:
    listed = "".join(f"      - {json.dumps(pattern)}\n" for pattern in patterns)
    return (
        "name: Filtered CI\n"
        "on:\n"
        "  pull_request:\n"
        f"    {field}:\n"
        f"{listed}"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - run: {COMMAND}\n"
    )


def test_paths_list_with_only_negative_patterns_is_refused(tmp_path: Path) -> None:
    vectors = [
        ("only-negative", "paths", ["!docs/**"], 2),
        ("two-negatives", "paths", ["!docs/**", "!other/**"], 2),
        ("mixed", "paths", ["pkg/**", "!pkg/docs/**"], 0),
        ("ignore-only-negative", "paths-ignore", ["!docs/**"], 0),
    ]
    mismatches = []
    for name, field, patterns, rc in vectors:
        repo = _repo_with_change(
            tmp_path / name,
            "pkg/module.py",
            workflows={"filtered.yml": _filtered_list(field, patterns)},
        )
        result = _run(repo, f"`{COMMAND}`\n", tmp_path / name)
        expected = (
            "REFUSED (workflow_schema_invalid) filtered.yml: "
            "`on.pull_request.paths` has only negative patterns; "
            "GitHub requires at least one positive pattern"
        )
        refused = expected in result.stderr
        if result.returncode != rc or refused != (rc == 2):
            mismatches.append(
                (name, result.returncode, result.stdout[:200], result.stderr[:300])
            )

    assert not mismatches, mismatches


def _event_filters(event: str, filters: str) -> str:
    return (
        "name: Filtered CI\n"
        "on:\n"
        f"  {event}:\n"
        f"{filters}"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - run: {COMMAND}\n"
    )


def test_empty_paths_list_is_refused_like_a_negative_only_one(
    tmp_path: Path,
) -> None:
    vectors = [
        ("push-empty", "push", "    paths: []\n", 2),
        ("pull-request-empty", "pull_request", "    paths: []\n", 2),
        ("push-one-positive", "push", "    paths: ['pkg/**']\n", 0),
        (
            "pull-request-one-positive",
            "pull_request",
            "    paths: ['pkg/**']\n",
            0,
        ),
        ("push-absent", "push", "    branches: [main]\n", 0),
        ("pull-request-absent", "pull_request", "    branches: [main]\n", 0),
        ("push-ignore-empty", "push", "    paths-ignore: []\n", 0),
    ]
    mismatches = []
    for name, event, filters, rc in vectors:
        repo = _repo_with_change(
            tmp_path / name,
            "pkg/module.py",
            workflows={"filtered.yml": _event_filters(event, filters)},
        )
        result = _run(repo, f"`{COMMAND}`\n", tmp_path / name)
        expected = (
            "REFUSED (workflow_schema_invalid) filtered.yml: "
            f"`on.{event}.paths` has only negative patterns; "
            "GitHub requires at least one positive pattern"
        )
        refused = expected in result.stderr
        passed = "ci-invocation-check: OK (1 touched path(s)" in result.stdout
        uncovered = "nothing to verify" in result.stdout
        if (
            result.returncode != rc
            or refused != (rc == 2)
            or passed != (rc == 0)
            or uncovered
        ):
            mismatches.append(
                (name, result.returncode, result.stdout[:200], result.stderr[:300])
            )

    assert not mismatches, mismatches


def test_both_local_reusable_workflow_forms_resolve_and_a_ref_is_refused(
    tmp_path: Path,
) -> None:
    mismatches = []
    for name, uses in (
        ("dot", "./.github/workflows/reusable.yml"),
        ("dollar", "$/.github/workflows/reusable.yml"),
    ):
        repo = _repo_with_change(
            tmp_path / name,
            "pkg/module.py",
            workflows={
                "ci.yml": _calling(uses, _INLINE_LINT_JOB),
                "reusable.yml": _reusable("make reusable-test"),
            },
        )
        partial = _run(repo, "`make lint`\n", tmp_path / name)
        complete = _run(repo, "`make lint`\n`make reusable-test`\n", tmp_path / name)
        if (
            partial.returncode != 1
            or "expected from ci.yml: make reusable-test" not in partial.stdout
            or complete.returncode != 0
        ):
            mismatches.append(
                (name, partial.returncode, complete.returncode, complete.stderr[:300])
            )

    assert not mismatches, mismatches

    with_ref = "$/.github/workflows/reusable.yml@main"
    repo = _repo_with_change(
        tmp_path / "dollar-ref",
        "pkg/module.py",
        workflows={
            "ci.yml": _calling(with_ref, _INLINE_LINT_JOB),
            "reusable.yml": _reusable("make reusable-test"),
        },
    )
    refused = _run(repo, "`make lint`\n`make reusable-test`\n", tmp_path / "dollar-ref")

    assert refused.returncode == 2, "a $/ call never carries an @ref"
    assert (
        "REFUSED (reusable_workflow_unverifiable) ci.yml: "
        f"`jobs.shared.uses` calls {with_ref!r}, which is not a local "
        "./.github/workflows/ file the check can inspect"
    ) in refused.stderr


def _called_with(on: str) -> str:
    return (
        "name: Called\n"
        f"on:{on}\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: make reusable-test\n"
    )


def test_called_workflow_must_declare_workflow_call(tmp_path: Path) -> None:
    vectors = [
        ("mapping-without", "\n  push:\n    branches: [main]\n", 2),
        ("string-without", " push\n", 2),
        ("list-without", " [push, pull_request]\n", 2),
        ("mapping-with", "\n  workflow_call:\n  push:\n", 0),
        ("string-with", " workflow_call\n", 0),
        ("list-with", " [push, workflow_call]\n", 0),
    ]
    mismatches = []
    for name, on, rc in vectors:
        repo = _repo_with_change(
            tmp_path / name,
            "pkg/module.py",
            workflows={
                "ci.yml": _calling("./.github/workflows/called.yml", _INLINE_LINT_JOB),
                "called.yml": _called_with(on),
            },
        )
        result = _run(repo, "`make lint`\n`make reusable-test`\n", tmp_path / name)
        expected = (
            "REFUSED (reusable_workflow_unverifiable) ci.yml: "
            "`jobs.shared.uses` calls './.github/workflows/called.yml', "
            "whose `on` does not declare workflow_call"
        )
        refused = expected in result.stderr
        if result.returncode != rc or refused != (rc == 2):
            mismatches.append((name, result.returncode, result.stderr[:300]))

    assert not mismatches, mismatches
