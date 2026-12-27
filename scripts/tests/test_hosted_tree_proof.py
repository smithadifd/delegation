"""A push to main skips the hosted jobs only for a tree that already passed in full.

The first part drives scripts/ci/hosted_tree_proof.py against a scratch git
repository and a stand-in for the GitHub API. One world proves; every other test
changes one thing in it and expects a full round, for the reason it names.

The second part reads the two workflows' own text: that every job obeys the
decision, that a failed or silent proof job runs them, and that no later edit
hides a check from the pull request round that main now relies on.
"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CI, LOOP = WORKFLOWS = (".github/workflows/ci.yml", ".github/workflows/loop-seats.yml")
SCRIPTS = ("scripts/ci/hosted_tree_proof.py", "scripts/ci/main_tree_proof.py")
SLUG, HEAD, OLD_BASE, BRANCH, NUMBER = "example/repository", "a" * 40, "b" * 40, "topic", 7
UBUNTU, MACOS = "ubuntu-24.04", "macos-15"

# The jobs of one real full round of each workflow, copied from hosted runs. The
# proof job did not exist then.
REAL_ROUND = {
    CI: [f"{job} ({system})" for job in (
        "ownership", "launch-kind", "scripts-tests", "lanes-tests", "lib-tests", "orchestrate-tests",
        "launch-suite", "gitdir-suite", "sandbox-suite", "pool-sandbox-suite", "pool-gate-suite",
    ) for system in (UBUNTU, MACOS)] + ["full tier"],
    LOOP: [f"{job} ({system})" for job in (
        "loop-merge", "loop-post-ready", "loop-state", "loop-seats-skills", "seats-shared",
    ) for system in (UBUNTU, MACOS)] + ["loop-roll", "seats-nested", "full tier"],
}
PROOF_JOB = "main tree proof"
RUN_IDS = {CI: 11, LOOP: 12}


def _module():
    spec = importlib.util.spec_from_file_location("hosted_tree_proof", ROOT / SCRIPTS[0])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TOOL = _module()
PROOF = TOOL.load_proof()


# ---- the scratch repository and the stand-in API ---------------------------------

class Repo:
    """A git repository holding the two workflows and the two scripts."""

    def __init__(self, path):
        self.path = path
        self.git("init", "-q")
        for name in ("README.md", *WORKFLOWS, *SCRIPTS):
            self.write(name, (ROOT / name).read_text(encoding="utf-8"))
        self.tree = self.write_tree()
        self.parent = self.commit(self.tree)
        self.pushed = self.commit(self.tree, self.parent)

    def git(self, *args):
        who = {f"GIT_{role}_{field}": "t@example.invalid" for role in ("AUTHOR", "COMMITTER")
               for field in ("NAME", "EMAIL")}
        return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=self.path, check=True,
                              capture_output=True, text=True, env={**os.environ, **who}).stdout.strip()

    def write(self, name, text):
        target = self.path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def write_tree(self):
        self.git("add", "-f", ".")
        return self.git("write-tree")

    def commit(self, tree, *parents):
        return self.git("commit-tree", tree, "-m", "x", *(word for parent in parents for word in ("-p", parent)))

    def commit_with(self, name, text):
        """(commit, tree) on the parent, with one file's text changed."""
        kept = (self.path / name).read_text(encoding="utf-8")
        self.write(name, text)
        tree = self.write_tree()
        self.write(name, kept)
        self.write_tree()
        return self.commit(tree, self.parent), tree


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    return Repo(tmp_path_factory.mktemp("repo"))


def _step(name, conclusion="success"):
    return {"name": name, "conclusion": conclusion}


def _record(base=OLD_BASE, head=HEAD, pr=NUMBER):
    return PROOF.TESTED_BASE_NAME % (base, head, pr)


def _round(workflow):
    jobs = [{"name": name, "conclusion": "success", "steps": []} for name in REAL_ROUND[workflow]]
    return jobs + [{"name": PROOF_JOB, "conclusion": "success", "steps": [_step("Check out"), _step(_record())]}]


class World:
    """Everything the decision reads, for one merge that proves."""

    def __init__(self, repo, tmp_path):
        self.repo, self.event_path = repo, tmp_path / "event.json"
        self.argv = [CI]
        self.event = {"before": repo.parent, "forced": False}
        self.environ = {
            "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_SHA": repo.pushed, "GITHUB_REPOSITORY": SLUG, "GITHUB_EVENT_PATH": str(self.event_path),
            # A closed local port, so that no fault in the code under test can send a request out.
            "GITHUB_API_URL": "https://127.0.0.1:9"}
        here = {"full_name": SLUG}
        self.pull = {
            "number": NUMBER, "merged_at": "2026-01-02T00:00:00Z", "created_at": "2026-01-01T00:00:00Z",
            "merge_commit_sha": repo.pushed, "base": {"ref": "main", "repo": here},
            "head": {"ref": BRANCH, "sha": HEAD, "repo": here}}
        self.pulls = [self.pull]
        self.head_tree = repo.tree
        self.compare = {"behind_by": 0, "total_commits": 1, "commits": [{}],
                        "files": [{"filename": "README.md", "status": "modified"}]}
        self.base_compare = {"behind_by": 0}
        self.runs = [self.new_run(RUN_IDS[path], path) for path in WORKFLOWS]
        self.jobs = {RUN_IDS[path]: _round(path) for path in WORKFLOWS}
        self.totals = {}
        self.raises = {}

    @staticmethod
    def new_run(run_id, path, **changes):
        here = {"full_name": SLUG}
        return {"id": run_id, "path": path, "event": "pull_request", "head_sha": HEAD, "head_branch": BRANCH,
                "head_repository": here, "repository": here, "created_at": "2026-01-01T00:00:01Z",
                "status": "completed", "conclusion": "success", "run_attempt": 1, **changes}

    def run(self, path=CI):
        return next(run for run in self.runs if run["id"] == RUN_IDS[path])

    def job(self, name, path=CI):
        return next(job for job in self.jobs[RUN_IDS[path]] if job["name"] == name)

    def add_run(self, path=CI, jobs=("success", "skipped"), **changes):
        """A second finished run on the head, green unless told otherwise."""
        self.runs.append(self.new_run(99, path, **changes))
        self.jobs[99] = [{"name": f"job {n}", "conclusion": result} for n, result in enumerate(jobs)]

    def push(self, sha, tree=None):
        self.environ["GITHUB_SHA"] = self.pull["merge_commit_sha"] = sha
        self.head_tree = tree or self.head_tree

    def api(self, path):
        sha = self.environ["GITHUB_SHA"]
        listed = re.fullmatch(rf"repos/{SLUG}/actions/runs/([0-9]+)/jobs\?per_page=100", path)
        if listed:
            kind, answer = "jobs", self.jobs[int(listed[1])]
            answer = {"jobs": answer, "total_count": self.totals.get(kind, len(answer))}
        else:
            kind, answer = {
                f"repos/{SLUG}/commits/{sha}/pulls?per_page=100": ("pulls", self.pulls),
                f"repos/{SLUG}/git/commits/{HEAD}": ("commit", {"sha": HEAD, "tree": {"sha": self.head_tree}}),
                f"repos/{SLUG}/compare/{self.repo.parent}...{HEAD}": ("compare", self.compare),
                f"repos/{SLUG}/compare/{OLD_BASE}...{self.repo.parent}": ("base", self.base_compare),
                f"repos/{SLUG}/actions/runs?head_sha={HEAD}&per_page=100": (
                    "runs", {"workflow_runs": self.runs, "total_count": self.totals.get("runs", len(self.runs))}),
            }[path]
        if kind in self.raises:
            raise self.raises[kind]
        return copy.deepcopy(answer)

    def decide(self, monkeypatch, connect=None):
        self.event_path.write_text(json.dumps(self.event), encoding="utf-8")
        monkeypatch.chdir(self.repo.path)  # the real git reader runs where the checkout is
        return TOOL.decide(self.argv, self.environ, connect or (lambda _base, _token: self.api))


@pytest.fixture
def world(repo, tmp_path):
    return World(repo, tmp_path)


@pytest.fixture
def full_round_for(world, monkeypatch):
    """Assert that the world gets a full round, for this reason and no other."""
    def check(reason, connect=None):
        decision = world.decide(monkeypatch, connect)
        assert decision.skip is False, "skipped a round it had to run"
        assert (decision.head, decision.run) == (None, None)
        assert reason in decision.reason
    return check


# ---- what proves -------------------------------------------------------------------

@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_a_tree_that_passed_in_full_is_proven_by_the_calling_workflows_own_run(world, monkeypatch, workflow):
    world.argv = [workflow]
    decision = world.decide(monkeypatch)
    assert decision == (True, HEAD, RUN_IDS[workflow], f"head {HEAD} run {RUN_IDS[workflow]}")


@pytest.mark.parametrize("workflow", WORKFLOWS)
@pytest.mark.parametrize("changes", [
    {}, {"event": "workflow_dispatch"}, {"head_branch": "other"}, {"created_at": "2025-01-01T00:00:00Z"}])
def test_a_green_run_beside_the_proving_run_does_not_stop_the_proof(world, monkeypatch, workflow, changes):
    world.add_run(workflow, **changes)
    assert world.decide(monkeypatch).run == RUN_IDS[CI]


def test_a_run_of_another_workflow_is_not_read(world, monkeypatch):
    world.add_run(".github/workflows/no-person.yml", conclusion="failure")
    assert world.decide(monkeypatch).skip is True


def test_the_newest_of_two_proving_runs_is_named(world, monkeypatch):
    world.runs.insert(0, world.new_run(99, CI))
    world.jobs[99] = _round(CI)
    assert world.decide(monkeypatch).run == 99


def test_299_changed_files_are_a_whole_list(world, monkeypatch):
    world.compare["files"] = [{"filename": f"f{n}"} for n in range(299)]
    assert world.decide(monkeypatch).skip is True


@pytest.mark.parametrize("name", ["scripts/cinema/x.py", "docs/.github/x", ".githubx", "scripts/ci.py"])
def test_a_name_that_only_looks_like_a_ci_folder_does_not_stop_the_proof(world, monkeypatch, name):
    world.compare["files"] = [{"filename": name}]
    assert world.decide(monkeypatch).skip is True


# ---- the call, the event and the pushed commit -------------------------------------

@pytest.mark.parametrize("argv", [
    [], [CI, LOOP], ["ci.yml"], ["./" + CI], [CI.upper()], [CI + " "], [".github/workflows/no-person.yml"]])
def test_an_argument_that_is_not_one_of_the_two_workflows_is_refused(world, full_round_for, argv):
    world.argv = argv
    full_round_for("the argument is not one of the two workflows")


@pytest.mark.parametrize("name, value", [
    ("GITHUB_EVENT_NAME", "pull_request"), ("GITHUB_EVENT_NAME", "workflow_dispatch"),
    ("GITHUB_EVENT_NAME", None), ("GITHUB_REF", "refs/heads/other"), ("GITHUB_REF", "refs/tags/main"),
    ("GITHUB_REF", None)])
def test_only_a_push_to_main_is_ever_proven(world, full_round_for, name, value):
    world.environ[name] = value
    full_round_for("not a push to refs/heads/main")


@pytest.mark.parametrize("value", ["2", "", "01", " 1", "one", None])
def test_a_rerun_on_main_runs_in_full(world, full_round_for, value):
    if value is None:
        del world.environ["GITHUB_RUN_ATTEMPT"]
    else:
        world.environ["GITHUB_RUN_ATTEMPT"] = value
    full_round_for("not this run's first attempt")


@pytest.mark.parametrize("name, value", [
    ("GITHUB_SHA", "HEAD"), ("GITHUB_SHA", "A" * 40), ("GITHUB_REPOSITORY", "example"),
    ("GITHUB_REPOSITORY", "example/repository/x")])
def test_an_unreadable_commit_or_repository_is_refused(world, full_round_for, name, value):
    world.environ[name] = value
    full_round_for("the pushed commit or the repository is unreadable")


def test_a_pushed_commit_with_no_parent_is_refused(world, repo, full_round_for):
    world.push(repo.commit(repo.tree))
    full_round_for("the pushed commit has 0 parents")


def test_a_pushed_merge_commit_is_refused(world, repo, full_round_for):
    world.push(repo.commit(repo.tree, repo.parent, repo.pushed))
    full_round_for("the pushed commit has 2 parents")


def test_a_push_of_two_commits_is_refused(world, repo, full_round_for):
    # The first of the two changed .github/, which the last commit's pull request does not show.
    before, _tree = repo.commit_with(CI, "changed\n")
    world.event["before"] = before
    full_round_for("the push did not start at the pushed commit's parent")


@pytest.mark.parametrize("value", [None, 7, "", "0" * 40])
def test_a_push_event_with_no_readable_before_is_refused(world, full_round_for, value):
    world.event["before"] = value
    full_round_for("the push did not start at the pushed commit's parent")


def test_a_push_event_that_lacks_before_is_refused(world, full_round_for):
    del world.event["before"]
    full_round_for("the push did not start at the pushed commit's parent")


@pytest.mark.parametrize("value", [True, None, 0, "false", ""])
def test_a_push_that_is_not_known_to_be_unforced_is_refused(world, full_round_for, value):
    world.event["forced"] = value
    full_round_for("the push is not known to be unforced")


def test_a_push_event_that_lacks_forced_is_refused(world, full_round_for):
    del world.event["forced"]
    full_round_for("the push is not known to be unforced")


@pytest.mark.parametrize("path, reason", [(None, "KeyError"), ("missing.json", "FileNotFoundError")])
def test_a_missing_event_file_is_refused(world, tmp_path, full_round_for, path, reason):
    if path is None:
        del world.environ["GITHUB_EVENT_PATH"]
    else:
        world.environ["GITHUB_EVENT_PATH"] = str(tmp_path / path)
    full_round_for(reason)


# ---- the pull request, the tree and the changes ------------------------------------

def test_an_altered_tree_gets_the_full_round(world, repo, full_round_for):
    altered, _tree = repo.commit_with("README.md", "altered\n")
    world.push(altered)
    full_round_for("the pushed tree is not the head's tree")


@pytest.mark.parametrize("pulls", [0, 2])
def test_a_commit_not_listed_by_exactly_one_pull_request_is_refused(world, full_round_for, pulls):
    world.pulls = [world.pull] * pulls
    full_round_for("does not list exactly one pull request")


@pytest.mark.parametrize("change, reason", [
    (lambda pull: pull.update(merged_at=None), "the pull request is not merged"),
    (lambda pull: pull.update(merge_commit_sha="c" * 40), "the pull request's merge commit is"),
    (lambda pull: pull["base"].update(ref="release"), "the pull request's base is not main"),
    (lambda pull: pull["base"].update(repo={"full_name": "example/other"}), "the pull request's base is not main"),
    (lambda pull: pull["head"].update(repo={"full_name": "fork/repository"}), "the pull request's head is not in"),
], ids=["not-merged", "other-merge-commit", "other-base", "other-repository", "fork"])
def test_a_pull_request_that_is_not_this_merge_is_refused(world, full_round_for, change, reason):
    change(world.pull)
    full_round_for(reason)


def test_a_head_that_lacks_the_previous_main_is_refused(world, full_round_for):
    world.compare["behind_by"] = 1
    full_round_for("compare behind_by 1")


@pytest.mark.parametrize("name", [
    CI, ".github/dependabot.yml", ".github", ".GitHub/workflows/x.yml", "scripts/ci/min-tests.sh", "scripts/ci",
    "Scripts/CI/x"])
@pytest.mark.parametrize("entry", [
    lambda name: {"filename": name, "status": "modified"},
    lambda name: {"filename": "moved", "status": "renamed", "previous_filename": name}], ids=["new", "old"])
def test_a_change_under_a_ci_folder_is_refused(world, full_round_for, entry, name):
    world.compare["files"].append(entry(name))
    full_round_for("NotProven: the merge changes ")


def test_a_list_of_300_changed_files_is_refused(world, full_round_for):
    world.compare["files"] = [{"filename": f"f{n}"} for n in range(300)]
    full_round_for("the compare lists 300 changed files")


@pytest.mark.parametrize("files", [None, {}, "README.md"])
def test_a_compare_with_no_list_of_files_is_refused(world, full_round_for, files):
    world.compare["files"] = files
    full_round_for("the compare lists no changed files")


@pytest.mark.parametrize("entry", [
    {}, {"filename": None}, {"filename": ""}, {"filename": 7}, {"filename": "x", "previous_filename": 7},
    {"filename": "x", "previous_filename": None}, {"filename": "x", "previous_filename": ""},
    {"filename": "x", "status": "renamed"}])
def test_a_changed_file_with_no_readable_name_is_refused(world, full_round_for, entry):
    world.compare["files"].append(entry)
    full_round_for("a changed file with an unreadable name")


@pytest.mark.parametrize("key", ["truncated", "incomplete_results"])
@pytest.mark.parametrize("value", [True, None, "false"])
def test_a_compare_that_says_it_is_cut_is_refused(world, full_round_for, key, value):
    world.compare[key] = value
    full_round_for(f"the compare says it is cut ({key})")


@pytest.mark.parametrize("change", [
    {"total_commits": 251}, {"total_commits": None}, {"commits": None}], ids=["cut", "no-total", "no-list"])
def test_a_compare_that_does_not_list_its_commits_is_refused(world, full_round_for, change):
    world.compare.update(change)
    full_round_for("the compare does not list all of its commits")


# ---- the proving runs --------------------------------------------------------------

@pytest.mark.parametrize("workflow", WORKFLOWS)
@pytest.mark.parametrize("change, reason", [
    ({"event": "push"}, "event 'push'"),
    ({"event": "workflow_dispatch"}, "event 'workflow_dispatch'"),
    ({"head_sha": "c" * 40}, "head_sha"),
    ({"head_branch": "other"}, "head_branch"),
    ({"head_repository": {"full_name": "fork/repository"}}, "head_repository"),
    ({"repository": {"full_name": "example/other"}}, "repository"),
    ({"created_at": "2025-12-31T23:59:59Z"}, "it is older than the pull request"),
], ids=["push", "dispatch", "head", "branch", "head-repository", "repository", "older"])
def test_a_run_not_bound_to_the_pull_request_proves_nothing(world, full_round_for, workflow, change, reason):
    world.run(workflow).update(change)
    full_round_for(f"{workflow} has no proving run (run {RUN_IDS[workflow]}: {reason}")


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_a_run_with_a_ref_on_its_path_proves_nothing(world, full_round_for, workflow):
    world.run(workflow)["path"] += "@refs/heads/topic"
    full_round_for(f"{workflow} has no proving run (run {RUN_IDS[workflow]}: path ")


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_each_workflow_needs_a_proving_run_of_its_own(world, full_round_for, workflow):
    # The caller's own run is there; the other workflow's is not.
    world.argv = [CI if workflow == LOOP else LOOP]
    world.runs.remove(world.run(workflow))
    full_round_for(f"{workflow} has no proving run (it has no run on the head)")


def _extra_job(jobs):
    jobs.append({"name": "new job", "conclusion": "success"})


@pytest.mark.parametrize("workflow", WORKFLOWS)
@pytest.mark.parametrize("change", [
    lambda jobs: jobs.pop(0), _extra_job, lambda jobs: jobs.append(copy.deepcopy(jobs[0]))],
    ids=["one-system-only", "extra", "doubled"])
def test_a_round_whose_jobs_are_not_the_full_set_proves_nothing(world, full_round_for, workflow, change):
    change(world.jobs[RUN_IDS[workflow]])
    full_round_for("its jobs are not those of a full round")


@pytest.mark.parametrize("name", ["full tier", PROOF_JOB])
def test_a_round_that_lacks_a_whole_job_proves_nothing(world, full_round_for, name):
    world.jobs[RUN_IDS[CI]].remove(world.job(name))
    full_round_for("its jobs are not those of a full round")


@pytest.mark.parametrize("workflow", WORKFLOWS)
@pytest.mark.parametrize("name", ["full tier", None])
def test_a_round_with_a_skipped_job_proves_nothing(world, full_round_for, workflow, name):
    world.job(name or REAL_ROUND[workflow][0], workflow)["conclusion"] = "skipped"
    full_round_for("it skipped a job")


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_a_draft_round_proves_nothing(world, full_round_for, workflow):
    # A draft round has no macOS leg, and its full tier is skipped.
    jobs = world.jobs[RUN_IDS[workflow]]
    jobs[:] = [job for job in jobs if MACOS not in job["name"]]
    world.job("full tier", workflow)["conclusion"] = "skipped"
    full_round_for("its jobs are not those of a full round")


def test_a_skipped_round_on_main_proves_nothing(world, full_round_for):
    # The head is itself a commit of main whose push round was proven and skipped.
    world.run().update(event="push", head_branch="main")
    for job in world.jobs[RUN_IDS[CI]]:
        job["conclusion"] = "success" if job["name"] == PROOF_JOB else "skipped"
    world.job(PROOF_JOB)["steps"].append(_step(f"Main tree proof: head {HEAD} run 5"))
    full_round_for("event 'push'")
    # Even counted as a pull request round it has jobs that did not run.
    world.run().update(event="pull_request", head_branch=BRANCH)
    full_round_for("it skipped a job")


# ---- the tested base ---------------------------------------------------------------

@pytest.mark.parametrize("workflow", WORKFLOWS)
@pytest.mark.parametrize("steps, reason", [
    ([], "records 0 tested bases"),
    ([_step(_record()), _step(_record())], "records 2 tested bases"),
    ([_step(_record() + " ")], "records 0 tested bases"),
    ([_step(_record().upper())], "records 0 tested bases"),
    ([_step(_record(base=OLD_BASE[:39]))], "records 0 tested bases"),
    ([_step(_record(pr="07"))], "records 0 tested bases"),
    ([_step(_record(), "failure")], "tested base step is 'failure'"),
    ([_step(_record(), "skipped")], "tested base step is 'skipped'"),
    ([_step(_record(head="c" * 40))], "recorded head"),
    ([_step(_record(pr=8))], "recorded pull request 8"),
    (None, "lists no steps"),
], ids=["absent", "doubled", "space", "case", "short", "zero", "failed", "skipped", "head", "number", "no-steps"])
def test_a_round_with_no_good_record_of_its_base_proves_nothing(world, full_round_for, workflow, steps, reason):
    world.job(PROOF_JOB, workflow)["steps"] = steps
    full_round_for(reason)


def test_a_round_that_tested_a_base_outside_main_proves_nothing(world, full_round_for):
    world.base_compare["behind_by"] = 3
    full_round_for("tested base is not proven to be in")


# ---- every other run on the head ---------------------------------------------------

@pytest.mark.parametrize("workflow", WORKFLOWS)
@pytest.mark.parametrize("change", [
    *({"conclusion": conclusion} for conclusion in (
        "cancelled", "skipped", "failure", "timed_out", "action_required", "startup_failure", "stale", "neutral",
        "a new one", "SUCCESS", None)),
    {"status": "in_progress", "conclusion": None}, {"status": "queued", "conclusion": None},
    {"status": "in_progress"}, {"status": None},
    {"event": "workflow_dispatch", "conclusion": "failure"},
    {"event": "push", "head_branch": "other", "conclusion": "failure"},
    {"path_suffix": "@refs/heads/topic", "conclusion": "failure"},
], ids=lambda change: "-".join(str(value) for value in change.values()))
def test_a_run_on_the_head_that_did_not_end_green_stops_the_proof(world, full_round_for, workflow, change):
    # The jobs are all good, so only the run's own state can refuse.
    change = dict(change)
    path = workflow + change.pop("path_suffix", "")
    world.add_run(path, **change)
    full_round_for("NotProven: run 99 on the head is ")


@pytest.mark.parametrize("workflow", WORKFLOWS)
@pytest.mark.parametrize("conclusion", [
    "cancelled", "failure", "timed_out", "action_required", "startup_failure", "stale", "neutral", "a new one", None])
def test_a_green_run_on_the_head_with_a_job_that_did_not_pass_stops_the_proof(
        world, full_round_for, workflow, conclusion):
    world.add_run(workflow, jobs=("success", conclusion))
    full_round_for("run 99 on the head has a job that is ")


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "neutral"])
def test_a_proving_round_with_a_job_that_did_not_pass_is_refused(world, full_round_for, conclusion):
    world.job("full tier")["conclusion"] = conclusion
    full_round_for(f"run 11 on the head has a job that is '{conclusion}'")


@pytest.mark.parametrize("attempt", [2, 0, None, "1", True])
@pytest.mark.parametrize("sibling", [False, True])
def test_a_rerun_on_the_head_stops_the_proof(world, full_round_for, sibling, attempt):
    if sibling:
        world.add_run(run_attempt=attempt)
    else:
        world.run()["run_attempt"] = attempt
    full_round_for(f"run {99 if sibling else 11} on the head is not a first attempt")


def test_a_run_on_the_head_with_no_jobs_stops_the_proof(world, full_round_for):
    world.add_run(jobs=())
    full_round_for("run 99 on the head lists no jobs")


@pytest.mark.parametrize("run_id", [None, "99", 0, True])
def test_a_run_on_the_head_with_no_id_stops_the_proof(world, full_round_for, run_id):
    world.add_run(id=run_id)
    full_round_for("a run on the head has no id")


# ---- errors ------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["pulls", "commit", "compare", "runs", "jobs", "base"])
@pytest.mark.parametrize("error", [OSError("HTTP Error 502"), SystemExit(3)], ids=["api", "exit"])
def test_an_error_from_any_read_is_a_full_round(world, full_round_for, kind, error):
    world.raises[kind] = error
    full_round_for(f"{type(error).__name__}: {error}")


@pytest.mark.parametrize("kind", ["runs", "jobs"])
def test_a_cut_list_is_a_full_round(world, full_round_for, kind):
    world.totals[kind] = 101
    full_round_for("is incomplete or malformed")


@pytest.mark.parametrize("change", [
    lambda world: setattr(world, "pulls", {"message": "Not Found"}),
    lambda world: setattr(world, "compare", []),
    lambda world: setattr(world, "head_tree", None),
    lambda world: world.compare.update(files=["README.md"]),
    lambda world: setattr(world, "event", []),
    lambda world: world.runs.append("run"),
    lambda world: world.run().pop("path"),
    lambda world: world.run().update(path=None),
    lambda world: world.run().update(created_at="yesterday"),
    lambda world: world.job("full tier").pop("name"),
], ids=["pulls", "compare", "tree", "file", "event", "run", "no-path", "null-path", "time", "job-name"])
def test_a_malformed_answer_is_a_full_round(world, monkeypatch, change):
    change(world)
    assert world.decide(monkeypatch).skip is False


def test_a_git_error_is_a_full_round(world, full_round_for):
    world.push("d" * 40)
    full_round_for("git cat-file failed")


def test_no_token_is_a_full_round(world, full_round_for):
    full_round_for("no GITHUB_TOKEN", connect=PROOF.github_api)


def test_no_yaml_reader_is_a_full_round(world, full_round_for, monkeypatch):
    monkeypatch.setitem(sys.modules, "yaml", None)
    full_round_for("ModuleNotFoundError: ")


def test_a_reason_is_one_printable_line(world, full_round_for):
    world.compare["files"] = [{"filename": ".github/a\n::error::b\ud800"}]
    full_round_for("NotProven: the merge changes .github/a ::error::b\\ud800")


MATRIX = "strategy: {matrix: {os: %s}}, runs-on: '${{ matrix.os }}'"


@pytest.mark.parametrize("job", [
    "{runs-on: [self-hosted, macos]}", "{runs-on: '${{ vars.RUNNER }}'}", "{runs-on: {group: large}}",
    "{uses: ./.github/workflows/other.yml}", "{runs-on: ubuntu-24.04, name: 'tier ${{ github.ref }}'}",
    "{runs-on: ubuntu-24.04, name: 7}", "{runs-on: ''}",
    "{" + MATRIX % "[a]" + ", name: tier}",
    "{strategy: {matrix: {os: [a], python: [b]}}, runs-on: '${{ matrix.os }}'}",
    "{strategy: {matrix: {system: [a]}}, runs-on: '${{ matrix.system }}'}",
    "{strategy: {matrix: {os: [a]}, max-parallel: 1}, runs-on: '${{ matrix.os }}'}",
    "{strategy: {matrix: {os: [a]}}, runs-on: a}",
    "{" + MATRIX % "['${{ vars.OS }}']" + "}",
    "{" + MATRIX % "'${{ fromJSON(vars.SYSTEMS) }}'" + "}",
])
def test_a_job_form_this_check_does_not_know_is_a_full_round(world, repo, full_round_for, job):
    world.push(*repo.commit_with(LOOP, "jobs:\n  tier: " + job + "\n"))
    full_round_for("this check does not know")


@pytest.mark.parametrize("systems", ["[]", "{a: b}"])
def test_a_job_with_no_list_of_systems_is_a_full_round(world, repo, full_round_for, systems):
    world.push(*repo.commit_with(LOOP, "jobs:\n  tier: {" + MATRIX % systems + "}\n"))
    full_round_for("job tier has no list of systems")


def test_the_job_forms_the_workflows_use_are_read():
    draft = re.search(r"os: (\$\{\{ fromJSON.*)", (ROOT / CI).read_text(encoding="utf-8"))[1]
    text = json.dumps({"jobs": {
        "plain": {"runs-on": "a"}, "named": {"runs-on": "a", "name": "full tier"},
        "listed": {"runs-on": "${{ matrix.os }}", "strategy": {"fail-fast": False, "matrix": {"os": ["a", "b"]}}},
        "draft": {"runs-on": "${{ matrix.os }}", "strategy": {"matrix": {"os": draft}}}}})
    assert TOOL.full_round(PROOF, text) == [
        "plain", "full tier", "listed (a)", "listed (b)", f"draft ({UBUNTU})", f"draft ({MACOS})"]


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_the_expected_jobs_are_those_of_a_real_full_round(workflow):
    names = TOOL.full_round(PROOF, (ROOT / workflow).read_text(encoding="utf-8"))
    assert sorted(names) == sorted([*REAL_ROUND[workflow], PROOF_JOB])


# ---- the command, as the workflows run it -------------------------------------------

def _workflow(name):
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


def _proof_steps(name):
    return _workflow(name)["jobs"]["main-tree-proof"]["steps"]


def _run_as_the_workflow_does(world, workflow, **changes):
    world.event_path.write_text(json.dumps(world.event), encoding="utf-8")
    output = world.event_path.with_name("output")
    command = shlex.split(next(step["run"] for step in _proof_steps(workflow) if step.get("id") == "decide"))
    assert command.pop(0) == "python3"
    env = {"PATH": os.environ["PATH"], **world.environ, "GITHUB_OUTPUT": str(output), **changes}
    result = subprocess.run([sys.executable, *command], cwd=world.repo.path, env=env, capture_output=True, text=True)
    return result, output.read_text(encoding="utf-8") if output.exists() else None


@pytest.mark.parametrize("workflow", WORKFLOWS)
@pytest.mark.parametrize("changes, reason", [
    ({"GITHUB_EVENT_NAME": "pull_request"}, "NotProven: not a push to refs/heads/main"),
    ({}, "NotProven: no GITHUB_TOKEN"),
], ids=["pull-request", "push"])
def test_the_command_loads_the_shared_reads_and_reaches_the_decision(world, workflow, changes, reason):
    result, output = _run_as_the_workflow_does(world, workflow, **changes)
    assert result.stdout == f"hosted tree proof: skip_long=false ({reason})\n"
    assert (result.returncode, result.stderr, output) == (0, "", "skip_long=false\nhead=\nrun=\n")
    assert not (world.repo.path / "scripts/ci/__pycache__").exists()


def test_the_command_ends_well_when_it_cannot_write_its_answer(world, tmp_path):
    result, output = _run_as_the_workflow_does(world, CI, GITHUB_OUTPUT=str(tmp_path / "missing/output"))
    assert "nothing written, so every job runs" in result.stdout
    assert (result.returncode, output) == (0, None)


def test_the_command_ends_well_when_the_shared_reads_are_missing(world, tmp_path):
    lone = tmp_path / "hosted_tree_proof.py"
    shutil.copyfile(ROOT / SCRIPTS[0], lone)
    result = subprocess.run([sys.executable, "-I", str(lone), CI], env={"PATH": os.environ["PATH"]},
                            capture_output=True, text=True)
    assert result.returncode == 0
    assert result.stdout.startswith("hosted tree proof: skip_long=false (FileNotFoundError: ")


def test_a_proven_push_writes_the_head_and_the_run(world, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(TOOL, "decide", lambda *_: TOOL.Decision(True, HEAD, 11, "x"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    assert TOOL.main() == 0
    assert (tmp_path / "output").read_text() == f"skip_long=true\nhead={HEAD}\nrun=11\n"
    assert capsys.readouterr().out == "hosted tree proof: skip_long=true (x)\n"


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_the_record_step_writes_the_test_merge_commits_base_head_and_number(tmp_path, workflow):
    # The checkout of a pull request round: a merge of the head into main, main first.
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    repo = Repo(checkout)
    base = repo.pushed
    head, tree = repo.commit_with("README.md", "changed\n")
    merge = repo.commit(tree, base, head)
    repo.git("checkout", "-q", "-f", "--detach", merge)
    event, output = tmp_path / "event.json", tmp_path / "output"
    event.write_text(json.dumps({"pull_request": {"number": NUMBER, "head": {"sha": head}}}), encoding="utf-8")
    command = shlex.split(next(step["run"] for step in _proof_steps(workflow) if step.get("id") == "record"))
    assert command.pop(0) == "python3"
    env = {"PATH": os.environ["PATH"], "GITHUB_EVENT_NAME": "pull_request", "GITHUB_SHA": merge,
           "GITHUB_EVENT_PATH": str(event), "GITHUB_OUTPUT": str(output)}
    result = subprocess.run([sys.executable, *command], cwd=checkout, env=env, capture_output=True, text=True)
    written = output.read_text(encoding="utf-8") if output.exists() else None
    assert written == f"base={base}\nhead={head}\npr={NUMBER}\n", result.stdout + result.stderr
    assert (result.returncode, result.stderr) == (0, "")


# ---- the workflows' own text -------------------------------------------------------

JOB_IF = ("${{ !cancelled() && !github.event.repository.private && (needs.main-tree-proof.result != 'success' || "
          "needs.main-tree-proof.outputs.skip_long != 'true') }}")
JOB_IF_NOT_DRAFT = ("${{ !cancelled() && !github.event.repository.private && "
                    "(needs.main-tree-proof.result != 'success' || "
                    "needs.main-tree-proof.outputs.skip_long != 'true') && "
                    "(github.event_name != 'pull_request' || !github.event.pull_request.draft) }}")
NOT_ON_A_DRAFT = {"full-tier", "seats-nested"}
STEP_IFS = {"${{ !cancelled() }}", "${{ !cancelled() && steps.evidence.outcome == 'success' }}",
            "${{ runner.os == 'Linux' }}"}

# Every line outside the proof job that may name the GitHub context or a GITHUB_
# variable. A push to main can skip a round because the pull request round did the
# same work, so no step may do its work on a push only. A new line here needs that
# question answered first.
GITHUB_LINES = set("""\
  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
        os: ${{ fromJSON((github.event_name != 'pull_request' || !github.event.pull_request.draft) && '["ubuntu-24.04", "macos-15"]' || '["ubuntu-24.04"]') }}
          HEAD_SHA: ${{ github.event.pull_request.head.sha || github.sha }}
          name: evidence-${{ github.job }}-${{ runner.os }}-${{ github.run_id }}-${{ github.run_attempt }}
              'repository': e['GITHUB_REPOSITORY'], 'sha': sha, 'head_sha': e['HEAD_SHA'],
              'run_id': e['GITHUB_RUN_ID'], 'run_attempt': e['GITHUB_RUN_ATTEMPT'],
              'job': e['GITHUB_JOB'], 'os': e['RUNNER_OS']}) + '\\n')
          workspace, home = e['GITHUB_WORKSPACE'], e['HOME']
          private = [v for v in (socket.gethostname(), e['HOME'], e['GITHUB_WORKSPACE']) if v]
""".splitlines()) | {"    if: " + JOB_IF, "    if: " + JOB_IF_NOT_DRAFT}


def _expected_proof_job(workflow):
    return {
        "name": "main tree proof",
        "if": "${{ !github.event.repository.private }}",
        "runs-on": "ubuntu-24.04",
        "timeout-minutes": 10,
        "permissions": {"contents": "read", "actions": "read", "pull-requests": "read"},
        "outputs": {"skip_long": "${{ steps.decide.outputs.skip_long }}"},
        "steps": [
            {"name": "Check out", "uses": "actions/checkout@v7", "with": {"persist-credentials": False}},
            {"name": "Python", "uses": "actions/setup-python@v6", "with": {"python-version": "3.13"}},
            {"name": "PyYAML for the job names (push only)", "if": "${{ github.event_name == 'push' }}",
             "continue-on-error": True, "run": "python3 -I -m pip install pyyaml==6.0.3"},
            {"name": "Decide whether the pushed tree already passed in full", "id": "decide",
             "continue-on-error": True, "env": {"GITHUB_TOKEN": "${{ github.token }}"},
             "run": f"python3 -I scripts/ci/hosted_tree_proof.py {workflow}"},
            {"name": "Main tree proof: head ${{ steps.decide.outputs.head }} run ${{ steps.decide.outputs.run }}",
             "if": "${{ steps.decide.outputs.skip_long == 'true' }}",
             "run": 'echo "Every other job is skipped on this push. '
                    'The run named above passed them on the same tree."'},
            {"name": "Record the tested merge commit (pull request only)", "id": "record",
             "if": "${{ github.event_name == 'pull_request' }}", "continue-on-error": True,
             "run": "python3 -I scripts/ci/main_tree_proof.py --record"},
            {"name": "Main tree proof tested base ${{ steps.record.outputs.base }} "
                     "head ${{ steps.record.outputs.head }} pr ${{ steps.record.outputs.pr }}",
             "if": "${{ steps.record.outputs.base != '' && steps.record.outputs.head != '' "
                   "&& steps.record.outputs.pr != '' }}",
             "run": 'echo "This step\'s name records the tested merge commit\'s base and head '
                    'and the pull request number."'},
        ],
    }


def _condition_problems(text):
    """Jobs that do not wait for the proof job, or whose condition is not the exact one."""
    return [job_id for job_id, job in yaml.safe_load(text)["jobs"].items() if job_id != "main-tree-proof" and (
        job.get("needs") != "main-tree-proof"
        or job.get("if") != (JOB_IF_NOT_DRAFT if job_id in NOT_ON_A_DRAFT else JOB_IF))]


def _step_if_problems(text):
    return [step["if"] for job_id, job in yaml.safe_load(text)["jobs"].items() if job_id != "main-tree-proof"
            for step in job["steps"] if "if" in step and step["if"] not in STEP_IFS]


def _github_line_problems(text):
    """Lines outside the proof job that hold `github` and are not in the pinned set."""
    problems, job = [], None
    for line in text.splitlines():
        if re.match(r" {0,2}[^\s#]", line):  # a top-level key or a job's key, quoted or not
            job = line.strip()
        if (job != "main-tree-proof:" and "github" in line.casefold() and not line.lstrip().startswith("#")
                and line not in GITHUB_LINES):
            problems.append(line.strip())
    return problems


def _continue_on_error_places(text):
    found = []
    for job_id, job in yaml.safe_load(text)["jobs"].items():
        found += [job_id] if "continue-on-error" in job else []
        found += [(job_id, step.get("name")) for step in job["steps"] if "continue-on-error" in step]
    return found


@pytest.fixture(params=WORKFLOWS)
def text(request):
    return (ROOT / request.param).read_text(encoding="utf-8")


def _edit(text, old, new):
    assert old in text
    return text.replace(old, new, 1)


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_the_proof_job_is_exact(workflow):
    assert _workflow(workflow)["jobs"]["main-tree-proof"] == _expected_proof_job(workflow)


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_the_proof_jobs_two_step_names_have_the_grammar_readers_match(workflow):
    values = {"steps.decide.outputs.head": HEAD, "steps.decide.outputs.run": "11",
              "steps.record.outputs.base": OLD_BASE, "steps.record.outputs.head": HEAD, "steps.record.outputs.pr": "7"}
    names = [re.sub(r"\$\{\{ (.*?) \}\}", lambda found: values[found[1]], step["name"])
             for step in _proof_steps(workflow)]
    assert [n for n, name in enumerate(names) if PROOF.MARKER.fullmatch(name)] == [4]
    assert [n for n, name in enumerate(names) if PROOF.TESTED_BASE.fullmatch(name)] == [6]
    assert _workflow(workflow)["jobs"]["main-tree-proof"]["name"] == PROOF.PROOF_JOB_NAME


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_every_python_call_of_the_proof_job_is_isolated(workflow):
    calls = [step["run"] for step in _proof_steps(workflow) if "python" in step.get("run", "")]
    assert len(calls) == 3
    assert [call for call in calls if not call.startswith("python3 -I ") or call.count("python3") != 1] == []


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_both_workflows_can_be_started_by_hand(workflow):
    triggers = _workflow(workflow)["on"]
    assert triggers["workflow_dispatch"] is None
    assert triggers["push"] == {"branches": ["main"]}


def test_every_other_job_obeys_the_proof_job(text):
    assert _condition_problems(text) == []


@pytest.mark.parametrize("old, new", [
    ("    needs: main-tree-proof\n", ""),
    ("needs.main-tree-proof.result != 'success' || ", ""),
    ("!cancelled() && !github", "!github"),
    (" || needs.main-tree-proof.outputs.skip_long != 'true'", ""),
    ("skip_long != 'true'", "skip_long == 'false'"),
    ("!github.event.repository.private && (needs", "(needs"),
], ids=["needs", "failed-proof", "cancelled", "output", "empty-output", "private"])
def test_a_job_off_its_condition_is_found(text, old, new):
    assert len(_condition_problems(_edit(text, old, new))) == 1


def test_every_step_condition_is_a_known_one(text):
    assert _step_if_problems(text) == []


@pytest.mark.parametrize("condition", [
    "${{ github.event_name == 'push' }}", "${{ failure() }}", "${{ !cancelled() && env.ON_MAIN }}"])
def test_a_new_step_condition_is_found(text, condition):
    edited = text + "      - name: New\n        if: " + condition + "\n        run: 'true'\n"
    assert _step_if_problems(edited) == [condition]


def test_every_line_that_reads_the_github_context_is_a_known_one(text):
    assert _github_line_problems(text) == []


@pytest.mark.parametrize("line", [
    "          if [ -z \"$GITHUB_BASE_REF\" ]; then exit 1; fi",
    "          test '${{ github['event_name'] }}' != push",
    "          test '${{ GitHub.event_name }}' != push",
    "          echo '${{ toJSON(github) }}'",
], ids=["alias", "indexed", "dotted", "whole"])
def test_a_new_read_of_the_event_in_a_run_block_is_found(text, line):
    edited = text + "      - name: New\n        run: |\n" + line + "\n"
    assert _github_line_problems(edited) == [line.strip()]


@pytest.mark.parametrize("line", [
    "          ON: $GITHUB_HEAD_REF",
    "          ON: ${{ github['event_name'] }}",
    "          HEAD_SHA: ${{ github.event.pull_request.base.sha || github.sha }}",
], ids=["alias", "indexed", "one-word-altered"])
def test_a_new_read_of_the_event_in_an_env_block_is_found(text, line):
    edited = text + "      - name: New\n        env:\n" + line + "\n        run: 'true'\n"
    assert _github_line_problems(edited) == [line.strip()]


def test_a_job_with_a_quoted_name_after_the_proof_job_is_scanned(text):
    edited = _edit(text, "  main-tree-proof:\n", "  main-tree-proof:\n  \"new\":\n    if: ${{ github.actor }}\n")
    assert "if: ${{ github.actor }}" in _github_line_problems(edited)


def test_only_the_proof_job_may_go_on_after_an_error(text):
    assert _continue_on_error_places(text) == [
        ("main-tree-proof", "PyYAML for the job names (push only)"),
        ("main-tree-proof", "Decide whether the pushed tree already passed in full"),
        ("main-tree-proof", "Record the tested merge commit (pull request only)")]


@pytest.mark.parametrize("old, new, place", [
    ("  full-tier:\n", "  full-tier:\n    continue-on-error: true\n", "full-tier"),
    ("      - name: Full tier\n", "      - name: Full tier\n        continue-on-error: false\n",
     ("full-tier", "Full tier"))], ids=["job", "step"])
def test_going_on_after_an_error_anywhere_else_is_found(text, old, new, place):
    assert _continue_on_error_places(_edit(text, old, new))[3:] == [place]
