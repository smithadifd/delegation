#!/usr/bin/env python3
"""Edit a PR body via `gh pr edit --body-file` without dropping draft state.

Session #276 saw `gh pr edit --body-file` (gh 2.95.0) flip five draft PRs
to ready unprompted. This helper is the guard: read `isDraft`, pass the
body-file path through to gh (never reconstruct `--body`), re-read, and
if a PR that began draft became ready, call `gh pr ready --undo`.

CLI:
    pr_body_edit.py PR --body-file PATH [--repo OWNER/REPO]
    pr_body_edit.py PR --append PATH [--repo OWNER/REPO]
    pr_body_edit.py PR --prepend PATH [--repo OWNER/REPO]

`gh` is PATH-resolved. `--repo`, when given, is forwarded to every gh
call. Every gh subprocess gets a copied environment with `NO_COLOR=1`
so `--json` stays parseable under ambient `GH_FORCE_TTY` / color
controls; callers do not have to remember that. Flip + successful
restore is reported on stderr. Failures from gh are propagated with
gh's own stderr and exit status; this process never claims a restore
that `gh pr ready --undo` did not actually complete, and never issues
`--undo` on an initially-ready or still-draft PR.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
LIB_DIR = HERE.parent / "_lib"


def _load_module(name: str):
    path = LIB_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"pr_body_edit_{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module




def _harness_root() -> str:
    """Return the root from the skill's merged settings."""
    resolver = _load_module("harness_root")
    overrides = _load_module("overrides")
    defaults = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    config = overrides.load_skill_overrides("orchestrate", defaults)
    try:
        return str(resolver.resolve(config).root)
    except resolver.HarnessRootAbsent as exc:
        raise ValueError(str(exc)) from exc


def validate_body(body: str) -> None:
    if not body.strip():
        raise ValueError("PR body is empty")
    for match in re.finditer(r"\b(table|code block|list) below\b", body, re.I):
        following = body[match.end():]
        artifact = {
            "table": r"(?m)^\s*\|.+\|\s*\n\s*\|\s*:?-{3,}",
            "code block": r"(?m)^```",
            "list": r"(?m)^\s*(?:[-*]|\d+\.)\s+\S",
        }[match.group(1).lower()]
        if not re.search(artifact, following):
            raise ValueError(
                f"PR body promises a {match.group(1).lower()} below but contains none"
            )


def _section(body: str, name: str) -> str:
    match = re.search(rf"(?im)^## {name}\s*$\n(.*?)(?=^## |\Z)", body, re.S | re.M)
    return match.group(1).strip() if match else ""


def _call_entry_name(source: str) -> tuple[bool, str | None]:
    try:
        call = ast.parse(source.lstrip("@"), mode="eval").body
    except SyntaxError:
        return False, None
    if not isinstance(call, ast.Call):
        return False, None
    for keyword in call.keywords:
        if keyword.arg == "name" and isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str):
            return True, keyword.value.value
    if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
        return True, call.args[0].value
    return True, None


def _python_line_scan_entries(worktree: str, diff: str) -> set[str]:
    """Return the names main's Python line scan finds in a unified=0 diff.

    This is main's own scan, kept as the floor. It reads added lines of
    non-test .py files only: the add_argument long option, @group("name") and
    @<x>.command() # name patterns, add_parser and @<x>.command calls
    accumulated across added lines, and the bare @group() decorator, whose
    function name is read from the post-image file. It never raises on a
    partial call.
    """
    entries: set[str] = set()
    path = ""
    added_by_path: dict[str, list[str]] = {}
    added_decorators: dict[str, list[int]] = {}
    new_lineno = 0
    pending_call = ""
    pending_decorator = False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path = line.split(" b/", 1)[-1]
            pending_call = ""
        elif line.startswith("new file mode "):
            pass
        elif line.startswith("@@ "):
            new_lineno = int(re.search(r"\+(\d+)", line).group(1))
            pending_call = ""
        elif line.startswith("+") and not line.startswith("+++"):
            added = line[1:]
            lineno = new_lineno
            new_lineno += 1
            if "/tests/" in f"/{path}" or path.startswith("test-"):
                continue
            if not path.endswith(".py"):
                continue
            if pending_call:
                pending_call += "\n" + added
            else:
                call_start = re.search(r"(?:\w+\.add_parser|@[\w.]+\.command)\s*\(", added)
                if call_start:
                    pending_call = added[call_start.start():]
                    pending_decorator = pending_call.startswith("@")
            if pending_call:
                complete, name = _call_entry_name(pending_call)
                if complete:
                    if name:
                        entries.add(name)
                    elif pending_decorator:
                        added_decorators.setdefault(path, []).append(lineno)
                    pending_call = ""
            added_by_path.setdefault(path, []).append(added)
            if re.search(r"@(?:[\w.]+\.)?group\s*\(\s*\)", added):
                added_decorators.setdefault(path, []).append(lineno)
            patterns = (r"\.add_argument\s*\(\s*['\"](--[\w-]+)",
                        r"@(?:\w+\.)?group\s*\(\s*['\"]([^'\"]+)",
                        r"@\w+\.command\s*\(\s*\)\s*#\s*([\w-]+)")
            for pattern in patterns:
                match = re.search(pattern, added)
                if match:
                    entries.add(match.group(1))
        elif line.startswith(" "):
            new_lineno += 1
            pending_call = ""
        else:
            pending_call = ""
    for path in added_by_path:
        source_path = os.path.join(worktree, path)
        source_lines = open(source_path, encoding="utf-8").read().splitlines()
        for lineno in added_decorators.get(path, []):
            after = "\n".join(source_lines[lineno:])
            match = re.match(r"(?:\s|@[^\n]*\n)*def\s+([a-zA-Z_]\w*)\s*\(", after)
            if match:
                entries.add(match.group(1).replace("_", "-"))
    return entries


def _python_ast_entries(worktree: str, base: str) -> set[str]:
    """Compare whole-file Python AST entry counts, pairing renamed paths.

    Literal add_argument long flags and add_parser names are counted regardless
    of layout, along with command/group decorators on functions. A flag is
    counted under (names of the enclosing def and class blocks, source text of
    the receiver, parser name, flag), and only the flag is reported. A key the
    base does not hold is new, so a renamed receiver or a call moved into a
    function reports its options. The parser name belongs to a bare-name
    receiver: its nearest assignment earlier in the source, in the call's block
    or an enclosing one, gives the literal name when it is an add_parser call
    and empty otherwise. Only positive per-file count differences are new.
    Missing or invalid pre-images are empty; an invalid Python 3 post-image
    outside tests blocks --open.
    """
    entries: set[str] = set()

    def literal_name(call: ast.Call) -> str | None:
        name = next((
            kw.value.value for kw in call.keywords
            if kw.arg == "name" and isinstance(kw.value, ast.Constant)
            and isinstance(kw.value.value, str)
        ), None)
        if name is None:
            name = next((
                arg.value for arg in call.args
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
            ), None)
        return name

    def option_keys(tree: ast.Module, text: str) -> list[tuple]:
        # Bound name -> (source position, enclosing blocks, parser name).
        bound: dict[str, list[tuple]] = {}
        parser_targets: dict[int, str] = {}
        calls: list[tuple[ast.Call, tuple]] = []

        def bind(name, node, blocks, parser=""):
            bound.setdefault(name, []).append(((node.lineno, node.col_offset), blocks, parser))

        pending: list[tuple[ast.AST, tuple]] = [(tree, ())]
        while pending:
            node, blocks = pending.pop()
            inner, skipped = blocks, None
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bind(node.name, node, blocks)
                inner = blocks + (node,)
                if not isinstance(node, ast.ClassDef):
                    args = node.args
                    for arg in (*args.posonlyargs, *args.args, args.vararg,
                                *args.kwonlyargs, args.kwarg):
                        if arg:
                            bind(arg.arg, arg, inner)
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                value = node.value
                if value is None:  # a bare annotation assigns nothing
                    skipped = node.target
                elif (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                        and value.func.attr == "add_parser"):
                    for target in getattr(node, "targets", None) or [node.target]:
                        parser_targets[id(target)] = literal_name(value) or ""
            elif isinstance(node, ast.comprehension):  # its target is local to it
                skipped = node.target
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                bind(node.id, node, blocks, parser_targets.get(id(node), ""))
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    bind(alias.asname or alias.name.split(".")[0], node, blocks)
            elif isinstance(node, ast.ExceptHandler) or type(node).__name__ in {
                    "MatchAs", "MatchStar", "MatchMapping"}:
                bind(getattr(node, "rest", None) or getattr(node, "name", None), node, blocks)
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "add_argument"):
                calls.append((node, blocks))
            pending.extend(
                (child, inner) for child in ast.iter_child_nodes(node) if child is not skipped
            )

        keys: list[tuple] = []
        for call, blocks in calls:
            receiver = call.func.value
            parser = ""
            if isinstance(receiver, ast.Name):
                position = (call.lineno, call.col_offset)
                earlier = [
                    (at, name) for at, where, name in bound.get(receiver.id, ())
                    if at < position and blocks[:len(where)] == where
                ]
                parser = max(earlier, default=(None, ""))[1]
            keys.extend(
                (tuple(block.name for block in blocks),
                 ast.get_source_segment(text, receiver), parser, arg.value)
                for arg in call.args
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                and arg.value.startswith("--")
            )
        return keys

    changed = subprocess.run(
        ["git", "-C", worktree, "diff", "--name-status", "-z", "-M",
         f"origin/{base}..HEAD", "--"],
        capture_output=True, text=True, stdin=subprocess.DEVNULL,
    )
    if changed.returncode:
        raise ValueError(f"cannot inspect entry points: {changed.stderr.strip()}")
    changes = iter(changed.stdout.split("\0")[:-1])
    for status in changes:
        old_path = path = next(changes)
        if status.startswith("R"):
            path = next(changes)
        if status == "D" or not path.endswith(".py"):
            continue
        if "/tests/" in f"/{path}" or path.startswith("test-"):
            continue
        counts = []
        for revision, image_path in ((f"origin/{base}", old_path), ("HEAD", path)):
            image = subprocess.run(
                ["git", "-C", worktree, "show", f"{revision}:{image_path}"],
                capture_output=True, text=True, stdin=subprocess.DEVNULL,
            )
            names: Counter[str | tuple] = Counter()
            counts.append(names)
            if image.returncode:
                if revision == "HEAD":
                    raise ValueError(f"cannot inspect entry points: {image.stderr.strip()}")
                continue
            try:
                tree = ast.parse(image.stdout, filename=image_path)
            except (SyntaxError, ValueError) as exc:
                if revision == "HEAD":
                    reason = exc.msg if isinstance(exc, SyntaxError) else str(exc)
                    raise ValueError(
                        f"cannot inspect entry points: {path}:{getattr(exc, 'lineno', None) or 1}: {reason}"
                    ) from exc
                continue
            source_lines = image.stdout.splitlines()
            names.update(option_keys(tree, image.stdout))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "add_parser"):
                    name = literal_name(node)
                    if name:
                        names[name] += 1
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for decorator in node.decorator_list:
                        call = decorator if isinstance(decorator, ast.Call) else None
                        func = call.func if call is not None else decorator
                        if not (
                            isinstance(func, ast.Attribute) and func.attr in {"command", "group"}
                            or isinstance(func, ast.Name) and func.id in {"command", "group"}
                        ):
                            continue
                        name = None
                        if call is not None:
                            name = next((
                                kw.value.value for kw in call.keywords
                                if kw.arg == "name" and isinstance(kw.value, ast.Constant)
                                and isinstance(kw.value.value, str)
                            ), None)
                            if name is None and call.args:
                                arg = call.args[0]
                                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                                    name = arg.value
                        names[name or node.name.replace("_", "-")] += 1
                        if call is not None and isinstance(func, ast.Attribute) and func.attr == "command" and not (
                            call.args or call.keywords
                        ):
                            comment = re.match(
                                r"\s*#\s*([\w-]+)",
                                source_lines[decorator.end_lineno - 1][decorator.end_col_offset:],
                            )
                            if comment:
                                names[comment.group(1)] += 1
        entries.update(
            key if isinstance(key, str) else key[-1] for key in counts[1] - counts[0]
        )
    return entries


def _new_entry_points(worktree: str, base: str) -> set[str]:
    """Return the entry points a branch adds: two Python scans, shell cases, package.json.

    The Python line scan (main's own, over the unified=0 diff) is the floor:
    this check refuses at least everything main refuses, including main's
    false refusals (a re-indented line that already held an option is found
    again). The whole-file AST count adds the layouts the line scan misses,
    such as an add_argument call split across lines. The result is the union
    of both.

    Limits: aliased/wrapped calls and getattr access, non-literal option
    names, add_parser aliases=, short-only flags, and scripts without a .py
    suffix are not detected by the Python scans. An option moved to another
    parser in one file is found when the added call is on one line (the floor)
    or when its AST count key changes (see _python_ast_entries). A split call
    moved without changing that key is found by neither half: a flag moved by
    changing what a loop iterates over; a helper function that adds options,
    newly called for another parser; an alias (q = p); a receiver rebound only
    inside a branch; a group variable name reused across parsers; a dotted or
    indexed receiver rebound to another parser; one name holding in turn two
    parsers that give the same parser name (one add_parser literal under two
    subparser groups, or neither made by add_parser). Class-based Click
    implementations are counted when exposed through a recognized function
    decorator; direct class construction is not. Shell cases and package.json
    entries have separate scans.
    """
    proc = subprocess.run(
        ["git", "-C", worktree, "diff", "--unified=0", f"origin/{base}..HEAD", "--"],
        capture_output=True, text=True, stdin=subprocess.DEVNULL,
    )
    if proc.returncode:
        raise ValueError(f"cannot inspect entry points: {proc.stderr.strip()}")
    entries = _python_ast_entries(worktree, base)
    entries |= _python_line_scan_entries(worktree, proc.stdout)
    path = ""
    new_file = False
    added_by_path: dict[str, list[str]] = {}
    for line in proc.stdout.splitlines():
        if line.startswith("diff --git "):
            path = line.split(" b/", 1)[-1]
            new_file = False
        elif line.startswith("new file mode "):
            new_file = True
        elif line.startswith("+") and not line.startswith("+++"):
            added = line[1:]
            if "/tests/" in f"/{path}" or path.startswith("test-"):
                continue
            added_by_path.setdefault(path, []).append(added)
            patterns = (
                (r"^\s*([a-z][\w-]*)\)\s*(?:#.*)?$",
                 r"(?:^|[|\s])(--[\w-]+)\)")
                if path.endswith(".sh") else ()
            )
            for pattern in patterns:
                match = re.search(pattern, added)
                if match:
                    entries.add(match.group(1))
            if new_file and path.startswith(("scripts/", "skills/", "bin/")) and (
                added.startswith("#!") or re.search(r"if __name__ == ['\"]__main__['\"]", added)
            ):
                entries.add(path)
    for path, added_lines in added_by_path.items():
        source_path = os.path.join(worktree, path)
        if path.endswith(".sh"):
            source = open(source_path, encoding="utf-8").read()
            if re.search(r"(?m)^\s*case\s+.+\s+in\s*$", source):
                for added in added_lines:
                    match = re.match(r"\s*([^()]+?)\s*\)(?:\s|$)", added)
                    if match:
                        for alternative in match.group(1).split("|"):
                            name = alternative.strip().strip("'\"")
                            if re.fullmatch(r"[a-z][\w-]*", name):
                                entries.add(name)
        elif os.path.basename(path) == "package.json":
            with open(source_path, encoding="utf-8") as file:
                package = json.load(file)
            before = subprocess.run(
                ["git", "-C", worktree, "show", f"origin/{base}:{path}"],
                capture_output=True, text=True, stdin=subprocess.DEVNULL,
            )
            old = json.loads(before.stdout) if before.returncode == 0 else {}
            added_text = "\n".join(added_lines)
            for section in ("bin", "scripts"):
                current = package.get(section, {})
                previous = old.get(section, {})
                if isinstance(current, dict):
                    for name in current.keys() - (previous.keys() if isinstance(previous, dict) else set()):
                        if re.search(rf'"{re.escape(name)}"\s*:', added_text):
                            entries.add(name)
    return entries


def check_open_body(body: str, worktree: str, base: str, branch: str, public: bool) -> None:
    validate_body(body)
    scope = _section(body, "Scope")
    if not scope:
        raise ValueError("PR body needs a nonempty ## Scope section")
    if not _section(body, "Evidence"):
        raise ValueError("PR body needs a nonempty ## Evidence section")
    missing = sorted(
        entry for entry in _new_entry_points(worktree, base)
        if not re.search(rf"(?<![\w-]){re.escape(entry)}(?![\w-])", scope)
    )
    if missing:
        raise ValueError("PR scope omits new entry points: " + ", ".join(missing))
    if public:
        if re.fullmatch(r"roll-du/du\d+", branch, re.I) or not re.fullmatch(
            r"[a-z][a-z0-9-]*/[a-z][a-z0-9]*(?:-[a-z0-9]+)+", branch
        ):
            raise ValueError(f"PUBLIC branch needs a descriptive name: {branch}")
        checker = os.path.join(_harness_root(), "scripts", "check-public-posture.sh")
        if not os.path.isfile(checker):
            raise ValueError(f"PUBLIC posture checker unavailable: {checker}")
        with tempfile.TemporaryDirectory(prefix="pr_posture_") as directory:
            subprocess.run(["git", "-C", directory, "init", "-q"], check=True,
                           capture_output=True, text=True)
            with open(os.path.join(directory, "pr-body.md"), "w", encoding="utf-8") as file:
                file.write(body)
            result = subprocess.run(
                ["bash", checker, directory], capture_output=True, text=True,
            )
        if result.returncode:
            raise ValueError(
                "PUBLIC posture check failed: " + (result.stderr.strip() or result.stdout.strip())
            )


def _gh_cmd(pr: str, verb: str, flags: list[str], repo: str | None) -> list[str]:
    cmd = ["gh", "pr", verb, pr]
    if repo:
        cmd.extend(["--repo", repo])
    cmd.extend(flags)
    return cmd


def _run_gh(argv: list[str]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=env,
        )
    except FileNotFoundError:
        sys.stderr.write("pr_body_edit: gh not found on PATH\n")
        raise SystemExit(127)


def _fail_gh(proc: subprocess.CompletedProcess[str]) -> None:
    err = proc.stderr or ""
    if err:
        sys.stderr.write(err)
        if not err.endswith("\n"):
            sys.stderr.write("\n")
    else:
        shown = " ".join(proc.args) if isinstance(proc.args, (list, tuple)) else "gh"
        sys.stderr.write(
            f"pr_body_edit: {shown} exited {proc.returncode} with empty stderr\n"
        )
    raise SystemExit(proc.returncode if proc.returncode else 1)


def _read_is_draft(pr: str, repo: str | None) -> bool:
    proc = _run_gh(_gh_cmd(pr, "view", ["--json", "isDraft"], repo))
    if proc.returncode != 0:
        _fail_gh(proc)
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        sys.stderr.write(
            f"pr_body_edit: gh pr view --json isDraft returned non-JSON: {proc.stdout!r}\n"
        )
        raise SystemExit(1)
    if not isinstance(payload, dict) or type(payload.get("isDraft")) is not bool:
        sys.stderr.write(
            f"pr_body_edit: gh pr view JSON missing isDraft: {proc.stdout!r}\n"
        )
        raise SystemExit(1)
    return payload["isDraft"]


def _read_body(pr: str, repo: str | None) -> str:
    proc = _run_gh(_gh_cmd(pr, "view", ["--json", "body"], repo))
    if proc.returncode != 0:
        _fail_gh(proc)
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        sys.stderr.write(
            f"pr_body_edit: gh pr view --json body returned non-JSON: {proc.stdout!r}\n"
        )
        raise SystemExit(1)
    if "body" not in payload:
        sys.stderr.write(
            f"pr_body_edit: gh pr view JSON missing body: {proc.stdout!r}\n"
        )
        raise SystemExit(1)
    body = payload["body"]
    if not isinstance(body, str):
        return ""
    return body


def _write_temp_body(contents: bytes) -> str:
    fd, path = tempfile.mkstemp(prefix="pr_body_edit_", suffix=".md")
    try:
        os.write(fd, contents)
    except Exception:
        os.unlink(path)
        raise
    finally:
        os.close(fd)
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pr_body_edit.py",
        description=(
            "Edit a PR body via `gh pr edit --body-file` and restore draft "
            "if that edit flipped a draft PR to ready."
        ),
    )
    parser.add_argument(
        "pr",
        help="PR number, URL, or branch — passed through to gh",
    )
    body_src = parser.add_mutually_exclusive_group(required=True)
    body_src.add_argument(
        "--body-file",
        metavar="PATH",
        help="path whose bytes gh publishes as the PR body (not reconstructed)",
    )
    body_src.add_argument(
        "--append",
        metavar="PATH",
        help="append this file to the current PR body after a blank line",
    )
    body_src.add_argument(
        "--prepend",
        metavar="PATH",
        help="put this file, then a blank line, above the current PR body",
    )
    body_src.add_argument(
        "--check-body", metavar="PATH", help="validate a body before opening a PR",
    )
    parser.add_argument("--worktree", help="worktree containing the proposed PR diff")
    parser.add_argument("--base", help="base branch for the proposed PR")
    parser.add_argument("--branch", help="proposed head branch")
    parser.add_argument("--public", action="store_true", help="apply public-repository posture checks")
    parser.add_argument(
        "--repo",
        default=None,
        metavar="OWNER/REPO",
        help="forwarded to every gh call as --repo",
    )
    args = parser.parse_args(argv)

    source = args.body_file or args.append or args.prepend or args.check_body
    flag = ("--body-file" if args.body_file is not None else
            "--append" if args.append is not None else
            "--prepend" if args.prepend is not None else "--check-body")
    if not os.path.isfile(source):
        sys.stderr.write(
            f"pr_body_edit: {flag} is not a file: {source}\n"
        )
        return 2

    if args.check_body is not None:
        if not all((args.worktree, args.base, args.branch)):
            parser.error("--check-body requires --worktree, --base and --branch")
        try:
            with open(source, encoding="utf-8") as fh:
                check_open_body(fh.read(), args.worktree, args.base, args.branch, args.public)
        except (ValueError, UnicodeError) as error:
            sys.stderr.write(f"pr_body_edit: {error}\n")
            return 2
        return 0

    began_draft = _read_is_draft(args.pr, args.repo)

    tmp_path = None
    try:
        if args.append is not None:
            current = _read_body(args.pr, args.repo).rstrip("\n")
            with open(args.append, "rb") as fh:
                extra = fh.read()
            # Re-running a READY-flip must not stack a second copy of the
            # review block onto the PR body; an already-present block stays.
            if extra.strip() and extra.strip() in current.strip().encode("utf-8"):
                contents = current.encode("utf-8")
            elif current:
                contents = current.encode("utf-8") + b"\n\n" + extra
            else:
                contents = extra
            tmp_path = _write_temp_body(contents)
            body_file = tmp_path
        elif args.prepend is not None:
            # The body is read here, after the draft-state read, so an edit
            # saved while that read ran is kept below the file.
            current = _read_body(args.pr, args.repo)
            with open(args.prepend, "rb") as fh:
                extra = fh.read()
            if current:
                gap = b"\n" if extra.endswith(b"\n") else b"\n\n"
                contents = extra + gap + current.encode("utf-8")
            else:
                contents = extra
            tmp_path = _write_temp_body(contents)
            body_file = tmp_path
        else:
            body_file = args.body_file

        try:
            with open(body_file, encoding="utf-8") as fh:
                validate_body(fh.read())
        except UnicodeError:
            pass
        except ValueError as error:
            sys.stderr.write(f"pr_body_edit: {error}\n")
            return 2

        edit = _run_gh(
            _gh_cmd(args.pr, "edit", ["--body-file", body_file], args.repo)
        )
        if edit.returncode != 0:
            _fail_gh(edit)

        now_draft = _read_is_draft(args.pr, args.repo)

        if began_draft and not now_draft:
            undo = _run_gh(_gh_cmd(args.pr, "ready", ["--undo"], args.repo))
            if undo.returncode != 0:
                sys.stderr.write(
                    f"pr_body_edit: {args.pr} flipped from draft to ready during "
                    "`gh pr edit --body-file`; `gh pr ready --undo` failed "
                    "(not restored)\n"
                )
                _fail_gh(undo)
            sys.stderr.write(
                f"pr_body_edit: {args.pr} flipped from draft to ready during "
                "`gh pr edit --body-file`; restored with `gh pr ready --undo`\n"
            )
        return 0
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
