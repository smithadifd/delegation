"""Case and Unicode spellings of one directory are that directory, for both gated commands.

These need a filesystem that folds case and Unicode normalization (APFS as
macOS formats it), so they run only in the fixed-macOS CI job. Each test first
asserts that the filesystem under pytest's temp dir does fold both.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import unicodedata

import pytest

import receipt_rig
from receipt_rig import Boundary


@pytest.fixture
def rig(tmp_path):
    tmp = Path(os.path.realpath(tmp_path))
    probe = tmp / "fold-probe"
    probe.mkdir()
    (probe / "a").mkdir()
    (probe / unicodedata.normalize("NFC", "é")).mkdir()
    assert os.path.samefile(probe / "a", probe / "A"), "needs a case-insensitive filesystem"
    assert os.path.samefile(
        probe / unicodedata.normalize("NFC", "é"), probe / unicodedata.normalize("NFD", "é")
    ), "needs a normalization-insensitive filesystem"
    return Boundary(tmp)


def upper(path: Path) -> Path:
    return Path(str(path).upper())


def test_case_variant_registry_root_is_refused(rig):
    rig.claude(rig.store)
    rig.sol(rig.store)
    root = upper(rig.wave / "rv")
    (rig.row / "lane-roots.tsv").write_text(
        f"path\trepo\tbranch\tcreated_at\n{root}\t{rig.repo}\troll-x/rv\t2026-10-22T00:00:00Z\n"
    )
    rig.refused_by_apply(rig.store, "receipt_store_in_lane_root", f"(under lane root {root})")


def test_nfd_variant_settings_root_is_refused(rig):
    cafe = rig.tmp / unicodedata.normalize("NFC", "café")
    store = rig.forge(cafe / "receipts")
    nfd = str(rig.tmp / unicodedata.normalize("NFD", "café"))
    assert nfd != str(cafe)
    (cafe / "pr-7-claude-empirical-r1.settings.json").write_text(
        json.dumps({"sandbox": {"filesystem": {"allowWrite": [nfd]}}})
    )
    rig.refused_by_apply(store, "receipt_store_lane_writable", "lets a lane write")


def test_case_variant_temp_root_is_refused(rig):
    """Only the data file names the root, in upper case; the reader's own temp dirs are elsewhere."""
    lane_tmp = rig.tmp / receipt_rig.LANE_TMP
    receipt_rig.write_temp_roots(rig.scripts, [upper(lane_tmp)])
    store = rig.forge(lane_tmp / "x" / "receipts")
    environ = rig.environ(TMPDIR=receipt_rig.mkdir_private(rig.tmp / "other-tmp"))
    rig.refused_by_apply(store, "receipt_store_in_temp_root", f"(under temp root {upper(lane_tmp)})", environ)


def test_case_variant_tmpdir_is_refused(rig):
    seat = receipt_rig.mkdir_private(rig.tmp / "seat")
    store = rig.forge(seat / "x" / "receipts")
    environ = rig.environ(TMPDIR=upper(seat), TEMP=rig.tmp / receipt_rig.LANE_TMP)
    rig.refused_by_apply(store, "receipt_store_in_temp_root", f"(under temp root {upper(seat)})", environ)
