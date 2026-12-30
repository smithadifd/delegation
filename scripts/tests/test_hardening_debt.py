"""Tests for scripts/hardening_debt.py, its roll-dispatch.sh fold and waste-audit's H-debt line.

Every date is injected (`as_of`, `--as-of`); no test reads the wall clock.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shlex
import signal
import stat
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
HELPER = SCRIPTS / "hardening_debt.py"

_spec = importlib.util.spec_from_file_location("hardening_debt", HELPER)
hd = importlib.util.module_from_spec(_spec)
sys.modules["hardening_debt"] = hd
_spec.loader.exec_module(hd)

DAY = dt.date(2026, 11, 2)


REPO = "acme/app"


def ticket(heading: str, body: str = "", repo: str | None = REPO) -> str:
    target = "- Target repo: %s\n" % repo if repo else ""
    return "### Ticket: %s\n%s%s\n" % (heading, target, body)


def roadmap_dir(tmp_path: Path, files: dict) -> Path:
    directory = tmp_path / "roadmaps"
    directory.mkdir(exist_ok=True)
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8")
    return directory


def scope(directory: Path, group: str, repo: str | None = REPO) -> str:
    tickets, unreadable = hd.load_roadmaps(directory)
    return hd.render_scope(tickets, unreadable, hd.collision_group("Collision group: %s\n" % group), repo)


def listed_ids(text: str) -> list:
    return [line[2:].split(" ", 1)[0] for line in text.splitlines() if line.startswith("- ")]


# --- scope ------------------------------------------------------------------


def test_scope_prints_the_open_ticket_and_not_the_done_one_on_the_same_file(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": (
        ticket("AA-H1 — open one", "- Prompt: fix scripts/a.py now.")
        + ticket("AA-H2 — done one (DONE in #12)", "- Prompt: fixed scripts/a.py.")
    )})
    assert listed_ids(scope(directory, "scripts/a.py")) == ["AA-H1"]


def test_scope_treats_each_accepted_done_form_as_done(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": (
        ticket("B-H1 — heading plain (DONE)", "scripts/a.py")
        + ticket("B-H2 — body bold", "scripts/a.py\n- **DONE 2026-11-01** in #5")
        + ticket("B-H3 — body ai-able", "scripts/a.py\n- AI-able: yes — DONE: fixed in #7")
        + ticket("B-H4 — still open", "scripts/a.py")
    )})
    out = scope(directory, "scripts/a.py")
    assert listed_ids(out) == ["B-H4"]
    assert "unparsed" not in out


def test_scope_names_a_file_by_whole_path_token_not_by_substring(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket(
        "C-H1 — near miss", "- Target: scripts/review_receipts.py:12 and scripts/reviewer.py.")})
    assert listed_ids(scope(directory, "scripts/review")) == []
    assert listed_ids(scope(directory, "scripts/review_receipts.py")) == ["C-H1"]


def test_scope_reads_a_path_at_a_sentence_end_and_with_a_line_number(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket(
        "D-H1 — t", "- It breaks `scripts/seat-log.sh:36`. Also scripts/review.")})
    assert listed_ids(scope(directory, "scripts/seat-log.sh scripts/review")) == ["D-H1"]


def test_scope_accepts_an_alias_suffix_heading(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket(
        "SWEEP-STALE-REFS-H1 (alias SWEEP-FILE-SCP) — scp-style", "scripts/w.py")})
    out = scope(directory, "scripts/w.py")
    assert listed_ids(out) == ["SWEEP-STALE-REFS-H1"]
    assert "unparsed" not in out


def test_scope_accepts_a_heading_with_no_title(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket("E-H1", "scripts/a.py")})
    assert listed_ids(scope(directory, "scripts/a.py")) == ["E-H1"]


def test_an_unparseable_heading_is_printed_unparsed_never_dropped_or_done(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": (
        ticket("lane-x LC6-H1 — space in the id", "scripts/a.py")
        + ticket("F-H2: colon form", "scripts/a.py")
        + ticket("F-H3 to F-H4 — a range", "scripts/a.py")
    )})
    out = scope(directory, "scripts/a.py")
    assert out.splitlines()[-3:] == [
        "unparsed: r-2026-11-01.md:1", "unparsed: r-2026-11-01.md:4", "unparsed: r-2026-11-01.md:7"]
    assert listed_ids(out) == []


def test_an_unrecognised_done_wording_is_unparsed_not_done_and_not_open(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": (
        ticket("G-H1 — heading wording — DONE 2026-11-01", "scripts/a.py")
        + ticket("G-H2 — body wording", "scripts/a.py\nDONE: landed in #9")
    )})
    out = scope(directory, "scripts/a.py")
    assert listed_ids(out) == []
    assert out.splitlines()[-2:] == ["unparsed: r-2026-11-01.md:1", "unparsed: r-2026-11-01.md:4"]


def test_a_done_heading_never_hides_an_open_heading_of_the_same_id(tmp_path):
    directory = roadmap_dir(tmp_path, {
        "a-2026-11-01.md": ticket("H-H1 — x (DONE)", "scripts/a.py"),
        "b-2026-11-01.md": ticket("H-H1 — x again", "scripts/a.py"),
    })
    assert listed_ids(scope(directory, "scripts/a.py")) == ["H-H1"]


def test_the_body_ends_at_the_next_heading_and_a_fenced_heading_does_not_end_it(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": (
        ticket("I-H1 — t", "```\n### not a heading\n```\nscripts/a.py")
        + "## Other\nscripts/b.py\n"
        + ticket("I-H2 — t", "scripts/c.py")
    )})
    assert listed_ids(scope(directory, "scripts/a.py")) == ["I-H1"]
    assert listed_ids(scope(directory, "scripts/b.py")) == []


DONE_FORMS = [
    ("heading plain", "F1-H1 — t (DONE)", "scripts/a.py"),
    ("heading with pr", "F1-H1 — t (DONE in #12)", "scripts/a.py"),
    ("heading no title", "F1-H1 (DONE)", "scripts/a.py"),
    ("heading no title with pr", "F1-H1 (DONE in #12)", "scripts/a.py"),
    ("body bold dash", "F1-H1 — t", "scripts/a.py\n- **DONE 2026-11-01** in #5"),
    ("body bold star", "F1-H1 — t", "scripts/a.py\n* **DONE 2026-11-01** in #5"),
    ("body ai-able", "F1-H1 — t", "scripts/a.py\n- AI-able: yes — DONE: fixed in #7"),
]


@pytest.mark.parametrize("name,heading,body", DONE_FORMS, ids=[f[0] for f in DONE_FORMS])
def test_every_accepted_done_form_is_counted_done_and_never_unparsed(tmp_path, name, heading, body):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket(heading, body)})
    tickets, _ = hd.load_roadmaps(directory)
    assert [t.status for t in tickets] == ["done"]
    out = scope(directory, "scripts/a.py")
    assert listed_ids(out) == [] and "unparsed" not in out
    assert hd.debt_lines(directory, None, DAY) == ["H-debt: open 0, oldest unknown, by file none"]


def test_a_ticket_whose_only_close_is_a_body_done_line_is_not_debt(tmp_path):
    lines = debt(tmp_path, {"a-2026-10-20.md": ticket("Q-H1 — t", "x\n- **DONE 2026-11-01** in #5")})
    assert lines == ["H-debt: open 0, oldest unknown, by file none"]


def test_a_fenced_done_line_does_not_close_the_ticket(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket(
        "R-H1 — t", "scripts/a.py\n```\n- **DONE 2026-11-01** in #5\n```")})
    assert listed_ids(scope(directory, "scripts/a.py")) == ["R-H1"]


def test_a_fenced_target_repo_line_is_not_read(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket(
        "R-H2 — t", "scripts/a.py\n```\n- Target repo: other/thing\n```")})
    assert listed_ids(scope(directory, "scripts/a.py")) == ["R-H2"]


# --- repository (Target repo:) -------------------------------------------------


def test_a_ticket_for_another_repository_is_not_listed(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": (
        ticket("S-H1 — ours", "scripts/shared.py", repo="acme/app")
        + ticket("S-H2 — theirs", "scripts/shared.py", repo="acme/other"))})
    out = scope(directory, "scripts/shared.py")
    assert listed_ids(out) == ["S-H1"]
    assert "unparsed" not in out


@pytest.mark.parametrize("target", [
    None,                                    # no Target repo line at all
    "/srv/checkouts/app",                   # an absolute path
    "~/app",                                 # a home path
    "app: the thing",                        # a bare name followed by a colon
    "acme/app/extra",                        # a longer path
    "acme/app-extra-x/y",                    # not owner/repo
    "the ledger (`scripts/a.py`)",           # prose after a bare name
    "acme/app the ledger",                   # prose after owner/repo
    "app (`x`) and more",                    # text after the one annotation
    "`app` x",                               # text after a closing backtick
])
def test_a_ticket_with_no_readable_target_repo_is_unparsed_never_matched(tmp_path, target):
    heading = ticket("T-H1 — t", "scripts/a.py", repo=None)
    if target is not None:
        heading = ticket("T-H1 — t", "scripts/a.py", repo=target)
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": heading})
    out = scope(directory, "scripts/a.py")
    assert listed_ids(out) == []
    assert out.splitlines()[-1] == "unparsed: r-2026-11-01.md:1"


@pytest.mark.parametrize("value,expected", [
    ("acme/app", ["U-H1"]),
    ("Acme/App", ["U-H1"]),
    ("`acme/app`", ["U-H1"]),
    ("acme/app (`scripts/a.py`)", ["U-H1"]),
    ("acme/app.", ["U-H1"]),
    ("acme/app.git", ["U-H1"]),
    ("acme/app-two", []),
    ("acme/ap", []),
    ("app", ["U-H1"]),
    ("App", ["U-H1"]),
    ("`app`", ["U-H1"]),
    ("app (`scripts/a.py:181`)", ["U-H1"]),
    ("app.", ["U-H1"]),
    ("app-two", []),
    ("other (`scripts/a.py`)", []),
    ("ap", []),
    ("xacme/app", []),
])
def test_target_repo_equality_is_exact_after_case_folding(tmp_path, value, expected):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket("U-H1 — t", "scripts/a.py", repo=value)})
    assert listed_ids(scope(directory, "scripts/a.py")) == expected


def test_a_bare_name_for_another_repository_is_silently_excluded_not_unparsed(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket(
        "U-H4 — t", "scripts/a.py", repo="other-repo (`scripts/a.py:3`)")})
    out = scope(directory, "scripts/a.py")
    assert listed_ids(out) == [] and "unparsed" not in out


def test_an_absolute_path_target_repo_is_unparsed(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket(
        "U-H5 — t", "scripts/a.py", repo="/srv/checkouts/app")})
    out = scope(directory, "scripts/a.py")
    assert listed_ids(out) == [] and out.splitlines()[-1] == "unparsed: r-2026-11-01.md:1"


def test_bold_target_repo_forms_are_read(tmp_path):
    body = "**Target repo:** acme/app\nscripts/a.py"
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket("U-H2 — t", body, repo=None)})
    assert listed_ids(scope(directory, "scripts/a.py")) == ["U-H2"]


def test_disagreeing_target_repo_lines_are_unparsed(tmp_path):
    body = "- Target repo: acme/app\n- Target repo: acme/other\nscripts/a.py"
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket("U-H3 — t", body, repo=None)})
    out = scope(directory, "scripts/a.py")
    assert listed_ids(out) == [] and out.splitlines()[-1] == "unparsed: r-2026-11-01.md:1"


@pytest.mark.parametrize("url,expected", [
    ("https://github.com/Acme/App.git\n", "acme/app"),
    ("https://github.com/acme/app/", "acme/app"),
    ("git@github.com:acme/app.git", "acme/app"),
    ("ssh://git@github.com/acme/app", "acme/app"),
    ("/Users/x/code/claude-toolkit", None),
    ("/Users/x/code/claude-toolkit.git", None),
    ("./code/claude-toolkit", None),
    ("../code/claude-toolkit.git", None),
    ("~/code/claude-toolkit", None),
    ("file:///Users/x/code/claude-toolkit", None),
    ("file:/Users/x/code/claude-toolkit.git", None),
    ("app", None),
    ("", None),
])
def test_repo_from_url_normalises_the_origin(url, expected):
    assert hd.repo_from_url(url) == expected


def test_an_unknown_repository_matches_nothing_and_says_so(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket("V-H1 — t", "scripts/a.py")})
    out = scope(directory, "scripts/a.py", repo=None)
    assert listed_ids(out) == [] and "repository is unknown" in out and "(none)" not in out


def test_the_debt_line_counts_by_roadmap_file_not_by_repository(tmp_path):
    lines = debt(tmp_path, {"a-2026-11-01.md": (
        ticket("W-H1 — t", "x", repo="acme/app") + ticket("W-H2 — t", "x", repo="acme/other"))})
    assert lines == ["H-debt: open 2, oldest 1 days, by file a-2026-11-01.md=2"]


# --- the group grammar -------------------------------------------------------------


@pytest.mark.parametrize("entry", ["Dockerfile", "Makefile", "`NOTICE`", "LICENSE"])
def test_an_extensionless_root_file_is_a_group_entry_and_names_its_tickets(tmp_path, entry):
    name = entry.strip("`")
    assert hd.collision_group("Collision group: %s\n" % entry) == {name}
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket("X-H1 — t", "Fix the %s build." % name)})
    assert listed_ids(scope(directory, entry)) == ["X-H1"]


def test_plain_words_and_near_miss_root_names_are_not_group_entries(tmp_path):
    assert hd.collision_group("Collision group: scripts/a.py and Dockerfiles, makefile, `two words`\n") == {
        "scripts/a.py"}
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket("X-H2 — t", "Fix Dockerfile.dev only.")})
    assert listed_ids(scope(directory, "Dockerfile")) == []


def test_a_directory_entry_names_files_under_it_on_a_component_boundary(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": (
        ticket("Y-H1 — under", "See scripts/a.py.")
        + ticket("Y-H2 — lookalike", "See myscripts/a.py and scripts-extra/b.py.")
        + ticket("Y-H3 — elsewhere", "See tests/scripts/c.py."))})
    out = scope(directory, "scripts/")
    assert listed_ids(out) == ["Y-H1"] and out.count("names scripts/") == 1



def test_group_line_out_of_scope_excludes_hook_ticket(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": (
        ticket("Z-H1 — hooks", "dot_claude/hooks/")
        + ticket("Z-H2 — included", "scripts/a.py"))})
    tickets, unreadable = hd.load_roadmaps(directory)
    group = hd.collision_group(
        "Collision group: scripts/a.py Out of scope: dot_claude/hooks/*\n"
        "  scripts/later.py\n")
    assert group == {"scripts/a.py"}
    listed, unparsed = hd.in_scope(tickets, group, REPO)
    assert [t.id for t in listed] == ["Z-H2"]
    assert unreadable == [] and unparsed == []


def test_group_line_without_marker_still_matches_in_scope_ticket(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": (
        ticket("Z-H1 — hooks", "dot_claude/hooks/")
        + ticket("Z-H2 — included", "scripts/a.py"))})
    tickets, unreadable = hd.load_roadmaps(directory)
    group = hd.collision_group("Collision group: scripts/a.py\n")
    assert group == {"scripts/a.py"}
    listed, unparsed = hd.in_scope(tickets, group, REPO)
    assert [t.id for t in listed] == ["Z-H2"]
    assert unreadable == [] and unparsed == []


def test_continuation_out_of_scope_keeps_prefix_and_ends_group():
    group = hd.collision_group(
        "Collision group: scripts/a.py\n"
        "  scripts/b.py Out of scope: dot_claude/hooks/*\n"
        "  scripts/later.py\n")
    assert group == {"scripts/a.py", "scripts/b.py"}


@pytest.mark.parametrize("marker", ["**Out of scope:**", "**Out of scope**:"])
def test_group_line_bold_out_of_scope_excludes_suffix(marker):
    assert hd.collision_group(
        f"Collision group: scripts/a.py {marker} dot_claude/hooks/*\n"
    ) == {"scripts/a.py"}


def test_group_line_lowercase_out_of_scope_excludes_suffix():
    assert hd.collision_group(
        "Collision group: scripts/a.py out of scope: dot_claude/hooks/*\n"
    ) == {"scripts/a.py"}


@pytest.mark.parametrize("readonly", [
    "Collision group: scripts/, scripts/private/ (read-only), scripts/a.py (read-only)\n",
    "Collision group: scripts/; read-only: scripts/private/, scripts/a.py\n",
    "Collision group: scripts/\n\nRead-only: scripts/private/, scripts/a.py\n",
    "Collision group: scripts/\n\n**Read-only paths:**\n- `scripts/private/`\n- scripts/a.py\n",
    "Collision group: scripts/\n\nDo NOT touch:\n  scripts/private/\n  scripts/a.py\n",
    "- **Collision group:** scripts/\n\n- **READ ONLY FILES**: scripts/private, scripts/a.py\n",
    "Collision group: scripts/, `scripts/private/` (read only), `scripts/a.py` (read only)\n",
])
def test_report_excludes_readonly_matches_but_keeps_mixed_writable_paths(tmp_path, readonly):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": (
        ticket("RO-H1 — excluded", "scripts/private/secret.py scripts/a.py")
        + ticket("MIX-H1 — mixed", "scripts/private/secret.py scripts/b.py")
        + ticket("BOUND-H1 — boundary", "scripts/private-extra/c.py scripts/a.py.bak")
        + ticket("OTHER-H1 — other repo", "scripts/b.py", repo="other/app")
        + ticket("BROKEN-H1: invalid", "scripts/private/secret.py"))})
    rows = tmp_path / "rows.txt"
    rows.write_text(readonly)
    done = subprocess.run(
        [sys.executable, str(HELPER), "scope", "--row-lines", str(rows),
         "--repo-path", str(make_clone(tmp_path)), "--roadmaps", str(directory)],
        capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert listed_ids(done.stdout) == ["MIX-H1", "BOUND-H1"], done.stdout
    mixed = next(line for line in done.stdout.splitlines() if line.startswith("- MIX-H1 "))
    assert mixed.split("names ", 1)[1] == "scripts/", mixed
    assert "unparsed: r-2026-11-01.md:" in done.stdout


@pytest.mark.parametrize("target", [None, "acme/app/extra"], ids=["missing", "malformed"])
@pytest.mark.parametrize("group", ["scripts/", "scripts/private/secret.py"],
                         ids=["broad-parent", "exact-file"])
def test_readonly_matches_preserve_unreadable_target_repo_diagnostics(tmp_path, target, group):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket(
        "REPO-H1 — unreadable target", "scripts/private/secret.py", repo=target)})
    rows = tmp_path / "rows.txt"
    rows.write_text(f"Collision group: {group}\n\nRead-only: scripts/private/\n")
    done = subprocess.run(
        [sys.executable, str(HELPER), "scope", "--row-lines", str(rows),
         "--repo-path", str(make_clone(tmp_path)), "--roadmaps", str(directory)],
        capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert listed_ids(done.stdout) == []
    assert done.stdout.splitlines()[-1] == "unparsed: r-2026-11-01.md:1"


def test_report_names_only_writable_entries_of_a_mixed_ticket(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket(
        "MIX-H1 — mixed", "scripts/private/secret.py scripts/b.py")})
    rows = tmp_path / "rows.txt"
    rows.write_text("Collision group: scripts/private/, scripts/b.py\n\n"
                    "Read-only files:\n- scripts/private/\n")
    done = subprocess.run(
        [sys.executable, str(HELPER), "scope", "--row-lines", str(rows),
         "--repo-path", str(make_clone(tmp_path)), "--roadmaps", str(directory)],
        capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert listed_ids(done.stdout) == ["MIX-H1"]
    assert done.stdout.split("names ", 1)[1].splitlines()[0] == "scripts/b.py"

# --- fences --------------------------------------------------------------------------


def test_an_inner_triple_backtick_line_does_not_close_a_four_backtick_fence(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": (
        "````\n```\n### Ticket: DECOY-H9 — sample\n- Target repo: acme/app\nscripts/a.py\n```\n````\n"
        + ticket("REAL-H1 — t", "scripts/a.py"))})
    assert listed_ids(scope(directory, "scripts/a.py")) == ["REAL-H1"]


def test_a_longer_closer_closes_and_a_different_character_does_not(tmp_path):
    longer = "```\nx\n`````\n" + ticket("L-H1 — t", "scripts/a.py")
    tilde = "~~~\n```\n### Ticket: M-H1 — decoy\nscripts/a.py\n~~~\n" + ticket("L-H2 — t", "scripts/a.py")
    shorter = "````\n```\n" + ticket("L-H3 — hidden", "scripts/a.py") + "````\n"
    directory = roadmap_dir(tmp_path, {"l-2026-11-01.md": longer, "m-2026-11-01.md": tilde,
                                       "n-2026-11-01.md": shorter})
    out = scope(directory, "scripts/a.py")
    assert listed_ids(out) == ["L-H1", "L-H2"]


def test_a_body_fence_of_four_backticks_holds_a_triple_backtick_heading_example(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket(
        "O-H1 — t", "````\n```\n### not a heading\n```\n````\nscripts/a.py\n")
        + "## Other\nscripts/b.py\n"})
    assert listed_ids(scope(directory, "scripts/a.py")) == ["O-H1"]
    assert listed_ids(scope(directory, "scripts/b.py")) == []


def test_an_unclosed_fence_reports_the_headings_it_hides_as_unparsed(tmp_path):
    text = (ticket("P-H1 — visible", "scripts/a.py") + "```\n"
            + ticket("P-H2 — hidden", "scripts/a.py") + ticket("P-H3 — hidden too", "scripts/a.py"))
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": text})
    out = scope(directory, "scripts/a.py")
    assert listed_ids(out) == ["P-H1"]
    assert out.splitlines()[-2:] == ["unparsed: r-2026-11-01.md:5", "unparsed: r-2026-11-01.md:8"]
    assert debt(tmp_path, {"r-2026-11-01.md": text})[0].endswith("; unparsed 2")


def test_a_backtick_line_with_another_backtick_later_does_not_open_a_fence(tmp_path):
    text = "``` see `x`\n" + ticket("Q-H1 — visible", "scripts/a.py")
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": text})
    assert listed_ids(scope(directory, "scripts/a.py")) == ["Q-H1"]


def test_a_tilde_line_with_a_tilde_later_still_opens_a_fence(tmp_path):
    text = "~~~ see ~x~\n" + ticket("Q-H2 — hidden", "scripts/a.py")
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": text})
    out = scope(directory, "scripts/a.py")
    assert listed_ids(out) == [] and out.splitlines()[-1] == "unparsed: r-2026-11-01.md:2"


# --- minor grammar and age -------------------------------------------------------------


def test_a_future_dated_roadmap_has_an_unknown_age_never_a_negative_one(tmp_path):
    lines = debt(tmp_path, {"a-2026-11-20.md": open_tickets(1)})
    assert lines == ["H-debt: open 1, oldest unknown, by file a-2026-11-20.md=1"]
    mixed = debt(tmp_path, {"a-2026-11-20.md": open_tickets(1), "b-2026-10-30.md": open_tickets(1)})
    assert "oldest 3 days (1 unknown age)" in mixed[0] and "-" not in mixed[0].split("oldest", 1)[1].split(",")[0]


def test_the_sweep_template_scope_command_names_the_clone():
    text = (ROOT / "skills" / "orchestrate" / "references" / "h-sweep-row-template.md").read_text()
    assert "--row-lines <file naming the Collision group> --repo-path <clone of the repository>" in " ".join(text.split())


def test_the_sweep_template_says_to_close_directly_under_the_heading():
    text = (ROOT / "skills" / "orchestrate" / "references" / "h-sweep-row-template.md").read_text()
    assert "directly under that ticket's `### Ticket:` heading" in " ".join(text.split())


# --- unreadable sources ------------------------------------------------------------------


def unreadable_dir(tmp_path: Path) -> Path:
    directory = roadmap_dir(tmp_path, {"a-2026-10-26.md": open_tickets(2)})
    directory.chmod(0)
    return directory


def test_an_unreadable_roadmaps_directory_is_n_a_never_zero(tmp_path):
    directory = unreadable_dir(tmp_path)
    try:
        lines = hd.debt_lines(directory, None, DAY)
    finally:
        directory.chmod(stat.S_IRWXU)
    assert len(lines) == 1 and lines[0].startswith("H-debt: n/a (hardening-debt: cannot read roadmaps directory")
    assert "open 0" not in lines[0]


def test_an_unreadable_roadmap_file_is_n_a_first_and_never_a_clean_zero(tmp_path):
    directory = roadmap_dir(tmp_path, {"a-2026-10-26.md": open_tickets(1)})
    (directory / "b-2026-10-26.md").mkdir()  # reading a directory as a file fails
    lines = hd.debt_lines(directory, None, DAY)
    assert lines[0] == "H-debt: n/a (unreadable: b-2026-10-26.md)"
    assert lines[1].startswith("H-debt (readable files only): open 1, oldest 7 days")


def test_week_report_with_an_unreadable_roadmaps_directory_prints_n_a(tmp_path):
    directory = unreadable_dir(tmp_path)
    try:
        done = week(tmp_path, directory, "2026-11-02")
    finally:
        directory.chmod(stat.S_IRWXU)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert any(line.startswith("H-debt: n/a (hardening-debt: cannot read roadmaps directory") for line in lines)
    assert not any(line.startswith("H-debt: open") for line in lines)


def test_cli_scope_on_an_unreadable_roadmaps_directory_warns_once_and_exits_zero(tmp_path):
    rows = tmp_path / "rows.txt"
    rows.write_text("Collision group: scripts/a.py\n")
    directory = unreadable_dir(tmp_path)
    try:
        done = subprocess.run([sys.executable, "-I", str(HELPER), "scope", "--row-lines", str(rows),
                               "--roadmaps", str(directory)],
                              capture_output=True, text=True, env=clean_env(HOME=str(tmp_path)),
                              cwd=tmp_path, check=False)
    finally:
        directory.chmod(stat.S_IRWXU)
    assert done.returncode == 0, done.stderr
    assert done.stderr.count("\n") == 1 and "cannot read roadmaps directory" in done.stderr
    assert "(not read:" in done.stdout and listed_ids(done.stdout) == []


def test_a_missing_roadmaps_directory_is_n_a_never_zero(tmp_path):
    lines = hd.debt_lines(*hd.resolve_roadmaps(str(tmp_path / "absent")), DAY)
    assert len(lines) == 1 and lines[0].startswith("H-debt: n/a (hardening-debt: roadmaps directory not found")


def test_a_harness_root_without_a_roadmaps_directory_is_n_a(tmp_path):
    root = tmp_path / "harness"
    root.mkdir()
    rows = tmp_path / "rows.txt"
    rows.write_text("Collision group: scripts/a.py\n")
    done = subprocess.run([sys.executable, "-I", str(HELPER), "scope", "--row-lines", str(rows)],
                          capture_output=True, text=True, env=clean_env(HARNESS_ROOT=str(root)),
                          cwd=tmp_path, check=False)
    assert done.returncode == 0, done.stderr
    assert "no roadmaps directory at" in done.stderr and "(not read:" in done.stdout


def test_a_resolver_that_fails_for_any_reason_is_one_warning_not_a_traceback(tmp_path):
    tree = dispatch_fixture(tmp_path)
    resolver = tmp_path / "toolkit" / "skills" / "_lib" / "harness_root.py"
    resolver.write_text("raise ValueError('boom')\n")
    done = run_dispatch(tmp_path, tree, "Collision group: scripts/a.py\n", None)
    assert done.returncode == 0, done.stderr
    assert "cannot resolve the harness root: boom" in done.stderr
    assert "Traceback" not in done.stderr
    assert any(line.startswith("AGENT_BRIEF=") for line in done.stdout.splitlines())


def test_dispatch_with_an_unreadable_roadmaps_directory_warns_once_and_continues(tmp_path):
    harness = tmp_path / "harness"
    (harness / "roadmaps").mkdir(parents=True)
    (harness / "roadmaps" / "r-2026-11-01.md").write_text(ticket("M-H1 — open", "scripts/a.py"))
    (harness / "roadmaps").chmod(0)
    try:
        done = run_dispatch(tmp_path, dispatch_fixture(tmp_path), "Collision group: scripts/a.py\n", harness)
    finally:
        (harness / "roadmaps").chmod(stat.S_IRWXU)
    assert done.returncode == 0, done.stderr
    assert done.stderr.count("cannot read roadmaps directory") == 1
    assert any(line.startswith("AGENT_BRIEF=") for line in done.stdout.splitlines())
    brief = (tmp_path / "scr").resolve() / "handback" / "L5-r1" / "brief-r1.md"
    assert brief.read_text() == "BRIEF\n"


def test_a_ticket_that_is_not_an_h_ticket_is_ignored(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket("LC7 — plain ticket", "scripts/a.py")})
    assert scope(directory, "scripts/a.py").strip().endswith("(none)")


def test_no_collision_group_matches_nothing_and_says_so(tmp_path):
    directory = roadmap_dir(tmp_path, {"r-2026-11-01.md": ticket("J-H1 — t", "scripts/a.py")})
    tickets, unreadable = hd.load_roadmaps(directory)
    out = hd.render_scope(tickets, unreadable, hd.collision_group("Size: S\n"), REPO)
    assert "No `Collision group:` line" in out
    assert listed_ids(out) == []


def test_collision_group_reads_continuation_lines_and_skips_plain_words():
    text = ("Row: X\nCollision group: scripts/a.sh, scripts/b.py and `tests/c.py`\n"
            "  scripts/d.py plus words\n- Size: S\nscripts/not-in-group.py\n")
    assert hd.collision_group(text) == {"scripts/a.sh", "scripts/b.py", "tests/c.py", "scripts/d.py"}


# --- debt -------------------------------------------------------------------


def open_tickets(n: int) -> str:
    return "".join(ticket("K%d-H1 — t" % i, "scripts/a.py") for i in range(n))


def debt(tmp_path: Path, files: dict, as_of: dt.date = DAY) -> list:
    return hd.debt_lines(roadmap_dir(tmp_path, files), None, as_of)


def test_debt_line_counts_open_tickets_by_file_and_reports_the_oldest_age(tmp_path):
    lines = debt(tmp_path, {
        "a-2026-10-30.md": open_tickets(2) + ticket("Z-H1 — done (DONE)", "x"),
        "b-2026-11-01.md": open_tickets(1),
    })
    assert lines == ["H-debt: open 3, oldest 3 days, by file a-2026-10-30.md=2, b-2026-11-01.md=1"]


def test_seven_days_flags_and_six_does_not(tmp_path):
    six = debt(tmp_path, {"a-2026-10-27.md": open_tickets(1)})
    assert len(six) == 1 and "oldest 6 days" in six[0]
    seven = debt(tmp_path, {"a-2026-10-26.md": open_tickets(1)})
    assert seven[1] == "H-debt ALARM: oldest 7 days >= 7"


def test_twenty_open_flags_and_nineteen_does_not(tmp_path):
    nineteen = debt(tmp_path, {"a-2026-11-02.md": open_tickets(19)})
    assert len(nineteen) == 1
    twenty = debt(tmp_path, {"a-2026-11-02.md": open_tickets(20)})
    assert twenty[1] == "H-debt ALARM: open 20 >= 20"


def test_an_unknown_age_is_reported_unknown_never_zero_and_never_alarms_alone(tmp_path):
    lines = debt(tmp_path, {"undated.md": open_tickets(1)})
    assert lines == ["H-debt: open 1, oldest unknown, by file undated.md=1"]
    mixed = debt(tmp_path, {"undated.md": open_tickets(1), "a-2026-11-01.md": open_tickets(1)})
    assert "oldest 1 days (1 unknown age)" in mixed[0]


def test_an_invalid_date_suffix_is_an_unknown_age(tmp_path):
    lines = debt(tmp_path, {"a-2026-13-45.md": open_tickets(1)})
    assert "oldest unknown" in lines[0]


def test_unparsed_headings_are_counted_in_the_debt_line(tmp_path):
    lines = debt(tmp_path, {"a-2026-11-01.md": ticket("lane LC6-H1 — t", "x")})
    assert lines == ["H-debt: open 0, oldest unknown, by file none; unparsed 1"]


def test_no_roadmaps_is_n_a_never_zero():
    assert hd.debt_lines(None, "hardening-debt: no harness root set", DAY) == [
        "H-debt: n/a (hardening-debt: no harness root set)"]


# --- the CLI ------------------------------------------------------------------


def clean_env(**extra) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    env.update(extra)
    return env


def test_cli_without_a_harness_root_warns_once_and_exits_zero(tmp_path):
    rows = tmp_path / "rows.txt"
    rows.write_text("Collision group: scripts/a.py\n")
    done = subprocess.run([sys.executable, "-I", str(HELPER), "scope", "--row-lines", str(rows)],
                          capture_output=True, text=True, env=clean_env(HOME=str(tmp_path)),
                          cwd=tmp_path, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stderr.count("\n") == 1 and "no harness root set" in done.stderr
    assert "(not read:" in done.stdout


def test_cli_reads_the_roadmaps_under_harness_root(tmp_path):
    root = tmp_path / "harness"
    (root / "roadmaps").mkdir(parents=True)
    (root / "roadmaps" / "r-2026-11-01.md").write_text(ticket("L-H1 — t", "scripts/a.py"))
    rows = tmp_path / "rows.txt"
    rows.write_text("Collision group: scripts/a.py\n")
    clone = make_clone(tmp_path, "https://github.com/acme/app.git")
    done = subprocess.run([sys.executable, "-I", str(HELPER), "scope", "--row-lines", str(rows),
                           "--repo-path", str(clone)],
                          capture_output=True, text=True,
                          env=clean_env(HARNESS_ROOT=str(root), **GIT_ENV), cwd=tmp_path, check=False)
    assert done.returncode == 0, done.stderr
    assert listed_ids(done.stdout) == ["L-H1"]


# --- roll-dispatch.sh -----------------------------------------------------------

GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
}



# These tests prove the dispatch loop against the runner protocol and do not
# verify the seats parser, the production runner's classification or its
# process-group cleanup.
CLAIM_RUNNER_STUB = r"""# These tests prove the dispatch loop against the runner protocol and do not
# verify the seats parser, the production runner's classification or its
# process-group cleanup.
import re
import sys

args = sys.argv[1:]
item = "L5"
if "--" in args:
    rest = args[args.index("--") + 1:]
    if len(rest) >= 2 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", rest[1]):
        item = rest[1]
sys.stdout.write("ok 0 %s\n" % item)
"""

FIXTURE_REGISTRATION = (
    '{"version":1,"parser":["skills/orchestrate/packet_writer.py"],'
    '"launch":["scripts/launch-seat.sh"]}'
)


def dispatch_fixture(tmp_path: Path, with_helper: bool = True) -> Path:
    tree = tmp_path / "toolkit" / "scripts"
    tree.mkdir(parents=True)
    shutil.copy(SCRIPTS / "roll-dispatch.sh", tree / "roll-dispatch.sh")
    shutil.copy(SCRIPTS / "seat_holder.py", tree / "seat_holder.py")
    shutil.copy(SCRIPTS / "lane_result.py", tree / "lane_result.py")
    shutil.copy(SCRIPTS / "lane_roots.py", tree / "lane_roots.py")
    shutil.copy(SCRIPTS / "worktree-sweep.py", tree / "worktree-sweep.py")
    (tree / "mk-builder-brief.py").write_text(
        'import sys\nout = sys.argv[sys.argv.index("--out") + 1]\nopen(out, "w").write("BRIEF\\n")\n')
    # The row claim: a row-item stub that answers a claim as the real helper
    # does on an open item, opening no ledger. The runner beside it answers
    # only that successful claim. It is not a seats file.
    row_item = tree / "row-item.sh"
    row_item.write_text("#!/bin/bash\nprintf 'row-item %s %s: written=1 revision=1\\nfooter\\n' \"$1\" \"$2\"\n")
    row_item.chmod(0o755)
    (tmp_path / "toolkit" / "skills" / "launch-seat").mkdir(parents=True)
    (tmp_path / "toolkit" / "skills" / "launch-seat" / "launch_rows.py").write_text(
        CLAIM_RUNNER_STUB)
    if with_helper:
        shutil.copy(HELPER, tree / "hardening_debt.py")
        lib = tmp_path / "toolkit" / "skills" / "_lib"
        lib.mkdir(parents=True)
        shutil.copy(ROOT / "skills" / "_lib" / "harness_root.py", lib / "harness_root.py")
        orch = tmp_path / "toolkit" / "skills" / "orchestrate"
        orch.mkdir(parents=True)
        shutil.copy(ROOT / "skills" / "orchestrate" / "config.json", orch / "config.json")
    # roll-dispatch.sh runs the design-tier gate first; it and the files it
    # loads sit at their toolkit paths (it reads the collision-group grammar
    # from hardening_debt.py too).
    for name in (
        "skills/orchestrate/design_tier.py", "skills/orchestrate/design_block.py",
        "skills/orchestrate/row_paths.py", "skills/_lib/sot_rows.py",
        "skills/_lib/contract_grammar.py",
        "scripts/review_receipts.py", "scripts/row_base.py",
        "guard-paths.json",
    ):
        (tmp_path / "toolkit" / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / "toolkit" / name)
    shutil.copytree(ROOT / "guard-paths.d", tmp_path / "toolkit" / "guard-paths.d")
    # The runner stub recreates skills/launch-seat, so design_block.py still
    # refuses without a registration beside it. One fixture file; the names
    # are labels and the named files need not exist.
    reg = tmp_path / "toolkit" / "skills" / "orchestrate" / "design-triggers.d"
    reg.mkdir(parents=True)
    (reg / "fixture.json").write_text(FIXTURE_REGISTRATION)
    return tree


def make_clone(tmp_path: Path, origin: str | None = "git@github.com:Acme/App.git") -> Path:
    clone = tmp_path / "clone"
    env = dict(os.environ, **GIT_ENV)
    steps = [["init", "-q", "-b", "main", str(clone)],
             ["-C", str(clone), "commit", "-q", "--allow-empty", "-m", "init"]]
    if origin:
        steps.append(["-C", str(clone), "remote", "add", "origin", origin])
    steps.append(["-C", str(clone), "update-ref", "refs/remotes/origin/main", "HEAD"])
    for args in steps:
        subprocess.run(["git", *args], check=True, env=env, capture_output=True)
    return clone


def run_dispatch(tmp_path: Path, tree: Path, row_text: str, harness_root: Path | None,
                 origin: str | None = "git@github.com:Acme/App.git"):
    rows = tmp_path / "rows.txt"
    rows.write_text(row_text)
    env = {name: value for name, value in clean_env(**GIT_ENV).items() if not name.startswith("LEDGER_")}
    # Only the stub row-item beside the dispatch copy reads it; the path cannot exist.
    env["LEDGER_DB"] = "/dev/null/roll-dispatch-stub-ledger.db"
    gh = tree / "gh"
    gh.write_text("#!/bin/sh\necho PRIVATE\n")
    gh.chmod(0o755)
    env["PATH"] = str(tree) + os.pathsep + env["PATH"]
    if harness_root is not None:
        env["HARNESS_ROOT"] = str(harness_root)
    return subprocess.run(
        ["bash", str(tree / "roll-dispatch.sh"), "--scratch", str(tmp_path / "scr"),
         "--row", "L5", "--round", "1", "--repo-path", str(make_clone(tmp_path, origin)),
         "--branch", "roll/l5", "--wt", str(tmp_path / "wt" / "L5"),
         "--row-lines", str(rows), "--seat", "tester", "--claude"],
        capture_output=True, text=True, env=env, check=False)


def test_dispatch_folds_the_open_ticket_into_the_brief_and_names_the_file(tmp_path):
    harness = tmp_path / "harness"
    (harness / "roadmaps").mkdir(parents=True)
    (harness / "roadmaps" / "r-2026-11-01.md").write_text(
        ticket("M-H1 — open", "scripts/roll-dispatch.sh") + ticket("M-H2 — done (DONE)", "scripts/roll-dispatch.sh"))
    done = run_dispatch(tmp_path, dispatch_fixture(tmp_path),
                        "Collision group: scripts/roll-dispatch.sh\n", harness)
    assert done.returncode == 0, done.stderr
    assert len(done.stdout.splitlines()) <= 6
    hb = (tmp_path / "scr").resolve() / "handback" / "L5-r1"
    assert "HARDENING_IN_SCOPE=%s" % (hb / "hardening-in-scope.md") in done.stdout.splitlines()
    brief = (hb / "brief-r1.md").read_text()
    assert "## Informational hardening report" in brief
    assert "neither expands this row's scope nor overrides do-not-touch/read-only paths" in brief
    assert listed_ids(brief) == ["M-H1"]


def test_dispatch_lists_only_the_dispatched_repositorys_tickets_and_prints_unreadable_targets(tmp_path):
    harness = tmp_path / "harness"
    (harness / "roadmaps").mkdir(parents=True)
    (harness / "roadmaps" / "r-2026-11-01.md").write_text(
        ticket("N-H1 — ours", "scripts/shared.py", repo="acme/app")
        + ticket("N-H2 — theirs", "scripts/shared.py", repo="acme/other")
        + ticket("N-H3 — no repo", "scripts/shared.py", repo=None))
    done = run_dispatch(tmp_path, dispatch_fixture(tmp_path), "Collision group: scripts/shared.py\n", harness)
    assert done.returncode == 0, done.stderr
    brief = (tmp_path / "scr").resolve() / "handback" / "L5-r1" / "brief-r1.md"
    text = brief.read_text()
    assert listed_ids(text) == ["N-H1"]
    assert "unparsed: r-2026-11-01.md:7" in text.splitlines()


def test_dispatch_from_a_clone_with_no_origin_refuses_before_render(tmp_path):
    harness = tmp_path / "harness"
    (harness / "roadmaps").mkdir(parents=True)
    (harness / "roadmaps" / "r-2026-11-01.md").write_text(ticket("N-H1 — ours", "scripts/shared.py"))
    done = run_dispatch(tmp_path, dispatch_fixture(tmp_path), "Collision group: scripts/shared.py\n",
                        harness, origin=None)
    assert done.returncode == 2, "dispatched without an origin"
    assert "roll_dispatch_visibility_unknown" in done.stderr
    assert "AGENT_BRIEF=" not in done.stdout


def test_dispatch_without_a_harness_root_warns_and_still_dispatches(tmp_path):
    done = run_dispatch(tmp_path, dispatch_fixture(tmp_path),
                        "Collision group: scripts/roll-dispatch.sh\n", None)
    assert done.returncode == 0, done.stderr
    assert "no harness root set" in done.stderr
    assert any(line.startswith("AGENT_BRIEF=") for line in done.stdout.splitlines())
    brief = (tmp_path / "scr").resolve() / "handback" / "L5-r1" / "brief-r1.md"
    assert brief.read_text() == "BRIEF\n"


def test_dispatch_still_dispatches_when_the_helper_itself_fails(tmp_path):
    tree = dispatch_fixture(tmp_path)
    # The helper fails when it runs; it still loads, since the design-tier gate
    # reads its collision-group grammar (an unloadable helper refuses the
    # dispatch by name: test_row_phase_scripts.py).
    (tree / "hardening_debt.py").write_text(
        HELPER.read_text().replace("    sys.exit(main())\n", "    raise SystemExit(3)\n"))
    done = run_dispatch(tmp_path, tree, "Collision group: scripts/a.py\n", None)
    assert done.returncode == 0, done.stderr
    assert "hardening in scope not written" in done.stderr
    assert any(line.startswith("AGENT_BRIEF=") for line in done.stdout.splitlines())


# --- waste-audit.py ---------------------------------------------------------------


def week(tmp_path: Path, directory: Path | None, as_of: str):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    argv = [sys.executable, str(SCRIPTS / "waste-audit.py"), "--scope", "week", "--since", "2026-10-26",
            "--root", str(tmp_path / "no-stores"), "--as-of", as_of,
            "--known-flakes", str(tmp_path / "absent-flakes.tsv"),
            "--exceptions", str(tmp_path / "exceptions.tsv"),
            "--fallback-log", str(tmp_path / "absent-fallback.jsonl"),
            "--refusal-log", str(tmp_path / "absent-refusals.jsonl")]
    if directory is not None:
        argv += ["--roadmaps", str(directory)]
    env = clean_env(HOME=str(home))
    env.pop("LEDGER_DB", None)
    return subprocess.run(argv, capture_output=True, text=True, env=env, cwd=tmp_path, check=False)


def test_week_report_prints_the_h_debt_line_and_flags_seven_days(tmp_path):
    directory = roadmap_dir(tmp_path, {"a-2026-10-26.md": open_tickets(2)})
    done = week(tmp_path, directory, "2026-11-02")
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert "H-debt: open 2, oldest 7 days, by file a-2026-10-26.md=2" in lines
    assert "H-debt ALARM: oldest 7 days >= 7" in lines


def test_week_report_does_not_flag_a_young_small_debt(tmp_path):
    directory = roadmap_dir(tmp_path, {"a-2026-10-27.md": open_tickets(2)})
    done = week(tmp_path, directory, "2026-11-02")
    assert "H-debt: open 2, oldest 6 days, by file a-2026-10-27.md=2" in done.stdout.splitlines()
    assert "ALARM" not in done.stdout


# --- the dispatch config lock ----------------------------------------------------
#
# roll-dispatch.sh calls started together on one clone take turns at .git/config.
#
# `git worktree add -b` writes the new branch's tracking keys to the clone's
# shared config, and a public repository's dispatch writes the committer identity
# there. Git makes one attempt at its own config lock, so two dispatches at once
# can fail. Every test runs a scratch copy of the script on a throwaway clone with
# a local origin and a stub `gh`; none reaches a real clone, ledger or network.
#
# The overlap tests put a `git` shim first on PATH. It stays one second inside each
# guarded write and fails as git does when another call is already inside, so an
# overlap is seen every time instead of once in a while.

CONFIG_LOCK_NAME = "roll-dispatch-config.lock"
CONFIG_LOCK_WAIT_LINE = "\nconfig_lock_wait=60\n"
CONFIG_LOCK_ROWS = ("L1", "L2", "L3")
CONFIG_LOCK_TIMEOUT = 50  # below the script's own 60 second wait

CONFIG_LOCK_TREE_FILES = (
    "scripts/roll-dispatch.sh", "scripts/seat_holder.py", "scripts/lane_result.py",
    "scripts/lane_roots.py", "scripts/worktree-sweep.py", "scripts/hardening_debt.py",
    "scripts/review_receipts.py", "scripts/row_base.py", "guard-paths.json",
    "skills/orchestrate/design_tier.py", "skills/orchestrate/design_block.py",
    "skills/orchestrate/row_paths.py", "skills/orchestrate/config.json",
    "skills/_lib/sot_rows.py", "skills/_lib/contract_grammar.py", "skills/_lib/harness_root.py",
)

CONFIG_LOCK_STUB_BRIEF = """import sys
open(sys.argv[sys.argv.index("--out") + 1], "w").write("BRIEF\\n")
"""

# Answers the row claim as the runner does for an open item; opens no ledger.
CONFIG_LOCK_STUB_CLAIM = """import sys
args = sys.argv[1:]
print("ok 0 %s" % args[args.index("--") + 2])
"""

CONFIG_LOCK_REGISTRATION = ('{"version":1,"parser":["skills/orchestrate/packet_writer.py"],'
                            '"launch":["scripts/launch-seat.sh"]}')

# FIXTURE_AT_API is a command run when the account is read, which is after the
# worktree is added and before the identity is written.
CONFIG_LOCK_STUB_GH = """#!/bin/bash
case "$1" in
  repo) echo "$FIXTURE_VISIBILITY" ;;
  api)
    [ -z "${FIXTURE_AT_API:-}" ] || eval "$FIXTURE_AT_API"
    echo '%s' ;;
  *) exit 1 ;;
esac
""" % json.dumps({"id": 123, "login": "octocat", "name": "Octo Cat"})

CONFIG_LOCK_EMAIL = "123+octocat@users.noreply.github.com"

CONFIG_LOCK_SHIM = """#!/bin/bash
step=""
case " $* " in
  *" worktree add "*) step=worktree ;;
  *" config --local --replace-all user."*) step=identity ;;
esac
[ -n "$step" ] || exec "$SHIM_GIT" "$@"
if ! mkdir "$SHIM_DIR/inside" 2>/dev/null; then
  echo "overlap $step" >> "$SHIM_DIR/log"
  echo "error: could not lock config file .git/config: File exists" >&2
  exit 255
fi
trap 'sleep 1; echo "cleaned $step" >> "$SHIM_DIR/log"; exit 130' INT
echo "enter $step" >> "$SHIM_DIR/log"
sleep 1
rc=0
"$SHIM_GIT" "$@" || rc=$?
rmdir "$SHIM_DIR/inside"
exit "$rc"
"""

# Holds the branch check open long enough to interrupt it.
CONFIG_LOCK_SLOW_CHECK_SHIM = """#!/bin/bash
case " $* " in
  *" show-ref --verify "*) : > "$SHIM_CHECKING"; sleep 5 ;;
esac
exec "$SHIM_GIT" "$@"
"""


class ConfigLockRig:
    """One scratch toolkit copy and one throwaway clone."""

    def __init__(self, base: Path):
        self.base = base
        self.toolkit = base / "toolkit"
        for name in CONFIG_LOCK_TREE_FILES:
            (self.toolkit / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, self.toolkit / name)
        shutil.copytree(ROOT / "guard-paths.d", self.toolkit / "guard-paths.d")
        self.script = self.toolkit / "scripts" / "roll-dispatch.sh"
        self.write("toolkit/scripts/mk-builder-brief.py", CONFIG_LOCK_STUB_BRIEF)
        self.write("toolkit/scripts/row-item.sh", "#!/bin/bash\nexit 97\n")
        self.write("toolkit/skills/launch-seat/launch_rows.py", CONFIG_LOCK_STUB_CLAIM)
        self.write("toolkit/skills/orchestrate/design-triggers.d/fixture.json", CONFIG_LOCK_REGISTRATION)
        self.write("bin/gh", CONFIG_LOCK_STUB_GH)
        self.rows = self.write("rows.txt", "Collision group: scripts/a.py\n")
        self.env = {name: value for name, value in os.environ.items()
                    if not name.startswith(("GIT_", "LEDGER_", "CLEANUP_", "HARNESS_"))}
        self.env.update(
            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, HOME=str(base),
            LEDGER_DB="/dev/null/no-ledger.db", FIXTURE_VISIBILITY="PRIVATE",
            PATH=str(base / "bin") + os.pathsep + os.environ["PATH"])
        origin = base / "origin.git"
        self.clone = base / "clone"
        self.git("init", "-q", "-b", "main", str(self.clone), at=base)
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid",
                 "commit", "-q", "--allow-empty", "-m", "init")
        self.git("clone", "-q", "--bare", str(self.clone), str(origin), at=base)
        self.git("remote", "add", "origin", str(origin))
        self.git("fetch", "-q", "origin")
        # The visibility check reads a GitHub address; nothing fetches after this.
        self.git("remote", "set-url", "origin", "git@github.com:Acme/App.git")
        self.lock = self.clone / ".git" / CONFIG_LOCK_NAME

    def write(self, name: str, text: str) -> Path:
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)
        return path

    def git(self, *args: str, at: Path | None = None) -> str:
        return subprocess.run(["git", "-C", str(at or self.clone), *args], check=True, env=self.env,
                              capture_output=True, text=True).stdout

    def add_shim(self) -> None:
        self.env.update(SHIM_GIT=shutil.which("git", path=self.env["PATH"]), SHIM_DIR=str(self.base / "shim"))
        (self.base / "shim").mkdir()
        self.write("bin/git", CONFIG_LOCK_SHIM)

    def shim_log(self) -> list[str]:
        log = self.base / "shim" / "log"
        return log.read_text().splitlines() if log.exists() else []

    def shorten_wait(self) -> None:
        text = self.script.read_text()
        assert text.count(CONFIG_LOCK_WAIT_LINE) == 1, "the script's wait is not the one line this test shortens"
        self.script.write_text(text.replace(CONFIG_LOCK_WAIT_LINE, "\nconfig_lock_wait=1\n"))

    def start(self, row: str) -> subprocess.Popen:
        return subprocess.Popen(
            ["bash", str(self.script), "--scratch", str(self.base / ("scratch-" + row)), "--row", row,
             "--round", "1", "--repo-path", str(self.clone), "--branch", "roll/" + row,
             "--wt", str(self.base / "wt" / row), "--row-lines", str(self.rows), "--seat", "tester", "--claude"],
            env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            start_new_session=True, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))

    def dispatch(self, row: str) -> tuple[int, str]:
        return config_lock_finish(self.start(row))

    def together(self) -> dict[str, tuple[int, str]]:
        started = {row: self.start(row) for row in CONFIG_LOCK_ROWS}
        return {row: config_lock_finish(proc) for row, proc in started.items()}

    def branches(self) -> list[str]:
        return self.git("for-each-ref", "--format=%(refname:short)", "refs/heads/roll").split()

    def worktrees(self) -> list[str]:
        listed = self.git("worktree", "list", "--porcelain").splitlines()
        return sorted(Path(line.split(" ", 1)[1]).name for line in listed if line.startswith("worktree "))

    def assert_three(self, results: dict[str, tuple[int, str]]) -> None:
        assert {row: rc for row, (rc, _) in results.items()} == dict.fromkeys(CONFIG_LOCK_ROWS, 0), results
        assert self.branches() == ["roll/" + row for row in CONFIG_LOCK_ROWS]
        assert self.worktrees() == [*CONFIG_LOCK_ROWS, "clone"]

    def lock_is_free(self) -> bool:
        with open(self.lock) as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
        return True


def config_lock_finish(proc: subprocess.Popen) -> tuple[int, str]:
    try:
        _, err = proc.communicate(timeout=CONFIG_LOCK_TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise
    return proc.returncode, err


def config_lock_until(what: str, check, seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "timed out waiting for: " + what
        time.sleep(0.05)


@pytest.fixture
def config_lock_rig(tmp_path: Path) -> ConfigLockRig:
    return ConfigLockRig(tmp_path.resolve())


def config_lock_busy_line(config_lock_rig: ConfigLockRig, row: str = "L1") -> str:
    return "roll_dispatch_config_busy: %s %s" % (row, config_lock_rig.lock)


# --- dispatches started together ------------------------------------------------


def test_three_dispatches_never_overlap_in_worktree_add(config_lock_rig):
    config_lock_rig.add_shim()
    config_lock_rig.assert_three(config_lock_rig.together())
    assert config_lock_rig.shim_log() == ["enter worktree"] * 3


def test_three_dispatches_of_a_public_repository_never_overlap_in_any_config_write(config_lock_rig):
    config_lock_rig.env["FIXTURE_VISIBILITY"] = "PUBLIC"
    config_lock_rig.add_shim()
    config_lock_rig.assert_three(config_lock_rig.together())
    assert sorted(config_lock_rig.shim_log()) == ["enter identity"] * 6 + ["enter worktree"] * 3
    assert config_lock_rig.git("config", "--local", "--get-all", "user.email").split() == [CONFIG_LOCK_EMAIL]


def test_three_dispatches_succeed_with_the_real_git(config_lock_rig):
    config_lock_rig.env["FIXTURE_VISIBILITY"] = "PUBLIC"
    config_lock_rig.assert_three(config_lock_rig.together())
    for row in CONFIG_LOCK_ROWS:
        # The shared write the lock is for: each branch's tracking keys.
        assert config_lock_rig.git("config", "--local", "branch.roll/%s.remote" % row) == "origin\n"
        assert config_lock_rig.git("config", "--local", "branch.roll/%s.merge" % row) == "refs/heads/main\n"


# --- the refusal ------------------------------------------------------------------


def test_a_held_lock_refuses_by_name_and_creates_nothing(config_lock_rig):
    config_lock_rig.shorten_wait()
    with open(config_lock_rig.lock, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        rc, err = config_lock_rig.dispatch("L1")
    assert rc == 2, err
    assert err.splitlines().count(config_lock_busy_line(config_lock_rig)) == 1, err
    assert config_lock_rig.branches() == []
    assert config_lock_rig.worktrees() == ["clone"]


def test_a_lock_lost_before_the_identity_writes_refuses_and_takes_the_worktree_back(config_lock_rig):
    config_lock_rig.env["FIXTURE_VISIBILITY"] = "PUBLIC"
    config_lock_rig.env["FIXTURE_AT_API"] = "mv '%s' '%s.old'; mkdir '%s'" % ((config_lock_rig.lock,) * 3)
    rc, err = config_lock_rig.dispatch("L1")
    assert rc == 2, err
    assert err.splitlines().count(config_lock_busy_line(config_lock_rig)) == 1, err
    assert "user." not in config_lock_rig.git("config", "--local", "--list")
    assert config_lock_rig.worktrees() == ["clone"]


@pytest.mark.parametrize("kind", ["symlink", "dangling-symlink", "fifo"])
def test_a_lock_path_that_is_not_a_regular_file_refuses(config_lock_rig, kind):
    target = config_lock_rig.base / "elsewhere"
    if kind == "symlink":
        target.write_text("")
    if kind != "fifo":
        config_lock_rig.lock.symlink_to(target)
    else:
        os.mkfifo(config_lock_rig.lock)
    rc, err = config_lock_rig.dispatch("L1")
    assert rc == 2, err
    assert err.splitlines().count(config_lock_busy_line(config_lock_rig)) == 1, err
    assert config_lock_rig.branches() == []
    assert target.exists() == (kind == "symlink"), "the lock's link was followed and its target created"


def config_lock_code() -> dict:
    """The script's own lock function, loaded from its text."""
    text = (ROOT / "scripts/roll-dispatch.sh").read_text()
    found = re.findall(r"^config_lock_py='\n(.*?)^'$", text, re.M | re.S)
    assert len(found) == 1
    names: dict = {}
    exec(found[0], names)
    return names


def test_a_lock_file_replaced_while_it_was_taken_refuses(tmp_path, monkeypatch, capsys):
    lock = tmp_path / CONFIG_LOCK_NAME
    real_flock = fcntl.flock

    def replace_then_lock(fd, flags):
        lock.rename(tmp_path / "old")
        lock.write_text("")
        real_flock(fd, flags)

    monkeypatch.setattr(fcntl, "flock", replace_then_lock)
    with pytest.raises(SystemExit) as stop:
        config_lock_code()["take_config_lock"]("L1", str(tmp_path), 1)
    assert stop.value.code == 2
    assert capsys.readouterr().err == "roll_dispatch_config_busy: L1 %s\n" % lock


def test_a_fifo_refuses_even_where_the_system_can_lock_one(tmp_path, monkeypatch, capsys):
    # macOS refuses to flock a FIFO and Linux does not; the script must not rely on it.
    os.mkfifo(tmp_path / CONFIG_LOCK_NAME)
    monkeypatch.setattr(fcntl, "flock", lambda fd, flags: None)
    with pytest.raises(SystemExit) as stop:
        config_lock_code()["take_config_lock"]("L1", str(tmp_path), 1)
    assert stop.value.code == 2
    assert capsys.readouterr().err == "roll_dispatch_config_busy: L1 %s\n" % (tmp_path / CONFIG_LOCK_NAME)


def test_no_common_dir_refuses_and_writes_no_lock_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stop:
        config_lock_code()["take_config_lock"]("L1", "", 1)
    assert stop.value.code == 2
    assert capsys.readouterr().err == "roll_dispatch_config_busy: L1 -\n"
    assert list(tmp_path.iterdir()) == []


# --- the release --------------------------------------------------------------------


@pytest.mark.parametrize("hook_rc", [0, 1], ids=["added", "add-failed"])
def test_a_hook_left_running_does_not_keep_the_lock(config_lock_rig, hook_rc):
    pid_file = config_lock_rig.base / "sleeper"
    hook = config_lock_rig.clone / ".git" / "hooks" / "post-checkout"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/bash\nsleep 60 </dev/null >/dev/null 2>&1 &\necho $! > '%s'\nexit %d\n"
                    % (pid_file, hook_rc))
    hook.chmod(0o755)
    rc, err = config_lock_rig.dispatch("L1")
    try:
        assert rc == hook_rc, err
        os.kill(int(pid_file.read_text()), 0)  # the hook's process is still running
        assert config_lock_rig.lock_is_free()
    finally:
        os.kill(int(pid_file.read_text()), signal.SIGKILL)


def test_a_killed_dispatch_keeps_the_lock_only_until_its_git_has_finished(config_lock_rig):
    config_lock_rig.add_shim()
    proc = config_lock_rig.start("L1")
    config_lock_until("the worktree add", lambda: "enter worktree" in config_lock_rig.shim_log())
    proc.kill()
    proc.wait()
    assert not config_lock_rig.lock_is_free(), "the lock was free while git was still writing"
    config_lock_until("the lock to be freed", config_lock_rig.lock_is_free)
    proc.communicate()


def test_an_interrupt_during_the_branch_check_stops_the_dispatch(config_lock_rig):
    checking = config_lock_rig.base / "checking"
    config_lock_rig.env.update(SHIM_GIT=shutil.which("git", path=config_lock_rig.env["PATH"]),
                               SHIM_CHECKING=str(checking))
    config_lock_rig.write("bin/git", CONFIG_LOCK_SLOW_CHECK_SHIM)
    proc = config_lock_rig.start("L1")
    config_lock_until("the branch check", checking.exists)
    os.killpg(proc.pid, signal.SIGINT)
    rc, err = config_lock_finish(proc)
    assert rc == -signal.SIGINT, err
    assert config_lock_rig.branches() == []
    assert config_lock_rig.worktrees() == ["clone"]
    assert config_lock_rig.lock_is_free()


def test_an_interrupt_lets_git_clean_up_before_the_lock_is_freed(config_lock_rig):
    config_lock_rig.add_shim()
    proc = config_lock_rig.start("L1")
    config_lock_until("the worktree add", lambda: "enter worktree" in config_lock_rig.shim_log())
    os.killpg(proc.pid, signal.SIGINT)
    rc, err = config_lock_finish(proc)
    assert rc != 0, err
    assert config_lock_rig.shim_log() == ["enter worktree", "cleaned worktree"]
    assert config_lock_rig.lock_is_free()


# --- the blocked push address -------------------------------------------------------
#
# A clone may have its push address blocked on purpose. The dispatch accepts one
# exact text there and takes the repository from the fetch address. Unless a test
# says otherwise the stub `gh` answers PUBLIC, so an address accepted by mistake
# shows as a dispatch that succeeds and writes the identity.

BLOCKED_PUSH = "no-upload.invalid:blocked"
BLOCKED_PUSH_SAME = "https://github.com/acme/app"  # the rig's repository, spelled another way
BLOCKED_PUSH_OTHER = "https://github.com/Acme/Other.git"

# Answers the push read only; every other call goes to the real git.
BLOCKED_PUSH_SHIM = """#!/bin/bash
case " $* " in
  *" remote get-url "*" --push "*) printf '%%s' '%s'; exit %d ;;
esac
exec "$SHIM_GIT" "$@"
"""


def blocked_push_bytes(rig: ConfigLockRig, *args: str) -> bytes:
    """Git's answer as raw bytes; text mode would hide a CR."""
    return subprocess.run(["git", "-C", str(rig.clone), *args], check=True, env=rig.env,
                          capture_output=True).stdout


def blocked_push_reported(rig: ConfigLockRig) -> bytes:
    return blocked_push_bytes(rig, "remote", "get-url", "--all", "--push", "origin")


def blocked_push_settings(rig: ConfigLockRig) -> bytes:
    """Every stored address of origin, and every rewrite rule."""
    return blocked_push_bytes(rig, "config", "--local", "--get-regexp", r"^(remote\.origin|url)\.")


def blocked_push_set(rig: ConfigLockRig, *urls: str) -> None:
    rig.env["FIXTURE_VISIBILITY"] = "PUBLIC"
    for url in urls:
        rig.git("config", "--local", "--add", "remote.origin.pushurl", url)


def blocked_push_shim(rig: ConfigLockRig, answer: str, status: int) -> None:
    rig.env["SHIM_GIT"] = shutil.which("git", path=rig.env["PATH"])
    rig.write("bin/git", BLOCKED_PUSH_SHIM % (answer, status))


def blocked_push_accepted(rig: ConfigLockRig) -> None:
    before = blocked_push_settings(rig)
    asked = rig.base / "gh-asked"
    rig.env["FIXTURE_GH_ASKED"] = str(asked)
    rig.write("bin/gh", CONFIG_LOCK_STUB_GH.replace(
        "#!/bin/bash\n", '#!/bin/bash\necho "$*" >> "$FIXTURE_GH_ASKED"\n', 1))
    rc, err = rig.dispatch("L1")
    assert rc == 0, err
    assert rig.git("config", "--local", "--get-all", "user.email") == CONFIG_LOCK_EMAIL + "\n"
    assert rig.git("config", "--local", "--get-all", "user.name") == "Octo Cat\n"
    assert [line for line in asked.read_text().splitlines() if line.startswith("repo ")] == [
        "repo view github.com/acme/app --json visibility --jq .visibility"]
    assert blocked_push_settings(rig) == before


def blocked_push_refused(rig: ConfigLockRig) -> None:
    before = blocked_push_settings(rig)
    rc, err = rig.dispatch("L1")
    assert rc == 2, "dispatched with this push address: exit %d %s" % (rc, err)
    assert err.splitlines().count("roll_dispatch_visibility_unknown") == 1, err
    assert list((rig.base / "scratch-L1").rglob("brief-*")) == []
    assert rig.worktrees() == ["clone"]
    assert "user." not in rig.git("config", "--local", "--list")
    assert blocked_push_settings(rig) == before


def test_blocked_push_takes_the_repository_from_the_fetch_address(config_lock_rig):
    blocked_push_set(config_lock_rig, BLOCKED_PUSH)
    assert blocked_push_reported(config_lock_rig) == b"no-upload.invalid:blocked\n"
    blocked_push_accepted(config_lock_rig)


def test_blocked_push_is_not_required(config_lock_rig):
    blocked_push_set(config_lock_rig, BLOCKED_PUSH_SAME)
    blocked_push_accepted(config_lock_rig)


@pytest.mark.parametrize("urls", [
    pytest.param(["No-Upload.invalid:Blocked"], id="letter-case"),
    pytest.param([BLOCKED_PUSH + "x"], id="one-more-at-the-end"),
    pytest.param(["x" + BLOCKED_PUSH], id="one-more-at-the-front"),
    pytest.param([BLOCKED_PUSH + " "], id="trailing-space"),
    pytest.param([BLOCKED_PUSH_OTHER], id="another-repository"),
    pytest.param(["/srv/git/app.git"], id="not-on-github"),
    pytest.param([BLOCKED_PUSH, BLOCKED_PUSH_SAME], id="blocked-then-same"),
    pytest.param([BLOCKED_PUSH_SAME, BLOCKED_PUSH], id="same-then-blocked"),
    pytest.param([BLOCKED_PUSH, BLOCKED_PUSH], id="blocked-twice"),
])
def test_blocked_push_near_miss_refuses(config_lock_rig, urls):
    blocked_push_set(config_lock_rig, *urls)
    assert blocked_push_reported(config_lock_rig) == "".join(url + "\n" for url in urls).encode()
    blocked_push_refused(config_lock_rig)


def test_blocked_push_with_a_trailing_cr_refuses(config_lock_rig):
    blocked_push_set(config_lock_rig)
    with open(config_lock_rig.clone / ".git" / "config", "ab") as handle:
        handle.write(b'[remote "origin"]\n\tpushurl = "no-upload.invalid:blocked\r"\n')
    assert blocked_push_reported(config_lock_rig) == b"no-upload.invalid:blocked\r\n"
    blocked_push_refused(config_lock_rig)


# The stored push address names the fetch address's repository in both cases, so a
# shim that is not used shows as a dispatch that succeeds.
@pytest.mark.parametrize("answer, status", [
    pytest.param("", 0, id="empty"),
    pytest.param(BLOCKED_PUSH + "\n", 1, id="failed"),
])
def test_blocked_push_read_without_an_answer_refuses(config_lock_rig, answer, status):
    blocked_push_set(config_lock_rig, BLOCKED_PUSH_SAME)
    blocked_push_shim(config_lock_rig, answer, status)
    blocked_push_refused(config_lock_rig)


def test_blocked_push_rewritten_to_another_repository_refuses(config_lock_rig):
    blocked_push_set(config_lock_rig, BLOCKED_PUSH)
    config_lock_rig.git("config", "--local", "url.%s.insteadOf" % BLOCKED_PUSH_OTHER, BLOCKED_PUSH)
    assert blocked_push_reported(config_lock_rig) == BLOCKED_PUSH_OTHER.encode() + b"\n"
    blocked_push_refused(config_lock_rig)


@pytest.mark.parametrize("fetch", [
    pytest.param([BLOCKED_PUSH], id="blocked-too"),
    pytest.param(["git@github.com:Acme/App.git", BLOCKED_PUSH_OTHER], id="two"),
    pytest.param(["/srv/git/app.git"], id="not-on-github"),
])
def test_blocked_push_with_an_unusable_fetch_address_refuses(config_lock_rig, fetch):
    blocked_push_set(config_lock_rig, BLOCKED_PUSH)
    config_lock_rig.git("config", "--local", "--unset-all", "remote.origin.url")
    for url in fetch:
        config_lock_rig.git("config", "--local", "--add", "remote.origin.url", url)
    assert blocked_push_bytes(config_lock_rig, "remote", "get-url", "--all", "origin") == (
        "".join(url + "\n" for url in fetch).encode())
    assert blocked_push_reported(config_lock_rig) == b"no-upload.invalid:blocked\n"
    blocked_push_refused(config_lock_rig)


def test_blocked_push_does_not_skip_the_visibility_check(config_lock_rig):
    blocked_push_set(config_lock_rig, BLOCKED_PUSH)
    config_lock_rig.env["FIXTURE_VISIBILITY"] = "UNKNOWN"
    blocked_push_refused(config_lock_rig)


# --- the main pin of a fix round --------------------------------------------------
#
# A numeric fix round whose history overlaps origin/main after the row's recorded
# base needs --diff-main. Without it the dispatch stops at the base record, before
# either launch path publishes anything. Every history here is built from empty
# commits in a throwaway clone; the queue, the lane and `gh` are stubs.

MAIN_PIN_ORIGIN = "refs/remotes/origin/main"
MAIN_PIN_REQUIRED = "roll_dispatch_diff_main_required"
MAIN_PIN_UNREADABLE = "roll_dispatch_main_history_unreadable"
MAIN_PIN_MARKER = "ROUND KIND: evidence-only"
MAIN_PIN_RECEIPT_ARGS = ("--from-receipts", "/stores/receipts", "--pr", "7", "--receipts-round", "1")

# The real renderer and what it loads beside the files dispatch_fixture copies.
MAIN_PIN_RENDERER_FILES = (
    "scripts/mk-builder-brief.py", "scripts/mk-fix-brief.py", "scripts/mut-copy.sh", "scripts/mut_copy.py",
    "skills/orchestrate/brief_invariants.py", "skills/orchestrate/references/brief-invariants.md",
    "skills/orchestrate/references/builder-brief-template.md", "skills/_lib/overrides.py",
)

# A harness other than claude takes its brief wording from this override.
MAIN_PIN_BRIEF_METHODS = json.dumps({"version": 1, "methods": {"omp": {
    "FILE_EDIT_RULE": "FILE-EDIT RULE: use the native edit tool.",
    "CLASSIFIER_REFUSAL_RULE": "If a tool call is refused, stop and report it.",
}}})

# Records its arguments beside the brief, its last one, then answers as a live queue does.
MAIN_PIN_STUB_QUEUE = """#!/bin/bash
brief="${@: -1}"
printf '%s\\n' "$@" > "$brief.queue.argv"
echo "QUEUED ${@: -3:1} r${@: -2:1}"
"""

# A dispatch queues a lane and never launches one itself.
MAIN_PIN_STUB_LANE_LAUNCH = """#!/bin/bash
echo "lane-launch.sh was called: $*" >> "$(dirname "$0")/LANE_LAUNCH_CALLED"
exit 97
"""


def main_pin_env(root: Path) -> dict:
    env = {name: value for name, value in os.environ.items()
           if not name.startswith(("GIT_", "LEDGER_", "CLEANUP_", "HARNESS_"))}
    return dict(env, **GIT_ENV, HOME=str(root / "home"), XDG_CONFIG_HOME=str(root / "xdg"),
                LEDGER_DB="/dev/null/roll-dispatch-stub-ledger.db",
                PATH=str(root / "bin") + os.pathsep + env["PATH"])


class MainPinRow:
    """One row with a recorded base, a worktree at that base and a scratch script copy."""

    def __init__(self, root: Path, *, detached: bool = False, renderer: bool = False):
        self.root = root
        self.env = main_pin_env(root)
        self.setup_env = dict(self.env)  # a test may change self.env, for the dispatch alone
        self.tree = dispatch_fixture(root)
        self.stub(self.tree / "roll-queue.sh", MAIN_PIN_STUB_QUEUE)
        self.stub(self.tree / "lane-launch.sh", MAIN_PIN_STUB_LANE_LAUNCH)
        self.stub(root / "bin" / "gh", "#!/bin/sh\necho PRIVATE\n")
        if renderer:
            for name in MAIN_PIN_RENDERER_FILES:
                (root / "toolkit" / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / name, root / "toolkit" / name)
            self.stub(root / "xdg" / "harness-core" / "builder-brief-methods.json", MAIN_PIN_BRIEF_METHODS)
        self.clone = make_clone(root)
        self.base = self.git("rev-parse", "HEAD")
        self.record = root / "scr/dispatch/L5.base"
        self.record.parent.mkdir(parents=True)
        self.record.write_text(self.base + "\n")
        self.launch = ("--detached", "some-model", "high") if detached else ("--claude",)
        # A queued lane runs in <scratch>/<row>/worktree and nowhere else.
        self.wt = root / ("scr/L5/worktree" if detached else "wt/L5")
        self.git("worktree", "add", "-q", "-b", "roll/l5", str(self.wt))

    @staticmethod
    def stub(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def git(self, *args: str, at: Path | None = None) -> str:
        return subprocess.run(["git", "-C", str(at or self.clone), *args], check=True, env=self.setup_env,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, name: str, *parents: str) -> str:
        args = [arg for parent in parents for arg in ("-p", parent)]
        return self.git("commit-tree", "HEAD^{tree}", "-m", name, *args)

    def tips(self, head: str, origin: str) -> None:
        self.git("update-ref", "HEAD", head, at=self.wt)
        self.git("update-ref", MAIN_PIN_ORIGIN, origin)

    def update(self) -> str:
        """The branch merges main; returns main's tip."""
        main = self.commit("main", self.base)
        branch = self.commit("branch", self.base)
        self.tips(self.commit("update", branch, main), main)
        return main

    def run(self, *args: str, number: str = "2", fix: bool = True, text: str | None = None,
            refusal: str | None = None) -> subprocess.CompletedProcess:
        hb = self.root / f"scr/handback/L5-r{number}"
        rows = self.root / "rows.txt"
        rows.write_text("row text\n" if text is None else text)
        before = self.record.read_bytes()
        result = subprocess.run(
            ["bash", str(self.tree / "roll-dispatch.sh"), "--scratch", str(self.root / "scr"), "--row", "L5",
             "--round", number, "--repo-path", str(self.clone), "--branch", "roll/l5", "--wt", str(self.wt),
             "--row-lines", str(rows), "--seat", "tester", *self.launch, *(("--fix",) if fix else ()), *args],
            capture_output=True, text=True, env=self.env, check=False)
        assert self.record.read_bytes() == before
        called = self.tree / "LANE_LAUNCH_CALLED"
        assert not called.exists(), called.read_text()
        if refusal:
            assert result.returncode == 2, f"expected {refusal} before launch"
            assert refusal in result.stderr, f"expected {refusal} on stderr"
            if refusal in (MAIN_PIN_REQUIRED, MAIN_PIN_UNREADABLE):
                other = MAIN_PIN_UNREADABLE if refusal == MAIN_PIN_REQUIRED else MAIN_PIN_REQUIRED
                assert other not in result.stderr
            for token in ("DISPATCH", "AGENT_BRIEF", "QUEUED", "LANE_RESULT_PATH"):
                assert token not in result.stdout
            assert not (hb / "mk-builder-brief.out").exists()
            assert not (hb / "roll-queue.out").exists()
            assert not list(hb.glob("brief-*"))
            assert not list(self.record.parent.glob(f"L5-r{number}.*"))
        else:
            assert result.returncode == 0, "expected admission"
            assert "AGENT_BRIEF=" in result.stdout or "LANE_RESULT_PATH=" in result.stdout
        return result


@pytest.mark.parametrize("detached", [False, True], ids=["claude", "detached"])
def test_main_pin_update_merge(tmp_path, detached):
    row = MainPinRow(tmp_path, detached=detached)
    main = row.update()
    result = row.run(refusal=MAIN_PIN_REQUIRED)
    assert "pass --diff-main" in result.stderr and main not in result.stderr


def test_main_pin_below_head(tmp_path):
    row = MainPinRow(tmp_path)
    main = row.update()
    merge = row.git("rev-parse", "HEAD", at=row.wt)
    (row.record.parent / "L5-r2.head").write_text(merge + "\n")
    row.tips(row.commit("later fix", merge), main)
    row.run(number="3", refusal=MAIN_PIN_REQUIRED)


def test_main_pin_older_main(tmp_path):
    row = MainPinRow(tmp_path)
    main = row.update()
    row.git("update-ref", MAIN_PIN_ORIGIN, row.commit("newer", main))
    row.run(refusal=MAIN_PIN_REQUIRED)


def test_main_pin_reverse_integration(tmp_path):
    row = MainPinRow(tmp_path)
    branch = row.commit("branch", row.base)
    row.tips(branch, row.commit("main took branch", row.commit("other", row.base), branch))
    row.run(refusal=MAIN_PIN_REQUIRED)


@pytest.mark.parametrize("imported", [True, False], ids=["imported", "branch"])
@pytest.mark.parametrize("operation", ["ff", "rebase"])
def test_main_pin_linear(tmp_path, operation, imported):
    row = MainPinRow(tmp_path)
    main = row.commit("main", row.base)
    if operation == "ff":
        row.tips(row.base, main)
        row.git("merge", "--ff-only", main if imported else row.commit("branch", row.base), at=row.wt)
    else:
        row.tips(row.commit("branch", row.base), main if imported else row.base)
        row.git("rebase", "--force-rebase", MAIN_PIN_ORIGIN, at=row.wt)
    row.run(refusal=MAIN_PIN_REQUIRED if imported else None)


def test_main_pin_rewritten_base(tmp_path):
    row = MainPinRow(tmp_path)
    row.tips(row.commit("branch", row.base), row.commit("other root"))
    row.git("rebase", "--onto", MAIN_PIN_ORIGIN, row.base, at=row.wt)
    row.run(refusal="roll_dispatch_base_record_not_ancestor")


@pytest.mark.parametrize("position", [0, 1, 2])
def test_main_pin_octopus(tmp_path, position):
    row = MainPinRow(tmp_path)
    parents = [row.commit(str(i), row.base) for i in range(3)]
    row.tips(row.commit("octopus", *parents), parents[position])
    row.run(refusal=MAIN_PIN_REQUIRED)


@pytest.mark.parametrize("count", [2, 3])
def test_main_pin_other_merge(tmp_path, count):
    row = MainPinRow(tmp_path)
    sides = [row.commit(str(i), row.base) for i in range(count)]
    row.tips(row.commit("other merge", *sides), row.commit("unintegrated", row.base))
    row.run()


def test_main_pin_merge_in_base(tmp_path):
    row = MainPinRow(tmp_path)
    row.update()
    base = row.git("rev-parse", "HEAD", at=row.wt)
    row.record.write_text(base + "\n")
    row.tips(row.commit("branch", base), row.commit("main", base))
    row.run()


@pytest.mark.parametrize("bad", ["missing", "tree", "unrelated"])
def test_main_pin_bad_origin(tmp_path, bad):
    row = MainPinRow(tmp_path)
    if bad == "missing":
        row.git("update-ref", "-d", MAIN_PIN_ORIGIN)
    else:
        origin = row.commit("new root") if bad == "unrelated" else row.git("rev-parse", "HEAD^{tree}")
        row.tips(row.base, origin)
    row.run(refusal=MAIN_PIN_UNREADABLE)


def test_main_pin_missing_object(tmp_path):
    row = MainPinRow(tmp_path)
    missing = row.commit("missing", row.base)
    boundary = row.commit("boundary", missing)
    row.tips(row.commit("branch", row.base), row.commit("main", row.base, boundary))
    common = row.clone / ".git"
    (common / "shallow").write_text(boundary + "\n")
    (common / "objects" / missing[:2] / missing[2:]).rename(tmp_path / "withheld")
    row.run(refusal=MAIN_PIN_UNREADABLE)


def test_main_pin_origin_behind_base(tmp_path):
    # The two tips share history, but not at the base: this is no sign of an import.
    row = MainPinRow(tmp_path)
    base = row.commit("base", row.base)
    row.record.write_text(base + "\n")
    row.tips(row.commit("branch", base), row.base)
    row.run(refusal=MAIN_PIN_UNREADABLE)


def test_main_pin_missing_tip_is_not_fetched(tmp_path):
    row = MainPinRow(tmp_path)
    missing = row.commit("main", row.base)
    row.tips(row.commit("branch", row.base), missing)
    supplier = tmp_path / "supplier.git"
    shutil.copytree(row.clone / ".git", supplier)
    row.git("config", "uploadpack.allowAnySHA1InWant", "true", at=supplier)
    row.git("config", "uploadpack.allowFilter", "true", at=supplier)
    withheld = row.clone / ".git/objects" / missing[:2] / missing[2:]
    withheld.rename(tmp_path / "withheld")
    for name, value in (("core.repositoryFormatVersion", "1"), ("extensions.partialClone", "supplier"),
                        ("remote.supplier.url", str(supplier)), ("remote.supplier.promisor", "true"),
                        ("remote.supplier.partialCloneFilter", "tree:0")):
        row.git("config", name, value)
    row.run(refusal=MAIN_PIN_UNREADABLE)
    # The supplier could have answered: the same read succeeds when git may fetch.
    assert row.git("cat-file", "-t", missing) == "commit"


def test_main_pin_criss_cross(tmp_path):
    row = MainPinRow(tmp_path)
    a, b = row.commit("a", row.base), row.commit("b", row.base)
    row.tips(row.commit("ab", a, b), row.commit("ba", b, a))
    row.run(refusal=MAIN_PIN_UNREADABLE)


@pytest.mark.parametrize("fault", ["walk", "query", "empty", "malformed", "extra", "moving"])
def test_main_pin_git_query(tmp_path, fault):
    row = MainPinRow(tmp_path)
    main = row.update() if fault == "moving" else row.base
    real = shlex.quote(shutil.which("git"))
    query = "rev-list --parents" if fault == "walk" else "merge-base --all"
    # Successful-looking partial output must not override a failed process.
    response = {
        "walk": f"echo {row.base}; exit 1",
        "query": f"echo {row.base}; exit 1",
        "empty": "exit 0",
        "malformed": f"echo '{row.base} '; exit 0",
        "extra": f"echo {row.base}; echo {row.base}; exit 0",
        "moving": f'{real} -C "$2" update-ref {MAIN_PIN_ORIGIN} {row.base}',
    }[fault]
    row.stub(tmp_path / "probe" / "git", f'''#!/bin/sh
case "$*" in
  *" {query} "*) {response} ;;
esac
exec {real} "$@"
''')
    row.env["PATH"] = str(tmp_path / "probe") + os.pathsep + row.env["PATH"]
    row.run(refusal=MAIN_PIN_REQUIRED if fault == "moving" else MAIN_PIN_UNREADABLE)
    if fault == "moving":
        assert row.git("rev-parse", MAIN_PIN_ORIGIN) != main


def main_pin_hide_merge_in_cache(row: MainPinRow, merge: str) -> None:
    """Change only the cached second parent of a non-tip merge (SHA-1 CDAT)."""
    row.git("commit-graph", "write", "--reachable")
    path = row.clone / ".git/objects/info/commit-graph"
    graph = bytearray(path.read_bytes())
    chunks = {bytes(graph[i:i + 4]): int.from_bytes(graph[i + 4:i + 12], "big")
              for i in range(8, 8 + graph[6] * 12, 12)}
    index = (graph.index(bytes.fromhex(merge), chunks[b"OIDL"]) - chunks[b"OIDL"]) // 20
    second = chunks[b"CDAT"] + index * 36 + 24
    graph[second:second + 4] = (0x70000000).to_bytes(4, "big")
    path.chmod(0o644)
    path.write_bytes(graph)


@pytest.mark.parametrize("metadata", ["replace", "graft", "shallow", "cache", "forced-cache"])
def test_main_pin_as_written(tmp_path, metadata):
    row = MainPinRow(tmp_path)
    main = row.update()
    merge = row.git("rev-parse", "HEAD", at=row.wt)
    # Even a cut at the merge leaves a separate path from HEAD to the base.
    row.tips(row.commit("later", row.commit("other", row.base), merge), main)
    if metadata == "replace":
        row.git("replace", merge, row.commit("replacement", row.base))
    elif metadata == "graft":
        (row.clone / ".git/info").mkdir(exist_ok=True)
        (row.clone / ".git/info/grafts").write_text(f"{merge} {row.base}\n")
    elif metadata == "shallow":
        (row.clone / ".git/shallow").write_text(merge + "\n")
    else:
        main_pin_hide_merge_in_cache(row, merge)
        row.env["GIT_CONFIG_PARAMETERS"] = "'core.commitGraph=true'"
        if metadata == "forced-cache":
            row.env["GIT_TEST_COMMIT_GRAPH"] = "1"
    row.run(refusal=MAIN_PIN_REQUIRED)


@pytest.mark.parametrize("detached", [False, True], ids=["claude", "detached"])
@pytest.mark.parametrize("kind", ["code", "evidence-only"])
def test_main_pin_transport(tmp_path, detached, kind):
    row = MainPinRow(tmp_path, detached=detached, renderer=True)
    main = row.update()
    row.run("--round-kind", kind, refusal=MAIN_PIN_REQUIRED)
    row.git("update-ref", "-d", MAIN_PIN_ORIGIN)
    done = row.run("--round-kind", kind, "--diff-main", main)
    brief = tmp_path / "scr/handback/L5-r2/brief-r2.md"
    assert "pins independently observed main " + main in brief.read_text()
    if detached:
        argv = Path(str(brief) + ".queue.argv").read_text().splitlines()
        assert argv[argv.index("--diff-main") + 1] == main
        assert argv[argv.index("--round-kind") + 1] == kind
    else:
        assert f"ROUND_KIND={kind} DIFF_MAIN={main}" in done.stdout


@pytest.mark.parametrize("marker", [None, MAIN_PIN_MARKER, f'"{MAIN_PIN_MARKER}"', MAIN_PIN_MARKER + " "],
                         ids=["explicit", "raw", "quoted", "space"])
def test_main_pin_election(tmp_path, marker):
    row = MainPinRow(tmp_path, renderer=True)
    args = ("--round-kind", "evidence-only") if marker is None else ()
    text = (marker or "row text") + "\n"
    row.update()
    row.run(*args, text=text, refusal=MAIN_PIN_REQUIRED)
    row.tips(row.commit("branch", row.base), row.commit("main", row.base))
    done = row.run(*args, text=text)
    assert ("ROUND_KIND=evidence-only DIFF_MAIN=-" in done.stdout) == (marker in (None, MAIN_PIN_MARKER))


def test_main_pin_receipts_before_render(tmp_path):
    row = MainPinRow(tmp_path)
    row.update()
    row.run(*MAIN_PIN_RECEIPT_ARGS, refusal=MAIN_PIN_REQUIRED)


@pytest.mark.parametrize("pin", ["A" * 40, "a" * 39, "a" * 40 + " ", ""])
def test_main_pin_invalid_pin(tmp_path, pin):
    row = MainPinRow(tmp_path)
    row.run("--diff-main", pin, refusal="--diff-main must be" if pin else "--diff-main needs")


def test_main_pin_repeated_pin(tmp_path):
    row = MainPinRow(tmp_path)
    row.run("--diff-main", row.base, "--diff-main", row.base, refusal="repeated --diff-main")


@pytest.mark.parametrize("number,fix", [("1", True), ("2", False), ("legacy", True)])
def test_main_pin_applicability(tmp_path, number, fix):
    row = MainPinRow(tmp_path)
    row.update()
    # The design gate rejects nonnumeric rounds before base admission.
    row.run(number=number, fix=fix, refusal="design_tier_input_unreadable" if number == "legacy" else None)


# --- the sandboxed Claude lane launch ---------------------------------------------
#
# roll-dispatch.sh --claude-lane starts the builder itself. Every test runs a copy
# of the scripts with no seats file but the three a dispatch needs, on a throwaway
# clone, with the real renderer and launcher unless it says otherwise. `gh`,
# `claude`, the ledger helper and the managed hook check are stubs.

LANE_MODEL = "claude-sonnet-5-5"
# Every dispatch claims through the first; design_block.py asks for the second
# and review_receipts.py for the third while the folder of the first exists.
LANE_KEPT_SEATS_FILES = ("skills/launch-seat/launch_rows.py", "skills/orchestrate/design-triggers.d/seats.json",
                         "guard-paths.d/seats.json")
LANE_TREE_FOLDERS = ("scripts", "skills/_lib", "skills/orchestrate", "skills/launch-seat", "guard-paths.d")

LANE_STUB_CLAUDE = """#!/bin/bash
{ printf 'cwd=%s\\n' "$PWD"; printf 'arg=%s\\n' "$@"; } >> "$LANE_LOGS/claude"
echo "$$" > "$LANE_LOGS/claude.pid"
[ -z "${LANE_CLAUDE_SLEEPS:-}" ] || exec sleep 120
echo '{"result":"ok"}'
exit "${LANE_CLAUDE_EXIT:-0}"
"""

LANE_STUB_ROW_ITEM = """#!/bin/bash
echo "$*" >> "$LANE_LOGS/ledger"
printf 'row-item %s %s: written=1 revision=1\\nfooter\\n' "$1" "$2"
"""

# LANE_AT_CHECK is a shell command run inside the hook check.
LANE_STUB_CHECK = """import json, os, subprocess, sys
with open(os.environ["LANE_LOGS"] + "/check", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
print("hook check ran")
if os.environ.get("LANE_AT_CHECK"):
    subprocess.run(["/bin/sh", "-c", os.environ["LANE_AT_CHECK"]], check=True)
sys.exit(int(os.environ.get("LANE_CHECK_EXIT", "0")))
"""

# Runs the real renderer after an optional shell command, and records the call.
LANE_RENDERER_WRAPPER = """import os, subprocess, sys
with open(os.environ["LANE_LOGS"] + "/renderer", "a") as log:
    log.write("called\\n")
if os.environ.get("LANE_AT_RENDER"):
    subprocess.run(["/bin/sh", "-c", os.environ["LANE_AT_RENDER"]], check=True)
real = os.path.join(os.path.dirname(os.path.abspath(__file__)), "real-renderer.py")
os.execv(sys.executable, [sys.executable, real, *sys.argv[1:]])
"""

# Writes a round 1 design record and reports it as design_tier.py does.
LANE_STUB_GATE = """import os, sys
scratch = sys.argv[sys.argv.index("--scratch") + 1]
fd = os.open(os.path.join(scratch, "dispatch", "L5.design"), os.O_WRONLY | os.O_CREAT | os.O_EXCL)
print("design record L5: created %d:%d" % (os.fstat(fd).st_dev, os.fstat(fd).st_ino))
"""


def lane_tree(dest: Path) -> None:
    parts = json.loads((ROOT / "layers.json").read_text())["parts"]

    def part(name: str) -> str | None:
        while name and name not in parts:
            name = name.rpartition("/")[0]
        return parts.get(name)

    for top in LANE_TREE_FOLDERS:
        for folder, subfolders, names in os.walk(ROOT / top):
            subfolders[:] = [name for name in subfolders if name not in ("tests", "dev", "ci", "__pycache__")]
            for name in names:
                path = (Path(folder) / name).relative_to(ROOT)
                if part(path.as_posix()) == "seats" and path.as_posix() not in LANE_KEPT_SEATS_FILES:
                    continue
                (dest / path.parent).mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / path, dest / path, follow_symlinks=False)
    shutil.copy2(ROOT / "guard-paths.json", dest / "guard-paths.json")


class LaneRig:
    """One row, L5, dispatched with --claude-lane from a tree without seats."""

    def __init__(self, root: Path):
        self.root = root = root.resolve()
        self.tree = root / "toolkit"
        lane_tree(self.tree)
        self.script = self.tree / "scripts/roll-dispatch.sh"
        self.logs = root / "logs"
        self.logs.mkdir()
        self.stub("toolkit/scripts/row-item.sh", LANE_STUB_ROW_ITEM)
        self.stub("toolkit/skills/orchestrate/managed_hook_prereq.py", LANE_STUB_CHECK)
        self.stub("bin/claude", LANE_STUB_CLAUDE)
        self.stub("bin/gh", "#!/bin/sh\necho PRIVATE\n")
        self.protected = self.stub("xdg/harness-core/lane-protected-paths.json",
                                   '{"schema": "lane-protected-paths/v1", "deny_edit": []}')
        self.rows = self.stub("rows.txt", "Collision group: scripts/a.py\n")
        self.env = dict(main_pin_env(root), LANE_LOGS=str(self.logs))
        (root / "home").mkdir()
        self.clone = make_clone(root)
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.invalid")
        self.scratch = root / "scr"
        self.dispatch = self.scratch / "dispatch"
        self.wt = root / "wt" / "L5"
        self.config_lock = self.clone / ".git" / CONFIG_LOCK_NAME
        self.extra: tuple[str, ...] = ()

    shorten_wait = ConfigLockRig.shorten_wait

    def stub(self, name: str, text: str) -> Path:
        MainPinRow.stub(self.root / name, text)
        return self.root / name

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.clone), *args], check=True, env=main_pin_env(self.root),
                              capture_output=True, text=True).stdout.strip()

    def wrap_renderer(self) -> None:
        scripts = self.tree / "scripts"
        (scripts / "mk-builder-brief.py").rename(scripts / "real-renderer.py")
        self.stub("toolkit/scripts/mk-builder-brief.py", LANE_RENDERER_WRAPPER)

    def argv(self, number: str, mode: tuple[str, ...] = ("--claude-lane", LANE_MODEL), row: str = "L5") -> list[str]:
        fix = ("--fix",) if number not in ("1", "01") else ()
        return ["bash", str(self.script), "--scratch", str(self.scratch), "--row", row,
                "--round", number, "--repo-path", str(self.clone), "--branch", "roll/" + row.lower(),
                "--wt", str(self.wt.with_name(row)),
                "--row-lines", str(self.rows), "--seat", "tester", *fix, *self.extra, *mode]

    def run(self, number: str = "1", *, mode: tuple[str, ...] = ("--claude-lane", LANE_MODEL), row: str = "L5",
            **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(self.argv(number, mode, row), capture_output=True, text=True,
                              env={**self.env, **env}, check=False, timeout=60)

    def brief(self, number: str = "1") -> Path:
        return self.scratch / ("handback/L5-r%s/brief-r%s.md" % (number, number))

    def result(self, number: str = "1") -> Path:
        return self.scratch / ("results/L5-build-r%s.json" % number)

    def lock(self) -> Path:
        tag = hashlib.sha256(os.fsencode(self.wt)).hexdigest()[:24]
        return self.scratch / "locks" / ("worktree-%s.lock" % tag)

    def lock_is_free(self, lock: Path | None = None) -> bool:
        with open(lock or self.lock(), "a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
        return True

    def log(self, name: str) -> list[str]:
        path = self.logs / name
        return path.read_text().splitlines() if path.exists() else []

    def launches(self) -> int:
        return sum(line.startswith("cwd=") for line in self.log("claude"))

    def assert_launched(self, done: subprocess.CompletedProcess, launches: int = 1) -> None:
        assert done.returncode == 0, done.stderr
        assert self.launches() == launches
        assert "LANE_WAIT_COMMAND=" in done.stdout and "AGENT_BRIEF=" not in done.stdout

    def assert_refused(self, done: subprocess.CompletedProcess, *reasons: str, launches: int = 0) -> None:
        for reason in reasons:
            assert reason in done.stderr, "expected %s, got: %s" % (reason, done.stderr)
        assert done.returncode == 2, (done.returncode, done.stderr)
        assert self.launches() == launches, "the builder was started"
        assert done.stdout == "", done.stdout
        assert not list(self.dispatch.glob(".L5-*")), "a private brief folder was left"

    def assert_nothing_made(self) -> None:
        assert self.log("ledger") == [], "the row was claimed"
        assert not self.dispatch.exists() and not self.wt.exists()
        assert self.git("branch", "--list", "roll/l5") == ""


@pytest.fixture
def lane_rig(tmp_path: Path) -> LaneRig:
    return LaneRig(tmp_path)


def lane_replace(path: Path) -> str:
    """A shell command that puts another file at `path` and keeps the first one's inode in use."""
    return "mv '%s' '%s.first'; echo other > '%s'" % (path, path, path)


def test_lane_starts_the_builder_with_no_seats(lane_rig):
    left = [path for path in LANE_KEPT_SEATS_FILES if (lane_rig.tree / path).is_file()]
    assert left == list(LANE_KEPT_SEATS_FILES)
    assert not (lane_rig.tree / "scripts/launch-seat.sh").exists()
    done = lane_rig.run()
    lane_rig.assert_launched(done)
    assert "DISPATCH L5 r1 wt=%s brief=%s" % (lane_rig.wt, lane_rig.brief()) in done.stdout.splitlines()
    args = [line[4:] for line in lane_rig.log("claude") if line.startswith("arg=")]
    assert lane_rig.log("claude")[0] == "cwd=%s" % lane_rig.wt
    assert args[args.index("--model") + 1] == LANE_MODEL
    assert str(lane_rig.brief()) in args[-1]
    assert "## Builder envelope" in lane_rig.brief().read_text()
    assert json.loads(lane_rig.result().read_text()) == {"result": "ok"}
    assert (lane_rig.scratch / "results/L5-build-r1.done").read_text() == "0\n"
    assert not list(lane_rig.dispatch.glob(".L5-*"))
    assert lane_rig.lock_is_free()


def test_lane_hook_check_refusal_starts_nothing(lane_rig):
    lane_rig.stub("toolkit/skills/orchestrate/design_tier.py", LANE_STUB_GATE)
    done = lane_rig.run(LANE_CHECK_EXIT="2")
    lane_rig.assert_refused(done, "roll_dispatch_claude_lane_prereq_refused: L5", "hook check ran")
    assert [json.loads(line) for line in lane_rig.log("check")] == [
        ["--harness", "claude", "--project-dir", str(lane_rig.wt)]]
    assert not lane_rig.result().exists()
    assert not lane_rig.brief().exists() and not lane_rig.wt.exists()
    assert not (lane_rig.dispatch / "L5.design").exists()
    assert (lane_rig.dispatch / "L5.base").is_file()
    assert lane_rig.lock_is_free()


@pytest.mark.parametrize("mode, passed", [((), []), (("--attended",), []), (("--unattended",), ["--unattended"])])
def test_lane_hook_check_is_unattended_only_when_the_dispatch_is(lane_rig, mode, passed):
    lane_rig.extra = mode
    lane_rig.assert_launched(lane_rig.run())
    assert [json.loads(line) for line in lane_rig.log("check")] == [
        ["--harness", "claude", "--project-dir", str(lane_rig.wt), *passed]]


# --- a dispatch that did not finish ---


def test_lane_row_lock_lost_before_the_launch(lane_rig):
    lock = lane_rig.dispatch / "L5.lock"
    done = lane_rig.run(LANE_AT_CHECK=lane_replace(lock))
    lane_rig.assert_refused(done, "roll_dispatch_lock_lost: L5 %s" % lock)
    assert lane_rig.brief().is_file() and lane_rig.wt.is_dir()


def test_lane_row_lock_lost_during_a_refusal_removes_nothing(lane_rig):
    lock = lane_rig.dispatch / "L5.lock"
    done = lane_rig.run(LANE_AT_CHECK=lane_replace(lock), LANE_CHECK_EXIT="2")
    lane_rig.assert_refused(done, "roll_dispatch_claude_lane_prereq_refused: L5",
                            "roll_dispatch_lock_lost: L5 %s" % lock)
    assert lane_rig.brief().is_file() and lane_rig.wt.is_dir()


def test_lane_round_kind_conflict(lane_rig):
    lane_rig.assert_launched(lane_rig.run())
    lane_rig.stub("toolkit/scripts/mk-builder-brief.py", CONFIG_LOCK_STUB_BRIEF)
    lane_rig.extra = ("--round-kind", "evidence-only")
    lane_rig.assert_refused(lane_rig.run("2"), "roll_dispatch_round_kind_conflict", launches=1)
    assert not lane_rig.brief("2").exists()


def test_lane_brief_kind_changed_by_the_report(lane_rig):
    ending = "    sys.exit(main())\n"
    text = HELPER.read_text()
    assert text.count(ending) == 1
    lane_rig.stub("toolkit/scripts/hardening_debt.py", text.replace(ending, (
        '    open(sys.argv[sys.argv.index("--out") + 1], "w").write("- X-H1\\n%s\\n")\n' % MAIN_PIN_MARKER)))
    lane_rig.assert_refused(lane_rig.run(), "round_kind_invalid: round_kind_conflict")
    assert not lane_rig.brief().exists()


def test_lane_head_record_refused(lane_rig):
    lane_rig.assert_launched(lane_rig.run())
    (lane_rig.dispatch / "L5-r2.head.lock").mkdir()
    lane_rig.assert_refused(lane_rig.run("2"), "roll_dispatch_round_head_unwritable: ", launches=1)
    assert not lane_rig.brief("2").exists() and lane_rig.wt.is_dir()


# --- a call made again ---


@pytest.mark.parametrize("kind", ["file", "dangling"])
def test_lane_result_there_refuses_before_the_claim(lane_rig, kind):
    lane_rig.result().parent.mkdir(parents=True)
    if kind == "file":
        lane_rig.result().write_text("{}")
    else:
        lane_rig.result().symlink_to(lane_rig.root / "absent")
    lane_rig.assert_refused(lane_rig.run(), "roll_dispatch_lane_result_exists: %s" % lane_rig.result())
    lane_rig.assert_nothing_made()


def lane_receipts(rig: LaneRig) -> tuple[str, ...]:
    """A store with one open finding, and the arguments that render it into a fix brief."""
    import receipt_rig
    # The reader refuses a store under a temp root, as pytest's own folder is.
    receipt_rig.write_temp_roots(rig.tree / "scripts", [rig.root / receipt_rig.LANE_TMP])
    rig.env["TMPDIR"] = str(receipt_rig.mkdir_private(rig.root / receipt_rig.LANE_TMP))
    store = receipt_rig.Boundary.new_store(rig.root / "rv" / "receipts")
    finding = {"file": "scripts/a.py", "line": 3, "description": "it breaks", "reach": "user", "breaks": "gate",
               "evidence": "probed", "cell": "block", "cell_reason": None}
    data = json.dumps({
        "lane": "claude-empirical", "served_model": "claude-opus-5-6", "pr": 7, "pr_repo": "acme/app",
        "reviewed_head": "a" * 40, "round": 1, "verdict": "changes_requested", "open_bugs": 1,
        "severity_rubric": "v2", "findings": [finding], "cells": {"block": 1, "harden": 0, "nit": 0},
        "hardened_carried": [], "resolved_carried": [], "result_path": "/dev/null"}).encode()
    receipt = store / "pr-7-claude-empirical-r1" / "review-run.json"
    receipt.parent.mkdir()
    receipt.write_bytes(data)
    (store / "review-run.index").write_text(receipt_rig.index_line(store, receipt, data))
    return ("--from-receipts", str(store), "--pr", "7", "--receipts-round", "1")


@pytest.mark.parametrize("number", ["1", "2"])
@pytest.mark.parametrize("refusal", ["hook-check", "protected-paths"])
def test_lane_refused_call_can_be_run_again(lane_rig, number, refusal):
    findings = lane_rig.dispatch / "L5-r2.findings"
    before = 0
    if number == "2":
        lane_rig.assert_launched(lane_rig.run())
        before = 1
        lane_rig.extra = lane_receipts(lane_rig)
    if refusal == "hook-check":
        done = lane_rig.run(number, LANE_CHECK_EXIT="2")
        reason = "roll_dispatch_claude_lane_prereq_refused: L5"
    else:
        good = lane_rig.protected.read_text()
        lane_rig.protected.write_text("{}")
        done = lane_rig.run(number)
        lane_rig.protected.write_text(good)
        reason = "roll_dispatch_claude_lane_refused: L5"
        assert "claude_lane_protected_paths_invalid" in done.stderr
    lane_rig.assert_refused(done, reason, launches=before)
    assert not lane_rig.brief(number).exists() and not findings.exists()
    assert lane_rig.wt.exists() == (number == "2"), "only a worktree this call added is taken back"
    lane_rig.assert_launched(lane_rig.run(number), before + 1)
    assert findings.exists() == (number == "2")


def test_lane_refused_evidence_round_leaves_no_head_record(lane_rig):
    lane_rig.assert_launched(lane_rig.run())
    lane_rig.extra = ("--round-kind", "evidence-only")
    head, snapshot = lane_rig.dispatch / "L5-r2.head", lane_rig.dispatch / "L5-r2.snapshot.json"
    done = lane_rig.run("2", LANE_CHECK_EXIT="2")
    lane_rig.assert_refused(done, "roll_dispatch_claude_lane_prereq_refused: L5", launches=1)
    assert not head.exists() and not snapshot.exists()
    lane_rig.assert_launched(lane_rig.run("2"), 2)
    assert head.read_text().splitlines()[1:] == [MAIN_PIN_MARKER]
    now = lane_rig.brief("2").stat()
    assert json.loads(snapshot.read_text())["brief-r2.md"] == [now.st_mtime_ns, now.st_size]


@pytest.mark.parametrize("name", ["L5-r2.head", "L5-r2.snapshot.json"])
def test_lane_recorded_round_is_not_dispatched_again(lane_rig, name):
    lane_rig.assert_launched(lane_rig.run())
    lane_rig.wrap_renderer()
    (lane_rig.dispatch / name).write_text("x\n")
    done = lane_rig.run("2")
    lane_rig.assert_refused(done, "roll_dispatch_lane_round_recorded: %s" % (lane_rig.dispatch / name), launches=1)
    assert lane_rig.log("renderer") == []


@pytest.mark.parametrize("when", ["before", "during"])
def test_lane_never_replaces_a_brief_it_did_not_make(lane_rig, when):
    lane_rig.wrap_renderer()
    brief = lane_rig.brief()
    env = {}
    if when == "before":
        brief.parent.mkdir(parents=True)
        brief.write_text("theirs\n")
    else:
        env["LANE_AT_RENDER"] = "echo theirs > '%s'" % brief
    lane_rig.assert_refused(lane_rig.run(**env), "roll_dispatch_lane_brief_exists: %s" % brief)
    assert brief.read_text() == "theirs\n"
    assert lane_rig.log("renderer") == ([] if when == "before" else ["called"])


def test_lane_brief_that_cannot_be_published(lane_rig):
    lane_rig.wrap_renderer()
    folder = lane_rig.brief().parent
    # The hand-back folder goes away while the brief is rendered.
    done = lane_rig.run(LANE_AT_RENDER="mv '%s' '%s.gone'" % (folder, folder))
    lane_rig.assert_refused(done, "roll_dispatch_lane_brief_unpublished: %s" % lane_rig.brief())
    assert not lane_rig.wt.exists()


@pytest.mark.parametrize("which", ["brief", "findings"])
def test_lane_rollback_leaves_another_file(lane_rig, which):
    lane_rig.assert_launched(lane_rig.run())
    lane_rig.extra = lane_receipts(lane_rig)
    paths = {"brief": lane_rig.brief("2"), "findings": lane_rig.dispatch / "L5-r2.findings"}
    done = lane_rig.run("2", LANE_AT_CHECK=lane_replace(paths[which]), LANE_CHECK_EXIT="2")
    lane_rig.assert_refused(done, "roll_dispatch_claude_lane_prereq_refused: L5",
                            "warning: roll-dispatch left a file in place", launches=1)
    assert {name: path.exists() for name, path in paths.items()} == {name: name == which for name in paths}
    assert paths[which].read_text() == "other\n"


# --- arguments and status ---


@pytest.mark.parametrize("mode,number,reason", [
    (("--claude-lane",), "1", "--claude-lane needs a model id"),
    (("--claude-lane", ""), "1", "--claude-lane needs a model id"),
    (("--claude-lane", "--fix"), "1", "--claude-lane needs a model id"),
    (("--claude-lane", LANE_MODEL, "--claude-lane", LANE_MODEL), "1", "repeated --claude-lane"),
    (("--claude-lane", LANE_MODEL, "--claude"), "1", "--claude-lane excludes --claude and --detached"),
    (("--claude-lane", LANE_MODEL, "--detached", "some-model", "high"), "1",
     "--claude-lane excludes --claude and --detached"),
    (("--claude-lane", LANE_MODEL, "--detached", "", "high"), "1", "--claude-lane excludes --claude and --detached"),
    (("--claude-lane", "sonnet"), "1", "claude_lane_model_unpinned"),
    (("--claude-lane", LANE_MODEL), "r2", "--claude-lane needs --round as a whole number"),
    (("--claude-lane", LANE_MODEL), "02", "--claude-lane needs --round as a whole number"),
], ids=["absent", "empty", "flag", "twice", "claude", "detached", "detached-empty", "alias", "r2", "02"])
def test_lane_arguments_refuse_before_the_claim(lane_rig, mode, number, reason):
    done = lane_rig.run(number, mode=mode)
    assert "usage: " not in done.stderr, "the usage text names the refusals too"
    lane_rig.assert_refused(done, reason)
    lane_rig.assert_nothing_made()


def test_lane_needs_claude_on_the_path(lane_rig):
    only = lane_rig.root / "only"
    only.mkdir()
    for name, target in (("python3", sys.executable), ("git", shutil.which("git")), ("bash", shutil.which("bash"))):
        (only / name).symlink_to(os.path.realpath(target))
    (only / "gh").symlink_to(lane_rig.root / "bin/gh")
    path = os.pathsep.join((str(only), "/usr/bin", "/bin"))
    assert shutil.which("claude", path=path) is None
    lane_rig.assert_refused(lane_rig.run(PATH=path), "roll_dispatch_claude_missing")
    lane_rig.assert_nothing_made()


def test_lane_exit_status_is_the_lanes_own(lane_rig):
    done = lane_rig.run(LANE_CLAUDE_EXIT="7")
    assert done.returncode == 7, done.stderr
    assert lane_rig.launches() == 1


def test_claude_mode_still_only_prints(lane_rig):
    done = lane_rig.run(mode=("--claude",))
    assert done.returncode == 0, done.stderr
    assert "AGENT_BRIEF=%s " % lane_rig.brief() in done.stdout
    assert lane_rig.launches() == 0 and lane_rig.log("check") == []
    assert not (lane_rig.scratch / "locks").exists()


# --- one builder in a worktree ---


@pytest.fixture
def lane_rig_outside_tmp():
    # roll-queue.sh refuses a worktree under /tmp before it reaches the lock.
    root = Path(tempfile.mkdtemp(prefix="lane-dispatch-", dir="/var/tmp"))
    try:
        yield LaneRig(root)
    finally:
        shutil.rmtree(root)


def lane_queue(rig: LaneRig) -> subprocess.CompletedProcess:
    """roll-queue.sh on the rig's worktree, from the same scratch folder."""
    from test_lane_engine_identity import declare_scratch_engine
    xdg = rig.root / "queue-xdg"
    link = rig.scratch / "L5" / "worktree"
    if not xdg.exists():
        declare_scratch_engine(rig.root / "engine", xdg)
        rig.stub("bin/codex", "#!/bin/sh\nexit 97\n")
        link.parent.mkdir()
        link.symlink_to(rig.wt)
    return subprocess.run(
        ["bash", str(rig.tree / "scripts/roll-queue.sh"), "--attended", "--scratch", str(rig.scratch), "L5", "2",
         str(rig.brief())], capture_output=True, text=True, timeout=60, check=False,
        env={**rig.env, "XDG_CONFIG_HOME": str(xdg), "ROLL_MODEL": "xai-oauth/grok-4.7"})


LANE_SLEEP_LINE = '[ -z "${LANE_CLAUDE_SLEEPS:-}" ] || exec sleep 120\n'
# Two places in the launcher where a test puts a line of its own: just before
# claude is started, and just after, before its pid is recorded.
LANE_AT_START = "            try:\n                proc = subprocess.Popen(\n"
LANE_STARTED = "        unrecorded = None\n"
LANE_KILL = "os.kill(os.getpid(), signal.SIGKILL)\n"
LANE_CHILD = 'sleep 120 & echo "$!" > "$LANE_LOGS/child.pid"\n'


def lane_builder(rig: LaneRig, body: str) -> None:
    """The stub claude, with `body` where it would sleep."""
    assert LANE_STUB_CLAUDE.count(LANE_SLEEP_LINE) == 1
    rig.stub("bin/claude", LANE_STUB_CLAUDE.replace(LANE_SLEEP_LINE, body))


def lane_patch(rig: LaneRig, old: str, new: str) -> None:
    """Change one place in the rig's own copy of the launcher."""
    path = rig.tree / "scripts/claude_lane.py"
    text = path.read_text()
    assert text.count(old) == 1, "the launcher has %d of %r" % (text.count(old), old)
    path.write_text(text.replace(old, new))


def lane_seconds(rig: LaneRig, name: str, was: int, seconds: int) -> None:
    lane_patch(rig, "\nGROUP_%s_SECONDS = %d\n" % (name, was), "\nGROUP_%s_SECONDS = %d\n" % (name, seconds))


def lane_start(rig: LaneRig, interrupts=signal.SIG_DFL, **env: str) -> subprocess.Popen:
    """Round 1, left running. bash, the launcher's shell and the launcher are one process, by exec."""
    def set_signals() -> None:
        signal.signal(signal.SIGINT, interrupts)
        signal.signal(signal.SIGQUIT, interrupts)
    return subprocess.Popen(rig.argv("1"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env={**rig.env, **env}, preexec_fn=set_signals)


def lane_pid(rig: LaneRig, name: str = "claude") -> int:
    path = rig.logs / (name + ".pid")
    config_lock_until(str(path), lambda: path.exists() and path.read_text().strip())
    return int(path.read_text())


def lane_holder(rig: LaneRig) -> Path:
    return rig.lock().with_suffix(".holder")


def lane_record(rig: LaneRig, waiter: int, gate: object) -> str:
    return "roll-queue-holder/v1\nwaiter=%d\ngate=%s\npgid=%s\nrow=L5\nround=1\nresult=%s\n" % (
        waiter, gate, gate, rig.result())


def lane_recorded(rig: LaneRig, launcher: subprocess.Popen) -> int:
    """The builder's pid, once the holder record names it."""
    claude = lane_pid(rig)
    config_lock_until("the complete record", lambda: lane_holder(rig).read_text() == lane_record(
        rig, launcher.pid, claude))
    return claude


def lane_group_gone(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    return False


def lane_clean(rig: LaneRig, launcher: subprocess.Popen | None = None) -> None:
    """Kill what a test left running, by the pids it recorded."""
    if launcher is not None:
        launcher.kill()
        launcher.wait()
    path = rig.logs / "claude.pid"
    if path.exists():
        try:
            os.killpg(int(path.read_text()), signal.SIGKILL)
        except OSError:
            pass


def lane_assert_busy(rig: LaneRig, launches: int = 1) -> str:
    done = rig.run("2")
    rig.assert_refused(done, "roll_dispatch_worktree_locked: %s (lock %s; " % (rig.wt, rig.lock()), launches=launches)
    return done.stderr


def lane_assert_ended(rig: LaneRig, status: int, launches: int = 1) -> None:
    """The lane left its done file and no record, and the next round gets in."""
    assert (rig.scratch / "results/L5-build-r1.done").read_text() == "%d\n" % status
    assert not lane_holder(rig).exists() and rig.lock_is_free()
    rig.stub("bin/claude", LANE_STUB_CLAUDE)
    rig.assert_launched(rig.run("2"), launches + 1)


def test_lane_keeps_the_worktree_while_claude_runs(lane_rig_outside_tmp):
    rig = lane_rig_outside_tmp
    launcher = lane_start(rig, LANE_CLAUDE_SLEEPS="1")

    def assert_busy(holder: str) -> None:
        lane_assert_busy(rig)
        queued = lane_queue(rig)
        assert queued.returncode == 2 and "roll_queue_worktree_locked: " in queued.stderr, queued.stderr
        assert "holder: %s row=L5 round=1 " % holder in queued.stderr

    try:
        claude = lane_recorded(rig, launcher)
        assert claude != launcher.pid and not rig.lock_is_free()
        named = "gate pid=%d gate pgid=%d" % (claude, claude)
        assert_busy("waiter pid=%d %s" % (launcher.pid, named))
        launcher.kill()
        launcher.wait()
        assert rig.lock_is_free(), "something besides the launcher holds the lock"
        os.kill(claude, 0)
        assert_busy(named)
    finally:
        lane_clean(rig, launcher)
    config_lock_until("the group to end", lambda: lane_group_gone(claude))
    rig.assert_launched(rig.run("2"), 2)


def test_lane_builder_cannot_release_the_lock(lane_rig):
    lane_rig.stub("bin/claude", "#!%s\n" % sys.executable + """import fcntl, os
for fd in range(3, 256):
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
open(os.environ["LANE_LOGS"] + "/claude", "a").write("cwd=\\n")
open(os.environ["LANE_LOGS"] + "/claude.pid", "w").write(str(os.getpid()))
os.execvp("sleep", ["sleep", "120"])
""")
    launcher = lane_start(lane_rig)
    try:
        lane_recorded(lane_rig, launcher)
        assert not lane_rig.lock_is_free(), "the builder released the lock"
        lane_assert_busy(lane_rig)
    finally:
        lane_clean(lane_rig, launcher)


@pytest.mark.parametrize("when", ["before", "after"])
def test_lane_launcher_killed_around_the_start(lane_rig_outside_tmp, when):
    rig = lane_rig_outside_tmp
    launcher_file = rig.tree / "scripts/claude_lane.py"
    good = launcher_file.read_text()
    if when == "before":
        lane_patch(rig, LANE_AT_START, "            " + LANE_KILL + LANE_AT_START)
    else:
        lane_patch(rig, LANE_STARTED, "        " + LANE_KILL + LANE_STARTED)
    launches = 1 if when == "after" else 0
    try:
        done = rig.run(LANE_CLAUDE_SLEEPS="1")
        assert done.returncode == -signal.SIGKILL, done.stderr
        if launches:
            os.kill(lane_pid(rig), 0)
        assert rig.lock_is_free()
        waiter = int(lane_holder(rig).read_text().splitlines()[1].partition("=")[2])
        assert lane_holder(rig).read_text() == lane_record(rig, waiter, "starting")
        said = lane_assert_busy(rig, launches)
        assert "check that no builder is working in %s, then remove that record by hand: %s\n" % (
            rig.wt, lane_holder(rig)) in said
        queued = lane_queue(rig)
        assert queued.returncode == 2 and "roll_queue_worktree_holder_malformed: " in queued.stderr, queued.stderr
    finally:
        lane_clean(rig)
    # Even then nothing says that no builder was started: the record is a person's to remove.
    lane_assert_busy(rig, launches)
    lane_holder(rig).unlink()
    launcher_file.write_text(good)
    rig.assert_launched(rig.run("2"), launches + 1)


def test_lane_record_names_the_builder_and_goes_when_it_ends(lane_rig):
    lane_builder(lane_rig, 'until [ -e "$LANE_LOGS/go" ]; do sleep 0.05; done\n')
    launcher = lane_start(lane_rig)
    try:
        lane_recorded(lane_rig, launcher)
        (lane_rig.logs / "go").touch()
        assert launcher.wait(timeout=30) == 0
        lane_assert_ended(lane_rig, 0)
    finally:
        lane_clean(lane_rig, launcher)


@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP", "SIGINT", "SIGQUIT"])
def test_lane_signal_to_the_launcher_ends_the_builders_group(lane_rig, name):
    lane_builder(lane_rig, LANE_CHILD + "wait\n")
    launcher = lane_start(lane_rig)
    signum = getattr(signal, name)
    try:
        claude = lane_recorded(lane_rig, launcher)
        assert os.getpgid(lane_pid(lane_rig, "child")) == claude != os.getpgid(launcher.pid)
        launcher.send_signal(signum)
        assert launcher.wait(timeout=30) == 128 + signum
        assert lane_group_gone(claude), "the builder's child was left running"
        lane_assert_ended(lane_rig, 128 + signum)
    finally:
        lane_clean(lane_rig, launcher)


@pytest.mark.parametrize("name", ["SIGINT", "SIGQUIT"])
def test_lane_signal_ignored_at_the_start_stays_ignored(lane_rig, name):
    launcher = lane_start(lane_rig, signal.SIG_IGN, LANE_CLAUDE_SLEEPS="1")
    try:
        lane_recorded(lane_rig, launcher)
        launcher.send_signal(getattr(signal, name))
        time.sleep(0.3)
        launcher.send_signal(signal.SIGTERM)
        assert launcher.wait(timeout=30) == 128 + signal.SIGTERM
    finally:
        lane_clean(lane_rig, launcher)


def test_lane_builder_may_finish_after_a_signal(lane_rig):
    # The second signal does not shorten the time the first one gives.
    lane_builder(lane_rig, """trap 'sleep 1; echo yes > "$LANE_LOGS/finished"; exit 0' TERM\n""" + LANE_CHILD + "wait\n")
    launcher = lane_start(lane_rig)
    try:
        lane_recorded(lane_rig, launcher)
        lane_pid(lane_rig, "child")
        launcher.send_signal(signal.SIGTERM)
        time.sleep(0.4)
        launcher.send_signal(signal.SIGTERM)
        assert launcher.wait(timeout=30) == 128 + signal.SIGTERM
        assert (lane_rig.logs / "finished").exists(), "the builder was killed before its time was up"
        assert not lane_holder(lane_rig).exists()
    finally:
        lane_clean(lane_rig, launcher)


def test_lane_builder_that_ignores_the_signal_is_killed(lane_rig):
    lane_seconds(lane_rig, "TERM", 10, 1)
    lane_builder(lane_rig, "trap '' TERM\necho yes > \"$LANE_LOGS/ignoring\"\nexec sleep 120\n")
    launcher = lane_start(lane_rig)
    try:
        claude = lane_recorded(lane_rig, launcher)
        config_lock_until("the trap", (lane_rig.logs / "ignoring").exists)
        launcher.send_signal(signal.SIGTERM)
        assert launcher.wait(timeout=30) == 128 + signal.SIGTERM
        assert lane_group_gone(claude)
        lane_assert_ended(lane_rig, 128 + signal.SIGTERM)
    finally:
        lane_clean(lane_rig, launcher)


def test_lane_signal_before_the_start_starts_nothing(lane_rig):
    # The patch sends the signal once the record is there, and reports any later start.
    flush = "        sys.stdout.flush()\n"
    lane_patch(lane_rig, flush, flush + """        os.kill(os.getpid(), signal.SIGTERM)
        real = subprocess.Popen
        subprocess.Popen = lambda *a, **k: (print("a builder was started", file=sys.stderr), real(*a, **k))[1]
""")
    done = lane_rig.run()
    assert "a builder was started" not in done.stderr
    assert done.returncode == 128 + signal.SIGTERM, done.stderr
    assert lane_rig.launches() == 0
    shutil.copy2(SCRIPTS / "claude_lane.py", lane_rig.tree / "scripts/claude_lane.py")
    lane_assert_ended(lane_rig, 128 + signal.SIGTERM, launches=0)


def test_lane_group_that_outlives_the_builder_keeps_the_worktree(lane_rig):
    lane_seconds(lane_rig, "LINGER", 10, 1)
    lane_builder(lane_rig, LANE_CHILD)
    try:
        done = lane_rig.run()
        claude = lane_pid(lane_rig)
        assert done.returncode == 0, done.stderr
        assert "process group %d is still there" % claude in done.stderr
        assert (lane_rig.scratch / "results/L5-build-r1.done").read_text() == "0\n"
        os.kill(lane_pid(lane_rig, "child"), 0)
        assert lane_rig.lock_is_free()
        lane_assert_busy(lane_rig)
    finally:
        lane_clean(lane_rig)
    config_lock_until("the group to end", lambda: lane_group_gone(claude))
    lane_rig.stub("bin/claude", LANE_STUB_CLAUDE)
    lane_rig.assert_launched(lane_rig.run("2"), 2)


def test_lane_waits_for_a_group_that_ends_soon_after_the_builder(lane_rig):
    lane_builder(lane_rig, LANE_CHILD.replace("120", "1"))
    lane_rig.assert_launched(lane_rig.run())
    lane_assert_ended(lane_rig, 0)


@pytest.mark.parametrize("failure", ["os-error", "other"])
def test_lane_start_that_fails_leaves_no_record(lane_rig, failure):
    # With its folder gone the start itself fails.
    line = 'p["worktree"] += "-gone"' if failure == "os-error" else 'raise RuntimeError("no start")'
    lane_patch(lane_rig, LANE_AT_START, LANE_AT_START.replace("proc =", line + "\n                proc ="))
    done = lane_rig.run()
    assert done.returncode == 1 and lane_rig.launches() == 0, done.stderr
    assert ("no start" if failure == "other" else "FileNotFoundError") in done.stderr
    shutil.copy2(SCRIPTS / "claude_lane.py", lane_rig.tree / "scripts/claude_lane.py")
    lane_assert_ended(lane_rig, 1, launches=0)


def test_lane_start_that_fails_after_a_process_was_made_keeps_the_record(lane_rig):
    lane_patch(lane_rig, LANE_AT_START, """            def fail_late(*args, **options):
                subprocess.Popen(*args, **options)
                raise RuntimeError("late")
""" + LANE_AT_START.replace("subprocess.Popen", "fail_late"))
    try:
        done = lane_rig.run(LANE_CLAUDE_SLEEPS="1")
        assert done.returncode == 1 and "late" in done.stderr, done.stderr
        os.kill(lane_pid(lane_rig), 0)
        assert "\ngate=starting\npgid=starting\n" in lane_holder(lane_rig).read_text()
        lane_assert_busy(lane_rig)
    finally:
        lane_clean(lane_rig)


@pytest.mark.parametrize("group", ["gone", "unclear"])
def test_lane_builder_that_cannot_be_recorded_is_stopped(lane_rig, group):
    # A line break in a field makes the second write, and only that one, fail.
    lane_patch(lane_rig, LANE_STARTED, LANE_STARTED + '        p["result"] += "\\n"\n')
    if group == "unclear":
        lane_seconds(lane_rig, "TERM", 10, 1)
        lane_seconds(lane_rig, "KILL", 5, 1)
        lane_patch(lane_rig, "        except ProcessLookupError:\n            return True\n        except OSError:\n",
                   "        except OSError:\n")
    lane_builder(lane_rig, 'echo "$$" > "$LANE_LOGS/claude.pid"\nexec sleep 120\n')
    try:
        done = lane_rig.run()
        assert done.returncode == 1 and "claude_lane_holder_unwritable\n" in done.stderr, done.stderr
        assert (lane_rig.scratch / "results/L5-build-r1.done").read_text() == "1\n"
        assert lane_rig.lock_is_free()
        assert not (lane_rig.logs / "claude.pid").exists() or lane_group_gone(lane_pid(lane_rig))
        assert lane_holder(lane_rig).exists() == (group == "unclear")
        assert ("; the holder record stays: %s\n" % lane_holder(lane_rig) in done.stderr) == (group == "unclear")
    finally:
        lane_clean(lane_rig)


def lane_dead_pid() -> int:
    process = subprocess.Popen(["true"])
    process.wait()
    return process.pid


@pytest.mark.parametrize("live", ["waiter", "gate", "pgid", None, "malformed", "unreadable", "starting"])
def test_lane_holder_record(lane_rig, live):
    lane_rig.lock().parent.mkdir(parents=True)
    holder = lane_rig.lock().with_suffix(".holder")
    dead = lane_dead_pid()
    pids = {"waiter": dead, "gate": dead, "pgid": dead}
    if live in pids:
        pids[live] = os.getpgrp() if live == "pgid" else os.getpid()
    holder.write_text("roll-queue-holder/v1\nwaiter=%(waiter)d\ngate=%(gate)d\npgid=%(pgid)d\n" % pids
                      + "row=L5\nround=1\nresult=/r\n" + ("extra\n" if live == "malformed" else ""))
    if live == "unreadable":
        holder.unlink()
        holder.mkdir()
    if live == "starting":
        holder.write_text(lane_record(lane_rig, dead, "starting"))
    done = lane_rig.run()
    # The whole way out is said there, and only for the record a person has to remove.
    help_line = "check that no builder is working in %s, then remove that record by hand: %s\n" % (lane_rig.wt, holder)
    assert (help_line in done.stderr) == (live == "starting"), done.stderr
    if live is None:
        lane_rig.assert_launched(done)
        assert not holder.exists(), "the launcher replaces the dead record and removes its own"
    else:
        lane_rig.assert_refused(done, "roll_dispatch_worktree_locked: %s " % lane_rig.wt)
        assert not lane_rig.wt.exists() and lane_rig.lock_is_free()


@pytest.mark.parametrize("kind", ["directory", "symlink", "fifo"])
def test_lane_lock_path_that_is_not_a_file(lane_rig, kind):
    lane_rig.lock().parent.mkdir(parents=True)
    if kind == "directory":
        lane_rig.lock().mkdir()
    elif kind == "symlink":
        lane_rig.lock().symlink_to(lane_rig.root / "elsewhere")
    else:
        os.mkfifo(lane_rig.lock())
    lane_rig.assert_refused(lane_rig.run(), "roll_dispatch_worktree_lock_unavailable: %s" % lane_rig.lock())
    assert not lane_rig.wt.exists() and not (lane_rig.root / "elsewhere").exists()


def test_lane_lock_held_elsewhere_makes_nothing(lane_rig):
    lane_rig.stub("toolkit/skills/orchestrate/design_tier.py", LANE_STUB_GATE)
    lane_rig.lock().parent.mkdir(parents=True)
    with open(lane_rig.lock(), "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        done = lane_rig.run()
    lane_rig.assert_refused(done, "roll_dispatch_worktree_locked: %s (lock %s; " % (lane_rig.wt, lane_rig.lock()))
    assert not lane_rig.wt.exists() and not (lane_rig.dispatch / "L5.design").exists()
    assert lane_rig.git("branch", "--list", "roll/l5") == "", "the worktree was added before the lock was taken"


def test_lane_lock_is_held_while_the_worktree_is_added(lane_rig):
    seen = lane_rig.logs / "hook"
    hook = lane_rig.stub("clone/.git/hooks/post-checkout", "#!%s\n" % sys.executable + """import fcntl, sys
try:
    with open(%r, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    state = "free"
except BlockingIOError:
    state = "held"
except OSError as error:
    state = repr(error)
open(%r, "a").write(state + "\\n")
""" % (str(lane_rig.lock()), str(seen)))
    assert hook.is_file()
    lane_rig.assert_launched(lane_rig.run())
    assert seen.read_text() == "held\n"


@pytest.mark.parametrize("check_exit", ["0", "2"], ids=["check-passes", "check-refuses"])
def test_lane_worktree_lock_lost(lane_rig, check_exit):
    done = lane_rig.run(LANE_AT_CHECK=lane_replace(lane_rig.lock()), LANE_CHECK_EXIT=check_exit)
    lane_rig.assert_refused(done, "roll_dispatch_worktree_lock_lost: %s %s" % (lane_rig.wt, lane_rig.lock()))
    assert lane_rig.wt.is_dir() and lane_rig.brief().is_file()


def test_lane_worktree_path_that_changes_once_it_exists(lane_rig):
    # The clone's hook, which runs inside the add, moves the parent folder and
    # leaves a link in its place.
    parent = lane_rig.wt.parent
    real = parent.with_name("moved")
    lane_rig.stub("clone/.git/hooks/post-checkout", "#!/bin/sh\nmv '%s' '%s'\nln -s '%s' '%s'\n"
                  % (parent, real, real, parent))
    done = lane_rig.run()
    lane_rig.assert_refused(done, "roll_dispatch_worktree_path_changed: %s is now %s" % (lane_rig.wt, real / "L5"))
    assert (real / "L5").is_dir() and not lane_rig.brief().exists()
    assert lane_rig.lock_is_free()
    lane_rig.assert_launched(lane_rig.run())
    assert lane_rig.log("claude")[0] == "cwd=%s" % (real / "L5")


# --- the clone's config lock ---
#
# The worktree add and the identity writes take turns at the clone's .git/config
# in this mode too, and the builder starts after the last of them.


def lane_public(rig: LaneRig) -> None:
    """A public repository, whose dispatch also writes the committer identity."""
    rig.stub("bin/gh", CONFIG_LOCK_STUB_GH)
    # An identity in the environment would outrank the one the dispatch writes.
    rig.env = {name: value for name, value in rig.env.items()
               if not name.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_"))}
    rig.env["FIXTURE_VISIBILITY"] = "PUBLIC"


@pytest.mark.parametrize("step", ["worktree", "identity"])
def test_lane_config_lock_not_taken_starts_nothing(lane_rig, step):
    lane_rig.shorten_wait()
    lane_public(lane_rig)
    lock = lane_rig.config_lock
    if step == "worktree":
        with open(lock, "w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            done = lane_rig.run()
    else:
        # The account is read between the add and the identity writes.
        done = lane_rig.run(FIXTURE_AT_API="mv '%s' '%s.old'; mkdir '%s'" % (lock, lock, lock))
    lane_rig.assert_refused(done)
    assert done.stderr.splitlines().count("roll_dispatch_config_busy: L5 %s" % lock) == 1, done.stderr
    assert not lane_rig.wt.exists() and not lane_rig.brief().exists()
    assert (lane_rig.git("branch", "--list", "roll/l5") == "") == (step == "worktree")
    assert lane_rig.git("config", "--local", "user.email") == "t@example.invalid"
    assert lane_rig.lock_is_free()
    if step == "identity":
        lock.rmdir()
    lane_rig.assert_launched(lane_rig.run())


def test_three_lanes_started_together_never_overlap_in_a_config_write(lane_rig):
    lane_public(lane_rig)
    shim = lane_rig.root / "shim"
    shim.mkdir()
    lane_rig.env.update(SHIM_GIT=shutil.which("git", path=lane_rig.env["PATH"]), SHIM_DIR=str(shim))
    lane_rig.stub("bin/git", CONFIG_LOCK_SHIM)
    started = [subprocess.Popen(lane_rig.argv("1", row=row), env=lane_rig.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                                start_new_session=True) for row in CONFIG_LOCK_ROWS]
    results = [config_lock_finish(proc) for proc in started]
    assert [rc for rc, _ in results] == [0, 0, 0], results
    assert sorted((shim / "log").read_text().splitlines()) == ["enter identity"] * 6 + ["enter worktree"] * 3
    assert lane_rig.launches() == 3


def test_lane_builder_does_not_hold_the_config_lock(lane_rig):
    pid_file = lane_rig.logs / "claude.pid"
    launcher = subprocess.Popen(lane_rig.argv("1"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env={**lane_rig.env, "LANE_CLAUDE_SLEEPS": "1"})
    claude = None
    try:
        config_lock_until("the lane", lambda: pid_file.exists() and pid_file.read_text().strip())
        claude = int(pid_file.read_text())
        assert not lane_rig.lock_is_free(), "the lane holds its worktree lock"
        assert lane_rig.config_lock.is_file(), "the dispatch never took the config lock"
        assert lane_rig.lock_is_free(lane_rig.config_lock), "the config lock is held while the builder runs"
        # So another row's dispatch on the clone goes through meanwhile.
        lane_rig.shorten_wait()
        lane_rig.assert_launched(lane_rig.run(row="L6"), 2)
        os.kill(claude, 0)
        assert launcher.poll() is None
    finally:
        launcher.kill()
        launcher.wait()
        if claude is not None:
            os.kill(claude, signal.SIGKILL)
    assert lane_rig.lock_is_free(lane_rig.config_lock)
