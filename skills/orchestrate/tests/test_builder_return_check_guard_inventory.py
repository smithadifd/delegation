"""The builder return check's guard refusal inventory.

Every refusal name a branch adds to a guard code file must be named, as an
exact token, in the guarded-condition cell of an observed-RED mutation row, or
be carried by a `MUTATION-EXEMPT: <name> — <reason>` line. A refusal site the
checker sees but cannot name is printed, never refused.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(
    os.environ.get(
        "BUILDER_RETURN_CHECK",
        Path(__file__).resolve().parents[1] / "builder_return_check.py",
    )
)
RECEIPTS = "scripts/review_receipts.py"
MERGE_PR = "scripts/merge-pr.sh"
LIB_SH = "launchd-kit/lib.sh"
NON_GUARD = "skills/_lib/sot_rows.py"
LANE_LAUNCH = "scripts/lane-launch.sh"
PY_BASE = "def check(path):\n    return None\n"
SH_BASE = "#!/usr/bin/env bash\nset -euo pipefail\n"
# Python inside a shell heredoc is tokenized like a Python file (its body starts at line 4).
HEREDOC = SH_BASE + "python3 - <<'PY'\n"
HEREDOC_END = "PY\n"
RED = "`1 failed in 0.03s` — AssertionError: expected observed RED"
GREEN = "`1 passed in 0.02s`"
UNCOVERED = re.compile(
    r"^refuse_builder_return: guard_without_mutation: (\S+) \((\S+)\) — name it in the "
    r"guarded-condition cell of an observed-RED mutation row, or add "
    r'"MUTATION-EXEMPT: \1 — <reason>"$',
    re.MULTILINE,
)
SUMMARY = re.compile(r"^builder_return_check: guard_refusals .*$", re.MULTILINE)
UNNAMED = re.compile(r"^builder_return_check: guard refusal unnamed \((\S+)\): (.*)$", re.MULTILINE)


def git(tree: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git", "-C", str(tree), "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
            "-c", "core.hooksPath=/dev/null", *args,
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _write(tree: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        path = tree / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def branch(
    tmp_path: Path,
    head: dict[str, str],
    base: dict[str, str] | None = None,
    *,
    delete: tuple[str, ...] = (),
) -> Path:
    """A repository whose `main` holds `base` and whose `feature` branch adds `head`."""
    tree = tmp_path / "worktree"
    tree.mkdir(parents=True)
    git(tree, "init", "-q", "-b", "main")
    _write(tree, {"keep.txt": "base\n", **(base or {})})
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "base")
    git(tree, "checkout", "-q", "-b", "feature")
    _write(tree, head)
    for relative in delete:
        (tree / relative).unlink()
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "branch")
    return tree


def run_check(
    tree: Path,
    text: str = "Builder evidence.\n",
    *,
    check: Path | None = None,
    extra: tuple[str, ...] = (),
    env: dict[str, str] | None = None,
    handback: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    if handback is None:
        handback = tree.parent / "handback-ROW.md"
    handback.write_text(text, encoding="utf-8")
    base = git(tree, "rev-parse", "main").strip()
    return subprocess.run(
        [
            sys.executable, str(check or CHECK), str(tree),
            "--base", base, "--handback", str(handback), *extra,
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


def uncovered(result: subprocess.CompletedProcess[str]) -> list[tuple[str, str]]:
    return UNCOVERED.findall(result.stderr)


def summaries(result: subprocess.CompletedProcess[str]) -> list[str]:
    return SUMMARY.findall(result.stdout)


def table(condition: str, red: str = RED) -> str:
    return (
        "| # | mutation | targeted test | guarded condition | verbatim RED | verbatim GREEN |\n"
        "|---|---|---|---|---|---|\n"
        f"| M1 | `a` → `b` | `test_x` | {condition} | {red} | {GREEN} |\n"
    )


def py_refusal(line: str) -> dict[str, str]:
    return {RECEIPTS: f"def check(path):\n{line}\n"}


# --- T1: the ticket's proof ------------------------------------------------


@pytest.mark.parametrize("near_miss", ["`x_missing_other`", "`pre_x_missing`", "x_missing2"])
def test_t1_a_near_miss_token_does_not_name_the_refusal(tmp_path: Path, near_miss: str) -> None:
    """guard_without_mutation: a condition cell naming only a longer token leaves the name uncovered."""
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    result = run_check(tree, table(f"{near_miss} refuses an absent receipt"))
    assert result.returncode == 2, result.stderr
    assert uncovered(result) == [("x_missing", f"{RECEIPTS}:2")]


def test_t1_the_exact_token_in_the_condition_cell_passes(tmp_path: Path) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    result = run_check(tree, table("`x_missing`: an absent receipt refuses"))
    assert (result.returncode, uncovered(result)) == (0, []), result.stderr
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=1 exempt=0 unnamed=0 files=1"
    ]


# --- T2: extraction, one case per site shape -------------------------------

EXTRACTION = [
    ("percent_format", RECEIPTS, PY_BASE,
     'def check(path):\n    refuse("receipt_rubric_unknown: %s rubric" % path)\n',
     "receipt_rubric_unknown"),
    ("fstring_first", RECEIPTS, PY_BASE,
     'def check(path):\n    refuse(f"review_run_scratch_in_worktree: {path}")\n',
     "review_run_scratch_in_worktree"),
    ("second_literal", RECEIPTS, PY_BASE,
     'def check(path):\n    unrelated_refuse("a", "receipt_not_approved: %s" % path)\n',
     "receipt_not_approved"),
    ("roots_helper", RECEIPTS, PY_BASE,
     'def check(path):\n    _refuse_in_roots(path, (), "receipt_store_in_temp_root", "temp root")\n',
     "receipt_store_in_temp_root"),
    ("multi_line_call", RECEIPTS, PY_BASE,
     'def check(path):\n    refuse(\n        "multi_line_refusal: %s" % path\n    )\n',
     "multi_line_refusal"),
    ("die_call", RECEIPTS, PY_BASE,
     'def check(path):\n    die("op_item_missing: %s" % path)\n',
     "op_item_missing"),
    ("fail_call", RECEIPTS, PY_BASE,
     'def check(path):\n    fail("schema_version_unknown")\n',
     "schema_version_unknown"),
    ("raise", RECEIPTS, PY_BASE,
     'def check(path):\n    raise ReviewRunError("review_run_git_failed")\n',
     "review_run_git_failed"),
    ("channel_prefix_write", RECEIPTS, PY_BASE,
     'def check(path):\n    sys.stderr.write(f"refuse_builder_spawn: spawn_target_missing: {path}\\n")\n',
     "spawn_target_missing"),
    ("shell_refuse", MERGE_PR, SH_BASE,
     SH_BASE + 'refuse "pr_url_invalid: $url"\n',
     "pr_url_invalid"),
    ("shell_or_refuse", MERGE_PR, SH_BASE,
     SH_BASE + '[ -z "$m" ] || refuse "mandate_mode_invalid"\n',
     "mandate_mode_invalid"),
    ("shell_helper_word", MERGE_PR, SH_BASE,
     SH_BASE + 'retire_refuse_with_close "retire_gate_timeout" "$cmd"\n',
     "retire_gate_timeout"),
    ("shell_die", MERGE_PR, SH_BASE,
     SH_BASE + 'die "post_fix_head_moved: $head"\n',
     "post_fix_head_moved"),
    ("echo_exit_same_line", MERGE_PR, SH_BASE,
     SH_BASE + 'echo "roll_dispatch_bad_row: --row must name a row" >&2; exit 2\n',
     "roll_dispatch_bad_row"),
    ("printf_then_prose_then_exit", MERGE_PR, SH_BASE,
     SH_BASE + "printf '%s\\n' \"watch_scratch_mismatch\" >&2\n"
     "printf 'the scratch differs\\n' >&2\nexit 2\n",
     "watch_scratch_mismatch"),
    ("raise_after_colon", RECEIPTS, PY_BASE,
     'def check(path):\n    if path: raise ReviewRunError("inline_raise_name")\n',
     "inline_raise_name"),
    ("raise_after_semicolon", RECEIPTS, PY_BASE,
     'def check(path):\n    x = 1; raise ReviewRunError("semi_raise_name")\n',
     "semi_raise_name"),
    ("shell_then", MERGE_PR, SH_BASE,
     SH_BASE + 'if [ -z "$x" ]; then refuse "then_name: $x"; fi\n',
     "then_name"),
    ("shell_else", MERGE_PR, SH_BASE,
     SH_BASE + 'if true; then :\nelse die "else_name"\nfi\n',
     "else_name"),
    ("shell_do", MERGE_PR, SH_BASE,
     SH_BASE + 'for f in *; do fail "do_name: $f"; done\n',
     "do_name"),
    ("shell_elif", MERGE_PR, SH_BASE,
     SH_BASE + 'if false; then :\nelif refuse "elif_name"; then :\nfi\n',
     "elif_name"),
    ("shell_case_arm", MERGE_PR, SH_BASE,
     SH_BASE + 'case "$m" in\n  a) refuse "case_arm_name" ;;\nesac\n',
     "case_arm_name"),
    ("shell_case_arm_alternation", MERGE_PR, SH_BASE,
     SH_BASE + 'case "$m" in\n  -r|--row) die "case_alt_name" ;;\nesac\n',
     "case_alt_name"),
    # Python files are read with tokenize: ARGS run to the balanced paren, with no line window.
    ("python_args_past_three_lines", RECEIPTS, PY_BASE,
     'def check(path):\n    refuse(\n        path,\n        path,\n        path,\n'
     '        "late_window_name"\n    )\n',
     "late_window_name"),
    ("python_literal_in_another_hunk_of_an_added_call", RECEIPTS,
     'def check(path):\n    x = (\n        path,\n        "old_lit"\n    )\n',
     'def check(path):\n    refuse(\n        path,\n        "new_lit_name"\n    )\n',
     "new_lit_name"),
    ("python_dotted_raise", RECEIPTS, PY_BASE,
     'def check(path):\n    raise errors.ReviewRunError("dotted_raise_name")\n',
     "dotted_raise_name"),
    ("python_print_channel", RECEIPTS, PY_BASE,
     'def check(path):\n    print("refused: print_channel_name", file=sys.stderr)\n',
     "print_channel_name"),
    ("python_stdout_channel", RECEIPTS, PY_BASE,
     'def check(path):\n    sys.stdout.write("refused: stdout_channel_name: %s\\n" % path)\n',
     "stdout_channel_name"),
    # Shell S4: a helper in the command-word slot of any parsed simple command.
    ("shell_if_condition", MERGE_PR, SH_BASE,
     SH_BASE + 'if refuse "if_name"; then :; fi\n',
     "if_name"),
    ("shell_pipe_direct", MERGE_PR, SH_BASE,
     SH_BASE + 'printf x |refuse "pipe_name"\n',
     "pipe_name"),
    ("shell_and_direct", MERGE_PR, SH_BASE,
     SH_BASE + 'true&&refuse "and_name"\n',
     "and_name"),
    ("shell_semicolon_direct", MERGE_PR, SH_BASE,
     SH_BASE + ':;refuse "semi_name"\n',
     "semi_name"),
    ("shell_subshell_direct", MERGE_PR, SH_BASE,
     SH_BASE + '(refuse "subshell_name")\n',
     "subshell_name"),
    ("shell_case_arm_direct", MERGE_PR, SH_BASE,
     SH_BASE + 'case "$m" in a)refuse "in_arm_name" ;; esac\n',
     "in_arm_name"),
    ("shell_case_arm_after_double_semicolon", MERGE_PR, SH_BASE,
     SH_BASE + 'case "$m" in a) : ;; b) die "next_arm_name" ;; esac\n',
     "next_arm_name"),
    ("shell_backtick", MERGE_PR, SH_BASE,
     SH_BASE + 'x=`refuse "tick_name"`\n',
     "tick_name"),
    ("shell_brace_group", MERGE_PR, SH_BASE,
     SH_BASE + '{ die "brace_name"; }\n',
     "brace_name"),
    ("shell_substitution_inside_the_literal", MERGE_PR, SH_BASE,
     SH_BASE + 'refuse "subst_literal_name: $(basename "$x") is \'$y\'"\n',
     "subst_literal_name"),
    ("shell_hash_inside_a_word", MERGE_PR, SH_BASE,
     SH_BASE + 'x=a#b; refuse "after_hash_name"\n',
     "after_hash_name"),
    # Python inside a shell heredoc: tokenized like a Python file, its balanced call the site.
    ("heredoc_refuse_call", MERGE_PR, SH_BASE,
     HEREDOC + 'refuse("heredoc_refuse_name: %s" % path)\n' + HEREDOC_END,
     "heredoc_refuse_name"),
    ("heredoc_die_call", MERGE_PR, SH_BASE,
     HEREDOC + 'die("heredoc_die_name")\n' + HEREDOC_END,
     "heredoc_die_name"),
    ("heredoc_raise_after_colon", MERGE_PR, SH_BASE,
     HEREDOC + 'if path: raise ReviewRunError("heredoc_colon_name")\n' + HEREDOC_END,
     "heredoc_colon_name"),
    ("heredoc_raise_after_semicolon", MERGE_PR, SH_BASE,
     HEREDOC + 'x = 1; raise ReviewRunError("heredoc_semi_name")\n' + HEREDOC_END,
     "heredoc_semi_name"),
    ("heredoc_args_past_three_lines", MERGE_PR, SH_BASE,
     HEREDOC + 'def check(path):\n    refuse(\n        path,\n        path,\n        path,\n'
     '        "late_window_name"\n    )\n' + HEREDOC_END,
     "late_window_name"),
    ("heredoc_literal_in_another_hunk_of_an_added_call", MERGE_PR,
     HEREDOC + 'def check(path):\n    x = (\n        path,\n        "old_lit"\n    )\n' + HEREDOC_END,
     HEREDOC + 'def check(path):\n    refuse(\n        path,\n        "new_lit_name"\n    )\n' + HEREDOC_END,
     "new_lit_name"),
    ("heredoc_inside_a_command_substitution", MERGE_PR, SH_BASE,
     SH_BASE + 'x="$(python3 - <<\'PY\'\nrefuse("subst_heredoc_name")\nPY\n)"\n',
     "subst_heredoc_name"),
    # S5 pairs over the HEAD blob: an echo and its exit in different hunks of one list.
    ("echo_in_another_hunk", MERGE_PR, SH_BASE + "keep_this_line\n",
     SH_BASE + 'echo "other_hunk_name: x" >&2\nkeep_this_line\nexit 2\n',
     "other_hunk_name"),
    ("return_one_after_echo", MERGE_PR, SH_BASE,
     SH_BASE + 'f() {\n  echo "return_one_name: x" >&2\n  return 1\n}\n',
     "return_one_name"),
    # The 8-line reach counts logical lines: four continued commands are four lines, not eight.
    ("echo_within_eight_logical_lines", MERGE_PR, SH_BASE,
     SH_BASE + 'echo "far_cont_name: x" >&2\n' + ": \\\n  x\n" * 4 + "exit 2\n",
     "far_cont_name"),
    # LOCAL: the file stem is stripped in its hyphen or its underscore spelling.
    ("local_stem_hyphen_spelling", LANE_LAUNCH, SH_BASE,
     SH_BASE + 'echo "lane-launch: brand_new_refusal (detail)" >&2; exit 2\n',
     "brand_new_refusal"),
    ("local_stem_underscore_spelling", LANE_LAUNCH, SH_BASE,
     SH_BASE + 'echo "lane_launch: under_stem_refusal (detail)" >&2; exit 2\n',
     "under_stem_refusal"),
    ("local_stem_hyphen_spelling_helper", MERGE_PR, SH_BASE,
     SH_BASE + 'refuse "merge-pr: merge_stem_refusal: detail"\n',
     "merge_stem_refusal"),
    # LOCAL: `async def` and shell `function NAME` (with or without `()`) are definitions.
    ("local_python_async_def", RECEIPTS, PY_BASE,
     'async def lk_async_guard():\n    refuse("lk_async_guard: async_new_name")\n',
     "async_new_name"),
    ("local_heredoc_async_def", MERGE_PR, SH_BASE,
     HEREDOC + 'async def hd_async_guard():\n    refuse("hd_async_guard: hd_async_name")\n'
     + HEREDOC_END,
     "hd_async_name"),
    ("local_shell_function_keyword", MERGE_PR, SH_BASE,
     SH_BASE + 'function kw_guard_fn {\n  echo "kw_guard_fn: kw_new_name" >&2; exit 2\n}\n',
     "kw_new_name"),
    ("local_shell_function_keyword_with_parens", MERGE_PR, SH_BASE,
     SH_BASE + 'function kw_paren_fn() {\n  echo "kw_paren_fn: kwp_new_name" >&2; exit 2\n}\n',
     "kwp_new_name"),
    # One word: adjacent quoted and unquoted fragments are one static value.
    ("shell_adjacent_quoted_fragments", MERGE_PR, SH_BASE,
     SH_BASE + 'refuse "shell_"\'concat_name\'\n',
     "shell_concat_name"),
    ("shell_unquoted_then_quoted_fragment", MERGE_PR, SH_BASE,
     SH_BASE + 'refuse shell_"mixed_name": detail\n',
     "shell_mixed_name"),
    ("echo_adjacent_quoted_fragments", MERGE_PR, SH_BASE,
     SH_BASE + 'echo "echo_"\'joined_name: x\' >&2; exit 2\n',
     "echo_joined_name"),
    # Python implicit concatenation is one literal; separate arguments stay apart.
    ("python_implicit_concatenation", RECEIPTS, PY_BASE,
     'def check(path):\n    refuse("new_" "name_x")\n',
     "new_name_x"),
    ("python_implicit_concatenation_across_lines", RECEIPTS, PY_BASE,
     'def check(path):\n    refuse(\n        "split_"\n        "across_name: x"\n    )\n',
     "split_across_name"),
    ("python_channel_concatenation", RECEIPTS, PY_BASE,
     'def check(path):\n    print("refused: " "chan_concat_name")\n',
     "chan_concat_name"),
    ("python_separate_arguments_stay_apart", RECEIPTS, PY_BASE,
     'def check(path):\n    refuse("new_", "name_z")\n',
     "name_z"),
    # A static -c operand: its adjacent fragments are joined before tokenizing.
    ("c_operand_adjacent_fragments", MERGE_PR, SH_BASE,
     SH_BASE + 'python3 -c \'refuse("c_concat_name")\'""\n',
     "c_concat_name"),
    ("c_operand_split_across_quotes", MERGE_PR, SH_BASE,
     SH_BASE + 'python3 -c \'refuse("c_split_\'"name_y\\")"\n',
     "c_split_name_y"),
]


@pytest.mark.parametrize(
    "path,base_text,head_text,name", [case[1:] for case in EXTRACTION],
    ids=[case[0] for case in EXTRACTION],
)
def test_t2_each_site_shape_yields_exactly_its_name(
    tmp_path: Path, path: str, base_text: str, head_text: str, name: str
) -> None:
    """guard_without_mutation names exactly the refusal each S1-S5 shape carries."""
    tree = branch(tmp_path, {path: head_text}, {path: base_text})
    result = run_check(tree)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert [found for found, _ in uncovered(result)] == [name], result.stderr
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=1 exempt=0 unnamed=0 files=1"
    ]


# --- T3: sites the checker sees but cannot name -------------------------------

UNNAMED_CASES = [
    ("args_close_before_a_literal", RECEIPTS, PY_BASE,
     'def check(path):\n    refuse(missing)\n    x = "other_name"\n', 2),
    ("placeholder_first", RECEIPTS, PY_BASE,
     'def check(path):\n    refuse(f"{missing}: no result_path")\n', 2),
    ("placeholder_then_sub_reason", RECEIPTS, PY_BASE,
     'def check(path):\n    refuse(f"{unresolved}: compare_files_capped: detail")\n', 2),
    ("prose_raise", RECEIPTS, PY_BASE,
     'def check(path):\n    raise GitStateUnreadable("malformed git diff output")\n', 2),
    ("channel_prefix_then_placeholder", RECEIPTS, PY_BASE,
     'def check(path):\n    sys.stderr.write(f"refuse_orchestrator_git: {path}\\n")\n', 2),
    ("shell_parameter_default", MERGE_PR, SH_BASE,
     SH_BASE + 'refuse "${reason:-evaluator_failed}"\n', 3),
    ("hyphenated_echo", MERGE_PR, SH_BASE,
     SH_BASE + 'echo "lane-launch: --scratch needs a value" >&2; exit 2\n', 3),
    ("local_function_prefix", LIB_SH, SH_BASE,
     SH_BASE + "lk_slot_guard() {\n  echo \"lk_slot_guard: refusing to run unguarded\" >&2; exit 2\n}\n", 4),
    ("raise_open_past_the_window_without_a_literal", MERGE_PR, SH_BASE,
     HEREDOC + 'def check(path):\n    raise ReviewRunError(\n        path,\n        path,\n'
     '        path,\n        path,\n    )\n' + HEREDOC_END, 5),
    ("two_unnamed_sites_on_one_line", RECEIPTS, PY_BASE,
     'def check(path):\n    refuse(missing); refuse(other)\n', 2),
    ("python_non_literal_line_inside_an_existing_call", RECEIPTS,
     'def check(path):\n    refuse(\n        path,\n    )\n',
     'def check(path):\n    refuse(\n        other_path,\n    )\n', 2),
    ("heredoc_args_close_before_a_literal", MERGE_PR, SH_BASE,
     HEREDOC + 'refuse(missing)\nx = "other_name"\n' + HEREDOC_END, 4),
    ("raise_without_a_literal", RECEIPTS, PY_BASE,
     'def check(path):\n    raise SystemExit(1)\n    x = "late_name"\n', 2),
    ("python_raise_without_a_literal_across_lines", RECEIPTS, PY_BASE,
     'def check(path):\n    raise ReviewRunError(\n        path,\n        path,\n'
     '        path,\n        path,\n    )\n', 2),
    ("heredoc_non_literal_line_inside_an_existing_call", MERGE_PR,
     HEREDOC + 'def check(path):\n    refuse(\n        path,\n    )\n' + HEREDOC_END,
     HEREDOC + 'def check(path):\n    refuse(\n        other_path,\n    )\n' + HEREDOC_END, 5),
    ("message_in_a_function_body", MERGE_PR, SH_BASE,
     SH_BASE + 'die() { echo "$*" >&2; exit 1; }\n', 3),
    # A word with an expansion before the name is unnamed, quoted or not.
    ("shell_quoted_expansion_before_the_name", MERGE_PR, SH_BASE,
     SH_BASE + 'refuse "$pfx"\'late_name\'\n', 3),
    ("shell_unquoted_expansion_before_the_name", MERGE_PR, SH_BASE,
     SH_BASE + 'refuse $pfx"late_two_name"\n', 3),
    ("shell_expansion_right_after_the_name", MERGE_PR, SH_BASE,
     SH_BASE + 'refuse "glued_name"$sfx\n', 3),
    # Control: a hyphenated prefix that is not the file stem is not stripped.
    ("local_non_stem_hyphen_prefix", LANE_LAUNCH, SH_BASE,
     SH_BASE + 'echo "other-tool: brand_new_refusal (detail)" >&2; exit 2\n', 3),
]


@pytest.mark.parametrize(
    "path,base_text,head_text,line", [case[1:] for case in UNNAMED_CASES],
    ids=[case[0] for case in UNNAMED_CASES],
)
def test_t3_an_unnamed_site_is_printed_and_counted_never_refused(
    tmp_path: Path, path: str, base_text: str, head_text: str, line: int
) -> None:
    tree = branch(tmp_path, {path: head_text}, {path: base_text})
    result = run_check(tree)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert uncovered(result) == []
    assert [site for site, _ in UNNAMED.findall(result.stderr)] == [f"{path}:{line}"]
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=0 exempt=0 unnamed=1 files=1"
    ]


# --- T4: lines that are not refusal sites -------------------------------------

NOT_A_SITE = [
    ("bare_return_one", MERGE_PR, SH_BASE, SH_BASE + '[ -f "$x" ] || return 1\n'),
    ("exit_without_a_message", MERGE_PR, SH_BASE, SH_BASE + "exit 2\n"),
    ("shell_helper_definition", MERGE_PR, SH_BASE, SH_BASE + "refuse() {\n  :\n}\n"),
    ("python_helper_definition", RECEIPTS, PY_BASE,
     'def check(path):\n    return None\n\n\ndef refuse(reason):\n    return reason\n'),
    ("comment", RECEIPTS, PY_BASE,
     'def check(path):\n    # refuse("c_name") would go here\n    return None\n'),
    ("echo_in_another_list", MERGE_PR, SH_BASE,
     SH_BASE + 'if [ -n "$a" ]; then echo "other_list_name: x" >&2; fi\nexit 2\n'),
    ("echo_nine_lines_above", MERGE_PR, SH_BASE,
     SH_BASE + 'echo "far_away_name: x" >&2\n' + ":\n" * 8 + "exit 2\n"),
    ("raise_after_a_colon_inside_a_string", RECEIPTS, PY_BASE,
     'def check(path):\n    note = "see: raise ReviewRunError(\'quoted_raise_name\')"\n'),
    ("shell_keyword_inside_quotes", MERGE_PR, SH_BASE,
     SH_BASE + 'echo "if x; then refuse \'quoted_then_name\'"\n'),
    ("added_literal_after_a_closed_context_call", RECEIPTS,
     'def check(path):\n    refuse(path)\n    note = "old_note_name"\n',
     'def check(path):\n    refuse(path)\n    note = "new_note_name"\n'),
    ("call_shaped_text_in_a_string", RECEIPTS, PY_BASE,
     'def check(path):\n    note = \'refuse("in_string_name")\'\n'),
    ("call_shaped_text_in_a_docstring", RECEIPTS, PY_BASE,
     'def check(path):\n    """Explain.\n\n    refuse("docstring_name") runs when the path is absent.\n    """\n'),
    ("call_in_a_trailing_comment", RECEIPTS, PY_BASE,
     'def check(path):\n    return None  # refuse("comment_tail_name")\n'),
    ("shell_text_in_a_python_docstring", RECEIPTS, PY_BASE,
     'def check(path):\n    """Run it as:\n\n    echo "doc_shell_name" >&2; exit 2\n    """\n'),
    ("python_shebang_string", "scripts/wait-lane", "#!/usr/bin/env python3\n",
     "#!/usr/bin/env python3\nnote = 'refuse(\"shebang_string_name\")'\n"),
    ("attribute_call", RECEIPTS, PY_BASE,
     'def check(path):\n    self.refuse("dot_call_name")\n'),
    ("class_named_like_a_helper", RECEIPTS, PY_BASE,
     'class refuse_marker(Exception):\n    pass\n'),
    ("shell_comment", MERGE_PR, SH_BASE,
     SH_BASE + ': # refuse "commented_name"\n'),
    ("shell_exit_inside_quotes", MERGE_PR, SH_BASE,
     SH_BASE + 'echo "will exit 2 later"\n'),
    ("shell_echo_after_the_exit", MERGE_PR, SH_BASE,
     SH_BASE + '[ -n "$a" ] || exit 2; echo "after_exit_name"\n'),
    ("shell_function_keyword_is_a_definition", MERGE_PR, SH_BASE,
     SH_BASE + "function refuse 'kw_def_name'\n"),
    ("shell_function_keyword_with_a_body", MERGE_PR, SH_BASE,
     SH_BASE + 'function refuse { echo "kw_body_name" >&2; }\n'),
    ("shell_comment_holding_a_separator", MERGE_PR, SH_BASE,
     SH_BASE + ': # done; refuse "comment_sep_name"\n'),
    ("usage_prose_in_a_heredoc", MERGE_PR, SH_BASE,
     SH_BASE + "cat <<EOF\nExit codes:\n  2   refused (any launch_seat_* refusal token)\nEOF\n"),
    ("print_without_a_channel_prefix", RECEIPTS, PY_BASE,
     'def check(path):\n    print("plain_print_name: x")\n'),
    ("heredoc_raise_after_a_colon_inside_a_string", MERGE_PR, SH_BASE,
     HEREDOC + 'note = "see: raise ReviewRunError(\'heredoc_quoted_name\')"\n' + HEREDOC_END),
    ("heredoc_added_literal_after_a_closed_context_call", MERGE_PR,
     HEREDOC + 'refuse(path)\nnote = "old_note_name"\n' + HEREDOC_END,
     HEREDOC + 'refuse(path)\nnote = "new_note_name"\n' + HEREDOC_END),
    # S4 is the command word only: a helper word as an argument is not a site.
    ("helper_after_command_substitution", MERGE_PR, SH_BASE,
     SH_BASE + '$(pick) refuse "subst_name"\n'),
    ("helper_word_as_an_argument", MERGE_PR, SH_BASE,
     SH_BASE + 'printf "%s\\n" refuse "arg_name"\n'),
    ("helper_text_in_a_heredoc_body", MERGE_PR, SH_BASE,
     SH_BASE + 'cat <<EOF\nrefuse "body_name"\nEOF\n'),
    ("helper_text_in_a_case_pattern", MERGE_PR, SH_BASE,
     SH_BASE + 'case "$m" in refuse) : ;; esac\n'),
    ("c_operand_with_an_expansion_is_not_joined", MERGE_PR, SH_BASE,
     SH_BASE + 'python3 -c \'refuse("dyn_c_name")\'"$x"\n'),
    ("python_script_operand_is_not_a_region", MERGE_PR, SH_BASE,
     SH_BASE + 'python3 "$here/tool.py" <<\'EOF\'\nit\'s data, not code\nEOF\n'),
]


@pytest.mark.parametrize(
    "path,base_text,head_text", [case[1:] for case in NOT_A_SITE],
    ids=[case[0] for case in NOT_A_SITE],
)
def test_t4_a_line_that_is_not_a_site_counts_nothing(
    tmp_path: Path, path: str, base_text: str, head_text: str
) -> None:
    tree = branch(tmp_path, {path: head_text}, {path: base_text})
    result = run_check(tree)
    assert (result.returncode, uncovered(result)) == (0, []), result.stderr
    assert UNNAMED.findall(result.stderr) == []
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=0 exempt=0 unnamed=0 files=1"
    ]


# --- T5: new versus moved -----------------------------------------------------


def test_t5_a_refusal_moved_from_another_file_is_not_new(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {NON_GUARD: PY_BASE, **py_refusal('    refuse("moved_name: %s" % path)')},
        {NON_GUARD: 'def check(path):\n    refuse("moved_name: %s" % path)\n', RECEIPTS: PY_BASE},
    )
    result = run_check(tree)
    assert (result.returncode, uncovered(result)) == (0, []), result.stderr
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=0 exempt=0 unnamed=0 files=1"
    ]


def test_t5_a_second_site_of_a_base_name_is_not_new(tmp_path: Path) -> None:
    base = 'def check(path):\n    refuse("base_name: one")\n'
    tree = branch(tmp_path, {RECEIPTS: base + '    refuse("base_name: two")\n'}, {RECEIPTS: base})
    result = run_check(tree)
    assert (result.returncode, uncovered(result)) == (0, []), result.stderr
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=0 exempt=0 unnamed=0 files=1"
    ]


def test_t5_a_renamed_refusal_is_new_and_the_old_name_does_not_cover_it(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        py_refusal('    refuse("x_absent: %s" % path)'),
        {RECEIPTS: 'def check(path):\n    refuse("x_missing: %s" % path)\n'},
    )
    result = run_check(tree, table("`x_missing` refuses"))
    assert result.returncode == 2, result.stderr
    assert uncovered(result) == [("x_absent", f"{RECEIPTS}:2")]


def test_t5_a_renamed_literal_inside_a_context_opener_is_new(tmp_path: Path) -> None:
    """guard_without_mutation: only the literal line of a multi-line refuse( changed."""
    call = 'def check(path):\n    refuse(\n        "{}: %s" % path\n    )\n'
    tree = branch(tmp_path, {RECEIPTS: call.format("new_name")}, {RECEIPTS: call.format("old_name")})
    result = run_check(tree, table("`old_name` refuses"))
    assert result.returncode == 2, result.stderr
    assert uncovered(result) == [("new_name", f"{RECEIPTS}:2")]
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=1 exempt=0 unnamed=0 files=1"
    ]


def test_t5_a_renamed_literal_inside_a_heredoc_context_opener_is_new(tmp_path: Path) -> None:
    """guard_without_mutation: only the literal line of a heredoc `refuse(` call changed."""
    call = HEREDOC + 'refuse(\n    "{}: %s" % path\n)\n' + HEREDOC_END
    tree = branch(tmp_path, {MERGE_PR: call.format("new_name")}, {MERGE_PR: call.format("old_name")})
    result = run_check(tree, table("`old_name` refuses"))
    assert result.returncode == 2, result.stderr
    assert uncovered(result) == [("new_name", f"{MERGE_PR}:4")]


def test_t5_an_unchanged_name_retouched_inside_a_context_opener_is_not_new(tmp_path: Path) -> None:
    call = 'def check(path):\n    refuse(\n        "kept_name: %s" % {}\n    )\n'
    tree = branch(tmp_path, {RECEIPTS: call.format("other")}, {RECEIPTS: call.format("path")})
    result = run_check(tree)
    assert (result.returncode, uncovered(result)) == (0, []), result.stderr
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=0 exempt=0 unnamed=0 files=1"
    ]


def test_t2_a_continued_shell_line_is_one_site_at_its_first_line(tmp_path: Path) -> None:
    """guard_without_mutation: a `die \\` line continued onto its quoted name is one site."""
    tree = branch(tmp_path, {MERGE_PR: SH_BASE + 'die \\\n  "continued_name: $x"\n'}, {MERGE_PR: SH_BASE})
    result = run_check(tree)
    assert result.returncode == 2, result.stderr
    assert uncovered(result) == [("continued_name", f"{MERGE_PR}:3")]
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=1 exempt=0 unnamed=0 files=1"
    ]


def test_t5_a_renamed_literal_on_a_continuation_line_is_new(tmp_path: Path) -> None:
    """guard_without_mutation: only the continuation line of a `die \\` call changed."""
    call = SH_BASE + 'die \\\n  "{}: $x"\n'
    tree = branch(
        tmp_path, {MERGE_PR: call.format("new_cont_name")}, {MERGE_PR: call.format("old_cont_name")}
    )
    result = run_check(tree, table("`old_cont_name` refuses"))
    assert result.returncode == 2, result.stderr
    assert uncovered(result) == [("new_cont_name", f"{MERGE_PR}:3")]


EVERY_SITE = [
    ("python", RECEIPTS, PY_BASE,
     'def check(path):\n    refuse("first_name"); refuse("second_name")\n', 2),
    ("shell", MERGE_PR, SH_BASE,
     SH_BASE + '[ -n "$x" ] || refuse "first_name" || die "second_name"\n', 3),
    ("shell_exits", MERGE_PR, SH_BASE,
     SH_BASE + 'echo "first_name" >&2; exit 2; echo "second_name" >&2; exit 3\n', 3),
    ("heredoc_python", MERGE_PR, SH_BASE,
     HEREDOC + 'refuse("first_name"); refuse("second_name")\n' + HEREDOC_END, 4),
]


@pytest.mark.parametrize(
    "path,base_text,head_text,line", [case[1:] for case in EVERY_SITE],
    ids=[case[0] for case in EVERY_SITE],
)
def test_t2_every_site_on_one_line_needs_its_own_row(
    tmp_path: Path, path: str, base_text: str, head_text: str, line: int
) -> None:
    """guard_without_mutation names each refusal on a line, not only the first."""
    tree = branch(tmp_path, {path: head_text}, {path: base_text})
    result = run_check(tree, table("`first_name` refuses"))
    assert result.returncode == 2, result.stderr
    assert uncovered(result) == [("second_name", f"{path}:{line}")]
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=2 exempt=0 unnamed=0 files=1"
    ]


# --- T6: the scan set -----------------------------------------------------------

PY_SITE = 'refuse("scan_name: x")\n'
SH_SITE = 'refuse "scan_name: x"\n'
SCAN_SET = [
    ("launchd_test_shell", "launchd-kit/test-lib.sh", SH_BASE + SH_SITE, False),
    ("launchd_test_python", "launchd-kit/test-op-resolve.py", PY_SITE, False),
    ("fixture", ".github/scripts/fixtures/effort-pins/green_shell.sh", SH_BASE + SH_SITE, False),
    ("non_guard_file", NON_GUARD, PY_SITE, False),
    ("guard_json", "skills/orchestrate/config.json", PY_SITE, False),
    ("ledger_test", "skills/_lib/ledger/tests/helper.py", PY_SITE, False),
    ("no_shebang", "scripts/wait-lane", PY_SITE, False),
    ("python_shebang", "scripts/wait-lane", "#!/usr/bin/env python3\n" + PY_SITE, True),
]


@pytest.mark.parametrize(
    "path,text,scanned", [case[1:] for case in SCAN_SET], ids=[case[0] for case in SCAN_SET]
)
def test_t6_only_guard_code_files_are_scanned(
    tmp_path: Path, path: str, text: str, scanned: bool
) -> None:
    tree = branch(tmp_path, {path: text})
    result = run_check(tree, table("`unrelated_name` names another refusal"))
    if scanned:
        assert result.returncode == 2, result.stderr
        assert uncovered(result) == [("scan_name", f"{path}:2")]
        assert summaries(result) == [
            "builder_return_check: guard_refusals named=1 exempt=0 unnamed=0 files=1"
        ]
    else:
        assert (result.returncode, uncovered(result)) == (0, []), result.stderr
        assert summaries(result) == []


# --- T7, T8: which rows count -------------------------------------------------


def test_t7_a_row_without_observed_red_does_not_name(tmp_path: Path) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    result = run_check(tree, table("`x_missing` refuses", red="`0 failed in 0.02s`"))
    assert result.returncode == 2, result.stderr
    assert uncovered(result) == [("x_missing", f"{RECEIPTS}:2")]


def test_t8_a_fenced_table_does_not_name(tmp_path: Path) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    result = run_check(tree, "```\n" + table("`x_missing` refuses") + "```\n")
    assert result.returncode == 2, result.stderr
    assert uncovered(result) == [("x_missing", f"{RECEIPTS}:2")]


def test_t8_an_html_table_names_through_its_condition_cell(tmp_path: Path) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    html = (
        "<table><tr><th>mutation</th><th>guarded condition</th><th>RED</th><th>GREEN</th></tr>"
        "<tr><td>a to b</td><td><code>x_missing</code> refuses</td>"
        "<td>1 failed in 0.03s — AssertionError: expected</td><td>1 passed in 0.02s</td></tr>"
        "</table>\n"
    )
    result = run_check(tree, html)
    assert (result.returncode, uncovered(result)) == (0, []), result.stderr


# --- T9, T10: the exempt line --------------------------------------------------

EXEMPT = "MUTATION-EXEMPT: x_missing — unreachable: the caller's regex rejects the input first"


def test_t9_an_exempt_line_carries_the_name_and_is_printed(tmp_path: Path) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    result = run_check(tree, f"Notes.\n{EXEMPT}\n")
    assert (result.returncode, uncovered(result)) == (0, []), result.stderr
    notice = (
        "builder_return_check: mutation exempt: x_missing — "
        "unreachable: the caller's regex rejects the input first"
    )
    assert notice in result.stdout.splitlines()
    assert notice in result.stderr.splitlines()
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=0 exempt=1 unnamed=0 files=1"
    ]


NEAR_MISSES = [
    ("empty_reason", "MUTATION-EXEMPT: x_missing —\n"),
    ("lowercase_prefix", "mutation-exempt: x_missing — unreachable\n"),
    ("no_colon", "MUTATION-EXEMPT x_missing — unreachable\n"),
    ("inside_a_fence", "```\nMUTATION-EXEMPT: x_missing — unreachable\n```\n"),
    ("in_a_table_cell", "| MUTATION-EXEMPT: x_missing — unreachable |\n"),
    ("indented", "  MUTATION-EXEMPT: x_missing — unreachable\n"),
    ("not_a_name", "MUTATION-EXEMPT: X_Missing — unreachable\n"),
]


@pytest.mark.parametrize("text", [case[1] for case in NEAR_MISSES], ids=[c[0] for c in NEAR_MISSES])
def test_t10_a_near_miss_exempt_line_exempts_nothing(tmp_path: Path, text: str) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    result = run_check(tree, text)
    assert result.returncode == 2, result.stderr
    assert uncovered(result) == [("x_missing", f"{RECEIPTS}:2")]
    assert "mutation_exempt_unknown" not in result.stderr
    assert "mutation exempt:" not in result.stdout


def test_t10_mutation_exempt_unknown_refuses_an_exempt_line_for_no_new_name(tmp_path: Path) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    result = run_check(tree, f"{EXEMPT}\nMUTATION-EXEMPT: y_other — stale\n")
    assert result.returncode == 2, result.stderr
    assert "refuse_builder_return: mutation_exempt_unknown: y_other" in result.stderr.splitlines()
    assert uncovered(result) == []


def test_t10_mutation_exempt_unknown_refuses_on_a_branch_without_guard_files(tmp_path: Path) -> None:
    tree = branch(tmp_path, {"notes.txt": "changed\n"})
    result = run_check(tree, "MUTATION-EXEMPT: y_other — stale\n")
    assert result.returncode == 2, result.stderr
    assert result.stderr.splitlines() == ["refuse_builder_return: mutation_exempt_unknown: y_other"]


# --- T11, T12: trigger and order --------------------------------------------------


def test_t11_a_guard_change_with_no_test_path_still_needs_a_row(tmp_path: Path) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    result = run_check(tree, "No table.\n")
    assert result.returncode == 2, result.stderr
    assert uncovered(result) == [("x_missing", f"{RECEIPTS}:2")]


def test_t11_a_new_name_runs_the_table_shape_checks_without_a_test_path(tmp_path: Path) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    text = table("`x_missing` refuses") + f"| M2 | `c` → `d` | `test_y` |  | {RED} | {GREEN} |\n"
    result = run_check(tree, text)
    assert result.returncode == 2, result.stderr
    assert "refuse_builder_return: mutation_guarded_condition_absent" in result.stderr
    assert uncovered(result) == []


def test_t11_an_exempt_only_branch_with_no_test_needs_no_table(tmp_path: Path) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    result = run_check(tree, f"{EXEMPT}\n")
    assert (result.returncode, result.stderr.count("refuse_builder_return")) == (0, 0), result.stderr


def test_t12_truncated_rule_ellipsis_refuses_before_the_inventory(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {"rules.md": "a rule that keeps…\n", **py_refusal('    refuse("x_missing: %s" % path)')},
        {"rules.md": "a rule that keeps going past here\n", RECEIPTS: PY_BASE},
    )
    result = run_check(tree, "No table.\n")
    assert result.returncode == 2, result.stderr
    assert "refuse_builder_return: truncated_rule_ellipsis" in result.stderr
    assert "guard_without_mutation" not in result.stderr


# --- T13, T14: unreadable inputs refuse --------------------------------------------

RECEIPTS_BODIES = [
    ("no_guard_patterns", "def pattern_match(pattern, path):\n    return True\n"),
    ("empty_guard_patterns", "GUARD_PATTERNS = ()\n\n\ndef pattern_match(pattern, path):\n    return True\n"),
    ("guard_patterns_not_a_tuple", 'GUARD_PATTERNS = "scripts/**"\n\n\ndef pattern_match(pattern, path):\n    return True\n'),
    ("no_pattern_match", 'GUARD_PATTERNS = ("scripts/**",)\n'),
    ("module_raises", 'raise RuntimeError("broken receipts module")\n'),
]


@pytest.mark.parametrize("body", [c[1] for c in RECEIPTS_BODIES], ids=[c[0] for c in RECEIPTS_BODIES])
def test_t13_guard_patterns_unreadable_refuses_before_any_scan(tmp_path: Path, body: str) -> None:
    kit = tmp_path / "kit"
    (kit / "skills" / "orchestrate").mkdir(parents=True)
    (kit / "scripts").mkdir()
    shutil.copy(CHECK, kit / "skills" / "orchestrate" / "builder_return_check.py")
    shutil.copy(CHECK.parent / "design_block.py", kit / "skills" / "orchestrate" / "design_block.py")
    (kit / "scripts" / "review_receipts.py").write_text(body, encoding="utf-8")
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    result = run_check(tree, check=kit / "skills" / "orchestrate" / "builder_return_check.py")
    assert result.returncode == 2, result.stderr
    [line] = result.stderr.splitlines()
    assert line.startswith("refuse_builder_return: guard_patterns_unreadable ("), line
    assert summaries(result) == []


def test_t13_a_missing_loader_refuses_guard_patterns_unreadable(tmp_path: Path) -> None:
    kit = tmp_path / "kit"
    (kit / "skills" / "orchestrate").mkdir(parents=True)
    shutil.copy(CHECK, kit / "skills" / "orchestrate" / "builder_return_check.py")
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    result = run_check(tree, check=kit / "skills" / "orchestrate" / "builder_return_check.py")
    assert result.returncode == 2, result.stderr
    assert result.stderr.startswith("refuse_builder_return: guard_patterns_unreadable ("), result.stderr


def _fake_git_env(tmp_path: Path, on_diff: str) -> dict[str, str]:
    """A git wrapper that runs ``on_diff`` in place of the inventory's own diffs.

    Only the inventory pins ``--inter-hunk-context=0``, so the other scans read real git.
    """
    real_git = shutil.which("git")
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    wrapper = bindir / "git"
    wrapper.write_text(
        "#!/bin/sh\n"
        'for a in "$@"; do\n'
        f'  if [ "$a" = "--inter-hunk-context=0" ]; then {on_diff}; fi\n'
        "done\n"
        f'exec "{real_git}" "$@"\n'
    )
    wrapper.chmod(0o755)
    return dict(os.environ, PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.parametrize(
    "on_diff",
    [
        "echo 'diff --git a/x b/x'; echo '@@ bogus @@'; exit 0",
        "echo 'diff --git a/x b/x'; echo 'Binary files a/x and b/x differ'; exit 0",
        "echo 'diff --git a/x b/x'; echo '@@ -1 +1 @@'; echo '?? garbled'; exit 0",
        "echo 'diff --git a/x b/x'; echo '@@ -1,0 +1,2 @@'; echo '+one'; exit 0",
        "echo boom >&2; exit 1",
    ],
    ids=["bad_hunk_header", "binary_marker", "garbled_hunk_line", "short_hunk", "git_fails"],
)
def test_t14_an_unreadable_guard_diff_refuses(tmp_path: Path, on_diff: str) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    result = run_check(tree, env=_fake_git_env(tmp_path, on_diff))
    assert result.returncode == 2, result.stderr
    assert "refuse_builder_return: git_state_unreadable (guard diff: " in result.stderr
    assert "guard_without_mutation" not in result.stderr


def test_t14_an_unreadable_head_blob_refuses(tmp_path: Path) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    env = _fake_git_env(tmp_path, ":")
    wrapper = tmp_path / "fakebin" / "git"
    wrapper.write_text(
        wrapper.read_text().replace(
            'for a in "$@"; do\n',
            'for a in "$@"; do\n  if [ "$a" = "blob" ]; then echo nope >&2; exit 128; fi\n',
        )
    )
    result = run_check(tree, env=env)
    assert result.returncode == 2, result.stderr
    assert "refuse_builder_return: git_state_unreadable (guard diff: " in result.stderr


def test_t14_a_python_head_blob_that_does_not_tokenize_refuses(tmp_path: Path) -> None:
    """git_state_unreadable (guard diff: <path>: tokenize: <reason>), never a silent pass."""
    tree = branch(
        tmp_path, {RECEIPTS: 'def check(path):\n    refuse("x_missing: %s" % path\n'}, {RECEIPTS: PY_BASE}
    )
    result = run_check(tree)
    assert result.returncode == 2, result.stderr
    prefix = f"refuse_builder_return: git_state_unreadable (guard diff: {RECEIPTS}: tokenize: "
    assert [line for line in result.stderr.splitlines() if line.startswith(prefix)], result.stderr
    assert "guard_without_mutation" not in result.stderr
    assert summaries(result) == []


SHELL_UNREADABLE = [
    ("unterminated_double_quote", 'refuse "x_missing: $x\n', 3, "unterminated double quote"),
    ("unterminated_single_quote", "refuse 'x_missing\n", 3, "unterminated single quote"),
    ("unclosed_if", 'if true; then\n  refuse "x_missing"\n', 3, "unclosed if"),
    ("stray_fi", 'refuse "x_missing"\nfi\n', 4, "unexpected fi"),
    ("unclosed_command_substitution", 'x=$(refuse "x_missing"\n', 3, "unclosed $("),
    ("unterminated_heredoc", "python3 - <<'PY'\nrefuse('x_missing')\n", 4,
     "unterminated here-document"),
]


@pytest.mark.parametrize(
    "body,line,reason", [case[1:] for case in SHELL_UNREADABLE],
    ids=[case[0] for case in SHELL_UNREADABLE],
)
def test_t14_a_shell_head_blob_that_does_not_parse_refuses(
    tmp_path: Path, body: str, line: int, reason: str
) -> None:
    """git_state_unreadable (guard diff: <path>:<line>: shell: <reason>), never a line fallback."""
    tree = branch(tmp_path, {MERGE_PR: SH_BASE + body}, {MERGE_PR: SH_BASE})
    result = run_check(tree)
    assert result.returncode == 2, result.stderr
    assert (
        f"refuse_builder_return: git_state_unreadable (guard diff: {MERGE_PR}:{line}: shell: {reason})"
        in result.stderr.splitlines()
    ), result.stderr
    assert "guard_without_mutation" not in result.stderr
    assert summaries(result) == []


def test_t14_a_python_heredoc_that_does_not_tokenize_refuses(tmp_path: Path) -> None:
    """git_state_unreadable (guard diff: <path>: tokenize: <reason>) for a heredoc region too."""
    tree = branch(
        tmp_path,
        {MERGE_PR: HEREDOC + 'refuse("x_missing: %s" % path\n' + HEREDOC_END},
        {MERGE_PR: SH_BASE},
    )
    result = run_check(tree)
    assert result.returncode == 2, result.stderr
    prefix = f"refuse_builder_return: git_state_unreadable (guard diff: {MERGE_PR}: tokenize: "
    assert [line for line in result.stderr.splitlines() if line.startswith(prefix)], result.stderr
    assert "guard_without_mutation" not in result.stderr


# --- T15, T16: scope and summary ------------------------------------------------------


def test_t15_the_scan_covers_the_whole_branch_not_the_round(tmp_path: Path) -> None:
    tree = branch(tmp_path, py_refusal('    refuse("x_missing: %s" % path)'), {RECEIPTS: PY_BASE})
    round_base = git(tree, "rev-parse", "HEAD").strip()
    _write(tree, {"notes.md": "round two notes\n"})
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "round two")
    lane = tmp_path / "handback" / "ROW-r2"
    lane.mkdir(parents=True)
    result = run_check(
        tree,
        "Round two: docs only.\n",
        handback=lane / "handback-ROW.md",
        extra=("--round-start", "2000-01-01T00:00:00Z", "--round-base", round_base),
    )
    assert result.returncode == 2, result.stderr
    assert uncovered(result) == [("x_missing", f"{RECEIPTS}:2")]


def test_t16_one_summary_line_counts_every_scanned_file(tmp_path: Path) -> None:
    tree = branch(
        tmp_path,
        {
            **py_refusal('    refuse("x_missing: %s" % path)'),
            MERGE_PR: SH_BASE + 'refuse "${reason:-evaluator_failed}"\n',
        },
        {RECEIPTS: PY_BASE, MERGE_PR: SH_BASE},
    )
    result = run_check(tree, table("`x_missing` refuses"))
    assert result.returncode == 0, result.stderr
    assert summaries(result) == [
        "builder_return_check: guard_refusals named=1 exempt=0 unnamed=1 files=2"
    ]
    assert [site for site, _ in UNNAMED.findall(result.stderr)] == [f"{MERGE_PR}:3"]


def test_t16_a_deleted_guard_file_is_not_scanned(tmp_path: Path) -> None:
    tree = branch(tmp_path, {}, {RECEIPTS: 'def check(path):\n    refuse("gone_name: x")\n'}, delete=(RECEIPTS,))
    result = run_check(tree)
    assert (result.returncode, summaries(result)) == (0, []), result.stderr
