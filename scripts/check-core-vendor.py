#!/usr/bin/env python3
"""Fail when the vendored harness core is not the pinned copy of the core repository.

The core's files are vendored: each path core-vendor.pin lists is, byte for
byte, the same path in the core repository at the commit the pin names, and
nothing else. They are never edited here. A change lands in the core
repository first and comes back as one pull request (the pin plus the
re-copied files). The manifest paths are relative to the repository root and
are the same relative paths in the core repository, so the files may sit in
folders this repository shares with its own code (``skills/_lib/``,
``scripts/``) as well as in folders the core owns entirely.

A folder the core owns entirely is named by a ``tree <dir>/`` line in the
pin. The tree set is copied from the core's ``.core-manifest`` header, never
typed, and ``--source`` refuses a pin whose tree set differs from it. Every
manifest path under no ``tree`` line is a file-level entry: the folder it sits
in is shared, so other files beside it are not the check's business.

Two checks hold the copy, and each catches a different edit:

- offline (no option) compares the files on disk and in the index with the
  pin's manifest. It catches a vendored file edited, removed, re-moded,
  symlinked or shadowed WITHOUT its manifest line, and, under a ``tree``
  folder, any tracked or untracked file the manifest does not list; it cannot
  catch a file edited together with its manifest line, since the manifest is
  then what the files agree with.
- ``--source <core checkout>`` also compares the pin with the core repository
  itself at the pinned commit (its ``.core-manifest`` and its tree), and
  checks that the pinned commit is the pinned tag and is on the core's main.
  It is the check that catches a file and its manifest line edited together,
  a tree line dropped from or added to the pin, or a pin moved to a commit
  the core never merged.

An executable list is opt-in per client (``VendorSettings.executables``, a
root file name; ``None`` for the core and job-host clients, whose every
member stays a non-executable ``100644`` file exactly as below). A client
with a list carries it as one of its pinned members and gives each member the
mode the list names: ``100755`` for a listed path, ``100644`` for every other
one. The list's grammar is ``parse_executables``; it is authenticated against
its pinned blob before it is parsed (``executable_modes``), and at the pinned
source commit every member must be a regular blob of exactly that mode
(``check_entry_modes``). Its refusals are exit 2, each named:
``lanes_executables_missing`` (the pin, the source manifest or the source
tree lacks the list), ``lanes_executables_kind`` (a member at the commit is a
symlink, gitlink or folder, or the list is not a ``100644`` blob),
``lanes_executables_grammar`` (authenticated bytes off the grammar),
``lanes_executables_scope`` (a listed path that is not a member, or names the
list, the pin or the source manifest), ``lanes_executables_absent`` (a listed
member absent at the commit) and ``lanes_executables_mode`` (a listed member
at ``100644`` or an unlisted one at ``100755``). A list whose bytes on disk
are not the pinned ones is ``changed`` drift (exit 1) and is never parsed: no
member's executable mode is derived from it, though each member's index entry
must still be one stage-0 regular file.

Usage: check-core-vendor.py [--source CORE_CHECKOUT] [--require-tree PATH]

``--require-tree PATH`` additionally requires that exact owned tree in the
pin, not an ancestor, descendant or file-level subset. The pin grammar
already requires every owned tree to contain at least one manifest path.

The check always reads the repository that holds this script (the folder
above ``scripts/``), whatever the working directory; there is no option to
point it at another tree, and git variables that would point git at another
repository, index or object store (``GIT_DIR``, ``GIT_WORK_TREE``,
``GIT_INDEX_FILE`` and the like) are removed before git runs. Every git
command runs with replacement objects off (``--no-replace-objects`` and
``GIT_NO_REPLACE_OBJECTS=1``, both set by the check whatever the caller's
environment or the checkout's configuration holds), so a ``refs/replace`` ref
can never make a commit read as another tree.
Lazy fetch is off by ``--no-lazy-fetch``: an object the repository does not
hold reads as missing and is refused, never fetched, including a partial
clone's own blobs. Git 2.45 or newer is required; git messages run in the C
locale so an unsupported version is refused by name under any caller locale.

Every path the pin or the core's ``.core-manifest`` lists, and every
``tree`` folder, must pass ``path_problem``: relative, no empty, ``.`` or
``..`` component, characters in ``[A-Za-z0-9._-]`` only, no ``__pycache__``
component, not a ``.pyc`` file, and none of these, each compared after
``str.casefold()`` and each named by its rule in the refusal:

  git_dir          a component that casefolds to ``.git``, at any depth (a
                   write there reaches the repository's git configuration
                   and hooks);
  git_config_file  a last component that casefolds to ``.gitattributes``,
                   ``.gitmodules`` or ``.gitignore``, at any depth (git
                   reads them as configuration);
  ci_folder        a first component that casefolds to ``.github`` (the
                   repository's CI, which runs with its secrets).

Two listed paths that are equal after ``str.casefold()`` but differ in bytes
are refused as well (``case_duplicate``, naming both): a case-insensitive
filesystem holds only one of them. A pin or ``.core-manifest`` that breaks
any of these rules is exit 2, never drift.

Offline, it reports these kinds, each naming a repository path:

  changed  a manifest path whose git blob id, computed from the bytes on disk
           the way ``git hash-object`` does, differs from the manifest's;
  missing  a manifest path with no regular file on disk;
  mode     a manifest path whose index entry is not ``100644`` at stage 0
           (including one that is not in the index at all), or whose file on
           disk is executable; with an executable list, a listed path must be
           ``100755`` at stage 0 with the owner's executable bit set on disk
           instead;
  symlink  a symlink at a manifest path, at any folder on the way from the
           repository root to a manifest path or a ``tree`` folder, or
           anywhere under a ``tree`` folder, tracked or not; nothing behind a
           symlink is followed;
  shadow   for a vendored module ``<dir>/<name>.py``, anything any Python
           version on any platform, or on a case-insensitive filesystem,
           can import as ``<name>`` in its place. Every name and tracked
           path is compared after ``str.casefold()``, so one that differs
           only in case counts. A shadow is a folder (or a symlink)
           ``<dir>/<name>`` on disk, or any tracked path under
           ``<dir>/<name>/`` (a package); a file directly in ``<dir>``,
           tracked or on disk, named ``<name>.so``, ``<name>.pyd``,
           ``<name>.pyc`` or ``<name>.dll``, or whose name starts with
           ``<name>.`` and ends with ``.so`` or ``.pyd``, or starts with
           ``<name>_d.`` and ends with ``.pyd`` (a Windows debug build's
           ``<name>_d.pyd`` or ``<name>_d.<tag>.pyd``): a compiled or
           sourceless module, whatever version tag it carries; and a
           tracked file whose name
           starts with ``<name>.`` in ``<dir>/__pycache__/`` (a committed
           bytecode cache), whatever its header. Untracked bytecode caches
           are outside this check: only a process already writing in the
           clone can plant one. The rule reads names only, never a file's
           contents;
  extra    under a ``tree`` folder only: a tracked path the manifest does not
           list, whether or not it is on disk (or the ``tree`` path itself
           when it is not a folder);
  untracked
           under a ``tree`` folder only: an untracked entry the manifest does
           not list and the allow-list below does not cover: any file (a
           ``.py``, ``.pth``, ``.pyc`` or ``.so`` file, a FIFO).

A folder under a ``tree`` folder whose subtree holds no file, symlink, FIFO,
socket or device (it is empty, or holds only such folders) is neither drift
nor a warning: git tracks no folders, so a clone never has one, it holds no
bytes, and the vendoring leaves one behind when a release drops the last file
of a sub-folder. A folder named like a vendored module is still ``shadow``,
empty or not.

Untracked entries under a ``tree`` folder follow a fixed allow-list, and
everything off it fails as ``untracked``:

  - a file named exactly ``.DS_Store``, in any folder, prints a warning on
    stderr and does not fail;
  - any file under a folder named exactly ``.pytest_cache`` prints a warning
    on stderr and does not fail (an empty one prints nothing, as above);
  - anything under a folder named exactly ``__pycache__`` is ignored
    silently, because the interpreter writes it next to the code it imports.

The allow-list matches names exactly, and covers untracked entries only: a
tracked file the manifest does not list is ``extra`` whatever its name, and a
symlink is ``symlink`` wherever it is. Every hash is taken from the file on
disk at run time; nothing is cached.

``--source`` reads the checkout at use time. It must hold the pin's commit,
and the commit must hold ``.core-manifest`` as a 100644 file in its grammar
(see ``parse_core_manifest``); anything else is exit 2. Then, each printed
with ``pin manifest`` before the kind: every ``.core-manifest`` path must be a
100644 blob at the commit, or the mode an executable list gives it (``mode``),
whose blob id is the pin's (``changed``),
the pin must list it (``missing``), and the pin must list nothing else
(``extra``). The pin's ``tree`` set must equal the ``.core-manifest``
header's ``tree`` set exactly (``pin tree``, one line per folder in only one
of the two). Two refs of the checkout, resolved at use time, must agree with
the pin:

  pin tag  ``refs/tags/<tag>`` must exist and dereference to the pin's sha;
  pin sha  ``refs/remotes/origin/main`` (the core's main as last fetched)
           must exist, and the pin's sha must be an ancestor of it.

Exit 0 clean; 1 drift, one line per differing path or ref naming its kind; 2
usage, or an input the check cannot read: a missing, symlinked or malformed
pin (the grammar is in ``parse_pin``), an unreadable file, git unavailable,
the folder above ``scripts/`` not the top of a git work tree, a source
checkout that is not a folder or lacks the pin's commit, or a malformed
``.core-manifest`` at the pinned commit. Exit 2 is never a pass: a caller that
gates on this check treats every non-zero exit as a refusal.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
@dataclass(frozen=True)
class VendorSettings:
    pin_name: str = "core-vendor.pin"
    manifest: str = ".core-manifest"
    prefix: str = "core vendor:"
    name: str = "core"
    description: str = "Check the vendored harness core against core-vendor.pin."
    source_help: str = "a core repository checkout; also verify the pin against its pinned commit"
    # The root file that names the members that must be executable; None
    # (every member 100644) unless a client opts in.
    executables: str | None = None


SETTINGS = VendorSettings()
REPO_OWNER = "smithadifd"
# The core's main in a source checkout: a normal clone's remote-tracking ref,
# and the ref CI fetches refs/heads/main into.
CORE_MAIN_REF = "refs/remotes/origin/main"
# The untracked names that warn instead of failing (see the docstring).
UNTRACKED_WARN_FILE = ".DS_Store"
UNTRACKED_WARN_FOLDER = ".pytest_cache"
SILENT_FOLDER = "__pycache__"
# A file beside a vendored ``<name>.py`` that some Python can import as
# ``<name>`` instead of the source: ``<name>`` plus one of the exact suffixes,
# or ``<name>.<tag>`` ending in an extension-module suffix, whatever the tag
# (so a twin for another Python version or platform counts too), or a
# Windows debug build's ``<name>_d.pyd`` or ``<name>_d.<tag>.pyd``.
SHADOW_EXACT_SUFFIXES = (".so", ".pyd", ".pyc", ".dll")
SHADOW_EXTENSION_ENDINGS = (".so", ".pyd")
SHADOW_DEBUG_PREFIX = "_d."
SHADOW_DEBUG_ENDING = ".pyd"
# Components no manifest path may hold, compared casefolded (``path_problem``):
# the git folder at any depth, git's configuration files as the last
# component, and the CI folder as the first.
GIT_DIR = ".git"
GIT_CONFIG_FILES = frozenset({".gitattributes", ".gitmodules", ".gitignore"})
CI_FOLDER = ".github"
# The job-host vendoring controls belong to the consumer, never a core release.
# Keep the bump's default gate set in sync. Parsing stays unchanged so the
# bump retains its own reserved-path refusal before building anything.
JOB_HOST_GATES = frozenset({
    "job-host-vendor.pin", ".job-host-manifest",
    "scripts/check-job-host-vendor.py", "scripts/vendor-job-host.py",
    "scripts/tests/test_check_job_host_vendor.py", "scripts/tests/test_vendor_job_host.py",
})
# The lanes vendoring controls, reserved the same way. The lanes leaf itself
# admits its one transferred control, the executable list.
LANES_GATES = frozenset({
    "lanes-vendor.pin", ".lanes-manifest", ".lanes-executables",
    "scripts/check-lanes-vendor.py", "scripts/vendor-lanes.py",
    "scripts/tests/test_check_lanes_vendor.py", "scripts/tests/test_vendor_lanes.py",
})
JOINT_GATES = frozenset({
    "loop-seats-vendor.pin", ".loop-seats-manifest", ".loop-seats-executables",
    "vendor-parts.json", "scripts/ci/part-suite-state.json", "scripts/part_resolver.py",
    "scripts/check-loop-seats-vendor.py", "scripts/vendor-loop-seats.py",
})
# Variables that would make git read another repository, index or object
# store than the one the check names; they are dropped before git runs.
_GIT_LOCATION_ENV = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_NAMESPACE",
        "GIT_CEILING_DIRECTORIES",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
    }
)

_NAME = re.compile(r"[A-Za-z0-9._-]+")
_SHA = re.compile(r"[0-9a-f]{40}")
_NUMBER = r"(?:0|[1-9][0-9]*)"
_TAG = re.compile(rf"v{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
_COMPONENT = re.compile(r"[A-Za-z0-9._-]+")
_MANIFEST_LINE = re.compile(r"([0-9a-f]{40}) (\S+)")
_KEYS = ("repo", "tag", "sha", "tree")
# Git modes of the two regular-file kinds a member may have.
FILE_MODE = "100644"
EXEC_MODE = "100755"
REGULAR_MODES = (FILE_MODE, EXEC_MODE)


class PinError(ValueError):
    """The pin cannot be read or does not follow the grammar (exit 2)."""


class CheckError(RuntimeError):
    """An input the check needs cannot be read (exit 2)."""


class ContractError(CheckError):
    """An executable-list contract refusal (exit 2): ``<rule> <path>: <why>``."""

    def __init__(self, rule: str, path: str, why: str) -> None:
        super().__init__(f"{rule} {path}: {why}")
        self.rule = rule
        self.path = path
        self.why = why


@dataclass(frozen=True)
class Pin:
    repo: str
    tag: str
    sha: str
    # The folders the core owns entirely, without the trailing slash, in pin order.
    trees: tuple[str, ...]
    manifest: dict[str, str]


def path_problem(path: str) -> str | None:
    """Why ``path`` is not a valid manifest path, or None when it is.

    The git folder, git configuration and CI folder rules compare after
    ``str.casefold()``: a case-insensitive filesystem opens ``.Git`` as
    ``.git``. Each of their reasons ends with the rule's name in brackets."""
    if path.startswith("/"):
        return "has a leading slash"
    parts = path.split("/")
    for part in parts:
        if part == "":
            return "has an empty component"
        if part in {".", ".."}:
            return f"has a {part!r} component"
        if not _COMPONENT.fullmatch(part):
            return "has a character outside [A-Za-z0-9._-]"
        if part == "__pycache__":
            return "has a __pycache__ component"
        if part.casefold() == GIT_DIR:
            return f"has a component {part!r} that casefolds to {GIT_DIR} (git_dir)"
    if parts[-1].casefold() in GIT_CONFIG_FILES:
        return (
            f"has a last component {parts[-1]!r} that casefolds to a git "
            "configuration file (git_config_file)"
        )
    if parts[0].casefold() == CI_FOLDER:
        return f"has a first component {parts[0]!r} that casefolds to {CI_FOLDER} (ci_folder)"
    if path.endswith(".pyc"):
        return "names a .pyc file"
    return None


def _tree_problem(value: str, trees: list[str]) -> str | None:
    """Why the value of a ``tree`` line is refused, or None."""
    if not value.endswith("/"):
        return "tree path must end in /"
    folder = value[:-1]
    problem = path_problem(folder)
    if problem is not None:
        return f"tree path {value!r} {problem}"
    for other in trees:
        if other == folder:
            return f"duplicate tree line {value}"
        if folder.startswith(other + "/") or other.startswith(folder + "/"):
            return f"tree {value} overlaps tree {other}/"
    return None


def under(path: str, folder: str) -> bool:
    return path.startswith(folder + "/")


def tree_of(path: str, trees: tuple[str, ...]) -> str | None:
    """The ``tree`` folder that holds ``path``, or None for a file-level entry."""
    for folder in trees:
        if under(path, folder):
            return folder
    return None


def _text(data: bytes, what: str) -> str:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{what} is not UTF-8 text ({exc.reason})") from exc
    if "\r" in text:
        line = text[: text.index("\r")].count("\n") + 1
        raise ValueError(f"line {line}: carriage return (CRLF line endings are refused)")
    if not text:
        raise ValueError(f"{what} is empty")
    if not text.endswith("\n"):
        raise ValueError(f"{what} does not end with a newline")
    return text


def _key(line: str) -> str | None:
    for key in _KEYS:
        if line == key or line.startswith(key + " "):
            return key
    return None


def parse_pin(data: bytes) -> Pin:
    """Parse core-vendor.pin's bytes, refusing anything off the grammar.

    Grammar: UTF-8 text with LF line endings only, ending in a newline. A
    header in which ``#`` comment lines and empty lines may appear anywhere,
    and these key lines in this order, each exactly once:
    ``repo smithadifd/<name>`` (<name> of ``[A-Za-z0-9._-]``),
    ``tag v<major>.<minor>.<patch>`` (an optional ``-<pre-release>``),
    ``sha <40 lowercase hex>``; then zero or more ``tree <dir>/`` lines, each
    ending in ``/``, <dir> passing ``path_problem``, no two the same or one
    inside another. From the first manifest line on, every line is a manifest
    line ``<40 lowercase hex> <path>`` with one space, where <path> is
    relative to the repository root and passes ``path_problem``. At least one
    manifest line; paths sorted ascending by byte value with no duplicates
    and no two equal after ``str.casefold()``; every ``tree`` folder holds at
    least one manifest path.
    """
    try:
        text = _text(data, "pin")
    except ValueError as exc:
        raise PinError(str(exc)) from exc
    repo: str | None = None
    tag: str | None = None
    sha: str | None = None
    trees: list[str] = []
    manifest: dict[str, str] = {}
    previous: str | None = None
    # Each manifest path by its casefolded form, for case-only duplicates.
    folded: dict[str, str] = {}
    for number, line in enumerate(text[:-1].split("\n"), 1):
        if manifest:
            if line == "" or line.startswith("#"):
                raise PinError(f"line {number}: comment or empty line inside the manifest")
        elif line == "" or line.startswith("#"):
            continue
        key = _key(line)
        if key is not None:
            value = line[len(key) + 1:]
            if manifest:
                raise PinError(f"line {number}: {key} line inside the manifest")
            if key == "repo":
                if repo is not None:
                    raise PinError(f"line {number}: duplicate repo line")
                owner, _, name = value.partition("/")
                if owner != REPO_OWNER or not _NAME.fullmatch(name) or name in {".", ".."}:
                    raise PinError(f"line {number}: repo is not {REPO_OWNER}/<name>")
                repo = value
            elif key == "tag":
                if tag is not None:
                    raise PinError(f"line {number}: duplicate tag line")
                if repo is None:
                    raise PinError(f"line {number}: tag line before the repo line")
                if not _TAG.fullmatch(value):
                    raise PinError(f"line {number}: tag is not v<major>.<minor>.<patch>")
                tag = value
            elif key == "sha":
                if sha is not None:
                    raise PinError(f"line {number}: duplicate sha line")
                if repo is None:
                    raise PinError(f"line {number}: sha line before the repo line")
                if tag is None:
                    raise PinError(f"line {number}: sha line before the tag line")
                if not _SHA.fullmatch(value):
                    raise PinError(f"line {number}: sha is not 40 lowercase hex characters")
                sha = value
            else:
                if sha is None:
                    raise PinError(f"line {number}: tree line before the sha line")
                problem = _tree_problem(value, trees)
                if problem is not None:
                    raise PinError(f"line {number}: {problem}")
                trees.append(value[:-1])
            continue
        match = _MANIFEST_LINE.fullmatch(line)
        if match is None:
            raise PinError(
                f"line {number}: not a comment, repo, tag, sha, tree or "
                "'<40 lowercase hex> <path>' manifest line"
            )
        if sha is None:
            raise PinError(f"line {number}: manifest line before the repo, tag and sha lines")
        blob, path = match.groups()
        problem = path_problem(path)
        if problem is not None:
            raise PinError(f"line {number}: manifest path {path!r} {problem}")
        if previous is not None:
            if path == previous:
                raise PinError(f"line {number}: duplicate manifest path {path}")
            if path.encode("utf-8") < previous.encode("utf-8"):
                raise PinError(f"line {number}: manifest is not sorted ({path} after {previous})")
        other = folded.get(path.casefold())
        if other is not None:
            raise PinError(
                f"line {number}: manifest paths {other} and {path} are equal after casefold "
                "(case_duplicate)"
            )
        folded[path.casefold()] = path
        manifest[path] = blob
        previous = path
    if repo is None:
        raise PinError("no repo line")
    if tag is None:
        raise PinError("no tag line (the pin requires exactly one 'tag v<semver>' line)")
    if sha is None:
        raise PinError("no sha line")
    if not manifest:
        raise PinError("no manifest lines")
    for folder in trees:
        if not any(under(path, folder) for path in manifest):
            raise PinError(f"tree {folder}/ has no manifest line")
    return Pin(repo, tag, sha, tuple(trees), manifest)


def parse_core_manifest(data: bytes) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Parse the core's ``.core-manifest`` into (tree folders, paths).

    Grammar: UTF-8 text with LF line endings only, ending in a newline, no
    empty or comment lines. Zero or more ``tree <dir>/`` lines (the same rules
    as the pin's), then one or more paths, one per line, each passing
    ``path_problem``, sorted ascending by byte value with no duplicates and no
    two equal after ``str.casefold()``; every ``tree`` folder holds at least
    one path. Raises ValueError naming the line.
    """
    return _parse_listing(data, SETTINGS.manifest)


def parse_executables(data: bytes) -> tuple[str, ...]:
    """Parse an executable list into its paths.

    Grammar: ``parse_core_manifest``'s, with no tree line: UTF-8 text with LF
    line endings only, ending in a newline, one or more repository-root
    relative paths, one per line, each passing ``path_problem`` (so no
    comment, padding, mode, hash or glob can pass as a path), sorted
    ascending by byte value with no duplicates and no two equal after
    ``str.casefold()``; no empty line. Raises ValueError naming the line.
    """
    trees, paths = _parse_listing(data, SETTINGS.executables or "executable list")
    if trees:
        raise ValueError(f"line 1: tree line tree {trees[0]}/ in an executable list")
    return paths


def _parse_listing(data: bytes, what: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The shared grammar of ``parse_core_manifest`` and ``parse_executables``."""
    text = _text(data, what)
    trees: list[str] = []
    paths: list[str] = []
    # Each path by its casefolded form, for case-only duplicates.
    folded: dict[str, str] = {}
    for number, line in enumerate(text[:-1].split("\n"), 1):
        if line == "":
            raise ValueError(f"line {number}: empty line")
        if line == "tree" or line.startswith("tree "):
            if paths:
                raise ValueError(f"line {number}: tree line after the first path")
            problem = _tree_problem(line[len("tree "):], trees)
            if problem is not None:
                raise ValueError(f"line {number}: {problem}")
            trees.append(line[len("tree "):-1])
            continue
        problem = path_problem(line)
        if problem is not None:
            raise ValueError(f"line {number}: path {line!r} {problem}")
        if paths:
            if line == paths[-1]:
                raise ValueError(f"line {number}: duplicate path {line}")
            if line.encode("utf-8") < paths[-1].encode("utf-8"):
                raise ValueError(f"line {number}: paths are not sorted ({line} after {paths[-1]})")
        other = folded.get(line.casefold())
        if other is not None:
            raise ValueError(
                f"line {number}: paths {other} and {line} are equal after casefold "
                "(case_duplicate)"
            )
        folded[line.casefold()] = line
        paths.append(line)
    if not paths:
        raise ValueError("no paths")
    for folder in trees:
        if not any(under(path, folder) for path in paths):
            raise ValueError(f"tree {folder}/ has no path under it")
    return tuple(trees), tuple(paths)


def read_pin(root: Path) -> Pin:
    path = root / SETTINGS.pin_name
    try:
        if path.is_symlink():
            raise PinError(f"{SETTINGS.pin_name} is a symlink")
        data = path.read_bytes()
    except OSError as exc:
        raise PinError(f"cannot read {SETTINGS.pin_name}: {exc.strerror or exc}") from exc
    return parse_pin(data)


def blob_id(data: bytes) -> str:
    """The git blob id of ``data``, as ``git hash-object`` computes it."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _git_env() -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in _GIT_LOCATION_ENV
        and not key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))
    }
    # Replacement objects off, overriding whatever value the caller passed:
    # a refs/replace ref in a checkout would otherwise map a commit to
    # another tree while its sha, tags and ancestry still read as pinned.
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    # Keep the unsupported-option diagnostic untranslated for the git floor.
    env["LC_ALL"] = "C"
    env.pop("LANGUAGE", None)
    return env


def _run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[bytes]:
    # Lazy fetch is off by --no-lazy-fetch: objects the repository does not
    # hold read as missing and are refused, never fetched, including a partial
    # clone's own blobs. Git 2.45 or newer is required; an unsupported option
    # is refused by name, without retrying.
    try:
        result = subprocess.run(
            ["git", "--no-replace-objects", "--no-lazy-fetch", *args],
            cwd=cwd,
            env=_git_env(),
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise CheckError(f"git is not available: {exc.strerror or exc}") from exc
    if result.returncode == 129 and b"unknown option: --no-lazy-fetch" in result.stderr:
        raise CheckError("git 2.45 or newer is required")
    return result


def _detail(result: subprocess.CompletedProcess[bytes]) -> str:
    lines = result.stderr.decode("utf-8", "replace").strip().splitlines()
    return lines[-1] if lines else f"exit {result.returncode}"


def _git(args: list[str], cwd: Path) -> bytes:
    result = _run_git(args, cwd)
    if result.returncode != 0:
        raise CheckError(f"git {' '.join(args)} failed in {cwd}: {_detail(result)}")
    return result.stdout


def resolve_commit(checkout: Path, revision: str) -> str | None:
    """The full sha ``revision`` names in ``checkout``, or None when it has no such commit."""
    result = _run_git(
        ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{revision}^{{commit}}"],
        checkout,
    )
    value = result.stdout.decode("ascii", "replace").strip()
    return value if result.returncode == 0 and _SHA.fullmatch(value) else None


def _require_top(root: Path) -> None:
    """Exit 2 unless ``root`` is the top of a git work tree."""
    result = _run_git(["rev-parse", "--show-toplevel"], root)
    if result.returncode != 0:
        raise CheckError(f"{root} is not the top of a git work tree ({_detail(result)})")
    top = result.stdout.decode("utf-8", "replace").strip()
    if Path(top).resolve() != root.resolve():
        raise CheckError(f"{root} is not the top of a git work tree (git reports {top})")


def _index_entries(root: Path) -> dict[str, list[tuple[str, str]]]:
    """Every index entry of the repository: path -> [(mode, stage)]."""
    output = _git(["ls-files", "-s", "-z"], root)
    entries: dict[str, list[tuple[str, str]]] = {}
    for record in output.split(b"\0"):
        if not record:
            continue
        meta, _, name = record.partition(b"\t")
        fields = meta.decode("ascii", "replace").split()
        if len(fields) != 3 or not name:
            raise CheckError(f"cannot read git ls-files entry {record!r}")
        entries.setdefault(os.fsdecode(name), []).append((fields[0], fields[2]))
    return entries


def _lstat(root: Path, relative: str) -> os.stat_result | None:
    """lstat of a repository path, or None when nothing is there."""
    try:
        return (root / relative).lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise CheckError(f"cannot stat {relative}: {exc.strerror or exc}") from exc


def _symlinked_prefix(root: Path, relative: str) -> str | None:
    """The first component of ``relative``, from the root down, that is a
    symlink, or None (also when the path stops existing before one)."""
    parts = relative.split("/")
    for end in range(1, len(parts) + 1):
        prefix = "/".join(parts[:end])
        info = _lstat(root, prefix)
        if info is None:
            return None
        if stat.S_ISLNK(info.st_mode):
            return prefix
    return None


def _join(folder: str, name: str) -> str:
    """A repository path from its folder (empty at the root) and a name."""
    return f"{folder}/{name}" if folder else name


def _list_folder(root: Path, relative: str) -> list[str]:
    """The names directly in a repository folder on disk; none when nothing,
    or no folder, is there. Any other error listing it is exit 2."""
    try:
        return sorted(os.listdir(root / relative if relative else root))
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError as exc:
        raise CheckError(f"cannot list {relative or '.'}: {exc.strerror or exc}") from exc


def is_compiled_twin(filename: str, name: str) -> bool:
    """Whether a file beside ``<name>.py`` is a compiled or sourceless module
    some Python imports as ``<name>``, for any version or platform. Both
    names are casefolded first: a case-insensitive filesystem opens either."""
    filename, name = filename.casefold(), name.casefold()
    if filename in {name + suffix for suffix in SHADOW_EXACT_SUFFIXES}:
        return True
    if filename.startswith(name + SHADOW_DEBUG_PREFIX) and filename.endswith(SHADOW_DEBUG_ENDING):
        return True
    return filename.startswith(name + ".") and filename.endswith(SHADOW_EXTENSION_ENDINGS)


def _untracked_warns(relative: str) -> bool:
    """Whether an untracked file (relative to its ``tree`` folder) is on the
    allow-list that warns instead of failing: a file named exactly
    ``.DS_Store``, or any file under a folder named exactly ``.pytest_cache``."""
    parts = relative.split("/")
    return parts[-1] == UNTRACKED_WARN_FILE or UNTRACKED_WARN_FOLDER in parts[:-1]


def executable_modes(paths, data: bytes | None, blob: str | None) -> dict[str, str] | None:
    """The git mode each of ``paths`` must have, or None when the list's
    bytes are not authenticated.

    ``data`` is the executable list's bytes as read (None when no regular file
    was read) and ``blob`` the id they must hash to (the pinned one; None when
    nothing pins it, or the source commit holds no list). A client with no
    executable list gets ``100644`` for every path. For a client with one the
    list is mandatory: ``lanes_executables_missing`` when ``paths`` does not
    hold it or ``blob`` is None. Bytes that do not hash to ``blob`` return None
    and are never parsed; the caller's copy check reports them. Authenticated
    bytes off ``parse_executables``' grammar refuse
    ``lanes_executables_grammar``; a listed path that is not one of ``paths``,
    or names the list, the pin or the source manifest, refuses
    ``lanes_executables_scope``. Every other path is ``100644``.
    """
    name = SETTINGS.executables
    if name is None:
        return {path: FILE_MODE for path in paths}
    if name not in paths or blob is None:
        raise ContractError(
            "lanes_executables_missing", name,
            f"the executable list is not a member of {SETTINGS.pin_name}, of the source's "
            f"{SETTINGS.manifest} or of the source tree; it is mandatory",
        )
    if data is None or blob_id(data) != blob:
        return None
    try:
        listed = parse_executables(data)
    except ValueError as exc:
        raise ContractError("lanes_executables_grammar", name, str(exc)) from exc
    controls = {control.casefold() for control in (name, SETTINGS.pin_name, SETTINGS.manifest)}
    for path in listed:
        if path not in paths or path.casefold() in controls:
            raise ContractError(
                "lanes_executables_scope", path,
                "the executable list names a path that is not a member, or a vendoring control",
            )
    named = set(listed)
    return {path: EXEC_MODE if path in named else FILE_MODE for path in paths}


def check_entry_modes(
    tree: dict[str, tuple[str, str, str]], paths, modes: dict[str, str] | None
) -> None:
    """The executable-list contract at a source commit.

    ``tree`` is the commit's full listing, tree entries included. Every path
    of ``paths`` the commit holds must be a regular blob (``100644`` or
    ``100755``), and the executable list itself a ``100644`` blob, else
    ``lanes_executables_kind``: a symlink, a gitlink or a folder is never a
    member. With ``modes`` (from ``executable_modes``), every path the list
    names must be at the commit (``lanes_executables_absent``) and every path
    the commit holds must carry exactly its mode (``lanes_executables_mode``),
    read from the listing, never from a checkout's file bits.
    """
    name = SETTINGS.executables
    for path in paths:
        entry = tree.get(path)
        if entry is not None and (
            entry[1] != "blob" or entry[0] not in REGULAR_MODES
            or (path == name and entry[0] != FILE_MODE)
        ):
            raise ContractError(
                "lanes_executables_kind", path,
                f"is {entry[0]} {entry[1]} at the commit, not a regular file blob"
                + (" at 100644" if path == name else ""),
            )
    if modes is None:
        return
    for path in paths:
        entry = tree.get(path)
        if entry is None:
            if modes[path] == EXEC_MODE:
                raise ContractError(
                    "lanes_executables_absent", path,
                    "the executable list names it and the commit does not hold it",
                )
            continue
        if entry[0] != modes[path]:
            raise ContractError(
                "lanes_executables_mode", path,
                f"is {entry[0]} at the commit and the executable list makes it {modes[path]}",
            )


def _executable_on_disk(st_mode: int, expected: str) -> bool:
    """Whether a file's bits read as executable for ``expected``: the owner's
    bit (what git reads) for a 100755 member, any bit for a 100644 one."""
    return bool(st_mode & (0o100 if expected == EXEC_MODE else 0o111))


def offline_drift(root: Path, pin: Pin) -> tuple[list[tuple[str, str]], list[str]]:
    """(kind, repository path) for every way the files differ from the pin,
    and the repository paths of untracked entries on the warning allow-list
    (warnings, not drift)."""
    _require_top(root)
    drift: set[tuple[str, str]] = set()
    symlinks: set[str] = set()

    def behind_symlink(path: str) -> bool:
        return any(path == link or under(path, link) for link in symlinks)

    # Symlinks on the way down to every tree folder and every manifest path.
    for target in (*pin.trees, *pin.manifest):
        prefix = _symlinked_prefix(root, target)
        if prefix is not None:
            symlinks.add(prefix)

    # Everything on disk under the tree folders. A folder is never an entry of
    # its own: one holding nothing, or only such folders, is not drift (git
    # tracks no folders), and what a folder holds is reported by name below.
    on_disk: set[str] = set()
    other: set[str] = set()

    def walk_error(exc: OSError) -> None:
        raise CheckError(f"cannot list {exc.filename}: {exc.strerror or exc}")

    for tree in pin.trees:
        if behind_symlink(tree):
            continue
        info = _lstat(root, tree)
        if info is None:
            continue
        if not stat.S_ISDIR(info.st_mode):
            drift.add(("extra", tree))
            continue
        for directory, dirnames, filenames in os.walk(root / tree, onerror=walk_error):
            base = Path(directory)
            relative_dir = base.relative_to(root).as_posix()
            kept: list[str] = []
            for name in dirnames:
                if (base / name).is_symlink():
                    symlinks.add(f"{relative_dir}/{name}")
                elif name != SILENT_FOLDER:
                    kept.append(name)
            dirnames[:] = kept
            for name in filenames:
                relative = f"{relative_dir}/{name}"
                entry = _lstat(root, relative)
                if entry is None:
                    raise CheckError(f"cannot stat {relative}: it vanished during the check")
                if stat.S_ISLNK(entry.st_mode):
                    symlinks.add(relative)
                elif stat.S_ISREG(entry.st_mode):
                    on_disk.add(relative)
                else:
                    other.add(relative)

    index = _index_entries(root)
    for link in symlinks:
        drift.add(("symlink", link))

    # Every manifest path: presence and bytes. Only a regular file that no
    # symlink leads to is opened; the executable list's bytes are kept from it.
    regular: dict[str, int] = {}
    listed: bytes | None = None
    for path, blob in sorted(pin.manifest.items()):
        if behind_symlink(path):
            continue
        info = _lstat(root, path)
        if info is None or not stat.S_ISREG(info.st_mode):
            drift.add(("missing", path))
            continue
        regular[path] = info.st_mode
        try:
            data = (root / path).read_bytes()
        except OSError as exc:
            raise CheckError(f"cannot read {path}: {exc.strerror or exc}") from exc
        if blob_id(data) != blob:
            drift.add(("changed", path))
        if path == SETTINGS.executables:
            listed = data

    # Every manifest path's mode, on disk and in the index, against the mode
    # the authenticated list gives it (100644 for every path of a client with
    # no list). An unauthenticated list gives no modes: the list itself already
    # fails above, and each index entry must still be one stage-0 regular file.
    modes = executable_modes(
        pin.manifest, listed,
        pin.manifest.get(SETTINGS.executables) if SETTINGS.executables is not None else None,
    )
    for path in sorted(pin.manifest):
        if behind_symlink(path) or (path not in regular and path not in index):
            continue
        expected = None if modes is None else modes[path]
        if expected is not None and path in regular and (
            _executable_on_disk(regular[path], expected) != (expected == EXEC_MODE)
        ):
            drift.add(("mode", path))
        entries = index.get(path, [])
        wanted = REGULAR_MODES if expected is None else (expected,)
        if not (len(entries) == 1 and entries[0][1] == "0" and entries[0][0] in wanted):
            if any(mode == "120000" for mode, _ in entries):
                drift.add(("symlink", path))
            else:
                drift.add(("mode", path))

    # Anything beside a vendored module that Python can import in its place:
    # a package folder, a compiled or sourceless module file, or a committed
    # bytecode cache of the same name. Tracked paths and names on disk are
    # compared casefolded, because a case-insensitive filesystem opens any
    # case variant. Untracked caches are outside the check.
    tracked_folders: dict[str, set[str]] = {}
    tracked_children: dict[str, set[str]] = {}
    for path in index:
        parts = path.split("/")
        for end in range(1, len(parts)):
            ancestor = "/".join(parts[:end])
            tracked_folders.setdefault(ancestor.casefold(), set()).add(ancestor)
        tracked_children.setdefault(path.rpartition("/")[0].casefold(), set()).add(path)
    for path in pin.manifest:
        if not path.endswith(".py"):
            continue
        folder = path[: -len(".py")]
        if behind_symlink(folder):
            continue
        directory, _, name = folder.rpartition("/")
        listed = _list_folder(root, directory)
        for entry in listed:
            if entry.casefold() != name.casefold():
                continue
            info = _lstat(root, _join(directory, entry))
            if info is not None and (stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)):
                drift.add(("shadow", _join(directory, entry) + "/"))
        for tracked in tracked_folders.get(folder.casefold(), set()):
            drift.add(("shadow", tracked + "/"))
        beside = tracked_children.get(directory.casefold(), set()) | {
            _join(directory, entry) for entry in listed
        }
        for candidate in beside:
            if is_compiled_twin(candidate.rpartition("/")[2], name):
                drift.add(("shadow", candidate))
        cache_prefix = name.casefold() + "."
        for tracked in tracked_children.get(_join(directory, SILENT_FOLDER).casefold(), set()):
            if tracked.rpartition("/")[2].casefold().startswith(cache_prefix):
                drift.add(("shadow", tracked))

    # Under the tree folders only: what the manifest does not list.
    warned: list[str] = []
    in_trees = {path for path in index if tree_of(path, pin.trees) is not None}
    for path in sorted((on_disk | other | in_trees) - set(pin.manifest)):
        if path in symlinks:
            continue
        if path in index:
            drift.add(("extra", path))
            continue
        tree = tree_of(path, pin.trees)
        if tree is None:
            raise CheckError(f"internal: {path} is under no tree folder")
        if _untracked_warns(path[len(tree) + 1:]):
            warned.append(path)
        else:
            drift.add(("untracked", path))
    return sorted(drift, key=lambda item: (item[1], item[0])), warned


def _ls_tree(source: Path, sha: str, folders: bool = False) -> dict[str, tuple[str, str, str]]:
    """Every file entry of the commit's tree: path -> (mode, type, object id).
    Other callers (the carve scripts) read this listing as files only. With
    ``folders`` (only the executable-list contract asks), folder entries are
    listed too (``-t``), so a member that is a folder at the commit reads as
    one rather than as absent."""
    shape = ["-r", "-t"] if folders else ["-r"]
    output = _git(["ls-tree", *shape, "-z", "--full-tree", sha], source)
    tree: dict[str, tuple[str, str, str]] = {}
    for record in output.split(b"\0"):
        if not record:
            continue
        meta, _, name = record.partition(b"\t")
        fields = meta.decode("ascii", "replace").split()
        if len(fields) != 3 or not name:
            raise CheckError(f"cannot read git ls-tree entry {record!r}")
        tree[os.fsdecode(name)] = (fields[0], fields[1], fields[2])
    return tree


def check_reserved(paths) -> None:
    """Refuse leaf-owned controls in a core pin or source manifest."""
    for path in paths:
        if path.casefold() in JOB_HOST_GATES:
            raise CheckError(f"reserved {path}: is a job-host vendoring control")
        if path.casefold() in LANES_GATES:
            raise CheckError(f"reserved {path}: is a lanes vendoring control")
        if path.casefold() in JOINT_GATES:
            raise CheckError(f"reserved {path}: is a loop-seats vendoring control")


def source_drift(source: Path, pin: Pin) -> list[tuple[str, str]]:
    """(kind, detail) for every way the core at the pinned commit differs from the pin."""
    if not source.is_dir():
        raise CheckError(f"source checkout {source} is not a directory")
    if resolve_commit(source, pin.sha) != pin.sha:
        raise CheckError(f"source checkout {source} does not have the pinned commit {pin.sha}")
    tree = _ls_tree(source, pin.sha, folders=SETTINGS.executables is not None)
    entry = tree.get(SETTINGS.manifest)
    if entry is None or entry[:2] != ("100644", "blob"):
        raise CheckError(f"{SETTINGS.manifest} at {pin.sha}: not a 100644 file at the commit")
    try:
        trees, paths = parse_core_manifest(_git(["cat-file", "blob", entry[2]], source))
    except ValueError as exc:
        raise CheckError(f"{SETTINGS.manifest} at {pin.sha}: {exc}") from exc
    check_reserved(paths)
    modes: dict[str, str] | None = {path: FILE_MODE for path in paths}
    name = SETTINGS.executables
    if name is not None:
        # The release contract: kinds first, then the list, authenticated
        # against the pinned blob before it is parsed, then each member's mode.
        check_entry_modes(tree, paths, None)
        listed = tree.get(name) if name in paths else None
        data = _git(["cat-file", "blob", listed[2]], source) if listed is not None else None
        modes = executable_modes(paths, data, pin.manifest.get(name) if listed is not None else None)
        check_entry_modes(tree, paths, modes)
    drift: set[tuple[str, str]] = set()
    for path in paths:
        found = tree.get(path)
        wanted = REGULAR_MODES if modes is None else (modes[path],)
        if found is None or found[1] != "blob" or found[0] not in wanted:
            drift.add(("mode", path))
        if path not in pin.manifest:
            drift.add(("missing", path))
        elif found is not None and pin.manifest[path] != found[2]:
            drift.add(("changed", path))
    for path in set(pin.manifest) - set(paths):
        drift.add(("extra", path))
    for folder in set(trees) - set(pin.trees):
        drift.add(("tree", f"{folder}/ is a tree in the {SETTINGS.name}'s {SETTINGS.manifest} but not in the pin"))
    for folder in set(pin.trees) - set(trees):
        drift.add(("tree", f"{folder}/ is a tree in the pin but not in the {SETTINGS.name}'s {SETTINGS.manifest}"))
    tagged = resolve_commit(source, f"refs/tags/{pin.tag}")
    if tagged is None:
        drift.add(("tag", f"{pin.tag} is not a tag (refs/tags/{pin.tag}) in the source checkout"))
    elif tagged != pin.sha:
        drift.add(("tag", f"{pin.tag} resolves to {tagged}, not the pin sha {pin.sha}"))
    main = resolve_commit(source, CORE_MAIN_REF)
    if main is None:
        drift.add(("main", f"{pin.sha}: the source checkout has no {CORE_MAIN_REF}"))
    else:
        result = _run_git(["merge-base", "--is-ancestor", pin.sha, main], source)
        if result.returncode == 1:
            drift.add(("main", f"{pin.sha} is not on the {SETTINGS.name}'s main ({CORE_MAIN_REF} is {main})"))
        elif result.returncode != 0:
            raise CheckError(
                f"git merge-base --is-ancestor failed in {source}: {_detail(result)}"
            )
    return sorted(drift, key=lambda item: (item[1], item[0]))


def run(source: Path | None, required_tree: str | None = None) -> int:
    root = REPO_ROOT
    try:
        pin = read_pin(root)
    except PinError as exc:
        print(f"{SETTINGS.prefix} ERROR: {SETTINGS.pin_name}: {exc}", file=sys.stderr)
        return 2
    try:
        if required_tree is not None and required_tree not in pin.trees:
            raise CheckError(f"required_tree_missing: {required_tree}/ is not an owned tree")
        check_reserved(pin.manifest)
        drift, warned = offline_drift(root, pin)
        pinned = source_drift(source, pin) if source is not None else []
    except CheckError as exc:
        print(f"{SETTINGS.prefix} ERROR: {exc}", file=sys.stderr)
        return 2
    for path in warned:
        print(
            f"{SETTINGS.prefix} warning: untracked {path} is not a vendored file; "
            "it does not fail the check, remove it",
            file=sys.stderr,
        )
    for kind, path in drift:
        print(f"{SETTINGS.prefix} drift: {kind} {path}")
    for kind, detail in pinned:
        label = {"tag": "pin tag", "main": "pin sha", "tree": "pin tree"}.get(
            kind, f"pin manifest {kind}"
        )
        print(f"{SETTINGS.prefix} drift: {label} {detail}")
    if drift or pinned:
        print(
            f"{SETTINGS.prefix} FAIL: {len(drift) + len(pinned)} drifted path(s) against "
            f"{pin.repo}@{pin.sha}; never edit a vendored {SETTINGS.name} file by hand: change it in "
            f"the {SETTINGS.name} repository and bump the pin"
        )
        return 1
    checked = (
        f" and the source checkout's {SETTINGS.manifest}, tree, tag and {CORE_MAIN_REF}"
        if source is not None
        else ""
    )
    print(
        f"{SETTINGS.prefix} ok: the vendored {SETTINGS.name} matches {SETTINGS.pin_name}{checked} "
        f"({pin.repo}@{pin.sha} tag {pin.tag}, {len(pin.manifest)} files, "
        f"{len(pin.trees)} trees)"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=SETTINGS.description
    )
    parser.add_argument(
        "--source",
        type=Path,
        help=SETTINGS.source_help,
    )
    parser.add_argument(
        "--require-tree",
        help="require this exact owned tree with a nonempty manifest subset",
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    return run(args.source, args.require_tree)


if __name__ == "__main__":
    sys.exit(main())
