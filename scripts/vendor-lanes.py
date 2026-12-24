#!/usr/bin/env python3
"""Vendor a lanes release: vendor-lanes.py LANES_CHECKOUT TAG [--plan].

The lanes repository is smithadifd/delegation.

The lanes leaf of the shared bump (scripts/vendor-core.py), configured, never
copied. The first bump creates lanes-vendor.pin. Every nested parse and read
goes through the lanes drift check (scripts/check-lanes-vendor.py), so an
existing pin and the release's ``.lanes-manifest`` are bound to
smithadifd/delegation with no ``tree`` line, and each path's mode comes
from the release's ``.lanes-executables`` (new) and HEAD's (old). Before any
build, the plan's paths pass the leaf's ownership admission, read from the
core pin and layers.json blobs of the HEAD the bump resolved
(``lanes_scope``, ``lanes_core_pin``, ``lanes_core_overlap``,
``layers_unreadable``). A first adoption must find HEAD's bytes at the
release's mode; it never changes a mode (``unowned``).

The core planner, private-index build, read-back and compare-and-swap are
unchanged; the only durable write is ``refs/heads/lanes-vendor/<TAG>``. A
stopped run is reused or rebuilt on the next run; after ``head_moved`` a
rerun builds on the new HEAD. No remote ref is changed. A shared engine that
cannot be loaded refuses ``lanes_shared`` (exit 2); the tag rule is
``lanes_tag``.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
NAME = "lanes"
TAG = "vendored:lanes"
PIN_NAME = "lanes-vendor.pin"
MANIFEST = ".lanes-manifest"
EXECUTABLES = ".lanes-executables"
PIN_REPO = "smithadifd/delegation"
PREFIX = "lanes vendor bump:"


def vendor_bump():
    path = REPO_ROOT / "scripts/check-lanes-vendor.py"
    resolved = path.resolve()
    if resolved.parent.parent != REPO_ROOT:
        raise ImportError(f"{path} resolves to {resolved}, outside {REPO_ROOT}")
    spec = importlib.util.spec_from_file_location("lanes_bump_entry_check", path)
    if spec is None:
        raise ImportError(f"cannot load {path}")
    leaf = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = leaf
    exec(compile(path.read_bytes(), str(path), "exec"), leaf.__dict__)
    if Path(leaf.REPO_ROOT) != REPO_ROOT:
        raise ImportError(f"{path} resolves to {leaf.REPO_ROOT}, not {REPO_ROOT}")
    bump = leaf.load_private("lanes_vendor_bump", REPO_ROOT / "scripts/vendor-core.py")
    defaults = bump.VendorSettings()
    bump.SETTINGS = bump.VendorSettings(
        prefix=PREFIX,
        # The executable list is a lanes member; every other vendoring
        # control stays reserved.
        gate_set=tuple(path for path in defaults.gate_set if path != EXECUTABLES),
        carried_tags=(TAG,),
        untagged='untagged: {} (add "vendored": "lanes" to its layers.json entry)',
        pin_name=PIN_NAME, manifest=MANIFEST, repo=PIN_REPO, name=NAME,
        title="Lanes", branch="lanes-vendor", tag_rule="lanes_tag",
        check_script="scripts/check-lanes-vendor.py", prog="vendor-lanes.py",
        metavar="LANES_CHECKOUT", description="Bump the vendored lanes to a release tag.",
    )
    # Every nested parse/read uses this private lanes check, not the instance
    # vendor-core loaded at import with core defaults. No missing-pin
    # precheck: the planner's absent-old-pin case creates the first pin.
    bump.CHECK = leaf.vendor_check()
    bump.LOAD_ERROR = ""
    bump.ADMIT = leaf.bump_admission(bump)
    return bump


def main(argv: list[str] | None = None) -> int:
    try:
        bump = vendor_bump()
    except Exception as exc:
        print(f"{PREFIX} refused: lanes_shared: {exc}", file=sys.stderr)
        return 2
    return bump.main(argv)


if __name__ == "__main__":
    sys.exit(main())
