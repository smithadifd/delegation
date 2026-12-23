"""Tests for scripts/roadmap-status-probe.py.

No network and no live ledger: pull requests come from fixture lists (a JSON
file or the injectable fetcher), the ledger is a database built under tmp_path,
and the foundry checkout is a tree of fixture roadmap files.
"""

from __future__ import annotations

import datetime
import fcntl
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "roadmap-status-probe.py"
LEDGER_CLI = ROOT / "scripts" / "ledger"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "roadmap_status_probe"
LIVE_STATE = Path.home() / ".local" / "state" / "ledger"

_spec = importlib.util.spec_from_file_location("roadmap_status_probe", SCRIPT)
mod = importlib.util.module_from_spec(_spec)
sys.modules["roadmap_status_probe"] = mod
_spec.loader.exec_module(mod)
mod._grammar()  # puts skills/_lib on sys.path

from ledger import store  # noqa: E402

DATE = "2026-11-08"
MERGED = "2026-11-01T00:00:00Z"
# When the fixture headings were added: before MERGED, so a pull request hit binds by date.
HEADING_ADDED = int(datetime.datetime(2026, 10, 1, 12, tzinfo=datetime.timezone.utc).timestamp())
HEADING_COMMIT = "2026-10-01T12:00:00+0000"
REPOS = [f"smithadifd/{name}" for name in mod.DEFAULT_REPOS]
HEADER = "\t".join(mod.TSV_HEADER)


# --- builders ---------------------------------------------------------------------


def tk(ident, title="a ticket", body="- **Target repo:** acme/app\n- **Size:** S\n", lead="Ticket: "):
    return f"### {lead}{ident} — {title}\n\n{body}\n"


def doc(*tickets, header="# Fixture roadmap\n\n"):
    return header + "".join(tickets)


def write_foundry(tmp_path, files):
    root = tmp_path / "foundry"
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
    return root


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def pr(number, title, body="", repo="claude-toolkit", merged=MERGED, files=None):
    record = {"repo": f"smithadifd/{repo}", "number": number, "title": title, "body": body, "mergedAt": merged}
    if files is not None:
        record["files"] = [{"path": path} for path in files]
    return record


def prs_by_repo(*records):
    out = {slug: [] for slug in REPOS}
    for record in records:
        record = dict(record)
        out[record.pop("repo")].append(record)
    return out


def cli_env(tmp_path, db):
    assert str(db.resolve()).startswith(str(tmp_path.resolve())), f"database outside tmp_path: {db}"
    assert not str(db.resolve()).startswith(str(LIVE_STATE.resolve())), f"live ledger: {db}"
    env = {k: v for k, v in os.environ.items() if not k.startswith("LEDGER_")}
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env["HOME"] = str(home)
    env["LEDGER_DB"] = str(db)
    env["LEDGER_HARNESS"] = "fixture"
    return env


def make_ledger(tmp_path, closed=(), opened=(), name="ledger.db"):
    db = tmp_path / name
    store.open_ledger(db).close()
    for item in [*opened, *closed]:
        run = subprocess.run(
            [sys.executable, str(LEDGER_CLI), "--json", "--db", str(db), "new", "--type=ticket",
             f"--id={item}", f"--title=title {item}"],
            capture_output=True, text=True, env=cli_env(tmp_path, db), check=False, timeout=120)
        assert run.returncode == 0, run.stdout + run.stderr
    for item in closed:
        run = subprocess.run(
            [sys.executable, str(LEDGER_CLI), "--json", "--db", str(db), "state", "--status=closed", item],
            capture_output=True, text=True, env=cli_env(tmp_path, db), check=False, timeout=120)
        assert run.returncode == 0, run.stdout + run.stderr
    return db


def added_at(scans, when=HEADING_ADDED):
    """Every ticket's heading line added at ``when``, as ``heading_times`` reports it."""
    return {(t.file, t.line): when for scan in scans for t in scan.tickets}


def probe(tmp_path, files, prs=(), closed=(), opened=(), added=None):
    """Scan the files and propose; returns {id: Proposal} for the unmarked tickets."""
    foundry = write_foundry(tmp_path, files)
    db = make_ledger(tmp_path, closed, opened)
    scans = [mod.scan_file((foundry / rel).read_text(encoding="utf-8"), rel) for rel in sorted(files)]
    times = added_at(scans) if added is None else added
    proposals = mod.propose(scans, mod.read_ledger(str(db)), mod.build_pr_index(prs_by_repo(*prs)), times)
    return {p.id: p for p in proposals}, proposals


def verdicts(result):
    return {ident: p.verdict for ident, p in result.items()}


def run_main(capsys, argv, fetch=None):
    code = mod.main(argv, fetch=fetch)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def refused_with(capsys, argv, name, fetch=None):
    code, out, err = run_main(capsys, argv, fetch)
    assert code == 2, (code, out, err)
    assert f"refused {name}:" in err, err
    return err


def fetch_from(prs):
    data = prs_by_repo(*prs)
    return lambda slug: data[slug]


# --- the headline: three tickets, three verdicts ------------------------------------


def test_fixture_roadmap_yields_done_dead_open(tmp_path):
    foundry = tmp_path / "foundry"
    shutil.copytree(FIXTURES / "foundry", foundry)
    db = make_ledger(tmp_path)
    prs = json.loads((FIXTURES / "prs.json").read_text(encoding="utf-8"))
    scan = mod.scan_file((foundry / "roadmaps/three.md").read_text(encoding="utf-8"), "roadmaps/three.md")
    result = {p.id: p for p in mod.propose([scan], mod.read_ledger(str(db)), mod.build_pr_index(prs),
                                           added_at([scan]))}
    assert verdicts(result) == {"FX1": "DONE", "FX2": "DEAD", "FX3": "OPEN"}
    assert "smithadifd/claude-toolkit#11" in result["FX1"].evidence
    assert "FX3" in result["FX2"].evidence and "three.md:" in result["FX2"].evidence
    # FX3 is named only by the PR that filed it, which never counts as done.
    assert "only filing PR smithadifd/claude-toolkit#12" in result["FX3"].evidence


# --- the ledger -----------------------------------------------------------------------


def test_ledger_closed_item_reads_done_without_any_pull_request(tmp_path):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("LG1"), tk("LG2"), tk("LG3"))},
                      closed=["rm-LG1", "LG2"], opened=["LG3"])
    assert verdicts(result) == {"LG1": "DONE", "LG2": "DONE", "LG3": "OPEN"}
    assert "ledger item rm-LG1 is closed" in result["LG1"].evidence
    assert "ledger item LG2 is closed" in result["LG2"].evidence
    assert "ledger LG3 is open" in result["LG3"].evidence


def test_ledger_item_absent_is_said_in_the_evidence(tmp_path):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("LG9"))})
    assert result["LG9"].verdict == "OPEN"
    assert "no ledger item LG9 or rm-LG9" in result["LG9"].evidence


# --- whole-token id matching ----------------------------------------------------------


def test_an_id_matches_only_as_a_whole_token(tmp_path):
    near = [pr(1, "feat: LS10 ships"), pr(2, "feat: LS1R ships"), pr(3, "fix: LS1a ships"),
            pr(4, "fix: LS1-2 ships"), pr(5, "fix: ls1 ships"), pr(6, "fix: XLS1 ships"),
            pr(7, "fix: ABC-LS1 ships"), pr(8, "fix: LS1_x ships"), pr(9, "fix: fooLS1 ships")]
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("LS1"), tk("LS10"))}, prs=near)
    assert result["LS1"].verdict == "OPEN", result["LS1"].evidence
    assert result["LS10"].verdict == "DONE"
    assert "#1" in result["LS10"].evidence


def test_a_longer_lower_case_tail_is_a_different_id(tmp_path):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("SL12a"))}, prs=[pr(1, "fix: SL12ab ships")])
    assert result["SL12a"].verdict == "OPEN"


@pytest.mark.parametrize("title", [
    "feat: LS1.", "feat(LS1): x", "feat: (LS1)", "feat: LS1, LS2", "feat: rm-LS1 closes", "feat: LS1-style",
    "feat: `LS1`", "feat: LS1—the thing",
])
def test_an_id_matches_beside_punctuation(tmp_path, title):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("LS1"))}, prs=[pr(9, title)])
    assert result["LS1"].verdict == "DONE", title


def test_hyphenated_and_suffixed_ids_match_exactly(tmp_path):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("CSF3-9-H1"), tk("SL12a"), tk("SL12"))},
                      prs=[pr(1, "fix: CSF3-9-H1 done"), pr(2, "fix: SL12a done")])
    assert verdicts(result) == {"CSF3-9-H1": "DONE", "SL12a": "DONE", "SL12": "OPEN"}


def test_title_hit_is_preferred_to_a_body_hit_and_the_rest_are_counted(tmp_path):
    prs = [pr(5, "chore: unrelated", body="closes FX9 too"), pr(7, "feat: FX9 lands"),
           pr(8, "feat: more FX9", repo="foundry")]
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("FX9"))}, prs=prs)
    evidence = result["FX9"].evidence
    assert evidence.startswith("merged PR smithadifd/claude-toolkit#7 names it in the title")
    # The body hit #5 is counted; the foundry PR #8 is not evidence for an acme/app ticket.
    assert "(+1 more)" in evidence


def test_body_only_hit_says_so(tmp_path):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("FX9"))},
                      prs=[pr(5, "chore: unrelated", body="Closes FX9.")])
    assert result["FX9"].verdict == "WEAK"
    assert "names it in the body only" in result["FX9"].evidence


@pytest.mark.parametrize("title", ["docs: file FX9", "docs(roadmap): file FX9", "file FX9 and FX8",
                                   "docs: roadmap FX9 charter", "chore: tickets FX9"])
def test_a_filing_pull_request_never_counts_as_done(tmp_path, title):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("FX9"))}, prs=[pr(3, title)])
    assert result["FX9"].verdict == "OPEN"
    assert "only filing PR smithadifd/claude-toolkit#3" in result["FX9"].evidence


def test_a_real_pull_request_beside_a_filing_one_still_counts(tmp_path):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("FX9"))},
                      prs=[pr(3, "docs: file FX9"), pr(4, "feat: FX9 built")])
    assert result["FX9"].verdict == "DONE"
    assert "#4" in result["FX9"].evidence


def test_ticket_filing_prefix_words_are_not_filing_verbs(tmp_path):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("FX9"))},
                      prs=[pr(3, "feat: ticket-source command for FX9")])
    assert result["FX9"].verdict == "DONE"


# --- what is already marked ------------------------------------------------------------

MARKED_BODIES = {
    "status-bullet": "- Status: OPEN\n",
    "status-bold-bullet": "- **Status:** filed 2026-10-24 by a seat\n",
    "status-bold-line": "**Status:** filed 2026-10-26\n",
    "status-plain": "Status: NOT STARTED.\n",
    "status-caps": "**STATUS: RATIFIED 2026-08-20** — the owner\n",
    "status-dated": "**Status 2026-10-24 11:53 EDT:** **READY, CI waiting.**\n",
    "done-quote": "> **DONE 2026-10-24** — shipped\n",
    "complete-quote": "> COMPLETE — shipped\n",
    "done-bullet": "- DONE\n",
    "done-bold-bullet": "- **DONE 2026-11-01** by PR\n",
    "resolved": "- resolved: 2026-10-30\n",
    "closed": "- Closed 2026-11-01\n",
    "superseded": "- **SUPERSEDED 2026-11-01** by FX2\n",
}


@pytest.mark.parametrize("body", MARKED_BODIES.values(), ids=MARKED_BODIES.keys())
def test_already_marked_forms_are_not_probed(tmp_path, body):
    text = doc(tk("MK1", body="- **Size:** S\n" + body), tk("MK2"))
    result, proposals = probe(tmp_path, {"roadmaps/a.md": text})
    assert list(result) == ["MK2"]
    foundry = tmp_path / "foundry"
    scan = mod.scan_file((foundry / "roadmaps/a.md").read_text(encoding="utf-8"), "roadmaps/a.md")
    assert [t.marked != "" for t in scan.tickets] == [True, False]


def test_a_status_line_close_has_its_own_reason(tmp_path):
    # IMPORT-DONE-STATUS2: a ticket closed only by the importer's Status-line
    # rule says so, not "a DONE quote or bullet".
    text = doc(tk("SR1", body="- Status: DONE (claude-toolkit #1)\n"),
               tk("SR2", body="- **Status 2026-10-24 11:53 EDT:** **DONE.**\n"),
               tk("SR3", body="- DONE\n"),
               tk("SR4", body="> DONE \u2014 shipped\n"))
    scan = mod.scan_file(text, "roadmaps/a.md")
    assert {t.id: t.marked for t in scan.tickets} == {
        "SR1": "the body carries a Status line",
        "SR2": "the body carries a Status line",
        "SR3": "the body carries a DONE quote or bullet",
        "SR4": "the body carries a DONE quote or bullet",
    }


def test_heading_with_a_completion_word_and_wave_done_header_are_not_probed(tmp_path):
    result, _ = probe(tmp_path, {
        "roadmaps/a.md": doc(tk("MK1", title="done thing — DONE (PR #4)"), tk("MK2")),
        "roadmaps/b.md": doc(tk("MK3"), header="# B\n\n> WAVE DONE 2026-10-31\n\n"),
    })
    assert list(result) == ["MK2"]


def test_near_misses_of_the_marked_forms_are_still_probed(tmp_path):
    bodies = [
        "The status of the work is unknown.\n",
        "- Statuses: a list\n",
        "- Target: statusline\n",
        "- **Prompt:** Close the loop.\n",
        "- Doneness check for the gate\n",
        "```\n- Status: OPEN\n- DONE\n```\n",
    ]
    files = {"roadmaps/a.md": doc(*[tk(f"NM{i}", body=b) for i, b in enumerate(bodies, 1)])}
    result, _ = probe(tmp_path, files)
    assert set(result) == {f"NM{i}" for i in range(1, len(bodies) + 1)}
    assert set(verdicts(result).values()) == {"OPEN"}


def test_a_fenced_heading_is_not_a_ticket(tmp_path):
    text = doc(tk("FN1"), "```\n### Ticket: FN2 — inside a fence\n```\n\n")
    result, _ = probe(tmp_path, {"roadmaps/a.md": text})
    assert list(result) == ["FN1"]


def test_bare_headings_other_than_the_em_dash_form_count_only_under_the_tickets_section(tmp_path):
    # BR1 is the ``### <ID> — <title>`` form, read anywhere; BR4's colon form is read only
    # under ``## Tickets`` (the importer's rule), so the one outside is not a ticket.
    text = ("# R\n\n### BR1 — outside the tickets section\n\n- **Size:** S\n\n"
            "### BR4: colon form outside\n\n- **Size:** S\n\n"
            "## Tickets\n\n### BR2 — inside\n\n- **Size:** S\n\n### BR3: colon form\n\n- **Size:** S\n")
    result, _ = probe(tmp_path, {"roadmaps/a.md": text})
    assert sorted(result) == ["BR1", "BR2", "BR3"]


def test_table_rows_are_read_and_a_status_cell_marks_them(tmp_path):
    text = ("# R\n\n## Tickets\n\n| ID | Item | Status |\n|---|---|---|\n"
            "| TB1 | first | |\n| TB2 | second | done |\n| TB3 | third | |\n")
    result, _ = probe(tmp_path, {"roadmaps/a.md": text}, prs=[pr(1, "feat: TB3 lands")])
    assert verdicts(result) == {"TB1": "OPEN", "TB3": "DONE"}
    assert result["TB1"].kind == "table"


def test_only_id_cells_under_the_tickets_section_make_table_tickets(tmp_path):
    text = ("# R\n\n## Other\n\n| ID | Item |\n|---|---|\n| TO1 | outside the section |\n\n"
            "## Tickets\n\n| ID | Item |\n|---|---|\n| TB1 | real |\n| see above | not an id |\n"
            "| `TB2` | backticks are plain |\n\n| Name | Item |\n|---|---|\n| TO2 | no id column |\n")
    result, _ = probe(tmp_path, {"roadmaps/a.md": text})
    assert sorted(result) == ["TB1", "TB2"]


# --- what cannot be decided -----------------------------------------------------------


def test_a_ticket_without_an_id_is_skip_not_open(tmp_path):
    result, proposals = probe(tmp_path, {"roadmaps/a.md": doc("### Ticket: no id here — a title\n\nbody\n\n")})
    (only,) = proposals
    assert only.verdict == "SKIP" and only.id == "-"
    assert "no ticket id" in only.evidence


def test_an_id_that_heads_two_tickets_is_skip_even_with_a_closed_ledger_item(tmp_path):
    files = {"roadmaps/a.md": doc(tk("DP1")), "roadmaps/b.md": doc(tk("DP1"), tk("DP2"))}
    result, proposals = probe(tmp_path, files, prs=[pr(1, "feat: DP1")], closed=["DP1"])
    skips = [p for p in proposals if p.id == "DP1"]
    assert [p.verdict for p in skips] == ["SKIP", "SKIP"]
    assert "ambiguous id: DP1 heads 2 tickets" in skips[0].evidence
    assert result["DP2"].verdict == "OPEN"


def test_a_marked_ticket_with_the_same_id_still_makes_the_id_ambiguous(tmp_path):
    files = {"roadmaps/a.md": doc(tk("DP5", body="- Status: OPEN\n")), "roadmaps/b.md": doc(tk("DP5"))}
    result, proposals = probe(tmp_path, files, closed=["DP5"])
    assert [p.verdict for p in proposals] == ["SKIP"]
    assert "ambiguous id: DP5 heads 2 tickets" in proposals[0].evidence


def test_an_unclosed_fence_is_skip_for_the_file(tmp_path):
    text = doc(tk("UF1"), "```\nnever closed\n")
    _, proposals = probe(tmp_path, {"roadmaps/a.md": text})
    assert any(p.verdict == "SKIP" and "unclosed fence" in p.evidence for p in proposals)


# --- DEAD ---------------------------------------------------------------------------


def test_file_header_marks_every_unmarked_ticket_dead(tmp_path):
    header = "# Old\n\n> SUPERSEDED by roadmaps/new.md on 2026-10-30.\n\n"
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("HD1"), tk("HD2"), header=header)},
                      prs=[pr(1, "feat: HD2 shipped")])
    assert verdicts(result) == {"HD1": "DEAD", "HD2": "DONE"}
    assert "file header marks it dead" in result["HD1"].evidence


@pytest.mark.parametrize("header", [
    "# Old\n\nThis is superseded in spirit.\n\n",
    "# Old\n\n> a superseded draft of the idea\n\n",
    "# Old\n\nSUPERSEDED plans are listed below.\n\n",
])
def test_header_words_outside_a_quote_or_in_lower_case_do_not_kill_the_file(tmp_path, header):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("HD1"), header=header)})
    assert result["HD1"].verdict == "OPEN"


def test_header_status_line_marks_the_file_dead(tmp_path):
    header = "# Old\n\n**Status:** ABANDONED — nobody owns it\n\n"
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("HD1"), header=header)})
    assert result["HD1"].verdict == "DEAD"


def test_a_later_ticket_in_the_same_file_supersedes_an_earlier_one(tmp_path):
    text = doc(tk("SU1"), tk("SU2", title="the better way", body="- **Prompt:** This replaces SU1 and SU3.\n"), tk("SU3"))
    result, _ = probe(tmp_path, {"roadmaps/a.md": text})
    assert result["SU1"].verdict == "DEAD"
    assert "SU2 (roadmaps/a.md:" in result["SU1"].evidence
    assert result["SU2"].verdict == "OPEN"
    assert result["SU3"].verdict == "OPEN"  # SU2 is earlier than SU3: not "later"


def test_supersession_across_files_needs_a_later_dated_name(tmp_path):
    files = {
        "roadmaps/plan-2026-10-01.md": doc(tk("SX1")),
        "roadmaps/redo-2026-11-01.md": doc(tk("SX2", body="- This supersedes SX1.\n"), tk("SX3")),
        "roadmaps/undated.md": doc(tk("SX4", body="- This supersedes SX3.\n")),
        "roadmaps/early-2026-09-01.md": doc(tk("SX7", body="- This supersedes SX6.\n")),
        "roadmaps/mid-2026-10-15.md": doc(tk("SX6")),
    }
    result, _ = probe(tmp_path, files)
    assert result["SX1"].verdict == "DEAD"
    assert result["SX3"].verdict == "OPEN"
    assert result["SX6"].verdict == "OPEN"  # its superseder is in an earlier-dated file


@pytest.mark.parametrize("line", [
    "- **Prompt:** the new lane replaces the predicate round; for other rows SU1 stands.",
    "- This supersedes SU1 option (a), and nothing else.",
    "- Replaces SU1's old shape.",
    "- Do not replace SU1 yet.",
    "- A review lane that obsoletes nothing; SU1 is its sibling.",
])
def test_a_partial_or_distant_mention_does_not_supersede(tmp_path, line):
    text = doc(tk("SU1"), tk("SU2", body=line + "\n"))
    result, _ = probe(tmp_path, {"roadmaps/a.md": text})
    assert result["SU1"].verdict == "OPEN", line


@pytest.mark.parametrize("line", [
    "- **Prompt:** This **replaces** SU1.",
    "- Supersedes the SU1 — see the thread.",
    "- This supersedes rm-SU1, which was too wide.",
    "- Obsoletes SU1 and SU3.",
])
def test_supersession_forms_that_name_the_id_outright(tmp_path, line):
    text = doc(tk("SU1"), tk("SU2", body=line + "\n"), tk("SU3"))
    result, _ = probe(tmp_path, {"roadmaps/a.md": text})
    assert result["SU1"].verdict == "DEAD", line


def test_a_ticket_never_supersedes_itself(tmp_path):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("SF1", title="replaces SF1's old shape"))})
    assert result["SF1"].verdict == "OPEN"


def test_done_outranks_dead(tmp_path):
    header = "# Old\n\n> SUPERSEDED by another file.\n\n"
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("DD1"), header=header)}, closed=["DD1"])
    assert result["DD1"].verdict == "DONE"


# --- picking the files ------------------------------------------------------------------


def _git(repo, *args, when=None):
    env = {"PATH": os.environ["PATH"], "HOME": str(repo.parent), "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_SYSTEM": os.devnull}
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, env=env)


def git_foundry(tmp_path, files, when=HEADING_COMMIT):
    """A foundry checkout with ``files`` committed at ``when``: the time its heading lines were added."""
    foundry = write_foundry(tmp_path, files)
    commit_all(foundry, when)
    return foundry


def commit_all(foundry, when=HEADING_COMMIT):
    _git(foundry, "init", "-q")
    _git(foundry, "add", "-A")
    _git(foundry, "commit", "-q", "-m", "roadmaps", when=when)


def test_select_files_by_date_and_exclusions(tmp_path):
    repo = tmp_path / "foundry"
    (repo / "roadmaps").mkdir(parents=True)
    _git(repo, "init", "-q")
    for name in ("old.md", "new.md", "wave-current.md", "needs-you.md", "kept.md", "notes.txt"):
        (repo / "roadmaps" / name).write_text("x\n")
    (repo / "roadmaps" / "sub").mkdir()
    (repo / "roadmaps" / "sub" / "deep.md").write_text("x\n")
    (repo / "elsewhere.md").write_text("x\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "old", when="2026-10-01T12:00:00+0000")
    for name in ("new.md", "wave-current.md", "needs-you.md", "kept.md", "notes.txt", "sub/deep.md"):
        with open(repo / "roadmaps" / name, "a") as handle:
            handle.write("more\n")
    (repo / "elsewhere.md").write_text("more\n")
    (repo / "roadmaps" / "gone.md").write_text("x\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-am", "new", when="2026-11-03T12:00:00+0000")
    (repo / "roadmaps" / "gone.md").unlink()
    _git(repo, "commit", "-q", "-am", "drop gone.md", when="2026-11-04T12:00:00+0000")
    assert mod.select_files(repo, "2026-10-20", mod.DEFAULT_EXCLUDES) == ["roadmaps/kept.md", "roadmaps/new.md"]
    assert mod.select_files(repo, "2026-10-20", ["wave-current.md", "needs-you.md", "new.md"]) == ["roadmaps/kept.md"]
    assert "roadmaps/old.md" in mod.select_files(repo, "2026-09-01", mod.DEFAULT_EXCLUDES)
    assert mod.select_files(repo, "2026-11-05", mod.DEFAULT_EXCLUDES) == []


def test_select_files_refuses_when_git_cannot_run(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(mod.ProbeRefusal) as caught:
        mod.select_files(tmp_path, "2026-10-20", ())
    assert caught.value.name == "file_list_failed"


def test_select_files_refuses_a_bad_date_and_a_non_repository(tmp_path):
    with pytest.raises(mod.ProbeRefusal) as bad:
        mod.select_files(tmp_path, "--output=x", ())
    assert bad.value.name == "bad_date"
    with pytest.raises(mod.ProbeRefusal) as nope:
        mod.select_files(tmp_path / "missing", "2026-10-20", ())
    assert nope.value.name == "file_list_failed"


# --- fail closed: the evidence sources ---------------------------------------------------


def _argv(foundry, db, prs_file=None, *extra):
    argv = ["--foundry", str(foundry), "--files", "roadmaps/a.md", "--ledger-db", str(db)]
    if prs_file:
        argv += ["--prs-file", str(prs_file)]
    return argv + list(extra)


def _prs_file(tmp_path, data=None, name="prs.json"):
    path = tmp_path / name
    path.write_text(json.dumps(prs_by_repo() if data is None else data), encoding="utf-8")
    return path


def test_an_unreadable_ledger_is_a_named_refusal_not_open(tmp_path, capsys, monkeypatch):
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc(tk("RF1"))})
    prs = _prs_file(tmp_path)
    refused_with(capsys, _argv(foundry, tmp_path / "missing.db", prs), "ledger_unreadable")
    assert not (tmp_path / "missing.db").exists()  # read-only: a missing database is not created
    refused_with(capsys, _argv(foundry, tmp_path, prs), "ledger_unreadable")
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(b"this is not a database" * 100)
    refused_with(capsys, _argv(foundry, garbage, prs), "ledger_unreadable")
    monkeypatch.delenv("LEDGER_DB", raising=False)
    refused_with(capsys, ["--foundry", str(foundry), "--files", "roadmaps/a.md", "--prs-file", str(prs)],
                 "ledger_unreadable")


def test_the_ledger_is_read_without_changing_the_database(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc(tk("RF1"))})
    db = make_ledger(tmp_path, closed=["RF1"])
    before = db.read_bytes()
    code, out, _ = run_main(capsys, _argv(foundry, db, _prs_file(tmp_path)))
    assert code == 0 and "| RF1 | DONE |" in out
    assert db.read_bytes() == before


def test_a_failed_pull_request_fetch_is_a_named_refusal(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc(tk("RF1"))})
    db = make_ledger(tmp_path)

    def failing(slug):
        raise mod.ProbeRefusal("pr_fetch_failed", f"{slug}: boom")

    err = refused_with(capsys, _argv(foundry, db), "pr_fetch_failed", fetch=failing)
    assert "boom" in err


def _stub_gh(tmp_path, body, name="stub-bin"):
    bin_dir = tmp_path / name
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    log = tmp_path / f"{name}.log"
    gh.write_text(f"#!/bin/sh\necho \"$@\" >> '{log}'\n{body}\n")
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    return bin_dir, log


def test_gh_fetch_names_the_repo_and_asks_for_merged_prs(tmp_path, monkeypatch):
    payload = json.dumps([{"number": 3, "title": "t", "body": None, "mergedAt": MERGED}])
    bin_dir, log = _stub_gh(tmp_path, f"cat <<'EOF'\n{payload}\nEOF")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert mod.gh_fetch("smithadifd/foundry")[0]["number"] == 3
    called = log.read_text()
    assert "--repo smithadifd/foundry" in called and "--state merged" in called and "pr list" in called


@pytest.mark.parametrize("body,name", [
    ("echo oops >&2\nexit 1", "pr_fetch_failed"),
    ("echo 'not json'", "pr_fetch_failed"),
    ("echo '{\"a\": 1}'", "pr_fetch_failed"),
    ("echo '[]'\nexit 1", "pr_fetch_failed"),
])
def test_gh_fetch_failures_are_named_refusals(tmp_path, monkeypatch, body, name):
    bin_dir, _ = _stub_gh(tmp_path, body)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(mod.ProbeRefusal) as caught:
        mod.gh_fetch("smithadifd/foundry")
    assert caught.value.name == name


def test_gh_missing_is_a_named_refusal(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(mod.ProbeRefusal) as caught:
        mod.gh_fetch("smithadifd/foundry")
    assert caught.value.name == "pr_fetch_failed"


def test_a_result_that_reached_the_page_limit_is_refused_as_truncated(tmp_path, monkeypatch):
    payload = json.dumps([{"number": n, "title": "t", "body": "", "mergedAt": MERGED} for n in (1, 2, 3)])
    bin_dir, _ = _stub_gh(tmp_path, f"cat <<'EOF'\n{payload}\nEOF")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(mod, "PR_LIMIT", 3)
    with pytest.raises(mod.ProbeRefusal) as caught:
        mod.gh_fetch("smithadifd/foundry")
    assert caught.value.name == "pr_fetch_truncated"
    monkeypatch.setattr(mod, "PR_LIMIT", 4)
    assert len(mod.gh_fetch("smithadifd/foundry")) == 3


@pytest.mark.parametrize("record", [
    "a string", {"number": "7", "title": "t", "body": "", "mergedAt": MERGED},
    {"number": True, "title": "t", "body": "", "mergedAt": MERGED},
    {"number": 7, "title": None, "body": "", "mergedAt": MERGED},
    {"number": 7, "title": "t", "body": 5, "mergedAt": MERGED},
    {"number": 7, "title": "t", "body": ""},
    {"number": 7, "title": "t", "body": "", "mergedAt": None},
    {"number": 7, "title": "t", "body": "", "mergedAt": ""},
])
def test_a_malformed_pull_request_record_is_refused(record):
    with pytest.raises(mod.ProbeRefusal) as caught:
        mod.build_pr_index({"smithadifd/foundry": [record]})
    assert caught.value.name == "pr_record_malformed"


def test_a_null_body_is_fine():
    index = mod.build_pr_index({"smithadifd/foundry": [
        {"number": 7, "title": "feat: AB1", "body": None, "mergedAt": MERGED}]})
    assert index["AB1"][0].number == 7


def test_prs_file_problems_are_named_refusals(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc(tk("RF1"))})
    db = make_ledger(tmp_path)
    refused_with(capsys, _argv(foundry, db, tmp_path / "nope.json"), "prs_file_unreadable")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    refused_with(capsys, _argv(foundry, db, bad), "prs_file_unreadable")
    listy = _prs_file(tmp_path, data=[1], name="list.json")
    refused_with(capsys, _argv(foundry, db, listy), "prs_file_unreadable")
    short = _prs_file(tmp_path, data={"smithadifd/foundry": []}, name="short.json")
    refused_with(capsys, _argv(foundry, db, short), "prs_file_missing_repo")
    notlist = _prs_file(tmp_path, data={slug: {} for slug in REPOS}, name="notlist.json")
    refused_with(capsys, _argv(foundry, db, notlist), "prs_file_unreadable")


def test_an_unreadable_roadmap_is_a_named_refusal(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": b"### Ticket: RF1 \xff\xfe\n"})
    db = make_ledger(tmp_path)
    refused_with(capsys, _argv(foundry, db, _prs_file(tmp_path)), "file_unreadable")


def test_bad_probe_arguments_are_named_refusals(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc(tk("RF1"))})
    db = make_ledger(tmp_path)
    prs = _prs_file(tmp_path)
    refused_with(capsys, ["--foundry", str(tmp_path / "gone"), "--ledger-db", str(db), "--prs-file", str(prs)], "foundry_missing")
    for name in ("../a.md", "/etc/passwd", "roadmaps/sub/a.md", "a.md"):
        argv = ["--foundry", str(foundry), "--files", name, "--ledger-db", str(db), "--prs-file", str(prs)]
        refused_with(capsys, argv, "bad_file")
    argv = ["--foundry", str(foundry), "--files", "roadmaps/none.md", "--ledger-db", str(db), "--prs-file", str(prs)]
    refused_with(capsys, argv, "file_missing")
    refused_with(capsys, _argv(foundry, db, prs, "--repos", "foundry", "foundry"), "bad_arguments")
    refused_with(capsys, _argv(foundry, db, prs, "--repos", "a/b"), "bad_arguments")
    refused_with(capsys, ["--foundry", str(foundry), "--date", DATE], "bad_arguments")


def test_a_symlinked_roadmap_is_refused(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"elsewhere/real.md": doc(tk("RF1"))})
    (foundry / "roadmaps").mkdir()
    (foundry / "roadmaps/a.md").symlink_to(foundry / "elsewhere/real.md")
    db = make_ledger(tmp_path)
    refused_with(capsys, _argv(foundry, db, _prs_file(tmp_path)), "file_symlink")


# --- probe mode writes nothing but --out ------------------------------------------------


def test_probe_writes_nothing_but_the_out_file(tmp_path, capsys):
    files = {"roadmaps/a.md": doc(tk("WR1"), tk("WR2")), "roadmaps/b.md": doc(tk("WR3"))}
    foundry = git_foundry(tmp_path, files)
    db = make_ledger(tmp_path, closed=["WR3"])
    prs = _prs_file(tmp_path, prs_by_repo(pr(1, "feat: WR1")))
    before = snapshot(foundry)
    ledger_before = db.read_bytes()
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    out = out_dir / "proposals.tsv"
    argv = ["--foundry", str(foundry), "--files", "roadmaps/a.md", "roadmaps/b.md", "--ledger-db", str(db),
            "--prs-file", str(prs), "--out", str(out)]
    code, stdout, _ = run_main(capsys, argv)
    assert code == 0
    assert snapshot(foundry) == before and db.read_bytes() == ledger_before
    assert sorted(p.name for p in out_dir.iterdir()) == ["proposals.tsv"]
    rows = out.read_text(encoding="utf-8").split("\n")
    assert rows[0] == HEADER and rows[-1] == ""
    assert rows[1:-1] == [
        "roadmaps/a.md\t3\tWR1\tDONE\tmerged PR smithadifd/claude-toolkit#1 names it in the title: \"feat: WR1\"",
        "roadmaps/a.md\t8\tWR2\tOPEN\tno ledger item WR2 or rm-WR2; no merged PR names it",
        "roadmaps/b.md\t3\tWR3\tDONE\tledger item WR3 is closed",
    ]
    assert "## roadmaps/a.md" in stdout and "| 3 | WR1 | DONE |" in stdout


def test_out_that_cannot_be_linked_is_refused_and_leaves_no_temp_file(tmp_path, monkeypatch):
    def boom(*_args, **_kwargs):
        raise OSError("no hard links here")

    monkeypatch.setattr(mod.os, "link", boom)
    with pytest.raises(mod.ProbeRefusal) as caught:
        mod.write_new(tmp_path / "p.tsv", "x\n")
    assert caught.value.name == "out_unwritable"
    assert list(tmp_path.iterdir()) == []


def test_out_never_overwrites(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc(tk("WR1"))})
    db = make_ledger(tmp_path)
    out = tmp_path / "proposals.tsv"
    out.write_text("precious\n")
    refused_with(capsys, _argv(foundry, db, _prs_file(tmp_path), "--out", str(out)), "out_exists")
    assert out.read_text() == "precious\n"
    link = tmp_path / "link.tsv"
    link.symlink_to(tmp_path / "target.tsv")
    refused_with(capsys, _argv(foundry, db, _prs_file(tmp_path), "--out", str(link)), "out_exists")
    refused_with(capsys, _argv(foundry, db, _prs_file(tmp_path), "--out", str(tmp_path / "no" / "dir" / "x.tsv")), "out_unwritable")


def test_skip_table_and_keyless_rows_stay_out_of_the_proposals_file(tmp_path, capsys):
    text = ("# R\n\n### Ticket: no id here — t\n\nbody\n\n### Ticket: OK1 — t\n\nbody\n\n"
            "## Tickets\n\n| ID | Item |\n|---|---|\n| TB1 | row |\n")
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": text})
    db = make_ledger(tmp_path)
    out = tmp_path / "p.tsv"
    code, stdout, _ = run_main(capsys, _argv(foundry, db, _prs_file(tmp_path), "--out", str(out)))
    assert code == 0
    lines = out.read_text().splitlines()
    assert len(lines) == 2 and lines[1].split("\t")[2] == "OK1"
    assert "SKIP" in stdout and "TB1" in stdout


@pytest.mark.parametrize("name", ["_body_done_rule", "_BODY_DONE_RULES"])
def test_a_grammar_that_lost_a_name_the_probe_reads_is_a_named_refusal(monkeypatch, name):
    from ledger_import import importer

    monkeypatch.setattr(mod, "_GRAMMAR", None)
    monkeypatch.delattr(importer, name)
    with pytest.raises(mod.ProbeRefusal) as caught:
        mod._grammar()
    assert caught.value.name == "grammar_unavailable"


def test_the_table_per_file_reports_counts_and_marked_tickets(tmp_path, capsys):
    text = doc(tk("PT1"), tk("PT2", body="- Status: OPEN\n"))
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": text})
    db = make_ledger(tmp_path)
    code, stdout, _ = run_main(capsys, _argv(foundry, db, _prs_file(tmp_path)))
    assert code == 0
    assert "1 unmarked (0 DONE, 0 WEAK, 0 DEAD, 1 OPEN, 0 SKIP); 1 already marked, not probed" in stdout
    assert stdout.rstrip().splitlines()[-1].startswith("Total: 1 unmarked")


def test_cli_end_to_end_as_a_subprocess(tmp_path):
    foundry = git_foundry(tmp_path, {"roadmaps/a.md": doc(tk("E21"), tk("E22"))})
    db = make_ledger(tmp_path)
    prs = _prs_file(tmp_path, prs_by_repo(pr(4, "feat: E21 built")))
    env = {k: v for k, v in os.environ.items() if not k.startswith("LEDGER_")}
    run = subprocess.run([sys.executable, str(SCRIPT), "--foundry", str(foundry), "--files", "roadmaps/a.md",
                          "--ledger-db", str(db), "--prs-file", str(prs)],
                         capture_output=True, text=True, env=env, check=False, timeout=120)
    assert run.returncode == 0, run.stderr
    assert "| E21 | DONE |" in run.stdout and "| E22 | OPEN |" in run.stdout


# --- stamp ---------------------------------------------------------------------------------

THREE = (FIXTURES / "foundry" / "roadmaps" / "three.md").read_text(encoding="utf-8")


def evid(verdict, ident):
    return f"{verdict}\tevidence for {ident}"


def confirmed(tmp_path, rows, name="confirmed.tsv", header=HEADER, tail="\n"):
    path = tmp_path / name
    path.write_text("\n".join([header, *rows]) + tail, encoding="utf-8", newline="")
    return path


def row(file, line, ident, verdict="DONE", evidence=None):
    return f"{file}\t{line}\t{ident}\t{verdict}\t{evidence or 'evidence for ' + ident}"


def stamp_main(capsys, foundry, tsv, date=DATE):
    return run_main(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", date])


def only_added(before: str, after: str):
    old, new = before.split("\n"), after.split("\n")
    for line in old:
        new.remove(line)
    return new


def three_foundry(tmp_path):
    return write_foundry(tmp_path, {"roadmaps/three.md": THREE})


def test_stamp_writes_exactly_one_line_per_confirmed_ticket_and_nothing_else(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1", "DONE", "PR #11 names it"),
                               row("roadmaps/three.md", 15, "FX3", "OPEN", "no PR names it")])
    code, out, err = stamp_main(capsys, foundry, tsv)
    assert (code, err) == (0, "") and "stamped 2 ticket(s)" in out
    after = (foundry / "roadmaps/three.md").read_text()
    expected = THREE.replace(
        "### Ticket: FX1 — shipped by a merged pull request\n\n- **Target repo:** acme/app\n- **Size:** S\n",
        "### Ticket: FX1 — shipped by a merged pull request\n\n- **Target repo:** acme/app\n- **Size:** S\n"
        f"- Status: DONE (PR #11 names it, stamped {DATE})\n")
    expected = expected[:expected.rindex("- **Size:** S\n") + len("- **Size:** S\n")] + \
        f"- Status: OPEN (no PR names it, stamped {DATE})\n"
    assert after == expected
    assert only_added(THREE, after) == [f"- Status: DONE (PR #11 names it, stamped {DATE})",
                                        f"- Status: OPEN (no PR names it, stamped {DATE})"]


def test_stamp_leaves_a_ticket_that_is_not_in_the_confirmed_file_untouched(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 10, "FX2", "DEAD")])
    assert stamp_main(capsys, foundry, tsv)[0] == 0
    after = (foundry / "roadmaps/three.md").read_text()
    assert after.count("- Status:") == 1
    assert after.index("### Ticket: FX2") < after.index("- Status: DEAD") < after.index("### Ticket: FX3")
    assert only_added(THREE, after) == [f"- Status: DEAD (evidence for FX2, stamped {DATE})"]


def test_stamp_refuses_an_id_the_file_does_not_have(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    before = snapshot(foundry)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1"), row("roadmaps/three.md", 40, "FX9")])
    refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], "unknown_ticket")
    assert snapshot(foundry) == before  # FX1 was valid, and was not stamped either


def test_the_probe_proposals_file_is_a_valid_confirmed_file_and_stamps_every_row(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    commit_all(foundry)
    db = make_ledger(tmp_path)
    out = tmp_path / "proposals.tsv"
    prs = _prs_file(tmp_path, json.loads((FIXTURES / "prs.json").read_text()))
    argv = ["--foundry", str(foundry), "--files", "roadmaps/three.md", "--ledger-db", str(db),
            "--prs-file", str(prs), "--out", str(out)]
    assert run_main(capsys, argv)[0] == 0
    assert stamp_main(capsys, foundry, out)[0] == 0
    after = (foundry / "roadmaps/three.md").read_text()
    stamps = re.findall(rf"^- Status: (DONE|DEAD|OPEN) \(.*, stamped {DATE}\)$", after, re.M)
    assert stamps == ["DONE", "DEAD", "OPEN"]
    assert only_added(THREE, after) == [line for line in after.split("\n") if line.startswith("- Status:")]


def test_stamp_twice_is_a_no_op_and_a_different_date_is_refused(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")])
    assert stamp_main(capsys, foundry, tsv)[0] == 0
    once = snapshot(foundry)
    code, out, _ = stamp_main(capsys, foundry, tsv)
    assert code == 0 and "stamped 0 ticket(s); 1 already carried the same line" in out
    assert snapshot(foundry) == once
    refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", "2026-11-09"], "already_has_status")
    assert snapshot(foundry) == once


@pytest.mark.parametrize("marked_body", [
    "- Status: OPEN\n", "**Status:** filed\n", "- DONE\n",
])
def test_stamp_refuses_a_ticket_that_already_has_a_status_or_a_mark(tmp_path, capsys, marked_body):
    text = doc(tk("MS1", body="- **Size:** S\n" + marked_body))
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": text})
    before = snapshot(foundry)
    tsv = confirmed(tmp_path, [row("roadmaps/a.md", 3, "MS1")])
    err = refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE],
                       "already_has_status" if "Status" in marked_body else "already_marked")
    assert "MS1" in err
    assert snapshot(foundry) == before


def test_stamp_refuses_other_marks_by_name(tmp_path, capsys):
    text = doc(tk("MS1", title="x — DONE (PR #3)"), tk("MS2", body="- Closed 2026-11-01\n"))
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": text})
    for line, ident in ((3, "MS1"), (8, "MS2")):
        tsv = confirmed(tmp_path, [row("roadmaps/a.md", line, ident)], name=f"{ident}.tsv")
        refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], "already_marked")


def test_stamp_refuses_a_stale_line_a_table_row_and_an_unclosed_fence(tmp_path, capsys):
    text = ("# R\n\n### Ticket: ST1 — t\n\n- **Size:** S\n\n## Tickets\n\n| ID | Item |\n|---|---|\n| TB1 | row |\n")
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": text, "roadmaps/b.md": doc(tk("UF1"), "```\nopen\n")})
    before = snapshot(foundry)
    cases = [
        (row("roadmaps/a.md", 4, "ST1"), "stale_row"),
        (row("roadmaps/a.md", 11, "TB1"), "table_row_not_stampable"),
        (row("roadmaps/b.md", 3, "UF1"), "unclosed_fence"),
        (row("roadmaps/missing.md", 3, "ST1"), "file_unreadable"),
    ]
    for line, name in cases:
        tsv = confirmed(tmp_path, [line], name=f"{name}.tsv")
        refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], name)
    assert snapshot(foundry) == before


def test_stamp_refuses_an_id_that_heads_two_tickets(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc(tk("DP1"), tk("DP1"))})
    tsv = confirmed(tmp_path, [row("roadmaps/a.md", 3, "DP1")])
    refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], "ambiguous_ticket")


MALFORMED = {
    "bad_header": dict(header="file\tline\tid\tverdict"),
    "bad_header_case": dict(header=HEADER.upper()),
    "empty_confirmed": dict(rows=[]),
    "duplicate_row": dict(rows=[row("roadmaps/three.md", 5, "FX1"), row("roadmaps/three.md", 5, "FX1", "OPEN")]),
}

MALFORMED_ROWS = {
    "four fields": "roadmaps/three.md\t5\tFX1\tDONE",
    "six fields": "roadmaps/three.md\t5\tFX1\tDONE\te\textra",
    "blank row": "",
    "carriage return": "roadmaps/three.md\t5\tFX1\tDONE\tevidence\r",
    "lower-case verdict": "roadmaps/three.md\t5\tFX1\tdone\tevidence",
    "unknown verdict": "roadmaps/three.md\t5\tFX1\tCLOSED\tevidence",
    "verdict with a space": "roadmaps/three.md\t5\tFX1\t DONE\tevidence",
    "empty evidence": "roadmaps/three.md\t5\tFX1\tDONE\t",
    "blank evidence": "roadmaps/three.md\t5\tFX1\tDONE\t   ",
    "control char in evidence": "roadmaps/three.md\t5\tFX1\tDONE\tev\x07idence",
    "evidence too long": "roadmaps/three.md\t5\tFX1\tDONE\t" + "x" * 501,
    "zero line": "roadmaps/three.md\t0\tFX1\tDONE\tevidence",
    "signed line": "roadmaps/three.md\t+5\tFX1\tDONE\tevidence",
    "leading zero line": "roadmaps/three.md\t05\tFX1\tDONE\tevidence",
    "word line": "roadmaps/three.md\tthree\tFX1\tDONE\tevidence",
    "absolute file": "/etc/passwd\t3\tFX1\tDONE\tevidence",
    "parent-dir file": "roadmaps/../three.md\t3\tFX1\tDONE\tevidence",
    "nested file": "roadmaps/sub/three.md\t3\tFX1\tDONE\tevidence",
    "non-md file": "roadmaps/three.txt\t3\tFX1\tDONE\tevidence",
    "bare file": "three.md\t3\tFX1\tDONE\tevidence",
    "lower-case id": "roadmaps/three.md\t5\tfx1\tDONE\tevidence",
    "id with a space": "roadmaps/three.md\t5\tFX 1\tDONE\tevidence",
    "id with the reserved prefix": "roadmaps/three.md\t5\tRM-1\tDONE\tevidence",
}


@pytest.mark.parametrize("label", MALFORMED_ROWS)
def test_each_malformed_row_refuses_by_name_and_writes_nothing(tmp_path, capsys, label):
    foundry = three_foundry(tmp_path)
    before = snapshot(foundry)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 10, "FX2"), MALFORMED_ROWS[label]])
    refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], "malformed_row")
    assert snapshot(foundry) == before


@pytest.mark.parametrize("label", ["bad_header", "bad_header_case", "empty_confirmed", "duplicate_row"])
def test_confirmed_file_shape_refusals(tmp_path, capsys, label):
    foundry = three_foundry(tmp_path)
    before = snapshot(foundry)
    spec = MALFORMED[label]
    tsv = confirmed(tmp_path, spec.get("rows", [row("roadmaps/three.md", 5, "FX1")]), header=spec.get("header", HEADER))
    refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE],
                 "bad_header" if label == "bad_header_case" else label)
    assert snapshot(foundry) == before


def test_confirmed_file_that_is_missing_or_not_utf8_is_refused(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    refused_with(capsys, ["--stamp", str(tmp_path / "none.tsv"), "--foundry", str(foundry)], "confirmed_unreadable")
    binary = tmp_path / "b.tsv"
    binary.write_bytes(b"\xff\xfe")
    refused_with(capsys, ["--stamp", str(binary), "--foundry", str(foundry)], "confirmed_unreadable")
    empty = tmp_path / "empty.tsv"
    empty.write_text("")
    refused_with(capsys, ["--stamp", str(empty), "--foundry", str(foundry)], "bad_header")


def test_the_header_may_end_without_a_final_newline(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")], tail="")
    assert stamp_main(capsys, foundry, tsv)[0] == 0


def test_stamp_is_all_or_nothing_across_files(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc(tk("AN1")), "roadmaps/b.md": doc(tk("AN2"))})
    before = snapshot(foundry)
    tsv = confirmed(tmp_path, [row("roadmaps/a.md", 3, "AN1"), row("roadmaps/b.md", 9, "AN2")])
    refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], "stale_row")
    assert snapshot(foundry) == before


def test_stamp_preserves_crlf_a_missing_final_newline_and_an_empty_body(tmp_path, capsys):
    crlf = doc(tk("CR1"), tk("CR2")).replace("\n", "\r\n")
    bare_tail = "# R\n\n### Ticket: NL1 — t\n\n- **Size:** S"
    empty_body = "# R\n\n### Ticket: EB1 — t\n\n### Ticket: EB2 — u\n\n- **Size:** S\n"
    foundry = write_foundry(tmp_path, {"roadmaps/crlf.md": crlf, "roadmaps/nl.md": bare_tail,
                                       "roadmaps/eb.md": empty_body})
    tsv = confirmed(tmp_path, [row("roadmaps/crlf.md", 3, "CR1"), row("roadmaps/nl.md", 3, "NL1"),
                               row("roadmaps/eb.md", 3, "EB1")])
    assert stamp_main(capsys, foundry, tsv)[0] == 0
    crlf_after = (foundry / "roadmaps/crlf.md").read_bytes().decode()
    assert crlf_after.count("\r\n") == crlf.count("\r\n") + 1
    assert f"- Status: DONE (evidence for CR1, stamped {DATE})\r\n" in crlf_after
    assert (foundry / "roadmaps/nl.md").read_text() == bare_tail + f"\n- Status: DONE (evidence for NL1, stamped {DATE})"
    eb = (foundry / "roadmaps/eb.md").read_text()
    assert eb.split("\n")[3] == f"- Status: DONE (evidence for EB1, stamped {DATE})"
    assert eb.count("- Status:") == 1


def test_stamp_inserts_after_a_closing_fence_and_keeps_the_file_mode(tmp_path, capsys):
    text = doc(tk("FC1", body="- **Prompt:** run\n\n```sh\necho hi\n```\n"), tk("FC2"))
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": text})
    target = foundry / "roadmaps/a.md"
    target.chmod(0o640)
    tsv = confirmed(tmp_path, [row("roadmaps/a.md", 3, "FC1")])
    assert stamp_main(capsys, foundry, tsv)[0] == 0
    lines = target.read_text().split("\n")
    assert lines[lines.index("```", lines.index("```sh")) + 1].startswith("- Status: DONE")
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert not [p for p in target.parent.iterdir() if p.name.endswith(".tmp")]
    (kept,) = [p for p in target.parent.iterdir() if p.name.startswith(".stamp-displaced-")]
    assert kept.read_text() == text


def test_stamp_refuses_when_the_file_changed_after_it_was_read(tmp_path):
    target = tmp_path / "a.md"
    target.write_bytes(b"one\n")
    dfd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(mod.ProbeRefusal) as caught:
            mod.replace_atomically(dfd, "a.md", b"two\n", b"three\n")
    finally:
        os.close(dfd)
    assert caught.value.name == "file_changed_during_stamp"
    assert target.read_bytes() == b"one\n"
    assert [p.name for p in tmp_path.iterdir()] == ["a.md"]


def test_stamp_refuses_a_symlinked_roadmap_and_a_bad_date(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"elsewhere/real.md": doc(tk("SY1"))})
    (foundry / "roadmaps").mkdir()
    (foundry / "roadmaps/a.md").symlink_to(foundry / "elsewhere/real.md")
    tsv = confirmed(tmp_path, [row("roadmaps/a.md", 3, "SY1")])
    refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], "file_symlink")
    (tmp_path / "other").mkdir()
    plain = three_foundry(tmp_path / "other")
    tsv2 = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")], name="c2.tsv")
    for bad in ("2026-13-01", "20261101", "2026-1-1", "today"):
        refused_with(capsys, ["--stamp", str(tsv2), "--foundry", str(plain), "--date", bad], "bad_date")


def test_stamp_defaults_the_date_to_today(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")])
    assert run_main(capsys, ["--stamp", str(tsv), "--foundry", str(foundry)])[0] == 0
    assert re.search(r"stamped \d{4}-\d{2}-\d{2}\)$", (foundry / "roadmaps/three.md").read_text(), re.M)


def test_stamp_cannot_be_mixed_with_probe_arguments(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")])
    before = snapshot(foundry)
    for extra in (["--out", str(tmp_path / "x.tsv")], ["--since", "2026-10-20"], ["--ledger-db", "x"],
                  ["--prs-file", "x"], ["--files", "roadmaps/three.md"], ["--exclude", "a"], ["--repos", "foundry"]):
        refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), *extra], "bad_arguments")
    assert snapshot(foundry) == before


def test_stamp_does_not_import_the_ledger_or_need_the_network(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")])
    env = {"PATH": "/nonexistent", "HOME": str(tmp_path)}
    run = subprocess.run([sys.executable, str(SCRIPT), "--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE],
                         capture_output=True, text=True, env=env, check=False, timeout=120)
    assert run.returncode == 0, run.stderr


# --- fix round 2: reruns, containment, the lock, and three smaller guards ------------------


def heading_line(text, ident):
    return next(i for i, line in enumerate(text.split("\n"), 1) if line.startswith(f"### Ticket: {ident} "))


def test_rerunning_the_same_confirmed_file_after_stamping_two_tickets_of_one_file_is_a_no_op(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1"), row("roadmaps/three.md", 15, "FX3")])
    assert stamp_main(capsys, foundry, tsv)[0] == 0
    once = snapshot(foundry)
    code, out, err = stamp_main(capsys, foundry, tsv)
    assert (code, err) == (0, "") and "stamped 0 ticket(s); 2 already carried the same line" in out
    assert snapshot(foundry) == once


def test_a_stop_between_files_is_finished_by_rerunning_the_same_confirmed_file(tmp_path, capsys, monkeypatch):
    a, b = doc(tk("AN1"), tk("AN2")), doc(tk("AN3"))
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": a, "roadmaps/b.md": b})
    tsv = confirmed(tmp_path, [row("roadmaps/a.md", heading_line(a, "AN1"), "AN1"),
                               row("roadmaps/a.md", heading_line(a, "AN2"), "AN2"),
                               row("roadmaps/b.md", heading_line(b, "AN3"), "AN3")])
    real = mod.replace_atomically

    def failing(dfd, name, expect, data):
        if name == "b.md":
            raise mod.ProbeRefusal("stamp_unwritable", "disk full (simulated)")
        return real(dfd, name, expect, data)

    monkeypatch.setattr(mod, "replace_atomically", failing)
    refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], "stamp_unwritable")
    assert (foundry / "roadmaps/a.md").read_text().count("- Status:") == 2
    assert (foundry / "roadmaps/b.md").read_text() == b
    monkeypatch.setattr(mod, "replace_atomically", real)
    stopped = snapshot(foundry)
    code, out, err = stamp_main(capsys, foundry, tsv)
    assert (code, err) == (0, "") and "stamped 1 ticket(s); 2 already carried the same line" in out
    after = snapshot(foundry)
    assert after["roadmaps/a.md"] == stopped["roadmaps/a.md"]
    assert only_added(b, after["roadmaps/b.md"].decode()) == [f"- Status: DONE (evidence for AN3, stamped {DATE})"]


def test_a_symlinked_roadmaps_directory_is_refused_and_nothing_outside_is_touched(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"outside/a.md": doc(tk("LD1"))})
    (foundry / "roadmaps").symlink_to(foundry / "outside")
    before = snapshot(foundry)
    tsv = confirmed(tmp_path, [row("roadmaps/a.md", 3, "LD1")])
    err = refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], "file_symlink")
    assert "roadmaps" in err
    db = make_ledger(tmp_path)
    argv = ["--foundry", str(foundry), "--files", "roadmaps/a.md", "--ledger-db", str(db),
            "--prs-file", str(_prs_file(tmp_path))]
    refused_with(capsys, argv, "file_symlink")
    assert snapshot(foundry) == before


def test_a_foundry_named_through_a_symlink_is_the_trusted_root(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(foundry)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")])
    assert stamp_main(capsys, link, tsv)[0] == 0
    assert (foundry / "roadmaps/three.md").read_text().count("- Status:") == 1


def test_a_stamp_session_is_refused_while_another_holds_the_roadmaps_lock(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    before = snapshot(foundry)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")])
    holder = os.open(foundry / "roadmaps", os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], "stamp_busy")
        assert snapshot(foundry) == before
    finally:
        os.close(holder)
    assert stamp_main(capsys, foundry, tsv)[0] == 0


def test_a_refused_stamp_releases_the_lock(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    stale = confirmed(tmp_path, [row("roadmaps/three.md", 6, "FX1")], name="stale.tsv")
    refused_with(capsys, ["--stamp", str(stale), "--foundry", str(foundry), "--date", DATE], "stale_row")
    good = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")])
    assert stamp_main(capsys, foundry, good)[0] == 0


@pytest.mark.parametrize("hook", ["scan_file", "replace_atomically"])
def test_the_lock_spans_validation_through_replacement(tmp_path, capsys, monkeypatch, hook):
    foundry = three_foundry(tmp_path)
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")])
    other = confirmed(tmp_path, [row("roadmaps/three.md", 10, "FX2")], name="other.tsv")
    seen, entered = [], []
    real = getattr(mod, hook)

    def wrapper(*args, **kwargs):
        if not entered:
            entered.append(True)
            with pytest.raises(mod.ProbeRefusal) as caught:
                mod.stamp(str(other), foundry, DATE)
            seen.append(caught.value.name)
        return real(*args, **kwargs)

    monkeypatch.setattr(mod, hook, wrapper)
    assert stamp_main(capsys, foundry, tsv)[0] == 0
    assert seen == ["stamp_busy"]
    assert only_added(THREE, (foundry / "roadmaps/three.md").read_text()) == [
        f"- Status: DONE (evidence for FX1, stamped {DATE})"]


def test_a_ticket_whose_own_supersedes_line_names_itself_stays_open(tmp_path):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("SS1", body="- Supersedes SS1.\n"))})
    assert result["SS1"].verdict == "OPEN"


@pytest.mark.parametrize("line", [
    "- Supersedes SM1; replaces SM2.",
    "- Supersedes SM1, replaces SM2.",
    "- This replaces SM1. It also obsoletes rm-SM2.",
])
def test_every_supersession_clause_on_one_line_counts(tmp_path, line):
    text = doc(tk("SM1"), tk("SM2"), tk("SM9", body=line + "\n"))
    result, _ = probe(tmp_path, {"roadmaps/a.md": text})
    assert (result["SM1"].verdict, result["SM2"].verdict) == ("DEAD", "DEAD"), line
    assert result["SM9"].verdict == "OPEN"


def test_a_file_with_an_unclosed_fence_is_skip_and_none_of_its_headings_reach_the_proposals(tmp_path, capsys):
    files = {"roadmaps/a.md": doc(tk("UF1"), "```\nnever closed\n"), "roadmaps/b.md": doc(tk("UF2"))}
    result, proposals = probe(tmp_path, files)
    assert [(p.file, p.verdict) for p in proposals] == [("roadmaps/a.md", "SKIP"), ("roadmaps/b.md", "OPEN")]
    assert "UF1" not in result
    foundry = write_foundry(tmp_path / "cli", files)
    out = tmp_path / "proposals.tsv"
    argv = ["--foundry", str(foundry), "--files", "roadmaps/a.md", "roadmaps/b.md",
            "--ledger-db", str(make_ledger(tmp_path)), "--prs-file", str(_prs_file(tmp_path)), "--out", str(out)]
    assert run_main(capsys, argv)[0] == 0
    rows = out.read_text().split("\n")
    assert [r.split("\t")[2] for r in rows[1:] if r] == ["UF2"]


@pytest.mark.parametrize("rel", ["a.md", "roadmaps/", "roadmaps/a/b.md", "roadmaps/..", "roadmaps/.", "elsewhere/a.md"])
def test_a_path_that_is_not_roadmaps_name_is_refused_before_any_open(rel):
    with pytest.raises(mod.ProbeRefusal) as caught:
        mod._leaf(rel)
    assert caught.value.name == "bad_file"


def test_stamp_names_a_foundry_that_is_gone_and_one_without_a_roadmaps_directory(tmp_path, capsys):
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")])
    refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(tmp_path / "gone"), "--date", DATE], "foundry_missing")
    (tmp_path / "bare").mkdir()
    refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(tmp_path / "bare"), "--date", DATE], "file_unreadable")


def test_a_directory_where_a_roadmap_should_be_is_refused_as_not_a_regular_file(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"roadmaps/other.md": doc(tk("DR1"))})
    (foundry / "roadmaps/a.md").mkdir()
    tsv = confirmed(tmp_path, [row("roadmaps/a.md", 3, "DR1")])
    err = refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], "file_unreadable")
    assert "not a regular file" in err


def test_a_temporary_name_that_is_taken_is_a_named_refusal_and_the_taken_file_survives(tmp_path, capsys, monkeypatch):
    foundry = three_foundry(tmp_path)
    taken = foundry / f"roadmaps/.stamp-{os.getpid()}-fixed.tmp"
    taken.write_text("someone else's file\n")
    before = snapshot(foundry)
    monkeypatch.setattr(mod.uuid, "uuid4", lambda: type("U", (), {"hex": "fixed"})())
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")])
    refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], "stamp_unwritable")
    assert snapshot(foundry) == before


# --- fix round 3: the install never replaces bytes the stamp did not read ---------------------


def inject(monkeypatch, *steps):
    """Run each step's action at its point in the install, through real ``os`` calls.

    A step is (names, action) or (names, action, after): the action runs just before (or, with
    ``after``, just after) the first call to one of the named ``os`` functions that comes once
    the previous step has run. It stands for an unsandboxed editor saving at that moment.
    """
    state = {"next": 0}
    for fname in sorted({n for step in steps for n in step[0]}):
        real = getattr(os, fname)

        def wrapper(*args, _real=real, _fname=fname, **kwargs):
            index = state["next"]
            if index < len(steps) and _fname in steps[index][0]:
                state["next"] = index + 1
                after = len(steps[index]) > 2 and steps[index][2]
                if not after:
                    steps[index][1]()
                result = _real(*args, **kwargs)
                if after:
                    steps[index][1]()
                return result
            return _real(*args, **kwargs)

        monkeypatch.setattr(os, fname, wrapper)
    return state


def displaced_files(directory):
    return sorted(p for p in directory.iterdir() if p.name.startswith(".stamp-displaced-"))


def one_stamp_argv(tmp_path, foundry):
    tsv = confirmed(tmp_path, [row("roadmaps/three.md", 5, "FX1")])
    return ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE]


EDITOR = b"# an editor saved this while the stamp ran\n"


@pytest.mark.parametrize("how", ["in_place", "atomic_save"])
def test_a_save_between_the_final_read_and_the_install_survives_and_the_stamp_refuses(tmp_path, capsys, monkeypatch, how):
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"

    def save():
        if how == "in_place":
            target.write_bytes(EDITOR)
        else:
            side = target.with_name("editor.tmp")
            side.write_bytes(EDITOR)
            os.replace(side, target)

    state = inject(monkeypatch, (("rename", "replace"), save))
    err = refused_with(capsys, one_stamp_argv(tmp_path, foundry), "file_changed_during_stamp")
    assert state["next"] == 1
    assert target.read_bytes() == EDITOR
    assert "put back" in err
    assert sorted(p.name for p in target.parent.iterdir()) == ["three.md"]


def test_a_file_that_appears_at_the_name_while_the_stamp_installs_is_not_replaced(tmp_path, capsys, monkeypatch):
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"
    state = inject(monkeypatch, (("link", "replace"), lambda: target.write_bytes(EDITOR)))
    err = refused_with(capsys, one_stamp_argv(tmp_path, foundry), "file_changed_during_stamp")
    assert state["next"] == 1
    assert target.read_bytes() == EDITOR
    (kept,) = displaced_files(target.parent)
    assert kept.read_bytes() == THREE.encode("utf-8")
    assert f"roadmaps/{kept.name}" in err
    assert not [p for p in target.parent.iterdir() if p.name.endswith(".tmp")]


def test_a_second_save_that_blocks_the_put_back_is_left_alone_and_the_displaced_bytes_are_named(tmp_path, capsys, monkeypatch):
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"
    later = b"# a third writer created this\n"
    state = inject(monkeypatch,
                   (("rename", "replace"), lambda: target.write_bytes(EDITOR)),
                   (("link", "rename"), lambda: target.write_bytes(later)))
    err = refused_with(capsys, one_stamp_argv(tmp_path, foundry), "file_changed_during_stamp")
    assert state["next"] == 2
    assert target.read_bytes() == later
    (kept,) = displaced_files(target.parent)
    assert kept.read_bytes() == EDITOR
    assert f"roadmaps/{kept.name}" in err and "could not be put back" in err


def test_a_write_to_the_displaced_file_after_the_install_keeps_it_and_refuses(tmp_path, capsys, monkeypatch):
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"
    late = b"# written through a descriptor opened before the move\n"
    state = inject(monkeypatch, (("link",), lambda: displaced_files(target.parent)[0].write_bytes(late), True))
    err = refused_with(capsys, one_stamp_argv(tmp_path, foundry), "displaced_bytes_changed")
    assert state["next"] == 1
    assert only_added(THREE, target.read_text()) == [f"- Status: DONE (evidence for FX1, stamped {DATE})"]
    (kept,) = displaced_files(target.parent)
    assert kept.read_bytes() == late
    assert f"roadmaps/{kept.name}" in err


def test_a_symlink_saved_over_the_roadmap_is_put_back_as_a_symlink(tmp_path, capsys, monkeypatch):
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"
    elsewhere = foundry / "elsewhere.md"
    elsewhere.write_bytes(EDITOR)

    def swap():
        target.unlink()
        target.symlink_to(elsewhere)

    state = inject(monkeypatch, (("rename", "replace"), swap))
    refused_with(capsys, one_stamp_argv(tmp_path, foundry), "file_changed_during_stamp")
    assert state["next"] == 1
    assert target.is_symlink() and os.readlink(target) == str(elsewhere)
    assert elsewhere.read_bytes() == EDITOR
    assert sorted(p.name for p in target.parent.iterdir()) == ["three.md"]


def test_a_successful_install_keeps_the_displaced_file_names_it_and_leaves_no_temporary_file(tmp_path, capsys):
    foundry = three_foundry(tmp_path)
    code, out, err = run_main(capsys, one_stamp_argv(tmp_path, foundry))
    assert (code, err) == (0, "")
    (kept,) = displaced_files(foundry / "roadmaps")
    assert sorted(p.name for p in (foundry / "roadmaps").iterdir()) == sorted(["three.md", kept.name])
    assert kept.read_bytes() == THREE.encode("utf-8")
    assert out.splitlines() == [
        f"roadmaps/three.md: stamped 1 ticket(s); the file as it was before is kept at roadmaps/{kept.name}",
        "stamped 1 ticket(s); 0 already carried the same line"]


def test_a_supersession_list_joined_to_the_next_clause_by_and_keeps_every_id(tmp_path):
    text = doc(tk("SN1"), tk("SN2"), tk("SN3"), tk("SN4"),
               tk("SN9", body="- Supersedes SN1, SN2 and replaces SN3 & obsoletes SN4.\n"))
    result, _ = probe(tmp_path, {"roadmaps/a.md": text})
    assert [result[i].verdict for i in ("SN1", "SN2", "SN3", "SN4")] == ["DEAD"] * 4
    assert result["SN9"].verdict == "OPEN"


def test_and_followed_by_anything_but_a_supersession_verb_does_not_end_the_clause(tmp_path):
    text = doc(tk("SO1"), tk("SO2"), tk("SO9", body="- Supersedes SO1 and keeps SO2.\n"))
    result, _ = probe(tmp_path, {"roadmaps/a.md": text})
    assert (result["SO1"].verdict, result["SO2"].verdict) == ("OPEN", "OPEN")


def test_supersession_between_files_with_the_same_date_is_not_later(tmp_path):
    files = {"roadmaps/one-2026-10-30.md": doc(tk("SD1")),
             "roadmaps/two-2026-10-30.md": doc(tk("SD2", body="- Supersedes SD1.\n"))}
    result, _ = probe(tmp_path, files)
    assert result["SD1"].verdict == "OPEN"


def test_an_install_that_cannot_link_refuses_and_names_the_original_it_kept(tmp_path, capsys, monkeypatch):
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"

    def no_links(*args, **kwargs):
        raise PermissionError(1, "hard links are not allowed here")

    monkeypatch.setattr(os, "link", no_links)
    err = refused_with(capsys, one_stamp_argv(tmp_path, foundry), "stamp_unwritable")
    (kept,) = displaced_files(target.parent)
    assert kept.read_bytes() == THREE.encode("utf-8")
    assert f"roadmaps/{kept.name}" in err
    assert not [p for p in target.parent.iterdir() if p.name.endswith(".tmp")]


def test_a_roadmap_deleted_before_it_can_be_set_aside_is_a_named_refusal(tmp_path, capsys, monkeypatch):
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"
    state = inject(monkeypatch, (("rename", "replace"), target.unlink))
    err = refused_with(capsys, one_stamp_argv(tmp_path, foundry), "file_changed_during_stamp")
    assert state["next"] == 1
    assert "could not be set aside" in err
    assert list(target.parent.iterdir()) == []


def test_a_dated_file_does_not_supersede_a_ticket_of_an_undated_file(tmp_path):
    files = {"roadmaps/plain.md": doc(tk("SG1")),
             "roadmaps/redo-2026-11-01.md": doc(tk("SG2", body="- Supersedes SG1.\n"))}
    result, _ = probe(tmp_path, files)
    assert result["SG1"].verdict == "OPEN"


def test_a_roadmaps_directory_swapped_for_a_symlink_after_the_check_is_still_refused(tmp_path, capsys, monkeypatch):
    foundry = three_foundry(tmp_path)
    outside = tmp_path / "outside"
    shutil.copytree(foundry / "roadmaps", outside)
    before = snapshot(outside)

    def swap():
        os.rename(foundry / "roadmaps", tmp_path / "moved")
        (foundry / "roadmaps").symlink_to(outside)

    real_stat, swapped = os.stat, []

    def stat_then_swap(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if path == "roadmaps" and not swapped:
            swapped.append(True)
            swap()
        return result

    monkeypatch.setattr(os, "stat", stat_then_swap)
    code, out, err = run_main(capsys, one_stamp_argv(tmp_path, foundry))
    assert swapped
    assert code == 2 and "refused" in err, (code, out, err)
    assert snapshot(outside) == before


# --- fix round 4: a stop inside the install, and the displaced file is never removed -------------


def interrupt():
    raise KeyboardInterrupt


@pytest.mark.parametrize("where", ["just_after_the_move", "just_before_the_install"])
def test_an_interrupt_between_the_move_and_the_install_puts_the_file_back_and_a_rerun_stamps(
        tmp_path, capsys, monkeypatch, where):
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"
    if where == "just_after_the_move":
        state = inject(monkeypatch, (("rename", "replace"), interrupt, True))
    else:
        state = inject(monkeypatch, (("link",), interrupt))
    with pytest.raises(KeyboardInterrupt):
        mod.main(one_stamp_argv(tmp_path, foundry))
    assert state["next"] == 1
    assert target.read_bytes() == THREE.encode("utf-8")
    assert sorted(p.name for p in target.parent.iterdir()) == ["three.md"]
    assert capsys.readouterr().err == ""
    code, out, err = run_main(capsys, one_stamp_argv(tmp_path, foundry))
    assert (code, err) == (0, ""), (code, out, err)
    assert "stamped 1 ticket(s); 0 already carried the same line" in out
    assert only_added(THREE, target.read_text()) == [f"- Status: DONE (evidence for FX1, stamped {DATE})"]


def test_an_interrupt_after_the_name_was_taken_leaves_the_new_file_and_names_the_kept_one(tmp_path, capsys, monkeypatch):
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"

    def save_then_interrupt():
        target.write_bytes(EDITOR)
        raise KeyboardInterrupt

    state = inject(monkeypatch, (("link",), save_then_interrupt))
    with pytest.raises(KeyboardInterrupt):
        mod.main(one_stamp_argv(tmp_path, foundry))
    assert state["next"] == 1
    assert target.read_bytes() == EDITOR
    (kept,) = displaced_files(target.parent)
    assert kept.read_bytes() == THREE.encode("utf-8")
    err = capsys.readouterr().err
    assert f"kept at roadmaps/{kept.name}" in err and "roadmaps/three.md" in err
    assert not [p for p in target.parent.iterdir() if p.name.endswith(".tmp")]


def test_an_install_link_that_fails_puts_the_file_back_and_a_rerun_stamps(tmp_path, capsys, monkeypatch):
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"
    real_link = os.link

    def no_link_from_the_temporary_file(src, *args, **kwargs):
        if str(src).endswith(".tmp"):
            raise OSError(28, "No space left on device (simulated)")
        return real_link(src, *args, **kwargs)

    monkeypatch.setattr(os, "link", no_link_from_the_temporary_file)
    err = refused_with(capsys, one_stamp_argv(tmp_path, foundry), "stamp_unwritable")
    assert "put back as it was found" in err
    assert target.read_bytes() == THREE.encode("utf-8")
    assert sorted(p.name for p in target.parent.iterdir()) == ["three.md"]
    monkeypatch.setattr(os, "link", real_link)
    code, out, err = run_main(capsys, one_stamp_argv(tmp_path, foundry))
    assert (code, err) == (0, ""), (code, out, err)
    assert only_added(THREE, target.read_text()) == [f"- Status: DONE (evidence for FX1, stamped {DATE})"]


def test_a_late_write_through_a_descriptor_held_across_the_move_stays_at_the_named_path(tmp_path, capsys, monkeypatch):
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"
    late = b"# saved through a descriptor opened before the stamp, after its last read\n"
    held = os.open(target, os.O_RDWR)

    def write_late():
        os.ftruncate(held, 0)
        os.pwrite(held, late, 0)
        os.fsync(held)

    try:
        # after the install link, at the next unlink: past the second read of the displaced file
        state = inject(monkeypatch, (("link",), lambda: None, True), (("unlink",), write_late))
        code, out, err = run_main(capsys, one_stamp_argv(tmp_path, foundry))
    finally:
        os.close(held)
    assert state["next"] == 2
    assert (code, err) == (0, ""), (code, out, err)
    assert only_added(THREE, target.read_text()) == [f"- Status: DONE (evidence for FX1, stamped {DATE})"]
    named = re.search(r"^roadmaps/three\.md: stamped 1 ticket\(s\); the file as it was before is kept at (\S+)$", out, re.M)
    assert named, out
    assert (foundry / named.group(1)).read_bytes() == late


# --- RF1b: an interrupt inside the put back itself ---------------------------------------------


def interrupt_the_link_back(monkeypatch, after, install_fails=False):
    """Raise KeyboardInterrupt at the first link of the displaced ``.bak`` file back to its name.

    ``after`` False raises before that link runs (the name is still empty); True raises once it
    has run and before the ``.bak`` name is dropped. ``install_fails`` makes the install link
    (from the ``.tmp`` file) fail with ENOSPC, which is what sends the stamp to ``_link_back``.
    Every later link is the real one, so the rollback's own link back runs for real.
    """
    real_link, fired = os.link, []

    def link(src, dst, *args, **kwargs):
        if install_fails and str(src).endswith(".tmp"):
            raise OSError(28, "No space left on device (simulated)")
        if str(src).endswith(".bak") and not fired:
            fired.append(src)
            if not after:
                raise KeyboardInterrupt
            real_link(src, dst, *args, **kwargs)
            raise KeyboardInterrupt
        return real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "link", link)
    return fired, real_link


@pytest.mark.parametrize("after", [False, True], ids=["before_the_link_back", "after_the_link_back"])
@pytest.mark.parametrize("path", ["unreadable_after_the_move", "changed_after_the_move", "install_link_failed"])
def test_an_interrupt_inside_the_put_back_still_restores_the_name(tmp_path, capsys, monkeypatch, path, after):
    """_put_back (an unreadable or a changed moved file) and _link_back (a failed install link)
    each run with the roadmap only at its .bak name; a Ctrl-C there must still leave the name
    holding the moved file, the .bak name gone and stderr quiet."""
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"
    elsewhere = foundry / "elsewhere.md"
    elsewhere.write_bytes(EDITOR)

    def swap_for_a_symlink():
        target.unlink()
        target.symlink_to(elsewhere)

    if path == "unreadable_after_the_move":  # the moved file is a symlink: _read_leaf refuses
        state = inject(monkeypatch, (("rename", "replace"), swap_for_a_symlink))
    elif path == "changed_after_the_move":  # the moved bytes are not the bytes the stamp read
        state = inject(monkeypatch, (("rename", "replace"), lambda: target.write_bytes(EDITOR)))
    else:
        state = {"next": 1}
    fired, real_link = interrupt_the_link_back(monkeypatch, after, install_fails=path == "install_link_failed")
    with pytest.raises(KeyboardInterrupt):
        mod.main(one_stamp_argv(tmp_path, foundry))
    assert state["next"] == 1 and len(fired) == 1
    assert sorted(p.name for p in target.parent.iterdir()) == ["three.md"]
    assert capsys.readouterr().err == ""
    if path == "unreadable_after_the_move":
        assert target.is_symlink() and os.readlink(target) == str(elsewhere)
        assert elsewhere.read_bytes() == EDITOR
    elif path == "changed_after_the_move":
        assert target.read_bytes() == EDITOR
    else:
        assert target.read_bytes() == THREE.encode("utf-8")
        monkeypatch.setattr(os, "link", real_link)
        code, out, err = run_main(capsys, one_stamp_argv(tmp_path, foundry))
        assert (code, err) == (0, ""), (code, out, err)
        assert only_added(THREE, target.read_text()) == [f"- Status: DONE (evidence for FX1, stamped {DATE})"]


def test_a_refusal_raised_between_the_move_and_the_install_is_reported_once(tmp_path, capsys, monkeypatch):
    """The rollback stays armed through the put back, but a refusal raised in that window has
    already linked the file back or names the .bak itself; it must not also run the interrupt
    rollback, which would add a second, wrong "stopped while stamping" line."""
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"
    state = inject(monkeypatch, (("link", "replace"), lambda: target.write_bytes(EDITOR)))
    err = refused_with(capsys, one_stamp_argv(tmp_path, foundry), "file_changed_during_stamp")
    assert state["next"] == 1
    assert "stopped while stamping" not in err
    assert len(err.splitlines()) == 1, err
    assert target.read_bytes() == EDITOR


# --- RF1b round 2: a second interrupt inside the rollback ----------------------------------------


@pytest.mark.parametrize("second_after", [False, True], ids=["before_its_link", "after_its_link"])
def test_a_second_interrupt_inside_the_rollback_names_the_kept_file(tmp_path, capsys, monkeypatch, second_after):
    """The install link fails, a first Ctrl-C lands in the put back (_link_back), and a second
    lands in the rollback's own link back (_restore_on_stop): the roadmap may then be only at its
    .bak, so stderr must name that .bak, and the first interrupt is the one that escapes."""
    foundry = three_foundry(tmp_path)
    target = foundry / "roadmaps/three.md"
    real_link, fired = os.link, []

    def link(src, dst, *args, **kwargs):
        if str(src).endswith(".tmp"):
            raise OSError(28, "No space left on device (simulated)")
        if str(src).endswith(".bak") and len(fired) < 2:
            fired.append(src)
            if len(fired) == 1:
                raise KeyboardInterrupt("first")  # in _link_back, before its link runs
            if second_after:
                real_link(src, dst, *args, **kwargs)
            raise KeyboardInterrupt("second")  # in _restore_on_stop's link back
        return real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "link", link)
    with pytest.raises(KeyboardInterrupt) as stopped:
        mod.main(one_stamp_argv(tmp_path, foundry))
    assert stopped.value.args == ("first",)
    assert len(fired) == 2
    (kept,) = displaced_files(target.parent)
    assert kept.read_bytes() == THREE.encode("utf-8")
    err = capsys.readouterr().err
    assert err.splitlines() == [
        "roadmap-status-probe: stopped again while putting roadmaps/three.md back; if it is "
        f"missing, the version the stamp read is kept at roadmaps/{kept.name}"], err
    names = sorted(p.name for p in target.parent.iterdir())
    if second_after:  # the name is back; the .bak name was not yet dropped
        assert names == sorted([kept.name, "three.md"])
        assert target.read_bytes() == THREE.encode("utf-8")
    else:  # the name is empty: only the .bak holds the roadmap
        assert names == [kept.name]


# --- completion evidence binds to its ticket, and every heading form is read --------------------
#
# These run the probe end to end on a committed foundry checkout: the heading lines carry the
# commit time ``HEADING_COMMIT`` unless a test says otherwise, so a pull request merged after it
# binds by date.

_TABLE_ROW = re.compile(r"^\| (\d+) \| (\S+) \| ([A-Z]+) \| (.*) \|$")
FOUNDRY_TARGET = "- **Target repo:** smithadifd/foundry\n- **Size:** S\n"
LATER = "2026-11-05T00:00:00Z"


def table_rows(out):
    """{id: (verdict, evidence)} from the printed tables."""
    rows = {}
    for line in out.splitlines():
        match = _TABLE_ROW.match(line)
        if match:
            rows[match.group(2)] = (match.group(3), match.group(4))
    return rows


def cli_rows(tmp_path, capsys, files, prs=(), closed=(), opened=(), when=HEADING_COMMIT, extra=()):
    """Probe ``files`` on a foundry committed at ``when``; returns ({id: (verdict, evidence)}, stdout)."""
    foundry = git_foundry(tmp_path, files, when)
    db = make_ledger(tmp_path, closed, opened)
    argv = ["--foundry", str(foundry), "--files", *sorted(files), "--ledger-db", str(db),
            "--prs-file", str(_prs_file(tmp_path, prs_by_repo(*prs))), *extra]
    code, out, err = run_main(capsys, argv)
    assert code == 0, err
    return table_rows(out), out


# HARDEN1 part 1: Unicode-aware token boundaries.


@pytest.mark.parametrize("title", [
    "fix caféLS1 handling",
    "fix caféLS1 handling",  # a decomposed café: e plus a combining acute accent
    "fix LS1é handling",
    "fix LS1́ handling",
    "fix ٣LS1 handling",  # an Arabic-Indic digit
    "fix ΩLS1 handling",  # a Greek capital letter
])
def test_an_id_glued_to_a_non_ascii_letter_digit_or_mark_proposes_nothing(tmp_path, capsys, title):
    rows, _ = cli_rows(tmp_path, capsys, {"roadmaps/a.md": doc(tk("LS1"))}, prs=[pr(4, title, merged=LATER)])
    assert rows["LS1"] == ("OPEN", "no ledger item LS1 or rm-LS1; no merged PR names it"), title


@pytest.mark.parametrize("title", ["fix café LS1 handling", "fix LS1 é handling", "fix «LS1» handling",
                                   "fix café, LS1 handling"])
def test_an_id_beside_non_ascii_text_but_not_glued_to_it_still_matches(tmp_path, capsys, title):
    rows, _ = cli_rows(tmp_path, capsys, {"roadmaps/a.md": doc(tk("LS1"))}, prs=[pr(4, title, merged=LATER)])
    assert rows["LS1"][0] == "DONE", title


# HARDEN1 part 3: Git's path list reaches the no-follow reader.


def test_a_committed_dangling_symlink_under_roadmaps_is_refused_file_symlink(tmp_path, capsys):
    repo = tmp_path / "foundry"
    (repo / "roadmaps").mkdir(parents=True)
    (repo / "roadmaps" / "a.md").write_text(doc(tk("SY1")))
    os.symlink("missing-target.md", repo / "roadmaps" / "broken.md")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "a dangling symlink", when="2026-11-03T12:00:00+0000")
    assert mod.select_files(repo, "2026-10-20", mod.DEFAULT_EXCLUDES) == ["roadmaps/a.md", "roadmaps/broken.md"]
    db = make_ledger(tmp_path)
    argv = ["--foundry", str(repo), "--since", "2026-10-20", "--ledger-db", str(db),
            "--prs-file", str(_prs_file(tmp_path))]
    err = refused_with(capsys, argv, "file_symlink")
    assert "roadmaps/broken.md" in err


def test_a_dangling_symlink_named_with_files_is_refused_file_symlink_not_file_missing(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc(tk("SY1"))})
    os.symlink("missing-target.md", foundry / "roadmaps" / "broken.md")
    db = make_ledger(tmp_path)
    argv = ["--foundry", str(foundry), "--files", "roadmaps/broken.md", "--ledger-db", str(db),
            "--prs-file", str(_prs_file(tmp_path))]
    err = refused_with(capsys, argv, "file_symlink")
    assert "roadmaps/broken.md" in err


# HARDEN2 rule 1: a body-only mention is WEAK.


def test_a_body_only_hit_reads_weak_with_the_pull_request(tmp_path, capsys):
    out_file = tmp_path / "proposals.tsv"
    rows, out = cli_rows(tmp_path, capsys, {"roadmaps/a.md": doc(tk("WK1"), tk("WK2"))},
                         prs=[pr(5, "chore: unrelated", body="Follow-up: WK1 stays open.", merged=LATER)],
                         extra=("--out", str(out_file)))
    assert rows["WK1"][0] == "WEAK"
    assert 'merged PR smithadifd/claude-toolkit#5 names it in the body only: "chore: unrelated"' in rows["WK1"][1]
    assert rows["WK2"][0] == "OPEN"
    assert "2 unmarked (0 DONE, 1 WEAK, 0 DEAD, 1 OPEN, 0 SKIP); 0 already marked, not probed" in out
    assert [line.split("\t")[2] for line in out_file.read_text().splitlines()[1:]] == ["WK2"]


def test_a_dead_file_header_outranks_a_body_mention_and_a_title_hit_outranks_both(tmp_path):
    header = "# Old\n\n> SUPERSEDED by roadmaps/new.md on 2026-10-30.\n\n"
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("WD1"), tk("WD2"), header=header)},
                      prs=[pr(1, "chore: x", body="see WD1"), pr(2, "feat: WD2", body="see WD2")])
    assert verdicts(result) == {"WD1": "DEAD", "WD2": "DONE"}


# HARDEN2 rule 2: foundry pull requests.


def test_a_roadmaps_only_foundry_pull_request_is_not_evidence(tmp_path, capsys):
    files = {"roadmaps/a.md": doc(tk("FD1", body=FOUNDRY_TARGET), tk("FD2", body=FOUNDRY_TARGET))}
    prs = [pr(7, "docs(roadmaps): FD1 amendment, FD2 rescope", repo="foundry", merged=LATER,
              files=["roadmaps/a.md", "roadmaps/b.md"]),
           pr(8, "docs: FD2 standard", repo="foundry", merged=LATER, files=["roadmaps/a.md", "standards/x.md"])]
    rows, _ = cli_rows(tmp_path, capsys, files, prs=prs)
    assert rows["FD1"][0] == "OPEN"
    assert ("merged PR smithadifd/foundry#7 names it but does not count: "
            "a foundry PR that touches only roadmaps/") in rows["FD1"][1]
    assert rows["FD2"][0] == "DONE" and "smithadifd/foundry#8" in rows["FD2"][1]


@pytest.mark.parametrize("body", [
    "- **Target repo:** acme/app\n",
    "- **Size:** S\n",
    "- **Target repo:** smithadifd/foundry-tools\n",
    "- **Target repo:** claude-toolkit (reads foundry/roadmaps)\n",
    "- **Target repo:** other/foundry\n",
])
def test_a_foundry_pull_request_is_not_evidence_for_a_ticket_another_repo_owns(tmp_path, capsys, body):
    prs = [pr(8, "feat: FT1 lands", repo="foundry", merged=LATER, files=["standards/x.md"])]
    rows, _ = cli_rows(tmp_path, capsys, {"roadmaps/a.md": doc(tk("FT1", body=body))}, prs=prs)
    assert rows["FT1"][0] == "OPEN", body
    assert "a foundry PR, and the ticket's target repo is not foundry" in rows["FT1"][1]


@pytest.mark.parametrize("target", ["smithadifd/foundry", "foundry", "`foundry` + claude-toolkit",
                                    "claude-toolkit, foundry (`standards/`)"])
def test_a_foundry_pull_request_counts_for_a_ticket_that_targets_foundry(tmp_path, capsys, target):
    prs = [pr(8, "feat: FT1 lands", repo="foundry", merged=LATER, files=["roadmaps/a.md", "standards/x.md"])]
    body = f"- **Target repo:** {target}\n- **Size:** S\n"
    rows, _ = cli_rows(tmp_path, capsys, {"roadmaps/a.md": doc(tk("FT1", body=body))}, prs=prs)
    assert rows["FT1"][0] == "DONE", target


def test_a_foundry_pull_request_without_its_changed_files_is_not_evidence(tmp_path, capsys):
    rows, _ = cli_rows(tmp_path, capsys, {"roadmaps/a.md": doc(tk("FN1", body=FOUNDRY_TARGET))},
                       prs=[pr(8, "feat: FN1", repo="foundry", merged=LATER)])
    assert rows["FN1"][0] == "OPEN"
    assert "a foundry PR whose changed files are not known" in rows["FN1"][1]


@pytest.mark.parametrize("files", ["roadmaps/a.md", [1], [{"path": 3}], [{}], [{"path": ""}], None,
                                   {"path": "x"}, [{"name": "x"}]])
def test_a_malformed_files_value_is_refused(files):
    record = {"number": 7, "title": "t", "body": "", "mergedAt": MERGED, "files": files}
    with pytest.raises(mod.ProbeRefusal) as caught:
        mod.build_pr_index({"smithadifd/foundry": [record]})
    assert caught.value.name == "pr_record_malformed"


def test_gh_fetch_asks_for_changed_files_from_foundry_only(tmp_path, monkeypatch):
    bin_dir, log = _stub_gh(tmp_path, "echo '[]'")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    mod.gh_fetch("smithadifd/foundry")
    mod.gh_fetch("smithadifd/claude-toolkit")
    calls = log.read_text().splitlines()
    assert calls[0].endswith("--json number,title,body,mergedAt,files")
    assert calls[1].endswith("--json number,title,body,mergedAt")


# HARDEN2 rule 3: bind the id to its wave.


def test_rm_x_open_with_x_closed_reads_open(tmp_path, capsys):
    rows, _ = cli_rows(tmp_path, capsys, {"roadmaps/a.md": doc(tk("EL1"), tk("EL2"))},
                       closed=["EL1", "rm-EL2"], opened=["rm-EL1", "EL2"])
    assert rows["EL1"][0] == "OPEN"
    assert "ledger rm-EL1 is open (bare EL1 is closed, not counted: rm-EL1 binds the id to this wave)" in rows["EL1"][1]
    assert rows["EL2"] == ("DONE", "ledger item rm-EL2 is closed")


def test_a_pull_request_merged_before_the_heading_existed_is_not_evidence(tmp_path, capsys):
    # An earlier queue used the short id CS1; this wave's CS1 heading was added on 2026-11-03.
    prs = [pr(324, "feat: CS1 from the earlier queue", merged="2026-10-02T00:00:00Z"),
           pr(325, "feat: CS1 again, the same moment the heading landed", merged="2026-11-03T12:00:00Z")]
    rows, _ = cli_rows(tmp_path, capsys, {"roadmaps/a.md": doc(tk("CS1"))}, prs=prs,
                       when="2026-11-03T12:00:00+0000")
    assert rows["CS1"][0] == "OPEN"
    assert ("merged PR smithadifd/claude-toolkit#324 names it but does not count: it merged 2026-10-02T00:00:00Z, "
            "before the heading line was added (2026-11-03T12:00:00Z) (+1 more set aside)") in rows["CS1"][1]


def test_a_pull_request_merged_after_the_heading_was_added_is_evidence(tmp_path, capsys):
    prs = [pr(324, "feat: CS1 from the earlier queue", merged="2026-10-02T00:00:00Z"),
           pr(400, "feat: CS1 for this wave", merged="2026-11-03T12:00:01Z")]
    rows, _ = cli_rows(tmp_path, capsys, {"roadmaps/a.md": doc(tk("CS1"))}, prs=prs,
                       when="2026-11-03T12:00:00+0000")
    assert rows["CS1"][0] == "DONE"
    assert "smithadifd/claude-toolkit#400" in rows["CS1"][1]


@pytest.mark.parametrize("merged", ["yesterday", "2026-11-05T00:00:00", "2026-11-05"])
def test_a_merge_time_that_is_not_an_iso_time_with_a_zone_binds_nothing(tmp_path, capsys, merged):
    rows, _ = cli_rows(tmp_path, capsys, {"roadmaps/a.md": doc(tk("MT1"))}, prs=[pr(4, "feat: MT1", merged=merged)])
    assert rows["MT1"][0] == "OPEN", merged
    assert "is not an ISO time with a zone" in rows["MT1"][1]


def test_a_heading_line_that_is_not_committed_binds_no_pull_request(tmp_path, capsys):
    foundry = git_foundry(tmp_path, {"roadmaps/a.md": doc(tk("NC1"))})
    path = foundry / "roadmaps/a.md"
    path.write_text(path.read_text() + tk("NC2"))
    db = make_ledger(tmp_path, closed=["NC3"])
    prs = _prs_file(tmp_path, prs_by_repo(pr(1, "feat: NC1 and NC2", merged=LATER)))
    code, out, err = run_main(capsys, _argv(foundry, db, prs))
    assert code == 0, err
    rows = table_rows(out)
    assert rows["NC1"][0] == "DONE"
    assert rows["NC2"][0] == "OPEN"
    assert "the heading's commit time is unknown (the heading line is not committed)" in rows["NC2"][1]


def test_a_foundry_git_cannot_blame_binds_no_pull_request_but_the_ledger_still_counts(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc(tk("NG1"), tk("NG2"))})
    db = make_ledger(tmp_path, closed=["NG2"])
    prs = _prs_file(tmp_path, prs_by_repo(pr(1, "feat: NG1 and NG2", merged=LATER)))
    code, out, err = run_main(capsys, _argv(foundry, db, prs))
    assert code == 0, err
    rows = table_rows(out)
    assert rows["NG1"][0] == "OPEN"
    assert "the heading's commit time is unknown (git blame failed:" in rows["NG1"][1]
    assert rows["NG2"][0] == "DONE"


def test_heading_times_blame_the_bytes_the_probe_read_not_the_file_on_disk(tmp_path):
    foundry = git_foundry(tmp_path, {"roadmaps/a.md": doc(tk("HB1"))})
    on_disk = (foundry / "roadmaps/a.md").read_text()
    # Two uncommitted lines above the heading: the read bytes put HB1 at line 5, not 3.
    moved = on_disk.replace("### Ticket: HB1", "new line\n\n### Ticket: HB1")
    scan = mod.scan_file(moved, "roadmaps/a.md")
    times = mod.heading_times(foundry, scan, moved.encode("utf-8"))
    assert times == {("roadmaps/a.md", 5): HEADING_ADDED}
    # A heading the read bytes changed is not committed, though line 3 on disk is.
    renamed = on_disk.replace("### Ticket: HB1 — a ticket", "### Ticket: HB1 — a renamed ticket")
    scan = mod.scan_file(renamed, "roadmaps/a.md")
    assert mod.heading_times(foundry, scan, renamed.encode("utf-8")) == {
        ("roadmaps/a.md", 3): "the heading line is not committed"}


def test_a_heading_with_no_time_in_the_map_binds_nothing(tmp_path):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("NT1"))}, prs=[pr(1, "feat: NT1")], added={})
    assert result["NT1"].verdict == "OPEN"
    assert "the heading's commit time is unknown (not read)" in result["NT1"].evidence


# The heading time is when the line reached the mainline: blame follows first parents.
SIDE_COMMIT = "2020-01-01T12:00:00+0000"
MAINLINE_MERGE = "2026-11-03T12:00:00+0000"
MAINLINE_MERGE_EPOCH = int(datetime.datetime(2026, 11, 3, 12, tzinfo=datetime.timezone.utc).timestamp())


def backdated_merge_foundry(tmp_path, ident):
    """A foundry whose ``ident`` heading was written on a side branch by a commit dated
    SIDE_COMMIT and reached main through a ``--no-ff`` merge dated MAINLINE_MERGE."""
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc()})
    _git(foundry, "init", "-q", "-b", "main")
    _git(foundry, "add", "-A")
    _git(foundry, "commit", "-q", "-m", "roadmaps", when="2019-01-01T12:00:00+0000")
    _git(foundry, "checkout", "-q", "-b", "side")
    (foundry / "roadmaps/a.md").write_text(doc(tk(ident)), encoding="utf-8")
    _git(foundry, "commit", "-q", "-am", f"roadmaps: add {ident}", when=SIDE_COMMIT)
    _git(foundry, "checkout", "-q", "main")
    _git(foundry, "merge", "-q", "--no-ff", "-m", "merge side", "side", when=MAINLINE_MERGE)
    return foundry


def test_a_pull_request_merged_before_a_backdated_side_branch_reached_main_is_not_evidence(tmp_path, capsys):
    # The side-branch commit says 2020; the merge put the heading on main on 2026-11-03.
    # A pull request from 2021, an older wave's use of the id, merged before the heading existed on main.
    foundry = backdated_merge_foundry(tmp_path, "BM1")
    db = make_ledger(tmp_path)
    prs = _prs_file(tmp_path, prs_by_repo(pr(21, "feat: BM1 from an older wave", merged="2021-06-01T00:00:00Z")))
    code, out, err = run_main(capsys, _argv(foundry, db, prs))
    assert code == 0, err
    rows = table_rows(out)
    assert rows["BM1"][0] == "OPEN"
    assert ("merged PR smithadifd/claude-toolkit#21 names it but does not count: it merged 2021-06-01T00:00:00Z, "
            "before the heading line was added (2026-11-03T12:00:00Z)") in rows["BM1"][1]
    raw = (foundry / "roadmaps/a.md").read_bytes()
    scan = mod.scan_file(raw.decode("utf-8"), "roadmaps/a.md")
    assert mod.heading_times(foundry, scan, raw) == {("roadmaps/a.md", 3): MAINLINE_MERGE_EPOCH}


def test_a_pull_request_merged_after_the_side_branch_reached_main_is_evidence(tmp_path, capsys):
    foundry = backdated_merge_foundry(tmp_path, "BM2")
    db = make_ledger(tmp_path)
    prs = _prs_file(tmp_path, prs_by_repo(pr(21, "feat: BM2 from an older wave", merged="2021-06-01T00:00:00Z"),
                                          pr(400, "feat: BM2 for this wave", merged="2026-11-03T12:00:01Z")))
    code, out, err = run_main(capsys, _argv(foundry, db, prs))
    assert code == 0, err
    rows = table_rows(out)
    assert rows["BM2"][0] == "DONE"
    assert "smithadifd/claude-toolkit#400" in rows["BM2"][1]


def test_the_heading_time_is_the_committer_time_not_the_author_time(tmp_path, capsys):
    # A rebase or a cherry-pick keeps the 2020 author date; the commit itself landed on 2026-11-03.
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc(tk("AT1"))})
    _git(foundry, "init", "-q")
    _git(foundry, "add", "-A")
    _git(foundry, "commit", "-q", "-m", "roadmaps", "--date", SIDE_COMMIT, when=MAINLINE_MERGE)
    db = make_ledger(tmp_path)
    prs = _prs_file(tmp_path, prs_by_repo(pr(21, "feat: AT1 from an older wave", merged="2021-06-01T00:00:00Z")))
    code, out, err = run_main(capsys, _argv(foundry, db, prs))
    assert code == 0, err
    rows = table_rows(out)
    assert rows["AT1"][0] == "OPEN"
    assert "before the heading line was added (2026-11-03T12:00:00Z)" in rows["AT1"][1]


# HARDEN2 rule 4: a plain-word id token is SKIP.


def test_a_ticket_heading_whose_id_token_is_a_plain_word_is_skip(tmp_path, capsys):
    text = doc(tk("CI", title="the first CI workflow", lead="Ticket: toolkit "), tk("ALL", title="every row"),
               tk("CI-2"), tk("FOO-BAR"), tk("CI2"))
    rows, out = cli_rows(tmp_path, capsys, {"roadmaps/a.md": text},
                         prs=[pr(76, "ci: add the repo's first CI workflow", merged=LATER)])
    assert rows["CI"][0] == "SKIP"
    assert "the heading's id token CI is a plain word, not a ticket id" in rows["CI"][1]
    assert rows["ALL"][0] == "SKIP"
    assert [rows[ident][0] for ident in ("CI-2", "FOO-BAR", "CI2")] == ["OPEN"] * 3


def test_a_plain_word_ticket_cannot_be_stamped(tmp_path, capsys):
    foundry = write_foundry(tmp_path, {"roadmaps/a.md": doc(tk("CI", lead="Ticket: toolkit "))})
    tsv = confirmed(tmp_path, [row("roadmaps/a.md", 3, "CI")])
    refused_with(capsys, ["--stamp", str(tsv), "--foundry", str(foundry), "--date", DATE], "unknown_ticket")


# HARDEN2 rule 5: DEAD candidates from a Status line under the heading.

DEAD_STATUS_LINES = [
    "- Status: parked",
    "- **Status:** SUPERSEDED by FX9 (2026-11-01)",
    "- Status 2026-11-07: parked until the owner elects",
    "- **Status 2026-10-23 (SK4r v3):** **PARKED for the morning list**",
    "- Status: folded into EJF9",
    "**STATUS: Folded  Into the R2 design**",
]


@pytest.mark.parametrize("line", DEAD_STATUS_LINES)
def test_a_parked_status_line_reads_as_a_dead_candidate(tmp_path, capsys, line):
    out_file = tmp_path / "proposals.tsv"
    rows, out = cli_rows(tmp_path, capsys, {"roadmaps/a.md": doc(tk("PK1", body="- **Size:** S\n" + line + "\n"),
                                                                    tk("PK2"))},
                         extra=("--out", str(out_file)))
    assert rows["PK1"][0] == "DEAD", line
    assert "a DEAD candidate by its own Status line" in rows["PK1"][1]
    assert ("1 unmarked (0 DONE, 0 WEAK, 0 DEAD, 1 OPEN, 0 SKIP); 1 already marked, not probed "
            "(1 of them a DEAD candidate by its own Status line)") in out
    assert [r.split("\t")[2] for r in out_file.read_text().splitlines()[1:]] == ["PK2"]


@pytest.mark.parametrize("body", [
    "- Status: OPEN — not parked\n",
    "- Status: parked\n- Status: OPEN again\n",
    "- Status: unparked\n",
    "- Statuses: parked\n",
    "- Note: parked\n",
    "```\n- Status: parked\n```\n",
])
def test_status_lines_that_do_not_read_dead_make_no_dead_candidate(tmp_path, body):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(tk("PK1", body=body))})
    assert result.get("PK1") is None or result["PK1"].verdict == "OPEN", body


# HARDEN2 rule 6: ``### <ID> — <title>`` headings.


def test_an_em_dash_heading_without_the_ticket_word_is_read_as_a_ticket(tmp_path, capsys):
    text = ("# Follow-ups\n\n## A. Elections\n\n"
            "### EJF1 — Pointer pass for the review lines EJ14 left out of scope\n\n"
            "- **Target repo:** smithadifd/claude-toolkit\n\n"
            "## B. Findings\n\n### EJF3 — EJ14 re-charter\n\nbody\n\n"
            "## Tickets\n\n### FOO-BAR — a hyphenated id under Tickets\n\nbody\n")
    rows, _ = cli_rows(tmp_path, capsys, {"roadmaps/a.md": text},
                       prs=[pr(9, "feat: EJF1 pointer pass", merged=LATER)])
    assert rows["EJF1"][0] == "DONE"
    assert "smithadifd/claude-toolkit#9" in rows["EJF1"][1]
    assert rows["EJF3"][0] == "OPEN"
    assert rows["FOO-BAR"][0] == "OPEN"


@pytest.mark.parametrize("heading", [
    "### ejf1 — lower case",
    "### EJF1 - a hyphen",
    "### EJF1 – an en dash",
    "### EJF1  — two spaces",
    "### EJF1 —",
    "#### EJF1 — level four",
    "- ### EJF1 — a bullet",
    "### CI — a plain word",
    "### RM-1 — the reserved prefix",
    "###EJF1 — no space after the hashes",
    "```\n### EJF1 — fenced\n```",
])
def test_near_misses_of_the_em_dash_heading_are_not_tickets(tmp_path, heading):
    result, _ = probe(tmp_path, {"roadmaps/a.md": doc(heading + "\n\nbody\n\n", tk("OK1"))})
    assert sorted(result) == ["OK1"], heading


def test_an_em_dash_heading_ticket_is_stamped_from_the_proposals_file(tmp_path, capsys):
    text = "# Follow-ups\n\n## A. Elections\n\n### EJF1 — Pointer pass\n\n- **Size:** S\n\n## B\n\nprose\n"
    foundry = git_foundry(tmp_path, {"roadmaps/a.md": text})
    out_file = tmp_path / "proposals.tsv"
    argv = ["--foundry", str(foundry), "--files", "roadmaps/a.md", "--ledger-db", str(make_ledger(tmp_path)),
            "--prs-file", str(_prs_file(tmp_path)), "--out", str(out_file)]
    assert run_main(capsys, argv)[0] == 0
    assert out_file.read_text().splitlines()[1].split("\t")[:4] == ["roadmaps/a.md", "5", "EJF1", "OPEN"]
    assert stamp_main(capsys, foundry, out_file)[0] == 0
    after = (foundry / "roadmaps/a.md").read_text()
    assert after.split("\n")[7].startswith("- Status: OPEN (no ledger item EJF1 or rm-EJF1")
    assert only_added(text, after) == [after.split("\n")[7]]
