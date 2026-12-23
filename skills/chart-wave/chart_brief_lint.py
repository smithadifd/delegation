#!/usr/bin/env python3
r"""Lint a CHART launch brief for the required `BINDING CONSTRAINT:` line.

The launching director fills the brief; this lint is the fail-closed check
that a CHART run can use before surveying. Empty is allowed only as
`BINDING CONSTRAINT: none named`.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path

#: A `BINDING CONSTRAINT:` line at the start of a line, capturing the value.
_BINDING_CONSTRAINT_RE = re.compile(
    r"^BINDING CONSTRAINT:\s*(?P<value>.*)$",
    re.MULTILINE | re.IGNORECASE,
)

#: An unfilled template placeholder such as `<constraint>`.
_PLACEHOLDER_RE = re.compile(r"<[^<>]*>")

#: Explicit empty form allowed when there is genuinely no constraint.
_NONE_NAMED = "none named"


def check_binding_constraint(text: str) -> list[str]:
    """Return a list of human-readable errors for the brief text.

    An empty list means the brief carries a valid `BINDING CONSTRAINT:` line.
    The lint is intentionally narrow: it checks presence and that the value is
    not empty, accepting `none named` as the only empty form. It does not try
    to judge whether a director-filled constraint is well-formed.
    """
    matches = list(_BINDING_CONSTRAINT_RE.finditer(text))
    if not matches:
        return ["missing required `BINDING CONSTRAINT:` line"]

    errors: list[str] = []
    for match in matches:
        value = match.group("value").strip()
        if not value:
            errors.append(
                "`BINDING CONSTRAINT:` line is empty; use `none named` if there is no constraint"
            )
            continue
        if value.lower() == _NONE_NAMED:
            continue
        if _PLACEHOLDER_RE.search(value):
            errors.append(
                "`BINDING CONSTRAINT:` line still holds a placeholder; name the constraint "
                "or use `none named`"
            )
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path, help="CHART brief files to lint")
    args = parser.parse_args(argv)

    errors: list[str] = []
    for path in args.paths:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(f"{path}: could not read: {exc}")
            continue
        for error in check_binding_constraint(text):
            errors.append(f"{path}: {error}")

    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
