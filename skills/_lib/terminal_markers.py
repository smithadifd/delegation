#!/usr/bin/env python3
"""Additive interactive-environment markers for the close and git guard.

``terminal-markers.json`` lives in the existing toolkit override directory.
Absent files and ``{"prefixes": []}`` retain the built-in markers. The only
accepted document is an object with exactly one key, ``prefixes``: zero to
16 strings matching ``[A-Z][A-Z0-9]{0,30}_`` (2–32 ASCII characters).
Duplicates in the list are dropped in order; duplicate object keys refuse.

``python3 -I skills/_lib/terminal_markers.py names`` prints effective prefixes,
one per line. Refusals name the source and defect on stderr and exit 2.
Nothing reads configuration on import. Deploy the matching guard reader before
placing a declaration; this module neither installs a hook nor places a file.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys

# Load by path: the guard invokes this entry point with Python isolated (-I).
_spec = importlib.util.spec_from_file_location(
    "terminal_marker_overrides", Path(__file__).with_name("overrides.py")
)
overrides = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(overrides)

INTERACTIVE_ENV_VARS: tuple[str, ...] = ("TERM_PROGRAM",)
BUILTIN_PREFIXES: tuple[str, ...] = ("CMUX_",)
_PREFIX = re.compile(r"[A-Z][A-Z0-9]{0,30}_", re.ASCII)


class TerminalMarkersError(ValueError):
    """The declaration cannot safely determine interactive context."""


def effective_prefixes() -> tuple[str, ...]:
    """Read one declaration snapshot; return built-ins then unique additions.

    Open without following the final symlink, then validate and read the same
    descriptor. Nonblocking open prevents a FIFO writer from stalling refusal.
    An atomic replacement by the configuration owner affects the next call;
    malformed or partially written content refuses rather than granting headless.
    """
    path = overrides.toolkit_override_path("terminal-markers.json")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return BUILTIN_PREFIXES
    except OSError as exc:
        raise TerminalMarkersError(f"{path}: could not read declaration ({exc})") from exc

    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise TerminalMarkersError(f"{path}: not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read()
    except OSError as exc:
        raise TerminalMarkersError(f"{path}: could not read declaration ({exc})") from exc
    finally:
        os.close(fd)

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise TerminalMarkersError(f"{path}: duplicate key {key!r}")
            result[key] = value
        return result

    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise TerminalMarkersError(f"{path}: invalid UTF-8 JSON ({exc})") from exc
    if not isinstance(document, dict) or set(document) != {"prefixes"}:
        raise TerminalMarkersError(f"{path}: expected exactly the key 'prefixes'")
    prefixes = document["prefixes"]
    if not isinstance(prefixes, list) or len(prefixes) > 16:
        raise TerminalMarkersError(f"{path}: prefixes must be a list of 0 to 16 strings")
    for prefix in prefixes:
        if not isinstance(prefix, str) or _PREFIX.fullmatch(prefix) is None:
            raise TerminalMarkersError(
                f"{path}: prefix must match [A-Z][A-Z0-9]{{0,30}}_ (2 to 32 characters)"
            )
    return tuple(dict.fromkeys((*BUILTIN_PREFIXES, *prefixes)))


def _main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("names",))
    parser.parse_args(argv)
    try:
        prefixes = effective_prefixes()
    except TerminalMarkersError as exc:
        print(exc, file=sys.stderr)
        return 2
    print("\n".join(prefixes))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
