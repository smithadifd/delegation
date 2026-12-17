"""Validate the complete supplied paths/meters document before publication.

The configuration folder is the trust root; linked parents are supported.
The regular leaf is checked and read through one no-follow descriptor.
Callers resolve a supplied path; ``None`` only represents an unsupplied direct
validator invocation, since the overrides helper always returns a path.
"""
from __future__ import annotations

import errno
import os
import json
from pathlib import Path
import stat

_Declaration = tuple[tuple[str, str, str], tuple[tuple[str, str, bool], ...]]


class _DeclarationError(OSError):
    def __init__(self, reason: str, path: Path | None = None):
        super().__init__(f'invalid close-paths-meter declaration ({reason}): {path}')
        self.reason = reason
        self.path = path


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DeclarationError('json')
        result[key] = value
    return result


def _fields(value: object, keys: set[str]) -> dict:
    if not isinstance(value, dict) or value.keys() != keys:
        raise _DeclarationError('schema')
    return value


def _path(value: object, *, directory: bool) -> str:
    if not isinstance(value, str) or not value.startswith('~/'):
        raise _DeclarationError('schema')
    relative = value[2:]
    if directory and relative.endswith('/'):
        relative = relative[:-1]
    if any(char in relative for char in ('\\', '\x00', '~', '$')):
        raise _DeclarationError('schema')
    if any(part in ('', '.', '..') for part in relative.split('/')):
        raise _DeclarationError('schema')
    return value


def _load(source: Path | None) -> _Declaration:
    if source is None:
        raise _DeclarationError('unsupplied', source)
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise _DeclarationError('provenance', source)
            with os.fdopen(fd, 'rb', closefd=False) as stream:
                raw = stream.read()
        finally:
            os.close(fd)
    except _DeclarationError:
        raise
    except FileNotFoundError as exc:
        raise _DeclarationError('missing', source) from exc
    except OSError as exc:
        reason = 'provenance' if exc.errno == errno.ELOOP else 'unreadable'
        raise _DeclarationError(reason, source) from exc
    try:
        return _decode(raw)
    except _DeclarationError as exc:
        raise _DeclarationError(exc.reason, source) from exc


def _decode(raw: bytes) -> _Declaration:
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise _DeclarationError('encoding') from exc
    try:
        document = json.loads(text, object_pairs_hook=_object)
    except json.JSONDecodeError as exc:
        raise _DeclarationError('json') from exc
    document = _fields(document, {'defaults', 'meters'})
    defaults = _fields(document['defaults'], {'mirror_dir', 'report_dir', 'usage_cache'})
    paths = (_path(defaults['mirror_dir'], directory=True),
             _path(defaults['report_dir'], directory=True),
             _path(defaults['usage_cache'], directory=False))
    meters = document['meters']
    if not isinstance(meters, list) or len(meters) != 4:
        raise _DeclarationError('schema')
    roles = {'primary', 'build', 'weekly', 'advisory'}
    keys = set()
    records = []
    for item in meters:
        item = _fields(item, {'role', 'key', 'required'})
        role, key, required = item['role'], item['key'], item['required']
        if not isinstance(role, str) or role not in roles:
            raise _DeclarationError('schema')
        roles.remove(role)
        if not isinstance(key, str) or not key or key in keys:
            raise _DeclarationError('schema')
        keys.add(key)
        if type(required) is not bool:
            raise _DeclarationError('schema')
        records.append((role, key, required))
    return paths, tuple(records)
