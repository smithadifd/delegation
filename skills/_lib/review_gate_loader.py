"""Load the vendored review-gate package, held to review-gate-vendor.pin.

``load_review_gate()`` returns the ``review_gate`` package from
skills/_lib/review_gate and from nowhere else, and only when that folder is
byte for byte the tree review-gate-vendor.pin names. It is the one way the
toolkit imports review-gate: nothing else puts the folder on sys.path or
imports ``review_gate`` by name.

Each call runs, in this order, and refuses at the first failure by raising
``ReviewGateRefusal`` with one name (``exc.name``):

1. load scripts/check-review-gate-vendor.py privately, from its source, and
   through it a private instance of scripts/check-ledger-vendor.py set to
   this tree; read and parse the pin (``review_gate_pin_missing``,
   ``review_gate_pin_invalid``: the pin does not parse, or its repo line is
   not smithadifd/review-gate);
2. run the offline drift check over the folder: the six kinds
   check-ledger-vendor.py reports (changed, missing, extra, mode, symlink,
   untracked), with its allow-list unchanged (``review_gate_vendor_drift``);
   then read each vendored module's bytes once and hold them to their
   manifest blob id again, so the code executed below is the code checked
   (a file changed after the drift check is also ``review_gate_vendor_drift``);
3. read ``__version__`` from the vendored ``__init__.py`` as text, never
   executed: exactly one line must be ``__version__ = "X.Y.Z"`` and equal the
   pin's tag without its leading ``v`` (``review_gate_version_mismatch``);
4. check every sys.modules entry named ``review_gate`` or ``review_gate.*``:
   one with no ``__file__``, or whose ``__file__`` is not the vendored file of
   that module name, or that this loader did not load, or that it loaded
   from bytes other than the ones verified on this call, refuses
   (``review_gate_origin_invalid``; the design names the first two, the
   other two are stricter readings of "from the folder"); when this loader
   already loaded the package from the same bytes, that package is
   returned;
5. import the package by file location: every vendored module except
   ``__main__`` is executed from the bytes verified in step 2, through a
   finder present only for the duration of the load. No bytecode is read or
   written for the folder (a stale ``.pyc`` under ``__pycache__`` is never
   run), nothing is added to sys.path, and every package's ``__path__`` is
   empty afterwards, so no later import can reach the folder through the
   path finder.

Git unavailable, the repository not at the top of a git work tree, the check
script absent or unloadable, or a vendored file unreadable refuses
``review_gate_check_unavailable``. Nothing under skills/_lib/review_gate is
imported or executed before every check passes, and nothing falls back: not
to an installed review_gate, not to another copy.

At run time the files are held to the pin; CI's --source step (skills-ci.yml,
lint job) holds the pin to review-gate.

The repository root is this file's own resolved location (two folders up);
no argument, option or environment variable points the loader at another
tree.

Without a .git directory entry at that root, lanes.manifest is required.
Its LF/UTF-8 grammar is ``sha <40 lowercase hex>`` followed by sorted unique
``<40 lowercase hex> <canonical relative path>`` records, each LF-terminated.
Paths use the installer's alphabet [A-Za-z0-9._/+@=,~-], without empty, dot
or parent components. Bootstrap files (including this loader) are regular
files reached without child symlinks and held to their Git blob IDs before
either checker executes. Checkers and pin use the captured verified bytes;
vendor records must agree with both manifests. Invalid installs refuse
``review_gate_install_invalid``. A .git entry of any type keeps Git authority;
Git errors never select installed mode, nor does an ancestor Git checkout.
This detects drift relative to the writable install manifest, not malicious
rewrites of the loader or authenticated upstream provenance.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import os
import re
import stat
import sys
import threading
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECK_SCRIPT = REPO_ROOT / "scripts" / "check-review-gate-vendor.py"
# The private module name the check script is loaded under.
CHECK_MODULE = "_review_gate_loader_check"
PACKAGE = "review_gate"

PIN_MISSING = "review_gate_pin_missing"
PIN_INVALID = "review_gate_pin_invalid"
VENDOR_DRIFT = "review_gate_vendor_drift"
VERSION_MISMATCH = "review_gate_version_mismatch"
ORIGIN_INVALID = "review_gate_origin_invalid"
CHECK_UNAVAILABLE = "review_gate_check_unavailable"
INSTALL_INVALID = "review_gate_install_invalid"

_BOOTSTRAP = (
    "skills/_lib/review_gate_loader.py",
    "review-gate-vendor.pin",
    "scripts/check-review-gate-vendor.py",
    "scripts/check-ledger-vendor.py",
)
_INSTALL_HEADER = re.compile(r"sha [0-9a-f]{40}")
_INSTALL_RECORD = re.compile(r"([0-9a-f]{40}) ([A-Za-z0-9._/+@=,~-]+)")

_LOCK = threading.RLock()


class ReviewGateRefusal(RuntimeError):
    """The vendored review-gate cannot be loaded; ``name`` says why."""

    def __init__(self, name: str, detail: str) -> None:
        super().__init__(f"{name}: {detail}")
        self.name = name
        self.detail = detail


class _SourceOnlyLoader(importlib.machinery.SourceFileLoader):
    """Compile the file's source on every load; never read or write bytecode."""

    def get_code(self, fullname: str):  # type: ignore[override]
        return compile(self.get_data(self.path), self.path, "exec", dont_inherit=True)


class _VerifiedSourceLoader(importlib.abc.Loader):
    """Executes vendored modules from bytes already held to the pin.

    ``sources`` maps a module name to (file path, verified bytes, is package).
    The code is compiled from those bytes on every load: bytecode is never
    read or written."""

    # Marks a module this loader executed (read by _check_origins).
    _review_gate_verified = True

    def __init__(self, sources: dict[str, tuple[str, bytes, bool]]) -> None:
        self.sources = sources

    def create_module(self, spec):  # noqa: D102 - default module creation
        return None

    def exec_module(self, module: ModuleType) -> None:
        path, data, _ = self.sources[module.__name__]
        code = compile(data, path, "exec", dont_inherit=True)
        exec(code, module.__dict__)  # noqa: S102 - the verified vendored source

    def get_source(self, fullname: str) -> str:
        return self.sources[fullname][1].decode("utf-8")


class _VerifiedFinder(importlib.abc.MetaPathFinder):
    """Answers every ``review_gate`` name while a load runs, and only those.

    A name the pin does not list raises ModuleNotFoundError rather than fall
    through to the path finder."""

    def __init__(self, loader: _VerifiedSourceLoader) -> None:
        self.loader = loader

    def find_spec(self, fullname, path=None, target=None):
        if fullname != PACKAGE and not fullname.startswith(PACKAGE + "."):
            return None
        entry = self.loader.sources.get(fullname)
        if entry is None:
            raise ModuleNotFoundError(
                f"{fullname} is not a vendored review-gate module", name=fullname
            )
        file, _, is_package = entry
        spec = importlib.machinery.ModuleSpec(
            fullname, self.loader, origin=file, is_package=is_package
        )
        spec.has_location = True
        return spec


def _refuse(name: str, detail: str) -> None:
    raise ReviewGateRefusal(name, detail)


def _install_bytes(relative: str) -> bytes:
    """Read a regular install file without following any child-path symlink."""
    fd = os.open(REPO_ROOT, os.O_RDONLY | os.O_DIRECTORY)
    try:
        parts = relative.split("/")
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        child = os.open(
            parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
        )
        with os.fdopen(child, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ValueError(f"{relative} is not a regular file")
            return handle.read()
    finally:
        os.close(fd)


def _installed_bootstrap() -> tuple[dict[str, str], dict[str, bytes]] | None:
    """Select by root entries, never by a Git error or ancestor repository."""
    try:
        (REPO_ROOT / ".git").lstat()
    except FileNotFoundError:
        pass
    except OSError as exc:
        _refuse(INSTALL_INVALID, f"cannot inspect .git: {exc}")
    else:
        return None
    try:
        data = _install_bytes("lanes.manifest")
        text = data.decode("utf-8")
        if "\r" in text or not text.endswith("\n"):
            raise ValueError("lanes.manifest requires LF-terminated UTF-8 records")
        lines = text[:-1].split("\n")
        if not _INSTALL_HEADER.fullmatch(lines[0]):
            raise ValueError("lanes.manifest requires one lowercase 40-hex sha header")
        inventory: dict[str, str] = {}
        previous = ""
        for line in lines[1:]:
            match = _INSTALL_RECORD.fullmatch(line)
            if match is None:
                raise ValueError(f"malformed lanes.manifest record: {line!r}")
            blob, path = match.groups()
            if any(part in ("", ".", "..") for part in path.split("/")):
                raise ValueError(f"noncanonical lanes.manifest path: {path!r}")
            if path <= previous:
                raise ValueError("lanes.manifest paths must be sorted and unique")
            inventory[path] = blob
            previous = path
        sources = {}
        for path in _BOOTSTRAP:
            if path not in inventory:
                raise ValueError(f"lanes.manifest lists no {path}")
            source = _install_bytes(path)
            blob = hashlib.sha1(b"blob %d\0" % len(source) + source).hexdigest()
            if blob != inventory[path]:
                raise ValueError(f"{path} does not match lanes.manifest")
            sources[path] = source
        return inventory, sources
    except (OSError, UnicodeError, ValueError) as exc:
        _refuse(INSTALL_INVALID, str(exc))


def _load_check(data: bytes | None = None) -> ModuleType:
    """scripts/check-review-gate-vendor.py, loaded privately from its source."""
    if data is None and not CHECK_SCRIPT.is_file():
        _refuse(CHECK_UNAVAILABLE, f"scripts/{CHECK_SCRIPT.name} is absent")
    loader = _SourceOnlyLoader(CHECK_MODULE, str(CHECK_SCRIPT))
    spec = importlib.util.spec_from_file_location(CHECK_MODULE, CHECK_SCRIPT, loader=loader)
    if spec is None:
        _refuse(CHECK_UNAVAILABLE, f"no module spec for scripts/{CHECK_SCRIPT.name}")
    module = importlib.util.module_from_spec(spec)
    previous = sys.modules.get(CHECK_MODULE)
    sys.modules[CHECK_MODULE] = module
    try:
        if data is None:
            loader.exec_module(module)
        else:
            exec(compile(data, str(CHECK_SCRIPT), "exec", dont_inherit=True), module.__dict__)
    except Exception as exc:  # noqa: BLE001 - any load failure is the named refusal
        if previous is None:
            sys.modules.pop(CHECK_MODULE, None)
        else:
            sys.modules[CHECK_MODULE] = previous
        _refuse(CHECK_UNAVAILABLE, f"cannot load scripts/{CHECK_SCRIPT.name}: {exc}")
    if Path(module.REPO_ROOT) != REPO_ROOT:
        _refuse(
            CHECK_UNAVAILABLE,
            f"scripts/{CHECK_SCRIPT.name} resolves to {module.REPO_ROOT}, not {REPO_ROOT}",
        )
    return module


def _module_plan(manifest: dict[str, str]) -> dict[str, tuple[str, bool]]:
    """Module name -> (manifest path, is package) for each vendored module.

    A ``.py`` path is a module when every component is an identifier and each
    folder above it is a package (has ``__init__.py`` in the manifest), as
    Python's own import would read it; ``__main__`` modules are never run."""
    packages = {""}
    for path in manifest:
        if path == "__init__.py":
            continue
        if path.endswith("/__init__.py"):
            packages.add(path[: -len("/__init__.py")])
    plan: dict[str, tuple[str, bool]] = {}
    for path in manifest:
        if not path.endswith(".py"):
            continue
        parts = path[: -len(".py")].split("/")
        if not all(part.isidentifier() for part in parts):
            continue
        folders = parts[:-1]
        if any("/".join(folders[: depth + 1]) not in packages for depth in range(len(folders))):
            continue
        if parts[-1] == "__main__":
            continue
        if parts[-1] == "__init__":
            plan[".".join([PACKAGE, *folders])] = (path, True)
        else:
            plan[".".join([PACKAGE, *parts])] = (path, False)
    return plan


def _verified_sources(check: ModuleType, folder: Path, pin, plan, *, installed=False) -> dict:
    """Read each planned module once and hold its bytes to the manifest."""
    sources: dict[str, tuple[str, bytes, bool]] = {}
    for name, (path, is_package) in sorted(plan.items()):
        file = folder / path
        try:
            if file.is_symlink():
                _refuse(VENDOR_DRIFT, f"{check.VENDORED}/{path} is a symlink")
            data = _install_bytes(f"{check.VENDORED}/{path}") if installed else file.read_bytes()
        except (OSError, ValueError) as exc:
            _refuse(
                CHECK_UNAVAILABLE,
                f"cannot read {check.VENDORED}/{path}: {exc}",
            )
        if check.blob_id(data) != pin.manifest[path]:
            _refuse(
                VENDOR_DRIFT,
                f"{check.VENDORED}/{path} no longer matches its manifest line "
                "(changed after the drift check)",
            )
        sources[name] = (str(file), data, is_package)
    return sources


def _check_origins(folder: Path, plan, sources) -> ModuleType | None:
    """Refuse any review_gate module this loader did not load from the folder
    from the bytes verified on this call.

    Returns the package when this loader already loaded it, else None."""
    present = sorted(
        name for name in list(sys.modules) if name == PACKAGE or name.startswith(PACKAGE + ".")
    )
    for name in present:
        module = sys.modules.get(name)
        file = getattr(module, "__file__", None)
        if not isinstance(file, str) or not file:
            _refuse(ORIGIN_INVALID, f"{name} is already imported with no __file__")
        try:
            resolved = Path(file).resolve()
        except (OSError, RuntimeError, ValueError):
            _refuse(ORIGIN_INVALID, f"{name} is already imported from {file!r}")
        expected = plan.get(name)
        if expected is None or resolved != (folder / expected[0]).resolve():
            _refuse(
                ORIGIN_INVALID,
                f"{name} is already imported from {file}, not from the vendored "
                f"{folder.relative_to(REPO_ROOT).as_posix()}",
            )
        loader = getattr(module, "__loader__", None)
        if not getattr(loader, "_review_gate_verified", False):
            _refuse(
                ORIGIN_INVALID,
                f"{name} is already imported from {file} by another loader, not "
                "load_review_gate",
            )
        loaded = getattr(loader, "sources", {}).get(name)
        if loaded is None or loaded[1] != sources[name][1]:
            _refuse(
                ORIGIN_INVALID,
                f"{name} was loaded from bytes that no longer match {PACKAGE}'s pin; "
                "start a new process to load the current copy",
            )
    if not present:
        return None
    if PACKAGE not in present:
        _refuse(ORIGIN_INVALID, f"{present[0]} is already imported without its package")
    return sys.modules[PACKAGE]


def load_review_gate() -> ModuleType:
    """The vendored review_gate package; raises ReviewGateRefusal by name."""
    with _LOCK:
        installed = _installed_bootstrap()
        bootstrap = installed[1] if installed is not None else {}
        check = (
            _load_check(bootstrap["scripts/check-review-gate-vendor.py"])
            if installed else _load_check()
        )
        try:
            # 1. The pin, read through the check's private instance.
            if installed:
                vendor = check.vendor_check(bootstrap["scripts/check-ledger-vendor.py"])
                pin = check.read_vendor_pin(vendor, bootstrap["review-gate-vendor.pin"])
                warned = check._installed_offline(vendor, pin, installed[0])
            else:
                vendor = check.vendor_check()
                pin = check.read_vendor_pin(vendor)
                warned = check.offline(vendor, pin)
            for path in warned:
                print(
                    f"{check.PREFIX} warning: untracked {path} is not a vendored file; "
                    "it does not fail the check, remove it",
                    file=sys.stderr,
                )
            folder = REPO_ROOT / check.VENDORED
            plan = _module_plan(pin.manifest)
            sources = _verified_sources(vendor, folder, pin, plan, installed=installed is not None)
            # 3. The version, from the verified __init__.py bytes as text.
            init = sources.get(PACKAGE)
            check.check_version(pin, init[1] if init is not None else None)
        except check.Refusal as exc:
            raise ReviewGateRefusal(exc.name, exc.detail) from None
        # 4. What is already imported under the package's name.
        existing = _check_origins(folder, plan, sources)
        if existing is not None:
            return existing
        # 5. The import, by file location, from the verified bytes only. Every
        # package spec has an empty submodule search path, so once the finder
        # is gone no import can reach the folder through the path finder.
        loader = _VerifiedSourceLoader(sources)
        finder = _VerifiedFinder(loader)
        sys.meta_path.insert(0, finder)
        try:
            for name in sorted(sources):
                importlib.import_module(name)
        except BaseException:
            for name in [n for n in sys.modules if n == PACKAGE or n.startswith(PACKAGE + ".")]:
                del sys.modules[name]
            raise
        finally:
            while finder in sys.meta_path:
                sys.meta_path.remove(finder)
        return sys.modules[PACKAGE]
