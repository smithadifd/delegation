#!/usr/bin/env python3
"""Resolve one pinned second-family adapter; never discover or execute an engine.

Second-family callers must call require_second_family before launch records,
agents or probes, including dry runs. Claude-only launch, catalog and context
paths use allow_claude_only and need no adapter. Optional meters report engine
usage unavailable without blocking. The separate runtime-check command only runs
fixed version/import probes; it installs nothing and reads no adapter configuration.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import subprocess
import sys
from typing import Any

_overrides_spec = importlib.util.spec_from_file_location(
    "lane_engine_overrides",
    Path(__file__).resolve().parents[1] / "skills" / "_lib" / "overrides.py",
)
assert _overrides_spec is not None and _overrides_spec.loader is not None
_overrides = importlib.util.module_from_spec(_overrides_spec)
_overrides_spec.loader.exec_module(_overrides)

DECLARATION_INVALID = "lane_engine_declaration_invalid"
ADAPTER_UNVERIFIED = "lane_engine_adapter_unverified"
CONTRACT_INVALID = "lane_engine_contract_invalid"
GUARD_UNVERIFIED = "lane_engine_guard_unverified"
SECOND_FAMILY_ENGINE_FILENAME = "second-family-engine.json"
ENTRY_KEYS = frozenset("ACGUPQMRX")

# OMP's floor is the installed, tested version, not a historical minimum.
# Lower its one tuple only with evidence of an earlier compatible release and a
# test for the new boundary. It covers --no-session, JSON mode, config overlays,
# tool selection, --no-rules, hooks, bash.autoBackground/async configuration and
# catalog selector/contextWindow fields. Codex's floor covers inline profiles
# (lane-launch.sh). Compatibility is separate from adapter provenance/admission.
RUNTIME_FLOORS = {"omp": (19, 4, 5), "codex": (0, 153, 0)}
_VERSION_PREFIXES = {"python": r"Python ", "omp": r"(?:omp[/ ])?", "codex": r"codex-cli "}


class Refusal(ValueError):
    """A named socket refusal."""

    def __init__(self, token: str, detail: str):
        self.token = token
        self.detail = detail
        super().__init__(f"{token}: {detail}")


@dataclass(frozen=True)
class EngineAdapter:
    adapter: Path
    revision: str
    entries: dict[str, dict[str, Any]]
    dependencies: tuple[Path, ...]


@dataclass(frozen=True)
class RuntimePin:
    name: str
    observed: str
    required: str
    passed: bool


def check_runtime_version(name: str, observed: str) -> RuntimePin:
    """Compare a fresh --version answer in one place; unknown shapes fail closed.

    Grammar: Python N.N.N; codex-cli N.N.N; OMP N.N.N, omp/N.N.N or
    omp N.N.N. Each ASCII numeric part has 1-4 digits; one final LF is optional.
    No banners, suffixes (including prereleases), extra spaces or lines.
    """
    floor = (3, 10, 0) if name == "python" else RUNTIME_FLOORS[name]
    match = re.fullmatch(
        _VERSION_PREFIXES[name] + r"([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})\n?",
        observed,
    )
    passed = match is not None and tuple(map(int, match.groups())) >= floor
    return RuntimePin(name, observed, ">=" + ".".join(map(str, floor)), passed)


def _runtime_probe(argv: list[str]) -> str:
    try:
        return subprocess.run(
            argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            check=True, timeout=5,
        ).stdout
    except FileNotFoundError:
        return "missing"
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return "probe-failed"


def check_runtime_pins() -> tuple[RuntimePin, ...]:
    """Read current PATH runtimes every time; no cache, installs or launch writes.

    Module probes use the same python3 as the version probe, isolated from the
    working directory, user site and PYTHON* environment, with bytecode writes
    disabled. PyYAML is required here because the walk parses workflow files.
    """
    pins = [
        check_runtime_version(name, _runtime_probe([tool, "--version"]))
        for name, tool in (("python", "python3"), ("omp", "omp"), ("codex", "codex"))
    ]
    for name, module in (("pytest", "pytest"), ("pyyaml", "yaml")):
        observed = _runtime_probe(["python3", "-I", "-B", "-c", f"import {module}; print('importable')"])
        pins.append(RuntimePin(name, observed, "importable", observed == "importable\n"))
    return tuple(pins)


def runtime_check() -> int:
    """Emit exactly five lines: (PASS|GAP) NAME observed=JSON required=JSON.

    NAME is python, omp, codex, pytest or pyyaml, in that order. JSON values are
    strings, so arbitrary probe output cannot inject a second report line.
    Any GAP returns 1; otherwise 0. This does not admit an adapter or launch.
    """
    pins = check_runtime_pins()
    for pin in pins:
        status = "PASS" if pin.passed else "GAP"
        print(f"{status} {pin.name} observed={json.dumps(pin.observed)} required={json.dumps(pin.required)}")
    return int(not all(pin.passed for pin in pins))


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError(f"not a JSON value: {value}")


def _json_object(data: bytes, token: str) -> dict[str, Any]:
    try:
        document = json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
        if not isinstance(document, dict):
            raise ValueError("expected one JSON object")
        return document
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise Refusal(token, f"invalid JSON object: {exc}") from exc


def second_family_engine_override_path() -> Path:
    """Reject dangling declarations before the shared reader selects a folder."""
    folders = [_overrides.toolkit_config_dir()]
    # Older shared readers expose only the current folder.
    previous_folder = getattr(_overrides, "previous_toolkit_config_dir", None)
    if previous_folder is not None:
        folders.append(previous_folder())
    try:
        for folder in folders:
            path = folder / SECOND_FAMILY_ENGINE_FILENAME
            if path.is_symlink() and not path.exists():
                raise Refusal(DECLARATION_INVALID, f"dangling declaration: {path}")
    except OSError as exc:
        raise Refusal(DECLARATION_INVALID, f"cannot inspect declaration: {exc}") from exc
    # This is an any-folder validity check, not a replacement for shared preference.
    return _overrides.toolkit_override_path(SECOND_FAMILY_ENGINE_FILENAME)


def read_declaration() -> dict[str, str] | None:
    """Read a complete declaration, not a sparse override or a merged default."""
    path = second_family_engine_override_path()
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refusal(DECLARATION_INVALID, f"cannot inspect declaration: {exc}") from exc
    try:
        document = _json_object(path.read_bytes(), DECLARATION_INVALID)
        if set(document) != {"schema", "adapter", "revision", "sha256"}:
            raise ValueError("expected exactly schema, adapter, revision, sha256")
        if any(not isinstance(value, str) or not value for value in document.values()):
            raise ValueError("all declaration values must be nonempty strings")
        if document["schema"] != "second-family-engine/v1":
            raise ValueError("schema must be second-family-engine/v1")
        if re.fullmatch(r"[0-9a-f]{40}", document["revision"]) is None:
            raise ValueError("revision must be a full lowercase commit id")
        if re.fullmatch(r"[0-9a-f]{64}", document["sha256"]) is None:
            raise ValueError("sha256 must be 64 lowercase hex characters")
        adapter = Path(document["adapter"])
        if not adapter.is_absolute() or "\0" in document["adapter"]:
            raise ValueError("adapter must be an absolute regular-file path")
        try:
            mode = adapter.lstat().st_mode
        except FileNotFoundError:
            # A well-formed path whose installed file disappeared is unverified.
            return document
        if not stat.S_ISREG(mode):
            raise ValueError("adapter must be a regular file, not a symlink")
        return document
    except (OSError, ValueError) as exc:
        if isinstance(exc, Refusal):
            raise
        raise Refusal(DECLARATION_INVALID, f"invalid declaration: {exc}") from exc


def _git(directory: Path, *args: str) -> bytes:
    # The adapter's own work tree is authoritative, not an inherited GIT_DIR,
    # replacement object, user config, or a partial clone's network fetch.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), *args], env=env,
            capture_output=True, check=True, timeout=10,
        )
        return result.stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refusal(ADAPTER_UNVERIFIED, f"cannot verify Git object: {exc}") from exc


def _worktree(directory: Path) -> Path:
    return Path(os.fsdecode(_git(directory, "rev-parse", "--show-toplevel").rstrip(b"\n")))


def _no_symlinks(path: Path, root: Path, token: str) -> None:
    current = root
    try:
        for part in path.relative_to(root).parts:
            current = current / part
            if current.is_symlink():
                raise Refusal(token, f"symlink component: {current}")
    except (OSError, ValueError) as exc:
        raise Refusal(token, f"cannot verify path: {exc}") from exc


def _read_regular(path: Path) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise Refusal(ADAPTER_UNVERIFIED, f"not a regular file: {path}")
            return stream.read()
    except OSError as exc:
        raise Refusal(ADAPTER_UNVERIFIED, f"cannot read adapter file: {exc}") from exc


def _pinned_bytes(path: Path, root: Path, revision: str) -> bytes:
    _no_symlinks(path, root, ADAPTER_UNVERIFIED)
    if _worktree(path.parent) != root:
        raise Refusal(ADAPTER_UNVERIFIED, f"file is in a different work tree: {path}")
    data = _read_regular(path)
    relative = path.relative_to(root).as_posix()
    blob = _git(path.parent, "cat-file", "blob", f"{revision}:{relative}")
    if data != blob:
        raise Refusal(ADAPTER_UNVERIFIED, f"working-tree bytes differ from pinned blob: {path}")
    return data


def _contract(data: bytes, adapter: Path, root: Path) -> tuple[dict, tuple[Path, ...]]:
    document = _json_object(data, CONTRACT_INVALID)
    if set(document) != {"version", "entries", "dependencies"}:
        raise Refusal(CONTRACT_INVALID, "expected exactly version, entries, dependencies")
    if type(document["version"]) is not int or document["version"] != 1:
        raise Refusal(CONTRACT_INVALID, "version must be the integer 1")
    entries = document["entries"]
    if not isinstance(entries, dict) or set(entries) != ENTRY_KEYS:
        raise Refusal(CONTRACT_INVALID, "entries must contain exactly A, C, G, U, P, Q, M, R, X")
    if any(not isinstance(value, dict) for value in entries.values()):
        raise Refusal(CONTRACT_INVALID, "each entry must be an object")
    dependencies = document["dependencies"]
    if not isinstance(dependencies, list):
        raise Refusal(CONTRACT_INVALID, "dependencies must be a list")
    paths: list[Path] = []
    seen: set[Path] = set()
    for dependency in dependencies:
        if (not isinstance(dependency, str) or not dependency or "\0" in dependency
                or PurePosixPath(dependency).is_absolute()):
            raise Refusal(CONTRACT_INVALID, "dependencies must be relative POSIX paths")
        original = adapter.parent / dependency
        path = Path(posixpath.normpath(original))
        if not path.is_relative_to(root):
            raise Refusal(CONTRACT_INVALID, "dependency escapes the adapter work tree")
        _no_symlinks(original, root, CONTRACT_INVALID)
        if path in seen:
            raise Refusal(CONTRACT_INVALID, "duplicate normalised dependency path")
        seen.add(path)
        paths.append(path)
    return entries, tuple(paths)


def require_second_family() -> EngineAdapter:
    """Refuse before any second-family launch record, agent, probe or dry run."""
    declaration = read_declaration()
    if declaration is None:
        raise Refusal("lane_engine_unconfigured", "no second-family engine is configured")
    adapter = Path(declaration["adapter"])
    root = _worktree(adapter.parent)
    # Normalise only after refusing symlinks, including a component before '..'.
    _no_symlinks(adapter, root, ADAPTER_UNVERIFIED)
    adapter = Path(os.path.normpath(adapter))
    if not adapter.is_relative_to(root):
        raise Refusal(ADAPTER_UNVERIFIED, "adapter is outside its work tree")
    revision = declaration["revision"]
    if _git(adapter.parent, "cat-file", "-t", revision).strip() != b"commit":
        raise Refusal(ADAPTER_UNVERIFIED, "revision does not name a commit object")
    data = _pinned_bytes(adapter, root, revision)
    if hashlib.sha256(data).hexdigest() != declaration["sha256"]:
        raise Refusal(ADAPTER_UNVERIFIED, "adapter sha256 does not match declaration")
    entries, dependencies = _contract(data, adapter, root)
    for dependency in dependencies:
        _pinned_bytes(dependency, root, revision)
    return EngineAdapter(adapter, revision, entries, dependencies)


def verify_installed_guard(selected: EngineAdapter) -> Path:
    """Read G from this selection, not a second lookup of the declaration."""
    path = Path(__file__).resolve().parents[1] / "skills/orchestrate/managed_hook_prereq.py"
    spec = importlib.util.spec_from_file_location("lane_engine_guard", path)
    assert spec is not None and spec.loader is not None
    checker = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(checker)
    except (OSError, ImportError, SyntaxError) as exc:
        raise Refusal(GUARD_UNVERIFIED, f"cannot load guard verifier: {exc}") from exc
    try:
        return checker.verify_guard_installation(selected.entries["G"])
    except checker.Refusal as exc:
        raise Refusal(GUARD_UNVERIFIED, str(exc)) from exc


def allow_claude_only() -> None:
    """Allow Claude-only launch, catalog and context paths without reading config."""
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check", "runtime-check"])
    args = parser.parse_args()
    if args.command == "runtime-check":
        return runtime_check()
    try:
        selected = require_second_family()
        verify_installed_guard(selected)
    except Refusal as exc:
        # Same component: token: reason shape as lane_result, on one stderr line.
        reason = " ".join(exc.detail.splitlines())
        print(f"lane_engine: {exc.token}: {reason}", file=sys.stderr)
        return 2
    print(f"lane_engine=ok adapter={selected.adapter} revision={selected.revision}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
