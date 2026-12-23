#!/usr/bin/env python3
"""Fail-closed checks applied after a builder returns.

Tracked scratch files are classified from ``git ls-files``. When
``--handback`` is supplied, commit-hook bypasses are refused and the latest
branch diff is checked for test paths. Any test path in the diff requires
an unfenced Markdown or HTML mutation table with observed failure evidence,
a guarded-condition column, and a failing assertion message in each
observed-RED cell: a test-bearing brief asks the builder for tests, so the
table is required regardless of whether the diff added, removed, or merely
edited an assertion line. The base every branch diff starts from is
``--base``: the full commit id the seat recorded before the lane ran, never a
ref the lane can move. It must name a commit that is an ancestor of HEAD; a
return without it is refused as ``git_state_unreadable (base_not_supplied)``
and any other value as ``git_state_unreadable``. Changed-path diff arguments are pinned
with ``--no-renames`` so local git config cannot change other verdicts. The
truncation scan independently enables Git rename and copy detection, and an
added line that cuts a removed line from the same file-pair hunk at one of
its literal U+2026 ellipses is refused as ``truncated_rule_ellipsis``. The
current round is ``--round-base`` (the HEAD the launcher recorded before
the lane ran) through HEAD; no commit date enters it, and a round base
that is no longer an ancestor of HEAD is refused as
``round_base_not_ancestor``. A return whose current-round diff holds only
regular, non-executable files that are docs to the review gate (a
``review_receipts.DOCS_PATTERNS`` entry covers them under its case-sensitive
``pattern_match``) and are not test paths needs no mutation table. With
``--snapshot`` (the hand-back directory as it stood before the lane ran)
only the hand-back files this launch added or changed are read, and a launch that wrote none is refused as
``handback_not_fresh`` unless ``--lane-output`` carries the same unfenced
mutation table, which is then accepted and named in the check's output.
Test-like non-Python paths outside test directories are reported as
unchecked. Every reviewed patch (for
authority text) a hand-back carries needs the line
``scripts/check-patched-tree.sh`` printed for those exact bytes,
``check-patched-tree: ok sha256=<the patch's sha256> head=... [base=...] checks=...``, on
a line of its own in the hand-back text (bare, in one pair of backticks, or
either of those after a ``- `` or ``* `` list marker). The reviewed patches
are every entry directly in the hand-back's directory whose name ends in
``.patch`` (no recursion), plus each
path a ``REVIEWED-PATCH: <path>`` line declares (to the end of the line, so
whitespace is kept; ``~`` expanded; a relative path read from the hand-back's
directory). A ``.patch`` the text names anywhere else is not a reviewed patch.
The check refuses ``return_check_patch_gate_missing`` when no such line carries
a patch's digest, when a patch is not a readable regular file (missing, a
symlink, a directory, unreadable), or when the hand-back's directory cannot be
listed. It does not rerun the gate: ``scripts/review run --patch`` does,
before any lane.

Guard refusal inventory. Every refusal name the branch adds to a guard code
file must be named, as an exact token, in the guarded-condition cell of a
row whose RED cell is observed RED, or be carried by a line
``MUTATION-EXEMPT: <name> — <reason>`` at the start of a line outside any
fence. The guard code files are the changed paths that ``GUARD_PATTERNS``
covers (loaded the way ``design_block.py`` loads it, from this toolkit's own
``scripts/review_receipts.py``), that are Python or shell (``.py``, ``.sh``,
or no suffix and a python, bash or sh shebang at HEAD), and that are not tests
or fixtures. The diff is the whole branch from ``--base``. The refusal sites,
the name rule and what makes a name new are stated beside
``_added_guard_refusals``. An uncovered new name is refused as
``guard_without_mutation``; an exempt line naming anything but a new name as
``mutation_exempt_unknown``; patterns that cannot be loaded as
``guard_patterns_unreadable``; a guard diff or blob git cannot read, or a
guard file that does not tokenize or parse, as
``git_state_unreadable (guard diff: <reason>)``. A site the checker sees but
cannot name is printed, never refused, and one line
``builder_return_check: guard_refusals named=N exempt=N unnamed=N files=N``
goes to stdout whenever a guard code file is scanned. A new name that is not
exempted requires the mutation table even when the branch changed no test.

Fix-round findings. ``--findings-record <path>`` (it needs ``--handback``)
names the record ``scripts/mk-builder-brief.py --from-receipts`` wrote for
this builder round: a JSON object whose ``count`` is the number of findings
the brief listed and whose ``keys`` are their ``[file, line, description]``.
The hand-back needs at least ``count`` Siblings lines: logical lines outside
fenced code whose first non-space text is ``Siblings:`` followed by non-space
text other than the brief's own unfilled placeholder (``SIBLINGS_PLACEHOLDER``,
the text mk-builder-brief.py renders after ``Siblings:``), so a pasted
findings section answers nothing. Fewer are refused as
``sibling_lines_missing (<have> of <need>)``, and a
record that is not a readable regular file of that shape as
``findings_record_unreadable``. The count is checked before the docs-only and
no-test returns, so a docs-only fix round is held to it too.

Trusted numeric-fix callers may supply --diff-main M, independently pinned
before launch. The whole-row scan base is then D=merge-base(M,HEAD), through
the hardened Git runner, requiring B <= M <= HEAD; elected errors refuse.
Without M it remains B (--base). Progress still requires B <= S <= HEAD
(S is --progress-base), and telemetry stays S..HEAD; never require D <= S.
--round-kind evidence-only waives only the zero-commit rule for unchanged,
Git-visible clean HEAD with fresh complete snapshot-backed evidence. It never
waives STATUS, guard, mutation, truncation, patch, hook or Siblings checks.
"""


from __future__ import annotations

import argparse
import ast
import bisect
from collections import Counter
import fnmatch
import hashlib
from functools import cache
from html.parser import HTMLParser
import importlib.util
import io
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tokenize
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

SCRATCH_PATTERNS: tuple[tuple[str, str], ...] = (
    ("PR-BODY.md", "pr_body_committed"),
    ("COMMIT_MSG.txt", "scratch_committed"),
    ("COMMIT-*.txt", "scratch_committed"),
    ("handback-*.md", "scratch_committed"),
    ("BLOCKED.md", "scratch_committed"),
)


class GitStateUnreadable(Exception):
    """``git ls-files`` could not be read; callers must refuse."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class HandbackUnreadable(Exception):
    """The supplied hand-back file or directory could not be read."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class HandbackNotFresh(Exception):
    """No hand-back file was added or changed since the pre-launch snapshot."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class ScratchFinding:
    """One tracked scratch path and the refusal name it maps to."""

    def __init__(self, name: str, path: str) -> None:
        self.name = name
        self.path = path


def _classify(path: str) -> str | None:
    name = Path(path).name
    for pattern, label in SCRATCH_PATTERNS:
        if fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(name, pattern):
            return label
    return None


# No file can exist under the null device, so git reads no graft or shallow
# file at this path. A missing file, unlike an empty one, also keeps git's
# graft deprecation hint out of a refusal's detail.
_ABSENT_FILE = os.path.join(os.devnull, "absent")

# Every git call reads commits as stored: no replacement refs, no graft file,
# no shallow file, and no commit-graph cache. GIT_TEST_COMMIT_GRAPH=1 in the
# inherited environment would load the cache despite core.commitGraph=false.
_AS_WRITTEN_ENV = {
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_GRAFT_FILE": _ABSENT_FILE,
    "GIT_SHALLOW_FILE": _ABSENT_FILE,
    "GIT_TEST_COMMIT_GRAPH": "0",
}
# ``-c core.commitGraph=false``, passed the way git passes ``-c`` to its own
# child processes: appended to GIT_CONFIG_PARAMETERS after anything
# inherited, so it outranks repository config and every inherited entry.
_NO_COMMIT_GRAPH_PARAMETER = "'core.commitGraph=false'"


def _as_written_env() -> dict[str, str]:
    """Return the inherited environment with every as-written override."""
    inherited = os.environ.get("GIT_CONFIG_PARAMETERS", "").strip()
    return {
        **os.environ,
        **_AS_WRITTEN_ENV,
        "GIT_CONFIG_PARAMETERS": f"{inherited} {_NO_COMMIT_GRAPH_PARAMETER}".lstrip(),
    }


def _run_git(worktree: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run ``git -C <worktree> <args>`` against the object graph as written.

    Every git call the checker makes goes through here. A builder can write
    the git common directory, and four things there make git substitute
    history: ``refs/replace`` swaps the object a commit id names,
    ``info/grafts`` and the ``shallow`` file replace or cut a commit's
    parents, and the commit-graph cache (``objects/info/commit-graph`` or
    ``commit-graphs/``) supplies parents git trusts without reading the
    commit. Any of them could move the merge base past a test change or
    make the round diff as docs-only, so every call disables all four. In a
    repository that really is shallow, git then cannot walk the missing
    parents and fails, and the caller refuses the return. Raises
    ``GitStateUnreadable`` on ``OSError`` or a timeout; the caller judges
    the exit status.
    """
    try:
        return subprocess.run(
            ["git", "-C", str(worktree), *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            check=False,
            timeout=5,
            env=_as_written_env(),
        )
    except OSError as error:
        raise GitStateUnreadable(" ".join(str(error).split())) from None
    except subprocess.TimeoutExpired:
        raise GitStateUnreadable("timeout") from None


def _git_output(worktree: Path, args: list[str]) -> str:
    completed = _run_git(worktree, args)
    if completed.returncode != 0:
        reason = " ".join((completed.stderr or "").split()) or (
            f"{args[0]} exit {completed.returncode}"
        )
        raise GitStateUnreadable(reason)
    return completed.stdout


def check_tracked_scratch(worktree: Path) -> list[ScratchFinding]:
    """Return tracked scratch findings for ``worktree``.

    Raises ``GitStateUnreadable`` on ``OSError``, ``TimeoutExpired``, or a
    non-zero ``git ls-files`` — callers fail closed.
    """
    output = _git_output(worktree, ["ls-files", "-z"])
    findings: list[ScratchFinding] = []
    for path in output.split("\0"):
        if not path:
            continue
        label = _classify(path)
        if label is not None:
            findings.append(ScratchFinding(label, path))
    return findings


_BASE_ID = re.compile(r"[0-9a-f]{40}")


def _base_refusal(worktree: Path, base: str | None) -> str | None:
    """Return ``git_state_unreadable (...)`` unless ``base`` can be the gate's base.

    The base is never read from a ref: ``refs/remotes/origin/main`` and
    ``refs/heads/main`` live in the git directory the builder lane can write,
    so a lane that moved one to HEAD would leave no change to judge. The
    caller passes the commit id it recorded before the lane ran. It must be a
    full 40-hex id that names a commit and is an ancestor of HEAD; anything
    else, and no base at all, is refused. Raises ``GitStateUnreadable`` when
    git cannot be run; the caller refuses.
    """
    if base is None:
        return "git_state_unreadable (base_not_supplied)"
    if not _BASE_ID.fullmatch(base):
        return (
            f"git_state_unreadable (base_invalid: {_one_line(base) or '<empty>'}: "
            "not a full 40-hex commit id)"
        )
    kind = _run_git(worktree, ["cat-file", "-t", base])
    if kind.returncode != 0 or kind.stdout.strip() != "commit":
        return f"git_state_unreadable (base_not_a_commit: {base})"
    ancestor = _run_git(worktree, ["merge-base", "--is-ancestor", base, "HEAD"])
    if ancestor.returncode != 0:
        return f"git_state_unreadable (base_not_ancestor: {base}: not an ancestor of HEAD)"
    return None


def _evidence_base(worktree: Path, base: str, diff_main: str | None) -> str:
    """B is immutable progress authority; D alone scopes whole-row evidence.

    M is an independently elected prelaunch commit, never a ref or merge
    parent inferred here. Elected-but-unreadable M never falls back to B.
    D need not precede S; update merges normally make that edge false.
    """
    if diff_main is None:
        return base
    if not _BASE_ID.fullmatch(diff_main) or _git_output(
        worktree, ["cat-file", "-t", diff_main]
    ) != "commit\n":
        raise GitStateUnreadable("diff_main_invalid")
    if _run_git(worktree, ["merge-base", "--is-ancestor", base, diff_main]).returncode != 0:
        raise GitStateUnreadable("diff_main_base_not_ancestor")
    if _run_git(worktree, ["merge-base", "--is-ancestor", diff_main, "HEAD"]).returncode != 0:
        raise GitStateUnreadable("diff_main_not_ancestor")
    result = _git_output(worktree, ["merge-base", "--all", diff_main, "HEAD"])
    if not re.fullmatch(r"[0-9a-f]{40}\n", result) or result != diff_main + "\n":
        raise GitStateUnreadable("diff_base_unreadable")
    return result[:-1]


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def _branch_paths(worktree: Path, base: str) -> list[str]:
    """Return paths changed on the branch relative to the gate's base.

    ``--no-renames`` keeps the listing independent of the user's
    ``diff.renames`` config: with rename detection on, ``--name-only``
    collapses a renamed pair to the new path alone, which would hide a
    deleted test path (a rename out of ``tests/``) and change the verdict.
    """
    output = _git_output(
        worktree, ["diff", "--name-only", "-z", "--no-renames", base, "HEAD"]
    )
    return [path for path in output.split("\0") if path]


def _regular_test_cache(worktree: Path, path: str) -> bool:
    """Check raw spelling before any path normalization or filesystem lookup."""
    if re.search(r"[\\\x00-\x1f\x7f-\x9f\ufffd]", path):
        return False
    parts = path.split("/")
    if len(parts) < 2 or any(part in ("", ".", "..") for part in parts):
        return False
    leaf = parts[-1]
    if parts[0] != ".pytest_cache" and not (
        parts[-2] == "__pycache__" and leaf.endswith(".pyc") and len(leaf) > 4
    ):
        return False

    # Anchor each lookup to the directory already checked, even if a parent
    # is replaced with a symlink between status and the final stat.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        directory = os.open(worktree, flags)
        try:
            for part in parts[:-1]:
                child = os.open(part, flags, dir_fd=directory)
                os.close(directory)
                directory = child
            return stat.S_ISREG(os.stat(leaf, dir_fd=directory, follow_symlinks=False).st_mode)
        finally:
            os.close(directory)
    except OSError:
        return False


def _evidence_status_clean(worktree: Path, status: str) -> bool:
    """Only complete `?? path<NUL>` records qualify. Refuse a rename before its second path."""
    start = 0
    while start < len(status):
        if not status.startswith("?? ", start):
            return False
        end = status.find("\0", start + 3)
        if end == -1 or not _regular_test_cache(worktree, status[start + 3:end]):
            return False
        start = end + 1
    return True


def _round_progress(
    worktree: Path, base: str, progress_base: str, handback: str,
    round_kind: str = "code",
) -> str | None:
    """Emit round-local telemetry; defer its acceptance predicate until old gates pass.

    Progress is separate from --round-base's docs-only exemption. Both ancestry
    edges and both metrics read the immutable graph through the as-written runner.
    The stdout record is JSON (including escaped first-line controls); paths are
    NUL-delimited numstat fields, never parsed as lines.
    """
    if not _BASE_ID.fullmatch(progress_base):
        return "round_progress_base_invalid"
    kind = _run_git(worktree, ["cat-file", "-t", progress_base])
    if (
        kind.returncode != 0 or kind.stdout.strip() != "commit"
        or _run_git(worktree, ["merge-base", "--is-ancestor", base, progress_base]).returncode != 0
        or _run_git(worktree, ["merge-base", "--is-ancestor", progress_base, "HEAD"]).returncode != 0
    ):
        return "round_progress_base_invalid"
    count = _git_output(worktree, ["rev-list", "--count", f"{progress_base}..HEAD"]).strip()
    if not re.fullmatch(r"[0-9]+", count):
        raise GitStateUnreadable("round progress count")
    numstat = _git_output(worktree, [
        "diff", "--numstat", "-z", "--no-renames", "--no-ext-diff",
        "--no-textconv", "--no-color", progress_base, "HEAD",
    ])
    files = additions = deletions = 0
    if numstat:
        if not numstat.endswith("\0"):
            raise GitStateUnreadable("round progress numstat")
        for entry in numstat[:-1].split("\0"):
            fields = entry.split("\t", 2)
            if len(fields) != 3 or not fields[2]:
                raise GitStateUnreadable("round progress numstat")
            a, d, _ = fields
            if (a, d) != ("-", "-") and not (
                re.fullmatch(r"[0-9]+", a) and re.fullmatch(r"[0-9]+", d)
            ):
                raise GitStateUnreadable("round progress numstat")
            files += 1
            if a != "-":
                additions += int(a)
                deletions += int(d)
    first = handback.splitlines()[0] if handback else ""
    sys.stdout.write("builder_return_check: round_progress " + json.dumps({
        "commits": int(count), "files": files, "additions": additions,
        "deletions": deletions, "first": first,
        "blocked_heading": bool(re.fullmatch(
            r" {0,3}#{1,6}[ \t](.*[ \t:])?BLOCKED(?:[ \t]+#+)?[ \t\r]*", first)),
    }, ensure_ascii=True) + "\n")
    declarations = [line for line in _mask_fenced_code(handback) if line.startswith("STATUS:")]
    if len(declarations) != 1 or not re.fullmatch(r"STATUS:[ \t]*(?:DONE|BLOCKED)[ \t]*", declarations[0]):
        return "round_handback_status_invalid"
    if declarations[0].split(":", 1)[1].strip() == "BLOCKED":
        return "round_handback_blocked"
    if re.fullmatch(r" {0,3}#{1,6}[ \t](.*[ \t:])?BLOCKED(?:[ \t]+#+)?[ \t\r]*", first):
        return "round_handback_blocked (first-line BLOCKED heading)"
    if int(count) == 0:
        if round_kind != "evidence-only":
            return "round_no_new_commit"
        if _git_output(worktree, ["rev-parse", "--verify", "HEAD"]) != progress_base + "\n":
            return "round_evidence_head_mismatch"
        status = _git_output(worktree, [
            "--no-optional-locks", "-c", "core.fsmonitor=false", "status",
            "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none",
        ])
        if not _evidence_status_clean(worktree, status):
            return "round_evidence_worktree_dirty"
    return None


def _finish_progress(refusal: str | None) -> int:
    if refusal is not None:
        sys.stderr.write(f"refuse_builder_return: {refusal}\n")
        return 2
    return 0


def _truncation_diff_pairs(
    worktree: Path, base: str
) -> list[tuple[str, list[str]]]:
    """Return display paths and pathspecs paired by Git for truncation scans."""
    output = _git_output(
        worktree,
        [
            "diff", "--name-status", "-z", "--no-ext-diff", "--no-textconv",
            "--no-color", "--find-renames", "--find-copies",
            "--find-copies-harder", base, "HEAD",
        ],
    )
    fields = output.split("\0")
    if fields[-1] == "":
        fields.pop()

    pairs: list[tuple[str, list[str]]] = []
    index = 0
    while index < len(fields):
        status = fields[index]
        index += 1
        path_count = 2 if status.startswith(("R", "C")) else 1
        if not status or index + path_count > len(fields):
            raise GitStateUnreadable("malformed git diff --name-status output")
        paths = fields[index:index + path_count]
        index += path_count
        pairs.append((paths[-1], paths))
    return pairs


_ELLIPSIS = "\u2026"
_MIN_TRUNCATION_PREFIX_LENGTH = 8


def _collapse_whitespace(text: str) -> str:
    """Collapse every run of whitespace to one space and strip both ends."""
    return " ".join(text.split())


def _truncates_removed_line(
    prefix: str, added_tail: str, removed_line: str
) -> bool:
    """Return whether an added line is cut at one of its ellipses.

    ``prefix`` is the text before one U+2026 of the added line (earlier
    ellipses included literally) and ``added_tail`` the text after it. The
    line is a truncation at that ellipsis when the prefix is a proper prefix
    of ``removed_line`` and either (a) the removed line goes on there with
    real text rather than the same ellipsis, or (b) the removed line goes on
    there with the same ellipsis, the added line ends at it, and the removed
    line carries more text past it. A shared ellipsis alone never exempts the
    line: the caller checks every ellipsis of the added line. Everything is
    compared with every whitespace run collapsed to one space.
    """
    prefix = _collapse_whitespace(prefix)
    removed_line = _collapse_whitespace(removed_line)
    if len(removed_line) <= len(prefix) or not removed_line.startswith(prefix):
        return False
    rest = removed_line[len(prefix):].lstrip()
    if not rest.startswith(_ELLIPSIS):
        return True
    removed_after = _collapse_whitespace(rest[len(_ELLIPSIS):])
    return not _collapse_whitespace(added_tail) and bool(removed_after)


def _truncated_ellipsis_lines(
    path: str, removed_lines: list[str], added_lines: list[str]
) -> list[str]:
    """Return added lines that truncate a removed line from the same hunk.

    Every U+2026 of an added line is checked, not only the first. At each one
    the line is a truncation per ``_truncates_removed_line`` (rule (a) or
    (b)); a line that keeps a pre-existing ellipsis and changes or drops text
    after it is not.
    """
    removed = [line.strip() for line in removed_lines]
    findings: list[str] = []
    for added_line in added_lines:
        stripped = added_line.strip()
        for index, char in enumerate(stripped):
            if char != _ELLIPSIS:
                continue
            prefix = stripped[:index]
            if len(_collapse_whitespace(prefix)) < _MIN_TRUNCATION_PREFIX_LENGTH:
                continue
            tail = stripped[index + 1:]
            if any(
                _truncates_removed_line(prefix, tail, removed_line)
                for removed_line in removed
            ):
                findings.append(f"{path} ({stripped})")
                break
    return findings


def _added_ellipsis_lines(worktree: Path, base: str) -> list[str]:
    r"""Return added lines that truncate removed lines with U+2026.

    Scans every file pair in the branch diff against the gate's base. A match
    requires the added and removed lines to share a hunk and the text before
    any ellipsis to be a non-trivial prefix of the removed line. Pinned
    ``git diff`` flags prevent config variance; explicit rename and copy
    detection keeps both sides of a moved file in the same diff.

    Raises ``GitStateUnreadable`` when git cannot be read; the caller refuses.
    """
    findings: list[str] = []
    for path, pathspecs in _truncation_diff_pairs(worktree, base):
        diff = _git_output(
            worktree,
            [
                "--literal-pathspecs", "diff", "--text", "--no-ext-diff",
                "--no-textconv", "--no-color", "--find-renames",
                "--find-copies", "--find-copies-harder", "--unified=0",
                base, "HEAD", "--", *pathspecs,
            ],
        )
        in_hunk = False
        removed_lines: list[str] = []
        added_lines: list[str] = []
        for raw_line in diff.split("\n"):
            line = raw_line.removesuffix("\r")
            if line.startswith("diff --git ") or line.startswith("@@"):
                if in_hunk:
                    findings.extend(
                        _truncated_ellipsis_lines(
                            path, removed_lines, added_lines
                        )
                    )
                in_hunk = line.startswith("@@")
                removed_lines = []
                added_lines = []
                continue
            if not in_hunk:
                continue
            if line.startswith("-"):
                removed_lines.append(line[1:])
            elif line.startswith("+"):
                added_lines.append(line[1:])
        if in_hunk:
            findings.extend(
                _truncated_ellipsis_lines(path, removed_lines, added_lines)
            )
    return findings


def _is_test_path(path: str) -> bool:
    pure = PurePosixPath(path)
    return (
        "tests" in pure.parts[:-1]
        or fnmatch.fnmatch(pure.name, "test_*.py")
        or fnmatch.fnmatch(pure.name, "*_test.py")
    )


_REGULAR_FILE_MODE = "100644"


def _docs_reader() -> object:
    """The review gate's docs rule: ``scripts/review_receipts.py`` as loaded.

    It is ``_guard_patterns_module()`` (the one loader) plus a shape check:
    ``DOCS_PATTERNS`` must be a non-empty tuple of non-empty strings. A
    reader that cannot be loaded, or any other ``DOCS_PATTERNS``, raises
    ``GuardPatternsUnreadable``; nothing falls back to a local docs rule.
    """
    reader = _guard_patterns_module()
    patterns = getattr(reader, "DOCS_PATTERNS", None)
    if (
        not isinstance(patterns, tuple)
        or not patterns
        or not all(isinstance(item, str) and item for item in patterns)
    ):
        raise GuardPatternsUnreadable(
            "DOCS_PATTERNS is not a non-empty tuple of strings"
        )
    return reader


def _is_docs_path(path: str, reader: object) -> bool:
    """Return whether ``path`` is docs to the review gate and not a test path.

    Docs are exactly what ``diff_tier`` counts: a ``reader.DOCS_PATTERNS``
    entry covers ``path`` under ``reader.pattern_match``, which is
    case-sensitive and segment by segment. Nothing is lowercased and no
    suffix list is kept here. ``reader`` comes from ``_docs_reader()``.
    """
    try:
        covered = any(
            reader.pattern_match(pattern, path) for pattern in reader.DOCS_PATTERNS
        )
    except Exception as error:  # a matcher that cannot answer refuses
        raise GuardPatternsUnreadable(f"{_one_line(error)} (pattern_match)") from None
    return (
        covered
        and not _is_test_path(path)
        and not _is_unchecked_non_python_test_path(path)
    )


_COMMIT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _round_base_refusal(worktree: Path, round_base: str) -> str | None:
    """Return ``round_base_not_ancestor (...)`` unless the round base holds.

    ``round_base`` is the HEAD ``lane-launch.sh`` recorded before the lane
    ran. It must be a full commit id that is HEAD or an ancestor of HEAD. A
    builder that rewrote history under it, or a launch that could not read
    HEAD (an empty value), leaves no round to judge, so the return is refused.
    Raises ``GitStateUnreadable`` when git cannot be run; the caller refuses.
    """
    if not _COMMIT_ID.fullmatch(round_base):
        return (
            f"round_base_not_ancestor ({round_base or '<empty>'}: "
            "not a full commit id)"
        )
    completed = _run_git(
        worktree, ["merge-base", "--is-ancestor", round_base, "HEAD"]
    )
    if completed.returncode == 0:
        return None
    detail = " ".join((completed.stderr or "").split())
    return (
        f"round_base_not_ancestor ({round_base}: not an ancestor of HEAD"
        + (f"; {detail}" if detail else "")
        + ")"
    )


def _round_docs_only(worktree: Path, round_base: str | None) -> bool:
    """Return whether the current round changed only regular documentation.

    The round is ``<round_base>..HEAD``: ``round_base`` is the HEAD the
    launcher recorded before the lane ran, and the caller has already
    refused one that is not an ancestor of HEAD (``_round_base_refusal``).
    No commit date enters the decision, so a backdated commit stays in the
    round. Without a round base there is no round and the answer is False
    (the whole-branch rule applies). Every changed entry must be an added,
    modified or deleted regular non-executable file (mode 100644) at a path
    ``review_receipts.DOCS_PATTERNS`` covers (``_is_docs_path``). The reader
    loads once, only when the round has entries to judge; a reader that
    cannot be loaded raises ``GuardPatternsUnreadable`` and the caller
    refuses, so the round is never docs-only by default.
    """
    if round_base is None:
        return False
    raw = _git_output(
        worktree,
        [
            "diff", "--raw", "-z", "--no-renames", "--no-ext-diff",
            "--no-textconv", "--no-color", round_base, "HEAD",
        ],
    )
    fields = raw.split("\0")
    if fields[-1] == "":
        fields.pop()
    if not fields:
        return False
    if len(fields) % 2:
        raise GitStateUnreadable("malformed git diff --raw output")
    reader = _docs_reader()
    for meta, path in zip(fields[0::2], fields[1::2]):
        parts = meta.lstrip(":").split()
        if len(parts) < 5:
            raise GitStateUnreadable("malformed git diff --raw output")
        old_mode, new_mode, status = parts[0], parts[1], parts[4]
        if status not in {"A", "M", "D"}:
            return False
        if status != "A" and old_mode != _REGULAR_FILE_MODE:
            return False
        if status != "D" and new_mode != _REGULAR_FILE_MODE:
            return False
        if not _is_docs_path(path, reader):
            return False
    return True


def _is_unchecked_non_python_test_path(path: str) -> bool:
    """Return whether ``path`` looks like a non-Python test."""
    pure = PurePosixPath(path)
    if pure.suffix.lower() in {".py", ".bak"} or _is_test_path(path):
        return False
    if any(part.lower() in {"test", "__tests__"} for part in pure.parts[:-1]):
        return True
    name = pure.name
    return bool(
        re.fullmatch(
            r"(?:test[-_].+|.+[-_]test|.+Test|.+\.(?:test|spec))\.[^.]+",
            name,
        )
        or pure.suffix.lower() == ".bats"
    )


@cache
def _launch_reader():
    path = Path(__file__).resolve().parents[2] / "scripts" / "lane_result.py"
    spec = importlib.util.spec_from_file_location("return_check_launch_inputs", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _snapshot_entries(snapshot: Path, *, strict: bool = False) -> dict[str, tuple[int, int]]:
    """Return the pre-launch snapshot: relative path -> (mtime_ns, size).

    The snapshot is the JSON object ``lane_result.py --snapshot-handback``
    writes before the lane runs. Anything else is unreadable.
    """
    try:
        data = (_launch_reader().read_protected_snapshot(snapshot) if strict
                else json.loads(snapshot.read_text(encoding="utf-8")))
    except (OSError, ValueError, UnicodeError) as error:
        reason = " ".join(str(error).split())
        raise HandbackUnreadable(f"{snapshot}: {reason}") from None
    if not isinstance(data, dict) or not all(
        isinstance(value, list)
        and len(value) == 2
        and all(type(item) is int for item in value)
        for value in data.values()
    ):
        raise HandbackUnreadable(f"{snapshot}: malformed hand-back snapshot")
    return {key: (value[0], value[1]) for key, value in data.items()}


def _read_lane_output(path: Path | None) -> str | None:
    """Return lane-output text, or None when it cannot supply a table."""
    if path is None:
        return None
    try:
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    if not text.strip():
        return None
    return text


def _read_handback(path: Path, snapshot: Path | None = None, *, strict: bool = False) -> str:
    try:
        if path.is_dir():
            # A lane directory is one logical hand-back: concatenate every
            # top-level *.md in lexical order rather than guessing a filename.
            files = (sorted(path / name for name in _launch_reader().strict_snapshot(path))
                     if strict else sorted(path.glob("*.md")))
            if snapshot is not None:
                # Only what this launch wrote: a non-empty top-level *.md that
                # the pre-launch snapshot lacks or recorded with another
                # mtime or size. A file an earlier launch left is never read,
                # so its table cannot vouch for this round.
                before = _snapshot_entries(snapshot, strict=strict)
                files = [
                    file
                    for file in files
                    if (stat := file.stat()).st_size > 0
                    and before.get(file.name) != (stat.st_mtime_ns, stat.st_size)
                ]
                if not files:
                    raise HandbackNotFresh(
                        f"{path}: no top-level *.md added or changed since "
                        f"the pre-launch snapshot {snapshot}"
                    )
            elif not files:
                raise HandbackUnreadable(f"{path}: no *.md files")
        else:
            files = [path]
        if strict:
            return "\n".join(
                _launch_reader().regular_bytes(file, 8 << 20).decode("utf-8")
                for file in files
            )
        return "\n".join(file.read_text(encoding="utf-8") for file in files)
    except (HandbackUnreadable, HandbackNotFresh):
        raise
    except (OSError, UnicodeError, ValueError) as error:
        reason = " ".join(str(error).split())
        raise HandbackUnreadable(reason) from None


_HANDBACK_DIR = re.compile(r"^(?P<row>.+)-r(?P<round>\d+)$")
_HANDBACK_FILE = re.compile(r"^handback-(?P<row>.+)\.md$")
_META_FILE = re.compile(r"^run-r(?P<round>\d+)\.meta$")


def _utc_timestamp(value: str) -> float:
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        raise HandbackUnreadable(f"invalid UTC round start: {value}") from None
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise HandbackUnreadable(f"invalid UTC round start: {value}")
    return parsed.timestamp()


def _utc_text(timestamp: float) -> str:
    return (
        datetime.fromtimestamp(timestamp, timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _meta_round_start(meta: Path) -> str:
    """Return the single ``started=`` value of a run meta file."""
    try:
        starts = [
            line.removeprefix("started=")
            for line in meta.read_text(encoding="utf-8").splitlines()
            if line.startswith("started=")
        ]
    except (OSError, UnicodeError) as error:
        reason = " ".join(str(error).split())
        raise HandbackUnreadable(f"{meta}: {reason}") from None
    if len(starts) != 1:
        raise HandbackUnreadable(f"{meta}: expected exactly one started=")
    return starts[0]


def check_handback_round(
    handback: Path,
    *,
    round_start: str | None = None,
    meta: Path | None = None,
    snapshot: Path | None = None,
    round_base: str | None = None,
) -> str | None:
    """Return a stale/identity refusal, or ``None`` when the hand-back passes.

    Named rule ``handback_directory_round``: ``--handback`` is either the
    canonical file ``handback/<row>-r<N>/handback-<row>.md`` or, as
    ``lane-launch.sh`` passes it, the lane directory ``handback/<row>-r<N>``
    itself. A directory is identity-checked by its own ``<row>-r<N>`` name and
    its ``handback`` parent exactly as a file's parent is. A round-bound
    hand-back (any of ``--round-start``, ``--meta``, ``--snapshot`` or
    ``--round-base`` given) must show it was written in this round: a file by
    its mtime against the round start, a directory only through
    ``--snapshot``, after which ``_read_handback`` reads just the files this
    launch added or changed. A start time cannot tell an earlier launch's
    file from this launch's in a shared directory, so a round-bound directory
    without a snapshot is unreadable, and so is ``--snapshot`` with a file.
    """
    if (
        round_start is None
        and meta is None
        and snapshot is None
        and round_base is None
    ):
        return None

    handback_is_dir = handback.is_dir()
    if snapshot is not None and not handback_is_dir:
        raise HandbackUnreadable(
            f"{handback}: --snapshot needs the hand-back directory"
        )
    lane_dir = handback if handback_is_dir else handback.parent
    lane_match = _HANDBACK_DIR.fullmatch(lane_dir.name)
    file_match = None if handback_is_dir else _HANDBACK_FILE.fullmatch(handback.name)
    if (
        lane_dir.parent.name != "handback"
        or lane_match is None
        or (not handback_is_dir and file_match is None)
    ):
        return f"handback_identity_mismatch ({handback})"

    row = lane_match.group("row")
    round_number = lane_match.group("round")
    if file_match is not None and file_match.group("row") != row:
        return f"handback_identity_mismatch ({handback})"

    if meta is not None:
        meta_match = _META_FILE.fullmatch(meta.name)
        if (
            meta_match is None
            or meta.parent.name != row
            or meta_match.group("round") != round_number
        ):
            return (
                f"handback_identity_mismatch ({handback}; meta={meta})"
            )
        round_start = _meta_round_start(meta)

    if handback_is_dir:
        if round_start is not None:
            _utc_timestamp(round_start)
        if snapshot is None:
            raise HandbackUnreadable(
                f"{handback}: a round-bound hand-back directory needs --snapshot"
            )
        return None
    if round_start is None:
        raise HandbackUnreadable("round start absent")
    start_timestamp = _utc_timestamp(round_start)
    try:
        file_timestamp = handback.stat().st_mtime
    except OSError as error:
        reason = " ".join(str(error).split())
        raise HandbackUnreadable(reason) from None
    if file_timestamp < start_timestamp:
        return (
            "handback_stale "
            f"(row={row} round={round_number} "
            f"file_mtime={_utc_text(file_timestamp)} "
            f"round_start={_utc_text(start_timestamp)})"
        )
    return None


_HEADER_NAMES = ("mutation", "red", "green")
_MUTATION_HEADER = re.compile(
    r"\b(?:mutat\w*|mutant|made wrong|what (?:was )?(?:made wrong|br(?:oke|oken)|changed)|injected (?:defect|fault|bug|error)|defect injected|fault injection)\b",
    re.IGNORECASE,
)
_RED_HEADER = re.compile(r"\bred\b", re.IGNORECASE)
_GREEN_HEADER = re.compile(r"\bgreen\b", re.IGNORECASE)
_NONZERO_EXIT_PATTERN = (
    r"(?<![\w-])(?:exit(?:\s+(?:code|status))?|rc|returncode)"
    r"\s*(?::|=|\s)\s*[1-9]\d*\b"
)
# A label before FAIL: must be a backticked result label (for example
# `RESULT` or `test output`), not any backticked span of prose.
_RESULT_LABEL_PATTERN = (
    r"`[^`\r\n]*\b(?:results?|outputs?|outcomes?|status)\b[^`\r\n]*`"
)
_FAIL_MARKER_PATTERN = (
    rf"(?:^|[\r\n]|<br\s*/?>|{_RESULT_LABEL_PATTERN}\s*(?:—|:))\s*`?"
    r"(?:FAIL:\s+|(?-i:FAIL) {2,})\S"
)
_VERBATIM_FAILURE_PATTERN = (
    r"\b(?-i:Failed):\s+\S"
    r"|\bDID NOT RAISE\b"
    r"|\bdiffer:\s+(?:byte|char)\b"
    r"|\bFiles\s+.+\s+and\s+.+\s+differ\b"
    r"|(?:^|[\r\n]|<br\s*/?>|\s)@@\s+-\d+(?:,\d+)?\s+\+\d+(?:,\d+)?\s+@@"
)
# Runner summaries that count as observed RED, beyond the pytest-style
# ``N failed`` (which already covers vitest ``Tests  1 failed``). A bare exit
# status is also observed RED, but never a failing assertion message (see
# red_message).
_BUN_FAIL_COUNT = r"(?:^|[\r\n]|<br\s*/?>)\s*`?[1-9]\d* fail\b"
_BUN_ASSERTION = r"\(\s*fail\s*\)\s+\S"
_SHELL_SUITE_FAIL_COUNT = (
    r"\bpassed=\d+\s+failed=[1-9]\d*\b|\bfailed=[1-9]\d*\s+passed=\d+\b"
)
_OBSERVED_RED = re.compile(
    # ``(?<!passed=)`` keeps the passed count of a shell suite summary
    # (``passed=2 failed=0``) from reading as "2 failed".
    r"\b(?<!passed=)[1-9]\d* (?:tests? )?(?:failed|failures?)\b"
    r"|(?-i:FAILED)\s+\S+"
    rf"|{_FAIL_MARKER_PATTERN}"
    r"|\bnot ok [1-9]\d*\b"
    rf"|{_NONZERO_EXIT_PATTERN}"
    r"|\bASSERTION FAILED\b"
    rf"|{_VERBATIM_FAILURE_PATTERN}"
    rf"|{_BUN_FAIL_COUNT}"
    rf"|{_SHELL_SUITE_FAIL_COUNT}",
    re.IGNORECASE,
)
_ASSERTION_MARKER = re.compile(
    # The ``E `` marker must sit at the start of the failure cell, after
    # ``<br>``, after a line break, or after the " — " separator, optionally inside a code span:
    # pytest prints collapsed
    # failures as either `E  text` (two spaces) or `E text` (one space), so
    # an unanchored capital E followed by a space would also swallow prose
    # tails like "1 failed in 0.1s — SOME CASE".
    r"AssertionError|assert |Error:|FAILED\s+\S+"
    r"|(?:(?<=<br>)|(?<=[\r\n])|(?<= — )|^)`?E {1,2}"
    rf"|{_BUN_ASSERTION}"
    r"|(?i:ASSERTION FAILED|"
    rf"{_FAIL_MARKER_PATTERN}|"
    r"\bnot ok [1-9]\d*\s+\S|"
    rf"{_VERBATIM_FAILURE_PATTERN})"
)
_SHELL_PROMPT = re.compile(r"^\s*[$+]\s+(.*)$")

# A runner's own whole-line failure summary. Each line of a normalized RED
# cell (split on a newline or the table's " / " joiner, stripped of spaces
# and of one pair of wrapping backticks) must fullmatch one form; every
# failure count is non-zero.
_PYTEST_ITEM = (
    r"\d+ (?:failed|passed|skipped|deselected|xfailed|xpassed|warnings?|errors?)"
)
_PYTEST_DURATION = r"\d+(?:\.\d+)?s(?: \(\d+:\d{2}:\d{2}\))?"
_RUNNER_SUMMARY_LINE = re.compile(
    r"(?:(={2,}) )?(?=[^\n]*\b[1-9]\d* (?:failed|errors?)\b)"
    rf"{_PYTEST_ITEM}(?:, {_PYTEST_ITEM})* in {_PYTEST_DURATION}(?(1) \1)"
    r"|RESULT: [1-9]\d* TESTS? FAILED"
    r"|[1-9]\d* (?:TEST|CHECK)(?:\(S\)|S)? FAILED"
    r"|[1-9]\d* tests?\(s\) failed"
    r"|\d+ assertions?, [1-9]\d* failures?"
)
_STATUS_FAILED_LINE = re.compile(r"[A-Za-z][\w .\-/\[\]():+]*: FAILED")
_EXIT_STATUS_LINE = re.compile(
    r"(?:exit|rc|returncode)(?: code| status)?[ =:]+[1-9]\d*"
)


def _cell_lines(cell: str) -> list[str]:
    """Return the lines of a normalized cell, unwrapped of paired backticks."""
    lines = []
    for piece in re.split(r"\n| / ", cell):
        line = piece.strip(" \t\r")
        if len(line) >= 2 and line.startswith("`") and line.endswith("`"):
            line = line[1:-1].strip(" \t")
        lines.append(line)
    return lines


def _has_runner_summary(cell: str) -> bool:
    return any(_RUNNER_SUMMARY_LINE.fullmatch(line) for line in _cell_lines(cell))


def _has_status_and_exit(cell: str) -> bool:
    lines = _cell_lines(cell)
    return any(_STATUS_FAILED_LINE.fullmatch(line) for line in lines) and any(
        _EXIT_STATUS_LINE.fullmatch(line) for line in lines
    )


def _runner_failure_evidence(cell: str) -> bool:
    return _has_runner_summary(cell) or _has_status_and_exit(cell)

_SEPARATOR_CELL = re.compile(r"^:?-{3,}:?$")
# Fence convention mirrors review_summary.py: list items may open a fence;
# a closing fence uses the same character at equal or greater length with
# no info string. Re-implemented here; this parser stays self-contained.
_FENCE_OPEN = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)])\s+)*(`{3,}|~{3,})(.*)$")
_FENCE_LINE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")

_GIT_GLOBAL_OPTIONS_WITH_ARGUMENT = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--exec-path",
    "--config-env",
}
_GIT_GLOBAL_OPTIONS_WITH_ATTACHED_ARGUMENT = ("-C", "-c")
_GIT_COMMIT_SHORT_OPTIONS_WITH_ARGUMENT = {"m", "F", "C", "c", "t"}
_GIT_COMMIT_SHORT_OPTIONS_WITH_OPTIONAL_ATTACHED_ARGUMENT = {"u", "S"}
_GIT_COMMIT_LONG_OPTIONS_WITH_ARGUMENT = {
    "--message",
    "--file",
    "--author",
    "--template",
    "--reuse-message",
    "--reedit-message",
    "--fixup",
    "--squash",
    "--date",
    "--cleanup",
    "--trailer",
    "--pathspec-from-file",
}
_SUDO_OPTIONS_WITH_ARGUMENT = {
    "-u",
    "--user",
    "-g",
    "--group",
    "-h",
    "--host",
    "-p",
    "--prompt",
    "-C",
    "--close-from",
    "-T",
    "--command-timeout",
    "-R",
    "--chroot",
    "-D",
    "--chdir",
    "-r",
    "--role",
    "-t",
    "--type",
}


def _git_commit_arguments(command_tokens: list[str]) -> list[str] | None:
    """Return commit arguments after consuming git's global options."""
    index = 1
    while index < len(command_tokens):
        token = command_tokens[index]
        if token == "--":
            index += 1
            break
        if token.lower() == "commit":
            return command_tokens[index + 1 :]
        if token in _GIT_GLOBAL_OPTIONS_WITH_ARGUMENT:
            index += 2
            continue
        if any(
            token.startswith(prefix) and token != prefix
            for prefix in _GIT_GLOBAL_OPTIONS_WITH_ATTACHED_ARGUMENT
        ) or any(
            token.startswith(option + "=")
            for option in _GIT_GLOBAL_OPTIONS_WITH_ARGUMENT
            if option.startswith("--")
        ):
            index += 1
            continue
        if token.startswith("-"):
            index += 1
            continue
        return None
    if index < len(command_tokens) and command_tokens[index].lower() == "commit":
        return command_tokens[index + 1 :]
    return None


def _commit_arguments_use_no_verify(arguments: list[str]) -> bool:
    """Return whether parsed git commit arguments bypass hooks."""
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token == "--":
            return False
        # `git commit --no-ve` is ambiguous with --no-verbose; --no-ver is
        # the shortest prefix Git 2.51 accepts uniquely for --no-verify.
        if token.lower() in {
            "--no-ver",
            "--no-veri",
            "--no-verif",
            "--no-verify",
        }:
            return True
        if token in _GIT_COMMIT_LONG_OPTIONS_WITH_ARGUMENT:
            index += 2
            continue
        if not token.startswith("-") or token == "-" or token.startswith("--"):
            index += 1
            continue

        cluster = token[1:]
        cluster_index = 0
        while cluster_index < len(cluster):
            option = cluster[cluster_index]
            if option == "n":
                return True
            if option in _GIT_COMMIT_SHORT_OPTIONS_WITH_ARGUMENT:
                if cluster_index + 1 == len(cluster):
                    index += 1
                break
            if option in _GIT_COMMIT_SHORT_OPTIONS_WITH_OPTIONAL_ATTACHED_ARGUMENT:
                if cluster_index + 1 < len(cluster):
                    break
            cluster_index += 1
        index += 1
    return False


def _strip_shell_comment(command: str) -> str:
    """Strip an unquoted shell comment that begins at a token boundary."""
    quote: str | None = None
    token_started = False
    index = 0
    while index < len(command):
        character = command[index]
        if quote is not None:
            if character == quote:
                quote = None
            elif character == "\\" and quote == '"':
                index += 1
        elif character == "\\":
            token_started = True
            index += 1
        elif character in {"'", '"'}:
            quote = character
            token_started = True
        elif character == "#" and not token_started:
            return command[:index]
        elif character.isspace() or character in ";&|":
            token_started = False
        else:
            token_started = True
        index += 1
    return command


def _git_command_tokens(segment: list[str]) -> list[str] | None:
    """Return a git invocation after recognized command wrappers."""
    index = 0
    while index < len(segment):
        while index < len(segment) and re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]*=.*", segment[index]
        ):
            index += 1
        if index >= len(segment):
            return None

        token = segment[index]
        command = token.rsplit("/", 1)[-1].lower()
        if command == "git":
            return segment[index:]
        if command == "env":
            index += 1
            while index < len(segment):
                option = segment[index]
                if option in {"-i", "--ignore-environment"}:
                    index += 1
                elif option in {"-u", "--unset"}:
                    index += 2
                elif option.startswith("--unset="):
                    index += 1
                else:
                    break
            continue
        if command == "sudo":
            index += 1
            while index < len(segment) and segment[index].startswith("-"):
                option = segment[index]
                if option == "--":
                    index += 1
                    break
                if option in _SUDO_OPTIONS_WITH_ARGUMENT:
                    index += 2
                else:
                    index += 1
            continue
        if command == "command":
            index += 1
            if index < len(segment) and segment[index] == "-p":
                index += 1
            if index < len(segment) and segment[index] == "--":
                index += 1
            continue
        if command in {"exec", "time", "xargs"}:
            index += 1
            continue
        if command == "nice":
            index += 1
            if index < len(segment) and segment[index] in {"-n", "--adjustment"}:
                index += 2
            elif index < len(segment) and (
                re.fullmatch(r"-\d+", segment[index])
                or segment[index].startswith(("-n", "--adjustment="))
            ):
                index += 1
            continue
        if command == "xcrun":
            index += 1
            if index < len(segment) and segment[index] == "--":
                index += 1
            continue
        return None
    return None


def _command_uses_no_verify(command: str) -> bool:
    """Return whether a shell command invokes ``git commit`` without hooks."""
    lexer = shlex.shlex(
        _strip_shell_comment(command), posix=True, punctuation_chars=";&|"
    )
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return False

    segment_start = 0
    for index in range(len(tokens) + 1):
        if index < len(tokens) and tokens[index] not in {";", "&&", "||", "|", "&"}:
            continue
        segment = tokens[segment_start:index]
        segment_start = index + 1
        command_tokens = _git_command_tokens(segment)
        if command_tokens is None:
            continue
        commit_arguments = _git_commit_arguments(command_tokens)
        if commit_arguments is not None and _commit_arguments_use_no_verify(
            commit_arguments
        ):
            return True
    return False


def _records_no_verify_commit(text: str) -> bool:
    """Return whether fenced or prompted evidence records a hook bypass."""
    fence: str | None = None
    continued: str | None = None
    for line in text.splitlines():
        prompt = _SHELL_PROMPT.match(line)
        if continued is not None:
            fragment = prompt.group(1) if prompt else line.strip()
            fragment = fragment.rstrip()
            keeps_going = fragment.endswith("\\")
            continued += " " + (fragment[:-1] if keeps_going else fragment)
            if not keeps_going:
                if _command_uses_no_verify(continued):
                    return True
                continued = None
            continue

        fence_match = (_FENCE_LINE if fence is not None else _FENCE_OPEN).match(line)
        if fence is not None:
            if (
                fence_match
                and fence_match.group(1)[0] == fence[0]
                and len(fence_match.group(1)) >= len(fence)
                and not fence_match.group(2).strip()
            ):
                fence = None
                continue
        elif fence_match and not (
            fence_match.group(1)[0] == "`" and "`" in fence_match.group(2)
        ):
            fence = fence_match.group(1)
            continue

        if fence is None and prompt is None:
            continue
        command = prompt.group(1) if prompt else line.strip()
        command = command.rstrip()
        keeps_going = command.endswith("\\")
        command = command[:-1] if keeps_going else command
        if keeps_going:
            continued = command
        elif _command_uses_no_verify(command):
            return True
    return False


def _mask_fenced_code(text: str) -> list[str]:
    """Return ``text`` as lines with fenced code replaced by empty strings.

    Line positions are preserved so a table wholly inside a fence is not
    present evidence. An unclosed fence masks through EOF.
    """
    lines: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        match = (_FENCE_LINE if fence is not None else _FENCE_OPEN).match(line)
        if fence is not None:
            if (
                match
                and match.group(1)[0] == fence[0]
                and len(match.group(1)) >= len(fence)
                and not match.group(2).strip()
            ):
                fence = None
            lines.append("")
        elif match and not (
            match.group(1)[0] == "`" and "`" in match.group(2)
        ):
            fence = match.group(1)
            lines.append("")
        else:
            lines.append(line)
    return lines


def _trim_table_cells(cells: list[str]) -> list[str]:
    if cells and not cells[0]:
        cells.pop(0)
    if cells and not cells[-1]:
        cells.pop()
    return cells


def _split_table_cells(text: str, *, code_aware: bool) -> list[str]:
    cells: list[str] = []
    start = 0
    index = 0
    code_ticks = 0
    remaining_runs: Counter[int] = Counter()
    if code_aware:
        for match in re.finditer(r"`+", text):
            remaining_runs[len(match.group())] += 1
    while index < len(text):
        if code_aware and text[index] == "`":
            run_end = index + 1
            while run_end < len(text) and text[run_end] == "`":
                run_end += 1
            run_length = run_end - index
            remaining_runs[run_length] -= 1
            if code_ticks == run_length:
                code_ticks = 0
            elif code_ticks == 0 and remaining_runs[run_length]:
                code_ticks = run_length
            index = run_end
            continue
        if code_ticks == 0 and text[index] == "\\":
            # A backslash escapes the next character: a pipe after an odd
            # run of backslashes is cell content, not a delimiter.
            index += 2
            continue
        if code_ticks == 0 and text[index] == "|":
            cells.append(text[start:index].strip())
            start = index + 1
        index += 1
    cells.append(text[start:].strip())
    return _trim_table_cells(cells)


def _table_cells(line: str, expected_columns: int | None = None) -> list[str]:
    text = line.strip()
    cells = _split_table_cells(text, code_aware=True)
    if expected_columns is not None and len(cells) != expected_columns:
        return _split_table_cells(text, code_aware=False)
    return cells


class MutationTableState(tuple):
    """State of mutation evidence tables in hand-back."""

    table_present: bool
    observed_red: bool
    red_message: bool
    guarded_condition: bool
    unrecognized_headers: list[str] | None

    def __new__(
        cls,
        table_present: bool,
        observed_red: bool,
        red_message: bool = False,
        guarded_condition: bool = False,
        unrecognized_headers: list[str] | None = None,
    ) -> MutationTableState:
        inst = super().__new__(cls, (table_present, observed_red))
        inst.table_present = table_present
        inst.observed_red = observed_red
        inst.red_message = red_message
        inst.guarded_condition = guarded_condition
        inst.unrecognized_headers = unrecognized_headers
        return inst


def _recognized_columns(header: list[str]) -> tuple[list[int], list[int], list[int]] | None:
    """Return mutation, RED, and GREEN columns when all three are distinct."""
    mutation_cols = [
        index for index, cell in enumerate(header) if _MUTATION_HEADER.search(cell)
    ]
    red_cols = [
        index for index, cell in enumerate(header) if _RED_HEADER.search(cell)
    ]
    green_cols = [
        index for index, cell in enumerate(header) if _GREEN_HEADER.search(cell)
    ]
    if not any(
        mutation != red and mutation != green and red != green
        for mutation in mutation_cols
        for red in red_cols
        for green in green_cols
    ):
        return None
    return mutation_cols, red_cols, green_cols


def _condition_column_index(header: list[str]) -> int | None:
    """Return the index of a ``guarded condition`` or ``condition`` column."""
    for column, cell in enumerate(header):
        if re.search(r"\bcondition\b", cell, re.IGNORECASE):
            return column
    return None


class _HTMLTableParser(HTMLParser):
    """Extract HTML tables outside code fences."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[tuple[list[str], list[list[str]]]] = []
        self._in_table = False
        self._current_headers: list[list[str]] = []
        self._current_rows: list[list[str]] = []
        self._current_row: list[str] | None = None
        self._current_cell: list[str] | None = None
        self._has_th = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._in_table = True
            self._current_headers = []
            self._current_rows = []
            self._current_row = None
            self._current_cell = None
        elif self._in_table and tag == "tr":
            self._current_row = []
            self._has_th = False
        elif self._in_table and tag in ("th", "td"):
            self._current_cell = []
            if tag == "th":
                self._has_th = True
        elif self._in_table and tag == "br" and self._current_cell is not None:
            self._current_cell.append("<br>")

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self._in_table:
            self._finish_table()
        elif self._in_table and tag in ("th", "td") and self._current_cell is not None:
            cell_text = "".join(self._current_cell).strip()
            if self._current_row is not None:
                self._current_row.append(cell_text)
            self._current_cell = None
        elif self._in_table and tag == "tr" and self._current_row is not None:
            if self._has_th:
                self._current_headers.append(self._current_row)
            else:
                self._current_rows.append(self._current_row)
            self._current_row = None

    def handle_data(self, data: str) -> None:
        if self._current_cell is not None:
            self._current_cell.append(data)

    def _finish_table(self) -> None:
        if self._current_headers or self._current_rows:
            if not self._current_headers and self._current_rows:
                headers = self._current_rows[0]
                rows = self._current_rows[1:]
            else:
                headers = next(
                    (
                        row
                        for row in self._current_headers
                        if _recognized_columns(row) is not None
                    ),
                    self._current_headers[0] if self._current_headers else [],
                )
                rows = self._current_rows
            self.tables.append((headers, rows))
        self._in_table = False

    def close(self) -> None:
        super().close()
        if self._in_table:
            self._finish_table()


def _extract_tables(text: str) -> list[tuple[list[str], list[list[str]]]]:
    """Extract unfenced Markdown and HTML tables as ``(header, rows)``."""
    lines = _mask_fenced_code(text)
    tables: list[tuple[list[str], list[list[str]]]] = []
    for index, line in enumerate(lines[:-1]):
        separator = _table_cells(lines[index + 1])
        header = _table_cells(line, len(separator))
        if not header:
            continue
        separator = _table_cells(lines[index + 1], len(header))
        if len(separator) != len(header) or not all(
            _SEPARATOR_CELL.fullmatch(cell) for cell in separator
        ):
            continue
        rows: list[list[str]] = []
        for body_line in lines[index + 2 :]:
            if "|" not in body_line:
                break
            rows.append(_table_cells(body_line, len(header)))
        tables.append((header, rows))

    html_parser = _HTMLTableParser()
    html_parser.feed("\n".join(lines))
    html_parser.close()
    tables.extend(html_parser.tables)
    return tables


def _normalize_evidence_cell(cell: str) -> str:
    """Normalize literal '\\n' and '<br>' to a line break inside an evidence cell."""
    normalized = cell.replace(r"\r\n", "\n").replace(r"\n", "\n")
    return re.sub(r"<br\s*/?>", "\n", normalized, flags=re.IGNORECASE)


def _row_observed_red(row: list[str], red_cols: list[int]) -> bool:
    """Whether any RED cell of ``row`` holds observed failure evidence."""
    return any(
        len(row) > red
        and (
            bool(_OBSERVED_RED.search(_normalize_evidence_cell(row[red])))
            or _runner_failure_evidence(_normalize_evidence_cell(row[red]))
        )
        for red in red_cols
    )

def _mutation_table_state(text: str) -> MutationTableState:
    """Return mutation-table evidence state for the strongest matching table."""
    tables = _extract_tables(text)
    if not tables:
        return MutationTableState(False, False)

    found_table_without_red = False
    best_observed_state: MutationTableState | None = None
    unrecognized_candidates: list[list[str]] = []

    for header, rows in tables:
        columns = _recognized_columns(header)
        if columns is None:
            unrecognized_candidates.append(header)
            continue

        _, red_cols, _ = columns
        observed_rows = [row for row in rows if _row_observed_red(row, red_cols)]
        if not observed_rows:
            found_table_without_red = True
            continue

        condition_col = _condition_column_index(header)
        red_message = all(
            any(
                len(row) > red
                and (
                    bool(_ASSERTION_MARKER.search(_normalize_evidence_cell(row[red])))
                    or _runner_failure_evidence(_normalize_evidence_cell(row[red]))
                )
                for red in red_cols
            )
            for row in observed_rows
        )
        guarded_condition = condition_col is not None and all(
            len(row) > condition_col and bool(row[condition_col].strip())
            for row in observed_rows
        )
        state = MutationTableState(
            True,
            True,
            red_message=red_message,
            guarded_condition=guarded_condition,
        )
        if red_message and guarded_condition:
            return state
        if best_observed_state is None or (
            red_message + guarded_condition
            > best_observed_state.red_message + best_observed_state.guarded_condition
        ):
            best_observed_state = state

    if best_observed_state is not None:
        return best_observed_state
    if found_table_without_red:
        return MutationTableState(True, False)

    best_candidate = unrecognized_candidates[0]
    for candidate in unrecognized_candidates:
        if any(
            _MUTATION_HEADER.search(cell)
            or _RED_HEADER.search(cell)
            or _GREEN_HEADER.search(cell)
            for cell in candidate
        ):
            best_candidate = candidate
            break
    return MutationTableState(
        False,
        False,
        unrecognized_headers=best_candidate,
    )

# The reviewed patches a hand-back carries: every entry directly in its
# directory whose name ends in `.patch`, plus each path a `REVIEWED-PATCH:`
# line declares (to the end of the line, so a name with whitespace is kept).
# Free text names no patch, so prose may mention any `.patch` path. The ok line
# is the one scripts/check-patched-tree.sh prints when the reviewed-patch gate
# passes the patch's bytes, matched as a whole line:
#
#   check-patched-tree: ok sha256=<64 hex> head=<40 hex> [base=<40 hex>] checks=<name>[,<name>...]
#
# Hex is lowercase; base= appears only when the gate ran with --base, once,
# between head= and checks=; a check name is [a-z_]+. The accepted Markdown
# wrappers: the line bare, or the line in one pair of backticks, either one
# optionally after a `- ` or `* ` list marker at the start of the line; trailing
# spaces or tabs are allowed. Anything else on the line (leading text or
# indentation, a field before or after, a second base=, a table cell, a
# blockquote) makes it no ok line.
_PATCH_SUFFIX = ".patch"
_REVIEWED_PATCH = re.compile(r"^REVIEWED-PATCH: (?P<path>.+?)\s*$", re.MULTILINE)
_PATCH_GATE_OK = re.compile(
    r"^(?:[-*] )?(?P<tick>`?)check-patched-tree: ok sha256=(?P<digest>[0-9a-f]{64}) "
    r"head=[0-9a-f]{40}(?: base=[0-9a-f]{40})? checks=[a-z_]+(?:,[a-z_]+)*(?P=tick)[ \t]*$",
    re.MULTILINE,
)


class FindingsRecordUnreadable(Exception):
    """The fix round's findings record cannot be read as one."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# Far above any real record; a larger file is not one.
_FINDINGS_RECORD_LIMIT = 8 << 20
_SIBLINGS_LINE = re.compile(r"\s*Siblings:\s*(?P<answer>\S.*?)\s*$")
# The brief's unfilled answer: scripts/mk-builder-brief.py renders
# `Siblings: ` + this text under each finding, and a test pins the two equal.
# A line that still carries it answers nothing, so it never counts.
SIBLINGS_PLACEHOLDER = (
    '<every other site of the same construct in the diff and the file\'s callers, '
    'or "none, searched: <pattern>">'
)


def _findings_record_count(path: Path) -> int:
    """The finding count of a findings record, opened without following a symlink.

    The record is a JSON object whose ``count`` is a positive integer and
    whose ``keys`` list holds exactly ``count`` distinct ``[file, line,
    description]`` entries (file a string or null, line a positive integer
    or null, description a string). Anything else raises
    ``FindingsRecordUnreadable``.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise FindingsRecordUnreadable(error.strerror or str(error)) from error
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise FindingsRecordUnreadable("not a regular file")
        chunks: list[bytes] = []
        size = 0
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            size += len(chunk)
            if size > _FINDINGS_RECORD_LIMIT:
                raise FindingsRecordUnreadable("larger than a findings record")
            chunks.append(chunk)
    except OSError as error:
        raise FindingsRecordUnreadable(error.strerror or str(error)) from error
    finally:
        os.close(fd)
    try:
        record = json.loads(b"".join(chunks).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise FindingsRecordUnreadable(f"not JSON: {error}") from error
    if not isinstance(record, dict):
        raise FindingsRecordUnreadable("not a JSON object")
    count = record.get("count")
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise FindingsRecordUnreadable(f"count={count!r} is not a positive integer")
    keys = record.get("keys")
    if not isinstance(keys, list) or len(keys) != count:
        raise FindingsRecordUnreadable(f"keys is not a list of {count} findings")
    seen: set[tuple[object, object, object]] = set()
    for position, key in enumerate(keys):
        if not (isinstance(key, list) and len(key) == 3):
            raise FindingsRecordUnreadable(f"keys[{position}] is not [file, line, description]")
        file, line, description = key
        line_ok = line is None or (isinstance(line, int) and not isinstance(line, bool) and line > 0)
        if not ((file is None or isinstance(file, str)) and line_ok and isinstance(description, str)):
            raise FindingsRecordUnreadable(f"keys[{position}] is not [file, line, description]")
        if (file, line, description) in seen:
            raise FindingsRecordUnreadable(f"keys[{position}] repeats a finding")
        seen.add((file, line, description))
    return count


def _sibling_line_count(text: str) -> int:
    """Logical lines outside fenced code whose first non-space text is ``Siblings:`` and an answer.

    The answer is the non-space text after ``Siblings:``; the brief's own
    unfilled ``SIBLINGS_PLACEHOLDER`` is not one.
    """
    count = 0
    for line in _mask_fenced_code(text):
        match = _SIBLINGS_LINE.match(line)
        if match is not None and match.group("answer") != SIBLINGS_PLACEHOLDER:
            count += 1
    return count


def _patch_digest(path: Path) -> str | None:
    """The sha256 of a regular file's bytes, opened without following a symlink; else None.

    ``O_NONBLOCK`` keeps a FIFO from stalling the open; it is then refused as
    not a regular file.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                return digest.hexdigest()
            digest.update(chunk)
    except OSError:
        return None
    finally:
        os.close(fd)


def _patch_gate_refusals(text: str, handback: Path) -> list[str]:
    """One ``return_check_patch_gate_missing`` per reviewed patch the gate line does not cover.

    The reviewed patches are the ``.patch`` entries directly in the
    hand-back's directory and the paths ``REVIEWED-PATCH:`` lines in ``text``
    declare (``~`` expanded; a relative path from the hand-back's directory).
    The sha256 of each one's bytes must be the digest of a
    ``check-patched-tree: ok`` line in the same text. A reviewed patch that is
    not a readable regular file refuses, and so does a hand-back directory
    that cannot be listed.
    """
    base = handback if handback.is_dir() else handback.parent
    passed = {match.group("digest") for match in _PATCH_GATE_OK.finditer(text)}
    refusals: list[str] = []
    patches: list[tuple[str, Path]] = []
    try:
        with os.scandir(base) as entries:
            listed = sorted(
                entry.name for entry in entries if entry.name.endswith(_PATCH_SUFFIX)
            )
    except OSError as error:
        refusals.append(
            f"return_check_patch_gate_missing (hand-back directory {base}: cannot "
            f"be listed ({error.strerror or error}), so its reviewed patches "
            "cannot be matched to gate lines)"
        )
    else:
        patches.extend((str(base / name), base / name) for name in listed)
    for match in _REVIEWED_PATCH.finditer(text):
        named = match.group("path")
        path = Path(os.path.expanduser(named))
        if not path.is_absolute():
            path = base / path
        patches.append((named, path))
    seen: set[str] = set()
    for named, path in patches:
        key = os.path.abspath(path)
        if key in seen:
            continue
        seen.add(key)
        digest = _patch_digest(path)
        if digest is None:
            refusals.append(
                f"return_check_patch_gate_missing ({named}: not a readable regular "
                f"file at {path}, so no gate line can be matched to it)"
            )
        elif digest not in passed:
            refusals.append(
                f"return_check_patch_gate_missing ({named} sha256={digest}: no "
                "`check-patched-tree: ok sha256=` line carries this digest; run "
                "scripts/check-patched-tree.sh <patch> <worktree> --scratch <dir> "
                "on the final patch and paste its ok line on a line of its own)"
            )
    return refusals


# --- Guard refusal inventory -------------------------------------------------
#
# Every refusal name a branch adds to a guard code file needs a mutation row
# whose guarded-condition cell names it, or an explicit exempt line. A name is
# a lowercase snake token with at least one underscore.
#
# A refusal site is a syntactic construct, found by tokenizing Python and by
# parsing shell, never by matching text: call-shaped text in a string, a
# comment, a docstring or a shell argument is not a site. A site counts when
# any physical line of its complete source extent is an added line of the
# whole-branch diff. Every site counts, several on one line included, and a
# site no literal names is printed as unnamed, never dropped.
#
# Python regions are read with `tokenize`; one that does not tokenize, or a
# site whose parentheses do not balance, refuses as git_state_unreadable
# (guard diff: <path>: tokenize: <reason>):
#   S1  a bare call of a NAME holding `refuse`, or fail, _fail, die or _die
#       (not after `.`, `def` or `class`);
#   S2  `raise`, a name or dotted name, then a call (no literal: unnamed);
#   S3  a bare print, sys.stdout.write or sys.stderr.write call whose first
#       string starts with a channel prefix (`refuse_builder_spawn: `,
#       `refused: `); without one it is not a site.
# The site is the call to its balanced `)`, with no line window; LITERALS are
# its string tokens in order (an f-string is one literal, its source text), and
# adjacent string tokens (implicit concatenation) are one literal.
# A Python region is a Python file (`.py`, or a python shebang) or, inside a
# shell file, the heredoc body of a command that runs Python with its program
# on stdin (no script, `-m` or `-c` operand before the heredoc), and the quoted
# `-c` operand of a command that runs Python (a static operand is its quote-removed
# value, adjacent quoted and unquoted fragments joined; an operand with an
# expansion is a region only when it is one whole quoted word). A command runs Python when its
# command word, after `env` with its assignments and options, has a python
# basename (`python`, `python3`, `/usr/bin/python3.12`) or is a parameter
# expansion whose name holds `PY` in any case (`"$PY_CMD"`, `${python}`). A
# `<<-` body has its leading tabs stripped first. Region lines keep their file
# line numbers. Any other heredoc body that is Python source (it parses; usage
# prose such as `2  refused (any token)` tokenizes but does not parse) and
# holds an S1-S3 site on an added line refuses as git_state_unreadable (guard
# diff: <path>:<line>: unclassified heredoc holds a refusal-shaped call).
#
# A shell file (`.sh`, or a bash or sh shebang) is parsed whole: quotes,
# comments, backslash continuations, heredoc bodies, command, process and
# arithmetic substitutions, groups, subshells, case arms, functions and the
# if, while, until, for and select keywords. A file that does not lex or nest
# (an unterminated quote, substitution or heredoc, an unbalanced group or
# keyword) refuses as git_state_unreadable (guard diff: <path>:<line>: shell:
# <reason>). Only the command word of a parsed simple command, after its
# assignments and redirections, is classified:
#   S4  a command word holding `refuse`, or die or fail, with a quoted
#       argument (a function definition is not a call). The site is the whole
#       simple command; its literals are its arguments that hold a quote, each
#       one word: its quoted and unquoted fragments joined, an expansion kept as
#       text that ends any name before it (so one before the name is unnamed);
#   S5  each `exit N` (N > 0) or `return 1`, paired with the nearest echo or
#       printf before it in the same command list, at most 8 logical lines
#       above it, that yields a name; with none that names, the nearest one in
#       reach makes it unnamed; with none in reach it is not a site. The pair
#       is read over the HEAD blob and counts when either command spans an
#       added line, so renaming only the message counts.
# A site's line is its first token's line: the call's name, the command word,
# or for S5 the message's command word.
#
# The name is taken from the first literal that yields one: strip
# one channel prefix, then one local prefix (the file's stem spelled with
# hyphens or with underscores, or a function the HEAD blob defines: a Python
# `def` or `async def`, a shell `name()` or `function name`), then read a name at the
# start followed by the literal's end, a colon, a space or a paren. No
# placeholder is stripped. A name is new when no removed line of the diff (any
# file) and no base blob of a scanned file holds it as a whole token.

_INVENTORY_NAME = r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+"
_NAME_AT_START = re.compile(rf"({_INVENTORY_NAME})(?=$|[: (])")
_CHANNEL_PREFIX = re.compile(r"refused?(?:_[a-z0-9]+)*: ")
_LOCAL_PREFIX = re.compile(r"([a-z][a-z0-9]*(?:[-_][a-z0-9]+)+): ")
_SHELL_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_IDENTIFIER_RUN = re.compile(r"[A-Za-z0-9_]+")
_PYTHON_HELPER = re.compile(r"[A-Za-z0-9_]*refuse[A-Za-z0-9_]*|_?fail|_?die")
_PYTHON_STREAMS = ("stdout", "stderr")
_PYTHON_STRING_GROUPS = {"FSTRING_START": "FSTRING_END", "TSTRING_START": "TSTRING_END"}
_PYTHON_DROPPED = frozenset(
    {tokenize.COMMENT, tokenize.NL, tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING}
)
_PYTHON_INTERPRETER = re.compile(r"python[0-9.]*")
_PYTHON_EXPANSION = re.compile(r'"?\$\{?([A-Za-z_][A-Za-z0-9_]*)')
_PYTHON_OPTIONS_WITH_ARGUMENT = frozenset({"-W", "-X", "-Q"})
_ENV_OPTIONS_WITH_ARGUMENT = frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"})
_DOUBLE_QUOTE_ESCAPE = re.compile(r'\\([\\"$`])')
_SHELL_HELPER_WORDS = frozenset({"die", "fail"})
_SHELL_MESSAGES = frozenset({"echo", "printf"})
_SHELL_EXIT_STATUS = re.compile(r"[1-9][0-9]*")
_SHELL_METACHARS = frozenset(" \t\n;&|()<>")
_SHELL_OPERATORS = (
    ";;&", ";;", ";&", "&&", "&>>", "&>", "||", "|&", "<<<", "<<-", "<<", "<&", "<>",
    ">>", ">&", ">|", ";", "&", "|", "(", ")", "<", ">",
)
_SHELL_REDIRECTS = frozenset(
    {"&>>", "&>", "<<<", "<<-", "<<", "<&", "<>", ">>", ">&", ">|", "<", ">"}
)
_SHELL_SEPARATORS = frozenset({";", "&", "&&", "||", "|", "|&"})
_SHELL_ARM_ENDS = frozenset({";;", ";&", ";;&"})
_SHELL_SPECIAL_PARAMETERS = frozenset("@*#?$!-")
_SHELL_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=")
_SHELL_EXPANSION_MARK = "\0"
_SHELL_FUNCTION = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(\)\s*\{", re.MULTILINE)
_PYTHON_FUNCTION = re.compile(r"^\s*def ([A-Za-z_][A-Za-z0-9_]*)\(", re.MULTILINE)
_SHEBANG_INTERPRETER = re.compile(
    r"(?<![A-Za-z0-9_])(?:python[0-9.]*|bash|sh)(?![A-Za-z0-9_])"
)
_HUNK_HEADER = re.compile(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_EXEMPT_LINE = re.compile(
    rf"MUTATION-EXEMPT: ({_INVENTORY_NAME}) (?:\u2014|--) (\S(?:.*\S)?)[ \t]*"
)
_INVENTORY_DIFF = (
    "diff", "--no-renames", "--unified=0", "--inter-hunk-context=0",
    "--no-ext-diff", "--no-textconv", "--no-color",
)
_MESSAGE_WINDOW = 8
_UNNAMED_WIDTH = 100
# A site the checker sees but cannot name.
_UNNAMED = ""
_DESIGN_BLOCK_PATH = Path(__file__).resolve().parent / "design_block.py"


class GuardPatternsUnreadable(Exception):
    """``review_receipts`` (``GUARD_PATTERNS`` or ``DOCS_PATTERNS``) is unreadable.

    The caller refuses ``guard_patterns_unreadable``.
    """

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _guard_patterns_module() -> object:
    """The ``scripts/review_receipts.py`` module, as ``design_block`` loads it.

    ``design_block._review_receipts()`` is the one loader: it refuses unless
    ``GUARD_PATTERNS`` is a non-empty tuple of strings and ``pattern_match``
    is callable. Any failure, loading ``design_block.py`` itself included,
    raises ``GuardPatternsUnreadable``; nothing falls back to an empty set.
    """
    try:
        spec = importlib.util.spec_from_file_location(
            "builder_return_check_design_block", _DESIGN_BLOCK_PATH
        )
        if spec is None or spec.loader is None:
            raise GuardPatternsUnreadable(f"{_DESIGN_BLOCK_PATH}: no module loader")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module._review_receipts()
    except GuardPatternsUnreadable:
        raise
    except Exception as error:  # any load failure refuses
        raise GuardPatternsUnreadable(_one_line(error) or type(error).__name__) from None


def _guard_covers(module: object, path: str) -> bool:
    """Whether a ``GUARD_PATTERNS`` entry covers ``path`` (as ``guard_match``, casefolded)."""
    folded = path.casefold()
    try:
        return any(
            module.pattern_match(pattern.casefold(), folded)
            for pattern in module.GUARD_PATTERNS
        )
    except Exception as error:  # a matcher that cannot answer refuses
        raise GuardPatternsUnreadable(f"{_one_line(error)} (pattern_match)") from None


def _inventory_candidate(path: str) -> bool:
    """Could ``path`` be a guard code file: Python, shell or suffixless, not a test or fixture."""
    pure = PurePosixPath(path)
    return (
        pure.suffix in {".py", ".sh", ""}
        and not _is_test_path(path)
        and not _is_unchecked_non_python_test_path(path)
        and not fnmatch.fnmatchcase(pure.name, "test-*.py")
        and not fnmatch.fnmatchcase(pure.name, "*-test.py")
        and "fixtures" not in pure.parts[:-1]
    )


def _names_an_interpreter(text: str) -> bool:
    """Whether the first line is a shebang naming python, bash or sh."""
    first = text.split("\n", 1)[0]
    return first.startswith("#!") and bool(_SHEBANG_INTERPRETER.search(first))


def _guard_git(worktree: Path, args: list[str]) -> str:
    try:
        return _git_output(worktree, args)
    except GitStateUnreadable as error:
        raise GitStateUnreadable(f"guard diff: {error.reason}") from None


def _changed_entries(worktree: Path, base: str) -> list[tuple[str, str]]:
    """``(status, path)`` for every path the branch changed, renames off."""
    output = _guard_git(
        worktree, ["diff", "--name-status", "-z", "--no-renames", base, "HEAD"]
    )
    fields = output.split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    if len(fields) % 2:
        raise GitStateUnreadable(f"guard diff: {base}: malformed name-status output")
    return list(zip(fields[0::2], fields[1::2]))


def _blob_text(worktree: Path, revision: str, path: str) -> str:
    return _guard_git(worktree, ["cat-file", "blob", f"{revision}:{path}"])


def _removed_line_tokens(worktree: Path, base: str) -> set[str]:
    """Every identifier token on a removed line of the whole branch diff.

    Read leniently: a line this cannot place only leaves a token out, which
    makes more names new, never fewer.
    """
    diff = _guard_git(worktree, [*_INVENTORY_DIFF, base, "HEAD"])
    tokens: set[str] = set()
    in_hunk = False
    for raw_line in diff.split("\n"):
        line = raw_line.removesuffix("\r")
        if line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("-"):
            tokens.update(_IDENTIFIER_RUN.findall(line[1:]))
    return tokens


def _guard_file_hunks(
    worktree: Path, base: str, path: str
) -> list[list[tuple[int, str]]]:
    """The added lines of one scanned file, per hunk, as ``(line at HEAD, text)``.

    Parsed strictly: a binary marker, a hunk header that does not parse, a
    line a hunk cannot hold, or a hunk shorter than its header says raises
    ``GitStateUnreadable``.
    """
    diff = _guard_git(
        worktree, ["--literal-pathspecs", *_INVENTORY_DIFF, base, "HEAD", "--", path]
    )
    lines = diff.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    hunks: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] | None = None
    old_left = new_left = line_number = 0
    for raw_line in lines:
        line = raw_line.removesuffix("\r")
        if old_left or new_left:
            if line.startswith("+") and new_left:
                current.append((line_number, line[1:]))
                line_number += 1
                new_left -= 1
            elif line.startswith("-") and old_left:
                old_left -= 1
            elif not line.startswith("\\"):
                raise GitStateUnreadable(f"guard diff: {path}: malformed hunk line")
            continue
        if line.startswith("\\") and current is not None:
            continue
        if line.startswith("@@"):
            header = _HUNK_HEADER.match(line)
            if header is None:
                raise GitStateUnreadable(f"guard diff: {path}: malformed hunk header")
            old_left = 1 if header.group(1) is None else int(header.group(1))
            line_number = int(header.group(2))
            new_left = 1 if header.group(3) is None else int(header.group(3))
            current = []
            hunks.append(current)
            continue
        if line.startswith("diff --git "):
            current = None
            continue
        if current is None:
            if line.startswith("Binary files ") or line == "GIT binary patch":
                raise GitStateUnreadable(f"guard diff: {path}: binary")
            continue
        raise GitStateUnreadable(f"guard diff: {path}: malformed line after a hunk")
    if old_left or new_left:
        raise GitStateUnreadable(f"guard diff: {path}: truncated hunk")
    return hunks


def _literal_name(literal: str, local: frozenset[str]) -> str | None:
    """The name one literal yields after the channel and local prefix strips, or None."""
    text = literal
    prefix = _CHANNEL_PREFIX.match(text)
    if prefix is not None:
        text = text[prefix.end() :]
    local_prefix = _LOCAL_PREFIX.match(text)
    if local_prefix is not None and local_prefix.group(1) in local:
        text = text[local_prefix.end() :]
    name = _NAME_AT_START.match(text)
    return name.group(1) if name is not None else None


def _first_name(literals: list[str], local: frozenset[str]) -> str:
    for literal in literals:
        name = _literal_name(literal, local)
        if name is not None:
            return name
    return _UNNAMED


def _is_python_file(path: str, head_text: str) -> bool:
    """A ``.py`` file, or a suffixless one whose shebang names python."""
    suffix = PurePosixPath(path).suffix
    if suffix:
        return suffix == ".py"
    first = head_text.split("\n", 1)[0]
    match = _SHEBANG_INTERPRETER.search(first) if first.startswith("#!") else None
    return match is not None and match.group(0).startswith("python")


# --- Python regions: S1-S3 ------------------------------------------------------


def _tokenize_reason(error: Exception, first_line: int) -> str:
    """One line naming why ``tokenize`` refused a region, with its file line when known."""
    message = _one_line(error.args[0]) if error.args else ""
    line = getattr(error, "lineno", None)
    if line is None and len(error.args) > 1 and isinstance(error.args[1], tuple):
        line = error.args[1][0] if error.args[1] else None
    reason = message or type(error).__name__
    return f"{reason} (line {line + first_line - 1})" if isinstance(line, int) else reason


def _source_span(lines: list[str], start: tuple[int, int], end: tuple[int, int]) -> str:
    (first, first_col), (last, last_col) = start, end
    if first == last:
        return lines[first - 1][first_col:last_col]
    middle = "".join(lines[first : last - 1])
    return lines[first - 1][first_col:] + middle + lines[last - 1][:last_col]


def _python_tokens(
    path: str, text: str, first_line: int = 1
) -> list[tuple[str, str, int, int]]:
    """The significant tokens of a Python region: ``(kind, text, first line, last line)``.

    ``first_line`` is the file line the region starts on, so a heredoc body's
    tokens carry file line numbers. Comments, non-logical newlines, indents
    and dedents are dropped. An f-string (or t-string), with everything inside
    it, is one ``string`` token holding its source text. A region that does
    not tokenize raises ``GitStateUnreadable``.
    """
    shift = first_line - 1
    lines = io.StringIO(text).readlines()
    try:
        raw = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except Exception as error:  # any tokenize failure refuses
        raise GitStateUnreadable(
            f"guard diff: {path}: tokenize: {_tokenize_reason(error, first_line)}"
        ) from None
    tokens: list[tuple[str, str, int, int]] = []
    groups: list[str] = []
    group_start = (0, 0)
    for token in raw:
        name = tokenize.tok_name.get(token.type, "")
        if name in _PYTHON_STRING_GROUPS:
            if not groups:
                group_start = token.start
            groups.append(_PYTHON_STRING_GROUPS[name])
            continue
        if groups:
            if name == groups[-1]:
                groups.pop()
                if not groups:
                    source = _source_span(lines, group_start, token.end)
                    tokens.append(
                        ("string", source, group_start[0] + shift, token.end[0] + shift)
                    )
            continue
        if token.type in _PYTHON_DROPPED:
            continue
        kind = {tokenize.NAME: "name", tokenize.OP: "op", tokenize.STRING: "string"}.get(
            token.type, "other"
        )
        tokens.append((kind, token.string, token.start[0] + shift, token.end[0] + shift))
    return tokens


def _python_definitions(tokens: list[tuple[str, str, int, int]]) -> frozenset[str]:
    """Every name a `def` (an `async def` included) defines in a tokenized Python region."""
    return frozenset(
        tokens[at + 1][1]
        for at in range(len(tokens) - 1)
        if tokens[at][0] == "name" and tokens[at][1] == "def" and tokens[at + 1][0] == "name"
    )


def _string_body(source: str) -> str:
    """The text between a string literal's quotes, its prefix letters dropped."""
    body = source.lstrip("rRbBuUfFtT")
    quote = body[:3] if body[:3] in ('"""', "'''") else body[:1]
    if not quote or len(body) < 2 * len(quote):
        return ""
    return body[len(quote) : -len(quote)]


def _python_site_open(
    tokens: list[tuple[str, str, int, int]], index: int
) -> tuple[str, int] | None:
    """``(kind, index of the opening paren)`` when ``tokens[index]`` starts an S1-S3 site."""

    def is_op(at: int, text: str) -> bool:
        return at < len(tokens) and tokens[at][0] == "op" and tokens[at][1] == text

    def is_name(at: int) -> bool:
        return at < len(tokens) and tokens[at][0] == "name"

    before = tokens[index - 1] if index else None
    bare = before is None or not (
        (before[0] == "op" and before[1] == ".")
        or (before[0] == "name" and before[1] in ("def", "class"))
    )
    text = tokens[index][1]
    if _PYTHON_HELPER.fullmatch(text):
        return ("call", index + 1) if bare and is_op(index + 1, "(") else None
    if text == "raise":
        at = index + 1
        if not is_name(at):
            return None
        at += 1
        while is_op(at, ".") and is_name(at + 1):
            at += 2
        return ("raise", at) if is_op(at, "(") else None
    if text == "print":
        return ("channel", index + 1) if bare and is_op(index + 1, "(") else None
    if (
        text == "sys"
        and bare
        and is_op(index + 1, ".")
        and is_name(index + 2)
        and tokens[index + 2][1] in _PYTHON_STREAMS
        and is_op(index + 3, ".")
        and is_name(index + 4)
        and tokens[index + 4][1] == "write"
        and is_op(index + 5, "(")
    ):
        return "channel", index + 5
    return None


def _python_close(tokens: list[tuple[str, str, int, int]], open_index: int) -> int | None:
    """The index of the ``)`` that balances ``tokens[open_index]``, or None."""
    depth = 0
    for at in range(open_index, len(tokens)):
        kind, text, _, _ = tokens[at]
        if kind != "op":
            continue
        if text == "(":
            depth += 1
        elif text == ")":
            depth -= 1
            if depth == 0:
                return at
    return None


def _python_site_name(kind: str, literals: list[str], local: frozenset[str]) -> str | None:
    """An S1-S3 site's name, ``_UNNAMED``, or None (an S3 call without a channel prefix)."""
    if kind == "channel":
        if not literals or _CHANNEL_PREFIX.match(literals[0]) is None:
            return None
        return _literal_name(literals[0], local) or _UNNAMED
    return _first_name(literals, local)


def _python_sites(
    path: str,
    tokens: list[tuple[str, str, int, int]],
    added_numbers: set[int],
    local: frozenset[str],
) -> list[tuple[int, str]]:
    """``(site line, name or _UNNAMED)`` for every S1-S3 site with an added line in its call."""
    sites: list[tuple[int, str]] = []
    for index, (kind, _, first, _) in enumerate(tokens):
        if kind != "name":
            continue
        opened = _python_site_open(tokens, index)
        if opened is None:
            continue
        site_kind, open_index = opened
        close = _python_close(tokens, open_index)
        if close is None:
            raise GitStateUnreadable(f"guard diff: {path}:{first}: tokenize: unbalanced call")
        if not any(line in added_numbers for line in range(first, tokens[close][3] + 1)):
            continue
        literals: list[str] = []
        for at in range(open_index + 1, close + 1):
            if tokens[at][0] != "string":
                continue
            if tokens[at - 1][0] == "string" and at - 1 > open_index:
                literals[-1] += _string_body(tokens[at][1])
            else:
                literals.append(_string_body(tokens[at][1]))
        site = _python_site_name(site_kind, literals, local)
        if site is not None:
            sites.append((first, site))
    return sites


# --- Shell: a lexer and parser for command position -------------------------------


class _ShellUnreadable(Exception):
    """The shell source does not lex or nest; ``offset`` is where that was found."""

    def __init__(self, offset: int, reason: str) -> None:
        super().__init__(reason)
        self.offset = offset
        self.reason = reason


class _ShellWord:
    """One shell word: its span, its source text, its quoted parts and its literal value.

    ``quoted`` holds ``(text, offset of text, quote)`` for each quoted part in
    order; ``literal`` is the word with quotes removed, or None when the word
    holds an expansion or a substitution. ``static`` is the whole word's
    fragments joined in order: quoted text as written between its quotes,
    unquoted characters, and a NUL for each unquoted expansion or
    substitution, so a name never reads across one.
    """

    __slots__ = ("start", "end", "raw", "quoted", "literal", "static")

    def __init__(
        self,
        start: int,
        end: int,
        raw: str,
        quoted: list[tuple[str, int, str]],
        literal: str | None,
        static: str = "",
    ) -> None:
        self.start = start
        self.end = end
        self.raw = raw
        self.quoted = quoted
        self.literal = literal
        self.static = static


class _Heredoc:
    """A here-document: its delimiter and, once read, its body's offsets."""

    __slots__ = ("delimiter", "strip_tabs", "start", "end")

    def __init__(self, delimiter: str, strip_tabs: bool) -> None:
        self.delimiter = delimiter
        self.strip_tabs = strip_tabs
        self.start = self.end = 0


class _ShellCommand:
    """A parsed simple command: its span, its words (command word first), list and heredocs.

    Assignments and redirections are in the span but not in ``words``.
    """

    __slots__ = ("start", "end", "words", "list_id", "heredocs")

    def __init__(self, start: int, list_id: int) -> None:
        self.start = start
        self.end = start
        self.words: list[_ShellWord] = []
        self.list_id = list_id
        self.heredocs: list[_Heredoc] = []


class _ShellParser:
    """Parses one shell source into its simple commands.

    One parser state names command position, so a command word after `then`,
    `do`, a pipe, a list operator, a group, a subshell, a substitution or a
    case arm is found by the same rule. Each compound body (a group, a
    subshell, a substitution, an if, loop or case arm body) is its own command
    list. ``joined`` holds the offset of every newline a backslash continuation
    removed. A source that does not lex or nest raises ``_ShellUnreadable``.
    """

    def __init__(self, text: str) -> None:
        self.text = text
        self.size = len(text)
        self.pos = 0
        self.commands: list[_ShellCommand] = []
        self.pending: list[_Heredoc] = []
        self.joined: set[int] = set()
        self.closers: list[str] = []
        self.lists = 0
        self.functions: list[str] = []

    def fail(self, reason: str, at: int | None = None) -> None:
        raise _ShellUnreadable(self.pos if at is None else at, reason)

    def new_list(self) -> int:
        self.lists += 1
        return self.lists

    def skip_blanks(self) -> None:
        text = self.text
        while self.pos < self.size:
            char = text[self.pos]
            if char in " \t":
                self.pos += 1
            elif char == "\\" and text.startswith("\n", self.pos + 1):
                self.joined.add(self.pos + 1)
                self.pos += 2
            else:
                return

    def token(self) -> tuple[str, object, int]:
        """The next ``(kind, value, offset)``: eof, newline, op or word."""
        text = self.text
        while True:
            self.skip_blanks()
            if self.pos >= self.size:
                return "eof", None, self.pos
            if text[self.pos] != "#":
                break
            end = text.find("\n", self.pos)
            self.pos = self.size if end < 0 else end
        start = self.pos
        char = text[start]
        if char == "\n":
            self.pos += 1
            self.read_heredocs()
            return "newline", None, start
        if char == "`" and self.closers and self.closers[-1] == "`":
            self.pos += 1
            return "op", "`", start
        if not (char in "<>" and text.startswith("(", start + 1)):
            for operator in _SHELL_OPERATORS:
                if text.startswith(operator, start):
                    self.pos += len(operator)
                    return "op", operator, start
        word = self.read_word()
        if word.end == start:
            self.fail(f"unexpected {char!r}", start)
        if (
            word.raw.isdigit()
            and self.pos < self.size
            and text[self.pos] in "<>"
            and not text.startswith("(", self.pos + 1)
        ):
            for operator in _SHELL_OPERATORS:
                if operator in _SHELL_REDIRECTS and text.startswith(operator, self.pos):
                    self.pos += len(operator)
                    return "op", operator, start
        return "word", word, start

    def read_word(self) -> _ShellWord:
        text = self.text
        start = self.pos
        quoted: list[tuple[str, int, str]] = []
        parts: list[str] = []
        pieces: list[str] = []
        literal = True
        while self.pos < self.size:
            char = text[self.pos]
            if char in "<>" and text.startswith("(", self.pos + 1):
                self.pos = self.parse(self.pos + 2, ")")
                literal = False
                pieces.append(_SHELL_EXPANSION_MARK)
                continue
            if char in _SHELL_METACHARS:
                break
            if char == "`":
                if self.closers and self.closers[-1] == "`":
                    break
                self.pos = self.parse(self.pos + 1, "`")
                literal = False
                pieces.append(_SHELL_EXPANSION_MARK)
                continue
            if char == "\\":
                if text.startswith("\n", self.pos + 1):
                    self.joined.add(self.pos + 1)
                else:
                    parts.append(text[self.pos + 1 : self.pos + 2])
                    pieces.append(text[self.pos + 1 : self.pos + 2])
                self.pos += 2
                continue
            if char == "'":
                end = text.find("'", self.pos + 1)
                if end < 0:
                    self.fail("unterminated single quote")
                quoted.append((text[self.pos + 1 : end], self.pos + 1, "'"))
                parts.append(text[self.pos + 1 : end])
                pieces.append(text[self.pos + 1 : end])
                self.pos = end + 1
                continue
            if char == '"':
                opened = self.pos  # a substitution inside moves self.pos
                end, dynamic = self.read_double(opened + 1)
                quoted.append((text[opened + 1 : end], opened + 1, '"'))
                parts.append(_DOUBLE_QUOTE_ESCAPE.sub(r"\1", text[opened + 1 : end]))
                pieces.append(text[opened + 1 : end])
                literal = literal and not dynamic
                self.pos = end + 1
                continue
            if char == "$":
                following = text[self.pos + 1 : self.pos + 2]
                if following == "'":
                    end = self.ansi_end(self.pos + 2)
                    quoted.append((text[self.pos + 2 : end], self.pos + 2, "'"))
                    parts.append(text[self.pos + 2 : end])
                    pieces.append(text[self.pos + 2 : end])
                    self.pos = end + 1
                    continue
                if following == '"':
                    self.pos += 1
                    continue
                self.pos = self.expansion_end(self.pos, False)
                literal = False
                pieces.append(_SHELL_EXPANSION_MARK)
                continue
            if (
                char == "="
                and text.startswith("(", self.pos + 1)
                and _SHELL_ASSIGNMENT.fullmatch(text[start : self.pos + 1])
            ):
                self.pos = self.array_end(self.pos + 1)
                literal = False
                pieces.append(_SHELL_EXPANSION_MARK)
                continue
            parts.append(char)
            pieces.append(char)
            self.pos += 1
        return _ShellWord(
            start,
            self.pos,
            text[start : self.pos],
            quoted,
            "".join(parts) if literal else None,
            "".join(pieces),
        )

    def read_double(self, at: int) -> tuple[int, bool]:
        """From just inside a double quote: (offset of the closing quote, holds an expansion)."""
        text = self.text
        opened = at - 1
        dynamic = False
        while at < self.size:
            char = text[at]
            if char == '"':
                return at, dynamic
            if char == "\\":
                if text.startswith("\n", at + 1):
                    self.joined.add(at + 1)
                at += 2
                continue
            if char == "$":
                following = text[at + 1 : at + 2]
                if following in ("(", "{"):
                    at = self.expansion_end(at, True)
                    dynamic = True
                    continue
                if following and (following.isalnum() or following in "_@*#?$!-"):
                    dynamic = True
            elif char == "`":
                at = self.parse(at + 1, "`")
                dynamic = True
                continue
            at += 1
        self.fail("unterminated double quote", opened)
        return at, dynamic

    def ansi_end(self, at: int) -> int:
        text = self.text
        opened = at - 2
        while at < self.size:
            if text[at] == "\\":
                at += 2
                continue
            if text[at] == "'":
                return at
            at += 1
        self.fail("unterminated $' quote", opened)
        return at

    def expansion_end(self, at: int, in_double: bool) -> int:
        """The offset just past the expansion or substitution whose `$` is at ``at``."""
        text = self.text
        following = text[at + 1 : at + 2]
        if following == "(":
            if text.startswith("((", at + 1):
                return self.arith_end(at + 3)
            return self.parse(at + 2, ")")
        if following == "{":
            return self.brace_end(at + 2, in_double)
        if following.isdigit() or (following and following in _SHELL_SPECIAL_PARAMETERS):
            return at + 2
        end = at + 1
        while end < self.size and (text[end].isalnum() or text[end] == "_"):
            end += 1
        return end

    def arith_end(self, at: int) -> int:
        """From just inside `((`: the offset just past the balancing `))`."""
        text = self.text
        opened = at - 2
        depth = 2
        while at < self.size:
            char = text[at]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    return at + 1
            at += 1
        self.fail("unterminated arithmetic", opened)
        return at

    def brace_end(self, at: int, in_double: bool) -> int:
        """From just inside `${`: the offset just past its closing brace."""
        text = self.text
        opened = at - 2
        depth = 1
        while at < self.size:
            char = text[at]
            if char == "\\":
                at += 2
                continue
            if char == "}":
                depth -= 1
                if depth == 0:
                    return at + 1
            elif char == "{":
                depth += 1
            elif char == "$" and text[at + 1 : at + 2] in ("(", "{"):
                at = self.expansion_end(at, in_double)
                continue
            elif char == '"':
                at = self.read_double(at + 1)[0] + 1
                continue
            elif char == "'" and not in_double:
                end = text.find("'", at + 1)
                if end < 0:
                    self.fail("unterminated single quote", at)
                at = end + 1
                continue
            elif char == "`":
                at = self.parse(at + 1, "`")
                continue
            at += 1
        self.fail("unterminated parameter expansion", opened)
        return at

    def array_end(self, at: int) -> int:
        """From the `(` of an array assignment: the offset just past its `)`."""
        text = self.text
        opened = at
        depth = 0
        while at < self.size:
            char = text[at]
            if char == "\\":
                at += 2
                continue
            if char == "'":
                end = text.find("'", at + 1)
                if end < 0:
                    self.fail("unterminated single quote", at)
                at = end + 1
                continue
            if char == '"':
                at = self.read_double(at + 1)[0] + 1
                continue
            if char == "$" and text[at + 1 : at + 2] in ("(", "{"):
                at = self.expansion_end(at, False)
                continue
            if char == "`":
                at = self.parse(at + 1, "`")
                continue
            if char == "#" and text[at - 1] in " \t\n(":
                end = text.find("\n", at)
                at = self.size if end < 0 else end
                continue
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    return at + 1
            at += 1
        self.fail("unterminated array assignment", opened)
        return at

    def read_heredocs(self) -> None:
        """Read every pending here-document body, starting at the current offset."""
        text = self.text
        for document in self.pending:
            at = document.start = self.pos
            while True:
                if at >= self.size:
                    self.fail("unterminated here-document", document.start)
                end = text.find("\n", at)
                line_end = self.size if end < 0 else end
                line = text[at:line_end]
                if (line.lstrip("\t") if document.strip_tabs else line) == document.delimiter:
                    document.end = at
                    self.pos = min(line_end + 1, self.size)
                    break
                at = line_end + 1
        self.pending = []

    def function_parens(self) -> bool:
        """Consume a following `()` (blanks allowed) and say whether it was there."""
        saved = self.pos
        self.skip_blanks()
        if self.text.startswith("(", self.pos):
            self.pos += 1
            self.skip_blanks()
            if self.text.startswith(")", self.pos):
                self.pos += 1
                return True
        self.pos = saved
        return False

    def parse(self, start: int, closer: str | None) -> int:
        """Parse commands from ``start`` until ``closer`` (`)`, a backtick, or the end).

        Returns the offset just past the closer.
        """
        self.pos = start
        opened = start
        if closer is not None:
            self.closers.append(closer)
        top = self.new_list()
        frames: list[list] = []  # [kind, current list id, offset opened]
        state = "command"
        command: _ShellCommand | None = None

        def list_id() -> int:
            return frames[-1][1] if frames else top

        def finish() -> None:
            nonlocal command
            if command is not None:
                self.commands.append(command)
                command = None

        def need(kind: str, word: str, at: int) -> None:
            if not frames or frames[-1][0] != kind:
                self.fail(f"unexpected {word}", at)

        while True:
            kind, value, at = self.token()
            if kind == "eof":
                finish()
                if closer is not None:
                    self.fail(f"unclosed {'$(' if closer == ')' else '`'}", opened)
                if frames:
                    self.fail(f"unclosed {frames[-1][0]}", frames[-1][2])
                if state not in ("command", "args", "after"):
                    self.fail(f"unfinished {state}", at)
                if self.pending:
                    self.fail("unterminated here-document", at)
                return self.pos
            if state == "dbrack":
                if kind == "word" and value.raw == "]]":
                    state = "after"
                continue
            if state == "pattern":
                if kind == "newline" or (kind == "op" and value in ("(", "|")):
                    continue
                if kind == "word":
                    if value.raw == "esac":
                        need("case", "esac", at)
                        frames.pop()
                        state = "after"
                    continue
                if kind == "op" and value == ")":
                    frames[-1][1] = self.new_list()
                    state = "command"
                    continue
                self.fail(f"unexpected {value} in a case pattern", at)
            if state == "case_word":
                if kind == "word":
                    state = "case_in"
                    continue
                self.fail("case without a word", at)
            if state == "case_in":
                if kind == "newline":
                    continue
                if kind == "word" and value.raw == "in":
                    state = "pattern"
                    continue
                self.fail("case without in", at)
            if state == "for_name":
                if kind == "word":
                    state = "for_rest"
                    continue
                if kind == "op" and value == "(" and self.text.startswith("(", self.pos):
                    self.pos = self.arith_end(self.pos + 1)
                    state = "for_rest"
                    continue
                self.fail("for without a name", at)
            if state in ("for_rest", "for_words"):
                if kind == "newline" or (kind == "op" and value == ";"):
                    state = "command"
                    continue
                if kind == "word" and state == "for_words":
                    continue
                if kind == "word" and value.raw == "in":
                    state = "for_words"
                    continue
                if kind == "word" and value.raw == "do":
                    frames[-1][1] = self.new_list()
                    state = "command"
                    continue
                self.fail("malformed for header", at)
            if state == "func_name":
                if kind == "word":
                    if value.literal is not None:
                        self.functions.append(value.literal)
                    self.function_parens()
                    state = "command"
                    continue
                self.fail("function without a name", at)
            if kind == "newline":
                finish()
                state = "command"
                continue
            if kind == "op":
                if value in _SHELL_REDIRECTS:
                    if command is None:
                        command = _ShellCommand(at, list_id())
                    target_kind, target, _ = self.token()
                    if target_kind != "word":
                        self.fail(f"{value} without a target", at)
                    command.end = target.end
                    if value in ("<<", "<<-"):
                        delimiter = target.literal if target.literal is not None else target.raw
                        document = _Heredoc(delimiter, value == "<<-")
                        command.heredocs.append(document)
                        self.pending.append(document)
                    continue
                if value in _SHELL_SEPARATORS:
                    finish()
                    state = "command"
                    continue
                if value in _SHELL_ARM_ENDS:
                    finish()
                    need("case", value, at)
                    state = "pattern"
                    continue
                if value == "(":
                    if state != "command" or command is not None:
                        self.fail("unexpected (", at)
                    if self.text.startswith("(", self.pos):
                        self.pos = self.arith_end(self.pos + 1)
                        state = "after"
                        continue
                    frames.append(["subshell", self.new_list(), at])
                    continue
                if value == ")":
                    finish()
                    if frames and frames[-1][0] == "subshell":
                        frames.pop()
                        state = "after"
                        continue
                    if not frames and closer == ")":
                        self.closers.pop()
                        return self.pos
                    self.fail("unexpected )", at)
                if value == "`":
                    finish()
                    if frames:
                        self.fail(f"unclosed {frames[-1][0]}", frames[-1][2])
                    self.closers.pop()
                    return self.pos
                self.fail(f"unexpected {value}", at)
            word = value
            if state == "after":
                self.fail(f"unexpected word {word.raw!r} after a compound command", at)
            if state == "args":
                command.words.append(word)
                command.end = word.end
                continue
            if command is None and word.literal == word.raw:
                reserved = word.raw
                if reserved in ("if", "while", "until"):
                    frames.append(["if" if reserved == "if" else "loop", self.new_list(), at])
                    continue
                if reserved in ("then", "elif", "else"):
                    need("if", reserved, at)
                    frames[-1][1] = self.new_list()
                    continue
                if reserved == "do":
                    need("loop", reserved, at)
                    frames[-1][1] = self.new_list()
                    continue
                if reserved in ("fi", "done", "esac", "}"):
                    need({"fi": "if", "done": "loop", "esac": "case", "}": "brace"}[reserved], reserved, at)
                    frames.pop()
                    state = "after"
                    continue
                if reserved == "case":
                    frames.append(["case", self.new_list(), at])
                    state = "case_word"
                    continue
                if reserved in ("for", "select"):
                    frames.append(["loop", self.new_list(), at])
                    state = "for_name"
                    continue
                if reserved == "{":
                    frames.append(["brace", self.new_list(), at])
                    continue
                if reserved in ("!", "time"):
                    continue
                if reserved == "function":
                    state = "func_name"
                    continue
                if reserved == "[[":
                    state = "dbrack"
                    continue
            if (command is None or not command.words) and _SHELL_ASSIGNMENT.match(word.raw):
                if command is None:
                    command = _ShellCommand(at, list_id())
                command.end = word.end
                continue
            if command is None and self.function_parens():
                if word.literal is not None:
                    self.functions.append(word.literal)
                continue
            if command is None:
                command = _ShellCommand(at, list_id())
            command.words.append(word)
            command.end = word.end
            state = "args"


def _python_program(words: list[_ShellWord]) -> tuple[str | None, _ShellWord | None]:
    """How a command runs Python: ("stdin", None), ("c", operand) or (None, None).

    The command word, after `env` with its assignments and options, must have
    a python basename or be a parameter expansion whose name holds `PY`. Its
    program is on stdin unless a script, `-m`, `-c` or a dynamic operand comes
    first.
    """
    at = 0
    if words and words[0].literal is not None and PurePosixPath(words[0].literal).name == "env":
        at = 1
        while at < len(words):
            value = words[at].literal
            if _SHELL_ASSIGNMENT.match(words[at].raw):
                at += 1
            elif value is None:
                break
            elif value in _ENV_OPTIONS_WITH_ARGUMENT:
                at += 2
            elif value.startswith("-"):
                at += 1
            else:
                break
    if at >= len(words):
        return None, None
    word = words[at]
    if word.literal is not None:
        runs_python = _PYTHON_INTERPRETER.fullmatch(PurePosixPath(word.literal).name) is not None
    else:
        expansion = _PYTHON_EXPANSION.match(word.raw)
        runs_python = expansion is not None and "PY" in expansion.group(1).upper()
    if not runs_python:
        return None, None
    at += 1
    while at < len(words):
        value = words[at].literal
        if value == "-":
            return "stdin", None
        if value == "-c":
            return "c", words[at + 1] if at + 1 < len(words) else None
        if value is None or not value.startswith("-") or value in ("-m", "--"):
            return None, None
        at += 2 if value in _PYTHON_OPTIONS_WITH_ARGUMENT else 1
    return "stdin", None


def _shell_terminates(command: _ShellCommand) -> bool:
    """`exit N` with N > 0, or `return 1`."""
    if len(command.words) < 2:
        return False
    head, status = command.words[0].literal, command.words[1].literal
    if head == "exit":
        return status is not None and _SHELL_EXIT_STATUS.fullmatch(status) is not None
    return head == "return" and status == "1"


def _shell_file_sites(
    path: str, head_text: str, added_numbers: set[int], local: frozenset[str]
) -> list[tuple[int, str]]:
    """``(site line, name or _UNNAMED)`` for a shell file: S4, S5 and its Python regions."""
    starts = [0]
    starts.extend(index + 1 for index, char in enumerate(head_text) if char == "\n")

    def line_of(offset: int) -> int:
        return bisect.bisect_right(starts, offset)

    parser = _ShellParser(head_text)
    try:
        parser.parse(0, None)
    except _ShellUnreadable as error:
        raise GitStateUnreadable(
            f"guard diff: {path}:{line_of(error.offset)}: shell: {error.reason}"
        ) from None
    # The Python regions are tokenized before any site is named, so a function
    # a region defines is a local prefix everywhere in the file.
    regions: dict[int, list] = {}
    for command in parser.commands:
        program, operand = _python_program(command.words)
        found_regions = []
        if program == "stdin":
            for document in command.heredocs:
                body = head_text[document.start : document.end]
                if document.strip_tabs:
                    body = "".join(line.lstrip("\t") for line in body.splitlines(keepends=True))
                found_regions.append(_python_tokens(path, body, line_of(document.start)))
        if program == "c" and operand is not None:
            if operand.literal is not None and operand.quoted:
                found_regions.append(
                    _python_tokens(path, operand.literal, line_of(operand.start))
                )
            elif len(operand.quoted) == 1:
                text, offset, quote = operand.quoted[0]
                if operand.raw == f"{quote}{text}{quote}":
                    if quote == '"':
                        text = _DOUBLE_QUOTE_ESCAPE.sub(r"\1", text)
                    found_regions.append(_python_tokens(path, text, line_of(offset)))
        regions[id(command)] = found_regions
    defined = {name for name in parser.functions if _SHELL_IDENTIFIER.fullmatch(name)}
    for found_regions in regions.values():
        for tokens in found_regions:
            defined.update(_python_definitions(tokens))
    local = local | frozenset(defined)
    joined = sorted(line_of(offset) + 1 for offset in parser.joined)

    def logical(line: int) -> int:
        return line - bisect.bisect_right(joined, line)

    def span(command: _ShellCommand) -> set[int]:
        last = line_of(max(command.end - 1, command.start))
        return set(range(line_of(command.start), last + 1))

    def literals(command: _ShellCommand) -> list[str]:
        return [word.static for word in command.words[1:] if word.quoted]

    sites: list[tuple[int, int, str]] = []
    lists: dict[int, list[_ShellCommand]] = {}
    for command in parser.commands:
        lists.setdefault(command.list_id, []).append(command)
        if not command.words:
            continue
        head = command.words[0]
        helper = head.literal is not None and (
            "refuse" in head.literal or head.literal in _SHELL_HELPER_WORDS
        )
        if (
            helper
            and any(word.quoted for word in command.words[1:])
            and span(command) & added_numbers
        ):
            sites.append((line_of(head.start), head.start, _first_name(literals(command), local)))
    for commands in lists.values():
        commands.sort(key=lambda command: command.start)
        for index, command in enumerate(commands):
            if not _shell_terminates(command):
                continue
            reach = logical(line_of(command.start)) - _MESSAGE_WINDOW
            nearest = named = None
            for earlier in reversed(commands[:index]):
                if logical(line_of(max(earlier.end - 1, earlier.start))) < reach:
                    break
                if not earlier.words or earlier.words[0].literal not in _SHELL_MESSAGES:
                    continue
                nearest = nearest or earlier
                name = _first_name(literals(earlier), local)
                if name:
                    named = (earlier, name)
                    break
            pair = named or ((nearest, _UNNAMED) if nearest is not None else None)
            if pair is None:
                continue
            message, site = pair
            if (span(message) | span(command)) & added_numbers:
                head = message.words[0]
                sites.append((line_of(head.start), head.start, site))
    for command in parser.commands:
        for tokens in regions[id(command)]:
            found = _python_sites(path, tokens, added_numbers, local)
            sites.extend((line, starts[line - 1], site) for line, site in found)
        if _python_program(command.words)[0] == "stdin":
            continue
        for document in command.heredocs:
            body = head_text[document.start : document.end]
            if document.strip_tabs:
                body = "".join(line.lstrip("\t") for line in body.splitlines(keepends=True))
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    ast.parse(body)
                found = _python_sites(
                    path, _python_tokens(path, body, line_of(document.start)), added_numbers, local
                )
            except Exception:  # not Python source: data, prose or shell
                continue
            if found:
                raise GitStateUnreadable(
                    f"guard diff: {path}:{found[0][0]}: unclassified heredoc holds "
                    "a refusal-shaped call"
                )
    sites.sort(key=lambda site: (site[0], site[1]))
    return [(line, site) for line, _, site in sites]


def _local_prefixes(path: str, head_text: str) -> frozenset[str]:
    """The file's stem (as written, all hyphens, all underscores) and the functions it defines.

    The definitions here are line matches of `def NAME(` and `NAME() {`; the
    parsed definitions (`async def`, `function NAME`) are added by the caller
    from the tokens and the shell parse.
    """
    stem = PurePosixPath(path).stem
    names = {stem, stem.replace("-", "_"), stem.replace("_", "-")}
    names.update(_SHELL_FUNCTION.findall(head_text))
    names.update(_PYTHON_FUNCTION.findall(head_text))
    return frozenset(names)


def _added_guard_refusals(
    worktree: Path, base: str
) -> tuple[dict[str, str], list[tuple[str, int, str]], int]:
    """New refusal names in guard code files: (name -> first site, unnamed sites, files).

    The scan set is the branch's added, modified or type-changed paths that are
    code candidates (``_inventory_candidate``), that ``GUARD_PATTERNS`` covers,
    and, without a suffix, whose HEAD blob starts with a python, bash or sh
    shebang. ``GUARD_PATTERNS`` loads only when a candidate exists. Raises
    ``GuardPatternsUnreadable`` or ``GitStateUnreadable``; the caller refuses.
    """
    entries = [
        (status, path)
        for status, path in _changed_entries(worktree, base)
        if not status.startswith("D") and _inventory_candidate(path)
    ]
    if not entries:
        return {}, [], 0
    module = _guard_patterns_module()
    scanned: list[tuple[str, str, str]] = []
    for status, path in entries:
        if not _guard_covers(module, path):
            continue
        head_text = _blob_text(worktree, "HEAD", path)
        if not PurePosixPath(path).suffix and not _names_an_interpreter(head_text):
            continue
        base_text = "" if status.startswith("A") else _blob_text(worktree, base, path)
        scanned.append((path, head_text, base_text))
    if not scanned:
        return {}, [], 0
    known = _removed_line_tokens(worktree, base)
    for _, _, base_text in scanned:
        known.update(_IDENTIFIER_RUN.findall(base_text))
    new: dict[str, str] = {}
    unnamed: list[tuple[str, int, str]] = []
    unnamed_seen: set[tuple[str, int]] = set()
    for path, head_text, _ in scanned:
        local = _local_prefixes(path, head_text)
        head_lines = head_text.split("\n")
        python = _is_python_file(path, head_text)
        tokens = _python_tokens(path, head_text) if python else None
        hunks = _guard_file_hunks(worktree, base, path)
        added_numbers = {line_number for added in hunks for line_number, _ in added}
        if tokens is not None:
            local = local | _python_definitions(tokens)
            sites = _python_sites(path, tokens, added_numbers, local)
        else:
            sites = _shell_file_sites(path, head_text, added_numbers, local)
        for site_line, site in sites:
            if site == _UNNAMED:
                if (path, site_line) not in unnamed_seen:
                    unnamed_seen.add((path, site_line))
                    site_text = head_lines[site_line - 1].strip()
                    unnamed.append((path, site_line, site_text[:_UNNAMED_WIDTH]))
            elif site not in known and site not in new:
                new[site] = f"{path}:{site_line}"
    return new, unnamed, len(scanned)


def _observed_red_condition_tokens(text: str) -> set[str]:
    """Identifier tokens in the condition cell of every observed-RED row.

    Rows of every recognized, unfenced Markdown or HTML table with a
    condition column count; the RED cell is judged by ``_row_observed_red``.
    """
    tokens: set[str] = set()
    for header, rows in _extract_tables(text):
        columns = _recognized_columns(header)
        if columns is None:
            continue
        condition_col = _condition_column_index(header)
        if condition_col is None:
            continue
        _, red_cols, _ = columns
        for row in rows:
            if len(row) > condition_col and _row_observed_red(row, red_cols):
                tokens.update(_IDENTIFIER_RUN.findall(row[condition_col]))
    return tokens


def _exempt_lines(text: str) -> list[tuple[str, str]]:
    """``(name, reason)`` for every exempt line at a line start outside a fence."""
    found: list[tuple[str, str]] = []
    for line in _mask_fenced_code(text):
        match = _EXEMPT_LINE.fullmatch(line)
        if match is not None:
            found.append((match.group(1), match.group(2)))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("worktree", type=Path)
    parser.add_argument("--handback", type=Path)
    parser.add_argument(
        "--lane-output",
        type=Path,
        help="lane substantive output; supplies the mutation table when the "
        "hand-back note is missing and the output contains a well-formed table",
    )
    start = parser.add_mutually_exclusive_group()
    start.add_argument("--round-start")
    start.add_argument("--meta", type=Path)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--round-base")
    parser.add_argument("--progress-base", help="fix-round progress only; no docs-only exemption; needs --handback")
    parser.add_argument("--round-kind", action="append", choices=("code", "evidence-only"))
    parser.add_argument("--diff-main", action="append")
    parser.add_argument(
        "--base",
        help="full 40-hex commit id the branch is judged from, recorded before "
        "the lane ran; required",
    )
    parser.add_argument(
        "--findings-record",
        type=Path,
        help="the fix round's findings record (mk-builder-brief.py --from-receipts); "
        "the hand-back needs one Siblings line per finding; needs --handback",
    )
    args = parser.parse_args(argv)
    if args.round_kind is not None and len(args.round_kind) != 1:
        parser.error("--round-kind is given once")
    args.round_kind = args.round_kind[0] if args.round_kind else "code"
    if args.findings_record is not None and args.handback is None:
        parser.error("--findings-record needs --handback")
    if args.progress_base is not None and args.handback is None:
        parser.error("--progress-base needs --handback")
    if args.round_kind == "evidence-only" and (
        args.progress_base is None or args.handback is None or args.snapshot is None
    ):
        parser.error("--round-kind evidence-only needs --progress-base, --handback and --snapshot")
    if args.diff_main is not None:
        if len(args.diff_main) != 1 or args.progress_base is None or args.handback is None:
            parser.error("--diff-main needs --progress-base and --handback and is given once")
        args.diff_main = args.diff_main[0]
    try:
        findings = check_tracked_scratch(args.worktree)
    except GitStateUnreadable as error:
        sys.stderr.write(
            f"refuse_builder_return: git_state_unreadable ({error.reason})\n"
        )
        return 2
    if findings:
        for finding in findings:
            sys.stderr.write(
                f"refuse_builder_return: {finding.name} ({finding.path})\n"
            )
        return 2

    try:
        refusal = _base_refusal(args.worktree, args.base)
    except GitStateUnreadable as error:
        refusal = f"git_state_unreadable ({error.reason})"
    if refusal is not None:
        sys.stderr.write(f"refuse_builder_return: {refusal}\n")
        return 2

    if args.handback is None:
        sys.stderr.write(
            "builder_return_check: warning: mutation gate did not run; "
            "--handback <path> is required to run it\n"
        )
        return 0
    try:
        evidence_base = _evidence_base(args.worktree, args.base, args.diff_main)
        if args.round_kind == "evidence-only" and not args.handback.is_dir():
            raise HandbackUnreadable("evidence-only needs the protected snapshot and lane directory")
        if args.progress_base is not None and args.handback.is_dir() and args.snapshot is None:
            raise HandbackUnreadable("a round-bound hand-back directory needs --snapshot")
        refusal = check_handback_round(
            args.handback,
            round_start=args.round_start,
            meta=args.meta,
            snapshot=args.snapshot,
            round_base=args.round_base,
        )
        if refusal is None and args.round_base is not None:
            refusal = _round_base_refusal(args.worktree, args.round_base)
        if refusal is not None:
            sys.stderr.write(f"refuse_builder_return: {refusal}\n")
            return 2
        used_lane_output = False
        try:
            handback = _read_handback(
                args.handback, args.snapshot, strict=args.round_kind == "evidence-only"
            )
        except HandbackNotFresh as error:
            if args.progress_base is not None:
                sys.stderr.write(f"refuse_builder_return: handback_not_fresh ({error.reason})\n")
                return 2
            fallback = _read_lane_output(args.lane_output)
            if fallback is None:
                sys.stderr.write(
                    f"refuse_builder_return: handback_not_fresh ({error.reason})\n"
                )
                return 2
            if fallback.strip() and not _mutation_table_state(
                fallback
            ).table_present:
                sys.stderr.write(
                    f"refuse_builder_return: handback_not_fresh ({error.reason})\n"
                )
                return 2
            handback = fallback
            used_lane_output = True
        progress_refusal = (
            _round_progress(args.worktree, args.base, args.progress_base, handback, args.round_kind)
            if args.progress_base is not None else None
        )
        paths = _branch_paths(args.worktree, evidence_base)
        ellipsis_lines = _added_ellipsis_lines(args.worktree, evidence_base)
        docs_only_round = _round_docs_only(args.worktree, args.round_base)
        guard_new, guard_unnamed, guard_files = _added_guard_refusals(
            args.worktree, evidence_base
        )
    except GuardPatternsUnreadable as error:
        sys.stderr.write(
            f"refuse_builder_return: guard_patterns_unreadable ({error.reason})\n"
        )
        return 2
    except HandbackUnreadable as error:
        sys.stderr.write(
            f"refuse_builder_return: handback_unreadable ({error.reason})\n"
        )
        return 2
    except GitStateUnreadable as error:
        sys.stderr.write(
            f"refuse_builder_return: git_state_unreadable ({error.reason})\n"
        )
        return 2

    exempt_reasons: dict[str, str] = {}
    unknown_exempt: list[str] = []
    for name, reason in _exempt_lines(handback):
        if name in guard_new:
            exempt_reasons.setdefault(name, reason)
        elif name not in unknown_exempt:
            unknown_exempt.append(name)
    for path, line_number, text in guard_unnamed:
        sys.stderr.write(
            f"builder_return_check: guard refusal unnamed ({path}:{line_number}): {text}\n"
        )
    for name, reason in exempt_reasons.items():
        notice = f"builder_return_check: mutation exempt: {name} — {reason}\n"
        sys.stdout.write(notice)
        sys.stderr.write(notice)
    if guard_files:
        sys.stdout.write(
            "builder_return_check: guard_refusals "
            f"named={len(guard_new) - len(exempt_reasons)} exempt={len(exempt_reasons)} "
            f"unnamed={len(guard_unnamed)} files={guard_files}\n"
        )

    if _records_no_verify_commit(handback):
        sys.stderr.write(
            "refuse_builder_return: commit_hooks_bypassed "
            f"({args.handback}) — recorded commit invocation bypasses hooks\n"
        )
        return 2

    patch_refusals = _patch_gate_refusals(handback, args.handback)
    if patch_refusals:
        for refusal in patch_refusals:
            sys.stderr.write(f"refuse_builder_return: {refusal}\n")
        return 2

    if args.findings_record is not None:
        try:
            need = _findings_record_count(args.findings_record)
        except FindingsRecordUnreadable as error:
            sys.stderr.write(
                "refuse_builder_return: findings_record_unreadable "
                f"({args.findings_record}: {error.reason})\n"
            )
            return 2
        have = _sibling_line_count(handback)
        if have < need:
            sys.stderr.write(
                f"refuse_builder_return: sibling_lines_missing ({have} of {need}) — "
                "write one line starting with `Siblings:` for each finding the "
                "brief listed, outside any fenced code\n"
            )
            return 2

    unchecked_paths = [
        path for path in paths if _is_unchecked_non_python_test_path(path)
    ]
    if unchecked_paths:
        sys.stderr.write(
            "builder_return_check: UNCHECKED non-Python test change "
            f"({', '.join(unchecked_paths)})\n"
        )

    if ellipsis_lines:
        for entry in ellipsis_lines:
            sys.stderr.write(
                "refuse_builder_return: truncated_rule_ellipsis "
                f"({entry}) — added line cuts down a longer removed line "
                "from the same diff hunk to a prefix ending in U+2026\n"
            )
        return 2

    condition_tokens = _observed_red_condition_tokens(handback) if guard_new else set()
    uncovered = [
        (name, site)
        for name, site in guard_new.items()
        if name not in condition_tokens and name not in exempt_reasons
    ]
    if uncovered or unknown_exempt:
        for name, site in uncovered:
            remedy = (
                "name it in the guarded-condition cell of an observed-RED mutation "
                f'row, or add "MUTATION-EXEMPT: {name} — <reason>"'
            )
            sys.stderr.write(
                f"refuse_builder_return: guard_without_mutation: {name} ({site}) — {remedy}\n"
            )
        for name in unknown_exempt:
            sys.stderr.write(f"refuse_builder_return: mutation_exempt_unknown: {name}\n")
        return 2

    if docs_only_round:
        return _finish_progress(progress_refusal)
    needs_table = any(name not in exempt_reasons for name in guard_new)
    if not needs_table and not any(_is_test_path(path) for path in paths):
        return _finish_progress(progress_refusal)
    state = _mutation_table_state(handback)
    if not state.table_present:
        if state.unrecognized_headers is not None:
            seen_cells = ", ".join(f"'{c}'" for c in state.unrecognized_headers)
            sys.stderr.write(
                "refuse_builder_return: mutation_table_header_unrecognized "
                f"({args.handback}) — a table was found but its columns could not "
                f"be identified (saw: {seen_cells})\n"
            )
            return 2
        sys.stderr.write(
            "refuse_builder_return: mutation_table_absent "
            f"({args.handback}) — add an unfenced Markdown or HTML table "
            "with mutation, RED, and GREEN columns; a fenced summary is not enough\n"
        )
        return 2
    if not state.observed_red:
        sys.stderr.write(
            "refuse_builder_return: mutation_table_no_observed_red "
            f"({args.handback}) — expected a RED cell containing a nonzero "
            "exit status or verbatim failure output such as N failed, "
            "FAILED path::test, Failed: DID NOT RAISE, cmp/diff output, "
            "not ok N, exit N, FAIL: at cell start, after <br>, or after "
            "a backticked result label (such as `RESULT`) followed by — or :, "
            "or ASSERTION FAILED\n"
        )
        return 2
    if not state.red_message:
        sys.stderr.write(
            "refuse_builder_return: mutation_red_message_absent "
            f"({args.handback}) — add the verbatim failure line to each "
            "observed-RED cell; a bare exit status is not enough "
            "(for example AssertionError, assert , Error:, E  , "
            "Failed: DID NOT RAISE, cmp/diff output, or FAIL:), "
            "not only `N failed` or a summary. "
            "A mutation of a data or config file that a gate reads (never "
            "code or a test), whose gate prints no assertion-style line, "
            "goes outside the mutation table, in a section headed "
            "`## Gate check (data file, not a test)` that gives what was "
            "mutated, the guarded condition, the verbatim RED output with "
            "its exit status, the verbatim GREEN output and a rerun "
            "command; a mutation of a test stays in the table.\n"
        )
        return 2
    if not state.guarded_condition:
        sys.stderr.write(
            "refuse_builder_return: mutation_guarded_condition_absent "
            f"({args.handback}) — expected a column headed "
            "'guarded condition' or 'condition' with a non-empty cell "
            "on each observed-RED row\n"
        )
        return 2
    if used_lane_output:
        notice = (
            "builder_return_check: mutation table read from lane output "
            f"({args.lane_output}); no fresh hand-back note\n"
        )
        sys.stdout.write(notice)
        sys.stderr.write(notice)
    return _finish_progress(progress_refusal)


if __name__ == "__main__":
    raise SystemExit(main())
