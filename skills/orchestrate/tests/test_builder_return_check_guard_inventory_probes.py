"""Regression probes from the four PR #1273 guard-inventory reviews and the design review.

Each test exercises one prior block or harden finding, or one Python region a
shell file opens (the design review's DC1 probes). The checker under test can
be selected with ``BUILDER_RETURN_CHECK`` so the same corpus judges the old PR
head and a redesigned candidate without a test-only production seam.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path


CHECK = Path(
    os.environ.get(
        "BUILDER_RETURN_CHECK",
        Path(__file__).resolve().parents[1] / "builder_return_check.py",
    )
)
RECEIPTS = "scripts/review_receipts.py"
MERGE_PR = "scripts/merge-pr.sh"
PY_BASE = "def check(path):\n    return None\n"
SH_BASE = "#!/usr/bin/env bash\nset -euo pipefail\n"
RED = "`1 failed in 0.03s` — AssertionError: expected observed RED"
GREEN = "`1 passed in 0.02s`"
UNCOVERED = re.compile(
    r"^refuse_builder_return: guard_without_mutation: (\S+) \((\S+)\) — name it in the "
    r"guarded-condition cell of an observed-RED mutation row, or add "
    r'"MUTATION-EXEMPT: \1 — <reason>"$',
    re.MULTILINE,
)
SUMMARY = re.compile(r"^builder_return_check: guard_refusals .*$", re.MULTILINE)
UNNAMED = re.compile(
    r"^builder_return_check: guard refusal unnamed \((\S+)\): (.*)$", re.MULTILINE
)


def git(tree: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(tree),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def write_files(tree: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        target = tree / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def branch(
    tmp_path: Path, head: dict[str, str], base: dict[str, str] | None = None
) -> Path:
    tree = tmp_path / "worktree"
    tree.mkdir(parents=True)
    git(tree, "init", "-q", "-b", "main")
    write_files(tree, {"keep.txt": "base\n", **(base or {})})
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "base")
    git(tree, "checkout", "-q", "-b", "feature")
    write_files(tree, head)
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "branch")
    return tree


def run_check(tree: Path, evidence: str = "Builder evidence.\n") -> subprocess.CompletedProcess[str]:
    handback = tree.parent / "handback-ROW.md"
    handback.write_text(evidence, encoding="utf-8")
    base = git(tree, "rev-parse", "main").strip()
    return subprocess.run(
        [
            sys.executable,
            str(CHECK),
            str(tree),
            "--base",
            base,
            "--handback",
            str(handback),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )


def table(condition: str) -> str:
    return (
        "| # | mutation | targeted test | guarded condition | verbatim RED | verbatim GREEN |\n"
        "|---|---|---|---|---|---|\n"
        f"| M1 | `a` → `b` | `test_probe` | {condition} | {RED} | {GREEN} |\n"
    )


def uncovered(result: subprocess.CompletedProcess[str]) -> list[tuple[str, str]]:
    return UNCOVERED.findall(result.stderr)


def summaries(result: subprocess.CompletedProcess[str]) -> list[str]:
    return SUMMARY.findall(result.stdout)


def unnamed_sites(result: subprocess.CompletedProcess[str]) -> list[str]:
    return [site for site, _ in UNNAMED.findall(result.stderr)]


def assert_returncode(result: subprocess.CompletedProcess[str], expected: int) -> None:
    assert result.returncode == expected, (
        f"expected checker rc={expected}, got {result.returncode}; "
        f"stdout={result.stdout!r}; stderr={result.stderr!r}"
    )


def test_sol_r1_every_python_site_on_one_line_is_inventoried(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {RECEIPTS: 'def check(path):\n    refuse("first_name"); refuse("second_name")\n'},
        {RECEIPTS: PY_BASE},
    )
    result = run_check(tree, table("`first_name` refuses"))
    assert_returncode(result, 2)
    assert uncovered(result) == [("second_name", f"{RECEIPTS}:2")]


def test_sol_r1_multiline_literal_rename_uses_enclosing_python_site(tmp_path: Path) -> None:
    call = 'def check(path):\n    refuse(\n        "{}: %s" % path\n    )\n'
    tree = branch(
        tmp_path,
        {RECEIPTS: call.format("new_name")},
        {RECEIPTS: call.format("old_name")},
    )
    result = run_check(tree, table("`old_name` refuses"))
    assert_returncode(result, 2)
    assert uncovered(result) == [("new_name", f"{RECEIPTS}:2")]


def test_sol_r1_shell_helpers_are_classified_by_command_position(tmp_path: Path) -> None:
    positive = branch(
        tmp_path / "positive",
        {MERGE_PR: SH_BASE + 'if true; then refuse "then_name: x"; fi\n'},
        {MERGE_PR: SH_BASE},
    )
    result = run_check(positive)
    assert_returncode(result, 2)
    assert uncovered(result) == [("then_name", f"{MERGE_PR}:3")]

    argument = branch(
        tmp_path / "argument",
        {MERGE_PR: SH_BASE + 'echo refuse "not_command_name"\n'},
        {MERGE_PR: SH_BASE},
    )
    result = run_check(argument)
    assert_returncode(result, 0)
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=0 exempt=0 unnamed=0 files=1"
    ]


def test_sol_r1_inline_python_raise_is_a_site(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {RECEIPTS: 'def check(path):\n    if path: raise ReviewRunError("inline_raise_name")\n'},
        {RECEIPTS: PY_BASE},
    )
    result = run_check(tree)
    assert_returncode(result, 2)
    assert uncovered(result) == [("inline_raise_name", f"{RECEIPTS}:2")]


def test_sol_r1_call_shaped_python_strings_are_not_sites_in_any_python_island(
    tmp_path: Path,
) -> None:
    cases = [
        (
            "python_file",
            RECEIPTS,
            PY_BASE,
            'def check(path):\n    note = \'refuse("doc_name: x")\'\n',
        ),
        (
            "shell_heredoc",
            MERGE_PR,
            SH_BASE,
            SH_BASE
            + "python3 - <<'PY'\n"
            + 'note = \'refuse("heredoc_doc_name: x")\'\n'
            + "PY\n",
        ),
    ]
    for case, path, base_text, head_text in cases:
        tree = branch(
            tmp_path / case,
            {path: head_text},
            {path: base_text},
        )
        result = run_check(tree)
        assert_returncode(result, 0)
        assert uncovered(result) == []
        assert summaries(result) == [
            "builder_return_check: guard_refusals named=0 exempt=0 unnamed=0 files=1"
        ]


def test_claude_r1_shell_case_then_and_else_positions_are_sites(tmp_path: Path) -> None:
    cases = [
        ("case", 'case "$m" in\n  a) refuse "case_arm_new_name" ;;\nesac\n', "case_arm_new_name", 4),
        ("then", 'if [ -z "$x" ]; then refuse "then_new_name: empty"; fi\n', "then_new_name", 3),
        ("else", 'if true; then :\nelse die "else_new_name"\nfi\n', "else_new_name", 4),
    ]
    for case, body, name, line in cases:
        tree = branch(
            tmp_path / case,
            {MERGE_PR: SH_BASE + body},
            {MERGE_PR: SH_BASE},
        )
        result = run_check(tree)
        assert_returncode(result, 2)
        assert uncovered(result) == [(name, f"{MERGE_PR}:{line}")]


def test_claude_r1_inline_python_raise_is_a_site(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {RECEIPTS: 'def check(path):\n    if not path: raise ReviewRunError("claude_inline_name")\n'},
        {RECEIPTS: PY_BASE},
    )
    result = run_check(tree)
    assert_returncode(result, 2)
    assert uncovered(result) == [("claude_inline_name", f"{RECEIPTS}:2")]


def test_claude_r1_nameless_raise_site_is_reported_unnamed(tmp_path: Path) -> None:
    source = (
        "def check(path):\n"
        "    raise ReviewRunError(\n"
        "        path,\n"
        "        path,\n"
        "        path,\n"
        "        path,\n"
        "    )\n"
    )
    tree = branch(tmp_path, {RECEIPTS: source}, {RECEIPTS: PY_BASE})
    result = run_check(tree)
    assert_returncode(result, 0)
    assert unnamed_sites(result) == [f"{RECEIPTS}:2"], (
        "structural raise site without a literal was not reported unnamed"
    )
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=0 exempt=0 unnamed=1 files=1"
    ]


def test_sol_r2_every_shell_exit_site_on_one_line_is_inventoried(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {
            MERGE_PR: SH_BASE
            + 'echo "first_exit_name"; exit 2; echo "second_exit_name"; exit 3\n'
        },
        {MERGE_PR: SH_BASE},
    )
    result = run_check(tree, table("`first_exit_name` refuses"))
    assert_returncode(result, 2)
    assert uncovered(result) == [("second_exit_name", f"{MERGE_PR}:3")]

    context_exit = branch(
        tmp_path / "context_exit",
        {MERGE_PR: SH_BASE + 'echo "new_context_exit_name" >&2\nexit 2\n'},
        {MERGE_PR: SH_BASE + 'echo "old_context_exit_name" >&2\nexit 2\n'},
    )
    result = run_check(context_exit)
    assert_returncode(result, 2)
    assert uncovered(result) == [("new_context_exit_name", f"{MERGE_PR}:3")]


def test_sol_r2_multiline_rename_ignores_call_text_inside_literal(tmp_path: Path) -> None:
    call = (
        "def check(path):\n"
        "    refuse(\n"
        "        '{}: fail(\"doc_name\")'\n"
        "    )\n"
    )
    tree = branch(
        tmp_path,
        {RECEIPTS: call.format("new_name")},
        {RECEIPTS: call.format("old_name")},
    )
    result = run_check(tree, table("`old_name` refuses"))
    assert_returncode(result, 2)
    assert uncovered(result) == [("new_name", f"{RECEIPTS}:2")]


def test_sol_r2_shell_if_and_pipeline_commands_are_sites(tmp_path: Path) -> None:
    cases = [
        ("if", 'if refuse "if_condition_name"; then :; fi\n', "if_condition_name"),
        ("pipeline", 'printf x | refuse "pipeline_name"\n', "pipeline_name"),
    ]
    for case, body, name in cases:
        tree = branch(
            tmp_path / case,
            {MERGE_PR: SH_BASE + body},
            {MERGE_PR: SH_BASE},
        )
        result = run_check(tree)
        assert_returncode(result, 2)
        assert uncovered(result) == [(name, f"{MERGE_PR}:3")]


def test_sol_r2_shell_comments_do_not_create_sites(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {MERGE_PR: SH_BASE + ': # then refuse "comment_name"\n'},
        {MERGE_PR: SH_BASE},
    )
    result = run_check(tree)
    assert_returncode(result, 0)
    assert uncovered(result) == []
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=0 exempt=0 unnamed=0 files=1"
    ]


def test_claude_r2_one_line_case_arms_are_sites(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {
            MERGE_PR: SH_BASE
            + 'case "$cwd" in -*) refuse "launch_seat_cwd_new" ;; esac\n'
            + 'case "$harness" in claude|omp) ;; *) refuse "launch_seat_harness_new" ;; esac\n'
        },
        {MERGE_PR: SH_BASE},
    )
    result = run_check(tree)
    assert_returncode(result, 2)
    assert uncovered(result) == [
        ("launch_seat_cwd_new", f"{MERGE_PR}:3"),
        ("launch_seat_harness_new", f"{MERGE_PR}:4"),
    ]


def test_dc1_a_py_parameter_expansion_command_opens_a_python_region(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {
            MERGE_PR: SH_BASE
            + '"$PY_CMD" - "$REQUEST" >"$TMPD/plan" <<\'PYEOF\'\n'
            + 'refuse("var_cmd_name: %s" % path)\n'
            + "PYEOF\n"
        },
        {MERGE_PR: SH_BASE},
    )
    result = run_check(tree)
    assert_returncode(result, 2)
    assert uncovered(result) == [("var_cmd_name", f"{MERGE_PR}:4")]


def test_dc1_an_absolute_interpreter_path_opens_a_python_region(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {MERGE_PR: SH_BASE + '/usr/bin/python3 - <<PY\nrefuse("abs_path_name")\nPY\n'},
        {MERGE_PR: SH_BASE},
    )
    result = run_check(tree)
    assert_returncode(result, 2)
    assert uncovered(result) == [("abs_path_name", f"{MERGE_PR}:4")]


def test_dc1_an_env_prefixed_interpreter_opens_a_python_region(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {
            MERGE_PR: SH_BASE
            + 'env -u PYTHONHOME PYTHONPATH="$lib" python3 - <<PY\nrefuse("env_cmd_name")\nPY\n'
        },
        {MERGE_PR: SH_BASE},
    )
    result = run_check(tree)
    assert_returncode(result, 2)
    assert uncovered(result) == [("env_cmd_name", f"{MERGE_PR}:4")]


def test_dc1_a_c_flag_operand_is_a_python_region(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {
            MERGE_PR: SH_BASE
            + "python3 -I -c '\nimport sys\nrefuse(\"c_flag_name\")\n' \"$x\"\n"
        },
        {MERGE_PR: SH_BASE},
    )
    result = run_check(tree)
    assert_returncode(result, 2)
    assert uncovered(result) == [("c_flag_name", f"{MERGE_PR}:5")]


def test_dc1_a_tab_stripped_heredoc_body_is_tokenized_after_the_strip(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {
            MERGE_PR: SH_BASE
            + "python3 - <<-PY\n\t\tx = 1\n\trefuse(\"tab_strip_name\")\n\tPY\n"
        },
        {MERGE_PR: SH_BASE},
    )
    result = run_check(tree)
    assert_returncode(result, 2)
    assert uncovered(result) == [("tab_strip_name", f"{MERGE_PR}:5")]


def test_dc1_an_unclassified_heredoc_holding_a_refusal_shaped_call_refuses(
    tmp_path: Path,
) -> None:
    tree = branch(
        tmp_path / "refusal",
        {MERGE_PR: SH_BASE + "cat <<'EOF'\nrefuse(\"unclassified_name\")\nEOF\n"},
        {MERGE_PR: SH_BASE},
    )
    result = run_check(tree)
    assert_returncode(result, 2)
    assert (
        "refuse_builder_return: git_state_unreadable (guard diff: "
        f"{MERGE_PR}:4: unclassified heredoc holds a refusal-shaped call)"
    ) in result.stderr.splitlines()
    assert uncovered(result) == []

    prose = branch(
        tmp_path / "prose",
        {MERGE_PR: SH_BASE + "cat <<'EOF'\nUsage: merge-pr.sh <pr> [--fail-fast]\nEOF\n"},
        {MERGE_PR: SH_BASE},
    )
    result = run_check(prose)
    assert_returncode(result, 0)
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=0 exempt=0 unnamed=0 files=1"
    ]
