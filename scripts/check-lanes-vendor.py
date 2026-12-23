#!/usr/bin/env python3
"""Check lanes-vendor.pin offline, or against --source LANES_CHECKOUT.

The lanes leaf of the shared vendoring engine: scripts/check-core-vendor.py
does the parsing and the drift checks, configured here, never copied. The
pin keeps the core pin's grammar, bound to smithadifd/delegation (the lanes
repository) and with
no ``tree`` line. Its one addition is the executable list: the root file
``.lanes-executables``, itself a pinned member, names the members that must
be ``100755``; every other member is ``100644`` (see check-core-vendor.py for
the list's grammar and its ``lanes_executables_*`` refusals).

Ownership: a member must be a file layers.json's ``parts`` map assigns to the
lanes part (the longest key that is the path or a folder above it), or the
executable list itself, which is always the lanes part's. No member may be
owned by the core pin (``core-vendor.pin``): a core member, a path equal to
one after ``str.casefold()``, a path inside or equal to a core ``tree``
folder, or a folder above a core member. The ownership inputs are the core
pin, layers.json and the tracked files; the check reads the first two only
from regular files at the repository root, never through a symlink.

Refusals, exit 2, each named on stderr:

  lanes_shared        a shared engine cannot be loaded, or resolves outside
                      this repository;
  lanes_pin           lanes-vendor.pin is absent, not a regular file,
                      unreadable or off the pin grammar (an absent pin is
                      never a pass);
  lanes_repo          the pin names another repository;
  lanes_scope         a ``tree`` line in the pin or the release, or a member
                      the lanes part does not own;
  lanes_core_pin      core-vendor.pin is absent, not a regular file,
                      unreadable, off its grammar or names another
                      repository;
  lanes_core_overlap  a member the core pin owns;
  layers_unreadable   layers.json is absent, not a regular file, not JSON, or
                      its ``parts`` map does not validate against the tracked
                      files.

Drift is exit 1, one line per path, exactly as check-core-vendor.py reports
it. Exit 0 only when every requested check passes. No pin is installed by
this check.
"""
from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
NAME = "lanes"
TAG = "vendored:lanes"
PART = "lanes"
PIN_NAME = "lanes-vendor.pin"
MANIFEST = ".lanes-manifest"
EXECUTABLES = ".lanes-executables"
PIN_REPO = "smithadifd/delegation"
PREFIX = "lanes vendor:"
CORE_PIN = "core-vendor.pin"
CORE_REPO = "smithadifd/harness-core"
LAYERS = "layers.json"
CHECK_ENGINE = "scripts/check-core-vendor.py"
LAYERS_ENGINE = "scripts/check-layers.py"


class Admission(ValueError):
    """A lanes admission refusal: ``<rule>: <path>: <why>`` (exit 2)."""

    def __init__(self, rule: str, path: str, why: str) -> None:
        super().__init__(f"{rule}: {path}: {why}")
        self.rule = rule
        self.path = path
        self.why = why


def load_private(name: str, path: Path):
    """Load source, never a cached bytecode file, under a private module name.
    The file must resolve inside this repository's ``scripts/`` folder, and a
    module that names its own root must name this one."""
    resolved = path.resolve()
    if resolved.parent.parent != REPO_ROOT:
        raise ImportError(f"{path} resolves to {resolved}, outside {REPO_ROOT}")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)
        if hasattr(module, "REPO_ROOT") and Path(module.REPO_ROOT) != REPO_ROOT:
            raise ImportError(f"{path} resolves to {module.REPO_ROOT}, not {REPO_ROOT}")
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def load_engines():
    """Fresh private copies of the two engines ownership reads: the layer
    check (its ``parts`` map) and the drift check with the core's own
    settings (the core pin's parser)."""
    layers = load_private("lanes_vendor_layers", REPO_ROOT / LAYERS_ENGINE)
    core = load_private("lanes_vendor_core_pin", REPO_ROOT / CHECK_ENGINE)
    return layers, core


class Ownership:
    """Who owns a path: the lanes part (by layers.json's ``parts`` map, or as
    the executable list) and the core pin (members and tree folders)."""

    def __init__(self, layers, mapping: dict[str, str], core_paths: set[str],
                 core_trees: tuple[str, ...]) -> None:
        self._layers = layers
        self._mapping = mapping
        self._core_paths = core_paths
        self._core_trees = core_trees

    def owns(self, path: str) -> bool:
        if path == EXECUTABLES:
            return True
        return self._layers._assign_parts([path], self._mapping)[path] == PART

    def overlaps(self, path: str) -> bool:
        folded = path.casefold()
        if folded in self._core_paths:
            return True
        if any(folded == tree or folded.startswith(tree + "/") for tree in self._core_trees):
            return True
        return any(core.startswith(folded + "/") for core in self._core_paths)


def ownership(engines, layers_data: bytes | None, core_data: bytes | None,
              files: list[str]) -> Ownership:
    """The ownership of this repository from its core pin's bytes, its
    layers.json bytes (None when either is not a regular file) and its
    tracked files."""
    layers, core = engines
    try:
        if core_data is None:
            raise core.PinError("absent, or not a regular file")
        pin = core.parse_pin(core_data)
        if pin.repo != CORE_REPO:
            raise core.PinError(f"names {pin.repo}, not {CORE_REPO}")
    except core.PinError as exc:
        raise Admission("lanes_core_pin", CORE_PIN, str(exc)) from exc
    try:
        if layers_data is None:
            raise ValueError("absent, or not a regular file")
        raw = json.loads(layers_data.decode("utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("not a JSON object")
        mapping = layers._part_map(raw.get("parts", {}), "parts", files)
    except (UnicodeError, ValueError) as exc:
        raise Admission("layers_unreadable", LAYERS, str(exc)) from exc
    return Ownership(
        layers, mapping,
        {path.casefold() for path in pin.manifest},
        tuple(tree.casefold() for tree in pin.trees),
    )


def admit_scope(paths, trees, own: Ownership) -> None:
    """``lanes_scope``: no tree line, and every path owned by the lanes part."""
    for tree in trees:
        raise Admission("lanes_scope", f"{tree}/", "a lanes pin or release has no tree lines")
    for path in sorted(paths):
        if not own.owns(path):
            raise Admission("lanes_scope", path, "layers.json does not assign it to the lanes part")


def admit_ownership(paths, own: Ownership) -> None:
    """``lanes_core_overlap``: no path the core pin owns."""
    for path in sorted(paths):
        if own.overlaps(path):
            raise Admission(
                "lanes_core_overlap", path,
                "the core pin owns it (a member, a case-only alias, a path in a core tree, "
                "or a folder above a core member)",
            )


def admit(engines, paths, trees, layers_data: bytes | None, core_data: bytes | None,
          files: list[str]) -> Ownership:
    """The leaf admission of a set of member paths: scope, then the core."""
    own = ownership(engines, layers_data, core_data, files)
    admit_scope(paths, trees, own)
    admit_ownership(paths, own)
    return own


def root_bytes(root: Path, name: str) -> bytes | None:
    """A root file's bytes when it is a regular file; None for anything else.
    Nothing that is not a regular file is opened."""
    try:
        info = os.lstat(root / name)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    try:
        return (root / name).read_bytes()
    except OSError:
        return None


def tracked_files(check, root: Path) -> list[str]:
    try:
        return sorted(check._index_entries(root))
    except check.CheckError as exc:
        raise Admission("layers_unreadable", LAYERS, f"the tracked files cannot be listed: {exc}") from exc


def members(root: Path = REPO_ROOT) -> set[str]:
    """The lanes members the ownership rule expects: every tracked file the
    lanes part owns that the core pin does not."""
    check = vendor_check()
    engines = load_engines()
    files = tracked_files(check, root)
    own = ownership(engines, root_bytes(root, LAYERS), root_bytes(root, CORE_PIN), files)
    return {path for path in files if own.owns(path) and not own.overlaps(path)}


def vendor_check():
    """A fresh drift check with the lanes settings and the leaf admission."""
    check = load_private("lanes_vendor_check", REPO_ROOT / CHECK_ENGINE)
    check.SETTINGS = check.VendorSettings(
        pin_name=PIN_NAME, manifest=MANIFEST, prefix=PREFIX, name=NAME,
        executables=EXECUTABLES,
        description="Check the vendored lanes against lanes-vendor.pin.",
        source_help="a smithadifd/delegation checkout; also verify the pin against its pinned commit",
    )
    engines = load_engines()
    parse_pin = check.parse_pin
    parse_manifest = check.parse_core_manifest
    read_pin = check.read_pin
    reserved = check.check_reserved

    class Refused(check.PinError):
        """A leaf refusal, printed under its own name."""

    def leaf_pin(data):
        pin = parse_pin(data)
        if pin.repo != PIN_REPO:
            raise Refused(f"lanes_repo: {pin.repo}, not {PIN_REPO}")
        if pin.trees:
            raise Refused(f"lanes_scope: tree {pin.trees[0]}/: a lanes pin has no tree lines")
        return pin

    def leaf_manifest(data):
        trees, paths = parse_manifest(data)
        if trees:
            raise ValueError(f"lanes_scope: tree {trees[0]}/: a lanes release has no tree lines")
        return trees, paths

    def leaf_read(root):
        # lstat before opening: an absent pin never becomes a successful
        # skip, and a symlink or non-regular pin is never followed or opened.
        try:
            info = os.lstat(root / check.SETTINGS.pin_name)
            if not stat.S_ISREG(info.st_mode):
                raise check.PinError("pin is not a regular file")
            pin = read_pin(root)
        except Refused:
            raise
        except (OSError, check.PinError) as exc:
            raise check.PinError(f"lanes_pin: {exc}") from exc
        try:
            admit(engines, pin.manifest, pin.trees, root_bytes(root, LAYERS),
                  root_bytes(root, CORE_PIN), tracked_files(check, root))
        except Admission as exc:
            raise Refused(str(exc)) from exc
        return pin

    def leaf_reserved(paths):
        # The executable list is a lanes member; every other vendoring
        # control stays reserved.
        reserved([path for path in paths if path != EXECUTABLES])

    check.parse_pin = leaf_pin
    check.parse_core_manifest = leaf_manifest
    check.read_pin = leaf_read
    check.check_reserved = leaf_reserved
    return check


def bump_admission(bump, engines=None):
    """The bump's ownership hook: the leaf admission over the plan's paths,
    from the core pin and layers.json blobs of the HEAD the bump resolved."""
    engines = engines if engines is not None else load_engines()

    def admit_head(paths, trees, head_listing, root):
        reads = {name: head_listing[name][2] for name in (LAYERS, CORE_PIN)
                 if head_listing.get(name, ("", "", ""))[:2] == ("100644", "blob")}
        objects = bump._batch([], set(reads.values()), root, "ownership inputs")
        found = {name: bump._blob_bytes(objects, object_id) for name, object_id in reads.items()}
        try:
            admit(engines, paths, trees, found.get(LAYERS), found.get(CORE_PIN), sorted(head_listing))
        except Admission as exc:
            raise bump.Refusal(
                exc.rule, exc.path, exc.why,
                "fix the ownership at HEAD (layers.json parts, core-vendor.pin) or the release, "
                "then run the bump again",
            ) from exc

    return admit_head


def main(argv: list[str] | None = None) -> int:
    try:
        check = vendor_check()
    except Exception as exc:
        print(f"{PREFIX} refused: lanes_shared: {exc}", file=sys.stderr)
        return 2
    return check.main(argv)


if __name__ == "__main__":
    sys.exit(main())
