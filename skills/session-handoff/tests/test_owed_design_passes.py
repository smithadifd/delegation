"""The owed-design-pass report (owed_design_passes.py).

It runs as a subprocess from a scratch copy of the files it loads, laid out as
in the toolkit, because the receipt store check it calls refuses a store under
a temp root and pytest's tmp_path is under one: the copy's temp-roots file names
only <tmp>/lane-tmp, and TMPDIR is that directory (as
skills/orchestrate/tests/test_design_tier.py does for the gate). The production
files are never changed.
"""

from __future__ import annotations

import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS / "tests"))
import receipt_rig  # noqa: E402

# The runner's own index writer, so the fixture store has the index line shape
# scripts/review writes.
INDEX_RECEIPT = runpy.run_path(str(SCRIPTS / "review"))["index_receipt"]
# The lane-folders list, by the name the receipt reader gives it.
LANE_FOLDERS = "scripts/" + runpy.run_path(str(SCRIPTS / "review_receipts.py"))["LANE_FOLDERS_FILE"]

TREE_FILES = (
    "skills/session-handoff/owed_design_passes.py",
    "skills/session-handoff/close_evidence_contract.py",
    "skills/_lib/overrides.py",
    "skills/orchestrate/design_tier.py",
    "skills/orchestrate/design_block.py",
    "skills/orchestrate/row_paths.py",
    "skills/_lib/sot_rows.py",
    "skills/_lib/contract_grammar.py",
    "scripts/review_receipts.py",
    "guard-paths.json",
    "scripts/hardening_debt.py",
    "scripts/row_base.py",
    "scripts/receipt-sandbox-roots.txt",
    LANE_FOLDERS,
)
OWED = "sol-design-pass-owed"
DIGEST = "d" * 64
CLAUDE_DIR = "diff-claude-empirical-r1"


def substitution(row: str = "R1", event: int = 1) -> str:
    return f"grant:design-exception:{row}:{DIGEST[:12]}@{event}"


class Rig:
    def __init__(self, tmp: Path):
        self.tmp = Path(os.path.realpath(tmp))
        self.tree = self.tmp / "toolkit"
        for name in TREE_FILES:
            if receipt_rig.source_lacks(ROOT / name):
                continue
            (self.tree / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, self.tree / name)
        assert (self.tree / LANE_FOLDERS).is_file() or not os.path.lexists(ROOT / LANE_FOLDERS), (
            f"the rig tree lacks {LANE_FOLDERS}, which the source tree has")
        shutil.copytree(ROOT / "guard-paths.d", self.tree / "guard-paths.d")
        self.config = self.tmp / "config" / "harness-core"
        self.config.mkdir(parents=True)
        shutil.copy2(ROOT / "scripts/lanes/tests/fixtures/close-config/close-evidence.json", self.config / "close-evidence.json")
        lane_tmp = receipt_rig.mkdir_private(self.tmp / receipt_rig.LANE_TMP)
        receipt_rig.write_temp_roots(self.tree / "scripts", [lane_tmp])
        self.scratch = self.tmp / "scr"
        self.scratch.mkdir()

    def store(self, row: str = "R1") -> Path:
        path = self.scratch / "design" / row / "review" / "receipts"
        return path if path.is_dir() else receipt_rig.Boundary.new_store(path)

    def receipt(self, directory: str, row: str = "R1", index: bool = True, store_row: str = "R1", **change) -> Path:
        store = self.store(store_row)
        lane = directory.split("-", 1)[1].rsplit("-r", 1)[0]
        document = {
            "lane": lane, "served_model": "fixture", "pr": None, "pr_repo": None,
            "reviewed_head": "a" * 40, "round": int(directory.rsplit("-r", 1)[1]),
            "verdict": "approved", "open_bugs": 0, "tier": "guard",
            "changed_files_sha256": "0" * 64, "design_row": row, "design_scope_sha256": DIGEST,
        }
        for key, value in change.items():
            if value is None:
                document.pop(key, None)
            else:
                document[key] = value
        body = json.dumps(document, indent=2) + "\n"
        path = store / directory / "review-run.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        if index:
            INDEX_RECEIPT(
                store / "review-run.index", body, f"{directory}/review-run.json",
                reviewed_head=document["reviewed_head"], lane=document["lane"],
                round_number=document["round"], pr_number="-", patch_sha256=None,
            )
        return path

    def record(self, row: str = "R1", owed: str | None = None, rel: str | None = None, raw: str | None = None) -> Path:
        rel = rel or f"design/{row}/review/receipts/{CLAUDE_DIR}/review-run.json"
        line = f"{rel}\t{DIGEST}" + (f"\t{OWED}\t{owed}" if owed else "")
        path = self.scratch / "dispatch" / f"{row}.design"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(raw if raw is not None else line + "\n", encoding="utf-8")
        return path

    def owed_record(self, row: str = "R1", event: int = 1) -> Path:
        self.receipt(CLAUDE_DIR, row=row, store_row=row)
        return self.record(row, owed=substitution(row, event))

    def run(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-I", str(self.tree / "skills/session-handoff/owed_design_passes.py"),
             "--scratch", str(self.scratch)],
            capture_output=True, text=True, env=receipt_rig.env(self.tmp, XDG_CONFIG_HOME=self.config.parent),
        )

    def lines(self) -> list[str]:
        done = self.run()
        assert done.returncode == 0, (done.stdout, done.stderr)
        assert done.stderr == ""
        return done.stdout.splitlines()

    def one(self) -> str:
        lines = self.lines()
        assert len(lines) == 1, f"expected exactly one NEEDS-YOU line, got {lines}"
        return lines[0]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def test_an_owed_record_with_no_sol_receipt_prints_its_row_and_grant(rig: Rig) -> None:
    rig.owed_record()
    line = rig.one()
    assert line.startswith(f"NEEDS-YOU: R1: Sol design pass owed (owner substitution {substitution()})")


def test_an_approved_indexed_sol_receipt_for_the_row_prints_nothing(rig: Rig) -> None:
    rig.owed_record()
    rig.receipt("diff-sol-r2")
    assert rig.lines() == []


def test_a_gate_written_owed_record_with_an_accepted_sol_pass_is_settled(rig: Rig) -> None:
    reporter = runpy.run_path(str(rig.tree / "skills/session-handoff/owed_design_passes.py"))
    dt = reporter["load_design_tier"]()
    rig.receipt(CLAUDE_DIR)
    rig.receipt("diff-sol-r2")
    path = rig.scratch / "dispatch" / "R1.design"
    dt.write_record(
        path,
        dt.Record(f"design/R1/review/receipts/{CLAUDE_DIR}/review-run.json",
                  DIGEST, substitution(), 2),
        "R1",
    )
    assert rig.lines() == []


def test_a_row_keyed_sol_receipt_for_the_row_clears_the_owed_line(rig: Rig) -> None:
    """REVIEW-DIFF-RECEIPT-ROWKEY1 bar 4 (A6): `review run --diff --row R1` files the
    Sol pass in diff-R1-sol-r<N>; it clears the owed line, and another row's later
    round in the same store does not supersede it. Mutation: SOL_RECEIPT_RE
    accepts only the legacy diff-sol-r<N>."""
    rig.owed_record()
    rig.receipt("diff-R1-sol-r1", lane="sol")
    rig.receipt("diff-R2-sol-r2", row="R2", lane="sol", verdict="changes_requested", open_bugs=1)
    assert rig.lines() == []


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda r: r.receipt("diff-sol-r2", row="R9"), id="receipt-for-another-row"),
        pytest.param(lambda r: r.receipt("diff-sol-r2", verdict="changes_requested"), id="unapproved-verdict"),
        pytest.param(lambda r: r.receipt("diff-sol-r2", open_bugs=1), id="open-bug"),
        pytest.param(lambda r: r.receipt("diff-sol-r2", failure="crashed"), id="failure-key"),
        pytest.param(lambda r: r.receipt("diff-codex-r2"), id="other-lane-directory"),
        pytest.param(lambda r: r.receipt("diff-sol-r2", lane="claude-empirical"), id="claude-lane-receipt"),
        pytest.param(lambda r: r.receipt("diff-sol-r2", pr=5, pr_repo="o/r"), id="pull-request-receipt"),
        pytest.param(lambda r: r.receipt("diff-sol-r2", tier="standard"), id="non-guard-receipt"),
        pytest.param(lambda r: r.receipt("diff-sol-r2", design_scope_sha256="e" * 64), id="older-scope-sol-receipt"),
    ],
)
def test_a_sol_receipt_that_does_not_clear_the_row_still_prints_the_line(rig: Rig, make) -> None:
    rig.owed_record()
    make(rig)
    line = rig.one()
    assert line.startswith(f"NEEDS-YOU: R1: Sol design pass owed (owner substitution {substitution()})")


def test_a_sol_approval_superseded_by_a_later_round_still_prints_the_line(rig: Rig) -> None:
    rig.owed_record()
    rig.receipt("diff-sol-r2")
    rig.receipt("diff-sol-r3", verdict="changes_requested", open_bugs=1)
    line = rig.one()
    assert line.startswith(f"NEEDS-YOU: R1: Sol design pass owed (owner substitution {substitution()})")
    assert "design_pass_superseded" in line


def test_a_refused_candidate_is_named_on_the_line(rig: Rig) -> None:
    rig.owed_record()
    rig.receipt("diff-sol-r2", design_scope_sha256="e" * 64)
    assert "design_pass_stale" in rig.one()


def test_the_latest_approved_sol_round_clears_the_line_after_an_earlier_refusal(rig: Rig) -> None:
    rig.owed_record()
    rig.receipt("diff-sol-r2", verdict="changes_requested", open_bugs=1)
    rig.receipt("diff-sol-r3")
    assert rig.lines() == []


def test_an_unindexed_sol_receipt_still_prints_a_line_naming_the_row(rig: Rig) -> None:
    rig.owed_record()
    rig.receipt("diff-sol-r2", index=False)
    line = rig.one()
    assert line.startswith("NEEDS-YOU: R1: ")
    assert "receipt_not_indexed" in line


def test_a_sol_receipt_edited_after_indexing_still_prints_a_line_naming_the_row(rig: Rig) -> None:
    rig.owed_record()
    path = rig.receipt("diff-sol-r2")
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    line = rig.one()
    assert line.startswith("NEEDS-YOU: R1: ")
    assert "receipt_not_indexed" in line


def test_a_record_without_the_owed_marker_prints_nothing(rig: Rig) -> None:
    rig.receipt("diff-sol-r1")
    rig.record()
    assert rig.lines() == []


def test_each_owed_row_prints_its_own_line_and_a_cleared_one_does_not(rig: Rig) -> None:
    rig.owed_record("R1", 1)
    rig.owed_record("R2", 2)
    rig.receipt("diff-sol-r1", row="R2", store_row="R2")
    assert [line.split(":")[1].strip() for line in rig.lines()] == ["R1"]


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param("not a record\n", id="no-tab"),
        pytest.param("", id="empty"),
        pytest.param(f"design/R1/review/receipts/{CLAUDE_DIR}/review-run.json\t{DIGEST}", id="no-newline"),
    ],
)
def test_an_unreadable_record_prints_its_row_and_reason(rig: Rig, raw: str) -> None:
    rig.record(raw=raw)
    line = rig.one()
    assert line.startswith("NEEDS-YOU: R1: design pass record or store unreadable")
    assert "design_record_malformed" in line


def test_a_symlinked_record_is_not_followed_and_prints_its_reason(rig: Rig) -> None:
    rig.owed_record("R2")
    (rig.scratch / "dispatch" / "R1.design").symlink_to(rig.scratch / "dispatch" / "R2.design")
    rig.receipt("diff-sol-r1", row="R2", store_row="R2")
    line = rig.one()
    assert line.startswith("NEEDS-YOU: R1: design pass record or store unreadable")


def test_a_directory_named_like_a_record_prints_its_reason(rig: Rig) -> None:
    (rig.scratch / "dispatch" / "R1.design").mkdir(parents=True)
    line = rig.one()
    assert line.startswith("NEEDS-YOU: R1: design pass record or store unreadable")


def test_a_store_without_an_index_prints_its_reason(rig: Rig) -> None:
    rig.owed_record()
    (rig.store() / "review-run.index").unlink()
    line = rig.one()
    assert line.startswith("NEEDS-YOU: R1: design pass record or store unreadable")
    assert "receipt_index_missing" in line


def test_a_missing_store_prints_its_reason(rig: Rig) -> None:
    rig.record(owed=substitution())
    line = rig.one()
    assert line.startswith("NEEDS-YOU: R1: design pass record or store unreadable")
    assert "receipt_store_missing" in line


def test_a_record_naming_a_malformed_receipt_path_prints_its_reason(rig: Rig) -> None:
    rig.record(owed=substitution(), rel="review-run.json")
    line = rig.one()
    assert line.startswith("NEEDS-YOU: R1: design pass record or store unreadable")


def test_a_file_that_is_not_named_for_a_row_prints_its_reason(rig: Rig) -> None:
    (rig.scratch / "dispatch").mkdir()
    (rig.scratch / "dispatch" / "bad name.design").write_text("x\n", encoding="utf-8")
    line = rig.one()
    assert line.startswith("NEEDS-YOU: bad name.design: ")


def test_nothing_to_report_prints_nothing_with_or_without_a_dispatch_directory(rig: Rig) -> None:
    assert rig.lines() == []
    (rig.scratch / "dispatch").mkdir()
    (rig.scratch / "dispatch" / "R1.findings").write_text("not a design record\n", encoding="utf-8")
    assert rig.lines() == []


def test_a_scratch_that_is_not_a_directory_is_a_usage_error(rig: Rig, tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-I", str(rig.tree / "skills/session-handoff/owed_design_passes.py"),
         "--scratch", str(tmp_path / "absent")],
        capture_output=True, text=True, env=receipt_rig.env(rig.tmp),
    )
    assert done.returncode == 2
    assert done.stdout == ""


def test_a_harden_only_sol_receipt_keeps_the_owed_line(rig: Rig) -> None:
    # No row-lines file here, so a changes_requested pass with a harden is not accepted.
    rig.owed_record()
    finding = {
        "cell": "harden", "reach": "lane", "breaks": "docs", "evidence": "read",
        "file": "designs/x/DESIGN.md", "line": 144, "description": "x",
    }
    rig.receipt(
        "diff-sol-r2", verdict="changes_requested", severity_rubric="v2", findings=[finding],
        cells={"block": 0, "harden": 1, "nit": 0}, hardened_carried=[],
    )
    line = rig.one()
    assert line.startswith(f"NEEDS-YOU: R1: Sol design pass owed (owner substitution {substitution()})")
    assert "design_pass_harden_unresolved: R1 designs/x/DESIGN.md:144" in line
