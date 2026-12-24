#!/usr/bin/env python3
"""The main tree proof: whether a push to main may skip ci.yml's long tier.

Every squash merge to main pushes a commit whose tree is, almost always, the
tree of the merged pull request head, and that head already had a full green
ci.yml run. This module decides, in ci.yml's `main-tree-proof` job, whether
the long tier has already passed on the pushed tree, and it holds the one
predicate every reader of a ci.yml push run on main uses to accept a skipped
job. It is stdlib only, so standalone CI readers can run it without starting
scripts/review_receipts.py. The merge entry is scripts/merge-pr.sh; its review
gate validates the proof marker when accepting skipped main jobs.

The decision (run with no arguments, in the job). skip_long is `true` only
when every clause holds; anything else is `false`:

  (a) the event is `push` and the ref is `refs/heads/main`. Any other event
      is `false` before any API call.
  (e) the pushed commit has exactly one parent P, and
      `compare/P...<head>` reads `behind_by` 0: P is in the head.
  (g) that same compare's `files` list, the head's changes over P, is a
      list of fewer than CHANGED_FILES_CAP (300) entries, and no entry's
      `filename` or `previous_filename` is .github/workflows/ci.yml or under
      scripts/ci/ (compared case-insensitively). GitHub's compare lists at
      most 300 files, so a list of 300 may be cut. A merge that changes the
      workflow or this proof's own code wrote its pull request run's record
      with code main did not yet carry, so it never feeds a skip.
  (b) `commits/<sha>/pulls` lists exactly one pull request, and it is merged,
      its number is a positive integer N, its merge_commit_sha is the pushed
      sha, its base is `main` of this repository and its head is in this
      repository.
  (c) the pushed commit's tree equals the head commit's tree.
  (d) a ci.yml run on the head, bound as scripts/merge_pr_runs.py binds a run
      (event pull_request, head_sha the head, head_branch the pull request's
      head branch, head_repository and repository both this repository),
      created at or after the pull request's created_at, completed with
      conclusion success, has every inventory-long job (read at the pushed
      commit from scripts/ci/suite-inventory.txt and ci.yml) exactly once
      with conclusion success. A skipped job is not a success, and a push
      run is never read, so one proven skip cannot prove the next.
      No bound ci.yml run on the head, whatever its creation time, may have
      a run or job conclusion in RED_CONCLUSIONS.
  (f) that same run's job list (the one (d) read) holds exactly one job
      named PROOF_JOB_NAME, with conclusion success, and exactly one of its
      steps fullmatches TESTED_BASE, with conclusion success: the record
      `Main tree proof tested base <B> head <H> pr <N>` that the run's own
      `--record` step wrote. H is the run's head_sha (so the head), N is the
      merged pull request's number, compared as an int, and B is P or one
      of P's ancestors: `compare/B...P` reads `behind_by` 0. A pull_request
      run tests the head merged into its base as of the run's creation; B is
      that base, so with B in P and P in the head the tested tree is the
      head's tree, which (c) makes the pushed tree.

The pushed commit is read with git from the checkout (`git cat-file commit`
and `git cat-file blob`, by sha); everything else is read from the GitHub
REST API with urllib and the job's own token (GITHUB_TOKEN). Any API, git,
parse or tool error, a missing token or a missing PyYAML (the inventory
checker needs it to resolve job names) is `false`. The command always exits
0 and writes `skip_long`, `head` and `run` to GITHUB_OUTPUT, so a GitHub
hiccup runs the long tier and cannot turn main red.

The record (`--record`, in the job, on a pull_request event only). The
checkout is the test merge commit, fetched at depth 1, so its parents are
read from the raw commit object (`git cat-file commit HEAD`), never with
`rev-parse HEAD^1` (a shallow tip is grafted parentless). HEAD must be
GITHUB_SHA and have exactly two parents, and the second parent must be the
event's `pull_request.head.sha`. Then base (the first parent), head (the
second) and pr (the event's `pull_request.number`) are checked against the
TESTED_BASE grammar and written to GITHUB_OUTPUT together, in one write; on
any failed check nothing is written. It always exits 0. The next step's
name carries the three values, and the jobs API reports that evaluated name,
fixed for the run.

The marker. On `true` the job runs one step whose name is the marker,
`Main tree proof: head <40 lowercase hex> run <digits>`, fullmatched by
MARKER: the head and the bound run that proved it.

The reader predicate (no inventory read). In a completed ci.yml push run, a
job with conclusion `skipped` is proven only when exactly one job is named
PROOF_JOB_NAME with conclusion success, and exactly one of that job's steps
fullmatches MARKER, with conclusion success. No ci.yml job is skipped on a
push otherwise, so "any skipped job" is exact. `unproven_skips` returns the
skipped job names a reader must refuse; scripts/review_receipts.py's train
readers use it, and standalone readers can call `--read-run`. The merge path
is scripts/merge-pr.sh, whose review gate checks the same marker grammar.

Usage:
  main_tree_proof.py               decide, in the main-tree-proof job
  main_tree_proof.py --record      record the tested merge commit, on a
                                   pull_request event
  main_tree_proof.py --read-run    stdin: `gh run view --json jobs` output;
                                   prints `none`, `proven`,
                                   `unproven <job>[,<job>...]` or `unreadable`
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.request
from collections import namedtuple
from datetime import datetime

# The proof job's id in ci.yml and its display name in the jobs API.
PROOF_JOB_ID = "main-tree-proof"
PROOF_JOB_NAME = "main tree proof"
# The marker step's name grammar, matched whole.
MARKER = re.compile(r"Main tree proof: head [0-9a-f]{40} run [0-9]+")
# The record step's name grammar, matched whole: the tested merge commit's
# first parent (the base), its second parent (the head) and the pull request
# number, a positive integer with no leading zero.
TESTED_BASE = re.compile(r"Main tree proof tested base ([0-9a-f]{40}) head ([0-9a-f]{40}) pr ([1-9][0-9]*)")
TESTED_BASE_NAME = "Main tree proof tested base %s head %s pr %s"
PR_NUMBER = re.compile(r"[1-9][0-9]*")
# The workflow this proof is for, and the files that name its long jobs.
CI_WORKFLOW_PATH = ".github/workflows/ci.yml"
INVENTORY_PATH = "scripts/ci/suite-inventory.txt"
# Clause (g): a merge touching either never feeds a skip.
PROOF_CODE_PREFIX = "scripts/ci/"
# GitHub's compare lists at most this many changed files, so a list this
# long may be cut (REST "Compare two commits").
CHANGED_FILES_CAP = 300
MAIN_REF = "refs/heads/main"
MAIN_BRANCH = "main"
# A completed run or job with one of these conclusions is an observed
# failure (scripts/train_pr.py's and scripts/review_receipts.py's set).
RED_CONCLUSIONS = ("failure", "timed_out", "startup_failure", "action_required")
OID = re.compile(r"[0-9a-f]{40}")
SLUG = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
PAGE = 100

Decision = namedtuple("Decision", "skip head run reason")


class NotProven(Exception):
    """One clause of the proof does not hold, or could not be read."""


# ---- the reader predicate ------------------------------------------------

def _conclusion(item):
    value = item.get("conclusion") if isinstance(item, dict) else None
    return value.lower() if isinstance(value, str) else None


def skip_proven(jobs) -> bool:
    """True when exactly one job is the proof job with conclusion success and
    exactly one of its steps fullmatches MARKER, with conclusion success."""
    if not isinstance(jobs, list):
        return False
    proof = [job for job in jobs if isinstance(job, dict) and job.get("name") == PROOF_JOB_NAME]
    if len(proof) != 1 or _conclusion(proof[0]) != "success":
        return False
    steps = proof[0].get("steps")
    if not isinstance(steps, list):
        return False
    markers = [step for step in steps
               if isinstance(step, dict) and isinstance(step.get("name"), str)
               and MARKER.fullmatch(step["name"])]
    return len(markers) == 1 and _conclusion(markers[0]) == "success"


def skipped_jobs(jobs) -> list:
    """The names of the jobs with conclusion `skipped`, in order."""
    return [job.get("name") if isinstance(job.get("name"), str) else "<unnamed>"
            for job in jobs if isinstance(job, dict) and _conclusion(job) == "skipped"]


def unproven_skips(jobs) -> list:
    """The skipped job names of a ci.yml push run that no valid marker proves.

    Empty when no job was skipped or the skip is proven. A job list that is
    not a list reads as one unproven entry, never as none."""
    if not isinstance(jobs, list):
        return ["<unreadable job list>"]
    skipped = skipped_jobs(jobs)
    if not skipped or skip_proven(jobs):
        return []
    return skipped


def read_run(text: str) -> str:
    """`--read-run`: the verdict line for one `gh run view --json jobs` document."""
    try:
        doc = json.loads(text)
    except ValueError:
        return "unreadable"
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, list) or any(not isinstance(job, dict) for job in jobs):
        return "unreadable"
    if not skipped_jobs(jobs):
        return "none"
    unproven = unproven_skips(jobs)
    if not unproven:
        return "proven"
    return "unproven " + ",".join(unproven)


# ---- the decision --------------------------------------------------------

def _time(value, field):
    if not isinstance(value, str):
        raise NotProven("%s is missing" % field)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise NotProven("%s is not an ISO time" % field) from exc
    if parsed.tzinfo is None:
        raise NotProven("%s has no time zone" % field)
    return parsed


def _count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _full_name(value):
    return value.get("full_name") if isinstance(value, dict) else None


def _same_repository(value, slug) -> bool:
    name = _full_name(value)
    return isinstance(name, str) and name.casefold() == slug.casefold()


def binding_problem(run, head, branch, slug):
    """Why `run` is not bound to the pull request's head, or None.

    The binding scripts/merge_pr_runs.py uses: event pull_request, head_sha
    the head, head_branch the pull request's head branch, and the run's
    head_repository and repository both this repository."""
    if run.get("event") != "pull_request":
        return "event %r" % run.get("event")
    if run.get("head_sha") != head:
        return "head_sha %r" % run.get("head_sha")
    if run.get("head_branch") != branch:
        return "head_branch %r" % run.get("head_branch")
    if not _same_repository(run.get("head_repository"), slug):
        return "head_repository %r" % _full_name(run.get("head_repository"))
    if not _same_repository(run.get("repository"), slug):
        return "repository %r" % _full_name(run.get("repository"))
    return None


def pushed_commit(git, sha):
    """(tree, [parents]) of a commit, from its raw object.

    The raw object keeps every parent line even in a shallow clone, where
    the tip is grafted parentless and `rev-parse <sha>^1` fails."""
    raw = git("cat-file", "commit", sha)
    header = raw.split("\n\n", 1)[0].splitlines()
    trees = [line[5:] for line in header if line.startswith("tree ")]
    parents = [line[7:] for line in header if line.startswith("parent ")]
    if len(trees) != 1 or not OID.fullmatch(trees[0]):
        raise NotProven("the pushed commit has no single tree")
    if any(not OID.fullmatch(parent) for parent in parents):
        raise NotProven("the pushed commit has an unreadable parent")
    return trees[0], parents


def _merged_pull(api, slug, sha):
    pulls = api("repos/%s/commits/%s/pulls?per_page=%d" % (slug, sha, PAGE))
    if not isinstance(pulls, list) or len(pulls) != 1 or not isinstance(pulls[0], dict):
        raise NotProven("commits/%s/pulls does not list exactly one pull request" % sha)
    pull = pulls[0]
    number = pull.get("number")
    if not _count(number) or number <= 0:
        raise NotProven("the pull request's number is unreadable")
    if not isinstance(pull.get("merged_at"), str) or not pull["merged_at"]:
        raise NotProven("the pull request is not merged")
    if pull.get("merge_commit_sha") != sha:
        raise NotProven("the pull request's merge commit is %r, not %s" % (pull.get("merge_commit_sha"), sha))
    base = pull.get("base") if isinstance(pull.get("base"), dict) else {}
    if base.get("ref") != MAIN_BRANCH or not _same_repository(base.get("repo"), slug):
        raise NotProven("the pull request's base is not %s of %s" % (MAIN_BRANCH, slug))
    head = pull.get("head") if isinstance(pull.get("head"), dict) else {}
    if not isinstance(head.get("sha"), str) or not OID.fullmatch(head["sha"]):
        raise NotProven("the pull request's head is unreadable")
    if not isinstance(head.get("ref"), str) or not head["ref"]:
        raise NotProven("the pull request's head branch is unreadable")
    if not _same_repository(head.get("repo"), slug):
        raise NotProven("the pull request's head is not in %s" % slug)
    return head["sha"], head["ref"], _time(pull.get("created_at"), "pull_request.created_at"), number


def _head_tree(api, slug, head):
    commit = api("repos/%s/git/commits/%s" % (slug, head))
    if not isinstance(commit, dict) or commit.get("sha") != head:
        raise NotProven("git/commits/%s names another commit" % head)
    tree = commit.get("tree").get("sha") if isinstance(commit.get("tree"), dict) else None
    if not isinstance(tree, str) or not OID.fullmatch(tree):
        raise NotProven("the head's tree is unreadable")
    return tree


def _parent_in_head(api, slug, parent, head):
    """`parent` is `head` or one of its ancestors: `compare/parent...head`
    reads `behind_by` 0 (no `status` read). Returns the compare document."""
    compare = api("repos/%s/compare/%s...%s" % (slug, parent, head))
    behind = compare.get("behind_by") if isinstance(compare, dict) else None
    if not _count(behind):
        raise NotProven("compare/%s...%s has no behind_by" % (parent, head))
    if behind != 0:
        raise NotProven("%s is not in %s (compare behind_by %d)" % (parent, head, behind))
    return compare


def _proof_path(name) -> bool:
    folded = name.casefold()
    return folded == CI_WORKFLOW_PATH.casefold() or folded.startswith(PROOF_CODE_PREFIX.casefold())


def check_changed_files(compare):
    """Clause (g): raise NotProven when the head's changes over the parent
    may feed no skip. `compare` is the `compare/P...<head>` document (e)
    read; no other API call is made."""
    files = compare.get("files") if isinstance(compare, dict) else None
    if not isinstance(files, list):
        raise NotProven("the compare of the parent and the head lists no changed files")
    if len(files) >= CHANGED_FILES_CAP:
        raise NotProven("the compare lists %d changed files, at or over GitHub's cap of %d, so the list may be cut"
                        % (len(files), CHANGED_FILES_CAP))
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("filename"), str):
            raise NotProven("the compare lists a changed file with no filename")
        previous = entry.get("previous_filename")
        if previous is not None and not isinstance(previous, str):
            raise NotProven("the compare lists a changed file with an unreadable previous_filename")
        for name in (entry["filename"], previous):
            if isinstance(name, str) and _proof_path(name):
                raise NotProven("the merge changes %s, so its pull request run's record was written by "
                                "code main did not carry" % name)


def _listed(doc, key, what):
    if not isinstance(doc, dict) or not isinstance(doc.get(key), list) or not _count(doc.get("total_count")):
        raise NotProven("%s is malformed" % what)
    items = doc[key]
    if doc["total_count"] != len(items) or any(not isinstance(item, dict) for item in items):
        raise NotProven("%s is incomplete or malformed" % what)
    return items


def long_jobs_passed(jobs, long_names) -> bool:
    """Every long job name is exactly one job of `jobs`, with conclusion success.

    A skipped, cancelled or missing long job is not a pass."""
    for name in long_names:
        named = [job for job in jobs if job.get("name") == name]
        if len(named) != 1 or named[0].get("conclusion") != "success":
            return False
    return True


def tested_base_problem(api, slug, run, jobs, number, parent):
    """Why `run`'s tested base is not proven to be `parent` or one of its
    ancestors, or None. Clause (f).

    `jobs` is the job list (d) read for this same run, the run whose long
    jobs passed, so a record of another run never pairs with them. The run
    counts only when exactly one job is the proof job, with conclusion
    success, and exactly one of its steps fullmatches TESTED_BASE, with
    conclusion success; the record's head is the run's head_sha (which (d)
    bound to the merged pull request's head), its number is `number`, and
    its base B is in `parent`: `compare/B...parent` reads behind_by 0. A
    compare that does not read 0 is this run's problem; an API error
    raises, so the decision is `false`."""
    run_id = run.get("id")
    proof_jobs = [job for job in jobs if job.get("name") == PROOF_JOB_NAME]
    if len(proof_jobs) != 1:
        return "run %s has %d %r jobs, not one" % (run_id, len(proof_jobs), PROOF_JOB_NAME)
    if proof_jobs[0].get("conclusion") != "success":
        return "run %s's %r job is %r, not success" % (run_id, PROOF_JOB_NAME, proof_jobs[0].get("conclusion"))
    steps = proof_jobs[0].get("steps")
    if not isinstance(steps, list):
        return "run %s's %r job lists no steps" % (run_id, PROOF_JOB_NAME)
    records = [step for step in steps if isinstance(step, dict) and isinstance(step.get("name"), str)
               and TESTED_BASE.fullmatch(step["name"])]
    if len(records) != 1:
        return "run %s records %d tested bases, not one" % (run_id, len(records))
    if records[0].get("conclusion") != "success":
        return "run %s's tested base step is %r, not success" % (run_id, records[0].get("conclusion"))
    base, head, pr = TESTED_BASE.fullmatch(records[0]["name"]).groups()
    if head != run.get("head_sha") or run.get("head_sha") is None:
        return "run %s recorded head %s, not its head_sha %s" % (run_id, head, run.get("head_sha"))
    if int(pr) != number:
        return "run %s recorded pull request %s, not %d" % (run_id, pr, number)
    try:
        _parent_in_head(api, slug, base, parent)
    except NotProven as exc:
        return "run %s's tested base is not proven to be in %s: %s" % (run_id, parent, exc)
    return None


def _proving_run(api, slug, head, branch, created, long_names, parent, number):
    runs = _listed(api("repos/%s/actions/runs?head_sha=%s&per_page=%d" % (slug, head, PAGE)),
                   "workflow_runs", "the run list on %s" % head)
    bound = [run for run in runs
             if run.get("path") == CI_WORKFLOW_PATH and binding_problem(run, head, branch, slug) is None]
    proving = []
    unproven_base = None
    for run in bound:
        run_id = run.get("id")
        if not _count(run_id) or run_id <= 0:
            raise NotProven("a bound run has no id")
        jobs = _listed(api("repos/%s/actions/runs/%d/jobs?per_page=%d" % (slug, run_id, PAGE)),
                       "jobs", "run %d's job list" % run_id)
        if run.get("conclusion") in RED_CONCLUSIONS or any(
                job.get("conclusion") in RED_CONCLUSIONS for job in jobs):
            raise NotProven("bound run %d on the head has a red conclusion" % run_id)
        if _time(run.get("created_at"), "workflow_run.created_at") < created:
            continue
        if run.get("status") != "completed" or run.get("conclusion") != "success":
            continue
        if not long_jobs_passed(jobs, long_names):
            continue
        problem = tested_base_problem(api, slug, run, jobs, number, parent)
        if problem is not None:
            unproven_base = unproven_base or problem
            continue
        proving.append(run)
    if not proving:
        raise NotProven(unproven_base or "no bound ci.yml run on %s passed every long job" % head)
    return max(proving, key=lambda run: (_time(run.get("created_at"), "workflow_run.created_at"), run["id"]))


def _prove(event, ref, sha, slug, api, git, long_names):
    if event != "push" or ref != MAIN_REF:
        raise NotProven("not a push to %s" % MAIN_REF)
    if not isinstance(sha, str) or not OID.fullmatch(sha):
        raise NotProven("the pushed sha is unreadable")
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise NotProven("the repository is unreadable")
    tree, parents = pushed_commit(git, sha)
    if len(parents) != 1:
        raise NotProven("the pushed commit has %d parents" % len(parents))
    head, branch, created, number = _merged_pull(api, slug, sha)
    if _head_tree(api, slug, head) != tree:
        raise NotProven("the pushed tree is not the head %s's tree" % head)
    compare = _parent_in_head(api, slug, parents[0], head)
    check_changed_files(compare)
    names = long_names()
    if not names or PROOF_JOB_NAME in names:
        raise NotProven("the long job names are unreadable")
    run = _proving_run(api, slug, head, branch, created, names, parents[0], number)
    return Decision(True, head, run["id"], "head %s run %d" % (head, run["id"]))


def decide(event, ref, sha, slug, api, git, long_names) -> Decision:
    """skip_long for one push, as a Decision; never raises."""
    try:
        return _prove(event, ref, sha, slug, api, git, long_names)
    except NotProven as exc:
        return Decision(False, None, None, str(exc))
    except (Exception, SystemExit) as exc:  # fail closed: any error runs the long tier
        return Decision(False, None, None, "error: %s: %s" % (type(exc).__name__, exc))


# ---- the record, on a pull_request run ----------------------------------------

def record_lines(environ, git):
    """The GITHUB_OUTPUT text naming the checked-out test merge commit's
    parents and the pull request number; raises on any failed check."""
    if environ.get("GITHUB_EVENT_NAME") != "pull_request":
        raise NotProven("not a pull_request event")
    sha = environ.get("GITHUB_SHA")
    if not isinstance(sha, str) or not OID.fullmatch(sha):
        raise NotProven("GITHUB_SHA is unreadable")
    checked_out = git("rev-parse", "--verify", "HEAD").strip()
    if checked_out != sha:
        raise NotProven("HEAD is %s, not GITHUB_SHA %s" % (checked_out, sha))
    _tree, parents = pushed_commit(git, "HEAD")
    if len(parents) != 2:
        raise NotProven("HEAD has %d parents, not 2" % len(parents))
    base, head = parents[0], parents[-1]
    path = environ.get("GITHUB_EVENT_PATH")
    if not isinstance(path, str) or not path:
        raise NotProven("GITHUB_EVENT_PATH is not set")
    with open(path, encoding="utf-8") as handle:
        event = json.load(handle)
    pull = event.get("pull_request") if isinstance(event, dict) else None
    if not isinstance(pull, dict):
        raise NotProven("the event has no pull_request")
    event_head = pull.get("head").get("sha") if isinstance(pull.get("head"), dict) else None
    if not isinstance(event_head, str) or not OID.fullmatch(event_head):
        raise NotProven("the event's pull_request.head.sha is unreadable")
    number = pull.get("number")
    if not _count(number) or number <= 0:
        raise NotProven("the event's pull_request.number is unreadable")
    if head != event_head:
        raise NotProven("HEAD's second parent %s is not the event's head %s" % (head, event_head))
    pr = str(number)
    if not (OID.fullmatch(base) and OID.fullmatch(head) and PR_NUMBER.fullmatch(pr)
            and TESTED_BASE.fullmatch(TESTED_BASE_NAME % (base, head, pr))):
        raise NotProven("the record is off its grammar")
    return "base=%s\nhead=%s\npr=%s\n" % (base, head, pr)


def record(environ, git, output_path) -> int:
    """`--record`: write base, head and pr to GITHUB_OUTPUT together, or
    nothing; always 0."""
    try:
        lines = record_lines(environ, git)
    except (Exception, SystemExit) as exc:
        print("main tree proof record: nothing recorded (%s: %s)" % (type(exc).__name__, exc))
        return 0
    if not output_path:
        print("main tree proof record: GITHUB_OUTPUT is not set; nothing recorded")
        return 0
    try:
        with open(output_path, "a", encoding="utf-8") as handle:
            handle.write(lines)
    except OSError as exc:
        print("main tree proof record: cannot write GITHUB_OUTPUT (%s)" % exc)
        return 0
    print("main tree proof record: %s" % " ".join(lines.split()))
    return 0


# ---- the job's real inputs -------------------------------------------------

def github_api(base, token):
    """GET <base>/<path> as JSON with the job token; raises on anything else."""
    if not isinstance(token, str) or not token:
        raise NotProven("no GITHUB_TOKEN")
    if not isinstance(base, str) or not base.startswith("https://"):
        raise NotProven("GITHUB_API_URL is not https")

    def get(path):
        request = urllib.request.Request(
            "%s/%s" % (base.rstrip("/"), path),
            headers={"Accept": "application/vnd.github+json", "Authorization": "Bearer %s" % token,
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "main-tree-proof"})
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status != 200:
                raise NotProven("GET %s returned %s" % (path, response.status))
            return json.loads(response.read().decode("utf-8"))
    return get


def run_git(*args):
    result = subprocess.run(["git", *args], capture_output=True, check=False, timeout=60)
    if result.returncode != 0:
        raise NotProven("git %s failed" % args[0])
    return result.stdout.decode("utf-8")


def _checker():
    """scripts/ci/check-suite-inventory.py from beside this file (needs PyYAML)."""
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "check-suite-inventory.py")
    spec = importlib.util.spec_from_file_location("main_tree_proof_suite_inventory", path)
    if spec is None or spec.loader is None:
        raise NotProven("the inventory checker is missing")
    module = importlib.util.module_from_spec(spec)
    previous_path = sys.path[:]
    previous_bytecode = sys.dont_write_bytecode
    sys.path.insert(0, here)
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    except (Exception, SystemExit) as exc:
        raise NotProven("the inventory checker did not load: %s" % exc) from exc
    finally:
        sys.path[:] = previous_path
        sys.dont_write_bytecode = previous_bytecode
    return module


def long_job_names(git, sha, checker=None):
    """The display names of ci.yml's inventory-long jobs, read at `sha`."""
    checker = checker or _checker()
    inventory = git("cat-file", "blob", "%s:%s" % (sha, INVENTORY_PATH))
    workflow = git("cat-file", "blob", "%s:%s" % (sha, CI_WORKFLOW_PATH))
    try:
        _entries, long_jobs = checker.inventory_entries(inventory)
        jobs = dict(checker._parse_jobs_from_yaml(workflow))
    except (Exception, SystemExit) as exc:
        raise NotProven("the long jobs are unreadable: %s" % exc) from exc
    names = set()
    for job_id in long_jobs:
        job = jobs.get(job_id)
        if not isinstance(job, dict):
            raise NotProven("long job %s is not in ci.yml" % job_id)
        name = job.get("name", job_id)
        if not isinstance(name, str) or not name:
            raise NotProven("long job %s has no name" % job_id)
        names.add(name)
    if not names or len(names) != len(long_jobs):
        raise NotProven("the long job names are not one per job")
    return names


def run(environ, api_factory, git, long_names_for, output_path) -> int:
    """Decide from `environ`, write GITHUB_OUTPUT, print the verdict; always 0."""
    sha = environ.get("GITHUB_SHA")
    try:
        api = api_factory(environ.get("GITHUB_API_URL", "https://api.github.com"), environ.get("GITHUB_TOKEN"))
    except (Exception, SystemExit) as exc:
        unusable = "no API client: %s" % exc

        def api(_path):
            raise NotProven(unusable)
    decision = decide(environ.get("GITHUB_EVENT_NAME"), environ.get("GITHUB_REF"), sha,
                      environ.get("GITHUB_REPOSITORY"), api, git, lambda: long_names_for(sha))
    if decision.skip:
        lines = "skip_long=true\nhead=%s\nrun=%d\n" % (decision.head, decision.run)
        print("main tree proof: skip_long=true (%s)" % decision.reason)
    else:
        lines = "skip_long=false\nhead=\nrun=\n"
        print("main tree proof: skip_long=false (%s)" % decision.reason)
    if not output_path:
        print("main tree proof: GITHUB_OUTPUT is not set; the long tier runs")
        return 0
    try:
        with open(output_path, "a", encoding="utf-8") as handle:
            handle.write(lines)
    except OSError as exc:
        print("main tree proof: cannot write GITHUB_OUTPUT (%s); the long tier runs" % exc)
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--read-run"]:
        print(read_run(sys.stdin.read()))
        return 0
    if argv == ["--record"]:
        return record(os.environ, run_git, os.environ.get("GITHUB_OUTPUT"))
    if argv:
        print("usage: main_tree_proof.py [--record | --read-run]", file=sys.stderr)
        return 2
    return run(os.environ, github_api, run_git, lambda sha: long_job_names(run_git, sha),
               os.environ.get("GITHUB_OUTPUT"))


if __name__ == "__main__":
    sys.exit(main())
