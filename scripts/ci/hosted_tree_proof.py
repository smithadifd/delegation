#!/usr/bin/env python3
"""Decide whether a push to main may skip the hosted test jobs.

    python3 -I scripts/ci/hosted_tree_proof.py WORKFLOW

WORKFLOW is the calling workflow, .github/workflows/ci.yml or
.github/workflows/loop-seats.yml. Its `main-tree-proof` job runs this, and every
other job of it is skipped when `skip_long` is `true`.

skip_long is `true` only when every clause holds, for both workflows:

  (a) The event is a push to refs/heads/main, and this is the run's first
      attempt. A re-run on main always runs in full.
  (b) The pushed commit has one parent P. The push event's `before` is P and its
      `forced` is false, so P is where main was before this push. Exactly one
      pull request lists the commit: merged as it, into main, from a branch of
      this repository.
  (c) The pushed tree is the tree of the pull request's head.
  (d) P is in the head.
  (e) The head's changes over P are a complete list of fewer than 300 files, none
      of them, by new or old name, under .github/ or scripts/ci/.
  (f) Each workflow has a proving run on the head: a pull request run of that
      workflow, bound to this pull request and created after it, whose jobs are
      exactly the jobs a full round of the workflow at the pushed commit has,
      each one once and each one a success.
  (g) That run recorded, in its own proof job, that it tested the head merged into
      P or into an ancestor of P.
  (h) Every run of either workflow on the head, whatever its event or branch,
      completed with success on its first attempt, and each of its jobs ended in
      success or was skipped. GitHub shows only the latest attempt, so a re-run
      could hide a red first one.

Anything else is `false`, and so is every error: an API, git or parse error, a
missing token, a missing PyYAML, a workflow form this file does not know. The
command always exits 0, so a fault here runs the tests and cannot turn main red.
It writes `skip_long`, `head` and `run` to GITHUB_OUTPUT; `run` is the calling
workflow's own proving run, which the job's marker step names.

main_tree_proof.py, beside this file, holds the reads both proofs share and the
grammar of the two step names. It is loaded by its path: under -I Python does not
look in the script's own folder.
"""
from __future__ import annotations

from collections import namedtuple
import importlib.util
import json
import os
from pathlib import Path
import re
import sys

WORKFLOWS = (".github/workflows/ci.yml", ".github/workflows/loop-seats.yml")
# A merge that changes either folder never feeds a skip.
CI_FOLDERS = (".github/", "scripts/ci/")
# The `os` list of a job that runs on every system only when the pull request is
# not a draft. The first list is the full round's.
DRAFT_SYSTEMS = re.compile(
    r"\$\{\{ fromJSON\(\(github\.event_name != 'pull_request' \|\| !github\.event\.pull_request\.draft\)"
    r" && '(\[[^']*\])' \|\| '\[[^']*\]'\) \}\}")

Decision = namedtuple("Decision", "skip head run reason")


def load_proof():
    """main_tree_proof.py from beside this file."""
    path = Path(__file__).resolve().parent / "main_tree_proof.py"
    spec = importlib.util.spec_from_file_location("main_tree_proof", path)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def _check_event(proof, path, parent):
    """Clause (b), the push event: main moved from the parent to this commit."""
    with open(path, encoding="utf-8") as handle:
        event = json.load(handle)
    if event.get("before") != parent:
        raise proof.NotProven("the push did not start at the pushed commit's parent")
    if event.get("forced") is not False:
        raise proof.NotProven("the push is not known to be unforced")


def _check_changes(proof, compare):
    """Clause (e), on the compare of the parent and the head."""
    for key in ("truncated", "incomplete_results"):
        if compare.get(key, False) is not False:
            raise proof.NotProven("the compare says it is cut (%s)" % key)
    commits = compare.get("commits")
    if not isinstance(commits, list) or compare.get("total_commits") != len(commits):
        raise proof.NotProven("the compare does not list all of its commits")
    files = compare.get("files")
    if not isinstance(files, list):
        raise proof.NotProven("the compare lists no changed files")
    if len(files) >= proof.CHANGED_FILES_CAP:
        raise proof.NotProven("the compare lists %d changed files, so the list may be cut" % len(files))
    for entry in files:
        names = [entry.get("filename")]
        if "previous_filename" in entry or entry.get("status") == "renamed":
            names.append(entry.get("previous_filename"))
        for name in names:
            if not isinstance(name, str) or not name:
                raise proof.NotProven("the compare lists a changed file with an unreadable name")
            # The added slash also catches a file that takes a folder's place.
            if (name.casefold() + "/").startswith(CI_FOLDERS):
                raise proof.NotProven("the merge changes %s" % name)


def full_round(proof, text):
    """The job names of a full round of the workflow, one for each system a job runs on."""
    import yaml  # not in the standard library, so a missing copy only means not proven

    def literal(value):
        if not isinstance(value, str) or not value or "${{" in value:
            raise proof.NotProven("a job has a form this check does not know: %r" % (value,))
        return value

    names = []
    for job_id, job in yaml.safe_load(text)["jobs"].items():
        if "strategy" not in job:
            literal(job.get("runs-on"))
            names.append(literal(job.get("name", job_id)))
            continue
        strategy = job["strategy"]
        if (job.get("runs-on") != "${{ matrix.os }}" or "name" in job
                or not strategy.keys() <= {"fail-fast", "matrix"} or strategy["matrix"].keys() != {"os"}):
            raise proof.NotProven("job %s has a matrix form this check does not know" % job_id)
        systems = strategy["matrix"]["os"]
        if isinstance(systems, str):
            draft = DRAFT_SYSTEMS.fullmatch(systems)
            if draft is None:
                raise proof.NotProven("job %s has an os expression this check does not know" % job_id)
            systems = json.loads(draft.group(1))
        if not isinstance(systems, list) or not systems:
            raise proof.NotProven("job %s has no list of systems" % job_id)
        names.extend("%s (%s)" % (literal(job_id), literal(system)) for system in systems)
    return names


def _jobs_of_green_run(proof, api, slug, run):
    """Clause (h) for one run: its jobs, when the run and all of them passed."""
    run_id = run.get("id")
    if not proof._count(run_id) or run_id <= 0:
        raise proof.NotProven("a run on the head has no id")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise proof.NotProven("run %d on the head is %r, %r" % (run_id, run.get("status"), run.get("conclusion")))
    if not proof._count(run.get("run_attempt")) or run["run_attempt"] != 1:
        raise proof.NotProven("run %d on the head is not a first attempt" % run_id)
    jobs = proof._listed(api("repos/%s/actions/runs/%d/jobs?per_page=%d" % (slug, run_id, proof.PAGE)),
                         "jobs", "run %d's job list" % run_id)
    if not jobs:
        raise proof.NotProven("run %d on the head lists no jobs" % run_id)
    for job in jobs:
        if job.get("conclusion") not in ("success", "skipped"):
            raise proof.NotProven("run %d on the head has a job that is %r" % (run_id, job.get("conclusion")))
    return jobs


def _prove(proof, argv, environ, connect, git):
    if len(argv) != 1 or argv[0] not in WORKFLOWS:
        raise proof.NotProven("the argument is not one of the two workflows")
    if environ.get("GITHUB_EVENT_NAME") != "push" or environ.get("GITHUB_REF") != proof.MAIN_REF:
        raise proof.NotProven("not a push to %s" % proof.MAIN_REF)
    if environ.get("GITHUB_RUN_ATTEMPT") != "1":
        raise proof.NotProven("not this run's first attempt")
    sha, slug = environ["GITHUB_SHA"], environ["GITHUB_REPOSITORY"]
    if not proof.OID.fullmatch(sha) or not proof.SLUG.fullmatch(slug):
        raise proof.NotProven("the pushed commit or the repository is unreadable")

    tree, parents = proof.pushed_commit(git, sha)
    if len(parents) != 1:
        raise proof.NotProven("the pushed commit has %d parents" % len(parents))
    parent = parents[0]
    _check_event(proof, environ["GITHUB_EVENT_PATH"], parent)

    api = connect(environ.get("GITHUB_API_URL", "https://api.github.com"), environ.get("GITHUB_TOKEN"))
    head, branch, created, number = proof._merged_pull(api, slug, sha)
    if proof._head_tree(api, slug, head) != tree:
        raise proof.NotProven("the pushed tree is not the head's tree")
    _check_changes(proof, proof._parent_in_head(api, slug, parent, head))

    expected = {path: sorted(full_round(proof, git("cat-file", "blob", "%s:%s" % (sha, path))))
                for path in WORKFLOWS}
    proving = {path: [] for path in WORKFLOWS}
    why_not = {path: "it has no run on the head" for path in WORKFLOWS}
    for run in proof._listed(api("repos/%s/actions/runs?head_sha=%s&per_page=%d" % (slug, head, proof.PAGE)),
                             "workflow_runs", "the run list of the head"):
        # GitHub may add `@` and a ref to the path. Such a run still has to be green.
        path = run["path"].split("@")[0]
        if path not in WORKFLOWS:
            continue
        jobs = _jobs_of_green_run(proof, api, slug, run)
        problem = proof.binding_problem(run, head, branch, slug)
        if problem is None and run["path"] != path:
            problem = "path %r" % run["path"]
        if problem is None and proof._time(run.get("created_at"), "workflow_run.created_at") < created:
            problem = "it is older than the pull request"
        if problem is None and sorted(job["name"] for job in jobs) != expected[path]:
            problem = "its jobs are not those of a full round"
        if problem is None and any(job["conclusion"] != "success" for job in jobs):
            problem = "it skipped a job"
        if problem is None:
            problem = proof.tested_base_problem(api, slug, run, jobs, number, parent)
        if problem is None:
            proving[path].append(run["id"])
        else:
            why_not[path] = "run %d: %s" % (run["id"], problem)
    for path in WORKFLOWS:
        if not proving[path]:
            raise proof.NotProven("%s has no proving run (%s)" % (path, why_not[path]))
    run_id = max(proving[argv[0]])
    return Decision(True, head, run_id, "head %s run %d" % (head, run_id))


def decide(argv, environ, connect=None, git=None) -> Decision:
    """The decision for one run. Never raises: any error reads as not proven."""
    try:
        proof = load_proof()
        return _prove(proof, argv, environ, connect or proof.github_api, git or proof.run_git)
    except (Exception, SystemExit) as exc:
        # One printable line: a file name in the message must not start a line of its own
        # in the log, or stop the print.
        reason = " ".join(("%s: %s" % (type(exc).__name__, exc)).split())
        return Decision(False, None, None, reason.encode("ascii", "backslashreplace").decode())


def main() -> int:
    decision = decide(sys.argv[1:], os.environ)
    if decision.skip:
        lines = "skip_long=true\nhead=%s\nrun=%d\n" % (decision.head, decision.run)
    else:
        lines = "skip_long=false\nhead=\nrun=\n"
    print("hosted tree proof: %s (%s)" % (lines.split("\n")[0], decision.reason))
    try:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
            handle.write(lines)
    except (KeyError, OSError) as exc:
        print("hosted tree proof: nothing written, so every job runs (%s)" % type(exc).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
