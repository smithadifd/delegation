#!/usr/bin/env python3
"""Offline gh seam for row_merge_probe tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time

RESPONSES = {
    "11": {
        "state": "MERGED",
        "mergeCommit": {"oid": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
        "mergedAt": "2026-09-24T10:00:00Z",
    },
    "22": {
        "state": "MERGED",
        "mergeCommit": {"oid": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"},
        "mergedAt": "2026-09-24T11:00:00Z",
    },
    "33": {
        "state": "MERGED",
        "mergeCommit": {"oid": "cccccccccccccccccccccccccccccccccccccccc"},
        "mergedAt": "2026-09-24T12:00:00Z",
    },
    "44": {"state": "OPEN", "mergeCommit": None, "mergedAt": None},
    "55": {
        "state": "MERGED",
        "mergeCommit": {"oid": "dddddddddddddddddddddddddddddddddddddddd"},
        "mergedAt": "2026-09-24T14:00:00Z",
    },
    "77": {"state": "OPEN", "mergeCommit": None, "mergedAt": None},
    "99": {
        "state": "MERGED",
        "mergeCommit": {"oid": "9999999999999999999999999999999999999999"},
        "mergedAt": "2026-09-24T13:00:00Z",
    },
    "88": {
        "state": "MERGED",
        "mergeCommit": {"oid": "85b6f6e0c024a5dc111111111111111111111111"},
        "mergedAt": "2026-09-24T22:47:39Z",
    },
    "97": {
        "state": "MERGED",
        "mergeCommit": {"oid": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"},
        "mergedAt": "2026-09-24T15:00:00Z",
    },
    "514": {
        "state": "MERGED",
        "mergeCommit": {"oid": "784634f6ef0270e7222222222222222222222222"},
        "mergedAt": "2026-09-24T22:47:39Z",
    },
}


def main() -> int:
    expected_tail = ["--repo", "acme/toolkit", "--json", "state,mergeCommit,mergedAt"]
    if len(sys.argv) != 8 or sys.argv[1:3] != ["pr", "view"] or sys.argv[4:] != expected_tail:
        print(f"unexpected fake gh argv: {sys.argv[1:]!r}", file=sys.stderr)
        return 2
    number = sys.argv[3]
    log_path = os.environ.get("FAKE_GH_CALL_LOG")
    if log_path:
        with Path(log_path).open("a", encoding="utf-8") as stream:
            stream.write(number + "\n")
    response = RESPONSES.get(number)
    mode = os.environ.get("FAKE_GH_MODE")
    if mode == "invalid_json":
        print("{")
        return 0
    if mode == "timeout":
        time.sleep(1)
    if mode == "missing_fields":
        response = {"state": "MERGED"}
    if response is None:
        print(f"unknown fake PR: {number}", file=sys.stderr)
        return 1
    print(json.dumps(response, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
