"""The builder return check's base: the caller's commit id, never a ref.

The check reads no harness-map attestation, so a branch that leaves a cited
tooltip stale returns like any other. The real-repository cases build a
throwaway repository with git, so they run wherever git runs.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / "builder_return_check.py"
ROLL_VERIFY = Path(__file__).resolve().parents[3] / "scripts" / "roll-verify.sh"
_spec = importlib.util.spec_from_file_location("builder_return_check_base_under_test", CHECK)
brc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(brc)

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
}
BASE = "ba5e" * 10


class FakeGit:
    """Answer `cat-file -t` and `merge-base --is-ancestor`, the two calls the base
    check makes. Any other git call fails the test."""

    def __init__(self, *, base_kind="commit", ancestor=True):
        self.base_kind = base_kind
        self.ancestor = ancestor
        self.calls = []

    def __call__(self, worktree, args):
        self.calls.append(args)
        if args[:2] == ["cat-file", "-t"]:
            if args[2] == BASE and self.base_kind is not None:
                return subprocess.CompletedProcess(args, 0, f"{self.base_kind}\n", "")
            return subprocess.CompletedProcess(args, 128, "", "fatal: Not a valid object name")
        if args[:2] == ["merge-base", "--is-ancestor"]:
            return subprocess.CompletedProcess(args, 0 if self.ancestor else 1, "", "")
        raise AssertionError(f"unexpected git call {args}")


def test_an_absent_base_is_refused_before_any_git_call(tmp_path, monkeypatch):
    git = FakeGit()
    monkeypatch.setattr(brc, "_run_git", git)

    assert brc._base_refusal(tmp_path, None) == "git_state_unreadable (base_not_supplied)"
    assert git.calls == []


@pytest.mark.parametrize(
    "base",
    ["ba5e" * 5, "BA5E" * 10, "main", "refs/remotes/origin/main", "g" * 40, BASE + "0", ""],
    ids=["short", "upper_case", "branch_name", "ref_name", "not_hex", "too_long", "empty"],
)
def test_a_base_that_is_not_a_full_40_hex_id_is_refused_before_any_git_call(tmp_path, monkeypatch, base):
    git = FakeGit()
    monkeypatch.setattr(brc, "_run_git", git)

    refusal = brc._base_refusal(tmp_path, base)

    assert refusal.startswith("git_state_unreadable (base_invalid: ")
    assert refusal.endswith(": not a full 40-hex commit id)")
    assert git.calls == []


@pytest.mark.parametrize("kind", ["tree", "blob", "tag", None], ids=["tree", "blob", "tag", "no_object"])
def test_a_base_that_names_no_commit_is_refused(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(brc, "_run_git", FakeGit(base_kind=kind))

    assert brc._base_refusal(tmp_path, BASE) == f"git_state_unreadable (base_not_a_commit: {BASE})"


def test_a_base_that_is_not_an_ancestor_of_head_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(brc, "_run_git", FakeGit(ancestor=False))

    assert brc._base_refusal(tmp_path, BASE) == (
        f"git_state_unreadable (base_not_ancestor: {BASE}: not an ancestor of HEAD)"
    )


def test_a_base_check_that_cannot_run_git_is_refused_not_raised(tmp_path, monkeypatch, capsys):
    def run_git(worktree, args):
        if args[0] == "ls-files":
            return subprocess.CompletedProcess(args, 0, "", "")
        raise brc.GitStateUnreadable("timeout")

    monkeypatch.setattr(brc, "_run_git", run_git)

    assert brc.main([str(tmp_path), "--base", BASE]) == 2
    assert capsys.readouterr().err == "refuse_builder_return: git_state_unreadable (timeout)\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, env=GIT_ENV, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)


def _repo(tmp_path: Path) -> Path:
    """`main` holds one commit; HEAD is a `work` branch off it."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _commit(repo, "base")
    _git(repo, "checkout", "-qb", "work")
    return repo


_MAIN = object()


def _return(repo: Path, capsys, *extra: str, base=_MAIN) -> tuple[int, str]:
    """Run the return check. The base defaults to `main` as it stands now, the
    commit the work branch was cut from; `base=None` passes no `--base`."""
    if base is _MAIN:
        base = _git(repo, "rev-parse", "main")
    capsys.readouterr()
    code = brc.main([str(repo), *extra, *([] if base is None else ["--base", base])])
    return code, capsys.readouterr().err


def _move_refs_to_head(repo: Path, refs: tuple[str, ...]) -> None:
    for ref in refs:
        _git(repo, "update-ref", ref, "HEAD")
        assert _git(repo, "rev-parse", ref) == _git(repo, "rev-parse", "HEAD")


MOVED_REFS = pytest.mark.parametrize(
    "refs",
    [
        ("refs/remotes/origin/main",),
        ("refs/heads/main",),
        ("refs/remotes/origin/main", "refs/heads/main"),
    ],
    ids=["origin_main", "main", "both"],
)


def _add_a_test(repo: Path) -> None:
    (repo / "tests").mkdir()
    (repo / "tests" / "test_x.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    _commit(repo, "a test arrives")


def test_no_base_is_git_state_unreadable_with_real_git(tmp_path, capsys):
    repo = _repo(tmp_path)

    code, err = _return(repo, capsys, base=None)

    assert code == 2
    assert "refuse_builder_return: git_state_unreadable (base_not_supplied)" in err


@MOVED_REFS
def test_the_test_path_rule_diffs_from_the_supplied_base_not_a_moved_ref(tmp_path, capsys, refs):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "main")
    _add_a_test(repo)
    _move_refs_to_head(repo, refs)
    handback = tmp_path / "handback.md"
    handback.write_text("DONE, no mutation table\n", encoding="utf-8")

    code, err = _return(repo, capsys, "--handback", str(handback), base=base)

    assert code == 2
    assert "refuse_builder_return: mutation_table_absent" in err


@MOVED_REFS
def test_the_truncation_scan_diffs_from_the_supplied_base_not_a_moved_ref(tmp_path, capsys, refs):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    (repo / "notes.txt").write_text("This rule keeps every word of the long removed line.\n", encoding="utf-8")
    _commit(repo, "a rule")
    base = _git(repo, "rev-parse", "main")
    _git(repo, "checkout", "-qB", "work")
    (repo / "notes.txt").write_text("This rule keeps every word\u2026\n", encoding="utf-8")
    _commit(repo, "cut the rule down")
    _move_refs_to_head(repo, refs)
    handback = tmp_path / "handback.md"
    handback.write_text("DONE\n", encoding="utf-8")

    code, err = _return(repo, capsys, "--handback", str(handback), base=base)

    assert code == 2
    assert "refuse_builder_return: truncated_rule_ellipsis (notes.txt" in err


@pytest.mark.parametrize("kind", ["short", "branch_name", "head", "not_hex", "empty"])
def test_a_base_that_is_not_a_full_commit_id_is_refused_with_real_git(tmp_path, capsys, kind):
    repo = _repo(tmp_path)
    full = _git(repo, "rev-parse", "main")
    base = {"short": full[:12], "branch_name": "main", "head": "HEAD", "not_hex": "z" * 40, "empty": ""}[kind]

    code, err = _return(repo, capsys, base=base)

    assert code == 2
    assert "refuse_builder_return: git_state_unreadable (base_invalid: " in err


@pytest.mark.parametrize("kind", ["tree", "blob", "no_object"])
def test_a_base_that_names_no_commit_is_refused_with_real_git(tmp_path, capsys, kind):
    repo = _repo(tmp_path)
    base = {
        "tree": _git(repo, "rev-parse", "main^{tree}"),
        "blob": _git(repo, "rev-parse", "main:README.md"),
        "no_object": "1234" * 10,
    }[kind]

    code, err = _return(repo, capsys, base=base)

    assert code == 2
    assert f"refuse_builder_return: git_state_unreadable (base_not_a_commit: {base})" in err


def test_a_base_that_is_not_an_ancestor_of_head_is_refused_with_real_git(tmp_path, capsys):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-qb", "elsewhere", "main")
    (repo / "README.md").write_text("a sibling commit\n", encoding="utf-8")
    _commit(repo, "sibling")
    sibling = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "work")

    code, err = _return(repo, capsys, base=sibling)

    assert code == 2
    assert (
        f"refuse_builder_return: git_state_unreadable (base_not_ancestor: {sibling}: "
        "not an ancestor of HEAD)"
    ) in err


@pytest.mark.parametrize("passed", [True, False], ids=["with_base", "without_base"])
def test_roll_verify_passes_base_through_to_the_checker(tmp_path, passed):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "main")
    _add_a_test(repo)
    _move_refs_to_head(repo, ("refs/heads/main",))
    handback = tmp_path / "hb" / "handback-R1.md"
    handback.parent.mkdir()
    handback.write_text("DONE\n", encoding="utf-8")

    done = subprocess.run(
        ["bash", str(ROLL_VERIFY), "--row", "R1", "--wt", str(repo), "--handback", str(handback),
         *(["--base", base] if passed else [])],
        env=GIT_ENV, capture_output=True, text=True, timeout=120,
    )

    assert done.returncode == 2, done.stderr
    out = handback.parent / "return-check-R1.out"
    if passed:
        assert done.stdout.startswith("R1 return_check rc=2 ")
        assert "refuse_builder_return: mutation_table_absent" in out.read_text(encoding="utf-8")
    else:
        # No --base and no dispatch record: roll-verify refuses before the
        # checker runs, and reads no ref in its place.
        assert "roll_verify_base_record_missing" in done.stderr
        assert done.stdout == ""
        assert not out.exists()


# ---- a stale harness-map tooltip is not the return check's business ----------

SOURCE = "Alpha block holds the alpha claim.\n\nBeta block holds the beta claim.\n"
TIP = {
    "id": "t1",
    "stage": "X",
    "anchor": "a",
    "title": "T",
    "text": "prose",
    "source": "toolkit:docs/s.md",
    "quote": "alpha claim",
}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _attested_map(repo: Path) -> None:
    """Commit, on `main`, a map whose one tooltip is attested against SOURCE."""
    block = "Alpha block holds the alpha claim."
    record = {
        "source": TIP["source"],
        "digest": _sha(" ".join(SOURCE.split())),
        "date": "2026-10-01",
        "by": "reader",
        "span_digest": _sha(json.dumps([["alpha claim", block]], ensure_ascii=False, separators=(",", ":"))),
        "span_algorithm": "sha256-cited-block-json-v2",
    }
    store = {"version": 1, "algorithm": "sha256-normalized-source-v1", "attestations": {"t1": record}}
    _git(repo, "checkout", "-q", "main")
    (repo / "docs" / "harness-map").mkdir(parents=True)
    (repo / "docs" / "s.md").write_text(SOURCE, encoding="utf-8")
    (repo / "docs" / "harness-map" / "tooltips.json").write_text(json.dumps([TIP]), encoding="utf-8")
    (repo / "docs" / "harness-map" / "attestations.json").write_text(json.dumps(store), encoding="utf-8")
    _commit(repo, "the map")
    _git(repo, "checkout", "-qB", "work")


@pytest.mark.parametrize("with_handback", [False, True], ids=["without_handback", "with_handback"])
def test_a_branch_that_leaves_a_cited_tooltip_stale_passes_the_return_check(tmp_path, capsys, with_handback):
    repo = _repo(tmp_path)
    _attested_map(repo)
    (repo / "docs" / "s.md").write_text(
        SOURCE.replace("the alpha claim.", "the alpha claim, reversed."), encoding="utf-8"
    )
    _commit(repo, "edit the cited block")
    extra = []
    if with_handback:
        handback = tmp_path / "handback.md"
        handback.write_text("DONE\n", encoding="utf-8")
        extra = ["--handback", str(handback)]

    code, err = _return(repo, capsys, *extra)

    assert code == 0, err
    assert "refuse_builder_return" not in err


@pytest.mark.parametrize("text,refusal", [
    ("STATUS:DONE\n", None), ("STATUS:\t DONE \t\n", None),
    ("STATUS: DONE\r\n", None), ("STATUS: DONE\r", None),
    ("STATUS: BLOCKED\n", "round_handback_blocked"),
    ("", "round_handback_status_invalid"),
    ("STATUS: done\n", "round_handback_status_invalid"),
    (" STATUS: DONE\n", "round_handback_status_invalid"),
    ("> STATUS: DONE\n", "round_handback_status_invalid"),
    ("- STATUS: DONE\n", "round_handback_status_invalid"),
    ("1. STATUS: DONE\n", "round_handback_status_invalid"),
    ("# STATUS: DONE\n", "round_handback_status_invalid"),
    ("STATUS: DONE extra\n", "round_handback_status_invalid"),
    ("STATUS: DONE\nSTATUS: DONE\n", "round_handback_status_invalid"),
    ("STATUS: DONE\nSTATUS: BLOCKED\n", "round_handback_status_invalid"),
    ("STATUS: UNKNOWN\n", "round_handback_status_invalid"),
    ("```\nSTATUS: DONE\n```\n", "round_handback_status_invalid"),
    ("~~~\nSTATUS: BLOCKED\n~~~\nSTATUS: DONE\n", None),
    ("- ```\nSTATUS: BLOCKED\n  ```\nSTATUS: DONE\n", None),
    ("````\nSTATUS: BLOCKED\n```\nSTATUS: DONE\n", "round_handback_status_invalid"),
    ("```\nSTATUS: BLOCKED\n~~~\nSTATUS: DONE\n", "round_handback_status_invalid"),
    ("STATUS: DONE\n~~~\nSTATUS: BLOCKED\n", None),
])
def test_progress_status_grammar(tmp_path, capsys, text, refusal):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "commit", "--allow-empty", "-qm", "progress")
    assert brc._round_progress(repo, base, base, text) == refusal
    record = json.loads(capsys.readouterr().out.split("round_progress ", 1)[1])
    assert record["commits"] == 1 and record["files"] == 0


@pytest.mark.parametrize("invalid", ["short", "ref", "upper", "tree", "sibling", "pre-row", "missing"])
def test_progress_base_immutable_ancestry(tmp_path, capsys, invalid):
    repo = _repo(tmp_path)
    root = _git(repo, "rev-parse", "HEAD")
    (repo / "work.txt").write_text("first\n")
    _commit(repo, "first round")
    base = _git(repo, "rev-parse", "HEAD")
    sibling = _git(repo, "commit-tree", "HEAD^{tree}", "-m", "sibling")
    values = {"short": base[:12], "ref": "HEAD", "upper": base.upper(),
              "tree": _git(repo, "rev-parse", "HEAD^{tree}"), "sibling": sibling,
              "pre-row": root, "missing": "f" * 40}
    assert brc._round_progress(repo, base, values[invalid], "STATUS: DONE\n") == "round_progress_base_invalid"
    assert capsys.readouterr().out == ""


def test_progress_metrics_binary_rename_newline_and_backdated_commits(tmp_path, capsys):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "earlier.txt").write_text("earlier\n" * 5)
    _commit(repo, "first round")
    progress = _git(repo, "rev-parse", "HEAD")
    (repo / "README.md").rename(repo / "renamed.md")
    (repo / "binary.bin").write_bytes(b"\0binary")
    (repo / "newline\npath.txt").write_text("new\n")
    _git(repo, "add", "-A")
    subprocess.run(["git", "commit", "-qm", "backdated"], cwd=repo, check=True,
                   capture_output=True, env={**GIT_ENV, "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
                                             "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"})
    _git(repo, "commit", "--allow-empty", "-qm", "second fix commit")
    assert brc._round_progress(repo, base, progress, "STATUS: DONE\n") is None
    record = json.loads(capsys.readouterr().out.split("round_progress ", 1)[1])
    assert record == {"commits": 2, "files": 4, "additions": 2, "deletions": 1,
                      "first": "STATUS: DONE", "blocked_heading": False}


@pytest.mark.parametrize("current", ["docs.md", "code.py"])
def test_progress_keeps_whole_row_mutation_inventory(tmp_path, capsys, current):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "tests").mkdir()
    (repo / "tests/test_first.py").write_text("def test_first(): assert True\n")
    _commit(repo, "earlier test")
    progress = _git(repo, "rev-parse", "HEAD")
    (repo / current).write_text("current\n")
    _commit(repo, "fix")
    handback = tmp_path / "handback.md"
    handback.write_text("STATUS: DONE\n")
    code, err = _return(repo, capsys, "--handback", str(handback),
                        "--progress-base", progress, base=base)
    assert code == 2 and "mutation_table_absent" in err


def test_progress_requires_handback(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        brc.main([str(tmp_path), "--progress-base", BASE])
    assert error.value.code == 2
    assert "--progress-base needs --handback" in capsys.readouterr().err


def test_progress_does_not_trust_replace_refs(tmp_path, capsys):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "code.py").write_text("first\n")
    _commit(repo, "first")
    progress = _git(repo, "rev-parse", "HEAD")
    replacement = _git(repo, "commit-tree", "HEAD^{tree}", "-p", base, "-m", "replacement")
    _git(repo, "replace", progress, replacement)
    assert brc._round_progress(repo, base, progress, "STATUS: DONE\n") == "round_no_new_commit"
    assert '"commits": 0' in capsys.readouterr().out


@pytest.mark.parametrize("failure", ["count", "numstat", "history"])
def test_progress_unreadable_metrics_never_certify_success(tmp_path, capsys, monkeypatch, failure):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "commit", "--allow-empty", "-qm", "fix")
    real = brc._run_git
    def broken(worktree, args):
        if failure == "count" and args[0] == "rev-list":
            return subprocess.CompletedProcess(args, 0, "not-a-count\n", "")
        if failure == "numstat" and args[:2] == ["diff", "--numstat"]:
            return subprocess.CompletedProcess(args, 0, "1\tbroken\0", "")
        if failure == "history" and args[0] == "rev-list":
            return subprocess.CompletedProcess(args, 128, "", "unreadable history")
        return real(worktree, args)
    monkeypatch.setattr(brc, "_run_git", broken)
    with pytest.raises(brc.GitStateUnreadable):
        brc._round_progress(repo, base, base, "STATUS: DONE\n")
    assert capsys.readouterr().out == ""


def _merge_graph(tmp_path, upstream="guard", branch_test=False):
    repo = _repo(tmp_path)
    (repo / "rule.md").write_text("This rule must preserve all branch evidence exactly.\n")
    _commit(repo, "shared rule")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "branch.txt").write_text("branch\n")
    if branch_test:
        (repo / "tests").mkdir()
        (repo / "tests/test_branch.py").write_text("def test_branch(): assert 1 == 1\n")
    _commit(repo, "branch work")
    start = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-qb", "upstream", base)
    if upstream == "guard":
        (repo / "scripts").mkdir()
        (repo / "scripts/lane-launch.sh").write_text('#!/bin/sh\necho "upstream_guard_refusal"\nexit 2\n')
    elif upstream == "test":
        (repo / "tests").mkdir(exist_ok=True)
        (repo / "tests/test_main.py").write_text("def test_main(): assert 2 == 2\n")
    else:
        (repo / "rule.md").write_text("This rule must preserve…\n")
    _commit(repo, "main advances")
    main = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "work")
    _git(repo, "merge", "--no-ff", "-qm", "update main", main)
    return repo, base, start, main


@pytest.mark.parametrize("upstream", ["guard", "test", "truncation"])
def test_update_merge_uses_main_for_every_whole_row_scan(tmp_path, capsys, upstream):
    repo, base, start, main = _merge_graph(tmp_path, upstream)
    assert brc._run_git(repo, ["merge-base", "--is-ancestor", main, start]).returncode == 1
    handback = tmp_path / "handback.md"
    handback.write_text("STATUS: DONE\n")
    args = [str(repo), "--base", base, "--progress-base", start, "--handback", str(handback)]
    assert brc.main([*args, "--diff-main", main]) == 0
    captured = capsys.readouterr()
    metrics = json.loads(captured.out.split("round_progress ", 1)[1].splitlines()[0])
    assert metrics["commits"] == 2 and metrics["files"] == 1
    assert brc.main(args) == 2
    assert {"guard": "guard_without_mutation", "test": "mutation_table_absent",
            "truncation": "truncated_rule_ellipsis"}[upstream] in capsys.readouterr().err


def test_pinned_main_never_hides_earlier_branch_tests(tmp_path, capsys):
    repo, base, start, main = _merge_graph(tmp_path, "guard", branch_test=True)
    handback = tmp_path / "handback.md"
    handback.write_text("STATUS: DONE\n")
    args = [str(repo), "--base", base, "--progress-base", start,
            "--diff-main", main, "--handback", str(handback)]
    assert brc.main(args) == 2
    assert "mutation_table_absent" in capsys.readouterr().err
    handback.write_text(
        "STATUS: DONE\n| mutation | guarded condition | RED | GREEN |\n"
        "|---|---|---|---|\n| wrong branch behavior | branch behavior | "
        "1 failed in 0.01s<br>AssertionError: branch behavior | 1 passed in 0.01s |\n"
    )
    assert brc.main(args) == 0


@pytest.mark.parametrize("mode", ["unintegrated", "ahead", "invalid", "tree", "pre-base"])
def test_elected_main_must_be_a_commit_between_base_and_head(tmp_path, mode):
    repo, base, start, main = _merge_graph(tmp_path)
    if mode == "unintegrated":
        _git(repo, "checkout", "--detach", "-q", start)
    elif mode == "ahead":
        main = _git(repo, "commit-tree", "HEAD^{tree}", "-p", main, "-m", "ahead")
    elif mode == "invalid":
        main = "HEAD"
    elif mode == "tree":
        main = _git(repo, "rev-parse", "HEAD^{tree}")
    else:
        base = start
    expected = {"unintegrated": "diff_main_not_ancestor", "ahead": "diff_main_not_ancestor",
                "invalid": "diff_main_invalid", "tree": "diff_main_invalid",
                "pre-base": "diff_main_base_not_ancestor"}[mode]
    with pytest.raises(brc.GitStateUnreadable, match=expected):
        brc._evidence_base(repo, base, main)


@pytest.mark.parametrize("kind", ["code", "evidence-only"])
@pytest.mark.parametrize("state", ["clean", "staged", "unstaged", "deleted", "mode", "untracked", "BLOCKED.md", "cache"])
def test_zero_commit_evidence_requires_clean_unchanged_head(tmp_path, capsys, kind, state):
    repo = _repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    if state in ("staged", "unstaged"):
        (repo / "README.md").write_text("changed\n")
        if state == "staged":
            _git(repo, "add", "README.md")
    elif state == "deleted":
        (repo / "README.md").unlink()
    elif state == "mode":
        _git(repo, "config", "core.filemode", "true")
        (repo / "README.md").chmod(0o755)
    elif state == "cache":
        _visible_files(repo, "__pycache__/module.pyc")
    elif state in ("untracked", "BLOCKED.md"):
        (repo / state).write_text("new\n")
    result = brc._round_progress(repo, head, head, "STATUS: DONE\n", kind)
    expected = "round_no_new_commit" if kind == "code" else (
        None if state in ("clean", "cache") else "round_evidence_worktree_dirty"
    )
    assert result == expected
    metrics = json.loads(capsys.readouterr().out.split("round_progress ", 1)[1])
    assert metrics == {"commits": 0, "files": 0, "additions": 0, "deletions": 0,
                       "first": "STATUS: DONE", "blocked_heading": False}


def _visible_files(repo, *names):
    # No machine excludes or pytest-generated '*' rule in these repositories.
    _git(repo, "config", "core.excludesFile", os.devnull)
    for name in names:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# fixture\n")
    status = _git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    assert status == "".join(f"?? {name}\0" for name in names)
    return status


def _evidence(repo):
    head = _git(repo, "rev-parse", "HEAD")
    return brc._round_progress(repo, head, head, "STATUS: DONE\n", "evidence-only")


@pytest.mark.parametrize("names", [
    pytest.param(("__pycache__/module.pyc",), id="bytecode"),
    pytest.param((" spaced dir/__pycache__/with space.cpython-313.pyc",), id="nested"),
    pytest.param((".pytest_cache/.gitignore", ".pytest_cache/CACHEDIR.TAG",
                  ".pytest_cache/v/cache/nodeids"), id="pytest"),
    pytest.param((".pytest_cache/v/cache/nodeids", "pkg/__pycache__/x.pyc"), id="both"),
])
def test_evidence_accepts_visible_caches_without_cleanup(tmp_path, names):
    repo = _repo(tmp_path)
    before = _visible_files(repo, *names)
    assert _evidence(repo) is None, "regular untracked test caches must be allowed"
    assert _git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all") == before


@pytest.mark.parametrize("name", ["ordinary", "__pycache__/a.pyc", ".pytest_cache/a"],
                         ids=["ordinary", "bytecode", "pytest"])
@pytest.mark.parametrize("change", ["addition", "unstaged", "staged", "deleted", "rename", "mode"])
def test_evidence_refuses_index_and_tracked_changes(tmp_path, name, change):
    repo = _repo(tmp_path)
    _visible_files(repo, name)
    path = repo / name
    if change == "addition":
        _git(repo, "add", name)
    else:
        _commit(repo, "track file")
        if change in ("unstaged", "staged"):
            path.write_text("modified\n")
            if change == "staged":
                _git(repo, "add", name)
        elif change == "deleted":
            path.unlink()
        elif change == "rename":
            _git(repo, "mv", name, str(path.with_name("renamed.pyc")))
        elif change == "mode":
            _git(repo, "config", "core.filemode", "true")
            path.chmod(0o755)
    assert _evidence(repo) == "round_evidence_worktree_dirty", f"accepted {change} of {name}"


@pytest.mark.parametrize("neighbor", ["BLOCKED.md", "script.py", "work.patch"])
@pytest.mark.parametrize("cache_first", [True, False])
def test_evidence_refuses_mixed_status(tmp_path, neighbor, cache_first):
    repo = _repo(tmp_path)
    if cache_first:
        _visible_files(repo, ".pytest_cache/nodeids", neighbor)
    else:
        _visible_files(repo, neighbor, "z/__pycache__/a.pyc")
    assert _evidence(repo) == "round_evidence_worktree_dirty", f"accepted cache beside {neighbor}"


@pytest.mark.parametrize("name", [
    "nested/.pytest_cache/nodeids", ".pytest_cache2/v/cache", ".Pytest_cache/a",
    ".pytest_cache", "__pycache__x/a.pyc", "__PYCACHE__/a.pyc", "__pycache__/dir/a.pyc",
    "__pycache__/a.py", "__pycache__/a.pyo", "__pycache__/a.PYC", "__pycache__/.pyc",
    "__pycache__/a.pyc ", " .pytest_cache/a", "__pycache__/a\\b.pyc", ".pytest_cache/a\nb",
    ".pytest_cache/a\tb", ".pytest_cache/\x7f", ".pytest_cache/\x85", ".pytest_cache/\ufffd",
])
def test_evidence_refuses_cache_near_misses(tmp_path, name):
    repo = _repo(tmp_path)
    _visible_files(repo, name)
    assert _evidence(repo) == "round_evidence_worktree_dirty", f"accepted {name!r}"


def _inject_status(monkeypatch, status):
    real = brc._run_git

    def run(worktree, args):
        if "status" in args:
            return subprocess.CompletedProcess(args, 0, status, "")
        return real(worktree, args)

    monkeypatch.setattr(brc, "_run_git", run)


@pytest.mark.parametrize("status", [
    "?? .pytest_cache/a", "\0", "?? .pytest_cache/a\0\0", "\0?? .pytest_cache/a\0",
    "?? .pytest_cache/a\0\0?? .pytest_cache/a\0", "?? \0", "??\0", "??x.pytest_cache/a\0",
    "?  .pytest_cache/a\0", "!! .pytest_cache/a\0", "UU .pytest_cache/a\0",
    "R  .pytest_cache/a\0?? .pytest_cache/a\0", "?? /.pytest_cache/a\0",
    "?? .pytest_cache//a\0", "?? .pytest_cache/./a\0", "?? .pytest_cache/../README.md\0",
    "?? .pytest_cache/a/\0", "?? .pytest_cache/missing\0",
])
def test_evidence_refuses_ambiguous_or_stale_status(tmp_path, monkeypatch, status):
    repo = _repo(tmp_path)
    _visible_files(repo, ".pytest_cache/a")
    _inject_status(monkeypatch, status)
    assert _evidence(repo) == "round_evidence_worktree_dirty", f"accepted {status!r}"


@pytest.mark.parametrize("kind", ["symlink", "dangling", "ancestor", "fifo", "directory"])
def test_evidence_requires_real_cache_directories_and_regular_leaf(tmp_path, monkeypatch, kind):
    repo = _repo(tmp_path)
    _git(repo, "config", "core.excludesFile", os.devnull)
    name = ".pytest_cache/v/item"
    path = repo / name
    if kind == "ancestor":
        path.parent.parent.mkdir()
        path.parent.symlink_to(tmp_path, target_is_directory=True)
        (tmp_path / "item").write_text("outside\n")
        assert _evidence(repo) == "round_evidence_worktree_dirty"
    else:
        path.parent.mkdir(parents=True)
        if kind in ("symlink", "dangling"):
            path.symlink_to(repo / ("README.md" if kind == "symlink" else "absent"))
            assert _git(repo, "status", "-z", "-uall") == f"?? {name}\0"
        elif kind == "fifo":
            os.mkfifo(path)
        else:
            path.mkdir()
    # Git reports the link, not its descendants, and omits FIFOs and empty directories.
    if kind in ("ancestor", "fifo", "directory"):
        _inject_status(monkeypatch, f"?? {name}\0")
    assert _evidence(repo) == "round_evidence_worktree_dirty", f"accepted cache {kind}"


def test_evidence_with_commits_retains_ordinary_progress(tmp_path, capsys):
    repo = _repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "commit", "--allow-empty", "-qm", "real progress")
    assert brc._round_progress(repo, head, head, "STATUS: DONE\n", "evidence-only") is None
    assert '"commits": 1' in capsys.readouterr().out


def test_evidence_status_is_not_an_exemption(tmp_path, capsys):
    repo = _repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    for text, token in [("", "round_handback_status_invalid"),
                        ("STATUS: DONE\nSTATUS: DONE\n", "round_handback_status_invalid"),
                        ("```\nSTATUS: DONE\n```\n", "round_handback_status_invalid"),
                        ("STATUS: BLOCKED\n", "round_handback_blocked")]:
        assert brc._round_progress(repo, head, head, text, "evidence-only") == token


def test_main_scope_uses_hardened_history_even_when_refs_move(tmp_path):
    repo, base, start, main = _merge_graph(tmp_path)
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    replacement = _git(repo, "commit-tree", "HEAD^{tree}", "-m", "fake root")
    _git(repo, "replace", main, replacement)
    assert brc._evidence_base(repo, base, main) == main


@pytest.mark.parametrize("output", ["", "a"*40, "a"*40+"\n"+"b"*40+"\n", "BAD\n"])
def test_scope_rejects_unreadable_or_ambiguous_merge_base(tmp_path, monkeypatch, output):
    repo, base, start, main = _merge_graph(tmp_path)
    real = brc._run_git
    def run(worktree, args):
        if args[:2] == ["merge-base", "--all"]:
            return subprocess.CompletedProcess(args, 0, output, "")
        return real(worktree, args)
    monkeypatch.setattr(brc, "_run_git", run)
    with pytest.raises(brc.GitStateUnreadable, match="diff_base_unreadable"):
        brc._evidence_base(repo, base, main)


def test_evidence_cleanliness_includes_dirty_submodules(tmp_path, capsys):
    repo = _repo(tmp_path)
    sub = tmp_path / "submodule-source"
    sub.mkdir()
    _git(sub, "init", "-q", "-b", "main")
    (sub / "content").write_text("clean\n")
    _commit(sub, "initial submodule")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "sub")
    _commit(repo, "add submodule")
    head = _git(repo, "rev-parse", "HEAD")
    (repo / "sub/content").write_text("dirty\n")
    assert brc._round_progress(repo, head, head, "STATUS: DONE\n", "evidence-only") == "round_evidence_worktree_dirty"


@pytest.mark.parametrize("failure", ["head", "status"])
def test_evidence_unreadable_live_state_refuses(tmp_path, monkeypatch, failure):
    repo = _repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    real = brc._run_git
    def run(worktree, args):
        if (failure == "head" and args[0] == "rev-parse") or (failure == "status" and "status" in args):
            return subprocess.CompletedProcess(args, 128, "", "unreadable live state")
        return real(worktree, args)
    monkeypatch.setattr(brc, "_run_git", run)
    with pytest.raises(brc.GitStateUnreadable, match="unreadable live state"):
        brc._round_progress(repo, head, head, "STATUS: DONE\n", "evidence-only")


def test_evidence_rechecks_head_identity(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    real = brc._run_git
    def run(worktree, args):
        if args[0] == "rev-parse":
            return subprocess.CompletedProcess(args, 0, "f"*40 + "\n", "")
        return real(worktree, args)
    monkeypatch.setattr(brc, "_run_git", run)
    assert brc._round_progress(repo, head, head, "STATUS: DONE\n", "evidence-only") == "round_evidence_head_mismatch"


def test_same_file_branch_guard_resolution_stays_in_scope(tmp_path, capsys):
    repo, base, start, main = _merge_graph(tmp_path)
    guard = repo / "scripts/lane-launch.sh"
    guard.write_text(guard.read_text() + 'echo "branch_guard_refusal"\nexit 3\n')
    _commit(repo, "branch resolution")
    handback = tmp_path / "handback.md"
    handback.write_text("STATUS: DONE\n")
    args = [str(repo), "--base", base, "--progress-base", start,
            "--diff-main", main, "--handback", str(handback)]
    assert brc.main(args) == 2
    err = capsys.readouterr().err
    assert "guard_without_mutation: branch_guard_refusal" in err
    assert "upstream_guard_refusal" not in err
    handback.write_text(
        "STATUS: DONE\n| mutation | guarded condition | RED | GREEN |\n"
        "|---|---|---|---|\n| wrong resolution | branch_guard_refusal | "
        "1 failed in 0.01s<br>AssertionError: branch guard | 1 passed in 0.01s |\n"
    )
    assert brc.main(args) == 0


@pytest.mark.parametrize("metadata", ["graft", "shallow"])
def test_main_scope_ignores_derived_parent_metadata(tmp_path, metadata):
    repo, base, start, main = _merge_graph(tmp_path)
    if metadata == "graft":
        (repo / ".git/info/grafts").write_text(main + "\n")
    else:
        (repo / ".git/shallow").write_text(main + "\n")
    assert brc._evidence_base(repo, base, main) == main
