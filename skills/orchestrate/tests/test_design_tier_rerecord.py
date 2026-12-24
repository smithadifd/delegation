"""Explicit, authenticated design amendment publication in the dispatch scratch."""
from __future__ import annotations

import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from test_design_tier import (
    DT, INDEX_RECEIPT, Rig, _load, pass_line, receipt_rig, reparse_of, row_text,
)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def link(path: Path) -> dict:
    return {"receipt": f"{path.parent.name}/{path.name}",
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def amendment(rig: Rig, *, old_tier="DESIGN-TIER: 2", lane="sol", **change):
    old = row_text(old_tier, extra=pass_line(directory=f"diff-{lane}-r1"))
    first = rig.receipt(old, directory=f"diff-{lane}-r1", counts_toward_cap=True, cap_rounds=1)
    if lane == "claude-empirical":
        rig.grant(old)
    done = rig.gate(old)
    assert done.returncode == 0, done.stderr
    # Existing dispatch writes this holder record; rerecord must leave it alone.
    rig.record().with_suffix(".lock").write_text("pid=123 host=fixture started=2026-12-12T00:00:00Z\n")
    new = old.replace("two receipt files", "authenticated receipt files").replace(
        f"diff-{lane}-r1/", f"diff-{lane}-r2/")
    second = rig.receipt(new, directory=f"diff-{lane}-r2",
                         **{"prior_receipt": link(first), "counts_toward_cap": True, "cap_rounds": 2, **change})
    return old, new, first, second


def rerecord(rig: Rig, text: str):
    rig.rows.write_text(text)
    args = [sys.executable, "-I", str(rig.tree / "skills/orchestrate/design_tier.py"),
            "rerecord", "--row", "R1", "--row-lines", str(rig.rows), "--scratch", str(rig.scratch)]
    for root in rig.roots:
        args += ["--root", root]
    return subprocess.run(args, capture_output=True, text=True,
                          env={**receipt_rig.env(rig.tmp), "LEDGER_DB": rig.grants.db})


def snapshot(rig: Rig):
    return {str(p.relative_to(rig.scratch)): p.read_bytes()
            for p in rig.scratch.rglob("*") if p.is_file()}


def refused(rig: Rig, text: str, name: str):
    before = snapshot(rig)
    done = rerecord(rig, text)
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert done.stderr.startswith(name + ":"), done.stderr
    assert snapshot(rig) == before, "refusal changed scratch bytes or left a staging file"


def in_process(rig: Rig, monkeypatch):
    for key, value in receipt_rig.env(rig.tmp).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("LEDGER_DB", rig.grants.db)
    return _load("rerecord_tree", rig.tree / "skills/orchestrate/design_tier.py")


def test_rerecord_resolves_dispatch_deadlock_without_rewriting_history(rig: Rig):
    old, new, first, second = amendment(rig)
    amended_old_line = new.replace("diff-sol-r2/", "diff-sol-r1/")
    rig.refused(amended_old_line, "design_pass_stale", round_n="1")
    rig.refused(amended_old_line, "design_pass_superseded", round_n="2")
    rig.refused(new, "design_record_mismatch", round_n="2")
    rig.adopt_refused(new, "design_adopt_record_exists")
    before = snapshot(rig)
    done = rerecord(rig, new)
    assert done.returncode == 0, done.stderr
    record = DT.read_record(rig.record(), "R1")
    assert record.rel_path.endswith("diff-sol-r2/review-run.json")
    assert record.digest == DT.scope_digest(new)
    assert record.tier == 2
    assert {k: v for k, v in snapshot(rig).items() if k != "dispatch/R1.design"} == {
        k: v for k, v in before.items() if k != "dispatch/R1.design"}
    assert first.exists() and second.exists()
    for round_n in ("1", "2"):
        passed = rig.gate(new, round_n=round_n)
        assert passed.returncode == 0, passed.stderr
    refused(rig, new, "design_pass_not_newer")


def test_rerecord_refuses_lower_tier_before_assessing_floor(rig: Rig):
    old = row_text("DESIGN-TIER: 3", extra=pass_line())
    first = rig.receipt(old, files=("designs/R1/design.md", "designs/R1/READY.md"),
                        counts_toward_cap=True, cap_rounds=1)
    assert rig.gate(old).returncode == 0
    rig.record().with_suffix(".lock").touch()
    new = old.replace("DESIGN-TIER: 3", "DESIGN-TIER: 1").replace("diff-sol-r1/", "diff-sol-r2/")
    rig.receipt(new, directory="diff-sol-r2", prior_receipt=link(first),
                counts_toward_cap=True, cap_rounds=2)
    refused(rig, new, "design_tier_below_record")


@pytest.mark.parametrize("change", [
    {"verdict": "changes_requested", "severity_rubric": "v2", "findings": []},
    {"verdict": "rejected"}, {"open_bugs": 1}, {"failure": {"reason": "failed"}},
])
def test_rerecord_requires_strict_approval(rig: Rig, change):
    _, new, _, _ = amendment(rig, **change)
    refused(rig, new, "design_pass_not_approved")


@pytest.mark.parametrize("change", [
    {"counts_toward_cap": False}, {"counts_toward_cap": None},
    {"counts_toward_cap": 1}, {"cap_rounds": 1}, {"cap_rounds": True},
    {"cap_rounds": None}, {"uncounted_reason": "update_branch_only"},
])
def test_rerecord_requires_counted_consistent_cap(rig: Rig, change):
    _, new, _, _ = amendment(rig, **change)
    refused(rig, new, "design_pass_count_invalid")


@pytest.mark.parametrize("prior", [None, {}, {"receipt": "diff-sol-r1/review-run.json", "sha256": "0" * 64},
                                     {"receipt": "../diff-sol-r1/review-run.json", "sha256": "0" * 64}])
def test_rerecord_requires_authenticated_chain(rig: Rig, prior):
    _, new, _, _ = amendment(rig, prior_receipt=prior)
    refused(rig, new, "design_pass_chain_broken")


@pytest.mark.parametrize("field,value,reason", [
    ("design_row", "R2", "design_pass_row_mismatch"),
    ("design_scope_sha256", "0" * 64, "design_pass_stale"),
    ("round", 3, "design_pass_chain_broken"),
])
def test_rerecord_checks_current_row_scope_and_round(rig: Rig, field, value, reason):
    _, new, _, _ = amendment(rig, **{field: value})
    refused(rig, new, reason)


@pytest.mark.parametrize("round_n", [1, 2])
def test_rerecord_rejects_equal_or_older_round_before_successor_scan(rig: Rig, round_n):
    _, new, _, _ = amendment(rig)
    assert rerecord(rig, new).returncode == 0
    candidate = new.replace("diff-sol-r2/", f"diff-sol-r{round_n}/")
    refused(rig, candidate, "design_pass_not_newer")


def test_rerecord_uses_dispatch_lock_without_overwriting_holder(rig: Rig):
    _, new, _, _ = amendment(rig)
    with rig.record().with_suffix(".lock").open("r+") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        refused(rig, new, "design_record_busy")
    assert rerecord(rig, new).returncode == 0


def test_rerecord_refuses_concurrently_changed_record(rig: Rig, monkeypatch):
    _, new, _, _ = amendment(rig)
    module = in_process(rig, monkeypatch)
    original = rig.record().read_bytes()
    changed = original.replace(b"\ttier\t2", b"\ttier\t3")
    check = module.check_receipt

    def concurrent_writer(*args, **kwargs):
        result = check(*args, **kwargs)
        rig.record().write_bytes(changed)
        return result

    monkeypatch.setattr(module, "check_receipt", concurrent_writer)
    rig.rows.write_text(new)
    with pytest.raises(module.Refused, match="^design_record_changed:"):
        module.rerecord("R1", rig.rows, rig.scratch, rig.roots)
    assert rig.record().read_bytes() == changed, "rerecord overwrote a concurrent writer"
    assert sorted(p.name for p in rig.record().parent.iterdir()) == ["R1.design", "R1.lock"]


def test_rerecord_failed_replace_removes_stage_and_can_retry(rig: Rig, monkeypatch):
    _, new, _, _ = amendment(rig)
    module = in_process(rig, monkeypatch)
    before = snapshot(rig)

    def failed_replace(*args, **kwargs):
        raise OSError("injected replace failure")

    monkeypatch.setattr(module.os, "replace", failed_replace)
    rig.rows.write_text(new)
    with pytest.raises(module.Refused, match="^design_record_unwritable:"):
        module.rerecord("R1", rig.rows, rig.scratch, rig.roots)
    assert snapshot(rig) == before, "failed replace left staged bytes"
    monkeypatch.undo()
    assert rerecord(rig, new).returncode == 0


def test_rerecord_keeps_owed_pass_and_refuses_changed_scope_grant(rig: Rig):
    old, new, _, _ = amendment(rig, lane="claude-empirical")
    refused(rig, new, "design_exception_stale")
    # Same-scope amendment must preserve the recorded debt and deciding event.
    same = old.replace("diff-claude-empirical-r1/", "diff-claude-empirical-r2/")
    first = rig.store() / "diff-claude-empirical-r1/review-run.json"
    rig.receipt(same, directory="diff-claude-empirical-r2", prior_receipt=link(first),
                counts_toward_cap=True, cap_rounds=2)
    owed = DT.read_record(rig.record(), "R1").owed
    assert owed is not None
    done = rerecord(rig, same)
    assert done.returncode == 0, done.stderr
    assert DT.read_record(rig.record(), "R1").owed == owed


def test_rerecord_walks_every_round_back_to_active_pass(rig: Rig):
    _, new, first, second = amendment(rig)
    third_text = new.replace("diff-sol-r2/", "diff-sol-r3/")
    rig.receipt(third_text, directory="diff-sol-r3", prior_receipt=link(second),
                counts_toward_cap=True, cap_rounds=3)
    refused(rig, new, "design_pass_superseded")
    done = rerecord(rig, third_text)
    assert done.returncode == 0, done.stderr
    assert first.exists()
    assert rig.gate(third_text, round_n="2").returncode == 0


def test_rerecord_refuses_skipped_round(rig: Rig):
    _, new, first, _ = amendment(rig)
    third_text = new.replace("diff-sol-r2/", "diff-sol-r3/")
    rig.receipt(third_text, directory="diff-sol-r3", prior_receipt=link(first),
                counts_toward_cap=True, cap_rounds=3)
    refused(rig, third_text, "design_pass_chain_broken")


@pytest.mark.parametrize("change", [
    {"design_row": "R2"}, {"lane": "codex"}, {"round": 1},
    {"cap_rounds": 1}, {"counts_toward_cap": "yes"},
])
def test_rerecord_validates_intermediate_rounds(rig: Rig, change):
    _, new, first, _ = amendment(rig)
    second = rig.receipt(new, directory="diff-sol-r2", prior_receipt=link(first),
                         **{"counts_toward_cap": True, "cap_rounds": 2, **change})
    third = new.replace("diff-sol-r2/", "diff-sol-r3/")
    rig.receipt(third, directory="diff-sol-r3", prior_receipt=link(second),
                counts_toward_cap=True, cap_rounds=3)
    reason = "design_pass_count_invalid" if set(change) & {"cap_rounds", "counts_toward_cap"} else "design_pass_chain_broken"
    refused(rig, third, reason)


@pytest.mark.parametrize("other", ["store", "lane", "fork"])
def test_rerecord_chain_must_reach_active_pass_in_same_store_and_lane(rig: Rig, other):
    _, new, first, _ = amendment(rig)
    if other == "store":
        new = new.replace("design/R1/review/", "design/R2/review/")
        rig.receipt(new, directory="diff-sol-r2", row="R2", design_row="R1",
                    prior_receipt=link(first), counts_toward_cap=True, cap_rounds=2)
    elif other == "lane":
        new = new.replace("diff-sol-r2/", "diff-codex-r2/")
        rig.receipt(new, directory="diff-codex-r2", prior_receipt=link(first),
                    counts_toward_cap=True, cap_rounds=2)
    else:
        fork = rig.receipt(new, directory="diff-codex-r1", lane="sol")
        rig.receipt(new, directory="diff-sol-r2", prior_receipt=link(fork),
                    counts_toward_cap=True, cap_rounds=2)
    refused(rig, new, "design_pass_chain_broken")


def test_rerecord_requires_existing_record(rig: Rig):
    text = row_text(extra=pass_line())
    refused(rig, text, "design_record_missing")


@pytest.mark.parametrize("body", ["bad\n", "design/R1/review/receipts/diff-sol-r1/review-run.json\t" + "a" * 64 + "\ttier\t4\n"])
def test_rerecord_refuses_unreadable_record_grammar(rig: Rig, body):
    _, new, _, _ = amendment(rig)
    rig.record().write_text(body)
    reason = "design_record_tier_malformed" if "\ttier\t4" in body else "design_record_malformed"
    refused(rig, new, reason)


def test_rerecord_never_upgrades_exception_record(rig: Rig):
    _, new, _, _ = amendment(rig)
    token = rig.grant(new)
    rig.record().write_text(f"-\t{DT.scope_digest(new)}\ttier\t2\tdesign-grant\t{token}\n")
    refused(rig, new, "design_record_mismatch")


def test_rerecord_refuses_unconfined_record(rig: Rig):
    _, new, _, _ = amendment(rig)
    rig.roots.append(str(rig.scratch))
    refused(rig, new, "design_record_unconfined")


def test_rerecord_can_raise_tier_but_requires_ready(rig: Rig):
    _, new, first, _ = amendment(rig)
    new = new.replace("DESIGN-TIER: 2", "DESIGN-TIER: 3")
    rig.receipt(new, directory="diff-sol-r2", prior_receipt=link(first),
                counts_toward_cap=True, cap_rounds=2)
    refused(rig, new, "design_pass_no_ready")
    rig.receipt(new, directory="diff-sol-r2", prior_receipt=link(first),
                files=("designs/R1/design.md", "designs/R1/READY.md"),
                counts_toward_cap=True, cap_rounds=2)
    done = rerecord(rig, new)
    assert done.returncode == 0, done.stderr
    assert DT.read_record(rig.record(), "R1").tier == 3


def test_rerecord_refuses_lock_replaced_during_validation(rig: Rig, monkeypatch):
    _, new, _, _ = amendment(rig)
    module = in_process(rig, monkeypatch)
    check = module.check_receipt
    before = rig.record().read_bytes()
    lock = rig.record().with_suffix(".lock")

    def replace_lock(*args, **kwargs):
        result = check(*args, **kwargs)
        lock.rename(lock.with_suffix(".held"))
        lock.write_text("another lock\n")
        return result

    monkeypatch.setattr(module, "check_receipt", replace_lock)
    rig.rows.write_text(new)
    with pytest.raises(module.Refused, match="^design_record_busy:"):
        module.rerecord("R1", rig.rows, rig.scratch, rig.roots)
    assert rig.record().read_bytes() == before


def test_rerecord_authenticates_intermediate_link_bytes(rig: Rig):
    _, new, _, second = amendment(rig)
    third = new.replace("diff-sol-r2/", "diff-sol-r3/")
    pointer = {**link(second), "sha256": "0" * 64}
    rig.receipt(third, directory="diff-sol-r3", prior_receipt=pointer,
                counts_toward_cap=True, cap_rounds=3)
    refused(rig, third, "design_pass_chain_broken")


def test_rerecord_missing_dispatch_lock_refuses_without_creating_one(rig: Rig):
    old = row_text(extra=pass_line())
    first = rig.receipt(old, counts_toward_cap=True, cap_rounds=1)
    assert rig.adopt(old).returncode == 0
    new = old.replace("diff-sol-r1/", "diff-sol-r2/")
    rig.receipt(new, directory="diff-sol-r2", prior_receipt=link(first),
                counts_toward_cap=True, cap_rounds=2)
    refused(rig, new, "design_record_busy")


def sibling(source: Path, directory: str, **changes) -> Path:
    """Publish a sibling through the runner's index writer, keeping its source."""
    document = {**json.loads(source.read_bytes()), **changes}
    body = json.dumps(document, indent=2) + "\n"
    path = source.parent.parent / directory / source.name
    path.parent.mkdir()
    path.write_text(body, encoding="utf-8")
    INDEX_RECEIPT(source.parent.parent / "review-run.index", body,
                  f"{path.parent.name}/{path.name}", reviewed_head=document["reviewed_head"],
                  lane=document["lane"], round_number=document["round"],
                  pr_number="-", patch_sha256=None)
    return path


def settled(source: Path, directory: str) -> Path:
    # A settlement of an adjudication sits beside the original, not the adjudication.
    return sibling(source, f"{directory}-settled", settled_from=link(source),
                   settled_by="fixture",
                   settle_reason="Verified the current reading without changing findings.",
                   settled_at="2026-12-12T00:00:00Z")


def test_rerecord_refuses_a_block_the_renderer_refuses(rig: Rig):
    _, new, first, _ = amendment(rig)
    new = new.replace("- Fail-closed default: a missing or stale receipt refuses the merge.\n", "")
    rig.receipt(new, directory="diff-sol-r2", prior_receipt=link(first),
                counts_toward_cap=True, cap_rounds=2)
    refused(rig, new, "design_block_incomplete")


def test_rerecord_requires_the_current_settled_chain_pointer(rig: Rig):
    _, new, first, _ = amendment(rig)
    second = rig.receipt(new, directory="diff-sol-r2", prior_receipt=link(first),
                         counts_toward_cap=True, cap_rounds=2, reconcile_base="a" * 40,
                         cells={"block": 0, "harden": 0, "nit": 0}, findings=[])
    current = settled(second, "diff-sol-r2")
    third = new.replace("diff-sol-r2/", "diff-sol-r3/")
    rig.receipt(third, directory="diff-sol-r3", prior_receipt=link(second),
                counts_toward_cap=True, cap_rounds=3)
    refused(rig, third, "design_pass_chain_broken")
    rig.receipt(third, directory="diff-sol-r3", prior_receipt=link(current),
                counts_toward_cap=True, cap_rounds=3)
    before = snapshot(rig)
    done = rerecord(rig, third)
    assert done.returncode == 0, done.stderr
    assert snapshot(rig) == {**before, "dispatch/R1.design": rig.record().read_bytes()}
    assert DT.read_record(rig.record(), "R1").rel_path.endswith("diff-sol-r3/review-run.json")


def test_rerecord_resolves_the_active_pass_to_its_reparse(rig: Rig):
    old, new, _, _ = amendment(rig)
    rig.receipt(old, counts_toward_cap=True, cap_rounds=1, result_sha256="1" * 64)
    current = reparse_of(rig, "diff-sol-r1")
    rig.receipt(new, directory="diff-sol-r2", prior_receipt=link(current),
                counts_toward_cap=True, cap_rounds=2)
    before = snapshot(rig)
    done = rerecord(rig, new)
    assert done.returncode == 0, done.stderr
    assert snapshot(rig) == {**before, "dispatch/R1.design": rig.record().read_bytes()}
    assert DT.read_record(rig.record(), "R1").rel_path.endswith("diff-sol-r2/review-run.json")
    assert rig.gate(new, round_n="2").returncode == 0


@pytest.mark.parametrize("pointer", ["original", "adjudication"])
def test_rerecord_refuses_an_adjudicated_or_settled_chain_reading(rig: Rig, pointer):
    _, new, first, _ = amendment(rig)
    second = rig.receipt(new, directory="diff-sol-r2", prior_receipt=link(first),
                         counts_toward_cap=True, cap_rounds=2, verdict="unparseable",
                         reconcile_base="a" * 40,
                         cells={"block": 0, "harden": 0, "nit": 0}, findings=[])
    adjudicated = sibling(second, "diff-sol-r2-adjudicated", adjudicated_from=link(second),
                           adjudicated_by="fixture", adjudication_reason="Read the lane output.",
                           verdict="approved")
    stale = second if pointer == "original" else adjudicated
    current = adjudicated if pointer == "original" else settled(adjudicated, "diff-sol-r2")
    third = new.replace("diff-sol-r2/", "diff-sol-r3/")
    rig.receipt(third, directory="diff-sol-r3", prior_receipt=link(stale),
                counts_toward_cap=True, cap_rounds=3)
    refused(rig, third, "design_pass_chain_broken")
    rig.receipt(third, directory="diff-sol-r3", prior_receipt=link(current),
                counts_toward_cap=True, cap_rounds=3)
    done = rerecord(rig, third)
    assert done.returncode == 0, done.stderr
    assert DT.read_record(rig.record(), "R1").rel_path.endswith("diff-sol-r3/review-run.json")
