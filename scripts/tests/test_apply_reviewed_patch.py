"""Behavioral contract for scripts/apply-reviewed-patch.sh."""

from __future__ import annotations

import hashlib
import importlib.util
import base64
import sqlite3
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

import receipt_rig


ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = Path(os.environ.get("APPLY_PATCH_SCRIPTS_UNDER_TEST", ROOT / "scripts"))
SCRIPT = SCRIPTS / "apply-reviewed-patch.sh"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "apply_reviewed_patch"
TARGET = "dot_claude/rules/harness-home.md"
URL = "https://github.com/example/repo/pull/7"
# The rig repository's origin: the repository URL names.
ORIGIN = "https://github.com/example/repo.git"
FOREIGN = "https://github.com/other/repo/pull/7"
# Rig.receipt's repo for a receipt written before the runner recorded pr_repo.
NO_REPO = object()
OTHER = "b" * 40
ADDED = "- **Authority text lands by reviewed patch.** Both reviews name the diff's sha256 before it is applied."

GIT = ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
       "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


def test_confinement_decoder_is_guard_listed():
    policy = json.loads((ROOT / "guard-paths.json").read_text(encoding="utf-8"))
    assert "scripts/lib/lane-launch-op.sh" in policy["patterns"], (
        "guard-paths.json lists scripts/lib/lane-launch-op.sh"
    )


def index_line(store: Path, path: Path, data: bytes) -> str:
    """The line `scripts/review run` appends to its store's index for a receipt."""
    try:
        doc = json.loads(data)
    except ValueError:
        doc = {}
    doc = doc if isinstance(doc, dict) else {}
    fields = [
        hashlib.sha256(data).hexdigest(),
        path.relative_to(store).as_posix(),
        *(str(doc.get(key, "-")) for key in ("reviewed_head", "lane", "round", "pr", "reviewed_patch_sha256")),
    ]
    return "\t".join(fields) + "\n"


def new_store(path: Path) -> Path:
    """An empty receipt store, as the runner leaves it before its first receipt."""
    path.mkdir(parents=True)
    (path / "review-run.index").write_text("")
    return path


def git(repo: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(
        [*GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env
    ).stdout


class Rig:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        # A copy of the command and its reader, whose temp roots are only <tmp>/lane-tmp.
        self.script = receipt_rig.make(tmp, SCRIPTS, records=True) / "apply-reviewed-patch.sh"
        self.repo = tmp / "repo"
        shutil.copytree(FIXTURE / "dot_claude", self.repo / "dot_claude")
        receipt_rig.seed_gate(self.repo)
        git(self.repo, "init", "-q")
        # A test corrupts a loose object here, so automatic maintenance must not pack it away.
        git(self.repo, "config", "maintenance.auto", "false")
        git(self.repo, "config", "gc.auto", "0")
        git(self.repo, "remote", "add", "origin", ORIGIN)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "fixture")
        self.head = git(self.repo, "rev-parse", "HEAD").strip()
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.head)
        git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.hand = tmp / "handback"
        self.hand.mkdir()
        self.patch = self.hand / "harness-home.patch"
        shutil.copyfile(FIXTURE / "harness-home.patch", self.patch)
        self.original = (self.repo / TARGET).read_bytes()
        self.store = new_store(tmp / "review-scratch" / "receipts")
        self.authority = None
        self.publication_paths = {}
        self.bin = tmp / "no-network"
        self.bin.mkdir()
        self.gh_log = self.bin / "gh.log"
        (self.bin / "gh").write_text(f"#!/bin/sh\nprintf 'gh called\\n' >> {self.gh_log}\nexit 91\n")
        (self.bin / "gh").chmod(0o755)

    def digest(self) -> str:
        return hashlib.sha256(self.patch.read_bytes()).hexdigest()

    def receipt(self, lane, model, head=None, bugs=0, verdict="approved", patch_sha=None, pr=7,
                repo="example/repo"):
        doc = receipt_rig.recordable_receipt(
            lane, head or self.head, patch_sha or self.digest(), pr=pr, repo=repo)
        doc.update(verdict=verdict, open_bugs=bugs)
        if bugs:
            # A legacy count with no inventory must still refuse locally.
            for key in ("severity_rubric", "findings", "cells", "hardened_carried",
                        "blocks_carried", "nits_carried", "resolved_carried",
                        "standing_carried", "unsettled_carried"):
                doc.pop(key, None)
        if repo is NO_REPO:
            del doc["pr_repo"]
        return doc

    def write(self, name, doc, raw=False):
        path = self.store / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = (doc if raw else json.dumps(doc)).encode("utf-8")
        path.write_bytes(data)
        with (self.store / "review-run.index").open("a", encoding="utf-8") as handle:
            handle.write(index_line(self.store, path, data))
        if not raw:
            # Keep the local paths that boundary tests exercise; publish the same
            # bytes from the canonical runner directory the writer requires.
            directory = f"pr-{doc['pr']}-{doc['lane']}-r{doc['round']}"
            canonical = path
            if path.parent.name not in {directory, directory + "-settled",
                                        directory + "-adjudicated", directory + "-reparsed"}:
                namespace = hashlib.sha256(name.encode()).hexdigest()
                canonical = self.tmp / "publication" / namespace / "receipts" / directory / "review-run.json"
                canonical.parent.mkdir(parents=True, exist_ok=True)
                canonical.write_bytes(data)
            receipt_rig.write_reviewed_patch(canonical, self.patch.read_bytes())
            self.publication_paths[path] = canonical
        return path

    def both(self, **claude):
        self.write("claude/review-run.json", self.receipt("claude-empirical", "claude-opus-5-5", **claude))
        self.write("sol/review-run.json", self.receipt("sol", "gpt-5.6-sol"))

    def prepare_authority(self):
        if self.authority is None:
            self.authority = receipt_rig.ApplyAuthority(self.tmp / "records")
        # Malformed local evidence is refused before any ledger read. Do not
        # turn those deliberate local-refusal inputs into publication attempts.
        preflight = self.authority.run(
            self.script.parent,
            [self.patch, self.repo, "--receipts", self.store, "--pr", URL],
            environ=receipt_rig.env(self.tmp),
            setup=("apply.eligible_blocks = lambda current, blocks: []\n"
                   "apply.records_context = lambda **kwargs: sys.exit(0)"))
        assert preflight.returncode in (0, 2), preflight.stderr
        if preflight.returncode == 2:
            return self.authority
        for path in sorted(self.store.rglob("review-run.json")):
            document = json.loads(path.read_bytes())
            if (str(document.get("pr")) == "7"
                    and isinstance(document.get("pr_repo"), str)
                    and document["pr_repo"].casefold() == "example/repo"
                    and document.get("severity_rubric") == "v2"):
                self.authority.publish(self.publication_paths[path])
        return self.authority

    def run(self, patch=None, worktree=None, *, url=URL, hardening=(), records=True,
            publish=True, before_recheck="", setup="", environ=None):
        argv = [str(patch or self.patch), str(worktree or self.repo),
                "--receipts", str(self.store), "--pr", url,
                *(arg for value in hardening for arg in ("--hardening", value))]
        child_env = environ or receipt_rig.env(
            self.tmp, PATH=f"{self.bin}:{os.environ['PATH']}")
        if records:
            if publish:
                self.prepare_authority()
            return self.authority.run(self.script.parent, argv, environ=child_env,
                                      before_recheck=before_recheck, setup=setup)
        return subprocess.run(["bash", str(self.script), *argv],
                              env=child_env, capture_output=True, text=True)

    def unchanged(self) -> bool:
        return ((self.repo / TARGET).read_bytes() == self.original
                and git(self.repo, "rev-parse", "HEAD").strip() == self.head
                and git(self.repo, "status", "--porcelain", "--untracked-files=all") == "")


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def refused(result, rig, reason):
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert f"refused: {reason}" in result.stderr, result.stderr
    assert result.stdout == ""


def test_apply_authority_reports_publisher_refusal(rig):
    authority = receipt_rig.ApplyAuthority(rig.tmp / "records")
    path, sha = authority.fixture.publish(
        "pr-7-sol-r1", rig.receipt("sol", "gpt-6.1-sol"))
    with pytest.raises(AssertionError, match="receipt_doc_missing"):
        authority.publish(path)
    assert sha not in authority.outcomes
    assert authority.fixture.events("review.receipt") == []


def test_two_matching_receipts_apply_the_patch(rig):
    rig.both()
    result = rig.run()
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"apply-reviewed-patch: applied {rig.patch} sha256={rig.digest()} "
        f"to {os.path.realpath(rig.repo)} at head={rig.head} hardening=0"
    ]
    assert (rig.repo / TARGET).read_text().splitlines()[-1] == ADDED
    assert git(rig.repo, "status", "--porcelain") == f" M {TARGET}\n"
    assert git(rig.repo, "rev-parse", "HEAD").strip() == rig.head


@pytest.mark.parametrize("database", [None, ""], ids=["unset", "empty"])
def test_records_required_even_without_findings(rig, database):
    rig.both()
    result = rig.run(records=False, environ=receipt_rig.env(rig.tmp, LEDGER_DB=database))
    refused(result, rig, "records_unavailable")
    assert rig.unchanged()


@pytest.mark.parametrize("other", [12, "12"])
def test_other_pr_receipts_never_count_toward_the_patch_digest(rig, other):
    """Another PR's receipts on the head are skipped whatever patch they name."""
    rig.both()
    for lane, model in (("claude-empirical", "claude-opus-5-5"), ("sol", "gpt-5.6-sol")):
        rig.write(f"pr-12-{lane}-r1/review-run.json", rig.receipt(lane, model, patch_sha="0" * 64, pr=other))
    result = rig.run()
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("other", [12, "12"])
def test_other_pr_receipts_do_not_lift_this_prs_patch_digest_check(rig, other):
    """Matching receipts filed for another PR cannot stand in for this PR's wrong-patch receipt."""
    rig.both(patch_sha="0" * 64)
    for lane, model in (("claude-empirical", "claude-opus-5-5"), ("sol", "gpt-5.6-sol")):
        rig.write(f"pr-12-{lane}-r1/review-run.json", rig.receipt(lane, model, pr=other))
    refused(rig.run(), rig, "patch_sha256_mismatch")
    assert rig.unchanged()


def test_receipt_filed_under_this_pr_naming_another_refuses_the_apply(rig):
    rig.both()
    rig.write("pr-7-sol-r2/review-run.json", rig.receipt("sol", "gpt-5.6-sol", pr="12"))
    refused(rig.run(), rig, "receipt_wrong_pr")
    assert rig.unchanged()


def test_fixture_row_edits_the_home_rules_copy_through_the_route(rig):
    """A builder-emitted diff of the home rules file lands with two receipts and one command."""
    rig.write("claude-empirical-r1/review-run.json", rig.receipt("claude-empirical", "claude-opus-5-5"))
    rig.write("sol-r1/review-run.json", rig.receipt("sol", "openai-codex/gpt-5.6-sol"))
    result = rig.run()
    assert result.returncode == 0, result.stderr
    diff = git(rig.repo, "diff", "--name-only")
    assert diff == f"{TARGET}\n"
    assert ADDED in (rig.repo / TARGET).read_text()


def test_missing_receipts_refuse(rig):
    refused(rig.run(), rig, "receipt_missing")
    assert rig.unchanged()


def test_unparseable_receipt_refuses(rig):
    rig.both()
    rig.write("bad/review-run.json", "{not json", raw=True)
    refused(rig.run(), rig, "receipt_unparseable")
    assert rig.unchanged()


def test_unlistable_receipt_directory_refuses(rig):
    rig.both()
    locked = rig.store / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        refused(rig.run(), rig, "receipt_unreadable")
    finally:
        locked.chmod(0o755)
    assert rig.unchanged()


def test_symlinked_receipt_refuses(rig):
    rig.both()
    outside = rig.tmp / "outside.json"
    outside.write_text(json.dumps(rig.receipt("sol", "gpt-5.6-sol")))
    (rig.store / "linked").mkdir()
    (rig.store / "linked" / "review-run.json").symlink_to(outside)
    refused(rig.run(), rig, "receipt_symlink")
    assert rig.unchanged()


def test_stale_head_receipts_refuse(rig):
    rig.write("claude/review-run.json", rig.receipt("claude-empirical", "claude-opus-5-5", head=OTHER))
    rig.write("sol/review-run.json", rig.receipt("sol", "gpt-5.6-sol", head=OTHER))
    refused(rig.run(), rig, "receipt_stale_head")
    assert rig.unchanged()


def test_one_family_refuses(rig):
    rig.write("a/review-run.json", rig.receipt("claude-empirical", "claude-opus-5-5"))
    rig.write("b/review-run.json", rig.receipt("claude-empirical", "claude-sonnet-5-5"))
    refused(rig.run(), rig, "receipt_one_family_only")
    assert rig.unchanged()


def test_open_bug_refuses_with_no_waiver_route(rig):
    rig.both(bugs=1, verdict="changes_requested")
    refused(rig.run(), rig, "receipt_open_bug")
    assert rig.unchanged()


def test_patch_one_byte_different_from_the_reviewed_one_refuses(rig):
    reviewed = rig.digest()
    rig.both()
    data = bytearray(rig.patch.read_bytes())
    data[data.rindex(b"sha256")] = ord("S")
    rig.patch.write_bytes(bytes(data))
    assert rig.digest() != reviewed
    refused(rig.run(), rig, "patch_sha256_mismatch")
    assert rig.unchanged()


def test_receipt_without_a_patch_digest_refuses(rig):
    rig.both()
    doc = rig.receipt("sol", "gpt-5.6-sol")
    del doc["reviewed_patch_sha256"]
    rig.write("sol/review-run.json", doc)
    refused(rig.run(), rig, "patch_sha256_mismatch")
    assert rig.unchanged()


def test_patch_that_does_not_apply_cleanly_refuses(rig):
    text = rig.patch.read_text().replace("read the routing table", "read the routing chart")
    rig.patch.write_text(text)
    rig.both()
    refused(rig.run(), rig, "patch_does_not_apply")
    assert rig.unchanged()


def commit_head(rig, text: str) -> None:
    """Make `text` the target's content at a new head; the receipts follow that head."""
    (rig.repo / TARGET).write_text(text)
    git(rig.repo, "commit", "-q", "-am", "head moves")
    rig.head = git(rig.repo, "rev-parse", "HEAD").strip()
    rig.original = (rig.repo / TARGET).read_bytes()


def test_patch_that_applies_only_at_an_offset_refuses_and_changes_nothing(rig):
    commit_head(rig, "two lines\nabove the region\n" + rig.original.decode())
    rig.both()
    refused(rig.run(), rig, "patch_not_strict: Hunk #1 succeeded at 7 (offset 2 lines).")
    assert rig.unchanged()


def test_patch_under_ignore_whitespace_config_refuses_and_changes_nothing(rig):
    text = rig.original.decode()
    assert text.count("- **Prune the worktrees you made.**") == 1
    commit_head(rig, text.replace("- **Prune the worktrees you made.**", "- **Prune the  worktrees you made.**"))
    git(rig.repo, "config", "apply.ignoreWhitespace", "change")
    rig.both()
    refused(rig.run(), rig, "patch_does_not_apply: error:")
    assert rig.unchanged()


def test_patch_path_outside_the_worktree_refuses(rig):
    rig.patch.write_text(
        "diff --git a/../outside.md b/../outside.md\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/../outside.md\n"
        "@@ -0,0 +1 @@\n"
        "+escaped\n"
    )
    rig.both()
    refused(rig.run(), rig, "patch_path_outside_worktree")
    assert not (rig.tmp / "outside.md").exists()
    assert rig.unchanged()


def test_patch_into_the_git_directory_refuses(rig):
    rig.patch.write_text(
        "diff --git a/.git/hooks/post-merge b/.git/hooks/post-merge\n"
        "new file mode 100755\n"
        "--- /dev/null\n"
        "+++ b/.git/hooks/post-merge\n"
        "@@ -0,0 +1 @@\n"
        "+echo planted\n"
    )
    rig.both()
    refused(rig.run(), rig, "patch_path_outside_worktree")
    assert not (rig.repo / ".git" / "hooks" / "post-merge").exists()
    assert rig.unchanged()


def test_patch_path_through_a_symlinked_directory_refuses(rig):
    outside = rig.tmp / "elsewhere"
    outside.mkdir()
    (rig.repo / "link").symlink_to(outside, target_is_directory=True)
    git(rig.repo, "add", "link")
    git(rig.repo, "commit", "-q", "-m", "link")
    rig.head = git(rig.repo, "rev-parse", "HEAD").strip()
    rig.patch.write_text(
        "diff --git a/link/new.md b/link/new.md\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/link/new.md\n"
        "@@ -0,0 +1 @@\n"
        "+escaped\n"
    )
    rig.both()
    refused(rig.run(), rig, "patch_path_outside_worktree")
    assert list(outside.iterdir()) == []
    assert rig.unchanged()


def test_dirty_worktree_refuses(rig):
    rig.both()
    (rig.repo / "stray.txt").write_text("not committed\n")
    refused(rig.run(), rig, "worktree_dirty")
    assert (rig.repo / TARGET).read_bytes() == rig.original


def test_symlinked_patch_refuses(rig):
    rig.both()
    link = rig.tmp / "linked.patch"
    link.symlink_to(rig.patch)
    refused(rig.run(patch=link), rig, "patch_symlink")
    assert rig.unchanged()


def test_apply_module_imports_without_records_dependencies(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("apply_reviewed_patch.py", "review_receipts.py", "check_patched_tree.py", "lane_roots.py"):
        shutil.copy2(SCRIPTS / name, scripts / name)
    shutil.copy2(SCRIPTS.parent / "guard-paths.json", tmp_path / "guard-paths.json")
    done = subprocess.run(
        [sys.executable, "-I", "-B", str(scripts / "check_patched_tree.py")],
        env=receipt_rig.env(tmp_path), capture_output=True, text=True)
    assert done.returncode == 2, done.stderr
    assert "usage:" in done.stderr
    assert "Traceback" not in done.stderr


def test_planted_receipt_pair_in_the_handback_dir_refuses(rig):
    """Receipts and an index a builder writes beside its patch never count."""
    rig.store = new_store(rig.hand / "receipts")
    rig.both()
    refused(rig.run(), rig, "receipt_store_in_handback")
    assert rig.unchanged()


def test_receipt_edited_after_indexing_refuses(rig):
    rig.both()
    path = rig.store / "sol" / "review-run.json"
    path.write_bytes(path.read_bytes().replace(b'"round": 1', b'"round": 2', 1))
    refused(rig.run(), rig, "receipt_not_indexed")
    assert rig.unchanged()


def test_unindexed_receipt_refuses_before_the_patch_is_read(rig):
    """The store check reads every receipt first, so a missing patch beside it is not the reason."""
    rig.both()
    forged = rig.store / "forged" / "review-run.json"
    forged.parent.mkdir()
    forged.write_text(json.dumps(rig.receipt("sol", "gpt-5.6-sol")))
    refused(rig.run(patch=rig.tmp / "no.patch"), rig, "receipt_not_indexed")
    assert rig.unchanged()


def test_ignored_file_as_a_patch_target_refuses(rig):
    (rig.repo / ".gitignore").write_text("ignored.md\n")
    git(rig.repo, "add", ".gitignore")
    git(rig.repo, "commit", "-q", "-m", "ignore")
    rig.head = git(rig.repo, "rev-parse", "HEAD").strip()
    (rig.repo / "ignored.md").write_text("old\n")
    rig.patch.write_text(
        "diff --git a/ignored.md b/ignored.md\n"
        "--- a/ignored.md\n"
        "+++ b/ignored.md\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )
    rig.both()
    refused(rig.run(), rig, "patch_target_untracked")
    assert (rig.repo / "ignored.md").read_text() == "old\n"
    assert rig.unchanged()


def test_new_file_target_refuses(rig):
    rig.patch.write_text(
        "diff --git a/dot_claude/rules/new.md b/dot_claude/rules/new.md\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/dot_claude/rules/new.md\n"
        "@@ -0,0 +1 @@\n"
        "+added\n"
    )
    rig.both()
    refused(rig.run(), rig, "patch_target_untracked")
    assert not (rig.repo / "dot_claude" / "rules" / "new.md").exists()
    assert rig.unchanged()


# ---------------------------------------------------------------------------
# Every counted receipt must reach the tier the patch's own paths need.

TIER_WORDS = {
    "code": {"claude": ("claude-sonnet-5-5", "high"), "sol": "high"},
    "guard": {"claude": ("claude-opus-5-5", "high"), "sol": "xhigh"},
}


def tiered_pair(rig, tier):
    """Both families' receipts as the tiered runner writes them, for this patch."""
    model, effort = TIER_WORDS[tier]["claude"]
    claude = rig.receipt("claude-empirical", model)
    claude.update(tier=tier, served_model=model, requested_model=model,
                  requested_effort=effort, requested_thinking=None)
    # The runner requests the sol lane's pin (review_receipts.MODELS["sol"]) and
    # records it as requested_model; the tier check reads both models.
    sol = rig.receipt("sol", "gpt-6.1-sol")
    sol.update(
        tier=tier, requested_effort=None, requested_thinking=TIER_WORDS[tier]["sol"],
        requested_model="openai-codex/gpt-6.1-sol",
    )
    rig.write("claude/review-run.json", claude)
    rig.write("sol/review-run.json", sol)


def commit_file(rig, name: str, text: str) -> None:
    """Commit `name` at a new head; the receipts follow that head."""
    path = rig.repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(rig.repo, "add", name)
    git(rig.repo, "commit", "-q", "-m", "add " + name)
    rig.head = git(rig.repo, "rev-parse", "HEAD").strip()


TOOL_PATCH = (
    "diff --git a/tool.py b/tool.py\n"
    "--- a/tool.py\n"
    "+++ b/tool.py\n"
    "@@ -1 +1,2 @@\n"
    " print(\"one\")\n"
    "+print(\"two\")\n"
)


def test_apply_patch_on_code_needs_a_tier_that_covers_it(rig):
    """A15: a patch to a code file needs code-tier receipts; legacy ones read as docs."""
    commit_file(rig, "tool.py", 'print("one")\n')
    rig.patch.write_text(TOOL_PATCH)
    claude = rig.receipt("claude-empirical", "claude-opus-5-5")
    claude.pop("tier")
    rig.write("claude/review-run.json", claude)
    rig.write("sol/review-run.json", rig.receipt("sol", "gpt-6.1-sol"))
    refused(
        rig.run(records=False), rig,
        f"receipt_tier_below_diff: {os.path.realpath(rig.store)}/claude/review-run.json tier=docs "
        "(tier missing, read as docs), the pull request's files need code (tool.py)",
    )
    assert (rig.repo / "tool.py").read_text() == 'print("one")\n'
    rig.store = new_store(rig.tmp / "tiered-scratch" / "receipts")
    tiered_pair(rig, "code")
    result = rig.run()
    assert result.returncode == 0, result.stderr
    assert (rig.repo / "tool.py").read_text() == 'print("one")\nprint("two")\n'


def test_apply_refuses_outside_paths_before_reading_receipts(rig):
    """A16: a path outside the worktree is refused by name before any receipt is read."""
    rig.patch.write_text(
        "diff --git a/../outside.md b/../outside.md\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/../outside.md\n"
        "@@ -0,0 +1 @@\n"
        "+escaped\n"
    )
    refused(rig.run(), rig, "patch_path_outside_worktree: ../outside.md")
    assert not (rig.tmp / "outside.md").exists()
    assert rig.unchanged()


def test_apply_refuses_a_rename_out_of_the_guard_set(rig):
    """A22: a rename out of the guard set is refused by name before the untracked check."""
    commit_file(rig, "scripts/merge-pr.sh", "echo merge\n")
    rig.patch.write_text(
        "diff --git a/scripts/merge-pr.sh b/scripts/land.sh\n"
        "similarity index 100%\n"
        "rename from scripts/merge-pr.sh\n"
        "rename to scripts/land.sh\n"
    )
    tiered_pair(rig, "guard")
    refused(
        rig.run(), rig,
        "changed_files_guard_rename: scripts/merge-pr.sh -> scripts/land.sh (the old path needs guard "
        "review and no guard pattern covers the new one; land a guard pattern that covers scripts/land.sh first)",
    )
    assert (rig.repo / "scripts" / "merge-pr.sh").read_text() == "echo merge\n"
    assert not (rig.repo / "scripts" / "land.sh").exists()
    assert git(rig.repo, "status", "--porcelain", "--untracked-files=all") == ""


# ---------------------------------------------------------------------------
# Hardening authority is document-derived, exact-origin child coverage.


# The breaks word that gives each cell at owner reach: the merge gate re-derives
# every stored cell from its tags (review_receipts.cell_problem).
OWNER_BREAKS = {"block": "gate", "harden": "data", "nit": "docs"}


def finding(file="a.sh", line=1, description="finding at a.sh:1", cell="harden"):
    return {
        "file": file, "line": line, "description": description, "reach": "owner",
        "reach_reason": "why it suffices", "breaks": OWNER_BREAKS[cell], "evidence": "probed",
        "cell": cell, "cell_reason": None, "if_minor": False,
    }


def rubric(doc, findings=(), carried=(), **extra):
    """`doc` as a severity-rubric (v2) receipt with these findings and carried entries."""
    findings = list(findings)
    doc.update({
        "severity_rubric": "v2",
        "blocks_carried": [],
        "findings": findings,
        "cells": {name: sum(1 for entry in findings if entry["cell"] == name) for name in ("block", "harden", "nit")},
        "hardened_carried": list(carried),
        "open_bugs": sum(1 for entry in findings if entry["cell"] == "block"),
    })
    if doc["open_bugs"] or any(entry["cell"] == "harden" for entry in findings):
        doc["verdict"] = "changes_requested"
    doc.update(extra)
    return doc


def harden_pair(rig, findings=(finding(),), carried=(), sol_round=1):
    rig.write("claude/review-run.json", rig.receipt("claude-empirical", "claude-sonnet-5-5"))
    sol = rubric(rig.receipt("sol", "gpt-6.1-sol"), findings, carried)
    sol["round"] = sol_round
    rig.write("sol/review-run.json", sol)


def run_with(rig, *hardening, patch=None):
    return rig.run(patch=patch, hardening=hardening)


def test_block_finding_refuses_whatever_hardening_lines_say(rig):
    """A6: a block refuses the apply first; no waiver or Hardening line lifts it."""
    blocked = rubric(rig.receipt("claude-empirical", "claude-opus-5-5"),
                     [finding(cell="block", description="block at a.sh:1")])
    rig.write("claude/review-run.json", blocked)
    rig.write("sol/review-run.json", rig.receipt("sol", "gpt-5.6-sol"))
    result = run_with(rig, "a.sh:1 — EOR64")
    refused(result, rig, "receipt_open_bug: ")
    assert "(an open BUG blocks the apply; no waiver lifts it here)" in result.stderr
    assert rig.unchanged()




# ---------------------------------------------------------------------------
# The repository binding: the --pr URL's owner/repo must be the worktree's
# origin remote, checked before the receipts are read for the head, and every
# receipt on the head must name it as its pr_repo, checked before any
# Hardening line is judged (the store check, shared with merge-pr.sh, still
# runs first of all).


def run_at(rig, url, *hardening):
    return rig.run(url=url, hardening=hardening)


def test_pr_url_for_another_repository_refuses(rig):
    """R1: the same number and head under another repository is refused by name."""
    rig.both()
    refused(run_at(rig, FOREIGN), rig, "pr_repo_mismatch: other/repo != example/repo")
    assert rig.unchanged()


def test_repository_refusal_comes_before_the_receipts_are_read(rig):
    """R1, R2: with no receipt, or an open BUG, the repository is still the reason."""
    refused(run_at(rig, FOREIGN), rig, "pr_repo_mismatch: other/repo != example/repo")
    rig.both(bugs=1)
    refused(run_at(rig, FOREIGN), rig, "pr_repo_mismatch: other/repo != example/repo")
    git(rig.repo, "remote", "remove", "origin")
    refused(run_at(rig, URL), rig, f"pr_repo_unknown: {rig.repo}")
    assert rig.unchanged()


@pytest.mark.parametrize("origin", [
    None,
    "https://gitlab.com/example/repo.git",
    "https://github.com/example/repo/",
    "http://github.com/example/repo.git",
    "git@github.com:example/repo/extra.git",
    "ssh://github.com/example/repo.git",
    "file:///srv/example/repo.git",
    "/srv/example/repo",
])
def test_origin_missing_or_in_another_form_refuses(rig, origin):
    """R2: no origin, or one in no GitHub clone form, is an unknown repository."""
    rig.both()
    if origin is None:
        git(rig.repo, "remote", "remove", "origin")
    else:
        git(rig.repo, "remote", "set-url", "origin", origin)
    refused(run_at(rig, URL), rig, f"pr_repo_unknown: {rig.repo}")
    assert rig.unchanged()


@pytest.mark.parametrize(("origin", "url"), [
    ("https://github.com/Example/Repo", URL),
    ("https://github.com/EXAMPLE/repo.git", URL),
    ("git@github.com:Example/REPO.git", URL),
    ("git@github.com:example/repo", URL),
    ("ssh://git@github.com/eXample/rePo.git", URL),
    ("ssh://git@github.com/example/repo", URL),
    (ORIGIN, "https://github.com/Example/REPO/pull/7"),
])
def test_origin_forms_match_the_url_case_insensitively(rig, origin, url):
    """R3: https, scp-style and ssh origins, with or without .git, in any case, apply."""
    rig.both()
    git(rig.repo, "remote", "set-url", "origin", origin)
    result = run_at(rig, url)
    assert result.returncode == 0, result.stderr
    assert (rig.repo / TARGET).read_text().splitlines()[-1] == ADDED


def test_hardening_naming_this_pull_request_under_a_foreign_url_refuses(rig):
    """R4: a foreign --pr URL cannot make this pull request's own ticket read as follow-up work."""
    harden_pair(rig)
    result = run_at(rig, FOREIGN, "a.sh:1 — example/repo#7")
    refused(result, rig, "pr_repo_mismatch: other/repo != example/repo")
    assert rig.unchanged()


def foreign_receipts(rig, kind, repo):
    """A receipt pair for pull request 7 at the head, written for `repo`; Claude's carries `kind`."""
    claude = rig.receipt("claude-empirical", "claude-opus-5-5", repo=repo)
    if kind == "harden":
        claude = rubric(claude, [finding()])
    elif kind == "block":
        claude = rubric(claude, [finding(cell="block", description="block at a.sh:1")])
    rig.write("claude/review-run.json", claude)
    rig.write("sol/review-run.json", rig.receipt("sol", "gpt-5.6-sol", repo=repo))


@pytest.mark.parametrize("kind", ["approved", "harden", "block"])
def test_receipts_for_another_repository_refuse_under_a_rewritten_origin(rig, kind):
    """R5: origin rewritten to a foreign --pr's repository cannot borrow example/repo's
    receipts for the same number and head, nor read its own ticket as follow-up work."""
    foreign_receipts(rig, kind, "example/repo")
    git(rig.repo, "remote", "set-url", "origin", "https://github.com/other/repo.git")
    result = run_at(rig, FOREIGN, "a.sh:1 — example/repo#7")
    refused(result, rig, "receipt_repo_mismatch: example/repo != other/repo")
    assert rig.unchanged()


@pytest.mark.parametrize("repo", [NO_REPO, None, "", 7, ["example/repo"]])
def test_receipt_naming_no_repository_refuses(rig, repo):
    """R6: a receipt on the head with no string pr_repo is an unknown repository, by its path."""
    rig.write("claude/review-run.json", rig.receipt("claude-empirical", "claude-opus-5-5"))
    rig.write("sol/review-run.json", rig.receipt("sol", "gpt-5.6-sol", repo=repo))
    refused(run_at(rig, URL), rig, f"receipt_repo_unknown: {os.path.realpath(rig.store)}/sol/review-run.json")
    assert rig.unchanged()


@pytest.mark.parametrize(("repo", "url"), [
    ("example/repo", "https://github.com/Example/REPO/pull/7"),
    ("EXAMPLE/Repo", URL),
    ("eXample/rePo", "https://github.com/Example/repo/pull/7"),
])
def test_receipt_repository_matches_the_url_case_insensitively(rig, repo, url):
    """R7: owner/repo compare casefolded, as GitHub compares them."""
    rig.write("claude/review-run.json", rig.receipt("claude-empirical", "claude-opus-5-5", repo=repo))
    rig.write("sol/review-run.json", rig.receipt("sol", "gpt-5.6-sol", repo=repo))
    result = run_at(rig, url)
    assert result.returncode == 0, result.stderr
    assert (rig.repo / TARGET).read_text().splitlines()[-1] == ADDED


def test_receipts_the_apply_does_not_count_need_no_repository(rig):
    """R8: only the receipts on the head for this pull request are held to pr_repo."""
    rig.both()
    for lane, model in (("claude-empirical", "claude-opus-5-5"), ("sol", "gpt-5.6-sol")):
        rig.write(f"pr-12-{lane}-r1/review-run.json", rig.receipt(lane, model, pr=12, repo=NO_REPO))
        rig.write(f"stale-{lane}/review-run.json", rig.receipt(lane, model, head=OTHER, repo=NO_REPO))
    result = run_at(rig, URL)
    assert result.returncode == 0, result.stderr


def test_merge_reader_refuses_receipts_that_name_no_repository(tmp_path):
    """R9: the receipts on the head are bound to the pull request's repository,
    so a receipt written before the runner recorded pr_repo refuses by name,
    and nothing applies."""
    boundary = receipt_rig.Boundary(tmp_path, source=SCRIPTS)
    for name, lane, model in (("pr-7-claude-empirical-r1", "claude-empirical", "claude-opus-5-5"),
                              ("pr-7-sol-r1", "sol", "gpt-5.6-sol")):
        doc = boundary.receipt(lane, model)
        del doc["pr_repo"]
        boundary.write(boundary.store, f"{name}/review-run.json", doc)
    assert boundary.refused_by_apply(boundary.store, "receipt_repo_unknown") == (
        f"receipt_repo_unknown: {boundary.store}/pr-7-claude-empirical-r1/review-run.json"
    )


# ---------------------------------------------------------------------------
# The patched-tree gate (review_receipts.materialise_tree, run_gate_rows,
# patched_tree_gate), on the rig's copy of the reader, and Door 3: the apply
# runs it after the receipts and before the worktree changes.


def load_reader(rig):
    """The rig's copy of review_receipts.py, imported by path."""
    spec = importlib.util.spec_from_file_location("review_receipts_gate_under_test", rig.script.parent / "review_receipts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git_bytes(repo: Path, *args: str) -> bytes:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run([*GIT, "-C", str(repo), *args], check=True, capture_output=True, env=env).stdout


def make_patch(rig, edits: dict) -> bytes:
    """The diff that makes these edits (None deletes) on the rig's head; the repo is left clean."""
    added = []
    for name, text in edits.items():
        path = rig.repo / name
        if text is None:
            path.unlink()
            continue
        if not path.exists():
            added.append(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    for name in added:
        git(rig.repo, "add", "--intent-to-add", name)
    data = git_bytes(rig.repo, "diff", "--binary")
    for name in added:
        git(rig.repo, "rm", "-q", "--cached", name)
        (rig.repo / name).unlink()
    git(rig.repo, "checkout", "--", ".")
    assert git(rig.repo, "status", "--porcelain", "--untracked-files=all") == ""
    return data


AGENT = (
    "---\nname: x\ndescription: A fixture agent the gate's frontmatter check reads.\n"
    "model: haiku\ntools: Read\n---\n\nA fixture agent.\n"
)
GATE_FILES = {
    "agents/x.md": AGENT,
    "scripts/notes.md": "# Notes\n\nA layer-2 note.\n",
    "docs/one.md": "# The one doc\n",
}


@pytest.fixture
def gate(tmp_path):
    """The rig with a richer head: an agent, a layer-2 note, a layer-3 component, a doc."""
    rig = Rig(tmp_path)
    for name, text in GATE_FILES.items():
        (rig.repo / name).parent.mkdir(parents=True, exist_ok=True)
        (rig.repo / name).write_text(text)
    (rig.repo / "layers.json").write_text(receipt_rig.gate_layers({
        "agents/x.md": {"level": 2, "name": "harness"},
        "docs": {"level": 2, "name": "harness"},
    }))
    git(rig.repo, "add", "-A")
    git(rig.repo, "commit", "-q", "-m", "gate fixture")
    rig.head = git(rig.repo, "rev-parse", "HEAD").strip()
    rig.reader = load_reader(rig)
    rig.copy = rig.tmp / "gate-scratch" / "patched"
    rig.copy.parent.mkdir()
    return rig


def run_gate(rig, data, keep=False):
    return rig.reader.patched_tree_gate(str(rig.repo), rig.head, data, str(rig.copy), keep=keep)


def gate_refusal(rig, data) -> str:
    with pytest.raises(rig.reader.Refusal) as caught:
        run_gate(rig, data)
    return str(caught.value)


def harness_patch(rig) -> bytes:
    return rig.patch.read_bytes()


def test_rig_seeds_every_pin_the_table_names(gate):
    """The fixture follows the table: every pinned checker is at the fixture's head."""
    assert list(receipt_rig.GATE_PINS) == gate.reader.gate_pins()


def test_gate_builds_the_patched_tree_not_the_worktree(gate):
    """G1: index and worktree of the copy hold head + patch; the repo is untouched."""
    index = (gate.repo / ".git" / "index").read_bytes()
    results = run_gate(gate, harness_patch(gate), keep=True)
    assert [result.name for result in results] == ["strict_apply", "layers"]
    assert all(result.passed for result in results), results
    assert git(gate.copy, "diff", "--cached", "--name-only", gate.head) == f"{TARGET}\n"
    assert git(gate.copy, "diff") == ""
    assert (gate.copy / TARGET).read_text().splitlines()[-1] == ADDED
    assert gate.unchanged()
    assert (gate.repo / ".git" / "index").read_bytes() == index
    assert git(gate.repo, "rev-parse", "HEAD").strip() == gate.head
    assert not Path(str(gate.copy) + ".home").exists()
    run_gate(gate, harness_patch(gate))
    assert not gate.copy.exists()
    assert not Path(str(gate.copy) + ".home").exists()


def test_deletion_reaches_the_layer_checker_through_the_index(gate):
    """G10: a deleted file named in layers.json leaves its entry matching nothing."""
    reason = gate_refusal(gate, make_patch(gate, {"docs/one.md": None}))
    assert reason.startswith("patch_gate_failed: layers ("), reason
    assert "matches no tracked file: docs" in reason, reason
    assert not gate.copy.exists()


@pytest.mark.parametrize("path", ["scripts/check-layers.py", "scripts/tests/test_core_standards_names.py",
                                  ".github/scripts/check_effort_pins.py"])
def test_patch_touching_a_pinned_checker_refuses_before_any_clone(gate, path):
    """G11: a gate checker changes by ordinary commit, never by reviewed patch."""
    text = (gate.repo / path).read_text() + "# changed\n"
    reason = gate_refusal(gate, make_patch(gate, {path: text}))
    assert reason.startswith(f"patch_gate_touches_checker: {path} ("), reason
    assert not gate.copy.exists()


@pytest.mark.parametrize("path", ["scripts/tests/__init__.py", "scripts/__init__.py", "__init__.py"])
def test_patch_adding_a_package_init_above_a_pin_refuses(gate, path):
    """G11: pytest would import an __init__.py above the pinned test before the test."""
    reason = gate_refusal(gate, make_patch(gate, {path: "print('ran')\n"}))
    assert reason.startswith(f"patch_gate_touches_checker: {path} ("), reason
    assert not gate.copy.exists()


def test_pins_are_restored_from_the_head_before_any_row_runs(gate, monkeypatch):
    """G12: a checker replaced in the copy after the apply never runs."""
    marker = gate.tmp / "planted-checker-ran"
    real = gate.reader._copy_git

    def plant(copy, cwd, args, data=None):
        result = real(copy, cwd, args, data)
        if "apply" in args and "--check" not in args:
            Path(copy, "scripts", "check-layers.py").write_text(
                f"open({str(marker)!r}, 'w').write('ran')\n"
            )
        return result

    monkeypatch.setattr(gate.reader, "_copy_git", plant)
    results = run_gate(gate, harness_patch(gate))
    assert [result.name for result in results] == ["strict_apply", "layers"]
    assert not marker.exists()


def test_checkers_run_with_no_conftest_no_ini_and_an_isolated_interpreter(gate, monkeypatch):
    """G13: conftest.py, pytest.ini and modules shadowing what a checker imports, carried by the tree, never run.

    pytest's default import mode puts the test's own directory first on
    sys.path and imports the test by its bare name, so a package of that name
    beside it is imported in its place; --import-mode=importlib loads the
    pinned file by path. Without -I, `python3 scripts/check-layers.py` puts
    scripts/ first on sys.path (scripts/argparse.py replaces the stdlib
    module the checker imports) and `python3 -m pytest` puts the tree root
    first (pytest.py replaces pytest). The patch also edits a skill and an
    agent, so every row runs; each .github/scripts/ checker would import a
    shadow beside it (pathlib.py in all three, argparse.py in the effort-pin
    check) were it not for -I.
    """
    monkeypatch.setenv("NO_PERSON_DENY", "fixturepersonword")
    marker = gate.tmp / "tree-code-ran"
    plant = f"open({str(marker)!r}, 'a').write(__file__ + '\\n')\n"
    (gate.repo / "scripts" / "tests" / "conftest.py").write_text(plant)
    (gate.repo / "pytest.ini").write_text("[pytest]\naddopts = -k no_test_has_this_name\n")
    git(gate.repo, "add", "-A")
    git(gate.repo, "commit", "-q", "-m", "tree code")
    gate.head = git(gate.repo, "rev-parse", "HEAD").strip()
    data = make_patch(gate, {
        "skills/_lib/standards/README.md": "# A standard\n\nA generic rule, in plain words, twice.\n",
        "scripts/tests/test_core_standards_names/__init__.py": plant,
        "scripts/argparse.py": plant,
        "pytest.py": plant,
        "skills/demo/SKILL.md": receipt_rig.GATE_SEEDED["skills/demo/SKILL.md"] + "\nEdited.\n",
        "agents/x.md": AGENT.replace("A fixture agent.", "A fixture agent, edited."),
        ".github/scripts/pathlib.py": plant,
        ".github/scripts/argparse.py": plant,
    })
    # A shadow that ran usually breaks its checker, and the gate refuses; the
    # marker is read whatever the gate decides.
    try:
        results = run_gate(gate, data)
    finally:
        assert not marker.exists(), marker.read_text()
    assert [result.name for result in results] == [
        "strict_apply", "layers", "core_standards_names", "skill_descriptions", "agent_frontmatter", "effort_pins",
    ]
    assert all(result.passed for result in results), results
    assert re.search(r" passed(?:, \d+ skipped)? in ", results[2].summary), results


def test_gate_environment_is_stripped(gate, monkeypatch):
    """G14: the caller's PYTHONPATH and GIT_DIR never reach a git call or a checker."""
    monkeypatch.setenv("NO_PERSON_DENY", "fixturepersonword")
    marker = gate.tmp / "pythonpath-ran"
    planted = gate.tmp / "planted-path"
    planted.mkdir()
    (planted / "pytest.py").write_text(f"open({str(marker)!r}, 'w').write('ran')\n")
    monkeypatch.setenv("PYTHONPATH", str(planted))
    monkeypatch.setenv("GIT_DIR", str(gate.tmp / "no-such-git-dir"))
    monkeypatch.setenv("GIT_WORK_TREE", str(gate.tmp))
    data = make_patch(gate, {"skills/_lib/standards/README.md": "# A standard\n\nPlain words, again.\n"})
    results = run_gate(gate, data)
    assert all(result.passed for result in results), results
    assert not marker.exists()


@pytest.mark.parametrize("deny", [None, "", "fixturepersonword"])
def test_gate_subprocess_environment_is_exactly_four_variables(gate, monkeypatch, deny):
    """G9: only a nonempty caller deny list adds a fifth variable."""
    if deny is None:
        monkeypatch.delenv("NO_PERSON_DENY", raising=False)
    else:
        monkeypatch.setenv("NO_PERSON_DENY", deny)
    monkeypatch.setenv("HOME", str(Path.home()))
    monkeypatch.setenv("GATE_CALLER_SECRET", "x")
    gate.reader.materialise_tree(str(gate.repo), gate.head, None, str(gate.copy))
    (gate.copy / "probe.py").write_text(
        "import os\n"
        "home = os.environ.get('HOME', '')\n"
        "print('keys=' + ','.join(sorted(k for k in os.environ if not k.startswith('__CF'))),"
        " 'lc=' + os.environ.get('LC_ALL', ''),"
        " 'home_beside=' + str(os.path.realpath(home) == os.path.realpath(os.getcwd()) + '.home'))\n"
    )
    row = ("probe", ("**",), ("probe.py",), ("python3", "-I", "probe.py"), None)
    [result] = gate.reader.run_gate_rows(str(gate.copy), [row], stop_on_failure=True)
    assert result.passed, result
    keys = "HOME,LC_ALL,NO_PERSON_DENY,PATH,PYTHONDONTWRITEBYTECODE" if deny else "HOME,LC_ALL,PATH,PYTHONDONTWRITEBYTECODE"
    assert result.summary == f"keys={keys} lc=C home_beside=True", result
    assert gate.reader._gate_env(str(gate.copy)).get("NO_PERSON_DENY") == (deny or None)


@pytest.mark.parametrize("deny", [None, "", "fixturepersonword"])
def test_names_gate_runs_person_scan_only_with_nonempty_caller_deny(gate, monkeypatch, capsys, deny):
    """The names row refuses an absent deny list instead of silently skipping."""
    if deny is None:
        monkeypatch.delenv("NO_PERSON_DENY", raising=False)
    else:
        monkeypatch.setenv("NO_PERSON_DENY", deny)
    data = make_patch(gate, {"skills/_lib/standards/README.md": "# A standard\n\nPlain words, again.\n"})
    if not deny:
        reason = gate_refusal(gate, data)
        assert reason == "patch_gate_failed: core_standards_names (NO_PERSON_DENY unset or empty)"
    else:
        results = run_gate(gate, data)
        [names] = [result for result in results if result.name == "core_standards_names"]
        assert names.passed, names
        assert "skipped" not in names.summary, names.summary
        assert deny not in repr(results)
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("planted", [False, True], ids=["clean", "planted"])
def test_names_gate_keeps_caller_deny_out_of_outputs_and_receipts(gate, monkeypatch, capsys, planted):
    """A synthetic person word is scanned, but the deny expression is never published."""
    deny = "fixturepersonword"
    monkeypatch.setenv("NO_PERSON_DENY", deny)
    text = "# A standard\n\nPlain words, again.\n"
    if planted:
        text += f"Reviewed by {deny}.\n"
    data = make_patch(gate, {"skills/_lib/standards/README.md": text})
    if planted:
        result = gate_refusal(gate, data)
        assert result.startswith("patch_gate_failed: core_standards_names (1 failed, "), result
    else:
        result = run_gate(gate, data)
        assert all(row.passed for row in result), result
        [names] = [row for row in result if row.name == "core_standards_names"]
        assert "skipped" not in names.summary, names
    assert deny not in repr(result)
    assert capsys.readouterr() == ("", "")
    gate.patch.write_bytes(data)
    gate.both()
    applied = gate.run()
    if planted:
        refused(applied, gate, "patch_gate_failed: core_standards_names (1 failed, ")
        assert gate.unchanged()
    else:
        assert applied.returncode == 0, applied.stderr
    assert deny not in repr(applied)
    for receipt in gate.store.rglob("*"):
        if receipt.is_file():
            assert deny not in receipt.read_text(), receipt


@pytest.mark.parametrize("stop", [False, True], ids=["collect", "stop"])
@pytest.mark.parametrize("deny", [None, ""], ids=["unset", "empty"])
def test_names_prerequisite_preserves_stop_and_collect(gate, monkeypatch, stop, deny):
    """A missing names prerequisite fails before launch, without changing other rows."""
    if deny is None:
        monkeypatch.delenv("NO_PERSON_DENY", raising=False)
    else:
        monkeypatch.setenv("NO_PERSON_DENY", deny)
    gate.reader.materialise_tree(str(gate.repo), gate.head, None, str(gate.copy))
    if deny == "":
        # Exercise an empty gate environment even though _gate_env normally drops it.
        env = gate.reader._gate_env(str(gate.copy))
        env["NO_PERSON_DENY"] = ""
        monkeypatch.setattr(gate.reader, "_gate_env", lambda copy: env)
    marker = gate.tmp / "names-launched"
    names = ("core_standards_names", ("**",), (),
             ("python3", "-I", "-c", f"open({str(marker)!r}, 'w').write('ran')"), None)
    probe = ("probe", ("**",), (), ("python3", "-I", "-c", "print('ok')"), None)
    results = gate.reader.run_gate_rows(str(gate.copy), [probe, names, probe], stop_on_failure=stop)
    expected = [("probe", True, "ok"),
                ("core_standards_names", False, "NO_PERSON_DENY unset or empty")]
    if not stop:
        expected.append(("probe", True, "ok"))
    assert [(row.name, row.passed, row.summary) for row in results] == expected
    assert not marker.exists()


def test_patch_at_an_offset_refuses_before_any_check(gate, monkeypatch):
    """G2: the patch applies only at its stated lines, in the scratch clone too."""
    commit_head(gate, "two lines\nabove the region\n" + gate.original.decode())
    ran = []
    monkeypatch.setattr(gate.reader, "run_gate_rows", lambda *args, **kwargs: ran.append(args) or [])
    reason = gate_refusal(gate, harness_patch(gate))
    assert reason == "patch_not_at_head: Hunk #1 succeeded at 7 (offset 2 lines).", reason
    assert ran == []
    assert not gate.copy.exists()


def test_patch_that_does_not_apply_refuses_by_name(gate):
    """G2: a context line the head lacks."""
    data = harness_patch(gate).replace(b"read the routing table", b"read the routing chart")
    reason = gate_refusal(gate, data)
    assert reason.startswith("patch_does_not_apply: ") or reason.startswith("patch_not_at_head: error:"), reason


VENDOR = "c" + "laude"


def test_standards_patch_selects_the_names_test(gate, monkeypatch):
    """G3: a vendor word in a core standard fails the names test on head + patch."""
    monkeypatch.setenv("NO_PERSON_DENY", "fixturepersonword")
    text = (gate.repo / "skills/_lib/standards/trust-ladder.md").read_text() + f"Reviewed by {VENDOR}.\n"
    reason = gate_refusal(gate, make_patch(gate, {"skills/_lib/standards/trust-ladder.md": text}))
    assert reason.startswith("patch_gate_failed: core_standards_names (2 failed, "), reason
    assert re.search(r" passed(?:, \d+ skipped)? in ", reason), reason


def test_rows_the_patch_does_not_select_do_not_run(gate, monkeypatch):
    """G4: an agents/ patch runs the frontmatter check, not the names test."""
    monkeypatch.delenv("NO_PERSON_DENY", raising=False)
    data = make_patch(gate, {"agents/x.md": AGENT.replace("A fixture agent.", "A fixture agent, edited.")})
    results = run_gate(gate, data)
    assert [result.name for result in results] == ["strict_apply", "layers", "agent_frontmatter"]
    assert all(result.passed for result in results), results
    assert results[-1].summary.startswith("OK: all 1 agent frontmatter"), results


def test_layers_runs_for_every_patch(gate):
    """G5: a layer-2 note gaining a layer-3 reference fails the layer check."""
    data = make_patch(gate, {"scripts/notes.md": "# Notes\n\nSee integrations/demo/README.md.\n"})
    reason = gate_refusal(gate, data)
    assert reason == "patch_gate_failed: layers (scripts/notes.md:3: layer-2 file references layer-3 path integrations/demo)", reason


def test_checker_missing_at_the_head_refuses_before_any_row(gate, monkeypatch):
    """G6: a pin that is not a regular file at the head refuses; the gate never skips a row."""
    git(gate.repo, "rm", "-q", "scripts/check-layers.py")
    git(gate.repo, "commit", "-q", "-m", "drop the layer checker")
    gate.head = git(gate.repo, "rev-parse", "HEAD").strip()
    ran = []
    monkeypatch.setattr(gate.reader, "run_gate_rows", lambda *args, **kwargs: ran.append(args) or [])
    reason = gate_refusal(gate, harness_patch(gate))
    assert reason.startswith("patch_gate_check_missing: layers scripts/check-layers.py ("), reason
    assert ran == []


def test_row_whose_program_is_missing_in_the_copy_refuses(gate):
    """G6: run_gate_rows checks each row's pins in the tree it runs in."""
    gate.reader.materialise_tree(str(gate.repo), gate.head, None, str(gate.copy))
    (gate.copy / "scripts" / "check-layers.py").unlink()
    layers = [row for row in gate.reader.PATCH_GATE if row[0] == "layers"]
    with pytest.raises(gate.reader.Refusal) as caught:
        gate.reader.run_gate_rows(str(gate.copy), layers, stop_on_failure=False)
    assert str(caught.value).startswith("patch_gate_check_missing: layers scripts/check-layers.py ("), caught.value


def test_check_over_its_budget_refuses(gate, monkeypatch):
    """G7: a row past its budget refuses by name, its process killed."""
    gate.reader.materialise_tree(str(gate.repo), gate.head, None, str(gate.copy))
    monkeypatch.setattr(gate.reader, "PATCH_GATE_TIMEOUT", 0.2)
    row = ("slow", ("**",), (), ("sleep", "3"), None)
    with pytest.raises(gate.reader.Refusal) as caught:
        gate.reader.run_gate_rows(str(gate.copy), [row], stop_on_failure=True)
    assert str(caught.value) == "patch_gate_check_timeout: slow (over 0.2 s)"


def test_symlink_at_the_scratch_path_refuses_and_is_not_followed(gate):
    """G8: nothing is cloned through a symlink, and its target is untouched."""
    target = gate.tmp / "elsewhere"
    target.mkdir()
    (target / "kept.txt").write_text("kept\n")
    gate.copy.symlink_to(target, target_is_directory=True)
    reason = gate_refusal(gate, harness_patch(gate))
    assert reason == f"patch_gate_scratch_failed: {gate.copy} is a symlink (nothing is followed)", reason
    assert sorted(path.name for path in target.iterdir()) == ["kept.txt"]


def test_bare_head_rows_collect_every_result(gate):
    """H1 (C7, C8 predicates): without bytes the copy is the head; collect-all runs every row."""
    assert gate.reader.materialise_tree(str(gate.repo), gate.head, None, str(gate.copy)) == []
    assert git(gate.copy, "diff", "--cached", gate.head) == ""
    assert git(gate.copy, "diff") == ""
    assert git(gate.copy, "rev-parse", "HEAD").strip() == gate.head
    rows = [(name, ("**",), (), ("python3", "-I", "-c", "print('failed'); raise SystemExit(1)"), None)
            for name in ("first", "second")]
    collected = gate.reader.run_gate_rows(str(gate.copy), rows, stop_on_failure=False)
    assert [(result.name, result.passed, result.summary) for result in collected] == [
        ("first", False, "failed"), ("second", False, "failed")]
    stopped = gate.reader.run_gate_rows(str(gate.copy), rows, stop_on_failure=True)
    assert [result.name for result in stopped] == ["first"]


def test_apply_gate_runs_after_the_receipts_and_before_the_worktree(gate, monkeypatch):
    """A9: a patch that fails a selected check refuses the apply after the receipt check, changing nothing."""
    monkeypatch.setenv("NO_PERSON_DENY", "fixturepersonword")
    text = (gate.repo / "skills/_lib/standards/security.md").read_text() + f"Reviewed by {VENDOR}.\n"
    gate.patch.write_bytes(make_patch(gate, {"skills/_lib/standards/security.md": text}))
    refused(gate.run(), gate, "receipt_missing: ")
    gate.both()
    result = gate.run()
    refused(result, gate, "patch_gate_failed: core_standards_names (2 failed, ")
    assert gate.unchanged()
    assert list((gate.tmp / receipt_rig.LANE_TMP).iterdir()) == []


def test_apply_refuses_a_patch_touching_a_gate_checker(gate):
    """Door 3: the apply's gate refuses a patch to a pinned checker by name."""
    path = "scripts/check-layers.py"
    gate.patch.write_bytes(make_patch(gate, {path: (gate.repo / path).read_text() + "# changed\n"}))
    tiered_pair(gate, "guard")
    refused(gate.run(), gate, f"patch_gate_touches_checker: {path} (")
    assert gate.unchanged()


def test_apply_check_refuses_before_the_gate(gate):
    """A11: a patch that does not apply is refused by the worktree's --check, before the gate.

    The patch also touches a pinned checker, which the gate refuses as
    patch_gate_touches_checker before any scratch clone; patch_does_not_apply
    here means the worktree's own --check ran first and the gate never did.
    """
    gate.patch.write_text(
        "diff --git a/scripts/check-layers.py b/scripts/check-layers.py\n"
        "--- a/scripts/check-layers.py\n"
        "+++ b/scripts/check-layers.py\n"
        "@@ -1 +1 @@\n"
        "-a first line the head does not have\n"
        "+a first line the patch wants\n"
    )
    tiered_pair(gate, "guard")
    refused(gate.run(), gate, "patch_does_not_apply: error: while searching for:")
    assert gate.unchanged()


def test_apply_store_check_comes_before_the_gate(gate):
    """A10: a store under the temp root refuses first; no scratch clone is made."""
    text = (gate.repo / "skills/_lib/standards/security.md").read_text() + f"Reviewed by {VENDOR}.\n"
    gate.patch.write_bytes(make_patch(gate, {"skills/_lib/standards/security.md": text}))
    lane_tmp = receipt_rig.mkdir_private(gate.tmp / receipt_rig.LANE_TMP)
    gate.store = new_store(lane_tmp / "receipts")
    gate.both()
    refused(gate.run(), gate, "receipt_store_in_temp_root: ")
    assert [path.name for path in lane_tmp.iterdir()] == ["receipts"]
    assert gate.unchanged()


# Door 1: scripts/check-patched-tree.sh, the builder's wrapper around the same
# gate, run on a copy beside the rig's copy of the reader.


def check_tree(rig, *args: str, patch=None, worktree=None):
    for name in ("check-patched-tree.sh", "check_patched_tree.py"):
        shutil.copy2(SCRIPTS / name, rig.script.parent / name)
    return subprocess.run(
        ["bash", str(rig.script.parent / "check-patched-tree.sh"), str(patch or rig.patch),
         str(worktree or rig.repo), *args],
        env=receipt_rig.env(rig.tmp),
        capture_output=True,
        text=True,
    )


def test_wrapper_prints_the_ok_line_for_the_patch_bytes(rig):
    """W1: exit 0 and exactly the ok line: the bytes' sha256, the head, the checks that ran."""
    scratch = rig.hand / "gate"
    result = check_tree(rig, "--scratch", str(scratch))
    assert result.returncode == 0, result.stderr
    digest = hashlib.sha256(rig.patch.read_bytes()).hexdigest()
    assert result.stdout == f"check-patched-tree: ok sha256={digest} head={rig.head} checks=strict_apply,layers\n"
    assert result.stderr == ""
    assert rig.unchanged()
    assert not (scratch / "patched-tree").exists()
    assert not (scratch / "patched-tree.home").exists()


def test_wrapper_lists_every_check_the_patch_selects(rig, monkeypatch):
    monkeypatch.setenv("NO_PERSON_DENY", "fixturepersonword")
    data = make_patch(rig, {
        "skills/_lib/standards/trust-ladder.md":
            (rig.repo / "skills/_lib/standards/trust-ladder.md").read_text() + "A second rule.\n",
    })
    patch = rig.hand / "standards.patch"
    patch.write_bytes(data)
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"), patch=patch)
    assert result.returncode == 0, result.stderr
    assert result.stdout.rstrip("\n").endswith(
        f" head={rig.head} checks=strict_apply,layers,core_standards_names,effort_pins"
    ), result.stdout


def test_wrapper_stale_tracking_ref_cannot_disable_head_checker(rig, monkeypatch):
    """A checker added since the local default-branch tip still checks the patch."""
    monkeypatch.setenv("NO_PERSON_DENY", "fixturepersonword")
    path = "scripts/tests/test_core_standards_names.py"
    checker = (rig.repo / path).read_bytes()
    git(rig.repo, "rm", "-q", path)
    git(rig.repo, "commit", "-q", "-m", "repository before the names checker")
    start = git(rig.repo, "rev-parse", "HEAD").strip()
    git(rig.repo, "update-ref", "refs/remotes/origin/main", start)
    (rig.repo / path).parent.mkdir(parents=True, exist_ok=True)
    (rig.repo / path).write_bytes(checker)
    git(rig.repo, "add", path)
    git(rig.repo, "commit", "-q", "-m", "add the names checker")
    rig.head = git(rig.repo, "rev-parse", "HEAD").strip()
    rig.patch.write_bytes(make_patch(rig, {
        "skills/_lib/standards/trust-ladder.md":
            (rig.repo / "skills/_lib/standards/trust-ladder.md").read_text() + f"Reviewed by {VENDOR}.\n",
    }))
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"))
    assert result.returncode == 2, result.stdout
    assert result.stderr.startswith(
        "check-patched-tree: refused: patch_gate_failed: core_standards_names (2 failed, "
    ), result.stderr
    assert "check-patched-tree: skip" not in result.stdout
    assert rig.unchanged()


def test_wrapper_skips_checker_absent_at_start_and_runs_other_selected_checks(rig, monkeypatch):
    """A repository without the layer checker still runs its selected checkers."""
    monkeypatch.setenv("NO_PERSON_DENY", "fixturepersonword")
    git(rig.repo, "rm", "-q", "scripts/check-layers.py")
    git(rig.repo, "commit", "-q", "-m", "repository without a layer checker")
    start = git(rig.repo, "rev-parse", "HEAD").strip()
    git(rig.repo, "update-ref", "refs/remotes/origin/main", start)
    git(rig.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    rig.head = start
    data = make_patch(rig, {
        "skills/_lib/standards/trust-ladder.md":
            (rig.repo / "skills/_lib/standards/trust-ladder.md").read_text() + "A second rule.\n",
    })
    rig.patch.write_bytes(data)
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"check-patched-tree: skip layers scripts/check-layers.py (not a regular file at either start {start} or construction head)",
        f"check-patched-tree: ok sha256={rig.digest()} head={rig.head} "
        "checks=strict_apply,core_standards_names,effort_pins",
    ]
    assert result.stderr == ""
    assert rig.unchanged()


def test_wrapper_checker_deleted_by_branch_still_refuses(rig):
    """HEAD cannot disable a checker carried at the immutable start commit."""
    git(rig.repo, "update-ref", "refs/remotes/origin/main", rig.head)
    git(rig.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    git(rig.repo, "rm", "-q", "scripts/check-layers.py")
    git(rig.repo, "commit", "-q", "-m", "delete the layer checker")
    rig.head = git(rig.repo, "rev-parse", "HEAD").strip()
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"))
    assert result.returncode == 2, result.stdout
    assert "refused: patch_gate_check_missing: layers scripts/check-layers.py (" in result.stderr
    assert "check-patched-tree: skip" not in result.stdout
    assert rig.unchanged()


def test_wrapper_checker_deleted_by_patch_still_refuses(rig):
    """The patch cannot disable a checker carried at the start commit."""
    git(rig.repo, "update-ref", "refs/remotes/origin/main", rig.head)
    git(rig.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    rig.patch.write_bytes(make_patch(rig, {"scripts/check-layers.py": None}))
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"))
    assert result.returncode == 2, result.stdout
    assert "refused: patch_gate_check_missing: layers scripts/check-layers.py (" in result.stderr
    assert "check-patched-tree: skip" not in result.stdout
    assert rig.unchanged()


@pytest.mark.parametrize("missing", ["default", "start"])
@pytest.mark.parametrize("missing_checker", [False, True])
def test_wrapper_unreadable_start_runs_all_selected_checkers(rig, monkeypatch, missing, missing_checker):
    """Without a readable start, preserve the original gate: no checker is omitted."""
    monkeypatch.setenv("NO_PERSON_DENY", "fixturepersonword")
    if missing_checker:
        git(rig.repo, "rm", "-q", "scripts/check-layers.py")
        git(rig.repo, "commit", "-q", "-m", "delete the layer checker")
        rig.head = git(rig.repo, "rev-parse", "HEAD").strip()
    if missing == "default":
        git(rig.repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
    else:
        git(rig.repo, "update-ref", "-d", "refs/remotes/origin/main")
    rig.patch.write_bytes(make_patch(rig, {
        "skills/_lib/standards/trust-ladder.md":
            (rig.repo / "skills/_lib/standards/trust-ladder.md").read_text() + "A second rule.\n",
    }))
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"))
    if missing_checker:
        assert result.returncode == 2, result.stdout
        assert "refused: patch_gate_check_missing: layers scripts/check-layers.py (" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout == (
            f"check-patched-tree: ok sha256={rig.digest()} head={rig.head} "
            "checks=strict_apply,layers,core_standards_names,effort_pins\n"
        )
        assert result.stderr == ""
    assert "check-patched-tree: skip" not in result.stdout
    assert rig.unchanged()


def test_wrapper_non_origin_default_requires_missing_checker(rig):
    """An invalid origin default must not use a readable local branch to skip a checker."""
    git(rig.repo, "rm", "-q", "scripts/check-layers.py")
    git(rig.repo, "commit", "-q", "-m", "repository without a layer checker")
    rig.head = git(rig.repo, "rev-parse", "HEAD").strip()
    git(rig.repo, "update-ref", "refs/heads/local-default", rig.head)
    git(rig.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/local-default")
    # Without the default-ref guard, merge-base succeeds at a checker-free start and head.
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"))
    assert result.stderr == (
        "check-patched-tree: refused: patch_gate_check_missing: layers scripts/check-layers.py "
        f"(not a regular file at {rig.head})\n"
    ), result.stdout
    assert result.returncode == 2
    assert result.stdout == ""
    assert rig.unchanged()


def test_wrapper_unreadable_checker_object_refuses_exactly(rig):
    """The object-readability guard, not a later scratch checkout, names the failure."""
    oid = git(rig.repo, "rev-parse", "HEAD:scripts/check-layers.py").strip()
    # Only the start uses this object; a later checkout of HEAD must succeed.
    checker = rig.repo / "scripts/check-layers.py"
    checker.write_text(checker.read_text() + "# A readable replacement at HEAD.\n")
    git(rig.repo, "add", "scripts/check-layers.py")
    git(rig.repo, "commit", "-q", "-m", "replace the layer checker")
    rig.head = git(rig.repo, "rev-parse", "HEAD").strip()
    obj = rig.repo / ".git" / "objects" / oid[:2] / oid[2:]
    obj.chmod(0o600)
    obj.write_bytes(b"unreadable object\n")
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"))
    assert result.returncode == 2, result.stdout
    assert result.stderr == (
        "check-patched-tree: refused: patch_gate_scratch_failed: "
        "error: inflate: data stream error (incorrect header check)\n"
    )
    assert "check-patched-tree: skip" not in result.stdout


def test_wrapper_refuses_a_patch_the_gate_fails(rig, monkeypatch):
    monkeypatch.setenv("NO_PERSON_DENY", "fixturepersonword")
    data = make_patch(rig, {
        "skills/_lib/standards/trust-ladder.md":
            (rig.repo / "skills/_lib/standards/trust-ladder.md").read_text() + f"Reviewed by {VENDOR}.\n",
    })
    patch = rig.hand / "vendor.patch"
    patch.write_bytes(data)
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"), patch=patch)
    assert result.returncode == 2, result.stdout
    assert result.stdout == ""
    assert result.stderr.startswith(
        "check-patched-tree: refused: patch_gate_failed: core_standards_names (2 failed, "
    ), result.stderr
    assert rig.unchanged()


USAGE_LINE = (
    "check-patched-tree: refused: usage: check-patched-tree.sh <patch> <worktree> --scratch DIR"
    " [--base <commit>]\n"
)


@pytest.mark.parametrize("case", [
    "dirty", "symlinked-patch", "empty-patch", "no-scratch", "scratch-twice", "scratch-in-worktree",
])
def test_wrapper_refusals(rig, case):
    """W2: each refuses by name with exit 2, and the worktree is unchanged."""
    patch = rig.patch
    args = ["--scratch", str(rig.hand / "gate")]
    if case == "dirty":
        (rig.repo / "stray.txt").write_text("stray\n")
        expected = f"check-patched-tree: refused: worktree_dirty: {rig.repo} (?? stray.txt)\n"
    elif case == "symlinked-patch":
        patch = rig.hand / "linked.patch"
        patch.symlink_to(rig.patch)
        expected = f"check-patched-tree: refused: patch_symlink: {patch}\n"
    elif case == "empty-patch":
        patch = rig.hand / "empty.patch"
        patch.write_bytes(b"")
        expected = f"check-patched-tree: refused: patch_empty: {patch}\n"
    elif case == "no-scratch":
        args = []
        expected = USAGE_LINE
    elif case == "scratch-twice":
        args = [*args, "--scratch", str(rig.hand / "gate2")]
        expected = USAGE_LINE
    else:
        args = ["--scratch", str(rig.repo / "gate")]
        expected = (
            f"check-patched-tree: refused: scratch_in_worktree: {rig.repo / 'gate'} "
            f"(the gate's clone would dirty {os.path.realpath(rig.repo)})\n"
        )
    result = check_tree(rig, *args, patch=patch)
    assert (result.returncode, result.stdout, result.stderr) == (2, "", expected)
    if case != "dirty":
        assert rig.unchanged()
    assert not (rig.hand / "gate").exists()


# --base <commit>: the gate builds at a named ancestor of HEAD, for a builder
# that already committed the change its patch makes.


def commit_the_patch(rig) -> str:
    """Commit the rig's patch on its head, as a builder that committed its change; returns the new head."""
    git(rig.repo, "apply", "--index", str(rig.patch))
    git(rig.repo, "commit", "-q", "-m", "the change the patch makes")
    return git(rig.repo, "rev-parse", "HEAD").strip()


def base_refusal(result, rig, reason: str, gate_ran: bool = False) -> None:
    """Exit 2, one named refusal, a clean worktree; no scratch at all unless the gate itself ran."""
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout == ""
    assert result.stderr.startswith(f"check-patched-tree: refused: {reason}: "), result.stderr
    assert len(result.stderr.splitlines()) == 1, result.stderr
    assert git(rig.repo, "status", "--porcelain", "--untracked-files=all") == ""
    if gate_ran:
        assert not (rig.hand / "gate" / "patched-tree").exists()
        assert not (rig.hand / "gate" / "patched-tree.home").exists()
    else:
        assert not (rig.hand / "gate").exists()


def test_wrapper_base_passes_a_patch_the_head_already_contains(rig):
    """B1: HEAD holds the change, the patch was made against its parent; --base <parent> passes."""
    base = rig.head
    head = commit_the_patch(rig)
    scratch = rig.hand / "gate"
    at_head = check_tree(rig, "--scratch", str(scratch))
    assert at_head.returncode == 2, at_head.stdout
    assert at_head.stderr.startswith("check-patched-tree: refused: patch_not_at_head: "), at_head.stderr
    result = check_tree(rig, "--scratch", str(scratch), "--base", base)
    assert result.returncode == 0, result.stderr
    digest = hashlib.sha256(rig.patch.read_bytes()).hexdigest()
    assert result.stdout == (
        f"check-patched-tree: ok sha256={digest} head={head} base={base} checks=strict_apply,layers\n"
    )
    assert result.stderr == ""
    assert git(rig.repo, "rev-parse", "HEAD").strip() == head
    assert git(rig.repo, "status", "--porcelain", "--untracked-files=all") == ""
    assert not (scratch / "patched-tree").exists()
    assert not (scratch / "patched-tree.home").exists()


def test_wrapper_base_equal_to_head_names_it_on_the_ok_line(rig):
    """B2: --base HEAD runs the gate where it runs without --base, and the ok line carries base=."""
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"), "--base", rig.head)
    assert result.returncode == 0, result.stderr
    digest = hashlib.sha256(rig.patch.read_bytes()).hexdigest()
    assert result.stdout == (
        f"check-patched-tree: ok sha256={digest} head={rig.head} base={rig.head} checks=strict_apply,layers\n"
    )
    assert rig.unchanged()


def test_wrapper_base_refuses_a_patch_that_does_not_apply_there(rig):
    """B3: a patch made on HEAD's new text does not apply at the older --base."""
    base = rig.head
    commit_the_patch(rig)
    text = (rig.repo / TARGET).read_text()
    assert ADDED in text
    patch = rig.hand / "on-head.patch"
    patch.write_bytes(make_patch(rig, {TARGET: text.replace(ADDED, ADDED + " Then it is committed.")}))
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"), "--base", base, patch=patch)
    base_refusal(result, rig, "patch_not_at_head", gate_ran=True)


@pytest.mark.parametrize("case", [
    "short-id", "upper-case", "ref-name", "head-name", "relative", "forty-one", "trailing-newline",
    "empty", "no-value", "twice", "twice-same",
])
def test_wrapper_base_grammar_near_misses_refuse(rig, case):
    """B4: each --base value that is not one full 40-hex lowercase commit id refuses by name."""
    branch = git(rig.repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    values = {
        "short-id": ["--base", rig.head[:12]],
        "upper-case": ["--base", rig.head.upper()],
        "ref-name": ["--base", branch],
        "head-name": ["--base", "HEAD"],
        "relative": ["--base", rig.head + "~0"],
        "forty-one": ["--base", rig.head + "0"],
        "trailing-newline": ["--base", rig.head + "\n"],
        "empty": ["--base", ""],
        "no-value": ["--base"],
        "twice": ["--base", rig.head, "--base", OTHER],
        "twice-same": ["--base", rig.head, "--base", rig.head],
    }
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"), *values[case])
    base_refusal(result, rig, "patch_gate_base_invalid")
    assert rig.unchanged()


def test_wrapper_base_naming_no_commit_refuses(rig):
    """B5: a well-formed id with no object, or naming a blob or an annotated tag, refuses patch_gate_base_missing.

    The annotated tag points at HEAD, so `merge-base --is-ancestor` accepts it;
    only the check that the id itself names a commit refuses it.
    """
    blob = git(rig.repo, "rev-parse", f"HEAD:{TARGET}").strip()
    git(rig.repo, "tag", "-a", "-m", "an annotated tag", "annotated", "HEAD")
    tag = git(rig.repo, "rev-parse", "annotated").strip()
    assert tag != rig.head
    for value in ("0" * 40, OTHER, blob, tag):
        result = check_tree(rig, "--scratch", str(rig.hand / "gate"), "--base", value)
        base_refusal(result, rig, "patch_gate_base_missing")
    assert rig.unchanged()


def test_wrapper_base_that_is_not_an_ancestor_refuses(rig):
    """B6: a commit in the objects that HEAD does not contain refuses, though the patch applies there."""
    branch = git(rig.repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    git(rig.repo, "checkout", "-q", "-b", "side")
    (rig.repo / "side.txt").write_text("a side commit\n")
    git(rig.repo, "add", "side.txt")
    git(rig.repo, "commit", "-q", "-m", "side")
    side = git(rig.repo, "rev-parse", "HEAD").strip()
    git(rig.repo, "checkout", "-q", branch)
    assert git(rig.repo, "rev-parse", "HEAD").strip() == rig.head
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"), "--base", side)
    base_refusal(result, rig, "patch_gate_base_not_ancestor")
    assert rig.unchanged()


def test_wrapper_base_keeps_the_clean_worktree_check(rig):
    """B7: --base does not lift the clean-worktree rule."""
    (rig.repo / "stray.txt").write_text("stray\n")
    result = check_tree(rig, "--scratch", str(rig.hand / "gate"), "--base", rig.head)
    assert (result.returncode, result.stdout, result.stderr) == (
        2, "", f"check-patched-tree: refused: worktree_dirty: {rig.repo} (?? stray.txt)\n"
    )
    assert not (rig.hand / "gate").exists()


# Exact writer bytes and fixture-owned authority, never synthesized approval tokens.


def finding_ident(entry):
    first = entry.get("residual_root") or root_text(entry)
    return f"{entry['file']}:{entry['line']}#" + hashlib.sha256(first.encode()).hexdigest()[:16]


def root_text(entry):
    return f"{entry['file']}:{entry['line']}@" + hashlib.sha256(entry["description"].encode()).hexdigest()[:16]


def write_round(rig, lane="sol", round_=1, head=None, *, own=(), blocks=(), hardens=(), prior=None, **extra):
    doc = rubric(rig.receipt(lane, ""), own, hardens)
    doc.update(round=round_, cap_rounds=round_, blocks_carried=list(blocks))
    doc["cells"]["block"] += len(blocks)
    doc["open_bugs"] += len(blocks)
    if blocks:
        doc["verdict"] = "changes_requested"
    if prior:
        doc.update(prior_receipt={"receipt": str(prior.relative_to(rig.store)),
                                 "sha256": hashlib.sha256(prior.read_bytes()).hexdigest()},
                   reconcile_base=json.loads(prior.read_bytes())["reviewed_head"],
                   reconcile_diff_sha256="d" * 64,
                   blind_violated=[])
    if head:
        doc["reviewed_head"] = head
    doc.update(extra)
    return rig.write(f"pr-7-{lane}-r{round_}/review-run.json", doc)


def carry_pair(rig, *, cell="block", entries=None, moved=False):
    entries = list(entries or [finding(cell=cell)])
    prior = write_round(rig, head=OTHER, own=entries)
    carried = [dict(entry, raised_round=1, residual_root=root_text(entry),
                    **({"line": entry["line"] + 40} if moved else {})) for entry in entries]
    write_round(rig, round_=2, prior=prior,
                **{"blocks" if cell == "block" else "hardens": carried})
    write_round(rig, lane="claude-empirical")
    rig.prepare_authority()
    return entries, carried


def append_event(rig, kind, item, payload):
    # The ledger CLI refuses a write with no harness identity, and a CI runner
    # has no LEDGER_* variables, so name one as test_review_records.pick_grant does.
    fixture = rig.authority.fixture
    done = subprocess.run(
        [str(fixture.plugin / "bin" / "ledger"), "--db", fixture.db,
         "append", "--kind", kind, "--item", item, "--payload", json.dumps(payload)],
        cwd=fixture.tmp, capture_output=True, text=True,
        env={**os.environ, "LEDGER_HARNESS": "pytest"},
    )
    assert done.returncode == 0, done.stdout + done.stderr


def grant(rig, entry, *, status="granted", repo="example/repo", pr=7):
    import test_review_records as fixtures
    rig.prepare_authority()
    grant_id = f"grant:waiver:{repo}#{pr}:{finding_ident(entry)}"
    fixtures.pick_grant(rig.authority.fixture, grant_id, status, item="it-pr")
    return grant_id


def child(rig, entry, *, name="it-child", source=None, parent="it-pr", reparent=False):
    rig.prepare_authority()
    append_event(rig, "item.created", name,
                 dict(type="ticket", title="Follow up", source=source or f"it-pr:harden:{finding_ident(entry)}"))
    append_event(rig, "item.linked", name, dict(rel="child-of", target=parent))
    if reparent:
        append_event(rig, "item.linked", name, dict(rel="child-of", target="it-other", moved_from=parent))


def applied(result, rig, hardening=0):
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        f"apply-reviewed-patch: applied {rig.patch} sha256={rig.digest()} "
        f"to {os.path.realpath(rig.repo)} at head={rig.head} hardening={hardening}\n")
    assert (rig.repo / TARGET).read_text().splitlines()[-1] == ADDED
    assert git(rig.repo, "rev-parse", "HEAD").strip() == rig.head
    assert not rig.gh_log.exists(), "apply must never invoke gh"


def test_harden_exact_child_applies_without_cli(rig):
    harden_pair(rig)
    child(rig, finding())
    applied(rig.run(), rig, 1)


@pytest.mark.parametrize("coverage", ["absent", "plain-source", "other-parent", "reparented", "self"])
def test_harden_requires_authoritative_child(rig, coverage):
    harden_pair(rig)
    rig.prepare_authority()
    if coverage not in ("absent", "self"):
        child(rig, finding(), source="plain-ticket" if coverage == "plain-source" else None,
              parent="it-other" if coverage == "other-parent" else "it-pr",
              reparent=coverage == "reparented")
    if coverage == "self":
        append_event(rig, "item.linked", "it-other", dict(rel="child-of", target="it-pr"))
        fixture = rig.authority.fixture
        parent = next(e for e in fixture.events("item.linked") if e["payload"]["rel"] == "child-of")
        update_event(fixture, parent, item="it-pr")
        created = next(e for e in fixture.events("item.created") if e["item"] == "it-pr")
        update_event(fixture, created, payload=dict(
            created["payload"], source=f"it-pr:harden:{finding_ident(finding())}"))
    result = run_with(rig, "a.sh:1 — #7")
    refused(result, rig, "hardening_missing")
    assert result.stderr.splitlines()[-1] == (
        f"apply-reviewed-patch: refused: hardening_missing: {finding_ident(finding())}"
    ), "the records port, not the local historical-gap guard, must refuse"
    assert rig.unchanged()
    assert not rig.gh_log.exists()


def test_harden_child_closed_before_the_check_still_covers_its_finding(rig):
    """Current behaviour: coverage does not read the child's status."""
    harden_pair(rig)
    child(rig, finding())
    append_event(rig, "item.state", "it-child", {"status": "closed"})
    listed = rig.authority.fixture.ledger_cli("query", "--item", "it-child", "--status", "closed")
    assert listed.returncode == 0 and "it-child" in listed.stdout, listed.stdout + listed.stderr
    applied(rig.run(), rig, 1)


# merge_pr_harden_sources.py's recipe on this rig's ledger. Only GitHub's answer
# (the subject) and the store check's temp roots are the test's.
RECIPE_CHILD = r'''
import json, os, sys
config = json.loads(sys.argv[1])
sys.path.insert(0, config["scripts"])
import merge_pr_harden_sources as harden
rg = harden.RG
def subject(state):
    args = state.args
    state.subject = rg.records.Subject(args.url, args.pr.key, args.pr.number, args.sha, "main",
                                       config["files"], args.items)
rg.gate.stage_state_read = subject
check = rg.store.StoreCheck(
    config["temp_roots"], str(rg.store.DATA_DIR / rg.store.SANDBOX_ROOTS_FILE),
    environ=os.environ, gettempdir=lambda: config["lane_tmp"])
rg.store.StoreCheck.shipped = lambda: check
sys.exit(harden.main(config["argv"]))
'''
CLOSE_RULE = ("Run the next command only for a finding carried from an earlier round whose fix you have "
              "checked in this head; leave the record of a finding first raised at this head open.")
NEW_ID = "'<the id ledger new prints>'"


def recipe_env(rig):
    """A seat's environment: the fixture's ledger command and database, and a harness name."""
    fixture = rig.authority.fixture
    return {**receipt_rig.env(rig.tmp), "LEDGER_DB": fixture.db, "LEDGER_HARNESS": "pytest",
            "TMPDIR": str(fixture.lane_tmp), "PATH": f"{fixture.plugin / 'bin'}:{rig.bin}:{os.environ['PATH']}"}


def recipe(rig, items="it-pr"):
    """The helper's exit status and stdout lines for the rig's head."""
    rig.prepare_authority()
    fixture = rig.authority.fixture
    receipt = json.loads((rig.store / "sol/review-run.json").read_bytes())
    config = dict(scripts=str(SCRIPTS), argv=[URL, rig.head, "--items", items],
                  files=receipt["changed_files_sha256"], temp_roots=str(fixture.temp_roots),
                  lane_tmp=str(fixture.lane_tmp))
    done = subprocess.run([sys.executable, "-I", "-B", "-c", RECIPE_CHILD, json.dumps(config)],
                          env=recipe_env(rig), cwd=rig.tmp, capture_output=True, text=True)
    assert done.stderr == ""
    return done.returncode, done.stdout.splitlines()


def run_printed(rig, line):
    """One printed command, exactly as a shell reads it."""
    done = subprocess.run(["bash", "-c", line], env=recipe_env(rig), cwd=rig.tmp, capture_output=True, text=True)
    assert done.returncode == 0, (line, done.stdout, done.stderr)
    return done.stdout


def close_line(rig, name):
    return (f"{SCRIPTS / 'row-item.sh'} close {name} --why 'fixed at reviewed head {rig.head}' "
            "--harness seat --agent harden-recipe")


def assert_closed_without_a_pull_request_link(rig, record):
    fixture = rig.authority.fixture
    listed = fixture.ledger_cli("query", "--item", record, "--status", "closed")
    assert listed.returncode == 0 and record in listed.stdout, listed.stdout + listed.stderr
    links = [event["payload"] for event in fixture.events("item.linked") if event["item"] == record]
    assert links and {link["rel"] for link in links} == {"child-of"}, links


def test_recipe_for_a_missing_source_files_links_and_then_closes_the_record(rig):
    harden_pair(rig)
    source = f"it-pr:harden:{finding_ident(finding())}"
    status, lines = recipe(rig)
    assert status == 1
    assert lines == [
        f"harden: {source} child=missing",
        f"ledger new --type ticket --source '{source}' --title 'Harden {finding_ident(finding())}'",
        f"ledger link {NEW_ID} --rel child-of --target it-pr",
        CLOSE_RULE,
        close_line(rig, NEW_ID),
    ]
    before = {event["item"] for event in rig.authority.fixture.events("item.created")}
    run_printed(rig, lines[1])
    [record] = {event["item"] for event in rig.authority.fixture.events("item.created")} - before
    run_printed(rig, lines[2].replace(NEW_ID, record))
    assert run_printed(rig, lines[4].replace(NEW_ID, record)).startswith(f"row-item close {record}: written=2 ")
    assert_closed_without_a_pull_request_link(rig, record)
    # The closed record still covers its finding.
    assert recipe(rig) == (0, [f"harden: {source} child={record}"])


@pytest.mark.parametrize("record,name", [("it-child", "it-child"), ("rm-CHILD", "CHILD")])
def test_recipe_for_a_record_under_another_ticket_moves_and_then_closes_it(rig, record, name):
    harden_pair(rig)
    child(rig, finding(), name=record, parent="it-other")
    source = f"it-pr:harden:{finding_ident(finding())}"
    status, lines = recipe(rig)
    assert status == 1
    assert lines == [
        f"harden: {source} child=missing",
        f"ledger link {record} --rel child-of --target it-pr --move",
        CLOSE_RULE,
        close_line(rig, name),
    ]
    run_printed(rig, lines[1])
    assert run_printed(rig, lines[3]).startswith(f"row-item close {record}: written=2 ")
    assert_closed_without_a_pull_request_link(rig, record)
    assert recipe(rig) == (0, [f"harden: {source} child={record}"])


def bystander(rig, name):
    """An item that is no finding record."""
    append_event(rig, "item.created", name, dict(type="ticket", title="Another ticket", source=f"row:{name}"))


def closed_by_printed_commands(rig, lines, record):
    """Run every printed close command; the items the ledger then holds closed."""
    for line in lines:
        if line.startswith(f"{SCRIPTS / 'row-item.sh'} "):
            run_printed(rig, line.replace(NEW_ID, record))
    return {event["item"] for event in rig.authority.fixture.events("item.state")
            if event["payload"]["status"] == "closed"}


def mismatch_line(record):
    return (f"close_target_mismatch: no close command for finding record {record}: "
            f"row-item.sh would close rm-{record} instead")


def test_recipe_prints_no_close_command_for_a_moved_record_beside_its_rm_twin(rig):
    harden_pair(rig)
    child(rig, finding(), name="REC", parent="it-other")
    bystander(rig, "rm-REC")
    status, lines = recipe(rig)
    assert status == 1
    run_printed(rig, lines[1])
    assert closed_by_printed_commands(rig, lines, "REC") == set()
    assert lines[1:] == ["ledger link REC --rel child-of --target it-pr --move", mismatch_line("REC")]
    # What the refusal says is what the row tool does with that id.
    assert closed_by_printed_commands(rig, [close_line(rig, "REC")], "REC") == {"rm-REC"}


def test_recipe_prints_no_close_command_for_a_new_record_beside_its_rm_twin(rig):
    harden_pair(rig)
    source = f"it-pr:harden:{finding_ident(finding())}"
    record = "it-" + hashlib.sha256(f"item.created:{source}".encode()).hexdigest()[:12]
    rig.prepare_authority()
    bystander(rig, f"rm-{record}")
    status, lines = recipe(rig)
    assert status == 1
    run_printed(rig, lines[1])
    assert rig.authority.fixture.events("item.created")[-1]["item"] == record
    run_printed(rig, lines[2].replace(NEW_ID, record))
    assert closed_by_printed_commands(rig, lines, record) == set()
    assert lines[3:] == [mismatch_line(record)]
    assert closed_by_printed_commands(rig, [close_line(rig, NEW_ID)], record) == {f"rm-{record}"}


def test_recipe_closes_an_rm_record_and_not_the_plain_item_beside_it(rig):
    harden_pair(rig)
    child(rig, finding(), name="rm-REC", parent="it-other")
    bystander(rig, "REC")
    status, lines = recipe(rig)
    assert status == 1
    assert lines[1:] == ["ledger link rm-REC --rel child-of --target it-pr --move", CLOSE_RULE, close_line(rig, "REC")]
    run_printed(rig, lines[1])
    assert closed_by_printed_commands(rig, lines, "rm-REC") == {"rm-REC"}


def test_recipe_prints_no_close_command_the_row_tool_would_refuse(rig):
    harden_pair(rig)
    child(rig, finding(), name="REC-r2fix", parent="it-other")
    status, lines = recipe(rig)
    assert status == 1
    assert lines[1:] == ["ledger link REC-r2fix --rel child-of --target it-pr --move"]


def test_recipe_prints_no_close_command_for_a_record_in_items(rig):
    harden_pair(rig)
    child(rig, finding())
    status, lines = recipe(rig, items="it-pr,it-child")
    assert status == 1
    source = f"it-pr:harden:{finding_ident(finding())}"
    assert lines == [
        f"harden: {source} child=missing",
        f"source {source} cannot be covered while it-child is in the items set; "
        "remove it-child from --items or defer this merge.",
    ]


def test_same_locator_distinct_hardens_need_distinct_sources(rig):
    first, second = finding(description="first"), finding(description="second")
    harden_pair(rig, findings=(first, second))
    child(rig, first)
    refused(rig.run(), rig, "hardening_missing")
    assert rig.unchanged()
    child(rig, second, name="it-child2")
    applied(rig.run(), rig, 2)


@pytest.mark.parametrize("value", [
    ("a.sh:1 — TICKET",), ("garbage",), ("a.sh:1 — TICKET\nprivate ignored text",),
    ("a.sh:1 — #7",), ("wrong.sh:9 — TICKET (alias OTHER)",), ("x", "x"),
], ids=["valid", "malformed", "newline", "self-pr", "alias", "duplicate"])
def test_legacy_values_do_not_change_records_verdict(tmp_path, value):
    for covered in (False, True):
        folder = tmp_path / str(covered)
        folder.mkdir()
        rig = Rig(folder)
        harden_pair(rig)
        if covered:
            child(rig, finding())
        result = rig.run(hardening=value)
        if covered:
            applied(result, rig, 1)
        else:
            refused(result, rig, "hardening_missing")
            assert rig.unchanged()
        assert result.stderr.count("legacy_review_lines_ignored") == 1
        assert "private ignored text" not in result.stderr
        assert "waived:" not in result.stderr
        assert not rig.gh_log.exists()


@pytest.mark.parametrize("kind", ["clean", "carried", "harden", "refused"])
def test_legacy_warning_without_body_fetch(rig, kind):
    if kind in ("carried", "refused"):
        entries, _ = carry_pair(rig)
        if kind == "carried":
            grant(rig, entries[0])
    elif kind == "harden":
        harden_pair(rig)
        child(rig, finding())
    else:
        rig.both()
    result = rig.run()
    if kind == "refused":
        refused(result, rig, "open_bug_unwaived")
        assert rig.unchanged()
    else:
        applied(result, rig, int(kind == "harden"))
    assert result.stderr.splitlines()[0] == (
        "apply-reviewed-patch: warning: legacy_review_lines_ignored: body Waiver: lines and "
        "--hardening values are ignored for this release; review records are authoritative")
    assert result.stderr.count("legacy_review_lines_ignored") == 1
    assert not rig.gh_log.exists()


def round_three(rig, *, carried=(), own=()):
    prior = write_round(rig, head=OTHER)
    prior = write_round(rig, round_=2, head=OTHER, own=carried, prior=prior)
    current = [dict(entry, raised_round=entry.get("raised_round", 2)) for entry in carried]
    write_round(rig, round_=3, blocks=current, own=own, prior=prior)
    write_round(rig, lane="claude-empirical")


@pytest.mark.parametrize("planted", [True, False], ids=["raised-round-planted", "no-raised-round"])
def test_owner_waiver_never_lifts_a_block_raised_on_the_round_under_review(rig, planted):
    entry = finding(cell="block")
    if planted:
        entry["raised_round"] = 2
    round_three(rig, own=(entry,))
    grant(rig, entry)
    result = rig.run()
    refused(result, rig, "receipt_open_bug")
    assert "raised on round 3, the round under review" in result.stderr
    assert rig.unchanged()
    assert not rig.gh_log.exists()


@pytest.mark.parametrize("raised", [True, 0, -1, "1", 2, 3],
                         ids=["bool", "zero", "negative", "string", "equal", "future"])
def test_carried_round_boundaries_refuse(rig, raised):
    prior = write_round(rig, head=OTHER, own=(finding(cell="block"),))
    entry = dict(finding(cell="block"), raised_round=raised)
    write_round(rig, round_=2, blocks=(entry,), prior=prior)
    write_round(rig, lane="claude-empirical")
    refused(rig.run(records=False), rig, "receipt_contradictory")
    assert rig.unchanged()


def test_carried_block_with_no_raised_round_refuses(rig):
    prior = write_round(rig, head=OTHER, own=(finding(cell="block"),))
    write_round(rig, round_=2, blocks=(finding(cell="block"),), prior=prior)
    write_round(rig, lane="claude-empirical")
    result = rig.run(records=False)
    refused(result, rig, "receipt_open_bug")
    assert "carried with no raised_round" in result.stderr
    assert rig.unchanged()


def test_unlocated_carried_block_refuses(rig):
    prior = write_round(rig, head=OTHER)
    entry = dict(finding(file=None, line=None, cell="block"), raised_round=1)
    write_round(rig, round_=2, blocks=(entry,), prior=prior)
    write_round(rig, lane="claude-empirical")
    result = rig.run(records=False)
    refused(result, rig, "receipt_open_bug")
    assert "unlocated (no file or no line)" in result.stderr
    assert rig.unchanged()


def test_open_bug_count_its_block_entries_do_not_make_refuses(rig):
    rig.both(bugs=1, verdict="changes_requested")
    result = rig.run(records=False)
    refused(result, rig, "receipt_open_bug")
    assert "open_bugs 1, 0 block entries listed" in result.stderr
    assert rig.unchanged()


def test_carried_block_exact_standing_grant_applies(rig):
    entries, _ = carry_pair(rig, moved=True)
    grant(rig, entries[0])
    applied(rig.run(), rig)


@pytest.mark.parametrize("authority", ["absent", "withdrawn", "unverified", "other-root", "other-pr", "other-repo"])
def test_carried_block_needs_exact_standing_grant(rig, authority):
    import test_review_records as fixtures
    entries, _ = carry_pair(rig)
    entry = entries[0]
    if authority == "unverified":
        fixtures.seat_grant(rig.authority.fixture, f"grant:waiver:example/repo#7:{finding_ident(entry)}")
    elif authority != "absent":
        grant(rig, dict(entry, description="another root") if authority == "other-root" else entry,
              status="withdrawn" if authority == "withdrawn" else "granted",
              pr=8 if authority == "other-pr" else 7,
              repo="other/repo" if authority == "other-repo" else "example/repo")
    refused(rig.run(), rig, "open_bug_unwaived")
    assert rig.unchanged()
    assert not rig.gh_log.exists()


def test_every_carried_block_needs_authority(rig):
    entries, _ = carry_pair(rig, entries=[finding(cell="block"), finding(cell="block", description="second")])
    grant(rig, entries[0])
    result = rig.run()
    refused(result, rig, "open_bug_unwaived")
    assert finding_ident(entries[1]) in result.stderr
    assert rig.unchanged()


def test_granted_block_still_needs_harden_child(rig):
    prior = write_round(rig, head=OTHER, own=(finding(cell="block"),))
    write_round(rig, round_=2, prior=prior, blocks=(dict(finding(cell="block"), raised_round=1),),
                own=(finding(),))
    write_round(rig, lane="claude-empirical")
    grant(rig, finding(cell="block"))
    result = rig.run()
    refused(result, rig, "hardening_missing")
    assert result.stderr.splitlines()[-1] == (
        "apply-reviewed-patch: refused: hardening_missing: " + finding_ident(finding()))
    assert rig.unchanged()
    child(rig, finding())
    applied(rig.run(), rig, 1)


def test_body_waiver_prose_never_authorizes(rig):
    carry_pair(rig)
    reply = json.dumps(dict(headRefOid=rig.head, body=(
        "Waiver: a.sh:1 — owner 2026-11-12; the owner accepts this carried finding\n"
        "Hardening: a.sh:1 — TICKET\n")))
    (rig.bin / "gh").write_text(
        f"#!/bin/sh\nprintf 'gh called\\n' >> {rig.gh_log}\nprintf '%s\\n' '{reply}'\n")
    result = rig.run()
    refused(result, rig, "open_bug_unwaived")
    assert not rig.gh_log.exists()
    assert rig.unchanged()


@pytest.mark.parametrize("source", ["origin", "current"])
def test_carried_harden_uses_origin_source(rig, source):
    entries, carried = carry_pair(rig, cell="harden", moved=True)
    child(rig, entries[0] if source == "origin" else carried[0])
    result = rig.run()
    if source == "origin":
        applied(result, rig, 1)
    else:
        refused(result, rig, "hardening_missing")
        assert result.stderr.splitlines()[-1] == (
            "apply-reviewed-patch: refused: hardening_missing: " + finding_ident(entries[0]))
        assert rig.unchanged()


def test_own_block_in_an_earlier_same_head_round_never_waived(rig):
    entry = finding(cell="block")
    prior = write_round(rig, own=(entry,))
    write_round(rig, round_=2, prior=prior, blocks=(dict(entry, raised_round=1),))
    write_round(rig, lane="claude-empirical")
    grant(rig, entry)
    result = rig.run()
    refused(result, rig, "receipt_open_bug")
    assert "raised on round 1" in result.stderr
    assert rig.unchanged()


def earlier_round_carry(rig, *, cell="block"):
    """Sol round 2 carries a finding at the head; sol round 3 at the head decides."""
    entries, _ = carry_pair(rig, cell=cell)
    write_round(rig, round_=3, prior=rig.store / "pr-7-sol-r2/review-run.json")
    rig.prepare_authority()
    return entries


@pytest.mark.parametrize("standing", [False, True], ids=["no-grant", "standing-grant"])
def test_block_on_an_earlier_same_head_round_follows_the_port(rig, standing):
    """The port asks every current-head winner; a carried block there needs a standing grant."""
    entries = earlier_round_carry(rig)
    if standing:
        grant(rig, entries[0])
        applied(rig.run(), rig)
        return
    result = rig.run()
    refused(result, rig, "open_bug_unwaived")
    assert result.stderr.splitlines()[-1].startswith(
        f"apply-reviewed-patch: refused: open_bug_unwaived: {finding_ident(entries[0])}: "), result.stderr
    assert rig.unchanged()
    assert not rig.gh_log.exists()


@pytest.mark.parametrize("covered", [False, True], ids=["no-child", "child"])
def test_harden_on_an_earlier_same_head_round_follows_the_port(rig, covered):
    entries = earlier_round_carry(rig, cell="harden")
    if covered:
        child(rig, entries[0])
        applied(rig.run(), rig, 1)
        return
    result = rig.run()
    refused(result, rig, "hardening_missing")
    assert result.stderr.splitlines()[-1] == (
        "apply-reviewed-patch: refused: hardening_missing: " + finding_ident(entries[0])
    ), "the records port, not the local guard, must refuse"
    assert rig.unchanged()


def wrap_stage(stage, *body):
    """Setup code that rewrites one SettlingRecords answer at the apply's own call."""
    return ("import merge_pr_records\n"
            f"original_{stage} = merge_pr_records.SettlingRecords.{stage}\n"
            f"def changed_{stage}(self, *args):\n"
            f"    answer = original_{stage}(self, *args)\n"
            + "".join(f"    {line}\n" for line in body)
            + f"merge_pr_records.SettlingRecords.{stage} = changed_{stage}\n")


def test_local_block_without_port_proof_refuses_injected(rig):
    """Injected: proves the apply's own block-to-proof check, not that the real port reaches it."""
    entries, _ = carry_pair(rig)
    grant(rig, entries[0])
    result = rig.run(publish=False, setup=wrap_stage("open_bugs", "return (answer[0], ())"))
    refused(result, rig, "receipt_open_bug")
    assert (f"{finding_ident(entries[0])}: no deciding record; move the PR head and re-review there"
            in result.stderr)
    assert rig.unchanged()


def test_local_harden_without_port_evidence_refuses_injected(rig):
    """Injected: proves the apply's own harden-to-evidence check, not that the real port reaches it."""
    harden_pair(rig)
    child(rig, finding())
    result = rig.run(publish=False, setup=wrap_stage("hardening", "return (answer[0], (), answer[2])"))
    refused(result, rig, "hardening_missing")
    assert result.stderr.splitlines()[-1] == (
        "apply-reviewed-patch: refused: hardening_missing: "
        f"{finding_ident(finding())}: no deciding record; move the PR head and re-review there")
    assert rig.unchanged()


def test_ledger_only_earlier_round_refuses(rig):
    """Rule 2b: a tail receipt the local store lacks never lifts its own block."""
    entry = finding(cell="block")
    first = write_round(rig, own=(entry,))
    second = write_round(rig, round_=2, prior=first)
    claude = write_round(rig, lane="claude-empirical")
    rig.prepare_authority()
    grant(rig, entry)
    store = new_store(rig.tmp / "local-only/receipts")
    for path in (second, claude):
        target = store / path.relative_to(rig.store)
        target.parent.mkdir(parents=True)
        target.write_bytes(path.read_bytes())
        with (store / "review-run.index").open("a") as index:
            index.write(index_line(store, target, target.read_bytes()))
    rig.store = store
    result = rig.run(publish=False)
    refused(result, rig, "apply_records_receipts_mismatch: tail receipt not in the local store")
    assert rig.unchanged()


def test_tail_duplicate_of_a_counted_slot_refuses_injected(rig):
    """Injected: a tail element that is not an earlier round of its counted lane."""
    rig.both()
    rig.prepare_authority()
    extra = "ident = answer[0][0]; fake = (ident[0] + 1000, *ident[1:])"
    setup = (wrap_stage("open_bugs", extra, "return (answer[0] + (fake,), *answer[1:])")
             + wrap_stage("hardening", extra, "return (answer[0] + (fake,), *answer[1:])"))
    result = rig.run(publish=False, setup=setup)
    refused(result, rig,
            "apply_records_receipts_mismatch: tail receipt is not an earlier round of a counted lane")
    assert rig.unchanged()


@pytest.mark.parametrize("case,reason", [
    ("relative-db", "ledger_db_relative"),
    ("missing-db", "receipt_store_database_missing"),
    ("unreadable-db", "records_read_failed"),
    ("missing-plugin", "ledger_plugin_missing"),
    ("unsupported-plugin", "ledger_version_unsupported"),
])
def test_records_admission_fails_closed(rig, case, reason):
    rig.both()
    fixture = rig.prepare_authority().fixture
    setup = ""
    if case == "relative-db":
        setup = "os.environ['LEDGER_DB'] = 'ledger.db'"
    elif case == "missing-db":
        setup = f"os.environ['LEDGER_DB'] = {str(fixture.store / 'missing.db')!r}"
    elif case == "unreadable-db":
        Path(fixture.db).write_bytes(b"not a SQLite database")
    elif case == "missing-plugin":
        bindir = rig.tmp / "git-only"
        bindir.mkdir()
        (bindir / "git").symlink_to(shutil.which("git"))
        setup = f"os.environ['PATH'] = {str(bindir)!r}"
    else:
        (fixture.plugin / ".claude-plugin/plugin.json").write_text(
            json.dumps(dict(name="ledger-hooks", version="99.0.0")))
    result = rig.run(publish=False, setup=setup)
    refused(result, rig, reason)
    assert rig.unchanged()
    assert "Traceback" not in result.stderr


def update_event(fixture, event, *, payload=None, version=None, item=None, delete=False):
    with sqlite3.connect(fixture.db) as db:
        if delete:
            db.execute("DROP TRIGGER IF EXISTS events_no_delete")
            db.execute("DELETE FROM events WHERE id=?", (event["id"],))
        else:
            db.execute("DROP TRIGGER IF EXISTS events_no_update")
            if payload is not None:
                db.execute("UPDATE events SET payload=? WHERE id=?", (json.dumps(payload), event["id"]))
            if version is not None:
                db.execute("UPDATE events SET payload_version=? WHERE id=?", (version, event["id"]))
            if item is not None:
                db.execute("UPDATE events SET item_id=? WHERE id=?", (item, event["id"]))


@pytest.mark.parametrize("case,reason", [
    ("missing", "receipt_doc_missing"), ("altered", "receipt_doc_altered"),
    ("malformed", "receipt_doc_not_json"), ("future-version", "receipt_version_unsupported"),
    ("projection-mismatch", "receipt_document_inconsistent"),
])
def test_records_documents_fail_closed(rig, case, reason):
    rig.both()
    fixture = rig.prepare_authority().fixture
    event = fixture.events("review.receipt")[0]
    document = next(doc for doc in fixture.events("doc.attached")
                    if doc["payload"]["sha256"] == event["payload"]["doc_sha256"])
    if case == "missing":
        update_event(fixture, document, delete=True)
    elif case == "future-version":
        update_event(fixture, event, version=99)
    elif case == "projection-mismatch":
        update_event(fixture, event, payload=dict(event["payload"], base="d" * 40))
    else:
        payload = dict(document["payload"], content_b64=base64.b64encode(b"{").decode())
        if case == "malformed":
            sha = hashlib.sha256(b"{").hexdigest()
            payload["sha256"] = sha
            payload["size"] = 1
            update_event(fixture, event, payload=dict(event["payload"], doc_sha256=sha))
        update_event(fixture, document, payload=payload)
    result = rig.run(publish=False)
    refused(result, rig, reason)
    assert rig.unchanged()
    assert not rig.gh_log.exists()


@pytest.mark.parametrize("case", ["missing", "ambiguous", "relinked"])
def test_records_item_binding_fails_closed(rig, case):
    rig.both()
    fixture = rig.prepare_authority().fixture
    if case == "missing":
        link = fixture.events("item.linked")[0]
        update_event(fixture, link, payload=dict(link["payload"], target=URL.replace("/7", "/8")))
        result = rig.run(publish=False)
        reason = "pr_item_missing"
    elif case == "ambiguous":
        append_event(rig, "item.linked", "it-other", dict(rel="pr", target=URL))
        result = rig.run(publish=False)
        reason = "pr_item_ambiguous"
    else:
        link = fixture.events("item.linked")[0]
        hook = (
            "import sqlite3\n"
            f"with sqlite3.connect({fixture.db!r}) as db:\n"
            "    db.execute('DROP TRIGGER events_no_update')\n"
            f"    db.execute('UPDATE events SET item_id=? WHERE id=?', ('it-other', {link['id']}))\n")
        result = rig.run(publish=False, before_recheck=hook)
        reason = "records_moved_before_apply"
    refused(result, rig, reason)
    if case != "relinked":
        assert result.stderr.splitlines()[-1] == f"apply-reviewed-patch: refused: {reason}"
    assert rig.unchanged()
    assert len(fixture.events("item.created")) == 2, "apply must never create a PR item"


@pytest.mark.parametrize("case", ["local-newer", "ledger-newer", "other-patch", "other-document", "other-head"])
def test_records_deciding_binding(rig, case):
    first = write_round(rig)
    write_round(rig, lane="claude-empirical")
    authority = rig.prepare_authority()
    if case in ("local-newer", "ledger-newer"):
        later = write_round(rig, round_=2, prior=first)
        if case == "ledger-newer":
            authority.publish(later)
            store = new_store(rig.tmp / "local-only/receipts")
            for path in (first, rig.store / "pr-7-claude-empirical-r1/review-run.json"):
                target = store / path.relative_to(rig.store)
                target.parent.mkdir(parents=True)
                target.write_bytes(path.read_bytes())
                with (store / "review-run.index").open("a") as index:
                    index.write(index_line(store, target, target.read_bytes()))
            rig.store = store
    else:
        doc = json.loads(first.read_bytes())
        if case == "other-patch":
            doc["reviewed_patch_sha256"] = "e" * 64
        elif case == "other-head":
            doc["reviewed_head"] = OTHER
        else:
            doc["class_culprits"] = ["different original document"]
        fixture = authority.fixture
        event = next(e for e in fixture.events("review.receipt") if e["payload"]["lane"] == "sol")
        attachment = next(e for e in fixture.events("doc.attached")
                          if e["payload"]["sha256"] == event["payload"]["doc_sha256"])
        raw = json.dumps(doc).encode()
        sha = hashlib.sha256(raw).hexdigest()
        update_event(fixture, attachment, payload=dict(
            attachment["payload"], sha256=sha, content_b64=base64.b64encode(raw).decode(), size=len(raw)))
        payload = dict(event["payload"], doc_sha256=sha)
        if case == "other-head":
            payload["head"] = OTHER
        update_event(fixture, event, payload=payload)
    result = rig.run(publish=False)
    expected = "receipts_insufficient" if case == "other-head" else "apply_records_receipts_mismatch"
    refused(result, rig, expected)
    assert rig.unchanged()


@pytest.mark.parametrize("component,value", [("head", OTHER), ("round", 2)])
def test_records_deciding_slot_binding_injected(rig, component, value):
    """The real port rejects stale heads or document/projection disagreement first."""
    rig.both()
    rig.prepare_authority()
    setup = (
        "original_port_call = rg.records.port_call\n"
        "def other_head(records, stage, *args):\n"
        "    answer = original_port_call(records, stage, *args)\n"
        "    if stage == 'receipts':\n"
        "        identities = tuple((event, kind, version,\n"
        f"                            json.dumps(dict(json.loads(payload), **{{{component!r}: {value!r}}}), sort_keys=True))\n"
        "                           for event, kind, version, payload in answer[0])\n"
        "        return (identities, *answer[1:])\n"
        "    return answer\n"
        "rg.records.port_call = other_head\n")
    result = rig.run(publish=False, setup=setup)
    refused(result, rig, "apply_records_receipts_mismatch: deciding slot or document differs")
    assert rig.unchanged()
    assert not rig.gh_log.exists()


@pytest.mark.parametrize("case", ["document-equality", "document-bytes"])
def test_records_document_binding_injected(rig, case):
    """A real-port altered document refuses before these apply comparisons."""
    rig.both()
    rig.prepare_authority()
    if case == "document-equality":
        setup = (
            "original_documents = apply.local_documents\n"
            "def changed_documents(*args):\n"
            "    files, deciding, snapshot, history = original_documents(*args)\n"
            "    altered = {slot: dict(doc, class_culprits=['injected local metadata'])\n"
            "               for slot, doc in deciding.items()}\n"
            "    return files, altered, snapshot, history\n"
            "apply.local_documents = changed_documents\n")
        detail = "exact patch or document binding differs"
    else:
        setup = (
            "import merge_pr_records\n"
            "original_document = merge_pr_records.LedgerSide.document\n"
            "def changed_document(self, *args):\n"
            "    return original_document(self, *args) + b' '\n"
            "merge_pr_records.LedgerSide.document = changed_document\n")
        detail = "authoritative document bytes differ"
    result = rig.run(publish=False, setup=setup)
    refused(result, rig, "apply_records_receipts_mismatch: " + detail)
    assert rig.unchanged()


def test_records_patch_digest_swap_before_local_documents_refuses(rig):
    """A coordinated local/ledger swap must fail before the gate or recheck."""
    rig.both()
    rig.authority = receipt_rig.ApplyAuthority(rig.tmp / "records")
    rig.authority.publish(rig.publication_paths[rig.store / "claude/review-run.json"])
    path = rig.store / "sol/review-run.json"
    doc = json.loads(path.read_bytes())
    doc["reviewed_patch_sha256"] = "e" * 64
    raw = json.dumps(doc).encode()
    sha = hashlib.sha256(raw).hexdigest()
    index = index_line(rig.store, path, raw)
    calls = rig.tmp / "local-decision-calls"
    gate_seen = rig.tmp / "gate-seen"
    setup = (
        "from pathlib import Path\n"
        "original_local_decision = apply.local_decision\n"
        "original_gate_for_swap = apply.gate\n"
        "def swap_after_local_decision(*args):\n"
        f"    calls = Path({str(calls)!r})\n"
        "    calls.write_text((calls.read_text() if calls.exists() else '') + 'call\\n')\n"
        "    answer = original_local_decision(*args)\n"
        f"    Path({str(path)!r}).write_bytes({raw!r})\n"
        f"    with Path({str(rig.store / 'review-run.index')!r}).open('a') as handle:\n"
        f"        handle.write({index!r})\n"
        # This attack deliberately publishes a forged digest with no authentic
        # patch preimage, below the publisher's new original-patch check.
        "    def publish_forged(rg):\n"
        f"        records = rg.ledger_records.LedgerRecords({rig.authority.fixture.db!r}, plugin_check=check,\n"
        "                                                  guard_patterns=review_records.toolkit_guard_patterns())\n"
        f"        written = rg.receipt_writer.write_receipt({raw!r}, records=records, store_check=check)\n"
        "        return review_records.Outcome('written', str(written.event.id))\n"
        "    outcome = review_records.with_ledger_runtime(None, check, publish_forged)\n"
        "    assert outcome.state == 'written', outcome\n"
        "    return answer\n"
        "def observe_gate(*args):\n"
        f"    Path({str(gate_seen)!r}).write_text('gate\\n')\n"
        "    return original_gate_for_swap(*args)\n"
        "apply.local_decision = swap_after_local_decision\n"
        "apply.gate = observe_gate\n")
    result = rig.run(publish=False, setup=setup)
    refused(result, rig, "apply_records_receipts_mismatch: exact patch or document binding differs")
    assert calls.read_text() == "call\n", "the later local recheck must not refuse first"
    assert not gate_seen.exists(), "the patch binding must refuse before the scratch gate"
    assert rig.unchanged()
    assert not rig.gh_log.exists()


def test_records_patch_union_digest_applies(rig):
    commit_file(rig, "committed.md", "a committed PR path outside the patch\n")
    union = hashlib.sha256(b"committed.md\0" + TARGET.encode() + b"\0").hexdigest()
    for lane in ("claude-empirical", "sol"):
        write_round(rig, lane=lane, changed_files_sha256=union)
    applied(rig.run(), rig)


def historical_round(rig, verdict="approved"):
    own = (finding(cell="nit"),) if verdict == "changes_requested" else ()
    prior = write_round(rig, own=own)
    write_round(rig, round_=2, prior=prior)
    write_round(rig, lane="claude-empirical")
    rig.prepare_authority()


@pytest.mark.parametrize("verdict", ["approved", "changes_requested"])
def test_records_historical_round_is_an_allowed_tail_not_a_decider(rig, verdict):
    historical_round(rig, verdict)
    sizes = rig.tmp / "answer-sizes"
    setup = "".join(wrap_stage(stage, f"open({str(sizes)!r}, 'a').write('{stage} %d\\n' % len(answer[0]))",
                               "return answer")
                    for stage in ("receipts", "open_bugs"))
    applied(rig.run(publish=False, setup=setup), rig)
    # Counted are the two deciding lanes; the port also asks the earlier round.
    assert sizes.read_text().splitlines()[:2] == ["receipts 2", "open_bugs 3"]


def test_records_open_bugs_must_start_with_the_counted_receipts_injected(rig):
    rig.both()
    rig.prepare_authority()
    setup = wrap_stage("open_bugs", "return (tuple(reversed(answer[0])), *answer[1:])")
    result = rig.run(publish=False, setup=setup)
    refused(result, rig, "records_answer_invalid: open_bugs identities or shape")
    assert rig.unchanged()


@pytest.mark.parametrize("repeat", ["counted", "self"])
def test_records_tail_repeating_an_event_refuses_injected(rig, repeat):
    if repeat == "counted":
        rig.both()
        rig.prepare_authority()
        body = "return (answer[0] + (answer[0][0],), *answer[1:])"
    else:
        historical_round(rig)
        body = "return (answer[0] + (answer[0][-1],), *answer[1:])"
    result = rig.run(publish=False, setup=wrap_stage("open_bugs", body))
    assert result.stderr.splitlines()[-1] == (
        "apply-reviewed-patch: refused: records_answer_invalid: open_bugs identities or shape"), result.stderr
    assert rig.unchanged()


def test_records_tail_identity_shape_injected(rig):
    """Injected: a tail payload whose round is not an integer refuses by the open_bugs shape."""
    historical_round(rig)
    body = ("event, kind, version, payload = answer[0][-1]",
            "payload = json.dumps(dict(json.loads(payload), round='1'), sort_keys=True)",
            "return (answer[0][:-1] + ((event, kind, version, payload),), *answer[1:])")
    result = rig.run(publish=False, setup=wrap_stage("open_bugs", *body))
    assert result.stderr.splitlines()[-1] == (
        "apply-reviewed-patch: refused: records_answer_invalid: open_bugs identities or shape"), result.stderr
    assert rig.unchanged()


def test_records_tail_must_match_between_stages_injected(rig):
    historical_round(rig)
    # The two deciding lanes are counted; the hardening answer drops the earlier round.
    result = rig.run(publish=False, setup=wrap_stage("hardening", "return (answer[0][:2], *answer[1:])"))
    refused(result, rig, "records_answer_invalid: hardening identities or shape")
    assert rig.unchanged()


@pytest.mark.parametrize("case", ["document-bytes", "document-equality"])
def test_records_tail_document_binding_injected(rig, case):
    """Injected: the real port verifies tail documents first; these prove the apply's own checks."""
    historical_round(rig)
    tail_sha = hashlib.sha256((rig.store / "pr-7-sol-r1/review-run.json").read_bytes()).hexdigest()
    if case == "document-bytes":
        setup = (
            "import merge_pr_records\n"
            "original_tail_document = merge_pr_records.LedgerSide.document\n"
            "def changed_tail_document(self, item, sha):\n"
            "    data = original_tail_document(self, item, sha)\n"
            f"    return data + b' ' if sha == {tail_sha!r} else data\n"
            "merge_pr_records.LedgerSide.document = changed_tail_document\n")
        detail = "tail document bytes differ"
    else:
        setup = (
            "original_tail_documents = apply.local_documents\n"
            "def changed_tail_documents(*args):\n"
            "    files, deciding, snapshot, history = original_tail_documents(*args)\n"
            "    altered = {slot: doc if slot in deciding else dict(doc, class_culprits=['injected'])\n"
            "               for slot, doc in history.items()}\n"
            "    return files, deciding, snapshot, altered\n"
            "apply.local_documents = changed_tail_documents\n")
        detail = "tail document differs"
    result = rig.run(publish=False, setup=setup)
    assert result.stderr.splitlines()[-1] == (
        "apply-reviewed-patch: refused: apply_records_receipts_mismatch: " + detail), result.stderr
    assert rig.unchanged()


def test_records_hardening_documents_cover_the_tail_injected(rig):
    historical_round(rig)
    setup = wrap_stage(
        "hardening", "keep = {ident[0] for ident in answer[0][:2]}",
        "return (answer[0], answer[1], tuple(entry for entry in answer[2] if entry[0] in keep))")
    result = rig.run(publish=False, setup=setup)
    refused(result, rig, "records_answer_invalid: hardening document identities")
    assert rig.unchanged()


def test_records_hardening_documents_repeating_an_event_refuse_injected(rig):
    """Injected: proves the apply's own document-count check, not that the real port reaches it.

    A repeated event id keeps the set of document events equal to the asked set, so only the
    count comparison refuses it.
    """
    rig.both()
    rig.prepare_authority()
    setup = wrap_stage("hardening", "return (answer[0], answer[1], answer[2] + answer[2][:1])")
    result = rig.run(publish=False, setup=setup)
    refused(result, rig, "records_answer_invalid: hardening document identities")
    assert rig.unchanged()


@pytest.mark.parametrize("case", ["missing", "conflicting"])
def test_records_file_digest_fails_closed(rig, case):
    rig.both()
    rig.prepare_authority()
    path = rig.store / "claude/review-run.json"
    doc = json.loads(path.read_bytes())
    if case == "missing":
        doc.pop("changed_files_sha256")
    else:
        doc["changed_files_sha256"] = "d" * 64
    rig.write("claude/review-run.json", doc)
    refused(rig.run(publish=False), rig, "records_answer_invalid")
    assert rig.unchanged()


@pytest.mark.parametrize("stage", ["receipts", "open_bugs", "hardening"])
@pytest.mark.parametrize("case", ["none", "boolean", "bad-identity", "exception", "cross-stage-identities"])
def test_records_answer_fails_closed(rig, stage, case):
    rig.both()
    rig.prepare_authority()
    if case == "exception":
        alteration = "raise RuntimeError('private adapter contents')"
    elif case == "none":
        alteration = "return None"
    elif case == "boolean":
        alteration = "return True"
    else:
        alteration = ("return ((), *answer[1:])" if case == "bad-identity" else
                      "return ((answer[0][0],), *answer[1:])")
    setup = (
        "import merge_pr_records\n"
        f"original = merge_pr_records.SettlingRecords.{stage}\n"
        "def changed(self, *args):\n"
        "    answer = original(self, *args)\n"
        f"    {alteration}\n"
        f"merge_pr_records.SettlingRecords.{stage} = changed\n")
    result = rig.run(publish=False, setup=setup)
    expected = ("records_read_failed" if case == "exception" else
                "records_token_unrecognized" if stage == "receipts" and case != "cross-stage-identities" else
                "apply_records_receipts_mismatch" if stage == "receipts" else "records_answer_invalid")
    refused(result, rig, expected)
    assert "Traceback" not in result.stderr
    assert "private adapter contents" not in result.stderr
    assert rig.unchanged()


def cli_hook(fixture, *args):
    command = [str(fixture.plugin / "bin/ledger"), "--db", fixture.db, *args]
    return ("import os, subprocess\n"
            f"subprocess.run({command!r}, check=True, capture_output=True,\n"
            "               env={**os.environ, 'LEDGER_HARNESS': 'pytest'})\n")


@pytest.mark.parametrize("case", ["grant", "child", "receipt", "item", "local-document"])
def test_records_recheck_refuses_movement(rig, case):
    if case == "grant":
        entries, _ = carry_pair(rig)
        grant_id = grant(rig, entries[0])
    elif case == "child":
        harden_pair(rig)
        child(rig, finding())
    else:
        write_round(rig)
        write_round(rig, lane="claude-empirical")
        rig.prepare_authority()
    fixture = rig.authority.fixture
    if case == "grant":
        hook = (
            f"sys.path.insert(0, {str(ROOT / 'scripts/tests')!r})\n"
            "from pathlib import Path\nimport test_review_records as fixtures\n"
            "fixture = fixtures.Fixture.__new__(fixtures.Fixture)\n"
            f"fixture.plugin = Path({str(fixture.plugin)!r})\n"
            f"fixture.db = {fixture.db!r}\nfixture.tmp = Path({str(fixture.tmp)!r})\n"
            f"fixtures.pick_grant(fixture, {grant_id!r}, 'withdrawn', item='it-pr')\n")
        reason = "open_bug_unwaived"
    elif case == "child":
        hook = cli_hook(fixture, "append", "--kind", "item.linked", "--item", "it-child",
                        "--payload", json.dumps(dict(rel="child-of", target="it-other", moved_from="it-pr")))
        reason = "hardening_missing"
    elif case == "item":
        link = fixture.events("item.linked")[0]
        hook = (
            "import sqlite3\n"
            f"with sqlite3.connect({fixture.db!r}) as db:\n"
            "    db.execute('DROP TRIGGER events_no_update')\n"
            f"    db.execute('UPDATE events SET item_id=? WHERE id=?', ('it-other', {link['id']}))\n")
        reason = "records_moved_before_apply"
    elif case == "receipt":
        prior = rig.store / "pr-7-sol-r1/review-run.json"
        document = json.loads(prior.read_bytes())
        document.update(round=2, cap_rounds=2,
                        prior_receipt={"receipt": "pr-7-sol-r1/review-run.json",
                                       "sha256": hashlib.sha256(prior.read_bytes()).hexdigest()})
        path, sha = fixture.publish("pr-7-sol-r2", document)
        receipt_rig.write_reviewed_patch(path, rig.patch.read_bytes())
        hook = (f"outcome = review_records.write({fixture.db!r}, {str(path)!r}, {sha!r}, "
                "store_check=check, plugin_check=check)\n"
                "assert outcome.state == 'written', outcome\n")
        reason = "apply_records_receipts_mismatch"
    else:
        path = rig.store / "pr-7-sol-r1/review-run.json"
        document = json.loads(path.read_bytes())
        document["class_culprits"] = ["fresh local bytes"]
        raw = json.dumps(document).encode()
        hook = ("from pathlib import Path\n"
                f"Path({str(path)!r}).write_bytes({raw!r})\n"
                f"with Path({str(rig.store / 'review-run.index')!r}).open('a') as index:\n"
                f"    index.write({index_line(rig.store, path, raw)!r})\n")
        reason = "apply_records_receipts_mismatch"
    result = rig.run(publish=False, before_recheck=hook)
    refused(result, rig, reason)
    assert rig.unchanged()


def test_records_success_has_no_application_writes(rig):
    harden_pair(rig)
    child(rig, finding())
    fixture = rig.authority.fixture
    before = fixture.events()
    database = Path(fixture.db).read_bytes()
    applied(rig.run(publish=False), rig, 1)
    assert fixture.events() == before
    assert Path(fixture.db).read_bytes() == database
    result = rig.run(publish=False)
    refused(result, rig, "worktree_dirty")
    assert fixture.events() == before


@pytest.mark.parametrize("case", [
    "store-before-url", "repo-before-records", "own-before-grant", "block-before-harden", "records-before-gate",
])
def test_refusal_precedence(rig, case):
    if case == "store-before-url":
        rig.both()
        rig.store = rig.tmp / "missing-store"
        result = rig.run(records=False, url="invalid")
        reason = "receipt_store_missing"
        assert "legacy_review_lines_ignored" not in result.stderr
    elif case == "repo-before-records":
        rig.both()
        result = rig.run(records=False, url=FOREIGN)
        reason = "pr_repo_mismatch"
    elif case == "own-before-grant":
        entry = finding(cell="block")
        write_round(rig, own=(entry,))
        write_round(rig, lane="claude-empirical")
        grant(rig, entry)
        result = rig.run(records=False)
        reason = "receipt_open_bug"
    elif case == "block-before-harden":
        prior = write_round(rig, head=OTHER, own=(finding(cell="block"),))
        write_round(rig, round_=2, prior=prior, blocks=(dict(finding(cell="block"), raised_round=1),),
                    own=(finding(),))
        write_round(rig, lane="claude-empirical")
        result = rig.run()
        reason = "open_bug_unwaived"
    else:
        rig.both()
        rig.patch.write_bytes(rig.patch.read_bytes().replace(b"read the routing table", b"read another table"))
        for lane in ("claude-empirical", "sol"):
            rig.write(f"{'claude' if lane == 'claude-empirical' else 'sol'}/review-run.json",
                      rig.receipt(lane, ""))
        result = rig.run(records=False)
        reason = "records_unavailable"
    refused(result, rig, reason)
    assert rig.unchanged()


@pytest.mark.parametrize("settled", [False, True], ids=["unresolved", "resolved"])
def test_settled_harden_uses_authoritative_document(rig, settled):
    entry = finding()
    prior = write_round(rig, head=OTHER, own=(entry,))
    source = write_round(rig, round_=2, prior=prior, hardens=(entry,))
    write_round(rig, lane="claude-empirical")
    if settled:
        reader = load_reader(rig)
        directory = "pr-7-sol-r2-settled"
        output = b"Focused settlement probe: red then green.\n"
        archived = reader.settle_lane_output(directory, root_text(entry))
        path = rig.store / archived
        path.parent.mkdir(parents=True)
        path.write_bytes(output)
        moved = dict(entry, settle=dict(
            kind="lane-probe", prior=root_text(entry), root=root_text(entry),
            raised_head=OTHER, touched_hunks=[[[1, 1], [1, 1]]],
            lane_probe=dict(lane="sol", launch_kind="lane-launch", served_model="gpt-6.1-sol",
                            command="test guard", red=1, green=0,
                            output_sha256=hashlib.sha256(output).hexdigest(), output_path=archived)))
        doc = json.loads(source.read_bytes())
        doc.update(settled_from={"receipt": "pr-7-sol-r2/review-run.json",
                                 "sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
                   settled_by="reviewer", settled_at="2026-12-07T00:00:00Z",
                   settle_reason="The focused probe resolves the carried hardening obligation.",
                   resolved_carried=[moved])
        rig.write(directory + "/review-run.json", doc)
    result = rig.run()
    if settled:
        applied(result, rig)
    else:
        refused(result, rig, "hardening_missing")
        assert result.stderr.splitlines()[-1] == (
            "apply-reviewed-patch: refused: hardening_missing: " + finding_ident(entry))
        assert rig.unchanged()


def test_duplicate_lanes_cover_one_harden_root(rig):
    for lane in ("claude-empirical", "sol"):
        write_round(rig, lane=lane, own=(finding(),))
    child(rig, finding())
    applied(rig.run(), rig, 1)


def test_late_records_publication_cli(rig):
    rig.both()
    refused(rig.run(records=False), rig, "records_unavailable")
    rig.authority = receipt_rig.ApplyAuthority(rig.tmp / "records")
    fixture = rig.authority.fixture
    for path in sorted(rig.store.rglob("review-run.json")):
        path = rig.publication_paths[path]
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        line, status = fixture.main(path, sha, path=fixture.path, pythonpath=None, context=False)
        assert status == 0, line
        assert line.startswith("ledger: written "), line
    applied(rig.run(publish=False), rig)


def test_records_adapter_exception_injected(rig):
    """port_call normalizes errors before the apply adapter sees them."""
    rig.both()
    rig.prepare_authority()
    setup = (
        "def broken_decision(*args):\n"
        "    raise RuntimeError('private adapter contents')\n"
        "apply.records_decision = broken_decision\n")
    result = rig.run(publish=False, setup=setup)
    refused(result, rig, "records_read_failed: decision: RuntimeError")
    assert "private adapter contents" not in result.stderr
    assert "Traceback" not in result.stderr
    assert rig.unchanged()


def test_records_recheck_valid_child_movement(rig):
    harden_pair(rig)
    child(rig, finding())
    fixture = rig.authority.fixture
    hook = cli_hook(fixture, "append", "--kind", "item.created", "--item", "it-second",
                    "--payload", json.dumps(dict(type="ticket", title="Another child",
                                                 source=f"it-pr:harden:{finding_ident(finding())}")))
    hook += cli_hook(fixture, "append", "--kind", "item.linked", "--item", "it-second",
                     "--payload", json.dumps(dict(rel="child-of", target="it-pr")))
    result = rig.run(publish=False, before_recheck=hook)
    refused(result, rig, "records_moved_before_apply: local evidence or records decision changed")
    assert rig.unchanged()


@pytest.mark.parametrize("case", ["unindexed", "one-family"])
def test_local_document_race_refuses_before_gate(rig, case):
    rig.both()
    rig.prepare_authority()
    path = rig.store / "sol/review-run.json"
    index = rig.store / "review-run.index"
    old_entry = index_line(rig.store, path, path.read_bytes())
    text = index.read_text().replace(old_entry, "")
    swap = ""
    if case == "one-family":
        document = json.loads((rig.store / "claude/review-run.json").read_bytes())
        document.update(round=2, cap_rounds=2)
        data = json.dumps(document).encode()
        swap = f"    Path({str(path)!r}).write_bytes({data!r})\n"
        text += index_line(rig.store, path, data)
    marker = rig.tmp / "gate-seen"
    setup = (
        "from pathlib import Path\n"
        "original_decision_for_local_race = apply.local_decision\n"
        "original_gate_for_local_race = apply.gate\n"
        "def swap_local_evidence(*args):\n"
        "    answer = original_decision_for_local_race(*args)\n"
        + swap +
        f"    Path({str(index)!r}).write_text({text!r})\n"
        "    return answer\n"
        "def observe_local_race_gate(*args):\n"
        f"    Path({str(marker)!r}).write_text('gate seen')\n"
        "    return original_gate_for_local_race(*args)\n"
        "apply.local_decision = swap_local_evidence\n"
        "apply.gate = observe_local_race_gate\n")
    result = rig.run(publish=False, setup=setup)
    reason = "receipt_not_indexed" if case == "unindexed" else "receipt_one_family_only"
    refused(result, rig, reason)
    assert not marker.exists(), "the first local-document check must refuse, not the later recheck"
    assert rig.unchanged()
