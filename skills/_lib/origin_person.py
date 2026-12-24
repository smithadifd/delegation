"""Read the configured person once per process, including a cached refusal.

ORIGIN_PERSON takes precedence over the session-handoff harness config's
origin_person key (including its established per-skill override). An explicit
empty or malformed environment value refuses; it never falls through to config.
The token is ASCII [A-Za-z][A-Za-z0-9]*, with no hyphen or underscore.
"""

from __future__ import annotations

import importlib.util
import os
import re
import sys
from functools import cache
from pathlib import Path


@cache
def read_origin_person() -> tuple[str | None, str | None]:
    """Return (person, refusal); exactly one is non-null, never a default name."""
    source = "ORIGIN_PERSON"
    if source in os.environ:
        value = os.environ[source]
    else:
        source = "harness config origin_person"
        try:
            spec = importlib.util.spec_from_file_location(
                "origin_person_harness_paths",
                Path(__file__).resolve().parent.parent / "session-handoff" / "harness_paths.py",
            )
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            value = module._load_config(None).get("origin_person")
        except (OSError, ValueError, TypeError) as error:
            return None, f"{source}: cannot read the configured person: {error}"
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", value) is None:
        return None, f"{source}: the configured person must match [A-Za-z][A-Za-z0-9]*"
    return value, None
