#!/usr/bin/env python3
"""Fail when skills/_lib/review_gate is not the pinned copy of review-gate.

skills/_lib/review_gate is vendored: its bytes are the ``review_gate/`` tree
of the review-gate repository (smithadifd/review-gate) at the commit
review-gate-vendor.pin names, and nothing else. It is never edited here. A
change lands in the review-gate repository first and comes back as one pull
request made by scripts/review-gate-vendor-bump.py (the pin plus the
re-copied files). review-gate keeps its tests in its top-level ``tests/``,
outside the vendored tree, so the copy carries none.

This script is check-ledger-vendor.py run over another tree. It loads a
private instance of scripts/check-ledger-vendor.py under its own module name
and sets that instance's PIN_NAME, VENDORED, SOURCE_PREFIX and PREFIX before
any call, so the pin grammar (``parse_pin``), the offline drift kinds and
the --source checks are that script's exactly, and a ledger check loaded in
the same process keeps the ledger's constants. Two things are added here:

- the pin's ``repo`` line must be exactly ``smithadifd/review-gate``;
- exactly one line of the vendored ``__init__.py`` fully matches
  ``__version__ = "<digits>.<digits>.<digits>"``, and its value is the pin's
  ``tag`` with one leading ``v`` removed (tag ``v0.2.0``, version ``0.2.0``).

Usage: check-review-gate-vendor.py [--source REVIEW_GATE_CHECKOUT]

The check always reads the repository that holds this script (the folder
above ``scripts/``); no argument, option or environment variable points it at
another tree.

Offline (no option) it reports the six drift kinds of check-ledger-vendor.py
(changed, missing, extra, mode, symlink, untracked) with the same untracked
allow-list (``.DS_Store`` and ``.pytest_cache`` warn, ``__pycache__`` is
ignored). It catches a vendored file edited, removed, added to the index,
re-moded or symlinked WITHOUT its manifest line; it cannot catch a file
edited together with its manifest line. ``--source`` also compares the
manifest with the review-gate repository at the pinned commit, requires the
pinned tag to resolve to the pinned sha (an annotated tag is peeled), and
requires the sha to be an ancestor of the checkout's
``refs/remotes/origin/main``; CI runs it against the commit, tag and main
fetched from the public repository, and it is the control for a file and its
manifest line edited together.

Every refusal is named, printed on stderr as
``review-gate vendor: refused: <name>: <detail>``, and exits 2:

  review_gate_pin_missing        no review-gate-vendor.pin at the repository root;
  review_gate_pin_invalid        the pin does not parse (parse_pin's grammar), or
                                 its repo line is not smithadifd/review-gate;
  review_gate_vendor_drift       any offline drift kind, or any --source
                                 difference (manifest, tag or main); one
                                 ``review-gate vendor: drift: ...`` line on
                                 stdout per path or ref;
  review_gate_version_mismatch   no single version line in __init__.py, or its
                                 value is not the tag without its leading v;
  review_gate_check_unavailable  git unavailable, the folder not at the top of
                                 a git work tree, scripts/check-ledger-vendor.py
                                 absent or not loadable, a vendored file
                                 unreadable, or a source checkout without the
                                 pinned commit.

Exit 0 is the only pass; there is no warning-only pass. The loader
(skills/_lib/review_gate_loader.py) runs the same pin, drift and version
checks through this script before it imports anything from the folder.
"""
from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import os
import re
import sys
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[1]
LEDGER_CHECK = REPO_ROOT / "scripts" / "check-ledger-vendor.py"
PIN_NAME = "review-gate-vendor.pin"
VENDORED = "skills/_lib/review_gate"
SOURCE_PREFIX = "review_gate/"
PREFIX = "review-gate vendor:"
PIN_REPO = "smithadifd/review-gate"
VERSION_FILE = "__init__.py"
# The private module name of the ledger check instance this script drives.
# Never "check_ledger_vendor" or "_check_ledger_vendor", the names the ledger
# check's own callers load it under.
LEDGER_CHECK_INSTANCE = "_review_gate_vendor_ledger_check"

PIN_MISSING = "review_gate_pin_missing"
PIN_INVALID = "review_gate_pin_invalid"
VENDOR_DRIFT = "review_gate_vendor_drift"
VERSION_MISMATCH = "review_gate_version_mismatch"
CHECK_UNAVAILABLE = "review_gate_check_unavailable"

_VERSION_LINE = re.compile(r'__version__ = "([0-9]+\.[0-9]+\.[0-9]+)"')


class Refusal(Exception):
    """A named refusal: ``name`` is one of the five names above."""

    def __init__(self, name: str, detail: str, lines: tuple[str, ...] = ()) -> None:
        super().__init__(f"{name}: {detail}")
        self.name = name
        self.detail = detail
        self.lines = lines


class _SourceOnlyLoader(importlib.machinery.SourceFileLoader):
    """Compile the file's source on every load; never read or write bytecode."""

    def get_code(self, fullname: str):  # type: ignore[override]
        return compile(self.get_data(self.path), self.path, "exec", dont_inherit=True)


def load_source_module(name: str, path: Path, data: bytes | None = None) -> ModuleType:
    """Execute ``path`` as a fresh module ``name`` from its source bytes.

    The module is registered in sys.modules under ``name`` (a dataclass in it
    looks its module up there) and replaces any earlier module of that name;
    on failure the earlier entry is restored."""
    loader = _SourceOnlyLoader(name, str(path))
    spec = importlib.util.spec_from_file_location(name, path, loader=loader)
    if spec is None:
        raise ImportError(f"no module spec for {path}")
    module = importlib.util.module_from_spec(spec)
    previous = sys.modules.get(name)
    sys.modules[name] = module
    try:
        if data is None:
            loader.exec_module(module)
        else:
            exec(compile(data, str(path), "exec", dont_inherit=True), module.__dict__)
    except BaseException:
        if previous is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous
        raise
    return module


def vendor_check(data: bytes | None = None) -> ModuleType:
    """A private instance of scripts/check-ledger-vendor.py set to this tree.

    Each call executes a fresh instance and sets its PIN_NAME, VENDORED,
    SOURCE_PREFIX and PREFIX before returning it, so no call on it ever runs
    with the ledger's values, and no other instance of that script changes."""
    try:
        check = load_source_module(LEDGER_CHECK_INSTANCE, LEDGER_CHECK, data)
    except Exception as exc:  # noqa: BLE001 - any load failure is the named refusal
        raise Refusal(
            CHECK_UNAVAILABLE, f"cannot load scripts/{LEDGER_CHECK.name}: {exc}"
        ) from exc
    check.PIN_NAME = PIN_NAME
    check.VENDORED = VENDORED
    check.SOURCE_PREFIX = SOURCE_PREFIX
    check.PREFIX = PREFIX
    if Path(check.REPO_ROOT) != REPO_ROOT:
        raise Refusal(
            CHECK_UNAVAILABLE,
            f"scripts/{LEDGER_CHECK.name} resolves to {check.REPO_ROOT}, not {REPO_ROOT}",
        )
    return check


def read_vendor_pin(check: ModuleType, data: bytes | None = None):
    """The parsed pin; refuses review_gate_pin_missing or review_gate_pin_invalid."""
    if data is None and not os.path.lexists(REPO_ROOT / PIN_NAME):
        raise Refusal(PIN_MISSING, f"no {PIN_NAME} at the repository root")
    try:
        pin = check.read_pin(REPO_ROOT) if data is None else check.parse_pin(data)
    except check.PinError as exc:
        raise Refusal(PIN_INVALID, f"{PIN_NAME}: {exc}") from exc
    if pin.repo != PIN_REPO:
        raise Refusal(PIN_INVALID, f"{PIN_NAME} names repo {pin.repo}, not {PIN_REPO}")
    return pin


def offline(check: ModuleType, pin) -> list[str]:
    """Run the six-kind offline drift check over the folder.

    Returns the allow-listed untracked paths (warnings); refuses
    review_gate_vendor_drift on any drift and review_gate_check_unavailable
    when an input cannot be read."""
    try:
        drift, warned = check.offline_drift(REPO_ROOT, pin)
    except check.CheckError as exc:
        raise Refusal(CHECK_UNAVAILABLE, str(exc)) from exc
    if drift:
        raise Refusal(
            VENDOR_DRIFT,
            f"{len(drift)} path(s) under {VENDORED} differ from {PIN_NAME}",
            tuple(f"drift: {kind} {path}" for kind, path in drift),
        )
    return warned


def _installed_offline(check: ModuleType, pin, inventory: dict[str, str]) -> list[str]:
    """Compare disk using only the loader's validated install inventory.

    The CLI and offline() always use the real Git index. This internal entry
    binds every vendor record in the install manifest to the vendor pin.
    """
    prefix = VENDORED + "/"
    members = {path[len(prefix):]: blob for path, blob in inventory.items()
               if path.startswith(prefix)}
    if members != pin.manifest:
        raise Refusal(
            "review_gate_install_invalid",
            f"lanes.manifest vendor records disagree with {PIN_NAME}",
        )
    index = {path: [("100644", "0")] for path in members}
    try:
        drift, warned = check._filesystem_drift(REPO_ROOT, pin, lambda: index)
    except check.CheckError as exc:
        raise Refusal(CHECK_UNAVAILABLE, str(exc)) from exc
    if drift:
        raise Refusal(
            VENDOR_DRIFT,
            f"{len(drift)} path(s) under {VENDORED} differ from {PIN_NAME}",
            tuple(f"drift: {kind} {path}" for kind, path in drift),
        )
    return warned


def version_problem(data: bytes, tag: str) -> str | None:
    """Why ``data`` (the vendored __init__.py) does not carry the tag's
    version, or None when exactly one line is the version and it matches."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return "is not UTF-8 text"
    values = [
        match.group(1)
        for line in text.split("\n")
        if (match := _VERSION_LINE.fullmatch(line)) is not None
    ]
    if len(values) != 1:
        return (
            f'has {len(values)} lines of the form __version__ = "<digits>.<digits>.<digits>", '
            "not exactly one"
        )
    if tag != "v" + values[0]:
        return f"says __version__ {values[0]}, but the pin's tag is {tag}"
    return None


def check_version(pin, data: bytes | None = None) -> str:
    """The vendored version, read as text and never executed; refuses
    review_gate_version_mismatch. ``data`` is the file's bytes when the
    caller already read and verified them."""
    name = f"{VENDORED}/{VERSION_FILE}"
    if VERSION_FILE not in pin.manifest:
        raise Refusal(VERSION_MISMATCH, f"{PIN_NAME} lists no {VERSION_FILE}")
    if data is None:
        try:
            data = (REPO_ROOT / VENDORED / VERSION_FILE).read_bytes()
        except OSError as exc:
            raise Refusal(
                CHECK_UNAVAILABLE, f"cannot read {name}: {exc.strerror or exc}"
            ) from exc
    problem = version_problem(data, pin.tag)
    if problem is not None:
        raise Refusal(VERSION_MISMATCH, f"{name} {problem}")
    return pin.tag[1:]


def source(check: ModuleType, pin, checkout: Path) -> None:
    """Compare the manifest with the review-gate checkout at the pin's sha,
    tag and main; refuses review_gate_vendor_drift on any difference."""
    try:
        drift = check.source_drift(checkout, pin)
    except check.CheckError as exc:
        raise Refusal(CHECK_UNAVAILABLE, str(exc)) from exc
    if drift:
        lines = []
        for kind, path in drift:
            label = {"tag": "pin tag", "main": "pin sha"}.get(kind, f"pin manifest {kind}")
            # source_drift words its main refusal for the ledger; name this repository.
            detail = path.replace("the ledger's main", "review-gate's main")
            lines.append(f"drift: {label} {detail}")
        raise Refusal(
            VENDOR_DRIFT,
            f"{len(drift)} difference(s) between {PIN_NAME} and {checkout} at {pin.sha}",
            tuple(lines),
        )


def run(checkout: Path | None) -> int:
    try:
        check = vendor_check()
        pin = read_vendor_pin(check)
        for path in offline(check, pin):
            print(
                f"{PREFIX} warning: untracked {path} is not a vendored file; "
                "it does not fail the check, remove it",
                file=sys.stderr,
            )
        version = check_version(pin)
        if checkout is not None:
            source(check, pin, checkout)
    except Refusal as exc:
        for line in exc.lines:
            print(f"{PREFIX} {line}")
        print(f"{PREFIX} refused: {exc.name}: {exc.detail}", file=sys.stderr)
        if exc.name == VENDOR_DRIFT:
            print(
                f"{PREFIX} never edit {VENDORED} by hand; bump the pin with "
                "scripts/review-gate-vendor-bump.py",
                file=sys.stderr,
            )
        return 2
    checked = (
        f" and the source checkout's tree, tag and {check.LEDGER_MAIN_REF}"
        if checkout is not None
        else ""
    )
    print(
        f"{PREFIX} ok: {VENDORED} matches {PIN_NAME}{checked} "
        f"({pin.repo}@{pin.sha} tag {pin.tag}, __version__ {version}, "
        f"{len(pin.manifest)} files)"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check skills/_lib/review_gate against review-gate-vendor.pin."
    )
    parser.add_argument(
        "--source",
        type=Path,
        help="a review-gate repository checkout; also verify the manifest against its pinned commit",
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    return run(args.source)


if __name__ == "__main__":
    sys.exit(main())
