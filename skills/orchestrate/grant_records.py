"""Child-process grant protocol shared by launch, dispatch and audit readers.

One request opens one ledger in a fresh interpreter. Success is one JSON object;
refusal is one named stderr line and a nonzero exit. No caller supplies election
ids to a writer. Dispatch records retain only the grant id and deciding event.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys

WRITER = Path(__file__).resolve().parent / "grant_writer.py"


class Refused(RuntimeError):
    pass


def design_exception_grant_id(row: str, digest: str) -> str:
    """A changed scope has a new grant id; row and digest have exact grammars."""
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", row) is None:
        raise ValueError("invalid design row")
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise ValueError("invalid design scope digest")
    return f"grant:design-exception:{row}:{digest[:12]}"


def request(command: str, *, database: str | None = None, **fields) -> dict:
    payload = dict(fields, command=command, database=(os.environ.get("LEDGER_DB", "")
                                                    if database is None else database))
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-B", str(WRITER), "grants"],
            input=json.dumps(payload), capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused("records_unavailable: grant child did not complete") from exc
    if done.returncode:
        message = done.stderr.strip()
        if re.fullmatch(r"[a-z][a-z0-9_]*(?:: [^\r\n]*)?", message) is None:
            message = "records_unavailable: grant child failed"
        raise Refused(message)
    try:
        answer = json.loads(done.stdout)
        if not isinstance(answer, dict):
            raise ValueError("not an object")
        return answer
    except ValueError as exc:
        raise Refused("records_unavailable: malformed grant response") from exc
