"""A draft round of the hosted workflows never certifies a head for a merge.

A draft pull request skips the job named "full tier". The merge tool refuses a
round with a required job skipped, so that job must be among the jobs the tool
requires. The tool requires every job of a workflow whose long jobs it cannot
resolve; once scripts/ci/suite-inventory.txt resolves for ci.yml, it requires
only the jobs marked long there, and full-tier must be one of them.

Every answer here comes from scripts/review_receipts.py itself, read from this
checkout's own workflow and inventory files.
"""
import importlib.util
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
FULL_TIER = "full tier"
WITH_FULL_TIER = {".github/workflows/ci.yml", ".github/workflows/loop-seats.yml"}
SLUG, HEAD = "example/repository", "a" * 40


def _tool():
    spec = importlib.util.spec_from_file_location("draft_round_receipts", ROOT / "scripts/review_receipts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tree(tool, repo):
    """(git directory, tree) of a scratch repository holding the files the tool reads."""
    def git(*args):
        return subprocess.run(
            ["git", "-c", "core.autocrlf=false", *args], cwd=repo, check=True, capture_output=True, text=True,
        ).stdout.strip()

    files = [path for path in (ROOT / tool.WORKFLOW_DIRECTORY).iterdir() if path.is_file()]
    files += [ROOT / path for path in tool.LONG_SUITE_INVENTORIES.values() if (ROOT / path).is_file()]
    git("init", "-q")
    for source in files:
        target = repo / source.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    git("add", "-f", ".")
    return str(repo / ".git"), git("write-tree")


def test_a_draft_round_never_certifies_because_full_tier_is_required(tmp_path, monkeypatch):
    tool = _tool()
    git_dir, tree = _tree(tool, tmp_path)
    required = tool._required_jobs_at(git_dir, tree)
    checker = tool._suite_inventory_checker()
    names = {
        path: [job.get("name", job_id)
               for job_id, job in dict(checker._parse_jobs_from_yaml(tool._blob_text(git_dir, tree, path))).items()]
        for path in tool._workflow_paths(git_dir, tree)
    }
    holders = sorted(path for path, jobs in names.items() if FULL_TIER in jobs)
    assert WITH_FULL_TIER <= set(holders), f"a hosted workflow lost its {FULL_TIER!r} job: {holders}"

    for path in holders:
        resolved = required.get(path)  # None: the tool requires every job of the run
        assert resolved is None or FULL_TIER in resolved, (
            f"{path}: the merge tool requires only {sorted(resolved)}, not {FULL_TIER!r}, "
            "so a draft round can certify; mark full-tier long in scripts/ci/suite-inventory.txt")

        # The tool's own verdict on a round of this workflow, with the job run and then skipped.
        run = {"id": 1, "head_sha": HEAD, "path": path, "status": "completed", "conclusion": "success",
               "created_at": "2026-01-01T00:00:00Z"}
        jobs = [{"name": name, "conclusion": "success"} for name in names[path]]
        monkeypatch.setattr(tool, "_json_pages", lambda _condition, endpoint: (
            [{"jobs": jobs}] if "/jobs?" in endpoint else [{"workflow_runs": [run]}]))
        assert tool.post_ready_runs_green(SLUG, 1, HEAD, required, {}) == {path: [run]}
        jobs[names[path].index(FULL_TIER)]["conclusion"] = "skipped"
        with pytest.raises(tool.Refusal, match=f"job {FULL_TIER} conclusion='skipped'"):
            tool.post_ready_runs_green(SLUG, 1, HEAD, required, {})
