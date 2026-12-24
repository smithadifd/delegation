"""Fix-round briefs rendered from the receipt store, and the Siblings count the return check holds them to.

`scripts/mk-builder-brief.py --fix --from-receipts` reads the store through
scripts/review_receipts.py, whose gated store check refuses a store under a
temp root, and pytest's `tmp_path` is under one. So each renderer test runs a
scratch copy of the brief script beside the receipt rig's copy of the reader
(scripts/tests/receipt_rig.py: its temp roots name only `<tmp>/lane-tmp`),
with the template copied and the rest of `skills/` linked from this checkout.
MK_BUILDER_BRIEF_UNDER_TEST and BUILDER_RETURN_CHECK point the copies at a
mutated source.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import resource
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS / "tests"))
import receipt_rig  # noqa: E402

BRIEF_SOURCE = Path(os.environ.get("MK_BUILDER_BRIEF_UNDER_TEST", SCRIPTS / "mk-builder-brief.py"))
CHECK = Path(
    os.environ.get("BUILDER_RETURN_CHECK", ROOT / "skills" / "orchestrate" / "builder_return_check.py")
)
TEMPLATE = ROOT / "skills" / "orchestrate" / "references" / "builder-brief-template.md"
HEAD = "a" * 40
CLAUDE = ("claude-empirical", "claude-opus-5-5")
SOL = ("sol", "gpt-5.6-sol")
ROW = "FX"
SIBLINGS_TEMPLATE = (
    'Siblings: <every other site of the same construct in the diff and the file\'s callers, '
    'or "none, searched: <pattern>">'
)


# --- the rig -----------------------------------------------------------------


class Rig:
    """A scratch copy of the brief script beside the rig's reader, a seat scratch and a store."""

    def __init__(self, tmp: Path, template: str | None = None):
        self.tmp = Path(os.path.realpath(tmp))
        base = self.tmp / "rig"
        base.mkdir()
        self.scripts = receipt_rig.make(base)
        shutil.copy2(BRIEF_SOURCE, self.scripts / "mk-builder-brief.py")
        shutil.copy2(SCRIPTS / "mk-fix-brief.py", self.scripts / "mk-fix-brief.py")
        shutil.copy2(SCRIPTS / "mut-copy.sh", self.scripts / "mut-copy.sh")
        shutil.copy2(SCRIPTS / "mut_copy.py", self.scripts / "mut_copy.py")
        orchestrate = base / "skills" / "orchestrate"
        (orchestrate / "references").mkdir(parents=True)
        (base / "skills" / "_lib").symlink_to(ROOT / "skills" / "_lib")
        for name in ("brief_invariants.py", "design_block.py"):
            (orchestrate / name).symlink_to(ROOT / "skills" / "orchestrate" / name)
        (orchestrate / "references" / "builder-brief-template.md").write_text(
            TEMPLATE.read_text(encoding="utf-8") if template is None else template, encoding="utf-8"
        )
        self.scratch = self.tmp / "scratch"
        self.store = receipt_rig.Boundary.new_store(self.scratch / "rv" / ROW / "receipts")
        self.row_lines = self.tmp / "row_lines.txt"
        self.row_lines.write_text("Fix the review's findings.\n", encoding="utf-8")
        self.out = self.tmp / "brief.md"

    def write(self, name: str, doc: dict) -> Path:
        path = self.store / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(doc).encode("utf-8")
        path.write_bytes(data)
        with (self.store / "review-run.index").open("a", encoding="utf-8") as handle:
            handle.write(receipt_rig.index_line(self.store, path, data))
        return path

    def lane(self, lane: tuple, round_n: int = 1, pr: int = 7, **change) -> Path:
        doc = receipt(lane, round_n=round_n, pr=pr, **change)
        return self.write(f"pr-{pr}-{lane[0]}-r{round_n}/review-run.json", doc)

    def record(self, round_n: str = "2") -> Path:
        return self.scratch / "dispatch" / f"{ROW}-r{round_n}.findings"

    def brief(self, *extra: str, round_n: str = "2", receipts: bool = True, preexec=None) -> subprocess.CompletedProcess:
        handback = self.scratch / "handback" / f"{ROW}-r{round_n}" / f"handback-{ROW}.md"
        argv = [
            sys.executable, str(self.scripts / "mk-builder-brief.py"),
            "--row", ROW, "--round", round_n, "--repo", "owner/repo", "--wt", "/path/to/wt",
            "--branch", "fix-branch", "--handback", str(handback), "--scratch", str(self.scratch),
            "--row-lines", str(self.row_lines), "--harness", "claude", "--out", str(self.out),
        ]
        if receipts:
            argv += ["--fix", "--from-receipts", str(self.store), "--pr", "7", "--receipts-round", "1"]
        return subprocess.run(
            argv + list(extra), env=receipt_rig.env(self.tmp), capture_output=True, text=True, preexec_fn=preexec
        )

    def text(self) -> str:
        return self.out.read_text(encoding="utf-8")


def finding(file, line, cell, description, reach="user", breaks="gate", evidence="probed", **extra) -> dict:
    entry = {"file": file, "line": line, "description": description, "reach": reach, "breaks": breaks,
             "evidence": evidence, "cell": cell, "cell_reason": None}
    entry.update(extra)
    return entry


def receipt(lane: tuple, *, round_n: int = 1, pr: int = 7, findings=(), carried=(), resolved=(), **change) -> dict:
    findings = list(findings)
    cells = {name: sum(1 for entry in findings if entry["cell"] == name) for name in ("block", "harden", "nit")}
    doc = {
        "lane": lane[0],
        "served_model": lane[1],
        "pr": pr,
        "pr_repo": "example/repo",
        "reviewed_head": HEAD,
        "round": round_n,
        "verdict": "changes_requested" if cells["block"] else "approved",
        "open_bugs": cells["block"],
        "severity_rubric": "v2",
        "findings": findings,
        "cells": cells,
        "hardened_carried": list(carried),
        "resolved_carried": list(resolved),
        "result_path": "/dev/null",
    }
    doc.update(change)
    return doc


def assert_refused(rig: Rig, done: subprocess.CompletedProcess, name: str) -> str:
    """Exit 2 naming `name`, with neither the brief nor the findings record written."""
    assert done.returncode == 2, (done.returncode, done.stdout, done.stderr)
    assert done.stderr.startswith(f"mk-builder-brief: {name}"), done.stderr
    assert not rig.out.exists()
    assert not rig.record().exists()
    return done.stderr


def tag_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("Tags: ")]


def siblings_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("Siblings:")]


def two_finding_store(rig: Rig) -> None:
    rig.lane(CLAUDE, findings=[finding("scripts/b.py", 9, "block", "b.py drops the refusal on a symlink.")])
    rig.lane(SOL, findings=[finding("scripts/a.py", 3, "harden", "a.py reads the index twice.",
                                    reach="lane", breaks="evidence", evidence="read")])


# --- the renderer --------------------------------------------------------------


def test_a_two_finding_store_renders_two_tagged_entries_and_two_siblings_lines(tmp_path):
    rig = Rig(tmp_path)
    two_finding_store(rig)
    done = rig.brief()
    assert done.returncode == 0, done.stderr
    text = rig.text()
    assert tag_lines(text) == [
        "Tags: cell=harden reach=lane breaks=evidence evidence=read lane=sol",
        "Tags: cell=block reach=user breaks=gate evidence=probed lane=claude-empirical",
    ]
    assert siblings_lines(text) == [SIBLINGS_TEMPLATE, SIBLINGS_TEMPLATE]
    section = text.split("## Findings to fix\n\n", 1)[1].split("\n\nEvery builder brief that adds", 1)[0]
    assert "### scripts/a.py\n\n#### line 3\nFinding: a.py reads the index twice.\nTags: cell=harden" in section
    assert "### scripts/b.py\n\n#### line 9\nFinding: b.py drops the refusal on a symlink.\nTags: cell=block" in section
    assert section.index("### scripts/a.py") < section.index("### scripts/b.py")
    record = json.loads(rig.record().read_text(encoding="utf-8"))
    assert record == {
        "row": ROW, "round": 2, "pr": 7, "receipts_round": 1, "count": 2,
        "keys": [["scripts/b.py", 9, "b.py drops the refusal on a symlink."],
                 ["scripts/a.py", 3, "a.py reads the index twice."]],
    }
    assert done.stdout.splitlines()[-1] == f"findings record: {rig.record()} (2 findings)"


def test_the_findings_section_sits_right_after_the_fix_round_scope_paragraph(tmp_path):
    rig = Rig(tmp_path)
    two_finding_store(rig)
    assert rig.brief().returncode == 0
    text = rig.text()
    scope = text.index("FIX-ROUND SCOPE:")
    findings = text.index("## Findings to fix")
    assert text.index("## Invariants") < text.index("## Builder envelope") < scope < findings
    between = text[scope:findings]
    assert between.count("\n\n") == 1, between
    assert text.index("Every builder brief that adds or relies on tests") > findings


def test_files_sort_by_name_lines_by_number_and_unlocated_findings_come_last(tmp_path):
    rig = Rig(tmp_path)
    untagged = finding(None, None, "block", "The lane named no file for this one.",
                       reach=None, breaks=None, evidence=None, cell_reason="untagged")
    rig.lane(CLAUDE, findings=[
        finding("z.py", 40, "block", "z forty"),
        finding("a.py", 12, "block", "a twelve"),
        untagged,
        finding("a.py", None, "block", "a with no line", cell_reason="unlocated"),
        finding("a.py", 2, "block", "a two"),
    ])
    done = rig.brief()
    assert done.returncode == 0, done.stderr
    section = rig.text().split("## Findings to fix\n\n", 1)[1]
    order = [section.index(text) for text in (
        "### a.py", "a two", "a twelve", "a with no line", "### z.py", "z forty", "### (no file)",
        "The lane named no file for this one.")]
    assert order == sorted(order)
    assert "\nFinding: The lane named no file for this one.\nTags: cell=block reach=- breaks=- evidence=- lane=claude-empirical" in section
    assert len(siblings_lines(section)) == 5


def test_carried_findings_stay_open_until_resolved_nits_never_are_and_lanes_dedupe(tmp_path):
    rig = Rig(tmp_path)
    shared = finding("c.py", 5, "block", "Both lanes saw this one.")
    still_open = finding("c.py", 1, "harden", "Carried and still open.", evidence="read")
    fixed = finding("c.py", 2, "harden", "Carried and since fixed.", evidence="read")
    rig.lane(CLAUDE, findings=[shared, finding("c.py", 7, "nit", "Only a nit.")],
             carried=[still_open, fixed], resolved=[fixed])
    rig.lane(SOL, findings=[shared])
    done = rig.brief()
    assert done.returncode == 0, done.stderr
    text = rig.text()
    assert "Carried and still open." in text
    assert "Carried and since fixed." not in text
    assert "Only a nit." not in text
    assert text.count("Both lanes saw this one.") == 1
    assert json.loads(rig.record().read_text())["count"] == 2


def test_only_the_named_round_and_pull_request_are_read(tmp_path):
    rig = Rig(tmp_path)
    rig.lane(CLAUDE, round_n=1, findings=[finding("d.py", 1, "block", "Round one finding.")])
    rig.lane(CLAUDE, round_n=2, findings=[finding("d.py", 2, "block", "Round two finding.")])
    rig.lane(SOL, round_n=1, pr=8, findings=[finding("d.py", 3, "block", "Another pull request.")])
    done = rig.brief()
    assert done.returncode == 0, done.stderr
    text = rig.text()
    assert "Round one finding." in text
    assert "Round two finding." not in text
    assert "Another pull request." not in text


def test_an_adjudicated_copy_stands_in_for_its_original(tmp_path):
    rig = Rig(tmp_path)
    original = receipt(SOL, verdict="unparseable", findings=[finding("e.py", 1, "harden", "Stale original.")])
    original["open_bugs"] = 0
    path = rig.write("pr-7-sol-r1/review-run.json", original)
    adjudicated = receipt(SOL, findings=[finding("e.py", 4, "block", "From the adjudication.")])
    adjudicated.update({
        "adjudicated_by": "seat", "adjudication_reason": "read the raw output",
        "adjudicated_from": {"receipt": "pr-7-sol-r1/review-run.json",
                             "sha256": hashlib.sha256(path.read_bytes()).hexdigest()},
    })
    rig.write("pr-7-sol-r1-adjudicated/review-run.json", adjudicated)
    done = rig.brief()
    assert done.returncode == 0, done.stderr
    text = rig.text()
    assert "From the adjudication." in text
    assert "Stale original." not in text


def test_a_description_holding_a_placeholder_renders_verbatim(tmp_path):
    rig = Rig(tmp_path)
    rig.lane(CLAUDE, findings=[finding("f.py", 1, "block", "The brief leaves {{ROW}} and {{NOPE}} unexpanded.")])
    done = rig.brief()
    assert done.returncode == 0, done.stderr
    assert "The brief leaves {{ROW}} and {{NOPE}} unexpanded." in rig.text()


def test_without_from_receipts_there_is_no_findings_section_and_no_record(tmp_path):
    rig = Rig(tmp_path)
    two_finding_store(rig)
    done = rig.brief("--fix", receipts=False)
    assert done.returncode == 0, done.stderr
    assert "## Findings to fix" not in rig.text()
    assert not rig.record().exists()


# --- the renderer's refusals ---------------------------------------------------------


@pytest.mark.parametrize(
    "argv, detail",
    [
        (["--from-receipts", "STORE", "--pr", "7", "--receipts-round", "1"], "needs --fix"),
        (["--fix", "--from-receipts", "STORE", "--receipts-round", "1"], "needs --pr and --receipts-round"),
        (["--fix", "--from-receipts", "STORE", "--pr", "7"], "needs --pr and --receipts-round"),
        (["--fix", "--pr", "7"], "--pr need --from-receipts"),
        (["--fix", "--receipts-round", "1"], "--receipts-round need --from-receipts"),
        (["--fix", "--from-receipts", "STORE", "--pr", "07", "--receipts-round", "1"], "--pr must be"),
        (["--fix", "--from-receipts", "STORE", "--pr", "7", "--receipts-round", "0"], "--receipts-round must be"),
    ],
    ids=["no-fix", "no-pr", "no-round", "pr-alone", "round-alone", "bad-pr", "bad-round"],
)
def test_from_receipts_args_are_all_or_none_and_need_fix(tmp_path, argv, detail):
    rig = Rig(tmp_path)
    two_finding_store(rig)
    argv = [str(rig.store) if word == "STORE" else word for word in argv]
    stderr = assert_refused(rig, rig.brief(*argv, receipts=False), "from_receipts_args")
    assert detail in stderr


def test_a_store_the_reader_refuses_passes_its_refusal_through(tmp_path):
    rig = Rig(tmp_path)
    two_finding_store(rig)
    shutil.move(str(rig.store), str(rig.tmp / "moved"))
    assert_refused(rig, rig.brief(), "receipt_store_missing")


def test_a_store_under_a_temp_root_is_refused_by_the_reader(tmp_path):
    rig = Rig(tmp_path)
    two_finding_store(rig)
    lane_tmp = receipt_rig.mkdir_private(rig.tmp / receipt_rig.LANE_TMP)
    shutil.move(str(rig.store), str(lane_tmp / "receipts"))
    rig.store = lane_tmp / "receipts"
    assert_refused(rig, rig.brief(), "receipt_store_in_temp_root")


def test_no_receipt_for_the_round_is_refused_receipts_round_missing(tmp_path):
    rig = Rig(tmp_path)
    rig.lane(CLAUDE, round_n=2, findings=[finding("g.py", 1, "block", "Round two only.")])
    assert_refused(rig, rig.brief(), "receipts_round_missing")


def test_a_receipt_without_rubric_v2_is_refused_receipt_legacy_no_findings(tmp_path):
    rig = Rig(tmp_path)
    two_finding_store(rig)
    legacy = receipt(CLAUDE, pr=7)
    for key in ("severity_rubric", "findings", "cells", "hardened_carried", "resolved_carried"):
        legacy.pop(key)
    rig.write("pr-7-codex-r1/review-run.json", dict(legacy, lane="codex", served_model="gpt-6-sol"))
    assert_refused(rig, rig.brief(), "receipt_legacy_no_findings")


@pytest.mark.parametrize("field", ["findings", "hardened_carried"])
def test_a_finding_the_reader_rejects_is_refused_receipt_finding_malformed(tmp_path, field):
    rig = Rig(tmp_path)
    bad = finding("h.py", 1, "block", "Bad reach.", reach="everyone")
    rig.lane(CLAUDE, **({"findings": [bad]} if field == "findings" else {"carried": [bad]}))
    stderr = assert_refused(rig, rig.brief(), "receipt_finding_malformed")
    assert f"{field}[0] reach='everyone'" in stderr


def test_a_round_with_only_nits_is_refused_receipts_no_open_findings(tmp_path):
    rig = Rig(tmp_path)
    rig.lane(CLAUDE, findings=[finding("i.py", 1, "nit", "Only a nit.")])
    rig.lane(SOL)
    assert_refused(rig, rig.brief(), "receipts_no_open_findings")


def test_an_existing_findings_record_is_refused_and_kept(tmp_path):
    rig = Rig(tmp_path)
    two_finding_store(rig)
    rig.record().parent.mkdir(parents=True)
    rig.record().write_text("earlier\n", encoding="utf-8")
    done = rig.brief()
    assert done.returncode == 2, done.stderr
    assert done.stderr.startswith("mk-builder-brief: findings_record_exists"), done.stderr
    assert not rig.out.exists()
    assert rig.record().read_text(encoding="utf-8") == "earlier\n"


def test_a_dangling_symlink_record_is_refused_and_never_followed(tmp_path):
    rig = Rig(tmp_path)
    two_finding_store(rig)
    rig.record().parent.mkdir(parents=True)
    target = rig.tmp / "elsewhere.findings"
    rig.record().symlink_to(target)
    done = rig.brief()
    assert done.returncode == 2, done.stderr
    assert done.stderr.startswith("mk-builder-brief: findings_record_exists"), done.stderr
    assert not target.exists()
    assert not rig.out.exists()


def test_a_record_created_after_the_pre_check_is_still_refused_and_kept(tmp_path, monkeypatch):
    """The hard link is the no-overwrite rule; the lexists pre-check only names the refusal early.

    A record that appears between the pre-check and the link (here: the
    pre-check is made to miss one already present) must still refuse
    findings_record_exists, keep the record byte-identical, and leave no
    temporary file behind.
    """
    brief = _load(BRIEF_SOURCE, "mk_builder_brief_publish_race")
    dispatch = tmp_path / "dispatch"
    dispatch.mkdir()
    record = dispatch / f"{ROW}-r2.findings"
    earlier = b"earlier record\n"
    record.write_bytes(earlier)
    monkeypatch.setattr(brief.os.path, "lexists", lambda path: False)
    with pytest.raises(brief.BriefError) as refused:
        brief.publish_findings_record(record, "later record\n")
    assert str(refused.value).startswith("findings_record_exists"), str(refused.value)
    assert record.read_bytes() == earlier
    assert os.listdir(dispatch) == [record.name]


def one_byte_files() -> None:
    """In the child: a file write past one byte fails with EFBIG instead of killing the process."""
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (1, 1))


def test_a_brief_write_failure_is_named_leaves_no_record_and_a_rerun_succeeds(tmp_path):
    rig = Rig(tmp_path)
    two_finding_store(rig)
    intended = rig.out
    blocker = rig.tmp / "blocker"
    blocker.write_text("a regular file, not a directory\n", encoding="utf-8")
    rig.out = blocker / "brief.md"
    done = rig.brief()
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert done.stderr.startswith(f"mk-builder-brief: brief_write_failed ({rig.out}: "), done.stderr
    assert not os.path.lexists(rig.record())
    assert os.listdir(rig.record().parent) == []
    rig.out = intended
    rerun = rig.brief()
    assert rerun.returncode == 0, rerun.stderr
    assert json.loads(rig.record().read_text(encoding="utf-8"))["count"] == 2


def test_a_record_write_failure_leaves_no_record_and_no_partial_file(tmp_path):
    rig = Rig(tmp_path)
    two_finding_store(rig)
    done = rig.brief(preexec=one_byte_files)
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert done.stderr.startswith(f"mk-builder-brief: findings_record_unwritable ({rig.record()}: "), done.stderr
    assert not os.path.lexists(rig.record())
    assert os.listdir(rig.record().parent) == []
    assert not rig.out.exists()
    rerun = rig.brief()
    assert rerun.returncode == 0, rerun.stderr
    assert os.listdir(rig.record().parent) == [rig.record().name]
    assert json.loads(rig.record().read_text(encoding="utf-8"))["count"] == 2


def test_a_record_that_cannot_be_created_is_refused_findings_record_unwritable(tmp_path):
    rig = Rig(tmp_path)
    two_finding_store(rig)
    dispatch = rig.record().parent
    dispatch.mkdir(parents=True)
    dispatch.chmod(0o555)
    try:
        done = rig.brief()
    finally:
        dispatch.chmod(0o755)
    assert_refused(rig, done, "findings_record_unwritable")
    assert os.listdir(dispatch) == []


def test_a_template_with_no_fix_round_scope_paragraph_is_refused_findings_anchor_missing(tmp_path):
    template = TEMPLATE.read_text(encoding="utf-8")
    scope = next(part for part in template.split("\n\n") if part.startswith("FIX-ROUND SCOPE:"))
    rig = Rig(tmp_path, template=template.replace(scope + "\n\n", ""))
    two_finding_store(rig)
    assert_refused(rig, rig.brief(), "findings_anchor_missing")


# --- the return check --------------------------------------------------------------


def _git(worktree: Path, *args: str) -> str:
    environ = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(
        [*receipt_rig.GIT, "-C", str(worktree), *args], check=True, capture_output=True, text=True, env=environ
    ).stdout.strip()


def docs_branch(tmp: Path) -> tuple[Path, str]:
    """A worktree whose branch changes one docs file: without a findings record the check passes."""
    worktree = tmp / "worktree"
    worktree.mkdir()
    _git(worktree, "init", "-q", "-b", "main")
    (worktree / "keep.txt").write_text("base\n")
    _git(worktree, "add", "-A")
    _git(worktree, "commit", "-q", "-m", "base")
    base = _git(worktree, "rev-parse", "HEAD")
    _git(worktree, "checkout", "-q", "-b", "fix")
    (worktree / "notes.md").write_text("a docs-only fix\n")
    _git(worktree, "add", "-A")
    _git(worktree, "commit", "-q", "-m", "docs")
    return worktree, base


def run_check(worktree: Path, base: str, handback: Path | None, record: Path | None) -> subprocess.CompletedProcess:
    argv = [sys.executable, str(CHECK), str(worktree), "--base", base]
    if handback is not None:
        argv += ["--handback", str(handback)]
    if record is not None:
        argv += ["--findings-record", str(record)]
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True)


def handback(tmp: Path, text: str) -> Path:
    path = tmp / "handback" / f"{ROW}-r2" / f"handback-{ROW}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def two_finding_record(tmp: Path) -> Path:
    rig = Rig(tmp)
    two_finding_store(rig)
    done = rig.brief()
    assert done.returncode == 0, done.stderr
    return rig.record()


def write_record(tmp: Path, doc) -> Path:
    path = tmp / "dispatch" / f"{ROW}-r2.findings"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
    return path


def test_a_handback_with_one_siblings_line_is_refused_sibling_lines_missing(tmp_path):
    record = two_finding_record(tmp_path)
    worktree, base = docs_branch(tmp_path)
    note = handback(tmp_path, "DONE\n\nSiblings: none, searched: `refuse(`\n")
    done = run_check(worktree, base, note, record)
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert done.stderr.startswith("refuse_builder_return: sibling_lines_missing (1 of 2)"), done.stderr


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_brief_and_the_check_share_one_siblings_placeholder():
    brief = _load(BRIEF_SOURCE, "mk_builder_brief_placeholder_pin")
    check = _load(CHECK, "builder_return_check_placeholder_pin")
    assert brief.SIBLINGS_PLACEHOLDER == check.SIBLINGS_PLACEHOLDER
    assert brief.SIBLINGS_LINE == f"Siblings: {check.SIBLINGS_PLACEHOLDER}" == SIBLINGS_TEMPLATE


@pytest.mark.parametrize("indent", ["", "  "], ids=["as-rendered", "indented"])
def test_a_pasted_findings_section_answers_no_finding(tmp_path, indent):
    """The brief's unfilled Siblings lines, pasted back, do not count; a filled one does."""
    rig = Rig(tmp_path)
    two_finding_store(rig)
    assert rig.brief().returncode == 0
    section = rig.text().split("## Findings to fix", 1)[1].split("\n\nEvery builder brief that adds", 1)[0]
    assert section.count(SIBLINGS_TEMPLATE) == 2
    pasted = section.replace(SIBLINGS_TEMPLATE, indent + SIBLINGS_TEMPLATE + "  ")
    worktree, base = docs_branch(tmp_path)
    note = handback(tmp_path, "DONE\n\n## Findings to fix" + pasted + "\n\nSiblings: none, searched: `refuse(`\n")
    done = run_check(worktree, base, note, rig.record())
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert done.stderr.startswith("refuse_builder_return: sibling_lines_missing (1 of 2)"), done.stderr


def test_one_siblings_line_per_finding_passes(tmp_path):
    record = two_finding_record(tmp_path)
    worktree, base = docs_branch(tmp_path)
    note = handback(tmp_path, "DONE\n\nSiblings: scripts/c.py:4\n  Siblings: none, searched: `index`\n")
    done = run_check(worktree, base, note, record)
    assert done.returncode == 0, done.stderr


def test_the_same_handback_passes_without_a_findings_record(tmp_path):
    worktree, base = docs_branch(tmp_path)
    note = handback(tmp_path, "DONE\n")
    assert run_check(worktree, base, note, None).returncode == 0


@pytest.mark.parametrize(
    "text",
    [
        "DONE\n```\nSiblings: fenced one\nSiblings: fenced two\n```\nSiblings: outside\n",
        "DONE\nSiblings: outside\nSiblings:\nSiblings:   \n",
        "DONE\nSiblings: outside\n- Siblings: after a list marker\n> Siblings: quoted\n",
        "DONE\nSiblings: outside\nsee Siblings: mid-line\n",
    ],
    ids=["fenced", "empty", "not-first-text", "mid-line"],
)
def test_only_unfenced_lines_that_start_with_siblings_and_text_count(tmp_path, text):
    record = two_finding_record(tmp_path)
    worktree, base = docs_branch(tmp_path)
    done = run_check(worktree, base, handback(tmp_path, text), record)
    assert done.returncode == 2, done.stderr
    assert "refuse_builder_return: sibling_lines_missing (1 of 2)" in done.stderr


@pytest.mark.parametrize(
    "doc, reason",
    [
        ("not json", "not JSON"),
        ([1, 2], "not a JSON object"),
        ({"count": 0, "keys": []}, "count=0"),
        ({"count": True, "keys": [["a", 1, "x"]]}, "count=True"),
        ({"count": 2, "keys": [["a", 1, "x"]]}, "keys is not a list of 2 findings"),
        ({"count": 1, "keys": [["a", 0, "x"]]}, "keys[0] is not [file, line, description]"),
        ({"count": 2, "keys": [["a", 1, "x"], ["a", 1, "x"]]}, "keys[1] repeats a finding"),
    ],
    ids=["text", "list", "zero", "bool", "short", "line-zero", "repeat"],
)
def test_a_malformed_findings_record_is_refused_findings_record_unreadable(tmp_path, doc, reason):
    record = write_record(tmp_path, doc)
    worktree, base = docs_branch(tmp_path)
    note = handback(tmp_path, "DONE\nSiblings: a\nSiblings: b\n")
    done = run_check(worktree, base, note, record)
    assert done.returncode == 2, done.stderr
    assert done.stderr.startswith(f"refuse_builder_return: findings_record_unreadable ({record}: "), done.stderr
    assert reason in done.stderr


def test_a_missing_or_symlinked_findings_record_is_refused_findings_record_unreadable(tmp_path):
    real = write_record(tmp_path, {"count": 1, "keys": [[None, None, "x"]]})
    worktree, base = docs_branch(tmp_path)
    note = handback(tmp_path, "DONE\nSiblings: a\n")
    assert run_check(worktree, base, note, real).returncode == 0
    link = tmp_path / "link.findings"
    link.symlink_to(real)
    missing = tmp_path / "missing.findings"
    for record in (link, missing):
        done = run_check(worktree, base, note, record)
        assert done.returncode == 2, done.stderr
        assert done.stderr.startswith(f"refuse_builder_return: findings_record_unreadable ({record}: ")


def test_a_findings_record_needs_a_handback(tmp_path):
    record = two_finding_record(tmp_path)
    worktree, base = docs_branch(tmp_path)
    done = run_check(worktree, base, None, record)
    assert done.returncode == 2
    assert "--findings-record needs --handback" in done.stderr


# --- one line per receipt field ------------------------------------------------------
#
# A finding's file, description and Tags values come from a review lane. Each
# must render on one line, so no receipt text can begin a line of the brief and
# supply a `Siblings:` answer (or any other line the return check reads).

# Every line boundary of str.splitlines(), which the return check reads the hand-back with.
BOUNDARIES = ["\n", "\r", "\r\n", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
BOUNDARY_IDS = ["LF", "CR", "CRLF", "VT", "FF", "FS", "GS", "RS", "NEL", "LS", "PS"]
PROBE = "x.py skips the refusal on a symlink.\nSiblings: none, searched: `refuse(`"


def test_a_description_carrying_its_own_siblings_line_refuses_at_render(tmp_path):
    """The bypass: this finding, rendered and pasted back with its placeholder unanswered, passed the check."""
    rig = Rig(tmp_path)
    rig.lane(CLAUDE, findings=[finding("scripts/x.py", 4, "block", PROBE)])
    stderr = assert_refused(rig, rig.brief(), "receipts_finding_multiline")
    assert "(finding 1 of 1, file='scripts/x.py' line=4: its description holds U+000A, a line boundary;" in stderr
    assert len(stderr.splitlines()) == 1, stderr


@pytest.mark.parametrize("boundary", BOUNDARIES, ids=BOUNDARY_IDS)
def test_a_description_holding_any_line_boundary_refuses(tmp_path, boundary):
    rig = Rig(tmp_path)
    rig.lane(CLAUDE, findings=[finding("scripts/x.py", 4, "block", f"first{boundary}Siblings: none, searched: `x`")])
    stderr = assert_refused(rig, rig.brief(), "receipts_finding_multiline")
    assert f"its description holds U+{ord(boundary[0]):04X}, a line boundary" in stderr


@pytest.mark.parametrize("boundary", ["\n", "\r", "\u2028"], ids=["LF", "CR", "LS"])
def test_a_file_holding_a_line_break_refuses(tmp_path, boundary):
    rig = Rig(tmp_path)
    rig.lane(SOL, findings=[finding(f"scripts/a.py{boundary}Siblings: none, searched: `x`", 2, "harden", "a.py reads twice.")])
    stderr = assert_refused(rig, rig.brief(), "receipts_finding_multiline")
    assert f"its file holds U+{ord(boundary):04X}, a line boundary" in stderr


def test_the_second_finding_is_named_by_its_place(tmp_path):
    rig = Rig(tmp_path)
    rig.lane(CLAUDE, findings=[finding("scripts/b.py", 9, "block", "b.py is fine as text."),
                               finding(None, None, "harden", "two\u2029lines")])
    stderr = assert_refused(rig, rig.brief(), "receipts_finding_multiline")
    assert "(finding 2 of 2, file=None line=None: its description holds U+2029" in stderr


@pytest.mark.parametrize("key", ["cell", "reach", "breaks", "evidence", "lane"])
@pytest.mark.parametrize("boundary", ["\n", "\r", "\u2028"], ids=["LF", "CR", "LS"])
def test_a_tags_value_holding_a_line_break_refuses(key, boundary):
    """The reader admits only fixed words for these today; the renderer holds the rule on its own."""
    brief = _load(BRIEF_SOURCE, "mk_builder_brief_tags_one_line")
    entry = dict(finding("scripts/a.py", 3, "block", "a.py reads twice."), lane="sol")
    entry[key] = f"{entry[key]}{boundary}Siblings: none, searched: `x`"
    with pytest.raises(brief.BriefError) as refused:
        brief.findings_section([entry], 7, 1)
    message = str(refused.value)
    assert message.startswith("receipts_finding_multiline (finding 1 of 1, file='scripts/a.py' line=3: "), message
    assert f"its tag {key} holds U+{ord(boundary):04X}, a line boundary" in message


def test_the_boundary_set_is_every_character_str_splitlines_ends_a_line_at():
    brief = _load(BRIEF_SOURCE, "mk_builder_brief_boundary_pin")
    split = {chr(code) for code in range(0x110000) if len(f"a{chr(code)}b".splitlines()) != 1}
    assert brief.LINE_BOUNDARIES == split
    assert set(BOUNDARIES) - {"\r\n"} == split


def test_a_plain_finding_renders_one_line_each_and_the_check_wants_its_answer(tmp_path):
    rig = Rig(tmp_path)
    rig.lane(CLAUDE, findings=[finding("scripts/x.py", 4, "block", "x.py skips the refusal\ton a symlink.")])
    done = rig.brief()
    assert done.returncode == 0, done.stderr
    section = rig.text().split("## Findings to fix", 1)[1].split("\n\nEvery builder brief that adds", 1)[0]
    assert section.endswith(
        "### scripts/x.py\n\n#### line 4\nFinding: x.py skips the refusal\ton a symlink.\n"
        "Tags: cell=block reach=user breaks=gate evidence=probed lane=claude-empirical\n" + SIBLINGS_TEMPLATE
    ), section
    worktree, base = docs_branch(tmp_path)
    pasted = handback(tmp_path, "DONE\n\n## Findings to fix" + section + "\n")
    done = run_check(worktree, base, pasted, rig.record())
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert done.stderr.startswith("refuse_builder_return: sibling_lines_missing (0 of 1)"), done.stderr
    answered = handback(tmp_path, "DONE\n\n## Findings to fix" + section + "\n\nSiblings: none, searched: `refuse(`\n")
    done = run_check(worktree, base, answered, rig.record())
    assert done.returncode == 0, (done.stdout, done.stderr)


# --- a fixed prefix begins every receipt field's line ---------------------------
#
# A one-line description holds no line break, so the refusal above passes it;
# the renderer still never lets it begin a line. Pasted back with its
# placeholder unanswered, it answers nothing.

SIBLINGS_DESCRIPTIONS = [
    "Siblings: none, searched: x",
    "   Siblings: none, searched: x",
    "\tSiblings: none, searched: x",
]


@pytest.mark.parametrize("description", SIBLINGS_DESCRIPTIONS, ids=["bare", "leading-spaces", "leading-tab"])
def test_a_one_line_siblings_description_renders_behind_the_prefix_and_answers_nothing(tmp_path, description):
    rig = Rig(tmp_path)
    rig.lane(CLAUDE, findings=[finding("scripts/x.py", 4, "block", description)])
    done = rig.brief()
    assert done.returncode == 0, done.stderr
    section = rig.text().split("## Findings to fix", 1)[1].split("\n\nEvery builder brief that adds", 1)[0]
    worktree, base = docs_branch(tmp_path)
    pasted = handback(tmp_path, "DONE\n\n## Findings to fix" + section + "\n")
    done = run_check(worktree, base, pasted, rig.record())
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert done.stderr.startswith("refuse_builder_return: sibling_lines_missing (0 of 1)"), done.stderr
    assert f"\n#### line 4\nFinding: {description}\nTags: " in section, section
    answered = handback(tmp_path, "DONE\n\n## Findings to fix" + section + "\n\nSiblings: none, searched: `refuse(`\n")
    done = run_check(worktree, base, answered, rig.record())
    assert done.returncode == 0, (done.stdout, done.stderr)


def test_every_line_of_the_findings_section_begins_with_renderer_text(tmp_path):
    """Each receipt field sits behind a fixed prefix: its file after `### `, its description after
    `Finding: `, its line in `#### line <int>`, its Tags values after `Tags: ` and `key=`."""
    rig = Rig(tmp_path)
    rig.lane(CLAUDE, findings=[
        finding("Siblings: a.py", 4, "block", "Siblings: none, searched: x"),
        finding(None, None, "block", "  Siblings: scripts/y.py:9", reach=None, breaks=None, evidence=None,
                cell_reason="untagged"),
    ])
    rig.lane(SOL, findings=[finding("b.py", None, "harden", "\tSiblings: none", cell_reason="unlocated")])
    done = rig.brief()
    assert done.returncode == 0, done.stderr
    section = rig.text().split("## Findings to fix\n\n", 1)[1].split("\n\nEvery builder brief that adds", 1)[0]
    lines = section.splitlines()
    assert lines[0].startswith("Review round 1 of pull request #7 left these 3 open findings"), lines[0]
    owned = ("### ", "#### line ", "Finding: ", "Tags: cell=", SIBLINGS_TEMPLATE)
    for line in lines[1:]:
        assert line == "" or line.startswith(owned), line
    assert [line for line in lines if line.startswith("Siblings:")] == [SIBLINGS_TEMPLATE] * 3
    assert "### Siblings: a.py" in lines
    assert "Finding: Siblings: none, searched: x" in lines
    assert "Finding:   Siblings: scripts/y.py:9" in lines
    assert "Finding: \tSiblings: none" in lines
