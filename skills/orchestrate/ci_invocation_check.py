#!/usr/bin/env python3
"""Require builder hand-backs to quote the CI invocation covering their diff.

The checker derives touched paths from the branch diff, parses every GitHub
Actions workflow with a duplicate-key-refusing YAML loader, and finds ``run:``
invocations in workflows whose path filters cover those paths.  For each
covering workflow, the hand-back must quote every equally specific covering
command verbatim.  A command with no repository path token covers at workflow
scope.  A literal multi-command scalar must be quoted as one exact fenced
block, which makes every command line part of the obligation.

Invalid workflow YAML or schema, an unavailable YAML parser, and a covered
path with no applicable command all refuse the return by name.  A schedule
``cron`` must follow GitHub's five-field grammar, with month and weekday names
only in their own fields.  Path filters follow GitHub's filter-pattern syntax;
a pattern using syntax GitHub does not document is refused by name, and so is a
``paths`` list with no positive pattern.  A covering workflow's job-level
``uses:`` must call a local ``./.github/workflows/`` or ``$/.github/workflows/``
file whose ``on`` declares ``workflow_call``; its commands join the caller's.
Any other reusable workflow is refused.  The ``nothing to verify`` result is
reserved for a diff matched by no workflow.
"""

from __future__ import annotations

import argparse
import functools
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Sequence

try:
    import yaml
except ImportError:
    yaml = None


class CheckError(Exception):
    """A named error that prevents the checker from reaching a verdict."""

    def __init__(self, reason: str, detail: str):
        self.reason = reason
        self.detail = detail
        super().__init__(detail)


@dataclass(frozen=True)
class RunCommand:
    workflow: str
    text: str
    scopes: tuple[PurePosixPath, ...]


if yaml is not None:

    class _StrictUniqueKeyLoader(yaml.SafeLoader):
        """SafeLoader that preserves ``on`` and rejects duplicate keys."""


    _StrictUniqueKeyLoader.yaml_implicit_resolvers = {
        first: [
            resolver
            for resolver in resolvers
            if resolver[0] != "tag:yaml.org,2002:bool"
        ]
        for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }
    _StrictUniqueKeyLoader.add_implicit_resolver(
        "tag:yaml.org,2002:bool",
        re.compile(r"^(?:true|false)$", re.IGNORECASE),
        list("tTfF"),
    )


    def _construct_unique_mapping(loader, node):
        mapping = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node)
            try:
                duplicate = key in mapping
            except TypeError as error:
                raise yaml.constructor.ConstructorError(
                    None, None, "mapping key is not hashable", key_node.start_mark
                ) from error
            if duplicate:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key: {key!r}", key_node.start_mark
                )
            mapping[key] = loader.construct_object(value_node)
        return mapping


    _StrictUniqueKeyLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
    )
else:
    _StrictUniqueKeyLoader = None


_FENCED_BLOCK = re.compile(r"^```[^\n]*\n(.*?)^```[ \t]*$", re.MULTILINE | re.DOTALL)
_BACKTICKED_SPAN = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")


def _git_output(worktree: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(worktree), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as error:
        raise CheckError("git_unreadable", str(error)) from error
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"git exited {result.returncode}"
        raise CheckError("git_unreadable", detail)
    return result.stdout


def changed_paths(worktree: Path) -> list[str]:
    base = ""
    for ref in ("refs/remotes/origin/main", "refs/heads/main"):
        try:
            base = _git_output(worktree, "merge-base", "HEAD", ref).strip()
        except CheckError:
            continue
        if base:
            break
    if not base:
        raise CheckError(
            "merge_base_missing",
            "neither origin/main nor main has a merge-base with HEAD",
        )
    output = _git_output(
        worktree, "diff", "--name-only", "-z", "--no-renames", base, "HEAD"
    )
    return [path for path in output.split("\0") if path]


def _workflow_error(workflow: str, detail: str) -> CheckError:
    return CheckError("workflow_schema_invalid", f"{workflow}: {detail}")


def _path_filters(value: object, workflow: str, field: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _workflow_error(workflow, f"`{field}` must be a list of strings")
    for pattern in value:
        try:
            _compiled_filter(pattern)
        except ValueError as error:
            raise _workflow_error(
                workflow, f"`{field}` pattern {pattern!r}: {error}"
            ) from error
    return value


# GitHub's filter-pattern cheat sheet defines ``*``, ``**``, ``?``, ``+``,
# ``[]`` and a leading ``!``; every other character is literal there.  These
# characters are syntax in other glob dialects (escapes, braces, extglob
# groups, a class closer) and GitHub documents no meaning for them, so a
# pattern using one is refused instead of being guessed at.
_UNDOCUMENTED_FILTER_CHARACTERS = frozenset("\\{}()|]")
# One alphanumeric character, or a range within a-z, A-Z or 0-9.
_FILTER_CLASS_ITEM = re.compile(r"([A-Za-z0-9])(?:-([A-Za-z0-9]))?")
_FILTER_CLASS_BODY = re.compile(r"(?:[A-Za-z0-9](?:-[A-Za-z0-9])?)+")


def _class_category(char: str) -> str:
    if char.isdigit():
        return "0-9"
    return "a-z" if char.islower() else "A-Z"


def _filter_class(body: str) -> str:
    if not _FILTER_CLASS_BODY.fullmatch(body):
        raise ValueError(
            f"'[{body}]' must list letters and digits or a-z, A-Z or 0-9 ranges"
        )
    for item in _FILTER_CLASS_ITEM.finditer(body):
        start, end = item.group(1), item.group(2)
        if end is None:
            continue
        if _class_category(start) != _class_category(end):
            raise ValueError(
                f"range '{start}-{end}' must stay within a-z, A-Z or 0-9"
            )
        if end < start:
            raise ValueError(f"range '{start}-{end}' runs backwards")
    return f"[{body}]"


@functools.lru_cache(maxsize=None)
def _compiled_filter(pattern: str) -> tuple[bool, re.Pattern[str]]:
    """Compile one GitHub path filter into ``(negative, regex)``.

    ``*`` matches any run of characters except ``/``; ``**`` matches any run
    including ``/``, and ``**/`` at the start of a segment also matches no
    directory at all (GitHub's ``**/README.md`` matches ``README.md``).  ``?``
    makes the preceding character or class optional and ``+`` repeats it.  A
    leading ``!`` negates; elsewhere ``!`` is literal.  Raises ``ValueError``
    for syntax GitHub does not document.
    """
    negative = pattern.startswith("!")
    body = pattern[1:] if negative else pattern
    atoms: list[tuple[str, str]] = []
    index = 0
    while index < len(body):
        char = body[index]
        if char == "*":
            if body.startswith("**", index):
                segment_start = index == 0 or body[index - 1] == "/"
                index += 2
                if segment_start and body.startswith("/", index):
                    atoms.append(("(?:.*/)?", "wildcard"))
                    index += 1
                else:
                    atoms.append((".*", "wildcard"))
            else:
                atoms.append(("[^/]*", "wildcard"))
                index += 1
            continue
        if char in "?+":
            if not atoms or atoms[-1][1] not in ("character", "class"):
                raise ValueError(
                    f"{char!r} at offset {index} must follow a character or a [] class"
                )
            regex, _ = atoms.pop()
            atoms.append((f"(?:{regex}){char}", "quantified"))
            index += 1
            continue
        if char == "[":
            close = body.find("]", index + 1)
            if close == -1:
                raise ValueError(f"'[' at offset {index} is never closed")
            atoms.append((_filter_class(body[index + 1 : close]), "class"))
            index = close + 1
            continue
        if char in _UNDOCUMENTED_FILTER_CHARACTERS:
            raise ValueError(
                f"{char!r} has no documented meaning in GitHub path filters"
            )
        atoms.append((re.escape(char), "character"))
        index += 1
    return negative, re.compile("".join(regex for regex, _ in atoms))


_CRON_SEPARATOR = re.compile(r"[ \t]+")
_CRON_NUMBER = re.compile(r"[0-9]+")
_CRON_NAME = re.compile(r"[A-Za-z]+")
_MONTH_NAMES = (
    "JAN", "FEB", "MAR", "APR", "MAY", "JUN",
    "JUL", "AUG", "SEP", "OCT", "NOV", "DEC",
)
_WEEKDAY_NAMES = ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")
# (unit, low, high, names) per field, from GitHub's documented schedule syntax:
# minute 0-59, hour 0-23, day of month 1-31, month 1-12 or JAN-DEC, and day of
# week 0-6 or SUN-SAT.  Names are ASCII and case-insensitive, and only fields
# 4 and 5 have them.
_CRON_FIELDS: tuple[tuple[str, int, int, dict[str, int] | None], ...] = (
    ("minute", 0, 59, None),
    ("hour", 0, 23, None),
    ("day of month", 1, 31, None),
    ("month", 1, 12, {name: index + 1 for index, name in enumerate(_MONTH_NAMES)}),
    ("day of week", 0, 6, {name: index for index, name in enumerate(_WEEKDAY_NAMES)}),
)


def _cron_value(
    token: str, unit: str, low: int, high: int, names: dict[str, int] | None
) -> tuple[int, None] | tuple[None, str]:
    if not token:
        return None, "has an empty value"
    if _CRON_NUMBER.fullmatch(token):
        # Leading zeros are allowed.  A digit run longer than the field maximum
        # is out of range before int() sees it, so no length reaches int().
        digits = token.lstrip("0") or "0"
        if len(digits) > len(str(high)) or not low <= int(digits) <= high:
            return None, f"{token!r} is outside {low}-{high}"
        return int(digits), None
    if _CRON_NAME.fullmatch(token):
        if names is None:
            return None, f"letters are not allowed in the {unit} field"
        if token.upper() not in names:
            first, last = next(iter(names)), next(reversed(names))
            return None, f"{token!r} is not a {unit} name ({first}-{last})"
        return names[token.upper()], None
    kind = "a number" if names is None else f"a number or a {unit} name"
    return None, f"{token!r} is not {kind}"


def _cron_item_problem(
    item: str, unit: str, low: int, high: int, names: dict[str, int] | None
) -> str | None:
    if not item:
        return "has an empty list item"
    base, slash, step = item.partition("/")
    if base != "*":
        first, dash, last = base.partition("-")
        start, problem = _cron_value(first, unit, low, high, names)
        if problem:
            return problem
        if dash:
            end, problem = _cron_value(last, unit, low, high, names)
            if problem:
                return problem
            if end < start:
                return f"range {base!r} runs backwards"
    # Any positive decimal step is accepted; GitHub documents no maximum, so
    # the step is never converted to int.
    if slash and (not _CRON_NUMBER.fullmatch(step) or not step.strip("0")):
        return f"step {step!r} must be a positive number"
    return None


def _cron_problem(cron: str) -> str | None:
    """Return why ``cron`` is not a GitHub Actions schedule, or ``None``."""
    stripped = cron.strip(" \t")
    fields = _CRON_SEPARATOR.split(stripped) if stripped else []
    if len(fields) != 5:
        return (
            "must have five fields separated by spaces or tabs, "
            f"found {len(fields)}: {cron!r}"
        )
    for number, (field, (unit, low, high, names)) in enumerate(
        zip(fields, _CRON_FIELDS), 1
    ):
        for item in field.split(","):
            problem = _cron_item_problem(item, unit, low, high, names)
            if problem:
                return f"field {number} ({unit}) {field!r}: {problem}"
    return None


def _validate_triggers(triggers: object, workflow: str) -> None:
    if isinstance(triggers, str):
        return
    if isinstance(triggers, list):
        if not triggers or not all(isinstance(event, str) for event in triggers):
            raise _workflow_error(workflow, "top-level `on` list must contain event names")
        return
    if not isinstance(triggers, dict) or not triggers:
        raise _workflow_error(workflow, "top-level `on` must name at least one event")
    for event, configuration in triggers.items():
        if not isinstance(event, str):
            raise _workflow_error(workflow, "event names under `on` must be strings")
        if event == "schedule":
            if not isinstance(configuration, list) or not configuration:
                raise _workflow_error(
                    workflow, "`on.schedule` must be a non-empty list of mappings"
                )
            for index, schedule in enumerate(configuration):
                if not isinstance(schedule, dict) or not isinstance(
                    schedule.get("cron"), str
                ):
                    raise _workflow_error(
                        workflow,
                        f"`on.schedule[{index}]` must be a mapping with a string `cron`",
                    )
                problem = _cron_problem(schedule["cron"])
                if problem:
                    raise _workflow_error(
                        workflow, f"`on.schedule[{index}].cron` {problem}"
                    )
            continue
        if configuration is None:
            continue
        if not isinstance(configuration, dict):
            raise _workflow_error(
                workflow, f"`on.{event}` must be a mapping or empty"
            )
        for field in ("paths", "paths-ignore"):
            if field in configuration:
                _path_filters(configuration[field], workflow, f"on.{event}.{field}")
        # GitHub requires at least one positive pattern in a `paths` list,
        # so an empty list is refused too; `paths-ignore` has no such rule.
        paths = configuration.get("paths")
        if "paths" in configuration and all(
            pattern.startswith("!") for pattern in paths
        ):
            raise _workflow_error(
                workflow,
                f"`on.{event}.paths` has only negative patterns; "
                "GitHub requires at least one positive pattern",
            )


def _path_matches(path: str, patterns: Sequence[str]) -> bool:
    matched = False
    for pattern in patterns:
        negative, regex = _compiled_filter(pattern)
        if regex.fullmatch(path):
            matched = not negative
    return matched


def workflow_covers(triggers: object, path: str) -> bool:
    if isinstance(triggers, (str, list)):
        return True
    for event, configuration in triggers.items():
        if configuration is None or event == "schedule":
            return True
        include = configuration.get("paths")
        exclude = configuration.get("paths-ignore", [])
        included = include is None or _path_matches(path, include)
        ignored = bool(exclude) and _path_matches(path, exclude)
        if included and not ignored:
            return True
    return False


def _parse_workflow(
    workflow_path: Path, worktree: Path
) -> tuple[object, list[RunCommand], list[tuple[str, str]]]:
    """Return the workflow's triggers, its ``run:`` commands, and its calls.

    Calls are ``(job name, uses)`` for each job that runs a reusable workflow.
    """
    if yaml is None or _StrictUniqueKeyLoader is None:
        raise CheckError(
            "pyyaml_unavailable",
            "PyYAML is required to verify workflows; refusing without it",
        )
    try:
        source = workflow_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise CheckError("workflow_unreadable", f"{workflow_path.name}: {error}") from error
    try:
        document = yaml.load(source, Loader=_StrictUniqueKeyLoader)
    except yaml.YAMLError as error:
        raise CheckError(
            "workflow_invalid_yaml", f"{workflow_path.name}: {error}"
        ) from error
    if not isinstance(document, dict):
        raise _workflow_error(workflow_path.name, "top level must be a mapping")
    if "on" not in document:
        raise _workflow_error(workflow_path.name, "missing top-level `on`")
    if "jobs" not in document:
        raise _workflow_error(workflow_path.name, "missing top-level `jobs`")

    triggers = document["on"]
    _validate_triggers(triggers, workflow_path.name)
    jobs = document["jobs"]
    if not isinstance(jobs, dict):
        raise _workflow_error(workflow_path.name, "top-level `jobs` must be a mapping")

    commands: list[RunCommand] = []
    calls: list[tuple[str, str]] = []
    for job_name, job in jobs.items():
        if not isinstance(job_name, str) or not isinstance(job, dict):
            raise _workflow_error(workflow_path.name, "each job must be a named mapping")
        if "uses" in job:
            uses = job["uses"]
            if not isinstance(uses, str) or not uses:
                raise _workflow_error(
                    workflow_path.name,
                    f"`jobs.{job_name}.uses` must be a non-empty string",
                )
            calls.append((job_name, uses))
        steps = job.get("steps")
        if steps is None:
            continue
        if not isinstance(steps, list):
            raise _workflow_error(
                workflow_path.name, f"`jobs.{job_name}.steps` must be a list"
            )
        for step_index, step in enumerate(steps):
            if not isinstance(step, dict):
                raise _workflow_error(
                    workflow_path.name,
                    f"`jobs.{job_name}.steps[{step_index}]` must be a mapping",
                )
            if "run" not in step:
                continue
            run = step["run"]
            if not isinstance(run, str):
                raise _workflow_error(
                    workflow_path.name,
                    f"`jobs.{job_name}.steps[{step_index}].run` must be a string",
                )
            command = run.rstrip("\n")
            if not command:
                raise _workflow_error(
                    workflow_path.name,
                    f"`jobs.{job_name}.steps[{step_index}].run` must not be empty",
                )
            commands.append(
                RunCommand(
                    workflow_path.name,
                    command,
                    _command_scopes(command, worktree),
                )
            )
    return triggers, commands, calls


# A local reusable workflow is called from directly inside .github/workflows,
# with no ref, by a path relative to the repository root (``./``) or by the
# same-repository form (``$/``).  Both resolve to the caller's own commit.
_LOCAL_REUSABLE_WORKFLOW = re.compile(r"(?:\./|\$/)\.github/workflows/([^/]+\.ya?ml)")


def _declares_workflow_call(triggers: object) -> bool:
    """Whether a validated ``on`` value lets GitHub call the workflow."""
    if isinstance(triggers, str):
        return triggers == "workflow_call"
    # A list of event names, or a mapping keyed by event name.
    return "workflow_call" in triggers


def _reusable_workflow_commands(
    workflows_dir: Path,
    worktree: Path,
    calls: Sequence[tuple[str, str]],
    chain: tuple[str, ...],
) -> list[RunCommand]:
    """Load the ``run:`` commands of every reusable workflow ``calls`` names.

    ``chain`` is the caller and the workflows that called it; the last entry
    makes ``calls``.  Anything the check cannot load and inspect is refused.
    """
    caller = chain[-1]
    commands: list[RunCommand] = []
    for job_name, uses in calls:
        where = f"{caller}: `jobs.{job_name}.uses` calls {uses!r}"
        local = _LOCAL_REUSABLE_WORKFLOW.fullmatch(uses)
        if local is None:
            raise CheckError(
                "reusable_workflow_unverifiable",
                f"{where}, which is not a local ./.github/workflows/ file "
                "the check can inspect (./ or $/.github/workflows/<file>, "
                "no @ref)",
            )
        name = local.group(1)
        if name in chain:
            raise CheckError(
                "reusable_workflow_unverifiable",
                f"{where}, which is already in the call chain {' -> '.join(chain)}",
            )
        called_path = workflows_dir / name
        if not called_path.is_file():
            raise CheckError(
                "reusable_workflow_unverifiable",
                f"{where}, which does not exist in the worktree",
            )
        called_triggers, called_commands, nested_calls = _parse_workflow(
            called_path, worktree
        )
        if not _declares_workflow_call(called_triggers):
            raise CheckError(
                "reusable_workflow_unverifiable",
                f"{where}, whose `on` does not declare workflow_call, "
                "so GitHub cannot call it",
            )
        commands.extend(called_commands)
        commands.extend(
            _reusable_workflow_commands(
                workflows_dir, worktree, nested_calls, (*chain, name)
            )
        )
    return commands


def _clean_token(token: str) -> str:
    return token.strip("'\"`(){}[],;:")


def _scope_for_token(token: str, worktree: Path) -> PurePosixPath | None:
    clean = _clean_token(token)
    if clean.startswith("./"):
        clean = clean[2:]
    if (
        "/" not in clean
        or clean.startswith(("/", "http://", "https://", "$"))
        or "${{" in clean
        or "=" in clean
        or ".." in PurePosixPath(clean).parts
    ):
        return None
    pure = PurePosixPath(clean)
    parts = pure.parts
    for marker in ("tests", "test"):
        if marker in parts:
            marker_index = parts.index(marker)
            if marker_index:
                return PurePosixPath(*parts[:marker_index])
    candidate = worktree.joinpath(*parts)
    if candidate.is_dir():
        return pure
    if candidate.is_file():
        return pure
    return None


def _command_scopes(command: str, worktree: Path) -> tuple[PurePosixPath, ...]:
    try:
        tokens = shlex.split(command, comments=False, posix=True)
    except ValueError:
        tokens = command.split()
    scopes = {
        scope
        for token in tokens
        if (scope := _scope_for_token(token, worktree)) is not None
    }
    return tuple(sorted(scopes, key=str))


def covering_commands(
    worktree: Path, touched: Sequence[str]
) -> tuple[list[RunCommand], dict[str, set[str]]]:
    workflows_dir = worktree / ".github" / "workflows"
    if yaml is None or _StrictUniqueKeyLoader is None:
        raise CheckError(
            "pyyaml_unavailable",
            "PyYAML is required to verify workflows; refusing without it",
        )
    workflow_paths = sorted(
        path
        for suffix in ("*.yml", "*.yaml")
        for path in workflows_dir.glob(suffix)
        if path.is_file()
    )
    commands: list[RunCommand] = []
    coverage = {path: set() for path in touched}
    for workflow_path in workflow_paths:
        triggers, workflow_commands, calls = _parse_workflow(workflow_path, worktree)
        matching = [path for path in touched if workflow_covers(triggers, path)]
        if not matching:
            continue
        # A called workflow runs as part of this one, so its commands are
        # obligations of this workflow.
        workflow_commands.extend(
            RunCommand(workflow_path.name, command.text, command.scopes)
            for command in _reusable_workflow_commands(
                workflows_dir, worktree, calls, (workflow_path.name,)
            )
        )
        if not workflow_commands:
            raise CheckError(
                "covering_workflow_without_run",
                f"{workflow_path.name}: filters match but workflow has no run command",
            )
        commands.extend(workflow_commands)
        for path in matching:
            coverage[path].add(workflow_path.name)
    return commands, {path: names for path, names in coverage.items() if names}


def _scope_covers(scope: PurePosixPath, touched: str) -> bool:
    touched_path = PurePosixPath(touched)
    return touched_path == scope or scope in touched_path.parents


def expected_by_path(
    commands: Sequence[RunCommand], coverage: dict[str, set[str]]
) -> dict[str, list[RunCommand]]:
    by_workflow: dict[str, list[RunCommand]] = {}
    for command in commands:
        by_workflow.setdefault(command.workflow, []).append(command)

    expected: dict[str, list[RunCommand]] = {}
    for path, workflows in coverage.items():
        obligations: dict[tuple[str, str], RunCommand] = {}
        for workflow in sorted(workflows):
            scoped: dict[tuple[str, str], tuple[int, RunCommand]] = {}
            for command in by_workflow[workflow]:
                depths = [
                    len(scope.parts)
                    for scope in command.scopes
                    if _scope_covers(scope, path)
                ]
                if depths:
                    scoped[(command.workflow, command.text)] = (
                        max(depths),
                        command,
                    )
            if scoped:
                depth = max(item[0] for item in scoped.values())
                selected = [
                    command
                    for command_depth, command in scoped.values()
                    if command_depth == depth
                ]
            else:
                selected = [
                    command
                    for command in by_workflow[workflow]
                    if not command.scopes
                ]
            if not selected:
                selected = by_workflow[workflow]
            for command in selected:
                obligations[(command.workflow, command.text)] = command
        expected[path] = list(obligations.values())
    return expected


def _quoted_commands(text: str) -> set[str]:
    quoted = {match.group(1) for match in _BACKTICKED_SPAN.finditer(text)}
    for match in _FENCED_BLOCK.finditer(text):
        block = match.group(1).removesuffix("\n")
        quoted.add(block)
        quoted.update(block.splitlines())
    return quoted


def check_handback(
    text: str, expected: dict[str, list[RunCommand]]
) -> list[tuple[str, list[RunCommand]]]:
    quoted = _quoted_commands(text)
    misses: list[tuple[str, list[RunCommand]]] = []
    for path, commands in expected.items():
        missing = [command for command in commands if command.text not in quoted]
        if missing:
            misses.append((path, missing))
    return misses


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worktree", type=Path)
    parser.add_argument("--handback", required=True, type=Path)
    args = parser.parse_args(argv)

    worktree = args.worktree.resolve()
    try:
        touched = changed_paths(worktree)
        if not touched:
            raise CheckError("diff_empty", "branch diff contains no touched paths")
        try:
            handback = args.handback.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise CheckError("handback_unreadable", str(error)) from error
        commands, workflow_coverage = covering_commands(worktree, touched)
        expected = expected_by_path(commands, workflow_coverage)
    except CheckError as error:
        print(f"ci-invocation-check: REFUSED ({error.reason}) {error.detail}", file=sys.stderr)
        return 2

    if not workflow_coverage:
        print("ci-invocation-check: OK (no workflow covers the touched files — nothing to verify)")
        return 0

    misses = check_handback(handback, expected)
    if misses:
        path, candidates = misses[0]
        print(
            "ci-invocation-check: REFUSED "
            f"(covering_command_not_quoted_verbatim) touched path: {path}"
        )
        for command in candidates:
            print(f"  expected from {command.workflow}: {command.text}")
        return 1

    print(
        "ci-invocation-check: OK "
        f"({len(expected)} touched path(s) name a covering run command verbatim)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
