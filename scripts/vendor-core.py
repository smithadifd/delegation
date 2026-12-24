#!/usr/bin/env python3
"""Bump the vendored harness core to a release tag of the core repository.

Usage: vendor-core.py CORE_CHECKOUT TAG [--plan]

The bump reads the core checkout at the tag and this repository at HEAD, and
plans the change that makes every vendored path the core's blob at the tagged
commit and ``core-vendor.pin`` name that tag. ``--plan`` prints one line per
path the old pin or the new manifest lists (``write``, ``rewrite``, ``adopt``,
``noop``, ``delete`` or ``mode``, then the path), the pin's line, and one
``untagged:`` line per manifest path whose nearest ``layers.json`` entry
carries no core-carried tag, and exits 0; it writes nothing into this
repository or the core's (no object, no file, no ref, no index byte). The
core-carried tags are ``"core": true``, ``"vendored": "core"`` and
``"vendored": "ledger"``. ``"vendored": "job-host"`` and ``"vendored":
"lanes"`` (the files that cross to the job-host and lanes leaf repositories)
are accepted and are not core-carried, so a manifest path under either prints
an ``untagged:`` line; no ``core:true`` or ``vendored:core`` entry may sit
below a lanes-tagged entry either. Each vendored value has
its place, the path rule ``scripts/check-layers.py`` and
``scripts/core-manifest.py`` hold too: ``"ledger"`` only at or under
``skills/_lib/ledger``, where neither ``"core": true`` nor ``"vendored":
"core"`` may sit, and ``"job-host"`` only at or under ``launchd-kit`` or
``job-host`` (a key with its trailing slashes removed that is the folder or
starts with the folder and a slash); an entry off its place refuses
``layers_unreadable``. A ``"job-host"`` entry must have no ``loop_recipe``
field (even false), must not be named ``jobs``, and must not have level 3;
these combinations also refuse ``layers_unreadable``. No ``core:true`` or
``vendored:core`` entry may sit below any strict job-host-tagged ancestor,
even through an untagged entry; reverse nesting remains legal. This
structural refusal does not prove job-host dependency closure.

In descriptor-managed toolkits, admission also resolves the proposed tree.
The lanes and loop-seats entry points accept ``--controls SHA`` to include
the reviewed layers, descriptor and suite state from a direct child of the
captured HEAD. These are consumer metadata, not upstream manifest members.

Without ``--plan`` the bump also builds: it writes the release's blobs into
this repository's object store by id, builds the new tree in a private index
(``read-tree`` of the HEAD commit, one ``update-index --index-info`` feed,
``write-tree``), reads that tree back and checks it holds exactly the plan,
commits it with HEAD's commit as the parent and the subject ``chore: vendor
core <TAG>``, and points ``refs/heads/core-vendor/<TAG>`` at the commit with a
compare-and-swap. It then prints the plan, the commit id and the two next
steps, each word quoted for a POSIX shell so the lines paste as printed::

  git merge --ff-only --no-overwrite-ignore core-vendor/<TAG>
  scripts/check-core-vendor.py --source <CORE_CHECKOUT>

The build writes objects and that one ref (with its reflog) and nothing else:
no file under the working tree, no byte of ``.git/index``, no other ref, no
configuration; the ref is the last write. A tree equal to HEAD's prints
``noop: already at <TAG>`` and writes no commit and no ref. An existing
``core-vendor/<TAG>`` whose commit is the tool's, with HEAD as its parent and
the same tree, is reused. The noop, the reuse and the built commit are each
decided from the HEAD the run resolved, so before it reports any of them, and
before it makes the commit, the bump reads HEAD again and refuses
``head_moved`` when it names another commit. The merge is git's own and the
bump never runs it: git refuses a path with local or staged changes, an
untracked file where the bump adds one, unmerged entries and a moved HEAD, and
``--no-overwrite-ignore`` makes it refuse, with the ignore rules live at the
merge, to replace an untracked ignored file, which is why the plan's
``ignored`` rule needs only HEAD's committed rules. The commit is never signed.

The run's one creation outside the object store and the ref is a private
temporary folder, removed on exit, which must lie outside this repository's
work tree and git folders and outside the core checkout (``internal TMPDIR``
refuses before anything is written otherwise). It holds the private index, an
empty hooks folder, and the tree where HEAD's committed ``.gitignore`` files
are laid out to decide the ``ignored`` rule. Every build call runs with
``core.hooksPath`` at that empty folder, so no hook runs; the index calls also
run with ``core.splitIndex``, ``index.sparse``, ``core.sparseCheckout`` and
``core.fsmonitor`` off.

Inputs, and nothing else, decide the plan: the core's tree at the tag (read by
id), the core's ``refs/remotes/origin/main`` as last fetched (the bump never
fetches), this repository's HEAD commit and its full tree listing, and the
pin, ``layers.json`` and ``.gitignore`` blobs at HEAD. The index, the working
tree, ``.git/info/exclude`` and the ignore files named by configuration are
never read. HEAD is resolved once, and every later read of this repository
names that commit's id (the private index is read from it and the commit's
parent is it), so a branch moved during the run cannot change the tree the
bump decides from (the one later read of HEAD itself is the ``head_moved``
check that it still names that id). Every git call runs with replacement
objects off, in the drift check's git environment with every
``GIT_TRACE``-prefixed variable removed, ``GIT_TRACE2``, ``GIT_TRACE2_EVENT``
and ``GIT_TRACE2_PERF`` set to ``0``. Lazy fetching is off by the
``--no-lazy-fetch`` option on every git call: an object the repository does
not hold reads as missing and is refused, never fetched into its store. Git
2.45 or newer is required; an older git rejects the option and refuses every
read. No repository path is ever a git argument (paths travel on stdin).

Per path ``p`` of the old pin ``O`` and the new manifest ``N``, against HEAD's
entry ``h`` at ``p``:

  added (in N only)    absent: write; ``100644`` blob N[p]: adopt;
                       ``100755`` blob N[p]: mode; anything else: unowned
  kept (in O and N)    ``100644`` blob O[p]: rewrite, or noop when O[p] is
                       N[p]; anything else: head_drift
  dropped (in O only)  ``100644`` blob O[p]: delete; anything else: head_drift
  the pin              absent (first vendor): write; a ``100644`` blob:
                       rewrite, or noop when the rendering is that blob

A client whose drift check carries an executable list (the check's
``SETTINGS.executables``) reads each path's mode from it instead of
``100644``: the new modes from the release's list at the tagged commit, held
to the check's ``executable_modes`` and ``check_entry_modes`` (their
``lanes_executables_*`` refusals, exit 2), and the old modes from HEAD's list
blob, authenticated against the old pin (bytes that are not the old pin's are
``head_drift`` on the list). The table then compares mode and blob together:
an added path at the release's mode and blob is adopt, and one with the
release's blob at the other mode refuses ``unowned`` (a first adoption never
changes a mode); a kept path at its old mode and blob is rewrite when the blob
changes, ``mode`` when only the mode changes (either way), noop otherwise; a
dropped path at its old mode and blob is delete. The build writes each path at
its new mode and the read-back checks that mode.

Refusals, in this order, each one line ``core vendor bump: refused: <rule>
<path>: <why>; remedy: <by-hand step>`` and exit 2:

  no_head            HEAD names no commit;
  core_tag           TAG is not ``v<major>.<minor>.<patch>[-<pre>]``, not a
                     valid ref name, not a tag of the core, not a commit, or
                     the core has no ``refs/remotes/origin/main`` or the
                     tagged commit is not on it;
  manifest           ``.core-manifest`` at the commit is not a ``100644``
                     blob or breaks its grammar; a listed path is not a
                     ``100644`` blob there (blob_kind) or its bytes do not
                     hash to its id (blob_hash);
  old_pin_grammar    HEAD's pin is not a ``100644`` blob, breaks the pin
                     grammar, or names another core repository;
  grammar            a path or tree folder the drift check's path rules
                     refuse, re-applied here so a check lacking a rule
                     still refuses;
  reserved           a path of the vendoring itself (the core's, the job-host
                     leaf's and the lanes leaf's controls);
  nested             a file path of the bump above another one, above an
                     entry at HEAD, or under a file, symlink or gitlink at
                     HEAD (tree folders are outside this rule);
  collision          a path of the bump, or a folder above it, equal after
                     casefold to a different name of the bump or of HEAD;
  tree_extra         an entry at HEAD under a tree folder of the release that
                     neither the release nor the old pin lists (the drift
                     check fails it as ``extra`` once the release is pinned);
  layers_unreadable  ``layers.json`` at HEAD missing, unreadable or with a
                     malformed entry, or a vendored tag off its place;
  unowned            HEAD has its own entry at a path the release adds;
  head_drift         HEAD's entry at a pinned path is not the pinned blob at
                     ``100644`` (a committed edit, mode change, deletion or
                     symlink);
  ignored            a path the release adds matches HEAD's committed
                     ``.gitignore`` rules;
  internal           a git result the bump cannot read, or a private folder it
                     cannot make; nothing was written.

The build's own refusals, also exit 2, leave at most unreferenced objects in
the store (no commit is referenced and no ref moves):

  internal           a written blob's id is not the manifest's, git refuses the
                     private index or its tree, or the tree read back is not
                     exactly the plan (a planned entry missing or different, a
                     dropped path present, a changed path the plan did not
                     name);
  nested             the tree read back lost an entry of HEAD outside the
                     bump's paths;
  collision          the tree read back holds a name equal after casefold to a
                     different name of the bump;
  tree_extra         the tree read back holds a path under a tree folder of
                     the release that the release does not list;
  ref_foreign        ``refs/heads/core-vendor/<TAG>`` is a symbolic ref, or
                     its commit's subject is not ``chore: vendor core <TAG>``;
  identity           ``git commit-tree`` fails and ``git var`` finds no
                     configured author or committer identity (any other
                     commit-tree failure is internal);
  ref_changed        the ref moved between its read and the compare-and-swap,
                     or git could not update it;
  head_moved         HEAD no longer names the commit the run resolved, read
                     before the noop, the reuse or the commit is reported or
                     made; read once more after the ref is written, where it
                     is the one refusal that leaves the ref behind (naming the
                     commit built on the old HEAD; a rerun builds on the new
                     HEAD and moves the ref with a compare-and-swap).
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import re
import runpy
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECK_PATH = REPO_ROOT / "scripts" / "check-core-vendor.py"
LAYERS = "layers.json"
GITIGNORE = ".gitignore"
FILE = ("100644", "blob")
EXEC = ("100755", "blob")
ZERO = "0" * 40
# Set on every git call, after every GIT_TRACE-prefixed variable is removed:
# an environment value of 0 also overrides a trace2 target in the system or
# global configuration.
TRACE2_OFF = {"GIT_TRACE2": "0", "GIT_TRACE2_EVENT": "0", "GIT_TRACE2_PERF": "0"}
# On the three calls that read or write the private index: no shared index
# file in the git folder, a full (not sparse) index whatever the checkout's
# sparse settings, and no file system monitor program run.
INDEX_OVERRIDES = (
    "-c", "core.splitIndex=false",
    "-c", "index.sparse=false",
    "-c", "core.sparseCheckout=false",
    "-c", "core.fsmonitor=false",
)
# Where the temporary folder is taken from: tempfile.tempdir when it is set,
# else the first of these variables that is set, else the first of these
# folders that exists. That is Python's candidate order but not its choice:
# tempfile.gettempdir() writes a test file into each candidate to find one it
# can use and skips one it cannot (a write before the folder is checked),
# while the bump takes the first candidate as given, never the current folder,
# and refuses (internal temporary folder) when it cannot make its folder there.
TMP_VARIABLES = ("TMPDIR", "TEMP", "TMP")
TMP_FALLBACKS = ("/tmp", "/var/tmp", "/usr/tmp")
VENDORED_VALUES = ("ledger", "core", "job-host", "lanes", "loop-seats")
# The leaf tags no core-carried entry may sit below.
LEAF_TAGS = ("vendored:job-host", "vendored:lanes", "vendored:loop-seats")
# Where the vendored values may sit: "ledger" only at or under LEDGER_LEAF
# (where neither "core": true nor "vendored": "core" may sit), "job-host" only
# at or under JOB_HOST_FOLDERS. scripts/check-layers.py and
# scripts/core-manifest.py hold the same rule.
LEDGER_LEAF = "skills/_lib/ledger"
JOB_HOST_FOLDERS = ("launchd-kit", "job-host")
_SHA = re.compile(r"[0-9a-f]{40}")
_COMPONENT = re.compile(r"[A-Za-z0-9._-]+")
# The drift check's own path rules, kept here as well so the bump fails closed
# against a check it loads that lacks one of them.
_GIT_DIR = ".git"
_GIT_CONFIG_FILES = frozenset({".gitattributes", ".gitmodules", ".gitignore"})
_CI_FOLDER = ".github"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    # Loading the check must not write a bytecode cache beside it: the plan
    # writes nothing into the repository.
    sys.dont_write_bytecode = True
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


try:
    CHECK = _load("vendor_core_check", CHECK_PATH)
    LOAD_ERROR = ""
except Exception as exc:  # any failure to load the check refuses every run
    CHECK = None
    LOAD_ERROR = f"{type(exc).__name__}: {exc}"

# A leaf's ownership admission, or None (the core and job-host have none):
# called as ADMIT(paths, trees, head_listing, root) with the plan's paths and
# the release's tree folders, before any construction, reading only blobs of
# the HEAD the run resolved; it raises a Refusal.
ADMIT = None

@dataclass(frozen=True)
class VendorSettings:
    prefix: str = "core vendor bump:"
    gate_set: tuple[str, ...] = (
        "core-vendor.pin", ".core-manifest", "layers.json",
        "scripts/check-core-vendor.py", "scripts/vendor-core.py",
        "scripts/check-layers.py", "scripts/core-manifest.py",
        "scripts/tests/test_check_core_vendor.py", "scripts/tests/test_vendor_core.py",
        "job-host-vendor.pin", ".job-host-manifest",
        "scripts/check-job-host-vendor.py", "scripts/vendor-job-host.py",
        "scripts/tests/test_check_job_host_vendor.py", "scripts/tests/test_vendor_job_host.py",
        "lanes-vendor.pin", ".lanes-manifest", ".lanes-executables",
        "scripts/check-lanes-vendor.py", "scripts/vendor-lanes.py",
        "scripts/tests/test_check_lanes_vendor.py", "scripts/tests/test_vendor_lanes.py",
        "loop-seats-vendor.pin", ".loop-seats-manifest", ".loop-seats-executables",
        "vendor-parts.json", "scripts/ci/part-suite-state.json", "scripts/part_resolver.py",
        "scripts/check-loop-seats-vendor.py", "scripts/vendor-loop-seats.py",
    )
    carried_tags: tuple[str, ...] = ("core", "vendored:core", "vendored:ledger")
    untagged: str = 'untagged: {} (add "core": true or "vendored": "core" to its layers.json entry)'
    pin_name: str = "core-vendor.pin"
    manifest: str = ".core-manifest"
    repo: str = f"{CHECK.REPO_OWNER}/harness-core" if CHECK is not None else ""
    name: str = "core"
    title: str = "Core"
    branch: str = "core-vendor"
    tag_rule: str = "core_tag"
    check_script: str = "scripts/check-core-vendor.py"
    prog: str = "vendor-core.py"
    metavar: str = "CORE_CHECKOUT"
    description: str = "Bump the vendored harness core to a release tag."

    @property
    def reserved(self) -> frozenset[str]:
        return frozenset(path.casefold() for path in self.gate_set)


SETTINGS = VendorSettings()

# Public core constants remain available to readers of this module.
PREFIX = SETTINGS.prefix
GATE_SET = SETTINGS.gate_set
RESERVED = SETTINGS.reserved
CORE_CARRIED_TAGS = SETTINGS.carried_tags
UNTAGGED = SETTINGS.untagged
PIN_NAME = SETTINGS.pin_name
CORE_MANIFEST = SETTINGS.manifest
CORE_REPO = SETTINGS.repo


class Refusal(Exception):
    """A refusal: one line naming the rule, the path and the by-hand remedy."""

    def __init__(self, rule: str, path: str, why: str, remedy: str) -> None:
        super().__init__(f"{rule} {path}: {why}")
        self.rule = rule
        self.path = path
        self.why = why
        self.remedy = remedy

    def line(self) -> str:
        return f"{SETTINGS.prefix} refused: {self.rule} {self.path}: {self.why}; remedy: {self.remedy}"


def _internal(what: str, why: str) -> Refusal:
    return Refusal("internal", what, why, "nothing was written; report this and run again")


def _byte_order(path: str) -> bytes:
    return path.encode("utf-8", "surrogateescape")


@dataclass
class Plan:
    tag: str
    commit: str
    main: str
    head: str
    outcomes: list[tuple[str, str]] = field(default_factory=list)
    pin_outcome: str = ""
    pin_text: str = ""
    untagged: list[str] = field(default_factory=list)
    # What the build needs: N and O (path -> blob id), the release's tree
    # folders (old and new), HEAD's listing, the release's blob bytes by id.
    new: dict[str, str] = field(default_factory=dict)
    old: dict[str, str] = field(default_factory=dict)
    trees_new: tuple[str, ...] = ()
    trees_old: tuple[str, ...] = ()
    head_listing: dict[str, tuple[str, str, str]] = field(default_factory=dict)
    blobs: dict[str, bytes] = field(default_factory=dict)
    # The git mode of each path of O and N: 100644 unless an executable list
    # names it.
    old_modes: dict[str, str] = field(default_factory=dict)
    new_modes: dict[str, str] = field(default_factory=dict)
    # Existing toolkit blobs, never release members or lines of the pin.
    controls: dict[str, str] = field(default_factory=dict)

    def writes(self):
        return self.new | self.controls if self.controls else self.new

    @property
    def subject(self) -> str:
        return f"chore: vendor {SETTINGS.name} {self.tag}"

    @property
    def ref(self) -> str:
        return f"refs/heads/{SETTINGS.branch}/{self.tag}"

    @property
    def pin_id(self) -> str:
        return CHECK.blob_id(self.pin_text.encode("utf-8"))

    def mode(self, path: str) -> str:
        """The git mode ``path`` is written at: its planned mode, 100644 for a
        path the plan gives none."""
        return self.new_modes.get(path, FILE[0])


def _bump_env() -> dict[str, str]:
    """The drift check's git environment, with every trace destination off."""
    env = CHECK._git_env()
    for key in [key for key in env if key.startswith("GIT_TRACE")]:
        del env[key]
    env.update(TRACE2_OFF)
    return env


def _git(args: list[str], cwd: Path, stdin: bytes | None = None,
         extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run git with lazy fetching off by ``--no-lazy-fetch``.

    Git 2.45 or newer is required; an older git rejects the option and
    refuses every read. An object not held locally is missing, never fetched.
    """
    env = _bump_env()
    if extra_env:
        env.update(extra_env)
    try:
        return subprocess.run(
            ["git", "--no-replace-objects", "--no-lazy-fetch", *args],
            cwd=cwd,
            env=env,
            input=stdin,
            stdin=subprocess.DEVNULL if stdin is None else None,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise _internal("git", f"git could not run: {exc.strerror or exc}") from exc


def _detail(result: subprocess.CompletedProcess[bytes]) -> str:
    lines = result.stderr.decode("utf-8", "replace").strip().splitlines()
    return f"exit {result.returncode}" + (f", {lines[-1]}" if lines else "")


def _ok(result: subprocess.CompletedProcess[bytes], what: str) -> bytes:
    if result.returncode != 0:
        raise _internal(what, f"git failed ({_detail(result)})")
    return result.stdout


def _listing(output: bytes, what: str) -> dict[str, tuple[str, str, str]]:
    """An ``ls-tree -r -z`` listing: path -> (mode, type, object id)."""
    entries: dict[str, tuple[str, str, str]] = {}
    for record in output.split(b"\0"):
        if not record:
            continue
        meta, tab, name = record.partition(b"\t")
        fields = meta.decode("ascii", "replace").split(" ")
        if not tab or not name or len(fields) != 3 or not _SHA.fullmatch(fields[2]):
            raise _internal(what, f"cannot read the ls-tree entry {record!r}")
        entries[os.fsdecode(name)] = (fields[0], fields[1], fields[2])
    return entries


def _batch(prefix: list[str], ids: set[str], cwd: Path, what: str) -> dict[str, tuple[str, bytes]]:
    """Objects read by id with ``cat-file --batch``: id -> (type, raw bytes);
    an id the store lacks maps to ("missing", b"")."""
    wanted = sorted(ids)
    if not wanted:
        return {}
    out = _ok(
        _git([*prefix, "cat-file", "--batch"], cwd, "".join(f"{i}\n" for i in wanted).encode()),
        what,
    )
    objects: dict[str, tuple[str, bytes]] = {}
    pos = 0
    for object_id in wanted:
        end = out.find(b"\n", pos)
        if end < 0:
            raise _internal(what, f"cat-file output ends before {object_id}")
        header = out[pos:end].decode("ascii", "replace").split(" ")
        pos = end + 1
        if header == [object_id, "missing"]:
            objects[object_id] = ("missing", b"")
            continue
        if len(header) != 3 or header[0] != object_id or not header[2].isdigit():
            raise _internal(what, f"cannot read the cat-file header {header!r}")
        size = int(header[2])
        data = out[pos:pos + size]
        if len(data) != size or out[pos + size:pos + size + 1] != b"\n":
            raise _internal(what, f"cat-file output for {object_id} is short")
        objects[object_id] = (header[1], data)
        pos += size + 1
    if pos != len(out):
        raise _internal(what, "cat-file printed more than it was asked for")
    return objects


def _ancestors(path: str) -> list[str]:
    """Every proper ancestor folder of ``path``, from the root down."""
    parts = path.split("/")
    return ["/".join(parts[:end]) for end in range(1, len(parts))]


def _join(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def _describe(entry: tuple[str, str, str] | None) -> str:
    return "absent" if entry is None else f"{entry[0]} {entry[1]} {entry[2]}"


def _own_path_problem(path: str) -> str | None:
    """The drift check's path grammar, re-applied by the bump."""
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
        if part.casefold() == _GIT_DIR:
            return f"has a component {part!r} that casefolds to {_GIT_DIR} (git_dir)"
    if parts[-1].casefold() in _GIT_CONFIG_FILES:
        return (
            f"has a last component {parts[-1]!r} that casefolds to a git "
            "configuration file (git_config_file)"
        )
    if parts[0].casefold() == _CI_FOLDER:
        return f"has a first component {parts[0]!r} that casefolds to {_CI_FOLDER} (ci_folder)"
    if path.endswith(".pyc"):
        return "names a .pyc file"
    return None


def _own_tree_problem(folder: str, earlier: list[str]) -> str | None:
    problem = _own_path_problem(folder)
    if problem is not None:
        return problem
    for other in earlier:
        if other == folder:
            return "is a duplicate tree line"
        if folder.startswith(other + "/") or other.startswith(folder + "/"):
            return f"overlaps tree {other}/"
    return None


# The private temporary folder: the run's one creation outside the object store.


def _temporary_base() -> Path:
    """The folder the private folder is made in: the first candidate in
    Python's order (see TMP_VARIABLES), taken as given, with nothing written
    to find it."""
    if tempfile.tempdir is not None:
        return Path(tempfile.tempdir)
    for variable in TMP_VARIABLES:
        value = os.environ.get(variable)
        if value:
            return Path(value)
    for candidate in TMP_FALLBACKS:
        if os.path.isdir(candidate):
            return Path(candidate)
    raise _internal("TMPDIR", "no temporary folder: TMPDIR is unset and /tmp is missing")


def _guarded_folders(root: Path, core: Path) -> list[Path]:
    """This repository's work tree, git folder and common git folder, and the
    core checkout: the private folder may lie inside none of them."""
    out = _ok(
        _git(["rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir",
              "--git-common-dir"], root),
        "rev-parse",
    )
    folders = [Path(line) for line in os.fsdecode(out).splitlines() if line]
    if len(folders) != 3:
        raise _internal("rev-parse", f"cannot read the repository's folders from {out!r}")
    return [*folders, core]


@contextlib.contextmanager
def private_folder(root: Path, core: Path):
    """One ``TemporaryDirectory`` for the run, refused before it is made when
    its base resolves inside this repository or the core checkout."""
    base = Path(os.path.realpath(_temporary_base()))
    for folder in _guarded_folders(root, core):
        guarded = Path(os.path.realpath(folder))
        if base == guarded or guarded in base.parents:
            raise Refusal(
                "internal", "TMPDIR",
                f"the temporary folder {base} is inside {guarded}; nothing was written",
                "set TMPDIR to a folder outside this repository and the core checkout, "
                "then run the bump again",
            )
    try:
        holder = tempfile.TemporaryDirectory(prefix="vendor-core-", dir=base)
    except OSError as exc:
        raise Refusal(
            "internal", "temporary folder",
            f"cannot make a private folder in {base}: {exc.strerror or exc}; nothing was written",
            "set TMPDIR to an existing folder you can write, outside this repository and the core "
            "checkout, then run the bump again",
        ) from exc
    with holder as name:
        yield Path(name)


# Phase 0: read.


def read_head(root: Path) -> str:
    """Call 1: HEAD's commit id."""
    result = _git(["rev-parse", "--verify", "--end-of-options", "HEAD^{commit}"], root)
    head = result.stdout.decode("ascii", "replace").strip()
    if result.returncode != 0 or not _SHA.fullmatch(head):
        raise Refusal(
            "no_head", "HEAD", f"HEAD names no commit ({_detail(result)})",
            "commit once on this branch, then run the bump again",
        )
    return head


def check_tag_grammar(tag: str) -> None:
    """``core_tag`` check 1, before any call into the core: the pin's tag grammar."""
    if not CHECK._TAG.fullmatch(tag):
        raise Refusal(
            SETTINGS.tag_rule, tag,
            "is not a release tag v<major>.<minor>.<patch> (an optional -<pre-release>)",
            f"name a release tag of the {SETTINGS.name}, for example v0.1.0",
        )


def lookup_tag(core: Path, tag: str) -> str:
    """Calls 4, 5a and 5b: the commit the tag names, by its exact ref and then
    by the ref's object id, never by name through rev-parse."""
    ref = f"refs/tags/{tag}"
    remedy = f"create or fetch the tag {tag} in the {SETTINGS.name} checkout (git -C <{SETTINGS.name}> fetch origin --tags)"
    result = _git(["-C", str(core), "check-ref-format", ref], REPO_ROOT)
    if result.returncode != 0:
        raise Refusal(SETTINGS.tag_rule, tag, f"{ref} is not a valid ref name (git check-ref-format {_detail(result)})", remedy)
    result = _git(["-C", str(core), "show-ref", "--verify", "--", ref], REPO_ROOT)
    if result.returncode != 0:
        raise Refusal(SETTINGS.tag_rule, tag, f"the {SETTINGS.name} has no {ref} (git show-ref {_detail(result)})", remedy)
    match = re.fullmatch(r"([0-9a-f]{40}) (.+)\n", result.stdout.decode("utf-8", "replace"))
    if match is None or match.group(2) != ref:
        raise _internal(tag, f"cannot read git show-ref output {result.stdout!r}")
    result = _git(
        ["-C", str(core), "rev-parse", "--verify", "--end-of-options", f"{match.group(1)}^{{commit}}"],
        REPO_ROOT,
    )
    commit = result.stdout.decode("ascii", "replace").strip()
    if result.returncode != 0:
        raise Refusal(SETTINGS.tag_rule, tag, f"{ref} does not name a commit ({_detail(result)})", remedy)
    if not _SHA.fullmatch(commit):
        raise _internal(tag, f"cannot read git rev-parse output {result.stdout!r}")
    return commit


def check_on_main(core: Path, tag: str, commit: str) -> str:
    """Calls 5c and 5d: the core's main as last fetched, and the tagged commit on it."""
    result = _git(
        ["-C", str(core), "rev-parse", "--verify", "--quiet", "--end-of-options",
         f"{CHECK.CORE_MAIN_REF}^{{commit}}"],
        REPO_ROOT,
    )
    main = result.stdout.decode("ascii", "replace").strip()
    if result.returncode != 0 or not _SHA.fullmatch(main):
        raise Refusal(
            SETTINGS.tag_rule, tag, f"the {SETTINGS.name} checkout has no {CHECK.CORE_MAIN_REF}",
            f"fetch the {SETTINGS.name} (git -C <{SETTINGS.name}> fetch origin), then run the bump again",
        )
    result = _git(["-C", str(core), "merge-base", "--is-ancestor", commit, main], REPO_ROOT)
    if result.returncode == 1:
        raise Refusal(
            SETTINGS.tag_rule, tag,
            f"its commit {commit} is not on the {SETTINGS.name}'s main ({CHECK.CORE_MAIN_REF} is {main})",
            f"vendor a tag the {SETTINGS.name} has merged to main, or fetch the {SETTINGS.name} first",
        )
    if result.returncode != 0:
        raise _internal(tag, f"git merge-base --is-ancestor failed ({_detail(result)})")
    return main


def _blob_bytes(objects: dict[str, tuple[str, bytes]], object_id: str) -> bytes | None:
    """The object's bytes when it is a blob whose bytes hash to its id."""
    kind, data = objects.get(object_id, ("missing", b""))
    if kind != "blob" or CHECK.blob_id(data) != object_id:
        return None
    return data


def read_core(core: Path, commit: str) -> tuple[tuple[str, ...], dict[str, str], dict[str, bytes], dict[str, str]]:
    """Calls 6 and 7, and the ``manifest`` rule: the tree folders, the path ->
    blob id of the core's ``.core-manifest`` at the commit, every listed
    blob's bytes by id, and each path's mode (100644, or what the release's
    executable list gives it)."""
    remedy = f"fix the {SETTINGS.name}'s {SETTINGS.manifest} and release a new tag, or vendor another tag"
    name = CHECK.SETTINGS.executables
    # A client with an executable list also reads folder entries (-t), so a
    # member that is a folder at the commit is refused by kind.
    shape = ["-r", "-t"] if name is not None else ["-r"]
    listing = _listing(_ok(_git(["-C", str(core), "ls-tree", *shape, "-z", "--full-tree", commit], REPO_ROOT), "ls-tree"), "ls-tree")
    entry = listing.get(SETTINGS.manifest)
    if entry is None or entry[:2] != FILE:
        raise Refusal("manifest", SETTINGS.manifest, f"is not a 100644 blob at {commit} ({_describe(entry)})", remedy)
    objects = _batch(["-C", str(core)], {entry[2]}, REPO_ROOT, SETTINGS.manifest)
    data = _blob_bytes(objects, entry[2])
    if data is None:
        raise Refusal("manifest", SETTINGS.manifest, f"its bytes at {commit} do not hash to {entry[2]} (blob_hash)", remedy)
    try:
        trees, paths = CHECK.parse_core_manifest(data)
    except ValueError as exc:
        raise Refusal("manifest", SETTINGS.manifest, f"at {commit}: {exc}", remedy) from exc
    if name is None:
        modes = {path: FILE[0] for path in paths}
    else:
        try:
            CHECK.check_entry_modes(listing, paths, None)
            listed = listing.get(name) if name in paths else None
            data = None
            if listed is not None:
                data = _blob_bytes(_batch(["-C", str(core)], {listed[2]}, REPO_ROOT, name), listed[2])
            found_modes = CHECK.executable_modes(paths, data, listed[2] if listed is not None else None)
            if found_modes is None:
                raise _internal(name, f"its bytes at {commit} cannot be read by id")
            CHECK.check_entry_modes(listing, paths, found_modes)
        except CHECK.ContractError as exc:
            raise Refusal(exc.rule, exc.path, f"at {commit}: {exc.why}", remedy) from exc
        modes = found_modes
    manifest: dict[str, str] = {}
    for path in paths:
        found = listing.get(path)
        if found is None or found[:2] != (modes[path], "blob"):
            raise Refusal("manifest", path, f"is not a {modes[path]} blob at {commit} ({_describe(found)}) (blob_kind)", remedy)
        manifest[path] = found[2]
    objects = _batch(["-C", str(core)], set(manifest.values()), REPO_ROOT, f"{SETTINGS.name} blobs")
    blobs: dict[str, bytes] = {}
    for path in paths:
        data = _blob_bytes(objects, manifest[path])
        if data is None:
            raise Refusal("manifest", path, f"its bytes at {commit} do not hash to {manifest[path]} (blob_hash)", remedy)
        blobs[manifest[path]] = data
    return trees, manifest, blobs, modes


# Phase 1: plan.


def _old_pin(head_listing: dict[str, tuple[str, str, str]], objects: dict[str, tuple[str, bytes]]):
    """``O`` from HEAD's pin blob (None on the first vendor), or ``old_pin_grammar``."""
    remedy = f"fix {SETTINGS.pin_name} at HEAD by hand (git show HEAD:{SETTINGS.pin_name}) and commit it"
    entry = head_listing.get(SETTINGS.pin_name)
    if entry is None:
        return None
    if entry[:2] != FILE:
        raise Refusal("old_pin_grammar", SETTINGS.pin_name, f"is not a 100644 blob at HEAD ({_describe(entry)})", remedy)
    data = _blob_bytes(objects, entry[2])
    if data is None:
        raise _internal(SETTINGS.pin_name, f"the blob {entry[2]} cannot be read by id")
    try:
        pin = CHECK.parse_pin(data)
    except CHECK.PinError as exc:
        raise Refusal("old_pin_grammar", SETTINGS.pin_name, f"at HEAD: {exc}", remedy) from exc
    if pin.repo != SETTINGS.repo:
        raise Refusal(
            "old_pin_grammar", SETTINGS.pin_name,
            f"at HEAD names the {SETTINGS.name} repository {pin.repo}, not {SETTINGS.repo}",
            f"this repository vendors another {SETTINGS.name}; change the pin by hand if that is intended",
        )
    return pin


def check_grammar(paths: list[str], trees_old: tuple[str, ...], trees_new: tuple[str, ...]) -> None:
    remedy = f"rename the path in the {SETTINGS.name} and release a new tag"
    for path in paths:
        problem = CHECK.path_problem(path) or _own_path_problem(path)
        if problem is not None:
            raise Refusal("grammar", path, problem, remedy)
    for trees in (trees_old, trees_new):
        earlier: list[str] = []
        for folder in trees:
            problem = CHECK.path_problem(folder) or _own_tree_problem(folder, earlier)
            if problem is not None:
                raise Refusal("grammar", f"{folder}/", f"tree folder {problem}", remedy)
            earlier.append(folder)


def check_reserved(paths: list[str]) -> None:
    for path in paths:
        if path.casefold() in SETTINGS.reserved:
            raise Refusal(
                "reserved", path, "is a file of this repository's vendoring, which no release may list",
                f"remove the path from the {SETTINGS.name}'s {SETTINGS.manifest} and release a new tag",
            )


def check_nested(files: list[str], head_listing: dict[str, tuple[str, str, str]]) -> None:
    """The three file-ancestor shapes over the file paths of ``U`` and HEAD's
    listing; tree folders are outside the rule."""
    scope = set(files)
    above_scope = {folder for path in scope for folder in _ancestors(path)}
    above_head: dict[str, str] = {}
    for path in sorted(head_listing):
        for folder in _ancestors(path):
            above_head.setdefault(folder, path)
    remedy = "move the entry out of the way in this repository and commit, or change the release"
    for path in files:
        if path in above_scope:
            below = min(p for p in scope if p.startswith(path + "/"))
            raise Refusal("nested", path, f"is a file of the bump and a folder above its path {below}", remedy)
        if path in above_head:
            raise Refusal("nested", path, f"is a file of the bump and HEAD holds {above_head[path]} under it", remedy)
        for folder in _ancestors(path):
            entry = head_listing.get(folder)
            if entry is not None:
                raise Refusal(
                    "nested", path, f"HEAD holds {folder} ({entry[0]} {entry[1]}), an entry above it", remedy,
                )


def _names(paths) -> set[str]:
    names: set[str] = set()
    for path in paths:
        names.add(path)
        names.update(_ancestors(path))
    return names


def check_collision(files: list[str], trees: set[str], head_listing: dict[str, tuple[str, str, str]]) -> None:
    """Every name of the bump (each path and each folder above it) against
    every name of the bump and of the listing, after casefold."""
    ours = _names(files) | trees
    theirs = _names(head_listing)
    folded: dict[str, set[str]] = {}
    for name in ours | theirs:
        folded.setdefault(name.casefold(), set()).add(name)
    for name in sorted(ours):
        others = sorted(folded[name.casefold()] - {name})
        if others:
            raise Refusal(
                "collision", name,
                f"is equal after casefold to {others[0]}; a case-insensitive file system holds only one",
                "rename one of the two, in this repository or in the core, so they differ by more than case",
            )


def check_tree_extra(trees: tuple[str, ...], new: dict[str, str], old: dict[str, str],
                     head_listing: dict[str, tuple[str, str, str]]) -> None:
    """Every entry at HEAD under a tree folder of the release that neither the
    release nor the old pin lists. The drift check fails any tracked path
    under a pinned tree folder that the manifest does not list (``extra``);
    an old-pin path the release drops is planned ``delete`` and passes."""
    for path in sorted(head_listing, key=_byte_order):
        if path in new or path in old:
            continue
        folder = next((tree for tree in trees if path.startswith(tree + "/")), None)
        if folder is not None:
            raise Refusal(
                "tree_extra", path,
                f"is under the release's tree folder {folder}/ and neither the release "
                "nor the old pin lists it",
                "move or remove this repository's file and commit, or vendor a core "
                "release whose manifest lists it",
            )


def read_layers(head_listing: dict[str, tuple[str, str, str]], objects: dict[str, tuple[str, bytes]],
                root: Path = REPO_ROOT) -> dict[str, str | None]:
    """HEAD's ``layers.json`` entries under ``core-manifest.py``'s grammar:
    each key with all trailing slashes removed -> its tag (``core`` or
    ``vendored:<value>``), or None."""
    return _read_contract(head_listing, objects, root)[0]


def _read_contract(head_listing, objects, root):
    remedy = "fix layers.json at HEAD and commit it"
    entry = head_listing.get(LAYERS)
    if entry is None or entry[1] != "blob" or entry[0] not in (FILE[0], EXEC[0]):
        raise Refusal("layers_unreadable", LAYERS, f"is not a file at HEAD ({_describe(entry)})", remedy)
    data = _blob_bytes(objects, entry[2])
    if data is None:
        raise _internal(LAYERS, f"the blob {entry[2]} cannot be read by id")
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise Refusal("layers_unreadable", LAYERS, f"at HEAD is not JSON: {exc}", remedy) from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("layers"), dict):
        raise Refusal("layers_unreadable", LAYERS, "at HEAD has no layers mapping", remedy)
    tags: dict[str, str | None] = {}
    for key, value in raw["layers"].items():
        if not isinstance(key, str) or not key or key.startswith("/") or ".." in PurePosixPath(key).parts:
            raise Refusal("layers_unreadable", str(key) or "''", "is not a valid layers.json entry key", remedy)
        if not isinstance(value, dict):
            tags[key.rstrip("/")] = None
            continue
        core = value.get("core", None)
        vendored = value.get("vendored", None)
        if "core" in value and core is not True:
            raise Refusal("layers_unreadable", key, f"core is absent or true, not {core!r}", remedy)
        if "vendored" in value and vendored not in VENDORED_VALUES:
            raise Refusal("layers_unreadable", key, f'vendored is absent, "ledger", "core", "job-host", "lanes" or "loop-seats", not {vendored!r}', remedy)
        if core is True and vendored is not None:
            raise Refusal("layers_unreadable", key, "core and vendored are never together", remedy)
        stripped = key.rstrip("/")
        ledger_entry = stripped == LEDGER_LEAF or stripped.startswith(LEDGER_LEAF + "/")
        job_host_entry = any(
            stripped == folder or stripped.startswith(folder + "/") for folder in JOB_HOST_FOLDERS
        )
        if vendored == "job-host" and not job_host_entry:
            raise Refusal(
                "layers_unreadable", key,
                f'"vendored": "job-host" is only valid at or under {" or ".join(JOB_HOST_FOLDERS)} ({key})',
                remedy,
            )
        if vendored == "core" and ledger_entry:
            raise Refusal(
                "layers_unreadable", key,
                f'{key} is the vendored ledger, not vendored core; tag it "vendored": "ledger"',
                remedy,
            )
        if vendored == "ledger" and not ledger_entry:
            raise Refusal(
                "layers_unreadable", key, f"vendored is only valid on {LEDGER_LEAF} ({key})", remedy,
            )
        if core is True and ledger_entry:
            raise Refusal(
                "layers_unreadable", key,
                f'{key} is the vendored ledger, not core; tag it "vendored": "ledger"',
                remedy,
            )
        if vendored == "job-host":
            if "loop_recipe" in value:
                raise Refusal(
                    "layers_unreadable", key,
                    '"vendored": "job-host" and loop_recipe are never together', remedy,
                )
            if value.get("name") == "jobs":
                raise Refusal(
                    "layers_unreadable", key,
                    '"vendored": "job-host" is not valid on jobs', remedy,
                )
            if value.get("level") == 3:
                raise Refusal(
                    "layers_unreadable", key,
                    '"vendored": "job-host" is not valid on level 3', remedy,
                )
        tags[key.rstrip("/")] = (
            "core" if core is True
            else f"vendored:{vendored}" if vendored in VENDORED_VALUES
            else None
        )
    for key in sorted(tags):
        if tags[key] not in CORE_CARRIED_TAGS:
            continue
        parent = key.rpartition("/")[0]
        while parent:
            if tags.get(parent) in LEAF_TAGS:
                raise Refusal(
                    "layers_unreadable", key,
                    f"core-carried entry {key} is nested under "
                    f'"vendored": "{tags[parent].partition(":")[2]}" entry {parent}', remedy,
                )
            parent = parent.rpartition("/")[0]
    # Validate only the captured input tree, never the planner's union of
    # incoming and outgoing paths.
    controls = {"vendor-parts.json", "scripts/ci/part-suite-state.json", "loop-seats-vendor.pin",
                ".loop-seats-manifest", ".loop-seats-executables", "scripts/ci/suite-inventory.txt",
                ".github/skills-suite-inventory.txt"}
    resolver = resolved = None
    if SETTINGS.name == "loop-seats" or not controls.isdisjoint(head_listing):
        try:
            loader = runpy.run_path(str(REPO_ROOT / "scripts/check-lanes-vendor.py"))["load_private"]
            resolver = loader("_vendor_parts", REPO_ROOT / "scripts/part_resolver.py")
        except (OSError, ImportError, SyntaxError, KeyError, AttributeError) as exc:
            raise Refusal("resolver_missing", LAYERS, str(exc), remedy) from exc
        try:
            resolved = resolver.resolve(resolver.GitObjectView.from_listing(root, head_listing))
        except (OSError, ValueError, resolver.core.CheckError) as exc:
            raise Refusal("layers_unreadable", LAYERS, str(exc), remedy) from exc
        if tags != resolved.tags:
            raise Refusal("layers_unreadable", LAYERS, "reader disagreement", remedy)
    return tags, resolver, resolved


def _control_updates(parts, root, result, commit):
    """Project only the three reviewed control blobs, never a branch or index."""
    remedy = "supply the full toolkit commit id containing the reviewed controls"
    if not parts.oid(commit):
        raise Refusal("controls_commit", commit, "expected an immutable toolkit commit", remedy)
    kind, data = _batch([], {commit}, root, "control commit")[commit]
    if kind != "commit" or _commit_fields(data)[0] != [result.head]:
        raise Refusal("controls_commit", commit, "expected a direct child of the captured HEAD", remedy)
    source = parts.GitObjectView(root, commit)
    for path in (LAYERS, parts.PARTS, parts.STATE):
        old = result.head_listing.get(path)
        new = source.entries.get(path)
        if not old or old[:2] != FILE or not new or new[:2] != FILE:
            raise Refusal("controls_commit", path, "expected a 100644 blob in both trees", remedy)
        if old != new:
            result.controls[path] = new[2]
            result.outcomes.append(("rewrite", path))


def admit_completed_plan(parts, old, root, result, controls):
    """Check exactly what the private index will contain, including deletions.

    Keep every tracked name but materialize only resolver inputs. An attempted
    read of any other path fails closed in DictView, never falling back to HEAD.
    """
    remedy = "qualify the proposed pin pair, membership and suite records together"
    if parts is None:
        if controls is not None:
            raise Refusal("controls_commit", LAYERS, "no descriptor at HEAD", remedy)
        return None
    try:
        if controls is not None:
            _control_updates(parts, root, result, controls)
        proposed = dict.fromkeys(result.head_listing)
        for path in result.old.keys() - result.new.keys():
            proposed.pop(path)
        inputs = {LAYERS, parts.PARTS, parts.STATE, parts.lanes.CORE_PIN, parts.gate.PIN_NAME,
                  *parts.INVENTORIES, *(p for names in parts.NAMES.values() for p in names)}
        ids = {p: result.controls.get(p, result.head_listing[p][2])
               for p in inputs & proposed.keys() if result.head_listing[p][:2] in (FILE, EXEC)}
        objects = _batch([], set(ids.values()), root, "part controls")
        for path, oid in ids.items():
            proposed[path] = _blob_bytes(objects, oid)
        for path, oid in result.new.items():
            proposed[path] = result.blobs[oid]
        proposed[SETTINGS.pin_name] = result.pin_text.encode("utf-8")
        resolved = parts.resolve(parts.DictView(proposed))
        if SETTINGS.name == parts.JOINT:
            # Bootstrap identity and evidence become explicit at adoption;
            # the lanes selection and execution homes must not change.
            lanes = parts.LANES
            parts.require(resolved.pins[lanes] == old.pins[lanes]
                          and resolved.parts[lanes] == old.parts[lanes]
                          and all(resolved.records[lanes][k] == old.records[lanes][k]
                                  for k in ("state", "members")), "lanes_changed", parts.PARTS)
        return resolved.tags
    except parts.Refusal as exc:
        raise Refusal(exc.rule, SETTINGS.pin_name, str(exc), remedy) from exc
    except (OSError, ValueError, parts.core.CheckError) as exc:
        raise Refusal("layers_unreadable", LAYERS, str(exc), remedy) from exc


def untagged(paths: list[str], tags: dict[str, str | None]) -> list[str]:
    """Every path whose nearest entry (the longest key equal to it or a folder
    above it) carries no tag in SETTINGS.carried_tags, in byte order."""
    keys = list(tags)
    lines: list[str] = []
    for path in paths:
        candidates = [key for key in keys if path == key or path.startswith(key + "/")]
        nearest = max(candidates, key=len) if candidates else None
        if nearest is None or tags[nearest] not in SETTINGS.carried_tags:
            lines.append(path)
    return lines


def cells(old: dict[str, str], new: dict[str, str], head_listing: dict[str, tuple[str, str, str]],
          old_modes: dict[str, str], new_modes: dict[str, str]) -> list[tuple[str, str]]:
    """The per-path table over HEAD's entry, for every path of ``M``, each
    path at the mode the plan read for it (never a default)."""
    outcomes: list[tuple[str, str]] = []
    for path in sorted(set(old) | set(new), key=_byte_order):
        entry = head_listing.get(path)
        if path not in old:
            if entry is None:
                outcomes.append(("write", path))
            elif entry == (new_modes[path], "blob", new[path]):
                outcomes.append(("adopt", path))
            elif entry is not None and entry[1:] == ("blob", new[path]) and entry[0] in (FILE[0], EXEC[0]):
                if CHECK.SETTINGS.executables is not None:
                    raise Refusal(
                        "unowned", path,
                        f"HEAD holds the release's blob at {entry[0]} and the release has it at "
                        f"{new_modes[path]}; a first adoption never changes a mode",
                        "set the mode the release has, commit, and run the bump again",
                    )
                outcomes.append(("mode", path))
            else:
                raise Refusal(
                    "unowned", path,
                    f"HEAD holds its own entry here ({_describe(entry)}) and the old pin does not list it",
                    "remove or rename this repository's own entry and commit, or drop the path from the release",
                )
        elif path in new:
            if entry == (old_modes[path], "blob", old[path]):
                if old[path] != new[path]:
                    outcomes.append(("rewrite", path))
                elif old_modes[path] != new_modes[path]:
                    outcomes.append(("mode", path))
                else:
                    outcomes.append(("noop", path))
            else:
                raise _drift(path, entry, old[path], old_modes[path])
        else:
            if entry == (old_modes[path], "blob", old[path]):
                outcomes.append(("delete", path))
            else:
                raise _drift(path, entry, old[path], old_modes[path])
    return outcomes


def _drift(path: str, entry: tuple[str, str, str] | None, pinned: str, mode: str = FILE[0]) -> Refusal:
    return Refusal(
        "head_drift", path,
        f"HEAD's entry ({_describe(entry)}) is not the pinned blob {mode} {pinned}",
        f"restore the pinned bytes at mode {mode} (git show {shlex.quote(pinned)}) and commit, "
        "or move the edit into the core first",
    )


def _head_bytes(head_listing: dict[str, tuple[str, str, str]], objects: dict[str, tuple[str, bytes]],
                path: str) -> bytes | None:
    """The bytes of HEAD's ``100644`` blob at ``path``, or None when HEAD holds
    no such entry there."""
    entry = head_listing.get(path)
    if entry is None or entry[:2] != FILE:
        return None
    return _blob_bytes(objects, entry[2])


def check_ignored(root: Path, tmp: Path, new_paths: list[str],
                  head_listing: dict[str, tuple[str, str, str]]) -> None:
    """Calls 7b, 7c and 7d: the paths the release adds against HEAD's committed
    ``.gitignore`` blobs only, laid out in a private tree."""
    if not new_paths:
        return
    folders = {""} | {folder for path in new_paths for folder in _ancestors(path)}
    rules: dict[str, str] = {}
    for folder in sorted(folders):
        entry = head_listing.get(_join(folder, GITIGNORE))
        if entry is not None and entry[1] == "blob" and entry[0] in (FILE[0], EXEC[0]):
            rules[folder] = entry[2]
    objects = _batch([], set(rules.values()), root, GITIGNORE)
    try:
        result = _check_ignore_in_private_tree(tmp, rules, objects, new_paths)
    except OSError as exc:
        raise _internal(
            "ignore tree", f"cannot lay out HEAD's .gitignore files in a private folder: {exc.strerror or exc}",
        ) from exc
    if result.returncode == 1:
        return
    matched = [os.fsdecode(name) for name in result.stdout.split(b"\0") if name]
    if result.returncode == 0 and matched:
        raise Refusal(
            "ignored", matched[0], "matches a .gitignore rule committed at HEAD",
            "remove or narrow the rule in the committed .gitignore and commit, or rename the path in the core",
        )
    raise _internal("check-ignore", f"git check-ignore failed ({_detail(result)})")


def _check_ignore_in_private_tree(tmp: Path, rules: dict[str, str], objects: dict[str, tuple[str, bytes]],
                                  new_paths: list[str]) -> subprocess.CompletedProcess[bytes]:
    """Calls 7c and 7d: the ``.gitignore`` blobs written into a private tree in
    the run's private folder, and ``check-ignore`` run there."""
    work = tmp / "w"
    empty = tmp / "empty"
    empty.write_bytes(b"")
    _ok(_git(["init", "--template=", "-q", str(work)], tmp), "git init")
    for folder, object_id in sorted(rules.items()):
        data = _blob_bytes(objects, object_id)
        if data is None:
            raise _internal(_join(folder, GITIGNORE), f"the blob {object_id} cannot be read by id")
        target = work / folder if folder else work
        target.mkdir(parents=True, exist_ok=True)
        (target / GITIGNORE).write_bytes(data)
    return _git(
        ["-C", str(work), "-c", f"core.excludesFile={empty}", "-c", "core.ignoreCase=false",
         "check-ignore", "-z", "--no-index", "--stdin"],
        tmp,
        b"".join(_byte_order(path) + b"\0" for path in new_paths),
    )


def render_pin(tag: str, commit: str, trees: tuple[str, ...], manifest: dict[str, str]) -> str:
    lines = [f"repo {SETTINGS.repo}", f"tag {tag}", f"sha {commit}"]
    lines += [f"tree {folder}/" for folder in trees]
    lines += [f"{manifest[path]} {path}" for path in sorted(manifest, key=lambda p: p.encode("utf-8"))]
    return "\n".join(lines) + "\n"


def plan(core: Path, tag: str, root: Path = REPO_ROOT, tmp: Path | None = None,
         *, controls: str | None = None) -> Plan:
    """Phases 0 and 1: every read, every rule, the per-path table; writes
    nothing outside the private folder."""
    if tmp is None:
        with private_folder(root, core) as made:
            return plan(core, tag, root, made, controls=controls)
    head = read_head(root)
    # Every later read of this repository names the resolved id, never HEAD.
    head_listing = _listing(_ok(_git(["ls-tree", "-r", "-z", "--full-tree", head], root), "ls-tree HEAD"), "ls-tree HEAD")
    listed = CHECK.SETTINGS.executables
    reads = (SETTINGS.pin_name, LAYERS) + ((listed,) if listed is not None else ())
    wanted = {head_listing[name][2] for name in reads
              if name in head_listing and head_listing[name][1] == "blob"}
    objects = _batch([], wanted, root, "HEAD blobs")
    check_tag_grammar(tag)
    commit = lookup_tag(core, tag)
    main = check_on_main(core, tag, commit)
    trees_new, new, blobs, new_modes = read_core(core, commit)

    old_pin = _old_pin(head_listing, objects)
    old = dict(old_pin.manifest) if old_pin is not None else {}
    trees_old = old_pin.trees if old_pin is not None else ()
    # The old modes come from HEAD's list blob, authenticated against the old
    # pin; never from the working tree.
    old_modes: dict[str, str] | None = {}
    if old_pin is not None:
        old_data = _head_bytes(head_listing, objects, listed) if listed is not None else None
        try:
            old_modes = CHECK.executable_modes(old, old_data, old.get(listed) if listed is not None else None)
        except CHECK.ContractError as exc:
            raise Refusal(
                exc.rule, exc.path, f"in HEAD's {SETTINGS.pin_name}: {exc.why}",
                f"fix {SETTINGS.pin_name} and its list at HEAD by hand and commit",
            ) from exc
        if old_modes is None:
            raise Refusal(
                "head_drift", listed,
                f"HEAD's executable list ({_describe(head_listing.get(listed))}) is not the old "
                f"pin's blob 100644 {old[listed]}; no mode is derived from it",
                f"restore the pinned list (git show {shlex.quote(old[listed])}) and commit, "
                "or fix the pin by hand",
            )
    paths = sorted(set(old) | set(new), key=_byte_order)
    files = sorted([*paths, SETTINGS.pin_name], key=_byte_order)
    check_grammar(paths, trees_old, trees_new)
    check_reserved(paths)
    if ADMIT is not None:
        ADMIT(paths, tuple(trees_new), head_listing, root)
    check_nested(files, head_listing)
    check_collision(files, set(trees_old) | set(trees_new), head_listing)
    check_tree_extra(trees_new, new, old, head_listing)
    tags, parts, previous = _read_contract(head_listing, objects, root)
    outcomes = cells(old, new, head_listing, old_modes, new_modes)

    pin_text = render_pin(tag, commit, trees_new, new)
    entry = head_listing.get(SETTINGS.pin_name)
    if entry is None:
        pin_outcome = "write"
    elif entry[:2] == FILE and old_pin is not None:
        pin_outcome = "noop" if entry[2] == CHECK.blob_id(pin_text.encode("utf-8")) else "rewrite"
    else:
        raise _internal(SETTINGS.pin_name, f"HEAD's entry {_describe(entry)} was not read as the old pin")

    check_ignored(root, tmp, [path for path in paths if path in new and path not in old], head_listing)

    try:
        parsed = CHECK.parse_pin(pin_text.encode("utf-8"))
    except CHECK.PinError as exc:
        raise _internal(SETTINGS.pin_name, f"the rendered pin does not parse back: {exc}") from exc
    if (parsed.repo, parsed.tag, parsed.sha, parsed.trees, parsed.manifest) != (
        SETTINGS.repo, tag, commit, tuple(trees_new), new
    ):
        raise _internal(SETTINGS.pin_name, "the rendered pin parses back to other values")

    result = Plan(tag=tag, commit=commit, main=main, head=head)
    result.outcomes = outcomes
    result.pin_outcome = pin_outcome
    result.pin_text = pin_text
    result.new = dict(new)
    result.old = old
    result.trees_new = tuple(trees_new)
    result.trees_old = tuple(trees_old)
    result.head_listing = head_listing
    result.blobs = blobs
    result.old_modes = dict(old_modes)
    result.new_modes = dict(new_modes)
    proposed_tags = admit_completed_plan(parts, previous, root, result, controls)
    result.untagged = untagged(sorted(new, key=_byte_order), tags if proposed_tags is None else proposed_tags)
    return result


# Phase 2: build. Every call runs with no hook, in the bump's environment.


def _hooks_off(tmp: Path) -> list[str]:
    return ["-c", f"core.hooksPath={tmp / 'hooks'}"]


def _build_git(tmp: Path, args: list[str], root: Path, stdin: bytes | None = None):
    return _git([*_hooks_off(tmp), *args], root, stdin)


def _index_git(tmp: Path, args: list[str], root: Path, stdin: bytes | None = None):
    """Calls 9, 10 and 11: the private index, never the live one."""
    return _git([*_hooks_off(tmp), *INDEX_OVERRIDES, *args], root, stdin,
                {"GIT_INDEX_FILE": str(tmp / "index")})


def write_blob(tmp: Path, root: Path, path: str, object_id: str, data: bytes) -> None:
    """Call 8: the bytes written as a blob with no filter; the printed id must
    be the one the plan holds."""
    out = _ok(_build_git(tmp, ["hash-object", "-w", "--no-filters", "--stdin"], root, data), "hash-object")
    printed = out.decode("ascii", "replace").strip()
    if printed != object_id:
        raise _internal(path, f"git hash-object wrote {printed!r}, not {object_id}")


def write_blobs(result: Plan, tmp: Path, root: Path) -> None:
    """Steps 1 and 2: every blob of the release, then the pin."""
    for path in sorted(result.new, key=_byte_order):
        object_id = result.new[path]
        write_blob(tmp, root, path, object_id, result.blobs[object_id])
    write_blob(tmp, root, SETTINGS.pin_name, result.pin_id, result.pin_text.encode("utf-8"))


def feed_lines(result: Plan) -> bytes:
    """Feed release members and reviewed controls, removals, then the pin."""
    writes = result.writes()
    lines = [f"{result.mode(path)} {writes[path]}\t{path}" for path in sorted(writes, key=_byte_order)]
    lines += [f"0 {ZERO}\t{path}" for path in sorted(set(result.old) - set(result.new), key=_byte_order)]
    lines.append(f"100644 {result.pin_id}\t{SETTINGS.pin_name}")
    return b"".join(_byte_order(line) + b"\0" for line in lines)


def build_tree(result: Plan, tmp: Path, root: Path) -> str:
    """Steps 3 to 5: read the HEAD commit's tree into the private index, feed
    it, and write the tree."""
    _ok(_index_git(tmp, ["read-tree", result.head], root), "read-tree")
    _ok(_index_git(tmp, ["update-index", "-z", "--index-info"], root, feed_lines(result)), "update-index")
    written = _index_git(tmp, ["write-tree"], root)
    tree = written.stdout.decode("ascii", "replace").strip()
    if written.returncode != 0:
        raise _internal("write-tree", f"git write-tree refused the private index ({_detail(written)})")
    if not _SHA.fullmatch(tree):
        raise _internal("write-tree", f"cannot read git write-tree output {written.stdout!r}")
    return tree


def scope_paths(result: Plan) -> set[str]:
    """Every path of the old and new releases, the pin and any reviewed controls."""
    return set(result.new) | set(result.old) | set(result.controls) | {SETTINGS.pin_name}


def planned_changes(result: Plan) -> set[str]:
    """The paths whose entry the plan changes: write, rewrite, mode, delete,
    and the pin unless it is a noop."""
    changed = {path for outcome, path in result.outcomes if outcome in ("write", "rewrite", "mode", "delete")}
    if result.pin_outcome != "noop":
        changed.add(SETTINGS.pin_name)
    return changed


def read_back(result: Plan, tmp: Path, root: Path, tree: str) -> None:
    """Step 6: the built tree, read back in full, holds exactly the plan."""
    built = _listing(_ok(_build_git(tmp, ["ls-tree", "-r", "-z", "--full-tree", tree], root), "ls-tree"), "ls-tree")
    writes = result.writes()
    for path in sorted(writes, key=_byte_order):
        if built.get(path) != (result.mode(path), "blob", writes[path]):
            raise _internal(
                path, f"the built tree holds {_describe(built.get(path))}, not the planned "
                f"{result.mode(path)} blob {writes[path]}",
            )
    if built.get(SETTINGS.pin_name) != (*FILE, result.pin_id):
        raise _internal(
            SETTINGS.pin_name, f"the built tree holds {_describe(built.get(SETTINGS.pin_name))}, not the rendered pin "
            f"{result.pin_id}",
        )
    for path in sorted(set(result.old) - set(result.new), key=_byte_order):
        if path in built:
            raise _internal(path, "the release drops this path and the built tree still holds it")
    head = result.head_listing
    changed = {path for path in set(head) | set(built) if head.get(path) != built.get(path)}
    planned = planned_changes(result)
    if changed != planned:
        scope = scope_paths(result)
        dropped = sorted((path for path in changed - planned if path not in built and path not in scope),
                         key=_byte_order)
        if dropped:
            raise Refusal(
                "nested", dropped[0],
                f"building the tree dropped HEAD's entries {', '.join(dropped)}, which the bump does "
                "not own (a path of the bump under them replaced them); no commit and no ref were written",
                "move the entry out of the way in this repository and commit, or change the release",
            )
        stray = sorted(changed ^ planned, key=_byte_order)
        raise _internal(
            stray[0], f"the built tree's changed paths differ from the plan at {', '.join(stray)}",
        )
    files = sorted(scope_paths(result), key=_byte_order)
    check_collision(files, set(result.trees_old) | set(result.trees_new), built)
    for path in sorted(built, key=_byte_order):
        folder = next((tree for tree in result.trees_new if path.startswith(tree + "/")), None)
        if folder is not None and path not in result.new:
            raise Refusal(
                "tree_extra", path,
                f"the built tree holds it under the release's tree folder {folder}/ and the release "
                "does not list it; no commit and no ref were written",
                "move or remove this repository's file and commit, or vendor a core "
                "release whose manifest lists it",
            )


def head_tree(result: Plan, tmp: Path, root: Path) -> str:
    out = _ok(_build_git(tmp, ["rev-parse", "--verify", "--end-of-options", f"{result.head}^{{tree}}"], root),
              "rev-parse")
    tree = out.decode("ascii", "replace").strip()
    if not _SHA.fullmatch(tree):
        raise _internal("HEAD", f"cannot read HEAD's tree from {out!r}")
    return tree


def _commit_fields(data: bytes) -> tuple[list[str], str]:
    """A raw commit's parents and subject (its message's first line)."""
    header, _, message = data.partition(b"\n\n")
    parents = [line[7:].decode("ascii", "replace") for line in header.split(b"\n") if line.startswith(b"parent ")]
    subject = message.split(b"\n", 1)[0].decode("utf-8", "replace")
    return parents, subject


def existing_ref(result: Plan, tmp: Path, root: Path, tree: str) -> tuple[str | None, bool]:
    """Step 8: the ref's current commit (None when absent) and whether it is
    the reusable result. A symbolic ref or a foreign subject refuses first,
    before any reuse."""
    ref = result.ref
    remedy = (f"rename or delete the branch by hand (git branch -m {shlex.quote(SETTINGS.branch + '/' + result.tag)} "
              "<other>), then run the bump again")
    symbolic = _build_git(tmp, ["symbolic-ref", "-q", ref], root)
    if symbolic.returncode == 0:
        target = symbolic.stdout.decode("utf-8", "replace").strip()
        raise Refusal("ref_foreign", ref, f"is a symbolic ref to {target}; the bump never moves a ref through one", remedy)
    if symbolic.returncode != 1:
        raise _internal(ref, f"git symbolic-ref failed ({_detail(symbolic)})")
    shown = _build_git(tmp, ["show-ref", "--verify", "--", ref], root)
    if shown.returncode != 0:
        return None, False
    match = re.fullmatch(r"([0-9a-f]{40}) (.+)\n", shown.stdout.decode("utf-8", "replace"))
    if match is None or match.group(2) != ref:
        raise _internal(ref, f"cannot read git show-ref output {shown.stdout!r}")
    current = match.group(1)
    kind, data = _batch(_hooks_off(tmp), {current}, root, ref)[current]
    if kind != "commit":
        raise Refusal("ref_foreign", ref, f"points at a {kind} {current}, not a commit of the bump", remedy)
    parents, subject = _commit_fields(data)
    if subject != result.subject:
        raise Refusal(
            "ref_foreign", ref, f"its commit {current} has the subject {subject!r}, not {result.subject!r}", remedy,
        )
    out = _ok(_build_git(tmp, ["rev-parse", "--verify", "--end-of-options", f"{current}^{{tree}}"], root),
              "rev-parse")
    reusable = parents == [result.head] and out.decode("ascii", "replace").strip() == tree
    return current, reusable


def commit_message(result: Plan) -> str:
    counts: dict[str, int] = {}
    for outcome, _path in result.outcomes:
        counts[outcome] = counts.get(outcome, 0) + 1
    shown = ", ".join(f"{counts.get(kind, 0)} {kind}"
                      for kind in ("write", "rewrite", "adopt", "mode", "delete", "noop"))
    return (
        f"{result.subject}\n\n"
        f"{SETTINGS.title} {SETTINGS.repo} tag {result.tag}, commit {result.commit}.\n"
        f"Paths: {shown}; pin {result.pin_outcome}.\n"
    )


def _identity_known(tmp: Path, root: Path) -> bool:
    """After a failed ``commit-tree``: whether git finds both the author and
    the committer identity under the same ``user.useConfigOnly`` setting."""
    return all(
        _build_git(tmp, ["-c", "user.useConfigOnly=true", "var", variable], root).returncode == 0
        for variable in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT")
    )


def make_commit(result: Plan, tmp: Path, root: Path, tree: str) -> str:
    """Step 9, call 14: the commit, its parent the resolved HEAD, never signed."""
    made = _build_git(
        tmp,
        ["-c", "user.useConfigOnly=true", "-c", "commit.gpgSign=false", "commit-tree", tree, "-p", result.head],
        root,
        commit_message(result).encode("utf-8"),
    )
    if made.returncode == 128 and not _identity_known(tmp, root):
        raise Refusal(
            "identity", "commit-tree", f"git found no configured identity ({_detail(made)}); no ref was written",
            "set user.name and user.email in git's configuration, then run the bump again",
        )
    commit = made.stdout.decode("ascii", "replace").strip()
    if made.returncode != 0 or not _SHA.fullmatch(commit):
        raise _internal("commit-tree", f"git commit-tree failed ({_detail(made)})")
    return commit


def move_ref(result: Plan, tmp: Path, root: Path, commit: str, old: str | None) -> None:
    """Step 10, call 15: the one durable write, a compare-and-swap that never
    follows a symbolic ref and always keeps a reflog."""
    moved = _build_git(
        tmp, ["update-ref", "--no-deref", "--create-reflog", result.ref, commit, old or ZERO], root,
    )
    if moved.returncode != 0:
        raise Refusal(
            "ref_changed", result.ref,
            f"the ref is no longer {old or 'absent'} or cannot be written ({_detail(moved)}); "
            f"the commit {commit} is unreferenced",
            "run the bump again",
        )


def check_head_unmoved(result: Plan, tmp: Path, root: Path, written: str | None = None) -> None:
    """HEAD still names the commit the run resolved. The noop, the reuse and
    the built commit are each decided from that commit, so none of them is
    reported, and no commit is made, once HEAD names another. ``written`` is
    the commit the ref was just moved to, when the check follows that write."""
    now = _build_git(tmp, ["rev-parse", "--verify", "--end-of-options", "HEAD^{commit}"], root)
    current = now.stdout.decode("ascii", "replace").strip()
    if now.returncode == 0 and current == result.head:
        return
    shown = current if now.returncode == 0 and _SHA.fullmatch(current) else f"no commit ({_detail(now)})"
    if written is None:
        state = "no commit was made and no ref was written"
    else:
        state = (f"{result.ref} already names {written}, built on {result.head}, and a rerun "
                 "builds on the new HEAD and moves the ref")
    raise Refusal(
        "head_moved", "HEAD",
        f"HEAD moved during the run from the resolved {result.head} to {shown}; {state}",
        "run the bump again on the current HEAD",
    )


def merge_line(tag: str) -> str:
    """The printed merge step, every word quoted for a POSIX shell."""
    return shlex.join(["git", "merge", "--ff-only", "--no-overwrite-ignore", f"{SETTINGS.branch}/{tag}"])


def check_line(core: Path) -> str:
    """The printed drift-check step, every word quoted for a POSIX shell:
    the core path is the operator's and may hold spaces or shell syntax."""
    return shlex.join([SETTINGS.check_script, "--source", os.fsdecode(core)])


def build(result: Plan, core: Path, root: Path, tmp: Path) -> int:
    """Phase 2: objects, the private index, the read-back, the commit and the
    ref, in that order; the ref is the only durable write. HEAD is checked
    against the resolved commit before each report and before the commit."""
    (tmp / "hooks").mkdir()
    write_blobs(result, tmp, root)
    tree = build_tree(result, tmp, root)
    read_back(result, tmp, root, tree)
    if tree == head_tree(result, tmp, root):
        check_head_unmoved(result, tmp, root)
        print(f"noop: already at {result.tag}")
        return 0
    old, reusable = existing_ref(result, tmp, root, tree)
    if reusable and old is not None:
        check_head_unmoved(result, tmp, root)
        commit, made = old, "reused"
    else:
        check_head_unmoved(result, tmp, root)
        commit = make_commit(result, tmp, root, tree)
        move_ref(result, tmp, root, commit, old)
        check_head_unmoved(result, tmp, root, commit)
        made = "built"
    _print_plan(result, core)
    print(f"{SETTINGS.prefix} {made} {commit} on {SETTINGS.branch}/{result.tag} (parent {result.head}); next, run:")
    print(merge_line(result.tag))
    print(check_line(core))
    return 0


def _print_plan(result: Plan, core: Path) -> None:
    print(f"{SETTINGS.prefix} plan for {result.tag} ({result.commit}) from {core} onto HEAD {result.head}")
    for outcome, path in result.outcomes:
        print(f"{outcome} {path}")
    print(f"{result.pin_outcome} {SETTINGS.pin_name} (repo {SETTINGS.repo}, tag {result.tag}, sha {result.commit})")
    for path in result.untagged:
        print(SETTINGS.untagged.format(path))


def bump(core: Path, tag: str, root: Path, *, plan_only: bool, controls: str | None = None) -> int:
    """One run: the private folder, the plan, and the build unless ``--plan``."""
    with private_folder(root, core) as tmp:
        result = plan(core, tag, root, tmp, controls=controls)
        if plan_only:
            _print_plan(result, core)
            return 0
        return build(result, core, root, tmp)


def main(argv: list[str] | None = None) -> int:
    paired = SETTINGS.name in ("lanes", "loop-seats")
    extra = " [--controls SHA]" if paired else ""
    parser = argparse.ArgumentParser(
        prog=SETTINGS.prog,
        usage=f"{SETTINGS.prog} {SETTINGS.metavar} TAG [--plan]{extra}",
        description=SETTINGS.description,
    )
    parser.add_argument("core", metavar=SETTINGS.metavar, type=Path)
    parser.add_argument("tag", metavar="TAG")
    parser.add_argument("--plan", action="store_true", help="print the plan and write nothing")
    if paired:
        parser.add_argument("--controls", metavar="SHA",
                            help="take layers.json, vendor-parts.json and part-suite-state.json "
                                 "from this immutable toolkit commit")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    if CHECK is None:
        print(_internal(SETTINGS.check_script, f"cannot load the drift check: {LOAD_ERROR}").line(), file=sys.stderr)
        return 2
    if not args.core.is_dir():
        print(f"{SETTINGS.prefix} usage: the {SETTINGS.name} checkout {args.core} is not a folder", file=sys.stderr)
        return 2
    core = args.core.resolve()
    try:
        return bump(core, args.tag, REPO_ROOT, plan_only=args.plan, controls=getattr(args, "controls", None))
    except Refusal as refusal:
        print(refusal.line(), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
