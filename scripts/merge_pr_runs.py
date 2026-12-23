#!/usr/bin/env python3
"""merge-pr.sh's direct-path run check: the pinned head has a green pull
request run of its own, or the merge refuses `unchecked_head`.

  merge_pr_runs.py <owner> <name> <number> <sha> --files PATH --pinned JSON --identity JSON

stdin is the final state read (the PR_STATE_QUERY response merge-pr.sh holds).
--files is the comparison's second file list. --pinned is the identity read
merge-pr.sh made with read 1 (its PR_IDENTITY_QUERY response) and --identity
the same query read again just before this check. It prints `ok`, or one line
REASON and exits 1, which merge-pr.sh refuses as `unchecked_head: REASON`; any
failed, malformed or partial read refuses, so nothing merges on a read this
check could not make.

The run binding. GitHub names no run's triggering pull request (a run's
`pull_requests` array is never read as proof), so a run counts for this pull
request only by its trigger-side fields: event `pull_request`, head_sha the
pinned head, head_branch the pull request's headRefName, head_repository the
pull request's headRepository, which must be the base repository (a fork head
refuses), and repository the base repository. Branch names compare exactly;
repository names compare case-insensitively, as GitHub names them. The head
branch must also be this pull request's alone: no other pull request on it
(`pulls?head=OWNER:BRANCH&state=all`, the head value percent-encoded) is open
or was closed at or after the oldest bound run on the head was created (a
sibling closed before any such run existed cannot have started one). The
threat is accidental mis-attribution between
cooperating same-repository lanes, not a party with push access, who can
change the workflow file at the head already.

The headRefName, headRepository and headRefOid of the two identity reads must
agree, and name the pinned head: a rename or a moved head between them refuses.
The uniqueness read is the reader's head_branch_problem; the reader also gets
the head branch, so two kinds of run are dropped under that binding once the
same read proves the branch: a cancelled run its superseded_cancelled names (a
later same-workflow pull_request success of this branch, created while the
cancelled first attempt ran), and a completed run that either succeeded with
at least one skipped job and every other job successful, or concluded skipped
with at least one job and every job skipped, which superseded_skipped names
(a later same-workflow pull_request success of this branch with at least one
job and every job successful). Every other run is judged, a superseding
run included unless it is itself superseded in a chain; the last run of a
chain always is.

The runs. The receipt reader's own condition (e), post_ready_runs_green in
scripts/review_receipts.py, loaded by path and never edited, decides, on
every bound run on the head whenever it was created (owner decision
2026-11-23: READY plays no part): no bound run is red or in flight, and every
workflow with a bound run, and every workflow the pull request's paths select
at the head, has a certifying one (completed, success, every required job
present and success, others success or skipped, every job of an unlisted
workflow success except declared skips); a cheap-tier run (a required job
skipped) is neutral and neither certifies nor refuses. The adjacent
merge-pr-expected-skips.guard.json must be readable and valid for every
verdict. Only a skipped job matching its exact repository, workflow and job
display names and event may count as successful in judgment, never for
supersession or on a required-jobs path (even an unresolved one).
This check drops every run that fails the
binding from the run list the reader fetches, by wrapping the loaded module's
`_json_pages` for the runs endpoint, before the reader sees it. A head whose
only runs are cheap-tier, push runs or another branch's then refuses, and the
reason names the run: `run ID (WORKFLOW) event=E not pull_request`, `run ID
(WORKFLOW) head BRANCH@REPO is not this pull request's`, `run ID (WORKFLOW)
status=S conclusion=C`, `run ID (WORKFLOW) job NAME conclusion=C`, `workflow
NAME has no run on SHA` or `no workflow run on SHA`. That a full-tier run made
before the base moved tested the head's own tree is merge-pr.sh's
base_in_head check, its last read before the merge. The head is
fetched by exact OID into a private bare repository,
and its workflow files, required jobs and selected workflows are read there
by the reader's functions; a head with no workflow file has no run to read and
refuses `no workflow file at SHA`.

Shared with roll-land. check is three steps, each exported so that
scripts/roll_land_required.py --runs-verdict judges a head by the same code:
bound_identity (the two identity reads, one head, one branch, one repository),
then check's own reads (the final state, the files, the fetched head), then
bound_runs_verdict (the run binding, the reader's condition (e), the run-list
count and head-branch uniqueness, in that order). check refuses unless
bound_runs_verdict is green. bound_runs_verdict also says whether a refusal
can still turn green by waiting (`not_yet`: on the kept list of bound runs, a
workflow in `expected` has no run yet, or a run has status queued, in_progress,
waiting, requested or pending). The reader refuses every incomplete run; only
the direct-path verdict treats these five statuses as a wait. When green,
the verdict names the newest certifying bound run for each expected workflow.
Neither changes check's outcome.
DIRECT_PATH_IDENTITY_QUERY is the direct path's identity query text,
which roll-land sends; merge-pr.sh holds no copy of it.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
import tempfile
from typing import NamedTuple

REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
OID = re.compile(r"[0-9a-f]{40}")
CONDITION_PREFIX = re.compile(r"unrelated_update_refused: [a-e] ")
RUN_LIST = re.compile(r"/actions/runs\?")
# The direct path's identity query, which roll-land sends: review_receipts.py's
# PR_IDENTITY_QUERY fields plus headRepository and headRefOid, the two fields
# bound_identity reads. merge-pr.sh holds no copy of it.
DIRECT_PATH_IDENTITY_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name)"
    "{pullRequest(number:$number){headRefName labels(first:100){totalCount nodes{name}} "
    "headRepository{nameWithOwner} headRefOid}}}"
)


class Unchecked(Exception):
    """The head is not proved by a run of this pull request; args[0] is the reason."""


class Verdict(NamedTuple):
    """bound_runs_verdict's answer.

    state is `green`, `not_yet` or `refused`; reason is "" when green, else the
    text check refuses with; runs, when green, holds one (path, run id, name)
    per expected workflow, sorted by path, and is empty otherwise.
    """

    state: str
    reason: str
    runs: list


def load_reader():
    """scripts/review_receipts.py from beside this file, without bytecode."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "review_receipts.py")
    name = "merge_pr_runs_review_receipts"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise Unchecked("receipt reader missing: %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    except (Exception, SystemExit) as exc:
        raise Unchecked("receipt reader did not load: %s" % exc) from exc
    return module


def reader_reason(text: str) -> str:
    """A reader refusal's text without its condition prefix."""
    match = CONDITION_PREFIX.match(text)
    return text[match.end():] if match else text


def identity(raw: str, which: str) -> tuple:
    """(headRefName, headRepository nameWithOwner, headRefOid) of one identity read."""
    try:
        doc = json.loads(raw)
    except ValueError:
        raise Unchecked("%s is not JSON" % which) from None
    if not isinstance(doc, dict) or "errors" in doc:
        raise Unchecked("%s carries errors" % which)
    try:
        pull = doc["data"]["repository"]["pullRequest"]
        branch = pull["headRefName"]
        repository = pull["headRepository"]
        oid = pull["headRefOid"]
    except (KeyError, TypeError) as missing:
        raise Unchecked("%s has no %s" % (which, missing)) from None
    if not isinstance(branch, str) or not branch:
        raise Unchecked("%s headRefName is unreadable" % which)
    if not isinstance(repository, dict) or not isinstance(repository.get("nameWithOwner"), str):
        raise Unchecked("%s headRepository is unreadable" % which)
    full_name = repository["nameWithOwner"]
    if not REPOSITORY.fullmatch(full_name):
        raise Unchecked("%s headRepository %r is unreadable" % (which, full_name))
    if not isinstance(oid, str) or not OID.fullmatch(oid):
        raise Unchecked("%s headRefOid is unreadable" % which)
    return branch, full_name, oid


def label(run) -> str:
    """`run ID (WORKFLOW)`, as a refusal names a run."""
    workflow = run.get("name") if isinstance(run.get("name"), str) and run.get("name") else run.get("path")
    return "run %s (%s)" % (run.get("id"), workflow if isinstance(workflow, str) and workflow else "?")


def full_name(value):
    return value.get("full_name") if isinstance(value, dict) else None


def binding_problem(run, sha: str, branch: str, head_repository: str, slug: str):
    """Why `run` is not bound to this pull request by its trigger fields, or None."""
    if run.get("event") != "pull_request":
        return "event=%s not pull_request" % run.get("event")
    if run.get("head_sha") != sha:
        return "head_sha %s is not %s" % (run.get("head_sha"), sha)
    run_head_repository = full_name(run.get("head_repository"))
    if run.get("head_branch") != branch or not isinstance(run_head_repository, str) or (
        run_head_repository.casefold() != head_repository.casefold()
    ):
        return "head %s@%s is not this pull request's" % (run.get("head_branch"), run_head_repository)
    run_repository = full_name(run.get("repository"))
    if not isinstance(run_repository, str) or run_repository.casefold() != slug.casefold():
        return "repository %s is not %s" % (run_repository, slug)
    return None


class RunFilter:
    """The loaded reader's `_json_pages`, with every unbound run dropped from a run list."""

    def __init__(self, reader, sha: str, branch: str, head_repository: str, slug: str):
        self.reader = reader
        self.original = reader._json_pages
        self.sha = sha
        self.branch = branch
        self.head_repository = head_repository
        self.slug = slug
        self.lists = 0
        self.kept = []
        self.dropped = []

    def __call__(self, condition: str, endpoint: str) -> list:
        pages = self.original(condition, endpoint)
        if not RUN_LIST.search(endpoint):
            return pages
        self.lists += 1
        filtered = []
        for page in pages:
            if not isinstance(page, dict) or not isinstance(page.get("workflow_runs"), list):
                raise Unchecked("workflow-runs page is malformed")
            kept = []
            for run in page["workflow_runs"]:
                if not isinstance(run, dict):
                    raise Unchecked("a workflow run is malformed")
                problem = binding_problem(run, self.sha, self.branch, self.head_repository, self.slug)
                if problem is None:
                    kept.append(run)
                    self.kept.append(run)
                else:
                    self.dropped.append((run, problem))
            filtered.append({**page, "workflow_runs": kept})
        return filtered


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate object key")
    return obj


def expected_skips() -> frozenset:
    """Read one complete v1 policy beside the checker, never from the target PR."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "merge-pr-expected-skips.guard.json")
    try:
        with open(path, encoding="utf-8") as stream:
            raw = stream.read()
        if not raw.strip():
            raise Unchecked("expected_skips_empty: blank document")
        doc = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(doc, dict) or doc.keys() != {"version", "entries"}:
            raise ValueError("expected version and entries")
        if type(doc["version"]) is not int or doc["version"] != 1:
            raise ValueError("version must be integer 1")
        if not isinstance(doc["entries"], list):
            raise ValueError("entries must be an array")
        if not doc["entries"]:
            raise Unchecked("expected_skips_empty: no entries")
        fields = ("repo", "workflow", "job", "event")
        field_names = set(fields)
        entries = set()
        for index, entry in enumerate(doc["entries"]):
            if not isinstance(entry, dict) or entry.keys() != field_names:
                raise ValueError("entry %d needs exactly repo, workflow, job, event" % index)
            for key, value in entry.items():
                if (not isinstance(value, str) or not value or value != value.strip()
                        or not value.isprintable() or any(char in value for char in "*?[]")):
                    raise ValueError("invalid entry %d field %s" % (index, key))
            if not REPOSITORY.fullmatch(entry["repo"]) or entry["event"] != "pull_request":
                raise ValueError("invalid entry %d repository or event" % index)
            rule = tuple(entry[field] for field in fields)
            if rule in entries:
                raise ValueError("duplicate entry %d" % index)
            entries.add(rule)
        return frozenset(entries)
    except OSError as exc:
        raise Unchecked("expected_skips_unreadable: %s" % exc) from exc
    except (ValueError, RecursionError) as exc:
        raise Unchecked("expected_skips_invalid: %s" % exc) from exc


def judging_pages(pages, slug, run, policy):
    """Copy only matched jobs and their containers. Leave malformed data for the reader."""
    workflow, event = run.get("name"), run.get("event")
    if not isinstance(workflow, str):
        return pages
    result = pages
    for i, page in enumerate(pages):
        if not isinstance(page, dict) or not isinstance(page.get("jobs"), list):
            continue
        jobs = page["jobs"]
        for j, job in enumerate(jobs):
            if not isinstance(job, dict) or job.get("conclusion") != "skipped":
                continue
            name = job.get("name")
            if not isinstance(name, str) or (slug, workflow, name, event) not in policy:
                continue
            if result is pages:
                result = pages.copy()
            if result[i] is page:
                result[i] = {**page, "jobs": jobs.copy()}
            result[i]["jobs"][j] = {**job, "conclusion": "success"}
    return result


def install_judgment(runs: RunFilter, required_jobs: dict, policy: frozenset) -> None:
    """Adapt only condition (e)'s judging loop on this verdict's private reader."""
    reader = runs.reader
    jobs_endpoint = re.compile(r"repos/%s/actions/runs/([1-9][0-9]*)/jobs\?per_page=100" % re.escape(runs.slug))
    by_id = {}

    def pages(condition, endpoint):
        raw = runs(condition, endpoint)
        if RUN_LIST.search(endpoint):
            for run in runs.kept:
                run_id = run.get("id")
                if type(run_id) is not int or run_id <= 0:
                    continue  # the reader refuses invalid IDs before reading jobs
                if run_id in by_id:
                    raise Unchecked("ambiguous workflow run id %s" % run_id)
                by_id[run_id] = run
            return raw
        match = jobs_endpoint.fullmatch(endpoint)
        if not match:
            return raw
        run = by_id.get(int(match[1]))
        if (not run or run.get("status") != "completed" or run.get("conclusion") != "success"
                or not isinstance(run.get("path"), str) or run["path"] in required_jobs):
            return raw
        return judging_pages(raw, runs.slug, run, policy)

    # superseded_skipped uses _run_jobs on the same endpoint. A declared
    # skip is not raw full success and cannot supersede an earlier run.
    original_jobs = reader._run_jobs

    def raw_jobs(slug, run_id):
        reader._json_pages = runs
        try:
            return original_jobs(slug, run_id)
        finally:
            reader._json_pages = pages

    reader._json_pages = pages
    reader._run_jobs = raw_jobs


def named_run(runs: RunFilter, paths=None):
    """The first dropped run that explains a missing run, or None."""
    for run, problem in runs.dropped:
        if paths is None or run.get("path") in paths:
            return "%s %s" % (label(run), problem)
    return None


def unquoted(value: str) -> str:
    return value[1:-1] if len(value) >= 2 and value[0] == value[-1] == "'" else value


def runs_reason(text: str, runs: RunFilter, expected: dict, sha: str) -> str:
    """The reader's condition (e) refusal, as this check names it."""
    if re.fullmatch(r"no workflow run on \S+", text):
        return named_run(runs) or "no workflow run on %s" % sha
    missing = re.fullmatch(r"workflow (.+) has no run on \S+", text)
    if missing:
        paths = {path for path, name in expected.items() if name == missing.group(1)}
        return named_run(runs, paths) or text
    by_id = {run.get("id"): run for run in runs.kept}
    status = re.fullmatch(r"workflow run ([0-9]+) status=(.*) conclusion=(.*)", text)
    if status and int(status.group(1)) in by_id:
        return "%s status=%s conclusion=%s" % (
            label(by_id[int(status.group(1))]), unquoted(status.group(2)), unquoted(status.group(3)),
        )
    job = re.fullmatch(r"workflow run ([0-9]+) job (.+) conclusion=(.*)", text)
    if job and int(job.group(1)) in by_id:
        return "%s job %s conclusion=%s" % (
            label(by_id[int(job.group(1))]), job.group(2), unquoted(job.group(3)),
        )
    return text


def head_branch_unique(reader, slug: str, number: int, branch: str, head_repository: str, anchor) -> None:
    """No other pull request on this head branch is open, or was closed at or after `anchor`.

    `anchor` is the created_at of the oldest bound run on the head
    (oldest_bound_run). The reader's head_branch_problem makes the read and
    names the problem.
    """
    problem = reader.head_branch_problem(
        slug, number, branch, head_repository, anchor, reader.OLDEST_RUN_ANCHOR,
    )
    if problem is not None:
        raise Unchecked(problem)


def bound_identity(pinned_raw: str, again_raw: str, sha: str, slug: str) -> tuple:
    """(headRefName, headRepository) the two identity reads agree on for head `sha`, or Unchecked."""
    branch, head_repository, pinned_oid = identity(pinned_raw, "the pinned identity read")
    again_branch, again_repository, again_oid = identity(again_raw, "the identity re-read")
    if again_branch != branch:
        raise Unchecked("head branch moved: headRefName %s -> %s" % (branch, again_branch))
    if again_repository != head_repository:
        raise Unchecked(
            "head repository moved: headRepository %s -> %s" % (head_repository, again_repository)
        )
    for which, oid in (("pinned identity read", pinned_oid), ("identity re-read", again_oid)):
        if oid != sha:
            raise Unchecked("the %s names head %s, not %s" % (which, oid, sha))
    if head_repository.casefold() != slug.casefold():
        raise Unchecked("head repository %s is not the base repository %s" % (head_repository, slug))
    return branch, head_repository


def oldest_bound_run(runs: RunFilter, reader):
    """The created_at of the oldest bound run the verdict read: the sibling anchor.

    Every bound run counts, certifying, neutral or dropped as superseded. An
    unreadable created_at refuses (the reader's `_time`), and so does a list
    with no bound run, which the reader has refused already.
    """
    if not runs.kept:
        raise Unchecked("no bound run to anchor the head branch check on")
    return min(reader._time("e", run.get("created_at"), "workflow_run.created_at") for run in runs.kept)


def still_pending(runs: RunFilter, reader, expected: dict) -> bool:
    """Whether a refusal of the reader's judge can still turn green by waiting.

    True only when the run list was read and, on its kept (bound) runs, a run
    is in flight (queued, in_progress, waiting, requested or pending), or a
    workflow in `expected` has no run (a dropped run never counts as started).
    Read from the kept list, never from the refusal's text; any other
    non-completed status is a refusal, never a wait.
    """
    if runs.lists == 0:
        return False
    try:
        pending_statuses = {*reader.RUN_IN_FLIGHT, "waiting", "requested", "pending"}
        if any(run.get("status") in pending_statuses for run in runs.kept):
            return True
        started = {run.get("path") for run in runs.kept if isinstance(run.get("path"), str)}
    except Exception:  # an unreadable run is a refusal, never a wait
        return False
    return any(path not in started for path in expected)


def green_runs(certified, reader, expected: dict) -> list:
    """Per expected path, sorted: (path, id, name) of its newest certifying run.

    `certified` is the reader's answer ({path: [certifying runs]}); newest is
    by (created_at, id), so a later cheap-tier run is never named.
    """
    if not isinstance(certified, dict):
        return []
    chosen = []
    for path in sorted(expected):
        candidates = certified.get(path) or []
        if not candidates:
            continue
        try:
            newest = max(
                candidates,
                key=lambda run: (reader._time("e", run.get("created_at"), "workflow_run.created_at"), run.get("id")),
            )
        except Exception:  # check never reads these; roll-land refuses a path with none
            continue
        chosen.append((path, newest.get("id"), expected[path]))
    return chosen


def bound_runs_verdict(
    reader, slug: str, number: int, sha: str, branch: str, head_repository: str,
    required_jobs: dict, expected: dict,
) -> Verdict:
    """The direct path's run judgment of head `sha`: green, not_yet or refused.

    RunFilter on the loaded reader (installed and never restored, so one call
    per loaded reader), post_ready_runs_green with no READY window,
    runs_reason, the run-list count and head_branch_unique anchored on the
    oldest bound run, in that order. No READY or draft event is read. Green
    is only ever the judge returning with every later check passed.
    """
    runs = RunFilter(reader, sha, branch, head_repository, slug)
    try:
        install_judgment(runs, required_jobs, expected_skips())
        try:
            certified = reader.post_ready_runs_green(slug, number, sha, required_jobs, expected, head_branch=branch)
        except reader.Refusal as refusal:
            reason = runs_reason(reader_reason(str(refusal)), runs, expected, sha)
            state = "not_yet" if still_pending(runs, reader, expected) else "refused"
            return Verdict(state, reason, [])
        if runs.lists == 0:
            raise Unchecked("the receipt reader read no run list for %s" % sha)
        head_branch_unique(reader, slug, number, branch, head_repository, oldest_bound_run(runs, reader))
    except reader.Refusal as refusal:
        return Verdict("refused", reader_reason(str(refusal)), [])
    except Unchecked as stop:
        return Verdict("refused", stop.args[0], [])
    return Verdict("green", "", green_runs(certified, reader, expected))


def check(argv: list, stdin: bytes) -> None:
    parser = argparse.ArgumentParser(prog="merge_pr_runs.py")
    parser.add_argument("owner")
    parser.add_argument("name")
    parser.add_argument("number", type=int)
    parser.add_argument("sha")
    parser.add_argument("--files", required=True)
    parser.add_argument("--pinned", required=True)
    parser.add_argument("--identity", required=True)
    args = parser.parse_args(argv)
    slug = "%s/%s" % (args.owner, args.name)
    if not REPOSITORY.fullmatch(slug) or not OID.fullmatch(args.sha) or args.number <= 0:
        raise Unchecked("arguments are malformed")
    sha = args.sha

    # The identity, pinned with read 1 and read again here: one head, one branch, one repository.
    branch, head_repository = bound_identity(args.pinned, args.identity, sha, slug)

    reader = load_reader()
    try:
        state = reader.pr_state(stdin)
        if state["headRefOid"] != sha:
            raise Unchecked("the final state read names head %s, not %s" % (state["headRefOid"], sha))
        paths = reader.compare_file_paths(
            reader.read_bytes(args.files, "pr_files_unresolved"), state["changedFiles"]
        )
        base = state["baseRefName"]
        repository = "https://github.com/%s.git" % slug
        with tempfile.TemporaryDirectory(prefix="merge-pr-runs-") as root:
            git_dir = os.path.join(root, "repository.git")
            template = os.path.join(root, "template")
            os.mkdir(template, 0o700)
            reader._git("e", "init", "--quiet", "--bare", "--template=%s" % template, git_dir)
            head_ref = reader._fetch_exact(git_dir, repository, sha, "head")
            if reader._no_workflow_files(git_dir, head_ref):
                raise Unchecked("no workflow file at %s" % sha)
            required_jobs = reader._required_jobs_at(git_dir, head_ref)
            expected = reader.expected_workflows(git_dir, head_ref, paths, base)

        verdict = bound_runs_verdict(
            reader, slug, args.number, sha, branch, head_repository, required_jobs, expected
        )
    except reader.Refusal as refusal:
        raise Unchecked(reader_reason(str(refusal))) from None
    if verdict.state != "green":
        raise Unchecked(verdict.reason)


def one_line(text: str) -> str:
    """The reason on one line: a read's multi-line error text, CR or LF, is joined with spaces."""
    return re.sub(r"[ \t]*[\r\n]+[ \t]*", " ", text).strip()


def main(argv: list) -> int:
    try:
        check(argv, sys.stdin.buffer.read())
    except Unchecked as stop:
        print(one_line(str(stop.args[0])))
        return 1
    except SystemExit as exc:
        print(one_line("usage: exit %s" % exc.code))
        return 1
    except BaseException as exc:  # any failure is a refusal, never a merge
        print(one_line("run check failed: %s: %s" % (type(exc).__name__, exc)))
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
