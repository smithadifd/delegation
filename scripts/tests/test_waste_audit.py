"""scripts/waste-audit.py: one test per signal, the exceptions file, the n/a
and unknown paths, the round-summary dry run and the no-model-call records.

Every git fixture is a throwaway repository under tmp_path, built with the
user's global and system git config switched off. `gh` is a fake on PATH that
answers from a JSON spec, or fails; the audit never reaches GitHub here.
"""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import json
import os
import pydoc
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import test_review_records as grant_rig

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "waste-audit.py"
REVIEW = ROOT / "scripts" / "review"
FIXTURE = ROOT / "scripts" / "tests" / "fixtures" / "waste-audit" / "rounds-2026-10-18--2026-11-01.tsv"
SLUG = "test-owner/test-repo"

_spec = importlib.util.spec_from_file_location("waste_audit", SCRIPT)
wa = importlib.util.module_from_spec(_spec)
sys.modules["waste_audit"] = wa
_spec.loader.exec_module(wa)


GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_AUTHOR_DATE": "2026-10-20T12:00:00Z",
    "GIT_COMMITTER_DATE": "2026-10-20T12:00:00Z",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def g(repo: Path, *args: str, check: bool = True) -> str:
    env = dict(os.environ)
    env.update(GIT_ENV)
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        capture_output=True, text=True, env=env, check=False,
    )
    if check and result.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), result.stderr))
    return result.stdout.strip()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def lines10(changed: dict[int, str] | None = None) -> str:
    rows = ["line %d" % n for n in range(1, 11)]
    for number, text in (changed or {}).items():
        rows[number - 1] = text
    return "\n".join(rows) + "\n"


def commit_all(repo: Path, message: str) -> str:
    g(repo, "add", "-A")
    g(repo, "commit", "-q", "-m", message)
    return g(repo, "rev-parse", "HEAD")


def make_repo(tmp_path: Path, *, main_touches: str = "other", workflow: bool = False,
              merge: bool = True, extra_pr_commit: bool = False, edit_merge: bool = False,
              origin: str | None = None) -> dict:
    """A repository with a PR head P, a main commit M and an update merge U.

    main_touches: `other` (main edits a file the PR never touches),
    `near` (main edits pr.txt line 5, two lines from the PR's line 3: a clean
    merge whose PR patch-id changes), `same` (main edits pr.txt line 3: a
    conflict, resolved by hand into a line that keeps both).
    merge=False stops before the update merge, so the tree merge-tree writes
    is in no object store yet. extra_pr_commit adds an unreviewed PR commit
    after P, so U's first parent is not P. edit_merge amends U with a
    whitespace-only edit of the PR's line: tree(U) differs from merge-tree's
    while the PR patch-id (whitespace-blind) stays equal.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    g(repo, "init", "-q", "-b", "main")
    if origin:
        g(repo, "remote", "add", "origin", "https://github.com/%s.git" % origin)
    write(repo / "pr.txt", lines10())
    write(repo / "main.txt", "main 1\n")
    if workflow:
        write(repo / ".github" / "workflows" / "ci.yml", "on: push\n")
    base = commit_all(repo, "base")
    g(repo, "checkout", "-q", "-b", "pr")
    write(repo / "pr.txt", lines10({3: "pr change"}))
    prev = commit_all(repo, "pr change")
    if extra_pr_commit:
        write(repo / "pr2.txt", "second pr file\n")
        commit_all(repo, "pr second change")
    g(repo, "checkout", "-q", "main")
    if main_touches == "other":
        write(repo / "main.txt", "main 2\n")
    elif main_touches == "near":
        write(repo / "pr.txt", lines10({5: "main change"}))
    else:
        write(repo / "pr.txt", lines10({3: "main change"}))
    merged = commit_all(repo, "main moves")
    g(repo, "checkout", "-q", "pr")
    if not merge:
        return {"repo": repo, "base": base, "prev": prev, "M": merged}
    result = g(repo, "merge", "--no-ff", "-q", "-m", "update", merged, check=False)
    if main_touches == "same":
        write(repo / "pr.txt", lines10({3: "pr change, then main change"}))
        g(repo, "add", "-A")
        g(repo, "commit", "-q", "--no-edit")
    del result
    if edit_merge:
        write(repo / "pr.txt", lines10({3: "pr  change"}))
        g(repo, "add", "-A")
        g(repo, "commit", "-q", "--amend", "--no-edit")
    update = g(repo, "rev-parse", "HEAD")
    g(repo, "commit", "-q", "--allow-empty", "-m", "chore: trigger post-READY CI")
    empty = g(repo, "rev-parse", "HEAD")
    return {"repo": repo, "base": base, "prev": prev, "M": merged, "update": update, "empty": empty}


def receipt(scratch: Path, pr: int, lane: str, number: int, head: str, **extra) -> Path:
    doc = {"lane": lane, "served_model": "m", "pr": pr, "reviewed_head": head, "round": number,
           "verdict": "approved", "open_bugs": 0, "result_path": "x",
           "severity_rubric": 2, "findings": [], "cells": {"block": 0, "harden": 0, "nit": 0},
           "hardened_carried": []}
    doc.update(extra)
    path = scratch / "receipts" / ("pr-%d-%s-r%d" % (pr, lane, number)) / "review-run.json"
    write(path, json.dumps(doc))
    return path


def fake_gh(tmp_path: Path, responses: list | None = None, fail: bool = False) -> dict:
    """A `gh` on PATH answering argv prefixes from a spec; it logs each call."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    spec = tmp_path / "gh-spec.json"
    spec.write_text(json.dumps({"fail": fail, "responses": responses or []}), encoding="utf-8")
    log = tmp_path / "gh-calls.log"
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "spec = json.load(open(os.environ['FAKE_GH_SPEC']))\n"
        "key = ' '.join(sys.argv[1:])\n"
        "open(os.environ['FAKE_GH_LOG'], 'a').write(key + '\\n')\n"
        "if spec['fail']:\n"
        "    sys.stderr.write('fake gh: HTTP 502\\n'); sys.exit(1)\n"
        "for prefix, out in spec['responses']:\n"
        "    if key.startswith(prefix):\n"
        "        sys.stdout.write(out if isinstance(out, str) else json.dumps(out)); sys.exit(0)\n"
        "sys.stderr.write('fake gh: no response for ' + key + '\\n'); sys.exit(1)\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    return {"PATH": "%s%s%s" % (bin_dir, os.pathsep, os.environ.get("PATH", "")),
            "FAKE_GH_SPEC": str(spec), "FAKE_GH_LOG": str(log)}


def run_audit(tmp_path: Path, *args: str, env_extra: dict | None = None, repo: Path | None = None,
              flakes: Path | None = None) -> subprocess.CompletedProcess:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = dict(os.environ)
    env.update(GIT_ENV)
    env["HOME"] = str(home)
    env.pop("MERGE_PR_FALLBACK_LOG", None)
    env.pop("MERGE_PR_REFUSAL_LOG", None)
    env.pop("LEDGER_DB", None)
    # Never the real gh: a test that expects no gh call gets one that fails.
    env.update(env_extra or fake_gh(tmp_path / "no-gh", fail=True))
    argv = [sys.executable, str(SCRIPT), *args,
            "--known-flakes", str(flakes or tmp_path / "absent-known-flakes.tsv"),
            "--exceptions", str(tmp_path / "exceptions.tsv")]
    if "--fallback-log" not in args:
        argv += ["--fallback-log", str(tmp_path / "absent-fallback.jsonl")]
    if "--refusal-log" not in args:
        argv += ["--refusal-log", str(tmp_path / "absent-refusals.jsonl")]
    if repo is not None:
        argv += ["--repo", "%s=%s" % (SLUG, repo)]
    return subprocess.run(argv, capture_output=True, text=True, env=env, timeout=120, check=False)


def summary(result: subprocess.CompletedProcess) -> str:
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()[0]


def flag_lines(result: subprocess.CompletedProcess, signal: str) -> list[str]:
    out, keep = [], False
    for line in result.stdout.splitlines():
        if line.startswith(signal + " "):
            keep = True
            continue
        if keep and not line.startswith("  "):
            break
        if keep and line.startswith("  ") and not line.startswith("    "):
            out.append(line.strip())
    return out


def seat(tmp_path: Path) -> Path:
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    return scratch


# ---------------------------------------------------------------------------
# W-A update-merge round
# ---------------------------------------------------------------------------


def test_wa_flags_a_conflict_free_update_merge_with_the_same_patch(tmp_path):
    r = make_repo(tmp_path)
    scratch = seat(tmp_path)
    receipt(scratch, 7, "sol", 3, r["prev"])
    receipt(scratch, 7, "sol", 4, r["update"])
    gh = fake_gh(tmp_path, [["pr view 7", {"body": "no grant lines"}]])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), repo=r["repo"], env_extra=gh)
    assert summary(result).startswith("waste: W-A 1 (by shape 1), W-B 0,")
    flags = flag_lines(result, "W-A")
    assert flags == ["waste %s#7@%s lane=sol r4: same PR patch, conflict-free update merge" % (SLUG, r["update"])]
    assert "M=%s" % r["M"] in result.stdout
    assert "merge-tree(prev, M)=" in result.stdout and "(clean)" in result.stdout


def test_wa_patch_id_change_is_not_waste_even_when_the_merge_is_clean(tmp_path):
    r = make_repo(tmp_path, main_touches="near")
    scratch = seat(tmp_path)
    receipt(scratch, 7, "sol", 3, r["prev"])
    receipt(scratch, 7, "sol", 4, r["update"])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), repo=r["repo"])
    assert summary(result).startswith("waste: W-A 0 (by shape 1),")
    assert flag_lines(result, "W-A") == [
        "not waste %s#7@%s lane=sol r4: the PR patch-id changed" % (SLUG, r["update"])]
    assert "(clean)" in result.stdout


def test_wa_conflict_resolution_is_a_real_review(tmp_path):
    r = make_repo(tmp_path, main_touches="same")
    scratch = seat(tmp_path)
    receipt(scratch, 7, "sol", 3, r["prev"])
    receipt(scratch, 7, "sol", 4, r["update"])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), repo=r["repo"])
    assert summary(result).startswith("waste: W-A 0 (by shape 1),")
    assert flag_lines(result, "W-A")[0].startswith("not waste")
    assert "(conflict)" in result.stdout


def test_wa_verdict_conflict_or_edited_merge_is_never_waste():
    # A real conflict resolution also changes the patch-id, so the live test
    # above stops at the patch check; this pins the merge-tree branch itself.
    assert wa.wa_verdict("a", "a", "conflict", "none")[:2] == (
        wa.NOT_WASTE, "the update merge resolved a conflict")
    assert wa.wa_verdict("a", "a", "differs", "none")[0] == wa.NOT_WASTE
    assert wa.wa_verdict("a", "a", "unknown", "none")[0] == wa.UNKNOWN


def test_wa_finding_inside_the_pr_negates_and_outside_tags_main_code(tmp_path):
    r = make_repo(tmp_path)
    scratch = seat(tmp_path)
    receipt(scratch, 7, "sol", 3, r["prev"])
    receipt(scratch, 7, "sol", 4, r["update"], findings=[{"file": "main.txt", "line": 1, "cell": "harden"}])
    receipt(scratch, 7, "claude-empirical", 3, r["prev"])
    receipt(scratch, 7, "claude-empirical", 4, r["update"], findings=[{"file": "pr.txt", "line": 3, "cell": "harden"}])
    gh = fake_gh(tmp_path, [["pr view 7", {"body": ""}]])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), repo=r["repo"], env_extra=gh)
    flags = flag_lines(result, "W-A")
    assert "not waste %s#7@%s lane=claude-empirical r4: a finding lies inside the PR's files" % (SLUG, r["update"]) in flags
    assert "waste %s#7@%s lane=sol r4: same PR patch, conflict-free update merge [main-code]" % (SLUG, r["update"]) in flags
    assert summary(result).startswith("waste: W-A 1 (by shape 2),")


def test_wa_verdict_patch_equality_is_the_deciding_input():
    assert wa.wa_verdict("a", "a", "clean", "none")[0] == wa.WASTE
    assert wa.wa_verdict("a", "b", "clean", "none")[0] == wa.NOT_WASTE


def test_wa_shape_needs_the_previous_reviewed_head_as_first_parent(tmp_path):
    # U merges main into a PR commit the previous round never reviewed, so
    # parents(U) == [P2, M], not [prev, M]: a delta round, not W-A.
    r = make_repo(tmp_path, extra_pr_commit=True, workflow=True)
    first_parent = g(r["repo"], "rev-parse", r["update"] + "^1")
    assert first_parent != r["prev"]
    scratch = seat(tmp_path)
    receipt(scratch, 7, "sol", 3, r["prev"])
    receipt(scratch, 7, "sol", 4, r["update"])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), repo=r["repo"])
    assert summary(result).startswith("waste: W-A 0 (by shape 0), W-B 0,")
    assert flag_lines(result, "W-A") == ["(no firings)"]


def test_wa_an_edited_merge_is_not_waste_on_the_live_path(tmp_path):
    # The whitespace-only edit keeps the PR patch-id equal, so only the
    # tree(head) == merge-tree comparison tells this merge from a clean one.
    r = make_repo(tmp_path, edit_merge=True, workflow=True)
    scratch = seat(tmp_path)
    receipt(scratch, 7, "sol", 3, r["prev"])
    receipt(scratch, 7, "sol", 4, r["update"])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), repo=r["repo"])
    patch = re.search(r"patch-id\(M\.\.\.head\)=(\S+) patch-id\(M\.\.\.prev\)=(\S+)", result.stdout)
    assert patch and patch.group(1) == patch.group(2), result.stdout
    assert summary(result).startswith("waste: W-A 0 (by shape 1),")
    assert flag_lines(result, "W-A") == [
        "not waste %s#7@%s lane=sol r4: the merge's tree differs from merge-tree's (edited merge)"
        % (SLUG, r["update"])]
    assert "(differs)" in result.stdout


# ---------------------------------------------------------------------------
# W-B empty-commit round
# ---------------------------------------------------------------------------


def test_wb_flags_a_tree_equal_marker_and_only_it(tmp_path):
    r = make_repo(tmp_path)
    scratch = seat(tmp_path)
    receipt(scratch, 7, "sol", 3, r["prev"])
    receipt(scratch, 7, "sol", 4, r["update"])
    receipt(scratch, 7, "sol", 5, r["empty"])
    gh = fake_gh(tmp_path, [["pr view 7", {"body": ""}]])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), repo=r["repo"], env_extra=gh)
    assert flag_lines(result, "W-B") == [
        "waste %s#7@%s lane=sol r5: tree equals the previous reviewed head's" % (SLUG, r["empty"])]
    assert "W-B 1," in summary(result)
    assert "W-A 1 (by shape 1)" in summary(result)


def test_a_restamp_of_the_same_head_is_no_signal(tmp_path):
    r = make_repo(tmp_path)
    scratch = seat(tmp_path)
    receipt(scratch, 7, "sol", 3, r["prev"])
    receipt(scratch, 7, "sol", 4, r["prev"])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), repo=r["repo"])
    assert summary(result).startswith("waste: W-A 0 (by shape 0), W-B 0,")
    assert "unknown 0" in summary(result)


# ---------------------------------------------------------------------------
# W-L forced update round with no workflow file
# ---------------------------------------------------------------------------


def condition_e(head: str, pr: int = 7) -> dict:
    """merge-pr's fallback-log record of a condition (e) refusal."""
    return {"time": "2026-11-01T08:18:11Z", "pr": "https://github.com/%s/pull/%d" % (SLUG, pr),
            "head": head, "stage": "first", "outcome": "refused", "condition": "e", "approved": None,
            "reason": "unrelated_update_refused: e no workflow run on the head"}


def wl_case(base: Path, *, workflow: bool, log=None) -> tuple[subprocess.CompletedProcess, str]:
    """One update round; `log(update_head)` returns the fallback-log records,
    or `log` is None for no log at all."""
    base.mkdir()
    r = make_repo(base, workflow=workflow)
    scratch = seat(base)
    receipt(scratch, 7, "sol", 3, r["prev"])
    receipt(scratch, 7, "sol", 4, r["update"])
    gh = fake_gh(base, [["pr view 7", {"body": ""}]])
    extra: list[str] = []
    if log is not None:
        path = base / "fallback.jsonl"
        path.write_text("".join(json.dumps(rec) + "\n" for rec in log(r["update"])), encoding="utf-8")
        extra = ["--fallback-log", str(path)]
    result = run_audit(base, "--scope", "seat", "--scratch", str(scratch), *extra, repo=r["repo"], env_extra=gh)
    return result, r["update"]


def test_wl_flags_a_forced_update_round_only_when_the_head_has_no_workflow(tmp_path):
    result, update = wl_case(tmp_path / "forced", workflow=False, log=lambda head: [condition_e(head)])
    assert "W-L 1;" in summary(result), summary(result)
    assert flag_lines(result, "W-L") == [
        "waste %s#7@%s lane=sol r4: forced update round; no .github/workflows/*.yml at the head"
        % (SLUG, update)]
    assert "forced by fallback log 2026-11-01T08:18:11+00:00: unrelated_update_refused: e" in result.stdout
    with_workflow, _ = wl_case(tmp_path / "workflow", workflow=True, log=lambda head: [condition_e(head)])
    assert "W-L 0;" in summary(with_workflow)
    assert flag_lines(with_workflow, "W-L") == ["(no firings)"]


def test_wl_without_forcing_evidence_is_unknown_never_waste(tmp_path):
    # An update round on a no-workflow head with no recorded forcing: the
    # logs are absent, or present with no condition (e) refusal of this head
    # (here a condition (c) refusal of it and a condition (e) one of another).
    absent, update = wl_case(tmp_path / "absent", workflow=False)
    assert "W-L 0 (1 unknown);" in summary(absent)
    assert flag_lines(absent, "W-L") == [
        "unknown %s#7@%s lane=sol r4: no forcing evidence readable (fallback and refusal logs absent)"
        % (SLUG, update)]
    unforced, update = wl_case(
        tmp_path / "unforced", workflow=False,
        log=lambda head: [dict(condition_e(head), condition="c", reason="unrelated_update_refused: c base"),
                          condition_e("0" * 40)])
    assert "W-L 0 (1 unknown);" in summary(unforced)
    assert flag_lines(unforced, "W-L") == [
        "unknown %s#7@%s lane=sol r4: no forcing evidence recorded (no condition (e) refusal of this head)"
        % (SLUG, update)]


# ---------------------------------------------------------------------------
# W-H reads ledger cites and scoped grants, never body text
# ---------------------------------------------------------------------------


def wh_fixture(tmp_path, monkeypatch):
    fixture = grant_rig.Fixture(
        tmp_path / "grants", items=[grant_rig.ITEM],
        links=[(grant_rig.ITEM, f"https://github.com/{SLUG}/pull/7")],
    )
    tree = tmp_path / "audit-toolkit"
    (tree / "scripts").mkdir(parents=True)
    script = tree / "scripts" / "waste-audit.py"
    shutil.copy2(SCRIPT, script)
    grant_rig.install_grant_client(tree, fixture)
    monkeypatch.setitem(globals(), "SCRIPT", script)
    return fixture


def wh_rounds(tmp_path):
    r = make_repo(tmp_path, workflow=True)
    scratch = seat(tmp_path)
    receipt(scratch, 7, "sol", 3, r["prev"])
    receipt(scratch, 7, "sol", 4, r["update"])
    receipt(scratch, 7, "sol", 5, r["empty"])
    return r, scratch


def test_wh_fires_from_cites_and_keys_each_round_by_its_head(tmp_path, monkeypatch):
    fixture = wh_fixture(tmp_path, monkeypatch)
    r, scratch = wh_rounds(tmp_path)
    grant_rig.pick_grant(fixture, "grant:review-round-past-cap")
    for number in (4, 5):
        answer = grant_rig.grant_request(
            fixture, "cite", item=grant_rig.ITEM, url=f"https://github.com/{SLUG}/pull/7",
            round=number, scope="mechanical round",
        )
        assert "ok" in answer, answer
    gh = fake_gh(tmp_path, fail=True)
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch),
                       "--ledger-db", fixture.db, repo=r["repo"], env_extra=gh)
    assert flag_lines(result, "W-H") == [
        f"waste {SLUG}#7@{r['update']} r4: ledger grant for a W-A round",
        f"waste {SLUG}#7@{r['empty']} r5: ledger grant for a W-B round",
    ]
    assert "review.grant-cite event=" in result.stdout
    log = Path(gh["FAKE_GH_LOG"])
    assert not log.exists() or "--json body" not in log.read_text()


def test_wh_uses_a_real_picker_scoped_grant_not_a_body_line(tmp_path, monkeypatch):
    fixture = wh_fixture(tmp_path, monkeypatch)
    r, scratch = wh_rounds(tmp_path)
    grant_rig.pick_grant(fixture, f"grant:review-round:{SLUG}#7:r4")
    gh = fake_gh(tmp_path, [["pr view", {
        "body": "Review round grant: r99 — owner 2026-11-24; scope: ignored",
    }]])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch),
                       "--ledger-db", fixture.db, repo=r["repo"], env_extra=gh)
    assert flag_lines(result, "W-H") == [
        f"waste {SLUG}#7@{r['update']} r4: ledger grant for a W-A round",
        f"unknown {SLUG}#7@{r['empty']} r5: not audited (no ledger grant evidence; pre-cut-over history)",
    ]
    grant_rig.pick_grant(fixture, f"grant:review-round:{SLUG}#7:r4", "withdrawn")
    later = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch),
                      "--ledger-db", fixture.db, repo=r["repo"], env_extra=gh)
    assert all(line.startswith("unknown ") for line in flag_lines(later, "W-H"))


@pytest.mark.parametrize("source", ["argument", "environment"])
def test_wh_a_ledger_path_under_home_expands_the_tilde(tmp_path, monkeypatch, source):
    fixture = wh_fixture(tmp_path, monkeypatch)
    r, scratch = wh_rounds(tmp_path)
    grant_rig.pick_grant(fixture, f"grant:review-round:{SLUG}#7:r5")
    home = tmp_path / "home"
    home.mkdir()
    relative = Path("grants") / "ledger.db"
    shutil.copytree(Path(fixture.db).parent, home / "grants")
    database = f"~/{relative}"
    args = ["--ledger-db", database] if source == "argument" else []
    env = fake_gh(tmp_path, fail=True)
    if source == "environment":
        env["LEDGER_DB"] = database
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch),
                       *args, repo=r["repo"], env_extra=env)
    assert result.returncode == 0, result.stderr
    assert flag_lines(result, "W-H") == [
        f"waste {SLUG}#7@{r['update']} r4: ledger grant for a W-A round",
        f"waste {SLUG}#7@{r['empty']} r5: ledger grant for a W-B round",
    ]


@pytest.mark.parametrize("database", ["unset", "missing", "unreadable", "empty"])
def test_wh_without_readable_ledger_evidence_is_unknown_never_body_waste(tmp_path, monkeypatch, database):
    fixture = wh_fixture(tmp_path, monkeypatch)
    r, scratch = wh_rounds(tmp_path)
    path = tmp_path / "missing.db"
    if database == "unreadable":
        path.write_text("not a database")
    if database == "empty":
        path = Path(fixture.db)
    args = [] if database == "unset" else ["--ledger-db", str(path)]
    gh = fake_gh(tmp_path, [["pr view", {
        "body": "Review round grant: r99 — owner 2026-11-24; scope: ignored",
    }]])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch),
                       *args, repo=r["repo"], env_extra=gh)
    flags = flag_lines(result, "W-H")
    assert len(flags) == 2 and all(line.startswith("unknown ") for line in flags), result.stdout
    log = Path(gh["FAKE_GH_LOG"])
    assert not log.exists() or "--json body" not in log.read_text()


# ---------------------------------------------------------------------------
# W-C1 and W-C2 merge-pr retries
# ---------------------------------------------------------------------------


def refusal(minute: int, reason: str, head: str = "a" * 40, second: int = 0, **inputs) -> dict:
    record = {"time": "2026-11-01T18:%02d:%02dZ" % (minute, second), "repo": SLUG, "pr": 9,
              "head": head, "reason": reason, "stage": "first", "outcome": "refused"}
    record.update(inputs)
    return record


def refusal_seat(tmp_path: Path, records: list[dict]) -> tuple[Path, Path]:
    scratch = seat(tmp_path)
    receipt(scratch, 9, "sol", 1, "a" * 40, repository=SLUG)
    log = tmp_path / "refusals.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return scratch, log


def test_wc1_flags_an_identical_retry_inside_fifteen_minutes(tmp_path):
    reason = "receipt_stale_head: r1 names another head"
    scratch, log = refusal_seat(tmp_path, [
        refusal(0, reason, body_sha256="b1", index_sha256="i1"),
        refusal(10, reason, body_sha256="b1", index_sha256="i1"),
    ])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    assert flag_lines(result, "W-C1") == ["waste %s#9@%s: identical reason and inputs" % (SLUG, "a" * 40)]
    assert "W-C1 1," in summary(result)


def test_wc1_window_is_fifteen_minutes(tmp_path):
    reason = "receipt_stale_head: r1 names another head"
    scratch, log = refusal_seat(tmp_path, [
        refusal(0, reason, body_sha256="b1", index_sha256="i1"),
        refusal(16, reason, body_sha256="b1", index_sha256="i1"),
    ])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    assert flag_lines(result, "W-C1") == ["(no firings)"]
    assert "W-C1 0," in summary(result)
    assert wa.within_window(wa._parse_time("2026-11-01T18:00:00Z"), wa._parse_time("2026-11-01T18:15:00Z"))


def test_wc1_a_changed_input_is_not_waste_and_a_missing_one_is_unknown(tmp_path):
    reason = "base_not_in_head: main moved"
    scratch, log = refusal_seat(tmp_path, [
        refusal(0, reason, base_oid="c" * 40),
        refusal(5, reason, base_oid="d" * 40),
        refusal(8, reason),
    ])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    flags = flag_lines(result, "W-C1")
    assert flags[0] == "not waste %s#9@%s: base_oid changed between the runs" % (SLUG, "a" * 40)
    assert flags[1] == "unknown %s#9@%s: input absent: base_oid" % (SLUG, "a" * 40)
    assert "W-C1 0 (1 unknown)," in summary(result) and "unknown 1;" in summary(result)


def test_wc1_three_identical_refusals_are_two_wasted_retries(tmp_path):
    reason = "receipt_stale_head: r1 names another head"
    scratch, log = refusal_seat(tmp_path, [
        refusal(minute, reason, body_sha256="b1", index_sha256="i1") for minute in (0, 5, 10)])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    assert flag_lines(result, "W-C1") == ["waste %s#9@%s: identical reason and inputs" % (SLUG, "a" * 40)] * 2
    assert "W-C1 2," in summary(result)


def test_wc1_a_refusal_between_two_identical_retries_hides_nothing(tmp_path):
    # An unrelated refusal of the same head sits between the two retries, so
    # the retries are not adjacent; each refusal is compared with every
    # earlier one still inside the window.
    reason = "receipt_stale_head: r1 names another head"
    scratch, log = refusal_seat(tmp_path, [
        refusal(0, reason, body_sha256="b1", index_sha256="i1"),
        refusal(3, "base_not_in_head: main moved", base_oid="c" * 40),
        refusal(6, reason, body_sha256="b1", index_sha256="i1"),
    ])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    assert flag_lines(result, "W-C1") == ["waste %s#9@%s: identical reason and inputs" % (SLUG, "a" * 40)]
    assert "2026-11-01T18:00:00+00:00 -> 2026-11-01T18:06:00+00:00" in result.stdout
    assert "W-C1 1," in summary(result)


def test_one_refusal_written_to_both_logs_is_not_a_retry(tmp_path):
    reason = "receipt_stale_head: r1 names another head"
    scratch, log = refusal_seat(tmp_path, [refusal(0, reason, body_sha256="b1", index_sha256="i1")])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch),
                       "--refusal-log", str(log), "--fallback-log", str(log))
    assert flag_lines(result, "W-C1") == ["(no firings)"]


def test_wc1_a_retry_repeating_an_older_refusal_is_waste_past_a_changed_one(tmp_path):
    # Minutes 0, 3 and 6, one reason; minute 3 changed body_sha256. Minute 6
    # repeats minute 0 byte for byte, so it is waste even though the nearer
    # minute-3 refusal differs from it.
    reason = "receipt_stale_head: r1 names another head"
    scratch, log = refusal_seat(tmp_path, [
        refusal(0, reason, body_sha256="b1", index_sha256="i1"),
        refusal(3, reason, body_sha256="b2", index_sha256="i1"),
        refusal(6, reason, body_sha256="b1", index_sha256="i1"),
    ])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    assert flag_lines(result, "W-C1") == [
        "not waste %s#9@%s: body_sha256 changed between the runs" % (SLUG, "a" * 40),
        "waste %s#9@%s: identical reason and inputs" % (SLUG, "a" * 40)]
    assert "2026-11-01T18:00:00+00:00 -> 2026-11-01T18:06:00+00:00" in result.stdout
    assert "W-C1 1," in summary(result)


def test_two_refusals_in_one_second_of_one_log_are_two_events(tmp_path):
    # Two merge-pr processes refuse the same head within one second with
    # different inputs: both records stay, and W-C1 classifies the second.
    reason = "receipt_stale_head: r1 names another head"
    first = refusal(0, reason, body_sha256="b1", index_sha256="i1")
    scratch, log = refusal_seat(tmp_path, [first, refusal(0, reason, body_sha256="b2", index_sha256="i1")])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    assert flag_lines(result, "W-C1") == [
        "not waste %s#9@%s: body_sha256 changed between the runs" % (SLUG, "a" * 40)]
    assert "W-C1 0," in summary(result)
    # An exact copy of the first record in the other log is the same event:
    # it collapses, so it adds no waste firing.
    other = tmp_path / "fallback.jsonl"
    other.write_text(json.dumps(first) + "\n", encoding="utf-8")
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch),
                       "--refusal-log", str(log), "--fallback-log", str(other))
    assert flag_lines(result, "W-C1") == [
        "not waste %s#9@%s: body_sha256 changed between the runs" % (SLUG, "a" * 40)]
    assert "W-C1 0," in summary(result)


def test_a_shared_event_id_proves_one_event_across_logs():
    when = wa._parse_time("2026-11-01T18:00:00Z")
    one = wa.Refusal(when, SLUG, 9, "a" * 40, "r", {"event_id": "e1", "stage": "first"}, "refusal log")
    copy = wa.Refusal(when, SLUG, 9, "a" * 40, "r", {"event_id": "e1", "outcome": "refused"}, "fallback log")
    twin = wa.Refusal(when, SLUG, 9, "a" * 40, "r", {"event_id": "e1", "stage": "first"}, "refusal log")
    assert wa.unique_refusals([one, copy]) == [one]
    assert wa.unique_refusals([one, twin, copy]) == [one, twin]


def test_wc2_flags_one_missing_hardening_line_per_run(tmp_path):
    first = "harden_without_hardening_line: /s/receipts/pr-9-sol-r1/review-run.json cli.py:150 — x"
    second = "harden_without_hardening_line: /s/receipts/pr-9-sol-r1/review-run.json cli.py:162 — y"
    records = [refusal(0, first), refusal(0, second, second=13)]
    for record in records:  # the fallback log's shape: a PR URL, no repo field
        record.pop("repo")
        record["pr"] = "https://github.com/%s/pull/9" % SLUG
    scratch, log = refusal_seat(tmp_path, records)
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--fallback-log", str(log))
    assert flag_lines(result, "W-C2") == ["waste %s#9@%s: one missing Hardening line per run" % (SLUG, "a" * 40)]
    assert "cli.py:150 then cli.py:162" in result.stdout
    assert "W-C2 1," in summary(result)


def test_wc2_two_refusals_naming_the_same_site_are_not_one_finding_per_run(tmp_path):
    # Two Hardening refusals whose reasons differ only in their text, not in
    # their <path>:<line>: neither W-C2 (same site) nor W-C1 (other reason).
    first = "harden_without_hardening_line: /s/receipts/pr-9-sol-r1/review-run.json cli.py:150 — x"
    second = "harden_without_hardening_line: /s/receipts/pr-9-sol-r1/review-run.json cli.py:150 — y"
    scratch, log = refusal_seat(tmp_path, [refusal(0, first), refusal(1, second)])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    assert flag_lines(result, "W-C2") == ["(no firings)"]
    assert flag_lines(result, "W-C1") == ["(no firings)"]
    assert "W-C2 0," in summary(result)


def test_refusals_of_other_prs_stay_out_of_a_seat_audit(tmp_path):
    reason = "receipt_stale_head: x"
    records = [refusal(0, reason, body_sha256="b", index_sha256="i"),
               refusal(1, reason, body_sha256="b", index_sha256="i")]
    for record in records:
        record["pr"] = 10
    scratch, log = refusal_seat(tmp_path, records)
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    assert "W-C1 0," in summary(result)


def test_the_seat_never_matches_a_refusal_by_bare_pr_number(tmp_path):
    # The seat's receipt for #9 names no repository and its head is in no
    # clone; two identical refusals of someone-else/other-repo#9 might be the
    # seat's or not, so they are unknown (repository unresolved), never W-C1.
    reason = "receipt_stale_head: x"
    records = [dict(refusal(0, reason, body_sha256="b", index_sha256="i"), repo="someone-else/other-repo"),
               dict(refusal(1, reason, body_sha256="b", index_sha256="i"), repo="someone-else/other-repo")]
    scratch = seat(tmp_path)
    receipt(scratch, 9, "sol", 1, "a" * 40)
    log = tmp_path / "refusals.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    assert "W-C1 0 (1 unknown)," in summary(result), summary(result)
    assert flag_lines(result, "W-C1") == [
        "unknown someone-else/other-repo#9@%s: repository unresolved (would be waste: identical reason and inputs)"
        % ("a" * 40)]
    # The runner's attribution names the seat's repository: the other
    # repository's refusals leave the audit, and its own still count.
    write(scratch / "pr-9-sol-r1.attribution.json",
          json.dumps({"lane": "sol", "round": 1, "target": "https://github.com/%s/pull/9" % SLUG}))
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    assert flag_lines(result, "W-C1") == ["(no firings)"]
    assert "W-C1 0," in summary(result) and "unknown 0;" in summary(result)
    log.write_text("".join(json.dumps(dict(r, repo=SLUG)) + "\n" for r in records), encoding="utf-8")
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    assert flag_lines(result, "W-C1") == ["waste %s#9@%s: identical reason and inputs" % (SLUG, "a" * 40)]


def test_an_attribution_naming_another_pr_never_names_the_receipts_repository(tmp_path):
    # The attribution beside the seat's #9 receipt names someone-else's #10:
    # it is not this receipt's, so the receipt's repository stays unresolved
    # and someone-else's #9 refusals stay unknown, never the seat's waste.
    other = "someone-else/other-repo"
    reason = "receipt_stale_head: x"
    records = [dict(refusal(minute, reason, body_sha256="b", index_sha256="i"), repo=other) for minute in (0, 1)]
    scratch = seat(tmp_path)
    path = receipt(scratch, 9, "sol", 1, "a" * 40)
    write(scratch / "pr-9-sol-r1.attribution.json",
          json.dumps({"lane": "sol", "round": 1, "target": "https://github.com/%s/pull/10" % other}))
    assert wa.attribution_slug(path, 9) is None
    assert wa.attribution_slug(path, 10) == other
    log = tmp_path / "refusals.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), "--refusal-log", str(log))
    assert "W-C1 0 (1 unknown)," in summary(result), summary(result)
    assert flag_lines(result, "W-C1") == [
        "unknown %s#9@%s: repository unresolved (would be waste: identical reason and inputs)"
        % (other, "a" * 40)]


# ---------------------------------------------------------------------------
# W-E1 registered flakes
# ---------------------------------------------------------------------------


def flake_seat(tmp_path: Path, failing: list[str], conclusion: str = "success") -> tuple[Path, dict, Path]:
    scratch = seat(tmp_path)
    receipt(scratch, 11, "sol", 1, "e" * 40, repository=SLUG)
    flakes = flake_register(tmp_path)
    log = "".join("2026-11-01T00:00:00Z FAILED %s - AssertionError\n" % node for node in failing)
    gh = fake_gh(tmp_path, [
        ["api repos/%s/actions/runs?head_sha=%s" % (SLUG, "e" * 40),
         {"workflow_runs": [{"id": 55, "run_attempt": 2, "conclusion": conclusion},
                            {"id": 56, "run_attempt": 1, "conclusion": "success"}]}],
        ["api repos/%s/actions/runs/55/attempts/1/jobs" % SLUG,
         {"jobs": [{"id": 901, "conclusion": "failure"}, {"id": 902, "conclusion": "success"}]}],
        ["api repos/%s/actions/jobs/901/logs" % SLUG, log],
    ])
    return scratch, gh, flakes


def flake_register(tmp_path: Path) -> Path:
    flakes = tmp_path / "known-flakes.tsv"
    flakes.write_text("node id\tticket\tdate\n"
                      "launchd-kit/test_lib.py::test_dst\tFLK-1\t2026-11-01\n"
                      "scripts/tests/test_x.py::test_noticket\t\t2026-11-01\n", encoding="utf-8")
    return flakes


FLAKE_LOG = "2026-11-01T00:00:00Z FAILED launchd-kit/test_lib.py::test_dst - AssertionError\n"


def test_we1_flags_a_rerun_whose_failures_are_all_registered(tmp_path):
    scratch, gh, flakes = flake_seat(tmp_path, ["launchd-kit/test_lib.py::test_dst"])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), env_extra=gh, flakes=flakes)
    assert flag_lines(result, "W-E1") == [
        "waste %s#11@%s: rerun of registered flake(s) FLK-1" % (SLUG, "e" * 40)]
    assert "known flakes: %s (1 entries, 1 invalid)" % flakes in result.stdout


def test_we1_an_unregistered_failure_is_unknown_never_waste(tmp_path):
    scratch, gh, flakes = flake_seat(
        tmp_path, ["launchd-kit/test_lib.py::test_dst", "scripts/tests/test_y.py::test_new"])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), env_extra=gh, flakes=flakes)
    assert flag_lines(result, "W-E1") == [
        "unknown %s#11@%s: unregistered flake? scripts/tests/test_y.py::test_new" % (SLUG, "e" * 40)]
    assert "W-E1 0 (1 unknown)," in summary(result) and "unknown 1;" in summary(result)


def test_we1_reads_every_reviewed_head_not_only_the_last(tmp_path):
    # Round 1 reviewed E, round 2 reviewed F; each head had a registered-flake
    # rerun, and both count.
    scratch = seat(tmp_path)
    receipt(scratch, 11, "sol", 1, "e" * 40, repository=SLUG)
    receipt(scratch, 11, "sol", 2, "f" * 40, repository=SLUG)
    flakes = flake_register(tmp_path)
    responses = []
    for head, run_id, job in (("e" * 40, 55, 901), ("f" * 40, 65, 911)):
        responses += [
            ["api repos/%s/actions/runs?head_sha=%s" % (SLUG, head),
             {"workflow_runs": [{"id": run_id, "run_attempt": 2, "conclusion": "success"}]}],
            ["api repos/%s/actions/runs/%d/attempts/1/jobs" % (SLUG, run_id),
             {"jobs": [{"id": job, "conclusion": "failure"}]}],
            ["api repos/%s/actions/jobs/%d/logs" % (SLUG, job), FLAKE_LOG],
        ]
    gh = fake_gh(tmp_path, responses)
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), env_extra=gh, flakes=flakes)
    assert flag_lines(result, "W-E1") == [
        "waste %s#11@%s: rerun of registered flake(s) FLK-1" % (SLUG, "e" * 40),
        "waste %s#11@%s: rerun of registered flake(s) FLK-1" % (SLUG, "f" * 40)]
    assert "W-E1 2," in summary(result)


def test_we1_counts_every_rerun_attempt_of_every_run(tmp_path):
    # One head: run 55 ran three times (two reruns after registered-flake
    # failures) and run 57 twice (one rerun). Three reruns, three firings.
    scratch = seat(tmp_path)
    receipt(scratch, 11, "sol", 1, "e" * 40, repository=SLUG)
    flakes = flake_register(tmp_path)
    gh = fake_gh(tmp_path, [
        ["api repos/%s/actions/runs?head_sha=%s" % (SLUG, "e" * 40),
         {"workflow_runs": [{"id": 55, "run_attempt": 3, "conclusion": "success"},
                            {"id": 57, "run_attempt": 2, "conclusion": "success"}]}],
        ["api repos/%s/actions/runs/55/attempts/1/jobs" % SLUG, {"jobs": [{"id": 901, "conclusion": "failure"}]}],
        ["api repos/%s/actions/runs/55/attempts/2/jobs" % SLUG, {"jobs": [{"id": 902, "conclusion": "failure"}]}],
        ["api repos/%s/actions/runs/57/attempts/1/jobs" % SLUG, {"jobs": [{"id": 903, "conclusion": "failure"}]}],
        ["api repos/%s/actions/jobs/901/logs" % SLUG, FLAKE_LOG],
        ["api repos/%s/actions/jobs/902/logs" % SLUG, FLAKE_LOG],
        ["api repos/%s/actions/jobs/903/logs" % SLUG, FLAKE_LOG],
    ])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), env_extra=gh, flakes=flakes)
    assert flag_lines(result, "W-E1") == [
        "waste %s#11@%s: rerun of registered flake(s) FLK-1" % (SLUG, "e" * 40)] * 3
    assert "W-E1 3," in summary(result)
    for at in ("run=55 attempt=2 of 3", "run=55 attempt=3 of 3", "run=57 attempt=2 of 2"):
        assert at in result.stdout


def test_we1_a_middle_attempt_reads_its_own_jobs_for_pass_or_fail(tmp_path):
    # Attempt 1 of each run failed an unregistered test. Run 55's middle
    # attempt failed again (not waste: the rerun did not pass); run 57's middle
    # attempt passed (unknown: an unregistered flake?). Neither final attempt
    # decides a middle one.
    scratch = seat(tmp_path)
    receipt(scratch, 11, "sol", 1, "e" * 40, repository=SLUG)
    flakes = flake_register(tmp_path)
    new_test = "2026-11-01T00:00:00Z FAILED scripts/tests/test_y.py::test_new - AssertionError\n"
    gh = fake_gh(tmp_path, [
        ["api repos/%s/actions/runs?head_sha=%s" % (SLUG, "e" * 40),
         {"workflow_runs": [{"id": 55, "run_attempt": 3, "conclusion": "success"},
                            {"id": 57, "run_attempt": 3, "conclusion": "success"}]}],
        ["api repos/%s/actions/runs/55/attempts/1/jobs" % SLUG, {"jobs": [{"id": 901, "conclusion": "failure"}]}],
        ["api repos/%s/actions/runs/55/attempts/2/jobs" % SLUG, {"jobs": [{"id": 902, "conclusion": "failure"}]}],
        ["api repos/%s/actions/runs/57/attempts/1/jobs" % SLUG, {"jobs": [{"id": 903, "conclusion": "failure"}]}],
        ["api repos/%s/actions/runs/57/attempts/2/jobs" % SLUG, {"jobs": [{"id": 904, "conclusion": "success"}]}],
        ["api repos/%s/actions/jobs/901/logs" % SLUG, new_test],
        ["api repos/%s/actions/jobs/902/logs" % SLUG, FLAKE_LOG],
        ["api repos/%s/actions/jobs/903/logs" % SLUG, new_test],
    ])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), env_extra=gh, flakes=flakes)
    key = "%s#11@%s" % (SLUG, "e" * 40)
    assert flag_lines(result, "W-E1") == [
        "not waste %s: rerun did not pass" % key,
        "waste %s: rerun of registered flake(s) FLK-1" % key,
        "unknown %s: unregistered flake? scripts/tests/test_y.py::test_new" % key,
        "unknown %s: no failing test ids in attempt 2" % key]
    assert "W-E1 1 (2 unknown)," in summary(result), summary(result)


# ---------------------------------------------------------------------------
# W-F refused removals of clean, merged or pushed trees
# ---------------------------------------------------------------------------


def worktree_fixture(tmp_path: Path) -> dict:
    repo = tmp_path / "clone"
    repo.mkdir()
    g(repo, "init", "-q", "-b", "main")
    write(repo / "a.txt", "a\n")
    commit_all(repo, "base")
    g(repo, "remote", "add", "origin", "https://github.com/%s.git" % SLUG)
    trees = {}
    for name in ("pushed", "dirty", "merged", "design"):
        branch = "design-x/local" if name == "design" else "row/%s" % name
        path = tmp_path / ("wt-" + name)
        g(repo, "worktree", "add", "-q", "-b", branch, str(path))
        write(path / ("%s.txt" % name), name + "\n")
        head = commit_all(path, name)
        trees[name] = (path, head)
    for name in ("pushed", "dirty", "design"):
        g(repo, "update-ref", "refs/remotes/origin/row/%s" % name, trees[name][1])
    write(trees["dirty"][0] / "untracked.txt", "x\n")
    return trees


def refused_list(scratch: Path, trees: dict, names: list[str]) -> None:
    lines = ["git -C /clone worktree remove %s   # guard refused unsafe_worktree_remove" % trees[n][0]
             for n in names]
    write(scratch / "refused-worktrees.txt", "\n".join(lines) + "\n")


def test_wf_flags_a_clean_tree_whose_head_is_on_a_remote(tmp_path):
    trees = worktree_fixture(tmp_path)
    scratch = seat(tmp_path)
    refused_list(scratch, trees, ["pushed"])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch))
    path, head = trees["pushed"]
    assert flag_lines(result, "W-F") == [
        "waste %s#?@%s %s: clean tree; HEAD is on a remote branch" % (SLUG, head, path)]
    assert "status --porcelain: (empty)" in result.stdout


def test_wf_a_dirty_tree_is_not_waste(tmp_path):
    trees = worktree_fixture(tmp_path)
    scratch = seat(tmp_path)
    refused_list(scratch, trees, ["dirty"])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch))
    path, head = trees["dirty"]
    assert flag_lines(result, "W-F") == ["not waste %s#?@%s %s: tree is dirty" % (SLUG, head, path)]
    assert "?? untracked.txt" in result.stdout
    assert "W-F 0," in summary(result)


def test_wf_design_local_branch_is_owner_policy(tmp_path):
    trees = worktree_fixture(tmp_path)
    scratch = seat(tmp_path)
    refused_list(scratch, trees, ["design"])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch))
    assert flag_lines(result, "W-F")[0].endswith(": local-only commits, owner policy")


def test_wf_a_merged_pr_head_counts_and_a_gh_failure_is_unknown(tmp_path):
    trees = worktree_fixture(tmp_path)
    scratch = seat(tmp_path)
    refused_list(scratch, trees, ["merged"])
    path, head = trees["merged"]
    gh = fake_gh(tmp_path, [["pr list --repo %s --state merged --search %s" % (SLUG, head),
                             [{"number": 70, "headRefOid": head}]]])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), env_extra=gh)
    assert flag_lines(result, "W-F") == [
        "waste %s#?@%s %s: clean tree; HEAD is a merged PR's head" % (SLUG, head, path)]
    failing = fake_gh(tmp_path, fail=True)
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), env_extra=failing)
    assert flag_lines(result, "W-F")[0].startswith("unknown")
    assert "unknown 1;" in summary(result)


def test_wf_a_merged_pr_that_heads_another_commit_is_not_this_trees(tmp_path):
    # The sha search returns a merged PR whose head is another commit: HEAD
    # heads no merged PR and is on no remote branch, so the refusal stands.
    trees = worktree_fixture(tmp_path)
    scratch = seat(tmp_path)
    refused_list(scratch, trees, ["merged"])
    path, head = trees["merged"]
    gh = fake_gh(tmp_path, [["pr list --repo %s --state merged --search %s" % (SLUG, head),
                             [{"number": 71, "headRefOid": "0" * 40}]]])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), env_extra=gh)
    assert flag_lines(result, "W-F") == [
        "not waste %s#?@%s %s: HEAD is on no remote and heads no merged PR" % (SLUG, head, path)]
    assert "W-F 0," in summary(result)


# ---------------------------------------------------------------------------
# Exceptions, n/a, the dry run and the records test
# ---------------------------------------------------------------------------


def test_help_names_the_home_relative_exceptions_default(tmp_path):
    result = run_audit(tmp_path, "--help")
    assert result.returncode == 0, result.stderr
    unwrapped = re.sub(r"(?<=-)\n\s*", "", result.stdout)
    assert (
        "exceptions TSV (default: .claude/logs/waste-audit/exceptions.tsv "
        "under the reader's home directory)"
    ) in " ".join(unwrapped.split())


def test_module_documentation_names_the_home_relative_exceptions_default(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    rendered = pydoc.render_doc(wa, renderer=pydoc.plaintext)
    assert (
        "exceptions file (default `.claude/logs/waste-audit/exceptions.tsv` "
        "under the reader's home directory)"
    ) in " ".join(rendered.split())


def test_a_refuted_flag_moves_to_exceptions_applied_ever_after(tmp_path):
    trees = worktree_fixture(tmp_path)
    scratch = seat(tmp_path)
    refused_list(scratch, trees, ["pushed"])
    path, head = trees["pushed"]
    key = "%s#?@%s %s" % (SLUG, head, path)
    first = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch))
    assert "W-F 1," in summary(first)
    added = run_audit(tmp_path, "--refute", "W-F", key, "branch kept for a rebase", "--who", "owner")
    assert added.returncode == 0, added.stderr
    rows = (tmp_path / "exceptions.tsv").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 1 and rows[0].split("\t")[:3] == ["W-F", key, "branch kept for a rebase"]
    assert rows[0].split("\t")[4] == "owner"
    for _ in range(2):
        later = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch))
        assert "W-F 0," in summary(later) and "exceptions applied 1" in summary(later)
        tail = later.stdout.split("exceptions applied:\n", 1)[1]
        assert tail.startswith("  W-F %s: branch kept for a rebase (" % key)


def test_refute_refuses_a_tab_in_a_field(tmp_path):
    result = run_audit(tmp_path, "--refute", "W-F", "k\tx", "r", "--who", "owner")
    assert result.returncode == 2
    assert not (tmp_path / "exceptions.tsv").exists()


def test_absent_inputs_print_na_never_zero(tmp_path):
    scratch = seat(tmp_path)
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch))
    assert summary(result) == (
        "waste: W-A n/a (log absent), W-B n/a (log absent), W-C1 n/a (log absent), "
        "W-C2 n/a (log absent), W-E1 n/a (log absent), W-F n/a (log absent), "
        "W-H n/a (log absent), W-L n/a (log absent); unknown 0; exceptions applied 0")


def test_a_head_no_clone_holds_is_unknown(tmp_path):
    # No repository field, no attribution, a head in no clone: every round
    # signal is unknown (repository unresolved), W-H too, never 0.
    scratch = seat(tmp_path)
    receipt(scratch, 7, "sol", 1, "1" * 40)
    receipt(scratch, 7, "sol", 2, "2" * 40)
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch))
    line = summary(result)
    assert line.startswith("waste: W-A 0 (by shape 0; 1 unknown), W-B 0 (1 unknown),")
    assert "W-H 0 (1 unknown), W-L 0 (1 unknown); unknown 4;" in line
    assert flag_lines(result, "W-B") == [
        "unknown ?#7@%s lane=sol r2: repository unresolved: head not in any local clone" % ("2" * 40)]


def test_a_chain_whose_receipts_name_two_repositories_is_unresolved(tmp_path):
    # r1 says a/one, r2 says b/two for the same PR and lane: the round is
    # keyed to no repository and names both, so a --refute keyed to either
    # repository never matches it.
    scratch = seat(tmp_path)
    receipt(scratch, 7, "sol", 1, "1" * 40, repository="a/one")
    receipt(scratch, 7, "sol", 2, "2" * 40, repository="b/two")
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch))
    line = summary(result)
    assert line.startswith("waste: W-A 0 (by shape 0; 1 unknown), W-B 0 (1 unknown),"), line
    for signal in ("W-A", "W-B", "W-L"):
        assert flag_lines(result, signal) == [
            "unknown ?#7@%s lane=sol r2: repository unresolved (receipts name a/one, b/two)" % ("2" * 40)]


def test_a_repository_with_no_checkout_is_unknown_never_zero_until_its_clone_is_named(tmp_path):
    # The runner's attribution names other-owner/other-repo; the audit holds
    # no checkout of it, so W-A, W-B and W-L are unknown (no checkout).
    other = "other-owner/other-repo"
    r = make_repo(tmp_path, origin=other)
    scratch = seat(tmp_path)
    receipt(scratch, 7, "sol", 3, r["prev"])
    receipt(scratch, 7, "sol", 4, r["update"])
    receipt(scratch, 7, "sol", 5, r["empty"])
    for number in (3, 4, 5):
        write(scratch / ("pr-7-sol-r%d.attribution.json" % number),
              json.dumps({"lane": "sol", "round": number, "target": "https://github.com/%s/pull/7" % other}))
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch))
    line = summary(result)
    assert line.startswith("waste: W-A 0 (by shape 0; 2 unknown), W-B 0 (2 unknown),"), line
    assert "W-L 0 (2 unknown);" in line
    assert flag_lines(result, "W-B") == [
        "unknown %s#7@%s lane=sol r4: no checkout for %s" % (other, r["update"], other),
        "unknown %s#7@%s lane=sol r5: no checkout for %s" % (other, r["empty"], other)]
    # The lane launcher's lane-roots.tsv beside the store names the clone
    # (its lane worktree is gone): the rounds resolve and count.
    write(scratch / "lane-roots.tsv", "path\trepo\tbranch\tcreated_at\n%s\t%s\trow/x\t2026-11-01T00:00:00Z\n"
          % (tmp_path / "gone-worktree", r["repo"]))
    gh = fake_gh(tmp_path, [["pr view 7 --repo %s --json body" % other, {"body": ""}]])
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch), env_extra=gh)
    assert summary(result).startswith("waste: W-A 1 (by shape 1), W-B 1,"), summary(result)
    assert flag_lines(result, "W-B") == [
        "waste %s#7@%s lane=sol r5: tree equals the previous reviewed head's" % (other, r["empty"])]


def test_merge_tree_never_writes_into_the_audited_clone(tmp_path):
    # No update merge exists yet, so the tree merge-tree writes is in no
    # object store: a merge-tree run against the clone's own objects would
    # add it there.
    r = make_repo(tmp_path, merge=False)
    objects = r["repo"] / ".git" / "objects"
    before = sorted(str(p.relative_to(objects)) for p in objects.rglob("*") if p.is_file())
    result, tree = wa.merge_tree(str(r["repo"]), r["prev"], r["M"])
    assert result == "clean"
    missing = subprocess.run(["git", "-C", str(r["repo"]), "cat-file", "-e", tree],
                             capture_output=True, check=False)
    assert missing.returncode != 0, "the merged tree must not be in the clone"
    after = sorted(str(p.relative_to(objects)) for p in objects.rglob("*") if p.is_file())
    assert before == after


# The round summary derived from the receipt stores written 2026-10-18..11-01
# (see the fixture header): hand-typed from the derivation, not recomputed.
FIXTURE_UPDATE_BY_SHAPE = 225
FIXTURE_EMPTY_COMMIT = 12
FIXTURE_CONFLICT_FREE = 194
FIXTURE_CONFLICTS = 31
FIXTURE_WA_EXACT = 144
FIXTURE_WA_UNKNOWN = 42


def test_the_dry_run_reproduces_the_window_shape_counts():
    result = subprocess.run([sys.executable, str(SCRIPT), "--rounds-tsv", str(FIXTURE)],
                            capture_output=True, text=True, check=False, timeout=60)
    line = summary(result)
    assert line.startswith("waste: W-A %d (by shape %d; %d unknown), W-B %d," % (
        FIXTURE_WA_EXACT, FIXTURE_UPDATE_BY_SHAPE, FIXTURE_WA_UNKNOWN, FIXTURE_EMPTY_COMMIT))
    assert "W-A conflict-free: %d of %d by shape (conflict %d, merge-tree unknown 0)" % (
        FIXTURE_CONFLICT_FREE, FIXTURE_UPDATE_BY_SHAPE, FIXTURE_CONFLICTS) in result.stdout


def test_the_fixture_holds_no_home_path_and_no_sha():
    text = FIXTURE.read_text(encoding="utf-8")
    assert "/Users/" not in text and "/home/" not in text
    assert re.search(r"\b[0-9a-f]{40}\b", text) is None


MODEL_CLIS = re.compile(r"""["'](claude|codex|omp|ollama|gemini|llm|aider|opencode|openai|anthropic)["']""")
API_HOSTS = re.compile(r"anthropic\.com|openai\.com|googleapis\.com|generativelanguage|openrouter|x\.ai\b|ollama")
NETWORK_MODULES = {"urllib", "http", "socket", "requests", "httpx", "ssl", "asyncio"}


def test_the_audit_makes_no_model_call():
    text = SCRIPT.read_text(encoding="utf-8")
    assert MODEL_CLIS.search(text) is None
    assert API_HOSTS.search(text) is None
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not {a.name.split(".")[0] for a in node.names} & NETWORK_MODULES
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] not in NETWORK_MODULES
    commands = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) in ("run", "Popen", "call",
                                                                                "check_output", "check_call"):
            argv = node.args[0] if node.args else None
            assert isinstance(argv, ast.Name), ast.dump(node)
            commands.add(argv.id)
    assert commands == {"argv"}
    heads = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "argv" for t in node.targets):
            first = node.value.elts[0] if isinstance(node.value, ast.List) else None
            assert isinstance(first, ast.Constant), ast.dump(node.value)
            heads.add(first.value)
    assert heads == {"git", "gh"}


def test_wh_never_treats_a_seat_written_election_as_a_grant(tmp_path, monkeypatch):
    fixture = wh_fixture(tmp_path, monkeypatch)
    grant_rig.seat_grant(fixture, f"grant:review-round:{SLUG}#7:r4")
    r, scratch = wh_rounds(tmp_path)
    result = run_audit(tmp_path, "--scope", "seat", "--scratch", str(scratch),
                       "--ledger-db", fixture.db, repo=r["repo"])
    flags = flag_lines(result, "W-H")
    assert len(flags) == 2 and all(line.startswith("unknown ") for line in flags), result.stdout
