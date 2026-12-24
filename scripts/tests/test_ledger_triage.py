"""Tests for scripts/ledger-triage.py.

No network and no live ledger: pull requests come from a fixture JSON file (the
roadmap status probe's ``--prs-file`` input) or the injectable fetcher, and every
ledger is a database built under tmp_path.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ledger-triage.py"
PROBE_SCRIPT = ROOT / "scripts" / "roadmap-status-probe.py"
LIVE_STATE = Path.home() / ".local" / "state" / "ledger"

_spec = importlib.util.spec_from_file_location("ledger_triage", SCRIPT)
mod = importlib.util.module_from_spec(_spec)
sys.modules["ledger_triage"] = mod
_spec.loader.exec_module(mod)
mod.probe._grammar()  # puts skills/_lib on sys.path

from ledger import store  # noqa: E402

MERGED = "2026-11-01T00:00:00Z"
TOOLKIT = "smithadifd/claude-toolkit"
FOUNDRY = "smithadifd/foundry"
SLUGS = [f"smithadifd/{name}" for name in mod.probe.DEFAULT_REPOS]


# --- builders ---------------------------------------------------------------------


class Fixture:
    """A ledger under tmp_path, built through the store's own append (fixtures only)."""

    def __init__(self, tmp_path, name="ledger.db", live=True):
        db = tmp_path / name
        assert str(db.resolve()).startswith(str(tmp_path.resolve())), f"database outside tmp_path: {db}"
        assert not str(db.resolve()).startswith(str(LIVE_STATE.resolve())), f"live ledger: {db}"
        self.db = db
        self.lg = store.open_ledger(db)
        self.n = 0
        if live:  # every fixture has one open initiative unless it asks for none
            self.initiative("LIVE-1")

    def _append(self, kind, payload, item_id):
        self.n += 1
        return self.lg.append(kind=kind, payload=payload, item_id=item_id,
                              idempotency_key=f"fx-{self.n}")

    def ticket(self, item_id, title=None, status=None, target=None):
        payload = {"type": "ticket", "title": title or f"title of {item_id}"}
        if status:
            payload["status"] = status
        if target:
            payload["target_repo"] = target
        self._append("item.created", payload, item_id)
        return item_id

    def initiative(self, item_id, status=None):
        payload = {"type": "initiative", "title": f"initiative {item_id}"}
        if status:
            payload["status"] = status
        self._append("item.created", payload, item_id)
        return item_id

    def other(self, item_id, kind):
        self._append("item.created", {"type": kind, "title": f"{kind} {item_id}"}, item_id)

    def state(self, item_id, status):
        self._append("item.state", {"status": status}, item_id)

    def link(self, item_id, rel, target):
        return self._append("item.linked", {"rel": rel, "target": target}, item_id)

    def note(self, item_id, text):
        self._append("item.note", {"text": text}, item_id)

    def close(self):
        self.lg.close()
        return self.db


def pr(number, title, body="", repo=TOOLKIT, merged=MERGED, **extra):
    record = {"number": number, "title": title, "body": body, "mergedAt": merged}
    record.update(extra)
    return repo, record


def prs_file(tmp_path, *prs, name="prs.json"):
    data = {slug: [] for slug in SLUGS}
    for repo, record in prs:
        data[repo].append(record)
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def triage(capsys, tmp_path, db, prs=(), *extra, out=None, prs_name="prs.json"):
    argv = ["--ledger-db", str(db), "--prs-file", str(prs_file(tmp_path, *prs, name=prs_name))]
    if out is not None:
        argv += ["--out", str(out)]
    argv += list(extra)
    code = mod.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def read_tsv(path):
    lines = path.read_text(encoding="utf-8").split("\n")
    assert lines[-1] == ""
    assert lines[0] == "\t".join(mod.TSV_HEADER)
    out = {}
    for line in lines[1:-1]:
        cells = line.split("\t")
        assert len(cells) == 6, line
        out[cells[0]] = {"status": cells[1], "cls": int(cells[2]), "name": cells[3],
                         "title": cells[4], "evidence": cells[5]}
    return out


def classes(capsys, tmp_path, db, prs=(), *extra):
    out = tmp_path / "out.tsv"
    if out.exists():
        out.unlink()
    code, stdout, stderr = triage(capsys, tmp_path, db, prs, *extra, out=out)
    assert code == 0, stderr
    return {ident: row["cls"] for ident, row in read_tsv(out).items()}


def refused_with(capsys, argv, name, fetch=None):
    code = mod.main(argv, fetch=fetch)
    captured = capsys.readouterr()
    assert code == 2, captured
    assert captured.out == ""
    lines = captured.err.splitlines()
    assert len(lines) == 1, captured.err
    assert lines[0].startswith(f"ledger-triage: refused {name}: "), lines[0]
    return lines[0]


def world(tmp_path):
    """One open ticket per class, plus the items they point at."""
    fx = Fixture(tmp_path)
    fx.initiative("OLD-1", status="closed")
    fx.ticket("rm-QD1")  # done: a merged PR names it
    fx.ticket("rm-QK1")  # kept by the duplicate; backlog itself
    fx.ticket("rm-QS1")  # duplicate of rm-QK1
    fx.link("rm-QS1", "duplicate-of", "rm-QK1")
    fx.ticket("rm-QL1")  # live
    fx.link("rm-QL1", "child-of", "LIVE-1")
    fx.ticket("rm-QB1")  # backlog
    fx.ticket("rm-QC1")  # cannot tell
    fx.note("rm-QC1", "this may have been superseded at some point")
    return fx.close()


WORLD_PRS = (pr(11, "feat(x): finish QD1 for good"),)


# --- one item per class -----------------------------------------------------------


def test_one_item_per_class_with_evidence(capsys, tmp_path):
    db = world(tmp_path)
    out = tmp_path / "out.tsv"
    code, stdout, stderr = triage(capsys, tmp_path, db, WORLD_PRS, out=out)
    assert code == 0, stderr
    rows = read_tsv(out)
    assert {i: r["cls"] for i, r in rows.items()} == {
        "rm-QD1": 1, "rm-QK1": 3, "rm-QS1": 4, "rm-QL1": 2, "rm-QB1": 3, "rm-QC1": 5}
    assert "merged PR smithadifd/claude-toolkit#11 names it in the title" in rows["rm-QD1"]["evidence"]
    assert "a duplicate-of link" in rows["rm-QS1"]["evidence"]
    assert "rm-QK1 (ticket, open)" in rows["rm-QS1"]["evidence"]
    assert "under live initiative: child-of rm-QL1 > LIVE-1" in rows["rm-QL1"]["evidence"]
    assert "no merged PR names it in a title, and it is under no live initiative" in rows["rm-QB1"]["evidence"]
    assert rows["rm-QC1"]["evidence"].startswith("note_near_miss: ")
    assert [rows[i]["name"] for i in ("rm-QD1", "rm-QL1", "rm-QB1", "rm-QS1", "rm-QC1")] == [
        "done-not-closed", "live", "backlog", "superseded-or-duplicate", "cannot-tell"]
    # the same rows, with their evidence, are on stdout
    assert "- rm-QD1 [open] title of rm-QD1 :: merged PR smithadifd/claude-toolkit#11" in stdout
    assert "- rm-QC1 [open] title of rm-QC1 :: note_near_miss" in stdout


def test_stdout_report_shape(capsys, tmp_path):
    db = world(tmp_path)
    code, stdout, stderr = triage(capsys, tmp_path, db, WORLD_PRS)
    assert code == 0 and stderr == ""
    lines = stdout.splitlines()
    assert lines[0] == "ledger-triage: 6 non-closed ticket items (6 open, 0 claimed, 0 blocked)"
    assert lines[1].startswith("PR source: prs-file ")
    assert "1 merged records used, 0 set aside as not merged" in lines[1]
    assert lines[2] == "initiative set used: ledger open initiatives, 1: LIVE-1"
    table = lines[lines.index("class  name                     count") + 1:][:6]
    assert [row.split() for row in table] == [
        ["1", "done-not-closed", "1"], ["2", "live", "1"], ["3", "backlog", "2"],
        ["4", "superseded-or-duplicate", "1"], ["5", "cannot-tell", "1"], ["total", "6"]]
    assert "## class 5 cannot-tell: all 1" in lines
    assert "## class 1 done-not-closed: sample of 1 of 1 (seed 0)" in lines


# --- class 1: the pull request ------------------------------------------------------


def test_open_or_unmerged_pull_request_is_not_evidence(capsys, tmp_path):
    fx = Fixture(tmp_path)
    for ident in ("rm-QO1", "rm-QO2", "rm-QO3", "rm-QO4", "rm-QO5", "rm-QM1"):
        fx.ticket(ident)
    db = fx.close()
    prs = (
        pr(1, "feat: QO1", state="OPEN", mergedAt=None),
        pr(2, "feat: QO2", state="CLOSED", mergedAt=None),
        pr(3, "feat: QO3", state="OPEN", merged=MERGED),  # a merge time cannot rescue an OPEN state
        pr(4, "feat: QO4", state="merged"),  # not exactly MERGED
        pr(5, "feat: QO5", merged=None),  # no state field, no merge time
        pr(6, "feat: QM1", state="MERGED"),
    )
    assert classes(capsys, tmp_path, db, prs) == {
        "rm-QO1": 3, "rm-QO2": 3, "rm-QO3": 3, "rm-QO4": 3, "rm-QO5": 3, "rm-QM1": 1}
    code, stdout, _ = triage(capsys, tmp_path, db, prs)
    assert "1 merged records used, 5 set aside as not merged" in stdout


def test_id_matches_as_a_whole_token_only(capsys, tmp_path):
    fx = Fixture(tmp_path)
    for ident in ("rm-QX1", "rm-QX15", "rm-QX3", "rm-QX4", "rm-QX5", "rm-QX6"):
        fx.ticket(ident)
    db = fx.close()
    prs = (
        pr(1, "fix: handle QX15 properly"),  # names QX15, not QX1
        pr(2, "fix: caféQX3 handling"),
        pr(3, "fix: QX3a and QX4a"),
        pr(4, "fix: QX4-2 follow-up"),
        pr(5, "fix: QX5é accent"),
        pr(6, "fix: QX6é combining"),
    )
    assert classes(capsys, tmp_path, db, prs) == {
        "rm-QX1": 3, "rm-QX15": 1, "rm-QX3": 3, "rm-QX4": 3, "rm-QX5": 3, "rm-QX6": 3}


def test_rm_prefix_is_the_bare_id(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QR1")
    fx.ticket("QR2")
    db = fx.close()
    prs = (pr(1, "feat: finish QR1"), pr(2, "feat: finish rm-QR2"))
    assert classes(capsys, tmp_path, db, prs) == {"rm-QR1": 1, "QR2": 1}


def test_ids_with_no_roadmap_shape_cannot_be_named(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("it-1a2b3c4d5e6f")
    fx.ticket("rm-CI")  # a plain word, not a ticket id
    db = fx.close()
    prs = (pr(1, "feat: it-1a2b3c4d5e6f and CI changes"),)
    out = tmp_path / "o.tsv"
    code, _, err = triage(capsys, tmp_path, db, prs, out=out)
    assert code == 0, err
    rows = read_tsv(out)
    assert rows["it-1a2b3c4d5e6f"]["cls"] == 3 and rows["rm-CI"]["cls"] == 3
    assert "has no roadmap id shape, so no PR title can name it" in rows["rm-CI"]["evidence"]


def test_body_only_mention_is_not_class_1(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QY1")
    db = fx.close()
    out = tmp_path / "o.tsv"
    code, _, err = triage(capsys, tmp_path, db, (pr(1, "feat: something else", body="follow-up of QY1"),), out=out)
    assert code == 0, err
    row = read_tsv(out)["rm-QY1"]
    assert row["cls"] == 3
    assert "names it in the body only, a mention" in row["evidence"]


def test_filing_pull_request_is_not_evidence(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QF1")
    db = fx.close()
    out = tmp_path / "o.tsv"
    code, _, err = triage(capsys, tmp_path, db, (pr(1, "docs: file QF1 and QF2 as tickets"),), out=out)
    assert code == 0, err
    row = read_tsv(out)["rm-QF1"]
    assert row["cls"] == 3
    assert "filing PR smithadifd/claude-toolkit#1 names it and does not count" in row["evidence"]


def test_second_title_pull_request_is_counted(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QZ1")
    db = fx.close()
    out = tmp_path / "o.tsv"
    prs = (pr(1, "feat: QZ1 part one"), pr(2, "feat: QZ1 part two"))
    code, _, err = triage(capsys, tmp_path, db, prs, out=out)
    assert code == 0, err
    assert read_tsv(out)["rm-QZ1"]["evidence"].endswith("(+1 more)")


def test_foundry_pull_request_rules(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-FA1", target="foundry")  # a foundry PR with code: counts
    fx.ticket("rm-FB1", target="foundry")  # a foundry PR touching only roadmaps/: does not count
    fx.ticket("rm-FC1", target="claude-toolkit")  # another repo's ticket: a foundry PR does not count
    fx.ticket("rm-FD1")  # no target repo anywhere: cannot tell
    fx.ticket("rm-FE1", target="foundry")  # foundry PR with no files list: cannot tell
    fx.ticket("rm-FF1")  # target from the importer's note
    fx.note("rm-FF1", "AI-able: yes; target repo: smithadifd/foundry (docs); size: S; roadmap section: X")
    db = fx.close()
    prs = (
        pr(1, "feat: FA1 lands", repo=FOUNDRY, files=[{"path": "scripts/x.sh"}, {"path": "roadmaps/y.md"}]),
        pr(2, "docs(roadmaps): FB1 stamped", repo=FOUNDRY, files=[{"path": "roadmaps/y.md"}]),
        pr(3, "feat: FC1 lands", repo=FOUNDRY, files=[{"path": "scripts/x.sh"}]),
        pr(4, "feat: FD1 lands", repo=FOUNDRY, files=[{"path": "scripts/x.sh"}]),
        pr(5, "feat: FE1 lands", repo=FOUNDRY),
        pr(6, "feat: FF1 lands", repo=FOUNDRY, files=[{"path": "scripts/x.sh"}]),
    )
    out = tmp_path / "o.tsv"
    code, _, err = triage(capsys, tmp_path, db, prs, out=out)
    assert code == 0, err
    rows = read_tsv(out)
    assert {i: r["cls"] for i, r in rows.items()} == {
        "rm-FA1": 1, "rm-FB1": 3, "rm-FC1": 3, "rm-FD1": 5, "rm-FE1": 5, "rm-FF1": 1}
    assert "a foundry PR that touches only roadmaps/" in rows["rm-FB1"]["evidence"]
    assert "the item's target repo is claude-toolkit" in rows["rm-FC1"]["evidence"]
    assert rows["rm-FD1"]["evidence"].startswith("foundry_pr_unclear: ")
    assert "item names no target repo" in rows["rm-FD1"]["evidence"]
    assert rows["rm-FE1"]["evidence"].startswith("foundry_pr_unclear: ")
    assert "changed files are not known" in rows["rm-FE1"]["evidence"]


def test_unreadable_merge_time_is_cannot_tell(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QT1")
    db = fx.close()
    out = tmp_path / "o.tsv"
    code, _, err = triage(capsys, tmp_path, db, (pr(1, "feat: QT1", merged="yesterday"),), out=out)
    assert code == 0, err
    row = read_tsv(out)["rm-QT1"]
    assert row["cls"] == 5
    assert row["evidence"].startswith("merge_time_unreadable: ")


# --- class 4: superseded or duplicate -------------------------------------------------


def test_class_4_note_forms_and_near_misses(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QN0")  # the item every note names
    forms = {
        "rm-QN1": "Superseded by QN0.",
        "rm-QN2": "- **Status:** superseded by rm-QN0",
        "rm-QN3": "  > DUPLICATE OF QN0",
        "rm-QN4": "first line\nreplaced by\tQN0",
        "rm-QN5": "Folded into QN0, with the rest",
    }
    near = {
        "rm-QM1": "not superseded by QN0",  # mid-line
        "rm-QM2": "superseded by",  # no target
        "rm-QM3": "Superseded  by QN0",  # two spaces
        "rm-QM4": "see QN0: duplicate of it",  # mid-line
        "rm-QM5": "duplicate-of QN0",  # the link relation's spelling, not the form
    }
    unknown = {
        "rm-QU1": "superseded by the new flow",  # no such item
        "rm-QU2": "superseded by rm-QU2",  # itself
    }
    for table in (forms, near, unknown):
        for ident, text in table.items():
            fx.ticket(ident)
            fx.note(ident, text)
    db = fx.close()
    out = tmp_path / "o.tsv"
    code, _, err = triage(capsys, tmp_path, db, (), out=out)
    assert code == 0, err
    rows = read_tsv(out)
    for ident in forms:
        assert rows[ident]["cls"] == 4, (ident, rows[ident])
        assert "a note says it is replaced by rm-QN0 (ticket, open)" in rows[ident]["evidence"]
    for ident in near:
        assert rows[ident]["cls"] == 5, (ident, rows[ident])
        assert rows[ident]["evidence"].startswith("note_near_miss: "), rows[ident]
    for ident in unknown:
        assert rows[ident]["cls"] == 5, (ident, rows[ident])
        assert rows[ident]["evidence"].startswith("supersession_target_unknown: "), rows[ident]
    assert rows["rm-QN0"]["cls"] == 3


def test_class_4_same_id_under_a_second_item(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QW1")
    fx.ticket("QW1")  # the bare twin of the roadmap's own item
    fx.ticket("rm-QW2", status="closed")
    fx.ticket("QW2")  # the twin of a closed item
    db = fx.close()
    out = tmp_path / "o.tsv"
    code, _, err = triage(capsys, tmp_path, db, (), out=out)
    assert code == 0, err
    rows = read_tsv(out)
    assert set(rows) == {"rm-QW1", "QW1", "QW2"}
    assert rows["rm-QW1"]["cls"] == 3
    assert rows["QW1"]["cls"] == 4
    assert "the same id is the roadmap's own item rm-QW1 (ticket, open)" in rows["QW1"]["evidence"]
    assert rows["QW2"]["cls"] == 4
    assert "rm-QW2 (ticket, closed)" in rows["QW2"]["evidence"]


def test_duplicate_link_to_a_missing_item_is_cannot_tell(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QP1")
    fx.ticket("rm-QP2")
    fx.link("rm-QP1", "duplicate-of", "rm-QP2")
    fx.ticket("rm-QS9")  # a duplicate-of link that names the item itself
    fx.link("rm-QS9", "duplicate-of", "rm-QS9")
    db = fx.close()
    conn = sqlite3.connect(db)
    conn.execute("DROP TRIGGER events_no_update")
    conn.execute("UPDATE events SET payload = json_set(payload, '$.target', 'GONE-1') "
                 "WHERE kind = 'item.linked' AND item_id = 'rm-QP1'")
    conn.commit()
    conn.close()
    out = tmp_path / "o.tsv"
    code, _, err = triage(capsys, tmp_path, db, (), out=out)
    assert code == 0, err
    rows = read_tsv(out)
    assert rows["rm-QP1"]["cls"] == 5
    assert rows["rm-QP1"]["evidence"].startswith("supersession_target_unknown: ")
    assert rows["rm-QS9"]["cls"] == 5, rows["rm-QS9"]  # never its own duplicate
    assert rows["rm-QS9"]["evidence"].startswith("supersession_target_unknown: ")


def test_supersedes_note_on_a_live_ticket_is_not_a_near_miss(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QL9")  # replaces other items; its own note says so, which is not "superseded"
    fx.link("rm-QL9", "child-of", "LIVE-1")
    fx.note("rm-QL9", "Supersedes QX1 and QX2.")
    fx.ticket("rm-QL8")
    fx.link("rm-QL8", "child-of", "LIVE-1")
    fx.note("rm-QL8", "Superseding QX1, see the new plan; supersession pending.")
    db = fx.close()
    out = tmp_path / "o.tsv"
    code, _, err = triage(capsys, tmp_path, db, (), out=out)
    assert code == 0, err
    rows = read_tsv(out)
    for ident in ("rm-QL9", "rm-QL8"):
        assert rows[ident]["cls"] == 2, (ident, rows[ident])
        assert "child-of rm-" + ident[3:] + " > LIVE-1" in rows[ident]["evidence"]


# --- classes 2 and 3: the live set ----------------------------------------------------------


def test_live_by_child_chain_and_by_item_link(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.initiative("LIVE-2")
    fx.initiative("OLD-1", status="closed")
    fx.ticket("rm-QA1")  # child of the initiative
    fx.link("rm-QA1", "child-of", "LIVE-1")
    fx.ticket("rm-QA2")  # grandchild: child of QA1
    fx.link("rm-QA2", "child-of", "rm-QA1")
    fx.ticket("rm-QA3")  # linked with --rel item
    fx.link("rm-QA3", "item", "LIVE-2")
    fx.ticket("rm-QA4")  # child of a ticket that is linked with --rel item
    fx.link("rm-QA4", "child-of", "rm-QA3")
    fx.ticket("rm-QA5")  # under a closed initiative
    fx.link("rm-QA5", "item", "OLD-1")
    fx.ticket("rm-QA6")  # a link --rel item to a ticket, not an initiative
    fx.link("rm-QA6", "item", "rm-QA5")
    db = fx.close()
    out = tmp_path / "o.tsv"
    code, _, err = triage(capsys, tmp_path, db, (), out=out)
    assert code == 0, err
    rows = read_tsv(out)
    assert {i: r["cls"] for i, r in rows.items()} == {
        "rm-QA1": 2, "rm-QA2": 2, "rm-QA3": 2, "rm-QA4": 2, "rm-QA5": 3, "rm-QA6": 3}
    assert "child-of rm-QA2 > rm-QA1 > LIVE-1" in rows["rm-QA2"]["evidence"]
    assert "link --rel item LIVE-2" in rows["rm-QA3"]["evidence"]
    assert "rm-QA3 (above it) link --rel item LIVE-2" in rows["rm-QA4"]["evidence"]
    assert "(under non-live: link --rel item OLD-1 (not live))" in rows["rm-QA5"]["evidence"]


def test_explicit_initiative_set_replaces_the_ledger_set(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.initiative("OLD-1", status="closed")
    fx.ticket("rm-QE1")
    fx.link("rm-QE1", "child-of", "LIVE-1")
    fx.ticket("rm-QE2")
    fx.link("rm-QE2", "child-of", "OLD-1")
    db = fx.close()
    assert classes(capsys, tmp_path, db) == {"rm-QE1": 2, "rm-QE2": 3}
    assert classes(capsys, tmp_path, db, (), "--initiative", "OLD-1") == {"rm-QE1": 3, "rm-QE2": 2}
    code, stdout, _ = triage(capsys, tmp_path, db, (), "--initiative", "OLD-1", "--initiative", "LIVE-1")
    assert code == 0
    assert "initiative set used: explicit --initiative, 2: OLD-1, LIVE-1" in stdout.splitlines()
    assert classes(capsys, tmp_path, db, (), "--initiative", "OLD-1", "--initiative", "LIVE-1") == {
        "rm-QE1": 2, "rm-QE2": 2}


def test_unknown_initiative_is_refused(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QI1")
    db = fx.close()
    pf = prs_file(tmp_path)
    for given in ("NOPE-9", "rm-QI1"):  # missing, and an item that is not an initiative
        line = refused_with(capsys, ["--ledger-db", str(db), "--prs-file", str(pf),
                                     "--initiative", given], "initiative_not_found")
        assert given in line


def test_empty_live_set_is_refused(capsys, tmp_path):
    fx = Fixture(tmp_path, live=False)
    fx.initiative("OLD-1", status="closed")
    fx.ticket("rm-QI1")
    db = fx.close()
    pf = prs_file(tmp_path)
    refused_with(capsys, ["--ledger-db", str(db), "--prs-file", str(pf)], "live_set_empty")
    # an explicit list is the way out
    assert mod.main(["--ledger-db", str(db), "--prs-file", str(pf), "--initiative", "OLD-1"]) == 0
    capsys.readouterr()


def test_broken_child_chain_and_unknown_status_are_cannot_tell(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QG1")  # its anchor goes missing
    fx.ticket("rm-QG0")
    fx.link("rm-QG1", "child-of", "rm-QG0")
    fx.ticket("rm-QG2")  # a loop
    fx.ticket("rm-QG3")
    fx.ticket("rm-QG4")
    fx.link("rm-QG2", "child-of", "rm-QG3")
    fx.link("rm-QG3", "child-of", "rm-QG4")
    fx.ticket("rm-QG5")  # a status the schema does not allow
    fx.state("rm-QG5", "blocked")
    fx.ticket("rm-QG6")  # a missing anchor, but already live through its link
    fx.link("rm-QG6", "item", "LIVE-1")
    fx.link("rm-QG6", "child-of", "rm-QG0")
    db = fx.close()
    conn = sqlite3.connect(db)
    conn.execute("DROP TRIGGER events_no_update")

    def retarget(item_id, rel, target):
        conn.execute(
            "UPDATE events SET payload = json_set(payload, '$.target', ?) WHERE item_id = ? "
            "AND kind = 'item.linked' AND json_extract(payload, '$.rel') = ?", (target, item_id, rel))

    retarget("rm-QG1", "child-of", "GHOST-1")
    retarget("rm-QG3", "child-of", "rm-QG2")  # QG2 -> QG3 -> QG2
    retarget("rm-QG6", "child-of", "GHOST-2")
    conn.execute("UPDATE events SET payload = json_set(payload, '$.status', 'weird') "
                 "WHERE item_id = 'rm-QG5' AND kind = 'item.state'")
    conn.commit()
    conn.close()
    out = tmp_path / "o.tsv"
    code, _, err = triage(capsys, tmp_path, db, (), out=out)
    assert code == 0, err
    rows = read_tsv(out)
    assert rows["rm-QG1"]["cls"] == 5
    assert rows["rm-QG1"]["evidence"].startswith("anchor_chain_broken: ")
    assert "GHOST-1" in rows["rm-QG1"]["evidence"]
    assert rows["rm-QG2"]["cls"] == 5 and "loops at" in rows["rm-QG2"]["evidence"]
    assert rows["rm-QG5"]["cls"] == 5
    assert rows["rm-QG5"]["evidence"].startswith("unknown_status: ")
    assert rows["rm-QG6"]["cls"] == 2  # live evidence found before the chain broke


def test_population_is_the_non_closed_tickets(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QV1")
    fx.ticket("rm-QV2", status="claimed")
    fx.ticket("rm-QV3", status="blocked")
    fx.ticket("rm-QV4", status="closed")
    fx.other("rm-QV5", "topic")
    fx.other("rm-QV6", "decision")
    db = fx.close()
    prs = (pr(1, "feat: QV4 and QV5 and QV6"),)
    out = tmp_path / "o.tsv"
    code, stdout, err = triage(capsys, tmp_path, db, prs, out=out)
    assert code == 0, err
    rows = read_tsv(out)
    assert {i: r["status"] for i, r in rows.items()} == {
        "rm-QV1": "open", "rm-QV2": "claimed", "rm-QV3": "blocked"}
    assert "3 non-closed ticket items (1 open, 1 claimed, 1 blocked)" in stdout.splitlines()[0]


# --- precedence --------------------------------------------------------------------------------


def test_precedence_one_then_four_then_five_then_two_then_three(capsys, tmp_path):
    fx = Fixture(tmp_path)
    fx.ticket("rm-QK0")
    # rm-QP1: merged PR + duplicate link + live  -> 1
    fx.ticket("rm-QP1")
    fx.link("rm-QP1", "duplicate-of", "rm-QK0")
    fx.link("rm-QP1", "child-of", "LIVE-1")
    # rm-QP2: duplicate link + live              -> 4
    fx.ticket("rm-QP2")
    fx.link("rm-QP2", "duplicate-of", "rm-QK0")
    fx.link("rm-QP2", "child-of", "LIVE-1")
    # rm-QP3: near-miss note + live              -> 5
    fx.ticket("rm-QP3")
    fx.note("rm-QP3", "might be superseded")
    fx.link("rm-QP3", "child-of", "LIVE-1")
    # rm-QP4: live only                          -> 2
    fx.ticket("rm-QP4")
    fx.link("rm-QP4", "child-of", "LIVE-1")
    # rm-QP5: nothing                            -> 3
    fx.ticket("rm-QP5")
    # rm-QP6: merged PR + near-miss note         -> 1
    fx.ticket("rm-QP6")
    fx.note("rm-QP6", "might be superseded")
    db = fx.close()
    prs = (pr(1, "feat: QP1 done"), pr(2, "feat: QP6 done"))
    assert classes(capsys, tmp_path, db, prs) == {
        "rm-QK0": 3, "rm-QP1": 1, "rm-QP2": 4, "rm-QP3": 5, "rm-QP4": 2, "rm-QP5": 3, "rm-QP6": 1}


# --- the report: class 5 in full, a seeded sample of the rest -----------------------------------


def many(tmp_path, backlog=30, cannot=25):
    fx = Fixture(tmp_path)
    for n in range(backlog):
        fx.ticket(f"rm-QBL{n:02d}")
    for n in range(cannot):
        ident = f"rm-QCT{n:02d}"
        fx.ticket(ident)
        fx.note(ident, "maybe superseded one day")
    return fx.close()


def section(stdout, heading):
    lines = stdout.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith(heading)]
    assert len(starts) == 1, f"want one section {heading!r}, got {len(starts)} in:\n{stdout}"
    start = starts[0]
    body = []
    for line in lines[start + 1:]:
        if line.startswith("## "):
            break
        if line:
            body.append(line)
    return body


def test_every_class_5_row_is_printed(capsys, tmp_path):
    db = many(tmp_path)
    code, stdout, err = triage(capsys, tmp_path, db)
    assert code == 0, err
    rows = section(stdout, "## class 5 cannot-tell: all 25")
    assert [row.split()[1] for row in rows] == [f"rm-QCT{n:02d}" for n in range(25)]


def test_sample_is_twenty_per_class_and_stable_for_a_seed(capsys, tmp_path):
    db = many(tmp_path)
    first = triage(capsys, tmp_path, db, (), "--seed", "7")
    second = triage(capsys, tmp_path, db, (), "--seed", "7")
    assert first == second and first[0] == 0
    heading = "## class 3 backlog: sample of 20 of 30 (seed 7)"
    picked = [row.split()[1] for row in section(first[1], heading)]
    assert len(picked) == 20 and picked == sorted(picked)
    ranked = sorted((f"rm-QBL{n:02d}" for n in range(30)),
                    key=lambda ident: (hashlib.sha256(f"7\x003\x00{ident}".encode()).hexdigest(), ident))
    assert picked == sorted(ranked[:20])


def test_sample_follows_the_seed(capsys, tmp_path):
    db = many(tmp_path)
    runs = {seed: triage(capsys, tmp_path, db, (), "--seed", str(seed))[1] for seed in (0, 1, 2)}
    picks = {seed: tuple(row.split()[1] for row in section(
        out, f"## class 3 backlog: sample of 20 of 30 (seed {seed})")) for seed, out in runs.items()}
    assert len(set(picks.values())) == 3


def test_sample_is_all_of_a_small_class(capsys, tmp_path):
    db = world(tmp_path)
    code, stdout, _ = triage(capsys, tmp_path, db, WORLD_PRS)
    assert [row.split()[1] for row in section(stdout, "## class 3 backlog")] == ["rm-QB1", "rm-QK1"]


# --- output files ---------------------------------------------------------------------------------


def test_tsv_holds_every_item_in_id_order_with_clean_cells(capsys, tmp_path):
    fx = Fixture(tmp_path)
    # Since ledger v0.4.0 a title holding a TAB or a newline is refused at write;
    # titles written before still read. Plant it as an older ledger wrote it.
    with mock.patch.object(store, "refuse_display_control_characters", lambda kind, payload: None):
        fx.ticket("rm-QT2", title="two\ttabs\nand a newline")
    fx.ticket("rm-QT1")
    db = fx.close()
    out = tmp_path / "o.tsv"
    code, _, err = triage(capsys, tmp_path, db, (), out=out)
    assert code == 0, err
    raw = out.read_text(encoding="utf-8")
    assert raw.startswith("item_id\tstatus\tclass\tclass_name\ttitle\tevidence\n")
    assert [line.split("\t")[0] for line in raw.splitlines()[1:]] == ["rm-QT1", "rm-QT2"]
    assert read_tsv(out)["rm-QT2"]["title"] == "two tabs and a newline"
    assert "\r" not in raw


def test_out_is_never_overwritten_and_a_refusal_prints_no_report(capsys, tmp_path):
    db = world(tmp_path)
    out = tmp_path / "o.tsv"
    out.write_text("keep me\n", encoding="utf-8")
    argv = ["--ledger-db", str(db), "--prs-file", str(prs_file(tmp_path, *WORLD_PRS)), "--out", str(out)]
    refused_with(capsys, argv, "out_exists")
    assert out.read_text(encoding="utf-8") == "keep me\n"
    argv[-1] = str(tmp_path / "no-such-dir" / "o.tsv")
    refused_with(capsys, argv, "out_unwritable")


def test_no_out_writes_no_file(capsys, tmp_path):
    db = world(tmp_path)
    prs_path = prs_file(tmp_path, *WORLD_PRS)
    before = {p.name for p in tmp_path.iterdir()}
    code, _, err = triage(capsys, tmp_path, db, WORLD_PRS)
    assert code == 0, err
    after = {p.name for p in tmp_path.iterdir()}
    assert after - before <= {"ledger.db-wal", "ledger.db-shm"}, after - before
    assert prs_path.exists()


# --- read-only ---------------------------------------------------------------------------------------


def test_database_bytes_and_mtime_are_unchanged(capsys, tmp_path):
    db = world(tmp_path)
    before_bytes = db.read_bytes()
    before = os.stat(db)
    for number, extra in enumerate(((), ("--initiative", "LIVE-1"), ("--seed", "3"))):
        code, _, err = triage(capsys, tmp_path, db, WORLD_PRS, *extra, out=tmp_path / f"o{number}.tsv")
        assert code == 0, err
    after = os.stat(db)
    assert db.read_bytes() == before_bytes
    assert (after.st_mtime_ns, after.st_size) == (before.st_mtime_ns, before.st_size)
    # a refused run leaves it alone too
    mod.main(["--ledger-db", str(db), "--prs-file", str(tmp_path / "missing.json")])
    capsys.readouterr()
    assert db.read_bytes() == before_bytes
    assert os.stat(db).st_mtime_ns == before.st_mtime_ns


def test_database_in_a_read_only_directory_is_read(capsys, tmp_path):
    db = world(tmp_path)
    for side in tmp_path.glob("ledger.db-*"):
        side.unlink()
    before = db.read_bytes()
    pf = prs_file(tmp_path, *WORLD_PRS)
    tmp_path.chmod(0o555)
    try:
        code = mod.main(["--ledger-db", str(db), "--prs-file", str(pf)])
        captured = capsys.readouterr()
    finally:
        tmp_path.chmod(0o755)
    assert code == 0, captured.err
    assert "- rm-QD1 [open]" in captured.out
    assert db.read_bytes() == before


def test_script_imports_no_ledger_writer_and_has_no_apply_flag():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "ledger":
            imported |= {(node.module, alias.name) for alias in node.names}
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in ("ledger", "sqlite3"), alias.name
    assert imported == {("ledger.store", "open_ledger_readonly")}
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not names & {"open_ledger", "append_many", "claim_system", "migrate", "connect"}
    flags = set()  # every option the script defines: none writes, none applies
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument"):
            flags |= {arg.value for arg in node.args
                      if isinstance(arg, ast.Constant) and str(arg.value).startswith("--")}
    assert flags == {"--ledger-db", "--initiative", "--seed", "--repos", "--prs-file", "--out"}


def test_probe_is_reused_not_copied():
    assert Path(mod.probe.__file__).resolve() == PROBE_SCRIPT.resolve()
    for name in ("build_pr_index", "id_tokens", "gh_fetch", "file_fetcher"):
        assert Path(getattr(mod.probe, name).__code__.co_filename).resolve() == PROBE_SCRIPT.resolve()
    defined = {node.name for node in ast.walk(ast.parse(SCRIPT.read_text(encoding="utf-8")))
               if isinstance(node, ast.FunctionDef)}
    assert not defined & {"id_tokens", "build_pr_index", "gh_fetch", "file_fetcher"}


# --- fail closed -----------------------------------------------------------------------------------------


def test_unreadable_ledger_is_refused(capsys, tmp_path, monkeypatch):
    pf = prs_file(tmp_path)
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(b"this is not a database" * 100)
    monkeypatch.delenv("LEDGER_DB", raising=False)
    refused_with(capsys, ["--ledger-db", str(tmp_path / "absent.db"), "--prs-file", str(pf)], "ledger_unreadable")
    refused_with(capsys, ["--ledger-db", str(garbage), "--prs-file", str(pf)], "ledger_unreadable")
    line = refused_with(capsys, ["--prs-file", str(pf)], "ledger_unreadable")
    assert "no ledger database given" in line
    assert garbage.read_bytes() == b"this is not a database" * 100


def test_ledger_db_comes_from_the_environment_when_not_given(capsys, tmp_path, monkeypatch):
    db = world(tmp_path)
    monkeypatch.setenv("LEDGER_DB", str(db))
    code = mod.main(["--prs-file", str(prs_file(tmp_path, *WORLD_PRS))])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert "- rm-QD1 [open]" in captured.out


def test_unreadable_pull_request_source_is_refused_with_nothing_written(capsys, tmp_path, monkeypatch):
    db = world(tmp_path)
    out = tmp_path / "o.tsv"
    base = ["--ledger-db", str(db), "--out", str(out)]
    refused_with(capsys, [*base, "--prs-file", str(tmp_path / "missing.json")], "prs_file_unreadable")
    bad = tmp_path / "bad.json"
    bad.write_text("[]", encoding="utf-8")
    refused_with(capsys, [*base, "--prs-file", str(bad)], "prs_file_unreadable")
    partial = tmp_path / "partial.json"
    partial.write_text(json.dumps({TOOLKIT: []}), encoding="utf-8")
    refused_with(capsys, [*base, "--prs-file", str(partial)], "prs_file_missing_repo")
    malformed = tmp_path / "malformed.json"
    data = {slug: [] for slug in SLUGS}
    data[TOOLKIT] = [{"number": "7", "title": "feat: QD1", "body": "", "mergedAt": MERGED}]
    malformed.write_text(json.dumps(data), encoding="utf-8")
    refused_with(capsys, [*base, "--prs-file", str(malformed)], "pr_record_malformed")

    def failing(slug):
        raise mod.probe.ProbeRefusal("pr_fetch_failed", f"{slug}: gh exit 1: boom")

    refused_with(capsys, base, "pr_fetch_failed", fetch=failing)
    # the real fetch, with no gh on the path
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    refused_with(capsys, base, "pr_fetch_failed")
    assert not out.exists()


def test_bad_arguments_are_one_named_line(capsys, tmp_path):
    db = world(tmp_path)
    pf = prs_file(tmp_path)
    for argv in (["--ledger-db", str(db), "--prs-file", str(pf), "--bogus"],
                 ["--ledger-db", str(db), "--prs-file", str(pf), "--seed", "x"],
                 ["--ledger-db", str(db), "--prs-file", str(pf), "--init", "LIVE-1"], ["--ledger-db"],
                 ["--ledger-db", str(db), "--prs-file", str(pf), "--repos", "a", "a"],
                 ["--ledger-db", str(db), "--prs-file", str(pf), "--repos", "bad/name"]):
        refused_with(capsys, argv, "bad_arguments")


# --- the command line ----------------------------------------------------------------------------------------


def test_command_line_end_to_end(tmp_path):
    db = world(tmp_path)
    pf = prs_file(tmp_path, *WORLD_PRS)
    env = {k: v for k, v in os.environ.items() if not k.startswith("LEDGER_")}
    out = tmp_path / "o.tsv"
    run = subprocess.run([sys.executable, str(SCRIPT), "--ledger-db", str(db), "--prs-file", str(pf),
                          "--out", str(out)], capture_output=True, text=True, env=env, timeout=120, check=False)
    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines()[0].startswith("ledger-triage: 6 non-closed ticket items")
    assert read_tsv(out)["rm-QD1"]["cls"] == 1
    refused = subprocess.run([sys.executable, str(SCRIPT), "--ledger-db", str(tmp_path / "absent.db"),
                              "--prs-file", str(pf)], capture_output=True, text=True, env=env,
                             timeout=120, check=False)
    assert refused.returncode == 2 and refused.stdout == ""
    assert refused.stderr.startswith("ledger-triage: refused ledger_unreadable: ")
    assert len(refused.stderr.splitlines()) == 1
