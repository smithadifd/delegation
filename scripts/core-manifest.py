#!/usr/bin/env python3
"""List the core manifest, or run its vendored tests from a tree that holds
only the manifest.

The manifest is every file tracked at HEAD whose nearest ``layers.json``
entry (the longest entry key equal to the path or a folder above it) carries
``"core": true``, ``"vendored": "core"`` or ``"vendored": "ledger"``. An
entry tagged ``"vendored": "job-host"`` (the files that cross to the job-host
leaf repository) is not core-carried: its files are never in the manifest,
and a nearer such entry takes a path out of it. Both
inputs are read from HEAD (``git show HEAD:layers.json`` and
``git ls-tree -r HEAD``), never from the working tree, so the list names the
committed state.

``--print`` writes the manifest, sorted, one path per line, relative to the
repository root.

``--standalone`` writes exactly the manifest paths into a new temporary
folder from HEAD's blobs (``git show HEAD:<path>``, executable bit kept),
then, folder by folder, collects the vendored test files there (the
``test_*.py`` files under a ``vendored`` entry) with pytest and runs them.
It fails when a vendored test file collects no test, when collection errors,
or when any test fails: a vendored test that reaches a file outside the
manifest fails here, because that file is not in the tree.

``--vendored core`` or ``--vendored ledger`` (with ``--standalone`` only)
runs just the test files under entries tagged ``"vendored": "core"`` or
``"vendored": "ledger"``; the tree is still the whole manifest. Without it
both sets run. A selection with no test file fails, as the whole set does.
CI runs the core set on every run and the ledger set only when
``scripts/ci/ledger_scope.py`` finds the change touches the vendored ledger
(the ledger repository's own CI ran those tests at the pinned commit).

The standalone run trusts the interpreter and its site-packages; the caller's
environment and parent folders cannot change the verdict. PATH and HOME pass
through, so a vendored test that runs an outside program sees the caller's
PATH. Every pytest run starts as ``<python> -I -m pytest``, so the interpreter reads no
``PYTHON*`` variable and no user site folder. Its environment is built from
nothing: only ``PATH``, ``HOME``, ``LANG``, ``LC_ALL``, ``LC_CTYPE``,
``TMPDIR`` and ``SYSTEMROOT`` are copied from the caller, then
``PYTEST_DISABLE_PLUGIN_AUTOLOAD=1``, ``PYTHONDONTWRITEBYTECODE=1``,
``PYTHONNOUSERSITE=1`` and ``PYTHONHASHSEED=0`` are set; every other variable
is dropped. Its config is exactly a ``pytest.ini`` holding only a ``[pytest]``
header, written at the tree's root and named with ``-c`` (with
``--rootdir`` the tree and ``-p no:cacheprovider``), so no ini file in a
folder above the tree is read.

The script reads the repository that holds it (its parent folder's parent),
whatever the working directory is; no option points it elsewhere.

Tag grammar (the only accepted shapes of an entry's two tags): ``core`` is
absent or ``true``; ``vendored`` is absent, ``"ledger"``, ``"core"``,
``"job-host"`` or ``"lanes"``; the two are never together. ``"lanes"`` (the
files that cross to the lanes leaf repository) is, like ``"job-host"``, not
core-carried: its files are never in the manifest, and no ``core:true`` or
``vendored:core`` entry may sit below a lanes-tagged entry. Each vendored value also has its
place, the path rule ``scripts/check-layers.py`` holds too: ``"ledger"`` only
at or under ``skills/_lib/ledger``, where neither ``"core": true`` nor
``"vendored": "core"`` may sit; ``"job-host"`` only at or under
``launchd-kit`` or ``job-host``. A key is at or under a folder when, with its
trailing slashes removed, it is the folder or starts with the folder and a
slash (``launchd-kitfoo`` is not under ``launchd-kit``). A ``"job-host"``
entry must have no ``loop_recipe`` field (even false), must not be named
``jobs``, and must not have level 3. No ``core:true`` or ``vendored:core``
entry may sit below any strict job-host-tagged ancestor, even through an
untagged entry; reverse nesting remains legal. This structural refusal is
not job-host dependency closure. Anything else is refused by name, before
any manifest is listed or any standalone tree is written. ``"job-host"`` is
excluded by value, never counted as core-carried.

Exit 0 on success; 1 when a vendored test fails or is not collected
(``--standalone``); 2 when an input cannot be read or breaks the grammar
(not a git work tree, no HEAD, ``layers.json`` at HEAD missing or malformed,
a manifest path that is not a regular file at HEAD), or when the standalone
tree, its ``pytest.ini`` or a pytest run cannot be set up. Exit 2 is never a
pass.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[1]
PREFIX = "core manifest:"
VENDORED_VALUES = ("ledger", "core", "job-host", "lanes", "loop-seats")
# The leaf tags no core-carried entry may sit below.
LEAF_TAGS = ("vendored:job-host", "vendored:lanes", "vendored:loop-seats")
# Where the vendored values may sit: "ledger" only at or under LEDGER_LEAF
# (where neither "core": true nor "vendored": "core" may sit), "job-host" only
# at or under JOB_HOST_FOLDERS. scripts/check-layers.py holds the same rule.
LEDGER_LEAF = "skills/_lib/ledger"
JOB_HOST_FOLDERS = ("launchd-kit", "job-host")
# The tags whose files are in the manifest, and among them the vendored ones
# whose test files the standalone run collects. A tag outside these (the
# job-host leaf's) is not core-carried.
CORE_CARRIED_TAGS = ("core", "vendored:core", "vendored:ledger")
VENDORED_TEST_TAGS = ("vendored:core", "vendored:ledger")
# ``--vendored`` value -> the tags whose test files that run collects.
VENDORED_SELECTION = {"core": ("vendored:core",), "ledger": ("vendored:ledger",)}
# Git modes of a regular file at HEAD; a symlink (120000) or a submodule
# (160000) under a tagged entry is refused.
FILE_MODES = {"100644": 0o644, "100755": 0o755}
# The test files pytest collects by default.
TEST_FILE = re.compile(r"test_[^/]*\.py")
# The only caller variables a standalone pytest run sees; every other one is
# dropped.
ALLOWED_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SYSTEMROOT")
# Set on every standalone pytest run, over whatever the caller has.
FIXED_ENV = {
    "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONNOUSERSITE": "1",
    "PYTHONHASHSEED": "0",
}
# The whole pytest config of a standalone run, written at the tree's root.
INI_NAME = "pytest.ini"
INI_TEXT = "[pytest]\n"


class ManifestError(RuntimeError):
    """An input the manifest needs cannot be read or breaks the grammar."""


def _git(root: Path, *args: str) -> bytes:
    try:
        result = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, check=False
        )
    except OSError as exc:
        raise ManifestError(f"git {args[0]} could not run: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ManifestError(
            f"git {' '.join(args[:2])} failed (exit {result.returncode})"
            + (f": {detail[-1]}" if detail else "")
        )
    return result.stdout


def _check_root(root: Path) -> None:
    top = _git(root, "rev-parse", "--show-toplevel").decode("utf-8").strip()
    if Path(top).resolve() != root.resolve():
        raise ManifestError(f"{root} is not the top of a git work tree")


def _tags(root: Path) -> dict[str, str | None]:
    """Each layers.json entry key at HEAD mapped to its tag: ``core``,
    ``vendored:core``, ``vendored:ledger``, ``vendored:job-host`` or None
    (untagged). Only CORE_CARRIED_TAGS put a file in the manifest."""
    try:
        raw = json.loads(_git(root, "show", "HEAD:layers.json").decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"layers.json at HEAD is not JSON: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("layers"), dict):
        raise ManifestError("layers.json at HEAD has no layers mapping")
    tags: dict[str, str | None] = {}
    for key, value in raw["layers"].items():
        if (
            not isinstance(key, str)
            or not key
            or key.startswith("/")
            or ".." in PurePosixPath(key).parts
        ):
            raise ManifestError(f"layers.json at HEAD: invalid entry key {key!r}")
        if not isinstance(value, dict):
            tags[key.rstrip("/")] = None
            continue
        core = value.get("core", None)
        vendored = value.get("vendored", None)
        if "core" in value and core is not True:
            raise ManifestError(
                f"layers.json at HEAD: {key}: core is absent or true, not {core!r}"
            )
        if "vendored" in value and vendored not in VENDORED_VALUES:
            raise ManifestError(
                f"layers.json at HEAD: {key}: vendored is absent, \"ledger\", \"core\", "
                f"\"job-host\" or \"lanes\", not {vendored!r}; the joint leaf also accepts \"loop-seats\""
            )
        if core is True and vendored is not None:
            raise ManifestError(
                f"layers.json at HEAD: {key}: core and vendored are never together"
            )
        stripped = key.rstrip("/")
        ledger_entry = stripped == LEDGER_LEAF or stripped.startswith(LEDGER_LEAF + "/")
        job_host_entry = any(
            stripped == folder or stripped.startswith(folder + "/") for folder in JOB_HOST_FOLDERS
        )
        if vendored == "job-host" and not job_host_entry:
            raise ManifestError(
                'layers.json at HEAD: "vendored": "job-host" is only valid at or under '
                f"{' or '.join(JOB_HOST_FOLDERS)} ({key})"
            )
        if vendored == "core" and ledger_entry:
            raise ManifestError(
                f"layers.json at HEAD: {key} is the vendored ledger, not vendored core; "
                'tag it "vendored": "ledger"'
            )
        if vendored == "ledger" and not ledger_entry:
            raise ManifestError(
                f"layers.json at HEAD: vendored is only valid on {LEDGER_LEAF} ({key})"
            )
        if core is True and ledger_entry:
            raise ManifestError(
                f"layers.json at HEAD: {key} is the vendored ledger, not core; "
                'tag it "vendored": "ledger"'
            )
        if vendored == "job-host":
            if "loop_recipe" in value:
                raise ManifestError(
                    f'layers.json at HEAD: {key}: "vendored": "job-host" and loop_recipe are never together'
                )
            if value.get("name") == "jobs":
                raise ManifestError(
                    f'layers.json at HEAD: {key}: "vendored": "job-host" is not valid on jobs'
                )
            if value.get("level") == 3:
                raise ManifestError(
                    f'layers.json at HEAD: {key}: "vendored": "job-host" is not valid on level 3'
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
                raise ManifestError(
                    f"layers.json at HEAD: core-carried entry {key} is nested under "
                    f'"vendored": "{tags[parent].partition(":")[2]}" entry {parent}'
                )
            parent = parent.rpartition("/")[0]
    return tags


def _nearest(path: str, keys: list[str]) -> str | None:
    candidates = [key for key in keys if path == key or path.startswith(key + "/")]
    return max(candidates, key=len) if candidates else None


def _head_files(root: Path) -> dict[str, str]:
    """Every path tracked at HEAD mapped to its git mode."""
    files: dict[str, str] = {}
    for record in _git(root, "ls-tree", "-r", "-z", "HEAD").split(b"\0"):
        if not record:
            continue
        meta, _, name = record.partition(b"\t")
        mode = meta.split(b" ", 1)[0].decode("ascii")
        files[os.fsdecode(name)] = mode
    return files


def manifest(root: Path) -> list[tuple[str, str, str]]:
    """The manifest as sorted (path, git mode, tag) triples."""
    _check_root(root)
    tags = _tags(root)
    files = _head_files(root)
    if ({"vendor-parts.json", "scripts/ci/part-suite-state.json", "loop-seats-vendor.pin",
         ".loop-seats-manifest", ".loop-seats-executables", "scripts/part_resolver.py"} & files.keys()
            or "vendored:loop-seats" in tags.values()):
        try:
            loader = runpy.run_path(str(REPO_ROOT / "scripts/check-lanes-vendor.py"))["load_private"]
            resolver = loader("_manifest_parts", REPO_ROOT / "scripts/part_resolver.py")
        except (OSError, ImportError, SyntaxError, KeyError, AttributeError) as exc:
            raise ManifestError(f"resolver_missing: {exc}") from exc
        try:
            # The carve reader redirects the literal HEAD argument to its
            # captured source commit. Never resolve it again in another engine.
            commit = _git(root, "rev-parse", "--verify", "HEAD").decode("ascii").strip()
            snapshot = resolver.GitObjectView(root, commit)
            resolved = resolver.resolve(snapshot)
            tags = resolved.tags
            files = {p: entry[0] for p, entry in snapshot.entries.items()}
        except (OSError, ValueError, resolver.core.CheckError) as exc:
            raise ManifestError(str(exc)) from exc
    keys = list(tags)
    entries: list[tuple[str, str, str]] = []
    for path, mode in sorted(files.items()):
        key = _nearest(path, keys)
        tag = tags[key] if key is not None else None
        if tag not in CORE_CARRIED_TAGS:
            continue
        if mode not in FILE_MODES:
            raise ManifestError(f"{path} is tagged {tag} but is not a regular file at HEAD (mode {mode})")
        entries.append((path, mode, tag))
    return entries


def vendored_tests(
    entries: list[tuple[str, str, str]], tags: tuple[str, ...] = VENDORED_TEST_TAGS
) -> list[str]:
    return [
        path for path, _mode, tag in entries
        if tag in tags and TEST_FILE.fullmatch(PurePosixPath(path).name)
    ]


def _write_tree(root: Path, entries: list[tuple[str, str, str]], dest: Path) -> None:
    for path, mode, _tag in entries:
        target = dest / path
        blob = _git(root, "show", f"HEAD:{path}")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)
            target.chmod(FILE_MODES[mode])
        except OSError as exc:
            raise ManifestError(f"could not write {path} into the standalone tree: {exc}") from exc


def _write_ini(dest: Path) -> Path:
    ini = dest / INI_NAME
    try:
        with ini.open("x", encoding="utf-8") as handle:
            handle.write(INI_TEXT)
    except FileExistsError as exc:
        raise ManifestError(
            f"the manifest holds {INI_NAME} at the tree root, where the standalone run writes its own"
        ) from exc
    except OSError as exc:
        raise ManifestError(f"could not write the standalone {INI_NAME}: {exc}") from exc
    return ini


def _pytest_env() -> dict[str, str]:
    env = {key: os.environ[key] for key in ALLOWED_ENV if key in os.environ}
    env.update(FIXED_ENV)
    return env


def _pytest(dest: Path, ini: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    command = [
        sys.executable, "-I", "-m", "pytest", "-c", str(ini), f"--rootdir={dest}",
        "-p", "no:cacheprovider", *args,
    ]
    try:
        return subprocess.run(
            command, cwd=dest, capture_output=True, text=True, check=False, env=_pytest_env(),
        )
    except OSError as exc:
        raise ManifestError(f"pytest could not run: {exc}") from exc


def standalone(root: Path, vendored: str | None = None) -> int:
    entries = manifest(root)
    tags = VENDORED_TEST_TAGS if vendored is None else VENDORED_SELECTION[vendored]
    tests = vendored_tests(entries, tags)
    if not tests:
        which = "vendored" if vendored is None else f"vendored {vendored}"
        print(f"{PREFIX} ERROR: the manifest holds no {which} test file", file=sys.stderr)
        return 1
    folders: dict[str, list[str]] = {}
    for path in tests:
        folders.setdefault(str(PurePosixPath(path).parent), []).append(path)
    failed = False
    with tempfile.TemporaryDirectory(prefix="core-manifest-") as scratch:
        # Resolved, so pytest's rootdir and its node ids agree on one spelling
        # of the folder (a temporary folder can sit behind a symlink).
        dest = Path(scratch).resolve()
        _write_tree(root, entries, dest)
        ini = _write_ini(dest)
        print(f"{PREFIX} tree of {len(entries)} manifest paths from HEAD")
        for folder, files in sorted(folders.items()):
            collected = _pytest(dest, ini, ["--collect-only", "-q", *files])
            ids = [line for line in collected.stdout.splitlines() if "::" in line]
            empty = [path for path in files if not any(i.startswith(path + "::") for i in ids)]
            if collected.returncode != 0 or empty:
                failed = True
                print(f"{PREFIX} FAIL collect {folder}/ (exit {collected.returncode})")
                for path in empty:
                    print(f"{PREFIX} not collected: {path}")
                sys.stdout.write(collected.stdout[-4000:])
                sys.stdout.write(collected.stderr[-2000:])
                continue
            ran = _pytest(dest, ini, ["-q", *files])
            summary = ran.stdout.strip().splitlines()[-1:] or ["(no output)"]
            verdict = "ok" if ran.returncode == 0 else "FAIL"
            print(f"{PREFIX} {verdict} {folder}/ ({len(files)} files): {summary[0]}")
            if ran.returncode != 0:
                failed = True
                sys.stdout.write(ran.stdout[-6000:])
                sys.stdout.write(ran.stderr[-2000:])
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--print", action="store_true", dest="print_",
                      help="list the manifest paths, sorted")
    mode.add_argument("--standalone", action="store_true",
                      help="run the vendored tests from a manifest-only tree")
    parser.add_argument("--vendored", choices=tuple(VENDORED_SELECTION),
                        help="with --standalone: run only the tests tagged "
                             '"vendored": "core" or "vendored": "ledger"')
    args = parser.parse_args(argv)
    if args.vendored is not None and not args.standalone:
        parser.error("--vendored goes with --standalone only")
    try:
        if args.print_:
            for path, _mode, _tag in manifest(REPO_ROOT):
                print(path)
            return 0
        return standalone(REPO_ROOT, args.vendored)
    except ManifestError as exc:
        print(f"{PREFIX} ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
