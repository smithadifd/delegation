"""Resolve adapter roles from one explicit declaration; standard library only.

Grammar: UTF-8 JSON (no BOM), exactly one object from role names to paths,
with no duplicate keys. Roles match ``[a-z][a-z0-9]*(?:-[a-z0-9]+)*``.
Paths are nonempty POSIX repository-relative paths: slash-separated ASCII
``[A-Za-z0-9._-]+`` components, none equal to ``.`` or ``..``. No leading,
trailing or repeated slash, backslash, drive prefix, whitespace or control
character is accepted. Different roles may name the same path; ``{}`` is valid.

``load_registry(declaration)`` reads a regular file without following a symlink
in any path component. It validates the entire declaration before returning a
snapshot. ``required(role)`` refuses an unset role; ``optional(role)`` returns
None for an unset role only. Both refuse malformed role names. Malformed or
unreadable declarations always raise RegistryError, including for optional
lookups. Nothing searches for a declaration or target, imports a loop module,
consults environment configuration, or checks whether a target exists. Returned
strings are exactly the declared repository-relative paths; callers supply the
repository root when they need absolute paths. The declaration is data, not
permission to execute a target.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
from types import MappingProxyType

_ROLE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_COMPONENT = re.compile(r"[A-Za-z0-9._-]+")


class RegistryError(ValueError):
    """The declaration or requested role cannot be resolved as declared."""


def _role(role: str) -> None:
    if not isinstance(role, str) or _ROLE.fullmatch(role) is None:
        raise RegistryError("adapter_registry_invalid_role")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for role, path in pairs:
        if role in result:
            raise RegistryError("adapter_registry_duplicate_role")
        result[role] = path
    return result


def _read(declaration: str | os.PathLike[str]) -> str:
    path = Path(declaration).absolute()
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    # Descriptor-relative traversal refuses symlinks in ancestors too, without
    # a check/open race. NONBLOCK prevents a FIFO from blocking before fstat.
    directory = os.open(path.anchor, directory_flags)
    try:
        for component in path.parts[1:-1]:
            child = os.open(component, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory)
    finally:
        os.close(directory)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise RegistryError("adapter_registry_not_regular")
        with os.fdopen(descriptor, "r", encoding="utf-8", closefd=False) as stream:
            return stream.read()
    finally:
        os.close(descriptor)


class Registry:
    """An admitted snapshot with explicit required and optional lookup modes."""

    def __init__(self, paths: dict[str, str]):
        self._paths = MappingProxyType(paths)

    def optional(self, role: str) -> str | None:
        _role(role)
        return self._paths.get(role)

    def required(self, role: str) -> str:
        path = self.optional(role)
        if path is None:
            raise RegistryError(f"adapter_registry_missing_role: {role}")
        return path


def load_registry(declaration: str | os.PathLike[str]) -> Registry:
    """Read and validate the one caller-named declaration, or refuse."""
    try:
        raw = _read(declaration)
    except OSError as exc:
        raise RegistryError("adapter_registry_unreadable") from exc
    except UnicodeError as exc:
        raise RegistryError("adapter_registry_malformed") from exc
    try:
        paths = json.loads(raw, object_pairs_hook=_unique_object)
    except json.JSONDecodeError as exc:
        raise RegistryError("adapter_registry_malformed") from exc
    if not isinstance(paths, dict):
        raise RegistryError("adapter_registry_invalid_declaration")
    for role, path in paths.items():
        _role(role)
        if (not isinstance(path, str) or not path
                or any(component in (".", "..") or _COMPONENT.fullmatch(component) is None
                       for component in path.split("/"))):
            raise RegistryError("adapter_registry_invalid_path")
    return Registry(paths)
