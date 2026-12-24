"""CLI tests for pr_body_edit.py against a PATH-injected mock `gh`.

Seam: the helper PATH-resolves `gh`. Adapter here is a recording fake
written into a tmp bindir; production uses the real `gh`. Tests invoke
the CLI as a subprocess (the Interface) and never monkeypatch internals.

Required paths: draft→ready flip (undo + stderr), draft stays draft
(no undo), initially-ready (no undo). Failure paths prove edit/undo
errors are not concealed and restore is never claimed without a
successful `gh pr ready --undo`.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "pr_body_edit.py",
)
OPEN_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(SCRIPT))), "scripts", "roll-land.sh")

MOCK_GH = r"""#!/usr/bin/env python3
import json
import os
import sys

LOG = os.environ["GH_CALL_LOG"]
STATE = os.environ["GH_DRAFT_STATE"]
MODE = os.environ.get("GH_MODE", "stay")
argv = sys.argv[1:]

with open(LOG, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv) + "\n")

env_log = os.environ.get("GH_ENV_LOG")
if env_log:
    with open(env_log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"NO_COLOR": os.environ.get("NO_COLOR")}) + "\n")


def die(msg, code=1):
    sys.stderr.write(msg if msg.endswith("\n") else msg + "\n")
    sys.exit(code)


def is_cmd(*parts):
    return list(argv[: len(parts)]) == list(parts)


if is_cmd("pr", "view"):
    n_views = 0
    with open(LOG, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                recorded = json.loads(line)
            except ValueError:
                continue
            if recorded[:2] == ["pr", "view"]:
                n_views += 1
    if MODE == "fail-view1" and n_views == 1:
        die("gh: GraphQL: API error on pr view")
    if MODE == "fail-view2" and n_views >= 2:
        die("gh: GraphQL: API error on pr view")
    json_field = "isDraft"
    if "--json" in argv:
        jidx = argv.index("--json")
        if jidx + 1 < len(argv):
            json_field = argv[jidx + 1]
    if json_field == "body":
        payload = json.dumps({"body": os.environ.get("GH_PR_BODY", "")}) + "\n"
    else:
        payload = os.environ.get("GH_DRAFT_PAYLOAD")
        if payload is None:
            with open(STATE, encoding="utf-8") as fh:
                draft = fh.read().strip() == "true"
            payload = json.dumps({"isDraft": draft})
        payload += "\n"
    if not os.environ.get("NO_COLOR"):
        payload = "\x1b[1;37m" + payload + "\x1b[m"
    sys.stdout.write(payload)
    sys.exit(0)

if is_cmd("pr", "edit"):
    if "--body-file" not in argv:
        die("gh: missing --body-file")
    idx = argv.index("--body-file")
    if idx + 1 >= len(argv):
        die("gh: --body-file needs an argument")
    path = argv[idx + 1]
    if not os.path.isfile(path):
        die("gh: body file not found: %s" % path)
    capture = os.environ.get("GH_EDIT_BODY_CAPTURE")
    if capture:
        with open(path, "rb") as src:
            data = src.read()
        with open(capture, "wb") as dst:
            dst.write(data)
    if MODE == "fail-edit":
        die("gh: HTTP 422: Validation Failed")
    if MODE in ("flip", "fail-undo"):
        with open(STATE, "w", encoding="utf-8") as fh:
            fh.write("false\n")
    sys.exit(0)

if is_cmd("pr", "ready") and "--undo" in argv:
    if MODE == "fail-undo":
        die("gh: failed to convert pull request to draft")
    with open(STATE, "w", encoding="utf-8") as fh:
        fh.write("true\n")
    sys.exit(0)

die("gh: unexpected invocation: %s" % " ".join(argv), 99)
"""


def _install_mock(tmp_path, *, mode, began_draft):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(MOCK_GH, encoding="utf-8")
    gh.chmod(0o755)
    log = tmp_path / "gh-calls.jsonl"
    state = tmp_path / "draft-state"
    state.write_text("true\n" if began_draft else "false\n", encoding="utf-8")
    env = os.environ.copy()
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    env["GH_CALL_LOG"] = str(log)
    env["GH_DRAFT_STATE"] = str(state)
    env["GH_MODE"] = mode
    return env, log, state


def _body(tmp_path, name="pr body.md"):
    path = tmp_path / name
    path.write_bytes(b"## CB6\nbody bytes \xff stay intact\n")
    return path


def _run(tmp_path, *, mode, began_draft, extra=None, pr="42"):
    env, log, state = _install_mock(tmp_path, mode=mode, began_draft=began_draft)
    body = _body(tmp_path)
    argv = [sys.executable, SCRIPT, pr, "--body-file", str(body)]
    if extra:
        argv.extend(extra)
    proc = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )
    calls = []
    if log.exists():
        calls = [
            json.loads(line)
            for line in log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    return proc, calls, str(body), state


def _verbs(calls):
    return [c[1] if len(c) > 1 else None for c in calls]


@pytest.fixture
def proposed_pr(tmp_path):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    def git(*args):
        subprocess.run(["git", "-C", str(worktree), *args], check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (worktree / "README.md").write_text("base\n")
    git("add", ".")
    git("commit", "-qm", "base")
    git("branch", "origin/main")
    git("checkout", "-qb", "feature/descriptive-pr-metadata")
    (worktree / "README.md").write_text("updated\n")
    git("commit", "-qam", "change")
    return worktree


def check_proposal(tmp_path, proposed_pr, body, *, public=False, branch="feature/descriptive-pr-metadata", env=None):
    body_path = tmp_path / "proposal.md"
    body_path.write_text(body)
    return subprocess.run(
        [sys.executable, SCRIPT, "-", "--check-body", str(body_path),
         "--worktree", str(proposed_pr), "--base", "main", "--branch", branch,
         *(["--public"] if public else [])],
        capture_output=True, text=True, env=env,
    )


VALID_PROPOSAL = "## Scope\nImprove metadata.\n\n## Evidence\nTests passed.\n"


@pytest.mark.parametrize("body, message", [
    ("   \n", "PR body is empty"),
    ("See table below.\n\nNo table here.\n", "promises a table below"),
    ("See code block below.\n\nNo block.\n", "promises a code block below"),
    ("See list below.\n\nNo items.\n", "promises a list below"),
])
def test_reject_invalid_body_before_edit(tmp_path, body, message):
    env, log, _ = _install_mock(tmp_path, mode="stay", began_draft=True)
    path = tmp_path / "body.md"
    path.write_text(body)
    proc = subprocess.run([sys.executable, SCRIPT, "42", "--body-file", str(path)],
                          capture_output=True, text=True, env=env)
    assert proc.returncode == 2
    assert message in proc.stderr
    assert not any(call[1] == "edit" for call in map(json.loads, log.read_text().splitlines()))


@pytest.mark.parametrize("body, message", [
    ("## Evidence\nTests passed.\n", "nonempty ## Scope"),
    ("## Scope\nSomething changed.\n", "nonempty ## Evidence"),
])
def test_open_requires_scope_and_evidence(tmp_path, proposed_pr, body, message):
    proc = check_proposal(tmp_path, proposed_pr, body)
    assert proc.returncode == 2
    assert message in proc.stderr


def _scan_module():
    spec = importlib.util.spec_from_file_location("test_pr_body_edit_scan_module", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _commit_python_change(worktree, before, after, name="commands.py"):
    """Commit `before` as the base image (when given), then `after` as the head image."""
    script = worktree / name
    if before is not None:
        script.write_bytes(before.encode("utf-8"))
        subprocess.run(["git", "-C", str(worktree), "add", name], check=True)
        subprocess.run(["git", "-C", str(worktree), "commit", "-qm", "existing"], check=True)
        subprocess.run(["git", "-C", str(worktree), "branch", "-f", "origin/main"], check=True)
    script.write_bytes(after.encode("utf-8"))
    subprocess.run(["git", "-C", str(worktree), "add", name], check=True)
    subprocess.run(["git", "-C", str(worktree), "commit", "-qm", "update"], check=True)


def test_open_scope_covers_added_subcommand(tmp_path, proposed_pr):
    script = proposed_pr / "commands.py"
    script.write_text("parser.add_parser('launch')\n")
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new command"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2
    assert "scope omits new entry points: launch" in proc.stderr
    assert check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL.replace("Improve metadata.", "Add `launch`. ")).returncode == 0


@pytest.mark.parametrize("decorator,function", [
    ('command("launch")', "handler"),
    ('command(name="launch")', "handler"),
    ("command()", "launch"),
], ids=["positional", "keyword", "implicit"])
def test_open_scope_covers_bare_click_command(tmp_path, proposed_pr, decorator, function):
    _commit_python_change(proposed_pr, None, f"@{decorator}\ndef {function}(): pass\n")
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2, proc.stderr
    assert "scope omits new entry points: launch" in proc.stderr, proc.stderr
    body = VALID_PROPOSAL.replace("Improve metadata.", "Add `launch`.")
    accepted = check_proposal(tmp_path, proposed_pr, body)
    assert accepted.returncode == 0, accepted.stderr


@pytest.mark.parametrize("decorator,function,entry", [
    ("command", "launch_now", "launch-now"),
    ("click.command", "launch_now", "launch-now"),
    ("cli.command", "launch_now", "launch-now"),
    ("group", "launch_now", "launch-now"),
    ("click.group", "launch_now", "launch-now"),
    ("cli.group", "launch_now", "launch-now"),
    ("cli.command  # launch", "handler", "handler"),
], ids=["bare-command", "click-command", "cli-command", "bare-group",
        "click-group", "cli-group", "comment-is-not-name"])
def test_open_scope_covers_uncalled_click_decorator(
    tmp_path, proposed_pr, decorator, function, entry
):
    _commit_python_change(proposed_pr, None, f"@{decorator}\ndef {function}(): pass\n")
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2, proc.stderr
    assert f"scope omits new entry points: {entry}" in proc.stderr, proc.stderr
    assert "Traceback" not in proc.stderr
    assert _scan_module()._python_ast_entries(str(proposed_pr), "main") == {entry}
    body = VALID_PROPOSAL.replace("Improve metadata.", f"Add `{entry}`.")
    accepted = check_proposal(tmp_path, proposed_pr, body)
    assert accepted.returncode == 0, accepted.stderr


@pytest.mark.parametrize("decorator,entries", [
    ("command()  # launch", {"handler"}),
    ("cli.group()  # launch", {"handler"}),
    ('cli.command("handler")  # launch', {"handler"}),
    ("cli.command()  # launch", {"handler", "launch"}),
])
def test_click_comment_name_requires_empty_attribute_command(
    proposed_pr, decorator, entries
):
    _commit_python_change(proposed_pr, None, f"@{decorator}\ndef handler(): pass\n")
    assert _scan_module()._python_ast_entries(str(proposed_pr), "main") == entries


@pytest.mark.parametrize("before,after", [
    ('@command("launch")\ndef handler(): pass\n',
     '@command("launch")\ndef handler(): pass\n'),
    ("@cli.group\ndef launch_now(): pass\n", "@cli.group\ndef launch_now(): pass\n"),
    ('@command("launch")\ndef handler(): pass\n',
     '@click.command("launch")\ndef handler(): pass\n'),
], ids=["unchanged-called", "unchanged-uncalled", "respelled-command"])
def test_click_decorator_ast_difference_ignores_unchanged_entries(proposed_pr, before, after):
    _commit_python_change(proposed_pr, before, after + "\n# unrelated edit\n")
    assert _scan_module()._python_ast_entries(str(proposed_pr), "main") == set()


@pytest.mark.parametrize("decorator", ['commands("x")', 'subcommand("x")', "command_group()"])
def test_open_scope_ignores_click_decorator_lookalikes(tmp_path, proposed_pr, decorator):
    _commit_python_change(proposed_pr, None, f"@{decorator}\ndef handler(): pass\n")
    assert _scan_module()._python_ast_entries(str(proposed_pr), "main") == set()
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 0, proc.stderr


def test_open_scope_requires_factory_receiver_subcommand_name(tmp_path, proposed_pr):
    _commit_python_change(proposed_pr, None, 'subs(parser).add_parser("run")\n')
    body = VALID_PROPOSAL.replace("Improve metadata.", "Update `commands.py`.")

    proc = check_proposal(tmp_path, proposed_pr, body)
    assert proc.returncode == 2, proc.stderr
    assert "PR scope omits new entry points: run" in proc.stderr, proc.stderr

    accepted = check_proposal(
        tmp_path, proposed_pr, body.replace("Update `commands.py`.", "Add `run` in `commands.py`.")
    )
    assert accepted.returncode == 0, accepted.stderr


@pytest.mark.parametrize("source", [
    "parser.add_parser(\n    'launch',\n)\n",
    "@app.command(\n    'launch',\n)\ndef handler(): pass\n",
    "@app.command(\n    name='launch',\n)\ndef handler(): pass\n",
], ids=["subparser", "command", "named-command"])
def test_open_scope_covers_multiline_entry_point(tmp_path, proposed_pr, source):
    (proposed_pr / "commands.py").write_text(source)
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new command"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2, proc.stderr
    assert "scope omits new entry points: launch" in proc.stderr


@pytest.mark.parametrize("decorator", ["command", "group"])
@pytest.mark.parametrize("naming", ["positional", "keyword"])
@pytest.mark.parametrize("function", ["def", "async def"], ids=["sync", "async"])
def test_open_scope_covers_ast_only_named_decorators(
    tmp_path, proposed_pr, decorator, naming, function
):
    argument = 'name="{}"' if naming == "keyword" else '"{}"'
    source = f"@cli.{decorator}(\n    {argument},\n)\n{function} handler():\n    pass\n"
    _commit_python_change(proposed_pr, source.format("old"), source.format("launch"))
    scan = _scan_module()
    diff = subprocess.check_output(
        ["git", "-C", str(proposed_pr), "diff", "--unified=0", "origin/main..HEAD", "--"],
        text=True,
    )
    assert scan._python_line_scan_entries(str(proposed_pr), diff) == set()
    assert scan._python_ast_entries(str(proposed_pr), "main") == {"launch"}
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2, proc.stderr
    assert "scope omits new entry points: launch" in proc.stderr, proc.stderr
    accepted = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL.replace(
        "Improve metadata.", "Add `launch`."))
    assert accepted.returncode == 0, accepted.stderr


@pytest.mark.parametrize("decorator", ["command", "group"])
@pytest.mark.parametrize("function", ["def", "async def"], ids=["sync", "async"])
def test_open_scope_covers_ast_only_implicit_decorators(
    tmp_path, proposed_pr, decorator, function
):
    source = f"@cli.{decorator}()\n{function} {{}}():\n    pass\n"
    _commit_python_change(proposed_pr, source.format("old_task"), source.format("launch_task"))
    scan = _scan_module()
    diff = subprocess.check_output(
        ["git", "-C", str(proposed_pr), "diff", "--unified=0", "origin/main..HEAD", "--"],
        text=True,
    )
    assert scan._python_line_scan_entries(str(proposed_pr), diff) == set()
    assert scan._python_ast_entries(str(proposed_pr), "main") == {"launch-task"}
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2, proc.stderr
    assert "scope omits new entry points: launch-task" in proc.stderr, proc.stderr
    accepted = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL.replace(
        "Improve metadata.", "Add `launch-task`."))
    assert accepted.returncode == 0, accepted.stderr


@pytest.mark.parametrize("decorator", ["command", "group"])
def test_open_scope_ignores_unchanged_decorator_entries(tmp_path, proposed_pr, decorator):
    source = f'@cli.{decorator}(name="existing")\ndef handler():\n    return {{}}\n'
    _commit_python_change(proposed_pr, source.format("False"), source.format("True"))
    assert _scan_module()._python_ast_entries(str(proposed_pr), "main") == set()
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("source", [
    '@app.command(\n    help="Run task",\n    name="launch",\n)\ndef handler(): pass\n',
    '@app.command(help="Run task", name="launch")\ndef handler(): pass\n',
    '@app.command("alias", name="launch")\ndef handler(): pass\n',
    'parser.add_parser(help="x", name="kw")\n',
], ids=["multiline-command", "single-line-command", "name-over-positional", "named-subparser"])
def test_open_scope_uses_name_after_other_keyword(tmp_path, proposed_pr, source):
    (proposed_pr / "commands.py").write_text(source)
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new command"], check=True)
    name = "kw" if "add_parser" in source else "launch"
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2, proc.stderr
    assert f"scope omits new entry points: {name}" in proc.stderr
    body = VALID_PROPOSAL.replace("Improve metadata.", f"Add `{name}`.")
    accepted = check_proposal(tmp_path, proposed_pr, body)
    assert accepted.returncode == 0, accepted.stderr


def test_open_scope_uses_implicit_command_name_after_help(tmp_path, proposed_pr):
    (proposed_pr / "commands.py").write_text(
        '@app.command(\n    help="Run task",\n)\ndef launch(): pass\n'
    )
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new command"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2, proc.stderr
    assert "scope omits new entry points: launch" in proc.stderr


def test_open_scope_does_not_count_longer_word(tmp_path, proposed_pr):
    (proposed_pr / "commands.py").write_text("parser.add_parser('launch')\n")
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new command"], check=True)
    body = VALID_PROPOSAL.replace("Improve metadata.", "Update launcher.")
    proc = check_proposal(tmp_path, proposed_pr, body)
    assert proc.returncode == 2, proc.stderr
    assert "scope omits new entry points: launch" in proc.stderr


def test_open_scope_covers_new_cli_option(tmp_path, proposed_pr):
    script = proposed_pr / "commands.py"
    script.write_text("parser.add_argument('--launch')\n")
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new option"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2
    assert "scope omits new entry points: --launch" in proc.stderr


def test_open_scope_covers_split_cli_option(tmp_path, proposed_pr):
    (proposed_pr / "commands.py").write_text(
        'parser.add_argument(\n    "--launch",\n    help="Run task",\n)\n'
    )
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new option"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2, proc
    assert "PR scope omits new entry points: --launch" in proc.stderr
    body = VALID_PROPOSAL.replace("Improve metadata.", "Add `--launch`.")
    accepted = check_proposal(tmp_path, proposed_pr, body)
    assert accepted.returncode == 0, accepted.stderr


@pytest.mark.parametrize("argument", ['"target"', '"-l"', 'option_name'])
def test_open_scope_ignores_non_option_first_argument(tmp_path, proposed_pr, argument):
    (proposed_pr / "commands.py").write_text(
        f'parser.add_argument(\n    {argument},\n    help="--launch",\n)\n'
    )
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new argument"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("boundary", ["end-of-diff", "next-file"])
def test_open_scope_rejects_unterminated_cli_option(tmp_path, proposed_pr, boundary):
    (proposed_pr / "commands.py").write_text('parser.add_argument(\n    "--launch",\n')
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    if boundary == "next-file":
        (proposed_pr / "z.py").write_text(")\n")
        subprocess.run(["git", "-C", str(proposed_pr), "add", "z.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "unfinished option"], check=True)
    body = VALID_PROPOSAL.replace("Improve metadata.", "Add `--launch`.")
    proc = check_proposal(tmp_path, proposed_pr, body)
    assert proc.returncode == 2, proc
    assert "cannot inspect entry points: commands.py:1:" in proc.stderr
    assert "'(' was never closed" in proc.stderr


@pytest.mark.parametrize("source", [
    'parsers["run"].add_argument("--launch")\n',
    'parsers["run"].add_argument(\n    "--launch",\n)\n',
    'get_parser().add_argument("--launch")\n',
    'get_parser().add_argument(\n    "--launch",\n)\n',
    'parser.add_argument("--launch", choices=[]).choices.extend(["yes"])\n',
    'parser.add_argument("--launch").completer = f\n',
    'parser.add_argument("-l", "--launch")\n',
    'parser.add_argument("--launch", "--start")\n',
], ids=["indexed", "indexed-split", "factory", "factory-split", "chained",
        "completer", "short-before-long", "multiple-long"])
def test_open_scope_covers_nested_cli_option(tmp_path, proposed_pr, source):
    (proposed_pr / "commands.py").write_text(source)
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new option"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert "scope omits new entry points: --launch" in proc.stderr, proc.stderr
    assert proc.returncode == 2, proc.stderr
    if "--start" in source:
        launch_only = VALID_PROPOSAL.replace("Improve metadata.", "Add `--launch`.")
        missing_start = check_proposal(tmp_path, proposed_pr, launch_only)
        assert "scope omits new entry points: --start" in missing_start.stderr, missing_start.stderr
        assert missing_start.returncode == 2, missing_start.stderr
    body = VALID_PROPOSAL.replace("Improve metadata.", "Add `--launch` and `--start`.")
    accepted = check_proposal(tmp_path, proposed_pr, body)
    assert accepted.returncode == 0, accepted.stderr


@pytest.mark.parametrize("prefix", [
    '[sub.add_parser(name) for name in names]\n',
    'parsers = {"run": sub.add_parser("run")}\n',
    'sub.add_parser("run"); configure()\n',
    'sub.add_parser("run") if enabled else None\n',
], ids=["comprehension", "dict", "semicolon", "ternary"])
def test_open_scope_covers_option_after_embedded_subparser(tmp_path, proposed_pr, prefix):
    (proposed_pr / "commands.py").write_text(prefix + 'parser.add_argument("--launch")\n')
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new option"], check=True)
    # The line scan floor also finds these single-line options, so this test calls
    # the AST count directly: it is the half this test guards.
    assert "--launch" in _scan_module()._python_ast_entries(str(proposed_pr), "main")


@pytest.mark.parametrize("change", ["receiver", "rename", "second-parser", "invalid-before"],
                         ids=["receiver", "rename", "second-parser", "invalid-before"])
def test_open_scope_compares_file_images(tmp_path, proposed_pr, change):
    script = proposed_pr / "commands.py"
    source = 'parser.add_argument(\n    "--launch",\n)\n'
    script.write_text("not valid python !\n" if change == "invalid-before" else source)
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "existing option"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "branch", "-f", "origin/main"], check=True)
    if change == "rename":
        subprocess.run(["git", "-C", str(proposed_pr), "mv", "commands.py", "renamed.py"], check=True)
    else:
        script.write_text(
            source.replace("parser.", "group.") if change == "receiver" else
            source + 'other.add_argument("--launch")\n' if change == "second-parser" else source
        )
        subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "update parser"], check=True)
    # The line scan floor also finds the single-line second option, so this test calls
    # the AST count directly: it is the half this test guards.
    entries = _scan_module()._python_ast_entries(str(proposed_pr), "main")
    if change in {"receiver", "second-parser", "invalid-before"}:
        assert "--launch" in entries, entries
    else:
        assert entries == set(), entries


def test_open_scope_reads_committed_python_image(tmp_path, proposed_pr):
    script = proposed_pr / "commands.py"
    script.write_text('parser.add_argument("--launch")\n')
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new option"], check=True)
    script.write_text("# uncommitted content must not hide the option\n")
    # The option sits on one added line, which the line scan floor also finds, so
    # this test calls the AST count directly: it reads the committed head blob.
    assert "--launch" in _scan_module()._python_ast_entries(str(proposed_pr), "main")


_PRE = "import argparse\nparser = argparse.ArgumentParser()\nsub = parser.add_subparsers()\n"


@pytest.mark.parametrize("before,after,name,others", [
    (_PRE + 'if False:\n    parser.add_argument("--launch")\n',
     _PRE + 'parser.add_argument("--launch")\n', "--launch", ""),
    (_PRE + 'a = sub.add_parser("a")\nb = sub.add_parser("b")\na.add_argument("--x")\n',
     _PRE + 'a = sub.add_parser("a")\nb = sub.add_parser("b")\nb.add_argument("--x")\n', "--x", ""),
    ("import click\n@click.group()\ndef cli():\n    pass\n",
     'import click\n@click.group()\ndef cli():\n    pass\n\n@cli.command(name="launch")\nclass Launch:\n    pass\n',
     "launch", ""),
    (None,
     "\x0c\nimport typer\napp = typer.Typer()\n\n@app.command()  # launch\ndef handler():\n    pass\n",
     "launch", "handler"),
    (None,
     "# a\u2028b\nimport typer\napp = typer.Typer()\n\n@app.command()  # launch\ndef handler():\n    pass\n",
     "launch", "handler"),
], ids=["moved-out-of-if-false", "moved-between-parsers", "class-based-click",
        "after-form-feed", "after-u2028"])
def test_open_scope_keeps_the_line_scan_floor(tmp_path, proposed_pr, before, after, name, others):
    _commit_python_change(proposed_pr, before, after)
    assert name in _scan_module()._new_entry_points(str(proposed_pr), "main")
    scope = VALID_PROPOSAL.replace("Improve metadata.", f"Update `{others}`." if others else "Improve metadata.")
    proc = check_proposal(tmp_path, proposed_pr, scope)
    assert proc.returncode == 2, proc.stderr
    assert f"scope omits new entry points: {name}" in proc.stderr, proc.stderr
    accepted = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL.replace(
        "Improve metadata.", f"Add `{name}`." + (f" Update `{others}`." if others else "")))
    assert accepted.returncode == 0, accepted.stderr


def test_open_scope_finds_a_re_indented_option_as_main_does(tmp_path, proposed_pr):
    _commit_python_change(
        proposed_pr,
        _PRE + 'parser.add_argument("--launch")\n',
        _PRE + 'if True:\n    parser.add_argument("--launch")\n',
    )
    scan = _scan_module()
    # The documented floor: the line scan reads the re-indented line as added.
    assert scan._python_ast_entries(str(proposed_pr), "main") == set()
    assert "--launch" in scan._new_entry_points(str(proposed_pr), "main")
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2, proc.stderr
    assert "scope omits new entry points: --launch" in proc.stderr, proc.stderr


@pytest.mark.parametrize("call", [
    'parser.add_argument(\n    "--launch",\n)\n',
    'parsers["run"].add_argument(\n    "--launch",\n)\n',
    'get_parser().add_argument(\n    "--launch",\n)\n',
], ids=["split", "split-indexed-receiver", "split-factory-receiver"])
def test_open_scope_finds_split_options_only_the_ast_count_sees(tmp_path, proposed_pr, call):
    _commit_python_change(proposed_pr, None, _PRE + call)
    scan = _scan_module()
    assert "--launch" in scan._new_entry_points(str(proposed_pr), "main")
    assert "--launch" in scan._python_ast_entries(str(proposed_pr), "main")


_SPLIT_X = 'p.add_argument(\n    "--x",\n)\n'
_SPLIT_X_IN_DEF = '    p.add_argument(\n        "--x",\n    )\n'


def _ast_entries_after(proposed_pr, before, after):
    _commit_python_change(proposed_pr, before, after)
    return _scan_module()._python_ast_entries(str(proposed_pr), "main")


def _assert_moved_option_needs_scope(tmp_path, proposed_pr, before, after):
    assert _ast_entries_after(proposed_pr, before, after) == {"--x"}
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2, proc.stderr
    assert "scope omits new entry points: --x" in proc.stderr, proc.stderr
    body = VALID_PROPOSAL.replace("Improve metadata.", "Add `--x`.")
    accepted = check_proposal(tmp_path, proposed_pr, body)
    assert accepted.returncode == 0, accepted.stderr


def test_open_scope_finds_split_option_moved_between_receivers(tmp_path, proposed_pr):
    _assert_moved_option_needs_scope(
        tmp_path, proposed_pr,
        'parsers["a"].add_argument(\n    "--x",\n)\n',
        'parsers["b"].add_argument(\n    "--x",\n)\n',
    )


def test_open_scope_finds_split_option_moved_between_uses_of_one_name(tmp_path, proposed_pr):
    first = 'p = sub.add_parser("a")\n'
    # Enough unchanged lines that git shows the call, not an add_parser line, as moved.
    second = 'p = sub.add_parser("b")\n' + "".join(f"p.set_defaults(step{n}={n})\n" for n in range(4))
    _assert_moved_option_needs_scope(
        tmp_path, proposed_pr, first + _SPLIT_X + second, first + second + _SPLIT_X)


def test_open_scope_finds_split_option_moved_between_functions(tmp_path, proposed_pr):
    head = "def {}():\n    p = argparse.ArgumentParser()\n"
    tail = "    return p\n\n\n"
    first, second = head.format("first"), head.format("second")
    _assert_moved_option_needs_scope(
        tmp_path, proposed_pr,
        "import argparse\n\n\n" + first + _SPLIT_X_IN_DEF + tail + second + tail,
        "import argparse\n\n\n" + first + tail + second + _SPLIT_X_IN_DEF + tail,
    )


def test_open_scope_ignores_help_only_change_to_split_option(tmp_path, proposed_pr):
    source = 'p.add_argument(\n    "--x",\n    help="{}",\n)\n'
    assert _ast_entries_after(proposed_pr, source.format("old"), source.format("new")) == set()


@pytest.mark.parametrize("assignment", [
    "p = argparse.ArgumentParser()\n",
    "p, q = build()\n",
    "p += extra\n",
    "(p := build())\n",
    "p: Parser = build()\n",
    "for p in parsers:\n    pass\n",
    "with build() as p:\n    pass\n",
    "import p\n",
    "from build import parser as p\n",
    "try:\n    pass\nexcept Error as p:\n    pass\n",
    "match thing:\n    case p:\n        pass\n",
    "match thing:\n    case [*p]:\n        pass\n",
    "match thing:\n    case {**p}:\n        pass\n",
    "def p():\n    pass\n",
    "class p:\n    pass\n",
], ids=["new-parser", "unpacked", "augmented", "walrus", "annotated", "for-target", "with-as",
        "import", "import-as", "except-as", "match-capture", "match-star", "match-rest",
        "def-name", "class-name"])
def test_open_scope_drops_parser_name_after_another_assignment(proposed_pr, assignment):
    first = 'p = sub.add_parser("a")\n'
    assert _ast_entries_after(proposed_pr, first + _SPLIT_X, first + assignment + _SPLIT_X) == {"--x"}


@pytest.mark.parametrize("signature", ["p", "p, /", "*p", "*, p", "**p"],
                         ids=["plain", "positional-only", "var-positional", "keyword-only", "var-keyword"])
def test_open_scope_reads_a_parameter_as_an_assignment(proposed_pr, signature):
    first = 'p = sub.add_parser("a")\n\n\n'
    assert _ast_entries_after(
        proposed_pr,
        first + "def add():\n" + _SPLIT_X_IN_DEF,
        first + f"def add({signature}):\n" + _SPLIT_X_IN_DEF,
    ) == {"--x"}


@pytest.mark.parametrize("line", ["p: argparse.ArgumentParser\n", "names = [p for p in names]\n"],
                         ids=["bare-annotation", "comprehension-target"])
def test_open_scope_keeps_parser_name_where_the_block_assigns_nothing(proposed_pr, line):
    first = 'p = sub.add_parser("a")\n'
    assert _ast_entries_after(proposed_pr, first + _SPLIT_X, first + line + _SPLIT_X) == set()


@pytest.mark.parametrize("form", [
    'p = sub.add_parser("{}")\n',
    'p = q = sub.add_parser("{}")\n',
    'p: Parser = sub.add_parser("{}")\n',
    '(p := sub.add_parser("{}"))\n',
    'p = sub.add_parser(help="x", name="{}")\n',
], ids=["assign", "chained", "annotated", "walrus", "name-keyword"])
def test_open_scope_reads_parser_name_from_each_add_parser_assignment(proposed_pr, form):
    first, second = form.format("a"), form.format("b")
    assert _ast_entries_after(
        proposed_pr, first + _SPLIT_X + second, first + second + _SPLIT_X) == {"--x"}


def test_open_scope_takes_the_nearest_earlier_assignment(proposed_pr):
    source = 'p = sub.add_parser("a")\nif ready:\n    p = sub.add_parser("{}")\n' + _SPLIT_X
    assert _ast_entries_after(proposed_pr, source.format("b"), source.format("c")) == {"--x", "c"}


def test_open_scope_reads_parser_name_from_the_block_chain_only(proposed_pr):
    rest = ('def other():\n    p = sub.add_parser("z")\n\n\n'
            "def add():\n" + _SPLIT_X_IN_DEF)
    assert _ast_entries_after(
        proposed_pr,
        'p = sub.add_parser("a")\n' + rest,
        'p = sub.add_parser("b")\n' + rest,
    ) == {"--x", "b"}


def test_open_scope_covers_new_script_entry_point(tmp_path, proposed_pr):
    scripts = proposed_pr / "scripts"
    scripts.mkdir()
    script = scripts / "launch.sh"
    script.write_text("#!/usr/bin/env bash\necho launched\n")
    subprocess.run(["git", "-C", str(proposed_pr), "add", "scripts/launch.sh"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new script"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2
    assert "scope omits new entry points: scripts/launch.sh" in proc.stderr


def test_public_branch_must_be_descriptive(tmp_path, proposed_pr):
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL, public=True, branch="roll-du/du197")
    assert proc.returncode == 2
    assert "PUBLIC branch needs a descriptive name" in proc.stderr


def test_public_checker_missing_fails_closed(tmp_path, proposed_pr):
    env = os.environ.copy()
    env["HARNESS_ROOT"] = str(tmp_path / "missing")
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL, public=True, env=env)
    assert proc.returncode == 2
    assert "PUBLIC posture checker unavailable" in proc.stderr


def test_public_checker_refuses_when_no_root_is_configured(tmp_path, proposed_pr):
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    env["HOME"] = str(tmp_path / "empty-home")
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL, public=True, env=env)
    assert proc.returncode == 2
    assert "no harness root is set" in proc.stderr


def test_public_checker_ignores_home_foundry_checkouts_when_no_root_is_set(
    tmp_path, proposed_pr
):
    # A passing checker sits at both old home-relative spots: a default that
    # reached either would let the PUBLIC check succeed instead of refusing.
    home = tmp_path / "decoy-home"
    for rel in ("foundry", "code/foundry"):
        checker = home / rel / "scripts" / "check-public-posture.sh"
        checker.parent.mkdir(parents=True)
        checker.write_text("#!/usr/bin/env bash\nexit 0\n")
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    env["HOME"] = str(home)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL, public=True, env=env)
    assert proc.returncode == 2
    assert "no harness root is set" in proc.stderr


def test_public_checker_uses_the_orchestrate_config_root(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("test_pr_body_edit_module", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / "configured-root"
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps({"harness_root": {"root": str(root)}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(module, "CONFIG_PATH", Path(config))
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.delenv("HARNESS_ROOT", raising=False)

    assert module._harness_root() == str(root)


def test_public_checker_uses_the_orchestrate_override_root(tmp_path, proposed_pr):
    root = tmp_path / "configured-root"
    checker = root / "scripts" / "check-public-posture.sh"
    checker.parent.mkdir(parents=True)
    checker.write_text("#!/usr/bin/env bash\nexit 0\n")
    home = tmp_path / "home"
    override = home / ".claude" / "skill-config" / "orchestrate.json"
    override.parent.mkdir(parents=True)
    override.write_text(
        json.dumps({"harness_root": {"root": str(root)}}),
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    env["HOME"] = str(home)

    proc = check_proposal(
        tmp_path, proposed_pr, VALID_PROPOSAL, public=True, env=env
    )
    assert proc.returncode == 0, proc.stderr


def test_public_body_runs_foundry_posture_checker(tmp_path, proposed_pr):
    checker = tmp_path / "foundry" / "scripts" / "check-public-posture.sh"
    checker.parent.mkdir(parents=True)
    checker.write_text("#!/usr/bin/env bash\n"
                       "test -d \"$1\" && git -C \"$1\" rev-parse --show-toplevel >/dev/null || exit 2\n"
                       "if grep -q 'model name' \"$1/pr-body.md\"; then echo 'model leak' >&2; exit 1; fi\n")
    env = os.environ.copy()
    env["HARNESS_ROOT"] = str(checker.parent.parent)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL + "model name\n", public=True, env=env)
    assert proc.returncode == 2
    assert "PUBLIC posture check failed: model leak" in proc.stderr
    assert check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL, public=True, env=env).returncode == 0


@pytest.mark.parametrize("filename,source,entry", [
    ("commands.sh", "case $1 in\n  --launch) echo yes ;;\nesac\n", "--launch"),
    ("commands.py", "@app.command('launch')\ndef launch(): pass\n", "launch"),
])
def test_open_scope_covers_other_cli_patterns(tmp_path, proposed_pr, filename, source, entry):
    (proposed_pr / filename).write_text(source)
    subprocess.run(["git", "-C", str(proposed_pr), "add", filename], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new command"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2
    assert f"scope omits new entry points: {entry}" in proc.stderr


@pytest.mark.parametrize("arm", ["launch|start)", '"launch" | start )'])
def test_open_scope_requires_each_shell_case_alternative(tmp_path, proposed_pr, arm):
    (proposed_pr / "commands.sh").write_text(f"case $1 in\n  {arm} echo yes ;;\nesac\n")
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.sh"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new commands"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2, proc.stderr
    assert "scope omits new entry points: launch, start" in proc.stderr


def test_open_scope_ignores_shell_case_wildcard(tmp_path, proposed_pr):
    (proposed_pr / "commands.sh").write_text("case $1 in\n  *) echo fallback ;;\nesac\n")
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.sh"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new fallback"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("filename,source,entry", [
    ("commands.py", "@app.command()\ndef launch(): pass\n", "launch"),
    ("commands.py", "@cli.command()\ndef deploy(): pass\n", "deploy"),
    ("commands.sh", "case \"$1\" in\n  launch) echo yes ;;\nesac\n", "launch"),
    ("package.json", '{"name":"demo","bin":{"launch":"./cli.js"}}\n', "launch"),
    ("package.json", '{"name":"demo","scripts":{"launch":"node cli.js"}}\n', "launch"),
], ids=["app-command", "cli-command", "shell-case", "package-bin", "package-scripts"])
def test_open_scope_covers_entry_point_forms(tmp_path, proposed_pr, filename, source, entry):
    (proposed_pr / filename).write_text(source)
    subprocess.run(["git", "-C", str(proposed_pr), "add", filename], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new command"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2
    assert f"scope omits new entry points: {entry}" in proc.stderr


@pytest.mark.parametrize("source,entry", [
    ("parser.add_parser( \"launch\" )\n", "launch"),
    ("parser.add_argument( '--launch' )\n", "--launch"),
    ("@app.command ( 'launch' )\ndef handler(): pass\n", "launch"),
    ("@app.command ( name = 'launch' )\ndef handler(): pass\n", "launch"),
    ("@app.command ( )\ndef launch ( ): pass\n", "launch"),
    ("@app.group ( )\ndef launch ( ): pass\n", "launch"),
    ("@app.command ( ) # launch\ndef handler(): pass\n", "launch"),
], ids=["subparser", "option", "named-command", "keyword-command",
        "implicit-command", "implicit-group", "comment-name"])
def test_open_scope_covers_whitespace_in_cli_forms(tmp_path, proposed_pr, source, entry):
    (proposed_pr / "commands.py").write_text(source)
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new command"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL.replace("Improve metadata.", "Update handler."))
    assert f"scope omits new entry points: {entry}" in proc.stderr, proc.stderr
    assert proc.returncode == 2, proc.stderr


def test_open_scope_covers_second_identical_command_decorator(tmp_path, proposed_pr):
    script = proposed_pr / "commands.py"
    script.write_text("@app.command()\ndef existing(): pass\n")
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "existing command"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "branch", "-f", "origin/main"], check=True)
    script.write_text("@app.command()\ndef existing(): pass\n\n@app.command()\ndef launch(): pass\n")
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qam", "new command"], check=True)
    proc = check_proposal(tmp_path, proposed_pr, VALID_PROPOSAL)
    assert proc.returncode == 2
    assert "scope omits new entry points: launch" in proc.stderr


def test_subparser_group_dest_is_not_an_entry_point(tmp_path, proposed_pr):
    script = proposed_pr / "commands.py"
    script.write_text("group = parser.add_subparsers(dest='action')\ngroup.add_parser('launch')\n")
    subprocess.run(["git", "-C", str(proposed_pr), "add", "commands.py"], check=True)
    subprocess.run(["git", "-C", str(proposed_pr), "commit", "-qm", "new command"], check=True)
    body = VALID_PROPOSAL.replace("Improve metadata.", "Add `launch`.")
    proc = check_proposal(tmp_path, proposed_pr, body)
    assert proc.returncode == 0, proc.stderr


@pytest.fixture
def open_pr(tmp_path):
    origin = tmp_path / "origin.git"
    worktree = tmp_path / "scratch" / "ITEM" / "worktree"
    worktree.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    def git(*args):
        subprocess.run(["git", "-C", str(worktree), *args], check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    git("remote", "add", "origin", str(origin))
    (worktree / "README.md").write_text("base\n")
    git("add", ".")
    git("commit", "-qm", "base")
    git("push", "-q", "origin", "main")
    git("checkout", "-qb", "feature/descriptive-pr-metadata")
    (worktree / "README.md").write_text("changed\n")
    git("commit", "-qam", "wrong commit title")
    job = worktree.parent
    (job / "row-title.txt").write_text("Correct row title\n")
    (job / "brief-1.md").write_text("| ITEM | **Correct row title** Extra scope |\n")
    (job / "pr-body.md").write_text(VALID_PROPOSAL)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text("""#!/usr/bin/env bash
if [[ "$*" == *'repo view'*'visibility'* ]]; then printf '%s\\n' "${GH_VISIBILITY:-PRIVATE}"; exit 0; fi
if [[ "$*" == *'pr create'* ]]; then printf '%s\\n' "$*" > "$GH_CREATE_LOG"; echo 'https://github.com/o/r/pull/1'; exit 0; fi
exit 99
""")
    gh.chmod(0o755)
    env = os.environ.copy()
    env.update(PATH=str(bindir) + os.pathsep + env["PATH"], GH_CREATE_LOG=str(tmp_path / "create.log"), ROLL_BASE="main")
    return job, env


def run_open(job, env):
    return subprocess.run(["bash", OPEN_SCRIPT, "--open", "--scratch", str(job.parent),
                           "--repo", "owner/repo", job.name], capture_output=True, text=True, env=env)


def test_open_uses_row_title_not_commit(tmp_path, open_pr):
    job, env = open_pr
    proc = run_open(job, env)
    assert proc.returncode == 0, proc.stderr
    args = (tmp_path / "create.log").read_text()
    assert "--title Correct row title" in args
    assert "wrong commit title" not in args


def test_open_rejects_missing_evidence_before_push(open_pr):
    job, env = open_pr
    (job / "pr-body.md").write_text("## Scope\nChanged metadata.\n")
    proc = run_open(job, env)
    assert proc.returncode == 2
    assert "nonempty ## Evidence" in proc.stderr
    assert not (job.parent.parent / "create.log").exists()


def test_open_rejects_missing_row_title(open_pr):
    job, env = open_pr
    (job / "brief-1.md").unlink()
    proc = run_open(job, env)
    assert proc.returncode == 2
    assert "cannot derive row title" in proc.stderr


def test_open_derives_title_for_existing_job_without_title_file(tmp_path, open_pr):
    job, env = open_pr
    (job / "row-title.txt").unlink()
    proc = run_open(job, env)
    assert proc.returncode == 0, proc.stderr
    assert "--title Correct row title" in (tmp_path / "create.log").read_text()


def test_open_rejects_title_file_that_disagrees_with_row(open_pr):
    job, env = open_pr
    (job / "row-title.txt").write_text("Other title\n")
    proc = run_open(job, env)
    assert proc.returncode == 2
    assert "row-title.txt differs from brief row title" in proc.stderr


def test_open_dry_run_displays_row_title_source(open_pr):
    job, env = open_pr
    proc = subprocess.run(["bash", OPEN_SCRIPT, "--dry-run", "--open", "--scratch",
                           str(job.parent), "--repo", "owner/repo", job.name],
                          capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stderr
    assert "row\\ title\\ from\\ brief" in proc.stdout


def test_open_public_branch_refusal(open_pr):
    job, env = open_pr
    env["GH_VISIBILITY"] = "PUBLIC"
    subprocess.run(["git", "-C", str(job / "worktree"), "branch", "-m", "roll-du/du197"], check=True)
    proc = run_open(job, env)
    assert proc.returncode == 2
    assert "PUBLIC branch needs a descriptive name" in proc.stderr


def test_draft_flip_restores_and_reports(tmp_path):
    proc, calls, body, state = _run(tmp_path, mode="flip", began_draft=True)
    assert proc.returncode == 0, proc.stderr
    assert calls == [
        ["pr", "view", "42", "--json", "isDraft"],
        ["pr", "edit", "42", "--body-file", body],
        ["pr", "view", "42", "--json", "isDraft"],
        ["pr", "ready", "42", "--undo"],
    ]
    assert "--body" not in calls[1]
    assert "flipped from draft to ready" in proc.stderr
    assert "restored with `gh pr ready --undo`" in proc.stderr
    assert state.read_text(encoding="utf-8").strip() == "true"


def test_draft_stays_draft_no_undo(tmp_path):
    proc, calls, body, state = _run(tmp_path, mode="stay", began_draft=True)
    assert proc.returncode == 0, proc.stderr
    assert calls == [
        ["pr", "view", "42", "--json", "isDraft"],
        ["pr", "edit", "42", "--body-file", body],
        ["pr", "view", "42", "--json", "isDraft"],
    ]
    assert "ready" not in _verbs(calls)
    assert "flipped" not in proc.stderr
    assert "restored" not in proc.stderr
    assert state.read_text(encoding="utf-8").strip() == "true"


def test_initially_ready_no_undo(tmp_path):
    proc, calls, body, state = _run(tmp_path, mode="stay", began_draft=False)
    assert proc.returncode == 0, proc.stderr
    assert calls == [
        ["pr", "view", "42", "--json", "isDraft"],
        ["pr", "edit", "42", "--body-file", body],
        ["pr", "view", "42", "--json", "isDraft"],
    ]
    assert "ready" not in _verbs(calls)
    assert "flipped" not in proc.stderr
    assert "restored" not in proc.stderr
    assert state.read_text(encoding="utf-8").strip() == "false"


def test_non_boolean_draft_string_stops_before_edit(tmp_path):
    env, log, _state = _install_mock(tmp_path, mode="stay", began_draft=False)
    env["GH_DRAFT_PAYLOAD"] = '{"isDraft":"false"}'
    body = _body(tmp_path)
    proc = subprocess.run(
        [sys.executable, SCRIPT, "42", "--body-file", str(body)],
        capture_output=True, text=True, env=env, timeout=10, stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 1, proc.stderr
    assert proc.stderr == (
        'pr_body_edit: gh pr view JSON missing isDraft: '
        "'{\"isDraft\":\"false\"}\\n'\n"
    )
    assert [json.loads(line) for line in log.read_text().splitlines()] == [
        ["pr", "view", "42", "--json", "isDraft"]
    ]


def test_null_draft_stops_before_edit(tmp_path):
    env, log, _state = _install_mock(tmp_path, mode="stay", began_draft=False)
    env["GH_DRAFT_PAYLOAD"] = '{"isDraft":null}'
    body = _body(tmp_path)
    proc = subprocess.run(
        [sys.executable, SCRIPT, "42", "--body-file", str(body)],
        capture_output=True, text=True, env=env, timeout=10, stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 1, proc.stderr
    assert proc.stderr == (
        'pr_body_edit: gh pr view JSON missing isDraft: '
        "'{\"isDraft\":null}\\n'\n"
    )
    assert [json.loads(line) for line in log.read_text().splitlines()] == [
        ["pr", "view", "42", "--json", "isDraft"]
    ]


def test_non_object_draft_stops_before_edit(tmp_path):
    env, log, _state = _install_mock(tmp_path, mode="stay", began_draft=False)
    env["GH_DRAFT_PAYLOAD"] = '["isDraft"]'
    body = _body(tmp_path)
    proc = subprocess.run(
        [sys.executable, SCRIPT, "42", "--body-file", str(body)],
        capture_output=True, text=True, env=env, timeout=10, stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 1, proc.stderr
    assert proc.stderr == (
        'pr_body_edit: gh pr view JSON missing isDraft: '
        "'[\"isDraft\"]\\n'\n"
    )
    assert [json.loads(line) for line in log.read_text().splitlines()] == [
        ["pr", "view", "42", "--json", "isDraft"]
    ]


def test_repo_flag_is_forwarded_on_every_gh_call(tmp_path):
    repo = "smithadifd/claude-toolkit"
    proc, calls, body, _state = _run(
        tmp_path,
        mode="flip",
        began_draft=True,
        extra=["--repo", repo],
    )
    assert proc.returncode == 0, proc.stderr
    assert calls == [
        ["pr", "view", "42", "--repo", repo, "--json", "isDraft"],
        ["pr", "edit", "42", "--repo", repo, "--body-file", body],
        ["pr", "view", "42", "--repo", repo, "--json", "isDraft"],
        ["pr", "ready", "42", "--repo", repo, "--undo"],
    ]
    assert "restored with `gh pr ready --undo`" in proc.stderr


def test_edit_failure_is_loud_and_does_not_claim_restore(tmp_path):
    proc, calls, body, state = _run(tmp_path, mode="fail-edit", began_draft=True)
    assert proc.returncode != 0
    assert "HTTP 422" in proc.stderr
    assert "restored" not in proc.stderr
    assert "flipped" not in proc.stderr
    assert calls == [
        ["pr", "view", "42", "--json", "isDraft"],
        ["pr", "edit", "42", "--body-file", body],
    ]
    assert "ready" not in _verbs(calls)
    assert state.read_text(encoding="utf-8").strip() == "true"


def test_undo_failure_reports_flip_but_not_restored(tmp_path):
    proc, calls, _body, state = _run(tmp_path, mode="fail-undo", began_draft=True)
    assert proc.returncode != 0
    assert "flipped from draft to ready" in proc.stderr
    assert "not restored" in proc.stderr
    assert "restored with" not in proc.stderr
    assert "failed to convert pull request to draft" in proc.stderr
    assert _verbs(calls) == ["view", "edit", "view", "ready"]
    assert "--undo" in calls[-1]
    assert state.read_text(encoding="utf-8").strip() == "false"


def test_forced_tty_ansi_does_not_break_json_parse(tmp_path):
    """Ambient GH_FORCE_TTY without NO_COLOR must not reach gh.

    The fake wraps --json stdout in ANSI unless it sees NO_COLOR, matching
    real gh. The helper copies the env and sets NO_COLOR=1 on every gh
    call, so parse still succeeds and error paths are unchanged.
    """
    env, log, state = _install_mock(tmp_path, mode="stay", began_draft=True)
    env.pop("NO_COLOR", None)
    env.pop("CLICOLOR_FORCE", None)
    env["GH_FORCE_TTY"] = "100%"
    env_log = tmp_path / "gh-env.jsonl"
    env["GH_ENV_LOG"] = str(env_log)
    body = _body(tmp_path)
    proc = subprocess.run(
        [sys.executable, SCRIPT, "42", "--body-file", str(body)],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stderr
    assert "non-JSON" not in proc.stderr
    assert "flipped" not in proc.stderr
    calls = [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert _verbs(calls) == ["view", "edit", "view"]
    env_rows = [
        json.loads(line)
        for line in env_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(env_rows) == 3
    assert all(row.get("NO_COLOR") == "1" for row in env_rows)
    assert state.read_text(encoding="utf-8").strip() == "true"


def test_missing_body_file_never_calls_gh(tmp_path):
    env, log, _state = _install_mock(tmp_path, mode="flip", began_draft=True)
    missing = tmp_path / "no-such-body.md"
    proc = subprocess.run(
        [sys.executable, SCRIPT, "42", "--body-file", str(missing)],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 2
    assert "not a file" in proc.stderr
    assert not log.exists() or log.read_text(encoding="utf-8") == ""


def test_append_concatenates_current_body_via_body_file(tmp_path):
    env, log, state = _install_mock(tmp_path, mode="stay", began_draft=True)
    env["GH_PR_BODY"] = "hello existing\n"
    capture = tmp_path / "edit-body"
    env["GH_EDIT_BODY_CAPTURE"] = str(capture)
    extra = tmp_path / "append.md"
    extra.write_bytes(b"**Review:**\nblock \xff bytes\n")
    proc = subprocess.run(
        [sys.executable, SCRIPT, "42", "--append", str(extra)],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stderr
    calls = [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert calls[0] == ["pr", "view", "42", "--json", "isDraft"]
    assert calls[1] == ["pr", "view", "42", "--json", "body"]
    assert calls[2][:3] == ["pr", "edit", "42"]
    assert "--body-file" in calls[2]
    assert "--body" not in calls[2]
    edited = calls[2][calls[2].index("--body-file") + 1]
    assert edited != str(extra)
    assert not os.path.exists(edited)
    assert calls[3] == ["pr", "view", "42", "--json", "isDraft"]
    assert len(calls) == 4
    assert "ready" not in _verbs(calls)
    assert capture.read_bytes() == (
        b"hello existing" + b"\n\n" + b"**Review:**\nblock \xff bytes\n"
    )
    assert state.read_text(encoding="utf-8").strip() == "true"


def _append_capture(tmp_path, current_body, block):
    env, log, _state = _install_mock(tmp_path, mode="stay", began_draft=True)
    env["GH_PR_BODY"] = current_body
    capture = tmp_path / "edit-body"
    env["GH_EDIT_BODY_CAPTURE"] = str(capture)
    extra = tmp_path / "append.md"
    extra.write_text(block, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, SCRIPT, "42", "--append", str(extra)],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stderr
    return capture.read_text(encoding="utf-8")


def test_append_already_present_block_is_not_added_twice(tmp_path):
    block = "**Review:**\nAPPROVE, round 2\n"
    body = _append_capture(tmp_path, "hello existing\n\n" + block, block)
    assert body.count("**Review:**") == 1
    assert body.startswith("hello existing")


def test_append_changed_block_is_still_appended(tmp_path):
    # Only a byte-identical block is skipped; a revised block is appended.
    body = _append_capture(
        tmp_path,
        "hello existing\n\n**Review:**\nAPPROVE, round 1\n",
        "**Review:**\nAPPROVE, round 2\n",
    )
    assert body.count("**Review:**") == 2
    assert body.endswith("APPROVE, round 2\n")


def test_append_empty_current_body_publishes_file_alone(tmp_path):
    env, log, state = _install_mock(tmp_path, mode="stay", began_draft=True)
    env["GH_PR_BODY"] = ""
    capture = tmp_path / "edit-body"
    env["GH_EDIT_BODY_CAPTURE"] = str(capture)
    extra = tmp_path / "append.md"
    extra.write_bytes(b"**Review:**\nblock \xff bytes\n")
    proc = subprocess.run(
        [sys.executable, SCRIPT, "42", "--append", str(extra)],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stderr
    calls = [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert calls[0] == ["pr", "view", "42", "--json", "isDraft"]
    assert calls[1] == ["pr", "view", "42", "--json", "body"]
    assert calls[2][:3] == ["pr", "edit", "42"]
    assert "--body-file" in calls[2]
    assert "--body" not in calls[2]
    edited = calls[2][calls[2].index("--body-file") + 1]
    assert edited != str(extra)
    assert not os.path.exists(edited)
    assert calls[3] == ["pr", "view", "42", "--json", "isDraft"]
    assert len(calls) == 4
    assert "ready" not in _verbs(calls)
    assert capture.read_bytes() == b"**Review:**\nblock \xff bytes\n"
    assert state.read_text(encoding="utf-8").strip() == "true"


def test_append_draft_flip_still_restores(tmp_path):
    env, log, state = _install_mock(tmp_path, mode="flip", began_draft=True)
    env["GH_PR_BODY"] = "kept prefix"
    extra = tmp_path / "append.md"
    extra.write_bytes(b"tail\n")
    proc = subprocess.run(
        [sys.executable, SCRIPT, "42", "--append", str(extra),
         "--repo", "smithadifd/claude-toolkit"],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stderr
    calls = [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    repo = "smithadifd/claude-toolkit"
    assert calls[0] == ["pr", "view", "42", "--repo", repo, "--json", "isDraft"]
    assert calls[1] == ["pr", "view", "42", "--repo", repo, "--json", "body"]
    assert calls[2][:3] == ["pr", "edit", "42"]
    assert calls[2][3:5] == ["--repo", repo]
    assert "--body-file" in calls[2]
    assert calls[3] == ["pr", "view", "42", "--repo", repo, "--json", "isDraft"]
    assert calls[4] == ["pr", "ready", "42", "--repo", repo, "--undo"]
    assert "flipped from draft to ready" in proc.stderr
    assert "restored with `gh pr ready --undo`" in proc.stderr
    assert state.read_text(encoding="utf-8").strip() == "true"


def test_append_and_body_file_are_mutually_exclusive(tmp_path):
    env, log, _state = _install_mock(tmp_path, mode="flip", began_draft=True)
    body = _body(tmp_path)
    extra = tmp_path / "append.md"
    extra.write_bytes(b"tail\n")
    proc = subprocess.run(
        [sys.executable, SCRIPT, "42", "--body-file", str(body),
         "--append", str(extra)],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 2
    assert "not allowed with argument" in proc.stderr or "mutually exclusive" in proc.stderr
    assert not log.exists() or log.read_text(encoding="utf-8") == ""


def test_missing_append_file_never_calls_gh(tmp_path):
    env, log, _state = _install_mock(tmp_path, mode="flip", began_draft=True)
    missing = tmp_path / "no-such-append.md"
    proc = subprocess.run(
        [sys.executable, SCRIPT, "42", "--append", str(missing)],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 2
    assert "not a file" in proc.stderr
    assert "--append" in proc.stderr
    assert not log.exists() or log.read_text(encoding="utf-8") == ""


# --prepend: the helper reads the current body itself, after its draft-state
# read, and publishes the file, one blank line, then that body. The mock
# below keeps the body in a file, so a test can change it while the helper
# reads the draft state (a concurrent edit) and check what was published.
MOCK_GH_STORED_BODY = r"""#!/usr/bin/env python3
import json
import os
import sys

LOG = os.environ["GH_CALL_LOG"]
STATE = os.environ["GH_DRAFT_STATE"]
BODY = os.environ["GH_BODY_STORE"]
argv = sys.argv[1:]

with open(LOG, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv) + "\n")

if argv[:2] == ["pr", "view"]:
    field = argv[argv.index("--json") + 1]
    if field == "body":
        with open(BODY, encoding="utf-8", newline="") as fh:
            body = fh.read()
        sys.stdout.write(json.dumps({"body": body}) + "\n")
        sys.exit(0)
    concurrent = os.environ.get("GH_CONCURRENT_EDIT")
    marker = BODY + ".edited"
    if concurrent and not os.path.exists(marker):
        with open(BODY, "a", encoding="utf-8") as fh:
            fh.write(concurrent)
        open(marker, "w").close()
    with open(STATE, encoding="utf-8") as fh:
        draft = fh.read().strip() == "true"
    sys.stdout.write(json.dumps({"isDraft": draft}) + "\n")
    sys.exit(0)

if argv[:2] == ["pr", "edit"]:
    path = argv[argv.index("--body-file") + 1]
    with open(path, "rb") as src:
        data = src.read()
    with open(os.environ["GH_EDIT_BODY_CAPTURE"], "wb") as dst:
        dst.write(data)
    with open(BODY, "wb") as dst:
        dst.write(data)
    sys.exit(0)

sys.stderr.write("gh: unexpected invocation: %s\n" % " ".join(argv))
sys.exit(99)
"""


def _prepend_run(tmp_path, current_body, line_bytes=b"Top line\n", concurrent=None, missing=False):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(MOCK_GH_STORED_BODY, encoding="utf-8")
    gh.chmod(0o755)
    log = tmp_path / "gh-calls.jsonl"
    state = tmp_path / "draft-state"
    state.write_text("true\n", encoding="utf-8")
    store = tmp_path / "stored-body"
    store.write_text(current_body, encoding="utf-8")
    capture = tmp_path / "edit-body"
    env = os.environ.copy()
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    env["GH_CALL_LOG"] = str(log)
    env["GH_DRAFT_STATE"] = str(state)
    env["GH_BODY_STORE"] = str(store)
    env["GH_EDIT_BODY_CAPTURE"] = str(capture)
    if concurrent is not None:
        env["GH_CONCURRENT_EDIT"] = concurrent
    line = tmp_path / ("no-such-line.md" if missing else "line.md")
    if not missing:
        line.write_bytes(line_bytes)
    proc = subprocess.run(
        [sys.executable, SCRIPT, "42", "--prepend", str(line)],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )
    calls = []
    if log.exists():
        calls = [
            json.loads(row)
            for row in log.read_text(encoding="utf-8").splitlines()
            if row.strip()
        ]
    published = capture.read_bytes() if capture.exists() else None
    return proc, calls, published, store, line


def test_prepend_publishes_file_blank_line_then_current_body(tmp_path):
    proc, calls, published, store, line = _prepend_run(
        tmp_path, "<!-- note -->\nexisting body\r\nsecond line\n"
    )
    assert proc.returncode == 0, proc.stderr
    assert published == b"Top line\n\n<!-- note -->\nexisting body\r\nsecond line\n"
    assert store.read_bytes() == published
    assert calls[0] == ["pr", "view", "42", "--json", "isDraft"]
    assert calls[1] == ["pr", "view", "42", "--json", "body"]
    assert calls[2][:3] == ["pr", "edit", "42"]
    assert "--body-file" in calls[2]
    assert "--body" not in calls[2]
    edited = calls[2][calls[2].index("--body-file") + 1]
    assert edited != str(line)
    assert not os.path.exists(edited)
    assert calls[3] == ["pr", "view", "42", "--json", "isDraft"]
    assert len(calls) == 4


def test_prepend_keeps_an_edit_saved_during_the_draft_state_read(tmp_path):
    proc, calls, published, _store, _line = _prepend_run(
        tmp_path, "existing body\n", concurrent="Decision: saved meanwhile\n"
    )
    assert proc.returncode == 0, proc.stderr
    assert published == b"Top line\n\nexisting body\nDecision: saved meanwhile\n"
    assert [call[:2] for call in calls[:3]] == [["pr", "view"], ["pr", "view"], ["pr", "edit"]]
    assert calls[0][-1] == "isDraft"
    assert calls[1][-1] == "body"


def test_prepend_empty_current_body_publishes_file_alone(tmp_path):
    proc, calls, published, _store, _line = _prepend_run(tmp_path, "")
    assert proc.returncode == 0, proc.stderr
    assert published == b"Top line\n"
    assert calls[1] == ["pr", "view", "42", "--json", "body"]
    assert len(calls) == 4


def test_missing_prepend_file_never_calls_gh(tmp_path):
    proc, calls, published, _store, _line = _prepend_run(tmp_path, "existing body\n", missing=True)
    assert proc.returncode == 2
    assert "not a file" in proc.stderr
    assert "--prepend" in proc.stderr
    assert calls == []
    assert published is None
