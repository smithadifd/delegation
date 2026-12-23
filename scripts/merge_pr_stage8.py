"""Toolkit CI stage for the vendored sequencer.

The direct-path run verdict and the complete head-bound PR status rollup
must both be green. No READY window or no-CI grant participates in this stage.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import re
import tempfile

import merge_pr_runs
from review_records import review_gate

_VENDOR = review_gate()

# Read the PR's live head alongside the immutable commit on every page.
# Unlike a single gh pr view rollup, this explicitly exhausts the connection.
ROLLUP_QUERY = (
    "query Stage8Rollup($owner:String!,$name:String!,$number:Int!,$sha:String!,$endCursor:String){"
    "repository(owner:$owner,name:$name){pullRequest(number:$number){headRefOid}"
    "object(expression:$sha){... on Commit{oid statusCheckRollup{"
    "contexts(first:100,after:$endCursor){totalCount pageInfo{hasNextPage endCursor}"
    "nodes{__typename ... on CheckRun{id databaseId name status conclusion startedAt completedAt "
    "repository{nameWithOwner} checkSuite{id app{id} workflowRun{id databaseId "
    "runNumber createdAt event workflow{id name}}}}"
    "... on StatusContext{id context state createdAt}}}}}}}}"
)


def _read_rollup(gate) -> dict[str, dict]:
    """All check runs AND status contexts, or Unchecked; partial reads never certify."""
    pr, sha = gate.args.pr, gate.args.sha
    checks, cursors = {}, set()
    received = 0
    cursor = None
    total = None
    while True:
        argv = [
            "api", "graphql", "-f", "query=" + ROLLUP_QUERY,
            "-f", "owner=" + pr.owner, "-f", "name=" + pr.repo,
            "-F", "number=%d" % pr.number, "-f", "sha=" + sha,
        ]
        if cursor is not None:
            argv.extend(["-f", "endCursor=" + cursor])
        result = gate.gh.run(argv)
        if result.returncode != 0:
            raise merge_pr_runs.Unchecked("PR status rollup read failed")
        try:
            doc = json.loads(result.stdout)
            if not isinstance(doc, dict) or doc.get("errors"):
                raise ValueError("GraphQL error")
            repository = doc["data"]["repository"]
            head = repository["pullRequest"]["headRefOid"]
            commit = repository["object"]
            if head != sha or commit["oid"] != sha:
                raise merge_pr_runs.Unchecked("PR status rollup does not name pinned head %s" % sha)
            connection = commit["statusCheckRollup"]["contexts"]
            nodes, count = connection["nodes"], connection["totalCount"]
            page = connection["pageInfo"]
            more, cursor = page["hasNextPage"], page["endCursor"]
            if (
                not isinstance(nodes, list) or type(count) is not int or count < 1
                or type(more) is not bool or (total is not None and total != count)
            ):
                raise ValueError("invalid connection")
            total = count
            for node in nodes:
                node_id = node.get("id") if isinstance(node, dict) else None
                if not isinstance(node_id, str) or not node_id:
                    raise ValueError("missing context id")
                if node_id in checks:
                    raise ValueError("repeated context id")
                checks[node_id] = node
            received += len(nodes)
            if received > total:
                raise ValueError("too many contexts")
            if not more:
                if received != total:
                    raise ValueError("incomplete connection")
                return checks
            if not nodes or received >= total or not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise ValueError("pagination did not advance")
            cursors.add(cursor)
        except (KeyError, TypeError, ValueError, RecursionError):
            raise merge_pr_runs.Unchecked("PR status rollup is unreadable or incomplete") from None


def _rollup_stamp(value):
    # An absent, naive or zero stamp cannot order two contexts or runs.
    if not value or str(value).startswith("0001-"):
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except ValueError:
        return None


def _positive(value):
    return type(value) is int and value > 0


def _job_attempts(gate, run_id):
    """Index exact CheckRun URLs, excluding names ambiguous anywhere in the run."""
    endpoint = f"repos/{gate.args.pr.slug}/actions/runs/{run_id}/jobs?filter=all&per_page=100"
    result = gate.gh.run(["api", "--paginate", "--slurp", endpoint])
    if result.returncode:
        raise merge_pr_runs.Unchecked("PR status rollup jobs read failed")
    ids, seen, ambiguous = set(), set(), set()
    attempts = {}
    total = None
    received = 0
    try:
        pages = json.loads(result.stdout)
        if not isinstance(pages, list) or not pages:
            raise ValueError
        for page in pages:
            jobs, count = page["jobs"], page["total_count"]
            if (not isinstance(jobs, list) or type(count) is not int or count < 0
                    or (total is not None and count != total)):
                raise ValueError
            total = count
            received += len(jobs)
            for job in jobs:
                job_id, url, name = job["id"], job["check_run_url"], job["name"]
                if (not _positive(job_id) or job_id in ids or url in attempts
                        or not isinstance(url, str) or not url or not isinstance(name, str) or not name):
                    raise ValueError
                ids.add(job_id)
                attempt = job.get("run_attempt")
                if (not _positive(attempt) or (name, attempt) in seen
                        or not _positive(job.get("run_id")) or job["run_id"] != run_id
                        or job.get("head_sha") != gate.args.sha):
                    ambiguous.add(name)
                else:
                    seen.add((name, attempt))
                attempts[url] = (name, attempt)
        if received != total:
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        raise merge_pr_runs.Unchecked("PR status rollup jobs unreadable or incomplete") from None
    return attempts, ambiguous


def _family(check):
    try:
        suite = check["checkSuite"]
        run = suite["workflowRun"]
        key = (suite["app"]["id"], run["workflow"]["id"], suite["id"], run["id"], check["name"])
    except (KeyError, TypeError):
        return None
    if all(isinstance(part, str) and part for part in key):
        return key
    return None


def _run_jobs(gate, runs, run_id):
    if run_id not in runs:
        runs[run_id] = _job_attempts(gate, run_id)
    return runs[run_id]


def _superseded_cancelled(gate, families, retired, runs):
    """Compare surviving jobs by workflow run, never by check start or finish time."""
    successes = {}
    cancellations = []
    for (app, workflow, suite, run_id, name), members in families.items():
        if not all(part.strip() for part in (app, workflow, suite, run_id, name)):
            continue
        current = (job for job in members if job["id"] not in retired)
        job = next(current, None)
        if job is None or next(current, None) is not None:
            continue  # No unique latest attempt.
        if job.get("status") != "COMPLETED":
            continue
        repo = job.get("repository")
        slug = repo.get("nameWithOwner") if isinstance(repo, dict) else None
        run = job["checkSuite"]["workflowRun"]
        event, number, created = run.get("event"), run.get("runNumber"), run.get("createdAt")
        if (not isinstance(slug, str) or slug.lower() != gate.args.pr.slug.lower()
                or not _positive(job.get("databaseId")) or not _positive(run.get("databaseId"))
                or not isinstance(event, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", event)
                or not _positive(number) or not isinstance(created, str)
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", created)):
            continue
        stamp = _rollup_stamp(created)
        if stamp is None:
            continue
        key = (app, workflow, event, name)
        identity = (run_id, run["databaseId"], suite, job["databaseId"])
        if job.get("conclusion") == "SUCCESS":
            successes.setdefault(key, []).append((identity, number, stamp))
        elif job.get("conclusion") == "CANCELLED":
            url = f"https://api.github.com/repos/{slug}/check-runs/{job['databaseId']}"
            cancellations.append((job["id"], key, identity, number, stamp, url))

    for node_id, key, old, number, stamp, url in cancellations:
        for new, later_number, later_stamp in successes.get(key, ()):
            if (all(a != b for a, b in zip(old, new))
                    and later_number > number and later_stamp > stamp):
                # Run number and creation time do not advance on a rerun.
                jobs, ambiguous = _run_jobs(gate, runs, old[1])
                name = key[-1]
                if name not in ambiguous and jobs.get(url) == (name, 1):
                    yield node_id
                break


def _retired_checks(gate, checks):
    """Resolve attempts within each run before matching separate runs."""
    families = {}
    for check in checks.values():
        if check.get("__typename") == "CheckRun":
            key = _family(check)
            if key is not None:
                families.setdefault(key, []).append(check)

    runs, retired = {}, set()
    for key, members in families.items():
        name = key[-1]
        if len(members) < 2:
            continue
        run_id = members[0]["checkSuite"]["workflowRun"].get("databaseId")
        if not _positive(run_id):
            continue
        urls = {}
        for member in members:
            repo = member.get("repository")
            slug = repo.get("nameWithOwner") if isinstance(repo, dict) else None
            number = member.get("databaseId")
            database = member["checkSuite"]["workflowRun"].get("databaseId")
            if (not _positive(database) or database != run_id or not _positive(number)
                    or not isinstance(slug, str) or slug.lower() != gate.args.pr.slug.lower()):
                break
            urls[f"https://api.github.com/repos/{slug}/check-runs/{number}"] = member["id"]
        if len(urls) != len(members):
            continue
        jobs, ambiguous = _run_jobs(gate, runs, run_id)
        if name in ambiguous:
            continue
        ordered = {}
        for url, node_id in urls.items():
            if url not in jobs or jobs[url][0] != name:
                break
            ordered[node_id] = jobs[url][1]
        else:
            newest = max(ordered.values())
            retired.update(node_id for node_id, attempt in ordered.items() if attempt < newest)
    retired.update(_superseded_cancelled(gate, families, retired, runs))
    return retired


def _require_green_rollup(gate) -> None:
    """Require every independent check and latest verified attempt to be green.

    Remediation is intentionally absent: its grant covers only main's red jobs.
    No writes occur here; reruns reread the live PR head and all context pages.
    """
    # Replacement between pages can hide a check without repeating an ID.
    # Each pass validates its count and unique IDs; compare by ID, not order.
    checks = _read_rollup(gate)
    retired = _retired_checks(gate, checks)
    if checks != _read_rollup(gate):
        raise merge_pr_runs.Unchecked("PR status rollup changed between reads")
    latest = {}
    unorderable = False
    for check in checks.values():
        if check["id"] in retired:
            continue
        kind = check.get("__typename")
        if kind == "StatusContext":
            key = ("status", check.get("context"))
            stamp = check.get("createdAt")
        elif kind == "CheckRun":
            key = ("run", check["id"], check.get("name"))
            stamp = None
        else:
            raise merge_pr_runs.Unchecked("PR status rollup item type is unreadable")
        if not isinstance(key[-1], str) or not key[-1]:
            raise merge_pr_runs.Unchecked("PR status rollup item name is unreadable")
        # Missing or unknown values are not evidence of success.
        values = tuple(str(check.get(field) or "").upper() for field in ("status", "conclusion", "state"))
        parsed = _rollup_stamp(stamp)
        if key in latest:
            previous_stamp, previous_values = latest[key]
            if parsed is None or previous_stamp is None or (parsed == previous_stamp and values != previous_values):
                unorderable = True
        if key not in latest or (parsed is not None and (latest[key][0] is None or parsed > latest[key][0])):
            latest[key] = (parsed, values)
    pending = False
    failing = set()
    for key, (_, (status, conclusion, state)) in latest.items():
        if key[0] == "run" and (status != "COMPLETED" or not conclusion):
            pending = True
        elif conclusion in {"FAILURE", "TIMED_OUT", "ACTION_REQUIRED", "CANCELLED", "STARTUP_FAILURE"} or state in {"FAILURE", "ERROR"}:
            failing.add(key[-1])
        elif (key[0] == "status" and state != "SUCCESS") or (
            key[0] == "run" and conclusion not in {"SUCCESS", "NEUTRAL", "SKIPPED"}
        ):
            pending = True
    if pending:
        raise merge_pr_runs.Unchecked("PR status rollup has pending checks")
    if unorderable:
        raise merge_pr_runs.Unchecked("PR status rollup latest checks are ambiguous")
    if failing:
        raise merge_pr_runs.Unchecked("PR status rollup has failing checks: %s" % ", ".join(sorted(failing)))


def stage_ci(gate) -> None:
    """Publish a workflow selection only after both head-bound CI checks are green."""
    gate.expected = {}
    gate.no_ci_grant = None
    reader = None
    try:
        pr, sha = gate.args.pr, gate.args.sha
        state = gate.state
        branch, head_repository = state["headRefName"], state["headRepository"]
        if state["headRefOid"] != sha:
            raise merge_pr_runs.Unchecked(
                "the final state read names head %s, not %s" % (state["headRefOid"], sha)
            )
        if not isinstance(branch, str) or not branch:
            raise merge_pr_runs.Unchecked("headRefName is unreadable")
        if not isinstance(head_repository, str) or not merge_pr_runs.REPOSITORY.fullmatch(head_repository):
            raise merge_pr_runs.Unchecked("headRepository is unreadable")

        reader = merge_pr_runs.load_reader()
        command = reader._command

        def read(condition, argv, **kwargs):
            # Keep the reader's parsing and refusals; replace only its gh process boundary.
            if argv[0] != "gh":
                return command(condition, argv, **kwargs)
            result = gate.gh.run(argv[1:])
            if result.returncode != 0:
                detail = result.stderr.decode("utf-8", "replace").strip() or "no error text"
                reader.unrelated_refuse(
                    condition, "%s exited %d: %s" % (" ".join(argv), result.returncode, detail)
                )
            return result.stdout

        reader._command = read
        endpoint = "repos/%s/compare/%s...%s" % (pr.slug, state["baseRefOid"], sha)
        paths = reader.compare_file_paths(
            read("e", ["gh", "api", "--jq", _VENDOR.github.COMPARE_FILES_JQ, endpoint]),
            state["changedFiles"],
        )
        base = state["baseRefName"]
        repository = "https://github.com/%s.git" % pr.slug
        with tempfile.TemporaryDirectory(prefix="merge-pr-runs-") as root:
            git_dir = os.path.join(root, "repository.git")
            template = os.path.join(root, "template")
            os.mkdir(template, 0o700)
            reader._git("e", "init", "--quiet", "--bare", "--template=%s" % template, git_dir)
            head_ref = reader._fetch_exact(git_dir, repository, sha, "head")
            if reader._no_workflow_files(git_dir, head_ref):
                raise merge_pr_runs.Unchecked("no workflow file at %s" % sha)
            required_jobs = reader._required_jobs_at(git_dir, head_ref)
            expected = reader.expected_workflows(git_dir, head_ref, paths, base)

        verdict = merge_pr_runs.bound_runs_verdict(
            reader, pr.slug, pr.number, sha, branch, head_repository, required_jobs, expected
        )
        if verdict.state != "green":
            raise merge_pr_runs.Unchecked(verdict.reason)
        if not isinstance(expected, dict) or not expected or any(
            not isinstance(path, str) or not path or not isinstance(name, str) or not name
            for path, name in expected.items()
        ):
            raise merge_pr_runs.Unchecked("no valid workflow selection at %s" % sha)
        _require_green_rollup(gate)
        gate.expected = expected
        gate.no_ci_grant = None
        return
    except merge_pr_runs.Unchecked as exc:
        reason = str(exc)
    except (Exception, SystemExit) as exc:
        if reader is not None and isinstance(exc, reader.Refusal):
            reason = merge_pr_runs.reader_reason(str(exc))
        else:
            reason = "%s: %s" % (type(exc).__name__, exc)
    _VENDOR.refusal.refuse("unchecked_head", reason)
