"""The markdown import writes only source locators the ledger can read back.

``ledger export-item --ticket`` reads ``rel:line@commit`` from an item's
``source`` and refuses any locator ``split_source_locator`` rejects. The
import's ``valid_source`` is the write-side check, so it must accept exactly
what the read side accepts.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ledger.export import split_source_locator  # noqa: E402
from ledger_import.importer import valid_source  # noqa: E402

SHA = "0123456789abcdef0123456789abcdef01234567"

SOURCE_CASES = [
    f"a.md:1@{SHA}",
    f"a.md:1@{SHA.upper()}",
    "a.md:1@abcdef0",
    "a.md:1@abcdef",           # 6 hex digits
    "a.md:1@" + "a" * 64,
    "a.md:1@" + "a" * 65,
    f"a.md:1@{SHA}+dirty",
    "a.md:1@untracked",
    "a.md:1@untracked+dirty",
    "a.md:1@-0123456",
    "a.md:1@--output=/x",
    "a.md:0@abcdef0",
    "a.md:x@abcdef0",
    "../a.md:1@abcdef0",
    "/etc/passwd:1@abcdef0",
    "a.md:1@",
    "no-locator",
]


@pytest.mark.parametrize("source", SOURCE_CASES)
def test_write_refuses_exactly_what_read_refuses(source):
    try:
        split_source_locator(source)
        read_ok = True
    except ValueError:
        read_ok = False
    assert valid_source(source) is read_ok, source


def test_write_refuses_upper_case_and_off_length_hex():
    assert not valid_source(f"a.md:1@{SHA.upper()}")
    assert not valid_source("a.md:1@abcdef")
    assert not valid_source("a.md:1@" + "a" * 65)
    assert valid_source(f"a.md:1@{SHA}")
    assert valid_source("a.md:1@untracked")
