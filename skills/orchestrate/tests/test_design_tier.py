"""The design tier (design_tier.py): its grammar, its floor, its scope digest,
the design-pass gate a dispatch runs, and its chart-time lint wiring.

The gate runs as a subprocess from a scratch copy of the files it loads, laid
out as in the toolkit, because the receipt store check it calls refuses a store
under a temp root and pytest's tmp_path is under one: the copy's
receipt-temp-roots.txt names only <tmp>/lane-tmp, and TMPDIR is that directory
(as scripts/tests/receipt_rig.py does for the merge gate). The production files
are never changed.
"""

from __future__ import annotations

import hashlib
import importlib.util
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
import test_review_records as grant_rig  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


DT = _load("design_tier_under_test", ROOT / "skills" / "orchestrate" / "design_tier.py")
DB = _load("design_tier_test_design_block", ROOT / "skills" / "orchestrate" / "design_block.py")
RECEIPTS = _load("design_tier_test_review_receipts", SCRIPTS / "review_receipts.py")
LINT = _load("design_tier_test_pre_seat_lint", ROOT / "skills" / "orchestrate" / "pre_seat_lint.py")
# The runner's own index writer, so the fixture store has the index line shape
# scripts/review writes.
INDEX_RECEIPT = runpy.run_path(str(SCRIPTS / "review"))["index_receipt"]

# The lane-folders list, by the name the receipt reader gives it.
LANE_FOLDERS = f"scripts/{RECEIPTS.LANE_FOLDERS_FILE}"

# The files the gate loads, copied into each rig's tree at the same paths.
TREE_FILES = (
    "skills/orchestrate/design_tier.py",
    "skills/orchestrate/design_block.py",
    "skills/orchestrate/row_paths.py",
    "scripts/review_receipts.py",
    "guard-paths.json",
    "scripts/hardening_debt.py",
    "scripts/row_base.py",
    "scripts/receipt-sandbox-roots.txt",
    LANE_FOLDERS,
)

BLOCK = (
    "DESIGN:\n"
    "- Invariant: a merge never lands without both receipts on the head.\n"
    "- Observable inputs: the two receipt files and the head sha.\n"
    "- Grammar: a 40-hex head sha and one receipt per family.\n"
    "- Fail-closed default: a missing or stale receipt refuses the merge.\n"
)
GROUP = "Collision group: scripts/merge-pr.sh, scripts/tests/test_merge_pr.py\n"


def row_text(tier: str | None = "DESIGN-TIER: 2", group: str = GROUP, extra: str = "") -> str:
    text = "Row R1: pin the head in the merge gate.\n" + group + "\n" + BLOCK
    if tier is not None:
        text += tier + "\n"
    return text + extra


def pass_line(row: str = "R1", directory: str = "diff-sol-r1") -> str:
    return f"DESIGN-PASS: design/{row}/review/receipts/{directory}/review-run.json\n"


def assess(text: str = "", **kwargs):
    return DT.assess("R1", text, **kwargs)


def refusal(text: str = "", **kwargs) -> str:
    with pytest.raises(DT.Refused) as raised:
        assess(text, **kwargs)
    return str(raised.value)


# --- the tier line ------------------------------------------------------------


@pytest.mark.parametrize(
    "line, tier, signals",
    [
        ("DESIGN-TIER: 2", 2, ()),
        ("**DESIGN-TIER:** 2", 2, ()),
        ("**DESIGN-TIER**: 3", 3, ()),
        ("- DESIGN-TIER: 3 (stacked)", 3, ("stacked",)),
        ("DESIGN-TIER: 2 (merge-path, parser)", 2, ("merge-path", "parser")),
        ("DESIGN-TIER: 2(cached-proof,irreversible)", 2, ("cached-proof", "irreversible")),
    ],
)
def test_tier_line_forms_parse(line: str, tier: int, signals: tuple) -> None:
    result = assess("A docs row.\n" + line + "\n")
    assert (result.declared, result.declared_signals) == (tier, signals)


@pytest.mark.parametrize(
    "lines, reason",
    [
        (["DESIGN-TIER: two"], "not `DESIGN-TIER:"),
        (["design-tier: 2"], "not `DESIGN-TIER:"),
        (["Design-Tier: 2"], "not `DESIGN-TIER:"),
        (["DESIGN-TIER: 4"], "not `DESIGN-TIER:"),
        (["DESIGN-TIER: 2 (hot-file)"], "hot-file is live GitHub state"),
        (["DESIGN-TIER: 2 (merge-path, merge-path)"], "named twice"),
        (["DESIGN-TIER: 2 (fast)"], "is not one of"),
        (["DESIGN-TIER: 2 ()"], "empty signal"),
        (["DESIGN-TIER: 2 (stacked) later"], "not `DESIGN-TIER:"),
        (["DESIGN-TIER: 2", "DESIGN-TIER: 2"], "more than one DESIGN-TIER: line"),
    ],
)
def test_tier_line_near_misses_refuse_malformed(lines: list[str], reason: str) -> None:
    """C2: each near miss refuses by name, never reads as prose."""
    got = refusal("A docs row.\n" + "\n".join(lines) + "\n")
    assert got.startswith("design_tier_malformed: R1 ("), got
    assert reason in got, got


def test_tier_line_between_block_parts_leaves_the_block_incomplete() -> None:
    """C2, last case: the tier line ends the DESIGN: block, so parts after it
    are outside; design_block.py names the first missing part."""
    lines = BLOCK.splitlines()
    text = GROUP + "\n" + "\n".join(lines[:3] + ["DESIGN-TIER: 2"] + lines[3:]) + "\n"
    assert DB.design_refusal("R1", text) == "design_block_incomplete: grammar (absent)"
    # The tier line after the last part keeps the block whole.
    assert DB.design_refusal("R1", row_text()) is None


# --- the floor ------------------------------------------------------------------


def test_floor_zero_row_without_a_tier_line_passes_and_prints_its_line() -> None:
    """C18: a docs row with no signal and no tier line is unaffected."""
    result = assess("Docs tidy in docs/notes.md.\n")
    assert (result.declared, result.floor, result.signals) == (None, 0, [])
    assert result.line() == "design tier R1: declared none, floor 0, signals none"


def test_trigger_row_without_a_signal_needs_a_tier_line() -> None:
    """C1/C17: a #1258 trigger row (a checker file) with no tier line refuses."""
    text = "Collision group: skills/chart-wave/chart_brief_lint.py\n\n" + BLOCK
    got = refusal(text)
    assert got.startswith("design_tier_missing: R1 (floor 1: trigger=skills/chart-wave/chart_brief_lint.py"), got
    assert assess(text + "DESIGN-TIER: 1\n").floor == 1


def test_design_trigger_data_row_requires_guard_class_and_design_floor_one() -> None:
    path = "skills/orchestrate/design-triggers.d/example-only.json"
    assert RECEIPTS.diff_tier([path]) == ("guard", [path])
    text = f"Collision group: {path}\n\n" + BLOCK
    assert DB.design_refusal("R1", f"Collision group: {path}\n") == "design_block_missing: R1"
    got = refusal(text)
    assert got.startswith(f"design_tier_missing: R1 (floor 1: trigger={path}"), got
    assert assess(text + "DESIGN-TIER: 1\n").floor == 1


def test_merge_path_row_declared_below_its_floor_refuses_with_the_evidence() -> None:
    """C3."""
    got = refusal(row_text("DESIGN-TIER: 1"))
    assert got == (
        "design_tier_below_floor: R1 (declared 1, floor 2: "
        "merge-path=scripts/merge-pr.sh→scripts/merge-pr.sh)"
    )


def test_decisions_reader_row_declared_below_its_floor_refuses_as_merge_path() -> None:
    """The merge gate's decisions reader is merge-path code, as merge-pr.sh is."""
    group = "Collision group: scripts/merge_pr_decisions.py\n"
    got = refusal(row_text("DESIGN-TIER: 1", group=group))
    assert got == (
        "design_tier_below_floor: R1 (declared 1, floor 2: "
        "merge-path=scripts/merge_pr_decisions.py→scripts/merge_pr_decisions.py)"
    )


def test_lane_folder_authority_requires_merge_path_design() -> None:
    """The path comes from the adapter registry; the reader and the tree must agree with it."""
    registry = _load("design_tier_test_adapter_registry", SCRIPTS / "adapter_registry.py")
    declaration = _load("design_tier_test_ticket_source", SCRIPTS / "ticket_source.py").DECLARATION
    path = registry.load_registry(declaration).required("receipt-lane-folders")
    assert path == LANE_FOLDERS, f"the registry names {path}, the receipt reader {LANE_FOLDERS}"
    assert (ROOT / path).is_file(), f"the tree has no file {path}"
    got = refusal(row_text("DESIGN-TIER: 1", group=f"Collision group: {path}\n"))
    assert got == (
        "design_tier_below_floor: R1 (declared 1, floor 2: "
        f"merge-path={path}→{path})"
    ), got


def test_a_row_editing_only_the_guard_table_is_merge_path() -> None:
    """guard-paths.json is the review-tier table, so a row that edits only it
    computes the merge-path signal."""
    assert "guard-paths.json" in DT.MERGE_PATH_PATTERNS
    got = refusal(row_text("DESIGN-TIER: 1", group="Collision group: guard-paths.json\n"))
    assert got == (
        "design_tier_below_floor: R1 (declared 1, floor 2: "
        "merge-path=guard-paths.json→guard-paths.json)"
    ), got


def test_a_row_editing_only_a_guard_table_part_file_is_merge_path() -> None:
    path = "guard-paths.d/example-only.json"
    got = refusal(row_text("DESIGN-TIER: 1", group=f"Collision group: {path}\n"))
    assert got == (
        "design_tier_below_floor: R1 (declared 1, floor 2: "
        f"merge-path={path}→guard-paths.d/**)"
    ), got


def test_merge_path_row_without_a_tier_line_refuses_missing() -> None:
    got = refusal(row_text(None))
    assert got.startswith("design_tier_missing: R1 (floor 2: merge-path=scripts/merge-pr.sh"), got


def test_signals_at_dispatch_come_from_the_collision_group_only() -> None:
    """C4: a do-not-touch line names a trigger (floor 1) but no signal."""
    text = (
        "Do NOT touch: scripts/review, scripts/merge-pr.sh\n"
        "Collision group: scripts/wait-pr\n\n" + BLOCK + "DESIGN-TIER: 1\n"
    )
    result = assess(text)
    assert (result.declared, result.floor, result.signals) == (1, 1, [])


def test_parser_file_in_the_group_computes_the_parser_signal() -> None:
    text = row_text("DESIGN-TIER: 2", group="Collision group: skills/orchestrate/packet_writer.py\n")
    assert assess(text).signals == ["parser"]


def test_a_declared_signal_raises_the_floor() -> None:
    text = "Collision group: skills/chart-wave/chart_brief_lint.py\n\n" + BLOCK
    got = refusal(text + "DESIGN-TIER: 1 (stacked)\n")
    assert got == "design_tier_below_floor: R1 (declared 1, floor 2: stacked=declared)"


def test_declared_tier_may_exceed_the_floor() -> None:
    result = assess(row_text("DESIGN-TIER: 3"))
    assert (result.declared, result.floor) == (3, 2)
    assert result.line().endswith("; tier 3: design seat")


def test_sot_cell_tier_and_row_lines_tier_must_agree() -> None:
    """C19."""
    cells = ["R1", "Item", "agent", "S", "src", "light.<br>DESIGN-TIER: 2<br> TAG: BAU - why"]
    got = refusal(row_text("DESIGN-TIER: 3"), table_rows=[cells])
    assert got.startswith("design_tier_conflict: R1 ("), got
    assert assess(row_text("DESIGN-TIER: 2"), table_rows=[cells]).declared == 2


def test_a_pass_line_in_a_sot_cell_is_misplaced() -> None:
    cells = ["R1", "Item", "agent", "S", "src", "light.<br>" + pass_line().strip() + "<br> TAG: BAU - why"]
    assert refusal(table_rows=[cells]).startswith("design_pass_misplaced: R1 ("), cells


def test_merge_path_records_are_guard_patterns() -> None:
    """MERGE_PATH_PATTERNS can only narrow the guard set, never drift past it."""
    for pattern in DT.MERGE_PATH_PATTERNS:
        assert any(
            RECEIPTS.pattern_match(guard.casefold(), pattern.casefold())
            for guard in RECEIPTS.GUARD_PATTERNS
        ), pattern


def test_a_pass_line_for_a_guard_named_row_is_no_path_refusal() -> None:
    """Q4: a scratch-relative pass path with a trigger segment parses; the row is a
    trigger row and needs its block, and nothing refuses the path itself."""
    text = row_text(extra=pass_line(row="GUARD-ROW"))
    assert DB.design_refusal("GUARD-ROW", text) is None
    assert DT.assess("GUARD-ROW", text).declared == 2


# --- the scope digest ------------------------------------------------------------


def test_scope_digest_excludes_the_pass_and_substitution_lines() -> None:
    """C13."""
    base = DT.scope_digest(row_text())
    with_pass = row_text(extra=pass_line())
    substitution = "Design pass substitution: owner 2026-11-03; scope: R1, quota; design 0123456789ab\n"
    assert DT.scope_digest(with_pass) == base
    assert DT.scope_digest(with_pass + substitution) == base
    assert DT.scope_digest(row_text() + "Notes: any other prose.\n") == base


@pytest.mark.parametrize(
    "changed",
    [
        row_text(group="Collision group: scripts/merge-pr.sh, scripts/review\n"),
        row_text().replace("both receipts", "one receipt"),
        row_text("DESIGN-TIER: 3"),
    ],
    ids=["collision-group", "design-block", "tier-line"],
)
def test_scope_digest_covers_group_block_and_tier(changed: str) -> None:
    """C7: editing any of the three blocks changes the digest."""
    assert DT.scope_digest(changed) != DT.scope_digest(row_text())


def test_scope_digest_is_the_sha256_of_the_normalised_lines() -> None:
    lines = DT.scope_lines(row_text())
    assert lines[0] == GROUP.strip()
    assert lines[1] == "DESIGN:"
    assert lines[-1] == "DESIGN-TIER: 2"
    assert DT.scope_digest(row_text()) == hashlib.sha256("\n".join(lines).encode()).hexdigest()


# --- the gate ------------------------------------------------------------------

# The tree copy's review_receipts.py, replaced by a wrapper around the copy
# (kept beside it as review_receipts_real.py): imported, it is the real reader;
# run as `store`, it runs the real store check and, once that passed, writes
# BODY at RECEIPT. The bytes then change between the store check and the gate's
# own read of the receipt, the window the index-pair check (check 3) closes.
RACE_WRAPPER = '''\
import importlib.util
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "review_receipts_real", Path(__file__).with_name("review_receipts_real.py"))
_real = importlib.util.module_from_spec(_spec)
sys.modules["review_receipts_real"] = _real
_spec.loader.exec_module(_real)
if __name__ == "__main__":
    code = _real.main(sys.argv[1:])
    if code == 0 and sys.argv[1:2] == ["store"]:
        Path(RECEIPT).parent.mkdir(parents=True, exist_ok=True)
        Path(RECEIPT).write_text(BODY, encoding="utf-8")
    raise SystemExit(code)
globals().update({key: value for key, value in vars(_real).items() if not key.startswith("__")})
'''


class Rig:
    """A scratch toolkit tree and a dispatch scratch holding one design store."""

    def __init__(self, tmp: Path, source: Path = ROOT):
        self.tmp = Path(os.path.realpath(tmp))
        self.tree = self.tmp / "toolkit"
        for name in TREE_FILES:
            if receipt_rig.source_lacks(source / name):
                continue
            (self.tree / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, self.tree / name)
        assert (self.tree / LANE_FOLDERS).is_file() or not os.path.lexists(source / LANE_FOLDERS), (
            f"the rig tree lacks {LANE_FOLDERS}, which the source tree has")
        shutil.copytree(source / "guard-paths.d", self.tree / "guard-paths.d")
        self.lane_tmp = receipt_rig.mkdir_private(self.tmp / receipt_rig.LANE_TMP)
        receipt_rig.write_temp_roots(self.tree / "scripts", [self.lane_tmp])
        self.scratch = self.tmp / "scr"
        self.scratch.mkdir()
        self.rows = self.tmp / "rows.txt"
        self.wt = self.tmp / "wt" / "R1"
        self.roots = [str(self.wt), str(self.tmp / "clone" / ".git"), str(self.scratch / "handback" / "R1-r1")]
        self.grants = grant_rig.Fixture(self.tmp / "grants", items=[grant_rig.ITEM])
        grant_rig.install_grant_client(self.tree, self.grants)

    def grant(self, text: str, chosen="granted", row="R1") -> str:
        grant_id = DT._grant_records().design_exception_grant_id(row, DT.scope_digest(text))
        event = grant_rig.pick_grant(self.grants, grant_id, chosen)
        return f"{grant_id}@{event}"

    def store(self, row: str = "R1") -> Path:
        path = self.scratch / "design" / row / "review" / "receipts"
        if path.is_dir():
            return path
        return receipt_rig.Boundary.new_store(path)

    def receipt(self, text: str, directory: str = "diff-sol-r1", row: str = "R1", index: bool = True,
                files=("designs/R1/design.md",), **change) -> Path:
        store = self.store(row)
        lane = directory.split("-", 1)[1].rsplit("-r", 1)[0]
        document = {
            "lane": lane,
            "served_model": "fixture",
            "pr": None,
            "pr_repo": None,
            "reviewed_head": "a" * 40,
            "round": int(directory.rsplit("-r", 1)[1]),
            "verdict": "approved",
            "open_bugs": 0,
            "tier": "guard",
            "changed_files_sha256": RECEIPTS.files_digest(list(files)),
            "design_row": row,
            "design_scope_sha256": DT.scope_digest(text),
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

    def record(self, row: str = "R1") -> Path:
        return self.scratch / "dispatch" / f"{row}.design"

    def write_after_store_check(self, receipt: Path, body: str) -> None:
        """The tree copy's store check writes `body` at `receipt` once it passed."""
        scripts = self.tree / "scripts"
        (scripts / "review_receipts.py").rename(scripts / "review_receipts_real.py")
        wrapper = RACE_WRAPPER.replace("RECEIPT", repr(str(receipt))).replace("BODY", repr(body))
        (scripts / "review_receipts.py").write_text(wrapper, encoding="utf-8")

    def gate(self, text: str, *extra: str, row: str = "R1", round_n: str = "1",
             env_update: dict | None = None) -> subprocess.CompletedProcess:
        self.rows.write_text(text, encoding="utf-8")
        args = [sys.executable, "-I", str(self.tree / "skills" / "orchestrate" / "design_tier.py"), "gate",
                "--row", row, "--row-lines", str(self.rows), "--scratch", str(self.scratch),
                "--round", round_n]
        for root in self.roots:
            args += ["--root", root]
        return subprocess.run([*args, *extra], capture_output=True, text=True,
                              env={**receipt_rig.env(self.tmp), "LEDGER_DB": self.grants.db,
                                   **(env_update or {})})

    def refused(self, text: str, name: str | tuple[str, ...], *extra: str, round_n: str = "1") -> str:
        """Run the gate; it refuses with one stderr line naming `name` (or one
        of the names) and leaves the round record as it was."""
        names = (name,) if isinstance(name, str) else name
        before = self.record().exists()
        done = self.gate(text, *extra, round_n=round_n)
        assert done.returncode == 2, (done.stdout, done.stderr)
        lines = done.stderr.strip().splitlines()
        assert len(lines) == 1, lines
        assert lines[0].split(": ", 1)[0] in names, lines[0]
        assert self.record().exists() == before
        return lines[0]

    def adopt(self, text: str, row: str = "R1", env_update: dict | None = None) -> subprocess.CompletedProcess:
        self.rows.write_text(text, encoding="utf-8")
        args = [sys.executable, "-I", str(self.tree / "skills" / "orchestrate" / "design_tier.py"), "adopt",
                "--row", row, "--row-lines", str(self.rows), "--scratch", str(self.scratch)]
        for root in self.roots:
            args += ["--root", root]
        return subprocess.run(args, capture_output=True, text=True,
                              env={**receipt_rig.env(self.tmp), "LEDGER_DB": self.grants.db,
                                   **(env_update or {})})

    def adopt_refused(self, text: str, name: str, env_update: dict | None = None) -> str:
        """Run adopt; it refuses with one stderr line naming `name` and leaves
        the round record's bytes as they were (or still absent)."""
        record = self.record()
        before = record.read_bytes() if os.path.lexists(record) and not record.is_symlink() else None
        existed = os.path.lexists(record)
        done = self.adopt(text, env_update=env_update)
        assert done.returncode == 2, (done.stdout, done.stderr)
        lines = done.stderr.strip().splitlines()
        assert len(lines) == 1, lines
        assert lines[0].split(": ", 1)[0] == name, lines[0]
        assert os.path.lexists(record) == existed
        if before is not None:
            assert record.read_bytes() == before
        return lines[0]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def test_gate_passes_an_approved_bound_sol_receipt_and_records_the_round(rig: Rig) -> None:
    text = row_text(extra=pass_line())
    rig.receipt(text)
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    assert done.stdout == ""
    assert done.stderr.splitlines() == [
        "design tier R1: declared 2, floor 2, signals merge-path",
        "design pass R1: design/R1/review/receipts/diff-sol-r1/review-run.json (lane sol, round 1)",
    ]
    assert rig.record().read_text() == (
        f"design/R1/review/receipts/diff-sol-r1/review-run.json\t{DT.scope_digest(text)}\ttier\t2\n"
    )


def test_gate_reports_the_identity_of_the_record_it_created(rig: Rig) -> None:
    """DISPATCH-ROUND-RECORD-RACE1: with --report-record the gate names the
    record it created by the device and inode of the file it wrote, on stdout;
    its stderr report is unchanged."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    done = rig.gate(text, "--report-record")
    assert done.returncode == 0, done.stderr
    st = os.lstat(rig.record())
    assert done.stdout == f"design record R1: created {st.st_dev}:{st.st_ino}\n"
    assert done.stderr.splitlines() == [
        "design tier R1: declared 2, floor 2, signals merge-path",
        "design pass R1: design/R1/review/receipts/diff-sol-r1/review-run.json (lane sol, round 1)",
    ]


@pytest.mark.parametrize("round_n", ["1", "2"])
def test_gate_reports_no_record_it_only_read(rig: Rig, round_n: str) -> None:
    """A record already at the path (another dispatch's, or this row's round 1)
    is read, never reported as created."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    assert rig.gate(text).returncode == 0
    before = os.lstat(rig.record())
    done = rig.gate(text, "--report-record", round_n=round_n)
    assert done.returncode == 0, done.stderr
    assert done.stdout == ""
    after = os.lstat(rig.record())
    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)


def test_gate_reports_the_exception_record_it_created(rig: Rig) -> None:
    request_changes(rig)
    text = row_text(extra=exception_line(row_text()))
    done = rig.gate(text, "--report-record")
    assert done.returncode == 0, done.stderr
    st = os.lstat(rig.record())
    assert done.stdout == f"design record R1: created {st.st_dev}:{st.st_ino}\n"


def test_gate_refusal_reports_nothing(rig: Rig) -> None:
    text = row_text(extra=pass_line())
    rig.receipt(text, verdict="changes_requested", open_bugs=1)
    rig.refused(text, ("design_pass_not_approved", "design_pass_store_refused", "design_pass_not_indexed"),
                "--report-record")
    done = rig.gate(text, "--report-record")
    assert done.stdout == ""


def test_gate_passes_a_floor_zero_row_and_writes_nothing(rig: Rig) -> None:
    done = rig.gate("Docs tidy in docs/notes.md.\n")
    assert done.returncode == 0, done.stderr
    assert done.stderr.splitlines() == ["design tier R1: declared none, floor 0, signals none"]
    assert not (rig.scratch / "dispatch").exists()


def test_gate_refuses_a_tier_two_row_without_a_pass_line(rig: Rig) -> None:
    """C5."""
    rig.refused(row_text(), "design_pass_missing")


@pytest.mark.parametrize("tier", [2, 3])
def test_gate_without_a_pass_or_exception_refuses_missing_without_ledger(rig: Rig, tier: int) -> None:
    done = rig.gate(row_text(f"DESIGN-TIER: {tier}"), env_update={"LEDGER_DB": ""})
    assert done.returncode == 2, done.stdout + done.stderr
    assert done.stderr == "design_pass_missing: R1 (a tier 2 or 3 row needs a DESIGN-PASS: line)\n"
    assert not rig.record().exists()


@pytest.mark.parametrize("line", [
    "Design exception receipts: design/R1/review/receipts/diff-sol-r1/review-run.json\n",
    "Design pass exception: owner assertion; receipts design/R1/review/receipts/diff-sol-r1/review-run.json\n",
])
def test_gate_with_an_exception_line_requires_ledger(rig: Rig, line: str) -> None:
    done = rig.gate(row_text(extra=line), env_update={"LEDGER_DB": ""})
    assert done.returncode == 2, done.stdout + done.stderr
    assert done.stderr.startswith("records_unavailable:"), done.stderr
    assert not rig.record().exists()


@pytest.mark.parametrize(
    "line",
    [
        "DESIGN-PASS: /abs/design/R1/review/receipts/diff-sol-r1/review-run.json",
        "DESIGN-PASS: design/../R1/receipts/diff-sol-r1/review-run.json",
        "DESIGN-PASS: design/<ROW>/receipts/diff-sol-r1/review-run.json",
        "DESIGN-PASS: design/R1/receipts/pr-7-sol-r1/review-run.json",
        "DESIGN-PASS: design/R1/receipts/diff-sol-r1/review-run.receipts",
        "DESIGN-PASS: diff-sol-r1/review-run.json",
        "DESIGN-PASS: `design/R1/receipts/diff-sol-r1/review-run.json`",
        "design-pass: design/R1/receipts/diff-sol-r1/review-run.json",
        pass_line().strip() + "\n" + pass_line().strip(),
    ],
)
def test_gate_refuses_a_malformed_pass_line(rig: Rig, line: str) -> None:
    # The row text's own path grammar (row_paths.py) refuses a dot segment
    # before the pass line is read; every other shape is the pass grammar's.
    name = "design_path_unparsed" if "/../" in line else "design_pass_malformed"
    rig.refused(row_text(extra=line + "\n"), name)


# REVIEW-DIFF-RECEIPT-ROWKEY1: `review run --diff --row ROW` files its pass in
# diff-<ROW>-<lane>-r<N>; the legacy diff-<lane>-r<N> still resolves.


def test_rowkey_bar4_a_legacy_record_line_passes_later_rounds_unchanged(rig: Rig) -> None:
    """Bar 4: a round record of the live shape naming a legacy pass passes rounds 2
    and 3 and stays byte-identical. Mutation: the receipt-dir grammar drops its
    legacy alternative (the pass line refuses design_pass_malformed)."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    line = f"design/R1/review/receipts/diff-sol-r1/review-run.json\t{DT.scope_digest(text)}\ttier\t2\n"
    rig.record().parent.mkdir(parents=True, exist_ok=True)
    rig.record().write_text(line)
    for round_n in ("2", "3"):
        done = rig.gate(text, round_n=round_n)
        assert done.returncode == 0, done.stderr
        assert done.stderr.splitlines()[-1] == (
            "design pass R1: design/R1/review/receipts/diff-sol-r1/review-run.json (lane sol, round 1)"
        )
        assert rig.record().read_text() == line


def test_rowkey_a_row_keyed_pass_line_passes_and_records_its_path(rig: Rig) -> None:
    text = row_text(extra=pass_line(directory="diff-R1-sol-r1"))
    rig.receipt(text, directory="diff-R1-sol-r1", lane="sol")
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    assert done.stderr.splitlines()[-1] == (
        "design pass R1: design/R1/review/receipts/diff-R1-sol-r1/review-run.json (lane sol, round 1)"
    )
    assert rig.record().read_text().startswith("design/R1/review/receipts/diff-R1-sol-r1/review-run.json\t")


@pytest.mark.parametrize("directory", ["diff-R1-r1", "diff-R1-mystery-r1", "diff--sol-r1", "diff-.x-sol-r1"])
def test_rowkey_bar4_near_misses_of_the_row_keyed_directory_refuse_malformed(rig: Rig, directory: str) -> None:
    """Bar 4: near misses of diff-<ROW>-<lane>-r<N> refuse by name."""
    rig.refused(row_text(extra=pass_line(directory=directory)), "design_pass_malformed")


def test_rowkey_a4_another_rows_later_round_never_supersedes_a_row_keyed_pass(rig: Rig) -> None:
    """A4: check 4 scans the pass's own row and lane; the same row's later round
    still supersedes it."""
    text = row_text(extra=pass_line(directory="diff-R1-sol-r1"))
    rig.receipt(text, directory="diff-R1-sol-r1", lane="sol")
    rig.receipt(text, directory="diff-R2-sol-r2", lane="sol", design_row="R2",
                verdict="changes_requested", open_bugs=1)
    rig.receipt(text, directory="diff-sol-r2", verdict="changes_requested", open_bugs=1)
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    rig.receipt(text, directory="diff-R1-sol-r2", lane="sol", verdict="changes_requested", open_bugs=1)
    assert "the store holds diff-R1-sol-r2" in rig.refused(text, "design_pass_superseded", round_n="2")


@pytest.mark.parametrize("later", ["diff-R1-sol-r1", "diff-R1-sol-r2"])
def test_rowkey_a_legacy_pass_is_superseded_by_its_rows_row_keyed_pass(rig: Rig, later: str) -> None:
    """A legacy pass line whose receipt names R1 is superseded by any
    diff-R1-<lane>-r<N> in the store, at any round: every row-keyed pass
    postdates every legacy one. Mutation: check 4 scans only diff-<lane>-r for
    a legacy pass line (the round-2 gate passes on a later failed pass)."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    rig.receipt(text, directory=later, lane="sol", verdict="changes_requested", open_bugs=1)
    assert f"the store holds {later}" in rig.refused(text, "design_pass_superseded", round_n="2")


@pytest.mark.parametrize("sibling", ["diff-R1-sol-r1-adjudicated", "diff-R1-sol-r1-reparsed"])
def test_rowkey_a_legacy_pass_is_superseded_by_a_row_keyed_sibling_whose_original_is_absent(
    rig: Rig, sibling: str
) -> None:
    """The successor pattern's suffix alternative: an indexed -adjudicated or
    -reparsed sibling of R1's row-keyed pass supersedes R1's legacy pass even
    when the plain diff-R1-sol-r1 directory is absent. Mutation: the pattern
    drops its suffix alternative (the round-2 gate reads on and refuses
    design_pass_store_refused, the store reader's verdict on the sibling)."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    marker = "adjudicated_from" if sibling.endswith("-adjudicated") else "reparsed_from"
    document = {
        "lane": "sol", "served_model": "fixture", "pr": None, "pr_repo": None,
        "reviewed_head": "a" * 40, "round": 1, "verdict": "changes_requested", "open_bugs": 1,
        "tier": "guard", "design_row": "R1", "design_scope_sha256": DT.scope_digest(text),
        marker: {"receipt": "diff-R1-sol-r1/review-run.json", "sha256": "0" * 64},
    }
    body = json.dumps(document, indent=2) + "\n"
    store = rig.store()
    (store / sibling).mkdir()
    (store / sibling / "review-run.json").write_text(body, encoding="utf-8")
    INDEX_RECEIPT(
        store / "review-run.index", body, f"{sibling}/review-run.json",
        reviewed_head=document["reviewed_head"], lane="sol", round_number=1, pr_number="-", patch_sha256=None,
    )
    assert not (store / "diff-R1-sol-r1").exists()
    assert f"the store holds {sibling}" in rig.refused(text, "design_pass_superseded", round_n="2")


def test_rowkey_another_rows_row_keyed_pass_never_supersedes_a_legacy_pass(rig: Rig) -> None:
    """Control: another row's diff-R2-sol-r1 leaves R1's legacy pass standing."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    rig.receipt(text, directory="diff-R2-sol-r1", lane="sol", design_row="R2",
                verdict="changes_requested", open_bugs=1)
    again = rig.gate(text, round_n="2")
    assert again.returncode == 0, again.stderr
    assert again.stderr.splitlines()[-1] == (
        "design pass R1: design/R1/review/receipts/diff-sol-r1/review-run.json (lane sol, round 1)"
    )


def test_gate_refuses_a_receipt_for_another_row(rig: Rig) -> None:
    """C6."""
    text = row_text(extra=pass_line())
    rig.receipt(text, design_row="R2")
    assert "the receipt is for R2" in rig.refused(text, "design_pass_row_mismatch")


def test_gate_refuses_a_receipt_once_the_collision_group_changes(rig: Rig) -> None:
    """C7."""
    rig.receipt(row_text(extra=pass_line()))
    edited = row_text(group="Collision group: scripts/merge-pr.sh, scripts/review\n", extra=pass_line())
    rig.refused(edited, "design_pass_stale")


def test_gate_refuses_a_receipt_from_an_older_runner(rig: Rig) -> None:
    """C8."""
    text = row_text(extra=pass_line())
    rig.receipt(text, design_row=None, design_scope_sha256=None)
    rig.refused(text, "design_pass_unbound")


def test_gate_refuses_a_receipt_edited_after_indexing(rig: Rig) -> None:
    """C9, the ticket's mutation: the receipt's bytes no longer match the index.
    Edited before the dispatch, the store check names it; edited after the
    store check passed, only the gate's own index-pair check (check 3) can."""
    text = row_text(extra=pass_line())
    path = rig.receipt(text, verdict="changes_requested", open_bugs=1)
    indexed = path.read_text()
    edited = indexed.replace('"changes_requested"', '"approved"').replace('"open_bugs": 1', '"open_bugs": 0')
    path.write_text(edited)
    assert "receipt_not_indexed" in rig.refused(text, "design_pass_store_refused")
    path.write_text(indexed)
    rig.write_after_store_check(path, edited)
    got = rig.refused(text, "design_pass_not_indexed")
    assert "the store index names no receipt with these bytes" in got, got


def test_gate_refuses_an_unindexed_receipt(rig: Rig) -> None:
    """A receipt with no index line: the store check names it when it is
    there first; one that appears after the store check passed is check 3's."""
    text = row_text(extra=pass_line())
    path = rig.receipt(text, index=False)
    assert "receipt_not_indexed" in rig.refused(text, "design_pass_store_refused")
    body = path.read_text()
    path.unlink()
    rig.write_after_store_check(path, body)
    got = rig.refused(text, "design_pass_not_indexed")
    assert "the store index names no receipt with these bytes" in got, got


def test_gate_refuses_a_missing_receipt(rig: Rig) -> None:
    text = row_text(extra=pass_line())
    rig.store()
    rig.refused(text, "design_pass_not_indexed")


@pytest.mark.parametrize("later", ["diff-sol-r2", "diff-sol-r1-adjudicated"])
def test_gate_refuses_a_superseded_round(rig: Rig, later: str) -> None:
    """C10."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    if later.endswith("-adjudicated"):
        directory = rig.store() / later
        directory.mkdir()
        body = (rig.store() / "diff-sol-r1" / "review-run.json").read_text()
        (directory / "review-run.json").write_text(body)
        INDEX_RECEIPT(rig.store() / "review-run.index", body, f"{later}/review-run.json",
                      reviewed_head="a" * 40, lane="sol", round_number=1, pr_number="-",
                      patch_sha256=None)
    else:
        rig.receipt(text, directory=later, verdict="changes_requested", open_bugs=1)
    assert f"the store holds {later}" in rig.refused(text, "design_pass_superseded")


@pytest.mark.parametrize(
    "change, name",
    [
        ({"verdict": "changes_requested"}, "design_pass_not_approved"),
        ({"open_bugs": 1}, "design_pass_not_approved"),
        ({"failure": {"reason": "x"}}, "design_pass_not_approved"),
        ({"lane": "claude-empirical"}, "design_pass_lane"),
        ({"pr": 7}, "design_pass_not_a_diff"),
        ({"pr_repo": "o/r"}, "design_pass_not_a_diff"),
        ({"tier": "docs", "class_claimed": "docs"}, "design_pass_not_guard"),
        ({"tier": "code"}, "design_pass_not_guard"),
        ({"tier": None}, "design_pass_not_guard"),
    ],
)
def test_gate_refuses_a_receipt_that_is_not_an_approved_gpt_diff_pass(rig: Rig, change: dict, name: str) -> None:
    """C11."""
    text = row_text(extra=pass_line())
    rig.receipt(text, **change)
    rig.refused(text, name)


def test_gate_refuses_a_claude_receipt_without_a_substitution(rig: Rig) -> None:
    text = row_text(extra=pass_line(directory="diff-claude-empirical-r1"))
    rig.receipt(text, directory="diff-claude-empirical-r1")
    assert "grant_unknown" in rig.refused(text, "design_exception_not_granted")


def test_gate_refuses_a_store_the_reader_refuses(rig: Rig) -> None:
    """C12: a group-writable store, and a store with no index."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    os.chmod(rig.store(), 0o775)
    assert "receipt_store_permissions" in rig.refused(text, "design_pass_store_refused")
    os.chmod(rig.store(), 0o755)
    (rig.store() / "review-run.index").unlink()
    assert "receipt_index_missing" in rig.refused(text, "design_pass_store_refused")


def test_gate_refuses_a_symlinked_receipt_directory(rig: Rig) -> None:
    """C12."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    store = rig.store()
    (store / "diff-sol-r1").rename(store / "real-r1")
    (store / "diff-sol-r1").symlink_to(store / "real-r1")
    rig.refused(text, "design_pass_symlink")


def test_tier_three_needs_design_and_ready_in_the_reviewed_diff(rig: Rig) -> None:
    """C16."""
    text = row_text("DESIGN-TIER: 3", extra=pass_line())
    rig.receipt(text)
    rig.refused(text, "design_pass_no_ready")
    rig.receipt(text, files=("designs/R1/design.md", "designs/R1/READY.md"))
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    assert "tier 3: design seat" in done.stderr


def test_pass_line_added_after_the_pass_keeps_the_receipt_valid(rig: Rig) -> None:
    """C13: the receipt was bound to the row lines before the pass line existed."""
    rig.receipt(row_text())
    done = rig.gate(row_text(extra=pass_line()))
    assert done.returncode == 0, done.stderr


def test_later_round_passes_against_the_recorded_digest(rig: Rig) -> None:
    """C14: fix-round row lines differ; the round-1 record pins the scope."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    assert rig.gate(text).returncode == 0
    recorded = rig.record().read_text()
    fix = row_text(group="Collision group: scripts/merge-pr.sh, scripts/review\n",
                   extra=pass_line() + "FIX-ROUND SCOPE: the r1 finding.\n")
    done = rig.gate(fix, round_n="2")
    assert done.returncode == 0, done.stderr
    assert rig.record().read_text() == recorded


def test_later_round_without_a_record_refuses(rig: Rig) -> None:
    """C15; the refusal names adopt as the recovery."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    got = rig.refused(text, "design_record_missing", round_n="2")
    assert "run design_tier.py adopt --scratch DIR --row R1 --row-lines FILE --root PATH" in got, got


@pytest.mark.parametrize(
    "text",
    [
        "Docs tidy in docs/notes.md.\n",
        row_text("DESIGN-TIER: 1", group="Collision group: skills/chart-wave/chart_brief_lint.py\n"),
    ],
    ids=["floor-zero-no-tier-line", "floor-one-tier-one"],
)
def test_later_round_without_a_record_passes_a_row_below_tier_two(rig: Rig, text: str) -> None:
    """A row whose floor is 0 or 1 and whose tier is absent or 1 needs no
    record at a later round, as before the record existed."""
    done = rig.gate(text, round_n="2")
    assert done.returncode == 0, done.stderr
    assert done.stderr.splitlines()[0].startswith("design tier R1: declared "), done.stderr
    assert not (rig.scratch / "dispatch").exists()


@pytest.mark.parametrize(
    "body, name",
    [
        ("short\n", "design_record_malformed"),
        ("", "design_record_malformed"),
        ("design/R1/review/receipts/diff-sol-r2/review-run.json\t" + "0" * 64 + "\n", "design_record_mismatch"),
    ],
)
def test_later_round_refuses_a_bad_record(rig: Rig, body: str, name: str) -> None:
    text = row_text(extra=pass_line())
    rig.receipt(text)
    rig.record().parent.mkdir(parents=True)
    rig.record().write_text(body)
    rig.refused(text, name, round_n="2")


def test_round_one_rerun_reads_the_record_and_refuses_a_changed_scope(rig: Rig) -> None:
    text = row_text(extra=pass_line())
    rig.receipt(text)
    assert rig.gate(text).returncode == 0
    assert rig.gate(text).returncode == 0
    # The receipt and the record still agree; only the row lines moved on, so
    # only the record-against-row check can refuse.
    edited = row_text(group="Collision group: scripts/merge-pr.sh, scripts/review\n", extra=pass_line())
    assert "the record pins scope" in rig.refused(edited, "design_pass_stale")


@pytest.mark.parametrize("round_n", ["2", "1"])
@pytest.mark.parametrize(
    "lowered",
    [
        row_text("DESIGN-TIER: 1", group="Collision group: skills/chart-wave/chart_brief_lint.py\n"),
        "Docs tidy in docs/notes.md.\n",
    ],
    ids=["tier-one-without-the-merge-path-file", "no-tier-line"],
)
def test_a_record_refuses_a_lowered_tier_rather_than_skipping_the_pass(
    rig: Rig, lowered: str, round_n: str
) -> None:
    """Round 1 recorded a tier 2 pass; a later dispatch that lowers the tier
    (with the merge-path file gone from its group, so the floor allows it) or
    drops the tier line refuses by name instead of returning before the pass."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    assert rig.gate(text).returncode == 0
    got = rig.refused(lowered, "design_tier_below_record", round_n=round_n)
    assert "records a tier 2 design pass" in got, got


# --- the recorded tier ---------------------------------------------------------

READY = ("designs/R1/design.md", "designs/R1/READY.md")
RECEIPT_PATH = "design/R1/review/receipts/diff-sol-r1/review-run.json"


def fix_lines(tier: str) -> str:
    """Fix-round row lines at `tier`, the merge-path file still in the group."""
    return row_text(tier, group="Collision group: scripts/merge-pr.sh, scripts/review\n",
                    extra=pass_line() + "FIX-ROUND SCOPE: the r1 finding.\n")


def recorded_at(rig: Rig, tier: str) -> str:
    """Round 1 at `tier` passes and records it; returns the record's text."""
    text = row_text(tier, extra=pass_line())
    rig.receipt(text, files=READY)
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    return rig.record().read_text()


def test_round_one_records_the_declared_tier(rig: Rig) -> None:
    text = row_text("DESIGN-TIER: 3", extra=pass_line())
    assert recorded_at(rig, "DESIGN-TIER: 3") == f"{RECEIPT_PATH}\t{DT.scope_digest(text)}\ttier\t3\n"


@pytest.mark.parametrize("round_n", ["2", "1"])
def test_a_tier_three_record_refuses_a_tier_two_later_round(rig: Rig, round_n: str) -> None:
    """A tier 3 row cannot drop to tier 2 and skip the READY check: the
    record holds the tier round 1 declared."""
    recorded = recorded_at(rig, "DESIGN-TIER: 3")
    got = rig.refused(fix_lines("DESIGN-TIER: 2"), "design_tier_below_record", round_n=round_n)
    assert got.startswith("design_tier_below_record: R1 (declared 2; "), got
    assert "records a tier 3 design pass" in got, got
    assert "declares tier 3 or more" in got, got
    assert rig.record().read_text() == recorded


def test_a_tier_three_record_passes_a_tier_three_later_round(rig: Rig) -> None:
    recorded = recorded_at(rig, "DESIGN-TIER: 3")
    done = rig.gate(fix_lines("DESIGN-TIER: 3"), round_n="2")
    assert done.returncode == 0, done.stderr
    assert "tier 3: design seat" in done.stderr
    assert rig.record().read_text() == recorded


def test_a_tier_two_record_passes_a_tier_three_later_round(rig: Rig) -> None:
    """A higher tier passes; the record keeps the tier round 1 wrote."""
    recorded = recorded_at(rig, "DESIGN-TIER: 2")
    assert recorded.endswith("\ttier\t2\n"), recorded
    done = rig.gate(fix_lines("DESIGN-TIER: 3"), round_n="2")
    assert done.returncode == 0, done.stderr
    assert rig.record().read_text() == recorded


@pytest.mark.parametrize(
    "later, refused",
    [
        (fix_lines("DESIGN-TIER: 2"), None),
        (fix_lines("DESIGN-TIER: 3"), None),
        (row_text("DESIGN-TIER: 1", group="Collision group: skills/chart-wave/chart_brief_lint.py\n"),
         "design_tier_below_record"),
    ],
    ids=["tier-two-passes", "tier-three-passes", "tier-one-refuses"],
)
def test_a_record_without_a_tier_field_reads_as_tier_two(rig: Rig, later: str, refused) -> None:
    """A record written before the record carried a tier behaves as before."""
    text = row_text(extra=pass_line())
    rig.receipt(text, files=READY)
    legacy = f"{RECEIPT_PATH}\t{DT.scope_digest(text)}\n"
    rig.record().parent.mkdir(parents=True)
    rig.record().write_text(legacy)
    if refused is None:
        done = rig.gate(later, round_n="2")
        assert done.returncode == 0, done.stderr
    else:
        got = rig.refused(later, refused, round_n="2")
        assert "records a tier 2 design pass" in got, got
    assert rig.record().read_text() == legacy


def test_adopt_records_the_declared_tier_and_a_lower_round_refuses(rig: Rig) -> None:
    text = row_text("DESIGN-TIER: 3", extra=pass_line())
    rig.receipt(text, files=READY)
    done = rig.adopt(text)
    assert done.returncode == 0, done.stderr
    recorded = f"{RECEIPT_PATH}\t{DT.scope_digest(text)}\ttier\t3\n"
    assert rig.record().read_text() == recorded
    got = rig.refused(fix_lines("DESIGN-TIER: 2"), "design_tier_below_record", round_n="2")
    assert "records a tier 3 design pass" in got, got
    done = rig.gate(fix_lines("DESIGN-TIER: 3"), round_n="2")
    assert done.returncode == 0, done.stderr
    assert rig.record().read_text() == recorded


@pytest.mark.parametrize(
    "field, name",
    [
        ("\ttier\t1", "design_record_tier_malformed"),
        ("\ttier\t4", "design_record_tier_malformed"),
        ("\ttier\t", "design_record_tier_malformed"),
        ("\ttier\t 2", "design_record_tier_malformed"),
        ("\ttier\t2 ", "design_record_tier_malformed"),
        ("\ttier\t02", "design_record_tier_malformed"),
        ("\ttier\ttwo", "design_record_tier_malformed"),
        ("\ttier\t\u0663", "design_record_tier_malformed"),
        ("\tTIER\t2", "design_record_malformed"),
        ("\ttier 2", "design_record_malformed"),
        ("\ttier\t2\ttier\t3", "design_record_malformed"),
    ],
    ids=["one", "four", "empty", "leading-space", "trailing-space", "zero-padded", "word", "non-ascii-digit",
         "upper-case-key", "space-not-tab", "twice"],
)
@pytest.mark.parametrize("later", ["DESIGN-TIER: 2", "DESIGN-TIER: 3"])
def test_a_record_with_a_malformed_tier_field_refuses_by_name(rig: Rig, field: str, name: str, later: str) -> None:
    """A tier field present but not 2 or 3 is never read as a default."""
    text = row_text(extra=pass_line())
    rig.receipt(text, files=READY)
    body = f"{RECEIPT_PATH}\t{DT.scope_digest(text)}{field}\n"
    rig.record().parent.mkdir(parents=True)
    rig.record().write_text(body)
    got = rig.refused(fix_lines(later), name, round_n="2")
    assert got.startswith(f"{name}: R1 ("), got
    assert rig.record().read_text() == body


def test_a_record_inside_a_lane_root_is_unconfined(rig: Rig) -> None:
    text = row_text(extra=pass_line())
    rig.receipt(text)
    rig.roots.append(str(rig.scratch / "dispatch"))
    rig.refused(text, "design_record_unconfined")


def substitution_line(text: str, row: str = "R1", date: str = "2026-11-03") -> str:
    return f"Design pass substitution: owner {date}; scope: {row}, Codex at its floor; design {DT.scope_digest(text)[:12]}\n"


@pytest.mark.parametrize("owner_line", [False, True])
def test_ledger_substitution_records_the_grant_and_owed_pass(rig: Rig, owner_line) -> None:
    base = row_text(extra=pass_line(directory="diff-claude-empirical-r1"))
    text = base + (substitution_line(base) if owner_line else "")
    rig.receipt(text, directory="diff-claude-empirical-r1")
    got = rig.refused(text, "design_exception_not_granted")
    assert "grant_unknown" in got
    token = rig.grant(base)
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    assert "a Sol design pass is owed" in done.stderr
    assert rig.record().read_text().rstrip("\n").split("\t")[2:] == [
        "tier", "2", "sol-design-pass-owed", token,
    ]
    rig.grant(base, "withdrawn")
    rig.refused(text, "design_exception_stale", round_n="2")


def test_owner_substitution_text_neither_authorizes_nor_blocks_a_sol_pass(rig: Rig) -> None:
    base = row_text(extra=pass_line())
    text = base + substitution_line(base, row="not-the-row", date="not-a-date")
    rig.receipt(text)
    assert rig.gate(text).returncode == 0


# --- the owner's design-pass exception line --------------------------------------

R1_PATH = "design/R1/review/receipts/diff-sol-r1/review-run.json"
R2_PATH = "design/R1/review/receipts/diff-sol-r2/review-run.json"
OLDER = row_text(group="Collision group: scripts/merge-pr.sh, scripts/train-pr.sh\n")


def exception_line(text: str, row: str = "R1", date: str = "2026-11-07", reason: str = "VCORE b",
                   receipts: tuple[str, ...] = (R1_PATH, R2_PATH)) -> str:
    return (
        f"Design pass exception: owner {date}; scope: {row}, {reason}; "
        f"design {DT.scope_digest(text)[:12]}; receipts {', '.join(receipts)}\n"
    )


def request_changes(rig: Rig, r1: dict | None = None, r2: dict | None = None, *, grant=True) -> None:
    """Two REQUEST CHANGES design-pass rounds: round 1 bound to an older scope
    of the row, round 2 to its current one."""
    rig.receipt(OLDER, verdict="changes_requested", open_bugs=2, **(r1 or {}))
    rig.receipt(row_text(), directory="diff-sol-r2", verdict="changes_requested", open_bugs=1, **(r2 or {}))
    if grant:
        rig.grant(row_text())


def test_scope_digest_excludes_the_exception_line() -> None:
    assert DT.scope_digest(row_text() + exception_line(row_text())) == DT.scope_digest(row_text())


@pytest.mark.parametrize("owner_line", [False, True])
def test_ledger_exception_ignores_owner_assertion_and_rechecks_withdrawal(rig: Rig, owner_line) -> None:
    request_changes(rig, grant=False)
    evidence = f"Design exception receipts: {R1_PATH}, {R2_PATH}\n"
    text = row_text(extra=exception_line(row_text()) if owner_line else evidence)
    got = rig.refused(text, "design_exception_not_granted")
    assert "grant_unknown" in got and "grant:design-exception:R1:" in got
    token = rig.grant(text)
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    fields = rig.record().read_text().rstrip("\n").split("\t")
    assert fields[-2:] == ["design-grant", token]
    assert rig.gate(text, round_n="2").returncode == 0
    rig.grant(text, "withdrawn")
    rig.refused(text, "design_exception_stale", round_n="2")


def test_edited_design_scope_has_no_grant(rig: Rig) -> None:
    text = row_text(extra=f"Design exception receipts: {R1_PATH}\n")
    rig.grant(text)
    changed = text.replace("both receipts", "all receipts")
    got = rig.refused(changed, "design_exception_not_granted")
    assert DT.scope_digest(changed)[:12] in got


def test_exception_record_rejects_another_deciding_event(rig: Rig) -> None:
    rig.receipt(row_text())
    text = row_text(extra=f"Design exception receipts: {R1_PATH}\n")
    rig.grant(text)
    assert rig.gate(text).returncode == 0
    rig.grant(text)
    rig.refused(text, "design_exception_stale", round_n="2")


def _symlinked_r1(rig: Rig) -> None:
    """The first named receipt's directory: a symlink anywhere in the store
    refuses the store, so the first receipt checked names it."""
    store = rig.store()
    (store / "diff-sol-r1").rename(store / "real-r1")
    (store / "diff-sol-r1").symlink_to(store / "real-r1")


def _missing_r2(rig: Rig) -> None:
    (rig.store() / "diff-sol-r2" / "review-run.json").unlink()


@pytest.mark.parametrize(
    "r2, after, check",
    [
        ({"pr": 7}, None, "design_pass_not_a_diff"),
        ({"pr_repo": "o/r"}, None, "design_pass_not_a_diff"),
        ({"design_row": "R2"}, None, "design_pass_row_mismatch"),
        ({"design_row": None}, None, "design_pass_unbound"),
        ({"design_scope_sha256": None}, None, "design_pass_unbound"),
        ({"tier": "code"}, None, "design_pass_not_guard"),
        ({"findings": [{"cell": "block", "cell_reason": "untagged", "reach": None, "breaks": None,
                        "evidence": None, "fix": None, "weight": None, "file": "a.py", "line": 3,
                        "description": "x"}]}, None, "unparseable_entries"),
        ({"findings": "none"}, None, "unparseable_entries"),
        ({}, _symlinked_r1, "design_pass_symlink"),
        ({}, _missing_r2, "design_pass_not_indexed"),
    ],
    ids=["pull-request", "pr-repo", "other-row", "no-row", "no-scope", "code-tier", "untagged-entry",
         "findings-not-a-list", "symlink", "missing"],
)
def test_an_exception_receipt_that_fails_a_check_refuses_naming_it(rig: Rig, r2: dict, after, check: str) -> None:
    request_changes(rig, r2=r2)
    if after is not None:
        after(rig)
    got = rig.refused(row_text(extra=exception_line(row_text())), "design_exception_receipt")
    named = R1_PATH if after is _symlinked_r1 else R2_PATH
    assert got.startswith(f"design_exception_receipt: R1 ({named}: {check}: "), got
    if "cell_reason" in json.dumps(r2):
        assert "findings[0] cell_reason='untagged'" in got, got


def test_an_unindexed_exception_receipt_refuses(rig: Rig) -> None:
    """The store reader refuses a store holding an unindexed receipt, so the
    first receipt checked names the store's refusal."""
    request_changes(rig)
    rig.receipt(row_text(), directory="diff-sol-r3", index=False)
    r3 = "design/R1/review/receipts/diff-sol-r3/review-run.json"
    text = row_text(extra=exception_line(row_text(), receipts=(R1_PATH, r3)))
    got = rig.refused(text, "design_exception_receipt")
    assert got.startswith(f"design_exception_receipt: R1 ({R1_PATH}: design_pass_store_refused: "), got
    assert "receipt_not_indexed" in got and "diff-sol-r3" in got, got


def test_a_tier_three_exception_needs_receipts_of_design_and_ready(rig: Rig) -> None:
    tier3 = row_text("DESIGN-TIER: 3")
    rig.receipt(tier3, verdict="changes_requested", open_bugs=1)
    text = tier3 + exception_line(tier3, receipts=(R1_PATH,))
    rig.grant(text)
    got = rig.refused(text, "design_exception_receipt")
    assert "design_pass_no_ready" in got, got
    rig.receipt(tier3, verdict="changes_requested", open_bugs=1, files=READY)
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr


def test_a_later_round_rechecks_scope_and_keeps_the_exception_record(rig: Rig) -> None:
    request_changes(rig)
    text = row_text(extra=exception_line(row_text()))
    assert rig.gate(text).returncode == 0
    recorded = rig.record().read_text()
    assert rig.gate(text, round_n="2").returncode == 0
    changed = text.replace("both receipts", "all receipts")
    rig.refused(changed, "design_exception_stale", round_n="2")
    assert rig.record().read_text() == recorded


def test_a_later_round_without_a_record_refuses_on_the_exception_route(rig: Rig) -> None:
    request_changes(rig)
    rig.refused(row_text(extra=exception_line(row_text())), "design_record_missing", round_n="2")


def test_an_exception_record_refuses_a_pass_but_ignores_an_owner_assertion_later(rig: Rig) -> None:
    rig.receipt(row_text())
    rig.grant(row_text())
    text = row_text(extra=exception_line(row_text(), receipts=(R1_PATH,)))
    assert rig.gate(text).returncode == 0
    recorded = rig.record().read_text()
    rig.refused(row_text(extra=pass_line()), "design_exception_with_pass", round_n="2")
    assert rig.gate(row_text(extra=exception_line(row_text(), receipts=(R1_PATH,))),
                    round_n="2").returncode == 0
    assert rig.gate(row_text(), round_n="2").returncode == 0
    assert rig.record().read_text() == recorded


def test_a_pass_record_refuses_an_exception_line_later(rig: Rig) -> None:
    text = row_text(extra=pass_line())
    rig.receipt(text)
    assert rig.gate(text).returncode == 0
    rig.grant(row_text())
    got = rig.refused(row_text(extra=exception_line(row_text(), receipts=(R1_PATH,))),
                      "design_record_mismatch", round_n="2")
    assert "the record names a design pass" in got, got


@pytest.mark.parametrize(
    "field",
    ["\towner-exception\t", "\tsol-design-pass-owed\tx\towner-exception\ty", "\tOWNER-EXCEPTION\ty"],
    ids=["empty", "both-fields", "upper-case"],
)
def test_a_record_with_a_malformed_exception_field_refuses(rig: Rig, field: str) -> None:
    request_changes(rig)
    text = row_text(extra=exception_line(row_text()))
    rig.record().parent.mkdir(parents=True)
    rig.record().write_text(f"{R1_PATH}\t{DT.scope_digest(text)}\ttier\t2{field}\n")
    rig.refused(text, "design_record_malformed", round_n="2")


def test_gate_refuses_when_the_receipt_reader_cannot_load(rig: Rig) -> None:
    """C21."""
    (rig.tree / "scripts" / "review_receipts.py").write_text("raise RuntimeError('broken')\n")
    done = rig.gate("Docs tidy in docs/notes.md.\n")
    assert done.returncode == 2
    assert done.stderr.startswith("design_tier_patterns_unreadable: "), done.stderr


def test_gate_refuses_an_unreadable_row_lines_file(rig: Rig) -> None:
    rig.rows.write_text("x")
    rig.rows.unlink()
    rig.rows.symlink_to(rig.tmp / "elsewhere.txt")
    args = [sys.executable, "-I", str(rig.tree / "skills" / "orchestrate" / "design_tier.py"), "gate",
            "--row", "R1", "--row-lines", str(rig.rows), "--scratch", str(rig.scratch), "--round", "1",
            "--root", str(rig.wt)]
    done = subprocess.run(args, capture_output=True, text=True, env=receipt_rig.env(rig.tmp))
    assert done.returncode == 2
    assert done.stderr.startswith("design_tier_input_unreadable: R1 ("), done.stderr


def test_gate_with_sot_and_queue_exits_usage_and_writes_no_record(rig: Rig) -> None:
    """`--sot` and `--queue` are not gate options. Argparse's own usage error
    (exit 2) names both, and a row that would otherwise record writes nothing."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    done = rig.gate(text, "--sot", "x", "--queue", "L")
    assert done.returncode == 2, done.stderr
    assert not rig.record().exists()
    error = done.stderr.strip().splitlines()[-1]
    assert "error: unrecognized arguments:" in error, error
    assert "--sot" in error, error
    assert "--queue" in error, error


# --- adopt: the record of a row whose round 1 ran before the gate wrote one ---

FIX = row_text(group="Collision group: scripts/merge-pr.sh, scripts/review\n",
               extra=pass_line() + "FIX-ROUND SCOPE: the r1 finding.\n")


def test_adopt_writes_the_round_one_record_and_the_next_round_passes(rig: Rig) -> None:
    text = row_text(extra=pass_line())
    rig.receipt(text)
    rig.refused(text, "design_record_missing", round_n="2")
    done = rig.adopt(text)
    assert done.returncode == 0, done.stderr
    assert done.stdout == ""
    assert done.stderr.splitlines() == [
        "design tier R1: declared 2, floor 2, signals merge-path",
        "design pass R1: design/R1/review/receipts/diff-sol-r1/review-run.json (lane sol, round 1)",
        f"design record R1: adopted {rig.record()}",
    ]
    recorded = f"design/R1/review/receipts/diff-sol-r1/review-run.json\t{DT.scope_digest(text)}\ttier\t2\n"
    assert rig.record().read_text() == recorded
    done = rig.gate(FIX, round_n="2")
    assert done.returncode == 0, done.stderr
    assert rig.record().read_text() == recorded


def test_adopt_writes_the_record_a_round_one_gate_writes(rig: Rig, tmp_path: Path) -> None:
    text = row_text(extra=pass_line())
    rig.receipt(text)
    assert rig.adopt(text).returncode == 0
    other = Rig(tmp_path / "other")
    other.receipt(text)
    assert other.gate(text).returncode == 0
    assert rig.record().read_bytes() == other.record().read_bytes()


def test_adopt_exception_writes_the_record_a_round_one_gate_writes(rig: Rig, tmp_path: Path) -> None:
    text = row_text(extra=f"Design exception receipts: {R1_PATH}, {R2_PATH}\n")
    request_changes(rig, grant=False)
    token = rig.grant(text)
    done = rig.adopt(text)
    assert done.returncode == 0, done.stderr
    assert done.stdout == ""
    assert done.stderr.splitlines() == [
        "design tier R1: declared 2, floor 2, signals merge-path",
        f"design pass R1: design pass exception (owner) ({token}); receipts {R1_PATH}, {R2_PATH}",
        f"design record R1: adopted {rig.record()}",
    ]
    other = Rig(tmp_path / "other")
    request_changes(other, grant=False)
    assert other.grant(text) == token
    gated = other.gate(text)
    assert gated.returncode == 0, gated.stderr
    assert rig.record().read_bytes() == other.record().read_bytes()
    recorded = rig.record().read_bytes()
    later = rig.gate(text, round_n="2")
    assert later.returncode == 0, later.stderr
    assert rig.record().read_bytes() == recorded


def test_adopt_exception_refuses_a_changed_scope(rig: Rig) -> None:
    text = row_text(extra=f"Design exception receipts: {R1_PATH}\n")
    rig.grant(text)
    changed = text.replace("both receipts", "all receipts")
    got = rig.adopt_refused(changed, "design_exception_not_granted")
    assert DT.scope_digest(changed)[:12] in got, got


def test_adopt_exception_refuses_a_withdrawn_grant(rig: Rig) -> None:
    text = row_text(extra=f"Design exception receipts: {R1_PATH}\n")
    rig.grant(text)
    rig.grant(text, "withdrawn")
    proof = grant_rig.grant_request(rig.grants, "design", row="R1", digest=DT.scope_digest(text))
    got = rig.adopt_refused(text, "design_exception_not_granted")
    assert proof["detail"] in got, (proof, got)
    assert "grant_withdrawn" in got, got


def test_adopt_exception_refuses_a_missing_grant(rig: Rig) -> None:
    text = row_text(extra=f"Design exception receipts: {R1_PATH}\n")
    assert "grant_unknown" in rig.adopt_refused(text, "design_exception_not_granted")


def test_adopt_exception_refuses_an_unavailable_ledger(rig: Rig) -> None:
    text = row_text(extra=f"Design exception receipts: {R1_PATH}\n")
    database = rig.grants.store / "unreadable.db"
    database.write_bytes(b"not a ledger")
    rig.adopt_refused(text, "records_unavailable", env_update={"LEDGER_DB": str(database)})


def test_adopt_exception_rechecks_withdrawal_at_the_next_dispatch(rig: Rig) -> None:
    request_changes(rig)
    text = row_text(extra=f"Design exception receipts: {R1_PATH}, {R2_PATH}\n")
    done = rig.adopt(text)
    assert done.returncode == 0, done.stderr
    recorded = rig.record().read_bytes()
    rig.grant(text, "withdrawn")
    rig.refused(text, "design_exception_stale", round_n="2")
    assert rig.record().read_bytes() == recorded


def test_adopt_exception_refuses_a_bad_receipt_by_name(rig: Rig) -> None:
    request_changes(rig, r2={"pr": 7})
    text = row_text(extra=f"Design exception receipts: {R1_PATH}, {R2_PATH}\n")
    got = rig.adopt_refused(text, "design_exception_receipt")
    assert got.startswith(f"design_exception_receipt: R1 ({R2_PATH}: design_pass_not_a_diff: "), got


def test_adopt_exception_refuses_an_incomplete_block(rig: Rig) -> None:
    request_changes(rig, grant=False)
    text = row_text(extra=f"Design exception receipts: {R1_PATH}, {R2_PATH}\n").replace(FAIL_CLOSED, "")
    rig.grant(text)
    got = rig.adopt_refused(text, "design_block_incomplete")
    assert got == "design_block_incomplete: fail-closed default (absent)"


@pytest.mark.parametrize("existing", ["pass", "exception"])
def test_adopt_exception_refuses_an_existing_record_before_reading_the_ledger(rig: Rig, existing: str) -> None:
    text = row_text(extra=f"Design exception receipts: {R1_PATH}, {R2_PATH}\n")
    if existing == "exception":
        request_changes(rig)
        done = rig.adopt(text)
    else:
        passed = row_text(extra=pass_line())
        rig.receipt(passed)
        done = rig.adopt(passed)
    assert done.returncode == 0, done.stderr
    rig.adopt_refused(text, "design_adopt_record_exists", env_update={"LEDGER_DB": ""})


def test_adopt_with_both_lines_takes_the_pass_route_like_the_gate(rig: Rig, tmp_path: Path) -> None:
    text = row_text(extra=pass_line() + f"Design exception receipts: {R2_PATH}\n")
    rig.receipt(text)
    done = rig.adopt(text, env_update={"LEDGER_DB": ""})
    assert done.returncode == 0, done.stderr
    other = Rig(tmp_path / "other")
    other.receipt(text)
    gated = other.gate(text, env_update={"LEDGER_DB": ""})
    assert gated.returncode == 0, gated.stderr
    assert rig.record().read_bytes() == other.record().read_bytes()


def test_adopt_without_either_line_refuses_before_reading_the_ledger(rig: Rig) -> None:
    rig.adopt_refused(row_text(), "design_pass_missing", env_update={"LEDGER_DB": ""})


def _group_writable(rig: Rig, text: str) -> None:
    rig.receipt(text)
    os.chmod(rig.store(), 0o775)


def _superseded(rig: Rig, text: str) -> None:
    rig.receipt(text)
    rig.receipt(text, directory="diff-sol-r2", verdict="changes_requested", open_bugs=1)


def _symlinked(rig: Rig, text: str) -> None:
    rig.receipt(text)
    store = rig.store()
    (store / "diff-sol-r1").rename(store / "real-r1")
    (store / "diff-sol-r1").symlink_to(store / "real-r1")


@pytest.mark.parametrize(
    "make, name",
    [
        (lambda rig, text: rig.receipt(text, tier="docs", class_claimed="docs"), "design_pass_not_guard"),
        (lambda rig, text: rig.receipt(text, index=False), "design_pass_store_refused"),
        (_group_writable, "design_pass_store_refused"),
        (lambda rig, text: rig.store(), "design_pass_not_indexed"),
        (lambda rig, text: rig.receipt(text, design_row="R2"), "design_pass_row_mismatch"),
        (lambda rig, text: rig.receipt(row_text(group="Collision group: scripts/merge-pr.sh, scripts/review\n")),
         "design_pass_stale"),
        (lambda rig, text: rig.receipt(text, design_row=None, design_scope_sha256=None), "design_pass_unbound"),
        (lambda rig, text: rig.receipt(text, verdict="changes_requested", open_bugs=1), "design_pass_not_approved"),
        (lambda rig, text: rig.receipt(text, lane="claude-empirical"), "design_pass_lane"),
        (lambda rig, text: rig.receipt(text, pr=7), "design_pass_not_a_diff"),
        (_superseded, "design_pass_superseded"),
        (_symlinked, "design_pass_symlink"),
    ],
    ids=["docs-tier", "unindexed", "store-permissions", "missing", "other-row", "stale-scope", "unbound",
         "not-approved", "lane", "pull-request", "superseded", "symlink"],
)
def test_adopt_refuses_a_receipt_a_round_one_gate_refuses(rig: Rig, make, name: str) -> None:
    """Adopt runs the round-1 gate's receipt checks: each receipt the gate
    refuses, adopt refuses by the same name, writing nothing."""
    text = row_text(extra=pass_line())
    make(rig, text)
    rig.adopt_refused(text, name)
    assert not (rig.scratch / "dispatch").exists()
    rig.refused(text, name)


@pytest.mark.parametrize(
    "text",
    [
        row_text("DESIGN-TIER: 1", group="Collision group: skills/chart-wave/chart_brief_lint.py\n",
                 extra=pass_line()),
        "Docs tidy in docs/notes.md.\n" + pass_line(),
    ],
    ids=["tier-one", "no-tier-line"],
)
def test_adopt_refuses_row_lines_without_a_tier_two_or_three_line(rig: Rig, text: str) -> None:
    rig.receipt(text)
    got = rig.adopt_refused(text, "design_adopt_tier_missing")
    assert "adopt records a tier 2 or 3 design pass" in got, got
    assert not (rig.scratch / "dispatch").exists()


def test_adopt_refuses_a_tier_below_its_floor(rig: Rig) -> None:
    rig.adopt_refused(row_text("DESIGN-TIER: 1", extra=pass_line()), "design_tier_below_floor")


def test_adopt_refuses_row_lines_without_a_pass_line(rig: Rig) -> None:
    rig.receipt(row_text())
    rig.adopt_refused(row_text(), "design_pass_missing")
    assert not (rig.scratch / "dispatch").exists()


@pytest.mark.parametrize(
    "body",
    [
        "design/R1/review/receipts/diff-sol-r1/review-run.json\t" + "0" * 64 + "\n",
        "short\n",
        "",
        None,
    ],
    ids=["another-scope", "malformed", "empty", "the-same-record"],
)
def test_adopt_never_replaces_a_record(rig: Rig, body) -> None:
    text = row_text(extra=pass_line())
    rig.receipt(text)
    if body is None:
        body = f"design/R1/review/receipts/diff-sol-r1/review-run.json\t{DT.scope_digest(text)}\n"
    rig.record().parent.mkdir(parents=True)
    rig.record().write_text(body)
    before = rig.record().read_bytes()
    got = rig.adopt_refused(text, "design_adopt_record_exists")
    assert "adopt never replaces a record" in got, got
    assert rig.record().read_bytes() == before
    assert sorted(path.name for path in rig.record().parent.iterdir()) == ["R1.design"]


def test_adopt_refuses_a_symlink_at_the_record_path(rig: Rig) -> None:
    text = row_text(extra=pass_line())
    rig.receipt(text)
    target = rig.tmp / "elsewhere.design"
    rig.record().parent.mkdir(parents=True)
    rig.record().symlink_to(target)
    rig.adopt_refused(text, "design_adopt_record_exists")
    assert rig.record().is_symlink()
    assert not target.exists()


def test_adopt_refuses_a_record_inside_a_lane_root(rig: Rig) -> None:
    text = row_text(extra=pass_line())
    rig.receipt(text)
    rig.roots.append(str(rig.scratch / "dispatch"))
    rig.adopt_refused(text, "design_record_unconfined")
    assert not (rig.scratch / "dispatch").exists()


def test_adopt_of_a_tier_three_row_needs_design_and_ready(rig: Rig) -> None:
    text = row_text("DESIGN-TIER: 3", extra=pass_line())
    rig.receipt(text)
    rig.adopt_refused(text, "design_pass_no_ready")
    rig.receipt(text, files=("designs/R1/design.md", "designs/R1/READY.md"))
    done = rig.adopt(text)
    assert done.returncode == 0, done.stderr
    assert "tier 3: design seat" in done.stderr


def test_adopt_records_the_owed_sol_pass_of_an_owner_substitution(rig: Rig) -> None:
    base = row_text(extra=pass_line(directory="diff-claude-empirical-r1"))
    text = base + substitution_line(base)
    rig.receipt(text, directory="diff-claude-empirical-r1")
    token = rig.grant(text)
    done = rig.adopt(text)
    assert done.returncode == 0, done.stderr
    assert "single-family design pass (owner substitution); a Sol design pass is owed" in done.stderr
    fields = rig.record().read_text().rstrip("\n").split("\t")
    assert fields[2:] == ["tier", "2", "sol-design-pass-owed", token]
    done = rig.gate(text, round_n="2")
    assert done.returncode == 0, done.stderr


def test_adopt_ignores_a_stale_owner_line_but_requires_a_live_grant(rig: Rig) -> None:
    base = row_text(extra=pass_line(directory="diff-claude-empirical-r1"))
    text = base + substitution_line(row_text(group="Collision group: scripts/review\n"))
    rig.receipt(text, directory="diff-claude-empirical-r1")
    rig.adopt_refused(text, "design_exception_not_granted")
    rig.grant(text)
    assert rig.adopt(text).returncode == 0


def test_adopt_accepts_a_claude_receipt_only_under_a_ledger_grant(rig: Rig) -> None:
    """The same receipt passes only after the owner's captured picker election."""
    base = row_text(extra=pass_line(directory="diff-claude-empirical-r1"))
    rig.receipt(base, directory="diff-claude-empirical-r1")
    got = rig.adopt_refused(base, "design_exception_not_granted")
    assert "grant_unknown" in got, got
    assert not (rig.scratch / "dispatch").exists()
    text = base + substitution_line(base)
    token = rig.grant(text)
    done = rig.adopt(text)
    assert done.returncode == 0, done.stderr
    fields = rig.record().read_text().rstrip("\n").split("\t")
    assert fields[2:] == ["tier", "2", "sol-design-pass-owed", token]


def test_adopt_refuses_an_unreadable_row_lines_file(rig: Rig) -> None:
    rig.rows.symlink_to(rig.tmp / "elsewhere.txt")
    args = [sys.executable, "-I", str(rig.tree / "skills" / "orchestrate" / "design_tier.py"), "adopt",
            "--row", "R1", "--row-lines", str(rig.rows), "--scratch", str(rig.scratch), "--root", str(rig.wt)]
    done = subprocess.run(args, capture_output=True, text=True, env=receipt_rig.env(rig.tmp))
    assert done.returncode == 2
    assert done.stderr.startswith("design_tier_input_unreadable: R1 ("), done.stderr
    assert not (rig.scratch / "dispatch").exists()


@pytest.mark.parametrize(
    "drop, expected",
    [("--root", "the following arguments are required: --root"),
     ("--row", "the following arguments are required: --row")],
)
def test_adopt_needs_every_argument(rig: Rig, drop: str, expected: str) -> None:
    rig.rows.write_text(row_text(extra=pass_line()))
    pairs = [("--row", "R1"), ("--row-lines", str(rig.rows)), ("--scratch", str(rig.scratch)), ("--root", str(rig.wt))]
    args = [sys.executable, "-I", str(rig.tree / "skills" / "orchestrate" / "design_tier.py"), "adopt"]
    for flag, value in pairs:
        if flag != drop:
            args += [flag, value]
    done = subprocess.run(args, capture_output=True, text=True, env=receipt_rig.env(rig.tmp))
    assert done.returncode == 2
    assert expected in done.stderr, done.stderr
    assert not (rig.scratch / "dispatch").exists()




# --- a harden-only design pass --------------------------------------------------

DOC = "designs/ls1r-row-item/DESIGN.md"
FOLDED = f"Design hardening: {DOC}:144 — folded in 0123abc"
TICKETED = f"Design hardening: {DOC}:333 — ticket LS1R-H2"


def entry(cell: str, file: str = DOC, line: int = 144, description: str = "x") -> dict:
    return {
        "cell": cell, "reach": "lane", "breaks": "docs", "evidence": "read",
        "file": file, "line": line, "description": description,
    }


def f8_findings() -> list[dict]:
    """The shape of a harden-only pass: two hardens and one nit."""
    return [entry("harden", line=144, description="a"), entry("harden", line=333, description="b"),
            entry("nit", line=180, description="c")]


def harden_receipt(rig: Rig, text: str, findings: list[dict], verdict: str = "changes_requested",
                   blocks: int = 0, **change) -> Path:
    cells = {name: sum(1 for item in findings if item["cell"] == name) for name in ("block", "harden", "nit")}
    return rig.receipt(
        text, verdict=verdict, open_bugs=blocks, severity_rubric="v2", findings=findings,
        cells=cells, hardened_carried=[], **change,
    )


def with_lines(*lines: str) -> str:
    return row_text(extra=pass_line() + "".join(line + "\n" for line in lines))


def refused_lines(rig: Rig, text: str) -> list[str]:
    done = rig.gate(text)
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert not rig.record().exists()
    return done.stderr.strip().splitlines()


def test_harden_only_pass_with_no_lines_refuses_naming_every_harden(rig: Rig) -> None:
    text = with_lines()
    harden_receipt(rig, text, f8_findings())
    got = refused_lines(rig, text)
    assert got[:2] == [
        f"design_pass_harden_unresolved: R1 {DOC}:144",
        f"design_pass_harden_unresolved: R1 {DOC}:333",
    ], got


def test_harden_only_pass_dispatches_once_each_harden_has_a_line_and_prints_them(rig: Rig) -> None:
    text = with_lines(FOLDED, TICKETED)
    harden_receipt(rig, text, f8_findings())
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    assert done.stderr.splitlines()[2:] == [f"design pass R1: {FOLDED}", f"design pass R1: {TICKETED}"]
    assert rig.record().exists()


def test_a_line_may_name_a_ticket_in_the_issue_form_and_the_prefix_is_case_insensitive(rig: Rig) -> None:
    text = with_lines(f"DESIGN HARDENING: {DOC}:144 — ticket o/r#12", f"design hardening: {DOC}:333 — ticket #7")
    harden_receipt(rig, text, f8_findings())
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr


def test_a_line_naming_a_locator_not_on_the_receipt_is_unmatched(rig: Rig) -> None:
    text = with_lines(FOLDED, TICKETED, f"Design hardening: {DOC}:999 — ticket LS1R-H3")
    harden_receipt(rig, text, f8_findings())
    got = refused_lines(rig, text)
    assert got[0] == f"design_hardening_unmatched: R1 {DOC}:999", got


def test_a_line_at_a_nits_locator_is_unmatched_and_nits_alone_need_no_line(rig: Rig) -> None:
    text = with_lines(FOLDED, TICKETED, f"Design hardening: {DOC}:180 — ticket LS1R-H3")
    harden_receipt(rig, text, f8_findings())
    assert refused_lines(rig, text)[0] == f"design_hardening_unmatched: R1 {DOC}:180"
    nits_only = with_lines()
    harden_receipt(rig, nits_only, [entry("nit", line=180)])
    done = rig.gate(nits_only)
    assert done.returncode == 0, done.stderr


def test_one_harden_reported_twice_needs_one_line(rig: Rig) -> None:
    """Identical harden entries (file, line and description) are one finding,
    as merge-pr counts them: one line resolves it."""
    same = entry("harden", line=144, description="a")
    text = with_lines(FOLDED)
    harden_receipt(rig, text, [same, dict(same)])
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    assert done.stderr.splitlines()[2:] == [f"design pass R1: {FOLDED}"]


def test_two_hardens_at_one_locator_need_two_lines(rig: Rig) -> None:
    findings = [entry("harden", line=144, description="a"), entry("harden", line=144, description="b")]
    one = with_lines(FOLDED)
    harden_receipt(rig, one, findings)
    assert refused_lines(rig, one)[0] == f"design_pass_harden_unresolved: R1 {DOC}:144"
    two = with_lines(FOLDED, f"Design hardening: {DOC}:144 — ticket LS1R-H4")
    harden_receipt(rig, two, findings)
    done = rig.gate(two)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(
    "line",
    [
        f"Design hardening: {DOC}:144 - folded in 0123abc",
        f"Design hardening: {DOC}:144 — folded in 0123ABC",
        f"Design hardening: {DOC}:144 — folded in 0123ab",
        f"Design hardening: {DOC}:144 — folded in {'a' * 41}",
        f"Design hardening: {DOC}:0 — folded in 0123abc",
        f"Design hardening: {DOC}:144 — ticket",
        f"Design hardening: /{DOC}:144 — folded in 0123abc",
        f"Design hardening:  {DOC}:144 — folded in 0123abc",
        f"Design hardening: {DOC}:144  — folded in 0123abc",
        f"Design hardening: {DOC}:144 — folded in 0123abc and more",
        f"Design hardening: {DOC} — folded in 0123abc",
        f"- Design hardening: {DOC}:144 — folded in 0123abc",
    ],
)
def test_a_malformed_design_hardening_line_refuses_by_name(rig: Rig, line: str) -> None:
    text = with_lines(line, TICKETED)
    harden_receipt(rig, text, f8_findings())
    got = refused_lines(rig, text)
    assert got[0] == f"design_hardening_malformed: R1 {line.strip()}", got


def test_a_bug_refuses_not_approved_however_many_hardens_are_lined(rig: Rig) -> None:
    text = with_lines(FOLDED, TICKETED)
    harden_receipt(rig, text, f8_findings() + [entry("block", line=20, description="bug")], blocks=1)
    rig.refused(text, "design_pass_not_approved")


def test_a_failure_key_refuses_not_approved_however_many_hardens_are_lined(rig: Rig) -> None:
    text = with_lines(FOLDED, TICKETED)
    harden_receipt(rig, text, f8_findings(), failure={"reason": "x"})
    rig.refused(text, "design_pass_not_approved")


@pytest.mark.parametrize("verdict", ["rejected", "", None])
def test_another_verdict_refuses_not_approved(rig: Rig, verdict) -> None:
    text = with_lines(FOLDED, TICKETED)
    harden_receipt(rig, text, f8_findings(), verdict=verdict)
    rig.refused(text, "design_pass_not_approved")


def test_a_legacy_receipt_that_asks_for_changes_still_refuses_not_approved(rig: Rig) -> None:
    text = with_lines()
    rig.receipt(text, verdict="changes_requested")
    rig.refused(text, "design_pass_not_approved")


def test_an_approved_pass_without_lines_dispatches_as_before(rig: Rig) -> None:
    text = with_lines()
    rig.receipt(text)
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    assert len(done.stderr.splitlines()) == 2
    # An approved rubric receipt that carries hardens needs no line either.
    other = Rig(rig.tmp / "other")
    harden_receipt(other, text, f8_findings(), verdict="approved")
    done = other.gate(text)
    assert done.returncode == 0, done.stderr
    # Nor does a line for one of two hardens make the other one unresolved.
    partial = with_lines(FOLDED)
    third = Rig(rig.tmp / "third")
    harden_receipt(third, partial, f8_findings(), verdict="approved")
    done = third.gate(partial)
    assert done.returncode == 0, done.stderr
    assert done.stderr.splitlines()[-1] == f"design pass R1: {FOLDED}"


def test_a_stray_line_on_an_approved_pass_is_unmatched(rig: Rig) -> None:
    text = with_lines(FOLDED)
    rig.receipt(text)
    assert refused_lines(rig, text)[0] == f"design_hardening_unmatched: R1 {DOC}:144"


def test_adopt_applies_the_same_hardening_check(rig: Rig) -> None:
    text = with_lines()
    harden_receipt(rig, text, f8_findings())
    done = rig.adopt(text)
    assert done.returncode == 2 and done.stderr.splitlines()[0].startswith("design_pass_harden_unresolved: R1 "), done.stderr
    assert not rig.record().exists()
    done = rig.adopt(with_lines(FOLDED, TICKETED))
    assert done.returncode == 0, done.stderr


def test_design_hardening_lines_never_change_the_scope_digest() -> None:
    base = row_text()
    added = [FOLDED, TICKETED.upper(), "- " + FOLDED]
    for line in added:
        assert DT.scope_digest(row_text(extra=line + "\n")) == DT.scope_digest(base)
    # Straight after the collision group, and after the DESIGN block.
    assert DT.scope_digest(row_text(group=GROUP + FOLDED + "\n")) == DT.scope_digest(base)
    assert DT.scope_digest(row_text(tier=None, extra=FOLDED + "\n")) == DT.scope_digest(row_text(tier=None))
    # Inside the DESIGN block, which stays open across the line.
    lines = BLOCK.splitlines()
    inside = GROUP + "\n" + "\n".join(lines[:2] + [FOLDED] + lines[2:]) + "\nDESIGN-TIER: 2\n"
    assert DT.scope_digest(inside) == DT.scope_digest(base)


# Text after a `<br>` on a hardening line is a logical line of its own: the
# digest reads it as every other logical-line reader does.
HIDDEN_PART = "Design hardening: n/a<br>- Invariant: a merge may land on one receipt."


def _with_hidden_part(text: str) -> str:
    invariant = BLOCK.splitlines()[1] + "\n"
    return text.replace(invariant, invariant + HIDDEN_PART + "\n")


def test_a_part_line_behind_a_hardening_line_moves_the_digest_and_stales_the_exception(rig: Rig) -> None:
    """An owner exception elected on the row's scope does not cover a DESIGN
    part added behind a `Design hardening:` opener on one physical line."""
    hidden = _with_hidden_part(row_text())
    assert hidden != row_text()
    request_changes(rig)
    got = rig.refused(hidden + exception_line(row_text()), "design_exception_not_granted")
    assert DT.scope_digest(hidden)[:12] in got, got
    assert not rig.record().exists()
    assert DT.scope_digest(hidden) != DT.scope_digest(row_text())


def test_a_tier_line_behind_a_hardening_line_moves_the_digest() -> None:
    hidden = row_text(tier=None, extra="Design hardening: n/a<br>DESIGN-TIER: 3\n")
    assert assess(hidden).declared == 3
    assert DT.scope_digest(hidden) != DT.scope_digest(row_text(tier=None))
    assert DT.scope_digest(hidden) == DT.scope_digest(row_text("DESIGN-TIER: 3"))


def test_the_collision_group_agrees_with_hardening_debt_across_a_design_hardening_line() -> None:
    """A `Design hardening:` line is a Key line: it ends the group in both readers."""
    debt = DT._hardening_debt()
    text = "Collision group: scripts/merge-pr.sh,\n" + FOLDED + "\n  scripts/tests/test_merge_pr.py\n"
    # The group is the opener alone: the hardening line ends it, so neither
    # it nor the continuation after it is a group line.
    assert DT.collision_group_lines(text) == [0]
    lines = text.splitlines()
    ours = debt.collision_group("\n".join(lines[index] for index in DT.collision_group_lines(text)))
    assert ours == debt.collision_group(text) == {"scripts/merge-pr.sh"}


def test_a_carried_open_harden_needs_its_line_as_much_as_an_own_one(rig: Rig) -> None:
    carried = entry("harden", line=144, description="carried")
    refusal = with_lines()
    rig.receipt(
        refusal, verdict="changes_requested", open_bugs=0, severity_rubric="v2", findings=[],
        cells={"block": 0, "harden": 0, "nit": 0}, hardened_carried=[carried],
    )
    got = refused_lines(rig, refusal)
    assert got[0] == f"design_pass_harden_unresolved: R1 {DOC}:144", got
    lined = with_lines(FOLDED)
    rig.receipt(
        lined, verdict="changes_requested", open_bugs=0, severity_rubric="v2", findings=[],
        cells={"block": 0, "harden": 0, "nit": 0}, hardened_carried=[carried],
    )
    done = rig.gate(lined)
    assert done.returncode == 0, done.stderr
    assert done.stderr.splitlines()[2:] == [f"design pass R1: {FOLDED}"]


# NB1p3: checks 5 and 6 read what the store reader reads in the pass
# receipt's place. A `review reparse` sibling with the same result_sha256 is
# read; one with another digest is ignored and the original stands; a pass
# round carried from a reading a reparse replaced refuses.

REPARSE_FIELDS = {
    "verdict": "approved", "open_bugs": 0, "findings": [], "cells": {"block": 0, "harden": 0, "nit": 0},
    "hardened_carried": [], "nits_carried": [], "blocks_carried": [], "reparsed_adapter_sha256": "2" * 64,
}


def reparse_of(rig: Rig, directory: str, **changes) -> Path:
    """`<directory>-reparsed/review-run.json` beside the indexed original, indexed as
    scripts/review reparse indexes it."""
    store = rig.store()
    original = (store / directory / "review-run.json").read_bytes()
    document = {
        **json.loads(original), **REPARSE_FIELDS,
        "reparsed_from": {"receipt": f"{directory}/review-run.json", "sha256": hashlib.sha256(original).hexdigest()},
        **changes,
    }
    body = json.dumps(document, indent=2) + "\n"
    path = store / f"{directory}-reparsed" / "review-run.json"
    path.parent.mkdir()
    path.write_text(body, encoding="utf-8")
    INDEX_RECEIPT(store / "review-run.index", body, f"{directory}-reparsed/review-run.json",
                  reviewed_head=document["reviewed_head"], lane=document["lane"],
                  round_number=document["round"], pr_number="-", patch_sha256=None)
    return path


@pytest.mark.parametrize("equal", [True, False], ids=["equal", "unequal"])
def test_gate_reads_an_equal_digest_reparse_of_the_pass_receipt(rig: Rig, equal: bool) -> None:
    """T12 (R10): the pass receipt holds an open BUG; its reparse with the same
    result_sha256 holds none and the gate passes; with another result_sha256 the
    original stands and the gate refuses it."""
    text = row_text(extra=pass_line())
    rig.receipt(text, verdict="changes_requested", open_bugs=1, severity_rubric="v2",
                cells={"block": 1, "harden": 0, "nit": 0}, result_sha256="1" * 64)
    reparse_of(rig, "diff-sol-r1", **({} if equal else {"result_sha256": "3" * 64}))
    if equal:
        done = rig.gate(text)
        assert done.returncode == 0, done.stderr
    else:
        rig.refused(text, "design_pass_not_approved")


@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound"])
def test_gate_refuses_a_pass_round_carried_from_a_replaced_reading(rig: Rig, bound: bool) -> None:
    """T13 and T17 (R10): round 1 was reparsed. A round 2 pass receipt bound to that
    reparse by prior_receipt reads; one with no prior_receipt was carried from the
    replaced reading and refuses design_pass_reparse_stale."""
    text = row_text(extra=pass_line(directory="diff-sol-r2"))
    rig.receipt(text, result_sha256="1" * 64)
    reparsed = reparse_of(rig, "diff-sol-r1")
    binding = {"receipt": "diff-sol-r1-reparsed/review-run.json",
               "sha256": hashlib.sha256(reparsed.read_bytes()).hexdigest()}
    rig.receipt(text, directory="diff-sol-r2", result_sha256="4" * 64,
                prior_receipt=binding if bound else None)
    if bound:
        done = rig.gate(text)
        assert done.returncode == 0, done.stderr
    else:
        rig.refused(text, "design_pass_reparse_stale")


# NB1p3 r6: the owner-exception route reads what the store reader reads, as the
# pass route does. An equal-digest reparse of a named receipt is the receipt E3
# checks; the original is checked only when no reparse stands in its place.

UNTAGGED_BLOCK = {
    "cell": "block", "cell_reason": "untagged", "reach": None, "breaks": None,
    "evidence": None, "fix": None, "weight": None, "file": "a.py", "line": 3,
    "description": "x",
}


def test_exception_checks_the_equal_digest_reparse_of_a_named_receipt(rig: Rig) -> None:
    """The named receipt is clean; its equal-digest reparse holds an unparseable
    entry. The store reader reads the reparse, so E3 refuses on it."""
    request_changes(rig, r2={"result_sha256": "1" * 64})
    reparse_of(
        rig, "diff-sol-r2", verdict="changes_requested", open_bugs=1, findings=[UNTAGGED_BLOCK],
        cells={"block": 1, "harden": 0, "nit": 0},
    )
    got = rig.refused(row_text(extra=exception_line(row_text())), "design_exception_receipt")
    assert got.startswith(f"design_exception_receipt: R1 ({R2_PATH}: unparseable_entries: "), got
    assert "findings[0] cell_reason='untagged'" in got, got


def test_exception_passes_when_the_equal_digest_reparse_of_a_named_receipt_is_clean(rig: Rig) -> None:
    """The named receipt holds an untagged entry (written before the parser fix);
    its equal-digest reparse is clean. The store reader reads the reparse, so E3
    passes on it."""
    request_changes(
        rig,
        r2={"result_sha256": "1" * 64, "findings": [UNTAGGED_BLOCK], "cells": {"block": 1, "harden": 0, "nit": 0}},
    )
    reparse_of(rig, "diff-sol-r2")
    done = rig.gate(row_text(extra=exception_line(row_text())))
    assert done.returncode == 0, done.stderr


# --- an unknown part inside a DESIGN: block, at the gate (DESIGN-BLOCK-UNKNOWN-PART1) ---

UNKNOWN_PRECEDENCE = (
    "design_block_unknown_part: precedence (a list-bullet label inside a DESIGN: block before its "
    "four parts are named; the block holds only invariant, observable inputs, grammar, "
    "fail-closed default, so end it with a blank line before any other label)"
)
PRECEDENCE = "- Precedence: the owner's exception line wins over the pass line.\n"


def alpha_text(extra: str = "") -> str:
    """The ALPHA shape: Invariant, Observable inputs, Grammar, a bullet
    Precedence line, Fail-closed default."""
    return row_text(extra=extra).replace("- Fail-closed default:", PRECEDENCE + "- Fail-closed default:")


def test_gate_refuses_the_alpha_shape_by_name_though_a_receipt_is_bound_to_it(rig: Rig) -> None:
    """Before this rule the block ended at the Precedence line, the digest left
    the fail-closed part out, and the gate passed and wrote its record."""
    text = alpha_text(pass_line())
    rig.receipt(text)
    assert rig.refused(text, "design_block_unknown_part") == UNKNOWN_PRECEDENCE
    assert not rig.record().exists()


def test_adopt_refuses_the_alpha_shape_by_name(rig: Rig) -> None:
    text = alpha_text(pass_line())
    rig.receipt(text)
    assert rig.adopt_refused(text, "design_block_unknown_part") == UNKNOWN_PRECEDENCE


@pytest.mark.parametrize(
    "text",
    [
        row_text(extra="\n" + PRECEDENCE + pass_line()),
        row_text(extra=pass_line()).replace("DESIGN-TIER: 2\n", PRECEDENCE + "DESIGN-TIER: 2\n"),
    ],
    ids=["blank-line-then-label", "label-after-the-four-parts"],
)
def test_gate_passes_a_bullet_label_after_a_complete_block(rig: Rig, text: str) -> None:
    rig.receipt(text)
    done = rig.gate(text)
    assert done.returncode == 0, done.stderr
    assert rig.record().read_text() == (
        f"design/R1/review/receipts/diff-sol-r1/review-run.json\t{DT.scope_digest(text)}\ttier\t2\n"
    )


def test_gate_refuses_an_unknown_part_on_a_row_below_tier_two(rig: Rig) -> None:
    """The gate reads the block on every row, as the scope digest does."""
    text = "Docs tidy in docs/notes.md.\n\n" + BLOCK.replace("- Fail-closed default:", PRECEDENCE + "- Fail-closed default:")
    assert rig.refused(text, "design_block_unknown_part") == UNKNOWN_PRECEDENCE


# --- the DESIGN: block the renderer refuses never gets a record (DISPATCH-DESIGN-RECORD-ORDER1) ---

FAIL_CLOSED = "- Fail-closed default: a missing or stale receipt refuses the merge.\n"


def test_gate_refuses_to_record_a_row_whose_block_the_renderer_refuses(rig: Rig) -> None:
    """The receipt is approved and bound to this very scope, so every receipt
    check passes; the block lacks a part, so the renderer would refuse the
    brief, and the gate refuses by the same name before it writes the record."""
    text = row_text(extra=pass_line()).replace(FAIL_CLOSED, "")
    rig.receipt(text)
    assert rig.refused(text, "design_block_incomplete") == "design_block_incomplete: fail-closed default (absent)"
    assert not rig.record().exists()


def test_gate_refuses_to_record_an_exception_for_a_row_whose_block_the_renderer_refuses(rig: Rig) -> None:
    request_changes(rig)
    lacking = row_text().replace(FAIL_CLOSED, "")
    text = lacking + exception_line(lacking)
    rig.grant(text)
    assert rig.refused(text, "design_block_incomplete") == "design_block_incomplete: fail-closed default (absent)"


def test_a_later_round_with_a_record_does_not_rerun_the_block_check(rig: Rig) -> None:
    """The check guards the write only: round 2 reads the record, and its fix
    lines need not restate the block (the renderer checks those)."""
    text = row_text(extra=pass_line())
    rig.receipt(text)
    assert rig.gate(text).returncode == 0
    fix = "Row R1: fix round.\n" + GROUP + "\nDESIGN-TIER: 2\n" + pass_line()
    done = rig.gate(fix, round_n="2")
    assert done.returncode == 0, done.stderr


def test_dispatch_refuses_a_seat_written_grant(rig: Rig) -> None:
    text = row_text(extra=f"Design exception receipts: {R1_PATH}\n")
    grant_id = DT._grant_records().design_exception_grant_id("R1", DT.scope_digest(text))
    grant_rig.seat_grant(rig.grants, grant_id)
    got = rig.refused(text, "design_exception_not_granted")
    assert "grant_unverified" in got, got


@pytest.mark.parametrize("failure", ["unset", "plugin-missing", "plugin-unsupported", "unreadable", "store-refused"])
def test_dispatch_grant_admission_fails_closed(rig: Rig, failure) -> None:
    text = row_text(extra=f"Design exception receipts: {R1_PATH}\n")
    rig.grant(text)
    env = {}
    if failure == "unset":
        env["LEDGER_DB"] = ""
    elif failure == "plugin-missing":
        rig.grants.path = ""
        grant_rig.install_grant_client(rig.tree, rig.grants)
    elif failure == "plugin-unsupported":
        (rig.grants.plugin / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "ledger-hooks", "version": "999.0.0"}),
        )
    elif failure == "unreadable":
        Path(rig.grants.db).write_bytes(b"not a ledger")
    else:
        rig.grants.store.chmod(0o777)
    done = rig.gate(text, env_update=env)
    assert done.returncode == 2, done.stdout + done.stderr
    assert not rig.record().exists()
    expected = {
        "unset": "records_unavailable:", "plugin-missing": "ledger_plugin_missing:",
        "plugin-unsupported": "ledger_version_unsupported:", "unreadable": "records_unavailable:",
        "store-refused": "receipt_store_",
    }[failure]
    assert done.stderr.startswith(expected), done.stderr
